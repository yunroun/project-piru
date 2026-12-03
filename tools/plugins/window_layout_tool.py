"""
tools/plugins/window_layout_tool.py
[Track 1] 멀티모니터 창 레이아웃 매니저 (Win32 네이티브)
- EnumDisplayMonitors + GetMonitorInfoW로 모든 모니터의 작업 영역(작업 표시줄 제외)을 자동 감지합니다.
- 프리셋 정렬('코딩 모드', '강의/공부 모드', '좌우 2분할', '집중 단일 화면'),
  특정 앱을 원하는 모니터/좌·우·전체로 배치(place_window),
  현재 창 배치 스냅샷 저장 및 복원(save_layout / restore_layout)을 지원합니다.
"""

import ctypes
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tools.base import BaseTool


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
LAYOUTS_FILE = PROJECT_ROOT / "data" / "window_layouts.json"

SW_RESTORE = 9
SW_MAXIMIZE = 3
MONITORINFOF_PRIMARY = 1

_layout_lock = threading.Lock()


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", ctypes.c_ulong),
    ]


def get_monitors_sorted() -> List[Dict[str, Any]]:
    """연결된 모든 모니터의 작업 영역(rcWork)을 왼쪽→오른쪽 순으로 반환합니다."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

    monitors: List[Dict[str, Any]] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_double
    )

    def _cb(hmon, _hdc, _lprect, _lparam):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            w = info.rcWork
            monitors.append({
                "left": int(w.left),
                "top": int(w.top),
                "right": int(w.right),
                "bottom": int(w.bottom),
                "width": int(w.right - w.left),
                "height": int(w.bottom - w.top),
                "is_primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
            })
        return 1

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    monitors.sort(key=lambda m: (m["left"], m["top"]))
    for idx, m in enumerate(monitors):
        m["index"] = idx
    return monitors


def list_visible_windows() -> List[Dict[str, Any]]:
    """제목이 있는 일반 사용자 최상위 창 목록을 반환합니다."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    windows: List[Dict[str, Any]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    ignore_titles = {"program manager", "windows input experience", "settings"}

    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title or title.lower() in ignore_titles:
                return True
            rect = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w < 120 or h < 80:
                return True
            windows.append({
                "hwnd": int(hwnd),
                "title": title,
                "left": int(rect.left),
                "top": int(rect.top),
                "width": int(w),
                "height": int(h),
                "is_minimized": bool(user32.IsIconic(hwnd)),
            })
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return windows


def _move_window_to_rect(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    try:
        user32.ShowWindow(hwnd, SW_RESTORE)
        return bool(user32.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True))
    except Exception:
        return False


def compute_slot_rect(mon: Dict[str, Any], position: str) -> Tuple[int, int, int, int]:
    """모니터 작업 영역 내에서 position('full'|'left'|'right'|'top'|'bottom')에 맞는 (x, y, w, h)를 계산합니다."""
    x, y, w, h = mon["left"], mon["top"], mon["width"], mon["height"]
    pos = (position or "full").strip().lower()
    if pos in ("left", "왼쪽"):
        return x, y, w // 2, h
    if pos in ("right", "오른쪽"):
        return x + (w // 2), y, w - (w // 2), h
    if pos in ("top", "위"):
        return x, y, w, h // 2
    if pos in ("bottom", "아래"):
        return x, y + (h // 2), w, h - (h // 2)
    return x, y, w, h


def _find_window_by_keywords(windows: List[Dict[str, Any]], keywords: Tuple[str, ...], used_hwnds: set) -> Optional[Dict[str, Any]]:
    for w in windows:
        if w["hwnd"] in used_hwnds:
            continue
        low = w["title"].lower()
        if any(k in low for k in keywords):
            return w
    return None


def _load_layouts(file_path: Path = LAYOUTS_FILE) -> Dict[str, Any]:
    if not file_path.exists():
        return {}
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_layouts(layouts: Dict[str, Any], file_path: Path = LAYOUTS_FILE) -> None:
    with _layout_lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = file_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(layouts, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)


class WindowLayoutTool(BaseTool):
    def __init__(self, layouts_file: Path = LAYOUTS_FILE):
        super().__init__()
        self.layouts_file = layouts_file

    @property
    def name(self) -> str:
        return "window_layout_manager"

    @property
    def description(self) -> str:
        return (
            "멀티모니터 창 레이아웃 매니저 도구. "
            "연결된 모니터 목록 조회(list_monitors), "
            "프리셋 창 배치(apply_preset: 'coding'=코딩 모드, 'study'=강의/공부 모드, 'split'=좌우 2분할, 'focus'=집중 단일 화면), "
            "특정 앱 창을 지정 모니터·위치로 이동(place_window), "
            "현재 창 배치 스냅샷 저장·복원·조회(save_layout, restore_layout, list_layouts)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_monitors", "apply_preset", "place_window", "save_layout", "restore_layout", "list_layouts"],
                    "description": "수행할 창 배치 작업",
                },
                "preset": {
                    "type": "string",
                    "enum": ["coding", "study", "split", "focus"],
                    "description": "apply_preset 시 프리셋 ('coding', 'study', 'split', 'focus')",
                },
                "app_keyword": {
                    "type": "string",
                    "description": "place_window 또는 focus 시 대상 앱/창 제목 키워드 (예: 'code', 'chrome', 'notion', 'powershell')",
                },
                "monitor_index": {
                    "type": "integer",
                    "description": "place_window 시 대상 모니터 번호 (0=가장 왼쪽, 1=중앙, 2=오른쪽)",
                },
                "position": {
                    "type": "string",
                    "enum": ["full", "left", "right", "top", "bottom"],
                    "description": "place_window 시 모니터 내 배치 위치 (기본 'full')",
                },
                "layout_name": {
                    "type": "string",
                    "description": "save_layout / restore_layout 시 저장/복원할 레이아웃 이름",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "list_monitors").strip().lower()
        monitors = get_monitors_sorted()

        if action == "list_monitors":
            return {
                "status": "success",
                "monitor_count": len(monitors),
                "monitors": monitors,
                "message": f"현재 연결된 모니터 {len(monitors)}대(왼쪽→오른쪽 순)를 감지했습니다.",
            }

        if not monitors:
            return {"status": "error", "message": "모니터 정보를 읽지 못했습니다 (Windows 환경 전용)."}

        primary_mon = next((m for m in monitors if m["is_primary"]), monitors[0])

        if action == "place_window":
            kw = str(kwargs.get("app_keyword") or "").strip().lower()
            if not kw:
                return {"status": "error", "message": "이동할 앱 키워드(app_keyword)를 지정해 주세요."}
            m_idx = max(0, min(int(kwargs.get("monitor_index") or 0), len(monitors) - 1))
            pos = str(kwargs.get("position") or "full").strip().lower()
            windows = list_visible_windows()
            win = _find_window_by_keywords(windows, (kw,), set())
            if not win:
                return {"status": "not_found", "message": f"'{kw}'에 해당하는 열린 창을 찾지 못했습니다."}
            x, y, w, h = compute_slot_rect(monitors[m_idx], pos)
            _move_window_to_rect(win["hwnd"], x, y, w, h)
            return {
                "status": "success",
                "moved": win["title"],
                "monitor_index": m_idx,
                "position": pos,
                "message": f"'{win['title']}' 창을 {m_idx + 1}번 모니터({pos})로 배치했습니다.",
            }

        if action == "apply_preset":
            preset = str(kwargs.get("preset") or "coding").strip().lower()
            windows = list_visible_windows()
            used = set()
            arranged: List[str] = []

            if preset == "coding":
                ide = _find_window_by_keywords(windows, ("visual studio code", "vscode", "cursor", "pycharm", "antigravity"), used)
                browser = _find_window_by_keywords(windows, ("chrome", "edge", "whale", "firefox"), used)
                term = _find_window_by_keywords(windows, ("powershell", "windows terminal", "cmd", "터미널"), used)

                if len(monitors) >= 3:
                    slots = [(ide, monitors[0], "full"), (browser, monitors[1], "full"), (term, monitors[2], "full")]
                elif len(monitors) == 2:
                    slots = [(ide, monitors[0], "full"), (browser, monitors[1], "left"), (term, monitors[1], "right")]
                else:
                    slots = [(ide, primary_mon, "left"), (browser, primary_mon, "right")]

                for win, mon, pos in slots:
                    if win:
                        x, y, w, h = compute_slot_rect(mon, pos)
                        _move_window_to_rect(win["hwnd"], x, y, w, h)
                        used.add(win["hwnd"])
                        arranged.append(f"{win['title'][:30]} → 모니터{mon['index'] + 1}({pos})")

            elif preset == "study":
                browser = _find_window_by_keywords(windows, ("youtube", "chrome", "edge", "pdf"), used)
                notes = _find_window_by_keywords(windows, ("notion", "노션", "obsidian", "메모장", "notepad", "visual studio code"), used)
                if len(monitors) >= 2:
                    slots = [(browser, monitors[0], "full"), (notes, monitors[1], "full")]
                else:
                    slots = [(browser, primary_mon, "left"), (notes, primary_mon, "right")]
                for win, mon, pos in slots:
                    if win:
                        x, y, w, h = compute_slot_rect(mon, pos)
                        _move_window_to_rect(win["hwnd"], x, y, w, h)
                        used.add(win["hwnd"])
                        arranged.append(f"{win['title'][:30]} → 모니터{mon['index'] + 1}({pos})")

            elif preset == "split":
                active_wins = [w for w in windows if not w["is_minimized"]][:2]
                for win, pos in zip(active_wins, ("left", "right")):
                    x, y, w, h = compute_slot_rect(primary_mon, pos)
                    _move_window_to_rect(win["hwnd"], x, y, w, h)
                    arranged.append(f"{win['title'][:30]} → 주 모니터({pos})")

            elif preset == "focus":
                kw = str(kwargs.get("app_keyword") or "").strip().lower()
                win = _find_window_by_keywords(windows, (kw,), used) if kw else (windows[0] if windows else None)
                if win:
                    x, y, w, h = compute_slot_rect(primary_mon, "full")
                    _move_window_to_rect(win["hwnd"], x, y, w, h)
                    arranged.append(f"{win['title'][:30]} → 주 모니터(전체)")

            return {
                "status": "success" if arranged else "empty",
                "preset": preset,
                "arranged": arranged,
                "message": (
                    f"'{preset}' 모드 창 배치를 완료했습니다 ({len(arranged)}개 창 정렬):\n- " + "\n- ".join(arranged)
                    if arranged
                    else f"'{preset}' 모드에 해당하는 열린 앱 창을 찾지 못했습니다."
                ),
            }

        if action == "save_layout":
            name = str(kwargs.get("layout_name") or "").strip() or "기본_배치"
            windows = [w for w in list_visible_windows() if not w["is_minimized"]]
            layouts = _load_layouts(self.layouts_file)
            layouts[name] = {
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "windows": [
                    {
                        "title": w["title"],
                        "left": w["left"],
                        "top": w["top"],
                        "width": w["width"],
                        "height": w["height"],
                    }
                    for w in windows[:15]
                ],
            }
            _save_layouts(layouts, self.layouts_file)
            return {
                "status": "success",
                "layout_name": name,
                "saved_windows": len(layouts[name]["windows"]),
                "message": f"현재 열려 있는 {len(layouts[name]['windows'])}개 창의 위치를 '{name}' 레이아웃으로 저장했습니다.",
            }

        if action == "restore_layout":
            name = str(kwargs.get("layout_name") or "").strip()
            layouts = _load_layouts(self.layouts_file)
            if name not in layouts:
                return {"status": "not_found", "message": f"'{name}' 레이아웃을 찾지 못했습니다. 저장된 목록: {list(layouts.keys())}"}
            cur_wins = list_visible_windows()
            used = set()
            restored = 0
            for saved in layouts[name].get("windows", []):
                stitle = str(saved.get("title") or "").lower()
                # 제목 앞 15자 또는 전체 매칭
                key_part = stitle[:15]
                match = _find_window_by_keywords(cur_wins, (stitle, key_part), used)
                if match:
                    _move_window_to_rect(match["hwnd"], saved["left"], saved["top"], saved["width"], saved["height"])
                    used.add(match["hwnd"])
                    restored += 1
            return {
                "status": "success",
                "layout_name": name,
                "restored_count": restored,
                "message": f"'{name}' 레이아웃으로 {restored}개 창의 위치와 크기를 복원했습니다.",
            }

        if action == "list_layouts":
            layouts = _load_layouts(self.layouts_file)
            return {
                "status": "success",
                "count": len(layouts),
                "layouts": {k: {"saved_at": v.get("saved_at"), "window_count": len(v.get("windows", []))} for k, v in layouts.items()},
            }

        return {"status": "error", "message": f"지원하지 않는 창 레이아웃 작업입니다: {action}"}
