"""Highlights: at most 5 items, a word limit per item, a separate file in the export."""

import json
import shutil

import pytest

from manuscript.publishing import export
from manuscript.publishing.freshness import body_hash, highlights_status
from manuscript.publishing.authors import AUTHORS_FILE
from manuscript.publishing.submission import SubmissionPackage
from manuscript.cli.main import main
from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.roles import ROLES

needs_pandoc = pytest.mark.skipif(not shutil.which("pandoc"), reason="no pandoc")

AUTHORS = {"authors": [{"name": "Ayşe Yılmaz", "affiliations": [1], "email": "ayse@uni.edu.tr", "corresponding": True}],
           "affiliations": ["Bitlis Eren University"]}
GOOD = ["Sleep duration was associated with higher grades in adolescents.",
        "In our sample, 34% of students improved after 12 weeks.",
        "Grades rose by 0.42 standard deviations.",
        "Schools may consider later start times."]


@pytest.fixture
def con(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "ensure_csl", lambda c: (None, ""))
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
    tools.write_section("1", "Sleep duration predicts grades [N-0001]. In our sample, 34% of students improved "
                             "after 12 weeks.", expected_version=0)
    tools.write_section("2", "Grades rose by 0.42 standard deviations after 12 weeks.", expected_version=0)
    with c.transaction():
        c.set_meta("abstract", "Sleep matters. We studied adolescents. 34% improved. Sleep should be protected.")
        c.set_meta("abstract_basis", body_hash(c))
    return c


def test_valid_highlights_saved_and_status(tools, con):
    out = tools.write_highlights(GOOD, expected_version=0)
    assert out.startswith("ok v1: 4 items")
    h = json.loads(tools.get_highlights())
    assert h["highlights"] == GOOD and h["status"] == "current"
    tools.write_section("2", "Grades rose by 0.42 standard deviations.", expected_version=1)
    assert highlights_status(con) == "STALE"


@pytest.mark.parametrize("items,msg", [
    (GOOD + ["Fifth point about sleep.", "Sixth point about sleep."], "6 items"),
    (GOOD[:2], "2 items"),
    (GOOD[:3] + ["Sleep " * 16], "16 words"),
    (GOOD[:3] + ["Sleep predicts grades [N-0001]."], "citation"),
    (GOOD[:3] + ["Grades rose by 55%."], "number not in the body: 55"),
    (GOOD[:3] + ["This study clearly demonstrates the effect."], "assertive phrase"),
    (GOOD[:3] + ["Sleep plays a pivotal role in learning."], "cliché phrase"),
    (GOOD[:3] + ["Results are shown in Table 2."], "table/figure"),
    (GOOD[:3] + ["Body Mass Index (BMI) was measured."], "abbreviation"),
    (GOOD[:3] + [GOOD[0]], "same as another"),
    (GOOD[:3] + ["Sleep helps. Grades rise."], "single sentence"),
])
def test_rejections(tools, con, items, msg):
    with pytest.raises(ValueError, match=msg):
        tools.write_highlights(items, expected_version=0)


def test_user_word_and_count_limits(tools, con, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("MANUSCRIPT_DB", str(tmp_path / "data" / "manuscript.db"))
    main(["highlights", "--words", "8", "--count", "4"])
    out = capsys.readouterr().out
    assert "3-4" in out and "Word limit per item: 8" in out
    tools.bind(con, "admin")
    with pytest.raises(ValueError, match="5 items; must be 3-4"):
        tools.write_highlights(GOOD + ["Later starts may help."], expected_version=0)
    with pytest.raises(ValueError, match="9 words"):
        tools.write_highlights(GOOD[:3], expected_version=0)   # item 1 has 9 words
    with pytest.raises(SystemExit):
        main(["highlights", "--count", "6"])


@needs_pandoc
def test_export_writes_highlights_file_and_elsevier_char_limit(tools, con, tmp_path):
    (tmp_path / AUTHORS_FILE).write_text(json.dumps(AUTHORS), encoding="utf-8")
    lines = SubmissionPackage(con).export(["docx"], tmp_path / "export", "Sleep Journal", "elsevier", False)
    assert any("No highlights" in ln for ln in lines)
    long_item = "Sleep duration was associated with higher academic grades among adolescent school students."
    tools.write_highlights(GOOD[:3] + [long_item], expected_version=0)
    lines = SubmissionPackage(con).export(["docx"], tmp_path / "export", "Sleep Journal", "elsevier", False)
    d = tmp_path / "export" / "elsevier"
    assert (d / "highlights.docx").is_file() and (d / "highlights.md").is_file()
    assert "- Grades rose by 0.42" in (d / "highlights.md").read_text(encoding="utf-8")
    assert any("85 characters" in ln and "[4]" in ln for ln in lines)
    assert "highlights" in (d / "PREPARATION.md").read_text(encoding="utf-8")


def test_writer_has_highlight_tools():
    assert {"write_highlights", "get_highlights", "get_highlights_rules"} <= set(ROLES["writer"].tools)
    assert "THE HIGHLIGHTS" in ROLES["writer"].instructions
