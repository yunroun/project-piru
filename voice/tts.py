"""
voice/tts.py
피루(Piru) 초저지연 스트리밍 TTS 엔진
- Edge-TTS(자비스풍 침착한 한국어 남성 음성 'ko-KR-InJoonNeural') 문장 단위 스트리밍 출력
- 네트워크 단절 / Edge-TTS 오류 시 Windows 내장 SAPI(SpeechSynthesizer)로 자동 폴백
"""

import asyncio
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import AsyncGenerator, Optional

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")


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
    def __init__(self, voice: str = DEFAULT_VOICE, rate: str = DEFAULT_RATE, *,
                 pitch: str = "+0Hz", follow_mode: bool = True):
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.follow_mode = follow_mode
        self._mixer_ready = False
        self._stop_event = threading.Event()
        self.is_speaking = False
        self._stream_active = False
        self._stream_reported = False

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
            )
        except Exception as e:
            print(f"[PiruTTS Warning] Windows SAPI 폴백 실패: {e}")

    async def synthesize_to_file(self, text: str, output_path: Path, *, metadata_path: Path | None = None) -> bool:
        """Edge-TTS로 텍스트를 mp3 파일로 합성합니다."""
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
        """단일 문장/문단을 음성으로 출력합니다 (Edge-TTS 우선, 실패 시 Windows SAPI)."""
        if self._stop_event.is_set():
            return
        clean = clean_text_for_speech(text)
        if not clean:
            return

        loop = asyncio.get_running_loop()
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        reported_here = False
        try:
            ok = await self.synthesize_to_file(clean, tmp_path)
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
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass

    async def speak_stream(self, text_chunks: AsyncGenerator[str, None]) -> str:
        """
        LLM 스트리밍 응답을 받아 문장 단위로 끊어 초저지연 파이프라인 재생합니다.
        재생 중 tts_engine.stop()이 호출되면 즉시 중단합니다.
        """
        self.reset_stop()
        self.is_speaking = True
        self._stream_active = True
        self._stream_reported = False
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        full_text = ""
        buffer = ""

        async def _player_worker():
            while True:
                sentence = await queue.get()
                if sentence is None:
                    break
                if self._stop_event.is_set():
                    continue
                await self.speak(sentence)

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
            await player_task
            self.is_speaking = False
            self._stream_active = False
            if self._stream_reported:
                self._stream_reported = False
                self._report_speaking(False)

        return full_text


tts_engine = PiruTTS()
