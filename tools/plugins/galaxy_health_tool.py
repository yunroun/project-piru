"""
tools/plugins/galaxy_health_tool.py
[Phase 4-C] 갤럭시 워치 건강 데이터 브리핑 & 손목 진동 알림 플러그인 (`galaxy_health_briefing`)
- action='briefing': 동기화된 걸음 수·심박수·수면 점수·수면 시간을 브리핑하고 컨디션 페이스 조언 제공
- action='record': 사용자가 직접 알려준 건강 수치를 기록
- action='vibrate_watch': 연결된 갤럭시 워치(미연결 시 스마트폰 폴백)로 손목 진동 알림 전송
"""

from typing import Dict, Any, Optional
from tools.base import BaseTool
from core.health_store import health_store
from core.node_rpc import node_rpc


class GalaxyHealthTool(BaseTool):
    @property
    def name(self) -> str:
        return "galaxy_health_briefing"

    @property
    def description(self) -> str:
        return (
            "갤럭시 워치의 건강 데이터(걸음 수, 심박수, 수면 점수, 수면 시간, 스트레스)를 조회·기록하거나 "
            "워치 손목 진동 알림을 전송합니다.\n"
            "- action='briefing': 최신 건강 데이터 및 컨디션 브리핑\n"
            "- action='record': 걸음 수/심박수/수면 점수 등 수치 수동 기록\n"
            "- action='vibrate_watch': 갤럭시 워치 손목 진동 알림 발송"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["briefing", "record", "vibrate_watch"],
                    "description": "수행할 작업: 'briefing', 'record', 'vibrate_watch'"
                },
                "steps": {"type": "integer", "description": "걸음 수 (record 시 선택)"},
                "heart_rate_bpm": {"type": "integer", "description": "심박수 BPM (record 시 선택)"},
                "sleep_score": {"type": "integer", "description": "수면 점수 0~100 (record 시 선택)"},
                "sleep_hours": {"type": "number", "description": "수면 시간 예: 6.5 (record 시 선택)"},
                "stress_level": {"type": "integer", "description": "스트레스 지수 0~100 (record 시 선택)"},
                "memo": {"type": "string", "description": "vibrate_watch 시 함께 보낼 짧은 알림 문구"}
            },
            "required": ["action"]
        }

    async def execute(
        self,
        action: str = "briefing",
        steps: Optional[int] = None,
        heart_rate_bpm: Optional[int] = None,
        sleep_score: Optional[int] = None,
        sleep_hours: Optional[float] = None,
        stress_level: Optional[int] = None,
        memo: str = "피루 알림",
        **kwargs,
    ) -> Dict[str, Any]:
        act = (action or "briefing").lower().strip()

        if act == "vibrate_watch":
            res = await node_rpc.call_device(
                "galaxy_watch", "vibrate", {"pattern": [200, 80, 200], "memo": memo}, timeout=5.0
            )
            if res.get("status") == "ok":
                return {
                    "status": "success",
                    "device_id": "galaxy_watch",
                    "message": f"갤럭시 워치로 손목 진동 알림('{memo}')을 보냈습니다.",
                }
            # 워치 미연결 시 스마트폰 진동으로 안전 폴백 시도
            phone_res = await node_rpc.call_device(
                "android_phone", "vibrate", {"pattern": [200, 80, 200], "memo": memo}, timeout=4.0
            )
            if phone_res.get("status") == "ok":
                return {
                    "status": "fallback_phone",
                    "device_id": "android_phone",
                    "message": f"갤럭시 워치가 현재 미연결 상태라 대신 스마트폰으로 진동 알림('{memo}')을 보냈습니다.",
                }
            return {
                "status": "offline",
                "message": "현재 갤럭시 워치와 스마트폰 모두 허브에 연결되어 있지 않아 진동을 보낼 수 없습니다.",
            }

        if act == "record":
            saved = await health_store.record_metrics(
                steps=steps,
                heart_rate_bpm=heart_rate_bpm,
                sleep_score=sleep_score,
                sleep_hours=sleep_hours,
                stress_level=stress_level,
                source="manual",
            )
            return {
                "status": "success",
                "data": saved,
                "message": f"건강 데이터를 기록했습니다: {saved}",
            }

        # action == "briefing"
        latest = health_store.get_latest()
        if not latest:
            return {
                "status": "empty",
                "message": (
                    "아직 동기화된 갤럭시 워치 건강 데이터가 없습니다. "
                    "POST /health-data/sync 웹훅을 연결하시거나 \"오늘 걸음 수 6000보, 수면 점수 80점 기록해줘\"처럼 말씀해 주시면 바로 관리해 드립니다."
                ),
            }

        parts = []
        if "steps" in latest:
            parts.append(f"걸음 수 {latest['steps']:,}보")
        if "sleep_score" in latest:
            hr_part = f" ({latest['sleep_hours']}시간)" if "sleep_hours" in latest else ""
            parts.append(f"수면 점수 {latest['sleep_score']}점{hr_part}")
        if "heart_rate_bpm" in latest:
            parts.append(f"심박수 {latest['heart_rate_bpm']} BPM")
        if "stress_level" in latest:
            parts.append(f"스트레스 {latest['stress_level']}/100")

        summary = ", ".join(parts) if parts else "세부 수치 없음"
        return {
            "status": "success",
            "data": latest,
            "message": f"갤럭시 워치 건강 브리핑({latest.get('updated_at', '')} 기준): {summary}.",
        }
