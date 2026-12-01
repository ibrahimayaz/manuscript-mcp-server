"""Assembles the sections into a Markdown manuscript preview with a reference list built BY CODE.

The reference list comes from the cited note ids, never from text a model wrote, so a fabricated reference is
technically impossible. The preview approximates the chosen citation style and language; the final format
(Word/LaTeX/PDF) is produced by Pandoc + CSL (see export.py / submission.py).
"""

from __future__ import annotations

import difflib
import json
import sqlite3

from manuscript.profiles.citation import current_style, max_refs
from manuscript.profiles.citation_rendering import render_preview
from manuscript.profiles.language import Language, current_language
from manuscript.profiles.project_settings import missing_settings
from manuscript.quality import xref
from manuscript.storage.database import Database


def format_reference(s: sqlite3.Row, L: Language, n: int | None = None) -> str:
    parts = [f"[{n}]"] if n is not None else []
    parts.append(s["authors"] or "Anon.")
    parts.append(f"({s['year']})." if s["year"] else f"({L.no_date}).")
    parts.append(f"{s['title']}.")
    if s["venue"]:
        parts.append(f"*{s['venue']}*.")
    if s["doi"]:
        parts.append(f"https://doi.org/{s['doi']}")
    return " ".join(parts)


class ManuscriptAssembler:
    """Builds previews and stores them as numbered versions in the manuscripts table."""

    def __init__(self, db: Database):
        self.db = db

    def build(self) -> tuple[str, list[str]]:
        """(manuscript text, warnings)."""
        db = self.db
        order: dict[str, int] = {}  # source_id -> number (order of first appearance)
        warnings: list[str] = []
        style, L = current_style(db), current_language(db)
        warnings += [f"Setting not chosen: {m}" for m in missing_settings(db)]

        out = [f"# {db.get_meta('title', 'Untitled')}", ""]
        abstract = db.get_meta("abstract")
        if abstract:
            kw = json.loads(db.get_meta("abstract_keywords", "[]"))
            out += [f"**{L.abstract}.** {abstract}", "", f"**{L.keywords}:** {', '.join(kw)}", ""]
        secs = db.execute("SELECT * FROM sections ORDER BY ord").fetchall()
        nums = xref.numbering([(s["id"], s["text"]) for s in secs], xref.objects(db))
        n_err = sum(1 for f in xref.analyze(db) if f.severity == "error")
        if n_err:
            warnings.append(f"Figure/table/equation check found {n_err} error(s) (check_xrefs)")
        for sec in secs:
            out += [f"{'#' * (sec['id'].count('.') + 2)} {sec['id']} {sec['title']}", ""]
            if sec["text"].strip():
                body = render_preview(db, sec["text"].strip(), order, warnings)
                out.append(xref.render(db, body, nums, L, warnings))
            else:
                warnings.append(f"Section {sec['id']} is empty.")
                out.append("_[empty section]_")
            out.append("")

        if order:
            out += [f"## {L.references}", ""]
            rows = {r["id"]: r for r in db.execute("SELECT * FROM sources")}
            if style.is_numeric:
                for sid, n in sorted(order.items(), key=lambda kv: kv[1]):
                    out.append(format_reference(rows[sid], L, n))
            else:  # author-date / author-page: alphabetical
                for sid in sorted(order, key=lambda s: ((rows[s]["authors"] or "").casefold(), rows[s]["year"] or 0)):
                    out.append(format_reference(rows[sid], L))
            out.append("")
            lim = max_refs(db)
            if lim and len(order) > lim:
                warnings.append(f"Reference limit exceeded: {len(order)}/{lim} sources cited")
        return "\n".join(out), warnings

    def snapshot(self) -> tuple[int, str, list[str]]:
        """Builds and stores a new version: (version, text, warnings)."""
        text, warnings = self.build()
        with self.db.transaction():
            v = self.db.execute("SELECT COALESCE(MAX(version),0)+1 AS v FROM manuscripts").fetchone()["v"]
            self.db.execute("INSERT INTO manuscripts(version, text) VALUES(?,?)", (v, text))
        return v, text, warnings

    def diff(self, v_from: int, v_to: int | None = None) -> str:
        db = self.db
        if v_to is None:
            v_to = db.execute("SELECT MAX(version) AS v FROM manuscripts").fetchone()["v"]
        a = db.execute("SELECT text FROM manuscripts WHERE version=?", (v_from,)).fetchone()
        b = db.execute("SELECT text FROM manuscripts WHERE version=?", (v_to,)).fetchone()
        if not a or not b:
            raise ValueError("Version not found.")
        lines = difflib.unified_diff(
            a["text"].splitlines(), b["text"].splitlines(), f"v{v_from}", f"v{v_to}", n=1, lineterm=""
        )
        return "\n".join(lines) or "(no difference)"
