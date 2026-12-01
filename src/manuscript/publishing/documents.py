"""Markdown documents of a submission package: title page, cover letter, highlights, author block, declarations."""

from __future__ import annotations

import datetime as _dt
import json
import re
from typing import Iterable, Mapping

from manuscript.profiles.article_types import current_type
from manuscript.profiles.language import current_language
from manuscript.publishing.authors import DECLARATION_KEYS, AuthorInfo
from manuscript.publishing.freshness import Freshness, cover_letter_status, highlights_status
from manuscript.publishing.language_data import (AI_STATEMENT, ARTICLE_TYPE_NAMES, COVER_LETTER_TEXT, MONTH_NAMES,
                                                 SELF_REFERENCE_RE, SUBMISSION_LABELS, for_lang)
from manuscript.publishing.publishers import Publisher
from manuscript.storage.database import Database


def yaml_header(**kv) -> str:
    return "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in kv.items()) + "---\n\n"


def declarations_markdown(declarations: Mapping[str, str], lang_key: str,
                          keys: Iterable[str] = DECLARATION_KEYS, level: int = 1) -> str:
    """Non-empty declarations, always followed by the fixed declaration of AI use (it cannot be overridden)."""
    lab = for_lang(SUBMISSION_LABELS, lang_key)
    out = []
    for k in keys:
        v = (declarations.get(k) or "").strip()
        if v:
            out.append(f"{'#' * level} {lab[k]} {{.unnumbered}}\n\n{v}\n")
    out.append(f"{'#' * level} {lab['ai_use']} {{.unnumbered}}\n\n{for_lang(AI_STATEMENT, lang_key)}\n")
    return "\n".join(out)


def author_block_markdown(info: AuthorInfo, lang_key: str) -> str:
    lab = for_lang(SUBMISSION_LABELS, lang_key)
    names = []
    for a in info.authors:
        sup = a.affiliation_marks + (",\\*" if a.corresponding else "")
        orcid = f" (ORCID: {a.orcid})" if a.orcid else ""
        names.append(f"{a.name}^{sup}^{orcid}")
    lines = [", ".join(names), ""]
    lines += [f"^{i}^ {x}  " for i, x in enumerate(info.affiliations, 1)]
    c = info.corresponding
    lines += ["", f"\\* {lab['corresponding']}: {c.name}, <{c.email}>"]
    return "\n".join(lines)


def _date(lang_key: str) -> str:
    d = _dt.date.today()
    if lang_key in MONTH_NAMES:
        return f"{d.day} {MONTH_NAMES[lang_key][d.month - 1]} {d.year}"
    return d.strftime("%d %B %Y").lstrip("0")


class SubmissionDocuments:
    """Builds the package's stand-alone documents in the manuscript language."""

    def __init__(self, db: Database):
        self.db = db
        self.lang = current_language(db)
        self.lang_key = self.lang.code
        self.labels = for_lang(SUBMISSION_LABELS, self.lang_key)

    def title_page(self, info: AuthorInfo) -> str:
        db, lab = self.db, self.labels
        kw = json.loads(db.get_meta("abstract_keywords", "[]"))
        body_words = sum(len(r["text"].split()) for r in db.execute("SELECT text FROM sections"))
        abs_words = len(db.get_meta("abstract").split())
        objs = {r["kind"]: r["n"] for r in db.execute("SELECT kind, COUNT(*) AS n FROM objects GROUP BY kind")}
        md = yaml_header(title=db.get_meta("title"), lang=self.lang.pandoc, subtitle=lab["title_page"])
        md += f"**{lab['authors']}**\n\n" + author_block_markdown(info, self.lang_key) + "\n\n"
        if info.running_title:
            md += f"**{lab['running_title']}:** {info.running_title}\n\n"
        if kw:
            md += f"**{self.lang.keywords}:** {', '.join(kw)}\n\n"
        md += (f"**{lab['word_count']}:** {body_words} ({lab['main_text']}), {abs_words} ({lab['abstract']})  \n"
               f"**{lab['objects']}:** {objs.get('tbl', 0)} / {objs.get('fig', 0)}\n\n")
        decl = declarations_markdown(info.declarations or {}, self.lang_key, level=2)
        return md + f"# {lab['declarations']} {{.unnumbered}}\n\n{decl}\n"

    def highlights(self) -> str | None:
        """Highlights as a separate file (journals ask for a separate upload); None when there are none."""
        items = json.loads(self.db.get_meta("highlights", "[]"))
        if not items:
            return None
        return yaml_header(title=self.labels["highlights"], lang=self.lang.pandoc) + "".join(f"- {h}\n" for h in items)

    def highlights_warnings(self, pub: Publisher) -> list[str]:
        status = highlights_status(self.db)
        if status == Freshness.MISSING:
            return ["No highlights: have them written with 'run abstract' (at most 5 items)"]
        out = [] if status == Freshness.CURRENT else \
            ["Highlights are STALE: the sections changed, rewrite them with 'run abstract'"]
        if pub.highlights_chars:
            lim = pub.highlights_chars
            too_long = [i for i, h in enumerate(json.loads(self.db.get_meta("highlights", "[]")), 1) if len(h) > lim]
            if too_long:
                out.append(f"{pub.name}: highlights must be at most {lim} characters (including spaces); "
                           f"items over the limit: {too_long} (lower the limit with manuscript highlights --words N)")
        return out

    def _article_type_name(self, lang_key: str) -> str:
        t = current_type(self.db)
        if t is None:
            return "manuscript" if lang_key != "tr" else ""
        return for_lang(ARTICLE_TYPE_NAMES, lang_key).get(t.key, t.name.lower())

    def cover_letter(self, info: AuthorInfo, journal: str, anonymous: bool, warnings: list[str]) -> str:
        db = self.db
        lk = self.lang_key if self.lang_key in COVER_LETTER_TEXT else "en"
        T = COVER_LETTER_TEXT[lk]
        status = cover_letter_status(db)
        if status == Freshness.CURRENT:
            body = db.get_meta("cover_letter")
        else:
            warnings.append("Cover letter " + ("not written by the agent" if status == Freshness.MISSING else
                                               "is STALE (the sections or the target journal changed)")
                            + ": template text used. For a stronger letter: manuscript run cover --go")
            body = T["submit"].format(type=self._article_type_name(lk), title=db.get_meta("title"), journal=journal)
            if db.get_meta("abstract"):
                body += "\n\n" + T["summary"].format(abstract=db.get_meta("abstract"))
        c = info.corresponding
        statements = T["standard"].format(journal=journal)
        if info.declaration("conflicts"):
            statements += " " + info.declaration("conflicts")
        else:
            warnings.append("authors.json: 'conflicts' (conflict of interest statement) is empty; it is missing "
                            "from the letter and the title page")
        if anonymous:
            statements += " " + T["blind"]
        return (yaml_header(lang=self.lang.pandoc) + f"{_date(lk)}\n\n{T['to']}  \n*{journal}*\n\n{T['dear']}\n\n"
                f"{body}\n\n{statements}\n\n{T['thanks']}\n\n{T['close']}\n\n{c.name}  \n"
                f"{info.corresponding_affiliation}  \n<{c.email}>\n")

    def anonymity_warnings(self, info: AuthorInfo) -> list[str]:
        """Author surnames, affiliations and self-references that would identify the authors."""
        db = self.db
        text = "\n".join(r["text"] for r in db.execute("SELECT text FROM sections")) + "\n" + db.get_meta("abstract")
        out = []
        for a in info.authors:
            if len(a.surname) > 2 and re.search(rf"\b{re.escape(a.surname)}\b", text, re.IGNORECASE):
                out.append(f"ANONYMITY: author surname '{a.surname}' appears in the text "
                           "(self-citations must be in the third person)")
        for m in SELF_REFERENCE_RE.finditer(text):
            out.append(f"ANONYMITY: identifying phrase: '{m.group(0)}'")
        for aff in info.affiliations:
            org = aff.split(",")[-3 if aff.count(",") >= 2 else 0].strip()
            if len(org) > 6 and org.lower() in text.lower():
                out.append(f"ANONYMITY: affiliation '{org}' appears in the text")
        return list(dict.fromkeys(out))
