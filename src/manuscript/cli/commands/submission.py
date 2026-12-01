"""Submission commands: the user's submission choices, the submission package and the response to reviewers."""

from __future__ import annotations

from pathlib import Path

from manuscript.cli.framework import CliContext, Command, command, user_errors
from manuscript.cli.prompter import Prompter
from manuscript.publishing.authors import AuthorRegistry
from manuscript.publishing.choices import SubmissionChoices
from manuscript.publishing.export import FORMATS
from manuscript.publishing.freshness import cover_letter_status
from manuscript.publishing.publishers import PUBLISHERS, guess_publisher
from manuscript.publishing.response import ReviewerResponse, RevisionPackage
from manuscript.publishing.submission import SubmissionPackage
from manuscript.storage.database import Database

ALL_FORMATS = ["docx", "latex", "pdf"]


class SubmissionQuestions:
    """Target journal, publisher template and anonymity: the user's choices. Export asks them every time (the
    previous choice is the default); without a terminal they must be given as flags."""

    def __init__(self, db: Database, prompter: Prompter):
        self.db = db
        self.prompter = prompter

    def ask(self, journal: str | None, publisher: str | None, anonymous: bool | None,
            always_ask: bool) -> tuple[str, str, bool]:
        p, meta = self.prompter, self.db.get_meta
        prev_journal = meta("submit_journal") or meta("journal")
        prev_publisher = meta("submit_publisher")
        prev_anonymous = meta("submit_anonymous")
        if not journal:
            journal = p.text("Target journal name?", prev_journal) if always_ask or not prev_journal else prev_journal
        if publisher is None:
            default = guess_publisher(journal or "") or prev_publisher or "free-format"
            publisher = (p.choose("Publisher template?", [(k, v.name) for k, v in PUBLISHERS.items()], default)
                         if always_ask or not prev_publisher else prev_publisher)
        if anonymous is None:
            if always_ask or prev_anonymous == "":
                ans = p.choose("Anonymous authors? (double-blind review: no author information in the manuscript, a "
                               "separate title page)", [("1", "Yes, anonymous"), ("0", "No, with author names")],
                               prev_anonymous or "1")
            else:
                ans = prev_anonymous
            anonymous = None if ans is None else ans == "1"
        missing = [n for n, v in (("--journal", journal), ("--publisher", publisher),
                                  ("--anonymous / --named", anonymous)) if v is None]
        if missing:
            raise SystemExit("The submission choices belong to the user and could not be asked (no terminal): give "
                             + ", ".join(missing) + ".")
        if publisher not in PUBLISHERS:
            raise SystemExit(f"Unknown publisher: {publisher}. Options: {', '.join(PUBLISHERS)}")
        return journal, publisher, anonymous


def add_submission_arguments(p) -> None:
    p.add_argument("--journal", help="Target journal name (asked when not given)")
    p.add_argument("--publisher", help="Publisher template: " + ", ".join(PUBLISHERS) + " (asked when not given)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--anonymous", dest="anonymous", action="store_const", const=True,
                   help="Anonymous (double-blind): no author information in the manuscript, a separate title page")
    g.add_argument("--named", dest="anonymous", action="store_const", const=False, help="With author names")


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


@command
class ExportCommand(Command):
    name = "export"
    help = "Submission package: manuscript in the publisher template + title page + cover letter (export/<publisher>/)"

    def configure(self, p):
        p.add_argument("formats", nargs="*", default=ALL_FORMATS, help="docx latex pdf (default: all)")
        p.add_argument("--out", default="export")
        add_submission_arguments(p)

    def run(self, a, ctx: CliContext):
        bad = [f for f in a.formats if f not in FORMATS]
        if bad:
            raise SystemExit(f"Unknown format: {bad}. Options: {FORMATS}")
        journal, publisher, anonymous = SubmissionQuestions(ctx.db, ctx.prompter).ask(
            a.journal, a.publisher, a.anonymous, always_ask=True)
        with user_errors():
            lines = SubmissionPackage(ctx.db).export(a.formats, Path(a.out), journal, publisher, anonymous)
        for line in lines:
            print(line)


@command
class SubmissionCommand(Command):
    name = "submission"
    help = "Choose/show the target journal, publisher template and anonymity (before run cover)"

    def configure(self, p):
        add_submission_arguments(p)

    def run(self, a, ctx: CliContext):
        db = ctx.db
        if a.journal or a.publisher or a.anonymous is not None or ctx.prompter.interactive:
            choice = SubmissionQuestions(db, ctx.prompter).ask(a.journal, a.publisher, a.anonymous, always_ask=False)
            with user_errors():
                print(SubmissionChoices.save(db, *choice))
        s = SubmissionChoices.load(db)
        print(f"Target journal: {s.journal or '-'} | template: {s.publisher or '-'} | anonymous: "
              f"{'-' if s.anonymous is None else _yes_no(s.anonymous)}")
        print(f"Cover letter: {cover_letter_status(db)} | author information: {AuthorRegistry(db).ensure_file()}")


@command
class ResponseCommand(Command):
    name = "response"
    help = "Response to reviewers: load the decision letter (start), see the status, produce the revision package (export)"

    def __init__(self):
        self.actions = {"start": self._start, "status": self._status, "export": self._export}

    def configure(self, p):
        p.add_argument("action", nargs="?", default="status", choices=list(self.actions))
        p.add_argument("letter", nargs="?", help="start: the decision letter (.docx / .pdf / .txt)")
        g = p.add_mutually_exclusive_group()
        g.add_argument("--highlight", dest="highlight", action="store_const", const=True, default=None,
                       help="Also produce a manuscript with the changes highlighted")
        g.add_argument("--no-highlight", dest="highlight", action="store_const", const=False)
        p.add_argument("--restart", action="store_true", help="Restart the open round with a new letter")
        p.add_argument("--force", action="store_true", help="export: produce it even with unanswered items")
        p.add_argument("--out", default="export")
        p.add_argument("formats", nargs="*", default=ALL_FORMATS)

    def run(self, a, ctx: CliContext):
        with user_errors():
            self.actions[a.action](a, ctx)

    def _start(self, a, ctx):
        if not a.letter:
            raise SystemExit("A decision letter file is required: manuscript response start <decision.docx|pdf>")
        highlight = a.highlight
        if highlight is None:
            ans = ctx.prompter.choose(
                "Before the changes are made: should a highlighted manuscript (highlighted_manuscript) be produced "
                "too? (changed places highlighted in yellow)",
                [("1", "Yes, produce a highlighted version with the revised manuscript"),
                 ("0", "No, only the revised manuscript")], "1")
            if ans is None:
                raise SystemExit("The question could not be asked (no terminal): give --highlight or --no-highlight.")
            highlight = ans == "1"
        print(ReviewerResponse(ctx.db).start(a.letter, highlight, a.out, restart=a.restart))

    def _export(self, a, ctx):
        for line in RevisionPackage(ctx.db).export(a.formats or ALL_FORMATS, a.out, force=a.force):
            print(line)

    def _status(self, a, ctx):
        meta = ctx.db.get_meta
        if not meta("resp_round"):
            print("No open revision round. To start one: manuscript response start <decision letter>")
            return
        print(f"Round {meta('resp_round')} | highlighted manuscript: {_yes_no(meta('resp_highlight') == '1')} | "
              f"export: {'done' if meta('resp_exported') == '1' else 'pending'}")
        print(ReviewerResponse(ctx.db).list_comments())
