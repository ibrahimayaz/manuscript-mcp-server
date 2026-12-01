"""Where a project's files live, derived from the database location.

    <project root>/data/manuscript.db     the database
    <project root>/data/datasets/         imported data files ([D:...] tags resolve here)
    <project root>/results/               the fixed results folder (user's code, tables, figures)
"""

from __future__ import annotations

from pathlib import Path

from manuscript.storage.database import Database


def data_dir(db: Database) -> Path:
    """Folder holding the database (data/ in a normal project)."""
    return Path(db.path).resolve().parent


def datasets_dir(db: Database) -> Path:
    return data_dir(db) / "datasets"


def project_root(db: Database) -> Path:
    """Root of the user's files (results/, authors.json, export/): the parent of data/ when the database lives in
    data/, otherwise the database's own folder."""
    d = data_dir(db)
    return d.parent if d.name.lower() == "data" else d


def resolve_dataset(db: Database, name: str) -> Path | None:
    """Safely resolve the relative path of a [D:...] tag (it cannot escape the datasets folder)."""
    root = datasets_dir(db).resolve()
    p = (root / name).resolve()
    if root not in p.parents and p != root:
        return None
    return p if p.is_file() else None
