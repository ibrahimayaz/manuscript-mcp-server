"""Response to reviewers: decision letter → comments → patch only the requested place → polite answer → revision package."""

import json
import shutil
import zipfile

import pytest

from manuscript.agents import orchestrator
from manuscript.agents.roles import ROLES
from manuscript.cli.main import main
from manuscript.literature.ingest import SourceLibrary
from manuscript.publishing import export
from manuscript.publishing.authors import AUTHORS_FILE
from manuscript.publishing.response import ReviewerResponse, RevisionPackage, highlight_changes
from manuscript.publishing.submission import SubmissionPackage
from manuscript.storage.database import Database

needs_pandoc = pytest.mark.skipif(not shutil.which("pandoc"), reason="no pandoc")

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
def con(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "ensure_csl", lambda c: (None, ""))
    monkeypatch.chdir(tmp_path)
    c = Database(tmp_path / "data" / "manuscript.db")
    tools.bind(c, "admin")
    with c.transaction():
        for k, v in (("language", "en"), ("article_type", "research")):
            c.set_meta(k, v)
    tools.set_brief(title="Sleep and Grades")
    tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Results"}])
    SourceLibrary(c).add(title="Sleep study", authors="Kaya, A.", year=2022, venue="J", doi="10.1/a",
                         pages=["34% of participants improved"])
    tools.add_note("S-001", "34% improved", "34% of participants improved", page=1)
    tools.write_section("1", INTRO, expected_version=0)
    tools.write_section("2", RESULTS, expected_version=0)
    (tmp_path / AUTHORS_FILE).write_text(json.dumps(AUTHORS), encoding="utf-8")
    (tmp_path / "decision.txt").write_text(LETTER, encoding="utf-8")
    return c


def _submitted(con, tmp_path):
    SubmissionPackage(con).export(["docx"], tmp_path / "export", "Sleep Journal", "elsevier", False)


def _start(con, tmp_path, highlight):
    return ReviewerResponse(con).start(tmp_path / "decision.txt", highlight, tmp_path / "export")


@needs_pandoc
def test_start_requires_previous_export_and_snapshots(con, tmp_path):
    with pytest.raises(ValueError):
        _start(con, tmp_path, True)
    _submitted(con, tmp_path)
    out = _start(con, tmp_path, True)
    assert "Revision round 1" in out and "YES" in out
    with pytest.raises(ValueError, match="is open"):
        _start(con, tmp_path, True)


@needs_pandoc
def test_comments_must_be_verbatim(tools, con, tmp_path):
    _submitted(con, tmp_path)
    _start(con, tmp_path, False)
    assert tools.add_reviewer_comment("Reviewer 1", "The introduction should state the research gap more explicitly.") \
        .startswith("ok R1.1")
    with pytest.raises(ValueError, match="VERBATIM"):
        tools.add_reviewer_comment("Reviewer 1", "The introduction is weak and must be rewritten.")
    with pytest.raises(ValueError, match="already added"):
        tools.add_reviewer_comment("reviewer 1", "The introduction should state the research gap more explicitly.")
    with pytest.raises(ValueError, match="reviewer"):
        tools.add_reviewer_comment("Somebody", "Please report the sample size in the results section.")


@needs_pandoc
def test_only_requested_places_change_and_polite_responses(tools, con, tmp_path):
    _submitted(con, tmp_path)
    _start(con, tmp_path, True)
    tools.add_reviewer_comment("Reviewer 1", "The introduction should state the research gap more explicitly.")
    tools.add_reviewer_comment("Reviewer 2", "The authors should discuss causality, since the design is observational.")
    # a broad patch (rewriting the paragraph) is rejected
    with pytest.raises(ValueError, match="context"):
        tools.revise_for_comment("R1.1", "1", [{"old": INTRO, "new": INTRO.replace("adults.", "adults only.")}])
    with pytest.raises(ValueError, match="too broad"):
        tools.revise_for_comment("R1.1", "1", [{"old": "Earlier work focused on adults.",
                                                 "new": "Lorem ipsum " * 60}])
    # claimed change that was not made / revised without a change
    with pytest.raises(ValueError, match="no change for this comment"):
        tools.respond_to_comment("R1.1", "Thank you for this helpful comment; we revised the introduction.", "revised")
    out = tools.revise_for_comment("R1.1", "1", [{"old": "focused on adults.",
                                                   "new": "focused on adults, and evidence from schools is limited."}])
    assert out.startswith("ok R1.1 → 1")
    # a rude / defensive response is rejected
    with pytest.raises(ValueError, match="impolite"):
        tools.respond_to_comment("R1.1", "Obviously the gap was already there; the reviewer misunderstood it.", "revised")
    assert tools.respond_to_comment(
        "R1.1", "Thank you for this helpful comment. We now state the research gap at the end of the second "
                "sentence of the Introduction.", "revised").startswith("ok R1.1: revised")
    with pytest.raises(ValueError, match="is answered"):
        tools.revise_for_comment("R1.1", "1", [{"old": "This study", "new": "The present study"}])
    # a declined request must be respectful and justified, and cannot claim a change
    with pytest.raises(ValueError, match="30 words"):
        tools.respond_to_comment("R2.1", "We respectfully keep the current wording of the discussion.", "declined")
    with pytest.raises(ValueError, match="claims a change"):
        tools.respond_to_comment("R2.1", "Thank you; we have added a paragraph on causality to the manuscript text "
                                         "as suggested by the reviewer.", "clarified")
    tools.respond_to_comment(
        "R2.1", "We thank the reviewer for raising this important point. The manuscript already describes the "
                "findings as associations, and no causal claim is made in the Results; we respectfully suggest that "
                "the present wording reflects the observational design, and we appreciate the reviewer's attention "
                "to this issue.", "declined")
    # section 2 never changed
    assert json.loads(tools.get_section("2"))["text"] == RESULTS

    lines = RevisionPackage(con).export(["docx"], tmp_path / "export")
    d = tmp_path / "export" / "elsevier" / "revision_1"
    assert "changed sections: 1" in lines[0]
    for f in ("manuscript.docx", "highlighted_manuscript.docx", "response_to_reviewers.docx"):
        assert (d / f).is_file(), lines
    assert (tmp_path / "export" / "elsevier" / "manuscript.docx").is_file()     # the submitted version stays
    hl_md = (d / "highlighted_manuscript.md").read_text(encoding="utf-8")
    assert "focused on [adults, and evidence from schools is limited.]{.mark}" in hl_md
    assert "{.mark}" not in hl_md.split("# Results")[1]
    xml = zipfile.ZipFile(d / "highlighted_manuscript.docx").read("word/document.xml").decode("utf-8")
    assert "w:highlight" in xml
    letter = (d / "response_to_reviewers.md").read_text(encoding="utf-8")
    assert "Reviewer 1" in letter and "research gap more explicitly" in letter
    assert "Section 1 (Introduction)" in letter and "No change was made" in letter


@needs_pandoc
def test_export_blocks_open_comments_and_no_highlight_option(tools, con, tmp_path):
    _submitted(con, tmp_path)
    _start(con, tmp_path, False)
    tools.add_reviewer_comment("Reviewer 1", "Please report the sample size in the results section.")
    with pytest.raises(ValueError, match="Unanswered"):
        RevisionPackage(con).export(["docx"], tmp_path / "export")
    RevisionPackage(con).export(["docx"], tmp_path / "export", force=True)
    d = tmp_path / "export" / "elsevier" / "revision_1"
    assert not (d / "highlighted_manuscript.docx").exists() and (d / "response_to_reviewers.docx").is_file()


def test_highlight_keeps_tags_and_placements():
    old = "A sentence [N-0001].\n\n[[tbl:x]]\n\nEnd."
    new = "A new sentence [N-0001, N-0002].\n\n[[tbl:x]]\n\nEnd. Added $x + y$ here."
    h = highlight_changes(old, new)
    assert "[new]{.mark}" in h and "[[N-0001, N-0002].]{.mark}" in h
    assert "\n[[tbl:x]]\n" in h and "[Added $x + y$ here.]{.mark}" in h


def test_cli_start_requires_answer_without_terminal(con, tmp_path, monkeypatch):
    monkeypatch.setenv("MANUSCRIPT_DB", str(tmp_path / "data" / "manuscript.db"))
    with pytest.raises(SystemExit, match="--highlight"):
        main(["response", "start", str(tmp_path / "decision.txt")])


def test_role_and_stage():
    r = ROLES["responder"]
    assert "revise_for_comment" in r.tools and "write_section" not in r.tools and "apply_patch" not in r.tools
    assert "CHANGE ONLY THE REQUESTED PLACE" in r.instructions and "polite" in r.instructions


def test_respond_stage_plans_parse_then_answers(tools, con, tmp_path):
    with con.transaction():
        con.set_meta("resp_round", "1")
        con.set_meta("resp_letter", LETTER)
    jobs = orchestrator.plan_stage(con, "respond")
    assert [j.kind for j in jobs] == ["respond_parse"]
    tools.add_reviewer_comment("Reviewer 1", "Please report the sample size in the results section.")
    tools.add_reviewer_comment("Reviewer 2", "The authors should discuss causality, since the design is observational.")
    jobs = orchestrator.plan_stage(con, "respond")
    assert [(j.kind, j.payload) for j in jobs] == [("respond", "Reviewer 1"), ("respond", "Reviewer 2")]
