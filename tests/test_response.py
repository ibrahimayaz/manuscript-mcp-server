"""Hakeme cevap: karar mektubu → maddeler → yalnızca istenen yerde yama → nazik yanıt → revizyon paketi."""

import json
import shutil
import zipfile

import pytest

from makale import orchestrator, response, submission, tools
from makale.__main__ import main
from makale.db import connect, set_meta, tx
from makale.ingest import add_source
from makale.roles import ROLES

needs_pandoc = pytest.mark.skipif(not shutil.which("pandoc"), reason="pandoc yok")

AUTHORS = {"authors": [{"name": "Ayşe Yılmaz", "affiliations": [1], "email": "ayse@uni.edu.tr", "corresponding": True}],
           "affiliations": ["Bitlis Eren University"], "funding": "Grant 1."}
INTRO = ("Sleep duration predicts grades in adolescents [N-0001]. Earlier work focused on adults. "
         "This study examines school students.")
RESULTS = "Grades rose by 0.42 standard deviations after 12 weeks. The effect was consistent across schools."
LETTER = """Decision: Major revision

Dear Dr. Yılmaz,

Your manuscript has been reviewed by two experts. Please address the comments below.

Reviewer 1:
1. The introduction should state the research gap more explicitly.
2. Please report the sample size in the results section.

Reviewer 2:
1. The authors should discuss causality, since the design is observational.
"""


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(submission, "ensure_csl", lambda c: (None, ""))
    monkeypatch.chdir(tmp_path)
    c = connect(tmp_path / "data" / "makale.db")
    tools.bind(c, "admin")
    with tx(c):
        for k, v in (("language", "en"), ("article_type", "research")):
            set_meta(c, k, v)
    tools.set_brief(title="Sleep and Grades")
    tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Results"}])
    add_source(c, title="Sleep study", authors="Kaya, A.", year=2022, venue="J", doi="10.1/a",
               pages=["34% of participants improved"])
    tools.add_note("S-001", "34% improved", "34% of participants improved", page=1)
    tools.write_section("1", INTRO, expected_version=0)
    tools.write_section("2", RESULTS, expected_version=0)
    (tmp_path / "yazarlar.json").write_text(json.dumps(AUTHORS), encoding="utf-8")
    (tmp_path / "karar.txt").write_text(LETTER, encoding="utf-8")
    return c


def _submitted(con, tmp_path):
    submission.export_submission(con, ["docx"], tmp_path / "export", "Sleep Journal", "elsevier", False)


@needs_pandoc
def test_start_requires_previous_export_and_snapshots(con, tmp_path):
    with pytest.raises(ValueError):
        response.start(con, tmp_path / "karar.txt", True, tmp_path / "export")
    _submitted(con, tmp_path)
    out = response.start(con, tmp_path / "karar.txt", True, tmp_path / "export")
    assert "1. revizyon turu" in out and "EVET" in out
    with pytest.raises(ValueError, match="açık"):
        response.start(con, tmp_path / "karar.txt", True, tmp_path / "export")


@needs_pandoc
def test_comments_must_be_verbatim(con, tmp_path):
    _submitted(con, tmp_path)
    response.start(con, tmp_path / "karar.txt", False, tmp_path / "export")
    assert tools.add_reviewer_comment("Reviewer 1", "The introduction should state the research gap more explicitly.") \
        .startswith("ok R1.1")
    with pytest.raises(ValueError, match="BİREBİR"):
        tools.add_reviewer_comment("Reviewer 1", "The introduction is weak and must be rewritten.")
    with pytest.raises(ValueError, match="zaten"):
        tools.add_reviewer_comment("reviewer 1", "The introduction should state the research gap more explicitly.")
    with pytest.raises(ValueError, match="reviewer"):
        tools.add_reviewer_comment("Somebody", "Please report the sample size in the results section.")


@needs_pandoc
def test_only_requested_places_change_and_polite_responses(con, tmp_path):
    _submitted(con, tmp_path)
    response.start(con, tmp_path / "karar.txt", True, tmp_path / "export")
    tools.add_reviewer_comment("Reviewer 1", "The introduction should state the research gap more explicitly.")
    tools.add_reviewer_comment("Reviewer 2", "The authors should discuss causality, since the design is observational.")
    # geniş yama (paragrafı baştan yazma) reddedilir
    with pytest.raises(ValueError, match="bağlam"):
        tools.revise_for_comment("R1.1", "1", [{"old": INTRO, "new": INTRO.replace("adults.", "adults only.")}])
    with pytest.raises(ValueError, match="çok geniş"):
        tools.revise_for_comment("R1.1", "1", [{"old": "Earlier work focused on adults.",
                                                 "new": "Lorem ipsum " * 60}])
    # yapılmamış değişiklik iddiası / revised ama değişiklik yok
    with pytest.raises(ValueError, match="hiç değişiklik yok"):
        tools.respond_to_comment("R1.1", "Thank you for this helpful comment; we revised the introduction.", "revised")
    out = tools.revise_for_comment("R1.1", "1", [{"old": "focused on adults.",
                                                   "new": "focused on adults, and evidence from schools is limited."}])
    assert out.startswith("ok R1.1 → 1")
    # kaba / savunmacı yanıt reddedilir
    with pytest.raises(ValueError, match="nazik olmayan"):
        tools.respond_to_comment("R1.1", "Obviously the gap was already there; the reviewer misunderstood it.", "revised")
    assert tools.respond_to_comment(
        "R1.1", "Thank you for this helpful comment. We now state the research gap at the end of the second "
                "sentence of the Introduction.", "revised").startswith("ok R1.1: revised")
    with pytest.raises(ValueError, match="yanıtlanmış"):
        tools.revise_for_comment("R1.1", "1", [{"old": "This study", "new": "The present study"}])
    # uygulanmayan istek: saygılı ve gerekçeli olmalı, değişiklik iddiası olamaz
    with pytest.raises(ValueError, match="30 kelime"):
        tools.respond_to_comment("R2.1", "We respectfully keep the current wording of the discussion.", "declined")
    with pytest.raises(ValueError, match="değişiklik iddiası"):
        tools.respond_to_comment("R2.1", "Thank you; we have added a paragraph on causality to the manuscript text "
                                         "as suggested by the reviewer.", "clarified")
    tools.respond_to_comment(
        "R2.1", "We thank the reviewer for raising this important point. The manuscript already describes the "
                "findings as associations, and no causal claim is made in the Results; we respectfully suggest that "
                "the present wording reflects the observational design, and we appreciate the reviewer's attention "
                "to this issue.", "declined")
    # 2. bölüm hiç değişmedi
    assert json.loads(tools.get_section("2"))["text"] == RESULTS

    lines = response.export_revision(con, ["docx"], tmp_path / "export")
    d = tmp_path / "export" / "elsevier" / "revizyon_1"
    assert "değişen bölümler: 1" in lines[0]
    for f in ("manuscript.docx", "highlighted_manuscript.docx", "response_to_reviewers.docx"):
        assert (d / f).is_file(), lines
    assert (tmp_path / "export" / "elsevier" / "manuscript.docx").is_file()     # gönderilmiş sürüm yerinde
    hl_md = (d / "highlighted_manuscript.md").read_text(encoding="utf-8")
    assert "focused on [adults, and evidence from schools is limited.]{.mark}" in hl_md
    assert "{.mark}" not in hl_md.split("# Results")[1]
    xml = zipfile.ZipFile(d / "highlighted_manuscript.docx").read("word/document.xml").decode("utf-8")
    assert "w:highlight" in xml
    letter = (d / "response_to_reviewers.md").read_text(encoding="utf-8")
    assert "Reviewer 1" in letter and "research gap more explicitly" in letter
    assert "Section 1 (Introduction)" in letter and "No change was made" in letter


@needs_pandoc
def test_export_blocks_open_comments_and_no_highlight_option(con, tmp_path):
    _submitted(con, tmp_path)
    response.start(con, tmp_path / "karar.txt", False, tmp_path / "export")
    tools.add_reviewer_comment("Reviewer 1", "Please report the sample size in the results section.")
    with pytest.raises(ValueError, match="Yanıtlanmamış"):
        response.export_revision(con, ["docx"], tmp_path / "export")
    response.export_revision(con, ["docx"], tmp_path / "export", force=True)
    d = tmp_path / "export" / "elsevier" / "revizyon_1"
    assert not (d / "highlighted_manuscript.docx").exists() and (d / "response_to_reviewers.docx").is_file()


def test_highlight_keeps_tags_and_placements():
    old = "A sentence [N-0001].\n\n[[tbl:x]]\n\nEnd."
    new = "A new sentence [N-0001, N-0002].\n\n[[tbl:x]]\n\nEnd. Added $x + y$ here."
    h = response.highlight(old, new)
    assert "[new]{.mark}" in h and "[[N-0001, N-0002].]{.mark}" in h
    assert "\n[[tbl:x]]\n" in h and "[Added $x + y$ here.]{.mark}" in h


def test_cli_start_requires_answer_without_terminal(con, tmp_path, monkeypatch):
    monkeypatch.setenv("MAKALE_DB", str(tmp_path / "data" / "makale.db"))
    with pytest.raises(SystemExit, match="--highlight"):
        main(["response", "start", str(tmp_path / "karar.txt")])


def test_role_and_stage():
    r = ROLES["responder"]
    assert "revise_for_comment" in r["tools"] and "write_section" not in r["tools"] and "apply_patch" not in r["tools"]
    assert "YALNIZCA İSTENEN YERİ" in r["instructions"] and "nazik" in r["instructions"]


def test_respond_stage_plans_parse_then_answers(con, tmp_path):
    with tx(con):
        set_meta(con, "resp_round", "1")
        set_meta(con, "resp_letter", LETTER)
    jobs = orchestrator.plan_stage(con, "respond")
    assert [j.kind for j in jobs] == ["respond_parse"]
    tools.add_reviewer_comment("Reviewer 1", "Please report the sample size in the results section.")
    tools.add_reviewer_comment("Reviewer 2", "The authors should discuss causality, since the design is observational.")
    jobs = orchestrator.plan_stage(con, "respond")
    assert [(j.kind, j.payload) for j in jobs] == [("respond", "Reviewer 1"), ("respond", "Reviewer 2")]
