"""
core/deep_work.py
딥 워크(Deep Work) 방해 차단 모드 엔진 (Windows 네이티브 Win32 + 알림 방해 금지 연동)
- 뽀모도로 집중 시작 또는 '딥 워크 모드 켜줘' 요청 시:
  1) 유튜브·SNS·게임·OTT·메신저 등 방해 요소 창을 자동 최소화하고 핸들(HWND)을 기록합니다.
  2) Windows 알림 배너(ToastEnabled)를 일시 꺼서(기존 값 백업) 몰입 중 방해를 차단합니다.
- 뽀모도로 집중 완료/취소 또는 '딥 워크 모드 꺼줘' 요청 시:
  1) 최소화했던 창들을 원래 상태로 복원합니다.
  2) Windows 알림 설정을 이전 값으로 정확히 원복합니다.
"""

import ctypes
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


DISTRACTION_KEYWORDS: Tuple[str, ...] = (
    "youtube", "유튜브",
    "netflix", "넷플릭스", "disney+", "티빙", "tving", "쿠팡플레이", "wavve",
    "twitch", "트위치", "치지직", "chzzk", "soop", "아프리카tv",
    "instagram", "인스타그램", "facebook", "tiktok", "틱톡", "reddit", "x /", "twitter",
    "웹툰", "webtoon", "dcinside", "디시인사이드", "에펨코리아",
    "steam", "스팀", "epic games", "riot client", "league of legends", "valorant", "battle.net",
    "discord", "디스코드", "카카오톡", "kakaotalk",
)

# 피루 대시보드나 개발 도구는 절대 최소화하지 않음
PROTECTED_KEYWORDS: Tuple[str, ...] = (
    "piru", "피루", "visual studio code", "vscode", "cursor", "antigravity",
    "powershell", "windows terminal", "cmd.exe", "pycharm", "intellij",
)

SW_MINIMIZE = 6
SW_RESTORE = 9


def is_distraction_title(title: str) -> bool:
    low = (title or "").strip().lower()
    if not low:
        return False
    if any(p in low for p in PROTECTED_KEYWORDS):
        return False
    return any(k in low for k in DISTRACTION_KEYWORDS)


class DeepWorkShield:
    def __init__(self):
        self._lock = threading.Lock()
        self.active: bool = False
        self.started_at: float = 0.0
        self._minimized_windows: List[Tuple[int, str]] = []
        self._prev_toast_enabled: Optional[int] = None

    def _set_windows_toast_enabled(self, enabled: int) -> Optional[int]:
        """Windows 현재 사용자 알림 배너(ToastEnabled) 설정을 변경하고 이전 값을 반환합니다."""
        if os.name != "nt":
            return None
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\PushNotifications"
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
                try:
                    prev_val, _ = winreg.QueryValueEx(key, "ToastEnabled")
                    prev_int = int(prev_val)
                except FileNotFoundError:
                    prev_int = 1
                winreg.SetValueEx(key, "ToastEnabled", 0, winreg.REG_DWORD, int(enabled))
                return prev_int
        except Exception as e:
            print(f"[DeepWork Warning] Windows 알림 설정 변경 실패: {e}")
            return None

    def _minimize_distraction_windows(self) -> List[Tuple[int, str]]:
        """열려 있는 방해 요소 창을 찾아 최소화하고 (hwnd, title) 목록을 반환합니다."""
        if os.name != "nt":
            return []
        user32 = ctypes.windll.user32
        minimized: List[Tuple[int, str]] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                if user32.IsIconic(hwnd):  # 이미 최소화된 창은 건드리지 않음
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if is_distraction_title(title):
                    user32.ShowWindow(hwnd, SW_MINIMIZE)
                    minimized.append((int(hwnd), title))
            except Exception:
                pass
            return True

        try:
            user32.EnumWindows(WNDENUMPROC(_callback), 0)
        except Exception as e:
            print(f"[DeepWork Warning] 창 열거 실패: {e}")
        return minimized

    def _restore_windows(self, windows: List[Tuple[int, str]]) -> int:
        if os.name != "nt" or not windows:
            return 0
        user32 = ctypes.windll.user32
        restored = 0
        for hwnd, _ in windows:
            try:
                if user32.IsWindow(hwnd) and user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    restored += 1
            except Exception:
                pass
        return restored

    def activate(self, mute_notifications: bool = True) -> Dict[str, Any]:
        with self._lock:
            newly_min = self._minimize_distraction_windows()
            seen_hwnds = {h for h, _ in self._minimized_windows}
            for item in newly_min:
                if item[0] not in seen_hwnds:
                    self._minimized_windows.append(item)

            if mute_notifications and not self.active:
                self._prev_toast_enabled = self._set_windows_toast_enabled(0)

            self.active = True
            if not self.started_at:
                self.started_at = time.time()

            titles = [t for _, t in newly_min]
            return {
                "status": "active",
                "minimized_count": len(newly_min),
                "minimized_titles": titles[:10],
                "notifications_muted": mute_notifications and self._prev_toast_enabled is not None,
            }

    def deactivate(self) -> Dict[str, Any]:
        with self._lock:
            if not self.active and not self._minimized_windows and self._prev_toast_enabled is None:
                return {"status": "inactive", "restored_count": 0, "notifications_restored": False}

            restored_cnt = self._restore_windows(self._minimized_windows)
            self._minimized_windows = []

            notif_restored = False
            if self._prev_toast_enabled is not None:
                self._set_windows_toast_enabled(self._prev_toast_enabled)
                self._prev_toast_enabled = None
                notif_restored = True

            elapsed_min = int((time.time() - self.started_at) // 60) if self.started_at else 0
            self.active = False
            self.started_at = 0.0
            return {
                "status": "inactive",
                "restored_count": restored_cnt,
                "notifications_restored": notif_restored,
                "elapsed_minutes": elapsed_min,
            }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            elapsed_min = int((time.time() - self.started_at) // 60) if self.active and self.started_at else 0
            return {
                "active": self.active,
                "elapsed_minutes": elapsed_min,
                "minimized_count": len(self._minimized_windows),
                "minimized_titles": [t for _, t in self._minimized_windows[:10]],
                "notifications_muted": self._prev_toast_enabled is not None,
            }


deep_work_shield = DeepWorkShield()
