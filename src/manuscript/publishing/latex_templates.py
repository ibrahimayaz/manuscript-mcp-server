"""Pandoc LaTeX templates built around each publisher's document class.

Every publisher registers a front-matter builder that returns three parts:
  preamble  \\documentclass line + class-specific packages
  head      what goes before \\begin{document} (title/author macros in most classes)
  body      what goes after \\begin{document}, before the text (\\maketitle, frontmatter environment ...)
Placeholders @@TITLE@@, @@ABSTRACT@@, @@IFABSTRACT@@ ... @@ENDIF@@ and @@KEYWORDS:<separator>@@ are turned into
Pandoc variables. A new publisher = a new `@front_matter("<key>")` function (plus its `Publisher` entry).
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from typing import Callable, NamedTuple

from manuscript.profiles.language import Language
from manuscript.publishing.authors import AuthorInfo
from manuscript.publishing.language_data import BABEL_LANGUAGES, SUBMISSION_LABELS, for_lang
from manuscript.publishing.pandoc import Pandoc
from manuscript.publishing.publishers import mdpi_key

_TEX_ESCAPES = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
                "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}

FONTS = ("\\usepackage{iftex}\n\\ifPDFTeX\n  \\usepackage[T1]{fontenc}\n  \\usepackage[utf8]{inputenc}\n"
         "\\else\n  \\usepackage{fontspec}\n\\fi\n")
_ABSTRACT_ENV = "@@IFABSTRACT@@\\begin{abstract}\n@@ABSTRACT@@\n\\end{abstract}\n"


def tex(s: str) -> str:
    """Escapes user text (names, affiliations, journal) for LaTeX."""
    return "".join(_TEX_ESCAPES.get(ch, ch) for ch in str(s))


@dataclass(frozen=True)
class FrontMatterContext:
    info: AuthorInfo | None      # None: anonymous manuscript (no names, e-mails or affiliations)
    journal: str
    lang: Language
    family: str                  # citation family: numeric | author-date | author-page

    @property
    def anonymous(self) -> bool:
        return self.info is None

    @property
    def authors(self):
        return () if self.info is None else self.info.authors

    @property
    def affiliations(self):
        return () if self.info is None else self.info.affiliations

    @property
    def corresponding_label(self) -> str:
        return for_lang(SUBMISSION_LABELS, self.lang.code)["corresponding"]


class FrontMatter(NamedTuple):
    preamble: str
    head: str
    body: str


FRONT_MATTER: dict[str, Callable[[FrontMatterContext], FrontMatter]] = {}


def front_matter(key: str):
    def register(fn: Callable[[FrontMatterContext], FrontMatter]):
        FRONT_MATTER[key] = fn
        return fn
    return register


def _numbered_affils(ctx: FrontMatterContext, fmt: str) -> str:
    return "".join(fmt.format(i=i, aff=tex(x)) for i, x in enumerate(ctx.affiliations, 1))


@front_matter("free-format")
def _free_format(ctx: FrontMatterContext) -> FrontMatter:
    and_ = tex(ctx.lang.and_word)
    pre = ("\\documentclass[11pt,a4paper]{article}\n" + FONTS
           + "\\ifPDFTeX\\usepackage{lmodern}\\fi\n\\usepackage[margin=2.5cm]{geometry}\n"
           "\\usepackage{setspace}\\onehalfspacing\n\\usepackage{authblk}\n"
           f"\\renewcommand\\Authand{{ {and_} }}\n\\renewcommand\\Authands{{, {and_} }}\n")
    head = "\\title{@@TITLE@@}\n\\date{}\n"
    if ctx.anonymous:
        head += "\\author{}\n"
    else:
        for a in ctx.authors:
            thanks = f"\\thanks{{{tex(ctx.corresponding_label)}: {tex(a.email)}}}" if a.corresponding else ""
            head += f"\\author[{a.affiliation_marks}]{{{tex(a.name)}{thanks}}}\n"
        head += _numbered_affils(ctx, "\\affil[{i}]{{{aff}}}\n")
    body = ("\\maketitle\n" + _ABSTRACT_ENV
            + f"\\noindent\\textbf{{{tex(ctx.lang.keywords)}:}} @@KEYWORDS:, @@\n@@ENDIF@@")
    return FrontMatter(pre, head, body)


@front_matter("elsevier")
def _elsevier(ctx: FrontMatterContext) -> FrontMatter:
    pre = "\\documentclass[review,12pt]{elsarticle}\n" + FONTS
    head = f"\\journal{{{tex(ctx.journal)}}}\n"
    fm = "\\begin{frontmatter}\n\\title{@@TITLE@@}\n"
    if not ctx.anonymous:
        for a in ctx.authors:
            labels = ",".join(f"a{i}" for i in a.affiliations)
            corref = "\\corref{cor1}" if a.corresponding else ""
            fm += f"\\author[{labels}]{{{tex(a.name)}{corref}}}\n"
            if a.email:
                fm += f"\\ead{{{tex(a.email)}}}\n"
        fm += f"\\cortext[cor1]{{{tex(ctx.corresponding_label)}}}\n"
        fm += _numbered_affils(ctx, "\\address[a{i}]{{{aff}}}\n")
    fm += _ABSTRACT_ENV + "\\begin{keyword}\n@@KEYWORDS: \\sep @@\n\\end{keyword}\n@@ENDIF@@\\end{frontmatter}\n"
    return FrontMatter(pre, head, fm)


def _springer_nature(ctx: FrontMatterContext, nature: bool) -> FrontMatter:
    opt = "sn-nature" if nature else ("sn-mathphys-num" if ctx.family == "numeric" else "sn-basic")
    pre = f"\\documentclass[pdflatex,{opt}]{{sn-jnl}}\n" + FONTS
    fm = "\\title{@@TITLE@@}\n"
    if not ctx.anonymous:
        for a in ctx.authors:
            star = "*" if a.corresponding else ""
            fm += f"\\author{star}[{a.affiliation_marks}]{{\\fnm{{{tex(a.given_names)}}} \\sur{{{tex(a.surname)}}}}}"
            fm += f"\\email{{{tex(a.email)}}}\n" if a.email else "\n"
        corr_affs = set(ctx.info.corresponding.affiliations)
        fm += "".join(f"\\affil{'*' if i in corr_affs else ''}[{i}]{{\\orgname{{{tex(x)}}}}}\n"
                      for i, x in enumerate(ctx.affiliations, 1))
    fm += "@@IFABSTRACT@@\\abstract{@@ABSTRACT@@}\n\\keywords{@@KEYWORDS:, @@}\n@@ENDIF@@\\maketitle\n"
    return FrontMatter(pre, "", fm)


@front_matter("springer")
def _springer(ctx: FrontMatterContext) -> FrontMatter:
    return _springer_nature(ctx, nature=False)


@front_matter("nature")
def _nature(ctx: FrontMatterContext) -> FrontMatter:
    return _springer_nature(ctx, nature=True)


@front_matter("scientific-reports")
def _scientific_reports(ctx: FrontMatterContext) -> FrontMatter:
    pre = "\\documentclass[fleqn,10pt]{wlscirep}\n" + FONTS
    head = "\\title{@@TITLE@@}\n"
    if not ctx.anonymous:
        for a in ctx.authors:
            head += f"\\author[{a.affiliation_marks}{',*' if a.corresponding else ''}]{{{tex(a.name)}}}\n"
        head += _numbered_affils(ctx, "\\affil[{i}]{{{aff}}}\n")
        head += f"\\affil[*]{{{tex(ctx.info.corresponding.email)}}}\n"
    head += _ABSTRACT_ENV + "@@ENDIF@@"
    return FrontMatter(pre, head, "\\flushbottom\n\\maketitle\n\\thispagestyle{empty}\n")


def _join_and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


@front_matter("mdpi")
def _mdpi(ctx: FrontMatterContext) -> FrontMatter:
    key, _ = mdpi_key(ctx.journal)
    many = "moreauthors" if ctx.anonymous or len(ctx.authors) > 1 else "oneauthor"
    year = _dt.date.today().year
    pre = f"\\documentclass[{key},article,submit,pdftex,{many}]{{Definitions/mdpi}}\n"
    head = ("\\firstpage{1}\n\\makeatletter\n\\setcounter{page}{\\@firstpage}\n\\makeatother\n"
            f"\\pubvolume{{1}}\n\\issuenum{{1}}\n\\articlenumber{{0}}\n\\pubyear{{{year}}}\n"
            f"\\copyrightyear{{{year}}}\n\\datereceived{{ }}\n\\daterevised{{ }}\n\\dateaccepted{{ }}\n"
            "\\datepublished{ }\n\\hreflink{https://doi.org/}\n"
            "\\Title{@@TITLE@@}\n\\TitleCitation{@@TITLE@@}\n")
    if ctx.anonymous:
        head += "\\Author{}\n\\AuthorNames{}\n\\AuthorCitation{}\n\\address{}\n\\corres{}\n"
    else:
        marked = [f"{tex(a.name)} $^{{{a.affiliation_marks}{',' if a.corresponding else ''}}}$"
                  + ("*" if a.corresponding else "") for a in ctx.authors]
        names = [tex(a.name) for a in ctx.authors]
        cites = "; ".join(f"{tex(a.surname)}, {tex(a.given_names[:1])}." for a in ctx.authors)
        head += f"\\Author{{{_join_and(marked)}}}\n\\AuthorNames{{{_join_and(names)}}}\n\\AuthorCitation{{{cites}}}\n"
        head += "\\address{" + "\\\\\n".join(f"$^{{{i}}}$ \\quad {tex(x)}"
                                              for i, x in enumerate(ctx.affiliations, 1)) + "}\n"
        head += f"\\corres{{Correspondence: {tex(ctx.info.corresponding.email)}}}\n"
    head += "@@IFABSTRACT@@\\abstract{@@ABSTRACT@@}\n\\keyword{@@KEYWORDS:; @@}\n@@ENDIF@@"
    return FrontMatter(pre, head, "")


@front_matter("sage")
def _sage(ctx: FrontMatterContext) -> FrontMatter:
    refs = "sagev" if ctx.family == "numeric" else "sageh"
    pre = f"\\documentclass[Royal,{refs},times]{{sagej}}\n" + FONTS
    running = "" if ctx.anonymous else ctx.info.running_title
    head = f"\\runninghead{{{tex(running) if running else '@@TITLE@@'}}}\n\\title{{@@TITLE@@}}\n"
    if not ctx.anonymous:
        names = " and ".join(f"{tex(a.name)}\\affilnum{{{a.affiliation_marks}}}" for a in ctx.authors)
        head += f"\\author{{{names}}}\n"
        head += "\\affiliation{" + "\\\\\n".join(f"\\affilnum{{{i}}}{tex(x)}"
                                                  for i, x in enumerate(ctx.affiliations, 1)) + "}\n"
        c = ctx.info.corresponding
        head += f"\\corrauth{{{tex(c.name)}, {tex(ctx.info.corresponding_affiliation)}}}\n"
        head += f"\\email{{{tex(c.email)}}}\n"
    fm = _ABSTRACT_ENV + "\\keywords{@@KEYWORDS:, @@}\n@@ENDIF@@\\maketitle\n"
    return FrontMatter(pre, head, fm)


def _fill_placeholders(s: str) -> str:
    """Content may contain $: it must be $$ in a Pandoc template; then the variables are inserted."""
    s = s.replace("$", "$$")
    s = s.replace("@@TITLE@@", "$title$").replace("@@ABSTRACT@@", "$abstract$")
    s = s.replace("@@IFABSTRACT@@", "$if(abstract)$").replace("@@ENDIF@@", "$endif$")
    return re.sub(r"@@KEYWORDS:(.*?)@@",
                  lambda m: f"$for(keywords)$$keywords$$sep${m.group(1)}$endfor$", s)


class LatexTemplateBuilder:
    def __init__(self, pandoc: Pandoc):
        self.pandoc = pandoc

    def build(self, publisher: str, info: AuthorInfo | None, journal: str, lang: Language, family: str) -> str:
        """Complete Pandoc LaTeX template. info=None for an anonymous manuscript."""
        if publisher not in FRONT_MATTER:
            raise ValueError(publisher)
        fm = FRONT_MATTER[publisher](FrontMatterContext(info, journal, lang, family))
        common, babel_removed = self.pandoc.common_latex_partial()
        babel = BABEL_LANGUAGES.get(lang.code, "english")
        out = (f"\\PassOptionsToPackage{{shorthands=off,main={babel}}}{{babel}}\n" if babel_removed else "")
        out += _fill_placeholders(fm.preamble) + common + "\n\\usepackage{amsmath,amssymb}\n"
        if babel_removed:
            out += "\\usepackage{babel}\n"
        out += ("\\usepackage{hyperref}\n\\hypersetup{hidelinks}\n\\providecommand{\\tightlist}{%\n"
                "  \\setlength{\\itemsep}{0pt}\\setlength{\\parskip}{0pt}}\n")
        out += (_fill_placeholders(fm.head) + "\\begin{document}\n" + _fill_placeholders(fm.body)
                + "\n$body$\n\n\\end{document}\n")
        return out
