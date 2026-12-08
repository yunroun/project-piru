import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


class RepairFeedbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from core.workflows import repair_feedback as journal
        from core.subagents import repair_draft as drafts

        self.journal, self.drafts = journal, drafts
        folder = tempfile.TemporaryDirectory(prefix="piru-test-repair-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.directory = self.root / "cases"
        for module, field, value in ((journal, "CASE_DIR", self.directory), (drafts, "BASE_DIR", self.root)):
            change = patch.object(module, field, value)
            change.start()
            self.addCleanup(change.stop)
        for relative in drafts._SOURCE_PATHS["calendar"]:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("def result():\n    return 'original'\n", encoding="utf-8")

    async def remember(self, owner):
        async def reply():
            self.journal.observe_result("google_calendar", {"action": "add", "summary": "PRIVATE SUMMARY"},
                                        {"status": "success", "message": "PRIVATE RESULT"})
            yield "done"

        request = "일정 이름에서 번호 빼 줘 PRIVATE REQUEST"
        async for _ in self.journal.observe_turn(owner, request, reply()):
            pass
        answer = await self.journal.handle_repair_command(owner, "피루 교정: 제목만 수정해야 해 PRIVATE CORRECTION", AsyncMock())
        self.assertIn("기록했습니다", answer)
        return request

    def model(self, path="tools/plugins/calendar_tool.py"):
        return AsyncMock(return_value=json.dumps({
            "diagnosis": "Check the operation before saving.",
            "edits": [{"path": path, "old": "return 'original'", "new": "return 'revised'"}],
            "regression_test": "def test_replay():\n    assert True\n",
        }))

    async def test_draft_uses_trace_but_keeps_private_text_local(self):
        request = await self.remember("owner-a")
        self.assertIsNotNone(await self.journal.correction_guard("owner-a", request))
        self.assertIsNone(await self.journal.correction_guard("owner-b", request))
        case = self.journal._cases("owner-a")[0]
        self.assertEqual(case["observed"], [{"tool": "google_calendar", "action": "add", "status": "success"}])
        self.assertIn(case["id"], await self.journal.handle_repair_command("owner-a", "피루 교정 목록", AsyncMock()))
        model = self.model()
        result = await self.journal.handle_repair_command("owner-a", "피루 수정안 " + case["id"], model)
        self.assertIn("검토용 코드 수정안", result)
        payload = model.await_args.args[1]
        self.assertNotIn("PRIVATE", payload)
        self.assertIn("title_only_edit", payload)
        report = next(self.directory.rglob("review.md")).read_text(encoding="utf-8")
        self.assertIn("PRIVATE CORRECTION", report)
        self.assertIn("테스트는 실행되지 않았습니다", report)
        self.assertIn("revised", next(self.directory.rglob("candidate.diff")).read_text(encoding="utf-8"))
        self.assertTrue(list(self.directory.rglob("regression_test.py.txt")))
        source = self.root / "tools/plugins/calendar_tool.py"
        self.assertIn("original", source.read_text(encoding="utf-8"))
        self.assertIn("찾지 못했습니다", await self.journal.handle_repair_command("owner-b", "피루 수정안 " + case["id"], model))
        self.assertEqual(model.await_count, 1)

    async def test_path_outside_scope_creates_only_a_report(self):
        await self.remember("owner")
        response = await self.journal.handle_repair_command("owner", "피루 수정안", self.model("../.env"))
        self.assertIn("검증에 실패", response)
        self.assertEqual(len(list(self.directory.rglob("review.md"))), 1)
        self.assertFalse(list(self.directory.rglob("candidate.diff")))

    async def test_completed_async_stream_does_not_capture_other_tool_calls(self):
        async def reply():
            yield "interrupted"

        stream = self.journal.observe_turn("owner", "sample", reply())
        await anext(stream)
        self.journal.observe_result("google_calendar", {"action": "add"}, {"status": "success"})
        await asyncio.create_task(stream.aclose())
        await self.journal.handle_repair_command("owner", "피루 교정: sample", AsyncMock())
        case = self.journal._cases("owner")[0]
        self.assertEqual(case["observed"], [])
        self.assertEqual(case["turn_status"], "interrupted")

    async def test_chat_blocks_remote_commands_and_runs_local_workflow(self):
        from core.brain import PiruBrain

        brain = PiruBrain.__new__(PiruBrain)
        await self.remember("owner")
        with patch("core.brain.permission_manager.get_session_tier", return_value=("remote_external", "read_only")):
            self.assertIn("로컬", await brain.think_and_reply("피루 교정 목록", "remote"))
        with patch("core.brain.permission_manager.get_session_tier", return_value=("pc_local", "full")), patch.object(
            self.journal, "owner_key", return_value="owner"
        ):
            self.assertIn(self.journal._cases("owner")[0]["id"], await brain.think_and_reply("피루 교정 목록", "local"))

    async def test_transport_rejects_remote_and_cross_origin(self):
        from fastapi.testclient import TestClient
        import server

        for peer, origin in (("192.0.2.50", None), ("127.0.0.1", "https://example.com")):
            headers = {"Origin": origin} if origin else {}
            client = TestClient(server.app, base_url="http://127.0.0.1", client=(peer, 51000))
            response = client.post("/chat", json={"message": "피루 교정 목록"}, headers=headers)
            self.assertEqual(response.status_code, 403)
            with client.websocket_connect("ws://127.0.0.1/ws/fault-test", headers=headers) as ws:
                ws.receive_json()
                self.assertEqual(ws.receive_json()["type"], "presence")
                self.assertEqual(ws.receive_json()["type"], "mode")
                ws.send_json({"message": "피루 교정 목록"})
                self.assertIn("로컬", ws.receive_json()["chunk"])
                self.assertEqual(ws.receive_json()["type"], "stream_end")
