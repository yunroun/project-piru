"""
tools/plugins/clipboard_tool.py
[Track 1] 클립보드 히스토리 조회 & 스마트 변형기 도구
- 방금 복사한 텍스트·코드·링크(get_latest), 최근 복사 히스토리 목록(list_history),
  특정 번호 항목 꺼내기(get_item), 변형 결과를 클립보드에 다시 복사하기(set_clipboard)를 지원합니다.
- 클립보드 원문은 <untrusted_external_data>로 격리하여 반환합니다.
"""

from typing import Any, Dict

from core.clipboard_watcher import clipboard_watcher, write_win32_clipboard
from tools.base import BaseTool


class ClipboardManagerTool(BaseTool):
    @property
    def name(self) -> str:
        return "clipboard_manager"

    @property
    def description(self) -> str:
        return (
            "Windows 클립보드 히스토리 조회 및 스마트 변형 지원 도구. "
            "방금 복사한 텍스트/코드/링크 가져오기(get_latest), 최근 복사 내역 목록(list_history), "
            "특정 번호의 과거 복사 내용 꺼내기(get_item), 변형·번역·정리한 결과를 클립보드에 바로 복사(set_clipboard)합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get_latest", "list_history", "get_item", "set_clipboard"],
                    "description": "'get_latest'(방금 복사한 내용), 'list_history'(최근 복사 목록), 'get_item'(N번째 과거 복사 내용), 'set_clipboard'(클립보드에 텍스트 복사)",
                },
                "index": {
                    "type": "integer",
                    "description": "action='get_item'일 때 가져올 번호 (1=가장 최근, 2=그 직전...)",
                },
                "limit": {
                    "type": "integer",
                    "description": "action='list_history'일 때 표시할 개수 (기본 10)",
                },
                "text": {
                    "type": "string",
                    "description": "action='set_clipboard'일 때 Windows 클립보드에 복사할 텍스트",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "get_latest").strip().lower()

        if action == "get_latest":
            item = clipboard_watcher.get_latest()
            if not item:
                return {"status": "empty", "message": "현재 클립보드에 저장된 텍스트가 없거나 민감정보로 필터링되었습니다."}
            return {
                "status": "success",
                "timestamp": item["timestamp"],
                "kind": item["kind"],
                "length": item["length"],
                "content": f"<untrusted_external_data source='clipboard'>\n{item['text'][:4000]}\n</untrusted_external_data>",
            }

        if action == "list_history":
            limit = max(1, min(int(kwargs.get("limit") or 10), 30))
            items = clipboard_watcher.list_history(limit=limit)
            if not items:
                return {"status": "empty", "items": [], "message": "아직 기록된 클립보드 히스토리가 없습니다."}
            return {
                "status": "success",
                "count": len(items),
                "items": items,
            }

        if action == "get_item":
            idx = max(1, int(kwargs.get("index") or 1))
            item = clipboard_watcher.get_item(idx)
            if not item:
                return {"status": "not_found", "message": f"클립보드 히스토리 {idx}번 항목을 찾지 못했습니다."}
            return {
                "status": "success",
                "index": idx,
                "timestamp": item["timestamp"],
                "kind": item["kind"],
                "content": f"<untrusted_external_data source='clipboard'>\n{item['text'][:4000]}\n</untrusted_external_data>",
            }

        if action == "set_clipboard":
            text = str(kwargs.get("text") or "")
            if not text:
                return {"status": "error", "message": "클립보드에 복사할 텍스트(text)가 비어 있습니다."}
            ok = write_win32_clipboard(text)
            if ok:
                return {
                    "status": "success",
                    "length": len(text),
                    "message": f"결과 텍스트({len(text)}자)를 Windows 클립보드에 복사했습니다. 바로 Ctrl+V로 붙여넣으실 수 있습니다.",
                }
            return {"status": "error", "message": "Windows 클립보드 쓰기에 실패했습니다."}

        return {"status": "error", "message": f"지원하지 않는 클립보드 작업입니다: {action}"}
