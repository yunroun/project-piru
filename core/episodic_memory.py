"""
core/episodic_memory.py
대화 장기 기억 자동 요약 & 에피소드 메모리 (Episodic Long-Term Memory)
- memory.json 최근 20건 단기 기억 밖으로 밀려나거나 [새 대화]로 비워지는 과거 대화 중
  핵심 결정·약속·선호·진행 상황을 백그라운드에서 1~2줄 에피소드 카드로 압축해
  data/episodic_memory.json에 영구 보관합니다.
- 새 대화 시 현재 질문과 관련된 과거 에피소드 + 최근 에피소드를 자동 회상(Recall)해
  피루 두뇌 프롬프트에 주입합니다.
"""

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional


DATA_DIR = Path(__file__).resolve().parent.parent / "data"
EPISODIC_FILE = DATA_DIR / "episodic_memory.json"
MAX_EPISODES = 200
CONSOLIDATE_THRESHOLD = 6  # 밀려난 말풍선 6개(3회 왕복)마다 1개 에피소드로 압축

_ep_lock = threading.Lock()


def _tokenize(text: str) -> List[str]:
    return re.findall(r"[가-힣a-zA-Z0-9_]{2,}", (text or "").lower())


class EpisodicMemoryStore:
    def __init__(self, file_path: Path = EPISODIC_FILE):
        self.file_path = file_path
        self.episodes: List[Dict[str, Any]] = []
        self._pending_turns: List[Dict[str, str]] = []
        self._consolidating: bool = False
        self._load()

    def _load(self) -> None:
        if self.file_path.exists():
            try:
                data = json.loads(self.file_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self.episodes = data[-MAX_EPISODES:]
            except Exception as e:
                print(f"[EpisodicMemory Warning] 로드 실패: {e}")

    def _save(self) -> None:
        with _ep_lock:
            try:
                self.file_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.file_path.with_suffix(".json.tmp")
                tmp.write_text(
                    json.dumps(self.episodes[-MAX_EPISODES:], ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                tmp.replace(self.file_path)
            except Exception as e:
                print(f"[EpisodicMemory Error] 저장 실패: {e}")

    def enqueue_turns(self, turns: List[Dict[str, str]]) -> None:
        """단기 기억에서 밀려난 대화 턴을 압축 대기열에 적재합니다."""
        if not turns:
            return
        with _ep_lock:
            for t in turns:
                txt = str(t.get("text") or "").strip()
                if txt:
                    self._pending_turns.append({
                        "role": str(t.get("role") or "user"),
                        "text": txt[:500],
                    })
            # 대기열 과다 누적 방지
            if len(self._pending_turns) > 40:
                self._pending_turns = self._pending_turns[-40:]

    def has_pending_batch(self, force: bool = False) -> bool:
        with _ep_lock:
            if self._consolidating:
                return False
            if force:
                return len(self._pending_turns) >= 2
            return len(self._pending_turns) >= CONSOLIDATE_THRESHOLD

    def add_episode(self, summary: str, keywords: Optional[List[str]] = None, turn_count: int = 0) -> Dict[str, Any]:
        now = datetime.now()
        clean_summary = (summary or "").strip()
        kw_list = [str(k).strip() for k in (keywords or []) if str(k).strip()][:6]
        if not kw_list:
            kw_list = list(dict.fromkeys(_tokenize(clean_summary)))[:5]
        entry = {
            "id": f"ep_{now.strftime('%Y%m%d_%H%M%S')}",
            "date": now.strftime("%Y-%m-%d"),
            "created_at": now.strftime("%Y-%m-%d %H:%M"),
            "summary": clean_summary,
            "keywords": kw_list,
            "turn_count": turn_count,
        }
        self.episodes.append(entry)
        if len(self.episodes) > MAX_EPISODES:
            self.episodes = self.episodes[-MAX_EPISODES:]
        self._save()
        return entry

    async def consolidate_pending(
        self,
        llm_call: Callable[[str], Awaitable[str]],
        force: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """대기 중인 과거 대화를 LLM으로 1~2줄 에피소드 카드로 압축 저장합니다."""
        with _ep_lock:
            if self._consolidating:
                return None
            if (not force and len(self._pending_turns) < CONSOLIDATE_THRESHOLD) or len(self._pending_turns) < 2:
                return None
            self._consolidating = True
            batch = list(self._pending_turns[:12])
            self._pending_turns = self._pending_turns[12:]

        try:
            transcript = "\n".join(
                f"- {'사용자' if t['role'] == 'user' else '피루'}: {t['text']}"
                for t in batch
            )
            prompt = (
                "아래는 사용자와 AI 비서 피루의 과거 대화 일부입니다.\n"
                "이 대화에서 앞으로도 기억해 두면 좋은 핵심 결정, 약속, 선호, 진행 중인 프로젝트/공부 내역만 추출해 "
                "반드시 아래 JSON 형식으로만 답하십시오.\n"
                "- 단순 인사/잡담/일회성 날씨 질문뿐이라면 {\"skip\": true} 만 반환하십시오.\n"
                "- 비밀번호, API 키, 토큰, 계좌번호 등 민감 정보는 절대 포함하지 마십시오.\n"
                "- 형식: {\"skip\": false, \"summary\": \"1~2문장 한국어 핵심 요약\", \"keywords\": [\"키워드1\", \"키워드2\", \"키워드3\"]}\n\n"
                f"[과거 대화]\n{transcript}"
            )
            raw = (await llm_call(prompt) or "").strip()
            # JSON 블록 추출
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            if not m:
                return None
            parsed = json.loads(m.group(0))
            if parsed.get("skip") is True:
                return None
            summary = str(parsed.get("summary") or "").strip()
            if len(summary) < 8:
                return None
            keywords = parsed.get("keywords") if isinstance(parsed.get("keywords"), list) else []
            ep = self.add_episode(summary=summary, keywords=keywords, turn_count=len(batch))
            print(f"[EpisodicMemory] 장기 기억 1건 자동 압축 저장: {summary[:60]}")
            return ep
        except Exception as e:
            print(f"[EpisodicMemory Warning] 장기 기억 압축 생략: {e}")
            return None
        finally:
            with _ep_lock:
                self._consolidating = False

    def recall(self, query: str = "", max_recent: int = 5, max_relevant: int = 3) -> List[Dict[str, Any]]:
        """현재 질문과 관련된 과거 에피소드 + 최신 에피소드를 중복 없이 회상합니다."""
        if not self.episodes:
            return []

        selected: List[Dict[str, Any]] = []
        seen_ids = set()

        # 1. 질문 키워드와 일치하는 관련 에피소드 우선 회상
        q_tokens = set(_tokenize(query))
        if q_tokens:
            scored = []
            for ep in self.episodes:
                hay = f"{ep.get('summary', '')} {' '.join(ep.get('keywords', []))}".lower()
                ep_tokens = set(_tokenize(hay))
                score = len(q_tokens & ep_tokens) * 2 + sum(1 for qt in q_tokens if qt in hay)
                if score > 0:
                    scored.append((score, ep))
            scored.sort(key=lambda x: x[0], reverse=True)
            for _, ep in scored[:max_relevant]:
                eid = ep.get("id")
                if eid not in seen_ids:
                    seen_ids.add(eid)
                    selected.append(ep)

        # 2. 최근 에피소드 보강
        for ep in reversed(self.episodes[-max_recent:]):
            eid = ep.get("id")
            if eid not in seen_ids:
                seen_ids.add(eid)
                selected.append(ep)

        # 날짜순 정렬
        selected.sort(key=lambda e: e.get("created_at", ""))
        return selected

    def build_recall_context(self, query: str = "") -> str:
        """피루 시스템 프롬프트에 삽입할 간결한 장기 에피소드 기억 블록을 생성합니다."""
        recalled = self.recall(query=query)
        if not recalled:
            return ""
        lines = [
            f"- [{ep.get('date', '')}] {ep.get('summary', '')}"
            for ep in recalled
        ]
        return "[장기 에피소드 기억 (과거 핵심 맥락)]\n" + "\n".join(lines)


episodic_memory = EpisodicMemoryStore()
