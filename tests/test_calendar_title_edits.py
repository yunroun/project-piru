import asyncio
import copy
import unittest
from datetime import date
from unittest.mock import Mock, patch


def event(eid, title, *, series=None, hour="07:00"):
    value = {
        "id": eid, "summary": title, "status": "confirmed", "etag": f'"{eid}-1"',
        "start": {"dateTime": f"2026-12-09T{hour}:00+09:00"},
        "end": {"dateTime": f"2026-12-09T{hour}:00+09:00"},
        "organizer": {"self": True}, "reminders": {"useDefault": True}, "description": "keep",
    }
    if series:
        value["recurringEventId"] = series
    return value


class CalendarTitleEditsTest(unittest.TestCase):
    def setUp(self):
        from tools.plugins.calendar_tool import GoogleCalendarTool

        self.tool = GoogleCalendarTool()
        self.api = Mock()
        self.items = {}
        self.occurrences = []
        self.api.list.return_value.execute.side_effect = lambda: {
            "items": [copy.deepcopy(self.items[key]) for key in self.occurrences],
        }
        self.api.get.side_effect = lambda **args: Mock(
            execute=lambda: copy.deepcopy(self.items[args["eventId"]]),
        )
        self.api.patch.side_effect = self.patch_event
        self.tool._get_calendar_service = Mock(return_value=(Mock(events=lambda: self.api), "OK"))
        self.tool._notify_hud_updated = Mock()

    def patch_event(self, *, eventId, body, **kwargs):
        request = Mock(headers={})

        def execute():
            self.assertEqual(request.headers["If-Match"], self.items[eventId]["etag"])
            self.assertEqual(set(body), {"summary"})
            self.items[eventId].update(body)
            return copy.deepcopy(self.items[eventId])

        request.execute.side_effect = execute
        return request

    def plan(self, scope="", name="", title=None):
        return self.tool.plan_title_edits(date(2026, 12, 9), date(2026, 12, 10), name, title, scope)

    def test_strip_uses_existing_id_and_is_idempotent(self):
        self.items = {"task": event("task", "07:00~08:00 | Morning")}
        self.occurrences = ["task"]
        before = copy.deepcopy(self.items["task"])
        edits, _ = self.plan()
        self.assertEqual(edits[0]["new"], "Morning")
        self.api.patch.assert_not_called()
        self.assertEqual(self.tool.apply_title_edits(edits)["status"], "success")
        self.assertEqual(self.plan()[0], [])
        before["summary"] = "Morning"
        self.assertEqual(self.items["task"], before)
        self.api.patch.assert_called_once()
        self.api.insert.assert_not_called()
        self.api.delete.assert_not_called()

    def test_ambiguity_and_revision_change_do_not_write(self):
        self.items = {"old": event("old", "[07:00] Morning"), "already": event("already", "Morning")}
        self.occurrences = ["old", "already"]
        self.assertEqual(self.plan()[0], [])
        self.occurrences.pop()
        edits, _ = self.plan()
        self.items["old"]["etag"] = '"changed"'
        self.assertEqual(self.tool.apply_title_edits(edits)["status"], "error")
        self.api.patch.assert_not_called()

    def test_recurring_choice_resolves_occurrence_or_series(self):
        self.items = {"one": event("one", "07:00 Morning", series="daily"), "daily": event("daily", "07:00 Morning")}
        self.items["daily"]["recurrence"] = ["RRULE:FREQ=DAILY"]
        self.occurrences = ["one"]
        self.assertEqual(self.plan()[0], [])
        self.assertEqual(self.plan("occurrence")[0][0]["event_id"], "one")
        self.assertEqual(self.plan("series")[0][0]["event_id"], "daily")

    def test_approval_is_required_and_reports_only_verified_writes(self):
        from core.brain import PiruBrain
        from core.workflows.safe_action_guard import safe_action_guard
        from tools.registry import registry

        self.items = {"one": event("one", "07:00 Morning")}
        self.occurrences = ["one"]
        brain = PiruBrain.__new__(PiruBrain)  # No LLM client is available on this path.
        with patch.dict(registry.tools, {"google_calendar": self.tool}), patch("core.brain.memory"):
            original = "지금 바탕화면 달력이나 구글 캘린더에 07:00~08:00 이런 걸 적을 필요가 없어. 글씨만 있도록 수정해."
            self.assertIn("어느 일정", asyncio.run(brain.think_and_reply(original, session_id="calendar-test")))
            request = "2026-12-09 일정 제목에서 시간만 빼 줘"
            preview = asyncio.run(brain.think_and_reply(request, session_id="calendar-test"))
            self.assertIn("07:00 Morning → Morning", preview)
            self.api.patch.assert_not_called()
            reply = asyncio.run(brain.think_and_reply("확인", session_id="calendar-test"))
            self.assertIn("제목 1건", reply)
            self.assertIn("바꿀 제목이 없습니다", asyncio.run(brain.think_and_reply(request, session_id="calendar-test")))
            self.api.insert.assert_not_called()
            self.assertFalse(safe_action_guard.has_pending("calendar-test"))

    def test_unverified_write_does_not_report_success(self):
        self.items = {"one": event("one", "07:00 Morning")}
        self.occurrences = ["one"]
        edits, _ = self.plan()
        self.api.patch.side_effect = None
        self.api.patch.return_value = Mock(headers={})
        result = self.tool.apply_title_edits(edits)
        self.assertEqual(result["status"], "error")
        self.assertIn("미확인 1건", result["message"])

    def test_bulk_delete_with_exceptions_never_reaches_model_or_single_delete(self):
        from core.brain import PiruBrain
        from core.workflows.safe_action_guard import safe_action_guard

        brain = PiruBrain.__new__(PiruBrain)
        request = "저번에 추가했던 12월에 있는 일정들 삭제해줘. 8일 발표랑 18일 합격발표를 제외하고 앞으로의 일정은 다 삭제하면 돼."
        with patch("core.brain.memory"):
            reply = asyncio.run(brain.think_and_reply(request, session_id="calendar-delete-preview-test"))
        self.assertIn("전체를 보류", reply)
        self.assertFalse(safe_action_guard.has_pending("calendar-delete-preview-test"))

    def test_single_delete_requires_unique_match_and_verifies_result(self):
        self.items = {"one": event("one", "Morning"), "two": event("two", "Morning")}
        self.occurrences = ["one", "two"]
        request = {"action": "delete", "summary": "Morning", "event_date": "2026-12-09"}
        self.assertEqual(asyncio.run(self.tool.execute(**request))["status"], "error")
        self.api.delete.assert_not_called()
        self.occurrences.pop()
        deletion = Mock(headers={})
        self.api.delete.return_value = deletion
        result = asyncio.run(self.tool.execute(**request))
        self.assertIn("제거됐는지 확인하지 못했습니다", result["message"])
        self.assertEqual(result["status"], "error")
        self.assertEqual(deletion.headers["If-Match"], '"one-1"')

        deletion.execute.side_effect = lambda: self.items["one"].update(status="cancelled")
        self.assertEqual(asyncio.run(self.tool.execute(**request))["status"], "success")
