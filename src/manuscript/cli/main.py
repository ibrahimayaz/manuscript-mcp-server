"""Command line entry point: python -m manuscript <command>"""

from __future__ import annotations

import sys
from pathlib import Path

import manuscript.cli.commands  # noqa: F401  (registers the commands)
from manuscript.cli.framework import REGISTRY, CliContext
from manuscript.storage.database import default_db_path


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = REGISTRY.build_parser().parse_args(argv)
    ctx = CliContext(Path(args.db).resolve() if args.db else default_db_path())
    try:
        REGISTRY.get(args.cmd).run(args, ctx)
    finally:
        ctx.close()


if __name__ == "__main__":
    main()
