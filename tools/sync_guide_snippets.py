"""
tools/sync_guide_snippets.py
piru-guide/snippets.js 를 실제 피루 소스 파일의 최신 코드·줄 번호와 자동 동기화합니다.
- 실행: python tools/sync_guide_snippets.py
- 검증: python tools/sync_guide_snippets.py --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
GUIDE_DIR = ROOT / "piru-guide"
SNIPPETS_JS = GUIDE_DIR / "snippets.js"
COURSE_JS = GUIDE_DIR / "course.js"

# (key, relative_path, unique_start_anchor, line_count)
SNIPPET_SPECS: List[Tuple[str, str, str, int]] = [
    # 0부 · 기초 체력
    ("console-python", "tools/boot_shell.py", "def console_python() -> str:", 10),
    ("datetime-class", "tools/plugins/datetime_tool.py", "class DateTimeTool(BaseTool):", 16),
    ("chat-request", "server.py", "class ChatRequest(BaseModel):", 4),
    ("gitignore", ".gitignore", "# Python & Environments", 15),
    ("server-run", "server.py", 'if __name__ == "__main__":', 31),
    ("health-route", "server.py", '@app.get("/health")', 8),
    # 본 강의
    ("mount", "server.py", '    allow_headers=["Authorization", "Content-Type"],', 5),
    ("chat", "server.py", '@app.post("/chat", dependencies=[Depends(verify_access_token)])', 13),
    ("ws-open", "server.py", "            function connectWebSocket() {", 10),
    ("ws-send", "server.py", "                // 웹소켓 메시지 전송", 4),
    ("ws-thread", "server.py", '            user_msg = data.get("message", "").strip()', 5),
    ("ws-display", "server.py", '                    if (data.type === "stream_chunk") {', 18),
    ("collect", "core/brain.py", '    async def think_and_reply(self, user_message: str, session_id: str = "default") -> str:', 5),
    ("stream", "server.py", "            if user_msg:", 14),
    ("brain", "core/brain.py", "        recent_turns = memory.get_history(session_id)[-4:]", 20),
    ("model", "core/brain.py", "    def record_failure(self, model: str, error_msg: str):", 29),
    ("tier2-failover", "core/brain.py", "        # Tier 2: 타사 클라우드 백업 (1순위 Groq -> 2순위 OpenRouter 순차 시도)", 30),
    ("monitor-data", "server.py", '@app.get("/monitor/data", dependencies=[Depends(verify_access_token)])', 18),
    ("node-response", "core/node_rpc.py", "    def resolve_rpc_response(self, payload: Dict[str, Any]) -> bool:", 9),
    ("node-send", "core/node_rpc.py", '        req_id = f"rpc-{uuid.uuid4().hex[:10]}"', 13),
    ("skills-input", "core/skill_router.py", '    def route(self, user_message: str, recent_context: str = "") -> SkillRouteResult:', 7),
    ("skills-match", "core/skill_router.py", "        for pack in self.packs:", 21),
    ("discover", "tools/registry.py", "                for attr_name in dir(module):", 11),
    ("execute", "tools/registry.py", '            print(f"\\n[Tool Execution] 피루가 도구를 실행합니다:', 11),
    ("clock", "tools/plugins/datetime_tool.py", "    async def execute(self, **kwargs) -> Dict[str, str]:", 11),
    ("briefing", "core/workflows/daily_briefing_flow.py", "        today_cal, tomorrow_cal, todos, weather, unread_emails, outing = await asyncio.gather(", 23),
    ("gate-brain", "core/brain.py", 'yield perm["block_message"]', 18),
    ("gate-confirm", "core/workflows/safe_action_guard.py", "        pending = self.take_pending(session_id)", 19),
    ("permissions-check", "core/permissions.py", "    def check(", 25),
    ("mcp-adapter", "core/mcp_client.py", "class MCPToolAdapter(BaseTool):", 47),
    ("worker", "core/subagents/manager.py", "        worker_cls = WORKER_CLASSES.get(worker_name)", 28),
    ("boot", "tools/boot_shell.py", "    escape = threading.Event()", 21),
    ("intro", "core/boot_shell_assets/intro.js", "  function setPhase(name) {", 6),
    ("rms", "core/boot_shell_assets/shell.js", "function speechRms() {", 7),
    ("stt", "voice/stt.py", "    def transcribe(self, audio_16k: np.ndarray) -> str:", 15),
    ("cache", "core/boot_shell_ui.py", "        text = greeting_text()", 18),
    ("tts", "core/boot_shell_ui.py", '        with tempfile.TemporaryDirectory(prefix="piru-greeting-") as directory:', 21),
    ("tts-sdk", "voice/tts.py", "            contents=prompt,", 31),
    ("tts-cooldown", "voice/tts.py", "    async def synthesize_gemini_wav(self, text: str, output_path: Path, *, timeout: float = 15.0) -> bool:", 15),
    ("gpu-guard", "core/tts_gpu_guard.py", "    def _detect_heavy_reason(self, snap: GPUSnapshot) -> tuple[str, bool]:", 13),
    ("gpu-yield", "core/tts_gpu_guard.py", "        # Case 1: Qwen3 서버가 켜져 있을 때 -> 무거운 작업 감지 시 자동 양보", 20),
    ("memory", "core/memory.py", "    def save(self):", 10),
    ("archive-schema", "core/conversation_archive.py", "                CREATE TABLE IF NOT EXISTS threads (", 19),
    ("archive-save", "core/conversation_archive.py", "    def add_message(", 17),
    ("archive-context", "core/memory.py", "    def append_turn(", 15),
    ("archive-browser", "server.py", "            async function loadThreadMessages(threadId, focusMid) {", 9),
    ("archive-route", "server.py", '@app.get("/threads/{thread_id}/messages"', 4),
    ("archive-read", "core/conversation_archive.py", "    def get_messages(", 11),
    ("config", "core/config.py", "# 프로젝트 루트 디렉터리 경로 (.env 파일 위치)", 12),
    ("token", "server.py", "def verify_access_token(request: Request) -> None:", 11),
    ("test", "tests/test_boot_shell.py", "def load_tests(loader, suite, pattern):", 20),
]


def extract_snippet(rel_path: str, anchor: str, count: int) -> Tuple[str, int, str]:
    path = ROOT / rel_path
    lines = path.read_text(encoding="utf-8").splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if anchor in line:
            start_idx = idx
            break
    if start_idx is None:
        raise ValueError(f"Anchor not found in {rel_path}: {anchor!r}")
    # 'execute' starts one line before print (try:), 'gate-brain' starts 2 lines before yield, 'boot' starts 2 lines before escape
    if rel_path == "tools/registry.py" and "Tool Execution" in anchor and start_idx > 0 and "try:" in lines[start_idx - 1]:
        start_idx -= 1
    elif rel_path == "core/brain.py" and 'yield perm["block_message"]' in anchor and start_idx >= 2:
        start_idx -= 2
    elif rel_path == "tools/boot_shell.py" and "escape = threading.Event()" in anchor and start_idx >= 2:
        start_idx -= 2
    chunk = lines[start_idx : start_idx + count]
    return rel_path, start_idx + 1, "\n".join(chunk)


def build_snippets() -> dict:
    out = {}
    for key, rel_path, anchor, count in SNIPPET_SPECS:
        file_rel, first_line, source = extract_snippet(rel_path, anchor, count)
        out[key] = [file_rel, first_line, source]
    return out


def verify_course_notes(snippets: dict) -> List[str]:
    """course.js 안의 모든 스니펫 키와 줄 번호 해설이 실제 스니펫 범위 안에 있는지 검사합니다."""
    errors: List[str] = []
    text = COURSE_JS.read_text(encoding="utf-8")
    # Match ["snippet-key", [ [line, "..."], ... ]]
    pattern = re.compile(r'\["([a-z0-9-]+)",\s*\[(.*?)\]\s*\]', re.DOTALL)
    for match in pattern.finditer(text):
        key, body = match.group(1), match.group(2)
        note_lines = [int(line) for line in re.findall(r"(?m)^\s*\[(\d+),\s*\"", body)]
        if not note_lines:
            continue
        if key not in snippets:
            errors.append(f"{key}: 등록되지 않은 코드 발췌입니다.")
            continue
        file_rel, first_line, source = snippets[key]
        last_line = first_line + len(source.splitlines()) - 1
        for ln in note_lines:
            if not (first_line <= ln <= last_line):
                errors.append(f"{key} ({file_rel}): 해설 줄 {ln}이 범위 [{first_line}..{last_line}] 밖입니다.")
        if note_lines != sorted(set(note_lines)):
            errors.append(f"{key} ({file_rel}): 해설 줄 번호가 중복되었거나 순서가 바뀌었습니다.")
    return errors


def verify_saved_snapshot(snippets: dict) -> List[str]:
    """브라우저가 읽는 기존 JS의 데이터와 현재 소스의 발췌를 비교합니다."""
    try:
        saved_text = SNIPPETS_JS.read_text(encoding="utf-8").split("\n", 1)[1].strip()
        if not saved_text.startswith("const snippets = ") or not saved_text.endswith(";"):
            raise ValueError
        saved = json.loads(saved_text.removeprefix("const snippets = ").removesuffix(";"))
        if not isinstance(saved, dict):
            raise ValueError
    except (OSError, UnicodeError, IndexError, ValueError):
        return ["snippets.js를 읽을 수 없거나 발췌 형식이 올바르지 않습니다."]
    errors = [
        f"{key}: 저장된 발췌 또는 시작 줄이 현재 소스와 다릅니다."
        for key, value in snippets.items()
        if saved.get(key) != value
    ]
    errors.extend(f"{key}: 현재 등록 목록에 없는 발췌가 저장되어 있습니다." for key in sorted(saved.keys() - snippets.keys()))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="piru-guide 스니펫 동기화 및 검증")
    parser.add_argument("--check", action="store_true", help="파일을 쓰지 않고 동기화 상태와 줄 번호만 검증")
    args = parser.parse_args()

    snippets = build_snippets()
    today = datetime.now().strftime("%Y-%m-%d")
    header = f"// {today} source snapshot (auto-synced by tools/sync_guide_snippets.py).\n"
    rendered = header + "const snippets = " + json.dumps(snippets, ensure_ascii=False, indent=2) + ";\n"

    if args.check:
        errors = verify_course_notes(snippets) + verify_saved_snapshot(snippets)
        if errors:
            for err in errors:
                print("[ERROR]", err)
            return 1
        print(f"[OK] 발췌 {len(snippets)}개가 현재 소스와 일치하고, 해설 줄 번호가 범위 안에 있습니다.")
        return 0

    SNIPPETS_JS.write_text(rendered, encoding="utf-8")
    print(f"[SYNCED] {len(snippets)}개 스니펫을 {SNIPPETS_JS.name}에 저장했습니다.")
    for key, (file_rel, first_line, source) in snippets.items():
        end_line = first_line + len(source.splitlines()) - 1
        print(f"  - {key:18s} {file_rel}:{first_line}-{end_line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
