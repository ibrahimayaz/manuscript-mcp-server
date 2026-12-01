"""Deterministic orchestrator.

Code decides the flow; agents do not chat. Every job opens a FRESH `claude -p` session (see claude_cli.py) that sees
only its role's MCP tools.

Stages: plan → research → experiment (AI engineer: app/ → results/; writing waits until the pipeline ends)
        → write → cards → verify → review → decide → revise → verify → (review ... until 'accept')
        → abstract → copyedit → cover (cover letter, 'submission' role) → manuscript export
        → [journal decision] manuscript response start <letter> → respond (response to reviewers)
        → manuscript response export
Run stages one by one with `manuscript run <stage>`, or in order without asking with `manuscript auto`
(autopilot.py). User guidance (`manuscript guide`) is appended to every session prompt of its stage.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor

from manuscript.agents.claude_cli import ClaudeSession
from manuscript.agents.gates import StageGates, copyedit_allowed, experiment_blockers
from manuscript.agents.jobs import Guidance, Job, JobQueue
from manuscript.agents.planning import StagePlanner
from manuscript.agents.prompts import PROMPTS
from manuscript.agents.roles import ROLES
from manuscript.experiment.devices import DeviceManager
from manuscript.experiment.pipeline import ExperimentPipeline, Phase
from manuscript.experiment.runner import ScriptRunner
from manuscript.experiment.workspace import RUN_LOG_NAME, RUNS_DIR, AppWorkspace
from manuscript.publishing.assembly import ManuscriptAssembler
from manuscript.results import ResultsFolder
from manuscript.storage.database import Database

__all__ = ["Orchestrator", "plan_stage", "run_stage", "experiment_blockers", "copyedit_allowed"]


class Orchestrator:
    def __init__(self, db: Database, session: ClaudeSession | None = None):
        self.db = db
        self.session = session or ClaudeSession(db)
        self.planner = StagePlanner(db)
        self.gates = StageGates(db)
        self.queue = JobQueue(db)

    def plan_stage(self, stage: str) -> list[Job]:
        return self.planner.plan(stage)

    def run_stage(self, stage: str, parallel: int = 3, dry_run: bool = True, budget_usd: float | None = 1.0,
                  force: bool = False) -> list[str]:
        if blocked := self.gates.settings(stage):
            return blocked
        self._sync_inputs()
        if blocked := self.gates.check(stage, force):
            return blocked
        if stage == "review" and not dry_run and not self.gates.review_count():
            self._fix_review_version()
        if stage == "respond":
            parallel = 1  # patches for different items may hit the same section: one at a time

        main_lines: list[str] = []
        if stage == "experiment" and self._experiment_phase() == Phase.MAIN:
            main_lines, jobs = self._run_main_training(dry_run)
            if not jobs:
                return main_lines
        else:
            jobs = self.plan_stage(stage)
        if not jobs:
            return [f"[{stage}] nothing to do"]
        guidance = Guidance(self.db, stage)
        if guidance:
            jobs = [j.with_suffix(guidance.text()) for j in jobs]
        if stage == "experiment":
            # Only the two code reviewers run in parallel. Engineer jobs (after the pipeline there may be several
            # experiment requests) write files and run scripts in the same app/ folder, so one at a time.
            parallel = 1 if any(j.role == "engineer" for j in jobs) else 2
        if dry_run:
            return [f"[dry-run] {j.role} ({ROLES[j.role].model}): {j.prompt}" for j in jobs]

        if stage == "experiment":
            self._start_pipeline()
        jobs = [claimed for j in jobs if (claimed := self.queue.enqueue(j))]
        if not jobs:
            return [f"[{stage}] the tasks to adopt are no longer open; nothing to do"]
        if stage == "experiment":
            ExperimentPipeline(self.db).count_engineer_round(any(j.role == "engineer" for j in jobs))
        guidance.consume_once()
        with ThreadPoolExecutor(max_workers=parallel) as ex:
            done = list(ex.map(lambda j: self.session.run(j, budget_usd), jobs))
        if stage == "experiment":
            pipeline = ExperimentPipeline(self.db)
            phase = pipeline.advance()
            done = main_lines + done
            done.append(f"[experiment] phase: {phase}, review round {pipeline.cycle}/{pipeline.last_cycle}. "
                        f"Next step: {pipeline.next_step()}")
        if stage == "respond" and jobs[0].kind == "respond_parse":  # items extracted: go on to answering
            rest = self.plan_stage("respond")
            if rest and rest[0].kind == "respond":
                done += [self.session.run(c, budget_usd) for j in rest if (c := self.queue.enqueue(j))]
        return done

    # ── helpers ──
    def _sync_inputs(self) -> None:
        AppWorkspace(self.db).sync_to_datasets()  # the app code stays readable for the Methods section
        report = ResultsFolder(self.db).sync()    # when results/ changed, agents see its current state
        if report is not None:
            print(f"[results] folder changed, re-imported: {report.summary()}")

    def _fix_review_version(self) -> None:
        """The round's version is fixed once: when one reviewer already reported (the other's session is reopened)
        no new version is built, otherwise the two reviewers would assess different texts."""
        version, _, warnings = ManuscriptAssembler(self.db).snapshot()
        with self.db.transaction():  # the version this round's reviewers read (next round's diff starts here)
            self.db.set_meta(f"review_version:{self.db.get_meta('round', '1')}", str(version))
        print(f"Manuscript version {version} assembled. Warnings: {warnings or 'none'}")

    def _experiment_phase(self) -> str:
        return ExperimentPipeline(self.db).advance() if self.db.get_meta("exp_phase") else ""

    def _start_pipeline(self) -> None:
        """Pipeline started: writing waits until the main training."""
        with self.db.transaction():
            if not self.db.get_meta("exp_phase"):
                self.db.set_meta("exp_phase", Phase.DESIGN)
                self.db.set_meta("exp_cycle", "1")

    def _run_main_training(self, dry_run: bool) -> tuple[list[str], list[Job]]:
        """The orchestrator runs the main training WITHOUT a time limit: an agent session would hit the MCP tool
        timeout, while training can take hours. Script and arguments come from the pilot that passed with the same
        code. Afterwards the engineer only checks the outputs and captions them; on failure the user decides."""
        pipeline, devices = ExperimentPipeline(self.db), DeviceManager(self.db)
        pilot = pipeline.current_pilot()
        if pilot is None:
            return [f"[experiment] No successful smoke test + pilot with this code for the main training. Next step: "
                    f"{pipeline.next_step()}"], []
        if pipeline.unreviewed_major_issues():
            return [f"[experiment] Main training waits for you: {pipeline.next_step()}."], []
        args = json.loads(pilot["args"] or "[]")
        cmd = " ".join([pilot["script"], *args])
        if dry_run:
            return [f"[dry-run] orchestrator: main training '{cmd}' (no time limit; the devices are asked first: "
                    f"{devices.selection().text()}); afterwards the engineer checks the outputs and captions them"], []
        # Shared machine: the user picks the devices (GPU/CPU, which GPUs, workers/cores) before every main training.
        if sys.stdin is not None and sys.stdin.isatty():
            print(f"[experiment] Devices: {devices.prompt()}", flush=True)
        elif not devices.selection().chosen:
            return ["[experiment] Choose the devices before the main training (shared machine): manuscript app gpu "
                    "0,3 --gpu-workers 2 --cpu-workers 4 --cpu-threads 4 (CPU only: manuscript app gpu cpu "
                    "--cpu-workers 4); or run manuscript auto in a terminal and you will be asked."], []
        print(f"[experiment] Main training started: {cmd} — no time limit. If the machine stops, run manuscript "
              "auto again: the run resumes from its checkpoint (work saved with paper_style.run_jobs / save_state). "
              f"Progress: manuscript app runs; log: {AppWorkspace(self.db).root / RUNS_DIR}/<RUN-xxxx>/{RUN_LOG_NAME}",
              flush=True)
        r = ScriptRunner(self.db).run(pilot["script"], args, "main training (orchestrator, no time limit)",
                                      by_role="orchestrator", mode="main", unlimited=True)
        if not r.ok:
            return [f"[experiment] Main training {r.id} failed ({r.status}, exit {r.exit}, {r.seconds} s); the "
                    "outputs were not exported to results. Check the log and fix, then: manuscript auto.\n"
                    + r.log_tail[-1500:]], []
        outs = r.published_outputs
        return ([f"[experiment] Main training {r.id} finished ({r.seconds} s); exported to results: "
                 + (", ".join(outs) or "(none)")],
                [Job("engineer", "main", r.id, PROMPTS.build("main", r.id, outs))])


def plan_stage(db: Database, stage: str) -> list[Job]:
    return Orchestrator(db).plan_stage(stage)


def run_stage(db: Database, stage: str, parallel: int = 3, dry_run: bool = True, budget_usd: float | None = 1.0,
              force: bool = False) -> list[str]:
    return Orchestrator(db).run_stage(stage, parallel=parallel, dry_run=dry_run, budget_usd=budget_usd, force=force)
