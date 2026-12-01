"""CLI framework: command registry, settings wizard, role configs and the legacy project upgrade."""

import json

import pytest

from manuscript.agents.roles import ROLES
from manuscript.cli.framework import REGISTRY
from manuscript.cli.main import main
from manuscript.cli.prompter import Prompter
from manuscript.cli.role_configs import RoleConfigWriter
from manuscript.cli.settings_wizard import SettingsWizard
from manuscript.storage.database import Database


def test_every_command_is_registered_once():
    names = REGISTRY.names()
    assert len(names) == len(set(names))
    assert {"init", "status", "run", "auto", "serve", "office", "app", "export", "response"} <= set(names)
    assert names[0] == "init"


def test_wizard_asks_with_injected_input(tmp_path):
    answers = iter(["2", "", "", "180", "4-6", "2012", "2022", "1", "40"])
    shown = []
    prompter = Prompter(ask=lambda _: next(answers), out=shown.append, interactive=True)
    db = Database(tmp_path / "w.db")
    msgs = SettingsWizard(db, prompter).run()
    assert msgs[0] == "Manuscript language: Türkçe"
    assert any(m.startswith("Citation style: IEEE") for m in msgs)
    assert "Abstract word limit: 180" in msgs and "Keyword count: 4-6" in msgs
    assert any("2012–2022" in m for m in msgs) and "Maximum number of references: 40" in msgs
    assert not any(m.startswith("NOT CHOSEN") for m in msgs)
    assert any("[default]" in line for line in shown)


def test_prompter_without_terminal_asks_nothing():
    p = Prompter(ask=lambda _: pytest.fail("asked"), interactive=False)
    assert p.choose("x?", [("a", "A")], "a") is None and p.text("y", "z") is None


def test_role_config_writer(tmp_path):
    paths = RoleConfigWriter(tmp_path / "data" / "manuscript.db", tmp_path).write()
    assert len(paths) == len(ROLES)
    entry = json.loads((tmp_path / "roles" / "writer.json").read_text("utf-8"))["mcpServers"]["manuscript"]
    assert entry["args"] == ["-m", "manuscript", "serve", "--role", "writer"]
    assert entry["env"]["MANUSCRIPT_DB"] == str(tmp_path / "data" / "manuscript.db")
    admin = json.loads((tmp_path / ".mcp.json").read_text("utf-8"))["mcpServers"]["manuscript"]
    assert admin["args"][-1] == "admin"


def test_command_on_legacy_project_upgrades_it_first(tmp_path, capsys):
    old = tmp_path / "data" / "makale.db"
    with Database(old) as db, db.transaction():
        db.set_meta("title", "Old project")
        db.execute("INSERT INTO screening(doi, title, decision) VALUES('10.1/x', 'X', 'dahil')")
    main(["--db", str(tmp_path / "data" / "manuscript.db"), "status"])
    assert "# Old project" in capsys.readouterr().out
    assert not old.exists()
    with Database(tmp_path / "data" / "manuscript.db") as db:
        assert db.execute("SELECT decision FROM screening").fetchone()["decision"] == "included"
