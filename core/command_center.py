"""
core/command_center.py
[5-7] 통합 라이프 커맨드 센터 (웹 대시보드 오른쪽 위젯 사이드바) 데이터 집계

한 번의 호출로 오늘 일정 · 할 일 · 뽀모도로/타이머 · 딥 워크 · 워치 건강 · 날씨 · 최근 하루 마감을 모읍니다.
- 일정은 데스크탑 HUD가 갱신하는 data/calendar_cache.json을 읽기만 합니다 (구글 API 호출·OAuth 창 없음).
- 날씨는 Open-Meteo 조회 결과를 10분 캐시합니다 (실패 시 마지막 정상 값을 '이전 값'으로 표시).
- 할 일 체크/추가/삭제는 todo_tool의 공용 함수(고유 ID 기준)로 처리해 채팅 도구와 같은 파일을 씁니다.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

WEATHER_TTL_SEC = 600
ONGOING_WINDOW_MIN = 60
MAX_TASK_CHARS = 200
_weather_cache: Dict[str, Any] = {"ts": 0.0, "data": None}


# ---------------- 오늘 일정 ----------------
def calendar_today(now: Optional[datetime] = None) -> Dict[str, Any]:
    from core import proactive_daemon as pd

    now = now or datetime.now()
    path = pd.CALENDAR_CACHE_FILE
    if not path.exists():
        return {"connected": False, "events": [], "next": None, "updated_at": None}
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"connected": False, "events": [], "next": None, "updated_at": None, "error": "캘린더 캐시를 읽지 못했습니다."}

    day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
    raw: List[Dict[str, Any]] = []
    month_val = cache.get(month) if isinstance(cache, dict) else None
    if isinstance(month_val, dict):  # HUD 형식 (종일 일정 포함)
        for ev in month_val.get(day) or []:
            if isinstance(ev, dict):
                raw.append({"summary": str(ev.get("summary") or "예정된 일정"), "time": str(ev.get("time") or "종일")})
    else:  # 레거시 형식 (시간 있는 일정만)
        for summary, start in pd.ProactiveDaemon._iter_cached_events(cache):
            if start.strftime("%Y-%m-%d") == day:
                raw.append({"summary": summary, "time": start.strftime("%H:%M")})

    events = []
    for ev in raw:
        item = {"summary": ev["summary"][:80], "time": ev["time"], "start_ts": None, "status": "allday"}
        if ":" in ev["time"]:
            try:
                start = datetime.strptime(f"{day} {ev['time']}", "%Y-%m-%d %H:%M")
                item["start_ts"] = start.timestamp()
                if start > now:
                    item["status"] = "upcoming"
                elif now < start + timedelta(minutes=ONGOING_WINDOW_MIN):
                    item["status"] = "ongoing"
                else:
                    item["status"] = "past"
            except ValueError:
                pass
        events.append(item)
    events.sort(key=lambda e: (e["start_ts"] is not None, e["start_ts"] or 0))
    nxt = next((e for e in events if e["status"] == "upcoming"), None)
    return {
        "connected": True,
        "events": events,
        "next": nxt,
        "updated_at": datetime.fromtimestamp(path.stat().st_mtime).strftime("%H:%M"),
    }


# ---------------- 할 일 ----------------
_TASK_START = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)\s*(?:[~～〜–—|\-]|$|\s)")


def _ordered_pending(todos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def key(todo):
        position = todo.get("display_position")
        if isinstance(position, int) and position >= 0:
            return (0, position)
        clock = _TASK_START.match(todo["task"].lstrip())
        return (1, int(clock[1]) * 60 + int(clock[2])) if clock else (2, 0)

    return sorted((t for t in todos if not t.get("completed")), key=key)


def todos_snapshot(now: Optional[datetime] = None) -> Dict[str, Any]:
    from tools.plugins import todo_tool

    with todo_tool.todo_transaction():
        return _todos_snapshot(todo_tool.load_todos(), now)


def _todos_snapshot(todos, now=None):
    today = (now or datetime.now()).strftime("%Y-%m-%d")
    pending = [{"id": t["id"], "task": t["task"], "created_at": t.get("created_at", "")} for t in _ordered_pending(todos)]
    done_today = [
        {"id": t["id"], "task": t["task"], "completed_at": t.get("completed_at", "")}
        for t in todos
        if t.get("completed") and str(t.get("completed_at", "")).startswith(today)
    ]
    return {"pending": pending, "done_today": done_today}


def todo_action(action: str, todo_id: Optional[int] = None, task: str = "",
                target_id: Optional[int] = None, after: bool = False) -> Dict[str, Any]:
    from tools.plugins import todo_tool

    with todo_tool.todo_transaction():
        return _todo_action_locked(action, todo_id, task, target_id, after)


def _todo_action_locked(action, todo_id, task, target_id, after):
    from tools.plugins import todo_tool

    todos = todo_tool.load_todos()
    act = (action or "").lower()
    if act == "add":
        clean = " ".join((task or "").split())[:MAX_TASK_CHARS]
        if not clean:
            raise ValueError("할 일 내용을 입력해 주세요.")
        todos.append({
            "id": todo_tool.next_todo_id(todos),
            "task": clean,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "completed": False,
        })
    elif act == "time_order":
        for todo in todos:
            todo.pop("display_position", None)
    elif act == "move":
        ordered = _ordered_pending(todos)
        by_id = {t["id"]: t for t in ordered}
        if todo_id not in by_id or target_id not in by_id:
            raise KeyError("이동할 할 일이 목록에 없습니다.")
        if todo_id != target_id:
            source, target = by_id[todo_id], by_id[target_id]
            ordered.remove(source)
            ordered.insert(ordered.index(target) + int(after), source)
            for position, todo in enumerate(ordered):
                todo["display_position"] = position
            for todo in todos:
                if todo.get("completed"):
                    todo.pop("display_position", None)
    else:
        target = next((t for t in todos if t.get("id") == todo_id), None)
        if not target:
            raise KeyError("해당 할 일을 찾을 수 없습니다 (이미 삭제되었을 수 있음).")
        if act == "toggle":
            target["completed"] = not target.get("completed", False)
            if target["completed"]:
                target["completed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            else:
                target.pop("completed_at", None)
        elif act == "delete":
            todos = [t for t in todos if t is not target]
        else:
            raise ValueError(f"지원하지 않는 동작: {action}")
    todo_tool.save_todos(todos)
    return _todos_snapshot(todos)


# ---------------- 타이머 · 뽀모도로 · 딥 워크 ----------------
def timers_snapshot() -> Dict[str, Any]:
    from tools.plugins import timer_tool
    from core.deep_work import deep_work_shield

    started = {t.get("id"): t.get("started_at") for t in timer_tool._load_timers()}
    timers = []
    for t in timer_tool.get_active_timers():
        tid = str(t["id"])
        kind = "focus" if tid.startswith("pomo-focus-") else "break" if tid.startswith("pomo-break-") else "timer"
        timers.append({
            "id": tid,
            "memo": t["memo"],
            "kind": kind,
            "expires_at": t["expires_at"],
            "started_at": started.get(tid),
            "remaining_seconds": t["remaining_seconds"],
        })
    try:
        dw = deep_work_shield.get_status()
    except Exception:
        dw = {"active": False}
    return {"timers": timers, "pomodoro_active": any(t["kind"] in ("focus", "break") for t in timers), "deep_work": dw}


async def timer_action(action: str, minutes: int = 25, break_minutes: int = 5, timer_id: str = "", memo: str = "") -> Dict[str, Any]:
    from tools.registry import registry
    from tools.plugins import timer_tool

    act = (action or "").lower()
    if act == "pomodoro":
        minutes = max(1, min(int(minutes or 25), 180))
        break_minutes = max(1, min(int(break_minutes or 5), 60))
        res = await registry.execute_tool(
            "timer_alarm",
            {"action": "set", "mode": "pomodoro", "duration": f"{minutes}분", "break_minutes": break_minutes, "memo": (memo or "")[:40]},
        )
        ok = isinstance(res, dict) and res.get("status") == "success"
        message = (
            f"🍅 {minutes}분 집중 시작 (휴식 {break_minutes}분) · 딥 워크 차단 ON"
            if ok else (res.get("message") if isinstance(res, dict) else str(res))
        )
    elif act == "cancel_pomodoro":
        ids = [t["id"] for t in timer_tool.get_active_timers() if str(t["id"]).startswith("pomo-")]
        n = sum(timer_tool.cancel_timers(timer_id=tid) for tid in ids)
        message = "뽀모도로를 종료했습니다 (딥 워크 차단도 해제)." if n else "진행 중인 뽀모도로가 없습니다."
    elif act == "cancel":
        if not timer_id:
            raise ValueError("취소할 타이머를 지정해 주세요.")
        n = timer_tool.cancel_timers(timer_id=timer_id)
        message = "타이머를 취소했습니다." if n else "이미 끝났거나 없는 타이머입니다."
    else:
        raise ValueError(f"지원하지 않는 동작: {action}")
    snap = timers_snapshot()
    snap["message"] = message
    return snap


# ---------------- 워치 건강 ----------------
def health_snapshot(now: Optional[datetime] = None) -> Dict[str, Any]:
    from core.health_store import health_store

    now = now or datetime.now()
    latest = dict(health_store.get_latest() or {})
    if not latest:
        return {"available": False}
    history = health_store.get_history(limit=7)
    return {
        "available": True,
        "is_today": latest.get("date") == now.strftime("%Y-%m-%d"),
        "steps": latest.get("steps"),
        "heart_rate_bpm": latest.get("heart_rate_bpm"),
        "sleep_score": latest.get("sleep_score"),
        "sleep_hours": latest.get("sleep_hours"),
        "stress_level": latest.get("stress_level"),
        "updated_at": latest.get("updated_at", ""),
        "steps_week": [{"date": h.get("date", ""), "steps": h.get("steps")} for h in history],
    }


# ---------------- 날씨 (10분 캐시) ----------------
WEATHER_KEYS = (
    "location", "condition", "temperature_c", "feels_like_c", "humidity_percent", "today_max_c", "today_min_c",
    "rain_probability_percent", "pm10", "pm10_grade", "pm2_5", "pm2_5_grade", "observed_at",
)


async def weather_snapshot(force: bool = False) -> Dict[str, Any]:
    from tools.registry import registry

    now = time.time()
    cached = _weather_cache.get("data")
    if cached and not force and now - _weather_cache["ts"] < WEATHER_TTL_SEC:
        return cached
    try:
        res = await registry.execute_tool("weather_tool", {}, quiet=True)  # 위젯 새로고침은 아바타 상태에 반영 안 함
    except Exception as e:
        res = {"status": "error", "message": str(e)}
    if isinstance(res, dict) and res.get("status") == "success":
        data = {k: res.get(k) for k in WEATHER_KEYS}
        data.update({"available": True, "stale": False, "fetched_at": datetime.now().strftime("%H:%M")})
        _weather_cache.update(ts=now, data=data)
        return data
    if cached:
        stale = dict(cached, stale=True)
        _weather_cache.update(ts=now - WEATHER_TTL_SEC + 120, data=cached)  # 2분 뒤 재시도
        return stale
    _weather_cache["ts"] = now - WEATHER_TTL_SEC + 120
    return {"available": False, "message": "날씨 정보를 불러오지 못했습니다."}


# ---------------- 퀵 메모 (데스크탑 HUD) ----------------
MEMO_SUBDIR = "퀵메모"
MAX_MEMO_CHARS = 500
_MEMO_LINE = re.compile(r"^- (\d{2}:\d{2}) (.*)$")
_memo_lock = threading.Lock()


def _memo_dir(knowledge_dir: Optional[Path] = None) -> Path:
    if knowledge_dir is None:
        from core.vector_store import KNOWLEDGE_DIR as knowledge_dir
    return Path(knowledge_dir) / MEMO_SUBDIR


def memo_file_for(day: datetime, knowledge_dir: Optional[Path] = None) -> Path:
    return _memo_dir(knowledge_dir) / f"{day.strftime('%Y-%m-%d')}_퀵메모.md"


def save_quick_memo(text: str, now: Optional[datetime] = None, knowledge_dir: Optional[Path] = None) -> Path:
    """한 줄 메모를 지식 금고의 날짜별 퀵메모 노트에 시각과 함께 추가합니다 (RAG 검색 대상)."""
    clean = " ".join((text or "").split())[:MAX_MEMO_CHARS]
    if not clean:
        raise ValueError("메모 내용을 입력해 주세요.")
    now = now or datetime.now()
    path = memo_file_for(now, knowledge_dir)
    with _memo_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            weekday = "월화수목금토일"[now.weekday()]
            path.write_text(f"# {now.strftime('%Y-%m-%d')} ({weekday}) 퀵 메모\n\n- 태그: #퀵메모\n\n", encoding="utf-8")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"- {now.strftime('%H:%M')} {clean}\n")
    return path


def today_memos(now: Optional[datetime] = None, limit: int = 5, knowledge_dir: Optional[Path] = None) -> Dict[str, Any]:
    now = now or datetime.now()
    path = memo_file_for(now, knowledge_dir)
    items: List[Dict[str, str]] = []
    if path.exists():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                m = _MEMO_LINE.match(line)
                if m:
                    items.append({"time": m.group(1), "text": m.group(2)})
        except Exception:
            pass
    return {"count": len(items), "items": items[-limit:], "file": path.name}


def hud_snapshot() -> Dict[str, Any]:
    """데스크탑 HUD 위젯용 경량 스냅샷 (할 일 · 타이머 · 오늘 퀵 메모). 날씨·캘린더 조회 없음."""
    out: Dict[str, Any] = {"server_time": time.time()}
    for key, fn in (("todos", todos_snapshot), ("timers", timers_snapshot), ("memos", today_memos)):
        try:
            out[key] = fn()
        except Exception as e:
            out[key] = {"error": str(e)[:120]}
    return out


# ---------------- 하루 마감 ----------------
def daily_close_snapshot(now: Optional[datetime] = None) -> Dict[str, Any]:
    from core.workflows.daily_checkin_flow import daily_checkin_flow

    now = now or datetime.now()
    recent = daily_checkin_flow.get_recent(limit=1)
    last = recent[-1] if recent else None
    return {
        "last": {"date": last.get("date"), "logged_at": last.get("logged_at"), "content": str(last.get("content", ""))[:400]} if last else None,
        "today_logged": bool(last and last.get("date") == now.strftime("%Y-%m-%d")),
        "suggest": now.hour >= 18,
    }


async def build_snapshot(force_weather: bool = False) -> Dict[str, Any]:
    """대시보드 위젯 전체 스냅샷. 개별 위젯 오류는 해당 카드에만 표시되도록 격리합니다."""
    now = datetime.now()
    out: Dict[str, Any] = {"server_time": time.time(), "today": f"{now.month}월 {now.day}일 ({'월화수목금토일'[now.weekday()]})"}
    for key, fn in (
        ("calendar", lambda: calendar_today(now)),
        ("todos", lambda: todos_snapshot(now)),
        ("timers", timers_snapshot),
        ("health", lambda: health_snapshot(now)),
        ("daily_close", lambda: daily_close_snapshot(now)),
    ):
        try:
            out[key] = fn()
        except Exception as e:
            out[key] = {"error": str(e)[:120]}
    try:
        out["weather"] = await weather_snapshot(force=force_weather)
    except Exception as e:
        out["weather"] = {"available": False, "message": str(e)[:120]}
    return out
