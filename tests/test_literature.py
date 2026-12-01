"""Literature research: coverage, research stage, OA PDF, screening log, citation chain, semantic search."""

import pytest

from manuscript.agents import orchestrator
from manuscript.literature import ingest, semantic
from manuscript.literature.ingest import OpenAlexClient, PdfFetcher, SourceLibrary
from manuscript.literature.screening import ScreeningDecision
from manuscript.mcp_server.services import coverage_rows
from manuscript.profiles import literature_scope
from manuscript.storage.database import Database

PAGE = "Results: 34% of participants improved after 12 weeks of training."


@pytest.fixture
def db(tools, tmp_path):
    d = Database(tmp_path / "t.db")
    tools.bind(d, "admin")
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "Uyku ve başarı ilişkisi"},
        {"id": "2", "title": "Yöntem", "goal": "Ölçüm araçları"},
    ])
    SourceLibrary(d).add(title="Study", doi="10.1/a", pages=[PAGE])
    literature_scope.save_scope(d, 2000, 2026, None)
    return d


def work(doi, title="T", cited=5, pdf=None, wid="W1"):
    return {"id": wid, "doi": doi, "title": title, "year": 2022, "first_author": "A", "venue": "V",
            "cited_by": cited, "abstract": "abs", "is_oa": bool(pdf), "pdf_urls": [pdf] if pdf else [],
            "oa_status": "gold" if pdf else "closed",
            "referenced_works": []}


def set_meta(db, key, value):
    with db.transaction():
        db.set_meta(key, value)


# ───────────── 1. Coverage + research stage ─────────────

def test_notes_tagged_to_sections_drive_coverage(tools, db):
    with pytest.raises(ValueError, match="Unknown section"):
        tools.add_note("S-001", "c", "34% of participants improved", sections=["9"])
    tools.add_note("S-001", "34% improved", "34% of participants improved", sections=["1"])
    tools.add_note("S-001", "12 weeks", "after 12 weeks of training")
    tools.tag_note("N-0002", ["1", "2"])
    rows = {r["id"]: r for r in coverage_rows(db)}
    assert rows["1"]["verified"] == 2 and rows["2"]["verified"] == 1
    assert "N-0001" in tools.get_section_notes("1") and "N-0001" not in tools.get_section_notes("2")
    assert "missing sections: 1, 2" in tools.section_coverage()  # default threshold 5


def test_research_stage_targets_only_weak_sections(tools, db):
    set_meta(db, "min_notes", "1")
    tools.add_note("S-001", "34% improved", "34% of participants improved", sections=["1"])
    jobs = orchestrator.plan_stage(db, "research")
    assert [j.payload for j in jobs] == ["2"]
    assert jobs[0].role == "researcher" and "0/1" in jobs[0].prompt


# ───────────── 2. Open-access PDF ─────────────

def test_add_source_doi_downloads_open_access_pdf(tools, db, monkeypatch):
    monkeypatch.setattr(ingest.crossref, "lookup", lambda d: {
        "title": "OA", "authors": "", "year": 2024, "venue": "", "doi": d})
    monkeypatch.setattr(ingest.openalex, "work_by_doi", lambda d: work(d, pdf="https://x/a.pdf"))
    monkeypatch.setattr(ingest.pdf_fetcher, "fetch_fulltext",
                        lambda urls, dest: (["Page one text.", "Effect size was 0.42."], "full text 2 pages"))
    out = tools.add_source_doi("10.9/oa")
    assert "full text 2 pages" in out
    assert tools.read_source_page("S-002", 2) == "Effect size was 0.42."
    assert "verified" in tools.add_note("S-002", "Effect 0.42", "Effect size was 0.42", page=2)


def test_attach_fulltext_keeps_abstract_page(db, tmp_path):
    lib = SourceLibrary(db)
    lib.add_abstract("S-001", "Abstract text.")
    lib.attach_fulltext("S-001", ["New page one."], tmp_path / "s.pdf")
    pages = {r["page"]: r["text"] for r in db.execute("SELECT page, text FROM pages WHERE source_id='S-001'")}
    assert pages == {0: "Abstract text.", 1: "New page one."}
    assert db.execute("SELECT path FROM sources WHERE id='S-001'").fetchone()["path"] == str(tmp_path / "s.pdf")


def test_duplicate_doi_rejected(db):
    with pytest.raises(ValueError, match="already registered: S-001"):
        SourceLibrary(db).add(title="Again", doi="https://doi.org/10.1/A")


def test_download_rejects_non_pdf(tmp_path):
    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self):
            yield b"<html>login</html>"

    class Http:
        @staticmethod
        def stream(*a, **k):
            return Stream()

    fetcher = PdfFetcher(http=Http())
    with pytest.raises(ValueError, match="did not return a PDF"):
        fetcher.download("https://x", tmp_path / "a.pdf")
    assert not (tmp_path / "a.part").exists()
    pages, msg = fetcher.fetch_fulltext(["https://x"], tmp_path / "a.pdf")
    assert pages == [] and "not retrieved" in msg


# ───────────── 3. Screening log ─────────────

def test_screening_log_and_prisma_report(tools, db, monkeypatch):
    monkeypatch.setattr(ingest.openalex, "search", lambda q, k, filters: [
        work("10.2/x", "Relevant"), work("10.2/y", "Off topic"), work("10.2/z", "Maybe")])
    tools.bind(db, "researcher")
    out = tools.find_related_work("sleep achievement", k=3, from_year=2020)
    assert "10.2/x" in out
    assert {r["decision"] for r in db.execute("SELECT decision FROM screening")} == {ScreeningDecision.PENDING}
    monkeypatch.setattr(ingest.crossref, "lookup", lambda d: {
        "title": "Relevant", "authors": "", "year": 2022, "venue": "", "doi": d})
    monkeypatch.setattr(ingest.openalex, "work_by_doi", lambda d: None)
    tools.add_source_doi("10.2/x", fetch_pdf=False)
    with pytest.raises(ValueError, match="reason is required"):
        tools.screen("10.2/y", "excluded")
    tools.screen("10.2/y", "excluded", "off topic")
    with pytest.raises(ValueError, match="already included"):
        tools.screen("10.2/x", "excluded", "changed my mind")  # an included work cannot be dropped silently
    again = tools.find_related_work("sleep achievement", k=3)  # marked on a repeated search
    assert "[registered S-002]" in again and "Off topic | V | cited 5 | closed [excluded]" in again
    rep = tools.screening_report()
    assert "| openalex | sleep achievement | publication_year:2020-2026 | 3 |" in rep
    assert literature_scope.describe(literature_scope.load_scope(db)) in rep
    assert "Records found by searches: 6" in rep
    assert "unique records with a DOI): 3" in rep
    assert "Added by other means (direct DOI/PDF): 1" in rep  # S-001 from the fixture
    assert "Excluded: 1" in rep and "off topic: 1" in rep
    assert "Awaiting assessment: 1" in rep and "Included: 1" in rep


# ───────────── 4. Citation chain ─────────────

class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


class FakeHttp:
    """Answers OpenAlex GETs with `handler(url, params)` and records the params."""

    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(params)
        return FakeResp(self.handler(url, params))


def raw(wid, doi, cited):
    return {"id": f"https://openalex.org/{wid}", "doi": f"https://doi.org/{doi}", "title": wid,
            "publication_year": 2020, "cited_by_count": cited}


def test_backward_chain_ranks_references_by_citations():
    seed = {**raw("W0", "10.0/seed", 1), "referenced_works": [f"https://openalex.org/W{i}" for i in (1, 2, 3)]}
    http = FakeHttp(lambda url, params: seed if url.endswith("doi:10.0/seed") else
                    {"results": [raw("W1", "10.0/a", 5), raw("W2", "10.0/b", 50), raw("W3", "10.0/c", 9)]})
    out = OpenAlexClient(http=http).backward("https://doi.org/10.0/SEED", k=2)
    assert [w["doi"] for w in out] == ["10.0/b", "10.0/c", "10.0/a"]  # cut happens after the scope filter
    assert http.calls[1]["filter"] == "openalex_id:W1|W2|W3"


def test_forward_chain_uses_cites_filter():
    http = FakeHttp(lambda url, params: raw("W77", "10.0/seed", 1) if "doi:" in url else
                    {"results": [raw("W8", "10.0/later", 3)]})
    out = OpenAlexClient(http=http).forward("10.0/seed", k=5, filters=["publication_year:2015-2025"])
    assert http.calls[1]["filter"] == "cites:W77,publication_year:2015-2025"
    assert http.calls[1]["sort"] == "cited_by_count:desc"
    assert out[0]["doi"] == "10.0/later"


def test_citation_chain_tool_logs_search(tools, db, monkeypatch):
    monkeypatch.setattr(ingest.openalex, "backward", lambda d, k: [work("10.3/r")])
    tools.citation_chain("10.1/A", "backward", 5)
    assert "| openalex:backward | 10.1/a |" in tools.screening_report()


# ───────────── 5. Semantic search ─────────────

VOCAB = {"uyku": 0, "sleep": 0, "başarı": 1, "grades": 1, "achievement": 1, "egzersiz": 2, "exercise": 2}


def fake_embedder(texts):
    out = []
    for t in texts:
        v = [0.0, 0.0, 0.0, 0.01]
        for w in t.lower().replace(".", " ").split():
            if w in VOCAB:
                v[VOCAB[w]] += 1.0
        out.append(v)
    return out


def test_semantic_search_finds_cross_language_notes(tools, db, monkeypatch):
    SourceLibrary(db).add(title="EN", pages=["Sleep predicts grades. Exercise helps memory."])
    tools.add_note("S-002", "Sleep and grades", "Sleep predicts grades")
    tools.add_note("S-002", "Exercise", "Exercise helps memory")
    # A keyword search with a Turkish query cannot find the English note
    assert "no matching notes" in tools.search_notes("uyku başarı")
    monkeypatch.setattr(semantic, "default_embedder", lambda: fake_embedder)
    out = tools.search_notes("uyku başarı", k=1)
    assert out.startswith("N-0001")
    # Vectors persist; only a newly added note gets indexed
    index = semantic.SemanticIndex(db, fake_embedder)
    assert index.index_missing() == 0
    tools.add_note("S-002", "Exercise again", "Exercise helps memory")
    assert index.index_missing() == 1


def test_semantic_index_disabled_by_env(db, monkeypatch):
    monkeypatch.setenv("MANUSCRIPT_SEMANTIC", "0")
    assert semantic.default_embedder() is None and semantic.SemanticIndex.open(db) is None


def test_results_and_methods_sections_exempt_from_note_threshold(tools, db):
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "g"},
        {"id": "2", "title": "Yöntem", "goal": "g", "kind": "methods"},
        {"id": "3", "title": "Bulgular", "goal": "g", "kind": "results"},
    ])
    set_meta(db, "min_notes", "2")
    rows = {r["id"]: r for r in coverage_rows(db)}
    assert not rows["1"]["ok"] and rows["2"]["ok"] and rows["3"]["ok"] and rows["2"]["exempt"]
    out = tools.section_coverage()
    assert "missing sections: 1" in out and out.count("exempt (results/methods)") == 2
    assert [j.payload for j in orchestrator.plan_stage(db, "research")] == ["1"]   # no research for exempt sections
    assert "[methods]" in tools.get_outline()
    with pytest.raises(ValueError, match="methods"):
        tools.set_outline([{"id": "1", "title": "Giriş", "kind": "yanlis"}])
