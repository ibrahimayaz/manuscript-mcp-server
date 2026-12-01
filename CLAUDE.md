# manuscript — developer notes (for Claude)

Multi-agent paper writing system: shared SQLite state + role-based MCP server + a deterministic orchestrator that
spawns `claude -p` workers. The user documentation is `README.md` (~90 KB): **do not read it whole**; jump to a
heading with `grep -n "^#" README.md` and read only that section.

## Commands
- Tests: `.venv/Scripts/python.exe -m pytest -q` (~150 s, all must pass). Single file: `... -m pytest -q tests/test_x.py`
- CLI: `.venv/Scripts/python.exe -m manuscript <command>` (`status`, `run <stage> [--go]`, `auto`, `usage`, `roles`)
- Diagram: `.venv/Scripts/python.exe scripts/architecture_diagram.py` (update when roles/tools/stages change)

## Package map (src/manuscript/) — layers, low → high
| Package | Contents |
|---|---|
| `storage/` | `Database` (schema `SCHEMA`, `ADDED_COLUMNS` migration, `transaction()` = BEGIN IMMEDIATE, meta, `next_id`); `legacy_migration` (one-time upgrade of old `makale` projects) |
| `quality/` | model-free checks: `checks` (fact-check registry), `style`, `copyedit`, `humanizer` (signs of machine-written prose), `xref` (figures/tables/equations), `lexicons` (language-keyed word lists) |
| `profiles/` | language, citation style, article type, literature scope rules injected into prompts |
| `literature/`, `results/` | OpenAlex/Crossref/PDF ingest, screening, semantic search; the fixed `results/` folder importer |
| `experiment/` | AI engineer pipeline (`pipeline` state machine), `workspace` (app/), `runner`, `devices`, `app_template/paper_style.py` |
| `publishing/` | assembly, Pandoc export, submission package + publisher LaTeX templates, response to reviewers |
| `mcp_server/` | `tools/` (tool groups + `Toolbox`), `services` (domain logic shared with agents), `server` (builds the MCP server), `role` (`Role` dataclass) |
| `agents/` | `roles` (`ROLES`: tools, instructions, `task_instructions`, model, effort), `orchestrator`, `planning` (stage → jobs), `prompts`, `gates`, `jobs`, `claude_cli` (`claude -p` flags, `EFFORT_BY_KIND`, token accounting), `autopilot`, `mcp_session` |
| `cli/` | `Command` classes registered in `REGISTRY` (`commands/*`), `SettingsWizard`, `RoleConfigWriter` |
| `office/` | read-only 3D observer: `live` (state snapshot), `demo`, `server`, `system_monitor`, `web/index.html` |

## Rules and pitfalls
- **Language:** all code, identifiers, comments, prompts, messages and docs are English. Turkish appears only in
  the office UI (`office/web/index.html`, which maps English codes to Turkish labels) and in language-keyed
  resource data for Turkish-language manuscripts (`quality/lexicons.py`, `publishing/language_data.py`, ...).
- **Layering:** lower layers never import higher ones; no lazy imports to dodge cycles (only for heavy optional deps).
- **Dependency injection:** pass a `Database`; no module-level connection or role state.
- **New MCP tool:** a public method with a short docstring (= tool description) on the matching group in
  `mcp_server/tools/`, then add its name to the relevant roles in `agents/roles.py` (admin gets `ALL_TOOLS`).
  Blindness is enforced by the tool lists: never give reviewers card/outline/note tools. Update the tool counts in
  README (Architecture, Roles, Files) and the diagram.
- Tools return short text; JSON via `services.compact_json`. Long content goes to the database.
- **New column:** add it to `ADDED_COLUMNS` (as well as `SCHEMA`), otherwise old databases break. Values stored
  in the DB are English; a renamed persisted value needs an entry in `storage/legacy_migration.py`.
- Tests run in a temp dir (`conftest.py`: cwd, `results/`, semantic search off); use the `tools` fixture for a `Toolbox`.
- `claude` on Windows is `claude.CMD`: never pass inline JSON to the subprocess, write it to a file (`ClaudeCommand.mcp_config`).
- The `manuscript` MCP server is disabled in the main Claude Code session (`.claude/settings.local.json`); the admin role loads 100 tools.
