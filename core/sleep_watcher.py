"""
core/sleep_watcher.py
피루(Piru) Windows 절전 진입·복귀 상주 감시자
- 글로벌 단축키 Ctrl+Alt+S: 피루 3초 눈 감기 연출 후 Windows 절전 모드 진입
- 자동 유휴 절전 가로채기: 현재 Windows 전원 설정(AC/DC)의 절전 시간 10초 전 유휴 감지 시
  피루 3초 눈 감기 연출 후 절전 진입 (3초 내 마우스/키보드 입력 시 즉시 취소)
- 절전 복귀 감지 (로그인 유무 무관):
  1) 잠금화면 로그인 해제(WTS_SESSION_UNLOCK)
  2) 잠금화면 없는 화면/절전 복귀(GUID_CONSOLE_DISPLAY_STATE 0->1, PBT_APMRESUMEAUTOMATIC)
  감지 시 '오셨군요.' -> 부재중 브리핑 보드 -> 확인 시 '이전 화면으로 돌아갑니다.' 오버레이 표시
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional

from core.config import BASE_DIR, settings
from core.media_activity import MediaKeepAwake
from tools.boot_shell import session_locked, windows_exe

if TYPE_CHECKING:
    from core.sleep_overlay_ui import OverlayEvent

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_OVERLAY_PROFILE_DIR = BASE_DIR / "data" / "sleep_overlay_profile"
_EDGE_QUIET_FLAGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-sync",
    "--no-service-autorun",
    "--disable-features=msImplicitSignin,msEdgeSyncConsent",
)

# Win32 상수
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_POWERBROADCAST = 0x0218
WM_WTSSESSION_CHANGE = 0x02B1
WM_HOTKEY = 0x0312
WM_TIMER = 0x0113
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_OFF = 2
HWND_BROADCAST = 0xFFFF
SMTO_ABORTIFHUNG = 0x0002

PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013

WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
NOTIFY_FOR_THIS_SESSION = 0

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_S = 0x53
HOTKEY_SLEEP_ID = 0x5011
TIMER_IDLE_CHECK_ID = 0x5012
TIMER_OVERLAY_GUARD_ID = 0x5013
# 감시 스레드에 오버레이 보호(항상 위 + 다른 모니터 가림)를 켜고 끄라고 알리는 메시지
MSG_OVERLAY_GUARD = 0x8000 + 0x51  # WM_APP + 0x51
GUARD_OFF, GUARD_TOPMOST, GUARD_TOPMOST_AND_CURTAINS = 0, 1, 2


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [
        ("PowerSetting", _GUID),
        ("DataLength", wintypes.DWORD),
        ("Data", wintypes.DWORD),
    ]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Luid", _LUID), ("Attributes", wintypes.DWORD)]


# GUID_CONSOLE_DISPLAY_STATE = {6FE69556-704A-47A0-8F24-C28D936FDA47}
_GUID_CONSOLE_DISPLAY_STATE = _GUID(
    0x6FE69556, 0x704A, 0x47A0,
    (ctypes.c_ubyte * 8)(0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47),
)

def is_sleep_voice_command(text: str) -> bool:
    return "".join(text.split()).rstrip(".!?。！？~…") in {"잘자", "잘자요"}


def _find_edge_exe() -> Optional[Path]:
    for env_name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if base:
            cand = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if cand.is_file():
                return cand
    return None


_WATCHED_CODE_FILES = (
    BASE_DIR / "server.py",
    BASE_DIR / "core" / "brain.py",
    BASE_DIR / "core" / "sleep_watcher.py",
    BASE_DIR / "core" / "sleep_overlay_ui.py",
    BASE_DIR / "core" / "boot_shell_ui.py",
    BASE_DIR / "voice" / "tts.py",
)


def _latest_code_mtime() -> float:
    latest = 0.0
    for p in _WATCHED_CODE_FILES:
        try:
            if p.is_file():
                latest = max(latest, p.stat().st_mtime)
        except OSError:
            pass
    return latest


def get_current_desktop_name() -> str:
    """현재 스레드가 연결된 Windows 데스크톱 이름(예: 'Default' 또는 숨은 'exebox-...')을 반환합니다."""
    if os.name != "nt":
        return "Default"
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not hdesk:
            return "Unknown"
        buf = ctypes.create_unicode_buffer(128)
        needed = wintypes.DWORD()
        # UOI_NAME = 2
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value or "Unknown"
    except Exception:
        pass
    return "Unknown"


def boot_shell_active() -> bool:
    """부팅 로그인 커스텀 셸(tools/boot_shell.py)이 현재 전체화면으로 실행 중인지 확인합니다."""
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.OpenMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenMutexW(0x00100000, False, "Local\\PiruBootShellFullscreen")
        if handle:
            kernel32.CloseHandle(handle)
            return True
    except Exception:
        pass
    return False


def is_on_ac_power() -> bool:
    if os.name != "nt":
        return True
    try:
        st = _SYSTEM_POWER_STATUS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            return st.ACLineStatus != 0
    except Exception:
        pass
    return True


def _query_powercfg_seconds(subgroup: str, setting_alias: str) -> tuple[int | None, int | None]:
    """0은 '사용 안 함'이고, 조회에 실패하면 None을 반환합니다."""
    if os.name != "nt":
        return None, None
    try:
        res = subprocess.run(
            ["powercfg", "/query", "SCHEME_CURRENT", subgroup, setting_alias],
            capture_output=True, timeout=4, creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return None, None
        out = (res.stdout or b"").decode("ascii", errors="ignore")
        hexes = re.findall(r"0x([0-9a-fA-F]{8})", out)
        # 마지막 두 개의 8자리 16진수가 AC / DC 현재 설정 색인
        if len(hexes) >= 2:
            return int(hexes[-2], 16), int(hexes[-1], 16)
    except Exception:
        pass
    return None, None


def _power_requests_show_media(output: bytes) -> bool:
    """DISPLAY 요청과 미디어 사유가 있는 EXECUTION 요청을 확인합니다."""
    try:
        text = output.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = output.decode("cp949", errors="replace")

    section = ""
    media_reasons = ("video wake lock", "playing audio", "webrtc has active peerconnections")
    for raw_line in text.splitlines():
        line = raw_line.strip().casefold()
        if not line:
            continue
        if re.fullmatch(r"[\w \t]+:", line):
            section = line[:-1].rstrip()
        elif section in ("display", "디스플레이", "화면"):
            if line.rstrip(".") not in ("none", "없습니다", "없음"):
                return True
        elif section in ("execution", "실행") and any(reason in line for reason in media_reasons):
            return True
    return False


def _has_active_media_request() -> bool:
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(
            [windows_exe("powercfg.exe", system32=True), "/requests"],
            capture_output=True, timeout=1.0, creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and _power_requests_show_media(result.stdout or b"")


def get_active_power_timeouts() -> Dict[str, int]:
    """현재 Windows 전원 설정(AC/DC)의 화면 끄기·절전 타임아웃(초)을 반환합니다."""
    ac_mode = is_on_ac_power()
    vid_ac, vid_dc = _query_powercfg_seconds("SUB_VIDEO", "VIDEOIDLE")
    slp_ac, slp_dc = _query_powercfg_seconds("SUB_SLEEP", "STANDBYIDLE")
    video_sec = vid_ac if ac_mode else vid_dc
    sleep_sec = slp_ac if ac_mode else slp_dc
    return {
        "on_ac": 1 if ac_mode else 0,
        "video_idle_sec": video_sec if video_sec is not None else 0,
        "standby_idle_sec": sleep_sec if sleep_sec is not None else 0,
    }


def get_idle_seconds() -> float:
    if os.name != "nt":
        return 0.0
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
            return elapsed_ms / 1000.0
    except Exception:
        pass
    return 0.0


def supports_modern_standby() -> bool:
    """S3가 없고 모던 스탠바이(AoAc, S0 저전력 유휴)만 지원하는 PC인지 확인합니다."""
    if os.name != "nt":
        return False
    try:
        caps = (ctypes.c_ubyte * 128)()  # SYSTEM_POWER_CAPABILITIES
        if not ctypes.WinDLL("powrprof").GetPwrCapabilities(ctypes.byref(caps)):
            return False
        return bool(caps[20]) and not caps[5]  # AoAc=1, SystemS3=0
    except Exception:
        return False


def _enter_modern_standby(target_hwnd: int = 0) -> bool:
    """시작 메뉴의 '절전'처럼 모던 스탠바이로 들어갑니다.
    주의: SC_MONITORPOWER를 HWND_BROADCAST로 보내면 시스템의 모든 창에 MONITOR_OFF가 중복
    큐잉되어 절전 해제·로그인 시 화면이 1초마다 꺼졌다 켜지는(506<->507) 루프가 발생합니다.
    반드시 감시자 자신의 단일 창(target_hwnd) 1곳에만 1회 전송합니다."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t
    user32.GetDesktopWindow.restype = wintypes.HWND
    if not user32.LockWorkStation():
        print(f"[SleepWatcher] 화면 잠금 실패 (Win32 {ctypes.get_last_error()})")
        return False
    time.sleep(0.7)  # 잠금 화면이 뜬 뒤 디스플레이를 끔
    hwnd = wintypes.HWND(target_hwnd) if target_hwnd else user32.GetDesktopWindow()
    result = ctypes.c_size_t()
    sent = user32.SendMessageTimeoutW(
        hwnd, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF,
        SMTO_ABORTIFHUNG, 2000, ctypes.byref(result),
    )
    if not sent and ctypes.get_last_error() not in (0, 1460):
        print(f"[SleepWatcher] 디스플레이 끄기 실패 (Win32 {ctypes.get_last_error()})")
        return False
    return True


def enter_windows_sleep(target_hwnd: int = 0) -> bool:
    """Windows 절전으로 진입합니다. 모던 스탠바이 PC는 화면 잠금 + 디스플레이 끄기, S3 PC는 SetSuspendState."""
    if os.name != "nt":
        return False
    if supports_modern_standby():
        return _enter_modern_standby(target_hwnd=target_hwnd) if target_hwnd else _enter_modern_standby()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    suspend = ctypes.WinDLL("powrprof", use_last_error=True).SetSuspendState
    suspend.argtypes = [wintypes.BOOLEAN] * 3
    suspend.restype = wintypes.BOOLEAN
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_LUID)]
    adjust = advapi32.AdjustTokenPrivileges
    adjust.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_TOKEN_PRIVILEGES), wintypes.DWORD,
        ctypes.POINTER(_TOKEN_PRIVILEGES), ctypes.POINTER(wintypes.DWORD),
    ]
    token = wintypes.HANDLE()
    try:
        # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, then temporarily enable SeShutdownPrivilege.
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x28, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        wanted = _TOKEN_PRIVILEGES(PrivilegeCount=1, Attributes=2)
        if not advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(wanted.Luid)):
            raise ctypes.WinError(ctypes.get_last_error())
        previous = _TOKEN_PRIVILEGES()
        size = wintypes.DWORD()
        ctypes.set_last_error(0)
        enabled = adjust(token, False, ctypes.byref(wanted), ctypes.sizeof(previous), ctypes.byref(previous),
                         ctypes.byref(size))
        error = ctypes.get_last_error()
        if not enabled or error:
            raise ctypes.WinError(error)
        try:
            if not suspend(False, False, False):
                raise ctypes.WinError(ctypes.get_last_error())
            return True
        finally:
            if previous.PrivilegeCount:
                adjust(token, False, ctypes.byref(previous), 0, None, None)
    except OSError as e:
        print(f"[SleepWatcher] Windows 절전 진입 실패: {e}")
        return False
    finally:
        if token:
            kernel32.CloseHandle(token)


class PiruSleepWatcher:
    """Windows 절전 진입(Ctrl+Alt+S / 유휴 자동 절전) 및 복귀(로그인 유무 무관) 감시자."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._launch_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._hwnd: int = 0
        self._overlay_proc: Optional[subprocess.Popen] = None
        self._overlay_mode: str = ""
        self._overlay_ticket = ""
        self._overlay_preview = False
        self._overlay_committed = False
        self._session_is_locked = False
        self._away_started_at: float = 0.0
        self._watcher_started_at: float = 0.0
        self._last_resume_at: float = 0.0
        self._last_sleep_trigger_at: float = 0.0
        self._idle_triggered_for_cycle: bool = False
        self._timeouts_cache: Dict[str, int] = {"on_ac": 1, "video_idle_sec": 0, "standby_idle_sec": 0}
        self._timeouts_refreshed_at = float("-inf")
        self._hotkey_registered: bool = False
        self._hotkey_error: int = 0
        self._idle_timer_active: bool = False
        self._started_at_iso: str = time.strftime("%Y-%m-%d %H:%M:%S")
        self._loaded_code_mtime: float = _latest_code_mtime()
        self._desktop_name: str = get_current_desktop_name()
        # 브라우저 창이 가려지거나 포커스를 잃어도 소리가 나는 영상/라이브는 재생 중으로 보고 화면·절전을 유지
        self._media = MediaKeepAwake()

    def is_enabled(self) -> bool:
        return os.getenv("PIRU_SLEEP_OVERLAY", "true").strip().lower() not in ("0", "false", "no", "off")

    def start(self) -> None:
        if os.name != "nt" or not self.is_enabled():
            return
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_loop, name="piru-sleep-watcher", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if os.name == "nt" and self._hwnd:
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(self._hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self.close_overlay()

    def _post_guard(self, mode: int) -> None:
        """감시 스레드(메시지 루프)에 오버레이 보호 상태를 알립니다. 창은 그 스레드에서만 만들고 지웁니다."""
        if os.name == "nt" and self._hwnd:
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(self._hwnd), MSG_OVERLAY_GUARD, mode, 0)
            except Exception:
                pass

    def close_overlay(self, *, ticket: str | None = None) -> bool:
        with self._lock:
            if ticket is not None and ticket != self._overlay_ticket:
                return False
            proc = self._overlay_proc
            self._overlay_proc = None
            self._overlay_mode = ""
            self._overlay_ticket = ""
        self._post_guard(GUARD_OFF)
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return True

    def _launch_overlay(self, mode: str, *, away_seconds: int = 0, preview: bool = False) -> bool:
        with self._launch_lock:
            return self._open_overlay(mode, away_seconds=away_seconds, preview=preview)

    def _open_overlay(self, mode: str, *, away_seconds: int, preview: bool) -> bool:
        edge = _find_edge_exe()
        if not edge:
            print("[SleepWatcher] Microsoft Edge를 찾을 수 없어 오버레이를 열 수 없습니다.")
            return False
        self.close_overlay()
        _OVERLAY_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        ticket = secrets.token_urlsafe(32)
        url = (
            f"http://127.0.0.1:{settings.SERVER_PORT}/sleep-overlay"
            f"?mode={mode}&away={max(0, int(away_seconds))}"
            + ("&preview=1" if preview else "") + f"#overlay={ticket}"
        )
        flags = [f"--app={url}"] if preview else ["--kiosk", url, "--edge-kiosk-type=fullscreen"]
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass
        try:
            with self._lock:
                self._overlay_proc = subprocess.Popen(
                    [str(edge), *flags, f"--user-data-dir={_OVERLAY_PROFILE_DIR}", *_EDGE_QUIET_FLAGS],
                    creationflags=_CREATE_NO_WINDOW,
                )
                self._overlay_mode = mode
                self._overlay_ticket = ticket
                self._overlay_preview = preview
                self._overlay_committed = False
            if not preview:
                # 복귀 화면은 로그인 뒤 복원되는 창이 덮지 못하게 항상 위로 두고, 나머지 모니터는
                # 부팅 셸처럼 가렸다가 "이전 화면으로 돌아갑니다." 뒤 오버레이를 닫을 때 함께 걷습니다.
                self._post_guard(GUARD_TOPMOST_AND_CURTAINS if mode == "resume" else GUARD_TOPMOST)
            return True
        except Exception as e:
            print(f"[SleepWatcher] 오버레이 실행 실패: {e}")
            return False

    def trigger_sleep_sequence(self, *, reason: str = "hotkey", preview: bool = False) -> bool:
        if not preview and (not self.is_enabled() or self._session_is_locked or session_locked() or boot_shell_active()):
            return False
        now = time.monotonic()
        with self._lock:
            if self._overlay_mode == "sleep" and self._overlay_proc and self._overlay_proc.poll() is None:
                return False
            if not preview and now - self._last_sleep_trigger_at < 5.0:
                return False
            self._last_sleep_trigger_at = now
        print(f"[SleepWatcher] 절전 연출 시작 (reason={reason})")
        return self._launch_overlay("sleep", preview=preview)

    def trigger_resume_sequence(self, *, reason: str = "unlock", away_seconds: int = 0, preview: bool = False) -> bool:
        if not preview and (not self.is_enabled() or boot_shell_active()):
            return False
        if not preview and reason not in {"unlock", "session_unlock"} and (self._session_is_locked or session_locked()):
            return False
        now = time.monotonic()
        with self._lock:
            if not preview and now - self._last_resume_at < 8.0:
                return False
            self._last_resume_at = now
            self._away_started_at = 0.0
            self._idle_triggered_for_cycle = False
        self._media.resume()
        print(f"[SleepWatcher] 절전 복귀 웰컴 시작 (reason={reason}, away={away_seconds}s)")
        return self._launch_overlay("resume", away_seconds=away_seconds, preview=preview)

    def can_open_workspace(self, ticket: str) -> bool:
        with self._lock:
            return (
                self._overlay_mode == "resume" and not self._overlay_preview and not self._overlay_committed
                and bool(self._overlay_ticket)
                and secrets.compare_digest(self._overlay_ticket.encode(), ticket.encode())
            )

    def handle_overlay_event(self, event: OverlayEvent, ticket: str) -> bool:
        with self._lock:
            if (not self._overlay_ticket or not secrets.compare_digest(self._overlay_ticket.encode(), ticket.encode())
                    or event.mode != self._overlay_mode or event.preview != self._overlay_preview
                    or self._overlay_committed):
                return False
            self._overlay_committed = True
            if event.event == "sleep_cancel":
                self._idle_triggered_for_cycle = False
            if event.event == "sleep_commit" and not event.preview:
                self._away_started_at = time.monotonic()

        if event.event != "sleep_commit" or event.preview:
            return self.close_overlay(ticket=ticket)

        def suspend() -> None:
            # 사용자가 절전을 확정했으니 미디어 절전 방지 요청을 먼저 풀어 실제 절전을 막지 않게 한다
            self._media.pause_for_sleep()
            if enter_windows_sleep(target_hwnd=self._hwnd):
                time.sleep(0.8)
            else:
                self._media.resume()
                with self._lock:
                    if self._overlay_ticket == ticket:
                        self._away_started_at = 0.0
            self.close_overlay(ticket=ticket)

        threading.Thread(target=suspend, name="piru-sleep-commit", daemon=True).start()
        return True

    def _refresh_timeouts_if_needed(self) -> Dict[str, int]:
        now = time.monotonic()
        if now - self._timeouts_refreshed_at > 60.0 or self._timeouts_cache["on_ac"] != int(is_on_ac_power()):
            self._timeouts_cache = get_active_power_timeouts()
            self._timeouts_refreshed_at = now
        return self._timeouts_cache

    def _update_media_keep_awake(self) -> bool:
        """감시 타이머마다 호출: 백그라운드 포함 미디어 재생 여부를 갱신하고 Windows 전원 요청을 잡거나 푼다."""
        if not self.is_enabled() or self._session_is_locked or self._away_started_at > 0:
            # 잠금·절전 중에는 화면을 붙잡지 않는다 (사용자가 직접 잠근 경우 포함)
            self._media.release()
            return False
        if self._media.suspended:
            self._media.resume()  # 절전에서 돌아와 잠금·부재 상태가 풀렸으면 다시 감시
        with self._lock:
            if self._overlay_mode == "sleep" and self._overlay_proc and self._overlay_proc.poll() is None:
                return self._media.holding  # 눈 감기 연출 소리를 재생으로 오인하지 않도록 상태 유지
        return self._media.poll()

    def _check_idle_sleep(self) -> None:
        if not self.is_enabled() or self._session_is_locked or self._away_started_at > 0:
            return
        with self._lock:
            if self._overlay_mode == "sleep" and self._overlay_proc and self._overlay_proc.poll() is None:
                return
        if self._media.is_playing():
            # 포커스가 다른 창에 있어도 브라우저·플레이어 소리가 나는 동안은 피루 자동 절전 연출을 하지 않는다
            self._idle_triggered_for_cycle = False
            return
        idle = get_idle_seconds()
        if self._last_resume_at:
            idle = min(idle, max(0.0, time.monotonic() - self._last_resume_at))
        if self._media.last_audible_at:
            # 재생이 끝난 시점부터 Windows 절전 시간을 다시 센다 (영상이 끝나자마자 곧바로 잠들지 않게)
            idle = min(idle, max(0.0, time.monotonic() - self._media.last_audible_at))
        if idle < 2.0:
            self._idle_triggered_for_cycle = False
            return
        if self._idle_triggered_for_cycle:
            return
        cfg = self._refresh_timeouts_if_needed()
        standby_sec = int(cfg.get("standby_idle_sec") or 0)
        # Windows 절전 시간(예: AC 300초 / DC 180초)보다 10초 일찍 3초 눈 감기 연출 시작
        if standby_sec > 0 and idle >= max(2, standby_sec - 10):
            if _has_active_media_request():
                return
            self._idle_triggered_for_cycle = self.trigger_sleep_sequence(reason=f"idle_{int(idle)}s")

    def get_status(self) -> Dict[str, Any]:
        cfg = self._refresh_timeouts_if_needed()
        disk_mtime = _latest_code_mtime()
        code_stale = bool(self._loaded_code_mtime and disk_mtime > self._loaded_code_mtime + 0.5)
        desktop = self._desktop_name or get_current_desktop_name()
        desktop_ok = desktop.lower() == "default"
        return {
            "enabled": self.is_enabled(),
            "running": bool(self._thread and self._thread.is_alive()),
            "hotkey": "Ctrl+Alt+S",
            "hotkey_registered": self._hotkey_registered,
            "hotkey_error": self._hotkey_error,
            "idle_timer_active": self._idle_timer_active,
            # 허브가 최신 코드로 다시 켜졌는지 확인용: 모던 스탠바이 PC면 절전 방식이 'modern_standby'
            "sleep_method": "modern_standby" if supports_modern_standby() else "suspend_state",
            "overlay_guard": True,  # 복귀 화면 항상 위 + 다른 모니터 가림막
            "overlay_mode": self._overlay_mode,
            "power_timeouts": cfg,
            "media_keep_awake": self._media.status(),
            "started_at": self._started_at_iso,
            "code_stale": code_stale,
            "desktop_name": desktop,
            "desktop_ok": desktop_ok,
            "tts_engine": os.getenv("PIRU_TTS_ENGINE", "auto").strip(),
        }

    def _run_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
        wtsapi32.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
        user32.RegisterPowerSettingNotification.argtypes = [wintypes.HWND, ctypes.POINTER(_GUID), wintypes.DWORD]
        user32.RegisterPowerSettingNotification.restype = wintypes.HANDLE
        user32.UnregisterPowerSettingNotification.argtypes = [wintypes.HANDLE]
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, wintypes.LPARAM]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadCursorW.restype = wintypes.HANDLE
        gdi32 = ctypes.WinDLL("gdi32")
        gdi32.GetStockObject.argtypes = [ctypes.c_int]
        gdi32.GetStockObject.restype = wintypes.HGDIOBJ
        try:
            # 모니터마다 배율이 달라도 검은 가림막이 화면 크기에 정확히 맞도록 실제 픽셀 좌표를 씁니다.
            user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        except AttributeError:
            pass

        HWND_TOPMOST = wintypes.HWND(-1)
        SWP_KEEP = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
        guard: Dict[str, Any] = {"mode": GUARD_OFF, "curtains": {}, "focused": False}
        curtain_cls = f"PiruSleepCurtain_{os.getpid()}"

        def _monitors() -> list[tuple[int, tuple[int, int, int, int]]]:
            found: list[tuple[int, tuple[int, int, int, int]]] = []

            def on_monitor(hmon, _hdc, rect, _lp):
                r = rect.contents
                found.append((int(hmon or 0), (r.left, r.top, r.right, r.bottom)))
                return True

            user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(on_monitor), 0)
            return found

        def _overlay_window() -> int:
            with watcher._lock:
                proc = watcher._overlay_proc
            if not proc or proc.poll() is not None:
                return 0
            best = [0, 0]

            def on_window(h, _lp):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value == proc.pid and user32.IsWindowVisible(h):
                    r = wintypes.RECT()
                    user32.GetWindowRect(h, ctypes.byref(r))
                    area = max(0, r.right - r.left) * max(0, r.bottom - r.top)
                    if area > best[1]:
                        best[0], best[1] = int(h), area
                return True

            user32.EnumWindows(WNDENUMPROC(on_window), 0)
            return best[0]

        def _guard_sync() -> None:
            with watcher._lock:
                proc = watcher._overlay_proc
            if guard["mode"] == GUARD_OFF or not proc or proc.poll() is not None:
                _guard_set(GUARD_OFF)
                return
            overlay = _overlay_window()
            if overlay:
                user32.SetWindowPos(overlay, HWND_TOPMOST, 0, 0, 0, 0, SWP_KEEP)
                if not guard["focused"]:
                    guard["focused"] = bool(user32.SetForegroundWindow(overlay))
                overlay_monitor = int(user32.MonitorFromWindow(overlay, 2) or 0)  # NEAREST
            else:
                overlay_monitor = int(user32.MonitorFromPoint(wintypes.POINT(0, 0), 1) or 0)  # PRIMARY
            curtains: Dict[tuple[int, int, int, int], int] = guard["curtains"]
            wanted = set()
            if guard["mode"] == GUARD_TOPMOST_AND_CURTAINS:
                wanted = {rect for hmon, rect in _monitors() if hmon != overlay_monitor}
            for rect in [r for r in curtains if r not in wanted]:
                user32.DestroyWindow(curtains.pop(rect))
            for rect in wanted - set(curtains):
                left, top, right, bottom = rect
                h = user32.CreateWindowExW(
                    0x00000008 | 0x00000080 | 0x08000000,  # TOPMOST | TOOLWINDOW | NOACTIVATE
                    curtain_cls, "Piru", 0x80000000 | 0x10000000,  # POPUP | VISIBLE
                    left, top, right - left, bottom - top, None, None, hinst, None,
                )
                if h:
                    curtains[rect] = int(h)
            for h in curtains.values():
                user32.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_KEEP)

        def _guard_set(mode: int) -> None:
            guard["mode"] = mode
            if mode == GUARD_OFF:
                user32.KillTimer(hwnd, TIMER_OVERLAY_GUARD_ID)
                for h in guard["curtains"].values():
                    user32.DestroyWindow(h)
                guard["curtains"].clear()
                guard["focused"] = False
                return
            user32.SetTimer(hwnd, TIMER_OVERLAY_GUARD_ID, 250, None)
            _guard_sync()

        def _curtain_proc(h, msg, wparam, lparam):
            if msg == WM_CLOSE:
                return 0  # Alt+F4로 가림막만 닫히지 않게
            if msg == 0x0021:  # WM_MOUSEACTIVATE
                return 3  # MA_NOACTIVATE
            return user32.DefWindowProcW(h, msg, wparam, lparam)

        watcher = self

        def _wnd_proc(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_HOTKEY and wparam == HOTKEY_SLEEP_ID:
                    watcher.trigger_sleep_sequence(reason="hotkey_ctrl_alt_s")
                    return 0
                if msg == WM_TIMER and wparam == TIMER_IDLE_CHECK_ID:
                    watcher._update_media_keep_awake()
                    watcher._check_idle_sleep()
                    return 0
                if msg == MSG_OVERLAY_GUARD:
                    _guard_set(int(wparam))
                    return 0
                if msg == WM_TIMER and wparam == TIMER_OVERLAY_GUARD_ID:
                    _guard_sync()
                    return 0
                if msg == WM_WTSSESSION_CHANGE:
                    if wparam == WTS_SESSION_LOCK:
                        watcher._session_is_locked = True
                        # 다음 감시 틱(최대 2초)까지 기다리지 않고 미디어 절전 방지 요청을 즉시 해제
                        watcher._media.release()
                        if not watcher._away_started_at:
                            watcher._away_started_at = time.monotonic()
                    elif wparam == WTS_SESSION_UNLOCK:
                        watcher._session_is_locked = False
                        # 부팅 직후 첫 로그인처럼 실제 잠금·절전·화면꺼짐을 거치지 않은 해제는 무시
                        if watcher._away_started_at > 0:
                            away = int(time.monotonic() - watcher._away_started_at)
                            watcher.trigger_resume_sequence(reason="session_unlock", away_seconds=away)
                    return 0
                if msg == WM_POWERBROADCAST:
                    if wparam == PBT_APMSUSPEND:
                        if not watcher._away_started_at:
                            watcher._away_started_at = time.monotonic()
                    elif wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                        if watcher._away_started_at > 0 or (time.monotonic() - watcher._watcher_started_at) >= 10.0:
                            away = int(time.monotonic() - watcher._away_started_at) if watcher._away_started_at else 0
                            watcher.trigger_resume_sequence(reason="power_resume", away_seconds=away)
                    elif wparam == PBT_POWERSETTINGCHANGE and lparam:
                        pbs = ctypes.cast(lparam, ctypes.POINTER(_POWERBROADCAST_SETTING)).contents
                        if pbs.PowerSetting.Data1 == _GUID_CONSOLE_DISPLAY_STATE.Data1:
                            state = int(pbs.Data)
                            if state == 0:  # Display OFF (기동 직후 5초 초기 콜백은 부팅 오감지 방지)
                                if not watcher._away_started_at and (time.monotonic() - watcher._watcher_started_at) >= 5.0:
                                    watcher._away_started_at = time.monotonic()
                            elif state == 1 and watcher._away_started_at:  # Display ON (로그인 없는 복귀 포함)
                                away = int(time.monotonic() - watcher._away_started_at)
                                cfg = watcher._refresh_timeouts_if_needed()
                                # 화면이 실제로 절전/꺼짐 후 돌아왔을 때만 (최소 15초 이상 꺼져 있었을 때)
                                min_away = min(30, max(15, int(cfg.get("video_idle_sec", 180) // 10)))
                                if away >= min_away:
                                    watcher.trigger_resume_sequence(reason="display_on", away_seconds=away)
                                else:
                                    watcher._away_started_at = 0.0
                    return 1
                if msg in (WM_CLOSE, WM_DESTROY):
                    user32.PostQuitMessage(0)
                    return 0
            except Exception as e:
                print(f"[SleepWatcher] 메시지 처리 오류: {e}")
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wndproc_ref = WNDPROC(_wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"PiruSleepWatcher_{os.getpid()}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        if not user32.RegisterClassW(ctypes.byref(wc)):
            print(f"[SleepWatcher] 숨은 윈도우 클래스 등록 실패 (Win32 {ctypes.get_last_error()})")
            return

        curtain_proc_ref = WNDPROC(_curtain_proc)
        cc = WNDCLASSW()
        cc.lpfnWndProc = curtain_proc_ref
        cc.hInstance = hinst
        cc.lpszClassName = curtain_cls
        cc.hbrBackground = gdi32.GetStockObject(4)  # BLACK_BRUSH
        cc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        if not user32.RegisterClassW(ctypes.byref(cc)):
            print(f"[SleepWatcher] 모니터 가림막 클래스 등록 실패 (Win32 {ctypes.get_last_error()})")

        hwnd = user32.CreateWindowExW(0, cls_name, "PiruSleepWatcher", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            print(f"[SleepWatcher] 숨은 윈도우 생성 실패 (Win32 {ctypes.get_last_error()})")
            user32.UnregisterClassW(cls_name, hinst)
            return
        self._hwnd = int(hwnd)
        self._watcher_started_at = time.monotonic()
        self._desktop_name = get_current_desktop_name()
        if self._desktop_name.lower() != "default":
            print(
                f"[SleepWatcher Warning] 숨은 데스크톱('{self._desktop_name}')에서 실행 중 -> "
                "단축키(Ctrl+Alt+S)와 오버레이가 화면에 보이지 않습니다!",
                flush=True,
            )

        self._hotkey_registered = bool(
            user32.RegisterHotKey(None, HOTKEY_SLEEP_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_S)
        )
        self._hotkey_error = 0 if self._hotkey_registered else ctypes.get_last_error()
        wtsapi32.WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION)
        power_handle = user32.RegisterPowerSettingNotification(
            hwnd, ctypes.byref(_GUID_CONSOLE_DISPLAY_STATE), 0
        )
        self._idle_timer_active = bool(user32.SetTimer(hwnd, TIMER_IDLE_CHECK_ID, 2000, None))
        if not self._idle_timer_active:
            print(f"[SleepWatcher] 유휴 절전 타이머 등록 실패 (Win32 {ctypes.get_last_error()})")
        self._refresh_timeouts_if_needed()
        print(
            f"[SleepWatcher] 절전·복귀 감시 시작 (Ctrl+Alt+S={self._hotkey_error or 'OK'}, "
            f"AC/DC 절전={self._timeouts_cache.get('standby_idle_sec')}s)"
        )

        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_SLEEP_ID:
                    print("[SleepWatcher] Ctrl+Alt+S 수신 -> 절전 연출 호출", flush=True)
                    watcher.trigger_sleep_sequence(reason="hotkey_ctrl_alt_s")
                    continue
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                _guard_set(GUARD_OFF)
                user32.UnregisterClassW(curtain_cls, hinst)
            except Exception:
                pass
            try:
                user32.KillTimer(hwnd, TIMER_IDLE_CHECK_ID)
                if self._hotkey_registered:
                    user32.UnregisterHotKey(None, HOTKEY_SLEEP_ID)
                wtsapi32.WTSUnRegisterSessionNotification(hwnd)
                self._media.close()  # 감시자가 끝나면 절전 방지 요청도 반드시 해제
                if power_handle:
                    user32.UnregisterPowerSettingNotification(power_handle)
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass
            self._hwnd = 0
            self._hotkey_registered = False
            self._idle_timer_active = False


sleep_watcher = PiruSleepWatcher()
