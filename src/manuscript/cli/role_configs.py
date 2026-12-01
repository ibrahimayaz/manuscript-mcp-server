"""Claude Code MCP configs, one per role: `claude --mcp-config roles/<role>.json --strict-mcp-config`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from manuscript.agents.roles import ROLES
from manuscript.mcp_server.server import SERVER_NAME
from manuscript.mcp_server.tools import ADMIN


class RoleConfigWriter:
    """Writes roles/<role>.json for every role and .mcp.json (admin) for a normal session in the project root."""

    def __init__(self, db_path: Path, root: Path = Path(".")):
        self.db_path = db_path
        self.root = root

    def server_entry(self, role: str) -> dict:
        return {
            "command": sys.executable,
            "args": ["-m", "manuscript", "serve", "--role", role],
            "env": {"MANUSCRIPT_DB": str(self.db_path), "PYTHONIOENCODING": "utf-8"},
        }

    def write(self) -> list[Path]:
        out_dir = self.root / "roles"
        out_dir.mkdir(exist_ok=True)
        paths = []
        for role in ROLES:
            p = out_dir / f"{role}.json"
            self._dump(p, self.server_entry(role))
            paths.append(p)
        self._dump(self.root / ".mcp.json", self.server_entry(ADMIN))
        return paths

    @staticmethod
    def _dump(path: Path, entry: dict) -> None:
        path.write_text(json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2, ensure_ascii=False),
                        encoding="utf-8")
