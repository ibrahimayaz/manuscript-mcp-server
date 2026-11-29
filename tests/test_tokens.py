"""Token tasarrufu: bağlam paketleri, göreve özel talimat, effort ve oturum ölçümü."""

import json

import pytest

import makale.orchestrator as orch
from makale import tools
from makale.db import connect, tx
from makale.ingest import add_source
from makale.orchestrator import Job, command_for, effort_for, mcp_config_for, session_tokens
from makale.roles import ROLES
from makale.server import build_server


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_brief(title="Test Makalesi", brief="Egzersiz ve iyileşme")
    tools.set_style_guide("Edilgen çatı.")
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "Problemi tanıt", "target_words": 300},
        {"id": "2", "title": "Bulgular", "goal": "Sonuçlar", "target_words": 500},
    ])
    add_source(c, title="Bir Çalışma", authors="Yılmaz, A.", year=2023, doi="10.1/x",
               pages=["Introduction text.", "Results: 34% of participants improved after 12 weeks."])
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2, sections=["2"])
    tools.set_card("1", "Giriş kartı: problem tanımı.")
    tools.write_section("2", "Katılımcıların %43'ü iyileşmiştir [N-0001].", expected_version=0)
    return c


def test_write_context_bundles_opening_reads(con):
    out = tools.get_write_context("2")
    for part in ("## brief", "Egzersiz", "## stil rehberi", "Edilgen", "## diğer bölümlerin kartları",
                 "Giriş kartı", "## bölüm", '"version":1', "## bölüme bağlı notlar", "N-0001", "## nesneler"):
        assert part in out, part
    assert "[2 Bulgular]" not in out  # kendi kartı tekrar gelmez


def test_verify_context_has_checks_and_only_cited_notes(con):
    out = tools.get_verify_context("2")
    assert "number_not_in_source" in out and "N-0001" in out and "%43" in out
    with pytest.raises(ValueError, match="Bölüm yok"):
        tools.get_verify_context("9")


def test_revise_and_copyedit_context(con):
    tools.log_issue("2", "major", "sayı", "43 yanlış")
    out = tools.get_revise_context("2")
    assert "43 yanlış" in out and "## atıf yapılan notlar" in out and "N-0001" in out
    out = tools.get_copyedit_context("2")
    assert "## lint" in out and "## sözlük" in out and "%43" in out


def test_bundles_are_on_the_right_roles_and_prompts():
    assert {"get_write_context", "get_revise_context"} <= set(ROLES["writer"]["tools"])
    assert "get_verify_context" in ROLES["verifier"]["tools"]
    assert "get_copyedit_context" in ROLES["copyeditor"]["tools"]
    assert "get_write_context('3')" in orch._p_write("3")
    assert "get_verify_context('3')" in orch._p_verify("3")
    assert "get_revise_context('3')" in orch._p_revise("3")
    assert "get_copyedit_context('3')" in orch._p_copyedit("3")


def test_task_instructions_are_shorter_and_keep_core_rules(tmp_path):
    w = ROLES["writer"]
    full, ti = w["instructions"], w["task_instructions"]
    assert "ÖNE ÇIKANLAR" not in ti["write_section"] and "TABLO/ŞEKİL" in ti["write_section"]
    assert "TABLO/ŞEKİL" not in ti["abstract"] and "ÖNE ÇIKANLAR" in ti["abstract"]
    for t in ti.values():
        assert len(t) < len(full) and "KAPALI DÜNYA" in t and "AKADEMİK FİİL" in t
    db = str(tmp_path / "s.db")
    assert "ÖNE ÇIKANLAR" in build_server("writer", db).instructions  # elle oturum: tam metin
    assert "ÖNE ÇIKANLAR" not in build_server("writer", db, "write_section").instructions
    assert "MAKALE DİLİ" in build_server("writer", db, "abstract").instructions  # dil kuralı yine eklenir
    parse = build_server("responder", db, "respond_parse").instructions
    assert "AYIKLAMA" in parse and "YANIT ÜSLUBU" not in parse
    assert "YANIT ÜSLUBU" in build_server("responder", db, "respond").instructions


def test_effort_per_role_and_kind():
    assert effort_for(Job("writer", "revise", "1", "x")) == "medium"
    assert effort_for(Job("responder", "respond_parse", "1", "x")) == "low"
    assert effort_for(Job("copyeditor", "copyedit", "1", "x")) == "medium"
    assert effort_for(Job("writer", "write_section", "1", "x")) is None   # kalite işi: varsayılan
    assert effort_for(Job("verifier", "verify", "1", "x")) is None        # haiku: bayrak yok


def test_command_uses_task_config_and_effort(tmp_path, monkeypatch):
    monkeypatch.setattr(orch, "_claude", lambda: "claude")
    monkeypatch.setattr(orch, "ROOT", tmp_path)
    (tmp_path / "roles").mkdir()
    for r in ("writer", "verifier"):
        (tmp_path / "roles" / f"{r}.json").write_text(json.dumps({"mcpServers": {"makale": {
            "command": "py", "args": ["-m", "makale", "serve", "--role", r], "env": {}}}}), encoding="utf-8")
    cmd = command_for(Job("writer", "revise", "1", "x"), 1.0)
    cfg = cmd[cmd.index("--mcp-config") + 1]
    assert cfg.endswith("writer-revise.json")
    assert json.loads(open(cfg, encoding="utf-8").read())["mcpServers"]["makale"]["args"][-2:] == ["--task", "revise"]
    assert cmd[cmd.index("--effort") + 1] == "medium"
    cmd = command_for(Job("verifier", "verify", "1", "x"), 1.0)  # görev talimatı yok: rol config'i aynen
    assert cmd[cmd.index("--mcp-config") + 1].endswith("verifier.json") and "--effort" not in cmd
    assert mcp_config_for(Job("writer", "cards", "1", "x")).name == "writer.json"


def test_session_tokens_and_usage_report(con):
    out = {"total_cost_usd": 0.5, "num_turns": 4, "usage": {"input_tokens": 100, "output_tokens": 300,
                                                          "cache_read_input_tokens": 8000,
                                                          "cache_creation_input_tokens": 1900}}
    assert session_tokens(out) == (100, 300, 8000, 1900, 4)
    assert session_tokens({}) == (None, None, None, None, None)
    with tx(con):
        con.execute("INSERT INTO usage(role, tool, in_chars, out_chars, cost_usd, in_tok, out_tok, cache_read, "
                    "cache_write, turns) VALUES('writer','session:write_section',0,0,?,?,?,?,?,?)",
                    (0.5, *session_tokens(out)))
    rep = tools.usage_report()
    assert "OTURUMLAR" in rep and "write_section" in rep and "girdi     10000" in rep and "%80" in rep
    assert "tur ort  4.0" in rep and "toplam $0.5000" in rep
