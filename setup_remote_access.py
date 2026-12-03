"""
setup_remote_access.py
[Phase 4-A] 스마트폰 원격 보안 접속 도우미 (토큰 발급 · Tailscale/로컬 IP 자동 탐색 · 모바일 PWA URL 안내)
사용법:
  python setup_remote_access.py status          -> 현재 접속 가능한 모바일 URL 및 보안 상태 점검
  python setup_remote_access.py generate-token  -> 강력한 PIRU_ACCESS_TOKEN 자동 생성 및 .env 저장
  python setup_remote_access.py https           -> Tailscale Serve로 HTTPS 보안 접속 개방 (웹 푸시·음성 입력 필수)
"""

import secrets
import socket
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
sys.path.insert(0, str(BASE_DIR))
from core.config import settings


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_tailscale_ip() -> str:
    try:
        out = subprocess.check_output(["tailscale", "ip", "-4"], text=True, timeout=3, stderr=subprocess.DEVNULL)
        return out.strip().splitlines()[0].strip()
    except Exception:
        return ""


def generate_and_save_token() -> str:
    token = secrets.token_urlsafe(24)
    if ENV_FILE.exists():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
        replaced = False
        new_lines = []
        for line in lines:
            if line.strip().startswith("PIRU_ACCESS_TOKEN="):
                new_lines.append(f"PIRU_ACCESS_TOKEN={token}")
                replaced = True
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(f"PIRU_ACCESS_TOKEN={token}")
        ENV_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    else:
        ENV_FILE.write_text(f"PIRU_ACCESS_TOKEN={token}\n", encoding="utf-8")
    return token


def show_status():
    local_ip = get_local_ip()
    ts_ip = get_tailscale_ip()
    port = settings.SERVER_PORT
    has_token = bool(settings.PIRU_ACCESS_TOKEN)

    print("=" * 64)
    print("  📱 피루(Piru) 모바일 원격 접속 & 보안 진단")
    print("=" * 64)
    print(f"  - 서버 바인딩: {settings.SERVER_HOST}:{port}")
    print(f"  - 접속 토큰(PIRU_ACCESS_TOKEN): {'✅ 설정됨 (보안 활성화)' if has_token else '⚠️ 미설정 (외부 접속 전 generate-token 권장)'}")
    print(f"  - 같은 핫스팟/와이파이 모바일 URL : http://{local_ip}:{port}/mobile")
    if ts_ip:
        print(f"  - Tailscale 사설 VPN 모바일 URL   : http://{ts_ip}:{port}/mobile")
        https_url = get_tailscale_https_url()
        if https_url:
            print(f"  - HTTPS(푸시·음성 입력용) URL     : {https_url}/mobile  (미설정 시 `python setup_remote_access.py https`)")
    else:
        print("  - Tailscale 사설 VPN             : 미설치 (외부망 상시 접속 시 https://tailscale.com 설치 권장)")
    print("=" * 64)


def get_tailscale_https_url() -> str:
    """Tailscale MagicDNS 이름(예: my-pc.tailnet-xxxx.ts.net)을 조회해 https 주소를 만듭니다."""
    try:
        import json as _json
        out = subprocess.check_output(["tailscale", "status", "--json"], text=True, timeout=5, stderr=subprocess.DEVNULL)
        dns_name = (_json.loads(out).get("Self") or {}).get("DNSName", "").rstrip(".")
        return f"https://{dns_name}" if dns_name else ""
    except Exception:
        return ""


def setup_https():
    """[5-6] 웹 푸시·모바일 마이크는 HTTPS 보안 연결이 필수이므로, Tailscale Serve로 정식 인증서 HTTPS를 엽니다."""
    port = settings.SERVER_PORT
    print("=" * 64)
    print("  🔒 피루 모바일 HTTPS 보안 접속 설정 (웹 푸시 · 음성 입력 필수 조건)")
    print("=" * 64)
    if not get_tailscale_ip():
        print("  ⚠️ Tailscale이 설치/로그인되어 있지 않습니다.")
        print("  1) PC와 스마트폰 모두 https://tailscale.com/download 에서 설치 후 같은 계정으로 로그인")
        print("  2) Tailscale 관리 콘솔(https://login.tailscale.com/admin/dns)에서 MagicDNS와 'HTTPS Certificates'를 활성화")
        print("  3) 다시 `python setup_remote_access.py https` 실행")
        print("=" * 64)
        return
    try:
        # --bg: 재부팅 후에도 유지되는 백그라운드 서브. tailnet 내부 기기만 접속 가능(외부 공개 아님).
        subprocess.check_call(["tailscale", "serve", "--bg", str(port)], timeout=30)
    except Exception as e:
        print(f"  ❌ tailscale serve 실행 실패: {e}")
        print("     관리 콘솔에서 'HTTPS Certificates'가 켜져 있는지 확인하고, 관리자 권한 터미널에서 다시 시도해 주세요.")
        print("=" * 64)
        return
    url = get_tailscale_https_url()
    print("  ✅ HTTPS 프록시 활성화 완료 (Tailscale 사설망 전용, 인터넷 공개 아님)")
    if url:
        print(f"  📱 스마트폰 Chrome에서 접속: {url}/mobile")
    print("     접속 후 메뉴 → '홈 화면에 추가'로 앱을 설치하고, 상단 🔕 버튼을 눌러 푸시 알림을 켜세요.")
    print("     해제: tailscale serve reset")
    print("=" * 64)


def main():
    cmd = (sys.argv[1].lower() if len(sys.argv) > 1 else "status").strip()
    if cmd == "https":
        setup_https()
    elif cmd == "generate-token":
        token = generate_and_save_token()
        print(f"✅ 새 PIRU_ACCESS_TOKEN 발급 및 .env 저장 완료:\n   {token}")
        print("   서버를 재시작한 뒤 모바일 PWA 접속 시 🔐 버튼에 위 토큰을 입력해 주세요.")
    else:
        show_status()


if __name__ == "__main__":
    main()
