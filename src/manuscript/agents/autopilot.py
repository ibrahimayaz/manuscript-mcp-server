"""Autopilot: a semi-autonomous pipeline. Picks the next stage from the database state and runs it WITHOUT asking:

    plan → research → experiment (data-driven types) → write in waves (body → cards → discussion → cards →
    introduction) → verify → [revise] → cards → review → decide → (revision: revise → verify → cards → review …)
    → 'accept' → [revise the remaining issues → verify] → abstract → humanize → copyedit → cover → done
    (export: you)

The stages' own gates (experiment order, review → decision → revision, abstract last …) still apply; the autopilot
only walks the order. The user can step in at any time:

    manuscript guide "text" [--stage write] [--once]   # appended to the prompts of the next sessions
    manuscript pause                                     # stops between stages; 'manuscript auto' resumes
    admin session (claude), manuscript run <stage>       # manual fixes; the autopilot continues from the state

Stop conditions: something only you can provide is missing (e.g. literature scope, app data), the total cost
ceiling, no progress twice in a row, the review round limit, the editor's 'reject', a pause request.
"""
from __future__ import annotations

import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable

from manuscript.agents.gates import experiment_blockers, last_decision
from manuscript.agents.orchestrator import run_stage
from manuscript.agents.planning import next_writing_wave, stale_cards
from manuscript.experiment.devices import DeviceManager
from manuscript.experiment.documents import DESIGN_FILE
from manuscript.experiment.pipeline import ExperimentPipeline, Phase
from manuscript.experiment.workspace import AppWorkspace
from manuscript.mcp_server.services import IssueKind, ReviewDecision, coverage_rows, has_user_data
from manuscript.profiles import article_types
from manuscript.profiles.project_settings import missing_settings
from manuscript.publishing.choices import SubmissionChoices
from manuscript.publishing.freshness import Freshness, abstract_status, cover_letter_status
from manuscript.storage.database import Database

STAGES = ("plan", "research", "experiment", "write", "cards", "verify", "revise", "review", "decide", "abstract",
          "humanize", "copyedit", "cover")
MAX_ROUNDS = 3          # at most this many review rounds (then stop: a human decides)
RESEARCH_ROUNDS = 3     # when the coverage threshold is not reached, at most this many search rounds, then warn and go on
REVISE_PER_ROUND = 3    # at most this many revision sessions per round (then open issues are left to the reviewers)
# (the experiment pipeline limits itself: MAX_CYCLES code-review cycles, MAX_ENGINEER_SESSIONS rounds per phase)
SKIPPABLE_ON_STALL = ("research", "revise", "cards", "humanize")
_JOB_LINE = re.compile(r"^#\d+ \S+/\S+ .*: exit -?\d+")


class AutoState(StrEnum):
    """Values of the `auto_state` meta key."""
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    DONE = "done"


@dataclass(frozen=True)
class Step:
    stage: str | None   # None: stop
    reason: str
    done: bool = False  # the pipeline is complete


def _sections(db: Database) -> list[sqlite3.Row]:
    return db.execute("SELECT id, status, text, card, kind, version, card_version FROM sections ORDER BY ord"
                      ).fetchall()


def _round(db: Database) -> int:
    return int(db.get_meta("round", "1") or 1)


def progress_sig(db: Database, app: bool = False) -> tuple:
    """Progress signature: unchanged after a stage means no work was done. A session's own task row and a failed
    run are not progress (otherwise a session that keeps failing would never stop). app: also the app's code and
    design document (the engineer's work happens in files)."""
    one = lambda sql: tuple(db.execute(sql).fetchone())  # noqa: E731
    sig = (
        one("SELECT COUNT(*) FROM tasks WHERE status='open'"),   # requests opened or closed
        one("SELECT COUNT(*), SUM(verified) FROM notes"),
        one("SELECT COUNT(*) FROM sources"),
        tuple((s["id"], s["status"], s["version"], s["card_version"]) for s in _sections(db)),
        one("SELECT COUNT(*) FROM reviews"), one("SELECT COUNT(*) FROM decisions"),
        one("SELECT COUNT(*) FROM code_reviews"), one("SELECT COUNT(*) FROM runs WHERE status='ok'"),
        one("SELECT COUNT(*), SUM(status='open') FROM issues"),
        one("SELECT COUNT(*), SUM(status='open') FROM code_issues"),
        tuple(db.get_meta(k) for k in ("round", "exp_phase", "exp_cycle", "abstract_version",
                                       "cover_letter_version", "brief")),
    )
    if app:
        ws = AppWorkspace(db)
        sig += (ws.code_sha(), ws.read_document(DESIGN_FILE))
    return sig


def needs_experiment(db: Database) -> bool:
    """Data-driven type (with a results section): the experiment pipeline; skipped when the user brought results."""
    p = article_types.current_type(db)
    if not p or not p.needs_data:
        return False
    if not db.execute("SELECT 1 FROM sections WHERE kind='results' LIMIT 1").fetchone():
        return False
    phase = db.get_meta("exp_phase")
    open_request = db.execute("SELECT 1 FROM tasks WHERE role='engineer' AND status='open' LIMIT 1").fetchone()
    if phase and phase != Phase.DONE:
        return True
    if phase == Phase.DONE:
        return bool(open_request)  # pipeline finished; only later experiment requests
    return bool(open_request) or not has_user_data(db)


class StepDecider:
    """The autopilot's state machine: the manuscript passes through DRAFTING, REVIEW (until 'accept') and
    FINISHING; each state is an ordered list of rules and the first rule that returns a step wins."""

    def __init__(self, db: Database, skip: set[str] | None = None, max_rounds: int = MAX_ROUNDS):
        self.db = db
        self.skip = skip or set()
        self.max_rounds = max_rounds
        self.sections = _sections(db)

    def decide(self) -> Step:
        decision = last_decision(self.db)
        rules = self._drafting_rules() + (
            [self._rejected] if decision == ReviewDecision.REJECT else
            self._finishing_rules() if decision == ReviewDecision.ACCEPT else
            self._review_rules())
        for rule in rules:
            if step := rule():
                return step
        raise AssertionError("the last rule always returns a step")

    # ── states ──
    def _drafting_rules(self) -> list[Callable[[], Step | None]]:
        return [self._settings, self._outline, self._research, self._experiment, self._cards_before_wave,
                self._write]

    def _review_rules(self) -> list[Callable[[], Step | None]]:
        # cards after the verify <-> revise loop: they are rewritten once, from the text the reviewers will read
        return [self._revise_drafts, self._verify, self._cards, self._review_round]

    def _finishing_rules(self) -> list[Callable[[], Step | None]]:
        # issues left open at 'accept' (minor requests) are revised and verified before the abstract is written
        return [self._revise_open_issues, self._verify, self._abstract, self._humanize, self._copyedit, self._cover,
                self._finished]

    # ── drafting ──
    def _settings(self) -> Step | None:
        missing = missing_settings(self.db, literature=True)
        return Step(None, "First choose these settings yourself: " + ", ".join(missing)) if missing else None

    def _outline(self) -> Step | None:
        if self.sections:
            return None
        return Step("plan", "no outline: the planner builds the outline, glossary and tasks")

    def _research(self) -> Step | None:
        if "research" in self.skip:
            return None
        deficit = [r for r in coverage_rows(self.db) if not r["ok"]]
        requests = self.db.execute("SELECT COUNT(*) AS n FROM tasks WHERE role='researcher' AND status='open'"
                                   ).fetchone()["n"]
        if not deficit and not requests:
            return None
        parts = [f"{len(deficit)} sections below the note threshold"] if deficit else []
        parts += [f"{requests} open source requests"] if requests else []
        return Step("research", "literature missing: " + ", ".join(parts))

    def _experiment(self) -> Step | None:
        if not needs_experiment(self.db):
            return None
        if not self.db.get_meta("exp_phase"):
            blockers = experiment_blockers(self.db)
            if blockers:
                return Step(None, "The experiment pipeline cannot start: " + "; ".join(blockers))
        pipeline = ExperimentPipeline(self.db)
        return Step("experiment", f"experiment pipeline ({pipeline.phase}): {pipeline.next_step()}")

    def _cards_before_wave(self) -> Step | None:
        """A later writing wave (discussion, introduction) reads the cards of the sections written before it."""
        if "cards" in self.skip or not next_writing_wave(self.sections):
            return None
        stale = stale_cards(self.sections)
        return Step("cards", f"{len(stale)} section cards for the next writing wave") if stale else None

    def _write(self) -> Step | None:
        wave = next_writing_wave(self.sections)
        if not wave:
            return None
        n = sum(s["status"] == "todo" for s in self.sections)
        ids = ", ".join(s["id"] for s in wave)
        return Step("write", f"{len(wave)} of {n} unwritten sections (writing wave: {ids})")

    # ── review loop ──
    def _rejected(self) -> Step:
        return Step(None, "The editor rejected the manuscript; you decide how to continue (manuscript scores, "
                          "manuscript issues).")

    def _issue_sections(self) -> set[str]:
        return {r["section_id"] for r in self.db.execute(
            "SELECT DISTINCT section_id FROM issues WHERE status='open' AND section_id IS NOT NULL AND kind!=?",
            (IssueKind.MEANING_RISK,))}

    def _drafts(self) -> list[str]:
        return [s["id"] for s in self.sections if s["status"] == "draft"]

    def _cards(self) -> Step | None:
        stale = stale_cards(self.sections)
        if stale and "cards" not in self.skip:
            return Step("cards", f"cards not up to date with the text: {', '.join(s['id'] for s in stale)}")
        return None

    def _revise_drafts(self) -> Step | None:
        # a draft in which the verifier found issues goes to the author first; once answered it is verified again
        flagged = [d for d in self._drafts() if d in self._issue_sections()]
        if "revise" not in self.skip and flagged:
            return Step("revise", f"sections with issues found in verification: {', '.join(flagged)}")
        return None

    def _verify(self) -> Step | None:
        issue_secs = self._issue_sections()
        unverified = [d for d in self._drafts() if d not in issue_secs]
        return Step("verify", f"{len(unverified)} sections not verified") if unverified else None

    def _open_issue_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) AS n FROM issues WHERE status='open' AND section_id IS NOT NULL "
                               "AND kind!=?", (IssueKind.MEANING_RISK,)).fetchone()["n"]

    def _revise_open_issues(self) -> Step | None:
        issues = self._open_issue_count()
        if issues and "revise" not in self.skip:
            return Step("revise", f"{issues} open issues (reviewers / verifier / your records)")
        return None

    def _review_round(self) -> Step:
        rnd = _round(self.db)
        n_rev = self.db.execute("SELECT COUNT(DISTINCT reviewer) AS n FROM reviews WHERE round=?",
                                (rnd,)).fetchone()["n"]
        if not n_rev:
            if step := self._revise_open_issues():
                return step
            # the limit stops a NEW round only: the last decision's revision above is still made
            if rnd > self.max_rounds:
                return Step(None, f"Review round limit reached ({self.max_rounds}); the last round's revision is "
                                  "done. Look at the last reports and decide yourself (or manuscript auto "
                                  "--max-rounds N).")
            return Step("review", f"round {rnd}: two reviewers assess the manuscript")
        if n_rev < 2:
            return Step("review", f"round {rnd}: {n_rev}/2 reviewer reports")
        return Step("decide", f"round {rnd}: editor decision")

    # ── finishing after 'accept' ──
    def _abstract(self) -> Step | None:
        status = abstract_status(self.db)
        return Step("abstract", f"abstract {status}") if status != Freshness.CURRENT else None

    def _humanize(self) -> Step | None:
        if "humanize" not in self.skip and self.db.get_meta("auto_humanize_round") != str(_round(self.db)):
            return Step("humanize", "signs of machine-written prose not removed yet")
        return None

    def _copyedit(self) -> Step | None:
        if self.db.get_meta("auto_copyedit_round") != str(_round(self.db)):
            return Step("copyedit", "copyediting not done")
        return None

    def _cover(self) -> Step | None:
        status = cover_letter_status(self.db)
        if SubmissionChoices.load(self.db).journal_chosen and status != Freshness.CURRENT:
            return Step("cover", f"cover letter {status}")
        return None

    def _finished(self) -> Step:
        note = "" if SubmissionChoices.load(self.db).journal_chosen else \
            " For the cover letter choose the target journal (manuscript submission), then manuscript auto."
        return Step(None, "Manuscript complete: 'accept', abstract and copyediting ready. Submission package: "
                          "manuscript export." + note, done=True)


@dataclass
class _RunState:
    last_round: int
    skip: set[str] = field(default_factory=set)
    stalls: Counter = field(default_factory=Counter)
    research_runs: int = 0
    revise_runs: int = 0


StageRunner = Callable[..., list[str]]


class Autopilot:
    def __init__(self, db: Database, budget_usd: float = 1.0, max_cost: float = 25.0, parallel: int = 3,
                 max_rounds: int = MAX_ROUNDS, pause_after: tuple[str, ...] = (), max_steps: int = 200,
                 out: Callable[[str], None] = print, runner: StageRunner = run_stage):
        """runner: runs one stage (`run_stage`; tests inject a fake)."""
        self.db = db
        self.budget_usd = budget_usd
        self.max_cost = max_cost
        self.parallel = parallel
        self.max_rounds = max_rounds
        self.pause_after = pause_after
        self.max_steps = max_steps
        self.out = out
        self.runner = runner

    def next_step(self, skip: set[str] | None = None) -> Step:
        return StepDecider(self.db, skip, self.max_rounds).decide()

    def request_pause(self) -> str:
        with self.db.transaction():
            self.db.set_meta("auto_pause", "1")
        return "Pause requested: the autopilot stops after the running stage. To continue: manuscript auto"

    def run(self) -> str:
        """Walks the pipeline without asking. Returns 'done' | 'paused' | 'stopped'."""
        with self.db.transaction():
            self.db.set_meta("auto_pause", "0")
        since = self.db.execute("SELECT COALESCE(MAX(id), 0) AS m FROM usage").fetchone()["m"]
        state = _RunState(last_round=_round(self.db))
        self.out(f"Autopilot started (${self.budget_usd} per session, total ceiling ${self.max_cost}, experiment GPU: "
                 f"{DeviceManager(self.db).selection().gpu}). Step in: manuscript guide \"…\", stop: manuscript pause")
        for _ in range(self.max_steps):
            if result := self._check_stop(since):
                return result
            if _round(self.db) != state.last_round:  # new review round: the revision skip is reset
                state.last_round, state.revise_runs = _round(self.db), 0
                state.skip.discard("revise")
            step = self.next_step(state.skip)
            if step.stage is None:
                final = AutoState.DONE if step.done else AutoState.STOPPED
                self._set_state(final, step.reason)
                self.out(("✔ " if step.done else "■ ") + step.reason)
                return final
            if result := self._run_step(step, state):
                return result
        self._set_state(AutoState.STOPPED, f"step limit ({self.max_steps})")
        return AutoState.STOPPED

    # ── helpers ──
    def _check_stop(self, since: int) -> str | None:
        if self.db.get_meta("auto_pause") == "1":
            self._set_state(AutoState.PAUSED, "paused by the user")
            self.out("⏸ Paused. To continue: manuscript auto")
            return AutoState.PAUSED
        spent = self._spent(since)
        if spent >= self.max_cost:
            return self._stop(f"Total cost ceiling reached (${spent:.2f} ≥ ${self.max_cost}); continue: manuscript "
                              "auto --max-cost N")
        return None

    def _run_step(self, step: Step, state: _RunState) -> str | None:
        if step.stage == "abstract":
            for m in self._ensure_abstract_settings():
                self.out("  · " + m)
        self._set_state(AutoState.RUNNING, f"{step.stage}: {step.reason}")
        self.out(f"[{time.strftime('%H:%M:%S')}] ▶ {step.stage}: {step.reason}")
        app = step.stage == "experiment"
        before = progress_sig(self.db, app)
        lines = self.runner(self.db, step.stage, parallel=self.parallel, dry_run=False, budget_usd=self.budget_usd)
        for line in lines:
            self.out("    " + line)
        ran = any(_JOB_LINE.match(x) for x in lines)
        self._record_stage(step.stage, ran, state)
        if not ran:
            # the stage stopped at its own gate (e.g. missing data) or found nothing to do: a human is needed
            return self._stop(f"stage {step.stage} did not run: " + (lines[0] if lines else "no output"))
        if progress_sig(self.db, app) == before:
            state.stalls[step.stage] += 1
            if step.stage in SKIPPABLE_ON_STALL:
                state.skip.add(step.stage)
                self.out(f"  ! {step.stage} made no progress; this stage is skipped and the pipeline continues")
            elif state.stalls[step.stage] >= 2:
                return self._stop(f"{step.stage} made no progress twice in a row; inspect the state (manuscript "
                                  "status, manuscript issues) and resume with manuscript auto")
        else:
            state.stalls[step.stage] = 0
        if step.stage == "research" and state.research_runs >= RESEARCH_ROUNDS and "research" not in state.skip:
            state.skip.add("research")
            self.out(f"  ! after {RESEARCH_ROUNDS} search rounds the coverage threshold may still be missed; "
                     "continuing with a warning (manuscript coverage)")
        if step.stage in self.pause_after:
            with self.db.transaction():
                self.db.set_meta("auto_pause", "0")
            self._set_state(AutoState.PAUSED, f"pause after {step.stage} (--pause-after)")
            self.out(f"⏸ '{step.stage}' finished, pausing as requested. Inspect; continue: manuscript auto")
            return AutoState.PAUSED
        return None

    def _record_stage(self, stage: str, ran: bool, state: _RunState) -> None:
        if stage in ("humanize", "copyedit") and ran:
            with self.db.transaction():
                self.db.set_meta(f"auto_{stage}_round", str(_round(self.db)))
        if stage == "research":
            state.research_runs += 1
        if stage == "revise":
            state.revise_runs += 1
            if state.revise_runs >= REVISE_PER_ROUND:
                state.skip.add("revise")
                self.out(f"  ! {REVISE_PER_ROUND} revision sessions done this round; the remaining open issues are "
                         "left to the reviewers")

    def _stop(self, msg: str) -> str:
        self._set_state(AutoState.STOPPED, msg)
        self.out("■ " + msg)
        return AutoState.STOPPED

    def _spent(self, since_id: int) -> float:
        row = self.db.execute("SELECT SUM(cost_usd) AS c FROM usage WHERE id>? AND tool LIKE 'session:%'",
                              (since_id,)).fetchone()
        return float(row["c"] or 0.0)

    def _ensure_abstract_settings(self) -> list[str]:
        """Without a chosen abstract word count and keyword count, the article type's defaults are saved (no asking)."""
        msgs = []
        with self.db.transaction():
            if not self.db.get_meta("abstract_words"):
                n = article_types.abstract_rules(self.db)["type_default_words"]
                self.db.set_meta("abstract_words", str(n))
                msgs.append(f"abstract word limit was not chosen: the type default {n} was saved")
            if not self.db.get_meta("keywords_range"):
                self.db.set_meta("keywords_range", "3-5")
                msgs.append("keyword count was not chosen: 3-5 was saved")
        return msgs

    def _set_state(self, state: str, msg: str) -> None:
        with self.db.transaction():
            self.db.set_meta("auto_state", state)
            self.db.set_meta("auto_msg", msg[:500])
