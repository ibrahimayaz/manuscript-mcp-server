"""Screening decisions of the literature search log (screening table, PRISMA-style reporting)."""

from enum import StrEnum


class ScreeningDecision(StrEnum):
    PENDING = "pending"
    INCLUDED = "included"   # set only by add_source_doi
    EXCLUDED = "excluded"   # requires a reason
