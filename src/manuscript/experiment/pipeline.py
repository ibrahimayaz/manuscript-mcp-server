"""Experiment pipeline: design -> DESIGN REVIEW -> code -> smoke test -> pilot -> REVIEW (code + pilot + sufficiency)
-> fixes -> smoke -> pilot -> (at most 2 code-review cycles) -> main training. Results come only from the main run.

The phase (meta 'exp_phase') is advanced from the database state (advance); the orchestrator plans one job per phase:

    design         engineer: DESIGN.md only (literature gap -> method, citing [N-xxxx]); no code
    design_review  reviewer 1 || reviewer 2: review only the design BEFORE coding (single round, cycle 0 issues)
    build          engineer: answers design issues (fixed/declined), code, smoke test, pilot
    review         reviewer 1 (code/method/validity) || reviewer 2 (contribution/literature/sufficiency of results):
                   review the pilot and the code
    fix            engineer: fixes every issue or declines it with reasons; smoke + pilot with the changed code
                   -> review (cycle+1) if a reviewer said 'needs_fixes' and cycle < 2; otherwise main
    main           main training, run by the orchestrator (only this run's outputs enter results/). When the
                   last cycle's major issues were fixed or declined without a re-review, the user approves first
                   (approve_main) or opens one more review cycle (extend_review).
    done           pipeline complete
    request        a later experiment request (reviewer/response): engineer codes it + smoke + pilot, then a
                   single review cycle -> fix -> main (orchestrator) -> done. No code change: straight back to done.

Gates (gate_problems, enforced by the script runner): no smoke test without a design document and a finished design
review, no pilot without a successful smoke test of the same code, no main run without a successful pilot of the same
code and a finished review loop. A pipeline started before design reviews existed (exp_phase='build') runs without one.
Engineer sessions are counted per phase and cycle (MAX_ENGINEER_SESSIONS, enforced by the orchestrator's gates).
"""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Callable

from manuscript.experiment.documents import DESIGN_FILE, DESIGN_SECTIONS, TASK_FILE, markdown_sections
from manuscript.experiment.workspace import AppWorkspace
from manuscript.storage.database import Database


class Phase(StrEnum):
    DESIGN = "design"
    DESIGN_REVIEW = "design_review"
    BUILD = "build"
    REVIEW = "review"
    FIX = "fix"
    MAIN = "main"
    DONE = "done"
    REQUEST = "request"


class Verdict(StrEnum):
    PROCEED_TO_MAIN = "proceed_to_main"
    PROCEED_TO_CODING = "proceed_to_coding"   # design review only
    NEEDS_FIXES = "needs_fixes"


class IssueKind(StrEnum):
    CODE = "code"
    METHOD = "method"
    DATA = "data"
    STATISTICS = "statistics"
    REPRODUCIBILITY = "reproducibility"
    SUFFICIENCY = "sufficiency"


class Sufficiency(StrEnum):
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"


MAX_CYCLES = 2             # code-review cycles of the main loop (a later request gets one)
MAX_ENGINEER_SESSIONS = 3  # engineer rounds per phase and cycle before a human looks
ENGINEER_PHASES = (Phase.DESIGN, Phase.BUILD, Phase.FIX, Phase.REQUEST)
REQUEST_TASK_KIND = "experiment"  # tasks.kind of an experiment request (request_experiment)
DESIGN_CYCLE = 0  # issues and reports of the design review are stored with this cycle number
CODE_VERDICTS = (Verdict.PROCEED_TO_MAIN, Verdict.NEEDS_FIXES)
DESIGN_VERDICTS = (Verdict.PROCEED_TO_CODING, Verdict.NEEDS_FIXES)
SUFFICIENCY_KEYS = ("tables", "figures")       # + optional "missing": [...]
CODE_REVIEW_PREFIX = {"reviewer1": "CR1-", "reviewer2": "CR2-"}
MIN_DECLINE_WORDS = 20
_RUN_TEXT_EXT = (".csv", ".tsv", ".txt", ".md", ".json", ".log")
_NOTE_ID = r"N-\d{4}"
_CMD = "(manuscript run experiment --go)"

NEXT_STEPS = {
    Phase.DESIGN: f"engineer: method design grounded in the literature gap, DESIGN.md only  {_CMD}",
    Phase.DESIGN_REVIEW: "reviewers: the design before coding (method, baselines, metrics, planned tables/figures)  "
                         + _CMD,
    Phase.BUILD: f"engineer: answer the design issues + code + smoke test + pilot  {_CMD}",
    Phase.REVIEW: "reviewers, cycle {cycle}/{max}: code + pilot + sufficiency  " + _CMD,
    Phase.REQUEST: "engineer: implement the experiment request(s) + smoke + pilot, then one review cycle  " + _CMD,
    Phase.FIX: "engineer: fix the cycle {cycle} review issues + smoke + pilot  " + _CMD,
    Phase.MAIN: f"main training: the orchestrator runs it without a time limit, the engineer captions the outputs  {_CMD}",
    Phase.DONE: "experiment pipeline complete: results/ is ready, writing can start (manuscript run write --go)",
}


def _snapshot_name(cycle: int) -> str:
    return f"review_{cycle}"


def _request_snapshot_name(cycle: int) -> str:
    return f"request_{cycle}"


def engineer_session_key(phase: str, cycle: int) -> str:
    """Meta key counting the engineer rounds of one phase and cycle."""
    return f"exp_sessions:{phase}:{cycle}"


def main_approval_pending(phase: str, cycle: int, last_cycle: int, approved_cycle: str, has_major: bool) -> bool:
    """The main training waits for the user: the loop's last cycle had major issues nobody re-reviewed."""
    return phase == Phase.MAIN and cycle == last_cycle and approved_cycle != str(cycle) and has_major


@dataclass(frozen=True)
class ReviewIssue:
    severity: str
    kind: str
    text: str
    file: str = ""
    suggestion: str = ""


@dataclass(frozen=True)
class CodeReviewReport:
    """A reviewer's validated JSON report (design review or code review)."""
    verdict: str
    summary: str
    sufficiency: dict
    issues: tuple[ReviewIssue, ...] = field(default_factory=tuple)

    @classmethod
    def parse(cls, report_json: str, design: bool) -> CodeReviewReport:
        try:
            rep = json.loads(report_json)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON: {e}") from e
        verdicts = DESIGN_VERDICTS if design else CODE_VERDICTS
        if rep.get("verdict") not in verdicts:
            raise ValueError(f"verdict must be one of: {', '.join(verdicts)}"
                             + (" (design review: there is no code yet)" if design else ""))
        issues = []
        for i, it in enumerate(rep.get("issues") or []):
            if it.get("severity") not in ("major", "minor"):
                raise ValueError(f"issues[{i}].severity must be major|minor")
            if it.get("kind") not in tuple(IssueKind):
                raise ValueError(f"issues[{i}].kind must be one of: {', '.join(IssueKind)}")
            if not str(it.get("text", "")).strip():
                raise ValueError(f"issues[{i}].text is empty")
            issues.append(ReviewIssue(it["severity"], it["kind"], it["text"], it.get("file", ""),
                                      it.get("suggestion", "")))
        suf = rep.get("sufficiency") or {}
        for k in SUFFICIENCY_KEYS:
            if suf.get(k) not in tuple(Sufficiency):
                raise ValueError(f"sufficiency.{k} must be 'sufficient' or 'insufficient' (are the planned {k} "
                                 "sufficient for the paper?)")
        if Sufficiency.INSUFFICIENT in (suf[k] for k in SUFFICIENCY_KEYS) and \
                not any(it.kind == IssueKind.SUFFICIENCY for it in issues):
            raise ValueError("If the results are 'insufficient', state what is missing in a kind='sufficiency' issue.")
        n_major = sum(it.severity == "major" for it in issues)
        if n_major and rep["verdict"] == Verdict.PROCEED_TO_MAIN:
            raise ValueError("Cannot say 'proceed_to_main' with a major issue: major issues are fixed before the "
                             "main training.")
        if n_major and rep["verdict"] == Verdict.PROCEED_TO_CODING:
            raise ValueError("Cannot say 'proceed_to_coding' with a major issue: major design issues are fixed "
                             "before coding.")
        if rep["verdict"] == Verdict.NEEDS_FIXES and not issues:
            raise ValueError("'needs_fixes' requires at least one issue.")
        return cls(rep["verdict"], rep.get("summary", ""), suf, tuple(issues))


class ExperimentPipeline:
    """The engineer <-> reviewer state machine of one manuscript's experiment."""

    def __init__(self, db: Database, workspace: AppWorkspace | None = None):
        self.db = db
        self.workspace = workspace or AppWorkspace(db)
        self._transitions: dict[Phase, Callable[[int], bool]] = {
            Phase.DESIGN: self._leave_design,
            Phase.DESIGN_REVIEW: self._leave_design_review,
            Phase.BUILD: self._leave_build,
            Phase.REVIEW: self._leave_review,
            Phase.FIX: self._leave_fix,
            Phase.MAIN: self._leave_main,
            Phase.DONE: self._leave_done,
            Phase.REQUEST: self._leave_request,
        }

    # ── state ──
    @property
    def phase(self) -> Phase:
        return Phase(self.db.get_meta("exp_phase") or Phase.DESIGN)

    @property
    def cycle(self) -> int:
        return int(self.db.get_meta("exp_cycle") or "1")

    @property
    def first_cycle(self) -> int:
        """First review cycle of the current loop: 1 for the main loop, later for an experiment request."""
        return int(self.db.get_meta("exp_loop_start") or "1")

    @property
    def last_cycle(self) -> int:
        """Last review cycle of the current loop; after its fixes the pipeline goes to the main training."""
        return int(self.db.get_meta("exp_loop_end") or str(MAX_CYCLES))

    @property
    def in_request_loop(self) -> bool:
        return self.first_cycle > 1

    @property
    def issue_cycle(self) -> int:
        """Cycle of the issues under review/answer: 0 during the design review and the following build."""
        return DESIGN_CYCLE if self.phase in (Phase.DESIGN, Phase.DESIGN_REVIEW, Phase.BUILD) else self.cycle

    @property
    def is_active(self) -> bool:
        """Has the pipeline started but not reached the main training (writing waits meanwhile)?"""
        ph = self.db.get_meta("exp_phase")
        return bool(ph) and ph != Phase.DONE

    def _set(self, phase: Phase, cycle: int | None = None) -> None:
        with self.db.transaction():
            self.db.set_meta("exp_phase", phase)
            if cycle is not None:
                self.db.set_meta("exp_cycle", str(cycle))

    def last_ok_run(self, mode: str, sha: str | None = None) -> sqlite3.Row | None:
        q, args = "SELECT * FROM runs WHERE mode=? AND status='ok'", [mode]
        if sha is not None:
            q += " AND code_sha=?"
            args.append(sha)
        return self.db.execute(q + " ORDER BY id DESC LIMIT 1", args).fetchone()

    def current_pilot(self) -> sqlite3.Row | None:
        """The successful pilot of the current code (requires a successful smoke test of the same code)."""
        sha = self.workspace.code_sha()
        if not self.last_ok_run("smoke", sha):
            return None
        return self.last_ok_run("pilot", sha)

    def _reviews_in(self, cycle: int) -> int:
        return self.db.execute("SELECT COUNT(*) AS n FROM code_reviews WHERE cycle=?", (cycle,)).fetchone()["n"]

    def _has_issues(self, cycle: int, open_only: bool = False) -> bool:
        q = "SELECT 1 FROM code_issues WHERE cycle=?" + (" AND status='open'" if open_only else "") + " LIMIT 1"
        return self.db.execute(q, (cycle,)).fetchone() is not None

    # ── design document ──
    def design_problems(self) -> list[str]:
        if not (self.workspace.root / DESIGN_FILE).is_file():
            return [f"{DESIGN_FILE} does not exist"]
        secs = markdown_sections(self.workspace.read_document(DESIGN_FILE))
        probs = [f"section '{s}' is missing or empty" for s in DESIGN_SECTIONS if len(secs.get(s, "")) < 20]
        gap = secs.get(DESIGN_SECTIONS[0], "")
        cited = set(re.findall(_NOTE_ID, " ".join(secs.values())))
        known = {r["id"] for r in self.db.execute("SELECT id FROM notes")}
        if cited - known:
            probs.append("unknown note id: " + ", ".join(sorted(cited - known)))
        # The gap always rests on the literature: without any notes an unsourced "gap" is not accepted either.
        if not known:
            probs.append(f"no literature notes: '{DESIGN_SECTIONS[0]}' must rest on notes "
                         "(first: manuscript run research)")
        elif not re.search(_NOTE_ID, gap):
            probs.append(f"'{DESIGN_SECTIONS[0]}' does not rest on literature notes [N-xxxx] (search_notes)")
        return probs

    def gate_problems(self, mode: str) -> list[str]:
        """Why a run of this mode may not start now. Order: design -> design review -> smoke -> pilot ->
        (code-review loop) -> main, each step successful with the same code."""
        ph = self.phase
        if mode == "prepare":  # the design (reviewed) names the data; downloading is not part of the run order
            if ph in (Phase.DESIGN, Phase.DESIGN_REVIEW):
                return [f"design review not finished (phase: {ph}); the data named in {DESIGN_FILE} is fetched "
                        "after it"]
            return []
        if mode == "smoke":
            probs = self.design_problems()
            out = [f"design document incomplete ({DESIGN_FILE}): " + "; ".join(probs)] if probs else []
            if ph in (Phase.DESIGN, Phase.DESIGN_REVIEW):  # no code runs before the design passes review
                out.append(f"design review not finished (phase: {ph}); coding comes after it")
            return out
        if mode == "pilot":
            if self.last_ok_run("smoke", self.workspace.code_sha()):
                return []
            return ["no successful smoke test with this code (if the code changed, first mode='smoke')"]
        probs = []
        if not self.current_pilot():
            probs.append("no successful smoke test + pilot with this code (if the code changed: smoke, then pilot)")
        if ph not in (Phase.MAIN, Phase.DONE):
            probs.append(f"review loop not finished (phase: {ph}); the main training comes after the reviewers' "
                         f"approval or after the fixes of cycle {self.last_cycle}")
        if issues := self.unreviewed_major_issues():
            probs.append(f"{len(issues)} major issues of the last review cycle were not re-reviewed; the user approves "
                         "the main training first (manuscript app approve | manuscript app rereview)")
        return probs

    # ── transitions ──
    def advance(self) -> Phase:
        """Advance the phase from the database state; returns the new phase."""
        for _ in range(len(Phase)):  # several transitions may be satisfied at once
            leave = self._transitions.get(self.phase)
            if leave is None or not leave(self.cycle):
                break
        return self.phase

    def _leave_design(self, cycle: int) -> bool:
        if self.design_problems():
            return False
        self.workspace.snapshot_code(_snapshot_name(DESIGN_CYCLE))
        self._set(Phase.DESIGN_REVIEW)
        return True

    def _leave_design_review(self, cycle: int) -> bool:
        if self._reviews_in(DESIGN_CYCLE) < len(CODE_REVIEW_PREFIX):
            return False
        self._set(Phase.BUILD)  # the issues (if any) are answered in build
        return True

    def _leave_build(self, cycle: int) -> bool:
        if self.design_problems() or self._has_issues(DESIGN_CYCLE, open_only=True) or not self.current_pilot():
            return False
        self.workspace.snapshot_code(_snapshot_name(1))
        self._set(Phase.REVIEW, 1)
        return True

    def _leave_review(self, cycle: int) -> bool:
        if self._reviews_in(cycle) < len(CODE_REVIEW_PREFIX):
            return False
        self._set(Phase.FIX if self._has_issues(cycle) else Phase.MAIN)
        return True

    def _leave_fix(self, cycle: int) -> bool:
        if self._has_issues(cycle, open_only=True) or not self.current_pilot():
            return False
        rereview = self.db.execute("SELECT 1 FROM code_reviews WHERE cycle=? AND verdict=? LIMIT 1",
                                   (cycle, Verdict.NEEDS_FIXES)).fetchone()
        if rereview and cycle < self.last_cycle:
            self.workspace.snapshot_code(_snapshot_name(cycle + 1))
            self._set(Phase.REVIEW, cycle + 1)
        else:
            self._set(Phase.MAIN)
        return True

    def _leave_main(self, cycle: int) -> bool:
        run = self.last_ok_run("main", self.workspace.code_sha())
        if not run:
            return False
        if not self.in_request_loop:  # a request opened during a request loop waits for its own loop
            self._close_folded_tasks(run["id"])
        self._set(Phase.DONE)
        return True

    def open_requests(self, include_claimed: bool = False) -> list[sqlite3.Row]:
        statuses = ("open", "claimed") if include_claimed else ("open",)
        return self.db.execute(
            f"SELECT * FROM tasks WHERE role='engineer' AND status IN ({','.join('?' * len(statuses))}) ORDER BY id",
            statuses).fetchall()

    def _leave_done(self, cycle: int) -> bool:
        requests = self.open_requests()
        if not requests:
            return False
        new = cycle + 1
        self.workspace.snapshot_code(_request_snapshot_name(new))
        with self.db.transaction():
            self.db.set_meta("exp_phase", Phase.REQUEST)
            self.db.set_meta("exp_cycle", str(new))
            self.db.set_meta("exp_loop_start", str(new))
            self.db.set_meta("exp_loop_end", str(new))   # a request gets a single review cycle
            self.db.set_meta("exp_request_sha", self.workspace.code_sha())
            self.db.set_meta("exp_request_from", str(requests[0]["id"]))
        return True

    def _leave_request(self, cycle: int) -> bool:
        if self.open_requests(include_claimed=True):
            return False
        if self.workspace.code_sha() == self.db.get_meta("exp_request_sha"):
            self._set(Phase.DONE)  # answered without a code change (e.g. from existing results): nothing to run
            return True
        if not self.current_pilot():
            return False
        self.workspace.snapshot_code(_snapshot_name(cycle))
        self._set(Phase.REVIEW)
        return True

    def request_tasks(self) -> list[sqlite3.Row]:
        """The experiment requests handled in the current request loop."""
        start = int(self.db.get_meta("exp_request_from") or "0")
        return self.db.execute("SELECT id, payload, status, result FROM tasks WHERE role='engineer' AND kind=? "
                               "AND id>=? ORDER BY id", (REQUEST_TASK_KIND, start)).fetchall()

    # ── main-training approval and engineer session limit ──
    def unreviewed_major_issues(self) -> list[sqlite3.Row]:
        """Major issues of the loop's last cycle: fixed or declined, but no reviewer saw the fix. The main training
        (hours of GPU time) waits for the user's approval while there are any."""
        rows = self.db.execute("SELECT id, status, text, response FROM code_issues WHERE cycle=? AND severity='major' "
                               "ORDER BY rowid", (self.cycle,)).fetchall()
        pending = main_approval_pending(self.phase, self.cycle, self.last_cycle,
                                        self.db.get_meta("exp_main_approved"), bool(rows))
        return rows if pending else []

    def approve_main(self) -> str:
        if not self.unreviewed_major_issues():
            raise ValueError(f"Nothing to approve (phase: {self.phase}).")
        with self.db.transaction():
            self.db.set_meta("exp_main_approved", str(self.cycle))
        return (f"Main training approved (cycle {self.cycle}); next: manuscript run experiment --go (or manuscript "
                "auto).")

    def extend_review(self) -> str:
        """One more review cycle for the last cycle's fixes, instead of approving them unseen."""
        if not self.unreviewed_major_issues():
            raise ValueError(f"No unreviewed major issues (phase: {self.phase}); no extra cycle is needed.")
        new = self.cycle + 1
        self.workspace.snapshot_code(_snapshot_name(new))
        with self.db.transaction():
            self.db.set_meta("exp_loop_end", str(new))
            self.db.set_meta("exp_phase", Phase.REVIEW)
            self.db.set_meta("exp_cycle", str(new))
        return f"Review cycle {new} opened; next: manuscript run experiment --go (or manuscript auto)."

    def _session_key(self) -> str:
        return engineer_session_key(self.phase, self.cycle)

    def engineer_sessions(self) -> int:
        return int(self.db.get_meta(self._session_key()) or "0")

    def count_engineer_round(self, engineer_ran: bool) -> None:
        """One experiment stage with engineer sessions = one round (several requests run in the same round)."""
        if engineer_ran and self.phase in ENGINEER_PHASES:
            with self.db.transaction():
                self.db.set_meta(self._session_key(), str(self.engineer_sessions() + 1))

    def session_limit_reached(self) -> bool:
        return self.phase in ENGINEER_PHASES and self.engineer_sessions() >= MAX_ENGINEER_SESSIONS

    def _close_folded_tasks(self, run_id: str) -> None:
        """Experiment requests opened before the main training (e.g. the planner's plan) were folded into the design."""
        started = self.db.execute("SELECT started FROM runs WHERE id=?", (run_id,)).fetchone()["started"]
        with self.db.transaction():
            self.db.execute("UPDATE tasks SET status='done', result=?, updated=datetime('now') "
                            "WHERE role='engineer' AND status='open' AND created<=?",
                            (f"folded into the experiment pipeline; main run {run_id}", started))

    def next_step(self) -> str:
        if issues := self.unreviewed_major_issues():
            return (f"the last review cycle's {len(issues)} major issues were not re-reviewed: check them (manuscript "
                    "app reviews), then approve the main training (manuscript app approve) or open one more review "
                    "cycle (manuscript app rereview)")
        return NEXT_STEPS[self.phase].format(cycle=self.cycle, max=self.last_cycle)

    # ── review packages ──
    def _run_outputs(self, run: sqlite3.Row, limit: int = 2500) -> str:
        out = self.workspace.run_output_dir(run["id"])
        parts = []
        for p in sorted(out.rglob("*")) if out.is_dir() else []:
            if not p.is_file():
                continue
            rel = p.relative_to(out).as_posix()
            if p.suffix.lower() in _RUN_TEXT_EXT:
                t = p.read_text(encoding="utf-8", errors="replace")
                parts.append(f"### {rel}\n{t[:limit]}" + ("\n...(truncated)" if len(t) > limit else ""))
            else:
                parts.append(f"### {rel} ({p.stat().st_size} bytes; image: its data is in the .csv of the same name)")
        return "\n".join(parts) or "(no outputs)"

    def _issue_history(self, cycle: int, reviewer: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM code_issues WHERE cycle=? AND reviewer=? ORDER BY rowid",
                               (cycle, reviewer)).fetchall()

    @staticmethod
    def _format_answered(rows: list[sqlite3.Row]) -> str:
        return "\n".join(f"{r['id']} [{r['severity']}/{r['kind']}] {r['text']}\n  -> {r['status']}: {r['response']}"
                         for r in rows)

    def review_package(self, reviewer: str) -> str:
        if self.phase == Phase.DESIGN_REVIEW:
            return self.design_package()
        if self.phase != Phase.REVIEW:
            return f"No code review right now (phase: {self.phase})."
        cyc, ws = self.cycle, self.workspace
        pilot = self.current_pilot()
        smoke = self.last_ok_run("smoke", ws.code_sha())
        lines = [f"CODE REVIEW - cycle {cyc}/{self.last_cycle} (before the main training). Paper: "
                 f"{self.db.get_meta('title')}",
                 f"Brief: {self.db.get_meta('brief')[:1500]}",
                 f"--- {TASK_FILE} ---\n{ws.read_document(TASK_FILE)[:2500]}",
                 f"--- {DESIGN_FILE} ---\n{ws.read_document(DESIGN_FILE)[:6000]}",
                 "--- Code files (read them with read_app_file) ---\n" + "\n".join(ws.relative_code_files())]
        if smoke:
            lines.append(f"--- Smoke test {smoke['id']}: ok, {smoke['seconds']} s ---")
        if pilot:
            log = Path(pilot["log"]).read_text(encoding="utf-8", errors="replace") if pilot["log"] else ""
            lines.append(f"--- PILOT {pilot['id']}: {pilot['script']} {' '.join(json.loads(pilot['args']))}, "
                         f"{pilot['seconds']} s (short run: the numbers are an early indicator of the main result) ---\n"
                         f"End of the log:\n{log[-2500:]}\nPilot outputs:\n{self._run_outputs(pilot)}")
        if cyc > self.first_cycle:
            lines.append(f"--- Issues of cycle {cyc - 1} and the engineer's answers ---\n"
                         + self._format_answered(self._issue_history(cyc - 1, reviewer)))
            lines.append("--- Code diff (previous cycle -> now) ---\n" + self.code_diff(_snapshot_name(cyc - 1)))
        elif self.in_request_loop:
            lines.append("--- Experiment requests of this cycle (review only what they changed) ---\n" + "\n".join(
                f"#{t['id']} {t['payload']}\n  -> {t['status']}: {t['result'] or '-'}" for t in self.request_tasks()))
            lines.append("--- Code diff (main training -> now) ---\n" + self.code_diff(_request_snapshot_name(cyc)))
        else:
            prev = self._issue_history(DESIGN_CYCLE, reviewer)
            if prev:  # check against the code whether the design issues were addressed
                lines.append("--- Issues of the design review and the engineer's answers ---\n"
                             + self._format_answered(prev))
        return "\n\n".join(lines)

    def design_package(self) -> str:
        """Design review before coding: brief, TASK.md, DESIGN.md and the literature notes the design cites."""
        ws = self.workspace
        design = ws.read_document(DESIGN_FILE)
        ids = sorted(set(re.findall(_NOTE_ID, design)))
        notes = self.db.execute(f"SELECT id, claim, quote FROM notes WHERE id IN ({','.join('?' * len(ids))})",
                                ids).fetchall() if ids else []
        return "\n\n".join([
            f"DESIGN REVIEW (before coding, single round). Paper: {self.db.get_meta('title')}",
            f"Brief: {self.db.get_meta('brief')[:1500]}",
            f"--- {TASK_FILE} ---\n{ws.read_document(TASK_FILE)[:2500]}",
            f"--- {DESIGN_FILE} ---\n{design[:8000]}",
            "--- Literature notes cited in the design ---\n" + ("\n".join(
                f"{n['id']}: {n['claim']} - “{n['quote'][:300]}”" for n in notes) or "(none)"),
            "There is no code and no pilot yet: assess only the choice of method, the gap-method fit, the baselines, "
            "the data split and leakage prevention, metrics/seeds/statistical test and the sufficiency of the planned "
            "tables/figures.",
        ])

    def code_diff(self, snapshot: str, max_chars: int = 8000) -> str:
        ws = self.workspace
        snap = ws.snapshot_dir(snapshot)
        now = {f: (ws.root / f).read_text(encoding="utf-8", errors="replace").splitlines()
               for f in ws.relative_code_files()}
        old = {p.relative_to(snap).as_posix(): p.read_text(encoding="utf-8", errors="replace").splitlines()
               for p in snap.rglob("*") if p.is_file()} if snap.is_dir() else {}
        out = []
        for f in sorted(set(now) | set(old)):
            out += difflib.unified_diff(old.get(f, []), now.get(f, []), f"before/{f}", f"now/{f}", lineterm="", n=2)
        text = "\n".join(out) or "(code unchanged)"
        return text[:max_chars] + ("\n...(truncated)" if len(text) > max_chars else "")

    def read_app_file(self, path: str, start: int = 1, n_lines: int = 300) -> str:
        if path.replace("\\", "/") not in self.workspace.relative_code_files():
            raise ValueError(f"Not a readable code file: {path}. List: get_code_review_package.")
        lines = (self.workspace.root / path).read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(start))
        n = max(20, min(int(n_lines), 800))
        chunk = lines[start - 1:start - 1 + n]
        tail = f"\n...(lines {start}-{start + len(chunk) - 1} of {len(lines)})" if len(lines) > len(chunk) else ""
        return "\n".join(f"{i:4d} {ln}" for i, ln in enumerate(chunk, start)) + tail

    # ── reviewer and engineer actions ──
    def submit_code_review(self, reviewer: str, report_json: str) -> str:
        if reviewer not in CODE_REVIEW_PREFIX:
            raise ValueError("Reviewers only.")
        design = self.phase == Phase.DESIGN_REVIEW
        if self.phase != Phase.REVIEW and not design:
            raise ValueError(f"No code review right now (phase: {self.phase}).")
        rep = CodeReviewReport.parse(report_json, design)
        cyc = DESIGN_CYCLE if design else self.cycle
        pilot = None if design else self.current_pilot()
        sha = self.workspace.code_sha()
        with self.db.transaction():
            if self.db.execute("SELECT 1 FROM code_reviews WHERE cycle=? AND reviewer=?",
                               (cyc, reviewer)).fetchone():
                raise ValueError("You already submitted a review for this cycle.")
            self.db.execute("INSERT INTO code_reviews(cycle, reviewer, verdict, summary, sufficiency, raw, pilot_run, "
                            "code_sha) VALUES(?,?,?,?,?,?,?,?)",
                            (cyc, reviewer, rep.verdict, rep.summary, json.dumps(rep.sufficiency, ensure_ascii=False),
                             report_json, pilot["id"] if pilot else None, sha))
            ids = []
            for it in rep.issues:
                iid = self.db.next_id("code_issues", CODE_REVIEW_PREFIX[reviewer], 0)
                self.db.execute("INSERT INTO code_issues(id, cycle, reviewer, severity, kind, file, text, suggestion) "
                                "VALUES(?,?,?,?,?,?,?,?)",
                                (iid, cyc, reviewer, it.severity, it.kind, it.file, it.text, it.suggestion))
                ids.append(iid)
        label = "design review" if design else f"cycle {cyc}"
        return f"ok {label}: {rep.verdict}, {len(ids)} issues ({', '.join(ids) or '-'})"

    def list_code_issues(self, status: str | None = "open") -> str:
        cyc = self.issue_cycle
        q, args = "SELECT * FROM code_issues WHERE cycle=?", [cyc]
        if status:
            q += " AND status=?"
            args.append(status)
        rows = self.db.execute(q + " ORDER BY rowid", args).fetchall()
        revs = self.db.execute("SELECT reviewer, verdict, summary, sufficiency FROM code_reviews WHERE cycle=?",
                               (cyc,)).fetchall()
        title = ("Design review (before coding)" if cyc == DESIGN_CYCLE
                 else f"Code review cycle {cyc}/{self.last_cycle}")
        head = [f"{title}:"] + [
            f"  {r['reviewer']}: {r['verdict']} | sufficiency {r['sufficiency']} | {r['summary'][:300]}" for r in revs]
        body = [f"{r['id']} [{r['severity']}/{r['kind']}] {r['file'] or '-'}: {r['text']}"
                + (f"\n  suggestion: {r['suggestion']}" if r["suggestion"] else "")
                + (f"\n  -> {r['status']}: {r['response']}" if r["status"] != "open" else "") for r in rows]
        return "\n".join(head + (body or ["(no issues)"]))

    def respond_code_issue(self, issue_id: str, response: str, action: str) -> str:
        if action not in ("fixed", "declined"):
            raise ValueError("action: fixed (fixed in the code) | declined (not applied, with reasons)")
        row = self.db.execute("SELECT * FROM code_issues WHERE id=?", (issue_id,)).fetchone()
        if not row:
            raise ValueError(f"No such issue: {issue_id}")
        ph, cyc = self.phase, self.cycle
        if not ((ph == Phase.FIX and row["cycle"] == cyc) or (ph == Phase.BUILD and row["cycle"] == DESIGN_CYCLE)):
            raise ValueError(f"{issue_id} cannot be answered now (phase: {ph}, cycle {cyc}).")
        words = len(response.split())
        if action == "declined" and words < MIN_DECLINE_WORDS:
            raise ValueError(f"For a declined issue write an evidence-based reason of at least {MIN_DECLINE_WORDS} "
                             "words.")
        if action == "fixed" and words < 5:
            raise ValueError("Say what you changed, in which file and how.")
        with self.db.transaction():
            self.db.execute("UPDATE code_issues SET status=?, response=? WHERE id=?",
                            (action, response.strip(), issue_id))
        return "ok"

    def status_text(self) -> str:
        ph, cyc = self.phase, self.cycle
        probs = self.design_problems()
        pilot = self.current_pilot()
        lines = [f"Experiment pipeline: {ph} (review cycle {cyc}/{self.last_cycle})",
                 f"Design ({DESIGN_FILE}): " + ("complete" if not probs else "; ".join(probs)),
                 "Smoke+pilot with the current code: " + (pilot["id"] if pilot else "none"),
                 "Next step: " + self.next_step()]
        if ph in (Phase.REVIEW, Phase.FIX, Phase.DESIGN_REVIEW) or (ph == Phase.BUILD and self._reviews_in(DESIGN_CYCLE)):
            lines.append(self.list_code_issues(None))
        return "\n".join(lines)
