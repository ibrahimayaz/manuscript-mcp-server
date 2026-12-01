"""Orchestration commands: running a stage, the autopilot and the user's guidance to agent sessions."""

from __future__ import annotations

from manuscript.agents.autopilot import MAX_ROUNDS, STAGES, AutoState, Autopilot
from manuscript.agents.orchestrator import Orchestrator
from manuscript.agents.planning import StagePlanner
from manuscript.cli.framework import CliContext, Command, command, user_errors
from manuscript.cli.role_configs import RoleConfigWriter
from manuscript.experiment.devices import DeviceManager
from manuscript.mcp_server import services

GUIDANCE_STAGES = STAGES + ("respond",)


@command
class RunCommand(Command):
    name = "run"
    help = "Run an orchestrator stage"

    def configure(self, p):
        p.add_argument("stage", choices=StagePlanner.stages())
        p.add_argument("--force", action="store_true",
                       help="Pass the precondition gate: write (empty results folder), review (figure/table errors), "
                            "abstract / humanize / copyedit / cover (no 'accept' decision)")
        p.add_argument("--parallel", type=int, default=3)
        p.add_argument("--go", action="store_true", help="Really run (default: dry run)")
        p.add_argument("--budget", type=float, default=1.0, help="USD ceiling per session")

    def run(self, a, ctx: CliContext):
        RoleConfigWriter(ctx.db_path).write()  # configs of newly added roles are ready too
        for line in Orchestrator(ctx.db).run_stage(a.stage, parallel=a.parallel, dry_run=not a.go,
                                                   budget_usd=a.budget, force=a.force):
            print(line)
        if a.stage in ("humanize", "copyedit") and a.go:
            print("\nMeaning risks awaiting a human check:\n"
                  + ctx.toolbox.list_issues(services.IssueKind.MEANING_RISK))


@command
class AutoCommand(Command):
    name = "auto"
    help = ("Autopilot: runs the next stages WITHOUT ASKING (plan → … → accept → abstract → humanize → copyedit → cover); "
            "step in: guide / pause")

    def configure(self, p):
        p.add_argument("--budget", type=float, default=1.0, help="USD ceiling per session")
        p.add_argument("--max-cost", type=float, default=25.0, help="Total USD ceiling of this autopilot run")
        p.add_argument("--parallel", type=int, default=3)
        p.add_argument("--max-rounds", type=int, default=MAX_ROUNDS,
                       help="Maximum number of review rounds (then it stops)")
        p.add_argument("--pause-after", default="",
                       help="Stop and wait for you after these stages (comma separated: plan,experiment,review). "
                            "Default: none")
        p.add_argument("--next", action="store_true", help="Only show the next step (does not run it)")
        p.add_argument("--gpu", help="GPUs of the experiment runs (0,3 or cpu); asked before the main training when "
                                     "not given")

    def run(self, a, ctx: CliContext):
        db = ctx.db
        RoleConfigWriter(ctx.db_path).write()
        if m := ctx.settings.choose_max_refs(None):  # asked before planning (without a terminal the autopilot stops)
            print(m)
        if a.gpu:
            with user_errors():
                DeviceManager(db).save(gpus=a.gpu)
        if a.next:
            step = Autopilot(db, max_rounds=a.max_rounds).next_step()
            print(f"Next step: {step.stage}: {step.reason}" if step.stage else
                  ("Done: " if step.done else "Stopped: ") + step.reason)
            return
        pause_after = tuple(x.strip() for x in a.pause_after.split(",") if x.strip())
        if bad := [x for x in pause_after if x not in STAGES]:
            raise SystemExit(f"Unknown stage: {', '.join(bad)}. Options: {', '.join(STAGES)}")
        try:
            Autopilot(db, budget_usd=a.budget, max_cost=a.max_cost, parallel=a.parallel, max_rounds=a.max_rounds,
                      pause_after=pause_after).run()
        except KeyboardInterrupt:
            with db.transaction():
                db.set_meta("auto_state", AutoState.PAUSED)
                db.set_meta("auto_msg", "stopped with Ctrl+C")
            print("\n⏸ Stopped (Ctrl+C). The task of the unfinished session is planned again on the next run; "
                  "to continue: manuscript auto")


@command
class PauseCommand(Command):
    name = "pause"
    help = "Pause the autopilot (the running stage finishes, then it stops; to continue: manuscript auto)"

    def run(self, a, ctx):
        print(Autopilot(ctx.db).request_pause())


@command
class GuideCommand(Command):
    name = "guide"
    help = "Guidance: appended to the instructions of the next sessions (list / add / remove)"

    def configure(self, p):
        p.add_argument("text", nargs="?", help="Guidance text (without it: the list)")
        p.add_argument("--stage", default="", help="Only in this stage (plan, research, experiment, write, revise, "
                                                   "...); without it: all stages")
        p.add_argument("--once", action="store_true", help="Use once (dropped after the stage runs once)")
        p.add_argument("--remove", type=int, metavar="ID", help="Remove a guidance")

    def run(self, a, ctx: CliContext):
        db = ctx.db
        if a.remove:
            with db.transaction():
                n = db.execute("UPDATE guidance SET active=0 WHERE id=? AND active=1", (a.remove,)).rowcount
            print(f"Guidance #{a.remove} removed." if n else f"No active guidance #{a.remove}.")
        elif a.text:
            if a.stage and a.stage not in GUIDANCE_STAGES:
                raise SystemExit(f"Unknown stage: {a.stage}. Options: {', '.join(GUIDANCE_STAGES)}")
            with db.transaction():
                cur = db.execute("INSERT INTO guidance(stage, text, once) VALUES(?,?,?)",
                                 (a.stage, a.text.strip(), int(a.once)))
            print(f"Guidance #{cur.lastrowid} added ({a.stage or 'all stages'}{', once' if a.once else ''}); it is "
                  "appended to the instructions of the next sessions.")
        rows = db.execute("SELECT id, stage, text, once FROM guidance WHERE active=1 ORDER BY id").fetchall()
        if not a.text and not a.remove or rows:
            print("Active guidance:" if rows else "No active guidance.")
            for r in rows:
                print(f"  #{r['id']} [{r['stage'] or 'all'}{', once' if r['once'] else ''}] {r['text']}")
