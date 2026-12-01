"""Manuscript content commands: checks, assembly, language lint, glossary, figures/tables and data files."""

from __future__ import annotations

import shutil
from pathlib import Path

from manuscript.cli.framework import Command, command
from manuscript.publishing.assembly import ManuscriptAssembler
from manuscript.quality import xref
from manuscript.results import FolderImporter, ResultsFolder, datasets_dir


@command
class CheckCommand(Command):
    name = "check"
    help = "Deterministic checks"

    def configure(self, p):
        p.add_argument("section", nargs="?", help="Section id (empty: all)")

    def run(self, a, ctx):
        db, tools = ctx.db, ctx.toolbox
        if ResultsFolder(db).sync() is not None:
            print("── results/ changed: re-imported")
        ids = [a.section] if a.section else [r["id"] for r in db.execute("SELECT id FROM sections ORDER BY ord")]
        for sid in ids:
            print(f"── {sid}: {tools.run_checks(sid)}")
        if not a.section:
            found = [f for f in xref.analyze(db) if f.severity != "info"]
            print(f"── figures/tables/equations: {len(found)} findings")
            for f in found:
                print(f"   [{f.severity}] {f.label} ({f.section}): {f.detail}")


@command
class AssembleCommand(Command):
    name = "assemble"
    help = "Assemble the manuscript and write it under out/"

    def configure(self, p):
        p.add_argument("--out", default="out/manuscript.md")

    def run(self, a, ctx):
        version, text, warnings = ManuscriptAssembler(ctx.db).snapshot()
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"Version {version} → {out}  ({len(text.split())} words)")
        for w in warnings:
            print("  warning:", w)


@command
class LintCommand(Command):
    name = "lint"
    help = "Language check (uses no model)"

    def configure(self, p):
        p.add_argument("section", nargs="?")

    def run(self, a, ctx):
        print(ctx.toolbox.lint_section(a.section))


@command
class GlossaryCommand(Command):
    name = "glossary"
    help = "Glossary: list / add / delete"

    def configure(self, p):
        p.add_argument("term", nargs="?")
        p.add_argument("--avoid", help="Comma-separated variants to avoid (for Turkish suffixes write the stem)")
        p.add_argument("--note", default="")
        p.add_argument("--delete", action="store_true")

    def run(self, a, ctx):
        tools = ctx.toolbox
        if a.term and a.delete:
            print(tools.delete_glossary_term(a.term))
        elif a.term:
            print(tools.set_glossary_term(a.term, (a.avoid or "").split(","), a.note))
        else:
            print(tools.get_glossary())


@command
class ObjectsCommand(Command):
    name = "objects"
    help = "Figures/tables/equations (with their current numbers)"

    def run(self, a, ctx):
        print(ctx.toolbox.list_objects())


@command
class CaptionCommand(Command):
    name = "caption"
    help = "Set the caption of a table/figure"

    def configure(self, p):
        p.add_argument("label")
        p.add_argument("text")

    def run(self, a, ctx):
        if not ctx.db.execute("SELECT 1 FROM objects WHERE label=?", (a.label,)).fetchone():
            raise SystemExit(f"No such object: {a.label} (manuscript objects)")
        print(ctx.toolbox.update_object(a.label, caption=a.text))


@command
class AddFigureCommand(Command):
    name = "add-figure"
    help = "Add a ready figure file (png/jpg/pdf)"

    def configure(self, p):
        p.add_argument("path")
        p.add_argument("--label", required=True, help="fig:short_name")
        p.add_argument("--caption", required=True)
        p.add_argument("--notes", help="Notes the figure's values come from: N-0001,N-0002")
        p.add_argument("--data", help="Data file the figure's values come from (added with add-data)")

    def run(self, a, ctx):
        notes = [n.strip() for n in (a.notes or "").split(",") if n.strip()]
        print(ctx.toolbox.add_figure(a.label, a.path, a.caption, notes or None, a.data))


@command
class AddDataCommand(Command):
    name = "add-data"
    help = "Add a data file (source of table/figure values)"

    def configure(self, p):
        p.add_argument("path")

    def run(self, a, ctx):
        src = Path(a.path).resolve()
        if not src.is_file():
            raise SystemExit(f"No such file: {src}")
        dest = datasets_dir(ctx.db) / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        print(f"{dest.name} added → {dest}")


@command
class AddResultsCommand(Command):
    name = "add-results"
    help = ("Import the fixed results folder (results/) now and report; with a folder, take it as an additional "
            "source (code is not executed)")

    def configure(self, p):
        p.add_argument("folder", nargs="?", help="Empty: the fixed results/ folder")
        p.add_argument("--name", help="Name used in the labels (default: the folder name)")

    def run(self, a, ctx):
        if a.folder is None:
            folder = ResultsFolder(ctx.db)
            print(f"Fixed results folder: {folder.ensure()}")
            print(folder.sync(force=True).format())
            if not folder.has_results():
                print("WARNING: the folder has no table, figure or output file; the results section cannot be "
                      "written.")
        else:
            print(FolderImporter(ctx.db).run(a.folder, a.name).format())
            print("Note: results sections are fed only from the fixed results/ folder; this folder can be used as "
                  "an additional source (e.g. Methods/Discussion).")
