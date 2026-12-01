"""Publisher templates supported by the submission export, and journal → publisher guessing."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Publisher:
    key: str                          # output folder export/<key>/
    name: str
    cls: str | None                   # LaTeX class path relative to the output folder (None: no extra files)
    engine: str                       # LaTeX engine for the PDF
    download_hint: str                # where to get the official class files (written to PREPARATION.md)
    csl: str | None = None            # recommended CSL style (warning when a different style is selected)
    numeric: bool = False             # numbered citations required
    abstract_max: int | None = None   # abstract word limit
    highlights_chars: int | None = None   # character limit per highlight


_SPRINGER_HINT = ("Springer Nature LaTeX template (sn-jnl.cls): https://www.springernature.com/gp/authors/"
                  "campaigns/latex-author-support")

PUBLISHERS: dict[str, Publisher] = {p.key: p for p in (
    Publisher("free-format", "Free format", None, "xelatex", "No extra files needed."),
    Publisher("elsevier", "Elsevier (elsarticle)", "elsarticle.cls", "pdflatex",
              "elsarticle ships with TeX Live/MiKTeX; otherwise install the 'elsarticle' package from CTAN.",
              highlights_chars=85),
    Publisher("springer", "Springer (Springer Nature sn-jnl)", "sn-jnl.cls", "pdflatex", _SPRINGER_HINT),
    Publisher("nature", "Nature (Springer Nature sn-jnl, sn-nature)", "sn-jnl.cls", "pdflatex",
              _SPRINGER_HINT + "  (Nature accepts any format at first submission)", csl="nature"),
    Publisher("scientific-reports", "Scientific Reports (wlscirep)", "wlscirep.cls", "pdflatex",
              "The official 'Scientific Reports' template on Overleaf (wlscirep.cls)", csl="nature",
              abstract_max=200),
    Publisher("mdpi", "MDPI", "Definitions/mdpi.cls", "pdflatex",
              "MDPI LaTeX template (with the Definitions/ folder): https://www.mdpi.com/authors/latex",
              numeric=True),
    Publisher("sage", "SAGE (sagej)", "sagej.cls", "pdflatex",
              "The official 'SAGE Journals' template on Overleaf (sagej.cls)"),
)}

# MDPI: journal name → class option (key in mdpi.cls). Names not listed are derived from the name, with a warning.
MDPI_JOURNAL_KEYS = {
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


def guess_publisher(journal: str) -> str | None:
    """Publisher key for unambiguous journal names, else None."""
    j = journal.strip().lower()
    if not j:
        return None
    if "scientific reports" in j:
        return "scientific-reports"
    if j == "nature" or j.startswith("nature "):
        return "nature"
    if j in MDPI_JOURNAL_KEYS:
        return "mdpi"
    return None


def mdpi_key(journal: str) -> tuple[str, bool]:
    """(class option, listed?) for an MDPI journal."""
    j = journal.strip().lower()
    if j in MDPI_JOURNAL_KEYS:
        return MDPI_JOURNAL_KEYS[j], True
    return re.sub(r"[^a-z]", "", j) or "journal", False


def get_publisher(key: str) -> Publisher:
    if key not in PUBLISHERS:
        raise ValueError(f"Unknown publisher: {key}. Options: {', '.join(PUBLISHERS)}")
    return PUBLISHERS[key]
