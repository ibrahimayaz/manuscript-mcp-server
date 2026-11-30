"""Bölümleri birleştirip makale önizlemesini ve kaynakçayı KOD ile üretir.

Kaynakça modelin yazdığı metinden değil, atıf yapılan not kimliklerinden
oluşturulur: uydurma kaynak bu yüzden teknik olarak imkânsızdır.
Önizleme seçili atıf stiline ve makale diline benzer; son biçimi (Word/LaTeX/PDF)
export.py Pandoc + CSL ile üretir.
"""

from __future__ import annotations

import difflib
import sqlite3

from . import citation, xref
from .db import get_meta, tx


def format_reference(s: sqlite3.Row, L: dict, n: int | None = None) -> str:
    parts = [f"[{n}]"] if n is not None else []
    parts.append(s["authors"] or "Anon.")
    parts.append(f"({s['year']})." if s["year"] else f"({L['nd']}).")
    parts.append(f"{s['title']}.")
    if s["venue"]:
        parts.append(f"*{s['venue']}*.")
    if s["doi"]:
        parts.append(f"https://doi.org/{s['doi']}")
    return " ".join(parts)


def build(con: sqlite3.Connection) -> tuple[str, list[str]]:
    """(makale_metni, uyarılar) döndürür."""
    order: dict[str, int] = {}  # source_id -> numara (ilk geçiş sırası)
    warnings: list[str] = []
    p, L = citation.profile(con), citation.lang(con)
    warnings += [f"Ayar seçilmemiş: {m}" for m in citation.missing_settings(con)]

    out = [f"# {get_meta(con, 'title', 'Untitled')}", ""]
    abstract = get_meta(con, "abstract")
    if abstract:
        import json as _json
        kw = _json.loads(get_meta(con, "abstract_keywords", "[]"))
        out += [f"**{L['abstract']}.** {abstract}", "", f"**{L['keywords']}:** {', '.join(kw)}", ""]
    secs = con.execute("SELECT * FROM sections ORDER BY ord").fetchall()
    nums = xref.numbering([(s["id"], s["text"]) for s in secs], xref.objects(con))
    n_err = sum(1 for f in xref.analyze(con) if f.severity == "error")
    if n_err:
        warnings.append(f"Şekil/tablo/denklem kontrolünde {n_err} hata (check_xrefs)")
    for sec in secs:
        depth = sec["id"].count(".") + 2
        out.append(f"{'#' * depth} {sec['id']} {sec['title']}")
        out.append("")
        if sec["text"].strip():
            body = citation.render_preview(con, sec["text"].strip(), order, warnings)
            out.append(xref.render(con, body, nums, L, warnings))
        else:
            warnings.append(f"Bölüm {sec['id']} boş.")
            out.append("_[empty section]_")
        out.append("")

    if order:
        out += [f"## {L['refs']}", ""]
        rows = {r["id"]: r for r in con.execute("SELECT * FROM sources")}
        if p is None or p["family"] == "numeric":
            for sid, n in sorted(order.items(), key=lambda kv: kv[1]):
                out.append(format_reference(rows[sid], L, n))
        else:  # yazar-tarih / yazar-sayfa: alfabetik
            for sid in sorted(order, key=lambda s: ((rows[s]["authors"] or "").casefold(), rows[s]["year"] or 0)):
                out.append(format_reference(rows[sid], L))
        out.append("")
        lim = citation.max_refs(con)
        if lim and len(order) > lim:
            warnings.append(f"Kaynak sınırı aşıldı: {len(order)}/{lim} kaynağa atıf var")
    return "\n".join(out), warnings


def snapshot(con: sqlite3.Connection) -> tuple[int, str, list[str]]:
    text, warnings = build(con)
    with tx(con):
        row = con.execute("SELECT COALESCE(MAX(version),0)+1 AS v FROM manuscripts").fetchone()
        v = row["v"]
        con.execute("INSERT INTO manuscripts(version, text) VALUES(?,?)", (v, text))
    return v, text, warnings


def diff(con: sqlite3.Connection, v_from: int, v_to: int | None = None) -> str:
    if v_to is None:
        v_to = con.execute("SELECT MAX(version) AS v FROM manuscripts").fetchone()["v"]
    a = con.execute("SELECT text FROM manuscripts WHERE version=?", (v_from,)).fetchone()
    b = con.execute("SELECT text FROM manuscripts WHERE version=?", (v_to,)).fetchone()
    if not a or not b:
        raise ValueError("Sürüm bulunamadı.")
    lines = difflib.unified_diff(
        a["text"].splitlines(), b["text"].splitlines(), f"v{v_from}", f"v{v_to}", n=1, lineterm=""
    )
    return "\n".join(lines) or "(fark yok)"
