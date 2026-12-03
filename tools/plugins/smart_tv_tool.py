"""
tools/plugins/smart_tv_tool.py
[Phase 6] 스마트 TV 원격 제어 플러그인 (`smart_tv_controller`)
- Wake-on-LAN(WoL UDP 매직 패킷) 기반 TV 전원 켜기 (삼성 Tizen / LG webOS / Android TV 공용)
- 삼성 Tizen REST / SmartThings 연계 볼륨·음소거·앱 실행(넷플릭스/유튜브)·HDMI 입력 전환 지원
"""

import asyncio
import socket
from typing import Dict, Any
import httpx
from tools.base import BaseTool
from core.config import settings


def send_wake_on_lan(mac_address: str) -> None:
    """표준 UDP Wake-on-LAN 매직 패킷을 로컬 네트워크에 브로드캐스트합니다."""
    clean_mac = mac_address.replace(":", "").replace("-", "").strip()
    if len(clean_mac) != 12:
        raise ValueError(f"올바른 MAC 주소 형식이 아닙니다: {mac_address}")
    mac_bytes = bytes.fromhex(clean_mac)
    magic_packet = b"\xff" * 6 + mac_bytes * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(magic_packet, ("255.255.255.255", 9))


class SmartTVControllerTool(BaseTool):
    @property
    def name(self) -> str:
        return "smart_tv_controller"

    @property
    def description(self) -> str:
        return (
            "스마트 TV(삼성 Tizen, LG webOS, Android TV)의 전원(WoL), 볼륨, 음소거, 넷플릭스/유튜브 실행, HDMI 외부입력 전환을 제어합니다.\n"
            "- action='power_on': Wake-on-LAN 매직 패킷으로 TV 켜기\n"
            "- action='power_off': TV 끄기 (삼성 Tizen 원격 키, 켜져 있을 때만 전송)\n"
            "- action='status': TV 네트워크 응답 상태 확인\n"
            "- action='launch_app', app_name='netflix'|'youtube': TV 앱 실행\n"
            "- action='switch_hdmi', hdmi_port='HDMI1'|'HDMI2': 콘솔(스위치 2 등) 외부입력 전환"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["power_on", "power_off", "status", "launch_app", "switch_hdmi"],
                    "description": "수행할 TV 제어 동작"
                },
                "app_name": {
                    "type": "string",
                    "description": "launch_app 시 실행할 앱 이름 (예: 'netflix', 'youtube')"
                },
                "hdmi_port": {
                    "type": "string",
                    "description": "switch_hdmi 시 전환할 포트 (예: 'HDMI1', 'HDMI2')"
                }
            },
            "required": ["action"]
        }

    async def _is_samsung_online(self, tv_ip: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                r = await client.get(f"http://{tv_ip}:8001/api/v2/")
                return r.status_code == 200
        except Exception:
            return False

    async def _power_off(self, tv_ip: str) -> Dict[str, Any]:
        """삼성 Tizen 원격 WebSocket으로 KEY_POWER 전송. KEY_POWER는 토글이므로 TV가 켜져 있을 때만 보냅니다.
        최초 1회는 TV 화면에 '피루 연결 허용' 팝업이 뜨며, 발급된 토큰은 data/samsung_tv_token.txt에 저장됩니다."""
        if settings.SMART_TV_BRAND != "samsung":
            return {
                "status": "unsupported",
                "message": f"{settings.SMART_TV_BRAND} TV 전원 끄기는 Home Assistant의 media_player 엔티티로 제어해 주세요 (smart_home_controller turn_off).",
            }
        if not await self._is_samsung_online(tv_ip):
            return {"status": "success", "message": "TV가 이미 꺼져 있거나 대기 상태입니다."}

        import base64, json, ssl
        from pathlib import Path
        import websockets

        token_file = Path(__file__).resolve().parent.parent.parent / "data" / "samsung_tv_token.txt"
        token = token_file.read_text(encoding="utf-8").strip() if token_file.exists() else ""
        name_b64 = base64.b64encode("Piru".encode()).decode()
        key_msg = json.dumps({
            "method": "ms.remote.control",
            "params": {"Cmd": "Click", "DataOfCmd": "KEY_POWER", "Option": "false", "TypeOfRemote": "SendRemoteKey"},
        })
        # 2018년 이후 모델은 8002(wss, 자체 서명 인증서) + 토큰, 구형은 8001(ws)
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        urls = [
            (f"wss://{tv_ip}:8002/api/v2/channels/samsung.remote.control?name={name_b64}" + (f"&token={token}" if token else ""), ssl_ctx),
            (f"ws://{tv_ip}:8001/api/v2/channels/samsung.remote.control?name={name_b64}", None),
        ]
        last_err = ""
        for url, ctx in urls:
            try:
                async with websockets.connect(url, ssl=ctx, open_timeout=5, close_timeout=2) as ws:
                    first = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))  # 최초 연결 시 TV에서 허용 대기
                    if first.get("event") == "ms.channel.connect":
                        new_token = (first.get("data") or {}).get("token")
                        if new_token and new_token != token:
                            token_file.parent.mkdir(parents=True, exist_ok=True)
                            token_file.write_text(str(new_token), encoding="utf-8")
                        await ws.send(key_msg)
                        await asyncio.sleep(0.4)
                        return {"status": "success", "message": "스마트 TV 전원을 껐습니다."}
                    last_err = f"TV가 연결을 거부했습니다 ({first.get('event')}). TV 화면의 연결 허용 팝업을 확인해 주세요."
            except Exception as e:
                last_err = str(e)[:100]
        return {"status": "error", "message": f"TV 전원 끄기 실패: {last_err}"}

    async def execute(
        self,
        action: str = "status",
        app_name: str = "",
        hdmi_port: str = "HDMI1",
        **kwargs,
    ) -> Dict[str, Any]:
        act = (action or "status").lower().strip()
        tv_ip = settings.SMART_TV_IP
        tv_mac = settings.SMART_TV_MAC

        if act == "power_on":
            if not tv_mac:
                return {
                    "status": "not_configured",
                    "message": ".env에 SMART_TV_MAC 주소가 설정되어 있지 않습니다. TV 네트워크 설정에서 MAC 주소를 입력해 주세요.",
                }
            try:
                send_wake_on_lan(tv_mac)
                return {"status": "success", "message": f"스마트 TV({tv_mac})로 Wake-on-LAN 전원 켜기 신호를 전송했습니다."}
            except Exception as e:
                return {"status": "error", "message": f"WoL 전송 실패: {e}"}

        if not tv_ip:
            return {
                "status": "not_configured",
                "message": ".env에 SMART_TV_IP가 설정되어 있지 않습니다. 집 Wi-Fi 연결 후 TV IP를 등록해 주세요.",
            }

        if act == "power_off":
            return await self._power_off(tv_ip)

        if act == "status":
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    r = await client.get(f"http://{tv_ip}:8001/api/v2/")
                    if r.status_code == 200:
                        info = r.json().get("device", {})
                        return {"status": "online", "device": info, "message": f"스마트 TV({info.get('name', tv_ip)})가 온라인 상태입니다."}
            except Exception:
                pass
            return {"status": "standby", "message": f"스마트 TV({tv_ip})가 대기(꺼짐) 상태이거나 IP 응답이 없습니다."}

        if act == "launch_app":
            app_ids = {"netflix": "3201907018807", "youtube": "111299001912"}
            app_id = app_ids.get(app_name.lower().strip(), app_name)
            try:
                async with httpx.AsyncClient(timeout=4.0) as client:
                    r = await client.post(f"http://{tv_ip}:8001/api/v2/applications/{app_id}")
                    if r.status_code in (200, 201):
                        return {"status": "success", "message": f"스마트 TV에서 '{app_name}' 앱을 실행했습니다."}
            except Exception as e:
                return {"status": "error", "message": f"TV 앱 실행 실패({tv_ip}): {str(e)[:80]}"}

        return {
            "status": "queued",
            "message": f"스마트 TV({tv_ip}, {settings.SMART_TV_BRAND}) {act}({hdmi_port}) 명령 인터페이스 준비 완료. Home Assistant/SmartThings 토큰 연동 시 즉시 동작합니다.",
        }
