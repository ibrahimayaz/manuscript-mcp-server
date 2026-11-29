"""Word / LaTeX / PDF çıktısı: Pandoc + citeproc + CSL.

  out/manuscript.pandoc.md  etiketleri Pandoc atıflarına çevrilmiş kaynak
  out/references.bib        sadece atıf yapılan, veritabanındaki kaynaklar (kapalı dünya)
  out/manuscript.docx       data/templates/reference.docx varsa dergi şablonuyla
  out/manuscript.tex        data/templates/template.tex varsa dergi şablonuyla
  out/manuscript.pdf        xelatex (Türkçe karakterler sorunsuz)

CSL dosyaları ilk kullanımda resmi CSL deposundan indirilip data/csl/ altında saklanır.
Dergiye özel stil için: makale style <dosya.csl>
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import httpx

from . import citation, xref
from .checks import NEEDS_SOURCE, cited_ids
from .db import get_meta

CSL_URL = "https://raw.githubusercontent.com/citation-style-language/styles/master/{name}.csl"
FORMATS = ("docx", "latex", "pdf")


def _data_dir(con: sqlite3.Connection) -> Path:
    row = con.execute("PRAGMA database_list").fetchone()
    return Path(row["file"]).parent if row and row["file"] else Path("data")


def ensure_csl(con: sqlite3.Connection) -> tuple[Path | None, str]:
    p = citation.profile(con)
    if p is None:
        return None, "atıf stili seçilmemiş: Pandoc varsayılanı (Chicago yazar-tarih) kullanıldı"
    if p["csl"].endswith(".csl"):  # özel dosya
        path = Path(p["csl"])
        return (path, "") if path.is_file() else (None, f"CSL dosyası bulunamadı: {path}")
    path = _data_dir(con) / "csl" / f"{p['csl']}.csl"
    if path.is_file():
        return path, ""
    try:
        r = httpx.get(CSL_URL.format(name=p["csl"]), timeout=30, follow_redirects=True)
        r.raise_for_status()
        if "<style" not in r.text[:2000]:
            raise ValueError("geçersiz CSL")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(r.text, encoding="utf-8")
        return path, ""
    except Exception as e:
        return None, f"CSL indirilemedi ({e}); Pandoc varsayılan stili kullanıldı"


def build_sources(con: sqlite3.Connection, fig_path=None, *, kw_in_abstract: bool = True, author_block: str = "",
                  declarations: str = "", link_citations: bool = True, section_texts: dict[str, str] | None = None,
                  abstract: str | None = None) -> tuple[str, str, list[str]]:
    """(pandoc_markdown, bibtex, uyarılar). fig_path: şekil yolunu çıktı klasörüne göre çeviren işlev.
    kw_in_abstract: anahtar kelimeleri özetin altına görünür paragraf olarak ekle (Word); LaTeX şablonları
    kendi \\keywords alanını kullanır. author_block: başlığın altına (gövdeden önce) eklenen yazar bloğu.
    declarations: kaynakçadan ÖNCE eklenen beyanlar (finansman, çıkar çatışması ...)."""
    warnings: list[str] = []
    L = citation.lang(con)
    secs = [dict(r) for r in con.execute("SELECT * FROM sections ORDER BY ord")]
    for r in secs:  # vurgulu revizyon gibi geçici metinler (veritabanı değişmez)
        if section_texts and r["id"] in section_texts:
            r["text"] = section_texts[r["id"]]
    abstract_text = get_meta(con, "abstract") if abstract is None else abstract
    note_src = {r["id"]: r["source_id"] for r in con.execute("SELECT id, source_id FROM notes")}
    used = {note_src[n] for s in secs for n in cited_ids(s["text"]) if n in note_src}
    sources = [r for r in con.execute("SELECT * FROM sources ORDER BY id") if r["id"] in used]
    keys = citation.bib_keys(list(con.execute("SELECT * FROM sources ORDER BY id")))

    meta = {"title": get_meta(con, "title", "Untitled"), "lang": L["pandoc"],
            "reference-section-title": L["refs"], "link-citations": link_citations}
    if declarations:  # beyanlar kaynakçadan önce: kaynakça yeri #refs ile sabitlenir
        meta.pop("reference-section-title")
    if abstract_text:
        kw = json.loads(get_meta(con, "abstract_keywords", "[]"))
        # Anahtar kelimeler dergilerde özetin altında GÖRÜNÜR olmalı; Pandoc 'keywords'ü yalnızca dosya
        # özelliklerine yazar, bu yüzden özetin sonuna ayrı paragraf olarak da eklenir.
        meta["abstract"] = abstract_text + (f"\n\n**{L['keywords']}:** {', '.join(kw)}"
                                                         if kw_in_abstract else "")
        meta["abstract-title"] = L["abstract"]
        meta["keywords"] = kw
        from . import tools as _tools
        if _tools.abstract_status() != "güncel":
            warnings.append("Özet ESKİMİŞ: özet yazıldıktan sonra bölümler değişti (run abstract)")
    else:
        warnings.append("Özet yok: içerik kesinleşince 'run abstract' ile yazdırın")
    lines = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items()] + ["---", ""]
    if author_block:
        lines += [author_block.strip(), ""]
    nums = xref.numbering([(s["id"], s["text"]) for s in secs], xref.objects(con))
    errs = [f for f in xref.analyze(con) if f.severity == "error"]
    if errs:
        warnings.append(f"Şekil/tablo/denklem kontrolünde {len(errs)} hata: "
                        + "; ".join(f"{e.label} {e.kind}" for e in errs[:5]))
    for s in secs:
        depth = s["id"].count(".") + 1
        lines.append(f"{'#' * depth} {s['title']}")
        lines.append("")
        if s["text"].strip():
            if NEEDS_SOURCE in s["text"]:
                warnings.append(f"Bölüm {s['id']}: {s['text'].count(NEEDS_SOURCE)} adet {NEEDS_SOURCE} işareti var")
            body = citation.to_pandoc(con, s["text"].strip(), keys, warnings)
            lines.append(xref.render(con, body, nums, L, warnings, fig_path))
        else:
            warnings.append(f"Bölüm {s['id']} boş")
        lines.append("")
    if declarations:
        lines += [declarations.strip(), "", f"# {L['refs']} {{.unnumbered}}", "", "::: {#refs}", ":::", ""]
    p = citation.profile(con)
    if p and p["max_refs"] and len(sources) > p["max_refs"]:
        warnings.append(f"{p['name']} kaynak sınırı aşıldı: {len(sources)}/{p['max_refs']}")
    return "\n".join(lines), citation.bibtex(sources, keys), warnings


def export(con: sqlite3.Connection, formats: list[str], out_dir: str | Path = "out") -> list[str]:
    pandoc = shutil.which("pandoc")
    if not pandoc:
        raise SystemExit("Pandoc bulunamadı: https://pandoc.org/installing.html")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    def fig_path(src: str) -> str:  # şekilleri çıktı klasörüne kopyala: göreli ve boşluksuz yol (LaTeX için)
        p = Path(src)
        if p.is_file():
            dest = out / "figures" / p.name
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(p, dest)
        return f"figures/{p.name}"

    md, bib, warnings = build_sources(con, fig_path)
    md_path, bib_path = out / "manuscript.pandoc.md", out / "references.bib"
    md_path.write_text(md, encoding="utf-8")
    bib_path.write_text(bib, encoding="utf-8")
    csl, msg = ensure_csl(con)
    if msg:
        warnings.append(msg)
    tpl = _data_dir(con) / "templates"
    # Pandoc çıktı klasöründe çalışır: şekil yolları göreli kalır
    base = [pandoc, md_path.name, "--citeproc", "--bibliography", bib_path.name]
    if csl:
        base += ["--csl", str(Path(csl).resolve())]
    report = [f"uyarı: {w}" for w in warnings]
    for fmt in formats:
        if fmt == "docx":
            target, extra = out / "manuscript.docx", []
            if (tpl / "reference.docx").is_file():
                extra = ["--reference-doc", str((tpl / "reference.docx").resolve())]
        elif fmt == "latex":
            target, extra = out / "manuscript.tex", ["-s"]
            if (tpl / "template.tex").is_file():
                extra += ["--template", str((tpl / "template.tex").resolve())]
        elif fmt == "pdf":
            target, extra = out / "manuscript.pdf", ["--pdf-engine=xelatex"]
            if (tpl / "template.tex").is_file():
                extra += ["--template", str((tpl / "template.tex").resolve())]
        else:
            raise ValueError(f"Bilinmeyen biçim: {fmt}")
        r = subprocess.run(base + extra + ["-o", target.name], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=out)
        if r.returncode == 0:
            report.append(f"{fmt}: {target}")
            for line in r.stderr.splitlines():
                if "citeproc" in line.lower() or "not found" in line.lower():
                    report.append(f"  pandoc: {line.strip()}")
        else:
            report.append(f"{fmt}: HATA\n  " + "\n  ".join(r.stderr.strip().splitlines()[-8:]))
    if "latex" in formats and shutil.which("chktex") and (out / "manuscript.tex").is_file():
        r = subprocess.run(["chktex", "-q", "-n1", "-n8", str(out / "manuscript.tex")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        n = sum(1 for line in r.stdout.splitlines() if line.startswith("Warning"))
        report.append(f"chktex: {n} uyarı" + (" (chktex -q out/manuscript.tex ile ayrıntı)" if n else ""))
    return report
