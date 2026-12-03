"""
core/workflows/scene_flow.py
[Track 2] 스마트홈 복합 씬(Scene) 원스텝 실행 파이프라인
- "잘 자" 한마디 → PC 예약 종료 + 조명 소등 + TV 전원 Off + 내일 첫 일정·기상 시각 확인처럼
  여러 기기 동작을 LLM 추론 없이 결정론적으로 즉시 실행합니다. (응답 지연 0, 오작동 최소화)
- 씬은 routine_builder 루틴에 trigger_phrases(호출 문구)를 붙인 것입니다 (data/routines.json).
- 오발동 방지: 발화 '전체'가 호출 문구와 같을 때만 실행합니다. ("잘 자" O / "잘 자고 일어났어" X)
- "종료 취소"는 언제나 예약된 PC 종료/절전을 즉시 취소합니다.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

CANCEL_PHRASES = ("종료취소", "끄지마", "pc끄지마", "컴퓨터끄지마", "종료하지마", "종료취소해줘", "끄기취소", "절전취소")
_PREFIX_RE = re.compile(r"^(피루야|피루|헤이피루)")
_STRIP_RE = re.compile(r"[\s~!?.,·…♡♥❤️💤🌙😴🙏👋]+")


def normalize_phrase(text: str) -> str:
    s = _STRIP_RE.sub("", (text or "").lower())
    s = _PREFIX_RE.sub("", s)
    # 존댓말·애교 어미 흡수: "잘 자요" / "잘자용" / "다녀올게요" → 기본형
    s = re.sub(r"(요|용|여|염)$", "", s)
    return s


class SceneFlow:
    MAX_TRIGGER_UTTERANCE = 20  # 이보다 긴 문장은 씬 호출로 보지 않음

    def _scenes(self) -> List[Dict[str, Any]]:
        from tools.plugins.routine_tool import _load_routines
        return [r for r in _load_routines() if r.get("trigger_phrases") and r.get("enabled", True)]

    def match(self, user_message: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
        """('cancel', None) | ('scene', routine) | (None, None)"""
        msg = (user_message or "").strip()
        if not msg or len(msg) > self.MAX_TRIGGER_UTTERANCE:
            return None, None
        key = normalize_phrase(msg)
        if not key:
            return None, None
        if key in CANCEL_PHRASES:
            return "cancel", None
        for scene in self._scenes():
            if key in {normalize_phrase(p) for p in scene.get("trigger_phrases") or []}:
                return "scene", scene
        return None, None

    async def run(self, kind: str, scene: Optional[Dict[str, Any]]) -> str:
        if kind == "cancel":
            from core.pc_power import schedule_pc_power
            return f"🛑 {schedule_pc_power('cancel')}"
        from tools.plugins.routine_tool import execute_routine_steps
        logs = await execute_routine_steps(scene)
        icon = scene.get("icon") or "🎬"
        lines = [f"{icon} '{scene.get('name', '씬')}' 씬을 실행했습니다."]
        lines += [f"- {l}" for l in logs] or ["- (실행할 동작이 없습니다)"]
        if any("종료하도록 예약" in l or "절전 모드로 전환" in l for l in logs):
            lines.append("\n취소하려면 '종료 취소'라고 말씀하세요.")
        return "\n".join(lines)


scene_flow = SceneFlow()
