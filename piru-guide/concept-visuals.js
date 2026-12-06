const conceptTitles = {
  asyncbasics: "시간표로 보는 await와 gather",
  brain: "그림으로 보는 실행의 갈림길",
  workflows: "시간표로 보는 브리핑 자료 수집",
  safety: "그림으로 보는 승인·취소·만료",
  avatar: "네 컷으로 보는 부팅 인트로",
  memory: "그림으로 보는 대화 기록과 AI 문맥",
};

function addConceptVisual(pageId) {
  const block = section("concept-visual", conceptTitles[pageId]);
  const panel = element("div", "", { class: "data-flow concept-panel" });
  const renderers = {
    asyncbasics: () => renderWaitTimeline(panel, ["커피 만들기", "빵 데우기"], [1, 1]),
    workflows: () => renderWaitTimeline(panel, ["일정 조회", "날씨 조회", "할 일 조회"], [2, 3, 1]),
    brain: () => renderDecisionTree(panel),
    safety: () => renderApproval(panel),
    memory: () => renderContextWindow(panel),
    avatar: () => renderIntroFrames(panel),
  };
  renderers[pageId]();
  block.append(panel);
  return block;
}

function addConceptChoices(panel, description, choices, redraw) {
  const group = element("div", "", { class: "concept-choices", role: "group", "aria-label": description });
  const buttons = choices.map((label, index) => {
    const button = element("button", label, { type: "button", "aria-pressed": "false" });
    button.addEventListener("click", () => select(index));
    group.append(button);
    return button;
  });
  panel.append(group);

  function select(index) {
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    redraw(index);
  }
  return select;
}

function renderDecisionTree(panel) {
  const scenarios = [
    ["같은 세션의 보류 요청에 ‘확인’", 0, "확인 게이트가 보류된 요청을 처리합니다. 이 대화 턴은 여기서 return합니다."],
    ["‘코치 모드 켜줘’", 1, "모드 명령으로 인식되면 현재 모드를 바꾸고 응답한 뒤 return합니다."],
    ["‘아침 브리핑 해줘’", 2, "브리핑에 맞으면 정해진 자료를 먼저 모으고 모델에 요약을 요청합니다. 일반 대화 분기로 계속 내려가지 않습니다."],
    ["‘지금 몇 시야?’", 4, "앞선 조건에 해당하지 않아 일반 대화에 도착합니다. SkillRouter가 이번 질문에 맞는 도구 후보를 준비합니다."],
  ];
  const checks = [
    ["승인 대기 응답인가?", "보류된 요청 처리"],
    ["모드 전환 명령인가?", "모드 변경"],
    ["정해진 워크플로우에 해당하나?", "브리핑 등 실행"],
    ["전문 워커가 필요한가?", "워커 실행"],
    ["앞선 조건에 해당하지 않음", "일반 대화와 도구 선택"],
  ];
  panel.append(element("p", "질문을 하나 골라 보세요. 위에서부터 조건을 확인하며, 선택된 실행 경로 앞에서 멈춥니다."));
  const map = element("ol", "", { class: "decision-map", "aria-label": "피루가 분기를 검사하는 순서" });
  const detail = element("p", "", { class: "concept-detail", "aria-live": "polite" });
  const current = addConceptChoices(panel, "예시 질문", scenarios.map(scenario => scenario[0]), index => {
    const [label, stop, explanation] = scenarios[index];
    rows.forEach((row, i) => {
      row.dataset.state = i === stop ? "chosen" : i < stop ? "visited" : "unreached";
      row.querySelector(".decision-label").textContent = i === stop ? "선택된 경로" : i < stop ? "다음 조건 확인" : "이번 요청에서 검사하지 않음";
    });
    detail.textContent = label + ". " + explanation;
  });
  const rows = checks.map(([condition, outcome]) => {
    const row = element("li");
    row.append(
      element("span", condition, { class: "decision-condition" }),
      element("span", "→", { class: "decision-arrow", "aria-hidden": "true" }),
      element("strong", outcome, { class: "decision-outcome" }),
      element("span", "", { class: "decision-label" }),
    );
    map.append(row);
    return row;
  });
  panel.append(map, detail, element("p", "core/brain.py의 주요 분기만 그렸습니다. 실제 함수에는 프로필 확인과 스마트홈 장면 같은 검사도 있습니다.", { class: "data-flow-footnote" }));
  current(0);
}

function renderWaitTimeline(panel, tasks, durations) {
  panel.append(element("p", "같은 일을 순서대로 기다릴 때와 함께 기다릴 때를 비교해 보세요. 시간은 원리를 보여 주는 예시입니다."));
  const axis = element("div", "", { class: "wait-axis", "aria-hidden": "true" });
  const rows = tasks.map((task, index) => {
    const row = element("div", "", { class: "wait-row" });
    const track = element("div", "", { class: "wait-track", "aria-hidden": "true" });
    const bar = element("span", durations[index] + "초", { class: "wait-bar" });
    const state = element("span", "", { class: "wait-state" });
    track.append(bar);
    row.append(element("strong", task), track, state);
    return { row, track, bar, state };
  });

  const chart = element("div", "", { class: "wait-chart" });
  chart.append(axis, ...rows.map(item => item.row));
  const range = element("input", "", { id: "wait-time", type: "range", min: "0", value: "0", step: "1" });
  const tools = element("div", "", { class: "wait-controls" });
  const clock = element("output", "", { for: range.id });
  const advance = element("button", "1초 앞으로", { type: "button" });
  const reset = element("button", "처음", { type: "button" });
  const buttons = element("div", "", { class: "wait-buttons" });
  buttons.append(advance, reset);
  tools.append(element("label", "관찰 시점", { for: range.id }), range, clock, buttons);
  const result = element("p", "", { class: "concept-detail", "aria-live": "polite" });

  let starts = [];
  let total = 0;

  function setMode(index) {
    let elapsed = 0;
    starts = durations.map(duration => {
      const start = index === 0 ? elapsed : 0;
      elapsed += duration;
      return start;
    });
    total = Math.max(...durations.map((duration, i) => duration + starts[i]));
    range.max = total;
    range.value = 0;
    axis.replaceChildren(...Array.from({ length: total + 1 }, (_, i) => element("span", i + "초")));
    rows.forEach(({bar}, i) => {
      bar.style.insetInlineStart = (starts[i] / total * 100) + "%";
      bar.style.inlineSize = (durations[i] / total * 100) + "%";
    });
    updateTime();
  }

  function updateTime() {
    const time = Number(range.value);
    clock.value = time + "초 / " + total + "초";
    rows.forEach(({track, bar, state}, i) => {
      const start = starts[i];
      const end = start + durations[i];
      const status = time < start ? "대기" : time < end ? "실행 중" : "완료";
      track.style.setProperty("--now", (time / total * 100) + "%");
      bar.dataset.status = status;
      state.textContent = start + "–" + end + "초 · " + status;
    });
    advance.disabled = time === total;
    reset.disabled = time === 0;
    result.textContent = time === total
      ? "모두 끝났습니다. 이제 기다림 다음 줄을 실행할 수 있습니다."
      : rows.filter(item => item.bar.dataset.status === "실행 중").map(item => item.row.firstElementChild.textContent).join(", ") + " 작업이 진행 중입니다.";
  }

  const select = addConceptChoices(panel, "실행 방식", ["차례로 await", "gather로 함께 기다리기"], setMode);
  range.addEventListener("input", updateTime);
  advance.addEventListener("click", () => { range.stepUp(); updateTime(); });
  reset.addEventListener("click", () => { range.value = 0; updateTime(); });
  panel.append(chart, tools, result);
  select(0);
}

function renderApproval(panel) {
  const outcomes = [
    ["승인", "도구 실행", "같은 세션에서 ‘확인’을 받으면 보류해 둔 작업을 한 번 꺼내 그때의 인자로 실행합니다."],
    ["취소", "실행 없이 취소", "보류된 요청을 꺼낸 뒤 취소 응답을 반환합니다. 삭제 도구는 호출하지 않습니다."],
    ["120초 경과", "대기 만료", "이 대화 확인 게이트는 다음에 보류 요청을 확인할 때 120초가 지난 작업을 버립니다. 늦은 확인으로 그 삭제가 실행되지는 않습니다."],
  ];
  panel.append(element("p", "예를 들어 삭제 요청이 권한 검사를 통과해도, 피루는 확인을 받을 때까지 요청을 보류합니다. 아래에서 다음 상황을 골라 보세요."));
  const journey = element("ol", "", { class: "approval-journey" });
  journey.append(element("li", "삭제 요청 받기"), element("li", "권한 확인"), element("li", "승인 대기", { class: "approval-pending" }));
  const result = element("div", "", { class: "concept-detail", "aria-live": "polite" });
  const outcome = element("strong", "");
  const explanation = element("p", "");
  result.append(outcome, explanation);
  panel.append(journey);
  addConceptChoices(panel, "승인 대기 다음 상황", outcomes.map(item => item[0]), index => {
    outcome.textContent = outcomes[index][1];
    explanation.textContent = outcomes[index][2];
    result.dataset.outcome = index === 0 ? "execute" : "no-execute";
  });
  outcome.textContent = "승인 대기 중";
  explanation.textContent = "아직 삭제 도구는 실행되지 않았습니다.";
  panel.append(result);
}

function renderContextWindow(panel) {
  const modes = [
    ["지난 대화 화면", [0, 1, 2, 3], "예시 기록 22개가 모두 화면에 표시됩니다."],
    ["AI에 넘길 최근 문맥", [1, 2, 3], "이 대화방의 최근 20개 메시지가 범위에 들어갑니다. 가장 오래된 두 메시지는 저장돼 있어도 이 범위 밖입니다."],
    ["새 대화 직후", [], "마지막 메시지 뒤로 문맥 시작점을 옮겼습니다. 바로 이 순간에는 범위에 들어갈 새 메시지가 없습니다."],
  ];
  const messages = [
    ["1–2번", "처음 인사를 나눈 메시지 2개"],
    ["3–20번", "프로젝트를 이야기한 메시지 18개"],
    ["21번", "사용자 · 지금 몇 시야?"],
    ["22번", "피루 · 오후 3시예요."],
  ];
  panel.append(element("p", "한 대화방에 가상 메시지 22개가 저장돼 있다고 가정합니다. 화면과 AI가 각각 어느 범위를 읽는지 비교해 보세요."));
  const list = element("ol", "", { class: "context-list", "aria-label": "SQLite에 남아 있는 예시 메시지" });
  const marker = element("p", "문맥 시작점 · 22번 뒤", { class: "context-marker" });
  const detail = element("p", "", { class: "concept-detail", "aria-live": "polite" });
  const select = addConceptChoices(panel, "대화 기록을 보는 방법", modes.map(mode => mode[0]), index => {
    const [, selected, explanation] = modes[index];
    rows.forEach(({row, badge}, i) => {
      const active = selected.includes(i);
      row.dataset.included = String(active);
      badge.textContent = active ? (index === 0 ? "화면에 표시" : "문맥에 포함") : "DB에 보관";
    });
    marker.hidden = index !== 2;
    detail.textContent = explanation;
  });
  const rows = messages.map(([id, text]) => {
    const row = element("li");
    const badge = element("span", "", { class: "context-badge" });
    row.append(element("strong", id), element("span", text), badge);
    list.append(row);
    return {row, badge};
  });
  panel.append(list, marker, detail);
  select(0);
}

function renderIntroFrames(panel) {
  const stages = [
    ["sleep", "눈 감고 대기", "", "sleep에서 초기 화면을 표시합니다. 아바타는 가운데에 있고 모드 메뉴는 아직 누를 수 없습니다."],
    ["waking", "눈을 뜨는 중", "", "waking 상태에서 감은 눈 이미지와 아바타가 서서히 전환됩니다."],
    ["awake", "첫 인사", "환영합니다", "awake가 되면 눈을 뜬 장면이 준비됩니다. 인트로가 정상적으로 진행되면 첫 인사를 재생합니다."],
    ["revealed", "메뉴 표시", "", "revealed에서 아바타가 왼쪽으로 이동하고 모드 선택을 활성화합니다. 화면이 넓을 때 좌우로 배치됩니다."],
  ];
  panel.append(element("p", "그림을 눌러 각 상태에서 무엇이 보이고 무엇을 할 수 있는지 확인해 보세요."));
  const board = element("ol", "", { class: "intro-frames", "aria-label": "부팅 인트로 네 장면" });
  const detail = element("p", "", { class: "concept-detail", "aria-live": "polite" });
  const buttons = stages.map(([phase, title, speech], index) => {
    const item = element("li");
    const button = element("button", "", { type: "button", "aria-pressed": "false", "aria-label": (index + 1) + "단계, " + title });
    const scene = element("span", "", { class: "intro-frame-art", "data-phase": phase, "aria-hidden": "true" });
    const person = element("span", "", { class: "intro-person" });
    const face = element("span", "", { class: "intro-face" });
    face.append(element("span", "", { class: "intro-eyes" }));
    person.append(face);
    scene.append(person);
    if (speech) scene.append(element("span", speech, { class: "intro-speech" }));
    if (phase === "revealed") {
      const menu = element("span", "", { class: "intro-modes" });
      for (const name of ["Windows", "피루 관리자", "집중 모드"]) menu.append(element("span", name));
      scene.append(menu);
    }
    button.append(scene, element("strong", title), element("code", phase));
    button.addEventListener("click", () => show(index));
    item.append(button);
    board.append(item);
    return button;
  });

  function show(index) {
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    detail.textContent = stages[index][3];
  }

  panel.append(board, detail, element("p", "일반적인 인트로 순서를 그린 예시입니다. 오류나 건너뛰기 상황에서는 메뉴로 바로 전환될 수 있습니다.", { class: "data-flow-footnote" }));
  show(0);
}
