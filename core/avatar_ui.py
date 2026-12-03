"""
core/avatar_ui.py
[5-7] 피루 상태 반응형 아바타 (웹 대시보드 · 모바일 PWA 공용)

- 순수 SVG + CSS 애니메이션 오리지널 캐릭터 (외부 이미지·라이브러리 없음, 약 9KB)
- 서버가 보내는 {"type": "presence", "state": ...} 메시지에 따라 표정·색·소품·애니메이션이 바뀝니다.
  idle(대기) · thinking(생각 중) · tool(도구 실행 중) · speaking(말하는 중) · listening(듣는 중) ·
  focus(집중) · break(휴식) · sleep(새벽) · alert(알림) · happy(완료) · error(문제) · offline(연결 끊김)
- 화면 쪽에서도 메시지를 보내는 순간 바로 '생각 중'으로 바꿔 반응 지연을 없앱니다 (hint).
- 동작 줄이기(prefers-reduced-motion) 설정을 존중합니다.

사용: HTML <head>에 AVATAR_CSS, 표시할 곳에 avatar_markup(), </body> 앞에 AVATAR_JS를 넣고
      WebSocket 수신부에서 PiruAvatar.apply(data)를 호출합니다.
"""

AVATAR_CSS = r"""
.piru-av { --av: 44px; --c1: #7dd3fc; --c2: #2563eb; display: inline-flex; align-items: center; gap: 10px; cursor: pointer; user-select: none; -webkit-tap-highlight-color: transparent; }
.piru-av .pa-svg { width: var(--av); height: var(--av); overflow: visible; flex: 0 0 auto; filter: drop-shadow(0 0 6px color-mix(in srgb, var(--c1) 45%, transparent)); transition: filter .4s; }
.piru-av .pa-s1 { stop-color: var(--c1); transition: stop-color .5s; }
.piru-av .pa-s2 { stop-color: var(--c2); transition: stop-color .5s; }
.piru-av .pa-body { fill: url(#paGrad); }
.piru-av .pa-face { fill: rgba(255,255,255,.16); }
.piru-av .pa-shadow { fill: rgba(0,0,0,.35); }
.piru-av .pa-ant { stroke: var(--c2); stroke-width: 2.2; stroke-linecap: round; }
.piru-av .pa-tip { fill: var(--c1); }
.piru-av .pa-eye-open ellipse { fill: #0f172a; }
.piru-av .pa-glint { fill: #fff; }
.piru-av .pa-eye-happy path, .piru-av .pa-eye-closed path, .piru-av .pa-smile, .piru-av .pa-frown, .piru-av .pa-waves path { fill: none; stroke: #0f172a; stroke-width: 1.8; stroke-linecap: round; }
.piru-av .pa-waves path { stroke: var(--c1); stroke-width: 1.6; }
.piru-av .pa-talk { fill: #0f172a; }
.piru-av .pa-cheek { fill: #fb7185; opacity: .45; }
.piru-av .pa-band { fill: #ef4444; }
.piru-av .pa-sweat { fill: #7dd3fc; }
.piru-av .pa-dots circle { fill: var(--c1); }
.piru-av .pa-gear circle { fill: none; stroke: var(--c1); }
.piru-av .pa-gear .pa-hub { fill: var(--c1); stroke: none; }
.piru-av .pa-z, .piru-av .pa-bang, .piru-av .pa-cup { font: 700 9px sans-serif; fill: var(--c1); }
.piru-av .pa-bang { font-size: 14px; fill: #fbbf24; }
.piru-av .pa-cup { font-size: 10px; }
.piru-av .pa-spark path { fill: #fde047; }
.piru-av svg g, .piru-av svg path, .piru-av svg ellipse, .piru-av svg circle, .piru-av svg text, .piru-av svg rect { transform-box: fill-box; transform-origin: center; }
.piru-av .pa-opt { opacity: 0; transition: opacity .3s; }
.piru-av .pa-eye-open, .piru-av .pa-smile { transition: opacity .2s, transform .3s; }
.piru-av .pa-eye-open > * { animation: pa-blink 5.2s infinite; }
.piru-av .pa-bob { animation: pa-breathe 4s ease-in-out infinite; }
.piru-av .pa-text { display: flex; flex-direction: column; line-height: 1.2; min-width: 0; }
.piru-av .pa-label { font-size: .78rem; font-weight: 600; color: var(--c1); white-space: nowrap; transition: color .4s; }
.piru-av .pa-detail { font-size: .72rem; color: #8b949e; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 220px; }
.piru-av .pa-detail:empty { display: none; }
.piru-av .pa-line { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
.piru-av .pa-line .pa-detail::before { content: "· "; color: #6e7681; }

@keyframes pa-blink { 0%, 93%, 100% { transform: scaleY(1); } 95% { transform: scaleY(.1); } }
@keyframes pa-breathe { 0%, 100% { transform: translateY(0) scale(1); } 50% { transform: translateY(-.6px) scale(1.025); } }
@keyframes pa-bob-fast { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-1.4px); } }
@keyframes pa-bounce { 0%, 100% { transform: translateY(0); } 30% { transform: translateY(-4px); } 55% { transform: translateY(0); } 70% { transform: translateY(-1.5px); } }
@keyframes pa-talk { 0% { transform: scaleY(.35); } 100% { transform: scaleY(1.15); } }
@keyframes pa-dot { 0%, 100% { opacity: .2; transform: translateY(0); } 50% { opacity: 1; transform: translateY(-1.5px); } }
@keyframes pa-spin { to { transform: rotate(360deg); } }
@keyframes pa-pulse { 0%, 100% { opacity: .35; } 50% { opacity: 1; } }
@keyframes pa-wave { 0% { opacity: 0; transform: scale(.85); } 50% { opacity: 1; } 100% { opacity: 0; transform: scale(1.15); } }
@keyframes pa-float { 0% { opacity: 0; transform: translate(0, 3px); } 40% { opacity: 1; } 100% { opacity: 0; transform: translate(3px, -5px); } }
@keyframes pa-poke { 0%, 100% { transform: rotate(0); } 25% { transform: rotate(-9deg); } 60% { transform: rotate(7deg); } }
@keyframes pa-tip-glow { 0%, 100% { opacity: .55; } 50% { opacity: 1; } }

/* 상태별 색 */
.piru-av[data-state="thinking"] { --c1: #c4b5fd; --c2: #6d28d9; }
.piru-av[data-state="tool"] { --c1: #5eead4; --c2: #0f766e; }
.piru-av[data-state="speaking"] { --c1: #93c5fd; --c2: #1d4ed8; }
.piru-av[data-state="listening"] { --c1: #86efac; --c2: #15803d; }
.piru-av[data-state="focus"] { --c1: #fdba74; --c2: #c2410c; }
.piru-av[data-state="break"] { --c1: #a7f3d0; --c2: #047857; }
.piru-av[data-state="sleep"] { --c1: #a5b4fc; --c2: #3730a3; }
.piru-av[data-state="alert"] { --c1: #fde68a; --c2: #d97706; }
.piru-av[data-state="happy"] { --c1: #f9a8d4; --c2: #db2777; }
.piru-av[data-state="error"] { --c1: #fda4af; --c2: #be123c; }
.piru-av[data-state="offline"] { --c1: #9ca3af; --c2: #4b5563; }
.piru-av[data-state="offline"] .pa-svg, .piru-av[data-state="sleep"] .pa-svg { filter: none; opacity: .8; }

/* 생각 중: 눈이 위로, 생각 점 3개, 안테나 깜빡임 */
.piru-av[data-state="thinking"] .pa-eye-open { transform: translate(1.2px, -1.6px); }
.piru-av[data-state="thinking"] .pa-dots { opacity: 1; }
.piru-av[data-state="thinking"] .pa-dots circle { animation: pa-dot 1.2s infinite; }
.piru-av[data-state="thinking"] .pa-dots circle:nth-child(2) { animation-delay: .2s; }
.piru-av[data-state="thinking"] .pa-dots circle:nth-child(3) { animation-delay: .4s; }
.piru-av[data-state="thinking"] .pa-tip, .piru-av[data-state="tool"] .pa-tip, .piru-av[data-state="listening"] .pa-tip { animation: pa-tip-glow .8s infinite; }

/* 도구 실행: 톱니바퀴 회전, 눈 가늘게 */
.piru-av[data-state="tool"] .pa-gear { opacity: 1; animation: pa-spin 1.6s linear infinite; }
.piru-av[data-state="tool"] .pa-eye-open { transform: scaleY(.6); }

/* 말하는 중: 입 움직임, 빠른 들썩임 */
.piru-av[data-state="speaking"] .pa-smile { opacity: 0; }
.piru-av[data-state="speaking"] .pa-talk { opacity: 1; animation: pa-talk .22s ease-in-out infinite alternate; }
.piru-av[data-state="speaking"] .pa-bob { animation: pa-bob-fast .45s ease-in-out infinite; }

/* 듣는 중: 소리 물결, 눈 크게 */
.piru-av[data-state="listening"] .pa-waves { opacity: 1; }
.piru-av[data-state="listening"] .pa-waves path { animation: pa-wave 1.1s infinite; }
.piru-av[data-state="listening"] .pa-waves path:nth-child(2n) { animation-delay: .35s; }
.piru-av[data-state="listening"] .pa-eye-open { transform: scale(1.15); }

/* 집중: 머리띠, 결연한 눈 */
.piru-av[data-state="focus"] .pa-band { opacity: 1; }
.piru-av[data-state="focus"] .pa-eye-open { transform: scaleY(.7); }
.piru-av[data-state="focus"] .pa-bob { animation-duration: 6s; }

/* 휴식: 웃는 눈 + 컵 */
.piru-av[data-state="break"] .pa-eye-open, .piru-av[data-state="happy"] .pa-eye-open,
.piru-av[data-state="sleep"] .pa-eye-open, .piru-av[data-state="offline"] .pa-eye-open { opacity: 0; animation: none; }
.piru-av[data-state="break"] .pa-eye-happy, .piru-av[data-state="happy"] .pa-eye-happy { opacity: 1; }
.piru-av[data-state="break"] .pa-cup { opacity: 1; }

/* 새벽 · 연결 끊김: 감은 눈, zZ */
.piru-av[data-state="sleep"] .pa-eye-closed, .piru-av[data-state="offline"] .pa-eye-closed { opacity: 1; }
.piru-av[data-state="sleep"] .pa-z { animation: pa-float 3s infinite; }
.piru-av[data-state="sleep"] .pa-z2 { animation-delay: 1.4s; }
.piru-av[data-state="sleep"] .pa-bob { animation-duration: 7s; }
.piru-av[data-state="sleep"] .pa-cheek, .piru-av[data-state="offline"] .pa-cheek { opacity: .15; }

/* 알림: 느낌표 + 통통 */
.piru-av[data-state="alert"] .pa-bang { opacity: 1; animation: pa-pulse .7s infinite; }
.piru-av[data-state="alert"] .pa-bob, .piru-av[data-state="happy"] .pa-bob { animation: pa-bounce .9s ease-in-out 2; }
.piru-av[data-state="alert"] .pa-eye-open { transform: scale(1.15); }

/* 완료: 반짝 */
.piru-av[data-state="happy"] .pa-spark { opacity: 1; animation: pa-pulse .6s infinite; }

/* 문제: 땀방울 + 시무룩 */
.piru-av[data-state="error"] .pa-sweat { opacity: 1; }
.piru-av[data-state="error"] .pa-smile { opacity: 0; }
.piru-av[data-state="error"] .pa-frown { opacity: 1; }
.piru-av[data-state="error"] .pa-eye-open { transform: scaleY(.8) translateY(1px); }

/* 콕 찌르기 반응 */
.piru-av.pa-poked .pa-svg { animation: pa-poke .5s ease-in-out; }
.piru-av.pa-poked .pa-eye-open { opacity: 0; }
.piru-av.pa-poked .pa-eye-happy { opacity: 1; }

@media (prefers-reduced-motion: reduce) {
  .piru-av *, .piru-av.pa-poked .pa-svg { animation: none !important; }
}
"""

_SVG = r"""<svg class="pa-svg" viewBox="0 0 64 64" aria-hidden="true">
  <defs><radialGradient id="paGrad" cx="38%" cy="30%" r="75%"><stop offset="0%" class="pa-s1"/><stop offset="100%" class="pa-s2"/></radialGradient></defs>
  <ellipse class="pa-shadow" cx="32" cy="59" rx="14" ry="2.6"/>
  <g class="pa-bob">
    <g class="pa-waves pa-opt"><path d="M10 31 q-3.5 5.5 0 11"/><path d="M6 28 q-6 8.5 0 17"/><path d="M54 31 q3.5 5.5 0 11"/><path d="M58 28 q6 8.5 0 17"/></g>
    <line class="pa-ant" x1="32" y1="18" x2="32" y2="10"/>
    <circle class="pa-tip" cx="32" cy="7.5" r="3"/>
    <circle class="pa-body" cx="32" cy="37" r="19"/>
    <rect class="pa-band pa-opt" x="14" y="25.5" width="36" height="4.5" rx="2"/>
    <ellipse class="pa-face" cx="32" cy="39" rx="13.5" ry="10.5"/>
    <g class="pa-eye-open"><ellipse cx="26.5" cy="38" rx="2.6" ry="3.4"/><ellipse cx="37.5" cy="38" rx="2.6" ry="3.4"/><circle class="pa-glint" cx="27.4" cy="36.7" r=".9"/><circle class="pa-glint" cx="38.4" cy="36.7" r=".9"/></g>
    <g class="pa-eye-happy pa-opt"><path d="M23.6 39 q2.9 -4 5.8 0"/><path d="M34.6 39 q2.9 -4 5.8 0"/></g>
    <g class="pa-eye-closed pa-opt"><path d="M23.6 38.4 q2.9 2.6 5.8 0"/><path d="M34.6 38.4 q2.9 2.6 5.8 0"/></g>
    <circle class="pa-cheek" cx="21.5" cy="43" r="2.2"/><circle class="pa-cheek" cx="42.5" cy="43" r="2.2"/>
    <path class="pa-smile" d="M28.6 44 q3.4 3 6.8 0"/>
    <ellipse class="pa-talk pa-opt" cx="32" cy="45" rx="2.5" ry="2"/>
    <path class="pa-frown pa-opt" d="M28.6 46.2 q3.4 -2.6 6.8 0"/>
    <path class="pa-sweat pa-opt" d="M46.5 27 q2.6 4 0 6.2 q-2.6 -2.2 0 -6.2z"/>
  </g>
  <g class="pa-dots pa-opt"><circle cx="47" cy="15" r="1.9"/><circle cx="52.5" cy="10.5" r="2.3"/><circle cx="58.5" cy="5.5" r="2.7"/></g>
  <g class="pa-gear pa-opt"><circle cx="53" cy="13" r="5.4" stroke-width="3" stroke-dasharray="2.2 2"/><circle class="pa-hub" cx="53" cy="13" r="2"/></g>
  <text class="pa-z pa-opt" x="46" y="17">z</text><text class="pa-z pa-z2 pa-opt" x="52" y="10">Z</text>
  <text class="pa-bang pa-opt" x="50" y="19">!</text>
  <text class="pa-cup pa-opt" x="47" y="21">☕</text>
  <g class="pa-spark pa-opt"><path d="M10 14 l1.2 3 3 1.2 -3 1.2 -1.2 3 -1.2 -3 -3 -1.2 3 -1.2z"/><path d="M53 9 l.9 2.2 2.2 .9 -2.2 .9 -.9 2.2 -.9 -2.2 -2.2 -.9 2.2 -.9z"/></g>
</svg>"""


def avatar_markup(size_px: int = 44, show_text: bool = True, elem_id: str = "piru-avatar", heading_html: str = "",
                  extra_html: str = "") -> str:
    """heading_html을 주면 제목 아래에 상태 문구 한 줄(라벨 · 상세)을 붙이고, extra_html은 그 아래에 덧붙입니다."""
    line = '<span class="pa-line"><span class="pa-label">대기 중</span><span class="pa-detail"></span></span>'
    text = f'<span class="pa-text">{heading_html}{line}{extra_html}</span>' if show_text else ""
    return (f'<div class="piru-av" id="{elem_id}" data-state="idle" role="img" aria-label="피루 상태: 대기 중" '
            f'title="피루 상태" style="--av:{int(size_px)}px">{_SVG}{text}</div>')


AVATAR_JS = r"""
<script>
(function () {
  const LABELS = { idle: "대기 중", thinking: "생각 중…", tool: "도구 실행 중", speaking: "말하는 중", listening: "듣는 중",
    focus: "집중 모드", break: "휴식 중", sleep: "자는 중", alert: "알림!", happy: "완료!", error: "앗, 문제가 생겼어요", offline: "연결 끊김" };
  let server = { state: "idle", label: "대기 중", detail: "" };
  let hintTimer = null;
  let hinted = null;
  function render(state, label, detail) {
    document.querySelectorAll(".piru-av").forEach(function (el) {
      el.setAttribute("data-state", state);
      const l = el.querySelector(".pa-label");
      const d = el.querySelector(".pa-detail");
      const text = label || LABELS[state] || state;
      if (l) l.textContent = text;
      if (d) d.textContent = detail && detail !== text ? detail : "";
      el.setAttribute("aria-label", "피루 상태: " + text + (detail ? " · " + detail : ""));
      el.title = "피루 상태: " + text + (detail ? " · " + detail : "");
    });
  }
  function current() {
    if (hinted) return hinted;
    return server;
  }
  window.PiruAvatar = {
    apply: function (snap) {
      if (!snap || !snap.state) return;
      server = { state: snap.state, label: snap.label, detail: snap.detail || snap.ambient_detail || "" };
      if (snap.state === "focus" || snap.state === "break") server.detail = snap.detail || snap.ambient_detail || "";
      // 서버가 활동 상태를 보내면 화면 쪽 임시 표시는 해제
      if (hinted && snap.state !== "idle" && snap.state !== "focus" && snap.state !== "break" && snap.state !== "sleep") {
        hinted = null;
        if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
      }
      const c = current();
      render(c.state, c.label, c.detail);
    },
    hint: function (state, detail, ms) {
      hinted = { state: state, label: LABELS[state], detail: detail || "" };
      if (hintTimer) clearTimeout(hintTimer);
      hintTimer = setTimeout(function () { hinted = null; hintTimer = null; render(server.state, server.label, server.detail); }, ms || 20000);
      render(hinted.state, hinted.label, hinted.detail);
    },
    clearHint: function () {
      hinted = null;
      if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
      render(server.state, server.label, server.detail);
    },
    offline: function () { server = { state: "offline", label: LABELS.offline, detail: "" }; hinted = null; render("offline", LABELS.offline, ""); },
    state: function () { return current().state; }
  };
  document.addEventListener("click", function (e) {
    const el = e.target.closest && e.target.closest(".piru-av");
    if (!el) return;
    el.classList.remove("pa-poked");
    void el.offsetWidth;
    el.classList.add("pa-poked");
    setTimeout(function () { el.classList.remove("pa-poked"); }, 900);
  });
})();
</script>
"""
