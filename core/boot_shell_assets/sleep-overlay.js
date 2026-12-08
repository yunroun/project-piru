"use strict";

(() => {
  const body = document.body;
  const mode = body.dataset.overlay;
  if (!mode) return;

  const isPreview = body.dataset.preview === "1";
  const ticket = fragment.get("overlay");
  if (ticket) history.replaceState(null, "", location.pathname + location.search);
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const afterPaint = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const phrases = {welcome: "오셨군요.", return: "이전 화면으로 돌아갑니다."};
  const quietBriefing = "특이사항 없습니다.";
  const connectionLabel = isPreview ? "절전 오버레이 미리보기" : "로컬 세션";
  find("connection").textContent = connectionLabel;

  async function sendOverlayEvent(event) {
    try {
      const response = await fetch("/sleep-overlay/event", {
        method: "POST",
        headers: {"Content-Type": "application/json", ...(ticket ? {"X-Piru-Overlay": ticket} : {})},
        body: JSON.stringify({event, mode, preview: isPreview}),
        keepalive: true,
        signal: AbortSignal.timeout(4000),
      });
      return response.ok;
    } catch {
      return false;
    }
  }

  async function prepareLine(kind, narrationId = "", signal, {cachedOnly = false} = {}) {
    try {
      const query = new URLSearchParams({kind, narration_id: narrationId, ...(cachedOnly ? {cached: "1"} : {})});
      const timeout = AbortSignal.timeout(cachedOnly ? 3000 : 19000);
      const response = await fetch("/sleep-overlay/voice?" + query, {
        method: "POST", signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      });
      return response.ok && response.status !== 204 ? await response.blob() : null;
    } catch {
      return null;
    }
  }

  async function prepareFixedLine(kind, file, narrationId = "") {
    // 1순위 엔진(.env PIRU_TTS_ENGINE)으로 실시간 합성 → 늦으면 이미 만들어 둔 1순위 캐시
    // → 그래도 없을 때만 내장 SunHi 파일. 절전 직후 로컬 음성 예열이 느려도 1순위 음색을 유지합니다.
    const preferred = prepareLine(kind, narrationId);
    const quick = await Promise.race([preferred, wait(1600).then(() => null)]);
    if (quick) return quick;
    const cached = await prepareLine(kind, narrationId, undefined, {cachedOnly: true});
    if (cached) return cached;
    const fallback = await fetch("/boot-shell/assets/sleep-" + file + ".mp3", {
      signal: AbortSignal.timeout(4000),
    }).then(response => response.ok ? response.blob() : null).catch(() => null);
    return fallback || await preferred;
  }

  function untilSpoken(start, timeout, signal) {
    return new Promise(resolve => {
      if (signal?.aborted) return resolve("cancelled");
      const timer = setTimeout(() => finish("unavailable"), timeout);
      const abort = () => finish("cancelled");
      function finish(result) {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
        resolve(result);
      }
      signal?.addEventListener("abort", abort, {once: true});
      start(finish);
    });
  }

  async function speakLine(text, ready, audioFile, {narration = false, signal} = {}) {
    if (signal?.aborted) return "cancelled";
    const playback = startAvatarSpeech();
    const [blob] = await Promise.all([audioFile, ready]);
    if (playback.generation !== audioGeneration || signal?.aborted) return "cancelled";
    const timeout = narration ? 30000 : 8000;
    try {
      if (blob) {
        const audio = loadAvatarAudio(blob, playback, text);
        const result = await untilSpoken(finish => {
          audio.addEventListener("playing", () => {
            message.textContent = narration ? "부재중 브리핑을 읽고 있습니다." : text;
          }, {once: true});
          audio.addEventListener("ended", () => finish("played"), {once: true});
          audio.addEventListener("error", () => finish("unavailable"), {once: true});
          audio.play().catch(error => finish(error.name === "NotAllowedError" ? "blocked" : "unavailable"));
        }, timeout, signal);
        audio.pause();
        if (result !== "unavailable") return result;
      }
      if (!signal?.aborted && playback.generation === audioGeneration &&
          window.speechSynthesis && window.SpeechSynthesisUtterance) {
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = "ko-KR";
        utterance.rate = .96;
        utterance.onstart = () => {
          if (playback.generation !== audioGeneration) return;
          message.textContent = narration ? "부재중 브리핑을 읽고 있습니다." : text;
          speechFrames = PiruSpeech.timeline(text, text.length * 110);
          spokenAt = performance.now();
        };
        return await untilSpoken(finish => {
          utterance.onend = () => finish("played");
          utterance.onerror = event => finish(event.error === "not-allowed" ? "blocked" : "unavailable");
          window.speechSynthesis.speak(utterance);
        }, timeout, signal);
      }
      return signal?.aborted ? "cancelled" : "unavailable";
    } catch {
      return "unavailable";
    } finally {
      if (playback.generation === audioGeneration) {
        stopGreeting();
        state("idle");
        if (narration) message.textContent = "";
      }
    }
  }

  async function loadBriefing() {
    const meta = find("briefing-meta");
    const cards = find("briefing-cards");
    try {
      const response = await fetch("/sleep-overlay/briefing?away=" + body.dataset.away, {
        signal: AbortSignal.timeout(4000),
      });
      if (!response.ok) throw Error("브리핑");
      const data = await response.json();
      meta.textContent = data.away_label + " 부재 · " + data.now_label;
      cards.replaceChildren();
      for (const item of data.cards) {
        const card = document.createElement("article");
        card.className = "mode briefing-card";
        card.dataset.tone = item.tone || "";
        const badge = document.createElement("span");
        badge.className = "briefing-badge";
        badge.textContent = item.badge || "알림";
        const content = document.createElement("span");
        const title = document.createElement("b");
        title.textContent = item.title || "";
        const description = document.createElement("small");
        description.textContent = item.body || "";
        content.append(title, description);
        card.append(badge, content);
        cards.append(card);
      }
      return data;
    } catch {
      meta.textContent = "부재중 브리핑을 불러오지 못했습니다.";
      return null;
    }
  }

  async function runResume() {
    let voiceAbort = new AbortController();
    const briefing = loadBriefing();
    const wake = Intro.wake();
    const greetingAudio = prepareFixedLine("welcome", "welcome");
    function prepareNarration(data) {
      if (!data?.narration_id) return null;
      return data.narration === quietBriefing
        ? prepareFixedLine("briefing", "clear", data.narration_id)
        : prepareLine("briefing", data.narration_id);
    }
    const narration = briefing.then(prepareNarration);
    const greeting = speakLine(phrases.welcome, wake, greetingAudio, {signal: voiceAbort.signal});
    const reveal = Promise.race([greeting, wake.then(() => wait(2300))]).then(() => Intro.reveal());
    await reveal;
    const confirm = find("overlay-confirm");
    const manager = find("overlay-workspace");
    const listen = find("overlay-listen");
    confirm.disabled = false;
    manager.disabled = false;
    listen.disabled = false;
    confirm.focus({preventScroll: true});

    let returning = false;
    let entering = false;
    async function finish() {
      if (returning || entering) return;
      returning = true;
      voiceAbort.abort();
      confirm.disabled = true;
      manager.disabled = listen.disabled = true;
      window.removeEventListener("keydown", confirmKey);
      await speakLine(phrases.return, Intro.center(), prepareFixedLine("return", "return"));
      // 'ended' 뒤에도 스피커로 나가는 중인 소리가 남아 있어, 바로 닫으면 말끝이 잘립니다.
      await wait(700);
      await closeResume();
    }
    async function closeResume() {
      const done = await sendOverlayEvent("resume_done");
      if (isPreview || !done) {
        message.textContent = done ? "미리보기가 끝났습니다. 이 창을 닫아 주세요." : "이전 화면으로 자동 복귀하지 못했습니다. 이 창을 닫아 주세요.";
      }
    }
    function confirmKey(event) {
      if (event.repeat || !["Enter", " ", "Escape"].includes(event.key)) return;
      if ([manager, listen].includes(event.target) && event.key !== "Escape") return;
      event.preventDefault();
      finish();
    }
    async function openWorkspace() {
      if (returning || entering) return;
      entering = true;
      confirm.disabled = manager.disabled = listen.disabled = true;
      try {
        let token = "";
        if (!isPreview) {
          const response = await fetch("/sleep-overlay/workspace", {
            method: "POST", headers: {"X-Piru-Overlay": ticket || ""},
            signal: AbortSignal.timeout(4000),
          });
          if (!response.ok) throw Error("워크스페이스");
          token = (await response.json()).hub_token;
        }
        voiceAbort.abort();
        window.removeEventListener("keydown", confirmKey);
        const tools = document.querySelector("#workspace .tools");
        tools.querySelectorAll("nav:not(:first-child)").forEach(nav => { nav.hidden = true; });
        const exit = document.createElement("button");
        exit.type = "button";
        exit.textContent = "이전 화면으로";
        exit.addEventListener("click", () => {
          exit.remove();
          workspace = false;
          hubToken = "";
          find("hub").removeAttribute("src");
          delete body.dataset.workspace;
          find("workspace").hidden = true;
          find("welcome").hidden = false;
          find("connection").textContent = connectionLabel;
          confirm.disabled = manager.disabled = listen.disabled = entering = false;
          window.addEventListener("keydown", confirmKey);
          manager.focus({preventScroll: true});
        });
        tools.append(exit);
        body.dataset.workspace = "true";
        message.textContent = "";
        apply({mode: "workspace", preview: isPreview, hub_token: token});
      } catch {
        entering = false;
        confirm.disabled = manager.disabled = listen.disabled = false;
        message.textContent = "피루 관리자 모드를 열지 못했습니다. 다시 시도해 주세요.";
      }
    }
    document.querySelectorAll("[data-page]").forEach(button =>
      button.addEventListener("click", () => loadWorkspacePage(button.dataset.page)));
    window.addEventListener("keydown", confirmKey);
    confirm.addEventListener("click", finish);
    manager.addEventListener("click", openWorkspace);
    async function finishNarration(greeted, signal, replay = false) {
      const result = await greeted;
      if (signal.aborted) return;
      if (result === "blocked") {
        message.textContent = "브라우저에서 자동 재생이 차단되었습니다. ‘안내 음성 듣기’를 눌러 주세요.";
        return;
      }
      message.textContent = "브리핑 음성을 준비하고 있습니다.";
      const data = (await briefing) || (replay ? await loadBriefing() : null);
      const audioFile = replay ? narration.then(blob => blob || prepareNarration(data)) : narration;
      const summary = await speakLine(data?.narration || "부재중 브리핑을 불러오지 못했습니다.", reveal, audioFile,
        {narration: true, signal});
      if (signal.aborted) return;
      if (summary === "blocked") {
        message.textContent = "브라우저에서 자동 재생이 차단되었습니다. ‘안내 음성 듣기’를 눌러 주세요.";
      } else if (summary !== "played" || result !== "played") {
        message.textContent = "일부 안내 음성을 재생하지 못했습니다. ‘안내 음성 듣기’로 다시 시도할 수 있습니다.";
      }
    }
    listen.addEventListener("click", () => {
      voiceAbort.abort();
      voiceAbort = new AbortController();
      const signal = voiceAbort.signal;
      const replay = speakLine(phrases.welcome, wake, greetingAudio, {signal});
      finishNarration(replay, signal, true);
    });
    await finishNarration(greeting, voiceAbort.signal);
  }

  async function runSleep() {
    const input = new AbortController();
    const closing = new AbortController();
    const cancelOptions = {signal: input.signal, capture: true};

    async function cancel() {
      closing.abort();
      input.abort();
      message.textContent = "절전을 취소했습니다.";
      await sendOverlayEvent("sleep_cancel");
    }
    window.addEventListener("keydown", event => {
      if (event.repeat || (event.code === "KeyS" && event.ctrlKey && event.altKey)) return;
      event.preventDefault();
      cancel();
    }, cancelOptions);
    window.addEventListener("pointerdown", cancel, cancelOptions);
    window.addEventListener("wheel", cancel, cancelOptions);
    let pointerTravel = 0;
    window.addEventListener("pointermove", event => {
      pointerTravel += Math.hypot(event.movementX || 0, event.movementY || 0);
      if (pointerTravel >= 24) cancel();
    }, cancelOptions);

    message.textContent = "3초 후 절전 모드로 전환됩니다 · 마우스나 키보드 입력으로 취소";
    await Intro.sceneReady;
    await afterPaint();
    if (closing.signal.aborted) return;
    await Intro.closeEyes(3000, closing.signal);
    await afterPaint();
    if (closing.signal.aborted) return;
    input.abort();
    const done = await sendOverlayEvent("sleep_commit");
    if (isPreview || !done) {
      await wait(900);
      message.textContent = done ? "미리보기 · 이 장면에서 절전으로 전환됩니다." : "절전 요청을 처리하지 못했습니다.";
      await Intro.center();
    }
  }

  (mode === "sleep" ? runSleep() : runResume()).catch(() => {
    Intro.center();
    stopGreeting();
    message.textContent = "절전 연출을 마치지 못했습니다. 이 창을 닫아 주세요.";
  });
})();
