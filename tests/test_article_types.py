"""Article type: skeleton and planning; in a research article findings come ONLY from the user's data."""

import json

import pytest

from manuscript.literature import ingest

from manuscript.profiles import article_types

from manuscript.quality import checks

from manuscript.publishing import export

from manuscript.profiles import literature_scope

from manuscript.agents import orchestrator

from manuscript.results import ResultsFolder

from manuscript.cli.main import main
from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.mcp_session import build_role_server

CSV = "grup;n;ortalama\nDeney;120;3,4\nKontrol;118;2,9\n"


def setup(con, atype, lang="tr"):
    with con.transaction():
        con.set_meta("language", lang)
        con.set_meta("citation_style", "apa")
        con.set_meta("article_type", atype)


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    setup(c, "research")
    tools.set_outline(article_types.outline_template(c))
    SourceLibrary(c).add(title="Önceki", authors="Kaya, A.", year=2021, pages=["Prior study: mean 3.9 in 200 adults."])
    tools.add_note("S-001", "Önceki çalışmada ortalama 3,9 (n=200)", "mean 3.9 in 200 adults", page=1)
    (tmp_path / "datasets").mkdir()
    (tmp_path / "results").mkdir()                       # fixed results folder (conftest: MANUSCRIPT_RESULTS_DIR)
    (tmp_path / "results" / "olcum.csv").write_text(CSV, encoding="utf-8")
    ResultsFolder(c).sync()
    return c


def write(tools, con, sid, text):
    v = con.execute("SELECT version FROM sections WHERE id=?", (sid,)).fetchone()["version"]
    tools.write_section(sid, text, expected_version=v)


def kinds(tools, con, sid):
    return {f["kind"] for f in json.loads(tools.run_checks(sid))["findings"]}


# ───────────── Type choice and skeleton ─────────────

def test_outline_template_follows_type_and_language(tools, con):
    out = tools.get_outline()
    assert "4 | Bulgular [results]" in out and "3 | Yöntem [methods] |" in out and "6 | Sonuç [discussion]" in out
    assert "1 | Giriş [introduction] |" in out
    setup(con, "review", lang="en")
    tpl = article_types.outline_template(con)
    assert [s["title"] for s in tpl][3] == "Thematic Review"
    # review methodology exempt, no results section; the closing sections and the introduction are written last
    assert [s["kind"] for s in tpl] == ["introduction", "methods", "", "", "discussion", "discussion", "discussion"]
    assert sum(s["target_words"] for s in tpl) == pytest.approx(11500, rel=0.02)


def test_type_defaults_to_research(con):
    with con.transaction():
        con.execute("DELETE FROM meta WHERE key='article_type'")
    assert article_types.type_key(con) == "research" and not article_types.type_chosen(con)
    assert article_types.current_type(con).key == "research"
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run] writer")


# ───────────── Findings only from data ─────────────

def test_results_number_from_literature_is_rejected(tools, con):
    # presenting the literature's 3.9 as "our finding" in the results section
    write(tools, con, "4", "Deney grubunun ortalaması 3,9 bulunmuştur [N-0001].")
    assert "results_need_data" in kinds(tools, con, "4")


def test_results_number_from_user_data_passes(tools, con):
    write(tools, con, "4", "Deney grubunun ortalaması 3,4 bulunmuştur (n = 120) [D:results/olcum.csv].")
    assert kinds(tools, con, "4") == set()


def test_results_number_not_in_data_is_rejected(tools, con):
    write(tools, con, "4", "Deney grubunun ortalaması 3,7 bulunmuştur [D:results/olcum.csv].")
    assert "number_not_in_source" in kinds(tools, con, "4")


def test_results_cannot_mix_literature_numbers_even_with_data_tag(tools, con):
    write(tools, con, "4", "Deney grubunda 3,4, önceki çalışmada 3,9 bulunmuştur [D:results/olcum.csv] [N-0001].")
    assert "number_not_in_source" in kinds(tools, con, "4")  # 3.9 is not in the user's data


def test_discussion_compares_own_findings_with_literature(tools, con):
    write(tools, con, "5", "Bulduğumuz 3,4 ortalaması [D:results/olcum.csv], önceki çalışmadaki 3,9 değerinden düşüktür [N-0001].")
    assert kinds(tools, con, "5") == set()  # discussion: both data and literature


def test_unknown_data_tag(tools, con):
    write(tools, con, "4", "Ortalama 3,4 bulunmuştur [D:yok.csv].")
    assert "unknown_data" in kinds(tools, con, "4")


def test_results_table_must_be_bound_to_data(tools, con):
    tools.add_table("tbl:lit", "Literatür", "| n |\n|---|\n| 200 |", note_ids=["N-0001"])
    tools.add_table("tbl:veri", "Veri", "| n |\n|---|\n| 120 |", data_file="results/olcum.csv")
    write(tools, con, "4", "Sonuçlar @tbl:lit ve @tbl:veri içindedir.\n\n[[tbl:lit]]\n\n[[tbl:veri]]")
    from manuscript.quality import xref
    found = {(f.kind, f.label) for f in xref.analyze(con)}
    assert ("results_object_needs_data", "tbl:lit") in found
    assert ("results_object_needs_data", "tbl:veri") not in found


def test_write_blocked_without_user_data(tools, tmp_path):
    c = Database(tmp_path / "e.db")
    tools.bind(c, "admin")
    setup(c, "research")
    tools.set_outline(article_types.outline_template(c))
    assert "fixed results folder" in orchestrator.run_stage(c, "write")[0]
    assert (tmp_path / "results" / "README.txt").is_file()          # folder created for the user
    (tmp_path / "datasets").mkdir()
    (tmp_path / "datasets" / "d.csv").write_text("a\n1\n", encoding="utf-8")   # add-data: not a results source
    assert "fixed results folder" in orchestrator.run_stage(c, "write")[0]
    (tmp_path / "results" / "tables" / "d.csv").write_text("a\n1\n", encoding="utf-8")
    assert orchestrator.run_stage(c, "write")[0].startswith("[dry-run] writer")  # imported automatically


def test_review_type_needs_no_data(tools, tmp_path):
    c = Database(tmp_path / "r.db")
    tools.bind(c, "admin")
    setup(c, "review")
    tools.set_outline(article_types.outline_template(c))
    assert orchestrator.run_stage(c, "write")[0].startswith("[dry-run] writer")


# ───────────── Systematic review: screening counts ─────────────

def test_systematic_review_counts_checked_against_screening_log(tools, con, monkeypatch):
    setup(con, "systematic")
    literature_scope.save_scope(con, 2015, 2025, None)
    monkeypatch.setattr(ingest.openalex, "search", lambda q, k, filters: [
        {"id": "W1", "doi": f"10.5/{i}", "title": "t", "year": 2020, "first_author": "A", "venue": "V",
         "cited_by": 1, "abstract": "", "is_oa": False, "oa_status": "closed", "pdf_urls": [], "referenced_works": []}
        for i in range(12)])
    tools.find_related_work("sleep", k=12)
    write(tools, con, "3", "Taramada 12 kayıt bulunmuştur [D:screening].")
    assert kinds(tools, con, "3") == set()
    write(tools, con, "3", "Taramada 17 kayıt bulunmuştur [D:screening].")
    assert "number_not_in_source" in kinds(tools, con, "3")


# ───────────── Output and copyeditor ─────────────

def test_data_tags_removed_from_output(tools, con):
    write(tools, con, "4", "Deney grubunun ortalaması 3,4 bulunmuştur [D:results/olcum.csv].")
    md, _, _ = export.build_sources(con)
    assert "ortalaması 3,4 bulunmuştur." in md and "[D:" not in md
    tools.assemble_manuscript()
    assert "[D:" not in tools.get_manuscript()


def test_copyedit_cannot_remove_data_tag(tools, con):
    write(tools, con, "4", "Ortalama 3,4 bulunmuştur [D:results/olcum.csv].")
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="data tags"):
        tools.copyedit_patch("4", [{"old": " [D:results/olcum.csv]", "new": ""}], 1)


# ───────────── Role instructions ─────────────

def test_instructions_follow_type(tmp_path):
    db = tmp_path / "i.db"
    c = Database(db)
    setup(c, "research")
    literature_scope.save_scope(c, 2015, 2025, None)
    with c.transaction():
        c.set_meta("max_refs", "60")
    w = build_role_server("writer", str(db)).instructions
    assert "ARTICLE TYPE: Research article" in w and "literature note [N-xxxx] can be the source of a results number" in w
    p = build_role_server("planner", str(db)).instructions
    assert "get_outline_template" in p and '"kind": "results"' in p
    r = build_role_server("reviewer1", str(db)).instructions
    assert "whether the findings follow from the data" in r
    setup(c, "review")
    assert "SYNTHESIZE" in build_role_server("writer", str(db)).instructions
    assert "consistency of the classification" in build_role_server("reviewer2", str(db)).instructions


# ───────────── CLI ─────────────

def test_cli_type_and_template(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "init", "--title", "T", "--language", "en", "--style", "apa", "--type", "systematic",
          "--years", "2015-2025", "--access", "all"])
    main(["--db", db, "outline-template", "--apply"])
    out = capsys.readouterr().out
    assert "Systematic review (PRISMA)" in out and "2 | Methods |" in out and "ok: 6 sections" in out
    with pytest.raises(SystemExit, match="The outline is not empty"):
        main(["--db", db, "outline-template", "--apply"])
    with pytest.raises(SystemExit, match="Unknown article type"):
        main(["--db", db, "type", "essay"])


# ───────────── Single-digit numbers are checked in results sections too ─────────────

def test_single_digit_numbers_checked_in_results(tools, con):
    from pathlib import Path
    con_dir = Path(con.execute("PRAGMA database_list").fetchone()["file"]).parent
    (con_dir / "results" / "kucuk.csv").write_text("grup;n\nPilot;7\n", encoding="utf-8")
    ResultsFolder(con).sync()
    write(tools, con, "4", "Pilot grupta 7 katılımcı vardı [D:results/kucuk.csv].")
    assert kinds(tools, con, "4") == set()
    write(tools, con, "4", "Pilot grupta 6 katılımcı vardı [D:results/kucuk.csv].")
    assert "number_not_in_source" in kinds(tools, con, "4")      # an invented small number is caught
    write(tools, con, "4", "Pilot grupta 6 katılımcı vardı.")
    assert "results_need_data" in kinds(tools, con, "4")         # also without a data tag


def test_single_digit_exception_kept_outside_results(tools, con):
    write(tools, con, "1", "Çalışma 3 aşamada yürütülmüştür.")   # Introduction: '3 stages' is not a false alarm
    assert not {"uncited_number", "number_not_in_source"} & kinds(tools, con, "1")


def test_single_digits_checked_in_results_tables(tools, con):
    tools.add_table("tbl:pilot", "Pilot", "| grup | n |\n|---|---|\n| Pilot | 6 |", data_file="results/olcum.csv")
    from manuscript.quality import xref
    write(tools, con, "3", "Pilot @tbl:pilot içinde.\n\n[[tbl:pilot]]")       # Methods: single-digit exception applies
    assert ("value_not_in_source", "tbl:pilot") not in {(f.kind, f.label) for f in xref.analyze(con)}
    write(tools, con, "3", "")
    write(tools, con, "4", "Pilot @tbl:pilot içinde.\n\n[[tbl:pilot]]")       # Results: 6 not in the data → error
    assert ("value_not_in_source", "tbl:pilot") in {(f.kind, f.label) for f in xref.analyze(con)}


def test_results_section_rejects_data_outside_fixed_folder(tools, con, tmp_path):
    (tmp_path / "datasets" / "baska.csv").write_text(CSV, encoding="utf-8")   # as if added with add-data
    write(tools, con, "4", "Deney grubunun ortalaması 3,4 bulunmuştur [D:baska.csv].")
    assert {"results_data_outside_folder", "results_need_data"} <= kinds(tools, con, "4")
    write(tools, con, "5", "Bulduğumuz 3,4 ortalaması [D:baska.csv] dikkat çekicidir.")
    assert kinds(tools, con, "5") == set()                         # free outside results sections
    tools.add_table("tbl:baska", "Başka", "| n |\n|---|\n| 120 |", data_file="baska.csv")
    write(tools, con, "4", "Sonuçlar @tbl:baska içindedir.\n\n[[tbl:baska]]")
    from manuscript.quality import xref
    assert ("results_object_needs_data", "tbl:baska") in {(f.kind, f.label) for f in xref.analyze(con)}
