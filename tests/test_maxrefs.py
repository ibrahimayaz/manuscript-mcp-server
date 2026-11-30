"""En fazla kaynak sayısı: planlamadan önce sorulur; kaynaklar bu sınıra göre eklenir."""

import pytest

from makale import citation, litscope, orchestrator, tools
from makale.__main__ import main
from makale.db import connect, get_meta, set_meta, tx
from makale.ingest import add_source
from makale.server import build_server


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "m.db"
    c = connect(p)
    with tx(c):
        for k, v in (("language", "en"), ("citation_style", "ieee"), ("article_type", "research")):
            set_meta(c, k, v)
    litscope.set_scope(c, 2015, 2025, None)
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Intro"}, {"id": "2", "title": "Related"}])
    return p


def test_planning_blocked_until_max_refs_chosen(db):
    c = connect(db)
    assert any("en fazla kaynak" in m for m in citation.missing_settings(c, literature=True))
    assert "Önce kullanıcı seçmeli" in orchestrator.run_stage(c, "research", dry_run=True)[0]
    assert "EKSİK AYAR" in build_server("planner", str(db)).instructions
    main(["--db", str(db), "literature", "--max-refs", "3"])
    assert citation.missing_settings(c, literature=True) == []
    assert get_meta(c, "max_refs") == "3"


def test_sources_capped_and_budget_told_to_roles(db):
    c = connect(db)
    with tx(c):
        set_meta(c, "max_refs", "2")
    assert citation.max_refs(c) == 2
    add_source(c, title="A"); add_source(c, title="B")
    with pytest.raises(ValueError, match="Kaynak sınırı dolu: 2/2"):
        add_source(c, title="C")
    tools.bind(c, "researcher")
    with pytest.raises(ValueError, match="Kaynak sınırı dolu"):   # ağ sorgusundan önce reddedilir
        tools.add_source_doi("10.1/x")
    assert "en fazla 2 kaynak" in build_server("planner", str(db)).instructions
    assert "KAYNAK BÜTÇESİ: 2/2" in build_server("researcher", str(db)).instructions
    assert "en fazla 2 farklı kaynağa" in build_server("writer", str(db)).instructions
    jobs = orchestrator.plan_stage(c, "research")
    assert jobs and all("KAYNAK SINIRI DOLU (2/2)" in j.prompt for j in jobs)


def test_style_limit_is_stricter_cap(db):
    c = connect(db)
    with tx(c):
        set_meta(c, "citation_style", "nature")   # stil sınırı 50
        set_meta(c, "max_refs", "80")
    assert citation.max_refs(c) == 50
    with tx(c):
        set_meta(c, "max_refs", "30")
    assert citation.max_refs(c) == 30
