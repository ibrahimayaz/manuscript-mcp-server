"""Project-level commands: creating a project, its status and reports."""

from __future__ import annotations

from manuscript.cli.framework import CliContext, Command, command
from manuscript.cli.role_configs import RoleConfigWriter
from manuscript.experiment.workspace import AppWorkspace
from manuscript.results import ResultsFolder


@command
class InitCommand(Command):
    name = "init"
    help = "Create the database and the role configs"

    def configure(self, p):
        p.add_argument("--title", required=True)
        p.add_argument("--brief", default="")
        p.add_argument("--journal", default="")
        p.add_argument("--language", help="Manuscript language: en (default), tr, de, fr, es; asked when not given "
                                          "(Enter or no terminal: en)")
        p.add_argument("--style", help="Citation style: ieee (default), apa, nature, vancouver, ama, chicago, harvard, "
                                       "mla; asked when not given (Enter or no terminal: ieee)")
        p.add_argument("--type", help="Article type: research, review, systematic, meta, short, case, conceptual, "
                                      "methods, conference; asked when not given (Enter or no terminal: research)")
        p.add_argument("--abstract-words", type=int, help="Abstract word limit; asked when not given (the type's "
                                                          "default is suggested)")
        p.add_argument("--keywords", help="Keyword count: a range (3-5) or one number (5); asked when not given")
        p.add_argument("--years", help="Literature year range, e.g. 2015-2025; asked when not given")
        p.add_argument("--access", help="Access: all | oa | journals (every article of hybrid/subscription + open/free "
                                        "journals) | hybrid-journal | oa-journal | comma separated: "
                                        "gold,diamond,hybrid,bronze,green,closed; asked when not given")
        p.add_argument("--max-refs", type=int, help="Maximum number of references of the manuscript; asked when not "
                                                    "given (sources are added up to this limit)")

    def run(self, a, ctx: CliContext):
        db = ctx.db
        with db.transaction():
            db.set_meta("title", a.title)
            db.set_meta("brief", a.brief)
            db.set_meta("journal", a.journal)
            if not db.get_meta("round"):
                db.set_meta("round", "1")
        paths = RoleConfigWriter(ctx.db_path).write()
        print(f"Database: {ctx.db_path}\nRole configs: {', '.join(str(p) for p in paths)}\n.mcp.json (admin) written.")
        print(f"Results folder: {ResultsFolder(db).ensure()}  (put your analysis code and results here; results are "
              "read only from here)")
        print(f"App folder: {AppWorkspace(db).ensure()}  (the code lives here; outputs of recorded runs are exported to "
              "the results/ folder: manuscript app run <script> or manuscript run experiment --go)")
        for m in ctx.settings.run(a.language, a.style, a.years, a.access, a.type, a.abstract_words, a.keywords,
                                  a.max_refs):
            print(m)


@command
class StatusCommand(Command):
    name = "status"
    help = "Outline, tasks, issues"

    def run(self, a, ctx):
        db, tools = ctx.db, ctx.toolbox
        print(f"# {db.get_meta('title')}  (round {db.get_meta('round', '1')})\n")
        print(tools.get_outline(), "\n")
        print("Tasks:\n" + tools.list_tasks())
        n = db.execute("SELECT COUNT(*) AS n FROM issues WHERE status='open'").fetchone()["n"]
        print(f"\nOpen issues: {n}")


@command
class UsageCommand(Command):
    name = "usage"
    help = "Token/cost report"

    def run(self, a, ctx):
        print(ctx.toolbox.usage_report())


@command
class ScoresCommand(Command):
    name = "scores"
    help = "Reviewer scores, trend and positivity flags"

    def run(self, a, ctx):
        print(ctx.toolbox.review_scores())


@command
class RolesCommand(Command):
    name = "roles"
    help = "Regenerate the role configs (roles/*.json, .mcp.json)"

    def run(self, a, ctx):
        print(", ".join(str(p) for p in RoleConfigWriter(ctx.db_path).write()))


@command
class IssuesCommand(Command):
    name = "issues"
    help = "Issue records"

    def configure(self, p):
        p.add_argument("--kind", help="e.g. meaning_risk")
        p.add_argument("--status", default="open")

    def run(self, a, ctx):
        print(ctx.toolbox.list_issues(a.kind, a.status))


@command
class CoverageCommand(Command):
    name = "coverage"
    help = "Source coverage per section"

    def configure(self, p):
        p.add_argument("--min", type=int, help="Set the number of verified notes required per section")

    def run(self, a, ctx):
        if a.min is not None:
            with ctx.db.transaction():
                ctx.db.set_meta("min_notes", str(a.min))
        print(ctx.toolbox.section_coverage())
