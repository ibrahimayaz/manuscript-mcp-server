"""Bulgu klasörü: kod + tablolar + şekiller tek seferde içe aktarılır; kod asla çalıştırılmaz."""

import json
import struct
import zlib

import pytest

from makale import articletype, results, tools, xref
from makale.__main__ import main
from makale.db import connect, set_meta, tx


def png(path):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b""))


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "bulgular"   # sabit klasör (conftest: MAKALE_RESULTS_DIR)
    (f / "tablolar").mkdir(parents=True)
    marker = tmp_path / "KOD_CALISTI"
    (f / "analiz.py").write_text(f"open(r'{marker}', 'w').write('x')\nalpha = 0.05\n# scipy.stats.ttest_ind\n",
                                 encoding="utf-8")
    nb = {"cells": [{"cell_type": "code", "source": ["ttest_ind(a, b)"],
                     "outputs": [{"output_type": "stream", "text": ["t = 4.21, p = 0.001\n"]}]}]}
    (f / "defter.ipynb").write_text(json.dumps(nb), encoding="utf-8")
    (f / "tablolar" / "t1.csv").write_text("grup;n;ortalama\nDeney;120;3,4\nKontrol;118;2,9\n", encoding="utf-8")
    (f / "ham_veri.csv").write_text("id,skor\n" + "".join(f"{i},{i % 7}\n" for i in range(60)), encoding="utf-8")
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "Model"
    for row in (["değişken", "beta", "p"], ["uyku", 0.32, 0.001], ["yaş", 0.1 + 0.2, 0.04]):
        wb.active.append(row)
    wb.save(f / "tablolar" / "regresyon.xlsx")
    png(f / "sekiller" / "fark.png")
    (f / "sekiller" / "fark.csv").write_text("grup;ortalama\nDeney;3,4\nKontrol;2,9\n", encoding="utf-8")
    png(f / "sekiller" / "dagilim.png")
    (f / "captions.csv").write_text("dosya;başlık\ntablolar/t1.csv;Grup ortalamaları\n"
                                    "sekiller/fark.png;Gruplar arası fark\n", encoding="utf-8")
    (f / "node_modules").mkdir()
    (f / "node_modules" / "x.js").write_text("x", encoding="utf-8")
    (f / "veri.sav").write_bytes(b"\x00\x01")
    return f


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "proje" / "t.db")
    tools.bind(c, "admin")
    with tx(c):
        for k, v in (("language", "tr"), ("citation_style", "apa"), ("article_type", "research")):
            set_meta(c, k, v)
    tools.set_outline(articletype.outline_template(c))
    return c


def test_import_classifies_and_never_runs_code(con, folder, tmp_path):
    rep = results.import_folder(con, folder)
    assert not (tmp_path / "KOD_CALISTI").exists()                      # kod çalıştırılmadı
    assert rep["name"] == "bulgular"
    assert any(t.startswith("tbl:tablolar_t1 ← bulgular/tablolar/t1.csv") for t in rep["tables"])
    assert any("tbl:tablolar_regresyon ←" in t for t in rep["tables"])  # Excel → tablo
    assert any("ham_veri.csv (60 satır" in d for d in rep["data"])      # büyük: tablo yapılmadı
    assert "bulgular/analiz.py" in rep["code"] and "bulgular/defter.ipynb.txt" in rep["code"]
    assert any("fig:sekiller_fark" in x and "veri: sekiller/fark.csv" in x for x in rep["figures"])
    assert sorted(rep["missing_captions"]) == ["fig:sekiller_dagilim", "tbl:tablolar_regresyon"]
    assert "bulgular/sekiller/fark.csv (şeklin verisi)" in rep["data"]           # ayrı tablo olmadı
    assert "tbl:sekiller_fark" not in xref.objects(con)
    assert "veri.sav (desteklenmeyen tür)" in rep["skipped"]
    assert not any("node_modules" in x for k in rep for x in (rep[k] if isinstance(rep[k], list) else []))
    text = results.format_report(rep)
    assert "kod ÇALIŞTIRILMADI" in text and "BAŞLIK GEREKLİ" in text


def test_tables_come_verbatim_from_files(con, folder):
    results.import_folder(con, folder)
    o = xref.objects(con)
    assert "| Deney | 120 | 3,4 |" in o["tbl:tablolar_t1"]["content"]
    assert o["tbl:tablolar_t1"]["caption"] == "Grup ortalamaları"
    assert "| yaş | 0.3 | 0.04 |" in o["tbl:tablolar_regresyon"]["content"]  # 0.30000000000000004 değil


def test_results_section_uses_folder_objects_and_data_tags(con, folder):
    results.import_folder(con, folder)
    tools.write_section("4", "Grup ortalamaları @tbl:tablolar_t1 içinde, fark @fig:sekiller_fark içinde verilmiştir. "
                             "Deney grubunun ortalaması 3,4 bulunmuştur [D:bulgular/tablolar/t1.csv]. "
                             "Fark anlamlıdır, t = 4,21, p = 0,001 [D:bulgular/defter.ipynb.txt].\n\n"
                             "[[tbl:tablolar_t1]]\n\n[[fig:sekiller_fark]]", 0)
    assert json.loads(tools.run_checks("4"))["findings"] == []
    found = {(f.kind, f.label) for f in xref.analyze(con)}
    assert ("results_object_needs_data", "tbl:tablolar_t1") not in found     # klasörden gelen = kullanıcının verisi
    assert ("missing_caption", "fig:sekiller_dagilim") in found


def test_method_section_reads_code(con, folder):
    results.import_folder(con, folder)
    tools.bind(con, "writer")
    assert "alpha = 0.05" in tools.read_dataset("bulgular/analiz.py")
    assert "bulgular/analiz.py | code" in tools.list_datasets()
    tools.write_section("3", "Anlamlılık düzeyi 0,05 olarak alınmıştır [D:bulgular/analiz.py].", 0)
    assert json.loads(tools.run_checks("3"))["findings"] == []


def test_writer_cannot_invent_figure_captions_or_edit_user_tables(con, folder):
    results.import_folder(con, folder)
    tools.bind(con, "writer")
    with pytest.raises(ValueError, match="görseli göremez"):
        tools.update_object("fig:sekiller_dagilim", caption="Uydurma başlık")
    with pytest.raises(ValueError, match="birebir"):
        tools.update_object("tbl:tablolar_t1", content="| a |\n|---|\n| 9 |")


def test_path_traversal_blocked(con, folder):
    results.import_folder(con, folder)
    assert results.resolve(con, "../t.db") is None
    tools.write_section("4", "Ortalama 3,4 bulunmuştur [D:../t.db].", 0)
    assert "unknown_data" in {f["kind"] for f in json.loads(tools.run_checks("4"))["findings"]}


def test_reimport_updates_content_keeps_user_caption(con, folder, tmp_path, monkeypatch, capsys):
    results.import_folder(con, folder)
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "proje" / "t.db")
    main(["--db", db, "caption", "fig:sekiller_dagilim", "Skor dağılımı"])
    (folder / "tablolar" / "t1.csv").write_text("grup;n;ortalama\nDeney;121;3,5\nKontrol;118;2,9\n", encoding="utf-8")
    main(["--db", db, "add-results", str(folder)])
    assert "kod ÇALIŞTIRILMADI" in capsys.readouterr().out
    o = xref.objects(connect(tmp_path / "proje" / "t.db"))
    assert "| Deney | 121 | 3,5 |" in o["tbl:tablolar_t1"]["content"]
    assert o["fig:sekiller_dagilim"]["caption"] == "Skor dağılımı"


def test_fixed_folder_feeds_write_gate_automatically(con, folder):
    from makale import orchestrator
    assert orchestrator.run_stage(con, "write")[0].startswith("[dry-run] writer")   # import gerekmeden okundu
    assert "tbl:tablolar_t1" in xref.objects(con)


def test_write_gate_needs_results_not_only_code(con, tmp_path):
    from makale import orchestrator
    (tmp_path / "bulgular").mkdir()
    (tmp_path / "bulgular" / "analiz.py").write_text("x = 1\n", encoding="utf-8")
    assert "sabit bulgu klasöründen" in orchestrator.run_stage(con, "write")[0]   # sadece kod: bulgu yok


def test_sync_only_when_folder_changes(con, folder):
    assert results.sync_fixed(con) is not None
    assert results.sync_fixed(con) is None                       # değişmedi: tekrar içe aktarılmaz
    (folder / "tablolar" / "t2.csv").write_text("a;b\n1;2\n", encoding="utf-8")
    rep = results.sync_fixed(con)
    assert rep is not None and any("tablolar_t2" in t for t in rep["tables"])
    (folder / "tablolar" / "t2.csv").unlink()
    assert results.sync_fixed(con) is not None
    assert results.resolve(con, "bulgular/tablolar/t2.csv") is None   # silinen dosya artık kaynak değil


def test_other_folder_cannot_take_fixed_name(con, tmp_path):
    other = tmp_path / "baska"
    other.mkdir()
    with pytest.raises(ValueError, match="sabit bulgu klasörüne ayrılmıştır"):
        results.import_folder(con, other, "bulgular")


def test_init_creates_fixed_folder_and_add_results_without_args(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "data" / "makale.db")
    main(["--db", db, "init", "--title", "T", "--language", "tr", "--style", "apa", "--type", "research",
          "--years", "2015-2025", "--access", "all"])
    d = tmp_path / "bulgular"
    assert all((d / s).is_dir() for s in ("kod", "tablolar", "sekiller", "ciktilar"))
    assert (d / "BENIOKU.txt").is_file() and (d / "captions.csv").is_file()
    (d / "tablolar" / "t1.csv").write_text("grup;n\nA;5\n", encoding="utf-8")
    capsys.readouterr()
    main(["--db", db, "add-results"])
    out = capsys.readouterr().out
    assert "tbl:tablolar_t1 ← bulgular/tablolar/t1.csv" in out
    assert "bulgular/BENIOKU.txt" not in out                    # kullanım notu kaynak sayılmaz


def test_default_fixed_dir_next_to_data(tmp_path, monkeypatch):
    monkeypatch.delenv("MAKALE_RESULTS_DIR")
    c = connect(tmp_path / "data" / "makale.db")
    assert results.fixed_dir(c) == (tmp_path / "bulgular").resolve()
    c2 = connect(tmp_path / "x" / "t.db")
    assert results.fixed_dir(c2) == (tmp_path / "x" / "bulgular").resolve()
