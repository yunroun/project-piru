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
let lastPoseTime = 0;
let analyser;
let samples;
let audioContext;
let audioGeneration = 0;
let portrait;
let drawPhotoPortrait;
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

function browserGreeting(done) {
  if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) return done();
  const text = find("greeting").textContent;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "ko-KR";
  utterance.rate = .93;
  utterance.onstart = () => {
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
  utterance.onerror = done;
  window.speechSynthesis.speak(utterance);
}

async function greet(autoListen = false) {
  if (!session) return;
  stopGreeting();
  const generation = audioGeneration;
  speechActive = true;
  state("greeting");
  function done() {
    if (generation !== audioGeneration) return;
    stopGreeting();
    state("complete");
    if (autoListen && !preview) listen(true);
  }
  try {
    // 사용자 제스처가 필요한 창 모드에서도 클릭 중 오디오 컨텍스트를 시작합니다.
    audioContext = window.AudioContext ? new AudioContext() : null;
    audioContext?.resume().catch(() => {});
    const response = await fetch("/boot-shell/greeting", {
      method: "POST", headers, signal: AbortSignal.timeout(7200)
    });
    if (!response.ok || response.status === 204) throw Error("음성 합성");
    let marks = [];
    try {
      const value = JSON.parse(response.headers.get("X-Piru-Speech-Marks") || "[]");
      if (Array.isArray(value)) marks = value;
    } catch {
      // 타이밍 정보 없이도 재생 시간을 바탕으로 발음 순서를 계산할 수 있습니다.
    }
    const blob = await response.blob();
    if (generation !== audioGeneration) return;
    currentAudio = new Audio(URL.createObjectURL(blob));
    currentAudio.addEventListener("loadedmetadata", () => {
      if (generation !== audioGeneration) return;
      const duration = currentAudio.duration * 1000;
      speechFrames = PiruSpeech.timeline(find("greeting").textContent, Number.isFinite(duration) ? duration : 0, marks);
    }, {once: true});
    if (audioContext && audioContext.state === "running") {
      analyser = audioContext.createAnalyser();
      analyser.fftSize = 256;
      samples = new Uint8Array(analyser.fftSize);
      audioContext.createMediaElementSource(currentAudio).connect(analyser);
      analyser.connect(audioContext.destination);
    }
    currentAudio.onended = done;
    currentAudio.onerror = done;
    await currentAudio.play();
  } catch {
    if (generation !== audioGeneration) return;
    currentAudio?.pause();
    if (currentAudio?.src.startsWith("blob:")) URL.revokeObjectURL(currentAudio.src);
    currentAudio = null;
    analyser = null;
    browserGreeting(done);
    // 브라우저 정책 때문에 음성 이벤트가 생략되면 마이크 시작을 계속할 수 있게 합니다.
    setTimeout(done, 7500);
  }
}

function speechGain() {
  if (!analyser) return 1;
  analyser.getByteTimeDomainData(samples);
  let squares = 0;
  for (const sample of samples) squares += ((sample - 128) / 128) ** 2;
  const rms = Math.sqrt(squares / samples.length);
  return rms < .009 ? 0 : Math.min(1, .5 + rms * 5);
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
  const target = PiruSpeech.sample(speechFrames, clock);
  const gain = playing ? speechGain() : .85;
  const dt = Math.min(50, now - (lastPoseTime || now));
  const ease = 1 - Math.exp(-dt / (clock < 0 || gain === 0 ? 42 : 22));
  mouthPose = mouthPose.map((value, index) => {
    const next = value + (target[index] * gain - value) * ease;
    return Math.abs(next) < .004 ? 0 : next;
  });
  lastPoseTime = now;
  const energy = Math.min(1, (mouthPose[0] + mouthPose[1]) / 11);
  const current = document.body.dataset.state;
  if (portrait && !workspace && !portrait.hasAttribute("hidden") && drawPhotoPortrait) {
    drawPhotoPortrait(now, breath, eyelid, mouthPose);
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

async function loadPhotoPortrait() {
  const photo = new Image();
  photo.src = "/boot-shell/assets/avatar-portrait.png";
  await photo.decode();
  const canvas = document.createElement("canvas");
  canvas.width = photo.naturalWidth * 2 / 3;
  canvas.height = Math.round(photo.naturalHeight * 2 / 3);
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", "살구빛 카디건을 입고 정면을 바라보는 피루");
  const ctx = canvas.getContext("2d");
  if (!ctx) throw Error("캔버스를 사용할 수 없습니다.");
  ctx.scale(canvas.width / photo.naturalWidth, canvas.height / photo.naturalHeight);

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
      const start = center - 35;
      const end = center + 35;
      ctx.drawImage(photo, x, start, span, top - start, x, start, span, upperEdge - start);
      ctx.drawImage(photo, x, top, span, bottom - top,
        x, upperEdge, span, lowerEdge - upperEdge);
      ctx.drawImage(photo, x, bottom, span, end - bottom, x, lowerEdge, span, end - lowerEdge);
    }
  }

  // 입술 경계를 기준으로 두 입술을 독립적으로 이동하고 모음에 따라 너비를 바꿉니다.
  function prepareMouth(left, right, leftSeam, centerSeam, rightSeam) {
    const scaleX = canvas.width / photo.naturalWidth;
    const scaleY = canvas.height / photo.naturalHeight;
    const x = Math.floor((left - 22) * scaleX);
    const y = Math.floor((Math.min(leftSeam, rightSeam, centerSeam) - 27) * scaleY);
    const width = Math.ceil((right + 22) * scaleX) - x;
    const height = Math.ceil((Math.max(leftSeam, rightSeam, centerSeam) + 63) * scaleY) - y;
    const original = ctx.getImageData(x, y, width, height).data;
    const animated = ctx.createImageData(width, height);
    const center = (left + right) * scaleX / 2 - x;
    const columns = Array.from({length: width}, (_, column) => {
      const t = Math.max(0, Math.min(1, ((x + column) / scaleX - left) / (right - left)));
      const curve = centerSeam - (leftSeam + rightSeam) / 2;
      return [((1 - t) * leftSeam + t * rightSeam + 4 * curve * t * (1 - t)) * scaleY - y,
        Math.sin(Math.PI * t), Math.sin(Math.PI * column / (width - 1)) ** 2];
    });

    return ([lift, drop, stretch, round]) => {
      for (let column = 0; column < width; column++) {
        const [seam, weight, fadeX] = columns[column];
        const arch = weight ** (1.55 + round * 1.55);
        const upper = seam - lift * arch * scaleY;
        const lower = seam + drop * arch * scaleY;
        for (let row = 0; row < height; row++) {
          const inside = Math.max(0, Math.min(1, row - upper, lower - row));
          const fadeY = Math.max(0, 1 - Math.abs(row - seam) / (30 * scaleY));
          const warped = center + (column - center) / (1 + stretch * fadeX * fadeY);
          const sourceX = Math.max(0, Math.min(width - 1, warped));
          const col = Math.floor(sourceX);
          const nextCol = Math.min(width - 1, col + 1);
          const fractionX = sourceX - col;
          const actualSeam = columns[col][0] * (1 - fractionX) + columns[nextCol][0] * fractionX;
          let sourceY = seam;
          if (row <= upper) sourceY = row * seam / upper;
          else if (row >= lower) sourceY = seam + (row - lower) * (height - 1 - seam) / (height - 1 - lower);
          sourceY = Math.max(0, Math.min(height - 1, sourceY + (actualSeam - seam) * fadeY));
          const firstRow = Math.floor(sourceY);
          const fractionY = sourceY - firstRow;
          const first = (firstRow * width + col) * 4;
          const second = (Math.min(height - 1, firstRow + 1) * width + col) * 4;
          const offset = (nextCol - col) * 4;
          const target = (row * width + column) * 4;
          const light = 1 - inside * .43;
          for (let channel = 0; channel < 3; channel++) {
            const i = first + channel;
            const j = second + channel;
            const above = original[i] + (original[i + offset] - original[i]) * fractionX;
            const below = original[j] + (original[j + offset] - original[j]) * fractionX;
            animated.data[target + channel] = (above + (below - above) * fractionY) * light;
          }
          animated.data[target + 3] = original[first + 3];
        }
      }
      ctx.putImageData(animated, x, y);
    };
  }

  ctx.drawImage(photo, 0, 0);
  const drawMouth = prepareMouth(476, 634, 610, 628, 608);
  let lastFrame = -Infinity;
  let previousMotion = true;
  drawPhotoPortrait = (now, breath, blink, pose) => {
    canvas.style.transform = `translateY(${breath * .8}px)`;
    const speaking = pose.slice(0, 3).some(value => Math.abs(value) > .012);
    const moving = blink > 0 || speaking;
    if (now - lastFrame < 30 || !(moving || previousMotion)) return;
    lastFrame = now;
    previousMotion = moving;
    ctx.clearRect(0, 0, photo.naturalWidth, photo.naturalHeight);
    ctx.drawImage(photo, 0, 0);
    if (blink > 0) {
      blinkEye(410, 511, 439, 15, blink);
      blinkEye(581, 691, 434, 15, blink);
    }
    if (speaking) drawMouth(pose);
  };
  drawPhotoPortrait(performance.now(), 0, 0, PiruSpeech.rest);
  portrait = canvas;
  avatar.append(portrait);
}

async function loadPortrait() {
  try {
    await loadPhotoPortrait();
    return;
  } catch {
    drawPhotoPortrait = null;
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
