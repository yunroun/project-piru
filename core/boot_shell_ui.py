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
        f"default-src 'self'; script-src 'self'; style-src 'self'; media-src 'self' blob:; "
        f"frame-src 'self' http://127.0.0.1:{settings.SERVER_PORT}; "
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


def render_boot_shell(avatar_available: bool, *, overlay: Literal["resume", "sleep"] | None = None,
                      away: int = 0, preview: bool = False) -> str:
    template = (ASSETS / "index.html").read_text(encoding="utf-8")
    attributes = ""
    if overlay:
        attributes = f'data-overlay="{overlay}" data-away="{max(0, away)}" data-preview="{int(preview)}"'
        top, _, choices = template.partition("<!-- PIRU_CHOICES_START -->")
        _, _, bottom = choices.partition("<!-- PIRU_CHOICES_END -->")
        template = top + (ASSETS / "sleep-briefing.html").read_text(encoding="utf-8") + bottom
        template = template.replace(
            "<!-- PIRU_OVERLAY_SCRIPT -->", '<script defer src="/boot-shell/assets/sleep-overlay.js"></script>',
        )
    lock_image = ('<img id="intro-sleep" src="/boot-shell/assets/lockscreen-sleep.png" '
                  'alt="" aria-hidden="true" decoding="sync">') if not overlay else ""
    return (template.replace("<!-- PIRU_LOCK_IMAGE -->", lock_image)
            .replace("__PIRU_AVATAR__", "true" if avatar_available else "false")
            .replace("__PIRU_INTRO__", "awake" if overlay == "sleep" else "sleep")
            .replace("__PIRU_OVERLAY__", attributes)
            .replace("__PIRU_GREETING__", html.escape(greeting_text()) if not overlay else ""))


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


def greeting_text() -> str:
    return f"{settings.USER_CALL_NAME}, 환영합니다. 어떤 모드로 시작할까요?"


def greeting_split_ms(audio: bytes, text: str, *, min_gap_ms: int = 120) -> int | None:
    """인사 WAV에서 첫 문장('…환영합니다.')과 둘째 문장 사이 무음 구간의 정지 지점(ms)을 찾습니다.
    셸은 이 지점에서 재생을 잠시 멈추고 아바타 이동·메뉴 등장 연출을 한 뒤 이어서 재생합니다.
    16-bit PCM WAV가 아니거나 알맞은 무음 구간이 없으면 None."""
    import array
    import io
    import wave

    boundary = text.find("환영합니다.")
    if boundary < 0:
        return None
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getnframes() <= 0:
                return None
            rate, channels = wav.getframerate(), wav.getnchannels()
            samples = array.array("h", wav.readframes(wav.getnframes()))
    except (wave.Error, EOFError, ValueError):
        return None
    if channels > 1:
        samples = samples[::channels]
    hop = max(1, rate // 100)  # 10ms 프레임
    levels = []
    for start in range(0, len(samples) - hop + 1, hop):
        frame = samples[start:start + hop]
        levels.append((sum(s * s for s in frame) / len(frame)) ** 0.5)
    if len(levels) < 20 or max(levels) <= 0:
        return None
    threshold = max(levels) * 0.04
    voiced = [i for i, v in enumerate(levels) if v > threshold]
    if not voiced:
        return None
    first, last = voiced[0], voiced[-1]
    gaps, run_start = [], None
    for i in range(first, last + 1):
        if levels[i] <= threshold:
            run_start = i if run_start is None else run_start
        elif run_start is not None:
            if (i - run_start) * 10 >= min_gap_ms:
                gaps.append((run_start, i))
            run_start = None
    if not gaps:
        return None
    # 글자 수 비율로 첫 문장이 끝날 예상 위치를 잡고 가장 가까운 (긴) 무음 구간 선택
    spoken = lambda s: len(re.sub(r"[\s,.!?]", "", s))  # noqa: E731
    expected = first + (last - first) * spoken(text[:boundary + 6]) / max(1, spoken(text))
    start, end = min(gaps, key=lambda g: abs((g[0] + g[1]) / 2 - expected) - (g[1] - g[0]) * 0.5)
    return int(start * 10 + min(60, (end - start) * 10 // 3))


def _greeting_key(*parts: str) -> bytes:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest().encode("ascii")


class BootRequest(BaseModel):
    operation: Literal["register", "poll", "finish", "voice_state", "focus", "status", "select", "listen", "voice", "confirm", "cancel", "toggle"]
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
    preview_controls = {"custom_shell": False, "local_voice": True, "gpu_guard": True}

    def read_controls() -> dict[str, bool]:
        if is_preview:
            return dict(preview_controls)
        custom_shell_on = False
        try:
            import winreg
            import setup_boot_shell
            custom_shell_on = "등록됨" in setup_boot_shell.configure(winreg, "status")
        except Exception:
            pass
        voice_state, voice_elapsed = "off", 0
        try:
            from tools.voice_clone_manager import QWEN3_PID_FILE, qwen3_state
            voice_state = qwen3_state()  # 모델을 불러오는 약 1분 동안은 'starting'
            if voice_state == "starting":
                voice_elapsed = max(0, int(time.time() - QWEN3_PID_FILE.stat().st_mtime))
        except Exception:
            pass
        gpu_guard_on = True
        try:
            from core.tts_gpu_guard import tts_gpu_guard
            gpu_guard_on = bool(tts_gpu_guard._is_enabled_env())
        except Exception:
            pass
        return {
            "custom_shell": custom_shell_on,
            "local_voice": voice_state != "off",
            "local_voice_state": voice_state,
            "local_voice_elapsed": voice_elapsed,
            "gpu_guard": gpu_guard_on,
        }

    def toggle_control(name: str) -> str:
        if name not in {"custom_shell", "local_voice", "gpu_guard"}:
            raise HTTPException(400, "지원하지 않는 제어 항목입니다.")
        if is_preview:
            preview_controls[name] = not preview_controls[name]
            labels = {"custom_shell": "커스텀 셸", "local_voice": "로컬 보이스", "gpu_guard": "GPU 자동 양보"}
            return f"미리보기: {labels[name]} {'ON' if preview_controls[name] else 'OFF'} (실제 설정 미변경)"
        if name == "custom_shell":
            import winreg
            import setup_boot_shell
            is_on = "등록됨" in setup_boot_shell.configure(winreg, "status")
            op = "uninstall" if is_on else "install"
            msg = setup_boot_shell.configure(winreg, op)
            return f"커스텀 셸 {'해제' if is_on else '등록'}: {msg}"
        if name == "local_voice":
            from tools.voice_clone_manager import (
                DEFAULT_QWEN3_DIR, DEFAULT_QWEN3_EQ_DB, DEFAULT_QWEN3_MODEL, DEFAULT_QWEN3_URL,
                QWEN3_PID_FILE, REF_DIR, cmd_qwen3_start, cmd_stop, qwen3_state,
            )
            flag = REF_DIR / "qwen3_manual_stop.flag"
            # 켜져 있거나 켜지는 중이면 끔 (켜지는 중에 다시 켜면 모델이 두 번 올라가 메모리를 가득 채움)
            if qwen3_state(DEFAULT_QWEN3_URL) != "off":
                REF_DIR.mkdir(parents=True, exist_ok=True)
                flag.write_text("manual_stop\n", encoding="utf-8")
                cmd_stop(QWEN3_PID_FILE, "Qwen3-TTS")
                return "로컬 보이스(Qwen3-TTS)를 껐습니다. (GPU VRAM 해제)"
            flag.unlink(missing_ok=True)
            rc = cmd_qwen3_start(DEFAULT_QWEN3_DIR, DEFAULT_QWEN3_URL, DEFAULT_QWEN3_MODEL, DEFAULT_QWEN3_EQ_DB)
            return "로컬 보이스(Qwen3-TTS)를 켜는 중입니다. (약 30초 후 준비)" if rc == 0 else "로컬 보이스 기동에 실패했습니다."
        # gpu_guard
        import os as _os
        cur = _os.getenv("PIRU_TTS_GPU_GUARD", "true").strip().lower() not in ("0", "false", "no", "off")
        nxt = not cur
        _os.environ["PIRU_TTS_GPU_GUARD"] = "true" if nxt else "false"
        if nxt:
            try:
                from core.tts_gpu_guard import tts_gpu_guard
                tts_gpu_guard.start()
            except Exception:
                pass
        return f"GPU 자동 양보 감시자를 {'켰습니다' if nxt else '껐습니다'}."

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
                 "intro.js": "text/javascript", "sleep-overlay.js": "text/javascript",
                 "avatar.svg": "image/svg+xml",
                 "avatar-portrait.png": "image/png", "avatar-mouth.png": "image/png",
                 "lockscreen-sleep.png": "image/png",
                 "sleep-welcome.mp3": "audio/mpeg", "sleep-clear.mp3": "audio/mpeg",
                 "sleep-return.mp3": "audio/mpeg",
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

        text = greeting_text()
        wav_cache = greeting_cache.with_suffix(".wav.cache")
        gemini_profile = (DEFAULT_GEMINI_TTS_MODEL, GREETING_GEMINI_VOICE, DEFAULT_GEMINI_TTS_STYLE, text)
        gemini_key = _greeting_key("gemini-boot-v2", *gemini_profile)
        # 이전 버전의 WAV도 동일 모델·음성·스타일·문구일 때만 재사용합니다.
        legacy_gemini_key = _greeting_key("gemini", *gemini_profile)
        gemini_headers = {**NO_STORE, "X-Piru-Greeting-Voice": GREETING_GEMINI_VOICE}
        edge_headers = {**NO_STORE, "X-Piru-Greeting-Voice": GREETING_VOICE}
        async def split_headers(audio: bytes) -> dict:
            split = await asyncio.to_thread(greeting_split_ms, audio, text)
            return {"X-Piru-Greeting-Split": str(split)} if split else {}

        cached_wav = await asyncio.to_thread(_read_greeting, wav_cache, gemini_key, legacy_gemini_key)
        if cached_wav is not None:
            audio, _ = cached_wav
            if audio.startswith(b"RIFF") and audio[8:12] == b"WAVE":
                return Response(audio, media_type="audio/wav", headers={
                    **gemini_headers, **await split_headers(audio), "X-Piru-Greeting-Source": "gemini-cache"})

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
                return Response(audio, media_type="audio/wav", headers={
                    **gemini_headers, **await split_headers(audio), "X-Piru-Greeting-Source": "gemini-live"})

            key = _greeting_key("edge", GREETING_VOICE, GREETING_RATE, GREETING_PITCH, text)
            cached = await asyncio.to_thread(_read_greeting, greeting_cache, key)
            if cached is not None:
                audio, marks = cached
                return Response(audio, media_type="audio/mpeg", headers={**edge_headers, "X-Piru-Greeting-Source": "edge-cache", "X-Piru-Speech-Marks": marks})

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
                return Response(audio, media_type="audio/mpeg", headers={**edge_headers, "X-Piru-Greeting-Source": "edge-live", "X-Piru-Speech-Marks": marks})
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
        elif operation == "toggle":
            if session.mode != "workspace":
                raise HTTPException(409, "피루 관리자 모드에서만 변경할 수 있습니다.")
            try:
                session.feedback = await asyncio.to_thread(toggle_control, body.action)
            except (OSError, RuntimeError) as err:
                raise HTTPException(400, str(err)) from err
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
        controls = await asyncio.to_thread(read_controls) if session.mode == "workspace" else None
        return {
            "mode": session.mode,
            "preview": is_preview,
            "voice": session.voice_state,
            "feedback": feedback,
            "pending": POWER_LABELS.get(pending, ""),
            "confirmation": session.confirmation if pending else "",
            "hub_token": settings.PIRU_ACCESS_TOKEN if session.mode == "workspace" and not is_preview else "",
            "hub_base": f"http://127.0.0.1:{settings.SERVER_PORT}" if session.mode == "workspace" and not is_preview else "",
            "controls": controls,
        }

    # 중앙 허브(server.py)에서만 절전 진입·복귀 오버레이 라우터 및 상주 감시자 연결
    if not is_preview and type(guard).__name__ == "SafeActionGuard":
        try:
            from core.sleep_overlay_ui import create_sleep_overlay_router
            from core.sleep_watcher import sleep_watcher

            router.include_router(
                create_sleep_overlay_router(
                    on_event=sleep_watcher.handle_overlay_event,
                    status_provider=sleep_watcher.get_status,
                    workspace_allowed=sleep_watcher.can_open_workspace,
                )
            )
            router.add_event_handler("startup", sleep_watcher.start)
            router.add_event_handler("shutdown", sleep_watcher.stop)
        except Exception as e:
            print(f"[SleepWatcher Warning] 라우터 연결 실패: {e}")

    return router
