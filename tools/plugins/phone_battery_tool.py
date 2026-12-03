"""
tools/plugins/phone_battery_tool.py
[Phase 4-B] 스마트폰 배터리 잔여량 및 충전 상태 원격 조회 플러그인 (`phone_battery_status`)
- 연결된 스마트폰 노드(`android_phone`)에 Node RPC(`get_battery`)를 호출해 실시간 배터리 상태를 조회합니다.
- 일시적 슬립 상태일 경우 최근 수신된 텔레메트리 캐시를 자동 활용합니다.
"""

import time
from typing import Dict, Any
from tools.base import BaseTool
from core.node_rpc import node_rpc


class PhoneBatteryTool(BaseTool):
    @property
    def name(self) -> str:
        return "phone_battery_status"

    @property
    def description(self) -> str:
        return (
            "연결된 스마트폰(android_phone)의 현재 배터리 잔여량(%)과 충전 중 여부를 원격 조회합니다.\n"
            "- '내 핸드폰 배터리 몇 퍼센트야?', '스마트폰 충전 중인지 확인해줘'"
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "device_id": {
                    "type": "string",
                    "description": "조회할 모바일 기기 ID (기본값: 'android_phone')"
                }
            },
            "required": []
        }

    async def execute(self, device_id: str = "android_phone", **kwargs) -> Dict[str, Any]:
        target = (device_id or "android_phone").strip()
        rpc_res = await node_rpc.call_device(target, "get_battery", timeout=5.0)

        if rpc_res.get("status") == "ok" and isinstance(rpc_res.get("result"), dict):
            result = rpc_res["result"]
            level = result.get("battery_percent")
            charging = result.get("charging")
            if level is not None:
                charge_txt = "충전 중" if charging else "배터리 사용 중"
                return {
                    "status": "success",
                    "device_id": target,
                    "battery_percent": level,
                    "charging": charging,
                    "source": "live_rpc",
                    "message": f"스마트폰({target}) 현재 배터리는 {level}% ({charge_txt})입니다.",
                }

        # 실시간 RPC 미응답 시 최근 텔레메트리 캐시 확인
        cached = node_rpc.get_telemetry(target)
        if cached and cached.get("battery_percent") is not None:
            level = cached.get("battery_percent")
            charging = cached.get("charging")
            age_sec = int(max(0, time.time() - float(cached.get("last_seen", time.time()))))
            charge_txt = "충전 중" if charging else "배터리 사용 중"
            return {
                "status": "cached",
                "device_id": target,
                "battery_percent": level,
                "charging": charging,
                "age_seconds": age_sec,
                "source": "telemetry_cache",
                "message": f"스마트폰({target}) 마지막 기록({age_sec}초 전) 기준 배터리는 {level}% ({charge_txt})입니다.",
            }

        return {
            "status": "offline",
            "device_id": target,
            "message": f"현재 스마트폰({target})이 중앙 허브에 연결되어 있지 않습니다. 스마트폰에서 피루 모바일 앱(/mobile)을 열어 연결해 주세요.",
        }
