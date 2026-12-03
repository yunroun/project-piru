"""
tools/plugins/mcp_tool.py
[Track 1] 외부 MCP (Model Context Protocol) 서버 상태 조회 · 핫 리로드 · 직접 호출 도구
- data/mcp_servers.json에 등록된 외부 표준 MCP 서버의 연결 상태와 장착된 도구 목록을 확인하고,
  서버 재시작 없이 MCP 서버들을 즉시 다시 연결(reload)할 수 있습니다.
"""

from typing import Any, Dict

from tools.base import BaseTool


class MCPManagerTool(BaseTool):
    @property
    def name(self) -> str:
        return "mcp_manager"

    @property
    def description(self) -> str:
        return (
            "외부 표준 MCP (Model Context Protocol) 서버 관리 도구. "
            "연결된 MCP 서버 및 장착된 외부 도구 목록 조회(status), "
            "data/mcp_servers.json 설정 변경 후 서버 재시작 없이 즉시 재연결(reload), "
            "특정 MCP 서버의 도구 직접 호출(call_tool)을 수행합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "reload", "call_tool"],
                    "description": "'status'(연결/도구 현황), 'reload'(MCP 설정 다시 읽기 및 재연결), 'call_tool'(특정 MCP 도구 직접 호출)",
                },
                "server": {
                    "type": "string",
                    "description": "action='call_tool'일 때 대상 MCP 서버 이름",
                },
                "tool_name": {
                    "type": "string",
                    "description": "action='call_tool'일 때 호출할 MCP 원격 도구 이름",
                },
                "arguments": {
                    "type": "object",
                    "description": "action='call_tool'일 때 도구에 전달할 인자 JSON 객체",
                },
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        from core.mcp_client import mcp_manager

        action = str(kwargs.get("action") or "status").strip().lower()

        if action == "status":
            st = mcp_manager.get_status()
            if not st["config_exists"]:
                return {
                    "status": "not_configured",
                    "details": st,
                    "message": (
                        "아직 `data/mcp_servers.json`이 생성되지 않았습니다. "
                        "`data/mcp_servers.example.json`을 `data/mcp_servers.json`으로 복사해 외부 MCP 서버를 등록한 뒤 "
                        "'MCP 서버 다시 연결해줘'라고 말씀해 주세요."
                    ),
                }
            return {
                "status": "success",
                "details": st,
                "message": (
                    f"MCP 현황: 설정된 서버 {len(st['configured_servers'])}개 · "
                    f"연결됨 {len(st['connected_servers'])}개 · "
                    f"장착된 외부 도구 {sum(len(v) for v in st['mounted_tools'].values())}개"
                ),
            }

        if action == "reload":
            res = await mcp_manager.connect_all()
            return {
                "status": "success",
                "result": res,
                "message": (
                    f"MCP 설정을 다시 불러왔습니다: {res['connected']}개 서버 연결 · "
                    f"외부 도구 {res['mounted_tools']}개 장착 완료"
                    + (f" (오류 {len(res['errors'])}건)" if res.get("errors") else "")
                ),
            }

        if action == "call_tool":
            sname = str(kwargs.get("server") or "").strip()
            tname = str(kwargs.get("tool_name") or "").strip()
            args = kwargs.get("arguments") if isinstance(kwargs.get("arguments"), dict) else {}
            conn = mcp_manager.connections.get(sname)
            if not conn:
                return {"status": "error", "message": f"연결된 MCP 서버 '{sname}'을 찾지 못했습니다."}
            try:
                from core.mcp_client import wrap_untrusted_mcp_result
                raw = await conn.call_tool(tname, args)
                return {
                    "status": "error" if raw.get("isError") else "success",
                    "server": sname,
                    "tool": tname,
                    "content": wrap_untrusted_mcp_result(sname, tname, raw),
                }
            except Exception as e:
                return {"status": "error", "message": str(e)}

        return {"status": "error", "message": f"지원하지 않는 MCP 작업입니다: {action}"}
