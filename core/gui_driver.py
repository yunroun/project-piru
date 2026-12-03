"""
core/gui_driver.py
[Phase 5] 범용 PC GUI 에이전트 눈·손 드라이버 & 안전 가드레일 (Windows OS Level)
- 눈 1 (1순위): Windows UI Automation 접근성 트리 스캔 (버튼/입력칸 정중앙 좌표 100% 정밀 추출)
- 눈 2 (2순위): PIL 화면 캡처 JPEG 인코딩 (Gemini Vision 좌표 폴백용)
- 손 (Win32): 마우스 클릭·더블클릭·스크롤·한글 클립보드 타이핑·단축키 실행
- 🛡️ 안전장치: Esc 키 또는 마우스 화면 모서리 이동 시 0.01초 내 강제 중단(GUISafetyAbort) + 고위험 버튼 클릭 차단
"""

import ctypes
from ctypes import wintypes
import io
import json
import os
import subprocess
import time
from typing import Any, Dict, List, Tuple

from PIL import ImageGrab

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# DPI 스케일링 보정 (고해상도 노트북에서 클릭 좌표 어긋남 방지)
try:
    user32.SetProcessDPIAware()
except Exception:
    pass


class GUISafetyAbort(Exception):
    """사용자가 Esc 또는 화면 모서리 비상 브레이크를 발동했거나 고위험 버튼을 차단했을 때 발생합니다."""


# 자율 클릭이 절대 금지된 고위험 UI 키워드
FORBIDDEN_CLICK_KEYWORDS = (
    "결제", "송금", "이체", "구매 확정", "주문 완료", "영구 삭제",
    "포맷", "계정 삭제", "회원 탈퇴", "pay now", "purchase", "format",
    "delete permanently", "transfer money",
)

VK_MAP: Dict[str, int] = {
    "ctrl": 0x11, "control": 0x11,
    "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "enter": 0x0D, "return": 0x0D,
    "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
}
for _ch in "abcdefghijklmnopqrstuvwxyz0123456789":
    VK_MAP[_ch] = ord(_ch.upper())


class GUIDriver:
    def get_screen_size(self) -> Tuple[int, int]:
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))

    def get_cursor_pos(self) -> Tuple[int, int]:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def get_active_window_title(self) -> str:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()

    def check_failsafe(self) -> None:
        """매 조작 직전 호출되는 0.01초 비상 브레이크 (Esc 키 또는 주/가상 모니터 최좌상단 4x4 픽셀 구석)."""
        if user32.GetAsyncKeyState(0x1B) & 0x8000:
            raise GUISafetyAbort("사용자가 [Esc] 비상 정지 키를 눌러 GUI 자동 조작을 즉시 중단했습니다.")

        x, y = self.get_cursor_pos()
        # 다중 모니터 환경에서 보조 모니터의 음수 좌표(-1806, -244 등) 오탐 방지:
        # 정확히 주 모니터 좌상단(0..3, 0..3) 또는 전체 가상 데스크탑 최외곽 좌상단(vx..vx+3, vy..vy+3)일 때만 발동
        vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        in_primary_corner = (0 <= x <= 3 and 0 <= y <= 3)
        in_virtual_corner = (vx <= x <= vx + 3 and vy <= y <= vy + 3)
        if in_primary_corner or in_virtual_corner:
            raise GUISafetyAbort(f"마우스 모서리 비상 브레이크 감지 ({x}, {y}) -> GUI 자동 조작을 즉시 중단했습니다.")

    def check_label_safety(self, label: str) -> None:
        low = (label or "").lower()
        for bad in FORBIDDEN_CLICK_KEYWORDS:
            if bad in low:
                raise GUISafetyAbort(f"고위험 UI 요소('{label}') 감지 -> 안전 가드레일에 의해 자율 클릭을 차단했습니다.")

    # --- 눈 1: Windows UI Automation 접근성 트리 스캐너 ---
    def scan_ui_elements(self, max_elements: int = 25) -> List[Dict[str, Any]]:
        """
        현재 활성 창의 클릭/입력 가능한 UI 요소(버튼·입력칸·메뉴 등)와 정중앙 좌표를 추출합니다.
        2초 타임아웃으로 속도 병목을 방지합니다.
        """
        active = self.get_active_window_title().lower()
        # 메모장 등 단순 텍스트 편집기는 접근성 트리 스캔 없이 바로 타이핑/비전으로 초고속 진행
        if "메모장" in active or "notepad" in active:
            return []

        ps_script = rf"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinFG {{
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
}}
"@
$fg = [WinFG]::GetForegroundWindow()
if ($fg -eq [IntPtr]::Zero) {{ Write-Output "[]"; exit 0 }}
$root = [System.Windows.Automation.AutomationElement]::FromHandle($fg)
$cond = [System.Windows.Automation.Condition]::TrueCondition
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
$allowed = @("ControlType.Button","ControlType.Edit","ControlType.Document","ControlType.MenuItem","ControlType.TabItem","ControlType.ListItem","ControlType.CheckBox","ControlType.ComboBox","ControlType.Hyperlink")
$out = @()
$id = 1
foreach ($el in $all) {{
    if ($out.Count -ge {int(max_elements)}) {{ break }}
    try {{
        $ct = $el.Current.ControlType.ProgrammaticName
        if ($allowed -notcontains $ct) {{ continue }}
        if ($el.Current.IsOffscreen) {{ continue }}
        $r = $el.Current.BoundingRectangle
        if ($r.Width -lt 6 -or $r.Height -lt 6 -or [double]::IsInfinity($r.Left)) {{ continue }}
        $name = ($el.Current.Name -replace "\r|\n", " ").Trim()
        if ($name.Length -gt 50) {{ $name = $name.Substring(0, 50) }}
        $out += [PSCustomObject]@{{
            id = $id
            type = $ct.Replace("ControlType.", "")
            name = $name
            x = [int]($r.Left + $r.Width / 2)
            y = [int]($r.Top + $r.Height / 2)
        }}
        $id++
    }} catch {{}}
}}
if ($out.Count -eq 0) {{ Write-Output "[]" }} else {{ $out | ConvertTo-Json -Compress }}
"""
        try:
            raw = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_script],
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=4.5,
                stderr=subprocess.DEVNULL,
            ).strip()
            if not raw:
                return []
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return [parsed]
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    # --- 눈 2: Gemini Vision용 선명한 화면 캡처 (활성 창 우선 캡처 -> 다중 모니터 해상도 저하 해결) ---
    def capture_screen_jpeg(self, max_width: int = 1280) -> Tuple[bytes, int, int, int, int]:
        """
        현재 활성 창 영역을 우선 선명하게 캡처합니다 (3모니터 6400px 축소로 인한 글씨 뭉개짐 해결).
        활성 창 캡처가 불가능하면 전체 화면으로 자동 폴백합니다.
        Returns: (jpeg_bytes, orig_w, orig_h, offset_x, offset_y)
        """
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                rw = rect.right - rect.left
                rh = rect.bottom - rect.top
                if rw >= 160 and rh >= 120:
                    try:
                        img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True)
                        orig_w, orig_h = img.size
                        if orig_w > max_width:
                            ratio = max_width / float(orig_w)
                            img = img.resize((max_width, int(orig_h * ratio)))
                        buf = io.BytesIO()
                        img.convert("RGB").save(buf, format="JPEG", quality=82)
                        return buf.getvalue(), orig_w, orig_h, int(rect.left), int(rect.top)
                    except Exception:
                        pass

        vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        try:
            img = ImageGrab.grab(all_screens=True)
        except Exception:
            img = ImageGrab.grab()
            vx, vy = 0, 0
        orig_w, orig_h = img.size
        if orig_w > max_width:
            ratio = max_width / float(orig_w)
            img = img.resize((max_width, int(orig_h * ratio)))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=75)
        return buf.getvalue(), orig_w, orig_h, vx, vy

    # --- 손: Win32 마우스/키보드 조작 ---
    def click(self, x: int, y: int, double: bool = False) -> None:
        self.check_failsafe()
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.06)
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004
        count = 2 if double else 1
        for _ in range(count):
            user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            time.sleep(0.03)
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            if double:
                time.sleep(0.05)

    def scroll(self, clicks: int = -3) -> None:
        self.check_failsafe()
        MOUSEEVENTF_WHEEL = 0x0800
        user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(clicks * 120), 0)

    def hotkey(self, keys: List[str]) -> None:
        self.check_failsafe()
        KEYEVENTF_KEYUP = 0x0002
        vks = [VK_MAP[k.lower().strip()] for k in keys if k.lower().strip() in VK_MAP]
        if not vks:
            return
        for vk in vks:
            user32.keybd_event(vk, 0, 0, 0)
            time.sleep(0.02)
        for vk in reversed(vks):
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.02)

    def _set_clipboard_unicode(self, text: str) -> None:
        """Win32 네이티브 CF_UNICODETEXT API(1순위) + Base64-UTF8 PowerShell(2순위)로 한글 무손실 복사."""
        import base64

        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

        data = text.encode("utf-16-le") + b"\x00\x00"
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if h_mem:
            ptr = kernel32.GlobalLock(h_mem)
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(h_mem)
            if user32.OpenClipboard(None):
                try:
                    user32.EmptyClipboard()
                    if user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                        return
                finally:
                    user32.CloseClipboard()

        # 2순위 폴백: 순수 ASCII Base64 전달 -> PowerShell .NET UTF-8 디코딩 (CP949 깨짐 0%)
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        ps_cmd = (
            f"$t=[System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{b64}')); "
            f"Set-Clipboard -Value $t"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4.0,
        )

    def _get_clipboard_unicode(self) -> str:
        """현재 클립보드의 텍스트를 안전하게 백업합니다."""
        CF_UNICODETEXT = 13
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_wchar_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        if user32.OpenClipboard(None):
            try:
                h = user32.GetClipboardData(CF_UNICODETEXT)
                if h:
                    val = kernel32.GlobalLock(h)
                    kernel32.GlobalUnlock(h)
                    return val or ""
            except Exception:
                pass
            finally:
                user32.CloseClipboard()
        return ""

    def type_keys(self, text: str, press_enter: bool = False) -> None:
        """계산기 수식('185*23') 등 Ctrl+V가 안 먹는 앱을 위해 실제 키보드 키 이벤트를 순차 입력합니다."""
        self.check_failsafe()
        KEYEVENTF_KEYUP = 0x0002
        VK_SHIFT = 0x10
        user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
        user32.VkKeyScanW.restype = ctypes.c_short

        for ch in text:
            self.check_failsafe()
            vk_combo = user32.VkKeyScanW(ch)
            if vk_combo == -1:
                continue
            vk = vk_combo & 0xFF
            shift_needed = bool((vk_combo >> 8) & 1)
            if shift_needed:
                user32.keybd_event(VK_SHIFT, 0, 0, 0)
            user32.keybd_event(vk, 0, 0, 0)
            time.sleep(0.025)
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
            if shift_needed:
                user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.03)
        if press_enter:
            time.sleep(0.04)
            self.hotkey(["enter"])

    def type_text(self, text: str, press_enter: bool = False) -> None:
        """한글·특수문자 깨짐 방지를 위해 유니코드 클립보드 + Ctrl+V로 입력 후 기존 클립보드를 복원합니다."""
        self.check_failsafe()
        if not text:
            return
        prev_clip = self._get_clipboard_unicode()
        try:
            self._set_clipboard_unicode(text)
            time.sleep(0.05)
            self.hotkey(["ctrl", "v"])
            if press_enter:
                time.sleep(0.05)
                self.hotkey(["enter"])
            time.sleep(0.12)
        finally:
            if prev_clip:
                try:
                    self._set_clipboard_unicode(prev_clip)
                except Exception:
                    pass

    def open_app(self, command: str) -> None:
        """화이트리스트에 허용된 안전한 앱만 실행하고 창 포커스가 올라올 때까지 대기합니다."""
        self.check_failsafe()
        safe_cmd = (command or "").strip().lower()
        if not safe_cmd:
            return
        allowed_aliases = {
            "메모장": "notepad.exe",
            "notepad": "notepad.exe",
            "notepad.exe": "notepad.exe",
            "계산기": "calc.exe",
            "calc": "calc.exe",
            "calc.exe": "calc.exe",
            "그림판": "mspaint.exe",
            "mspaint": "mspaint.exe",
            "mspaint.exe": "mspaint.exe",
            "탐색기": "explorer.exe",
            "explorer": "explorer.exe",
            "explorer.exe": "explorer.exe",
            "설정": "ms-settings:",
            "ms-settings:": "ms-settings:",
        }
        target = allowed_aliases.get(safe_cmd)
        if not target:
            raise GUISafetyAbort(f"허용된 앱 화이트리스트에 없는 명령('{command}') 실행을 보안상 차단했습니다.")
        if target.startswith("ms-settings:"):
            os.startfile(target)
        else:
            subprocess.Popen([target], shell=False)
        time.sleep(1.8)


gui_driver = GUIDriver()
