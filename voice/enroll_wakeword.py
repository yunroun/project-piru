"""
voice/enroll_wakeword.py
'피루야' 오프라인 웨이크워드 개인 등록 (data/wakeword_templates.npz)

실행:
  python -m voice.enroll_wakeword          # 등록 (약 1분: '피루야' 5회 + '피루야, ~' 문장 3개 + 다른 말 3개)
  python -m voice.enroll_wakeword --test   # 등록된 호출어 실시간 감지 테스트 (30초, 아무것도 전송하지 않음)
  python -m voice.enroll_wakeword --delete # 등록 삭제 (음성 클라이언트는 기존 방식으로 동작)

녹음은 이 PC에만 저장되며(깃 커밋 제외), 감지 판단도 모두 PC 안에서 이루어집니다.
"""

from __future__ import annotations

import argparse
import sys
import time

import numpy as np

from voice.wake_word import (
    BLOCK_SIZE, SAMPLE_RATE, TEMPLATES_FILE, TemplateWakeDetector, WakeListener, speech_bounds,
)

ISOLATED_PROMPTS = ["피루야"] * 5
SENTENCE_PROMPTS = ["피루야, 음악 틀어줘", "피루야 지금 몇 시야?", "피루야, 내일 날씨 어때?"]
NEGATIVE_PROMPTS = ["피자 먹을래?", "필요하면 말해", "오늘 날씨 어때?"]
MIN_RMS = 0.01


def _record(seconds: float) -> np.ndarray:
    import sounddevice as sd
    audio = sd.rec(int(SAMPLE_RATE * seconds), samplerate=SAMPLE_RATE, channels=1, dtype="float32")
    sd.wait()
    return audio.flatten()


def _ask(idx: int, total: int, prompt: str, seconds: float, hint: str = "") -> np.ndarray:
    while True:
        print(f"\n[{idx}/{total}] 👉 \"{prompt}\" {hint}")
        input("   Enter를 누르고 바로 말씀하세요...")
        print(f"   🎙️ 녹음 중 ({seconds:.1f}초)...", end="", flush=True)
        audio = _record(seconds)
        peak_rms = max(float(np.sqrt(np.mean(audio[i:i + BLOCK_SIZE] ** 2))) for i in range(0, audio.size - BLOCK_SIZE, BLOCK_SIZE))
        s, e = speech_bounds(audio)
        dur = (e - s) * 0.01
        if peak_rms < MIN_RMS or dur < 0.25:
            print(" ⚠️ 소리가 너무 작거나 짧습니다. 마이크에 조금 더 가까이에서 다시 말씀해 주세요.")
            continue
        if e * 160 >= audio.size - 800:
            print(" ⚠️ 녹음이 끝날 때까지 말이 이어졌습니다. Enter 직후 바로 말씀해 주세요.")
            continue
        print(f" ✅ ({dur:.2f}초)")
        return audio


def enroll() -> int:
    print("=" * 64)
    print("  피루(Piru) '피루야' 웨이크워드 등록 — 평소 부르듯 자연스럽게 말해 주세요")
    print("  · 조용한 곳에서, 평소 쓰는 마이크로 진행하면 가장 정확합니다")
    print("  · 녹음은 이 PC의 data/wakeword_templates.npz에만 저장됩니다")
    print("=" * 64)
    total = len(ISOLATED_PROMPTS) + len(SENTENCE_PROMPTS) + len(NEGATIVE_PROMPTS)
    n = 0
    iso, sents, negs = [], [], []
    hints = ["(보통)", "(조금 천천히)", "(조금 빠르게)", "(작게)", "(멀리서 부르듯)"]
    for i, p in enumerate(ISOLATED_PROMPTS):
        n += 1
        iso.append(_ask(n, total, p, 2.2, hints[i % len(hints)]))
    for p in SENTENCE_PROMPTS:
        n += 1
        sents.append(_ask(n, total, p, 3.5, "(문장으로 이어서)"))
    print("\n이제 '피루야'가 아닌 비슷한 말을 녹음합니다 (잘못 깨어나지 않도록 기준을 잡는 용도).")
    for p in NEGATIVE_PROMPTS:
        n += 1
        negs.append(_ask(n, total, p, 2.8))

    print("\n⚙️ 감지 기준 계산 중...")
    cal = TemplateWakeDetector.calibrate(iso, sents, negs)
    TemplateWakeDetector.save(cal["templates"], cal["threshold"], TEMPLATES_FILE, meta=cal)
    print("=" * 64)
    print(f"🎉 등록 완료: {TEMPLATES_FILE} (템플릿 {len(cal['templates'])}개, 문장에서 추출 {cal['sentence_crops']}개)")
    print(f"📊 '피루야' 거리: {[round(s, 3) for s in cal['pos_scores']]}")
    print(f"📊 다른 말 거리: {[round(s, 3) for s in cal['neg_scores']]}  → 감지 기준 {cal['threshold']:.3f}")
    if cal["quality"] == "good":
        print("✅ '피루야'와 다른 말이 잘 구분됩니다.")
    elif cal["quality"] == "weak":
        print("⚠️ 구분 여유가 작습니다. 잘못 깨어나면 .env에 PIRU_WAKE_SENSITIVITY=0.9 (더 엄격),")
        print("   잘 안 깨어나면 1.1 (더 관대)로 조절하거나 다시 등록해 주세요.")
    else:
        print("⚠️ '피루야'와 다른 말이 잘 구분되지 않습니다. 조용한 곳에서 다시 등록하는 것을 권장합니다.")
    print("다음: python piru_launcher.py (또는 python -m voice.voice_client) → '피루야'라고 불러 보세요.")
    print("     실시간 감지 확인: python -m voice.enroll_wakeword --test")
    print("=" * 64)
    return 0


def live_test(seconds: float = 30.0) -> int:
    import queue
    import sounddevice as sd

    det = TemplateWakeDetector.load(TEMPLATES_FILE)
    if det is None:
        print("등록된 호출어가 없습니다. 먼저 'python -m voice.enroll_wakeword'로 등록해 주세요.")
        return 1
    listener = WakeListener(det)
    q: "queue.Queue[np.ndarray]" = queue.Queue()
    print(f"🎧 {seconds:.0f}초 동안 듣습니다. '피루야'와 다른 말을 섞어 말해 보세요. (감지 기준 {det.threshold:.3f})")
    hits = 0
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE,
                        callback=lambda d, f, t, s: q.put(d.copy().flatten())):
        end = time.time() + seconds
        while time.time() < end:
            try:
                ev = listener.feed(q.get(timeout=0.5))
            except queue.Empty:
                continue
            if ev:
                hits += 1
                print(f"  👂 감지 #{hits} (거리 {ev.score:.3f})")
    print(f"테스트 종료 — 감지 {hits}회")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="피루야 웨이크워드 등록")
    ap.add_argument("--test", action="store_true", help="실시간 감지 테스트")
    ap.add_argument("--delete", action="store_true", help="등록 삭제")
    args = ap.parse_args(argv)
    if args.delete:
        if TEMPLATES_FILE.exists():
            TEMPLATES_FILE.unlink()
            print(f"🗑️ 삭제했습니다: {TEMPLATES_FILE}")
        else:
            print("등록된 호출어가 없습니다.")
        return 0
    if args.test:
        return live_test()
    try:
        return enroll()
    except KeyboardInterrupt:
        print("\n등록을 취소했습니다 (저장하지 않음).")
        return 1


if __name__ == "__main__":
    sys.exit(main())
