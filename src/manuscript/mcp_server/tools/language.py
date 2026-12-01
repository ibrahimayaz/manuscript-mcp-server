"""Language editing: glossary, model-free lint, the humanizer scan and protected language patches."""

from __future__ import annotations

import json

from manuscript.mcp_server.services import IssueKind, compact_json
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.publishing import freshness
from manuscript.quality import copyedit as copyedit_rules
from manuscript.quality import humanizer, style

ABSTRACT_TARGET = "abstract"
COPYEDIT_ISSUE_PREFIX = "C-"
# meaning-risk records of the language editors: who opened them is visible in the id
ISSUE_PREFIX_BY_ROLE = {"copyeditor": COPYEDIT_ISSUE_PREFIX, "humanizer": "H-"}
# Texts written from the body that a meaning-preserving copyedit does not make stale
_BASIS_KEYS = ("abstract_basis", "highlights_basis", "cover_letter_basis")


def apply_protected(text: str, patches: list[dict]) -> tuple[str, list[tuple[dict, list[str]]]]:
    """Apply protected patches; returns (new text, patches with a meaning risk). If a protected element changes,
    none is applied."""
    new, risky = text, []
    for i, p in enumerate(patches):
        n = new.count(p["old"])
        if n != 1:
            raise ValueError(f"Patch {i}: 'old' occurs {n} times in the text (must be 1). No patch was applied.")
        bad = copyedit_rules.invariant_violations(p["old"], p["new"])
        if bad:
            raise ValueError(f"Patch {i} rejected, protected elements changed: {', '.join(bad)}. "
                             "No patch was applied.")
        mc = copyedit_rules.meaning_changes(p["old"], p["new"])
        if mc:
            risky.append((p, mc))
        new = new.replace(p["old"], p["new"], 1)
    bad = copyedit_rules.invariant_violations(text, new)  # combined effect of the patches
    if bad:
        raise ValueError(f"Together the patches change {', '.join(bad)}. No patch was applied.")
    return new, risky


class GlossaryTools(ToolGroup):
    def get_glossary(self) -> str:
        """Term glossary: preferred term ← variants to avoid (note)."""
        rows = self.db.execute("SELECT * FROM glossary ORDER BY term").fetchall()
        return "\n".join(f"{r['term']} ← {', '.join(json.loads(r['avoid'])) or '-'}"
                         + (f"  ({r['note']})" if r["note"] else "") for r in rows) or "(glossary is empty)"

    def set_glossary_term(self, term: str, avoid: list[str], note: str = "") -> str:
        """Add/update a glossary term. avoid: variants to avoid. For languages with suffixes (e.g. Turkish) give the
        STEM so every inflected form is caught."""
        if not term.strip():
            raise ValueError("Empty term.")
        with self.db.transaction():
            self.db.execute("INSERT INTO glossary(term, avoid, note) VALUES(?,?,?) ON CONFLICT(term) DO UPDATE "
                            "SET avoid=excluded.avoid, note=excluded.note",
                            (term.strip(), compact_json([a.strip() for a in avoid if a.strip()]), note))
        return "ok"

    def delete_glossary_term(self, term: str) -> str:
        """Delete a glossary term."""
        with self.db.transaction():
            self.db.execute("DELETE FROM glossary WHERE term=?", (term,))
        return "ok"

    def lint_section(self, section_id: str | None = None) -> str:
        """Model-free language check: term outside the glossary, abbreviation not defined at first use or redefined,
        double space, mixed decimal/percent format, long sentence, assertive phrase, AI pattern, repetition. Without
        section_id the whole manuscript. The abbreviation check follows the manuscript order."""
        secs = [(r["id"], r["text"]) for r in self.db.execute("SELECT id, text FROM sections ORDER BY ord")]
        glossary = {r["term"]: json.loads(r["avoid"]) for r in self.db.execute("SELECT * FROM glossary ORDER BY term")}
        found = style.lint_sections(secs, glossary)
        if section_id is not None:
            self.ctx.section(section_id)
            found = [f for f in found if f["section"] in (section_id, "*")]
        return "\n".join(f"[{f['section']}] {f['severity']}/{f['kind']}: {f['detail']}" for f in found) or "(no issues)"


class HumanizerTools(ToolGroup):
    def humanizer_scan(self, id: str) -> str:
        """Model-free scan for signs of machine-written prose (humanizer patterns adapted to academic text): 'not X
        but Y' staging, closers that restate, inflated significance, -ing tails, borrowed authority without a
        citation, overused AI words, dashes, chatbot residue... id: section id or 'abstract'. Weak tells are listed
        only when the text shows another tell. Run it again after editing to see what survived."""
        if id == ABSTRACT_TARGET:
            text = self.db.get_meta("abstract")
            if not text:
                raise ValueError("The abstract has not been written yet.")
        else:
            text = self.ctx.section(id)["text"]
        return humanizer.report(text)


class CopyeditTools(ToolGroup):
    def copyedit_patch(self, id: str, patches: list[dict], expected_version: int) -> str:
        """Protected language patch (copyeditor, humanizer): [{"old":"...","new":"..."}]. id: section id or
        'abstract'. A patch may rewrite a whole sentence or paragraph.
        PROTECTED: if a patch changes a citation, number, quoted text, data/object tag or [SOURCE NEEDED], ALL
        patches are rejected. If wording that sets a claim's strength (causality, certainty, quantity, negation...)
        changes, the patch is applied but a 'meaning_risk' record is opened for a human check."""
        db = self.db
        with db.transaction():
            if id == ABSTRACT_TARGET:
                cur_v = int(db.get_meta("abstract_version", "0"))
                old_text = db.get_meta("abstract")
                if not old_text:
                    raise ValueError("The abstract has not been written yet.")
            else:
                s = self.ctx.section(id)
                cur_v, old_text = s["version"], s["text"]
            if cur_v != expected_version:
                raise ValueError(f"Version conflict: current is v{cur_v}.")
            body_before = freshness.body_hash(db)
            current = [k for k in _BASIS_KEYS if db.get_meta(k) == body_before]
            text, risky = apply_protected(old_text, patches)
            if id == ABSTRACT_TARGET:
                db.set_meta("abstract", text)
                db.set_meta("abstract_version", str(cur_v + 1))
            else:
                db.execute("UPDATE sections SET text=?, version=version+1 WHERE id=?", (text, id))
                # a meaning-preserving copyedit does not make the abstract, highlights or cover letter stale
                body_after = freshness.body_hash(db)
                for k in current:
                    db.set_meta(k, body_after)
            ids = []
            for p, mc in risky:
                iid = db.next_id("issues", ISSUE_PREFIX_BY_ROLE.get(self.ctx.role, COPYEDIT_ISSUE_PREFIX), 0)
                db.execute("INSERT INTO issues(id,section_id,origin,round,severity,kind,text) VALUES(?,?,?,?,?,?,?)",
                           (iid, id, self.ctx.role, self.ctx.round(), "minor", IssueKind.MEANING_RISK,
                            f"The language edit may have changed the meaning ({'; '.join(mc)}): "
                            f"“{p['old'][:150]}” → “{p['new'][:150]}”"))
                ids.append(iid)
        msg = f"ok v{expected_version + 1}: {len(patches)} patches"
        return msg + (f"; meaning-risk record(s) for a human check: {', '.join(ids)}" if ids else "")
