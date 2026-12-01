"""One-time upgrade of projects created by the Turkish-named releases (package `makale`).

Two steps, both idempotent:
  * `LegacyFileMigration(root)` renames files and folders on disk (run BEFORE the database is opened, because the
    database file itself is renamed);
  * `LegacyDataMigration(db)` translates the values persisted in the database (enum values, id prefixes, paths
    and tags inside texts). It records `layout_version` in meta and runs once.
`migrate_legacy_project(db_path)` runs both.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from manuscript.storage.database import Database

LAYOUT_VERSION = "2"

# ── vocabulary of the old releases ──
RESULTS_SUBDIRS = {"kod": "code", "tablolar": "tables", "sekiller": "figures", "ciktilar": "outputs"}
FOLDERS = {"bulgular": "results", "uygulama": "app"}
PATH_WORDS = {**FOLDERS, **RESULTS_SUBDIRS, "kosular": "runs", ".kosular": ".runs", "veri": "data",
              "cikti_yerel": "local_output", "cikti": "output"}
APP_FILES = {"GOREV.md": "TASK.md", "TASARIM.md": "DESIGN.md", "BENIOKU.txt": "README.txt"}
TASK_HEADINGS = {"Amaç": "Goal", "Veri": "Data", "Deneyler / analizler": "Experiments / analyses",
                 "İstenen tablolar ve şekiller": "Requested tables and figures", "Kısıtlar": "Constraints"}
DESIGN_HEADINGS = {
    "Literatürdeki boşluk": "Literature gap",
    "Önerilen yöntem ve gerekçe": "Proposed method and rationale",
    "Karşılaştırma yöntemleri (baseline)": "Baselines",
    "Veri ve ön işleme": "Data and preprocessing",
    "Değerlendirme: metrikler ve istatistiksel test": "Evaluation: metrics and statistical tests",
    "Planlanan tablolar ve şekiller": "Planned tables and figures",
    "Koşu yapılandırmaları (duman / pilot / ana)": "Run configurations (smoke / pilot / main)",
}
VALUE_MAPS: dict[tuple[str, str], dict[str, str]] = {
    ("screening", "decision"): {"bekliyor": "pending", "dahil": "included", "hariç": "excluded"},
    ("reviews", "decision"): {"kabul": "accept", "küçük revizyon": "minor revision",
                              "büyük revizyon": "major revision", "ret": "reject"},
    ("decisions", "decision"): {"kabul": "accept", "küçük revizyon": "minor revision",
                                "büyük revizyon": "major revision", "ret": "reject"},
    ("code_reviews", "verdict"): {"ana_egitime_gec": "proceed_to_main", "kodlamaya_gec": "proceed_to_coding",
                                  "duzeltme_gerekli": "needs_fixes"},
    ("code_issues", "kind"): {"kod": "code", "yontem": "method", "veri": "data", "istatistik": "statistics",
                              "tekrarlanabilirlik": "reproducibility", "yeterlilik": "sufficiency"},
    ("issues", "kind"): {"anlam_riski": "meaning_risk", "genel": "general"},
    ("tasks", "payload"): {"uygulama": "app", "tasarim": "design"},
}
SUFFICIENCY_KEYS = {"tablolar": "tables", "sekiller": "figures", "eksikler": "missing"}
SUFFICIENCY_VALUES = {"yeterli": "sufficient", "eksik": "insufficient"}
# prefixes of free-text values that the code matches (LIKE 'prefix%')
TEXT_PREFIXES: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("screening", "reason"): (("kapsam dışı — ", "out of scope — "), (" — gerekçe: ", " — reason: ")),
    ("searches", "filters"): (("kapsam dışı gerekçe: ", "out-of-scope reason: "),),
    ("issues", "response"): (("Editör: ", "Editor: "),),
}
OLD_ALL_ACCESS = ["gold", "diamond", "hybrid", "bronze"]

_LABEL_RE = re.compile(r"\b((?:fig|tbl):)([\w-]+)")
_RUN_ID_RE = re.compile(r"\bK-(\d{4})\b")
_CODE_ISSUE_RE = re.compile(r"\bKR([12])-(\d+)\b")


def translate_path(path: str) -> str:
    """'bulgular/tablolar/t1.csv' -> 'results/tables/t1.csv' (only the leading folder words are translated)."""
    parts = path.split("/")
    for i, part in enumerate(parts[:-1] if len(parts) > 1 else parts):
        if part not in PATH_WORDS:
            break
        parts[i] = PATH_WORDS[part]
    return "/".join(parts)


def translate_label(label: str) -> str:
    """'tbl:bulgular_tablolar_t1' -> 'tbl:results_tables_t1'."""
    return "_".join(PATH_WORDS.get(tok, tok) for tok in label.split("_"))


def translate_text(text: str) -> str:
    """Tags, markers, ids and object labels inside manuscript/issue texts."""
    text = text.replace("[KAYNAK GEREKLİ]", "[SOURCE NEEDED]")
    text = re.sub(r"\[D:([^\]]+)\]", lambda m: f"[D:{translate_path(m.group(1))}]", text)
    text = _LABEL_RE.sub(lambda m: m.group(1) + translate_label(m.group(2)), text)
    text = _RUN_ID_RE.sub(r"RUN-\1", text)
    return _CODE_ISSUE_RE.sub(r"CR\1-\2", text)


def _rename(src: Path, dst: Path) -> None:
    if src.exists() and not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)


def _update_app_document(path: Path, headings: dict[str, str]) -> None:
    """Translate the template headings and the renamed file/folder names mentioned in an app document."""
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    new = re.sub(r"(?<![\w/])uygulama/veri/", "app/data/", text)
    new = re.sub(r"(?<![\w/])uygulama/", "app/", new)
    new = re.sub(r"(?<![\w/])veri/", "data/", new)
    for old, eng in {**APP_FILES, "makale_stil": "paper_style"}.items():
        new = new.replace(old, eng)
    for old, eng in headings.items():
        new = re.sub(rf"^(#+\s*){re.escape(old)}\s*$", rf"\g<1>{eng}", new, flags=re.M)
    if new != text:
        path.write_text(new, encoding="utf-8")


class LegacyFileMigration:
    """Renames the old on-disk layout of a project in place. Never deletes user files (only the old
    system-written app README template, which the app workspace rewrites)."""

    def __init__(self, root: Path):
        self.root = root

    def run(self) -> None:
        self._database()
        self._results(self.root / "results")
        self._app(self.root / "app")
        self._datasets(self.root / "data" / "datasets")
        self._authors()
        shutil.rmtree(self.root / "roles" / ".gorev", ignore_errors=True)  # regenerated per job

    def _database(self) -> None:
        data = self.root / "data"
        for suffix in ("", "-wal", "-shm"):
            _rename(data / f"makale.db{suffix}", data / f"manuscript.db{suffix}")

    def _results(self, results: Path) -> None:
        _rename(self.root / "bulgular", results)
        if not results.is_dir():
            return
        for old, new in RESULTS_SUBDIRS.items():
            _rename(results / old, results / new)
        _rename(results / "outputs" / "kosular", results / "outputs" / "runs")
        _rename(results / "outputs" / "ortam.txt", results / "outputs" / "environment.txt")
        _rename(results / "BENIOKU.txt", results / "README.txt")
        captions = results / "captions.csv"
        if captions.is_file():
            lines = captions.read_text(encoding="utf-8-sig").splitlines()
            out = ["file;caption" if ln.strip().lower().startswith("dosya;") else translate_path(ln) for ln in lines]
            captions.write_text("\n".join(out) + "\n", encoding="utf-8")

    def _app(self, app: Path) -> None:
        _rename(self.root / "uygulama", app)
        if not app.is_dir():
            return
        for old, new in APP_FILES.items():
            _rename(app / old, app / new)
        for old in ("veri", "cikti_yerel", ".kosular"):
            _rename(app / old, app / PATH_WORDS[old])
        _update_app_document(app / "TASK.md", TASK_HEADINGS)
        _update_app_document(app / "DESIGN.md", DESIGN_HEADINGS)
        readme = app / "README.txt"
        if readme.is_file() and "$MAKALE_OUT" in readme.read_text(encoding="utf-8", errors="replace"):
            readme.unlink()  # the old system-written template; the app workspace writes the current one
        ignore = app / ".gitignore"
        if ignore.is_file():
            entries = [PATH_WORDS.get(ln.rstrip("/"), ln.rstrip("/")) + ("/" if ln.endswith("/") else "")
                       for ln in ignore.read_text(encoding="utf-8").splitlines()]
            ignore.write_text("".join(f"{e}\n" for e in entries), encoding="utf-8")
        runs = app / ".runs"
        if runs.is_dir():
            for d in list(runs.iterdir()):
                if not d.is_dir():
                    continue
                if d.name.startswith("inceleme_"):
                    _rename(d, runs / d.name.replace("inceleme_", "review_", 1))
                    continue
                target = runs / _RUN_ID_RE.sub(r"RUN-\1", d.name)
                _rename(d, target)
                _rename(target / "cikti", target / "output")
                _rename(target / "kosu.log", target / "run.log")

    def _datasets(self, datasets: Path) -> None:
        # imported copies; they are re-imported from results/ and app/ on the next sync
        for old in FOLDERS:
            shutil.rmtree(datasets / old, ignore_errors=True)

    def _authors(self) -> None:
        old, new = self.root / "yazarlar.json", self.root / "authors.json"
        if not old.is_file() or new.exists():
            return
        data = json.loads(old.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "_aciklama" in data:
            data["_description"] = data.pop("_aciklama")
        new.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        old.unlink()


class LegacyDataMigration:
    """Translates values persisted by the old releases. Runs once per database."""

    def __init__(self, db: Database):
        self.db = db

    def needed(self) -> bool:
        return self.db.get_meta("layout_version") != LAYOUT_VERSION

    def run(self) -> None:
        if not self.needed():
            return
        with self.db.transaction():
            if self._has_legacy_data():
                self._enum_values()
                self._text_prefixes()
                self._sufficiency()
                self._ids()
                self._paths_and_texts()
                self._literature_scope()
            self.db.set_meta("layout_version", LAYOUT_VERSION)

    def _has_legacy_data(self) -> bool:
        return self.db.execute("SELECT 1 FROM meta LIMIT 1").fetchone() is not None

    def _enum_values(self) -> None:
        for (table, col), mapping in VALUE_MAPS.items():
            for old, new in mapping.items():
                self.db.execute(f"UPDATE {table} SET {col}=? WHERE {col}=?", (new, old))

    def _text_prefixes(self) -> None:
        for (table, col), pairs in TEXT_PREFIXES.items():
            for old, new in pairs:
                self.db.execute(f"UPDATE {table} SET {col}=replace({col}, ?, ?) WHERE instr({col}, ?) > 0",
                                (old, new, old))

    def _sufficiency(self) -> None:
        for row in self.db.execute("SELECT cycle, reviewer, sufficiency FROM code_reviews").fetchall():
            try:
                data = json.loads(row["sufficiency"] or "{}")
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            new = {SUFFICIENCY_KEYS.get(k, k): SUFFICIENCY_VALUES.get(v, v) if isinstance(v, str) else v
                   for k, v in data.items()}
            self.db.execute("UPDATE code_reviews SET sufficiency=? WHERE cycle=? AND reviewer=?",
                            (json.dumps(new, ensure_ascii=False), row["cycle"], row["reviewer"]))

    def _ids(self) -> None:
        self.db.execute("UPDATE runs SET id='RUN-' || substr(id, 3) WHERE id LIKE 'K-%'")
        self.db.execute("UPDATE code_reviews SET pilot_run='RUN-' || substr(pilot_run, 3) "
                        "WHERE pilot_run LIKE 'K-%'")
        self.db.execute("UPDATE code_issues SET id='CR' || substr(id, 3) WHERE id LIKE 'KR_-%'")

    def _update_texts(self, table: str, columns: tuple[str, ...], fn=translate_text) -> None:
        cols = ", ".join(columns)
        for row in self.db.execute(f"SELECT rowid AS _rid, {cols} FROM {table}").fetchall():
            changed = {c: fn(row[c]) for c in columns if isinstance(row[c], str) and fn(row[c]) != row[c]}
            if changed:
                sets = ", ".join(f"{c}=?" for c in changed)
                self.db.execute(f"UPDATE {table} SET {sets} WHERE rowid=?", (*changed.values(), row["_rid"]))

    def _paths_and_texts(self) -> None:
        self._update_texts("sections", ("text", "card"))
        self._update_texts("issues", ("text", "suggestion", "response"))
        self._update_texts("code_issues", ("text", "suggestion", "response", "file"), self._file_or_text)
        self._update_texts("code_reviews", ("summary", "raw"))
        self._update_texts("tasks", ("result",))
        self._update_texts("rev_comments", ("response",))
        self._update_texts("meta", ("value",))
        self._update_texts("objects", ("label", "content", "data_file", "origin"), self._object_field)
        self._update_texts("runs", ("log", "outputs", "purpose"), self._run_field)
        # derived from the folders: re-imported on the next sync
        self.db.execute("DELETE FROM results_files")
        for key in ("results_fingerprint", "app_fingerprint"):
            self.db.execute("DELETE FROM meta WHERE key=?", (key,))

    @staticmethod
    def _file_or_text(value: str) -> str:
        return APP_FILES.get(value, translate_text(value))

    @staticmethod
    def _object_field(value: str) -> str:
        if value.startswith(("fig:", "tbl:", "eq:")):
            kind, _, rest = value.partition(":")
            return f"{kind}:{translate_label(rest)}"
        if value.startswith("user_results:"):
            return "user_results:" + PATH_WORDS.get(value.split(":", 1)[1], value.split(":", 1)[1])
        return translate_path(value)

    @staticmethod
    def _run_field(value: str) -> str:
        value = _RUN_ID_RE.sub(r"RUN-\1", value)
        value = re.sub(r"\.kosular|kosu\.log|ciktilar/kosular|uygulama|bulgular|tablolar|sekiller|ciktilar|cikti\b",
                       lambda m: {".kosular": ".runs", "kosu.log": "run.log", "ciktilar/kosular": "outputs/runs",
                                  "cikti": "output"}.get(m.group(0), PATH_WORDS.get(m.group(0), m.group(0))),
                       value)
        return value.replace("yöntem diyagramı:", "method diagram:")

    def _literature_scope(self) -> None:
        access = self.db.get_meta("lit_access")
        try:
            parsed = json.loads(access) if access else None
        except json.JSONDecodeError:
            return
        if parsed == OLD_ALL_ACCESS and self.db.get_meta("lit_journals", "null") == "null":
            self.db.set_meta("lit_access", "null")
            self.db.set_meta("lit_journals", json.dumps(["hybrid-journal", "oa-journal"]))


def project_root_for(db_path: Path) -> Path:
    d = db_path.resolve().parent
    return d.parent if d.name.lower() == "data" else d


def migrate_legacy_project(db_path: Path) -> None:
    """Upgrade an old project in place: files first (the database is renamed), then the stored values."""
    LegacyFileMigration(project_root_for(db_path)).run()
    if db_path.exists():
        with Database(db_path) as db:
            LegacyDataMigration(db).run()
