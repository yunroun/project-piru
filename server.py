"""
server.py
피루(Piru)의 중앙 허브 게이트웨이 서버입니다.
FastAPI 기반으로 동작하며, PC / 스마트폰 / 갤럭시 워치 등 여러 기기들이
실시간으로 피루와 연결될 수 있는 WebSocket 및 REST API를 제공합니다.
"""

import asyncio
from typing import Dict, Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Response, Request, HTTPException, Depends
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from core.config import settings
from core.brain import PiruBrain
from core.memory import memory
from core.event_bus import event_bus, PiruEvent
from core.proactive_daemon import proactive_daemon
from core.node_rpc import node_rpc
from core.health_store import health_store
from core.mobile_pwa import MOBILE_HTML, MANIFEST_JSON, SERVICE_WORKER_JS, ICON_SVG, render_icon_png
from core.web_push import web_push, PUSH_TOPICS, WEB_PUSH_ENABLED
from core.knowledge_graph_ui import KNOWLEDGE_GRAPH_HTML
from core.telemetry_ui import TELEMETRY_DASHBOARD_HTML
from core.boot_shell_ui import _require_local, create_boot_shell_router
from core.sleep_overlay_ui import create_sleep_overlay_router
from core.sleep_watcher import is_sleep_voice_command, sleep_watcher
from core.workflows.safe_action_guard import SafeActionGuard
from core.hub_auth import HubAuthMiddleware, MIN_TOKEN_LENGTH, effective_bind_host, evaluate_access, is_local_peer, lower_headers

app = FastAPI(
    title="Project Piru Central Hub",
    description="피루의 중앙 신경망 및 디바이스 오케스트레이션 게이트웨이",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|100\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+)(:\d+)?$",
    allow_credentials=False,  # 쿠키 인증을 쓰지 않음 (Bearer 헤더·?token= 쿼리만 사용)
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
# 네트워크 경계: 모든 HTTP·WebSocket에 기본 적용 (마지막에 추가한 미들웨어가 가장 바깥에서 먼저 실행됨)
app.add_middleware(
    HubAuthMiddleware,
    token_getter=lambda: settings.PIRU_ACCESS_TOKEN,
    port_getter=lambda: settings.SERVER_PORT,
)
app.include_router(create_boot_shell_router(guard=SafeActionGuard()))
app.include_router(create_sleep_overlay_router(sleep_watcher.handle_overlay_event, sleep_watcher.get_status, sleep_watcher.can_open_workspace))

brain = PiruBrain()

def verify_access_token(request: Request) -> None:
    """경로별 2차 방어: HubAuthMiddleware와 같은 규칙(core/hub_auth.py)으로 다시 검증합니다.
    로컬(loopback + 로컬 Origin)은 토큰 없이 허용, 원격은 Bearer 헤더 또는 ?token= 쿼리가 필요합니다."""
    decision = evaluate_access(
        peer_host=request.client.host if request.client else "",
        headers=lower_headers(request.headers.raw),
        path=request.url.path,
        query_string=request.url.query,
        expected_token=settings.PIRU_ACCESS_TOKEN,
        server_port=settings.SERVER_PORT,
    )
    if decision is not None:
        status, reason = decision
        raise HTTPException(
            status_code=status, detail=reason,
            headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
        )


@app.on_event("startup")
async def on_startup():
    """서버 기동 시 스팟라이트, 영구 타이머 복원, 능동형 데몬 및 이벤트 버스 브리지 초기화"""
    sleep_watcher.start()
    try:
        from tools.spotlight import start_spotlight_service
        start_spotlight_service()
    except Exception as e:
        print(f"[Spotlight Warning] 스팟라이트 서비스 초기화 실패: {e}")

    try:
        from tools.plugins.timer_tool import restore_all_timers
        restore_all_timers()
    except Exception as e:
        print(f"[TimerTool Warning] 영구 타이머 복원 실패: {e}")

    async def _push_event_to_clients(event: PiruEvent):
        payload = {
            "type": "proactive_event",
            "topic": event.topic,
            "source": event.source,
            "timestamp": event.timestamp,
            "payload": event.payload,
        }
        if event.session_id and event.session_id in manager.active_connections:
            await manager.send_to_device(event.session_id, payload)
        elif manager.active_connections:
            await manager.broadcast(payload)

    event_bus.subscribe("subagent.completed", _push_event_to_clients)
    event_bus.subscribe("proactive.alert", _push_event_to_clients)

    # [5-7] 반응형 아바타: 피루 상태가 바뀔 때마다 모든 기기에 전달 + 능동 알림 시 '알림' 표정
    try:
        import asyncio as _asyncio
        from core.presence import presence

        async def _broadcast_presence(snap):
            await manager.broadcast({"type": "presence", **snap})

        async def _presence_on_event(event: PiruEvent):
            p = event.payload or {}
            title = str(p.get("title") or p.get("message") or "새 알림")[:40]
            presence.flash("alert" if event.topic == "proactive.alert" else "happy", title, 4.0)

        presence.bind_hub(_asyncio.get_running_loop(), _broadcast_presence)
        event_bus.subscribe("proactive.alert", _presence_on_event)
        event_bus.subscribe("subagent.completed", _presence_on_event)
    except Exception as e:
        print(f"[Presence Warning] 아바타 상태 추적 초기화 실패: {e}")

    # [5-7] 모드 스위처: 어느 기기(또는 음성·채팅 명령)에서 바꿔도 모든 화면의 모드 칩을 동시에 갱신
    try:
        import asyncio as _asyncio
        from core.modes import mode_manager

        async def _broadcast_mode(snap):
            await manager.broadcast({"type": "mode", **snap})

        mode_manager.bind_hub(_asyncio.get_running_loop(), _broadcast_mode)
    except Exception as e:
        print(f"[Mode Warning] 모드 스위처 초기화 실패: {e}")

    # [5-6] 모바일 웹 푸시: 폰에서 피루 앱이 화면에 떠 있지 않을 때만 OS 알림 배너로 전달
    def _is_device_visible(device_id: str) -> bool:
        tele = node_rpc.get_telemetry(device_id) or {}
        return device_id in manager.active_connections and tele.get("page_visible") is True

    if web_push.is_available() and WEB_PUSH_ENABLED:
        try:
            web_push.get_public_key()  # 첫 실행 시 VAPID 키 생성
            web_push.bind_visibility_checker(_is_device_visible)
            for topic in PUSH_TOPICS:
                event_bus.subscribe(topic, web_push.on_event)
            print(f"[WebPush] 모바일 웹 푸시 활성화 (등록 기기 {len(web_push.list_subscriptions())}대)")
        except Exception as e:
            print(f"[WebPush Warning] 초기화 실패: {e}")
    elif WEB_PUSH_ENABLED:
        print("[WebPush] pywebpush 미설치 - 모바일 백그라운드 푸시 비활성 (pip install -r requirements.txt)")

    proactive_daemon.start()

    try:
        from core.telegram_bridge import telegram_bridge
        telegram_bridge.start(brain)
    except Exception as e:
        print(f"[TelegramBridge Warning] 초기화 실패: {e}")

    try:
        from core.discord_bridge import discord_bridge
        discord_bridge.start(brain)
    except Exception as e:
        print(f"[DiscordBridge Warning] 초기화 실패: {e}")

    try:
        from core.clipboard_watcher import clipboard_watcher
        clipboard_watcher.start()
    except Exception as e:
        print(f"[ClipboardWatcher Warning] 초기화 실패: {e}")

    try:
        from core.mcp_client import mcp_manager
        await mcp_manager.connect_all()
    except Exception as e:
        print(f"[MCPClient Warning] 초기화 실패: {e}")

    # [5-8] 도구 플러그인 실시간 핫 리로드 백그라운드 감시자 기동
    try:
        from tools.registry import registry
        registry.start_hot_reload_watcher(interval_sec=3.0)
    except Exception as e:
        print(f"[ToolRegistry Watcher Warning] 초기화 실패: {e}")

    # Qwen3-TTS GPU 자동 양보 · 자동 복구 감시자 기동 (게임/무거운 작업 시 VRAM 자동 반환)
    try:
        from core.tts_gpu_guard import tts_gpu_guard
        tts_gpu_guard.start()
    except Exception as e:
        print(f"[TTSGPUGuard Warning] 초기화 실패: {e}")


@app.on_event("shutdown")
async def shutdown_event():
    await asyncio.to_thread(sleep_watcher.stop)
    # 허브 종료 시 stdio MCP 서버 자식 프로세스를 정리 (안 하면 백그라운드에 고아 프로세스로 남음)
    try:
        from core.mcp_client import mcp_manager
        await mcp_manager.disconnect_all()
    except Exception as e:
        print(f"[MCPClient Warning] 종료 정리 실패: {e}")

# --- 연결된 디바이스 관리자 (Connection Manager) ---
class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[str, WebSocket] = {}

    async def connect(self, device_id: str, websocket: WebSocket):
        await websocket.accept()
        self.active_connections[device_id] = websocket
        node_rpc.on_device_connected(device_id)
        print(f"[Device Connected] 새로운 기기 연결됨: '{device_id}' (현재 총 {len(self.active_connections)}대)")

    def disconnect(self, device_id: str):
        if device_id in self.active_connections:
            del self.active_connections[device_id]
            node_rpc.on_device_disconnected(device_id)
            print(f"[Device Disconnected] 기기 연결 해제됨: '{device_id}'")

    async def send_to_device(self, device_id: str, message: dict) -> bool:
        if device_id in self.active_connections:
            await self.active_connections[device_id].send_json(message)
            return True
        return False

    async def broadcast(self, message: dict):
        for device_id, connection in list(self.active_connections.items()):
            try:
                await connection.send_json(message)
            except Exception as e:  # 끊긴 소켓 하나 때문에 나머지 기기 전송이 멈추지 않도록
                print(f"[Broadcast Warning] '{device_id}' 전송 실패: {str(e)[:60]}")

manager = ConnectionManager()
node_rpc.bind_sender(manager.send_to_device)

from core.teleport import teleport_hub
teleport_hub.bind_ws_sender(manager.send_to_device)

@app.get("/favicon.ico")
def get_favicon():
    return Response(status_code=204)

# --- [지식 금고] 인터랙티브 지식 그래프 뷰어 엔드포인트 ---

@app.get("/knowledge/graph", response_class=HTMLResponse)
def knowledge_graph_page():
    return KNOWLEDGE_GRAPH_HTML


# --- [5-8] LLM 토큰 · 비용 · Failover 모니터링 대시보드 엔드포인트 ---

@app.get("/monitor", response_class=HTMLResponse)
def llm_monitor_page():
    return TELEMETRY_DASHBOARD_HTML


@app.get("/monitor/data", dependencies=[Depends(verify_access_token)])
def llm_monitor_data(days: int = 14):
    """최근 N일간의 LLM 호출량, 토큰, 예상 API 비용, 평균 응답속도, 실시간 서킷 브레이커 및 Failover 이력을 반환합니다."""
    from core.llm_telemetry import llm_telemetry
    from core.brain import model_health_manager

    summary = llm_telemetry.get_dashboard_summary(days=days)
    import os as _os
    summary["billing_tier"] = _os.getenv("GEMINI_BILLING_TIER", "free").strip().lower()
    t2_providers = settings.get_tier2_providers()
    summary["live_health"] = {
        "tier1_models": model_health_manager.get_health_snapshot(),
        "tier2_configured": bool(t2_providers),
        "tier2_model": " → ".join(f"{p['name'].split()[-1]}:{p['model']}" for p in t2_providers) if t2_providers else "",
        "tier2_providers": [f"{p['name']}: {p['model']}" for p in t2_providers],
        "tier3_ollama_enabled": bool(settings.OLLAMA_ENABLED),
        "tier3_model": settings.OLLAMA_MODEL if settings.OLLAMA_ENABLED else "",
    }
    return summary


@app.get("/mcp/status", dependencies=[Depends(verify_access_token)])
def get_mcp_status():
    """외부 MCP 서버 연결 상태 및 장착된 외부 도구 목록을 조회합니다."""
    from core.mcp_client import mcp_manager
    return mcp_manager.get_status()


@app.post("/mcp/reload", dependencies=[Depends(verify_access_token)])
async def reload_mcp_servers():
    """data/mcp_servers.json을 다시 읽어 MCP 서버를 핫 리로드합니다."""
    from core.mcp_client import mcp_manager
    return await mcp_manager.connect_all()


# --- [5-8] 도구 플러그인 핫 리로드 & 자동 스캐폴더 엔드포인트 ---

class PluginScaffoldRequest(BaseModel):
    tool_name: str
    description: str = ""
    keywords: Optional[list] = None
    actions: Optional[list] = None
    overwrite: bool = False


@app.get("/plugins/status", dependencies=[Depends(verify_access_token)])
def get_plugins_status():
    """장착된 로컬 플러그인, 동적/MCP 도구 및 로드 오류 현황을 조회합니다."""
    from tools.registry import registry
    return registry.get_plugin_status()


@app.post("/plugins/reload", dependencies=[Depends(verify_access_token)])
def reload_local_plugins():
    """서버 재시작 없이 tools/plugins/*.py를 즉시 핫 리로드합니다."""
    from tools.registry import registry
    return registry.reload_plugins(force=True)


@app.post("/plugins/scaffold", dependencies=[Depends(verify_access_token)])
def scaffold_new_plugin(req: PluginScaffoldRequest):
    """새 BaseTool 플러그인 뼈대를 자동 생성하고 즉시 핫 리로드합니다."""
    from core.plugin_scaffolder import scaffold_plugin
    try:
        return scaffold_plugin(
            tool_name=req.tool_name,
            description=req.description,
            keywords=req.keywords,
            actions=req.actions,
            overwrite=req.overwrite,
        )
    except (ValueError, FileExistsError) as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- [5-8] 로컬 데이터(data/) AES-256-GCM 암호화 백업 엔드포인트 ---

@app.get("/backup/status", dependencies=[Depends(verify_access_token)])
def get_backup_status():
    """암호화 백업 스냅샷 목록과 자동 백업 정책 상태를 반환합니다."""
    from core.encrypted_backup import encrypted_backup
    return encrypted_backup.list_backups()


@app.post("/backup/run", dependencies=[Depends(verify_access_token)])
async def run_encrypted_backup(label: str = "manual"):
    """data/ 폴더의 AES-256-GCM 암호화 스냅샷을 즉시 생성합니다."""
    import asyncio
    from core.encrypted_backup import encrypted_backup
    return await asyncio.to_thread(encrypted_backup.create_backup, label)


@app.post("/backup/verify", dependencies=[Depends(verify_access_token)])
async def verify_encrypted_backup(filename: Optional[str] = None):
    """최신(또는 지정) 암호화 백업의 복호화 및 SHA-256 무결성을 검증합니다."""
    import asyncio
    from core.encrypted_backup import encrypted_backup
    try:
        return await asyncio.to_thread(encrypted_backup.verify_backup, filename)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- [5-8] 접점별 세분화 권한 정책 (Permission Tiers) 엔드포인트 ---

class PermissionPolicyUpdateRequest(BaseModel):
    surface: str
    tier: str


@app.get("/permissions/status", dependencies=[Depends(verify_access_token)])
def get_permissions_status():
    """접점별 권한 정책, 활성 세션 접점 매핑 및 최근 차단 감사 로그를 조회합니다."""
    from core.permissions import permission_manager
    return permission_manager.get_status()


@app.post("/permissions/policy", dependencies=[Depends(verify_access_token)])
def update_permissions_policy(req: PermissionPolicyUpdateRequest, request: Request):
    """접점 권한 등급을 변경합니다. 보안상 PC 로컬(loopback) 접속에서만 허용됩니다."""
    from core.permissions import permission_manager, is_loopback_host, resolve_client_host

    # Tailscale Serve(HTTPS)는 127.0.0.1을 거쳐 들어오므로 전달 헤더까지 확인해야 진짜 로컬인지 알 수 있음
    client_host = resolve_client_host(request.client.host if request.client else "", request.headers)
    if not is_loopback_host(client_host):
        raise HTTPException(status_code=403, detail="접점 권한 정책 변경은 PC 로컬(localhost)에서만 허용됩니다.")
    try:
        return permission_manager.set_surface_tier(req.surface, req.tier)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- [5-8] 멀티 에이전트 교차 검증 (Writer + Critic) 엔드포인트 ---

class WriterCriticRequest(BaseModel):
    task: str
    session_id: str = "web_browser"


@app.post("/subagents/writer-critic", dependencies=[Depends(verify_access_token)])
async def run_writer_critic(req: WriterCriticRequest):
    """중요 문서·의사결정·코드를 Writer + Critic 교차 검증 워커로 실행해 최종본을 반환합니다."""
    from core.subagents import subagent_manager

    if not (req.task or "").strip():
        raise HTTPException(status_code=400, detail="task 내용이 비어 있습니다.")
    result = await subagent_manager.run_ephemeral(
        "WriterCriticWorker",
        req.task.strip(),
        req.session_id,
        brain._resilient_text_generate,
        notify_event_bus=False,
    )
    return {
        "status": result.status,
        "worker": result.worker_name,
        "elapsed_sec": result.elapsed_sec,
        "result": result.summary,
    }


@app.get("/knowledge/graph/data", dependencies=[Depends(verify_access_token)])
async def knowledge_graph_data():
    import asyncio
    from core.vector_store import vector_store
    return await asyncio.to_thread(vector_store.build_knowledge_graph)


# --- [Phase 4-A] 모바일 전용 설치형 PWA 엔드포인트 ---

@app.get("/mobile", response_class=HTMLResponse)
def mobile_pwa_page():
    return MOBILE_HTML

@app.get("/manifest.json")
def pwa_manifest():
    return MANIFEST_JSON

@app.get("/sw.js")
def pwa_service_worker():
    return Response(content=SERVICE_WORKER_JS, media_type="application/javascript")

@app.get("/mobile/icon.svg")
def pwa_icon():
    return Response(content=ICON_SVG, media_type="image/svg+xml")

_ICON_CACHE: Dict[str, bytes] = {}

@app.get("/mobile/icon-{size}.png")
def pwa_icon_png(size: int):
    if size not in (96, 192, 512):
        raise HTTPException(status_code=404)
    key = f"icon-{size}"
    if key not in _ICON_CACHE:
        _ICON_CACHE[key] = render_icon_png(size)
    return Response(content=_ICON_CACHE[key], media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

@app.get("/mobile/badge-96.png")
def pwa_badge_png():
    if "badge" not in _ICON_CACHE:
        _ICON_CACHE["badge"] = render_icon_png(96, badge=True)
    return Response(content=_ICON_CACHE["badge"], media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

# --- [5-6] 모바일 웹 푸시 알림 & 음성 입력 엔드포인트 ---

class PushSubscribeRequest(BaseModel):
    subscription: Dict
    device_id: str = "android_phone"

class PushUnsubscribeRequest(BaseModel):
    endpoint: str

def _require_web_push():
    if not web_push.is_available():
        raise HTTPException(status_code=503, detail="서버에 pywebpush가 설치되지 않았습니다. pip install -r requirements.txt")
    if not WEB_PUSH_ENABLED:
        raise HTTPException(status_code=503, detail="PIRU_WEB_PUSH_ENABLED=false 로 웹 푸시가 꺼져 있습니다.")

@app.get("/push/vapid-public-key", dependencies=[Depends(verify_access_token)])
def push_public_key():
    _require_web_push()
    return {"public_key": web_push.get_public_key()}

@app.post("/push/subscribe", dependencies=[Depends(verify_access_token)])
def push_subscribe(req: PushSubscribeRequest, request: Request):
    _require_web_push()
    try:
        total = web_push.add_subscription(req.subscription, device_id=req.device_id, user_agent=request.headers.get("user-agent", ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "success", "subscriptions": total}

@app.post("/push/unsubscribe", dependencies=[Depends(verify_access_token)])
def push_unsubscribe(req: PushUnsubscribeRequest):
    return {"status": "success", "removed": web_push.remove_subscription(req.endpoint)}

@app.get("/push/subscriptions", dependencies=[Depends(verify_access_token)])
def push_subscriptions():
    return {"subscriptions": web_push.list_subscriptions()}

@app.post("/push/test", dependencies=[Depends(verify_access_token)])
async def push_test():
    _require_web_push()
    return await web_push.send(
        title="🔔 피루 테스트 알림",
        body="백그라운드 푸시 알림이 정상적으로 연결되었습니다.",
        tag="piru-test",
    )

# --- [5-6] PC ↔ 스마트폰 클립보드 · 파일 텔레포트 ---

class TeleportAckRequest(BaseModel):
    ids: list

class TeleportTextRequest(BaseModel):
    text: str

@app.get("/teleport/pending", dependencies=[Depends(verify_access_token)])
def teleport_pending():
    """PC가 폰으로 보냈지만 아직 받지 않은 항목 (앱을 열거나 푸시 알림을 탭했을 때 조회)."""
    return {"items": teleport_hub.pending_for_phone()}

@app.post("/teleport/ack", dependencies=[Depends(verify_access_token)])
def teleport_ack(req: TeleportAckRequest):
    return {"removed": teleport_hub.ack([str(i) for i in req.ids])}

@app.get("/teleport/file/{item_id}", dependencies=[Depends(verify_access_token)])
def teleport_file(item_id: str):
    from fastapi.responses import FileResponse
    info = teleport_hub.get_file(item_id)
    if not info:
        raise HTTPException(status_code=404, detail="파일이 없거나 만료되었습니다.")
    return FileResponse(info["path"], filename=info["filename"], media_type="application/octet-stream")

@app.post("/teleport/to-pc/text", dependencies=[Depends(verify_access_token)])
async def teleport_to_pc_text(req: TeleportTextRequest):
    """폰 → PC: 텍스트/링크를 PC 클립보드에 복사합니다 (자동으로 열지 않음)."""
    try:
        res = teleport_hub.receive_text_on_pc(req.text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    what = "링크" if res["kind"] == "url" else "텍스트"
    await event_bus.publish(
        topic="proactive.alert",
        source="teleport",
        payload={
            "title": f"📥 폰에서 {what} 도착",
            "message": ("PC 클립보드에 복사했습니다. Ctrl+V로 붙여넣으세요.\n" if res["copied_to_clipboard"] else "PC 클립보드 복사에 실패했습니다.\n") + f"> {res['preview']}",
        },
    )
    return res

@app.post("/teleport/to-pc/file", dependencies=[Depends(verify_access_token)])
async def teleport_to_pc_file(request: Request):
    """폰 → PC: 파일 원본 바이트(본문) + X-Filename(URI 인코딩) 헤더 → 다운로드\\Piru_Teleport 에 저장 (자동 실행 안 함)."""
    from urllib.parse import unquote
    length = int(request.headers.get("content-length") or 0)
    from core.teleport import MAX_FILE_BYTES
    if length > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="파일은 50MB 이하만 받을 수 있습니다.")
    data = await request.body()
    filename = unquote(request.headers.get("x-filename", "") or "")
    try:
        res = teleport_hub.receive_file_on_pc(filename, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await event_bus.publish(
        topic="proactive.alert",
        source="teleport",
        payload={
            "title": "📥 폰에서 파일 도착",
            "message": f"'{res['filename']}' ({res['size'] / 1048576:.1f}MB)을 저장했습니다:\n{res['saved_path']}",
        },
    )
    return res

# --- [5-6] 실시간 스마트폰 카메라 비전 어시스턴트 ---

class VisionSaveRequest(BaseModel):
    answer: str
    mode: str = "auto"
    question: str = ""
    title: str = ""

@app.post("/vision/analyze", dependencies=[Depends(verify_access_token)])
async def vision_analyze(request: Request):
    """폰 카메라 프레임(JPEG/PNG/WebP 원본 바이트) + X-Vision-Mode / X-Vision-Question(URI 인코딩) 헤더 → 모드별 비전 해설.
    이미지는 디스크에 저장하지 않습니다 (Zero-Retention)."""
    import re as _re
    from urllib.parse import unquote
    from core import camera_vision as cv
    if int(request.headers.get("content-length") or 0) > cv.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="사진은 8MB 이하만 지원합니다.")
    raw = await request.body()
    if len(raw) > cv.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="사진은 8MB 이하만 지원합니다.")
    mime = cv.detect_image_mime(raw)
    if not mime:
        raise HTTPException(status_code=400, detail="JPEG · PNG · WebP 이미지만 분석할 수 있습니다.")
    mode = cv.normalize_mode(request.headers.get("x-vision-mode"))
    question = cv.clean_question(unquote(request.headers.get("x-vision-question", "") or ""))
    session_id = request.headers.get("x-session-id") or "android_phone"
    if not _re.fullmatch(r"[\w\-]{1,64}", session_id):
        session_id = "android_phone"
    res = await cv.analyze_camera_frame(
        brain.client,
        brain.health_manager,
        brain._get_augmented_system_prompt(),
        raw,
        mime,
        mode=mode,
        question=question,
        session_id=session_id,
        followup=request.headers.get("x-vision-followup") == "1",
    )
    if res.get("status") == "success":
        memory.append_turn(session_id, "user", f"[📷 카메라 · {cv.mode_label(mode)}] {question or '이 장면 설명해줘'}")
        memory.append_turn(session_id, "model", res["reply"])
    return res

@app.post("/vision/save", dependencies=[Depends(verify_access_token)])
async def vision_save(req: VisionSaveRequest):
    """카메라 분석 결과 텍스트(사진 제외)를 지식 금고 노트로 저장하고 RAG 색인을 갱신합니다."""
    import asyncio
    from core import camera_vision as cv
    if not req.answer.strip():
        raise HTTPException(status_code=400, detail="저장할 내용이 없습니다.")
    path = cv.save_camera_note(req.answer, mode=req.mode, question=req.question, title=req.title[:60])
    try:
        from core.vector_store import vector_store
        await asyncio.to_thread(vector_store.sync_index, False)
    except Exception as e:
        print(f"[Vision Save] 벡터 색인 갱신 실패(노트는 저장됨): {e}")
    return {"status": "success", "filename": path.name}

# --- [5-6] 위치(지오펜싱) 기반 자동 트리거 ---

class LocationUpdateRequest(BaseModel):
    lat: float
    lon: float
    accuracy: Optional[float] = None
    source: str = "android_phone"

class LocationEventRequest(BaseModel):
    zone: str
    event: str  # enter | exit (arrive/leave/도착/떠남 허용)
    source: str = "automation_app"

@app.post("/location/update", dependencies=[Depends(verify_access_token)])
async def location_update(req: LocationUpdateRequest):
    """폰 좌표 보고 → 서버가 장소별 도착/떠남을 판정해 자동 동작·리마인더를 실행합니다."""
    from core.geofence import geofence
    try:
        return await geofence.update_location(req.lat, req.lon, req.accuracy, req.source)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/location/event", dependencies=[Depends(verify_access_token)])
async def location_event(req: LocationEventRequest):
    """MacroDroid·Tasker 등 자동화 앱의 지오펜스 진입/이탈 웹훅 (백그라운드 상시 트리거 권장 경로)."""
    from core.geofence import geofence
    try:
        return await geofence.report_event(req.zone, req.event, req.source)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"등록되지 않은 장소: {req.zone}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/location/status", dependencies=[Depends(verify_access_token)])
def location_status():
    from core.geofence import geofence
    return geofence.status()

MAX_VOICE_BYTES = 5 * 1024 * 1024  # 16kHz 16-bit 모노 기준 약 2분 40초

@app.post("/voice/transcribe", dependencies=[Depends(verify_access_token)])
async def voice_transcribe(request: Request):
    """모바일 PWA가 녹음한 WAV(16-bit PCM) 음성을 피루 STT(Gemini → 로컬 whisper 폴백)로 전사합니다."""
    import asyncio
    import io
    import wave
    import numpy as np

    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="음성 데이터가 비어 있습니다.")
    if len(raw) > MAX_VOICE_BYTES:
        raise HTTPException(status_code=413, detail="음성은 5MB 이하만 지원합니다.")
    try:
        with wave.open(io.BytesIO(raw), "rb") as wf:
            if wf.getsampwidth() != 2:
                raise ValueError("16-bit PCM WAV만 지원합니다.")
            rate, channels = wf.getframerate(), wf.getnchannels()
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"WAV 해석 실패: {e}")

    audio = pcm.astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != 16000 and audio.size:
        target_len = int(audio.size * 16000 / rate)
        audio = np.interp(np.linspace(0, audio.size - 1, target_len), np.arange(audio.size), audio).astype(np.float32)

    from voice.stt import stt_engine
    try:
        text = await asyncio.to_thread(stt_engine.transcribe, audio)
    except Exception as e:
        # Gemini 실패 + faster-whisper 미설치 등
        raise HTTPException(status_code=503, detail=f"음성 인식 엔진을 사용할 수 없습니다: {str(e)[:120]}")
    return {"text": text, "duration_sec": round(audio.size / 16000, 2)}

# --- REST API 엔드포인트 및 메인 대시보드 ---

@app.get("/", response_class=HTMLResponse)
def index_page():
    return _inject_avatar(_INDEX_HTML)


def _inject_avatar(html: str) -> str:
    """[5-7] 반응형 아바타·모드 스위처 CSS·마크업·스크립트 삽입 (대시보드 문자열 안에 백슬래시가 섞이지 않도록 런타임 치환)"""
    from core.avatar_ui import AVATAR_CSS, AVATAR_JS, avatar_markup
    from core.mode_ui import MODE_CSS, MODE_JS, mode_chip_markup
    heading = "<h1>피루 (Piru) Central Hub</h1>"
    return (html.replace("/*PIRU_AVATAR_CSS*/", AVATAR_CSS + MODE_CSS)
                .replace("<!--PIRU_AVATAR-->", avatar_markup(42, True, "piru-avatar", heading))
                .replace("<!--PIRU_MODE_CHIP-->", mode_chip_markup("mode-chip"))
                .replace("<!--PIRU_AVATAR_JS-->", AVATAR_JS + MODE_JS))


_INDEX_HTML = """
    <!DOCTYPE html>
    <html lang="ko">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Project Piru (피루) - Central Hub</title>
        <style>
            :root {
                --bg: #0d1117;
                --card-bg: #161b22;
                --border: #30363d;
                --text: #c9d1d9;
                --accent: #58a6ff;
                --accent-hover: #1f6feb;
                --piru-glow: rgba(88, 166, 255, 0.2);
            }
            body {
                margin: 0;
                background-color: var(--bg);
                color: var(--text);
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                display: flex;
                flex-direction: column;
                height: 100vh;
            }
            header {
                padding: 16px 24px;
                background-color: var(--card-bg);
                border-bottom: 1px solid var(--border);
                display: flex;
                align-items: center;
                justify-content: space-between;
            }
            .title-area {
                display: flex;
                align-items: center;
                gap: 12px;
            }
            .status-indicator {
                width: 10px;
                height: 10px;
                background-color: #3fb950;
                border-radius: 50%;
                box-shadow: 0 0 8px #3fb950;
            }
            h1 { margin: 0; font-size: 1.2rem; font-weight: 600; color: #fff; }
            .badge {
                font-size: 0.8rem;
                padding: 3px 8px;
                border-radius: 12px;
                background: rgba(88, 166, 255, 0.15);
                color: var(--accent);
                border: 1px solid rgba(88, 166, 255, 0.3);
            }
            main {
                flex: 1;
                display: flex;
                flex-direction: column;
                max-width: 900px;
                width: 100%;
                margin: 0 auto;
                padding: 20px;
                box-sizing: border-box;
                overflow: hidden;
            }
            #chat-box {
                flex: 1;
                overflow-y: auto;
                display: flex;
                flex-direction: column;
                gap: 16px;
                padding-right: 8px;
            }
            .message {
                max-width: 80%;
                padding: 12px 16px;
                border-radius: 12px;
                line-height: 1.5;
                font-size: 0.95rem;
                white-space: pre-wrap;
                word-break: break-word;
            }
            .user-msg {
                align-self: flex-end;
                background-color: var(--accent-hover);
                color: #fff;
                border-bottom-right-radius: 2px;
            }
            .piru-msg {
                align-self: flex-start;
                background-color: var(--card-bg);
                border: 1px solid var(--border);
                color: var(--text);
                border-bottom-left-radius: 2px;
                box-shadow: 0 4px 12px var(--piru-glow);
            }
            .piru-label {
                font-size: 0.75rem;
                font-weight: 600;
                color: var(--accent);
                margin-bottom: 4px;
            }
            .thinking-indicator {
                font-style: italic;
                color: #8b949e;
                display: inline-block;
                animation: pulse 1.5s infinite;
            }
            @keyframes pulse {
                0% { opacity: 0.4; }
                50% { opacity: 1; }
                100% { opacity: 0.4; }
            }
            footer {
                padding: 16px 20px;
                background-color: var(--bg);
                display: flex;
                align-items: flex-end;
                gap: 10px;
                max-width: 900px;
                width: 100%;
                margin: 0 auto;
                box-sizing: border-box;
            }
            input[type="text"], textarea#user-input {
                flex: 1;
                background-color: var(--card-bg);
                border: 1px solid var(--border);
                border-radius: 8px;
                padding: 11px 16px;
                color: #fff;
                font-size: 0.95rem;
                font-family: inherit;
                line-height: 1.5;
                min-height: 46px;
                max-height: 112px;
                resize: none;
                overflow-y: auto;
                box-sizing: border-box;
                outline: none;
                transition: border-color 0.2s;
            }
            input[type="text"]:focus, textarea#user-input:focus {
                border-color: var(--accent);
            }
            button {
                background-color: var(--accent);
                color: #0d1117;
                border: none;
                border-radius: 8px;
                padding: 0 20px;
                min-height: 46px;
                font-weight: 600;
                cursor: pointer;
                transition: background-color 0.2s;
            }
            button:hover {
                background-color: #79c0ff;
            }
            /* [5-7] 주제별 대화 스레드 패널 */
            .layout { flex: 1; display: flex; min-height: 0; }
            .chat-col { flex: 1; display: flex; flex-direction: column; min-width: 0; }
            #thread-panel {
                width: 270px; flex: 0 0 270px; background: var(--card-bg); border-right: 1px solid var(--border);
                display: flex; flex-direction: column; min-height: 0; transition: margin-left 0.2s;
            }
            #thread-panel.collapsed { margin-left: -270px; }
            .tp-head { display: flex; gap: 6px; padding: 12px 12px 8px; }
            .tp-btn {
                padding: 7px 10px; font-size: 0.82rem; background: #21262d; color: #c9d1d9;
                border: 1px solid #30363d; border-radius: 8px; cursor: pointer;
            }
            .tp-btn:hover { background: #30363d; }
            .tp-btn.primary { flex: 1; background: var(--accent-hover); color: #fff; border-color: var(--accent-hover); }
            .tp-btn.danger { color: #ff7b72; }
            #new-thread-form { display: none; padding: 0 12px 8px; gap: 6px; flex-direction: column; }
            #new-thread-form.show { display: flex; }
            .tp-input, .tp-select {
                background: var(--bg); border: 1px solid var(--border); color: #fff; border-radius: 8px;
                padding: 7px 10px; font-size: 0.85rem; outline: none; width: 100%; box-sizing: border-box;
            }
            .tp-search { padding: 0 12px 8px; display: flex; gap: 6px; }
            #thread-list, #search-results { flex: 1; overflow-y: auto; padding: 0 8px 8px; }
            .th-item { padding: 8px 10px; border-radius: 8px; cursor: pointer; margin-bottom: 2px; border: 1px solid transparent; }
            .th-item:hover { background: #1c2128; }
            .th-item.active { background: rgba(88, 166, 255, 0.12); border-color: rgba(88, 166, 255, 0.4); }
            .th-title { font-size: 0.88rem; color: #e6edf3; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
            .th-meta { font-size: 0.72rem; color: #8b949e; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
            .sr-item { padding: 8px 10px; border-radius: 8px; cursor: pointer; border-bottom: 1px solid #21262d; }
            .sr-item:hover { background: #1c2128; }
            .sr-item mark { background: rgba(210, 153, 34, 0.45); color: #fff; border-radius: 2px; padding: 0 1px; }
            .tp-foot { padding: 8px 12px; border-top: 1px solid var(--border); font-size: 0.78rem; color: #8b949e; }
            #thread-bar {
                display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 0 0 10px;
                border-bottom: 1px solid var(--border); margin-bottom: 12px;
            }
            #thread-bar .tb-title { font-weight: 600; color: #fff; font-size: 1rem; flex: 1; min-width: 120px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
            #thread-bar .tp-select { width: auto; padding: 4px 8px; font-size: 0.8rem; }
            .ctx-divider { align-self: center; font-size: 0.75rem; color: #8b949e; border: 1px dashed #30363d; border-radius: 999px; padding: 4px 12px; }
            .dev-tag { font-size: 0.7rem; opacity: 0.75; margin-right: 4px; }
            .message.flash { outline: 2px solid #d29922; outline-offset: 2px; }
            /* [5-7] 통합 라이프 커맨드 센터 (오른쪽 위젯 사이드바) */
            #life-panel {
                width: 310px; flex: 0 0 310px; background: var(--card-bg); border-left: 1px solid var(--border);
                display: flex; flex-direction: column; min-height: 0; transition: margin-right 0.2s;
            }
            #life-panel.collapsed { margin-right: -310px; }
            .lp-head { display: flex; align-items: center; gap: 8px; padding: 12px 12px 8px; }
            .lp-title { font-weight: 700; color: #fff; }
            #lp-date { flex: 1; font-size: 0.8rem; color: #8b949e; }
            .lp-scroll { flex: 1; overflow-y: auto; padding: 0 10px 12px; display: flex; flex-direction: column; gap: 10px; }
            .lc-card { background: var(--bg); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
            .lc-h { font-size: 0.8rem; font-weight: 700; color: #8b949e; margin-bottom: 6px; display: flex; align-items: center; gap: 6px; }
            .lc-badge { margin-left: auto; font-weight: 600; color: var(--accent); }
            .lc-body { font-size: 0.85rem; line-height: 1.45; }
            .lc-muted { color: #8b949e; font-size: 0.78rem; }
            .lc-big { font-size: 1.6rem; font-weight: 700; color: #fff; line-height: 1.1; }
            .lc-chip { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 0.72rem; font-weight: 600; margin-right: 4px; border: 1px solid currentColor; }
            .lc-row { display: flex; align-items: center; gap: 8px; padding: 4px 0; border-bottom: 1px solid #21262d; }
            .lc-row:last-child { border-bottom: none; }
            .lc-row .t { flex: 0 0 44px; font-variant-numeric: tabular-nums; color: #8b949e; font-size: 0.78rem; }
            .lc-row .s { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
            .lc-row.past { opacity: 0.45; }
            .lc-row.ongoing .s, .lc-row.next .s { color: #fff; font-weight: 600; }
            .lc-tag { font-size: 0.7rem; padding: 1px 6px; border-radius: 6px; background: rgba(88,166,255,0.15); color: var(--accent); white-space: nowrap; }
            .lc-add { display: flex; gap: 6px; margin-bottom: 6px; }
            .lc-add .tp-input { min-width: 0; padding: 6px 8px; font-size: 0.82rem; }
            .todo-row input[type=checkbox] { width: 15px; height: 15px; accent-color: #3fb950; cursor: pointer; flex: 0 0 auto; }
            .todo-row .s { white-space: normal; word-break: break-word; }
            .todo-row.done .s { text-decoration: line-through; color: #8b949e; }
            .todo-grip { cursor: grab; flex: 0 0 auto; padding: 2px 5px; color: #8b949e; border: 0; background: transparent; }
            .todo-row.drop-before { box-shadow: inset 0 2px #58a6ff; }
            .todo-row.drop-after { box-shadow: inset 0 -2px #58a6ff; }
            .todo-del { background: none; border: none; color: #8b949e; cursor: pointer; padding: 0 4px; font-size: 0.85rem; visibility: hidden; }
            .todo-row:hover .todo-del { visibility: visible; }
            .lc-bar { height: 6px; background: #21262d; border-radius: 999px; overflow: hidden; margin-top: 6px; }
            .lc-bar > div { height: 100%; background: var(--accent); width: 0; transition: width 0.8s linear; }
            .lc-btns { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
            .lc-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
            .lc-metric { background: var(--card-bg); border: 1px solid #21262d; border-radius: 8px; padding: 6px 8px; }
            .lc-metric .v { font-size: 1.05rem; font-weight: 700; color: #fff; }
            .lc-spark { display: flex; align-items: flex-end; gap: 3px; height: 28px; margin-top: 6px; }
            .lc-spark > div { flex: 1; background: rgba(88,166,255,0.45); border-radius: 2px 2px 0 0; min-height: 2px; }
            /*PIRU_AVATAR_CSS*/
            #piru-avatar h1 { line-height: 1.15; }
        </style>
    </head>
    <body>
        <header>
            <div class="title-area">
                <!--PIRU_AVATAR-->
                <span class="badge" id="conn-badge">Online</span>
                <!--PIRU_MODE_CHIP-->
            </div>
            <div style="display:flex;align-items:center;gap:8px;">
                <button id="tp-toggle" title="대화 스레드 패널 열기/접기" style="padding:6px 12px;font-size:0.82rem;background:#21262d;color:#c9d1d9;border:1px solid #30363d;">🗂️ 스레드</button>
                <button id="lp-toggle" title="오늘 일정·할 일·타이머·건강·날씨 커맨드 센터 열기/접기" style="padding:6px 12px;font-size:0.82rem;background:#21262d;color:#c9d1d9;border:1px solid #30363d;">🧭 커맨드 센터</button>
                <a href="/knowledge/graph" target="_blank" style="padding:6px 12px;font-size:0.82rem;background:#21262d;color:#79c0ff;border:1px solid #30363d;border-radius:8px;text-decoration:none;">🕸️ 지식 그래프</a>
                <a href="/monitor" target="_blank" style="padding:6px 12px;font-size:0.82rem;background:#21262d;color:#7ee787;border:1px solid #30363d;border-radius:8px;text-decoration:none;">📊 모니터</a>
                <button id="tts-toggle-btn" style="padding:6px 12px;font-size:0.82rem;background:#21262d;color:#c9d1d9;border:1px solid #30363d;">🔇 음성 OFF</button>
                <button id="new-chat-btn" style="padding:6px 12px;font-size:0.82rem;background:#21262d;color:#c9d1d9;border:1px solid #30363d;">🔄 새 대화</button>
            </div>
        </header>
        <!--PIRU_AVATAR_JS-->

        <div class="layout">
        <aside id="thread-panel">
            <div class="tp-head">
                <button class="tp-btn primary" id="new-thread-btn">＋ 새 스레드</button>
            </div>
            <div id="new-thread-form">
                <input class="tp-input" id="nt-title" placeholder="이름 (비우면 첫 메시지로 자동)" maxlength="60">
                <div style="display:flex;gap:6px;">
                    <select class="tp-select" id="nt-topic"></select>
                    <button class="tp-btn" id="nt-create">만들기</button>
                </div>
            </div>
            <div class="tp-search">
                <input class="tp-input" id="thread-search" type="search" placeholder="🔍 과거 대화 검색 (예: 도커 포트)">
                <select class="tp-select" id="search-topic" style="width:84px;" title="주제 필터"><option value="">전체</option></select>
            </div>
            <div id="thread-list"></div>
            <div id="search-results" style="display:none;"></div>
            <div class="tp-foot"><label><input type="checkbox" id="show-archived"> 📦 보관한 스레드도 보기</label></div>
        </aside>
        <div class="chat-col">
        <main>
            <div id="thread-bar">
                <span class="tb-title" id="tb-title">💬 통합 대화</span>
                <select class="tp-select" id="tb-topic" title="주제 변경"></select>
                <button class="tp-btn" id="tb-rename" title="이름 변경">✏️</button>
                <button class="tp-btn" id="tb-archive" title="보관 / 보관 해제">📦</button>
                <button class="tp-btn danger" id="tb-delete" title="스레드 영구 삭제">🗑️</button>
                <button class="tp-btn" id="tb-export-md" title="Markdown으로 내보내기">⬇️ MD</button>
                <button class="tp-btn" id="tb-export-pdf" title="PDF로 내보내기">📄 PDF</button>
            </div>
            <div id="chat-box">
                <div class="message piru-msg">
                    <div class="piru-label">피루 (Piru)</div>
                    반갑습니다. 중앙 허브 웹 대시보드가 정상 연결되었습니다. 무엇을 보필해 드릴까요?
                </div>
            </div>
        </main>

        <footer>
            <input type="file" id="file-input" style="display:none;" accept=".pdf,.png,.jpg,.jpeg,.webp,.txt,.md,.py,.json,.csv,.js,.ts,.html,.css,.sql,.yaml,.yml,.mp3,.wav,.m4a,.ogg,.webm,.flac,.aac">
            <button id="attach-btn" title="PDF · 이미지 · 코드 · 녹음(오디오) 파일 첨부" style="padding:10px 12px;background:#21262d;color:#c9d1d9;border:1px solid #30363d;">📎</button>
            <span id="file-badge" style="display:none;font-size:0.78rem;background:#1f6feb;color:#fff;padding:4px 8px;border-radius:6px;white-space:nowrap;"></span>
            <textarea id="user-input" rows="1" placeholder="피루에게 명령하거나 질문을 입력하세요... (Enter 전송 · Shift+Enter 줄바꿈 · 📎 첨부)" autofocus></textarea>
            <button id="stop-btn" style="display:none;background-color:#da3633;color:#fff;">중단</button>
            <button id="send-btn">전송</button>
        </footer>
        </div>
        <aside id="life-panel">
            <div class="lp-head">
                <span class="lp-title">🧭 오늘</span>
                <span id="lp-date"></span>
                <button class="tp-btn" id="lp-refresh" title="새로고침 (날씨 포함)">⟳</button>
            </div>
            <div class="lp-scroll">
                <section class="lc-card" id="lc-weather"><div class="lc-h">🌤️ 날씨<span class="lc-badge"></span></div><div class="lc-body lc-muted">불러오는 중...</div></section>
                <section class="lc-card" id="lc-calendar"><div class="lc-h">📅 오늘 일정<span class="lc-badge"></span></div><div class="lc-body lc-muted">불러오는 중...</div></section>
                <section class="lc-card" id="lc-todos">
                    <div class="lc-h">✅ 할 일<span class="lc-badge"></span></div>
                    <div class="lc-add">
                        <input class="tp-input" id="todo-input" placeholder="할 일 입력 후 Enter" maxlength="200">
                        <button class="tp-btn" id="todo-add">추가</button>
                        <button class="tp-btn" id="todo-time-order" type="button">시간순</button>
                    </div>
                    <div class="lc-body"></div>
                </section>
                <section class="lc-card" id="lc-focus"><div class="lc-h">🍅 집중 타이머<span class="lc-badge"></span></div><div class="lc-body"></div></section>
                <section class="lc-card" id="lc-health"><div class="lc-h">⌚ 워치 건강<span class="lc-badge"></span></div><div class="lc-body"></div></section>
                <section class="lc-card" id="lc-close"><div class="lc-h">🌙 하루 마감<span class="lc-badge"></span></div><div class="lc-body"></div></section>
            </div>
        </aside>
        </div>

        <script>
            const chatBox = document.getElementById("chat-box");
            const userInput = document.getElementById("user-input");
            const sendBtn = document.getElementById("send-btn");
            const stopBtn = document.getElementById("stop-btn");
            const connBadge = document.getElementById("conn-badge");
            const ttsToggleBtn = document.getElementById("tts-toggle-btn");
            const newChatBtn = document.getElementById("new-chat-btn");
            const attachBtn = document.getElementById("attach-btn");
            const fileInput = document.getElementById("file-input");
            const fileBadge = document.getElementById("file-badge");

            const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
            const fragmentToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
            if (fragmentToken) history.replaceState(null, "", location.pathname + location.search);
            const urlToken = new URLSearchParams(window.location.search).get("token") || fragmentToken || "";
            const wsQuery = urlToken ? `?token=${encodeURIComponent(urlToken)}` : "";
            const wsUrl = `${protocol}//${window.location.host}/ws/web_browser${wsQuery}`;
            const apiHeaders = urlToken ? { "Content-Type": "application/json", "Authorization": `Bearer ${urlToken}` } : { "Content-Type": "application/json" };
            if (window.PiruMode) PiruMode.init({ headers: () => apiHeaders });

            let ws = null;
            let currentPiruMsgElement = null;
            let currentPiruRawText = "";
            let thinkingElement = null;
            let pendingFile = null;
            let ttsEnabled = localStorage.getItem("piru_web_tts") === "1";

            function updateTtsBtn() {
                ttsToggleBtn.textContent = ttsEnabled ? "🔊 음성 ON" : "🔇 음성 OFF";
                ttsToggleBtn.style.borderColor = ttsEnabled ? "#58a6ff" : "#30363d";
            }
            updateTtsBtn();

            ttsToggleBtn.onclick = () => {
                ttsEnabled = !ttsEnabled;
                localStorage.setItem("piru_web_tts", ttsEnabled ? "1" : "0");
                updateTtsBtn();
            };

            // ---------------- [5-7] 주제별 대화 스레드 · 검색 · 내보내기 ----------------
            const DEVICE = "web_browser";
            const DEVICE_TAGS = { android_phone: "📱 폰", spotlight: "⌨️ 스팟라이트", telegram: "✈️ 텔레그램", discord: "🎮 디스코드", galaxy_watch: "⌚ 워치" };
            const threadPanel = document.getElementById("thread-panel");
            const threadListEl = document.getElementById("thread-list");
            const searchResultsEl = document.getElementById("search-results");
            const searchInput = document.getElementById("thread-search");
            const searchTopic = document.getElementById("search-topic");
            const showArchived = document.getElementById("show-archived");
            const tbTopic = document.getElementById("tb-topic");
            let threads = [];
            let activeThreadId = "main";
            let topicsLoaded = false;

            function withToken(url) {
                if (!urlToken) return url;
                return url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(urlToken);
            }
            async function api(path, opts) {
                const r = await fetch(withToken(path), Object.assign({ headers: apiHeaders }, opts || {}));
                const data = await r.json().catch(() => ({}));
                if (!r.ok) throw new Error(data.detail || ("HTTP " + r.status));
                return data;
            }
            function activeThread() { return threads.find((t) => t.id === activeThreadId) || { id: "main", title: "통합 대화", topic: "daily", topic_label: "💬 일상", is_main: true, archived: false }; }
            function relTime(ts) {
                const s = Date.now() / 1000 - ts;
                if (s < 60) return "방금";
                if (s < 3600) return Math.floor(s / 60) + "분 전";
                if (s < 86400) return Math.floor(s / 3600) + "시간 전";
                if (s < 86400 * 7) return Math.floor(s / 86400) + "일 전";
                const d = new Date(ts * 1000);
                return (d.getMonth() + 1) + "/" + d.getDate();
            }

            function fillTopicSelects(topics) {
                if (topicsLoaded) return;
                topicsLoaded = true;
                for (const t of topics) {
                    for (const sel of [document.getElementById("nt-topic"), searchTopic, tbTopic]) {
                        const o = document.createElement("option");
                        o.value = t.key; o.textContent = t.label;
                        sel.appendChild(o);
                    }
                }
                document.getElementById("nt-topic").value = "coding";
            }

            async function loadThreads() {
                try {
                    const data = await api("/threads?device=" + DEVICE + "&include_archived=" + (showArchived.checked ? "true" : "false"));
                    threads = data.threads || [];
                    fillTopicSelects(data.topics || []);
                    if (!threads.some((t) => t.id === activeThreadId)) activeThreadId = data.active || "main";
                    renderThreadList();
                    updateThreadBar();
                    return data;
                } catch (e) { console.warn("[Threads]", e); return null; }
            }

            function renderThreadList() {
                threadListEl.innerHTML = "";
                for (const t of threads) {
                    const item = document.createElement("div");
                    item.className = "th-item" + (t.id === activeThreadId ? " active" : "");
                    const icon = t.is_main ? "🏠" : t.topic_label.split(" ")[0];
                    item.innerHTML = '<div class="th-title">' + escapeHtml(icon + " " + t.title) + (t.archived ? " 📦" : "") + "</div>" +
                        '<div class="th-meta">' + escapeHtml(relTime(t.updated_ts) + " · " + t.message_count + "개" + (t.last_snippet ? " · " + t.last_snippet : "")) + "</div>";
                    item.onclick = () => switchThread(t.id);
                    threadListEl.appendChild(item);
                }
            }

            function updateThreadBar() {
                const t = activeThread();
                document.getElementById("tb-title").textContent = (t.is_main ? "🏠 " : t.topic_label.split(" ")[0] + " ") + t.title + (t.archived ? " (보관됨)" : "");
                tbTopic.value = t.topic;
                tbTopic.disabled = Boolean(t.is_main);
                for (const id of ["tb-rename", "tb-archive", "tb-delete"]) document.getElementById(id).style.display = t.is_main ? "none" : "";
                document.getElementById("tb-archive").textContent = t.archived ? "📤 보관 해제" : "📦";
                newChatBtn.title = "피루의 대화 맥락만 새로 시작합니다 (기록은 보관되어 검색·내보내기 가능)";
            }

            function renderMessage(m) {
                const div = document.createElement("div");
                div.dataset.mid = m.id;
                const tag = DEVICE_TAGS[m.device] ? '<span class="dev-tag">' + DEVICE_TAGS[m.device] + "</span>" : "";
                if (m.role === "user") {
                    div.className = "message user-msg";
                    div.innerHTML = tag + escapeHtml(m.text);
                } else {
                    div.className = "message piru-msg";
                    div.innerHTML = '<div class="piru-label">피루 (Piru)</div>' + renderSafeMarkdown(m.text);
                }
                return div;
            }

            async function loadThreadMessages(threadId, focusMid) {
                try {
                    let data = await api("/threads/" + threadId + "/messages?limit=300");
                    if (focusMid && !data.messages.some((m) => m.id === focusMid)) data = await api("/threads/" + threadId + "/messages?limit=2000");
                    if (threadId !== activeThreadId) return;
                    chatBox.innerHTML = "";
                    const ctxFrom = (data.thread && data.thread.context_from) || 0;
                    let dividerShown = false;
                    for (const m of data.messages) {
                        if (ctxFrom && !dividerShown && m.id > ctxFrom) {
                            const dv = document.createElement("div");
                            dv.className = "ctx-divider";
                            dv.textContent = "— 여기서부터 새 대화 (위 기록은 피루 맥락에서 제외 · 검색/내보내기 가능) —";
                            chatBox.appendChild(dv);
                            dividerShown = true;
                        }
                        chatBox.appendChild(renderMessage(m));
                    }
                    if (ctxFrom && !dividerShown && data.messages.length) {
                        const dv = document.createElement("div");
                        dv.className = "ctx-divider";
                        dv.textContent = "— 새 대화를 시작했습니다. 무엇을 도와드릴까요? —";
                        chatBox.appendChild(dv);
                    }
                    if (!data.messages.length) {
                        const t = activeThread();
                        chatBox.innerHTML = '<div class="message piru-msg"><div class="piru-label">피루 (Piru)</div>' +
                            (t.is_main ? "반갑습니다. 무엇을 보필해 드릴까요?" : escapeHtml("'" + t.title + "' 스레드입니다. 이 주제(" + t.topic_label + ")의 대화만 이어서 기억합니다.")) + "</div>";
                    }
                    const target = focusMid ? chatBox.querySelector('[data-mid="' + focusMid + '"]') : null;
                    if (target) {
                        target.scrollIntoView({ block: "center" });
                        target.classList.add("flash");
                        setTimeout(() => target.classList.remove("flash"), 2500);
                    } else {
                        chatBox.scrollTop = chatBox.scrollHeight;
                    }
                } catch (e) { console.warn("[Thread messages]", e); }
            }

            async function switchThread(threadId, focusMid) {
                if (sendBtn.disabled && threadId !== activeThreadId) { alert("피루가 답변하는 중입니다. 답변이 끝난 뒤 스레드를 바꿔 주세요."); return; }
                activeThreadId = threadId;
                renderThreadList();
                updateThreadBar();
                try { await api("/threads/" + threadId + "/activate", { method: "POST", body: JSON.stringify({ device: DEVICE }) }); } catch (e) {}
                await loadThreadMessages(threadId, focusMid);
                localStorage.setItem("piru_web_thread", threadId);
            }

            document.getElementById("new-thread-btn").onclick = () => {
                const f = document.getElementById("new-thread-form");
                f.classList.toggle("show");
                if (f.classList.contains("show")) document.getElementById("nt-title").focus();
            };
            async function createThreadFromForm() {
                const title = document.getElementById("nt-title").value.trim();
                const topic = document.getElementById("nt-topic").value;
                try {
                    const data = await api("/threads", { method: "POST", body: JSON.stringify({ title, topic, device: DEVICE, activate: true }) });
                    document.getElementById("nt-title").value = "";
                    document.getElementById("new-thread-form").classList.remove("show");
                    activeThreadId = data.thread.id;
                    await loadThreads();
                    await switchThread(data.thread.id);
                    userInput.focus();
                } catch (e) { alert("스레드 생성 실패: " + e.message); }
            }
            document.getElementById("nt-create").onclick = createThreadFromForm;
            document.getElementById("nt-title").onkeydown = (e) => { if (e.key === "Enter") createThreadFromForm(); };

            tbTopic.onchange = async () => {
                try { await api("/threads/" + activeThreadId + "/update", { method: "POST", body: JSON.stringify({ topic: tbTopic.value }) }); await loadThreads(); }
                catch (e) { alert(e.message); }
            };
            document.getElementById("tb-rename").onclick = async () => {
                const t = activeThread();
                const name = prompt("스레드 이름", t.title);
                if (!name || !name.trim()) return;
                try { await api("/threads/" + t.id + "/update", { method: "POST", body: JSON.stringify({ title: name.trim() }) }); await loadThreads(); }
                catch (e) { alert(e.message); }
            };
            document.getElementById("tb-archive").onclick = async () => {
                const t = activeThread();
                try {
                    await api("/threads/" + t.id + "/update", { method: "POST", body: JSON.stringify({ archived: !t.archived }) });
                    if (!t.archived) { activeThreadId = "main"; await loadThreads(); await switchThread("main"); }
                    else await loadThreads();
                } catch (e) { alert(e.message); }
            };
            document.getElementById("tb-delete").onclick = async () => {
                const t = activeThread();
                if (!confirm("'" + t.title + "' 스레드와 메시지 " + t.message_count + "개를 영구 삭제할까요? 되돌릴 수 없습니다. (보관만 하려면 📦)")) return;
                try {
                    await api("/threads/" + t.id, { method: "DELETE" });
                    activeThreadId = "main";
                    await loadThreads();
                    await switchThread("main");
                } catch (e) { alert(e.message); }
            };
            function downloadExport(fmt) {
                const a = document.createElement("a");
                a.href = withToken("/threads/" + activeThreadId + "/export?format=" + fmt);
                a.target = "_blank";
                a.rel = "noopener";
                document.body.appendChild(a);
                a.click();
                a.remove();
            }
            document.getElementById("tb-export-md").onclick = () => downloadExport("md");
            document.getElementById("tb-export-pdf").onclick = () => downloadExport("pdf");

            // 검색: 키워드 하이라이트는 정규식 없이 indexOf로 (특수문자 안전)
            function highlight(text, query) {
                const kws = query.split(" ").map((k) => k.trim().toLowerCase()).filter(Boolean);
                const low = text.toLowerCase();
                const marks = [];
                for (const k of kws) {
                    let i = low.indexOf(k);
                    while (i >= 0) { marks.push([i, i + k.length]); i = low.indexOf(k, i + k.length); }
                }
                marks.sort((a, b) => a[0] - b[0]);
                let out = "", pos = 0;
                for (const [s, e] of marks) {
                    if (s < pos) continue;
                    out += escapeHtml(text.slice(pos, s)) + "<mark>" + escapeHtml(text.slice(s, e)) + "</mark>";
                    pos = e;
                }
                return out + escapeHtml(text.slice(pos));
            }
            let searchTimer = null;
            let searchSeq = 0;
            async function runSearch() {
                const seq = ++searchSeq; // 늦게 도착한 이전 검색 응답이 최신 결과를 덮어쓰지 않도록
                const q = searchInput.value.trim();
                if (!q) { searchResultsEl.style.display = "none"; searchResultsEl.innerHTML = ""; threadListEl.style.display = ""; return; }
                try {
                    const data = await api("/threads/search?q=" + encodeURIComponent(q) + (searchTopic.value ? "&topic=" + searchTopic.value : "") + "&limit=60");
                    if (seq !== searchSeq) return;
                    threadListEl.style.display = "none";
                    searchResultsEl.style.display = "";
                    searchResultsEl.innerHTML = '<div class="th-meta" style="padding:4px 10px 8px;">검색 결과 ' + data.results.length + "건" + (data.results.length >= 60 ? " (최신 60건)" : "") + "</div>";
                    if (!data.results.length) searchResultsEl.innerHTML += '<div class="th-meta" style="padding:4px 10px;">일치하는 대화가 없습니다.</div>';
                    for (const r of data.results) {
                        const item = document.createElement("div");
                        item.className = "sr-item";
                        item.innerHTML = '<div class="th-meta">' + escapeHtml(r.topic_label.split(" ")[0] + " " + r.title + " · " + r.time + " · " + (r.role === "user" ? "나" : "피루")) + "</div>" +
                            '<div style="font-size:0.84rem;margin-top:3px;line-height:1.45;">' + highlight(r.snippet, q) + "</div>";
                        item.onclick = () => switchThread(r.thread_id, r.id);
                        searchResultsEl.appendChild(item);
                    }
                } catch (e) { console.warn("[Search]", e); }
            }
            searchInput.oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 300); };
            searchTopic.onchange = runSearch;
            showArchived.onchange = loadThreads;

            const tpToggle = document.getElementById("tp-toggle");
            function applyPanelState() {
                const collapsed = localStorage.getItem("piru_thread_panel") === "closed" || (localStorage.getItem("piru_thread_panel") === null && window.innerWidth < 900);
                threadPanel.classList.toggle("collapsed", collapsed);
            }
            tpToggle.onclick = () => {
                const nowCollapsed = !threadPanel.classList.contains("collapsed");
                localStorage.setItem("piru_thread_panel", nowCollapsed ? "closed" : "open");
                applyPanelState();
            };
            applyPanelState();

            // ---------------- [5-7] 통합 라이프 커맨드 센터 ----------------
            const lifePanel = document.getElementById("life-panel");
            const todoInput = document.getElementById("todo-input");
            let lifeData = null;
            let lifeClockOffset = 0;
            let lifeLoading = false;
            let lifeReloadQueued = false;
            const PM_COLORS = { "좋음": "#3fb950", "보통": "#58a6ff", "나쁨": "#d29922", "매우나쁨": "#f85149" };
            const STEP_GOAL = 7500;

            function cardBody(id) { return document.querySelector("#" + id + " .lc-body"); }
            function cardBadge(id, text) { document.querySelector("#" + id + " .lc-badge").textContent = text || ""; }
            function pad2(n) { return String(n).padStart(2, "0"); }
            function fmtClock(sec) {
                sec = Math.max(0, Math.round(sec));
                const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
                return h ? h + ":" + pad2(m) + ":" + pad2(s) : pad2(m) + ":" + pad2(s);
            }
            function serverNow() { return Date.now() / 1000 + lifeClockOffset; }
            function untilText(ts) {
                const m = Math.round((ts - serverNow()) / 60);
                if (m <= 0) return "곧";
                if (m < 60) return m + "분 후";
                return Math.floor(m / 60) + "시간 " + (m % 60 ? (m % 60) + "분 " : "") + "후";
            }

            async function loadLife(refreshWeather) {
                if (lifeLoading) { lifeReloadQueued = true; return; }
                lifeLoading = true;
                try {
                    const d = await api("/command-center" + (refreshWeather ? "?refresh_weather=true" : ""));
                    lifeClockOffset = d.server_time - Date.now() / 1000;
                    lifeData = d;
                    renderLife();
                } catch (e) { console.warn("[CommandCenter]", e); }
                finally {
                    lifeLoading = false;
                    if (lifeReloadQueued) { lifeReloadQueued = false; setTimeout(() => loadLife(false), 300); }
                }
            }

            function renderLife() {
                if (!lifeData) return;
                document.getElementById("lp-date").textContent = lifeData.today || "";
                for (const [fn, key, id] of [[renderWeather, "weather", "lc-weather"], [renderCalendar, "calendar", "lc-calendar"], [renderTodos, "todos", "lc-todos"],
                                            [renderFocus, "timers", "lc-focus"], [renderHealth, "health", "lc-health"], [renderDailyClose, "daily_close", "lc-close"]]) {
                    const part = lifeData[key] || {};
                    if (part.error) {
                        if (key === "todos") {
                            if (todoDrag !== null) continue;
                            todoRendered = null;
                        }
                        cardBody(id).innerHTML = '<span class="lc-muted">⚠️ ' + escapeHtml(part.error) + "</span>";
                        continue;
                    }
                    try { fn(part); } catch (e) { cardBody(id).innerHTML = '<span class="lc-muted">표시 오류</span>'; console.warn(e); }
                }
                tickLife();
            }

            function renderWeather(w) {
                const body = cardBody("lc-weather");
                if (!w.available) { body.innerHTML = '<span class="lc-muted">' + escapeHtml(w.message || "날씨 정보 없음") + "</span>"; cardBadge("lc-weather", ""); return; }
                cardBadge("lc-weather", w.location || "");
                const chip = (label, grade) => grade ? '<span class="lc-chip" style="color:' + (PM_COLORS[grade] || "#8b949e") + '">' + label + " " + escapeHtml(grade) + "</span>" : "";
                body.innerHTML =
                    '<div style="display:flex;align-items:baseline;gap:8px;"><span class="lc-big">' + escapeHtml(String(w.temperature_c)) + "°</span>" +
                    "<span>" + escapeHtml(w.condition || "") + '</span><span class="lc-muted">체감 ' + escapeHtml(String(w.feels_like_c)) + "°</span></div>" +
                    '<div class="lc-muted" style="margin:3px 0 5px;">최고 ' + escapeHtml(String(w.today_max_c)) + "° · 최저 " + escapeHtml(String(w.today_min_c)) + "° · 강수 " + escapeHtml(String(w.rain_probability_percent)) + "% · 습도 " + escapeHtml(String(w.humidity_percent)) + "%</div>" +
                    chip("미세", w.pm10_grade) + chip("초미세", w.pm2_5_grade) +
                    (w.stale ? '<div class="lc-muted" style="margin-top:4px;">⚠️ 최신 조회 실패 — ' + escapeHtml(w.fetched_at || "") + " 값</div>" : "");
            }

            function renderCalendar(c) {
                const body = cardBody("lc-calendar");
                if (!c.connected) { cardBadge("lc-calendar", ""); body.innerHTML = '<span class="lc-muted">캘린더 HUD가 아직 일정을 동기화하지 않았습니다. 구글 캘린더 연동 후 데스크탑 HUD를 켜 두면 여기에 표시됩니다.</span>'; return; }
                const evs = c.events || [];
                cardBadge("lc-calendar", evs.length ? evs.length + "개" : "");
                if (!evs.length) { body.innerHTML = '<span class="lc-muted">오늘 남은 일정이 없습니다. 여유로운 하루 되세요 ☕</span>'; return; }
                const nextTs = c.next ? c.next.start_ts : null;
                let html = "";
                for (const e of evs.slice(0, 8)) {
                    const isNext = nextTs && e.start_ts === nextTs;
                    const cls = e.status === "past" ? "past" : e.status === "ongoing" ? "ongoing" : isNext ? "next" : "";
                    const tag = e.status === "ongoing" ? '<span class="lc-tag">진행 중</span>' : isNext ? '<span class="lc-tag" data-until="' + e.start_ts + '"></span>' : "";
                    html += '<div class="lc-row ' + cls + '"><span class="t">' + escapeHtml(e.time) + '</span><span class="s" title="' + escapeHtml(e.summary) + '">' + escapeHtml(e.summary) + "</span>" + tag + "</div>";
                }
                if (evs.length > 8) html += '<div class="lc-muted">+ ' + (evs.length - 8) + "개 더</div>";
                html += '<div class="lc-muted" style="margin-top:4px;">HUD 동기화 ' + escapeHtml(c.updated_at || "") + "</div>";
                body.innerHTML = html;
            }

            let todoDrag = null;
            let todoSaving = false;
            let todoRendered = null;
            const todoBody = cardBody("lc-todos");

            function renderTodos(t) {
                if (todoDrag !== null) return;
                const body = cardBody("lc-todos");
                const pending = t.pending || [], done = t.done_today || [];
                cardBadge("lc-todos", pending.length + "개 남음" + (done.length ? " · 오늘 " + done.length + "개 완료" : ""));
                let html = "";
                for (const it of pending) {
                    html += '<div class="lc-row todo-row" data-pending-id="' + it.id + '"><button type="button" draggable="true" class="todo-grip" title="끌어서 이동하거나 위·아래 방향키 사용" aria-label="할 일 순서 이동">☰</button><input type="checkbox" data-todo="toggle" data-id="' + it.id + '" title="완료"><span class="s">' + escapeHtml(it.task) +
                        '</span><button class="todo-del" data-todo="delete" data-id="' + it.id + '" title="삭제">✕</button></div>';
                }
                for (const it of done.slice(-5)) {
                    html += '<div class="lc-row todo-row done"><input type="checkbox" checked data-todo="toggle" data-id="' + it.id + '" title="완료 취소"><span class="s">' + escapeHtml(it.task) +
                        '</span><button class="todo-del" data-todo="delete" data-id="' + it.id + '" title="삭제">✕</button></div>';
                }
                if (html === todoRendered && body.childElementCount) return;
                todoRendered = html;
                body.innerHTML = html || '<span class="lc-muted">할 일이 없습니다. 위 칸에 적거나 채팅으로 "할 일에 ~ 추가해줘"라고 말씀하세요.</span>';
            }

            async function todoAction(action, id, task, target_id = null, after = false, restoreFocus = false) {
                if (todoSaving) return;
                todoSaving = true;
                try {
                    const res = await api("/command-center/todo", { method: "POST", body: JSON.stringify({ action, id, task: task || "", target_id, after }) });
                    lifeData.todos = res;
                    renderTodos(res);
                    if (restoreFocus) todoBody.querySelector('[data-pending-id="' + id + '"] .todo-grip')?.focus();
                } catch (e) { alert("할 일 처리 실패: " + e.message); loadLife(false); }
                finally { todoSaving = false; }
            }
            function clearTodoDrop() {
                todoBody.querySelector(".drop-before, .drop-after")?.classList.remove("drop-before", "drop-after");
            }
            todoBody.addEventListener("dragstart", (ev) => {
                const grip = ev.target.closest(".todo-grip");
                if (!grip || todoSaving) { ev.preventDefault(); return; }
                todoDrag = Number(grip.closest("[data-pending-id]").dataset.pendingId);
                ev.dataTransfer.setData("text/plain", String(todoDrag));
                ev.dataTransfer.effectAllowed = "move";
            });
            todoBody.addEventListener("dragover", (ev) => {
                if (todoDrag === null) return;
                ev.preventDefault();
                ev.dataTransfer.dropEffect = "move";
                clearTodoDrop();
                const target = ev.target.closest("[data-pending-id]");
                if (!target || Number(target.dataset.pendingId) === todoDrag) return;
                const bounds = target.getBoundingClientRect();
                target.classList.add(ev.clientY >= bounds.top + bounds.height / 2 ? "drop-after" : "drop-before");
            });
            todoBody.addEventListener("drop", (ev) => {
                if (todoDrag === null) return;
                ev.preventDefault();
                const source = todoDrag;
                const target = todoBody.querySelector(".drop-before, .drop-after");
                todoDrag = null;
                if (!target) return;
                const after = target.classList.contains("drop-after");
                clearTodoDrop();
                todoAction("move", source, "", Number(target.dataset.pendingId), after);
            });
            todoBody.addEventListener("dragend", () => { todoDrag = null; clearTodoDrop(); });
            todoBody.addEventListener("keydown", (ev) => {
                if (!ev.target.matches(".todo-grip") || !["ArrowUp", "ArrowDown"].includes(ev.key)) return;
                ev.preventDefault();
                const row = ev.target.closest("[data-pending-id]");
                const after = ev.key === "ArrowDown";
                const target = after ? row.nextElementSibling : row.previousElementSibling;
                if (target?.dataset.pendingId) todoAction("move", Number(row.dataset.pendingId), "",
                    Number(target.dataset.pendingId), after, true);
            });
            document.getElementById("todo-time-order").onclick = () => todoAction("time_order");
            cardBody("lc-todos").addEventListener("click", (ev) => {
                const el = ev.target.closest("[data-todo]");
                if (!el) return;
                const id = Number(el.dataset.id);
                if (el.dataset.todo === "delete") {
                    const row = el.closest(".todo-row");
                    const name = row ? row.querySelector(".s").textContent : "";
                    if (!confirm("'" + name + "' 할 일을 삭제할까요?")) return;
                    todoAction("delete", id);
                } else {
                    todoAction("toggle", id);
                }
            });
            async function addTodoFromInput() {
                if (todoSaving) return;
                const v = todoInput.value.trim();
                if (!v) return;
                todoInput.value = "";
                await todoAction("add", null, v);
                todoInput.focus();
            }
            document.getElementById("todo-add").onclick = addTodoFromInput;
            todoInput.onkeydown = (e) => { if (e.key === "Enter" && !e.isComposing) addTodoFromInput(); };

            function renderFocus(tm) {
                const body = cardBody("lc-focus");
                const timers = tm.timers || [];
                const pomo = timers.find((x) => x.kind === "focus") || timers.find((x) => x.kind === "break");
                const others = timers.filter((x) => x.kind === "timer");
                const dw = tm.deep_work || {};
                cardBadge("lc-focus", dw.active ? "🛡️ 딥 워크 ON" : "");
                let html = "";
                if (pomo) {
                    const label = pomo.kind === "focus" ? "🎯 집중 중" : "☕ 휴식 중";
                    html += '<div style="display:flex;align-items:baseline;gap:8px;"><span class="lc-big" data-exp="' + pomo.expires_at + '"></span><span>' + label + "</span></div>" +
                        '<div class="lc-muted">' + escapeHtml(pomo.memo) + "</div>" +
                        (pomo.started_at ? '<div class="lc-bar"><div data-start="' + pomo.started_at + '" data-end="' + pomo.expires_at + '"></div></div>' : "") +
                        '<div class="lc-btns"><button class="tp-btn danger" data-timer="cancel_pomodoro">⏹ 뽀모도로 종료</button></div>';
                } else {
                    html += '<div class="lc-muted">집중을 시작하면 딥 워크 차단(방해 창 최소화·알림 음소거)이 함께 켜집니다.</div>' +
                        '<div class="lc-btns"><button class="tp-btn" data-timer="pomodoro" data-min="25" data-brk="5">🍅 25분 집중</button>' +
                        '<button class="tp-btn" data-timer="pomodoro" data-min="50" data-brk="10">🔥 50분 집중</button></div>';
                }
                for (const t of others) {
                    html += '<div class="lc-row"><span class="s">⏰ ' + escapeHtml(t.memo) + '</span><span class="lc-tag" data-exp="' + t.expires_at + '"></span>' +
                        '<button class="todo-del" style="visibility:visible" data-timer="cancel" data-id="' + escapeHtml(t.id) + '" title="취소">✕</button></div>';
                }
                if (tm.message) html += '<div class="lc-muted" style="margin-top:4px;">' + escapeHtml(tm.message) + "</div>";
                body.innerHTML = html;
            }
            cardBody("lc-focus").addEventListener("click", async (ev) => {
                const el = ev.target.closest("[data-timer]");
                if (!el) return;
                const action = el.dataset.timer;
                if (action === "cancel_pomodoro" && !confirm("진행 중인 뽀모도로를 종료할까요?")) return;
                el.disabled = true;
                try {
                    const res = await api("/command-center/timer", { method: "POST", body: JSON.stringify({
                        action, minutes: Number(el.dataset.min || 25), break_minutes: Number(el.dataset.brk || 5), timer_id: el.dataset.id || "" }) });
                    lifeData.timers = res;
                    renderFocus(res);
                    tickLife();
                } catch (e) { alert("타이머 처리 실패: " + e.message); el.disabled = false; }
            });

            function renderHealth(h) {
                const body = cardBody("lc-health");
                if (!h.available) { cardBadge("lc-health", ""); body.innerHTML = '<span class="lc-muted">워치 데이터가 아직 없습니다. 워치 앱 연동 또는 채팅으로 "오늘 걸음 수 7500보 기록해줘"라고 말씀하세요.</span>'; return; }
                cardBadge("lc-health", h.is_today ? (h.updated_at || "").slice(11, 16) + " 갱신" : "");
                const v = (x, unit) => (x === null || x === undefined) ? "-" : escapeHtml(String(x)) + (unit || "");
                const stepPct = h.steps ? Math.min(100, Math.round(h.steps / STEP_GOAL * 100)) : 0;
                let html = '<div class="lc-grid">' +
                    '<div class="lc-metric"><div class="lc-muted">👣 걸음</div><div class="v">' + (h.steps ? Number(h.steps).toLocaleString() : "-") + '</div><div class="lc-bar"><div style="width:' + stepPct + '%;background:#3fb950;"></div></div></div>' +
                    '<div class="lc-metric"><div class="lc-muted">❤️ 심박</div><div class="v">' + v(h.heart_rate_bpm, " bpm") + "</div></div>" +
                    '<div class="lc-metric"><div class="lc-muted">😴 수면</div><div class="v">' + v(h.sleep_score, "점") + '</div><div class="lc-muted">' + v(h.sleep_hours, "시간") + "</div></div>" +
                    '<div class="lc-metric"><div class="lc-muted">😣 스트레스</div><div class="v">' + v(h.stress_level) + "</div></div></div>";
                const week = (h.steps_week || []).filter((d) => d.steps);
                if (week.length > 1) {
                    const max = Math.max(...week.map((d) => d.steps));
                    html += '<div class="lc-spark" title="최근 걸음 수">' + week.map((d) => '<div title="' + escapeHtml(d.date + " · " + d.steps + "보") + '" style="height:' + Math.max(6, Math.round(d.steps / max * 100)) + '%"></div>').join("") + "</div>";
                }
                if (!h.is_today) html += '<div class="lc-muted" style="margin-top:4px;">오늘 데이터 없음 · 마지막 기록 ' + escapeHtml(h.updated_at || "") + "</div>";
                body.innerHTML = html;
            }

            function renderDailyClose(d) {
                const body = cardBody("lc-close");
                cardBadge("lc-close", d.today_logged ? "✅ 오늘 완료" : "");
                let html = "";
                if (d.last) {
                    html += '<div class="lc-muted">' + escapeHtml((d.today_logged ? "오늘" : d.last.date) + " 기록") + '</div><div style="white-space:pre-wrap;max-height:90px;overflow:hidden;">' + escapeHtml(d.last.content) + "</div>";
                } else {
                    html += '<div class="lc-muted">아직 하루 마감 기록이 없습니다. 1분이면 끝나요.</div>';
                }
                if (!d.today_logged) {
                    html += '<div class="lc-btns"><button class="tp-btn' + (d.suggest ? " primary" : "") + '" id="daily-close-btn">🌙 오늘 하루 마감하기</button></div>';
                }
                body.innerHTML = html;
                const b = document.getElementById("daily-close-btn");
                if (b) b.onclick = () => { userInput.value = "오늘 하루 마감"; sendMessage(); };
            }

            // 1초마다 카운트다운·진행률·'N분 후' 갱신, 타이머가 끝나면 서버 상태 재조회
            let lifeExpiredReload = false;
            function tickLife() {
                const now = serverNow();
                let expired = false;
                lifePanel.querySelectorAll("[data-exp]").forEach((el) => {
                    const left = Number(el.dataset.exp) - now;
                    el.textContent = fmtClock(left);
                    if (left <= 0) expired = true;
                });
                lifePanel.querySelectorAll("[data-start][data-end]").forEach((el) => {
                    const s = Number(el.dataset.start), e = Number(el.dataset.end);
                    el.style.width = Math.max(0, Math.min(100, (now - s) / Math.max(1, e - s) * 100)) + "%";
                });
                lifePanel.querySelectorAll("[data-until]").forEach((el) => { el.textContent = untilText(Number(el.dataset.until)); });
                if (expired && !lifeExpiredReload) {
                    lifeExpiredReload = true;
                    setTimeout(() => { lifeExpiredReload = false; loadLife(false); }, 1500);
                }
            }
            setInterval(tickLife, 1000);
            setInterval(() => { if (document.visibilityState === "visible") loadLife(false); }, 60000);
            document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") loadLife(false); });
            document.getElementById("lp-refresh").onclick = () => loadLife(true);

            const lpToggle = document.getElementById("lp-toggle");
            function applyLifePanelState() {
                const saved = localStorage.getItem("piru_life_panel");
                lifePanel.classList.toggle("collapsed", saved === "closed" || (saved === null && window.innerWidth < 1200));
            }
            lpToggle.onclick = () => {
                localStorage.setItem("piru_life_panel", lifePanel.classList.contains("collapsed") ? "open" : "closed");
                applyLifePanelState();
            };
            applyLifePanelState();
            loadLife(false);

            async function loadHistory() {
                const data = await loadThreads();
                const saved = localStorage.getItem("piru_web_thread");
                const start = (data && data.active && data.active !== "main") ? data.active : (saved && threads.some((t) => t.id === saved) ? saved : "main");
                await switchThread(start);
            }

            newChatBtn.onclick = async () => {
                await fetch("/history/clear", { method: "POST", headers: apiHeaders, body: JSON.stringify({ session_id: "web_browser" }) });
                await loadThreadMessages(activeThreadId);
            };

            attachBtn.onclick = () => fileInput.click();
            fileInput.onchange = () => {
                const f = fileInput.files && fileInput.files[0];
                if (!f) return;
                if (f.size > 12 * 1024 * 1024) {
                    alert("파일 크기는 12MB 이하만 첨부할 수 있습니다.");
                    fileInput.value = "";
                    return;
                }
                pendingFile = f;
                fileBadge.textContent = `📄 ${f.name.slice(0, 18)} ✕`;
                fileBadge.style.display = "inline-block";
            };
            fileBadge.onclick = () => {
                pendingFile = null;
                fileInput.value = "";
                fileBadge.style.display = "none";
            };

            function escapeHtml(str) {
                return String(str)
                    .replace(/&/g, "&amp;")
                    .replace(/</g, "&lt;")
                    .replace(/>/g, "&gt;")
                    .replace(/"/g, "&quot;");
            }

            function renderSafeMarkdown(raw) {
                let safe = escapeHtml(raw);
                safe = safe.replace(/`([^`]+)`/g, '<code style="background:#0d1117;padding:2px 5px;border-radius:4px;color:#79c0ff;">$1</code>');
                safe = safe.replace(/\\*\\*([^*]+)\\*\\*/g, '<strong>$1</strong>');
                safe = safe.replace(/\\*([^*\\n]+)\\*/g, '<em>$1</em>');
                safe = safe.replace(/\\n/g, '<br>');
                return safe;
            }

            function appendProactiveCard(title, bodyText, source) {
                const card = document.createElement("div");
                card.className = "message piru-msg";
                card.style.borderColor = "#d29922";
                card.style.backgroundColor = "rgba(210, 153, 34, 0.10)";
                const label = `<div class="piru-label" style="color:#e3b341;">🔔 ${escapeHtml(title)} (${escapeHtml(source)})</div>`;
                card.innerHTML = label + renderSafeMarkdown(bodyText);
                chatBox.appendChild(card);
                chatBox.scrollTop = chatBox.scrollHeight;
            }

            function connectWebSocket() {
                ws = new WebSocket(wsUrl);

                ws.onopen = () => {
                    console.log("[Piru WebSocket] 서버 연결 성공");
                    if (connBadge) {
                        connBadge.textContent = "Online";
                        connBadge.style.color = "#3fb950";
                    }
                };

                ws.onmessage = (event) => {
                    const data = JSON.parse(event.data);

                    if (data.type === "mode") {
                        if (window.PiruMode) PiruMode.apply(data);
                        return;
                    }
                    if (data.type === "presence") {
                        if (window.PiruAvatar) PiruAvatar.apply(data);
                        return;
                    }

                    if (data.type === "proactive_event") {
                        const p = data.payload || {};
                        const title = p.title || (data.topic === "subagent.completed" ? "백그라운드 워커 완료" : "피루 능동 알림");
                        const body = p.message || p.summary || JSON.stringify(p);
                        appendProactiveCard(title, body, data.source || "EventBus");
                        loadLife(false);
                        return;
                    }

                    if (thinkingElement && (data.type === "stream_chunk" || data.type === "stream_end")) {
                        thinkingElement.remove();
                        thinkingElement = null;
                    }

                    if (data.type === "stream_chunk") {
                        if (!currentPiruMsgElement) {
                            currentPiruMsgElement = document.createElement("div");
                            currentPiruMsgElement.className = "message piru-msg";
                            currentPiruRawText = "";
                            chatBox.appendChild(currentPiruMsgElement);
                        }
                        currentPiruRawText += data.chunk;
                        currentPiruMsgElement.innerHTML = `<div class="piru-label">피루 (Piru)</div>` + renderSafeMarkdown(currentPiruRawText);
                        chatBox.scrollTop = chatBox.scrollHeight;
                    } else if (data.type === "stream_end") {
                        const spokenText = currentPiruRawText;
                        currentPiruMsgElement = null;
                        currentPiruRawText = "";
                        sendBtn.disabled = false;
                        userInput.disabled = false;
                        stopBtn.style.display = "none";
                        userInput.focus();
                        loadThreads(); // 자동 제목·최근 순서·메시지 수 갱신
                        loadLife(false); // 채팅으로 추가한 할 일·타이머 등 위젯 즉시 반영
                        if (window.PiruAvatar) PiruAvatar.clearHint();
                        if (ttsEnabled && spokenText.trim()) {
                            fetch("/tts/speak", { method: "POST", headers: apiHeaders, body: JSON.stringify({ text: spokenText }) }).catch(() => {});
                        }
                    }
                };

                ws.onerror = (err) => {
                    console.error("[Piru WebSocket Error]:", err);
                };

                ws.onclose = () => {
                    console.warn("[Piru WebSocket] 연결 종료됨 -> 3초 후 자동 재연결 시도");
                    if (window.PiruAvatar) PiruAvatar.offline();
                    if (connBadge) {
                        connBadge.textContent = "Reconnecting...";
                        connBadge.style.color = "#d29922";
                    }
                    setTimeout(connectWebSocket, 3000);
                };
            }

            loadHistory();
            connectWebSocket();

            async function sendMessage() {
                const text = userInput.value.trim();
                if (!text && !pendingFile) return;
                if (window.PiruAvatar) PiruAvatar.hint(pendingFile ? "tool" : "thinking", pendingFile ? "📎 첨부 파일 분석 중" : "");

                if (pendingFile) {
                    const fileToSend = pendingFile;
                    pendingFile = null;
                    fileInput.value = "";
                    fileBadge.style.display = "none";

                    const userDiv = document.createElement("div");
                    userDiv.className = "message user-msg";
                    userDiv.textContent = `📎 [${fileToSend.name}] ${text || "핵심 내용을 분석해 주세요."}`;
                    chatBox.appendChild(userDiv);

                    thinkingElement = document.createElement("div");
                    thinkingElement.className = "message piru-msg thinking-indicator";
                    thinkingElement.innerHTML = `<div class="piru-label">피루 (Piru)</div>첨부 파일 '${escapeHtml(fileToSend.name)}'을 분석 중입니다...`;
                    chatBox.appendChild(thinkingElement);
                    chatBox.scrollTop = chatBox.scrollHeight;

                    sendBtn.disabled = true;
                    userInput.disabled = true;
                    userInput.value = "";
                    resizeInput();

                    try {
                        const b64 = await new Promise((resolve, reject) => {
                            const reader = new FileReader();
                            reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
                            reader.onerror = reject;
                            reader.readAsDataURL(fileToSend);
                        });
                        const resp = await fetch("/chat/attachment", {
                            method: "POST",
                            headers: apiHeaders,
                            body: JSON.stringify({
                                filename: fileToSend.name,
                                mime_type: fileToSend.type || "application/octet-stream",
                                data_base64: b64,
                                prompt: text,
                                session_id: "web_browser",
                                thread_id: activeThreadId
                            })
                        });
                        const data = await resp.json();
                        if (thinkingElement) { thinkingElement.remove(); thinkingElement = null; } if (window.PiruAvatar) PiruAvatar.clearHint();
                        const replyDiv = document.createElement("div");
                        replyDiv.className = "message piru-msg";
                        replyDiv.innerHTML = `<div class="piru-label">피루 (Piru)</div>` + renderSafeMarkdown(data.reply || data.detail || "분석 완료");
                        chatBox.appendChild(replyDiv);
                        chatBox.scrollTop = chatBox.scrollHeight;
                        if (ttsEnabled && data.reply) {
                            fetch("/tts/speak", { method: "POST", headers: apiHeaders, body: JSON.stringify({ text: data.reply }) }).catch(() => {});
                        }
                    } catch (err) {
                        if (thinkingElement) { thinkingElement.remove(); thinkingElement = null; } if (window.PiruAvatar) PiruAvatar.clearHint();
                        alert("파일 분석 중 오류가 발생했습니다: " + err);
                    } finally {
                        sendBtn.disabled = false;
                        userInput.disabled = false;
                        userInput.focus();
                    }
                    return;
                }

                if (!ws || ws.readyState !== WebSocket.OPEN) {
                    alert("피루 서버와 재연결 중입니다. 잠시 후 다시 시도해 주세요.");
                    return;
                }

                // 사용자 메시지 화면 출력
                const userDiv = document.createElement("div");
                userDiv.className = "message user-msg";
                userDiv.textContent = text;
                chatBox.appendChild(userDiv);

                // '생각 중...' 로딩 표시
                thinkingElement = document.createElement("div");
                thinkingElement.className = "message piru-msg thinking-indicator";
                thinkingElement.innerHTML = `<div class="piru-label">피루 (Piru)</div>피루가 확인 중입니다...`;
                chatBox.appendChild(thinkingElement);

                chatBox.scrollTop = chatBox.scrollHeight;

                // 전송 중 입력창 잠금 방지 (자연스러운 UX)
                sendBtn.disabled = true;
                userInput.disabled = true;
                stopBtn.style.display = "inline-block";

                // 웹소켓 메시지 전송
                ws.send(JSON.stringify({ message: text, thread_id: activeThreadId }));
                userInput.value = "";
                resizeInput();
                currentPiruMsgElement = null;
            }

            stopBtn.onclick = () => {
                if (thinkingElement) { thinkingElement.remove(); thinkingElement = null; } if (window.PiruAvatar) PiruAvatar.clearHint();
                currentPiruMsgElement = null;
                currentPiruRawText = "";
                sendBtn.disabled = false;
                userInput.disabled = false;
                stopBtn.style.display = "none";
                if (ws && ws.readyState === WebSocket.OPEN) {
                    ws.close();
                }
                userInput.focus();
            };

            function resizeInput() {
                userInput.style.height = "auto";
                userInput.style.height = Math.min(userInput.scrollHeight, 112) + "px";
            }
            userInput.oninput = resizeInput;
            sendBtn.onclick = sendMessage;
            userInput.onkeydown = (e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
                    e.preventDefault();
                    sendMessage();
                }
            };
        </script>
    </body>
    </html>
    """

class ChatRequest(BaseModel):
    message: str
    session_id: str = "default_device"
    target_device: Optional[str] = None

class PreferenceUpdateRequest(BaseModel):
    key: str
    value: str

@app.get("/health")
def health_check(request: Request):
    # 공개 경로이므로 원격에는 온라인 여부만 알려 주고 기기 목록·모델명은 숨깁니다.
    if not is_local_peer(request.client.host if request.client else "", lower_headers(request.headers.raw)):
        return {"status": "online"}
    return {
        "status": "online",
        "bot_name": settings.BOT_NAME,
        "model": settings.DEFAULT_MODEL,
        "connected_devices": list(manager.active_connections.keys())
    }

@app.get("/events", dependencies=[Depends(verify_access_token)])
def get_recent_events(limit: int = 10):
    """능동형 이벤트 블랙보드 버스의 최근 이벤트를 조회합니다."""
    return {"events": event_bus.get_recent(limit=limit)}

class TimerCancelRequest(BaseModel):
    timer_id: Optional[str] = None
    keyword: str = ""

class HistoryClearRequest(BaseModel):
    session_id: str = "web_browser"

class TTSSpeakRequest(BaseModel):
    text: str

class AttachmentChatRequest(BaseModel):
    filename: str
    mime_type: str = "application/octet-stream"
    data_base64: str
    prompt: str = ""
    session_id: str = "web_browser"
    thread_id: str = ""

@app.get("/history", dependencies=[Depends(verify_access_token)])
def get_chat_history(session_id: str = "web_browser"):
    """최근 대화 기록을 반환하여 웹/모바일 새로고침 시 화면을 자동 복원합니다."""
    return {"history": memory.get_history(session_id)}

@app.post("/history/clear", dependencies=[Depends(verify_access_token)])
def clear_chat_history(req: HistoryClearRequest):
    """새 대화 시작을 위해 최근 대화 버퍼를 초기화합니다."""
    memory.clear_history(req.session_id)
    return {"status": "success"}

# --- [5-7] 주제별 대화 스레드 · 과거 대화 검색 · 내보내기 ---

class ThreadCreateRequest(BaseModel):
    title: str = ""
    topic: str = "etc"
    device: str = "web_browser"
    activate: bool = True

class ThreadActivateRequest(BaseModel):
    device: str = "web_browser"

class ThreadUpdateRequest(BaseModel):
    title: Optional[str] = None
    topic: Optional[str] = None
    archived: Optional[bool] = None

def _safe_device(device: str) -> str:
    import re as _re
    return device if _re.fullmatch(r"[\w\-]{1,64}", device or "") else "web_browser"

def _thread_or_404(thread_id: str):
    th = memory.archive.get_thread(thread_id)
    if not th:
        raise HTTPException(status_code=404, detail="스레드를 찾을 수 없습니다.")
    return th

@app.get("/threads", dependencies=[Depends(verify_access_token)])
def list_threads(device: str = "web_browser", include_archived: bool = False):
    from core.conversation_archive import TOPICS
    return {
        "threads": memory.archive.list_threads(include_archived=include_archived),
        "active": memory.get_active_thread(_safe_device(device)),
        "topics": [{"key": k, "label": f"{icon} {label}"} for k, (label, icon) in TOPICS.items()],
    }

@app.post("/threads", dependencies=[Depends(verify_access_token)])
def create_thread(req: ThreadCreateRequest):
    th = memory.archive.create_thread(req.title, req.topic)
    if req.activate:
        memory.set_active_thread(_safe_device(req.device), th["id"])
    return {"thread": th}

@app.get("/threads/search", dependencies=[Depends(verify_access_token)])
def search_threads(q: str, topic: str = "", thread_id: str = "", days: int = 0, limit: int = 50):
    return {"results": memory.archive.search(q, topic=topic or None, thread_id=thread_id or None, days=days or None, limit=limit)}

@app.post("/threads/{thread_id}/activate", dependencies=[Depends(verify_access_token)])
def activate_thread(thread_id: str, req: ThreadActivateRequest):
    _thread_or_404(thread_id)
    return {"active": memory.set_active_thread(_safe_device(req.device), thread_id)}

@app.post("/threads/{thread_id}/update", dependencies=[Depends(verify_access_token)])
def update_thread(thread_id: str, req: ThreadUpdateRequest):
    _thread_or_404(thread_id)
    try:
        return {"thread": memory.archive.update_thread(thread_id, title=req.title, topic=req.topic, archived=req.archived)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/threads/{thread_id}", dependencies=[Depends(verify_access_token)])
def delete_thread(thread_id: str):
    """주제 스레드와 그 기록을 영구 삭제합니다 (UI에서 확인 대화상자를 거친 뒤 호출, 통합 대화는 불가)."""
    _thread_or_404(thread_id)
    try:
        removed = memory.archive.delete_thread(thread_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "deleted", "removed_messages": removed}

@app.get("/threads/{thread_id}/messages", dependencies=[Depends(verify_access_token)])
def thread_messages(thread_id: str, limit: int = 300, before_id: int = 0):
    th = _thread_or_404(thread_id)
    return {"thread": th, "messages": memory.archive.get_messages(thread_id, limit=limit, before_id=before_id or None)}

@app.get("/threads/{thread_id}/export", dependencies=[Depends(verify_access_token)])
async def export_thread(thread_id: str, format: str = "md"):
    """md: Markdown 다운로드 / pdf: Edge·Chrome 헤드리스로 만든 PDF 다운로드 (실패 시 인쇄용 HTML) / print: 인쇄용 HTML 페이지."""
    import asyncio
    from urllib.parse import quote
    from fastapi.responses import Response
    _thread_or_404(thread_id)
    fmt = (format or "md").lower()
    if fmt == "md":
        name, md = memory.archive.export_markdown(thread_id)
        return Response(md.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
    name, page = memory.archive.export_print_html(thread_id)
    if fmt == "pdf":
        from core.chat_export import render_pdf
        pdf = await asyncio.to_thread(render_pdf, page)
        if pdf:
            return Response(pdf, media_type="application/pdf",
                            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
    return HTMLResponse(page)

# --- [5-7] 통합 라이프 커맨드 센터 (오른쪽 위젯 사이드바) ---

class CommandTodoRequest(BaseModel):
    action: str
    id: Optional[int] = None
    task: str = ""
    target_id: Optional[int] = None
    after: bool = False

class CommandTimerRequest(BaseModel):
    action: str
    minutes: int = 25
    break_minutes: int = 5
    timer_id: str = ""
    memo: str = ""

@app.get("/command-center", dependencies=[Depends(verify_access_token)])
async def command_center_snapshot(refresh_weather: bool = False):
    from core.command_center import build_snapshot
    return await build_snapshot(force_weather=refresh_weather)

@app.post("/command-center/todo", dependencies=[Depends(verify_access_token)])
def command_center_todo(req: CommandTodoRequest):
    from core.command_center import todo_action
    try:
        return todo_action(req.action, req.id, req.task, req.target_id, req.after)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except TimeoutError as e:
        raise HTTPException(status_code=409, detail=str(e))

@app.post("/command-center/timer", dependencies=[Depends(verify_access_token)])
async def command_center_timer(req: CommandTimerRequest):
    from core.command_center import timer_action
    try:
        return await timer_action(req.action, req.minutes, req.break_minutes, req.timer_id, req.memo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

# --- [5-7] 반응형 아바타 상태 ---

class PresenceReport(BaseModel):
    kind: str
    active: bool
    detail: str = ""
    source: str = "remote"

@app.get("/presence", dependencies=[Depends(verify_access_token)])
def presence_state():
    from core.presence import presence
    presence.refresh_ambient()
    return presence.snapshot()

@app.post("/presence/report", dependencies=[Depends(verify_access_token)])
def presence_report(req: PresenceReport):
    """음성 클라이언트 등 다른 프로세스의 말하는 중/듣는 중 상태 보고"""
    import re
    from core.presence import presence, REMOTE_KINDS
    if req.kind not in REMOTE_KINDS:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 상태: {req.kind}")
    source = re.sub(r"[^\w\-]", "", req.source)[:24] or "remote"
    presence.set_flag(req.kind, req.active, req.detail[:60], key=source)
    return presence.snapshot()

# --- [5-7] 원클릭 모드/페르소나 스위처 ---

class ModeRequest(BaseModel):
    mode: str

@app.get("/mode", dependencies=[Depends(verify_access_token)])
def mode_state():
    from core.modes import mode_manager
    return mode_manager.snapshot()

@app.post("/mode", dependencies=[Depends(verify_access_token)])
def mode_switch(req: ModeRequest):
    from core.modes import mode_manager
    try:
        mode_manager.set(req.mode, source="ui")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return mode_manager.snapshot()

# --- [5-7] 데스크탑 HUD 인터랙티브 위젯 (할 일 · 뽀모도로 · 퀵 메모) ---

class QuickMemoRequest(BaseModel):
    text: str

@app.get("/command-center/hud", dependencies=[Depends(verify_access_token)])
def command_center_hud():
    from core.command_center import hud_snapshot
    return hud_snapshot()

async def _sync_knowledge_index_quietly():
    import asyncio
    try:
        from core.vector_store import vector_store
        await asyncio.to_thread(vector_store.sync_index, False)
    except Exception as e:
        print(f"[Quick Memo] 벡터 색인 갱신 실패(메모는 저장됨): {e}")

@app.post("/command-center/memo", dependencies=[Depends(verify_access_token)])
async def command_center_memo(req: QuickMemoRequest):
    import asyncio
    from core.command_center import save_quick_memo, today_memos
    try:
        path = save_quick_memo(req.text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    asyncio.create_task(_sync_knowledge_index_quietly())
    return {"status": "success", "file": path.name, "memos": today_memos()}

@app.post("/tts/speak", dependencies=[Depends(verify_access_token)])
async def speak_tts_endpoint(req: TTSSpeakRequest):
    """웹 대시보드 음성 ON 상태에서 피루 여성 보이스로 답변을 읽어줍니다."""
    import asyncio
    from voice.tts import tts_engine
    asyncio.create_task(tts_engine.speak(req.text))
    return {"status": "queued"}


@app.get("/tts/gpu-guard", dependencies=[Depends(verify_access_token)])
def get_tts_gpu_guard_status():
    """Qwen3-TTS GPU 자동 양보·자동 복구 감시자 상태를 조회합니다."""
    from core.tts_gpu_guard import tts_gpu_guard
    return tts_gpu_guard.get_status()

@app.post("/chat/attachment", dependencies=[Depends(verify_access_token)])
async def chat_attachment_endpoint(req: AttachmentChatRequest):
    """PDF · 이미지 · 코드/텍스트 첨부 파일을 분석하여 답변합니다."""
    import base64
    try:
        raw_bytes = base64.b64decode(req.data_base64)
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 Base64 파일 데이터입니다.")
    if len(raw_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="파일 크기는 25MB 이하만 지원합니다.")
    if req.thread_id:
        memory.set_active_thread(_safe_device(req.session_id), req.thread_id)
    reply = await brain.analyze_attachment(
        filename=req.filename,
        mime_type=req.mime_type,
        raw_bytes=raw_bytes,
        user_prompt=req.prompt,
        session_id=req.session_id,
    )
    return {"reply": reply}

@app.get("/timers", dependencies=[Depends(verify_access_token)])
def list_active_timers():
    """현재 진행 중인 타이머/뽀모도로 남은 시간 목록을 조회합니다."""
    from tools.plugins.timer_tool import get_active_timers
    return {"timers": get_active_timers()}

@app.post("/timers/cancel", dependencies=[Depends(verify_access_token)])
def cancel_active_timers(req: TimerCancelRequest):
    """진행 중인 특정 또는 전체 타이머를 즉시 중단합니다."""
    from tools.plugins.timer_tool import cancel_timers
    count = cancel_timers(timer_id=req.timer_id, keyword=req.keyword)
    return {"status": "success", "cancelled": count}

class DeviceRPCRequest(BaseModel):
    action: str
    params: Dict = {}
    timeout: float = 8.0

class HealthSyncRequest(BaseModel):
    steps: Optional[int] = None
    heart_rate_bpm: Optional[int] = None
    sleep_score: Optional[int] = None
    sleep_hours: Optional[float] = None
    stress_level: Optional[int] = None
    source: str = "galaxy_watch"

@app.post("/health-data/sync", dependencies=[Depends(verify_access_token)])
async def sync_health_data(req: HealthSyncRequest):
    """갤럭시 워치 / 삼성 헬스(Health Connect) 건강 데이터를 중앙 허브에 동기화합니다."""
    saved = await health_store.record_metrics(
        steps=req.steps,
        heart_rate_bpm=req.heart_rate_bpm,
        sleep_score=req.sleep_score,
        sleep_hours=req.sleep_hours,
        stress_level=req.stress_level,
        source=req.source,
    )
    return {"status": "success", "latest": saved}

@app.get("/health-data/latest", dependencies=[Depends(verify_access_token)])
def get_latest_health_data():
    """가장 최근 동기화된 갤럭시 워치 건강 데이터를 조회합니다."""
    return {"latest": health_store.get_latest(), "history": health_store.get_history(7)}

@app.get("/devices", dependencies=[Depends(verify_access_token)])
def list_connected_devices():
    """현재 중앙 허브에 연결된 멀티 디바이스 목록과 실시간 텔레메트리를 조회합니다."""
    return {
        "connected_devices": list(manager.active_connections.keys()),
        "telemetry": node_rpc.get_all_devices(),
    }

@app.post("/devices/{device_id}/rpc", dependencies=[Depends(verify_access_token)])
async def call_device_rpc(device_id: str, req: DeviceRPCRequest):
    """연결된 특정 기기 노드에 양방향 RPC 명령을 전송하고 결과를 반환합니다."""
    return await node_rpc.call_device(device_id, req.action, req.params, timeout=req.timeout)

@app.post("/chat", dependencies=[Depends(verify_access_token)])
async def chat_endpoint(req: ChatRequest, request: Request):
    from core.workflows.repair_feedback import is_repair_command

    repair_command = is_repair_command(req.message)
    if repair_command:
        _require_local(request)
    if req.session_id == "voice_pc" and is_sleep_voice_command(req.message):
        _require_local(request)
        started = await asyncio.to_thread(sleep_watcher.trigger_sleep_sequence, reason="voice_command")
        reply = "잠시 쉬고 있겠습니다." if started else "절전 오버레이를 시작하지 못했습니다."
        return {"reply": reply, "target_device": req.session_id}

    from core.permissions import permission_manager, resolve_client_host
    client_host = resolve_client_host(request.client.host if request.client else "", request.headers)
    permission_manager.register_session(req.session_id, client_host=client_host)
    if not repair_command and req.target_device and req.target_device in manager.active_connections and req.target_device != req.session_id:
        await manager.send_to_device(req.target_device, {
            "type": "device_command",
            "from_device": req.session_id,
            "message": req.message,
        })
    reply = await brain.think_and_reply(req.message, session_id=req.session_id)
    return {"reply": reply, "target_device": req.target_device or req.session_id}

@app.get("/profile", dependencies=[Depends(verify_access_token)])
def get_profile():
    return memory.get_user_profile()

@app.post("/profile/preference", dependencies=[Depends(verify_access_token)])
def update_preference(req: PreferenceUpdateRequest):
    memory.set_preference(req.key, req.value)
    return {"status": "success", "message": f"'{req.key}' 취향을 성공적으로 기억했습니다."}

# --- 실시간 WebSocket 관문 ---

@app.websocket("/ws/{device_id}")
async def websocket_endpoint(websocket: WebSocket, device_id: str):
    # HubAuthMiddleware가 먼저 거르지만, 경로 단위로도 같은 규칙을 한 번 더 적용합니다.
    decision = evaluate_access(
        peer_host=websocket.client.host if websocket.client else "",
        headers=lower_headers(websocket.headers.raw),
        path=websocket.url.path,
        query_string=websocket.url.query,
        expected_token=settings.PIRU_ACCESS_TOKEN,
        server_port=settings.SERVER_PORT,
        websocket=True,
    )
    if decision is not None:
        await websocket.close(code=1008, reason="Unauthorized" if decision[0] == 401 else "Forbidden")
        return
    await manager.connect(device_id, websocket)
    from core.permissions import is_loopback_host, permission_manager, resolve_client_host
    from core.workflows.repair_feedback import is_repair_command
    ws_host = resolve_client_host(websocket.client.host if websocket.client else "", websocket.headers)

    def _register_ws_surface() -> None:
        # 같은 device_id를 여러 기기가 쓸 수 있으므로 메시지마다 이 소켓의 접속 주소로 다시 판정
        try:
            permission_manager.register_session(device_id, client_host=ws_host)
        except Exception:
            pass

    _register_ws_surface()
    try:
        await websocket.send_json({
            "type": "system",
            "message": f"피루 중앙 허브에 정상 접속되었습니다. (기기 식별자: {device_id})"
        })
        try:
            from core.presence import presence
            await websocket.send_json({"type": "presence", **presence.snapshot()})
            from core.modes import mode_manager
            await websocket.send_json({"type": "mode", **mode_manager.snapshot()})
        except Exception:
            pass

        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type", "")

            # 1) 기기 노드 RPC 응답 패킷 처리
            if msg_type == "rpc_response":
                node_rpc.resolve_rpc_response(data)
                continue

            # 2) 기기 노드 실시간 텔레메트리(배터리·충전·워치 생체데이터) 갱신
            if msg_type == "node_telemetry":
                telemetry = data.get("telemetry") or {}
                node_rpc.update_telemetry(device_id, telemetry)
                if device_id == "galaxy_watch" or any(k in telemetry for k in ("steps", "heart_rate_bpm", "sleep_score")):
                    await health_store.record_metrics(
                        steps=telemetry.get("steps"),
                        heart_rate_bpm=telemetry.get("heart_rate_bpm"),
                        sleep_score=telemetry.get("sleep_score"),
                        sleep_hours=telemetry.get("sleep_hours"),
                        stress_level=telemetry.get("stress_level"),
                        source=device_id,
                    )
                continue

            user_msg = data.get("message", "").strip()
            target_device = data.get("target_device")
            repair_command = is_repair_command(user_msg)
            if repair_command:
                origin = websocket.headers.get("origin")
                scheme = "https" if websocket.url.scheme == "wss" else "http"
                if (not is_loopback_host(ws_host) or not is_loopback_host(websocket.url.hostname)
                        or (origin and origin != f"{scheme}://{websocket.url.netloc}")):
                    await websocket.send_json({"type": "stream_chunk", "chunk": "교정 기록과 수정안은 이 PC의 로컬 피루에서 열어 주세요."})
                    await websocket.send_json({"type": "stream_end"})
                    continue
            # [5-7] 클라이언트가 보고 있는 스레드로 맥락을 맞춤 (탭 여러 개·재접속 시에도 일관성 유지)
            if user_msg and data.get("thread_id"):
                memory.set_active_thread(device_id, str(data.get("thread_id")))

            if not repair_command and target_device and target_device != device_id and target_device in manager.active_connections:
                await manager.send_to_device(target_device, {
                    "type": "device_command",
                    "from_device": device_id,
                    "message": user_msg,
                })

            if user_msg:
                if not repair_command:
                    print(f"\n[Hub Message from '{device_id}'] > {user_msg}")
                _register_ws_surface()
                # 피루 실시간 스트리밍 답변 생성
                async for chunk in brain.think_and_reply_stream(user_msg, session_id=device_id):
                    await websocket.send_json({
                        "type": "stream_chunk",
                        "chunk": chunk
                    })
                await websocket.send_json({"type": "stream_end"})
                print(f"[Hub Message to '{device_id}'] 답변 전송 완료\n")

    except WebSocketDisconnect:
        manager.disconnect(device_id)
    except Exception as e:
        print(f"[WebSocket Error - {device_id}]: {e}")
        manager.disconnect(device_id)

def disable_powershell_quick_edit():
    """Windows 콘솔(PowerShell/CMD) 마우스 클릭 시 프로세스가 멈추는 QuickEdit 모드 비활성화"""
    import os
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        STD_INPUT_HANDLE = -10
        hStdIn = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(hStdIn, ctypes.byref(mode)):
            ENABLE_QUICK_EDIT_MODE = 0x0040
            ENABLE_EXTENDED_FLAGS = 0x0080
            new_mode = (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
            kernel32.SetConsoleMode(hStdIn, new_mode)
    except Exception:
        pass

if __name__ == "__main__":
    import os
    import socket
    import sys

    disable_powershell_quick_edit()

    # 이미 커스텀 셸이나 다른 터미널에서 8088 포트로 허브 서버가 실행 중이면 WinError 10013 대신 친절하게 안내
    try:
        with socket.create_connection(("127.0.0.1", settings.SERVER_PORT), timeout=0.35):
            print(
                f"[{settings.BOT_NAME}] 중앙 허브 서버가 이미 실행 중입니다! "
                f"(http://127.0.0.1:{settings.SERVER_PORT})"
            )
            print("브라우저에서 위 주소로 바로 접속하시면 됩니다. (중복 실행을 건너뜁니다.)")
            sys.exit(0)
    except OSError:
        pass

    import uvicorn
    no_reload = os.getenv("PIRU_NO_RELOAD", "").lower() in ("1", "true", "yes")
    bind_host = effective_bind_host(settings.SERVER_HOST, settings.PIRU_ACCESS_TOKEN)
    if bind_host != settings.SERVER_HOST.strip():
        print(
            f"[{settings.BOT_NAME} Security] PIRU_ACCESS_TOKEN 미설정 -> SERVER_HOST={settings.SERVER_HOST} 대신 "
            "127.0.0.1 전용으로 바인딩합니다. (LAN·모바일 원격 접속 비활성)"
        )
    elif settings.PIRU_ACCESS_TOKEN and len(settings.PIRU_ACCESS_TOKEN) < MIN_TOKEN_LENGTH:
        print(f"[{settings.BOT_NAME} Security] 경고: PIRU_ACCESS_TOKEN이 {MIN_TOKEN_LENGTH}자보다 짧습니다. 더 긴 무작위 토큰을 권장합니다.")
    print(f"[{settings.BOT_NAME}] 중앙 허브 서버를 시작합니다. (http://{bind_host}:{settings.SERVER_PORT})")
    uvicorn.run(
        "server:app",
        host=bind_host,
        port=settings.SERVER_PORT,
        reload=not no_reload,
        reload_dirs=["core", "tools"],
        reload_includes=["*.py"],
        reload_excludes=["*.log", "*.txt", "*.json", "data/*", "brain/*", "scratch/*", "WORK_LOG.txt", "PROJECT_PLAN.md"]
    )
