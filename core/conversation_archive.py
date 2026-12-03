"""
core/conversation_archive.py
[5-7] 주제별 대화 스레드 & 과거 대화 영구 보관 · 검색 · 내보내기

- 모든 대화 턴을 SQLite(`data/conversation_archive.db`, WAL)에 영구 보관합니다.
  (memory.json의 최근 20턴은 LLM 맥락용 창일 뿐이고, 전체 기록은 이 아카이브가 담당)
- 스레드: 'main'(통합 대화 = 전 기기 공용 타임라인) + 사용자가 만든 주제 스레드(코딩·공부·업무 등).
  주제 스레드는 자기만의 맥락(최근 20턴)을 가지며, '새 대화'는 기록을 지우지 않고 맥락 시작점만 옮깁니다.
- 검색: 공백으로 나눈 키워드 AND 부분 일치(한국어 조사 붙은 단어도 찾도록 LIKE 사용), 주제/기간/스레드 필터.
- 내보내기: Markdown, 인쇄용 HTML(브라우저 'PDF로 저장').
"""

from __future__ import annotations

import html
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ARCHIVE_DB = DATA_DIR / "conversation_archive.db"

MAIN_THREAD_ID = "main"
MAIN_THREAD_TITLE = "통합 대화"
TOPICS: Dict[str, Tuple[str, str]] = {
    "daily": ("일상", "💬"),
    "coding": ("코딩", "💻"),
    "study": ("공부", "📚"),
    "work": ("업무", "💼"),
    "hobby": ("취미", "🎮"),
    "etc": ("기타", "🗂️"),
}
MAX_TITLE = 60
MAX_MESSAGE_CHARS = 60000
THREAD_ID_RE = re.compile(r"^(main|t_[0-9a-f]{12})$")


def normalize_topic(topic: Optional[str]) -> str:
    t = (topic or "").strip().lower()
    if t in TOPICS:
        return t
    for key, (label, _icon) in TOPICS.items():  # 한글 라벨로 들어와도 허용
        if t == label:
            return key
    return "etc"


def topic_label(topic: str) -> str:
    label, icon = TOPICS[normalize_topic(topic)]
    return f"{icon} {label}"


def is_valid_thread_id(thread_id: Optional[str]) -> bool:
    return bool(thread_id) and bool(THREAD_ID_RE.match(thread_id))


def _clean_title(title: Optional[str]) -> str:
    t = re.sub(r"\s+", " ", (title or "")).strip()
    return t[:MAX_TITLE]


def auto_title_from(text: str) -> str:
    t = re.sub(r"^\[[^\]]{1,40}\]\s*", "", (text or "").strip())  # '[파일 첨부: x]' 같은 접두 제거
    t = re.sub(r"\s+", " ", t)
    return (t[:28] + "…") if len(t) > 28 else (t or "새 대화")


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def make_snippet(text: str, keywords: List[str], width: int = 70) -> str:
    low = text.lower()
    pos = min((low.find(k.lower()) for k in keywords if low.find(k.lower()) >= 0), default=0)
    start = max(0, pos - width // 2)
    end = min(len(text), start + width * 2)
    snip = re.sub(r"\s+", " ", text[start:end]).strip()
    return ("…" if start > 0 else "") + snip + ("…" if end < len(text) else "")


class ConversationArchive:
    def __init__(self, db_path: Path = ARCHIVE_DB):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    topic TEXT NOT NULL DEFAULT 'etc',
                    created_ts REAL NOT NULL,
                    updated_ts REAL NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0,
                    auto_title INTEGER NOT NULL DEFAULT 1,
                    context_from INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    device TEXT NOT NULL DEFAULT '',
                    ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id);
                CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
                """
            )
            now = time.time()
            self._conn.execute(
                "INSERT OR IGNORE INTO threads(id, title, topic, created_ts, updated_ts, archived, auto_title) VALUES (?,?,?,?,?,0,0)",
                (MAIN_THREAD_ID, MAIN_THREAD_TITLE, "daily", now, now),
            )
            self._conn.commit()

    # ---------------- 스레드 ----------------
    def _thread_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["archived"] = bool(d["archived"])
        d["auto_title"] = bool(d["auto_title"])
        d["topic_label"] = topic_label(d["topic"])
        d["is_main"] = d["id"] == MAIN_THREAD_ID
        return d

    def get_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        if not is_valid_thread_id(thread_id):
            return None
        with self._lock:
            row = self._conn.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
        return self._thread_row(row) if row else None

    def create_thread(self, title: str = "", topic: str = "etc") -> Dict[str, Any]:
        tid = "t_" + uuid.uuid4().hex[:12]
        clean = _clean_title(title)
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO threads(id, title, topic, created_ts, updated_ts, archived, auto_title) VALUES (?,?,?,?,?,0,?)",
                (tid, clean or "새 대화", normalize_topic(topic), now, now, 0 if clean else 1),
            )
            self._conn.commit()
        return self.get_thread(tid)

    def list_threads(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        q = (
            "SELECT t.*, (SELECT COUNT(*) FROM messages m WHERE m.thread_id=t.id) AS message_count, "
            "(SELECT text FROM messages m WHERE m.thread_id=t.id ORDER BY m.id DESC LIMIT 1) AS last_text "
            "FROM threads t "
            + ("" if include_archived else "WHERE t.archived=0 ")
            + "ORDER BY (t.id='main') DESC, t.updated_ts DESC"
        )
        with self._lock:
            rows = self._conn.execute(q).fetchall()
        out = []
        for r in rows:
            d = self._thread_row(r)
            last = d.pop("last_text", None) or ""
            d["last_snippet"] = re.sub(r"\s+", " ", last)[:60]
            out.append(d)
        return out

    def update_thread(self, thread_id: str, title: Optional[str] = None, topic: Optional[str] = None, archived: Optional[bool] = None) -> Dict[str, Any]:
        th = self.get_thread(thread_id)
        if not th:
            raise KeyError("스레드를 찾을 수 없습니다.")
        sets, vals = [], []
        if title is not None and _clean_title(title):
            sets += ["title=?", "auto_title=0"]
            vals.append(_clean_title(title))
        if topic is not None:
            sets.append("topic=?")
            vals.append(normalize_topic(topic))
        if archived is not None:
            if th["is_main"] and archived:
                raise ValueError("통합 대화는 보관할 수 없습니다.")
            sets.append("archived=?")
            vals.append(1 if archived else 0)
        if sets:
            with self._lock:
                self._conn.execute(f"UPDATE threads SET {', '.join(sets)} WHERE id=?", (*vals, thread_id))
                self._conn.commit()
        return self.get_thread(thread_id)

    def delete_thread(self, thread_id: str) -> int:
        if thread_id == MAIN_THREAD_ID:
            raise ValueError("통합 대화는 삭제할 수 없습니다.")
        if not self.get_thread(thread_id):
            raise KeyError("스레드를 찾을 수 없습니다.")
        with self._lock:
            n = self._conn.execute("DELETE FROM messages WHERE thread_id=?", (thread_id,)).rowcount
            self._conn.execute("DELETE FROM threads WHERE id=?", (thread_id,))
            self._conn.commit()
        return n

    # ---------------- 메시지 ----------------
    def add_message(self, thread_id: str, role: str, text: str, device: str = "", ts: Optional[float] = None) -> int:
        th = self.get_thread(thread_id)
        if not th:
            thread_id, th = MAIN_THREAD_ID, self.get_thread(MAIN_THREAD_ID)
        now = ts or time.time()
        body = (text or "")[:MAX_MESSAGE_CHARS]
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO messages(thread_id, role, text, device, ts) VALUES (?,?,?,?,?)",
                (thread_id, role, body, device or "", now),
            )
            if th["auto_title"] and role == "user" and body.strip():
                self._conn.execute("UPDATE threads SET title=?, auto_title=0, updated_ts=? WHERE id=?", (auto_title_from(body), now, thread_id))
            else:
                self._conn.execute("UPDATE threads SET updated_ts=? WHERE id=?", (now, thread_id))
            self._conn.commit()
            return int(cur.lastrowid)

    def recent_context(self, thread_id: str, limit: int = 20) -> List[Dict[str, str]]:
        th = self.get_thread(thread_id)
        if not th:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, text, device FROM messages WHERE thread_id=? AND id>? ORDER BY id DESC LIMIT ?",
                (thread_id, th["context_from"], int(limit)),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def reset_context(self, thread_id: str) -> None:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(MAX(id), 0) FROM messages WHERE thread_id=?", (thread_id,)).fetchone()
            self._conn.execute("UPDATE threads SET context_from=? WHERE id=?", (int(row[0]), thread_id))
            self._conn.commit()

    def get_messages(self, thread_id: str, limit: int = 300, before_id: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = "SELECT id, role, text, device, ts FROM messages WHERE thread_id=?"
        args: List[Any] = [thread_id]
        if before_id:
            sql += " AND id<?"
            args.append(int(before_id))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 2000)))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in reversed(rows)]

    def count_messages(self, thread_id: Optional[str] = None) -> int:
        with self._lock:
            if thread_id:
                return int(self._conn.execute("SELECT COUNT(*) FROM messages WHERE thread_id=?", (thread_id,)).fetchone()[0])
            return int(self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])

    # ---------------- 검색 ----------------
    def search(
        self,
        query: str,
        topic: Optional[str] = None,
        thread_id: Optional[str] = None,
        days: Optional[int] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        keywords = [k for k in re.split(r"\s+", (query or "").strip()) if k][:6]
        if not keywords:
            return []
        sql = (
            "SELECT m.id, m.thread_id, m.role, m.text, m.device, m.ts, t.title, t.topic "
            "FROM messages m JOIN threads t ON t.id=m.thread_id WHERE 1=1"
        )
        args: List[Any] = []
        for k in keywords:
            sql += " AND m.text LIKE ? ESCAPE '\\'"
            args.append(f"%{_escape_like(k)}%")
        if topic:
            sql += " AND t.topic=?"
            args.append(normalize_topic(topic))
        if thread_id:
            sql += " AND m.thread_id=?"
            args.append(thread_id)
        if days:
            sql += " AND m.ts>=?"
            args.append(time.time() - int(days) * 86400)
        sql += " ORDER BY m.id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["snippet"] = make_snippet(d.pop("text"), keywords)
            d["topic_label"] = topic_label(d["topic"])
            d["time"] = datetime.fromtimestamp(d["ts"]).strftime("%Y-%m-%d %H:%M")
            results.append(d)
        return results

    # ---------------- 내보내기 ----------------
    def _export_name(self, th: Dict[str, Any], ext: str) -> str:
        slug = re.sub(r"[^\w가-힣\- ]+", "", th["title"]).strip().replace(" ", "_")[:40] or "piru_chat"
        return f"피루대화_{slug}_{datetime.now().strftime('%Y%m%d')}.{ext}"

    def export_markdown(self, thread_id: str) -> Tuple[str, str]:
        th = self.get_thread(thread_id)
        if not th:
            raise KeyError("스레드를 찾을 수 없습니다.")
        msgs = self.get_messages(thread_id, limit=2000)
        lines = [
            f"# {th['title']}",
            "",
            f"- 주제: {th['topic_label']}",
            f"- 메시지: {len(msgs)}개",
            f"- 내보낸 시각: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            "",
            "---",
            "",
        ]
        last_day = ""
        for m in msgs:
            dt = datetime.fromtimestamp(m["ts"])
            day = dt.strftime("%Y-%m-%d")
            if day != last_day:
                lines += [f"## {day}", ""]
                last_day = day
            who = "🙋 나" if m["role"] == "user" else "🤖 피루"
            dev = f" · {m['device']}" if m["device"] and m["device"] not in ("web_browser",) else ""
            lines += [f"**{who}** ({dt.strftime('%H:%M')}{dev})", "", m["text"].strip(), ""]
        return self._export_name(th, "md"), "\n".join(lines)

    def export_print_html(self, thread_id: str) -> Tuple[str, str]:
        th = self.get_thread(thread_id)
        if not th:
            raise KeyError("스레드를 찾을 수 없습니다.")
        msgs = self.get_messages(thread_id, limit=2000)
        esc = html.escape
        blocks = []
        last_day = ""
        for m in msgs:
            dt = datetime.fromtimestamp(m["ts"])
            day = dt.strftime("%Y-%m-%d")
            if day != last_day:
                blocks.append(f'<h2>{esc(day)}</h2>')
                last_day = day
            cls = "user" if m["role"] == "user" else "piru"
            who = "나" if m["role"] == "user" else "피루"
            body = esc(m["text"].strip())
            body = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", body)
            body = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", body)
            blocks.append(
                f'<div class="msg {cls}"><div class="meta">{who} · {dt.strftime("%H:%M")}</div><div class="body">{body}</div></div>'
            )
        title = esc(th["title"])
        page = f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="UTF-8"><title>{title} - 피루 대화 기록</title>
<style>
  body {{ font-family: "Malgun Gothic", "Pretendard", sans-serif; color: #111; max-width: 780px; margin: 24px auto; padding: 0 20px; line-height: 1.6; }}
  h1 {{ font-size: 1.4rem; margin-bottom: 4px; }}
  .info {{ color: #555; font-size: 0.85rem; margin-bottom: 18px; }}
  h2 {{ font-size: 0.95rem; color: #333; border-bottom: 1px solid #ccc; padding-bottom: 3px; margin-top: 22px; }}
  .msg {{ margin: 10px 0; padding: 8px 12px; border-radius: 8px; break-inside: avoid; }}
  .msg.user {{ background: #eef4ff; border-left: 4px solid #2563eb; }}
  .msg.piru {{ background: #f6f6f6; border-left: 4px solid #888; }}
  .meta {{ font-size: 0.75rem; color: #666; margin-bottom: 2px; }}
  .body {{ white-space: pre-wrap; word-break: break-word; font-size: 0.92rem; }}
  code {{ background: #eaeaea; padding: 1px 4px; border-radius: 3px; }}
  .toolbar {{ position: sticky; top: 0; background: #fff; padding: 8px 0; border-bottom: 1px solid #ddd; margin-bottom: 12px; }}
  .toolbar button {{ padding: 6px 14px; font-size: 0.9rem; cursor: pointer; }}
  @media print {{ .toolbar {{ display: none; }} body {{ margin: 0 auto; }} }}
</style></head>
<body>
  <div class="toolbar"><button onclick="window.print()">🖨️ 인쇄 / PDF로 저장</button>
  <span style="font-size:0.8rem;color:#666;margin-left:8px;">인쇄 대화상자에서 대상을 'PDF로 저장'으로 선택하세요.</span></div>
  <h1>{title}</h1>
  <div class="info">주제: {esc(th["topic_label"])} · 메시지 {len(msgs)}개 · 내보낸 시각 {datetime.now().strftime("%Y-%m-%d %H:%M")}</div>
  {"".join(blocks) or "<p>(대화 기록이 없습니다)</p>"}
</body></html>"""
        return self._export_name(th, "pdf"), page


_archive_singleton: Optional[ConversationArchive] = None
_singleton_lock = threading.Lock()


def get_archive() -> ConversationArchive:
    """첫 사용 시점에 DB를 엽니다 (임포트만으로 data/에 파일을 만들지 않도록 지연 생성)."""
    global _archive_singleton
    with _singleton_lock:
        if _archive_singleton is None:
            _archive_singleton = ConversationArchive(ARCHIVE_DB)
        return _archive_singleton


def set_archive(archive: ConversationArchive) -> None:
    """테스트용: 임시 DB로 교체."""
    global _archive_singleton
    with _singleton_lock:
        _archive_singleton = archive
