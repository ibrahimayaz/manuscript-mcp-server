"""Device choice on a shared machine: the user picks GPUs / CPU workers before long runs.

Stored in meta: app_gpu ("0,3" or "cpu"), app_gpu_workers (parallel workers per GPU), app_cpu_workers,
app_cpu_threads, app_devices_chosen. Scripts receive them as MANUSCRIPT_GPU(S) / MANUSCRIPT_GPU_WORKERS /
MANUSCRIPT_CPU_WORKERS / MANUSCRIPT_CPU_THREADS (paper_style.workers).
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable

from manuscript.storage.database import Database

CPU = "cpu"
_YES = ("", "y", "yes")


def gpu_count() -> int | None:
    """Number of GPUs via nvidia-smi; None without a driver/tool (validation is skipped)."""
    try:
        r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return sum(line.startswith("GPU ") for line in r.stdout.splitlines()) if r.returncode == 0 else None


def gpu_usage() -> str:
    """Current GPU load, shown before the choice on a shared machine (empty without nvidia-smi)."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used,memory.total",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    rows = [x.split(", ") for x in r.stdout.strip().splitlines()] if r.returncode == 0 else []
    return "; ".join(f"GPU{x[0]}: {x[1]}%, {int(x[2]) / 1024:.1f}/{int(x[3]) / 1024:.0f} GB"
                     for x in rows if len(x) == 4 and all(v.strip().isdigit() for v in x))


def cpu_load() -> str:
    """Current CPU load (Windows: CIM; elsewhere the load average; empty if unavailable)."""
    try:
        if sys.platform == "win32":
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "(Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average"],
                               capture_output=True, text=True, timeout=30)
            return f"{r.stdout.strip()}%" if r.stdout.strip() else ""
        return f"load average {os.getloadavg()[0]:.1f}"
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return ""


def _check_gpu_ids(ids: list[str]) -> None:
    if not ids or not all(i.isdigit() for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("give comma-separated GPU numbers, e.g. 0,3")
    n = gpu_count()
    bad = [i for i in ids if n is not None and int(i) >= n]
    if bad:  # exposing a non-existent GPU crashes torch on Windows
        raise ValueError(f"GPU {','.join(bad)} does not exist: this machine has {n} GPUs (0-{n - 1})")


@dataclass(frozen=True)
class DeviceSelection:
    gpu: str = "0"                 # "0,3" or "cpu"
    gpu_workers: int = 1
    cpu_workers: int = 0
    cpu_threads: int = 4
    chosen: bool = False

    @property
    def gpus(self) -> list[str]:
        return [] if self.gpu == CPU else self.gpu.split(",")

    def text(self) -> str:
        parts = [f"GPU {','.join(self.gpus)} x {self.gpu_workers} workers"] if self.gpus else []
        if self.cpu_workers or not self.gpus:
            parts.append(f"CPU x {max(1, self.cpu_workers)} workers ({self.cpu_threads} threads)")
        return " + ".join(parts) + ("" if self.chosen else " (not chosen by the user yet)")

    def env(self) -> dict[str, str]:
        """Environment for the script; it only sees the selected GPUs (inside: cuda:0, cuda:1, ...)."""
        env = {"MANUSCRIPT_GPU": self.gpu, "MANUSCRIPT_GPUS": ",".join(self.gpus),
               "MANUSCRIPT_GPU_WORKERS": str(self.gpu_workers), "MANUSCRIPT_CPU_WORKERS": str(self.cpu_workers),
               "MANUSCRIPT_CPU_THREADS": str(self.cpu_threads)}
        if self.gpu != CPU:  # 'cpu': GPUs are not hidden (hiding all crashes torch on Windows); scripts check MANUSCRIPT_GPU
            env["CUDA_VISIBLE_DEVICES"] = self.gpu
        return env


class DeviceManager:
    """Reads, validates and stores the user's device choice."""

    def __init__(self, db: Database):
        self.db = db

    def selection(self) -> DeviceSelection:
        g = self.db.get_meta
        return DeviceSelection(gpu=g("app_gpu") or "0", gpu_workers=int(g("app_gpu_workers") or 1),
                               cpu_workers=int(g("app_cpu_workers") or 0), cpu_threads=int(g("app_cpu_threads") or 4),
                               chosen=g("app_devices_chosen") == "1")

    def save(self, gpus: str | None = None, gpu_workers: int | None = None, cpu_workers: int | None = None,
             cpu_threads: int | None = None) -> str:
        """Store the choice; only the given fields change. Returns the summary."""
        meta: dict[str, str] = {}
        if gpus is not None:
            v = str(gpus).strip().lower().replace(" ", "")
            if v != CPU:
                try:
                    _check_gpu_ids(v.split(","))
                except ValueError as e:
                    raise ValueError(f"GPU list (e.g. 0 or 0,3) or 'cpu' expected: {gpus!r}: {e}") from e
            meta["app_gpu"] = v
        for key, val, lo in (("app_gpu_workers", gpu_workers, 1), ("app_cpu_workers", cpu_workers, 0),
                             ("app_cpu_threads", cpu_threads, 1)):
            if val is not None:
                if int(val) < lo:
                    raise ValueError(f"{key} must be at least {lo}")
                meta[key] = str(int(val))
        with self.db.transaction():
            for k, v in meta.items():
                self.db.set_meta(k, v)
            self.db.set_meta("app_devices_chosen", "1")
        return self.selection().text()

    def prompt(self, ask: Callable[[str], str] = input, out: Callable[[str], object] = print) -> str:
        """Ask the user before a long run: GPU / CPU / both, which GPUs, worker and core counts. An empty answer
        keeps the current value. Returns the summary of the stored choice."""
        d, cores = self.selection(), os.cpu_count() or 1
        out("\n-- Device choice (shared machine) --")
        out("GPU load: " + (gpu_usage() or "no GPU found"))
        out(f"CPU: {cores} logical cores, current load {cpu_load() or '?'}")
        out(f"Current choice: {d.text()}")

        def q(text, default, check):
            while True:
                v = ask(f"{text} [{default}]: ").strip() or str(default)
                try:
                    return check(v)
                except ValueError as e:
                    out(f"  ! {e}")

        def kind(v):
            v = v.lower()
            if v not in ("gpu", "cpu", "both"):
                raise ValueError("type gpu, cpu or both")
            return v

        def gpu_list(v):
            ids = v.replace(" ", "").split(",")
            _check_gpu_ids(ids)
            return ",".join(ids)

        def positive(v):
            if not v.isdigit() or int(v) < 1:
                raise ValueError("type an integer of 1 or more")
            return int(v)

        cur = "both" if d.gpus and d.cpu_workers else ("gpu" if d.gpus else "cpu")
        while True:
            k = q("Device type (gpu / cpu / both)", cur, kind)
            gpus, gw, cw, ct = CPU, d.gpu_workers, 0, d.cpu_threads
            if k in ("gpu", "both"):
                gpus = q("Which GPUs (comma-separated, e.g. 0,3)", ",".join(d.gpus) or "0", gpu_list)
                gw = q("Workers per GPU", d.gpu_workers, positive)
            if k in ("cpu", "both"):
                cw = q("CPU workers", d.cpu_workers or 4, positive)
                ct = q("Cores (threads) per worker", d.cpu_threads, positive)
                if cw * ct > cores:
                    out(f"  ! {cw} x {ct} = {cw * ct} > {cores} logical cores: the machine will be overloaded")
            summary = (f"GPU {gpus} x {gw} workers" if gpus != CPU else "") + \
                      (" + " if gpus != CPU and cw else "") + (f"CPU x {cw} workers x {ct} cores" if cw else "")
            if ask(f"Confirm: {summary}? [Y/n]: ").strip().lower() in _YES:
                return self.save(gpus=gpus, gpu_workers=gw, cpu_workers=cw, cpu_threads=ct)
            d = self.selection()
