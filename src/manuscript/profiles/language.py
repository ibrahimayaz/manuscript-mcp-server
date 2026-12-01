"""Manuscript language: chosen by the USER (default English). Holds the localized words that the system itself
prints into the manuscript (author-list conjunction, 'et al.', reference heading, object labels ...)."""

from __future__ import annotations

from dataclasses import dataclass

from manuscript.storage.database import Database


@dataclass(frozen=True)
class Language:
    code: str
    name: str            # native name, shown to the user and in prompts
    pandoc: str          # Pandoc/BCP 47 tag
    and_word: str        # 'Kaya and Demir'
    et_al: str
    no_date: str
    references: str      # reference-list heading
    page: str            # page locator: 'p. 14'
    figure: str
    table: str
    equation: str
    abstract: str
    keywords: str

    def object_label(self, kind: str) -> str:
        """Label for a cross-referenced object kind ('fig', 'tbl', 'eq')."""
        return {"fig": self.figure, "tbl": self.table, "eq": self.equation}[kind]


LANGUAGES: dict[str, Language] = {lang.code: lang for lang in (
    Language("en", "English", "en-US", "and", "et al.", "n.d.", "References", "p.", "Figure", "Table", "Equation",
             "Abstract", "Keywords"),
    Language("tr", "Türkçe", "tr-TR", "ve", "vd.", "t.y.", "Kaynakça", "s.", "Şekil", "Tablo", "Denklem",
             "Özet", "Anahtar kelimeler"),
    Language("de", "Deutsch", "de-DE", "und", "u. a.", "o. J.", "Literatur", "S.", "Abbildung", "Tabelle",
             "Gleichung", "Zusammenfassung", "Schlüsselwörter"),
    Language("fr", "Français", "fr-FR", "et", "et al.", "s.d.", "Références", "p.", "Figure", "Tableau", "Équation",
             "Résumé", "Mots-clés"),
    Language("es", "Español", "es-ES", "y", "et al.", "s.f.", "Referencias", "p.", "Figura", "Tabla", "Ecuación",
             "Resumen", "Palabras clave"),
)}
DEFAULT_LANGUAGE = "en"


def language_code(db: Database) -> str:
    """Chosen manuscript language; the default (English) when none was chosen."""
    return db.get_meta("language", "") or DEFAULT_LANGUAGE


def language_chosen(db: Database) -> bool:
    return bool(db.get_meta("language", ""))


def current_language(db: Database) -> Language:
    return LANGUAGES[language_code(db)]
