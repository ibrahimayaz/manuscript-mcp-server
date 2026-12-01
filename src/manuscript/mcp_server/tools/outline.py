"""Outline and section text: the plan of the paper and the versioned section bodies."""

from __future__ import annotations

from manuscript.mcp_server.services import SECTION_KINDS, compact_json, coverage_rows
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.profiles import article_types

CARD_MAX_CHARS = 600
SECTION_STATUSES = ("todo", "draft", "checked", "final")
_KIND_MARKERS = {kind: f" [{kind}]" for kind in SECTION_KINDS if kind}


def apply_patches(text: str, patches: list[dict]) -> str:
    """Apply [{"old","new"}] patches; every 'old' must occur exactly once, otherwise nothing is applied."""
    for i, p in enumerate(patches):
        n = text.count(p["old"])
        if n != 1:
            raise ValueError(f"Patch {i}: 'old' occurs {n} times in the text (must be 1). No patch was applied.")
        text = text.replace(p["old"], p["new"], 1)
    return text


class OutlineTools(ToolGroup):
    def get_outline(self) -> str:
        """Outline: one line per section 'id | title | status | version | words/target | goal'."""
        lines = []
        for s in self.db.execute("SELECT * FROM sections ORDER BY ord"):
            words = len(s["text"].split())
            lines.append(f"{s['id']} | {s['title']}{_KIND_MARKERS.get(s['kind'], '')} | {s['status']} | "
                         f"v{s['version']} | {words}/{s['target_words'] or '-'} | {s['goal']}")
        return "\n".join(lines) or "(outline is empty)"

    def set_outline(self, sections: list[dict]) -> str:
        """Set the outline. sections: [{"id":"1","title":"Introduction","goal":"...","target_words":400}, ...]
        Add "kind": "results" to the results section (its numbers come only from the user's data) and
        "kind": "methods" to the methods section; both are exempt from the per-section note quota (min_notes).
        "kind": "discussion" (discussion, conclusion, future work) and "kind": "introduction" set the writing order:
        the other sections first, then the discussion sections, the introduction last.
        Existing section texts are kept; a section that has text cannot be removed."""
        ids = [str(s["id"]) for s in sections]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate section id.")
        with self.db.transaction():
            for row in self.db.execute("SELECT id, text FROM sections").fetchall():
                if row["id"] not in ids:
                    if row["text"].strip():
                        raise ValueError(f"Section {row['id']} has text; it cannot be deleted.")
                    self.db.execute("DELETE FROM sections WHERE id=?", (row["id"],))
            for i, s in enumerate(sections):
                kind = s.get("kind") or ""
                if kind not in SECTION_KINDS:
                    raise ValueError("kind: " + " | ".join(repr(k) for k in SECTION_KINDS))
                self.db.execute(
                    "INSERT INTO sections(id, ord, title, goal, target_words, kind) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET ord=excluded.ord, title=excluded.title, "
                    "goal=excluded.goal, target_words=excluded.target_words, kind=excluded.kind",
                    (str(s["id"]), i, s["title"], s.get("goal", ""), s.get("target_words"), kind))
        return f"ok: {len(sections)} sections"

    def get_section_cards(self, ids: list[str] | None = None) -> str:
        """Section summary cards (instead of full texts; to see the other sections as context)."""
        rows = self.db.execute("SELECT id, title, card FROM sections ORDER BY ord").fetchall()
        if ids:
            rows = [r for r in rows if r["id"] in ids]
        return "\n".join(f"[{r['id']} {r['title']}] {r['card'] or '(no card)'}" for r in rows)

    def get_outline_template(self) -> str:
        """Suggested section skeleton for the article type (in the manuscript language, with target words).
        Can be passed to set_outline directly; add/split sections for the topic (e.g. thematic 4.1, 4.2 in a review)."""
        return compact_json(article_types.outline_template(self.db))

    def section_coverage(self) -> str:
        """Source coverage per section: linked notes, verified notes, distinct sources, full-text notes, notes cited
        in the text. Sections with fewer verified notes than the quota (min_notes) are MISSING. Results and methods
        sections (kind results/methods) are exempt from the quota."""
        rows = coverage_rows(self.db)
        if not rows:
            return "(outline is empty)"
        lines = ["section | notes | verified | sources | full-text | cited | status"]
        lines += [f"{r['id']} {r['title'][:30]} | {r['notes']} | {r['verified']} | {r['sources']} | "
                  f"{r['fulltext']} | {r['cited']} | "
                  f"{'exempt (results/methods)' if r['exempt'] else 'ok' if r['ok'] else f'MISSING (<{r['need']})'}"
                  for r in rows]
        weak = [r["id"] for r in rows if not r["ok"]]
        lines.append("missing sections: " + (", ".join(weak) if weak else "none"))
        return "\n".join(lines)


class SectionTools(ToolGroup):
    def get_section(self, id: str) -> str:
        """Full text and metadata of a section."""
        s = self.ctx.section(id)
        return compact_json({"id": s["id"], "title": s["title"], "goal": s["goal"], "target_words": s["target_words"],
                             "version": s["version"], "status": s["status"], "text": s["text"]})

    def write_section(self, id: str, text: str, expected_version: int) -> str:
        """Write the whole section text. expected_version must be the version from get_section (prevents
        overwriting another agent's change). Citation format: [N-0001] or [N-0001, N-0002]."""
        with self.db.transaction():
            self._check_version(id, expected_version)
            self.db.execute("UPDATE sections SET text=?, version=version+1, status='draft' WHERE id=?", (text, id))
        return f"ok v{expected_version + 1}"

    def apply_patch(self, id: str, patches: list[dict], expected_version: int) -> str:
        """Small change in a section: patches=[{"old":"...","new":"..."}]. Each 'old' must occur exactly once in
        the text. Costs far fewer tokens than rewriting the whole section."""
        with self.db.transaction():
            s = self._check_version(id, expected_version)
            text = apply_patches(s["text"], patches)
            self.db.execute("UPDATE sections SET text=?, version=version+1, status='draft' WHERE id=?", (text, id))
        return f"ok v{expected_version + 1}"

    def set_card(self, id: str, card: str) -> str:
        """Write the section summary card (≤600 characters): what it says, main sources, key terms."""
        if len(card) > CARD_MAX_CHARS:
            raise ValueError(f"Card has {len(card)} characters; at most {CARD_MAX_CHARS}.")
        with self.db.transaction():
            self.ctx.section(id)
            self.db.execute("UPDATE sections SET card=?, card_version=version WHERE id=?", (card, id))
        return "ok"

    def set_section_status(self, id: str, status: str) -> str:
        """Set the section status: todo | draft | checked | final."""
        if status not in SECTION_STATUSES:
            raise ValueError("Invalid status.")
        with self.db.transaction():
            self.ctx.section(id)
            self.db.execute("UPDATE sections SET status=? WHERE id=?", (status, id))
        return "ok"

    def _check_version(self, id: str, expected_version: int):
        s = self.ctx.section(id)
        if s["version"] != expected_version:
            raise ValueError(f"Version conflict: current is v{s['version']}. Re-read with get_section.")
        return s
