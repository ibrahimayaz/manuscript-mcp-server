"""Jobs (one fresh agent session each), their task rows, and the user's guidance added to job prompts."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace

from manuscript.storage.database import Database

ORCHESTRATOR = "orchestrator"


@dataclass(frozen=True)
class Job:
    role: str
    kind: str
    payload: str
    prompt: str
    task_id: int | None = None
    adopted: bool = False   # the task was opened by another role (create_task) and is taken over

    @classmethod
    def adopt(cls, role: str, task: sqlite3.Row, prompt: str) -> Job:
        return cls(role, task["kind"], task["payload"], prompt, task_id=task["id"], adopted=True)

    def with_suffix(self, text: str) -> Job:
        return replace(self, prompt=self.prompt + text)


@dataclass(frozen=True)
class SessionUsage:
    """Cost and token counts of one `claude -p --output-format json` session."""
    cost_usd: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    turns: int | None = None

    @classmethod
    def from_output(cls, out: dict) -> SessionUsage:
        u = out.get("usage") or {}
        return cls(out.get("total_cost_usd"), u.get("input_tokens"), u.get("output_tokens"),
                   u.get("cache_read_input_tokens"), u.get("cache_creation_input_tokens"), out.get("num_turns"))

    @property
    def tokens(self) -> tuple:
        """(input, output, cache read, cache write, turns)."""
        return self.input_tokens, self.output_tokens, self.cache_read, self.cache_write, self.turns


class JobQueue:
    """Task rows of orchestrator jobs: claim before the session, record the outcome after it."""

    def __init__(self, db: Database):
        self.db = db

    def enqueue(self, job: Job) -> Job | None:
        """Opens the task already claimed by the orchestrator (the agent spends no turn on claiming). An adopted
        task that is no longer open (taken or closed meanwhile) returns None: no session is started."""
        with self.db.transaction():
            if job.task_id:
                cur = self.db.execute("UPDATE tasks SET status='claimed', claimed_by=?, updated=datetime('now') "
                                      "WHERE id=? AND status='open'", (ORCHESTRATOR, job.task_id))
                return job if cur.rowcount == 1 else None
            cur = self.db.execute("INSERT INTO tasks(role, kind, payload, status, claimed_by) "
                                  "VALUES(?,?,?, 'claimed', ?)", (job.role, job.kind, job.payload, ORCHESTRATOR))
            return replace(job, task_id=cur.lastrowid)

    def record(self, job: Job, usage: SessionUsage, exit_code: int, summary: str) -> None:
        """Logs the session's usage; a task the agent did not finish is failed or, when adopted, reopened."""
        with self.db.transaction():
            self.db.execute("INSERT INTO usage(role, tool, in_chars, out_chars, cost_usd, in_tok, out_tok, "
                            "cache_read, cache_write, turns) VALUES(?,?,0,0,?,?,?,?,?,?)",
                            (job.role, f"session:{job.kind}", usage.cost_usd, *usage.tokens))
            row = self.db.execute("SELECT status FROM tasks WHERE id=?", (job.task_id,)).fetchone()
            if row and row["status"] != "done":
                # The orchestrator's own jobs are re-planned from the database state at every stage, so an
                # unfinished one fails (reopening it would do the same work twice next stage). A task another
                # role opened is planned by nobody else, so it is reopened.
                status = "open" if job.adopted else "failed"
                self.db.execute("UPDATE tasks SET status=?, claimed_by=NULL, result=? WHERE id=?",
                                (status, f"agent did not finish (exit {exit_code}): {summary}", job.task_id))


class Guidance:
    """The user's guidance (`manuscript guide`): appended to every session prompt of its stage."""

    def __init__(self, db: Database, stage: str):
        self.db = db
        self.rows = db.execute("SELECT id, stage, text, once FROM guidance WHERE active=1 AND (stage='' OR stage=?) "
                               "ORDER BY id", (stage,)).fetchall()

    def __bool__(self) -> bool:
        return bool(self.rows)

    def text(self) -> str:
        if not self.rows:
            return ""
        items = " ".join(f"({i}) {r['text']}" for i, r in enumerate(self.rows, 1))
        return (" USER GUIDANCE (follow it without breaking the system rules — no fabrication, citation and data "
                f"rules; where it conflicts with other style/scope instructions it takes precedence): {items}")

    def consume_once(self) -> None:
        """One-time guidance is used up by a real (not dry) run."""
        once = [(r["id"],) for r in self.rows if r["once"]]
        if once:
            with self.db.transaction():
                self.db.executemany("UPDATE guidance SET active=0, used=datetime('now') WHERE id=?", once)
