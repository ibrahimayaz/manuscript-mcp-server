import asyncio
import json

import pytest

from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.roles import ROLES
from manuscript.agents.mcp_session import build_role_server
from manuscript.mcp_server.tools import Toolbox


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_brief(title="Test Makalesi")
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "Problemi tanıt", "target_words": 300},
        {"id": "2", "title": "Bulgular", "goal": "Sonuçlar", "target_words": 500},
    ])
    SourceLibrary(c).add(title="Bir Çalışma", authors="Yılmaz, A.", year=2023, doi="10.1/x",
               pages=["Introduction text.", "Results: 34% of participants improved after 12 weeks."])
    return c


def test_note_with_real_quote_is_verified(tools, con):
    out = tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    assert out.startswith("N-0001") and "verified" in out


def test_fabricated_quote_is_rejected(tools, con):
    with pytest.raises(ValueError, match="rejected"):
        tools.add_note("S-001", "Uydurma", "78% of participants improved", page=2)


def test_search_notes_fts(tools, con):
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    assert "N-0001" in tools.search_notes("participants improved")


def test_write_section_version_conflict(tools, con):
    assert tools.write_section("1", "Metin.", expected_version=0) == "ok v1"
    with pytest.raises(ValueError, match="Version conflict"):
        tools.write_section("1", "Eski sürüme yazma.", expected_version=0)


def test_apply_patch_requires_unique_match(tools, con):
    tools.write_section("1", "Bir iki üç. Bir iki üç.", expected_version=0)
    with pytest.raises(ValueError, match="2 times"):
        tools.apply_patch("1", [{"old": "Bir iki", "new": "X"}], expected_version=1)
    assert tools.apply_patch("1", [{"old": "üç. Bir", "new": "üç! Bir"}], expected_version=1) == "ok v2"


def test_run_checks_flags_wrong_number(tools, con):
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    tools.write_section("2", "Katılımcıların %43'ü iyileşmiştir [N-0001].", expected_version=0)
    rep = json.loads(tools.run_checks("2"))
    assert rep["findings"][0]["kind"] == "number_not_in_source"


def test_task_claim_is_exclusive(tools, con):
    tools.create_task("writer", "write_section", "1")
    tools.bind(con, "writer")
    first = json.loads(tools.claim_task())
    assert first["payload"] == "1"
    assert tools.claim_task() == "(no tasks)"
    assert tools.submit_result(first["task_id"], "yazıldı") == "ok"


def test_assemble_builds_bibliography_from_notes(tools, con):
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    tools.write_section("2", "Katılımcıların %34'ü iyileşmiştir [N-0001].", expected_version=0)
    out = json.loads(tools.assemble_manuscript())
    text = tools.get_manuscript()
    assert out["version"] == 1
    assert "iyileşmiştir [1]." in text and "N-0001" not in text
    assert "[1] Yılmaz, A. (2023). Bir Çalışma. https://doi.org/10.1/x" in text


def test_review_flow_and_blindness(tools, con):
    tools.assemble_manuscript()
    report = {"decision": "major revision", "summary": "Yöntem zayıf.", "scores": {"overall": 4},
              "issues": [{"section": "2", "severity": "major", "kind": "methodology",
                          "text": "Kontrol grubu yok.", "suggestion": "Kısıt olarak belirt."}]}
    tools.bind(con, "reviewer1")
    assert "R1-1" in tools.submit_review(json.dumps(report, ensure_ascii=False))
    with pytest.raises(ValueError, match="already"):
        tools.submit_review(json.dumps(report, ensure_ascii=False))
    tools.bind(con, "reviewer2")
    assert tools.get_my_review(1) == "(no report)"  # cannot see the other reviewer's report
    tools.bind(con, "writer")
    assert "R1-1" in tools.get_issues_for_section("2")
    tools.bind(con, "editor")
    assert "reviewer1" in tools.get_reviews(1)
    assert tools.submit_decision("major revision", "Kontrol grubu kısıtını ekleyin.") == "ok round 1: major revision"
    assert json.loads(tools.get_brief())["round"] == 2


def test_role_tool_visibility(tmp_path):
    def names(role):
        server = build_role_server(role, str(tmp_path / f"{role}.db"))
        return {t.name for t in asyncio.run(server.list_tools())}

    rev = names("reviewer1")
    assert "submit_review" in rev
    assert not rev & {"get_reviews", "get_outline", "get_section_cards", "get_notes", "write_section"}
    writer = names("writer")
    assert "add_note" not in writer and "add_source_pdf" not in writer  # the writer cannot create sources
    assert "get_reviews" in names("editor")
    toolbox = Toolbox(Database(tmp_path / "all.db"))
    for role, spec in ROLES.items():
        for t in spec.tools:
            assert callable(toolbox.tool(t)), f"{role}: {t} is not defined"


def test_tool_calls_are_logged(tmp_path):
    server = build_role_server("writer", str(tmp_path / "u.db"))
    asyncio.run(server.call_tool("get_outline", {}))
    assert "get_outline" in Toolbox(Database(tmp_path / "u.db")).usage_report()


def test_create_task_rejects_unknown_role(con):
    tools = Toolbox(con, assignable_roles=ROLES)
    with pytest.raises(ValueError, match="Unknown role"):
        tools.create_task("arastirmaci", "research", "10.1/x")


def test_submit_result_only_by_owner_role(tools, con):
    tools.create_task("writer", "write_section", "1")
    tools.bind(con, "writer")
    tid = json.loads(tools.claim_task())["task_id"]
    tools.bind(con, "summarizer")
    with pytest.raises(ValueError, match="belongs to"):
        tools.submit_result(tid, "başkasının görevi")


def test_editor_dismissed_issue_skips_revision(tools, con):
    from manuscript.agents.orchestrator import plan_stage
    tools.bind(con, "verifier")
    iid = tools.log_issue("1", "minor", "style", "Gereksiz talep.")
    assert [j.payload for j in plan_stage(con, "revise")] == ["1"]
    tools.bind(con, "editor")
    with pytest.raises(ValueError, match="reason"):
        tools.dismiss_issue(iid, " ")
    assert tools.dismiss_issue(iid, "Kapsam dışı.") == "ok"
    assert plan_stage(con, "revise") == []
    row = con.execute("SELECT status, response FROM issues WHERE id=?", (iid,)).fetchone()
    assert (row["status"], row["response"]) == ("rejected", "Editor: Kapsam dışı.")
    assert "dismiss_issue" in ROLES["editor"].tools and "create_task" not in ROLES["editor"].tools


def test_research_stage_adopts_open_researcher_tasks(tools, con):
    from manuscript.agents.jobs import JobQueue
    from manuscript.agents.orchestrator import plan_stage
    tools.bind(con, "planner")
    tools.create_task("researcher", "research", "DOI: 10.9/abc")
    jobs = [j for j in plan_stage(con, "research") if j.adopted]
    assert len(jobs) == 1 and "10.9/abc" in jobs[0].prompt
    JobQueue(con).enqueue(jobs[0])
    row = con.execute("SELECT status, claimed_by FROM tasks WHERE id=?", (jobs[0].task_id,)).fetchone()
    assert (row["status"], row["claimed_by"]) == ("claimed", "orchestrator")
    assert not [j for j in plan_stage(con, "research") if j.adopted]  # not adopted twice


def test_verify_prompt_passes_section_id():
    from manuscript.agents.prompts import PROMPTS
    assert "set_section_status('2.1', 'checked')" in PROMPTS.build("verify", "2.1")


SRC_QUOTE = "Students who slept less than six hours showed markedly lower academic performance across all terms"


def _copy_con(tools, con):
    SourceLibrary(con).add(title="Uyku", authors="Kaya, B.", year=2022, doi="10.1/uyku", pages=[SRC_QUOTE + "."])
    tools.add_note("S-002", "Kısa uyku düşük başarıyla ilişkili.", SRC_QUOTE, page=1, sections=["1"])


def test_copied_source_sentence_is_error(tools, con):
    _copy_con(tools, con)
    tools.write_section("1", "Students who slept less than six hours showed markedly lower academic "
                             "performance [N-0001].", expected_version=0)
    kinds = [f["kind"] for f in json.loads(tools.run_checks("1"))["findings"]]
    assert "copied_from_source" in kinds


def test_uncited_copy_of_section_note_is_error(tools, con):
    _copy_con(tools, con)
    tools.write_section("1", "Students who slept less than six hours showed markedly lower academic "
                             "performance.", expected_version=0)
    kinds = [f["kind"] for f in json.loads(tools.run_checks("1"))["findings"]]
    assert "copied_from_source" in kinds


def test_paraphrase_and_marked_quote_are_allowed(tools, con):
    _copy_con(tools, con)
    tools.write_section("1", "Short sleep was associated with weaker grades [N-0001]. Kaya reported that "
                             "“students who slept less than six hours showed markedly lower academic performance” "
                             "[N-0001].", expected_version=0)
    kinds = [f["kind"] for f in json.loads(tools.run_checks("1"))["findings"]]
    assert "copied_from_source" not in kinds


def test_ai_statement_is_fixed_and_always_present():
    from manuscript.publishing.documents import declarations_markdown
    from manuscript.publishing.language_data import AI_STATEMENT
    md_tr = declarations_markdown({}, "tr")  # even if the authors give no declaration
    assert "Yapay zekâ kullanım beyanı" in md_tr and AI_STATEMENT["tr"] in md_tr
    assert AI_STATEMENT["tr"] == ("Yapay zekâ (Claude, Anthropic), dil düzeltimi ve LaTeX'e dönüşüm "
                                             "işlemlerinde kullanılmıştır. Tüm hesaplamalar yazarlar tarafından "
                                             "gerçekleştirilmiştir. Tüm sorumluluk kabul edilmektedir.")
    assert AI_STATEMENT["en"] == ("Artificial intelligence (Claude, Anthropic) was used for language "
                                             "editing and conversion to LaTeX. All calculations were performed by "
                                             "the authors. The authors accept full responsibility.")
    md_anon = declarations_markdown({"funding": "X"}, "en", keys=("ethics",))  # anonymous subset
    assert md_anon.rstrip().endswith(AI_STATEMENT["en"])
    # a field in authors.json cannot change the statement
    md = declarations_markdown({"ai_use": "Başka metin"}, "tr")
    assert "Başka metin" not in md


def _review(tools, reviewer: str, decision: str = "major revision") -> None:
    tools.bind(tools.db, reviewer)
    tools.submit_review(json.dumps({
        "decision": decision, "summary": "s",
        "scores": {"overall": 5, "soundness": 2, "contribution": 2, "clarity": 2},
        "issues": [{"section": "1", "severity": "major", "kind": "methodology", "text": "Eksik.", "suggestion": "Ekle."}]}))


def test_review_decide_revise_order_is_enforced(tools, con):
    from manuscript.agents.orchestrator import plan_stage, run_stage
    tools.write_section("1", "Giriş metni.", 0)
    assert "0/2 reviewer reports" in run_stage(con, "decide")[0]          # no decision without reports
    _review(tools, "reviewer1")
    assert [j.role for j in plan_stage(con, "review")] == ["reviewer2"]   # no session for a reviewer who already reported
    assert "1/2 reviewer reports" in run_stage(con, "decide")[0]
    _review(tools, "reviewer2")
    assert "awaiting the editor's decision" in run_stage(con, "revise")[0]   # nothing goes to the writer before the editor decides
    assert run_stage(con, "decide")[0].startswith("[dry-run] editor")
    tools.bind(con, "editor")
    tools.submit_decision("major revision", "Öncelik: 1")
    assert run_stage(con, "revise")[0].startswith("[dry-run] writer")  # new round: revision allowed
    assert run_stage(con, "review")[0].startswith("[dry-run] reviewer1")


def test_review_blocked_after_final_decision(tools, con):
    from manuscript.agents.orchestrator import run_stage
    tools.write_section("1", "Giriş metni.", 0)
    _review(tools, "reviewer1", "accept")
    _review(tools, "reviewer2", "accept")
    tools.bind(con, "editor")
    tools.submit_decision("accept", "Kabul.")
    assert "already decided" in run_stage(con, "review")[0]
    assert "nothing to do" in run_stage(con, "review", force=True)[0]   # both reports exist
