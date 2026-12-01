import json
import sqlite3

import pytest

from manuscript.literature import ingest

from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.mcp_server.tools.reviews import consistency_flags


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Yöntem"}])
    tools.assemble_manuscript()
    return c


def review(tools, con, who, decision, overall, issues=(), **subs):
    tools.bind(con, who)
    rep = {"decision": decision, "summary": "s", "scores": {"overall": overall, **subs},
           "issues": [{"section": s, "severity": sev, "text": "t"} for s, sev in issues]}
    return tools.submit_review(json.dumps(rep, ensure_ascii=False))


# ───────────── Scores ─────────────

def test_scores_are_required_and_validated(tools, con):
    tools.bind(con, "reviewer1")
    base = {"decision": "accept", "summary": "s", "issues": []}
    with pytest.raises(ValueError, match="scores"):
        tools.submit_review(json.dumps(base))
    with pytest.raises(ValueError, match="overall"):
        tools.submit_review(json.dumps({**base, "scores": {"overall": 11}}))
    with pytest.raises(ValueError, match="clarity"):
        tools.submit_review(json.dumps({**base, "scores": {"overall": 7, "clarity": 5}}))


def test_consistent_review_has_no_flags(tools, con):
    out = review(tools, con, "reviewer1", "major revision", 4, [("2", "major"), ("1", "minor")], soundness=2)
    assert "score 4/10" in out and "flags" not in out


def test_positivity_bias_flags(tools, con):
    out = review(tools, con, "reviewer2", "minor revision", 8, [("1", "major"), ("2", "major")])
    assert "high score + major issue" in out
    assert "mild decision + several major issues" in out


def test_empty_first_round_review_is_flagged():
    flags = consistency_flags("accept", 9, 0, 0, rnd=1)
    assert any("positivity" in f for f in flags)
    assert consistency_flags("accept", 9, 0, 0, rnd=2) == []  # accepting without issues in round 2 is normal


def test_review_scores_report_and_trend(tools, con):
    review(tools, con, "reviewer1", "major revision", 4, [("2", "major")], soundness=2, contribution=3, clarity=3)
    review(tools, con, "reviewer2", "minor revision", 6, [("1", "minor")])
    tools.bind(con, "editor")
    tools.submit_decision("major revision", "revize")
    review(tools, con, "reviewer1", "minor revision", 7, [("2", "minor")])
    tools.bind(con, "editor")
    rep = tools.review_scores()
    assert "1 | reviewer1 | 4 | 2/3/3 | major revision | 1/0 | -" in rep
    assert "trend reviewer1: 4 → 7" in rep
    assert "trend reviewer2: 6" in rep


def test_old_database_is_migrated(tmp_path):
    p = tmp_path / "old.db"
    raw = sqlite3.connect(p)
    raw.execute("CREATE TABLE reviews(round INTEGER, reviewer TEXT, decision TEXT, summary TEXT, raw TEXT, "
                "created TEXT, PRIMARY KEY(round, reviewer))")
    raw.commit()
    raw.close()
    c = Database(p)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(reviews)")}
    assert {"overall", "scores"} <= cols


# ───────────── OpenAlex ─────────────

def test_reconstruct_abstract():
    inv = {"Deep": [0], "learning": [1, 4], "improves": [2], "machine": [3]}
    assert ingest.reconstruct_abstract(inv) == "Deep learning improves machine learning"
    assert ingest.reconstruct_abstract(None) == ""


class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


WORK = {
    "doi": "https://doi.org/10.1/ABC", "title": "Okul başarısı ve uyku", "publication_year": 2022,
    "authorships": [{"author": {"display_name": "A. Kaya"}}, {"author": {"display_name": "B. Demir"}}],
    "primary_location": {"source": {"display_name": "Eğitim Dergisi"}}, "cited_by_count": 42,
    "abstract_inverted_index": {"Sleep": [0], "predicts": [1], "grades": [2]},
}


def test_find_related_work_marks_existing_sources(tools, con, monkeypatch):
    calls = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.update(url=url, params=params, headers=headers)
        return FakeResp({"results": [WORK]})

    monkeypatch.setattr(ingest.httpx, "get", fake_get)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    SourceLibrary(con).add(title="Okul başarısı ve uyku", doi="10.1/abc")
    from manuscript.profiles import literature_scope
    literature_scope.save_scope(con, 2010, 2025, None)
    tools.bind(con, "researcher")
    out = tools.find_related_work("uyku okul başarısı", k=5, from_year=2020)
    assert "10.1/abc | 2022 | A. Kaya et al." in out and "[registered S-001]" in out
    assert "Sleep predicts grades" in out
    assert calls["params"]["filter"] == "publication_year:2020-2025"
    assert "Authorization" not in calls["headers"]


def test_openalex_key_sent_as_bearer_when_set(monkeypatch):
    seen = {}
    monkeypatch.setenv("OPENALEX_API_KEY", "k123")
    monkeypatch.setattr(ingest.httpx, "get",
                        lambda url, params=None, headers=None, timeout=None:
                        seen.update(headers=headers) or FakeResp({"results": []}))
    ingest.openalex.search("x")
    assert seen["headers"]["Authorization"] == "Bearer k123"


def test_add_source_doi_stores_abstract_for_note_verification(tools, con, monkeypatch):
    monkeypatch.setattr(ingest.crossref, "lookup", lambda doi: {
        "title": "Uyku", "authors": "Kaya, A.", "year": 2022, "venue": "Eğitim Dergisi", "doi": doi})
    monkeypatch.setattr(ingest.openalex, "work_by_doi", lambda doi: {
        "abstract": "Sleep duration predicts grades in 1,200 students.", "pdf_urls": []})
    tools.bind(con, "researcher")
    out = tools.add_source_doi("10.1/xyz")
    assert "abstract on page 0" in out and "no open-access PDF" in out
    assert "verified" in tools.add_note("S-001", "Uyku süresi notları yordar (n=1.200).",
                                          "predicts grades in 1,200 students", page=0)
    with pytest.raises(ValueError, match="rejected"):
        tools.add_note("S-001", "uydurma", "causes higher grades", page=0)
    assert "[S-001 abstract · level 1" in tools.get_notes(["N-0001"])
