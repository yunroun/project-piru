"""
piru_launcher.py
피루(Piru) 원클릭 통합 런처 & 헬스체크 워치독 (Unified Launcher + Healthcheck Watchdog)
- 기본 실행 (`python piru_launcher.py`):
  1) 중앙 허브 서버(`server.py` + 스팟라이트)가 꺼져 있으면 자동 기동
  2) `/health` 엔드포인트 정상 응답 확인
  3) 실시간 음성 대화 클라이언트(`voice.voice_client`) 즉시 연결 실행
- 백그라운드 자동 실행 모드 (`python piru_launcher.py --background`):
  1) 콘솔 없이 중앙 허브 서버 + 스팟라이트를 상시 구동
  2) 30초마다 `/health` 헬스체크 수행, 서버 비정상 종료 시 자동 재기동(Self-Healing)
"""

import argparse
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "data" / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(BASE_DIR))
from core.config import settings

HEALTH_URL = f"http://127.0.0.1:{settings.SERVER_PORT}/health"


def is_server_healthy(timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_server_process() -> subprocess.Popen:
    env = os.environ.copy()
    env["PIRU_NO_RELOAD"] = "1"
    env["PYTHONUTF8"] = "1"
    log_path = LOG_DIR / "server.log"
    log_file = open(log_path, "a", encoding="utf-8")

    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = subprocess.Popen(
        [sys.executable, str(BASE_DIR / "server.py")],
        cwd=str(BASE_DIR),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
    )
    return proc


def wait_for_server(max_wait_sec: float = 20.0) -> bool:
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        if is_server_healthy(timeout=1.5):
            return True
        time.sleep(0.5)
    return False


def run_background_watchdog():
    """PC 부팅 시 백그라운드로 서버를 유지하고 30초마다 헬스체크·자동 복구합니다."""
    server_proc = None
    while True:
        if not is_server_healthy(timeout=2.0):
            if server_proc and server_proc.poll() is None:
                try:
                    server_proc.terminate()
                except Exception:
                    pass
            server_proc = start_server_process()
            wait_for_server(max_wait_sec=20.0)
        time.sleep(30.0)


def main():
    parser = argparse.ArgumentParser(description="피루(Piru) 통합 런처")
    parser.add_argument("--background", action="store_true", help="서버 + 스팟라이트 백그라운드 상시 구동 및 헬스체크 워치독")
    parser.add_argument("--no-voice", action="store_true", help="음성 클라이언트 없이 서버만 기동")
    args = parser.parse_args()

    if args.background:
        run_background_watchdog()
        return

    print("=" * 60)
    print("  ⚡ 피루(Piru) 원클릭 통합 런처 시작")
    print("=" * 60)

    spawned_server = None
    if is_server_healthy():
        print(f"✅ 중앙 허브 서버가 이미 실행 중입니다. ({HEALTH_URL})")
    else:
        print("🚀 중앙 허브 서버(server.py + 스팟라이트) 백그라운드 기동 중...")
        spawned_server = start_server_process()
        if wait_for_server(max_wait_sec=20.0):
            print(f"✅ 중앙 허브 서버 헬스체크 통과! (웹 UI: http://127.0.0.1:{settings.SERVER_PORT})")
        else:
            print("⚠️ 서버 응답이 지연되고 있습니다. (로그 확인: data/logs/server.log)")

    if args.no_voice:
        print("ℹ️ --no-voice 모드: 서버 기동 완료. 창을 닫아도 서버는 계속 동작합니다.")
        return

    try:
        print("\n🎙️ 실시간 음성 대화 클라이언트를 연결합니다...")
        subprocess.run([sys.executable, "-m", "voice.voice_client"], cwd=str(BASE_DIR))
    except KeyboardInterrupt:
        pass
    finally:
        if spawned_server and spawned_server.poll() is None:
            print("\n🛑 함께 시작한 중앙 허브 서버를 안전하게 종료합니다...")
            spawned_server.terminate()
            try:
                spawned_server.wait(timeout=5)
            except Exception:
                spawned_server.kill()
        print("👋 피루 통합 런처를 종료했습니다.")


if __name__ == "__main__":
    main()
