"use strict";

const find = id => document.getElementById(id);
const overlayMode = document.body.dataset.overlay;
const fragment = new URLSearchParams(location.hash.slice(1));
const session = overlayMode ? null : fragment.get("session") || sessionStorage.getItem("piru-boot-session");
if (!overlayMode && fragment.has("session")) {
  sessionStorage.setItem("piru-boot-session", session);
  history.replaceState(null, "", location.pathname);
}
const headers = {"Content-Type": "application/json", "X-Piru-Session": session || ""};
const avatar = find("avatar");
const dialog = find("confirm");
const message = find("feedback");
const media = matchMedia("(prefers-reduced-motion: reduce)");
const stageLabels = {
  greeting: "인사하는 중", idle: "대기 중", listening: "듣는 중",
  thinking: "생각하는 중", complete: "준비 완료"
};
let preview = true;
let workspace = false;
let hubToken = "";
let hubBase = "";
let selection = false;
let confirmation = "";
let nativeUnavailable = false;
let browserRecognition;
let currentAudio;
let speechActive = false;
let speechFrames = [];
let spokenAt = null;
let mouthPose = [...PiruSpeech.rest];
const voiceIndicator = document.querySelector(".avatar-note > span:first-child");
let lastPoseTime = 0;
let analyser;
let samples;
let audioContext;
let audioGeneration = 0;
let portrait;
let drawRasterPortrait;
let modelFrame;
let blinkStart = performance.now() + 1900;
let lookX = 0;
let lookY = 0;
let gazeX = 0;
let gazeY = 0;
let currentPage = "/";
// 부팅 인트로(intro.js). 불러오지 못하면 연출 없이 곧바로 메뉴를 보여 줍니다.
const Intro = typeof PiruIntro !== "undefined" ? PiruIntro : {
  eyelid: () => 0, wake: () => Promise.resolve(), reveal: () => Promise.resolve(), skip() {},
  lockscreen: false, revealed: true, ready: Promise.resolve()
};
if (typeof PiruIntro === "undefined") {
  document.body.dataset.intro = "revealed";
  document.body.dataset.introReady = "true";
}
// 초상화가 준비되면 아바타를 제자리에서 나타나게 함 (늦어져도 1.5초 뒤에는 반드시 표시)
const markIntroReady = () => { document.body.dataset.introReady = "true"; };
setTimeout(markIntroReady, 1500);

function state(name) {
  document.body.dataset.state = name;
  find("avatar-state").textContent = stageLabels[name];
}

async function action(operation, payload = {}) {
  const response = await fetch("/boot-shell/action", {
    method: "POST", headers, body: JSON.stringify({operation, ...payload}),
    signal: AbortSignal.timeout(3000)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "셸 요청을 처리할 수 없습니다.");
  return result;
}

function loadWorkspacePage(path) {
  currentPage = path;
  for (const button of document.querySelectorAll("[data-page]")) {
    button.setAttribute("aria-pressed", String(button.dataset.page === path));
  }
  if (preview) {
    const panel = find("workspace-preview");
    panel.hidden = false;
    panel.textContent = path === "/monitor" ? "모델 모니터 미리보기" : "중앙 허브 미리보기";
  } else {
    const frame = find("hub");
    const hash = hubToken ? "#token=" + encodeURIComponent(hubToken) : "";
    if (!frame.dataset.contained) {
      frame.dataset.contained = "true";
      frame.addEventListener("load", () => containHubLinks(frame));
    }
    frame.src = (hubBase || "") + path + hash;
    frame.hidden = false;
  }
}

// 허브 안의 '새 창' 링크(target=_blank 등)와 window.open 을 셸 안 화면에서 열도록 바꿈.
// 키오스크 Edge 에서는 새 창이 셸 전체를 덮어 위쪽 도구 막대(ON/OFF·터미널·Windows 열기)가 사라지기 때문.
function openInHub(frame, href) {
  let url;
  try { url = new URL(href, frame.contentWindow.location.href); } catch { return; }
  if (url.origin !== location.origin) {
    message.textContent = "외부 사이트는 'Windows 열기' 후 브라우저에서 열어 주세요.";
    return;
  }
  for (const button of document.querySelectorAll("[data-page]")) {
    button.setAttribute("aria-pressed", String(button.dataset.page === url.pathname));
  }
  if (!url.hash && hubToken) url.hash = "token=" + encodeURIComponent(hubToken);
  frame.src = url.pathname + url.search + url.hash;
}

function containHubLinks(frame) {
  let win;
  try { win = frame.contentWindow; void win.document; } catch { return; }  // 다른 출처면 건드리지 않음
  win.open = href => { openInHub(frame, href || "/"); return null; };
  win.document.addEventListener("click", event => {
    const link = event.target.closest && event.target.closest("a[href]");
    if (!link) return;
    const target = (link.getAttribute("target") || "").toLowerCase();
    if (target && target !== "_self") {
      event.preventDefault();
      openInHub(frame, link.href);
    }
  }, true);
}

function apply(result) {
  preview = result.preview;
  find("connection").textContent = preview ? "미리보기" : "로컬 세션";
  if (result.feedback) message.textContent = result.feedback;
  if (result.mode === "workspace" && !workspace) {
    workspace = true;
    hubToken = result.hub_token;
    hubBase = result.hub_base || "";
    stopGreeting();
    if (browserRecognition) browserRecognition.abort();
    find("welcome").hidden = true;
    find("workspace").hidden = false;
    loadWorkspacePage(currentPage);
    document.querySelector("[data-page]").focus();
  }
  if (result.controls) {
    const labels = {
      custom_shell: ["커스텀 셸 OFF", "커스텀 셸 ON"],
      local_voice: ["보이스 OFF", "보이스 ON"],
      gpu_guard: ["GPU 양보 OFF", "GPU 양보 ON"]
    };
    for (const [key, pair] of Object.entries(labels)) {
      const btn = document.querySelector(`[data-toggle="${key}"]`);
      if (!btn) continue;
      const on = Boolean(result.controls[key]);
      btn.setAttribute("aria-pressed", String(on));
      btn.textContent = on ? pair[1] : pair[0];
      // 로컬 보이스는 모델을 불러오는 동안(약 1분) 경과 시간과 함께 '준비 중'으로 표시.
      // 이 사이 피루의 말소리는 같은 Kore 음색의 Gemini 음성(폴백)이라 이미 켜진 것처럼 들릴 수 있음
      if (key === "local_voice" && result.controls.local_voice_state === "starting") {
        const seconds = Number(result.controls.local_voice_elapsed) || 0;
        btn.textContent = seconds ? `보이스 준비 중 · ${seconds}초` : "보이스 준비 중";
        btn.title = "로컬 음성 모델을 불러오는 중입니다 (약 1분). 그동안은 Gemini 음성으로 말합니다.";
      } else if (key === "local_voice") {
        btn.title = "";
      }
    }
  }
  nativeUnavailable = result.voice === "unavailable";
  if (!speechActive && !browserRecognition) {
    const voice = {listening: "listening", thinking: "thinking", heard: "complete"};
    state(voice[result.voice] || "idle");
  }
  if (nativeUnavailable) message.textContent = "마이크 연결을 확인하거나 브라우저 음성 인식을 사용해 주세요.";
  if (result.pending) {
    confirmation = result.confirmation;
    find("power-title").textContent = result.pending + " 확인";
    if (!dialog.open) dialog.showModal();
  } else if (dialog.open) {
    confirmation = "";
    dialog.close("expired");
  }
}

async function request(operation, payload) {
  try {
    const result = await action(operation, payload);
    apply(result);
    return result;
  } catch (error) {
    message.textContent = error.message;
    return null;
  }
}

function choose(command) {
  if (!session || selection) return;
  selection = true;
  Intro.skip();
  if (!["terminal", "editor", "notepad"].includes(command)) {
    stopGreeting();
    if (browserRecognition) browserRecognition.abort();
  }
  state("thinking");
  request("select", {action: command}).finally(() => { selection = false; });
}

function listen(automatic = false) {
  if (!session || workspace || dialog.open) return;
  if (!nativeUnavailable) {
    state("listening");
    request("listen");
    return;
  }
  if (automatic || browserRecognition) return;
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return;
  const recognition = new Recognition();
  recognition.lang = "ko-KR";
  browserRecognition = recognition;
  recognition.onresult = event => request("voice", {text: event.results[0][0].transcript});
  recognition.onerror = () => { message.textContent = "음성 입력을 사용할 수 없습니다. 버튼 또는 단축키를 사용해 주세요."; };
  recognition.onend = () => { browserRecognition = null; state("idle"); };
  try {
    recognition.start();
    state("listening");
  } catch {
    browserRecognition = null;
    state("idle");
  }
}

function stopGreeting() {
  audioGeneration += 1;
  currentAudio?.pause();
  if (currentAudio?.src.startsWith("blob:")) URL.revokeObjectURL(currentAudio.src);
  currentAudio = null;
  if (audioContext) audioContext.close().catch(() => {});
  audioContext = null;
  analyser = null;
  window.speechSynthesis?.cancel();
  speechActive = false;
  speechFrames = [];
  spokenAt = null;
}

function startAvatarSpeech() {
  stopGreeting();
  speechActive = true;
  state("greeting");
  let resuming;
  try {
    audioContext = window.AudioContext ? new AudioContext() : null;
    resuming = audioContext?.resume().catch(() => {});
  } catch {
    audioContext = null;
  }
  return {generation: audioGeneration, resuming};
}

function loadAvatarAudio(blob, playback, text, marks = []) {
  const {generation, resuming} = playback;
  const audio = new Audio(URL.createObjectURL(blob));
  currentAudio = audio;
  audio.addEventListener("loadedmetadata", () => {
    if (generation !== audioGeneration) return;
    speechFrames = PiruSpeech.timeline(text, 0, marks);
  }, {once: true});
  function attachAnalyser() {
    if (generation !== audioGeneration || audio !== currentAudio || analyser || audioContext?.state !== "running") return;
    try {
      const node = audioContext.createAnalyser();
      node.fftSize = 1024;
      node.connect(audioContext.destination);
      audioContext.createMediaElementSource(audio).connect(node);
      samples = new Float32Array(node.fftSize);
      analyser = node;
    } catch {
      analyser = null;
    }
  }
  attachAnalyser();
  resuming?.then(attachAnalyser);
  return audio;
}

async function browserGreeting(done, generation) {
  const synthesis = window.speechSynthesis;
  const unavailable = () => {
    if (generation !== audioGeneration) return;
    message.textContent = "인사 음성을 준비하지 못했습니다. 연결 후 다시 들을 수 있습니다.";
    done();
  };
  if (!synthesis || !window.SpeechSynthesisUtterance) return unavailable();
  let voice = PiruSpeech.naturalVoice(synthesis.getVoices());
  if (!voice) {
    await new Promise(resolve => {
      function finish() {
        clearTimeout(timer);
        synthesis.removeEventListener("voiceschanged", onVoices);
        resolve();
      }
      function onVoices() {
        voice = PiruSpeech.naturalVoice(synthesis.getVoices());
        if (voice) finish();
      }
      const timer = setTimeout(finish, 700);
      synthesis.addEventListener("voiceschanged", onVoices);
      onVoices();
    });
  }
  if (generation !== audioGeneration) return;
  if (!voice) return unavailable();
  await Intro.ready;
  if (generation !== audioGeneration) return;
  const text = find("greeting").textContent.replace("환영합니다.", "환영합니다,");
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "ko-KR";
  utterance.voice = voice;
  utterance.rate = .96;
  utterance.pitch = 1;
  utterance.onstart = () => {
    if (generation !== audioGeneration) return;
    message.textContent = "Kore를 불러오지 못해 브라우저 선희 음성을 재생합니다.";
    speechFrames = PiruSpeech.timeline(text, text.length * 120);
    spokenAt = performance.now();
  };
  utterance.onboundary = event => {
    const word = text.slice(event.charIndex).match(/^[^\s,.!?，。！？]+/u)?.[0];
    if (!word) return;
    if (word.startsWith("어떤")) Intro.reveal();  // 브라우저 음성은 멈추지 않고 둘째 문장에서 메뉴 등장
    speechFrames = PiruSpeech.timeline(word, Math.max(110, word.length * 115));
    spokenAt = performance.now();
  };
  utterance.onend = done;
  utterance.onerror = unavailable;
  synthesis.speak(utterance);
}

async function greet(autoListen = false) {
  if (!session) return;
  const playback = startAvatarSpeech();
  message.textContent = "";
  const {generation} = playback;
  function done() {
    if (generation !== audioGeneration) return;
    stopGreeting();
    Intro.reveal();
    state("complete");
    if (autoListen && !preview) listen(true);
  }
  function playbackFailed() {
    if (generation !== audioGeneration) return;
    message.textContent = "인사 음성을 받았지만 재생하지 못했습니다. 다시 듣기를 눌러 주세요.";
    done();
  }
  let blob;
  let voice;
  let marks = [];
  let splitMs = 0;
  try {
    const response = await fetch("/boot-shell/greeting", {
      method: "POST", headers, signal: AbortSignal.timeout(24000)
    });
    if (!response.ok || response.status === 204) throw Error("음성 합성");
    voice = response.headers.get("X-Piru-Greeting-Voice");
    try {
      const value = JSON.parse(response.headers.get("X-Piru-Speech-Marks") || "[]");
      if (Array.isArray(value)) marks = value;
    } catch {}
    // 첫 문장과 둘째 문장 사이 무음 지점: WAV는 서버 계산값, Edge MP3는 단어 경계('어떤') 직전
    splitMs = Number(response.headers.get("X-Piru-Greeting-Split")) || 0;
    const second = marks.find(mark => String(mark[2] || "").startsWith("어떤"));
    if (!splitMs && second) splitMs = Math.max(0, Number(second[0]) - 80);
    blob = await response.blob();
  } catch {
    if (generation !== audioGeneration) return;
    await browserGreeting(done, generation);
    // 브라우저 정책 때문에 음성 이벤트가 생략되면 마이크 시작을 계속할 수 있게 합니다.
    setTimeout(done, 7500);
    return;
  }
  if (generation !== audioGeneration) return;
  try {
    loadAvatarAudio(blob, playback, find("greeting").textContent, marks);
    currentAudio.addEventListener("playing", () => {
      if (generation !== audioGeneration) return;
      if (voice === "Kore") {
        message.textContent = "Gemini Kore 음성을 재생합니다.";
      } else if (voice === "ko-KR-SunHiNeural" || blob.type === "audio/mpeg") {
        message.textContent = "Kore를 불러오지 못해 선희 음성을 재생합니다.";
      }
    }, {once: true});
    currentAudio.onended = done;
    currentAudio.onerror = playbackFailed;
    // 첫 인사 뒤 무음 구간에서 잠시 멈춰 왼쪽 이동·메뉴 등장 연출 후 "어떤 모드로…"를 이어서 재생
    if (splitMs > 0 && !Intro.revealed) {
      const audio = currentAudio;
      const watcher = setInterval(() => {
        if (generation !== audioGeneration || audio !== currentAudio) return clearInterval(watcher);
        if (audio.currentTime * 1000 < splitMs || audio.paused) return;
        clearInterval(watcher);
        audio.pause();
        Intro.reveal().then(() => {
          if (generation === audioGeneration && audio === currentAudio) audio.play().catch(playbackFailed);
        });
      }, 15);
    }
    await Intro.ready;
    if (generation !== audioGeneration) return;
    await currentAudio.play();
  } catch {
    playbackFailed();
  }
}

function speechRms() {
  if (!analyser || audioContext?.state !== "running") return 0;
  analyser.getFloatTimeDomainData(samples);
  let squares = 0;
  for (const sample of samples) squares += sample * sample;
  return Math.sqrt(squares / samples.length);
}

function animate(now) {
  const reduced = media.matches;
  const elapsed = now - blinkStart;
  const naturalBlink = !Intro.posing && !reduced && elapsed > 0 && elapsed < 135;
  // 인트로 중에는 눈을 감은 채 대기하다가 서서히 뜸 (intro.js)
  const eyelid = Math.max(naturalBlink ? Math.sin(Math.PI * elapsed / 135) : 0, Intro.eyelid(now));
  const blink = eyelid > .5;
  if (elapsed > 135) blinkStart = now + 2400 + Math.random() * 4200;
  gazeX += (lookX - gazeX) * .075;
  gazeY += (lookY - gazeY) * .075;
  const x = reduced ? 0 : gazeX;
  const y = reduced ? 0 : gazeY;
  const breath = reduced || Intro.posing ? 0 : Math.sin(now / 910);
  const playing = speechActive && currentAudio && !currentAudio.paused;
  const clock = playing ? currentAudio.currentTime * 1000 :
    speechActive && spokenAt !== null ? now - spokenAt : -1;
  const rms = playing ? speechRms() : 0;
  const volumeSync = playing && !speechFrames.length;
  const target = volumeSync ? PiruSpeech.volumePose(rms) : PiruSpeech.sample(speechFrames, clock);
  const gain = volumeSync ? 1 : playing && analyser ? (rms < .009 ? 0 : Math.min(1, .5 + rms * 5)) : .85;
  const dt = Math.min(50, now - (lastPoseTime || now));
  const ease = 1 - Math.exp(-dt / (target[1] === 0 || gain === 0 ? 52 : 22));
  mouthPose = mouthPose.map((value, index) => {
    const next = value + (target[index] * gain - value) * ease;
    return Math.abs(next) < .004 ? 0 : next;
  });
  lastPoseTime = now;
  const energy = Math.min(1, (mouthPose[0] + mouthPose[1]) / 11);
  voiceIndicator.style.transform = reduced || !playing || !analyser ? "" : `scaleY(${1 + energy * 1.8})`;
  const current = document.body.dataset.state;
  if (portrait && !workspace && !portrait.hasAttribute("hidden") && drawRasterPortrait) {
    drawRasterPortrait(now, breath, eyelid, mouthPose);
  } else if (portrait && !workspace && !portrait.hasAttribute("hidden")) {
    const nod = current === "listening" ? 1.25 : current === "thinking" ? -1.4 : 0;
    portrait.querySelector("#breathing").setAttribute("transform", `translate(0 ${breath * 2.4})`);
    portrait.querySelector("#head-motion").setAttribute("transform", `translate(${x} ${breath}) rotate(${x * .45 + nod + breath * .4} 260 265)`);
    portrait.querySelector("#pupils").setAttribute("transform", `translate(${x * .42} ${y * .44})`);
    portrait.querySelector("#brows").setAttribute("transform", `translate(0 ${current === "greeting" || current === "complete" ? -2 : 0})`);
    const eyesOpen = portrait.querySelector("#eyes-open");
    const eyesClosed = portrait.querySelector("#eyes-closed");
    eyesOpen.setAttribute("display", overlayMode || !blink ? "inline" : "none");
    eyesClosed.setAttribute("display", overlayMode || blink ? "inline" : "none");
    if (overlayMode) {
      eyesOpen.setAttribute("opacity", 1 - eyelid);
      eyesClosed.setAttribute("opacity", eyelid);
    }
    const width = 1 - energy * .15;
    const height = 1 + energy * .62;
    portrait.querySelector("#mouth").setAttribute("transform", `translate(261 263) scale(${width} ${height}) translate(-261 -263)`);
    portrait.querySelector("#mouth-opening").setAttribute("d",
      `M237 260 Q251 ${265 - energy * 3} 262 ${264 - energy * 2} Q274 264 285 258 Q274 ${266 + energy * 4} 261 ${266 + energy * 4} Q248 266 237 260Z`);
  }
  if (modelFrame && !workspace && now - animate.lastPost > 32) {
    animate.lastPost = now;
    modelFrame.contentWindow.postMessage({type: "pose", x, y, breath, blink, energy, state: current}, "*");
  }
  requestAnimationFrame(animate);
}
animate.lastPost = 0;

async function loadModel() {
  // The sleep artwork is composed from the portrait and shares its exact framing.
  if (overlayMode || document.body.dataset.avatar !== "true" || navigator.onLine === false) return;
  const controller = new AbortController();
  let frame;
  const fallback = () => {
    controller.abort();
    window.removeEventListener("message", onMessage);
    frame?.remove();
    modelFrame = null;
    portrait?.removeAttribute("hidden");
  };
  const timer = setTimeout(fallback, 12000);
  let model;
  function onMessage(event) {
    if (event.source !== frame?.contentWindow || event.origin !== "null") return;
    if (event.data?.type === "vrm-handshake" && model) {
      frame.contentWindow.postMessage({type: "vrm-model", model}, "*", [model]);
      model = null;
    } else if (event.data?.type === "vrm-ready") {
      clearTimeout(timer);
      modelFrame = frame;
      frame.style.opacity = "1";
      portrait?.setAttribute("hidden", "");
    } else if (event.data?.type === "vrm-failed") {
      clearTimeout(timer);
      fallback();
    }
  }
  try {
    const response = await fetch("/boot-shell/avatar.vrm", {signal: controller.signal});
    if (!response.ok || Number(response.headers.get("content-length")) > 80_000_000) throw Error("VRM");
    model = await response.arrayBuffer();
    if (model.byteLength > 80_000_000 || controller.signal.aborted) throw Error("VRM");
    frame = document.createElement("iframe");
    frame.sandbox = "allow-scripts";
    frame.title = "피루 3D 아바타";
    frame.src = "/boot-shell/assets/vrm.html";
    frame.style.opacity = "0";
    window.addEventListener("message", onMessage);
    avatar.append(frame);
  } catch {
    clearTimeout(timer);
    fallback();
  }
}

async function loadRasterPortrait() {
  const image = new Image();
  image.src = "/boot-shell/assets/avatar-portrait.png";
  const sheet = new Image();
  sheet.src = "/boot-shell/assets/avatar-mouth.png";
  const [, sheetReady] = await Promise.all([image.decode(), sheet.decode().then(() => true, () => false)]);
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth * 2 / 3;
  canvas.height = Math.round(image.naturalHeight * 2 / 3);
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", "청록색 테두리의 짙은 남색 재킷을 입은 AI 비서 피루");
  const ctx = canvas.getContext("2d");
  if (!ctx) throw Error("캔버스를 사용할 수 없습니다.");
  ctx.scale(canvas.width / image.naturalWidth, canvas.height / image.naturalHeight);

  // 눈의 좁은 영역만 상부, 중앙, 하부로 나눠 눈꺼풀을 움직입니다.
  // 고정 좌표는 이 초상화 원본 픽셀을 기준으로 합니다.
  function blinkEye(left, right, center, radius, blink) {
    for (let x = left; x < right; x += 3) {
      const span = Math.min(3, right - x);
      const position = (x + span / 2 - left) / (right - left);
      const weight = Math.sin(Math.PI * position) ** 2;
      const top = center - radius * .9;
      const bottom = center + radius;
      const upperEdge = top + blink * radius * 1.35 * weight;
      const lowerEdge = bottom - blink * radius * .45 * weight;
      const start = center - radius - 12;
      const end = center + radius + 12;
      ctx.drawImage(image, x, start, span, top - start, x, start, span, upperEdge - start);
      ctx.drawImage(image, x, top, span, bottom - top,
        x, upperEdge, span, lowerEdge - upperEdge);
      ctx.drawImage(image, x, bottom, span, end - bottom, x, lowerEdge, span, end - lowerEdge);
    }
  }

  // 완전히 감은 눈: 눈 영역을 눈꺼풀~볼 피부색으로 부드럽게 덮고, 아래로 휜 눈꺼풀 선과 바깥쪽 속눈썹을 그립니다.
  // 좌표는 초상화 원본 픽셀 기준 (outer = 바깥 눈꼬리, inner = 안쪽 눈꼬리)
  const closedEyes = [
    {outer: [384, 444], inner: [504, 452], top: 419, bottom: 470},
    {outer: [718, 438], inner: [594, 451], top: 419, bottom: 470}
  ];
  try {
    const probe = document.createElement("canvas");
    probe.width = image.naturalWidth;
    probe.height = image.naturalHeight;
    const pctx = probe.getContext("2d", {willReadFrequently: true});
    pctx.drawImage(image, 0, 0);
    const average = (x, y) => {
      const data = pctx.getImageData(Math.round(x) - 3, Math.round(y) - 3, 7, 7).data;
      const sum = [0, 0, 0];
      for (let i = 0; i < data.length; i += 4) for (let c = 0; c < 3; c++) sum[c] += data[i + c];
      return sum.map(v => Math.round(v / (data.length / 4)));
    };
    for (const eye of closedEyes) {
      const cx = (eye.outer[0] + eye.inner[0]) / 2;
      const cheek = average(cx, eye.bottom + 11);
      let lid = average(cx, eye.top - 9);
      if (lid[0] + lid[1] + lid[2] < (cheek[0] + cheek[1] + cheek[2]) * .8) lid = cheek.map(v => Math.round(v * .93));
      eye.cheek = `rgb(${cheek})`;
      eye.lid = `rgb(${lid})`;
    }
  } catch {
    for (const eye of closedEyes) { eye.cheek = "rgb(236,203,188)"; eye.lid = "rgb(222,187,172)"; }
  }
  function closedEye(eye, amount) {
    const [ox, oy] = eye.outer;
    const [ix, iy] = eye.inner;
    const x0 = Math.min(ox, ix), x1 = Math.max(ox, ix);
    ctx.save();
    ctx.globalAlpha = amount;
    const fill = ctx.createLinearGradient(0, eye.top - 6, 0, eye.bottom + 4);
    fill.addColorStop(0, eye.lid);
    fill.addColorStop(1, eye.cheek);
    ctx.filter = "blur(3.5px)";
    ctx.fillStyle = fill;
    ctx.beginPath();
    ctx.ellipse((x0 + x1) / 2, (eye.top + eye.bottom) / 2 - 1, (x1 - x0) / 2 - 1, (eye.bottom - eye.top) / 2 + 5, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.filter = "none";
    // 눈꺼풀 선: 바깥 눈꼬리에서 안쪽으로, 아래로 부드럽게 휜 곡선 (가운데가 두껍고 끝이 가늘게)
    const midX = (ox + ix) / 2, midY = (oy + iy) / 2 + 17;
    const point = t => [(1 - t) ** 2 * ox + 2 * (1 - t) * t * midX + t * t * ix,
      (1 - t) ** 2 * (oy + 3) + 2 * (1 - t) * t * midY + t * t * (iy + 2)];
    ctx.strokeStyle = "#2b1b18";
    ctx.lineCap = "round";
    for (let k = 0; k < 24; k++) {
      const a = point(k / 24), b = point((k + 1) / 24);
      ctx.lineWidth = 1.6 + 3.4 * Math.sin(Math.PI * (k + .5) / 24) * (1 - .35 * k / 24);
      ctx.beginPath();
      ctx.moveTo(...a);
      ctx.lineTo(...b);
      ctx.stroke();
    }
    // 바깥쪽 속눈썹 3가닥
    const outward = Math.sign(ox - ix);
    ctx.lineWidth = 2;
    for (const [t, dx, dy] of [[.03, 11, 1], [.1, 10, 7], [.18, 7, 11]]) {
      const [bx, by] = point(t);
      ctx.beginPath();
      ctx.moveTo(bx, by);
      ctx.quadraticCurveTo(bx + outward * dx * .6, by + dy * .3, bx + outward * dx, by + dy);
      ctx.stroke();
    }
    ctx.restore();
  }

  ctx.drawImage(image, 0, 0);
  const drawMouth = sheetReady ? PiruMouth.makeRenderer(ctx, image, sheet) : null;
  let lastFrame = -Infinity;
  let previousMotion = true;
  drawRasterPortrait = (now, breath, blink, pose) => {
    canvas.style.transform = `translateY(${breath * .8}px)`;
    const speaking = drawMouth && pose[0] + pose[1] > .012;
    const moving = blink > 0 || speaking;
    if (now - lastFrame < 30 || !(moving || previousMotion)) return;
    lastFrame = now;
    previousMotion = moving;
    ctx.clearRect(0, 0, image.naturalWidth, image.naturalHeight);
    ctx.drawImage(image, 0, 0);
    if (blink > 0) {
      blinkEye(382, 521, 445, 31, blink);
      blinkEye(581, 714, 443, 30, blink);
      // 거의 감긴 구간부터는 실제로 감은 눈 모양으로 교차 전환 (잠금화면 대기·눈 뜨기 시작·깜빡임 정점)
      const closed = Math.min(1, Math.max(0, (blink - .68) / .27));
      if (closed > 0) for (const eye of closedEyes) closedEye(eye, closed);
    }
    if (speaking) drawMouth(pose);
  };
  drawRasterPortrait(performance.now(), 0, 0, PiruSpeech.rest);
  portrait = canvas;
  avatar.append(portrait);
}

async function loadPortrait() {
  try {
    await loadRasterPortrait();
    return;
  } catch {
    drawRasterPortrait = null;
  }
  const response = await fetch("/boot-shell/assets/avatar.svg");
  if (!response.ok) throw Error("내장 아바타를 불러올 수 없습니다.");
  portrait = new DOMParser().parseFromString(await response.text(), "image/svg+xml").documentElement;
  avatar.append(portrait);
}

async function heartbeat() {
  try {
    apply(await action("status"));
  } catch {
    find("connection").textContent = "런처 연결이 끊겼습니다";
  } finally {
    setTimeout(heartbeat, 900);
  }
}

if (!overlayMode) {
  dialog.addEventListener("close", () => {
    const value = dialog.returnValue;
    const token = confirmation;
    confirmation = "";
    dialog.returnValue = "";
    if (value === "confirm") request("confirm", {confirmation: token});
    else if (value !== "expired") request("cancel");
  });
  document.querySelectorAll("[data-action]").forEach(button => button.addEventListener("click", () => choose(button.dataset.action)));
  document.querySelectorAll("[data-page]").forEach(button => button.addEventListener("click", () => loadWorkspacePage(button.dataset.page)));
  document.querySelectorAll("[data-toggle]").forEach(button => button.addEventListener("click", () => request("toggle", {action: button.dataset.toggle})));
  find("listen").addEventListener("click", () => { stopGreeting(); listen(); });
  find("speak").addEventListener("click", () => greet());
}
window.addEventListener("pointermove", event => {
  const bounds = avatar.getBoundingClientRect();
  lookX = Math.max(-6, Math.min(6, (event.clientX - bounds.left - bounds.width / 2) / 42));
  lookY = Math.max(-4, Math.min(4, (event.clientY - bounds.top - bounds.height * .38) / 50));
}, {passive: true});
window.addEventListener("keydown", event => {
  if (overlayMode || event.repeat) return;
  if (event.ctrlKey && event.altKey && event.code === "KeyW") {
    event.preventDefault();
    choose("desktop");
  } else if (!workspace && !dialog.open && !event.ctrlKey && !event.altKey && !event.metaKey) {
    const command = {"1": "desktop", "2": "workspace", "3": "focus"}[event.key];
    if (command) choose(command);
  }
});
requestAnimationFrame(animate);
loadPortrait().finally(markIntroReady).then(loadModel).catch(error => { message.textContent = error.message; });
if (overlayMode) {
  state("idle");
} else if (session) {
  request("status").then(result => {
    if (result && !workspace) {
      Intro.wake();  // 눈을 뜨는 동안 인사 음성을 미리 받아 둠
      greet(true);
    } else {
      Intro.skip();
    }
    setTimeout(heartbeat, 900);
  });
} else if (Intro.lockscreen) {
  // 잠금화면 이미지 캡처용: 눈 감고 대기하는 장면에 멈춤
  state("idle");
} else {
  Intro.skip();
  find("connection").textContent = "런처가 연결되지 않았습니다";
  message.textContent = "버튼과 음성 명령을 사용하려면 Piru Boot Shell 런처를 실행해 주세요.";
  document.querySelectorAll("button").forEach(button => { button.disabled = true; });
  state("idle");
}
