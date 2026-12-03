"""
core/mode_ui.py
[5-7] 원클릭 모드 스위처 UI (웹 대시보드 · 모바일 PWA 공용)

- 현재 모드를 보여주는 칩 버튼 → 누르면 모드 4개 메뉴 → 한 번 눌러 전환 (POST /mode)
- 서버가 WebSocket으로 보내는 {"type": "mode", ...}를 받아 모든 기기의 칩을 동시에 갱신
- 전환되면 화면 아래에 짧은 알림(토스트)

사용: <head>에 MODE_CSS, 칩 자리에 mode_chip_markup(), 스크립트 앞에 MODE_JS를 넣고
      PiruMode.init({ headers: () => ({...인증 헤더}) }), WebSocket 수신부에서 PiruMode.apply(data).
"""

MODE_CSS = r"""
.pm-chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 999px; cursor: pointer;
  font-family: inherit; font-size: .8rem; font-weight: 600; line-height: 1.2; color: #e6edf3; background: rgba(110,118,129,.16); border: 1px solid rgba(110,118,129,.4);
  white-space: nowrap; transition: background .25s, border-color .25s; }
.pm-chip:hover { filter: brightness(1.3); }
.pm-chip .pm-caret { opacity: .6; font-size: .7em; }
.pm-chip[data-mode="coach"] { background: rgba(249,115,22,.16); border-color: rgba(249,115,22,.55); }
.pm-chip[data-mode="english"] { background: rgba(34,197,94,.14); border-color: rgba(34,197,94,.5); }
.pm-chip[data-mode="brainstorm"] { background: rgba(234,179,8,.15); border-color: rgba(234,179,8,.55); }
.pm-menu { position: fixed; z-index: 9999; min-width: 250px; max-width: calc(100vw - 16px); padding: 6px; border-radius: 12px;
  background: #161b22; border: 1px solid #30363d; box-shadow: 0 12px 32px rgba(0,0,0,.45); display: none; }
.pm-menu.show { display: block; }
.pm-item { display: flex; gap: 10px; align-items: flex-start; width: 100%; padding: 9px 10px; border: 0; border-radius: 8px;
  background: transparent; color: #e6edf3; text-align: left; cursor: pointer; font: inherit; }
.pm-item:hover, .pm-item:focus-visible { background: #21262d; outline: none; }
.pm-item .pm-emoji { font-size: 1.15rem; line-height: 1.3; }
.pm-item .pm-name { font-weight: 600; font-size: .88rem; }
.pm-item .pm-tag { font-size: .75rem; color: #8b949e; margin-top: 2px; }
.pm-item .pm-check { margin-left: auto; color: #58a6ff; font-weight: 700; visibility: hidden; }
.pm-item.current .pm-check { visibility: visible; }
.pm-toast { position: fixed; left: 50%; top: 84px; transform: translateX(-50%) translateY(-8px); z-index: 10000;
  padding: 9px 16px; border-radius: 999px; background: #1f2937; color: #f9fafb; border: 1px solid #374151;
  font-size: .85rem; opacity: 0; pointer-events: none; transition: opacity .25s, transform .25s; white-space: nowrap; }
.pm-toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }
"""


def mode_chip_markup(elem_id: str = "mode-chip", extra_class: str = "") -> str:
    cls = f"pm-chip {extra_class}".strip()
    return (f'<button type="button" class="{cls}" id="{elem_id}" data-mode="default" aria-haspopup="menu" '
            f'title="피루 대화 모드 바꾸기"><span class="pm-label">🫧 기본 비서</span><span class="pm-caret">▼</span></button>')


MODE_JS = r"""
<script>
(function () {
  let opts = { headers: function () { return { "Content-Type": "application/json" }; } };
  let state = { mode: "default", name: "기본 비서", emoji: "🫧", speech_lang: "ko-KR", modes: [] };
  let menu = null, toastEl = null, toastTimer = null, lastShown = null;

  function chips() { return document.querySelectorAll(".pm-chip"); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]; }); }

  function render() {
    chips().forEach(function (c) {
      c.dataset.mode = state.mode;
      const l = c.querySelector(".pm-label");
      if (l) l.textContent = state.emoji + " " + state.name;
      c.title = "피루 대화 모드: " + state.name + " (눌러서 바꾸기)";
    });
    if (menu) buildMenu();
  }

  function toast(text) {
    if (!toastEl) { toastEl = document.createElement("div"); toastEl.className = "pm-toast"; document.body.appendChild(toastEl); }
    toastEl.textContent = text;
    toastEl.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove("show"); }, 2200);
  }

  function buildMenu() {
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "pm-menu";
      menu.setAttribute("role", "menu");
      document.body.appendChild(menu);
      menu.addEventListener("click", function (e) {
        const it = e.target.closest(".pm-item");
        if (!it) return;
        close();
        choose(it.dataset.mode);
      });
    }
    const list = state.modes && state.modes.length ? state.modes : [{ id: state.mode, name: state.name, emoji: state.emoji, tagline: "" }];
    menu.innerHTML = list.map(function (m) {
      return '<button type="button" role="menuitemradio" class="pm-item' + (m.id === state.mode ? " current" : "") + '" data-mode="' + esc(m.id) + '"' +
        ' aria-checked="' + (m.id === state.mode) + '">' +
        '<span class="pm-emoji">' + esc(m.emoji) + '</span><span><div class="pm-name">' + esc(m.name) + '</div>' +
        '<div class="pm-tag">' + esc(m.tagline) + '</div></span><span class="pm-check">✓</span></button>';
    }).join("");
  }

  function open(anchor) {
    buildMenu();
    menu.classList.add("show");
    const r = anchor.getBoundingClientRect();
    const mh = menu.offsetHeight, mw = menu.offsetWidth;
    const below = r.bottom + 6 + mh <= window.innerHeight;
    menu.style.top = (below ? r.bottom + 6 : Math.max(8, r.top - 6 - mh)) + "px";
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - mw - 8)) + "px";
    const cur = menu.querySelector(".pm-item.current") || menu.querySelector(".pm-item");
    if (cur) cur.focus();
  }
  function close() { if (menu) menu.classList.remove("show"); }
  function isOpen() { return menu && menu.classList.contains("show"); }

  async function choose(modeId) {
    if (!modeId || modeId === state.mode) return;
    const prev = Object.assign({}, state);
    const m = (state.modes || []).find(function (x) { return x.id === modeId; });
    if (m) { state = Object.assign({}, state, { mode: m.id, name: m.name, emoji: m.emoji, speech_lang: m.speech_lang }); render(); }
    try {
      const res = await fetch("/mode", { method: "POST", headers: opts.headers(), body: JSON.stringify({ mode: modeId }) });
      if (!res.ok) throw new Error("HTTP " + res.status);
      window.PiruMode.apply(await res.json());
    } catch (e) {
      state = prev; render();
      toast("모드를 바꾸지 못했어요 (" + e.message + ")");
    }
  }

  document.addEventListener("click", function (e) {
    const chip = e.target.closest && e.target.closest(".pm-chip");
    if (chip) { if (isOpen()) close(); else open(chip); return; }
    if (isOpen() && !e.target.closest(".pm-menu")) close();
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && isOpen()) close(); });
  window.addEventListener("resize", close);

  window.PiruMode = {
    init: function (o) {
      opts = Object.assign(opts, o || {});
      fetch("/mode", { headers: opts.headers() }).then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d) window.PiruMode.apply(d, true); }).catch(function () {});
    },
    apply: function (snap, silent) {
      if (!snap || !snap.mode) return;
      const changed = lastShown !== null && lastShown !== snap.mode;
      state = { mode: snap.mode, name: snap.name, emoji: snap.emoji, speech_lang: snap.speech_lang || "ko-KR",
                modes: snap.modes || state.modes };
      render();
      if (changed && !silent) toast(state.emoji + " " + state.name + " 모드");
      lastShown = snap.mode;
    },
    current: function () { return state.mode; },
    speechLang: function () { return state.speech_lang || "ko-KR"; }
  };
})();
</script>
"""
