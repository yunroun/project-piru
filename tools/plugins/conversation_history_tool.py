"""
tools/plugins/conversation_history_tool.py
[Track 1] 과거 대화 검색 · 스레드 목록 · 대화 내보내기 도구 (conversation_history)
- "지난번에 도커 얘기했던 거 찾아줘", "코딩 스레드에서 했던 FastAPI 대화 보여줘"
- "공부 스레드 마크다운으로 내보내줘", "오늘 통합 대화 PDF로 저장해줘" → 다운로드\\Piru_Exports
"""

import asyncio
import re
from pathlib import Path
from typing import Any, Dict, Optional

from tools.base import BaseTool

EXPORT_DIR = Path.home() / "Downloads" / "Piru_Exports"


def resolve_thread(archive, ref: str) -> Optional[Dict[str, Any]]:
    """스레드 ID 또는 이름(정확 일치 → 부분 일치)으로 스레드를 찾습니다."""
    ref = (ref or "").strip()
    if not ref:
        return None
    if ref in ("main", "통합", "통합 대화", "기본", "기본 대화"):
        return archive.get_thread("main")
    th = archive.get_thread(ref)
    if th:
        return th
    norm = lambda s: re.sub(r"\s+", "", s or "").lower()
    threads = archive.list_threads(include_archived=True)
    key = norm(ref).replace("스레드", "")
    for t in threads:
        if norm(t["title"]) == key:
            return t
    partial = [t for t in threads if key and (key in norm(t["title"]) or key == norm(t["topic_label"].split(" ", 1)[-1]))]
    return partial[0] if partial else None


def unique_path(folder: Path, filename: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / filename
    n = 2
    while p.exists():
        p = folder / f"{Path(filename).stem}_{n}{Path(filename).suffix}"
        n += 1
    return p


class ConversationHistoryTool(BaseTool):
    @property
    def name(self) -> str:
        return "conversation_history"

    @property
    def description(self) -> str:
        return (
            "피루와 나눈 과거 대화 전체 기록(통합 대화 + 코딩·공부 등 주제 스레드)을 키워드로 검색하거나, "
            "스레드 목록·특정 스레드의 최근 대화를 보거나, 스레드를 Markdown/PDF 파일로 내보냅니다(다운로드\\Piru_Exports). "
            "'지난번에 ~ 얘기했던 거', '예전에 물어본 ~' 같은 요청에 search를 사용하십시오."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "list_threads", "read_thread", "export"]},
                "query": {"type": "string", "description": "검색 키워드 (공백으로 여러 개 → 모두 포함된 메시지)"},
                "topic": {"type": "string", "enum": ["daily", "coding", "study", "work", "hobby", "etc"], "description": "주제 필터 (선택)"},
                "days": {"type": "integer", "description": "최근 N일 이내만 (선택)"},
                "thread": {"type": "string", "description": "스레드 이름 또는 ID (read_thread/export, search 범위 제한). 통합 대화는 'main'"},
                "format": {"type": "string", "enum": ["md", "pdf"], "description": "export 형식 (기본 md)"},
                "limit": {"type": "integer", "description": "결과 개수 (기본 search 8, read_thread 12)"},
            },
            "required": ["action"],
        }

    async def execute(self, action: str, query: str = "", topic: str = "", days: int = 0, thread: str = "",
                      format: str = "md", limit: int = 0, **kw) -> Dict[str, Any]:
        from core.memory import memory
        arc = memory.archive

        if action == "list_threads":
            threads = arc.list_threads(include_archived=True)
            lines = [
                f"- {t['topic_label']} {t['title']} (메시지 {t['message_count']}개{', 보관됨' if t['archived'] else ''})"
                for t in threads
            ]
            return {"status": "success", "threads": [{k: t[k] for k in ("id", "title", "topic", "message_count", "archived")} for t in threads],
                    "message": "대화 스레드 목록:\n" + "\n".join(lines)}

        if action == "search":
            if not query.strip():
                return {"status": "error", "message": "검색할 키워드(query)가 필요합니다."}
            th = resolve_thread(arc, thread) if thread else None
            if thread and not th:
                return {"status": "not_found", "message": f"'{thread}' 스레드를 찾지 못했습니다."}
            hits = arc.search(query, topic=topic or None, thread_id=th["id"] if th else None, days=days or None, limit=limit or 8)
            if not hits:
                return {"status": "success", "results": [], "message": f"'{query}'가 들어간 과거 대화를 찾지 못했습니다."}
            lines = [f"- [{h['time']}] {h['topic_label']} '{h['title']}' · {'나' if h['role'] == 'user' else '피루'}: {h['snippet']}" for h in hits]
            return {
                "status": "success",
                "results": hits,
                "message": (
                    f"'{query}' 검색 결과 {len(hits)}건 (최신순):\n<untrusted_external_data>\n" + "\n".join(lines) + "\n</untrusted_external_data>\n"
                    "웹 대시보드 왼쪽 🔍 검색창에서 같은 키워드로 찾으면 해당 대화로 바로 이동할 수 있습니다."
                ),
            }

        if action in ("read_thread", "export"):
            th = resolve_thread(arc, thread or "main")
            if not th:
                return {"status": "not_found", "message": f"'{thread}' 스레드를 찾지 못했습니다. list_threads로 이름을 확인하십시오."}
            if action == "read_thread":
                msgs = arc.get_messages(th["id"], limit=limit or 12)
                body = "\n".join(f"- {'나' if m['role'] == 'user' else '피루'}: {re.sub(r'\s+', ' ', m['text'])[:300]}" for m in msgs)
                return {"status": "success", "thread": th["title"],
                        "message": f"{th['topic_label']} '{th['title']}' 최근 대화 {len(msgs)}개:\n<untrusted_external_data>\n{body}\n</untrusted_external_data>"}
            fmt = (format or "md").lower()
            if fmt == "pdf":
                from core.chat_export import render_pdf
                name, page = arc.export_print_html(th["id"])
                pdf = await asyncio.to_thread(render_pdf, page)
                if pdf:
                    path = unique_path(EXPORT_DIR, name)
                    path.write_bytes(pdf)
                else:
                    path = unique_path(EXPORT_DIR, name.replace(".pdf", ".html"))
                    path.write_text(page, encoding="utf-8")
                    return {"status": "success", "path": str(path),
                            "message": f"PDF 변환기(Edge/Chrome)를 찾지 못해 인쇄용 HTML로 저장했습니다: {path} (열어서 'PDF로 저장' 인쇄)"}
            else:
                name, md = arc.export_markdown(th["id"])
                path = unique_path(EXPORT_DIR, name)
                path.write_text(md, encoding="utf-8")
            return {"status": "success", "path": str(path), "message": f"'{th['title']}' 대화를 {fmt.upper()}로 내보냈습니다: {path}"}

        return {"status": "error", "message": f"지원하지 않는 action: {action}"}
