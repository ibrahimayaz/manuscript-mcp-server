"""File kinds of a results folder and the converters that turn them into readable data files.

Each extension maps to a `FileType` in `FILE_TYPES`: a new format is supported by registering it, without
touching the importer. Code is NEVER executed, only copied (notebooks are flattened to text).
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Callable

TABLE_EXT = {".csv", ".tsv"}
XLSX_EXT = {".xlsx", ".xlsm"}
FIGURE_EXT = {".png", ".jpg", ".jpeg", ".pdf"}
CODE_EXT = {".py", ".r", ".rmd", ".qmd", ".ipynb", ".m", ".do", ".sps", ".jl", ".sas", ".sql", ".sh", ".stan", ".ado"}
TEXT_EXT = {".txt", ".md", ".log", ".json", ".yaml", ".yml", ".lock", ".toml", ".cfg", ".ini", ".out"}
MAX_TEXT_BYTES = 5 * 1024 * 1024


class FileKind(StrEnum):
    """Stored in results_files.kind."""
    TABLE = "table"
    FIGURE = "figure"
    FIGURE_ALT = "figure_alt"   # another format of a figure that has a preferred (raster) file
    CODE = "code"
    TEXT = "text"


# ───────────── Helpers ─────────────

def slug(s: str) -> str:
    s = s.replace("ı", "i").replace("İ", "I")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_") or "x"


def file_sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def dataset_text(path: Path) -> str:
    """Data file as text with cells separated by ' | '. In a CSV, numbers stick to the delimiter ('A,57') and the
    number matcher would miss them in raw text. The delimiter is sniffed, so '3,4' in a semicolon CSV stays a
    decimal number."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() not in (".csv", ".tsv", ".txt"):
        return text
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
    return "\n".join(" | ".join(row) for row in csv.reader(text.splitlines(), dialect))


def read_rows(path: Path) -> list[list[str]]:
    return [row.split(" | ") for row in dataset_text(path).splitlines() if row.strip()]


def csv_to_markdown(path: Path) -> tuple[str, int, int]:
    """(Markdown pipe table, data rows, columns)."""
    rows = read_rows(path)
    if not rows:
        return "", 0, 0
    width = max(len(r) for r in rows)
    rows = [[c.strip().replace("|", "\\|") for c in r] + [""] * (width - len(r)) for r in rows]
    md = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    md += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(md), len(rows) - 1, width


# ───────────── Converters ─────────────

def xlsx_to_csvs(src: Path, dest_dir: Path) -> list[Path]:
    """One semicolon CSV per worksheet (computed formula values)."""
    from openpyxl import load_workbook

    wb = load_workbook(src, read_only=True, data_only=True)
    out = []
    sheets = wb.worksheets
    for ws in sheets:
        name = src.stem if len(sheets) == 1 else f"{src.stem}__{slug(ws.title)}"
        dest = dest_dir / f"{name}.csv"
        with open(dest, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter=";")
            for row in ws.iter_rows(values_only=True):
                if row is None or all(v is None for v in row):
                    continue
                # Drop float noise (0.30000000000000004 -> 0.3); number matching tolerates comma/point anyway.
                w.writerow(["" if v is None else (f"{v:.10g}" if isinstance(v, float) else str(v)) for v in row])
        out.append(dest)
    wb.close()
    return out


def notebook_to_text(src: Path, dest: Path) -> Path:
    """Jupyter notebook -> plain text: code cells with their outputs, and markdown cells."""
    nb = json.loads(src.read_text(encoding="utf-8", errors="replace"))
    parts = []
    for i, cell in enumerate(nb.get("cells", []), 1):
        srcs = "".join(cell.get("source", []))
        if cell.get("cell_type") == "code":
            parts.append(f"# [cell {i}]\n{srcs}")
            for o in cell.get("outputs", []):
                txt = "".join(o.get("text", [])) or "".join((o.get("data") or {}).get("text/plain", []))
                if txt.strip():
                    parts.append(f"# [output {i}]\n{txt}")
        elif cell.get("cell_type") == "markdown":
            parts.append(f"# [markdown {i}]\n{srcs}")
    dest.write_text("\n\n".join(parts), encoding="utf-8")
    return dest


def _copy(src: Path, dest: Path) -> list[Path]:
    shutil.copyfile(src, dest)
    return [dest]


# ───────────── Registry ─────────────

@dataclass(frozen=True)
class FileType:
    kind: FileKind
    ingest: Callable[[Path, Path], list[Path]]   # (source file, destination path) -> produced files
    max_bytes: int | None = None


FILE_TYPES: dict[str, FileType] = {}


def register(extensions: set[str], file_type: FileType) -> None:
    for ext in extensions:
        FILE_TYPES[ext] = file_type


register(TEXT_EXT, FileType(FileKind.TEXT, _copy, MAX_TEXT_BYTES))
register(CODE_EXT, FileType(FileKind.CODE, _copy, MAX_TEXT_BYTES))
register({".ipynb"}, FileType(FileKind.CODE, lambda s, d: [notebook_to_text(s, d.with_suffix(".ipynb.txt"))]))
register(TABLE_EXT, FileType(FileKind.TABLE, _copy))
register(XLSX_EXT, FileType(FileKind.TABLE, lambda s, d: xlsx_to_csvs(s, d.parent)))
register(FIGURE_EXT, FileType(FileKind.FIGURE, _copy))
