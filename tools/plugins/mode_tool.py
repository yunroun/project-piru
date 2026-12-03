"""
tools/plugins/mode_tool.py
[5-7] 모드/페르소나 스위처 도구 (`mode_switcher`)

"코치 모드 켜줘"처럼 정확한 명령은 브레인이 LLM 없이 바로 처리하고(core/modes.match_command),
"오늘은 좀 혹독하게 몰아붙여줘", "영어 연습 상대 해줄래?" 같은 애매한 표현만 LLM이 이 도구로 전환합니다.
"""

from typing import Any, Dict

from tools.base import BaseTool


class ModeSwitcherTool(BaseTool):
    @property
    def name(self) -> str:
        return "mode_switcher"

    @property
    def description(self) -> str:
        return (
            "피루의 대화 모드(페르소나)를 조회하거나 바꿉니다. 모드: default(기본 비서), coach(엄격한 코치 — 행동·마감·약속 요구), "
            "english(영어 회화 튜터 — 영어 대화와 표현 교정), brainstorm(브레인스토밍 파트너 — 아이디어 발산). "
            "사용자가 말투·역할을 바꿔 달라고 하거나 영어 연습 상대·아이디어 회의·엄격한 코칭을 원할 때 사용합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["set", "status"],
                    "description": "'set'(모드 전환) 또는 'status'(현재 모드와 목록 조회)",
                },
                "mode": {
                    "type": "string",
                    "enum": ["default", "coach", "english", "brainstorm"],
                    "description": "action='set'일 때 바꿀 모드",
                },
            },
            "required": ["action"],
        }

    async def execute(self, action: str = "status", mode: str = "", **kwargs) -> Dict[str, Any]:
        from core.modes import MODES, mode_manager  # 순환 임포트 방지

        act = (action or "status").strip().lower()
        if act == "set":
            if mode not in MODES:
                return {"status": "error", "message": f"알 수 없는 모드입니다: {mode}. 가능: {', '.join(MODES)}"}
            changed, m = mode_manager.set(mode, source="tool")
            return {
                "status": "success",
                "changed": changed,
                "mode": m.id,
                "mode_name": m.label,
                "greeting": m.greeting,
                "note": "다음 답변부터 새 모드의 지침이 적용됩니다. 이번 답변은 greeting 내용을 바탕으로 새 모드의 말투로 짧게 시작을 알리십시오."
                if changed else "이미 이 모드입니다.",
            }
        cur = mode_manager.current()
        return {
            "status": "success",
            "current": {"id": cur.id, "name": cur.label, "tagline": cur.tagline},
            "modes": [{"id": m.id, "name": m.label, "tagline": m.tagline} for m in MODES.values()],
        }
