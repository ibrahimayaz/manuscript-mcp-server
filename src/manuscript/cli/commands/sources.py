"""Source commands: adding sources, literature search and the search log."""

from __future__ import annotations

from pathlib import Path

from manuscript.cli.framework import Command, command, user_errors
from manuscript.literature.ingest import SourceLibrary
from manuscript.literature.semantic import SemanticIndex


@command
class AddPdfCommand(Command):
    name = "add-pdf"
    help = "Add a PDF source"

    def configure(self, p):
        p.add_argument("path")
        p.add_argument("--doi")
        p.add_argument("--title")
        p.add_argument("--offline", action="store_true", help="Do not contact Crossref")

    def run(self, a, ctx):
        print(SourceLibrary(ctx.db).add_pdf(a.path, doi=a.doi, title=a.title, offline=a.offline))


@command
class AddDoiCommand(Command):
    name = "add-doi"
    help = ("Add a source by DOI: Crossref metadata + OpenAlex abstract + the open-access PDF if any (the literature "
            "scope applies)")

    def configure(self, p):
        p.add_argument("doi")
        p.add_argument("--no-pdf", action="store_true", help="Do not download the open-access PDF")
        p.add_argument("--reason", default="", help="Reason for a work outside the scope (years/access)")

    def run(self, a, ctx):
        with user_errors():
            print(ctx.toolbox.add_source_doi(a.doi, fetch_pdf=not a.no_pdf, outside_range_reason=a.reason))


@command
class SourcesCommand(Command):
    name = "sources"
    help = "List of sources"

    def run(self, a, ctx):
        print(ctx.toolbox.list_sources())


@command
class PrismaCommand(Command):
    name = "prisma"
    help = "Write the literature search log (for the methods section)"

    def configure(self, p):
        p.add_argument("--out", default="out/literature_search.md")

    def run(self, a, ctx):
        text = ctx.toolbox.screening_report()
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(text, f"\n\n→ {out}")


@command
class EmbedCommand(Command):
    name = "embed"
    help = "Index the notes for semantic search"

    def run(self, a, ctx):
        index = SemanticIndex.open(ctx.db)
        if index is None:
            raise SystemExit('Semantic search is not installed: pip install -e ".[semantic]"')
        print(f"{index.index_missing()} notes indexed ({index.model})")


@command
class ChainCommand(Command):
    name = "chain"
    help = "Citation chain (backward: references, forward: citing works)"

    def configure(self, p):
        p.add_argument("doi")
        p.add_argument("--direction", choices=["backward", "forward"], default="backward")
        p.add_argument("-k", type=int, default=10)

    def run(self, a, ctx):
        print(ctx.toolbox.citation_chain(a.doi, a.direction, a.k))


@command
class RelatedCommand(Command):
    name = "related"
    help = "Search related literature in OpenAlex"

    def configure(self, p):
        p.add_argument("query")
        p.add_argument("-k", type=int, default=8)
        p.add_argument("--from-year", type=int, help="Narrows the scope (never widens it)")
        p.add_argument("--to-year", type=int, help="Narrows the scope (never widens it)")

    def run(self, a, ctx):
        with user_errors():
            print(ctx.toolbox.find_related_work(a.query, k=a.k, from_year=a.from_year, to_year=a.to_year))
