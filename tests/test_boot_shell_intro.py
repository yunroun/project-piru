"""부팅 셸 인트로(눈 감고 대기 → 눈 뜨며 인사 → 왼쪽 이동·메뉴 등장)와 HUD 자동 숨김 테스트.

모두 tempfile 임시 폴더만 사용하며 실제 data/ 나 Gemini·Edge TTS 를 쓰지 않습니다.
실행: python -m unittest tests.test_boot_shell_intro
"""
import array
import ctypes
import io
import json
import math
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.boot_shell_ui import _greeting_key, _write_greeting, create_boot_shell_router, greeting_split_ms, greeting_text
from core.config import settings

RATE = 24000
TEXT = "테스트 호칭, 환영합니다. 어떤 모드로 시작할까요?"


def make_wav(segments, rate=RATE, channels=1):
    """segments: [(초, 소리 여부)] → 16-bit PCM WAV 바이트"""
    samples = array.array("h")
    for seconds, voiced in segments:
        for n in range(int(seconds * rate)):
            value = int(9000 * math.sin(2 * math.pi * 220 * n / rate)) if voiced else 0
            samples.extend([value] * channels)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return buffer.getvalue()


# 첫 문장(0~0.8초, 안에 60ms 짧은 쉼) → 300ms 쉼 → 둘째 문장(1.1~2.2초, 안에 150ms 쉼)
GREETING_SEGMENTS = [(0.35, True), (0.06, False), (0.39, True), (0.3, False),
                     (0.5, True), (0.15, False), (0.45, True)]


class GreetingSplitTest(unittest.TestCase):
    def test_picks_pause_between_sentences(self):
        split = greeting_split_ms(make_wav(GREETING_SEGMENTS), TEXT)
        self.assertIsNotNone(split)
        self.assertGreaterEqual(split, 800)   # 첫 문장이 끝난 뒤
        self.assertLessEqual(split, 1100)     # 둘째 문장 시작 전

    def test_stereo_wav(self):
        split = greeting_split_ms(make_wav(GREETING_SEGMENTS, channels=2), TEXT)
        self.assertTrue(split and 800 <= split <= 1100)

    def test_returns_none_when_unusable(self):
        self.assertIsNone(greeting_split_ms(b"ID3not-a-wav", TEXT))
        self.assertIsNone(greeting_split_ms(make_wav([(2.0, True)]), TEXT))           # 쉼 없음
        self.assertIsNone(greeting_split_ms(make_wav([(1.0, False)]), TEXT))          # 무음뿐
        self.assertIsNone(greeting_split_ms(make_wav(GREETING_SEGMENTS), "안녕하세요"))  # 경계 문장 없음

    def test_greeting_text_uses_settings_call_name(self):
        with patch.object(settings, "USER_CALL_NAME", "테스트 호칭"):
            self.assertEqual(greeting_text(), TEXT)


class IntroRoutesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="piru-intro-test-")
        self.addCleanup(temporary.cleanup)
        self.cache = Path(temporary.name) / "greeting.cache"
        app = FastAPI()
        app.include_router(create_boot_shell_router(preview_key="intro-test-key", greeting_cache=self.cache,
                                                    avatar_path=Path(temporary.name) / "piru.vrm"))
        self.client = TestClient(app, base_url="http://127.0.0.1:8088", client=("127.0.0.1", 51000))

    def register(self):
        result = self.client.post("/boot-shell/action", json={"operation": "register"},
                                  headers={"X-Piru-Runner": "register", "Authorization": "Bearer intro-test-key"})
        self.assertEqual(result.status_code, 200)
        return result.json()["session"]

    def test_page_loads_intro_and_starts_asleep(self):
        page = self.client.get("/boot-shell")
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-intro="sleep"', page.text)
        self.assertLess(page.text.index("/boot-shell/assets/intro.js"), page.text.index("/boot-shell/assets/shell.js"))
        script = self.client.get("/boot-shell/assets/intro.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("javascript", script.headers["content-type"])
        self.assertIn("PiruIntro", script.text)
        self.assertEqual(self.client.get("/boot-shell/assets/..%2Fboot_shell_ui.py").status_code, 404)
        # 잠금화면과 같은 눈 감은 이미지를 맨 위에 덮고 시작
        self.assertIn('id="intro-sleep"', page.text)
        sleep = self.client.get("/boot-shell/assets/lockscreen-sleep.png")
        self.assertEqual(sleep.status_code, 200)
        self.assertEqual(sleep.headers["content-type"], "image/png")
        self.assertEqual(sleep.content[:8], b"\x89PNG\r\n\x1a\n")

    def test_cached_greeting_carries_split_header_without_network(self):
        from voice.tts import DEFAULT_GEMINI_TTS_MODEL, DEFAULT_GEMINI_TTS_STYLE, PiruTTS

        key = _greeting_key("gemini-boot-v2", DEFAULT_GEMINI_TTS_MODEL, "Kore", DEFAULT_GEMINI_TTS_STYLE, TEXT)
        _write_greeting(self.cache.with_suffix(".wav.cache"), key, make_wav(GREETING_SEGMENTS), "[]")
        session = self.register()
        with patch.object(settings, "USER_CALL_NAME", "테스트 호칭"), patch.object(
            PiruTTS, "synthesize_gemini_wav", new_callable=AsyncMock,
        ) as gemini, patch.object(PiruTTS, "synthesize_to_file", new_callable=AsyncMock) as edge:
            result = self.client.post("/boot-shell/greeting", headers={"X-Piru-Session": session})
        gemini.assert_not_awaited()
        edge.assert_not_awaited()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["x-piru-greeting-source"], "gemini-cache")
        self.assertTrue(800 <= int(result.headers["x-piru-greeting-split"]) <= 1100)


@unittest.skipUnless(os.name == "nt", "Windows 이름 있는 뮤텍스")
class HudHidesForShellTest(unittest.TestCase):
    def test_mutex_tracks_fullscreen_shell_only(self):
        from tools import boot_shell, desktop_hud

        self.assertEqual(boot_shell.SHELL_PRESENCE_MUTEX, desktop_hud.BOOT_SHELL_MUTEX)
        mutex = f"Local\\PiruBootShellIntroTest-{uuid4()}"
        with (
            patch.object(boot_shell, "SHELL_PRESENCE_MUTEX", mutex),
            patch.object(desktop_hud, "BOOT_SHELL_MUTEX", mutex),
        ):
            self.assertFalse(desktop_hud.boot_shell_fullscreen_active())
            with boot_shell.ShellPresence(enabled=False):  # 창 모드 미리보기
                self.assertFalse(desktop_hud.boot_shell_fullscreen_active())
            with boot_shell.ShellPresence():
                self.assertTrue(desktop_hud.boot_shell_fullscreen_active())
            self.assertFalse(desktop_hud.boot_shell_fullscreen_active())

    def test_hud_withdraws_and_restores(self):
        from tools import desktop_hud

        hud = SimpleNamespace(hidden_for_shell=False, root=Mock())
        sync = desktop_hud.PiruDesktopHUD._sync_boot_shell_visibility
        with patch.object(desktop_hud, "boot_shell_fullscreen_active", return_value=True):
            sync(hud)
            sync(hud)
        hud.root.withdraw.assert_called_once()
        self.assertTrue(hud.hidden_for_shell)
        with patch.object(desktop_hud, "boot_shell_fullscreen_active", return_value=False):
            sync(hud)
            sync(hud)
        hud.root.deiconify.assert_called_once()
        self.assertFalse(hud.hidden_for_shell)

    def test_hud_waits_for_desktop_after_boot_shell_login(self):
        from tools import desktop_hud

        cases = [  # (셸 뮤텍스, 부팅 셸 등록, 바탕화면 준비) → 숨김
            ((False, True, False), True),    # 로그인 직후, 셸 런처가 뜨기 전
            ((True, True, False), True),     # 전체 화면 셸 표시 중
            ((True, True, True), True),
            ((False, True, True), False),    # 셸에서 바탕화면으로 넘어감
            ((False, False, False), False),  # 부팅 셸 미사용 계정은 그대로 표시
        ]
        for (mutex, registered, desktop), hidden in cases:
            with self.subTest(mutex=mutex, registered=registered, desktop=desktop), \
                    patch.object(desktop_hud, "boot_shell_fullscreen_active", return_value=mutex), \
                    patch.object(desktop_hud, "desktop_shell_ready", return_value=desktop):
                self.assertEqual(desktop_hud.should_hide_for_boot_shell(registered), hidden)


class VoiceServerWindowTest(unittest.TestCase):
    """로컬 보이스 서버가 셸 위에 cmd 창을 띄우지 않도록 숨은 콘솔로 실행되는지 (임시 경로만 사용)"""

    def setUp(self):
        from tools import voice_clone_manager as manager

        self.manager = manager
        temporary = tempfile.TemporaryDirectory(prefix="piru-voice-flags-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "ref.wav").write_bytes(b"RIFF")
        (self.root / "ref.txt").write_text("테스트", encoding="utf-8")
        for name, value in {"REF_DIR": self.root, "REF_WAV": self.root / "ref.wav", "REF_TXT": self.root / "ref.txt",
                            "PID_FILE": self.root / "gptsovits.pid", "QWEN3_PID_FILE": self.root / "qwen3.pid"}.items():
            patcher = patch.object(manager, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_hidden_console(self, popen):
        flags = popen.call_args.kwargs["creationflags"]
        self.assertTrue(flags & 0x08000000)       # CREATE_NO_WINDOW
        self.assertFalse(flags & 0x00000008)      # DETACHED_PROCESS 면 CREATE_NO_WINDOW 가 무시되어 창이 뜸

    def test_qwen3_server_starts_without_window(self):
        manager = self.manager
        with patch.object(manager, "_is_port_open", return_value=False), \
                patch.object(manager, "_qwen3_python", return_value=self.root / "python.exe"), \
                patch.object(manager.subprocess, "Popen", return_value=SimpleNamespace(pid=4321)) as popen:
            self.assertEqual(manager.cmd_qwen3_start(self.root, "http://127.0.0.1:9881", "model", "4"), 0)
        self.assert_hidden_console(popen)

    def test_gptsovits_server_starts_without_window(self):
        manager = self.manager
        (self.root / "api_v2.py").write_text("", encoding="utf-8")
        with patch.object(manager, "_is_port_open", return_value=False), \
                patch.object(manager.subprocess, "Popen", return_value=SimpleNamespace(pid=4321)) as popen:
            self.assertEqual(manager.cmd_start(self.root, "http://127.0.0.1:9880"), 0)
        self.assert_hidden_console(popen)

    def test_stop_runs_taskkill_without_window(self):
        manager = self.manager
        manager.QWEN3_PID_FILE.write_text('{"pid": 4321}', encoding="utf-8")
        command = ["taskkill", "/F", "/T", "/PID", "4321"]
        stopped = manager.subprocess.CompletedProcess(command, returncode=0)
        with (
            patch.object(manager.os, "name", "nt"),
            patch.object(manager.subprocess, "run", return_value=stopped) as run,
            patch.object(manager, "_pid_alive") as pid_alive,
        ):
            self.assertEqual(manager.cmd_stop(manager.QWEN3_PID_FILE, "Qwen3-TTS"), 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], command)
        pid_alive.assert_not_called()
        self.assertTrue(run.call_args.kwargs["creationflags"] & 0x08000000)
        self.assertFalse(manager.QWEN3_PID_FILE.exists())


class VoiceDuplicateGuardTest(unittest.TestCase):
    """켜지는 중인 Qwen3 서버를 다시 띄우지 않아 RAM·VRAM이 두 배로 차지 않는지"""

    def setUp(self):
        from tools import voice_clone_manager as manager

        self.manager = manager
        temporary = tempfile.TemporaryDirectory(prefix="piru-voice-dup-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pid_file = self.root / "qwen3tts.pid"
        for name, value in {"REF_DIR": self.root, "QWEN3_PID_FILE": self.pid_file,
                            "REF_WAV": self.root / "ref.wav", "REF_TXT": self.root / "ref.txt"}.items():
            patcher = patch.object(manager, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.root / "ref.wav").write_bytes(b"RIFF")
        (self.root / "ref.txt").write_text("테스트", encoding="utf-8")

    def test_state_on_starting_off(self):
        m = self.manager
        with patch.object(m, "_is_port_open", return_value=True):
            self.assertEqual(m.qwen3_state(), "on")
        with patch.object(m, "_is_port_open", return_value=False):
            self.assertEqual(m.qwen3_state(), "off")                       # PID 기록 없음
            self.pid_file.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
            self.assertEqual(m.qwen3_state(), "starting")                  # 살아 있는 프로세스, 포트 아직 닫힘
            with patch.object(m, "_pid_alive", return_value=False):
                self.assertEqual(m.qwen3_state(), "off")                   # 죽은 프로세스
            old = time.time() - m.QWEN3_START_GRACE_SEC - 5
            os.utime(self.pid_file, (old, old))
            self.assertEqual(m.qwen3_state(), "off")                       # 오래된 기록 (PID 재사용 대비)

    def test_start_is_skipped_while_starting(self):
        m = self.manager
        self.pid_file.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        with patch.object(m, "_is_port_open", return_value=False), \
                patch.object(m, "_qwen3_python", return_value=self.root / "python.exe"), \
                patch.object(m.subprocess, "Popen") as popen:
            self.assertEqual(m.cmd_qwen3_start(self.root, "http://127.0.0.1:9881", "model", "4"), 0)
        popen.assert_not_called()

    def test_second_server_cannot_take_the_port(self):
        from voice.qwen_tts_server import reserve_server

        first = reserve_server(0)
        self.addCleanup(first.server_close)
        port = first.server_address[1]
        with self.assertRaises(OSError):
            reserve_server(port).server_close()
        # bind 만 하고 listen 전에는 연결을 받지 않음 → '켜짐'으로 보이지 않음
        self.assertFalse(self.manager._is_port_open(f"http://127.0.0.1:{port}", timeout=0.3))
        first.server_activate()
        self.assertTrue(self.manager._is_port_open(f"http://127.0.0.1:{port}", timeout=0.3))

    def test_gpu_guard_reads_manager_pid_file_and_child_processes(self):
        from core import tts_gpu_guard

        # GPU 감시자와 관리 도구가 같은 PID 파일을 봐야 Qwen3 자신을 '외부 GPU 앱'으로 오인하지 않음
        self.assertEqual(tts_gpu_guard.QWEN3_PID_FILE.name, "qwen3tts.pid")
        self.assertEqual(self.manager.QWEN3_PID_FILE.name, "qwen3tts.pid")
        tree = tts_gpu_guard._process_tree(os.getppid())
        self.assertIn(os.getpid(), tree)  # 자식(이 테스트 프로세스)까지 Qwen3 쪽으로 묶음
        self.assertEqual(tts_gpu_guard._process_tree(0), set())


class WorkspaceVoiceControlTest(unittest.TestCase):
    """관리자 모드 상태 응답이 로컬 보이스 '준비 중'과 경과 시간을 알려 주는지 (실제 레지스트리·서버 미사용)"""

    def test_status_reports_loading_voice(self):
        from core import boot_shell_ui
        from core.workflows.safe_action_guard import SafeActionGuard
        from tools import voice_clone_manager as manager

        now = 1_800_000_000
        clock = SimpleNamespace(time=lambda: now, monotonic=lambda: 100.0)
        setup = SimpleNamespace(configure=lambda registry, op: "Windows 기본 셸")
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(boot_shell_ui, "time", clock),
            patch.dict("sys.modules", {"setup_boot_shell": setup}),
            patch.object(manager, "qwen3_state", return_value="off") as voice_state,
        ):
            root = Path(directory)
            pid_file = root / "qwen3tts.pid"
            app = FastAPI()
            app.include_router(create_boot_shell_router(guard=SafeActionGuard(), avatar_path=root / "piru.vrm",
                                                        greeting_cache=root / "g.cache"))
            client = TestClient(app, base_url="http://127.0.0.1:8088", client=("127.0.0.1", 51000))
            credentials = {"X-Piru-Runner": "register"}
            if settings.PIRU_ACCESS_TOKEN:
                credentials["Authorization"] = "Bearer " + settings.PIRU_ACCESS_TOKEN
            sid = client.post("/boot-shell/action", headers=credentials, json={"operation": "register"}).json()["session"]
            browser = {"X-Piru-Session": sid}
            with patch.object(manager, "QWEN3_PID_FILE", pid_file):
                client.post("/boot-shell/action", headers=browser, json={"operation": "voice", "text": "피루 관리자 모드 켜줘"})
                off = client.post("/boot-shell/action", headers=browser, json={"operation": "status"}).json()["controls"]
                pid_file.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
                started = now - 42
                os.utime(pid_file, (started, started))
                voice_state.return_value = "starting"
                loading = client.post("/boot-shell/action", headers=browser, json={"operation": "status"}).json()["controls"]
                voice_state.return_value = "on"
                ready = client.post("/boot-shell/action", headers=browser, json={"operation": "status"}).json()["controls"]
        self.assertEqual((off["local_voice"], off["local_voice_state"]), (False, "off"))
        self.assertEqual((loading["local_voice"], loading["local_voice_state"]), (True, "starting"))
        self.assertEqual(loading["local_voice_elapsed"], 42)
        self.assertEqual((ready["local_voice"], ready["local_voice_state"]), (True, "on"))


class LockScreenWaitTest(unittest.TestCase):
    """자동 재시작 로그인 뒤 잠금 화면 상태에서는 셸 화면·인사를 시작하지 않고 잠금이 풀리길 기다림"""

    def test_waits_until_unlocked(self):
        from tools.boot_shell import wait_until_unlocked

        locked = Mock(side_effect=[True, True, True, False])
        stop = Mock(spec=Event)
        stop.wait.side_effect = [False, False, False]
        self.assertTrue(wait_until_unlocked(stop, poll=0.5, locked=locked))
        self.assertEqual(locked.call_count, 4)
        self.assertEqual(stop.wait.call_args_list, [call(0.5)] * 3)

    def test_stop_while_locked(self):
        from tools.boot_shell import wait_until_unlocked

        locked = Mock(return_value=True)
        stop = Mock(spec=Event)
        stop.wait.return_value = True
        self.assertFalse(wait_until_unlocked(stop, poll=0.5, locked=locked))
        locked.assert_called_once_with()
        stop.wait.assert_called_once_with(0.5)

    @unittest.skipUnless(os.name == "nt", "Windows 세션 API")
    def test_windows_session_flags_report_locked_or_unlocked(self):
        from tools import boot_shell

        # WTSINFOEXW Level, 정렬 패딩, SessionId, SessionState, SessionFlags
        info = (ctypes.c_uint32 * 5)(1, 0, 1, 0, 0)

        def query_session(server, session, info_class, buffer, size):
            ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(info)
            return True

        for flags, locked in ((0, True), (1, False)):
            with self.subTest(flags=flags):
                info[4] = flags
                wts = SimpleNamespace(WTSQuerySessionInformationW=query_session, WTSFreeMemory=Mock())
                with patch.object(boot_shell.ctypes, "windll", SimpleNamespace(wtsapi32=wts)):
                    self.assertIs(boot_shell.session_locked(), locked)
                wts.WTSFreeMemory.assert_called_once()

    def test_launcher_reregisters_after_lock_wait(self):
        """잠금 대기 뒤에는 만료됐을 세션 대신 새 세션으로 셸을 엶 (Edge 실행 직전까지만 확인)"""
        from tools import boot_shell

        registrations = []

        class Client:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def post(self, url, json=None, headers=None, timeout=None):
                registrations.append(json["operation"])
                sid = f"s{len(registrations)}"
                return SimpleNamespace(raise_for_status=lambda: None,
                                       json=lambda: {"session": sid, "runner": "r"})

        opened = []

        def fake_popen(command, **kwargs):
            opened.append(next(arg for arg in command if "#session=" in arg))
            raise RuntimeError("stop before supervise")

        # 실제 허브(8088) 실행 여부와 무관하게, 허브가 이미 떠 있는 경로로 고정
        with patch("httpx.Client", Client), patch.object(boot_shell, "GlobalEscape") as escape, \
                patch.object(boot_shell, "_is_hub_port_open", return_value=True), \
                patch.object(boot_shell, "session_locked", return_value=True), \
                patch.object(boot_shell, "wait_until_unlocked", return_value=True), \
                patch.object(boot_shell, "edge_path", return_value=Path("msedge.exe")), \
                patch.object(boot_shell.subprocess, "Popen", side_effect=fake_popen), \
                patch.object(boot_shell, "os", SimpleNamespace(name="nt", environ=os.environ)):
            escape.return_value.__enter__.return_value = None
            with self.assertRaises(RuntimeError):
                boot_shell.run_shell(preview=False, windowed=False)
        self.assertEqual(registrations[:2], ["register", "register"])
        self.assertTrue(opened[0].endswith("#session=s2"))  # 잠금 해제 뒤 새 세션


@unittest.skipUnless(os.name == "nt", "Windows 전용 Edge 플래그")
class EdgeQuietFlagsTest(unittest.TestCase):
    def test_shell_edge_disables_sync_prompt(self):
        from tools import boot_shell

        for flag in ("--disable-sync", "--no-first-run", "--no-default-browser-check"):
            self.assertIn(flag, boot_shell.EDGE_QUIET_FLAGS)
        self.assertTrue(any("msImplicitSignin" in flag for flag in boot_shell.EDGE_QUIET_FLAGS))


class HubConsoleTest(unittest.TestCase):
    def test_hub_uses_console_python_hidden(self):
        from tools import boot_shell

        with tempfile.TemporaryDirectory() as directory:
            pythonw = Path(directory) / "pythonw.exe"
            python = Path(directory) / "python.exe"
            pythonw.touch()
            with patch.object(boot_shell.sys, "executable", str(pythonw)):
                self.assertEqual(boot_shell.console_python(), str(pythonw))  # python.exe 없으면 그대로
                python.touch()
                self.assertEqual(boot_shell.console_python(), str(python))
            with patch.object(boot_shell.subprocess, "Popen") as popen, \
                    patch.object(boot_shell, "console_python", return_value=str(python)):
                boot_shell.start_hub()
        command = popen.call_args.args[0]
        self.assertEqual(command[0], str(python))
        self.assertEqual(popen.call_args.kwargs["creationflags"], boot_shell.BACKGROUND)


if __name__ == "__main__":
    unittest.main()
