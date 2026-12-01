"""Manuscript language + citation style: user choice, effect on planning, tags, preview, Pandoc output."""

import asyncio
import shutil

import pytest

from manuscript.quality import checks

from manuscript.profiles import article_types, citation, language, literature_scope
from manuscript.profiles.citation_rendering import bib_keys
from manuscript.profiles.project_settings import missing_settings

from manuscript.publishing import export
from manuscript.publishing.pandoc import Pandoc, citeproc_args

from manuscript.agents import orchestrator

from manuscript.cli.main import main
from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.mcp_session import build_role_server

PAGE = "Results: 34% of participants improved after 12 weeks."


def settings(con, lang=None, style=None, atype="review"):
    with con.transaction():
        con.set_meta("article_type", atype)
        if lang:
            con.set_meta("language", lang)
        if style:
            con.set_meta("citation_style", style)


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_brief(title="Sleep and Grades")
    tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Results"}])
    SourceLibrary(c).add(title="Sleep study", authors="Çelik, A.; Demir, B.; Kaya, C.", year=2022,
               venue="J. Sleep", doi="10.1/a", pages=[PAGE])
    SourceLibrary(c).add(title="Second study", authors="Çelik, D.", year=2022, doi="10.1/b", pages=["Grades rose."])
    SourceLibrary(c).add(title="Third", authors="Arslan, E.; Bulut, F.", year=2019, pages=["Older finding."])
    tools.add_note("S-001", "34% improved", "34% of participants improved", page=1)
    tools.add_note("S-002", "grades rose", "Grades rose", page=1)
    tools.add_note("S-003", "older", "Older finding", page=1)
    return c


TEXT = ("@N-0001 reported that 34% of participants improved [N-0001]. "
        "Earlier work found similar effects [N-0003, N-0002]. "
        "One study states that “Grades rose” [N-0002].")


# ───────────── Choices drive planning ─────────────

def test_writing_blocked_until_user_chooses(con):
    with con.transaction():
        con.execute("DELETE FROM meta WHERE key='article_type'")
    # without a choice the defaults are used (English + IEEE + research article)
    assert missing_settings(con) == []
    assert (language.language_code(con), citation.style_key(con)) == ("en", "ieee")
    assert citation.current_style(con).name == "IEEE" and not citation.style_chosen(con)
    assert article_types.type_key(con) == "research" and not article_types.type_chosen(con)
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run] writer")
    # the literature scope is still the user's choice
    msg = orchestrator.run_stage(con, "research")[0]
    assert "must choose first" in msg and "literature scope" in msg


def instructions(role, db):
    server = build_role_server(role, str(db))
    return server.instructions


def test_planner_told_to_ask_when_unset(tmp_path):
    instr = instructions("planner", tmp_path / "p.db")
    assert "MISSING SETTINGS" in instr and "Do NOT START the plan" in instr


def test_planning_rules_follow_style_and_language(tmp_path):
    db = tmp_path / "p.db"
    c = Database(db)
    settings(c, "en", "nature")
    literature_scope.save_scope(c, 2015, 2025, None, literature_scope.PRESETS["journals"].journals)
    with c.transaction():
        c.set_meta("max_refs", "80")
    planner = instructions("planner", db)
    assert "MANUSCRIPT LANGUAGE: English" in planner and "Nature" in planner and "at most 50 references" in planner
    assert "LITERATURE SCOPE: 2015–2025; journal type: hybrid/subscription journals" in planner
    writer = instructions("writer", db)
    assert "Kaya et al.³" in writer and "In a numeric style" in writer
    settings(c, "tr", "apa")
    writer = instructions("writer", db)
    assert "MANUSCRIPT LANGUAGE: Türkçe" in writer and "(Kaya, 2022)" in writer and "narrative citations" in writer
    assert "CITATION STYLE" not in instructions("reviewer1", db)  # reviewer instructions unchanged


# ───────────── Tags and checks ─────────────

def test_narrative_tags_are_citations(con):
    assert checks.cited_ids(TEXT) == ["N-0001", "N-0001", "N-0003", "N-0002", "N-0002"]
    found = {f.kind for f in checks.check_text(TEXT, {
        "N-0001": {"claim": "34% improved", "quote": "34% of participants improved", "verified": 1},
        "N-0002": {"claim": "grades rose", "quote": "Grades rose", "verified": 1},
        "N-0003": {"claim": "older", "quote": "Older finding", "verified": 1}})}
    assert not found & {"number_not_in_source", "uncited_number", "unknown_citation"}


@pytest.mark.parametrize("sentence", [
    "Sleep matters (Kaya, 2022).",
    "Sleep matters (Kaya et al., 2022).",
    "Kaya ve Demir (2021) found effects.",
    "Sleep matters [3].",
    "Sleep matters [1-4].",
])
def test_manual_citations_are_flagged(sentence):
    kinds = {f.kind for f in checks.check_text(sentence, {})}
    assert "manual_citation" in kinds


def test_copyedit_cannot_drop_narrative_tag(tools, con):
    tools.write_section("1", TEXT, expected_version=0)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="citations"):
        tools.copyedit_patch("1", [{"old": "@N-0001 reported", "new": "Çelik et al. reported"}], 1)


# ───────────── Preview (reviewer text) ─────────────

def preview(tools, con):
    tools.bind(con, "admin")
    tools.write_section("1", TEXT, expected_version=json_version(con))
    return tools.get_manuscript() if tools.assemble_manuscript() else ""


def json_version(con):
    return con.execute("SELECT version FROM sections WHERE id='1'").fetchone()["version"]


def test_preview_apa_english(tools, con):
    settings(con, "en", "apa")
    text = preview(tools, con)
    assert "Çelik et al. (2022) reported" in text
    assert "improved (Çelik et al., 2022)." in text
    assert "(Arslan and Bulut, 2019; Çelik, 2022)" in text
    assert "## References" in text
    refs = text.split("## References")[1].strip().splitlines()
    assert refs[0].startswith("Arslan") and not refs[0].startswith("[")  # alphabetical, unnumbered


def test_preview_apa_turkish_terms(tools, con):
    settings(con, "tr", "apa")
    text = preview(tools, con)
    assert "Çelik vd. (2022)" in text and "Arslan ve Bulut, 2019" in text and "## Kaynakça" in text


def test_preview_ieee_numeric(tools, con):
    settings(con, "en", "ieee")
    text = preview(tools, con)
    assert "Çelik et al. [1] reported" in text and "improved [1]." in text and "effects [2, 3]." in text
    assert "[1] Çelik, A.; Demir, B.; Kaya, C. (2022). Sleep study." in text


# ───────────── Pandoc conversion ─────────────

def test_bib_keys_ascii_and_unique(con):
    keys = bib_keys(list(con.execute("SELECT * FROM sources ORDER BY id")))
    assert keys == {"S-001": "celik2022", "S-002": "celik2022a", "S-003": "arslan2019"}


def test_pandoc_markdown_and_bibtex(tools, con):
    settings(con, "en", "apa")
    tools.write_section("1", TEXT, expected_version=0)
    md, bib, warnings = export.build_sources(con)
    assert '"lang": ' not in md and 'lang: "en-US"' in md and 'reference-section-title: "References"' in md
    assert "@celik2022 reported" in md
    assert "improved [@celik2022]." in md
    assert "effects [@arslan2019; @celik2022a]." in md
    assert "“Grades rose” [@celik2022a, p. 1]." in md  # page added to the direct quotation
    assert "@article{celik2022," in bib and "author = {Çelik, A. and Demir, B. and Kaya, C.}" in bib
    assert "@misc{arslan2019," in bib and "Section 2 is empty" in warnings


def test_pandoc_turkish_page_label_and_numeric_narrative(tools, con):
    tools.write_section("1", TEXT, expected_version=0)
    settings(con, "tr", "apa")
    md, _, _ = export.build_sources(con)
    assert "[@celik2022a, s. 1]" in md
    settings(con, "en", "ieee")
    md, _, _ = export.build_sources(con)
    assert "Çelik et al. [@celik2022] reported" in md   # numeric style: author name from the table
    assert "“Grades rose” [@celik2022a]." in md          # numeric style: no page locator


@pytest.mark.skipif(not shutil.which("pandoc"), reason="pandoc not installed")
def test_docx_export_end_to_end(tools, con, tmp_path):
    settings(con, "en", "apa")
    tools.write_section("1", TEXT, expected_version=0)
    src = export.build_sources(con)
    out = tmp_path / "out"
    out.mkdir()
    (out / "manuscript.md").write_text(src.markdown, encoding="utf-8")
    (out / "references.bib").write_text(src.bibtex, encoding="utf-8")
    r = Pandoc(out).convert("manuscript.md", "manuscript.docx", citeproc_args(None))
    assert r.returncode == 0, r.stderr
    assert (out / "manuscript.docx").stat().st_size > 5000


# ───────────── CLI ─────────────

def test_cli_init_with_choices(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    main(["--db", str(tmp_path / "c.db"), "init", "--title", "T", "--language", "tr", "--style", "ieee",
          "--years", "2015-2025", "--access", "journals", "--type", "review", "--max-refs", "120"])
    out = capsys.readouterr().out
    assert "Manuscript language: Türkçe" in out and "Citation style: IEEE" in out and "NOT CHOSEN" not in out
    assert "Literature scope: 2015–2025; journal type: hybrid/subscription journals (closed articles included) + open" in out


def test_cli_init_without_choices_reminds(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    main(["--db", str(tmp_path / "c.db"), "init", "--title", "T"])  # not a terminal: defaults are saved
    out = capsys.readouterr().out
    assert "Manuscript language: English" in out and "Citation style: IEEE" in out
    assert "Research article" in out
    rest = out.split("NOT CHOSEN: ")[1]
    assert rest.startswith("literature scope") and "article type" not in rest and "language" not in rest


def test_cli_custom_csl_requires_family(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "j.csl").write_text("<style/>", encoding="utf-8")
    with pytest.raises(SystemExit, match="--family"):
        main(["--db", str(tmp_path / "c.db"), "style", str(tmp_path / "j.csl")])
    main(["--db", str(tmp_path / "c.db"), "style", str(tmp_path / "j.csl"), "--family", "numeric"])
    assert citation.current_style(Database(tmp_path / "c.db")).family == "numeric"
