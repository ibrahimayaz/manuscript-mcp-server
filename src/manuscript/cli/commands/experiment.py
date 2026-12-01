"""`manuscript app`: the app folder (app/) and its recorded runs — the AI engineer's work."""

from __future__ import annotations

import shlex

from manuscript.cli.framework import CliContext, Command, command, user_errors
from manuscript.experiment.devices import DeviceManager
from manuscript.experiment.pipeline import ExperimentPipeline, Phase
from manuscript.experiment.runner import MAX_TIMEOUT, RunLedger, ScriptRunner, app_status
from manuscript.experiment.workspace import AppWorkspace

MANUAL_RUN_MAX_TIMEOUT = 7 * 24 * 3600  # a run started by hand: the user starts a long training knowingly


@command
class AppCommand(Command):
    name = "app"
    help = "App folder (app/) and recorded runs: the AI engineer's work"

    def __init__(self):
        self.actions = {
            "init": self._init, "status": self._status, "run": self._run, "runs": self._runs,
            "install": self._install, "log": self._log, "reviews": self._reviews, "gpu": self._gpu,
            "approve": self._approve, "rereview": self._rereview,
        }

    def configure(self, p):
        p.add_argument("action", nargs="?", default="status", choices=list(self.actions))
        p.add_argument("script", nargs="?", help="run: script path relative to app/; log: run id (RUN-0001); "
                                                 "gpu: GPU number or cpu")
        p.add_argument("--args", default="", help='Script arguments, e.g. "--epochs 50 --seed 1"')
        p.add_argument("--purpose", default="", help="Purpose of the run (written to the provenance record)")
        p.add_argument("--timeout", type=int, help="Seconds (default 1800; at most 7 days for a manual run)")
        p.add_argument("--mode", choices=["prepare", "smoke", "pilot", "main"], default="main",
                       help="prepare (download data into app/data/) · smoke (smoke test) → pilot → main (main "
                            "training; only this one produces results)")
        p.add_argument("--force", action="store_true",
                       help="Pass the order gate (design / smoke / pilot / review loop); the run is still recorded")
        p.add_argument("--gpu", help="GPUs of this and later runs (0 or 0,3 or cpu)")
        p.add_argument("--gpu-workers", type=int, help="gpu: parallel workers per GPU")
        p.add_argument("--cpu-workers", type=int, help="gpu: number of CPU workers (0: no CPU worker)")
        p.add_argument("--cpu-threads", type=int, help="gpu: cores (threads) per CPU worker")

    def run(self, a, ctx: CliContext):
        AppWorkspace(ctx.db).ensure()
        self.actions[a.action](a, ctx)

    def _init(self, a, ctx):
        print(f"App folder ready: {AppWorkspace(ctx.db).ensure()}\nFill in TASK.md and put the data under data/; then "
              "'manuscript run experiment --go' or 'manuscript app run <script>'.")
        self._status(a, ctx)

    def _status(self, a, ctx):
        print(app_status(ctx.db))

    def _run(self, a, ctx):
        if a.gpu:
            with user_errors():
                DeviceManager(ctx.db).save(gpus=a.gpu)
        if not a.script:
            raise SystemExit('Give a script: manuscript app run train.py --args "--epochs 50"')
        runner = ScriptRunner(ctx.db, max(MAX_TIMEOUT, min(a.timeout or 0, MANUAL_RUN_MAX_TIMEOUT)))
        with user_errors("\n(to pass the gate knowingly: --force)"):
            r = runner.run(a.script, shlex.split(a.args, posix=True), a.purpose, a.timeout, by_role="user",
                           mode=a.mode, force=a.force)
        print(runner.format(r))

    def _runs(self, a, ctx):
        print(RunLedger(ctx.db).summary(50))

    def _install(self, a, ctx):
        print(AppWorkspace(ctx.db).install_requirements())

    def _log(self, a, ctx):
        if not a.script:
            raise SystemExit("Give a run id: manuscript app log RUN-0001")
        print(ctx.toolbox.get_run_log(a.script, 20000))

    def _reviews(self, a, ctx):
        pipeline = ExperimentPipeline(ctx.db)
        print(pipeline.status_text())
        for c in range(1, pipeline.cycle + 1):
            if c == pipeline.cycle and pipeline.phase in (Phase.REVIEW, Phase.FIX):
                continue  # the open cycle is shown by the status text
            rows = ctx.db.execute("SELECT * FROM code_issues WHERE cycle=? ORDER BY rowid", (c,)).fetchall()
            print(f"\nCycle {c}:" + "".join(f"\n  {r['id']} [{r['severity']}/{r['kind']}] {r['text']}"
                                            f"\n    → {r['status']}: {r['response']}" for r in rows))

    def _approve(self, a, ctx):
        """The last review cycle's major issues were fixed/declined unseen: the user lets the main training run."""
        with user_errors():
            print(ExperimentPipeline(ctx.db).approve_main())

    def _rereview(self, a, ctx):
        with user_errors():
            print(ExperimentPipeline(ctx.db).extend_review())

    def _gpu(self, a, ctx):
        devices = DeviceManager(ctx.db)
        given = (a.script, a.gpu_workers, a.cpu_workers, a.cpu_threads)
        with user_errors():
            if any(v is not None for v in given):
                devices.save(a.script, a.gpu_workers, a.cpu_workers, a.cpu_threads)
            elif ctx.prompter.interactive:  # nothing given: show the load and ask
                devices.prompt(ctx.prompter.ask, ctx.prompter.out)
        print(f"Devices: {devices.selection().text()}\n(to change: manuscript app gpu [0,3|cpu] --gpu-workers N "
              "--cpu-workers N --cpu-threads N; without values: asks)")
