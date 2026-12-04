"""현재 Windows 계정의 Piru Boot Shell을 직접 등록하거나 원복합니다."""

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

WINLOGON = r"Software\Microsoft\Windows NT\CurrentVersion\Winlogon"
POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\System"
ROOT = Path(__file__).resolve().parent


def shell_command() -> str:
    python = Path(sys.executable).absolute()
    windowless = python.with_name("pythonw.exe")
    if windowless.is_file():
        python = windowless
    return subprocess.list2cmdline([str(python), str(ROOT / "tools" / "boot_shell.py"), "--shell"])


def read_shell(registry, hive, path: str) -> tuple:
    try:
        with registry.OpenKey(hive, path, 0, registry.KEY_READ) as key:
            return registry.QueryValueEx(key, "Shell")
    except FileNotFoundError:
        return None, None


def configure(registry, operation: str) -> str:
    hive = registry.HKEY_CURRENT_USER
    current, kind = read_shell(registry, hive, WINLOGON)
    command = shell_command()
    owned = current == command and kind == registry.REG_SZ
    explorer = current is None or (
        isinstance(current, str)
        and current.strip().strip('"').casefold() == "explorer.exe"
        and kind in {registry.REG_SZ, registry.REG_EXPAND_SZ}
    )
    configured_policy = any(read_shell(registry, key, POLICY)[0] for key in (hive, registry.HKEY_LOCAL_MACHINE))
    if operation == "status":
        state = "피루 셸 등록됨" if owned else "Windows 기본 셸" if explorer else "다른 셸 값이 있습니다"
        return state + (" · 별도 셸 정책이 적용될 수 있습니다." if configured_policy else "")
    if operation == "install":
        if owned:
            return "이미 등록되어 있습니다."
        if not explorer or configured_policy:
            raise RuntimeError("기존 커스텀 셸 또는 정책이 설정되어 있어 등록을 중단했습니다.")
        target = command
    else:
        if explorer:
            return "Windows 기본 셸로 설정되어 있습니다."
        if not owned:
            raise RuntimeError("이 설치에서 등록한 값과 달라 현재 셸 설정을 보존했습니다.")
        target = "explorer.exe"
    with registry.CreateKeyEx(hive, WINLOGON, 0, registry.KEY_SET_VALUE) as key:
        registry.SetValueEx(key, "Shell", 0, registry.REG_SZ, target)
    if read_shell(registry, hive, WINLOGON) != (target, registry.REG_SZ):
        raise RuntimeError("기록한 셸 설정을 다시 확인할 수 없습니다.")
    return "설정했습니다. 다음 Windows 로그인부터 적용됩니다."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_mutually_exclusive_group(required=True)
    operations.add_argument("--install", action="store_const", const="install", dest="operation")
    operations.add_argument("--uninstall", action="store_const", const="uninstall", dest="operation")
    operations.add_argument("--status", action="store_const", const="status", dest="operation")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows 전용입니다.")
    import winreg

    try:
        if args.operation == "install":
            from tools.boot_shell import edge_path

            edge_path()
            missing = [name for name in ("dotenv", "fastapi", "uvicorn", "httpx", "google.genai")
                       if importlib.util.find_spec(name) is None]
            if missing:
                raise RuntimeError("피루의 Python 환경에서 requirements.txt를 먼저 설치해 주세요.")
        print(configure(winreg, args.operation))
        return 0
    except (OSError, RuntimeError, ModuleNotFoundError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
