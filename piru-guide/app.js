const find = id => document.getElementById(id);
const list = curriculum.flatMap(group => group.lessons.map(([id, title]) => ({ id, title, group: group.title })));
const pages = new Map(list.map(page => [page.id, page]));
const content = find("lesson");
const menu = find("menu");
const search = find("search");
const query = find("query");
const storageKey = "piru-course-complete";
let activeId;

function readProgress() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "[]");
    return new Set(Array.isArray(saved) ? saved.filter(id => id !== "start" && pages.has(id)) : []);
  } catch {
    return new Set();
  }
}

const done = readProgress();

function element(tag, text = "", attrs = {}) {
  const node = document.createElement(tag);
  node.textContent = text;
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  return node;
}

function link(text, href, style = "") {
  return element("a", text, { href, class: style });
}

function section(id, title) {
  const node = element("section", "", { id });
  node.append(element("h2", title));
  return node;
}

function setMenu(open) {
  menu.setAttribute("aria-expanded", String(open));
  find("sidebar").classList.toggle("open", open);
}

function refreshProgress() {
  const total = list.length - 1;
  find("progress").max = total;
  find("progress").value = done.size;
  find("progress-text").textContent = done.size + " / " + total + "강 완료";
  for (const item of find("curriculum").querySelectorAll("[data-lesson]")) {
    const id = item.dataset.lesson;
    const status = item.querySelector("span");
    status.textContent = done.has(id) ? "✓" : "";
    status.setAttribute("aria-label", done.has(id) ? "완료" : "");
    if (id === activeId) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
}

function renderNav() {
  for (const group of curriculum) {
    const block = element("section", "", { class: "nav-group" });
    block.append(element("h2", group.title));
    for (const [id, title] of group.lessons) {
      const item = link(title, "#" + id);
      item.dataset.lesson = id;
      item.append(element("span", "", { class: "completed" }));
      item.addEventListener("click", () => setMenu(false));
      block.append(item);
    }
    find("curriculum").append(block);
  }
}

function renderCover() {
  content.append(find("cover").content.cloneNode(true));
  const buttons = [...content.querySelectorAll("[data-step]")];
  const detail = find("flow-detail");
  function activate(index) {
    for (const [i, button] of buttons.entries()) button.setAttribute("aria-pressed", String(i === index));
    const [title, description, linkedId, action] = flowSteps[index];
    detail.replaceChildren(element("h3", title), element("p", description), link(action, "#" + linkedId, "text-link"));
  }
  buttons.forEach((button, i) => button.addEventListener("click", () => activate(i)));
  activate(0);
  for (const group of curriculum) {
    const card = link("", "#" + group.lessons.find(([id]) => id !== "start")[0], "course-card");
    card.append(element("strong", group.title), element("span", group.lessons.filter(([id]) => id !== "start").length + "개 강의"));
    find("course-cards").append(card);
  }
}

async function copyText(text, button, target) {
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "복사됨";
  } catch {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(target);
    selection.removeAllRanges();
    selection.addRange(range);
    button.textContent = "Ctrl+C로 복사";
  }
  setTimeout(() => { button.textContent = "코드 복사"; }, 1600);
}

function renderSnippet(key, notes, id) {
  const [file, firstLine, source] = snippets[key];
  const card = element("div", "", { class: "snippet" });
  const bar = element("div", "", { class: "code-header" });
  const lines = source.split("\n");
  const location = element("div", "", { class: "code-location" });
  location.append(link(file, "../" + file, "source-link"), element("small", firstLine + "–" + (firstLine + lines.length - 1) + "줄"));
  const code = element("code", "", { class: "code-text" });
  const pre = element("pre", "", { tabindex: "0", "aria-label": file + " 코드 발췌" });
  pre.append(code);
  const copy = element("button", "코드 복사", { type: "button", class: "copy" });
  copy.addEventListener("click", () => copyText(source, copy, code));
  bar.append(location, copy);

  const explanation = element("div", "", { class: "code-notes" });
  explanation.append(element("h3", "줄별 해설"));
  const selector = element("div", "", { class: "note-list", role: "group", "aria-label": "해설을 볼 줄 선택" });
  const output = element("p", "", { class: "note-output", "aria-live": "polite", id: id + "-note" });
  const rendered = lines.map((line, index) => {
    const node = element("span", line, { class: "source-line", "data-line": String(firstLine + index) });
    code.append(node, document.createTextNode(index === lines.length - 1 ? "" : "\n"));
    return node;
  });
  const controls = notes.map(([number]) => {
    const button = element("button", number + "줄", { type: "button", "aria-controls": output.id, "aria-pressed": "false" });
    selector.append(button);
    return button;
  });

  function highlight(index, scroll) {
    const [number, note] = notes[index];
    const until = notes[index + 1]?.[0] ?? (firstLine + lines.length);
    for (const [row, node] of rendered.entries()) node.classList.toggle("highlight", firstLine + row >= number && firstLine + row < until);
    controls.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    output.textContent = note;
    if (scroll) {
      const offset = rendered[number - firstLine].offsetTop - pre.offsetTop;
      pre.scrollTop = Math.max(0, offset - 32);
    }
  }

  controls.forEach((button, i) => button.addEventListener("click", () => highlight(i, true)));
  highlight(0, false);
  explanation.append(selector, output);
  card.append(bar, pre, explanation);
  return card;
}

function renderLesson(page) {
  const data = lessons[page.id];
  const masthead = element("header", "", { class: "lesson-header" });
  masthead.append(element("p", page.group, { class: "eyebrow" }), element("h1", page.title, { tabindex: "-1" }), element("p", data.lead, { class: "lead" }));
  content.append(masthead);

  const concepts = section("principles", "먼저 이해하기");
  for (const [title, body] of data.concepts) concepts.append(element("h3", title), element("p", body));
  content.append(concepts);

  const source = section("walkthrough", "실제 코드 따라 읽기");
  source.append(element("p", "강조된 부분을 위에서 아래로 읽고 아래의 줄 번호를 눌러 해설을 바꿔 보세요.", { class: "muted" }));
  data.code.forEach(([key, notes], i) => source.append(renderSnippet(key, notes, page.id + "-" + i)));
  content.append(source);

  const practice = section("exercise", "이해 확인");
  if (data.command) {
    practice.append(element("p", "프로젝트 루트의 PowerShell에서 실행할 수 있습니다."));
    const command = element("pre", "", { class: "command", tabindex: "0" });
    command.append(element("code", data.command));
    practice.append(command);
  }
  const answer = element("details", "", { class: "answer" });
  answer.append(element("summary", "답안 펼치기"), element("p", data.practice[1]));
  practice.append(element("p", data.practice[0], { class: "question" }), answer);
  content.append(practice);

  const foot = element("div", "", { class: "lesson-footer" });
  const complete = element("button", "", { type: "button", class: "primary" });
  function updateLabel() {
    complete.textContent = done.has(page.id) ? "학습 완료 표시 해제" : "이 수업 완료";
    complete.setAttribute("aria-pressed", String(done.has(page.id)));
  }
  complete.addEventListener("click", () => {
    if (done.has(page.id)) done.delete(page.id);
    else done.add(page.id);
    try { localStorage.setItem(storageKey, JSON.stringify([...done])); } catch {}
    updateLabel();
    refreshProgress();
  });
  updateLabel();
  foot.append(complete);
  const index = list.indexOf(page);
  const next = list[index + 1];
  const nav = element("nav", "", { "aria-label": "이전과 다음 강의" });
  nav.append(link("이전 · " + list[index - 1].title, "#" + list[index - 1].id, "text-link"));
  if (next) nav.append(link("다음 · " + next.title, "#" + next.id, "text-link"));
  foot.append(nav);
  content.append(foot, element("p", "코드 발췌 기준 · 2026년 12월 6일 작업 디렉터리", { class: "snapshot" }));
}

function updatePage(focus) {
  if (location.hash === "#main") return;
  const [requested, anchor] = location.hash.slice(1).split("/");
  const page = pages.get(requested) ?? pages.get("start");
  if (page.id !== activeId) {
    activeId = page.id;
    document.title = page.id === "start" ? "피루 개발 교실 · Project Piru" : page.title + " · 피루 개발 교실";
    content.replaceChildren();
    if (page.id === "start") renderCover();
    else renderLesson(page);
    const outline = find("headings");
    outline.replaceChildren();
    for (const heading of content.querySelectorAll("section[id] > h2")) {
      outline.append(link(heading.textContent, "#" + activeId + "/" + heading.parentElement.id));
    }
    refreshProgress();
    if (!anchor) window.scrollTo(0, 0);
    if (focus && !anchor) content.querySelector("h1").focus({ preventScroll: true });
  }
  const target = anchor && document.getElementById(anchor);
  if (target && content.contains(target)) target.scrollIntoView();
}

function filterSearch() {
  const tokens = query.value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  const results = find("results");
  results.replaceChildren();
  for (const page of list) {
    const data = lessons[page.id];
    const sourceFiles = data?.code.map(([key]) => snippets[key][0]).join(" ");
    const haystack = [page.title, page.group, data?.lead, sourceFiles, data?.concepts.flat().join(" ")].join(" ").toLocaleLowerCase();
    if (!tokens.every(token => haystack.includes(token))) continue;
    const item = link("", "#" + page.id, "search-result");
    item.append(element("strong", page.title), element("span", page.group));
    item.addEventListener("click", () => search.close());
    results.append(item);
  }
  if (!results.children.length) results.append(element("p", "일치하는 강의가 없습니다."));
}

function openSearch() {
  if (search.open) return;
  query.value = "";
  filterSearch();
  search.showModal();
  query.focus();
}

menu.addEventListener("click", () => setMenu(menu.getAttribute("aria-expanded") !== "true"));
find("open-search").addEventListener("click", openSearch);
query.addEventListener("input", filterSearch);
query.addEventListener("keydown", event => {
  if (event.key === "Enter") find("results").querySelector("a")?.click();
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape") setMenu(false);
  if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.target.closest("input, textarea, [contenteditable]")) {
    event.preventDefault();
    openSearch();
  }
});
window.addEventListener("hashchange", () => updatePage(true));
renderNav();
updatePage(false);
