import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.boot_shell_ui import create_boot_shell_router, parse_voice_command
from core.config import settings
from tools import boot_shell
from setup_boot_shell import WINLOGON, configure

PROJECT = Path(__file__).resolve().parents[1]


def load_tests(loader, suite, pattern):
    # 일반 unittest 실행도 프로젝트의 data/ 대신 복제한 임시 루트를 사용합니다.
    if os.environ.get("PIRU_BOOT_TEST_ROOT") == str(PROJECT) and not (PROJECT / ".env").exists():
        return suite

    def isolated():
        with tempfile.TemporaryDirectory(prefix="piru-boot-tests-") as directory:
            root = Path(directory)
            for name in ("core", "tools", "voice", "tests"):
                shutil.copytree(PROJECT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            for name in ("server.py", "setup_boot_shell.py"):
                shutil.copy2(PROJECT / name, root / name)
            env = {**os.environ, "PIRU_BOOT_TEST_ROOT": str(root), "PYTHONUTF8": "1", "GEMINI_API_KEY": ""}
            env.pop("PYTHONPATH", None)
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_boot_shell.py", "-v"],
                cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=90,
            )
            if result.returncode:
                raise AssertionError(result.stdout + result.stderr)
            print(result.stderr)

    return unittest.TestSuite([unittest.FunctionTestCase(isolated)])


class ShellRoutesTest(unittest.TestCase):
    def setUp(self):
        from core.workflows.safe_action_guard import SafeActionGuard

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.model_path = Path(temporary.name) / "piru.vrm"
        self.greeting_cache = Path(temporary.name) / "greeting.cache"
        self.guard = SafeActionGuard()
        self.app = FastAPI()
        self.app.include_router(create_boot_shell_router(guard=self.guard, avatar_path=self.model_path,
                                                         greeting_cache=self.greeting_cache))
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8088", client=("127.0.0.1", 51000))
        credentials = {"X-Piru-Runner": "register"}
        if settings.PIRU_ACCESS_TOKEN:
            credentials["Authorization"] = "Bearer " + settings.PIRU_ACCESS_TOKEN
        result = self.client.post("/boot-shell/action", headers=credentials, json={"operation": "register"})
        self.assertEqual(result.status_code, 200)
        self.sid = result.json()["session"]
        self.browser = {"X-Piru-Session": self.sid}
        self.runner = {**self.browser, "X-Piru-Runner": result.json()["runner"]}

    def action(self, operation, *, runner=False, headers=None, **fields):
        return self.client.post("/boot-shell/action", headers={
            **(self.runner if runner else self.browser), **(headers or {})
        }, json={"operation": operation, **fields})

    def test_embedded_portrait_and_vrm_presence(self):
        with patch.object(settings, "USER_CALL_NAME", "테스트 <호칭>"):
            page = self.client.get("/boot-shell")
        self.assertIn("테스트 &lt;호칭&gt;", page.text)
        self.assertIn('data-avatar="false"', page.text)
        self.assertEqual(self.client.get("/boot-shell/avatar.vrm").status_code, 404)
        photo = self.client.get("/boot-shell/assets/avatar-portrait.png")
        self.assertEqual(photo.headers["content-type"], "image/png")
        self.assertTrue(photo.content.startswith(b"\x89PNG\r\n\x1a\n"))
        mouth = self.client.get("/boot-shell/assets/avatar-mouth.png")
        self.assertEqual(mouth.headers["content-type"], "image/png")
        self.assertTrue(mouth.content.startswith(b"\x89PNG\r\n\x1a\n"))
        renderer = self.client.get("/boot-shell/assets/mouth.js")
        self.assertEqual(renderer.headers["content-type"], "text/javascript; charset=utf-8")
        svg = self.client.get("/boot-shell/assets/avatar.svg")
        self.assertIn('id="pupils"', svg.text)
        self.assertEqual(svg.headers["content-type"], "image/svg+xml")
        self.model_path.write_bytes(b"test-glb")
        self.assertIn('data-avatar="true"', self.client.get("/boot-shell").text)
        self.assertEqual(self.client.get("/boot-shell/avatar.vrm").content, b"test-glb")

    def test_remote_origin_and_runner_separation(self):
        remote = TestClient(self.app, base_url="http://127.0.0.1:8088")
        self.assertEqual(remote.get("/boot-shell").status_code, 403)
        self.assertEqual(self.action("select", action="desktop", headers={"Origin": "http://other.test"}).status_code, 403)
        self.assertEqual(self.action("status", headers={"X-Forwarded-For": "127.0.0.1"}).status_code, 403)
        self.assertEqual(self.action("poll").status_code, 403)
        self.assertEqual(self.action("register").status_code, 403)
        child = self.client.get("/boot-shell/assets/vrm.js", headers={"Origin": "null"})
        self.assertEqual(child.headers["access-control-allow-origin"], "null")
        self.assertEqual(self.action("select", action="desktop", headers={"Origin": "null"}).status_code, 403)

    def test_power_requires_fresh_matching_confirmation(self):
        staged = self.action("select", action="shutdown").json()
        self.assertTrue(self.guard.has_pending(self.sid))
        self.assertEqual(self.action("poll", runner=True).json()["command"], "")
        self.assertEqual(self.action("confirm", confirmation="wrong").status_code, 409)
        self.assertEqual(self.action("voice", text="시스템 재시작").status_code, 409)
        self.assertEqual(self.action("confirm", confirmation=staged["confirmation"]).status_code, 200)
        self.assertFalse(self.guard.has_pending(self.sid))
        delivery = self.action("poll", runner=True).json()
        self.assertEqual(delivery["command"], "shutdown")
        # 런처가 첫 응답을 받지 못했다면 같은 명령을 다시 전달합니다.
        self.assertEqual(self.action("poll", runner=True).json()["command_id"], delivery["command_id"])
        self.assertEqual(self.action("confirm", confirmation=staged["confirmation"]).status_code, 409)
        self.assertEqual(self.action("poll", runner=True, acknowledged=delivery["command_id"]).json()["command"], "")
        staged = self.action("select", action="restart").json()
        with patch("core.boot_shell_ui.time.monotonic", return_value=time.monotonic() + 31):
            self.assertEqual(self.action("confirm", confirmation=staged["confirmation"]).status_code, 409)
        staged = self.action("select", action="restart").json()
        self.action("cancel")
        self.assertEqual(self.action("confirm", confirmation=staged["confirmation"]).status_code, 409)

    def test_workspace_apps_and_focus_dispatch(self):
        self.assertEqual(self.action("select", action="editor").status_code, 409)
        self.assertEqual(self.action("voice", text="피루 관리자 모드 켜줘").json()["mode"], "workspace")
        self.assertEqual(self.action("select", action="editor").status_code, 200)
        delivery = self.action("poll", runner=True).json()
        self.assertEqual(delivery["command"], "editor")
        self.action("poll", runner=True, acknowledged=delivery["command_id"])
        self.assertEqual(self.action("focus", runner=True).status_code, 409)
        self.assertEqual(self.action("select", action="focus").status_code, 200)
        self.assertEqual(self.action("poll", runner=True).json()["mode"], "focus")
        with patch("core.deep_work.deep_work_shield.activate") as focus:
            self.assertEqual(self.action("focus", runner=True).status_code, 200)
            focus.assert_called_once_with(mute_notifications=False)

    def test_greeting_uses_gemini_wav_and_caches_by_profile(self):
        from google.genai import types
        from core.boot_shell_ui import _greeting_key, _write_greeting
        from voice.tts import DEFAULT_GEMINI_TTS_MODEL, DEFAULT_GEMINI_TTS_STYLE, PiruTTS

        text = "테스트 호칭, 환영합니다. 어떤 모드로 시작할까요?"
        previous_audio = b"RIFF\0\0\0\0WAVElegacy"
        legacy_key = _greeting_key("gemini", DEFAULT_GEMINI_TTS_MODEL, "Puck", DEFAULT_GEMINI_TTS_STYLE, text)
        _write_greeting(self.greeting_cache.with_suffix(".wav.cache"), legacy_key, previous_audio, "[]")

        response = types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(parts=[
            types.Part(inline_data=types.Blob(mime_type="audio/L16;rate=24000", data=b"\0\0" * 240)),
        ]))])
        generate = Mock(return_value=response)
        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))

        with patch.object(settings, "USER_CALL_NAME", "테스트 호칭"), patch.object(
            PiruTTS, "_get_gemini_client", return_value=client,
        ), patch("voice.tts.DEFAULT_GEMINI_TTS_VOICE", "Puck"), patch.object(
            PiruTTS, "synthesize_to_file", new=AsyncMock(),
        ) as edge:
            first = self.client.post("/boot-shell/greeting", headers=self.browser)
            second = self.client.post("/boot-shell/greeting", headers=self.browser)
            generate.assert_called_once()
            request = generate.call_args.kwargs
            self.assertEqual(request["model"], DEFAULT_GEMINI_TTS_MODEL)
            self.assertIn(text, request["contents"])
            self.assertEqual(request["config"].speech_config.voice_config.prebuilt_voice_config.voice_name, "Kore")
            edge.assert_not_awaited()
            self.assertTrue(self.greeting_cache.with_suffix(".wav.cache").is_file())
            with patch("voice.tts.DEFAULT_GEMINI_TTS_STYLE", "다른 스타일"):
                regenerated = self.client.post("/boot-shell/greeting", headers=self.browser)
            self.assertEqual(generate.call_count, 2)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["content-type"], "audio/wav")
        self.assertEqual(first.headers["x-piru-greeting-voice"], "Kore")
        self.assertEqual(second.headers["x-piru-greeting-voice"], "Kore")
        self.assertNotEqual(first.content, previous_audio)
        self.assertEqual(first.content[:4], b"RIFF")
        self.assertEqual(first.content[8:12], b"WAVE")
        self.assertNotIn("x-piru-speech-marks", first.headers)
        self.assertEqual(first.content, second.content)
        self.assertEqual(regenerated.headers["content-type"], "audio/wav")

    def test_greeting_reuses_legacy_kore_wav_without_network(self):
        from core.boot_shell_ui import _greeting_key, _write_greeting
        from voice.tts import DEFAULT_GEMINI_TTS_MODEL, DEFAULT_GEMINI_TTS_STYLE, PiruTTS

        text = "테스트 호칭, 환영합니다. 어떤 모드로 시작할까요?"
        key = _greeting_key("gemini", DEFAULT_GEMINI_TTS_MODEL, "Kore", DEFAULT_GEMINI_TTS_STYLE, text)
        wav = self.greeting_cache.with_suffix(".wav")
        PiruTTS._write_pcm_wav(b"\0\0" * 240, wav)
        audio = wav.read_bytes()
        _write_greeting(self.greeting_cache.with_suffix(".wav.cache"), key, audio, "[]")

        with patch.object(settings, "USER_CALL_NAME", "테스트 호칭"), patch.object(
            PiruTTS, "synthesize_gemini_wav", new_callable=AsyncMock,
        ) as gemini, patch.object(PiruTTS, "synthesize_to_file", new_callable=AsyncMock) as edge:
            for _ in range(2):
                result = self.client.post("/boot-shell/greeting", headers=self.browser)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.headers["x-piru-greeting-voice"], "Kore")
                self.assertEqual(result.headers["content-type"], "audio/wav")
                self.assertEqual(result.content, audio)
            gemini.assert_not_awaited()
            edge.assert_not_awaited()

    def test_greeting_falls_back_to_edge_with_word_marks(self):
        async def synthesize(text, output, *, metadata_path):
            self.assertEqual(text, "테스트 호칭, 환영합니다. 어떤 모드로 시작할까요?")
            output.write_bytes(b"test-mp3")
            metadata_path.write_text(
                '{"type":"WordBoundary","offset":700000,"duration":2150000,"text":"테스트"}\n',
                encoding="utf-8",
            )
            return True

        from voice.tts import PiruTTS

        with patch.object(settings, "USER_CALL_NAME", "테스트 호칭"), patch(
            "voice.tts.PiruTTS", wraps=PiruTTS
        ) as voice_factory, patch.object(
            PiruTTS, "synthesize_to_file", new=AsyncMock(side_effect=synthesize)
        ) as provider, patch.object(
            PiruTTS, "synthesize_gemini_wav", new=AsyncMock(side_effect=[TimeoutError, False])
        ) as gemini:
            greeting = self.client.post("/boot-shell/greeting", headers=self.browser)
            provider.side_effect = TimeoutError
            replay = self.client.post("/boot-shell/greeting", headers=self.browser)
            provider.assert_awaited_once()
            voice_factory.assert_any_call(
                voice="ko-KR-SunHiNeural", rate="-4%", pitch="+2Hz", follow_mode=False, engine="edge",
            )
            self.assertEqual(gemini.await_count, 2)
            self.assertFalse(self.greeting_cache.with_suffix(".wav.cache").exists())
        self.assertEqual(greeting.content, b"test-mp3")
        self.assertEqual(replay.content, greeting.content)
        self.assertEqual(greeting.headers["content-type"], "audio/mpeg")
        self.assertEqual(greeting.headers["x-piru-greeting-voice"], "ko-KR-SunHiNeural")
        self.assertEqual(replay.headers["x-piru-greeting-voice"], "ko-KR-SunHiNeural")
        self.assertEqual(
            greeting.headers["x-piru-speech-marks"], r'[[70,215,"\ud14c\uc2a4\ud2b8"]]'
        )
        self.assertEqual(replay.headers["x-piru-speech-marks"], greeting.headers["x-piru-speech-marks"])
        with patch.object(settings, "USER_CALL_NAME", "바뀐 호칭"), patch.object(
            PiruTTS, "synthesize_to_file", new=AsyncMock(return_value=False)
        ), patch.object(
            PiruTTS, "synthesize_gemini_wav", new=AsyncMock(return_value=False)
        ):
            unavailable = self.client.post("/boot-shell/greeting", headers=self.browser)
        self.assertEqual(unavailable.status_code, 204)

    def test_actual_hub_router_mount(self):
        server = importlib.import_module("server")
        hub = TestClient(server.app, base_url="http://127.0.0.1:8088", client=("127.0.0.1", 51000))
        self.assertEqual(hub.get("/boot-shell").status_code, 200)

        from core.skill_router import CORE_TOOLS, skill_router
        from tools.registry import registry

        self.assertTrue(set(CORE_TOOLS).issubset(registry.tools))
        self.assertTrue(set(CORE_TOOLS).issubset(skill_router.route("지금 몇 시야?").active_tools))
        self.assertTrue(self.guard.is_high_risk("google_calendar", {"action": "delete"}))


class NativeShellTest(unittest.TestCase):
    def test_conservative_command_parser(self):
        for text, expected in {
            "윈도우 켜줘": "desktop", "피루야, 윈도우 켜 주세요!": "desktop",
            "피루 관리자 모드": "workspace", "관리자 모드 켜줘": "workspace",
            "집중(코딩) 모드": "focus", "시스템 재시작": "restart",
            "윈도우 켜줘라고 말하지 마": None, "윈도우 끄지 마": None,
            "관리자 모드 켜지 마": None, "지금은 시스템 종료하면 안 돼": None,
            "확인": None, "": None,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(parse_voice_command(text), expected)

    def test_emergency_and_start_failure(self):
        browser = Mock()
        stop = Event()
        stop.set()
        with patch.object(boot_shell, "start_explorer") as explorer:
            self.assertEqual(boot_shell.supervise(Mock(), browser, stop, preview=False), 0)
            explorer.assert_called_once()
        recovery = Mock()
        with patch("builtins.print"):
            self.assertEqual(boot_shell.start_with_recovery(Mock(side_effect=TimeoutError), recovery, preview=False), 1)
            self.assertEqual(boot_shell.start_with_recovery(Mock(side_effect=OSError), recovery, preview=True), 1)
        recovery.assert_called_once()

    def test_preview_never_runs_native_commands(self):
        stop = Event()
        commands = iter(("restart", "terminal", "desktop"))
        browser = Mock()
        browser.poll.return_value = None

        def send(operation, **fields):
            if operation == "poll":
                return {"command": next(commands), "browser_seen": time.monotonic(), "mode": "workspace"}
            return {}

        with patch.object(boot_shell, "start_explorer") as explorer, patch.object(
            boot_shell, "request_power"
        ) as power, patch.object(boot_shell, "launch_app") as app:
            self.assertEqual(boot_shell.supervise(send, browser, stop, preview=True), 0)
        explorer.assert_not_called()
        power.assert_not_called()
        app.assert_not_called()

    def test_transient_poll_timeouts_keep_the_shell_open(self):
        stop = Mock()
        stop.is_set.return_value = False
        browser = Mock()
        browser.poll.return_value = None
        poll = iter((
            httpx.ReadTimeout("첫 응답 지연"),
            {"command": "restart", "command_id": "power-1", "browser_seen": time.monotonic(), "mode": ""},
            httpx.ReadTimeout("수신 확인 응답 지연"),
            {"command": "desktop", "command_id": "desktop-1", "browser_seen": time.monotonic(), "mode": ""},
        ))
        acknowledgements = []

        def send(operation, **fields):
            if operation == "voice_state":
                raise httpx.ReadTimeout("상태 안내 응답 지연")
            acknowledgements.append(fields["acknowledged"])
            response = next(poll)
            if isinstance(response, Exception):
                raise response
            return response

        self.assertEqual(boot_shell.supervise(send, browser, stop, preview=True), 0)
        self.assertEqual(acknowledgements, ["", "", "power-1", "power-1"])

    def test_persistent_poll_timeout_ends_supervision(self):
        stop = Mock()
        stop.is_set.return_value = False
        browser = Mock()
        browser.poll.return_value = None
        send = Mock(side_effect=httpx.ReadTimeout("응답 지연"))
        with patch("tools.boot_shell.time.monotonic", side_effect=[1, 2, 27]):
            with self.assertRaisesRegex(TimeoutError, "로컬 셸 서버"):
                boot_shell.supervise(send, browser, stop, preview=False)
        self.assertEqual(send.call_count, 2)

    def test_registry_registration_is_explicit_and_reversible(self):
        class Registry:
            HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = 1, 2
            KEY_READ, KEY_SET_VALUE = 1, 2
            REG_SZ, REG_EXPAND_SZ = 1, 2

            def __init__(self):
                self.values = {}

            def OpenKey(self, hive, path, *_):
                return nullcontext((hive, path))

            def CreateKeyEx(self, hive, path, *_):
                return nullcontext((hive, path))

            def QueryValueEx(self, key, name):
                try:
                    return self.values[key, name]
                except KeyError:
                    raise FileNotFoundError from None

            def SetValueEx(self, key, name, reserved, kind, value):
                self.values[key, name] = (value, kind)

        registry = Registry()
        self.assertIn("기본", configure(registry, "status"))
        self.assertFalse(registry.values)
        configure(registry, "install")
        self.assertIn("등록됨", configure(registry, "status"))
        configure(registry, "uninstall")
        key = (registry.HKEY_CURRENT_USER, WINLOGON), "Shell"
        self.assertEqual(registry.values[key], ("explorer.exe", registry.REG_SZ))
        registry.values[key] = ("other.exe", registry.REG_SZ)
        with self.assertRaises(RuntimeError):
            configure(registry, "install")
        self.assertEqual(registry.values[key][0], "other.exe")
