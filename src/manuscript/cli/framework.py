"""A small command framework: one `Command` class per subcommand, registered in a `CommandRegistry`.

Adding a command means writing a class with `@command` in a module of `manuscript.cli.commands`; nothing else
(no dispatcher) changes.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path
from typing import ClassVar

from manuscript.agents.roles import ROLES
from manuscript.cli.prompter import Prompter
from manuscript.cli.settings_wizard import SettingsWizard
from manuscript.mcp_server.tools import ADMIN, Toolbox
from manuscript.storage.database import Database
from manuscript.storage.legacy_migration import migrate_legacy_project


class CliContext:
    """What a command works with: the project database (opened lazily), the admin toolbox and the prompter."""

    def __init__(self, db_path: Path, prompter: Prompter | None = None):
        self.db_path = db_path
        self.prompter = prompter or Prompter()
        migrate_legacy_project(db_path)  # projects of the old releases are upgraded before anything opens them

    @cached_property
    def db(self) -> Database:
        return Database(self.db_path)

    @cached_property
    def toolbox(self) -> Toolbox:
        return Toolbox(self.db, ADMIN, assignable_roles=ROLES)

    @cached_property
    def settings(self) -> SettingsWizard:
        return SettingsWizard(self.db, self.prompter)

    def close(self) -> None:
        if "db" in self.__dict__:
            self.db.close()


class Command:
    """One subcommand: `configure` declares its arguments, `run` executes it."""

    name: ClassVar[str]
    help: ClassVar[str]

    def configure(self, parser: argparse.ArgumentParser) -> None:
        pass

    def run(self, args: argparse.Namespace, ctx: CliContext) -> None:
        raise NotImplementedError


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def register(self, cls: type[Command]) -> type[Command]:
        if cls.name in self._commands:
            raise RuntimeError(f"Command defined twice: {cls.name}")
        self._commands[cls.name] = cls()
        return cls

    def names(self) -> list[str]:
        return list(self._commands)

    def get(self, name: str) -> Command:
        return self._commands[name]

    def build_parser(self, prog: str = "manuscript") -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog=prog)
        parser.add_argument("--db", help="Database path (default: $MANUSCRIPT_DB or data/manuscript.db)")
        sub = parser.add_subparsers(dest="cmd", required=True)
        for cmd in self._commands.values():
            cmd.configure(sub.add_parser(cmd.name, help=cmd.help))
        return parser


REGISTRY = CommandRegistry()
command = REGISTRY.register


@contextmanager
def user_errors(hint: str = ""):
    """A ValueError raised by a service is the user's mistake: show it as the command's error message."""
    try:
        yield
    except ValueError as e:
        raise SystemExit(f"{e}{hint}") from None
