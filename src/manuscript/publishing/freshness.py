"""Whether texts written from the manuscript body (abstract, highlights, cover letter) are still current.

Each such text stores the hash of the section bodies it was written from (`<name>_basis` meta key); when the
sections change afterwards the text is STALE and must be rewritten.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum

from manuscript.publishing.choices import SubmissionChoices
from manuscript.storage.database import Database


class Freshness(StrEnum):
    MISSING = "missing"
    CURRENT = "current"
    STALE = "STALE"


def body_hash(db: Database) -> str:
    h = hashlib.sha256()
    for r in db.execute("SELECT id, title, text FROM sections ORDER BY ord"):
        h.update(f"{r['id']}\x00{r['title']}\x00{r['text']}\x01".encode("utf-8"))
    return h.hexdigest()


def _basis_status(db: Database, present: bool, basis_key: str) -> Freshness:
    if not present:
        return Freshness.MISSING
    return Freshness.CURRENT if db.get_meta(basis_key) == body_hash(db) else Freshness.STALE


def abstract_status(db: Database) -> Freshness:
    return _basis_status(db, bool(db.get_meta("abstract")), "abstract_basis")


def highlights_status(db: Database) -> Freshness:
    return _basis_status(db, bool(json.loads(db.get_meta("highlights", "[]"))), "highlights_basis")


def cover_letter_status(db: Database) -> Freshness:
    """STALE also when the target journal changed after the letter was written."""
    status = _basis_status(db, bool(db.get_meta("cover_letter")), "cover_letter_basis")
    if status is Freshness.CURRENT and db.get_meta("cover_letter_journal") != SubmissionChoices.load(db).journal:
        return Freshness.STALE
    return status

