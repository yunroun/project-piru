"""
core/workflows/daily_briefing_flow.py
[Track 2] 결정론적 종합 브리핑 파이프라인 (Daily Briefing Workflow)
- LLM의 불필요한 도구 선택 왕복을 제거하고, Python asyncio.gather로
  날씨·오늘 일정·내일 일정·할 일을 동시에 병렬 수집합니다.
- 수집된 팩트를 구조화하여 피루 두뇌에 전달함으로써 단 1회 LLM 호출로
  정확하고 초고속인 종합 브리핑을 생성합니다.
"""

import asyncio
from datetime import datetime
from typing import Dict, Any

from tools.registry import registry
from core.config import settings
from core.life_profile import life_profile
from core.health_store import health_store
from core.node_rpc import node_rpc


BRIEFING_TRIGGERS = (
    "아침 브리핑",
    "모닝 브리핑",
    "오늘 브리핑",
    "저녁 브리핑",
    "종합 브리핑",
    "하루 브리핑",
    "오늘 하루 정리",
    "하루 시작 브리핑",
)


class DailyBriefingFlow:
    def matches(self, user_message: str) -> bool:
        msg = (user_message or "").strip()
        # "날씨 브리핑"처럼 날씨만 단독으로 요청한 경우에는 종합 일정 브리핑 대신 날씨 스킬로 넘김
        if "날씨" in msg and not any(k in msg for k in ("일정", "종합", "아침", "모닝", "저녁", "하루")):
            return False
        return any(trigger in msg for trigger in BRIEFING_TRIGGERS)

    def _detect_location(self) -> str:
        """마스터 프로필에 저장된 거주지가 있으면 우선 사용하고, 없으면 DEFAULT_LOCATION을 사용합니다."""
        try:
            data = life_profile.load()
            for note in data.get("life_notes", []):
                text = str(note.get("note", ""))
                if "거주지:" in text:
                    return text.split("거주지:", 1)[1].strip()
        except Exception:
            pass
        return settings.DEFAULT_LOCATION or "서울특별시"

    async def _safe_exec(self, tool_name: str, args: Dict[str, Any]) -> Any:
        if tool_name not in registry.tools:
            return {"status": "unavailable", "message": f"'{tool_name}' 도구 없음"}
        try:
            return await asyncio.wait_for(registry.execute_tool(tool_name, args), timeout=8.0)
        except Exception as e:
            return {"status": "error", "message": str(e)}

    async def collect_facts(self) -> Dict[str, Any]:
        """LLM 호출 없이 4개 소스를 병렬로 수집합니다."""
        location = self._detect_location()
        weather_tool_name = "weather_tool" if "weather_tool" in registry.tools else "browser_agent"
        weather_args = (
            {"location": location}
            if weather_tool_name == "weather_tool"
            else {"action": "search_and_read", "target": f"{location} 오늘 날씨"}
        )

        async def _safe_email_unread():
            try:
                from tools.plugins.email_tool import has_configured_email_accounts
                if not has_configured_email_accounts():
                    return "연동된 이메일 계정 없음"
            except Exception:
                return "연동된 이메일 계정 없음"
            return await self._safe_exec("email_assistant", {"action": "list_unread", "account": "all", "limit": 5})

        async def _safe_outing_advice():
            # 지금부터 밤 9시까지(최소 3시간) 바깥 활동 기준 옷차림·우산·마스크 판단
            now_local = datetime.now()
            args: Dict[str, Any] = {"location": location}
            if now_local.hour < 6:
                # 심야 브리핑은 다가오는 낮 활동(08:00~21:00) 기준
                args.update({"depart_time": "08:00", "duration_hours": 13})
            else:
                args["duration_hours"] = max(3, min(14, 21 - now_local.hour))
            result = await self._safe_exec("outing_outfit_advisor", args)
            return result.get("message", result) if isinstance(result, dict) else result

        today_cal, tomorrow_cal, todos, weather, unread_emails, outing = await asyncio.gather(
            self._safe_exec("google_calendar", {"action": "list", "time_range": "today"}),
            self._safe_exec("google_calendar", {"action": "list", "time_range": "tomorrow"}),
            self._safe_exec("todo_manager", {"action": "list"}),
            self._safe_exec(weather_tool_name, weather_args),
            _safe_email_unread(),
            _safe_outing_advice(),
        )

        now = datetime.now()
        weekdays = ["월", "화", "수", "목", "금", "토", "일"]
        return {
            "timestamp": f"{now.year}년 {now.month:02d}월 {now.day:02d}일 {weekdays[now.weekday()]}요일 {now.strftime('%H:%M')}",
            "location": location,
            "weather": weather,
            "outing_advice": outing,
            "today_calendar": today_cal,
            "tomorrow_calendar": tomorrow_cal,
            "todos": todos,
            "unread_emails": unread_emails,
            "galaxy_health": health_store.get_latest() or "동기화된 워치 건강 데이터 없음",
            "phone_telemetry": node_rpc.get_telemetry("android_phone") or "스마트폰 미연결",
        }

    def build_synthesis_prompt(self, user_message: str, facts: Dict[str, Any]) -> str:
        return (
            f"[Track 2 결정론적 통합 종합 브리핑 데이터 수집 완료]\n"
            f"- 기준 시각: {facts['timestamp']}\n"
            f"- 기준 지역: {facts['location']}\n"
            f"- 날씨 데이터: {str(facts['weather'])[:600]}\n"
            f"- 외출 코디·우산·미세먼지 판단(코드 계산 결과, 그대로 따를 것): {str(facts.get('outing_advice', '없음'))[:700]}\n"
            f"- 오늘 일정: {str(facts['today_calendar'])[:800]}\n"
            f"- 내일 일정: {str(facts['tomorrow_calendar'])[:600]}\n"
            f"- 할 일 목록: {str(facts['todos'])[:600]}\n"
            f"- 안 읽은 이메일: {str(facts.get('unread_emails', '없음'))[:500]}\n"
            f"- 갤럭시 워치 건강 컨디션: {str(facts['galaxy_health'])[:400]}\n"
            f"- 스마트폰 상태: {str(facts['phone_telemetry'])[:300]}\n\n"
            f"사용자 요청: \"{user_message}\"\n"
            f"위 실제 수집 데이터를 바탕으로, 추가 도구 호출 없이 사용자에게 자비스풍으로 깔끔하고 실용적인 통합 브리핑을 작성하십시오. "
            f"(날씨·미세먼지/옷차림·우산·마스크 팁 → 오늘 핵심 일정 → 할 일 및 내일 미리보기 → 안 읽은 중요 메일(연동된 경우) → 워치 건강·수면 수치 기반 컨디션/페이스 조언)"
        )


daily_briefing_flow = DailyBriefingFlow()
