"""
core/tts_gpu_guard.py
피루(Piru) Qwen3-TTS GPU 자동 양보(Auto-Yield) & 자동 복구(Auto-Resume) 감시자
- 사용자가 게임이나 무거운 GPU 작업(DirectX/Vulkan 게임, 영상 편집, 3D 렌더링, 로컬 AI 등)을 시작하면
  앱 이름을 몰라도 실시간 GPU VRAM/프로세스 상태를 감지해 Qwen3-TTS 서버를 즉시 자동 종료(VRAM ~3.5GB 반환).
- 무거운 작업이 끝나고 일정 시간(기본 20초) 동안 GPU 여유가 유지되면 Qwen3-TTS 서버를 자동으로 재기동합니다.
- 사용자가 수동으로 `--stop` 해둔 경우에는 자동 재기동하지 않고 사용자 의사를 존중합니다.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from core.config import BASE_DIR

REF_DIR = BASE_DIR / "data" / "voice_ref"
QWEN3_PID_FILE = REF_DIR / "qwen3tts.pid"  # tools/voice_clone_manager.py QWEN3_PID_FILE 와 같은 파일
MANUAL_STOP_FLAG = REF_DIR / "qwen3_manual_stop.flag"

# 흔한 게임/무거운 GPU 앱 기본 목록 (이름을 몰라도 아래 VRAM 감지가 모든 게임·3D 앱을 자동 포착함)
DEFAULT_HEAVY_APPS: Set[str] = {
    "ts4_x64.exe",
    "ts4.exe",
    "photoshop.exe",
    "afterfx.exe",
    "adobe premiere pro.exe",
    "blender.exe",
    "davinci resolve.exe",
    "resolve.exe",
    "unity.exe",
    "unrealeditor.exe",
    "obs64.exe",
    "ollama_llama_server.exe",
    "cyberpunk2077.exe",
    "eldenring.exe",
    "valorant-win64-shipping.exe",
    "league of legends.exe",
    "overwatch.exe",
    "genshinimpact.exe",
    "starrail.exe",
    "bg3.exe",
    "bg3_dx11.exe",
    "palworld-win64-shipping.exe",
    "r5apex.exe",
    "cs2.exe",
    "dota2.exe",
    "pubg.exe",
    "tslgame.exe",
}

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class GPUSnapshot:
    available: bool = False
    total_mb: int = 0
    used_mb: int = 0
    free_mb: int = 0
    util_pct: int = 0
    other_cuda_mb: int = 0
    other_cuda_apps: List[str] = field(default_factory=list)
    heavy_processes: List[str] = field(default_factory=list)


def _available_memory_mb() -> tuple[int, int] | None:
    if os.name != "nt":
        return None
    from tools.plugins.system_monitor_tool import _win32_memory_fallback

    memory = _win32_memory_fallback()
    total = round(memory["total_gb"] * 1024)
    return (total, round(memory["available_gb"] * 1024)) if total else None


def _extra_heavy_apps_from_env() -> Set[str]:
    raw = os.getenv("PIRU_GPU_HEAVY_APPS", "").strip()
    if not raw:
        return set()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _read_qwen3_pid(pid_file: Path = QWEN3_PID_FILE) -> int:
    if not pid_file.is_file():
        return 0
    try:
        data = json.loads(pid_file.read_text(encoding="utf-8"))
        return int(data.get("pid") or 0)
    except Exception:
        return 0


def _process_tree(root_pid: int) -> Set[int]:
    """root_pid 와 그 하위 프로세스 PID 집합 (Windows). 가상환경 python.exe 는 실제 파이썬을 자식으로
    다시 실행하므로, PID 파일의 PID 만 보면 Qwen3 자신이 '외부 CUDA 앱'으로 잘못 잡힙니다."""
    pids = {root_pid} if root_pid > 0 else set()
    if root_pid <= 0 or os.name != "nt":
        return pids
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_wchar * 260)]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == wintypes.HANDLE(-1).value:
            return pids
        parents: Dict[int, int] = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                parents[entry.th32ProcessID] = entry.th32ParentProcessID
                ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
        changed = True
        while changed:
            changed = False
            for pid, parent in parents.items():
                if parent in pids and pid not in pids:
                    pids.add(pid)
                    changed = True
    except Exception:
        pass
    return pids


def sample_gpu_state(
    qwen_pid: int = 0,
    heavy_apps: Optional[Set[str]] = None,
) -> GPUSnapshot:
    """nvidia-smi + 실행 중 프로세스 목록으로 현재 GPU 부하 스냅샷을 수집합니다."""
    snap = GPUSnapshot()
    watch_apps = (heavy_apps if heavy_apps is not None else DEFAULT_HEAVY_APPS) | _extra_heavy_apps_from_env()

    # 1. GPU 전체 VRAM & 사용률 (DirectX / Vulkan 게임 + CUDA 모두 포함)
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.used,memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first_line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            if len(parts) >= 4:
                snap.available = True
                snap.total_mb = int(float(parts[0]))
                snap.used_mb = int(float(parts[1]))
                snap.free_mb = int(float(parts[2]))
                snap.util_pct = int(float(parts[3]))
    except Exception:
        return snap

    # 2. Qwen3 외 다른 CUDA 연산 프로세스 VRAM 합산
    try:
        cproc = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        qwen_pids = _process_tree(qwen_pid)
        if cproc.returncode == 0 and cproc.stdout.strip():
            for line in cproc.stdout.strip().splitlines():
                cols = [c.strip() for c in line.split(",")]
                if len(cols) < 3:
                    continue
                try:
                    pid = int(cols[0])
                    mem_mb = int(float(cols[2]))
                except ValueError:
                    continue
                if pid in qwen_pids:
                    continue
                pname = Path(cols[1]).name
                snap.other_cuda_mb += mem_mb
                if mem_mb >= 200:
                    snap.other_cuda_apps.append(f"{pname}({mem_mb}MB)")
    except Exception:
        pass

    # 3. 알려진 무거운 게임/편집기 프로세스 감지 (Windows tasklist)
    if os.name == "nt" and watch_apps:
        try:
            tproc = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
            if tproc.returncode == 0 and tproc.stdout:
                reader = csv.reader(io.StringIO(tproc.stdout))
                found: Set[str] = set()
                for row in reader:
                    if not row:
                        continue
                    exe = row[0].strip().lower()
                    if exe in watch_apps:
                        found.add(row[0].strip())
                snap.heavy_processes = sorted(found)
        except Exception:
            pass

    return snap


class TTSGPUGuard:
    """
    Qwen3-TTS 서버의 GPU 자동 양보 · 자동 복구 상태 머신.
    - 무거운 작업/게임 감지 시 Qwen3 서버를 일시 종료해 VRAM을 반환
    - GPU 여유가 resume_stable_sec(기본 20초) 지속되면 Qwen3 서버 자동 재기동
    """

    def __init__(
        self,
        *,
        check_interval_sec: float = 5.0,
        pause_free_mb: int = 1400,
        urgent_free_mb: int = 900,
        other_cuda_pause_mb: int = 600,
        resume_free_mb: int = 3800,
        resume_stable_sec: float = 20.0,
        manual_stop_flag: Path = MANUAL_STOP_FLAG,
        pid_file: Path = QWEN3_PID_FILE,
        sampler: Optional[Callable[[int], GPUSnapshot]] = None,
        is_online_fn: Optional[Callable[[], bool]] = None,
        start_fn: Optional[Callable[[], bool]] = None,
        stop_fn: Optional[Callable[[], bool]] = None,
        is_installed_fn: Optional[Callable[[], bool]] = None,
        memory_sampler: Callable[[], tuple[int, int] | None] = _available_memory_mb,
        is_busy_fn: Optional[Callable[[], bool]] = None,
    ):
        self.check_interval_sec = max(2.0, float(check_interval_sec))
        self.pause_free_mb = int(pause_free_mb)
        self.urgent_free_mb = int(urgent_free_mb)
        self.other_cuda_pause_mb = int(other_cuda_pause_mb)
        self.resume_free_mb = int(resume_free_mb)
        self.resume_stable_sec = float(resume_stable_sec)
        self.manual_stop_flag = Path(manual_stop_flag)
        self.pid_file = Path(pid_file)

        self._sampler = sampler
        self._is_online_fn = is_online_fn
        self._start_fn = start_fn
        self._stop_fn = stop_fn
        self._is_installed_fn = is_installed_fn
        self._memory_sampler = memory_sampler
        self._is_busy_fn = is_busy_fn

        self._task: Optional[asyncio.Task] = None
        self.auto_paused: bool = False
        self.paused_reason: str = ""
        self._busy_streak: int = 0
        self._free_since: Optional[float] = None
        self._last_action: str = "init"
        self._last_action_at: float = 0.0
        self._last_snap: Optional[GPUSnapshot] = None
        self._last_memory: tuple[int, int] | None = None
        self._startup_attempted: bool = False

    def _is_enabled_env(self) -> bool:
        guard_on = os.getenv("PIRU_TTS_GPU_GUARD", "true").strip().lower() not in ("0", "false", "no", "off")
        engine = os.getenv("PIRU_TTS_ENGINE", "auto").strip().lower()
        return guard_on and engine == "qwen3"

    def _default_is_installed(self) -> bool:
        try:
            from tools.voice_clone_manager import DEFAULT_QWEN3_DIR, REF_TXT, REF_WAV, _qwen3_python
            return _qwen3_python(DEFAULT_QWEN3_DIR) is not None and REF_WAV.is_file() and REF_TXT.is_file()
        except Exception:
            return False

    def _default_is_online(self) -> bool:
        try:
            from tools.voice_clone_manager import DEFAULT_QWEN3_URL, _is_port_open
            return _is_port_open(DEFAULT_QWEN3_URL)
        except Exception:
            return False

    def _default_start(self) -> bool:
        try:
            from tools.voice_clone_manager import (
                DEFAULT_QWEN3_DIR,
                DEFAULT_QWEN3_EQ_DB,
                DEFAULT_QWEN3_MODEL,
                DEFAULT_QWEN3_URL,
                cmd_qwen3_start,
            )
            rc = cmd_qwen3_start(DEFAULT_QWEN3_DIR, DEFAULT_QWEN3_URL, DEFAULT_QWEN3_MODEL, DEFAULT_QWEN3_EQ_DB)
            return rc == 0
        except Exception:
            return False

    def _default_stop(self) -> bool:
        try:
            from tools.voice_clone_manager import cmd_stop

            pid = _read_qwen3_pid(self.pid_file)
            if not pid or os.name != "nt":
                return False
            script = str(BASE_DIR / "voice" / "qwen_tts_server.py")
            probe = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                capture_output=True, timeout=3, creationflags=_CREATE_NO_WINDOW,
            )
            command = probe.stdout.decode("utf-8", errors="replace")
            if probe.returncode or not re.search(r'(?:^|[\s"])' + re.escape(script) + r'(?:$|[\s"])', command, re.IGNORECASE):
                return False
            return cmd_stop(self.pid_file, "Qwen3-TTS") == 0
        except Exception:
            return False

    def _is_synthesizing(self) -> bool:
        if self._is_busy_fn is not None:
            return self._is_busy_fn()
        if self._is_online_fn is not None:
            return False
        from tools.voice_clone_manager import DEFAULT_QWEN3_URL

        if urlsplit(DEFAULT_QWEN3_URL).hostname not in ("localhost", "127.0.0.1", "::1"):
            return True
        try:
            opener = build_opener(ProxyHandler({}))
            with opener.open(DEFAULT_QWEN3_URL.rstrip("/") + "/health", timeout=0.5) as response:
                return json.load(response).get("busy") is not False
        except (OSError, ValueError):
            return True

    def _is_installed(self) -> bool:
        return self._is_installed_fn() if self._is_installed_fn else self._default_is_installed()

    def _is_online(self) -> bool:
        return self._is_online_fn() if self._is_online_fn else self._default_is_online()

    def _do_start(self) -> bool:
        return self._start_fn() if self._start_fn else self._default_start()

    def _do_stop(self) -> bool:
        return self._stop_fn() if self._stop_fn else self._default_stop()

    def _take_snapshot(self) -> GPUSnapshot:
        pid = _read_qwen3_pid(self.pid_file)
        if self._sampler is not None:
            return self._sampler(pid)
        return sample_gpu_state(qwen_pid=pid)

    def _detect_heavy_reason(self, snap: GPUSnapshot) -> tuple[str, bool]:
        """(무거운 작업 사유, 즉시 중단 필요 여부)를 반환합니다."""
        if snap.heavy_processes:
            return f"무거운 앱 감지 ({', '.join(snap.heavy_processes[:3])})", True
        if snap.other_cuda_mb >= self.other_cuda_pause_mb:
            apps = ", ".join(snap.other_cuda_apps[:2]) or "외부 CUDA 앱"
            return f"외부 GPU 연산 감지 ({apps}, {snap.other_cuda_mb}MB)", True
        if snap.free_mb <= self.urgent_free_mb:
            return f"GPU 여유 VRAM 부족 ({snap.free_mb}MB 남음)", True
        if snap.free_mb <= self.pause_free_mb:
            return f"GPU 여유 VRAM 저하 ({snap.free_mb}MB 남음)", False
        return "", False

    def tick_once(self, now: Optional[float] = None) -> str:
        """단일 감시 주기를 평가하고 수행한 액션('none'|'auto_start'|'auto_pause'|'auto_resume'|'manual_stopped')을 반환합니다."""
        t = now if now is not None else time.monotonic()

        if self.manual_stop_flag.is_file():
            self.auto_paused = False
            self._free_since = None
            self._busy_streak = 0
            self._last_action = "manual_stopped"
            return "manual_stopped"

        if not self._is_installed():
            self._last_action = "not_installed"
            return "not_installed"

        self._last_memory = self._memory_sampler()
        total, free = self._last_memory or (0, 0)
        low_ram = bool(total and free < max(1536, total * .15))
        ram_ready = not total or free >= max(2800, total * .28)
        online = self._is_online()
        if low_ram:
            self._last_snap = None
            heavy_reason, urgent = f"시스템 메모리 부족 (여유 {free}MB)", free < 1024
        else:
            snap = self._take_snapshot()
            self._last_snap = snap
            if not snap.available:
                self._free_since = None
                self._last_action = "no_gpu"
                return "no_gpu"
            heavy_reason, urgent = self._detect_heavy_reason(snap)

        # Case 1: Qwen3 서버가 켜져 있을 때 -> 무거운 작업 감지 시 자동 양보
        if online:
            self._startup_attempted = True
            self._free_since = None
            if heavy_reason:
                self._busy_streak += 1
                if urgent or self._busy_streak >= 2:
                    if self._last_action == "stop_failed" and t - self._last_action_at < 30:
                        return "stop_failed"
                    if low_ram and self._is_synthesizing():
                        self._last_action = "waiting_for_speech"
                        return "waiting_for_speech"
                    if not self._do_stop():
                        self._last_action = "stop_failed"
                        self._last_action_at = t
                        return "stop_failed"
                    self.auto_paused = True
                    self.paused_reason = heavy_reason
                    self._busy_streak = 0
                    self._last_action = "auto_pause"
                    self._last_action_at = t
                    print(f"[TTSGPUGuard] {heavy_reason} -> Qwen3-TTS 자동 일시중지")
                    return "auto_pause"
                return "busy_watching"
            self._busy_streak = 0
            self.auto_paused = False
            self.paused_reason = ""
            return "running"

        # Case 2: Qwen3 서버가 꺼져 있을 때 -> 최초 자동 기동 또는 자동 양보 후 복구
        gpu_ready_for_qwen = (
            not heavy_reason
            and ram_ready
            and self._last_snap is not None
            and self._last_snap.free_mb >= self.resume_free_mb
            and self._last_snap.other_cuda_mb < 400
        )
        memory_reason = f"시스템 메모리 자동 복구 대기 (여유 {free}MB)"

        # 최초 기동 시 GPU가 이미 여유로우면 바로 시작
        if not self._startup_attempted:
            self._startup_attempted = True
            if gpu_ready_for_qwen:
                if self._do_start():
                    self.auto_paused = False
                    self.paused_reason = ""
                    self._last_action = "auto_start"
                    self._last_action_at = t
                    print("[TTSGPUGuard] RAM·VRAM 여유 확인 -> Qwen3-TTS 자동 기동")
                    return "auto_start"
            else:
                self.auto_paused = True
                self.paused_reason = heavy_reason or (memory_reason if not ram_ready else "GPU 여유 부족")
                self._last_action = "deferred_start"
                return "deferred_start"

        # 자동 양보 상태에서만 자동 복구 수행 (연속 resume_stable_sec 이상 여유 유지 필요)
        if self.auto_paused:
            if gpu_ready_for_qwen:
                if self._free_since is None:
                    self._free_since = t
                if (t - self._free_since) >= self.resume_stable_sec:
                    if self._do_start():
                        self.auto_paused = False
                        self.paused_reason = ""
                        self._free_since = None
                        self._last_action = "auto_resume"
                        self._last_action_at = t
                        print("[TTSGPUGuard] RAM·VRAM 여유 안정화 -> Qwen3-TTS 자동 재기동")
                        return "auto_resume"
                return "waiting_resume"
            else:
                self._free_since = None
                if heavy_reason:
                    self.paused_reason = heavy_reason
                elif not ram_ready:
                    self.paused_reason = memory_reason
                return "paused_busy"

        return "idle_offline"

    def start(self) -> None:
        if not self._is_enabled_env():
            return
        if self._task and not self._task.done():
            return

        async def _loop():
            # 서버 기동 직후 안정화를 위해 2초 대기 후 감시 시작
            await asyncio.sleep(2.0)
            while True:
                try:
                    await asyncio.to_thread(self.tick_once)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    print(f"[TTSGPUGuard Warning] {e}")
                await asyncio.sleep(self.check_interval_sec)

        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(_loop())
            print(f"[TTSGPUGuard] Qwen3-TTS GPU 자동 양보/복구 감시자 가동 시작 (주기: {self.check_interval_sec:.0f}초)")
        except RuntimeError:
            pass

    def get_status(self) -> Dict[str, Any]:
        snap = self._last_snap
        free_streak = round(time.monotonic() - self._free_since, 1) if self._free_since is not None else 0.0
        return {
            "enabled": self._is_enabled_env(),
            "running_loop": bool(self._task and not self._task.done()),
            "qwen3_online": self._is_online(),
            "auto_paused": self.auto_paused,
            "manual_stopped": self.manual_stop_flag.is_file(),
            "paused_reason": self.paused_reason,
            "last_action": self._last_action,
            "free_streak_sec": free_streak,
            "resume_stable_sec": self.resume_stable_sec,
            "memory": {"total_mb": self._last_memory[0], "available_mb": self._last_memory[1]} if self._last_memory else None,
            "gpu": {
                "available": snap.available,
                "total_mb": snap.total_mb,
                "used_mb": snap.used_mb,
                "free_mb": snap.free_mb,
                "util_pct": snap.util_pct,
                "other_cuda_mb": snap.other_cuda_mb,
                "heavy_processes": snap.heavy_processes,
            } if snap else None,
        }


# 중앙 싱글톤 인스턴스
tts_gpu_guard = TTSGPUGuard()
