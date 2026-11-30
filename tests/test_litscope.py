"""Literatür kapsamı: kullanıcının seçtiği tarih aralığı ve erişim türü tüm taramalara uygulanır."""

import pytest

from makale import citation, litscope, orchestrator, tools
from makale.__main__ import main
from makale.db import connect, set_meta, tx


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "researcher")
    with tx(c):
        set_meta(c, "language", "en")
        set_meta(c, "citation_style", "apa")
        set_meta(c, "article_type", "review")
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Intro"}])
    tools.bind(c, "researcher")
    return c


def work(doi, year, oa="gold", cited=1, pdf=True, src_type="journal", src_oa=None):
    if src_oa is None:  # gold/diamond: açık dergi; diğerleri: abonelikli/hibrit dergi
        src_oa = oa in ("gold", "diamond")
    return {"id": "W" + doi[-1], "doi": doi, "title": f"T {doi}", "year": year, "first_author": "A", "venue": "V",
            "cited_by": cited, "abstract": "", "is_oa": oa != "closed", "oa_status": oa,
            "source_type": src_type, "source_is_oa": src_oa,
            "pdf_urls": ["https://x/p.pdf"] if pdf else [], "referenced_works": []}


# ───────────── Ayar ─────────────

def test_parse_access_presets_and_custom():
    assert litscope.parse_access("all") is None
    assert litscope.parse_scope("journals") == (None, ["hybrid-journal", "oa-journal"])  # dergi düzeyi
    assert litscope.parse_scope("oa-journal, hybrid-journal") == (None, ["hybrid-journal", "oa-journal"])
    assert litscope.parse_access("hybrid, diamond") == ["diamond", "hybrid"]
    with pytest.raises(ValueError, match="Bilinmeyen"):
        litscope.parse_access("free")
    with pytest.raises(ValueError, match="birleştirilemez"):
        litscope.parse_scope("hybrid,hybrid-journal")


def test_journals_preset_is_journal_level_not_article_level(con):
    """Hibrit dergilerin kapalı makaleleri de gelmeli: filtre makalenin değil derginin türüne bakar."""
    litscope.set_scope(con, 2015, 2025, None, litscope.PRESET_JOURNALS["journals"])
    sc = litscope.get(con)
    assert litscope.filters(sc) == ["publication_year:2015-2025", "primary_location.source.type:journal"]
    assert litscope.in_scope(sc, 2020, "closed", "journal", False) == ""        # hibrit dergide kapalı makale
    assert litscope.in_scope(sc, 2020, "diamond", "journal", True) == ""        # ücretsiz dergi
    assert "dergi makalesi değil" in litscope.in_scope(sc, 2020, "green", "repository", True)
    litscope.set_scope(con, 2015, 2025, None, ["hybrid-journal"])
    sc = litscope.get(con)
    assert litscope.filters(sc)[-1] == "primary_location.source.is_oa:false"
    assert "dergi türü oa-journal" in litscope.in_scope(sc, 2020, "gold", "journal", True)
    assert "hibrit/abonelikli" in litscope.describe(sc)
    # dergi kapsamı makale düzeyinde daraltılabilir (ör. yalnızca PDF'i olanlar)
    assert litscope.filters(sc, access=["hybrid"])[1] == "open_access.oa_status:hybrid"


def test_old_journals_preset_is_upgraded(con):
    with tx(con):  # eski sürümün kaydı: makale düzeyi liste, lit_journals yok
        set_meta(con, "lit_from", "2015")
        set_meta(con, "lit_to", "2025")
        set_meta(con, "lit_access", '["gold", "diamond", "hybrid", "bronze"]')
    sc = litscope.get(con)
    assert sc["access"] is None and sc["journals"] == ["hybrid-journal", "oa-journal"]


def test_filters_narrow_ok_widen_needs_reason(con):
    litscope.set_scope(con, 2015, 2025, ["gold", "diamond", "hybrid"])
    sc = litscope.get(con)
    assert litscope.filters(sc) == ["publication_year:2015-2025", "open_access.oa_status:gold|diamond|hybrid"]
    assert litscope.filters(sc, 2020, None, ["hybrid"])[0] == "publication_year:2020-2025"
    with pytest.raises(ValueError, match="kapsamının"):
        litscope.filters(sc, 2005)
    with pytest.raises(ValueError, match="Erişim türü kapsam dışında"):
        litscope.filters(sc, access=["closed"])
    assert litscope.filters(sc, 1990, outside=True)[0] == "publication_year:1990-2025"


def test_search_requires_user_scope(con, monkeypatch):
    monkeypatch.setattr(tools, "openalex_search", lambda q, k, filters: [])
    with pytest.raises(ValueError, match="makale literature"):
        tools.find_related_work("sleep")
    assert "literatür kapsamı" in orchestrator.run_stage(con, "research")[0]
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run]")  # yazım kapsam beklemez


def test_search_applies_scope_and_shows_access(con, monkeypatch):
    seen = {}

    def fake(q, k, filters):
        seen["f"] = filters
        return [work("10.1/a", 2021, "hybrid"), work("10.1/b", 2019, "diamond", pdf=False)]

    monkeypatch.setattr(tools, "openalex_search", fake)
    litscope.set_scope(con, 2015, 2025, None, litscope.PRESET_JOURNALS["journals"])
    out = tools.find_related_work("sleep")
    assert seen["f"] == ["publication_year:2015-2025", "primary_location.source.type:journal"]
    assert "| hybrid+PDF hibrit-dergi" in out and "| diamond oa-dergi" in out and "diamond+PDF" not in out
    tools.find_related_work("sleep classics", from_year=1950, outside_range_reason="kuramsal temel")
    assert seen["f"][0] == "publication_year:1950-2025"
    rep = tools.screening_report()
    assert "kapsam dışı gerekçe: kuramsal temel" in rep


def _meta(year):
    return lambda d: {"title": "T", "authors": "A, B.", "year": year, "venue": "V", "doi": d}


def test_add_source_outside_scope_needs_reason(con, monkeypatch):
    litscope.set_scope(con, 2015, 2025, None, litscope.PRESET_JOURNALS["journals"])
    monkeypatch.setattr(tools, "crossref_lookup", _meta(1998))
    monkeypatch.setattr(tools, "openalex_work_by_doi", lambda d: work(d, 1998, "closed", pdf=False))
    with pytest.raises(ValueError, match="Kapsam dışı: yıl 1998"):
        tools.add_source_doi("10.9/old")
    out = tools.add_source_doi("10.9/old", outside_range_reason="alanı kuran çalışma")
    assert "kapsam dışı — yıl 1998 (2015–2025 dışında) — gerekçe: alanı kuran çalışma" in out
    assert "kapsam dışı dahil: T (1998) — yıl 1998 (2015–2025 dışında) — gerekçe: alanı kuran çalışma" in tools.screening_report()


def test_add_source_closed_access_rejected_when_oa_only(con, monkeypatch):
    litscope.set_scope(con, 2015, 2025, litscope.PRESETS["oa"])
    monkeypatch.setattr(tools, "crossref_lookup", _meta(2020))
    monkeypatch.setattr(tools, "openalex_work_by_doi", lambda d: work(d, 2020, "closed", pdf=False))
    with pytest.raises(ValueError, match="erişim closed"):
        tools.add_source_doi("10.9/closed")


def test_add_source_closed_article_in_hybrid_journal_accepted(con, monkeypatch):
    litscope.set_scope(con, 2015, 2025, None, litscope.PRESET_JOURNALS["journals"])
    monkeypatch.setattr(tools, "crossref_lookup", _meta(2020))
    monkeypatch.setattr(tools, "openalex_work_by_doi", lambda d: work(d, 2020, "closed", pdf=False))
    assert "kapsam dışı" not in tools.add_source_doi("10.9/closed")
    monkeypatch.setattr(tools, "openalex_work_by_doi",
                        lambda d: work(d, 2020, "green", pdf=True, src_type="repository"))
    with pytest.raises(ValueError, match="dergi makalesi değil"):
        tools.add_source_doi("10.9/preprint")


def test_backward_chain_splits_in_and_out_of_scope(con, monkeypatch):
    litscope.set_scope(con, 2015, 2025, None)
    refs = [work("10.2/a", 2018, cited=40), work("10.2/b", 1995, cited=900), work("10.2/c", 2021, cited=5),
            work("10.2/d", 2001, cited=300)]
    monkeypatch.setattr(tools, "openalex_backward", lambda d, k: sorted(refs, key=lambda w: -w["cited_by"]))
    out = tools.citation_chain("10.1/seed", "backward", k=5)
    shown, note = out.split("Kapsam dışında kalan")
    assert "10.2/a" in shown and "10.2/c" in shown and "10.2/b" not in shown
    assert "2 kaynakça eseri gösterilmedi" in note and note.index("10.2/b") < note.index("10.2/d")


def test_forward_chain_passes_scope_filters(con, monkeypatch):
    litscope.set_scope(con, 2015, 2025, ["diamond"])
    seen = {}
    monkeypatch.setattr(tools, "openalex_forward", lambda d, k, f: seen.update(f=f) or [])
    tools.citation_chain("10.1/seed", "forward")
    assert seen["f"] == ["publication_year:2015-2025", "open_access.oa_status:diamond"]


def test_researcher_and_planner_told_scope(tmp_path):
    from makale.server import build_server
    db = tmp_path / "s.db"
    c = connect(db)
    with tx(c):
        set_meta(c, "language", "en")
        set_meta(c, "citation_style", "ieee")
        set_meta(c, "article_type", "review")
    assert "EKSİK AYAR" in build_server("planner", str(db)).instructions  # kapsam yok: plana başlama
    litscope.set_scope(c, 2016, 2026, ["hybrid", "diamond"])
    with tx(c):
        set_meta(c, "max_refs", "60")
    for role in ("planner", "researcher"):
        assert "LİTERATÜR KAPSAMI: 2016–2026; erişim: diamond, hybrid" in build_server(role, str(db)).instructions
    assert "LİTERATÜR KAPSAMI" not in build_server("writer", str(db)).instructions


def test_cli_literature_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "literature", "--years", "2010-2020", "--access", "hybrid,diamond"])
    main(["--db", db, "literature", "--years", "2012-2022"])  # sadece yıl: erişim korunur
    assert "Geçerli literatür kapsamı: 2012–2022; erişim: diamond, hybrid" in capsys.readouterr().out
    main(["--db", db, "literature", "--years", "2010-2020", "--access", "journals"])
    main(["--db", db, "literature", "--years", "2011-2021"])  # dergi düzeyi de korunur
    assert "2011–2021; dergi türü: hibrit/abonelikli" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="BAŞLANGIÇ-BİTİŞ"):
        main(["--db", db, "literature", "--years", "2010", "--access", "all"])
