"""MCP tools, grouped by responsibility. All return short text (token economy).

Each session runs with one role; which tools a role sees is defined in agents/roles.py. Blindness is enforced by
the tool list, not by the prompt.
"""

from manuscript.mcp_server.tools.context import ADMIN, ToolContext, ToolGroup
from manuscript.mcp_server.tools.toolbox import Tool, Toolbox

__all__ = ["ADMIN", "Tool", "ToolContext", "ToolGroup", "Toolbox"]
