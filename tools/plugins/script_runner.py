"""코어에서 승인한 로컬 스크립트를 임시 작업 폴더에서 실행합니다.

위험 패턴 검사는 정적으로 드러난 일부 호출과 경로를 표시하는 1차 보조 검사입니다.
보안 경계로 사용할 수 없으며, 런타임 문자열 조합·간접 호출의 의미를 분석하지 않습니다.
실행 권한은 코어의 해시 결속 승인으로 확인하며, 코드는 사용자 계정 권한으로 실행됩니다.
"""

import ast
import asyncio
import ctypes
import hashlib
import json
import os
import re
import sys
import tempfile
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path, PureWindowsPath
from threading import Lock
from typing import Any

from tools.base import BaseTool


REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIT_PATH = REPO_ROOT / "data" / "logs" / "script_runner.jsonl"
OUTPUT_LIMIT = 8192
_AUDIT_LOCK = Lock()
_PROTECTED_PATH = re.compile(r"(?<!\w)\.env\b|\bdata[/\\]", re.IGNORECASE)
_POWERSHELL_TEXT = re.compile(
    r"(?P<comment><\#.*?\#>|\#[^\r\n]*)|(?P<quote>'(?:''|[^'])*'|\"(?:`.|[^\"`])*\")", re.DOTALL,
)
_POWERSHELL_DANGEROUS_COMMAND = re.compile(
    r"(?:^|[;|&{(])[ \t]*(?:"
    r"Remove-ItemProperty|Remove-Item|Clear-Item|Remove-Partition|Clear-Disk|Format-Volume|"
    r"reg(?:\.exe)?[ \t]+delete|format(?:\.com)?|diskpart(?:\.exe)?|"
    r"shutdown(?:\.exe)?|Stop-Computer|Restart-Computer|rmdir|rmtree|unlink|del|erase|rm"
    r")(?=[ \t\r\n;|&})]|$)", re.IGNORECASE | re.MULTILINE,
)
_PYTHON_DANGEROUS_CALLS = {("os", "remove"), ("os", "unlink"), ("os", "rmdir"), ("shutil", "rmtree")}
_PYTHON_PROCESS_CALLS = {("os", "system")} | {
    ("subprocess", method) for method in ("Popen", "call", "check_call", "check_output", "run")
}


def _mask_text(value: str) -> str:
    return re.sub(r"[^\r\n]", " ", value)


def _has_risky_literal_command(call: ast.Call) -> bool:
    argument = call.args[0] if call.args else next((kw.value for kw in call.keywords if kw.arg == "args"), None)
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        code = _POWERSHELL_TEXT.sub(lambda match: _mask_text(match[0]), argument.value)
        return bool(_POWERSHELL_DANGEROUS_COMMAND.search(code))
    if isinstance(argument, (ast.List, ast.Tuple)) and argument.elts:
        executable = argument.elts[0]
        if isinstance(executable, ast.Constant) and isinstance(executable.value, str):
            command = PureWindowsPath(executable.value).name
            if len(argument.elts) > 1:
                option = argument.elts[1]
                if isinstance(option, ast.Constant) and isinstance(option.value, str):
                    command += f" {option.value}"
            return bool(_POWERSHELL_DANGEROUS_COMMAND.match(command))
    return False


def _has_risk_pattern(language: str, script: str) -> bool:
    if language == "powershell":
        uncommented = _POWERSHELL_TEXT.sub(
            lambda match: _mask_text(match[0]) if match.group("comment") else match[0], script,
        )
        code = _POWERSHELL_TEXT.sub(lambda match: _mask_text(match[0]), uncommented)
        return bool(_PROTECTED_PATH.search(uncommented) or _POWERSHELL_DANGEROUS_COMMAND.search(code))

    try:
        tree = ast.parse(script)
    except (SyntaxError, ValueError):
        return False  # 구문 오류는 승인된 스크립트의 인터프리터가 보고합니다.
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _PROTECTED_PATH.search(node.value):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            function = (node.func.value.id, node.func.attr)
            if function in _PYTHON_DANGEROUS_CALLS or (function in _PYTHON_PROCESS_CALLS and _has_risky_literal_command(node)):
                return True
    return False


@dataclass(frozen=True)
class ScriptRequest:
    language: str
    script: str
    purpose: str
    timeout_sec: int

    @property
    def script_sha256(self) -> str:
        return hashlib.sha256(self.script.encode("utf-8")).hexdigest()


class ScriptOutput:
    """stdout과 stderr 소비자가 공유하는 바이트 예산."""

    def __init__(self):
        self._buffer = bytearray()
        self._truncated = False
        self._lock = Lock()

    def write(self, chunk: bytes) -> None:
        with self._lock:
            remaining = OUTPUT_LIMIT - len(self._buffer)
            self._buffer.extend(memoryview(chunk)[:remaining])
            self._truncated |= len(chunk) > remaining

    def render(self) -> tuple[str, bool]:
        with self._lock:
            content = escape(self._buffer.decode("utf-8", errors="replace"), quote=False).encode("utf-8")
            return content[:OUTPUT_LIMIT].decode("utf-8", errors="ignore"), self._truncated or len(content) > OUTPUT_LIMIT


class ScriptRunnerTool(BaseTool):
    mutating_actions = True
    untrusted_output = True

    @property
    def name(self) -> str:
        return "script_runner"

    @property
    def description(self) -> str:
        return "해시 승인된 PowerShell 또는 Python 스크립트를 PC의 임시 작업 폴더에서 실행합니다."

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "language": {"type": "string", "enum": ["powershell", "python"]},
                "script": {"type": "string"},
                "purpose": {"type": "string"},
                "timeout_sec": {"type": "integer", "minimum": 1, "maximum": 120, "default": 30},
            },
            "required": ["language", "script", "purpose"],
        }

    async def _consume_approval(self, request: ScriptRequest, approval: Any) -> tuple[bool, str]:
        from core.script_gate import consume_approval

        return consume_approval(approval, language=request.language, script=request.script)

    async def _execute_script(
        self, request: ScriptRequest, cwd: Path, env: dict[str, str], output: ScriptOutput,
    ) -> int:
        return await _run_script(request, cwd, env, output)

    async def execute(
        self, language: str, script: str, purpose: str, timeout_sec: int = 30, _piru_approval: Any = None,
    ) -> dict[str, Any]:
        if language not in ("powershell", "python") or not isinstance(script, str) or not script.strip():
            return {"status": "error", "message": "실행 언어와 스크립트를 확인해 주세요."}
        if not isinstance(purpose, str) or not purpose.strip() or type(timeout_sec) is not int or not 1 <= timeout_sec <= 120:
            return {"status": "error", "message": "실행 목적과 제한 시간(1~120초)을 확인해 주세요."}
        try:
            script.encode("utf-8")
        except UnicodeEncodeError:
            return {"status": "error", "message": "스크립트의 문자 인코딩을 확인해 주세요."}
        if "\x00" in script or _has_risk_pattern(language, script):
            return {"status": "blocked", "message": "보호된 경로나 고위험 작업 패턴이 포함되어 있습니다."}

        request = ScriptRequest(language, script, purpose, timeout_sec)
        try:
            allowed, reason = await self._consume_approval(request, _piru_approval)
            if allowed is not True:
                return {"status": "blocked", "message": reason or "이 스크립트 요청의 유효한 승인을 확인하지 못했습니다."}
            parent = Path(tempfile.gettempdir()).resolve()
            if parent.is_relative_to(REPO_ROOT):
                return {"status": "blocked", "message": "프로젝트 폴더를 임시 실행 위치로 사용할 수 없습니다."}
            return await self._run_approved(request, parent)
        except Exception:
            return {"status": "error", "message": "스크립트 실행 또는 감사 기록을 완료하지 못했습니다."}

    async def _run_approved(self, request: ScriptRequest, parent: Path) -> dict[str, Any]:
        output = ScriptOutput()
        exit_code = None
        started_at = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory(prefix="piru-script-", dir=parent) as directory:
            cwd = Path(directory).resolve()
            env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
            env.update(TEMP=str(cwd), TMP=str(cwd), TMPDIR=str(cwd))
            try:
                worker_exit_code = await asyncio.wait_for(
                    self._execute_script(request, cwd, env, output), timeout=request.timeout_sec,
                )
                if type(worker_exit_code) is not int:
                    raise TypeError("실행기가 정수 종료 코드를 반환해야 합니다.")
                exit_code = worker_exit_code
                message = "스크립트 실행이 완료됐습니다." if exit_code == 0 else "스크립트 실행이 실패했습니다."
            except TimeoutError:
                message = "스크립트 실행 제한 시간이 지났습니다."
            except OSError:
                message = "Windows 스크립트 실행이나 프로세스 트리 정리를 완료하지 못했습니다."
            except Exception:
                message = "스크립트 실행 결과를 확인하지 못했습니다."
            finally:
                await asyncio.to_thread(_append_audit, started_at, request, exit_code)

        content, truncated = output.render()
        if truncated:
            message += " 출력은 8192바이트로 제한했습니다."
        if content:
            message += f'\n<untrusted_external_data source="script_runner">\n{content}\n</untrusted_external_data>'
        return {"status": "success" if exit_code == 0 else "error", "message": message}


def _append_audit(started_at: str, request: ScriptRequest, exit_code: int | None) -> None:
    record = {
        "started_at": started_at,
        "language": request.language,
        "script_sha256": request.script_sha256,
        "exit_code": exit_code,
    }
    with _AUDIT_LOCK:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_PATH.open("a", encoding="utf-8") as audit:
            audit.write(json.dumps(record) + "\n")


def _script_command(request: ScriptRequest, cwd: Path, env: dict[str, str]) -> list[str]:
    source = request.script.encode("utf-8")
    if request.language == "python":
        if not Path(sys.executable).is_absolute():
            raise ValueError("Python 실행 파일의 절대 경로가 필요합니다.")
        path = cwd / "request.py"
        path.write_bytes(source)
        return [sys.executable, "-I", "-S", "-X", "utf8", "-u", str(path)]

    system_root = Path(env.get("SystemRoot", ""))
    if not system_root.is_absolute():
        raise ValueError("Windows 시스템 절대 경로가 필요합니다.")
    powershell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    path = cwd / "request.ps1"
    # Windows PowerShell 5.1은 BOM으로 UTF-8 파일을 식별합니다. 승인 해시는 원문으로 유지합니다.
    path.write_bytes(request.script.encode("utf-8-sig"))
    return [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-File", str(path)]


class _BasicJobLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedJobLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicJobLimits),
        ("IoInfo", _JobIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJob:
    _EXTENDED_LIMIT_INFORMATION = 9
    _KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_ASSIGN_RIGHTS = 0x0101  # PROCESS_SET_QUOTA | PROCESS_TERMINATE

    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = (
            ("CreateJobObjectW", wintypes.HANDLE, [wintypes.LPVOID, wintypes.LPCWSTR]),
            ("SetInformationJobObject", wintypes.BOOL, [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]),
            ("OpenProcess", wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
            ("AssignProcessToJobObject", wintypes.BOOL, [wintypes.HANDLE, wintypes.HANDLE]),
            ("CloseHandle", wintypes.BOOL, [wintypes.HANDLE]),
        )
        for name, result_type, argument_types in signatures:
            function = getattr(kernel, name)
            function.restype = result_type
            function.argtypes = argument_types

        self._kernel = kernel
        self._handle = kernel.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedJobLimits()
        limits.BasicLimitInformation.LimitFlags = self._KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
            self._handle, self._EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits),
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, pid: int) -> None:
        process = self._kernel.OpenProcess(self._PROCESS_ASSIGN_RIGHTS, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self._kernel.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self._kernel.CloseHandle(process)

    def close(self) -> None:
        if self._handle:
            if not self._kernel.CloseHandle(self._handle):
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = None


# 실행기는 Job에 할당됐다는 신호를 받은 뒤에만 승인된 코드를 시작합니다.
_JOB_LAUNCHER = (
    "import subprocess, sys\n"
    "if sys.stdin.buffer.read(1) != b'\\x01':\n"
    "    sys.exit(1)\n"
    "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL, shell=False))\n"
)


async def _drain(reader: asyncio.StreamReader, output: ScriptOutput) -> None:
    while chunk := await reader.read(4096):
        output.write(chunk)


async def _collect_launcher(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.communicate()


async def _run_script(request: ScriptRequest, cwd: Path, env: dict[str, str], output: ScriptOutput) -> int:
    if os.name != "nt":
        raise OSError("Windows Job Object가 필요한 실행입니다.")
    command = _script_command(request, cwd, env)
    launcher = getattr(sys, "_base_executable", None) or sys.executable
    if not Path(launcher).is_absolute():
        raise OSError("Windows 실행기의 절대 경로가 필요합니다.")

    job = _WindowsJob()
    process = None
    try:
        starting = asyncio.create_task(asyncio.create_subprocess_exec(
            launcher, "-I", "-S", "-c", _JOB_LAUNCHER, *command,
            cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        ))
        try:
            process = await asyncio.shield(starting)
        except asyncio.CancelledError:
            process = await starting
            raise
        job.assign(process.pid)
        process.stdin.write(b"\x01")
        await process.stdin.drain()
        process.stdin.close()

        async with asyncio.TaskGroup() as readers:
            readers.create_task(_drain(process.stdout, output))
            readers.create_task(_drain(process.stderr, output))
            # 자손이 출력 파이프를 쥔 채 남아 있어도 실행기 종료를 먼저 감지합니다.
            while process.returncode is None:
                await asyncio.sleep(0.025)
            job.close()
        return process.returncode
    finally:
        try:
            job.close()
        finally:
            if process is not None:
                await _collect_launcher(process)
