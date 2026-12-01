"""Meaning preservation during copy editing: what must not change, and what changes a claim's strength."""

from __future__ import annotations

from manuscript.quality.checks import (DATA_RE, NEEDS_SOURCE, NUM_RE, PLACE_RE, QUOTE_ANY_RE, XREF_RE, cited_ids,
                                       normalize, strip_cites)
from manuscript.quality.lexicons import MEANING_MARKERS, merged


def invariants(text: str) -> dict:
    """Elements copy editing must NOT change: citations (in order), numbers, quotes, markers and tags."""
    body = strip_cites(text)
    return {
        "citations": cited_ids(text),
        "numbers": sorted(normalize(m.group(1)).replace(",", ".") for m in NUM_RE.finditer(body)),
        "quotes": [normalize(q) for q in QUOTE_ANY_RE.findall(body)],
        NEEDS_SOURCE: text.count(NEEDS_SOURCE),
        "object references": XREF_RE.findall(text),
        "data tags": DATA_RE.findall(text),
        "object placements": PLACE_RE.findall(text),
    }


def invariant_violations(old: str, new: str) -> list[str]:
    a, b = invariants(old), invariants(new)
    return [k for k in a if a[k] != b[k]]


def meaning_profile(text: str) -> dict[str, int]:
    """Count of meaning markers per category (stem match: suffixes free)."""
    t = " " + normalize(strip_cites(text)) + " "
    return {cat: sum(t.count(" " + m) + t.count("-" + m) for m in merged(langs))
            for cat, langs in MEANING_MARKERS.items()}


def meaning_changes(old: str, new: str) -> list[str]:
    a, b = meaning_profile(old), meaning_profile(new)
    return [f"{k} {a[k]}→{b[k]}" for k in a if a[k] != b[k]]
