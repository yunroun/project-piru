"""
tools/plugins/system_monitor_tool.py
[Track 1] PC 시스템 리소스 헬스 모니터 (CPU · RAM · GPU 온도/점유율 · 디스크 · 배터리 · 상위 프로세스)
- psutil(우선) + Win32 GlobalMemoryStatusEx / shutil.disk_usage / nvidia-smi 조합으로
  실시간 시스템 상태를 정확히 측정하고, 과열·메모리 과점유·디스크 부족 경고를 자동 판별합니다.
"""

import asyncio
import ctypes
import os
import shutil
import subprocess
from typing import Any, Dict, List, Optional

from tools.base import BaseTool


def _win32_memory_fallback() -> Dict[str, Any]:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
    total_gb = round(stat.ullTotalPhys / (1024 ** 3), 2)
    avail_gb = round(stat.ullAvailPhys / (1024 ** 3), 2)
    return {
        "percent": float(stat.dwMemoryLoad),
        "total_gb": total_gb,
        "used_gb": round(total_gb - avail_gb, 2),
        "available_gb": avail_gb,
    }


def _query_nvidia_gpu_sync() -> List[Dict[str, Any]]:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        gpus: List[Dict[str, Any]] = []
        for line in proc.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 5:
                gpus.append({
                    "name": parts[0],
                    "temp_c": int(float(parts[1])) if parts[1].replace(".", "", 1).isdigit() else None,
                    "util_percent": int(float(parts[2])) if parts[2].replace(".", "", 1).isdigit() else None,
                    "vram_used_mb": int(float(parts[3])) if parts[3].replace(".", "", 1).isdigit() else None,
                    "vram_total_mb": int(float(parts[4])) if parts[4].replace(".", "", 1).isdigit() else None,
                })
        return gpus
    except Exception:
        return []


def collect_top_processes_sync(sort_by: str = "memory", limit: int = 8) -> List[Dict[str, Any]]:
    """앱 이름별로 프로세스를 합산해 메모리(MB) 또는 CPU(%) 상위 앱을 반환합니다."""
    try:
        import psutil
    except ImportError:
        return []

    grouped: Dict[str, Dict[str, Any]] = {}
    for proc in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            info = proc.info
            name = (info.get("name") or "unknown").strip()
            mem_mb = (info["memory_info"].rss / (1024 ** 2)) if info.get("memory_info") else 0.0
            cpu_p = float(info.get("cpu_percent") or 0.0)
            entry = grouped.setdefault(name, {"name": name, "memory_mb": 0.0, "cpu_percent": 0.0, "count": 0})
            entry["memory_mb"] += mem_mb
            entry["cpu_percent"] += cpu_p
            entry["count"] += 1
        except Exception:
            continue

    key = "cpu_percent" if sort_by == "cpu" else "memory_mb"
    ranked = sorted(grouped.values(), key=lambda x: x[key], reverse=True)[:limit]
    return [
        {
            "name": r["name"],
            "memory_mb": round(r["memory_mb"], 1),
            "cpu_percent": round(r["cpu_percent"], 1),
            "process_count": r["count"],
        }
        for r in ranked
    ]


def collect_system_health_sync(include_processes: bool = True) -> Dict[str, Any]:
    """CPU, RAM, 디스크, GPU, 배터리 및 과열/과점유 경고 상태를 수집합니다."""
    cpu_info: Dict[str, Any] = {"percent": None, "cores_logical": os.cpu_count() or 0}
    ram_info: Dict[str, Any] = {}
    battery_info: Optional[Dict[str, Any]] = None

    try:
        import psutil
        cpu_info["percent"] = round(float(psutil.cpu_percent(interval=0.25)), 1)
        cpu_info["cores_physical"] = psutil.cpu_count(logical=False) or cpu_info["cores_logical"]
        vm = psutil.virtual_memory()
        ram_info = {
            "percent": round(float(vm.percent), 1),
            "total_gb": round(vm.total / (1024 ** 3), 2),
            "used_gb": round(vm.used / (1024 ** 3), 2),
            "available_gb": round(vm.available / (1024 ** 3), 2),
        }
        batt = psutil.sensors_battery()
        if batt is not None:
            battery_info = {
                "percent": round(float(batt.percent), 1),
                "plugged_in": bool(batt.power_plugged),
            }
    except ImportError:
        if os.name == "nt":
            ram_info = _win32_memory_fallback()

    # 디스크 상태 (C:\ 우선)
    disks: List[Dict[str, Any]] = []
    for drive in ("C:\\", "D:\\", "E:\\"):
        if os.path.exists(drive):
            try:
                du = shutil.disk_usage(drive)
                total_gb = round(du.total / (1024 ** 3), 1)
                free_gb = round(du.free / (1024 ** 3), 1)
                used_pct = round((du.used / du.total) * 100.0, 1) if du.total else 0.0
                disks.append({
                    "drive": drive,
                    "total_gb": total_gb,
                    "free_gb": free_gb,
                    "used_percent": used_pct,
                })
            except Exception:
                pass

    gpus = _query_nvidia_gpu_sync()
    warnings: List[str] = []

    if ram_info.get("percent", 0) >= 88.0:
        warnings.append(f"⚠️ 메모리(RAM) 점유율이 {ram_info['percent']}%로 매우 높습니다.")
    if cpu_info.get("percent") is not None and cpu_info["percent"] >= 90.0:
        warnings.append(f"⚠️ CPU 점유율이 {cpu_info['percent']}%로 과부하 상태입니다.")
    for g in gpus:
        if g.get("temp_c") is not None and g["temp_c"] >= 83:
            warnings.append(f"🔥 GPU({g['name']}) 온도가 {g['temp_c']}°C로 과열 주의 구간입니다.")
    for d in disks:
        if d["drive"] == "C:\\" and (d["free_gb"] <= 15.0 or d["used_percent"] >= 92.0):
            warnings.append(f"💾 C: 드라이브 여유 공간이 {d['free_gb']}GB({d['used_percent']}% 사용)로 부족합니다.")

    result: Dict[str, Any] = {
        "status": "success",
        "cpu": cpu_info,
        "ram": ram_info,
        "disks": disks,
        "gpus": gpus,
        "battery": battery_info,
        "warnings": warnings,
    }
    if include_processes:
        result["top_memory_apps"] = collect_top_processes_sync("memory", limit=6)
    return result


class SystemMonitorTool(BaseTool):
    @property
    def name(self) -> str:
        return "pc_health_monitor"

    @property
    def description(self) -> str:
        return (
            "PC/노트북 시스템 리소스 헬스 모니터 도구. "
            "CPU·RAM·GPU 온도/점유율·디스크 여유 공간·배터리·경고 상태를 종합 조회(overview)하거나, "
            "메모리/CPU를 가장 많이 먹는 상위 앱 목록(top_processes)을 조회합니다."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["overview", "top_processes"],
                    "description": "'overview'(전체 리소스·온도·용량 브리핑), 'top_processes'(메모리/CPU 상위 앱 조회)",
                },
                "sort_by": {
                    "type": "string",
                    "enum": ["memory", "cpu"],
                    "description": "action='top_processes'일 때 정렬 기준 (기본 'memory')",
                },
                "limit": {
                    "type": "integer",
                    "description": "상위 앱 반환 개수 (기본 8)",
                },
            },
            "required": [],
        }

    async def execute(self, **kwargs) -> Dict[str, Any]:
        action = str(kwargs.get("action") or "overview").strip().lower()
        if action == "top_processes":
            sort_by = str(kwargs.get("sort_by") or "memory").strip().lower()
            limit = max(1, min(int(kwargs.get("limit") or 8), 20))
            procs = await asyncio.to_thread(collect_top_processes_sync, sort_by, limit)
            return {"status": "success", "sort_by": sort_by, "processes": procs}

        return await asyncio.to_thread(collect_system_health_sync, True)
