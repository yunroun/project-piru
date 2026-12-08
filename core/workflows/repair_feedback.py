"""Capture corrections and build review artifacts without changing running code."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.config import BASE_DIR

CASE_DIR = BASE_DIR / "data" / "repair_cases"
_LOCK = threading.Lock()
_CURRENT = ContextVar("piru_repair_trace", default=None)
_LATEST = OrderedDict()
_KEY = re.compile(r"[a-f0-9]{12}")
_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_CORRECTION = re.compile(r"^(?:피루\s*교정\s*[:：]|방금\s*(?:그건\s*)?내가\s*원한\s*게\s*아니야\s*[:：.!?,]?)\s*(.*)$", re.S)
_DRAFT = re.compile(r"^피루\s*수정안(?:\s+([a-f0-9]{12}))?(?:\s*(?:만들어\s*줘))?[.!]?$")
_STATUS = {"success", "error", "failed", "fail", "blocked", "pending", "need_auth", "partial"}
_KST = timezone(timedelta(hours=9))


def _write_case(case):
    CASE_DIR.mkdir(parents=True, exist_ok=True)
    path = CASE_DIR / (case["id"] + ".json")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _cases(owner, case_id=None):
    with _LOCK:
        paths = [CASE_DIR / (case_id + ".json")] if case_id else list(CASE_DIR.glob("*.json"))
        cases = []
        for path in paths:
            try:
                case = json.loads(path.read_text(encoding="utf-8"))
                if case.get("owner") == owner and _KEY.fullmatch(case.get("id", "")):
                    cases.append(case)
            except (OSError, ValueError):
                continue
        return sorted(cases, key=lambda item: item["created"], reverse=True)


def _save_correction(owner, correction):
    with _LOCK:
        previous = _LATEST.get(owner)
        if not previous or time.monotonic() - previous["at"] > 20 * 60:
            return None
        case = {
            "id": secrets.token_hex(6), "owner": owner,
            "created": datetime.now(_KST).isoformat(timespec="seconds"),
            "request": previous["request"], "observed": previous["tools"],
            "turn_status": previous["status"], "correction": correction[:1000],
            "area": _classify(previous["request"], correction, previous["tools"]),
        }
        _write_case(case)
        return case


def _classify(request, correction, tools):
    text = request + " " + correction
    if any(call["tool"] == "google_calendar" for call in tools) or re.search(r"일정|캘린더|달력", text):
        return "calendar"
    if any(call["tool"] == "todo_manager" for call in tools) or re.search(r"할\s*일|투두", text):
        return "todo"
    return "unknown"


def owner_key(session_id):
    from core.memory import memory

    thread = memory.get_active_thread(session_id)
    return hashlib.sha256(f"{session_id}\0{thread}".encode()).hexdigest()


async def observe_turn(owner, request, stream):
    observed = []
    status = "interrupted"
    try:
        while True:
            token = _CURRENT.set(observed if owner else None)
            try:
                chunk = await anext(stream)
            except StopAsyncIteration:
                status = "finished"
                break
            finally:
                _CURRENT.reset(token)
            yield chunk
    finally:
        await stream.aclose()
        if owner:
            with _LOCK:
                _LATEST[owner] = {"request": request[:1000], "tools": observed[:20], "status": status, "at": time.monotonic()}
                _LATEST.move_to_end(owner)
                while len(_LATEST) > 64:
                    _LATEST.popitem(last=False)


def observe_result(name, args, result):
    trace = _CURRENT.get()
    if trace is None or len(trace) >= 20 or not _NAME.fullmatch(name):
        return
    action = str(args.get("action", ""))
    status = str(result.get("status", "")).lower() if isinstance(result, dict) else ""
    if isinstance(result, str) and result.startswith(("도구 실행 중 오류", "오류:")):
        status = "error"
    trace.append({"tool": name, "action": action if _NAME.fullmatch(action) else "",
                  "status": status if status in _STATUS else "unknown"})


def _tokens(text):
    return set(re.findall(r"[가-힣a-zA-Z]{2,}", text.casefold()))


async def correction_guard(owner, request):
    """A repeated ambiguous edit should pause for clarification before invoking tools."""
    if not re.search(r"빼|지워|제거|수정|바꿔|변경", request) or re.search(r"신규|새로\s*등록|추가해", request):
        return None
    query = _tokens(request)
    if len(query) < 3:
        return None
    for case in (await asyncio.to_thread(_cases, owner))[:15]:
        if case["area"] not in {"calendar", "todo"}:
            continue
        if not any(call["action"] in {"add", "add_batch"} for call in case["observed"]):
            continue
        old = _tokens(case["request"])
        if len(query & old) >= 3 and len(query & old) / len(query | old) >= .70:
            return "이전 교정과 비슷한 수정 요청입니다. 바꿀 항목과 날짜를 알려 주세요."
    return None


def is_repair_command(text):
    text = text.strip()
    return bool(_CORRECTION.fullmatch(text) or _DRAFT.fullmatch(text) or text == "피루 교정 목록")


async def handle_repair_command(owner, text, llm_call):
    text = text.strip()
    match = _CORRECTION.fullmatch(text)
    if match:
        correction = match.group(1).strip()
        if not correction:
            return "어떤 결과를 원하셨는지 ‘피루 교정: …’ 뒤에 알려 주세요."
        case = await asyncio.to_thread(_save_correction, owner, correction)
        if not case:
            return "이 화면의 직전 요청을 찾지 못했습니다. 재현한 뒤 다시 교정해 주세요."
        return f"교정 사례 {case['id']}를 기록했습니다. ‘피루 수정안 {case['id']}’으로 검토 자료를 만들 수 있습니다."
    draft = _DRAFT.fullmatch(text)
    matches = await asyncio.to_thread(_cases, owner, draft.group(1) if draft else None)
    if not matches:
        return "이 화면에서 해당 교정 사례를 찾지 못했습니다."
    if not draft:
        return "\n".join(f"- {item['id']} · {item['created'][:16]} · {item['area']}" for item in matches[:10])
    from core.subagents.manager import subagent_manager

    # Leave free-form conversation and corrections in the local journal.
    case = matches[0]
    worker_task = {
        "area": case["area"], "observed": case["observed"], "turn_status": case["turn_status"],
        "expected": _expected_intent(case["correction"]),
    }
    result = await subagent_manager.run_ephemeral(
        "RepairDraftWorker", json.dumps(worker_task), "", llm_call, publish_start=False,
    )
    if result.status != "completed":
        return "수정안 생성에 실패했습니다. 교정 기록은 보관되어 있습니다."
    from core.subagents.repair_draft import build_artifacts

    summary = await asyncio.to_thread(build_artifacts, CASE_DIR, case, result.summary)
    return summary


def _expected_intent(text):
    if re.search(r"제목|표기", text):
        return "title_only_edit"
    if re.search(r"수정|변경|바꿔|옮겨", text):
        return "edit_existing"
    if re.search(r"취소|삭제|지워", text):
        return "remove_existing"
    if re.search(r"조회|확인|보여", text):
        return "read_only"
    return "unknown"
