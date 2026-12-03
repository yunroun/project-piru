"""
tools/plugins/geofence_tool.py
[Track 1] 위치(지오펜싱) 기반 자동 트리거 관리 도구 (geofence_manager)
- "지금 위치를 집으로 등록해줘", "회사 도착하면 보고서 제출 알려줘",
  "집 도착하면 거실 조명 켜고 TV 켜줘", "집에서 나가면 에어컨 꺼줘" 같은 요청을 처리합니다.
- 실제 판정·실행 엔진은 core/geofence.py 입니다.
"""

import time
from typing import Any, Dict, Optional, Tuple

import httpx

from core.geofence import geofence, DEFAULT_RADIUS_M, ALLOWED_STEP_TYPES
from tools.base import BaseTool

CURRENT_LOCATION_MAX_AGE_SEC = 15 * 60


async def geocode_address_kr(address: str) -> Optional[Tuple[float, float, str]]:
    """OpenStreetMap Nominatim으로 국내 주소/장소명을 좌표로 변환합니다 (사용자가 명시적으로 등록 요청한 주소만 전송)."""
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "Piru-Personal-Assistant/1.0"}) as client:
            r = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": address, "format": "jsonv2", "limit": 1, "countrycodes": "kr", "accept-language": "ko"},
            )
            if r.status_code == 200 and r.json():
                top = r.json()[0]
                return float(top["lat"]), float(top["lon"]), top.get("display_name", address)
    except Exception:
        pass
    return None


class GeofenceTool(BaseTool):
    @property
    def name(self) -> str:
        return "geofence_manager"

    @property
    def description(self) -> str:
        return (
            "위치(지오펜싱) 기반 자동 트리거를 관리합니다. 장소(집·회사·학교 등) 등록/삭제, "
            "도착(enter)·떠남(exit) 시 자동 실행할 동작(스마트홈 조명/에어컨, TV, 앱 실행, 브리핑, 알림, 기존 루틴) 설정, "
            "'회사 도착하면 ~ 알려줘' 같은 장소 기반 리마인더 등록, 현재 위치 상태 조회, 테스트 실행을 지원합니다. "
            "도어락·가스밸브·보안 경보 등 보안 기기는 자동 제어할 수 없습니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add_zone", "delete_zone", "set_actions", "add_reminder", "delete_reminder", "status", "simulate"],
                    "description": (
                        "add_zone: 장소 등록(좌표·주소 생략 시 폰의 현재 위치 사용) / delete_zone / "
                        "set_actions: 도착·떠남 시 자동 동작 설정 / add_reminder: 장소 리마인더 / delete_reminder / "
                        "status: 장소 목록·현재 상태 / simulate: 도착·떠남 테스트 실행"
                    ),
                },
                "zone": {"type": "string", "description": "장소 이름 (예: '집', '회사', '학교')"},
                "address": {"type": "string", "description": "add_zone 시 주소/장소명 (선택)"},
                "lat": {"type": "number", "description": "add_zone 시 위도 (선택)"},
                "lon": {"type": "number", "description": "add_zone 시 경도 (선택)"},
                "radius_m": {"type": "integer", "description": f"장소 반경(m, 50~5000). 기본 {DEFAULT_RADIUS_M}m"},
                "event": {"type": "string", "enum": ["enter", "exit"], "description": "enter=도착, exit=떠남"},
                "steps": {
                    "type": "array",
                    "description": (
                        "set_actions 시 실행할 스텝 목록 (routine_builder와 같은 형식). type: "
                        + ", ".join(ALLOWED_STEP_TYPES)
                        + ". 예: {'type':'tool','tool_name':'smart_home_controller','args':{'action':'turn_on','device_name':'거실 조명'}}, "
                        "{'type':'tool','tool_name':'smart_tv_controller','args':{'action':'power_on'}}, {'type':'briefing'}, "
                        "{'type':'notify','message':'...'}. 빈 배열이면 해당 동작 해제."
                    ),
                    "items": {"type": "object"},
                },
                "routine_name": {"type": "string", "description": "set_actions 시 함께 실행할 기존 루틴 이름 (선택)"},
                "message": {"type": "string", "description": "add_reminder 시 알림 내용"},
                "repeat": {"type": "boolean", "description": "add_reminder 시 매번 반복 여부 (기본 1회성)"},
                "reminder_id": {"type": "string", "description": "delete_reminder 대상 ID"},
            },
            "required": ["action"],
        }

    async def execute(self, action: str, **kw) -> Dict[str, Any]:
        try:
            if action == "add_zone":
                return await self._add_zone(kw)
            if action == "delete_zone":
                name = geofence.delete_zone(kw.get("zone", ""))
                return {"status": "success", "message": f"'{name}' 장소와 연결된 리마인더를 삭제했습니다."} if name else self._no_zone(kw)
            if action == "set_actions":
                event = kw.get("event") or "enter"
                zone, rejected = geofence.set_actions(kw.get("zone", ""), event, kw.get("steps") or [], kw.get("routine_name", ""))
                label = "도착" if event == "enter" else "떠남"
                msg = f"'{zone['name']}' {label} 시 자동 동작 {len(zone[f'on_{event}'])}개"
                if zone.get(f"{event}_routine"):
                    msg += f" + 루틴 '{zone[f'{event}_routine']}'"
                msg += "을(를) 설정했습니다."
                if rejected:
                    msg += " 안전 정책으로 제외된 동작: " + "; ".join(rejected)
                return {"status": "success", "message": msg, "rejected": rejected}
            if action == "add_reminder":
                rem = geofence.add_reminder(kw.get("zone", ""), kw.get("event") or "enter", kw.get("message", ""), bool(kw.get("repeat")))
                label = "도착하면" if rem["event"] == "enter" else "떠날 때"
                return {
                    "status": "success",
                    "message": f"'{rem['zone_name']}'에 {label} \"{rem['message']}\"를 알려드리겠습니다." + (" (매번 반복)" if rem["repeat"] else " (1회)"),
                    "reminder_id": rem["id"],
                }
            if action == "delete_reminder":
                ok = geofence.delete_reminder(kw.get("reminder_id", ""))
                return {"status": "success" if ok else "not_found", "message": "리마인더를 삭제했습니다." if ok else "해당 ID의 리마인더가 없습니다."}
            if action == "status":
                st = geofence.status()
                st["status"] = "success"
                if not st["zones"]:
                    st["message"] = "등록된 장소가 없습니다. '지금 위치를 집으로 등록해줘'처럼 말씀해 주세요."
                if st["last_location_age_sec"] is None:
                    st["hint"] = "아직 폰 위치 보고가 없습니다. 모바일 앱 📍 위치 공유를 켜거나 자동화 앱 웹훅을 설정해 주세요 (PIRU_GUIDE 섹션 6)."
                return st
            if action == "simulate":
                res = await geofence.simulate(kw.get("zone", ""), kw.get("event") or "enter")
                return {"status": "success", "message": "테스트 실행 완료 (상태 변경 없음, 1회성 리마인더 유지)", **res}
            return {"status": "error", "message": f"지원하지 않는 action: {action}"}
        except KeyError:
            return self._no_zone(kw)
        except ValueError as e:
            return {"status": "error", "message": str(e)}

    def _no_zone(self, kw: Dict[str, Any]) -> Dict[str, Any]:
        names = [z["name"] for z in geofence.status()["zones"]]
        return {
            "status": "not_found",
            "message": f"'{kw.get('zone', '')}' 장소가 등록되어 있지 않습니다. 등록된 장소: {', '.join(names) or '없음'}. "
                       "먼저 add_zone으로 장소를 등록하도록 안내하십시오.",
        }

    async def _add_zone(self, kw: Dict[str, Any]) -> Dict[str, Any]:
        name = (kw.get("zone") or "").strip()
        radius = int(kw.get("radius_m") or DEFAULT_RADIUS_M)
        lat, lon = kw.get("lat"), kw.get("lon")
        basis = ""
        if lat is not None and lon is not None:
            basis = "입력 좌표"
        elif (kw.get("address") or "").strip():
            hit = await geocode_address_kr(kw["address"].strip())
            if not hit:
                return {"status": "error", "message": f"주소 '{kw['address']}'의 좌표를 찾지 못했습니다. 해당 장소에서 '지금 위치를 {name or '이 장소'}로 등록해줘'라고 말씀해 주세요."}
            lat, lon, display = hit
            basis = f"주소 검색({display[:60]})"
        else:
            loc = geofence.get_last_location()
            if not loc or (time.time() - float(loc.get("ts", 0))) > CURRENT_LOCATION_MAX_AGE_SEC:
                return {
                    "status": "need_location",
                    "message": "최근 15분 내 폰 위치 보고가 없습니다. 모바일 앱에서 📍 위치 공유를 켠 뒤 다시 요청하시거나, 주소를 알려주세요.",
                }
            lat, lon = loc["lat"], loc["lon"]
            acc = loc.get("accuracy_m")
            basis = f"폰 현재 위치(오차 약 {int(acc)}m)" if acc else "폰 현재 위치"
            if acc and acc > radius:
                radius = min(1000, int(acc) + 50)
                basis += f" · 위치 오차 때문에 반경을 {radius}m로 자동 확대"
        zone = geofence.add_zone(name, float(lat), float(lon), radius)
        return {
            "status": "success",
            "message": f"'{zone['name']}' 장소를 반경 {zone['radius_m']}m로 등록했습니다 ({basis}). 이제 도착/떠남 시 동작이나 리마인더를 설정할 수 있습니다.",
            "zone_id": zone["id"],
        }
