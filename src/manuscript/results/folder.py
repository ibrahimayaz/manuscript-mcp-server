"""Results folder import: code + tables + figures.

FIXED FOLDER: results/ in the project root (next to data/; created by `manuscript init`). The user puts the code
and analysis outputs they actually obtained there. Results sections are fed ONLY from this folder
([D:results/...]). When the folder changes it is re-imported automatically (orchestrator, check, MCP server start).

    manuscript add-results                → import the fixed folder now
    manuscript add-results other_folder/  → imported under data/datasets/other_folder/ (not a results source)

  tables (.csv .tsv .xlsx)  → data source ([D:results/tables/t1.csv]); small ones become manuscript tables
                               (numbers verbatim from the file: the writer does not retype them)
  figures (.png .jpg .pdf)  → manuscript figure; linked to a CSV with the same name if present
  code (.py .R .ipynb ...)  → NEVER EXECUTED; read for the Methods section. .ipynb: cells + outputs as text
  text (.txt .md .log ...)  → readable source (e.g. output log, package versions)

Captions: captions.csv in the folder root (file;caption) or <file>.caption.txt. A figure without a caption is an
error: the writer cannot see the image, so the user writes figure captions.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from manuscript.quality.checks import RESULTS_FOLDER
from manuscript.results.files import FILE_TYPES, FileKind, csv_to_markdown, file_sha, read_rows, slug
from manuscript.results.paths import datasets_dir, project_root
from manuscript.storage.database import Database

SKIP_DIRS = {".git", "__pycache__", ".ipynb_checkpoints", "node_modules", ".venv", "venv", "renv", ".Rproj.user"}
TABLE_MAX_ROWS, TABLE_MAX_COLS = 30, 10
USER_ORIGIN = "user_results"
FIXED_ORIGIN = f"{USER_ORIGIN}:{RESULTS_FOLDER}"
CAPTIONS_FILE = "captions.csv"
README_NAME = "README.txt"
FIXED_SUBDIRS = ("code", "tables", "figures", "outputs")
# One figure saved in several formats (e.g. paper_style.save: plot.png + plot.pdf): the raster one is the figure.
FIGURE_PREFERENCE = {".png": 0, ".jpg": 1, ".jpeg": 1, ".pdf": 2}
README_TEXT = f"""RESULTS FOLDER (fixed): the manuscript's results are read ONLY from this folder.

Put the analysis code and the results you actually obtained here:
  code/     .py .R .ipynb .do .sps ...  → NEVER executed; the Methods section is written from the code
  tables/   .csv .tsv .xlsx             → result tables (small ones become manuscript tables directly)
  figures/  .png .jpg .pdf              → figures (a .csv with the same name counts as the figure's data)
  outputs/  .txt .log .md ...           → output logs (test statistics, package versions)
Subfolder names are free; these are only suggestions.

Captions: {CAPTIONS_FILE} (file;caption), e.g.  tables/t1.csv;Group means
or <file>.caption.txt. You write the figure captions (the writer agent cannot see images).

The system re-imports the folder automatically when it changes (run, check, agent session start).
To import now and see the report:  manuscript add-results
Data tag in the text:  [D:{RESULTS_FOLDER}/tables/t1.csv]
"""


@dataclass
class ImportReport:
    name: str
    tables: list[str] = field(default_factory=list)
    data: list[str] = field(default_factory=list)
    figures: list[str] = field(default_factory=list)
    code: list[str] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    missing_captions: list[str] = field(default_factory=list)

    def summary(self) -> str:
        """One line: counts per kind and the labels that still need a caption."""
        return (f"{len(self.tables)} tables, {len(self.figures)} figures, {len(self.code)} code, "
                f"{len(self.text)} outputs"
                + (f"; CAPTION REQUIRED: {', '.join(self.missing_captions)}" if self.missing_captions else ""))

    def format(self) -> str:
        lines = [f"Results folder '{self.name}' imported (code was NOT EXECUTED). Data tag: [D:{self.name}/<file>]"]
        for items, title in ((self.tables, "Manuscript table"), (self.figures, "Manuscript figure"),
                             (self.data, "Raw data (source only)"), (self.code, "Code (read for Methods)"),
                             (self.text, "Text/output"), (self.skipped, "Skipped")):
            if items:
                lines.append(f"{title} ({len(items)}):")
                lines += [f"  {x}" for x in items]
        if self.missing_captions:
            lines.append("CAPTION REQUIRED: " + ", ".join(self.missing_captions)
                         + f"  → add {CAPTIONS_FILE} and re-import, or: manuscript caption <label> \"...\"")
        return "\n".join(lines)


def _skipped_dir(rel: Path) -> bool:
    return any(part in SKIP_DIRS for part in rel.parts)


def _stem(rel: str) -> str:
    return Path(rel).with_suffix("").as_posix()


def _captions(folder: Path) -> dict[str, str]:
    caps: dict[str, str] = {}
    cf = folder / CAPTIONS_FILE
    if cf.is_file():
        for row in read_rows(cf):
            if len(row) >= 2 and row[0].strip() and row[0].strip().lower() != "file":
                caps[row[0].strip().replace("\\", "/")] = row[1].strip()
    for p in folder.rglob("*.caption.txt"):
        caps[p.relative_to(folder).as_posix().removesuffix(".caption.txt")] = p.read_text(encoding="utf-8").strip()
    return caps


class FolderImporter:
    """Copies a folder into data/datasets/<name>/ and turns its tables/figures into manuscript objects."""

    def __init__(self, db: Database):
        self.db = db

    def run(self, folder: str | Path, name: str | None = None) -> ImportReport:
        src_root = Path(folder).expanduser().resolve()
        if not src_root.is_dir():
            raise ValueError(f"Folder does not exist: {src_root}")
        name = slug(name or src_root.name)
        fixed = ResultsFolder(self.db).path
        if name == RESULTS_FOLDER and not (fixed.is_dir() and os.path.samefile(src_root, fixed)):
            raise ValueError(f"The name '{RESULTS_FOLDER}' is reserved for the fixed results folder ({fixed}). "
                             "Put the files there and run 'manuscript add-results', or give another --name.")
        dest_root = datasets_dir(self.db) / name
        if dest_root.exists():
            shutil.rmtree(dest_root)  # re-import: the current analysis output is authoritative
        dest_root.mkdir(parents=True)
        report = ImportReport(name)
        files = self._copy_files(src_root, dest_root, report)
        self._store(files, dest_root, _captions(src_root), report)
        return report

    def _copy_files(self, src_root: Path, dest_root: Path, report: ImportReport) -> list[tuple[str, Path, FileKind]]:
        files: list[tuple[str, Path, FileKind]] = []  # (relative path, copy, kind)
        for p in sorted(src_root.rglob("*")):
            if not p.is_file() or _skipped_dir(p.relative_to(src_root)):
                continue
            rel = p.relative_to(src_root).as_posix()
            if rel in (CAPTIONS_FILE, README_NAME) or rel.endswith(".caption.txt"):
                continue
            ftype = FILE_TYPES.get(p.suffix.lower())
            if ftype is None:
                report.skipped.append(f"{rel} (unsupported type)")
                continue
            if ftype.max_bytes is not None and p.stat().st_size > ftype.max_bytes:
                report.skipped.append(f"{rel} (too large)")
                continue
            dest = dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            files += [(out.relative_to(dest_root).as_posix(), out, ftype.kind) for out in ftype.ingest(p, dest)]
        return self._mark_figure_alternatives(files)

    @staticmethod
    def _mark_figure_alternatives(files: list[tuple[str, Path, FileKind]]) -> list[tuple[str, Path, FileKind]]:
        best: dict[str, str] = {}
        for r, _, k in files:
            if k == FileKind.FIGURE:
                st = _stem(r)
                if st not in best or FIGURE_PREFERENCE[Path(r).suffix.lower()] < \
                        FIGURE_PREFERENCE[Path(best[st]).suffix.lower()]:
                    best[st] = r
        return [(r, d, FileKind.FIGURE_ALT if k == FileKind.FIGURE and best[_stem(r)] != r else k)
                for r, d, k in files]

    def _store(self, files: list[tuple[str, Path, FileKind]], dest_root: Path, caps: dict[str, str],
               report: ImportReport) -> None:
        name = report.name
        table_stems = {_stem(r): r for r, _, k in files if k == FileKind.TABLE}
        fig_stems = {_stem(r) for r, _, k in files if k == FileKind.FIGURE}
        with self.db.transaction():
            self.db.execute("DELETE FROM results_files WHERE folder=?", (name,))
            for rel, dest, kind in files:
                label = None
                tag = f"{name}/{rel}"
                stem = _stem(rel)
                cap = caps.get(rel) or caps.get(stem)
                if kind == FileKind.TABLE and stem in fig_stems:
                    report.data.append(f"{tag} (figure data)")  # source of a figure, not a separate table
                elif kind == FileKind.TABLE:
                    md, nrows, ncols = csv_to_markdown(dest)
                    if md and nrows <= TABLE_MAX_ROWS and ncols <= TABLE_MAX_COLS:
                        label = self._label("tbl", name, rel)
                        self._upsert(label, "tbl", cap, md, str(dest), name)
                        report.tables.append(f"{label} ← {tag}" + ("" if cap else " (no caption)"))
                        if not cap:
                            report.missing_captions.append(label)
                    else:
                        report.data.append(f"{tag} ({nrows} rows × {ncols} columns: raw data, no table made)")
                elif kind == FileKind.FIGURE:
                    label = self._label("fig", name, rel)
                    data = str(dest_root / table_stems[stem]) if stem in table_stems else None
                    self._upsert(label, "fig", cap, str(dest), data, name)
                    report.figures.append(f"{label} ← {tag}" + (f" (data: {table_stems[stem]})" if data else "")
                                          + ("" if cap else " (no caption)"))
                    if not cap:
                        report.missing_captions.append(label)
                elif kind == FileKind.FIGURE_ALT:
                    report.data.append(f"{tag} (alternative figure format: high resolution/vector)")
                else:
                    getattr(report, kind.value).append(tag)
                self.db.execute("INSERT INTO results_files(path, folder, kind, size, sha, label) VALUES(?,?,?,?,?,?)",
                                (tag, name, kind.value, dest.stat().st_size, file_sha(dest), label))

    def _label(self, kind: str, name: str, rel: str) -> str:
        base = f"{kind}:{slug(_stem(rel))}"
        row = self.db.execute("SELECT origin FROM objects WHERE label=?", (base,)).fetchone()
        if row is None or row["origin"] == f"{USER_ORIGIN}:{name}":
            return base
        return f"{kind}:{slug(name)}_{slug(_stem(rel))}"

    def _upsert(self, label: str, kind: str, caption: str | None, content: str, data_file: str | None,
                name: str) -> None:
        origin = f"{USER_ORIGIN}:{name}"
        if self.db.execute("SELECT 1 FROM objects WHERE label=?", (label,)).fetchone() is None:
            self.db.execute("INSERT INTO objects(label, kind, caption, content, note_ids, data_file, created_by, origin) "
                            "VALUES(?,?,?,?, '[]', ?, 'user', ?)", (label, kind, caption or "", content, data_file, origin))
        else:  # re-import: content is updated; without a caption in the folder the old caption is kept
            self.db.execute("UPDATE objects SET content=?, data_file=?, caption=COALESCE(NULLIF(?, ''), caption), "
                            "origin=? WHERE label=?", (content, data_file, caption or "", origin, label))


class ResultsFolder:
    """The project's fixed results folder and its synchronisation into the database."""

    def __init__(self, db: Database):
        self.db = db

    @property
    def path(self) -> Path:
        """<project root>/results; MANUSCRIPT_RESULTS_DIR points elsewhere."""
        env = os.environ.get("MANUSCRIPT_RESULTS_DIR")
        if env:
            return Path(env).expanduser().resolve()
        return project_root(self.db) / RESULTS_FOLDER

    def ensure(self) -> Path:
        """Create the folder with its suggested subfolders, README and captions file."""
        d = self.path
        for sub in FIXED_SUBDIRS:
            (d / sub).mkdir(parents=True, exist_ok=True)
        if not (d / README_NAME).exists():
            (d / README_NAME).write_text(README_TEXT, encoding="utf-8")
        if not (d / CAPTIONS_FILE).exists():
            (d / CAPTIONS_FILE).write_text("file;caption\n", encoding="utf-8")
        return d

    def _fingerprint(self) -> str:
        folder = self.path
        h = hashlib.sha256()
        for p in sorted(folder.rglob("*")):
            if p.is_file() and not _skipped_dir(p.relative_to(folder)):
                st = p.stat()
                h.update(f"{p.relative_to(folder).as_posix()}|{st.st_size}|{st.st_mtime_ns}\n".encode())
        return h.hexdigest()[:16]

    def sync(self, force: bool = False) -> ImportReport | None:
        """Re-import when the folder changed (or force); None when unchanged or missing."""
        if not self.path.is_dir():
            return None
        fp = self._fingerprint()
        if not force and fp == self.db.get_meta("results_fingerprint"):
            return None
        report = FolderImporter(self.db).run(self.path, RESULTS_FOLDER)
        with self.db.transaction():
            self.db.set_meta("results_fingerprint", fp)
        return report

    def has_results(self) -> bool:
        """Does the imported folder hold at least one result-bearing file (table, figure or output)?"""
        return self.db.execute(
            "SELECT 1 FROM results_files WHERE folder=? AND kind IN (?,?,?) LIMIT 1",
            (RESULTS_FOLDER, FileKind.TABLE.value, FileKind.FIGURE.value, FileKind.TEXT.value)).fetchone() is not None

    def contains(self, path: str | None) -> bool:
        """Is the file inside the imported copy of the folder (data/datasets/results)?"""
        if not path:
            return False
        root = (datasets_dir(self.db) / RESULTS_FOLDER).resolve()
        return root in Path(path).resolve().parents
