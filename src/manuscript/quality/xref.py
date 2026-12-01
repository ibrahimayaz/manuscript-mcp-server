"""Figures / tables / equations: numbering, order checks and rendering into the text. Uses no model.

Writing convention (independent of style and language):
  @fig:sleep     mention in the text       -> "Figure 2" / "Şekil 2"
  @eq:model      mention of an equation    -> "Equation (1)" / "Denklem (1)"
  [[tbl:demo]]   placement on its own line -> caption + table
Numbers are NOT stored; they are derived from the text every time:
  figures and tables -> order of first mention (unmentioned ones last, in placement order)
  equations          -> placement order
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from manuscript.quality.checks import (PLACE_RE, RESULTS_FOLDER, XREF_RE, missing_numbers, significant_numbers,
                                       summarize)
from manuscript.results import FIXED_ORIGIN, ResultsFolder, dataset_text
from manuscript.storage.database import Database

__all__ = ["KINDS", "XrefFinding", "XrefAnalyzer", "analyze", "check_object_values", "numbering", "objects",
           "render", "summarize", "ObjectLabels"]

KINDS = ("fig", "tbl", "eq")

Position = tuple[int, int]               # (section order, offset)
Event = tuple[str, Position, str]        # (label, position, section id)


@dataclass
class XrefFinding:
    kind: str
    severity: str  # error | warning | info
    label: str
    section: str
    detail: str


def objects(db: Database) -> dict[str, sqlite3.Row]:
    return {r["label"]: r for r in db.execute("SELECT * FROM objects")}


def _events(sections: list[tuple[str, str]]) -> tuple[list[Event], list[Event]]:
    """(mentions, placements) in text order."""
    refs, places = [], []
    for i, (sid, text) in enumerate(sections):
        refs += [(m.group(1), (i, m.start()), sid) for m in XREF_RE.finditer(text)]
        places += [(m.group(1), (i, m.start()), sid) for m in PLACE_RE.finditer(text)]
    return refs, places


def numbering(sections: list[tuple[str, str]], objs: dict) -> dict[str, int]:
    refs, places = _events(sections)
    nums: dict[str, int] = {}
    for kind in KINDS:
        order: list[str] = []
        primary = places if kind == "eq" else refs + places  # mentions first: the first mention decides
        for label, _, _ in primary:
            if label.startswith(kind + ":") and label in objs and label not in order:
                order.append(label)
        # never used: the check report flags them anyway
        order += sorted(o for o in objs if o.startswith(kind + ":") and o not in order)
        nums.update({lbl: i + 1 for i, lbl in enumerate(order)})
    return nums


def check_object_values(db: Database, obj: sqlite3.Row, strict: bool = False) -> list[XrefFinding]:
    """Are the numbers in a table/figure caption and table body in its source (notes or data file)?
    strict=True (object placed in a results section): single-digit numbers are checked too."""
    note_ids = json.loads(obj["note_ids"] or "[]")
    text = obj["caption"] + ("\n" + obj["content"] if obj["kind"] == "tbl" else "")
    nums = significant_numbers(text, include_single=strict)
    if not nums:
        return []
    if not note_ids and not obj["data_file"]:
        return [XrefFinding("unsourced_values", "error", obj["label"], "-",
                            "Contains numbers but has no source: give note_ids or data_file.")]
    pool = ""
    if note_ids:
        qs = ",".join("?" * len(note_ids))
        for r in db.execute(f"SELECT claim, quote, source_id, page FROM notes WHERE id IN ({qs})", note_ids):
            pool += f" {r['claim']} {r['quote']}"
            pg = db.execute("SELECT text FROM pages WHERE source_id=? AND page=?", (r["source_id"], r["page"])).fetchone()
            if pg:
                pool += " " + pg["text"]
    if obj["data_file"] and Path(obj["data_file"]).is_file():
        pool += " " + dataset_text(Path(obj["data_file"]))
    missing = sorted(set(missing_numbers(nums, pool)))
    if missing:
        return [XrefFinding("value_not_in_source", "error", obj["label"], "-",
                            "Value(s) not found in the source: " + ", ".join(missing[:15]))]
    return []


class XrefAnalyzer:
    """Structural check of figure/table/equation mentions and placements across the manuscript."""

    def __init__(self, db: Database, sections: list[tuple[str, str]] | None = None):
        self.db = db
        if sections is None:
            sections = [(r["id"], r["text"]) for r in db.execute("SELECT id, text FROM sections ORDER BY ord")]
        self.results_sections = {r["id"] for r in db.execute("SELECT id FROM sections WHERE kind='results'")}
        self.objs = objects(db)
        self.refs, self.places = _events(sections)
        self.nums = numbering(sections, self.objs)
        self.placed: dict[str, tuple[Position, str]] = {}     # first placement
        self.first_ref: dict[str, tuple[Position, str]] = {}
        for label, pos, sid in self.refs:
            self.first_ref.setdefault(label, (pos, sid))

    def run(self) -> list[XrefFinding]:
        out = self._mentions() + self._placements()
        for label, o in self.objs.items():
            for check in OBJECT_CHECKS:
                out += check(self, label, o)
        return out + self._placement_order()

    def placed_section(self, label: str) -> str | None:
        return self.placed[label][1] if label in self.placed else None

    def _mentions(self) -> list[XrefFinding]:
        return [XrefFinding("undefined_ref", "error", label, sid, "Reference to an undefined object.")
                for label, _, sid in self.refs if label not in self.objs]

    def _placements(self) -> list[XrefFinding]:
        out = []
        for label, pos, sid in self.places:
            if label not in self.objs:
                out.append(XrefFinding("undefined_place", "error", label, sid, "An undefined object is placed."))
            elif label in self.placed:
                out.append(XrefFinding("duplicate_place", "error", label, sid, "The object is placed more than once."))
            else:
                self.placed[label] = (pos, sid)
        return out

    def _placement_order(self) -> list[XrefFinding]:
        """Placement order must follow numbering (Table 2 cannot be printed before Table 1)."""
        out = []
        for kind in ("fig", "tbl"):
            placed = [lbl for lbl, _ in sorted(self.placed.items(), key=lambda x: x[1][0])
                      if lbl.startswith(kind + ":")]
            seq = [self.nums[lbl] for lbl in placed]
            for a, b in zip(placed, placed[1:]):
                if self.nums[b] < self.nums[a]:
                    out.append(XrefFinding("order", "error", b, self.placed[b][1],
                                           f"Order error: {kind} {self.nums[b]} ({b}) is placed after {kind} "
                                           f"{self.nums[a]} ({a}). Placement order must follow first-mention order "
                                           f"(now: {seq})."))
        return out


# ───────────── Per-object checks ─────────────

ObjectCheck = Callable[[XrefAnalyzer, str, sqlite3.Row], list[XrefFinding]]
OBJECT_CHECKS: list[ObjectCheck] = []


def object_check(fn: ObjectCheck) -> ObjectCheck:
    """Register a per-object check (run in registration order)."""
    OBJECT_CHECKS.append(fn)
    return fn


@object_check
def _unplaced(a: XrefAnalyzer, label: str, o) -> list[XrefFinding]:
    if label in a.placed:
        return []
    return [XrefFinding("unplaced", "error", label, "-", f"Not placed: add [[{label}]] on its own line in the text.")]


@object_check
def _mention(a: XrefAnalyzer, label: str, o) -> list[XrefFinding]:
    eq = o["kind"] == "eq"
    if label not in a.first_ref:
        return [XrefFinding("unreferenced", "info" if eq else "error", label, a.placed_section(label) or "-",
                            f"Not mentioned in the text (@{label})." + (" Optional for equations." if eq else ""))]
    if label in a.placed and not eq and a.placed[label][0] < a.first_ref[label][0]:
        return [XrefFinding("placed_before_mention", "warning", label, a.placed[label][1],
                            "The object is placed before its first mention in the text.")]
    return []


@object_check
def _caption(a: XrefAnalyzer, label: str, o) -> list[XrefFinding]:
    if o["kind"] in ("fig", "tbl") and not o["caption"].strip():
        return [XrefFinding("missing_caption", "error", label, "-", "Caption is missing.")]
    return []


@object_check
def _figure_file(a: XrefAnalyzer, label: str, o) -> list[XrefFinding]:
    if o["kind"] == "fig" and not Path(o["content"]).is_file():
        return [XrefFinding("missing_file", "error", label, "-", f"Figure file not found: {o['content']}")]
    return []


@object_check
def _values(a: XrefAnalyzer, label: str, o) -> list[XrefFinding]:
    if o["kind"] not in ("fig", "tbl"):
        return []
    sec = a.placed_section(label)
    in_results = sec in a.results_sections
    out = check_object_values(a.db, o, strict=in_results)
    if in_results and not (o["origin"] == FIXED_ORIGIN or ResultsFolder(a.db).contains(o["data_file"])):
        out.append(XrefFinding("results_object_needs_data", "error", label, sec,
                               f"A table/figure in the results section must come from the fixed results folder "
                               f"({RESULTS_FOLDER}/) or be linked to a data file there (data_file); literature "
                               "notes cannot be the source of findings."))
    return out


def analyze(db: Database, sections: list[tuple[str, str]] | None = None) -> list[XrefFinding]:
    return XrefAnalyzer(db, sections).run()


# ───────────── Rendering into the text (preview and Pandoc) ─────────────

class ObjectLabels(Protocol):
    def object_label(self, kind: str) -> str: ...


def render(db: Database, text: str, nums: dict[str, int], labels: ObjectLabels, warnings: list[str],
           fig_path: Callable[[str], str] | None = None) -> str:
    """labels: localized object names (the manuscript Language); fig_path maps a figure file to its output path
    (export: relative copy)."""
    objs = objects(db)
    name_of = labels.object_label
    fig_path = fig_path or (lambda p: Path(p).as_posix())

    def name(label: str) -> str:
        if label not in objs:
            warnings.append(f"Undefined object: {label}")
            return "[??]"
        k = objs[label]["kind"]
        return f"{name_of(k)} ({nums[label]})" if k == "eq" else f"{name_of(k)} {nums[label]}"

    def place(m) -> str:
        label = m.group(1)
        o = objs.get(label)
        if o is None:
            warnings.append(f"Undefined object: {label}")
            return "[??]"
        n = nums[label]
        if o["kind"] == "fig":
            return f"![{name_of('fig')} {n}. {o['caption']}]({fig_path(o['content'])})"
        if o["kind"] == "tbl":
            return f"**{name_of('tbl')} {n}.** {o['caption']}\n\n{o['content'].strip()}\n"
        return f"$$ {o['content'].strip()} \\qquad ({n}) $$"

    text = PLACE_RE.sub(place, text)
    return XREF_RE.sub(lambda m: name(m.group(1)), text)
