"""Project settings chosen by the user before planning: language, citation style, article type, abstract and keyword
limits, literature scope and the reference budget. Each value is given as a flag or asked on the terminal."""

from __future__ import annotations

from pathlib import Path

from manuscript.cli.prompter import Prompter
from manuscript.profiles import article_types, citation, language, literature_scope
from manuscript.profiles.article_types import ARTICLE_TYPES, DEFAULT_ARTICLE_TYPE
from manuscript.profiles.citation import DEFAULT_STYLE, STYLES, CitationFamily
from manuscript.profiles.language import DEFAULT_LANGUAGE, LANGUAGES
from manuscript.profiles.project_settings import missing_settings
from manuscript.storage.database import Database

CUSTOM_ACCESS = "custom"


def parse_years(text: str) -> tuple[int, int]:
    try:
        a, b = (int(x) for x in text.replace("–", "-").split("-"))
    except ValueError:
        raise SystemExit(f"The year range must be 'START-END', e.g. 2015-2025 (given: {text})")
    return a, b


def _int_answer(ans: str) -> int:
    try:
        return int(ans)
    except ValueError:
        raise SystemExit(f"A number was expected: {ans}")


def language_options() -> list[tuple[str, str]]:
    return [(k, v.name) for k, v in LANGUAGES.items()]


def style_options() -> list[tuple[str, str]]:
    return [(k, f"{v.name:<22} {v.family:<12} e.g. {v.parenthetical}") for k, v in STYLES.items()]


def type_options() -> list[tuple[str, str]]:
    return [(k, f"{v.name:<46} ~{v.words[0]}-{v.words[1]} words, {v.refs[0]}-{v.refs[1]} references")
            for k, v in ARTICLE_TYPES.items()]


class SettingsWizard:
    """`set_*` store a given value (and validate it); `choose_*` ask for a value that was not given."""

    def __init__(self, db: Database, prompter: Prompter | None = None):
        self.db = db
        self.prompter = prompter or Prompter()

    def _save(self, key: str, value: str) -> None:
        with self.db.transaction():
            self.db.set_meta(key, value)

    # ── setters ──
    def set_language(self, key: str) -> str:
        if key not in LANGUAGES:
            raise SystemExit(f"Unknown language: {key}. Options: {', '.join(LANGUAGES)}")
        written = self.db.execute("SELECT COUNT(*) AS n FROM sections WHERE trim(text)!=''").fetchone()["n"]
        self._save("language", key)
        msg = f"Manuscript language: {LANGUAGES[key].name}"
        if written:
            msg += (f"\n  WARNING: {written} sections are already written; changing the language does not translate "
                    "them. Have the sections rewritten.")
        return msg

    def set_style(self, key: str, family: str | None = None) -> str:
        if key not in STYLES and not key.endswith(".csl"):
            raise SystemExit(f"Unknown style: {key}. Options: {', '.join(STYLES)} or a .csl file")
        if key.endswith(".csl"):
            path = Path(key).resolve()
            if not path.is_file():
                raise SystemExit(f"No such CSL file: {path}")
            key = str(path)
            if family not in tuple(CitationFamily):
                raise SystemExit("For a custom CSL give --family numeric | author-date | author-page.")
        with self.db.transaction():
            self.db.set_meta("citation_style", key)
            if family:
                self.db.set_meta("citation_family", family)
        name = STYLES[key].name if key in STYLES else key
        return (f"Citation style: {name}. The [N-xxxx]/@N-xxxx tags in the text do not depend on the style; the change "
                "only affects the output and the writing rules of new sessions.")

    def set_type(self, key: str) -> str:
        if key not in ARTICLE_TYPES:
            raise SystemExit(f"Unknown article type: {key}. Options: {', '.join(ARTICLE_TYPES)}")
        self._save("article_type", key)
        t = ARTICLE_TYPES[key]
        return (f"Article type: {t.name} (typically {t.words[0]}-{t.words[1]} words, {t.refs[0]}-{t.refs[1]} "
                f"references; {t.min_notes} verified notes per section). Skeleton: manuscript outline-template")

    def set_abstract_words(self, n: int) -> str:
        if not 50 <= n <= 1000:
            raise SystemExit("The abstract word limit must be 50-1000.")
        self._save("abstract_words", str(n))
        return f"Abstract word limit: {n}"

    def set_keywords(self, text: str) -> str:
        t = str(text).replace("–", "-").replace(" ", "")
        try:
            lo, hi = (int(x) for x in t.split("-")) if "-" in t else (int(t), int(t))
        except ValueError:
            raise SystemExit(f"The keyword count must look like '3-5' or '5' (given: {text})")
        if not (1 <= lo <= hi <= 15):
            raise SystemExit("The keyword count must be within 1-15, with the minimum ≤ the maximum.")
        self._save("keywords_range", f"{lo}-{hi}")
        return f"Keyword count: {lo}-{hi}" if lo != hi else f"Keyword count: {lo}"

    def set_max_refs(self, n: int) -> str:
        if not 1 <= n <= 1000:
            raise SystemExit("The maximum number of references must be 1-1000.")
        self._save("max_refs", str(n))
        used, lim = citation.ref_budget(self.db)
        msg = f"Maximum number of references: {n}" + (
            f" (the citation style's limit makes the effective limit {lim})" if lim != n else "")
        if used > lim:
            msg += (f". WARNING: {used} references are already recorded; no new reference is added and the manuscript "
                    f"must cite at most {lim}")
        return msg

    # ── questions for values not given ──
    def choose_literature(self, years: str | None, access: str | None) -> str | None:
        """Literature year range and access types: what is not given is asked (without a terminal: left unchosen)."""
        p = self.prompter
        cur = literature_scope.load_scope(self.db)
        if years is None:
            y = literature_scope.this_year()
            if p.interactive:
                p.out("\nWhich years should the literature search cover?")
            start = p.text("  Start year", str(cur.year_from if cur else y - 10))
            end = p.text("  End year", str(cur.year_to if cur else y)) if start else None
            if not start or not end:
                return None
            years = f"{start}-{end}"
        if access is None:
            opts = [(k, s.label) for k, s in literature_scope.PRESETS.items()] + [(CUSTOM_ACCESS, "Custom choice")]
            access = p.choose("Which access types should sources be searched in?", opts, "all")
            if access is None:
                return None
            if access == CUSTOM_ACCESS:
                p.out("  Article level: " + "; ".join(f"{k} = {v}" for k, v in literature_scope.ACCESS_TYPES.items()))
                p.out("  Journal level (cannot be mixed with the article level): "
                      + "; ".join(f"{k} = {v}" for k, v in literature_scope.JOURNAL_TYPES.items()))
                access = p.text("  Choose, comma separated", "hybrid-journal,oa-journal")
                if access is None:
                    return None
        try:
            return literature_scope.save_scope(self.db, *parse_years(years), *literature_scope.parse_scope(access))
        except ValueError as e:
            raise SystemExit(str(e))

    def choose_max_refs(self, n: int | None) -> str | None:
        """Before planning: the most references the manuscript may have (sources are added up to this limit)."""
        if n is None:
            if citation.user_max_refs(self.db) is not None or not self.prompter.interactive:
                return None
            t = article_types.current_type(self.db)
            lo, hi = t.refs if t else (30, 60)
            ans = self.prompter.text(f"At most how many references should the manuscript have? (typically {lo}-{hi} "
                                     f"for {t.name if t else 'an article'}; the target journal's rule)", str(hi))
            if ans is None:
                return None
            n = _int_answer(ans)
        return self.set_max_refs(n)

    def choose_keywords(self, text: str | None) -> str | None:
        if text is None:
            if self.db.get_meta("keywords_range"):
                return None
            text = self.prompter.text("How many keywords? (a range 3-5 or one number 5; the target journal's rule)",
                                      "3-5")
            if text is None:
                return None
        return self.set_keywords(text)

    def choose_abstract_words(self, n: int | None) -> str | None:
        if n is None:
            if self.db.get_meta("abstract_words"):
                return None
            default = article_types.abstract_rules(self.db)["type_default_words"]
            ans = self.prompter.text("At most how many words should the abstract have? (the target journal's rule)",
                                     str(default))
            if ans is None:
                return None
            n = _int_answer(ans)
        return self.set_abstract_words(n)

    def run(self, language_key: str | None = None, style: str | None = None, years: str | None = None,
            access: str | None = None, article_type: str | None = None, abstract_words: int | None = None,
            keywords: str | None = None, max_refs: int | None = None) -> list[str]:
        """Every setting that was neither given nor chosen before is asked (Enter = default). Without a terminal the
        defaults of language, style and type are saved (English + IEEE + research article); the rest stays unchosen."""
        p = self.prompter
        msgs: list[str] = []
        lang = language_key or (None if language.language_chosen(self.db) else
                                p.choose("Manuscript language?", language_options(), DEFAULT_LANGUAGE)
                                or DEFAULT_LANGUAGE)
        if lang:
            msgs.append(self.set_language(lang))
        st = style or (None if citation.style_chosen(self.db) else
                       p.choose("Citation style? (planning follows it)", style_options(), DEFAULT_STYLE)
                       or DEFAULT_STYLE)
        if st:
            msgs.append(self.set_style(st))
        at = article_type or (None if article_types.type_chosen(self.db) else
                              p.choose("Article type? (skeleton, length and reference target follow it)",
                                       type_options(), DEFAULT_ARTICLE_TYPE) or DEFAULT_ARTICLE_TYPE)
        if at:
            msgs.append(self.set_type(at))
        steps = [lambda: self.choose_abstract_words(abstract_words), lambda: self.choose_keywords(keywords)]
        if years or access or literature_scope.load_scope(self.db) is None:
            steps.append(lambda: self.choose_literature(years, access))
        steps.append(lambda: self.choose_max_refs(max_refs))
        msgs += [m for step in steps if (m := step())]
        if miss := missing_settings(self.db, literature=True):
            msgs.append("NOT CHOSEN: " + ", ".join(miss) + " — the literature search starts after this choice.")
        return msgs
