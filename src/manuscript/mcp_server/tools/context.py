"""What every tool group works with: the shared database and the role of the agent session."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from manuscript.mcp_server.services import current_round
from manuscript.storage.database import Database

ADMIN = "admin"


@dataclass(frozen=True)
class ToolContext:
    db: Database
    role: str = ADMIN
    # Roles a task may be assigned to (create_task); None: any role except admin
    assignable_roles: tuple[str, ...] | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == ADMIN

    def round(self) -> int:
        return current_round(self.db)

    def section(self, section_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM sections WHERE id=?", (section_id,)).fetchone()
        if not row:
            raise ValueError(f"No such section: {section_id}. See the ids with get_outline.")
        return row


class ToolGroup:
    """Base of the tool groups: public methods are MCP tools, their docstrings the tool descriptions."""

    def __init__(self, ctx: ToolContext):
        self.ctx = ctx

    @property
    def db(self) -> Database:
        return self.ctx.db
