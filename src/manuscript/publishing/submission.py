"""Journal submission package: manuscript in the publisher's template + title page + cover letter.

    manuscript export                     → asks for the target journal and "anonymous?", then:
    export/<publisher>/manuscript.tex/.pdf/.docx   with the publisher's LaTeX class (e.g. export/mdpi)
    export/<publisher>/title_page.docx/.pdf        authors, affiliations, corresponding author, declarations
    export/<publisher>/cover_letter.docx/.pdf      letter to the editor ('run cover' has an agent write it)
    export/<publisher>/highlights.docx/.pdf        highlights (at most 5 items; written by 'run abstract')
    export/<publisher>/PREPARATION.md              missing class files, warnings, upload list

Author information comes from authors.json in the project root (see authors.py). In an anonymous (double-blind)
submission the manuscript files contain no author names, affiliations, acknowledgements or contribution
statement; these appear only on the title page.

Publisher classes (sn-jnl.cls, Definitions/mdpi.cls, sagej.cls, wlscirep.cls) are not bundled for licensing
reasons: unpack the official template into data/templates/<publisher>/ and the export copies it. elsarticle
ships with TeX distributions. Without the class the .tex is still produced, the PDF is skipped and
PREPARATION.md says why.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from manuscript.profiles.citation import CitationStyle, current_style
from manuscript.profiles.language import Language
from manuscript.publishing import export, pandoc
from manuscript.publishing.authors import DECLARATION_KEYS, IDENTIFYING_DECLARATIONS, AuthorInfo, AuthorRegistry
from manuscript.publishing.choices import SubmissionChoices, anonymity_label
from manuscript.publishing.documents import SubmissionDocuments, author_block_markdown, declarations_markdown
from manuscript.publishing.latex_templates import LatexTemplateBuilder
from manuscript.publishing.publishers import PUBLISHERS, Publisher, mdpi_key
from manuscript.storage.database import Database

PREPARATION_FILE = "PREPARATION.md"


def manuscript_declarations(info: AuthorInfo, lang_key: str, anonymous: bool) -> str:
    """Declarations printed in the manuscript itself: identifying ones are left out when anonymous."""
    keys = tuple(k for k in DECLARATION_KEYS if not anonymous or k not in IDENTIFYING_DECLARATIONS)
    return declarations_markdown(info.declarations or {}, lang_key, keys)


def figure_copier(out: Path):
    """fig_path for build_sources: copies figures into out/figures/ (relative, space-free paths for LaTeX)."""
    def fig_path(src: str) -> str:
        p = Path(src)
        if p.is_file():
            (out / "figures").mkdir(exist_ok=True)
            shutil.copyfile(p, out / "figures" / p.name)
        return f"figures/{p.name}"
    return fig_path


class SubmissionPackage:
    """Exports a complete submission package for one publisher into export/<publisher>/[subdir]."""

    def __init__(self, db: Database):
        self.db = db

    def export(self, formats: list[str], out_root: str | Path, journal: str, publisher: str, anonymous: bool,
               subdir: str = "") -> list[str]:
        db = self.db
        out = Path(out_root) / publisher / subdir if subdir else Path(out_root) / publisher
        out.mkdir(parents=True, exist_ok=True)
        pdc = pandoc.Pandoc(out)
        SubmissionChoices.save(db, journal, publisher, anonymous)
        info = AuthorRegistry(db).load()
        pub = PUBLISHERS[publisher]
        docs = SubmissionDocuments(db)
        lang_key = docs.lang_key
        self._copy_publisher_files(publisher, out)
        fig_path = figure_copier(out)

        warnings: list[str] = []
        files: list[str] = []
        notes: list[str] = []
        decl = manuscript_declarations(info, lang_key, anonymous)
        if anonymous:
            warnings += docs.anonymity_warnings(info)
            if any(info.declaration(k) for k in IDENTIFYING_DECLARATIONS):
                notes.append("Anonymous manuscript: acknowledgements, funding and author contributions appear only "
                             "on the title page.")
        style = current_style(db)
        family = style.family
        warnings += self._style_warnings(pub, style, family, journal)

        csl, msg = export.ensure_csl(db)
        if msg:
            warnings.append(msg)
        cite = pandoc.citeproc_args(csl)

        # Word: title + (unless anonymous) author block + abstract + body + declarations + references
        md, bib, w = export.build_sources(db, fig_path, declarations=decl,
                                          author_block="" if anonymous else author_block_markdown(info, lang_key))
        warnings += w
        (out / "references.bib").write_text(bib, encoding="utf-8")
        (out / "manuscript.pandoc.md").write_text(md, encoding="utf-8")
        if "docx" in formats:
            ref = pandoc.reference_docx(db, publisher)
            r = pdc.convert("manuscript.pandoc.md", "manuscript.docx",
                            cite + (["--reference-doc", str(ref.resolve())] if ref else []))
            files.append("manuscript.docx" if r.returncode == 0 else f"manuscript.docx: ERROR {r.stderr.strip()[-300:]}")

        if "latex" in formats or "pdf" in formats:
            self._latex(pdc, pub, None if anonymous else info, journal, docs.lang, family, decl, fig_path, cite,
                        formats, files, notes)

        warnings += docs.highlights_warnings(pub)
        documents = [("title_page", docs.title_page(info)),
                     ("cover_letter", docs.cover_letter(info, journal, anonymous, warnings))]
        highlights = docs.highlights()
        if highlights:
            documents.append(("highlights", highlights))
        for name, text in documents:
            (out / f"{name}.md").write_text(text, encoding="utf-8")
            files += pdc.convert_documents(f"{name}.md", name, formats)

        head = f"Target journal: {journal} | template: {pub.name} | {anonymity_label(anonymous)} → {out}"
        upload = (["manuscript (anonymous): manuscript.pdf / .docx / .tex + figures/", "title_page (as a separate file)",
                   "cover_letter"] if anonymous else ["manuscript.pdf / .docx / .tex + figures/", "cover_letter",
                                                      "title_page (if the journal asks for it)"])
        if highlights:
            upload.append("highlights (separate file; if the journal asks for it)")
        warnings = list(dict.fromkeys(warnings))
        report = ["# Submission package", "", head, "", "## Files", *[f"- {f}" for f in files], "",
                  "## To upload", *[f"- {u}" for u in upload]]
        if notes:
            report += ["", "## Notes", *[f"- {n}" for n in notes]]
        if warnings:
            report += ["", "## Warnings", *[f"- {w}" for w in warnings]]
        (out / PREPARATION_FILE).write_text("\n".join(report) + "\n", encoding="utf-8")
        return [head, *[f"  {f}" for f in files], *[f"note: {n}" for n in notes],
                *[f"warning: {w}" for w in warnings], f"Details: {out / PREPARATION_FILE}"]

    def _copy_publisher_files(self, publisher: str, out: Path) -> None:
        """The publisher's official files (cls, bst, Definitions/ ...) from data/templates/<publisher>/."""
        tpl_dir = pandoc.template_dir(self.db) / publisher
        if not tpl_dir.is_dir():
            return
        for f in tpl_dir.rglob("*"):
            if f.is_file() and f.name != "reference.docx":
                dest = out / f.relative_to(tpl_dir)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, dest)

    def _style_warnings(self, pub: Publisher, style: CitationStyle, family: str, journal: str) -> list[str]:
        out = []
        if pub.csl and style.csl != pub.csl:
            out.append(f"{pub.name} usually requires the '{pub.csl}' citation style; selected style: "
                       f"{style.name} (manuscript style {pub.csl})")
        if pub.numeric and family != "numeric":
            out.append(f"{pub.name} requires numbered citations; selected style is {family} "
                       "(e.g. manuscript style ieee)")
        if pub.abstract_max and len(self.db.get_meta("abstract").split()) > pub.abstract_max:
            out.append(f"{pub.name}: the abstract must not exceed {pub.abstract_max} words")
        if pub.key == "mdpi" and not mdpi_key(journal)[1]:
            out.append(f"MDPI journal key not in the list, '{mdpi_key(journal)[0]}' was used; "
                       "compare it with the key in Definitions/mdpi.cls")
        return out

    def _latex(self, pdc: pandoc.Pandoc, pub: Publisher, info: AuthorInfo | None, journal: str, lang: Language,
               family: str, decl: str, fig_path, cite: list[str], formats: list[str], files: list[str],
               notes: list[str]) -> None:
        """LaTeX/PDF with the publisher's class."""
        out = pdc.out
        md_tex = export.build_sources(self.db, fig_path, keywords_in_abstract=False, declarations=decl,
                                      link_citations=False).markdown
        (out / "manuscript.latex.md").write_text(md_tex, encoding="utf-8")
        tpl = out / f"{pub.key}.pandoc-template.latex"
        tpl.write_text(LatexTemplateBuilder(pdc).build(pub.key, info, journal, lang, family), encoding="utf-8")
        r = pdc.convert("manuscript.latex.md", "manuscript.tex",
                        [*cite, "-s", "--template", tpl.name, "-V", "indent=true"])
        if r.returncode != 0:
            files.append(f"manuscript.tex: ERROR {r.stderr.strip()[-400:]}")
            return
        tex_path = out / "manuscript.tex"
        # Avoid clashing with the classes' natbib: reference entries become plain list items (citations are text)
        tex_path.write_text(re.sub(r"\\bibitem\[\\citeproctext\]\{[^}]*\}", r"\\item[]",
                                   tex_path.read_text(encoding="utf-8")), encoding="utf-8")
        files.append("manuscript.tex")
        if "pdf" not in formats:
            return
        if pandoc.class_available(out, pub.cls):
            ok, err = pandoc.compile_latex(pub.engine, "manuscript.tex", out)
            files.append("manuscript.pdf" if ok else f"manuscript.pdf: ERROR {err}")
        else:
            files.append(f"manuscript.pdf: SKIPPED ({pub.cls} missing)")
            notes.append(f"Class file missing: {pub.cls}. {pub.download_hint} → unpack the files into "
                         f"data/templates/{pub.key}/ and run the export again.")
