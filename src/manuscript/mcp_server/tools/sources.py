"""Literature: searching (OpenAlex), screening, adding sources and reading their pages."""

from __future__ import annotations

from manuscript.literature import ingest
from manuscript.literature.ingest import SourceLibrary, clean_doi
from manuscript.literature.screening import ScreeningDecision
from manuscript.mcp_server.services import OUT_OF_SCOPE_PREFIX, screening_report
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.profiles.citation import ref_budget
from manuscript.profiles.literature_scope import LiteratureScope, load_scope
from manuscript.results import data_dir

MAX_RESULTS = 25
ABSTRACT_PREVIEW_CHARS = 220
OUT_OF_SCOPE_REASON = "out-of-scope reason: "   # stored in the search log's filters


class SourceTools(ToolGroup):
    def list_sources(self) -> str:
        """Registered sources (id | authors | year | title | note count)."""
        rows = self.db.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM notes n WHERE n.source_id=s.id) AS n_notes, "
            "(SELECT COUNT(*) FROM pages p WHERE p.source_id=s.id) AS n_pages FROM sources s ORDER BY s.id"
        ).fetchall()
        return "\n".join(
            f"{r['id']} | {r['authors'][:40]} | {r['year'] or '-'} | {r['title'][:80]} | "
            f"{r['n_notes']} notes | {r['n_pages']} pages | {r['meta_origin']}"
            for r in rows) or "(no sources)"

    def add_source_doi(self, doi: str, fetch_pdf: bool = True, outside_range_reason: str = "") -> str:
        """Add a source by DOI. Metadata from Crossref; the abstract from OpenAlex is stored as page 0.
        fetch_pdf=True: an open-access PDF, if any, is downloaded and stored page by page (full text = verifiable
        notes). A work outside the literature scope (year/access) is added only with outside_range_reason; the
        reason goes into the screening report. Marked 'included' in the screening log."""
        used, lim = ref_budget(self.db)
        if lim is not None and used >= lim:  # before the network query: no pointless search when the cap is reached
            raise ValueError(f"Reference cap reached: {used}/{lim}. No new sources; take notes from the existing ones.")
        meta = ingest.crossref.lookup(doi)
        try:
            work = ingest.openalex.work_by_doi(doi)
        except Exception:
            work = None  # OpenAlex unreachable: the source is still added (access type cannot be checked)
        note = ""
        scope = load_scope(self.db)
        if scope:
            year = (work or {}).get("year") or meta["year"]
            if work:
                why = scope.exclusion_reason(year, work["oa_status"], work.get("source_type"), work.get("source_is_oa"))
            else:
                why = "" if scope.covers_year(year) else f"year {year or '?'} outside the scope"
            if why and not outside_range_reason.strip():
                raise ValueError(f"Out of scope: {why}. If really needed (e.g. a foundational theoretical work) "
                                 "give a reason with outside_range_reason.")
            if why:
                note = f"{OUT_OF_SCOPE_PREFIX}{why} — reason: {outside_range_reason.strip()}"
        library = SourceLibrary(self.db)
        sid = library.add(meta_origin="crossref", **meta)
        status = []
        if work and work["abstract"]:
            library.add_abstract(sid, work["abstract"])
            status.append("abstract on page 0")
        else:
            status.append("no abstract")
        if fetch_pdf:
            status.append(self._store_fulltext(sid, work["pdf_urls"] if work else []))
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO screening(doi, title, year, decision, reason, source_id) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(doi) DO UPDATE SET decision=excluded.decision, "
                "reason=excluded.reason, source_id=excluded.source_id, updated=datetime('now')",
                (clean_doi(doi), meta["title"], meta["year"], ScreeningDecision.INCLUDED, note, sid))
        if note:
            status.append(note)
        return f"{sid}: {meta['title']} ({meta['year']}) [{'; '.join(status)}]"

    def fetch_fulltext(self, source_id: str) -> str:
        """Try to download the open-access PDF of a registered source (with a DOI) later."""
        row = self.db.execute("SELECT doi FROM sources WHERE id=?", (source_id,)).fetchone()
        if not row or not row["doi"]:
            raise ValueError("No such source, or it has no DOI.")
        work = ingest.openalex.work_by_doi(row["doi"])
        return self._store_fulltext(source_id, work["pdf_urls"] if work else [])

    def find_related_work(self, query: str, k: int = 8, from_year: int | None = None, to_year: int | None = None,
                          access: list[str] | None = None, outside_range_reason: str = "") -> str:
        """Search OpenAlex for related literature; the user's literature scope (year range, access type) is applied
        AUTOMATICALLY. from_year/to_year/access only NARROW it; widening the scope requires outside_range_reason.
        Article access: gold, diamond (free journal), hybrid (paid open article in a subscription journal), bronze,
        green, closed; journal type: hybrid-journal (subscription/hybrid) or oa-journal. '+PDF' = full text can be
        downloaded; for a closed article only the abstract (page 0) is read. Results are NOT added: add them with
        add_source_doi or exclude them with a reason using screen."""
        k = max(1, min(int(k), MAX_RESULTS))
        reason = outside_range_reason.strip()
        filters = self._scope().filters(from_year, to_year, access, outside=bool(reason))
        works = ingest.openalex.search(query, k=k, filters=filters)
        self._log_search("openalex", query,
                         ", ".join(filters) + (f" | {OUT_OF_SCOPE_REASON}{reason}" if reason else ""), works)
        return self._format_works(works)

    def citation_chain(self, doi: str, direction: str = "backward", k: int = 10,
                       outside_range_reason: str = "") -> str:
        """Citation chain (snowballing). direction='backward': the work's reference list; 'forward': later works
        citing it. The literature scope is applied; for the backward chain the most cited works outside the scope
        are listed separately (they may be foundational: add with add_source_doi(..., outside_range_reason=...))."""
        if direction not in ("backward", "forward"):
            raise ValueError("direction: backward | forward")
        k = max(1, min(int(k), MAX_RESULTS))
        scope, reason = self._scope(), outside_range_reason.strip()
        note = ""
        if direction == "forward":
            filters = [] if reason else scope.filters()
            works = ingest.openalex.forward(doi, k, filters)
            flt = ", ".join(filters) or f"{OUT_OF_SCOPE_REASON}{reason}"
        else:
            refs = ingest.openalex.backward(doi, 200)
            if reason:
                works, flt = refs[:k], f"{OUT_OF_SCOPE_REASON}{reason}"
            else:
                def why(w):
                    return scope.exclusion_reason(w["year"], w["oa_status"], w.get("source_type"),
                                                  w.get("source_is_oa"))
                inside = [w for w in refs if not why(w)]
                outside = [w for w in refs if why(w)]
                works, flt = inside[:k], ", ".join(scope.filters())
                if outside:
                    note = (f"\n\n{len(outside)} referenced works outside the scope are not shown. The most cited "
                            "(may be foundational; add with a reason if needed):\n"
                            + "\n".join(f"  {w['doi'] or '-'} | {w['year'] or '-'} | {w['title'][:90]} | cited "
                                        f"{w['cited_by']} | {why(w)}" for w in outside[:3]))
        self._log_search(f"openalex:{direction}", clean_doi(doi) or doi, flt, works)
        return self._format_works(works) + note

    def screen(self, doi: str, decision: str, reason: str = "") -> str:
        """Screening decision: 'excluded' (reason required, e.g. 'off topic', 'unsuitable method', 'no full text')
        or 'pending'. To include a work use add_source_doi."""
        if decision not in (ScreeningDecision.EXCLUDED, ScreeningDecision.PENDING):
            raise ValueError("decision: excluded | pending (use add_source_doi to include)")
        if decision == ScreeningDecision.EXCLUDED and not reason.strip():
            raise ValueError("A reason is required for exclusion.")
        with self.db.transaction():
            cur = self.db.execute("UPDATE screening SET decision=?, reason=?, updated=datetime('now') "
                                  "WHERE doi=? AND decision!=?",
                                  (decision, reason.strip(), clean_doi(doi), ScreeningDecision.INCLUDED))
            if cur.rowcount == 0:
                raise ValueError("Not in the screening log, or already included.")
        return "ok"

    def screening_report(self) -> str:
        """PRISMA-like screening report (for the methods section): searches, record counts, included/excluded
        (with reasons), full-text status."""
        return screening_report(self.db)

    def add_source_pdf(self, path: str, doi: str | None = None) -> str:
        """Add a local PDF as a source (page texts are stored; with a DOI the metadata comes from Crossref)."""
        return SourceLibrary(self.db).add_pdf(path, doi=doi)

    def read_source_page(self, source_id: str, page: int) -> str:
        """Text of one page of a source (for taking notes)."""
        row = self.db.execute("SELECT text FROM pages WHERE source_id=? AND page=?", (source_id, page)).fetchone()
        if not row:
            raise ValueError("No such page.")
        return row["text"]

    def _scope(self) -> LiteratureScope:
        scope = load_scope(self.db)
        if scope is None:
            raise ValueError("The literature scope (date range, access type) has not been chosen. The user chooses "
                             "it with 'manuscript literature'; searching comes after that.")
        return scope

    def _store_fulltext(self, sid: str, pdf_urls: list[str]) -> str:
        """Download the open-access PDF and store its pages; returns a status description."""
        if not pdf_urls:
            return "no open-access PDF"
        dest = data_dir(self.db) / "pdfs" / f"{sid}.pdf"
        pages, msg = ingest.pdf_fetcher.fetch_fulltext(pdf_urls, dest)
        if pages:
            SourceLibrary(self.db).attach_fulltext(sid, pages, dest)
        return msg

    def _log_search(self, engine: str, query: str, filters: str, works: list[dict]) -> int:
        with self.db.transaction():
            cur = self.db.execute("INSERT INTO searches(role, engine, query, filters, n_results) VALUES(?,?,?,?,?)",
                                  (self.ctx.role, engine, query, filters, len(works)))
            search_id = cur.lastrowid
            for w in works:
                if w["doi"]:
                    self.db.execute("INSERT OR IGNORE INTO screening(doi, title, year, search_id, decision) "
                                    "VALUES(?,?,?,?,?)",
                                    (w["doi"], w["title"], w["year"], search_id, ScreeningDecision.PENDING))
        return search_id

    def _format_works(self, works: list[dict]) -> str:
        if not works:
            return "(no results)"
        # Already in the source pool (also those added by hand, e.g. from a PDF) and already excluded
        sources = {r["doi"]: r["id"] for r in self.db.execute(
            "SELECT id, lower(doi) AS doi FROM sources WHERE doi IS NOT NULL")}
        excluded = {r["doi"] for r in self.db.execute("SELECT doi FROM screening WHERE decision=?",
                                                      (ScreeningDecision.EXCLUDED,))}
        lines = []
        for w in works:
            tag = ""
            if w["doi"] in sources:
                tag = f" [registered {sources[w['doi']]}]"
            elif w["doi"] in excluded:
                tag = f" [{ScreeningDecision.EXCLUDED}]"
            kind = {True: " oa-journal", False: " hybrid-journal"}.get(w.get("source_is_oa"), "") \
                if w.get("source_type") == "journal" else ""
            acc = f" | {w.get('oa_status', 'closed')}" + ("+PDF" if w["pdf_urls"] else "") + kind
            abstract = w["abstract"][:ABSTRACT_PREVIEW_CHARS] + ("…" if len(w["abstract"]) > ABSTRACT_PREVIEW_CHARS
                                                                 else "")
            lines.append(f"{w['doi'] or '(no DOI)'} | {w['year'] or '-'} | {w['first_author']} | "
                         f"{w['title'][:110]} | {w['venue'][:40]} | cited {w['cited_by']}{acc}{tag}"
                         + (f"\n   {abstract}" if abstract else ""))
        return "\n".join(lines)
