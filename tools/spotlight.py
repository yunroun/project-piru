"""
tools/spotlight.py
윈도우 전역 핫키(Alt + Space)로 언제 어디서든 즉시 호출되는
아이언맨 자비스 스타일의 초경량 플로팅 스팟라이트(Spotlight) 팝업 모듈입니다.
- 브라우저를 열어둘 필요 없이 게임/문서/코딩 중 Alt+Space로 즉시 명령 입력
- Win32 RegisterHotKey 순수 API 기반 무설치 전역 감지
- Tkinter 기반의 초경량 세련된 다크 테마 슬림 바
"""

import time
import threading
import ctypes
from ctypes import wintypes
import urllib.request
import json
import tkinter as tk

# Win32 상수
MOD_ALT = 0x0001
VK_SPACE = 0x20
WM_HOTKEY = 0x0312

user32 = ctypes.windll.user32

class PiruSpotlight:
    def __init__(self, api_url: str = "http://localhost:8088/chat"):
        self.api_url = api_url
        self.root: tk.Tk = None
        self.entry: tk.Entry = None
        self.is_visible = False
        # 우측 하단 실시간 미니 타이머 HUD 상태
        self.timer_win: tk.Toplevel = None
        self.timer_time_lbl: tk.Label = None
        self.timer_memo_lbl: tk.Label = None
        self._drag_offset = (0, 0)
        self._timer_custom_pos = None
        self._timer_scale = 1.0  # 마우스 휠 및 -/+ 버튼으로 자유 확대/축소 (0.8 ~ 2.2)
        self._resize_start = (0, 1.0)

    def _create_gui(self):
        self.root = tk.Tk()
        self.root.title("Piru Spotlight")
        self.root.overrideredirect(True)          # 타이틀바 없는 플로팅 룩
        self.root.attributes("-topmost", True)      # 항상 최상위 노출
        self.root.configure(bg="#111827")           # 모던 다크 테마 (Tailwind Gray-900)

        # 화면 정중앙 상단에 위치 계산
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        width = 620
        height = 58
        x = (screen_width - width) // 2
        y = int(screen_height * 0.28)               # 화면 상단 28% 위치에 스팟라이트 배치

        self.root.geometry(f"{width}x{height}+{x}+{y}")

        # 외부 컨테이너 프레임 (세련된 네온 테두리 효과)
        outer_frame = tk.Frame(self.root, bg="#3b82f6", padx=2, pady=2)
        outer_frame.pack(fill="both", expand=True)

        inner_frame = tk.Frame(outer_frame, bg="#111827", padx=14, pady=8)
        inner_frame.pack(fill="both", expand=True)

        # 자비스/피루 로고 심볼
        logo_label = tk.Label(
            inner_frame, 
            text="⚡ 피루", 
            fg="#60a5fa", 
            bg="#111827", 
            font=("Malgun Gothic", 12, "bold")
        )
        logo_label.pack(side="left", padx=(0, 10))

        # 텍스트 입력창
        self.entry = tk.Entry(
            inner_frame,
            bg="#111827",
            fg="#f3f4f6",
            insertbackground="#60a5fa",            # 커서 색상
            font=("Malgun Gothic", 13),
            relief="flat",
            highlightthickness=0
        )
        self.entry.pack(side="left", fill="both", expand=True)

        # 힌트 라벨
        hint_label = tk.Label(
            inner_frame, 
            text="[Enter 전송 | Esc 닫기]", 
            fg="#6b7280", 
            bg="#111827", 
            font=("Malgun Gothic", 9)
        )
        hint_label.pack(side="right", padx=(10, 0))

        # 키 바인딩
        self.entry.bind("<Return>", self._on_submit)
        self.entry.bind("<Escape>", lambda e: self.hide())
        self.root.bind("<FocusOut>", self._on_focus_out)

        # 시작 시 숨김
        self.root.withdraw()

    def show(self):
        if not self.root:
            return
        self.root.after(0, self._do_show)

    def _do_show(self):
        self.is_visible = True
        self.entry.delete(0, tk.END)
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.entry.focus_force()

    def hide(self):
        if not self.root:
            return
        self.root.after(0, self._do_hide)

    def _do_hide(self):
        self.is_visible = False
        self.root.withdraw()

    def _on_focus_out(self, event):
        # 입력 중 실수로 포커스 잃었을 때 자연스럽게 닫기
        # 마우스 클릭이 자식 위젯 내부면 닫지 않음
        x, y = self.root.winfo_pointerxy()
        widget_under_mouse = self.root.winfo_containing(x, y)
        if widget_under_mouse is None:
            self.hide()

    def _on_submit(self, event):
        cmd = self.entry.get().strip()
        self.hide()
        if cmd:
            print(f"\n[Spotlight Hotkey] 전역 스팟라이트 명령 수신: '{cmd}'")
            # 백그라운드 스레드로 피루 두뇌 서버에 명령 전송
            threading.Thread(target=self._send_command, args=(cmd,), daemon=True).start()

    def _show_toast(self, reply_text: str):
        """스팟라이트 명령 실행 결과를 화면 우측 하단 다크 플로팅 토스트로 8초간 표시합니다."""
        if not self.root or not reply_text:
            return
        clean = reply_text.strip()
        if len(clean) > 360:
            clean = clean[:360] + "..."

        def _render():
            toast = tk.Toplevel(self.root)
            toast.overrideredirect(True)
            toast.attributes("-topmost", True)
            toast.configure(bg="#3b82f6", padx=2, pady=2)

            box = tk.Frame(toast, bg="#111827", padx=14, pady=10)
            box.pack(fill="both", expand=True)

            hdr = tk.Label(box, text="⚡ 피루 응답 (클릭 시 닫힘)", fg="#60a5fa", bg="#111827", font=("Malgun Gothic", 9, "bold"), anchor="w")
            hdr.pack(fill="x")

            body = tk.Label(box, text=clean, fg="#f3f4f6", bg="#111827", font=("Malgun Gothic", 10), justify="left", wraplength=420, anchor="w")
            body.pack(fill="x", pady=(4, 0))

            toast.update_idletasks()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            tw = min(460, max(280, toast.winfo_reqwidth()))
            th = toast.winfo_reqheight()
            toast.geometry(f"{tw}x{th}+{sw - tw - 24}+{sh - th - 64}")

            for w in (toast, box, hdr, body):
                w.bind("<Button-1>", lambda e: toast.destroy())
            toast.after(8000, lambda: toast.destroy() if toast.winfo_exists() else None)

        self.root.after(0, _render)

    def _send_command(self, message: str):
        try:
            from core.config import settings
            headers = {"Content-Type": "application/json"}
            if settings.PIRU_ACCESS_TOKEN:
                headers["Authorization"] = f"Bearer {settings.PIRU_ACCESS_TOKEN}"

            req_data = json.dumps({"message": message, "session_id": "spotlight"}).encode("utf-8")
            req = urllib.request.Request(
                self.api_url,
                data=req_data,
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=60.0) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                reply = result.get("reply", "")
                print(f"[Spotlight Response] 피루 실행 완료: {reply[:100]}...")
                self._show_toast(reply)
        except Exception as e:
            print(f"[Spotlight Error] 명령 전송 실패: {e}")
            self._show_toast(f"명령 전송 실패: {e}")

    def _apply_timer_scale(self, new_scale: float):
        self._timer_scale = max(0.8, min(2.2, round(new_scale, 2)))
        if self.timer_time_lbl and self.timer_memo_lbl:
            t_size = max(10, int(12 * self._timer_scale))
            m_size = max(8, int(9 * self._timer_scale))
            self.timer_time_lbl.config(font=("Consolas", t_size, "bold"))
            self.timer_memo_lbl.config(font=("Malgun Gothic", m_size))

    def _ensure_timer_hud(self):
        if self.timer_win and self.timer_win.winfo_exists():
            return
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        try:
            w.attributes("-alpha", 0.93)
        except Exception:
            pass
        w.configure(bg="#38bdf8", padx=2, pady=2)

        inner = tk.Frame(w, bg="#0f172a", padx=12, pady=7)
        inner.pack(fill="both", expand=True)

        self.timer_time_lbl = tk.Label(
            inner, text="⏱️ 00:00", fg="#38bdf8", bg="#0f172a",
            font=("Consolas", 12, "bold")
        )
        self.timer_time_lbl.pack(side="left")

        self.timer_memo_lbl = tk.Label(
            inner, text="", fg="#e2e8f0", bg="#0f172a",
            font=("Malgun Gothic", 9), padx=8
        )
        self.timer_memo_lbl.pack(side="left")

        cancel_btn = tk.Button(
            inner, text="✕", fg="#f87171", bg="#1e293b",
            activebackground="#dc2626", activeforeground="#ffffff",
            relief="flat", bd=0, padx=6, pady=1, cursor="hand2",
            font=("Malgun Gothic", 9, "bold"),
            command=self._cancel_all_timers_clicked,
        )
        cancel_btn.pack(side="right", padx=(6, 0))

        # 크기 조절 버튼 (- / +) 및 우측 하단 드래그 리사이즈 그립
        plus_btn = tk.Button(
            inner, text="+", fg="#94a3b8", bg="#1e293b",
            activebackground="#334155", activeforeground="#ffffff",
            relief="flat", bd=0, padx=5, pady=1, cursor="hand2",
            font=("Consolas", 9, "bold"),
            command=lambda: self._apply_timer_scale(self._timer_scale + 0.2),
        )
        plus_btn.pack(side="right", padx=(2, 0))

        minus_btn = tk.Button(
            inner, text="-", fg="#94a3b8", bg="#1e293b",
            activebackground="#334155", activeforeground="#ffffff",
            relief="flat", bd=0, padx=5, pady=1, cursor="hand2",
            font=("Consolas", 9, "bold"),
            command=lambda: self._apply_timer_scale(self._timer_scale - 0.2),
        )
        minus_btn.pack(side="right", padx=(4, 0))

        # 드래그로 위치 이동 + 마우스 휠로 크기 자유 조절
        def _start_drag(e):
            self._drag_offset = (e.x_root - w.winfo_x(), e.y_root - w.winfo_y())

        def _on_drag(e):
            nx = e.x_root - self._drag_offset[0]
            ny = e.y_root - self._drag_offset[1]
            self._timer_custom_pos = (nx, ny)
            w.geometry(f"+{nx}+{ny}")

        def _on_wheel(e):
            step = 0.15 if e.delta > 0 else -0.15
            self._apply_timer_scale(self._timer_scale + step)

        for widget in (inner, self.timer_time_lbl, self.timer_memo_lbl):
            widget.bind("<Button-1>", _start_drag)
            widget.bind("<B1-Motion>", _on_drag)
            widget.bind("<MouseWheel>", _on_wheel)

        w.withdraw()
        self.timer_win = w

    def _cancel_all_timers_clicked(self):
        """미니 HUD의 [✕] 버튼 클릭 시 서버 API로 즉시 타이머를 취소합니다."""
        if self.timer_win and self.timer_win.winfo_exists():
            self.timer_win.withdraw()

        def _req():
            try:
                from core.config import settings
                headers = {"Content-Type": "application/json"}
                if settings.PIRU_ACCESS_TOKEN:
                    headers["Authorization"] = f"Bearer {settings.PIRU_ACCESS_TOKEN}"
                url = self.api_url.rsplit("/chat", 1)[0] + "/timers/cancel"
                req = urllib.request.Request(url, data=b"{}", headers=headers)
                with urllib.request.urlopen(req, timeout=5.0):
                    pass
            except Exception as e:
                print(f"[TimerHUD] 타이머 취소 요청 실패: {e}")

        threading.Thread(target=_req, daemon=True).start()

    def _poll_timers(self):
        """1초마다 data/timers.json을 확인해 활성 타이머가 있으면 우측 하단에 실시간 카운트다운을 표시합니다."""
        try:
            from tools.plugins.timer_tool import get_active_timers
            active = get_active_timers()
            if active:
                self._ensure_timer_hud()
                top = active[0]
                memo_clean = top["memo"].replace("타이머가 완료되었습니다", "타이머").strip()
                memo_short = memo_clean[:18] + ("…" if len(memo_clean) > 18 else "")
                if len(active) > 1 and str(top.get("id", "")).startswith("pomo-focus"):
                    extra = " · 다음: 휴식"
                elif len(active) > 1:
                    extra = f" (외 {len(active) - 1}건)"
                else:
                    extra = ""
                self.timer_time_lbl.config(text=f"⏱️ {top['remaining_formatted']}")
                self.timer_memo_lbl.config(text=f"{memo_short}{extra}")
                self.timer_win.update_idletasks()

                if self._timer_custom_pos:
                    x, y = self._timer_custom_pos
                else:
                    sw = self.root.winfo_screenwidth()
                    sh = self.root.winfo_screenheight()
                    tw = self.timer_win.winfo_reqwidth()
                    th = self.timer_win.winfo_reqheight()
                    x = sw - tw - 20
                    y = sh - th - 60

                self.timer_win.geometry(f"+{x}+{y}")
                if self.timer_win.state() == "withdrawn":
                    self.timer_win.deiconify()
                    self.timer_win.lift()
            else:
                if self.timer_win and self.timer_win.winfo_exists() and self.timer_win.state() != "withdrawn":
                    self.timer_win.withdraw()
        except Exception:
            pass
        finally:
            if self.root:
                self.root.after(1000, self._poll_timers)

    def run_gui_loop(self):
        self._create_gui()
        self.root.after(1000, self._poll_timers)
        self.root.mainloop()

# 글로벌 싱글톤
spotlight_app = PiruSpotlight()

def _hotkey_listener():
    """Windows API RegisterHotKey를 사용한 Alt + Space 전역 감지 루프"""
    HOTKEY_ID = 1001
    # MOD_ALT (0x0001) + VK_SPACE (0x0020)
    success = user32.RegisterHotKey(None, HOTKEY_ID, MOD_ALT, VK_SPACE)
    if not success:
        print("[PiruSpotlight] 전역 핫키(Alt + Space) 등록 실패 (다른 프로그램에서 사용 중일 수 있음)")
        return

    print("[PiruSpotlight] ★ 윈도우 전역 핫키(Alt + Space)가 성공적으로 활성화되었습니다.")
    print("[PiruSpotlight] 어떤 작업을 하고 있든 Alt + Space를 누르면 피루 명령바가 화면에 나타납니다.")

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                if spotlight_app.is_visible:
                    spotlight_app.hide()
                else:
                    spotlight_app.show()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        user32.UnregisterHotKey(None, HOTKEY_ID)

_service_started = False

def start_spotlight_service():
    """피루 서버 기동 시 스팟라이트 GUI 및 전역 핫키 리스너를 데몬으로 실행 (중복 기동 방지)"""
    global _service_started
    if _service_started:
        return
    _service_started = True

    # 1. 전역 핫키 리스너 스레드 시작
    listener_thread = threading.Thread(target=_hotkey_listener, daemon=True)
    listener_thread.start()

    # 2. Tkinter 메인 루프 스레드 시작
    gui_thread = threading.Thread(target=spotlight_app.run_gui_loop, daemon=True)
    gui_thread.start()

if __name__ == "__main__":
    start_spotlight_service()
    print("스팟라이트 단독 테스트 모드 실행 중... (종료하려면 Ctrl+C)")
    while True:
        time.sleep(1)

