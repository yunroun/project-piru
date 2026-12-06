const flowActors = {
  browser: ["브라우저", "질문을 보내고 화면을 그림"],
  server: ["피루 서버", "메시지를 받아 처리할 곳을 고름"],
  brain: ["대화 엔진", "모델과 도구의 호출 순서를 조정"],
  model: ["대화 모델", "답변을 만들거나 도구를 요청"],
  clock: ["시각 도구", "현재 시각을 읽음"],
  python: ["파이썬 코드", "SQL과 값을 SQLite에 전달"],
  database: ["SQLite", "데이터를 저장하고 골라 읽음"],
};

const dataFlows = {
  layout: {
    title: "피루에서 정보가 오가는 곳",
    actors: ["browser", "server", "brain", "database"],
    steps: [
      [0, 1, "질문 보내기", '{"message": "지금 몇 시야?", "thread_id": "main"}', "기본 채팅 화면은 미리 열어 둔 WebSocket 연결에 질문과 대화방 ID를 보냅니다."],
      [1, 2, "질문 처리하기", "think_and_reply_stream(user_msg, session_id=device_id)", "서버가 대화 엔진에 질문을 건넵니다. 필요하면 대화 엔진이 현재 시각 도구를 호출합니다."],
      [2, 1, "답변 조각 돌려주기", 'yield "지금은 "', "대화 엔진이 반환한 조각을 서버가 하나씩 받습니다. 답변은 설명용 예시입니다."],
      [1, 0, "화면에 답변 붙이기", '{"type": "stream_chunk", "chunk": "지금은 "}', "브라우저는 조각이 도착할 때마다 화면에 추가합니다."],
      [1, 3, "대화 기록 남기기", "INSERT INTO messages (thread_id, role, text, …)", "피루의 대화 기록 코드는 허브 안에서 SQLite에 저장을 요청합니다. 게시 순서는 질문·답변 흐름을 설명하기 위해 단순화했습니다."],
    ],
  },
  network: {
    title: "주소로 찾아가서 상태를 묻기",
    actors: ["browser", "server"],
    footnote: "이 예시에서는 브라우저와 피루 서버가 같은 PC에서 실행됩니다.",
    steps: [
      [0, 1, "접속할 곳 찾기", "127.0.0.1:8088", "127.0.0.1은 현재 컴퓨터입니다. 8088은 브라우저가 접속할 피루의 기본 포트입니다."],
      [0, 1, "상태 요청 보내기", "GET /health", "연결된 뒤 브라우저는 /health라는 경로로 상태를 물어봅니다."],
      [1, 0, "상태 응답 받기", '200 OK\n{"status": "online", …}', "피루 서버가 상태와 데이터를 돌려줍니다. 응답이 보이면 브라우저와 서버 사이에서 정보가 오갔다는 뜻입니다."],
    ],
  },
  web: {
    title: "HTTP 요청 한 번과 응답 한 번",
    actors: ["browser", "server"],
    steps: [
      [0, 1, "요청 보내기", "GET /health\nHost: 127.0.0.1:8088", "GET은 조회를 요청하는 메서드입니다. /health는 들어온 요청을 어떤 함수로 보낼지 결정하는 경로입니다."],
      [1, 0, "응답 보내기", '200 OK\nContent-Type: application/json\n\n{"status": "online", …}', "200은 상태 코드, Content-Type은 응답 본문의 형식, 마지막 줄은 본문 예시입니다."],
    ],
  },
  request: {
    title: "전송 버튼을 누르면 어디로 갈까",
    actors: ["browser", "server", "brain"],
    footnote: "별도 HTTP API인 POST /chat은 본문에서 비교합니다.",
    steps: [
      [0, 1, "질문과 대화방 ID 보내기", '{"message": "지금 몇 시야?", "thread_id": "main"}', "기본 웹 화면의 ws.send()가 이미 열려 있는 WebSocket으로 이 값을 보냅니다."],
      [1, 2, "대화 엔진에 질문 넘기기", "think_and_reply_stream(user_msg, session_id=device_id)", "서버는 받은 질문을 꺼내고 활성 대화방을 맞춘 뒤 파이썬 함수를 호출합니다. 이 호출은 서버 내부에서 일어납니다."],
      [2, 1, "답변 조각 돌려주기", 'yield "지금은 "', "대화 엔진이 결과를 만들면 서버가 조각을 순서대로 받습니다."],
      [1, 0, "받은 조각을 화면에 표시하기", '{"type": "stream_chunk", "chunk": "지금은 "}', "브라우저는 받은 문자열을 현재 답변 뒤에 붙입니다."],
    ],
  },
  websocket: {
    title: "같은 연결로 질문과 답변 조각 주고받기",
    actors: ["browser", "server"],
    steps: [
      [0, 1, "연결 열기", "ws://127.0.0.1:8088/ws/web_browser", "페이지에서 WebSocket 연결을 엽니다. 뒤의 질문과 답변도 이 연결을 사용합니다."],
      [0, 1, "질문 보내기", '{"message": "지금 몇 시야?", "thread_id": "main"}', "전송 버튼을 누르면 질문 한 건과 현재 대화방의 ID를 JSON으로 보냅니다."],
      [1, 0, "첫 답변 조각 받기", '{"type": "stream_chunk", "chunk": "지금은 "}', "브라우저가 답변을 표시할 공간을 만들고 받은 조각을 넣습니다."],
      [1, 0, "다음 조각 이어 붙이기", '{"type": "stream_chunk", "chunk": "오후 3시예요."}', "기존 문자열 뒤에 이번 문자열을 붙이면 화면에는 ‘지금은 오후 3시예요.’가 보입니다. 시각과 조각 수는 예시입니다."],
      [1, 0, "이번 답변 마치기", '{"type": "stream_end"}', "답변이 끝났다는 표시입니다. WebSocket은 계속 열려 있어 다음 질문에도 씁니다."],
    ],
  },
  brain: {
    title: "AI가 시각 도구의 결과를 받아 답변 만들기",
    actors: ["brain", "model", "clock"],
    footnote: "도구가 필요한 일반 대화의 예입니다. 확인 대기나 정해진 워크플로우는 본문에서 다룹니다.",
    steps: [
      [0, 1, "질문과 사용할 도구 목록 보내기", '질문: "지금 몇 시야?"\n도구 목록에 get_current_datetime 포함', "대화 엔진이 이번 요청에서 모델이 사용할 수 있는 도구를 정하고 질문과 함께 보냅니다."],
      [1, 0, "현재 시각 도구 요청하기", '{"name": "get_current_datetime", "args": {}}', "모델이 필요한 도구 이름과 인자를 대화 엔진에 반환합니다."],
      [0, 2, "도구 실행하기", 'registry.execute_tool("get_current_datetime", {})', "대화 엔진이 레지스트리에 등록된 파이썬 도구의 실행을 요청합니다."],
      [2, 0, "시각 결과 받기", '{"time": "15:00:00", …}', "도구가 실행 중인 컴퓨터에서 읽은 시각을 결과로 돌려줍니다."],
      [0, 1, "시각을 답변의 근거로 넘기기", '도구 응답: {"time": "15:00:00", …}', "대화 엔진이 실제 도구 결과를 모델에 보냅니다."],
      [1, 0, "도구 결과를 바탕으로 답변하기", '"지금은 오후 3시예요."', "모델이 사람이 읽을 답변을 만들고, 대화 엔진이 답변 조각을 서버가 읽을 수 있게 반환합니다."],
    ],
  },
  database: {
    title: "SQLite에 넣은 두 행에서 하나만 읽기",
    actors: ["python", "database"],
    footnote: "가상 데이터가 담긴 메모리 DB를 그린 예시입니다. 파이썬과 SQLite는 같은 프로세스에서 동작합니다.",
    table: {
      heading: "예시 messages 테이블",
      columns: ["id", "thread_id", "text"],
      rows: [[1, "study", "First note"], [2, "other", "Another note"]],
      selectAt: 3,
    },
    steps: [
      [0, 1, "테이블 만들기", "CREATE TABLE messages (id INTEGER PRIMARY KEY, thread_id TEXT, text TEXT)", "SQLite에 메시지 테이블을 만들고 어떤 열을 저장할지 알려 줍니다. 아래 표는 행까지 저장한 뒤의 모습입니다."],
      [0, 1, "두 행 저장하기", 'INSERT INTO messages VALUES (?, ?, ?)\n(1, "study", "First note")\n(2, "other", "Another note")', "실습에서는 INSERT를 두 번 실행합니다. 각 행에 어느 대화방에서 온 메시지인지 함께 적습니다."],
      [0, 1, "study 대화방을 골라 읽기", 'SELECT text FROM messages WHERE thread_id = ?\nargs = ("study",)', "WHERE가 대화방을 고르는 조건이고, SELECT text는 어떤 열만 가져올지 정합니다."],
      [1, 0, "조건에 맞는 결과 받기", "[('First note',)]", "SQLite가 study 대화방의 행에서 text 값만 가져옵니다. 표에서 그 행을 강조했습니다."],
    ],
  },
  archive: {
    title: "대화가 저장되고, 다시 화면에 나타나기까지",
    actors: ["browser", "server", "database"],
    footnote: "아래 데이터는 설명용입니다. SQLite를 읽고 쓰는 주체는 피루 서버입니다.",
    steps: [
      [0, 1, "대화방에서 질문 보내기", '{"message": "지금 몇 시야?", "thread_id": "main"}', "브라우저가 현재 대화방 ID와 함께 질문을 보냅니다."],
      [1, 2, "대화 내용 저장하기", 'INSERT INTO messages (thread_id, role, text, …)\n("main", "user", "지금 몇 시야?", …)', "피루의 기록 코드가 대화방 ID, 발화자, 문장을 SQLite에 씁니다."],
      [0, 1, "이전 대화 다시 열기", "GET /threads/main/messages?limit=300", "브라우저가 HTTP로 이 대화방에 저장된 메시지를 요청합니다."],
      [1, 2, "대화방 조건으로 조회하기", 'SELECT id, role, text, device, ts\nFROM messages WHERE thread_id=?\nargs의 첫 값: "main"', "서버가 SQLite에 main 대화방의 행을 골라 달라고 요청합니다."],
      [2, 1, "조회된 행 가져오기", '(id, role, text, device, ts)\n…', "SQLite가 결과를 돌려줍니다. 피루는 각 행을 JSON으로 보낼 수 있는 딕셔너리로 바꿉니다."],
      [1, 0, "지난 메시지를 화면에 그리기", '{"messages": [{"role": "user", "text": "지금 몇 시야?", …}], …}', "서버가 HTTP 응답으로 목록을 보내면 브라우저는 그 목록으로 이전 대화 화면을 다시 그립니다."],
    ],
  },
};

function renderFlowTable(example) {
  const table = element("table", "", { class: "data-flow-table" });
  const columns = element("tr");
  for (const text of example.columns) columns.append(element("th", text, { scope: "col" }));
  const head = element("thead");
  head.append(columns);
  const body = element("tbody");
  for (const values of example.rows) {
    const row = element("tr");
    for (const value of values) row.append(element("td", String(value)));
    body.append(row);
  }
  table.append(element("caption", example.heading), head, body);
  return table;
}

function renderDataFlow(flow) {
  const block = section("visual", "그림으로 보는 정보 전달");
  const figure = element("figure", "", { class: "data-flow" });
  const heading = element("figcaption", flow.title, { class: "data-flow-title" });
  const actors = element("div", "", { class: "data-flow-actors", "aria-hidden": "true" });
  for (const id of flow.actors) {
    const [name, description] = flowActors[id];
    const box = element("div", "", { class: "data-flow-actor" });
    box.append(
      element("span", "", { class: "data-flow-icon", "data-icon": id }),
      element("strong", name),
      element("span", description, { class: "data-flow-actor-description" }),
    );
    actors.append(box);
  }

  const detail = element("div", "", { class: "data-flow-detail", id: "flow-inspection", "aria-live": "polite" });
  const label = element("h3", "");
  const code = element("code", "");
  const preview = element("pre", "", { tabindex: "0", "aria-label": "단계의 데이터 예시" });
  preview.append(code);
  const explanation = element("p", "");
  detail.append(label, preview, explanation);
  const table = flow.table ? renderFlowTable(flow.table) : null;
  if (table) detail.append(table);

  const pathways = element("div", "", { class: "data-flow-paths", role: "group", "aria-label": "정보 이동 단계" });
  const buttons = flow.steps.map(([from, to, title], index) => {
    const button = element("button", "", {
      type: "button", "aria-pressed": "false", "aria-controls": detail.id,
      "aria-label": (index + 1) + "단계, " + flowActors[flow.actors[from]][0] + "에서 " + flowActors[flow.actors[to]][0] + "로, " + title,
      "data-direction": from < to ? "right" : "left",
    });
    const arrow = element("span", "", { class: "data-flow-arrow", "aria-hidden": "true" });
    arrow.style.gridColumn = (Math.min(from, to) + 1) + " / " + (Math.max(from, to) + 2);
    arrow.style.setProperty("--inset", (50 / (Math.abs(to - from) + 1)) + "%");
    arrow.append(element("span", (index + 1) + ". " + title, { class: "data-flow-arrow-label" }));
    button.append(arrow);
    button.addEventListener("click", () => selectStep(index));
    pathways.append(button);
    return button;
  });

  function selectStep(index) {
    const [from, to, , payload, reason] = flow.steps[index];
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    [...actors.children].forEach((actor, i) => { actor.dataset.active = i === from || i === to; });
    label.textContent = flowActors[flow.actors[from]][0] + "에서 " + flowActors[flow.actors[to]][0] + "로";
    code.textContent = payload;
    explanation.textContent = reason;
    if (table) table.classList.toggle("shows-result", index === flow.table.selectAt);
  }

  figure.style.setProperty("--actors", flow.actors.length);
  figure.append(heading, element("p", "화살표를 누르면 그 단계에서 전달하는 데이터가 아래에 표시됩니다.", { class: "data-flow-instruction" }),
    actors, pathways, detail);
  if (flow.footnote) figure.append(element("p", flow.footnote, { class: "data-flow-footnote" }));
  selectStep(0);
  block.append(figure);
  return block;
}
