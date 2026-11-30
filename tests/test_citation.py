"""Makale dili + atıf stili: kullanıcı seçimi, planlamaya etkisi, etiketler, önizleme, Pandoc çıktısı."""

import asyncio
import shutil

import pytest

from makale import checks, citation, export, orchestrator, tools
from makale.__main__ import main
from makale.db import connect, set_meta, tx
from makale.ingest import add_source
from makale.server import build_server

PAGE = "Results: 34% of participants improved after 12 weeks."


def settings(con, lang=None, style=None, atype="review"):
    with tx(con):
        set_meta(con, "article_type", atype)
        if lang:
            set_meta(con, "language", lang)
        if style:
            set_meta(con, "citation_style", style)


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_brief(title="Sleep and Grades")
    tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Results"}])
    add_source(c, title="Sleep study", authors="Çelik, A.; Demir, B.; Kaya, C.", year=2022,
               venue="J. Sleep", doi="10.1/a", pages=[PAGE])
    add_source(c, title="Second study", authors="Çelik, D.", year=2022, doi="10.1/b", pages=["Grades rose."])
    add_source(c, title="Third", authors="Arslan, E.; Bulut, F.", year=2019, pages=["Older finding."])
    tools.add_note("S-001", "34% improved", "34% of participants improved", page=1)
    tools.add_note("S-002", "grades rose", "Grades rose", page=1)
    tools.add_note("S-003", "older", "Older finding", page=1)
    return c


TEXT = ("@N-0001 reported that 34% of participants improved [N-0001]. "
        "Earlier work found similar effects [N-0003, N-0002]. "
        "One study states that “Grades rose” [N-0002].")


# ───────────── Seçim zorunlu ve planlamayı belirliyor ─────────────

def test_writing_blocked_until_user_chooses(con):
    with tx(con):
        con.execute("DELETE FROM meta WHERE key='article_type'")
    # dil, atıf stili ve makale tipi seçilmese de varsayılan (İngilizce + IEEE + araştırma) kullanılır
    from makale import articletype
    assert citation.missing_settings(con) == []
    assert (citation.lang_key(con), citation.style_key(con)) == ("en", "ieee")
    assert citation.profile(con)["name"] == "IEEE" and not citation.style_chosen(con)
    assert articletype.type_key(con) == "research" and not articletype.type_chosen(con)
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run] writer")
    # literatür kapsamı ise hâlâ kullanıcının seçimidir
    msg = orchestrator.run_stage(con, "research")[0]
    assert "Önce kullanıcı seçmeli" in msg and "literatür kapsamı" in msg


def instructions(role, db):
    server = build_server(role, str(db))
    return server.instructions


def test_planner_told_to_ask_when_unset(tmp_path):
    instr = instructions("planner", tmp_path / "p.db")
    assert "EKSİK AYAR" in instr and "Plana BAŞLAMA" in instr


def test_planning_rules_follow_style_and_language(tmp_path):
    db = tmp_path / "p.db"
    c = connect(db)
    settings(c, "en", "nature")
    from makale import litscope
    litscope.set_scope(c, 2015, 2025, None, litscope.PRESET_JOURNALS["journals"])
    with tx(c):
        set_meta(c, "max_refs", "80")
    planner = instructions("planner", db)
    assert "MAKALE DİLİ: English" in planner and "Nature" in planner and "en fazla 50 kaynak" in planner
    assert "LİTERATÜR KAPSAMI: 2015–2025; dergi türü: hibrit/abonelikli dergiler" in planner
    writer = instructions("writer", db)
    assert "Kaya et al.³" in writer and "Numaralı stilde" in writer
    settings(c, "tr", "apa")
    writer = instructions("writer", db)
    assert "MAKALE DİLİ: Türkçe" in writer and "(Kaya, 2022)" in writer and "cümle içi atıf" in writer
    assert "ATIF STİLİ" not in instructions("reviewer1", db)  # hakem talimatı değişmez


# ───────────── Etiketler ve kontroller ─────────────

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


def test_copyedit_cannot_drop_narrative_tag(con):
    tools.write_section("1", TEXT, expected_version=0)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="atıflar"):
        tools.copyedit_patch("1", [{"old": "@N-0001 reported", "new": "Çelik et al. reported"}], 1)


# ───────────── Önizleme (hakem metni) ─────────────

def preview(con):
    tools.bind(con, "admin")
    tools.write_section("1", TEXT, expected_version=json_version(con))
    return tools.get_manuscript() if tools.assemble_manuscript() else ""


def json_version(con):
    return con.execute("SELECT version FROM sections WHERE id='1'").fetchone()["version"]


def test_preview_apa_english(con):
    settings(con, "en", "apa")
    text = preview(con)
    assert "Çelik et al. (2022) reported" in text
    assert "improved (Çelik et al., 2022)." in text
    assert "(Arslan and Bulut, 2019; Çelik, 2022)" in text
    assert "## References" in text
    refs = text.split("## References")[1].strip().splitlines()
    assert refs[0].startswith("Arslan") and not refs[0].startswith("[")  # alfabetik, numarasız


def test_preview_apa_turkish_terms(con):
    settings(con, "tr", "apa")
    text = preview(con)
    assert "Çelik vd. (2022)" in text and "Arslan ve Bulut, 2019" in text and "## Kaynakça" in text


def test_preview_ieee_numeric(con):
    settings(con, "en", "ieee")
    text = preview(con)
    assert "Çelik et al. [1] reported" in text and "improved [1]." in text and "effects [2, 3]." in text
    assert "[1] Çelik, A.; Demir, B.; Kaya, C. (2022). Sleep study." in text


# ───────────── Pandoc dönüşümü ─────────────

def test_bib_keys_ascii_and_unique(con):
    keys = citation.bib_keys(list(con.execute("SELECT * FROM sources ORDER BY id")))
    assert keys == {"S-001": "celik2022", "S-002": "celik2022a", "S-003": "arslan2019"}


def test_pandoc_markdown_and_bibtex(con):
    settings(con, "en", "apa")
    tools.write_section("1", TEXT, expected_version=0)
    md, bib, warnings = export.build_sources(con)
    assert '"lang": ' not in md and 'lang: "en-US"' in md and 'reference-section-title: "References"' in md
    assert "@celik2022 reported" in md
    assert "improved [@celik2022]." in md
    assert "effects [@arslan2019; @celik2022a]." in md
    assert "“Grades rose” [@celik2022a, p. 1]." in md  # doğrudan alıntıya sayfa eklendi
    assert "@article{celik2022," in bib and "author = {Çelik, A. and Demir, B. and Kaya, C.}" in bib
    assert "@misc{arslan2019," in bib and "Bölüm 2 boş" in warnings


def test_pandoc_turkish_page_label_and_numeric_narrative(con):
    tools.write_section("1", TEXT, expected_version=0)
    settings(con, "tr", "apa")
    md, _, _ = export.build_sources(con)
    assert "[@celik2022a, s. 1]" in md
    settings(con, "en", "ieee")
    md, _, _ = export.build_sources(con)
    assert "Çelik et al. [@celik2022] reported" in md   # numaralı stilde yazar adı tablodan
    assert "“Grades rose” [@celik2022a]." in md          # numaralı stilde sayfa eklenmez


@pytest.mark.skipif(not shutil.which("pandoc"), reason="pandoc yok")
def test_docx_export_end_to_end(con, tmp_path, monkeypatch):
    settings(con, "en", "apa")
    monkeypatch.setattr(export, "ensure_csl", lambda c: (None, "test: CSL indirilmedi"))
    tools.write_section("1", TEXT, expected_version=0)
    report = export.export(con, ["docx"], tmp_path / "out")
    assert any(line.startswith("docx: ") and "HATA" not in line for line in report), report
    assert (tmp_path / "out" / "manuscript.docx").stat().st_size > 5000


# ───────────── CLI ─────────────

def test_cli_init_with_choices(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    main(["--db", str(tmp_path / "c.db"), "init", "--title", "T", "--language", "tr", "--style", "ieee",
          "--years", "2015-2025", "--access", "journals", "--type", "review", "--max-refs", "120"])
    out = capsys.readouterr().out
    assert "Makale dili: Türkçe" in out and "Atıf stili: IEEE" in out and "SEÇİLMEDİ" not in out
    assert "Literatür kapsamı: 2015–2025; dergi türü: hibrit/abonelikli dergiler (kapalı makaleler dahil) + açık" in out


def test_cli_init_without_choices_reminds(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    main(["--db", str(tmp_path / "c.db"), "init", "--title", "T"])  # terminal değil: varsayılanlar kaydedilir
    out = capsys.readouterr().out
    assert "Makale dili: English" in out and "Atıf stili: IEEE" in out
    assert "Makale tipi: Araştırma makalesi" in out
    rest = out.split("SEÇİLMEDİ: ")[1]
    assert rest.startswith("literatür kapsamı") and "makale tipi" not in rest and "makale dili" not in rest


def test_cli_custom_csl_requires_family(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "j.csl").write_text("<style/>", encoding="utf-8")
    with pytest.raises(SystemExit, match="--family"):
        main(["--db", str(tmp_path / "c.db"), "style", str(tmp_path / "j.csl")])
    main(["--db", str(tmp_path / "c.db"), "style", str(tmp_path / "j.csl"), "--family", "numeric"])
    assert citation.profile(connect(tmp_path / "c.db"))["family"] == "numeric"
