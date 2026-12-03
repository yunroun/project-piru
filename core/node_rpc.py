"""
core/node_rpc.py
[Phase 4-A] 멀티 디바이스 양방향 명령 프로토콜 & 텔레메트리 브로커 (Node RPC Broker)
- 중앙 허브(server.py)와 외부 기기 노드(스마트폰 PWA/네이티브 앱, 갤럭시 워치, 스위치 2 등) 간의
  비동기 Request-Response RPC 호출 및 실시간 상태(배터리·충전·플랫폼) 캐시를 관리합니다.
"""

import asyncio
import time
import uuid
from typing import Any, Callable, Coroutine, Dict, Optional


SendJsonFn = Callable[[str, Dict[str, Any]], Coroutine[Any, Any, bool]]


class NodeRPCBroker:
    def __init__(self):
        self._pending_calls: Dict[str, asyncio.Future] = {}
        self.device_telemetry: Dict[str, Dict[str, Any]] = {}
        self._sender: Optional[SendJsonFn] = None

    def bind_sender(self, sender_fn: SendJsonFn) -> None:
        """ConnectionManager의 WebSocket JSON 전송 함수를 바인딩합니다."""
        self._sender = sender_fn

    def on_device_connected(self, device_id: str, meta: Optional[Dict[str, Any]] = None) -> None:
        entry = self.device_telemetry.setdefault(device_id, {})
        entry["device_id"] = device_id
        entry["connected"] = True
        entry["connected_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        entry["last_seen"] = time.time()
        if meta:
            entry.update(meta)

    def on_device_disconnected(self, device_id: str) -> None:
        if device_id in self.device_telemetry:
            self.device_telemetry[device_id]["connected"] = False
            self.device_telemetry[device_id]["last_seen"] = time.time()

    def update_telemetry(self, device_id: str, data: Dict[str, Any]) -> None:
        """노드가 보고한 배터리 잔량·충전 여부·센서 데이터를 최신 상태로 갱신합니다."""
        entry = self.device_telemetry.setdefault(device_id, {"device_id": device_id})
        entry["connected"] = True
        entry["last_seen"] = time.time()
        entry.update(data)

    def get_telemetry(self, device_id: str) -> Optional[Dict[str, Any]]:
        return self.device_telemetry.get(device_id)

    def get_all_devices(self) -> Dict[str, Dict[str, Any]]:
        return dict(self.device_telemetry)

    def resolve_rpc_response(self, payload: Dict[str, Any]) -> bool:
        """노드로부터 도착한 rpc_response 패킷을 대기 중인 Future에 매칭합니다."""
        req_id = payload.get("request_id")
        if not req_id or req_id not in self._pending_calls:
            return False
        fut = self._pending_calls.pop(req_id, None)
        if fut and not fut.done():
            fut.set_result(payload)
        return True

    async def call_device(
        self,
        device_id: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 8.0,
    ) -> Dict[str, Any]:
        """연결된 특정 기기 노드에 명령(rpc_request)을 전송하고 결과(rpc_response)를 기다립니다."""
        if not self._sender:
            return {"status": "error", "message": "RPC 전송기가 초기화되지 않았습니다."}

        req_id = f"rpc-{uuid.uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_calls[req_id] = fut

        packet = {
            "type": "rpc_request",
            "request_id": req_id,
            "action": action,
            "params": params or {},
        }

        sent = await self._sender(device_id, packet)
        if not sent:
            self._pending_calls.pop(req_id, None)
            return {
                "status": "offline",
                "device_id": device_id,
                "message": f"'{device_id}' 기기가 현재 중앙 허브에 연결되어 있지 않습니다.",
            }

        try:
            resp = await asyncio.wait_for(fut, timeout=timeout)
            return {
                "status": resp.get("status", "ok"),
                "device_id": device_id,
                "result": resp.get("result"),
                "message": resp.get("message", ""),
            }
        except asyncio.TimeoutError:
            self._pending_calls.pop(req_id, None)
            return {
                "status": "timeout",
                "device_id": device_id,
                "message": f"'{device_id}' 기기가 {timeout}초 내에 응답하지 않았습니다.",
            }


node_rpc = NodeRPCBroker()

