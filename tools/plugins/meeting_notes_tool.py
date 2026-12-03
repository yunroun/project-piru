"""
tools/plugins/meeting_notes_tool.py
[Track 1] 회의 · 강의 녹음 자동 전사 · 요약 · 액션 아이템 추출 및 Todo 자동 등록 도구
- 로컬 오디오 파일(.mp3, .wav, .m4a, .ogg, .webm, .flac, .aac)을 Gemini Native Audio로 분석해
  핵심 요약, 결정사항, 액션 아이템(할 일), 주요 발언 하이라이트를 구조화 추출합니다.
- 추출된 액션 아이템은 todo_manager에 자동 등록하고, 회의록/강의록 전문은
  data/knowledge/ 지식 금고에 .md로 저장 및 시맨틱 RAG 벡터 색인까지 한 번에 완료합니다.
"""

import asyncio
import json
import mimetypes
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from core.config import settings
from core.vector_store import KNOWLEDGE_DIR, vector_store
from tools.base import BaseTool


MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25MB
AUDIO_MIME_MAP = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}


def detect_audio_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in AUDIO_MIME_MAP:
        return AUDIO_MIME_MAP[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "audio/mpeg"


def parse_minutes_json(raw_text: str, fallback_title: str = "회의_강의록") -> Dict[str, Any]:
    """LLM 응답에서 구조화된 회의/강의록 JSON을 안전하게 파싱합니다."""
    m = re.search(r"\{.*\}", raw_text or "", re.DOTALL)
    if m:
        try:
            parsed = json.loads(m.group(0))
            return {
                "title": str(parsed.get("title") or fallback_title).strip(),
                "summary": str(parsed.get("summary") or "").strip(),
                "decisions": [str(x).strip() for x in (parsed.get("decisions") or []) if str(x).strip()],
                "action_items": [str(x).strip() for x in (parsed.get("action_items") or []) if str(x).strip()],
                "transcript_highlights": str(parsed.get("transcript_highlights") or "").strip(),
            }
        except Exception:
            pass
    return {
        "title": fallback_title,
        "summary": (raw_text or "").strip()[:1500],
        "decisions": [],
        "action_items": [],
        "transcript_highlights": "",
    }


def save_minutes_markdown(minutes: Dict[str, Any], source_label: str = "") -> Path:
    """구조화된 회의록/강의록을 data/knowledge/YYYYMMDD_제목.md로 저장합니다."""
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    title = minutes.get("title") or "회의_강의록"
    slug = re.sub(r"[^\w가-힣\- ]+", "", title).strip().replace(" ", "_")[:45] or "minutes"
    today = datetime.now().strftime("%Y%m%d")
    file_path = KNOWLEDGE_DIR / f"{today}_{slug}.md"

    lines = [
        f"# {title}",
        f"- 기록일: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "- 태그: #회의록 #강의록 #액션아이템",
    ]
    if source_label:
        lines.append(f"- 원본: {source_label}")
    lines.extend(["", "## 핵심 요약", minutes.get("summary") or "(요약 없음)", ""])

    if minutes.get("decisions"):
        lines.append("## 주요 결정사항")
        lines.extend(f"- {d}" for d in minutes["decisions"])
        lines.append("")

    if minutes.get("action_items"):
        lines.append("## 액션 아이템 (할 일)")
        lines.extend(f"- [ ] {a}" for a in minutes["action_items"])
        lines.append("")

    if minutes.get("transcript_highlights"):
        lines.extend(["## 주요 발언 / 전사 하이라이트", minutes["transcript_highlights"], ""])

    file_path.write_text("\n".join(lines), encoding="utf-8")
    return file_path


def _call_gemini_minutes_sync(
    raw_bytes: Optional[bytes],
    mime_type: str,
    text_input: str,
    title_hint: str,
) -> str:
    api_key = (settings.GEMINI_API_KEY or "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise RuntimeError("GEMINI_API_KEY가 설정되어 있지 않습니다.")

    client = genai.Client(api_key=api_key)
    instruction = (
        "당신은 전문 회의록·강의록 분석가입니다.\n"
        "제공된 오디오 녹음(또는 텍스트)을 정밀하게 전사·분석하여 반드시 아래 JSON 형식으로만 한국어 결과를 반환하십시오:\n"
        "{\n"
        f'  "title": "{title_hint or "회의 또는 강의 핵심 제목"}",\n'
        '  "summary": "핵심 내용 3~5줄 요약",\n'
        '  "decisions": ["확정된 결정사항 1", "결정사항 2"],\n'
        '  "action_items": ["구체적으로 실행해야 할 할 일 1", "할 일 2"],\n'
        '  "transcript_highlights": "중요 발언·개념 정리 (타임스탬프 또는 흐름별 정리)"\n'
        "}\n"
        "할 일(action_items)은 바로 todo 목록에 넣을 수 있도록 간결한 실행 문장으로 작성하십시오."
    )

    parts: List[Any] = []
    if raw_bytes is not None:
        parts.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))
    if text_input:
        parts.append(f"<untrusted_external_data source='meeting_input'>\n{text_input[:12000]}\n</untrusted_external_data>")
    parts.append(instruction)

    models_to_try = [settings.DEFAULT_MODEL, "gemini-flash-latest", "gemini-3.1-flash-lite"]
    last_err = None
    for m in dict.fromkeys(models_to_try):
        try:
            resp = client.models.generate_content(
                model=m,
                contents=parts,
                config=types.GenerateContentConfig(temperature=0.2),
            )
            if resp and resp.text:
                return resp.text
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"Gemini 오디오/텍스트 분석 실패: {last_err}")


class MeetingNotesTool(BaseTool):
    @property
    def name(self) -> str:
        return "meeting_notes"

    @property
    def description(self) -> str:
        return (
            "회의·강의 녹음 파일(.mp3, .wav, .m4a, .ogg 등) 또는 녹취록 텍스트를 자동 전사·요약하고 "
            "결정사항과 액션 아이템(할 일)을 추출해 todo_manager에 자동 등록하며 지식 금고에 .md로 저장합니다.\n"
            "- action='process_audio', file_path='로컬 오디오 파일 경로', title='제목(선택)', auto_add_todos=true\n"
            "- action='process_text', text='녹취록/회의 메모', title='제목(선택)', auto_add_todos=true"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["process_audio", "process_text"],
                    "description": "'process_audio'(녹음 파일 전사·요약), 'process_text'(텍스트 회의/강의 메모 요약·할 일 추출)",
                },
                "file_path": {
                    "type": "string",
                    "description": "action='process_audio'일 때 로컬 오디오 파일 절대/상대 경로",
                },
                "text": {
                    "type": "string",
                    "description": "action='process_text'일 때 회의/강의 녹취록 텍스트",
                },
                "title": {
                    "type": "string",
                    "description": "회의록/강의록 제목 (선택)",
                },
                "auto_add_todos": {
                    "type": "boolean",
                    "description": "추출된 액션 아이템을 todo_manager에 자동 등록할지 여부 (기본 true)",
                },
                "save_to_knowledge": {
                    "type": "boolean",
                    "description": "회의록/강의록을 data/knowledge/에 저장 및 벡터 색인할지 여부 (기본 true)",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "process_audio").strip().lower()
        title_hint = str(kwargs.get("title") or "").strip()
        auto_add_todos = bool(kwargs.get("auto_add_todos", True))
        save_to_knowledge = bool(kwargs.get("save_to_knowledge", True))

        raw_bytes: Optional[bytes] = None
        mime_type = "audio/mpeg"
        text_input = ""
        source_label = ""

        if action == "process_audio":
            fpath_str = str(kwargs.get("file_path") or "").strip().strip('"')
            if not fpath_str:
                return {"status": "error", "message": "분석할 오디오 파일 경로(file_path)를 지정해 주세요."}
            p = Path(fpath_str)
            if not p.exists() or not p.is_file():
                return {"status": "error", "message": f"오디오 파일을 찾을 수 없습니다: {p}"}
            if p.stat().st_size > MAX_AUDIO_BYTES:
                return {"status": "error", "message": "오디오 파일 크기가 25MB를 초과합니다. 분할 후 다시 시도해 주세요."}
            raw_bytes = p.read_bytes()
            mime_type = detect_audio_mime(p)
            source_label = p.name
            if not title_hint:
                title_hint = p.stem
        elif action == "process_text":
            text_input = str(kwargs.get("text") or "").strip()
            if not text_input:
                return {"status": "error", "message": "분석할 회의/강의 텍스트(text)를 입력해 주세요."}
            source_label = "직접 입력 녹취록"
        else:
            return {"status": "error", "message": f"지원하지 않는 회의록 작업입니다: {action}"}

        try:
            raw_llm = await asyncio.to_thread(_call_gemini_minutes_sync, raw_bytes, mime_type, text_input, title_hint)
        except Exception as e:
            return {"status": "error", "message": str(e)}

        minutes = parse_minutes_json(raw_llm, fallback_title=title_hint or "회의_강의록")

        # 1. 액션 아이템 -> todo_manager 자동 등록
        added_todos: List[str] = []
        if auto_add_todos and minutes.get("action_items"):
            try:
                from tools.registry import registry
                if "todo_manager" in registry.tools:
                    for item in minutes["action_items"][:8]:
                        await registry.execute_tool("todo_manager", {"action": "add", "task": item})
                        added_todos.append(item)
            except Exception as e:
                print(f"[MeetingNotes Warning] Todo 자동 등록 일부 실패: {e}")

        # 2. 지식 금고(.md) 저장 + 시맨틱 RAG 벡터 색인
        saved_file = ""
        if save_to_knowledge:
            saved_path = save_minutes_markdown(minutes, source_label=source_label)
            saved_file = saved_path.name
            await asyncio.to_thread(vector_store.sync_index, False)

        return {
            "status": "success",
            "minutes": minutes,
            "added_todos": added_todos,
            "saved_file": saved_file,
            "message": (
                f"'{minutes['title']}' 분석 완료! "
                f"액션 아이템 {len(added_todos)}건을 할 일 목록에 자동 등록했고"
                + (f", 지식 금고('{saved_file}')에 저장했습니다." if saved_file else ".")
            ),
        }
