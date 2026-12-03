"""
core/presence.py
[5-7] 피루 상태(Presence) 추적기 — 반응형 아바타 UI의 단일 진실 공급원

- 활동(activity): thinking(생각 중) · tool(도구 실행 중) · speaking(말하는 중) · listening(듣는 중) — 동시에 여러 개 가능
- 순간 감정(transient): happy(완료!) · alert(알림) · error(문제 발생) — 몇 초 뒤 자동 해제
- 배경 상태(ambient): focus(뽀모도로 집중·딥 워크) · break(휴식) · sleep(새벽) · idle(대기)
가장 우선순위가 높은 하나를 '현재 상태'로 정하고, 바뀔 때마다 등록된 브로드캐스터(WebSocket)로 알립니다.

허브 서버 프로세스에서는 직접 갱신하고, 음성 클라이언트처럼 다른 프로세스에서는 report()가
허브의 POST /presence/report 로 전달합니다 (실패해도 조용히 무시 — 아바타는 부가 기능).
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import queue
import threading
import time
import urllib.request
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

# 상태 → (기본 문구, 우선순위)
STATES: Dict[str, Tuple[str, int]] = {
    "speaking": ("말하는 중", 90),
    "tool": ("도구 실행 중", 80),
    "listening": ("듣는 중", 75),
    "thinking": ("생각 중", 70),
    "alert": ("알림", 60),
    "error": ("앗, 문제가 생겼어요", 55),
    "happy": ("완료!", 50),
    "focus": ("집중 모드", 30),
    "break": ("휴식 중", 25),
    "sleep": ("자는 중", 10),
    "idle": ("대기 중", 0),
}
ACTIVITY_KINDS = ("speaking", "tool", "listening", "thinking")
TRANSIENT_KINDS = ("alert", "error", "happy")
REMOTE_KINDS = ("speaking", "listening")   # 다른 프로세스가 보고할 수 있는 활동
LINGER_SEC = 0.7      # 문장 사이 짧은 공백에 상태가 깜빡이지 않도록 종료를 잠시 늦춤
REMOTE_TTL_SEC = 120  # 원격 보고가 끊겨도(클라이언트 종료) 상태가 남지 않도록 자동 만료
AMBIENT_REFRESH_SEC = 5.0

# 도구 이름 키워드 → 말풍선 문구
TOOL_LABELS = (
    ("weather", "🌤️ 날씨 확인 중"), ("outfit", "🧥 외출 코디 고르는 중"), ("calendar", "📅 일정 확인 중"),
    ("todo", "✅ 할 일 정리 중"), ("timer", "⏰ 타이머 설정 중"), ("browser", "🌐 웹 검색 중"), ("search", "🔎 검색 중"),
    ("smart_home", "🏠 스마트홈 제어 중"), ("smart_tv", "📺 TV 제어 중"), ("email", "📧 메일 확인 중"),
    ("notion", "📝 노션 정리 중"), ("github", "🐙 GitHub 확인 중"), ("google_workspace", "📂 구글 문서 작업 중"),
    ("knowledge", "📚 지식 금고 찾는 중"), ("conversation_history", "🗂️ 지난 대화 찾는 중"), ("finance", "💰 가계부 정리 중"),
    ("parcel", "📦 택배 조회 중"), ("study", "📖 복습 퀴즈 준비 중"), ("career", "💼 면접 코치 준비 중"),
    ("routine", "🔁 루틴 실행 중"), ("geofence", "📍 위치 확인 중"), ("teleport", "📲 폰으로 보내는 중"),
    ("clipboard", "📋 클립보드 정리 중"), ("file_organizer", "🗃️ 파일 정리 중"), ("system_monitor", "🖥️ PC 상태 점검 중"),
    ("window_layout", "🪟 창 배치 중"), ("pc_controller", "🖱️ PC 조작 중"), ("screen", "👀 화면 읽는 중"),
    ("wellness", "💪 건강 기록 중"), ("meeting", "🎙️ 회의록 정리 중"), ("web_archiver", "🗄️ 웹 페이지 저장 중"),
)


def tool_label(name: str) -> str:
    low = (name or "").lower()
    for key, label in TOOL_LABELS:
        if key in low:
            return label
    return f"🔧 {name} 실행 중" if name else "🔧 도구 실행 중"


def default_ambient(now: Optional[datetime] = None) -> Tuple[str, str]:
    """뽀모도로·딥 워크·시간대로 배경 상태를 계산합니다 (허브 프로세스에서만 호출)."""
    now = now or datetime.now()
    try:
        from tools.plugins import timer_tool
        timers = timer_tool.get_active_timers()
    except Exception:
        timers = []
    focus = [t for t in timers if str(t.get("id", "")).startswith("pomo-focus-")]
    brk = [t for t in timers if str(t.get("id", "")).startswith("pomo-break-")]
    if focus:
        mins = max(1, int(min(t["remaining_seconds"] for t in focus) // 60) + 1)
        return "focus", f"🍅 집중 {mins}분 남음"
    if brk:
        mins = max(1, int(min(t["remaining_seconds"] for t in brk) // 60) + 1)
        return "break", f"☕ 휴식 {mins}분 남음"
    try:
        from core.deep_work import deep_work_shield
        if getattr(deep_work_shield, "active", False):
            return "focus", "🛡️ 딥 워크 중"
    except Exception:
        pass
    if 1 <= now.hour < 6:
        return "sleep", "💤 새벽이에요"
    return "idle", ""


class Presence:
    def __init__(self, ambient_provider: Callable[[], Tuple[str, str]] = default_ambient):
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self._active: Dict[int, Dict[str, Any]] = {}
        self._keyed: Dict[str, int] = {}          # report() 키 → 토큰
        self._linger: Dict[str, Tuple[float, str]] = {}
        self._transient: Optional[Tuple[str, float, str]] = None
        self._ambient: Tuple[str, str] = ("idle", "")
        self._ambient_ts = 0.0
        self._ambient_provider = ambient_provider
        self._tool_ok_ts = 0.0
        self._last_sig: Optional[str] = None
        self._since = time.time()
        self._listeners: list = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._tick_task: Optional[asyncio.Task] = None
        self.is_hub = False
        self.remote_url = ""
        self.remote_token = ""
        self._report_q: Optional["queue.Queue[Dict[str, Any]]"] = None
        self.sent_reports = 0

    # ---------------- 허브 연결 ----------------
    def bind_hub(self, loop: asyncio.AbstractEventLoop, broadcaster: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        self.is_hub = True
        self._loop = loop
        if broadcaster not in self._listeners:
            self._listeners.append(broadcaster)
        self.refresh_ambient(force=True)
        if self._tick_task is None or self._tick_task.done():
            self._tick_task = loop.create_task(self._tick())

    async def _tick(self):
        while True:
            await asyncio.sleep(1.0)
            try:
                self.refresh_ambient()
                self._expire_remote()
                self._maybe_notify()
            except Exception as e:  # 아바타 문제로 서버가 흔들리지 않도록
                print(f"[Presence Warning] {e}")

    def refresh_ambient(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._ambient_ts < AMBIENT_REFRESH_SEC:
            return
        self._ambient_ts = now
        try:
            amb = self._ambient_provider()
        except Exception:
            amb = ("idle", "")
        with self._lock:
            self._ambient = amb if amb and amb[0] in STATES else ("idle", "")

    # ---------------- 활동 ----------------
    def begin(self, kind: str, detail: str = "", source: str = "", remote: bool = False) -> int:
        if kind not in ACTIVITY_KINDS:
            raise ValueError(f"unknown activity: {kind}")
        with self._lock:
            token = next(self._ids)
            self._active[token] = {"kind": kind, "detail": detail, "source": source, "ts": time.time(), "remote": remote}
            self._linger.pop(kind, None)
        self._maybe_notify()
        return token

    def end(self, token: Optional[int], ok: Optional[bool] = None) -> None:
        if token is None:
            return
        with self._lock:
            info = self._active.pop(token, None)
            if not info:
                return
            kind = info["kind"]
            if not any(a["kind"] == kind for a in self._active.values()):
                self._linger[kind] = (time.time() + LINGER_SEC, info["detail"])
            if kind == "tool":
                if ok is False:
                    self._transient = ("error", time.time() + 3.0, info["detail"].replace(" 중", " 실패"))
                elif ok:
                    self._tool_ok_ts = time.time()
            elif kind == "thinking" and ok is not False and self._tool_ok_ts >= info["ts"]:
                self._transient = ("happy", time.time() + 2.2, "")  # 도구를 써서 일을 끝냈을 때
        self._maybe_notify()
        if self._loop and self.is_hub:
            try:
                self._loop.call_soon_threadsafe(self._loop.call_later, LINGER_SEC + 0.05, self._maybe_notify)
            except RuntimeError:
                pass

    def flash(self, kind: str, detail: str = "", seconds: float = 3.0) -> None:
        if kind not in TRANSIENT_KINDS:
            raise ValueError(f"unknown transient: {kind}")
        with self._lock:
            self._transient = (kind, time.time() + seconds, detail)
        self._maybe_notify()

    def set_flag(self, kind: str, on: bool, detail: str = "", key: str = "remote") -> None:
        """다른 프로세스·원격 보고용 on/off 플래그 (같은 키는 하나의 활동으로 취급)."""
        k = f"{key}:{kind}"
        with self._lock:
            tok = self._keyed.pop(k, None)
        if tok is not None:
            self.end(tok)
        if on:
            new = self.begin(kind, detail, source=key, remote=True)
            with self._lock:
                self._keyed[k] = new

    def _expire_remote(self) -> None:
        now = time.time()
        with self._lock:
            stale = [k for k, tok in self._keyed.items()
                     if tok in self._active and now - self._active[tok]["ts"] > REMOTE_TTL_SEC]
        for k in stale:
            with self._lock:
                tok = self._keyed.pop(k, None)
            self.end(tok)

    def activity(self, kind: str, detail: str = "", source: str = ""):
        presence = self

        class _Ctx:
            def __enter__(self_inner):
                self_inner.token = presence.begin(kind, detail, source)
                self_inner.ok = None
                return self_inner

            def __exit__(self_inner, exc_type, exc, tb):
                presence.end(self_inner.token, ok=False if exc_type else self_inner.ok)
                return False
        return _Ctx()

    # ---------------- 현재 상태 ----------------
    def snapshot(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            cands = []
            for a in self._active.values():
                cands.append((STATES[a["kind"]][1], a["ts"], a["kind"], a["detail"]))
            for kind, (until, detail) in list(self._linger.items()):
                if until > now:
                    cands.append((STATES[kind][1], until, kind, detail))
                else:
                    self._linger.pop(kind, None)
            if self._transient and self._transient[1] > now:
                kind, until, detail = self._transient
                cands.append((STATES[kind][1], until, kind, detail))
            else:
                self._transient = None
            amb_kind, amb_detail = self._ambient
            cands.append((STATES[amb_kind][1], 0.0, amb_kind, amb_detail))
            cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
            _, _, state, detail = cands[0]
            activities = sorted({a["kind"] for a in self._active.values()}, key=lambda k: -STATES[k][1])
            return {
                "state": state,
                "label": STATES[state][0],
                "detail": detail or "",
                "ambient": amb_kind,
                "ambient_detail": amb_detail,
                "activities": activities,
                "since": self._since,
                "ts": now,
            }

    def _maybe_notify(self) -> None:
        snap = self.snapshot()
        sig = json.dumps([snap["state"], snap["detail"], snap["ambient"], snap["ambient_detail"]], ensure_ascii=False)
        with self._lock:
            if sig == self._last_sig:
                return
            self._last_sig = sig
            self._since = time.time()
        snap["since"] = self._since
        if not self._listeners or not self._loop:
            return
        for cb in list(self._listeners):
            try:
                self._loop.call_soon_threadsafe(self._schedule, cb, snap)
            except RuntimeError:
                pass

    def _schedule(self, cb, snap):
        async def _run():
            try:
                await cb(snap)
            except Exception as e:
                print(f"[Presence Warning] 브로드캐스트 실패: {e}")
        asyncio.ensure_future(_run())

    # ---------------- 다른 프로세스에서 보고 ----------------
    def report(self, kind: str, active: bool, detail: str = "", key: str = "voice") -> None:
        """허브 프로세스면 바로 반영, 아니면 허브로 HTTP 전달 (비차단 · 실패 무시)."""
        if kind not in REMOTE_KINDS:
            return
        if self.is_hub:
            self.set_flag(kind, active, detail, key=key)
            return

        # 켜짐/꺼짐 순서가 뒤바뀌지 않도록 단일 전송 스레드 + 큐로 순서대로 보냄
        with self._lock:
            if self._report_q is None:
                self._report_q = queue.Queue()
                threading.Thread(target=self._report_worker, daemon=True).start()
        self._report_q.put({"kind": kind, "active": bool(active), "detail": (detail or "")[:60], "source": key})

    def _report_worker(self) -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 로컬 허브 직접 연결
        while True:
            item = self._report_q.get()
            try:
                url, token = self.remote_url, self.remote_token
                if not url:
                    from core.config import settings
                    url = f"http://127.0.0.1:{settings.SERVER_PORT}"
                    token = settings.PIRU_ACCESS_TOKEN
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                req = urllib.request.Request(url.rstrip("/") + "/presence/report", method="POST", headers=headers,
                                             data=json.dumps(item, ensure_ascii=False).encode("utf-8"))
                opener.open(req, timeout=1.5).close()
            except Exception:
                pass
            finally:
                self.sent_reports += 1


presence = Presence()


def track_thinking(fn):
    """PiruBrain.think_and_reply_stream 데코레이터: 답변 생성 동안 '생각 중' 상태."""
    @functools.wraps(fn)
    async def wrapper(self, user_message: str, session_id: str = "default", *args, **kwargs):
        token = presence.begin("thinking", source=str(session_id))
        ok = True
        try:
            async for chunk in fn(self, user_message, session_id, *args, **kwargs):
                yield chunk
        except BaseException:
            ok = False
            raise
        finally:
            presence.end(token, ok=ok)
    return wrapper
