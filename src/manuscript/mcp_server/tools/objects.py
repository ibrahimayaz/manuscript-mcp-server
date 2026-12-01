"""Figures, tables and equations (numbered from their order in the text) and the user's data files."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from manuscript.mcp_server.services import compact_json
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.profiles.language import current_language
from manuscript.quality import xref
from manuscript.quality.checks import PLACE_RE, XREF_RE, summarize
from manuscript.results import FIGURE_EXT, USER_ORIGIN, data_dir, datasets_dir, resolve_dataset

VALUE_CHECKED_KINDS = ("fig", "tbl")
MIN_READ_CHARS, MAX_READ_CHARS = 200, 20000


def _check_label(label: str, kind: str) -> str:
    if not re.fullmatch(rf"{kind}:[a-z0-9_-]+", label):
        raise ValueError(f"The label must look like '{kind}:lowercase_digits' (e.g. {kind}:demographics).")
    return label


def _warnings(problems) -> str:
    return "".join(f"\nWARNING: {p.detail}" for p in problems)


class ObjectTools(ToolGroup):
    def add_table(self, label: str, caption: str, table_markdown: str, note_ids: list[str] | None = None,
                  data_file: str | None = None) -> str:
        """Add a table. table_markdown: a Markdown pipe table (| a | b |). Values must come ONLY from the notes in
        note_ids or from the user's data file (data_file, see list_datasets); a number not in the source is reported
        as an error. Do not number it: the system numbers it by its order in the text."""
        _check_label(label, "tbl")
        lines = [ln for ln in table_markdown.strip().splitlines() if ln.strip()]
        if len(lines) < 3 or not all(ln.lstrip().startswith("|") for ln in lines):
            raise ValueError("A Markdown pipe table is expected: header row, |---| separator and at least one data row.")
        return self._insert(label, "tbl", caption, table_markdown.strip(), self._note_ids_json(note_ids),
                            self._dataset_path(data_file))

    def add_equation(self, label: str, latex: str, caption: str = "") -> str:
        """Add an equation (LaTeX without $, e.g. 'y = \\beta_0 + \\beta_1 x'). The system numbers it."""
        _check_label(label, "eq")
        if not latex.strip() or "$" in latex:
            raise ValueError("Give the LaTeX expression without $ signs.")
        return self._insert(label, "eq", caption, latex.strip(), "[]", None)

    def add_figure(self, label: str, path: str, caption: str, note_ids: list[str] | None = None,
                   data_file: str | None = None) -> str:
        """[User/admin] Add a ready figure file (png/jpg/pdf); it is copied under data/figures/."""
        _check_label(label, "fig")
        src = Path(path).expanduser().resolve()
        if not src.is_file() or src.suffix.lower() not in FIGURE_EXT:
            raise ValueError(f"Figure file missing or format not supported ({', '.join(sorted(FIGURE_EXT))}): {src}")
        dest = data_dir(self.db) / "figures" / f"{label.split(':', 1)[1]}{src.suffix.lower()}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        return self._insert(label, "fig", caption, str(dest), self._note_ids_json(note_ids),
                            self._dataset_path(data_file))

    def update_object(self, label: str, caption: str | None = None, content: str | None = None,
                      note_ids: list[str] | None = None) -> str:
        """Update a table/equation's content, caption or source notes (a figure file cannot be changed)."""
        row = self.db.execute("SELECT * FROM objects WHERE label=?", (label,)).fetchone()
        if not row:
            raise ValueError(f"No such object: {label}")
        if content is not None and row["kind"] == "fig":
            raise ValueError("The user changes the figure file (manuscript add-figure / add-results).")
        if caption is not None and row["kind"] == "fig" and not self.ctx.is_admin:
            raise ValueError("The user gives the figure caption (the writer cannot see the image): "
                             "manuscript caption <label> \"...\"")
        if content is not None and row["origin"].startswith(USER_ORIGIN) and not self.ctx.is_admin:
            raise ValueError("This table comes from the user's results folder; its content is taken verbatim from "
                             "the file. To change it, update the folder and re-import with 'manuscript add-results'.")
        with self.db.transaction():
            self.db.execute("UPDATE objects SET caption=COALESCE(?, caption), content=COALESCE(?, content), "
                            "note_ids=COALESCE(?, note_ids) WHERE label=?",
                            (caption, content, self._note_ids_json(note_ids) if note_ids is not None else None,
                             label))
        return "ok" + _warnings(self._value_problems(label))

    def delete_object(self, label: str) -> str:
        """[Admin] Delete an object (if the text mentions it, remove it from the text first)."""
        for r in self.db.execute("SELECT id, text FROM sections"):
            if label in XREF_RE.findall(r["text"]) + PLACE_RE.findall(r["text"]):
                raise ValueError(f"{label} is used in section {r['id']}.")
        with self.db.transaction():
            self.db.execute("DELETE FROM objects WHERE label=?", (label,))
        return "ok"

    def list_objects(self) -> str:
        """Figures/tables/equations: label | current number | caption | source."""
        secs = [(r["id"], r["text"]) for r in self.db.execute("SELECT id, text FROM sections ORDER BY ord")]
        objs = xref.objects(self.db)
        nums = xref.numbering(secs, objs)
        lang = current_language(self.db)
        rows = sorted(objs.values(), key=lambda o: (xref.KINDS.index(o["kind"]), nums.get(o["label"], 0)))
        return "\n".join(
            f"{o['label']} | {lang.object_label(o['kind'])} {nums.get(o['label'], '?')} | {o['caption'][:70] or '-'} | "
            f"source: {', '.join(json.loads(o['note_ids'])) or (Path(o['data_file']).name if o['data_file'] else '-')}"
            for o in rows) or "(no objects)"

    def check_xrefs(self, include_info: bool = False) -> str:
        """Figure/table/equation check (no model): undefined reference, object not placed/not mentioned, placed
        twice, placed before its first mention, numbering order, missing caption/file, value not in the source."""
        found = xref.analyze(self.db)
        if not include_info:
            found = [f for f in found if f.severity != "info"]
        return compact_json(summarize(found))

    def _insert(self, label: str, kind: str, caption: str, content: str, note_ids: str, data_file: str | None) -> str:
        with self.db.transaction():
            if self.db.execute("SELECT 1 FROM objects WHERE label=?", (label,)).fetchone():
                raise ValueError(f"{label} already exists; use update_object.")
            self.db.execute("INSERT INTO objects(label, kind, caption, content, note_ids, data_file, created_by) "
                            "VALUES(?,?,?,?,?,?,?)", (label, kind, caption, content, note_ids, data_file,
                                                      self.ctx.role))
        msg = f"ok {label}. Mention it in the text with @{label}, place it on its own line with [[{label}]]."
        return msg + _warnings(self._value_problems(label))

    def _value_problems(self, label: str) -> list:
        row = self.db.execute("SELECT * FROM objects WHERE label=?", (label,)).fetchone()
        return xref.check_object_values(self.db, row) if row["kind"] in VALUE_CHECKED_KINDS else []

    def _note_ids_json(self, note_ids: list[str] | None) -> str:
        ids = list(dict.fromkeys(note_ids or []))
        if ids:
            known = {r["id"] for r in self.db.execute(
                f"SELECT id FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids)}
            bad = [i for i in ids if i not in known]
            if bad:
                raise ValueError(f"Unknown note: {', '.join(bad)}")
        return compact_json(ids)

    def _dataset_path(self, name: str | None) -> str | None:
        return str(dataset_path(self.db, name)) if name else None


def dataset_path(db, name: str) -> Path:
    p = resolve_dataset(db, name)
    if p is None:
        raise ValueError(f"No such data file: {name}. See list_datasets (the user puts result data in the fixed "
                         "'results/' folder).")
    return p


class DatasetTools(ToolGroup):
    def list_datasets(self) -> str:
        """The user's data and results folders: path (used in the [D:path] tag) | kind | size | manuscript object.
        Kinds: table (result table), figure, code (never executed; read it for the Methods), text (output/log)."""
        d = datasets_dir(self.db)
        if not d.is_dir():
            return "(no data files)"
        manifest = {r["path"]: r for r in self.db.execute("SELECT * FROM results_files")}
        lines = []
        for p in sorted(x for x in d.rglob("*") if x.is_file()):
            rel = p.relative_to(d).as_posix()
            m = manifest.get(rel)
            kind = m["kind"] if m else "data"
            lines.append(f"{rel} | {kind} | {p.stat().st_size} bytes" + (f" | {m['label']}" if m and m["label"] else ""))
        return "\n".join(lines) or "(no data files)"

    def read_dataset(self, name: str, max_chars: int = 4000) -> str:
        """The first max_chars characters of a data file (CSV/TXT)."""
        text = dataset_path(self.db, name).read_text(encoding="utf-8", errors="replace")
        n = max(MIN_READ_CHARS, min(int(max_chars), MAX_READ_CHARS))
        return text[:n] + ("\n…(truncated)" if len(text) > n else "")
