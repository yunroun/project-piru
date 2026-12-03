"""
tools/plugins/teleport_tool.py
[Track 1] PC → 스마트폰 텔레포트 도구 (device_teleport)
- "방금 복사한 거 폰으로 보내줘", "이 링크 폰으로 보내줘", "바탕화면 보고서.pdf 폰으로 보내줘"
- 폰 → PC 방향은 모바일 앱의 📤 버튼 / 안드로이드 '공유 → 피루'로 동작하며 PC 클립보드·다운로드 폴더로 들어옵니다.
"""

from typing import Any, Dict

from core.teleport import teleport_hub, PC_INBOX_DIR
from tools.base import BaseTool


class TeleportTool(BaseTool):
    @property
    def name(self) -> str:
        return "device_teleport"

    @property
    def description(self) -> str:
        return (
            "PC에서 스마트폰으로 텍스트·링크·PC 클립보드 내용·파일(50MB 이하)을 즉시 보냅니다. "
            "폰 앱이 닫혀 있으면 푸시 알림으로 알리고 앱을 열 때 받아집니다. "
            "'복사한 거 폰으로 보내줘'는 use_clipboard=true, 파일은 file_path(절대 경로)를 사용하십시오. "
            "status는 폰이 아직 받지 않은 항목 수와 폰→PC 수신 폴더를 알려줍니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["send_to_phone", "status"]},
                "text": {"type": "string", "description": "보낼 텍스트 또는 링크"},
                "use_clipboard": {"type": "boolean", "description": "true면 현재 PC 클립보드 내용을 보냄"},
                "file_path": {"type": "string", "description": "보낼 파일의 절대 경로 (예: C:\\Users\\...\\Desktop\\보고서.pdf)"},
            },
            "required": ["action"],
        }

    async def execute(self, action: str, text: str = "", use_clipboard: bool = False, file_path: str = "", **kw) -> Dict[str, Any]:
        if action == "status":
            pending = teleport_hub.pending_for_phone()
            return {
                "status": "success",
                "pending_to_phone": len(pending),
                "phone_to_pc_folder": str(PC_INBOX_DIR),
                "message": f"폰이 아직 받지 않은 항목 {len(pending)}건. 폰에서 보낸 파일은 '{PC_INBOX_DIR}'에, 텍스트는 PC 클립보드에 들어옵니다.",
            }
        if action != "send_to_phone":
            return {"status": "error", "message": f"지원하지 않는 action: {action}"}
        try:
            if file_path:
                res = await teleport_hub.send_file_to_phone(file_path)
                what = "파일"
            else:
                if use_clipboard or not text:
                    from core.clipboard_watcher import read_win32_clipboard
                    text = read_win32_clipboard() or ""
                    if not text.strip():
                        return {"status": "error", "message": "PC 클립보드에 텍스트가 없습니다. (이미지·파일 복사는 file_path로 보내 주세요)"}
                res = await teleport_hub.send_text_to_phone(text)
                what = "링크" if res["kind"] == "url" else "텍스트"
        except PermissionError as e:
            return {"status": "blocked", "message": str(e)}
        except ValueError as e:
            return {"status": "error", "message": str(e)}

        if res["delivered_live"]:
            how = "폰 앱 화면으로 바로 전달했습니다"
        elif res["push_sent"]:
            how = "폰에 푸시 알림을 보냈습니다 (알림을 탭하면 받기)"
        else:
            how = "폰 앱이 꺼져 있어 대기열에 넣었습니다 (24시간 안에 피루 모바일 앱을 열면 받아집니다)"
        return {"status": "success", "message": f"{what}를 폰으로 보냈습니다 — {how}.", **res}
