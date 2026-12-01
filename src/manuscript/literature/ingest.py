"""Source intake: PDF text (page by page), DOI metadata, OpenAlex discovery.

Metadata (authors, year, venue) is never asked of the model; it comes from Crossref.
OpenAlex: literature search, abstracts, open-access PDF links, citation chains.
The HTTP module is injectable (`http=`) so tests can replace the network.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import httpx

from manuscript.profiles.citation import max_refs
from manuscript.storage.database import Database

CROSSREF_URL = "https://api.crossref.org/works/"
OPENALEX_URL = "https://api.openalex.org/works"
# Generic client name; no personal data (e-mail etc.) is sent.
USER_AGENT = "manuscript-mcp/0.1 (academic writing tool)"

LIST_FIELDS = ("id,doi,title,publication_year,authorships,primary_location,cited_by_count,"
               "abstract_inverted_index,open_access,best_oa_location")
DETAIL_FIELDS = LIST_FIELDS + ",locations,referenced_works"
PDF_MAX_BYTES = 40 * 1024 * 1024
MIN_FULLTEXT_CHARS = 500   # below this the PDF is a scanned image without a text layer


def clean_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    d = doi.strip().lower()
    for p in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        d = d.removeprefix(p)
    return d or None


def reconstruct_abstract(inv: dict[str, list[int]] | None) -> str:
    """OpenAlex gives the abstract as an inverted index {"word": [positions]} -> plain text."""
    if not inv:
        return ""
    pos = {i: w for w, idxs in inv.items() for i in idxs}
    return " ".join(pos[i] for i in sorted(pos))


def pdf_pages(path: str | Path) -> list[str]:
    from pypdf import PdfReader

    return [(p.extract_text() or "") for p in PdfReader(str(path)).pages]


# ───────────── OpenAlex ─────────────

class OpenAlexClient:
    """OpenAlex works API. Works are returned as flat dicts (see `_work`)."""

    def __init__(self, http=httpx, api_key: str | None = None, timeout: float = 20.0):
        self._http = http
        self._api_key = api_key
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {"User-Agent": USER_AGENT}
        key = self._api_key or os.environ.get("OPENALEX_API_KEY")
        if key:  # optional; raises the daily limit
            h["Authorization"] = f"Bearer {key}"
        return h

    def _get(self, url: str, params: dict) -> httpx.Response:
        return self._http.get(url, params=params, headers=self._headers(), timeout=self._timeout)

    def _results(self, params: dict) -> list[dict]:
        r = self._get(OPENALEX_URL, params)
        r.raise_for_status()
        return [self._work(w) for w in r.json().get("results", [])]

    @staticmethod
    def _short_id(openalex_id: str | None) -> str:
        return (openalex_id or "").rsplit("/", 1)[-1]

    @staticmethod
    def _pdf_urls(w: dict) -> list[str]:
        urls: list[str] = []
        for loc in [w.get("best_oa_location")] + list(w.get("locations") or []):
            u = (loc or {}).get("pdf_url")
            if u and u not in urls:
                urls.append(u)
        return urls

    @classmethod
    def _work(cls, w: dict) -> dict:
        auths = w.get("authorships") or []
        first = ((auths[0].get("author") or {}).get("display_name") if auths else "") or ""
        source = (w.get("primary_location") or {}).get("source") or {}
        oa = w.get("open_access") or {}
        return {
            "id": cls._short_id(w.get("id")),
            "doi": clean_doi(w.get("doi")),
            "title": w.get("title") or "",
            "year": w.get("publication_year"),
            "first_author": first + (" et al." if len(auths) > 1 else ""),
            "venue": source.get("display_name") or "",
            "cited_by": w.get("cited_by_count") or 0,
            "abstract": reconstruct_abstract(w.get("abstract_inverted_index")),
            "is_oa": bool(oa.get("is_oa")),
            "oa_status": oa.get("oa_status") or "closed",
            "source_type": source.get("type"),     # journal | repository | conference | book series ...
            "source_is_oa": source.get("is_oa"),   # True: fully open-access journal; False: subscription/hybrid
            "pdf_urls": cls._pdf_urls(w),
            "referenced_works": [cls._short_id(r) for r in (w.get("referenced_works") or [])],
        }

    def search(self, query: str, k: int = 8, filters: list[str] | None = None) -> list[dict]:
        """filters: OpenAlex filter parts (literature_scope.filters), e.g. ['publication_year:2015-2025',
        'open_access.oa_status:gold|hybrid']."""
        params: dict[str, str | int] = {"search": query, "per_page": max(1, min(k, 25)), "select": LIST_FIELDS}
        if filters:
            params["filter"] = ",".join(filters)
        return self._results(params)

    def work_by_doi(self, doi: str) -> dict | None:
        r = self._get(f"{OPENALEX_URL}/doi:{clean_doi(doi)}", {"select": DETAIL_FIELDS})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return self._work(r.json())

    def _require(self, doi: str) -> dict:
        w = self.work_by_doi(doi)
        if not w:
            raise ValueError(f"Not found in OpenAlex: {doi}")
        return w

    def backward(self, doi: str, k: int = 10) -> list[dict]:
        """Backward chain: the works in this work's REFERENCE LIST, most cited first. The scope filter is applied
        by the caller, so it can report how many works were dropped and why (reference lists hold old works)."""
        refs = self._require(doi)["referenced_works"]
        out: list[dict] = []
        for i in range(0, len(refs), 50):
            out += self._results({"filter": "openalex_id:" + "|".join(refs[i:i + 50]), "per_page": 50,
                                  "select": LIST_FIELDS})
        out.sort(key=lambda x: x["cited_by"], reverse=True)
        return out

    def forward(self, doi: str, k: int = 10, filters: list[str] | None = None) -> list[dict]:
        """Forward chain: works that CITE this work, most cited first, scope-filtered."""
        w = self._require(doi)
        return self._results({"filter": ",".join([f"cites:{w['id']}"] + list(filters or [])),
                              "sort": "cited_by_count:desc", "per_page": max(1, min(k, 25)), "select": LIST_FIELDS})


# ───────────── Crossref ─────────────

class CrossrefClient:
    def __init__(self, http=httpx, timeout: float = 20.0):
        self._http = http
        self._timeout = timeout

    def lookup(self, doi: str) -> dict:
        """{title, authors ('Family, Given; ...'), year, venue, doi}."""
        doi = clean_doi(doi) or ""
        r = self._http.get(CROSSREF_URL + doi, headers={"User-Agent": USER_AGENT}, timeout=self._timeout)
        r.raise_for_status()
        m = r.json()["message"]
        authors = "; ".join(f"{a.get('family', '')}, {a.get('given', '')}".strip(", ") for a in m.get("author", []))
        year = None
        for key in ("published-print", "published-online", "issued"):
            parts = (m.get(key) or {}).get("date-parts") or [[None]]
            if parts[0] and parts[0][0]:
                year = int(parts[0][0])
                break
        return {"title": (m.get("title") or [""])[0], "authors": authors, "year": year,
                "venue": (m.get("container-title") or [""])[0], "doi": doi}


# ───────────── Open-access PDFs ─────────────

class PdfFetcher:
    def __init__(self, http=httpx, timeout: float = 60.0):
        self._http = http
        self._timeout = timeout

    def download(self, url: str, dest: Path) -> Path:
        """Download an open-access PDF. Fails if the content is not really a PDF (publisher login page etc.)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        size = 0
        try:
            with self._http.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=self._timeout,
                                   follow_redirects=True) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    first = True
                    for chunk in r.iter_bytes():
                        if first and not chunk.lstrip()[:5].startswith(b"%PDF"):
                            raise ValueError("The link did not return a PDF (probably a publisher page).")
                        first = False
                        size += len(chunk)
                        if size > PDF_MAX_BYTES:
                            raise ValueError("PDF too large.")
                        f.write(chunk)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(dest)
        return dest

    def fetch_fulltext(self, pdf_urls: list[str], dest: Path) -> tuple[list[str], str]:
        """Try the links in order. Returns (pages, status message); pages is empty on failure."""
        errors = []
        for url in pdf_urls[:3]:
            try:
                self.download(url, dest)
                pages = pdf_pages(dest)
                if sum(len(p.strip()) for p in pages) < MIN_FULLTEXT_CHARS:
                    errors.append("no text extracted (scanned PDF?)")
                    continue
                return pages, f"full text {len(pages)} pages"
            except Exception as e:  # network, 403, broken PDF ...
                errors.append(re.sub(r"\s+", " ", str(e))[:80])
        return [], "full text not retrieved: " + ("; ".join(errors) or "no open-access link")


# Default, stateless clients shared by the MCP tools (tests replace their methods).
openalex = OpenAlexClient()
crossref = CrossrefClient()
pdf_fetcher = PdfFetcher()


# ───────────── Source library (database) ─────────────

class SourceLibrary:
    """Stores sources and their page texts in the database."""

    def __init__(self, db: Database, crossref_client: CrossrefClient | None = None):
        self.db = db
        self._crossref = crossref_client or crossref

    def add(self, *, title: str, authors: str = "", year: int | None = None, venue: str = "",
            doi: str | None = None, path: str | None = None, meta_origin: str = "manual",
            pages: list[str] | None = None) -> str:
        """Insert a source (pages numbered from 1) and return its id (S-001 ...)."""
        doi = clean_doi(doi)
        db = self.db
        with db.transaction():
            lim = max_refs(db)
            n = db.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
            if lim is not None and n >= lim:
                raise ValueError(f"Source limit reached: {n}/{lim} sources registered (maximum number of "
                                 "references). No new source is added; extract notes from the existing ones. Only "
                                 "the user can raise the limit: manuscript literature --max-refs N")
            if doi:
                row = db.execute("SELECT id FROM sources WHERE lower(doi)=?", (doi,)).fetchone()
                if row:
                    raise ValueError(f"This DOI is already registered: {row['id']}")
            sid = db.next_id("sources", "S-", 3)
            db.execute("INSERT INTO sources(id,title,authors,year,venue,doi,path,meta_origin) VALUES(?,?,?,?,?,?,?,?)",
                       (sid, title, authors, year, venue, doi, path, meta_origin))
            db.executemany("INSERT INTO pages(source_id,page,text) VALUES(?,?,?)",
                           [(sid, i, text) for i, text in enumerate(pages or [], start=1)])
        return sid

    def add_pdf(self, path: str | Path, doi: str | None = None, title: str | None = None,
                offline: bool = False) -> str:
        """Add a local PDF; with a DOI (and online) the metadata comes from Crossref."""
        path = Path(path).resolve()
        if not path.is_file():
            raise ValueError(f"File not found: {path}")
        pages = pdf_pages(path)
        meta = {"title": title or path.stem, "authors": "", "year": None, "venue": "", "doi": doi}
        origin = "manual"
        if doi and not offline:
            meta = self._crossref.lookup(doi)
            origin = "crossref"
            if title:
                meta["title"] = title
        return self.add(path=str(path), pages=pages, meta_origin=origin, **meta)

    def add_abstract(self, source_id: str, text: str) -> None:
        """The abstract is stored as page 0 (notes from it can be verified)."""
        with self.db.transaction():
            self.db.execute("INSERT INTO pages(source_id, page, text) VALUES(?, 0, ?)", (source_id, text))

    def attach_fulltext(self, source_id: str, pages: list[str], pdf_path: Path) -> None:
        """Replace the full-text pages (page 0, the abstract, is kept) and record the PDF path."""
        with self.db.transaction():
            self.db.execute("DELETE FROM pages WHERE source_id=? AND page>0", (source_id,))
            self.db.executemany("INSERT INTO pages(source_id, page, text) VALUES(?,?,?)",
                                [(source_id, i, text) for i, text in enumerate(pages, start=1)])
            self.db.execute("UPDATE sources SET path=? WHERE id=?", (str(pdf_path), source_id))
