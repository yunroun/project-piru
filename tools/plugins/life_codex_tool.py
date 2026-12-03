"""
tools/plugins/life_codex_tool.py
사용자 마스터 프로필(개인 기록·성향·가이드) 조회 및 개인 기록 저장 도구입니다.
"""

from typing import Any, Dict
from tools.base import BaseTool
from core.life_profile import life_profile, NOTE_CATEGORIES


class LifeCodexTool(BaseTool):
    @property
    def name(self) -> str:
        return "life_codex"

    @property
    def description(self) -> str:
        return (
            "사용자의 마스터 프로필(성향·조언 플레이북·개인 기록)을 "
            "조회하거나, 대화에서 알게 된 개인적인 이야기를 영구 기록하는 도구입니다.\n"
            "- 진로/대학원/돈/연애/가족/건강 등 인생 조언이나 결정 상담 시 근거 확인: action='lookup', topic='career'/'graduate_school'/'money'/'relationships'/'health'/'nature'/'timeline'/'fortune_2027'/'playbook'/'review'/'notes'/'all'\n"
            "- '이거 기억해둬', 또는 사용자가 중요한 개인사·결정·근황을 털어놓았을 때: action='remember', category, note (한 문장 요약)\n"
            "  * 단, 구글 캘린더에 이미 있거나 단순 일정(시험·약속·회의 등)은 저장하지 마십시오.\n"
            "  * 단기 맥락을 저장할 때는 '이번 주 목요일' 같은 상대 날짜를 쓰지 말고 반드시 'YYYY-MM-DD' 절대 날짜로 적고 expires_at(종료 다음 날 YYYY-MM-DD)을 지정하십시오.\n"
            "- '그 기록 지워줘': action='forget', note='키워드'\n"
            "주민번호·계좌·비밀번호 같은 민감 식별 정보는 절대 기록하지 마십시오."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["lookup", "remember", "forget"],
                    "description": "lookup(프로필 조회), remember(개인 기록 추가), forget(기록 삭제)"
                },
                "topic": {
                    "type": "string",
                    "enum": ["career", "graduate_school", "money", "relationships", "health", "nature",
                             "timeline", "fortune_2027", "playbook", "review", "notes", "identity", "all"],
                    "description": "lookup 시 조회할 분야"
                },
                "category": {
                    "type": "string",
                    "enum": NOTE_CATEGORIES,
                    "description": "remember 시 기록 분류"
                },
                "note": {
                    "type": "string",
                    "description": "remember 시 기록할 한 문장 요약 (상대 날짜 금지, 반드시 YYYY-MM-DD 절대 날짜 사용) / forget 시 삭제할 기록의 키워드"
                },
                "expires_at": {
                    "type": "string",
                    "description": "단기 맥락일 때만 지정하는 자동 만료일(YYYY-MM-DD, 예: 일정 종료 다음 날). 영구 사실이면 생략"
                }
            },
            "required": ["action"]
        }

    async def execute(self, action: str, topic: str = "all", category: str = "기타", note: str = "", expires_at: str = None, **kwargs) -> Dict[str, Any]:
        if action == "lookup":
            return {"status": "success", "topic": topic, "profile": life_profile.lookup(topic)}
        if action == "remember":
            return life_profile.add_life_note(category, note, source="tool", expires_at=expires_at)
        if action == "forget":
            return life_profile.delete_life_note(note)
        return {"status": "error", "message": f"알 수 없는 action: {action}"}

