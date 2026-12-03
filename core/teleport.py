"""
core/teleport.py
[5-6] PC ↔ 스마트폰 실시간 클립보드 · 파일 텔레포트
- PC → 폰: 텍스트/링크/PC 클립보드/파일을 폰으로 보냅니다.
  폰 앱이 열려 있으면 WebSocket으로 즉시, 닫혀 있으면 웹 푸시로 알리고 다음에 앱을 열 때 받아갑니다.
- 폰 → PC: 텍스트/링크는 PC 클립보드에 복사, 파일은 '다운로드\\Piru_Teleport' 폴더에 저장합니다.
  받은 파일은 절대 자동 실행·자동 열기하지 않습니다.
- 보관: data/teleport/ (폰이 수신 확인하면 즉시 삭제, 미수신 항목도 24시간 뒤 자동 삭제)
- 보안: 비밀번호·API 키처럼 보이는 텍스트는 잠금화면 알림 미리보기에 내용을 노출하지 않으며,
  .env·인증 토큰·개인키 등 민감 파일은 폰으로 보내지 않습니다.
"""

import json
import os
import re
import secrets
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.config import BASE_DIR

TELEPORT_DIR = BASE_DIR / "data" / "teleport"
INDEX_FILE = TELEPORT_DIR / "index.json"
FILES_DIR = TELEPORT_DIR / "files"
PC_INBOX_DIR = Path(os.path.expanduser("~")) / "Downloads" / "Piru_Teleport"

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TEXT_CHARS = 20000
RETENTION_SEC = 24 * 3600
PHONE_DEVICE_ID = "android_phone"

SENSITIVE_FILE_PATTERNS = (
    ".env", "credentials.json", "token.json", "email_accounts.json", "master_profile.json",
    "voiceprint.npy", "vapid_private.pem", "push_subscriptions.json", "geofences.json",
    ".pem", ".key", ".pfx", ".p12", "id_rsa", "id_ed25519", ".kdbx",
)
_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_filename(name: str, fallback: str = "file") -> str:
    base = os.path.basename((name or "").replace("\\", "/")).strip().strip(".")
    base = _SAFE_NAME_RE.sub("_", base)[:120]
    return base or fallback


def is_sensitive_file(path: Path) -> bool:
    low = path.name.lower()
    if any(low == p or low.endswith(p) for p in SENSITIVE_FILE_PATTERNS):
        return True
    try:
        # 피루 자체 data/ 폴더(기억·토큰·프로필)는 통째로 차단
        path.resolve().relative_to((BASE_DIR / "data").resolve())
        return True
    except ValueError:
        return False


def classify_text(text: str) -> str:
    s = (text or "").strip()
    return "url" if s.startswith(("http://", "https://")) and "\n" not in s and " " not in s else "text"


class TeleportHub:
    def __init__(self):
        self._lock = threading.Lock()
        # server.py가 연결: 폰에 WebSocket으로 즉시 전달 (성공 여부 반환)
        self._ws_sender: Optional[Callable[[str, Dict[str, Any]], Awaitable[bool]]] = None

    def bind_ws_sender(self, sender: Callable[[str, Dict[str, Any]], Awaitable[bool]]) -> None:
        self._ws_sender = sender

    # ---------- 저장소 ----------
    def _load(self) -> List[Dict[str, Any]]:
        if not INDEX_FILE.exists():
            return []
        try:
            data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, items: List[Dict[str, Any]]) -> None:
        TELEPORT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = INDEX_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(INDEX_FILE)

    def _delete_item_files(self, item: Dict[str, Any]) -> None:
        if item.get("stored_file"):
            try:
                (FILES_DIR / item["stored_file"]).unlink(missing_ok=True)
            except Exception:
                pass

    def purge_expired(self) -> int:
        now = time.time()
        with self._lock:
            items = self._load()
            keep, gone = [], []
            for it in items:
                (gone if now - float(it.get("ts", 0)) > RETENTION_SEC else keep).append(it)
            for it in gone:
                self._delete_item_files(it)
            if gone:
                self._save(keep)
            return len(gone)

    def _public(self, item: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: item[k] for k in ("id", "kind", "created_at", "sensitive") if k in item}
        if item["kind"] in ("text", "url"):
            out["text"] = item.get("text", "")
        else:
            out.update({"filename": item.get("filename"), "size": item.get("size"), "download_url": f"/teleport/file/{item['id']}"})
        return out

    # ---------- PC → 폰 ----------
    async def send_text_to_phone(self, text: str, source: str = "pc") -> Dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise ValueError("보낼 내용이 비어 있습니다.")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"텍스트는 {MAX_TEXT_CHARS:,}자 이하만 보낼 수 있습니다.")
        from core.clipboard_watcher import is_sensitive_clipboard_text
        item = {
            "id": secrets.token_urlsafe(9),
            "kind": classify_text(text),
            "text": text,
            "sensitive": is_sensitive_clipboard_text(text),
            "source": source,
            "ts": time.time(),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        return await self._enqueue_and_deliver(item)

    async def send_file_to_phone(self, file_path: str) -> Dict[str, Any]:
        p = Path(os.path.expandvars(os.path.expanduser((file_path or "").strip().strip('"'))))
        if not p.is_file():
            raise ValueError(f"파일을 찾을 수 없습니다: {file_path}")
        if is_sensitive_file(p):
            raise PermissionError(f"보안상 민감한 파일('{p.name}')은 폰으로 보낼 수 없습니다.")
        size = p.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"파일이 너무 큽니다({size / 1048576:.1f}MB). 50MB 이하만 보낼 수 있습니다.")
        item_id = secrets.token_urlsafe(9)
        stored = f"{item_id}_{safe_filename(p.name)}"
        FILES_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, FILES_DIR / stored)
        item = {
            "id": item_id,
            "kind": "file",
            "filename": safe_filename(p.name),
            "stored_file": stored,
            "size": size,
            "sensitive": False,
            "source": "pc",
            "ts": time.time(),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        return await self._enqueue_and_deliver(item)

    async def _enqueue_and_deliver(self, item: Dict[str, Any]) -> Dict[str, Any]:
        self.purge_expired()
        with self._lock:
            items = self._load()
            items.append(item)
            self._save(items)

        delivered_live = False
        if self._ws_sender:
            try:
                delivered_live = await self._ws_sender(PHONE_DEVICE_ID, {"type": "teleport", "item": self._public(item)})
            except Exception:
                delivered_live = False

        pushed = 0
        try:
            from core.web_push import web_push, WEB_PUSH_ENABLED
            if WEB_PUSH_ENABLED and web_push.is_available():
                if item["kind"] == "file":
                    title, body = "📲 PC에서 파일 도착", f"{item['filename']} ({item['size'] / 1048576:.1f}MB) · 탭해서 받기"
                elif item["sensitive"]:
                    title, body = "📲 PC에서 보안 텍스트 도착", "민감 정보로 보여 미리보기를 숨겼습니다 · 탭해서 확인"
                else:
                    title = "📲 PC에서 링크 도착" if item["kind"] == "url" else "📲 PC에서 텍스트 도착"
                    body = item["text"][:120]
                res = await web_push.send(title=title, body=body, tag="teleport", url="/mobile?teleport=1",
                                          device_id=PHONE_DEVICE_ID, skip_visible=True)
                pushed = res.get("sent", 0)
        except Exception as e:
            print(f"[Teleport Warning] 웹 푸시 알림 실패: {e}")

        return {"id": item["id"], "kind": item["kind"], "delivered_live": delivered_live, "push_sent": pushed}

    def pending_for_phone(self) -> List[Dict[str, Any]]:
        self.purge_expired()
        with self._lock:
            return [self._public(it) for it in self._load()]

    def get_file(self, item_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            it = next((x for x in self._load() if x["id"] == item_id and x["kind"] == "file"), None)
        if not it:
            return None
        path = FILES_DIR / it["stored_file"]
        return {"path": path, "filename": it["filename"]} if path.exists() else None

    def ack(self, item_ids: List[str]) -> int:
        """폰이 받은 항목을 서버에서 삭제합니다 (파일은 폰이 다운로드를 시작한 뒤 확인)."""
        ids = set(item_ids or [])
        with self._lock:
            items = self._load()
            keep = []
            removed = 0
            for it in items:
                if it["id"] in ids:
                    self._delete_item_files(it)
                    removed += 1
                else:
                    keep.append(it)
            if removed:
                self._save(keep)
            return removed

    # ---------- 폰 → PC ----------
    def receive_text_on_pc(self, text: str) -> Dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise ValueError("받은 내용이 비어 있습니다.")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"텍스트는 {MAX_TEXT_CHARS:,}자 이하만 받을 수 있습니다.")
        from core.clipboard_watcher import write_win32_clipboard
        copied = write_win32_clipboard(text)
        kind = classify_text(text)
        return {"kind": kind, "copied_to_clipboard": copied, "preview": text[:80]}

    def receive_file_on_pc(self, filename: str, data: bytes) -> Dict[str, Any]:
        if not data:
            raise ValueError("파일이 비어 있습니다.")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("파일은 50MB 이하만 받을 수 있습니다.")
        PC_INBOX_DIR.mkdir(parents=True, exist_ok=True)
        name = safe_filename(filename, fallback=f"phone_{datetime.now():%Y%m%d_%H%M%S}")
        target = PC_INBOX_DIR / name
        stem, suffix = target.stem, target.suffix
        n = 1
        while target.exists():  # 덮어쓰기 방지
            target = PC_INBOX_DIR / f"{stem} ({n}){suffix}"
            n += 1
        target.write_bytes(data)
        return {"saved_path": str(target), "filename": target.name, "size": len(data)}


teleport_hub = TeleportHub()
