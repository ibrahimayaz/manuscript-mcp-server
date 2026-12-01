"""Results folder: code + tables + figures are imported in one go; code is never executed."""

import json
import struct
import zlib

import pytest

from manuscript.cli.main import main
from manuscript.profiles import article_types
from manuscript.quality import xref
from manuscript.results import FileKind, FolderImporter, ResultsFolder, resolve_dataset
from manuscript.results.files import FILE_TYPES
from manuscript.storage.database import Database


def png(path):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b""))


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "results"   # fixed folder (conftest: MANUSCRIPT_RESULTS_DIR)
    (f / "tables").mkdir(parents=True)
    marker = tmp_path / "CODE_RAN"
    (f / "analysis.py").write_text(f"open(r'{marker}', 'w').write('x')\nalpha = 0.05\n# scipy.stats.ttest_ind\n",
                                   encoding="utf-8")
    nb = {"cells": [{"cell_type": "code", "source": ["ttest_ind(a, b)"],
                     "outputs": [{"output_type": "stream", "text": ["t = 4.21, p = 0.001\n"]}]}]}
    (f / "notebook.ipynb").write_text(json.dumps(nb), encoding="utf-8")
    (f / "tables" / "t1.csv").write_text("grup;n;ortalama\nDeney;120;3,4\nKontrol;118;2,9\n", encoding="utf-8")
    (f / "raw_data.csv").write_text("id,skor\n" + "".join(f"{i},{i % 7}\n" for i in range(60)), encoding="utf-8")
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "Model"
    for row in (["değişken", "beta", "p"], ["uyku", 0.32, 0.001], ["yaş", 0.1 + 0.2, 0.04]):
        wb.active.append(row)
    wb.save(f / "tables" / "regression.xlsx")
    png(f / "figures" / "diff.png")
    (f / "figures" / "diff.csv").write_text("grup;ortalama\nDeney;3,4\nKontrol;2,9\n", encoding="utf-8")
    png(f / "figures" / "spread.png")
    (f / "captions.csv").write_text("file;caption\ntables/t1.csv;Grup ortalamaları\n"
                                    "figures/diff.png;Gruplar arası fark\n", encoding="utf-8")
    (f / "node_modules").mkdir()
    (f / "node_modules" / "x.js").write_text("x", encoding="utf-8")
    (f / "data.sav").write_bytes(b"\x00\x01")
    return f


@pytest.fixture
def db(tools, tmp_path):
    d = Database(tmp_path / "project" / "t.db")
    tools.bind(d, "admin")
    with d.transaction():
        for k, v in (("language", "tr"), ("citation_style", "apa"), ("article_type", "research")):
            d.set_meta(k, v)
    tools.set_outline(article_types.outline_template(d))
    return d


def test_file_type_registry():
    assert FILE_TYPES[".xlsx"].kind == FileKind.TABLE and FILE_TYPES[".ipynb"].kind == FileKind.CODE
    assert FILE_TYPES[".log"].kind == FileKind.TEXT and ".sav" not in FILE_TYPES


def test_import_classifies_and_never_runs_code(db, folder, tmp_path):
    rep = FolderImporter(db).run(folder)
    assert not (tmp_path / "CODE_RAN").exists()                          # code was not executed
    assert rep.name == "results"
    assert any(t.startswith("tbl:tables_t1 ← results/tables/t1.csv") for t in rep.tables)
    assert any("tbl:tables_regression ←" in t for t in rep.tables)       # Excel → table
    assert any("raw_data.csv (60 rows" in d for d in rep.data)            # large: no table made
    assert "results/analysis.py" in rep.code and "results/notebook.ipynb.txt" in rep.code
    assert any("fig:figures_diff" in x and "data: figures/diff.csv" in x for x in rep.figures)
    assert sorted(rep.missing_captions) == ["fig:figures_spread", "tbl:tables_regression"]
    assert "results/figures/diff.csv (figure data)" in rep.data                # not a separate table
    assert "tbl:figures_diff" not in xref.objects(db)
    assert "data.sav (unsupported type)" in rep.skipped
    assert not any("node_modules" in x for items in vars(rep).values() if isinstance(items, list) for x in items)
    text = rep.format()
    assert "code was NOT EXECUTED" in text and "CAPTION REQUIRED" in text


def test_notebook_flattened_with_outputs(db, folder):
    FolderImporter(db).run(folder)
    text = resolve_dataset(db, "results/notebook.ipynb.txt").read_text(encoding="utf-8")
    assert "# [cell 1]\nttest_ind(a, b)" in text and "# [output 1]\nt = 4.21" in text


def test_tables_come_verbatim_from_files(db, folder):
    FolderImporter(db).run(folder)
    o = xref.objects(db)
    assert "| Deney | 120 | 3,4 |" in o["tbl:tables_t1"]["content"]
    assert o["tbl:tables_t1"]["caption"] == "Grup ortalamaları"
    assert "| yaş | 0.3 | 0.04 |" in o["tbl:tables_regression"]["content"]  # not 0.30000000000000004


def test_results_section_uses_folder_objects_and_data_tags(tools, db, folder):
    FolderImporter(db).run(folder)
    tools.write_section("4", "Grup ortalamaları @tbl:tables_t1 içinde, fark @fig:figures_diff içinde verilmiştir. "
                             "Deney grubunun ortalaması 3,4 bulunmuştur [D:results/tables/t1.csv]. "
                             "Fark anlamlıdır, t = 4,21, p = 0,001 [D:results/notebook.ipynb.txt].\n\n"
                             "[[tbl:tables_t1]]\n\n[[fig:figures_diff]]", 0)
    assert json.loads(tools.run_checks("4"))["findings"] == []
    found = {(f.kind, f.label) for f in xref.analyze(db)}
    assert ("results_object_needs_data", "tbl:tables_t1") not in found     # from the folder = the user's data
    assert ("missing_caption", "fig:figures_spread") in found


def test_method_section_reads_code(tools, db, folder):
    FolderImporter(db).run(folder)
    tools.bind(db, "writer")
    assert "alpha = 0.05" in tools.read_dataset("results/analysis.py")
    assert "results/analysis.py | code" in tools.list_datasets()
    tools.write_section("3", "Anlamlılık düzeyi 0,05 olarak alınmıştır [D:results/analysis.py].", 0)
    assert json.loads(tools.run_checks("3"))["findings"] == []


def test_writer_cannot_invent_figure_captions_or_edit_user_tables(tools, db, folder):
    FolderImporter(db).run(folder)
    tools.bind(db, "writer")
    with pytest.raises(ValueError, match="cannot see the image"):
        tools.update_object("fig:figures_spread", caption="Invented caption")
    with pytest.raises(ValueError, match="verbatim"):
        tools.update_object("tbl:tables_t1", content="| a |\n|---|\n| 9 |")


def test_path_traversal_blocked(tools, db, folder):
    FolderImporter(db).run(folder)
    assert resolve_dataset(db, "../t.db") is None
    tools.write_section("4", "Ortalama 3,4 bulunmuştur [D:../t.db].", 0)
    assert "unknown_data" in {f["kind"] for f in json.loads(tools.run_checks("4"))["findings"]}


def test_reimport_updates_content_keeps_user_caption(db, folder, tmp_path, monkeypatch, capsys):
    FolderImporter(db).run(folder)
    monkeypatch.chdir(tmp_path)
    path = str(tmp_path / "project" / "t.db")
    main(["--db", path, "caption", "fig:figures_spread", "Score spread"])
    (folder / "tables" / "t1.csv").write_text("grup;n;ortalama\nDeney;121;3,5\nKontrol;118;2,9\n", encoding="utf-8")
    main(["--db", path, "add-results", str(folder)])
    assert "code was NOT EXECUTED" in capsys.readouterr().out
    o = xref.objects(Database(tmp_path / "project" / "t.db"))
    assert "| Deney | 121 | 3,5 |" in o["tbl:tables_t1"]["content"]
    assert o["fig:figures_spread"]["caption"] == "Score spread"


def test_fixed_folder_feeds_write_gate_automatically(db, folder):
    from manuscript.agents import orchestrator
    assert orchestrator.run_stage(db, "write")[0].startswith("[dry-run] writer")   # read without an import
    assert "tbl:tables_t1" in xref.objects(db)


def test_write_gate_needs_results_not_only_code(db, tmp_path):
    from manuscript.agents import orchestrator
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "analysis.py").write_text("x = 1\n", encoding="utf-8")
    assert not ResultsFolder(db).has_results()
    assert not orchestrator.run_stage(db, "write")[0].startswith("[dry-run]")   # blocked: code only, no results


def test_sync_only_when_folder_changes(db, folder):
    results = ResultsFolder(db)
    assert results.sync() is not None
    assert results.sync() is None                                       # unchanged: not re-imported
    (folder / "tables" / "t2.csv").write_text("a;b\n1;2\n", encoding="utf-8")
    rep = results.sync()
    assert rep is not None and any("tables_t2" in t for t in rep.tables)
    (folder / "tables" / "t2.csv").unlink()
    assert results.sync() is not None
    assert resolve_dataset(db, "results/tables/t2.csv") is None         # a deleted file is no longer a source


def test_other_folder_cannot_take_fixed_name(db, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError, match="reserved for the fixed results folder"):
        FolderImporter(db).run(other, "results")


def test_init_creates_fixed_folder_and_add_results_without_args(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = str(tmp_path / "data" / "manuscript.db")
    main(["--db", path, "init", "--title", "T", "--language", "tr", "--style", "apa", "--type", "research",
          "--years", "2015-2025", "--access", "all"])
    d = tmp_path / "results"
    assert all((d / s).is_dir() for s in ("code", "tables", "figures", "outputs"))
    assert (d / "README.txt").is_file() and (d / "captions.csv").is_file()
    (d / "tables" / "t1.csv").write_text("grup;n\nA;5\n", encoding="utf-8")
    capsys.readouterr()
    main(["--db", path, "add-results"])
    out = capsys.readouterr().out
    assert "tbl:tables_t1 ← results/tables/t1.csv" in out
    assert "results/README.txt" not in out                      # the usage note is not a source


def test_default_fixed_dir_next_to_data(tmp_path, monkeypatch):
    monkeypatch.delenv("MANUSCRIPT_RESULTS_DIR")
    assert ResultsFolder(Database(tmp_path / "data" / "manuscript.db")).path == (tmp_path / "results").resolve()
    assert ResultsFolder(Database(tmp_path / "x" / "t.db")).path == (tmp_path / "x" / "results").resolve()
