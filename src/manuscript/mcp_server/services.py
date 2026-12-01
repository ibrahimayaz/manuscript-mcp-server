"""Manuscript-state services shared by the MCP tools and the orchestration layer (no MCP specifics here)."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from manuscript.literature.screening import ScreeningDecision
from manuscript.profiles import article_types, literature_scope
from manuscript.quality import checks
from manuscript.results import ResultsFolder
from manuscript.storage.database import Database

# Results and methods sections are fed by the user's data/code, not the literature: no note quota is required
# (linked notes and citations are still counted; they are just never 'MISSING' and 'run research' skips them).
SECTION_KINDS = ("", "results", "methods", "introduction", "discussion")
# Writing waves: the body (methods, results, related work ...) first, then the discussion/conclusion that interprets
# it, the introduction last (it announces the contribution). Each wave reads the cards of the earlier ones.
WRITING_WAVES = {"discussion": 2, "introduction": 3}


def writing_wave(kind: str) -> int:
    return WRITING_WAVES.get(kind, 1)
COVERAGE_EXEMPT = ("results", "methods")
DEFAULT_MIN_NOTES = 5

HIGHLIGHTS_MAX = 5             # journals' upper limit (Elsevier: 3-5 items)
HIGHLIGHTS_MIN = 3
HIGHLIGHTS_DEFAULT_WORDS = 15  # per item; fits Elsevier's ~85-character limit

# Prefix of the screening reason of a work included although it is outside the literature scope
OUT_OF_SCOPE_PREFIX = "out of scope — "


class IssueKind(StrEnum):
    MEANING_RISK = "meaning_risk"   # copyedit may have changed the meaning: goes to a human, not the writer
    GENERAL = "general"             # default kind of a reviewer issue


class ReviewDecision(StrEnum):
    ACCEPT = "accept"
    MINOR_REVISION = "minor revision"
    MAJOR_REVISION = "major revision"
    REJECT = "reject"

    @property
    def is_revision(self) -> bool:
        return self in (ReviewDecision.MINOR_REVISION, ReviewDecision.MAJOR_REVISION)


def compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def current_round(db: Database) -> int:
    return int(db.get_meta("round", "1"))


def body_text(db: Database) -> str:
    """All section texts without citation tags (the pool numbers in summaries must come from)."""
    return " ".join(checks.strip_cites(r["text"]) for r in db.execute("SELECT text FROM sections"))


def numbers_missing_from_body(db: Database, text: str) -> list[str]:
    """Numbers of `text` (single digits included) that do not occur in the manuscript body, de-duplicated."""
    nums = checks.significant_numbers(text, include_single=True)
    return list(dict.fromkeys(checks.missing_numbers(nums, body_text(db))))


def min_notes(db: Database) -> int:
    """User setting > the article type's default > 5."""
    p = article_types.current_type(db)
    return int(db.get_meta("min_notes", "") or (p.min_notes if p else DEFAULT_MIN_NOTES))


def coverage_rows(db: Database) -> list[dict]:
    """Per section: linked/verified notes, distinct sources, full-text notes, cited notes, quota and whether met."""
    out = []
    for s in db.execute("SELECT * FROM sections ORDER BY ord").fetchall():
        r = db.execute(
            "SELECT COUNT(*) AS n, SUM(verified) AS v, COUNT(DISTINCT source_id) AS src, "
            "SUM(CASE WHEN page IS NOT NULL AND page>0 THEN 1 ELSE 0 END) AS full_ "
            "FROM notes WHERE sections LIKE ?", (f"%,{s['id']},%",)).fetchone()
        exempt = s["kind"] in COVERAGE_EXEMPT
        need = 0 if exempt else min_notes(db)
        out.append({"id": s["id"], "title": s["title"], "goal": s["goal"], "notes": r["n"],
                    "verified": r["v"] or 0, "sources": r["src"], "fulltext": r["full_"] or 0,
                    "cited": len(set(checks.cited_ids(s["text"]))), "need": need, "exempt": exempt,
                    "ok": (r["v"] or 0) >= need})
    return out


def has_user_data(db: Database) -> bool:
    """Does the fixed results folder hold a file carrying results (table, figure, output)?"""
    folder = ResultsFolder(db)
    folder.sync()
    return folder.has_results()


def abstract_blockers(db: Database) -> list[str]:
    """What must be finished before the abstract, highlights and cover letter can be written."""
    out = []
    if not db.execute("SELECT 1 FROM sections LIMIT 1").fetchone():
        out.append("the outline is empty")
    empty = [r["id"] for r in db.execute("SELECT id FROM sections WHERE trim(text)='' ORDER BY ord")]
    if empty:
        out.append(f"empty section: {', '.join(empty)}")
    marked = [r["id"] for r in db.execute("SELECT id FROM sections WHERE instr(text, ?) > 0 ORDER BY ord",
                                          (checks.NEEDS_SOURCE,))]
    if marked:
        out.append(f"section with {checks.NEEDS_SOURCE}: {', '.join(marked)}")
    n = db.execute("SELECT COUNT(*) AS n FROM issues WHERE status='open' AND kind!=?",
                   (IssueKind.MEANING_RISK,)).fetchone()["n"]
    if n:
        out.append(f"{n} open issue(s)")
    return out


def highlights_rules(db: Database) -> dict:
    w = db.get_meta("highlights_words", "")
    n = db.get_meta("highlights_count", "")
    mx = int(n) if n else HIGHLIGHTS_MAX
    return {"max_items": mx, "min_items": min(HIGHLIGHTS_MIN, mx),
            "max_words": int(w) if w else HIGHLIGHTS_DEFAULT_WORDS, "max_words_set_by_user": bool(w),
            "max_items_set_by_user": bool(n),
            "guide": "Each item gives one main finding or contribution of the paper in a single short sentence. "
                     "Order: problem/aim → method (if needed) → main findings → implication. Items do not repeat "
                     "each other and do not copy sentences from the abstract. No citation, data tag, table/figure "
                     "mention or abbreviation definition. No number that is not in the body. The strength of a "
                     "claim does not exceed the body's (cautious verbs)."}


def screening_report(db: Database) -> str:
    """PRISMA-style screening report (for the methods section)."""
    searches = db.execute("SELECT * FROM searches ORDER BY id").fetchall()
    total = sum(s["n_results"] for s in searches)
    counts = {r["decision"]: r["n"] for r in db.execute(
        "SELECT decision, COUNT(*) AS n FROM screening GROUP BY decision")}
    unique = db.execute("SELECT COUNT(*) AS n FROM screening WHERE search_id IS NOT NULL").fetchone()["n"]
    # Sources added directly (DOI/PDF), not through a search
    other = db.execute(
        "SELECT (SELECT COUNT(*) FROM screening WHERE search_id IS NULL) + "
        "(SELECT COUNT(*) FROM sources s WHERE s.doi IS NULL OR NOT EXISTS "
        " (SELECT 1 FROM screening x WHERE x.doi = lower(s.doi))) AS n").fetchone()["n"]
    reasons = db.execute("SELECT reason, COUNT(*) AS n FROM screening WHERE decision=? "
                         "GROUP BY reason ORDER BY n DESC", (ScreeningDecision.EXCLUDED,)).fetchall()
    ft = db.execute(
        "SELECT SUM(CASE WHEN EXISTS(SELECT 1 FROM pages p WHERE p.source_id=s.id AND p.page>0) THEN 1 ELSE 0 END) "
        "AS full_, SUM(CASE WHEN NOT EXISTS(SELECT 1 FROM pages p WHERE p.source_id=s.id AND p.page>0) "
        "AND EXISTS(SELECT 1 FROM pages p WHERE p.source_id=s.id AND p.page=0) THEN 1 ELSE 0 END) AS abs_, "
        "COUNT(*) AS n FROM sources s").fetchone()
    out_of_scope = db.execute("SELECT title, year, reason FROM screening WHERE decision=? AND reason LIKE ?",
                              (ScreeningDecision.INCLUDED, OUT_OF_SCOPE_PREFIX + "%"))
    out = ["# Literature screening log", "",
           f"Scope: {literature_scope.describe(literature_scope.load_scope(db))} (OpenAlex). Out-of-scope works were "
           "added only with a stated reason.",
           "", "| Date | Engine | Query | Filters | Results |", "|---|---|---|---|---|"]
    out += [f"| {s['ts'][:10]} | {s['engine']} | {s['query']} | {s['filters'] or '-'} | {s['n_results']} |"
            for s in searches]
    out += ["", "## Flow",
            f"- Records found by searches: {total}",
            f"- After removing duplicates (unique records with a DOI): {unique}",
            f"- Added by other means (direct DOI/PDF): {other}",
            f"- Excluded: {counts.get(ScreeningDecision.EXCLUDED, 0)}"]
    out += [f"  - {r['reason']}: {r['n']}" for r in reasons]
    out += [f"- Awaiting assessment: {counts.get(ScreeningDecision.PENDING, 0)}",
            f"- Included: {counts.get(ScreeningDecision.INCLUDED, 0)}",
            *[f"  - included although out of scope: {r['title'][:80]} ({r['year']}) — "
              f"{r['reason'].removeprefix(OUT_OF_SCOPE_PREFIX)}" for r in out_of_scope],
            f"- Source pool: {ft['n']} sources; full text {ft['full_'] or 0}, abstract only {ft['abs_'] or 0}"]
    return "\n".join(out)
