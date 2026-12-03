"""
tools/plugins/permission_tool.py
피루(Piru) 접점별 세분화 권한 정책 (Permission Tiers) 조회 · 변경 · 감사 로그 확인 도구입니다.
- 정책 변경(set_policy / reset)은 `core/permissions.py`에 의해 PC 로컬(`pc_local`)에서만 허용됩니다.
"""

from typing import Any, Dict

from tools.base import BaseTool
from core.permissions import permission_manager


class PermissionPolicyTool(BaseTool):
    @property
    def name(self) -> str:
        return "permission_policy"

    @property
    def description(self) -> str:
        return (
            "PC 로컬 / 모바일(사설망·VPN) / 외부 원격 / 메신저 브리지 / 자동 트리거 접점별 권한 등급"
            "(read_only, standard, full)을 조회(status), 변경(set_policy), 기본값 초기화(reset)하거나 "
            "최근 권한 차단 감사 로그(audit)를 확인합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "set_policy", "reset", "audit"],
                    "description": "status(전체 접점 권한 현황), set_policy(특정 접점 등급 변경), reset(기본 정책 복원), audit(최근 차단 이력)",
                },
                "surface": {
                    "type": "string",
                    "enum": ["pc_local", "mobile_lan", "remote_external", "messenger_bridge", "automation"],
                    "description": "set_policy 대상 접점 이름",
                },
                "tier": {
                    "type": "string",
                    "enum": ["read_only", "standard", "full"],
                    "description": "set_policy 적용 등급 (read_only=읽기 전용, standard=일반 실행, full=전체 권한)",
                },
            },
            "required": ["action"],
        }

    async def execute(
        self,
        action: str = "status",
        surface: str = "",
        tier: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            if action == "status":
                st = permission_manager.get_status()
                lines = [f"{p['label']}: {p['tier']}" for p in st["policies"]]
                st["message"] = "현재 접점별 권한 정책 — " + " / ".join(lines)
                return st

            if action == "audit":
                st = permission_manager.get_status()
                return {
                    "status": "success",
                    "denial_count": st["denial_count"],
                    "recent_denials": st["recent_denials"],
                    "message": f"최근 접점 권한 차단 이력이 총 {st['denial_count']}건 기록되어 있습니다.",
                }

            if action == "set_policy":
                if not surface or not tier:
                    return {
                        "status": "error",
                        "message": "변경할 접점(surface)과 등급(tier: read_only / standard / full)을 모두 지정해 주세요.",
                    }
                return permission_manager.set_surface_tier(surface, tier)

            if action == "reset":
                return permission_manager.reset_defaults()

            return {"status": "error", "message": f"지원하지 않는 action입니다: {action}"}
        except Exception as e:
            return {"status": "error", "message": f"권한 정책 처리 중 오류: {e}"}
