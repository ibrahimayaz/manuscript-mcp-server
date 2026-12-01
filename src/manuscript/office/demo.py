"""Demo mode: an in-memory sample manuscript process; never touches a database."""
from __future__ import annotations

import copy
import random
import threading
import time
from dataclasses import dataclass

from manuscript.experiment.pipeline import ENGINEER_PHASES, MAX_CYCLES, MAX_ENGINEER_SESSIONS
from manuscript.office.snapshot import ETA_FROM_PROGRESS, empty_roles, experiment_state, stage_of

MAX_EVENTS = 200


@dataclass(frozen=True)
class DemoStep:
    delay: float  # seconds to wait before this step (scaled by the demo speed)
    action: str
    args: tuple = ()


def build_demo_script() -> list[DemoStep]:
    """The whole pipeline: plan -> literature -> experiment -> writing -> review -> accept."""
    steps: list[DemoStep] = []

    def add(delay: float, action: str, *args) -> None:
        steps.append(DemoStep(delay, action, args))

    def job(role, kind, payload, tools, dur=1.6):
        add(0.8, "claim", role, kind, payload)
        for t in tools:
            add(dur, "tool", role, t)
        add(1.0, "done", role)

    def run(run_id, mode, duration, status="ok"):
        add(0.8, "run", run_id, mode, "running")
        add(0.1, "tool", "engineer", "run_script")
        add(duration, "run", run_id, mode, status)

    add(1.0, "meta", "title", "Lightweight Vision Transformers for Crop Disease Detection")
    job("planner", "plan", "", ["get_outline_template", "set_brief", "set_outline", "create_task"])
    add(0.5, "stat", "sections", 7)
    for i in range(2):
        add(0.6, "queue", "researcher", "research", f"S{i + 1}")
    job("researcher", "research", "S1", ["find_related_work", "screen", "add_source_doi", "fetch_fulltext",
                                         "read_source_page", "add_note", "add_note"])
    add(0.2, "stat", "sources", 9)
    add(0.1, "stat", "notes", 14)
    job("researcher", "research", "S2", ["citation_chain", "add_source_doi", "read_source_page", "add_note",
                                         "add_note"])
    add(0.2, "stat", "sources", 16)
    add(0.1, "stat", "notes", 27)
    # experiment pipeline
    add(0.5, "phase", "design")
    job("engineer", "design", "app", ["get_brief", "search_notes", "get_app_status"])
    add(0.5, "phase", "design_review")
    add(0.3, "queue", "reviewer2", "design_review", "design")
    job("reviewer1", "design_review", "design", ["get_code_review_package", "submit_code_review"])
    add(0.2, "code_review", 0, "reviewer1", "proceed_to_coding")
    job("reviewer2", "design_review", "design", ["get_code_review_package", "submit_code_review"])
    add(0.2, "code_review", 0, "reviewer2", "needs_fixes")
    add(0.5, "phase", "build")
    add(0.8, "claim", "engineer", "build", "app")
    add(0.0, "engineer_round")
    add(1.2, "tool", "engineer", "respond_code_issue")
    add(1.2, "tool", "engineer", "install_requirements")
    run("RUN-0001", "smoke", 3.0, "failed")
    add(1.0, "tool", "engineer", "get_run_log")
    run("RUN-0002", "smoke", 3.0)
    run("RUN-0003", "pilot", 4.0)
    add(1.0, "done", "engineer")
    add(0.5, "phase", "review")
    add(0.3, "queue", "reviewer2", "code_review", "1")
    job("reviewer1", "code_review", "1", ["get_code_review_package", "read_app_file", "submit_code_review"])
    add(0.2, "code_review", 1, "reviewer1", "proceed_to_main")
    job("reviewer2", "code_review", "1", ["get_code_review_package", "read_app_file", "submit_code_review"])
    add(0.2, "code_review", 1, "reviewer2", "proceed_to_main")
    add(0.5, "phase", "main")
    add(0.8, "claim", "engineer", "main", "app")
    run("RUN-0004", "main", 7.0)
    add(1.0, "tool", "engineer", "set_result_caption")
    add(1.0, "done", "engineer")
    add(0.3, "phase", "done")
    # writing in waves: body (method, results) -> cards -> discussion -> cards -> introduction
    for wave in (("S2", "S3"), ("S4",), ("S1",)):
        for sec in wave:
            add(0.3, "queue", "writer", "write_section", sec)
        for sec in wave:
            job("writer", "write_section", sec, ["get_write_context", "write_section", "run_checks"], 1.3)
        if wave != ("S1",):
            job("summarizer", "card", "-".join(wave), ["get_section", "set_card"], 0.8)
    job("verifier", "verify", "S1-S4", ["get_verify_context", "set_section_status"], 1.2)
    job("summarizer", "card", "S1", ["get_section", "set_card"], 0.8)
    # review round 1 -> revision, round 2 -> accept
    for rnd, decision, d1, d2 in ((1, "major revision", "major revision", "minor revision"),
                                  (2, "accept", "accept", "accept")):
        add(0.5, "round", rnd)
        add(0.3, "queue", "reviewer2", "review", str(rnd))
        job("reviewer1", "review", str(rnd), ["get_manuscript", "get_review_criteria", "submit_review"])
        add(0.1, "review", "reviewer1", d1)
        job("reviewer2", "review", str(rnd), ["get_manuscript", "get_diff", "submit_review"])
        add(0.1, "review", "reviewer2", d2)
        job("editor", "decide", str(rnd), ["get_reviews", "review_scores", "submit_decision"])
        add(0.1, "decision", rnd, decision)
        if decision != "accept":
            add(1.5, "pause")
            job("writer", "revise", "S3", ["get_issues_for_section", "apply_patch", "respond_issue"])
            job("verifier", "verify", "S3", ["get_notes", "run_checks", "set_section_status"], 1.0)
    add(2.0, "pause")
    job("writer", "abstract", "abstract", ["get_abstract_rules", "write_abstract"])
    job("humanizer", "humanize", "S1-S3", ["get_humanize_context", "copyedit_patch", "humanizer_scan"], 1.0)
    job("copyeditor", "copyedit", "S1-S3", ["lint_section", "copyedit_patch", "copyedit_patch"], 1.0)
    job("submission", "cover", "cover", ["get_submission", "write_cover_letter"])
    add(6.0, "end")
    return steps


class DemoScenario:
    """Plays the demo script in memory and produces snapshots in the live format. Restarts when finished."""

    def __init__(self, speed: float = 1.0):
        self.speed = max(0.1, speed)
        self.lock = threading.Lock()
        self.event_id = 0
        self._actions = {
            "meta": self._on_meta, "stat": self._on_stat, "claim": self._on_claim, "queue": self._on_queue,
            "done": self._on_done, "tool": self._on_tool, "phase": self._on_phase, "run": self._on_run,
            "code_review": self._on_code_review, "round": self._on_round, "review": self._on_review,
            "decision": self._on_decision, "engineer_round": self._on_engineer_round, "pause": lambda: None,
            "end": self._reset,
        }
        self._reset()

    def _reset(self) -> None:
        self.script = build_demo_script()
        self.pos = 0
        self.next_at = time.monotonic() + 1.0
        self.roles = empty_roles()
        self.meta = {"title": "", "round": 1, "exp_phase": "", "stage": ""}
        self.events: list[dict] = []
        self.run = None
        self.run_clock: tuple[float, float] | None = None
        self.decision = None
        self.reviews: list[dict] = []
        self.code_review = None
        self.experiment = experiment_state("", 1, MAX_CYCLES, 0, 0, False)
        self.stats = {"sources": 0, "notes": 0, "sections": 0, "runs": 0}

    def apply(self, step: DemoStep) -> None:
        self._actions[step.action](*step.args)

    # ── step handlers ──
    def _on_meta(self, key, value) -> None:
        self.meta[key] = value

    def _on_stat(self, key, value) -> None:
        self.stats[key] = value

    def _on_claim(self, role, kind, payload) -> None:
        r = self.roles[role]
        r["queued"] = max(0, r["queued"] - 1)
        r.update(state="working", task=kind, payload=payload, active=1)
        self.meta["stage"] = stage_of(kind, role)

    def _on_queue(self, role, kind, payload) -> None:
        r = self.roles[role]
        r["queued"] += 1
        if r["state"] == "idle":
            r.update(state="queued", task=kind, payload=payload)

    def _on_done(self, role) -> None:
        r = self.roles[role]
        r["done"] += 1
        r["active"] = 0
        if r["queued"]:
            r["state"] = "queued"
        else:
            r.update(state="idle", task="", payload="")

    def _on_tool(self, role, tool) -> None:
        self.event_id += 1
        self.events.append({"id": self.event_id, "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "role": role,
                            "tool": tool, "history": False})
        self.events = self.events[-MAX_EVENTS:]

    def _on_phase(self, phase) -> None:
        self.meta["exp_phase"] = phase
        self.experiment.update(phase=phase, engineer_rounds=0,
                               round_limit=MAX_ENGINEER_SESSIONS if phase in ENGINEER_PHASES else 0)

    def _on_engineer_round(self) -> None:
        self.experiment["engineer_rounds"] += 1

    def _on_run(self, run_id, mode, status) -> None:
        self.run = {"id": run_id, "mode": mode, "status": status, "script": "train.py", "purpose": ""}
        if status == "running":
            self.stats["runs"] += 1
            # the next step's delay is the run's duration; used for the ETA display (scaled by demo speed)
            nxt = self.script[self.pos + 1].delay if self.pos + 1 < len(self.script) else 1.0
            self.run_clock = (time.monotonic(), nxt / self.speed)

    def _on_code_review(self, cycle, reviewer, verdict) -> None:
        self.code_review = {"cycle": cycle, "reviewer": reviewer, "verdict": verdict}
        self.experiment["cycle"] = max(cycle, 1)

    def _on_round(self, rnd) -> None:
        self.meta["round"] = rnd
        self.reviews = []

    def _on_review(self, reviewer, decision) -> None:
        self.reviews.append({"reviewer": reviewer, "decision": decision})

    def _on_decision(self, rnd, decision) -> None:
        self.decision = {"round": rnd, "decision": decision}

    # ── playback ──
    def _advance(self, now: float) -> None:
        while now >= self.next_at and self.pos < len(self.script):
            step = self.script[self.pos]
            self.pos += 1
            self.apply(step)
            if self.pos < len(self.script):
                jitter = random.uniform(0.85, 1.15)
                self.next_at += self.script[self.pos].delay * jitter / self.speed

    def _run_snapshot(self, now: float) -> dict | None:
        run = dict(self.run) if self.run else None
        if run and run["status"] == "running" and self.run_clock:
            t0, dur = self.run_clock
            elapsed = min(now - t0, dur)
            total = 40 if run["mode"] == "main" else 12
            run.update(elapsed=round(elapsed * 60), progress=[int(total * elapsed / dur), total],  # 1 s = 1 min
                       eta=round((dur - elapsed) * 60), eta_basis=ETA_FROM_PROGRESS)
        return run

    def state(self, cursor: int) -> dict:
        with self.lock:
            now = time.monotonic()
            self._advance(now)
            return {
                "mode": "demo", "title": self.meta["title"], "round": self.meta["round"],
                "exp_phase": self.meta["exp_phase"], "experiment": dict(self.experiment), "stage": self.meta["stage"],
                "auto": {"state": "running", "msg": "demo"},
                "roles": copy.deepcopy(self.roles),
                "events": [e for e in self.events if e["id"] > cursor] if cursor >= 0 else [],
                "cursor": self.event_id,
                "run": self._run_snapshot(now), "decision": self.decision, "reviews": list(self.reviews),
                "code_review": self.code_review, "stats": dict(self.stats),
            }
