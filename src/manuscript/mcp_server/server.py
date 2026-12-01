"""MCP server: publishes the subset of tools of one role.

Every Claude session starts its own stdio process with its role; all share the same SQLite file (WAL). Every tool
call is logged to the usage table.
"""

from __future__ import annotations

import functools
import inspect
import json

from mcp.server.mcpserver import MCPServer

from manuscript.mcp_server.role import ProjectRules, Role
from manuscript.mcp_server.tools import Tool, Toolbox
from manuscript.profiles import article_types
from manuscript.profiles.project_settings import role_rules

SERVER_NAME = "manuscript"
COMMON_RULES = (
    "Common rules: keep your answers short. Long content goes into the database, not the chat. "
    "When you finish a task, give a 1-3 sentence summary with submit_result."
)


def logged(toolbox: Toolbox, name: str, fn: Tool) -> Tool:
    """Wrap a tool so each call is recorded in `usage` (role, tool, characters in/out); keeps the MCP signature."""
    ctx = toolbox.context

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        out = fn(*args, **kwargs)
        try:
            in_chars = len(json.dumps(kwargs, ensure_ascii=False, default=str)) + sum(len(str(a)) for a in args)
            with ctx.db.transaction():
                ctx.db.execute("INSERT INTO usage(role, tool, in_chars, out_chars) VALUES(?,?,?,?)",
                               (ctx.role, name, in_chars, len(str(out))))
        except Exception:
            pass  # measuring must never break a tool
        return out

    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


def session_instructions(role: Role, toolbox: Toolbox, task: str | None = None) -> str:
    """Role (or task-specific) instructions + the user's current project rules + the common rules."""
    instructions = role.instructions_for(task)
    if role.project_rules is ProjectRules.LANGUAGE:
        # Language and citation style are the user's choice; every session takes the current setting at start.
        instructions += "\n" + role_rules(role.name, toolbox.db)
    elif role.project_rules is ProjectRules.REVIEW:
        instructions += article_types.rules_for(role.name, toolbox.db)
    return instructions + "\n" + COMMON_RULES


def build_server(role: Role, toolbox: Toolbox, task: str | None = None) -> MCPServer:
    """task: the orchestrator's task kind; if the role defines short instructions for it (task_instructions)
    those are loaded."""
    server = MCPServer(name=SERVER_NAME, instructions=session_instructions(role, toolbox, task))
    for name in role.tools:
        # structured_output=False: the result is sent once (as text) -> fewer tokens
        server.add_tool(logged(toolbox, name, toolbox.tool(name)), name=name, structured_output=False)
    return server
