"""Piru Boot Shell의 로컬 UI와 런처 제어 채널."""

import asyncio
import hashlib
import html
import ipaddress
import json
import re
import secrets
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from core.config import BASE_DIR, settings

ASSETS = Path(__file__).with_name("boot_shell_assets")
AVATAR = BASE_DIR / "data" / "avatar" / "piru.vrm"
GREETING_CACHE = BASE_DIR / "data" / "boot_shell_voice" / "greeting.cache"
GREETING_GEMINI_VOICE = "Kore"
GREETING_VOICE = "ko-KR-SunHiNeural"
GREETING_RATE = "-4%"
GREETING_PITCH = "+2Hz"
_greeting_cache_lock = threading.Lock()
POWER_LABELS = {"shutdown": "시스템 종료", "restart": "재시작"}
APP_ACTIONS = {"terminal", "editor", "notepad"}
MODE_ACTIONS = {"desktop", "workspace", "focus"}
VOICE_COMMANDS = {
    "desktop": ("윈도우 켜줘", "윈도우 열어줘", "윈도우 켜 주세요", "윈도우 바탕화면 열어줘"),
    "workspace": ("피루 관리자 모드", "피루 관리자 모드 켜줘", "관리자 모드", "관리자 모드 켜줘"),
    "focus": ("집중 모드", "집중 모드 켜줘", "집중 코딩 모드", "코딩 모드", "코딩 모드 켜줘"),
    "shutdown": ("시스템 종료", "시스템 종료해줘"),
    "restart": ("재시작", "시스템 재시작", "시스템 재시작해줘"),
}
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
PAGE_HEADERS = {
    **NO_STORE,
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; media-src 'self' blob:; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
}


def parse_voice_command(text: str) -> str | None:
    """전체 발화와 일치하는 명령만 선택합니다."""
    text = unicodedata.normalize("NFKC", text).strip().rstrip(".!?。！？~…").strip()
    text = re.sub(r"^피루야[\s,，]+", "", text)
    text = re.sub(r"[\s()]", "", text)
    for action, phrases in VOICE_COMMANDS.items():
        if any(text == phrase.replace(" ", "") for phrase in phrases):
            return action
    return None


def _require_local(request: Request, *, sandbox_module: bool = False) -> None:
    host = request.url.hostname
    if host not in {"127.0.0.1", "localhost", "::1"} or not request.client:
        raise HTTPException(403, "로컬 셸 전용입니다.")
    try:
        local = ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    forwarded = ("forwarded", "x-forwarded-for", "x-forwarded-host", "tailscale-user-login")
    if not local or any(name in request.headers for name in forwarded):
        raise HTTPException(403, "로컬 셸 전용입니다.")
    origin = request.headers.get("origin")
    allowed_origins = {f"{request.url.scheme}://{request.url.netloc}"}
    if sandbox_module:
        allowed_origins.add("null")
    if origin and origin not in allowed_origins:
        raise HTTPException(403, "셸 페이지 요청만 허용됩니다.")


def render_boot_shell(avatar_available: bool) -> str:
    return (ASSETS / "index.html").read_text(encoding="utf-8").replace(
        "__PIRU_GREETING__", html.escape(f"{settings.USER_CALL_NAME}, 환영합니다. 어떤 모드로 시작할까요?")
    ).replace("__PIRU_AVATAR__", "true" if avatar_available else "false")


def _speech_marks(path: Path) -> str:
    marks = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines()[:48]:
            try:
                item = json.loads(line)
                if item["type"] == "WordBoundary" and item["duration"] > 0:
                    marks.append([item["offset"] // 10_000, item["duration"] // 10_000, item["text"][:24]])
            except (KeyError, TypeError, ValueError):
                continue
    return json.dumps(marks, ensure_ascii=True, separators=(",", ":"))


def _read_greeting(path: Path, *keys: bytes) -> tuple[bytes, str] | None:
    try:
        with _greeting_cache_lock, path.open("rb") as entry:
            if entry.readline(66).rstrip(b"\n") not in keys:
                return None
            marks = entry.readline(8192).decode("ascii").rstrip("\n")
            audio = entry.read(1_000_000)
        if 0 < len(audio) < 1_000_000 and isinstance(json.loads(marks), list):
            return audio, marks
    except (OSError, UnicodeError, ValueError):
        pass
    return None


def _write_greeting(path: Path, key: bytes, audio: bytes, marks: str) -> None:
    temporary = path.with_suffix(".tmp")
    with _greeting_cache_lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(b"\n".join((key, marks.encode("ascii"), audio)))
            temporary.replace(path)
        except OSError:
            pass


def _greeting_key(*parts: str) -> bytes:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest().encode("ascii")


class BootRequest(BaseModel):
    operation: Literal["register", "poll", "finish", "voice_state", "focus", "status", "select", "listen", "voice", "confirm", "cancel"]
    action: str = Field(default="", max_length=30)
    text: str = Field(default="", max_length=120)
    confirmation: str = Field(default="", max_length=64)
    acknowledged: str = Field(default="", max_length=64)


@dataclass
class BootSession:
    runner: str
    native_seen: float
    browser_seen: float = 0
    mode: str = ""
    command: str = ""
    command_id: str = ""
    feedback: str = ""
    voice_state: str = ""
    pending: str = ""
    confirmation: str = ""
    confirm_until: float = 0

    def queue_command(self, command: str) -> None:
        self.command = command
        self.command_id = secrets.token_urlsafe(18) if command else ""


def create_boot_shell_router(*, preview_key: str | None = None, guard=None, avatar_path: Path = AVATAR,
                             greeting_cache: Path = GREETING_CACHE) -> APIRouter:
    router = APIRouter()
    sessions: dict[str, BootSession] = {}
    is_preview = preview_key is not None

    def select(session: BootSession, sid: str, action: str, now: float) -> None:
        if action not in MODE_ACTIONS | APP_ACTIONS | POWER_LABELS.keys():
            raise HTTPException(400, "지원하지 않는 동작입니다.")
        if action in APP_ACTIONS and session.mode != "workspace":
            raise HTTPException(409, "워크스페이스에서 실행할 수 있습니다.")
        if session.mode in {"desktop", "focus"} or (session.command and session.command != "listen"):
            raise HTTPException(409, "앞선 요청을 처리하고 있습니다.")
        session.queue_command("")
        session.pending = ""
        if guard:
            guard.take_pending(sid)
        if action == "workspace":
            session.mode = action
            return
        if action in POWER_LABELS:
            if not is_preview:
                if guard is None or not guard.is_high_risk("boot_shell", {"action": action}):
                    raise HTTPException(503, "전원 확인을 사용할 수 없습니다.")
                guard.stage_action(sid, "boot_shell", {"action": action})
            session.pending = action
            session.confirmation = secrets.token_urlsafe(24)
            session.confirm_until = now + 30
        else:
            session.queue_command(action)

    @router.get("/boot-shell", response_class=HTMLResponse)
    def page(request: Request):
        _require_local(request)
        return HTMLResponse(render_boot_shell(avatar_path.is_file()), headers=PAGE_HEADERS)

    @router.get("/boot-shell/avatar.vrm")
    def avatar(request: Request):
        _require_local(request)
        if not avatar_path.is_file():
            raise HTTPException(404, "내장 아바타를 사용합니다.", headers=NO_STORE)
        return FileResponse(avatar_path, media_type="model/gltf-binary", headers=NO_STORE)

    @router.get("/boot-shell/assets/{name}")
    def asset(name: str, request: Request):
        _require_local(request, sandbox_module=name == "vrm.js")
        types = {"style.css": "text/css", "shell.js": "text/javascript", "speech.js": "text/javascript",
                 "avatar.svg": "image/svg+xml",
                 "avatar-portrait.png": "image/png", "avatar-mouth.png": "image/png",
                 "mouth.js": "text/javascript",
                 "vrm.html": "text/html", "vrm.js": "text/javascript"}
        if name not in types:
            raise HTTPException(404)
        headers = dict(NO_STORE)
        if name == "vrm.js":
            headers["Access-Control-Allow-Origin"] = "null"
        if name == "vrm.html":
            headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'unsafe-inline'; connect-src blob: https://cdn.jsdelivr.net; img-src blob: data:; "
                "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
            )
        return FileResponse(ASSETS / name, media_type=types[name], headers=headers)

    @router.post("/boot-shell/greeting")
    async def greeting(request: Request):
        _require_local(request)
        session = sessions.get(request.headers.get("x-piru-session", ""))
        if not session or time.monotonic() - session.native_seen > 60:
            raise HTTPException(403, "셸 세션이 필요합니다.")
        from voice.tts import DEFAULT_GEMINI_TTS_MODEL, DEFAULT_GEMINI_TTS_STYLE, PiruTTS

        text = f"{settings.USER_CALL_NAME}, 환영합니다. 어떤 모드로 시작할까요?"
        wav_cache = greeting_cache.with_suffix(".wav.cache")
        gemini_profile = (DEFAULT_GEMINI_TTS_MODEL, GREETING_GEMINI_VOICE, DEFAULT_GEMINI_TTS_STYLE, text)
        gemini_key = _greeting_key("gemini-boot-v2", *gemini_profile)
        # 이전 버전의 WAV도 동일 모델·음성·스타일·문구일 때만 재사용합니다.
        legacy_gemini_key = _greeting_key("gemini", *gemini_profile)
        gemini_headers = {**NO_STORE, "X-Piru-Greeting-Voice": GREETING_GEMINI_VOICE}
        edge_headers = {**NO_STORE, "X-Piru-Greeting-Voice": GREETING_VOICE}
        cached_wav = await asyncio.to_thread(_read_greeting, wav_cache, gemini_key, legacy_gemini_key)
        if cached_wav is not None:
            audio, _ = cached_wav
            if audio.startswith(b"RIFF") and audio[8:12] == b"WAVE":
                return Response(audio, media_type="audio/wav", headers=gemini_headers)

        with tempfile.TemporaryDirectory(prefix="piru-greeting-") as directory:
            wav = Path(directory) / "greeting.wav"
            voice = PiruTTS(follow_mode=False, gemini_model=DEFAULT_GEMINI_TTS_MODEL,
                            gemini_voice=GREETING_GEMINI_VOICE, gemini_style=DEFAULT_GEMINI_TTS_STYLE)
            audio = b""
            try:
                if await voice.synthesize_gemini_wav(text, wav, timeout=16):
                    audio = await asyncio.to_thread(wav.read_bytes)
            except OSError:
                pass
            if audio.startswith(b"RIFF") and audio[8:12] == b"WAVE":
                await asyncio.to_thread(_write_greeting, wav_cache, gemini_key, audio, "[]")
                return Response(audio, media_type="audio/wav", headers=gemini_headers)

            key = _greeting_key("edge", GREETING_VOICE, GREETING_RATE, GREETING_PITCH, text)
            cached = await asyncio.to_thread(_read_greeting, greeting_cache, key)
            if cached is not None:
                audio, marks = cached
                return Response(audio, media_type="audio/mpeg", headers={**edge_headers, "X-Piru-Speech-Marks": marks})

            output = Path(directory) / "greeting.mp3"
            metadata = output.with_suffix(".jsonl")
            voice = PiruTTS(voice=GREETING_VOICE, rate=GREETING_RATE, pitch=GREETING_PITCH,
                            follow_mode=False, engine="edge")
            try:
                synthesized = await asyncio.wait_for(
                    voice.synthesize_to_file(text, output, metadata_path=metadata), timeout=5,
                )
            except TimeoutError:
                synthesized = False
            if synthesized:
                audio, marks = await asyncio.gather(
                    asyncio.to_thread(output.read_bytes), asyncio.to_thread(_speech_marks, metadata),
                )
                await asyncio.to_thread(_write_greeting, greeting_cache, key, audio, marks)
                return Response(audio, media_type="audio/mpeg", headers={**edge_headers, "X-Piru-Speech-Marks": marks})
        return Response(status_code=204, headers=NO_STORE)

    @router.post("/boot-shell/action")
    async def perform(body: BootRequest, request: Request):
        _require_local(request)
        now = time.monotonic()
        if body.operation == "register":
            expected = preview_key if is_preview else settings.PIRU_ACCESS_TOKEN
            supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not request.headers.get("x-piru-runner") or not secrets.compare_digest(
                supplied.encode(), expected.encode()
            ):
                raise HTTPException(403, "런처 인증에 실패했습니다.")
            for sid in [key for key, item in sessions.items() if now - item.native_seen > 60]:
                sessions.pop(sid)
                if guard:
                    guard.take_pending(sid)
            if len(sessions) >= 8:
                raise HTTPException(429, "셸 세션이 너무 많습니다.")
            sid = secrets.token_urlsafe(32)
            sessions[sid] = BootSession(secrets.token_urlsafe(32), now)
            return {"session": sid, "runner": sessions[sid].runner}

        sid = request.headers.get("x-piru-session", "")
        session = sessions.get(sid)
        if not session or now - session.native_seen > 60:
            raise HTTPException(403, "현재 런처 세션이 없습니다.")
        operation = body.operation
        if operation in {"poll", "finish", "voice_state", "focus"}:
            runner = request.headers.get("x-piru-runner", "")
            if not secrets.compare_digest(runner.encode(), session.runner.encode()):
                raise HTTPException(403, "런처 인증에 실패했습니다.")
            session.native_seen = now
            if operation == "poll":
                if session.command_id and body.acknowledged == session.command_id:
                    session.queue_command("")
                if session.command in {"focus", "desktop"}:
                    session.mode = session.command
                return {"command": session.command, "command_id": session.command_id,
                        "browser_seen": session.browser_seen, "mode": session.mode}
            if operation == "finish":
                sessions.pop(sid, None)
                if guard:
                    guard.take_pending(sid)
                return {"ok": True}
            if operation == "focus":
                if is_preview or session.mode != "focus":
                    raise HTTPException(409, "집중 모드가 선택되지 않았습니다.")
                from core.deep_work import deep_work_shield

                await asyncio.to_thread(deep_work_shield.activate, mute_notifications=False)
                return {"ok": True}
            session.voice_state = body.action
            if body.action == "heard":
                command = parse_voice_command(body.text)
                if command and not session.command and not session.pending and not session.mode:
                    select(session, sid, command, now)
                else:
                    session.feedback = "명령을 인식하지 못했습니다. 버튼 또는 단축키를 사용해 주세요."
            elif body.action == "feedback":
                session.feedback = body.text
            return {"ok": True}

        session.browser_seen = now
        if session.pending and now >= session.confirm_until:
            session.pending = ""
            if guard:
                guard.take_pending(sid)
        if operation == "select":
            select(session, sid, body.action, now)
        elif operation == "voice":
            if session.pending or session.mode:
                raise HTTPException(409, "현재 음성으로 모드를 변경할 수 없습니다.")
            command = parse_voice_command(body.text)
            if not command:
                raise HTTPException(400, "일치하는 음성 명령을 찾지 못했습니다.")
            select(session, sid, command, now)
        elif operation == "listen":
            if not session.command and not session.pending and not session.mode:
                session.queue_command("listen")
        elif operation == "cancel":
            session.pending = ""
            if guard:
                guard.take_pending(sid)
        elif operation == "confirm":
            if not session.pending or session.command or not secrets.compare_digest(
                body.confirmation.encode(), session.confirmation.encode()
            ):
                raise HTTPException(409, "전원 확인이 만료되었거나 일치하지 않습니다.")
            confirmed, session.pending = session.pending, ""
            if guard:
                approved = guard.take_pending(sid)
                if not approved or approved.tool_args.get("action") != confirmed:
                    raise HTTPException(409, "전원 확인을 다시 요청해 주세요.")
            session.queue_command(confirmed)

        pending = session.pending
        feedback, session.feedback = session.feedback, ""
        return {
            "mode": session.mode,
            "preview": is_preview,
            "voice": session.voice_state,
            "feedback": feedback,
            "pending": POWER_LABELS.get(pending, ""),
            "confirmation": session.confirmation if pending else "",
            "hub_token": settings.PIRU_ACCESS_TOKEN if session.mode == "workspace" and not is_preview else "",
        }

    return router
