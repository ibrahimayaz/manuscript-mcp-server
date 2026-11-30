"""Sistem kaynakları (CPU, RAM, GPU/VRAM) için hafif örnekleyici; 3D ofisteki canlı panel bunu okur.

Ek bağımlılık gerektirmez: psutil kuruluysa onu kullanır, yoksa Windows'ta ctypes (GetSystemTimes,
GlobalMemoryStatusEx), Linux'ta /proc okunur. GPU bilgisi nvidia-smi'den gelir; araç yoksa GPU listesi boş kalır.
Örnekleme arka plan iş parçacığında yapılır, HTTP isteği yalnızca son anlık görüntüyü alır.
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
except ImportError:  # isteğe bağlı
    psutil = None

HISTORY = 60  # mini grafik için saklanan örnek sayısı


# ───────────────────────────── CPU ─────────────────────────────

def _cpu_times() -> tuple[float, float] | None:
    """(boşta, toplam) birikimli süreler; desteklenmeyen sistemde None."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        val = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime  # noqa: E731
        return float(val(idle)), float(val(kernel) + val(user))  # kernel süresi boşta süreyi içerir
    try:
        with open("/proc/stat") as f:
            nums = [float(x) for x in f.readline().split()[1:]]
    except OSError:
        return None
    return nums[3] + (nums[4] if len(nums) > 4 else 0.0), sum(nums[:8])


class _Cpu:
    def __init__(self) -> None:
        self.last = None if psutil else _cpu_times()
        if psutil:
            psutil.cpu_percent(None)  # ilk çağrı referans noktası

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

def ram() -> tuple[int, int] | None:
    """(kullanılan, toplam) bayt; bilinmiyorsa None."""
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
    """`index,name,utilization.gpu,memory.used,memory.total,temperature.gpu` CSV çıktısını çözer."""
    def num(v: str) -> float | None:
        try:
            return float(v)
        except ValueError:  # "[N/A]" gibi
            return None

    gpus = []
    for line in text.strip().splitlines():
        x = [p.strip() for p in line.split(",")]
        if len(x) < 6 or not x[0].isdigit():
            continue
        gpus.append({"index": int(x[0]), "name": ", ".join(x[1:-4]), "util": num(x[-4]),
                     "mem_used": num(x[-3]), "mem_total": num(x[-2]), "temp": num(x[-1])})  # bellek MiB
    return gpus


def gpus() -> list[dict] | None:
    """Anlık GPU durumu; nvidia-smi yoksa None (bir daha denenmez)."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,"
                            "temperature.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True,
                           timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None
    except subprocess.TimeoutExpired:
        return []
    return parse_nvidia_smi(r.stdout) if r.returncode == 0 else []


# ───────────────────────────── örnekleyici ─────────────────────────────

class SysMonitor:
    """Arka planda `interval` saniyede bir örnekler; `snapshot()` son durumu ve kısa geçmişi verir."""

    def __init__(self, interval: float = 2.0):
        self.interval = interval
        self.lock = threading.Lock()
        self.cpu = _Cpu()
        self.has_gpu = True
        self.data: dict = {"cpu": None, "cores": os.cpu_count(), "ram": None, "gpus": [], "ts": 0.0}
        self.hist: dict[str, deque] = {"cpu": deque(maxlen=HISTORY), "ram": deque(maxlen=HISTORY)}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def sample(self) -> None:
        cpu = self.cpu.percent()
        mem = ram()
        g = gpus() if self.has_gpu else None
        if g is None:
            self.has_gpu = False
            g = []
        with self.lock:
            self.data = {"cpu": cpu, "cores": os.cpu_count(),
                         "ram": {"used": mem[0], "total": mem[1]} if mem else None, "gpus": g, "ts": time.time()}
            self.hist["cpu"].append(cpu)
            self.hist["ram"].append(round(100 * mem[0] / mem[1], 1) if mem and mem[1] else None)
            for d in g:
                self.hist.setdefault(f"gpu{d['index']}", deque(maxlen=HISTORY)).append(d["util"])
                mt = d["mem_total"]
                self.hist.setdefault(f"vram{d['index']}", deque(maxlen=HISTORY)).append(
                    round(100 * d["mem_used"] / mt, 1) if mt and d["mem_used"] is not None else None)

    def snapshot(self) -> dict:
        with self.lock:
            return {**self.data, "history": {k: list(v) for k, v in self.hist.items()}}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:  # izleme hatası sunucuyu düşürmesin
                pass
            self._stop.wait(self.interval)

    def start(self) -> "SysMonitor":
        self._thread = threading.Thread(target=self._loop, name="sysmon", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
