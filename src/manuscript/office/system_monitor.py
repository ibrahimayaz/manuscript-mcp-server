"""Lightweight sampler for system resources (CPU, RAM, GPU/VRAM); the office's live panel reads it.

No extra dependency: uses psutil if installed, otherwise ctypes on Windows (GetSystemTimes,
GlobalMemoryStatusEx) and /proc on Linux. GPU data comes from nvidia-smi; without it the GPU list stays empty.
Sampling runs on a background thread; an HTTP request only takes the latest snapshot.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections import deque

try:
    import psutil  # type: ignore
except ImportError:  # optional
    psutil = None

HISTORY = 60  # samples kept for the sparklines


# ───────────────────────────── CPU ─────────────────────────────

def _cpu_times() -> tuple[float, float] | None:
    """Cumulative (idle, total) times; None on unsupported systems."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        val = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime  # noqa: E731
        return float(val(idle)), float(val(kernel) + val(user))  # kernel time includes idle time
    try:
        with open("/proc/stat") as f:
            nums = [float(x) for x in f.readline().split()[1:]]
    except OSError:
        return None
    return nums[3] + (nums[4] if len(nums) > 4 else 0.0), sum(nums[:8])


class CpuSampler:
    """CPU utilisation (%) since the previous call."""

    def __init__(self) -> None:
        self.last = None if psutil else _cpu_times()
        if psutil:
            psutil.cpu_percent(None)  # first call sets the reference point

    def percent(self) -> float | None:
        if psutil:
            return float(psutil.cpu_percent(None))
        cur = _cpu_times()
        if cur is None or self.last is None:
            self.last = cur
            return None
        d_idle, d_total = cur[0] - self.last[0], cur[1] - self.last[1]
        self.last = cur
        return round(max(0.0, min(100.0, 100.0 * (1 - d_idle / d_total))), 1) if d_total > 0 else None


# ───────────────────────────── RAM ─────────────────────────────

def read_ram() -> tuple[int, int] | None:
    """(used, total) bytes; None if unknown."""
    if psutil:
        m = psutil.virtual_memory()
        return int(m.total - m.available), int(m.total)
    if sys.platform == "win32":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        return int(st.ullTotalPhys - st.ullAvailPhys), int(st.ullTotalPhys)
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        return info["MemTotal"] - info["MemAvailable"], info["MemTotal"]
    except (OSError, KeyError, ValueError):
        return None


# ───────────────────────────── GPU ─────────────────────────────

def parse_nvidia_smi(text: str) -> list[dict]:
    """Parses `index,name,utilization.gpu,memory.used,memory.total,temperature.gpu` CSV output."""
    def num(v: str) -> float | None:
        try:
            return float(v)
        except ValueError:  # e.g. "[N/A]"
            return None

    gpus = []
    for line in text.strip().splitlines():
        x = [p.strip() for p in line.split(",")]
        if len(x) < 6 or not x[0].isdigit():
            continue
        gpus.append({"index": int(x[0]), "name": ", ".join(x[1:-4]), "util": num(x[-4]),
                     "mem_used": num(x[-3]), "mem_total": num(x[-2]), "temp": num(x[-1])})  # memory in MiB
    return gpus


def read_gpus() -> list[dict] | None:
    """Current GPU state; None if nvidia-smi is missing (then it is not tried again)."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,"
                            "temperature.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True,
                           timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None
    except subprocess.TimeoutExpired:
        return []
    return parse_nvidia_smi(r.stdout) if r.returncode == 0 else []


# ───────────────────────────── sampler ─────────────────────────────

class SystemMonitor:
    """Samples every `interval` seconds in the background; `snapshot()` returns the latest state and a short
    history."""

    def __init__(self, interval: float = 2.0):
        self.interval = interval
        self.lock = threading.Lock()
        self.cpu = CpuSampler()
        self.has_gpu = True
        self.data: dict = {"cpu": None, "cores": os.cpu_count(), "ram": None, "gpus": [], "ts": 0.0}
        self.history: dict[str, deque] = {"cpu": deque(maxlen=HISTORY), "ram": deque(maxlen=HISTORY)}
        self._stop = threading.Event()

    def _series(self, key: str) -> deque:
        return self.history.setdefault(key, deque(maxlen=HISTORY))

    def sample(self) -> None:
        cpu = self.cpu.percent()
        mem = read_ram()
        gpus = read_gpus() if self.has_gpu else None
        if gpus is None:
            self.has_gpu = False
            gpus = []
        with self.lock:
            self.data = {"cpu": cpu, "cores": os.cpu_count(),
                         "ram": {"used": mem[0], "total": mem[1]} if mem else None, "gpus": gpus, "ts": time.time()}
            self.history["cpu"].append(cpu)
            self.history["ram"].append(round(100 * mem[0] / mem[1], 1) if mem and mem[1] else None)
            for g in gpus:
                self._series(f"gpu{g['index']}").append(g["util"])
                total = g["mem_total"]
                self._series(f"vram{g['index']}").append(
                    round(100 * g["mem_used"] / total, 1) if total and g["mem_used"] is not None else None)

    def snapshot(self) -> dict:
        with self.lock:
            return {**self.data, "history": {k: list(v) for k, v in self.history.items()}}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:  # a monitoring error must not bring the server down
                pass
            self._stop.wait(self.interval)

    def start(self) -> SystemMonitor:
        threading.Thread(target=self._loop, name="system-monitor", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
