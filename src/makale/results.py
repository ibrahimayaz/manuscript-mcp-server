"""Bulgu klasörü içe aktarma: kod + tablolar + şekiller.

SABİT KLASÖR: proje kökündeki bulgular/ (data/ klasörünün yanında; `makale init` oluşturur).
Kullanıcı gerçekte elde ettiği kodu ve analiz çıktılarını buraya koyar. Bulgu bölümleri YALNIZCA
bu klasörden beslenir ([D:bulgular/...]). Klasör değiştiğinde orkestratör, check ve MCP sunucusu
açılışında otomatik olarak yeniden içe aktarılır (sync_fixed).

    makale add-results                      → sabit klasörü hemen içe aktar
    makale add-results baska_klasor/        → data/datasets/baska_klasor/ altına alınır (bulgu kaynağı sayılmaz)

  tablolar (.csv .tsv .xlsx)   → veri kaynağı ([D:bulgular/tablo1.csv]); küçük olanlar doğrudan makale
                                  tablosu olur (sayılar dosyadan birebir: yazar yeniden yazmaz)
  şekiller (.png .jpg .pdf)    → makale şekli; aynı adlı CSV varsa ona bağlanır
  kod (.py .R .ipynb ...)      → ASLA ÇALIŞTIRILMAZ; Yöntem bölümü için okunur (test, yazılım, parametre).
                                  .ipynb: kod hücreleri ve çıktıları metne çevrilir
  metin (.txt .md .log ...)    → okunabilir kaynak (ör. çıktı günlüğü, paket sürümleri)

Başlıklar: klasör kökünde captions.csv (dosya;başlık) ya da <dosya>.caption.txt. Şekil başlığı
yoksa kontrol hata verir: yazar görseli göremediği için şekil başlığını kullanıcı yazar.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import unicodedata
from pathlib import Path

from .checks import RESULTS_FOLDER
from .db import get_meta, set_meta, tx

TABLE_EXT = {".csv", ".tsv"}
XLSX_EXT = {".xlsx", ".xlsm"}
FIG_EXT = {".png", ".jpg", ".jpeg", ".pdf"}
CODE_EXT = {".py", ".r", ".rmd", ".qmd", ".ipynb", ".m", ".do", ".sps", ".jl", ".sas", ".sql", ".sh", ".stan", ".ado"}
TEXT_EXT = {".txt", ".md", ".log", ".json", ".yaml", ".yml", ".lock", ".toml", ".cfg", ".ini", ".out"}
SKIP_DIRS = {".git", "__pycache__", ".ipynb_checkpoints", "node_modules", ".venv", "venv", "renv", ".Rproj.user"}
MAX_TEXT_BYTES = 5 * 1024 * 1024
TABLE_MAX_ROWS, TABLE_MAX_COLS = 30, 10
USER_ORIGIN = "user_results"
FIXED_ORIGIN = f"{USER_ORIGIN}:{RESULTS_FOLDER}"
README_NAME = "BENIOKU.txt"
FIXED_SUBDIRS = ("kod", "tablolar", "sekiller", "ciktilar")
README_TEXT = """BULGU KLASÖRÜ (sabit): makalenin bulguları YALNIZCA bu klasörden okunur.

Gerçekte elde ettiğiniz analiz kodunu ve sonuçlarını buraya koyun:
  kod/       .py .R .ipynb .do .sps ...  → ASLA çalıştırılmaz; Yöntem bölümü koddan yazılır
  tablolar/  .csv .tsv .xlsx             → sonuç tabloları (küçükler doğrudan makale tablosu olur)
  sekiller/  .png .jpg .pdf              → şekiller (aynı adlı .csv varsa şeklin verisi sayılır)
  ciktilar/  .txt .log .md ...           → çıktı günlükleri (test istatistikleri, paket sürümleri)
Alt klasör adları serbesttir; bunlar yalnızca öneridir.

Başlıklar: captions.csv (dosya;başlık), ör.  tablolar/t1.csv;Grup ortalamaları
ya da <dosya>.caption.txt. Şekil başlığını siz yazarsınız (yazar ajan görseli göremez).

Klasör değişince sistem otomatik yeniden içe aktarır (run, check, ajan oturumu açılışı).
Hemen içe aktarmak ve raporu görmek için:  makale add-results
Metindeki veri etiketi:  [D:bulgular/tablolar/t1.csv]
"""


# ───────────── Sabit bulgu klasörü ─────────────

def fixed_dir(con: sqlite3.Connection) -> Path:
    """Proje kökündeki bulgular/ klasörü: veritabanı data/ içindeyse onun yanında, değilse veritabanının
    klasöründe. MAKALE_RESULTS_DIR ortam değişkeniyle başka bir yer gösterilebilir."""
    env = os.environ.get("MAKALE_RESULTS_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return project_root(con) / RESULTS_FOLDER


def project_root(con: sqlite3.Connection) -> Path:
    """Kullanıcının dosyalarının (bulgular/, yazarlar.json, export/) kökü: veritabanı data/ içindeyse
    data/'nın üstü, değilse veritabanının klasörü."""
    db_dir = _datasets(con).parent.resolve()
    return db_dir.parent if db_dir.name.lower() == "data" else db_dir


def ensure_fixed_dir(con: sqlite3.Connection) -> Path:
    d = fixed_dir(con)
    for sub in FIXED_SUBDIRS:
        (d / sub).mkdir(parents=True, exist_ok=True)
    if not (d / README_NAME).exists():
        (d / README_NAME).write_text(README_TEXT, encoding="utf-8")
    if not (d / "captions.csv").exists():
        (d / "captions.csv").write_text("dosya;başlık\n", encoding="utf-8")
    return d


def _fingerprint(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(folder).parts):
            st = p.stat()
            h.update(f"{p.relative_to(folder).as_posix()}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:16]


def sync_fixed(con: sqlite3.Connection, force: bool = False) -> dict | None:
    """Sabit klasör değiştiyse (ya da force) yeniden içe aktar; değişmediyse None."""
    d = fixed_dir(con)
    if not d.is_dir():
        return None
    fp = _fingerprint(d)
    if not force and fp == get_meta(con, "results_fingerprint"):
        return None
    rep = import_folder(con, d, RESULTS_FOLDER)
    with tx(con):
        set_meta(con, "results_fingerprint", fp)
    return rep


def fixed_has_results(con: sqlite3.Connection) -> bool:
    """Sabit klasörde bulgu taşıyan (tablo, şekil ya da çıktı) en az bir dosya var mı?"""
    return con.execute("SELECT 1 FROM results_files WHERE folder=? AND kind IN ('table','figure','text') LIMIT 1",
                       (RESULTS_FOLDER,)).fetchone() is not None


def in_fixed(con: sqlite3.Connection, path: str | None) -> bool:
    """Dosya yolu içe aktarılmış sabit klasörün (data/datasets/bulgular) içinde mi?"""
    if not path:
        return False
    root = (_datasets(con) / RESULTS_FOLDER).resolve()
    return root in Path(path).resolve().parents


def slug(s: str) -> str:
    s = s.replace("ı", "i").replace("İ", "I")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_") or "x"


def _datasets(con: sqlite3.Connection) -> Path:
    row = con.execute("PRAGMA database_list").fetchone()
    return (Path(row["file"]).parent if row and row["file"] else Path("data")) / "datasets"


def resolve(con: sqlite3.Connection, name: str) -> Path | None:
    """[D:...] etiketindeki göreli yolu güvenle çöz (datasets klasörünün dışına çıkamaz)."""
    root = _datasets(con).resolve()
    p = (root / name).resolve()
    if root not in p.parents and p != root:
        return None
    return p if p.is_file() else None


def read_rows(path: Path) -> list[list[str]]:
    from .xref import dataset_text  # aynı ayraç algılama
    text = dataset_text(path)
    return [row.split(" | ") for row in text.splitlines() if row.strip()]


def csv_to_markdown(path: Path) -> tuple[str, int, int]:
    rows = read_rows(path)
    if not rows:
        return "", 0, 0
    width = max(len(r) for r in rows)
    rows = [[c.strip().replace("|", "\\|") for c in r] + [""] * (width - len(r)) for r in rows]
    md = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    md += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(md), len(rows) - 1, width


def _xlsx_to_csvs(src: Path, dest_dir: Path) -> list[Path]:
    from openpyxl import load_workbook

    wb = load_workbook(src, read_only=True, data_only=True)  # data_only: formüllerin hesaplanmış değeri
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
                # Ondalık: hesap artığı basamakları at (0.30000000000000004 → 0.3); ayırıcı kaynaktaki gibi kalır,
                # sayı eşleştirme virgül/nokta farkını zaten tolere eder.
                w.writerow(["" if v is None else (f"{v:.10g}" if isinstance(v, float) else str(v)) for v in row])
        out.append(dest)
    wb.close()
    return out


def _ipynb_to_text(src: Path, dest: Path) -> Path:
    nb = json.loads(src.read_text(encoding="utf-8", errors="replace"))
    parts = []
    for i, cell in enumerate(nb.get("cells", []), 1):
        srcs = "".join(cell.get("source", []))
        if cell.get("cell_type") == "code":
            parts.append(f"# [hücre {i}]\n{srcs}")
            for o in cell.get("outputs", []):
                txt = "".join(o.get("text", [])) or "".join((o.get("data") or {}).get("text/plain", []))
                if txt.strip():
                    parts.append(f"# [çıktı {i}]\n{txt}")
        elif cell.get("cell_type") == "markdown":
            parts.append(f"# [not {i}]\n{srcs}")
    dest.write_text("\n\n".join(parts), encoding="utf-8")
    return dest


def _captions(folder: Path) -> dict[str, str]:
    caps: dict[str, str] = {}
    cf = folder / "captions.csv"
    if cf.is_file():
        for row in read_rows(cf):
            if len(row) >= 2 and row[0].strip() and row[0].strip().lower() not in ("dosya", "file"):
                caps[row[0].strip().replace("\\", "/")] = row[1].strip()
    for p in folder.rglob("*.caption.txt"):
        caps[p.relative_to(folder).as_posix().removesuffix(".caption.txt")] = p.read_text(encoding="utf-8").strip()
    return caps


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def _label(con: sqlite3.Connection, kind: str, name: str, rel: str) -> str:
    base = f"{kind}:{slug(Path(rel).with_suffix('').as_posix())}"
    row = con.execute("SELECT data_file, content, origin FROM objects WHERE label=?", (base,)).fetchone()
    if row is None or row["origin"] == f"{USER_ORIGIN}:{name}":
        return base
    return f"{kind}:{slug(name)}_{slug(Path(rel).with_suffix('').as_posix())}"


def import_folder(con: sqlite3.Connection, folder: str | Path, name: str | None = None) -> dict:
    src_root = Path(folder).expanduser().resolve()
    if not src_root.is_dir():
        raise ValueError(f"Klasör yok: {src_root}")
    name = slug(name or src_root.name)
    fixed = fixed_dir(con)
    if name == RESULTS_FOLDER and not (fixed.is_dir() and os.path.samefile(src_root, fixed)):
        raise ValueError(f"'{RESULTS_FOLDER}' adı sabit bulgu klasörüne ayrılmıştır ({fixed_dir(con)}). "
                         f"Dosyaları oraya koyun ve 'makale add-results' çalıştırın, ya da --name ile başka ad verin.")
    dest_root = _datasets(con) / name
    if dest_root.exists():
        shutil.rmtree(dest_root)  # yeniden içe aktarma: güncel analiz çıktısı esas
    dest_root.mkdir(parents=True)
    caps = _captions(src_root)
    report = {"name": name, "tables": [], "data": [], "figures": [], "code": [], "text": [], "skipped": [],
              "missing_captions": []}
    files: list[tuple[str, Path, str]] = []  # (göreli yol, hedef, tür)

    for p in sorted(src_root.rglob("*")):
        if not p.is_file() or any(part in SKIP_DIRS for part in p.relative_to(src_root).parts):
            continue
        rel = p.relative_to(src_root).as_posix()
        ext = p.suffix.lower()
        if rel in ("captions.csv", README_NAME) or rel.endswith(".caption.txt"):
            continue
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if ext in XLSX_EXT:
            for csvp in _xlsx_to_csvs(p, dest.parent):
                files.append((csvp.relative_to(dest_root).as_posix(), csvp, "table"))
        elif ext in TABLE_EXT:
            shutil.copyfile(p, dest)
            files.append((rel, dest, "table"))
        elif ext in FIG_EXT:
            shutil.copyfile(p, dest)
            files.append((rel, dest, "figure"))
        elif ext == ".ipynb":
            out = _ipynb_to_text(p, dest.with_suffix(".ipynb.txt"))
            files.append((out.relative_to(dest_root).as_posix(), out, "code"))
        elif ext in CODE_EXT or ext in TEXT_EXT:
            if p.stat().st_size > MAX_TEXT_BYTES:
                report["skipped"].append(f"{rel} (çok büyük)")
                continue
            shutil.copyfile(p, dest)
            files.append((rel, dest, "code" if ext in CODE_EXT else "text"))
        else:
            report["skipped"].append(f"{rel} (desteklenmeyen tür)")

    # Aynı adlı birden çok biçim (ör. makale_stil.kaydet: grafik.png + grafik.pdf) TEK şekildir: makale
    # nesnesi raster biçimden (png > jpg > pdf) olur, diğerleri yüksek çözünürlüklü/vektör alternatif kalır.
    pref = {".png": 0, ".jpg": 1, ".jpeg": 1, ".pdf": 2}
    best: dict[str, str] = {}
    for r, _, k in files:
        if k == "figure":
            st = Path(r).with_suffix("").as_posix()
            if st not in best or pref[Path(r).suffix.lower()] < pref[Path(best[st]).suffix.lower()]:
                best[st] = r
    files = [(r, d, "figure_alt" if k == "figure" and best[Path(r).with_suffix("").as_posix()] != r else k)
             for r, d, k in files]
    stems = {Path(r).with_suffix("").as_posix(): r for r, _, k in files if k == "table"}
    fig_stems = {Path(r).with_suffix("").as_posix() for r, _, k in files if k == "figure"}
    with tx(con):
        con.execute("DELETE FROM results_files WHERE folder=?", (name,))
        for rel, dest, kind in files:
            label = None
            tag = f"{name}/{rel}"
            if kind == "table" and Path(rel).with_suffix("").as_posix() in fig_stems:
                report["data"].append(f"{tag} (şeklin verisi)")  # şeklin kaynağıdır, ayrı tablo değil
            elif kind == "table":
                md, nrows, ncols = csv_to_markdown(dest)
                if md and nrows <= TABLE_MAX_ROWS and ncols <= TABLE_MAX_COLS:
                    label = _label(con, "tbl", name, rel)
                    cap = caps.get(rel) or caps.get(Path(rel).with_suffix("").as_posix())
                    _upsert(con, label, "tbl", cap, md, str(dest), name)
                    report["tables"].append(f"{label} ← {tag}" + ("" if cap else " (başlık yok)"))
                    if not cap:
                        report["missing_captions"].append(label)
                else:
                    report["data"].append(f"{tag} ({nrows} satır × {ncols} sütun: ham veri, tablo yapılmadı)")
            elif kind == "figure":
                label = _label(con, "fig", name, rel)
                stem = Path(rel).with_suffix("").as_posix()
                cap = caps.get(rel) or caps.get(stem)
                data = str(dest_root / stems[stem]) if stem in stems else None
                _upsert(con, label, "fig", cap, str(dest), data, name)
                report["figures"].append(f"{label} ← {tag}" + (f" (veri: {stems[stem]})" if data else "")
                                         + ("" if cap else " (başlık yok)"))
                if not cap:
                    report["missing_captions"].append(label)
            elif kind == "figure_alt":
                report["data"].append(f"{tag} (şeklin alternatif biçimi: yüksek çözünürlük/vektör)")
            else:
                report[kind].append(tag)
            con.execute("INSERT INTO results_files(path, folder, kind, size, sha, label) VALUES(?,?,?,?,?,?)",
                        (tag, name, kind, dest.stat().st_size, _sha(dest), label))
    return report


def _upsert(con, label: str, kind: str, caption: str | None, content: str, data_file: str | None, name: str):
    row = con.execute("SELECT caption FROM objects WHERE label=?", (label,)).fetchone()
    if row is None:
        con.execute("INSERT INTO objects(label, kind, caption, content, note_ids, data_file, created_by, origin) "
                    "VALUES(?,?,?,?, '[]', ?, 'user', ?)",
                    (label, kind, caption or "", content, data_file, f"{USER_ORIGIN}:{name}"))
    else:  # yeniden içe aktarma: içerik güncellenir; klasörde başlık yoksa eski başlık korunur
        con.execute("UPDATE objects SET content=?, data_file=?, caption=COALESCE(NULLIF(?, ''), caption), origin=? "
                    "WHERE label=?", (content, data_file, caption or "", f"{USER_ORIGIN}:{name}", label))


def format_report(r: dict) -> str:
    lines = [f"Bulgu klasörü '{r['name']}' içe aktarıldı (kod ÇALIŞTIRILMADI). Veri etiketi: [D:{r['name']}/<dosya>]"]
    for key, title in (("tables", "Makale tablosu"), ("figures", "Makale şekli"), ("data", "Ham veri (yalnızca kaynak)"),
                       ("code", "Kod (Yöntem için okunur)"), ("text", "Metin/çıktı"), ("skipped", "Atlandı")):
        if r[key]:
            lines.append(f"{title} ({len(r[key])}):")
            lines += [f"  {x}" for x in r[key]]
    if r["missing_captions"]:
        lines.append("BAŞLIK GEREKLİ: " + ", ".join(r["missing_captions"])
                     + "  → captions.csv ekleyip yeniden içe aktarın ya da: makale caption <etiket> \"...\"")
    return "\n".join(lines)
