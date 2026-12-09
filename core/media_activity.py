"""
core/media_activity.py
백그라운드 미디어 재생 감지 + 절전 방지 요청 (Windows)

왜 필요한가
- 브라우저는 영상 창이 '보일 때만' Video Wake Lock(화면 유지)을 잡는다. 다른 창을 클릭해 영상 창이
  가려지거나 포커스를 잃으면 그 요청이 풀려서, 소리는 계속 나는데도 Windows 가 화면을 끄고 절전에 들어간다.
- 기존 피루의 미디어 확인은 `powercfg /requests` 였는데, 이 명령은 관리자 권한이 필요해서
  일반 권한으로 도는 허브에서는 항상 실패(=재생 없음)로 처리됐다.

무엇을 하는가
- Windows 오디오 세션(Core Audio)에서 브라우저·동영상 플레이어 프로세스가 '실제로 소리를 내는지'(피크 미터)를
  관리자 권한 없이 확인한다. 창의 포커스·가림 여부와 무관하다.
- 소리가 나는 동안 피루가 직접 Windows 전원 요청(PowerCreateRequest: DISPLAY + SYSTEM)을 잡아 화면 꺼짐과
  유휴 절전을 막는다. 재생이 멈추거나 브라우저가 닫히면 유예 시간 뒤 요청을 풀어 원래 Windows 전원 설정으로 돌아간다.
- 새 패키지 없이 ctypes 로만 구현한다 (comtypes/pycaw 불필요).

한계: 음소거된 영상, 소리 없는 구간이 유예 시간보다 길게 이어지는 경우는 재생으로 보지 않는다.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Set

# 소리를 내면 '영상/라이브 시청 중'으로 보는 프로세스 (실행 파일 이름, 소문자)
MEDIA_PROCESS_NAMES = frozenset({
    # 브라우저 (SOOP·유튜브·치지직·트위치 등 웹 재생)
    "chrome.exe", "msedge.exe", "firefox.exe", "whale.exe", "opera.exe", "opera_gx.exe", "brave.exe",
    "vivaldi.exe", "iexplore.exe", "msedgewebview2.exe",
    # 동영상 플레이어 / 방송 앱
    "vlc.exe", "potplayer.exe", "potplayermini.exe", "potplayermini64.exe", "potplayer64.exe",
    "mpc-hc.exe", "mpc-hc64.exe", "mpc-be.exe", "mpc-be64.exe", "wmplayer.exe", "video.ui.exe",
    "microsoft.media.player.exe", "mpv.exe", "kmplayer.exe", "kmplayer64x.exe", "gomplayer.exe",
    "daumpotplayer.exe", "afreecatv.exe", "soop.exe", "netflix.exe", "disney+.exe",
})

AUDIBLE_PEAK = 1e-4          # 이 값보다 큰 피크가 나오면 '소리 남' (0.0~1.0)
DEFAULT_GRACE_SEC = 60.0     # 마지막으로 소리가 감지된 뒤 이 시간까지는 재생 중으로 유지 (라이브의 조용한 구간 대비)
DEFAULT_SAMPLE_SEC = 4.0     # 오디오 세션 확인 주기


def keep_awake_enabled() -> bool:
    return os.getenv("PIRU_MEDIA_KEEP_AWAKE", "true").strip().lower() not in ("0", "false", "no", "off")


@dataclass(frozen=True)
class AudioSession:
    pid: int
    exe: str          # 실행 파일 이름 (소문자, 예: chrome.exe)
    active: bool      # AudioSessionStateActive
    peak: float       # 현재 피크 (0.0~1.0)


def sessions_show_media(sessions: Iterable[AudioSession], exclude_pids: Iterable[int] = (),
                        names: frozenset = MEDIA_PROCESS_NAMES, threshold: float = AUDIBLE_PEAK) -> bool:
    """브라우저·플레이어 세션 중 활성 상태이면서 실제로 소리가 나는 것이 있는지."""
    excluded = set(exclude_pids)
    return any(s.active and s.peak > threshold and s.exe in names and s.pid not in excluded for s in sessions)


# ---------------------------------------------------------------------------
# Core Audio (ctypes COM) — 모든 활성 재생 장치의 오디오 세션을 읽는다
# ---------------------------------------------------------------------------
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_CLSID_MMDeviceEnumerator = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_IMMDeviceEnumerator = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_IAudioSessionManager2 = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
_IID_IAudioSessionControl2 = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
_IID_IAudioMeterInformation = _guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")

_CLSCTX_ALL = 0x17
_E_RENDER = 0
_DEVICE_STATE_ACTIVE = 0x1
_AUDIO_SESSION_STATE_ACTIVE = 1
_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = -2147417850
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _vcall(obj: ctypes.c_void_p, index: int, *args, argtypes=()):
    """COM 인터페이스 포인터의 vtable index 번째 메서드를 호출하고 HRESULT 를 돌려준다."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(obj, *args)


def _release(obj: ctypes.c_void_p) -> None:
    if obj and obj.value:
        try:
            _vcall(obj, 2)
        except Exception:
            pass


def _process_exe_name(pid: int) -> str:
    if pid <= 0:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)
    return ""


def _device_sessions(device: ctypes.c_void_p, out: List[AudioSession]) -> None:
    manager = ctypes.c_void_p()
    # IMMDevice::Activate (3)
    if _vcall(device, 3, ctypes.byref(_IID_IAudioSessionManager2), _CLSCTX_ALL, None, ctypes.byref(manager),
              argtypes=(ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))) < 0:
        return
    enum = ctypes.c_void_p()
    try:
        # IAudioSessionManager2::GetSessionEnumerator (5)
        if _vcall(manager, 5, ctypes.byref(enum), argtypes=(ctypes.POINTER(ctypes.c_void_p),)) < 0:
            return
        count = ctypes.c_int()
        if _vcall(enum, 3, ctypes.byref(count), argtypes=(ctypes.POINTER(ctypes.c_int),)) < 0:
            return
        for i in range(count.value):
            ctl = ctypes.c_void_p()
            if _vcall(enum, 4, i, ctypes.byref(ctl), argtypes=(ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))) < 0:
                continue
            ctl2, meter = ctypes.c_void_p(), ctypes.c_void_p()
            try:
                state = ctypes.c_int()
                _vcall(ctl, 3, ctypes.byref(state), argtypes=(ctypes.POINTER(ctypes.c_int),))
                pid = wintypes.DWORD()
                if _vcall(ctl, 0, ctypes.byref(_IID_IAudioSessionControl2), ctypes.byref(ctl2),
                          argtypes=(ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))) >= 0:
                    _vcall(ctl2, 14, ctypes.byref(pid), argtypes=(ctypes.POINTER(wintypes.DWORD),))  # GetProcessId
                peak = ctypes.c_float(0.0)
                if _vcall(ctl, 0, ctypes.byref(_IID_IAudioMeterInformation), ctypes.byref(meter),
                          argtypes=(ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))) >= 0:
                    _vcall(meter, 3, ctypes.byref(peak), argtypes=(ctypes.POINTER(ctypes.c_float),))  # GetPeakValue
                out.append(AudioSession(int(pid.value), _process_exe_name(int(pid.value)),
                                        state.value == _AUDIO_SESSION_STATE_ACTIVE, float(peak.value)))
            finally:
                _release(meter)
                _release(ctl2)
                _release(ctl)
    finally:
        _release(enum)
        _release(manager)


def list_audio_sessions() -> List[AudioSession]:
    """모든 활성 재생 장치의 오디오 세션 목록. Windows 가 아니거나 실패하면 빈 목록 (예외를 던지지 않음)."""
    if os.name != "nt":
        return []
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = ctypes.c_long
    hr_init = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    initialized = hr_init >= 0   # S_OK / S_FALSE 는 CoUninitialize 로 짝을 맞춘다. RPC_E_CHANGED_MODE 면 기존 아파트 사용
    if hr_init < 0 and hr_init != _RPC_E_CHANGED_MODE:
        return []
    sessions: List[AudioSession] = []
    enumerator, collection = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(ctypes.byref(_CLSID_MMDeviceEnumerator), None, _CLSCTX_ALL,
                                  ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enumerator)) < 0:
            return []
        # IMMDeviceEnumerator::EnumAudioEndpoints (3)
        if _vcall(enumerator, 3, _E_RENDER, _DEVICE_STATE_ACTIVE, ctypes.byref(collection),
                  argtypes=(ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))) < 0:
            return []
        count = wintypes.UINT()
        if _vcall(collection, 3, ctypes.byref(count), argtypes=(ctypes.POINTER(wintypes.UINT),)) < 0:
            return []
        for i in range(count.value):
            device = ctypes.c_void_p()
            if _vcall(collection, 4, i, ctypes.byref(device),
                      argtypes=(wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))) < 0:
                continue
            try:
                _device_sessions(device, sessions)
            finally:
                _release(device)
        return sessions
    except Exception as e:
        print(f"[MediaActivity] 오디오 세션 조회 실패: {e}")
        return sessions
    finally:
        _release(collection)
        _release(enumerator)
        if initialized:
            ole32.CoUninitialize()


# ---------------------------------------------------------------------------
# Windows 전원 요청 (PowerCreateRequest) — 프로세스 단위라 어느 스레드에서 풀어도 된다
# ---------------------------------------------------------------------------
class _REASON_CONTEXT_DETAILED(ctypes.Structure):
    _fields_ = [("LocalizedReasonModule", wintypes.HMODULE), ("LocalizedReasonId", wintypes.ULONG),
                ("ReasonStringCount", wintypes.ULONG), ("ReasonStrings", ctypes.POINTER(wintypes.LPWSTR))]


class _REASON_UNION(ctypes.Union):
    _fields_ = [("Detailed", _REASON_CONTEXT_DETAILED), ("SimpleReasonString", wintypes.LPWSTR)]


class _REASON_CONTEXT(ctypes.Structure):
    _fields_ = [("Version", wintypes.ULONG), ("Flags", wintypes.DWORD), ("Reason", _REASON_UNION)]


_POWER_REQUEST_CONTEXT_VERSION = 0
_POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x1
_POWER_REQUEST_DISPLAY = 0
_POWER_REQUEST_SYSTEM = 1
_INVALID_HANDLE = ctypes.c_void_p(-1).value
REQUEST_REASON = "Piru: 백그라운드 영상/라이브 재생 중 (화면·절전 유지)"


class WindowsPowerRequest:
    """화면 유지(DISPLAY) + 시스템 유지(SYSTEM) 전원 요청. acquire/release 는 멱등."""

    def __init__(self, reason: str = REQUEST_REASON) -> None:
        self._reason = reason
        self._handle = None
        self._held = False
        self._lock = threading.Lock()

    @property
    def held(self) -> bool:
        return self._held

    def _kernel32(self):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.PowerCreateRequest.argtypes = [ctypes.POINTER(_REASON_CONTEXT)]
        k.PowerCreateRequest.restype = wintypes.HANDLE
        k.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k.PowerSetRequest.restype = wintypes.BOOL
        k.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k.PowerClearRequest.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        return k

    def acquire(self) -> bool:
        if os.name != "nt":
            return False
        with self._lock:
            if self._held:
                return True
            k = self._kernel32()
            if not self._handle:
                self._reason_buf = ctypes.create_unicode_buffer(self._reason)
                ctx = _REASON_CONTEXT(Version=_POWER_REQUEST_CONTEXT_VERSION, Flags=_POWER_REQUEST_CONTEXT_SIMPLE_STRING)
                ctx.Reason.SimpleReasonString = ctypes.cast(self._reason_buf, wintypes.LPWSTR)
                h = k.PowerCreateRequest(ctypes.byref(ctx))
                if not h or h == _INVALID_HANDLE:
                    print(f"[MediaActivity] 전원 요청 생성 실패 (Win32 {ctypes.get_last_error()})")
                    return False
                self._handle = h
            ok_display = bool(k.PowerSetRequest(self._handle, _POWER_REQUEST_DISPLAY))
            ok_system = bool(k.PowerSetRequest(self._handle, _POWER_REQUEST_SYSTEM))
            if not (ok_display and ok_system):
                print(f"[MediaActivity] 전원 요청 설정 실패 (Win32 {ctypes.get_last_error()})")
                if ok_display:
                    k.PowerClearRequest(self._handle, _POWER_REQUEST_DISPLAY)
                if ok_system:
                    k.PowerClearRequest(self._handle, _POWER_REQUEST_SYSTEM)
                return False
            self._held = True
            return True

    def release(self) -> None:
        if os.name != "nt":
            return
        with self._lock:
            if not self._held or not self._handle:
                self._held = False
                return
            k = self._kernel32()
            k.PowerClearRequest(self._handle, _POWER_REQUEST_DISPLAY)
            k.PowerClearRequest(self._handle, _POWER_REQUEST_SYSTEM)
            self._held = False

    def close(self) -> None:
        self.release()
        with self._lock:
            if self._handle and os.name == "nt":
                self._kernel32().CloseHandle(self._handle)
            self._handle = None


# ---------------------------------------------------------------------------
# 재생 상태 추적 (히스테리시스) + 전원 요청 연동
# ---------------------------------------------------------------------------
class MediaKeepAwake:
    """
    주기적으로 오디오 세션을 확인해 '재생 중'이면 전원 요청을 잡고, 소리가 grace_sec 동안 없으면 푼다.
    sampler / request / clock 은 테스트에서 바꿔 끼울 수 있다.
    """

    def __init__(self, sampler: Callable[[], Iterable[AudioSession]] = list_audio_sessions,
                 request: Optional[WindowsPowerRequest] = None, clock: Callable[[], float] = time.monotonic,
                 grace_sec: float = DEFAULT_GRACE_SEC, sample_sec: float = DEFAULT_SAMPLE_SEC,
                 enabled: Callable[[], bool] = keep_awake_enabled) -> None:
        self._sampler = sampler
        self._request = request if request is not None else WindowsPowerRequest()
        self._clock = clock
        self.grace_sec = grace_sec
        self.sample_sec = sample_sec
        self._enabled = enabled
        self._last_sample_at = float("-inf")
        self.last_audible_at = 0.0          # 마지막으로 소리가 감지된 시각 (0 = 아직 없음)
        self.exclude_pids: Set[int] = set()
        self.suspended = False              # 피루 절전 연출 중에는 잠시 멈춤

    @property
    def holding(self) -> bool:
        return self._request.held

    def is_playing(self, now: Optional[float] = None) -> bool:
        now = self._clock() if now is None else now
        return bool(self.last_audible_at) and now - self.last_audible_at <= self.grace_sec

    def poll(self, force: bool = False) -> bool:
        """주기마다 호출. 반환: 현재 절전 방지 요청을 잡고 있는지."""
        now = self._clock()
        if self.suspended or not self._enabled():
            self._request.release()
            return False
        if force or now - self._last_sample_at >= self.sample_sec:
            self._last_sample_at = now
            try:
                sessions = list(self._sampler())
            except Exception as e:
                print(f"[MediaActivity] 오디오 세션 확인 실패: {e}")
                sessions = []
            if sessions_show_media(sessions, self.exclude_pids):
                if not self.last_audible_at or not self.is_playing(now):
                    print("[MediaActivity] 백그라운드 포함 미디어 재생 감지 → 화면 꺼짐·절전 방지")
                self.last_audible_at = now
        if self.is_playing(now):
            self._request.acquire()
        elif self._request.held:
            print("[MediaActivity] 미디어 재생 종료 → Windows 기본 전원 설정으로 복귀")
            self._request.release()
        return self._request.held

    def pause_for_sleep(self) -> None:
        """사용자가 피루 절전(눈 감기)을 확정했을 때: 요청을 풀어 실제 절전을 방해하지 않는다."""
        self.suspended = True
        self._request.release()

    def resume(self) -> None:
        self.suspended = False

    def release(self) -> None:
        """이번 주기에는 화면을 붙잡지 않는다 (잠금·부재 중). 다음 poll 에서 다시 판단."""
        self._request.release()

    def close(self) -> None:
        self._request.close()

    def status(self) -> dict:
        return {
            "enabled": self._enabled(),
            "holding": self.holding,
            "playing": self.is_playing(),
            "seconds_since_audio": (round(self._clock() - self.last_audible_at, 1) if self.last_audible_at else None),
            "grace_sec": self.grace_sec,
        }
