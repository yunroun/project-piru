"""
voice/enroll_voice.py
사용자 본인 목소리 성문 등록 스크립트 (Speaker Enrollment)
실행 방법: python -m voice.enroll_voice
"""

import numpy as np
import sounddevice as sd

from voice.speaker_verify import speaker_verifier, extract_voiceprint

SAMPLE_RATE = 16000
DURATION_SEC = 3.5

PROMPTS = [
    "피루야, 오늘 서울 날씨랑 일정 브리핑해줘.",
    "피루야, 내일 오후 세 시에 스터디 일정 추가해줘.",
    "안녕하세요, 피루 화자 인증을 등록합니다.",
]


def record_sample(idx: int, prompt: str) -> np.ndarray:
    print(f"\n[{idx}/{len(PROMPTS)}] 아래 문장을 평소 말투로 읽어 주세요:")
    print(f"  👉 \"{prompt}\"")
    input("  준비되시면 Enter를 누르고 바로 말씀하세요...")
    print(f"  🎙️ 녹음 중... ({DURATION_SEC}초)")
    audio = sd.rec(int(SAMPLE_RATE * DURATION_SEC), samplerate=SAMPLE_RATE, channels=1, dtype="float32")
    sd.wait()
    print("  ✅ 녹음 완료!")
    return audio.flatten()


def main():
    print("=" * 60)
    print("  피루(Piru) 화자 인증 성문 등록 (data/voiceprint.npy)")
    print("=" * 60)
    samples = [record_sample(i + 1, p) for i, p in enumerate(PROMPTS)]
    saved_path = speaker_verifier.enroll(samples, sample_rate=SAMPLE_RATE)

    # 자가 검증 점수 출력
    scores = [float(np.dot(extract_voiceprint(s, SAMPLE_RATE), speaker_verifier.reference_vector)) for s in samples]
    print("\n" + "=" * 60)
    print(f"🎉 성문 등록 완료: {saved_path}")
    print(f"📊 샘플별 자가 유사도: {[round(sc, 3) for sc in scores]} (기준 임계치: {speaker_verifier.threshold})")
    print("이제 'python -m voice.voice_client'로 피루와 음성 대화를 시작할 수 있습니다!")
    print("=" * 60)


if __name__ == "__main__":
    main()
