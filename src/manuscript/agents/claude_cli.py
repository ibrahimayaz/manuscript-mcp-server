"""`claude -p` sessions: command line, per-task MCP config, effort and token accounting.

Every job gets a FRESH session (no accumulated context = few tokens). The session sees only its role's MCP tools;
built-in tools (web, files, bash) are off, so an author cannot bring "sources" from outside or from memory.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from manuscript.agents.jobs import Job, JobQueue, SessionUsage
from manuscript.agents.roles import ROLES
from manuscript.experiment.runner import MAX_TIMEOUT
from manuscript.experiment.workspace import AppWorkspace
from manuscript.mcp_server.server import SERVER_NAME
from manuscript.storage.database import Database

TASK_CONFIG_DIR = ".tasks"   # roles/.tasks/<role>-<kind>.json

# `claude --effort` per job kind (overrides the role default): small patches and splitting a letter into items
# need no deep thinking.
EFFORT_BY_KIND = {"revise": "medium", "respond_parse": "low"}


def effort_for(job: Job) -> str | None:
    role = ROLES[job.role]
    if role.model == "haiku":
        return None
    return EFFORT_BY_KIND.get(job.kind) or role.effort


class ClaudeCommand:
    """Builds the `claude -p` command line of a job."""

    def __init__(self, root: Path | None = None, executable: str | None = None):
        self.root = root or Path.cwd()
        self._executable = executable

    @property
    def executable(self) -> str:
        if self._executable is None:
            self._executable = shutil.which("claude")
            if not self._executable:
                raise SystemExit("claude CLI not found (PATH).")
        return self._executable

    def mcp_config(self, job: Job) -> Path:
        """The role's config; when the role defines a separate (short) instruction for this job kind, a derived
        config that adds --task to the server. Inline JSON cannot be passed safely through claude.CMD, so the derived
        config is written to a file (roles/.tasks/)."""
        cfg = (self.root / "roles" / f"{job.role}.json").resolve()
        if job.kind not in ROLES[job.role].task_instructions or not cfg.exists():
            return cfg
        data = json.loads(cfg.read_text(encoding="utf-8"))
        srv = data["mcpServers"][SERVER_NAME]
        srv["args"] = [*srv["args"], "--task", job.kind]
        out = cfg.parent / TASK_CONFIG_DIR / f"{job.role}-{job.kind}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    @staticmethod
    def prompt(job: Job) -> str:
        """The session prompt. It goes to stdin, not the command line: cmd.exe (claude.CMD) cuts the command line at
        the first newline, so a multi-line prompt (e.g. an experiment request) would drop every flag after it."""
        return (f"Task #{job.task_id} ({job.kind}). {job.prompt} "
                f"When done, call submit_result({job.task_id}, '<1-3 sentence summary>').")

    def build(self, job: Job, budget_usd: float | None) -> list[str]:
        cmd = [self.executable, "-p",
               "--mcp-config", str(self.mcp_config(job)), "--strict-mcp-config",
               "--model", ROLES[job.role].model,
               "--output-format", "json"]
        if effort := effort_for(job):
            cmd += ["--effort", effort]
        mcp_tools = f"mcp__{SERVER_NAME}"
        builtin = ROLES[job.role].builtin_tools
        if builtin:
            # Engineer: file tools only; no shell/web. Working directory app/ (see ClaudeSession).
            # Write permission only inside the working directory (./**); dontAsk rejects everything not allowed
            # without asking, so results/ or the database file cannot be written directly.
            allowed = [f"{t}(./**)" if t in ("Edit", "Write") else t for t in builtin]
            cmd += ["--tools", ",".join(builtin), "--allowedTools", mcp_tools, *allowed,
                    "--permission-mode", "dontAsk"]
        else:
            cmd += ["--tools", "",                    # built-in tools off
                    "--allowedTools", mcp_tools]      # only the role's own MCP tools
        if budget_usd:
            cmd += ["--max-budget-usd", str(budget_usd)]
        return cmd


class ClaudeSession:
    """Runs one job as a `claude -p` session and records its usage and task outcome."""

    def __init__(self, db: Database, command: ClaudeCommand | None = None):
        self.db = db
        self.command = command or ClaudeCommand()
        self.queue = JobQueue(db)

    def _process_options(self, job: Job) -> dict:
        """The engineer session opens in app/, with an MCP timeout long enough to wait for long runs."""
        if not ROLES[job.role].builtin_tools:
            return {}
        app_dir = AppWorkspace(self.db).ensure()
        ms = (MAX_TIMEOUT + 300) * 1000
        return {"cwd": str(app_dir), "env": dict(os.environ, MCP_TOOL_TIMEOUT=str(ms))}

    def run(self, job: Job, budget_usd: float | None) -> str:
        proc = subprocess.run(self.command.build(job, budget_usd), input=self.command.prompt(job),
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", **self._process_options(job))
        usage, summary = SessionUsage(), (proc.stderr.strip() or proc.stdout.strip())[-300:]
        try:
            out = json.loads(proc.stdout)
            usage, summary = SessionUsage.from_output(out), str(out.get("result", ""))[:300]
        except (json.JSONDecodeError, AttributeError):
            pass
        self.queue.record(job, usage, proc.returncode, summary)
        return f"#{job.task_id} {job.role}/{job.kind} {job.payload}: exit {proc.returncode}" + (
            f", ${usage.cost_usd:.4f}" if usage.cost_usd else "") + (f", {usage.turns} turns" if usage.turns else "")
