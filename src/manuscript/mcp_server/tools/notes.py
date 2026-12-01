"""Notes: verbatim quotes from sources (the only facts a writer may cite) and searching them."""

from __future__ import annotations

import sqlite3

from manuscript.literature.semantic import SemanticIndex
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.quality import checks, style

MAX_SEARCH_RESULTS = 20
RRF_K = 60   # Reciprocal Rank Fusion constant


def format_note(r: sqlite3.Row) -> str:
    flag = "" if r["verified"] else " ⚠unverified"
    pg = " abstract" if r["page"] == 0 else (f" p.{r['page']}" if r["page"] else "")
    lv = r["level"] if "level" in r.keys() else 1
    return (f"{r['id']} [{r['source_id']}{pg}{flag} · level {lv}: {style.SOURCE_LEVELS[lv]}] {r['claim']} — "
            f"“{r['quote']}”")


def _check_level(level: int) -> int:
    if level not in style.SOURCE_LEVELS:
        raise ValueError("level: 1 (primary: the source's own finding), 2 (secondary: a finding the source reports "
                         "from another work), 3 (tertiary: review/book/encyclopedia synthesis)")
    return level


class NoteTools(ToolGroup):
    def add_note(self, source_id: str, claim: str, quote: str, page: int | None = None,
                 sections: list[str] | None = None, level: int = 1) -> str:
        """Add a note from a source. 'quote' must be VERBATIM from the source; if it is not found in the source text
        the note is REJECTED. For a source without full text the note is stored as 'unverified'.
        sections: sections the note will be used in (e.g. ["2","3.1"]); the coverage report is based on this.
        level: source level. 1 = primary (the quote is the source's OWN finding/data), 2 = secondary (the source
        reports another work's finding), 3 = tertiary (review, book, encyclopedia: synthesis/general knowledge).
        The writer chooses the reporting verb accordingly."""
        _check_level(level)
        if not self.db.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
            raise ValueError(f"No such source: {source_id}")
        tag = self._sections_tag(sections)
        if page is not None:
            pages = self.db.execute("SELECT text FROM pages WHERE source_id=? AND page=?",
                                    (source_id, page)).fetchall()
        else:
            pages = self.db.execute("SELECT text FROM pages WHERE source_id=?", (source_id,)).fetchall()
        has_fulltext = self.db.execute("SELECT 1 FROM pages WHERE source_id=? LIMIT 1", (source_id,)).fetchone()
        verified = 0
        if has_fulltext:
            if not any(checks.quote_found(quote, p["text"]) for p in pages):
                where = f"on page {page}" if page else "in the source"
                raise ValueError(f"Quote not found verbatim {where}; note rejected. "
                                 "Check the text with read_source_page and copy the exact quote.")
            verified = 1
        with self.db.transaction():
            nid = self.db.next_id("notes", "N-", 4)
            self.db.execute("INSERT INTO notes(id,source_id,claim,quote,page,verified,created_by,sections,level) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (nid, source_id, claim, quote, page, verified, self.ctx.role, tag, level))
        return f"{nid} ({'verified' if verified else 'UNVERIFIED: no full text'})"

    def tag_note(self, note_id: str, sections: list[str]) -> str:
        """Link an existing note to sections (added to its current tags)."""
        row = self.db.execute("SELECT sections FROM notes WHERE id=?", (note_id,)).fetchone()
        if not row:
            raise ValueError("No such note.")
        old = [s for s in row["sections"].split(",") if s]
        tag = self._sections_tag(old + [str(s) for s in sections])
        with self.db.transaction():
            self.db.execute("UPDATE notes SET sections=? WHERE id=?", (tag, note_id))
        return f"ok {tag.strip(',')}"

    def set_note_level(self, note_id: str, level: int) -> str:
        """Correct a note's source level: 1 primary, 2 secondary (reported), 3 tertiary (review/book)."""
        _check_level(level)
        with self.db.transaction():
            if not self.db.execute("UPDATE notes SET level=? WHERE id=?", (level, note_id)).rowcount:
                raise ValueError("No such note.")
        return f"ok {note_id}: {style.SOURCE_LEVELS[level]}"

    def get_section_notes(self, section_id: str) -> str:
        """Notes linked to a section (the writer uses these first; no search needed)."""
        self.ctx.section(section_id)
        rows = self.db.execute("SELECT * FROM notes WHERE sections LIKE ? ORDER BY id",
                               (f"%,{section_id},%",)).fetchall()
        return "\n".join(format_note(r) for r in rows) or "(no notes linked to this section — try search_notes)"

    def search_notes(self, query: str, k: int = 5) -> str:
        """Search the notes (the k most relevant). Keyword matching and (if installed) semantic search are
        combined; a query in one language also finds notes in another. When writing, cite ONLY these notes."""
        k = max(1, min(int(k), MAX_SEARCH_RESULTS))
        if not query.strip():
            raise ValueError("Empty query.")
        pool = k * 4
        rankings = [self._fts_ids(query, pool)]
        index = SemanticIndex.open(self.db)
        if index is not None:
            rankings.append([nid for nid, _ in index.search(query, pool)])
        # Reciprocal Rank Fusion: merges the two rankings without scale problems
        score: dict[str, float] = {}
        for ranking in rankings:
            for rank, nid in enumerate(ranking):
                score[nid] = score.get(nid, 0.0) + 1.0 / (RRF_K + rank)
        ids = sorted(score, key=score.get, reverse=True)[:k]
        if not ids:
            return f"(no matching notes — do not write the claim, or add {checks.NEEDS_SOURCE})"
        rows = {r["id"]: r for r in self.db.execute(
            f"SELECT * FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids)}
        return "\n".join(format_note(rows[i]) for i in ids)

    def get_notes(self, ids: list[str]) -> str:
        """The notes with the given ids."""
        rows = self.db.execute(f"SELECT * FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        return "\n".join(format_note(r) for r in rows) or "(not found)"

    def _sections_tag(self, sections: list[str] | None) -> str:
        if not sections:
            return ""
        ids = [str(s) for s in sections]
        known = {r["id"] for r in self.db.execute("SELECT id FROM sections")}
        bad = [s for s in ids if s not in known]
        if bad:
            raise ValueError(f"Unknown section: {', '.join(bad)}")
        return "," + ",".join(dict.fromkeys(ids)) + ","

    def _fts_ids(self, query: str, limit: int) -> list[str]:
        terms = [t for t in query.replace('"', " ").split() if t]
        fts = " OR ".join(f'"{t}"' for t in terms)
        return [r["id"] for r in self.db.execute(
            "SELECT n.id FROM notes_fts f JOIN notes n ON n.rowid=f.rowid "
            "WHERE notes_fts MATCH ? ORDER BY bm25(notes_fts) LIMIT ?", (fts, limit))]
