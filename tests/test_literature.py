"""Literatür araştırması: kapsam, research aşaması, OA PDF, tarama kaydı, atıf zinciri, anlam araması."""

import pytest

from makale import ingest, orchestrator, semantic, tools
from makale.db import connect
from makale.ingest import add_source

PAGE = "Results: 34% of participants improved after 12 weeks of training."


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "Uyku ve başarı ilişkisi"},
        {"id": "2", "title": "Yöntem", "goal": "Ölçüm araçları"},
    ])
    add_source(c, title="Çalışma", doi="10.1/a", pages=[PAGE])
    from makale import litscope
    litscope.set_scope(c, 2000, 2026, None)
    return c


def work(doi, title="T", cited=5, pdf=None, wid="W1"):
    return {"id": wid, "doi": doi, "title": title, "year": 2022, "first_author": "A", "venue": "V",
            "cited_by": cited, "abstract": "abs", "is_oa": bool(pdf), "pdf_urls": [pdf] if pdf else [],
            "oa_status": "gold" if pdf else "closed",
            "referenced_works": []}


# ───────────── 1. Kapsam + research aşaması ─────────────

def test_notes_tagged_to_sections_drive_coverage(con):
    with pytest.raises(ValueError, match="Bilinmeyen bölüm"):
        tools.add_note("S-001", "c", "34% of participants improved", sections=["9"])
    tools.add_note("S-001", "%34 iyileşti", "34% of participants improved", sections=["1"])
    tools.add_note("S-001", "12 hafta", "after 12 weeks of training")
    tools.tag_note("N-0002", ["1", "2"])
    rows = {r["id"]: r for r in tools.coverage_rows()}
    assert rows["1"]["verified"] == 2 and rows["2"]["verified"] == 1
    assert "N-0001" in tools.get_section_notes("1") and "N-0001" not in tools.get_section_notes("2")
    assert "eksik bölümler: 1, 2" in tools.section_coverage()  # varsayılan eşik 5


def test_research_stage_targets_only_weak_sections(con):
    from makale.db import set_meta, tx
    with tx(con):
        set_meta(con, "min_notes", "1")
    tools.add_note("S-001", "%34 iyileşti", "34% of participants improved", sections=["1"])
    jobs = orchestrator.plan_stage(con, "research")
    assert [j.payload for j in jobs] == ["2"]
    assert jobs[0].role == "researcher" and "0/1" in jobs[0].prompt


# ───────────── 2. Açık erişim PDF ─────────────

def test_add_source_doi_downloads_open_access_pdf(con, monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "crossref_lookup", lambda d: {
        "title": "OA", "authors": "", "year": 2024, "venue": "", "doi": d})
    monkeypatch.setattr(tools, "openalex_work_by_doi", lambda d: work(d, pdf="https://x/a.pdf"))
    monkeypatch.setattr(tools, "try_fetch_fulltext",
                        lambda urls, dest: (["Sayfa bir metni.", "Effect size was 0.42."], "tam metin 2 sayfa"))
    out = tools.add_source_doi("10.9/oa")
    assert "tam metin 2 sayfa" in out
    assert tools.read_source_page("S-002", 2) == "Effect size was 0.42."
    assert "doğrulandı" in tools.add_note("S-002", "Etki 0.42", "Effect size was 0.42", page=2)


def test_download_rejects_non_pdf(monkeypatch, tmp_path):
    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self):
            yield b"<html>login</html>"

    monkeypatch.setattr(ingest.httpx, "stream", lambda *a, **k: Stream())
    with pytest.raises(ValueError, match="PDF döndürmedi"):
        ingest.download_pdf("https://x", tmp_path / "a.pdf")
    assert not (tmp_path / "a.part").exists()
    pages, msg = ingest.try_fetch_fulltext(["https://x"], tmp_path / "a.pdf")
    assert pages == [] and "alınamadı" in msg


# ───────────── 3. Tarama kaydı ─────────────

def test_screening_log_and_prisma_report(con, monkeypatch):
    monkeypatch.setattr(tools, "openalex_search", lambda q, k, filters: [
        work("10.2/x", "İlgili"), work("10.2/y", "Konu dışı"), work("10.2/z", "Belki")])
    tools.bind(con, "researcher")
    out = tools.find_related_work("uyku başarı", k=3, from_year=2020)
    assert "10.2/x" in out
    monkeypatch.setattr(tools, "crossref_lookup", lambda d: {
        "title": "İlgili", "authors": "", "year": 2022, "venue": "", "doi": d})
    monkeypatch.setattr(tools, "openalex_work_by_doi", lambda d: None)
    tools.add_source_doi("10.2/x", fetch_pdf=False)
    with pytest.raises(ValueError, match="gerekçe"):
        tools.screen("10.2/y", "hariç")
    tools.screen("10.2/y", "hariç", "konu dışı")
    with pytest.raises(ValueError, match="dahil"):
        tools.screen("10.2/x", "hariç", "fikir değişti")  # dahil edilen sessizce çıkarılamaz
    again = tools.find_related_work("uyku başarı", k=3)  # tekrar aramada işaretli
    assert "[kayıtlı S-002]" in again and "Konu dışı | V | atıf 5 | closed [hariç]" in again
    rep = tools.screening_report()
    assert "| openalex | uyku başarı | publication_year:2020-2026 | 3 |" in rep
    assert "Kapsam: 2000–2026; erişim: tüm erişim türleri" in rep
    assert "Taramalarda bulunan kayıt: 6" in rep
    assert "tekil kayıt): 3" in rep
    assert "Diğer yollarla eklenen (doğrudan DOI/PDF): 1" in rep  # fixture'daki S-001
    assert "Hariç bırakılan: 1" in rep and "konu dışı: 1" in rep
    assert "Değerlendirme bekleyen: 1" in rep and "Dahil edilen: 1" in rep


# ───────────── 4. Atıf zinciri ─────────────

class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def raw(wid, doi, cited):
    return {"id": f"https://openalex.org/{wid}", "doi": f"https://doi.org/{doi}", "title": wid,
            "publication_year": 2020, "cited_by_count": cited}


def test_backward_chain_ranks_references_by_citations(monkeypatch):
    seed = {**raw("W0", "10.0/seed", 1), "referenced_works": [f"https://openalex.org/W{i}" for i in (1, 2, 3)]}
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params)
        if url.endswith("doi:10.0/seed"):
            return FakeResp(seed)
        return FakeResp({"results": [raw("W1", "10.0/a", 5), raw("W2", "10.0/b", 50), raw("W3", "10.0/c", 9)]})

    monkeypatch.setattr(ingest.httpx, "get", fake_get)
    out = ingest.openalex_backward("https://doi.org/10.0/SEED", k=2)
    assert [w["doi"] for w in out] == ["10.0/b", "10.0/c", "10.0/a"]  # kesme, kapsam filtresinden sonra
    assert calls[1]["filter"] == "openalex_id:W1|W2|W3"


def test_forward_chain_uses_cites_filter(monkeypatch):
    seen = []

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.append(params)
        if "doi:" in url:
            return FakeResp(raw("W77", "10.0/seed", 1))
        return FakeResp({"results": [raw("W8", "10.0/later", 3)]})

    monkeypatch.setattr(ingest.httpx, "get", fake_get)
    out = ingest.openalex_forward("10.0/seed", k=5, filters=["publication_year:2015-2025"])
    assert seen[1]["filter"] == "cites:W77,publication_year:2015-2025" and seen[1]["sort"] == "cited_by_count:desc"
    assert out[0]["doi"] == "10.0/later"


def test_citation_chain_tool_logs_search(con, monkeypatch):
    monkeypatch.setattr(tools, "openalex_backward", lambda d, k: [work("10.3/r")])
    tools.citation_chain("10.1/A", "backward", 5)
    assert "| openalex:backward | 10.1/a |" in tools.screening_report()


# ───────────── 5. Anlam tabanlı arama ─────────────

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


def test_semantic_search_finds_cross_language_notes(con, monkeypatch):
    add_source(con, title="EN", pages=["Sleep predicts grades. Exercise helps memory."])
    tools.add_note("S-002", "Sleep and grades", "Sleep predicts grades")
    tools.add_note("S-002", "Exercise", "Exercise helps memory")
    # Kelime araması Türkçe sorguyla İngilizce notu bulamaz
    assert "eşleşen not yok" in tools.search_notes("uyku başarı")
    monkeypatch.setenv("MAKALE_SEMANTIC", "1")
    monkeypatch.setattr(semantic, "_embedder", fake_embedder)
    out = tools.search_notes("uyku başarı", k=1)
    assert out.startswith("N-0001")
    # Vektörler kalıcı; yeni not eklenince sadece o indekslenir
    assert semantic.index_missing(con) == 0
    tools.add_note("S-002", "Exercise again", "Exercise helps memory")
    assert semantic.index_missing(con) == 1


def test_results_and_methods_sections_exempt_from_note_threshold(con):
    from makale.db import set_meta, tx
    tools.set_outline([
        {"id": "1", "title": "Giriş", "goal": "g"},
        {"id": "2", "title": "Yöntem", "goal": "g", "kind": "methods"},
        {"id": "3", "title": "Bulgular", "goal": "g", "kind": "results"},
    ])
    with tx(con):
        set_meta(con, "min_notes", "2")
    rows = {r["id"]: r for r in tools.coverage_rows()}
    assert not rows["1"]["ok"] and rows["2"]["ok"] and rows["3"]["ok"] and rows["2"]["exempt"]
    out = tools.section_coverage()
    assert "eksik bölümler: 1" in out and out.count("muaf (bulgu/yöntem)") == 2
    assert [j.payload for j in orchestrator.plan_stage(con, "research")] == ["1"]   # muaf bölüme araştırma yok
    assert "[yöntem]" in tools.get_outline()
    with pytest.raises(ValueError, match="methods"):
        tools.set_outline([{"id": "1", "title": "Giriş", "kind": "yanlis"}])
