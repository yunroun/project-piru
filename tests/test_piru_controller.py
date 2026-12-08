"""
tests/test_piru_controller.py
Piru Manager 초경량 컨트롤러 보안(로컬 기본 바인딩, CSRF 차단, 가상 IP 필터링) 및
SafeActionGuard 승인 실패 정직 표시/권한 재검증 단위 테스트 (레지스트리·실프로세스 무접촉).
"""

import asyncio
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import piru_controller
from core.workflows.safe_action_guard import SafeActionGuard


class PiruControllerSecurityTest(unittest.TestCase):
    def setUp(self):
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), piru_controller.PiruControllerHandler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_resolve_bind_host_blocks_lan_without_token(self):
        with patch.object(piru_controller.settings, "PIRU_ACCESS_TOKEN", ""):
            self.assertEqual(piru_controller.resolve_bind_host("0.0.0.0"), "127.0.0.1")
        with patch.object(piru_controller.settings, "PIRU_ACCESS_TOKEN", "secret-token"):
            self.assertEqual(piru_controller.resolve_bind_host("0.0.0.0"), "0.0.0.0")

    def test_post_blocked_without_csrf_header(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/power/off", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(req, timeout=3)
        self.assertEqual(ctx.exception.code, 403)

    def test_post_blocked_on_cross_origin(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/power/off",
            method="POST",
            headers={"X-Piru-Manager": "1", "Origin": "https://evil.example"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(req, timeout=3)
        self.assertEqual(ctx.exception.code, 403)

    def test_virtual_ip_filter(self):
        self.assertTrue(piru_controller._is_virtual_ip("192.168.56.1"))
        self.assertTrue(piru_controller._is_virtual_ip("169.254.10.2"))
        self.assertTrue(piru_controller._is_virtual_ip("172.18.0.1"))
        self.assertFalse(piru_controller._is_virtual_ip("192.168.219.109"))
        self.assertFalse(piru_controller._is_virtual_ip("100.80.12.34"))

    def test_status_endpoint_returns_json(self):
        r = self.opener.open(f"http://127.0.0.1:{self.port}/api/status", timeout=3)
        self.assertEqual(r.status, 200)
        data = json.loads(r.read().decode("utf-8"))
        self.assertIn("piru_on", data)
        self.assertIn("lan_urls", data)


class SafeActionGuardHonestyTest(unittest.TestCase):
    def test_failed_execution_does_not_claim_success(self):
        guard = SafeActionGuard()
        guard.stage_action("sess-test", "email_assistant", {"action": "send", "to": "a@b.com"})
        with patch("core.permissions.permission_manager.check", return_value={"allowed": True, "block_message": ""}), \
             patch("tools.registry.registry.execute_tool", new=AsyncMock(return_value={"status": "error", "message": "SMTP 인증 실패"})):
            handled, text = asyncio.run(guard.handle_confirmation_if_any("sess-test", "응"))
        self.assertTrue(handled)
        self.assertIn("완료하지 못했습니다", text)
        self.assertNotIn("요청하신 작업을 완료했습니다", text)
        self.assertIn("SMTP 인증 실패", text)

    def test_confirmation_rechecks_permission(self):
        guard = SafeActionGuard()
        guard.stage_action("sess-remote", "email_assistant", {"action": "send", "to": "a@b.com"})
        with patch("core.permissions.permission_manager.check", return_value={"allowed": False, "block_message": "권한 차단됨"}), \
             patch("tools.registry.registry.execute_tool", new=AsyncMock()) as mock_exec:
            handled, text = asyncio.run(guard.handle_confirmation_if_any("sess-remote", "확인"))
        self.assertTrue(handled)
        self.assertEqual(text, "권한 차단됨")
        mock_exec.assert_not_called()


if __name__ == "__main__":
    unittest.main()
