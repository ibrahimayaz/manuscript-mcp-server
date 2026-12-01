"""The CLI subcommands. Importing a module registers its `@command` classes (in this order on the help page)."""

from manuscript.cli.commands import project, settings, submission, servers  # noqa: F401
from manuscript.cli.commands import sources, writing, experiment, orchestration  # noqa: F401
