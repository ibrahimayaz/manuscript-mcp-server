"""Maximum number of references: asked before planning; sources are added within this cap."""

import pytest

from manuscript.profiles import citation
from manuscript.profiles.project_settings import missing_settings

from manuscript.profiles import literature_scope

from manuscript.agents import orchestrator

from manuscript.cli.main import main
from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.mcp_session import build_role_server


@pytest.fixture
def db(tools, tmp_path):
    p = tmp_path / "m.db"
    c = Database(p)
    with c.transaction():
        for k, v in (("language", "en"), ("citation_style", "ieee"), ("article_type", "research")):
            c.set_meta(k, v)
    literature_scope.save_scope(c, 2015, 2025, None)
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Intro"}, {"id": "2", "title": "Related"}])
    return p


def test_planning_blocked_until_max_refs_chosen(db):
    c = Database(db)
    assert any("maximum number of references" in m for m in missing_settings(c, literature=True))
    assert "must choose first" in orchestrator.run_stage(c, "research", dry_run=True)[0]
    assert "MISSING SETTINGS" in build_role_server("planner", str(db)).instructions
    main(["--db", str(db), "literature", "--max-refs", "3"])
    assert missing_settings(c, literature=True) == []
    assert c.get_meta("max_refs") == "3"


def test_sources_capped_and_budget_told_to_roles(tools, db):
    c = Database(db)
    with c.transaction():
        c.set_meta("max_refs", "2")
    assert citation.max_refs(c) == 2
    SourceLibrary(c).add(title="A"); SourceLibrary(c).add(title="B")
    with pytest.raises(ValueError, match="Source limit reached: 2/2"):
        SourceLibrary(c).add(title="C")
    tools.bind(c, "researcher")
    with pytest.raises(ValueError, match="Reference cap reached"):   # rejected before the network lookup
        tools.add_source_doi("10.1/x")
    assert "at most 2 references" in build_role_server("planner", str(db)).instructions
    assert "REFERENCE BUDGET: 2/2" in build_role_server("researcher", str(db)).instructions
    assert "at most 2 distinct references" in build_role_server("writer", str(db)).instructions
    jobs = orchestrator.plan_stage(c, "research")
    assert jobs and all("REFERENCE LIMIT REACHED (2/2)" in j.prompt for j in jobs)


def test_style_limit_is_stricter_cap(db):
    c = Database(db)
    with c.transaction():
        c.set_meta("citation_style", "nature")   # the style caps at 50
        c.set_meta("max_refs", "80")
    assert citation.max_refs(c) == 50
    with c.transaction():
        c.set_meta("max_refs", "30")
    assert citation.max_refs(c) == 30
