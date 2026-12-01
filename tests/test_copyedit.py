"""Copyediting: meaning protection, lint, glossary, the copyedit stage, role permissions."""

import asyncio
import json

import pytest

from manuscript.quality import copyedit as copyedit_rules

from manuscript.agents import orchestrator

from manuscript.storage.database import Database
from manuscript.agents.mcp_session import build_role_server

TEXT = ("Uyku süresi ile akademik başarı arasında pozitif bir ilişki bulunmuştur [N-0001]. "
        "Katılımcıların %34'ünde iyileşme gözlenmiştir [N-0002]. "
        "Bu bulgu, uykunun önemli olabileceğine işaret etmektedir.")


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}])
    tools.write_section("1", TEXT, expected_version=0)
    tools.bind(c, "copyeditor")
    return c


def patch(tools, old, new, v=1, sid="1"):
    return tools.copyedit_patch(sid, [{"old": old, "new": new}], expected_version=v)


# ───────────── Protected patch ─────────────

def test_pure_language_edit_is_applied(tools, con):
    out = patch(tools, "arasında pozitif bir ilişki bulunmuştur", "arasında olumlu yönde bir ilişki saptanmıştır")
    assert out == "ok v2: 1 patches"
    assert "olumlu yönde" in json.loads(tools.get_section("1"))["text"]


@pytest.mark.parametrize("old,new,what", [
    ("bulunmuştur [N-0001].", "bulunmuştur [N-0003].", "citations"),
    ("bulunmuştur [N-0001].", "bulunmuştur.", "citations"),
    ("%34'ünde", "%43'ünde", "numbers"),
    ("%34'ünde", "üçte birinde", "numbers"),
])
def test_protected_elements_cannot_change(tools, con, old, new, what):
    with pytest.raises(ValueError, match=what):
        patch(tools, old, new)
    assert json.loads(tools.get_section("1"))["version"] == 1  # nothing was applied


def test_decimal_and_percent_style_changes_are_allowed(tools, con):
    tools.bind(con, "admin")
    tools.write_section("2", "Etki büyüklüğü 0.42 ve oran 12% idi [N-0001].", expected_version=0)
    tools.bind(con, "copyeditor")
    assert patch(tools, "0.42 ve oran 12%", "0,42 ve oran %12", sid="2").startswith("ok")


def test_quote_and_needs_source_are_protected(tools, con):
    tools.bind(con, "admin")
    tools.write_section("2", "Yazarlar “belirgin bir artış” bildirir [N-0001]. Alan büyüyor [SOURCE NEEDED].",
                        expected_version=0)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="quotes"):
        patch(tools, "“belirgin bir artış”", "“kayda değer bir artış”", sid="2")
    with pytest.raises(ValueError, match=r"\[SOURCE NEEDED\]"):
        patch(tools, "Alan büyüyor [SOURCE NEEDED].", "Alan büyüyor.", sid="2")


def test_one_bad_patch_blocks_all(tools, con):
    with pytest.raises(ValueError, match="Patch 1"):
        tools.copyedit_patch("1", [
            {"old": "pozitif bir ilişki", "new": "olumlu bir ilişki"},
            {"old": "%34'ünde", "new": "%35'inde"},
        ], expected_version=1)
    assert "pozitif bir ilişki" in json.loads(tools.get_section("1"))["text"]


def test_meaning_change_is_applied_but_flagged_for_human(tools, con):
    out = patch(tools, "uykunun önemli olabileceğine işaret etmektedir", "uykunun önemli olduğunu kanıtlamaktadır")
    assert "meaning-risk record(s) for a human check: C-1" in out
    issues = tools.list_issues("meaning_risk")
    assert "C-1 [1]" in issues and "certainty 0→1" in issues and "hedging" in issues
    # A meaning risk does NOT go to the writer as a revision task (a human checks it)
    assert orchestrator.plan_stage(con, "revise") == []


def test_causal_upgrade_is_flagged():
    assert any(c.startswith("causality") for c in copyedit_rules.meaning_changes(
        "uyku ile başarı ilişkilidir", "uyku başarıya neden olur"))


# ───────────── Lint and glossary ─────────────

def test_glossary_variant_with_turkish_suffix(tools, con):
    tools.bind(con, "admin")
    tools.set_glossary_term("örneklem", ["örnek grub"], "APA Türkçe karşılığı")
    tools.write_section("2", "Örnek grubunda 120 kişi vardı [N-0001].", expected_version=0)
    assert "örneklem ← örnek grub  (APA Türkçe karşılığı)" in tools.get_glossary()
    out = tools.lint_section("2")
    assert "term" in out and "'örnek grub' occurs 1 time" in out and "'örneklem'" in out


def test_abbreviation_must_be_defined_on_first_use_across_sections(tools, con):
    tools.bind(con, "admin")
    tools.write_section("1", "Beden Kitle İndeksi (BKİ) ölçülmüştür [N-0001].", expected_version=1)
    tools.write_section("2", "BKİ ile uyku ilişkilidir [N-0001]. DSÖ önerileri incelenmiştir [N-0002].",
                        expected_version=0)
    out = tools.lint_section()
    assert "'BKİ'" not in out          # defined in section 1
    assert "[2] warning/abbreviation: 'DSÖ'" in out


def test_mixed_number_formats_and_spacing(tools, con):
    tools.bind(con, "admin")
    tools.write_section("2", "Oran %12,5 idi [N-0001]. Diğer oran 13.5% idi  [N-0002] .", expected_version=0)
    out = tools.lint_section()
    assert "mixed decimal separators" in out and "mixed percent formats" in out
    assert "double space: 1" in out and "space before punctuation: 1" in out


# ───────────── Stage and roles ─────────────

def test_copyedit_stage_requires_acceptance(tools, con):
    tools.bind(con, "admin")
    msg = orchestrator.run_stage(con, "copyedit", dry_run=True)
    assert "accept" in msg[0] and "--force" in msg[0]
    assert orchestrator.run_stage(con, "copyedit", dry_run=True, force=True)[0].startswith("[dry-run] copyeditor")
    tools.bind(con, "editor")
    tools.submit_decision("accept", "Dil düzeltimine geçilebilir.")
    jobs = orchestrator.plan_stage(con, "copyedit")
    assert orchestrator.copyedit_allowed(con) and [j.payload for j in jobs] == ["1"]  # empty section and missing abstract are skipped
    with con.transaction():
        con.set_meta("abstract", "Özet metni.")
    assert [j.payload for j in orchestrator.plan_stage(con, "copyedit")] == ["1", "abstract"]


def test_copyeditor_cannot_rewrite_or_touch_sources(tmp_path):
    server = build_role_server("copyeditor", str(tmp_path / "r.db"))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "copyedit_patch" in names and "lint_section" in names
    assert not names & {"write_section", "apply_patch", "add_note", "search_notes", "get_reviews"}


def test_language_edit_keeps_abstract_highlights_and_cover_current(tools, con):
    from manuscript.publishing.freshness import abstract_status, body_hash, highlights_status
    with con.transaction():  # abstract, highlights and cover letter written from this state of the body
        for k in ("abstract", "highlights", "cover_letter"):
            con.set_meta(k, '["x"]' if k == "highlights" else "x")
        for k in ("abstract_basis", "highlights_basis", "cover_letter_basis"):
            con.set_meta(k, body_hash(con))
    patch(tools, "arasında pozitif bir ilişki bulunmuştur", "arasında olumlu yönde bir ilişki saptanmıştır")
    assert abstract_status(con) == "current"
    assert highlights_status(con) == "current"
    assert con.get_meta("cover_letter_basis") == body_hash(con)
