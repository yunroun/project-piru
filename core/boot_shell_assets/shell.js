"use strict";

const find = id => document.getElementById(id);
const fragment = new URLSearchParams(location.hash.slice(1));
const session = fragment.get("session") || sessionStorage.getItem("piru-boot-session");
if (fragment.has("session")) {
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
    frame.src = path + hash;
    frame.hidden = false;
  }
}

function apply(result) {
  preview = result.preview;
  find("connection").textContent = preview ? "미리보기" : "로컬 세션";
  if (result.feedback) message.textContent = result.feedback;
  if (result.mode === "workspace" && !workspace) {
    workspace = true;
    hubToken = result.hub_token;
    stopGreeting();
    if (browserRecognition) browserRecognition.abort();
    find("welcome").hidden = true;
    find("workspace").hidden = false;
    loadWorkspacePage(currentPage);
    document.querySelector("[data-page]").focus();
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
    speechFrames = PiruSpeech.timeline(word, Math.max(110, word.length * 115));
    spokenAt = performance.now();
  };
  utterance.onend = done;
  utterance.onerror = unavailable;
  synthesis.speak(utterance);
}

async function greet(autoListen = false) {
  if (!session) return;
  stopGreeting();
  message.textContent = "";
  const generation = audioGeneration;
  speechActive = true;
  state("greeting");
  function done() {
    if (generation !== audioGeneration) return;
    stopGreeting();
    state("complete");
    if (autoListen && !preview) listen(true);
  }
  function playbackFailed() {
    if (generation !== audioGeneration) return;
    message.textContent = "인사 음성을 받았지만 재생하지 못했습니다. 다시 듣기를 눌러 주세요.";
    done();
  }
  // 사용자 제스처가 필요한 창 모드에서도 클릭 중 오디오 컨텍스트를 시작합니다.
  let resuming;
  try {
    audioContext = window.AudioContext ? new AudioContext() : null;
    resuming = audioContext?.resume().catch(() => {});
  } catch {
    audioContext = null;
  }
  let blob;
  let voice;
  let marks = [];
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
    currentAudio = new Audio(URL.createObjectURL(blob));
    currentAudio.addEventListener("playing", () => {
      if (generation !== audioGeneration) return;
      if (voice === "Kore") {
        message.textContent = "Gemini Kore 음성을 재생합니다.";
      } else if (voice === "ko-KR-SunHiNeural" || blob.type === "audio/mpeg") {
        message.textContent = "Kore를 불러오지 못해 선희 음성을 재생합니다.";
      }
    }, {once: true});
    currentAudio.addEventListener("loadedmetadata", () => {
      if (generation !== audioGeneration) return;
      speechFrames = PiruSpeech.timeline(find("greeting").textContent, 0, marks);
    }, {once: true});
    function attachAnalyser() {
      if (generation !== audioGeneration || !currentAudio || analyser || audioContext?.state !== "running") return;
      try {
        const node = audioContext.createAnalyser();
        node.fftSize = 1024;
        node.connect(audioContext.destination);
        audioContext.createMediaElementSource(currentAudio).connect(node);
        samples = new Float32Array(node.fftSize);
        analyser = node;
      } catch {
        // Web Audio 계측을 붙이지 못해도 브라우저 미디어 재생은 계속합니다.
        analyser = null;
      }
    }
    attachAnalyser();
    resuming?.then(attachAnalyser);
    currentAudio.onended = done;
    currentAudio.onerror = playbackFailed;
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
  const blink = !reduced && elapsed > 0 && elapsed < 135;
  const eyelid = blink ? Math.sin(Math.PI * elapsed / 135) : 0;
  if (elapsed > 135) blinkStart = now + 2400 + Math.random() * 4200;
  gazeX += (lookX - gazeX) * .075;
  gazeY += (lookY - gazeY) * .075;
  const x = reduced ? 0 : gazeX;
  const y = reduced ? 0 : gazeY;
  const breath = reduced ? 0 : Math.sin(now / 910);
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
    portrait.querySelector("#eyes-open").setAttribute("display", blink ? "none" : "inline");
    portrait.querySelector("#eyes-closed").setAttribute("display", blink ? "inline" : "none");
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
  if (document.body.dataset.avatar !== "true" || navigator.onLine === false) return;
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
find("listen").addEventListener("click", () => { stopGreeting(); listen(); });
find("speak").addEventListener("click", () => greet());
window.addEventListener("pointermove", event => {
  const bounds = avatar.getBoundingClientRect();
  lookX = Math.max(-6, Math.min(6, (event.clientX - bounds.left - bounds.width / 2) / 42));
  lookY = Math.max(-4, Math.min(4, (event.clientY - bounds.top - bounds.height * .38) / 50));
}, {passive: true});
window.addEventListener("keydown", event => {
  if (event.repeat) return;
  if (event.ctrlKey && event.altKey && event.code === "KeyW") {
    event.preventDefault();
    choose("desktop");
  } else if (!workspace && !dialog.open && !event.ctrlKey && !event.altKey && !event.metaKey) {
    const command = {"1": "desktop", "2": "workspace", "3": "focus"}[event.key];
    if (command) choose(command);
  }
});
requestAnimationFrame(animate);
loadPortrait().then(loadModel).catch(error => { message.textContent = error.message; });
if (session) {
  request("status").then(result => {
    if (result && !workspace) greet(true);
    setTimeout(heartbeat, 900);
  });
} else {
  find("connection").textContent = "런처가 연결되지 않았습니다";
  message.textContent = "버튼과 음성 명령을 사용하려면 Piru Boot Shell 런처를 실행해 주세요.";
  document.querySelectorAll("button").forEach(button => { button.disabled = true; });
  state("idle");
}
