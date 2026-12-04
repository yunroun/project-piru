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


def edge_path() -> Path:
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        directory = os.environ.get(name)
        if directory:
            candidate = Path(directory) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    raise FileNotFoundError("Microsoft Edge")


def start_hub() -> None:
    env = {**os.environ, "PIRU_NO_RELOAD": "1", "PYTHONUTF8": "1"}
    subprocess.Popen(
        [sys.executable, str(ROOT / "server.py")], cwd=ROOT, env=env,
        creationflags=BACKGROUND, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def start_preview(key: str):
    import uvicorn
    from fastapi import FastAPI
    from core.boot_shell_ui import create_boot_shell_router

    app = FastAPI()
    app.include_router(create_boot_shell_router(preview_key=key))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    return listener, server, thread


def launch_app(command: str) -> None:
    if command == "editor":
        local = os.environ.get("LOCALAPPDATA")
        editor = Path(local) / "Programs" / "Microsoft VS Code" / "Code.exe" if local else None
        if editor and editor.is_file():
            subprocess.Popen([str(editor), str(ROOT)], cwd=ROOT)
            return
        executable = shutil.which("Code.exe")
        if executable:
            subprocess.Popen([executable, str(ROOT)], cwd=ROOT)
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
            response.raise_for_status()
            session = response.json()
            url = base + "/boot-shell#session=" + session["session"]
            headers = {"X-Piru-Session": session["session"], "X-Piru-Runner": session["runner"]}

            def send(operation, *, timeout=1.5, **payload):
                result = client.post(base + "/boot-shell/action", headers=headers,
                                     timeout=timeout, json={"operation": operation, **payload})
                result.raise_for_status()
                return result.json()

            with tempfile.TemporaryDirectory(prefix="piru-edge-", ignore_cleanup_errors=True) as profile:
                flags = [f"--app={url}"] if windowed else ["--kiosk", url, "--edge-kiosk-type=fullscreen"]
                browser = None
                try:
                    browser = subprocess.Popen(
                        [str(edge_path()), *flags, f"--user-data-dir={profile}", "--no-first-run",
                         "--autoplay-policy=no-user-gesture-required", "--no-default-browser-check"],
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", action="store_true", help="레지스트리와 Windows 동작을 사용하지 않습니다.")
    modes.add_argument("--shell", action="store_true", help="로그인 셸로 실행합니다.")
    parser.add_argument("--windowed", action="store_true", help="창 모드로 미리 봅니다.")
    args = parser.parse_args()
    if args.shell and args.windowed:
        parser.error("--windowed는 미리보기 전용입니다.")

    def run():
        result = run_shell(preview=not args.shell, windowed=args.windowed)
        if args.shell:
            ensure_desktop()
        return result

    return start_with_recovery(run,
                               recover_desktop, preview=not args.shell or os.name != "nt")


if __name__ == "__main__":
    raise SystemExit(main())
