"""Author information from authors.json in the project root.

Used only for the title page, the cover letter and (when not anonymous) the manuscript; agents never see
this file. A template is written on first use.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from manuscript.results import project_root
from manuscript.storage.database import Database

AUTHORS_FILE = "authors.json"
PLACEHOLDER_NAME = "First Last"
PLACEHOLDER_EMAIL_DOMAIN = "example."
DECLARATION_KEYS = ("funding", "conflicts", "acknowledgements", "author_contributions", "data_availability", "ethics")
IDENTIFYING_DECLARATIONS = ("acknowledgements", "author_contributions", "funding")  # left out of anonymous manuscripts

_TEMPLATE = {
    "_description": "Author information is used only for the title page, the cover letter and (when not anonymous) "
                    "the manuscript; agents never see this file. Each author's 'affiliations' lists positions in "
                    "the affiliations list (starting at 1). Empty declarations are left out of the output.",
    "authors": [{"name": PLACEHOLDER_NAME, "affiliations": [1], "email": "first.last@example.edu", "orcid": "",
                 "corresponding": True}],
    "affiliations": ["Department, Faculty, University, City, Country"],
    "running_title": "",
    **{k: "" for k in DECLARATION_KEYS},
}


def split_name(name: str) -> tuple[str, str]:
    """(given names, surname)."""
    parts = name.split()
    return (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else ("", name)


@dataclass(frozen=True)
class Author:
    name: str
    affiliations: tuple[int, ...]     # 1-based positions in AuthorInfo.affiliations
    email: str = ""
    orcid: str = ""
    corresponding: bool = False

    @property
    def given_names(self) -> str:
        return split_name(self.name)[0]

    @property
    def surname(self) -> str:
        return split_name(self.name)[1]

    @property
    def affiliation_marks(self) -> str:
        return ",".join(str(i) for i in self.affiliations)


@dataclass(frozen=True)
class AuthorInfo:
    authors: tuple[Author, ...]
    affiliations: tuple[str, ...]
    running_title: str = ""
    declarations: dict[str, str] | None = None

    @property
    def corresponding(self) -> Author:
        return next(a for a in self.authors if a.corresponding)

    @property
    def corresponding_affiliation(self) -> str:
        return self.affiliations[self.corresponding.affiliations[0] - 1]

    def declaration(self, key: str) -> str:
        return ((self.declarations or {}).get(key) or "").strip()


class AuthorRegistry:
    """Reads and validates authors.json next to the project's data/ folder."""

    def __init__(self, db: Database):
        self.path: Path = project_root(db) / AUTHORS_FILE

    def ensure_file(self) -> Path:
        if not self.path.exists():
            self.path.write_text(json.dumps(_TEMPLATE, indent=2, ensure_ascii=False), encoding="utf-8")
        return self.path

    def load(self) -> AuthorInfo:
        p = self.ensure_file()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError(f"Cannot read {p} (JSON error: {e}).")
        authors = data.get("authors") or []
        affs = data.get("affiliations") or []
        errs = []
        if not authors or any(a.get("name", "").strip() in ("", PLACEHOLDER_NAME) for a in authors):
            errs.append(f"fill in the author names (the template's '{PLACEHOLDER_NAME}' is still there)")
        for a in authors:
            if PLACEHOLDER_EMAIL_DOMAIN in a.get("email", ""):
                errs.append(f"{a.get('name')}: e-mail still as in the template")
            bad = [i for i in a.get("affiliations", []) if not (isinstance(i, int) and 1 <= i <= len(affs))]
            if bad or not a.get("affiliations"):
                errs.append(f"{a.get('name')}: invalid affiliation number {bad or '(empty)'}; must be 1..{len(affs)}")
        if errs:
            raise ValueError(f"{p} incomplete: " + "; ".join(errs))
        if not any(a.get("corresponding") for a in authors):
            authors[0]["corresponding"] = True
        info = AuthorInfo(
            authors=tuple(Author(name=a["name"], affiliations=tuple(a["affiliations"]), email=a.get("email", ""),
                                 orcid=a.get("orcid", ""), corresponding=bool(a.get("corresponding")))
                          for a in authors),
            affiliations=tuple(affs),
            running_title=data.get("running_title") or "",
            declarations={k: data.get(k) or "" for k in DECLARATION_KEYS})
        if not info.corresponding.email:
            raise ValueError(f"{p}: the corresponding author's ({info.corresponding.name}) e-mail is required.")
        return info
