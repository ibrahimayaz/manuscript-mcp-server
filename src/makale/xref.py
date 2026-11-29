"""Şekil / tablo / denklem: numaralandırma, sıra kontrolü ve metne yerleştirme. Model kullanmaz.

Yazım kuralı (stil ve dilden bağımsız):
  @fig:uyku      metinde anma            → "Şekil 2" / "Figure 2"
  @eq:model      denkleme anma           → "Denklem (1)" / "Equation (1)"
  [[tbl:demo]]   ayrı satırda yerleşim   → başlık + tablo
Numaralar SAKLANMAZ; her seferinde metindeki sıradan hesaplanır:
  şekil ve tablo → ilk anılış sırası (anılmayanlar sona, yerleşim sırasıyla)
  denklem        → yerleşim sırası
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

from . import checks
from .checks import PLACE_RE, XREF_RE

KINDS = ("fig", "tbl", "eq")


@dataclass
class XFinding:
    kind: str
    severity: str  # error | warning | info
    label: str
    section: str
    detail: str


def objects(con: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    return {r["label"]: r for r in con.execute("SELECT * FROM objects")}


def _events(sections: list[tuple[str, str]]):
    """(refs, places): her biri [(label, (bölüm_sırası, ofset), bölüm_id)] metin sırasıyla."""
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
        primary = places if kind == "eq" else refs + places  # refs önce: ilk anılış belirleyici
        for label, _, _ in primary:
            if label.startswith(kind + ":") and label in objs and label not in order:
                order.append(label)
        for label in sorted(o for o in objs if o.startswith(kind + ":") and o not in order):
            order.append(label)  # hiç geçmeyenler: kontrol raporu zaten hata verir
        nums.update({lbl: i + 1 for i, lbl in enumerate(order)})
    return nums


def analyze(con: sqlite3.Connection, sections: list[tuple[str, str]] | None = None) -> list[XFinding]:
    if sections is None:
        sections = [(r["id"], r["text"]) for r in con.execute("SELECT id, text FROM sections ORDER BY ord")]
    results_secs = {r["id"] for r in con.execute("SELECT id FROM sections WHERE kind='results'")}
    objs = objects(con)
    refs, places = _events(sections)
    nums = numbering(sections, objs)
    out: list[XFinding] = []

    for label, _, sid in refs:
        if label not in objs:
            out.append(XFinding("undefined_ref", "error", label, sid, "Tanımsız nesneye atıf."))
    seen_place: dict[str, tuple] = {}
    for label, pos, sid in places:
        if label not in objs:
            out.append(XFinding("undefined_place", "error", label, sid, "Tanımsız nesne yerleştirilmiş."))
        elif label in seen_place:
            out.append(XFinding("duplicate_place", "error", label, sid, "Nesne birden fazla yerleştirilmiş."))
        else:
            seen_place[label] = (pos, sid)

    first_ref: dict[str, tuple] = {}
    for label, pos, sid in refs:
        first_ref.setdefault(label, (pos, sid))

    for label, o in objs.items():
        k = o["kind"]
        if label not in seen_place:
            out.append(XFinding("unplaced", "error", label, "-", f"Yerleştirilmemiş: metne ayrı satırda [[{label}]] ekle."))
        if label not in first_ref:
            sev = "info" if k == "eq" else "error"
            out.append(XFinding("unreferenced", sev, label, seen_place.get(label, (None, "-"))[1],
                                f"Metinde anılmıyor (@{label})." + (" Denklemlerde zorunlu değil." if k == "eq" else "")))
        elif label in seen_place and k != "eq" and seen_place[label][0] < first_ref[label][0]:
            out.append(XFinding("placed_before_mention", "warning", label, seen_place[label][1],
                                "Nesne metinde ilk anıldığı yerden önce yerleştirilmiş."))
        if k in ("fig", "tbl") and not o["caption"].strip():
            out.append(XFinding("missing_caption", "error", label, "-", "Başlık (caption) eksik."))
        if k == "fig" and not Path(o["content"]).is_file():
            out.append(XFinding("missing_file", "error", label, "-", f"Şekil dosyası yok: {o['content']}"))
        if k in ("fig", "tbl"):
            sec = seen_place.get(label, (None, None))[1]
            out += _check_numbers(con, o, strict=sec in results_secs)
            if sec in results_secs:
                from . import results
                if not (o["origin"] == results.FIXED_ORIGIN or results.in_fixed(con, o["data_file"])):
                    out.append(XFinding("results_object_needs_data", "error", label, sec,
                                        "Bulgu bölümündeki tablo/şekil sabit bulgu klasöründen ("
                                        f"{results.RESULTS_FOLDER}/) gelmeli ya da oradaki bir veri dosyasına "
                                        "(data_file) bağlı olmalı; literatür notları bulgu kaynağı olamaz."))

    # Yerleşim sırası numara sırasıyla aynı olmalı (Tablo 2, Tablo 1'den önce basılamaz)
    for kind in ("fig", "tbl"):
        placed = [lbl for lbl, _, _ in sorted(((lbl, p, s) for lbl, (p, s) in seen_place.items()), key=lambda x: x[1])
                  if lbl.startswith(kind + ":")]
        seq = [nums[lbl] for lbl in placed]
        for a, b in zip(placed, placed[1:]):
            if nums[b] < nums[a]:
                out.append(XFinding("order", "error", b, seen_place[b][1],
                                    f"Sıra hatası: {kind} {nums[b]} ({b}), {kind} {nums[a]} ({a}) sonrasında yerleşmiş. "
                                    f"Yerleşim sırası ilk anılış sırasını izlemeli (şu an: {seq})."))
    return out


def _check_numbers(con: sqlite3.Connection, o: sqlite3.Row, strict: bool = False) -> list[XFinding]:
    """Tablo/şekil başlığı ve tablo içeriğindeki sayılar kaynağında (not veya veri dosyası) var mı?
    strict=True (bulgu bölümüne yerleşmiş nesne): tek haneli sayılar da kontrol edilir."""
    note_ids = json.loads(o["note_ids"] or "[]")
    text = o["caption"] + ("\n" + o["content"] if o["kind"] == "tbl" else "")
    nums = checks._significant_numbers(text, include_single=strict)
    if not nums:
        return []
    if not note_ids and not o["data_file"]:
        return [XFinding("unsourced_values", "error", o["label"], "-",
                         "Sayı içeriyor ama kaynağı yok: note_ids veya data_file ver.")]
    pool = ""
    if note_ids:
        qs = ",".join("?" * len(note_ids))
        for r in con.execute(f"SELECT n.claim, n.quote, n.source_id, n.page FROM notes n WHERE n.id IN ({qs})", note_ids):
            pool += f" {r['claim']} {r['quote']}"
            pg = con.execute("SELECT text FROM pages WHERE source_id=? AND page=?", (r["source_id"], r["page"])).fetchone()
            if pg:
                pool += " " + pg["text"]
    if o["data_file"] and Path(o["data_file"]).is_file():
        pool += " " + dataset_text(Path(o["data_file"]))
    available = checks.numbers_in(pool)
    missing = sorted({n for n in nums if not (checks.number_variants(n) & available)})
    if missing:
        return [XFinding("value_not_in_source", "error", o["label"], "-",
                         "Kaynağında bulunmayan değer(ler): " + ", ".join(missing[:15]))]
    return []


def dataset_text(path: Path) -> str:
    """Veri dosyasını hücre hücre boşlukla ayrılmış metne çevirir. CSV'de sayılar ayraca bitişik
    olduğundan ('A,57') düz metin olarak okunursa sayı tanıyıcı onları kaçırır. Ayraç otomatik
    algılanır: noktalı virgüllü Türkçe CSV'de '3,4' ondalık sayı olarak kalır."""
    import csv

    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() not in (".csv", ".tsv", ".txt"):
        return text
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
    return "\n".join(" | ".join(row) for row in csv.reader(text.splitlines(), dialect))


def summarize(found: list[XFinding]) -> dict:
    counts: dict[str, int] = {}
    for f in found:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    return {"counts": counts, "findings": [asdict(f) for f in found]}


# ───────────── Metne yerleştirme (önizleme ve Pandoc ortak) ─────────────

def render(con: sqlite3.Connection, text: str, nums: dict[str, int], L: dict, warnings: list[str],
           fig_path=None) -> str:
    """fig_path: şekil dosya yolunu çıktıya göre dönüştüren işlev (export: göreli kopya)."""
    objs = objects(con)
    fig_path = fig_path or (lambda p: Path(p).as_posix())

    def name(label: str) -> str:
        if label not in objs:
            warnings.append(f"Tanımsız nesne: {label}")
            return "[??]"
        k = objs[label]["kind"]
        return f"{L['eq']} ({nums[label]})" if k == "eq" else f"{L[k]} {nums[label]}"

    def place(m) -> str:
        label = m.group(1)
        o = objs.get(label)
        if o is None:
            warnings.append(f"Tanımsız nesne: {label}")
            return "[??]"
        n = nums[label]
        if o["kind"] == "fig":
            return f"![{L['fig']} {n}. {o['caption']}]({fig_path(o['content'])})"
        if o["kind"] == "tbl":
            return f"**{L['tbl']} {n}.** {o['caption']}\n\n{o['content'].strip()}\n"
        return f"$$ {o['content'].strip()} \\qquad ({n}) $$"

    text = PLACE_RE.sub(place, text)
    return XREF_RE.sub(lambda m: name(m.group(1)), text)
