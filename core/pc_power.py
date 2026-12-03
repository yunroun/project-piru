"""
core/pc_power.py
PC 예약 종료 · 절전 · 취소 (씬/루틴 스텝 'pc_power'에서 사용)
- 종료는 Windows 'shutdown /s /t <초>'로 예약되어 '종료 취소'(shutdown /a)로 언제든 되돌릴 수 있습니다.
- 절전 예약 태스크는 플러그인 핫 리로드 영향을 받지 않도록 core 모듈에 보관합니다.
"""

import asyncio
import os
import subprocess
from typing import Optional

_pending_sleep_task: Optional[asyncio.Task] = None
MAX_DELAY_MIN = 180


def schedule_pc_power(mode: str, delay_minutes: int = 10) -> str:
    global _pending_sleep_task
    mode = (mode or "").lower().strip()
    delay = max(1, min(int(delay_minutes or 10), MAX_DELAY_MIN))
    if os.name != "nt":
        return "Windows가 아니어서 PC 전원 제어를 건너뜁니다."

    if mode == "cancel":
        res = subprocess.run(["shutdown", "/a"], capture_output=True, text=True)
        had_sleep = bool(_pending_sleep_task and not _pending_sleep_task.done())
        if had_sleep:
            _pending_sleep_task.cancel()
        _pending_sleep_task = None
        if res.returncode == 0 or had_sleep:
            return "예약된 PC 종료/절전을 취소했습니다."
        return "취소할 PC 종료/절전 예약이 없습니다."

    if mode == "shutdown":
        msg = f"피루: {delay}분 뒤 PC를 종료합니다. 취소하려면 피루에게 '종료 취소'라고 말씀하세요."
        res = subprocess.run(["shutdown", "/s", "/t", str(delay * 60), "/c", msg], capture_output=True, text=True)
        if res.returncode == 1190:
            return "이미 PC 종료가 예약되어 있습니다 (취소: '종료 취소')."
        if res.returncode != 0:
            return f"PC 종료 예약 실패: {(res.stderr or res.stdout).strip()[:120] or res.returncode}"
        return f"PC를 {delay}분 뒤 종료하도록 예약했습니다 (취소: '종료 취소'). 저장하지 않은 작업을 확인하세요."

    if mode == "sleep":
        async def _sleep_later():
            await asyncio.sleep(delay * 60)
            subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])

        if _pending_sleep_task and not _pending_sleep_task.done():
            _pending_sleep_task.cancel()
        _pending_sleep_task = asyncio.get_running_loop().create_task(_sleep_later())
        return f"PC를 {delay}분 뒤 절전 모드로 전환합니다 (취소: '종료 취소')."

    return f"알 수 없는 PC 전원 모드: {mode}"
