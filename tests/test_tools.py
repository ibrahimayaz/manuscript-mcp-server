import asyncio
import json

import pytest

from makale import tools
from makale.db import connect
from makale.ingest import add_source
from makale.roles import ROLES
from makale.server import build_server


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_brief(title="Test Makalesi")
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "Problemi tanıt", "target_words": 300},
        {"id": "2", "title": "Bulgular", "goal": "Sonuçlar", "target_words": 500},
    ])
    add_source(c, title="Bir Çalışma", authors="Yılmaz, A.", year=2023, doi="10.1/x",
               pages=["Introduction text.", "Results: 34% of participants improved after 12 weeks."])
    return c


def test_note_with_real_quote_is_verified(con):
    out = tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    assert out.startswith("N-0001") and "doğrulandı" in out


def test_fabricated_quote_is_rejected(con):
    with pytest.raises(ValueError, match="reddedildi"):
        tools.add_note("S-001", "Uydurma", "78% of participants improved", page=2)


def test_search_notes_fts(con):
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    assert "N-0001" in tools.search_notes("participants improved")


def test_write_section_version_conflict(con):
    assert tools.write_section("1", "Metin.", expected_version=0) == "ok v1"
    with pytest.raises(ValueError, match="Sürüm çakışması"):
        tools.write_section("1", "Eski sürüme yazma.", expected_version=0)


def test_apply_patch_requires_unique_match(con):
    tools.write_section("1", "Bir iki üç. Bir iki üç.", expected_version=0)
    with pytest.raises(ValueError, match="2 kez"):
        tools.apply_patch("1", [{"old": "Bir iki", "new": "X"}], expected_version=1)
    assert tools.apply_patch("1", [{"old": "üç. Bir", "new": "üç! Bir"}], expected_version=1) == "ok v2"


def test_run_checks_flags_wrong_number(con):
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    tools.write_section("2", "Katılımcıların %43'ü iyileşmiştir [N-0001].", expected_version=0)
    rep = json.loads(tools.run_checks("2"))
    assert rep["findings"][0]["kind"] == "number_not_in_source"


def test_task_claim_is_exclusive(con):
    tools.create_task("writer", "write_section", "1")
    tools.bind(con, "writer")
    first = json.loads(tools.claim_task())
    assert first["payload"] == "1"
    assert tools.claim_task() == "(görev yok)"
    assert tools.submit_result(first["task_id"], "yazıldı") == "ok"


def test_assemble_builds_bibliography_from_notes(con):
    tools.add_note("S-001", "Katılımcıların %34'ü iyileşti.", "34% of participants improved", page=2)
    tools.write_section("2", "Katılımcıların %34'ü iyileşmiştir [N-0001].", expected_version=0)
    out = json.loads(tools.assemble_manuscript())
    text = tools.get_manuscript()
    assert out["version"] == 1
    assert "iyileşmiştir [1]." in text and "N-0001" not in text
    assert "[1] Yılmaz, A. (2023). Bir Çalışma. https://doi.org/10.1/x" in text


def test_review_flow_and_blindness(con):
    tools.assemble_manuscript()
    report = {"decision": "büyük revizyon", "summary": "Yöntem zayıf.", "scores": {"overall": 4},
              "issues": [{"section": "2", "severity": "major", "kind": "metodoloji",
                          "text": "Kontrol grubu yok.", "suggestion": "Kısıt olarak belirt."}]}
    tools.bind(con, "reviewer1")
    assert "R1-1" in tools.submit_review(json.dumps(report, ensure_ascii=False))
    with pytest.raises(ValueError, match="zaten"):
        tools.submit_review(json.dumps(report, ensure_ascii=False))
    tools.bind(con, "reviewer2")
    assert tools.get_my_review(1) == "(rapor yok)"  # diğer hakemin raporunu göremez
    tools.bind(con, "writer")
    assert "R1-1" in tools.get_issues_for_section("2")
    tools.bind(con, "editor")
    assert "reviewer1" in tools.get_reviews(1)
    assert tools.submit_decision("büyük revizyon", "Kontrol grubu kısıtını ekleyin.") == "ok tur 1: büyük revizyon"
    assert json.loads(tools.get_brief())["round"] == 2


def test_role_tool_visibility(tmp_path):
    def names(role):
        server = build_server(role, str(tmp_path / f"{role}.db"))
        return {t.name for t in asyncio.run(server.list_tools())}

    rev = names("reviewer1")
    assert "submit_review" in rev
    assert not rev & {"get_reviews", "get_outline", "get_section_cards", "get_notes", "write_section"}
    writer = names("writer")
    assert "add_note" not in writer and "add_source_pdf" not in writer  # yazar kaynak üretemez
    assert "get_reviews" in names("editor")
    for role, spec in ROLES.items():
        for t in spec["tools"]:
            assert hasattr(tools, t), f"{role}: {t} tanımlı değil"


def test_tool_calls_are_logged(tmp_path):
    server = build_server("writer", str(tmp_path / "u.db"))
    asyncio.run(server.call_tool("get_outline", {}))
    assert "get_outline" in tools.usage_report()


def test_create_task_rejects_unknown_role(con):
    with pytest.raises(ValueError, match="Bilinmeyen rol"):
        tools.create_task("arastirmaci", "research", "10.1/x")


def test_submit_result_only_by_owner_role(con):
    tools.create_task("writer", "write_section", "1")
    tools.bind(con, "writer")
    tid = json.loads(tools.claim_task())["task_id"]
    tools.bind(con, "summarizer")
    with pytest.raises(ValueError, match="rolüne ait"):
        tools.submit_result(tid, "başkasının görevi")


def test_editor_dismissed_issue_skips_revision(con):
    from makale.orchestrator import plan_stage
    tools.bind(con, "verifier")
    iid = tools.log_issue("1", "minor", "üslup", "Gereksiz talep.")
    assert [j.payload for j in plan_stage(con, "revise")] == ["1"]
    tools.bind(con, "editor")
    with pytest.raises(ValueError, match="gerekçe"):
        tools.dismiss_issue(iid, " ")
    assert tools.dismiss_issue(iid, "Kapsam dışı.") == "ok"
    assert plan_stage(con, "revise") == []
    row = con.execute("SELECT status, response FROM issues WHERE id=?", (iid,)).fetchone()
    assert (row["status"], row["response"]) == ("rejected", "Editör: Kapsam dışı.")
    assert "dismiss_issue" in ROLES["editor"]["tools"] and "create_task" not in ROLES["editor"]["tools"]


def test_research_stage_adopts_open_researcher_tasks(con):
    from makale.orchestrator import _enqueue, plan_stage
    tools.bind(con, "planner")
    tools.create_task("researcher", "research", "DOI: 10.9/abc")
    jobs = [j for j in plan_stage(con, "research") if j.adopted]
    assert len(jobs) == 1 and "10.9/abc" in jobs[0].prompt
    _enqueue(con, jobs[0])
    row = con.execute("SELECT status, claimed_by FROM tasks WHERE id=?", (jobs[0].task_id,)).fetchone()
    assert (row["status"], row["claimed_by"]) == ("claimed", "orchestrator")
    assert not [j for j in plan_stage(con, "research") if j.adopted]  # iki kez üstlenilmez


def test_verify_prompt_passes_section_id():
    from makale.orchestrator import _p_verify
    assert "set_section_status('2.1', 'checked')" in _p_verify("2.1")


SRC_QUOTE = "Students who slept less than six hours showed markedly lower academic performance across all terms"


def _copy_con(con):
    add_source(con, title="Uyku", authors="Kaya, B.", year=2022, doi="10.1/uyku", pages=[SRC_QUOTE + "."])
    tools.add_note("S-002", "Kısa uyku düşük başarıyla ilişkili.", SRC_QUOTE, page=1, sections=["1"])


def test_copied_source_sentence_is_error(con):
    _copy_con(con)
    tools.write_section("1", "Students who slept less than six hours showed markedly lower academic "
                             "performance [N-0001].", expected_version=0)
    kinds = [f["kind"] for f in json.loads(tools.run_checks("1"))["findings"]]
    assert "kaynaktan_kopya" in kinds


def test_uncited_copy_of_section_note_is_error(con):
    _copy_con(con)
    tools.write_section("1", "Students who slept less than six hours showed markedly lower academic "
                             "performance.", expected_version=0)
    kinds = [f["kind"] for f in json.loads(tools.run_checks("1"))["findings"]]
    assert "kaynaktan_kopya" in kinds


def test_paraphrase_and_marked_quote_are_allowed(con):
    _copy_con(con)
    tools.write_section("1", "Short sleep was associated with weaker grades [N-0001]. Kaya reported that "
                             "“students who slept less than six hours showed markedly lower academic performance” "
                             "[N-0001].", expected_version=0)
    kinds = [f["kind"] for f in json.loads(tools.run_checks("1"))["findings"]]
    assert "kaynaktan_kopya" not in kinds


def test_ai_statement_is_fixed_and_always_present():
    from makale import submission
    tr, en = submission._LABELS["tr"], submission._LABELS["en"]
    md_tr = submission._declarations_md({}, tr)  # yazar hiçbir beyan girmese de
    assert "Yapay zekâ kullanım beyanı" in md_tr and submission.AI_STATEMENT["tr"] in md_tr
    assert submission.AI_STATEMENT["tr"] == ("Yapay zekâ (Claude, Anthropic), dil düzeltimi ve LaTeX'e dönüşüm "
                                             "işlemlerinde kullanılmıştır. Tüm hesaplamalar yazarlar tarafından "
                                             "gerçekleştirilmiştir. Tüm sorumluluk kabul edilmektedir.")
    assert submission.AI_STATEMENT["en"] == ("Artificial intelligence (Claude, Anthropic) was used for language "
                                             "editing and conversion to LaTeX. All calculations were performed by "
                                             "the authors. The authors accept full responsibility.")
    md_anon = submission._declarations_md({"funding": "X"}, en, only=("ethics",))  # anonim alt küme
    assert md_anon.rstrip().endswith(submission.AI_STATEMENT["en"])
    # yazarlar.json'daki bir alan beyanı değiştiremez
    md = submission._declarations_md({"ai_use": "Başka metin"}, tr)
    assert "Başka metin" not in md


def _review(reviewer: str, decision: str = "büyük revizyon") -> None:
    tools.bind(tools.con(), reviewer)
    tools.submit_review(json.dumps({
        "decision": decision, "summary": "s",
        "scores": {"overall": 5, "soundness": 2, "contribution": 2, "clarity": 2},
        "issues": [{"section": "1", "severity": "major", "kind": "metodoloji", "text": "Eksik.", "suggestion": "Ekle."}]}))


def test_review_decide_revise_order_is_enforced(con):
    from makale.orchestrator import plan_stage, run_stage
    tools.write_section("1", "Giriş metni.", 0)
    assert "0/2 hakem raporu" in run_stage(con, "decide")[0]          # rapor yokken karar yok
    _review("reviewer1")
    assert [j.role for j in plan_stage(con, "review")] == ["reviewer2"]   # raporu gelen hakeme oturum açılmaz
    assert "1/2 hakem raporu" in run_stage(con, "decide")[0]
    _review("reviewer2")
    assert "editör kararını bekliyor" in run_stage(con, "revise")[0]   # editör elemeden yazara gitmez
    assert run_stage(con, "decide")[0].startswith("[dry-run] editor")
    tools.bind(con, "editor")
    tools.submit_decision("büyük revizyon", "Öncelik: 1")
    assert run_stage(con, "revise")[0].startswith("[dry-run] writer")  # yeni tur: revizyon serbest
    assert run_stage(con, "review")[0].startswith("[dry-run] reviewer1")


def test_review_blocked_after_final_decision(con):
    from makale.orchestrator import run_stage
    tools.write_section("1", "Giriş metni.", 0)
    _review("reviewer1", "kabul")
    _review("reviewer2", "kabul")
    tools.bind(con, "editor")
    tools.submit_decision("kabul", "Kabul.")
    assert "zaten verildi" in run_stage(con, "review")[0]
    assert "yapılacak iş yok" in run_stage(con, "review", force=True)[0]   # iki rapor da var
