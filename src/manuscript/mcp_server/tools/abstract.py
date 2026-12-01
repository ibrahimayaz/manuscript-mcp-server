"""Abstract and highlights: written LAST, from the finished body; they go stale when the sections change."""

from __future__ import annotations

import json

from manuscript.mcp_server.services import (abstract_blockers, compact_json, highlights_rules,
                                            numbers_missing_from_body)
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.profiles import article_types
from manuscript.publishing import freshness
from manuscript.quality import checks, style

MAX_KEYWORD_WORDS = 4
MIN_COPIED_ITEM_WORDS = 6     # a highlight this long found verbatim in the abstract counts as copied
_BULLET_CHARS = "-•*·– "


def mentions_object(text: str) -> bool:
    return bool(checks.XREF_RE.search(text) or checks.PLACE_RE.search(text) or checks.MANUAL_XREF_RE.search(text))


def _warnings(warns: list[str]) -> str:
    return "".join(f"\nWARNING: {w}" for w in warns)


class AbstractTools(ToolGroup):
    def get_abstract(self) -> str:
        """Abstract, keywords, version and status (current / STALE)."""
        return compact_json({"abstract": self.db.get_meta("abstract"),
                             "keywords": json.loads(self.db.get_meta("abstract_keywords", "[]")),
                             "version": int(self.db.get_meta("abstract_version", "0")),
                             "status": freshness.abstract_status(self.db)})

    def write_abstract(self, text: str, keywords: list[str], expected_version: int) -> str:
        """Write the abstract (LAST: all sections finished, no open issues). First read the STRUCTURE guide in
        get_abstract_rules: opening (importance+gap) → development (aim, method, findings) → conclusion (implication),
        with effective transitions. It summarises the FINAL paper: every number in it (single digits included) must
        occur in the body; no citation [N-xxxx], data tag or object mention (@tbl:x, 'Table 2'). Word limit and
        structure depend on the article type (get_abstract_rules). If the sections change later the abstract becomes
        STALE and must be rewritten."""
        db = self.db
        blockers = abstract_blockers(db)
        if blockers:
            raise ValueError("The abstract is written last; first: " + "; ".join(blockers))
        cur_v = int(db.get_meta("abstract_version", "0"))
        if cur_v != expected_version:
            raise ValueError(f"Version conflict: current is v{cur_v} (get_abstract).")
        problems = []
        if checks.cited_ids(text) or checks.DATA_RE.search(text):
            problems.append("no citation or data tag in the abstract")
        if mentions_object(text):
            problems.append("no table/figure/equation mention in the abstract")
        rules = article_types.abstract_rules(db)
        words = len(text.split())
        if words > rules["max_words"]:
            problems.append(f"{words} words; limit {rules['max_words']}")
        struct_err, struct_warn = checks.abstract_structure(text, rules)
        problems += struct_err
        kw = [k.strip() for k in keywords if k.strip()]
        kmin, kmax = rules["keywords_min"], rules["keywords_max"]
        if not (kmin <= len(kw) <= kmax):
            need = f"{kmin}-{kmax}" if kmin != kmax else str(kmin)
            problems.append(f"{len(kw)} keywords; {need} required")
        folded = [checks.normalize(k) for k in kw]
        dup = sorted({k for k in folded if folded.count(k) > 1})
        if dup:
            problems.append("duplicate keyword: " + ", ".join(dup))
        too_long = [k for k in kw if len(k.split()) > MAX_KEYWORD_WORDS]
        if too_long:
            problems.append(f"keyword longer than {MAX_KEYWORD_WORDS} words (must be a term, not a phrase): "
                            + "; ".join(too_long))
        missing = numbers_missing_from_body(db, text)
        if missing:
            problems.append("number(s) not in the manuscript body: " + ", ".join(missing))
        if problems:
            raise ValueError("Abstract rejected: " + "; ".join(problems))
        with db.transaction():
            db.set_meta("abstract", text.strip())
            db.set_meta("abstract_keywords", compact_json(kw))
            db.set_meta("abstract_version", str(cur_v + 1))
            db.set_meta("abstract_basis", freshness.body_hash(db))
        return f"ok v{cur_v + 1}: {words}/{rules['max_words']} words, {len(kw)} keywords" + _warnings(struct_warn)

    def get_abstract_rules(self) -> str:
        """Abstract rules for the article type (word limit, structured or not, headings)."""
        return compact_json(article_types.abstract_rules(self.db))


class HighlightsTools(ToolGroup):
    def get_highlights_rules(self) -> str:
        """Highlights rules: number of items (at most 5), word limit per item, writing guide."""
        return compact_json(highlights_rules(self.db))

    def get_highlights(self) -> str:
        """Highlight items, version and status."""
        return compact_json({"highlights": json.loads(self.db.get_meta("highlights", "[]")),
                             "version": int(self.db.get_meta("highlights_version", "0")),
                             "status": freshness.highlights_status(self.db)})

    def write_highlights(self, items: list[str], expected_version: int) -> str:
        """Write the highlights: LAST together with the abstract, once the paper is final. Rules in
        get_highlights_rules: at most 5 items, word limit per item, one sentence per item; no citation/data tag/object
        mention/abbreviation definition, no number missing from the body, no assertive or cliché phrase, items do
        not repeat each other."""
        db = self.db
        blockers = abstract_blockers(db)
        if blockers:
            raise ValueError("The highlights are written last; first: " + "; ".join(blockers))
        cur_v = int(db.get_meta("highlights_version", "0"))
        if cur_v != expected_version:
            raise ValueError(f"Version conflict: current is v{cur_v} (get_highlights).")
        r = highlights_rules(db)
        hl = [" ".join(str(i).strip().lstrip(_BULLET_CHARS).split()) for i in items]
        hl = [h for h in hl if h]
        problems = []
        if not r["min_items"] <= len(hl) <= r["max_items"]:
            problems.append(f"{len(hl)} items; must be {r['min_items']}-{r['max_items']}")
        seen: list[str] = []
        for k, h in enumerate(hl, 1):
            p = self._item_problems(h, r["max_words"])
            norm = checks.normalize(h)
            if norm in seen:
                p.append("same as another item")
            seen.append(norm)
            if p:
                problems.append(f"item {k}: " + "; ".join(p))
        if problems:
            raise ValueError("Highlights rejected: " + " | ".join(problems))
        warns = []
        firsts = [checks.first_word(h) for h in hl]
        if len(set(firsts)) < len(firsts):
            warns.append("several items start with the same word: vary them")
        ab = checks.normalize(db.get_meta("abstract", ""))
        copied = [k for k, h in enumerate(hl, 1)
                  if len(h.split()) >= MIN_COPIED_ITEM_WORDS and checks.normalize(h).rstrip(".") in ab]
        if copied:
            warns.append(f"item copied verbatim from the abstract: {copied}")
        with db.transaction():
            db.set_meta("highlights", compact_json(hl))
            db.set_meta("highlights_version", str(cur_v + 1))
            db.set_meta("highlights_basis", freshness.body_hash(db))
        longest = max(len(h.split()) for h in hl)
        return f"ok v{cur_v + 1}: {len(hl)} items, longest {longest}/{r['max_words']} words" + _warnings(warns)

    def _item_problems(self, h: str, max_words: int) -> list[str]:
        p = []
        n = len(h.split())
        if n > max_words:
            p.append(f"{n} words (limit {max_words})")
        if len(checks.split_sentences(h)) > 1:
            p.append("must be a single sentence")
        if checks.cited_ids(h) or checks.DATA_RE.search(h):
            p.append("no citation/data tag")
        if checks.XREF_RE.search(h) or checks.MANUAL_XREF_RE.search(h):
            p.append("no table/figure/equation mention")
        if checks.ABBR_DEF_RE.search(h):
            p.append("no abbreviation definition")
        miss = numbers_missing_from_body(self.db, h)
        if miss:
            p.append("number not in the body: " + ", ".join(miss))
        norm = checks.normalize(h)
        for kind, marks in (("assertive phrase", style.ASSERTIVE_MARKERS), ("cliché phrase", style.AI_CLICHE_MARKERS)):
            hits = checks.find_markers(norm, marks)
            if hits:
                p.append(f"{kind}: {', '.join(hits)}")
        return p
