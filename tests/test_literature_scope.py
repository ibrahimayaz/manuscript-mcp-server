"""Literature scope: the user's date range and access type are applied to every search."""

import pytest

from manuscript.literature import ingest

from manuscript.profiles import literature_scope

from manuscript.agents import orchestrator

from manuscript.cli.main import main
from manuscript.storage.database import Database


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "researcher")
    with c.transaction():
        c.set_meta("language", "en")
        c.set_meta("citation_style", "apa")
        c.set_meta("article_type", "review")
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Intro"}])
    tools.bind(c, "researcher")
    return c


def work(doi, year, oa="gold", cited=1, pdf=True, src_type="journal", src_oa=None):
    if src_oa is None:  # gold/diamond: open journal; others: subscription/hybrid journal
        src_oa = oa in ("gold", "diamond")
    return {"id": "W" + doi[-1], "doi": doi, "title": f"T {doi}", "year": year, "first_author": "A", "venue": "V",
            "cited_by": cited, "abstract": "", "is_oa": oa != "closed", "oa_status": oa,
            "source_type": src_type, "source_is_oa": src_oa,
            "pdf_urls": ["https://x/p.pdf"] if pdf else [], "referenced_works": []}


# ───────────── Setting ─────────────

def test_parse_scope_presets_and_custom():
    assert literature_scope.parse_scope("all") == (None, None)
    assert literature_scope.parse_scope("journals") == (None, ["hybrid-journal", "oa-journal"])  # journal level
    assert literature_scope.parse_scope("oa-journal, hybrid-journal") == (None, ["hybrid-journal", "oa-journal"])
    assert literature_scope.parse_scope("hybrid, diamond") == (["diamond", "hybrid"], None)
    with pytest.raises(ValueError, match="Unknown access type"):
        literature_scope.parse_scope("free")
    with pytest.raises(ValueError, match="cannot be combined"):
        literature_scope.parse_scope("hybrid,hybrid-journal")


def test_journals_preset_is_journal_level_not_article_level(con):
    """Closed articles of hybrid journals must come too: the filter looks at the journal, not the article."""
    literature_scope.save_scope(con, 2015, 2025, None, literature_scope.PRESETS["journals"].journals)
    sc = literature_scope.load_scope(con)
    assert sc.filters() == ["publication_year:2015-2025", "primary_location.source.type:journal"]
    assert sc.exclusion_reason(2020, "closed", "journal", False) == ""        # closed article in a hybrid journal
    assert sc.exclusion_reason(2020, "diamond", "journal", True) == ""        # free journal
    assert "not a journal article" in sc.exclusion_reason(2020, "green", "repository", True)
    literature_scope.save_scope(con, 2015, 2025, None, ["hybrid-journal"])
    sc = literature_scope.load_scope(con)
    assert sc.filters()[-1] == "primary_location.source.is_oa:false"
    assert "journal type oa-journal" in sc.exclusion_reason(2020, "gold", "journal", True)
    assert "hybrid/subscription" in sc.describe()
    # a journal scope can be narrowed at article level (e.g. only those with a PDF)
    assert sc.filters(access=["hybrid"])[1] == "open_access.oa_status:hybrid"


def test_filters_narrow_ok_widen_needs_reason(con):
    literature_scope.save_scope(con, 2015, 2025, ["gold", "diamond", "hybrid"])
    sc = literature_scope.load_scope(con)
    assert sc.filters() == ["publication_year:2015-2025", "open_access.oa_status:gold|diamond|hybrid"]
    assert sc.filters(2020, None, ["hybrid"])[0] == "publication_year:2020-2025"
    with pytest.raises(ValueError, match="outside the literature scope"):
        sc.filters(2005)
    with pytest.raises(ValueError, match="Access type outside the scope"):
        sc.filters(access=["closed"])
    assert sc.filters(1990, outside=True)[0] == "publication_year:1990-2025"


def test_search_requires_user_scope(tools, con, monkeypatch):
    monkeypatch.setattr(ingest.openalex, "search", lambda q, k, filters: [])
    with pytest.raises(ValueError, match="manuscript literature"):
        tools.find_related_work("sleep")
    assert "literature scope" in orchestrator.run_stage(con, "research")[0]
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run]")  # writing does not wait for the scope


def test_search_applies_scope_and_shows_access(tools, con, monkeypatch):
    seen = {}

    def fake(q, k, filters):
        seen["f"] = filters
        return [work("10.1/a", 2021, "hybrid"), work("10.1/b", 2019, "diamond", pdf=False)]

    monkeypatch.setattr(ingest.openalex, "search", fake)
    literature_scope.save_scope(con, 2015, 2025, None, literature_scope.PRESETS["journals"].journals)
    out = tools.find_related_work("sleep")
    assert seen["f"] == ["publication_year:2015-2025", "primary_location.source.type:journal"]
    assert "| hybrid+PDF hybrid-journal" in out and "| diamond oa-journal" in out and "diamond+PDF" not in out
    tools.find_related_work("sleep classics", from_year=1950, outside_range_reason="kuramsal temel")
    assert seen["f"][0] == "publication_year:1950-2025"
    rep = tools.screening_report()
    assert "out-of-scope reason: kuramsal temel" in rep


def _meta(year):
    return lambda d: {"title": "T", "authors": "A, B.", "year": year, "venue": "V", "doi": d}


def test_add_source_outside_scope_needs_reason(tools, con, monkeypatch):
    literature_scope.save_scope(con, 2015, 2025, None, literature_scope.PRESETS["journals"].journals)
    monkeypatch.setattr(ingest.crossref, "lookup", _meta(1998))
    monkeypatch.setattr(ingest.openalex, "work_by_doi", lambda d: work(d, 1998, "closed", pdf=False))
    with pytest.raises(ValueError, match=r"year 1998 \(outside 2015–2025\)"):
        tools.add_source_doi("10.9/old")
    out = tools.add_source_doi("10.9/old", outside_range_reason="alanı kuran çalışma")
    assert "year 1998 (outside 2015–2025)" in out and "alanı kuran çalışma" in out
    assert "T (1998) — year 1998 (outside 2015–2025)" in tools.screening_report()


def test_add_source_closed_access_rejected_when_oa_only(tools, con, monkeypatch):
    literature_scope.save_scope(con, 2015, 2025, literature_scope.PRESETS["oa"].access)
    monkeypatch.setattr(ingest.crossref, "lookup", _meta(2020))
    monkeypatch.setattr(ingest.openalex, "work_by_doi", lambda d: work(d, 2020, "closed", pdf=False))
    with pytest.raises(ValueError, match="access closed"):
        tools.add_source_doi("10.9/closed")


def test_add_source_closed_article_in_hybrid_journal_accepted(tools, con, monkeypatch):
    literature_scope.save_scope(con, 2015, 2025, None, literature_scope.PRESETS["journals"].journals)
    monkeypatch.setattr(ingest.crossref, "lookup", _meta(2020))
    monkeypatch.setattr(ingest.openalex, "work_by_doi", lambda d: work(d, 2020, "closed", pdf=False))
    assert "out of scope" not in tools.add_source_doi("10.9/closed")
    monkeypatch.setattr(ingest.openalex, "work_by_doi",
                        lambda d: work(d, 2020, "green", pdf=True, src_type="repository"))
    with pytest.raises(ValueError, match="not a journal article"):
        tools.add_source_doi("10.9/preprint")


def test_backward_chain_splits_in_and_out_of_scope(tools, con, monkeypatch):
    literature_scope.save_scope(con, 2015, 2025, None)
    refs = [work("10.2/a", 2018, cited=40), work("10.2/b", 1995, cited=900), work("10.2/c", 2021, cited=5),
            work("10.2/d", 2001, cited=300)]
    monkeypatch.setattr(ingest.openalex, "backward", lambda d, k: sorted(refs, key=lambda w: -w["cited_by"]))
    out = tools.citation_chain("10.1/seed", "backward", k=5)
    shown, note = out.split("\n\n2 referenced works outside the scope are not shown.")
    assert "10.2/a" in shown and "10.2/c" in shown and "10.2/b" not in shown
    assert note.index("10.2/b") < note.index("10.2/d")


def test_forward_chain_passes_scope_filters(tools, con, monkeypatch):
    literature_scope.save_scope(con, 2015, 2025, ["diamond"])
    seen = {}
    monkeypatch.setattr(ingest.openalex, "forward", lambda d, k, f: seen.update(f=f) or [])
    tools.citation_chain("10.1/seed", "forward")
    assert seen["f"] == ["publication_year:2015-2025", "open_access.oa_status:diamond"]


def test_researcher_and_planner_told_scope(tmp_path):
    from manuscript.agents.mcp_session import build_role_server
    db = tmp_path / "s.db"
    c = Database(db)
    with c.transaction():
        c.set_meta("language", "en")
        c.set_meta("citation_style", "ieee")
        c.set_meta("article_type", "review")
    assert "MISSING SETTINGS" in build_role_server("planner", str(db)).instructions  # no scope: do not plan
    literature_scope.save_scope(c, 2016, 2026, ["hybrid", "diamond"])
    with c.transaction():
        c.set_meta("max_refs", "60")
    for role in ("planner", "researcher"):
        assert "LITERATURE SCOPE: 2016–2026; access: diamond, hybrid" in build_role_server(role, str(db)).instructions
    assert "LITERATURE SCOPE" not in build_role_server("writer", str(db)).instructions


def test_cli_literature_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "literature", "--years", "2010-2020", "--access", "hybrid,diamond"])
    main(["--db", db, "literature", "--years", "2012-2022"])  # years only: access is kept
    assert "2012–2022; access: diamond, hybrid" in capsys.readouterr().out
    main(["--db", db, "literature", "--years", "2010-2020", "--access", "journals"])
    main(["--db", db, "literature", "--years", "2011-2021"])  # journal level is kept too
    assert "2011–2021; journal type: hybrid/subscription" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="START-END"):
        main(["--db", db, "literature", "--years", "2010", "--access", "all"])
