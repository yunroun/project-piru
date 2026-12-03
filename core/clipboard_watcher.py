"""
core/clipboard_watcher.py
Windows 네이티브 Win32 클립보드 히스토리 워처 (메모리 전용 · 개인정보 자동 필터링)
- GetClipboardSequenceNumber()로 변경이 있을 때만 읽어 CPU 부하를 사실상 0%로 유지합니다.
- 비밀번호·API 키·토큰·주민번호 등 민감 패턴이 감지된 복사는 히스토리에 절대 저장하지 않습니다.
- 디스크에 남기지 않고 프로세스 메모리에만 최근 30건을 보관합니다.
"""

import ctypes
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
MAX_ITEM_CHARS = 8000

SENSITIVE_CLIP_RE = re.compile(
    r"(?:AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{20,}|ghp_[0-9A-Za-z]{20,}|ntn_[0-9A-Za-z]{20,}"
    r"|비밀번호|패스워드|주민등록|주민번호|계좌번호|카드번호|api_key|secret_key)",
    re.IGNORECASE,
)


def is_sensitive_clipboard_text(text: str) -> bool:
    return bool(SENSITIVE_CLIP_RE.search(text or ""))


def classify_clipboard_text(text: str) -> str:
    s = (text or "").strip()
    if s.startswith(("http://", "https://")) and "\n" not in s:
        return "url"
    if any(tok in s for tok in ("def ", "class ", "import ", "function ", "const ", "SELECT ", "{", "};")):
        return "code"
    return "text"


def read_win32_clipboard() -> Optional[str]:
    """Windows 클립보드에서 CF_UNICODETEXT를 안전하게 읽습니다."""
    if os.name != "nt":
        return None
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool

    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        user32.CloseClipboard()


def write_win32_clipboard(text: str) -> bool:
    """Windows 클립보드에 UTF-16LE 유니코드 텍스트를 기록합니다."""
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool

    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h_mem:
            return False
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h_mem)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, h_mem))
    except Exception:
        return False
    finally:
        user32.CloseClipboard()


class ClipboardWatcher:
    def __init__(self, max_items: int = 30, poll_interval: float = 1.0):
        self._history: Deque[Dict[str, Any]] = deque(maxlen=max_items)
        self._lock = threading.Lock()
        self._poll_interval = poll_interval
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_seq: int = -1

    def record_text(self, text: str) -> bool:
        clean = (text or "").strip()
        if not clean or is_sensitive_clipboard_text(clean):
            return False
        clean = clean[:MAX_ITEM_CHARS]
        with self._lock:
            if self._history and self._history[0]["text"] == clean:
                return False
            self._history.appendleft({
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "kind": classify_clipboard_text(clean),
                "preview": clean.replace("\n", " ")[:100],
                "text": clean,
                "length": len(clean),
            })
        return True

    def _poll_loop(self) -> None:
        user32 = ctypes.windll.user32 if os.name == "nt" else None
        while self._running:
            try:
                if user32 is not None:
                    seq = int(user32.GetClipboardSequenceNumber())
                    if seq != self._last_seq:
                        self._last_seq = seq
                        txt = read_win32_clipboard()
                        if txt:
                            self.record_text(txt)
            except Exception:
                pass
            time.sleep(self._poll_interval)

    def start(self) -> None:
        if os.name != "nt" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="PiruClipboardWatcher")
        self._thread.start()
        print("[ClipboardWatcher] 클립보드 히스토리 감지 시작 (메모리 전용 · 민감정보 자동 제외)")

    def stop(self) -> None:
        self._running = False

    def get_latest(self) -> Optional[Dict[str, Any]]:
        """실시간 클립보드를 먼저 확인하고 최신 항목을 반환합니다."""
        live = read_win32_clipboard()
        if live and not is_sensitive_clipboard_text(live):
            self.record_text(live)
        with self._lock:
            return dict(self._history[0]) if self._history else None

    def list_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        self.get_latest()
        with self._lock:
            items = list(self._history)[:limit]
        return [
            {
                "index": idx + 1,
                "timestamp": it["timestamp"],
                "kind": it["kind"],
                "length": it["length"],
                "preview": it["preview"],
            }
            for idx, it in enumerate(items)
        ]

    def get_item(self, index: int = 1) -> Optional[Dict[str, Any]]:
        self.get_latest()
        with self._lock:
            if 1 <= index <= len(self._history):
                return dict(self._history[index - 1])
        return None


clipboard_watcher = ClipboardWatcher()
