"""
tools/plugins/smart_home_tool.py
[Phase 6] 스마트홈(IoT) 제어 플러그인 (`smart_home_controller`)
- Home Assistant REST API(1순위) 및 Samsung SmartThings REST API(2순위) 표준 연동
- 조명·에어컨·로봇청소기·스마트 플러그(스위치 2 독 전원 등) 제어 및 상태 조회 지원
"""

import re
from typing import Dict, Any, List, Optional, Tuple
import httpx
from tools.base import BaseTool
from core.config import settings


ALL_LIGHTS_ALIASES = ("모든조명", "전체조명", "조명전부", "조명다", "집조명", "모든불", "불전부", "alllights", "all_lights")
ST_DEVICE_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).lower()


def is_all_lights_alias(name: str) -> bool:
    return _norm(name) in ALL_LIGHTS_ALIASES


def match_device_by_name(name: str, candidates: List[Tuple[str, str]]) -> Optional[str]:
    """(id, 표시 이름) 목록에서 한글 별칭에 가장 잘 맞는 기기 id를 찾습니다. 정확 일치 > 포함 관계(가장 짧은 이름)."""
    key = _norm(name)
    if not key:
        return None
    exact = [cid for cid, label in candidates if _norm(label) == key]
    if exact:
        return exact[0]
    partial = [(len(label), cid) for cid, label in candidates if label and (key in _norm(label) or _norm(label) in key)]
    return min(partial)[1] if partial else None


class SmartHomeControllerTool(BaseTool):
    @property
    def name(self) -> str:
        return "smart_home_controller"

    @property
    def description(self) -> str:
        return (
            "Home Assistant 또는 Samsung SmartThings와 연동하여 집 안 IoT 기기(조명, 에어컨, 로봇청소기, 스마트 플러그)를 제어합니다.\n"
            "- action='list_devices': 등록된 스마트홈 기기 목록 조회\n"
            "- action='turn_on' / 'turn_off': 특정 기기 켜기/끄기 (entity_id 또는 device_name 지정)\n"
            "- action='set_temperature': 에어컨 목표 온도 설정 (temperature 지정)"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_devices", "turn_on", "turn_off", "set_temperature", "status"],
                    "description": "수행할 작업"
                },
                "entity_id": {
                    "type": "string",
                    "description": "Home Assistant entity_id (예: 'light.living_room', 'climate.ac') 또는 SmartThings deviceId"
                },
                "device_name": {
                    "type": "string",
                    "description": "기기 한글 별칭 (예: '거실 조명', '에어컨', '로봇청소기', '스위치 독')"
                },
                "temperature": {
                    "type": "number",
                    "description": "set_temperature 시 설정할 목표 온도(섭씨)"
                }
            },
            "required": ["action"]
        }

    async def _call_home_assistant(self, action: str, entity_id: str, temperature: Optional[float]) -> Dict[str, Any]:
        base = settings.HOME_ASSISTANT_URL.rstrip("/")
        headers = {
            "Authorization": f"Bearer {settings.HOME_ASSISTANT_TOKEN}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            if action == "list_devices":
                r = await client.get(f"{base}/api/states", headers=headers)
                r.raise_for_status()
                items = [
                    {"entity_id": s["entity_id"], "name": s.get("attributes", {}).get("friendly_name", ""), "state": s.get("state")}
                    for s in r.json()
                    if s.get("entity_id", "").startswith(("light.", "switch.", "climate.", "vacuum.", "media_player."))
                ][:30]
                return {"status": "success", "provider": "HomeAssistant", "devices": items, "message": f"Home Assistant 기기 {len(items)}개를 조회했습니다."}

            if action == "status" and entity_id:
                r = await client.get(f"{base}/api/states/{entity_id}", headers=headers)
                r.raise_for_status()
                st = r.json()
                return {"status": "success", "provider": "HomeAssistant", "state": st.get("state"), "message": f"'{entity_id}' 현재 상태: {st.get('state')}"}

            # 한글 별칭('거실 조명') → 실제 entity_id 해석, '모든 조명'은 light 도메인 전체로만 한정
            if entity_id and "." not in entity_id:
                if is_all_lights_alias(entity_id):
                    if action not in ("turn_on", "turn_off"):
                        return {"status": "error", "message": "'모든 조명'은 켜기/끄기만 지원합니다."}
                    r = await client.post(f"{base}/api/services/light/{action}", headers=headers, json={"entity_id": "all"})
                    r.raise_for_status()
                    label = "켰습니다" if action == "turn_on" else "껐습니다"
                    return {"status": "success", "provider": "HomeAssistant", "message": f"집 안 모든 조명을 {label}."}
                r = await client.get(f"{base}/api/states", headers=headers)
                r.raise_for_status()
                resolved = match_device_by_name(
                    entity_id,
                    [(s["entity_id"], s.get("attributes", {}).get("friendly_name", "")) for s in r.json()],
                )
                if not resolved:
                    return {"status": "not_found", "message": f"Home Assistant에서 '{entity_id}' 기기를 찾지 못했습니다. 'list_devices'로 이름을 확인해 주세요."}
                entity_id = resolved

            domain = entity_id.split(".")[0] if "." in entity_id else ""
            if not domain:
                return {"status": "error", "message": "entity_id가 필요합니다."}
            if action in ("turn_on", "turn_off"):
                r = await client.post(f"{base}/api/services/{domain}/{action}", headers=headers, json={"entity_id": entity_id})
                r.raise_for_status()
                label = "켰습니다" if action == "turn_on" else "껐습니다"
                return {"status": "success", "provider": "HomeAssistant", "message": f"'{entity_id}' 전원을 {label}."}

            if action == "set_temperature" and temperature is not None:
                r = await client.post(
                    f"{base}/api/services/climate/set_temperature",
                    headers=headers,
                    json={"entity_id": entity_id, "temperature": float(temperature)},
                )
                r.raise_for_status()
                return {"status": "success", "provider": "HomeAssistant", "message": f"'{entity_id}' 목표 온도를 {temperature}°C로 설정했습니다."}

        return {"status": "error", "message": "entity_id 또는 인자가 부족합니다."}

    async def _call_smartthings(self, action: str, device_id: str, temperature: Optional[float]) -> Dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {settings.SMARTTHINGS_TOKEN}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            if action == "list_devices":
                r = await client.get("https://api.smartthings.com/v1/devices", headers=headers)
                r.raise_for_status()
                items = [{"device_id": d["deviceId"], "name": d.get("label") or d.get("name")} for d in r.json().get("items", [])][:30]
                return {"status": "success", "provider": "SmartThings", "devices": items, "message": f"SmartThings 기기 {len(items)}개를 조회했습니다."}

            if device_id and action in ("turn_on", "turn_off", "set_temperature") and not ST_DEVICE_ID_RE.match(device_id):
                r = await client.get("https://api.smartthings.com/v1/devices", headers=headers)
                r.raise_for_status()
                devices = r.json().get("items", [])
                if is_all_lights_alias(device_id):
                    lights = [d["deviceId"] for d in devices
                              if any(c.get("name") in ("light", "Light") for c in ((d.get("components") or [{}])[0] or {}).get("categories", []))]
                    if not lights or action == "set_temperature":
                        return {"status": "not_found", "message": "SmartThings에서 조명 기기를 찾지 못했습니다."}
                    cmd = "on" if action == "turn_on" else "off"
                    for did in lights:
                        await client.post(f"https://api.smartthings.com/v1/devices/{did}/commands", headers=headers,
                                          json={"commands": [{"component": "main", "capability": "switch", "command": cmd}]})
                    return {"status": "success", "provider": "SmartThings", "message": f"조명 {len(lights)}개를 {'켰습니다' if cmd == 'on' else '껐습니다'}."}
                resolved = match_device_by_name(device_id, [(d["deviceId"], d.get("label") or d.get("name") or "") for d in devices])
                if not resolved:
                    return {"status": "not_found", "message": f"SmartThings에서 '{device_id}' 기기를 찾지 못했습니다."}
                device_id = resolved

            if action in ("turn_on", "turn_off") and device_id:
                cmd = "on" if action == "turn_on" else "off"
                payload = {"commands": [{"component": "main", "capability": "switch", "command": cmd}]}
                r = await client.post(f"https://api.smartthings.com/v1/devices/{device_id}/commands", headers=headers, json=payload)
                r.raise_for_status()
                return {"status": "success", "provider": "SmartThings", "message": f"SmartThings 기기('{device_id}')를 {cmd} 처리했습니다."}

            if action == "set_temperature" and device_id and temperature is not None:
                payload = {"commands": [{"component": "main", "capability": "thermostatCoolingSetpoint", "command": "setCoolingSetpoint", "arguments": [float(temperature)]}]}
                r = await client.post(f"https://api.smartthings.com/v1/devices/{device_id}/commands", headers=headers, json=payload)
                r.raise_for_status()
                return {"status": "success", "provider": "SmartThings", "message": f"에어컨 온도를 {temperature}°C로 설정했습니다."}

        return {"status": "error", "message": "SmartThings device_id가 필요합니다."}

    async def execute(
        self,
        action: str = "list_devices",
        entity_id: str = "",
        device_name: str = "",
        temperature: Optional[float] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        act = (action or "list_devices").lower().strip()
        target = (entity_id or device_name).strip()

        if settings.HOME_ASSISTANT_URL and settings.HOME_ASSISTANT_TOKEN:
            try:
                return await self._call_home_assistant(act, target, temperature)
            except Exception as e:
                return {"status": "error", "message": f"Home Assistant 호출 오류: {str(e)[:100]}"}

        if settings.SMARTTHINGS_TOKEN:
            try:
                return await self._call_smartthings(act, target, temperature)
            except Exception as e:
                return {"status": "error", "message": f"SmartThings 호출 오류: {str(e)[:100]}"}

        return {
            "status": "not_configured",
            "message": (
                "스마트홈(Home Assistant 또는 SmartThings) 토큰이 아직 .env에 등록되어 있지 않습니다. "
                "귀가 후 .env에 HOME_ASSISTANT_URL/TOKEN 또는 SMARTTHINGS_TOKEN을 입력하시면 바로 집 안 가전을 제어할 수 있습니다."
            ),
        }
