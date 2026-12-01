"""paper_style: journal-quality figure and table saving (imported by the code in app/).

    import paper_style as ps
    ps.set_seed(42)                                  # random / numpy / torch seeds
    ps.style("elsevier")                             # journal preset: font, line widths, colour cycle
    fig, ax = ps.figure(columns=1, aspect=0.75)      # single-column width (mm -> inch), height = width x aspect
    ax.plot(x, y, label="Model A")
    ps.save_figure(fig, "learning_curve", data={"epoch": x, "accuracy": y})
        -> $MANUSCRIPT_OUT/figures/learning_curve.png (600 dpi) + .pdf (vector, embedded fonts) + .csv (figure data)
    ps.save_table(rows, "comparison", decimals=3)    -> $MANUSCRIPT_OUT/tables/comparison.csv
    ps.write_output("statistics", "t = 4.21, p = 0.001")  -> $MANUSCRIPT_OUT/outputs/statistics.txt

Data (a prepare run: manuscript app run prepare_data.py --mode prepare):
    path = ps.download("https://.../dataset.zip", sha256="...")   -> data/dataset.zip (resumes a cut download)
    ps.extract(path)                                               -> data/dataset/ (skipped when already unpacked)

Surviving a shutdown (long pilots and main trainings):
    results = ps.run_jobs([(f"seed{s}", train_seed, (s,)) for s in seeds])   # finished jobs are not rerun
    state = ps.load_state("model")                   # inside a job: resume a long loop ...
    ps.save_state("model", {"epoch": e, "model": net.state_dict(), "opt": opt.state_dict()})  # ... every few epochs
  Saved work lives in $MANUSCRIPT_CHECKPOINT; the same code, data and arguments resume there after a shutdown
  (run `manuscript auto` again); changed code starts fresh. A job's saved states are removed when the job finishes.

Rules (the manuscript system relies on them):
  * Numbers and plots are produced ONLY from values computed during the run; numbers are never typed in by hand.
  * Outputs are written only under $MANUSCRIPT_OUT; the manuscript system publishes them to results/ after the run.
  * No generative image model draws data plots: plots are drawn with the deterministic matplotlib in this module.

This file is created by `manuscript app init`; edit it as you like (it is rewritten if deleted).
"""

from __future__ import annotations

import csv
import os
import pickle
import random
import re
import zlib
from pathlib import Path

# Okabe-Ito: 8 colour-blind-friendly colours, distinguishable in greyscale too (Nature Methods recommendation)
OKABE_ITO = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
LINESTYLES = ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1)), (0, (1, 1)), (0, (5, 3))]
MODES = ("smoke", "pilot", "main", "prepare")
LOCAL_OUTPUT_DIR = "local_output"

# Publishers' figure widths (mm): (single column, 1.5 columns, double column); font size (pt)
JOURNALS = {
    "elsevier": {"mm": (90, 140, 190), "pt": 8},
    "springer": {"mm": (84, 129, 174), "pt": 8},
    "ieee":     {"mm": (88.9, 136, 181), "pt": 8},
    "nature":   {"mm": (89, 136, 183), "pt": 7},
    "wiley":    {"mm": (80, 125, 168), "pt": 8},
    "mdpi":     {"mm": (85, 128, 170), "pt": 8},
    "tandf":    {"mm": (84, 129, 174), "pt": 8},
    "frontiers": {"mm": (85, 128, 180), "pt": 8},
    "acm":      {"mm": (84, 129, 178), "pt": 8},
}
_active = {"journal": os.environ.get("MANUSCRIPT_JOURNAL", "elsevier").lower()}
if _active["journal"] not in JOURNALS:
    _active["journal"] = "elsevier"


def _out() -> Path:
    d = os.environ.get("MANUSCRIPT_OUT")
    if not d:
        d = LOCAL_OUTPUT_DIR
        print(f"[paper_style] WARNING: MANUSCRIPT_OUT is not set (run outside the manuscript system). Outputs go to "
              f"./{LOCAL_OUTPUT_DIR}/ and will NOT be published to the results. For a recorded run: "
              "manuscript app run <script>")
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _name(name: str) -> str:
    name = Path(name).stem
    if not name or any(ch in name for ch in '\\/:*?"<>|'):
        raise ValueError(f"Invalid file name: {name!r}")
    return name


def mode() -> str:
    """Run mode: 'smoke' (smoke test), 'pilot', 'main' (main training) or 'prepare' (data download). Given by the
    system as $MANUSCRIPT_MODE."""
    m = os.environ.get("MANUSCRIPT_MODE", "smoke")
    return m if m in MODES else "smoke"


def config(smoke: dict, pilot: dict, main: dict) -> dict:
    """Configuration for the current mode. The same code runs end to end in all three modes; only the size changes:
        cfg = ps.config(smoke={"epochs": 1, "subset": 64, "seeds": [0]},
                        pilot={"epochs": 5, "subset": 2000, "seeds": [0, 1]},
                        main={"epochs": 100, "subset": None, "seeds": [0, 1, 2, 3, 4]})"""
    cfg = {"smoke": smoke, "pilot": pilot}.get(mode(), main)   # prepare: the data of the largest run
    print(f"[paper_style] mode={mode()} config={cfg}")
    return dict(cfg)


def device():
    """torch device: the system exposes only the GPUs the user chose (CUDA_VISIBLE_DEVICES), the first being cuda:0;
    cpu when there is no GPU or 'cpu' was chosen. Move models and tensors to it: model.to(ps.device())."""
    import torch
    cpu = os.environ.get("MANUSCRIPT_GPU") == "cpu"
    d = torch.device("cuda" if not cpu and torch.cuda.is_available() else "cpu")
    print(f"[paper_style] device={d} (GPU choice: {os.environ.get('MANUSCRIPT_GPU', '-')})")
    return d


def workers() -> list[str]:
    """Parallel worker slots chosen by the user: e.g. ['cuda:0', 'cuda:0', 'cuda:1', 'cuda:1', 'cpu', ...].
    cuda:k is the k-th visible GPU (only the chosen GPUs are visible). Without a choice: ['cpu'] or ['cuda:0']."""
    gpus = [g for g in os.environ.get("MANUSCRIPT_GPUS", "").split(",") if g.strip()]
    gw = int(os.environ.get("MANUSCRIPT_GPU_WORKERS", "1") or 1)
    cw = int(os.environ.get("MANUSCRIPT_CPU_WORKERS", "0") or 0)
    out = [f"cuda:{k}" for k in range(len(gpus)) for _ in range(gw)] + ["cpu"] * cw
    if out:
        return out
    try:
        return [str(device())]
    except ImportError:  # no torch: plain CPU work
        return ["cpu"]


def progress(n: int, total: int, label: str = "") -> None:
    """Write the overall progress to the log (the 3D office estimates the finish time from it). Report the progress
    of the whole run (e.g. finished jobs / all jobs), not of inner loops: ps.progress(i + 1, len(jobs), "seed x method")."""
    print(f"[progress] {n}/{total}" + (f" {label}" if label else ""), flush=True)


def prepare_worker(slot: str) -> None:
    """At the start of a parallel worker process: torch default device and thread limits (so a shared machine's CPU
    is not oversubscribed; scikit-learn/numpy OpenMP pools are limited too)."""
    n = int(os.environ.get("MANUSCRIPT_CPU_THREADS", "4") or 4) if slot == "cpu" else 2
    try:
        from threadpoolctl import threadpool_limits
        threadpool_limits(n)
    except ImportError:
        pass
    try:
        import torch
    except ImportError:
        return
    torch.set_num_threads(n)
    torch.set_default_device(slot)
    if slot.startswith("cuda"):
        torch.cuda.set_device(slot)


def set_seed(seed: int = 42) -> int:
    """Reproducibility: set the random, numpy and (if present) torch / tensorflow seeds."""
    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)
    try:
        import numpy as np
        np.random.seed(seed)
    except ImportError:
        pass
    try:
        import torch
        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.benchmark = False
    except ImportError:
        pass
    try:
        import tensorflow as tf
        tf.random.set_seed(seed)
    except ImportError:
        pass
    print(f"[paper_style] seed={seed}")
    return seed


def style(journal: str | None = None) -> None:
    """Configure matplotlib for a journal preset (font, line widths, colour/marker cycle, vector fonts)."""
    import matplotlib
    matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))
    import matplotlib.pyplot as plt
    from cycler import cycler

    journal = (journal or _active["journal"]).lower()
    if journal not in JOURNALS:
        raise ValueError(f"Unknown journal preset: {journal}. Options: {', '.join(JOURNALS)}")
    _active["journal"] = journal
    _active["applied"] = True
    pt = JOURNALS[journal]["pt"]
    plt.rcdefaults()
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"],
        "mathtext.fontset": "dejavusans",
        "font.size": pt, "axes.titlesize": pt + 1, "axes.labelsize": pt,
        "xtick.labelsize": pt - 1, "ytick.labelsize": pt - 1, "legend.fontsize": pt - 1,
        "axes.linewidth": 0.6, "lines.linewidth": 1.2, "lines.markersize": 3.5,
        "xtick.major.width": 0.6, "ytick.major.width": 0.6, "xtick.major.size": 3, "ytick.major.size": 3,
        "xtick.direction": "out", "ytick.direction": "out",
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": False, "grid.linewidth": 0.4, "grid.alpha": 0.4,
        "axes.prop_cycle": cycler(color=OKABE_ITO) + cycler(marker=MARKERS) + cycler(linestyle=LINESTYLES),
        "legend.frameon": False, "legend.handlelength": 1.8,
        "figure.dpi": 150, "savefig.dpi": 600, "savefig.bbox": "tight", "savefig.pad_inches": 0.02,
        "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none",  # text stays editable, fonts embedded
        "axes.unicode_minus": True,
    })


def figure(columns: float = 1, aspect: float = 0.75, nrows: int = 1, ncols: int = 1, **kw):
    """Figure at journal width. columns: 1 (single), 1.5, 2 (double). aspect: height / width."""
    import matplotlib.pyplot as plt
    if not _active.get("applied"):
        style()
    mm = JOURNALS[_active["journal"]]["mm"]
    w_mm = {1: mm[0], 1.5: mm[1], 2: mm[2]}.get(columns)
    if w_mm is None:
        raise ValueError("columns must be 1, 1.5 or 2")
    w = w_mm / 25.4
    kw.setdefault("constrained_layout", True)
    return plt.subplots(nrows, ncols, figsize=(w, w * aspect), **kw)


def panel_label(ax, letter: str, x: float = -0.18, y: float = 1.04) -> None:
    """(a), (b) ... label of a multi-panel figure."""
    ax.text(x, y, f"({letter})", transform=ax.transAxes, fontweight="bold", va="bottom", ha="left")


def _rows(data) -> list[list]:
    """DataFrame, {column: list} dict, list of dicts or list with a header row -> rows."""
    if data is None:
        return []
    if hasattr(data, "to_dict") and hasattr(data, "columns"):  # pandas DataFrame
        cols = [str(c) for c in data.columns]
        return [cols] + [list(r) for r in data.itertuples(index=False)]
    if isinstance(data, dict):
        cols = list(data)
        n = max(len(list(v)) for v in data.values())
        cols_v = [list(data[c]) for c in cols]
        return [cols] + [[cv[i] if i < len(cv) else "" for cv in cols_v] for i in range(n)]
    data = list(data)
    if data and isinstance(data[0], dict):
        cols = list(data[0])
        return [cols] + [[r.get(c, "") for c in cols] for r in data]
    return [list(r) for r in data]


def _cell(v, decimals: int | None):
    try:
        import numpy as np
        if isinstance(v, np.generic):
            v = v.item()
    except ImportError:
        pass
    if isinstance(v, float):
        return f"{v:.{decimals}f}" if decimals is not None else f"{v:.10g}"
    return v


def _csv(path: Path, data, decimals: int | None) -> Path:
    rows = _rows(data)
    if len(rows) < 2:
        raise ValueError("Empty table: a header row and at least one data row are required")
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        for i, r in enumerate(rows):
            w.writerow(r if i == 0 else [_cell(v, decimals) for v in r])
    return path


def save_figure(fig, name: str, data=None, pdf: bool = True, png: bool = True) -> list[Path]:
    """Save the figure under $MANUSCRIPT_OUT/figures/: <name>.png (600 dpi) + <name>.pdf (vector) [+ <name>.csv: the
    figure's data; the system links the figure to it and checks the numbers in the text against it]."""
    import matplotlib.pyplot as plt
    name = _name(name)
    d = _out() / "figures"
    d.mkdir(parents=True, exist_ok=True)
    out = []
    if png:
        fig.savefig(d / f"{name}.png", dpi=600)
        out.append(d / f"{name}.png")
    if pdf:
        fig.savefig(d / f"{name}.pdf")
        out.append(d / f"{name}.pdf")
    if data is not None:
        out.append(_csv(d / f"{name}.csv", data, None))
    plt.close(fig)
    print(f"[paper_style] figure: {', '.join(p.name for p in out)}")
    return out


def save_table(data, name: str, decimals: int | None = None) -> Path:
    """Save a results table as $MANUSCRIPT_OUT/tables/<name>.csv. decimals: digits of floats (the format shown in
    the paper; tables of <=30 rows and <=10 columns become manuscript tables directly)."""
    d = _out() / "tables"
    d.mkdir(parents=True, exist_ok=True)
    p = _csv(d / f"{_name(name)}.csv", data, decimals)
    print(f"[paper_style] table: {p.name}")
    return p


def write_output(name: str, text: str) -> Path:
    """Save a text output (test statistic, model summary, ...) as $MANUSCRIPT_OUT/outputs/<name>.txt."""
    d = _out() / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{_name(name)}.txt"
    p.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return p


# ───────────── Checkpoints: resume after a shutdown ─────────────

_job = {"key": ""}   # the job running in this process (save_state keeps its states apart)


def checkpoint_dir() -> Path:
    """Folder for saved work ($MANUSCRIPT_CHECKPOINT, given by the system per mode + code + data + arguments)."""
    d = Path(os.environ.get("MANUSCRIPT_CHECKPOINT") or Path(LOCAL_OUTPUT_DIR) / "checkpoints")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file_key(key: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(key))[:80]
    return f"{safe}-{zlib.crc32(str(key).encode()):08x}"   # distinct keys never share a file


def _atomic_write(path: Path, write) -> None:
    """Write to a temporary file, then rename: a shutdown mid-write never leaves a half file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        write(f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _state_path(key: str) -> Path:
    return checkpoint_dir() / "states" / _file_key(_job["key"] or "main") / f"{_file_key(key)}.pt"


def save_state(key: str, obj) -> None:
    """Save a loop's state (model/optimizer state_dicts, epoch, RNG states, partial results...) under key. Call it
    every few epochs/rounds; load_state(key) returns it after a shutdown. Torch tensors are saved with torch.save."""
    path = _state_path(key)
    try:
        import torch
        _atomic_write(path, lambda f: torch.save(obj, f))
    except ImportError:
        _atomic_write(path, lambda f: pickle.dump(obj, f, protocol=pickle.HIGHEST_PROTOCOL))


def load_state(key: str, default=None):
    """The last state saved under key (tensors on the CPU; load_state_dict moves them to the model's device), or
    default when there is none."""
    path = _state_path(key)
    if not path.is_file():
        return default
    try:
        import torch
        return torch.load(path, map_location="cpu", weights_only=False)
    except ImportError:
        with open(path, "rb") as f:
            return pickle.load(f)


def _result_path(key: str) -> Path:
    return checkpoint_dir() / "jobs" / f"{_file_key(key)}.pkl"


def _run_job(key: str, fn, args: tuple):
    """Run one job, save its result at once, then drop its intermediate states."""
    import shutil
    _job["key"] = key
    try:
        result = fn(*args)
        _atomic_write(_result_path(key), lambda f: pickle.dump(result, f, protocol=pickle.HIGHEST_PROTOCOL))
        shutil.rmtree(_state_path("x").parent, ignore_errors=True)
        return result
    finally:
        _job["key"] = ""


def _start_worker(slots, setup, setup_args) -> None:
    slot = slots.get()
    prepare_worker(slot)
    if setup is not None:
        setup(slot, *setup_args)


def run_jobs(jobs, setup=None, setup_args: tuple = ()) -> list:
    """Run independent jobs [(key, fn, args), ...] on the worker slots (ps.workers(), one process per slot) and
    return their results in job order. Each result is saved as soon as its job finishes: after a shutdown the
    finished jobs are loaded, not rerun. setup(slot, *setup_args) runs once in every worker (after prepare_worker),
    e.g. to move shared data in place. fn, setup and the results must be picklable (module-level functions)."""
    keys = [k for k, _, _ in jobs]
    if len(set(keys)) != len(keys):
        raise ValueError("run_jobs: job keys must be unique")
    results, todo = {}, []
    for key, fn, args in jobs:
        path = _result_path(key)
        if path.is_file():
            with open(path, "rb") as f:
                results[key] = pickle.load(f)
        else:
            todo.append((key, fn, tuple(args)))
    total, done = len(jobs), len(results)
    slots = workers()[:max(1, len(todo))]
    print(f"[paper_style] {total} jobs: {done} restored from the checkpoint, {len(todo)} to run on "
          f"{', '.join(slots)}", flush=True)
    if done:
        progress(done, total, "restored")
    if len(slots) <= 1 or len(todo) <= 1:
        prepare_worker(slots[0])
        if setup is not None:
            setup(slots[0], *setup_args)
        for key, fn, args in todo:
            results[key] = _run_job(key, fn, args)
            done += 1
            progress(done, total, key)
    else:
        import multiprocessing as mp
        from concurrent.futures import FIRST_EXCEPTION, ProcessPoolExecutor, wait
        ctx = mp.get_context("spawn")
        queue = ctx.Queue()
        for slot in slots:
            queue.put(slot)
        ex = ProcessPoolExecutor(len(slots), mp_context=ctx, initializer=_start_worker,
                                 initargs=(queue, setup, setup_args))
        try:
            futures = {ex.submit(_run_job, key, fn, args): key for key, fn, args in todo}
            pending = set(futures)
            while pending:
                finished, pending = wait(pending, return_when=FIRST_EXCEPTION)
                for fut in finished:
                    results[futures[fut]] = fut.result()  # a failed job stops the run at once (the rest is saved)
                    done += 1
                    progress(done, total, futures[fut])
        finally:
            ex.shutdown(wait=True, cancel_futures=True)
    return [results[k] for k in keys]


# ───────────── Data download (prepare runs) ─────────────

DATA_DIR = "data"
_CHUNK = 1 << 20


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(_CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def download(url: str, name: str | None = None, sha256: str | None = None, folder: str = DATA_DIR,
             timeout: float = 60) -> Path:
    """Download url into data/ (or folder) and return the path. Resumable: a cut download continues from its .part
    file (HTTP Range); a finished file is not downloaded again. sha256: the published checksum, verified at the
    end (a mismatch deletes the file and raises). Official public sources only."""
    import urllib.request
    dest = Path(folder) / (name or Path(url.split("?")[0]).name or "download")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and (sha256 is None or _sha256(dest) == sha256.lower()):
        print(f"[paper_style] already downloaded: {dest}")
        return dest
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    req = urllib.request.Request(url, headers={"User-Agent": "manuscript-paper-style/1.0",
                                               **({"Range": f"bytes={have}-"} if have else {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resumed = have and resp.status == 206
        if not resumed:
            have = 0  # the server ignored the range: start over
        total = resp.headers.get("Content-Length")
        total = int(total) + have if total else None
        print(f"[paper_style] download {url} -> {dest}" + (f" (resuming at {have} bytes)" if resumed else ""))
        with open(part, "ab" if resumed else "wb") as f:
            done, last = have, 0
            while block := resp.read(_CHUNK):
                f.write(block)
                done += len(block)
                if done - last >= 50 * _CHUNK:
                    last = done
                    print(f"[paper_style] {done / 1e6:.0f} MB" + (f" / {total / 1e6:.0f} MB" if total else ""),
                          flush=True)
    if sha256 and _sha256(part) != sha256.lower():
        part.unlink()
        raise ValueError(f"Checksum mismatch for {url}: the download is discarded")
    os.replace(part, dest)
    print(f"[paper_style] downloaded: {dest} ({dest.stat().st_size / 1e6:.1f} MB)")
    return dest


def extract(archive, folder: str | None = None) -> Path:
    """Unpack a .zip / .tar(.gz) into data/<archive name>/ (or folder); skipped when it was unpacked before."""
    import shutil
    archive = Path(archive)
    stem = archive.name
    for ext in (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".zip", ".tar"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    dest = Path(folder) if folder else archive.parent / stem
    marker = dest / ".extracted"
    if marker.is_file():
        print(f"[paper_style] already extracted: {dest}")
        return dest
    shutil.unpack_archive(str(archive), str(dest))
    marker.write_text(archive.name, encoding="utf-8")
    print(f"[paper_style] extracted: {archive} -> {dest}")
    return dest
