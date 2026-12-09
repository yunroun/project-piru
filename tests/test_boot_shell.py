import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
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
        boot = hub.get("/boot-shell")
        self.assertEqual(boot.status_code, 200)
        self.assertIn('id="intro-sleep"', boot.text)
        for mode, phase in [("resume", "sleep"), ("sleep", "awake")]:
            with self.subTest(mode=mode):
                response = hub.get(f"/sleep-overlay?mode={mode}&away=300&preview=1")
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'data-overlay="{mode}"', response.text)
                self.assertIn(f'data-intro="{phase}"', response.text)
                self.assertIn('data-away="300" data-preview="1"', response.text)
                self.assertNotIn('data-action="focus"', response.text)
                self.assertNotIn('id="intro-sleep"', response.text)
                self.assertIn('id="overlay-listen"', response.text)
                for asset in ("style.css", "intro.js", "mouth.js", "speech.js", "shell.js", "sleep-overlay.js"):
                    url = f"/boot-shell/assets/{asset}"
                    self.assertIn(url, response.text)
                    self.assertEqual(hub.get(url).status_code, 200)
        for recording in ("sleep-welcome.mp3", "sleep-clear.mp3", "sleep-return.mp3"):
            response = hub.get(f"/boot-shell/assets/{recording}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "audio/mpeg")
            self.assertGreater(len(response.content), 1000)

        from core.skill_router import CORE_TOOLS, skill_router
        from tools.registry import registry

        self.assertTrue(set(CORE_TOOLS).issubset(registry.tools))
        self.assertTrue(set(CORE_TOOLS).issubset(skill_router.route("지금 몇 시야?").active_tools))
        self.assertTrue(self.guard.is_high_risk("google_calendar", {"action": "delete"}))


class SleepOverlayTest(unittest.TestCase):
    def test_idle_sleep_waits_after_resume_even_if_the_briefing_stays_open(self):
        from core.sleep_watcher import PiruSleepWatcher

        watcher = PiruSleepWatcher()
        watcher._overlay_mode = "resume"
        watcher._overlay_proc = Mock(**{"poll.return_value": None})
        watcher._last_resume_at = 1000.0
        with patch("core.sleep_watcher.get_idle_seconds", return_value=700.0), patch(
            "core.sleep_watcher.time.monotonic", return_value=1005.0,
        ) as clock, patch.object(watcher, "is_enabled", return_value=True), patch.object(
            watcher, "_refresh_timeouts_if_needed", return_value={"standby_idle_sec": 180},
        ), patch("core.sleep_watcher._has_active_media_request", return_value=False), patch.object(
            watcher, "trigger_sleep_sequence", return_value=True,
        ) as launch:
            watcher._check_idle_sleep()
            launch.assert_not_called()
            clock.return_value = 1170.0
            watcher._check_idle_sleep()
            watcher._check_idle_sleep()
            launch.assert_called_once_with(reason="idle_170s")

    def test_briefing_uses_local_wav_when_cloud_synthesis_fails(self):
        import asyncio

        from core.sleep_overlay_ui import _synthesize_or_load_voice
        from voice.tts import PiruTTS

        text = "모델 오류가 한 건 있었습니다."
        raw = b"RIFF0000WAVE"
        with patch.object(PiruTTS, "_should_use_qwen3", return_value=True), patch.object(
            PiruTTS, "synthesize_qwen3_wav", new=AsyncMock(return_value=False),
        ), patch.object(PiruTTS, "synthesize_gemini_wav", new=AsyncMock(return_value=False)), patch(
            "edge_tts.Communicate", side_effect=OSError("offline"),
        ), patch("core.sleep_overlay_ui._windows_voice", return_value=raw) as local:
            self.assertEqual(
                asyncio.run(_synthesize_or_load_voice("briefing", narration=text)),
                (raw, "audio/wav", "windows-local"),
            )
        local.assert_called_once_with(text)

    def test_overlay_voice_prefers_configured_qwen3_over_stale_fallback_cache(self):
        import asyncio
        import tempfile

        import core.sleep_overlay_ui as overlay
        from voice.tts import PiruTTS

        wav = b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 64

        async def write_wav(text, output_path, *, timeout):
            self.assertLessEqual(timeout, overlay.VOICE_BUDGET_SEC)
            Path(output_path).write_bytes(wav)
            return True

        with tempfile.TemporaryDirectory() as directory, patch.object(overlay, "VOICE_CACHE_DIR", Path(directory)):
            # 예전에 Gemini 실패로 만들어진 Edge SunHi 캐시가 남아 있어도
            overlay._voice_cache_path("welcome", "mp3", "edge-sunhi").write_bytes(b"\xff" * 200)
            qwen3 = AsyncMock(side_effect=write_wav)
            gemini = AsyncMock(return_value=False)
            with patch.object(PiruTTS, "_should_use_qwen3", return_value=True), patch.object(
                PiruTTS, "synthesize_qwen3_wav", new=qwen3,
            ), patch.object(PiruTTS, "synthesize_gemini_wav", new=gemini):
                self.assertEqual(asyncio.run(overlay._synthesize_or_load_voice("welcome")),
                                 (wav, "audio/wav", "qwen3-live"))
                # 두 번째부터는 Qwen3 캐시를 재생하고 다시 합성하지 않습니다.
                self.assertEqual(asyncio.run(overlay._synthesize_or_load_voice("welcome")),
                                 (wav, "audio/wav", "qwen3-cache"))
            qwen3.assert_awaited_once()
            gemini.assert_not_awaited()

    def test_overlay_cached_only_voice_returns_priority_cache_without_synthesis(self):
        import asyncio
        import tempfile

        import core.sleep_overlay_ui as overlay
        from voice.tts import PiruTTS

        wav = b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 64
        with tempfile.TemporaryDirectory() as directory, patch.object(overlay, "VOICE_CACHE_DIR", Path(directory)):
            qwen3 = AsyncMock(return_value=False)
            with patch.object(PiruTTS, "_should_use_qwen3", return_value=True), patch.object(
                PiruTTS, "synthesize_qwen3_wav", new=qwen3,
            ), patch.object(PiruTTS, "synthesize_gemini_wav", new=AsyncMock(return_value=False)):
                # 캐시가 없으면 합성하지 않고 빈 응답 → 브라우저가 내장 파일로 넘어감
                self.assertEqual(asyncio.run(overlay._synthesize_or_load_voice("welcome", cached_only=True)),
                                 (b"", "audio/wav", "none"))
                overlay._voice_cache_path("welcome", "mp3", "edge-sunhi").write_bytes(b"\xff" * 200)
                overlay._voice_cache_path("welcome", "wav", "qwen3").write_bytes(wav)
                self.assertEqual(asyncio.run(overlay._synthesize_or_load_voice("welcome", cached_only=True)),
                                 (wav, "audio/wav", "qwen3-cache"))
            qwen3.assert_not_awaited()

    def test_modern_standby_pc_sleeps_by_lock_and_display_off_not_hibernate(self):
        import core.sleep_watcher as sw

        with patch.object(sw, "os", SimpleNamespace(name="nt", getenv=os.getenv, environ=os.environ)), \
                patch.object(sw, "supports_modern_standby", return_value=True), \
                patch.object(sw, "_enter_modern_standby", return_value=True) as standby, \
                patch.object(sw.ctypes, "WinDLL") as windll:
            self.assertTrue(sw.enter_windows_sleep())
        standby.assert_called_once_with()
        windll.assert_not_called()  # SetSuspendState(→ 최대 절전) 경로를 타지 않음

    def test_enter_modern_standby_locks_then_turns_display_off(self):
        import core.sleep_watcher as sw

        calls = []
        user32 = Mock()
        user32.LockWorkStation.side_effect = lambda: calls.append("lock") or 1
        user32.SendMessageTimeoutW.side_effect = lambda *a: calls.append(("send",) + a[1:4]) or 1
        with patch.object(sw.ctypes, "WinDLL", return_value=user32), patch.object(sw.time, "sleep"):
            self.assertTrue(sw._enter_modern_standby())
        self.assertEqual(calls[0], "lock")
        self.assertEqual(calls[1], ("send", sw.WM_SYSCOMMAND, sw.SC_MONITORPOWER, sw.MONITOR_OFF))

    def test_qwen3_wav_tail_gets_fade_and_silence_only_when_cut_loud(self):
        import io
        import wave
        from array import array

        from voice.tts import finish_wav_tail

        def make(samples):
            out = io.BytesIO()
            with wave.open(out, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(array("h", samples).tobytes())
            return out.getvalue()

        def read(raw):
            with wave.open(io.BytesIO(raw)) as w:
                return array("h", w.readframes(w.getnframes()))

        loud_end = make([8000 if i % 2 else -8000 for i in range(24000)])  # 1초, 끝까지 큰 소리
        finished = finish_wav_tail(loud_end)
        samples = read(finished)
        self.assertEqual(len(samples), 24000 + int(24000 * 0.22))  # 0.22초 꼬리 무음
        self.assertEqual(max(abs(s) for s in samples[-int(24000 * 0.22):]), 0)
        self.assertLess(abs(samples[23999]), 200)  # 페이드아웃으로 마지막 샘플이 0에 가까움
        self.assertEqual(finish_wav_tail(finished), finished)  # 다시 적용해도 그대로
        quiet_end = make([8000] * 12000 + [0] * 12000)
        self.assertEqual(finish_wav_tail(quiet_end), quiet_end)  # 이미 조용히 끝나면 손대지 않음
        self.assertEqual(finish_wav_tail(b"not a wav"), b"not a wav")

    def test_resume_overlay_requests_topmost_and_curtains_until_closed(self):
        import core.sleep_watcher as sw

        watcher = sw.PiruSleepWatcher()
        posted = []
        proc = Mock(**{"poll.return_value": None, "wait.return_value": 0})
        with patch.object(watcher, "_post_guard", side_effect=posted.append), \
                patch.object(sw, "_find_edge_exe", return_value=Path("msedge.exe")), \
                patch.object(sw, "_OVERLAY_PROFILE_DIR", Mock()), \
                patch.object(sw.subprocess, "Popen", return_value=proc), \
                patch.object(sw.ctypes, "windll", Mock(), create=True):
            self.assertTrue(watcher._open_overlay("resume", away_seconds=60, preview=False))
            self.assertEqual(posted[-1], sw.GUARD_TOPMOST_AND_CURTAINS)
            self.assertTrue(watcher._open_overlay("sleep", away_seconds=0, preview=False))
            self.assertEqual(posted[-1], sw.GUARD_TOPMOST)  # 절전 연출은 다른 모니터를 가리지 않음
            posted.clear()
            self.assertTrue(watcher._open_overlay("resume", away_seconds=0, preview=True))
            self.assertEqual(posted, [sw.GUARD_OFF])  # 미리보기는 이전 것을 닫기만 하고 보호를 켜지 않음
            watcher.close_overlay()
            self.assertEqual(posted[-1], sw.GUARD_OFF)

    def test_overlay_voice_skips_qwen3_when_engine_not_selected(self):
        import asyncio
        import tempfile

        import core.sleep_overlay_ui as overlay
        from voice.tts import PiruTTS

        wav = b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 64

        async def write_wav(text, output_path, *, timeout):
            Path(output_path).write_bytes(wav)
            return True

        with tempfile.TemporaryDirectory() as directory, patch.object(overlay, "VOICE_CACHE_DIR", Path(directory)):
            qwen3 = AsyncMock(side_effect=write_wav)
            with patch.object(PiruTTS, "_should_use_qwen3", return_value=False), patch.object(
                PiruTTS, "synthesize_qwen3_wav", new=qwen3,
            ), patch.object(PiruTTS, "synthesize_gemini_wav", new=AsyncMock(side_effect=write_wav)):
                self.assertEqual(asyncio.run(overlay._synthesize_or_load_voice("return")),
                                 (wav, "audio/wav", "gemini-kore-live"))
            qwen3.assert_not_awaited()

    def test_briefing_only_counts_model_incidents_during_the_absence(self):
        from core.llm_telemetry import LLMTelemetryStore
        from core.sleep_overlay_ui import create_sleep_overlay_router

        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as temp:
            telemetry = LLMTelemetryStore(Path(temp) / "telemetry.db")
            for age, status in [(360, "error"), (60, "error"), (30, "ok")]:
                telemetry.record_call(
                    tier="1", provider="fixture", model="fixture", status=status,
                    timestamp=now - timedelta(seconds=age),
                )
            telemetry.record_failover(
                from_tier="1", to_tier="2", from_model="A", to_model="B", reason="fixture",
                timestamp=now - timedelta(seconds=120),
            )
            app = FastAPI()
            app.include_router(create_sleep_overlay_router())
            client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 51000))
            with patch("core.llm_telemetry.llm_telemetry", telemetry), patch(
                "tools.registry.registry.execute_tool",
                new=AsyncMock(return_value={"pending_tasks": [{"task": "화면 전용 제목"}]}),
            ), patch("core.tts_gpu_guard.tts_gpu_guard.get_status", return_value={}):
                briefing = client.get("/sleep-overlay/briefing?away=300").json()
        self.assertIn("모델 전환은 1건, 오류는 1건", briefing["narration"])
        self.assertIn("완료하지 않은 할 일이 1건", briefing["narration"])
        self.assertNotIn("화면 전용 제목", briefing["narration"])
        self.assertEqual(briefing["cards"][1]["body"], "화면 전용 제목")

    def test_briefing_voice_reuses_the_board_and_rejects_unknown_ids(self):
        from core.sleep_overlay_ui import create_sleep_overlay_router

        app = FastAPI()
        app.include_router(create_sleep_overlay_router())
        client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 51000))
        cleared = {"has_changes": False, "cards": []}
        changed = {"has_changes": True, "cards": [{
            "title": "모델 전환 1건", "body": "화면에만 표시할 세부 정보",
            "narration": "모델 전환이 1건 있었습니다.",
        }]}
        with patch("core.sleep_overlay_ui.collect_away_briefing", new=AsyncMock(
            side_effect=[cleared, changed],
        )) as collect, patch("core.sleep_overlay_ui._synthesize_or_load_voice", new=AsyncMock(
            return_value=(b"test wav", "audio/wav", "isolated"),
        )) as synthesize:
            self.assertEqual(client.post("/sleep-overlay/voice?kind=briefing").status_code, 404)
            for expected, kind in [
                ("특이사항 없습니다.", "briefing_clear"), ("모델 전환이 1건 있었습니다.", "briefing"),
            ]:
                briefing = client.get("/sleep-overlay/briefing?away=300").json()
                self.assertEqual(briefing["narration"], expected)
                response = client.post("/sleep-overlay/voice", params={
                    "kind": "briefing", "narration_id": briefing["narration_id"],
                })
                self.assertEqual(response.headers["content-type"], "audio/wav")
                self.assertEqual(response.content, b"test wav")
                kwargs = {"narration": expected} if kind == "briefing" else {}
                synthesize.assert_awaited_with(kind, **kwargs, cached_only=False)
            # 캐시 전용 요청(cached=1)은 합성 없이 캐시만 찾도록 전달됩니다.
            client.post("/sleep-overlay/voice", params={"kind": "welcome", "cached": "1"})
            synthesize.assert_awaited_with("welcome", cached_only=True)
            self.assertEqual(client.post("/sleep-overlay/voice", params={"kind": "unknown"}).status_code, 404)
            self.assertEqual(collect.await_count, 2)

    def test_workspace_requires_a_live_resume_ticket(self):
        from core.sleep_overlay_ui import create_sleep_overlay_router
        from core.sleep_watcher import PiruSleepWatcher

        watcher = PiruSleepWatcher()
        watcher._overlay_ticket = "valid-resume-ticket"
        app = FastAPI()
        app.include_router(create_sleep_overlay_router(workspace_allowed=watcher.can_open_workspace))
        client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 51000))
        route = "/sleep-overlay/workspace"
        headers = {"X-Piru-Overlay": watcher._overlay_ticket}
        watcher._overlay_mode = "sleep"
        self.assertEqual(client.post(route, headers=headers).status_code, 403)
        watcher._overlay_mode = "resume"
        watcher._overlay_preview = True
        self.assertEqual(client.post(route, headers=headers).status_code, 403)
        watcher._overlay_preview = False
        self.assertEqual(client.post(route).status_code, 403)
        self.assertEqual(client.post(route, headers=headers).status_code, 200)
        watcher._overlay_committed = True
        self.assertEqual(client.post(route, headers=headers).status_code, 403)

    def test_only_exact_local_voice_command_starts_sleep(self):
        server = importlib.import_module("server")
        with patch.object(server.sleep_watcher, "trigger_sleep_sequence", return_value=True) as launch, patch.object(
            server.brain, "think_and_reply", new=AsyncMock(return_value="ordinary chat"),
        ):
            headers = {"Authorization": f"Bearer {settings.PIRU_ACCESS_TOKEN}"} if settings.PIRU_ACCESS_TOKEN else {}
            client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 51000))
            remote = TestClient(server.app, base_url="http://127.0.0.1", client=("192.0.2.1", 51000))
            payload = {"session_id": "voice_pc", "message": "잘 자."}
            self.assertEqual(remote.post("/chat", json=payload, headers=headers).status_code, 403)
            self.assertEqual(client.post("/chat", json={**payload, "message": "잘 자고 일어났어"},
                                         headers=headers).json()["reply"], "ordinary chat")
            self.assertEqual(client.post("/chat", json={**payload, "session_id": "web_browser"},
                                         headers=headers).json()["reply"], "ordinary chat")
            launch.assert_not_called()
            self.assertEqual(client.post("/chat", json=payload, headers=headers).status_code, 200)
            launch.assert_called_once_with(reason="voice_command")

    def test_preview_cannot_dispatch_native_events(self):
        from core.sleep_overlay_ui import create_sleep_overlay_router

        callback = Mock(return_value=True)
        app = FastAPI()
        app.include_router(create_sleep_overlay_router(callback))
        client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 51000))
        payload = {"event": "sleep_commit", "mode": "sleep"}
        self.assertEqual(client.post("/sleep-overlay/event", json={**payload, "preview": True}).status_code, 200)
        self.assertEqual(client.post("/sleep-overlay/event", json=payload).status_code, 403)
        callback.assert_not_called()
        headers = {"X-Piru-Overlay": "test-ticket"}
        self.assertEqual(client.post("/sleep-overlay/event", json=payload,
                                     headers={**headers, "Origin": "https://example.com"}).status_code, 403)
        self.assertEqual(client.post("/sleep-overlay/event", json={**payload, "mode": "resume"},
                                     headers=headers).status_code, 400)
        self.assertEqual(client.post("/sleep-overlay/event", json=payload, headers=headers).status_code, 200)
        event, ticket = callback.call_args.args
        self.assertEqual((event.event, ticket), ("sleep_commit", "test-ticket"))

    def test_sleep_commit_consumes_ticket_and_preserves_new_resume_window(self):
        from core.sleep_overlay_ui import OverlayEvent
        from core.sleep_watcher import PiruSleepWatcher

        watcher = PiruSleepWatcher()
        watcher._overlay_mode = "sleep"
        watcher._overlay_ticket = "sleep-ticket"
        event = OverlayEvent(event="sleep_commit", mode="sleep")
        with patch("core.sleep_watcher.threading.Thread") as thread, patch(
            "core.sleep_watcher.enter_windows_sleep"
        ) as suspend, patch("core.sleep_watcher.time.sleep"):
            self.assertFalse(watcher.handle_overlay_event(event, "wrong-ticket"))
            self.assertTrue(watcher.handle_overlay_event(event, "sleep-ticket"))
            self.assertFalse(watcher.handle_overlay_event(event, "sleep-ticket"))
            thread.assert_called_once()
            resume_proc = Mock()
            watcher._overlay_proc = resume_proc
            watcher._overlay_ticket = "resume-ticket"
            watcher._overlay_mode = "resume"
            thread.call_args.kwargs["target"]()
            suspend.assert_called_once()
            resume_proc.terminate.assert_not_called()
            self.assertEqual(watcher._overlay_mode, "resume")

    def test_locked_power_resume_waits_for_unlock(self):
        from core.sleep_watcher import PiruSleepWatcher

        watcher = PiruSleepWatcher()
        watcher._away_started_at = 1.0
        watcher._last_resume_at = -10
        with patch.object(watcher, "is_enabled", return_value=True), patch(
            "core.sleep_watcher.session_locked", return_value=True
        ), patch.object(watcher, "_launch_overlay", return_value=True) as launch:
            self.assertFalse(watcher.trigger_resume_sequence(reason="power_resume", away_seconds=300))
            self.assertEqual(watcher._away_started_at, 1.0)
            launch.assert_not_called()
            self.assertTrue(watcher.trigger_resume_sequence(reason="session_unlock", away_seconds=301))
            launch.assert_called_once_with("resume", away_seconds=301, preview=False)

    def test_idle_power_settings_follow_ac_dc_and_respect_never(self):
        from core.sleep_watcher import PiruSleepWatcher

        watcher = PiruSleepWatcher()
        with patch("core.sleep_watcher.is_on_ac_power", return_value=True) as ac, patch(
            "core.sleep_watcher._query_powercfg_seconds", return_value=(0, 180)
        ), patch("core.sleep_watcher.get_idle_seconds", return_value=170), patch.object(
            watcher, "is_enabled", return_value=True
        ), patch("core.sleep_watcher._has_active_media_request", return_value=False) as media, patch.object(
            watcher, "trigger_sleep_sequence",
        ) as launch:
            watcher._check_idle_sleep()
            launch.assert_not_called()
            media.assert_not_called()
            ac.return_value = False
            watcher._check_idle_sleep()
            launch.assert_called_once_with(reason="idle_170s")

    def test_power_requests_detect_display_and_execution_media_across_languages(self):
        from core.sleep_watcher import _power_requests_show_media

        for output, expected in (
            ("DISPLAY:\r\n[PROCESS] browser.exe\r\nVideo Wake Lock\r\nSYSTEM:\r\n없습니다.\r\n"
             "실행:\r\n[PROCESS] browser.exe\r\nPlaying audio\r\n", True),
            ("DISPLAY:\n없습니다.\nSYSTEM:\n없습니다.\n실행:\n[PROCESS] browser.exe\nWebRTC has active PeerConnections\n", True),
            ("DISPLAY:\nNone.\nEXECUTION:\n[PROCESS] browser.exe\nPlaying audio\n", True),
            ("DISPLAY:\nNone.\nEXECUTION:\nVideo Wake Lock\n", True),
            ("DISPLAY:\n[PROCESS] player.exe\nActive display request\nEXECUTION:\nNone.\n", True),
            ("DISPLAY:\n없습니다.\nSYSTEM:\n없습니다.\nAWAYMODE:\n없습니다.\n실행:\n없습니다.\n", False),
            ("DISPLAY:\nNone.\nSYSTEM:\n[DRIVER] Audio Driver\nPlaying audio\nEXECUTION:\nNone.\n", False),
            ("DISPLAY:\nNone.\n실행:\n[PROCESS] updater.exe\nSoftware update\nPERFBOOST:\nPlaying audio\n", False),
        ):
            for encoding in ("cp949", "utf-8", "utf-8-sig"):
                with self.subTest(output=output, encoding=encoding):
                    self.assertEqual(_power_requests_show_media(output.encode(encoding)), expected)

    def test_media_defers_idle_sleep_until_the_next_inactive_check(self):
        from core import sleep_watcher

        watcher = sleep_watcher.PiruSleepWatcher()
        playing = "DISPLAY:\n없습니다.\n실행:\n[PROCESS] browser.exe\nWebRTC has active PeerConnections\n".encode("cp949")
        idle = "DISPLAY:\n없습니다.\n실행:\n없습니다.\n".encode("cp949")
        with (
            patch.object(sleep_watcher, "os", SimpleNamespace(name="nt")),
            patch.object(sleep_watcher.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, playing), subprocess.CompletedProcess([], 0, idle),
            ]) as query,
            patch.object(sleep_watcher, "get_idle_seconds", return_value=170.0),
            patch.object(watcher, "is_enabled", return_value=True),
            patch.object(watcher, "_refresh_timeouts_if_needed", return_value={"standby_idle_sec": 180}),
            patch.object(watcher, "trigger_sleep_sequence", return_value=True) as launch,
        ):
            watcher._check_idle_sleep()
            self.assertFalse(watcher._idle_triggered_for_cycle)
            launch.assert_not_called()

            watcher._check_idle_sleep()
            launch.assert_called_once_with(reason="idle_170s")
            self.assertTrue(watcher._idle_triggered_for_cycle)
            self.assertEqual(query.call_count, 2)
            self.assertEqual(query.call_args.args[0][1:], ["/requests"])

    def test_power_requests_failure_preserves_existing_idle_sleep_decision(self):
        from core import sleep_watcher

        for failure in (subprocess.TimeoutExpired("powercfg", 1), OSError("mock access denied"),
                        subprocess.CompletedProcess([], 1, b"DISPLAY:\nVideo Wake Lock\n")):
            with self.subTest(failure=failure):
                watcher = sleep_watcher.PiruSleepWatcher()
                query = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
                with (
                    patch.object(sleep_watcher, "os", SimpleNamespace(name="nt")),
                    patch.object(sleep_watcher.subprocess, "run", **query),
                    patch.object(sleep_watcher, "get_idle_seconds", return_value=170.0),
                    patch.object(watcher, "is_enabled", return_value=True),
                    patch.object(watcher, "_refresh_timeouts_if_needed", return_value={"standby_idle_sec": 180}),
                    patch.object(watcher, "trigger_sleep_sequence", return_value=True) as launch,
                ):
                    watcher._check_idle_sleep()
                launch.assert_called_once_with(reason="idle_170s")

    def test_manual_sleep_does_not_consult_media_requests(self):
        from core import sleep_watcher

        watcher = sleep_watcher.PiruSleepWatcher()
        watcher._last_sleep_trigger_at = float("-inf")
        with (
            patch.object(watcher, "is_enabled", return_value=True),
            patch.object(sleep_watcher, "session_locked", return_value=False),
            patch.object(sleep_watcher, "boot_shell_active", return_value=False),
            patch.object(sleep_watcher, "_has_active_media_request", return_value=True) as media,
            patch.object(watcher, "_launch_overlay", return_value=True) as launch,
        ):
            self.assertTrue(watcher.trigger_sleep_sequence(reason="voice_command"))
        media.assert_not_called()
        launch.assert_called_once_with("sleep", preview=False)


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
