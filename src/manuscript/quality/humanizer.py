"""Humanizer scan (0 tokens): signs of machine-written prose, adapted for academic text.

The pattern set and its numbering follow blader/humanizer (MIT License, Copyright (c) 2025 Siqi Chen), built on
Wikipedia's "Signs of AI writing". Strong tells justify an edit on one sighting; weak tells only count when the
section shows another tell too ("weak alone"). Structural tells a regex cannot see (forced triads, closers that
merely restate, a paragraph shaped like a template) are left to the humanizer role, which reads the whole text.

Not scanned because they are normal in a paper: passive voice, "associated with" (a statistical relation),
roadmap sentences ("This section presents ..."), hedges such as "may" and "suggests".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Iterable

from manuscript.quality.checks import cited_ids, find_markers, normalize, shorten, split_sentences, strip_cites
from manuscript.quality.lexicons import (AI_CLICHES, HUMANIZER_AUTHORITY, HUMANIZER_CONTRAST, HUMANIZER_ING_TAILS,
                                         HUMANIZER_PHRASES, merged)

MIN_DASHES = 2   # dashes are a weak tell: one is a style choice, several are a habit
_DASH_RE = re.compile(r"\s[—–]\s|—|\s--\s")   # an en dash between numbers (2015–2025) is a range, not a tell
_BOLD_RE = re.compile(r"\*\*[^*\n]+\*\*|__[^_\n]+__")
_CONTRAST_RES = [re.compile(p, re.I) for p in merged(HUMANIZER_CONTRAST)]
_ING_RE = re.compile(r",\s+(?:" + "|".join(re.escape(w) for w in merged(HUMANIZER_ING_TAILS)) + r")\b", re.I)


@dataclass(frozen=True)
class Tell:
    number: int        # humanizer pattern number
    name: str
    strong: bool
    advice: str


@dataclass(frozen=True)
class TellFinding:
    tell: Tell
    sentence: str
    evidence: str

    def line(self) -> str:
        weight = "strong" if self.tell.strong else "weak"
        return (f"§{self.tell.number} {self.tell.name} ({weight}): {self.evidence} → {self.tell.advice} "
                f"— {self.sentence}")


TELLS = {t.number: t for t in (
    Tell(1, "not X but Y", True, "state the point directly; keep a contrast only if the reader holds the negated "
                                 "belief"),
    Tell(2, "closer that restates", True, "cut it unless it adds a new fact or consequence"),
    Tell(3, "saying that sounds deep", True, "replace it with the specific claim"),
    Tell(4, "staged run-up", True, "drop the run-up and state the point"),
    Tell(5, "arguing with no one", True, "drop the defence; keep an objection only if someone in the text raised it"),
    Tell(8, "dashes as connectors", False, "use a full stop, comma, colon or parentheses"),
    Tell(12, "overused AI word", False, "use the plain word for what is meant"),
    Tell(13, "inflated significance", True, "keep the fact, drop the significance"),
    Tell(15, "shallow -ing tail", True, "keep the fact; keep the tail only if a cited source says it"),
    Tell(16, "sales language", True, "say what the thing is"),
    Tell(17, "borrowed authority", True, "cite the studies [N-xxxx] or narrow the claim (or [SOURCE NEEDED])"),
    Tell(18, "avoiding is/are/has", False, "use is / are / has"),
    Tell(19, "bold as decoration", False, "remove the bold"),
    Tell(22, "chatbot residue", True, "remove the wrapper, keep the content"),
    Tell(23, "knowledge-limit disclaimer", True, "state what the sources show, or cut the sentence"),
)}

# the older AI-cliché list joins the word tells (12), minus what a more specific pattern already reports
_SPECIFIC = {m for k, lex in HUMANIZER_PHRASES.items() if k != 12 for m in merged(lex)}
_PHRASE_MARKERS = {k: tuple(dict.fromkeys(m for m in merged(lex) + (merged(AI_CLICHES) if k == 12 else ())
                                          if k != 12 or m not in _SPECIFIC))
                   for k, lex in HUMANIZER_PHRASES.items()}

SentenceRule = Callable[[str, str], Iterable[tuple[int, str]]]   # (raw sentence, normalized body) -> (tell, evidence)
_RULES: list[SentenceRule] = []


def _rule(fn: SentenceRule) -> SentenceRule:
    _RULES.append(fn)
    return fn


@_rule
def _phrases(raw: str, norm: str):
    for number, markers in _PHRASE_MARKERS.items():
        if hits := list(dict.fromkeys(find_markers(norm, markers))):
            yield number, ", ".join(f"'{h}'" for h in hits)


@_rule
def _contrast(raw: str, norm: str):
    for rx in _CONTRAST_RES:
        if m := rx.search(norm):
            yield 1, f"'{shorten(m.group(0), 60)}'"
            return


@_rule
def _ing_tail(raw: str, norm: str):
    if m := _ING_RE.search(norm):
        yield 15, f"'{m.group(0).lstrip(', ')}'"


@_rule
def _authority(raw: str, norm: str):
    if not cited_ids(raw) and (hits := find_markers(norm, merged(HUMANIZER_AUTHORITY))):
        yield 17, ", ".join(f"'{h}'" for h in hits) + " without a citation"


@_rule
def _dashes(raw: str, norm: str):
    if n := len(_DASH_RE.findall(raw)):
        yield 8, f"{n} dash(es)"


@_rule
def _bold(raw: str, norm: str):
    if _BOLD_RE.search(raw):
        yield 19, "bold text"


def scan(text: str) -> list[TellFinding]:
    """Tells of one text (section or abstract). Weak tells are reported only when the text has another tell."""
    found: list[TellFinding] = []
    for sent in split_sentences(text):
        norm = normalize(strip_cites(sent))
        for rule in _RULES:
            for number, evidence in rule(sent, norm):
                found.append(TellFinding(TELLS[number], shorten(sent), evidence))
    dashes = sum(int(f.evidence.split()[0]) for f in found if f.tell.number == 8)
    if dashes < MIN_DASHES:
        found = [f for f in found if f.tell.number != 8]
    if len(found) < 2:
        found = [f for f in found if f.tell.strong]
    return found


def report(text: str) -> str:
    found = scan(text)
    if not found:
        return "(no tells found by the scan; still read for forced triads and closers that only restate)"
    strong = sum(f.tell.strong for f in found)
    return f"{len(found)} tells ({strong} strong):\n" + "\n".join(f.line() for f in found)
