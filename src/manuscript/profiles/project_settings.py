"""User-chosen project settings as a whole: what is still missing, and the rules they add to role instructions."""

from __future__ import annotations

from manuscript.profiles import article_types
from manuscript.profiles.citation import budget_rule, current_style, max_refs, user_max_refs
from manuscript.profiles.language import current_language
from manuscript.profiles.literature_scope import load_scope
from manuscript.storage.database import Database

LITERATURE_ROLES = ("planner", "researcher")


def missing_settings(db: Database, literature: bool = False) -> list[str]:
    """Settings the user still has to choose. literature=True: a literature search also needs the scope and the
    reference cap. Language (English), style (IEEE) and article type (research) have defaults."""
    out = []
    if literature and load_scope(db) is None:
        out.append("literature scope: date range and access type (manuscript literature)")
    if literature and user_max_refs(db) is None:
        out.append("maximum number of references (manuscript literature --max-refs N)")
    return out


def role_rules(role: str, db: Database) -> str:
    """Language + citation-style (+ article type, literature scope) rules appended to a role's instructions
    (kept short: ~100-150 tokens)."""
    missing = missing_settings(db, literature=role in LITERATURE_ROLES)
    if missing and role == "planner":
        return (f"MISSING SETTINGS: {', '.join(missing)}. Do NOT START the plan; ask the user to choose these "
                "settings (language defaults to English, style to IEEE; other styles: APA, Nature, Vancouver, AMA, "
                "Chicago, Harvard, MLA; for the literature: start-end year "
                "and access type; the manuscript's maximum number of references).")
    style, lang = current_style(db), current_language(db)
    type_rule = article_types.rules_for(role, db)
    if role == "submission":  # the cover letter has no citations: language rule only
        return (f"MANUSCRIPT LANGUAGE: {lang.name}. Write the cover letter in this language, regardless of the "
                f"language of these instructions." + type_rule)
    scope = load_scope(db) if role in LITERATURE_ROLES else None
    extra = type_rule + (scope.prompt_rule() if scope else "")
    paren, narr = style.examples(lang)
    base = (f"MANUSCRIPT LANGUAGE: {lang.name}. Write the manuscript text, section titles, cards and glossary "
            f"terms in this language, regardless of the language of these instructions. CITATION STYLE: "
            f"{style.name} ({style.family}). Parenthetical: [N-0001] → {paren}. Narrative: @N-0001 → {narr}. "
            "NEVER type author names and years by hand; always use the tag.")
    lim = max_refs(db)
    if role == "planner":
        cap = (f" REFERENCE CAP: the manuscript contains at most {lim} references (user's choice). Distribute this "
               "budget across sections (state the approximate number of sources in each section's goal; the total "
               "must not exceed the cap) and open research tasks accordingly." + budget_rule(db)) if lim else ""
        return f"{base} Planning note: {style.planning}{cap}{extra}"
    if role == "researcher":
        return base + budget_rule(db) + extra
    if role == "writer":
        hint = (" In a numeric style do not build the sentence around the author name; foreground the finding."
                if style.is_numeric else
                " When comparing studies you may use narrative citations (@N-xxxx).")
        cap = f" The whole manuscript cites at most {lim} distinct references." if lim else ""
        return f"{base} Quotations: {style.quotes}{hint}{cap}{extra}"
    if role in ("copyeditor", "humanizer"):
        return (f"{base} Apply the spelling and academic-style rules of {lang.name}. Do not touch [N-xxxx] and "
                "@N-xxxx tags." + extra)
    return base + extra
