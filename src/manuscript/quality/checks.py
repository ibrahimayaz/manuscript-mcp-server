"""Deterministic hallucination checks that use no model.

This layer is cheap (0 tokens) and catches the most common fabrications:
  * citation of a note id that does not exist
  * a number that is not in the source
  * a quote that is not verbatim in the source
  * a claim resting on an unverified note

It also owns the shared text vocabulary (tag regexes, sentence splitting, number matching) used by the other
quality modules and by the publishing layer.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from functools import cached_property
from typing import Callable, Iterable

from manuscript.quality.lexicons import AUTHOR_CONNECTORS, OBJECT_NAMES, UPPER_LETTERS, merged

NEEDS_SOURCE = "[SOURCE NEEDED]"

CITE_RE = re.compile(r"\[\s*(N-\d{4}(?:\s*[,;]\s*N-\d{4})*)\s*\]")
NARR_RE = re.compile(r"(?<![\w@])@(N-\d{4})")   # narrative citation: @N-0001 -> Kaya (2022)
NOTE_ID_RE = re.compile(r"N-\d{4}")
_ANY_CITE_RE = re.compile(CITE_RE.pattern + "|" + NARR_RE.pattern)

# Citations typed by the model (risk of invented author/year): (Kaya, 2022), Kaya et al. (2022), [3], [1-4]
_CONNECTOR = "|".join(merged(AUTHOR_CONNECTORS))
_UP = UPPER_LETTERS
MANUAL_CITE_RES = [
    re.compile(rf"\(\s*[{_UP}][\w'’-]+(?:\s+(?:{_CONNECTOR})[^()]{{0,40}}?)?,?\s+(?:1[89]|20)\d\d[a-z]?(?:\s*[,;][^()]*)?\)"),
    re.compile(rf"[{_UP}][\w'’-]+(?:\s+(?:{_CONNECTOR})(?:\s+[{_UP}][\w'’-]+)?)?\s+\((?:1[89]|20)\d\d[a-z]?\)"),
    re.compile(r"\[\d{1,3}(?:\s*[-–,]\s*\d{1,3})*\]"),
]

# Figure / table / equation: mentioned in the text as @fig:x, placed on a line of its own as [[fig:x]]
LABEL = r"(?:fig|tbl|eq):[a-z0-9_-]+"
XREF_RE = re.compile(rf"(?<![\w@])@({LABEL})")
PLACE_RE = re.compile(rf"^[ \t]*\[\[({LABEL})\]\][ \t]*$", re.M)
# Hand-typed object number ("Table 2", "Figure 3", "Eq. (1)"): the system assigns numbers
MANUAL_XREF_RE = re.compile(rf"(?<!\w)(?:{'|'.join(merged(OBJECT_NAMES))})\s*\(?\d+\)?", re.I)

# Sentence resting on the user's own data: [D:measure.csv] (data file) or [D:screening] (screening log).
# Not a bibliography entry; removed on output. Numbers in the sentence are checked against that data.
DATA_RE = re.compile(r"\[D:([\w./\-]+)\]")   # sub-folders allowed: [D:results/tables/t1.csv]
# Fixed results folder: data tags in results sections may only point here (or to [D:screening]).
RESULTS_FOLDER = "results"
SCREENING_TAG = "screening"

# "%12,5", "12.5%", "1.250", "0,03" ...
NUM_RE = re.compile(r"(?<![\w.,])%?\s?(\d+(?:[.,]\d+)*)\s?%?(?![\w])")
QUOTE_RE = re.compile(r"[“\"]([^”\"]{8,})[”\"]")
QUOTE_ANY_RE = re.compile(r"[“\"]([^”\"]+)[”\"]")
SENT_SPLIT_RE = re.compile(rf"(?<=[.!?…])\s+(?=[\"“(\[@{_UP}0-9])")
# Abbreviation definition: "Body Mass Index (BMI)"
ABBR_DEF_RE = re.compile(rf"([A-Za-zÇĞİÖŞÜçğıöşü][\w'’-]*(?:\s+[\w'’-]+){{0,6}})\s*\(([{_UP}]{{2,6}})s?\)")

_HYPHEN_BREAK = re.compile(r"(\w)[-­]\s*\n\s*(\w)")
_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "‘": "'", "’": "'"})
_DASHES = re.compile(r"[‐-―]")

# A sentence sharing this many consecutive words with a source (outside quotation marks) is copied.
COPY_RUN_WORDS = 8


# ───────────── Text primitives ─────────────

def strip_cites(text: str, repl: str = " ") -> str:
    """Remove citation, data and object tags (so their digits are not counted as numbers)."""
    text = DATA_RE.sub(repl, PLACE_RE.sub(repl, text))
    return XREF_RE.sub(repl, NARR_RE.sub(repl, CITE_RE.sub(repl, text)))


def normalize(s: str) -> str:
    """Simplify text for comparison (PDF line-break hyphens, quotation marks, whitespace, case)."""
    s = unicodedata.normalize("NFKC", s)
    s = _HYPHEN_BREAK.sub(r"\1\2", s)
    s = s.translate(_QUOTES)
    s = _DASHES.sub("-", s)
    s = re.sub(r"\s+", " ", s)
    return s.casefold().strip()


def find_markers(text_norm: str, markers: Iterable[str]) -> list[str]:
    """Markers that match at a word start in normalized text (suffixes free, punctuation ignored)."""
    t = " " + re.sub(r"[^\w'’-]+", " ", text_norm) + " "
    return [m.strip() for m in markers if (" " + m) in t]


def first_word(s: str) -> str:
    w = s.split()
    return normalize(w[0]).strip(",.;:\"'“”()") if w else ""


def quote_found(quote: str, haystack: str) -> bool:
    """Is the quote verbatim (after normalization) in the source text?

    A quote shortened with '...' or '…' is matched part by part, in order.
    """
    hay = normalize(haystack)
    parts = [normalize(p) for p in re.split(r"\.\.\.|…|\[\.\.\.\]", quote)]
    parts = [p.strip(" .,;:\"'") for p in parts]
    parts = [p for p in parts if p]
    if not parts:
        return False
    pos = 0
    for p in parts:
        i = hay.find(p, pos)
        if i < 0:
            return False
        pos = i + len(p)
    return True


def _words(s: str) -> list[str]:
    return re.findall(r"[^\W_]+", normalize(s))


def copied_run(sentence: str, source: str, n: int = COPY_RUN_WORDS) -> str:
    """Longest run of consecutive words (at least n) the sentence shares verbatim with the source, or ''.
    Quoted text and citation/data tags are left out of the comparison."""
    sw = _words(QUOTE_RE.sub(" ", strip_cites(sentence)))
    if len(sw) < n or not source:
        return ""
    src = _words(source)
    grams = {tuple(src[i:i + n]) for i in range(len(src) - n + 1)}
    joined = " " + " ".join(src) + " "
    best: list[str] = []
    for i in range(len(sw) - n + 1):
        if tuple(sw[i:i + n]) not in grams:
            continue
        j = i + n
        while j < len(sw) and " " + " ".join(sw[i:j + 1]) + " " in joined:
            j += 1
        if j - i > len(best):
            best = sw[i:j]
    return " ".join(best)


def number_variants(token: str) -> set[str]:
    """'1.250' may be 1250 (Turkish thousands) or 1.25 (English decimal): return both readings."""
    out: set[str] = set()
    t = token.strip()
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", t):   # thousands separators: 1.250.000 / 1,250,000
        out.add(str(int(re.sub(r"[.,]", "", t))))
    m = re.fullmatch(r"(\d+(?:[.,]\d+)*?)(?:[.,](\d+))?", t)   # last separator is the decimal point
    if m:
        whole = re.sub(r"[.,]", "", m.group(1))
        frac = (m.group(2) or "").rstrip("0")
        out.add(f"{int(whole)}.{frac}" if frac else str(int(whole)))
    return out


def numbers_in(text: str) -> set[str]:
    vals: set[str] = set()
    for m in NUM_RE.finditer(text):
        vals |= number_variants(m.group(1))
    return vals


def significant_numbers(text: str, include_single: bool = False) -> list[str]:
    """Numbers to check. By default single-digit integers ('3 groups') are skipped to avoid false alarms.
    include_single=True (results section): EVERY number is checked; a small finding such as '7 participants'
    must also be in the user's data."""
    return [m.group(1) for m in NUM_RE.finditer(text)
            if include_single or not re.fullmatch(r"\d", m.group(1))]


def missing_numbers(nums: Iterable[str], pool: str) -> list[str]:
    """Numbers none of whose readings occur in the pool text."""
    available = numbers_in(pool)
    return [n for n in nums if not (number_variants(n) & available)]


def split_sentences(text: str) -> list[str]:
    sents: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = PLACE_RE.sub("", para.strip()).strip()
        if not para or para.startswith("#"):
            continue
        for s in SENT_SPLIT_RE.split(para):
            s = s.strip()
            if not s:
                continue
            # A citation tag placed after the full stop ("... shows. [N-0001] Next") belongs to the previous sentence.
            m = re.match(r"(?:" + CITE_RE.pattern + r"[\s.]*)+", s)
            if sents and m:
                sents[-1] += " " + m.group(0).strip()
                s = s[m.end():].strip()
                if not s:
                    continue
            sents.append(s)
    return sents


def cited_ids(text: str) -> list[str]:
    """Note ids of bracketed and narrative citations, in text order."""
    ids: list[str] = []
    for m in _ANY_CITE_RE.finditer(text):
        ids.extend(NOTE_ID_RE.findall(m.group(0)))
    return ids


def shorten(sentence: str, limit: int = 160) -> str:
    return sentence if len(sentence) <= limit else sentence[:limit - 3] + "..."


# ───────────── Findings ─────────────

@dataclass
class Finding:
    kind: str
    severity: str  # error | warning | info
    sentence: str
    detail: str = ""


def summarize(findings: Iterable) -> dict:
    """Counts per severity plus every finding as a dict (works for any finding dataclass)."""
    counts: dict[str, int] = {}
    rows = []
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
        rows.append(asdict(f))
    return {"counts": counts, "findings": rows}


# ───────────── Fact checks: one sentence against notes and user data ─────────────

@dataclass
class SentenceFacts:
    """One sentence plus the evidence it can be checked against."""
    sentence: str
    notes: dict[str, dict]
    page_texts: dict[str, str]
    data_texts: dict[str, str]
    results: bool
    copy_sources: str = ""
    short: str = field(init=False)

    def __post_init__(self):
        self.short = shorten(self.sentence)

    @cached_property
    def ids(self) -> list[str]:
        return cited_ids(self.sentence)

    @cached_property
    def known(self) -> list[str]:
        return [i for i in self.ids if i in self.notes]

    @cached_property
    def all_data(self) -> list[str]:
        return DATA_RE.findall(self.sentence)

    @cached_property
    def data(self) -> list[str]:
        """Usable data tags: in a results section only the results folder and the screening log count."""
        if not self.results:
            return self.all_data
        return [d for d in self.all_data if d == SCREENING_TAG or d.startswith(RESULTS_FOLDER + "/")]

    @cached_property
    def known_data(self) -> list[str]:
        return [d for d in self.data if d in self.data_texts]

    @cached_property
    def body(self) -> str:
        return strip_cites(self.sentence, "")

    @cached_property
    def numbers(self) -> list[str]:
        return significant_numbers(self.body.replace(NEEDS_SOURCE, ""), include_single=self.results)

    def note_sources(self) -> str:
        """Quotes and page texts of the cited notes."""
        return " ".join(self.notes[i]["quote"] + " " + self.page_texts.get(i, "") for i in self.known)

    def finding(self, kind: str, severity: str, detail: str) -> Finding:
        return Finding(kind, severity, self.short, detail)


FactCheck = Callable[[SentenceFacts], Iterable[Finding]]
FACT_CHECKS: list[FactCheck] = []


def fact_check(fn: FactCheck) -> FactCheck:
    """Register a sentence-level fact check (run in registration order)."""
    FACT_CHECKS.append(fn)
    return fn


@fact_check
def _unknown_data(s: SentenceFacts):
    for d in s.all_data:
        if d not in s.data_texts:
            yield s.finding("unknown_data", "error",
                            f"Undefined data tag: [D:{d}] (list_datasets; for the screening log use "
                            f"[D:{SCREENING_TAG}]).")


@fact_check
def _results_data_outside_folder(s: SentenceFacts):
    if not s.results:
        return
    for d in s.all_data:
        if d in s.data_texts and d not in s.data:
            yield s.finding("results_data_outside_folder", "error",
                            f"The results section is fed only by the fixed '{RESULTS_FOLDER}/' folder: [D:{d}] "
                            f"is not in it (put the file in {RESULTS_FOLDER}/).")


@fact_check
def _needs_source(s: SentenceFacts):
    if NEEDS_SOURCE in s.sentence:
        yield s.finding("needs_source", "warning", "The writer marked that no source was found.")


@fact_check
def _unknown_citation(s: SentenceFacts):
    for i in s.ids:
        if i not in s.notes:
            yield s.finding("unknown_citation", "error", f"{i} is not in the database.")


@fact_check
def _unverified_note(s: SentenceFacts):
    for i in s.known:
        if not s.notes[i].get("verified"):
            yield s.finding("unverified_note", "warning", f"The quote of note {i} is not verified in the source text.")


@fact_check
def _numbers(s: SentenceFacts):
    nums = s.numbers
    if not nums:
        return
    if s.results:
        if not s.known_data:
            yield s.finding("results_need_data", "error",
                            "Numbers in the results section must come from the user's data: add a [D:file] tag "
                            "(a literature note cannot be the source of a finding): " + ", ".join(nums))
            return
        missing = missing_numbers(nums, " ".join(s.data_texts[d] for d in s.known_data))
        if missing:
            yield s.finding("number_not_in_source", "error", "Not in the data: " + ", ".join(missing))
        return
    if not s.known and not s.known_data:
        yield s.finding("uncited_number", "error",
                        "Sentence with numbers has no citation or data tag: " + ", ".join(nums))
        return
    pool = " ".join(s.notes[i]["claim"] + " " + s.notes[i]["quote"] for i in s.known)
    pool += " " + " ".join(s.page_texts.get(i, "") for i in s.known)
    pool += " " + " ".join(s.data_texts[d] for d in s.known_data)
    missing = missing_numbers(nums, pool)
    if missing:
        if s.known_data and not s.known:
            where = "the data"
        else:
            where = "the cited notes" + (" or the data" if s.known_data else "")
        yield s.finding("number_not_in_source", "error", f"Not in {where}: " + ", ".join(missing))


@fact_check
def _copied_from_source(s: SentenceFacts):
    run = copied_run(s.sentence, s.note_sources() + " " + s.copy_sources)
    if run:
        yield s.finding("copied_from_source", "error",
                        f"{len(run.split())} consecutive words are identical to the source: “{run[:100]}”. Do not "
                        "copy source sentences: say it in your own words and cite. If you must reproduce it "
                        "verbatim, keep it short and put it in quotation marks (direct quote).")


@fact_check
def _quote_not_in_source(s: SentenceFacts):
    for m in QUOTE_RE.finditer(s.body):
        q = m.group(1)
        if not s.known or not quote_found(q, s.note_sources()):
            yield s.finding("quote_not_in_source", "error", f"Quote not found verbatim in the source: “{q[:80]}”")


@fact_check
def _manual_citation(s: SentenceFacts):
    for rx in MANUAL_CITE_RES:
        for m in rx.finditer(s.body):
            yield s.finding("manual_citation", "error",
                            f"Hand-typed citation: '{m.group(0)}'. The author/year may be invented; use a "
                            "[N-xxxx] or @N-xxxx tag.")


@fact_check
def _manual_xref(s: SentenceFacts):
    for m in MANUAL_XREF_RE.finditer(s.body):
        yield s.finding("manual_xref", "error",
                        f"Hand-typed object number: '{m.group(0)}'. Use an @fig:/@tbl:/@eq: tag; the system "
                        "assigns numbers.")


@fact_check
def _uncited_sentence(s: SentenceFacts):
    if not s.ids and not s.data and NEEDS_SOURCE not in s.sentence and not s.numbers:
        yield s.finding("uncited_sentence", "info", "Uncited sentence (needs a source unless it is general knowledge).")


def check_text(text: str, notes: dict[str, dict], page_texts: dict[str, str] | None = None,
               data_texts: dict[str, str] | None = None, results: bool = False,
               copy_sources: str = "") -> list[Finding]:
    """Check a section text against the notes and the user's data.

    notes: {"N-0001": {"claim":..., "quote":..., "verified": 1, "source_id": "S-001"}}
    page_texts: {"N-0001": "<full text of the note's page>"} (optional, for the quote check)
    data_texts: {"measure.csv": "<data file text>", "screening": "<screening report>"} (for [D:...] tags)
    results: results section. Numbers may come ONLY from the user's data; a literature note cannot source a
             finding (risk of presenting another study's finding as one's own).
    copy_sources: source text that uncited sentences are also compared with (e.g. quotes of the notes linked
             to the section); an unquoted copy is a 'copied_from_source' error.
    """
    page_texts = page_texts or {}
    data_texts = data_texts or {}
    findings: list[Finding] = []
    for sent in split_sentences(text):
        facts = SentenceFacts(sent, notes, page_texts, data_texts, results, copy_sources)
        for check in FACT_CHECKS:
            findings.extend(check(facts))
    return findings


# ───────────── Abstract structure ─────────────

def abstract_structure(text: str, rules: dict) -> tuple[list[str], list[str]]:
    """Structural check of an abstract: (rejection reasons, warnings). Checks the measurable preconditions of an
    introduction-body-conclusion arc and its transitions, not writing quality."""
    errors, warns = [], []
    sents = [s for s in SENT_SPLIT_RE.split(" ".join(text.split())) if s.strip()]
    if rules.get("structured"):
        missing = [h for h in rules["headings"] if not re.search(rf"(^|\s){re.escape(h)}\s*:", text)]
        if missing:
            errors.append("structured abstract is missing headings: " + ", ".join(missing) + " (as 'Heading: ...')")
    elif len(sents) < rules["min_sentences"]:
        errors.append(f"{len(sents)} sentences; an introduction-body-conclusion arc needs at least "
                      f"{rules['min_sentences']} sentences")
    long_ = [i + 1 for i, s in enumerate(sents) if len(s.split()) > rules["max_sentence_words"]]
    if long_:
        errors.append(f"sentence(s) over {rules['max_sentence_words']} words: {long_} (split them)")
    firsts = [normalize(s.split()[0]).strip(",.;:") for s in sents if s.split()]
    rep = [i + 1 for i in range(1, len(firsts)) if firsts[i] == firsts[i - 1]]
    if rep:
        warns.append(f"consecutive sentences start with the same word (sentence {rep}): vary the transitions")
    words = len(text.split())
    if words < 0.6 * rules["max_words"]:
        warns.append(f"{words} words; far below the limit ({rules['max_words']}), the findings may be underreported")
    return errors, warns
