"""
core/script_gate.py
[③단계] 승인형 범용 스크립트 실행기(script_runner) 코어 통제

script_runner 플러그인(tools/plugins/script_runner.py, Codex 구역)이 스크립트를 실행하려면
반드시 이 모듈이 발급한 1회용 승인 토큰이 있어야 합니다. 토큰은 안전 확인 게이트에서
사용자가 "승인 <해시 앞 8자리>"로 답한 순간에만 발급되며, 승인 당시 스크립트의 SHA-256에
결속됩니다. 실행 직전 해시가 1글자라도 다르면 실행을 거부합니다.

통제 순서
1) 노출:  PIRU_SCRIPT_RUNNER=on 이고 세션이 PC 로컬(pc_local) + full 등급일 때만 LLM에 도구를 보여 줌
2) 권한:  permission_manager.check 에서 같은 조건이 아니면 차단 (제안 단계에서 거부)
3) 게이트: 어떤 경우에도 즉시 실행하지 않고 언어·목적·제한 시간·SHA-256·스크립트 전문을 표시
4) 승인:  해시 앞 8자리를 포함한 승인 문구만 인정, 승인 시점에 1)·2) 조건과 해시를 다시 확인
5) 실행:  플러그인이 consume()으로 토큰 서명·만료·1회성·세션·언어·해시를 검증한 뒤에만 실행

이 모듈은 core.workflows를 임포트하지 않으며, permissions는 함수 안에서 늦게 임포트합니다.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_TOOL = "script_runner"
APPROVAL_KEY = "_piru_approval"
LANGUAGES = ("powershell", "python")
MAX_TIMEOUT_SEC = 120
DEFAULT_TIMEOUT_SEC = 30  # 플러그인 스키마 기본값과 동일
MAX_SCRIPT_CHARS = 20000
MAX_PURPOSE_CHARS = 300
APPROVAL_TTL_SEC = 30.0
# 승인 미리보기 방어 한계 고지 (플러그인의 사전 패턴 검사는 보안 경계가 아님)
SCOPE_WARNING = ("실행 범위는 현재 Windows 사용자 권한 전체이며, 사전 패턴 검사는 우회될 수 있으므로 "
                 "전문을 직접 확인한 뒤 승인하세요.")
HASH_PREFIX_LEN = 8

_ALLOWED_ARG_KEYS = ("language", "script", "purpose", "timeout_sec")
_ON_VALUES = ("on", "1", "true", "yes", "enabled")


def is_enabled() -> bool:
    """PIRU_SCRIPT_RUNNER (기본 off). 호출 시점의 환경을 읽어 .env 변경 후 재시작에 바로 반영"""
    return os.getenv("PIRU_SCRIPT_RUNNER", "off").strip().lower() in _ON_VALUES


def session_allowed(session_id: str) -> Tuple[bool, str]:
    """기능이 켜져 있고 세션이 PC 로컬 + full 등급인지"""
    if not is_enabled():
        return False, "범용 스크립트 실행기는 꺼져 있습니다 (PIRU_SCRIPT_RUNNER=off)."
    from core.permissions import permission_manager

    surface, tier = permission_manager.get_session_tier(session_id)
    if surface != "pc_local" or tier != "full":
        return False, (
            "범용 스크립트 실행은 PC 로컬(pc_local) 접점의 전체 권한(full)에서만 허용됩니다. "
            f"현재 접점: {surface}, 등급: {tier}."
        )
    return True, ""


def exposure_allowed(tool_name: str, session_id: str) -> bool:
    """LLM에 도구를 노출해도 되는지 (script_runner 외 도구는 항상 True)"""
    if tool_name != SCRIPT_TOOL:
        return True
    return session_allowed(session_id)[0]


def default_tools(session_id: str) -> List[str]:
    """첫 턴부터 장착할 도구: 기능이 켜진 PC 로컬 full 세션에서만 script_runner (find_tools 없이 바로 호출)"""
    return [SCRIPT_TOOL] if session_allowed(session_id)[0] else []


def script_sha256(script: str) -> str:
    return hashlib.sha256((script or "").encode("utf-8")).hexdigest()


def normalize_request(tool_args: Optional[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], str]:
    """스키마 검증 후 허용된 키만 남긴 인자를 반환. LLM이 넣은 승인 토큰 등 다른 키는 버림"""
    args = tool_args or {}
    language = str(args.get("language", "")).strip().lower()
    if language not in LANGUAGES:
        return None, "language는 'powershell' 또는 'python'만 허용됩니다."
    script = args.get("script")
    if not isinstance(script, str) or not script.strip():
        return None, "실행할 스크립트(script)가 비어 있습니다."
    if len(script) > MAX_SCRIPT_CHARS:
        return None, f"스크립트는 {MAX_SCRIPT_CHARS}자 이하여야 합니다."
    purpose = args.get("purpose")
    if not isinstance(purpose, str) or not purpose.strip():
        return None, "스크립트의 목적(purpose)을 한 줄로 적어야 합니다."
    raw_timeout = args.get("timeout_sec", DEFAULT_TIMEOUT_SEC)
    if isinstance(raw_timeout, bool):
        return None, "timeout_sec는 1~120 사이 정수여야 합니다."
    try:
        timeout = int(raw_timeout)
    except (TypeError, ValueError):
        return None, "timeout_sec는 1~120 사이 정수여야 합니다."
    if isinstance(raw_timeout, float) and raw_timeout != timeout:
        return None, "timeout_sec는 1~120 사이 정수여야 합니다."
    if not 1 <= timeout <= MAX_TIMEOUT_SEC:
        return None, "timeout_sec는 1~120 사이 정수여야 합니다."
    return {
        "language": language,
        "script": script,  # 원문 그대로 (공백·줄바꿈 포함 해시 대상)
        "purpose": " ".join(purpose.split())[:MAX_PURPOSE_CHARS],
        "timeout_sec": timeout,
    }, ""


def confirm_phrase(digest: str) -> str:
    return f"승인 {digest[:HASH_PREFIX_LEN]}"


def is_confirm_phrase(message: str, digest: str) -> bool:
    """'승인 1a2b3c4d' 또는 '승인 <전체 해시>' 만 인정 ('응'·'확인'만으로는 실행하지 않음)"""
    words = (message or "").strip().lower().rstrip(".!~").split()
    if len(words) != 2 or words[0] not in ("승인", "approve"):
        return False
    code = words[1]
    return len(code) >= HASH_PREFIX_LEN and digest.lower().startswith(code)


def build_preview(args: Dict[str, Any], digest: str) -> str:
    script = args["script"]
    fence = "```"
    while fence in script:
        fence += "`"
    lang_tag = "powershell" if args["language"] == "powershell" else "python"
    return (
        "범용 스크립트 실행 (승인형 script_runner)\n"
        f"- 언어: `{args['language']}`\n"
        f"- 목적: {args['purpose']}\n"
        f"- 제한 시간: {args['timeout_sec']}초\n"
        f"- 길이: {len(script)}자 · {len(script.splitlines()) or 1}줄\n"
        f"- SHA-256: `{digest}`\n"
        f"- 스크립트 전문:\n{fence}{lang_tag}\n{script}\n{fence}\n"
        f"⚠️ {SCOPE_WARNING}\n"
        f"⚠️ 위 전문을 끝까지 확인하신 뒤, 실행하려면 **'{confirm_phrase(digest)}'**라고 정확히 입력해 주십시오. "
        "'응/확인'만으로는 실행되지 않습니다."
    )


class ApprovalRegistry:
    """확인 게이트가 발급하고 플러그인이 1회 소비하는 승인 토큰 저장소 (프로세스 메모리 전용)"""

    def __init__(self) -> None:
        self._secret = secrets.token_bytes(32)
        self._issued: Dict[str, float] = {}
        self._lock = threading.Lock()

    def _sign(self, session_id: str, language: str, digest: str, nonce: str, expires: float) -> str:
        msg = f"{session_id}|{language}|{digest}|{nonce}|{expires:.3f}".encode("utf-8")
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def issue(self, session_id: str, language: str, approved_sha256: str) -> Dict[str, Any]:
        nonce = secrets.token_hex(16)
        expires = round(time.time() + APPROVAL_TTL_SEC, 3)
        with self._lock:
            now = time.time()
            for n in [n for n, exp in self._issued.items() if exp < now]:
                self._issued.pop(n, None)
            self._issued[nonce] = expires
        return {
            "session_id": session_id,
            "language": language,
            "sha256": approved_sha256,
            "nonce": nonce,
            "expires": expires,
            "sig": self._sign(session_id, language, approved_sha256, nonce, expires),
        }

    def consume(self, approval: Any, *, language: str, script: str) -> Tuple[bool, str]:
        """플러그인이 실행 직전에 호출. 통과하면 토큰은 즉시 소멸 (재사용 불가)"""
        if not isinstance(approval, dict):
            return False, "승인 토큰이 없습니다. 안전 확인 게이트를 거친 실행만 허용됩니다."
        try:
            session_id = str(approval["session_id"])
            tok_lang = str(approval["language"])
            digest = str(approval["sha256"])
            nonce = str(approval["nonce"])
            expires = float(approval["expires"])
            sig = str(approval["sig"])
        except (KeyError, TypeError, ValueError):
            return False, "승인 토큰 형식이 올바르지 않습니다."
        expected = self._sign(session_id, tok_lang, digest, nonce, expires)
        if not hmac.compare_digest(sig, expected):
            return False, "승인 토큰 서명이 올바르지 않습니다."
        with self._lock:
            known = self._issued.pop(nonce, None)  # 검증 결과와 무관하게 1회 소비
        if known is None:
            return False, "이미 사용했거나 발급되지 않은 승인 토큰입니다."
        if time.time() > expires:
            return False, "승인 토큰이 만료되었습니다. 다시 요청해 주십시오."
        if str(language).strip().lower() != tok_lang:
            return False, "승인된 언어와 실행 언어가 다릅니다."
        if not hmac.compare_digest(script_sha256(script), digest):
            return False, "승인된 스크립트와 실행하려는 스크립트의 SHA-256이 다릅니다. 실행을 거부합니다."
        allowed, reason = session_allowed(session_id)
        if not allowed:
            return False, reason
        return True, ""


approval_registry = ApprovalRegistry()


def consume_approval(approval: Any, *, language: str, script: str) -> Tuple[bool, str]:
    """플러그인 공개 진입점: script_gate.consume_approval(kwargs.get(APPROVAL_KEY), language=..., script=...)"""
    return approval_registry.consume(approval, language=language, script=script)
