"""
core/workflows/weekly_review_flow.py
[Phase 7 / Track 2] 주간 라이프사이클 회고 & 번아웃 진단 파이프라인 (Weekly Review Workflow)
- 이번 주 캘린더 일정, 남은 할 일, 최근 7일 갤럭시 워치 건강 트렌드(평균 걸음·수면 점수),
  마스터 프로필 성향을 LLM 없이 병렬 수집한 뒤, 단 1회 추론으로 객관적인 주간 회고 리포트를 생성합니다.
"""

import asyncio
from datetime import datetime
from typing import Dict, Any, List

from tools.registry import registry
from core.health_store import health_store
from core.workflows.daily_checkin_flow import daily_checkin_flow


WEEKLY_TRIGGERS = (
    "주간 회고",
    "주간 리포트",
    "이번 주 정리",
    "일주일 정리",
    "이번 주 회고",
    "위클리 리포트",
)


class WeeklyReviewFlow:
    def matches(self, user_message: str) -> bool:
        msg = (user_message or "").strip()
        return any(t in msg for t in WEEKLY_TRIGGERS)

    async def _safe_exec(self, tool_name: str, args: Dict[str, Any]) -> Any:
        if tool_name not in registry.tools:
            return {"status": "unavailable"}
        try:
            return await asyncio.wait_for(registry.execute_tool(tool_name, args), timeout=8.0)
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def _summarize_health_7d(self, records: List[Dict[str, Any]]) -> str:
        if not records:
            return "최근 7일간 동기화된 갤럭시 워치 건강 기록 없음"
        steps_list = [r["steps"] for r in records if isinstance(r.get("steps"), (int, float))]
        sleep_list = [r["sleep_score"] for r in records if isinstance(r.get("sleep_score"), (int, float))]
        parts = [f"기록 일수 {len(records)}일"]
        if steps_list:
            parts.append(f"평균 걸음 수 {int(sum(steps_list) / len(steps_list)):,}보")
        if sleep_list:
            parts.append(f"평균 수면 점수 {round(sum(sleep_list) / len(sleep_list), 1)}점")
        return ", ".join(parts)

    async def collect_facts(self) -> Dict[str, Any]:
        week_cal, todos = await asyncio.gather(
            self._safe_exec("google_calendar", {"action": "list", "time_range": "week"}),
            self._safe_exec("todo_manager", {"action": "list"}),
        )
        health_7d = health_store.get_history(limit=7)
        daily_logs = daily_checkin_flow.get_recent(limit=7)
        logs_text = "\n".join(f"  - [{d['date']}] {d['content']}" for d in daily_logs) or "  (최근 7일 일일 마감 기록 없음)"
        return {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "week_calendar": week_cal,
            "todos": todos,
            "health_7d_summary": self._summarize_health_7d(health_7d),
            "health_7d_raw": health_7d,
            "daily_checkins": logs_text,
        }

    def build_synthesis_prompt(self, user_message: str, facts: Dict[str, Any]) -> str:
        return (
            f"[Phase 7 결정론적 주간 라이프사이클 회고 데이터]\n"
            f"- 기준일: {facts['date']}\n"
            f"- 이번 주 일정: {str(facts['week_calendar'])[:1000]}\n"
            f"- 남은 할 일 목록: {str(facts['todos'])[:700]}\n"
            f"- 최근 7일 워치 건강 요약: {facts['health_7d_summary']}\n"
            f"- 최근 7일 일일 하루 마감 기록:\n{facts['daily_checkins'][:1000]}\n\n"
            f"사용자 요청: \"{user_message}\"\n"
            f"위 실제 데이터와 사용자의 마스터 프로필(목표·주의 맹점 포함)을 바탕으로 "
            f"듣기 좋은 말만 하지 말고 객관적이고 든든한 주간 회고 리포트를 작성하십시오:\n"
            f"1. 이번 주 성과 및 일정 소화 평가\n"
            f"2. 컨디션·과열/미루기 패턴 진단\n"
            f"3. 다음 주 최우선 집중 과제 Top 3 및 실행 페이스 제안"
        )


weekly_review_flow = WeeklyReviewFlow()
