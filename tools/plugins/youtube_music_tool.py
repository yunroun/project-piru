"""
tools/plugins/youtube_music_tool.py
[Phase 4-B] 스마트폰 유튜브 뮤직 원격 재생 및 미디어/진동 제어 플러그인 (`youtube_music_controller`)
- 연결된 스마트폰 노드(`android_phone`)에 Node RPC(`open_youtube_music`, `vibrate`)를 전송하여
  유튜브 뮤직 검색/재생 및 스마트폰 알림 진동을 원격 제어합니다.
"""

from typing import Dict, Any
from tools.base import BaseTool
from core.node_rpc import node_rpc


class YouTubeMusicControllerTool(BaseTool):
    @property
    def name(self) -> str:
        return "youtube_music_controller"

    @property
    def description(self) -> str:
        return (
            "연결된 스마트폰(android_phone)에서 유튜브 뮤직을 열거나 특정 곡/가수/플레이리스트를 검색·재생하고, "
            "스마트폰 진동 알림을 원격으로 실행합니다.\n"
            "- action='play', query='집중하기 좋은 피아노 음악': 스마트폰 유튜브 뮤직에서 해당 곡 검색/열기\n"
            "- action='home': 스마트폰 유튜브 뮤직 홈 열기\n"
            "- action='vibrate': 스마트폰 찾기/알림용 진동 울리기"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["play", "home", "vibrate"],
                    "description": "수행할 작업: 'play'(곡/가수 검색 열기), 'home'(유튜브 뮤직 홈), 'vibrate'(진동 울리기)"
                },
                "query": {
                    "type": "string",
                    "description": "action='play'일 때 재생/검색할 곡명, 가수명 또는 분위기 키워드"
                },
                "device_id": {
                    "type": "string",
                    "description": "대상 모바일 기기 ID (기본값: 'android_phone')"
                }
            },
            "required": ["action"]
        }

    async def execute(
        self,
        action: str = "play",
        query: str = "",
        device_id: str = "android_phone",
        **kwargs,
    ) -> Dict[str, Any]:
        target = (device_id or "android_phone").strip()
        act = (action or "play").lower().strip()

        if act == "vibrate":
            res = await node_rpc.call_device(target, "vibrate", {"pattern": [250, 100, 250, 100, 350]}, timeout=5.0)
            if res.get("status") == "ok":
                return {
                    "status": "success",
                    "device_id": target,
                    "message": f"스마트폰({target})에 진동 알림을 보냈습니다.",
                }
            return {
                "status": res.get("status", "offline"),
                "device_id": target,
                "message": res.get("message") or f"스마트폰({target})이 연결되어 있지 않아 진동을 보낼 수 없습니다.",
            }

        search_q = "" if act == "home" else (query or "").strip()
        res = await node_rpc.call_device(target, "open_youtube_music", {"query": search_q}, timeout=6.0)
        if res.get("status") == "ok":
            label = f"'{search_q}' 검색 화면" if search_q else "홈 화면"
            return {
                "status": "success",
                "device_id": target,
                "query": search_q,
                "result": res.get("result"),
                "message": f"스마트폰({target})에서 유튜브 뮤직 {label}을 열었습니다.",
            }

        return {
            "status": res.get("status", "offline"),
            "device_id": target,
            "message": res.get("message") or f"스마트폰({target})이 현재 허브에 연결되어 있지 않습니다. 폰에서 /mobile 앱을 먼저 열어 주세요.",
        }
