"""허브 네트워크 경계 테스트. 전체 스위트는 데이터 없는 임시 소스 복제본에서 실행합니다."""

import re
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from core import hub_auth
from core.hub_auth import HubAuthMiddleware, effective_bind_host, evaluate_access

TOKEN = "piru-test-token-" + "x" * 32
PORT = 8088
REMOTE = ("192.0.2.20", 51000)
LOCAL = ("127.0.0.1", 51000)
PUBLIC_ROUTES = {
    "/", "/favicon.ico", "/health", "/knowledge/graph", "/manifest.json",
    "/mobile", "/mobile/badge-96.png", "/mobile/icon.svg", "/monitor", "/sw.js",
}
PUBLIC_ICON_ROUTE = "/mobile/icon-{size}.png"


def mini_app(token: str) -> FastAPI:
    app = FastAPI()
    app.add_middleware(HubAuthMiddleware, token_getter=lambda: token, port_getter=lambda: PORT)

    @app.get("/protected")
    def protected_get():
        return {"ok": True}

    @app.post("/protected")
    def protected_post():
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"status": "online"}

    @app.get("/boot-shell/assets/vrm.js")
    def vrm():
        return {"ok": True}

    @app.websocket("/ws/{device_id}")
    async def ws(websocket: WebSocket, device_id: str):
        await websocket.accept()
        await websocket.send_json({"device": device_id})
        await websocket.close()

    return app


def client(app, peer=REMOTE):
    return TestClient(app, base_url=f"http://127.0.0.1:{PORT}", client=peer)


class BindHostTest(unittest.TestCase):
    def test_without_token_lan_bind_falls_back_to_loopback(self):
        self.assertEqual(effective_bind_host("0.0.0.0", ""), "127.0.0.1")
        self.assertEqual(effective_bind_host("192.168.0.5", "   "), "127.0.0.1")
        self.assertEqual(effective_bind_host("", ""), "127.0.0.1")

    def test_local_bind_kept_and_token_allows_lan(self):
        self.assertEqual(effective_bind_host("127.0.0.1", ""), "127.0.0.1")
        self.assertEqual(effective_bind_host("localhost", ""), "localhost")
        self.assertEqual(effective_bind_host("0.0.0.0", TOKEN), "0.0.0.0")


class RemoteAccessTest(unittest.TestCase):
    def test_remote_is_disabled_without_token(self):
        c = client(mini_app(""))
        for path in ("/protected", "/health"):
            self.assertEqual(c.get(path).status_code, 403, path)
        self.assertEqual(c.get("/protected", headers={"Authorization": "Bearer anything"}).status_code, 403)

    def test_missing_or_wrong_token_is_401(self):
        c = client(mini_app(TOKEN))
        missing = c.get("/protected")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(c.get("/protected", headers={"Authorization": "Bearer wrong"}).status_code, 401)
        self.assertEqual(c.get("/protected", params={"token": TOKEN[:-1]}).status_code, 401)
        self.assertEqual(c.post("/protected", headers={"Authorization": TOKEN}).status_code, 401)  # Bearer 접두사 없음

    def test_valid_token_by_header_or_query(self):
        c = client(mini_app(TOKEN))
        self.assertEqual(c.get("/protected", headers={"Authorization": f"Bearer {TOKEN}"}).status_code, 200)
        self.assertEqual(c.get("/protected", headers={"Authorization": f"bearer {TOKEN}"}).status_code, 200)
        self.assertEqual(c.post("/protected", params={"token": TOKEN}).status_code, 200)

    def test_remote_proxy_headers_cannot_grant_local_access(self):
        forged = {
            "X-Forwarded-For": "127.0.0.1",
            "Forwarded": "for=127.0.0.1",
            "X-Real-IP": "127.0.0.1",
        }
        for token, status in ((TOKEN, 401), ("", 403)):
            with client(mini_app(token)) as c:
                for headers in (*({key: value} for key, value in forged.items()), forged):
                    with self.subTest(status=status, headers=headers):
                        self.assertFalse(hub_auth.is_local_peer(REMOTE[0], {k.lower(): v for k, v in headers.items()}))
                        self.assertEqual(c.post("/protected", headers=headers).status_code, status)

    def test_token_variants_have_the_same_rules_on_http_and_websocket(self):
        wrong = TOKEN.upper()
        cases = (
            ("valid header only in conflict", f"Bearer {TOKEN}", [wrong], True),
            ("valid query only in conflict", f"Bearer {wrong}", [TOKEN], True),
            ("header whitespace", f"Bearer   {TOKEN}  ", [], True),
            ("query whitespace", None, [f" {TOKEN} "], True),
            ("different case", f"Bearer {wrong}", [wrong], False),
            ("first query value valid", None, [TOKEN, wrong], True),
            ("last query value valid", None, [wrong, TOKEN], True),
            ("no valid query value", None, [wrong, ""], False),
            ("empty bearer", "Bearer", [], False),
            ("blank bearer", "Bearer   ", [""], False),
            ("empty bearer with valid query", "Bearer", [TOKEN], True),
        )
        with client(mini_app(TOKEN)) as c:
            for label, authorization, query_tokens, allowed in cases:
                with self.subTest(case=label):
                    headers = {"Authorization": authorization} if authorization is not None else {}
                    params = [("token", token) for token in query_tokens]
                    response = c.post("/protected", headers=headers, params=params)
                    self.assertEqual(response.status_code, 200 if allowed else 401)
                    if allowed:
                        with c.websocket_connect("/ws/phone", headers=headers, params=params) as ws:
                            self.assertEqual(ws.receive_json(), {"device": "phone"})
                    else:
                        with self.assertRaises(WebSocketDisconnect) as closed:
                            with c.websocket_connect("/ws/phone", headers=headers, params=params):
                                pass
                        self.assertEqual(closed.exception.code, 1008)

    def test_public_paths_open_only_when_token_configured(self):
        self.assertEqual(client(mini_app(TOKEN)).get("/health").status_code, 200)
        self.assertEqual(client(mini_app("")).get("/health").status_code, 403)

    def test_proxied_loopback_is_treated_as_remote(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        self.assertEqual(c.get("/protected", headers={"X-Forwarded-For": "192.168.0.9"}).status_code, 401)
        self.assertEqual(c.get("/protected", headers={"Tailscale-User-Login": "someone@example.com"}).status_code, 401)
        self.assertEqual(c.get("/protected", headers={"X-Forwarded-For": "192.168.0.9",
                                                       "Authorization": f"Bearer {TOKEN}"}).status_code, 200)

    def test_unknown_peer_is_not_local(self):
        decision = evaluate_access(peer_host="", headers={}, path="/protected", query_string="",
                                   expected_token=TOKEN, server_port=PORT)
        self.assertEqual(decision[0], 401)


class LocalExceptionTest(unittest.TestCase):
    def test_local_without_origin_needs_no_token(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        self.assertEqual(c.get("/protected").status_code, 200)
        self.assertEqual(c.post("/protected").status_code, 200)

    def test_local_same_origin_allowed(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        for origin in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            self.assertEqual(c.post("/protected", headers={"Origin": origin}).status_code, 200, origin)

    def test_local_foreign_origin_rejected(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        for origin in ("https://example.com", "http://127.0.0.1:9999", "http://localhost", "null",
                       "http://127.0.0.1.example.com:8088"):
            self.assertEqual(c.post("/protected", headers={"Origin": origin}).status_code, 403, origin)

    def test_loopback_origin_variants(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        for origin, status in (
            (f"http://LOCALHOST:{PORT}", 200),
            (f"http://[::1]:{PORT}", 200),
            (f"https://127.0.0.1:{PORT}", 200),
            ("http://127.0.0.1", 403),
            ("https://127.0.0.1", 403),
        ):
            with self.subTest(origin=origin):
                self.assertEqual(c.post("/protected", headers={"Origin": origin}).status_code, status)

    def test_origin_with_trailing_slash_is_rejected(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        response = c.post("/protected", headers={"Origin": f"http://127.0.0.1:{PORT}/"})
        self.assertEqual(response.status_code, 403)

    def test_duplicate_origin_with_foreign_value_last_is_rejected(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        headers = [("Origin", f"http://127.0.0.1:{PORT}"), ("Origin", "https://example.com")]
        self.assertEqual(c.post("/protected", headers=headers).status_code, 403)

    def test_duplicate_origin_with_local_value_last_is_rejected(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        headers = [("Origin", "https://example.com"), ("Origin", f"http://127.0.0.1:{PORT}")]
        self.assertEqual(c.post("/protected", headers=headers).status_code, 403)

    def test_null_origin_only_for_avatar_sandbox_module(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        self.assertEqual(c.get("/boot-shell/assets/vrm.js", headers={"Origin": "null"}).status_code, 200)
        self.assertEqual(c.get("/protected", headers={"Origin": "null"}).status_code, 403)


class WebSocketTest(unittest.TestCase):
    def assert_closed_1008(self, c, url, headers=None):
        with self.assertRaises(WebSocketDisconnect) as closed:
            with c.websocket_connect(url, headers=headers or {}):
                pass
        self.assertEqual(closed.exception.code, 1008)

    def test_remote_ws_requires_token(self):
        c = client(mini_app(TOKEN))
        self.assert_closed_1008(c, "/ws/phone")
        self.assert_closed_1008(c, "/ws/phone?token=wrong")
        with c.websocket_connect(f"/ws/phone?token={TOKEN}") as ws:
            self.assertEqual(ws.receive_json(), {"device": "phone"})
        with c.websocket_connect("/ws/phone", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
            self.assertEqual(ws.receive_json(), {"device": "phone"})

    def test_remote_ws_disabled_without_token(self):
        self.assert_closed_1008(client(mini_app("")), "/ws/phone")

    def test_local_ws_origin_rules(self):
        c = client(mini_app(TOKEN), peer=LOCAL)
        with c.websocket_connect("/ws/pc") as ws:
            self.assertEqual(ws.receive_json(), {"device": "pc"})
        self.assert_closed_1008(c, "/ws/pc", headers={"Origin": "https://example.com"})


class ServerIntegrationTest(unittest.TestCase):
    """실제 server.app에서 거부 경로와 공개 화면 껍데기, /health 노출 범위를 확인합니다."""

    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server

    def remote(self):
        return TestClient(self.server.app, base_url=f"http://127.0.0.1:{PORT}", client=REMOTE)

    def test_public_list_matches_real_routes(self):
        routes = {route.path for route, _ in self.route_handlers()}
        self.assertEqual(hub_auth.PUBLIC_PATHS, PUBLIC_ROUTES)
        self.assertLessEqual(PUBLIC_ROUTES | {PUBLIC_ICON_ROUTE}, routes)
        self.assertLessEqual({"/boot-shell/action", "/sleep-overlay/status", "/ws/{device_id}"}, routes)

    def route_handlers(self):
        # 최신 FastAPI는 include_router() 결과를 지연 전개합니다.
        routes = self.server.app.routes
        try:
            from fastapi.routing import iter_route_contexts
        except ImportError:
            return [(route, route) for route in routes]
        return [(route, route.original_route) for route in iter_route_contexts(routes)]

    def test_all_registered_routes_are_guarded_before_dispatch(self):
        async def handler_probe(scope, receive, send):
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.accept"})
                await send({"type": "websocket.close", "code": 1000})
            else:
                await send({"type": "http.response.start", "status": 204, "headers": []})
                await send({"type": "http.response.body", "body": b""})

        routes = self.route_handlers()
        protected = []
        probes_by_path = {}
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.server.settings, "PIRU_ACCESS_TOKEN", TOKEN))
            c = self.remote()
            stack.callback(c.close)
            for route, handler in routes:
                self.assertIsInstance(handler, (Route, WebSocketRoute), route.path)
                # 중첩 라우터의 동일 경로 등록도 모두 모킹합니다. 일치한 첫 핸들러가 같은 probe를 호출합니다.
                key = (isinstance(handler, WebSocketRoute), route.path)
                if key not in probes_by_path:
                    probes_by_path[key] = AsyncMock(side_effect=handler_probe)
                probe = probes_by_path[key]
                stack.enter_context(patch.object(handler, "handle", new=probe))
                if isinstance(handler, Route) and route.path in PUBLIC_ROUTES | {PUBLIC_ICON_ROUTE}:
                    continue
                path = re.sub(r"\{[^{}]+\}", "123", route.path)
                self.assertIsNotNone(route.path_regex.fullmatch(path), route.path)
                protected.append((route, handler, probe, path))

            self.assertTrue(protected)
            for route, handler, probe, path in protected:
                if isinstance(handler, WebSocketRoute):
                    with self.subTest(path=route.path, method="WebSocket"):
                        with self.assertRaises(WebSocketDisconnect) as closed:
                            with c.websocket_connect(path):
                                pass
                        self.assertEqual(closed.exception.code, 1008)
                        probe.assert_not_called()
                        with c.websocket_connect(path, params={"token": TOKEN}) as ws:
                            self.assertEqual(ws.receive()["code"], 1000)
                        probe.assert_awaited_once()
                        probe.reset_mock()
                    continue
                for method in sorted(route.methods):
                    with self.subTest(path=route.path, method=method):
                        self.assertEqual(c.request(method, path, follow_redirects=False).status_code, 401)
                        probe.assert_not_called()
                        authorized = c.request(method, path, headers={"Authorization": f"Bearer {TOKEN}"})
                        self.assertEqual(authorized.status_code, 204)
                        probe.assert_awaited_once()
                        probe.reset_mock()

    def test_nonpublic_path_variants_reject_remote_before_dispatch(self):
        with patch.object(self.server.settings, "PIRU_ACCESS_TOKEN", TOKEN):
            c = self.remote()
            self.addCleanup(c.close)
            for method, path in (
                ("GET", "/health/"), ("POST", "//chat"), ("POST", "/chat?x=1"),
                ("GET", "/Mobile"), ("POST", "/%63hat"), ("GET", "/health%2f"),
            ):
                with self.subTest(method=method, path=path):
                    response = c.request(method, f"http://127.0.0.1:{PORT}{path}", follow_redirects=False)
                    self.assertEqual(response.status_code, 401)
            self.assertEqual(c.get("/%68ealth").json(), {"status": "online"})

    def test_icon_prefix_outside_a_public_icon_is_rejected(self):
        with patch.object(self.server.settings, "PIRU_ACCESS_TOKEN", TOKEN):
            c = self.remote()
            self.addCleanup(c.close)
            self.assertEqual(c.get("/mobile/icon-../", follow_redirects=False).status_code, 401)

    def test_page_shells_public_but_their_data_protected(self):
        with patch.object(self.server.settings, "PIRU_ACCESS_TOKEN", TOKEN), \
             patch.object(self.server.settings, "SERVER_PORT", PORT):
            c = self.remote()
            for shell in ("/monitor", "/knowledge/graph"):
                self.assertEqual(c.get(shell).status_code, 200, shell)
            for data in ("/monitor/data", "/knowledge/graph/data", "/profile", "/events"):
                self.assertEqual(c.get(data).status_code, 401, data)
            self.assertEqual(c.post("/chat", json={"message": "안녕"}).status_code, 401)
            for data in ("/monitor/data", "/knowledge/graph/data"):
                self.assertIsNone(evaluate_access(
                    peer_host=REMOTE[0], headers={"authorization": f"Bearer {TOKEN}"}, path=data,
                    query_string="", expected_token=TOKEN, server_port=PORT))

    def test_health_hides_details_from_remote(self):
        with patch.object(self.server.settings, "PIRU_ACCESS_TOKEN", TOKEN), \
             patch.object(self.server.settings, "SERVER_PORT", PORT):
            self.assertEqual(self.remote().get("/health").json(), {"status": "online"})
            local = TestClient(self.server.app, base_url=f"http://127.0.0.1:{PORT}", client=LOCAL).get("/health").json()
            self.assertIn("connected_devices", local)

    def test_remote_disabled_without_token_on_real_app(self):
        with patch.object(self.server.settings, "PIRU_ACCESS_TOKEN", ""):
            c = self.remote()
            self.assertEqual(c.get("/").status_code, 403)
            self.assertEqual(c.post("/chat", json={"message": "안녕"}).status_code, 403)
            with self.assertRaises(WebSocketDisconnect) as closed:
                with c.websocket_connect("/ws/phone"):
                    pass
            self.assertEqual(closed.exception.code, 1008)


class StaleInheritedEnvTest(unittest.TestCase):
    """토큰을 넣기 전에 뜬 부모(제어 센터 등)가 빈 PIRU_ACCESS_TOKEN을 물려줘도 새 .env가 우선하는지 확인합니다.
    실제 .env 대신 임시 루트에 config.py·hub_auth.py와 가짜 .env를 만들어 하위 프로세스로 검증합니다."""

    def test_new_env_file_wins_over_stale_parent_environment(self):
        import os
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="piru-test-env-") as directory:
            root = Path(directory)
            (root / "core").mkdir()
            for name in ("config.py", "hub_auth.py"):
                shutil.copy2(project / "core" / name, root / "core" / name)
            (root / ".env").write_text(f"SERVER_HOST=0.0.0.0\nPIRU_ACCESS_TOKEN={TOKEN}\n", encoding="utf-8")
            env = {**os.environ, "PIRU_ACCESS_TOKEN": "", "SERVER_HOST": "0.0.0.0", "PYTHONUTF8": "1"}
            env.pop("PYTHONPATH", None)
            code = ("from core.config import settings; from core.hub_auth import effective_bind_host; "
                    "print(effective_bind_host(settings.SERVER_HOST, settings.PIRU_ACCESS_TOKEN), len(settings.PIRU_ACCESS_TOKEN))")
            result = subprocess.run([sys.executable, "-c", code], cwd=root, env=env,
                                    capture_output=True, encoding="utf-8", timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ["0.0.0.0", str(len(TOKEN))])


if __name__ == "__main__":
    unittest.main()
