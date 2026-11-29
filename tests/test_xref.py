"""Şekil / tablo / denklem: numaralandırma, sıra kontrolü, değer doğrulama, çıktı."""

import json
import shutil
import zlib
import struct

import pytest

from makale import checks, export, orchestrator, tools, xref
from makale.db import connect, set_meta, tx
from makale.ingest import add_source

TABLE = "| Grup | n | Ortalama |\n|---|---|---|\n| Deney | 120 | 3,4 |\n| Kontrol | 118 | 2,9 |"


def png(path):
    """1x1 geçerli PNG (test için)."""
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b"")
    path.write_bytes(raw)
    return path


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    with tx(c):
        set_meta(c, "language", "tr")
        set_meta(c, "citation_style", "apa")
        set_meta(c, "article_type", "review")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}])
    add_source(c, title="S", authors="Kaya, A.", year=2022,
               pages=["Experimental group (n = 120) mean 3.4; control (n = 118) mean 2.9."])
    tools.add_note("S-001", "Deney 120 kişi ort. 3,4; kontrol 118 kişi ort. 2,9",
                   "Experimental group (n = 120) mean 3.4", page=1)
    tools.add_table("tbl:demo", "Grupların ortalamaları", TABLE, note_ids=["N-0001"])
    tools.add_table("tbl:ek", "Ek tablo", "| A | B |\n|---|---|\n| x | y |")
    tools.add_equation("eq:model", r"y = \beta_0 + \beta_1 x")
    tools.add_figure("fig:akis", str(png(tmp_path / "akis.png")), "Çalışma akışı")
    return c


GOOD_1 = "Çalışma akışı @fig:akis içinde gösterilmiştir.\n\n[[fig:akis]]\n\nModel @eq:model ile kurulmuştur.\n\n[[eq:model]]"
GOOD_2 = ("Ortalamalar @tbl:demo içinde, ek bilgiler @tbl:ek içinde verilmiştir [N-0001].\n\n"
          "[[tbl:demo]]\n\n[[tbl:ek]]")


def write(con, sid, text):
    v = con.execute("SELECT version FROM sections WHERE id=?", (sid,)).fetchone()["version"]
    tools.write_section(sid, text, expected_version=v)


def kinds(con):
    return {(f.kind, f.label) for f in xref.analyze(con)}


def test_clean_document_has_no_errors(con):
    write(con, "1", GOOD_1)
    write(con, "2", GOOD_2)
    assert [f for f in xref.analyze(con) if f.severity == "error"] == []
    assert "tbl:demo | Tablo 1" in tools.list_objects() and "tbl:ek | Tablo 2" in tools.list_objects()


def test_numbering_follows_first_mention(con):
    write(con, "2", "Önce @tbl:ek, sonra @tbl:demo anılır [N-0001].\n\n[[tbl:ek]]\n\n[[tbl:demo]]")
    nums = xref.numbering([("1", ""), ("2", json.loads(tools.get_section("2"))["text"])], xref.objects(con))
    assert nums["tbl:ek"] == 1 and nums["tbl:demo"] == 2


def test_placement_order_must_follow_numbering(con):
    write(con, "2", "Önce @tbl:demo, sonra @tbl:ek anılır [N-0001].\n\n[[tbl:ek]]\n\n[[tbl:demo]]")
    assert ("order", "tbl:demo") in kinds(con)


def test_structural_errors(con):
    write(con, "1", "[[fig:akis]]\n\nŞekil sonra anılıyor @fig:akis. Bir de @fig:yok var.\n\n[[eq:model]]\n\n[[eq:model]]")
    k = kinds(con)
    assert ("placed_before_mention", "fig:akis") in k
    assert ("undefined_ref", "fig:yok") in k
    assert ("duplicate_place", "eq:model") in k
    assert ("unplaced", "tbl:demo") in k and ("unreferenced", "tbl:demo") in k
    assert ("unreferenced", "eq:model") in {(f.kind, f.label) for f in xref.analyze(con) if f.severity == "info"}


def test_table_values_must_come_from_sources(con):
    out = tools.add_table("tbl:uydurma", "Uydurma", "| G | n |\n|---|---|\n| A | 999 |", note_ids=["N-0001"])
    assert "UYARI" in out and "999" in out
    out = tools.add_table("tbl:kaynaksiz", "Kaynaksız", "| G | n |\n|---|---|\n| A | 120 |")
    assert "kaynağı yok" in out
    assert ("value_not_in_source", "tbl:uydurma") in kinds(con)
    assert ("unsourced_values", "tbl:kaynaksiz") in kinds(con)
    assert ("value_not_in_source", "tbl:demo") not in kinds(con)  # 3,4 ↔ 3.4 eşleşir


def test_table_from_user_dataset(con, tmp_path):
    ds = tmp_path / "datasets"
    ds.mkdir(exist_ok=True)
    (ds / "olcum.csv").write_text("grup,n\nA,57\nB,61\n", encoding="utf-8")
    assert "olcum.csv" in tools.list_datasets() and "A,57" in tools.read_dataset("olcum.csv")
    assert "UYARI" not in tools.add_table("tbl:veri", "Ölçüm", "| G | n |\n|---|---|\n| A | 57 |\n| B | 61 |",
                                          data_file="olcum.csv")
    # Noktalı virgüllü Türkçe CSV: "3,4" ondalık sayı olarak tanınmalı
    (ds / "tr.csv").write_text("grup;ortalama\nA;3,4\nB;12,75\n", encoding="utf-8")
    assert "UYARI" not in tools.add_table("tbl:tr", "TR", "| G | ort |\n|---|---|\n| A | 3,4 |\n| B | 12,75 |",
                                          data_file="tr.csv")
    assert "UYARI" in tools.add_table("tbl:tr2", "TR", "| G | ort |\n|---|---|\n| A | 3,5 |", data_file="tr.csv")
    with pytest.raises(ValueError, match="Veri dosyası yok"):
        tools.add_table("tbl:x", "x", "| a |\n|---|\n| 1 |", data_file="yok.csv")


def test_manual_numbers_flagged_and_labels_not_counted(con):
    found = {f.kind for f in checks.check_text("Sonuçlar Tablo 2 ve Figure 3 içinde verilmiştir.", {})}
    assert "manual_xref" in found
    found = {f.kind for f in checks.check_text("Model @eq:m2 ile kurulmuştur.", {})}
    assert "uncited_number" not in found and "manual_xref" not in found


def test_copyedit_cannot_touch_object_refs(con):
    write(con, "1", GOOD_1)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="nesne atıfları"):
        tools.copyedit_patch("1", [{"old": "@fig:akis içinde", "new": "Şekil 1 içinde"}], 1)
    with pytest.raises(ValueError, match="nesne yerleşimleri"):
        tools.copyedit_patch("1", [{"old": "[[eq:model]]", "new": ""}], 1)


def test_preview_renders_numbers_in_article_language(con):
    write(con, "1", GOOD_1)
    write(con, "2", GOOD_2)
    tools.assemble_manuscript()
    text = tools.get_manuscript()
    assert "Çalışma akışı Şekil 1 içinde" in text and "![Şekil 1. Çalışma akışı](" in text
    assert "Model Denklem (1) ile" in text and r"\qquad (1) $$" in text
    assert "**Tablo 1.** Grupların ortalamaları" in text and "| Deney | 120 | 3,4 |" in text


def test_review_blocked_on_structural_errors(con):
    write(con, "1", "Sadece @fig:akis anıldı.\n\n[[fig:akis]]")
    msg = orchestrator.run_stage(con, "review")
    assert "hakemlere gönderilmedi" in msg[0] and any("tbl:demo" in m for m in msg)
    assert orchestrator.run_stage(con, "review", force=True)[0].startswith("[dry-run] reviewer1")


def test_writer_cannot_add_figures_or_delete(tmp_path):
    import asyncio
    from makale.server import build_server
    names = {t.name for t in asyncio.run(build_server("writer", str(tmp_path / "w.db")).list_tools())}
    assert {"add_table", "add_equation", "check_xrefs"} <= names
    assert not names & {"add_figure", "delete_object"}


def test_label_format_enforced(con):
    with pytest.raises(ValueError, match="biçiminde"):
        tools.add_table("Tablo 1", "x", TABLE)
    with pytest.raises(ValueError, match="zaten var"):
        tools.add_equation("eq:model", "a=b")


@pytest.mark.skipif(not shutil.which("pandoc"), reason="pandoc yok")
def test_docx_export_with_objects(con, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "ensure_csl", lambda c: (None, "test"))
    write(con, "1", GOOD_1)
    write(con, "2", GOOD_2)
    report = export.export(con, ["docx"], tmp_path / "out")
    assert any(r.startswith("docx: ") and "HATA" not in r for r in report), report
    assert (tmp_path / "out" / "figures" / "akis.png").is_file()
    md = (tmp_path / "out" / "manuscript.pandoc.md").read_text(encoding="utf-8")
    assert "](figures/akis.png)" in md and "Tablo 1" in md and "[@kaya2022]" in md
