"""
voice/qwen_tts_server.py
피루 로컬 Qwen3-TTS 음성 복제 서버 (faster-qwen3-tts CUDA 그래프 가속)

- 프로젝트 가상환경이 아니라 Qwen 전용 가상환경의 Python으로 실행합니다 (`tools/voice_clone_manager.py --engine qwen3 --start`).
  필요 패키지: torch(CUDA), faster-qwen3-tts==0.5.4, transformers==5.15.1, soundfile, scipy
- 127.0.0.1에만 바인딩합니다. 레퍼런스 음성은 기동 시 인자로만 지정하며 요청으로 바꿀 수 없습니다(임의 파일 읽기 방지).
- GET  /health           → {"ok": true, "model": ..., "sample_rate": ...}
- POST /tts {"text": "...", "seed": 11(선택)} → audio/wav (16-bit PCM)
- 발음 안정화: 본체 temperature 0.6 / top_k 20 / top_p 0.8 / repetition_penalty 1.1,
  코드 예측기(서브토커) temperature 0.5 / top_k 10 / top_p 0.8 (CUDA 그래프 캡처 전에 주입)
- 자음 명료도: 3kHz 이상 +4dB 하이셸프 EQ (원본 Kore 고역 비율에 맞춤, --eq-db 0이면 끔)
- 텍스트 정규화(숫자·약어·호칭)는 호출 측(voice/tts.py)에서 끝낸 뒤 보냅니다.
"""

from __future__ import annotations

import argparse
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_TEXT_CHARS = 400


def high_shelf_coeffs(sr: int, f0: float, gain_db: float, slope: float = 0.7):
    """RBJ Audio EQ Cookbook 하이셸프 바이쿼드 계수 (b, a)"""
    import numpy as np

    a = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * f0 / sr
    alpha = np.sin(w0) / 2 * np.sqrt((a + 1 / a) * (1 / slope - 1) + 2)
    cw, sa = np.cos(w0), 2 * np.sqrt(a) * alpha
    b = np.array([a * ((a + 1) + (a - 1) * cw + sa), -2 * a * ((a - 1) + (a + 1) * cw), a * ((a + 1) + (a - 1) * cw - sa)])
    den = np.array([(a + 1) - (a - 1) * cw + sa, 2 * ((a - 1) - (a + 1) * cw), (a + 1) - (a - 1) * cw - sa])
    return b / den[0], den / den[0]


def to_wav_bytes(y, sr: int) -> bytes:
    import numpy as np
    import soundfile as sf

    y = np.asarray(y, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(y))) if y.size else 0.0
    if peak > 0.99:
        y = y / peak * 0.95
    buf = io.BytesIO()
    sf.write(buf, y, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class QwenEngine:
    def __init__(self, model_id: str, ref_wav: Path, ref_text: str, eq_db: float):
        import torch
        import faster_qwen3_tts.predictor_graph as pg

        orig_init = pg.PredictorGraph.__init__

        def stable_init(self_, *a, **kw):
            kw.update(top_k=10, top_p=0.8, temperature=0.5)
            orig_init(self_, *a, **kw)

        pg.PredictorGraph.__init__ = stable_init
        from faster_qwen3_tts import FasterQwen3TTS

        self.torch = torch
        self.model_id = model_id
        self.ref_wav = str(ref_wav)
        self.ref_text = ref_text
        self.eq_db = eq_db
        self.gen_kwargs = {"temperature": 0.6, "top_k": 20, "top_p": 0.8, "repetition_penalty": 1.1}
        self.lock = threading.Lock()  # CUDA 그래프·정적 KV 캐시는 동시 호출 불가 → 직렬화
        self.model = FasterQwen3TTS.from_pretrained(model_id)
        self.sample_rate = 24000
        self._eq = None
        self.synthesize("안녕하세요. 준비됐습니다.")  # 워밍업 (그래프 캡처)

    def synthesize(self, text: str, seed: int | None = None) -> tuple[bytes, float]:
        import numpy as np
        from scipy.signal import lfilter

        cap = int(12 * (len(text) / 4 + 2))  # 12Hz 코덱 기준 폭주 방지 상한
        with self.lock:
            if seed is not None:
                self.torch.manual_seed(int(seed))
            t0 = time.perf_counter()
            wavs, sr = self.model.generate_voice_clone(
                text=text, language="Korean", ref_audio=self.ref_wav, ref_text=self.ref_text,
                max_new_tokens=max(48, cap), **self.gen_kwargs,
            )
            dt = time.perf_counter() - t0
        self.sample_rate = sr
        y = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
        if self.eq_db:
            if self._eq is None or self._eq[0] != sr:
                self._eq = (sr, high_shelf_coeffs(sr, 3000.0, self.eq_db))
            b, a = self._eq[1]
            y = lfilter(b, a, y).astype(np.float32)
        return to_wav_bytes(y, sr), dt


def make_handler(engine: QwenEngine):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PiruQwenTTS/1.0"

        def _json(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.rstrip("/") == "/health":
                return self._json(200, {"ok": True, "model": engine.model_id,
                                        "sample_rate": engine.sample_rate, "busy": engine.lock.locked()})
            return self._json(404, {"error": "not found"})

        def do_POST(self):
            if self.path.rstrip("/") != "/tts":
                return self._json(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 64 * 1024:
                    return self._json(400, {"error": "bad body size"})
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                text = str(req.get("text") or "").strip()
                if not text or len(text) > MAX_TEXT_CHARS:
                    return self._json(400, {"error": f"text must be 1~{MAX_TEXT_CHARS} chars"})
                seed = req.get("seed")
                wav, dt = engine.synthesize(text, None if seed is None else int(seed))
            except Exception as e:  # 모델 오류는 500으로 알리고 서버는 유지
                return self._json(500, {"error": str(e)[:200]})
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.send_header("X-Synth-Seconds", f"{dt:.3f}")
            self.end_headers()
            self.wfile.write(wav)

        def log_message(self, fmt, *args):  # 요청 본문(대화 내용)을 로그에 남기지 않음
            pass

    return Handler


class ExclusiveHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        import socket

        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def reserve_server(port: int) -> ExclusiveHTTPServer:
    """127.0.0.1:port 를 단독으로 bind 만 해 둔 서버 (listen 은 아직 안 함)."""
    httpd = ExclusiveHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler, bind_and_activate=False)
    try:
        httpd.server_bind()
    except OSError:
        httpd.server_close()
        raise
    return httpd


def main() -> int:
    ap = argparse.ArgumentParser(description="피루 로컬 Qwen3-TTS 음성 복제 서버")
    ap.add_argument("--model", default="Qwen/Qwen3-TTS-12Hz-0.6B-Base")
    ap.add_argument("--ref", required=True, help="레퍼런스 WAV 경로")
    ap.add_argument("--ref-text", default="", help="레퍼런스 대사 (비우면 같은 이름의 .txt 사용)")
    ap.add_argument("--port", type=int, default=9881)
    ap.add_argument("--eq-db", type=float, default=4.0, help="3kHz 이상 하이셸프 이득(dB), 0이면 끔")
    args = ap.parse_args()

    ref = Path(args.ref).resolve()
    if not ref.is_file():
        print(f"[오류] 레퍼런스 WAV가 없습니다: {ref}")
        return 1
    ref_text = args.ref_text.strip()
    if not ref_text and ref.with_suffix(".txt").is_file():
        ref_text = ref.with_suffix(".txt").read_text(encoding="utf-8").strip()
    if not ref_text:
        print("[오류] 레퍼런스 대사(--ref-text 또는 같은 이름의 .txt)가 필요합니다.")
        return 1

    # 모델(수 GB)을 불러오기 전에 포트를 '단독'으로 먼저 확보합니다.
    # 같은 서버가 이미 떠 있거나 켜지는 중이면 여기서 바로 끝나, 모델을 한 번 더 올려 RAM·VRAM을 채우는 일을 막습니다.
    # (Windows 기본 SO_REUSEADDR 는 같은 포트에 여러 서버가 붙는 것을 허용하므로 끄고 SO_EXCLUSIVEADDRUSE 사용)
    try:
        httpd = reserve_server(args.port)
    except OSError as error:
        print(f"[QwenTTS] 포트 {args.port}를 이미 다른 Qwen3-TTS 서버가 쓰고 있어 종료합니다: {error}", flush=True)
        return 3
    t0 = time.perf_counter()
    try:
        engine = QwenEngine(args.model, ref, ref_text, args.eq_db)
    except BaseException:
        httpd.server_close()
        raise
    httpd.RequestHandlerClass = make_handler(engine)
    httpd.server_activate()  # 준비가 끝난 뒤에야 연결을 받기 시작 → 포트가 열려 있으면 '사용 가능'
    print(f"[QwenTTS] ready on 127.0.0.1:{args.port} ({args.model}, load {time.perf_counter() - t0:.1f}s)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
