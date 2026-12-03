"""
tools/plugins/timer_tool.py
피루(Piru) 전담 백그라운드 타이머 · 뽀모도로 집중 모드 · 남은 시간 조회 & 중간 취소 플러그인
- action='set'(기본): 일반 타이머 또는 2단계 뽀모도로(mode='pomodoro') 등록
- action='list': 현재 진행 중인 타이머 목록과 남은 시간(분:초) 조회
- action='cancel': 특정 키워드 또는 전체 타이머 즉시 취소
- data/timers.json 원자적 영구 저장으로 서버 재시작 시 자동 복원 + Windows 미니 HUD 연동
"""

import asyncio
import ctypes
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional

from tools.base import BaseTool
from core.event_bus import event_bus
from core.deep_work import deep_work_shield

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

TIMERS_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "timers.json"
_timer_lock = threading.Lock()
_running_tasks: Dict[str, asyncio.Task] = {}


def _load_timers() -> List[Dict[str, Any]]:
    if not TIMERS_FILE.exists():
        return []
    try:
        with open(TIMERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_timers(timers: List[Dict[str, Any]]) -> None:
    TIMERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with _timer_lock:
        try:
            tmp = TIMERS_FILE.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(timers, f, ensure_ascii=False, indent=2)
            tmp.replace(TIMERS_FILE)
        except Exception as e:
            print(f"[TimerTool Warning] 타이머 저장 실패: {e}")


def format_remaining(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def get_active_timers() -> List[Dict[str, Any]]:
    """현재 만료 전인 활성 타이머 목록을 남은 시간 오름차순으로 반환합니다."""
    now = time.time()
    active = []
    for item in _load_timers():
        exp = float(item.get("expires_at", 0))
        if exp > now:
            rem = exp - now
            active.append({
                "id": item.get("id", ""),
                "memo": item.get("memo", "타이머"),
                "expires_at": exp,
                "remaining_seconds": int(round(rem)),
                "remaining_formatted": format_remaining(rem),
            })
    active.sort(key=lambda x: x["expires_at"])
    return active


def cancel_timers(timer_id: Optional[str] = None, keyword: str = "") -> int:
    """지정된 timer_id / 키워드 또는 전체 타이머를 즉시 중단하고 파일에서 제거합니다."""
    kw = (keyword or "").strip().lower()
    cancel_all = (not timer_id) and (not kw or kw in ("전체", "모두", "다", "all", "뽀모도로", "타이머"))

    timers = _load_timers()
    kept = []
    cancelled_ids = []
    for item in timers:
        tid = item.get("id", "")
        memo = str(item.get("memo", "")).lower()
        match = cancel_all or (timer_id and tid == timer_id) or (kw and kw in memo)
        if match:
            cancelled_ids.append(tid)
        else:
            kept.append(item)

    _save_timers(kept)
    for tid in cancelled_ids:
        task = _running_tasks.pop(tid, None)
        if task and not task.done():
            task.cancel()
    if any(str(tid).startswith("pomo-focus-") for tid in cancelled_ids) and deep_work_shield.active:
        deep_work_shield.deactivate()
    return len(cancelled_ids)


class TimerTool(BaseTool):
    @property
    def name(self) -> str:
        return "timer_alarm"

    @property
    def description(self) -> str:
        return (
            "영구 보존 타이머, 뽀모도로 집중 모드, 딥 워크(Deep Work) 방해 차단 모드를 제어하는 도구입니다.\n"
            "- 타이머/뽀모도로 설정: action='set', duration='10분', memo='라면', mode='normal'|'pomodoro', break_minutes=10 (뽀모도로 시작 시 딥 워크 방해 차단 자동 활성화, 종료/취소 시 자동 원복)\n"
            "- 남은 시간 확인('타이머 얼마나 남았어?'): action='list'\n"
            "- 중간 취소('타이머 멈춰줘', '뽀모도로 취소해줘'): action='cancel'\n"
            "- 딥 워크 단독 제어('딥 워크 모드 켜줘/꺼줘/상태'): action='deep_work_on'|'deep_work_off'|'deep_work_status'"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["set", "list", "cancel", "deep_work_on", "deep_work_off", "deep_work_status"],
                    "description": "'set'(등록), 'list'(남은 시간), 'cancel'(취소), 'deep_work_on'(방해 차단 켜기), 'deep_work_off'(방해 차단 끄기·원복), 'deep_work_status'(상태 조회)"
                },
                "duration": {
                    "type": "string",
                    "description": "action='set'일 때 타이머/집중 시간 (예: '30초', '10분', '50분', '1시간')"
                },
                "memo": {
                    "type": "string",
                    "description": "알림 메모 내용 또는 action='cancel' 시 취소할 타이머 키워드"
                },
                "mode": {
                    "type": "string",
                    "description": "'normal'(기본) 또는 'pomodoro'(집중 종료 + 휴식 종료 2단계 예약)"
                },
                "break_minutes": {
                    "type": "integer",
                    "description": "mode='pomodoro'일 때 휴식 시간(분, 기본 10분)"
                }
            },
            "required": []
        }

    def _parse_duration_seconds(self, duration_str: str) -> int:
        total_seconds = 0
        hours = re.findall(r'(\d+)\s*시간', duration_str)
        if hours:
            total_seconds += int(hours[0]) * 3600
        minutes = re.findall(r'(\d+)\s*분', duration_str)
        if minutes:
            total_seconds += int(minutes[0]) * 60
        seconds = re.findall(r'(\d+)\s*초', duration_str)
        if seconds:
            total_seconds += int(seconds[0])
        if total_seconds == 0:
            digits = re.findall(r'\d+', duration_str)
            if digits:
                total_seconds = int(digits[0])
        return max(1, total_seconds)

    def _trigger_alarm(self, memo: str):
        def ring_and_popup():
            for _ in range(3):
                kernel32.Beep(1200, 250)
                time.sleep(0.05)
            MB_SYSTEMMODAL = 0x00001000
            MB_ICONINFO = 0x00000040
            user32.MessageBoxW(
                None,
                f"[피루 스마트 알림]\n\n설정하신 타이머 시간이 되었습니다!\n\n내용: {memo}",
                "피루 (Piru) 알림",
                MB_SYSTEMMODAL | MB_ICONINFO,
            )
        threading.Thread(target=ring_and_popup, daemon=True).start()

    def _remove_timer_record(self, timer_id: str) -> None:
        timers = [t for t in _load_timers() if t.get("id") != timer_id]
        _save_timers(timers)
        _running_tasks.pop(timer_id, None)

    async def _timer_worker(self, timer_id: str, delay_seconds: float, memo: str):
        try:
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)
            print(f"\n[Timer Alarm] ⏰ 타이머 만료 알림 울림: '{memo}'")
            self._remove_timer_record(timer_id)
            if str(timer_id).startswith("pomo-focus-") and deep_work_shield.active:
                deep_work_shield.deactivate()
            self._trigger_alarm(memo)
            await event_bus.publish(
                topic="proactive.alert",
                source="timer_alarm",
                payload={
                    "title": "⏰ 타이머 알림",
                    "message": f"설정하신 시간이 되었습니다: {memo}",
                },
            )
        except asyncio.CancelledError:
            print(f"[Timer Alarm] ⏹️ 타이머 취소됨: '{memo}'")

    def _schedule_record(self, timer_id: str, expires_at: float, memo: str) -> None:
        existing = _running_tasks.get(timer_id)
        if existing and not existing.done():
            return
        delay = max(0.0, expires_at - time.time())
        _running_tasks[timer_id] = asyncio.create_task(self._timer_worker(timer_id, delay, memo))

    def restore_pending_timers(self) -> int:
        now = time.time()
        valid_timers: List[Dict[str, Any]] = []
        restored = 0
        for item in _load_timers():
            exp = float(item.get("expires_at", 0))
            if exp > now:
                valid_timers.append(item)
                self._schedule_record(item["id"], exp, item.get("memo", "타이머 완료"))
                restored += 1
        _save_timers(valid_timers)
        if restored:
            print(f"[TimerTool] 서버 재시작 후 미완료 타이머 {restored}건 자동 복원 완료")
        return restored

    async def execute(
        self,
        action: str = "set",
        duration: str = "",
        memo: str = "",
        mode: str = "normal",
        break_minutes: int = 10,
        **kwargs,
    ) -> Dict[str, Any]:
        act = (action or "set").lower().strip()

        if act == "deep_work_on":
            res = deep_work_shield.activate(mute_notifications=True)
            return {
                "status": "success",
                "deep_work": res,
                "message": (
                    f"🛡️ 딥 워크 방해 차단 모드를 켰습니다. "
                    f"(방해 창 {res['minimized_count']}개 최소화 · Windows 알림 배너 일시 차단)"
                ),
            }

        if act == "deep_work_off":
            res = deep_work_shield.deactivate()
            return {
                "status": "success",
                "deep_work": res,
                "message": (
                    f"🔓 딥 워크 모드를 종료하고 원래 상태로 복원했습니다. "
                    f"(창 {res['restored_count']}개 복원 · Windows 알림 원복 완료)"
                ),
            }

        if act == "deep_work_status":
            st = deep_work_shield.get_status()
            state_txt = f"활성 ({st['elapsed_minutes']}분째 몰입 중, 최소화 창 {st['minimized_count']}개)" if st["active"] else "비활성"
            return {"status": "success", "deep_work": st, "message": f"현재 딥 워크 모드 상태: {state_txt}"}

        if act == "list":
            active = get_active_timers()
            if not active:
                return {"status": "empty", "timers": [], "message": "현재 진행 중인 타이머가 없습니다."}
            lines = [f"- {t['memo']} (남은 시간: {t['remaining_formatted']})" for t in active]
            return {
                "status": "success",
                "timers": active,
                "message": "현재 진행 중인 타이머입니다:\n" + "\n".join(lines),
            }

        if act == "cancel":
            count = cancel_timers(keyword=(memo or "").strip())
            if count == 0:
                return {"status": "empty", "cancelled": 0, "message": "취소할 진행 중인 타이머가 없습니다."}
            return {
                "status": "success",
                "cancelled": count,
                "message": f"진행 중이던 타이머 {count}건을 즉시 중단하고 취소했습니다.",
            }

        if not duration:
            return {"status": "error", "message": "타이머 시간(예: '10분', '50분')을 지정해 주세요."}

        seconds = self._parse_duration_seconds(duration)
        raw_memo = (memo or "").strip()
        if raw_memo in ("타이머가 완료되었습니다", "타이머 완료", "지정한 타이머 시간 도래"):
            raw_memo = ""
        now = time.time()
        timers = _load_timers()

        if str(mode).lower() == "pomodoro":
            # 기존에 돌고 있던 이전 뽀모도로 세션은 중복 방지를 위해 자동 교체(취소)
            prev_pomo_ids = [t.get("id", "") for t in timers if str(t.get("id", "")).startswith("pomo-")]
            for pid in prev_pomo_ids:
                task = _running_tasks.pop(pid, None)
                if task and not task.done():
                    task.cancel()
            timers = [t for t in timers if not str(t.get("id", "")).startswith("pomo-")]

            break_sec = max(1, int(break_minutes)) * 60
            t1_id = f"pomo-focus-{uuid.uuid4().hex[:6]}"
            t2_id = f"pomo-break-{uuid.uuid4().hex[:6]}"
            t1_memo = f"집중 · {raw_memo}" if raw_memo else "뽀모도로 집중"
            t2_memo = f"휴식 ({break_minutes}분)"
            exp1 = now + seconds
            exp2 = exp1 + break_sec

            # started_at: 대시보드 커맨드 센터 진행률 표시용
            timers.append({"id": t1_id, "memo": t1_memo, "expires_at": exp1, "started_at": now})
            timers.append({"id": t2_id, "memo": t2_memo, "expires_at": exp2, "started_at": exp1})
            _save_timers(timers)

            self._schedule_record(t1_id, exp1, f"{t1_memo} 완료! 이제 {break_minutes}분간 쉬십시오.")
            self._schedule_record(t2_id, exp2, f"{break_minutes}분 휴식이 끝났습니다. 다음 세션을 시작하실까요?")

            dw_res = deep_work_shield.activate(mute_notifications=True)
            dw_note = f" 🛡️ 딥 워크 차단 활성화(방해 창 {dw_res['minimized_count']}개 최소화·알림 음소거, 집중 종료/취소 시 자동 원복)."

            return {
                "status": "success",
                "message": f"뽀모도로 집중 모드를 시작했습니다 ({seconds // 60}분 집중 후 {break_minutes}분 휴식 2단계 예약 완료).{dw_note} 화면 우측 하단 미니 타이머에서 남은 시간을 보거나 언제든 취소할 수 있습니다.",
                "duration_seconds": seconds,
                "memo": t1_memo,
                "deep_work": dw_res,
            }

        clean_memo = raw_memo or "타이머"
        timer_id = f"tmr-{uuid.uuid4().hex[:8]}"
        expires_at = now + seconds
        timers.append({"id": timer_id, "memo": clean_memo, "expires_at": expires_at, "started_at": now})
        _save_timers(timers)
        self._schedule_record(timer_id, expires_at, f"{clean_memo} 시간이 되었습니다.")

        min_str = f"{seconds // 60}분 " if seconds >= 60 else ""
        sec_str = f"{seconds % 60}초" if (seconds % 60 != 0 or seconds < 60) else ""
        formatted_time = f"{min_str}{sec_str}".strip()

        print(f"[TimerTool] 새 영구 타이머 등록: '{clean_memo}' ({seconds}초 후 알림 예정)")
        return {
            "status": "success",
            "message": f"지금부터 {formatted_time} 뒤에 '{clean_memo}' 알림을 울리도록 설정했습니다. (화면 우측 하단 미니 타이머에서도 확인·취소 가능합니다.)",
            "duration_seconds": seconds,
            "memo": clean_memo,
        }


def restore_all_timers() -> int:
    return TimerTool().restore_pending_timers()
