"""Recorded runs of app scripts and publishing their outputs into results/.

run -> the script writes under $MANUSCRIPT_OUT -> if a MAIN run succeeds its outputs are copied into
results/{tables,figures,outputs}/, the log becomes results/outputs/runs/<RUN-id>.log and the runs table records the
code fingerprint, command, duration and produced files. Agents cannot write into results/ directly (the
orchestrator runs the engineer inside app/), so numbers cannot be typed in by hand.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from manuscript.experiment.devices import DeviceManager
from manuscript.experiment.documents import TASK_FILE
from manuscript.experiment.pipeline import ExperimentPipeline
from manuscript.experiment.processes import process_alive
from manuscript.experiment.workspace import RUN_OUTPUT_DIR, RUNS_DIR, AppWorkspace
from manuscript.quality.checks import RESULTS_FOLDER
from manuscript.results import ResultsFolder, read_rows
from manuscript.storage.database import Database

RUN_PREFIX = "RUN-"
OUTPUT_SUBDIRS = ("tables", "figures", "outputs")
RUN_LOG_SUBDIR = "outputs/runs"
ENVIRONMENT_FILE = "outputs/environment.txt"
RESULTS_LABEL = RESULTS_FOLDER       # how the results folder is named in messages
DEFAULT_TIMEOUT = int(os.environ.get("MANUSCRIPT_RUN_TIMEOUT", "1800"))   # s; a single run from an MCP tool
MAX_TIMEOUT = int(os.environ.get("MANUSCRIPT_RUN_MAX_TIMEOUT", "7200"))
MAX_OUTPUT_BYTES = 50 * 1024 * 1024
LOG_TAIL_CHARS = 3000
# publisher template (publishing.publishers.PUBLISHERS) -> paper_style journal preset
STYLE_PRESETS = {"elsevier": "elsevier", "springer": "springer", "nature": "nature", "scientific-reports": "nature",
                 "mdpi": "mdpi", "sage": "springer", "ieee": "ieee", "wiley": "wiley", "tandf": "tandf",
                 "frontiers": "frontiers", "acm": "acm"}


@dataclass(frozen=True)
class RunMode:
    name: str
    label: str
    default_timeout: int
    max_timeout: int | None     # None: the runner's cap
    publishes: bool             # only the main run produces results


RUN_MODES = {m.name: m for m in (
    RunMode("prepare", "data preparation", DEFAULT_TIMEOUT, None, False),   # download/unpack data into app/data/
    RunMode("smoke", "smoke test", 300, 900, False),
    RunMode("pilot", "pilot run", DEFAULT_TIMEOUT, None, False),
    RunMode("main", "main run", DEFAULT_TIMEOUT, None, True),
)}


@dataclass(frozen=True)
class RunResult:
    id: str
    mode: str
    status: str                 # ok | failed | timeout
    exit: int | None
    seconds: float
    outputs: list[str] = field(default_factory=list)   # paths relative to results/
    log_tail: str = ""
    run_dir: Path | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def published_outputs(self) -> list[str]:
        """Published files without the run log."""
        return [o for o in self.outputs if not o.startswith(RUN_LOG_SUBDIR)]


class RunLedger:
    """The runs table: every generated file in results/ traces back to a row here."""

    def __init__(self, db: Database):
        self.db = db

    def start(self, script: str, args: list[str], purpose: str, task_id: int | None, by_role: str, code_sha: str,
              mode: str = "main") -> str:
        with self.db.transaction():
            run_id = self.db.next_id("runs", RUN_PREFIX, 4)
            self.db.execute("INSERT INTO runs(id, script, args, purpose, task_id, by_role, code_sha, status, mode, pid) "
                            "VALUES(?,?,?,?,?,?,?, 'running', ?, ?)",
                            (run_id, script, json.dumps(args, ensure_ascii=False), purpose, task_id, by_role,
                             code_sha, mode, os.getpid()))
        return run_id

    def mark_interrupted(self) -> list[str]:
        """Runs left 'running' by a process that no longer exists (shutdown, crash) become 'interrupted'; their
        finished work stays in the checkpoint folder and the next run of the same code resumes from it."""
        dead = [r["id"] for r in self.db.execute("SELECT id, pid FROM runs WHERE status='running'")
                if not process_alive(r["pid"])]
        if dead:
            with self.db.transaction():
                self.db.executemany("UPDATE runs SET status='interrupted' WHERE id=? AND status='running'",
                                    [(i,) for i in dead])
        return dead

    def finish(self, run_id: str, status: str, exit_code: int | None, seconds: float, outputs: list[str] = (),
               log: str = "") -> None:
        with self.db.transaction():
            self.db.execute("UPDATE runs SET status=?, exit=?, seconds=?, outputs=?, log=? WHERE id=?",
                            (status, exit_code, seconds, json.dumps(list(outputs), ensure_ascii=False), log, run_id))

    def abort(self, run_id: str, seconds: float) -> None:
        with self.db.transaction():
            self.db.execute("UPDATE runs SET status='interrupted', seconds=? WHERE id=?", (seconds, run_id))

    def summary(self, n: int = 20) -> str:
        rows = self.db.execute("SELECT * FROM runs ORDER BY started DESC, id DESC LIMIT ?", (n,)).fetchall()
        if not rows:
            return "(no runs)"
        out = []
        for r in rows:
            outs = [o for o in json.loads(r["outputs"]) if not o.startswith(RUN_LOG_SUBDIR)]
            out.append(f"{r['id']} | {r['mode']} | {r['status']} | {r['script']} {' '.join(json.loads(r['args']))} | "
                       f"purpose: {r['purpose'] or '-'} | code {r['code_sha']} | {r['seconds']} s | {r['started']}"
                       + (f" | -> {', '.join(outs)}" if outs else ""))
        return "\n".join(out)

    def last(self) -> sqlite3.Row | None:
        return self.db.execute("SELECT id, status, script FROM runs ORDER BY id DESC LIMIT 1").fetchone()

    def count_ok(self) -> int:
        return self.db.execute("SELECT COUNT(*) AS n FROM runs WHERE status='ok'").fetchone()["n"]


def _count_files(d: Path) -> int:
    return sum(1 for p in d.rglob("*") if p.is_file()) if d.is_dir() else 0


def _environment_info(py: str) -> str:
    """Package versions (for the Methods section)."""
    try:
        r = subprocess.run([py, "-m", "pip", "freeze"], capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
        pkgs = r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pkgs = "(pip freeze failed)"
    try:
        ver = subprocess.run([py, "-c", "import sys, platform; print(sys.version.split()[0], platform.platform())"],
                             capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        ver = "?"
    return f"Python {ver}\n\n{pkgs}\n"


class ScriptRunner:
    """Runs app scripts as recorded runs (smoke | pilot | main) behind the pipeline gates."""

    def __init__(self, db: Database, max_timeout: int = MAX_TIMEOUT):
        self.db = db
        self.max_timeout = max_timeout
        self.workspace = AppWorkspace(db)
        self.pipeline = ExperimentPipeline(db, self.workspace)
        self.devices = DeviceManager(db)
        self.ledger = RunLedger(db)

    def run(self, script: str, args: list[str] | None = None, purpose: str = "", timeout: int | None = None,
            task_id: int | None = None, by_role: str = "user", mode: str = "smoke", force: bool = False,
            unlimited: bool = False) -> RunResult:
        """Only a successful MAIN run publishes its outputs into results/; smoke tests and pilots are for the
        reviewers. unlimited: no time limit (the orchestrator's main training; an agent session would hit the tool
        timeout)."""
        if mode not in RUN_MODES:
            raise ValueError(f"mode must be one of: {', '.join(RUN_MODES)}")
        rm = RUN_MODES[mode]
        ws = self.workspace
        p = ws.resolve_script(script)
        if not force:
            probs = self.pipeline.gate_problems(mode)
            if probs:
                raise ValueError(f"The {rm.label} cannot run now: " + "; ".join(probs))
        args = [str(a) for a in (args or [])]
        timeout = max(10, min(int(timeout or rm.default_timeout), rm.max_timeout or self.max_timeout))
        d = ws.root.resolve()
        rel_script = p.relative_to(d).as_posix()
        self.ledger.mark_interrupted()
        checkpoint = ws.checkpoint_dir(mode, rel_script, args)
        restored = _count_files(checkpoint)
        run_id = self.ledger.start(rel_script, args, purpose, task_id, by_role, ws.code_sha(), mode)
        out_dir, log_path = ws.run_output_dir(run_id), ws.run_log_path(run_id)
        for sub in OUTPUT_SUBDIRS:
            (out_dir / sub).mkdir(parents=True, exist_ok=True)
        interp = ws.interpreter(p.suffix.lower())
        devices = self.devices.selection()
        env = self._environment(out_dir, run_id, mode, devices.env())
        checkpoint.mkdir(parents=True, exist_ok=True)
        env["MANUSCRIPT_CHECKPOINT"] = str(checkpoint)
        t0 = time.time()
        status, code = "ok", None
        with open(log_path, "w", encoding="utf-8", errors="replace") as log:
            log.write(f"[manuscript] {run_id} {rm.label}, devices: {devices.text()}\n")
            log.write(f"[manuscript] checkpoint: {checkpoint}"
                      + (f" (resuming: {restored} saved files from an interrupted run)\n" if restored else "\n"))
            log.flush()
            try:
                proc = subprocess.run([interp, str(p), *args], cwd=d, env=env, stdout=log, stderr=subprocess.STDOUT,
                                      timeout=None if unlimited else timeout)
                code = proc.returncode
                status = "ok" if code == 0 else "failed"
            except KeyboardInterrupt:  # stopped by the user (Ctrl+C): do not leave the run 'running'
                log.write("\n[manuscript] STOPPED BY THE USER (the checkpoint is kept: the next run resumes).\n")
                self.ledger.abort(run_id, round(time.time() - t0, 1))
                raise
            except subprocess.TimeoutExpired:
                status = "timeout"
                log.write(f"\n[manuscript] TIMEOUT: {timeout} s. Run long trainings yourself with "
                          f"'manuscript app run {rel_script} --timeout N'.\n")
        secs = round(time.time() - t0, 1)
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        published: list[str] = []
        if status == "ok" and rm.publishes:
            try:
                published = self._publish(out_dir)
            except ValueError as e:
                status = "failed"
                log_text += f"\n[manuscript] OUTPUTS NOT PUBLISHED: {e}\n"
                log_path.write_text(log_text, encoding="utf-8")
        if status == "ok" and rm.publishes:
            published.append(self._publish_log(run_id, rel_script, args, purpose, secs, code, published, log_text))
            self._refresh_environment_info()
        self.ledger.finish(run_id, status, code, secs, published, str(log_path))
        if status == "ok":  # finished: its checkpoints (and those of older code) are no longer needed
            ws.drop_checkpoints(mode, rel_script)
        if status == "ok" and rm.publishes:
            ResultsFolder(self.db).sync()
        if status == "ok":
            self.pipeline.advance()
        return RunResult(run_id, mode, status, code, secs, published, log_text[-LOG_TAIL_CHARS:], ws.run_dir(run_id))

    def _environment(self, out_dir: Path, run_id: str, mode: str, device_env: dict[str, str]) -> dict[str, str]:
        env = dict(os.environ, MANUSCRIPT_OUT=str(out_dir), MANUSCRIPT_RUN_ID=run_id, MANUSCRIPT_MODE=mode,
                   MPLBACKEND="Agg", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        pub = self.db.get_meta("submit_publisher")
        if pub in STYLE_PRESETS:  # figure widths follow the chosen target publisher
            env.setdefault("MANUSCRIPT_JOURNAL", STYLE_PRESETS[pub])
        env.pop("MANUSCRIPT_DB", None)  # app code never touches the manuscript database
        env.update(device_env)
        return env

    def _publish(self, out_dir: Path) -> list[str]:
        """Copy the run's $MANUSCRIPT_OUT into results/. Only the known subfolders are published."""
        dest_root = ResultsFolder(self.db).ensure()
        total = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file())
        if total > MAX_OUTPUT_BYTES:
            raise ValueError(f"Output too large ({total // 1024 // 1024} MB): write model weights, raw data and "
                             "similar files outside $MANUSCRIPT_OUT; only tables, figures and summary outputs enter "
                             "the results.")
        published = []
        for sub in OUTPUT_SUBDIRS:
            for p in sorted((out_dir / sub).rglob("*")) if (out_dir / sub).is_dir() else []:
                if not p.is_file():
                    continue
                rel = f"{sub}/{p.relative_to(out_dir / sub).as_posix()}"
                dest = dest_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, dest)
                published.append(rel)
        return published

    def _publish_log(self, run_id: str, script: str, args: list[str], purpose: str, secs: float, code: int | None,
                     published: list[str], log_text: str) -> str:
        header = (f"# Run {run_id}\n# script: {script} {' '.join(args)}\n# purpose: {purpose or '-'}\n"
                  f"# code fingerprint: {self.workspace.code_sha()}\n# duration: {secs} s, exit code: {code}\n"
                  f"# produced: {', '.join(published) or '-'}\n\n")
        rel = f"{RUN_LOG_SUBDIR}/{run_id}.log"
        dest = ResultsFolder(self.db).ensure() / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(header + log_text[-200_000:], encoding="utf-8")
        return rel

    def _refresh_environment_info(self) -> None:
        envf = ResultsFolder(self.db).ensure() / ENVIRONMENT_FILE
        py = self.workspace.interpreter(".py")
        if envf.exists() and self.db.get_meta("app_env_python") == py:
            return
        envf.parent.mkdir(parents=True, exist_ok=True)
        envf.write_text(_environment_info(py), encoding="utf-8")
        with self.db.transaction():
            self.db.set_meta("app_env_python", py)

    def format(self, r: RunResult) -> str:
        label = RUN_MODES[r.mode].label
        head = f"Run {r.id} ({label}): {r.status} (exit {r.exit}, {r.seconds} s)"
        out_rel = f"{RUNS_DIR}/{r.id}/{RUN_OUTPUT_DIR}"
        if r.ok and not RUN_MODES[r.mode].publishes:
            out = self.workspace.run_output_dir(r.id)
            files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) if out.is_dir() else []
            head += (f"\n{label} outputs are NOT PUBLISHED to the results (only the main run produces results): "
                     + (", ".join(files) or "(no outputs)"))
            figs = [f for f in files if f.endswith(".png")]
            if figs:
                head += "\nCheck the figures visually (Read): " + ", ".join(f"{out_rel}/{f}" for f in figs)
            head += f"\nExperiment pipeline: {self.pipeline.phase} -> {self.pipeline.next_step()}"
        elif r.ok:
            outs = r.published_outputs
            head += ("\nPublished to the results: " + (", ".join(outs) if outs else
                     "(no tables/figures: the script wrote nothing under $MANUSCRIPT_OUT)"))
            head += f"\nLog: {RESULTS_LABEL}/{RUN_LOG_SUBDIR}/{r.id}.log"
            figs = [o for o in outs if o.startswith("figures/") and o.endswith(".png")]
            if figs:
                head += "\nCheck the figures visually (Read): " + ", ".join(f"{out_rel}/{o}" for o in figs)
        else:
            head += "\nOutputs were NOT PUBLISHED to the results. End of the log:"
        return head + "\n---\n" + r.log_tail[-1500:]


def set_result_caption(db: Database, file: str, caption: str) -> str:
    """Write or update the (file;caption) row in results/captions.csv."""
    b = ResultsFolder(db).ensure()
    rel = file.replace("\\", "/").removeprefix(f"{RESULTS_LABEL}/")
    if not (b / rel).is_file():
        raise ValueError(f"No such file in {RESULTS_LABEL}/: {rel}")
    caption = " ".join(caption.split())
    if not caption or ";" in caption:
        raise ValueError("The caption cannot be empty or contain ';'.")
    cf = b / "captions.csv"
    rows = [r for r in read_rows(cf)
            if r and r[0].strip().lower() not in ("dosya", "file")] if cf.is_file() else []
    rows = [r for r in rows if r[0].strip() != rel] + [[rel, caption]]
    cf.write_text("file;caption\n" + "".join(f"{r[0].strip()};{r[1].strip() if len(r) > 1 else ''}\n" for r in rows),
                  encoding="utf-8")
    ResultsFolder(db).sync(force=True)
    return "ok"


def app_status(db: Database) -> str:
    """App folder summary for the engineer: files, fingerprint, environment, devices, runs, requests, pipeline."""
    ws = AppWorkspace(db)
    d = ws.root
    if not d.is_dir():
        return f"No app folder: {d} (manuscript app init)"
    files = ws.relative_code_files()
    ledger = RunLedger(db)
    last = ledger.last()
    ledger.mark_interrupted()
    tasks = db.execute("SELECT id, payload FROM tasks WHERE role='engineer' AND status IN ('open','claimed') "
                       "ORDER BY id").fetchall()
    lines = [f"App folder: {d}", f"Python: {ws.python()}", f"Code fingerprint: {ws.code_sha()}",
             f"Devices: {DeviceManager(db).selection().text()} (change: manuscript app gpu 0,3 --gpu-workers 2 "
             "--cpu-workers 4)",
             f"Code/text files ({len(files)}): " + ", ".join(files[:40]),
             f"Successful runs: {ledger.count_ok()}"
             + (f"; last: {last['id']} {last['status']} {last['script']}" if last else ""),
             "Open experiment requests: " + ("; ".join(f"#{t['id']} {t['payload'][:150]}" for t in tasks) or "none"),
             ExperimentPipeline(db, ws).status_text()]
    task = ws.read_document(TASK_FILE)
    if task.strip():
        lines.append(f"--- {TASK_FILE} ---\n" + task[:3000])
    return "\n".join(lines)
