const architectureVisuals = {
  terminal: ["그림으로 보는 현재 폴더와 실행기", showTerminalArchitecture],
  run: ["로그 해독 지도", showRunArchitecture],
  pyclass: ["그림으로 보는 설계도와 도구 객체", showClassArchitecture],
  secrets: ["그림으로 보는 .env와 Git의 경계", showSecretsArchitecture],
  skills: ["그림으로 보는 도구 선택과 실행", showSkillArchitecture],
  failover: ["그림으로 보는 비상 두뇌와 호출 이력", showFailoverArchitecture],
  node: ["그림으로 보는 요청 번호표와 Future", showNodeArchitecture],
  ext: ["그림으로 보는 접속 권한과 MCP의 경계", showExternalArchitecture],
  boot: ["시간표로 보는 부팅 셸과 허브의 병렬 시작", showBootArchitecture],
  localtts: ["막대로 보는 GPU 메모리 양보와 복구", showGpuArchitecture],
};

function renderArchitectureVisual(pageId) {
  const [title, render] = architectureVisuals[pageId];
  const block = section("architecture-visual", title);
  const figure = element("figure", "", { class: "arch-figure" });
  render(figure);
  block.append(figure);
  return block;
}

function archCode(value) {
  return element("code", value, { class: "arch-code" });
}

function archCard(title, body) {
  const card = element("div", "", { class: "arch-card" });
  card.append(element("h3", title));
  if (body) card.append(typeof body === "string" ? element("p", body) : body);
  return card;
}

function archGroup(...children) {
  const group = element("div", "", { class: "arch-pair" });
  group.append(...children);
  return group;
}

function archCaption(figure, text) {
  figure.append(element("figcaption", text, { class: "arch-caption" }));
}

function archArrow(label) {
  const arrow = element("span", "", { class: "arch-link" });
  arrow.append(element("span", "", { class: "arch-arrow", "aria-hidden": "true" }));
  if (label) arrow.append(element("span", label, { class: "arch-link-label" }));
  return arrow;
}

function archChain(parts, label) {
  const chain = element("div", "", { class: "arch-chain", role: "group", "aria-label": label });
  chain.append(...parts);
  return chain;
}

function archCodeList(values) {
  const list = element("ul", "", { class: "arch-code-list" });
  for (const value of values) {
    const item = element("li");
    item.append(archCode(value));
    list.append(item);
  }
  return list;
}

function showTerminalArchitecture(figure) {
  const tree = element("div", "", { class: "arch-tree" });
  const drive = element("p", "c:\\");
  const project = element("p", "AI-secretary");
  project.append(element("span", "현재 폴더 (cwd)", { class: "arch-pin" }));
  const focus = element("li", "", { class: "arch-tree-focus" });
  const files = element("ul", "", { class: "arch-tree-files" });
  const core = element("li", "core");
  const coreFiles = element("ul");
  coreFiles.append(element("li", "brain.py"));
  core.append(coreFiles);
  files.append(element("li", "server.py"), core);
  focus.append(project, files);
  const folder = element("li", "Project");
  const projectList = element("ul");
  projectList.append(focus);
  folder.append(projectList);
  const driveContents = element("ul");
  driveContents.append(folder);
  tree.append(drive, driveContents);

  const routes = element("dl", "", { class: "arch-definitions" });
  for (const [name, path, meaning] of [
    ["절대경로 · 드라이브부터", "c:\\Project\\AI-secretary\\server.py", "현재 폴더를 어디로 옮겨도 같은 파일을 가리킵니다."],
    ["상대경로 · 핀에서부터", "core/brain.py", "현재 폴더가 AI-secretary일 때 core 폴더 속 brain.py를 가리킵니다."],
  ]) {
    const detail = element("dd");
    detail.append(archCode(path), element("p", meaning));
    routes.append(element("dt", name), detail);
  }
  figure.append(archGroup(archCard("프로젝트 폴더 트리", tree), archCard("경로를 쓰는 두 방법", routes)));

  const consoles = [
    ["python.exe", "콘솔에 연결", "PowerShell에서 실행하면 그 창에서 로그를 읽을 수 있습니다.", true],
    ["pythonw.exe", "콘솔 창 없이 실행", "부팅 셸처럼 검은 콘솔을 띄우지 않는 실행에 사용합니다.", false],
  ].map(([name, label, detail, visible]) => {
    const card = archCard(name);
    const sketch = element("div", "", { class: "arch-console-sketch", "aria-hidden": "true" });
    const icon = element("span", visible ? ">_" : "", { class: "arch-console", "data-visible": String(visible) });
    sketch.append(icon, element("span", label));
    card.append(sketch, element("p", detail));
    return card;
  });
  figure.append(archGroup(...consoles));
  archCaption(figure, "cwd는 명령을 실행하는 현재 폴더입니다. 실행기를 고르는 일과 파일 경로를 고르는 일은 별개입니다.");
}

function showRunArchitecture(figure) {
  const lines = [
    ["[피루 (Piru)] 중앙 허브 서버를 시작합니다. (http://0.0.0.0:8088)", "서버가 어떤 주소와 포트에서 연결을 받으려는지 알려 줍니다. 같은 PC의 브라우저에서는 http://127.0.0.1:8088을 엽니다."],
    ["[Hub Message from 'web_browser'] > 지금 몇 시야?", "브라우저에서 보낸 질문이 피루 서버에 도착했습니다."],
    ["[Track 1 SkillRouter] 장착 스킬: ['core_only'] | 활성 도구(5): ['google_calendar', 'todo_manager', 'timer_alarm', 'life_codex', 'get_current_datetime']", "질문에 맞는 추가 스킬이 없어 기본 도구 5개를 모델에 보여 줍니다. 이 목록은 모델이 고를 수 있는 후보입니다."],
    ["[Tool Execution] 피루가 도구를 실행합니다: 'get_current_datetime' (인자: {})", "모델이 현재 시각 도구를 요청해 피루가 실제로 실행하는 순간입니다. 인자 {}는 전달한 추가 값이 없다는 뜻입니다."],
    ["[Hub Message to 'web_browser'] 답변 전송 완료", "서버가 답변 조각과 종료 신호를 브라우저로 보냈습니다. 이 질문에 대한 답변 전송이 끝났습니다."],
  ];
  const terminal = element("div", "", { class: "arch-log-map" });
  terminal.append(element("div", "PowerShell · 피루 서버 로그", { class: "arch-log-heading" }));
  const entries = element("ol", "", { class: "arch-log-entries", "aria-label": "서버 로그와 줄별 말풍선 해설" });
  for (const [line, explanation] of lines) {
    const entry = element("li", "", { class: "arch-log-row" });
    const log = element("code", line, { class: "arch-log-line" });
    entry.append(log, element("p", explanation, { class: "arch-log-note" }));
    entries.append(entry);
  }
  terminal.append(entries);
  figure.append(terminal);
  archCaption(figure, "실제 코드의 로그 형식으로 구성한 예시입니다. 현재 시각 도구가 호출된 한 번의 대화에서 다섯 줄을 골랐습니다.");
}

function showClassArchitecture(figure) {
  const blueprint = archCard("설계도 · BaseTool", archCodeList(["name", "description", "parameters_schema", "execute()"]));
  blueprint.append(element("p", "추상 클래스에 적힌 네 가지 약속을 구체적인 도구가 구현합니다."));
  const implementation = archCard("구현 · DateTimeTool");
  implementation.append(archCode("class DateTimeTool(BaseTool)"), element("p", "이름·설명·입력 형식·현재 시각을 읽는 동작을 채웁니다."));
  const instance = archCard("객체 · DateTimeTool()");
  instance.append(archCode('tool.name  →  "get_current_datetime"'), element("p", "클래스를 호출해 실제로 사용할 도구 객체를 만듭니다."));
  figure.append(archChain([blueprint, archArrow("상속·구현"), implementation, archArrow("객체 생성"), instance], "추상 클래스에서 도구 객체까지"));
  const label = element("div", "", { class: "arch-marker" });
  label.append(archCode("@property"), archCode("def name(self):"), element("span", "함수 위에 붙이는 표시"));
  figure.append(archChain([archCard("이름표", label), archArrow("속성으로 읽기"), archCard("사용하는 곳", archCode("tool.name"))], "property가 붙은 메서드를 속성으로 읽기"));
  archCaption(figure, "@property를 붙인 이름은 괄호 없이 읽습니다. 실제 동작을 실행하는 execute()는 메서드 호출을 사용합니다.");
}

function showSecretsArchitecture(figure) {
  const pc = archCard("내 PC 폴더", archCodeList(["server.py", "core/"]));
  const vault = element("div", "", { class: "arch-mark arch-mark-stop" });
  vault.append(archCode(".env"), element("span", "비밀 금고"));
  pc.append(vault);
  const gate = archCard(".gitignore 검문소");
  gate.append(element("p", "이 예시에서는 커밋할 후보에서 .env를 제외합니다."));
  const denied = element("div", ".env 차단 · PC에 남음", { class: "arch-mark arch-mark-stop" });
  gate.append(denied);
  const github = archCard("GitHub 공개 저장소", archCodeList(["server.py", "core/"]));
  github.append(element("p", "커밋하고 푸시한 소스가 올라갑니다."));
  figure.append(archChain([pc, archArrow("추적 후보"), gate, archArrow("커밋·푸시"), github], "로컬 파일 중 무엇이 공개 저장소에 올라가는가"));
  archCaption(figure, ".gitignore는 아직 추적하지 않은 파일에 적용됩니다. 이미 커밋된 파일이나 지난 기록을 지우지는 않습니다.");
}

function showSkillArchitecture(figure) {
  const funnel = element("ol", "", { class: "arch-funnel", "aria-label": "전체 도구에서 이번 후보를 고르는 깔때기" });
  for (const [title, detail] of [
    ["전체 도구 창고 · 로컬 42개", "설치나 외부 도구 등록에 따라 전체 개수는 달라질 수 있습니다."],
    ["SkillRouter · 질문과 최근 문맥", "상시 기본 도구 5개에 질문과 맞는 스킬의 도구를 더합니다."],
    ["LLM에 전달 · 이번 후보의 이름과 설명", "그림에서는 알아보기 쉽게 시각·일정·날씨 도구 3개만 예로 표시합니다."],
  ]) {
    const row = element("li");
    row.append(element("strong", title), element("span", detail));
    funnel.append(row);
  }
  figure.append(funnel);
  const request = archCard("모델이 현재 시각 도구 요청", archCode("{name: 'get_current_datetime', args: {}}"));
  const execute = archCard("레지스트리가 도구 실행", archCode("registry.execute_tool(name, args)"));
  execute.append(element("p", "등록된 도구의 execute()를 호출합니다."));
  const result = archCard("결과가 모델로 돌아옴", archCode('{time: "15:00:00", …}'));
  figure.append(archChain([request, archArrow("호출"), execute, archArrow("결과"), result], "모델의 도구 요청부터 결과까지"));
  archCaption(figure, "도구를 후보에 넣는 것과 실제로 실행하는 것은 서로 다른 단계입니다. 모델의 요청 뒤에 권한 검사와 필요한 승인 절차가 적용됩니다.");
}

function showFailoverArchitecture(figure) {
  const rows = [
    ["Tier 1 · Gemini", "주력 · 무료 등급으로 설정 가능", "429·장애로 주력 후보를 사용하지 못하면"],
    ["Tier 2-1 · Groq", "첫 번째 예비 클라우드", "실패하거나 설정되지 않았으면"],
    ["Tier 2-2 · OpenRouter", "두 번째 예비 클라우드", "클라우드가 실패하거나 오프라인이면"],
    ["Tier 3 · 로컬 Ollama", "PC에 준비된 로컬 모델", ""],
  ];
  const board = element("div", "", { class: "arch-relay" });
  const chain = element("ol", "", { class: "arch-relay-chain", "aria-label": "실패할 때 넘어가는 모델 순서" });
  for (const [name, detail, condition] of rows) {
    const row = element("li", "", { class: "arch-relay-row" });
    const stage = archCard(name, detail);
    row.append(stage, archArrow("이력"));
    if (condition) row.append(element("p", condition, { class: "arch-failure" }));
    chain.append(row);
  }
  const monitor = archCard("/monitor", "호출 결과와 모델 전환 이력을 모아 보여 줍니다.");
  monitor.classList.add("arch-monitor");
  board.append(chain, monitor);
  figure.append(board);
  archCaption(figure, "성공한 단계에서 답을 돌려줍니다. 예비 클라우드는 키가 설정돼 있어야 하고, Ollama는 활성화되어 있고 로컬 모델을 사용할 수 있어야 합니다.");
}

function showNodeArchitecture(figure) {
  const waiting = element("div", "", { class: "arch-rpc-future" });
  waiting.append(element("span", "번호표 #rpc-a1", { class: "arch-origin" }), element("strong", "Future · 빈 상자"), element("p", "결과가 올 때까지 허브에 보관"));
  const phone = archCard("스마트폰", "연결 확인 요청을 받습니다.");
  const request = archCard("PC 허브", waiting);

  const response = archCard("스마트폰");
  response.append(archCode("type: rpc_response"), archCode("request_id: rpc-a1"), archCode("result: {alive: true, …}"));
  const returnArrow = archArrow("결과 회신");
  returnArrow.classList.add("arch-link-back");

  const lookup = archCard("PC 허브 · 번호표로 찾기");
  lookup.append(archCode("_pending_calls.pop('rpc-a1')"), element("p", "번호표가 붙은 상자를 대기 목록에서 꺼냅니다."));
  const filled = element("div", "", { class: "arch-rpc-future", "data-filled": "true" });
  filled.append(element("span", "번호표 #rpc-a1", { class: "arch-origin" }), element("strong", "Future · 결과가 든 상자"), archCode("{alive: true, …}"));

  const steps = [
    ["번호표와 빈 상자를 만들고 요청", archChain([request, archArrow("요청 전송"), phone], "PC 허브에서 스마트폰으로 요청"),
      '허브는 번호표를 대기 목록의 Future와 짝지은 뒤 request_id: "rpc-a1"이 들어 있는 rpc_request를 보냅니다.'],
    ["같은 번호표로 결과 회신", archChain([archCard("PC 허브", "응답을 받습니다."), returnArrow, response], "스마트폰에서 PC 허브로 회신"),
      "스마트폰은 연결을 확인한 뒤 요청에서 받은 request_id를 응답에 그대로 넣습니다."],
    ["번호표와 맞는 상자에 결과 채우기", archChain([lookup, archArrow("결과 저장"), archCard("대기 중이던 요청", filled)], "번호표가 일치하는 Future를 찾아 결과 기록"),
      "허브가 set_result()로 빈 상자에 응답을 채우면, 그 Future를 기다리던 코드가 결과를 받고 이어서 실행됩니다."],
  ];
  const flow = element("ol", "", { class: "arch-rpc-steps" });
  for (const [title, drawing, explanation] of steps) {
    const step = element("li");
    step.append(element("h3", title), drawing, element("p", explanation));
    flow.append(step);
  }
  figure.append(flow);
  archCaption(figure, "그림에서는 번호표를 #rpc-a1로 표시했습니다. 실제 메시지에서는 # 없이 request_id 값으로 보내며, 실제 요청마다 새 ID를 만듭니다.");
}

function showExternalArchitecture(figure) {
  const permissions = element("dl", "", { class: "arch-permissions" });
  for (const [surface, tier, label] of [
    ["PC 로컬", "full", "전체 권한"],
    ["모바일·사설망/VPN", "standard", "일반 실행"],
    ["외부 원격", "read_only", "읽기 전용"],
    ["메신저 브리지", "standard", "일반 실행"],
    ["자동화 트리거", "standard", "일반 실행"],
  ]) {
    const detail = element("dd");
    detail.append(archCode(tier), element("span", label));
    const row = element("div", "", { class: "arch-permission", "data-tier": tier });
    row.append(element("dt", surface), detail);
    permissions.append(row);
  }
  figure.append(archCard("5-Surface 접속 경로별 기본 권한", permissions));
  const external = archCard("외부 MCP 도구", "권한 검사에 통과한 요청만 실행 경로로 들어갑니다.");
  const boundary = element("div", "", { class: "arch-boundary" });
  boundary.append(archCode("<untrusted_external_data>"), element("p", "외부 도구의 반환값"), archCode("</untrusted_external_data>"));
  const filter = archCard("외부 결과의 경계", boundary);
  const brain = archCard("피루 대화 엔진", "감싼 결과가 외부에서 온 참고 자료임을 구분합니다.");
  figure.append(archChain([external, archArrow("실행 결과"), filter, archArrow("자료 전달"), brain], "외부 MCP 결과가 전달되는 안전 경계"));
  archCaption(figure, "권한은 도구를 실행해도 되는지 확인하고, 태그는 돌아온 내용이 외부 자료임을 표시합니다. 표는 기본 설정입니다.");
}

function showBootArchitecture(figure) {
  const origin = element("p", "Windows 로그인 · 허브가 아직 꺼져 있는 경우", { class: "arch-origin" });
  const timeline = element("div", "", { class: "arch-boot-timeline", role: "group", "aria-label": "로그인 뒤 병렬 기동하는 두 경로" });
  for (const [lane, ready, first, second, note] of [
    ["위 · 화면 경로", "약 1초 목표", "경량 셸 서버", "Edge 키오스크 → 모드 선택 표시", "잠금 화면이 남아 있으면 Edge 화면은 잠금 해제 뒤에 표시합니다."],
    ["아래 · 백그라운드 경로", "준비 시간은 환경에 따라 다름", "server.py 병렬 실행", "중앙 허브 준비 → 관리자 화면 연결", "허브가 준비되면 관리자 모드에서 중앙 허브 화면과 /monitor를 사용할 수 있습니다."],
  ]) {
    const card = archCard(lane);
    const timing = element("p", ready, { class: "arch-time" });
    card.append(timing, archChain([element("strong", first, { class: "arch-chip" }), archArrow(), element("strong", second, { class: "arch-chip" })], lane), element("p", note));
    timeline.append(card);
  }
  figure.append(origin, timeline);
  archCaption(figure, "두 경로는 같은 로그인에서 출발합니다. 경량 서버는 허브의 전체 준비를 기다리지 않고 먼저 화면을 제공하기 위한 경로입니다.");
}

function showGpuArchitecture(figure) {
  const legend = element("p", "색이 채워진 부분은 Qwen3-TTS가 차지하는 몫입니다. 남은 영역은 다른 작업과 나누어 씁니다.", { class: "arch-gpu-legend" });
  const scale = element("div", "", { class: "arch-gpu-scale", "aria-hidden": "true" });
  for (const tick of ["0 GB", "3 GB", "6 GB"]) scale.append(element("span", tick));
  const bars = element("ol", "", { class: "arch-gpu-stages" });
  for (const [title, usage, detail] of [
    ["평소 · Qwen3-TTS 실행", 3.5, "음성 서버가 GPU 메모리 약 3.5 GB를 사용합니다."],
    ["게임·무거운 앱 감지 · 자동 중지", 0, "가드가 Qwen3-TTS를 중지해 그 몫을 반환합니다. 반환된 영역은 게임 등 다른 앱이 쓸 수 있습니다."],
    ["GPU 여유가 20초 유지 · 자동 재기동", 3.5, "작업이 끝나고 기준에 맞는 여유가 기본 20초 연속 유지되면 재기동을 시도합니다. 막대는 모델 로딩 완료 후의 예시입니다."],
  ]) {
    const caption = element("div", "", { class: "arch-gpu-stage-title" });
    const used = usage ? "약 3.5 / 6 GB" : "0 / 6 GB";
    caption.append(element("strong", title), element("span", used));
    const stage = element("li");
    const bar = element("div", "", { class: "arch-gpu-bar", "aria-hidden": "true" });
    const fill = element("span", "");
    fill.style.inlineSize = (usage / 6 * 100) + "%";
    bar.append(fill);
    stage.append(caption, bar, element("p", detail));
    bars.append(stage);
  }
  figure.append(element("p", "RTX 3060 · VRAM 6 GB 기준 예시", { class: "arch-origin" }), legend, scale, bars);
  archCaption(figure, "VRAM은 GPU가 직접 사용하는 메모리입니다. 이 그림은 Qwen3-TTS의 몫을 비교한 예로, 전체 GPU 사용량은 실행 중인 앱에 따라 달라집니다.");
}
