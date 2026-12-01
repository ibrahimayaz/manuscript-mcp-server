"""Live mode: builds the office state snapshot from a read-only database connection."""
from __future__ import annotations

import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from manuscript.experiment.pipeline import (ENGINEER_PHASES, MAX_CYCLES, MAX_ENGINEER_SESSIONS, engineer_session_key,
                                           main_approval_pending)
from manuscript.experiment.workspace import RUN_LOG_NAME
from manuscript.office.snapshot import (ETA_FROM_PREVIOUS_RUN, ETA_FROM_PROGRESS, empty_roles, experiment_state,
                                        stage_of)

# Progress lines in a run log: paper_style.progress() output or a parallel job pool's "n/m jobs done" line
PROGRESS_RE = re.compile(r"\[progress\]\s*(\d+)\s*/\s*(\d+)|(\d+)\s*/\s*(\d+)\s+jobs done")
LOG_TAIL_BYTES = 64_000
FIRST_EVENTS = 15  # tool calls shown from history on first load (not animated)
MAX_EVENTS = 200


@contextmanager
def read_only_connection(path: Path) -> Iterator[sqlite3.Connection]:
    """A connection that cannot write (`PRAGMA query_only=ON`)."""
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        yield conn
    finally:
        conn.close()


def query(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:  # table missing in an old database
        return []


def log_progress(path: Path) -> tuple[int, int] | None:
    """Last progress line in the log as (done, total); None if there is none."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - LOG_TAIL_BYTES))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    last = None
    for m in PROGRESS_RE.finditer(text):
        done, total = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if int(total) > 0:
            last = (min(int(done), int(total)), int(total))
    return last


class RunEtaEstimator:
    """Elapsed time, progress and estimated remaining seconds of a running run. Linear estimate from the log's
    progress lines; without progress, from the last successful run of the same script in the same mode."""

    def __init__(self, runs_dir: Path | None):
        self.runs_dir = runs_dir

    def estimate(self, conn: sqlite3.Connection, run: dict, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        try:
            started = datetime.strptime(run["started"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        except (KeyError, TypeError, ValueError):
            return {}
        elapsed = max(0.0, now - started)
        out: dict = {"elapsed": round(elapsed)}
        progress = log_progress(self.runs_dir / run["id"] / RUN_LOG_NAME) if self.runs_dir else None
        if progress:
            done, total = progress
            out["progress"] = [done, total]
            if done > 0:
                out["eta"] = round(elapsed * (total - done) / done)
                out["eta_basis"] = ETA_FROM_PROGRESS
            return out
        prev = query(conn, "SELECT seconds FROM runs WHERE status='ok' AND mode=? AND script=? AND id<>? "
                           "AND seconds IS NOT NULL ORDER BY started DESC LIMIT 1",
                     (run["mode"], run["script"], run["id"]))
        if prev:
            out["eta"] = round(max(0.0, prev[0]["seconds"] - elapsed))
            out["eta_basis"] = ETA_FROM_PREVIOUS_RUN
            out["typical"] = round(prev[0]["seconds"])
        return out


class LiveStateReader:
    """Reads roles, tool-call events, the latest run and review outcomes into one snapshot. Never writes."""

    def __init__(self, conn: sqlite3.Connection, eta: RunEtaEstimator):
        self.conn = conn
        self.eta = eta

    def _rows(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        return query(self.conn, sql, args)

    def _count(self, table: str) -> int:
        row = self._rows(f"SELECT COUNT(*) AS n FROM {table}")
        return row[0]["n"] if row else 0

    def _roles(self) -> tuple[dict, str]:
        """Per-role state and the current stage (stage of the latest claimed task, else the last seen task)."""
        roles = empty_roles()
        stage, stage_ts = "", ""
        for t in self._rows("SELECT role, kind, payload, status, updated FROM tasks ORDER BY updated, id"):
            r = roles.get(t["role"])
            if r is None:
                continue
            status = t["status"]
            if status == "claimed":
                r["active"] += 1
                r["task"], r["payload"] = t["kind"], t["payload"]
                if t["updated"] >= stage_ts:
                    stage, stage_ts = stage_of(t["kind"], t["role"]), t["updated"]
            elif status == "open":
                r["queued"] += 1
                if not r["active"]:
                    r["task"], r["payload"] = t["kind"], t["payload"]
            elif status == "done":
                r["done"] += 1
            r["last"] = status
            if not stage_ts:
                stage = stage_of(t["kind"], t["role"])
        for r in roles.values():
            last = r.pop("last", "")
            r["state"] = ("working" if r["active"] else "queued" if r["queued"]
                          else "failed" if last == "failed" else "idle")
            if r["state"] == "idle":
                r["task"] = r["payload"] = ""
        return roles, stage

    def _events(self, cursor: int) -> tuple[list[dict], int]:
        if cursor < 0:
            rows = list(reversed(self._rows("SELECT id, ts, role, tool FROM usage ORDER BY id DESC LIMIT ?",
                                            (FIRST_EVENTS,))))
        else:
            rows = self._rows("SELECT id, ts, role, tool FROM usage WHERE id>? ORDER BY id LIMIT ?",
                              (cursor, MAX_EVENTS))
        events = [{"id": u["id"], "ts": u["ts"], "role": u["role"], "tool": u["tool"], "history": cursor < 0}
                  for u in rows]
        new_cursor = max([cursor] + [e["id"] for e in events])
        if cursor < 0 and not events:
            new_cursor = 0
        return events, new_cursor

    def _latest_run(self) -> dict | None:
        rows = self._rows("SELECT id, mode, status, script, purpose, started, seconds FROM runs "
                          "ORDER BY started DESC, id DESC LIMIT 1")
        run = dict(rows[0]) if rows else None
        if run and run["status"] == "running":
            run.update(self.eta.estimate(self.conn, run))
        return run

    def _experiment(self, meta: dict) -> dict:
        phase = meta.get("exp_phase", "")
        cycle = int(meta.get("exp_cycle") or 1)
        last = int(meta.get("exp_loop_end") or MAX_CYCLES)
        has_major = bool(self._rows("SELECT 1 FROM code_issues WHERE cycle=? AND severity='major' LIMIT 1", (cycle,)))
        return experiment_state(phase, cycle, last, int(meta.get(engineer_session_key(phase, cycle)) or 0),
                                MAX_ENGINEER_SESSIONS if phase in ENGINEER_PHASES else 0,
                                main_approval_pending(phase, cycle, last, meta.get("exp_main_approved", ""), has_major))

    def snapshot(self, cursor: int) -> dict:
        meta = {r["key"]: r["value"] for r in self._rows("SELECT key, value FROM meta")}
        roles, stage = self._roles()
        events, new_cursor = self._events(cursor)
        review_round = int(meta.get("round") or 1)
        decision = self._rows("SELECT round, decision FROM decisions ORDER BY round DESC LIMIT 1")
        reviews = self._rows("SELECT reviewer, decision FROM reviews WHERE round=?", (review_round,))
        code_review = self._rows("SELECT cycle, reviewer, verdict FROM code_reviews ORDER BY rowid DESC LIMIT 1")
        return {
            "mode": "live",
            "title": meta.get("title", ""),
            "round": review_round,
            "exp_phase": meta.get("exp_phase", ""),
            "experiment": self._experiment(meta),
            "stage": stage,
            "auto": {"state": meta.get("auto_state", ""), "msg": meta.get("auto_msg", "")},
            "roles": roles,
            "events": events,
            "cursor": new_cursor,
            "run": self._latest_run(),
            "decision": dict(decision[0]) if decision else None,
            "reviews": [dict(r) for r in reviews],
            "code_review": dict(code_review[0]) if code_review else None,
            "stats": {t: self._count(t) for t in ("sources", "notes", "sections", "runs")},
        }


class LiveStateSource:
    """State source for the HTTP server: opens a fresh read-only connection per request."""

    def __init__(self, db_path: Path, runs_dir: Path | None):
        self.db_path = db_path
        self.eta = RunEtaEstimator(runs_dir)

    def state(self, cursor: int) -> dict:
        with read_only_connection(self.db_path) as conn:
            return LiveStateReader(conn, self.eta).snapshot(cursor)
