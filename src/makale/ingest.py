"""Kaynak girişi: PDF metni (sayfa sayfa), DOI metadata'sı, OpenAlex keşfi.

Metadata (yazar, yıl, dergi) modele sorulmaz; Crossref'ten çekilir.
OpenAlex: literatür arama, özet, açık erişim PDF bağlantısı, atıf zinciri.
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import httpx

from .db import next_id, tx

CROSSREF = "https://api.crossref.org/works/"
OPENALEX = "https://api.openalex.org/works"
# Genel istemci adı; kişisel bilgi (e-posta vb.) gönderilmez.
USER_AGENT = "makale-mcp/0.1 (academic writing tool)"

LIST_FIELDS = ("id,doi,title,publication_year,authorships,primary_location,cited_by_count,"
               "abstract_inverted_index,open_access,best_oa_location")
DETAIL_FIELDS = LIST_FIELDS + ",locations,referenced_works"
PDF_MAX_BYTES = 40 * 1024 * 1024


# ───────────── Yardımcılar ─────────────

def clean_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    d = doi.strip().lower()
    for p in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        d = d.removeprefix(p)
    return d or None


def _short_id(openalex_id: str | None) -> str:
    return (openalex_id or "").rsplit("/", 1)[-1]


def _openalex_headers() -> dict[str, str]:
    h = {"User-Agent": USER_AGENT}
    key = os.environ.get("OPENALEX_API_KEY")
    if key:  # isteğe bağlı; günlük limiti artırır
        h["Authorization"] = f"Bearer {key}"
    return h


def reconstruct_abstract(inv: dict[str, list[int]] | None) -> str:
    """OpenAlex özeti ters indeks olarak verir: {"kelime": [konumlar]} -> düz metin."""
    if not inv:
        return ""
    pos = {i: w for w, idxs in inv.items() for i in idxs}
    return " ".join(pos[i] for i in sorted(pos))


def _pdf_urls(w: dict) -> list[str]:
    urls: list[str] = []
    for loc in [w.get("best_oa_location")] + list(w.get("locations") or []):
        u = (loc or {}).get("pdf_url")
        if u and u not in urls:
            urls.append(u)
    return urls


def _openalex_work(w: dict) -> dict:
    auths = w.get("authorships") or []
    first = ((auths[0].get("author") or {}).get("display_name") if auths else "") or ""
    source = (w.get("primary_location") or {}).get("source") or {}
    src = source.get("display_name") or ""
    return {
        "id": _short_id(w.get("id")),
        "doi": clean_doi(w.get("doi")),
        "title": w.get("title") or "",
        "year": w.get("publication_year"),
        "first_author": first + (" ve ark." if len(auths) > 1 else ""),
        "venue": src,
        "cited_by": w.get("cited_by_count") or 0,
        "abstract": reconstruct_abstract(w.get("abstract_inverted_index")),
        "is_oa": bool((w.get("open_access") or {}).get("is_oa")),
        "oa_status": (w.get("open_access") or {}).get("oa_status") or "closed",
        "source_type": source.get("type"),          # journal | repository | conference | book series ...
        "source_is_oa": source.get("is_oa"),        # True: tam açık erişimli dergi; False: abonelikli/hibrit
        "pdf_urls": _pdf_urls(w),
        "referenced_works": [_short_id(r) for r in (w.get("referenced_works") or [])],
    }


def _get(url: str, params: dict | None = None, timeout: float = 20.0) -> httpx.Response:
    r = httpx.get(url, params=params, headers=_openalex_headers(), timeout=timeout)
    r.raise_for_status()
    return r


# ───────────── OpenAlex ─────────────

def openalex_search(query: str, k: int = 8, filters: list[str] | None = None) -> list[dict]:
    """filters: OpenAlex filtre parçaları (litscope.filters), ör. ['publication_year:2015-2025',
    'open_access.oa_status:gold|hybrid']."""
    params: dict[str, str | int] = {"search": query, "per_page": max(1, min(k, 25)), "select": LIST_FIELDS}
    if filters:
        params["filter"] = ",".join(filters)
    return [_openalex_work(w) for w in _get(OPENALEX, params).json().get("results", [])]


def openalex_work_by_doi(doi: str) -> dict | None:
    r = httpx.get(f"{OPENALEX}/doi:{clean_doi(doi)}", params={"select": DETAIL_FIELDS},
                  headers=_openalex_headers(), timeout=20.0)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return _openalex_work(r.json())


def openalex_backward(doi: str, k: int = 10) -> list[dict]:
    """Geriye atıf: çalışmanın KAYNAKÇASINDAKİ eserler (en çok atıf alanlar önce). Kapsam filtresi
    çağıran tarafta uygulanır: kaç eserin neden elendiği raporlanabilsin (kaynakçalar eski eser içerir)."""
    w = openalex_work_by_doi(doi)
    if not w:
        raise ValueError(f"OpenAlex'te bulunamadı: {doi}")
    refs = w["referenced_works"]
    out: list[dict] = []
    for i in range(0, len(refs), 50):
        chunk = "|".join(refs[i:i + 50])
        r = _get(OPENALEX, {"filter": f"openalex_id:{chunk}", "per_page": 50, "select": LIST_FIELDS})
        out += [_openalex_work(x) for x in r.json().get("results", [])]
    out.sort(key=lambda x: x["cited_by"], reverse=True)
    return out


def openalex_forward(doi: str, k: int = 10, filters: list[str] | None = None) -> list[dict]:
    """İleriye atıf: bu çalışmaya ATIF YAPAN eserler (en çok atıf alanlar önce), kapsam filtreli."""
    w = openalex_work_by_doi(doi)
    if not w:
        raise ValueError(f"OpenAlex'te bulunamadı: {doi}")
    r = _get(OPENALEX, {"filter": ",".join([f"cites:{w['id']}"] + list(filters or [])),
                        "sort": "cited_by_count:desc", "per_page": max(1, min(k, 25)), "select": LIST_FIELDS})
    return [_openalex_work(x) for x in r.json().get("results", [])]


# ───────────── Crossref ─────────────

def crossref_lookup(doi: str, timeout: float = 20.0) -> dict:
    doi = clean_doi(doi) or ""
    r = httpx.get(CROSSREF + doi, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    r.raise_for_status()
    m = r.json()["message"]
    authors = "; ".join(
        f"{a.get('family', '')}, {a.get('given', '')}".strip(", ") for a in m.get("author", [])
    )
    year = None
    for key in ("published-print", "published-online", "issued"):
        parts = (m.get(key) or {}).get("date-parts") or [[None]]
        if parts[0] and parts[0][0]:
            year = int(parts[0][0])
            break
    return {
        "title": (m.get("title") or [""])[0],
        "authors": authors,
        "year": year,
        "venue": (m.get("container-title") or [""])[0],
        "doi": doi,
    }


# ───────────── PDF ─────────────

def pdf_pages(path: str | Path) -> list[str]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    return [(p.extract_text() or "") for p in reader.pages]


def download_pdf(url: str, dest: Path, timeout: float = 60.0) -> Path:
    """Açık erişim PDF'ini indir. İçerik gerçekten PDF değilse (yayıncı giriş sayfası vb.) hata verir."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    size = 0
    with httpx.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=timeout,
                      follow_redirects=True) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            first = True
            for chunk in r.iter_bytes():
                if first:
                    if not chunk.lstrip()[:5].startswith(b"%PDF"):
                        f.close()
                        tmp.unlink(missing_ok=True)
                        raise ValueError("Bağlantı PDF döndürmedi (muhtemelen yayıncı sayfası).")
                    first = False
                size += len(chunk)
                if size > PDF_MAX_BYTES:
                    f.close()
                    tmp.unlink(missing_ok=True)
                    raise ValueError("PDF çok büyük.")
                f.write(chunk)
    tmp.replace(dest)
    return dest


def try_fetch_fulltext(pdf_urls: list[str], dest: Path) -> tuple[list[str], str]:
    """Bağlantıları sırayla dener. (sayfalar, açıklama) döndürür; başarısızsa sayfalar boş."""
    errors = []
    for url in pdf_urls[:3]:
        try:
            download_pdf(url, dest)
            pages = pdf_pages(dest)
            if sum(len(p.strip()) for p in pages) < 500:  # taranmış görüntü PDF'i: metin yok
                errors.append("metin çıkarılamadı (taranmış PDF?)")
                continue
            return pages, f"tam metin {len(pages)} sayfa"
        except Exception as e:  # ağ, 403, bozuk PDF ...
            errors.append(re.sub(r"\s+", " ", str(e))[:80])
    return [], "tam metin alınamadı: " + ("; ".join(errors) or "açık erişim bağlantısı yok")


# ───────────── Veritabanına ekleme ─────────────

def add_source(
    con: sqlite3.Connection,
    *,
    title: str,
    authors: str = "",
    year: int | None = None,
    venue: str = "",
    doi: str | None = None,
    path: str | None = None,
    meta_origin: str = "manual",
    pages: list[str] | None = None,
) -> str:
    doi = clean_doi(doi)
    from .citation import max_refs
    with tx(con):
        lim = max_refs(con)
        n = con.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
        if lim is not None and n >= lim:
            raise ValueError(f"Kaynak sınırı dolu: {n}/{lim} kaynak kayıtlı (en fazla kaynak sayısı). Yeni kaynak "
                             "eklenmez; mevcut kaynaklardan not çıkar. Sınırı yalnızca kullanıcı yükseltebilir: "
                             "makale literature --max-refs N")
        if doi:
            row = con.execute("SELECT id FROM sources WHERE lower(doi)=?", (doi,)).fetchone()
            if row:
                raise ValueError(f"Bu DOI zaten kayıtlı: {row['id']}")
        sid = next_id(con, "sources", "S-", 3)
        con.execute(
            "INSERT INTO sources(id,title,authors,year,venue,doi,path,meta_origin) VALUES(?,?,?,?,?,?,?,?)",
            (sid, title, authors, year, venue, doi, path, meta_origin),
        )
        for i, text in enumerate(pages or [], start=1):
            con.execute("INSERT INTO pages(source_id,page,text) VALUES(?,?,?)", (sid, i, text))
    return sid


def add_pdf(con: sqlite3.Connection, path: str | Path, doi: str | None = None, title: str | None = None,
            offline: bool = False) -> str:
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"Dosya bulunamadı: {path}")
    pages = pdf_pages(path)
    meta = {"title": title or path.stem, "authors": "", "year": None, "venue": "", "doi": doi}
    origin = "manual"
    if doi and not offline:
        meta = crossref_lookup(doi)
        origin = "crossref"
        if title:
            meta["title"] = title
    return add_source(con, path=str(path), pages=pages, meta_origin=origin, **meta)
