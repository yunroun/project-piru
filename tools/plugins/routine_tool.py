"""
tools/plugins/routine_tool.py
[Track 1] 자연어 사용자 정의 복합 루틴 빌더 & 스케줄러
- "평일 오전 9시에 크롬·VSCode 열고 오늘 브리핑 띄워줘" 같은 멀티스텝 루틴을
  data/routines.json에 등록하고, 수동 실행(run) 또는 proactive_daemon 자동 스케줄 실행을 지원합니다.
- 안전 설계: 고위험 동작(safe_action_guard 대상)은 무인 자동 루틴에서 차단됩니다.
"""

import json
import re
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.event_bus import event_bus
from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ROUTINES_FILE = PROJECT_ROOT / "data" / "routines.json"
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_routine_lock = threading.Lock()


def _load_routines(file_path: Path = ROUTINES_FILE) -> List[Dict[str, Any]]:
    if not file_path.exists():
        return []
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_routines(routines: List[Dict[str, Any]], file_path: Path = ROUTINES_FILE) -> None:
    with _routine_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(routines, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


def _normalize_days(raw_days: Any) -> List[str]:
    if not raw_days:
        return list(WEEKDAY_KEYS)
    if isinstance(raw_days, str):
        s = raw_days.strip().lower()
        if s in ("평일", "weekday", "weekdays"):
            return ["mon", "tue", "wed", "thu", "fri"]
        if s in ("주말", "weekend", "weekends"):
            return ["sat", "sun"]
        if s in ("매일", "daily", "all"):
            return list(WEEKDAY_KEYS)
        raw_days = [x.strip() for x in s.split(",") if x.strip()]

    kr_map = {"월": "mon", "화": "tue", "수": "wed", "목": "thu", "금": "fri", "토": "sat", "일": "sun"}
    out: List[str] = []
    for d in raw_days:
        tok = str(d).strip().lower()
        tok = kr_map.get(tok[0], tok[:3]) if tok else ""
        if tok in WEEKDAY_KEYS and tok not in out:
            out.append(tok)
    return out or list(WEEKDAY_KEYS)


async def build_tomorrow_check(prep_minutes: int = 90) -> str:
    """내일 첫 일정과 권장 기상 시각을 계산합니다. (PC가 꺼지면 PC 타이머 알람은 울리지 않으므로 폰 알람 확인을 안내)"""
    from tools.registry import registry
    from datetime import timedelta

    if "google_calendar" not in registry.tools:
        return "내일 일정: 캘린더 도구를 사용할 수 없습니다."
    try:
        res = await registry.execute_tool("google_calendar", {"action": "list", "time_range": "tomorrow"})
    except Exception as e:
        return f"내일 일정 조회 실패: {str(e)[:80]}"
    if not isinstance(res, dict) or res.get("status") in ("need_auth", "error"):
        return f"내일 일정 조회 불가: {(res or {}).get('message', '')[:100] if isinstance(res, dict) else res}"
    events = res.get("events") or res.get("items") or []
    timed = sorted(
        (e for e in events if isinstance(e, dict) and re.match(r"^\d{1,2}:\d{2}$", str(e.get("time", "")))),
        key=lambda e: str(e.get("time")).zfill(5),
    )
    if not timed:
        allday = [e.get("summary") for e in events if isinstance(e, dict)][:2]
        return "내일은 시간이 정해진 일정이 없습니다." + (f" (종일: {', '.join(allday)})" if allday else " 편하게 주무세요.")
    first = timed[0]
    hh, mm = map(int, str(first["time"]).split(":"))
    first_dt = datetime.now().replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(days=1)
    wake = first_dt - timedelta(minutes=max(30, int(prep_minutes or 90)))
    return (
        f"내일 첫 일정: {first['time']} '{first.get('summary', '일정')}' → {wake.strftime('%H:%M')} 기상 권장 "
        f"(준비 {int(prep_minutes or 90)}분 기준). PC가 꺼지면 PC 타이머 알람은 울리지 않으니 폰 알람을 확인하세요."
    )


async def execute_routine_steps(routine: Dict[str, Any]) -> List[str]:
    """루틴의 각 스텝을 안전하게 순차 실행하고 결과 로그 목록을 반환합니다."""
    from tools.registry import registry
    from core.workflows.safe_action_guard import safe_action_guard

    logs: List[str] = []
    for idx, step in enumerate(routine.get("steps") or [], start=1):
        stype = str(step.get("type") or "").strip().lower()
        try:
            if stype == "open_app":
                target = str(step.get("target") or "").strip()
                res = await registry.execute_tool("pc_controller", {"action": "open_app", "target": target})
                logs.append(f"{idx}) 앱 실행('{target}'): {res.get('message', '완료') if isinstance(res, dict) else res}")
            elif stype == "open_url":
                url = str(step.get("target") or step.get("url") or "").strip()
                if url.startswith(("http://", "https://")):
                    webbrowser.open(url)
                    logs.append(f"{idx}) URL 열기: {url}")
            elif stype == "volume":
                val = int(step.get("value") or 40)
                res = await registry.execute_tool("pc_controller", {"action": "set_volume", "value": val})
                logs.append(f"{idx}) 볼륨 {val}% 설정")
            elif stype == "deep_work":
                mode = str(step.get("mode") or "on").lower()
                act = "deep_work_on" if mode == "on" else "deep_work_off"
                res = await registry.execute_tool("timer_alarm", {"action": act})
                logs.append(f"{idx}) 딥 워크 {mode.upper()}: {res.get('message', '') if isinstance(res, dict) else res}")
            elif stype == "pomodoro":
                dur = str(step.get("duration") or "50분")
                brk = int(step.get("break_minutes") or 10)
                res = await registry.execute_tool("timer_alarm", {"action": "set", "mode": "pomodoro", "duration": dur, "break_minutes": brk})
                logs.append(f"{idx}) 뽀모도로({dur}) 시작")
            elif stype == "briefing":
                from core.workflows.daily_briefing_flow import daily_briefing_flow
                facts = await daily_briefing_flow.collect_facts()
                await event_bus.publish(
                    topic="proactive.alert",
                    source="routine_builder",
                    payload={
                        "title": f"☀️ 루틴 브리핑 · {routine.get('name', '자동 루틴')}",
                        "message": (
                            f"기준: {facts.get('timestamp')}\n"
                            f"- 날씨: {str(facts.get('weather'))[:180]}\n"
                            f"- 오늘 일정: {str(facts.get('today_calendar'))[:220]}\n"
                            f"- 할 일: {str(facts.get('todos'))[:180]}"
                        ),
                    },
                )
                logs.append(f"{idx}) 종합 브리핑 푸시 완료")
            elif stype == "notify":
                msg = str(step.get("message") or f"루틴 '{routine.get('name')}' 실행 중").strip()
                await event_bus.publish(
                    topic="proactive.alert",
                    source="routine_builder",
                    payload={"title": f"⚙️ 루틴 알림 · {routine.get('name', '')}", "message": msg},
                )
                logs.append(f"{idx}) 알림 발송: {msg}")
            elif stype == "pc_power":
                from core.pc_power import schedule_pc_power
                logs.append(f"{idx}) {schedule_pc_power(str(step.get('mode') or 'shutdown'), int(step.get('delay_minutes') or 10))}")
            elif stype == "tomorrow_check":
                logs.append(f"{idx}) {await build_tomorrow_check(int(step.get('prep_minutes') or 90))}")
            elif stype == "tool":
                tname = str(step.get("tool_name") or "").strip()
                targs = step.get("args") if isinstance(step.get("args"), dict) else {}
                if safe_action_guard.is_high_risk(tname, targs):
                    logs.append(f"{idx}) 보안 차단: 고위험 도구({tname})는 자동 루틴에서 실행 불가")
                elif tname in registry.tools:
                    res = await registry.execute_tool(tname, targs)
                    label = step.get("label") or tname
                    detail = res.get("message", "") if isinstance(res, dict) else str(res)
                    logs.append(f"{idx}) {label}: {str(detail).strip()[:220] or '실행 완료'}")
                else:
                    logs.append(f"{idx}) 도구 없음: {tname}")
            else:
                logs.append(f"{idx}) 알 수 없는 스텝 유형: {stype}")
        except Exception as e:
            logs.append(f"{idx}) 스텝 오류({stype}): {e}")
    return logs


async def run_due_routines(now: Optional[datetime] = None, file_path: Path = ROUTINES_FILE) -> int:
    """proactive_daemon이 매 분 호출하여 예약 시각이 도래한 루틴을 자동 실행합니다."""
    now = now or datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    hm_str = now.strftime("%H:%M")
    wk = WEEKDAY_KEYS[now.weekday()]

    routines = _load_routines(file_path)
    executed = 0
    changed = False

    for rtn in routines:
        if not rtn.get("enabled", True):
            continue
        sched = rtn.get("schedule") or {}
        sched_time = str(sched.get("time") or "").strip()
        sched_days = sched.get("days") or []
        if not sched_time or sched_time != hm_str:
            continue
        if sched_days and wk not in sched_days:
            continue
        if rtn.get("last_run_date") == today_str:
            continue

        rtn["last_run_date"] = today_str
        changed = True
        logs = await execute_routine_steps(rtn)
        executed += 1
        await event_bus.publish(
            topic="proactive.alert",
            source="routine_builder",
            payload={
                "title": f"⚙️ 예약 루틴 자동 실행: {rtn.get('name', '루틴')}",
                "message": "\n".join(logs) or "실행 완료",
            },
        )

    if changed:
        _save_routines(routines, file_path)
    return executed


def _lights(action: str) -> Dict[str, Any]:
    return {"type": "tool", "tool_name": "smart_home_controller", "label": "조명", "args": {"action": action, "device_name": "모든 조명"}}


def _tv(action: str, **extra) -> Dict[str, Any]:
    return {"type": "tool", "tool_name": "smart_tv_controller", "label": "TV", "args": {"action": action, **extra}}


def build_scene_preset(preset: str, delay_minutes: int = 10, include_pc: bool = True) -> Optional[Dict[str, Any]]:
    """자주 쓰는 스마트홈 복합 씬 템플릿."""
    p = (preset or "").lower().strip()
    if p in ("sleep", "잘자", "취침"):
        steps = [{"type": "tomorrow_check", "prep_minutes": 90}, _lights("turn_off"), _tv("power_off")]
        if include_pc:
            steps.append({"type": "pc_power", "mode": "shutdown", "delay_minutes": delay_minutes})
        return {"name": "잘 자 (취침)", "icon": "🌙", "trigger_phrases": ["잘 자", "잘자", "굿나잇", "좋은 밤", "나 잘게", "자러 갈게"], "steps": steps}
    if p in ("away", "외출", "다녀올게"):
        # 외출 중에도 폰에서 피루(지오펜스·텔레포트)를 쓰도록 PC는 끄지 않음
        return {"name": "다녀올게 (외출)", "icon": "👋", "trigger_phrases": ["다녀올게", "다녀오겠습니다", "나갔다 올게", "나 나간다"],
                "steps": [{"type": "tool", "tool_name": "outing_outfit_advisor", "label": "외출 준비", "args": {"duration_hours": 4}},
                          _lights("turn_off"), _tv("power_off")]}
    if p in ("home", "귀가", "다녀왔어"):
        return {"name": "다녀왔어 (귀가)", "icon": "🏠", "trigger_phrases": ["다녀왔어", "다녀왔습니다", "나 왔어", "집 왔어"],
                "steps": [_lights("turn_on"), {"type": "notify", "message": "어서 오세요. 오늘도 고생 많으셨습니다."}]}
    if p in ("movie", "영화", "영화모드"):
        return {"name": "영화 모드", "icon": "🎬", "trigger_phrases": ["영화 모드", "영화 볼래", "넷플릭스 모드"],
                "steps": [_lights("turn_off"), _tv("power_on"), _tv("launch_app", app_name="netflix")]}
    return None


def validate_trigger_phrases(phrases: List[str], routines: List[Dict[str, Any]], exclude_id: str = "") -> Tuple[List[str], List[str]]:
    """(사용 가능한 문구, 거부 사유) — 너무 짧거나 다른 씬·'종료 취소'와 겹치는 문구는 제외합니다."""
    from core.workflows.scene_flow import normalize_phrase, CANCEL_PHRASES
    taken = {}
    for r in routines:
        if r.get("id") == exclude_id:
            continue
        for p in r.get("trigger_phrases") or []:
            taken[normalize_phrase(p)] = r.get("name", "")
    ok, rejected = [], []
    for p in phrases or []:
        key = normalize_phrase(str(p))
        if len(key) < 2:
            rejected.append(f"'{p}': 너무 짧음")
        elif key in CANCEL_PHRASES:
            rejected.append(f"'{p}': 종료 취소 전용 문구")
        elif key in taken:
            rejected.append(f"'{p}': 이미 '{taken[key]}' 씬이 사용 중")
        elif str(p).strip() not in ok:
            ok.append(str(p).strip())
    return ok, rejected


class RoutineBuilderTool(BaseTool):
    def __init__(self, file_path: Path = ROUTINES_FILE):
        super().__init__()
        self.file_path = file_path

    @property
    def name(self) -> str:
        return "routine_builder"

    @property
    def description(self) -> str:
        return (
            "자연어 사용자 정의 복합 루틴 빌더 & 스케줄러 & 스마트홈 씬(Scene) 도구. "
            "여러 동작(앱 실행, URL 열기, 볼륨, 딥 워크, 뽀모도로, 브리핑, 알림, 스마트홈/TV, PC 예약 종료, 내일 일정 확인)을 묶어 "
            "루틴 등록(create), 목록 조회(list), 즉시 실행(run), 활성화/비활성화(toggle), 삭제(delete)를 수행합니다. "
            "trigger_phrases를 주면 '잘 자'처럼 그 문구 한마디로 즉시 실행되는 씬이 되고, "
            "preset(sleep/away/home/movie)으로 대표 씬을 바로 만들 수 있습니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "preset", "list", "run", "toggle", "delete"],
                    "description": "'create'(루틴/씬 생성), 'preset'(대표 씬 템플릿 생성), 'list'(목록), 'run'(즉시 실행), 'toggle'(켜기/끄기), 'delete'(삭제)",
                },
                "preset": {
                    "type": "string",
                    "enum": ["sleep", "away", "home", "movie"],
                    "description": "action='preset' 시 템플릿: sleep('잘 자': 내일 첫 일정 확인+조명 소등+TV 끄기+PC 예약 종료), away('다녀올게'), home('다녀왔어'), movie('영화 모드')",
                },
                "trigger_phrases": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "이 문구를 그대로 말하면 즉시 실행되는 씬 호출 문구 (예: ['잘 자', '굿나잇']). create/preset에서 사용",
                },
                "delay_minutes": {
                    "type": "integer",
                    "description": "preset='sleep' 시 PC 종료까지 대기 시간(분, 기본 10)",
                },
                "include_pc": {
                    "type": "boolean",
                    "description": "preset='sleep' 시 PC 예약 종료 포함 여부 (기본 true)",
                },
                "name": {
                    "type": "string",
                    "description": "루틴 이름 또는 대상 루틴 ID/이름 (예: '모닝 코딩 루틴')",
                },
                "time": {
                    "type": "string",
                    "description": "create 시 예약 시각 'HH:MM' 24시간 형식 (예: '09:00', '21:30'). 비워두면 수동 실행 전용 루틴.",
                },
                "days": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "create 시 반복 요일 (예: ['mon','tue','wed','thu','fri'] 또는 ['월','화','수','목','금'])",
                },
                "steps": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "create 시 실행할 스텝 배열. 예: "
                        "[{'type':'open_app','target':'chrome'}, {'type':'open_app','target':'vscode'}, "
                        "{'type':'briefing'}, {'type':'deep_work','mode':'on'}, {'type':'notify','message':'시작!'}, "
                        "{'type':'pc_power','mode':'shutdown'|'sleep','delay_minutes':10}, {'type':'tomorrow_check'}, "
                        "{'type':'tool','tool_name':'smart_home_controller','args':{'action':'turn_off','device_name':'모든 조명'}}, "
                        "{'type':'tool','tool_name':'smart_tv_controller','args':{'action':'power_off'}}]"
                    ),
                },
                "enabled": {
                    "type": "boolean",
                    "description": "toggle 시 활성화 여부 (true/false)",
                },
            },
            "required": ["action"],
        }

    def _find_routine(self, routines: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
        k = (key or "").strip().lower()
        if not k:
            return None
        for r in routines:
            if k in (str(r.get("id", "")).lower(), str(r.get("name", "")).lower()):
                return r
        for r in routines:
            if k in str(r.get("name", "")).lower():
                return r
        return None

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "list").strip().lower()
        routines = _load_routines(self.file_path)

        if action == "list":
            if not routines:
                return {"status": "empty", "routines": [], "message": "아직 등록된 사용자 정의 루틴이 없습니다."}
            return {"status": "success", "count": len(routines), "routines": routines}

        if action in ("create", "preset"):
            icon = ""
            if action == "preset":
                tpl = build_scene_preset(
                    str(kwargs.get("preset") or ""),
                    int(kwargs.get("delay_minutes") or 10),
                    bool(kwargs.get("include_pc", True)),
                )
                if not tpl:
                    return {"status": "error", "message": "preset은 sleep / away / home / movie 중 하나여야 합니다."}
                name = str(kwargs.get("name") or "").strip() or tpl["name"]
                steps = tpl["steps"]
                phrases = kwargs.get("trigger_phrases") or tpl["trigger_phrases"]
                icon = tpl["icon"]
            else:
                name = str(kwargs.get("name") or "").strip() or f"내 루틴 {len(routines) + 1}"
                steps = kwargs.get("steps")
                phrases = kwargs.get("trigger_phrases") or []
            if not isinstance(steps, list) or not steps:
                return {"status": "error", "message": "루틴에 포함할 실행 스텝(steps)을 1개 이상 지정해 주세요."}
            # 같은 이름의 씬을 다시 만들면 교체 (호출 문구 충돌 검사에서 자기 자신은 제외)
            existing = next((r for r in routines if r.get("name") == name), None)
            phrases_ok, phrases_rejected = validate_trigger_phrases(
                [str(p) for p in phrases], routines, exclude_id=(existing or {}).get("id", "")
            )
            sched_time = str(kwargs.get("time") or "").strip()
            days = _normalize_days(kwargs.get("days")) if sched_time else []
            now = datetime.now()
            rtn = {
                "id": (existing or {}).get("id") or f"rtn_{now.strftime('%Y%m%d_%H%M%S')}_{len(routines) + 1}",
                "name": name,
                "enabled": True,
                "schedule": {"time": sched_time, "days": days},
                "steps": steps,
                "trigger_phrases": phrases_ok,
                "icon": icon,
                "last_run_date": "",
                "created_at": now.strftime("%Y-%m-%d %H:%M"),
            }
            if existing:
                routines = [rtn if r.get("id") == existing["id"] else r for r in routines]
            else:
                routines.append(rtn)
            _save_routines(routines, self.file_path)
            sched_desc = f"{', '.join(days)} {sched_time} 자동 실행" if sched_time else "수동 실행 전용"
            kind = "씬" if phrases_ok else "복합 루틴"
            msg = f"{'기존' if existing else '새'} {kind} '{name}'({len(steps)}단계 · {sched_desc})을 {'교체' if existing else '등록'}했습니다."
            if phrases_ok:
                msg += f" 이제 {' / '.join(repr(p) for p in phrases_ok)} 한마디로 바로 실행됩니다."
            if phrases_rejected:
                msg += " 제외된 호출 문구: " + "; ".join(phrases_rejected)
            if any(s.get("type") == "pc_power" for s in steps):
                msg += " (PC 종료는 예약 방식이라 '종료 취소'로 되돌릴 수 있습니다.)"
            return {"status": "success", "routine": rtn, "message": msg}

        target_name = str(kwargs.get("name") or "").strip()
        target = self._find_routine(routines, target_name)
        if not target:
            return {"status": "not_found", "message": f"'{target_name}' 루틴을 찾지 못했습니다."}

        if action == "run":
            logs = await execute_routine_steps(target)
            return {
                "status": "success",
                "routine_name": target["name"],
                "logs": logs,
                "message": f"루틴 '{target['name']}' 실행을 완료했습니다:\n" + "\n".join(logs),
            }

        if action == "toggle":
            enabled = bool(kwargs.get("enabled", not target.get("enabled", True)))
            target["enabled"] = enabled
            _save_routines(routines, self.file_path)
            return {
                "status": "success",
                "message": f"루틴 '{target['name']}'을 {'활성화(ON)' if enabled else '비활성화(OFF)'}했습니다.",
            }

        if action == "delete":
            kept = [r for r in routines if r.get("id") != target.get("id")]
            _save_routines(kept, self.file_path)
            return {"status": "success", "message": f"루틴 '{target['name']}'을 삭제했습니다."}

        return {"status": "error", "message": f"지원하지 않는 루틴 작업입니다: {action}"}
