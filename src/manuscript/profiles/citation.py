"""Citation styles and the reference budget.

The style is asked from the USER at project start (manuscript init / manuscript style) and drives planning,
writing, checks and output. Agents cannot change it.

Tags written by the author (style independent; changing the style never touches the text):
  [N-0001] or [N-0001, N-0002]  → parenthetical citation   (Kaya, 2022)   /  [3]
  @N-0001                        → narrative citation       Kaya (2022)    /  Kaya et al. [3]
Author names and years are NEVER typed by hand; the system renders them from the sources table.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from manuscript.profiles.language import Language
from manuscript.storage.database import Database


class CitationFamily(StrEnum):
    AUTHOR_DATE = "author-date"
    NUMERIC = "numeric"
    AUTHOR_PAGE = "author-page"


@dataclass(frozen=True)
class CitationStyle:
    key: str
    name: str
    csl: str                    # CSL style name or path of a custom .csl file
    family: CitationFamily
    parenthetical: str          # example of [N-0001]
    narrative: str              # example of @N-0001
    quotes: str                 # direct-quotation guidance
    planning: str               # planning guidance
    max_refs: int | None = None  # the style's own reference cap

    @property
    def is_numeric(self) -> bool:
        return self.family == CitationFamily.NUMERIC

    def examples(self, language: Language) -> tuple[str, str]:
        """(parenthetical, narrative) examples in the manuscript language."""
        def localize(s: str) -> str:
            return s.replace(" et al.", " " + language.et_al)
        return localize(self.parenthetical), localize(self.narrative)


STYLES: dict[str, CitationStyle] = {s.key: s for s in (
    CitationStyle("apa", "APA 7", "apa", CitationFamily.AUTHOR_DATE, "(Kaya, 2022)", "Kaya (2022)",
                  "Direct quotations are allowed; the system adds the page number (p. 14). Avoid quotations longer "
                  "than 40 words.",
                  "Social sciences/education/psychology. Comparing studies by author name in the literature section "
                  "is common (narrative citation)."),
    CitationStyle("ieee", "IEEE", "ieee", CitationFamily.NUMERIC, "[3]", "Kaya et al. [3]",
                  "Direct quotations are rare; paraphrase the finding.",
                  "Engineering/computing. Numbers follow order of first appearance; in the introduction related "
                  "studies are cited in groups ([1]-[4])."),
    CitationStyle("nature", "Nature", "nature", CitationFamily.NUMERIC, "superscript ³",
                  "Kaya et al.³",
                  "Do not use direct quotations; paraphrase.",
                  "Natural sciences. The number of references is limited (~50 per article): distribute sources "
                  "across sections carefully and pick the strongest 1-2 sources per claim. The text must be short "
                  "and dense.",
                  max_refs=50),
    CitationStyle("vancouver", "Vancouver", "vancouver", CitationFamily.NUMERIC, "(3)", "Kaya et al. (3)",
                  "Direct quotations are rare; paraphrase.",
                  "Medicine/health sciences. Numbers follow order of first appearance."),
    CitationStyle("ama", "AMA", "american-medical-association", CitationFamily.NUMERIC, "superscript ³",
                  "Kaya et al.³",
                  "Direct quotations are rare; paraphrase.",
                  "Medical journals (JAMA etc.)."),
    CitationStyle("chicago", "Chicago (author-date)", "chicago-author-date", CitationFamily.AUTHOR_DATE, "(Kaya 2022)",
                  "Kaya (2022)",
                  "Direct quotations are allowed; the system adds the page number.",
                  "History, social sciences."),
    CitationStyle("harvard", "Harvard", "harvard-cite-them-right", CitationFamily.AUTHOR_DATE, "(Kaya, 2022)",
                  "Kaya (2022)", "Direct quotations are allowed; the system adds the page number.",
                  "Business, social sciences."),
    CitationStyle("mla", "MLA 9", "modern-language-association", CitationFamily.AUTHOR_PAGE, "(Kaya 14)", "Kaya",
                  "Direct quotations are common; the system adds the page number.",
                  "Language, literature, humanities. Text interpretation and quotation dominate."),
)}
DEFAULT_STYLE = "ieee"


def custom_style(csl_path: str, family: str) -> CitationStyle:
    """A journal-specific .csl file; its family is chosen by the user."""
    fam = CitationFamily(family)
    numeric = fam == CitationFamily.NUMERIC
    return CitationStyle(csl_path, f"Custom ({csl_path})", csl_path, fam,
                         "[3]" if numeric else "(Kaya, 2022)", "Kaya et al. [3]" if numeric else "Kaya (2022)",
                         "Follow the journal's rules.", "Journal-specific style.")


def style_key(db: Database) -> str:
    """Chosen citation style; the default (IEEE) when none was chosen."""
    return db.get_meta("citation_style", "") or DEFAULT_STYLE


def style_chosen(db: Database) -> bool:
    return bool(db.get_meta("citation_style", ""))


def current_style(db: Database) -> CitationStyle:
    key = style_key(db)
    if key in STYLES:
        return STYLES[key]
    return custom_style(key, db.get_meta("citation_family", "numeric"))


# ───────────── Reference budget ─────────────

def user_max_refs(db: Database) -> int | None:
    """Maximum number of references chosen by the user (asked before planning)."""
    v = db.get_meta("max_refs", "")
    return int(v) if v else None


def max_refs(db: Database) -> int | None:
    """Effective cap: the smaller of the user's choice and the style's own cap (e.g. Nature 50)."""
    vals = [v for v in (user_max_refs(db), current_style(db).max_refs) if v]
    return min(vals) if vals else None


def ref_budget(db: Database) -> tuple[int, int | None]:
    """(registered sources, cap)."""
    return db.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"], max_refs(db)


def budget_rule(db: Database) -> str:
    used, lim = ref_budget(db)
    if lim is None:
        return ""
    left = max(0, lim - used)
    return (f" REFERENCE BUDGET: {used}/{lim} sources registered, {left} left. Once the cap is reached no new "
            "source can be added; first extract notes from existing sources, and add a new source only if it is "
            "really needed and the strongest candidate.")
