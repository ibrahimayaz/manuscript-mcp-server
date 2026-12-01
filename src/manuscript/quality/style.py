"""Writing-style checks and the model-free linter (0 tokens).

style_check: long sentences, assertive phrases, AI clichés, repetition, re-defined abbreviations and reporting
verbs that do not fit the source level. lint_sections adds glossary terms, abbreviations not expanded at first
use, spacing and mixed number formats across the whole manuscript.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable

from manuscript.quality.checks import (ABBR_DEF_RE, NEEDS_SOURCE, Finding, cited_ids, find_markers, first_word,
                                       normalize, shorten, split_sentences, strip_cites)
from manuscript.quality.lexicons import (AI_CLICHES, ASSERTIVE_PHRASES, CITED_IN_MARKERS, HEDGED_EXAMPLES,
                                         KNOWN_ABBREVIATIONS, PRIMARY_VERBS, REPORTING_VERB_EXAMPLES,
                                         SECONDARY_MARKERS, UPPER_LETTERS, merged)

MAX_SENTENCE_WORDS = 30

ASSERTIVE_MARKERS = merged(ASSERTIVE_PHRASES)
AI_CLICHE_MARKERS = merged(AI_CLICHES)

# Source level (notes.level): decides which family of reporting verbs fits
SOURCE_LEVELS = {1: "primary", 2: "secondary (cited)", 3: "tertiary (review/book)"}
_LEVEL_USE = {1: "own finding", 2: "reported finding", 3: "review/synthesis"}


def reporting_verbs(level: int) -> str:
    """Suggested reporting verbs for a source level, every language."""
    return f"{_LEVEL_USE[level]}: " + " / ".join(ex[level] for ex in REPORTING_VERB_EXAMPLES.values())


# ───────────── Sentence-level style rules ─────────────

@dataclass
class StyleSentence:
    sentence: str
    levels: list[int]           # source levels of the cited notes
    short: str = field(init=False)
    body: str = field(init=False)
    norm: str = field(init=False)

    def __post_init__(self):
        self.short = shorten(self.sentence)
        self.body = strip_cites(self.sentence).replace(NEEDS_SOURCE, " ")
        self.norm = normalize(self.body)

    def finding(self, kind: str, detail: str) -> Finding:
        return Finding(kind, "warning", self.short, detail)


@dataclass
class StyleState:
    """What earlier sentences left behind (within a section, abbreviations also across sections)."""
    defined_abbreviations: set[str]
    previous_first_word: str = ""
    seen_sentences: set[str] = field(default_factory=set)


StyleRule = Callable[[StyleSentence, StyleState], Iterable[Finding]]
STYLE_RULES: list[StyleRule] = []


def style_rule(fn: StyleRule) -> StyleRule:
    """Register a sentence-level style rule (run in registration order)."""
    STYLE_RULES.append(fn)
    return fn


@style_rule
def _long_sentence(s: StyleSentence, _state: StyleState):
    n = len(s.body.split())
    if n > MAX_SENTENCE_WORDS:
        yield s.finding("long_sentence", f"{n} words (limit {MAX_SENTENCE_WORDS}): split into two or more sentences")


@style_rule
def _assertive_phrase(s: StyleSentence, _state: StyleState):
    hits = find_markers(s.norm, ASSERTIVE_MARKERS)
    if hits:
        hedged = ", ".join(f"'{h}'" for h in merged(HEDGED_EXAMPLES))
        yield s.finding("assertive_phrase", f"overconfident phrase: {', '.join(hits)} → hedge it ({hedged})")


@style_rule
def _ai_pattern(s: StyleSentence, _state: StyleState):
    hits = find_markers(s.norm, AI_CLICHE_MARKERS)
    if hits:
        yield s.finding("ai_pattern", f"stock phrase: {', '.join(hits)} → say it directly and concretely or drop it")


@style_rule
def _repeated_sentence(s: StyleSentence, state: StyleState):
    key = re.sub(r"\W+", " ", s.norm).strip()
    if key and key in state.seen_sentences:
        yield s.finding("repetition", "the same sentence occurs more than once in the section")
    state.seen_sentences.add(key)


@style_rule
def _same_first_word(s: StyleSentence, state: StyleState):
    fw = first_word(s.body)
    if fw and state.previous_first_word == fw and len(fw) > 2:
        yield s.finding("repetition", f"consecutive sentences start with the same word: '{fw}'")
    state.previous_first_word = fw


@style_rule
def _abbreviation_redefined(s: StyleSentence, state: StyleState):
    for m in ABBR_DEF_RE.finditer(s.body):
        ab = m.group(2)
        if ab in state.defined_abbreviations:
            yield s.finding("abbreviation_redefined",
                            f"'{ab}' was already defined: do not repeat the expansion and parentheses, just use '{ab}'")
        state.defined_abbreviations.add(ab)


@style_rule
def _reporting_verb(s: StyleSentence, _state: StyleState):
    lv = s.levels
    if lv and min(lv) >= 2:
        verbs = find_markers(s.norm, merged(PRIMARY_VERBS))
        if verbs and not (max(lv) == 2 and find_markers(s.norm, merged(SECONDARY_MARKERS))):
            top = max(lv)
            yield s.finding("reporting_verb",
                            f"the citation rests on a {SOURCE_LEVELS[top]} source but uses a direct-finding verb "
                            f"({', '.join(verbs)}) → {reporting_verbs(top)}")
    elif lv and max(lv) == 1 and find_markers(s.norm, merged(CITED_IN_MARKERS)):
        yield s.finding("reporting_verb",
                        "the citation is a primary source but the sentence uses second-hand wording → "
                        + reporting_verbs(1))


def _repeated_phrases(text: str) -> list[Finding]:
    """3-word phrases (no citations or numbers) used more than three times in a section."""
    words = re.findall(r"[^\W\d_]+", normalize(strip_cites(text)))
    grams: dict[str, int] = {}
    for i in range(len(words) - 2):
        if all(len(w) > 2 for w in words[i:i + 3]):
            g = " ".join(words[i:i + 3])
            grams[g] = grams.get(g, 0) + 1
    return [Finding("repetition", "warning", "*", f"the phrase '{g}' occurs {c} times: rephrase or merge")
            for g, c in sorted(grams.items(), key=lambda x: -x[1]) if c > 3]


def style_check(text: str, levels: dict[str, int] | None = None, prior_text: str = "") -> list[Finding]:
    """Writing style of one section. levels: {note_id: 1|2|3}; prior_text: earlier sections (abbreviations)."""
    levels = levels or {}
    state = StyleState({m.group(2) for m in ABBR_DEF_RE.finditer(strip_cites(prior_text))})
    out: list[Finding] = []
    for sent in split_sentences(text):
        s = StyleSentence(sent, [levels[i] for i in cited_ids(sent) if i in levels])
        for rule in STYLE_RULES:
            out.extend(rule(s, state))
    return out + _repeated_phrases(text)


# ───────────── Manuscript linter ─────────────

ABBR_RE = re.compile(rf"(?<![\w-])([{UPPER_LETTERS}]{{2,6}})(?![\w-])")
DEC_COMMA = re.compile(r"(?<![\d.,])\d+,\d{1,2}(?![\d.,])")    # 12,5
DEC_POINT = re.compile(r"(?<![\d.,])\d+\.\d{1,2}(?![\d.,])")    # 12.5 (a 3-digit part may be thousands: skipped)
PCT_PRE = re.compile(r"%\s?\d")
PCT_POST = re.compile(r"\d\s?%")
_SPACING = ((re.compile(r"[^\S\n]{2,}"), "double space"),
            (re.compile(r"[^\S\n]+[,.;:!?](?!\d)"), "space before punctuation"))
_KNOWN_ABBREVIATIONS = set(merged(KNOWN_ABBREVIATIONS))


def _variant_re(variant: str) -> re.Pattern:
    # Match at a word start; suffixes are free (write the stem to catch inflected forms)
    return re.compile(r"(?<![\wçğıöşü])" + re.escape(normalize(variant)))


class ManuscriptLinter:
    """Model-free language lint over the sections in manuscript order."""

    def __init__(self, glossary: dict[str, list[str]]):
        self.glossary = glossary               # {preferred_term: [variants to avoid]}
        self.seen_abbreviations: set[str] = set()
        self.format_counts = {"dec_comma": 0, "dec_point": 0, "pct_pre": 0, "pct_post": 0}

    def lint(self, sections: list[tuple[str, str]]) -> list[dict]:
        out: list[dict] = []
        for sid, text in sections:
            body = strip_cites(text)
            out += self._terms(sid, normalize(body))
            out += self._abbreviations(sid, body)
            out += self._spacing(sid, text)
            self._count_formats(body)
        out += self._number_formats()
        prior = ""
        for sid, text in sections:
            out += [_row(sid, f.kind, f.severity, f"{f.detail} — {f.sentence}")
                    for f in style_check(text, prior_text=prior)]
            prior += "\n\n" + text
        return out

    def _terms(self, sid: str, norm: str) -> list[dict]:
        out = []
        for term, variants in self.glossary.items():
            for v in variants:
                n = len(_variant_re(v).findall(norm))
                if n:
                    out.append(_row(sid, "term", "warning",
                                    f"'{v}' occurs {n} time(s) → preferred term in the glossary: '{term}'"))
        return out

    def _abbreviations(self, sid: str, body: str) -> list[dict]:
        out = []
        for m in ABBR_RE.finditer(body):
            ab = m.group(1)
            if ab in self.seen_abbreviations or ab in _KNOWN_ABBREVIATIONS:
                continue
            self.seen_abbreviations.add(ab)
            if body[max(0, m.start() - 1):m.start()] != "(":
                out.append(_row(sid, "abbreviation", "warning",
                                f"'{ab}' is not expanded at first use (expected: 'Full Name ({ab})')"))
        return out

    @staticmethod
    def _spacing(sid: str, text: str) -> list[dict]:
        # Original text: removing citations must not create artificial spaces
        return [_row(sid, "format", "info", f"{label}: {n}")
                for rx, label in _SPACING if (n := len(rx.findall(text)))]

    def _count_formats(self, body: str) -> None:
        c = self.format_counts
        c["dec_comma"] += len(DEC_COMMA.findall(body))
        c["dec_point"] += len(DEC_POINT.findall(body))
        c["pct_pre"] += len(PCT_PRE.findall(body))
        c["pct_post"] += len(PCT_POST.findall(body))

    def _number_formats(self) -> list[dict]:
        c, out = self.format_counts, []
        if c["dec_comma"] and c["dec_point"]:
            out.append(_row("*", "number_format", "warning",
                            f"mixed decimal separators: comma {c['dec_comma']}, point {c['dec_point']} "
                            "(pick one per the style guide)"))
        if c["pct_pre"] and c["pct_post"]:
            out.append(_row("*", "number_format", "warning",
                            f"mixed percent formats: '%12' {c['pct_pre']}, '12%' {c['pct_post']}"))
        return out


def _row(section: str, kind: str, severity: str, detail: str) -> dict:
    return {"section": section, "kind": kind, "severity": severity, "detail": detail}


def lint_sections(sections: list[tuple[str, str]], glossary: dict[str, list[str]]) -> list[dict]:
    """sections: [(id, text)] in manuscript order; glossary: {preferred_term: [variants to avoid]}."""
    return ManuscriptLinter(glossary).lint(sections)
