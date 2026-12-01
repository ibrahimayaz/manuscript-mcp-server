"""Context bundles: a task's opening reads in ONE tool call.

In a `claude -p` session every turn resends the whole context so far. Collecting the opening reads in one tool
cuts turns and tokens, and keeps the agent from skipping a read and writing with missing context.
"""

from __future__ import annotations

from manuscript.mcp_server.tools.context import ToolContext, ToolGroup
from manuscript.mcp_server.tools.issues import IssueTools
from manuscript.mcp_server.tools.language import ABSTRACT_TARGET, GlossaryTools, HumanizerTools
from manuscript.mcp_server.tools.notes import NoteTools
from manuscript.mcp_server.tools.objects import ObjectTools
from manuscript.mcp_server.tools.outline import OutlineTools, SectionTools
from manuscript.mcp_server.tools.project import ProjectTools
from manuscript.quality import checks


def _bundle(parts: list[tuple[str, str]]) -> str:
    return "\n\n".join(f"## {k}\n{v}" for k, v in parts if v)


class ContextTools(ToolGroup):
    def __init__(self, ctx: ToolContext, project: ProjectTools, outline: OutlineTools, sections: SectionTools,
                 notes: NoteTools, issues: IssueTools, glossary: GlossaryTools, objects: ObjectTools,
                 humanizer: HumanizerTools):
        super().__init__(ctx)
        self._project, self._outline, self._sections = project, outline, sections
        self._notes, self._issues, self._glossary, self._objects = notes, issues, glossary, objects
        self._humanizer = humanizer

    def get_write_context(self, section_id: str) -> str:
        """Opening reads for writing a section in ONE call: brief, style guide, glossary, the other sections' cards,
        the section (version + text), notes linked to it, figure/table/equation list. Do not call the get_* tools
        one by one."""
        self.ctx.section(section_id)
        others = [r["id"] for r in self.db.execute("SELECT id FROM sections WHERE id!=? ORDER BY ord", (section_id,))]
        return _bundle([
            ("brief", self._project.get_brief()), ("style guide", self._project.get_style_guide()),
            ("glossary", self._glossary.get_glossary()),
            ("cards of the other sections", self._outline.get_section_cards(others) if others else ""),
            ("section", self._sections.get_section(section_id)),
            ("notes linked to the section", self._notes.get_section_notes(section_id)),
            ("objects", self._objects.list_objects()),
        ])

    def get_revise_context(self, section_id: str) -> str:
        """Opening reads for a revision in ONE call: the section's open issues, the section (version + text) and the
        notes cited in the text. For a new source use search_notes."""
        s = self.ctx.section(section_id)
        return _bundle([("open issues", self._issues.get_issues_for_section(section_id)),
                        ("section", self._sections.get_section(section_id)),
                        ("cited notes", self._cited_notes(s["text"]))])

    def get_verify_context(self, section_id: str) -> str:
        """Opening reads for verification in ONE call: the section, the deterministic checks (run_checks) and the
        notes cited in the text (to compare claims with notes)."""
        s = self.ctx.section(section_id)
        return _bundle([("section", self._sections.get_section(section_id)),
                        ("checks", self._issues.run_checks(section_id)),
                        ("cited notes", self._cited_notes(s["text"]))])

    def get_copyedit_context(self, section_id: str) -> str:
        """Opening reads for copyediting in ONE call: style guide, glossary, lint findings and the section
        (version + text)."""
        self.ctx.section(section_id)
        return _bundle([("style guide", self._project.get_style_guide()), ("glossary", self._glossary.get_glossary()),
                        ("lint", self._glossary.lint_section(section_id)),
                        ("section", self._sections.get_section(section_id))])

    def get_humanize_context(self, section_id: str) -> str:
        """Opening reads for humanizing in ONE call: style guide, glossary, the humanizer scan and the text with its
        version. section_id: a section id or 'abstract'."""
        if section_id == ABSTRACT_TARGET:
            text = (f"version {self.db.get_meta('abstract_version', '0')}\n{self.db.get_meta('abstract')}")
        else:
            text = self._sections.get_section(section_id)
        return _bundle([("style guide", self._project.get_style_guide()), ("glossary", self._glossary.get_glossary()),
                        ("humanizer scan", self._humanizer.humanizer_scan(section_id)), ("text", text)])

    def _cited_notes(self, text: str) -> str:
        ids = sorted(set(checks.cited_ids(text)))
        return self._notes.get_notes(ids) if ids else "(no citations)"
