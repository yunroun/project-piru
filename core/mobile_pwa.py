"""
core/mobile_pwa.py
[Phase 4-A] 스마트폰 전용 설치형 PWA 웹 앱 (/mobile, /manifest.json, /sw.js, /mobile/icon.svg)
- 안드로이드 Chrome에서 '홈 화면에 추가 / 앱 설치' 시 네이티브 앱처럼 전체화면 실행
- PIRU_ACCESS_TOKEN 보안 로그인 화면(localStorage 자동 저장) 지원
- 접속 즉시 스마트폰 배터리 텔레메트리 보고 + Node RPC 명령(get_battery, vibrate, open_youtube_music 등) 실시간 응답
- [5-6] 백그라운드 웹 푸시 알림(🔔, Service Worker push) 및 모바일 음성 입력(🎤 16kHz WAV → /voice/transcribe)
  + 음성 질문 답변 폰 TTS 읽어주기. 두 기능 모두 브라우저 정책상 HTTPS(또는 localhost)에서만 동작합니다.
"""

MANIFEST_JSON = {
    "name": "피루 (Piru) Mobile Hub",
    "short_name": "피루",
    "description": "개인 전담 AI 동반자 피루 모바일 허브",
    "start_url": "/mobile",
    "scope": "/",
    "display": "standalone",
    "background_color": "#0b0f19",
    "theme_color": "#0b0f19",
    "orientation": "portrait",
    # [5-6] 안드로이드 '공유' 메뉴에 피루 표시 → 다른 앱의 링크·텍스트·파일을 PC로 텔레포트
    "share_target": {
        "action": "/mobile/share",
        "method": "POST",
        "enctype": "multipart/form-data",
        "params": {
            "title": "title",
            "text": "text",
            "url": "url",
            "files": [{"name": "files", "accept": ["*/*"]}],
        },
    },
    # [5-6] 홈 화면 아이콘 길게 누르기 → 바로 카메라 비전 열기
    "shortcuts": [
        {
            "name": "카메라로 묻기",
            "short_name": "카메라",
            "url": "/mobile?camera=1",
            "icons": [{"src": "/mobile/icon-192.png", "sizes": "192x192", "type": "image/png"}],
        }
    ],
    "icons": [
        {"src": "/mobile/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/mobile/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {
            "src": "/mobile/icon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any maskable",
        }
    ],
}

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#2563eb"/>
    </linearGradient>
  </defs>
  <rect width="192" height="192" rx="42" fill="#0b0f19"/>
  <circle cx="96" cy="96" r="64" fill="none" stroke="url(#g)" stroke-width="10"/>
  <circle cx="96" cy="96" r="38" fill="none" stroke="#60a5fa" stroke-width="4" stroke-dasharray="10 6"/>
  <text x="96" y="109" text-anchor="middle" fill="#f8fafc" font-family="sans-serif" font-size="42" font-weight="700">P</text>
</svg>
"""

SERVICE_WORKER_JS = """
// Piru SW v3 (Web Push + Share Target)
const SHARE_CACHE = "piru-share-inbox";
self.addEventListener("install", (event) => {
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  // [5-6] 안드로이드 '공유 → 피루': 공유 데이터에는 접속 토큰이 없으므로 SW가 잠시 보관하고,
  // 앱 화면(토큰 보유)에서 사용자가 확인 후 PC로 전송합니다.
  if (event.request.method === "POST" && url.pathname === "/mobile/share") {
    event.respondWith((async () => {
      try {
        const form = await event.request.formData();
        const cache = await caches.open(SHARE_CACHE);
        const meta = {
          title: form.get("title") || "",
          text: form.get("text") || "",
          url: form.get("url") || "",
          files: [],
          ts: Date.now(),
        };
        let i = 0;
        for (const f of form.getAll("files")) {
          if (!(f instanceof File) || !f.size) continue;
          const key = `/__share/file-${i++}`;
          await cache.put(key, new Response(f, { headers: { "Content-Type": f.type || "application/octet-stream" } }));
          meta.files.push({ key, name: f.name, size: f.size, type: f.type });
        }
        await cache.put("/__share/meta", new Response(JSON.stringify(meta), { headers: { "Content-Type": "application/json" } }));
      } catch (e) {}
      return Response.redirect("/mobile?shared=1", 303);
    })());
    return;
  }
  // 실시간 AI 허브이므로 네트워크 우선 통과 (설치 조건 충족용 경량 SW)
  event.respondWith(fetch(event.request));
});

// [5-6] 백그라운드 웹 푸시 수신 -> OS 알림 배너 + 진동
self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data ? event.data.text() : "" }; }
  const title = data.title || "피루 (Piru)";
  const options = {
    body: data.body || "",
    tag: data.tag || "piru",
    renotify: true,
    icon: "/mobile/icon-192.png",
    badge: "/mobile/badge-96.png",
    vibrate: [200, 100, 200],
    timestamp: data.timestamp || Date.now(),
    data: { url: data.url || "/mobile" },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/mobile";
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of all) {
      if (c.url.includes("/mobile") && "focus" in c) return c.focus();
    }
    return self.clients.openWindow(target);
  })());
});
"""


def render_icon_png(size: int, badge: bool = False) -> bytes:
    """Pillow로 PWA/알림용 PNG 아이콘을 생성합니다. (안드로이드 알림은 SVG 아이콘을 표시하지 못함)
    badge=True면 상태 표시줄용 흰색 단색 실루엣(투명 배경)을 만듭니다."""
    import io
    from PIL import Image, ImageDraw

    scale = size / 192.0
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    ring = (255, 255, 255, 255) if badge else (56, 189, 248, 255)
    if not badge:
        d.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(42 * scale), fill=(11, 15, 25, 255))
    r = 64 * scale
    c = size / 2
    d.ellipse([c - r, c - r, c + r, c + r], outline=ring, width=max(2, int(12 * scale)))
    # 'P' 글자: 폰트 의존성을 피하려고 도형으로 그립니다.
    stem_w = max(2, int(12 * scale))
    x0, y0, y1 = c - 18 * scale, c - 30 * scale, c + 30 * scale
    fg = (255, 255, 255, 255) if badge else (248, 250, 252, 255)
    d.rectangle([x0, y0, x0 + stem_w, y1], fill=fg)
    d.arc([x0 - 4 * scale, y0, x0 + 40 * scale, y0 + 36 * scale], start=-90, end=90, fill=fg, width=stem_w)
    d.rectangle([x0, y0, x0 + 18 * scale, y0 + stem_w], fill=fg)
    d.rectangle([x0, y0 + 36 * scale - stem_w, x0 + 18 * scale, y0 + 36 * scale], fill=fg)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

MOBILE_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <meta name="theme-color" content="#0b0f19" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" href="/mobile/icon.svg" type="image/svg+xml" />
  <title>피루 (Piru) Mobile</title>
  <style>
    :root {
      --bg: #0b0f19;
      --surface: #131a2a;
      --surface-2: #1c263b;
      --border: #26324d;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-strong: #2563eb;
      --ok: #34d399;
      --warn: #fbbf24;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    html, body {
      margin: 0;
      padding: 0;
      height: 100dvh;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Pretendard", "Malgun Gothic", sans-serif;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    header {
      padding: calc(12px + env(safe-area-inset-top)) 16px 12px;
      background: rgba(19, 26, 42, 0.94);
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      backdrop-filter: blur(10px);
    }
    .brand { display: flex; align-items: center; gap: 10px; }
    .dot {
      width: 10px; height: 10px; border-radius: 50%;
      background: var(--warn); box-shadow: 0 0 8px var(--warn);
    }
    .dot.online { background: var(--ok); box-shadow: 0 0 8px var(--ok); }
    .brand h1 { margin: 0; font-size: 1.05rem; font-weight: 700; }
    .sub { font-size: 0.72rem; color: var(--muted); }
    .header-actions { display: flex; align-items: center; gap: 8px; }
    .icon-btn {
      background: var(--surface-2);
      border: 1px solid var(--border);
      color: var(--text);
      border-radius: 10px;
      padding: 6px 10px;
      font-size: 0.78rem;
      cursor: pointer;
    }
    #chat-box {
      flex: 1;
      overflow-y: auto;
      padding: 14px 14px 10px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .msg {
      max-width: 88%;
      padding: 11px 14px;
      border-radius: 16px;
      line-height: 1.5;
      font-size: 0.94rem;
      word-break: break-word;
    }
    .msg.user {
      align-self: flex-end;
      background: linear-gradient(135deg, #2563eb, #1d4ed8);
      color: #fff;
      border-bottom-right-radius: 4px;
    }
    .msg.piru {
      align-self: flex-start;
      background: var(--surface);
      border: 1px solid var(--border);
      border-bottom-left-radius: 4px;
    }
    .msg.proactive {
      align-self: flex-start;
      background: rgba(251, 191, 36, 0.10);
      border: 1px solid rgba(251, 191, 36, 0.55);
      border-bottom-left-radius: 4px;
    }
    .label {
      font-size: 0.72rem;
      font-weight: 700;
      color: var(--accent);
      margin-bottom: 4px;
    }
    .msg.proactive .label { color: var(--warn); }
    .chips {
      display: flex;
      gap: 8px;
      padding: 8px 12px 4px;
      overflow-x: auto;
      scrollbar-width: none;
    }
    .chips::-webkit-scrollbar { display: none; }
    .chip {
      flex: 0 0 auto;
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text);
      border-radius: 999px;
      padding: 6px 12px;
      font-size: 0.8rem;
      cursor: pointer;
    }
    .chip:active { background: var(--surface-2); }
    footer {
      padding: 8px 12px calc(10px + env(safe-area-inset-bottom));
      background: var(--surface);
      border-top: 1px solid var(--border);
      display: flex;
      gap: 8px;
      align-items: center;
    }
    #user-input {
      flex: 1;
      background: var(--bg);
      border: 1px solid var(--border);
      color: var(--text);
      border-radius: 14px;
      padding: 11px 14px;
      font-size: 0.96rem;
      outline: none;
    }
    #user-input:focus { border-color: var(--accent); }
    #send-btn {
      background: var(--accent-strong);
      color: #fff;
      border: none;
      border-radius: 14px;
      padding: 11px 16px;
      font-size: 0.92rem;
      font-weight: 700;
      cursor: pointer;
    }
    #send-btn:disabled { opacity: 0.5; }
    .modal-backdrop {
      position: fixed; inset: 0;
      background: rgba(5, 8, 16, 0.82);
      display: none; align-items: center; justify-content: center;
      padding: 20px; z-index: 50;
    }
    .modal-backdrop.show { display: flex; }
    .modal {
      width: 100%; max-width: 360px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 20px;
    }
    .modal h2 { margin: 0 0 8px; font-size: 1.05rem; }
    .modal p { margin: 0 0 14px; font-size: 0.85rem; color: var(--muted); line-height: 1.45; }
    .modal input {
      width: 100%; padding: 10px 12px; border-radius: 10px;
      border: 1px solid var(--border); background: var(--bg); color: var(--text);
      margin-bottom: 12px; font-size: 0.92rem;
    }
    .modal-btns { display: flex; gap: 8px; justify-content: flex-end; }
    .icon-btn.on { border-color: var(--ok); color: var(--ok); }
    #mic-btn {
      flex: 0 0 auto;
      width: 46px; height: 46px;
      border-radius: 50%;
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--text);
      font-size: 1.2rem;
      cursor: pointer;
    }
    #mic-btn.recording {
      background: #dc2626; border-color: #dc2626; color: #fff;
      animation: pulse 1.1s ease-in-out infinite;
    }
    #mic-btn.busy { opacity: 0.6; }
    @keyframes pulse {
      0%, 100% { box-shadow: 0 0 0 0 rgba(220, 38, 38, 0.55); }
      50% { box-shadow: 0 0 0 10px rgba(220, 38, 38, 0); }
    }
    /* [5-6] 카메라 비전 어시스턴트 */
    #cam-overlay { position: fixed; inset: 0; background: #000; z-index: 60; display: none; flex-direction: column; }
    #cam-overlay.show { display: flex; }
    .cam-top {
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      padding: calc(10px + env(safe-area-inset-top)) 12px 8px; background: rgba(0, 0, 0, 0.6);
    }
    .cam-top .title { font-weight: 700; font-size: 0.95rem; }
    .cam-stage { position: relative; flex: 1; min-height: 120px; overflow: hidden; display: flex; align-items: center; justify-content: center; }
    #cam-video { width: 100%; height: 100%; object-fit: cover; }
    #cam-nopreview { color: #cbd5e1; text-align: center; padding: 24px; font-size: 0.9rem; line-height: 1.5; display: none; }
    #cam-thumb {
      position: absolute; top: 10px; right: 10px; width: 64px; height: 86px; object-fit: cover;
      border-radius: 8px; border: 2px solid #fff; display: none; box-shadow: 0 2px 8px rgba(0,0,0,0.6);
    }
    #cam-status {
      position: absolute; left: 50%; bottom: 10px; transform: translateX(-50%); max-width: calc(100% - 20px);
      text-align: center; font-size: 0.8rem; color: #fff; background: rgba(0, 0, 0, 0.55);
      border-radius: 999px; padding: 4px 12px;
    }
    #cam-status:empty { display: none; }
    .cam-modes { display: flex; gap: 6px; overflow-x: auto; padding: 8px 10px; background: rgba(0, 0, 0, 0.75); scrollbar-width: none; }
    .cam-modes::-webkit-scrollbar { display: none; }
    .cam-mode {
      flex: 0 0 auto; border-radius: 999px; padding: 5px 11px; font-size: 0.78rem;
      border: 1px solid #475569; background: transparent; color: #e2e8f0; cursor: pointer;
    }
    .cam-mode.active { background: var(--accent-strong); border-color: var(--accent-strong); color: #fff; }
    #cam-sheet {
      max-height: 42vh; overflow-y: auto; background: var(--surface); border-top: 1px solid var(--border);
      padding: 12px 14px; font-size: 0.9rem; line-height: 1.55; display: none;
    }
    #cam-sheet.show { display: block; }
    #cam-sheet.error { border-top-color: #dc2626; }
    .cam-sheet-actions { display: flex; gap: 6px; margin-top: 10px; flex-wrap: wrap; }
    .cam-bar {
      display: flex; gap: 8px; align-items: center;
      padding: 8px 10px calc(10px + env(safe-area-inset-bottom)); background: var(--surface);
    }
    .cam-round {
      flex: 0 0 auto; width: 42px; height: 42px; border-radius: 50%;
      border: 1px solid var(--border); background: var(--surface-2); color: var(--text); font-size: 1.05rem; cursor: pointer;
    }
    .cam-round.recording { background: #dc2626; border-color: #dc2626; color: #fff; animation: pulse 1.1s ease-in-out infinite; }
    .cam-round.on { border-color: var(--ok); color: var(--ok); }
    #cam-question {
      flex: 1; min-width: 0; background: var(--bg); border: 1px solid var(--border); color: var(--text);
      border-radius: 14px; padding: 10px 12px; font-size: 0.92rem; outline: none;
    }
    #cam-shutter {
      flex: 0 0 auto; width: 56px; height: 56px; border-radius: 50%;
      border: 4px solid #fff; background: var(--accent-strong); color: #fff; font-size: 1.25rem; cursor: pointer;
    }
    #cam-shutter.busy, #cam-ask.busy { opacity: 0.5; animation: pulse 1.1s ease-in-out infinite; }
    .msg.system {
      align-self: center;
      max-width: 94%;
      background: transparent;
      border: 1px dashed var(--border);
      color: var(--muted);
      font-size: 0.82rem;
    }
  /*PIRU_AVATAR_CSS*/
.brand .piru-av { gap: 8px; min-width: 0; }
.brand .piru-av .pa-detail { max-width: 120px; }
.brand { min-width: 0; flex: 1 1 auto; }
.brand .piru-av .pa-text { overflow: hidden; }
.brand .piru-av h1, .brand .piru-av .sub { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.header-actions { flex: 0 0 auto; }
.chips .pm-chip { font-size: .8rem; padding: 6px 12px; }
@media (max-width: 420px) { .brand .piru-av h1 { font-size: .95rem; } }
</style>
</head>
<body>
  <header>
    <div class="brand">
      <div class="dot" id="status-dot" style="display:none"></div>
      <!--PIRU_AVATAR-->
    </div>
    <div class="header-actions">
      <button class="icon-btn" id="battery-pill" title="스마트폰 배터리 텔레메트리">🔋 --%</button>
      <button class="icon-btn" id="push-btn" title="백그라운드 푸시 알림">🔕</button>
      <button class="icon-btn" id="new-chat-btn" title="새 대화 시작">🔄</button>
      <button class="icon-btn" id="token-btn" title="접속 토큰 설정">🔐</button>
    </div>
  </header>
  <!--PIRU_AVATAR_JS-->

  <div id="chat-box">
    <div class="msg piru">
      <div class="label">피루 (Piru)</div>
      반갑습니다. 모바일 허브가 준비되었습니다. 홈 화면에 추가해 두시면 앱처럼 바로 사용하실 수 있습니다.
    </div>
  </div>

  <div class="chips">
    <!--PIRU_MODE_CHIP-->
    <button class="chip" data-msg="아침 브리핑 해줘">☀️ 종합 브리핑</button>
    <button class="chip" data-msg="오늘 날씨 브리핑 해줘">🌤️ 오늘 날씨</button>
    <button class="chip" data-msg="오늘 일정 알려줘">📅 오늘 일정</button>
    <button class="chip" data-msg="할 일 목록 보여줘">✅ 할 일</button>
    <button class="chip" id="camera-chip" title="카메라로 책·화이트보드·기기 오류 화면을 비추면 바로 해설합니다">📷 카메라로 묻기</button>
    <button class="chip" id="voice-reply-chip"title="음성으로 물어본 질문의 답을 폰에서 읽어줍니다">🔊 음성 답변 ON</button>
    <button class="chip" id="teleport-chip" title="폰의 텍스트·링크·파일을 PC로 보냅니다">📤 PC로 보내기</button>
    <button class="chip" id="location-chip" title="앱이 열려 있는 동안 위치를 피루에게 공유합니다 (장소 등록·도착 감지)">📍 위치 공유 OFF</button>
  </div>

  <footer>
    <button id="mic-btn" title="음성으로 말하기 (탭하여 시작/종료)">🎤</button>
    <input type="text" id="user-input" placeholder="피루에게 말씀해 주세요..." autocomplete="off" />
    <button id="stop-btn" style="display:none;background:#dc2626;color:#fff;border:none;border-radius:14px;padding:11px 14px;font-size:0.9rem;font-weight:700;">중단</button>
    <button id="send-btn">전송</button>
  </footer>

  <div class="modal-backdrop" id="token-modal">
    <div class="modal">
      <h2>🔐 보안 접속 토큰 입력</h2>
      <p>서버에 <code>PIRU_ACCESS_TOKEN</code>이 설정되어 있습니다. 토큰을 입력하면 이 기기에 안전하게 저장됩니다.</p>
      <input type="password" id="token-input" placeholder="PIRU_ACCESS_TOKEN 입력" />
      <div class="modal-btns">
        <button class="icon-btn" id="token-cancel">닫기</button>
        <button class="icon-btn" id="token-save" style="background:#2563eb;border-color:#2563eb;">저장 후 연결</button>
      </div>
    </div>
  </div>

  <div class="modal-backdrop" id="teleport-modal">
    <div class="modal">
      <h2>📤 PC로 보내기</h2>
      <p>텍스트·링크는 PC 클립보드에 복사되고, 파일은 PC의 <code>다운로드\Piru_Teleport</code> 폴더에 저장됩니다. (자동으로 열거나 실행하지 않음)</p>
      <textarea id="teleport-text" rows="4" placeholder="보낼 텍스트나 링크" style="width:100%;padding:10px 12px;border-radius:10px;border:1px solid var(--border);background:var(--bg);color:var(--text);font-size:0.92rem;margin-bottom:10px;resize:vertical;"></textarea>
      <input type="file" id="teleport-file" multiple style="margin-bottom:6px;" />
      <div class="sub" id="teleport-shared-files" style="margin-bottom:12px;"></div>
      <div class="modal-btns">
        <button class="icon-btn" id="teleport-paste">📋 붙여넣기</button>
        <button class="icon-btn" id="teleport-cancel">닫기</button>
        <button class="icon-btn" id="teleport-send" style="background:#2563eb;border-color:#2563eb;">PC로 전송</button>
      </div>
    </div>
  </div>

  <div class="modal-backdrop" id="push-modal">
    <div class="modal">
      <h2>🔔 백그라운드 푸시 알림</h2>
      <p id="push-modal-desc">이 기기에서 푸시 알림이 켜져 있습니다. 피루 앱이 닫혀 있거나 화면이 꺼져 있어도 일정·워치 이상 징후·외출 준비 알림이 배너와 진동으로 도착합니다.</p>
      <div class="modal-btns">
        <button class="icon-btn" id="push-close">닫기</button>
        <button class="icon-btn" id="push-off" style="border-color:#dc2626;color:#fca5a5;">알림 끄기</button>
        <button class="icon-btn" id="push-test" style="background:#2563eb;border-color:#2563eb;">테스트 알림</button>
      </div>
    </div>
  </div>

  <div id="cam-overlay" aria-modal="true" role="dialog">
    <div class="cam-top">
      <button class="icon-btn" id="cam-close">✕ 닫기</button>
      <div class="title">📷 카메라 비전</div>
      <button class="icon-btn" id="cam-live" title="비추는 대상이 바뀌고 잠시 멈추면 자동으로 분석합니다">🔁 자동 OFF</button>
    </div>
    <div class="cam-stage">
      <video id="cam-video" autoplay playsinline muted></video>
      <div id="cam-nopreview">실시간 미리보기를 쓸 수 없습니다.<br>[📸]를 누르면 폰 카메라 앱으로 찍고,<br>[🖼️]로 갤러리 사진을 고를 수 있어요.</div>
      <img id="cam-thumb" alt="분석한 사진" />
      <div id="cam-status"></div>
    </div>
    <div class="cam-modes" id="cam-modes"></div>
    <div id="cam-sheet"></div>
    <div class="cam-bar">
      <button class="cam-round" id="cam-pick" title="갤러리에서 사진 고르기">🖼️</button>
      <button class="cam-round" id="cam-mic" title="음성으로 질문하기">🎤</button>
      <input type="text" id="cam-question" placeholder="질문 (선택) 예: 3번 문제 풀어줘" autocomplete="off" />
      <button class="cam-round" id="cam-ask" title="질문 보내기 (현재 장면 기준)">➤</button>
      <button id="cam-shutter" title="지금 장면 분석">📸</button>
    </div>
    <input type="file" id="cam-file-pick" accept="image/*" style="display:none" />
    <input type="file" id="cam-file-capture" accept="image/*" capture="environment" style="display:none" />
    <canvas id="cam-canvas" style="display:none"></canvas>
  </div>

  <script>
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }

    const DEVICE_ID = "android_phone";
    const chatBox = document.getElementById("chat-box");
    const userInput = document.getElementById("user-input");
    const sendBtn = document.getElementById("send-btn");
    const stopBtn = document.getElementById("stop-btn");
    const statusDot = document.getElementById("status-dot");
    const statusSub = document.getElementById("status-sub");
    const batteryPill = document.getElementById("battery-pill");
    const tokenModal = document.getElementById("token-modal");
    const tokenInput = document.getElementById("token-input");

    let ws = null;
    let currentEl = null;
    let currentRaw = "";
    let thinkingEl = null;
    let latestBattery = { level: null, charging: null };
    let speakThisReply = false;
    const micBtn = document.getElementById("mic-btn");
    const pushBtn = document.getElementById("push-btn");
    const pushModal = document.getElementById("push-modal");
    const voiceReplyChip = document.getElementById("voice-reply-chip");

    function authHeaders(extra) {
      const token = getToken();
      const h = Object.assign({}, extra || {});
      if (token) h["Authorization"] = `Bearer ${token}`;
      return h;
    }
    if (window.PiruMode) PiruMode.init({ headers: () => authHeaders({ "Content-Type": "application/json" }) });

    function addSystemNote(text) {
      const div = document.createElement("div");
      div.className = "msg system";
      div.innerHTML = renderSafeMarkdown(text);
      chatBox.appendChild(div);
      chatBox.scrollTop = chatBox.scrollHeight;
    }

    const INSECURE_HINT =
      "이 기능은 브라우저 보안 정책상 **HTTPS 연결**에서만 동작합니다. " +
      "PC에서 `python setup_remote_access.py https`를 실행해 안내되는 https:// 주소로 접속해 주세요.";

    // ---------------- [5-6] 웹 푸시 알림 ----------------
    const pushSupported = window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

    function urlB64ToUint8Array(b64) {
      const padding = "=".repeat((4 - (b64.length % 4)) % 4);
      const raw = atob((b64 + padding).replace(/-/g, "+").replace(/_/g, "/"));
      return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
    }

    async function currentPushSubscription() {
      if (!pushSupported) return null;
      const reg = await navigator.serviceWorker.ready;
      return reg.pushManager.getSubscription();
    }

    async function refreshPushButton() {
      if (!pushSupported) { pushBtn.textContent = "🔕"; pushBtn.classList.remove("on"); return; }
      const sub = await currentPushSubscription().catch(() => null);
      const on = Boolean(sub) && Notification.permission === "granted";
      pushBtn.textContent = on ? "🔔" : "🔕";
      pushBtn.classList.toggle("on", on);
      // 서버에 VAPID 키가 재생성됐거나 구독이 지워졌을 수 있으므로 켜져 있으면 조용히 재등록
      if (on) registerSubscription(sub).catch(() => {});
    }

    async function registerSubscription(sub) {
      const r = await fetch("/push/subscribe", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ subscription: sub.toJSON(), device_id: DEVICE_ID }),
      });
      if (!r.ok) throw new Error(`구독 등록 실패 (HTTP ${r.status})`);
    }

    async function enablePush() {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        addSystemNote("알림 권한이 거부되었습니다. 크롬 사이트 설정 → 알림에서 허용으로 바꿔 주세요.");
        return;
      }
      const keyRes = await fetch("/push/vapid-public-key", { headers: authHeaders() });
      if (!keyRes.ok) { addSystemNote(`서버 푸시 키 조회 실패 (HTTP ${keyRes.status})`); return; }
      const { public_key } = await keyRes.json();
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (sub) {
        // 서버 키가 바뀐 기존 구독은 재사용할 수 없으므로 교체
        const oldKey = sub.options && sub.options.applicationServerKey;
        const same = oldKey && btoa(String.fromCharCode(...new Uint8Array(oldKey))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "") === public_key;
        if (!same) { await sub.unsubscribe(); sub = null; }
      }
      if (!sub) {
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlB64ToUint8Array(public_key) });
      }
      await registerSubscription(sub);
      addSystemNote("🔔 백그라운드 푸시 알림을 켰습니다. 앱을 닫아도 능동 알림이 배너와 진동으로 도착합니다.");
      await refreshPushButton();
    }

    async function disablePush() {
      const sub = await currentPushSubscription();
      if (sub) {
        await fetch("/push/unsubscribe", {
          method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ endpoint: sub.endpoint }),
        }).catch(() => {});
        await sub.unsubscribe();
      }
      addSystemNote("🔕 푸시 알림을 껐습니다.");
      await refreshPushButton();
    }

    pushBtn.addEventListener("click", async () => {
      if (!pushSupported) { addSystemNote(INSECURE_HINT); return; }
      try {
        if (pushBtn.classList.contains("on")) pushModal.classList.add("show");
        else await enablePush();
      } catch (e) {
        addSystemNote(`푸시 알림 설정 오류: ${e.message || e}`);
      }
    });
    document.getElementById("push-close").addEventListener("click", () => pushModal.classList.remove("show"));
    document.getElementById("push-off").addEventListener("click", async () => {
      pushModal.classList.remove("show");
      await disablePush().catch((e) => addSystemNote(`알림 끄기 오류: ${e.message || e}`));
    });
    document.getElementById("push-test").addEventListener("click", async () => {
      pushModal.classList.remove("show");
      const r = await fetch("/push/test", { method: "POST", headers: authHeaders() }).catch(() => null);
      const data = r && r.ok ? await r.json() : null;
      addSystemNote(data ? `테스트 알림 발송: 성공 ${data.sent}건 / 실패 ${data.failed}건. 앱을 잠시 내려두면 배너로 보입니다.` : "테스트 알림 발송에 실패했습니다.");
    });

    // ---------------- [5-6] 모바일 음성 입력 ----------------
    // 브라우저에서 16kHz 모노 PCM을 직접 녹음해 WAV로 보내면, 서버의 피루 STT(Gemini → whisper 폴백)가 전사합니다.
    let rec = null;
    const MAX_REC_MS = 30000;
    const SILENCE_STOP_MS = 1600;
    const NO_SPEECH_CANCEL_MS = 8000;

    function encodeWav(samples, sampleRate) {
      const buf = new ArrayBuffer(44 + samples.length * 2);
      const v = new DataView(buf);
      const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
      w(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); w(8, "WAVE");
      w(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
      v.setUint32(24, sampleRate, true); v.setUint32(28, sampleRate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
      w(36, "data"); v.setUint32(40, samples.length * 2, true);
      for (let i = 0; i < samples.length; i++) {
        const s = Math.max(-1, Math.min(1, samples[i]));
        v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      }
      return new Blob([buf], { type: "audio/wav" });
    }

    function downsample(input, fromRate, toRate) {
      if (fromRate === toRate) return input;
      const ratio = fromRate / toRate;
      const out = new Float32Array(Math.floor(input.length / ratio));
      for (let i = 0; i < out.length; i++) {
        const start = Math.floor(i * ratio), end = Math.min(input.length, Math.floor((i + 1) * ratio));
        let sum = 0;
        for (let j = start; j < end; j++) sum += input[j];
        out[i] = sum / Math.max(1, end - start);
      }
      return out;
    }

    async function startRecording() {
      if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        addSystemNote(INSECURE_HINT);
        return;
      }
      if (window.speechSynthesis) window.speechSynthesis.cancel(); // 말하는 중이면 끊고 듣기 (Barge-In)
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
      } catch (e) {
        addSystemNote("마이크 권한이 필요합니다. 크롬 사이트 설정 → 마이크에서 허용해 주세요.");
        return;
      }
      let ctx;
      try { ctx = new AudioContext({ sampleRate: 16000 }); } catch (e) { ctx = new AudioContext(); }
      const src = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      const startedAt = Date.now();
      rec = { ctx, stream, src, proc, chunks: [], spoke: false, lastVoiceAt: startedAt, startedAt };
      proc.onaudioprocess = (e) => {
        if (!rec) return;
        const data = new Float32Array(e.inputBuffer.getChannelData(0));
        rec.chunks.push(data);
        let sum = 0;
        for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
        const rms = Math.sqrt(sum / data.length);
        const now = Date.now();
        if (rms > 0.02) { rec.spoke = true; rec.lastVoiceAt = now; }
        if (rec.spoke && now - rec.lastVoiceAt > SILENCE_STOP_MS) stopRecording(true);
        else if (!rec.spoke && now - rec.startedAt > NO_SPEECH_CANCEL_MS) stopRecording(false);
        else if (now - rec.startedAt > MAX_REC_MS) stopRecording(true);
      };
      src.connect(proc);
      proc.connect(ctx.destination);
      for (const b of [micBtn, camMicBtn]) { b.classList.add("recording"); b.textContent = "⏹"; }
      if (navigator.vibrate) navigator.vibrate(40);
    }

    async function stopRecording(submit) {
      if (!rec) return;
      const r = rec;
      rec = null;
      try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
      r.stream.getTracks().forEach((t) => t.stop());
      const rate = r.ctx.sampleRate;
      r.ctx.close().catch(() => {});
      for (const b of [micBtn, camMicBtn]) { b.classList.remove("recording"); b.textContent = "🎤"; }
      if (!submit || !r.spoke) {
        if (!r.spoke) addSystemNote("말소리가 감지되지 않아 녹음을 취소했습니다.");
        return;
      }
      const total = r.chunks.reduce((n, c) => n + c.length, 0);
      const merged = new Float32Array(total);
      let off = 0;
      for (const c of r.chunks) { merged.set(c, off); off += c.length; }
      const wav = encodeWav(downsample(merged, rate, 16000), 16000);

      micBtn.classList.add("busy");
      micBtn.disabled = true;
      userInput.placeholder = "음성을 받아 적는 중...";
      try {
        const res = await fetch("/voice/transcribe", { method: "POST", headers: authHeaders({ "Content-Type": "audio/wav" }), body: wav });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const text = (data.text || "").trim();
        if (text && camIsOpen()) { camQuestion.value = text; camAskQuestion({ question: text, voice: true }); }
        else if (text) sendText(text, { voice: true });
        else addSystemNote("음성을 알아듣지 못했습니다. 조금 더 또렷하게 다시 말씀해 주세요.");
      } catch (e) {
        addSystemNote(`음성 인식 실패: ${e.message || e}`);
      } finally {
        micBtn.classList.remove("busy");
        micBtn.disabled = false;
        userInput.placeholder = "피루에게 말씀해 주세요...";
      }
    }

    micBtn.addEventListener("click", () => { if (rec) stopRecording(true); else startRecording(); });

    // 음성으로 물어본 질문의 답변은 폰 자체 TTS로 읽어줍니다 (기본 ko-KR, 영어 회화 튜터 모드는 en-US).
    function voiceReplyEnabled() { return localStorage.getItem("piru_voice_reply") !== "off"; }
    function refreshVoiceReplyChip() { voiceReplyChip.textContent = voiceReplyEnabled() ? "🔊 음성 답변 ON" : "🔇 음성 답변 OFF"; }
    voiceReplyChip.addEventListener("click", () => {
      localStorage.setItem("piru_voice_reply", voiceReplyEnabled() ? "off" : "on");
      if (!voiceReplyEnabled() && window.speechSynthesis) window.speechSynthesis.cancel();
      refreshVoiceReplyChip();
    });
    refreshVoiceReplyChip();

    // ---------------- [5-6] PC ↔ 폰 텔레포트 ----------------
    const teleportModal = document.getElementById("teleport-modal");
    const teleportText = document.getElementById("teleport-text");
    const teleportFile = document.getElementById("teleport-file");
    const teleportSharedFiles = document.getElementById("teleport-shared-files");
    const seenTeleports = new Set();
    let sharedFilesFromOS = [];

    function formatSize(n) { return n >= 1048576 ? `${(n / 1048576).toFixed(1)}MB` : `${Math.max(1, Math.round(n / 1024))}KB`; }

    async function ackTeleport(ids) {
      try {
        await fetch("/teleport/ack", { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ ids }) });
      } catch (e) {}
    }

    function legacyCopy(text) {
      // Clipboard API가 거부될 때(포커스·권한 문제) 사용자 탭 제스처 안에서 동작하는 대체 복사
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.cssText = "position:fixed;top:-1000px;opacity:0;";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) {}
      ta.remove();
      return ok;
    }

    async function copyToPhoneClipboard(text, btn) {
      let ok = false;
      try {
        await navigator.clipboard.writeText(text);
        ok = true;
      } catch (e) {
        ok = legacyCopy(text);
      }
      btn.textContent = ok ? "✅ 복사됨" : "복사 실패 (길게 눌러 선택)";
    }

    function renderTeleport(item) {
      if (!item || seenTeleports.has(item.id)) return;
      seenTeleports.add(item.id);
      const card = document.createElement("div");
      card.className = "msg proactive";
      const label = item.kind === "file" ? "📲 PC에서 파일 도착" : item.kind === "url" ? "📲 PC에서 링크 도착" : "📲 PC에서 텍스트 도착";
      let html = `<div class="label">${label}</div>`;
      const actions = document.createElement("div");
      actions.style.cssText = "display:flex;gap:8px;margin-top:8px;flex-wrap:wrap;";
      if (item.kind === "file") {
        html += `${escapeHtml(item.filename)} <span class="sub">(${formatSize(item.size || 0)})</span>`;
        const dl = document.createElement("button");
        dl.className = "icon-btn";
        dl.textContent = "⬇️ 받기";
        dl.addEventListener("click", async () => {
          dl.disabled = true;
          dl.textContent = "받는 중...";
          try {
            const r = await fetch(item.download_url, { headers: authHeaders() });
            if (!r.ok) throw new Error(r.status === 404 ? "만료되었거나 이미 받은 파일" : `HTTP ${r.status}`);
            const blob = await r.blob();
            const a = document.createElement("a");
            a.href = URL.createObjectURL(blob);
            a.download = item.filename || "piru_file";
            document.body.appendChild(a);
            a.click();
            setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 4000);
            dl.textContent = "✅ 저장됨";
            ackTeleport([item.id]);
          } catch (e) {
            dl.disabled = false;
            dl.textContent = `다시 받기 (${e.message || e})`;
          }
        });
        actions.appendChild(dl);
      } else {
        // 민감 텍스트는 탭해야 보이도록 가림
        const shown = item.sensitive ? "•••• (민감 정보로 보여 가렸습니다 · 복사 버튼으로 사용)" : item.text;
        html += item.kind === "url" && !item.sensitive
          ? `<a href="${escapeHtml(item.text)}" target="_blank" rel="noopener noreferrer" style="color:#7dd3fc;word-break:break-all;">${escapeHtml(item.text)}</a>`
          : renderSafeMarkdown(shown);
        const cp = document.createElement("button");
        cp.className = "icon-btn";
        cp.textContent = "📋 폰에 복사";
        cp.addEventListener("click", () => copyToPhoneClipboard(item.text, cp));
        actions.appendChild(cp);
        if (item.kind === "url" && !item.sensitive) {
          const op = document.createElement("button");
          op.className = "icon-btn";
          op.textContent = "🔗 열기";
          op.addEventListener("click", () => window.open(item.text, "_blank", "noopener"));
          actions.appendChild(op);
        }
        // 텍스트는 화면에 표시된 순간 수신 완료 → 서버 사본 즉시 삭제
        ackTeleport([item.id]);
      }
      card.innerHTML = html;
      card.appendChild(actions);
      chatBox.appendChild(card);
      chatBox.scrollTop = chatBox.scrollHeight;
      if (navigator.vibrate) navigator.vibrate([60, 40, 60]);
    }

    async function loadPendingTeleports() {
      try {
        const r = await fetch("/teleport/pending", { headers: authHeaders() });
        if (!r.ok) return;
        const data = await r.json();
        (data.items || []).forEach(renderTeleport);
      } catch (e) {}
    }
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") loadPendingTeleports(); });

    function openTeleportModal(prefillText) {
      teleportText.value = prefillText || "";
      teleportFile.value = "";
      teleportSharedFiles.textContent = sharedFilesFromOS.length
        ? `공유받은 파일: ${sharedFilesFromOS.map((f) => `${f.name} (${formatSize(f.size)})`).join(", ")}`
        : "";
      teleportModal.classList.add("show");
    }

    async function sendFileToPC(file) {
      const r = await fetch("/teleport/to-pc/file", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name || "phone_file") }),
        body: file,
      });
      if (!r.ok) {
        let msg = `HTTP ${r.status}`;
        try { msg = (await r.json()).detail || msg; } catch (e) {}
        throw new Error(msg);
      }
      return r.json();
    }

    async function clearSharedInbox() {
      sharedFilesFromOS = [];
      try { await caches.delete("piru-share-inbox"); } catch (e) {}
    }

    document.getElementById("teleport-chip").addEventListener("click", () => openTeleportModal(""));
    document.getElementById("teleport-cancel").addEventListener("click", () => { teleportModal.classList.remove("show"); clearSharedInbox(); });
    document.getElementById("teleport-paste").addEventListener("click", async () => {
      try { teleportText.value = await navigator.clipboard.readText(); }
      catch (e) { addSystemNote("클립보드 읽기 권한이 없습니다. 입력칸을 길게 눌러 붙여넣어 주세요."); }
    });
    document.getElementById("teleport-send").addEventListener("click", async () => {
      const text = teleportText.value.trim();
      const files = [...teleportFile.files, ...sharedFilesFromOS];
      if (!text && !files.length) { addSystemNote("보낼 텍스트나 파일을 선택해 주세요."); return; }
      teleportModal.classList.remove("show");
      const results = [];
      try {
        if (text) {
          const r = await fetch("/teleport/to-pc/text", { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ text }) });
          if (!r.ok) throw new Error(`텍스트 전송 실패 (HTTP ${r.status})`);
          const d = await r.json();
          results.push(d.copied_to_clipboard ? "텍스트 → PC 클립보드 복사 완료" : "텍스트 전송됨 (PC 클립보드 복사 실패)");
        }
        for (const f of files) {
          const d = await sendFileToPC(f);
          results.push(`${d.filename} → PC 다운로드\\Piru_Teleport 저장`);
        }
        addSystemNote("📤 PC로 보냈습니다:\n" + results.map((x) => `- ${x}`).join("\n"));
      } catch (e) {
        addSystemNote(`PC로 보내기 실패: ${e.message || e}` + (results.length ? `\n(완료: ${results.join(", ")})` : ""));
      } finally {
        clearSharedInbox();
      }
    });

    // 안드로이드 '공유 → 피루'로 들어온 데이터 (SW가 Cache에 임시 보관)
    async function consumeOSShare() {
      if (!("caches" in window)) return;
      try {
        const cache = await caches.open("piru-share-inbox");
        const metaRes = await cache.match("/__share/meta");
        if (!metaRes) return;
        const meta = await metaRes.json();
        sharedFilesFromOS = [];
        for (const f of meta.files || []) {
          const res = await cache.match(f.key);
          if (res) sharedFilesFromOS.push(new File([await res.blob()], f.name, { type: f.type || "application/octet-stream" }));
        }
        const text = [meta.title, meta.text, meta.url].filter(Boolean).filter((v, i, arr) => arr.indexOf(v) === i).join("\n");
        openTeleportModal(text);
      } catch (e) {}
    }

    (function handleLaunchParams() {
      const params = new URLSearchParams(window.location.search);
      if (params.get("shared") === "1") consumeOSShare();
      if (params.has("shared") || params.has("teleport")) {
        history.replaceState(null, "", "/mobile");
      }
    })();

    // ---------------- [5-6] 위치 공유 (앱이 화면에 떠 있는 동안만) ----------------
    // 브라우저는 웹앱의 백그라운드 위치 접근을 허용하지 않습니다. 상시 도착/떠남 감지는
    // MacroDroid·Tasker 등 자동화 앱의 /location/event 웹훅을 사용하세요 (PIRU_GUIDE 섹션 6).
    const locationChip = document.getElementById("location-chip");
    let geoWatchId = null;
    let lastSentLoc = null;

    function locationEnabled() { return localStorage.getItem("piru_share_location") === "on"; }
    function refreshLocationChip() { locationChip.textContent = locationEnabled() ? "📍 위치 공유 ON" : "📍 위치 공유 OFF"; }

    function distanceM(a, b) {
      const R = 6371000, toRad = (d) => d * Math.PI / 180;
      const dLat = toRad(b.lat - a.lat), dLon = toRad(b.lon - a.lon);
      const h = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2;
      return 2 * R * Math.asin(Math.sqrt(h));
    }

    async function reportPosition(pos) {
      const cur = { lat: pos.coords.latitude, lon: pos.coords.longitude, accuracy: pos.coords.accuracy, ts: Date.now() };
      if (lastSentLoc && cur.ts - lastSentLoc.ts < 60000 && distanceM(lastSentLoc, cur) < 40) return;
      lastSentLoc = cur;
      try {
        await fetch("/location/update", {
          method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ lat: cur.lat, lon: cur.lon, accuracy: cur.accuracy, source: "pwa_foreground" }),
        });
      } catch (e) {}
    }

    function startLocationWatch() {
      if (geoWatchId !== null || !locationEnabled() || document.visibilityState !== "visible") return;
      if (!window.isSecureContext || !navigator.geolocation) return;
      geoWatchId = navigator.geolocation.watchPosition(reportPosition, (err) => {
        if (err.code === err.PERMISSION_DENIED) {
          localStorage.setItem("piru_share_location", "off");
          refreshLocationChip();
          stopLocationWatch();
          addSystemNote("위치 권한이 거부되었습니다. 크롬 사이트 설정 → 위치에서 허용해 주세요.");
        }
      }, { enableHighAccuracy: true, maximumAge: 30000, timeout: 20000 });
    }

    function stopLocationWatch() {
      if (geoWatchId !== null) { navigator.geolocation.clearWatch(geoWatchId); geoWatchId = null; }
    }

    locationChip.addEventListener("click", () => {
      if (!window.isSecureContext || !navigator.geolocation) { addSystemNote(INSECURE_HINT); return; }
      const next = locationEnabled() ? "off" : "on";
      localStorage.setItem("piru_share_location", next);
      refreshLocationChip();
      if (next === "on") {
        lastSentLoc = null;
        startLocationWatch();
        addSystemNote("📍 앱이 열려 있는 동안 위치를 공유합니다. 이제 '지금 위치를 집으로 등록해줘'처럼 말씀하실 수 있어요. (앱을 닫아도 도착을 감지하려면 자동화 앱 웹훅을 설정하세요)");
      } else {
        stopLocationWatch();
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") startLocationWatch(); else stopLocationWatch();
    });
    refreshLocationChip();
    startLocationWatch();

    // ---------------- [5-6] 실시간 카메라 비전 어시스턴트 ----------------
    // 미리보기 프레임을 폰에서 1280px로 축소·JPEG 재인코딩(EXIF/GPS 제거)해 서버로 보내고, 서버는 사진을 저장하지 않습니다.
    const CAM_MODES = [
      ["auto", "📷 자동"], ["book", "📖 책·문서"], ["whiteboard", "🧑‍🏫 화이트보드"],
      ["device_error", "🛠️ 오류 해결"], ["translate", "🌐 번역"], ["problem", "✏️ 문제 풀이"],
    ];
    const CAM_MAX_EDGE = 1280;
    const LIVE_CHECK_MS = 900;
    const LIVE_MIN_GAP_MS = 8000;
    const LIVE_MAX_SHOTS = 20;
    const camOverlay = document.getElementById("cam-overlay");
    const camVideo = document.getElementById("cam-video");
    const camCanvas = document.getElementById("cam-canvas");
    const camSheet = document.getElementById("cam-sheet");
    const camStatus = document.getElementById("cam-status");
    const camThumb = document.getElementById("cam-thumb");
    const camQuestion = document.getElementById("cam-question");
    const camShutter = document.getElementById("cam-shutter");
    const camAskBtn = document.getElementById("cam-ask");
    const camMicBtn = document.getElementById("cam-mic");
    const camLiveBtn = document.getElementById("cam-live");
    const camNoPreview = document.getElementById("cam-nopreview");
    const camFilePick = document.getElementById("cam-file-pick");
    const camFileCapture = document.getElementById("cam-file-capture");
    let camStream = null;
    let camMode = localStorage.getItem("piru_cam_mode") || "auto";
    let camBusy = false;
    let camLast = null; // { blob, answer, question, mode }
    let camLive = null;
    let camThumbUrl = null;

    function camIsOpen() { return camOverlay.classList.contains("show"); }
    function camHasPreview() { return Boolean(camStream) && camVideo.videoWidth > 0; }
    function camModeLabel(m) { const f = CAM_MODES.find((x) => x[0] === m); return f ? f[1] : "📷 자동"; }

    function camSetStatus(text) { camStatus.textContent = text || ""; }
    function camIdleStatus() {
      if (camLive) camSetStatus(`🔁 자동 분석 중 — 대상을 비추고 잠시 멈추면 분석합니다 (${camLive.count}/${LIVE_MAX_SHOTS})`);
      else camSetStatus(camHasPreview() ? `${camModeLabel(camMode)} 모드 · 📸를 누르거나 질문을 입력하세요` : "");
    }

    function renderCamModes() {
      const box = document.getElementById("cam-modes");
      box.innerHTML = "";
      for (const [key, label] of CAM_MODES) {
        const b = document.createElement("button");
        b.className = "cam-mode" + (key === camMode ? " active" : "");
        b.textContent = label;
        b.addEventListener("click", () => {
          camMode = key;
          localStorage.setItem("piru_cam_mode", key);
          renderCamModes();
          camIdleStatus();
        });
        box.appendChild(b);
      }
    }

    async function openCamera() {
      camOverlay.classList.add("show");
      renderCamModes();
      camVideo.style.display = "";
      camNoPreview.style.display = "none";
      if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        camVideo.style.display = "none";
        camNoPreview.style.display = "block";
        camSetStatus("HTTP 접속이라 실시간 미리보기·자동 분석은 꺼져 있습니다 (HTTPS 필요)");
        return;
      }
      try {
        camStream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1080 } },
          audio: false,
        });
        if (!camIsOpen()) { camStream.getTracks().forEach((t) => t.stop()); camStream = null; return; }
        camVideo.srcObject = camStream;
        await camVideo.play().catch(() => {});
        await new Promise((r) => { if (camVideo.videoWidth) r(); else camVideo.onloadedmetadata = () => r(); setTimeout(r, 3000); });
        camIdleStatus();
      } catch (e) {
        camVideo.style.display = "none";
        camNoPreview.style.display = "block";
        camSetStatus("카메라 권한이 필요합니다 (크롬 사이트 설정 → 카메라 허용)");
      }
    }

    function closeCamera() {
      stopCamLive();
      if (rec) stopRecording(false);
      if (camStream) camStream.getTracks().forEach((t) => t.stop());
      camStream = null;
      camVideo.srcObject = null;
      camOverlay.classList.remove("show");
    }

    function camDrawToBlob(source, sw, sh) {
      const scale = Math.min(1, CAM_MAX_EDGE / Math.max(sw, sh));
      camCanvas.width = Math.max(1, Math.round(sw * scale));
      camCanvas.height = Math.max(1, Math.round(sh * scale));
      camCanvas.getContext("2d").drawImage(source, 0, 0, camCanvas.width, camCanvas.height);
      return new Promise((resolve) => camCanvas.toBlob(resolve, "image/jpeg", 0.82));
    }

    function camCaptureFrame() {
      if (!camHasPreview()) return Promise.resolve(null);
      return camDrawToBlob(camVideo, camVideo.videoWidth, camVideo.videoHeight);
    }

    // 갤러리/카메라 앱 사진도 캔버스로 다시 그려 EXIF(촬영 위치 GPS 포함)를 제거하고 크기를 줄입니다.
    async function camNormalizeFile(file) {
      if (!file) return null;
      let bmp = null;
      try { bmp = await createImageBitmap(file, { imageOrientation: "from-image" }); } catch (e) {}
      if (!bmp) {
        bmp = await new Promise((resolve, reject) => {
          const url = URL.createObjectURL(file);
          const img = new Image();
          img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
          img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("이 형식의 사진은 열 수 없습니다 (JPEG/PNG로 다시 시도)")); };
          img.src = url;
        });
      }
      return camDrawToBlob(bmp, bmp.width || bmp.naturalWidth, bmp.height || bmp.naturalHeight);
    }

    function camShowThumb(blob) {
      if (camThumbUrl) URL.revokeObjectURL(camThumbUrl);
      camThumbUrl = URL.createObjectURL(blob);
      camThumb.src = camThumbUrl;
      camThumb.style.display = "block";
    }

    function camRenderAnswer(text, ok) {
      camSheet.classList.add("show");
      camSheet.classList.toggle("error", !ok);
      camSheet.innerHTML = `<div class="label">${ok ? "피루 · " + escapeHtml(camModeLabel(camLast ? camLast.mode : camMode)) : "⚠️ 분석 실패"}</div>` + renderSafeMarkdown(text);
      if (ok) {
        const actions = document.createElement("div");
        actions.className = "cam-sheet-actions";
        const mk = (label, fn) => { const b = document.createElement("button"); b.className = "icon-btn"; b.textContent = label; b.addEventListener("click", fn); actions.appendChild(b); return b; };
        mk("🔊 읽어주기", () => speakReply(text));
        const saveBtn = mk("💾 노트 저장", async () => {
          saveBtn.disabled = true;
          try {
            const r = await fetch("/vision/save", {
              method: "POST",
              headers: authHeaders({ "Content-Type": "application/json" }),
              body: JSON.stringify({ answer: text, mode: camLast ? camLast.mode : camMode, question: camLast ? camLast.question : "" }),
            });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
            saveBtn.textContent = "✅ 저장됨";
            addSystemNote(`💾 카메라 노트를 지식 금고에 저장했습니다: \`${d.filename}\``);
          } catch (e) {
            saveBtn.disabled = false;
            saveBtn.textContent = "💾 다시 저장";
            addSystemNote(`노트 저장 실패: ${e.message || e}`);
          }
        });
        mk("💬 채팅으로", () => closeCamera());
        camSheet.appendChild(actions);
      }
      camSheet.scrollTop = 0;
    }

    function camMirrorToChat(question, mode, answer) {
      const u = document.createElement("div");
      u.className = "msg user";
      u.textContent = `📷 [${camModeLabel(mode)}] ${question || "이 장면 설명해줘"}`;
      chatBox.appendChild(u);
      const p = document.createElement("div");
      p.className = "msg piru";
      p.innerHTML = `<div class="label">피루 (Piru)</div>` + renderSafeMarkdown(answer);
      chatBox.appendChild(p);
      chatBox.scrollTop = chatBox.scrollHeight;
    }

    function camSetBusy(on) {
      camShutter.classList.toggle("busy", on);
      camAskBtn.classList.toggle("busy", on);
      camShutter.disabled = on;
      camAskBtn.disabled = on;
      if (on) camSetStatus("🔍 피루가 보고 있습니다...");
      else camIdleStatus();
    }

    async function camAnalyze(blob, opts) {
      opts = opts || {};
      if (camBusy || !blob) return;
      camBusy = true;
      const question = (opts.question !== undefined ? opts.question : camQuestion.value).trim();
      const mode = camMode;
      camShowThumb(blob);
      camSetBusy(true);
      try {
        const r = await fetch("/vision/analyze", {
          method: "POST",
          headers: authHeaders({
            "Content-Type": blob.type || "image/jpeg",
            "X-Vision-Mode": mode,
            "X-Vision-Question": encodeURIComponent(question),
            "X-Session-Id": DEVICE_ID,
            "X-Vision-Followup": opts.followup ? "1" : "0",
          }),
          body: blob,
        });
        if (r.status === 401 || r.status === 403) { tokenModal.classList.add("show"); throw new Error("접속 토큰이 필요합니다"); }
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
        const ok = data.status === "success";
        if (ok) {
          camLast = { blob, answer: data.reply, question, mode };
          camMirrorToChat(question, mode, data.reply);
          camQuestion.value = "";
          if (navigator.vibrate) navigator.vibrate(40);
          if ((opts.voice || camLive) && voiceReplyEnabled()) speakReply(data.reply);
        }
        camRenderAnswer(data.reply || "응답이 비어 있습니다.", ok);
      } catch (e) {
        camRenderAnswer(`카메라 분석 실패: ${e.message || e}`, false);
      } finally {
        camBusy = false;
        camSetBusy(false);
      }
    }

    // 📸: 지금 장면을 새로 분석 (미리보기가 없으면 폰 카메라 앱으로 촬영)
    async function camShoot() {
      if (camBusy) return;
      if (!camHasPreview()) { camFileCapture.click(); return; }
      await camAnalyze(await camCaptureFrame(), { followup: false });
    }

    // ➤ / 음성 질문: 같은 장면에 대한 후속 질문 (미리보기가 있으면 최신 프레임, 없으면 직전 사진 재사용)
    async function camAskQuestion(opts) {
      opts = opts || {};
      if (camBusy) return;
      const question = (opts.question !== undefined ? opts.question : camQuestion.value).trim();
      if (!question) { camQuestion.focus(); return; }
      let blob = camHasPreview() ? await camCaptureFrame() : (camLast ? camLast.blob : null);
      if (!blob) { addSystemNote("먼저 📸로 사진을 찍거나 🖼️로 사진을 골라 주세요."); camSetStatus("먼저 📸로 촬영하거나 🖼️로 사진을 골라 주세요"); return; }
      await camAnalyze(blob, { question, followup: Boolean(camLast), voice: opts.voice });
    }

    async function camOnFile(input) {
      const file = input.files && input.files[0];
      input.value = "";
      if (!file) return;
      try {
        await camAnalyze(await camNormalizeFile(file), { followup: false });
      } catch (e) {
        camRenderAnswer(`사진을 읽지 못했습니다: ${e.message || e}`, false);
      }
    }

    // 🔁 자동 분석: 32x24 흑백 축소본으로 움직임을 재서, 장면이 바뀐 뒤 1.8초 정도 멈추면 자동으로 1장 분석
    function camFrameSignature() {
      const c = camFrameSignature.canvas || (camFrameSignature.canvas = document.createElement("canvas"));
      c.width = 32; c.height = 24;
      const ctx = c.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(camVideo, 0, 0, 32, 24);
      const px = ctx.getImageData(0, 0, 32, 24).data;
      const sig = new Uint8Array(32 * 24);
      for (let i = 0; i < sig.length; i++) sig[i] = (px[i * 4] * 3 + px[i * 4 + 1] * 6 + px[i * 4 + 2]) / 10;
      return sig;
    }
    function camSigDiff(a, b) {
      if (!a || !b) return 1;
      let s = 0;
      for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]);
      return s / (a.length * 255);
    }

    async function camLiveTick() {
      if (!camLive || camBusy || !camHasPreview() || document.visibilityState !== "visible") return;
      const sig = camFrameSignature();
      const motion = camSigDiff(sig, camLive.prev);
      camLive.prev = sig;
      camLive.stable = motion < 0.025 ? camLive.stable + 1 : 0;
      const changed = camSigDiff(sig, camLive.analyzed) > 0.08;
      if (camLive.stable >= 2 && changed && Date.now() - camLive.lastShotAt > LIVE_MIN_GAP_MS) {
        camLive.analyzed = sig;
        camLive.lastShotAt = Date.now();
        camLive.count += 1;
        await camAnalyze(await camCaptureFrame(), { followup: false, question: camQuestion.value });
        if (camLive && camLive.count >= LIVE_MAX_SHOTS) {
          stopCamLive();
          camSetStatus(`자동 분석을 ${LIVE_MAX_SHOTS}회 실행해 일시 정지했습니다 (요금·배터리 보호). 다시 켜려면 🔁`);
        }
      }
    }

    function startCamLive() {
      if (!camHasPreview()) { camSetStatus("자동 분석은 HTTPS 실시간 미리보기에서만 쓸 수 있습니다"); return; }
      camLive = { prev: null, analyzed: null, stable: 0, lastShotAt: 0, count: 0, timer: setInterval(camLiveTick, LIVE_CHECK_MS) };
      camLiveBtn.textContent = "🔁 자동 ON";
      camLiveBtn.classList.add("on");
      camIdleStatus();
    }
    function stopCamLive() {
      if (camLive) clearInterval(camLive.timer);
      camLive = null;
      camLiveBtn.textContent = "🔁 자동 OFF";
      camLiveBtn.classList.remove("on");
    }

    document.getElementById("camera-chip").addEventListener("click", () => openCamera());
    document.getElementById("cam-close").addEventListener("click", () => closeCamera());
    document.getElementById("cam-pick").addEventListener("click", () => camFilePick.click());
    camFilePick.addEventListener("change", () => camOnFile(camFilePick));
    camFileCapture.addEventListener("change", () => camOnFile(camFileCapture));
    camShutter.addEventListener("click", () => camShoot());
    camAskBtn.addEventListener("click", () => camAskQuestion());
    camQuestion.addEventListener("keydown", (e) => { if (e.key === "Enter") camAskQuestion(); });
    camLiveBtn.addEventListener("click", () => { if (camLive) { stopCamLive(); camIdleStatus(); } else startCamLive(); });
    camMicBtn.addEventListener("click", () => { if (rec) stopRecording(true); else startRecording(); });
    // 앱이 백그라운드로 가면 카메라를 바로 끕니다 (프라이버시·배터리)
    document.addEventListener("visibilitychange", () => { if (document.visibilityState !== "visible" && camIsOpen()) closeCamera(); });

    function speakReply(raw) {
      if (!window.speechSynthesis || !raw) return;
      const plain = raw
        .replace(/```[\s\S]*?```/g, " 코드 블록은 화면을 확인해 주세요. ")
        .replace(/[*_`#>|]/g, "")
        .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
        .replace(/https?:\/\/\S+/g, "링크")
        .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, "")
        .slice(0, 900);
      const u = new SpeechSynthesisUtterance(plain);
      u.lang = (window.PiruMode && PiruMode.speechLang()) || "ko-KR";
      const prefix = u.lang.slice(0, 2);
      const voice = window.speechSynthesis.getVoices().find((v) => v.lang && v.lang.startsWith(prefix));
      if (voice) u.voice = voice;
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(u);
    }

    function getToken() {
      const q = new URLSearchParams(window.location.search).get("token");
      if (q) {
        localStorage.setItem("piru_access_token", q);
        return q;
      }
      return localStorage.getItem("piru_access_token") || "";
    }

    function escapeHtml(str) {
      return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function renderSafeMarkdown(raw) {
      let safe = escapeHtml(raw);
      // 모델이 가끔 쓰는 제목(###)·구분선(---)·'* ' 목록을 모바일에서 깨지지 않게 변환
      safe = safe.replace(/^[ \t]*#{1,6}[ \t]+(.+)$/gm, "**$1**");
      safe = safe.replace(/^[ \t]*(-{3,}|\*{3,}|_{3,})[ \t]*$/gm, '<hr style="border:none;border-top:1px solid #334155;margin:8px 0;">');
      safe = safe.replace(/^([ \t]*)[*+][ \t]+/gm, "$1• ");
      safe = safe.replace(/`([^`]+)`/g, '<code style="background:#0b0f19;padding:2px 5px;border-radius:4px;color:#7dd3fc;">$1</code>');
      safe = safe.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
      safe = safe.replace(/\*([^*\n]+)\*/g, '<em>$1</em>');
      safe = safe.replace(/\n/g, '<br>');
      return safe;
    }

    function pushTelemetry() {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      ws.send(JSON.stringify({
        type: "node_telemetry",
        telemetry: {
          platform: navigator.userAgent.includes("Android") ? "Android" : "MobileWeb",
          battery_percent: latestBattery.level,
          charging: latestBattery.charging,
          // 서버는 앱이 화면에 떠 있을 때만 웹 푸시를 생략합니다 (중복 알림 방지)
          page_visible: document.visibilityState === "visible",
          secure_context: window.isSecureContext,
          capabilities: ["get_battery", "vibrate", "open_youtube_music", "open_url", "ping", "voice_input", "web_push", "camera_vision"]
        }
      }));
    }
    document.addEventListener("visibilitychange", pushTelemetry);

    async function initBatteryMonitor() {
      if (!navigator.getBattery) return;
      try {
        const bat = await navigator.getBattery();
        const update = () => {
          latestBattery.level = Math.round(bat.level * 100);
          latestBattery.charging = Boolean(bat.charging);
          batteryPill.textContent = `${latestBattery.charging ? "⚡" : "🔋"} ${latestBattery.level}%`;
          pushTelemetry();
        };
        update();
        bat.addEventListener("levelchange", update);
        bat.addEventListener("chargingchange", update);
      } catch (e) {}
    }

    async function handleRpcRequest(data) {
      const reqId = data.request_id;
      const action = data.action;
      const params = data.params || {};
      let status = "ok";
      let result = {};
      let message = "";

      try {
        if (action === "ping") {
          result = { alive: true, device: DEVICE_ID };
          message = "스마트폰 노드가 정상 응답했습니다.";
        } else if (action === "get_battery") {
          if (navigator.getBattery) {
            const bat = await navigator.getBattery();
            latestBattery.level = Math.round(bat.level * 100);
            latestBattery.charging = Boolean(bat.charging);
          }
          result = { battery_percent: latestBattery.level, charging: latestBattery.charging };
          message = latestBattery.level !== null
            ? `스마트폰 배터리 ${latestBattery.level}% (${latestBattery.charging ? "충전 중" : "배터리 사용 중"})`
            : "브라우저에서 배터리 정보를 지원하지 않습니다.";
        } else if (action === "vibrate") {
          const pattern = params.pattern || [200, 100, 200];
          if (navigator.vibrate) navigator.vibrate(pattern);
          result = { vibrated: true };
          message = "스마트폰 진동 알림을 실행했습니다.";
        } else if (action === "open_youtube_music") {
          const query = encodeURIComponent(params.query || "");
          const url = query ? `https://music.youtube.com/search?q=${query}` : "https://music.youtube.com/";
          window.open(url, "_blank");
          result = { url };
          message = `유튜브 뮤직을 열었습니다 (${params.query || "홈"}).`;
        } else if (action === "open_url") {
          const url = params.url || "";
          if (url) window.open(url, "_blank");
          result = { url };
          message = `URL을 열었습니다: ${url}`;
        } else {
          status = "unsupported";
          message = `지원하지 않는 모바일 RPC 명령: ${action}`;
        }
      } catch (err) {
        status = "error";
        message = String(err);
      }

      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({
          type: "rpc_response",
          request_id: reqId,
          status,
          result,
          message
        }));
      }
    }

    function connect() {
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      const token = getToken();
      const q = token ? `?token=${encodeURIComponent(token)}` : "";
      const wsUrl = `${protocol}//${window.location.host}/ws/${DEVICE_ID}${q}`;

      ws = new WebSocket(wsUrl);
      ws.onopen = () => {
        statusDot.classList.add("online");
        statusSub.textContent = "중앙 허브 연결됨 (android_phone)";
        pushTelemetry();
      };
      ws.onmessage = (event) => {
        const data = JSON.parse(event.data);

        if (data.type === "presence") {
          if (window.PiruAvatar) PiruAvatar.apply(data);
          return;
        }
        if (data.type === "mode") {
          if (window.PiruMode) PiruMode.apply(data);
          return;
        }
        if (data.type === "rpc_request") {
          handleRpcRequest(data);
          return;
        }
        if (data.type === "teleport") {
          renderTeleport(data.item);
          return;
        }
        if (data.type === "proactive_event") {
          const p = data.payload || {};
          const title = p.title || (data.topic === "subagent.completed" ? "백그라운드 워커 완료" : "피루 능동 알림");
          const body = p.message || p.summary || JSON.stringify(p);
          const card = document.createElement("div");
          card.className = "msg proactive";
          card.innerHTML = `<div class="label">🔔 ${escapeHtml(title)}</div>` + renderSafeMarkdown(body);
          chatBox.appendChild(card);
          chatBox.scrollTop = chatBox.scrollHeight;
          if (navigator.vibrate) navigator.vibrate([120, 80, 120]);
          return;
        }
        if (thinkingEl && (data.type === "stream_chunk" || data.type === "stream_end")) {
          thinkingEl.remove();
          thinkingEl = null;
        }
        if (data.type === "stream_chunk") {
          if (!currentEl) {
            currentEl = document.createElement("div");
            currentEl.className = "msg piru";
            currentRaw = "";
            chatBox.appendChild(currentEl);
          }
          currentRaw += data.chunk;
          currentEl.innerHTML = `<div class="label">피루 (Piru)</div>` + renderSafeMarkdown(currentRaw);
          chatBox.scrollTop = chatBox.scrollHeight;
        } else if (data.type === "stream_end") {
          if (window.PiruAvatar) PiruAvatar.clearHint();
          if (speakThisReply) speakReply(currentRaw);
          speakThisReply = false;
          currentEl = null;
          currentRaw = "";
          sendBtn.disabled = false;
          userInput.disabled = false;
          stopBtn.style.display = "none";
        }
      };
      ws.onclose = (ev) => {
        statusDot.classList.remove("online");
        if (window.PiruAvatar) PiruAvatar.offline();
        if (ev.code === 1008) {
          statusSub.textContent = "인증 토큰 필요";
          tokenModal.classList.add("show");
          return;
        }
        statusSub.textContent = "재연결 중...";
        setTimeout(connect, 3000);
      };
    }

    function sendText(text, opts) {
      const clean = (text || "").trim();
      if (!clean) return;
      if (!ws || ws.readyState !== WebSocket.OPEN) {
        statusSub.textContent = "서버와 재연결 중입니다...";
        return;
      }
      if (window.PiruAvatar) PiruAvatar.hint("thinking");
      const viaVoice = Boolean(opts && opts.voice);
      speakThisReply = viaVoice && voiceReplyEnabled();
      const u = document.createElement("div");
      u.className = "msg user";
      u.textContent = viaVoice ? `🎤 ${clean}` : clean;
      chatBox.appendChild(u);

      thinkingEl = document.createElement("div");
      thinkingEl.className = "msg piru";
      thinkingEl.innerHTML = `<div class="label">피루 (Piru)</div>확인 중입니다...`;
      chatBox.appendChild(thinkingEl);
      chatBox.scrollTop = chatBox.scrollHeight;

      sendBtn.disabled = true;
      userInput.disabled = true;
      stopBtn.style.display = "inline-block";
      ws.send(JSON.stringify({ message: clean }));
      userInput.value = "";
    }

    stopBtn.addEventListener("click", () => {
      speakThisReply = false;
      if (window.speechSynthesis) window.speechSynthesis.cancel();
      if (thinkingEl) { thinkingEl.remove(); thinkingEl = null; }
      currentEl = null;
      currentRaw = "";
      sendBtn.disabled = false;
      userInput.disabled = false;
      stopBtn.style.display = "none";
      if (ws && ws.readyState === WebSocket.OPEN) ws.close();
    });

    sendBtn.addEventListener("click", () => sendText(userInput.value));
    userInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") sendText(userInput.value);
    });
    document.querySelectorAll(".chip[data-msg]").forEach((btn) => {
      btn.addEventListener("click", () => sendText(btn.dataset.msg));
    });
    document.getElementById("token-btn").addEventListener("click", () => {
      tokenInput.value = getToken();
      tokenModal.classList.add("show");
    });
    document.getElementById("token-cancel").addEventListener("click", () => {
      tokenModal.classList.remove("show");
    });
    document.getElementById("token-save").addEventListener("click", () => {
      localStorage.setItem("piru_access_token", tokenInput.value.trim());
      tokenModal.classList.remove("show");
      if (ws) ws.close();
      connect();
    });

    async function loadMobileHistory() {
      try {
        const token = getToken();
        const q = token ? `&token=${encodeURIComponent(token)}` : "";
        const r = await fetch(`/history?session_id=${DEVICE_ID}${q}`);
        if (!r.ok) return;
        const data = await r.json();
        const turns = data.history || [];
        if (turns.length > 0) {
          chatBox.innerHTML = "";
          for (const t of turns) {
            const div = document.createElement("div");
            if (t.role === "user") {
              div.className = "msg user";
              div.textContent = t.text;
            } else {
              div.className = "msg piru";
              div.innerHTML = `<div class="label">피루 (Piru)</div>` + renderSafeMarkdown(t.text);
            }
            chatBox.appendChild(div);
          }
          chatBox.scrollTop = chatBox.scrollHeight;
        }
      } catch (e) {}
    }

    document.getElementById("new-chat-btn").addEventListener("click", async () => {
      const token = getToken();
      const headers = token ? { "Content-Type": "application/json", "Authorization": `Bearer ${token}` } : { "Content-Type": "application/json" };
      await fetch("/history/clear", { method: "POST", headers, body: JSON.stringify({ session_id: DEVICE_ID }) });
      chatBox.innerHTML = `<div class="msg piru"><div class="label">피루 (Piru)</div>새 대화를 시작했습니다. 무엇을 도와드릴까요?</div>`;
    });

    initBatteryMonitor();
    loadMobileHistory();
    connect();
    refreshPushButton();
    loadPendingTeleports();
    if (new URLSearchParams(window.location.search).get("camera") === "1") openCamera();
    if (!window.isSecureContext) {
      addSystemNote("ℹ️ 현재 HTTP로 접속 중이라 🎤 음성 입력과 🔔 백그라운드 푸시 알림을 쓸 수 없습니다. " + INSECURE_HINT);
    }
  </script>
</body>
</html>
"""


def _inject_avatar(html: str) -> str:
    """[5-7] 반응형 아바타 · 모드 스위처 삽입 (웹 대시보드와 같은 캐릭터·상태 메시지·모드 칩)"""
    from core.avatar_ui import AVATAR_CSS, AVATAR_JS, avatar_markup
    from core.mode_ui import MODE_CSS, MODE_JS, mode_chip_markup
    head = avatar_markup(38, True, "piru-avatar", "<h1>피루 (Piru) Mobile</h1>", '<div class="sub" id="status-sub">연결 중...</div>')
    return (html.replace("/*PIRU_AVATAR_CSS*/", AVATAR_CSS + MODE_CSS)
                .replace("<!--PIRU_AVATAR-->", head)
                .replace("<!--PIRU_MODE_CHIP-->", mode_chip_markup("mode-chip", "chip"))
                .replace("<!--PIRU_AVATAR_JS-->", AVATAR_JS + MODE_JS))


MOBILE_HTML = _inject_avatar(MOBILE_HTML)
