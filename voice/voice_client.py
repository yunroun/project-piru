"""
voice/voice_client.py
피루(Piru) 실시간 음성 대화 클라이언트 (상시 대기 VAD + 화자 인증 + STT + 스트리밍 TTS)
실행 방법:
  1) 먼저 중앙 허브 서버 실행: python server.py
  2) (선택) 최초 1회 본인 목소리 등록: python -m voice.enroll_voice
  3) (권장) 최초 1회 '피루야' 웨이크워드 등록: python -m voice.enroll_wakeword
     → 등록하면 호출어를 PC 안에서만 감지하고, 호출 뒤 명령만 STT로 보냅니다 (미등록 시 기존 방식)
  4) 음성 비서 클라이언트 실행: python -m voice.voice_client
"""

import asyncio
import ctypes
import os
import queue
import threading
import time
from typing import AsyncGenerator, Optional

import numpy as np
import sounddevice as sd

from core.config import settings
from voice.speaker_verify import speaker_verifier
from voice.stt import stt_engine
from voice.tts import tts_engine

SAMPLE_RATE = 16000
BLOCK_DURATION = 0.1  # 100ms
BLOCK_SIZE = int(SAMPLE_RATE * BLOCK_DURATION)
RMS_START_THRESHOLD = float(os.getenv("PIRU_MIC_THRESHOLD", "0.015"))
BARGE_IN_RMS_THRESHOLD = float(os.getenv("PIRU_BARGE_IN_THRESHOLD", "0.045"))
SILENCE_STOP_SEC = 1.1
MAX_UTTERANCE_SEC = 12.0
FOLLOWUP_WINDOW_SEC = 15.0

WAKE_WORDS = ("피루", "피루야", "피로야", "비루야", "hey piru", "piru")
STOP_WORDS = ("멈춰", "그만", "스톱", "조용", "조용히", "정지", "취소해", "됐어")


def _watch_interrupt_while_speaking(stop_monitor: threading.Event, triggered: threading.Event) -> None:
    """
    피루가 말하는 도중:
    1) Esc 키를 누르거나 (가장 즉각적, 오작동 0%)
    2) 스피커 에코보다 확실히 큰 목소리로 끼어들면 (0.3초 이상 지속)
    즉시 tts_engine.stop()을 호출하여 발화를 중단합니다.
    """
    VK_ESCAPE = 0x1B
    user32 = ctypes.windll.user32 if os.name == "nt" else None
    loud_blocks = 0

    def _cb(indata, frames, time_info, status):
        nonlocal loud_blocks
        if stop_monitor.is_set() or triggered.is_set():
            return
        rms = float(np.sqrt(np.mean(indata ** 2)))
        if rms >= BARGE_IN_RMS_THRESHOLD:
            loud_blocks += 1
            if loud_blocks >= 3:  # 0.3초 이상 또렷한 큰 목소리 끼어들기 감지
                triggered.set()
                tts_engine.stop()
                print("\n✋ [음성 끼어들기 감지] 피루 발화를 즉시 중단했습니다.")
        else:
            loud_blocks = 0

    try:
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE, callback=_cb):
            while not stop_monitor.is_set() and not triggered.is_set():
                if user32 and (user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000):
                    triggered.set()
                    tts_engine.stop()
                    print("\n⏹️ [Esc 중단] 피루 발화를 즉시 중단했습니다.")
                    break
                time.sleep(0.05)
    except Exception:
        while not stop_monitor.is_set() and not triggered.is_set():
            if user32 and (user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000):
                triggered.set()
                tts_engine.stop()
                print("\n⏹️ [Esc 중단] 피루 발화를 즉시 중단했습니다.")
                break
            time.sleep(0.05)


def detect_target_device(text: str) -> Optional[str]:
    """발화 내 멀티 디바이스 지시어('스마트폰', '워치', '스위치')를 감지해 target_device를 추출합니다."""
    if any(k in text for k in ("스마트폰", "핸드폰", "폰에서", "휴대폰")):
        return "android_phone"
    if any(k in text for k in ("워치", "갤럭시 워치", "손목")):
        return "galaxy_watch"
    if any(k in text for k in ("스위치", "닌텐도")):
        return "switch2_console"
    return "voice_pc"


def record_one_utterance() -> Optional[np.ndarray]:
    """마이크 입력에서 발화 시작~종료(무음 1.1초) 구간을 자동 캡처합니다."""
    audio_q: "queue.Queue[np.ndarray]" = queue.Queue()

    def _callback(indata, frames, time_info, status):
        audio_q.put(indata.copy().flatten())

    recorded = []
    speaking = False
    silence_blocks = 0
    max_blocks = int(MAX_UTTERANCE_SEC / BLOCK_DURATION)
    stop_silence_blocks = int(SILENCE_STOP_SEC / BLOCK_DURATION)

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE, callback=_callback):
        while True:
            chunk = audio_q.get()
            rms = float(np.sqrt(np.mean(chunk ** 2)))
            if not speaking:
                if rms >= RMS_START_THRESHOLD:
                    speaking = True
                    recorded.append(chunk)
                    silence_blocks = 0
            else:
                recorded.append(chunk)
                if rms < RMS_START_THRESHOLD * 0.7:
                    silence_blocks += 1
                else:
                    silence_blocks = 0

                if silence_blocks >= stop_silence_blocks or len(recorded) >= max_blocks:
                    break

    if len(recorded) < 4:
        return None
    return np.concatenate(recorded)


async def stream_from_brain_direct(user_text: str, target_device: str) -> AsyncGenerator[str, None]:
    """중앙 허브 서버와 동일 프로세스/로컬 환경에서 PiruBrain 스트리밍을 직접 호출합니다."""
    import httpx

    base = f"http://127.0.0.1:{settings.SERVER_PORT}"
    headers = {"Content-Type": "application/json"}
    if settings.PIRU_ACCESS_TOKEN:
        headers["Authorization"] = f"Bearer {settings.PIRU_ACCESS_TOKEN}"

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                f"{base}/chat",
                headers=headers,
                json={"message": user_text, "session_id": "voice_pc", "target_device": target_device},
            )
            resp.raise_for_status()
            reply = resp.json().get("reply", "")
            if reply:
                yield reply
                return
    except Exception as e:
        print(f"[VoiceClient] 서버 연결 실패({str(e)[:60]}) -> 로컬 PiruBrain 직접 호출 전환")

    from core.brain import PiruBrain
    brain = PiruBrain()
    async for chunk in brain.think_and_reply_stream(user_text, session_id="voice_pc"):
        yield chunk


# ---------------- [5-7] 오프라인 웨이크워드 상시 대기 ----------------
WAKE_STT_CONFIRM = os.getenv("PIRU_WAKE_STT_CONFIRM", "1").strip().lower() not in ("0", "false", "no", "off")
WAKE_ONLY_GAP_BLOCKS = 7          # 호출어 뒤 0.7초 안에 말이 이어지지 않으면 '호출어만' 말한 것으로 판단 → 삐 소리
COMMAND_START_TIMEOUT_SEC = 6.0   # 삐 소리 후 명령을 기다리는 시간
COMMAND_MIN_SPEECH_BLOCKS = 6     # 이어서 말한 명령으로 인정할 최소 발화 길이 (0.6초 — 천천히 말한 "~야" 꼬리와 구분)
WAKE_TEXT_VARIANTS = WAKE_WORDS + ("필루", "삐루", "피루아", "비루", "피로")


def has_wake_word(text: str) -> bool:
    low = (text or "").lower().replace(" ", "")
    return any(w.replace(" ", "") in low for w in WAKE_TEXT_VARIANTS)


def strip_wake_word(text: str) -> str:
    """전사 결과에서 호출어·구두점을 뺀 나머지 (호출어만 말했는지 판단용)"""
    import re
    rest = (text or "").lower()
    for w in sorted(WAKE_TEXT_VARIANTS, key=len, reverse=True):
        rest = rest.replace(w, " ")
    rest = re.sub(r"(^|\s)(야|아|님)(?=\s|$)", " ", rest)
    return re.sub(r"[\s\.,!?~…·]+", " ", rest).strip()


def _beep():
    """호출어 감지 알림음 (명령을 말하라는 신호)"""
    try:
        import winsound
        winsound.Beep(1046, 90)
        winsound.Beep(1318, 110)
    except Exception:
        print("\a", end="", flush=True)


class MicStream:
    """마이크 100ms 블록 스트림. 블록 수 기준 타임아웃이라 오디오 시간과 정확히 일치합니다."""

    def __init__(self):
        self.q: "queue.Queue[np.ndarray]" = queue.Queue()
        self.stream = None

    def __enter__(self):
        def _cb(indata, frames, time_info, status):
            self.q.put(indata.copy().flatten())
        self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE, callback=_cb)
        self.stream.start()
        return self

    def __exit__(self, *exc):
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass

    def read(self) -> np.ndarray:
        return self.q.get()

    def drain(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return


def _listening(on: bool, detail: str = "") -> None:
    """[5-7] 반응형 아바타에 '듣는 중' 상태 보고 (서버가 꺼져 있어도 조용히 무시)"""
    try:
        from core.presence import presence
        presence.report("listening", on, detail, key="voice")
    except Exception:
        pass


def _rms(block: np.ndarray) -> float:
    return float(np.sqrt(np.mean(block ** 2))) if block.size else 0.0


def record_utterance_from(mic: MicStream, start_timeout_sec: float) -> Optional[np.ndarray]:
    """열린 마이크에서 발화 1개를 녹음합니다. start_timeout 동안 말이 없으면 None."""
    preroll: list = []
    recorded: list = []
    speaking = False
    silence = 0
    waited = 0
    max_wait = int(start_timeout_sec / BLOCK_DURATION)
    stop_silence = int(SILENCE_STOP_SEC / BLOCK_DURATION)
    max_blocks = int(MAX_UTTERANCE_SEC / BLOCK_DURATION)
    while True:
        chunk = mic.read()
        rms = _rms(chunk)
        if not speaking:
            waited += 1
            if rms >= RMS_START_THRESHOLD:
                speaking = True
                recorded = preroll[-2:] + [chunk]
            else:
                preroll.append(chunk)
                if waited >= max_wait:
                    return None
            continue
        recorded.append(chunk)
        silence = silence + 1 if rms < RMS_START_THRESHOLD * 0.7 else 0
        if silence >= stop_silence or len(recorded) >= max_blocks:
            break
    return np.concatenate(recorded) if len(recorded) >= 4 else None


def capture_after_wake(mic: MicStream, event) -> tuple:
    """호출어 뒤 명령 캡처. ('inline', 호출어 뒤 이어 말한 오디오) / ('after_beep', 삐 소리 후 명령) / ('timeout', None)"""
    collected = [event.trailing_audio] if event.trailing_audio.size else []
    loud = 0
    silence = 0
    blocks = 0
    stop_silence = int(SILENCE_STOP_SEC / BLOCK_DURATION)
    max_blocks = int(MAX_UTTERANCE_SEC / BLOCK_DURATION)
    if event.speech_active:
        while blocks < max_blocks:
            chunk = mic.read()
            blocks += 1
            collected.append(chunk)
            if _rms(chunk) >= RMS_START_THRESHOLD:
                loud += 1
                silence = 0
            else:
                silence += 1
            if loud == 0 and blocks >= WAKE_ONLY_GAP_BLOCKS:
                break  # 호출어 뒤에 이어지는 말 없음
            if loud and silence >= stop_silence:
                break
        if loud >= COMMAND_MIN_SPEECH_BLOCKS:
            return "inline", np.concatenate(collected)
    _beep()
    mic.drain()  # 알림음이 녹음되지 않도록 버림
    audio = record_utterance_from(mic, COMMAND_START_TIMEOUT_SEC)
    return ("after_beep", audio) if audio is not None else ("timeout", None)


def wait_for_wake_and_command(listener) -> dict:
    """[블로킹] '피루야'가 들릴 때까지 로컬에서만 듣고, 감지되면 이어지는 명령까지 녹음해 돌려줍니다."""
    with MicStream() as mic:
        listener.reset()
        while True:
            event = listener.feed(mic.read())
            if event is not None:
                break
        print(f"\n👂 [호출어 감지] '피루야' ({event.engine}, 거리 {event.score:.3f})")
        _listening(True, "👂 말씀하세요")
        mode, command = capture_after_wake(mic, event)
    return {"event": event, "mode": mode, "command": command}


def listen_followup(window_sec: float) -> Optional[np.ndarray]:
    """[블로킹] 답변 직후 연속 대화 창: 호출어 없이 바로 말한 명령 1개."""
    with MicStream() as mic:
        return record_utterance_from(mic, window_sec)


async def _respond(text: str, sim: float) -> None:
    """두뇌 호출 + 문장 단위 스트리밍 TTS (말하는 도중 Esc / 음성 끼어들기 즉시 중단 감시)"""
    target_dev = detect_target_device(text)
    print(f"🗣️ [사용자 ({sim:.2f} | target={target_dev})]: {text}")
    stop_mon = threading.Event()
    interrupted = threading.Event()
    mon_thread = threading.Thread(target=_watch_interrupt_while_speaking, args=(stop_mon, interrupted), daemon=True)
    mon_thread.start()
    try:
        reply = await tts_engine.speak_stream(stream_from_brain_direct(text, target_dev))
    finally:
        stop_mon.set()
        mon_thread.join(timeout=0.5)
    if interrupted.is_set():
        print("🤖 [피루]: (사용자 요청으로 답변을 중단했습니다.)")
    else:
        print(f"🤖 [피루]: {reply}")


async def run_wake_loop(listener, max_turns: Optional[int] = None) -> None:
    """오프라인 웨이크워드 대기 루프. 호출어 감지 전의 소리는 STT·서버로 보내지 않습니다."""
    loop = asyncio.get_running_loop()
    in_followup = False
    turns = 0
    while max_turns is None or turns < max_turns:
        turns += 1
        if in_followup:
            _listening(True, "💬 이어서 말씀하세요")
            audio = await loop.run_in_executor(None, listen_followup, FOLLOWUP_WINDOW_SEC)
            if audio is None:
                _listening(False)
                in_followup = False
                print("\n💤 [호출어 대기] '피루야'라고 불러 주세요.")
                continue
            stt_audio, verify_audio, need_wake_text = audio, audio, False
        else:
            res = await loop.run_in_executor(None, wait_for_wake_and_command, listener)
            ev, mode, command = res["event"], res["mode"], res["command"]
            if mode == "timeout":
                _listening(False)
                print("⌛ [명령 없음] 다시 '피루야'를 기다립니다.")
                continue
            if mode == "inline":
                stt_audio = np.concatenate([ev.wake_audio, command])
                need_wake_text = WAKE_STT_CONFIRM  # 한 번에 말한 경우: 전사 결과로 호출어를 한 번 더 확인
            else:
                stt_audio = command
                need_wake_text = False  # 삐 소리에 응답해 말한 명령
            verify_audio = np.concatenate([ev.wake_audio, command])

        try:  # 음성 인식이 끝날 때까지 아바타 '듣는 중' 유지 → 이후 허브가 '생각 중'으로 전환
            is_owner, sim = speaker_verifier.verify(verify_audio, sample_rate=SAMPLE_RATE)
            if not is_owner:
                print(f"🚫 [화자 인증 거절] 타인 또는 미디어 소리로 판단됨 (유사도: {sim:.3f} < {speaker_verifier.threshold})")
                in_followup = False
                continue
            text = await loop.run_in_executor(None, stt_engine.transcribe, stt_audio)
            if not text:
                continue
            if need_wake_text and not has_wake_word(text):
                print(f"🔇 [호출어 재확인 실패 → 무시] 인식 텍스트: \"{text}\"")
                continue
            if not in_followup and not strip_wake_word(text):
                # 호출어만 말한 경우 (천천히 부른 "피루~야" 꼬리가 명령처럼 잡힌 경우 포함) → 삐 소리 후 명령 듣기
                _beep()
                command = await loop.run_in_executor(None, listen_followup, COMMAND_START_TIMEOUT_SEC)
                if command is None:
                    print("⌛ [명령 없음] 다시 '피루야'를 기다립니다.")
                    continue
                text = await loop.run_in_executor(None, stt_engine.transcribe, command)
                if not text:
                    continue
        finally:
            _listening(False)
        if any(sw in text for sw in STOP_WORDS) and len(text) <= 10:
            tts_engine.stop()
            print(f"⏹️ [중단 명령 인식]: \"{text}\" -> 대기 상태로 돌아갑니다.")
            in_followup = False
            continue
        await _respond(text, sim)
        in_followup = True


async def run_voice_loop():
    from voice.wake_word import build_wake_listener

    listener, wake_desc = build_wake_listener(rms_threshold=RMS_START_THRESHOLD)
    print("=" * 60)
    print("  🎙️ 피루(Piru) 실시간 음성 대화 클라이언트 가동")
    print(f"  - 화자 인증 상태: {'활성화됨 (data/voiceprint.npy)' if speaker_verifier.is_enrolled() else '미등록 (테스트 모드)'}")
    print("  - 음성 인식(STT): 1순위 Gemini 네이티브 오디오 / 2순위 로컬 Whisper 오프라인 백업")
    print(f"  - 음성 보이스: {tts_engine.voice} (여성 보이스)")
    if listener is not None:
        print(f"  - 호출어: '피루야' 오프라인 웨이크워드 · {wake_desc}")
        print("    ('피루야, 불 꺼줘'처럼 이어 말하거나, '피루야' → 삐 소리 후 명령 · 답변 후 15초간 호출어 없이 연속 대화)")
    else:
        print(f"  - 호출어: '피루야 ...' (응답 후 15초간 호출어 없이 연속 대화 가능) — {wake_desc}")
    print("  - 말 끊기(즉시 중단): 말하는 도중 [Esc] 키 누르기 또는 큰 목소리로 끼어들기")
    print("  - 종료: Ctrl + C")
    print("=" * 60)

    await tts_engine.speak("피루 음성 대화 시스템이 준비되었습니다.")
    if listener is not None:
        print("\n💤 [호출어 대기] '피루야'라고 불러 주세요. (호출 전 소리는 PC 밖으로 나가지 않습니다)")
        try:
            await run_wake_loop(listener)
        finally:
            if hasattr(listener, "close"):
                listener.close()
        return

    last_reply_ts = 0.0
    loop = asyncio.get_running_loop()

    while True:
        print("\n🎧 [대기 중] 말씀해 주세요...")
        audio = await loop.run_in_executor(None, record_one_utterance)
        if audio is None:
            continue

        # 1) 화자 인증 (본인 목소리 검증)
        is_owner, sim = speaker_verifier.verify(audio, sample_rate=SAMPLE_RATE)
        if not is_owner:
            print(f"🚫 [화자 인증 거절] 타인 또는 미디어 소리로 판단됨 (유사도: {sim:.3f} < {speaker_verifier.threshold})")
            continue

        # 2) 고정밀 한국어 STT (Silero VAD + faster-whisper)
        text = await loop.run_in_executor(None, stt_engine.transcribe, audio)
        if not text:
            continue

        # 중단 단독 명령 처리
        if any(sw in text for sw in STOP_WORDS) and len(text) <= 10:
            tts_engine.stop()
            print(f"⏹️ [중단 명령 인식]: \"{text}\" -> 대기 상태로 돌아갑니다.")
            continue

        in_followup = (time.time() - last_reply_ts) <= FOLLOWUP_WINDOW_SEC
        has_wake = any(w in text.lower() for w in WAKE_WORDS)
        if not has_wake and not in_followup:
            print(f"🔇 [호출어 없음 무시] 인식 텍스트: \"{text}\"")
            continue

        target_dev = detect_target_device(text)
        print(f"🗣️ [사용자 ({sim:.2f} | target={target_dev})]: {text}")

        # 3) 중앙 두뇌 호출 + 문장 단위 스트리밍 TTS 재생 (말하는 도중 Esc / 음성 끼어들기 즉시 중단 감시)
        stop_mon = threading.Event()
        interrupted = threading.Event()
        mon_thread = threading.Thread(
            target=_watch_interrupt_while_speaking,
            args=(stop_mon, interrupted),
            daemon=True,
        )
        mon_thread.start()
        try:
            reply = await tts_engine.speak_stream(stream_from_brain_direct(text, target_dev))
        finally:
            stop_mon.set()
            mon_thread.join(timeout=0.5)

        if interrupted.is_set():
            print("🤖 [피루]: (사용자 요청으로 답변을 중단했습니다.)")
            last_reply_ts = time.time()  # 바로 이어서 새 명령을 말할 수 있도록 연속 대화 창 유지
        else:
            print(f"🤖 [피루]: {reply}")
            last_reply_ts = time.time()


if __name__ == "__main__":
    try:
        asyncio.run(run_voice_loop())
    except KeyboardInterrupt:
        print("\n[VoiceClient] 음성 대화 클라이언트를 종료합니다.")
