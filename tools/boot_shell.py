"""Windows 로그인 셸 및 레지스트리를 사용하지 않는 미리보기 런처."""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

BACKGROUND = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
UI_START_TIMEOUT = 25
UI_DISCONNECT_TIMEOUT = 14


def windows_exe(name: str, *, system32: bool = False) -> str:
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    return str((root / "System32" if system32 else root) / name)


def start_explorer() -> None:
    if not ctypes.windll.user32.GetShellWindow():
        subprocess.Popen([windows_exe("explorer.exe")])


def start_with_recovery(run, recover, *, preview: bool) -> int:
    """허브·브라우저·런처 오류를 같은 비상 복구 경로로 처리합니다."""
    try:
        return run()
    except (Exception, KeyboardInterrupt) as error:
        if not preview:
            recover()
        reason = str(error) if isinstance(error, TimeoutError) and str(error) else "셸을 계속 실행할 수 없습니다."
        print(f"[Piru Boot Shell] {type(error).__name__}: {reason}", file=sys.stderr)
        return 1


def ensure_desktop() -> None:
    for _ in range(12):
        if ctypes.windll.user32.GetShellWindow():
            return
        time.sleep(0.25)
    subprocess.Popen([windows_exe("Taskmgr.exe", system32=True)])


def recover_desktop() -> None:
    try:
        start_explorer()
    except OSError:
        pass
    ensure_desktop()


class GlobalEscape:
    def __init__(self, event: threading.Event):
        self.event = event
        self.ready = threading.Event()
        self.registered = False
        self.thread_id = 0
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self) -> None:
        user32 = ctypes.windll.user32
        self.thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        self.registered = bool(user32.RegisterHotKey(None, 1, 0x4003, 0x57))  # NOREPEAT + Ctrl + Alt + W
        self.ready.set()
        if not self.registered:
            return
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == 0x0312:  # WM_HOTKEY
                    try:
                        start_explorer()
                    except OSError:
                        pass
                    self.event.set()
        finally:
            user32.UnregisterHotKey(None, 1)

    def __enter__(self):
        self.thread.start()
        if not self.ready.wait(2) or not self.registered:
            raise RuntimeError("Ctrl+Alt+W 등록 실패")
        return self

    def __exit__(self, *exc):
        ctypes.windll.user32.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)  # WM_QUIT
        self.thread.join(timeout=0.25)


def session_locked() -> bool:
    """현재 로그인 세션이 잠금 화면 상태인지.
    Windows는 업데이트·재시작 뒤 자동으로 로그인한 다음 잠금 화면을 띄우기도 합니다(자동 재시작 로그인).
    이때 셸이 잠금 화면 뒤에서 먼저 인사해 버리지 않도록, 잠금이 풀릴 때까지 기다리는 데 씁니다."""
    if os.name != "nt":
        return False
    try:
        wtsapi32 = ctypes.windll.wtsapi32
        buffer = ctypes.c_void_p()
        size = wintypes.DWORD()
        # WTS_CURRENT_SERVER_HANDLE(NULL), WTS_CURRENT_SESSION(-1), WTSSessionInfoEx(25)
        if wtsapi32.WTSQuerySessionInformationW(None, wintypes.DWORD(0xFFFFFFFF), 25,
                                                ctypes.byref(buffer), ctypes.byref(size)) and buffer.value:
            try:
                # WTSINFOEXW: Level(DWORD) + 8바이트 정렬된 WTSINFOEX_LEVEL1_W
                #   { SessionId @8, SessionState @12, SessionFlags @16 }  (Windows 10+: 0 = 잠김, 1 = 풀림)
                level = ctypes.c_uint32.from_address(buffer.value).value
                flags = ctypes.c_int32.from_address(buffer.value + 16).value
            finally:
                wtsapi32.WTSFreeMemory(buffer)
            if level == 1 and flags in (0, 1):
                return flags == 0
    except (AttributeError, OSError):
        pass
    # 판단할 수 없으면 입력 데스크톱 접근 가능 여부로 대신 판단 (잠금 중에는 Winlogon 데스크톱이라 열 수 없음)
    try:
        user32 = ctypes.windll.user32
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        desktop = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
        if desktop:
            user32.CloseDesktop(wintypes.HANDLE(desktop))
            return False
        return True
    except (AttributeError, OSError):
        return False


def wait_until_unlocked(stop: threading.Event, *, poll: float = 0.5, locked=session_locked) -> bool:
    """잠금이 풀릴 때까지 대기. 풀리면 True, 그 전에 Ctrl+Alt+W 등으로 멈추면 False."""
    while locked():
        if stop.wait(poll):
            return False
    return True


SHELL_PRESENCE_MUTEX = "Local\\PiruBootShellFullscreen"


class ShellPresence:
    """전체 화면 셸이 떠 있는 동안 이름 있는 뮤텍스를 보유합니다.
    데스크톱 HUD 같은 피루 창은 이 뮤텍스가 있으면 숨어 셸을 가리지 않습니다.
    프로세스가 비정상 종료돼도 OS가 핸들을 회수하므로 숨김 상태가 남지 않습니다."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled and os.name == "nt"
        self.handle = None

    def __enter__(self):
        if self.enabled:
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            self.handle = kernel32.CreateMutexW(None, False, SHELL_PRESENCE_MUTEX) or None
        return self

    def __exit__(self, *exc):
        if self.handle:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(self.handle))
            self.handle = None


# 새 임시 프로필 Edge는 시작 몇 초 뒤 Windows 계정 자동 로그인·동기화 확인 페이지(edge://sync-confirmation-dialog)를
# 스스로 띄워 셸을 가립니다. 동기화·암묵적 로그인을 꺼서 셸 화면만 남깁니다.
EDGE_QUIET_FLAGS = (
    "--no-first-run", "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
    "--disable-sync", "--no-service-autorun", "--disable-features=msImplicitSignin,msEdgeSyncConsent",
)


def edge_path() -> Path:
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        directory = os.environ.get(name)
        if directory:
            candidate = Path(directory) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    raise FileNotFoundError("Microsoft Edge")


def console_python() -> str:
    """허브용 콘솔 python.exe. 셸은 pythonw.exe(콘솔 없음)로 실행되는데, 콘솔 없는 허브가
    powershell·cmd·nvidia-smi 같은 콘솔 프로그램을 부르면 그때마다 새 창이 떠 셸을 가립니다.
    콘솔 python.exe를 CREATE_NO_WINDOW로 띄우면 허브가 '숨은 콘솔'을 갖고 자식들도 그 콘솔을 물려받아 창이 뜨지 않습니다."""
    executable = Path(sys.executable)
    if executable.name.casefold() == "pythonw.exe":
        console = executable.with_name("python.exe")
        if console.is_file():
            return str(console)
    return str(executable)


def start_hub() -> None:
    env = {**os.environ, "PIRU_NO_RELOAD": "1", "PYTHONUTF8": "1"}
    subprocess.Popen(
        [console_python(), str(ROOT / "server.py")], cwd=ROOT, env=env,
        creationflags=BACKGROUND, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


class _ShellPowerGuard:
    """경량 부팅 셸 선기동용 초경량 전원 확인 가드 (tools.registry 무임포트 -> 0.001초 기동)."""

    def __init__(self):
        self._pending: dict = {}

    def is_high_risk(self, tool_name: str, tool_args: dict) -> bool:
        return tool_name == "boot_shell" and str((tool_args or {}).get("action", "")).lower() in {"shutdown", "restart"}

    def stage_action(self, session_id: str, tool_name: str, tool_args: dict) -> str:
        from types import SimpleNamespace
        self._pending[session_id] = SimpleNamespace(tool_name=tool_name, tool_args=dict(tool_args or {}))
        return "전원 확인 보류"

    def take_pending(self, session_id: str):
        return self._pending.pop(session_id, None)


def _is_hub_port_open(port: int, timeout: float = 0.08) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def start_preview(key: str):
    import uvicorn
    from fastapi import FastAPI
    from core.boot_shell_ui import create_boot_shell_router

    app = FastAPI()
    app.include_router(create_boot_shell_router(preview_key=key))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    return listener, server, thread


def start_fast_shell_server():
    """server.py(6.5초) 로딩을 기다리지 않고 0.6초 만에 부팅 셸 UI만 선기동하는 초경량 서버."""
    import uvicorn
    from fastapi import FastAPI
    from core.boot_shell_ui import create_boot_shell_router

    app = FastAPI()
    app.include_router(create_boot_shell_router(preview_key=None, guard=_ShellPowerGuard()))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    return listener, server, thread


def _bring_window_to_front(title_keyword: str, *, timeout: float = 10.0) -> None:
    """새로 실행된 앱(예: Electron 기반 VS Code) 창을 찾아 키오스크 창 위로 강제 배치합니다."""
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    HWND_TOPMOST = wintypes.HWND(-1)
    HWND_NOTOPMOST = wintypes.HWND(-2)
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOACTIVATE = 0x0010
    SWP_SHOWWINDOW = 0x0040
    SW_RESTORE = 9
    SW_SHOW = 5

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _find_windows(keyword: str) -> list[int]:
        matches: list[int] = []
        kw = keyword.casefold()

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if kw in buf.value.casefold():
                matches.append(hwnd)
            return True

        user32.EnumWindows(EnumWindowsProc(_cb), 0)
        return matches

    def _promote(hwnd: int) -> None:
        # 혹시 Edge 키오스크 창이 TOPMOST를 잡고 있으면 해제
        for edge_hwnd in _find_windows("피루"):
            if edge_hwnd != hwnd:
                user32.SetWindowPos(
                    edge_hwnd, HWND_NOTOPMOST, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
        user32.AllowSetForegroundWindow(0xFFFFFFFF)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)
        # TOPMOST -> NOTOPMOST 토글로 Z-order 최상단으로 끌어올린 뒤 일반 창 상태 유지
        user32.SetWindowPos(
            hwnd, HWND_TOPMOST, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
        )
        user32.SetWindowPos(
            hwnd, HWND_NOTOPMOST, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
        )
        user32.BringWindowToTop(hwnd)
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        attached_fg = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
        attached_tg = bool(target_tid and target_tid != cur_tid and user32.AttachThreadInput(cur_tid, target_tid, True))
        try:
            user32.SetForegroundWindow(hwnd)
            user32.SetActiveWindow(hwnd)
        finally:
            if attached_tg:
                user32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        targets = _find_windows(title_keyword)
        if targets:
            try:
                _promote(targets[0])
                # Electron 초기 로드 직후 포커스가 한 번 흔들릴 수 있어 0.6초 뒤 한 번 더 확인
                time.sleep(0.6)
                _promote(targets[0])
            except Exception:
                pass
            return
        time.sleep(0.25)


def launch_app(command: str) -> None:
    if os.name == "nt":
        try:
            # 새로 실행되는 앱이 키오스크 창 위로 포그라운드 포커스를 가져올 수 있도록 허용
            ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass
    if command == "editor":
        local = os.environ.get("LOCALAPPDATA")
        editor = Path(local) / "Programs" / "Microsoft VS Code" / "Code.exe" if local else None
        if editor and editor.is_file():
            subprocess.Popen([str(editor), str(ROOT)], cwd=ROOT)
            threading.Thread(
                target=_bring_window_to_front,
                args=("Visual Studio Code",),
                daemon=True,
            ).start()
            return
        executable = shutil.which("Code.exe")
        if executable:
            subprocess.Popen([executable, str(ROOT)], cwd=ROOT)
            threading.Thread(
                target=_bring_window_to_front,
                args=("Visual Studio Code",),
                daemon=True,
            ).start()
            return
    if command == "notepad":
        subprocess.Popen([windows_exe("notepad.exe", system32=True)], cwd=ROOT)
    else:
        powershell = windows_exe(r"WindowsPowerShell\v1.0\powershell.exe", system32=True)
        subprocess.Popen([powershell, "-NoLogo", "-NoProfile"], cwd=ROOT, creationflags=CONSOLE)


def request_power(command: str) -> None:
    flag = {"shutdown": "/s", "restart": "/r"}[command]
    # /t 0은 /f를 암시하지 않습니다. 열려 있는 앱의 저장 기회를 보존합니다.
    subprocess.run([windows_exe("shutdown.exe", system32=True), flag, "/t", "0"],
                   check=True, timeout=4, creationflags=BACKGROUND)


def listen_once(send, stop: threading.Event) -> None:
    try:
        from queue import Empty
        from voice.voice_client import MicStream, record_utterance_from
        from voice.stt import stt_engine

        class BootMic(MicStream):
            def read(self):
                if stop.is_set():
                    raise InterruptedError
                try:
                    return self.q.get(timeout=1.5)
                except Empty as error:
                    raise TimeoutError from error

        send("voice_state", action="listening")
        with BootMic() as mic:
            audio = record_utterance_from(mic, start_timeout_sec=8)
        if audio is not None and not stop.is_set():
            send("voice_state", action="thinking")
            result = stt_engine.transcribe(audio)
            if not stop.is_set():
                send("voice_state", action="heard", text=result[:120] if len(result) <= 120 else "")
        elif not stop.is_set():
            send("voice_state", action="idle")
    except InterruptedError:
        pass
    except Exception:
        try:
            if not stop.is_set():
                send("voice_state", action="unavailable")
        except Exception:
            pass


def supervise(send, browser, stop: threading.Event, *, preview: bool) -> int:
    import httpx

    first_deadline = connection_deadline = time.monotonic() + UI_START_TIMEOUT
    acknowledged = ""
    voice = None
    voice_stop = threading.Event()

    def report_feedback(text: str) -> None:
        try:
            send("voice_state", action="feedback", text=text)
        except httpx.TransportError:
            pass

    try:
        while not stop.is_set():
            if browser.poll() is not None:
                raise RuntimeError("Edge 종료")
            try:
                result = send("poll", acknowledged=acknowledged)
            except httpx.TransportError as error:
                if stop.is_set():
                    break
                if time.monotonic() >= connection_deadline:
                    raise TimeoutError("로컬 셸 서버의 응답을 계속 받지 못했습니다.") from error
                stop.wait(0.25)
                continue
            if stop.is_set():
                break
            seen = result["browser_seen"]
            now = time.monotonic()
            if (seen and now - seen > UI_DISCONNECT_TIMEOUT) or (not seen and now > first_deadline):
                raise TimeoutError("셸 UI 연결 시간 초과")
            if seen:
                connection_deadline = now + UI_DISCONNECT_TIMEOUT
            command = result["command"]
            if result["mode"] == "workspace":
                voice_stop.set()
            if command in {"desktop", "focus"}:
                if not preview:
                    start_explorer()
                    if command == "focus":
                        try:
                            send("focus", timeout=2.5)
                        finally:
                            launch_app("editor")
                return 0
            if command in {"shutdown", "restart"}:
                try:
                    if not preview:
                        request_power(command)
                except (OSError, subprocess.SubprocessError):
                    report_feedback("전원 요청에 실패했습니다.")
                else:
                    label = "미리보기에서 전원 확인을 마쳤습니다." if preview else "Windows에 전원 요청을 전달했습니다."
                    report_feedback(label)
            if command in {"terminal", "editor", "notepad"}:
                if preview:
                    report_feedback("미리보기에서 앱 실행을 확인했습니다.")
                else:
                    try:
                        launch_app(command)
                    except OSError:
                        report_feedback("앱을 열 수 없습니다.")
            if command == "listen" and (voice is None or not voice.is_alive()):
                voice = threading.Thread(target=listen_once, args=(send, voice_stop), daemon=True)
                voice.start()
            acknowledged = result.get("command_id", "")
            stop.wait(0.15)
        if not preview:
            start_explorer()
        return 0
    finally:
        voice_stop.set()


def run_shell(*, preview: bool, windowed: bool) -> int:
    import secrets
    from contextlib import nullcontext

    import httpx
    from core.config import settings

    if os.name != "nt":
        raise OSError("Windows 전용입니다.")
    escape = threading.Event()
    key = secrets.token_urlsafe(24) if preview else settings.PIRU_ACCESS_TOKEN
    listener = server = thread = None
    if preview:
        listener, server, thread = start_preview(key)
    elif not _is_hub_port_open(settings.SERVER_PORT):
        # 중앙 허브(server.py)는 백그라운드에서 병렬 워밍업하고, 초경량 셸 서버로 1초 내 즉시 화면 표시
        start_hub()
        listener, server, thread = start_fast_shell_server()
    base = f"http://127.0.0.1:{listener.getsockname()[1] if listener else settings.SERVER_PORT}"
    try:
        with (nullcontext() if preview else GlobalEscape(escape)), httpx.Client(timeout=0.7, trust_env=False) as client:
            def register():
                return client.post(
                    base + "/boot-shell/action", json={"operation": "register"},
                    headers={"X-Piru-Runner": "register", **({"Authorization": f"Bearer {key}"} if key else {})},
                )

            try:
                response = register()
            except httpx.TransportError:
                response = None
                if not preview:
                    start_hub()
            deadline = time.monotonic() + 22
            while response is None and not escape.is_set() and time.monotonic() < deadline:
                escape.wait(0.2)
                try:
                    response = register()
                except httpx.TransportError:
                    continue
            if escape.is_set():
                start_explorer()
                return 0
            if response is None:
                raise TimeoutError("허브 시작 시간 초과")
            # 자동 로그인 뒤 잠금 화면이 떠 있으면 허브만 미리 준비해 두고, 셸 화면(Edge)과 인사는 잠금을 푼 뒤에 시작.
            # 기다리는 동안(60초 이상) 처음 세션은 만료되므로 잠금이 풀리면 새로 등록합니다.
            if not preview and session_locked():
                if not wait_until_unlocked(escape):
                    start_explorer()
                    return 0
                response = register()
            response.raise_for_status()
            session = response.json()
            url = base + "/boot-shell#session=" + session["session"]
            headers = {"X-Piru-Session": session["session"], "X-Piru-Runner": session["runner"]}

            def send(operation, *, timeout=1.5, **payload):
                result = client.post(base + "/boot-shell/action", headers=headers,
                                     timeout=timeout, json={"operation": operation, **payload})
                result.raise_for_status()
                return result.json()

            persistent_profile = ROOT / "data" / "boot_shell_profile"
            if not preview:
                persistent_profile.mkdir(parents=True, exist_ok=True)
            profile_ctx = (
                tempfile.TemporaryDirectory(prefix="piru-edge-", ignore_cleanup_errors=True)
                if preview
                else nullcontext(str(persistent_profile))
            )
            with ShellPresence(enabled=not windowed), profile_ctx as profile:
                flags = [f"--app={url}"] if windowed else ["--kiosk", url, "--edge-kiosk-type=fullscreen"]
                browser = None
                try:
                    browser = subprocess.Popen(
                        [str(edge_path()), *flags, f"--user-data-dir={profile}", *EDGE_QUIET_FLAGS],
                        creationflags=BACKGROUND,
                    )
                    return supervise(send, browser, escape, preview=preview)
                finally:
                    if browser and browser.poll() is None:
                        try:
                            browser.terminate()
                        except ProcessLookupError:
                            pass
                    try:
                        send("finish")
                    except httpx.HTTPError:
                        pass
                    if browser:
                        try:
                            browser.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            browser.kill()
    finally:
        if server:
            server.should_exit = True
            thread.join(timeout=2)
            listener.close()


def _is_master_power_disabled() -> bool:
    """Piru Manager에서 마스터 전원 OFF로 저장해 둔 상태인지 확인합니다."""
    state_file = ROOT / "data" / "piru_power_state.json"
    if not state_file.is_file():
        return False
    try:
        import json
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return isinstance(data, dict) and data.get("enabled") is False
    except Exception:
        return False


def main() -> int:
    # pythonw.exe(콘솔 없음)에서 sys.stdout/stderr가 None이어서 라이브러리 isatty()/write()가 크래시하는 현상 방지
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", action="store_true", help="레지스트리와 Windows 동작을 사용하지 않습니다.")
    modes.add_argument("--shell", action="store_true", help="로그인 셸로 실행합니다.")
    parser.add_argument("--windowed", action="store_true", help="창 모드로 미리 봅니다.")
    args = parser.parse_args()
    if args.shell and args.windowed:
        parser.error("--windowed는 미리보기 전용입니다.")

    def run():
        if args.shell and _is_master_power_disabled():
            start_explorer()
            return 0
        result = run_shell(preview=not args.shell, windowed=args.windowed)
        if args.shell:
            ensure_desktop()
        return result

    return start_with_recovery(run,
                               recover_desktop, preview=not args.shell or os.name != "nt")


if __name__ == "__main__":
    raise SystemExit(main())
