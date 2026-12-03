"""
voice/stt.py
피루(Piru) 2단계 하이브리드 고정밀 한국어 STT 엔진
- [1순위: Gemini Native Audio STT]
  녹음된 16kHz 오디오를 메모리 WAV로 인코딩해 Gemini 멀티모달 모델에 직접 전사 요청.
  작은 목소리·자연어 대화·한영 혼용 고유명사 인식률이 압도적으로 높고 환각이 없습니다.
- [2순위: 로컬 faster-whisper 오프라인 백업]
  인터넷 단절 또는 Gemini API 장애 시에만 로컬 faster-whisper로 자동 폴백합니다.
"""

import io
import os
import re
import wave
from typing import Optional
import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from core.config import settings


STT_GEMINI_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
)

POST_CORRECTIONS = {
    "피로야": "피루야",
    "비루야": "피루야",
    "필우야": "피루야",
    "피루 야": "피루야",
    "가톡": "카톡",
    "나이스 브리핑": "날씨 브리핑",
    "나이스브리핑": "날씨 브리핑",
    "날시 브리핑": "날씨 브리핑",
}
for _pair in (settings.STT_NAME_CORRECTIONS or "").split(","):
    if "=" in _pair:
        _k, _v = _pair.split("=", 1)
        if _k.strip() and _v.strip():
            POST_CORRECTIONS[_k.strip()] = _v.strip()


def _mixed_language_mode() -> bool:
    """[5-7] 영어 회화 튜터 모드면 영어·한국어 섞인 말을 들리는 언어 그대로 받아씀"""
    try:
        from core.modes import mode_manager
        return mode_manager.current().stt_mixed
    except Exception:
        return False


def audio_float32_to_wav_bytes(audio_16k: np.ndarray, sample_rate: int = 16000) -> bytes:
    """16kHz float32 numpy 배열을 경량 16-bit PCM WAV 바이트로 변환합니다."""
    sig = np.asarray(audio_16k, dtype=np.float32).flatten()
    clipped = np.clip(sig, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


class PiruSTT:
    def __init__(self, model_size: Optional[str] = None):
        self.model_size = model_size or os.getenv("PIRU_WHISPER_MODEL", "small")
        self._whisper_model = None
        self._genai_client = None

    def _get_genai_client(self):
        if self._genai_client is not None:
            return self._genai_client
        if settings.GEMINI_API_KEY and settings.GEMINI_API_KEY != "your_gemini_api_key_here":
            try:
                from google import genai
                self._genai_client = genai.Client(api_key=settings.GEMINI_API_KEY)
            except Exception as e:
                print(f"[PiruSTT Warning] Gemini 클라이언트 초기화 실패: {e}")
        return self._genai_client

    def _ensure_whisper(self):
        if self._whisper_model is not None:
            return self._whisper_model

        from faster_whisper import WhisperModel
        device = "cpu"
        compute_type = "int8"
        try:
            import torch
            if torch.cuda.is_available():
                device = "cuda"
                compute_type = "float16"
        except Exception:
            pass

        print(f"[PiruSTT Offline] 로컬 faster-whisper '{self.model_size}' 로딩 중... ({device}/{compute_type})")
        self._whisper_model = WhisperModel(self.model_size, device=device, compute_type=compute_type)
        return self._whisper_model

    def _post_process(self, text: str) -> str:
        out = (text or "").strip().strip('"').strip("'")
        for wrong, right in POST_CORRECTIONS.items():
            out = out.replace(wrong, right)
        out = re.sub(r"\s+", " ", out).strip()
        return out

    def _transcribe_gemini(self, audio_16k: np.ndarray) -> Optional[str]:
        client = self._get_genai_client()
        if not client:
            return None

        from google.genai import types
        wav_bytes = audio_float32_to_wav_bytes(audio_16k, sample_rate=16000)
        first_line = (
            "첨부된 음성(영어 또는 한국어)을 들리는 언어 그대로 정확하게 받아쓰기(전사)하세요. 영어는 영어 철자로, 한국어는 한글로 쓰세요.\n"
            if _mixed_language_mode()
            else "첨부된 한국어 음성을 들리는 그대로 정확하게 받아쓰기(전사)하세요.\n"
        )
        prompt = (
            first_line +
            "규칙:\n"
            "1. 대답하거나 설명하지 말고, 화자가 실제로 말한 텍스트만 한 줄로 출력하세요.\n"
            f"2. 비서 이름은 '피루', 사용자 이름은 '{settings.USER_NAME}({settings.USER_CALL_NAME})'입니다.\n"
            "3. 잡음·무음만 있고 실제 사람 말소리가 없으면 빈 문자열만 출력하세요."
        )

        for model_name in STT_GEMINI_MODELS:
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(temperature=0.0),
                )
                text = (resp.text or "").strip()
                return self._post_process(text)
            except Exception as e:
                print(f"[PiruSTT Gemini Failover] '{model_name}' 실패: {str(e)[:60]}")
                continue
        return None

    def _transcribe_whisper_offline(self, audio_16k: np.ndarray) -> str:
        model = self._ensure_whisper()
        segments, _ = model.transcribe(
            audio_16k,
            language=None if _mixed_language_mode() else "ko",  # 영어 회화 튜터 모드는 언어 자동 감지
            beam_size=3,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400},
            condition_on_previous_text=False,
        )
        raw_text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
        return self._post_process(raw_text)

    def transcribe(self, audio_16k: np.ndarray) -> str:
        """1순위 Gemini Native Audio STT -> 실패/오프라인 시 2순위 로컬 faster-whisper 자동 폴백"""
        sig = np.asarray(audio_16k, dtype=np.float32).flatten()
        if sig.size < 4000:
            return ""

        # 1순위: Gemini 멀티모달 네이티브 음성 인식
        gemini_text = self._transcribe_gemini(sig)
        if gemini_text is not None:
            return gemini_text

        # 2순위: 오프라인 로컬 Whisper 백업
        print("[PiruSTT] Gemini 오디오 전사 불가 -> 오프라인 로컬 Whisper 폴백 전환")
        return self._transcribe_whisper_offline(sig)


stt_engine = PiruSTT()
