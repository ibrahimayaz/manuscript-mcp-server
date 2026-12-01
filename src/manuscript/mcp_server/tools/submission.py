"""Submission: the cover letter body (submission role).

The target journal, publisher template and anonymity are the USER's choices (manuscript submission / export); the
agent may read but not change them. Author names and contact details are never shown to the agent.
"""

from __future__ import annotations

import json
import re

from manuscript.mcp_server.services import compact_json, numbers_missing_from_body
from manuscript.mcp_server.tools.abstract import mentions_object
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.profiles import article_types
from manuscript.profiles.language import current_language
from manuscript.publishing import freshness
from manuscript.publishing.choices import SubmissionChoices
from manuscript.quality import checks
from manuscript.quality.lexicons import merged

COVER_MIN_WORDS, COVER_MAX_WORDS = 120, 450
MIN_PARAGRAPHS = 2

# Letter frame the system adds itself (salutation at the start of a line, closing anywhere), per language
COVER_SALUTATIONS = {
    "en": ("dear",), "tr": ("sayın",), "de": ("sehr geehrte",), "fr": ("madame", "monsieur"),
    "es": ("estimad[oa]",),
}
COVER_CLOSINGS = {
    "en": ("sincerely", "yours (faithfully|truly)", "best regards", "kind regards"),
    "tr": ("saygılarımızla", "saygılarımla"), "de": ("mit freundlichen",), "fr": ("cordialement",),
    "es": ("atentamente",),
}
_COVER_FRAME_RE = re.compile(
    rf"^\s*({'|'.join(merged(COVER_SALUTATIONS))})\b|\b({'|'.join(merged(COVER_CLOSINGS))})\b",
    re.IGNORECASE | re.MULTILINE)


class SubmissionTools(ToolGroup):
    def get_submission(self) -> str:
        """Submission info: target journal, publisher, anonymity, manuscript language and type, title, keywords,
        abstract and cover letter status. These choices are the user's; you cannot change them."""
        s = SubmissionChoices.load(self.db)
        p = article_types.current_type(self.db)
        return compact_json({
            "journal": s.journal, "publisher": s.publisher, "anonymous": s.anonymous,
            "language": current_language(self.db).name, "article_type": p.name if p else None,
            "title": self.db.get_meta("title"), "keywords": json.loads(self.db.get_meta("abstract_keywords", "[]")),
            "abstract_status": freshness.abstract_status(self.db),
            "cover_letter_status": freshness.cover_letter_status(self.db),
            "cover_letter_words": [COVER_MIN_WORDS, COVER_MAX_WORDS]})

    def get_cover_letter(self) -> str:
        """Cover letter body, version, status and the journal it was written for."""
        return compact_json({"text": self.db.get_meta("cover_letter"),
                             "version": int(self.db.get_meta("cover_letter_version", "0")),
                             "journal": self.db.get_meta("cover_letter_journal"),
                             "status": freshness.cover_letter_status(self.db)})

    def write_cover_letter(self, text: str, expected_version: int) -> str:
        """Write the BODY of the cover letter (in the manuscript language, 3-4 paragraphs separated by blank lines).
        Do NOT write the salutation ('Dear Editor'), closing/signature, author name or standard declarations
        (originality, not under consideration elsewhere, conflicts of interest): the system adds them. No citation
        [N-xxxx], data tag or table/figure mention. Every number must occur in the manuscript body. Do not invent
        facts about the journal you do not know (scope text, impact factor, papers it published)."""
        db = self.db
        s = SubmissionChoices.load(db)
        if not s.journal_chosen:
            raise ValueError("No target journal chosen: the user chooses it with 'manuscript submission'.")
        abstract = freshness.abstract_status(db)
        if abstract != freshness.Freshness.CURRENT:
            raise ValueError(f"Abstract {abstract}: the cover letter is written from the final paper "
                             "(run abstract first).")
        cur_v = int(db.get_meta("cover_letter_version", "0"))
        if cur_v != expected_version:
            raise ValueError(f"Version conflict: current is v{cur_v} (get_cover_letter).")
        text = text.strip()
        problems = []
        if checks.cited_ids(text) or checks.DATA_RE.search(text):
            problems.append("no citation or data tag")
        if mentions_object(text):
            problems.append("no table/figure/equation mention")
        if _COVER_FRAME_RE.search(text):
            problems.append("do not write a salutation/closing (the system adds them)")
        words = len(text.split())
        if not (COVER_MIN_WORDS <= words <= COVER_MAX_WORDS):
            problems.append(f"{words} words; must be {COVER_MIN_WORDS}-{COVER_MAX_WORDS}")
        if len([p for p in re.split(r"\n\s*\n", text) if p.strip()]) < MIN_PARAGRAPHS:
            problems.append(f"at least {MIN_PARAGRAPHS} paragraphs (separate them with a blank line)")
        missing = numbers_missing_from_body(db, text)
        if missing:
            problems.append("number(s) not in the manuscript body: " + ", ".join(missing))
        if problems:
            raise ValueError("Cover letter rejected: " + "; ".join(problems))
        with db.transaction():
            db.set_meta("cover_letter", text)
            db.set_meta("cover_letter_version", str(cur_v + 1))
            db.set_meta("cover_letter_basis", freshness.body_hash(db))
            db.set_meta("cover_letter_journal", s.journal)
        return f"ok: cover letter v{cur_v + 1} ({words} words, {s.journal})"
