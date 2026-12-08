"""
tools/hud_widgets.py
[5-7] 데스크탑 캘린더 HUD 인터랙티브 위젯 패널 (할 일 체크 · 뽀모도로 시작/정지 · 퀵 메모)

- 피루 서버가 켜져 있으면 로컬 허브 API(127.0.0.1)를 통해 웹 대시보드 커맨드 센터와 같은 경로로 처리합니다.
  (뽀모도로 타이머·딥 워크 차단은 서버 프로세스에서 동작하므로 서버 경유가 필수)
- 서버가 꺼져 있으면 할 일·퀵 메모는 같은 파일을 직접 읽고 써서 계속 사용할 수 있습니다 (뽀모도로만 비활성).
- 모든 네트워크/파일 작업은 백그라운드 스레드에서 수행하고 결과만 Tk 메인 스레드에 반영합니다.
"""

from __future__ import annotations

import json
import queue
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional

import tkinter as tk
from tkinter import font as tkfont, messagebox

PANEL_WIDTH = 290
POLL_MS = 3000
MAX_PENDING_ROWS = 8
MAX_DONE_ROWS = 3


class HubOffline(Exception):
    """피루 서버에 연결할 수 없음"""


class HubError(Exception):
    """서버가 요청을 거부함 (400/404 등)"""


class HubClient:
    def __init__(self, base_url: Optional[str] = None, token: Optional[str] = None, timeout: float = 4.0):
        if base_url is None or token is None:
            from core.config import settings
            base_url = base_url or f"http://127.0.0.1:{settings.SERVER_PORT}"
            token = settings.PIRU_ACCESS_TOKEN if token is None else token
        self.base_url = base_url.rstrip("/")
        self.token = token or ""
        self.timeout = timeout
        # 시스템 프록시 설정과 무관하게 로컬 허브에 직접 연결
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=self.timeout) as res:
                return json.loads(res.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail", "")
            except Exception:
                pass
            if e.code == 401:
                detail = "피루 서버 인증 실패 (.env의 PIRU_ACCESS_TOKEN 확인)"
            raise HubError(detail or f"서버 오류 ({e.code})") from e
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
            raise HubOffline(str(e)) from e


class HudDataService:
    """HUD 위젯 데이터 계층 (Tk 비의존, 테스트 가능). 반환값에는 항상 online 여부가 들어갑니다."""

    def __init__(self, client: Optional[HubClient] = None):
        self.client = client or HubClient()

    # --- 오프라인 폴백 ---
    @staticmethod
    def _local_snapshot() -> Dict[str, Any]:
        from core import command_center as cc
        return {
            "server_time": time.time(),
            "todos": cc.todos_snapshot(),
            "timers": {"timers": [], "pomodoro_active": False, "deep_work": {"active": False}},
            "memos": cc.today_memos(),
        }

    def snapshot(self) -> Dict[str, Any]:
        try:
            data = self.client.request("GET", "/command-center/hud")
            data["online"] = True
        except HubOffline:
            data = self._local_snapshot()
            data["online"] = False
        return data

    def todo(self, action: str, todo_id: Optional[int] = None, task: str = "",
             target_id: Optional[int] = None, after: bool = False) -> Dict[str, Any]:
        try:
            todos = self.client.request("POST", "/command-center/todo", {
                "action": action, "id": todo_id, "task": task, "target_id": target_id, "after": after,
            })
            return {"todos": todos, "online": True}
        except HubOffline:
            from core import command_center as cc
            try:
                return {"todos": cc.todo_action(action, todo_id, task, target_id, after), "online": False}
            except (KeyError, ValueError) as e:
                raise HubError(str(e).strip("'\"")) from e

    def memo(self, text: str) -> Dict[str, Any]:
        try:
            res = self.client.request("POST", "/command-center/memo", {"text": text})
            return {"memos": res.get("memos", {}), "online": True}
        except HubOffline:
            from core import command_center as cc
            try:
                cc.save_quick_memo(text)
            except ValueError as e:
                raise HubError(str(e)) from e
            return {"memos": cc.today_memos(), "online": False}

    def timer(self, action: str, minutes: int = 25, break_minutes: int = 5, timer_id: str = "") -> Dict[str, Any]:
        try:
            res = self.client.request("POST", "/command-center/timer", {
                "action": action, "minutes": minutes, "break_minutes": break_minutes, "timer_id": timer_id,
            })
        except HubOffline as e:
            raise HubError("피루 서버가 꺼져 있어 뽀모도로를 사용할 수 없습니다. (python server.py 실행 후 다시 시도)") from e
        return {"timers": res, "online": True, "message": res.get("message", "")}


def format_mmss(seconds: float) -> str:
    s = max(0, int(seconds + 0.999))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


# ---------------- Tk 패널 ----------------
BG = "#14293a"
CARD = "#193348"
CARD_EDGE = "#294d6a"
TEXT = "#f1f5f9"
MUTED = "#94a3b8"
ACCENT = "#38bdf8"


class HudSidePanel(tk.Frame):
    def __init__(self, master, root: tk.Misc, service: Optional[HudDataService] = None,
                 on_status: Optional[Callable[[str, str], None]] = None):
        super().__init__(master, bg=BG, width=PANEL_WIDTH)
        self.root = root
        self.service = service or HudDataService()
        self.on_status = on_status or (lambda text, color: None)
        self.data: Dict[str, Any] = {}
        self.online: Optional[bool] = None
        self.clock_offset = 0.0  # 서버 시각 - 로컬 시각
        self._poll_inflight = False
        self._poll_job = None
        self._tick_job = None
        self._reload_at = 0.0
        self._todo_sig = None
        self._todo_drag = None
        self._todo_drop = None
        self._todo_moving = False
        self._memo_sig = None
        self._alive = True
        self._ui_queue: "queue.SimpleQueue[Callable[[], None]]" = queue.SimpleQueue()
        self._drain_job = None

        self.f_title = tkfont.Font(family="Malgun Gothic", size=10, weight="bold")
        self.f_body = tkfont.Font(family="Malgun Gothic", size=9)
        self.f_small = tkfont.Font(family="Malgun Gothic", size=8)
        self.f_done = tkfont.Font(family="Malgun Gothic", size=9, overstrike=1)
        self.f_clock = tkfont.Font(family="Consolas", size=22, weight="bold")

        self.pack_propagate(False)
        self._build()
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._drain()

    # --- 빌드 ---
    def _card(self, title: str):
        card = tk.Frame(self, bg=CARD, highlightbackground=CARD_EDGE, highlightthickness=1)
        card.pack(fill="x", padx=(4, 6), pady=4)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(head, text=title, fg=TEXT, bg=CARD, font=self.f_title).pack(side="left")
        badge = tk.Label(head, text="", fg=ACCENT, bg=CARD, font=self.f_small)
        badge.pack(side="right")
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="x", padx=8, pady=(0, 7))
        return card, body, badge

    def _button(self, parent, text, command, bg="#24445c", fg="#e2e8f0"):
        return tk.Button(parent, text=text, command=command, bg=bg, fg=fg, activebackground="#2e5878",
                         activeforeground="#ffffff", relief="flat", padx=7, pady=2, cursor="hand2",
                         font=("Malgun Gothic", 8, "bold"))

    def _entry(self, parent):
        entry = tk.Entry(parent, bg="#0f202e", fg="#ffffff", insertbackground=ACCENT, relief="flat",
                         font=self.f_body, highlightthickness=1, highlightbackground=CARD_EDGE, highlightcolor=ACCENT)
        # 테두리 없는(overrideredirect) HUD 창에서도 클릭 시 확실히 키보드 포커스를 받도록
        entry.bind("<Button-1>", lambda e: entry.after(1, entry.focus_force), add="+")
        return entry

    def _build(self):
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=(4, 6), pady=(6, 0))
        tk.Label(top, text="🧭 오늘의 위젯", fg="#7dd3fc", bg=BG, font=self.f_title).pack(side="left")
        self.lbl_conn = tk.Label(top, text="○ 연결 확인 중", fg=MUTED, bg=BG, font=self.f_small)
        self.lbl_conn.pack(side="right")

        # 🍅 집중 타이머
        _, fb, self.badge_focus = self._card("🍅 집중 타이머")
        row = tk.Frame(fb, bg=CARD)
        row.pack(fill="x")
        self.lbl_clock = tk.Label(row, text="--:--", fg=TEXT, bg=CARD, font=self.f_clock)
        self.lbl_clock.pack(side="left")
        self.lbl_phase = tk.Label(row, text="대기 중", fg=MUTED, bg=CARD, font=self.f_small, justify="left")
        self.lbl_phase.pack(side="left", padx=8)
        self.bar = tk.Canvas(fb, height=5, bg="#0f202e", highlightthickness=0)
        self.bar.pack(fill="x", pady=(2, 5))
        self.bar_fill = self.bar.create_rectangle(0, 0, 0, 5, fill="#f97316", width=0)
        self.focus_btns = tk.Frame(fb, bg=CARD)
        self.focus_btns.pack(fill="x")
        self.btn_25 = self._button(self.focus_btns, "🍅 25분", lambda: self._start_pomodoro(25, 5))
        self.btn_50 = self._button(self.focus_btns, "🔥 50분", lambda: self._start_pomodoro(50, 10))
        self.btn_stop = self._button(self.focus_btns, "⏹ 뽀모도로 종료", self._stop_pomodoro, bg="#7f1d1d", fg="#fecaca")
        self.lbl_focus_note = tk.Label(fb, text="", fg=MUTED, bg=CARD, font=self.f_small, wraplength=PANEL_WIDTH - 40,
                                       justify="left", anchor="w")
        self.lbl_focus_note.pack(fill="x", pady=(4, 0))

        # ✅ 할 일
        _, tb, self.badge_todo = self._card("✅ 할 일")
        add_row = tk.Frame(tb, bg=CARD)
        add_row.pack(fill="x", pady=(0, 4))
        self.todo_entry = self._entry(add_row)
        self.todo_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.todo_entry.bind("<Return>", lambda e: self._add_todo())
        self._button(add_row, "추가", self._add_todo).pack(side="right", padx=(4, 0))
        self._button(add_row, "시간순", lambda: self._arrange_todo("time_order")).pack(side="right", padx=(4, 0))
        todo_wrap = tk.Frame(tb, bg=CARD)
        todo_wrap.pack(fill="x")
        self.todo_canvas = tk.Canvas(todo_wrap, bg=CARD, highlightthickness=0, bd=0, height=210)
        self.todo_scroll = tk.Scrollbar(todo_wrap, orient="vertical", command=self.todo_canvas.yview, width=10)
        self.todo_canvas.configure(yscrollcommand=self.todo_scroll.set)
        self.todo_canvas.pack(side="left", fill="both", expand=True)
        self.todo_list = tk.Frame(self.todo_canvas, bg=CARD)
        self._todo_win = self.todo_canvas.create_window((0, 0), window=self.todo_list, anchor="nw")
        self.todo_list.bind("<Configure>", self._sync_todo_scroll)
        self.todo_canvas.bind("<Configure>", lambda e: self.todo_canvas.itemconfigure(self._todo_win, width=e.width))
        self.todo_canvas.bind("<MouseWheel>", self._on_todo_wheel)
        self.todo_list.bind("<MouseWheel>", self._on_todo_wheel)

        # 📝 퀵 메모
        _, mb, self.badge_memo = self._card("📝 퀵 메모")
        memo_row = tk.Frame(mb, bg=CARD)
        memo_row.pack(fill="x", pady=(0, 4))
        self.memo_entry = self._entry(memo_row)
        self.memo_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.memo_entry.bind("<Return>", lambda e: self._save_memo())
        self._button(memo_row, "저장", self._save_memo).pack(side="right", padx=(4, 0))
        self.memo_list = tk.Frame(mb, bg=CARD)
        self.memo_list.pack(fill="x")
        tk.Label(mb, text="지식 금고 '퀵메모'에 저장 · \"오늘 메모한 거 뭐 있었지?\"로 검색", fg="#64748b", bg=CARD,
                 font=self.f_small, wraplength=PANEL_WIDTH - 40, justify="left").pack(fill="x", pady=(3, 0))

    # --- 생명주기 ---
    def start(self):
        self.refresh()
        self._schedule_poll()
        self._tick()

    def stop(self):
        for job in (self._poll_job, self._tick_job, self._drain_job):
            if job:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
        self._poll_job = self._tick_job = self._drain_job = None

    def _on_destroy(self, event):
        if event.widget is self:
            self._alive = False
            self.stop()

    def _visible(self) -> bool:
        try:
            return self.winfo_ismapped() and self.root.state() != "withdrawn"
        except tk.TclError:
            return False

    def _schedule_poll(self):
        self._poll_job = self.after(POLL_MS, self._poll)

    def _poll(self):
        if self._visible():
            self.refresh()
        self._schedule_poll()

    # --- 백그라운드 실행 헬퍼 ---
    def _run(self, fn: Callable[[], Dict[str, Any]], on_ok: Callable[[Dict[str, Any]], None], on_done=None):
        def worker():
            try:
                res, err = fn(), None
            except HubError as e:
                res, err = None, str(e)
            except Exception as e:  # 예기치 못한 오류도 HUD를 죽이지 않음
                res, err = None, f"오류: {e}"
            self._post(lambda: self._finish(res, err, on_ok, on_done))
        threading.Thread(target=worker, daemon=True).start()

    def _post(self, fn):
        # 작업 스레드에서는 Tk를 직접 건드리지 않고 큐에만 넣음 → 메인 스레드 _drain이 실행 (스레드 안전)
        if self._alive:
            self._ui_queue.put(fn)

    def _drain(self):
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                pass
        if self._alive:
            self._drain_job = self.after(80, self._drain)

    def _finish(self, res, err, on_ok, on_done):
        if not self._alive:
            return
        if on_done:
            on_done()
        if err:
            self.on_status(f"⚠️ {err}", "#fbbf24")
            return
        if "online" in res:
            self._set_online(res["online"])
        on_ok(res)

    def refresh(self):
        if self._poll_inflight:
            return
        self._poll_inflight = True
        self._run(self.service.snapshot, self._apply_snapshot, on_done=lambda: setattr(self, "_poll_inflight", False))

    # --- 반영 ---
    def _set_online(self, online: bool):
        if online == self.online:
            return
        self.online = online
        if online:
            self.lbl_conn.config(text="● 피루 연결됨", fg="#34d399")
        else:
            self.lbl_conn.config(text="○ 서버 꺼짐 (할 일·메모만)", fg="#fbbf24")
        self._render_timers()

    def _apply_snapshot(self, data: Dict[str, Any]):
        if data.get("server_time"):
            self.clock_offset = float(data["server_time"]) - time.time()
        self.data.update({k: data[k] for k in ("todos", "timers", "memos") if k in data})
        self._render_todos()
        self._render_timers()
        self._render_memos()

    def _sync_todo_scroll(self, _event=None):
        self.todo_canvas.configure(scrollregion=self.todo_canvas.bbox("all"))
        req_h = self.todo_list.winfo_reqheight()
        target_h = min(max(req_h, 48), 220)
        self.todo_canvas.configure(height=target_h)
        if req_h > 220:
            if not self.todo_scroll.winfo_ismapped():
                self.todo_scroll.pack(side="right", fill="y", padx=(2, 0))
        else:
            if self.todo_scroll.winfo_ismapped():
                self.todo_scroll.pack_forget()
            self.todo_canvas.yview_moveto(0)

    def _on_todo_wheel(self, event):
        if self.todo_list.winfo_reqheight() > self.todo_canvas.winfo_height():
            step = -1 if event.delta > 0 else 1
            self.todo_canvas.yview_scroll(step, "units")
        return "break"

    def _render_todos(self, force: bool = False):
        if self._todo_drag is not None:
            return
        todos = self.data.get("todos") or {}
        if "error" in todos:
            self.badge_todo.config(text="불러오기 실패", fg="#f87171")
            return
        pending, done = todos.get("pending", []), todos.get("done_today", [])
        sig = json.dumps([pending, done], ensure_ascii=False, sort_keys=True)
        self.badge_todo.config(text=f"{len(pending)}개 남음" + (f" · 오늘 {len(done)}개 완료" if done else ""), fg=ACCENT)
        if sig == self._todo_sig and not force:
            return  # 변화 없으면 다시 그리지 않음 (깜빡임 방지)
        self._todo_sig = sig
        for w in self.todo_list.winfo_children():
            w.destroy()
        if not pending and not done:
            tk.Label(self.todo_list, text="할 일이 없습니다. 위에 입력 후 Enter", fg="#64748b", bg=CARD,
                     font=self.f_small).pack(anchor="w")
            self.todo_list.after(10, self._sync_todo_scroll)
            return
        for t in pending[:50]:
            self._todo_row(t, done=False)
        if len(pending) > 50:
            tk.Label(self.todo_list, text=f"외 {len(pending) - 50}개 (웹 대시보드에서 전체 보기)",
                     fg="#64748b", bg=CARD, font=self.f_small).pack(anchor="w")
        for t in done[-MAX_DONE_ROWS:]:
            self._todo_row(t, done=True)
        self.todo_list.after(10, self._sync_todo_scroll)

    def _todo_row(self, t: Dict[str, Any], done: bool):
        row = tk.Frame(self.todo_list, bg=CARD)
        row.pack(fill="x", pady=1)
        tid = t.get("id")
        row.todo_id = tid
        row.todo_pending = not done
        if not done:
            grip = tk.Label(row, text="☰", fg=ACCENT, bg=CARD, cursor="fleur", takefocus=True, padx=3)
            grip.pack(side="left")
            row.todo_grip = grip
            grip.bind("<ButtonPress-1>", lambda e: self._start_todo_drag(e, row))
            grip.bind("<B1-Motion>", self._track_todo_drag)
            grip.bind("<ButtonRelease-1>", self._finish_todo_drag)
            grip.bind("<MouseWheel>", self._on_todo_wheel)
            for key, step in (("Up", -1), ("Down", 1)):
                grip.bind(f"<{key}>", lambda e, direction=step: self._step_todo(tid, direction))
        box = tk.Label(row, text="☑" if done else "☐", fg="#34d399" if done else "#cbd5e1", bg=CARD,
                       font=("Segoe UI Symbol", 11), cursor="hand2")
        box.pack(side="left")
        lbl = tk.Label(row, text=t.get("task", ""), fg="#64748b" if done else TEXT, bg=CARD,
                       font=self.f_done if done else self.f_body, anchor="w", justify="left",
                       wraplength=PANEL_WIDTH - 102, cursor="hand2")
        lbl.pack(side="left", fill="x", expand=True, padx=(3, 0))
        for w in (box, lbl):
            w.bind("<Button-1>", lambda e, i=tid: self._toggle_todo(i))
        for w in (row, box, lbl):
            w.bind("<MouseWheel>", self._on_todo_wheel)
        if not done:
            delete = tk.Label(row, text="✕", fg="#f87171", bg=CARD, font=self.f_small, cursor="hand2", padx=3)
            delete.pack(side="right")
            delete.bind("<Button-1>", lambda e, i=tid, name=t.get("task", ""): self._delete_todo(i, name))
            delete.bind("<MouseWheel>", self._on_todo_wheel)

    def _start_todo_drag(self, event, row):
        if not self._todo_moving:
            self._todo_drag = row.todo_id
            event.widget.focus_set()

    def _track_todo_drag(self, event):
        if self._todo_drag is None:
            return
        top = self.todo_canvas.winfo_rooty()
        bottom = top + self.todo_canvas.winfo_height()
        if event.y_root < top + 16:
            self.todo_canvas.yview_scroll(-1, "units")
        elif event.y_root > bottom - 16:
            self.todo_canvas.yview_scroll(1, "units")
        if self._todo_drop:
            self._todo_drop[0].configure(highlightthickness=0)
        self._todo_drop = None
        for row in self.todo_list.winfo_children():
            if not getattr(row, "todo_pending", False) or row.todo_id == self._todo_drag:
                continue
            y = row.winfo_rooty()
            height = row.winfo_height()
            if y <= event.y_root < y + height:
                row.configure(highlightbackground=ACCENT, highlightcolor=ACCENT, highlightthickness=1)
                self._todo_drop = (row, event.y_root >= y + height / 2)
                break

    def _finish_todo_drag(self, event):
        if self._todo_drag is None:
            return
        source, target = self._todo_drag, self._todo_drop
        self._todo_drag = self._todo_drop = None
        if target:
            row, after = target
            row.configure(highlightthickness=0)
            self._arrange_todo("move", source, row.todo_id, after)
        else:
            self._render_todos()

    def _step_todo(self, todo_id, direction):
        ids = [todo["id"] for todo in (self.data.get("todos") or {}).get("pending", [])]
        if todo_id in ids:
            target = ids.index(todo_id) + direction
            if 0 <= target < len(ids):
                self._arrange_todo("move", todo_id, ids[target], direction > 0, restore_focus=True)
        return "break"

    def _arrange_todo(self, action, todo_id=None, target_id=None, after=False, restore_focus=False):
        if self._todo_moving:
            return
        self._todo_moving = True

        def apply_order(res):
            self._after_todo(res)
            if restore_focus:
                for row in self.todo_list.winfo_children():
                    if getattr(row, "todo_id", None) == todo_id and hasattr(row, "todo_grip"):
                        row.todo_grip.focus_set()
                        break

        self._run(lambda: self.service.todo(action, todo_id, target_id=target_id, after=after),
                  apply_order, on_done=lambda: setattr(self, "_todo_moving", False))

    def _render_memos(self):
        memos = self.data.get("memos") or {}
        items = memos.get("items", [])
        sig = json.dumps(items, ensure_ascii=False)
        self.badge_memo.config(text=f"오늘 {memos.get('count', 0)}개" if memos.get("count") else "")
        if sig == self._memo_sig:
            return
        self._memo_sig = sig
        for w in self.memo_list.winfo_children():
            w.destroy()
        for m in items[-4:]:
            row = tk.Frame(self.memo_list, bg=CARD)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=m.get("time", ""), fg="#7dd3fc", bg=CARD, font=self.f_small).pack(side="left", anchor="n")
            tk.Label(row, text=m.get("text", ""), fg="#cbd5e1", bg=CARD, font=self.f_small, anchor="w",
                     justify="left", wraplength=PANEL_WIDTH - 85).pack(side="left", fill="x", expand=True, padx=(5, 0))

    def _focus_timer(self) -> Optional[Dict[str, Any]]:
        timers = (self.data.get("timers") or {}).get("timers") or []
        now = time.time() + self.clock_offset
        live = [t for t in timers if t.get("expires_at", 0) > now - 1]
        for kind in ("focus", "break"):
            cands = sorted((t for t in live if t.get("kind") == kind), key=lambda t: t["expires_at"])
            if cands:
                # 휴식 타이머는 집중이 끝난 뒤에만 표시
                if kind == "break" and any(t.get("kind") == "focus" for t in live):
                    continue
                return cands[0]
        return None

    def _render_timers(self):
        timers = self.data.get("timers") or {}
        dw = (timers.get("deep_work") or {}).get("active")
        active = bool(timers.get("pomodoro_active"))
        for b in (self.btn_25, self.btn_50, self.btn_stop):
            b.pack_forget()
        if active:
            self.btn_stop.pack(side="left")
        else:
            self.btn_25.pack(side="left")
            self.btn_50.pack(side="left", padx=(4, 0))
        state = "normal" if self.online else "disabled"
        for b in (self.btn_25, self.btn_50, self.btn_stop):
            b.config(state=state)
        self.badge_focus.config(text="🛡️ 딥 워크 ON" if dw else "", fg="#38bdf8")
        others = [t for t in (timers.get("timers") or []) if t.get("kind") == "timer"]
        if self.online is False:
            note = "서버가 꺼져 있어 뽀모도로는 사용할 수 없습니다."
        elif others:
            nxt = min(others, key=lambda t: t.get("expires_at", 0))
            note = f"⏰ 다른 타이머 {len(others)}개 · 다음: {nxt.get('memo', '')[:18]}"
        else:
            note = "시작하면 방해 창 최소화·알림 음소거(딥 워크)가 함께 켜집니다." if not active else ""
        self.lbl_focus_note.config(text=note)
        self._tick(reschedule=False)

    def _tick(self, reschedule: bool = True):
        try:
            t = self._focus_timer()
            now = time.time() + self.clock_offset
            if t:
                remaining = t["expires_at"] - now
                self.lbl_clock.config(text=format_mmss(remaining), fg="#fdba74" if t["kind"] == "focus" else "#86efac")
                self.lbl_phase.config(text=("🎯 집중 중" if t["kind"] == "focus" else "☕ 휴식 중") + f"\n{t.get('memo', '')[:14]}")
                start = t.get("started_at") or (t["expires_at"] - 25 * 60)
                total = max(1.0, t["expires_at"] - start)
                ratio = min(1.0, max(0.0, (now - start) / total))
                w = self.bar.winfo_width() or (PANEL_WIDTH - 40)
                self.bar.coords(self.bar_fill, 0, 0, int(w * ratio), 5)
                self.bar.itemconfig(self.bar_fill, fill="#f97316" if t["kind"] == "focus" else "#22c55e")
                if remaining <= 0 and time.time() > self._reload_at:
                    self._reload_at = time.time() + 5  # 만료 직후 1회 재조회 (집중 → 휴식 전환 반영)
                    self.after(1500, self.refresh)
            else:
                self.lbl_clock.config(text="--:--", fg=MUTED)
                self.lbl_phase.config(text="대기 중")
                self.bar.coords(self.bar_fill, 0, 0, 0, 5)
        except tk.TclError:
            return
        if reschedule and self._alive:
            self._tick_job = self.after(1000, self._tick)

    # --- 동작 ---
    def _add_todo(self):
        task = self.todo_entry.get().strip()
        if not task:
            return
        self.todo_entry.delete(0, "end")
        self._run(lambda: self.service.todo("add", task=task), self._after_todo)

    def _toggle_todo(self, todo_id):
        self._run(lambda: self.service.todo("toggle", todo_id=todo_id), self._after_todo)

    def _delete_todo(self, todo_id, name: str):
        if not messagebox.askyesno("할 일 삭제", f"'{name[:40]}' 할 일을 삭제할까요?", parent=self.root):
            return
        self._run(lambda: self.service.todo("delete", todo_id=todo_id), self._after_todo)

    def _after_todo(self, res: Dict[str, Any]):
        self.data["todos"] = res["todos"]
        self._render_todos()
        self.on_status("✅ 할 일 목록을 업데이트했습니다." + ("" if res.get("online") else " (오프라인 · 로컬 저장)"), "#34d399")

    def _save_memo(self):
        text = self.memo_entry.get().strip()
        if not text:
            return
        self.memo_entry.delete(0, "end")

        def ok(res):
            self.data["memos"] = res["memos"]
            self._render_memos()
            self.on_status("📝 퀵 메모를 지식 금고에 저장했습니다." + ("" if res.get("online") else " (오프라인 · 색인은 다음 동기화 때)"),
                           "#34d399")
        self._run(lambda: self.service.memo(text), ok)

    def _start_pomodoro(self, minutes: int, break_minutes: int):
        self._run(lambda: self.service.timer("pomodoro", minutes, break_minutes), self._after_timer)

    def _stop_pomodoro(self):
        if not messagebox.askyesno("뽀모도로 종료", "진행 중인 뽀모도로를 종료할까요?\n(딥 워크 차단도 함께 해제됩니다)", parent=self.root):
            return
        self._run(lambda: self.service.timer("cancel_pomodoro"), self._after_timer)

    def _after_timer(self, res: Dict[str, Any]):
        self.data["timers"] = res["timers"]
        self._render_timers()
        if res.get("message"):
            self.on_status(res["message"], "#34d399")
