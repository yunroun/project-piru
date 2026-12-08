"""
tools/piru_controller.py
피루(Piru) 초경량 마스터 전원 컨트롤러 & 노트북/모바일 PWA 관리자 앱 서버 (기본 포트: 8089)
- 피루 본체(server.py)와 완전히 분리된 초경량 표준 라이브러리 HTTP 서버(RAM ~15MB, 외부 프레임워크 무의존).
- 마스터 스위치 OFF 시: 중앙 허브(server.py), Qwen3-TTS(VRAM 반환), desktop_hud.py 종료 + 커스텀 셸 해제.
- 마스터 스위치 ON 시: 커스텀 셸 복원 + 중앙 허브(server.py) + desktop_hud.py 일괄 기동.
- 노트북(Edge --app 전용 창)과 모바일(PWA 홈 화면 설치) 모두에서 접속·제어 가능.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import settings

CONTROLLER_PORT = int(os.getenv("PIRU_CONTROLLER_PORT", "8089"))
STATE_FILE = ROOT / "data" / "piru_power_state.json"
AVATAR_PNG = ROOT / "core" / "boot_shell_assets" / "avatar-portrait.png"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_ACTION_LOCK = threading.Lock()


def _console_python() -> str:
    exe = Path(sys.executable)
    if exe.name.casefold() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def _windowless_python() -> str:
    exe = Path(sys.executable)
    if exe.name.casefold() == "python.exe":
        cand = exe.with_name("pythonw.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _load_state() -> Dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"enabled": True, "restore_custom_shell": False}


def _save_state(state: Dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _custom_shell_registered() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows NT\CurrentVersion\Winlogon") as key:
            val, _ = winreg.QueryValueEx(key, "Shell")
            return "boot_shell.py" in str(val).lower()
    except OSError:
        return False


def _set_custom_shell(enable: bool) -> bool:
    if os.name != "nt":
        return False
    flag = "--install" if enable else "--uninstall"
    try:
        res = subprocess.run(
            [_console_python(), str(ROOT / "setup_boot_shell.py"), flag],
            cwd=ROOT, capture_output=True, timeout=10, creationflags=_CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except Exception:
        return False


def _list_python_processes() -> List[Dict[str, Any]]:
    """psutil 우선 사용(PowerShell 매 10초 스폰 제거)으로 진짜 초경량 프로세스 조회."""
    try:
        import psutil
        out: List[Dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            cmdline = " ".join(proc.info.get("cmdline") or [])
            out.append({
                "ProcessId": int(proc.info.get("pid") or 0),
                "ParentProcessId": int(proc.info.get("ppid") or 0),
                "CommandLine": cmdline,
            })
        return out
    except Exception:
        pass
    if os.name != "nt":
        return []
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' } | "
        "Select-Object ProcessId, ParentProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=6, creationflags=_CREATE_NO_WINDOW,
        )
        raw = (res.stdout or b"").decode("utf-8", errors="ignore").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return [parsed]
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _kill_pids(pids: List[int]) -> None:
    if os.name != "nt" or not pids:
        return
    me = os.getpid()
    for pid in set(pids):
        if pid and pid != me:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, timeout=4, creationflags=_CREATE_NO_WINDOW,
                )
            except Exception:
                pass


def _find_piru_pids() -> Dict[str, List[int]]:
    procs = _list_python_processes()
    found: Dict[str, List[int]] = {"hub": [], "qwen3": [], "hud": [], "boot_shell": []}
    for p in procs:
        pid = int(p.get("ProcessId") or 0)
        cmd = str(p.get("CommandLine") or "").lower()
        if not pid or "piru_controller.py" in cmd or "piru_manager_app.py" in cmd:
            continue
        if "ai-secretary" in cmd and "server.py" in cmd:
            found["hub"].append(pid)
        elif "qwen_tts_server.py" in cmd:
            found["qwen3"].append(pid)
        elif "desktop_hud.py" in cmd:
            found["hud"].append(pid)
        elif "boot_shell.py" in cmd:
            found["boot_shell"].append(pid)
    # uvicorn --reload 자식 워커(multiprocessing.spawn)가 8088을 물려받은 경우만 안전하게 포함
    by_pid = {int(p.get("ProcessId") or 0): p for p in procs}
    hub_set = set(found["hub"])
    for p in procs:
        pid = int(p.get("ProcessId") or 0)
        ppid = int(p.get("ParentProcessId") or 0)
        cmd = str(p.get("CommandLine") or "").lower()
        if pid and ppid in hub_set and pid not in hub_set:
            found["hub"].append(pid)
            hub_set.add(pid)
        elif pid and "multiprocessing.spawn" in cmd and ppid not in by_pid and _port_open(settings.SERVER_PORT):
            # 부모가 이미 종료된 고아 multiprocessing 워커: 포트 소유자와 부모 PID가 일치할 때만 포함
            if pid not in hub_set:
                found["hub"].append(pid)
                hub_set.add(pid)
    return found


def _is_virtual_ip(ip: str) -> bool:
    """VirtualBox(192.168.56.x), APIPA(169.254.x), Docker/WSL(172.17-31.x) 가상 어댑터 IP 제외."""
    if ip.startswith(("127.", "169.254.", "192.168.56.")):
        return True
    parts = ip.split(".")
    if len(parts) == 4 and parts[0] == "172" and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
        return True
    return False


def _get_lan_urls(port: int) -> List[str]:
    urls: List[str] = []
    seen = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if _is_virtual_ip(ip) or ip in seen:
                continue
            seen.add(ip)
            urls.append(f"http://{ip}:{port}")
    except Exception:
        pass
    # Tailscale(100.x) 우선, 일반 Wi-Fi/LAN 순서
    urls.sort(key=lambda u: (0 if "://100." in u else 1, u))
    return urls[:4]


def _ensure_explorer_running() -> None:
    """커스텀 셸 상태에서 피루를 끌 때 빈 화면에 갇히지 않도록 explorer.exe를 먼저 복구합니다."""
    if os.name != "nt":
        return
    try:
        import ctypes
        if ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None) == 0:
            win_dir = os.environ.get("WINDIR", r"C:\Windows")
            subprocess.Popen([str(Path(win_dir) / "explorer.exe")], creationflags=_CREATE_NO_WINDOW)
            time.sleep(0.5)
    except Exception:
        pass


_PID_CACHE: Dict[str, Any] = {"ts": 0.0, "pids": {"hub": [], "qwen3": [], "hud": [], "boot_shell": []}}


def _get_cached_pids(*, force: bool = False) -> Dict[str, List[int]]:
    now = time.monotonic()
    if force or (now - _PID_CACHE["ts"] > 15.0):
        _PID_CACHE["pids"] = _find_piru_pids()
        _PID_CACHE["ts"] = now
    return _PID_CACHE["pids"]


def _pid_refresh_loop() -> None:
    while True:
        try:
            _get_cached_pids(force=True)
        except Exception:
            pass
        time.sleep(10.0)


def _probe_hub_health(port: int) -> Dict[str, Any]:
    """허브의 /sleep-overlay/status에서 실행 코드 버전·데스크톱 이름·핫키 상태를 0.35초 내 가볍게 조회합니다."""
    try:
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/sleep-overlay/status", timeout=0.35) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def get_system_status(*, refresh_pids: bool = False) -> Dict[str, Any]:
    hub_online = _port_open(settings.SERVER_PORT)
    qwen_online = _port_open(9881)
    custom_shell = _custom_shell_registered()
    state = _load_state()
    pids = _get_cached_pids(force=refresh_pids) if refresh_pids else _PID_CACHE["pids"]
    hub_health = _probe_hub_health(settings.SERVER_PORT) if hub_online else {}
    return {
        "piru_on": hub_online,
        "hub_online": hub_online,
        "hub_port": settings.SERVER_PORT,
        "hub_pids": pids["hub"],
        "hub_health": hub_health,
        "qwen3_online": qwen_online,
        "hud_online": bool(pids["hud"]),
        "custom_shell": custom_shell,
        "restore_custom_shell": bool(state.get("restore_custom_shell", False)),
        "controller_port": CONTROLLER_PORT,
        "lan_urls": _get_lan_urls(CONTROLLER_PORT),
        "hub_lan_urls": _get_lan_urls(settings.SERVER_PORT),
        "token_required": bool(settings.PIRU_ACCESS_TOKEN),
        "user_call_name": settings.USER_CALL_NAME,
    }


def power_off_piru() -> Dict[str, Any]:
    """피루 전체(중앙 허브, Qwen3-TTS, HUD, 절전 감시자, 커스텀 셸)를 깔끔히 끕니다."""
    with _ACTION_LOCK:
        was_shell = _custom_shell_registered()
        state = _load_state()
        if was_shell:
            state["restore_custom_shell"] = True
            _set_custom_shell(False)
        state["enabled"] = False
        _save_state(state)

        # 커스텀 셸 상태였다면 종료 전 explorer.exe 복구로 빈 화면 갇힘 방지
        _ensure_explorer_running()

        pids = _find_piru_pids()
        all_targets = pids["hub"] + pids["qwen3"] + pids["hud"]
        _kill_pids(all_targets)
        # 포트 해제 잠시 대기
        stopped = False
        for _ in range(12):
            if not _port_open(settings.SERVER_PORT):
                stopped = True
                break
            time.sleep(0.25)
        return {
            "ok": stopped,
            "error": "" if stopped else "허브 포트가 아직 열려 있습니다. 관리자 권한 종료가 필요할 수 있습니다.",
            "action": "power_off",
            "status": get_system_status(refresh_pids=True),
        }


def power_on_piru(*, wait_ready: bool = True) -> Dict[str, Any]:
    """피루 전체(커스텀 셸 복원 + 중앙 허브 + HUD)를 일괄 기동합니다."""
    with _ACTION_LOCK:
        state = _load_state()
        if state.get("restore_custom_shell"):
            _set_custom_shell(True)
        state["enabled"] = True
        _save_state(state)

        if not _port_open(settings.SERVER_PORT):
            env = {**os.environ, "PIRU_NO_RELOAD": "1", "PYTHONUTF8": "1"}
            subprocess.Popen(
                [_console_python(), str(ROOT / "server.py")],
                cwd=ROOT, env=env, creationflags=_CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

        pids = _find_piru_pids()
        hud_script = ROOT / "tools" / "desktop_hud.py"
        if not pids["hud"] and hud_script.is_file():
            try:
                subprocess.Popen(
                    [_windowless_python(), str(hud_script)],
                    cwd=ROOT, creationflags=_CREATE_NO_WINDOW,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass

        ready = _port_open(settings.SERVER_PORT)
        if wait_ready and not ready:
            for _ in range(36):
                if _port_open(settings.SERVER_PORT):
                    ready = True
                    break
                time.sleep(0.4)

        return {
            "ok": ready,
            "error": "" if ready else "허브 기동 대기 시간이 초과되었습니다. 서버 로그를 확인해 주세요.",
            "action": "power_on",
            "status": get_system_status(refresh_pids=True),
        }


def restart_hub_only() -> Dict[str, Any]:
    with _ACTION_LOCK:
        pids = _find_piru_pids()
        _kill_pids(pids["hub"])
        for _ in range(12):
            if not _port_open(settings.SERVER_PORT):
                break
            time.sleep(0.25)
        env = {**os.environ, "PIRU_NO_RELOAD": "1", "PYTHONUTF8": "1"}
        subprocess.Popen(
            [_console_python(), str(ROOT / "server.py")],
            cwd=ROOT, env=env, creationflags=_CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(36):
            if _port_open(settings.SERVER_PORT):
                break
            time.sleep(0.4)
        return {"ok": True, "action": "restart_hub", "status": get_system_status()}


def _is_loopback(ip: str) -> bool:
    return ip in ("127.0.0.1", "::1", "localhost")


def _authorized(handler: BaseHTTPRequestHandler, query: Dict[str, List[str]]) -> bool:
    client_ip = handler.client_address[0]
    if _is_loopback(client_ip):
        return True
    expected = settings.PIRU_ACCESS_TOKEN
    # 비-로컬(LAN/원격) 요청은 PIRU_ACCESS_TOKEN이 반드시 설정되고 일치해야 허용
    if not expected:
        return False
    auth = handler.headers.get("Authorization", "")
    bearer = auth[7:].strip() if auth.startswith("Bearer ") else ""
    qtok = (query.get("token") or [""])[0].strip()
    return bearer == expected or qtok == expected


def _csrf_ok(handler: BaseHTTPRequestHandler) -> bool:
    """모든 POST 변경 요청에 커스텀 헤더(X-Piru-Manager: 1)와 Origin 일치 여부를 검증해 CSRF를 차단합니다."""
    if handler.headers.get("X-Piru-Manager", "").strip() != "1":
        return False
    origin = handler.headers.get("Origin", "").strip()
    host = handler.headers.get("Host", "").strip()
    if origin:
        parsed_origin = urllib.parse.urlparse(origin)
        if not parsed_origin.netloc or (host and parsed_origin.netloc.lower() != host.lower()):
            return False
    return True


class PiruControllerHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, body: bytes, content_type: str, status: int = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        self._send(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self._send(_MANAGER_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/manifest.webmanifest":
            manifest = {
                "name": "Piru Manager · 피루 제어 센터",
                "short_name": "Piru Manager",
                "start_url": "/",
                "display": "standalone",
                "background_color": "#0b141e",
                "theme_color": "#0b141e",
                "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png"}],
            }
            self._send(json.dumps(manifest, ensure_ascii=False).encode("utf-8"), "application/manifest+json; charset=utf-8")
            return
        if path == "/sw.js":
            sw = b"self.addEventListener('install', () => self.skipWaiting()); self.addEventListener('activate', () => self.clients.claim());"
            self._send(sw, "application/javascript; charset=utf-8")
            return
        if path == "/icon.png" and AVATAR_PNG.is_file():
            self._send(AVATAR_PNG.read_bytes(), "image/png")
            return
        if path == "/api/status":
            if not _authorized(self, query):
                self._send_json({"error": "유효한 PIRU_ACCESS_TOKEN이 필요합니다."}, HTTPStatus.UNAUTHORIZED)
                return
            self._send_json(get_system_status())
            return
        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if not _csrf_ok(self):
            self._send_json({"error": "유효하지 않은 요청 출처(CSRF 차단)입니다."}, HTTPStatus.FORBIDDEN)
            return
        if not _authorized(self, query):
            self._send_json({"error": "원격 제어에는 유효한 PIRU_ACCESS_TOKEN이 필요합니다."}, HTTPStatus.UNAUTHORIZED)
            return

        if path == "/api/power/on":
            self._send_json(power_on_piru(wait_ready=True))
            return
        if path == "/api/power/off":
            self._send_json(power_off_piru())
            return
        if path == "/api/hub/restart":
            self._send_json(restart_hub_only())
            return
        if path == "/api/toggle/custom_shell":
            current = _custom_shell_registered()
            ok = _set_custom_shell(not current)
            state = _load_state()
            state["restore_custom_shell"] = not current
            _save_state(state)
            self._send_json({"ok": ok, "custom_shell": _custom_shell_registered(), "status": get_system_status()})
            return
        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)


_MANAGER_HTML = r"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#0b141e">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <title>Piru Manager · 피루 제어 센터</title>
  <link rel="manifest" href="/manifest.webmanifest">
  <link rel="icon" href="/icon.png">
  <style>
    :root {
      color-scheme: dark;
      --bg: #081019;
      --sidebar: #0d1825;
      --card: rgba(18, 31, 46, .92);
      --line: rgba(125, 198, 238, .2);
      --ink: #eef7ff;
      --muted: #93afc4;
      --accent: #68cdfa;
      --on: #45d89e;
      --off: #ff6f7d;
      font-family: "Pretendard", "Malgun Gothic", system-ui, sans-serif;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; width: 100%; height: 100%;
      background: var(--bg); color: var(--ink);
    }
    .shell {
      display: grid; grid-template-columns: 360px 1fr;
      width: 100%; height: 100vh; overflow: hidden;
    }
    .side {
      background: linear-gradient(180deg, #101e2e 0%, #0a131d 100%);
      border-right: 1px solid var(--line);
      padding: 20px 18px 24px;
      display: flex; flex-direction: column; gap: 14px;
      overflow-y: auto;
    }
    .head { display: flex; align-items: center; gap: 12px; padding: 2px 2px 4px; }
    .head img { width: 48px; height: 48px; border-radius: 14px; object-fit: cover; border: 1px solid var(--line); }
    .head h1 { margin: 0; font-size: 1.25rem; letter-spacing: -.03em; }
    .head p { margin: 2px 0 0; color: var(--muted); font-size: .82rem; }
    .card {
      background: var(--card); border: 1px solid var(--line); border-radius: 16px;
      padding: 15px 16px;
    }
    .power-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
    .power-title { font-size: 1.04rem; font-weight: 800; }
    .power-sub { font-size: .8rem; color: var(--muted); margin-top: 3px; word-break: keep-all; }
    .power-btn {
      border: 0; border-radius: 999px; padding: 10px 20px; font-size: .92rem; font-weight: 800;
      cursor: pointer; transition: transform .15s ease, filter .15s ease;
      white-space: nowrap; flex: none;
    }
    .power-btn.is-on { background: linear-gradient(135deg, #2cb884, #1b8c64); color: #fff; box-shadow: 0 0 20px rgba(69, 216, 158, .32); }
    .power-btn.is-off { background: linear-gradient(135deg, #c94756, #8f2d39); color: #fff; box-shadow: 0 0 20px rgba(255, 111, 125, .25); }
    .power-btn:disabled { opacity: .55; cursor: wait; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 12px; }
    .pill {
      background: rgba(8, 16, 26, .72); border: 1px solid rgba(125, 198, 238, .14);
      border-radius: 10px; padding: 9px 11px; display: flex; justify-content: space-between; align-items: center;
      font-size: .82rem;
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--off); flex: none; }
    .dot.on { background: var(--on); box-shadow: 0 0 8px var(--on); }
    .sec-title { margin: 0 0 10px; font-size: .84rem; color: var(--muted); font-weight: 700; }
    .actions { display: grid; gap: 8px; }
    .act {
      width: 100%; display: flex; justify-content: space-between; align-items: center;
      background: rgba(11, 21, 33, .88); border: 1px solid var(--line); color: var(--ink);
      border-radius: 11px; padding: 11px 13px; font-size: .88rem; font-weight: 700;
      text-decoration: none; cursor: pointer;
    }
    .act:hover { border-color: var(--accent); background: rgba(24, 46, 68, .9); }
    .act.active { border-color: var(--accent); background: rgba(31, 69, 98, .72); color: #fff; }
    .act small { color: var(--muted); font-weight: 500; font-size: .78rem; }
    .status-msg { min-height: 18px; font-size: .8rem; color: var(--accent); margin-top: 8px; }
    .diag-alerts { display: grid; gap: 6px; margin-top: 10px; }
    .diag-badge {
      font-size: .78rem; line-height: 1.45; padding: 8px 10px; border-radius: 10px;
      border: 1px solid rgba(255, 190, 115, .45); background: rgba(255, 190, 115, .12); color: #ffd49c;
    }
    .diag-badge.danger {
      border-color: rgba(255, 111, 125, .5); background: rgba(255, 111, 125, .14); color: #ffb3bc;
    }
    .lan-box { font-size: .79rem; color: var(--muted); line-height: 1.55; }
    .lan-url {
      display: block; margin-top: 5px; padding: 5px 9px; border-radius: 8px;
      background: rgba(8, 16, 26, .85); color: var(--accent); font-family: Consolas, monospace;
      font-size: .78rem; word-break: break-all; cursor: pointer; border: 1px solid transparent;
    }
    .lan-url:hover { border-color: var(--accent); }
    .token-row { display: none; gap: 8px; margin-top: 10px; }
    .token-row.show { display: flex; }
    .token-row input {
      flex: 1; background: #08111b; border: 1px solid var(--line); border-radius: 10px;
      color: var(--ink); padding: 8px 10px; font-size: .84rem;
    }
    .token-row button {
      border: 1px solid var(--accent); background: transparent; color: var(--accent);
      border-radius: 10px; padding: 0 12px; font-weight: 700; cursor: pointer;
    }

    /* 우측 풀사이즈 관리자 워크스페이스 */
    .stage {
      position: relative; width: 100%; height: 100%;
      display: flex; flex-direction: column; background: #060c14;
    }
    .stage-bar {
      height: 46px; flex: none; padding: 0 16px;
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      background: #0c1724; border-bottom: 1px solid var(--line);
    }
    .tabs { display: flex; gap: 8px; }
    .tab {
      border: 1px solid var(--line); background: transparent; color: var(--muted);
      border-radius: 9px; padding: 6px 14px; font-size: .85rem; font-weight: 700; cursor: pointer;
    }
    .tab.active { background: rgba(104, 205, 250, .16); border-color: var(--accent); color: var(--ink); }
    .ext-link {
      font-size: .82rem; color: var(--muted); text-decoration: none;
      padding: 5px 10px; border-radius: 8px; border: 1px solid var(--line);
    }
    .ext-link:hover { color: var(--ink); border-color: var(--accent); }
    .frame-wrap { position: relative; flex: 1; width: 100%; height: 100%; }
    iframe#workspace {
      width: 100%; height: 100%; border: 0; background: #081019; display: block;
    }
    iframe#workspace[hidden] { display: none; }
    .offline-cover {
      position: absolute; inset: 0;
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px;
      background: radial-gradient(circle at 50% 40%, #132539 0%, #070e17 70%);
      text-align: center; padding: 24px;
    }
    .offline-cover[hidden] { display: none; }
    .offline-cover img {
      width: 112px; height: 112px; border-radius: 28px; object-fit: cover;
      border: 1px solid var(--line); opacity: .75; filter: grayscale(.35);
    }
    .offline-cover h2 { margin: 0; font-size: 1.35rem; }
    .offline-cover p { margin: 0; color: var(--muted); font-size: .92rem; max-width: 380px; }

    @media (max-width: 900px) {
      html, body { height: auto; }
      .shell { grid-template-columns: 1fr; height: auto; overflow: visible; }
      .side { border-right: 0; border-bottom: 1px solid var(--line); overflow: visible; }
      .stage { min-height: 75vh; }
    }
  </style>
</head>
<body>
  <div class="shell">
    <aside class="side">
      <header class="head">
        <img src="/icon.png" alt="Piru">
        <div>
          <h1>Piru Manager</h1>
          <p id="subtitle">피루 마스터 전원 · 관리자 제어 앱</p>
        </div>
      </header>

      <section class="card">
        <div class="power-row">
          <div>
            <div class="power-title" id="power-title">상태 확인 중...</div>
            <div class="power-sub" id="power-sub">중앙 허브 · 커스텀 셸 · 음성 · 절전 감시</div>
          </div>
          <button id="power-btn" class="power-btn is-off" type="button" disabled>...</button>
        </div>
        <div class="grid">
          <div class="pill"><span>중앙 허브</span><span class="dot" id="dot-hub"></span></div>
          <div class="pill"><span>커스텀 셸</span><span class="dot" id="dot-shell"></span></div>
          <div class="pill"><span>Qwen3 음성</span><span class="dot" id="dot-qwen"></span></div>
          <div class="pill"><span>데스크톱 HUD</span><span class="dot" id="dot-hud"></span></div>
        </div>
        <div class="status-msg" id="msg"></div>
        <div class="diag-alerts" id="diag-alerts"></div>
        <div class="token-row" id="token-row">
          <input id="token-input" type="password" placeholder="PIRU_ACCESS_TOKEN 입력">
          <button id="token-save" type="button">저장</button>
        </div>
      </section>

      <section class="card">
        <h2 class="sec-title">시스템 제어</h2>
        <div class="actions">
          <button class="act" id="btn-shell" type="button"><span>로그인 커스텀 셸 전환</span><small id="shell-state">확인 중</small></button>
          <button class="act" id="btn-restart" type="button"><span>피루 중앙 허브만 재시작</span><small>8088 재기동</small></button>
        </div>
      </section>

      <section class="card">
        <h2 class="sec-title">모바일 앱처럼 설치하기 (PWA)</h2>
        <div class="lan-box">
          스마트폰에서 아래 주소로 접속 후 <b>「홈 화면에 추가」</b>를 누르면 모바일 전용 앱으로 설치됩니다. (클릭 시 복사)
          <div id="lan-list"></div>
        </div>
      </section>
    </aside>

    <main class="stage">
      <div class="stage-bar">
        <div class="tabs">
          <button class="tab" id="tab-hub" type="button" data-path="/">피루 중앙 허브</button>
          <button class="tab" id="tab-monitor" type="button" data-path="/monitor">LLM 모델 모니터</button>
        </div>
        <div class="tabs">
          <button class="tab" id="workspace-close" type="button" hidden>작업 화면 닫기</button>
          <a class="ext-link" id="ext-open" href="#" target="_blank" rel="noopener">새 창으로 열기 ↗</a>
        </div>
      </div>
      <div class="frame-wrap">
        <iframe id="workspace" title="피루 관리자 워크스페이스" hidden></iframe>
        <div class="offline-cover" id="idle-cover" hidden>
          <h2>피루 작업 화면</h2>
          <p>중앙 허브나 모델 모니터를 선택하면 이곳에 열립니다.</p>
        </div>
        <div class="offline-cover" id="offline-cover">
          <img src="/icon.png" alt="Piru">
          <h2>피루 시스템이 꺼져 있습니다</h2>
          <p>피루 중앙 허브, 음성 엔진, 커스텀 셸, 절전 감시자가 모두 중지된 상태입니다. 켜기 버튼을 누르면 전체 기능이 즉시 복구됩니다.</p>
          <button class="power-btn is-on" id="cover-on-btn" type="button">피루 시스템 켜기</button>
        </div>
      </div>
    </main>
  </div>

  <script>
    "use strict";
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
    const $ = id => document.getElementById(id);
    const TOKEN_KEY = "piru-manager-token";
    const urlTok = new URLSearchParams(location.search).get("token");
    if (urlTok) { localStorage.setItem(TOKEN_KEY, urlTok); history.replaceState(null, "", "/"); }
    let state = null;
    let busy = false;
    let currentPath = null;
    let loadedUrl = "";
    let refreshing = false;
    let statusTimer;

    function authHeaders(method = "GET") {
      const tok = localStorage.getItem(TOKEN_KEY) || "";
      const h = tok ? {"Authorization": "Bearer " + tok} : {};
      if (method === "POST") h["X-Piru-Manager"] = "1";
      return h;
    }

    async function api(path, method = "GET") {
      const res = await fetch(path, {method, headers: authHeaders(method)});
      if (res.status === 401) {
        $("token-row").classList.add("show");
        throw new Error("원격 접속 토큰(PIRU_ACCESS_TOKEN)을 입력해 주세요.");
      }
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "요청 실패");
      $("token-row").classList.remove("show");
      return data;
    }

    function targetHubUrl(path) {
      const hubHost = location.hostname || "127.0.0.1";
      const port = state ? state.hub_port : 8088;
      const tok = localStorage.getItem(TOKEN_KEY) || "";
      const hash = tok ? "#token=" + encodeURIComponent(tok) : "";
      return `http://${hubHost}:${port}${path}${hash}`;
    }

    function syncWorkspace(forceReload = false) {
      const on = !!(state && state.piru_on);
      const show = on && currentPath !== null;
      const frame = $("workspace");
      $("offline-cover").hidden = on;
      $("idle-cover").hidden = !on || show;
      $("workspace-close").hidden = !show;
      frame.hidden = !show;
      const url = targetHubUrl(currentPath || "/");
      $("ext-open").href = url;
      if (!show) {
        if (loadedUrl) {
          frame.removeAttribute("src");
          loadedUrl = "";
        }
        return;
      }
      if (forceReload || loadedUrl !== url) {
        frame.src = url;
        loadedUrl = url;
      }
    }

    function render(st) {
      const wasOn = !!(state && state.piru_on);
      state = st;
      const on = !!st.piru_on;
      $("power-title").textContent = on ? "피루 시스템 ON" : "피루 시스템 OFF";
      $("power-sub").textContent = on
        ? "중앙 허브 · 음성 · 절전 감시가 정상 동작 중입니다."
        : "모든 피루 서비스와 커스텀 셸이 중지된 상태입니다.";
      const btn = $("power-btn");
      btn.disabled = busy;
      btn.textContent = busy ? "처리 중..." : (on ? "ON · 끄기" : "OFF · 켜기");
      btn.className = "power-btn " + (on ? "is-on" : "is-off");
      $("cover-on-btn").disabled = busy;

      $("dot-hub").className = "dot" + (st.hub_online ? " on" : "");
      $("dot-shell").className = "dot" + (st.custom_shell ? " on" : "");
      $("dot-qwen").className = "dot" + (st.qwen3_online ? " on" : "");
      $("dot-hud").className = "dot" + (st.hud_online ? " on" : "");
      $("shell-state").textContent = st.custom_shell ? "현재 ON" : "현재 OFF";

      const alerts = $("diag-alerts");
      alerts.replaceChildren();
      const hh = st.hub_health || {};
      if (st.hub_online && hh.code_stale) {
        const b = document.createElement("div");
        b.className = "diag-badge";
        b.textContent = "디스크 코드가 더 새롭습니다 · 아래 '중앙 허브만 재시작'을 눌러 반영하세요.";
        alerts.append(b);
      }
      if (st.hub_online && hh.desktop_ok === false) {
        const b = document.createElement("div");
        b.className = "diag-badge danger";
        b.textContent = "숨은 데스크톱(" + (hh.desktop_name || "unknown") + ")에서 실행 중 · 단축키/오버레이가 화면에 보이지 않습니다.";
        alerts.append(b);
      }
      if (st.hub_online && hh.running && hh.hotkey_registered === false) {
        const b = document.createElement("div");
        b.className = "diag-badge";
        b.textContent = "Ctrl+Alt+S 단축키 미등록 (다른 앱과 충돌 가능)";
        alerts.append(b);
      }

      const list = $("lan-list");
      list.replaceChildren();
      const urls = (st.lan_urls && st.lan_urls.length) ? st.lan_urls : ["http://127.0.0.1:" + st.controller_port];
      for (const u of urls) {
        const div = document.createElement("div");
        div.className = "lan-url";
        div.textContent = u;
        div.title = "클릭하여 주소 복사";
        div.addEventListener("click", () => {
          navigator.clipboard?.writeText(u).then(() => { $("msg").textContent = "주소를 복사했습니다: " + u; }).catch(() => {});
        });
        list.append(div);
      }

      syncWorkspace(!wasOn && on);
    }

    async function refresh() {
      if (refreshing || busy) return;
      refreshing = true;
      try {
        const st = await api("/api/status");
        if (!busy) render(st);
      } catch (e) {
        $("msg").textContent = e.message;
      } finally {
        refreshing = false;
      }
    }

    function scheduleStatus(delay = document.hidden ? 30000 : 5000) {
      clearTimeout(statusTimer);
      statusTimer = setTimeout(async () => {
        await refresh();
        scheduleStatus();
      }, delay);
    }

    async function runAction(path, label, reloadFrame = false) {
      if (busy) return;
      busy = true;
      $("msg").textContent = label + "...";
      if (state) render(state);
      try {
        const res = await api(path, "POST");
        if (res.ok === false) {
          $("msg").textContent = "실패: " + (res.error || label + "이 완료되지 않았습니다.");
        } else {
          $("msg").textContent = label + " 완료!";
        }
        if (res.status) render(res.status);
        if (reloadFrame && res.ok !== false) syncWorkspace(true);
      } catch (e) {
        $("msg").textContent = "오류: " + e.message;
      } finally {
        busy = false;
        if (state) render(state);
      }
    }

    document.querySelectorAll(".tab").forEach(tab => {
      if (!tab.dataset.path) return;
      tab.addEventListener("click", () => {
        currentPath = tab.dataset.path;
        document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t === tab));
        syncWorkspace(false);
      });
    });
    $("workspace-close").addEventListener("click", () => {
      currentPath = null;
      document.querySelectorAll(".tab[data-path]").forEach(tab => tab.classList.remove("active"));
      syncWorkspace();
    });

    $("power-btn").addEventListener("click", () => {
      if (!state) return;
      if (state.piru_on) {
        if (!window.confirm("피루 전체(중앙 허브 · 음성 · 커스텀 셸 · 절전 감시)를 끄시겠습니까?")) return;
        runAction("/api/power/off", "피루 시스템 전체 종료");
      } else {
        runAction("/api/power/on", "피루 시스템 전체 시작", true);
      }
    });
    $("cover-on-btn").addEventListener("click", () => runAction("/api/power/on", "피루 시스템 전체 시작", true));
    $("btn-shell").addEventListener("click", () => {
      if (!window.confirm("Windows 로그인 커스텀 셸 등록 상태를 전환하시겠습니까?")) return;
      runAction("/api/toggle/custom_shell", "커스텀 셸 전환");
    });
    $("btn-restart").addEventListener("click", () => runAction("/api/hub/restart", "중앙 허브 재시작", true));
    $("token-save").addEventListener("click", () => {
      localStorage.setItem(TOKEN_KEY, $("token-input").value.trim());
      refresh();
    });

    document.addEventListener("visibilitychange", () => scheduleStatus(document.hidden ? 30000 : 0));
    scheduleStatus(0);
  </script>
</body>
</html>
"""


def resolve_bind_host(requested_host: str) -> str:
    """PIRU_ACCESS_TOKEN이 비어 있으면 LAN(0.0.0.0) 노출을 차단하고 127.0.0.1로 안전 폴백합니다."""
    host = (requested_host or "127.0.0.1").strip()
    if host not in ("127.0.0.1", "localhost", "::1") and not settings.PIRU_ACCESS_TOKEN:
        print("[PiruController Security] PIRU_ACCESS_TOKEN 미설정 -> 안전을 위해 127.0.0.1 전용으로 바인딩합니다.", flush=True)
        return "127.0.0.1"
    return host


def main() -> int:
    parser = argparse.ArgumentParser(description="Piru 초경량 마스터 전원 컨트롤러")
    default_host = "0.0.0.0" if settings.PIRU_ACCESS_TOKEN else "127.0.0.1"
    parser.add_argument("--host", default=default_host)
    parser.add_argument("--port", type=int, default=CONTROLLER_PORT)
    args = parser.parse_args()
    bind_host = resolve_bind_host(args.host)

    if _port_open(args.port):
        print(f"[PiruController] 이미 포트 {args.port}에서 실행 중입니다.")
        return 0

    threading.Thread(target=_pid_refresh_loop, name="piru-ctrl-pids", daemon=True).start()
    server = ThreadingHTTPServer((bind_host, args.port), PiruControllerHandler)
    print(f"[PiruController] 초경량 피루 전원 컨트롤러 시작 (http://{bind_host}:{args.port})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
