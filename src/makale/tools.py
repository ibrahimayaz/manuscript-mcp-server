"""MCP araçları. Hepsi kısa metin döndürür (token tasarrufu).

Her süreç tek bir rolle çalışır (bind ile atanır). Hangi rolün hangi araçları
göreceği roles.py'de tanımlıdır; körlük promptla değil, araç listesiyle sağlanır.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from . import assemble as _asm
from . import checks
from .db import get_meta, next_id, set_meta, tx
from .ingest import add_pdf as _add_pdf
from .ingest import add_source as _add_source
from . import semantic
from .ingest import (clean_doi, crossref_lookup, openalex_backward, openalex_forward, openalex_search,
                     openalex_work_by_doi, try_fetch_fulltext)

_con: sqlite3.Connection | None = None
_role: str = "admin"

CARD_MAX_CHARS = 600
REVIEW_DECISIONS = ("kabul", "küçük revizyon", "büyük revizyon", "ret")
REVIEWER_PREFIX = {"reviewer1": "R1-", "reviewer2": "R2-"}


def bind(con: sqlite3.Connection, role: str) -> None:
    global _con, _role
    _con, _role = con, role


def con() -> sqlite3.Connection:
    if _con is None:
        raise RuntimeError("tools.bind() çağrılmadı")
    return _con


def role() -> str:
    return _role


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _round() -> int:
    return int(get_meta(con(), "round", "1"))


def _section(sid: str) -> sqlite3.Row:
    row = con().execute("SELECT * FROM sections WHERE id=?", (sid,)).fetchone()
    if not row:
        raise ValueError(f"Bölüm yok: {sid}. get_outline ile kimlikleri gör.")
    return row


# ───────────────────────── Proje ─────────────────────────

def get_brief() -> str:
    """Makalenin başlığı, amacı (brief), hedef dergi ve hakem turu."""
    c = con()
    return _j({
        "title": get_meta(c, "title"),
        "brief": get_meta(c, "brief"),
        "journal": get_meta(c, "journal"),
        "round": _round(),
    })


def set_brief(title: str | None = None, brief: str | None = None, journal: str | None = None) -> str:
    """Başlık / amaç / hedef dergiyi güncelle (verilmeyen alan değişmez)."""
    with tx(con()):
        for k, v in (("title", title), ("brief", brief), ("journal", journal)):
            if v is not None:
                set_meta(con(), k, v)
    return "ok"


def get_style_guide() -> str:
    """Yazım stil rehberi."""
    return get_meta(con(), "style_guide", "(stil rehberi tanımlanmadı)")


def set_style_guide(text: str) -> str:
    """Stil rehberini ayarla."""
    with tx(con()):
        set_meta(con(), "style_guide", text)
    return "ok"


def get_review_criteria() -> str:
    """Hakem değerlendirme kriterleri (dergiye göre)."""
    return get_meta(con(), "review_criteria", "(kriter tanımlanmadı: özgünlük, yöntem, kanıt-iddia uyumu, literatür, açıklık)")


def set_review_criteria(text: str) -> str:
    """Hakem kriterlerini ayarla."""
    with tx(con()):
        set_meta(con(), "review_criteria", text)
    return "ok"


# ───────────────────────── Ana hat ─────────────────────────

def get_outline() -> str:
    """Ana hat: her satır 'id | başlık | durum | sürüm | kelime/hedef | amaç'."""
    lines = []
    for s in con().execute("SELECT * FROM sections ORDER BY ord"):
        words = len(s["text"].split())
        mark = {"results": " [bulgu]", "methods": " [yöntem]"}.get(s["kind"], "")
        lines.append(f"{s['id']} | {s['title']}{mark} | {s['status']} | v{s['version']} | "
                     f"{words}/{s['target_words'] or '-'} | {s['goal']}")
    return "\n".join(lines) or "(ana hat boş)"


def set_outline(sections: list[dict]) -> str:
    """Ana hattı ayarla. sections: [{"id":"1","title":"Giriş","goal":"...","target_words":400}, ...]
    Bulgu bölümüne "kind": "results" ekle (sayılar yalnızca kullanıcının verisinden gelir); yöntem bölümüne
    "kind": "methods" ekle. Bu iki tür, bölüm başına not eşiğinden (min_notes) muaftır.
    Mevcut bölümlerin metni korunur; metni olan bölüm listeden çıkarılamaz."""
    c = con()
    ids = [str(s["id"]) for s in sections]
    if len(set(ids)) != len(ids):
        raise ValueError("Tekrarlanan bölüm kimliği var.")
    with tx(c):
        for row in c.execute("SELECT id, text FROM sections").fetchall():
            if row["id"] not in ids:
                if row["text"].strip():
                    raise ValueError(f"Bölüm {row['id']} metin içeriyor; silinemez.")
                c.execute("DELETE FROM sections WHERE id=?", (row["id"],))
        for i, s in enumerate(sections):
            kind = s.get("kind") or ""
            if kind not in SECTION_KINDS:
                raise ValueError("kind: '' | 'results' (bulgu) | 'methods' (yöntem)")
            c.execute(
                "INSERT INTO sections(id, ord, title, goal, target_words, kind) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET ord=excluded.ord, title=excluded.title, "
                "goal=excluded.goal, target_words=excluded.target_words, kind=excluded.kind",
                (str(s["id"]), i, s["title"], s.get("goal", ""), s.get("target_words"), kind),
            )
    return f"ok: {len(sections)} bölüm"


def get_section_cards(ids: list[str] | None = None) -> str:
    """Bölüm özet kartları (tam metin yerine; diğer bölümleri bağlam olarak görmek için)."""
    q = "SELECT id, title, card FROM sections ORDER BY ord"
    rows = con().execute(q).fetchall()
    if ids:
        rows = [r for r in rows if r["id"] in ids]
    return "\n".join(f"[{r['id']} {r['title']}] {r['card'] or '(kart yok)'}" for r in rows)


# ───────────────────────── Bölüm ─────────────────────────

def get_section(id: str) -> str:
    """Bir bölümün tam metni ve meta bilgisi."""
    s = _section(id)
    return _j({"id": s["id"], "title": s["title"], "goal": s["goal"], "target_words": s["target_words"],
               "version": s["version"], "status": s["status"], "text": s["text"]})


def write_section(id: str, text: str, expected_version: int) -> str:
    """Bölüm metnini tümüyle yaz. expected_version, get_section'daki sürüm olmalı
    (başka ajanın değişikliğinin üzerine yazmayı önler). Atıf biçimi: [N-0001] veya [N-0001, N-0002]."""
    c = con()
    with tx(c):
        s = _section(id)
        if s["version"] != expected_version:
            raise ValueError(f"Sürüm çakışması: güncel v{s['version']}. get_section ile yeniden oku.")
        c.execute("UPDATE sections SET text=?, version=version+1, status='draft' WHERE id=?", (text, id))
    return f"ok v{expected_version + 1}"


def apply_patch(id: str, patches: list[dict], expected_version: int) -> str:
    """Bölümde küçük değişiklik: patches=[{"old":"...","new":"..."}]. Her 'old' metinde tam bir kez geçmeli.
    Tüm bölümü yeniden yazmaktan çok daha az token harcar."""
    c = con()
    with tx(c):
        s = _section(id)
        if s["version"] != expected_version:
            raise ValueError(f"Sürüm çakışması: güncel v{s['version']}.")
        text = s["text"]
        for i, p in enumerate(patches):
            n = text.count(p["old"])
            if n != 1:
                raise ValueError(f"Yama {i}: 'old' metinde {n} kez geçiyor (1 olmalı). Hiçbir yama uygulanmadı.")
            text = text.replace(p["old"], p["new"], 1)
        c.execute("UPDATE sections SET text=?, version=version+1, status='draft' WHERE id=?", (text, id))
    return f"ok v{expected_version + 1}"


def set_card(id: str, card: str) -> str:
    """Bölüm özet kartını yaz (≤600 karakter): ne söylüyor, ana kaynaklar, kilit terimler."""
    if len(card) > CARD_MAX_CHARS:
        raise ValueError(f"Kart {len(card)} karakter; en fazla {CARD_MAX_CHARS}.")
    with tx(con()):
        _section(id)
        con().execute("UPDATE sections SET card=? WHERE id=?", (card, id))
    return "ok"


def set_section_status(id: str, status: str) -> str:
    """Bölüm durumunu ayarla: todo | draft | checked | final."""
    if status not in ("todo", "draft", "checked", "final"):
        raise ValueError("Geçersiz durum.")
    with tx(con()):
        _section(id)
        con().execute("UPDATE sections SET status=? WHERE id=?", (status, id))
    return "ok"


# ───────────────────────── Kaynak ve notlar ─────────────────────────

def list_sources() -> str:
    """Kayıtlı kaynaklar (id | yazar | yıl | başlık | not sayısı)."""
    rows = con().execute(
        "SELECT s.*, (SELECT COUNT(*) FROM notes n WHERE n.source_id=s.id) AS n_notes, "
        "(SELECT COUNT(*) FROM pages p WHERE p.source_id=s.id) AS n_pages FROM sources s ORDER BY s.id"
    ).fetchall()
    return "\n".join(
        f"{r['id']} | {r['authors'][:40]} | {r['year'] or '-'} | {r['title'][:80]} | "
        f"{r['n_notes']} not | {r['n_pages']} sayfa | {r['meta_origin']}"
        for r in rows
    ) or "(kaynak yok)"


def _data_dir() -> Path:
    row = con().execute("PRAGMA database_list").fetchone()
    return Path(row["file"]).parent if row and row["file"] else Path("data")


def _store_fulltext(sid: str, pdf_urls: list[str]) -> str:
    """Açık erişim PDF'ini indirip sayfalarını kaydeder; durum açıklaması döndürür."""
    if not pdf_urls:
        return "açık erişim PDF yok"
    dest = _data_dir() / "pdfs" / f"{sid}.pdf"
    pages, msg = try_fetch_fulltext(pdf_urls, dest)
    if pages:
        c = con()
        with tx(c):
            c.execute("DELETE FROM pages WHERE source_id=? AND page>0", (sid,))
            for i, text in enumerate(pages, start=1):
                c.execute("INSERT INTO pages(source_id, page, text) VALUES(?,?,?)", (sid, i, text))
            c.execute("UPDATE sources SET path=? WHERE id=?", (str(dest), sid))
    return msg


def _scope() -> dict:
    from . import litscope
    sc = litscope.get(con())
    if sc is None:
        raise ValueError("Literatür kapsamı (tarih aralığı, erişim türü) seçilmedi. Kullanıcı "
                         "'makale literature' ile seçmeli; tarama bundan sonra yapılır.")
    return sc


def add_source_doi(doi: str, fetch_pdf: bool = True, outside_range_reason: str = "") -> str:
    """DOI ile kaynak ekle. Metadata Crossref'ten; özet OpenAlex'ten sayfa 0 olarak saklanır.
    fetch_pdf=True: açık erişim PDF'i varsa indirilir ve sayfa sayfa saklanır (tam metin =
    doğrulanabilir not). Literatür kapsamı (yıl/erişim) dışındaki eser yalnızca outside_range_reason
    ile eklenir; gerekçe tarama raporuna yazılır. Tarama kaydında 'dahil' olarak işaretlenir."""
    from . import citation, litscope
    used, lim = citation.ref_budget(con())
    if lim is not None and used >= lim:  # ağ sorgusundan önce: sınır doluysa boşuna arama yapılmaz
        raise ValueError(f"Kaynak sınırı dolu: {used}/{lim}. Yeni kaynak eklenmez; mevcut kaynaklardan not çıkar.")
    meta = crossref_lookup(doi)
    try:
        work = openalex_work_by_doi(doi)
    except Exception:
        work = None  # OpenAlex erişilemezse kaynak yine eklenir (erişim türü kontrol edilemez)
    note = ""
    scope = litscope.get(con())
    if scope:
        year = (work or {}).get("year") or meta["year"]
        if work:
            why = litscope.in_scope(scope, year, work["oa_status"], work.get("source_type"), work.get("source_is_oa"))
        else:
            why = "" if year and scope["from"] <= year <= scope["to"] else f"yıl {year or '?'} kapsam dışında"
        if why and not outside_range_reason.strip():
            raise ValueError(f"Kapsam dışı: {why}. Gerçekten gerekliyse (ör. kuramsal temel eser) "
                             "outside_range_reason ile gerekçe ver.")
        if why:
            note = f"kapsam dışı — {why} — gerekçe: {outside_range_reason.strip()}"
    c = con()
    sid = _add_source(c, meta_origin="crossref", **meta)
    status = []
    if work and work["abstract"]:
        with tx(c):
            c.execute("INSERT INTO pages(source_id, page, text) VALUES(?, 0, ?)", (sid, work["abstract"]))
        status.append("özet sayfa 0'da")
    else:
        status.append("özet yok")
    if fetch_pdf:
        status.append(_store_fulltext(sid, work["pdf_urls"] if work else []))
    with tx(c):
        c.execute("INSERT INTO screening(doi, title, year, decision, reason, source_id) "
                  "VALUES(?,?,?,'dahil',?,?) ON CONFLICT(doi) DO UPDATE SET decision='dahil', reason=excluded.reason, "
                  "source_id=excluded.source_id, updated=datetime('now')",
                  (clean_doi(doi), meta["title"], meta["year"], note, sid))
    if note:
        status.append(note)
    return f"{sid}: {meta['title']} ({meta['year']}) [{'; '.join(status)}]"


def fetch_fulltext(source_id: str) -> str:
    """Kayıtlı (DOI'li) bir kaynağın açık erişim PDF'ini sonradan indirmeyi dene."""
    row = con().execute("SELECT doi FROM sources WHERE id=?", (source_id,)).fetchone()
    if not row or not row["doi"]:
        raise ValueError("Kaynak yok ya da DOI'si yok.")
    work = openalex_work_by_doi(row["doi"])
    return _store_fulltext(source_id, work["pdf_urls"] if work else [])


def _log_search(engine: str, query: str, filters: str, works: list[dict]) -> int:
    c = con()
    with tx(c):
        cur = c.execute("INSERT INTO searches(role, engine, query, filters, n_results) VALUES(?,?,?,?,?)",
                        (role(), engine, query, filters, len(works)))
        sid = cur.lastrowid
        for w in works:
            if w["doi"]:
                c.execute("INSERT OR IGNORE INTO screening(doi, title, year, search_id) VALUES(?,?,?,?)",
                          (w["doi"], w["title"], w["year"], sid))
    return sid


def _fmt_works(works: list[dict]) -> str:
    if not works:
        return "(sonuç yok)"
    # Kaynak havuzundakiler (tarama dışında, ör. elle PDF ile eklenenler dahil) ve elenenler
    sources = {r["doi"]: r["id"] for r in con().execute("SELECT id, lower(doi) AS doi FROM sources WHERE doi IS NOT NULL")}
    excluded = {r["doi"] for r in con().execute("SELECT doi FROM screening WHERE decision='hariç'")}
    lines = []
    for w in works:
        tag = ""
        if w["doi"] in sources:
            tag = f" [kayıtlı {sources[w['doi']]}]"
        elif w["doi"] in excluded:
            tag = " [hariç]"
        kind = {True: " oa-dergi", False: " hibrit-dergi"}.get(w.get("source_is_oa"), "") \
            if w.get("source_type") == "journal" else ""
        acc = f" | {w.get('oa_status', 'closed')}" + ("+PDF" if w["pdf_urls"] else "") + kind
        abs_ = w["abstract"][:220] + ("…" if len(w["abstract"]) > 220 else "")
        lines.append(f"{w['doi'] or '(DOI yok)'} | {w['year'] or '-'} | {w['first_author']} | "
                     f"{w['title'][:110]} | {w['venue'][:40]} | atıf {w['cited_by']}{acc}{tag}"
                     + (f"\n   {abs_}" if abs_ else ""))
    return "\n".join(lines)


def find_related_work(query: str, k: int = 8, from_year: int | None = None, to_year: int | None = None,
                      access: list[str] | None = None, outside_range_reason: str = "") -> str:
    """OpenAlex'te ilgili literatürü ara; kullanıcının seçtiği literatür kapsamı (yıl aralığı, erişim türü)
    OTOMATİK uygulanır. from_year/to_year/access sadece DARALTIR; kapsamı genişletmek için
    outside_range_reason zorunlu. Makale erişimi: gold, diamond (ücretsiz dergi), hybrid (abonelikli dergide
    ücretli-açık makale), bronze, green, closed; dergi türü: hibrit-dergi (abonelikli/hibrit) ya da oa-dergi.
    '+PDF' = tam metin indirilebilir; kapalı makalede yalnızca özet (sayfa 0) okunur. Sonuçlar EKLENMEZ: add_source_doi ile ekle ya da screen ile gerekçeli ele."""
    from . import litscope
    k = max(1, min(int(k), 25))
    reason = outside_range_reason.strip()
    filters = litscope.filters(_scope(), from_year, to_year, access, outside=bool(reason))
    works = openalex_search(query, k=k, filters=filters)
    _log_search("openalex", query, ", ".join(filters) + (f" | kapsam dışı gerekçe: {reason}" if reason else ""),
                works)
    return _fmt_works(works)


def citation_chain(doi: str, direction: str = "backward", k: int = 10, outside_range_reason: str = "") -> str:
    """Atıf zinciri (snowballing). direction='backward': çalışmanın kaynakçası; 'forward': ona atıf yapan
    sonraki çalışmalar. Literatür kapsamı uygulanır; geriye zincirde kapsam dışında kalan en etkili eserler
    ayrıca listelenir (temel eser olabilir: gerekçeyle add_source_doi(..., outside_range_reason=...))."""
    from . import litscope
    if direction not in ("backward", "forward"):
        raise ValueError("direction: backward | forward")
    k = max(1, min(int(k), 25))
    scope, reason = _scope(), outside_range_reason.strip()
    note = ""
    if direction == "forward":
        filters = [] if reason else litscope.filters(scope)
        works = openalex_forward(doi, k, filters)
        flt = ", ".join(filters) or f"kapsam dışı gerekçe: {reason}"
    else:
        allw = openalex_backward(doi, 200)
        if reason:
            works, flt = allw[:k], f"kapsam dışı gerekçe: {reason}"
        else:
            def why(w):
                return litscope.in_scope(scope, w["year"], w["oa_status"], w.get("source_type"), w.get("source_is_oa"))
            inside = [w for w in allw if not why(w)]
            outside = [w for w in allw if why(w)]
            works, flt = inside[:k], ", ".join(litscope.filters(scope))
            if outside:
                note = (f"\n\nKapsam dışında kalan {len(outside)} kaynakça eseri gösterilmedi. En çok atıf alanlar "
                        "(temel eser olabilir; gerekirse gerekçeyle ekle):\n"
                        + "\n".join(f"  {w['doi'] or '-'} | {w['year'] or '-'} | {w['title'][:90]} | atıf "
                                    f"{w['cited_by']} | {why(w)}"
                                    for w in outside[:3]))
    _log_search(f"openalex:{direction}", clean_doi(doi) or doi, flt, works)
    return _fmt_works(works) + note


def screen(doi: str, decision: str, reason: str = "") -> str:
    """Tarama kararı: 'hariç' (gerekçe zorunlu, ör. 'konu dışı', 'yöntem uygun değil', 'tam metin yok')
    veya 'bekliyor'. Dahil etmek için add_source_doi kullan."""
    if decision not in ("hariç", "bekliyor"):
        raise ValueError("decision: hariç | bekliyor (dahil için add_source_doi)")
    if decision == "hariç" and not reason.strip():
        raise ValueError("Hariç bırakma gerekçesi zorunlu.")
    with tx(con()):
        cur = con().execute("UPDATE screening SET decision=?, reason=?, updated=datetime('now') "
                            "WHERE doi=? AND decision!='dahil'", (decision, reason.strip(), clean_doi(doi)))
        if cur.rowcount == 0:
            raise ValueError("Tarama kaydında yok ya da zaten dahil edilmiş.")
    return "ok"


def screening_report() -> str:
    """PRISMA benzeri tarama raporu (yöntem bölümü için): taramalar, kayıt sayıları,
    dahil/hariç (gerekçeleriyle), tam metin durumu."""
    c = con()
    searches = c.execute("SELECT * FROM searches ORDER BY id").fetchall()
    total = sum(s["n_results"] for s in searches)
    counts = {r["decision"]: r["n"] for r in c.execute(
        "SELECT decision, COUNT(*) AS n FROM screening GROUP BY decision")}
    unique = c.execute("SELECT COUNT(*) AS n FROM screening WHERE search_id IS NOT NULL").fetchone()["n"]
    # Taramadan değil, doğrudan (DOI/PDF ile) eklenen kaynaklar
    other = c.execute(
        "SELECT (SELECT COUNT(*) FROM screening WHERE search_id IS NULL) + "
        "(SELECT COUNT(*) FROM sources s WHERE s.doi IS NULL OR NOT EXISTS "
        " (SELECT 1 FROM screening x WHERE x.doi = lower(s.doi))) AS n").fetchone()["n"]
    reasons = c.execute("SELECT reason, COUNT(*) AS n FROM screening WHERE decision='hariç' "
                        "GROUP BY reason ORDER BY n DESC").fetchall()
    ft = c.execute(
        "SELECT SUM(CASE WHEN EXISTS(SELECT 1 FROM pages p WHERE p.source_id=s.id AND p.page>0) THEN 1 ELSE 0 END) AS full_, "
        "SUM(CASE WHEN NOT EXISTS(SELECT 1 FROM pages p WHERE p.source_id=s.id AND p.page>0) "
        "AND EXISTS(SELECT 1 FROM pages p WHERE p.source_id=s.id AND p.page=0) THEN 1 ELSE 0 END) AS abs_, "
        "COUNT(*) AS n FROM sources s").fetchone()
    from . import litscope
    out = ["# Literatür tarama kaydı", "",
           f"Kapsam: {litscope.describe(litscope.get(c))} (OpenAlex). Kapsam dışı eserler yalnızca gerekçeyle eklenmiştir.",
           "", "| Tarih | Motor | Sorgu | Filtre | Sonuç |", "|---|---|---|---|---|"]
    out += [f"| {s['ts'][:10]} | {s['engine']} | {s['query']} | {s['filters'] or '-'} | {s['n_results']} |"
            for s in searches]
    out += ["", "## Akış",
            f"- Taramalarda bulunan kayıt: {total}",
            f"- Tekrarlar çıkarıldıktan sonra (DOI'li tekil kayıt): {unique}",
            f"- Diğer yollarla eklenen (doğrudan DOI/PDF): {other}",
            f"- Hariç bırakılan: {counts.get('hariç', 0)}"]
    out += [f"  - {r['reason']}: {r['n']}" for r in reasons]
    out += [f"- Değerlendirme bekleyen: {counts.get('bekliyor', 0)}",
            f"- Dahil edilen: {counts.get('dahil', 0)}",
            *[f"  - kapsam dışı dahil: {r['title'][:80]} ({r['year']}) — "
              f"{r['reason'].removeprefix('kapsam dışı — ')}" for r in c.execute(
                "SELECT title, year, reason FROM screening WHERE decision='dahil' AND reason LIKE 'kapsam dışı%'")],
            f"- Kaynak havuzu: {ft['n']} kaynak; tam metin {ft['full_'] or 0}, yalnızca özet {ft['abs_'] or 0}"]
    return "\n".join(out)


def add_source_pdf(path: str, doi: str | None = None) -> str:
    """Yerel PDF'i kaynak olarak ekle (sayfa metinleri saklanır; DOI verilirse metadata Crossref'ten)."""
    sid = _add_pdf(con(), path, doi=doi)
    return sid


def read_source_page(source_id: str, page: int) -> str:
    """Kaynağın bir sayfasının metni (not çıkarmak için)."""
    row = con().execute("SELECT text FROM pages WHERE source_id=? AND page=?", (source_id, page)).fetchone()
    if not row:
        raise ValueError("Sayfa yok.")
    return row["text"]


def _sections_tag(sections: list[str] | None) -> str:
    if not sections:
        return ""
    ids = [str(s) for s in sections]
    known = {r["id"] for r in con().execute("SELECT id FROM sections")}
    bad = [s for s in ids if s not in known]
    if bad:
        raise ValueError(f"Bilinmeyen bölüm: {', '.join(bad)}")
    return "," + ",".join(dict.fromkeys(ids)) + ","


def _check_level(level: int) -> int:
    if level not in checks.LEVELS:
        raise ValueError("level: 1 (birincil: kaynağın kendi bulgusu), 2 (ikincil: kaynağın başka bir çalışmadan "
                         "aktardığı bulgu), 3 (üçüncül: derleme/kitap/ansiklopedi sentezi)")
    return level


def add_note(source_id: str, claim: str, quote: str, page: int | None = None,
             sections: list[str] | None = None, level: int = 1) -> str:
    """Kaynaktan not ekle. 'quote' kaynaktan BİREBİR alıntı olmalı; kaynak metninde
    bulunamazsa not REDDEDİLİR. Tam metni olmayan kaynakta not 'doğrulanmamış' kaydedilir.
    sections: notun kullanılacağı bölümler (ör. ["2","3.1"]); kapsam raporu buna göre hesaplanır.
    level: kaynak düzeyi. 1 = birincil (alıntı kaynağın KENDİ bulgusu/verisi), 2 = ikincil (kaynak başka bir
    çalışmanın bulgusunu aktarıyor), 3 = üçüncül (derleme, kitap, ansiklopedi: sentez/genel bilgi).
    Yazar akademik fiili buna göre seçer."""
    _check_level(level)
    c = con()
    if not c.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
        raise ValueError(f"Kaynak yok: {source_id}")
    tag = _sections_tag(sections)
    if page is not None:
        pages = c.execute("SELECT text FROM pages WHERE source_id=? AND page=?", (source_id, page)).fetchall()
    else:
        pages = c.execute("SELECT text FROM pages WHERE source_id=?", (source_id,)).fetchall()
    has_fulltext = c.execute("SELECT 1 FROM pages WHERE source_id=? LIMIT 1", (source_id,)).fetchone()
    verified = 0
    if has_fulltext:
        if not any(checks.quote_found(quote, p["text"]) for p in pages):
            where = f"{page}. sayfada" if page else "kaynakta"
            raise ValueError(f"Alıntı {where} birebir bulunamadı; not reddedildi. "
                             "read_source_page ile metni kontrol edip tam alıntıyı kopyala.")
        verified = 1
    with tx(c):
        nid = next_id(c, "notes", "N-", 4)
        c.execute("INSERT INTO notes(id,source_id,claim,quote,page,verified,created_by,sections,level) "
                  "VALUES(?,?,?,?,?,?,?,?,?)",
                  (nid, source_id, claim, quote, page, verified, role(), tag, level))
    return f"{nid} ({'doğrulandı' if verified else 'DOĞRULANMADI: tam metin yok'})"


def tag_note(note_id: str, sections: list[str]) -> str:
    """Var olan notu bölümlere bağla (mevcut etiketlere eklenir)."""
    c = con()
    row = c.execute("SELECT sections FROM notes WHERE id=?", (note_id,)).fetchone()
    if not row:
        raise ValueError("Not yok.")
    old = [s for s in row["sections"].split(",") if s]
    tag = _sections_tag(old + [str(s) for s in sections])
    with tx(c):
        c.execute("UPDATE notes SET sections=? WHERE id=?", (tag, note_id))
    return f"ok {tag.strip(',')}"


def set_note_level(note_id: str, level: int) -> str:
    """Notun kaynak düzeyini düzelt: 1 birincil, 2 ikincil (aktarılan), 3 üçüncül (derleme/kitap)."""
    _check_level(level)
    with tx(con()):
        if not con().execute("UPDATE notes SET level=? WHERE id=?", (level, note_id)).rowcount:
            raise ValueError("Not yok.")
    return f"ok {note_id}: {checks.LEVELS[level]}"


def get_section_notes(section_id: str) -> str:
    """Bölüme bağlanmış notlar (yazar önce bunları kullanır; aramaya gerek kalmaz)."""
    _section(section_id)
    rows = con().execute("SELECT * FROM notes WHERE sections LIKE ? ORDER BY id",
                         (f"%,{section_id},%",)).fetchall()
    return "\n".join(_fmt_note(r) for r in rows) or "(bu bölüme bağlı not yok — search_notes dene)"


# Bulgu ve yöntem bölümleri literatürden değil kullanıcının verisinden/kodundan beslenir: not eşiği aranmaz
# (bağlı not ve atıf yine sayılır, yalnızca 'EKSİK' sayılmaz ve 'run research' bu bölümler için oturum açmaz).
SECTION_KINDS = ("", "results", "methods")
COVERAGE_EXEMPT = ("results", "methods")


def _min_notes() -> int:
    """Kullanıcı ayarı > makale tipinin varsayılanı > 5."""
    from . import articletype
    p = articletype.profile(con())
    return int(get_meta(con(), "min_notes", "") or (p["min_notes"] if p else 5))


def get_outline_template() -> str:
    """Makale tipine göre önerilen bölüm iskeleti (makale dilinde, hedef kelimeleriyle). set_outline'a
    doğrudan verilebilir; konuya göre bölüm ekle/böl (ör. derlemede tematik alt bölümler 4.1, 4.2 ...)."""
    from . import articletype
    return _j(articletype.outline_template(con()))


def coverage_rows() -> list[dict]:
    c = con()
    out = []
    for s in c.execute("SELECT * FROM sections ORDER BY ord").fetchall():
        like = f"%,{s['id']},%"
        r = c.execute(
            "SELECT COUNT(*) AS n, SUM(verified) AS v, COUNT(DISTINCT source_id) AS src, "
            "SUM(CASE WHEN page IS NOT NULL AND page>0 THEN 1 ELSE 0 END) AS full_ "
            "FROM notes WHERE sections LIKE ?", (like,)).fetchone()
        cited = len(set(checks.cited_ids(s["text"])))
        exempt = s["kind"] in COVERAGE_EXEMPT
        need = 0 if exempt else _min_notes()
        out.append({"id": s["id"], "title": s["title"], "goal": s["goal"], "notes": r["n"],
                    "verified": r["v"] or 0, "sources": r["src"], "fulltext": r["full_"] or 0,
                    "cited": cited, "need": need, "exempt": exempt, "ok": (r["v"] or 0) >= need})
    return out


def section_coverage() -> str:
    """Bölüm bazında kaynak kapsamı: bağlı not, doğrulanmış not, farklı kaynak, tam metinden not,
    metinde atıf yapılan not. Doğrulanmış notu eşiğin (min_notes) altındaki bölümler EKSİK. Bulgu ve yöntem
    bölümleri (kind results/methods) eşikten muaftır."""
    rows = coverage_rows()
    if not rows:
        return "(ana hat boş)"
    lines = ["bölüm | not | doğrulanmış | kaynak | tam-metin | atıf | durum"]
    lines += [f"{r['id']} {r['title'][:30]} | {r['notes']} | {r['verified']} | {r['sources']} | "
              f"{r['fulltext']} | {r['cited']} | "
              f"{'muaf (bulgu/yöntem)' if r['exempt'] else 'ok' if r['ok'] else f'EKSİK (<{r['need']})'}" for r in rows]
    weak = [r["id"] for r in rows if not r["ok"]]
    lines.append("eksik bölümler: " + (", ".join(weak) if weak else "yok"))
    return "\n".join(lines)


def _fmt_note(r: sqlite3.Row) -> str:
    flag = "" if r["verified"] else " ⚠doğrulanmamış"
    pg = " özet" if r["page"] == 0 else (f" s.{r['page']}" if r["page"] else "")
    lv = r["level"] if "level" in r.keys() else 1
    return f"{r['id']} [{r['source_id']}{pg}{flag} · {lv}. düzey: {checks.LEVELS[lv]}] {r['claim']} — “{r['quote']}”"


def _fts_ids(query: str, limit: int) -> list[str]:
    terms = [t for t in query.replace('"', " ").split() if t]
    fts = " OR ".join(f'"{t}"' for t in terms)
    return [r["id"] for r in con().execute(
        "SELECT n.id FROM notes_fts f JOIN notes n ON n.rowid=f.rowid "
        "WHERE notes_fts MATCH ? ORDER BY bm25(notes_fts) LIMIT ?", (fts, limit))]


def search_notes(query: str, k: int = 5) -> str:
    """Notlarda arama (en alakalı k not). Kelime eşleşmesi + (kuruluysa) anlam tabanlı arama
    birleştirilir; Türkçe sorgu İngilizce notu da bulur. Yazarken SADECE bu notlara atıf yap."""
    k = max(1, min(int(k), 20))
    if not query.strip():
        raise ValueError("Boş sorgu.")
    pool = k * 4
    rankings = [_fts_ids(query, pool)]
    if semantic.enabled():
        rankings.append([nid for nid, _ in semantic.search(con(), query, pool)])
    # Reciprocal Rank Fusion: iki sıralamayı ölçek sorunu olmadan birleştirir
    score: dict[str, float] = {}
    for ranking in rankings:
        for rank, nid in enumerate(ranking):
            score[nid] = score.get(nid, 0.0) + 1.0 / (60 + rank)
    ids = sorted(score, key=score.get, reverse=True)[:k]
    if not ids:
        return "(eşleşen not yok — iddiayı yazma ya da [KAYNAK GEREKLİ] koy)"
    rows = {r["id"]: r for r in con().execute(
        f"SELECT * FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids)}
    return "\n".join(_fmt_note(rows[i]) for i in ids)


def get_notes(ids: list[str]) -> str:
    """Kimlikleri verilen notlar."""
    qs = ",".join("?" * len(ids))
    rows = con().execute(f"SELECT * FROM notes WHERE id IN ({qs})", ids).fetchall()
    return "\n".join(_fmt_note(r) for r in rows) or "(bulunamadı)"


# ───────────────────────── Bağlam paketleri (tek çağrı = tek tur) ─────────────────────────
# claude -p oturumunda her tur o ana kadarki bütün bağlamı yeniden gönderir. Görevin açılış okumalarını tek
# araçta toplamak tur sayısını ve tokeni düşürür; ajanın bir okuma adımını atlayıp eksik bağlamla yazmasını da önler.

def _bundle(parts: list[tuple[str, str]]) -> str:
    return "\n\n".join(f"## {k}\n{v}" for k, v in parts if v)


def _cited_notes(text: str) -> str:
    ids = sorted(set(checks.cited_ids(text)))
    return get_notes(ids) if ids else "(atıf yok)"


def get_write_context(section_id: str) -> str:
    """Bölüm yazmanın açılış okumaları TEK çağrıda: brief, stil rehberi, sözlük, diğer bölümlerin kartları,
    bölüm (sürüm + metin), bölüme bağlı notlar, şekil/tablo/denklem listesi. Ayrı ayrı get_* çağırma."""
    _section(section_id)
    others = [r["id"] for r in con().execute("SELECT id FROM sections WHERE id!=? ORDER BY ord", (section_id,))]
    return _bundle([
        ("brief", get_brief()), ("stil rehberi", get_style_guide()), ("sözlük", get_glossary()),
        ("diğer bölümlerin kartları", get_section_cards(others) if others else ""),
        ("bölüm", get_section(section_id)), ("bölüme bağlı notlar", get_section_notes(section_id)),
        ("nesneler", list_objects()),
    ])


def get_revise_context(section_id: str) -> str:
    """Revizyonun açılış okumaları TEK çağrıda: bölümün açık sorunları, bölüm (sürüm + metin) ve metinde atıf
    yapılan notlar. Yeni kaynak gerekirse search_notes."""
    s = _section(section_id)
    return _bundle([("açık sorunlar", get_issues_for_section(section_id)), ("bölüm", get_section(section_id)),
                    ("atıf yapılan notlar", _cited_notes(s["text"]))])


def get_verify_context(section_id: str) -> str:
    """Doğrulamanın açılış okumaları TEK çağrıda: bölüm, deterministik kontroller (run_checks) ve metinde atıf
    yapılan notlar (iddia-not karşılaştırması için)."""
    s = _section(section_id)
    return _bundle([("bölüm", get_section(section_id)), ("kontroller", run_checks(section_id)),
                    ("atıf yapılan notlar", _cited_notes(s["text"]))])


def get_copyedit_context(section_id: str) -> str:
    """Dil düzeltiminin açılış okumaları TEK çağrıda: stil rehberi, sözlük, lint bulguları ve bölüm (sürüm + metin)."""
    _section(section_id)
    return _bundle([("stil rehberi", get_style_guide()), ("sözlük", get_glossary()),
                    ("lint", lint_section(section_id)), ("bölüm", get_section(section_id))])


# ───────────────────────── Görev kuyruğu ─────────────────────────

def create_task(role: str, kind: str, payload: str = "") -> str:
    """Bir role görev aç (ör. role='researcher', kind='research', payload: DOI listesi ya da arama konusu).
    Açık 'researcher' görevleri bir sonraki 'run research' aşamasında araştırmacıya iletilir."""
    from .roles import ROLES
    if role not in ROLES or role == "admin":
        raise ValueError(f"Bilinmeyen rol: {role}. Seçenekler: {', '.join(r for r in ROLES if r != 'admin')}")
    if not kind.strip():
        raise ValueError("kind boş olamaz.")
    with tx(con()):
        cur = con().execute("INSERT INTO tasks(role, kind, payload) VALUES(?,?,?)", (role, kind, payload))
    return f"task {cur.lastrowid}"


def claim_task(kind: str | None = None) -> str:
    """Kendi rolüne ait sıradaki açık görevi al (atomik; iki ajan aynı görevi alamaz)."""
    c = con()
    with tx(c):
        q = "SELECT * FROM tasks WHERE status='open' AND role=?"
        args: list[Any] = [role()]
        if kind:
            q += " AND kind=?"
            args.append(kind)
        row = c.execute(q + " ORDER BY id LIMIT 1", args).fetchone()
        if not row:
            return "(görev yok)"
        c.execute("UPDATE tasks SET status='claimed', claimed_by=?, updated=datetime('now') WHERE id=?",
                  (role(), row["id"]))
    return _j({"task_id": row["id"], "kind": row["kind"], "payload": row["payload"]})


def submit_result(task_id: int, result: str) -> str:
    """Görevi tamamla. result: 1-3 cümlelik kısa özet (uzun içerik veritabanına yazılır, buraya değil)."""
    with tx(con()):
        row = con().execute("SELECT status, role FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row or row["status"] != "claimed":
            raise ValueError("Görev alınmış durumda değil.")
        if row["role"] != role() and role() != "admin":
            raise ValueError(f"Görev {task_id} '{row['role']}' rolüne ait.")
        con().execute("UPDATE tasks SET status='done', result=?, updated=datetime('now') WHERE id=?",
                      (result, task_id))
    return "ok"


def list_tasks(status: str | None = None) -> str:
    """Görevler (id | rol | tür | durum | payload/sonuç)."""
    q, args = "SELECT * FROM tasks", []
    if status:
        q += " WHERE status=?"
        args.append(status)
    rows = con().execute(q + " ORDER BY id", args).fetchall()
    return "\n".join(f"{r['id']} | {r['role']} | {r['kind']} | {r['status']} | "
                     f"{(r['result'] or r['payload'])[:80]}" for r in rows) or "(görev yok)"


# ───────────────────────── Doğrulama ve sorunlar ─────────────────────────

def run_checks(section_id: str, include_info: bool = False) -> str:
    """Bölümde deterministik kontroller: bilinmeyen atıf, kaynakta olmayan sayı/alıntı, kaynaktan tırnaksız
    kopya (8+ ardışık kelime: kendi cümlenle yaz), doğrulanmamış not; üslup: uzun cümle, iddialı ifade, AI kalıbı, tekrar, yeniden tanımlanan kısaltma,
    kaynak düzeyine uymayan akademik fiil. include_info=True atıfsız cümleleri de listeler."""
    c = con()
    s = _section(section_id)
    ids = set(checks.cited_ids(s["text"]))
    notes: dict[str, dict] = {}
    page_texts: dict[str, str] = {}
    if ids:
        qs = ",".join("?" * len(ids))
        for r in c.execute(f"SELECT * FROM notes WHERE id IN ({qs})", list(ids)):
            notes[r["id"]] = dict(r)
            if r["page"] is not None:
                p = c.execute("SELECT text FROM pages WHERE source_id=? AND page=?",
                              (r["source_id"], r["page"])).fetchone()
                if p:
                    page_texts[r["id"]] = p["text"]
    data_texts: dict[str, str] = {}
    for d in set(checks.DATA_RE.findall(s["text"])):
        if d == "tarama":
            data_texts[d] = screening_report()
        else:
            from . import results, xref
            p = results.resolve(con(), d)
            if p is not None:
                data_texts[d] = xref.dataset_text(p)
    # atıf verilmeden kopyalanan cümleler için: bölüme bağlı notların alıntıları
    copy_sources = " ".join(r["quote"] for r in c.execute("SELECT quote FROM notes WHERE sections LIKE ?",
                                                          (f"%,{section_id},%",)))
    found = checks.check_text(s["text"], notes, page_texts, data_texts, results=s["kind"] == "results",
                              copy_sources=copy_sources)
    prior = "\n\n".join(r["text"] for r in c.execute("SELECT text FROM sections WHERE ord < ? ORDER BY ord",
                                                       (s["ord"],)))
    found += checks.style_check(s["text"], {k: v.get("level", 1) for k, v in notes.items()}, prior)
    if not include_info:
        found = [f for f in found if f.severity != "info"]
    return _j(checks.summarize(found))


def log_issue(section_id: str, severity: str, kind: str, text: str, suggestion: str = "") -> str:
    """Bir bölüm için sorun kaydı aç. severity: major | minor | info."""
    if severity not in ("major", "minor", "info"):
        raise ValueError("severity: major | minor | info")
    prefix = REVIEWER_PREFIX.get(role(), {"verifier": "V-", "editor": "E-"}.get(role(), "X-"))
    with tx(con()):
        _section(section_id)
        iid = next_id(con(), "issues", prefix, 0)
        con().execute("INSERT INTO issues(id,section_id,origin,round,severity,kind,text,suggestion) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (iid, section_id, role(), _round(), severity, kind, text, suggestion))
    return iid


def get_issues_for_section(section_id: str, status: str = "open") -> str:
    """Bölümün sorunları (yazarın revizyonda bakacağı liste)."""
    rows = con().execute("SELECT * FROM issues WHERE section_id=? AND status=? ORDER BY id",
                         (section_id, status)).fetchall()
    return "\n".join(f"{r['id']} [{r['severity']}/{r['kind']}] {r['text']}"
                     + (f" → öneri: {r['suggestion']}" if r["suggestion"] else "") for r in rows) or "(sorun yok)"


def respond_issue(issue_id: str, response: str, resolved: bool = True) -> str:
    """Soruna yanıt ver. resolved=False: öneriye gerekçeli itiraz."""
    with tx(con()):
        cur = con().execute("UPDATE issues SET response=?, status=? WHERE id=?",
                            (response, "answered" if resolved else "rejected", issue_id))
        if cur.rowcount == 0:
            raise ValueError("Sorun yok.")
    return "ok"


def dismiss_issue(issue_id: str, reason: str) -> str:
    """[Editör] Gereksiz ya da yanlış bir talebi gerekçeyle reddet: sorun 'rejected' olur, revizyonda yazara
    gitmez; gerekçe sorunun yanıtına yazılır (hakem bir sonraki turda görür)."""
    if not reason.strip():
        raise ValueError("Ret gerekçesi zorunlu.")
    with tx(con()):
        cur = con().execute("UPDATE issues SET response=?, status='rejected' WHERE id=? AND status='open'",
                            (f"Editör: {reason.strip()}", issue_id))
        if cur.rowcount == 0:
            raise ValueError("Açık durumda böyle bir sorun yok.")
    return "ok"


# ───────────────────────── Hakem süreci ─────────────────────────

def assemble_manuscript() -> str:
    """Bölümleri birleştir, atıfları numaralandır, kaynakçayı KOD ile üret, yeni sürüm kaydet."""
    v, text, warnings = _asm.snapshot(con())
    return _j({"version": v, "words": len(text.split()), "warnings": warnings[:20]})


def get_manuscript(version: int | None = None) -> str:
    """Makalenin birleştirilmiş hali (varsayılan: son sürüm)."""
    if version is None:
        row = con().execute("SELECT * FROM manuscripts ORDER BY version DESC LIMIT 1").fetchone()
    else:
        row = con().execute("SELECT * FROM manuscripts WHERE version=?", (version,)).fetchone()
    if not row:
        raise ValueError("Henüz birleştirilmiş makale yok.")
    return f"<!-- sürüm {row['version']} -->\n{row['text']}"


def get_diff(from_version: int, to_version: int | None = None) -> str:
    """İki makale sürümü arasındaki fark (2. tur hakemleri tam metin yerine bunu okur)."""
    return _asm.diff(con(), from_version, to_version)


SUB_SCORES = ("soundness", "contribution", "clarity")  # her biri 1-4 (NeurIPS benzeri)


def _validate_scores(rep: dict) -> dict:
    sc = rep.get("scores")
    if not isinstance(sc, dict):
        raise ValueError('"scores" zorunlu: {"overall":1-10, "soundness":1-4, "contribution":1-4, "clarity":1-4}')
    ov = sc.get("overall")
    if not isinstance(ov, int) or isinstance(ov, bool) or not 1 <= ov <= 10:
        raise ValueError("scores.overall 1-10 arası tam sayı olmalı.")
    out = {"overall": ov}
    for k in SUB_SCORES:
        v = sc.get(k)
        if v is None:
            continue
        if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 4:
            raise ValueError(f"scores.{k} 1-4 arası tam sayı olmalı.")
        out[k] = v
    return out


def consistency_flags(decision: str, overall: int, n_major: int, n_minor: int, rnd: int) -> list[str]:
    """Pozitiflik yanlılığı ve karar-puan-sorun uyumsuzluğu için basit sezgisel bayraklar.
    Raporu reddetmez; editöre sinyal verir (yapay sorun üretimini teşvik etmemek için)."""
    flags = []
    if overall >= 8 and n_major >= 1:
        flags.append("yüksek puan + major sorun")
    if overall >= 6 and n_major >= 3:
        flags.append("orta-üstü puan + çok sayıda major sorun")
    if decision in ("kabul", "küçük revizyon") and n_major >= 2:
        flags.append("hafif karar + birden çok major sorun")
    if decision == "kabul" and overall <= 5:
        flags.append("kabul kararı + düşük puan")
    if decision == "ret" and overall >= 6:
        flags.append("ret kararı + yüksek puan")
    if rnd == 1 and n_major + n_minor == 0:
        flags.append("ilk turda hiç sorun yok (olası pozitiflik yanlılığı)")
    return flags


def submit_review(report_json: str) -> str:
    """Hakem raporu gönder. JSON:
    {"decision":"kabul|küçük revizyon|büyük revizyon|ret","summary":"...",
     "scores":{"overall":1-10,"soundness":1-4,"contribution":1-4,"clarity":1-4},
     "issues":[{"section":"3.2","severity":"major|minor","kind":"metodoloji","text":"...","suggestion":"..."}]}
    overall ölçeği: 1-3 ret, 4-5 zayıf, 6 sınırda, 7-8 iyi, 9-10 çok güçlü.
    Her tur için bir kez gönderilir; sorunlar yazara otomatik iletilir."""
    if role() not in REVIEWER_PREFIX:
        raise ValueError("Sadece hakemler.")
    try:
        rep = json.loads(report_json)
    except json.JSONDecodeError as e:
        raise ValueError(f"Geçersiz JSON: {e}") from e
    if rep.get("decision") not in REVIEW_DECISIONS:
        raise ValueError(f"decision şunlardan biri olmalı: {REVIEW_DECISIONS}")
    scores = _validate_scores(rep)
    issues = rep.get("issues") or []
    c = con()
    known = {r["id"] for r in c.execute("SELECT id FROM sections")}
    for i, it in enumerate(issues):
        if it.get("severity") not in ("major", "minor"):
            raise ValueError(f"issues[{i}].severity major|minor olmalı")
        if it.get("section") not in known:
            raise ValueError(f"issues[{i}].section bilinmiyor: {it.get('section')}. Başlıklardaki numarayı kullan.")
    rnd = _round()
    n_major = sum(1 for it in issues if it["severity"] == "major")
    flags = consistency_flags(rep["decision"], scores["overall"], n_major, len(issues) - n_major, rnd)
    scores["flags"] = flags
    with tx(c):
        if c.execute("SELECT 1 FROM reviews WHERE round=? AND reviewer=?", (rnd, role())).fetchone():
            raise ValueError("Bu tur için raporun zaten var.")
        c.execute("INSERT INTO reviews(round, reviewer, decision, summary, raw, overall, scores) "
                  "VALUES(?,?,?,?,?,?,?)",
                  (rnd, role(), rep["decision"], rep.get("summary", ""), report_json,
                   scores["overall"], _j(scores)))
        ids = []
        for it in issues:
            iid = next_id(c, "issues", REVIEWER_PREFIX[role()], 0)
            c.execute("INSERT INTO issues(id,section_id,origin,round,severity,kind,text,suggestion) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (iid, it["section"], role(), rnd, it["severity"], it.get("kind", "genel"),
                       it["text"], it.get("suggestion", "")))
            ids.append(iid)
    msg = f"ok tur {rnd}: puan {scores['overall']}/10, {len(ids)} sorun ({', '.join(ids)})"
    return msg + (f"; editöre bayrak: {'; '.join(flags)}" if flags else "")


def review_scores() -> str:
    """[Editör] Tüm turların hakem puanları, sorun sayıları, uyarı bayrakları ve puan eğilimi."""
    c = con()
    rows = c.execute("SELECT * FROM reviews ORDER BY round, reviewer").fetchall()
    if not rows:
        return "(rapor yok)"
    lines = ["tur | hakem | genel | sağlamlık/katkı/açıklık | karar | major/minor | bayrak"]
    trend: dict[str, list[str]] = {}
    for r in rows:
        sc = json.loads(r["scores"] or "{}")
        cnt = {x["severity"]: x["n"] for x in c.execute(
            "SELECT severity, COUNT(*) AS n FROM issues WHERE origin=? AND round=? GROUP BY severity",
            (r["reviewer"], r["round"]))}
        subs = "/".join(str(sc.get(k, "-")) for k in SUB_SCORES)
        lines.append(f"{r['round']} | {r['reviewer']} | {r['overall'] if r['overall'] is not None else '-'} | "
                     f"{subs} | {r['decision']} | {cnt.get('major', 0)}/{cnt.get('minor', 0)} | "
                     f"{'; '.join(sc.get('flags', [])) or '-'}")
        trend.setdefault(r["reviewer"], []).append(str(r["overall"] if r["overall"] is not None else "-"))
    lines.append("")
    lines += [f"eğilim {k}: {' → '.join(v)}" for k, v in trend.items()]
    return "\n".join(lines)


def get_my_review(round: int | None = None) -> str:
    """Kendi önceki raporun (diğer hakeminkini göremezsin)."""
    rnd = round or _round() - 1 or 1
    row = con().execute("SELECT raw FROM reviews WHERE round=? AND reviewer=?", (rnd, role())).fetchone()
    return row["raw"] if row else "(rapor yok)"


def get_responses_to_my_issues() -> str:
    """Açtığın sorunlara yazarın yanıtları (2. tur için)."""
    rows = con().execute("SELECT * FROM issues WHERE origin=? ORDER BY round, id", (role(),)).fetchall()
    return "\n".join(f"{r['id']} (tur {r['round']}, {r['status']}) {r['text'][:120]}\n  ↳ yanıt: {r['response'] or '-'}"
                     for r in rows) or "(sorun yok)"


def get_reviews(round: int | None = None) -> str:
    """[Editör] Bir turun tüm hakem raporları."""
    rnd = round or _round()
    rows = con().execute("SELECT * FROM reviews WHERE round=? ORDER BY reviewer", (rnd,)).fetchall()
    return "\n\n".join(f"## {r['reviewer']} — {r['decision']}\n{r['raw']}" for r in rows) or "(rapor yok)"


def submit_decision(decision: str, summary: str) -> str:
    """[Editör] Tur kararı. Revizyon kararı turu bir artırır."""
    if decision not in REVIEW_DECISIONS:
        raise ValueError(f"decision: {REVIEW_DECISIONS}")
    c = con()
    rnd = _round()
    with tx(c):
        c.execute("INSERT INTO decisions(round, decision, summary) VALUES(?,?,?) "
                  "ON CONFLICT(round) DO UPDATE SET decision=excluded.decision, summary=excluded.summary",
                  (rnd, decision, summary))
        if "revizyon" in decision:
            set_meta(c, "round", str(rnd + 1))
    return f"ok tur {rnd}: {decision}"


# ───────────────────────── Ölçüm ─────────────────────────

def usage_report() -> str:
    """Rol ve araç bazında yaklaşık token kullanımı (karakter/4) ve oturum maliyetleri."""
    rows = con().execute(
        "SELECT role, tool, COUNT(*) AS n, SUM(in_chars) AS i, SUM(out_chars) AS o, SUM(cost_usd) AS usd "
        "FROM usage WHERE tool NOT LIKE 'session:%' GROUP BY role, tool ORDER BY o DESC"
    ).fetchall()
    tool_lines = [
        f"{r['role']:<10} {r['tool']:<28} {r['n']:>4}x  ~in {r['i'] // 4:>6} tok  ~out {r['o'] // 4:>7} tok"
        + (f"  ${r['usd']:.4f}" if r["usd"] else "")
        for r in rows
    ]
    # Oturumlar: claude -p'nin bildirdiği gerçek tokenler. Girdi = önbelleksiz + önbelleğe yazılan + önbellekten okunan.
    sess = con().execute(
        "SELECT role, substr(tool, 9) AS kind, COUNT(*) AS n, SUM(cost_usd) AS usd, AVG(turns) AS turns, "
        "SUM(COALESCE(in_tok,0) + COALESCE(cache_write,0) + COALESCE(cache_read,0)) AS i, "
        "SUM(COALESCE(cache_read,0)) AS cr, SUM(COALESCE(out_tok,0)) AS o "
        "FROM usage WHERE tool LIKE 'session:%' GROUP BY role, kind ORDER BY usd DESC"
    ).fetchall()
    sess_lines = [
        f"{r['role']:<10} {r['kind']:<20} {r['n']:>3}x  tur ort {r['turns'] or 0:>4.1f}  girdi {r['i']:>9}"
        f" (önbellek %{100 * r['cr'] // r['i'] if r['i'] else 0:>2})  çıktı {r['o']:>7}"
        + (f"  ${r['usd']:.4f}" if r["usd"] else "")
        for r in sess
    ]
    if sess_lines:
        total = sum(r["usd"] or 0 for r in sess)
        sess_lines = ["OTURUMLAR (gerçek token)", *sess_lines, f"toplam ${total:.4f}"]
        if tool_lines:
            tool_lines = ["ARAÇLAR (~karakter/4)", *tool_lines]
    return "\n".join(sess_lines + ([""] if sess_lines and tool_lines else []) + tool_lines) or "(kayıt yok)"


# ───────────────────────── Dil düzeltimi ─────────────────────────

def _glossary() -> dict[str, list[str]]:
    return {r["term"]: json.loads(r["avoid"]) for r in con().execute("SELECT * FROM glossary ORDER BY term")}


def get_glossary() -> str:
    """Terim sözlüğü: tercih edilen terim ← kaçınılacak varyantlar (not)."""
    rows = con().execute("SELECT * FROM glossary ORDER BY term").fetchall()
    return "\n".join(f"{r['term']} ← {', '.join(json.loads(r['avoid'])) or '-'}"
                     + (f"  ({r['note']})" if r["note"] else "") for r in rows) or "(sözlük boş)"


def set_glossary_term(term: str, avoid: list[str], note: str = "") -> str:
    """Sözlüğe terim ekle/güncelle. avoid: kaçınılacak varyantlar. Türkçe ekler için KÖK yaz
    (ör. 'örnek grub' hem 'örnek grubu' hem 'örnek grubunda'yı yakalar)."""
    if not term.strip():
        raise ValueError("Boş terim.")
    with tx(con()):
        con().execute("INSERT INTO glossary(term, avoid, note) VALUES(?,?,?) ON CONFLICT(term) DO UPDATE "
                      "SET avoid=excluded.avoid, note=excluded.note",
                      (term.strip(), _j([a.strip() for a in avoid if a.strip()]), note))
    return "ok"


def delete_glossary_term(term: str) -> str:
    """Sözlükten terim sil."""
    with tx(con()):
        con().execute("DELETE FROM glossary WHERE term=?", (term,))
    return "ok"


def lint_section(section_id: str | None = None) -> str:
    """Model kullanmayan dil denetimi: sözlük dışı terim, ilk geçişte açılmamış ya da yeniden tanımlanmış
    kısaltma, çift boşluk, karışık ondalık/yüzde biçimi, uzun cümle, iddialı ifade, AI kalıbı, tekrar. section_id verilmezse tüm makale. Kısaltma kontrolü makale sırasına göredir."""
    secs = [(r["id"], r["text"]) for r in con().execute("SELECT id, text FROM sections ORDER BY ord")]
    found = checks.lint_sections(secs, _glossary())
    if section_id is not None:
        _section(section_id)
        found = [f for f in found if f["section"] in (section_id, "*")]
    return "\n".join(f"[{f['section']}] {f['severity']}/{f['kind']}: {f['detail']}" for f in found) or "(sorun yok)"


def _apply_protected(text: str, patches: list[dict]) -> tuple[str, list[tuple[dict, list[str]]]]:
    """Korumalı yamaları uygular; (yeni_metin, anlam_riskli_yamalar). Korunan öğe değişirse hiçbiri uygulanmaz."""
    new, risky = text, []
    for i, p in enumerate(patches):
        n = new.count(p["old"])
        if n != 1:
            raise ValueError(f"Yama {i}: 'old' metinde {n} kez geçiyor (1 olmalı). Hiçbir yama uygulanmadı.")
        bad = checks.invariant_violations(p["old"], p["new"])
        if bad:
            raise ValueError(f"Yama {i} reddedildi, değişmemesi gerekenler değişti: {', '.join(bad)}. "
                             "Hiçbir yama uygulanmadı.")
        mc = checks.meaning_changes(p["old"], p["new"])
        if mc:
            risky.append((p, mc))
        new = new.replace(p["old"], p["new"], 1)
    bad = checks.invariant_violations(text, new)  # yamaların birleşik etkisi
    if bad:
        raise ValueError(f"Yamalar birlikte {', '.join(bad)} değiştiriyor. Hiçbir yama uygulanmadı.")
    return new, risky


def copyedit_patch(id: str, patches: list[dict], expected_version: int) -> str:
    """Dil düzeltimi yaması: [{"old":"...","new":"..."}]. id: bölüm kimliği ya da 'abstract' (özet).
    KORUMALI: bir yamada atıf, sayı, tırnaklı alıntı, veri/nesne etiketi veya [KAYNAK GEREKLİ] değişirse TÜM
    yamalar reddedilir. İddianın gücünü değiştiren ifadeler (nedensellik, kesinlik, nicelik, olumsuzluk...)
    değişirse yama uygulanır ama insan kontrolü için 'anlam_riski' kaydı açılır."""
    c = con()
    with tx(c):
        if id == "abstract":
            cur_v = int(get_meta(c, "abstract_version", "0"))
            old_text = get_meta(c, "abstract")
            if not old_text:
                raise ValueError("Özet henüz yazılmadı.")
        else:
            s = _section(id)
            cur_v, old_text = s["version"], s["text"]
        if cur_v != expected_version:
            raise ValueError(f"Sürüm çakışması: güncel v{cur_v}.")
        body_before = _body_hash()
        current = [k for k in ("abstract_basis", "highlights_basis", "cover_letter_basis")
                   if get_meta(c, k) == body_before]
        text, risky = _apply_protected(old_text, patches)
        if id == "abstract":
            set_meta(c, "abstract", text)
            set_meta(c, "abstract_version", str(cur_v + 1))
        else:
            c.execute("UPDATE sections SET text=?, version=version+1 WHERE id=?", (text, id))
            # anlam koruyan dil düzeltimi özeti, öne çıkanları ve kapak mektubunu eskitmez
            body_after = _body_hash()
            for k in current:
                set_meta(c, k, body_after)
        ids = []
        for p, mc in risky:
            iid = next_id(c, "issues", "C-", 0)
            c.execute("INSERT INTO issues(id,section_id,origin,round,severity,kind,text) VALUES(?,?,?,?,?,?,?)",
                      (iid, id, role(), _round(), "minor", "anlam_riski",
                       f"Dil düzeltimi anlamı değiştirmiş olabilir ({'; '.join(mc)}): "
                       f"“{p['old'][:150]}” → “{p['new'][:150]}”"))
            ids.append(iid)
    msg = f"ok v{expected_version + 1}: {len(patches)} yama"
    return msg + (f"; insan kontrolü için anlam riski kaydı: {', '.join(ids)}" if ids else "")


# ───────────────────────── Özet (en son yazılır) ─────────────────────────

def _body_hash() -> str:
    import hashlib
    h = hashlib.sha256()
    for r in con().execute("SELECT id, title, text FROM sections ORDER BY ord"):
        h.update(f"{r['id']}\x00{r['title']}\x00{r['text']}\x01".encode("utf-8"))
    return h.hexdigest()


def abstract_status() -> str:
    """Özet durumu: yok | güncel | ESKİMİŞ (özet yazıldıktan sonra bölümler değişti: yeniden yaz)."""
    c = con()
    if not get_meta(c, "abstract"):
        return "yok"
    return "güncel" if get_meta(c, "abstract_basis") == _body_hash() else "ESKİMİŞ"


def _abstract_blockers() -> list[str]:
    c = con()
    out = []
    empty = [r["id"] for r in c.execute("SELECT id FROM sections WHERE trim(text)='' ORDER BY ord")]
    if not c.execute("SELECT 1 FROM sections LIMIT 1").fetchone():
        out.append("ana hat boş")
    if empty:
        out.append(f"boş bölüm: {', '.join(empty)}")
    marked = [r["id"] for r in c.execute("SELECT id FROM sections WHERE instr(text, ?) > 0 ORDER BY ord",
                                         (checks.NEEDS_SOURCE,))]
    if marked:
        out.append(f"{checks.NEEDS_SOURCE} işareti olan bölüm: {', '.join(marked)}")
    n = c.execute("SELECT COUNT(*) AS n FROM issues WHERE status='open' AND kind!='anlam_riski'").fetchone()["n"]
    if n:
        out.append(f"{n} açık sorun")
    return out


def get_abstract() -> str:
    """Özet, anahtar kelimeler, sürüm ve durum (güncel / ESKİMİŞ)."""
    c = con()
    return _j({"abstract": get_meta(c, "abstract"), "keywords": json.loads(get_meta(c, "abstract_keywords", "[]")),
               "version": int(get_meta(c, "abstract_version", "0")), "status": abstract_status()})


def write_abstract(text: str, keywords: list[str], expected_version: int) -> str:
    """Özeti yaz (EN SON: tüm bölümler bitmiş, açık sorun yokken). Önce get_abstract_rules'taki YAPI rehberini
    oku: giriş (önem+boşluk) → gelişme (amaç, yöntem, bulgular) → sonuç (çıkarım), etkili geçişlerle. Makalenin SON hâlini özetler:
    özetteki her sayı (tek haneliler dahil) makale gövdesinde geçmeli; özette atıf [N-xxxx], veri etiketi,
    nesne anması (@tbl:x, 'Tablo 2') olmaz. Kelime sınırı ve yapı makale tipine göredir (get_abstract_rules).
    Bölümler sonradan değişirse özet ESKİMİŞ olur ve yeniden yazılmalıdır."""
    from . import articletype
    c = con()
    blockers = _abstract_blockers()
    if blockers:
        raise ValueError("Özet en son yazılır; önce: " + "; ".join(blockers))
    cur_v = int(get_meta(c, "abstract_version", "0"))
    if cur_v != expected_version:
        raise ValueError(f"Sürüm çakışması: güncel v{cur_v} (get_abstract).")
    problems = []
    if checks.cited_ids(text) or checks.DATA_RE.search(text):
        problems.append("özette atıf veya veri etiketi olmaz")
    if checks.XREF_RE.search(text) or checks.PLACE_RE.search(text) or checks.MANUAL_XREF_RE.search(text):
        problems.append("özette tablo/şekil/denklem anılmaz")
    rules = articletype.abstract_rules(c)
    words = len(text.split())
    if words > rules["max_words"]:
        problems.append(f"{words} kelime; sınır {rules['max_words']}")
    struct_err, struct_warn = checks.abstract_structure(text, rules)
    problems += struct_err
    kw = [k.strip() for k in keywords if k.strip()]
    kmin, kmax = rules["keywords_min"], rules["keywords_max"]
    if not (kmin <= len(kw) <= kmax):
        need = f"{kmin}-{kmax}" if kmin != kmax else str(kmin)
        problems.append(f"{len(kw)} anahtar kelime; {need} gerekli")
    folded = [checks.normalize(k) for k in kw]
    dup = sorted({k for k in folded if folded.count(k) > 1})
    if dup:
        problems.append("tekrarlanan anahtar kelime: " + ", ".join(dup))
    too_long = [k for k in kw if len(k.split()) > 4]
    if too_long:
        problems.append("4 sözcükten uzun anahtar kelime (ifade değil terim olmalı): " + "; ".join(too_long))
    body = " ".join(checks.strip_cites(r["text"]) for r in c.execute("SELECT text FROM sections"))
    available = checks.numbers_in(body)
    missing = [n for n in checks._significant_numbers(text, include_single=True)
               if not (checks.number_variants(n) & available)]
    if missing:
        problems.append("makale gövdesinde geçmeyen sayı(lar): " + ", ".join(dict.fromkeys(missing)))
    if problems:
        raise ValueError("Özet reddedildi: " + "; ".join(problems))
    with tx(c):
        set_meta(c, "abstract", text.strip())
        set_meta(c, "abstract_keywords", _j(kw))
        set_meta(c, "abstract_version", str(cur_v + 1))
        set_meta(c, "abstract_basis", _body_hash())
    msg = f"ok v{cur_v + 1}: {words}/{rules['max_words']} kelime, {len(kw)} anahtar kelime"
    return msg + "".join(f"\nUYARI: {w}" for w in struct_warn)


def get_abstract_rules() -> str:
    """Makale tipine göre özet kuralları (kelime sınırı, yapılandırılmış mı, başlıklar)."""
    from . import articletype
    return _j(articletype.abstract_rules(con()))


# ───────────────────────── Öne çıkanlar (highlights) ─────────────────────────

HIGHLIGHTS_MAX = 5             # dergilerin üst sınırı (Elsevier: 3-5 madde)
HIGHLIGHTS_MIN = 3
HIGHLIGHTS_DEFAULT_WORDS = 15  # madde başına; ~85 karakter (Elsevier sınırı) ile uyumlu


def highlights_rules() -> dict:
    c = con()
    w = get_meta(c, "highlights_words", "")
    n = get_meta(c, "highlights_count", "")
    mx = int(n) if n else HIGHLIGHTS_MAX
    return {"max_items": mx, "min_items": min(HIGHLIGHTS_MIN, mx),
            "max_words": int(w) if w else HIGHLIGHTS_DEFAULT_WORDS, "max_words_set_by_user": bool(w),
            "max_items_set_by_user": bool(n),
            "guide": "Her madde makalenin tek bir ana bulgusunu ya da katkısını, tek ve kısa bir cümleyle verir. "
                     "Sıra: problem/amaç → yöntem (gerekirse) → ana bulgular → çıkarım. Maddeler birbirini tekrar "
                     "etmez, özetten cümle kopyalamaz. Atıf, veri etiketi, tablo/şekil anması, kısaltma tanımı yok. "
                     "Gövdede olmayan sayı yok. İddianın gücü gövdedekini aşmaz (temkinli fiil)."}


def get_highlights_rules() -> str:
    """Öne çıkanlar kuralları: madde sayısı (en fazla 5), madde başına kelime sınırı, yazım rehberi."""
    return _j(highlights_rules())


def highlights_status() -> str:
    """yok | güncel | ESKİMİŞ (yazıldıktan sonra bölümler değişti: yeniden yaz)."""
    c = con()
    if not json.loads(get_meta(c, "highlights", "[]")):
        return "yok"
    return "güncel" if get_meta(c, "highlights_basis") == _body_hash() else "ESKİMİŞ"


def get_highlights() -> str:
    """Öne çıkanlar maddeleri, sürüm ve durum."""
    c = con()
    return _j({"highlights": json.loads(get_meta(c, "highlights", "[]")),
               "version": int(get_meta(c, "highlights_version", "0")), "status": highlights_status()})


def write_highlights(items: list[str], expected_version: int) -> str:
    """Öne çıkanları (highlights) yaz: özetle birlikte EN SON, makale kesinleşince. Kurallar get_highlights_rules:
    en fazla 5 madde, madde başına kelime sınırı, her madde tek cümle; atıf/veri etiketi/nesne anması/kısaltma
    tanımı yok, gövdede geçmeyen sayı yok, iddialı ifade ve kalıp ifade yok, maddeler birbirini tekrar etmez."""
    c = con()
    blockers = _abstract_blockers()
    if blockers:
        raise ValueError("Öne çıkanlar en son yazılır; önce: " + "; ".join(blockers))
    cur_v = int(get_meta(c, "highlights_version", "0"))
    if cur_v != expected_version:
        raise ValueError(f"Sürüm çakışması: güncel v{cur_v} (get_highlights).")
    r = highlights_rules()
    hl = [" ".join(str(i).strip().lstrip("-•*·– ").split()) for i in items]
    hl = [h for h in hl if h]
    problems = []
    if not r["min_items"] <= len(hl) <= r["max_items"]:
        problems.append(f"{len(hl)} madde; {r['min_items']}-{r['max_items']} olmalı")
    body = " ".join(checks.strip_cites(x["text"]) for x in c.execute("SELECT text FROM sections"))
    available = checks.numbers_in(body)
    seen: list[str] = []
    for k, h in enumerate(hl, 1):
        p = []
        n = len(h.split())
        if n > r["max_words"]:
            p.append(f"{n} kelime (sınır {r['max_words']})")
        if len(checks.split_sentences(h)) > 1:
            p.append("tek cümle olmalı")
        if checks.cited_ids(h) or checks.DATA_RE.search(h):
            p.append("atıf/veri etiketi olmaz")
        if checks.XREF_RE.search(h) or checks.MANUAL_XREF_RE.search(h):
            p.append("tablo/şekil/denklem anılmaz")
        if checks.ABBR_DEF_RE.search(h):
            p.append("kısaltma tanımı olmaz")
        miss = [x for x in checks._significant_numbers(h, include_single=True)
                if not (checks.number_variants(x) & available)]
        if miss:
            p.append("gövdede geçmeyen sayı: " + ", ".join(miss))
        norm = checks.normalize(h)
        for kind, marks in (("iddialı ifade", checks.ASSERTIVE), ("kalıp ifade", checks.AI_PATTERNS)):
            hits = checks._has(norm, marks)
            if hits:
                p.append(f"{kind}: {', '.join(hits)}")
        if norm in seen:
            p.append("başka bir maddeyle aynı")
        seen.append(norm)
        if p:
            problems.append(f"madde {k}: " + "; ".join(p))
    if problems:
        raise ValueError("Öne çıkanlar reddedildi: " + " | ".join(problems))
    warns = []
    firsts = [checks._first_word(h) for h in hl]
    if len(set(firsts)) < len(firsts):
        warns.append("birden çok madde aynı sözcükle başlıyor: çeşitlendir")
    ab = checks.normalize(get_meta(c, "abstract", ""))
    copied = [k for k, h in enumerate(hl, 1) if len(h.split()) >= 6 and checks.normalize(h).rstrip(".") in ab]
    if copied:
        warns.append(f"özetten birebir kopyalanmış madde: {copied}")
    with tx(c):
        set_meta(c, "highlights", _j(hl))
        set_meta(c, "highlights_version", str(cur_v + 1))
        set_meta(c, "highlights_basis", _body_hash())
    longest = max(len(h.split()) for h in hl)
    return f"ok v{cur_v + 1}: {len(hl)} madde, en uzunu {longest}/{r['max_words']} kelime" + \
        "".join(f"\nUYARI: {w}" for w in warns)


def list_issues(kind: str | None = None, status: str = "open") -> str:
    """Sorun kayıtları (tür ve duruma göre filtre). Ör. kind='anlam_riski'."""
    q, args = "SELECT * FROM issues WHERE status=?", [status]
    if kind:
        q += " AND kind=?"
        args.append(kind)
    rows = con().execute(q + " ORDER BY id", args).fetchall()
    return "\n".join(f"{r['id']} [{r['section_id']}] {r['severity']}/{r['kind']}: {r['text']}" for r in rows) \
        or "(kayıt yok)"


# ───────────────────────── Dil ve atıf stili ─────────────────────────

def get_citation_style() -> str:
    """Makale dili ve atıf stili kuralları (kullanıcının seçimi; ajanlar değiştiremez)."""
    from . import citation
    return citation.rules_for(role(), con())


# ───────────────────────── Şekil / tablo / denklem ─────────────────────────

import re as _re
import shutil as _shutil

FIG_EXT = {".png", ".jpg", ".jpeg", ".pdf"}


def _check_label(label: str, kind: str) -> str:
    if not _re.fullmatch(rf"{kind}:[a-z0-9_-]+", label):
        raise ValueError(f"Etiket '{kind}:kucuk_harf_rakam' biçiminde olmalı (ör. {kind}:demografi).")
    return label


def _check_note_ids(note_ids: list[str] | None) -> str:
    ids = list(dict.fromkeys(note_ids or []))
    if ids:
        known = {r["id"] for r in con().execute(
            f"SELECT id FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids)}
        bad = [i for i in ids if i not in known]
        if bad:
            raise ValueError(f"Bilinmeyen not: {', '.join(bad)}")
    return _j(ids)


def _dataset_path(name: str | None) -> str | None:
    if not name:
        return None
    from . import results
    p = results.resolve(con(), name)
    if p is None:
        raise ValueError(f"Veri dosyası yok: {name}. list_datasets ile bak (bulgu verisini kullanıcı sabit "
                         "'bulgular/' klasörüne koyar).")
    return str(p)


def _insert_object(label: str, kind: str, caption: str, content: str, note_ids: str, data_file: str | None) -> str:
    from . import xref
    with tx(con()):
        if con().execute("SELECT 1 FROM objects WHERE label=?", (label,)).fetchone():
            raise ValueError(f"{label} zaten var; update_object kullan.")
        con().execute("INSERT INTO objects(label, kind, caption, content, note_ids, data_file, created_by) "
                      "VALUES(?,?,?,?,?,?,?)", (label, kind, caption, content, note_ids, data_file, role()))
    row = con().execute("SELECT * FROM objects WHERE label=?", (label,)).fetchone()
    problems = xref._check_numbers(con(), row) if kind in ("fig", "tbl") else []
    msg = f"ok {label}. Metinde @{label} ile an, ayrı satırda [[{label}]] ile yerleştir."
    return msg + "".join(f"\nUYARI: {p.detail}" for p in problems)


def add_table(label: str, caption: str, table_markdown: str, note_ids: list[str] | None = None,
              data_file: str | None = None) -> str:
    """Tablo ekle. table_markdown: Markdown boru tablosu (| a | b |). Değerler SADECE note_ids'teki notlardan
    veya kullanıcının verdiği veri dosyasından (data_file, bkz. list_datasets) gelmeli; kaynakta olmayan sayı
    hata olarak raporlanır. Numara verme: numarayı sistem metindeki sıraya göre atar."""
    _check_label(label, "tbl")
    lines = [ln for ln in table_markdown.strip().splitlines() if ln.strip()]
    if len(lines) < 3 or not all(ln.lstrip().startswith("|") for ln in lines):
        raise ValueError("Markdown boru tablosu bekleniyor: başlık satırı, |---| ayırıcı ve en az bir veri satırı.")
    return _insert_object(label, "tbl", caption, table_markdown.strip(), _check_note_ids(note_ids),
                          _dataset_path(data_file))


def add_equation(label: str, latex: str, caption: str = "") -> str:
    """Denklem ekle (LaTeX, $ işaretsiz; ör. 'y = \beta_0 + \beta_1 x'). Numarayı sistem verir."""
    _check_label(label, "eq")
    if not latex.strip() or "$" in latex:
        raise ValueError("LaTeX ifadesini $ işaretleri olmadan ver.")
    return _insert_object(label, "eq", caption, latex.strip(), "[]", None)


def add_figure(label: str, path: str, caption: str, note_ids: list[str] | None = None,
               data_file: str | None = None) -> str:
    """[Kullanıcı/yönetici] Hazır şekil dosyasını ekle (png/jpg/pdf); data/figures/ altına kopyalanır."""
    _check_label(label, "fig")
    src = Path(path).expanduser().resolve()
    if not src.is_file() or src.suffix.lower() not in FIG_EXT:
        raise ValueError(f"Şekil dosyası yok ya da biçim desteklenmiyor ({', '.join(sorted(FIG_EXT))}): {src}")
    dest = _data_dir() / "figures" / f"{label.split(':', 1)[1]}{src.suffix.lower()}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    _shutil.copyfile(src, dest)
    return _insert_object(label, "fig", caption, str(dest), _check_note_ids(note_ids), _dataset_path(data_file))


def update_object(label: str, caption: str | None = None, content: str | None = None,
                  note_ids: list[str] | None = None) -> str:
    """Tablo/denklem içeriğini, başlığı veya kaynak notlarını güncelle (şekil dosyası değiştirilemez)."""
    from . import xref
    row = con().execute("SELECT * FROM objects WHERE label=?", (label,)).fetchone()
    if not row:
        raise ValueError(f"Nesne yok: {label}")
    if content is not None and row["kind"] == "fig":
        raise ValueError("Şekil dosyasını kullanıcı değiştirir (makale add-figure / add-results).")
    if caption is not None and row["kind"] == "fig" and role() != "admin":
        raise ValueError("Şekil başlığını kullanıcı verir (yazar görseli göremez): makale caption <etiket> \"...\"")
    if content is not None and row["origin"].startswith("user_results") and role() != "admin":
        raise ValueError("Bu tablo kullanıcının bulgu klasöründen geliyor; içeriği dosyadan birebir alınır. "
                         "Değişiklik için klasörü güncelleyip 'makale add-results' ile yeniden içe aktarın.")
    with tx(con()):
        con().execute("UPDATE objects SET caption=COALESCE(?, caption), content=COALESCE(?, content), "
                      "note_ids=COALESCE(?, note_ids) WHERE label=?",
                      (caption, content, _check_note_ids(note_ids) if note_ids is not None else None, label))
    row = con().execute("SELECT * FROM objects WHERE label=?", (label,)).fetchone()
    problems = xref._check_numbers(con(), row) if row["kind"] in ("fig", "tbl") else []
    return "ok" + "".join(f"\nUYARI: {p.detail}" for p in problems)


def delete_object(label: str) -> str:
    """[Yönetici] Nesneyi sil (metinde anılıyorsa önce metinden çıkarılmalı)."""
    from .checks import PLACE_RE, XREF_RE
    for r in con().execute("SELECT id, text FROM sections"):
        if label in XREF_RE.findall(r["text"]) + PLACE_RE.findall(r["text"]):
            raise ValueError(f"{label} bölüm {r['id']} içinde kullanılıyor.")
    with tx(con()):
        con().execute("DELETE FROM objects WHERE label=?", (label,))
    return "ok"


def list_objects() -> str:
    """Şekil/tablo/denklemler: etiket | güncel numara | başlık | kaynak."""
    from . import citation, xref
    secs = [(r["id"], r["text"]) for r in con().execute("SELECT id, text FROM sections ORDER BY ord")]
    objs = xref.objects(con())
    nums = xref.numbering(secs, objs)
    L = citation.lang(con())
    rows = sorted(objs.values(), key=lambda o: (xref.KINDS.index(o["kind"]), nums.get(o["label"], 0)))
    return "\n".join(
        f"{o['label']} | {L[o['kind']]} {nums.get(o['label'], '?')} | {o['caption'][:70] or '-'} | "
        f"kaynak: {', '.join(json.loads(o['note_ids'])) or (Path(o['data_file']).name if o['data_file'] else '-')}"
        for o in rows) or "(nesne yok)"


def check_xrefs(include_info: bool = False) -> str:
    """Şekil/tablo/denklem kontrolü (model kullanmaz): tanımsız atıf, yerleşmemiş/anılmamış nesne,
    çift yerleşim, ilk anılıştan önce yerleşim, numara sırası, eksik başlık/dosya, kaynakta olmayan değer."""
    from . import xref
    found = xref.analyze(con())
    if not include_info:
        found = [f for f in found if f.severity != "info"]
    return _j(xref.summarize(found))


def has_user_data() -> bool:
    """Sabit bulgu klasöründe (bulgular/) bulgu taşıyan dosya (tablo, şekil, çıktı) var mı?"""
    from . import results
    results.sync_fixed(con())
    return results.fixed_has_results(con())


def list_datasets() -> str:
    """Kullanıcının verileri ve bulgu klasörleri: yol ([D:yol] etiketinde kullanılır) | tür | boyut | makale nesnesi.
    Türler: table (sonuç tablosu), figure, code (asla çalıştırılmaz; Yöntem için oku), text (çıktı/günlük)."""
    d = _data_dir() / "datasets"
    if not d.is_dir():
        return "(veri dosyası yok)"
    manifest = {r["path"]: r for r in con().execute("SELECT * FROM results_files")}
    lines = []
    for p in sorted(x for x in d.rglob("*") if x.is_file()):
        rel = p.relative_to(d).as_posix()
        m = manifest.get(rel)
        kind = m["kind"] if m else "data"
        lines.append(f"{rel} | {kind} | {p.stat().st_size} bayt" + (f" | {m['label']}" if m and m["label"] else ""))
    return "\n".join(lines) or "(veri dosyası yok)"


def read_dataset(name: str, max_chars: int = 4000) -> str:
    """Veri dosyasının ilk max_chars karakteri (CSV/TXT)."""
    text = Path(_dataset_path(name)).read_text(encoding="utf-8", errors="replace")
    n = max(200, min(int(max_chars), 20000))
    return text[:n] + ("\n…(kesildi)" if len(text) > n else "")


# ───────────────────────── Başvuru: kapak mektubu (submission rolü) ─────────────────────────
# Hedef dergi, yayıncı şablonu ve anonimlik KULLANICININ seçimidir (makale submission / makale export);
# ajan bunları okuyabilir ama değiştiremez. Yazar adları ve iletişim bilgileri ajana hiç gösterilmez.

COVER_MIN_WORDS, COVER_MAX_WORDS = 120, 450
_COVER_FRAME_RE = _re.compile(
    r"^\s*(dear|sayın|sehr geehrte|madame|monsieur|estimad[oa])\b|\b(sincerely|yours (faithfully|truly)|"
    r"best regards|kind regards|saygılarımızla|saygılarımla|mit freundlichen|cordialement|atentamente)\b",
    _re.IGNORECASE | _re.MULTILINE)


def submission_settings() -> dict:
    """Kullanıcının başvuru seçimleri: hedef dergi, yayıncı şablonu, anonim (çift kör) mi."""
    c = con()
    anon = get_meta(c, "submit_anonymous")
    return {"journal": get_meta(c, "submit_journal") or get_meta(c, "journal"),
            "journal_chosen": bool(get_meta(c, "submit_journal")),
            "publisher": get_meta(c, "submit_publisher"),
            "anonymous": None if anon == "" else anon == "1"}


def cover_letter_status() -> str:
    """Kapak mektubu: yok | güncel | ESKİMİŞ (yazıldıktan sonra bölümler ya da hedef dergi değişti)."""
    c = con()
    if not get_meta(c, "cover_letter"):
        return "yok"
    s = submission_settings()
    if get_meta(c, "cover_letter_basis") != _body_hash() or get_meta(c, "cover_letter_journal") != s["journal"]:
        return "ESKİMİŞ"
    return "güncel"


def get_submission() -> str:
    """Başvuru bilgisi: hedef dergi, yayıncı, anonimlik, makale dili ve tipi, başlık, anahtar kelimeler,
    özet ve kapak mektubu durumu. Bu seçimler kullanıcınındır; değiştiremezsin."""
    from . import articletype, citation
    c = con()
    s = submission_settings()
    p = articletype.profile(c)
    return _j({"journal": s["journal"], "publisher": s["publisher"], "anonymous": s["anonymous"],
               "language": citation.lang(c)["name"], "article_type": p["name"] if p else None,
               "title": get_meta(c, "title"), "keywords": json.loads(get_meta(c, "abstract_keywords", "[]")),
               "abstract_status": abstract_status(), "cover_letter_status": cover_letter_status(),
               "cover_letter_words": [COVER_MIN_WORDS, COVER_MAX_WORDS]})


def get_cover_letter() -> str:
    """Kapak mektubu gövdesi, sürüm, durum ve hangi dergi için yazıldığı."""
    c = con()
    return _j({"text": get_meta(c, "cover_letter"), "version": int(get_meta(c, "cover_letter_version", "0")),
               "journal": get_meta(c, "cover_letter_journal"), "status": cover_letter_status()})


def write_cover_letter(text: str, expected_version: int) -> str:
    """Kapak mektubunun GÖVDESİNİ yaz (makale dilinde, 3-4 paragraf, paragraflar boş satırla ayrılır).
    Selamlama ('Dear Editor'), kapanış/imza, yazar adı ve standart beyanları (özgünlük, başka dergide
    değerlendirmede olmama, çıkar çatışması) YAZMA: sistem ekler. Atıf [N-xxxx], veri etiketi, tablo/şekil
    anması olmaz. Her sayı makale gövdesinde geçmeli. Dergi hakkında bilmediğin olgu (kapsam metni, etki
    faktörü, derginin yayımladığı makaleler) uydurma."""
    c = con()
    s = submission_settings()
    if not s["journal_chosen"]:
        raise ValueError("Hedef dergi seçilmemiş: kullanıcı 'makale submission' ile seçer.")
    if abstract_status() != "güncel":
        raise ValueError(f"Özet {abstract_status()}: kapak mektubu makalenin son hâlinden yazılır (önce run abstract).")
    cur_v = int(get_meta(c, "cover_letter_version", "0"))
    if cur_v != expected_version:
        raise ValueError(f"Sürüm çakışması: güncel v{cur_v} (get_cover_letter).")
    text = text.strip()
    problems = []
    if checks.cited_ids(text) or checks.DATA_RE.search(text):
        problems.append("atıf veya veri etiketi olmaz")
    if checks.XREF_RE.search(text) or checks.PLACE_RE.search(text) or checks.MANUAL_XREF_RE.search(text):
        problems.append("tablo/şekil/denklem anılmaz")
    if _COVER_FRAME_RE.search(text):
        problems.append("selamlama/kapanış yazma (sistem ekler)")
    words = len(text.split())
    if not (COVER_MIN_WORDS <= words <= COVER_MAX_WORDS):
        problems.append(f"{words} kelime; {COVER_MIN_WORDS}-{COVER_MAX_WORDS} olmalı")
    if len([p for p in _re.split(r"\n\s*\n", text) if p.strip()]) < 2:
        problems.append("en az 2 paragraf (boş satırla ayır)")
    body = " ".join(checks.strip_cites(r["text"]) for r in c.execute("SELECT text FROM sections"))
    available = checks.numbers_in(body)
    missing = [n for n in checks._significant_numbers(text, include_single=True)
               if not (checks.number_variants(n) & available)]
    if missing:
        problems.append("makale gövdesinde geçmeyen sayı(lar): " + ", ".join(dict.fromkeys(missing)))
    if problems:
        raise ValueError("Kapak mektubu reddedildi: " + "; ".join(problems))
    with tx(c):
        set_meta(c, "cover_letter", text)
        set_meta(c, "cover_letter_version", str(cur_v + 1))
        set_meta(c, "cover_letter_basis", _body_hash())
        set_meta(c, "cover_letter_journal", s["journal"])
    return f"ok: kapak mektubu v{cur_v + 1} ({words} kelime, {s['journal']})"


# ───────────────────────── Hakeme cevap (responder) ─────────────────────────

def get_decision_letter() -> str:
    """Dergiden gelen karar mektubunun tam metni (kullanıcı 'makale response start' ile yükler)."""
    from . import response
    return response.get_decision_letter(con())


def add_reviewer_comment(reviewer: str, text: str) -> str:
    """Mektuptan bir hakem maddesi ekle. reviewer: 'Editor' ya da 'Reviewer N'. text: mektuptaki ilgili
    cümle(ler) BİREBİR (madde numarası hariç); mektupta bulunmazsa reddedilir. Her istek ayrı madde olmalı."""
    from . import response
    return response.add_reviewer_comment(con(), reviewer, text)


def list_reviewer_comments(status: str | None = None) -> str:
    """Bu turun hakem maddeleri, durumları (open/answered), yanıtları ve bağlı değişiklikler."""
    from . import response
    return response.list_reviewer_comments(con(), status)


def revise_for_comment(comment_id: str, target: str, patches: list[dict], expected_version: int | None = None) -> str:
    """Bir hakem maddesi için makalede YALNIZCA istenen yeri değiştir. target: bölüm kimliği ya da 'abstract'.
    patches=[{"old":"...","new":"..."}]: 'old' metinde tam bir kez geçmeli, en fazla 700 karakter, değişmeyen
    bağlam en fazla 120 karakter. Bir maddenin bir bölümdeki toplam değişikliği bölümün %35'ini aşamaz.
    Hakemin istemediği yerde (üslup, başka paragraflar) değişiklik YAPMA."""
    from . import response
    return response.revise_for_comment(con(), comment_id, target, patches, expected_version)


def respond_to_comment(comment_id: str, response: str, action: str) -> str:
    """Maddeye yanıt yaz. action: revised (metin değişti) | clarified (değişiklik gerekmeden açıklandı) |
    declined (saygıyla ve gerekçeyle uygulanmadı). Yanıt nazik, dikkatli ve somut olmalı; sert/savunmacı ya
    da iddialı ifade, [N-xxxx] etiketi ve yapılmamış değişiklik iddiası reddedilir."""
    from . import response as _r
    return _r.respond_to_comment(con(), comment_id, response, action)


# ───────────────────────── Uygulama ve koşular (engineer rolü) ─────────────────────────
# Kod uygulama/ klasöründe, bulgular bulgular/ klasöründe. bulgular/ klasörüne yalnızca kayıtlı bir koşunun
# ürettiği dosyalar girer (run_script); ajan sayı ya da tabloyu elle yazamaz.

def get_app_status() -> str:
    """Uygulama klasörü: kod dosyaları, kod parmak izi, python ortamı, GOREV.md, son koşu, açık deney istekleri."""
    from . import uygulama
    uygulama.ensure_app_dir(con())
    return uygulama.status(con())


def run_script(script: str, mode: str, args: list[str] | None = None, purpose: str = "",
               timeout_s: int | None = None, task_id: int | None = None) -> str:
    """uygulama/ içindeki betiği (.py/.R/.jl) KAYITLI KOŞU olarak çalıştır. mode (sıra zorunlu, aynı kodla):
    'smoke' (duman testi: birkaç adım, küçük alt küme; TASARIM.md dolu olmalı) → 'pilot' (kısa ama anlamlı koşu;
    hakem bunu inceler) → 'main' (ana eğitim; yalnızca hakem döngüsünden sonra). Betik modu $MAKALE_MODE'dan
    okur (makale_stil.ayar) ve çıktılarını yalnızca $MAKALE_OUT altına yazar. YALNIZCA başarılı ana koşunun
    tablo/şekil/çıktıları bulgular/ klasörüne köken kaydıyla aktarılır. Kod değişirse duman+pilot yeniden gerekir.
    Zaman aşımı: smoke 300 sn (en çok 900), diğerleri 1800 sn. Deney hattının ana eğitimini orkestratör süresiz
    çalıştırır."""
    from . import uygulama
    r = uygulama.run_script(con(), script, args, purpose, timeout_s, task_id, role(), mode=mode)
    return uygulama.format_run(r, con())


def install_requirements() -> str:
    """uygulama/requirements.txt'yi uygulama/.venv sanal ortamına kur (yoksa oluşturur)."""
    from . import uygulama
    return uygulama.install_requirements(con())


def list_runs(n: int = 20) -> str:
    """Kayıtlı uygulama koşuları: kimlik | durum | betik | amaç | kod parmak izi | süre | bulgulara aktarılanlar.
    Bulgu sayısının hangi koşudan geldiğini görmek için."""
    from . import uygulama
    return uygulama.list_runs(con(), max(1, min(int(n), 100)))


def get_run_log(run_id: str, tail_chars: int = 4000) -> str:
    """Koşunun günlüğünün sonu (hata ayıklama için)."""
    row = con().execute("SELECT log, status FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise ValueError(f"Koşu yok: {run_id}")
    p = Path(row["log"]) if row["log"] else None
    text = p.read_text(encoding="utf-8", errors="replace") if p and p.is_file() else (row["log"] or "")
    n = max(500, min(int(tail_chars), 20000))
    return f"[{row['status']}]\n" + text[-n:]


def set_result_caption(file: str, caption: str) -> str:
    """bulgular/ altındaki koşu çıktısına (ör. 'sekiller/ogrenme_egrisi.png', 'tablolar/karsilastirma.csv')
    makale başlığı ver. Başlık yalnızca neyin gösterildiğini söyler (değişkenler, birimler, hata çubuğu ne
    demek, kaç tohum); yorum ya da kodda olmayan bilgi içermez."""
    from . import uygulama
    return uygulama.set_caption(con(), file, caption)


def draw_diagram(description_file: str, caption: str, name: str, task_id: int | None = None) -> str:
    """İSTEĞE BAĞLI: kavramsal yöntem/mimari diyagramını PaperBanana ile üret (yalnızca kullanıcı
    MAKALE_DIAGRAM_BACKEND=paperbanana ile açtıysa). description_file: uygulama/ içinde yöntemi anlatan metin
    dosyası. VERİ GRAFİĞİ için ASLA kullanma: veri grafikleri makale_stil ile koddan çizilir."""
    from . import uygulama
    return uygulama.draw_diagram(con(), description_file, caption, name, task_id, role())


def request_experiment(request: str, ref: str = "") -> str:
    """Yapay zekâ mühendisine yeni deney/analiz isteği aç (ör. hakem 'ek tohum', 'ablation', 'başka metrik'
    istiyorsa). ref: ilgili sorun/madde kimliği (R1-3, E-2, C-4 ...). Bir sonraki 'run experiment' karşılar."""
    if not request.strip():
        raise ValueError("İstek boş olamaz.")
    payload = (f"[{ref}] " if ref else "") + request.strip()
    with tx(con()):
        cur = con().execute("INSERT INTO tasks(role, kind, payload) VALUES('engineer', 'experiment', ?)", (payload,))
    return f"task {cur.lastrowid}"


# ───────────────────────── Ana eğitim öncesi kod incelemesi (mühendis ↔ hakem, en fazla 2 tur) ─────────────────

def get_experiment_status() -> str:
    """Deney hattı: aşama (design/design_review/build/review/fix/main/done), hakem turu, tasarım belgesi durumu, güncel kodla
    duman+pilot, açık kod maddeleri ve sonraki adım."""
    from . import deney
    return deney.status_text(con())


def get_code_review_package() -> str:
    """HAKEM: incelenecek paket. Tasarım incelemesinde (kodlamadan önce) brief, GOREV.md, TASARIM.md ve atıf yapılan
    notlar; kod incelemesinde brief, GOREV.md, TASARIM.md (literatürdeki boşluk → yöntem),
    kod dosyaları listesi, duman testi, PİLOT koşunun günlüğü ve tabloları/şekil verileri; 2. turda önceki
    maddelerin, mühendisin yanıtlarının ve kod farkının da eklenmiş hâli."""
    from . import deney
    return deney.review_package(con(), role())


def read_app_file(path: str, start_line: int = 1, n_lines: int = 300) -> str:
    """Uygulama kod dosyasını satır numaralı oku (get_code_review_package'daki listeden)."""
    from . import deney
    return deney.read_app_file(con(), path, start_line, n_lines)


def submit_code_review(report_json: str) -> str:
    """HAKEM: ana eğitim öncesi kod + pilot incelemesini gönder. JSON:
    {"verdict":"ana_egitime_gec|duzeltme_gerekli","summary":"...",   (tasarım incelemesinde: kodlamaya_gec|duzeltme_gerekli)
     "sufficiency":{"tablolar":"yeterli|eksik","sekiller":"yeterli|eksik","eksikler":["..."]},
     "issues":[{"severity":"major|minor","kind":"kod|yontem|veri|istatistik|tekrarlanabilirlik|yeterlilik",
                "file":"egit.py","text":"...","suggestion":"..."}]}
    sufficiency: planlanan tablo ve şekiller (pilot çıktıları) makalenin iddiasını desteklemeye YETERLİ mi?
    Eksikse neyin eksik olduğunu kind='yeterlilik' maddesiyle yaz (ör. baseline, ablation, tohum sayısı, test).
    Major madde varken 'ana_egitime_gec' denemez. Tur başına bir kez."""
    from . import deney
    return deney.submit_code_review(con(), role(), report_json)


def get_code_issues(status: str | None = "open") -> str:
    """MÜHENDİS: bu turun incelemesi (build aşamasında tasarım incelemesi, fix aşamasında kod turu): hakem kararları, yeterlilik değerlendirmesi ve maddeler (KR1-n, KR2-n)."""
    from . import deney
    return deney.list_code_issues(con(), status)


def respond_code_issue(issue_id: str, response: str, action: str) -> str:
    """MÜHENDİS: kod maddesine yanıt. action: fixed (kodda düzeltildi: hangi dosyada ne değişti) | declined
    (uygulanmadı: en az 20 kelimelik kanıta dayalı gerekçe). Düzeltmeden sonra duman + pilot yeniden çalıştırılır."""
    from . import deney
    return deney.respond_code_issue(con(), issue_id, response, action)
