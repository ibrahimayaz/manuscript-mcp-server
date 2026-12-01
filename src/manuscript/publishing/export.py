"""Pandoc source of the manuscript: Markdown with Pandoc citations + a closed-world BibTeX file.

  manuscript.pandoc.md   tags turned into Pandoc citations, cross-references numbered
  references.bib         only the cited sources stored in the database

CSL files are downloaded from the official CSL repository on first use and kept in data/csl/.
For a journal-specific style: manuscript style <file.csl>
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, NamedTuple

import httpx

from manuscript.profiles.citation import current_style, max_refs
from manuscript.profiles.citation_rendering import bib_keys, bibtex, to_pandoc
from manuscript.profiles.language import current_language
from manuscript.publishing.freshness import Freshness, abstract_status
from manuscript.quality import xref
from manuscript.results import data_dir
from manuscript.quality.checks import NEEDS_SOURCE, cited_ids
from manuscript.storage.database import Database

CSL_URL = "https://raw.githubusercontent.com/citation-style-language/styles/master/{name}.csl"
FORMATS = ("docx", "latex", "pdf")


class PandocSource(NamedTuple):
    markdown: str
    bibtex: str
    warnings: list[str]


def ensure_csl(db: Database) -> tuple[Path | None, str]:
    """(CSL file or None, warning). Downloads the selected style once into data/csl/."""
    csl = current_style(db).csl
    if csl.endswith(".csl"):  # custom file
        path = Path(csl)
        return (path, "") if path.is_file() else (None, f"CSL file not found: {path}")
    path = data_dir(db) / "csl" / f"{csl}.csl"
    if path.is_file():
        return path, ""
    try:
        r = httpx.get(CSL_URL.format(name=csl), timeout=30, follow_redirects=True)
        r.raise_for_status()
        if "<style" not in r.text[:2000]:
            raise ValueError("invalid CSL")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(r.text, encoding="utf-8")
        return path, ""
    except Exception as e:
        return None, f"could not download the CSL ({e}); Pandoc's default style was used"


def build_sources(db: Database, fig_path: Callable[[str], str] | None = None, *, keywords_in_abstract: bool = True,
                  author_block: str = "", declarations: str = "", link_citations: bool = True,
                  section_texts: dict[str, str] | None = None, abstract: str | None = None) -> PandocSource:
    """fig_path maps a figure file to its path relative to the output folder.
    keywords_in_abstract: append the keywords as a visible paragraph under the abstract (Word); LaTeX templates
    use their own keywords macro. author_block: inserted under the title, before the body.
    declarations: inserted BEFORE the references (funding, conflicts of interest ...).
    section_texts / abstract: temporary texts replacing the stored ones (e.g. highlighted revision)."""
    warnings: list[str] = []
    L = current_language(db)
    secs = [dict(r) for r in db.execute("SELECT * FROM sections ORDER BY ord")]
    for r in secs:
        if section_texts and r["id"] in section_texts:
            r["text"] = section_texts[r["id"]]
    abstract_text = db.get_meta("abstract") if abstract is None else abstract
    note_src = {r["id"]: r["source_id"] for r in db.execute("SELECT id, source_id FROM notes")}
    used = {note_src[n] for s in secs for n in cited_ids(s["text"]) if n in note_src}
    all_sources = list(db.execute("SELECT * FROM sources ORDER BY id"))
    sources = [r for r in all_sources if r["id"] in used]
    keys = bib_keys(all_sources)

    meta = {"title": db.get_meta("title", "Untitled"), "lang": L.pandoc,
            "reference-section-title": L.references, "link-citations": link_citations}
    if declarations:  # declarations precede the references: their place is fixed with #refs
        meta.pop("reference-section-title")
    if abstract_text:
        kw = json.loads(db.get_meta("abstract_keywords", "[]"))
        # Journals show the keywords under the abstract; Pandoc writes 'keywords' only to the file properties,
        # so they are also appended to the abstract as a paragraph.
        meta["abstract"] = abstract_text + (f"\n\n**{L.keywords}:** {', '.join(kw)}"
                                            if keywords_in_abstract else "")
        meta["abstract-title"] = L.abstract
        meta["keywords"] = kw
        if abstract_status(db) != Freshness.CURRENT:
            warnings.append("Abstract is STALE: the sections changed after it was written (run abstract)")
    else:
        warnings.append("No abstract: have it written with 'run abstract' once the content is final")
    lines = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items()] + ["---", ""]
    if author_block:
        lines += [author_block.strip(), ""]
    nums = xref.numbering([(s["id"], s["text"]) for s in secs], xref.objects(db))
    errs = [f for f in xref.analyze(db) if f.severity == "error"]
    if errs:
        warnings.append(f"Figure/table/equation check found {len(errs)} error(s): "
                        + "; ".join(f"{e.label} {e.kind}" for e in errs[:5]))
    for s in secs:
        lines += [f"{'#' * (s['id'].count('.') + 1)} {s['title']}", ""]
        if s["text"].strip():
            if NEEDS_SOURCE in s["text"]:
                warnings.append(f"Section {s['id']}: {s['text'].count(NEEDS_SOURCE)} {NEEDS_SOURCE} marker(s)")
            body = to_pandoc(db, s["text"].strip(), keys, warnings)
            lines.append(xref.render(db, body, nums, L, warnings, fig_path))
        else:
            warnings.append(f"Section {s['id']} is empty")
        lines.append("")
    if declarations:
        lines += [declarations.strip(), "", f"# {L.references} {{.unnumbered}}", "", "::: {#refs}", ":::", ""]
    lim = max_refs(db)
    if lim and len(sources) > lim:
        warnings.append(f"Reference limit exceeded: {len(sources)}/{lim} sources cited")
    return PandocSource("\n".join(lines), bibtex(sources, keys), warnings)
