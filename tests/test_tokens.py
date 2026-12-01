"""Token savings: context bundles, task-specific instructions, effort and session accounting."""

import json

import pytest

from manuscript.agents.claude_cli import ClaudeCommand, effort_for
from manuscript.agents.jobs import Job, SessionUsage
from manuscript.agents.prompts import PROMPTS
from manuscript.agents.roles import ROLES
from manuscript.literature.ingest import SourceLibrary
from manuscript.mcp_server.server import SERVER_NAME, session_instructions
from manuscript.mcp_server.tools import Toolbox
from manuscript.profiles.project_settings import role_rules
from manuscript.storage.database import Database


@pytest.fixture
def tb(tmp_path):
    t = Toolbox(Database(tmp_path / "t.db"))
    t.set_brief(title="Test Manuscript", brief="Exercise and recovery")
    t.set_style_guide("Passive voice.")
    t.set_outline([
        {"id": "1", "title": "Introduction", "goal": "Introduce the problem", "target_words": 300},
        {"id": "2", "title": "Results", "goal": "Findings", "target_words": 500},
    ])
    SourceLibrary(t.db).add(title="A Study", authors="Smith, A.", year=2023, doi="10.1/x",
                            pages=["Introduction text.", "Results: 34% of participants improved after 12 weeks."])
    t.add_note("S-001", "34% of participants improved.", "34% of participants improved", page=2, sections=["2"])
    t.set_card("1", "Introduction card: problem statement.")
    t.write_section("2", "43% of participants improved [N-0001].", expected_version=0)
    return t


def test_write_context_bundles_opening_reads(tb):
    out = tb.get_write_context("2")
    for part in ("## brief", "Exercise", "## style guide", "Passive", "## cards of the other sections",
                 "Introduction card", "## section", '"version":1', "## notes linked to the section", "N-0001",
                 "## objects"):
        assert part in out, part
    assert "[2 Results]" not in out  # its own card is not repeated


def test_verify_context_has_checks_and_only_cited_notes(tb):
    out = tb.get_verify_context("2")
    assert "number_not_in_source" in out and "N-0001" in out and "43%" in out
    with pytest.raises(ValueError, match="No such section"):
        tb.get_verify_context("9")


def test_revise_and_copyedit_context(tb):
    tb.as_role("verifier").log_issue("2", "major", "number", "43 is wrong")
    out = tb.get_revise_context("2")
    assert "43 is wrong" in out and "## cited notes" in out and "N-0001" in out
    out = tb.get_copyedit_context("2")
    assert "## lint" in out and "## glossary" in out and "43%" in out


def test_bundles_are_on_the_right_roles_and_prompts():
    assert {"get_write_context", "get_revise_context"} <= set(ROLES["writer"].tools)
    assert "get_verify_context" in ROLES["verifier"].tools
    assert "get_copyedit_context" in ROLES["copyeditor"].tools
    assert "get_write_context('3')" in PROMPTS.build("write_section", "3")
    assert "get_verify_context('3')" in PROMPTS.build("verify", "3")
    assert "get_revise_context('3')" in PROMPTS.build("revise", "3")
    assert "get_copyedit_context('3')" in PROMPTS.build("copyedit", "3")


def test_task_instructions_are_shorter_and_replace_the_full_text(tmp_path):
    tb = Toolbox(Database(tmp_path / "s.db"))
    writer = ROLES["writer"]
    full, ti = writer.instructions, writer.task_instructions
    assert {"write_section", "abstract"} <= set(ti) and ti["write_section"] != ti["abstract"]
    for t in ti.values():
        assert len(t) < len(full)
    assert full in session_instructions(writer, tb)                       # manual session: full text
    assert full not in session_instructions(writer, tb, "write_section")
    assert ti["write_section"] in session_instructions(writer, tb, "write_section")
    assert role_rules("writer", tb.db) in session_instructions(writer, tb, "abstract")  # language rule still added
    responder = ROLES["responder"]
    parse = session_instructions(responder, tb, "respond_parse")
    assert responder.task_instructions["respond_parse"] in parse and responder.instructions not in parse
    assert responder.instructions in session_instructions(responder, tb, "respond")


def test_effort_per_role_and_kind():
    assert effort_for(Job("writer", "revise", "1", "x")) == "medium"
    assert effort_for(Job("responder", "respond_parse", "1", "x")) == "low"
    assert effort_for(Job("copyeditor", "copyedit", "1", "x")) == "medium"
    assert effort_for(Job("writer", "write_section", "1", "x")) is None   # quality work: default
    assert effort_for(Job("verifier", "verify", "1", "x")) is None        # haiku: no flag


def test_command_uses_task_config_and_effort(tmp_path):
    command = ClaudeCommand(root=tmp_path, executable="claude")
    (tmp_path / "roles").mkdir()
    for r in ("writer", "verifier"):
        (tmp_path / "roles" / f"{r}.json").write_text(json.dumps({"mcpServers": {SERVER_NAME: {
            "command": "py", "args": ["-m", "manuscript", "serve", "--role", r], "env": {}}}}), encoding="utf-8")
    cmd = command.build(Job("writer", "revise", "1", "x"), 1.0)
    cfg = cmd[cmd.index("--mcp-config") + 1]
    assert cfg.endswith("writer-revise.json")
    args = json.loads(open(cfg, encoding="utf-8").read())["mcpServers"][SERVER_NAME]["args"]
    assert args[-2:] == ["--task", "revise"]
    assert cmd[cmd.index("--effort") + 1] == "medium"
    assert cmd[cmd.index("--allowedTools") + 1] == f"mcp__{SERVER_NAME}"
    cmd = command.build(Job("verifier", "verify", "1", "x"), 1.0)  # no task instruction: the role config as is
    assert cmd[cmd.index("--mcp-config") + 1].endswith("verifier.json") and "--effort" not in cmd
    assert command.mcp_config(Job("writer", "cards", "1", "x")).name == "writer.json"


def test_session_tokens_and_usage_report(tb):
    out = {"total_cost_usd": 0.5, "num_turns": 4, "usage": {"input_tokens": 100, "output_tokens": 300,
                                                          "cache_read_input_tokens": 8000,
                                                          "cache_creation_input_tokens": 1900}}
    usage = SessionUsage.from_output(out)
    assert usage.tokens == (100, 300, 8000, 1900, 4) and usage.cost_usd == 0.5
    assert SessionUsage.from_output({}).tokens == (None, None, None, None, None)
    with tb.db.transaction():
        tb.db.execute("INSERT INTO usage(role, tool, in_chars, out_chars, cost_usd, in_tok, out_tok, cache_read, "
                      "cache_write, turns) VALUES('writer','session:write_section',0,0,?,?,?,?,?,?)",
                      (usage.cost_usd, *usage.tokens))
    rep = tb.usage_report()
    assert "SESSIONS" in rep and "write_section" in rep and "input     10000" in rep and "80%" in rep
    assert "avg turns  4.0" in rep and "total $0.5000" in rep
