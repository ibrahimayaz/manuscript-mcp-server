"""Commands that show or choose a project setting (language, style, type, literature scope, abstract, highlights)."""

from __future__ import annotations

import json

from manuscript.cli.framework import Command, command
from manuscript.cli.settings_wizard import language_options, style_options, type_options
from manuscript.mcp_server import services
from manuscript.profiles import article_types, citation, language, literature_scope
from manuscript.profiles.citation import CitationFamily


def _default_marker(chosen: bool) -> str:
    return "" if chosen else " (default)"


@command
class TypeCommand(Command):
    name = "type"
    help = "Show/choose the article type"

    def configure(self, p):
        p.add_argument("key", nargs="?")

    def run(self, a, ctx):
        db = ctx.db
        key = a.key or ctx.prompter.choose("Article type?", type_options(), article_types.type_key(db))
        if key:
            print(ctx.settings.set_type(key))
        print("Current article type: " + article_types.current_type(db).name
              + _default_marker(article_types.type_chosen(db)))


@command
class OutlineTemplateCommand(Command):
    name = "outline-template"
    help = "Show/apply the section skeleton suggested for the article type"

    def configure(self, p):
        p.add_argument("--apply", action="store_true", help="Save the skeleton as the outline if the outline is empty")

    def run(self, a, ctx):
        db = ctx.db
        template = article_types.outline_template(db) if article_types.current_type(db) else None
        if template is None:
            raise SystemExit("Choose the article type first: manuscript type")
        for s in template:
            print(f"{s['id']} | {s['title']} | ~{s['target_words']} words | {s['goal']}")
        if a.apply:
            if db.execute("SELECT COUNT(*) AS n FROM sections").fetchone()["n"]:
                raise SystemExit("The outline is not empty; the skeleton was not applied (the planner edits it with "
                                 "set_outline).")
            print(ctx.toolbox.set_outline(template))


@command
class LiteratureCommand(Command):
    name = "literature"
    help = "Show/choose the literature scope (year range, access types)"

    def configure(self, p):
        p.add_argument("--years", help="e.g. 2015-2025")
        p.add_argument("--access", help="all | oa | journals | hybrid-journal,oa-journal | gold,diamond,hybrid,...")
        p.add_argument("--max-refs", type=int, help="Maximum number of references of the manuscript (planning and "
                                                    "searching follow it)")

    def run(self, a, ctx):
        db, wizard = ctx.db, ctx.settings
        if a.years or a.access or ctx.prompter.interactive:
            cur = literature_scope.load_scope(db)
            years = a.years or (None if not cur or not a.access else f"{cur.year_from}-{cur.year_to}")
            access = a.access
            if a.years and not a.access and cur:  # only the years change: keep the access types
                access = cur.as_text()
            if a.years or a.access or not a.max_refs:
                if m := wizard.choose_literature(years, access):
                    print(m)
        if m := wizard.choose_max_refs(a.max_refs):
            print(m)
        used, lim = citation.ref_budget(db)
        print("Current literature scope: " + literature_scope.describe(literature_scope.load_scope(db)))
        print("Reference limit: " + (f"{used}/{lim} recorded" if lim else
                                     "not chosen (manuscript literature --max-refs N)"))


@command
class LanguageCommand(Command):
    name = "language"
    help = "Show/choose the manuscript language"

    def configure(self, p):
        p.add_argument("key", nargs="?")

    def run(self, a, ctx):
        db = ctx.db
        key = a.key or ctx.prompter.choose("Manuscript language?", language_options(), language.language_code(db))
        if key:
            print(ctx.settings.set_language(key))
        print(f"Current language: {language.current_language(db).name}"
              + _default_marker(language.language_chosen(db)))


@command
class StyleCommand(Command):
    name = "style"
    help = "Show/choose the citation style (or a journal-specific .csl file)"

    def configure(self, p):
        p.add_argument("key", nargs="?")
        p.add_argument("--family", choices=list(CitationFamily), help="for a custom CSL")

    def run(self, a, ctx):
        db = ctx.db
        key = a.key or ctx.prompter.choose("Citation style?", style_options(), citation.style_key(db))
        if key:
            print(ctx.settings.set_style(key, a.family))
        style = citation.current_style(db)
        print(f"Current style: {style.name} ({style.family})" + _default_marker(citation.style_chosen(db)))


@command
class AbstractCommand(Command):
    name = "abstract"
    help = "Show the abstract and its status (current / STALE); choose the word limit with --words"

    def configure(self, p):
        p.add_argument("--words", type=int, help="Abstract word limit (per the journal's rule)")
        p.add_argument("--keywords", help="Keyword count: a range (3-5) or one number (5)")

    def run(self, a, ctx):
        if a.words is not None:
            print(ctx.settings.set_abstract_words(a.words))
        if a.keywords is not None:
            print(ctx.settings.set_keywords(a.keywords))
        r = article_types.abstract_rules(ctx.db)
        print(f"Word limit: {r['max_words']}" + ("" if r["max_words_set_by_user"] else
              " (the type's default; to choose: manuscript abstract --words N)"))
        print(f"Keyword count: {r['keywords']}" + ("" if r["keywords_set_by_user"] else
              " (default; to choose: manuscript abstract --keywords 3-5)"))
        ab = json.loads(ctx.toolbox.get_abstract())
        print(f"Status: {ab['status']} (v{ab['version']})")
        if ab["abstract"]:
            print(f"\n{ab['abstract']}\n\nKeywords: {', '.join(ab['keywords'])}")


@command
class HighlightsCommand(Command):
    name = "highlights"
    help = "Show the highlights (at most 5 items) and their status; choose the limits"

    def configure(self, p):
        p.add_argument("--words", type=int, help="Word limit per item (per the journal's rule; default 15)")
        p.add_argument("--count", type=int, help="Maximum number of items (3-5; default 5)")

    def run(self, a, ctx):
        db = ctx.db
        with db.transaction():
            if a.words is not None:
                if not 5 <= a.words <= 40:
                    raise SystemExit("The word limit per item must be 5-40.")
                db.set_meta("highlights_words", str(a.words))
            if a.count is not None:
                if not services.HIGHLIGHTS_MIN <= a.count <= services.HIGHLIGHTS_MAX:
                    raise SystemExit(f"The item count must be {services.HIGHLIGHTS_MIN}-{services.HIGHLIGHTS_MAX}.")
                db.set_meta("highlights_count", str(a.count))
        r = services.highlights_rules(db)
        print(f"Item count: {r['min_items']}-{r['max_items']}" + ("" if r["max_items_set_by_user"] else
              " (default; to choose: manuscript highlights --count N)"))
        print(f"Word limit per item: {r['max_words']}" + ("" if r["max_words_set_by_user"] else
              " (default; to choose: manuscript highlights --words N)"))
        h = json.loads(ctx.toolbox.get_highlights())
        print(f"Status: {h['status']} (v{h['version']})")
        for item in h["highlights"]:
            print(f"  - {item}  ({len(item.split())} words, {len(item)} characters)")
