"""Long-running servers: the MCP server of one role and the 3D office."""

from __future__ import annotations

from manuscript.agents import mcp_session
from manuscript.agents.roles import ROLES
from manuscript.cli.framework import CliContext, Command, command
from manuscript.office import server as office


@command
class ServeCommand(Command):
    name = "serve"
    help = "MCP server (stdio)"

    def configure(self, p):
        p.add_argument("--role", default="admin", choices=list(ROLES))
        p.add_argument("--task", help="Task kind (given by the orchestrator): the role's short instruction for that "
                                      "task is loaded")

    def run(self, a, ctx: CliContext):
        mcp_session.serve(a.role, str(ctx.db_path), a.task)


@command
class OfficeCommand(Command):
    name = "office"
    help = "3D office: watch the process live in the browser (read only; --demo: a sample process)"

    def configure(self, p):
        p.add_argument("--demo", action="store_true", help="Play a sample manuscript process without the database")
        p.add_argument("--port", type=int, default=8765)
        p.add_argument("--speed", type=float, default=1.0, help="Demo speed (2 = twice as fast)")
        p.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically")

    def run(self, a, ctx: CliContext):
        office.serve(ctx.db_path, port=a.port, demo=a.demo, speed=a.speed, open_browser=not a.no_browser)
