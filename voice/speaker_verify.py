"""
voice/speaker_verify.py
피루(Piru) 화자 인증 엔진 (Speaker Verification)
- 초기 등록된 사용자의 음성 성문(data/voiceprint.npy)과 매 발화의 MFCC+Delta 음향 임베딩을
  코사인 유사도로 비교하여 본인 목소리만 명령으로 수락합니다 (타인·미디어 소리 차단).
"""

from pathlib import Path
from typing import List, Tuple
import numpy as np
from scipy.fftpack import dct

VOICEPRINT_FILE = Path(__file__).resolve().parent.parent / "data" / "voiceprint.npy"
DEFAULT_THRESHOLD = 0.82


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def _mel_filterbank(num_filters: int, nfft: int, sample_rate: int) -> np.ndarray:
    low_mel = _hz_to_mel(80.0)
    high_mel = _hz_to_mel(sample_rate / 2.0)
    mel_points = np.linspace(low_mel, high_mel, num_filters + 2)
    hz_points = _mel_to_hz(mel_points)
    bins = np.floor((nfft + 1) * hz_points / sample_rate).astype(int)

    fbank = np.zeros((num_filters, nfft // 2 + 1), dtype=np.float32)
    for m in range(1, num_filters + 1):
        f_left, f_center, f_right = bins[m - 1], bins[m], bins[m + 1]
        if f_center > f_left:
            for k in range(f_left, f_center):
                fbank[m - 1, k] = (k - f_left) / (f_center - f_left)
        if f_right > f_center:
            for k in range(f_center, f_right):
                fbank[m - 1, k] = (f_right - k) / (f_right - f_center)
    return fbank


def extract_voiceprint(audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """
    16kHz 모노 오디오(float32)에서 96차원 화자 성문 벡터(MFCC + Delta 평균/표준편차, L2 정규화)를 추출합니다.
    """
    sig = np.asarray(audio, dtype=np.float32).flatten()
    if sig.size < int(sample_rate * 0.25):
        return np.zeros(96, dtype=np.float32)

    # 무음 구간 제거(에너지 상위 구간 중심) & 프리엠퍼시스
    sig = sig - np.mean(sig)
    peak = np.max(np.abs(sig)) + 1e-8
    sig = sig / peak
    emphasized = np.append(sig[0], sig[1:] - 0.97 * sig[:-1])

    frame_len = int(0.025 * sample_rate)  # 25ms
    frame_step = int(0.010 * sample_rate)  # 10ms
    nfft = 512

    num_frames = max(1, int(np.ceil((len(emphasized) - frame_len) / frame_step)) + 1)
    pad_len = (num_frames - 1) * frame_step + frame_len
    padded = np.pad(emphasized, (0, max(0, pad_len - len(emphasized))), mode="constant")

    indices = (
        np.tile(np.arange(0, frame_len), (num_frames, 1))
        + np.tile(np.arange(0, num_frames * frame_step, frame_step), (frame_len, 1)).T
    )
    frames = padded[indices]
    # 에너지가 너무 낮은 무음 프레임 제외
    frame_energy = np.mean(frames ** 2, axis=1)
    active_mask = frame_energy > (np.mean(frame_energy) * 0.15)
    if np.sum(active_mask) >= 5:
        frames = frames[active_mask]

    frames = frames * np.hanning(frame_len)
    mag_frames = np.abs(np.fft.rfft(frames, nfft))
    pow_frames = (1.0 / nfft) * (mag_frames ** 2)

    fbank = _mel_filterbank(num_filters=40, nfft=nfft, sample_rate=sample_rate)
    filter_banks = np.dot(pow_frames, fbank.T)
    filter_banks = np.where(filter_banks == 0, np.finfo(float).eps, filter_banks)
    log_mel = np.log(filter_banks)

    mfcc = dct(log_mel, type=2, axis=1, norm="ortho")[:, 1:25]  # 24차 MFCC (0차 에너지 제외)
    delta = np.gradient(mfcc, axis=0) if mfcc.shape[0] > 1 else np.zeros_like(mfcc)

    feat = np.concatenate([
        np.mean(mfcc, axis=0),
        np.std(mfcc, axis=0),
        np.mean(delta, axis=0),
        np.std(delta, axis=0),
    ]).astype(np.float32)

    norm = np.linalg.norm(feat) + 1e-8
    return feat / norm


class SpeakerVerifier:
    def __init__(self, voiceprint_path: Path = VOICEPRINT_FILE, threshold: float = DEFAULT_THRESHOLD):
        self.voiceprint_path = voiceprint_path
        self.threshold = threshold
        self._warned_missing = False
        self.reference_vector = self._load()

    def _load(self):
        if self.voiceprint_path.exists():
            try:
                vec = np.load(str(self.voiceprint_path))
                return vec.astype(np.float32)
            except Exception as e:
                print(f"[SpeakerVerifier Warning] 성문 로드 실패: {e}")
        return None

    def is_enrolled(self) -> bool:
        return self.reference_vector is not None

    def enroll(self, audio_samples: List[np.ndarray], sample_rate: int = 16000) -> Path:
        """여러 개의 본인 음성 샘플에서 평균 성문을 추출하여 data/voiceprint.npy에 저장합니다."""
        embeddings = [extract_voiceprint(s, sample_rate=sample_rate) for s in audio_samples]
        valid = [e for e in embeddings if np.linalg.norm(e) > 0.1]
        if not valid:
            raise ValueError("유효한 음성 샘플이 부족합니다. 마이크 앞에서 또렷하게 발화해 주세요.")
        centroid = np.mean(valid, axis=0).astype(np.float32)
        centroid /= (np.linalg.norm(centroid) + 1e-8)

        self.voiceprint_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(str(self.voiceprint_path), centroid)
        self.reference_vector = centroid
        return self.voiceprint_path

    def verify(self, audio: np.ndarray, sample_rate: int = 16000) -> Tuple[bool, float]:
        """입력 음성과 등록된 성문의 코사인 유사도를 검증합니다."""
        if self.reference_vector is None:
            if not self._warned_missing:
                print("[SpeakerVerifier Notice] 아직 등록된 성문(data/voiceprint.npy)이 없습니다. 'python -m voice.enroll_voice'로 본인 목소리를 등록하세요.")
                self._warned_missing = True
            return True, 1.0

        emb = extract_voiceprint(audio, sample_rate=sample_rate)
        if np.linalg.norm(emb) < 0.1:
            return False, 0.0

        sim = float(np.dot(emb, self.reference_vector))
        return sim >= self.threshold, round(sim, 4)


speaker_verifier = SpeakerVerifier()
