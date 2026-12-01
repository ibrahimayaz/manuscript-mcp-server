"""Literature scope: date range and access type. Asked from the USER before planning.

There are two separate access dimensions (OpenAlex cannot OR them in one query, so one is chosen):
  * ARTICLE level (open_access.oa_status): is the article itself open? 'hybrid' = an article published open, for
    a FEE, in a subscription journal; closed articles of the same journal count as 'closed'.
  * JOURNAL level (primary_location.source): what kind of journal is it in? 'hybrid-journal' = subscription/hybrid
    journal (even if the article is closed), 'oa-journal' = fully open-access journal (gold + free diamond).
A request for 'hybrid and free journals' is JOURNAL level: the article-level 'hybrid' filter only returns the
paid-open articles of hybrid journals and leaves out most of their closed articles.

Applied automatically to every OpenAlex search (search, citation chain). An out-of-scope work (e.g. the field's
foundational work) is added only with a reason, which goes into the screening report.
"""

from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass

from manuscript.storage.database import Database

# OpenAlex open_access.oa_status values
ACCESS_TYPES: dict[str, str] = {
    "gold": "fully open-access journal (an author fee may apply)",
    "diamond": "open-access journal free for readers and authors",
    "hybrid": "open-access article published in a subscription journal",
    "bronze": "free to read on the publisher's site, no open licence",
    "green": "an open copy exists in a repository (arXiv, institutional archive etc.)",
    "closed": "closed access (full text cannot be downloaded automatically; you can add the PDF yourself through "
              "your institution's access)",
}
# Journal-level kinds (OpenAlex primary_location.source.is_oa)
JOURNAL_TYPES: dict[str, str] = {
    "hybrid-journal": "subscription/hybrid journal: all its articles (including closed ones; a closed article's full "
                      "text cannot be downloaded automatically, notes come from the abstract or you add the PDF)",
    "oa-journal": "fully open-access journal: gold (author fee) and diamond (free for readers and authors)",
}


@dataclass(frozen=True)
class ScopePreset:
    key: str
    label: str
    access: list[str] | None = None     # article level; None = no filter
    journals: list[str] | None = None   # journal level


PRESETS: dict[str, ScopePreset] = {p.key: p for p in (
    ScopePreset("all", "All (including closed access, repositories, books, proceedings)"),
    ScopePreset("oa", "Open-access articles only (gold, diamond, hybrid, bronze, green)",
                access=["gold", "diamond", "hybrid", "bronze", "green"]),
    ScopePreset("journals", "All articles in hybrid (subscription) and open/free journals (journal level; "
                            "closed articles included)",
                journals=["hybrid-journal", "oa-journal"]),
)}

_JOURNAL_NAMES = {"hybrid-journal": "hybrid/subscription journals (closed articles included)",
                  "oa-journal": "open-access and free (diamond) journals"}


def this_year() -> int:
    return _dt.date.today().year


@dataclass(frozen=True)
class LiteratureScope:
    year_from: int
    year_to: int
    access: tuple[str, ...] | None = None     # article level; None = all access types
    journals: tuple[str, ...] | None = None   # journal level; None = no journal filter

    def covers_year(self, year: int | None) -> bool:
        return year is not None and self.year_from <= year <= self.year_to

    def as_text(self) -> str:
        """The access part in a form parse_scope can read back (to keep it when only the years change)."""
        if self.journals:
            return ",".join(self.journals)
        return ",".join(self.access) if self.access else "all"

    def describe(self) -> str:
        span = f"{self.year_from}–{self.year_to}"
        if self.journals:
            return f"{span}; journal type: " + " + ".join(_JOURNAL_NAMES[j] for j in self.journals)
        acc = "all access types" if self.access is None else ", ".join(self.access)
        return f"{span}; access: {acc}"

    def filters(self, year_from: int | None = None, year_to: int | None = None,
                access: list[str] | None = None, outside: bool = False) -> list[str]:
        """OpenAlex filter parts. Narrowing is free; widening only with outside=True (with a reason)."""
        yf, yt = year_from or self.year_from, year_to or self.year_to
        if not outside and (yf < self.year_from or yt > self.year_to):
            raise ValueError(f"Requested {yf}–{yt} is outside the literature scope "
                             f"({self.year_from}–{self.year_to}). "
                             "Give outside_range_reason to widen it with a reason.")
        acc = access or self.access
        if access and self.access is not None and not outside and set(access) - set(self.access):
            raise ValueError(f"Access type outside the scope: {sorted(set(access) - set(self.access))}")
        out = [f"publication_year:{yf}-{yt}"]
        if acc:
            out.append("open_access.oa_status:" + "|".join(acc))
        if self.journals and not outside:
            out.append("primary_location.source.type:journal")
            if len(self.journals) == 1:
                out.append("primary_location.source.is_oa:" + ("false" if self.journals[0] == "hybrid-journal"
                                                                else "true"))
        return out

    def exclusion_reason(self, year: int | None, oa_status: str | None, source_type: str | None = None,
                         source_is_oa: bool | None = None) -> str:
        """Empty when the work is in scope, otherwise why it is not."""
        if not self.covers_year(year):
            return f"year {year or '?'} (outside {self.year_from}–{self.year_to})"
        if self.access is not None and (oa_status or "closed") not in self.access:
            return f"access {oa_status or 'closed'} (allowed: {', '.join(self.access)})"
        if self.journals:
            if source_type != "journal":
                return f"not a journal article ({source_type or 'source type unknown'})"
            kind = "oa-journal" if source_is_oa else "hybrid-journal"
            if kind not in self.journals:
                return f"journal type {kind} (allowed: {', '.join(self.journals)})"
        return ""

    def prompt_rule(self) -> str:
        return (f" LITERATURE SCOPE: {self.describe()}. Searches are filtered by this scope; add an out-of-scope "
                "work (e.g. a foundational theoretical work) only with a strong reason, giving outside_range_reason.")


def describe(scope: LiteratureScope | None) -> str:
    return "not chosen" if scope is None else scope.describe()


def load_scope(db: Database) -> LiteratureScope | None:
    f, t = db.get_meta("lit_from"), db.get_meta("lit_to")
    if not f or not t:
        return None
    access = json.loads(db.get_meta("lit_access", "null"))
    journals = json.loads(db.get_meta("lit_journals", "") or "null")
    return LiteratureScope(int(f), int(t), tuple(access) if access else None, tuple(journals) if journals else None)


def parse_scope(text: str) -> tuple[list[str] | None, list[str] | None]:
    """'all' | 'oa' | 'journals' | comma-separated article kinds (gold,hybrid,...) or journal kinds
    (hybrid-journal,oa-journal) → (article level, journal level). The two levels cannot be mixed."""
    text = (text or "").strip().lower()
    if text in PRESETS:
        return PRESETS[text].access, PRESETS[text].journals
    items = [s.strip() for s in text.replace(";", ",").split(",") if s.strip()]
    bad = [s for s in items if s not in ACCESS_TYPES and s not in JOURNAL_TYPES]
    if bad or not items:
        raise ValueError(f"Unknown access type: {bad or text}. Options: {', '.join(PRESETS)}; "
                         f"article level: {', '.join(ACCESS_TYPES)}; journal level: {', '.join(JOURNAL_TYPES)}")
    arts, jrs = [s for s in items if s in ACCESS_TYPES], [s for s in items if s in JOURNAL_TYPES]
    if arts and jrs:
        raise ValueError("Article level (gold, hybrid, ...) and journal level (hybrid-journal, oa-journal) cannot be "
                         "combined in one choice. For hybrid and free journals use: journals")
    if jrs:
        return None, [j for j in JOURNAL_TYPES if j in set(jrs)]
    return (None if set(arts) == set(ACCESS_TYPES) else sorted(set(arts), key=list(ACCESS_TYPES).index)), None


def save_scope(db: Database, year_from: int, year_to: int, access: list[str] | None,
               journals: list[str] | None = None) -> str:
    if not (1800 <= year_from <= year_to <= this_year() + 1):
        raise ValueError(f"Invalid range: {year_from}-{year_to}")
    if access is not None:  # one canonical form: defined order, no duplicates; all selected = no filter
        bad = [a for a in access if a not in ACCESS_TYPES]
        if bad:
            raise ValueError(f"Unknown access type: {bad}")
        access = None if set(access) == set(ACCESS_TYPES) else [a for a in ACCESS_TYPES if a in set(access)]
    if journals is not None:
        bad = [j for j in journals if j not in JOURNAL_TYPES]
        if bad:
            raise ValueError(f"Unknown journal type: {bad}")
        if access is not None:
            raise ValueError("Article-level and journal-level access cannot be chosen together.")
        journals = [j for j in JOURNAL_TYPES if j in set(journals)] or None
    with db.transaction():
        db.set_meta("lit_from", str(year_from))
        db.set_meta("lit_to", str(year_to))
        db.set_meta("lit_access", json.dumps(access))
        db.set_meta("lit_journals", json.dumps(journals))
    return "Literature scope: " + describe(load_scope(db))
