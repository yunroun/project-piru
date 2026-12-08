"""
voice/tts.py
피루(Piru) 자연스러운 대화형 TTS 엔진
- 0순위(선택): 로컬 Qwen3-TTS 음성 복제 서버 (`http://127.0.0.1:9881/tts`, voice/qwen_tts_server.py) — PIRU_TTS_ENGINE=qwen3일 때만
- 1순위: 로컬 GPT-SoVITS 음성 복제 서버 (`http://127.0.0.1:9880/tts`, 레퍼런스 WAV 기반 무료·무제한·오프라인)
- 2순위: Gemini 2.5 Native TTS (`gemini-2.5-flash-preview-tts`, 기본 보이스: 3번 중음 `Kore`)
- 3순위: Edge-TTS (`ko-KR-SunHiNeural` 등)
- 4순위: Windows 내장 SAPI(SpeechSynthesizer) 오프라인 폴백
"""

import asyncio
import os
import re
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import AsyncGenerator, Optional

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

_gemini_tts_cooldown_until: float = 0.0
GEMINI_TTS_429_COOLDOWN_SEC = 300.0
_gptsovits_cooldown_until: float = 0.0
GPTSOVITS_OFFLINE_COOLDOWN_SEC = 45.0
_qwen3_cooldown_until: float = 0.0

BASE_DIR = Path(__file__).resolve().parent.parent


def finish_wav_tail(raw: bytes, *, fade_ms: int = 60, pad_ms: int = 220) -> bytes:
    """소리가 큰 상태로 뚝 끝나는 16비트 WAV에 짧은 페이드아웃과 꼬리 무음을 붙입니다.
    로컬 Qwen3-TTS는 짧은 문장에서 마지막 음절의 여운이 잦아들기 전에 생성을 멈춰 끝이 끊겨 들립니다.
    이미 조용히 끝나는 파일은 그대로 돌려주므로 여러 번 적용해도 안전합니다."""
    import io
    import sys
    from array import array

    try:
        with wave.open(io.BytesIO(raw)) as src:
            params = src.getparams()
            frames = src.readframes(params.nframes)
    except (wave.Error, EOFError):
        return raw
    if params.sampwidth != 2 or not params.nframes:
        return raw
    samples = array("h", frames)
    if sys.byteorder != "little":
        samples.byteswap()
    ch, sr = params.nchannels, params.framerate
    quiet_tail = samples[-int(sr * 0.12) * ch:]
    if not quiet_tail or max(abs(s) for s in quiet_tail) < 300:
        return raw
    fade = min(int(sr * fade_ms / 1000), len(samples) // ch)
    start = len(samples) - fade * ch
    for i in range(fade * ch):
        samples[start + i] = int(samples[start + i] * (1.0 - (i // ch + 1) / fade))
    samples.extend([0] * (int(sr * pad_ms / 1000) * ch))
    if sys.byteorder != "little":
        samples.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setnchannels(ch)
        dst.setsampwidth(2)
        dst.setframerate(sr)
        dst.writeframes(samples.tobytes())
    return out.getvalue()


DEFAULT_TTS_ENGINE = os.getenv("PIRU_TTS_ENGINE", "auto").strip().lower()
DEFAULT_GPTSOVITS_URL = os.getenv("PIRU_GPTSOVITS_URL", "http://127.0.0.1:9880").strip().rstrip("/")
DEFAULT_GPTSOVITS_REF_AUDIO = os.getenv(
    "PIRU_GPTSOVITS_REF_AUDIO",
    str(BASE_DIR / "data" / "voice_ref" / "piru_ref.wav"),
).strip()
DEFAULT_GPTSOVITS_REF_TEXT = os.getenv("PIRU_GPTSOVITS_REF_TEXT", "").strip()
DEFAULT_GPTSOVITS_REF_LANG = os.getenv("PIRU_GPTSOVITS_REF_LANG", "ko").strip() or "ko"
DEFAULT_GPTSOVITS_SPEED = float(os.getenv("PIRU_GPTSOVITS_SPEED", "1.0") or "1.0")


def _env_num(name: str, default: float, cast=float):
    try:
        return cast(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return cast(default)


# 문장 분할: llm 응답은 이미 split_sentences()로 문장 단위로 들어오므로 서버에서 다시 쉼표마다 자르지 않음(cut0).
# cut5는 "호칭," 같은 5자 안팎 조각을 문맥 없이 따로 합성해 모음이 뭉개지는(예: ㅗ→ㅓ) 원인이었음.
DEFAULT_GPTSOVITS_SPLIT = os.getenv("PIRU_GPTSOVITS_SPLIT", "cut0").strip() or "cut0"
# GPT(t2s) 샘플링: api_v2 기본값(top_k=15, top_p=1, temperature=1)보다 보수적으로 잡아 발음 흔들림을 줄임
DEFAULT_GPTSOVITS_TOP_K = _env_num("PIRU_GPTSOVITS_TOP_K", 5, int)
DEFAULT_GPTSOVITS_TOP_P = _env_num("PIRU_GPTSOVITS_TOP_P", 0.8)
DEFAULT_GPTSOVITS_TEMPERATURE = _env_num("PIRU_GPTSOVITS_TEMPERATURE", 0.7)
# 보조 레퍼런스(`<ref>_aux*.wav`)는 음색 임베딩 평균에만 쓰이며 화자 유사도를 올리므로 기본 사용
DEFAULT_GPTSOVITS_USE_AUX = os.getenv("PIRU_GPTSOVITS_USE_AUX", "1").strip().lower() not in ("0", "false", "no", "off")
# 로컬 Qwen3-TTS 서버 (voice/qwen_tts_server.py). PIRU_TTS_ENGINE=qwen3일 때 1순위, 실패 시 기존 순서로 폴백
DEFAULT_QWEN3_URL = os.getenv("PIRU_QWEN3_URL", "http://127.0.0.1:9881").strip().rstrip("/")

DEFAULT_GEMINI_TTS_MODEL = os.getenv("PIRU_GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts").strip()
DEFAULT_GEMINI_TTS_VOICE = os.getenv("PIRU_GEMINI_TTS_VOICE", "Kore").strip()
DEFAULT_GEMINI_TTS_STYLE = os.getenv(
    "PIRU_GEMINI_TTS_STYLE",
    "맑고 단정한 중음 톤의 신뢰감 있는 한국인 여성 비서처럼, 과장 없이 담백하고 자연스러운 대화체로 말해 주세요",
).strip()

DEFAULT_VOICE = os.getenv("PIRU_TTS_VOICE", "ko-KR-SunHiNeural")
DEFAULT_RATE = os.getenv("PIRU_TTS_RATE", "+5%")


def clean_text_for_speech(text: str) -> str:
    """음성으로 읽기에 부적합한 마크다운·URL·시스템 상태 태그를 자연스럽게 정리합니다."""
    if not text:
        return ""
    # *(도구 '...' 실행 중...)* 같은 내부 진행 알림 제거
    cleaned = re.sub(r"\*\([^)]*\)\*", "", text)
    # 코드 블록 및 URL 제거
    cleaned = re.sub(r"```[\s\S]*?```", " 코드 블록은 화면을 확인해 주십시오. ", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    # 마크다운 기호 및 이모지 정리
    cleaned = re.sub(r"[#*_`~>|]", " ", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def split_sentences(buffer: str):
    """버퍼에서 완성된 한국어/영어 문장들을 분리하고 남은 미완성 조각을 반환합니다."""
    parts = re.split(r"(?<=[.!?。\n])\s+", buffer)
    if len(parts) <= 1:
        return [], buffer
    completed = [p.strip() for p in parts[:-1] if p.strip()]
    remainder = parts[-1]
    return completed, remainder


class PiruTTS:
    def __init__(
        self,
        voice: str = DEFAULT_VOICE,
        rate: str = DEFAULT_RATE,
        *,
        pitch: str = "+0Hz",
        follow_mode: bool = True,
        engine: str = DEFAULT_TTS_ENGINE,
        gemini_voice: str = DEFAULT_GEMINI_TTS_VOICE,
        gemini_style: str = DEFAULT_GEMINI_TTS_STYLE,
        gemini_model: str = DEFAULT_GEMINI_TTS_MODEL,
        gptsovits_url: str = DEFAULT_GPTSOVITS_URL,
        gptsovits_ref_audio: str = DEFAULT_GPTSOVITS_REF_AUDIO,
        gptsovits_ref_text: str = DEFAULT_GPTSOVITS_REF_TEXT,
        gptsovits_ref_lang: str = DEFAULT_GPTSOVITS_REF_LANG,
        gptsovits_speed: float = DEFAULT_GPTSOVITS_SPEED,
        qwen3_url: str = DEFAULT_QWEN3_URL,
    ):
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.follow_mode = follow_mode
        self.engine = (engine or "auto").strip().lower()
        self.gemini_voice = gemini_voice or DEFAULT_GEMINI_TTS_VOICE
        self.gemini_style = gemini_style or DEFAULT_GEMINI_TTS_STYLE
        self.gemini_model = gemini_model or DEFAULT_GEMINI_TTS_MODEL
        self.gptsovits_url = (gptsovits_url or DEFAULT_GPTSOVITS_URL).rstrip("/")
        self.gptsovits_ref_audio = gptsovits_ref_audio or DEFAULT_GPTSOVITS_REF_AUDIO
        self.gptsovits_ref_text = gptsovits_ref_text or DEFAULT_GPTSOVITS_REF_TEXT
        self.gptsovits_ref_lang = gptsovits_ref_lang or DEFAULT_GPTSOVITS_REF_LANG
        self.gptsovits_speed = float(gptsovits_speed or 1.0)
        self.gptsovits_split = DEFAULT_GPTSOVITS_SPLIT
        self.gptsovits_top_k = DEFAULT_GPTSOVITS_TOP_K
        self.gptsovits_top_p = DEFAULT_GPTSOVITS_TOP_P
        self.gptsovits_temperature = DEFAULT_GPTSOVITS_TEMPERATURE
        self.gptsovits_use_aux = DEFAULT_GPTSOVITS_USE_AUX
        self.qwen3_url = (qwen3_url or "").rstrip("/")
        self._gemini_client = None
        self._mixer_ready = False
        self._stop_event = threading.Event()
        self.is_speaking = False
        self._stream_active = False
        self._stream_reported = False

    def _resolve_gptsovits_ref(self) -> tuple[Optional[Path], str]:
        ref_path = Path(self.gptsovits_ref_audio) if self.gptsovits_ref_audio else None
        if not ref_path or not ref_path.is_file():
            return None, ""
        prompt_text = (self.gptsovits_ref_text or "").strip()
        if not prompt_text:
            sidecar = ref_path.with_suffix(".txt")
            if sidecar.is_file():
                try:
                    prompt_text = sidecar.read_text(encoding="utf-8").strip()
                except OSError:
                    prompt_text = ""
        return ref_path.resolve(), prompt_text

    def _should_use_qwen3(self) -> bool:
        """PIRU_TTS_ENGINE=qwen3일 때만 사용 (auto는 기존 순서 유지 — 꺼진 포트 탐색 지연 방지).
        한국어 전용 설정이므로 영어 튜터 모드에서는 건너뜀."""
        if self.engine != "qwen3" or not self.qwen3_url:
            return False
        if time.monotonic() < _qwen3_cooldown_until:
            return False
        return not self._is_english_mode()

    @staticmethod
    def _normalize_for_local_tts(text: str) -> str:
        from voice.ko_normalize import normalize_ko
        try:
            from core.config import settings
            call_name = getattr(settings, "USER_CALL_NAME", "") or ""
        except Exception:
            call_name = ""
        return normalize_ko(text, call_name)

    def _synthesize_qwen3_sync(self, text: str, output_path: Path, timeout: float) -> bool:
        import httpx

        with httpx.Client(
            timeout=httpx.Timeout(connect=0.5, read=timeout, write=5.0, pool=1.0),
            trust_env=False,
        ) as client:
            resp = client.post(f"{self.qwen3_url}/tts", json={"text": self._normalize_for_local_tts(text)})
            resp.raise_for_status()
            data = resp.content
        if not data or not (data.startswith(b"RIFF") and data[8:12] == b"WAVE"):
            return False
        data = finish_wav_tail(data)  # 마지막 음절이 뚝 끊기지 않게
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(data)
        return output_path.stat().st_size > 0

    async def synthesize_qwen3_wav(self, text: str, output_path: Path, *, timeout: float = 20.0) -> bool:
        """로컬 Qwen3-TTS 서버로 레퍼런스 음성 복제 WAV를 생성합니다 (꺼져 있으면 45초간 재시도 생략)."""
        global _qwen3_cooldown_until
        if not self._should_use_qwen3():
            return False
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._synthesize_qwen3_sync, text, output_path, timeout),
                timeout=timeout + 1.0,
            )
        except Exception as e:
            _qwen3_cooldown_until = time.monotonic() + GPTSOVITS_OFFLINE_COOLDOWN_SEC
            if self.engine == "qwen3":
                print(f"[PiruTTS Fallback] 로컬 Qwen3-TTS 미응답({str(e)[:60]}) -> 다음 TTS 엔진 전환")
            return False

    def _should_use_gptsovits(self) -> bool:
        if self.engine in ("edge", "gemini"):
            return False
        if not self.gptsovits_url:
            return False
        if time.monotonic() < _gptsovits_cooldown_until:
            return False
        ref_path, _ = self._resolve_gptsovits_ref()
        return ref_path is not None

    def _is_english_mode(self) -> bool:
        """영어 회화 튜터 모드 여부 (core.modes.Mode는 `id`/`speech_lang` 필드를 가짐)"""
        if not self.follow_mode:
            return False
        try:
            from core.modes import mode_manager
            mode = mode_manager.current()
            return getattr(mode, "id", "") == "english" or str(getattr(mode, "speech_lang", "")).lower().startswith("en")
        except Exception:
            return False

    def _detect_text_lang(self, text: str) -> str:
        if self._is_english_mode():
            return "en"
        ko_chars = sum(1 for ch in text if "\uac00" <= ch <= "\ud7a3")
        en_chars = sum(1 for ch in text if "a" <= ch.lower() <= "z")
        if en_chars > ko_chars * 2 and en_chars >= 6:
            return "en"
        return "ko"

    def _build_gptsovits_payload(self, text: str, ref_path: Path, prompt_text: str) -> dict:
        """api_v2 `/tts` 요청 본문 (발음 안정화 파라미터 포함)"""
        payload = {
            "text": text,
            "text_lang": self._detect_text_lang(text),
            "ref_audio_path": str(ref_path),
            "prompt_text": prompt_text,
            "prompt_lang": self.gptsovits_ref_lang,
            "text_split_method": self.gptsovits_split,
            "top_k": self.gptsovits_top_k,
            "top_p": self.gptsovits_top_p,
            "temperature": self.gptsovits_temperature,
            "speed_factor": self.gptsovits_speed,
            "media_type": "wav",
            "streaming_mode": False,
        }
        if self.gptsovits_use_aux:
            aux_refs = sorted(
                str(p.resolve())
                for p in ref_path.parent.glob(f"{ref_path.stem}_aux*.wav")
                if p.is_file() and p.resolve() != ref_path
            )
            if aux_refs:
                payload["aux_ref_audio_paths"] = aux_refs
        return payload

    def _synthesize_gptsovits_sync(self, text: str, output_path: Path, timeout: float = 20.0) -> bool:
        import httpx

        ref_path, prompt_text = self._resolve_gptsovits_ref()
        if ref_path is None:
            return False

        payload = self._build_gptsovits_payload(text, ref_path, prompt_text)
        with httpx.Client(
            timeout=httpx.Timeout(connect=0.5, read=timeout, write=5.0, pool=1.0),
            trust_env=False,
        ) as client:
            resp = client.post(f"{self.gptsovits_url}/tts", json=payload)
            resp.raise_for_status()
            data = resp.content
        if not data or not (data.startswith(b"RIFF") and data[8:12] == b"WAVE"):
            return False
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(data)
        return output_path.exists() and output_path.stat().st_size > 0

    async def synthesize_gptsovits_wav(self, text: str, output_path: Path, *, timeout: float = 20.0) -> bool:
        """로컬 GPT-SoVITS api_v2 서버로 레퍼런스 음성 복제 WAV를 생성합니다."""
        global _gptsovits_cooldown_until
        if not self._should_use_gptsovits():
            return False
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._synthesize_gptsovits_sync, text, output_path, timeout),
                timeout=timeout + 1.0,
            )
        except Exception as e:
            _gptsovits_cooldown_until = time.monotonic() + GPTSOVITS_OFFLINE_COOLDOWN_SEC
            print(f"[PiruTTS Fallback] 로컬 GPT-SoVITS 미응답({str(e)[:60]}) -> 다음 TTS 엔진 전환")
            return False

    def _get_gemini_client(self):
        if self._gemini_client is not None:
            return self._gemini_client
        try:
            from core.config import settings
            api_key = (settings.GEMINI_API_KEY or "").strip()
            if not api_key or api_key == "your_gemini_api_key_here":
                return None
            from google import genai
            self._gemini_client = genai.Client(api_key=api_key)
            return self._gemini_client
        except Exception:
            return None

    def _should_use_gemini(self) -> bool:
        if self.engine == "edge":
            return False
        if time.monotonic() < _gemini_tts_cooldown_until:
            return False
        return self._get_gemini_client() is not None

    @staticmethod
    def _write_pcm_wav(pcm_bytes: bytes, output_path: Path, sample_rate: int = 24000) -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_bytes)

    def _synthesize_gemini_sync(self, text: str, output_path: Path) -> bool:
        client = self._get_gemini_client()
        if client is None:
            return False
        from google.genai import types

        style = self.gemini_style
        if self._is_english_mode():
            style = "Natural, friendly, clear mid-tone female English tutor speaking smoothly in a warm conversational cadence"

        prompt = f'{style}:\n"{text}"'
        resp = client.models.generate_content(
            model=self.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(
                            voice_name=self.gemini_voice
                        )
                    )
                ),
            ),
        )
        audio_data = None
        mime = ""
        for cand in (resp.candidates or []):
            for part in (cand.content.parts or []):
                if getattr(part, "inline_data", None) and part.inline_data.data:
                    audio_data = part.inline_data.data
                    mime = part.inline_data.mime_type or ""
                    break
            if audio_data:
                break
        if not audio_data:
            return False

        output_path.parent.mkdir(parents=True, exist_ok=True)
        if "wav" in mime.lower():
            output_path.write_bytes(audio_data)
        else:
            self._write_pcm_wav(audio_data, output_path, sample_rate=24000)
        return output_path.exists() and output_path.stat().st_size > 0

    async def synthesize_gemini_wav(self, text: str, output_path: Path, *, timeout: float = 15.0) -> bool:
        """Gemini 2.5 Native TTS(기본 Kore 중음)로 자연스러운 24kHz WAV 파일을 생성합니다."""
        global _gemini_tts_cooldown_until
        if time.monotonic() < _gemini_tts_cooldown_until:
            return False
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._synthesize_gemini_sync, text, output_path),
                timeout=timeout,
            )
        except Exception as e:
            err = str(e)
            if "429" in err or "RESOURCE_EXHAUSTED" in err:
                _gemini_tts_cooldown_until = time.monotonic() + GEMINI_TTS_429_COOLDOWN_SEC
                print("[PiruTTS Fallback] Gemini TTS 일일/분당 한도 초과(429) -> 5분간 불필요한 재시도 생략 후 Edge-TTS 전환")
            else:
                print(f"[PiruTTS Fallback] Gemini TTS 실패({err[:60]}) -> Edge-TTS 전환")
            return False

    @staticmethod
    def _report_speaking(on: bool) -> None:
        """[5-7] 반응형 아바타에 '말하는 중' 상태 보고 (허브가 아니면 HTTP로 전달, 실패 무시)"""
        try:
            from core.presence import presence
            presence.report("speaking", on, key="tts")
        except Exception:
            pass

    def _current_voice(self) -> str:
        """[5-7] 대화 모드 전용 음성 (영어 회화 튜터 → 영어·한국어 겸용 다국어 음성), 없으면 기본 음성"""
        if not self.follow_mode:
            return self.voice
        try:
            from core.modes import mode_manager
            return mode_manager.current().tts_voice or self.voice
        except Exception:
            return self.voice

    def stop(self) -> None:
        """현재 재생 중인 음성과 대기 중인 문장 스트림을 0.05초 내에 즉시 중단합니다."""
        self._stop_event.set()
        try:
            import pygame
            if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
                pygame.mixer.music.stop()
        except Exception:
            pass

    def reset_stop(self) -> None:
        self._stop_event.clear()

    def _ensure_mixer(self) -> bool:
        if self._mixer_ready:
            return True
        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            self._mixer_ready = True
            return True
        except Exception as e:
            print(f"[PiruTTS Warning] pygame 오디오 믹서 초기화 실패: {e}")
            return False

    def _play_mp3_sync(self, mp3_path: Path) -> None:
        if self._stop_event.is_set() or not self._ensure_mixer():
            return
        import pygame
        import time

        try:
            pygame.mixer.music.load(str(mp3_path))
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                if self._stop_event.is_set():
                    pygame.mixer.music.stop()
                    break
                time.sleep(0.04)
            pygame.mixer.music.unload()
        except Exception as e:
            print(f"[PiruTTS Warning] 오디오 재생 오류: {e}")

    def _speak_windows_sapi_sync(self, text: str) -> None:
        """오프라인 비상 폴백: Windows 내장 SAPI 음성 합성기 사용"""
        safe = text.replace("'", " ").replace('"', " ")
        ps_cmd = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 1; "
            f"$s.Speak('{safe}');"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # 창 없는 허브에서도 PowerShell 창이 뜨지 않게
            )
        except Exception as e:
            print(f"[PiruTTS Warning] Windows SAPI 폴백 실패: {e}")

    async def synthesize_to_file(self, text: str, output_path: Path, *, metadata_path: Path | None = None) -> bool:
        """
        텍스트를 오디오 파일로 합성합니다.
        - `.wav` 요청 또는 `metadata_path`가 없을 때:
          (PIRU_TTS_ENGINE=qwen3이면) 로컬 Qwen3-TTS -> 1순위 로컬 GPT-SoVITS 음성 복제 -> 2순위 Gemini 2.5 Native TTS(`Kore`) -> 3순위 Edge-TTS
        - `metadata_path`(WordBoundary JSONL)가 필요한 `.mp3` 호출은 Edge-TTS와 완벽 호환됩니다.
        """
        wants_wav = output_path.suffix.lower() == ".wav"
        if (wants_wav or metadata_path is None) and self._should_use_qwen3():
            if await self.synthesize_qwen3_wav(text, output_path):
                return True  # 실패 시 GPT-SoVITS → Gemini → Edge 순으로 이어서 시도

        if (wants_wav or metadata_path is None) and self._should_use_gptsovits():
            if await self.synthesize_gptsovits_wav(text, output_path):
                return True
            if wants_wav and self.engine == "gptsovits":
                return False

        if self._should_use_gemini() and (wants_wav or metadata_path is None):
            if await self.synthesize_gemini_wav(text, output_path):
                return True
            if wants_wav and self.engine == "gemini":
                return False

        try:
            import edge_tts
            options = {"text": text, "voice": self._current_voice(), "rate": self.rate, "pitch": self.pitch}
            if metadata_path is not None:
                # 이전 edge-tts에서는 단어 경계가 기본이며 boundary 인자가 없습니다.
                try:
                    communicate = edge_tts.Communicate(**options, boundary="WordBoundary")
                except TypeError:
                    communicate = edge_tts.Communicate(**options)
                save = communicate.save(str(output_path), str(metadata_path))
            else:
                communicate = edge_tts.Communicate(**options)
                save = communicate.save(str(output_path))
            await asyncio.wait_for(save, timeout=10.0)
            return output_path.exists() and output_path.stat().st_size > 0
        except Exception as e:
            print(f"[PiruTTS Fallback] Edge-TTS 실패({str(e)[:60]}) -> Windows SAPI 전환")
            return False

    async def speak(self, text: str) -> None:
        """단일 문장/문단을 음성으로 출력합니다 (로컬 복제 -> Gemini 2.5 TTS -> Edge-TTS -> Windows SAPI)."""
        if self._stop_event.is_set():
            return
        clean = clean_text_for_speech(text)
        if not clean:
            return

        tmp_path, ok = await self._render(clean)
        await self._play_rendered(clean, tmp_path, ok)

    async def _render(self, clean: str) -> tuple[Path, bool]:
        """합성 단계: 임시 파일에 음성을 만들고 (경로, 성공 여부)를 돌려줍니다. 파일 삭제는 호출자 책임."""
        suffix = ".wav" if (self._should_use_qwen3() or self._should_use_gptsovits() or self._should_use_gemini()) else ".mp3"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            ok = await self.synthesize_to_file(clean, tmp_path)
        except Exception as e:
            print(f"[PiruTTS Warning] 음성 합성 오류: {str(e)[:80]}")
            ok = False
        return tmp_path, ok

    @staticmethod
    def _discard(tmp_path: Path) -> None:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass

    async def _play_rendered(self, clean: str, tmp_path: Path, ok: bool) -> None:
        """재생 단계: 합성된 파일을 재생(실패 시 SAPI)하고 임시 파일을 지웁니다."""
        loop = asyncio.get_running_loop()
        reported_here = False
        try:
            if self._stop_event.is_set():
                return
            if not self._stream_active:
                self._report_speaking(True)
                reported_here = True
            elif not self._stream_reported:
                self._report_speaking(True)
                self._stream_reported = True
            if ok:
                await loop.run_in_executor(None, self._play_mp3_sync, tmp_path)
            else:
                await loop.run_in_executor(None, self._speak_windows_sapi_sync, clean)
        finally:
            if reported_here:
                self._report_speaking(False)
            self._discard(tmp_path)

    # 재생 중 미리 합성해 둘 문장 수 (GPU 메모리·Gemini 호출 수를 고려해 작게 유지)
    PREFETCH_AHEAD = 1

    async def speak_stream(self, text_chunks: AsyncGenerator[str, None]) -> str:
        """
        LLM 스트리밍 응답을 받아 문장 단위로 끊어 초저지연 파이프라인 재생합니다.
        합성(다음 문장)과 재생(현재 문장)을 겹쳐 문장 사이 공백을 줄입니다.
        재생 중 tts_engine.stop()이 호출되면 즉시 중단합니다.
        """
        self.reset_stop()
        self.is_speaking = True
        self._stream_active = True
        self._stream_reported = False
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        # 합성 완료본 대기열: 크기 제한으로 '재생 중 1문장 + 대기 PREFETCH_AHEAD문장'까지만 앞서 합성
        ready: asyncio.Queue = asyncio.Queue(maxsize=self.PREFETCH_AHEAD)
        full_text = ""
        buffer = ""

        async def _synth_worker():
            try:
                while True:
                    sentence = await queue.get()
                    if sentence is None:
                        break
                    if self._stop_event.is_set():
                        continue
                    tmp_path, ok = await self._render(sentence)
                    if self._stop_event.is_set():
                        self._discard(tmp_path)
                        continue
                    await ready.put((sentence, tmp_path, ok))
            finally:
                await ready.put(None)

        async def _player_worker():
            while True:
                item = await ready.get()
                if item is None:
                    break
                sentence, tmp_path, ok = item
                if self._stop_event.is_set():
                    self._discard(tmp_path)
                    continue
                try:
                    await self._play_rendered(sentence, tmp_path, ok)
                except Exception as e:  # 재생 오류가 나도 대기열은 계속 비워 합성 작업이 멈추지 않게 함
                    print(f"[PiruTTS Warning] 문장 재생 오류: {str(e)[:80]}")
                    self._discard(tmp_path)

        synth_task = asyncio.create_task(_synth_worker())
        player_task = asyncio.create_task(_player_worker())
        try:
            async for chunk in text_chunks:
                if self._stop_event.is_set():
                    break
                full_text += chunk
                buffer += chunk
                sentences, buffer = split_sentences(buffer)
                for s in sentences:
                    if self._stop_event.is_set():
                        break
                    cleaned = clean_text_for_speech(s)
                    if cleaned:
                        await queue.put(cleaned)

            if buffer.strip() and not self._stop_event.is_set():
                cleaned = clean_text_for_speech(buffer)
                if cleaned:
                    await queue.put(cleaned)
        finally:
            await queue.put(None)
            await asyncio.gather(synth_task, player_task, return_exceptions=True)
            self.is_speaking = False
            self._stream_active = False
            if self._stream_reported:
                self._stream_reported = False
                self._report_speaking(False)

        return full_text


tts_engine = PiruTTS()
