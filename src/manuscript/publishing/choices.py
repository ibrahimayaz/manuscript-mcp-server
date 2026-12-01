"""The user's submission choices: target journal, publisher template, anonymous (double-blind) or not.

Agents may read these but never change them; they are set by the user (`manuscript submission` / `export`).
"""

from __future__ import annotations

from dataclasses import dataclass

from manuscript.publishing.publishers import get_publisher
from manuscript.storage.database import Database


@dataclass(frozen=True)
class SubmissionChoices:
    journal: str
    journal_chosen: bool
    publisher: str
    anonymous: bool | None

    @classmethod
    def load(cls, db: Database) -> SubmissionChoices:
        anon = db.get_meta("submit_anonymous")
        return cls(journal=db.get_meta("submit_journal") or db.get_meta("journal"),
                   journal_chosen=bool(db.get_meta("submit_journal")),
                   publisher=db.get_meta("submit_publisher"),
                   anonymous=None if anon == "" else anon == "1")

    @staticmethod
    def save(db: Database, journal: str, publisher: str, anonymous: bool) -> str:
        if not journal.strip():
            raise ValueError("The target journal name cannot be empty.")
        pub = get_publisher(publisher)
        with db.transaction():
            db.set_meta("submit_journal", journal.strip())
            db.set_meta("submit_publisher", publisher)
            db.set_meta("submit_anonymous", "1" if anonymous else "0")
        return f"Target journal: {journal.strip()} | template: {pub.name} | {anonymity_label(anonymous)}"


def anonymity_label(anonymous: bool) -> str:
    return "ANONYMOUS (double-blind)" if anonymous else "with author names"
