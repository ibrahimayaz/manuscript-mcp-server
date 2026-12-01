"""Toolbox: builds every tool group for one (database, role) pair and indexes their tools by name."""

from __future__ import annotations

import inspect
from typing import Callable, Iterable

from manuscript.mcp_server.tools.abstract import AbstractTools, HighlightsTools
from manuscript.mcp_server.tools.bundles import ContextTools
from manuscript.mcp_server.tools.context import ADMIN, ToolContext, ToolGroup
from manuscript.mcp_server.tools.experiment import CodeReviewTools, ExperimentTools
from manuscript.mcp_server.tools.issues import IssueTools
from manuscript.mcp_server.tools.language import CopyeditTools, GlossaryTools, HumanizerTools
from manuscript.mcp_server.tools.notes import NoteTools
from manuscript.mcp_server.tools.objects import DatasetTools, ObjectTools
from manuscript.mcp_server.tools.outline import OutlineTools, SectionTools
from manuscript.mcp_server.tools.project import ProjectTools, UsageTools
from manuscript.mcp_server.tools.response import ResponseTools
from manuscript.mcp_server.tools.reviews import ManuscriptTools, ReviewTools
from manuscript.mcp_server.tools.sources import SourceTools
from manuscript.mcp_server.tools.submission import SubmissionTools
from manuscript.mcp_server.tools.tasks import TaskTools
from manuscript.storage.database import Database

Tool = Callable[..., str]


def _public_methods(group: ToolGroup) -> Iterable[tuple[str, Tool]]:
    for name, _ in inspect.getmembers(type(group), inspect.isfunction):
        if not name.startswith("_"):
            yield name, getattr(group, name)


class Toolbox:
    def __init__(self, db: Database, role: str = ADMIN, assignable_roles: Iterable[str] | None = None):
        self.context = ToolContext(db, role, None if assignable_roles is None else tuple(assignable_roles))
        ctx = self.context
        project, outline, sections = ProjectTools(ctx), OutlineTools(ctx), SectionTools(ctx)
        notes, issues, glossary, objects = NoteTools(ctx), IssueTools(ctx), GlossaryTools(ctx), ObjectTools(ctx)
        humanizer = HumanizerTools(ctx)
        self.groups: tuple[ToolGroup, ...] = (
            project, outline, sections, SourceTools(ctx), notes,
            ContextTools(ctx, project, outline, sections, notes, issues, glossary, objects, humanizer),
            TaskTools(ctx), issues, ManuscriptTools(ctx), ReviewTools(ctx), glossary, humanizer, CopyeditTools(ctx),
            AbstractTools(ctx), HighlightsTools(ctx), objects, DatasetTools(ctx), SubmissionTools(ctx),
            ResponseTools(ctx), ExperimentTools(ctx), CodeReviewTools(ctx), UsageTools(ctx),
        )
        self._tools: dict[str, Tool] = {}
        for group in self.groups:
            for name, method in _public_methods(group):
                if name in self._tools:
                    raise RuntimeError(f"Tool defined twice: {name}")
                self._tools[name] = method

    @property
    def db(self) -> Database:
        return self.context.db

    @property
    def role(self) -> str:
        return self.context.role

    def names(self) -> list[str]:
        return sorted(self._tools)

    def tool(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise KeyError(f"No such tool: {name}") from None

    def as_role(self, role: str) -> Toolbox:
        """The same database seen by another role's session."""
        return Toolbox(self.db, role, self.context.assignable_roles)

    def __getattr__(self, name: str) -> Tool:
        tools = self.__dict__.get("_tools")
        if tools is None or name not in tools:
            raise AttributeError(name)
        return tools[name]
