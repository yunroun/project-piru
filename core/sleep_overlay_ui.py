"""
core/sleep_overlay_ui.py
피루(Piru) 절전 진입(3초 취소 대기와 눈 감기) 및 절전 복귀
오버레이 전용 FastAPI 라우터와 UI를 제공합니다.
- 기존 부팅 셸(core/boot_shell_assets/)의 움직이는 아바타 초상화를 재사용합니다.
- 음성("오셨군요.", "이전 화면으로 돌아갑니다.")은 data/boot_shell_voice/에 WAV/MP3로 캐시해 지연 없이 재생합니다.
- 음성 엔진 순서는 .env의 PIRU_TTS_ENGINE을 따릅니다(qwen3이면 로컬 Qwen3 음성 복제 → Gemini Kore → Edge SunHi → Windows).
  캐시는 엔진별로 따로 저장해, 폴백 음성으로 만든 캐시가 1순위 음성을 계속 가리지 않게 합니다.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import secrets
import subprocess
import tempfile
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from core.boot_shell_ui import AVATAR, NO_STORE, PAGE_HEADERS, _require_local, render_boot_shell
from core.config import BASE_DIR, settings

KST = timezone(timedelta(hours=9))
VOICE_CACHE_DIR = BASE_DIR / "data" / "boot_shell_voice"

VOICE_LINES: Dict[str, str] = {
    "welcome": "오셨군요.",
    "return": "이전 화면으로 돌아갑니다.",
    "briefing_clear": "특이사항 없습니다.",
}


# 오버레이 음성 합성 전체 제한 시간. sleep-overlay.js의 /voice 요청 제한(19초)보다 짧아야 합니다.
VOICE_BUDGET_SEC = 17.0
GREETING_GEMINI_VOICE = "Kore"
FALLBACK_EDGE_VOICE = "ko-KR-SunHiNeural"


def _voice_cache_path(kind: str, ext: str, engine: str) -> Path:
    """엔진별로 캐시를 나눠, 폴백 음성으로 만든 캐시가 1순위 음성을 영구히 가리지 않게 합니다."""
    VOICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    text = VOICE_LINES.get(kind, "")
    digest = hashlib.sha256(f"sleep-overlay-v2:{engine}:{kind}:{text}".encode("utf-8")).hexdigest()[:12]
    return VOICE_CACHE_DIR / f"overlay_{kind}_{engine}_{digest}.{ext}"


def _read_cached(path: Optional[Path], *, wav: bool) -> bytes:
    if not path or not path.is_file() or path.stat().st_size <= (44 if wav else 100):
        return b""
    raw = path.read_bytes()
    if wav and not (raw.startswith(b"RIFF") and raw[8:12] == b"WAVE"):
        return b""
    return raw


def _windows_voice(text: str) -> bytes:
    if os.name != "nt":
        return b""
    script = (BASE_DIR / "voice" / "windows_tts.ps1").read_text(encoding="utf-8")
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    output = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        input=text.encode("utf-8"), capture_output=True, timeout=5,
        creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    ).stdout
    return output if output.startswith(b"RIFF") and output[8:12] == b"WAVE" else b""


async def _synthesize_or_load_voice(kind: str, *, narration: str = "", cached_only: bool = False) -> tuple[bytes, str, str]:
    """(audio_bytes, media_type, source) 반환. 캐시가 있으면 즉시 반환합니다.
    cached_only=True면 합성하지 않고 엔진 우선순위대로 이미 만들어 둔 캐시만 찾습니다."""
    text = narration or VOICE_LINES.get(kind)
    if not text:
        return b"", "audio/wav", "none"
    deadline = time.monotonic() + VOICE_BUDGET_SEC

    def remaining(limit: float) -> float:
        return max(0.5, min(limit, deadline - time.monotonic()))

    # 짧은 고정 문구만 엔진별로 캐시합니다(브리핑 낭독은 매번 내용이 달라 캐시하지 않음).
    def cache_path(engine: str, ext: str) -> Optional[Path]:
        return None if narration else _voice_cache_path(kind, ext, engine)

    try:
        from voice.tts import PiruTTS, DEFAULT_GEMINI_TTS_MODEL, DEFAULT_GEMINI_TTS_STYLE
        tts = PiruTTS(
            follow_mode=False,
            gemini_model=DEFAULT_GEMINI_TTS_MODEL,
            gemini_voice=GREETING_GEMINI_VOICE,
            gemini_style=DEFAULT_GEMINI_TTS_STYLE,
        )
    except Exception:
        tts = None

    # 엔진 순서는 .env의 PIRU_TTS_ENGINE을 따릅니다: qwen3이면 로컬 음성 복제가 1순위.
    wav_engines = []
    if tts is not None and tts._should_use_qwen3():
        wav_engines.append(("qwen3", tts.synthesize_qwen3_wav, 12.0))
    if tts is not None:
        wav_engines.append(("gemini-kore", tts.synthesize_gemini_wav, 6.0 if narration else 12.0))

    def finish(engine: str, raw: bytes) -> bytes:
        # 이전에 만든 Qwen3 캐시도 끝이 끊기지 않게 꼬리를 다듬어 재생합니다(조용히 끝나면 그대로).
        if engine != "qwen3":
            return raw
        from voice.tts import finish_wav_tail
        return finish_wav_tail(raw)

    if cached_only:
        if narration:
            return b"", "audio/wav", "none"
        for engine, _, _ in wav_engines:
            raw = await asyncio.to_thread(_read_cached, cache_path(engine, "wav"), wav=True)
            if raw:
                return await asyncio.to_thread(finish, engine, raw), "audio/wav", f"{engine}-cache"
        raw = await asyncio.to_thread(_read_cached, cache_path("edge-sunhi", "mp3"), wav=False)
        return (raw, "audio/mpeg", "edge-cache") if raw else (b"", "audio/wav", "none")

    for engine, synthesize, limit in wav_engines:
        path = cache_path(engine, "wav")
        raw = await asyncio.to_thread(_read_cached, path, wav=True)
        if raw:
            return await asyncio.to_thread(finish, engine, raw), "audio/wav", f"{engine}-cache"
        if deadline - time.monotonic() < 1.0:
            break
        try:
            with tempfile.TemporaryDirectory(prefix="piru-overlay-tts-") as tmp:
                out_wav = Path(tmp) / "line.wav"
                if await synthesize(text, out_wav, timeout=remaining(limit)):
                    raw = await asyncio.to_thread(out_wav.read_bytes)
                    if raw.startswith(b"RIFF") and raw[8:12] == b"WAVE":
                        if path:
                            await asyncio.to_thread(path.write_bytes, raw)
                        return raw, "audio/wav", f"{engine}-live"
        except Exception:
            pass

    # Edge-TTS 한국어 폴백
    mp3_path = cache_path("edge-sunhi", "mp3")
    raw = await asyncio.to_thread(_read_cached, mp3_path, wav=False)
    if raw:
        return raw, "audio/mpeg", "edge-cache"
    try:
        import edge_tts
        with tempfile.TemporaryDirectory(prefix="piru-overlay-edge-") as tmp:
            out_mp3 = Path(tmp) / "line.mp3"
            comm = edge_tts.Communicate(text, voice=FALLBACK_EDGE_VOICE, rate="+0%", pitch="+0Hz")
            await asyncio.wait_for(comm.save(str(out_mp3)), timeout=remaining(5.0))
            if out_mp3.is_file() and out_mp3.stat().st_size > 100:
                raw = await asyncio.to_thread(out_mp3.read_bytes)
                if mp3_path:
                    await asyncio.to_thread(mp3_path.write_bytes, raw)
                return raw, "audio/mpeg", "edge-live"
    except Exception:
        pass

    try:
        raw = await asyncio.to_thread(_windows_voice, text)
        if raw:
            return raw, "audio/wav", "windows-local"
    except (OSError, subprocess.SubprocessError):
        pass

    return b"", "audio/wav", "unavailable"


def _format_away_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec}초"
    mins = sec // 60
    if mins < 60:
        return f"{mins}분"
    hours = mins // 60
    rem = mins % 60
    return f"{hours}시간 {rem}분" if rem else f"{hours}시간"


async def collect_away_briefing(away_seconds: int = 0) -> Dict[str, Any]:
    """자리를 비운 동안의 변화·이슈를 빠르게(1.5초 이내) 수집해 보드 카드 리스트로 반환합니다."""
    now = datetime.now(KST)
    cards: List[Dict[str, Any]] = []
    failed_checks: List[str] = []
    has_changes = False

    # 0. 다가오는 일정 (로컬 캘린더 캐시에서 오늘·내일 일정 즉시 읽기)
    try:
        cal_cache = BASE_DIR / "data" / "calendar_cache.json"
        if cal_cache.is_file():
            import json as _json
            raw_cal = await asyncio.to_thread(cal_cache.read_text, "utf-8")
            cal_data = _json.loads(raw_cal)
            today_key = now.strftime("%Y-%m-%d")
            tomorrow_key = (now + timedelta(days=1)).strftime("%Y-%m-%d")
            upcoming: List[str] = []
            for month_map in (cal_data.values() if isinstance(cal_data, dict) else []):
                if not isinstance(month_map, dict):
                    continue
                for day_key, prefix in ((today_key, "오늘"), (tomorrow_key, "내일")):
                    for ev in (month_map.get(day_key) or []):
                        if not isinstance(ev, dict):
                            continue
                        t_str = str(ev.get("time") or "").strip()
                        title = str(ev.get("summary") or "").strip()
                        if title:
                            upcoming.append(f"{prefix} {t_str} {title}".strip())
            if upcoming:
                has_changes = True
                preview = " · ".join(upcoming[:2])
                cards.append({
                    "badge": "다가오는 일정",
                    "tone": "info",
                    "title": f"오늘·내일 일정 {len(upcoming)}건",
                    "body": preview + (" 외" if len(upcoming) > 2 else ""),
                    "narration": f"다가오는 일정이 {len(upcoming)}건 있습니다. {upcoming[0]}.",
                })
    except Exception:
        failed_checks.append("일정")

    # 1. LLM 텔레메트리: 최근 오류 / Failover 이슈
    try:
        from core.llm_telemetry import llm_telemetry
        since = now - timedelta(seconds=min(max(0, away_seconds), 31_536_000))
        err_calls, switches, latest = await asyncio.to_thread(llm_telemetry.get_incidents_since, since)
        if switches or err_calls:
            has_changes = True
            detail = (
                f"최근 전환: {latest.get('from_model', '')} → {latest.get('to_model', '')}"
                if latest else f"부재중 LLM 오류 {err_calls}건 감지"
            )
            cards.append({
                "badge": "LLM 이슈",
                "tone": "warn",
                "title": f"모델 전환 {switches}건 · 오류 {err_calls}건",
                "body": detail,
                "narration": f"모델 전환은 {switches}건, 오류는 {err_calls}건 있었습니다.",
            })
    except Exception:
        failed_checks.append("모델 상태")

    # 2. 할 일(Todo) 미완료 항목 요약
    try:
        from tools.registry import registry
        if "todo_manager" in registry.tools:
            res = await asyncio.wait_for(
                registry.execute_tool("todo_manager", {"action": "list"}, quiet=True), timeout=1.2,
            )
            if isinstance(res, dict):
                items = res.get("pending_tasks") or res.get("todos") or []
                pending = [it for it in items if not it.get("done") and not it.get("completed")]
                if pending:
                    has_changes = True
                    preview = ", ".join(str(it.get("title") or it.get("task") or it)[:28] for it in pending[:3])
                    cards.append({
                        "badge": "할 일",
                        "tone": "info",
                        "title": f"진행 대기 할 일 {len(pending)}건",
                        "body": preview + (" 외" if len(pending) > 3 else ""),
                        "narration": f"아직 완료하지 않은 할 일이 {len(pending)}건 있습니다.",
                    })
    except Exception:
        failed_checks.append("할 일")

    # 3. GPU 자동 양보 / 로컬 음성 상태
    try:
        from core.tts_gpu_guard import tts_gpu_guard
        st = tts_gpu_guard.get_status()
        if st.get("auto_paused"):
            has_changes = True
            cards.append({
                "badge": "GPU 가드",
                "tone": "warn",
                "title": "Qwen3-TTS VRAM 양보 중",
                "body": st.get("paused_reason") or "무거운 GPU 작업이 감지되어 일시 중지되었습니다.",
                "narration": "피루의 로컬 음성은 그래픽 메모리를 양보하느라 잠시 멈춰 있습니다.",
            })
    except Exception:
        failed_checks.append("GPU 상태")

    # 4. 조회 실패 항목이 있으면 '특이사항 없음'으로 뭉개지 않고 정직하게 표시
    if failed_checks:
        has_changes = True
        joined = ", ".join(failed_checks)
        cards.append({
            "badge": "확인 불가",
            "tone": "warn",
            "title": "일부 항목을 확인하지 못했습니다",
            "body": f"조회 실패: {joined}",
            "narration": f"{joined} 항목은 확인하지 못했습니다.",
        })

    # 5. 모든 조회가 정상이고 변화가 없을 때만 '특이사항 없음' 표시
    if not cards:
        cards.append({
            "badge": "정상",
            "tone": "ok",
            "title": "특이사항 없음",
            "body": "자리를 비우신 동안 새로운 오류나 긴급 이슈가 발생하지 않았습니다.",
        })

    return {
        "now_label": now.strftime("%Y-%m-%d %H:%M"),
        "away_seconds": max(0, int(away_seconds)),
        "away_label": _format_away_duration(away_seconds) if away_seconds > 0 else "잠시",
        "user_call_name": settings.USER_CALL_NAME,
        "has_changes": has_changes,
        "cards": cards,
    }


class OverlayEvent(BaseModel):
    event: Literal["resume_done", "sleep_cancel", "sleep_commit"]
    mode: Literal["resume", "sleep"]
    preview: bool = False


def create_sleep_overlay_router(
    on_event: Optional[Callable[[OverlayEvent, str], bool]] = None,
    status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    workspace_allowed: Optional[Callable[[str], bool]] = None,
) -> APIRouter:
    router = APIRouter(prefix="/sleep-overlay", tags=["sleep-overlay"])
    briefings: OrderedDict[str, tuple[float, str]] = OrderedDict()

    @router.get("/status")
    def overlay_status(request: Request):
        _require_local(request)
        return JSONResponse(status_provider() if status_provider else {"enabled": False}, headers=NO_STORE)

    @router.get("", response_class=HTMLResponse)
    def overlay_page(request: Request, mode: str = Query("resume"), away: int = Query(0), preview: int = Query(0)):
        _require_local(request)
        safe_mode = "sleep" if mode == "sleep" else "resume"
        html = render_boot_shell(AVATAR.is_file(), overlay=safe_mode, away=away, preview=bool(preview))
        return HTMLResponse(html, headers=PAGE_HEADERS)

    @router.get("/briefing")
    async def overlay_briefing(request: Request, away: int = Query(0)):
        _require_local(request)
        data = await collect_away_briefing(away_seconds=away)
        if data["has_changes"]:
            parts = [card.pop("narration") for card in data["cards"] if "narration" in card]
            narration = " ".join(parts)
        else:
            narration = VOICE_LINES["briefing_clear"]
        narration_id = secrets.token_urlsafe(18)
        briefings[narration_id] = (time.monotonic() + 120, narration)
        if len(briefings) > 32:
            briefings.popitem(last=False)
        return JSONResponse({**data, "narration": narration, "narration_id": narration_id}, headers=NO_STORE)

    @router.post("/voice")
    async def overlay_voice(request: Request, kind: str = Query("welcome"), narration_id: str = Query(""),
                            cached: int = Query(0)):
        _require_local(request)
        if kind == "briefing":
            deadline, narration = briefings.get(narration_id, (0, ""))
            if deadline <= time.monotonic() or not narration:
                raise HTTPException(404, "브리핑 음성 요청이 만료되었습니다.")
            if narration == VOICE_LINES["briefing_clear"]:
                audio, media_type, source = await _synthesize_or_load_voice("briefing_clear", cached_only=bool(cached))
            else:
                audio, media_type, source = await _synthesize_or_load_voice(
                    kind, narration=narration, cached_only=bool(cached))
        elif kind in VOICE_LINES:
            audio, media_type, source = await _synthesize_or_load_voice(kind, cached_only=bool(cached))
        else:
            raise HTTPException(404, "알 수 없는 음성 문구입니다.")
        if not audio:
            return Response(status_code=204, headers=NO_STORE)
        return Response(audio, media_type=media_type, headers={**NO_STORE, "X-Piru-Voice-Source": source})

    @router.post("/workspace")
    async def overlay_workspace(request: Request):
        _require_local(request)
        ticket = request.headers.get("x-piru-overlay", "")
        if not ticket or not workspace_allowed or not await asyncio.to_thread(workspace_allowed, ticket):
            raise HTTPException(403, "실행 중인 복귀 오버레이에서 열 수 있습니다.")
        return JSONResponse({"hub_token": settings.PIRU_ACCESS_TOKEN}, headers=NO_STORE)

    @router.post("/event")
    async def overlay_event(request: Request, payload: OverlayEvent):
        _require_local(request)
        if (payload.event == "resume_done") != (payload.mode == "resume"):
            raise HTTPException(400, "현재 오버레이에 해당하지 않는 동작입니다.")
        ticket = request.headers.get("x-piru-overlay", "")
        if not (payload.preview and not ticket):
            if not ticket or not on_event or not await asyncio.to_thread(on_event, payload, ticket):
                raise HTTPException(403, "실행 중인 절전 오버레이만 제어할 수 있습니다.")
        return JSONResponse({"ok": True, "event": payload.event}, headers=NO_STORE)

    return router
