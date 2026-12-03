"""
voice/wake_word.py
[5-7] 피루(Piru) 음성 웨이크워드("피루야") 상시 대기 엔진

기본 엔진 — 개인 템플릿(template, 완전 오프라인 · API 키 불필요):
  - `python -m voice.enroll_wakeword`로 사용자가 직접 말한 "피루야" 5회 + 비슷한 다른 말 3회를 녹음해
    data/wakeword_templates.npz(개인 음성 → 깃 제외)에 저장하고 감지 임계값을 자동 보정합니다.
  - 마이크 소리가 일정 크기 이상일 때만(발화 시작 후 앞부분 약 2초) MFCC+Delta 특징을 계산해
    등록 템플릿과 부분 구간 DTW(Dynamic Time Warping)로 비교합니다. 조용할 때는 거의 연산하지 않습니다.
  - 호출어가 감지되기 전의 소리는 어디에도 전송·저장하지 않습니다 (기존: 모든 발화를 STT로 전송).

선택 엔진 — Picovoice Porcupine(porcupine):
  - `pip install pvporcupine` 후 .env에 PIRU_PORCUPINE_ACCESS_KEY, PIRU_PORCUPINE_KEYWORD_PATH(.ppn),
    PIRU_PORCUPINE_MODEL_PATH(한국어 porcupine_params_ko.pv)를 지정하면 사용합니다.
"""

from __future__ import annotations

import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, List, Optional, Sequence, Tuple

import numpy as np
from scipy.fftpack import dct

from voice.speaker_verify import _mel_filterbank

SAMPLE_RATE = 16000
FRAME_LEN = 400   # 25ms
FRAME_STEP = 160  # 10ms
NFFT = 512
NUM_MEL = 32
NUM_CEPS = 12
BLOCK_SIZE = 1600  # 100ms (voice_client와 동일)

TEMPLATES_FILE = Path(__file__).resolve().parent.parent / "data" / "wakeword_templates.npz"

_FBANK = _mel_filterbank(NUM_MEL, NFFT, SAMPLE_RATE)
_WINDOW = np.hamming(FRAME_LEN).astype(np.float32)


# ---------------- 음향 특징 ----------------
def _frames(sig: np.ndarray) -> np.ndarray:
    if sig.size < FRAME_LEN:
        sig = np.pad(sig, (0, FRAME_LEN - sig.size))
    n = 1 + (sig.size - FRAME_LEN) // FRAME_STEP
    idx = np.arange(FRAME_LEN)[None, :] + FRAME_STEP * np.arange(n)[:, None]
    return sig[idx]


def frame_log_energy(audio: np.ndarray) -> np.ndarray:
    fr = _frames(np.asarray(audio, dtype=np.float32).flatten())
    return np.log(np.mean(fr ** 2, axis=1) + 1e-10)


def raw_features(audio: np.ndarray) -> np.ndarray:
    """16kHz float32 → (프레임 수, 24) MFCC(1~12) + Delta. 0차(음량) 제외로 마이크 거리 영향 축소."""
    sig = np.asarray(audio, dtype=np.float32).flatten()
    sig = np.append(sig[:1], sig[1:] - 0.97 * sig[:-1])
    fr = _frames(sig) * _WINDOW
    power = (np.abs(np.fft.rfft(fr, NFFT)) ** 2) / NFFT
    mel = np.log(np.maximum(power @ _FBANK.T, 1e-10))
    ceps = dct(mel, type=2, axis=1, norm="ortho")[:, 1:NUM_CEPS + 1]
    delta = np.gradient(ceps, axis=0) if ceps.shape[0] > 2 else np.zeros_like(ceps)
    return np.concatenate([ceps, delta * 2.0], axis=1).astype(np.float32)


ENERGY_FLOOR = 5.3  # 최대 프레임 에너지 대비 자연로그 차이 (약 23dB) — 이보다 작으면 무음으로 간주


def speech_bounds(audio: np.ndarray) -> Tuple[int, int]:
    """프레임 단위 발화 시작/끝 (최대 에너지 대비 ENERGY_FLOOR 이내 구간)."""
    e = frame_log_energy(audio)
    if e.size == 0:
        return 0, 0
    active = np.where(e > e.max() - ENERGY_FLOOR)[0]
    if active.size == 0:
        return 0, e.size
    return int(active[0]), int(active[-1]) + 1


def trim_speech(audio: np.ndarray, margin_frames: int = 6) -> np.ndarray:
    a = np.asarray(audio, dtype=np.float32).flatten()
    s, e = speech_bounds(a)
    s = max(0, s - margin_frames)
    e = e + margin_frames
    return a[s * FRAME_STEP: e * FRAME_STEP + FRAME_LEN]


def cmvn(feat: np.ndarray, stats_from: Optional[np.ndarray] = None) -> np.ndarray:
    ref = feat if stats_from is None or len(stats_from) < 5 else stats_from
    return (feat - ref.mean(axis=0)) / (ref.std(axis=0) + 1e-5)


# ---------------- DTW ----------------
def subsequence_dtw(query: np.ndarray, template: np.ndarray, start_range: Tuple[int, int],
                    min_ratio: float = 0.6, max_ratio: float = 1.7) -> Tuple[float, int]:
    """query 안에서 template과 가장 비슷한 구간의 평균 프레임 거리와 끝 프레임을 반환합니다.

    행(query 프레임)마다 템플릿 축을 벡터 연산으로 갱신하므로 순수 파이썬 이중 루프가 없습니다.
    템플릿 진행 0/1/2칸 허용(말 빠르기 ±), 경로 길이를 템플릿의 0.6~1.7배로 제한해 억지 정렬을 막습니다.
    """
    T = template.shape[0]
    N = query.shape[0]
    if T < 3 or N < int(T * min_ratio):
        return float("inf"), -1
    cost = np.sqrt(((query[:, None, :] - template[None, :, :]) ** 2).mean(axis=2))  # (N, T)
    inf = np.inf
    S = np.full(T, inf)
    L = np.full(T, 1.0)
    best, best_end = inf, -1
    lo, hi = start_range
    lo_len, hi_len = T * min_ratio, T * max_ratio
    for n in range(N):
        c = cost[n]
        s_stay, l_stay = S, L
        s_one = np.concatenate(([inf], S[:-1]))
        l_one = np.concatenate(([1.0], L[:-1]))
        s_two = np.concatenate(([inf, inf], S[:-2]))
        l_two = np.concatenate(([1.0, 1.0], L[:-2]))
        cand_s = np.stack([s_stay, s_one, s_two]) + c
        cand_l = np.stack([l_stay, l_one, l_two]) + 1.0
        # 경로 길이 상한을 넘은 후보 제거 (한 템플릿 프레임에 오래 머무는 억지 정렬 방지)
        cand_s = np.where(cand_l > hi_len + 1, inf, cand_s)
        avg = cand_s / cand_l
        pick = np.argmin(avg, axis=0)
        cols = np.arange(T)
        S = cand_s[pick, cols]
        L = cand_l[pick, cols]
        if lo <= n <= hi and (not np.isfinite(S[0]) or c[0] <= S[0] / L[0]):  # 자유 시작 (첫 템플릿 프레임)
            S[0], L[0] = c[0], 1.0
        if np.isfinite(S[-1]) and lo_len <= L[-1] <= hi_len:
            score = S[-1] / L[-1]
            if score < best:
                best, best_end = float(score), n
    return best, best_end


# ---------------- 템플릿 감지기 ----------------
class TemplateWakeDetector:
    name = "template"

    def __init__(self, templates: Sequence[np.ndarray], threshold: float, sensitivity: float = 1.0):
        if not templates:
            raise ValueError("등록된 호출어 템플릿이 없습니다.")
        self.templates_audio = [np.asarray(t, dtype=np.float32) for t in templates]
        self.templates = [cmvn(raw_features(t)) for t in self.templates_audio]
        lens = sorted(t.shape[0] for t in self.templates)
        self.median_len = lens[len(lens) // 2]
        self.max_len = lens[-1]
        self.base_threshold = float(threshold)
        self.threshold = float(threshold) * float(sensitivity)

    # 실시간 감지에서 발화 시작 후 이 길이까지만 비교 (그 뒤는 명령 부분)
    @property
    def max_eval_sec(self) -> float:
        return (self.max_len * 1.7 * FRAME_STEP) / SAMPLE_RATE + 0.6

    def score(self, audio: np.ndarray) -> Tuple[float, int]:
        """(최소 평균 거리, 호출어가 끝나는 샘플 위치). 낮을수록 '피루야'에 가깝습니다."""
        a = np.asarray(audio, dtype=np.float32).flatten()
        feat = raw_features(a)
        if feat.shape[0] < 8:
            return float("inf"), -1
        energy = frame_log_energy(a)[: feat.shape[0]]
        head = energy[: int(self.max_len * 1.8)]
        onset = int(np.argmax(head > head.max() - ENERGY_FLOOR)) if head.size else 0
        stats = feat[onset: onset + self.median_len]
        q = cmvn(feat, stats)
        start_range = (max(0, onset - 8), onset + 20)
        best, end = float("inf"), -1
        for tmpl in self.templates:
            s, e = subsequence_dtw(q, tmpl, start_range)
            if s < best:
                best, end = s, e
        end_sample = -1 if end < 0 else min(a.size, end * FRAME_STEP + FRAME_LEN)
        return best, end_sample

    def is_wake(self, audio: np.ndarray) -> Tuple[bool, float, int]:
        s, end = self.score(audio)
        return s <= self.threshold, s, end

    # --- 등록 / 저장 ---
    @staticmethod
    def crop_wake_from_sentence(sentence: np.ndarray, detector: "TemplateWakeDetector") -> Optional[np.ndarray]:
        """'피루야, ~해줘' 문장 녹음에서 호출어 부분만 잘라냅니다 (문장 속 발음 변화를 템플릿에 반영)."""
        s = np.asarray(sentence, dtype=np.float32).flatten()
        score, end = detector.score(s)
        if end <= 0 or not np.isfinite(score):
            return None
        start, _ = speech_bounds(s)
        crop = s[max(0, (start - 6) * FRAME_STEP): min(s.size, end + 6 * FRAME_STEP)]
        return crop if crop.size >= int(0.25 * SAMPLE_RATE) else None

    @staticmethod
    def calibrate(isolated: Sequence[np.ndarray], sentences: Sequence[np.ndarray], negatives: Sequence[np.ndarray]) -> dict:
        """템플릿을 만들고, 처음 보는 발화를 흉내 낸 leave-one-out 양성 점수와 다른 말(음성) 점수 사이에서 임계값을 정합니다.

        isolated: "피루야"만 단독으로 말한 녹음, sentences: "피루야, ~"로 시작하는 문장, negatives: 비슷하지만 다른 말.
        """
        iso = [trim_speech(p) for p in isolated]
        if len(iso) < 2:
            raise ValueError("'피루야' 단독 녹음이 2개 이상 필요합니다.")
        base_det = TemplateWakeDetector(iso, threshold=1e9)
        crops: List[Optional[np.ndarray]] = [TemplateWakeDetector.crop_wake_from_sentence(s, base_det) for s in sentences]
        templates = iso + [c for c in crops if c is not None]
        pos_scores = []
        for i, p in enumerate(iso):  # 단독 발화: 자기 자신 제외
            others = [t for j, t in enumerate(iso) if j != i] + [c for c in crops if c is not None]
            pos_scores.append(TemplateWakeDetector(others, threshold=1e9).score(p)[0])
        for i, s in enumerate(sentences):  # 문장: 그 문장에서 잘라낸 템플릿 제외
            others = iso + [c for j, c in enumerate(crops) if c is not None and j != i]
            pos_scores.append(TemplateWakeDetector(others, threshold=1e9).score(s)[0])
        det = TemplateWakeDetector(templates, threshold=1e9)
        neg_scores = [det.score(n)[0] for n in negatives]
        pos_scores = [s for s in pos_scores if np.isfinite(s)]
        if not pos_scores:
            raise ValueError("녹음에서 '피루야'를 찾지 못했습니다. 조용한 곳에서 다시 녹음해 주세요.")
        pos_hi = float(np.max(pos_scores))
        finite_neg = [s for s in neg_scores if np.isfinite(s)]
        neg_lo = float(np.min(finite_neg)) if finite_neg else pos_hi * 1.3
        if neg_lo > pos_hi:
            threshold = pos_hi + 0.5 * (neg_lo - pos_hi)
            quality = "good" if (neg_lo - pos_hi) / pos_hi > 0.08 else "weak"
        else:
            threshold = (float(np.median(pos_scores)) + neg_lo) / 2.0
            quality = "overlap"
        return {"templates": templates, "threshold": float(threshold), "pos_scores": [float(s) for s in pos_scores],
                "neg_scores": [float(s) for s in neg_scores], "quality": quality,
                "sentence_crops": sum(c is not None for c in crops)}

    @staticmethod
    def save(templates: Sequence[np.ndarray], threshold: float, path: Path = TEMPLATES_FILE, meta: Optional[dict] = None) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        arrays = {f"t{i}": (np.clip(t, -1, 1) * 32767).astype(np.int16) for i, t in enumerate(templates)}
        tmp = path.with_name(path.stem + ".tmp.npz")
        np.savez_compressed(tmp, threshold=np.float32(threshold), count=np.int32(len(templates)),
                            quality=np.array(str((meta or {}).get("quality", ""))), **arrays)
        tmp.replace(path)
        return path

    @classmethod
    def load(cls, path: Path = TEMPLATES_FILE, sensitivity: float = 1.0) -> Optional["TemplateWakeDetector"]:
        if not path.exists():
            return None
        with np.load(path, allow_pickle=False) as z:
            n = int(z["count"])
            templates = [z[f"t{i}"].astype(np.float32) / 32767.0 for i in range(n)]
            threshold = float(z["threshold"])
        return cls(templates, threshold, sensitivity)


# ---------------- 실시간 청취 상태 기계 ----------------
@dataclass
class WakeEvent:
    engine: str
    score: float
    wake_audio: np.ndarray            # 발화 시작 ~ 호출어 끝
    trailing_audio: np.ndarray        # 같은 발화에서 호출어 뒤에 이어진 소리 (명령 시작 부분)
    speech_active: bool               # 감지 시점에 아직 말하는 중인지
    timestamp: float = 0.0
    extra: dict = field(default_factory=dict)


class WakeListener:
    """100ms 블록을 넣으면 '피루야'가 감지된 순간 WakeEvent를 돌려줍니다 (템플릿 엔진)."""

    def __init__(self, detector: TemplateWakeDetector, rms_threshold: float = 0.015,
                 preroll_blocks: int = 3, end_silence_sec: float = 0.5):
        self.detector = detector
        self.rms_threshold = rms_threshold
        self.preroll: Deque[np.ndarray] = deque(maxlen=preroll_blocks)
        self.end_silence_blocks = max(1, int(end_silence_sec / 0.1))
        self.reset()

    def reset(self):
        self.segment: List[np.ndarray] = []
        self.active = False
        self.skip = False   # 호출어 비교 구간이 지난 긴 발화는 끝날 때까지 무시
        self.silence = 0
        self.preroll.clear()
        self.evaluations = 0

    def feed(self, block: np.ndarray) -> Optional[WakeEvent]:
        block = np.asarray(block, dtype=np.float32).flatten()
        rms = float(np.sqrt(np.mean(block ** 2))) if block.size else 0.0
        if not self.active:
            if rms >= self.rms_threshold:
                self.active = True
                self.segment = list(self.preroll) + [block]
                self.silence = 0
            else:
                self.preroll.append(block)
            return None
        self.segment.append(block)
        self.silence = self.silence + 1 if rms < self.rms_threshold * 0.7 else 0
        ended = self.silence >= self.end_silence_blocks
        if not self.skip:
            audio = np.concatenate(self.segment)
            if audio.size / SAMPLE_RATE > self.detector.max_eval_sec:
                self.skip = True
            else:
                self.evaluations += 1
                ok, score, end = self.detector.is_wake(audio)
                if ok and end > 0:
                    ev = WakeEvent(self.detector.name, score, audio[:end], audio[end:], not ended)
                    self.reset()
                    return ev
        if ended:
            self.segment, self.active, self.skip, self.silence = [], False, False, 0
            self.preroll.clear()
        return None


class PorcupineListener:
    """Picovoice Porcupine 엔진 래퍼 (선택). WakeListener와 같은 feed() 인터페이스."""

    def __init__(self, access_key: str, keyword_path: str, model_path: Optional[str] = None, sensitivity: float = 0.6):
        import pvporcupine  # 선택 의존성
        kwargs = {"access_key": access_key, "keyword_paths": [keyword_path], "sensitivities": [sensitivity]}
        if model_path:
            kwargs["model_path"] = model_path
        self.handle = pvporcupine.create(**kwargs)
        if self.handle.sample_rate != SAMPLE_RATE:
            raise ValueError("Porcupine 샘플레이트가 16kHz가 아닙니다.")
        self.frame_length = self.handle.frame_length
        self._pending = np.zeros(0, dtype=np.int16)
        self.recent: Deque[np.ndarray] = deque(maxlen=15)  # 최근 1.5초 (화자 인증용)

    def reset(self):
        self._pending = np.zeros(0, dtype=np.int16)
        self.recent.clear()

    def feed(self, block: np.ndarray) -> Optional[WakeEvent]:
        block = np.asarray(block, dtype=np.float32).flatten()
        self.recent.append(block)
        pcm = (np.clip(block, -1, 1) * 32767).astype(np.int16)
        self._pending = np.concatenate([self._pending, pcm])
        fl = self.frame_length
        while self._pending.size >= fl:
            frame, self._pending = self._pending[:fl], self._pending[fl:]
            if self.handle.process(frame.tolist()) >= 0:
                wake = np.concatenate(list(self.recent))
                trailing = self._pending.astype(np.float32) / 32767.0
                self.reset()
                return WakeEvent("porcupine", 0.0, wake, trailing, True)
        return None

    def close(self):
        try:
            self.handle.delete()
        except Exception:
            pass


def build_wake_listener(rms_threshold: float = 0.015, templates_file: Path = TEMPLATES_FILE):
    """설정에 따라 감지기를 만듭니다. (listener, 설명) — 사용할 수 없으면 (None, 이유)."""
    engine = os.getenv("PIRU_WAKE_ENGINE", "auto").strip().lower()
    if engine in ("off", "stt", "legacy"):
        return None, "웨이크워드 엔진 꺼짐 (PIRU_WAKE_ENGINE=off) → 기존 방식(모든 발화 STT 후 호출어 확인)"
    if engine in ("auto", "porcupine"):
        key = os.getenv("PIRU_PORCUPINE_ACCESS_KEY", "").strip()
        kw = os.getenv("PIRU_PORCUPINE_KEYWORD_PATH", "").strip()
        if key and kw:
            try:
                lst = PorcupineListener(key, kw, os.getenv("PIRU_PORCUPINE_MODEL_PATH", "").strip() or None,
                                        float(os.getenv("PIRU_PORCUPINE_SENSITIVITY", "0.6")))
                return lst, f"Porcupine 엔진 ({Path(kw).name})"
            except Exception as e:
                if engine == "porcupine":
                    return None, f"Porcupine 초기화 실패: {e}"
                print(f"[WakeWord] Porcupine 초기화 실패 → 개인 템플릿 엔진 시도: {e}")
        elif engine == "porcupine":
            return None, "PIRU_PORCUPINE_ACCESS_KEY / PIRU_PORCUPINE_KEYWORD_PATH 설정이 필요합니다."
    try:
        sens = float(os.getenv("PIRU_WAKE_SENSITIVITY", "1.0"))
    except ValueError:
        sens = 1.0
    sens = min(1.4, max(0.7, sens))
    det = TemplateWakeDetector.load(templates_file, sensitivity=sens)
    if det is None:
        return None, "등록된 '피루야' 호출어가 없습니다 → 'python -m voice.enroll_wakeword'로 등록하면 오프라인 웨이크워드가 켜집니다."
    return WakeListener(det, rms_threshold=rms_threshold), f"개인 템플릿 엔진 (템플릿 {len(det.templates)}개, 민감도 {sens:.2f})"
