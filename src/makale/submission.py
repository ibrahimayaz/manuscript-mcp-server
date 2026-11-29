"""Dergiye başvuru paketi: yayıncı şablonuna göre makale + başlık sayfası + kapak mektubu.

    makale export                       → hedef dergi ve "anonim mi?" sorulur, sonra:
    export/<yayıncı>/manuscript.tex/.pdf/.docx   yayıncının LaTeX sınıfıyla (ör. export/mdpi, export/elsevier)
    export/<yayıncı>/title_page.docx/.pdf       yazarlar, kurumlar, sorumlu yazar, beyanlar
    export/<yayıncı>/cover_letter.docx/.pdf     editöre mektup ('run cover' ile ajan yazar; yoksa şablon)
    export/<yayıncı>/highlights.docx/.pdf       öne çıkanlar (en fazla 5 madde; 'run abstract' ile yazar yazar)
    export/<yayıncı>/HAZIRLIK.md                eksik sınıf dosyaları, uyarılar, yükleme listesi

Yazar bilgileri proje kökündeki yazarlar.json dosyasından gelir (ilk export'ta şablonu oluşturulur);
ajanlar bu dosyayı göremez. Anonim (çift kör) başvuruda makale dosyalarında yazar adı, kurum,
teşekkür ve katkı beyanı bulunmaz; bunlar yalnızca başlık sayfasına yazılır.

Yayıncı sınıfları (sn-jnl.cls, Definitions/mdpi.cls, sagej.cls, wlscirep.cls) lisans gereği pakete
gömülmez: resmi şablonu data/templates/<yayıncı>/ altına açın, export oradan kopyalar. elsarticle
TeX dağıtımlarında hazır gelir. Sınıf yoksa .tex yine üretilir, PDF atlanır ve HAZIRLIK.md'de belirtilir.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

from . import citation, results, tools
from .db import get_meta, set_meta, tx
from .export import build_sources, ensure_csl

AUTHORS_FILE = "yazarlar.json"
PLACEHOLDER_NAME = "Ad Soyad"

PUBLISHERS: dict[str, dict] = {
    "free-format": {"name": "Serbest biçim (free format)", "cls": None, "engine": "xelatex",
                    "get": "Ek dosya gerekmez."},
    "elsevier": {"name": "Elsevier (elsarticle)", "cls": "elsarticle.cls", "engine": "pdflatex",
                 "highlights_chars": 85,
                 "get": "elsarticle TeX Live/MiKTeX ile gelir; gelmezse CTAN'dan 'elsarticle' paketini kurun."},
    "springer": {"name": "Springer (Springer Nature sn-jnl)", "cls": "sn-jnl.cls", "engine": "pdflatex",
                 "get": "Springer Nature LaTeX şablonu (sn-jnl.cls): https://www.springernature.com/gp/authors/"
                        "campaigns/latex-author-support"},
    "nature": {"name": "Nature (Springer Nature sn-jnl, sn-nature)", "cls": "sn-jnl.cls", "engine": "pdflatex",
               "csl": "nature",
               "get": "Springer Nature LaTeX şablonu (sn-jnl.cls): https://www.springernature.com/gp/authors/"
                      "campaigns/latex-author-support  (Nature ilk başvuruda biçim serbesttir)"},
    "scientific-reports": {"name": "Scientific Reports (wlscirep)", "cls": "wlscirep.cls", "engine": "pdflatex",
                           "csl": "nature", "abstract_max": 200,
                           "get": "Overleaf'teki resmi 'Scientific Reports' şablonu (wlscirep.cls)"},
    "mdpi": {"name": "MDPI", "cls": "Definitions/mdpi.cls", "engine": "pdflatex", "numeric": True,
             "get": "MDPI LaTeX şablonu (Definitions/ klasörüyle): https://www.mdpi.com/authors/latex"},
    "sage": {"name": "SAGE (sagej)", "cls": "sagej.cls", "engine": "pdflatex",
             "get": "Overleaf'teki resmi 'SAGE Journals' şablonu (sagej.cls)"},
}

# MDPI: dergi adı → sınıf seçeneği (mdpi.cls'teki anahtar). Listede yoksa addan türetilir ve uyarılır.
MDPI_KEYS = {
    "sustainability": "sustainability", "applied sciences": "applsci", "sensors": "sensors", "energies": "energies",
    "materials": "materials", "molecules": "molecules", "electronics": "electronics", "remote sensing": "remotesensing",
    "water": "water", "mathematics": "mathematics", "symmetry": "symmetry", "education sciences": "education",
    "nutrients": "nutrients", "cancers": "cancers", "buildings": "buildings", "land": "land", "forests": "forests",
    "processes": "processes", "polymers": "polymers", "foods": "foods", "animals": "animals",
    "diagnostics": "diagnostics", "healthcare": "healthcare", "medicina": "medicina", "children": "children",
    "behavioral sciences": "behavsci", "information": "information", "algorithms": "algorithms",
    "computers": "computers", "future internet": "futureinternet", "systems": "systems", "societies": "societies",
    "religions": "religions", "languages": "languages", "social sciences": "socsci", "economies": "economies",
    "risks": "risks", "administrative sciences": "admsci", "agriculture": "agriculture", "agronomy": "agronomy",
    "journal of clinical medicine": "jcm", "international journal of environmental research and public health":
    "ijerph", "international journal of molecular sciences": "ijms", "pharmaceuticals": "pharmaceuticals",
    "pharmaceutics": "pharmaceutics", "biology": "biology", "life": "life", "brain sciences": "brainsci",
    "geosciences": "geosciences", "atmosphere": "atmosphere", "drones": "drones", "machines": "machines",
    "micromachines": "micromachines", "nanomaterials": "nanomaterials", "coatings": "coatings",
    "minerals": "minerals", "plants": "plants", "viruses": "viruses", "vaccines": "vaccines", "entropy": "entropy",
    "axioms": "axioms", "fractal and fractional": "fractalfract", "smart cities": "smartcities",
}

_LABELS = {
    "en": {"authors": "Authors", "corr": "Corresponding author", "running": "Running title", "words": "Word count",
           "body": "main text", "abstract": "abstract", "objects": "Tables / Figures", "decl": "Declarations",
           "funding": "Funding", "conflicts": "Conflicts of interest", "acknowledgements": "Acknowledgements",
           "author_contributions": "Author contributions", "data_availability": "Data availability",
           "ethics": "Ethics statement", "title_page": "Title page", "highlights": "Highlights",
           "ai_use": "Declaration of AI use"},
    "tr": {"authors": "Yazarlar", "corr": "Sorumlu yazar", "running": "Kısa başlık", "words": "Kelime sayısı",
           "body": "ana metin", "abstract": "özet", "objects": "Tablo / Şekil", "decl": "Beyanlar",
           "funding": "Finansman", "conflicts": "Çıkar çatışması", "acknowledgements": "Teşekkür",
           "author_contributions": "Yazar katkıları", "data_availability": "Veri erişilebilirliği",
           "ethics": "Etik beyan", "title_page": "Başlık sayfası", "highlights": "Öne çıkanlar",
           "ai_use": "Yapay zekâ kullanım beyanı"},
}

# Yapay zekâ kullanım beyanı: SABİT ve standart metin. Kullanıcının belirlediği metindir; ne ajanlar ne
# yazarlar.json değiştirebilir, model yorum ekleyemez. Her başvuru ve revizyon paketinde (anonim olsa da:
# kimlik vermez) beyanların sonunda yer alır. Diğer makale dillerinde İngilizce metin kullanılır.
AI_STATEMENT = {
    "tr": "Yapay zekâ (Claude, Anthropic), dil düzeltimi ve LaTeX'e dönüşüm işlemlerinde kullanılmıştır. Tüm "
          "hesaplamalar yazarlar tarafından gerçekleştirilmiştir. Tüm sorumluluk kabul edilmektedir.",
    "en": "Artificial intelligence (Claude, Anthropic) was used for language editing and conversion to LaTeX. All "
          "calculations were performed by the authors. The authors accept full responsibility.",
}
DECL_KEYS = ("funding", "conflicts", "acknowledgements", "author_contributions", "data_availability", "ethics")
IDENTIFYING = ("acknowledgements", "author_contributions", "funding")  # anonim makalede bulunmaz

_LETTER = {
    "en": {"to": "To the Editor-in-Chief", "dear": "Dear Editor,", "close": "Sincerely,",
           "submit": "We are pleased to submit our {type} entitled “{title}” for consideration for publication in "
                     "{journal}.",
           "summary": "In brief, the study can be summarised as follows. {abstract}",
           "standard": "We confirm that this manuscript is original, has not been published previously and is not "
                       "under consideration for publication elsewhere. All authors have approved the manuscript and "
                       "agree with its submission to {journal}.",
           "blind": "The manuscript has been prepared for double-blind peer review; author information is provided "
                    "in a separate title page.",
           "thanks": "Thank you for considering our manuscript. We look forward to hearing from you."},
    "tr": {"to": "Editörlüğe", "dear": "Sayın Editör,", "close": "Saygılarımızla,",
           "submit": "“{title}” başlıklı {type} çalışmamızı {journal} dergisinde yayımlanmak üzere değerlendirmenize "
                     "sunuyoruz.",
           "summary": "Çalışma kısaca şöyle özetlenebilir: {abstract}",
           "standard": "Bu çalışmanın özgün olduğunu, daha önce yayımlanmadığını ve başka bir dergide "
                       "değerlendirme sürecinde bulunmadığını beyan ederiz. Tüm yazarlar makaleyi onaylamış ve "
                       "{journal} dergisine gönderilmesini kabul etmiştir.",
           "blind": "Makale çift kör hakemlik için hazırlanmıştır; yazar bilgileri ayrı başlık sayfasında sunulmuştur.",
           "thanks": "Değerlendirmeniz için teşekkür eder, olumlu yanıtınızı bekleriz."},
}
_MONTHS_TR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim",
              "Kasım", "Aralık"]
_BABEL = {"en": "english", "tr": "turkish", "de": "ngerman", "fr": "french", "es": "spanish"}
_SELF_REF = re.compile(r"\b((?:in )?our (?:previous|prior|earlier)(?: (?:work|study|studies|paper|research))?|"
                       r"(?:daha )?önceki (?:çalışma|araştırma)(?:mız|larımız)\w*)", re.IGNORECASE)


# ───────────── Kullanıcı seçimleri ─────────────

def guess_publisher(journal: str) -> str | None:
    j = journal.strip().lower()
    if not j:
        return None
    if "scientific reports" in j:
        return "scientific-reports"
    if j == "nature" or j.startswith("nature "):
        return "nature"
    if j in MDPI_KEYS:
        return "mdpi"
    return None


def mdpi_key(journal: str) -> tuple[str, bool]:
    j = journal.strip().lower()
    if j in MDPI_KEYS:
        return MDPI_KEYS[j], True
    return re.sub(r"[^a-z]", "", j) or "journal", False


def set_choices(con: sqlite3.Connection, journal: str, publisher: str, anonymous: bool) -> str:
    if not journal.strip():
        raise ValueError("Hedef dergi adı boş olamaz.")
    if publisher not in PUBLISHERS:
        raise ValueError(f"Bilinmeyen yayıncı: {publisher}. Seçenekler: {', '.join(PUBLISHERS)}")
    with tx(con):
        set_meta(con, "submit_journal", journal.strip())
        set_meta(con, "submit_publisher", publisher)
        set_meta(con, "submit_anonymous", "1" if anonymous else "0")
    return (f"Hedef dergi: {journal.strip()} | şablon: {PUBLISHERS[publisher]['name']} | "
            f"{'ANONİM (çift kör)' if anonymous else 'yazar adlarıyla'}")


# ───────────── Yazar bilgileri (yazarlar.json) ─────────────

def authors_path(con: sqlite3.Connection) -> Path:
    return results.project_root(con) / AUTHORS_FILE


def ensure_authors_file(con: sqlite3.Connection) -> Path:
    p = authors_path(con)
    if not p.exists():
        p.write_text(json.dumps({
            "_aciklama": "Yazar bilgileri yalnızca başlık sayfası, kapak mektubu ve (anonim değilse) makale için "
                         "kullanılır; ajanlar bu dosyayı göremez. affiliations listesindeki sıra numarası (1'den "
                         "başlar) yazarın 'affiliations' alanında kullanılır. Boş bırakılan beyan çıktıya girmez.",
            "authors": [{"name": PLACEHOLDER_NAME, "affiliations": [1], "email": "ad.soyad@ornek.edu.tr",
                         "orcid": "", "corresponding": True}],
            "affiliations": ["Bölüm, Fakülte, Üniversite, Şehir, Ülke"],
            "running_title": "",
            "funding": "", "conflicts": "", "acknowledgements": "", "author_contributions": "",
            "data_availability": "", "ethics": "",
        }, indent=2, ensure_ascii=False), encoding="utf-8")
    return p


def load_authors(con: sqlite3.Connection) -> dict:
    p = ensure_authors_file(con)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{p} okunamadı (JSON hatası: {e}).")
    authors = data.get("authors") or []
    affs = data.get("affiliations") or []
    errs = []
    if not authors or any(a.get("name", "").strip() in ("", PLACEHOLDER_NAME) for a in authors):
        errs.append("yazar adlarını doldurun (şablondaki 'Ad Soyad' kalmış)")
    for a in authors:
        if "ornek." in a.get("email", ""):
            errs.append(f"{a.get('name')}: e-posta şablondaki gibi kalmış")
        bad = [i for i in a.get("affiliations", []) if not (isinstance(i, int) and 1 <= i <= len(affs))]
        if bad or not a.get("affiliations"):
            errs.append(f"{a.get('name')}: geçersiz kurum numarası {bad or '(boş)'}; 1..{len(affs)} olmalı")
    if errs:
        raise ValueError(f"{p} eksik: " + "; ".join(errs))
    if not any(a.get("corresponding") for a in authors):
        authors[0]["corresponding"] = True
    corr = next(a for a in authors if a.get("corresponding"))
    if not corr.get("email"):
        raise ValueError(f"{p}: sorumlu yazarın ({corr['name']}) e-postası gerekli.")
    data["authors"], data["affiliations"] = authors, affs
    return data


def _corr(data: dict) -> dict:
    return next(a for a in data["authors"] if a.get("corresponding"))


# ───────────── LaTeX yardımcıları ─────────────

_TEX_ESC = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
            "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def tex(s: str) -> str:
    return "".join(_TEX_ESC.get(ch, ch) for ch in str(s))


def _split_name(name: str) -> tuple[str, str]:
    parts = name.split()
    return (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else ("", name)


def _common_partial(pandoc: str) -> tuple[str, bool]:
    """Pandoc'un common.latex parçası (tablo, şekil, citeproc tanımları); babel bloğu çıkarılır çünkü dil,
    sınıfla çakışmasın diye \\PassOptionsToPackage ile ayrıca yüklenir. (metin, babel_çıkarıldı)"""
    r = subprocess.run([pandoc, "--print-default-data-file", "templates/common.latex"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit("Pandoc 3.x gerekli (templates/common.latex bulunamadı).")
    text, n = re.subn(r"\$if\(lang\)\$.*?\n\$endif\$\n(?=\$--\n\$-- pagestyle)", "", r.stdout, flags=re.S)
    return text, n == 1


FONTS = ("\\usepackage{iftex}\n\\ifPDFTeX\n  \\usepackage[T1]{fontenc}\n  \\usepackage[utf8]{inputenc}\n"
         "\\else\n  \\usepackage{fontspec}\n\\fi\n")


def _front(pub: str, data: dict | None, journal: str, L: dict, fam: str) -> tuple[str, str, str]:
    """(sınıf satırı + sınıfa özgü önsöz, \\begin{document} öncesi ön madde, sonrası ön madde).
    @@TITLE@@ / @@ABSTRACT@@ / @@KEYWORDS:<ayraç>@@ yer tutucuları Pandoc değişkenleriyle değiştirilir."""
    anon = data is None
    authors = [] if anon else data["authors"]
    affs = [] if anon else data["affiliations"]
    kw_label = tex(L["keywords"])
    if pub == "free-format":
        pre = "\\documentclass[11pt,a4paper]{article}\n" + FONTS + \
              "\\ifPDFTeX\\usepackage{lmodern}\\fi\n\\usepackage[margin=2.5cm]{geometry}\n" \
              "\\usepackage{setspace}\\onehalfspacing\n\\usepackage{authblk}\n" \
              f"\\renewcommand\\Authand{{ {tex(L.get('and', 'and'))} }}\n" \
              f"\\renewcommand\\Authands{{, {tex(L.get('and', 'and'))} }}\n"
        head = "\\title{@@TITLE@@}\n\\date{}\n"
        if anon:
            head += "\\author{}\n"
        else:
            for a in authors:
                mark = ",".join(str(i) for i in a["affiliations"])
                thanks = ("\\thanks{" + tex(L_corr(L)) + ": " + tex(a["email"]) + "}") if a.get("corresponding") else ""
                head += f"\\author[{mark}]{{{tex(a['name'])}{thanks}}}\n"
            head += "".join(f"\\affil[{i}]{{{tex(x)}}}\n" for i, x in enumerate(affs, 1))
        body = ("\\maketitle\n@@IFABSTRACT@@\\begin{abstract}\n@@ABSTRACT@@\n\\end{abstract}\n"
                f"\\noindent\\textbf{{{kw_label}:}} @@KEYWORDS:, @@\n@@ENDIF@@")
        return pre, head, body
    if pub == "elsevier":
        pre = "\\documentclass[review,12pt]{elsarticle}\n" + FONTS
        head = f"\\journal{{{tex(journal)}}}\n"
        fm = "\\begin{frontmatter}\n\\title{@@TITLE@@}\n"
        if not anon:
            for a in authors:
                labels = ",".join(f"a{i}" for i in a["affiliations"])
                corref = "\\corref{cor1}" if a.get("corresponding") else ""
                fm += f"\\author[{labels}]{{{tex(a['name'])}{corref}}}\n"
                if a.get("email"):
                    fm += f"\\ead{{{tex(a['email'])}}}\n"
            fm += f"\\cortext[cor1]{{{tex(L_corr(L))}}}\n"
            fm += "".join(f"\\address[a{i}]{{{tex(x)}}}\n" for i, x in enumerate(affs, 1))
        fm += ("@@IFABSTRACT@@\\begin{abstract}\n@@ABSTRACT@@\n\\end{abstract}\n"
               "\\begin{keyword}\n@@KEYWORDS: \\sep @@\n\\end{keyword}\n@@ENDIF@@\\end{frontmatter}\n")
        return pre, head, fm
    if pub in ("springer", "nature"):
        opt = "sn-nature" if pub == "nature" else ("sn-mathphys-num" if fam == "numeric" else "sn-basic")
        pre = f"\\documentclass[pdflatex,{opt}]{{sn-jnl}}\n" + FONTS
        fm = "\\title{@@TITLE@@}\n"
        if not anon:
            for a in authors:
                fnm, sur = _split_name(a["name"])
                star = "*" if a.get("corresponding") else ""
                marks = ",".join(str(i) for i in a["affiliations"])
                fm += f"\\author{star}[{marks}]{{\\fnm{{{tex(fnm)}}} \\sur{{{tex(sur)}}}}}"
                fm += f"\\email{{{tex(a['email'])}}}\n" if a.get("email") else "\n"
            corr_affs = set(_corr(data)["affiliations"])
            fm += "".join(f"\\affil{'*' if i in corr_affs else ''}[{i}]{{\\orgname{{{tex(x)}}}}}\n"
                          for i, x in enumerate(affs, 1))
        fm += "@@IFABSTRACT@@\\abstract{@@ABSTRACT@@}\n\\keywords{@@KEYWORDS:, @@}\n@@ENDIF@@\\maketitle\n"
        return pre, "", fm
    if pub == "scientific-reports":
        pre = "\\documentclass[fleqn,10pt]{wlscirep}\n" + FONTS
        head = "\\title{@@TITLE@@}\n"
        if not anon:
            for a in authors:
                marks = ",".join(str(i) for i in a["affiliations"]) + (",*" if a.get("corresponding") else "")
                head += f"\\author[{marks}]{{{tex(a['name'])}}}\n"
            head += "".join(f"\\affil[{i}]{{{tex(x)}}}\n" for i, x in enumerate(affs, 1))
            head += f"\\affil[*]{{{tex(_corr(data)['email'])}}}\n"
        head += "@@IFABSTRACT@@\\begin{abstract}\n@@ABSTRACT@@\n\\end{abstract}\n@@ENDIF@@"
        return pre, head, "\\flushbottom\n\\maketitle\n\\thispagestyle{empty}\n"
    if pub == "mdpi":
        key, _ = mdpi_key(journal)
        many = "moreauthors" if anon or len(authors) > 1 else "oneauthor"
        year = _dt.date.today().year
        pre = f"\\documentclass[{key},article,submit,pdftex,{many}]{{Definitions/mdpi}}\n"
        head = ("\\firstpage{1}\n\\makeatletter\n\\setcounter{page}{\\@firstpage}\n\\makeatother\n"
                f"\\pubvolume{{1}}\n\\issuenum{{1}}\n\\articlenumber{{0}}\n\\pubyear{{{year}}}\n"
                f"\\copyrightyear{{{year}}}\n\\datereceived{{ }}\n\\daterevised{{ }}\n\\dateaccepted{{ }}\n"
                "\\datepublished{ }\n\\hreflink{https://doi.org/}\n"
                "\\Title{@@TITLE@@}\n\\TitleCitation{@@TITLE@@}\n")
        if anon:
            head += "\\Author{}\n\\AuthorNames{}\n\\AuthorCitation{}\n\\address{}\n\\corres{}\n"
        else:
            def one(a):
                marks = ",".join(str(i) for i in a["affiliations"])
                return f"{tex(a['name'])} $^{{{marks}{',' if a.get('corresponding') else ''}}}$" + \
                       ("*" if a.get("corresponding") else "")
            parts = [one(a) for a in authors]
            names = [tex(a["name"]) for a in authors]
            joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
            joined_n = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
            cites = "; ".join(f"{tex(_split_name(a['name'])[1])}, {tex(_split_name(a['name'])[0][:1])}."
                              for a in authors)
            head += f"\\Author{{{joined}}}\n\\AuthorNames{{{joined_n}}}\n\\AuthorCitation{{{cites}}}\n"
            head += "\\address{" + "\\\\\n".join(f"$^{{{i}}}$ \\quad {tex(x)}" for i, x in enumerate(affs, 1)) + "}\n"
            head += f"\\corres{{Correspondence: {tex(_corr(data)['email'])}}}\n"
        head += "@@IFABSTRACT@@\\abstract{@@ABSTRACT@@}\n\\keyword{@@KEYWORDS:; @@}\n@@ENDIF@@"
        return pre, head, ""
    if pub == "sage":
        refs = "sagev" if fam == "numeric" else "sageh"
        pre = f"\\documentclass[Royal,{refs},times]{{sagej}}\n" + FONTS
        running = (data or {}).get("running_title") or ""
        rh = tex(running) if running and not anon else "@@TITLE@@"
        head = f"\\runninghead{{{rh}}}\n\\title{{@@TITLE@@}}\n"
        if not anon:
            names = " and ".join(f"{tex(a['name'])}\\affilnum{{{','.join(str(i) for i in a['affiliations'])}}}"
                                 for a in authors)
            head += f"\\author{{{names}}}\n"
            head += "\\affiliation{" + "\\\\\n".join(f"\\affilnum{{{i}}}{tex(x)}" for i, x in enumerate(affs, 1)) + "}\n"
            c = _corr(data)
            head += f"\\corrauth{{{tex(c['name'])}, {tex(affs[c['affiliations'][0] - 1])}}}\n"
            head += f"\\email{{{tex(c['email'])}}}\n"
        fm = ("@@IFABSTRACT@@\\begin{abstract}\n@@ABSTRACT@@\n\\end{abstract}\n"
              "\\keywords{@@KEYWORDS:, @@}\n@@ENDIF@@\\maketitle\n")
        return pre, head, fm
    raise ValueError(pub)


def L_corr(L: dict) -> str:
    return _LABELS.get(L["key"], _LABELS["en"])["corr"]


def latex_template(pandoc: str, pub: str, data: dict | None, journal: str, L: dict, fam: str) -> str:
    pre, head, fm = _front(pub, data, journal, L, fam)
    common, babel_removed = _common_partial(pandoc)

    def fill(s: str) -> str:  # içerik $ içerebilir: Pandoc şablonunda $$ olmalı; sonra değişkenleri yerleştir
        s = s.replace("$", "$$")
        s = s.replace("@@TITLE@@", "$title$").replace("@@ABSTRACT@@", "$abstract$")
        s = s.replace("@@IFABSTRACT@@", "$if(abstract)$").replace("@@ENDIF@@", "$endif$")
        return re.sub(r"@@KEYWORDS:(.*?)@@", lambda m: f"$$for(keywords)$$$$keywords$$$$sep$${m.group(1)}$$endfor$$"
                      .replace("$$", "$"), s)

    babel = _BABEL.get(L["key"], "english")
    out = (f"\\PassOptionsToPackage{{shorthands=off,main={babel}}}{{babel}}\n" if babel_removed else "") + fill(pre)
    out += common + "\n\\usepackage{amsmath,amssymb}\n"
    if babel_removed:
        out += "\\usepackage{babel}\n"
    out += "\\usepackage{hyperref}\n\\hypersetup{hidelinks}\n\\providecommand{\\tightlist}{%\n" \
           "  \\setlength{\\itemsep}{0pt}\\setlength{\\parskip}{0pt}}\n"
    out += fill(head) + "\\begin{document}\n" + fill(fm) + "\n$body$\n\n\\end{document}\n"
    return out


# ───────────── Başlık sayfası ve kapak mektubu (Markdown → docx/pdf) ─────────────

def _md_meta(**kv) -> str:
    return "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in kv.items()) + "---\n\n"


def ai_statement(lab: dict) -> str:
    """Sabit yapay zekâ kullanım beyanı (etiket diline göre tr ya da en)."""
    return AI_STATEMENT["tr"] if lab.get("ai_use") == _LABELS["tr"]["ai_use"] else AI_STATEMENT["en"]


def _declarations_md(data: dict, lab: dict, only: tuple[str, ...] = DECL_KEYS, level: int = 1) -> str:
    out = []
    for k in only:
        v = (data.get(k) or "").strip()
        if v:
            out.append(f"{'#' * level} {lab[k]} {{.unnumbered}}\n\n{v}\n")
    # Yapay zekâ beyanı her zaman, sabit metinle ve en sonda
    out.append(f"{'#' * level} {lab['ai_use']} {{.unnumbered}}\n\n{ai_statement(lab)}\n")
    return "\n".join(out)


def author_block_md(data: dict, lab: dict) -> str:
    names = []
    for a in data["authors"]:
        sup = ",".join(str(i) for i in a["affiliations"]) + (",\\*" if a.get("corresponding") else "")
        orcid = f" (ORCID: {a['orcid']})" if a.get("orcid") else ""
        names.append(f"{a['name']}^{sup}^{orcid}")
    lines = [", ".join(names), ""]
    lines += [f"^{i}^ {x}  " for i, x in enumerate(data["affiliations"], 1)]
    c = _corr(data)
    lines += ["", f"\\* {lab['corr']}: {c['name']}, <{c['email']}>"]
    return "\n".join(lines)


def title_page_md(con: sqlite3.Connection, data: dict, L: dict, lab: dict) -> str:
    kw = json.loads(get_meta(con, "abstract_keywords", "[]"))
    body_words = sum(len(r["text"].split()) for r in con.execute("SELECT text FROM sections"))
    abs_words = len(get_meta(con, "abstract").split())
    objs = {r["kind"]: r["n"] for r in con.execute("SELECT kind, COUNT(*) AS n FROM objects GROUP BY kind")}
    md = _md_meta(title=get_meta(con, "title"), lang=L["pandoc"], subtitle=lab["title_page"])
    md += f"**{lab['authors']}**\n\n" + author_block_md(data, lab) + "\n\n"
    if data.get("running_title"):
        md += f"**{lab['running']}:** {data['running_title']}\n\n"
    if kw:
        md += f"**{L['keywords']}:** {', '.join(kw)}\n\n"
    md += (f"**{lab['words']}:** {body_words} ({lab['body']}), {abs_words} ({lab['abstract']})  \n"
           f"**{lab['objects']}:** {objs.get('tbl', 0)} / {objs.get('fig', 0)}\n\n")
    decl = _declarations_md(data, lab, level=2)
    if decl:
        md += f"# {lab['decl']} {{.unnumbered}}\n\n{decl}\n"
    return md


def highlights_md(con: sqlite3.Connection, L: dict, lab: dict) -> str | None:
    """Öne çıkanlar ayrı dosya olarak (dergiler ayrı yükleme ister). Madde yoksa None."""
    hl = json.loads(get_meta(con, "highlights", "[]"))
    if not hl:
        return None
    return _md_meta(title=lab["highlights"], lang=L["pandoc"]) + "".join(f"- {h}\n" for h in hl)


def highlights_warnings(con: sqlite3.Connection, pub: dict) -> list[str]:
    st = tools.highlights_status()
    if st == "yok":
        return ["Öne çıkanlar (highlights) yok: 'run abstract' ile yazdırın (en fazla 5 madde)"]
    out = [] if st == "güncel" else ["Öne çıkanlar ESKİMİŞ: bölümler değişti, 'run abstract' ile yeniden yazdırın"]
    lim = pub.get("highlights_chars")
    if lim:
        long_ = [i for i, h in enumerate(json.loads(get_meta(con, "highlights", "[]")), 1) if len(h) > lim]
        if long_:
            out.append(f"{pub['name']}: öne çıkan maddeler en fazla {lim} karakter (boşluk dahil) olmalı; "
                       f"aşan maddeler: {long_} (makale highlights --words N ile sınırı düşürün)")
    return out


def _date(lang_key: str) -> str:
    d = _dt.date.today()
    if lang_key == "tr":
        return f"{d.day} {_MONTHS_TR[d.month - 1]} {d.year}"
    return d.strftime("%d %B %Y").lstrip("0")


def _type_name(con: sqlite3.Connection, lang_key: str) -> str:
    from . import articletype
    p = articletype.profile(con)
    if not p:
        return "manuscript" if lang_key != "tr" else ""
    name = p["name"]
    m = re.search(r"\(([^()]*)\)\s*$", name)
    if lang_key == "tr":
        return re.sub(r"\s*\(.*$", "", name).lower()
    return (m.group(1) if m else name).lower()


def cover_letter_md(con: sqlite3.Connection, data: dict, journal: str, anonymous: bool, L: dict,
                    warnings: list[str]) -> str:
    lk = L["key"] if L["key"] in _LETTER else "en"
    T = _LETTER[lk]
    status = tools.cover_letter_status()
    if status == "güncel":
        body = get_meta(con, "cover_letter")
    else:
        warnings.append("Kapak mektubu " + ("ajan tarafından yazılmadı" if status == "yok" else
                                            "ESKİMİŞ (bölümler ya da hedef dergi değişti)")
                        + ": şablon metin kullanıldı. Daha güçlü bir mektup için: makale run cover --go")
        body = T["submit"].format(type=_type_name(con, lk), title=get_meta(con, "title"), journal=journal)
        if get_meta(con, "abstract"):
            body += "\n\n" + T["summary"].format(abstract=get_meta(con, "abstract"))
    c = _corr(data)
    aff = data["affiliations"][c["affiliations"][0] - 1]
    statements = T["standard"].format(journal=journal)
    if (data.get("conflicts") or "").strip():
        statements += " " + data["conflicts"].strip()
    else:
        warnings.append("yazarlar.json: 'conflicts' (çıkar çatışması beyanı) boş; mektupta ve başlık sayfasında yer almadı")
    if anonymous:
        statements += " " + T["blind"]
    return (_md_meta(lang=L["pandoc"]) + f"{_date(lk)}\n\n{T['to']}  \n*{journal}*\n\n{T['dear']}\n\n"
            f"{body}\n\n{statements}\n\n{T['thanks']}\n\n{T['close']}\n\n{c['name']}  \n{aff}  \n<{c['email']}>\n")


# ───────────── Kontroller ─────────────

def anonymity_warnings(con: sqlite3.Connection, data: dict) -> list[str]:
    out = []
    text = "\n".join(r["text"] for r in con.execute("SELECT text FROM sections")) + "\n" + get_meta(con, "abstract")
    for a in data["authors"]:
        sur = _split_name(a["name"])[1]
        if len(sur) > 2 and re.search(rf"\b{re.escape(sur)}\b", text, re.IGNORECASE):
            out.append(f"ANONİMLİK: yazar soyadı '{sur}' metinde geçiyor (kendine atıf üçüncü şahısla yapılmalı)")
    for m in _SELF_REF.finditer(text):
        out.append(f"ANONİMLİK: kimlik ele veren ifade: '{m.group(0)}'")
    for aff in data["affiliations"]:
        org = aff.split(",")[-3 if aff.count(",") >= 2 else 0].strip()
        if len(org) > 6 and org.lower() in text.lower():
            out.append(f"ANONİMLİK: kurum adı '{org}' metinde geçiyor")
    return list(dict.fromkeys(out))


def _class_available(out: Path, cls: str | None) -> bool:
    if cls is None or (out / cls).is_file():
        return True
    if "/" in cls:
        return False
    kp = shutil.which("kpsewhich")
    if not kp:
        return False
    r = subprocess.run([kp, cls], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return bool(r.stdout.strip())


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)


def _latex_pdf(engine: str, tex_name: str, cwd: Path) -> tuple[bool, str]:
    exe = shutil.which(engine)
    if not exe:
        return False, f"{engine} bulunamadı"
    for _ in range(2):  # etiketler ve kaynaklar için iki geçiş
        r = _run([exe, "-interaction=nonstopmode", "-halt-on-error", tex_name], cwd)
        if r.returncode != 0:
            log = (cwd / Path(tex_name).with_suffix(".log"))
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
            errs = [ln for ln in tail if ln.startswith("!")][:3] or tail[-5:]
            return False, " | ".join(e.strip() for e in errs) + f" (ayrıntı: {log.name})"
    for ext in (".aux", ".log", ".out", ".spl", ".toc"):  # başarılı derlemenin artıkları
        (cwd / Path(tex_name).with_suffix(ext)).unlink(missing_ok=True)
    return True, ""


# ───────────── Ana işlem ─────────────

def export_submission(con: sqlite3.Connection, formats: list[str], out_root: str | Path, journal: str,
                      publisher: str, anonymous: bool, subdir: str = "") -> list[str]:
    pandoc = shutil.which("pandoc")
    if not pandoc:
        raise SystemExit("Pandoc bulunamadı: https://pandoc.org/installing.html")
    set_choices(con, journal, publisher, anonymous)
    data = load_authors(con)
    pub = PUBLISHERS[publisher]
    L = citation.lang(con)
    lab = _LABELS.get(L["key"], _LABELS["en"])
    out = Path(out_root) / publisher / subdir if subdir else Path(out_root) / publisher
    out.mkdir(parents=True, exist_ok=True)
    tpl_root = results.project_root(con) / "data" / "templates"
    tpl_dir = tpl_root / publisher
    if tpl_dir.is_dir():  # yayıncının resmi dosyaları (cls, bst, Definitions/ ...)
        for f in tpl_dir.rglob("*"):
            if f.is_file() and f.name != "reference.docx":
                dest = out / f.relative_to(tpl_dir)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, dest)

    def fig_path(src: str) -> str:
        p = Path(src)
        if p.is_file():
            (out / "figures").mkdir(exist_ok=True)
            shutil.copyfile(p, out / "figures" / p.name)
        return f"figures/{p.name}"

    warnings: list[str] = []
    files: list[str] = []
    notes: list[str] = []
    decl = "" if anonymous else _declarations_md(data, lab)
    if anonymous:
        decl = _declarations_md(data, lab, tuple(k for k in DECL_KEYS if k not in IDENTIFYING))
        warnings += anonymity_warnings(con, data)
        if any((data.get(k) or "").strip() for k in IDENTIFYING):
            notes.append("Anonim makale: teşekkür, finansman ve yazar katkıları yalnızca başlık sayfasında yer aldı.")
    p_style = citation.profile(con)
    fam = p_style["family"] if p_style else "author-date"
    if pub.get("csl") and (not p_style or p_style["csl"] != pub["csl"]):
        warnings.append(f"{pub['name']} genellikle '{pub['csl']}' atıf stilini ister; seçili stil: "
                        f"{p_style['name'] if p_style else 'yok'} (makale style {pub['csl']})")
    if pub.get("numeric") and fam != "numeric":
        warnings.append(f"{pub['name']} numaralı atıf ister; seçili stil {fam} (ör. makale style ieee)")
    if pub.get("abstract_max") and len(get_meta(con, "abstract").split()) > pub["abstract_max"]:
        warnings.append(f"{pub['name']}: özet {pub['abstract_max']} kelimeyi aşmamalı")
    if publisher == "mdpi" and not mdpi_key(journal)[1]:
        warnings.append(f"MDPI dergi anahtarı listede yok, '{mdpi_key(journal)[0]}' kullanıldı; "
                        "Definitions/mdpi.cls içindeki anahtarla karşılaştırın")

    csl, msg = ensure_csl(con)
    if msg:
        warnings.append(msg)
    cite = ["--citeproc", "--bibliography", "references.bib"] + (["--csl", str(Path(csl).resolve())] if csl else [])

    # Word: başlık + (anonim değilse) yazar bloğu + özet + gövde + beyanlar + kaynakça
    md, bib, w = build_sources(con, fig_path, author_block="" if anonymous else author_block_md(data, lab),
                               declarations=decl)
    warnings += w
    (out / "references.bib").write_text(bib, encoding="utf-8")
    (out / "manuscript.pandoc.md").write_text(md, encoding="utf-8")
    if "docx" in formats:
        ref = next((p for p in (tpl_dir / "reference.docx", tpl_root / "reference.docx") if p.is_file()), None)
        r = _run([pandoc, "manuscript.pandoc.md", *cite, "-o", "manuscript.docx"]
                 + (["--reference-doc", str(ref.resolve())] if ref else []), out)
        files.append("manuscript.docx" if r.returncode == 0 else f"manuscript.docx: HATA {r.stderr.strip()[-300:]}")

    # LaTeX/PDF: yayıncının sınıfıyla
    if "latex" in formats or "pdf" in formats:
        md_tex, _, _ = build_sources(con, fig_path, kw_in_abstract=False, declarations=decl, link_citations=False)
        (out / "manuscript.latex.md").write_text(md_tex, encoding="utf-8")
        tpl = out / f"{publisher}.pandoc-template.latex"
        tpl.write_text(latex_template(pandoc, publisher, None if anonymous else data, journal, L, fam),
                       encoding="utf-8")
        r = _run([pandoc, "manuscript.latex.md", *cite, "-s", "--template", tpl.name, "-V", "indent=true",
                  "-o", "manuscript.tex"], out)
        if r.returncode != 0:
            files.append(f"manuscript.tex: HATA {r.stderr.strip()[-400:]}")
        else:
            tex_path = out / "manuscript.tex"
            # Sınıfların natbib'iyle çakışmasın: kaynak girdileri düz liste öğesi olur (atıflar zaten metin)
            tex_path.write_text(re.sub(r"\\bibitem\[\\citeproctext\]\{[^}]*\}", r"\\item[]",
                                       tex_path.read_text(encoding="utf-8")), encoding="utf-8")
            files.append("manuscript.tex")
            if "pdf" in formats:
                if _class_available(out, pub["cls"]):
                    ok, err = _latex_pdf(pub["engine"], "manuscript.tex", out)
                    files.append("manuscript.pdf" if ok else f"manuscript.pdf: HATA {err}")
                else:
                    files.append(f"manuscript.pdf: ATLANDI ({pub['cls']} yok)")
                    notes.append(f"Sınıf dosyası eksik: {pub['cls']}. {pub['get']} → dosyaları "
                                 f"data/templates/{publisher}/ altına açıp export'u yeniden çalıştırın.")

    # Başlık sayfası ve kapak mektubu
    warnings += highlights_warnings(con, pub)
    docs = [("title_page", title_page_md(con, data, L, lab)),
            ("cover_letter", cover_letter_md(con, data, journal, anonymous, L, warnings))]
    hl_md = highlights_md(con, L, lab)
    if hl_md:
        docs.append(("highlights", hl_md))
    for name, text in docs:
        (out / f"{name}.md").write_text(text, encoding="utf-8")
        for fmt in ("docx", "pdf"):
            if fmt == "pdf" and "pdf" not in formats:
                continue
            extra = ["--pdf-engine=xelatex", "-V", "geometry:margin=2.5cm"] if fmt == "pdf" else []
            r = _run([pandoc, f"{name}.md", *extra, "-o", f"{name}.{fmt}"], out)
            files.append(f"{name}.{fmt}" if r.returncode == 0 else f"{name}.{fmt}: HATA {r.stderr.strip()[-300:]}")

    head = (f"Hedef dergi: {journal} | şablon: {pub['name']} | "
            f"{'ANONİM (çift kör)' if anonymous else 'yazar adlarıyla'} → {out}")
    upload = (["manuscript (anonim): manuscript.pdf / .docx / .tex + figures/", "title_page (ayrı dosya olarak)",
               "cover_letter"] if anonymous else ["manuscript.pdf / .docx / .tex + figures/", "cover_letter",
                                                  "title_page (dergi istiyorsa)"])
    if hl_md:
        upload.append("highlights (ayrı dosya; dergi istiyorsa)")
    report = ["# Başvuru paketi", "", head, "", "## Dosyalar", *[f"- {f}" for f in files], "",
              "## Yüklenecekler", *[f"- {u}" for u in upload]]
    if notes:
        report += ["", "## Notlar", *[f"- {n}" for n in notes]]
    if warnings:
        report += ["", "## Uyarılar", *[f"- {w}" for w in dict.fromkeys(warnings)]]
    (out / "HAZIRLIK.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    return [head, *[f"  {f}" for f in files], *[f"not: {n}" for n in notes],
            *[f"uyarı: {w}" for w in dict.fromkeys(warnings)], f"Ayrıntı: {out / 'HAZIRLIK.md'}"]
