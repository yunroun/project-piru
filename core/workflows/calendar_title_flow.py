"""Deterministic calendar title edits. Calendar writes require the safety gate."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
_PREFIX = re.compile(
    r"^\s*\[?\s*(?:[01]?\d|2[0-3]):[0-5]\d"
    r"(?:\s*[~～〜–—-]\s*(?:[01]?\d|2[0-3]):[0-5]\d)?"
    r"(?:\s*[\]|:：–—-]\s*|\s+)"
)
_QUOTED = re.compile(r'["“‘\']([^"“”‘’\']+)["”’\']')
_EDIT = re.compile(r"빼|지워|지우|제거|없애|없도록|적을\s*필요|수정|바꿔|변경|고쳐|정리")
_TIME = re.compile(r"시간|\d{1,2}:\d{2}")
_CALENDAR = re.compile(r"일정|캘린더|달력")
_DELETE = re.compile(r"삭제|지워|지우|취소|없애|제거")
_BULK = re.compile(r"제외|빼고|말고|앞으로|이후|전부|모두|싹|일괄|여러|\d+\s*개|(?:일정|반복)\s*들")


def needs_bulk_delete_review(text: str) -> bool:
    if not (_CALENDAR.search(text) and _DELETE.search(text)):
        return False
    if re.search(r"제목|시간\s*표기", text) and not re.search(r"(?:일정|반복분)(?:은|을|도)?\s*(?:다\s*)?(?:삭제|취소|지워)", text):
        return False
    return bool(_BULK.search(text) or re.search(r"\b다\s*(?:삭제|지워|지우|취소|없애)", text))


def is_title_request(text: str) -> bool:
    if not _EDIT.search(text):
        return False
    if re.search(r"메일|파일명|문서", text) and not _CALENDAR.search(text):
        return False
    if "제목" in text:
        return bool(_CALENDAR.search(text) or _TIME.search(text))
    if _CALENDAR.search(text) and re.search(r"시간(?:대)?(?:을|를|은|는)?\s*(?:바꿔|변경|수정)|일정(?:을|를)?\s*(?:옮겨|미뤄)", text):
        return True
    return bool(_TIME.search(text) and (
        re.search(r"적어|적을|붙은|붙여|표기|글씨", text)
        or re.search(r"시간(?:대(?:까지)?(?:만|는)?|만)\s*(?:빼|지워|지우|제거)", text)
    ))


def _date_range(text: str, today: date):
    iso = re.search(r"\b\d{4}-\d{1,2}-\d{1,2}\b", text)
    korean = re.search(r"(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일", text)
    if iso:
        day = date(*map(int, iso[0].split("-")))
    elif korean:
        day = date(int(korean[1] or today.year), int(korean[2]), int(korean[3]))
    elif "오늘" in text:
        day = today
    elif "내일" in text:
        day = today + timedelta(days=1)
    elif re.search(r"이번\s*주", text):
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=7)
    elif re.search(r"이번\s*달|이달", text):
        start = today.replace(day=1)
        return start, (start + timedelta(days=32)).replace(day=1)
    else:
        return None
    return day, day + timedelta(days=1)


async def handle_title_request(session_id: str, text: str) -> str | None:
    if not is_title_request(text):
        return None

    from asyncio import to_thread
    from core.permissions import permission_manager
    from core.workflows.safe_action_guard import safe_action_guard
    from tools.registry import registry

    action = "apply_title_edits"
    perm = permission_manager.check(session_id, "google_calendar", {"action": action})
    if not perm["allowed"]:
        return perm["block_message"]
    names = _QUOTED.findall(text)
    strip = bool(_TIME.search(text) and re.search(r"빼|지워|지우|제거|없애|없도록|적을\s*필요|글씨만", text))
    if not strip and "제목" not in text:
        return "일정 자체의 시간을 옮기려는 요청으로 보입니다. 이 경로에서는 기존 일정 제목만 수정할 수 있습니다."
    if not strip and len(names) != 2:
        return '바꿀 일정을 지정해 주세요. 예를 들어 오늘 일정의 제목을 "기존 제목"에서 "새 제목"으로 바꿔 달라고 말씀해 주세요.'
    try:
        today = datetime.now(KST).date()
        days = _date_range(text, today)
    except ValueError:
        return "날짜를 확인해 주세요. 예를 들어 12월 9일이나 오늘처럼 말씀해 주세요."
    if days is None and not names:
        return '어느 일정의 제목에서 시간을 뺄까요? 예를 들어 “오늘 일정 제목에 붙은 시각만 빼 줘”라고 날짜를 지정해 주세요.'
    days = days or (today, today + timedelta(days=31))
    series = re.search(r"반복\s*(?:일정|시리즈)?\s*(?:도\s*)?(?:전체|전부)|전체\s*반복", text)
    occurrence = re.search(r"이번\s*(?:회차|것)만|(?:오늘|해당\s*날짜)\s*(?:것)?만", text)
    if series and occurrence:
        return "반복 일정 전체와 이번 회차 중 어느 쪽을 수정할지 골라 주세요."
    scope = "series" if series else "occurrence" if occurrence else ""
    tool = registry.tools.get("google_calendar")
    if not tool:
        return "구글 캘린더 도구를 사용할 수 없습니다."
    plan, message = await to_thread(
        tool.plan_title_edits, *days, names[0] if names else "", None if strip else names[1], scope,
    )
    if not plan:
        return message
    return safe_action_guard.stage_action(
        session_id, "google_calendar", {"action": action, "edits": plan}, calendar_title_plan=True,
    )


def strip_clock_prefix(title: str) -> str:
    cleaned = _PREFIX.sub("", title, count=1).strip()
    return cleaned if cleaned and cleaned != title.strip() else title
