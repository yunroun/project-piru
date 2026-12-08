"""
tools/voice_clone_manager.py
피루(Piru) 로컬 음성 복제 관리 유틸리티 (GPT-SoVITS / Qwen3-TTS)
- --status   : 설치·API 상태, 레퍼런스 WAV 정보, GPU VRAM 여유 확인
- --set-ref  : 원하는 5~15초 한국어 녹음본(.wav)을 피루 레퍼런스 보이스로 즉시 교체
- --start    : 로컬 음성 복제 서버 백그라운드 기동 (GPT-SoVITS 9880 / Qwen3-TTS 9881)
- --stop     : 서버 종료 (게임/대용량 작업 시 VRAM 즉시 회수)
- --engine qwen3 : 위 명령을 Qwen3-TTS 서버(voice/qwen_tts_server.py)에 적용
- --setup-qwen3 DIR : Qwen3-TTS 전용 가상환경을 DIR에 만들고 검증된 버전으로 설치 (약 6GB)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import wave
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import settings  # noqa: E402

REF_DIR = ROOT / "data" / "voice_ref"
REF_WAV = REF_DIR / "piru_ref.wav"
REF_TXT = REF_DIR / "piru_ref.txt"
PID_FILE = REF_DIR / "gptsovits.pid"

DEFAULT_GPTSOVITS_DIR = Path(os.getenv("PIRU_GPTSOVITS_DIR", r"C:\Project\GPT-SoVITS"))
DEFAULT_GPTSOVITS_URL = os.getenv("PIRU_GPTSOVITS_URL", "http://127.0.0.1:9880").rstrip("/")

# Qwen3-TTS (faster-qwen3-tts CUDA 그래프) — 프로젝트와 분리된 전용 가상환경에서 실행
QWEN3_PID_FILE = REF_DIR / "qwen3tts.pid"
QWEN3_SERVER = ROOT / "voice" / "qwen_tts_server.py"
DEFAULT_QWEN3_DIR = Path(os.getenv("PIRU_QWEN3_DIR", r"C:\Project\Qwen3-TTS"))
DEFAULT_QWEN3_URL = os.getenv("PIRU_QWEN3_URL", "http://127.0.0.1:9881").rstrip("/")
DEFAULT_QWEN3_MODEL = os.getenv("PIRU_QWEN3_MODEL", "Qwen/Qwen3-TTS-12Hz-0.6B-Base").strip()
DEFAULT_QWEN3_EQ_DB = os.getenv("PIRU_QWEN3_EQ_DB", "4").strip() or "4"
# 2026-12 실측으로 동작을 확인한 조합 (transformers 최신 5.24는 qwen-tts-hf와 비호환)
QWEN3_TORCH_INDEX = "https://download.pytorch.org/whl/cu126"
QWEN3_PACKAGES = ["faster-qwen3-tts==0.5.4", "transformers==5.15.1", "soundfile", "scipy"]
QWEN3_TORCH = ["torch==2.7.1", "torchaudio==2.7.1"]


def _is_port_open(url: str, timeout: float = 0.4) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 9880
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _find_gptsovits_python(base_dir: Path) -> Optional[Path]:
    for rel in (
        Path("runtime") / "python.exe",
        Path(".venv") / "Scripts" / "python.exe",
        Path("venv") / "Scripts" / "python.exe",
    ):
        cand = base_dir / rel
        if cand.is_file():
            return cand
    return None


def _get_gpu_vram_summary() -> str:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.free,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return "(nvidia-smi 미감지)"


def inspect_wav(wav_path: Path) -> dict:
    if not wav_path.is_file():
        return {"exists": False}
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            ch = wf.getnchannels()
            dur = round(frames / float(rate), 2) if rate else 0.0
            return {
                "exists": True,
                "path": str(wav_path),
                "size_kb": round(wav_path.stat().st_size / 1024.0, 1),
                "channels": ch,
                "sample_rate": rate,
                "duration_sec": dur,
            }
    except Exception as e:
        return {"exists": True, "path": str(wav_path), "error": str(e)}


def cmd_status(gptsovits_dir: Path, url: str) -> int:
    api_script = gptsovits_dir / "api_v2.py"
    py_exe = _find_gptsovits_python(gptsovits_dir)
    online = _is_port_open(url)
    wav_info = inspect_wav(REF_WAV)
    ref_text = REF_TXT.read_text(encoding="utf-8").strip() if REF_TXT.is_file() else ""

    print("=== 피루 로컬 음성 복제 (GPT-SoVITS) 상태 ===")
    print(f"- GPT-SoVITS 폴더 : {gptsovits_dir} ({'설치됨' if api_script.is_file() else '미설치'})")
    print(f"- 내장 Python     : {py_exe if py_exe else '미감지'}")
    print(f"- API 서버 상태   : {url} ({'🟢 ONLINE' if online else '⚪ OFFLINE'})")
    print(f"- GPU VRAM        : {_get_gpu_vram_summary()}")
    if wav_info.get("exists") and "error" not in wav_info:
        print(
            f"- 레퍼런스 WAV    : {wav_info['path']} "
            f"({wav_info['duration_sec']}초, {wav_info['sample_rate']}Hz, {wav_info['channels']}ch, {wav_info['size_kb']}KB)"
        )
        print(f"- 레퍼런스 대사   : {ref_text or '(비어 있음)'}")
    else:
        print(f"- 레퍼런스 WAV    : 미등록 ({wav_info.get('error', '파일 없음')})")
    return 0


def cmd_set_ref(src_wav: Path, prompt_text: str) -> int:
    if not src_wav.is_file():
        print(f"[오류] 파일을 찾을 수 없습니다: {src_wav}", file=sys.stderr)
        return 1
    info = inspect_wav(src_wav)
    if "error" in info:
        print(f"[오류] 올바른 WAV 파일이 아닙니다: {info['error']}", file=sys.stderr)
        return 1

    REF_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_wav, REF_WAV)
    REF_TXT.write_text((prompt_text or "").strip(), encoding="utf-8")

    dur = info.get("duration_sec", 0.0)
    warn = ""
    if dur < 3.0 or dur > 15.0:
        warn = " (권장 길이는 3~10초 사이의 깨끗한 단일 화자 녹음입니다.)"
    print(f"[완료] 피루 레퍼런스 음성을 교체했습니다: {REF_WAV} ({dur}초){warn}")
    return 0


# 음성 서버 백그라운드 실행 플래그: '숨은 콘솔'을 만들어 줌.
# DETACHED_PROCESS 를 함께 쓰면 CREATE_NO_WINDOW 가 무시되고, 가상환경 python.exe(실제 파이썬을 자식으로 다시 실행)의
# 자식이 물려받을 콘솔이 없어 새 cmd 창이 떠서 부팅 셸·화면을 가립니다. 그래서 DETACHED_PROCESS 는 쓰지 않습니다.
SERVER_CREATIONFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def cmd_start(gptsovits_dir: Path, url: str) -> int:
    if _is_port_open(url):
        print(f"[안내] GPT-SoVITS API 서버가 이미 실행 중입니다 ({url}).")
        return 0
    api_script = gptsovits_dir / "api_v2.py"
    if not api_script.is_file():
        print(
            f"[오류] '{api_script}'를 찾을 수 없습니다.\n"
            f"GPT-SoVITS Windows 통합 패키지를 '{gptsovits_dir}'에 압축 해제한 뒤 다시 실행해 주세요.",
            file=sys.stderr,
        )
        return 1

    py_exe = _find_gptsovits_python(gptsovits_dir) or Path(sys.executable)
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = str(parsed.port or 9880)

    proc = subprocess.Popen(
        [str(py_exe), str(api_script), "-a", host, "-p", port],
        cwd=str(gptsovits_dir),
        creationflags=SERVER_CREATIONFLAGS,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    REF_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(json.dumps({"pid": proc.pid, "url": url}), encoding="utf-8")
    print(f"[시작] GPT-SoVITS API 서버를 백그라운드로 기동했습니다 (PID={proc.pid}, {url}). 모델 로드에 10~20초 소요됩니다.")
    return 0


def cmd_stop(pid_file: Path = PID_FILE, label: str = "GPT-SoVITS") -> int:
    if not pid_file.is_file():
        print(f"[안내] 관리 중인 {label} PID 기록이 없습니다.")
        return 0
    try:
        meta = json.loads(pid_file.read_text(encoding="utf-8"))
        pid = int(meta.get("pid", 0))
    except Exception:
        pid = 0
    if pid > 0:
        if os.name == "nt":
            # 허브·GPU 감시자(창 없는 프로세스)에서 불려도 콘솔 창이 번쩍이지 않도록
            try:
                stopped = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, timeout=5,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                return 1
            if stopped.returncode != 0 and _pid_alive(pid):
                return 1
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
    pid_file.unlink(missing_ok=True)
    print(f"[종료] {label} 서버(PID={pid})를 종료하고 GPU VRAM을 해제했습니다.")
    return 0


QWEN3_START_GRACE_SEC = 15 * 60  # 첫 실행 모델 다운로드까지 고려한 '켜지는 중' 인정 시간


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def qwen3_state(url: str = DEFAULT_QWEN3_URL, pid_file: Optional[Path] = None) -> str:
    """'on'(요청 받는 중) · 'starting'(기동한 프로세스가 모델을 불러오는 중) · 'off'."""
    if _is_port_open(url):
        return "on"
    pid_file = pid_file or QWEN3_PID_FILE
    try:
        import time

        meta = json.loads(pid_file.read_text(encoding="utf-8"))
        fresh = time.time() - pid_file.stat().st_mtime < QWEN3_START_GRACE_SEC
        if fresh and _pid_alive(int(meta.get("pid", 0))):
            return "starting"
    except (OSError, ValueError, TypeError):
        pass
    return "off"


def _qwen3_python(qwen_dir: Path) -> Optional[Path]:
    override = os.getenv("PIRU_QWEN3_PYTHON", "").strip()
    if override and Path(override).is_file():
        return Path(override)
    for rel in (Path(".venv") / "Scripts" / "python.exe", Path(".venv") / "bin" / "python"):
        if (qwen_dir / rel).is_file():
            return qwen_dir / rel
    return None


def build_qwen3_command(py_exe: Path, url: str, model: str, eq_db: str) -> list[str]:
    port = str(urlparse(url).port or 9881)
    return [str(py_exe), str(QWEN3_SERVER), "--ref", str(REF_WAV), "--model", model, "--port", port, "--eq-db", str(eq_db)]


def cmd_qwen3_status(qwen_dir: Path, url: str, model: str) -> int:
    py_exe = _qwen3_python(qwen_dir)
    online = _is_port_open(url)
    print("=== 피루 로컬 음성 복제 (Qwen3-TTS) 상태 ===")
    print(f"- 전용 Python     : {py_exe if py_exe else f'미설치 (--setup-qwen3 {qwen_dir})'}")
    print(f"- 모델            : {model}")
    print(f"- API 서버 상태   : {url} ({'🟢 ONLINE' if online else '⚪ OFFLINE'})")
    print(f"- GPU VRAM        : {_get_gpu_vram_summary()}")
    print(f"- 레퍼런스 WAV    : {REF_WAV if REF_WAV.is_file() else '미등록'}")
    manual_flag = REF_DIR / "qwen3_manual_stop.flag"
    guard_on = os.getenv("PIRU_TTS_GPU_GUARD", "true").strip().lower() not in ("0", "false", "no", "off")
    print(f"- GPU 자동 양보   : {'ON (수동 중지 상태)' if (guard_on and manual_flag.is_file()) else ('ON (게임·무거운 작업 시 자동 중지/복구)' if guard_on else 'OFF')}")
    print("- 대화에 쓰려면 .env에 PIRU_TTS_ENGINE=qwen3 (실패 시 GPT-SoVITS → Gemini → Edge 순 폴백)")
    return 0


def cmd_qwen3_start(qwen_dir: Path, url: str, model: str, eq_db: str) -> int:
    state = qwen3_state(url)
    if state == "on":
        print(f"[안내] Qwen3-TTS 서버가 이미 실행 중입니다 ({url}).")
        return 0
    if state == "starting":  # 모델을 불러오는 중에 다시 띄우면 RAM·VRAM을 두 배로 차지함
        print(f"[안내] Qwen3-TTS 서버가 켜지는 중입니다 ({url}). 잠시 후 준비됩니다.")
        return 0
    py_exe = _qwen3_python(qwen_dir)
    if py_exe is None:
        print(f"[오류] Qwen3-TTS 전용 가상환경이 없습니다. 먼저 `--setup-qwen3 {qwen_dir}`를 실행해 주세요.", file=sys.stderr)
        return 1
    if not REF_WAV.is_file() or not REF_TXT.is_file():
        print(f"[오류] 레퍼런스 WAV와 대사({REF_WAV.name}, {REF_TXT.name})가 필요합니다. --set-ref로 등록해 주세요.", file=sys.stderr)
        return 1
    env = {**os.environ, "HF_HUB_DISABLE_TELEMETRY": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen(
        build_qwen3_command(py_exe, url, model, eq_db),
        cwd=str(qwen_dir if qwen_dir.is_dir() else ROOT),
        env=env,
        creationflags=SERVER_CREATIONFLAGS,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    REF_DIR.mkdir(parents=True, exist_ok=True)
    QWEN3_PID_FILE.write_text(json.dumps({"pid": proc.pid, "url": url, "model": model}), encoding="utf-8")
    print(
        f"[시작] Qwen3-TTS 서버를 백그라운드로 기동했습니다 (PID={proc.pid}, {url}). "
        "첫 실행은 모델 다운로드, 이후 CUDA 그래프 준비에 약 30초 소요됩니다."
    )
    return 0


def cmd_setup_qwen3(qwen_dir: Path) -> int:
    """전용 가상환경 생성 + 검증된 버전 설치 (프로젝트 가상환경은 건드리지 않음)"""
    qwen_dir.mkdir(parents=True, exist_ok=True)
    venv = qwen_dir / ".venv"
    steps = []
    if _qwen3_python(qwen_dir) is None:
        steps.append([sys.executable, "-m", "venv", str(venv)])
    py = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    steps += [
        [py, "-m", "pip", "install", "--upgrade", "pip"],
        [py, "-m", "pip", "install", *QWEN3_TORCH, "--index-url", QWEN3_TORCH_INDEX],
        [py, "-m", "pip", "install", *QWEN3_PACKAGES],
    ]
    for cmd in steps:
        print("[설치] " + " ".join(cmd[1:] if cmd[0] == py else cmd), flush=True)
        if subprocess.run(cmd).returncode != 0:
            print("[오류] 설치 단계가 실패했습니다. 위 출력을 확인해 주세요.", file=sys.stderr)
            return 1
    print(f"[완료] Qwen3-TTS 전용 환경 준비 완료: {py}\n다음: python tools/voice_clone_manager.py --engine qwen3 --start")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="피루 로컬 음성 복제(GPT-SoVITS / Qwen3-TTS) 관리 도구")
    parser.add_argument("--engine", choices=("gptsovits", "qwen3"), default="gptsovits", help="관리할 음성 복제 엔진")
    parser.add_argument("--setup-qwen3", metavar="DIR", nargs="?", const=str(DEFAULT_QWEN3_DIR),
                        help="Qwen3-TTS 전용 가상환경 설치 (기본: PIRU_QWEN3_DIR)")
    parser.add_argument("--model", default=DEFAULT_QWEN3_MODEL, help="Qwen3-TTS 모델 (0.6B 기본, 1.7B는 VRAM 약 4.6GB)")
    parser.add_argument("--status", action="store_true", help="설치·실행·레퍼런스·VRAM 상태 확인")
    parser.add_argument("--set-ref", metavar="WAV_PATH", help="레퍼런스 WAV 파일 등록/교체")
    parser.add_argument("--text", default="", help="--set-ref 음성의 정확한 한국어 대사 텍스트")
    parser.add_argument("--start", action="store_true", help="GPT-SoVITS api_v2 서버 기동")
    parser.add_argument("--stop", action="store_true", help="GPT-SoVITS 서버 종료 (VRAM 회수)")
    parser.add_argument("--dir", default=str(DEFAULT_GPTSOVITS_DIR), help="GPT-SoVITS 설치 경로")
    parser.add_argument("--url", default=DEFAULT_GPTSOVITS_URL, help="GPT-SoVITS API 주소")
    args = parser.parse_args()

    if args.setup_qwen3:
        return cmd_setup_qwen3(Path(args.setup_qwen3))
    if args.set_ref:
        return cmd_set_ref(Path(args.set_ref), args.text)
    if args.engine == "qwen3":
        qdir = DEFAULT_QWEN3_DIR
        qurl = DEFAULT_QWEN3_URL if args.url == DEFAULT_GPTSOVITS_URL else args.url.rstrip("/")
        if args.start:
            (REF_DIR / "qwen3_manual_stop.flag").unlink(missing_ok=True)
            return cmd_qwen3_start(qdir, qurl, args.model, DEFAULT_QWEN3_EQ_DB)
        if args.stop:
            REF_DIR.mkdir(parents=True, exist_ok=True)
            (REF_DIR / "qwen3_manual_stop.flag").write_text("manual_stop\n", encoding="utf-8")
            return cmd_stop(QWEN3_PID_FILE, "Qwen3-TTS")
        return cmd_qwen3_status(qdir, qurl, args.model)

    base = Path(args.dir)
    if args.start:
        return cmd_start(base, args.url)
    if args.stop:
        return cmd_stop()
    return cmd_status(base, args.url)


if __name__ == "__main__":
    raise SystemExit(main())
