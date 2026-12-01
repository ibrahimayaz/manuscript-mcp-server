"""App folder: the infrastructure of the AI ENGINEER role.

    app/                 the research's app code (model, training, simulation, analysis). At the project root, next
                         to results/; MANUSCRIPT_APP_DIR overrides it.
      TASK.md            what to build (written by the user or the planner; read by the engineer)
      DESIGN.md          method design (written by the engineer, reviewed before coding)
      paper_style.py     journal-quality figure/table saving (deterministic matplotlib, vector PDF + 600 dpi PNG)
      requirements.txt   dependencies (install_requirements -> app/.venv)
      data/              input data (never imported)
      .runs/<RUN-id>/    run logs and raw outputs (never imported)
      .runs/checkpoints/ finished work of interrupted runs ($MANUSCRIPT_CHECKPOINT; removed after a successful run)

CODE AND RESULTS ARE SEPARATE: code stays in app/; the manuscript only takes files PRODUCED by a recorded run into
results/ (see runner.py). The app code is also imported as a readable source for the Methods section (code and
text files only, [D:app/train.py]) but can never feed the results.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from manuscript.experiment.documents import (DESIGN_FILE, DESIGN_TEXT, README_FILE, README_TEXT, TASK_FILE,
                                             TASK_GOAL_HEADING, TASK_TEXT, markdown_sections)
from manuscript.results import CODE_EXT, TEXT_EXT, datasets_dir, file_sha, notebook_to_text, project_root
from manuscript.storage.database import Database

APP_FOLDER = "app"
DATA_DIR = "data"
RUNS_DIR = ".runs"
RUN_OUTPUT_DIR = "output"         # .runs/<RUN-id>/output = $MANUSCRIPT_OUT
RUN_LOG_NAME = "run.log"
CHECKPOINTS_DIR = "checkpoints"    # .runs/checkpoints/<mode>-<script>-<code sha>-<inputs>: survives a shutdown
STYLE_MODULE = "paper_style.py"
LOCAL_OUTPUT_DIR = "local_output"  # paper_style fallback when run outside the manuscript system
APP_SKIP_DIRS = {RUNS_DIR, ".venv", "venv", DATA_DIR, LOCAL_OUTPUT_DIR, "checkpoints", "wandb", "mlruns",
                 "lightning_logs", "outputs", ".git", "__pycache__", ".ipynb_checkpoints", "node_modules"}
INTERPRETERS = {".py": "python", ".r": "Rscript", ".jl": "julia"}
MAX_CODE_FILE_BYTES = 2 * 1024 * 1024
SHA_TEXT_EXT = {".json", ".yaml", ".yml", ".toml", ".cfg", ".ini"}  # config affects the run; .md/.txt do not
DEFAULT_REQUIREMENTS = "numpy\nmatplotlib\npandas\nscipy\n"
_TEMPLATE_DIR = Path(__file__).parent / "app_template"


class AppWorkspace:
    """The app folder of one manuscript: layout, code files, code fingerprint, Python environment."""

    def __init__(self, db: Database):
        self.db = db

    @property
    def root(self) -> Path:
        env = os.environ.get("MANUSCRIPT_APP_DIR")
        if env:
            return Path(env).expanduser().resolve()
        return project_root(self.db) / APP_FOLDER

    def ensure(self) -> Path:
        """Create the folder with its templates (existing files are never overwritten)."""
        d = self.root
        (d / DATA_DIR).mkdir(parents=True, exist_ok=True)
        if not (d / STYLE_MODULE).exists():
            shutil.copyfile(_TEMPLATE_DIR / STYLE_MODULE, d / STYLE_MODULE)
        for name, text in ((TASK_FILE, TASK_TEXT), (README_FILE, README_TEXT), (DESIGN_FILE, DESIGN_TEXT),
                           ("requirements.txt", DEFAULT_REQUIREMENTS)):
            if not (d / name).exists():
                (d / name).write_text(text, encoding="utf-8")
        gi = d / ".gitignore"
        if not gi.exists():
            gi.write_text(f"{RUNS_DIR}/\n.venv/\n{LOCAL_OUTPUT_DIR}/\n__pycache__/\n", encoding="utf-8")
        return d

    # ── files ──
    @staticmethod
    def is_skipped(rel: Path) -> bool:
        return any(part in APP_SKIP_DIRS or (part.startswith(".") and part not in (".", ".."))
                   for part in rel.parts[:-1])

    def code_files(self) -> list[Path]:
        """Code and text files of the app (no data, runs, environments or hidden files)."""
        d = self.root
        out = []
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            if self.is_skipped(p.relative_to(d)) or p.name.startswith("."):
                continue
            ext = p.suffix.lower()
            if (ext in CODE_EXT or ext in TEXT_EXT) and \
                    p.stat().st_size <= MAX_CODE_FILE_BYTES:
                out.append(p)
        return out

    def relative_code_files(self) -> list[str]:
        d = self.root
        return [p.relative_to(d).as_posix() for p in self.code_files()]

    def code_sha(self) -> str:
        """Content fingerprint of the app code (code + config + requirements.txt). Documents (TASK.md, DESIGN.md)
        are excluded: fixing the design note does not invalidate the smoke test and the pilot."""
        d = self.root
        h = hashlib.sha256()
        if d.is_dir():
            for p in self.code_files():
                ext = p.suffix.lower()
                if ext in CODE_EXT or ext in SHA_TEXT_EXT or p.name == "requirements.txt":
                    h.update(p.relative_to(d).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
        return h.hexdigest()[:12]

    def read_document(self, name: str) -> str:
        p = self.root / name
        return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""

    def task_goal(self) -> str:
        return markdown_sections(self.read_document(TASK_FILE)).get(TASK_GOAL_HEADING, "")

    def resolve_script(self, script: str) -> Path:
        """A runnable script inside the app folder (never a shell command)."""
        d = self.root.resolve()
        p = (d / script).resolve()
        if d not in p.parents:
            raise ValueError(f"The script must be inside the app folder ({d}): {script}")
        if not p.is_file():
            raise ValueError(f"No such script: {script} (give a path relative to app/)")
        if self.is_skipped(p.relative_to(d)):
            raise ValueError(f"Scripts in this folder cannot be run: {script}")
        if p.suffix.lower() not in INTERPRETERS:
            raise ValueError(f"Supported script types: {', '.join(INTERPRETERS)} (shell commands are not run)")
        return p

    def resolve_file(self, rel: str) -> Path:
        d = self.root.resolve()
        p = (d / rel).resolve()
        if d not in p.parents or not p.is_file():
            raise ValueError(f"File not found in the app folder: {rel}")
        return p

    # ── runs ──
    def run_dir(self, run_id: str) -> Path:
        return self.root / RUNS_DIR / run_id

    def run_output_dir(self, run_id: str) -> Path:
        return self.run_dir(run_id) / RUN_OUTPUT_DIR

    def run_log_path(self, run_id: str) -> Path:
        return self.run_dir(run_id) / RUN_LOG_NAME

    def data_fingerprint(self) -> str:
        """Names, sizes and modification times of the files under data/ (cheap even for large datasets)."""
        d = self.root / DATA_DIR
        files = sorted(p for p in d.rglob("*") if p.is_file()) if d.is_dir() else []
        return hashlib.sha256("".join(f"{p.relative_to(d).as_posix()}|{p.stat().st_size}|{p.stat().st_mtime_ns}\n"
                                      for p in files).encode()).hexdigest()[:8]

    def checkpoint_dir(self, mode: str, script: str, args: list[str]) -> Path:
        """Where a run keeps the work it has finished. The same mode, script, code, data and arguments give the same
        folder, so a run cut off (e.g. by a shutdown) resumes there; changed code or data start a fresh one."""
        inputs = hashlib.sha256(json.dumps([self.data_fingerprint(), args]).encode()).hexdigest()[:8]
        return self.root / RUNS_DIR / CHECKPOINTS_DIR / f"{mode}-{Path(script).stem}-{self.code_sha()}-{inputs}"

    def drop_checkpoints(self, mode: str, script: str, keep: Path | None = None) -> None:
        """Remove the checkpoints of a mode and script (after a successful run, or left by older code)."""
        base = self.root / RUNS_DIR / CHECKPOINTS_DIR
        for d in base.glob(f"{mode}-{Path(script).stem}-*") if base.is_dir() else []:
            if d != keep:
                shutil.rmtree(d, ignore_errors=True)

    def snapshot_dir(self, name: str) -> Path:
        return self.root / RUNS_DIR / name

    def snapshot_code(self, name: str) -> None:
        """Copy the current code files to .runs/<name> (the base for later diffs)."""
        d, snap = self.root, self.snapshot_dir(name)
        if snap.exists():
            shutil.rmtree(snap)
        for p in self.code_files():
            dest = snap / p.relative_to(d)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dest)

    # ── Python environment ──
    def python(self) -> str:
        """Python of app/.venv if present, otherwise the one running the manuscript system."""
        d = self.root
        for cand in (d / ".venv" / "Scripts" / "python.exe", d / ".venv" / "bin" / "python"):
            if cand.is_file():
                return str(cand)
        return sys.executable

    def interpreter(self, ext: str) -> str:
        if ext == ".py":
            return self.python()
        exe = shutil.which(INTERPRETERS[ext])
        if not exe:
            raise ValueError(f"{INTERPRETERS[ext]} not found (PATH).")
        return exe

    def install_requirements(self, timeout: int = 1800) -> str:
        """Create app/.venv (if missing) and install requirements.txt."""
        d = self.root
        req = d / "requirements.txt"
        if not req.is_file():
            raise ValueError("app/requirements.txt does not exist.")
        venv = d / ".venv"
        log = []
        if not venv.is_dir():
            r = subprocess.run([sys.executable, "-m", "venv", str(venv)], capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise ValueError(f"Could not create the virtual environment: {r.stderr[-500:]}")
            log.append("created app/.venv")
        py = self.python()
        try:
            r = subprocess.run([py, "-m", "pip", "install", "-r", str(req)], capture_output=True, text=True,
                               timeout=timeout, encoding="utf-8", errors="replace", cwd=d)
        except subprocess.TimeoutExpired:
            return "\n".join(log + [f"TIMEOUT ({timeout} s): install it yourself: {py} -m pip install -r {req}"])
        with self.db.transaction():
            self.db.set_meta("app_env_python", "")  # environment.txt is refreshed on the next run
        tail = (r.stdout + r.stderr).strip().splitlines()[-15:]
        return "\n".join(log + [f"pip install: {'done' if r.returncode == 0 else 'ERROR'}"] + tail)

    # ── Methods-section source ──
    def sync_to_datasets(self, force: bool = False) -> int | None:
        """Import the app code as a readable source for the Methods section into data/datasets/app/. Code and text
        files only; never imported as tables/figures (not a results source). None when nothing changed."""
        d = self.root
        if not d.is_dir():
            return None
        files = self.code_files()
        fp = hashlib.sha256("".join(f"{p.relative_to(d).as_posix()}|{p.stat().st_size}|{p.stat().st_mtime_ns}\n"
                                    for p in files).encode()).hexdigest()[:16]
        if not force and fp == self.db.get_meta("app_fingerprint"):
            return None
        dest_root = datasets_dir(self.db) / APP_FOLDER
        if dest_root.exists():
            shutil.rmtree(dest_root)
        rows = []
        for p in files:
            rel = p.relative_to(d).as_posix()
            dest = dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if p.suffix.lower() == ".ipynb":
                dest = notebook_to_text(p, dest.with_suffix(".ipynb.txt"))
                rel = dest.relative_to(dest_root).as_posix()
            else:
                shutil.copyfile(p, dest)
            kind = "text" if p.suffix.lower() in TEXT_EXT else "code"
            rows.append((f"{APP_FOLDER}/{rel}", APP_FOLDER, kind, dest.stat().st_size, file_sha(dest),
                         None))
        with self.db.transaction():
            self.db.execute("DELETE FROM results_files WHERE folder=?", (APP_FOLDER,))
            self.db.executemany("INSERT INTO results_files(path, folder, kind, size, sha, label) "
                                "VALUES(?,?,?,?,?,?)", rows)
            self.db.set_meta("app_fingerprint", fp)
        return len(rows)
