"""
tools/plugins/plugin_manager_tool.py
피루(Piru) 도구 플러그인 핫 리로드 & 자동 스캐폴더 관리 도구입니다.
- 서버 재시작 없이 `tools/plugins/*.py` 플러그인을 즉시 핫 리로드합니다.
- *"새 도구 뼈대 만들어줘"* 요청으로 `BaseTool` 표준 템플릿을 생성하고 바로 장착합니다.
"""

from typing import Any, Dict, List, Optional

from tools.base import BaseTool
from core.plugin_scaffolder import scaffold_plugin, remove_scaffolded_plugin


class PluginManagerTool(BaseTool):
    @property
    def name(self) -> str:
        return "plugin_manager"

    @property
    def description(self) -> str:
        return (
            "피루 도구 플러그인 핫 리로드 및 자동 스캐폴더 도구입니다. "
            "장착된 플러그인 목록·오류 조회(status), 서버 재시작 없이 즉시 플러그인 다시 불러오기(reload), "
            "새 BaseTool 플러그인 뼈대 자동 생성 및 즉시 장착(scaffold), "
            "스캐폴딩으로 만든 테스트 플러그인 삭제(remove_scaffold)를 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "reload", "scaffold", "remove_scaffold"],
                    "description": "status(플러그인 현황), reload(즉시 핫 리로드), scaffold(새 도구 뼈대 생성), remove_scaffold(스캐폴딩 플러그인 삭제)",
                },
                "tool_name": {
                    "type": "string",
                    "description": "scaffold 또는 remove_scaffold 대상 영문 snake_case 도구 이름 (예: 'exchange_rate', 'book_tracker')",
                },
                "description": {
                    "type": "string",
                    "description": "새 도구가 수행할 기능 설명 (scaffold 시 사용)",
                },
                "keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "대화에서 이 도구를 호출할 한국어/영어 트리거 키워드 목록 (선택)",
                },
                "actions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "도구가 지원할 action 이름 목록 (예: ['check', 'add', 'list'], 선택)",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "기존 스캐폴딩 파일 덮어쓰기 여부 (기본 false)",
                },
            },
            "required": ["action"],
        }

    async def execute(
        self,
        action: str = "status",
        tool_name: str = "",
        description: str = "",
        keywords: Optional[List[str]] = None,
        actions: Optional[List[str]] = None,
        overwrite: bool = False,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        from tools.registry import registry

        if action == "status":
            st = registry.get_plugin_status()
            err_cnt = len(st["load_errors"])
            return {
                "status": "success",
                **st,
                "message": (
                    f"현재 총 {st['total_tools']}개 도구가 장착되어 있습니다 "
                    f"(로컬 플러그인 {st['local_plugin_files']}개 파일 / {st['local_tool_count']}개 도구, "
                    f"외부·MCP 도구 {len(st['dynamic_external_tools'])}개, 로드 오류 {err_cnt}건)."
                ),
            }

        if action == "reload":
            res = registry.reload_plugins(force=True)
            return {
                "status": "success",
                **res,
                "message": (
                    f"플러그인 핫 리로드 완료 — 총 {res['total_tools']}개 도구 활성 "
                    f"(추가 {len(res['added'])}건, 갱신 {len(res['reloaded'])}건, "
                    f"해제 {len(res['removed'])}건, 오류 {len(res['errors'])}건)."
                ),
            }

        if action == "scaffold":
            if not (tool_name or "").strip():
                return {
                    "status": "error",
                    "message": "생성할 도구의 영문 이름(tool_name, 예: 'exchange_rate')을 알려주세요.",
                }
            try:
                return scaffold_plugin(
                    tool_name=tool_name,
                    description=description,
                    keywords=keywords,
                    actions=actions,
                    overwrite=bool(overwrite),
                )
            except Exception as e:
                return {"status": "error", "message": f"도구 뼈대 생성 실패: {e}"}

        if action == "remove_scaffold":
            if not (tool_name or "").strip():
                return {"status": "error", "message": "삭제할 스캐폴딩 도구의 이름(tool_name)을 알려주세요."}
            try:
                return remove_scaffolded_plugin(tool_name=tool_name)
            except Exception as e:
                return {"status": "error", "message": f"플러그인 삭제 실패: {e}"}

        return {"status": "error", "message": f"지원하지 않는 action입니다: {action}"}
