"""
core/workflows/safe_action_guard.py
[Track 2] 고위험 동작 실행 전 안전 확인 게이트 (Safe Action Confirm Gate)
- 카카오톡 메시지 발송, 구글 캘린더 일정 삭제 등 외부 영향이나 되돌리기 어려운
  동작을 실행하기 전에 사용자 확인을 거치도록 결정론적 상태 머신으로 보호합니다.
"""

import time
from dataclasses import dataclass
from typing import Dict, Any, Optional, Tuple

CONFIRM_WORDS = {
    "응", "어", "예", "네", "그래", "확인", "진행", "진행해", "실행", "실행해",
    "보내", "보내줘", "전송", "전송해", "삭제", "삭제해", "지워", "지워줘",
    "ㅇㅇ", "ㅇㅋ", "ok", "yes", "y", "confirm",
}

CANCEL_WORDS = {
    "아니", "아니요", "취소", "취소해", "안 해", "안해", "그만", "중지",
    "보내지 마", "보내지마", "삭제하지 마", "삭제하지마", "ㄴㄴ", "no", "n", "cancel",
}

BOOT_POWER_LABELS = {"shutdown": "시스템 종료", "restart": "시스템 재시작"}


@dataclass
class PendingAction:
    tool_name: str
    tool_args: Dict[str, Any]
    preview_text: str
    created_at: float
    bound_sha256: str = ""  # script_runner: 승인 게이트에 표시한 스크립트 SHA-256


class SafeActionGuard:
    """세션별 고위험 보류 작업을 관리하는 결정론적 안전 게이트입니다."""

    TTL_SECONDS = 120.0

    def __init__(self):
        self._pending: Dict[str, PendingAction] = {}

    def is_high_risk(self, tool_name: str, tool_args: Dict[str, Any]) -> bool:
        action = str((tool_args or {}).get("action", "")).lower()
        if tool_name == "script_runner":  # 범용 스크립트는 인자와 무관하게 항상 승인 게이트
            return True
        if tool_name == "boot_shell" and action in BOOT_POWER_LABELS:
            return True
        if tool_name == "boot_shell" and action in BOOT_POWER_LABELS:
            preview = f"{BOOT_POWER_LABELS[action]} 요청\n- 저장하지 않은 작업을 확인해 주세요."
        elif tool_name == "pc_controller" and action == "send_kakaotalk_message":
            return True
        if tool_name == "email_assistant" and action == "send":
            return True
        if tool_name == "github_assistant" and action in ("commit_and_push", "create_issue"):
            return True
        if tool_name == "file_organizer" and action == "organize":
            return True
        if tool_name == "google_calendar" and action in ("delete", "apply_title_edits"):
            return True
        # [5-8] 외부 MCP 쓰기·전송·삭제 도구, MCP 직접 호출, 플러그인 파일 삭제, 권한 정책 변경
        if tool_name == "mcp_manager" and action == "call_tool":
            return True
        if tool_name.startswith("mcp_") and tool_name != "mcp_manager":
            from core.permissions import classify_tool_risk
            if classify_tool_risk(tool_name, tool_args) == "high_risk":
                return True
        if tool_name == "plugin_manager" and action == "remove_scaffold":
            return True
        if tool_name == "permission_policy" and action in ("set_policy", "reset"):
            return True
        # 이미 뽀모도로가 진행 중인데 새 뽀모도로로 덮어쓰려는 경우 확인 게이트 작동
        if tool_name == "timer_alarm" and action in ("", "set") and str((tool_args or {}).get("mode", "")).lower() == "pomodoro":
            try:
                from tools.plugins.timer_tool import get_active_timers
                if any(str(t.get("id", "")).startswith("pomo-") for t in get_active_timers()):
                    return True
            except Exception:
                pass
        return False

    def stage_action(self, session_id: str, tool_name: str, tool_args: Dict[str, Any], *,
                     calendar_title_plan: bool = False) -> str:
        """고위험/덮어쓰기 도구를 즉시 실행하지 않고 보류 큐에 등록한 뒤 확인 안내문을 반환합니다."""
        if tool_name == "script_runner":
            return self._stage_script(session_id, tool_args)
        action = str(tool_args.get("action", ""))
        if tool_name == "pc_controller" and action == "send_kakaotalk_message":
            target = tool_args.get("target", "(대상 미지정)")
            msg = tool_args.get("message", "")
            preview = f"카카오톡 메시지 전송\n- 받는 대화방: `{target}`\n- 전송 내용: \"{msg}\""
        elif tool_name == "email_assistant" and action == "send":
            acc = tool_args.get("account") or "기본 등록 계정"
            to_addr = tool_args.get("to", "(수신자 미지정)")
            subj = tool_args.get("subject", "(제목 없음)")
            body_preview = str(tool_args.get("body", ""))[:220]
            preview = (
                f"이메일 발송\n"
                f"- 발신 계정: `{acc}`\n"
                f"- 받는 사람: `{to_addr}`\n"
                f"- 제목: `{subj}`\n"
                f"- 본문 미리보기: \"{body_preview}\""
            )
        elif tool_name == "github_assistant" and action == "commit_and_push":
            repo_p = tool_args.get("repo_path") or "기본 프로젝트 폴더 (AI-secretary)"
            c_msg = tool_args.get("message", "(커밋 메시지 미지정)")
            preview = (
                f"Git 커밋 및 GitHub 푸시 (민감파일 자동 검사 포함)\n"
                f"- 대상 저장소: `{repo_p}`\n"
                f"- 커밋 메시지: `{c_msg}`"
            )
        elif tool_name == "github_assistant" and action == "create_issue":
            repo_name = tool_args.get("repo") or "현재 origin 저장소"
            i_title = tool_args.get("title", "(제목 없음)")
            preview = f"GitHub 이슈 등록\n- 저장소: `{repo_name}`\n- 이슈 제목: `{i_title}`"
        elif tool_name == "file_organizer" and action == "organize":
            t_path = tool_args.get("target_path") or "Downloads (다운로드 폴더)"
            by_date = "날짜+카테고리별 (YYYY-MM/카테고리)" if tool_args.get("by_date") else "카테고리별 (문서_PDF/이미지/압축파일 등)"
            preview = (
                f"스마트 폴더 일괄 파일 정리 (실행 후 '파일 정리 되돌려줘'로 복원 가능)\n"
                f"- 대상 폴더: `{t_path}`\n"
                f"- 분류 기준: `{by_date}`"
            )
        elif tool_name == "google_calendar" and action == "delete":
            summary = tool_args.get("summary", "(일정 미지정)")
            date = tool_args.get("event_date") or "날짜 미지정"
            preview = f"구글 캘린더 일정 한 건 삭제\n- 제목: `{summary}`\n- 날짜: {date}"
        elif tool_name == "google_calendar" and action == "apply_title_edits":
            if not calendar_title_plan:
                return "수정할 일정의 날짜나 기존 제목을 알려 주세요."
            preview = "구글 캘린더의 기존 일정 제목만 수정합니다.\n" + "\n".join(
                f"- {edit['when']} · {'반복 일정 전체' if edit['scope'] == 'series' else '해당 일정만'} · "
                f"{' '.join(edit['old'].split())} → {' '.join(edit['new'].split())}"
                for edit in tool_args["edits"]
            )
        elif tool_name == "timer_alarm" and str(tool_args.get("mode", "")).lower() == "pomodoro":
            cur_txt = "진행 중인 뽀모도로"
            try:
                from tools.plugins.timer_tool import get_active_timers
                pomo = next((t for t in get_active_timers() if str(t.get("id", "")).startswith("pomo-")), None)
                if pomo:
                    cur_txt = f"{pomo['memo']} (남은 시간: {pomo['remaining_formatted']})"
            except Exception:
                pass
            new_dur = tool_args.get("duration", "")
            new_brk = tool_args.get("break_minutes", 10)
            preview = (
                f"뽀모도로 타이머 교체 확인\n"
                f"- 현재 진행 중: `{cur_txt}`\n"
                f"- 새 요청: `{new_dur}` 집중 (휴식 {new_brk}분)"
            )
        elif tool_name == "mcp_manager" and action == "call_tool":
            preview = (
                f"외부 MCP 도구 직접 호출\n"
                f"- 서버: `{tool_args.get('server', '(미지정)')}`\n"
                f"- 도구: `{tool_args.get('tool_name', '(미지정)')}`\n"
                f"- 인자: `{str(tool_args.get('arguments') or {})[:220]}`"
            )
        elif tool_name.startswith("mcp_"):
            preview = f"외부 MCP 도구 실행 (쓰기·전송·삭제 성격)\n- 도구: `{tool_name}`\n- 인자: `{str(tool_args)[:220]}`"
        elif tool_name == "plugin_manager" and action == "remove_scaffold":
            preview = f"스캐폴딩 플러그인 파일 삭제\n- 대상: `tools/plugins/{tool_args.get('tool_name', '?')}_tool.py`"
        elif tool_name == "permission_policy" and action == "set_policy":
            preview = (
                f"접점 권한 정책 변경\n"
                f"- 접점: `{tool_args.get('surface', '(미지정)')}`\n"
                f"- 새 등급: `{tool_args.get('tier', '(미지정)')}`"
            )
        elif tool_name == "permission_policy" and action == "reset":
            preview = "접점 권한 정책 전체를 기본값으로 초기화"
        else:
            preview = f"{tool_name} ({tool_args})"

        self._pending[session_id] = PendingAction(
            tool_name=tool_name,
            tool_args=dict(tool_args),
            preview_text=preview,
            created_at=time.time(),
        )
        return (
            f"🛡️ **[안전 확인 게이트]** 외부 영향이 있는 작업이라 실행 전 확인을 요청드립니다.\n\n"
            f"{preview}\n\n"
            f"진행하시려면 **'응 / 확인'**을, 취소하시려면 **'취소 / 아니'**라고 말씀해 주십시오."
        )

    def has_pending(self, session_id: str) -> bool:
        """이 세션에 승인 대기 중인 작업이 있는지 (매 턴 시작 시 처리·정리되므로 '이번 턴에 보류됨'과 같음)"""
        return self._get_valid_pending(session_id) is not None

    def _get_valid_pending(self, session_id: str) -> Optional[PendingAction]:
        pending = self._pending.get(session_id)
        if not pending:
            return None
        if time.time() - pending.created_at > self.TTL_SECONDS:
            self._pending.pop(session_id, None)
            return None
        return pending

    def _stage_script(self, session_id: str, tool_args: Dict[str, Any]) -> str:
        """script_runner 전용: 검증·정규화한 인자와 SHA-256을 묶어 보류하고 전문을 보여 줌"""
        from core import script_gate

        self._pending.pop(session_id, None)
        allowed, reason = script_gate.session_allowed(session_id)
        if not allowed:
            return f"🔒 {reason}"
        args, error = script_gate.normalize_request(tool_args)
        if args is None:
            return f"스크립트 실행 요청을 보류하지 않았습니다: {error}"
        digest = script_gate.script_sha256(args["script"])
        preview = script_gate.build_preview(args, digest)
        self._pending[session_id] = PendingAction(
            tool_name="script_runner",
            tool_args=args,
            preview_text=preview,
            created_at=time.time(),
            bound_sha256=digest,
        )
        return (
            f"🛡️ **[안전 확인 게이트 · 스크립트 해시 결속]** 실행 전 전문 확인과 승인이 필요합니다.\n\n"
            f"{preview}\n\n"
            f"취소하시려면 **'취소'**라고 말씀해 주십시오."
        )

    async def _confirm_script(self, session_id: str, pending: PendingAction, user_message: str) -> Tuple[bool, str]:
        from core import script_gate
        from tools.registry import registry

        normalized = (user_message or "").strip().lower().rstrip(".!?~")
        if normalized in CANCEL_WORDS:
            return True, "보류 중이던 스크립트 실행을 취소했습니다."
        if not script_gate.is_confirm_phrase(user_message, pending.bound_sha256):
            if normalized in CONFIRM_WORDS or normalized in ("승인", "approve"):
                # '응/확인'만으로는 실행하지 않고 같은 보류를 유지 (남은 TTL 그대로)
                self._pending[session_id] = pending
                return True, (
                    f"스크립트 실행은 해시 확인 문구가 필요합니다. "
                    f"**'{script_gate.confirm_phrase(pending.bound_sha256)}'**라고 입력하시거나 '취소'라고 말씀해 주십시오."
                )
            return True, "승인 문구가 표시된 해시와 일치하지 않아 스크립트를 실행하지 않고 보류를 해제했습니다."

        allowed, reason = script_gate.session_allowed(session_id)
        if not allowed:
            return True, f"🔒 {reason}"
        args, error = script_gate.normalize_request(pending.tool_args)
        if args is None or not pending.bound_sha256:
            return True, f"보류된 스크립트 요청이 올바르지 않아 실행하지 않았습니다. {error}".strip()
        if script_gate.script_sha256(args["script"]) != pending.bound_sha256:
            return True, "⛔ 승인 게이트에 표시한 스크립트와 보류된 스크립트의 SHA-256이 다릅니다. 실행을 거부했습니다."

        token = script_gate.approval_registry.issue(session_id, args["language"], pending.bound_sha256)
        result = await registry.execute_tool("script_runner", {**args, script_gate.APPROVAL_KEY: token})
        msg = (result.get("message") or result.get("summary") or str(result)) if isinstance(result, dict) else str(result)
        failed = not isinstance(result, dict) or str(result.get("status", "")).lower() in ("error", "failed", "fail", "blocked")
        header = (
            "*(스크립트 실행 실패 또는 거부 → 'script_runner')*\n\n요청하신 스크립트를 실행하지 못했습니다."
            if failed else
            f"*(해시 결속 승인 완료 → 'script_runner' 실행, SHA-256 {pending.bound_sha256[:12]}…)*"
        )
        return True, f"{header}\n{msg}"

    def take_pending(self, session_id: str) -> Optional[PendingAction]:
        """확인 응답을 검증한 호출자가 보류 작업을 한 번만 소비합니다."""
        pending = self._get_valid_pending(session_id)
        self._pending.pop(session_id, None)
        return pending

    async def handle_confirmation_if_any(self, session_id: str, user_message: str) -> Tuple[bool, str]:
        """
        세션에 대기 중인 고위험 작업이 있을 때 사용자의 승인/거절 응답을 처리합니다.
        Returns:
            (handled: bool, response_text: str)
        """
        pending = self.take_pending(session_id)
        if not pending:
            return False, ""
        if pending.tool_name == "script_runner":
            return await self._confirm_script(session_id, pending, user_message)

        normalized = (user_message or "").strip().lower().rstrip(".!?~")
        if normalized in CONFIRM_WORDS:
            from core.permissions import permission_manager
            from tools.registry import registry
            perm = permission_manager.check(session_id, pending.tool_name, pending.tool_args)
            if not perm["allowed"]:
                return True, perm["block_message"]
            if pending.tool_name == "google_calendar" and pending.tool_args.get("action") == "apply_title_edits":
                from asyncio import to_thread

                tool = registry.tools.get("google_calendar")
                if not tool:
                    return True, "구글 캘린더 도구를 사용할 수 없습니다."
                result = await to_thread(tool.apply_title_edits, pending.tool_args["edits"])
                from core.workflows.repair_feedback import observe_result
                observe_result("google_calendar", {"action": "apply_title_edits"}, result)
                return True, result["message"]
            result = await registry.execute_tool(pending.tool_name, pending.tool_args)
            msg = (result.get("message") or result.get("summary") or str(result)) if isinstance(result, dict) else str(result)
            failed = (isinstance(result, dict) and str(result.get("status", "")).lower() in ("error", "failed", "fail", "blocked")) or (isinstance(result, str) and result.startswith("도구 실행 중 오류가 발생했습니다"))
            header = f"*(안전 게이트 승인 실행 실패 → '{pending.tool_name}')*\n\n요청하신 작업을 완료하지 못했습니다." if failed else f"*(안전 게이트 승인 완료 → '{pending.tool_name}' 실행)*\n\n요청하신 작업을 완료했습니다."
            return True, f"{header}\n{msg}"

        if normalized in CANCEL_WORDS:
            return True, "보류 중이던 작업을 안전하게 취소했습니다."

        # 전혀 다른 대화를 시작하면 오래된 보류 작업을 해제하고 정상 흐름으로 넘김
        return False, ""


safe_action_guard = SafeActionGuard()
