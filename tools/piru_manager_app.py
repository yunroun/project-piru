"""
tools/piru_manager_app.py
피루 매니저(Piru Manager) 노트북 전용 앱 런처 & 바탕화면 바로가기 설치기
- 일반 실행: 초경량 전원 컨트롤러(tools/piru_controller.py, :8089)가 꺼져 있으면 자동 기동 후
  주소창·탭 없는 전용 앱 창(Edge --app)으로 Piru Manager를 엽니다.
- --create-shortcut: 피루 아바타 아이콘(data/piru_manager.ico) 생성 + 바탕화면에 'Piru Manager.lnk' 바로가기 생성.
- --install-startup / --uninstall-startup: 로그인 시 초경량 컨트롤러(:8089) 자동 상주 등록/해제 (모바일 제어용).
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONTROLLER_PORT = int(os.getenv("PIRU_CONTROLLER_PORT", "8089"))
PROFILE_DIR = ROOT / "data" / "piru_manager_profile"
AVATAR_PNG = ROOT / "core" / "boot_shell_assets" / "avatar-portrait.png"
ICON_ICO = ROOT / "data" / "piru_manager.ico"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _windowless_python() -> str:
    exe = Path(sys.executable)
    if exe.name.casefold() == "python.exe":
        cand = exe.with_name("pythonw.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def _find_edge() -> Optional[Path]:
    for env_name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if base:
            cand = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if cand.is_file():
                return cand
    return None


def _port_open(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_controller_running(port: int = CONTROLLER_PORT) -> bool:
    if _port_open(port):
        return True
    subprocess.Popen(
        [_windowless_python(), str(ROOT / "tools" / "piru_controller.py"), "--port", str(port)],
        cwd=ROOT, creationflags=_CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(25):
        if _port_open(port):
            return True
        time.sleep(0.2)
    return False


def build_app_icon() -> Optional[Path]:
    """피루 아바타 PNG에서 정사각형 다중 해상도 Windows ICO를 생성합니다."""
    if not AVATAR_PNG.is_file():
        return None
    try:
        from PIL import Image
        ICON_ICO.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(AVATAR_PNG) as im:
            im = im.convert("RGBA")
            w, h = im.size
            side = min(w, h)
            left = (w - side) // 2
            top = max(0, int((h - side) * 0.18))  # 얼굴이 중앙에 오도록 살짝 위쪽 크롭
            cropped = im.crop((left, top, left + side, top + side))
            cropped.save(ICON_ICO, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32)])
        return ICON_ICO
    except Exception as e:
        print(f"[PiruManager] 아이콘 생성 건너뜀: {e}")
        return ICON_ICO if ICON_ICO.is_file() else None


def create_desktop_shortcut() -> Path:
    if os.name != "nt":
        raise OSError("Windows 전용 기능입니다.")
    ico = build_app_icon()
    pyw = _windowless_python()
    script = str(ROOT / "tools" / "piru_manager_app.py")
    icon_line = f"$s.IconLocation = '{str(ico)},0';" if ico and ico.is_file() else ""
    ps = (
        "$desktop = [Environment]::GetFolderPath('Desktop'); "
        "$lnk = Join-Path $desktop 'Piru Manager.lnk'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        "$s = $ws.CreateShortcut($lnk); "
        f"$s.TargetPath = '{pyw}'; "
        f"$s.Arguments = '\"{script}\"'; "
        f"$s.WorkingDirectory = '{str(ROOT)}'; "
        "$s.Description = '피루 마스터 전원 · 관리자 제어 앱'; "
        f"{icon_line} "
        "$s.Save(); "
        "Write-Output $lnk"
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True, timeout=10, check=True, creationflags=_CREATE_NO_WINDOW,
    )
    out = (res.stdout or b"").decode("utf-8", errors="ignore").strip()
    return Path(out)


def set_controller_startup(enable: bool) -> None:
    if os.name != "nt":
        raise OSError("Windows 전용 기능입니다.")
    import winreg
    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
        if enable:
            cmd = f'"{_windowless_python()}" "{ROOT / "tools" / "piru_controller.py"}"'
            winreg.SetValueEx(key, "PiruController", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, "PiruController")
            except FileNotFoundError:
                pass


def launch_desktop_app(port: int = CONTROLLER_PORT) -> int:
    if not ensure_controller_running(port):
        print("[PiruManager] 컨트롤러 서버 기동에 실패했습니다.")
        return 1
    url = f"http://127.0.0.1:{port}"
    edge = _find_edge()
    if edge:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                str(edge),
                f"--app={url}",
                "--window-size=1120,760",
                f"--user-data-dir={PROFILE_DIR}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-sync",
                "--no-service-autorun",
                "--disable-features=msImplicitSignin,msEdgeSyncConsent",
            ],
            cwd=ROOT, creationflags=_CREATE_NO_WINDOW,
        )
        return 0
    import webbrowser
    webbrowser.open(url)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Piru Manager 앱 런처")
    parser.add_argument("--create-shortcut", action="store_true", help="바탕화면에 Piru Manager 바로가기 생성")
    parser.add_argument("--install-startup", action="store_true", help="로그인 시 초경량 컨트롤러 자동 시작 등록")
    parser.add_argument("--uninstall-startup", action="store_true", help="로그인 자동 시작 해제")
    parser.add_argument("--port", type=int, default=CONTROLLER_PORT)
    args = parser.parse_args()

    if args.create_shortcut:
        lnk = create_desktop_shortcut()
        print(f"[PiruManager] 바탕화면 바로가기 생성 완료: {lnk}")
        return 0
    if args.install_startup:
        set_controller_startup(True)
        print("[PiruManager] 로그인 시 초경량 컨트롤러(:8089) 자동 시작 등록 완료")
        return 0
    if args.uninstall_startup:
        set_controller_startup(False)
        print("[PiruManager] 로그인 자동 시작 해제 완료")
        return 0
    return launch_desktop_app(port=args.port)


if __name__ == "__main__":
    raise SystemExit(main())
