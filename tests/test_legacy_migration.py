import json

from manuscript.storage.database import Database
from manuscript.storage.legacy_migration import (LegacyDataMigration, migrate_legacy_project, translate_label,
                                                 translate_path, translate_text)


def _legacy_project(root):
    data = root / "data"
    data.mkdir()
    db = Database(data / "makale.db")
    with db.transaction():
        db.set_meta("title", "T")
        db.set_meta("lit_access", json.dumps(["gold", "diamond", "hybrid", "bronze"]))
        db.execute("INSERT INTO sections(id, ord, title, text) VALUES('1', 1, 'Results', "
                   "'See @tbl:tablolar_t1 [D:bulgular/tablolar/t1.csv] and [KAYNAK GEREKLİ].')")
        db.execute("INSERT INTO screening(doi, title, decision, reason) VALUES('10.1/x', 'X', 'hariç', "
                   "'kapsam dışı — closed — gerekçe: old')")
        db.execute("INSERT INTO decisions(round, decision, summary) VALUES(1, 'küçük revizyon', '')")
        db.execute("INSERT INTO issues(id, origin, severity, kind, text) VALUES('E-1', 'copyeditor', 'major', "
                   "'anlam_riski', 'x')")
        db.execute("INSERT INTO runs(id, script, status, log) VALUES('K-0001', 'dghfl.py', 'ok', "
                   "'bulgular/ciktilar/kosular/K-0001.log')")
        db.execute("INSERT INTO code_reviews(cycle, reviewer, verdict, sufficiency, pilot_run) VALUES(1, 'reviewer1', "
                   "'duzeltme_gerekli', ?, 'K-0001')",
                   (json.dumps({"tablolar": "eksik", "sekiller": "yeterli", "eksikler": ["a"]}),))
        db.execute("INSERT INTO code_issues(id, cycle, reviewer, severity, kind, file, text) VALUES('KR1-1', 1, "
                   "'reviewer1', 'major', 'yontem', 'TASARIM.md', 'pilot K-0001 failed')")
        db.execute("INSERT INTO tasks(role, kind, payload) VALUES('engineer', 'design', 'uygulama')")
    db.close()
    (root / "bulgular" / "tablolar").mkdir(parents=True)
    (root / "bulgular" / "tablolar" / "t1.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "bulgular" / "captions.csv").write_text("dosya;başlık\ntablolar/t1.csv;Means\n", encoding="utf-8")
    run = root / "uygulama" / ".kosular" / "K-0001"
    (run / "cikti").mkdir(parents=True)
    (run / "kosu.log").write_text("log", encoding="utf-8")
    (root / "uygulama" / "GOREV.md").write_text("# Task\n\n## Amaç\nRead veri/x.csv (uygulama/veri/y.csv), see "
                                                 "TASARIM.md\n", encoding="utf-8")
    (root / "uygulama" / "BENIOKU.txt").write_text("Outputs only under $MAKALE_OUT\n", encoding="utf-8")
    (root / "uygulama" / ".gitignore").write_text(".kosular/\n.venv/\ncikti_yerel/\n", encoding="utf-8")
    (root / "yazarlar.json").write_text(json.dumps({"_aciklama": "d", "authors": []}), encoding="utf-8")


def test_translators():
    assert translate_path("bulgular/tablolar/t1.csv") == "results/tables/t1.csv"
    assert translate_path("uygulama/dghfl.py") == "app/dghfl.py"
    assert translate_label("tablolar_t1") == "tables_t1"
    assert translate_text("[KAYNAK GEREKLİ] K-0012 KR2-3 @fig:sekiller_f1") == "[SOURCE NEEDED] RUN-0012 CR2-3 @fig:figures_f1"


def test_legacy_project_is_upgraded_in_place(tmp_path):
    _legacy_project(tmp_path)
    db_path = tmp_path / "data" / "manuscript.db"
    migrate_legacy_project(db_path)

    assert db_path.is_file() and not (tmp_path / "data" / "makale.db").exists()
    assert (tmp_path / "results" / "tables" / "t1.csv").is_file()
    assert (tmp_path / "results" / "captions.csv").read_text(encoding="utf-8").splitlines() == \
        ["file;caption", "tables/t1.csv;Means"]
    run = tmp_path / "app" / ".runs" / "RUN-0001"
    assert (run / "output").is_dir() and (run / "run.log").is_file()
    task = (tmp_path / "app" / "TASK.md").read_text(encoding="utf-8")
    assert "## Goal" in task and "data/x.csv (app/data/y.csv)" in task and "DESIGN.md" in task
    assert not (tmp_path / "app" / "README.txt").exists()   # the old template; the workspace writes the new one
    assert (tmp_path / "app" / ".gitignore").read_text(encoding="utf-8") == ".runs/\n.venv/\nlocal_output/\n"
    assert json.loads((tmp_path / "authors.json").read_text(encoding="utf-8"))["_description"] == "d"

    db = Database(db_path)
    assert db.execute("SELECT text FROM sections").fetchone()[0] == \
        "See @tbl:tables_t1 [D:results/tables/t1.csv] and [SOURCE NEEDED]."
    assert tuple(db.execute("SELECT decision, reason FROM screening").fetchone()) == \
        ("excluded", "out of scope — closed — reason: old")
    assert db.execute("SELECT decision FROM decisions").fetchone()[0] == "minor revision"
    assert db.execute("SELECT kind FROM issues").fetchone()[0] == "meaning_risk"
    assert tuple(db.execute("SELECT id, log FROM runs").fetchone()) == ("RUN-0001", "results/outputs/runs/RUN-0001.log")
    review = db.execute("SELECT verdict, sufficiency, pilot_run FROM code_reviews").fetchone()
    assert review["verdict"] == "needs_fixes" and review["pilot_run"] == "RUN-0001"
    assert json.loads(review["sufficiency"]) == {"tables": "insufficient", "figures": "sufficient", "missing": ["a"]}
    assert tuple(db.execute("SELECT id, kind, file, text FROM code_issues").fetchone()) == \
        ("CR1-1", "method", "DESIGN.md", "pilot RUN-0001 failed")
    assert db.execute("SELECT payload FROM tasks").fetchone()[0] == "app"
    assert db.get_meta("lit_access") == "null"
    assert json.loads(db.get_meta("lit_journals")) == ["hybrid-journal", "oa-journal"]
    assert not LegacyDataMigration(db).needed()


def test_migration_is_idempotent_and_skips_new_projects(tmp_path):
    db_path = tmp_path / "data" / "manuscript.db"
    migrate_legacy_project(db_path)          # nothing to do, nothing created
    assert not db_path.exists()
    db = Database(db_path)
    LegacyDataMigration(db).run()
    assert db.get_meta("layout_version") == "2"
