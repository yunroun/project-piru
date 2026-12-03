"""
setup_autostart.py
피루(Piru) 중앙 허브 서버 & 스팟라이트 PC 부팅 시 백그라운드 자동 실행 등록/해제 유틸리티
사용법:
  python setup_autostart.py install    -> 윈도우 시작프로그램 등록 (무창 백그라운드 + 헬스체크 워치독)
  python setup_autostart.py uninstall  -> 시작프로그램 해제
  python setup_autostart.py status     -> 현재 등록 상태 확인
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STARTUP_DIR = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
VBS_FILE = STARTUP_DIR / "PiruCentralHub.vbs"


def get_pythonw_path() -> str:
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return str(pythonw) if pythonw.exists() else str(exe)


def install():
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    pythonw = get_pythonw_path()
    launcher = str(BASE_DIR / "piru_launcher.py")
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.CurrentDirectory = "{BASE_DIR}"\n'
        f'WshShell.Run """{pythonw}"" ""{launcher}"" --background", 0, False\n'
    )
    VBS_FILE.write_text(vbs_content, encoding="utf-8")
    print(f"✅ 윈도우 시작프로그램 등록 완료: {VBS_FILE}")
    print("   앞으로 PC 부팅 시 콘솔 창 없이 피루 중앙 허브 서버·스팟라이트·헬스체크 워치독이 자동 실행됩니다.")


def uninstall():
    if VBS_FILE.exists():
        VBS_FILE.unlink()
        print(f"🗑️ 윈도우 시작프로그램 해제 완료: {VBS_FILE}")
    else:
        print("ℹ️ 현재 등록된 피루 시작프로그램 항목이 없습니다.")


def status():
    if VBS_FILE.exists():
        print(f"✅ [활성] 자동 실행 등록됨: {VBS_FILE}")
    else:
        print("⬜ [비활성] 자동 실행 미등록 상태 (등록하려면 'python setup_autostart.py install' 실행)")


def main():
    cmd = (sys.argv[1].lower() if len(sys.argv) > 1 else "status").strip()
    if cmd == "install":
        install()
    elif cmd == "uninstall":
        uninstall()
    else:
        status()


if __name__ == "__main__":
    main()
