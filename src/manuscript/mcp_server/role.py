"""Role specification: which tools an agent session sees, its instructions and its model.

Blindness is enforced by the tool list, not by the prompt: a role only gets the tools it is allowed to use.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping


class ProjectRules(StrEnum):
    """Which user-chosen project rules are appended to the role's instructions at session start."""
    NONE = ""
    LANGUAGE = "language"   # manuscript language + citation style (+ article type, literature scope)
    REVIEW = "review"       # article-type rules for reviewers and the editor


@dataclass(frozen=True)
class Role:
    name: str
    model: str                                   # `claude --model` alias
    tools: tuple[str, ...]
    instructions: str
    task_instructions: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    effort: str | None = None                    # `claude --effort` (None: Claude Code default)
    builtin_tools: tuple[str, ...] = ()          # Claude Code file tools opened in addition to MCP tools
    project_rules: ProjectRules = ProjectRules.NONE

    def instructions_for(self, task: str | None) -> str:
        """Short task-specific instructions when the orchestrator defines them for this task kind."""
        return self.task_instructions.get(task or "", self.instructions)
