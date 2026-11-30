"""Makale tipi: iskelet ve planlama; araştırma makalesinde bulgular YALNIZCA kullanıcının verisinden gelir."""

import json

import pytest

from makale import articletype, checks, export, litscope, orchestrator, results, tools
from makale.__main__ import main
from makale.db import connect, set_meta, tx
from makale.ingest import add_source
from makale.server import build_server

CSV = "grup;n;ortalama\nDeney;120;3,4\nKontrol;118;2,9\n"


def setup(con, atype, lang="tr"):
    with tx(con):
        set_meta(con, "language", lang)
        set_meta(con, "citation_style", "apa")
        set_meta(con, "article_type", atype)


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    setup(c, "research")
    tools.set_outline(articletype.outline_template(c))
    add_source(c, title="Önceki", authors="Kaya, A.", year=2021, pages=["Prior study: mean 3.9 in 200 adults."])
    tools.add_note("S-001", "Önceki çalışmada ortalama 3,9 (n=200)", "mean 3.9 in 200 adults", page=1)
    (tmp_path / "datasets").mkdir()
    (tmp_path / "bulgular").mkdir()                       # sabit bulgu klasörü (conftest: MAKALE_RESULTS_DIR)
    (tmp_path / "bulgular" / "olcum.csv").write_text(CSV, encoding="utf-8")
    results.sync_fixed(c)
    return c


def write(con, sid, text):
    v = con.execute("SELECT version FROM sections WHERE id=?", (sid,)).fetchone()["version"]
    tools.write_section(sid, text, expected_version=v)


def kinds(con, sid):
    return {f["kind"] for f in json.loads(tools.run_checks(sid))["findings"]}


# ───────────── Tip seçimi ve iskelet ─────────────

def test_outline_template_follows_type_and_language(con):
    out = tools.get_outline()
    assert "4 | Bulgular [bulgu]" in out and "3 | Yöntem [yöntem] |" in out and "6 | Sonuç" in out
    setup(con, "review", lang="en")
    tpl = articletype.outline_template(con)
    assert [s["title"] for s in tpl][3] == "Thematic Review"
    assert [s["kind"] for s in tpl] == ["", "methods", "", "", "", "", ""]   # derleme yöntemi muaf, bulgu bölümü yok
    assert sum(s["target_words"] for s in tpl) == pytest.approx(11500, rel=0.02)


def test_type_defaults_to_research(con):
    with tx(con):
        con.execute("DELETE FROM meta WHERE key='article_type'")
    assert articletype.type_key(con) == "research" and not articletype.type_chosen(con)
    assert articletype.profile(con)["key"] == "research"
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run] writer")


# ───────────── Bulgular yalnızca veriden ─────────────

def test_results_number_from_literature_is_rejected(con):
    # Bulgu bölümünde literatürdeki 3,9'u "bizim bulgumuz" gibi sunmak
    write(con, "4", "Deney grubunun ortalaması 3,9 bulunmuştur [N-0001].")
    assert "results_need_data" in kinds(con, "4")


def test_results_number_from_user_data_passes(con):
    write(con, "4", "Deney grubunun ortalaması 3,4 bulunmuştur (n = 120) [D:bulgular/olcum.csv].")
    assert kinds(con, "4") == set()


def test_results_number_not_in_data_is_rejected(con):
    write(con, "4", "Deney grubunun ortalaması 3,7 bulunmuştur [D:bulgular/olcum.csv].")
    assert "number_not_in_source" in kinds(con, "4")


def test_results_cannot_mix_literature_numbers_even_with_data_tag(con):
    write(con, "4", "Deney grubunda 3,4, önceki çalışmada 3,9 bulunmuştur [D:bulgular/olcum.csv] [N-0001].")
    assert "number_not_in_source" in kinds(con, "4")  # 3,9 kullanıcının verisinde yok


def test_discussion_compares_own_findings_with_literature(con):
    write(con, "5", "Bulduğumuz 3,4 ortalaması [D:bulgular/olcum.csv], önceki çalışmadaki 3,9 değerinden düşüktür [N-0001].")
    assert kinds(con, "5") == set()  # tartışma bölümü: hem veri hem literatür


def test_unknown_data_tag(con):
    write(con, "4", "Ortalama 3,4 bulunmuştur [D:yok.csv].")
    assert "unknown_data" in kinds(con, "4")


def test_results_table_must_be_bound_to_data(con):
    tools.add_table("tbl:lit", "Literatür", "| n |\n|---|\n| 200 |", note_ids=["N-0001"])
    tools.add_table("tbl:veri", "Veri", "| n |\n|---|\n| 120 |", data_file="bulgular/olcum.csv")
    write(con, "4", "Sonuçlar @tbl:lit ve @tbl:veri içindedir.\n\n[[tbl:lit]]\n\n[[tbl:veri]]")
    from makale import xref
    found = {(f.kind, f.label) for f in xref.analyze(con)}
    assert ("results_object_needs_data", "tbl:lit") in found
    assert ("results_object_needs_data", "tbl:veri") not in found


def test_write_blocked_without_user_data(tmp_path):
    c = connect(tmp_path / "e.db")
    tools.bind(c, "admin")
    setup(c, "research")
    tools.set_outline(articletype.outline_template(c))
    assert "sabit bulgu klasöründen" in orchestrator.run_stage(c, "write")[0]
    assert (tmp_path / "bulgular" / "BENIOKU.txt").is_file()          # klasör kullanıcı için kuruldu
    (tmp_path / "datasets").mkdir()
    (tmp_path / "datasets" / "d.csv").write_text("a\n1\n", encoding="utf-8")   # add-data: bulgu kaynağı sayılmaz
    assert "sabit bulgu klasöründen" in orchestrator.run_stage(c, "write")[0]
    (tmp_path / "bulgular" / "tablolar" / "d.csv").write_text("a\n1\n", encoding="utf-8")
    assert orchestrator.run_stage(c, "write")[0].startswith("[dry-run] writer")  # otomatik içe aktarıldı


def test_review_type_needs_no_data(tmp_path):
    c = connect(tmp_path / "r.db")
    tools.bind(c, "admin")
    setup(c, "review")
    tools.set_outline(articletype.outline_template(c))
    assert orchestrator.run_stage(c, "write")[0].startswith("[dry-run] writer")


# ───────────── Sistematik derleme: tarama sayıları ─────────────

def test_systematic_review_counts_checked_against_screening_log(con, monkeypatch):
    setup(con, "systematic")
    litscope.set_scope(con, 2015, 2025, None)
    monkeypatch.setattr(tools, "openalex_search", lambda q, k, filters: [
        {"id": "W1", "doi": f"10.5/{i}", "title": "t", "year": 2020, "first_author": "A", "venue": "V",
         "cited_by": 1, "abstract": "", "is_oa": False, "oa_status": "closed", "pdf_urls": [], "referenced_works": []}
        for i in range(12)])
    tools.find_related_work("sleep", k=12)
    write(con, "3", "Taramada 12 kayıt bulunmuştur [D:tarama].")
    assert kinds(con, "3") == set()
    write(con, "3", "Taramada 17 kayıt bulunmuştur [D:tarama].")
    assert "number_not_in_source" in kinds(con, "3")


# ───────────── Çıktı ve dil editörü ─────────────

def test_data_tags_removed_from_output(con):
    write(con, "4", "Deney grubunun ortalaması 3,4 bulunmuştur [D:bulgular/olcum.csv].")
    md, _, _ = export.build_sources(con)
    assert "ortalaması 3,4 bulunmuştur." in md and "[D:" not in md
    tools.assemble_manuscript()
    assert "[D:" not in tools.get_manuscript()


def test_copyedit_cannot_remove_data_tag(con):
    write(con, "4", "Ortalama 3,4 bulunmuştur [D:bulgular/olcum.csv].")
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="veri etiketleri"):
        tools.copyedit_patch("4", [{"old": " [D:bulgular/olcum.csv]", "new": ""}], 1)


# ───────────── Rol talimatları ─────────────

def test_instructions_follow_type(tmp_path):
    db = tmp_path / "i.db"
    c = connect(db)
    setup(c, "research")
    litscope.set_scope(c, 2015, 2025, None)
    with tx(c):
        set_meta(c, "max_refs", "60")
    w = build_server("writer", str(db)).instructions
    assert "MAKALE TİPİ: Araştırma makalesi" in w and "literatür notu [N-xxxx] bulgu sayısının kaynağı OLAMAZ" in w
    p = build_server("planner", str(db)).instructions
    assert "get_outline_template" in p and '"kind": "results"' in p
    r = build_server("reviewer1", str(db)).instructions
    assert "bulguların veriden çıkıp çıkmadığı" in r
    setup(c, "review")
    assert "SENTEZLE" in build_server("writer", str(db)).instructions
    assert "sınıflandırmanın tutarlılığı" in build_server("reviewer2", str(db)).instructions


# ───────────── CLI ─────────────

def test_cli_type_and_template(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "init", "--title", "T", "--language", "en", "--style", "apa", "--type", "systematic",
          "--years", "2015-2025", "--access", "all"])
    main(["--db", db, "outline-template", "--apply"])
    out = capsys.readouterr().out
    assert "Makale tipi: Sistematik derleme" in out and "2 | Methods |" in out and "ok: 6 bölüm" in out
    with pytest.raises(SystemExit, match="Ana hat boş değil"):
        main(["--db", db, "outline-template", "--apply"])
    with pytest.raises(SystemExit, match="Bilinmeyen makale tipi"):
        main(["--db", db, "type", "essay"])


# ───────────── Bulgu bölümünde tek haneli sayılar da kontrol edilir ─────────────

def test_single_digit_numbers_checked_in_results(con):
    from pathlib import Path
    con_dir = Path(con.execute("PRAGMA database_list").fetchone()["file"]).parent
    (con_dir / "bulgular" / "kucuk.csv").write_text("grup;n\nPilot;7\n", encoding="utf-8")
    results.sync_fixed(con)
    write(con, "4", "Pilot grupta 7 katılımcı vardı [D:bulgular/kucuk.csv].")
    assert kinds(con, "4") == set()
    write(con, "4", "Pilot grupta 6 katılımcı vardı [D:bulgular/kucuk.csv].")
    assert "number_not_in_source" in kinds(con, "4")      # uydurma küçük sayı yakalanır
    write(con, "4", "Pilot grupta 6 katılımcı vardı.")
    assert "results_need_data" in kinds(con, "4")         # veri etiketi yoksa da


def test_single_digit_exception_kept_outside_results(con):
    write(con, "1", "Çalışma 3 aşamada yürütülmüştür.")   # Giriş: '3 aşama' yanlış alarm vermez
    assert not {"uncited_number", "number_not_in_source"} & kinds(con, "1")


def test_single_digits_checked_in_results_tables(con):
    tools.add_table("tbl:pilot", "Pilot", "| grup | n |\n|---|---|\n| Pilot | 6 |", data_file="bulgular/olcum.csv")
    from makale import xref
    write(con, "3", "Pilot @tbl:pilot içinde.\n\n[[tbl:pilot]]")       # Yöntem: tek hane istisnası geçerli
    assert ("value_not_in_source", "tbl:pilot") not in {(f.kind, f.label) for f in xref.analyze(con)}
    write(con, "3", "")
    write(con, "4", "Pilot @tbl:pilot içinde.\n\n[[tbl:pilot]]")       # Bulgular: 6 veride yok → hata
    assert ("value_not_in_source", "tbl:pilot") in {(f.kind, f.label) for f in xref.analyze(con)}


def test_results_section_rejects_data_outside_fixed_folder(con, tmp_path):
    (tmp_path / "datasets" / "baska.csv").write_text(CSV, encoding="utf-8")   # add-data ile eklenmiş gibi
    write(con, "4", "Deney grubunun ortalaması 3,4 bulunmuştur [D:baska.csv].")
    assert {"results_data_outside_folder", "results_need_data"} <= kinds(con, "4")
    write(con, "5", "Bulduğumuz 3,4 ortalaması [D:baska.csv] dikkat çekicidir.")
    assert kinds(con, "5") == set()                         # bulgu dışı bölümde serbest
    tools.add_table("tbl:baska", "Başka", "| n |\n|---|\n| 120 |", data_file="baska.csv")
    write(con, "4", "Sonuçlar @tbl:baska içindedir.\n\n[[tbl:baska]]")
    from makale import xref
    assert ("results_object_needs_data", "tbl:baska") in {(f.kind, f.label) for f in xref.analyze(con)}
