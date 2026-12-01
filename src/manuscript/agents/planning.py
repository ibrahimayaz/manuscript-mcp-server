"""Stage -> jobs. Each stage has its own planner, registered by name; jobs are derived from the database state."""

from __future__ import annotations

import sqlite3
from typing import Callable

from manuscript.agents.jobs import Job
from manuscript.agents.prompts import PROMPTS, reference_budget_note
from manuscript.experiment.pipeline import DESIGN_CYCLE, ExperimentPipeline, Phase
from manuscript.mcp_server.services import IssueKind, coverage_rows, writing_wave
from manuscript.profiles.citation import ref_budget
from manuscript.storage.database import Database

REVIEWERS = ("reviewer1", "reviewer2")
APP_PAYLOAD = "app"             # tasks.payload of engineer design/build jobs
DESIGN_PAYLOAD = "design"       # tasks.payload of design review jobs

StagePlan = Callable[["StagePlanner"], list[Job]]
_PLANNERS: dict[str, StagePlan] = {}


def _stage(name: str) -> Callable[[StagePlan], StagePlan]:
    def deco(fn: StagePlan) -> StagePlan:
        _PLANNERS[name] = fn
        return fn
    return deco


class StagePlanner:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def stages() -> tuple[str, ...]:
        return tuple(_PLANNERS)

    def plan(self, stage: str) -> list[Job]:
        try:
            planner = _PLANNERS[stage]
        except KeyError:
            raise ValueError(f"Unknown stage: {stage}") from None
        return planner(self)

    # ── shared queries ──
    @property
    def round(self) -> int:
        return int(self.db.get_meta("round", "1"))

    def sections(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT id, status, text, card, kind, version, card_version FROM sections ORDER BY ord"
                               ).fetchall()

    def open_tasks(self, role: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT id, kind, payload FROM tasks WHERE role=? AND status='open' ORDER BY id",
                               (role,)).fetchall()

    def reviewers_done(self, table: str, column: str, value: int) -> set[str]:
        return {r["reviewer"] for r in self.db.execute(f"SELECT reviewer FROM {table} WHERE {column}=?", (value,))}


@_stage("plan")
def _plan(p: StagePlanner) -> list[Job]:
    if p.sections():  # an outline means planning was done (re-planning: open a planner session by hand)
        return []
    return [Job("planner", "plan", "outline", PROMPTS.build("plan"))]


@_stage("research")
def _research(p: StagePlanner) -> list[Job]:
    jobs = [Job("researcher", "research", r["id"],
                PROMPTS.build("research", r["id"], r["title"], r["goal"], r["verified"], r["need"]))
            for r in coverage_rows(p.db) if not r["ok"]]
    # source requests opened with create_task by the planner / responder
    jobs += [Job.adopt("researcher", t, PROMPTS.build("research_request", t["payload"]))
             for t in p.open_tasks("researcher")]
    used, limit = ref_budget(p.db)
    if limit is not None:
        note = reference_budget_note(used, limit)
        jobs = [j.with_suffix(note) for j in jobs]
    return jobs


# Experiment pipeline phase -> jobs (the main training is run by the orchestrator itself, not by a session)
def _experiment_design(p: StagePlanner, pipeline: ExperimentPipeline, extra: list[str]) -> list[Job]:
    return [Job("engineer", "design", APP_PAYLOAD, PROMPTS.build("design", extra))]


def _experiment_design_review(p: StagePlanner, pipeline: ExperimentPipeline, extra: list[str]) -> list[Job]:
    done = p.reviewers_done("code_reviews", "cycle", DESIGN_CYCLE)
    return [Job(r, "design_review", DESIGN_PAYLOAD, PROMPTS.build("design_review")) for r in REVIEWERS
            if r not in done]


def _experiment_build(p: StagePlanner, pipeline: ExperimentPipeline, extra: list[str]) -> list[Job]:
    reviewed = p.db.execute("SELECT 1 FROM code_reviews WHERE cycle=? LIMIT 1", (DESIGN_CYCLE,)).fetchone() is not None
    return [Job("engineer", "build", APP_PAYLOAD, PROMPTS.build("build", extra, reviewed))]


def _experiment_review(p: StagePlanner, pipeline: ExperimentPipeline, extra: list[str]) -> list[Job]:
    cycle = pipeline.cycle
    done = p.reviewers_done("code_reviews", "cycle", cycle)
    prompt = PROMPTS.build("code_review", cycle, pipeline.last_cycle, pipeline.in_request_loop)
    return [Job(r, "code_review", str(cycle), prompt) for r in REVIEWERS if r not in done]


def _experiment_fix(p: StagePlanner, pipeline: ExperimentPipeline, extra: list[str]) -> list[Job]:
    return [Job("engineer", "fix", str(pipeline.cycle), PROMPTS.build("fix", pipeline.cycle, extra))]


def _experiment_request(p: StagePlanner, pipeline: ExperimentPipeline, extra: list[str]) -> list[Job]:
    open_tasks = p.open_tasks("engineer")
    if open_tasks:
        return [Job.adopt("engineer", t, PROMPTS.build("experiment_request", t["payload"])) for t in open_tasks]
    # the requests are answered but the changed code has no successful smoke + pilot yet
    return [Job("engineer", "request", str(pipeline.cycle), PROMPTS.build("request_pilot"))]


_EXPERIMENT_PHASES = {
    Phase.DESIGN: _experiment_design,
    Phase.DESIGN_REVIEW: _experiment_design_review,
    Phase.BUILD: _experiment_build,
    Phase.REVIEW: _experiment_review,
    Phase.FIX: _experiment_fix,
    Phase.REQUEST: _experiment_request,
    Phase.MAIN: lambda p, pipeline, extra: [],
    Phase.DONE: lambda p, pipeline, extra: [],
}


@_stage("experiment")
def _experiment(p: StagePlanner) -> list[Job]:
    pipeline = ExperimentPipeline(p.db)
    phase = pipeline.advance()
    return _EXPERIMENT_PHASES[phase](p, pipeline, [t["payload"] for t in p.open_tasks("engineer")])


def next_writing_wave(sections: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Unwritten sections of the earliest writing wave (body -> discussion -> introduction)."""
    todo = [s for s in sections if s["status"] == "todo"]
    if not todo:
        return []
    wave = min(writing_wave(s["kind"]) for s in todo)
    return [s for s in todo if writing_wave(s["kind"]) == wave]


def stale_cards(sections: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Sections with text whose card was written from another version (or not at all)."""
    return [s for s in sections if s["text"].strip() and s["card_version"] != s["version"]]


@_stage("write")
def _write(p: StagePlanner) -> list[Job]:
    return [Job("writer", "write_section", s["id"], PROMPTS.build("write_section", s["id"]))
            for s in next_writing_wave(p.sections())]


@_stage("cards")
def _cards(p: StagePlanner) -> list[Job]:
    return [Job("summarizer", "card", s["id"], PROMPTS.build("card", s["id"])) for s in stale_cards(p.sections())]


@_stage("verify")
def _verify(p: StagePlanner) -> list[Job]:
    return [Job("verifier", "verify", s["id"], PROMPTS.build("verify", s["id"])) for s in p.sections()
            if s["status"] == "draft"]


@_stage("review")
def _review(p: StagePlanner) -> list[Job]:
    # The diff is taken from the version the reviewers ACTUALLY read last round (even when the editor's
    # assemble_manuscript produced versions in between).
    rnd = p.round
    last_row = p.db.execute("SELECT MAX(version) AS v FROM manuscripts").fetchone()
    last = int(p.db.get_meta(f"review_version:{rnd}", "") or (last_row["v"] or 0))
    prev_meta = p.db.get_meta(f"review_version:{rnd - 1}", "")
    prev = int(prev_meta) if prev_meta else None
    # A reviewer who sent this round's report gets no new session (submit_review would reject it anyway).
    done = p.reviewers_done("reviews", "round", rnd)
    return [Job(r, "review", str(rnd), PROMPTS.build("review", rnd, prev, last)) for r in REVIEWERS if r not in done]


@_stage("decide")
def _decide(p: StagePlanner) -> list[Job]:
    return [Job("editor", "decide", str(p.round), PROMPTS.build("decide", p.round))]


@_stage("revise")
def _revise(p: StagePlanner) -> list[Job]:
    rows = p.db.execute("SELECT DISTINCT section_id FROM issues WHERE status='open' "
                        "AND section_id IS NOT NULL AND kind!=?", (IssueKind.MEANING_RISK,))
    return [Job("writer", "revise", r["section_id"], PROMPTS.build("revise", r["section_id"])) for r in rows]


@_stage("humanize")
def _humanize(p: StagePlanner) -> list[Job]:
    jobs = [Job("humanizer", "humanize", s["id"], PROMPTS.build("humanize", s["id"])) for s in p.sections()
            if s["text"].strip()]
    if p.db.get_meta("abstract"):
        jobs.append(Job("humanizer", "humanize", "abstract", PROMPTS.build("humanize", "abstract")))
    return jobs


@_stage("copyedit")
def _copyedit(p: StagePlanner) -> list[Job]:
    jobs = [Job("copyeditor", "copyedit", s["id"], PROMPTS.build("copyedit", s["id"])) for s in p.sections()
            if s["text"].strip()]
    if p.db.get_meta("abstract"):  # no abstract (--force): nothing to copyedit there
        jobs.append(Job("copyeditor", "copyedit", "abstract", PROMPTS.build("copyedit_abstract")))
    return jobs


@_stage("abstract")
def _abstract(p: StagePlanner) -> list[Job]:
    return [Job("writer", "abstract", "abstract", PROMPTS.build("abstract"))]


@_stage("respond")
def _respond(p: StagePlanner) -> list[Job]:
    rnd = int(p.db.get_meta("resp_round", "0"))
    if not p.db.execute("SELECT 1 FROM rev_comments WHERE round=?", (rnd,)).fetchone():
        return [Job("responder", "respond_parse", str(rnd), PROMPTS.build("respond_parse"))]
    rows = p.db.execute("SELECT reviewer, COUNT(*) AS n FROM rev_comments WHERE round=? AND status='open' "
                        "GROUP BY reviewer ORDER BY MIN(ord)", (rnd,)).fetchall()
    return [Job("responder", "respond", r["reviewer"], PROMPTS.build("respond", r["reviewer"], r["n"])) for r in rows]


@_stage("cover")
def _cover(p: StagePlanner) -> list[Job]:
    return [Job("submission", "cover", "cover", PROMPTS.build("cover"))]
