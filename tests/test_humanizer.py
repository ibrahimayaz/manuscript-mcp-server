"""Humanizer: the model-free scan of machine-written prose, the role's tools and its place after acceptance."""

import asyncio
import json

import pytest

from manuscript.agents import orchestrator
from manuscript.agents.mcp_session import build_role_server
from manuscript.quality import humanizer
from manuscript.storage.database import Database

AI_TEXT = ("Sleep is not just a biological need, but a cornerstone of learning [N-0001]. Studies show that it plays "
           "a crucial role in memory. This highlights the importance of sleep.")


def numbers(found):
    return {f.tell.number for f in found}


def test_scan_finds_strong_tells_in_english_and_turkish():
    assert {1, 2, 13, 17} <= numbers(humanizer.scan(AI_TEXT))
    tr = ("Uyku sadece bir ihtiyaç değil, aynı zamanda öğrenmenin temelidir [N-0001]. Araştırmalar göstermektedir "
          "ki uyku önemli bir rol oynamaktadır.")
    assert {1, 13, 17} <= numbers(humanizer.scan(tr))


def test_scan_leaves_academic_conventions_alone():
    plain = ("Participants were randomly assigned to two groups [N-0001]. Sleep duration was associated with "
             "grades in 2015–2025 data (r = 0.42) [N-0002]. These results suggest a modest effect.")
    assert humanizer.scan(plain) == []          # passive voice, 'associated with', a numeric range, a hedge
    cited = "Studies show that sleep improves recall [N-0001, N-0002]."
    assert 17 not in numbers(humanizer.scan(cited))   # the crowd is cited


def test_weak_tells_need_company():
    one_dash = "The effect was large — about a third of the sample improved [N-0001]."
    assert humanizer.scan(one_dash) == []
    many = "The effect — large — held [N-0001]. It persisted — across groups — for weeks [N-0002]."
    assert numbers(humanizer.scan(many)) == {8}


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Introduction"}])
    tools.write_section("1", AI_TEXT, expected_version=0)
    tools.bind(c, "humanizer")
    return c


def test_humanizer_rewrites_with_protected_patches(tools, con):
    ctx = tools.get_humanize_context("1")
    assert "humanizer scan" in ctx and "§1 not X but Y" in ctx and '"version":1' in ctx.replace(" ", "")
    with pytest.raises(ValueError, match="citations"):
        tools.copyedit_patch("1", [{"old": "learning [N-0001].", "new": "learning."}], expected_version=1)
    out = tools.copyedit_patch("1", [
        {"old": "Sleep is not just a biological need, but a cornerstone of learning [N-0001].",
         "new": "Sleep supports learning [N-0001]."},
        {"old": " This highlights the importance of sleep.", "new": ""}], expected_version=1)
    assert out.startswith("ok v2")
    assert {1, 2} & numbers(humanizer.scan(json.loads(tools.get_section("1"))["text"])) == set()


def test_humanizer_meaning_risk_records_carry_its_prefix(tools, con):
    tools.bind(con, "admin")
    tools.write_section("1", "Sleep may improve memory [N-0001].", expected_version=1)
    tools.bind(con, "humanizer")
    out = tools.copyedit_patch("1", [{"old": "may improve", "new": "improves"}], expected_version=2)
    assert "H-1" in out


def test_humanize_stage_runs_after_accept_before_copyedit(tools, con):
    assert "accept" in orchestrator.run_stage(con, "humanize")[0]
    jobs = orchestrator.plan_stage(con, "humanize")
    assert [(j.role, j.payload) for j in jobs] == [("humanizer", "1")]
    assert "get_humanize_context('1')" in jobs[0].prompt


def test_humanizer_role_cannot_write_or_review(tmp_path):
    names = {t.name for t in asyncio.run(build_role_server("humanizer", str(tmp_path / "r.db")).list_tools())}
    assert {"humanizer_scan", "copyedit_patch", "get_humanize_context"} <= names
    assert not names & {"write_section", "apply_patch", "add_note", "search_notes", "submit_review", "log_issue"}
