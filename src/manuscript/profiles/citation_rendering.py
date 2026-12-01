"""Turning citation tags into text: reviewer preview, Pandoc citations, BibTeX keys and entries."""

from __future__ import annotations

import re
import sqlite3
import unicodedata

from manuscript.profiles.citation import CitationFamily, current_style
from manuscript.profiles.language import Language, current_language
from manuscript.quality.checks import CITE_RE, DATA_RE, NARR_RE, NOTE_ID_RE, QUOTE_ANY_RE
from manuscript.storage.database import Database


# ───────────── Author names and keys ─────────────

def author_families(authors: str) -> list[str]:
    """Family names from 'Kaya, A.; Demir, B.'."""
    out = []
    for a in (authors or "").split(";"):
        a = a.strip()
        if a:
            out.append(a.split(",")[0].strip())
    return out


def author_label(families: list[str], language: Language) -> str:
    """'Kaya', 'Kaya and Demir' or 'Kaya et al.' in the manuscript language."""
    if not families:
        return "Anon."
    if len(families) == 1:
        return families[0]
    if len(families) == 2:
        return f"{families[0]} {language.and_word} {families[1]}"
    return f"{families[0]} {language.et_al}"


def _ascii(s: str) -> str:
    s = s.replace("ı", "i").replace("İ", "I")
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def bib_keys(sources: list[sqlite3.Row]) -> dict[str, str]:
    """Source id → BibTeX key (kaya2022, kaya2022a ...). Deterministic in source-id order."""
    keys: dict[str, str] = {}
    used: set[str] = set()
    for s in sorted(sources, key=lambda r: r["id"]):
        fam = (author_families(s["authors"]) or [s["title"].split()[0] if s["title"] else "anon"])[0]
        base = re.sub(r"[^a-z0-9]", "", _ascii(fam).lower()) or "anon"
        base += str(s["year"] or "nd")
        key, i = base, 0
        while key in used:
            key = base + "abcdefghijklmnopqrstuvwxyz"[i]
            i += 1
        used.add(key)
        keys[s["id"]] = key
    return keys


def _drop_data_tags(text: str) -> str:
    """[D:...] tags never reach the output; removed together with the preceding blank."""
    return re.sub(r"[ \t]*" + DATA_RE.pattern, "", text)


# ───────────── Preview (the Markdown reviewers read) ─────────────

def render_preview(db: Database, text: str, order: dict[str, int], warnings: list[str]) -> str:
    """Renders tags roughly like the chosen style (Pandoc produces the final form).
    order: source → number for numeric styles (order of first appearance; updated in place)."""
    style, lang = current_style(db), current_language(db)
    note_src = {r["id"]: r["source_id"] for r in db.execute("SELECT id, source_id FROM notes")}
    src = {r["id"]: r for r in db.execute("SELECT * FROM sources")}

    def number(sid: str) -> int:
        if sid not in order:
            order[sid] = len(order) + 1
        return order[sid]

    def sources_of(ids: list[str]) -> list[str]:
        out = []
        for nid in ids:
            sid = note_src.get(nid)
            if sid is None:
                warnings.append(f"Unknown note: {nid}")
            elif sid not in out:
                out.append(sid)
        return out

    def label(sid: str) -> str:
        return author_label(author_families(src[sid]["authors"]), lang)

    def paren(m: re.Match) -> str:
        sids = sources_of(NOTE_ID_RE.findall(m.group(1)))
        if not sids:
            return "[?]"
        if style.is_numeric:
            return "[" + ", ".join(str(n) for n in sorted(number(s) for s in sids)) + "]"
        for s in sids:
            number(s)
        if style.family == CitationFamily.AUTHOR_PAGE:
            return "(" + "; ".join(label(s) for s in sids) + ")"
        return "(" + "; ".join(f"{label(s)}, {src[s]['year'] or lang.no_date}" for s in sids) + ")"

    def narr(m: re.Match) -> str:
        sids = sources_of([m.group(1)])
        if not sids:
            return "[?]"
        s = sids[0]
        n = number(s)
        if style.is_numeric:
            return f"{label(s)} [{n}]"
        if style.family == CitationFamily.AUTHOR_PAGE:
            return label(s)
        return f"{label(s)} ({src[s]['year'] or lang.no_date})"

    return _drop_data_tags(NARR_RE.sub(narr, CITE_RE.sub(paren, text)))


# ───────────── Pandoc ─────────────

def _bib_escape(s: str) -> str:
    return re.sub(r"([&%$#_])", r"\\\1", s or "")


def bibtex(sources: list[sqlite3.Row], keys: dict[str, str]) -> str:
    out = []
    for s in sources:
        authors = " and ".join(a.strip() for a in (s["authors"] or "").split(";") if a.strip())
        kind = "article" if s["venue"] else "misc"
        fields = [f"  title = {{{{{_bib_escape(s['title'])}}}}}"]  # double braces keep capitals
        if authors:
            fields.append(f"  author = {{{_bib_escape(authors)}}}")
        if s["year"]:
            fields.append(f"  year = {{{s['year']}}}")
        if s["venue"]:
            fields.append(f"  journal = {{{_bib_escape(s['venue'])}}}")
        if s["doi"]:
            fields.append(f"  doi = {{{s['doi']}}}")
        out.append(f"@{kind}{{{keys[s['id']]},\n" + ",\n".join(fields) + "\n}")
    return "\n\n".join(out) + "\n"


def to_pandoc(db: Database, text: str, keys: dict[str, str], warnings: list[str]) -> str:
    """[N-..] → [@key; @key2], @N-.. → @key. In author-date styles a page locator (in the manuscript language:
    p. / s. / S.) is added when the sentence contains a direct quotation. In numeric styles a narrative citation
    becomes 'Kaya et al. [@key]': Pandoc prints no author name there, so the name comes from the sources table."""
    notes = {r["id"]: r for r in db.execute("SELECT id, source_id, page FROM notes")}
    src = {r["id"]: r for r in db.execute("SELECT id, authors FROM sources")}
    lang = current_language(db)
    numeric = current_style(db).is_numeric

    def key_of(nid: str) -> str | None:
        n = notes.get(nid)
        if n is None:
            warnings.append(f"Unknown note: {nid}")
            return None
        return keys.get(n["source_id"])

    def paren(m: re.Match) -> str:
        ids = NOTE_ID_RE.findall(m.group(1))
        # does the sentence part before this citation contain a direct quotation?
        start = max(text.rfind(". ", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
        has_quote = bool(QUOTE_ANY_RE.search(text[start:m.start()]))
        parts, seen = [], set()
        for nid in ids:
            k = key_of(nid)
            if not k or k in seen:
                continue
            seen.add(k)
            pg = notes[nid]["page"]
            locate = has_quote and pg and pg > 0 and not numeric
            parts.append(f"@{k}, {lang.page} {pg}" if locate else f"@{k}")
        return "[" + "; ".join(parts) + "]" if parts else "[?]"

    def narr(m: re.Match) -> str:
        k = key_of(m.group(1))
        if not k:
            return "[?]"
        if numeric:
            authors = src[notes[m.group(1)]["source_id"]]["authors"]
            return f"{author_label(author_families(authors), lang)} [@{k}]"
        return f"@{k}"

    return _drop_data_tags(NARR_RE.sub(narr, CITE_RE.sub(paren, text)))
