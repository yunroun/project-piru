"use strict";

// 부팅 인트로 연출 (잠금화면 → 로그인 직후 이어지는 장면)
//   sleep   : 화면 가운데에서 눈을 감고 대기 (잠금화면 이미지와 같은 구도)
//   waking  : 눈을 서서히 뜸
//   awake   : 첫 인사 "…, 환영합니다."
//   revealed: 왼쪽으로 천천히 이동 + 오른쪽 메뉴 등장 → "어떤 모드로 시작할까요?"
// #lockscreen 으로 열면 sleep 장면에 멈춰 잠금화면 이미지 캡처용으로 사용합니다.
const PiruIntro = (() => {
  const body = document.body;
  const overlay = body.dataset.overlay;
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const lockscreen = location.hash === "#lockscreen";
  const WAKE_MS = 1600;
  const MOVE_MS = 1500;
  const OVERLAY_WAKE_MS = 440;
  const OVERLAY_CLOSE_MS = 420;
  let phase = overlay === "sleep" ? "awake" : "sleep";
  let wakeStart = 0;
  let closeStart = 0;
  let closeDuration = 0;
  let wakePromise = null;
  let revealPromise = null;
  let awakeResolve;
  const awake = new Promise(resolve => { awakeResolve = resolve; });
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  // 잠금화면과 같은 눈 감은 이미지(#intro-sleep). 있으면 그 이미지에서 실제 아바타로 서서히 전환하고,
  // 불러오지 못하면 초상화 위에 감은 눈을 그리는 예전 방식으로 대체
  const sleepImage = document.getElementById("intro-sleep");
  let sleepImageOk = !!sleepImage;
  const sleepImageReady = new Promise(resolve => {
    if (!sleepImage) return resolve();
    const fail = () => { sleepImageOk = false; body.dataset.sleepImage = "missing"; resolve(); };
    if (sleepImage.complete) return sleepImage.naturalWidth ? resolve() : fail();
    sleepImage.addEventListener("load", () => resolve(), { once: true });
    sleepImage.addEventListener("error", fail, { once: true });
  });
  // 아바타가 화면에 나타난 뒤(shell.js 가 data-intro-ready 설정)에야 눈을 뜨기 시작
  const shown = new Promise(resolve => {
    if (body.dataset.introReady) return resolve();
    const observer = new MutationObserver(() => {
      if (body.dataset.introReady) { observer.disconnect(); resolve(); }
    });
    observer.observe(body, { attributes: true, attributeFilter: ["data-intro-ready"] });
  });
  const sceneReady = Promise.all([shown, sleepImageReady]);

  function setPhase(name) {
    phase = name;
    body.dataset.intro = name;
    const choices = document.querySelector(".choices");
    if (choices) choices.inert = name !== "revealed";
  }

  // 무대(아바타)를 화면 정중앙으로 옮기는 거리 — 레이아웃은 그대로 두고 transform만 사용
  function measureShift(snap = true) {
    const stage = document.querySelector(".stage");
    const welcome = document.getElementById("welcome");
    if (!stage || !welcome) return;
    const wide = getComputedStyle(welcome).gridTemplateColumns.split(" ").length > 1;
    // 측정·배치 동안 전환 효과를 꺼서 처음부터 가운데에 '놓인' 상태로 보이게 함 (미끄러져 들어오지 않음)
    if (snap && phase !== "revealed") stage.style.transition = "none";
    let shift = 0;
    if (wide) {
      const parent = stage.offsetParent;
      const left = (parent?.getBoundingClientRect().left ?? 0) + (parent?.clientLeft ?? 0) + stage.offsetLeft;
      shift = innerWidth / 2 - (left + stage.offsetWidth / 2);
    }
    body.style.setProperty("--intro-shift", `${Math.round(shift)}px`);
    if (snap) {
      void stage.offsetWidth;
      requestAnimationFrame(() => { stage.style.transition = ""; });
    }
  }

  function opening(t) {
    return t < .45 ? .55 * Math.sin((t / .45) * Math.PI / 2) :
      .55 + .45 * (1 - Math.cos(((t - .45) / .55) * Math.PI)) / 2;
  }

  const smooth = t => t * t * (3 - 2 * t);

  // 눈꺼풀 닫힘 정도 (1 = 완전히 감음, 0 = 뜸). shell.js 애니메이션 루프에서 매 프레임 호출
  function eyelid(now) {
    if (phase === "sleep") return overlay || !sleepImageOk ? 1 : 0;
    if (phase === "closing") {
      const t = Math.max(0, Math.min(1, 1 - (closeStart + closeDuration - now) / OVERLAY_CLOSE_MS));
      return reduced() ? 1 : smooth(t);
    }
    if (phase !== "waking") return 0;
    if (overlay) {
      const t = Math.max(0, (now - wakeStart) / (reduced() ? 1 : OVERLAY_WAKE_MS));
      if (t < 1) return 1 - smooth(t);
      setPhase("awake");
      awakeResolve();
      return 0;
    }
    const t = Math.min(1, (now - wakeStart) / (reduced() ? 1 : WAKE_MS));
    if (sleepImageOk) {  // 눈 뜨는 장면은 이미지 전환(CSS)이 담당, 아래 초상화는 뜬 눈 유지
      if (t >= 1) { setPhase("awake"); awakeResolve(); }
      return 0;
    }
    // 처음엔 살짝 떴다가 잠깐 멈칫한 뒤 완전히 뜨는 자연스러운 곡선
    if (t >= 1) {
      setPhase("awake");
      awakeResolve();
      return 0;
    }
    return 1 - opening(t);
  }

  function wake() {
    if (lockscreen) return new Promise(() => {});
    if (!wakePromise) {
      wakePromise = (async () => {
        await sceneReady;
        await wait(reduced() ? 0 : overlay ? 190 : 900);
        if (phase === "sleep") {
          wakeStart = performance.now();
          setPhase("waking");
        }
        await awake;
        await wait(reduced() || overlay ? 0 : 220);
      })();
    }
    return wakePromise;
  }

  function reveal() {
    if (lockscreen) return Promise.resolve();
    if (!revealPromise) {
      if (phase === "sleep" || phase === "waking") awakeResolve();
      setPhase("revealed");
      revealPromise = wait(reduced() ? 0 : MOVE_MS);
    }
    return revealPromise;
  }

  async function center() {
    setPhase("awake");
    revealPromise = null;
    measureShift(false);
    await wait(reduced() ? 0 : MOVE_MS);
    measureShift();
  }

  async function closeEyes(duration, signal) {
    if (signal.aborted) return;
    closeStart = performance.now();
    closeDuration = duration;
    setPhase("closing");
    await new Promise(resolve => {
      const timer = setTimeout(finish, duration);
      function finish() {
        clearTimeout(timer);
        signal.removeEventListener("abort", finish);
        resolve();
      }
      signal.addEventListener("abort", finish, {once: true});
    });
    setPhase(signal.aborted ? "awake" : "sleep");
  }

  // 키 입력·오류·세션 없음 등으로 연출을 건너뛸 때 즉시 메뉴 표시
  function skip() {
    if (lockscreen) return;
    if (!wakePromise) wakePromise = Promise.resolve();
    reveal();
  }

  setPhase(phase);
  if (lockscreen) body.dataset.lockscreen = "true";
  measureShift();
  addEventListener("resize", () => { if (phase !== "revealed") measureShift(); });
  if (!lockscreen && !overlay) setTimeout(skip, 16000);  // 부팅 메뉴 표시 실패 방지

  return {
    eyelid, wake, reveal, center, closeEyes, sceneReady, skip, lockscreen,
    get posing() { return Boolean(overlay) && ["sleep", "waking", "closing"].includes(phase); },
    get revealed() { return phase === "revealed"; },
    get ready() { return wakePromise || Promise.resolve(); },
  };
})();
