"""
tools/plugins/telemetry_tool.py
피루(Piru) LLM 토큰 사용량 · 예상 API 비용 · 응답 속도 · Failover 이력을 대화로 조회하는 도구입니다.
"""

from typing import Any, Dict

from tools.base import BaseTool
from core.llm_telemetry import llm_telemetry


class LLMMonitorTool(BaseTool):
    @property
    def name(self) -> str:
        return "llm_monitor"

    @property
    def description(self) -> str:
        return (
            "피루의 LLM 토큰 사용량, 예상 API 비용, 평균 응답 속도, 모델 건강 상태(서킷 브레이커), "
            "Tier 1→2→3 Failover 전환 이력을 조회합니다. "
            "사용자가 '토큰 얼마나 썼어', 'API 비용 알려줘', '모델 상태 확인해줘', 'Failover 이력 보여줘'라고 물으면 호출하세요."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["summary", "failovers", "health"],
                    "description": "summary(기간별 토큰·비용·모델 통계), failovers(최근 Failover 이력), health(실시간 모델 서킷 브레이커 상태)",
                },
                "days": {
                    "type": "integer",
                    "description": "조회 기간(일, 기본 7, 최대 90)",
                },
            },
            "required": ["action"],
        }

    async def execute(self, action: str = "summary", days: int = 7) -> Dict[str, Any]:
        days = max(1, min(90, int(days or 7)))
        if action == "health":
            from core.brain import model_health_manager
            from core.config import settings

            models = model_health_manager.get_health_snapshot()
            healthy_cnt = sum(1 for m in models if m["healthy"])
            return {
                "status": "success",
                "tier1_healthy": healthy_cnt,
                "tier1_total": len(models),
                "tier1_models": models,
                "tier2_configured": bool(settings.SECONDARY_LLM_API_KEY),
                "tier2_model": settings.SECONDARY_LLM_MODEL if settings.SECONDARY_LLM_API_KEY else None,
                "tier3_ollama_enabled": bool(settings.OLLAMA_ENABLED),
                "tier3_model": settings.OLLAMA_MODEL if settings.OLLAMA_ENABLED else None,
                "dashboard_url": "/monitor",
                "message": f"Tier 1 Gemini 모델 {healthy_cnt}/{len(models)}개 정상 가동 중입니다. 상세 현황은 /monitor 대시보드에서 확인할 수 있습니다.",
            }

        data = llm_telemetry.get_dashboard_summary(days=days)
        ov = data["overview"]

        if action == "failovers":
            events = data["recent_failovers"][:15]
            return {
                "status": "success",
                "days": days,
                "failover_count": ov["failover_count"],
                "tier_switch_counts": data["tier_switch_counts"],
                "recent_failovers": events,
                "dashboard_url": "/monitor",
                "message": f"최근 {days}일간 Failover 이벤트가 총 {ov['failover_count']}건 기록되었습니다.",
            }

        top_models = data["by_model"][:5]
        return {
            "status": "success",
            "days": days,
            "overview": ov,
            "by_tier": data["by_tier"],
            "top_models": top_models,
            "pricing_note": data["pricing_note"],
            "dashboard_url": "/monitor",
            "message": (
                f"최근 {days}일간 총 {ov['total_calls']}회 호출(성공률 {ov['success_rate']}%), "
                f"토큰 {ov['total_tokens']:,}개, 예상 비용 ${ov['cost_usd']:.4f} (약 ₩{ov['cost_krw']:,.0f}), "
                f"평균 응답 속도 {ov['avg_latency_ms']}ms, Failover {ov['failover_count']}건입니다. "
                f"(웹 대시보드: /monitor)"
            ),
        }
