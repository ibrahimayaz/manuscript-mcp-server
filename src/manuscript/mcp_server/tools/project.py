"""Project-level settings the agents read (brief, style guide, review criteria, language/citation style) and usage."""

from __future__ import annotations

from manuscript.mcp_server.services import compact_json
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.profiles.project_settings import role_rules

DEFAULT_REVIEW_CRITERIA = "(no criteria defined: originality, method, evidence-claim fit, literature, clarity)"


class ProjectTools(ToolGroup):
    def get_brief(self) -> str:
        """Paper title, aim (brief), target journal and review round."""
        return compact_json({"title": self.db.get_meta("title"), "brief": self.db.get_meta("brief"),
                             "journal": self.db.get_meta("journal"), "round": self.ctx.round()})

    def set_brief(self, title: str | None = None, brief: str | None = None, journal: str | None = None) -> str:
        """Update title / aim / target journal (fields not given stay unchanged)."""
        with self.db.transaction():
            for k, v in (("title", title), ("brief", brief), ("journal", journal)):
                if v is not None:
                    self.db.set_meta(k, v)
        return "ok"

    def get_style_guide(self) -> str:
        """Writing style guide."""
        return self.db.get_meta("style_guide", "(no style guide defined)")

    def set_style_guide(self, text: str) -> str:
        """Set the style guide."""
        with self.db.transaction():
            self.db.set_meta("style_guide", text)
        return "ok"

    def get_review_criteria(self) -> str:
        """Review criteria (journal-specific)."""
        return self.db.get_meta("review_criteria", DEFAULT_REVIEW_CRITERIA)

    def set_review_criteria(self, text: str) -> str:
        """Set the review criteria."""
        with self.db.transaction():
            self.db.set_meta("review_criteria", text)
        return "ok"

    def get_citation_style(self) -> str:
        """Manuscript language and citation style rules (the user's choice; agents cannot change them)."""
        return role_rules(self.ctx.role, self.db)


class UsageTools(ToolGroup):
    def usage_report(self) -> str:
        """Approximate token use per role and tool (characters/4) and session costs."""
        rows = self.db.execute(
            "SELECT role, tool, COUNT(*) AS n, SUM(in_chars) AS i, SUM(out_chars) AS o, SUM(cost_usd) AS usd "
            "FROM usage WHERE tool NOT LIKE 'session:%' GROUP BY role, tool ORDER BY o DESC").fetchall()
        tool_lines = [
            f"{r['role']:<10} {r['tool']:<28} {r['n']:>4}x  ~in {r['i'] // 4:>6} tok  ~out {r['o'] // 4:>7} tok"
            + (f"  ${r['usd']:.4f}" if r["usd"] else "")
            for r in rows
        ]
        # Sessions: real tokens reported by claude -p. Input = uncached + written to cache + read from cache.
        sess = self.db.execute(
            "SELECT role, substr(tool, 9) AS kind, COUNT(*) AS n, SUM(cost_usd) AS usd, AVG(turns) AS turns, "
            "SUM(COALESCE(in_tok,0) + COALESCE(cache_write,0) + COALESCE(cache_read,0)) AS i, "
            "SUM(COALESCE(cache_read,0)) AS cr, SUM(COALESCE(out_tok,0)) AS o "
            "FROM usage WHERE tool LIKE 'session:%' GROUP BY role, kind ORDER BY usd DESC").fetchall()
        sess_lines = [
            f"{r['role']:<10} {r['kind']:<20} {r['n']:>3}x  avg turns {r['turns'] or 0:>4.1f}  input {r['i']:>9}"
            f" (cache {100 * r['cr'] // r['i'] if r['i'] else 0:>2}%)  output {r['o']:>7}"
            + (f"  ${r['usd']:.4f}" if r["usd"] else "")
            for r in sess
        ]
        if sess_lines:
            total = sum(r["usd"] or 0 for r in sess)
            sess_lines = ["SESSIONS (real tokens)", *sess_lines, f"total ${total:.4f}"]
            if tool_lines:
                tool_lines = ["TOOLS (~characters/4)", *tool_lines]
        return "\n".join(sess_lines + ([""] if sess_lines and tool_lines else []) + tool_lines) or "(no records)"
