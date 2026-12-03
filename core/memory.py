"""
core/memory.py
피루(Piru)의 영구 기억(Long-term Memory) 관리 모듈입니다.
모든 디바이스(터미널, 웹 브라우저, 스마트폰, 갤럭시 워치)가 하나의 공용 사용자 프로필과 취향을 공유합니다.
"""

import json
import threading
import time
from pathlib import Path
from typing import Dict, List, Any
from core.config import settings

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MEMORY_FILE = DATA_DIR / "memory.json"
UNIFIED_SESSION = "__unified__"
_mem_lock = threading.Lock()

class MemoryManager:
    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.last_activity_ts: float = 0.0
        self.data: Dict[str, Any] = {
            "user_profile": {
                "name": settings.USER_NAME,
                "notes": "피루를 처음 생성한 소중한 파트너",
                "preferences": {}
            },
            "conversations": {}
        }
        self.load()

    def load(self):
        if MEMORY_FILE.exists():
            try:
                with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                    saved_data = json.load(f)
                    self.data.update(saved_data)
            except Exception as e:
                print(f"[MemoryManager Warning] 메모리 로드 실패: {e}")
        else:
            self.save()

    def save(self):
        """원자적 저장(.tmp -> replace)으로 동시 쓰기·강제 종료 시 JSON 손실을 방지합니다."""
        with _mem_lock:
            try:
                tmp = MEMORY_FILE.with_suffix(".json.tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                tmp.replace(MEMORY_FILE)
            except Exception as e:
                print(f"[MemoryManager Error] 메모리 저장 실패: {e}")

    # --- 전 기기 공유 공용 기억 (Global Preferences) ---
    def get_user_profile(self) -> Dict[str, Any]:
        return self.data.get("user_profile", {})

    def get_preference(self, key: str) -> Any:
        return self.data.get("user_profile", {}).get("preferences", {}).get(key)

    def set_preference(self, key: str, value: Any):
        """사용자의 취향이나 정보를 공용 메모리에 즉시 영구 저장합니다."""
        if "preferences" not in self.data["user_profile"]:
            self.data["user_profile"]["preferences"] = {}
        self.data["user_profile"]["preferences"][key] = value
        self.save()

    def update_user_notes(self, notes: str):
        self.data["user_profile"]["notes"] = notes
        self.save()

    # --- [5-7] 대화 아카이브 & 주제 스레드 ---
    @property
    def archive(self):
        """전체 대화 영구 보관소(SQLite). 최초 접근 시 기존 통합 대화 20턴을 1회 이관합니다."""
        from core.conversation_archive import get_archive, MAIN_THREAD_ID
        arc = get_archive()
        if not self.data.get("archive_migrated"):
            try:
                if arc.count_messages(MAIN_THREAD_ID) == 0:
                    for t in self.data.get("conversations", {}).get(UNIFIED_SESSION, []):
                        arc.add_message(MAIN_THREAD_ID, t.get("role", "user"), t.get("text", ""), t.get("device", ""))
                self.data["archive_migrated"] = True
                self.save()
            except Exception as e:
                print(f"[MemoryManager Warning] 대화 아카이브 이관 실패: {e}")
        return arc

    def get_active_thread(self, session_id: str) -> str:
        """기기별 현재 스레드 ID. 없거나 보관/삭제된 스레드면 'main'(통합 대화)."""
        from core.conversation_archive import MAIN_THREAD_ID
        tid = self.data.get("active_threads", {}).get(session_id or "")
        if not tid or tid == MAIN_THREAD_ID:
            return MAIN_THREAD_ID
        th = self.archive.get_thread(tid)
        return tid if th and not th["archived"] else MAIN_THREAD_ID

    def set_active_thread(self, session_id: str, thread_id: str) -> str:
        from core.conversation_archive import MAIN_THREAD_ID
        th = self.archive.get_thread(thread_id) if thread_id else None
        tid = thread_id if th and not th["archived"] else MAIN_THREAD_ID
        active = self.data.setdefault("active_threads", {})
        if active.get(session_id) != tid:
            active[session_id] = tid
            self.save()
        return tid

    def thread_hint(self, session_id: str) -> str:
        """주제 스레드에서 대화 중이면 시스템 프롬프트에 붙일 짧은 맥락 안내."""
        bucket = self._resolve_bucket(session_id)
        if not bucket.startswith("thread:"):
            return ""
        th = self.archive.get_thread(bucket[7:])
        if not th:
            return ""
        return (
            f"\n[현재 대화 스레드] '{th['title']}' (주제: {th['topic_label']}) — 사용자가 이 주제 전용 스레드에서 대화 중입니다. "
            "이 스레드의 대화 맥락에 집중해 답하고, 다른 스레드의 과거 내용이 필요하면 conversation_history 도구로 검색하십시오."
        )

    # --- 대화 히스토리 (전 기기 통합 최근 맥락 공유) ---
    def _resolve_bucket(self, session_id: str) -> str:
        """테스트 세션(__test*)은 격리하고, 주제 스레드를 고른 기기는 그 스레드로,
        그 외 실제 사용자 창구(웹/스팟라이트/모바일)는 단일 통합 타임라인으로 보냅니다."""
        if session_id and session_id.startswith("__test"):
            return session_id
        tid = self.data.get("active_threads", {}).get(session_id or "")
        if tid and tid != "main":
            active = self.get_active_thread(session_id)
            if active != "main":
                return f"thread:{active}"
        return UNIFIED_SESSION

    def get_history(self, session_id: str) -> List[Dict[str, str]]:
        bucket = self._resolve_bucket(session_id)
        if bucket.startswith("thread:"):
            return self.archive.recent_context(bucket[7:], limit=20)
        convs = self.data.setdefault("conversations", {})
        if bucket == UNIFIED_SESSION and not convs.get(UNIFIED_SESSION):
            # 최초 1회 기존 web_browser 대화 맥락을 통합 타임라인으로 자연스럽게 승계
            if convs.get("web_browser"):
                convs[UNIFIED_SESSION] = list(convs["web_browser"][-20:])
        return convs.get(bucket, [])

    def append_turn(self, session_id: str, role: str, text: str, max_turns: int = 20):
        bucket = self._resolve_bucket(session_id)
        if bucket.startswith("thread:"):
            tid = bucket[7:]
            try:
                self.archive.add_message(tid, role, text, session_id)
                window = self.archive.recent_context(tid, limit=max_turns + 1)
                if len(window) > max_turns:  # 맥락 창에서 밀려난 턴은 장기 일화 기억으로 요약 대기
                    from core.episodic_memory import episodic_memory
                    episodic_memory.enqueue_turns(window[:1])
            except Exception as e:
                print(f"[MemoryManager Warning] 스레드 대화 저장 실패: {e}")
            if role == "user":
                self.last_activity_ts = time.time()
            return
        if bucket == UNIFIED_SESSION:
            try:
                from core.conversation_archive import MAIN_THREAD_ID
                self.archive.add_message(MAIN_THREAD_ID, role, text, session_id)
            except Exception as e:
                print(f"[MemoryManager Warning] 대화 아카이브 저장 실패: {e}")
        convs = self.data.setdefault("conversations", {})
        if bucket not in convs:
            convs[bucket] = []
        convs[bucket].append({"role": role, "text": text, "device": session_id})
        if len(convs[bucket]) > max_turns:
            evicted = convs[bucket][:-max_turns]
            convs[bucket] = convs[bucket][-max_turns:]
            if bucket == UNIFIED_SESSION and evicted:
                try:
                    from core.episodic_memory import episodic_memory
                    episodic_memory.enqueue_turns(evicted)
                except Exception:
                    pass
        if role == "user" and bucket == UNIFIED_SESSION:
            self.last_activity_ts = time.time()
        self.save()

    def clear_history(self, session_id: str):
        """'새 대화': LLM 맥락만 비웁니다. 아카이브의 전체 기록은 그대로 남아 검색·내보내기가 가능합니다."""
        bucket = self._resolve_bucket(session_id)
        if bucket.startswith("thread:"):
            tid = bucket[7:]
            old_turns = self.archive.recent_context(tid, limit=20)
            if len(old_turns) >= 4:
                try:
                    from core.episodic_memory import episodic_memory
                    episodic_memory.enqueue_turns(old_turns)
                except Exception:
                    pass
            self.archive.reset_context(tid)
            return
        if bucket == UNIFIED_SESSION:
            try:
                from core.conversation_archive import MAIN_THREAD_ID
                self.archive.reset_context(MAIN_THREAD_ID)
            except Exception:
                pass
        if bucket in self.data.get("conversations", {}):
            old_turns = list(self.data["conversations"].get(bucket) or [])
            if bucket == UNIFIED_SESSION and len(old_turns) >= 4:
                try:
                    from core.episodic_memory import episodic_memory
                    episodic_memory.enqueue_turns(old_turns)
                except Exception:
                    pass
            self.data["conversations"][bucket] = []
            self.save()

memory = MemoryManager()
