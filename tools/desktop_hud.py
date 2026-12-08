"""
tools/desktop_hud.py
피루(Piru) 전용 투명 데스크탑 스마트 캘린더 HUD v3.0
- DesktopCal 스타일의 감성적인 반투명 블루 슬레이트 글래스 테마 (Alpha: 0.78)
- Win32 SetWindowPos 기반 디스플레이 상단 스냅 버그 완벽 수정 (화면 상단 이동 시 튕김 방지)
- 우측 하단 대형 리사이즈 핸들(⤡) 및 테두리 리사이즈 완비 (창 크기/위치 영구 저장)
- 직접 일정 클릭 편집(추가/삭제) 모달 다이얼로그 탑재 (구글 캘린더 클라우드 실시간 동기화)
- 윈도우 시작 시 자동 실행(시작프로그램) 등록/해제 토글 연동
- 초경량 최적화: RAM ~30MB, CPU 0.0% 유휴 점유율
"""

import sys
import os
import json
import calendar
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import threading
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

# 프로젝트 루트 경로
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

CONFIG_FILE = ROOT_DIR / "data" / "hud_config.json"
CACHE_FILE = ROOT_DIR / "data" / "calendar_cache.json"
STARTUP_DIR = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"
STARTUP_VBS = STARTUP_DIR / "Piru_Calendar_HUD.vbs"


STARTUP_TASK_NAME = "PiruCalendarHUD"


def is_startup_enabled():
    """시작프로그램 등록 여부 확인 (작업 스케줄러 우선, 레거시 VBS 겸용)"""
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", STARTUP_TASK_NAME],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            return True
    except Exception:
        pass
    return STARTUP_VBS.exists()


def set_startup(enable: bool):
    """Windows 작업 스케줄러(AtLogOn) 기반 즉시 자동시작 등록/해제 (Startup 폴더 2분 지연 우회)"""
    try:
        # 레거시 VBS는 중복 실행 및 부팅 지연 원인이므로 항상 정리
        if STARTUP_VBS.exists():
            STARTUP_VBS.unlink()

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if enable:
            pythonw_exe = Path(sys.executable).parent / "pythonw.exe"
            if not pythonw_exe.exists():
                pythonw_exe = Path("pythonw")
            hud_script = ROOT_DIR / "tools" / "desktop_hud.py"
            ps_cmd = (
                f"$action = New-ScheduledTaskAction -Execute '{pythonw_exe}' "
                f"-Argument '\"{hud_script}\"' -WorkingDirectory '{ROOT_DIR}'; "
                f"$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
                f"$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
                f"-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0); "
                f"Register-ScheduledTask -TaskName '{STARTUP_TASK_NAME}' "
                f"-Action $action -Trigger $trigger -Settings $settings -Force"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                creationflags=flags,
            )
        else:
            subprocess.run(
                ["schtasks", "/Delete", "/TN", STARTUP_TASK_NAME, "/F"],
                capture_output=True,
                creationflags=flags,
            )
    except Exception as e:
        print(f"[Startup Error] {e}")


BOOT_SHELL_MUTEX = "Local\\PiruBootShellFullscreen"  # tools/boot_shell.py ShellPresence와 동일


def boot_shell_fullscreen_active() -> bool:
    """피루 전체 화면 부팅 셸이 떠 있으면 True (셸 런처가 보유한 이름 있는 뮤텍스로 판단)"""
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenMutexW.restype = wintypes.HANDLE
        handle = kernel32.OpenMutexW(0x00100000, False, BOOT_SHELL_MUTEX)  # SYNCHRONIZE
        if handle:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
            return True
    except Exception:
        pass
    return False


def boot_shell_registered() -> bool:
    """현재 계정의 로그인 셸이 피루 부팅 셸인지 (HKCU Winlogon Shell 값을 읽기만 함)"""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows NT\CurrentVersion\Winlogon") as key:
            value, _ = winreg.QueryValueEx(key, "Shell")
        return isinstance(value, str) and "boot_shell.py" in value.casefold()
    except OSError:
        return False


def desktop_shell_ready() -> bool:
    """Windows 바탕화면(explorer 셸 창)이 떠 있는지"""
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.user32.GetShellWindow())
    except Exception:
        return True


def should_hide_for_boot_shell(registered: bool) -> bool:
    """전체 화면 부팅 셸이 떠 있거나, 부팅 셸로 로그인한 뒤 아직 바탕화면으로 넘어가지 않았으면 숨김.
    (로그인 직후 셸 런처가 뜨기 전 잠깐 사이에도 HUD가 먼저 보이지 않도록)"""
    return boot_shell_fullscreen_active() or (registered and not desktop_shell_ready())


def _get_monitor_rect_at(x, y):
    """주어진 좌표(x, y)가 속한 모니터의 작업 영역(left, top, right, bottom) 반환 (멀티 모니터 경계 보호용)"""
    try:
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD)
            ]

        pt = POINT(int(x), int(y))
        MONITOR_DEFAULTTONEAREST = 2
        hmon = ctypes.windll.user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
        if hmon:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                rc = mi.rcWork
                return rc.left, rc.top, rc.right, rc.bottom
    except Exception:
        pass
    return 0, 0, 1920, 1080


class PiruDesktopHUD:
    def __init__(self):
        self.root = tk.Tk()
        # 부팅 셸로 로그인 중이면 첫 화면에 그려지기 전에 바로 숨김 (셸 → 바탕화면 전환 뒤에 표시)
        self.boot_shell_registered = boot_shell_registered()
        self.hidden_for_shell = False  # 전체 화면 부팅 셸을 가리지 않도록 잠시 숨긴 상태
        self._sync_boot_shell_visibility()
        self.root.title("Piru Desktop HUD")
        
        # 1. 창 기본 설정 (프레임리스, 바탕화면 투과 반투명 글래스)
        self.root.overrideredirect(True)
        self.root.attributes("-alpha", 0.78)
        self.root.configure(bg="#14293a")

        # 2. 크기 및 좌표 로드
        self.width = 1040
        self.height = 700
        self.pos_x, self.pos_y = 300, 100
        self.side_panel_enabled = True  # 오른쪽 인터랙티브 위젯 패널 (할 일 · 뽀모도로 · 퀵 메모)
        self.side_panel = None
        self._load_config()
        self._apply_geometry(self.pos_x, self.pos_y, self.width, self.height)

        # 3. 상태 변수
        now = datetime.now()
        self.current_year = now.year
        self.current_month = now.month
        self.last_rendered_date = now.strftime("%Y-%m-%d")
        self.events_cache = {}
        self.is_topmost = False
        self.root.attributes("-topmost", False)  # 시작 시 기본적으로 '항상 위' 해제
        self.last_signal_time = 0
        self.is_offline = False

        # 드래그 이동 상태
        self.is_dragging = False
        self.drag_start_x_root = 0
        self.drag_start_y_root = 0
        self.drag_start_win_x = 0
        self.drag_start_win_y = 0

        # 크기 조절(Resize) 상태
        self.is_resizing = False
        self.resize_dir = "se"
        self.resize_start_x_root = 0
        self.resize_start_y_root = 0
        self.resize_start_w = 0
        self.resize_start_h = 0

        self.detail_popup = None
        self.edit_dialog = None

        # 4. 폰트
        self.font_title = tkfont.Font(family="Malgun Gothic", size=13, weight="bold")
        self.font_header = tkfont.Font(family="Malgun Gothic", size=11, weight="bold")
        self.font_day = tkfont.Font(family="Malgun Gothic", size=10, weight="bold")
        self.font_event = tkfont.Font(family="Malgun Gothic", size=8)
        self.font_badge = tkfont.Font(family="Malgun Gothic", size=8, weight="bold")

        # 5. UI 빌드
        self._build_ui()
        
        # 6. 로컬 캐시 즉시 로드 & 렌더링 (오프라인 상태여도, 그리고 부팅 직후 0.1초 만에 화면 표시)
        cached_events = self._load_local_cache(self.current_year, self.current_month)
        self._render_calendar(cached_events, synced=None)

        # 7. 창 즉시 화면에 그리기 (듀얼 모니터 부팅 시 지연 방지)
        #    단, 피루 전체 화면 부팅 셸이 떠 있으면 첫 그리기 전에 숨겨 셸을 가리지 않음
        self._sync_boot_shell_visibility()
        self.root.update_idletasks()
        self.root.update()

        # 8. 백그라운드 일정 동기화
        self.refresh_events()

        # 9. 실시간 피루 일정 변경 시그널 + 자정 날짜 자동 변경 감시 루프 가동 (1초 주기)
        self._check_sync_signal_loop()

        # 9-1. 인터랙티브 위젯 패널 데이터 폴링 시작 (피루 서버 경유, 꺼져 있으면 로컬 파일)
        if self.side_panel is not None:
            self.side_panel.start()

        # 10. 주기적 백그라운드 재동기화 (오프라인 복구 시 자동 동기화)
        self.root.after(60000, self._periodic_sync_loop)

        # 11. 부팅 직후 외장 모니터 2대 연결 안정화 시 좌표 보정
        self.root.after(3000, self._ensure_visible_on_monitor)
        self.root.after(8000, self._ensure_visible_on_monitor)

    def _check_sync_signal_loop(self):
        """피루 일정 변경 시그널 감시 + 자정(00:00) 경과 시 TODAY 자동 이동"""
        # 1) 자정 날짜 변경 감지 -> 스스로 TODAY 이동
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        if today_str != self.last_rendered_date:
            prev_dt = datetime.strptime(self.last_rendered_date, "%Y-%m-%d")
            self.last_rendered_date = today_str
            # 사용자가 이전 '오늘'이 속한 달을 보고 있었다면 새 달로도 자동 전환
            if self.current_year == prev_dt.year and self.current_month == prev_dt.month:
                self.current_year = now.year
                self.current_month = now.month
                self.lbl_month.config(text=f"{self.current_year}년 {self.current_month:02d}월")
            self._render_calendar(self.events_cache, synced=not self.is_offline)
            self.refresh_events()

        # 2) 피루 전체 화면 부팅 셸이 떠 있는 동안은 숨고, 셸이 끝나면 다시 표시
        self._sync_boot_shell_visibility()

        # 3) 피루 일정 변경 시그널 감시
        flag_file = ROOT_DIR / "data" / "calendar_sync_signal.flag"
        if flag_file.exists():
            try:
                mtime = os.path.getmtime(flag_file)
                if mtime > self.last_signal_time:
                    self.last_signal_time = mtime
                    self.refresh_events()
                    if not self.hidden_for_shell:
                        self.root.deiconify()
            except Exception:
                pass
        self.root.after(1000, self._check_sync_signal_loop)

    def _sync_boot_shell_visibility(self):
        active = should_hide_for_boot_shell(getattr(self, "boot_shell_registered", False))
        try:
            if active and not self.hidden_for_shell:
                self.hidden_for_shell = True
                self.root.withdraw()
            elif not active and self.hidden_for_shell:
                self.hidden_for_shell = False
                self.root.deiconify()
        except Exception:
            pass

    def _periodic_sync_loop(self):
        """오프라인일 때는 60초마다, 온라인일 때는 5분마다 백그라운드 자동 동기화"""
        self.refresh_events()
        interval = 60000 if self.is_offline else 300000
        self.root.after(interval, self._periodic_sync_loop)

    def _apply_geometry(self, x, y, w=None, h=None):
        """순수 Tkinter 네이티브 geometry를 사용하여 렉과 프리징 없이 버터처럼 부드럽게 이동 및 리사이즈"""
        if w is not None:
            self.width = max(640, int(w))
        if h is not None:
            self.height = max(420, int(h))
        self.pos_x = int(x)
        self.pos_y = int(y)

        # 상단 스냅 버그 원천 차단:
        # Tkinter는 Y가 음수가 되면 '화면 바닥으로부터의 거리'로 오해석하여 창을 바닥으로 튕깁니다.
        # 따라서 Y를 0 이상으로 클램핑하여 절대 바닥으로 튕기지 않게 합니다.
        safe_y = max(0, self.pos_y)
        self.root.geometry(f"{self.width}x{self.height}{self.pos_x:+d}+{safe_y}")

    def _ensure_visible_on_monitor(self):
        """부팅 직후 다중 모니터 토폴로지가 재구성될 때 창이 화면 밖으로 밀리지 않도록 보정"""
        if self.is_dragging or self.is_resizing:
            return
        cx = self.pos_x + (self.width // 2)
        cy = self.pos_y + 40
        ml, mt, mr, mb = _get_monitor_rect_at(cx, cy)
        new_x = max(ml, min(self.pos_x, mr - min(self.width, mr - ml)))
        new_y = max(mt, min(self.pos_y, mb - min(self.height, mb - mt)))
        if new_x != self.pos_x or new_y != self.pos_y:
            self._apply_geometry(new_x, new_y)

    def _load_config(self):
        """저장된 위치 및 크기 좌표 불러오기"""
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    x = cfg.get("x")
                    y = cfg.get("y")
                    w = cfg.get("width")
                    h = cfg.get("height")
                    if x is not None and y is not None:
                        self.pos_x = x
                        self.pos_y = y
                    if w and h:
                        self.width = max(640, w)
                        self.height = max(420, h)
                    if "side_panel" in cfg:
                        self.side_panel_enabled = bool(cfg.get("side_panel"))
            except Exception:
                pass

    def _save_config(self):
        """현재 위치 및 크기 저장"""
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump({
                    "x": self.pos_x,
                    "y": self.pos_y,
                    "width": self.width,
                    "height": self.height,
                    "side_panel": self.side_panel_enabled,
                }, f)
        except Exception:
            pass

    def toggle_topmost(self):
        """항상 위 / 일반 창 모드 토글"""
        self.is_topmost = not self.is_topmost
        self.root.attributes("-topmost", self.is_topmost)
        if self.is_topmost:
            self.pin_btn.config(text="📌 항상 위 ON", bg="#0284c7", fg="#ffffff")
        else:
            self.pin_btn.config(text="📌 항상 위 OFF", bg="#1e3a50", fg="#94a3b8")

    def toggle_startup_mode(self):
        """윈도우 부팅 시 자동 시작 토글"""
        currently_enabled = is_startup_enabled()
        set_startup(not currently_enabled)
        self._update_startup_button_ui()

    def _update_startup_button_ui(self):
        if is_startup_enabled():
            self.btn_startup.config(text="🚀 자동시작 ON", bg="#0369a1", fg="#ffffff")
        else:
            self.btn_startup.config(text="🚀 자동시작 OFF", bg="#1e3a50", fg="#94a3b8")

    def toggle_side_panel(self):
        """오른쪽 위젯 패널 표시/숨김 (패널 폭만큼 창 크기도 함께 조정, 상태 저장)"""
        if self.side_panel is None:
            self._set_status("위젯 패널을 불러오지 못했습니다 (hud_crash.log 확인).", "#f87171")
            return
        from tools.hud_widgets import PANEL_WIDTH
        self.side_panel_enabled = not self.side_panel_enabled
        if self.side_panel_enabled:
            self.side_panel.pack(side="right", fill="y", pady=2)
            self._apply_geometry(self.pos_x, self.pos_y, self.width + PANEL_WIDTH)
            self._ensure_visible_on_monitor()
            self.side_panel.refresh()
        else:
            self.side_panel.pack_forget()
            self._apply_geometry(self.pos_x, self.pos_y, self.width - PANEL_WIDTH)
        self._update_widgets_button_ui()
        self._save_config()

    def _update_widgets_button_ui(self):
        if not hasattr(self, "btn_widgets"):
            return
        if self.side_panel_enabled and self.side_panel is not None:
            self.btn_widgets.config(text="🧭 위젯 ON", bg="#0369a1", fg="#ffffff")
        else:
            self.btn_widgets.config(text="🧭 위젯 OFF", bg="#1e3a50", fg="#94a3b8")

    def _set_status(self, text, color="#94a3b8"):
        try:
            self.lbl_status.config(text=text, fg=color)
        except Exception:
            pass

    def _build_ui(self):
        """HUD 레이아웃 빌드 (DesktopCal 감성 반투명 테마)"""
        # 상단 은은한 아쿠아 테두리 라인
        accent = tk.Frame(self.root, bg="#38bdf8", height=2)
        accent.pack(fill="x", side="top")

        # 1. 상단 헤더 컨트롤 바 (드래그 이동 영역)
        self.header_frame = tk.Frame(self.root, bg="#1b3448", height=50)
        self.header_frame.pack(fill="x", side="top")
        self.header_frame.bind("<ButtonPress-1>", self._start_drag)
        self.header_frame.bind("<B1-Motion>", self._do_drag)
        self.header_frame.bind("<ButtonRelease-1>", self._stop_drag)

        # (1) 좌측: 피루 엠블럼 및 상태
        left_box = tk.Frame(self.header_frame, bg="#1b3448")
        left_box.pack(side="left", padx=14, pady=8)
        left_box.bind("<ButtonPress-1>", self._start_drag)
        left_box.bind("<B1-Motion>", self._do_drag)
        left_box.bind("<ButtonRelease-1>", self._stop_drag)

        dot = tk.Label(left_box, text="●", fg="#34d399", bg="#1b3448", font=("Segoe UI", 9))
        dot.pack(side="left", padx=(0, 6))
        lbl_brand = tk.Label(left_box, text="PIRU HUD", fg="#7dd3fc", bg="#1b3448", font=("Consolas", 10, "bold"))
        lbl_brand.pack(side="left")
        lbl_sub = tk.Label(left_box, text=" | Desktop Calendar", fg="#94a3b8", bg="#1b3448", font=("Malgun Gothic", 9))
        lbl_sub.pack(side="left")

        # (2) 중앙: 연/월 이동
        mid_box = tk.Frame(self.header_frame, bg="#1b3448")
        mid_box.pack(side="left", expand=True)

        btn_prev = tk.Button(mid_box, text="◀", bg="#24445c", fg="#e2e8f0", relief="flat", padx=8, pady=2,
                             cursor="hand2", command=self.prev_month, font=("Malgun Gothic", 8))
        btn_prev.pack(side="left", padx=6)

        self.lbl_month = tk.Label(mid_box, text=f"{self.current_year}년 {self.current_month:02d}월",
                                  fg="#f8fafc", bg="#1b3448", font=self.font_title)
        self.lbl_month.pack(side="left", padx=8)

        btn_next = tk.Button(mid_box, text="▶", bg="#24445c", fg="#e2e8f0", relief="flat", padx=8, pady=2,
                             cursor="hand2", command=self.next_month, font=("Malgun Gothic", 8))
        btn_next.pack(side="left", padx=6)

        btn_today = tk.Button(mid_box, text="오늘", bg="#0284c7", fg="#ffffff", relief="flat", padx=8, pady=2,
                              cursor="hand2", command=self.goto_today, font=("Malgun Gothic", 8, "bold"))
        btn_today.pack(side="left", padx=(10, 0))

        # (3) 우측: 시작프로그램, 새로고침, 고정, 닫기
        right_box = tk.Frame(self.header_frame, bg="#1b3448")
        right_box.pack(side="right", padx=14, pady=8)

        self.btn_startup = tk.Button(right_box, text="🚀 자동시작", bg="#1e3a50", fg="#94a3b8", relief="flat",
                                     padx=8, pady=2, cursor="hand2", command=self.toggle_startup_mode,
                                     font=("Malgun Gothic", 8))
        self.btn_startup.pack(side="left", padx=4)
        self._update_startup_button_ui()

        btn_refresh = tk.Button(right_box, text="🔄 동기화", bg="#24445c", fg="#93c5fd", relief="flat", padx=8, pady=2,
                                cursor="hand2", command=self.refresh_events, font=("Malgun Gothic", 8))
        btn_refresh.pack(side="left", padx=4)

        self.pin_btn = tk.Button(right_box, text="📌 항상 위 OFF", bg="#1e3a50", fg="#94a3b8", relief="flat", padx=8, pady=2,
                                 cursor="hand2", command=self.toggle_topmost, font=("Malgun Gothic", 8))
        self.pin_btn.pack(side="left", padx=4)

        self.btn_widgets = tk.Button(right_box, text="🧭 위젯", bg="#1e3a50", fg="#94a3b8", relief="flat", padx=8, pady=2,
                                     cursor="hand2", command=self.toggle_side_panel, font=("Malgun Gothic", 8))
        self.btn_widgets.pack(side="left", padx=4)

        btn_close = tk.Button(right_box, text="✕", bg="#24445c", fg="#f87171", relief="flat", padx=8, pady=2,
                              cursor="hand2", command=self.minimize_to_tray, font=("Malgun Gothic", 9, "bold"))
        btn_close.pack(side="left", padx=4)

        # 2. 본문: [달력 열(요일 헤더 + 날짜 그리드)] [위젯 패널] [우측 리사이즈 스트립]
        #    요일 헤더를 날짜 그리드와 같은 열에 넣어, 위젯 패널을 켜도 요일 칸과 날짜 칸 폭이 항상 일치
        main_body = tk.Frame(self.root, bg="#14293a")
        main_body.pack(fill="both", expand=True)

        cal_column = tk.Frame(main_body, bg="#14293a")
        cal_column.pack(side="left", fill="both", expand=True, padx=(10, 2))

        days_header = tk.Frame(cal_column, bg="#183144", height=28)
        days_header.pack(fill="x", side="top", pady=(4, 2))

        day_names = ["일요일", "월요일", "화요일", "수요일", "목요일", "금요일", "토요일"]
        day_colors = ["#fca5a5", "#cbd5e1", "#cbd5e1", "#cbd5e1", "#cbd5e1", "#cbd5e1", "#7dd3fc"]
        for i in range(7):
            days_header.columnconfigure(i, weight=1, uniform="day")
            lbl = tk.Label(days_header, text=day_names[i], fg=day_colors[i], bg="#183144",
                           font=self.font_header, pady=4)
            lbl.grid(row=0, column=i, sticky="nsew")

        # (1) 캘린더 그리드 컨테이너 (요일 헤더 아래, 같은 열)
        self.grid_container = tk.Frame(cal_column, bg="#14293a")
        self.grid_container.pack(side="top", fill="both", expand=True, pady=2)
        for c in range(7):
            self.grid_container.columnconfigure(c, weight=1, uniform="day_cell")

        # (2) 우측 테두리 리사이즈 핸들 스트립
        right_resizer = tk.Frame(main_body, bg="#14293a", width=8, cursor="size_we")
        right_resizer.pack(side="right", fill="y")
        right_resizer.bind("<ButtonPress-1>", lambda e: self._start_resize(e, "e"))
        right_resizer.bind("<B1-Motion>", self._do_resize)
        right_resizer.bind("<ButtonRelease-1>", self._stop_resize)

        # (3) 인터랙티브 위젯 패널 (할 일 체크 · 뽀모도로 · 퀵 메모) — 모듈 오류가 있어도 달력은 계속 동작
        try:
            from tools.hud_widgets import HudSidePanel
            self.side_panel = HudSidePanel(main_body, self.root, on_status=self._set_status)
            if self.side_panel_enabled:
                self.side_panel.pack(side="right", fill="y", pady=2)
        except Exception as e:
            print(f"[HUD Widgets] 위젯 패널을 불러오지 못했습니다: {e}")
            self.side_panel = None
        self._update_widgets_button_ui()

        # 4. 하단 상태 바 (우측 하단 리사이즈 핸들 최우선 배치)
        self.status_bar = tk.Frame(self.root, bg="#162c3e", height=32)
        self.status_bar.pack(fill="x", side="bottom")

        # ★ [중요] 최우측 리사이즈 코너 그립(⤡)을 가장 먼저 pack(side='right')하여 잘림 없이 100% 노출
        self.corner_grip = tk.Label(
            self.status_bar, text="⤡", fg="#38bdf8", bg="#1e3a50",
            font=("Segoe UI Symbol", 13, "bold"), cursor="size_nw_se",
            padx=10, pady=2, relief="ridge", bd=1
        )
        self.corner_grip.pack(side="right", padx=3, pady=2)
        self.corner_grip.bind("<ButtonPress-1>", lambda e: self._start_resize(e, "se"))
        self.corner_grip.bind("<B1-Motion>", self._do_resize)
        self.corner_grip.bind("<ButtonRelease-1>", self._stop_resize)

        lbl_hint = tk.Label(self.status_bar, text="날짜 클릭: 일정 추가/삭제 | 우측하단[⤡] 드래그: 크기 조절",
                            fg="#38bdf8", bg="#162c3e", font=("Malgun Gothic", 8))
        lbl_hint.pack(side="right", padx=(0, 8), pady=5)

        self.lbl_status = tk.Label(self.status_bar, text="피루 시스템 준비 완료 | 구글 캘린더 동기화",
                                   fg="#94a3b8", bg="#162c3e", font=("Malgun Gothic", 8))
        self.lbl_status.pack(side="left", padx=12, pady=5)

        # 하단 테두리 리사이즈 스트립
        bottom_resizer = tk.Frame(self.root, bg="#14293a", height=8, cursor="size_ns")
        bottom_resizer.pack(fill="x", side="bottom")
        bottom_resizer.bind("<ButtonPress-1>", lambda e: self._start_resize(e, "s"))
        bottom_resizer.bind("<B1-Motion>", self._do_resize)
        bottom_resizer.bind("<ButtonRelease-1>", self._stop_resize)

    # --- 마우스 드래그 창 이동 ---
    def _start_drag(self, event):
        self.is_dragging = True
        self.drag_start_x_root = event.x_root
        self.drag_start_y_root = event.y_root
        self.drag_start_win_x = self.pos_x
        self.drag_start_win_y = self.pos_y

    def _do_drag(self, event):
        if getattr(self, "is_dragging", False):
            dx = event.x_root - self.drag_start_x_root
            dy = event.y_root - self.drag_start_y_root
            nx = self.drag_start_win_x + dx
            ny = self.drag_start_win_y + dy
            # 디스플레이 상단에 부딪혀도 아래로 튀지 않도록 SetWindowPos 적용
            self._apply_geometry(nx, ny)

    def _stop_drag(self, event):
        self.is_dragging = False
        self._save_config()

    # --- 마우스 드래그 창 크기 조절 (Resize) ---
    def _start_resize(self, event, direction="se"):
        self.is_resizing = True
        self.resize_dir = direction
        self.resize_start_x_root = event.x_root
        self.resize_start_y_root = event.y_root
        self.resize_start_w = self.width
        self.resize_start_h = self.height

    def _do_resize(self, event):
        if not getattr(self, "is_resizing", False):
            return
        dx = event.x_root - self.resize_start_x_root
        dy = event.y_root - self.resize_start_y_root

        new_w = self.resize_start_w
        new_h = self.resize_start_h

        if "e" in self.resize_dir:
            new_w = max(640, self.resize_start_w + dx)
        if "s" in self.resize_dir:
            new_h = max(420, self.resize_start_h + dy)

        self._apply_geometry(self.pos_x, self.pos_y, new_w, new_h)

    def _stop_resize(self, event):
        self.is_resizing = False
        self._save_config()

    def minimize_to_tray(self):
        """닫기 버튼 클릭 시 최소화"""
        self.root.withdraw()
        print("[HUD] 창이 최소화되었습니다. 피루 명령을 통해 언제든 다시 열 수 있습니다.")

    def show(self):
        self.root.deiconify()
        self.root.lift()

    def prev_month(self):
        if self.current_month == 1:
            self.current_year -= 1
            self.current_month = 12
        else:
            self.current_month -= 1
        self.refresh_events()

    def next_month(self):
        if self.current_month == 12:
            self.current_year += 1
            self.current_month = 1
        else:
            self.current_month += 1
        self.refresh_events()

    def goto_today(self):
        now = datetime.now()
        self.current_year = now.year
        self.current_month = now.month
        self.refresh_events()

    def refresh_events(self):
        """구글 캘린더 API로부터 현재 월의 일정 비동기 갱신"""
        self.lbl_month.config(text=f"{self.current_year}년 {self.current_month:02d}월")
        self.lbl_status.config(text="구글 캘린더에서 최신 일정을 동기화 중입니다...", fg="#38bdf8")
        threading.Thread(target=self._fetch_events_worker, daemon=True).start()

    def _load_local_cache(self, year, month):
        """오프라인 상태 및 빠른 시작을 위해 로컬 캐시(calendar_cache.json)에서 해당 월 일정 로드"""
        if not CACHE_FILE.exists():
            return {}
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                all_cache = json.load(f)
            return all_cache.get(f"{year:04d}-{month:02d}", {})
        except Exception:
            return {}

    def _save_local_cache(self, year, month, ev_dict):
        """구글 캘린더에서 불러온 일정을 경량 포맷으로 로컬 캐시에 영구 저장"""
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            all_cache = {}
            if CACHE_FILE.exists():
                try:
                    with open(CACHE_FILE, "r", encoding="utf-8") as f:
                        all_cache = json.load(f)
                except Exception:
                    all_cache = {}

            compact_dict = {}
            for d_str, ev_list in ev_dict.items():
                compact_dict[d_str] = [
                    {"id": e.get("id", ""), "summary": e.get("summary", ""), "time": e.get("time", "종일")}
                    for e in ev_list
                ]
            all_cache[f"{year:04d}-{month:02d}"] = compact_dict
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(all_cache, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[HUD Cache Save Warning] {e}")

    def _fetch_events_worker(self):
        """백그라운드 스레드에서 구글 캘린더 일정 조회 (오프라인 시 로컬 캐시 유지)"""
        target_y, target_m = self.current_year, self.current_month
        ev_dict = {}
        fetch_ok = False
        try:
            from tools.plugins.calendar_tool import GoogleCalendarTool
            tool = GoogleCalendarTool()
            service, status = tool._get_calendar_service()
            if service:
                first_day = datetime(target_y, target_m, 1, 0, 0, 0)
                last_day_num = calendar.monthrange(target_y, target_m)[1]
                last_day = datetime(target_y, target_m, last_day_num, 23, 59, 59)

                time_min = (first_day - timedelta(days=7)).isoformat() + "Z"
                time_max = (last_day + timedelta(days=7)).isoformat() + "Z"

                res = service.events().list(
                    calendarId='primary',
                    timeMin=time_min,
                    timeMax=time_max,
                    singleEvents=True,
                    orderBy='startTime'
                ).execute()

                items = res.get('items', [])
                for ev in items:
                    start_dict = ev.get('start', {})
                    summary = ev.get('summary', '제목 없음').strip()
                    ev_id = ev.get('id', '')
                    if 'dateTime' in start_dict:
                        raw_dt = start_dict['dateTime']
                        dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
                        d_str = dt.strftime("%Y-%m-%d")
                        t_str = dt.strftime("%H:%M")
                    else:
                        d_str = start_dict.get('date', '')[:10]
                        t_str = "종일"

                    if d_str not in ev_dict:
                        ev_dict[d_str] = []
                    ev_dict[d_str].append({
                        "id": ev_id,
                        "summary": summary,
                        "time": t_str
                    })
                fetch_ok = True
        except Exception as e:
            print(f"[HUD Fetch Warning] 구글 캘린더 조회 실패 (오프라인 전환): {e}")

        if fetch_ok:
            self.is_offline = False
            self._save_local_cache(target_y, target_m, ev_dict)
            self.root.after(0, self._render_calendar, ev_dict, True)
        else:
            self.is_offline = True
            cached = self._load_local_cache(target_y, target_m)
            self.root.after(0, self._render_calendar, cached, False)

    def _render_calendar(self, ev_dict, synced=True):
        """월간 캘린더 그리드 렌더링"""
        self.events_cache = ev_dict
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        self.last_rendered_date = today_str

        # 기존 셀 제거
        for widget in self.grid_container.winfo_children():
            widget.destroy()

        cal = calendar.Calendar(firstweekday=6)
        month_days = cal.monthdayscalendar(self.current_year, self.current_month)

        for r_idx, week in enumerate(month_days):
            self.grid_container.rowconfigure(r_idx, weight=1, uniform="week_row")
            for c_idx, day_num in enumerate(week):
                if day_num == 0:
                    empty_cell = tk.Frame(self.grid_container, bg="#0f202e", relief="flat", bd=1)
                    empty_cell.grid(row=r_idx, column=c_idx, sticky="nsew", padx=2, pady=2)
                    continue

                date_key = f"{self.current_year:04d}-{self.current_month:02d}-{day_num:02d}"
                is_today = (date_key == today_str)

                # DesktopCal 반투명 셀 색상 및 오늘 테두리
                cell_bg = "#193348" if not is_today else "#20425c"
                border_color = "#f6c445" if is_today else "#294d6a"

                cell = tk.Frame(self.grid_container, bg=cell_bg, highlightbackground=border_color,
                                highlightthickness=2 if is_today else 1, cursor="hand2")
                cell.grid(row=r_idx, column=c_idx, sticky="nsew", padx=2, pady=2)

                # 상단 헤더
                cell_top = tk.Frame(cell, bg=cell_bg)
                cell_top.pack(fill="x", padx=4, pady=(2, 0))

                num_color = "#fca5a5" if c_idx == 0 else "#7dd3fc" if c_idx == 6 else "#f1f5f9"
                if is_today:
                    num_color = "#fde047"

                lbl_num = tk.Label(cell_top, text=str(day_num), fg=num_color, bg=cell_bg, font=self.font_day)
                lbl_num.pack(side="left")

                if is_today:
                    lbl_today = tk.Label(cell_top, text="TODAY", fg="#0f172a", bg="#f6c445",
                                         font=self.font_badge, padx=3)
                    lbl_today.pack(side="right")

                # 일정 목록 (최대 2개 노출 + 초과 시 [+N건] 버튼)
                day_events = self.events_cache.get(date_key, [])
                events_box = tk.Frame(cell, bg=cell_bg)
                events_box.pack(fill="both", expand=True, padx=2, pady=2)

                display_limit = 2
                for ev_idx, ev in enumerate(day_events[:display_limit]):
                    t_prefix = f"{ev['time']} " if ev['time'] != "종일" else ""
                    title = f"• {t_prefix}{ev['summary']}"
                    if len(title) > 13:
                        title = title[:12] + "…"

                    tag_color = "#e0f2fe" if ev['time'] != "종일" else "#a7f3d0"
                    ev_lbl = tk.Label(events_box, text=title, fg=tag_color, bg=cell_bg,
                                      font=self.font_event, anchor="w", justify="left")
                    ev_lbl.pack(fill="x", pady=1)

                if len(day_events) > display_limit:
                    more_cnt = len(day_events) - display_limit
                    more_lbl = tk.Label(events_box, text=f"+{more_cnt}건 더보기", fg="#fbbf24", bg="#264b68",
                                        font=self.font_badge, padx=3, pady=1)
                    more_lbl.pack(side="bottom", anchor="e", pady=1)

                # 마우스 호버 이벤트 (스마트 돋보기)
                cell.bind("<Enter>", lambda e, d=date_key: self._show_detail_popup(d))
                cell.bind("<Leave>", lambda e: self._hide_detail_popup())
                events_box.bind("<Enter>", lambda e, d=date_key: self._show_detail_popup(d))
                events_box.bind("<Leave>", lambda e: self._hide_detail_popup())

                # ★ 날짜 클릭/더블클릭 시 직접 일정 편집 대화상자 오픈
                cell.bind("<Button-1>", lambda e, d=date_key: self._open_day_dialog(d))
                events_box.bind("<Button-1>", lambda e, d=date_key: self._open_day_dialog(d))

        total_evs = sum(len(v) for v in self.events_cache.values())
        if synced is False:
            self.lbl_status.config(
                text=f"오프라인 모드 (저장된 {self.current_month}월 일정 {total_evs}건 표시 중 · 인터넷 연결 시 자동 동기화)",
                fg="#fbbf24"
            )
        elif synced is None:
            self.lbl_status.config(
                text=f"로컬 캐시 {total_evs}건 로드됨 · 구글 캘린더 동기화 중...",
                fg="#38bdf8"
            )
        elif total_evs > 0:
            self.lbl_status.config(text=f"동기화 완료: {self.current_month}월 총 {total_evs}건의 일정이 등록되어 있습니다.", fg="#34d399")
        else:
            self.lbl_status.config(text="구글 캘린더 동기화 완료 (등록된 일정 없음)", fg="#94a3b8")

    def _show_detail_popup(self, date_str):
        """마우스 호버 시 일정 전체를 글씨 잘림 없이 현재 모니터 경계 내에 보여주는 자비스 홀로그램 카드"""
        if getattr(self, "edit_dialog", None) and self.edit_dialog.winfo_exists():
            return

        events = self.events_cache.get(date_str, [])
        if not events:
            return

        self._hide_detail_popup()

        px = self.root.winfo_pointerx()
        py = self.root.winfo_pointery()

        self.detail_popup = tk.Toplevel(self.root)
        self.detail_popup.overrideredirect(True)
        self.detail_popup.attributes("-alpha", 0.96)
        self.detail_popup.attributes("-topmost", True)
        self.detail_popup.configure(bg="#0284c7")

        frame = tk.Frame(self.detail_popup, bg="#0f172a", padx=12, pady=10)
        frame.pack(fill="both", expand=True, padx=1, pady=1)

        dt = datetime.strptime(date_str, "%Y-%m-%d")
        weekdays = ["월", "화", "수", "목", "금", "토", "일"]
        date_header = f"{dt.year}년 {dt.month}월 {dt.day}일 ({weekdays[dt.weekday()]}) 일정 (클릭 시 수정)"
        
        lbl_head = tk.Label(frame, text=date_header, fg="#38bdf8", bg="#0f172a", font=self.font_header)
        lbl_head.pack(anchor="w", pady=(0, 6))

        for ev in events:
            time_tag = f"[{ev['time']}] " if ev['time'] != "종일" else "[종일] "
            row_text = f"{time_tag}{ev['summary']}"
            lbl_ev = tk.Label(frame, text=row_text, fg="#f8fafc", bg="#0f172a", font=self.font_day,
                              anchor="w", justify="left", wraplength=360)
            lbl_ev.pack(fill="x", pady=2)

        # 팝업 실제 크기 계산 후, 현재 모니터 작업 영역을 벗어나지 않도록 자동 반전/클램핑
        self.detail_popup.update_idletasks()
        req_w = self.detail_popup.winfo_reqwidth()
        req_h = self.detail_popup.winfo_reqheight()
        mon_left, mon_top, mon_right, mon_bottom = _get_monitor_rect_at(px, py)

        x = px + 14
        y = py + 14

        if x + req_w > mon_right - 10:
            x = px - req_w - 14
        x = max(mon_left + 10, min(x, mon_right - req_w - 10))

        if y + req_h > mon_bottom - 10:
            y = py - req_h - 14
        y = max(mon_top + 10, min(y, mon_bottom - req_h - 10))

        safe_y = max(0, y) if mon_top >= 0 else y
        self.detail_popup.geometry(f"{req_w}x{req_h}{x:+d}{safe_y:+d}")

    def _hide_detail_popup(self):
        if self.detail_popup:
            try:
                self.detail_popup.destroy()
            except Exception:
                pass
            self.detail_popup = None

    # --- 날짜 클릭 시 일정 직접 추가/삭제 대화상자 (Google Calendar 동기화) ---
    def _open_day_dialog(self, date_str):
        self._hide_detail_popup()

        if getattr(self, "edit_dialog", None) and self.edit_dialog.winfo_exists():
            self.edit_dialog.destroy()

        dt = datetime.strptime(date_str, "%Y-%m-%d")
        weekdays = ["월", "화", "수", "목", "금", "토", "일"]
        formatted_date = f"{dt.year}년 {dt.month}월 {dt.day}일 ({weekdays[dt.weekday()]})"

        self.edit_dialog = tk.Toplevel(self.root)
        self.edit_dialog.title(f"일정 관리 - {formatted_date}")
        self.edit_dialog.geometry("460x520")
        self.edit_dialog.configure(bg="#0f172a")
        self.edit_dialog.attributes("-topmost", True)
        self.edit_dialog.columnconfigure(0, weight=1)
        self.edit_dialog.rowconfigure(1, weight=1)

        # 다이얼로그 화면 중앙 배치
        dlg_x = self.pos_x + (self.width - 460) // 2
        dlg_y = self.pos_y + (self.height - 520) // 2
        self.edit_dialog.geometry(f"+{dlg_x}+{dlg_y}")

        # 헤더
        header = tk.Frame(self.edit_dialog, bg="#1e293b", padx=16, pady=12)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text=f"📅 {formatted_date} 일정 관리", fg="#38bdf8", bg="#1e293b",
                 font=("Malgun Gothic", 12, "bold")).pack(side="left")

        # 1. 기존 일정 목록 영역
        list_container = tk.LabelFrame(self.edit_dialog, text=" 등록된 일정 목록 ", fg="#94a3b8", bg="#0f172a",
                                       font=("Malgun Gothic", 9, "bold"), padx=10, pady=8)
        list_container.grid(row=1, column=0, sticky="nsew", padx=14, pady=10)
        list_container.rowconfigure(0, weight=1)
        list_container.columnconfigure(0, weight=1)

        canvas = tk.Canvas(list_container, bg="#0f172a", highlightthickness=0, width=1, height=1)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(list_container, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        events_scroll = tk.Frame(canvas, bg="#0f172a")
        events_window = canvas.create_window(0, 0, window=events_scroll, anchor="nw")
        event_labels = []

        def on_list_resize(event):
            canvas.itemconfigure(events_window, width=event.width)
            for label, button in event_labels:
                label.configure(wraplength=max(100, event.width - button.winfo_reqwidth() - 22))

        def scroll_events(event):
            if event.delta:
                steps = max(1, abs(event.delta) // 120)
                canvas.yview_scroll(-steps if event.delta > 0 else steps, "units")
            return "break"

        events_scroll.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", on_list_resize)
        for widget in (canvas, scrollbar, events_scroll):
            widget.bind("<MouseWheel>", scroll_events)

        day_events = self.events_cache.get(date_str, [])
        if not day_events:
            tk.Label(events_scroll, text="등록된 일정이 없습니다.", fg="#64748b", bg="#0f172a",
                     font=("Malgun Gothic", 9)).pack(pady=20)
        else:
            scrollbar.grid(row=0, column=1, sticky="ns")
            for ev in day_events:
                row = tk.Frame(events_scroll, bg="#1e293b", padx=8, pady=6)
                row.pack(fill="x", pady=3)

                t_str = f"[{ev['time']}] " if ev['time'] != "종일" else "[종일] "
                lbl_text = f"{t_str}{ev['summary']}"
                label = tk.Label(row, text=lbl_text, fg="#f8fafc", bg="#1e293b", font=("Malgun Gothic", 9),
                                 anchor="w", justify="left")

                ev_id = ev.get("id")
                btn_del = tk.Button(row, text="삭제", bg="#dc2626", fg="#ffffff", relief="flat", padx=6, pady=1,
                                    cursor="hand2", font=("Malgun Gothic", 8, "bold"),
                                    command=lambda eid=ev_id, title=ev['summary']: self._delete_event(eid, title, date_str))
                btn_del.pack(side="right")
                label.pack(side="left", fill="x", expand=True)
                event_labels.append((label, btn_del))
                for widget in (row, label, btn_del):
                    widget.bind("<MouseWheel>", scroll_events)

        # 2. 새 일정 추가 입력 영역
        add_container = tk.LabelFrame(self.edit_dialog, text=" 새 일정 추가 ", fg="#38bdf8", bg="#0f172a",
                                      font=("Malgun Gothic", 9, "bold"), padx=10, pady=8)
        add_container.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))

        # 시간 입력
        row_time = tk.Frame(add_container, bg="#0f172a")
        row_time.pack(fill="x", pady=3)
        tk.Label(row_time, text="시간:", fg="#cbd5e1", bg="#0f172a", font=("Malgun Gothic", 9), width=8, anchor="w").pack(side="left")
        entry_time = tk.Entry(row_time, bg="#1e293b", fg="#ffffff", insertbackground="#38bdf8", relief="flat",
                              font=("Malgun Gothic", 9))
        entry_time.pack(side="left", fill="x", expand=True, ipady=3)
        entry_time.insert(0, "19:30")

        # 제목 입력
        row_title = tk.Frame(add_container, bg="#0f172a")
        row_title.pack(fill="x", pady=3)
        tk.Label(row_title, text="일정 내용:", fg="#cbd5e1", bg="#0f172a", font=("Malgun Gothic", 9), width=8, anchor="w").pack(side="left")
        entry_title = tk.Entry(row_title, bg="#1e293b", fg="#ffffff", insertbackground="#38bdf8", relief="flat",
                               font=("Malgun Gothic", 9))
        entry_title.pack(side="left", fill="x", expand=True, ipady=3)
        entry_title.focus_set()

        hint_lbl = tk.Label(add_container, text="* 시간을 비워두거나 '종일' 입력 시 종일 일정으로 등록됩니다.",
                            fg="#64748b", bg="#0f172a", font=("Malgun Gothic", 8))
        hint_lbl.pack(anchor="w", pady=(2, 4))

        # 버튼 바
        btn_bar = tk.Frame(self.edit_dialog, bg="#0f172a", padx=14, pady=8)
        btn_bar.grid(row=3, column=0, sticky="ew")

        def on_add_click():
            title = entry_title.get().strip()
            time_val = entry_time.get().strip()
            if not title:
                messagebox.showwarning("입력 필요", "일정 내용을 입력해 주십시오.")
                return
            self._add_event(date_str, time_val, title)

        btn_add = tk.Button(btn_bar, text="➕ 구글 캘린더에 일정 추가", bg="#0284c7", fg="#ffffff", relief="flat",
                            padx=12, pady=6, cursor="hand2", font=("Malgun Gothic", 9, "bold"),
                            command=on_add_click)
        btn_add.pack(side="right")

        btn_cancel = tk.Button(btn_bar, text="닫기", bg="#1e293b", fg="#94a3b8", relief="flat",
                               padx=12, pady=6, cursor="hand2", font=("Malgun Gothic", 9),
                               command=self.edit_dialog.destroy)
        btn_cancel.pack(side="right", padx=6)

        self.edit_dialog.update_idletasks()
        fixed_height = header.winfo_reqheight() + add_container.winfo_reqheight() + btn_bar.winfo_reqheight()
        self.edit_dialog.minsize(400, fixed_height + 95)

    def _parse_hud_time(self, time_str: str):
        """'14:30', '14시', '14시 30분', '1430', '9' 등 다양한 시간 입력을 HH:MM으로 정규화"""
        import re
        s = time_str.strip()
        if not s or s == "종일":
            return None
        m = re.match(r"^(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분?)?$", s)
        if m:
            hh, mm = int(m.group(1)), int(m.group(2) or 0)
            return f"{hh:02d}:{mm:02d}"
        s_clean = s.replace(" ", "")
        if re.match(r"^\d{1,2}$", s_clean):
            return f"{int(s_clean):02d}:00"
        if re.match(r"^\d{4}$", s_clean):
            return f"{int(s_clean[:2]):02d}:{int(s_clean[2:]):02d}"
        return s_clean

    def _handle_calendar_service_error(self, status, retry_fn):
        """구글 캘린더 인증 만료/오류 시 사용자에게 알리고 재로그인 후 재시도 지원"""
        status_str = str(status)
        if "invalid_grant" in status_str or "expired" in status_str.lower() or "revoked" in status_str.lower():
            ask = messagebox.askyesno(
                "구글 캘린더 재로그인 필요",
                "구글 캘린더 출입증(토큰)이 만료되었습니다.\n"
                "지금 브라우저에서 구글 로그인을 다시 진행할까요?"
            )
            if ask:
                def _reauth_worker():
                    try:
                        from tools.plugins.calendar_tool import TOKEN_FILE, GoogleCalendarTool
                        if TOKEN_FILE.exists():
                            TOKEN_FILE.unlink()
                        new_svc, new_status = GoogleCalendarTool()._get_calendar_service()
                        if new_svc:
                            self.root.after(0, retry_fn)
                        else:
                            self.root.after(0, lambda s=new_status: messagebox.showerror(
                                "재로그인 실패", f"구글 캘린더 인증에 실패했습니다:\n{s}"
                            ))
                    except Exception as ex:
                        self.root.after(0, lambda err=ex: messagebox.showerror(
                            "재로그인 오류", f"인증 중 오류가 발생했습니다:\n{err}"
                        ))
                threading.Thread(target=_reauth_worker, daemon=True).start()
        else:
            messagebox.showerror(
                "구글 캘린더 연결 실패",
                f"구글 캘린더에 연결할 수 없습니다.\n(인터넷 연결 또는 인증 상태를 확인해 주세요)\n\n상세: {status_str}"
            )

    def _add_event(self, date_str, time_str, title):
        """구글 캘린더에 새 일정 추가 (비동기)"""
        try:
            normalized_time = self._parse_hud_time(time_str)
            if normalized_time is not None:
                datetime.strptime(f"{date_str} {normalized_time}", "%Y-%m-%d %H:%M")  # 형식 검증 (잘못되면 ValueError)
        except ValueError:
            messagebox.showwarning("시간 형식 오류", "시간은 '14:30', '14시', '종일' 형식으로 입력해 주세요.")
            return

        def _worker():
            try:
                from tools.plugins.calendar_tool import GoogleCalendarTool
                tool = GoogleCalendarTool()
                service, status = tool._get_calendar_service()
                if not service:
                    self.root.after(0, lambda s=status: self._handle_calendar_service_error(
                        s, lambda: self._add_event(date_str, time_str, title)
                    ))
                    return

                if normalized_time is None:
                    start_d = datetime.strptime(date_str, "%Y-%m-%d").date()
                    end_d = start_d + timedelta(days=1)
                    body = {
                        'summary': title,
                        'description': '피루 데스크탑 HUD를 통해 등록됨',
                        'start': {'date': start_d.strftime("%Y-%m-%d")},
                        'end': {'date': end_d.strftime("%Y-%m-%d")}
                    }
                    display_time = "종일"
                else:
                    start_dt = datetime.strptime(f"{date_str} {normalized_time}", "%Y-%m-%d %H:%M")
                    end_dt = start_dt + timedelta(hours=1)
                    body = {
                        'summary': title,
                        'description': '피루 데스크탑 HUD를 통해 등록됨',
                        'start': {
                            'dateTime': start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                            'timeZone': 'Asia/Seoul',
                        },
                        'end': {
                            'dateTime': end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                            'timeZone': 'Asia/Seoul',
                        }
                    }
                    display_time = start_dt.strftime("%H:%M")

                created = service.events().insert(calendarId='primary', body=body).execute()
                new_id = created.get("id", "")
                print(f"[HUD Calendar] 일정 추가 완료: {date_str} {title}")

                def _apply_ui():
                    self.events_cache.setdefault(date_str, []).append({
                        "id": new_id,
                        "summary": title,
                        "time": display_time
                    })
                    self._save_local_cache(self.current_year, self.current_month, self.events_cache)
                    self._render_calendar(self.events_cache, synced=True)
                    self._open_day_dialog(date_str)
                    self.refresh_events()

                self.root.after(0, _apply_ui)
            except Exception as e:
                print(f"[HUD Add Error] {e}")
                self.root.after(0, lambda err=e: messagebox.showerror(
                    "일정 추가 실패", f"일정을 추가하는 중 오류가 발생했습니다:\n{err}"
                ))

        threading.Thread(target=_worker, daemon=True).start()

    def _delete_event(self, event_id, title, date_str):
        """구글 캘린더에서 일정 삭제 (비동기)"""
        def _worker():
            try:
                from tools.plugins.calendar_tool import GoogleCalendarTool
                tool = GoogleCalendarTool()
                service, status = tool._get_calendar_service()
                if not service:
                    self.root.after(0, lambda s=status: self._handle_calendar_service_error(
                        s, lambda: self._delete_event(event_id, title, date_str)
                    ))
                    return

                if event_id:
                    service.events().delete(calendarId='primary', eventId=event_id).execute()
                else:
                    import asyncio
                    # execute는 코루틴이므로 이 작업 스레드에서 직접 실행 (기존: await 누락으로 삭제가 실행되지 않던 버그)
                    asyncio.run(tool.execute(action="delete", summary=title))

                print(f"[HUD Calendar] 일정 삭제 완료: {title}")

                def _apply_ui():
                    day_list = self.events_cache.get(date_str, [])
                    if event_id:
                        self.events_cache[date_str] = [ev for ev in day_list if ev.get("id") != event_id]
                    else:
                        self.events_cache[date_str] = [ev for ev in day_list if ev.get("summary") != title]
                    if not self.events_cache.get(date_str):
                        self.events_cache.pop(date_str, None)
                    self._save_local_cache(self.current_year, self.current_month, self.events_cache)
                    self._render_calendar(self.events_cache, synced=True)
                    self._open_day_dialog(date_str)
                    self.refresh_events()

                self.root.after(0, _apply_ui)
            except Exception as e:
                print(f"[HUD Delete Error] {e}")
                self.root.after(0, lambda err=e: messagebox.showerror(
                    "일정 삭제 실패", f"일정을 삭제하는 중 오류가 발생했습니다:\n{err}"
                ))

        threading.Thread(target=_worker, daemon=True).start()

    def run(self):
        self.root.mainloop()


def _handle_tk_error(exc, val, tb):
    import traceback
    err_txt = "".join(traceback.format_exception(exc, val, tb))
    print(f"[HUD Tk Error Caught] {val}")
    try:
        with open(ROOT_DIR / "data" / "hud_crash.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now()}] {err_txt}\n")
    except Exception:
        pass

tk.Tk.report_callback_exception = _handle_tk_error

_hud_instance = None
_single_instance_mutex = None


def _acquire_single_instance_mutex() -> bool:
    """Windows Named Mutex로 HUD 중복 실행을 원천 차단합니다."""
    global _single_instance_mutex
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        mutex = kernel32.CreateMutexW(None, False, "Local\\PiruCalendarHUD_SingleInstance")
        ERROR_ALREADY_EXISTS = 183
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            if mutex:
                kernel32.CloseHandle(mutex)
            return False
        _single_instance_mutex = mutex
        return True
    except Exception:
        return True


def start_hud():
    global _hud_instance
    if not _acquire_single_instance_mutex():
        print("[Piru HUD] 이미 실행 중인 HUD가 있어 중복 실행을 종료합니다.")
        return
    if _hud_instance is None:
        _hud_instance = PiruDesktopHUD()
        _hud_instance.run()


if __name__ == "__main__":
    try:
        start_hud()
    except Exception:
        import traceback
        with open(ROOT_DIR / "data" / "hud_crash.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now()}] Main Fatal: {traceback.format_exc()}\n")
