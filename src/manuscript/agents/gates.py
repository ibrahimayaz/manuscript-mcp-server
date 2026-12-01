"""Stage gates: conditions checked before a stage starts sessions, so no tokens are spent on work that would be
thrown away. Each gate returns the blocking message lines (empty: go)."""

from __future__ import annotations

from typing import Callable

from manuscript.experiment.documents import TASK_FILE, TASK_GOAL_HEADING
from manuscript.experiment.pipeline import MAX_ENGINEER_SESSIONS, ExperimentPipeline, Phase
from manuscript.experiment.workspace import AppWorkspace
from manuscript.mcp_server.services import ReviewDecision, abstract_blockers, has_user_data
from manuscript.profiles import article_types
from manuscript.profiles.project_settings import missing_settings
from manuscript.publishing.choices import SubmissionChoices
from manuscript.publishing.freshness import Freshness, abstract_status
from manuscript.quality import xref
from manuscript.results import ResultsFolder
from manuscript.storage.database import Database

SETTINGS_STAGES = ("plan", "research", "write")
LITERATURE_STAGES = ("plan", "research")
TEXT_STAGES = ("respond", "revise", "write")   # wait for pending experiment requests


def last_decision(db: Database) -> str:
    row = db.execute("SELECT decision FROM decisions ORDER BY round DESC LIMIT 1").fetchone()
    return row["decision"] if row else ""


def copyedit_allowed(db: Database) -> bool:
    """Copyediting happens once the content is final: the last editor decision must be 'accept'."""
    return last_decision(db) == ReviewDecision.ACCEPT


def experiment_blockers(db: Database) -> list[str]:
    """The experiment pipeline follows topic -> plan -> literature -> gap: the design does not start without them."""
    out = []
    if not db.execute("SELECT 1 FROM sections LIMIT 1").fetchone():
        out.append("no outline (planner: set_outline)")
    if not db.get_meta("brief").strip():
        out.append("no brief (planner: set_brief)")
    if not db.execute("SELECT 1 FROM notes WHERE verified=1 LIMIT 1").fetchone():
        out.append("no verified literature note; the research gap rests on notes (manuscript run research --go)")
    ws = AppWorkspace(db)
    task_path = ws.ensure() / TASK_FILE
    has_request = db.execute("SELECT 1 FROM tasks WHERE role='engineer' AND status='open' LIMIT 1").fetchone()
    if len(ws.task_goal()) < 20 and not has_request:
        out.append(f"no app topic: fill the '{TASK_GOAL_HEADING}' section in {task_path} "
                   "(or let the planner send an experiment plan with request_experiment)")
    return out


Gate = Callable[["StageGates", str, bool], list[str]]
_GATES: dict[str, list[Gate]] = {}


def _gate(*stages: str) -> Callable[[Gate], Gate]:
    """Registers a gate for stages; gates of a stage run in registration order."""
    def deco(fn: Gate) -> Gate:
        for s in stages:
            _GATES.setdefault(s, []).append(fn)
        return fn
    return deco


class StageGates:
    def __init__(self, db: Database):
        self.db = db

    @property
    def round(self) -> int:
        return int(self.db.get_meta("round", "1"))

    def round_decision(self) -> str | None:
        row = self.db.execute("SELECT decision FROM decisions WHERE round=?", (self.round,)).fetchone()
        return row["decision"] if row else None

    def review_count(self) -> int:
        return self.db.execute("SELECT COUNT(DISTINCT reviewer) AS n FROM reviews WHERE round=?",
                               (self.round,)).fetchone()["n"]

    def settings(self, stage: str) -> list[str]:
        """User choices needed before planning, searching and writing (not bypassed by --force)."""
        if stage not in SETTINGS_STAGES:
            return []
        missing = missing_settings(self.db, literature=stage in LITERATURE_STAGES)
        if not missing:
            return []
        return [f"[{stage}] The user must choose first: {', '.join(missing)}. "
                "Planning, screening and writing follow these choices."]

    def check(self, stage: str, force: bool) -> list[str]:
        for gate in _GATES.get(stage, ()):
            if lines := gate(self, stage, force):
                return lines
        return []


@_gate("write")
def _experiment_unfinished(g: StageGates, stage: str, force: bool) -> list[str]:
    if force:
        return []
    pipeline = ExperimentPipeline(g.db)
    if pipeline.is_active:
        pipeline.advance()
    if not pipeline.is_active:
        return []
    return [f"[write] The experiment pipeline has not finished (phase: {pipeline.phase}); the results come after the "
            f"main training. Next step: {pipeline.next_step()} (or --force)."]


@_gate("write")
def _results_missing(g: StageGates, stage: str, force: bool) -> list[str]:
    if force:
        return []
    p = article_types.current_type(g.db)
    has_results = g.db.execute("SELECT 1 FROM sections WHERE kind='results' LIMIT 1").fetchone()
    if not (p and p.needs_data and has_results) or has_user_data(g.db):
        return []
    return [f"[write] {p.name}: the results are read only from the fixed results folder, but the folder has no "
            f"table, figure or output file: {ResultsFolder(g.db).ensure()}. Put your analysis code and results there "
            "(or --force)."]


@_gate("review")
def _round_already_decided(g: StageGates, stage: str, force: bool) -> list[str]:
    decided = g.round_decision()
    if force or not decided:
        return []
    # A revision decision increments the round; a decision in this round is 'accept' or 'reject': the process ended.
    return [f"[review] The editor already decided round {g.round} ('{decided}'); no new review round is opened. "
            "To run it anyway: --force."]


@_gate("review")
def _xref_errors(g: StageGates, stage: str, force: bool) -> list[str]:
    if force:
        return []
    errs = [f for f in xref.analyze(g.db) if f.severity == "error"]
    if not errs:
        return []
    return ([f"[review] The figure/table/equation check has {len(errs)} errors; not sent to the reviewers (no "
             "reviewer tokens on structural errors). See 'manuscript check', fix, or --force."]
            + [f"  {e.label}: {e.detail}" for e in errs[:10]])


@_gate("decide")
def _reports_missing(g: StageGates, stage: str, force: bool) -> list[str]:
    n = g.review_count()
    if force or n >= 2:
        return []
    return [f"[decide] Round {g.round} has {n}/2 reviewer reports; the editor cannot decide before both reports "
            "arrive. First: manuscript run review --go (or --force)."]


@_gate("revise")
def _decision_pending(g: StageGates, stage: str, force: bool) -> list[str]:
    # Reviewer issues reach the author only after the editor's decision: the editor weeds out needless ones.
    if force or not g.review_count() or g.round_decision():
        return []
    return [f"[revise] The round {g.round} reviewer reports are awaiting the editor's decision; no author tokens on "
            "requests that will be dismissed. First: manuscript run decide --go (or --force)."]


@_gate("abstract")
def _abstract_not_ready(g: StageGates, stage: str, force: bool) -> list[str]:
    if force:
        return []
    if not copyedit_allowed(g.db):
        return ["[abstract] The abstract is written LAST: the last editor decision is not 'accept' (the content may "
                "still change). To run it anyway: --force."]
    blockers = abstract_blockers(g.db)
    if not g.db.get_meta("abstract_words"):
        blockers.append("choose the abstract word count: manuscript abstract --words N")
    if not g.db.get_meta("keywords_range"):
        blockers.append("choose the keyword count: manuscript abstract --keywords 3-5")
    return ["[abstract] First: " + "; ".join(blockers)] if blockers else []


@_gate("cover")
def _cover_not_ready(g: StageGates, stage: str, force: bool) -> list[str]:
    blockers = []
    if not force and not copyedit_allowed(g.db):
        blockers.append("the last editor decision is not 'accept' (or --force)")
    if not SubmissionChoices.load(g.db).journal_chosen:
        blockers.append("choose the target journal and anonymity: manuscript submission")
    status = abstract_status(g.db)
    if status != Freshness.CURRENT:
        blockers.append(f"abstract {status}: run abstract")
    return ["[cover] First: " + "; ".join(blockers)] if blockers else []


@_gate("humanize", "copyedit")
def _language_edit_not_ready(g: StageGates, stage: str, force: bool) -> list[str]:
    """Language editing (humanize, then copyedit) happens on final content, the abstract included."""
    if force:
        return []
    if not copyedit_allowed(g.db):
        return [f"[{stage}] The last editor decision is not 'accept'; language editing while the content will "
                "change wastes tokens. To run it anyway: --force."]
    status = abstract_status(g.db)
    if status != Freshness.CURRENT:
        return [f"[{stage}] Abstract {status}: first 'run abstract' (the abstract is edited too). "
                "To run it anyway: --force."]
    return []


@_gate(*TEXT_STAGES)
def _experiment_requests_pending(g: StageGates, stage: str, force: bool) -> list[str]:
    if force:
        return []
    pipeline = ExperimentPipeline(g.db)
    pending = pipeline.open_requests(include_claimed=True)
    if pending:
        return ([f"[{stage}] {len(pending)} experiment requests are pending; writing text before their results "
                 "wastes tokens. First: manuscript run experiment --go (or --force)."]
                + [f"  #{t['id']} {t['payload'][:120]}" for t in pending])
    if stage != "write" and pipeline.in_request_loop and pipeline.is_active:
        return [f"[{stage}] An experiment request is still in the pipeline (phase: {pipeline.phase}); its results come "
                f"after its review and main run. Next step: {pipeline.next_step()} (or --force)."]
    return []


@_gate("experiment")
def _engineer_session_limit(g: StageGates, stage: str, force: bool) -> list[str]:
    if force or not g.db.get_meta("exp_phase"):
        return []
    pipeline = ExperimentPipeline(g.db)
    pipeline.advance()
    if not pipeline.session_limit_reached():
        return []
    return [f"[experiment] {pipeline.engineer_sessions()} engineer rounds ran in phase '{pipeline.phase}' (cycle "
            f"{pipeline.cycle}) without leaving it (limit {MAX_ENGINEER_SESSIONS}); look at the problem yourself: "
            "manuscript app status, manuscript app runs, manuscript app log RUN-xxxx. Fix it by hand, or allow one "
            "more round: manuscript run experiment --go --force."]


@_gate("experiment")
def _experiment_prerequisites(g: StageGates, stage: str, force: bool) -> list[str]:
    if force or ExperimentPipeline(g.db).phase != Phase.DESIGN:
        return []
    blockers = experiment_blockers(g.db)
    if not blockers:
        return []
    return ["[experiment] The experiment design comes after the topic, the plan and the literature. First: "
            + "; ".join(blockers) + " (or --force)."]


@_gate("respond")
def _decision_letter_missing(g: StageGates, stage: str, force: bool) -> list[str]:
    if g.db.get_meta("resp_round"):
        return []
    return ["[respond] The user must first load the decision letter: manuscript response start <decision.docx|pdf>"]
