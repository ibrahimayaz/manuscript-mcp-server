"""Starting the MCP server of one role's agent session (`manuscript serve --role <role>`)."""

from __future__ import annotations

from pathlib import Path

from mcp.server.mcpserver import MCPServer

from manuscript.agents.roles import ROLES
from manuscript.experiment.workspace import AppWorkspace
from manuscript.mcp_server.server import build_server
from manuscript.mcp_server.tools import Toolbox
from manuscript.results import ResultsFolder
from manuscript.storage.database import Database, default_db_path
from manuscript.storage.legacy_migration import migrate_legacy_project


def build_role_server(role: str, db_path: str | Path | None = None, task: str | None = None) -> MCPServer:
    if role not in ROLES:
        raise SystemExit(f"Unknown role: {role}. Options: {', '.join(ROLES)}")
    path = Path(db_path) if db_path else default_db_path()
    migrate_legacy_project(path)  # a project of the old releases is upgraded before it is opened
    db = Database(path)
    try:  # the session sees the current state of the fixed results folder
        ResultsFolder(db).sync()
        AppWorkspace(db).sync_to_datasets()
    except Exception:
        pass  # a broken file in the folder must not keep the server from starting; 'manuscript add-results' shows it
    return build_server(ROLES[role], Toolbox(db, role, assignable_roles=ROLES), task)


def serve(role: str, db_path: str | Path | None = None, task: str | None = None) -> None:
    build_role_server(role, db_path, task).run("stdio")
