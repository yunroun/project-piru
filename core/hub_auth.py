"""
core/hub_auth.py
허브 네트워크 경계 (바인딩 주소 · 원격 토큰 검증 · 로컬 예외 Origin 검사)

판정 규칙 (AGENTS.md 6.4 Schema First로 승인된 인터페이스 A~F)
- 바인딩: PIRU_ACCESS_TOKEN이 비어 있으면 SERVER_HOST와 무관하게 127.0.0.1에만 바인딩합니다.
- 로컬 예외: 실제 접속 주소가 loopback이고 Origin이 없거나 허브 자신의 로컬 주소이면 토큰 없이 허용합니다.
  (Tailscale Serve 등 프록시 경유 요청은 resolve_client_host가 원래 주소로 바꾸므로 로컬로 보지 않습니다.)
- 다른 사이트 Origin으로 들어온 로컬 요청은 403. 아바타 샌드박스 모듈(vrm.js)의 Origin: null만 예외입니다.
- 원격: 토큰 미설정이면 403, 공개 경로(화면 껍데기·아이콘)는 토큰 없이 허용, 나머지는 유효 토큰이 없으면 401.
- 토큰 전달: Authorization: Bearer <토큰> 또는 ?token= 쿼리 (HTTP·WebSocket 공통).
"""

from __future__ import annotations

import hmac
import json
from typing import Any, Awaitable, Callable, Iterable, Mapping, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

LOCAL_BIND_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
LOCAL_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_TOKEN_LENGTH = 32

# 토큰 없이 원격에서도 열 수 있는 경로: HTML 껍데기·PWA 정적 자원·헬스체크뿐입니다.
# 이 화면들이 부르는 데이터 경로(/monitor/data, /knowledge/graph/data 등)는 공개 목록에 없으므로 토큰이 필요합니다.
PUBLIC_PATHS = frozenset({
    "/",
    "/favicon.ico",
    "/health",
    "/knowledge/graph",
    "/manifest.json",
    "/mobile",
    "/mobile/badge-96.png",
    "/mobile/icon.svg",
    "/monitor",
    "/sw.js",
})
# PWA 아이콘은 실제로 제공하는 크기만 정확히 공개합니다. (접두사 일치는 라우트 밖 경로까지 공개 판정됨)
PUBLIC_ICON_PATHS = frozenset({"/mobile/icon-96.png", "/mobile/icon-192.png", "/mobile/icon-512.png"})

# 로컬 요청 중 Origin: null을 허용하는 경로 (sandbox iframe의 module script 요청)
NULL_ORIGIN_PATHS = frozenset({"/boot-shell/assets/vrm.js"})

Decision = Optional[Tuple[int, str]]


def is_local_bind_host(host: Optional[str]) -> bool:
    return (host or "").strip().lower() in LOCAL_BIND_HOSTS


def effective_bind_host(requested_host: Optional[str], token: Optional[str]) -> str:
    """토큰이 없으면 LAN 노출을 막기 위해 127.0.0.1로 강제합니다."""
    host = (requested_host or "").strip() or "127.0.0.1"
    if not (token or "").strip() and not is_local_bind_host(host):
        return "127.0.0.1"
    return host


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path in PUBLIC_ICON_PATHS


def token_matches(candidate: Optional[str], expected: Optional[str]) -> bool:
    expected = (expected or "").strip()
    candidate = (candidate or "").strip()
    if not expected or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def presented_tokens(headers: Mapping[str, str], query_string: str) -> list[str]:
    tokens: list[str] = []
    auth = (headers.get("authorization") or "").strip()
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        tokens.append(value.strip())
    for value in parse_qs(query_string or "", keep_blank_values=False).get("token", []):
        if value.strip():
            tokens.append(value.strip())
    return tokens


def _origin_is_local(origin: str, server_port: int) -> bool:
    # Origin은 scheme://host[:port] 형태만 유효합니다. 경로·쿼리·계정 정보가 붙거나,
    # 중복 Origin 헤더가 쉼표로 합쳐진 값이면 로컬로 인정하지 않습니다.
    if "," in origin:
        return False
    try:
        parts = urlsplit(origin)
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return False
    if parts.path or parts.query or parts.fragment or parts.username is not None or parts.password is not None:
        return False
    return (
        parts.scheme in ("http", "https")
        and (parts.hostname or "").lower() in LOCAL_ORIGIN_HOSTS
        and port == server_port
    )


def is_local_peer(peer_host: Optional[str], headers: Mapping[str, str]) -> bool:
    """실제 접속 주소가 이 PC(loopback)인지 판정합니다. 주소를 모르면 로컬로 보지 않습니다."""
    from core.permissions import is_loopback_host, resolve_client_host

    peer = (peer_host or "").strip()
    if not peer:
        return False
    resolved = resolve_client_host(peer, headers)
    return bool(resolved) and is_loopback_host(resolved)


def evaluate_access(
    *,
    peer_host: Optional[str],
    headers: Mapping[str, str],
    path: str,
    query_string: str,
    expected_token: Optional[str],
    server_port: int,
    websocket: bool = False,
) -> Decision:
    """허용이면 None, 거부면 (상태 코드, 사유)를 반환합니다. headers의 키는 소문자여야 합니다."""
    if is_local_peer(peer_host, headers):
        origin = (headers.get("origin") or "").strip()
        if not origin or _origin_is_local(origin, server_port):
            return None
        if origin == "null" and path in NULL_ORIGIN_PATHS:
            return None
        return 403, "다른 사이트에서 보낸 로컬 요청은 허용하지 않습니다."

    expected = (expected_token or "").strip()
    if not expected:
        return 403, "원격 접속이 비활성화되어 있습니다. (PIRU_ACCESS_TOKEN 미설정)"
    if not websocket and is_public_path(path):
        return None
    if any(token_matches(t, expected) for t in presented_tokens(headers, query_string)):
        return None
    return 401, "유효한 PIRU_ACCESS_TOKEN이 필요합니다."


def lower_headers(raw: Iterable[Tuple[bytes, bytes]]) -> dict[str, str]:
    """ASGI 원본 헤더를 소문자 키 dict로 바꿉니다. 같은 헤더가 여러 번 오면 마지막 값만 남기지 않고
    HTTP 규칙대로 ', '로 이어 붙여, 중복 Origin·Authorization이 판정을 속이지 못하게 합니다."""
    out: dict[str, str] = {}
    for key, value in raw or []:
        name, text = key.decode("latin-1").lower(), value.decode("latin-1")
        out[name] = f"{out[name]}, {text}" if name in out else text
    return out


class HubAuthMiddleware:
    """모든 HTTP·WebSocket 요청에 네트워크 경계 규칙을 기본 적용하는 ASGI 미들웨어입니다.
    새 경로를 추가할 때 Depends(verify_access_token)를 빠뜨려도 원격 요청은 토큰 없이 통과하지 못합니다."""

    def __init__(self, app: Any, *, token_getter: Callable[[], str], port_getter: Callable[[], int]):
        self.app = app
        self._token = token_getter
        self._port = port_getter

    async def __call__(self, scope: dict, receive: Callable[[], Awaitable[dict]], send: Callable[[dict], Awaitable[None]]):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        if kind == "http" and scope.get("method") == "OPTIONS":
            return await self.app(scope, receive, send)  # CORS 사전 요청은 CORSMiddleware가 처리

        client = scope.get("client")
        decision = evaluate_access(
            peer_host=client[0] if client else "",
            headers=lower_headers(scope.get("headers") or []),
            path=scope.get("path") or "/",
            query_string=(scope.get("query_string") or b"").decode("latin-1"),
            expected_token=self._token(),
            server_port=self._port(),
            websocket=kind == "websocket",
        )
        if decision is None:
            return await self.app(scope, receive, send)

        status, reason = decision
        if kind == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 1008, "reason": "Unauthorized" if status == 401 else "Forbidden"})
            return
        body = json.dumps({"detail": reason}, ensure_ascii=False).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        if status == 401:
            headers.append((b"www-authenticate", b"Bearer"))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
