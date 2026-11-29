"""Uygulama klasörü ve kayıtlı koşular: YAPAY ZEKÂ MÜHENDİSİ rolünün altyapısı.

    uygulama/            araştırmanın uygulama kodu (model, eğitim, simülasyon, analiz). Proje kökünde,
                         bulgular/ klasörünün yanında; MAKALE_APP_DIR ile değiştirilebilir.
      GOREV.md           ne yapılacak (kullanıcı ya da planlayıcı yazar; mühendis okur)
      makale_stil.py     dergi kalitesinde şekil/tablo kaydı (deterministik matplotlib, vektör PDF + 600 dpi PNG)
      requirements.txt   bağımlılıklar (install_requirements → uygulama/.venv)
      veri/              girdi verisi (içe aktarılmaz)
      .kosular/<K-id>/   koşu günlükleri ve ham çıktılar (içe aktarılmaz)

KOD AYRI, BULGU AYRI: kod uygulama/ içinde kalır; makale yalnızca kayıtlı bir koşunun ÜRETTİĞİ dosyaları
bulgular/ klasörüne alır. Koşu: run_script → betik $MAKALE_OUT altına yazar → koşu başarılıysa çıktılar
bulgular/{tablolar,sekiller,ciktilar}/ altına kopyalanır, günlük bulgular/ciktilar/kosular/<K-id>.log olur ve
runs tablosuna kod parmak izi, komut, süre ve üretilen dosyalarla kaydedilir. Ajan bulgular/ klasörüne
doğrudan yazamaz (orkestratör ajanı uygulama/ içinde çalıştırır), böylece sayılar elle yazılamaz.

Uygulama kodu Yöntem bölümü için de içe aktarılır (yalnızca kod ve metin dosyaları, [D:uygulama/train.py]);
ama bulgu bölümünü besleyemez (bulgu kaynağı yalnızca bulgular/).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .db import get_meta, next_id, set_meta, tx

APP_FOLDER = "uygulama"
RUNS_DIR = ".kosular"
OUT_SUBDIRS = ("tablolar", "sekiller", "ciktilar")
RUN_LOG_SUBDIR = "ciktilar/kosular"
APP_SKIP_DIRS = {RUNS_DIR, ".venv", "venv", "veri", "data", "cikti_yerel", "checkpoints", "wandb", "mlruns",
                 "lightning_logs", "outputs", ".git", "__pycache__", ".ipynb_checkpoints", "node_modules"}
INTERPRETERS = {".py": "python", ".r": "Rscript", ".jl": "julia"}
DEFAULT_TIMEOUT = int(os.environ.get("MAKALE_RUN_TIMEOUT", "1800"))   # sn; MCP aracından tek koşu
MAX_TIMEOUT = int(os.environ.get("MAKALE_RUN_MAX_TIMEOUT", "7200"))
MAX_OUTPUT_BYTES = 50 * 1024 * 1024
# yayıncı şablonu (submission.PUBLISHERS) → makale_stil dergi ön ayarı
STYLE_PRESETS = {"elsevier": "elsevier", "springer": "springer", "nature": "nature", "scientific-reports": "nature",
                 "mdpi": "mdpi", "sage": "springer", "ieee": "ieee", "wiley": "wiley", "tandf": "tandf",
                 "frontiers": "frontiers", "acm": "acm"}

GOREV_TEXT = """# Uygulama görevi

Bu dosyayı siz (ya da planlayıcı) doldurun; yapay zekâ mühendisi (`makale run experiment --go`) okur.

## Amaç
<!-- Uygulama neyi yapacak? Ör. "X veri setinde Y modelini eğit, Z ile karşılaştır" -->

## Veri
<!-- veri/ klasöründeki dosyalar, kaynakları, ön işleme -->

## Deneyler / analizler
<!-- Hangi deneyler, hangi metrikler, kaç tohum, hangi istatistiksel test -->

## İstenen tablolar ve şekiller
<!-- Ör. "Tablo: modellerin doğruluk/F1 karşılaştırması (ortalama ± SS, 5 tohum)" -->

## Kısıtlar
<!-- Donanım (GPU/CPU), süre, kullanılacak kütüphaneler -->
"""

README_TEXT = """UYGULAMA KLASÖRÜ: araştırmanın kodu burada, bulgular ../bulgular/ klasöründe.

Çalıştırma (koşu kaydı + çıktıların bulgulara aktarılması):
  makale app run egit.py --args "--epochs 50" --purpose "ana deney"
  makale run experiment --go       → yapay zekâ mühendisi ajanı (GOREV.md + açık deney istekleri)

Betik çıktılarını YALNIZCA $MAKALE_OUT altına yazar (makale_stil.kaydet / tablo_kaydet / cikti_yaz):
  $MAKALE_OUT/tablolar/*.csv   $MAKALE_OUT/sekiller/*.png|pdf (+ aynı adlı .csv)   $MAKALE_OUT/ciktilar/*.txt
Koşu başarılı biterse bunlar bulgular/ altına kopyalanır; başarısız koşunun çıktısı aktarılmaz.
Uzun eğitimleri kendiniz `makale app run` ile çalıştırın (zaman aşımı: --timeout sn).
"""


# ───────────── Klasör ─────────────

def app_dir(con: sqlite3.Connection) -> Path:
    env = os.environ.get("MAKALE_APP_DIR")
    if env:
        return Path(env).expanduser().resolve()
    from .results import project_root
    return project_root(con) / APP_FOLDER


def ensure_app_dir(con: sqlite3.Connection) -> Path:
    d = app_dir(con)
    (d / "veri").mkdir(parents=True, exist_ok=True)
    tpl = Path(__file__).parent / "app_template" / "makale_stil.py"
    if not (d / "makale_stil.py").exists():
        shutil.copyfile(tpl, d / "makale_stil.py")
    from .deney import DESIGN_FILE, DESIGN_TEXT
    for name, text in (("GOREV.md", GOREV_TEXT), ("BENIOKU.txt", README_TEXT), (DESIGN_FILE, DESIGN_TEXT),
                       ("requirements.txt", "numpy\nmatplotlib\npandas\nscipy\n")):
        if not (d / name).exists():
            (d / name).write_text(text, encoding="utf-8")
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text(f"{RUNS_DIR}/\n.venv/\ncikti_yerel/\n__pycache__/\n", encoding="utf-8")
    return d


def _skip(rel: Path) -> bool:
    return any(part in APP_SKIP_DIRS or (part.startswith(".") and part not in (".", "..")) for part in rel.parts[:-1])


def _code_files(d: Path) -> list[Path]:
    from .results import CODE_EXT, TEXT_EXT
    out = []
    for p in sorted(d.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(d)
        if _skip(rel) or p.name.startswith("."):
            continue
        ext = p.suffix.lower()
        if (ext in CODE_EXT or ext == ".ipynb" or ext in TEXT_EXT) and p.stat().st_size <= 2 * 1024 * 1024:
            out.append(p)
    return out


SHA_TEXT_EXT = {".json", ".yaml", ".yml", ".toml", ".cfg", ".ini"}  # yapılandırma koşuyu etkiler; .md/.txt etkilemez


def code_sha(con: sqlite3.Connection) -> str:
    """Uygulama kodunun (kod + yapılandırma + requirements.txt) içerik parmak izi. Belgeler (GOREV.md, TASARIM.md)
    dahil değildir: tasarım notunu düzeltmek duman testini ve pilotu geçersiz kılmaz."""
    from .results import CODE_EXT
    d = app_dir(con)
    h = hashlib.sha256()
    if d.is_dir():
        for p in _code_files(d):
            ext = p.suffix.lower()
            if not (ext in CODE_EXT or ext == ".ipynb" or ext in SHA_TEXT_EXT or p.name == "requirements.txt"):
                continue
            h.update(p.relative_to(d).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def sync_app(con: sqlite3.Connection, force: bool = False) -> int | None:
    """Uygulama kodunu Yöntem bölümü için okunabilir kaynak olarak data/datasets/uygulama/ altına al.
    Yalnızca kod ve metin dosyaları; tablo/şekil olarak içe aktarılmaz (bulgu kaynağı değildir)."""
    from .results import _datasets, _ipynb_to_text, _sha
    d = app_dir(con)
    if not d.is_dir():
        return None
    files = _code_files(d)
    fp = hashlib.sha256("".join(f"{p.relative_to(d).as_posix()}|{p.stat().st_size}|{p.stat().st_mtime_ns}\n"
                                for p in files).encode()).hexdigest()[:16]
    if not force and fp == get_meta(con, "app_fingerprint"):
        return None
    dest_root = _datasets(con) / APP_FOLDER
    if dest_root.exists():
        shutil.rmtree(dest_root)
    rows = []
    for p in files:
        rel = p.relative_to(d).as_posix()
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() == ".ipynb":
            dest = _ipynb_to_text(p, dest.with_suffix(".ipynb.txt"))
            rel = dest.relative_to(dest_root).as_posix()
        else:
            shutil.copyfile(p, dest)
        from .results import TEXT_EXT
        kind = "text" if p.suffix.lower() in TEXT_EXT else "code"
        rows.append((f"{APP_FOLDER}/{rel}", APP_FOLDER, kind, dest.stat().st_size, _sha(dest), None))
    with tx(con):
        con.execute("DELETE FROM results_files WHERE folder=?", (APP_FOLDER,))
        con.executemany("INSERT INTO results_files(path, folder, kind, size, sha, label) VALUES(?,?,?,?,?,?)", rows)
        set_meta(con, "app_fingerprint", fp)
    return len(rows)


# ───────────── Koşu ─────────────

def app_python(con: sqlite3.Connection) -> str:
    """uygulama/.venv varsa onun python'u, yoksa makale'yi çalıştıran python."""
    d = app_dir(con)
    for cand in (d / ".venv" / "Scripts" / "python.exe", d / ".venv" / "bin" / "python"):
        if cand.is_file():
            return str(cand)
    return sys.executable


def _script_path(con: sqlite3.Connection, script: str) -> Path:
    d = app_dir(con).resolve()
    p = (d / script).resolve()
    if d not in p.parents:
        raise ValueError(f"Betik uygulama klasörünün içinde olmalı ({d}): {script}")
    if not p.is_file():
        raise ValueError(f"Betik yok: {script} (uygulama/ içine göreli yol verin)")
    if _skip(p.relative_to(d)):
        raise ValueError(f"Bu klasördeki betik çalıştırılamaz: {script}")
    if p.suffix.lower() not in INTERPRETERS:
        raise ValueError(f"Desteklenen betik türleri: {', '.join(INTERPRETERS)} (kabuk komutu çalıştırılmaz)")
    return p


def _interpreter(con: sqlite3.Connection, ext: str) -> str:
    if ext == ".py":
        return app_python(con)
    exe = shutil.which(INTERPRETERS[ext])
    if not exe:
        raise ValueError(f"{INTERPRETERS[ext]} bulunamadı (PATH).")
    return exe


def _publish(con: sqlite3.Connection, out_dir: Path, run_id: str) -> list[str]:
    """Koşunun $MAKALE_OUT çıktısını bulgular/ altına kopyala. Yalnızca tanınan alt klasörler aktarılır."""
    from .results import ensure_fixed_dir
    dest_root = ensure_fixed_dir(con)
    published = []
    total = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file())
    if total > MAX_OUTPUT_BYTES:
        raise ValueError(f"Çıktı çok büyük ({total // 1024 // 1024} MB): model ağırlıkları, ham veri gibi dosyaları "
                         "$MAKALE_OUT dışına yazın; bulgulara yalnızca tablo, şekil ve özet çıktı girer.")
    for sub in OUT_SUBDIRS:
        for p in sorted((out_dir / sub).rglob("*")) if (out_dir / sub).is_dir() else []:
            if not p.is_file():
                continue
            rel = f"{sub}/{p.relative_to(out_dir / sub).as_posix()}"
            dest = dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dest)
            published.append(rel)
    return published


def _env_info(con: sqlite3.Connection, py: str) -> str:
    """Paket sürümleri (Yöntem bölümü için): bulgular/ciktilar/ortam.txt."""
    try:
        r = subprocess.run([py, "-m", "pip", "freeze"], capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
        pkgs = r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pkgs = "(pip freeze alınamadı)"
    try:
        ver = subprocess.run([py, "-c", "import sys, platform; print(sys.version.split()[0], platform.platform())"],
                             capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        ver = "?"
    return f"Python {ver}\n\n{pkgs}\n"


MODES = ("smoke", "pilot", "main")
MODE_NAMES = {"smoke": "duman testi", "pilot": "pilot koşu", "main": "ana koşu"}
SMOKE_MAX_TIMEOUT = 900


def gate_problems(con: sqlite3.Connection, mode: str) -> list[str]:
    """Koşu sırası: tasarım → tasarım hakemi → duman → pilot → (kod hakemi döngüsü) → ana. Aynı kodla önceki adım
    başarılı olmalı."""
    from . import deney
    sha = code_sha(con)
    if mode == "smoke":
        probs = deney.design_problems(con)
        out = [f"tasarım belgesi eksik ({deney.DESIGN_FILE}): " + "; ".join(probs)] if probs else []
        if deney.phase(con) in ("design", "design_review"):  # kod, tasarım hakemden geçmeden çalıştırılmaz
            out.append(f"tasarım hakem incelemesi bitmedi (aşama: {deney.phase(con)}); kodlama ondan sonra")
        return out
    if mode == "pilot":
        if deney._last_run(con, "smoke", sha):
            return []
        return ["bu kodla başarılı duman testi yok (kod değiştiyse önce mode='smoke')"]
    probs = []
    if not deney.pilot_ok_current(con):
        probs.append("bu kodla başarılı duman testi + pilot yok (kod değiştiyse önce smoke, sonra pilot)")
    ph = deney.phase(con)
    if ph not in ("main", "done"):
        probs.append(f"hakem döngüsü bitmedi (aşama: {ph}); ana eğitim hakem onayından ya da "
                     f"{deney.MAX_CYCLES}. turun düzeltmelerinden sonra yapılır")
    return probs


def run_script(con: sqlite3.Connection, script: str, args: list[str] | None = None, purpose: str = "",
               timeout: int | None = None, task_id: int | None = None, by_role: str = "user",
               mode: str = "smoke", force: bool = False) -> dict:
    """Uygulama betiğini kayıtlı koşu olarak çalıştır. mode: smoke | pilot | main. Yalnızca başarılı ANA koşunun
    çıktıları bulgular/ altına aktarılır; duman testi ve pilot hakem incelemesi içindir."""
    if mode not in MODES:
        raise ValueError(f"mode şunlardan biri olmalı: {', '.join(MODES)}")
    p = _script_path(con, script)
    if not force:
        probs = gate_problems(con, mode)
        if probs:
            raise ValueError(f"{MODE_NAMES[mode]} şimdi çalıştırılamaz: " + "; ".join(probs))
    args = [str(a) for a in (args or [])]
    cap = SMOKE_MAX_TIMEOUT if mode == "smoke" else MAX_TIMEOUT
    timeout = max(10, min(int(timeout or (300 if mode == "smoke" else DEFAULT_TIMEOUT)), cap))
    d = app_dir(con).resolve()
    rel_script = p.relative_to(d).as_posix()
    with tx(con):
        run_id = next_id(con, "runs", "K-", 4)
        con.execute("INSERT INTO runs(id, script, args, purpose, task_id, by_role, code_sha, status, mode) "
                    "VALUES(?,?,?,?,?,?,?, 'running', ?)",
                    (run_id, rel_script, json.dumps(args, ensure_ascii=False), purpose, task_id, by_role,
                     code_sha(con), mode))
    run_dir = d / RUNS_DIR / run_id
    out_dir = run_dir / "cikti"
    for sub in OUT_SUBDIRS:
        (out_dir / sub).mkdir(parents=True, exist_ok=True)
    interp = _interpreter(con, p.suffix.lower())
    env = dict(os.environ, MAKALE_OUT=str(out_dir), MAKALE_RUN_ID=run_id, MAKALE_MODE=mode, MPLBACKEND="Agg",
               PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    pub = get_meta(con, "submit_publisher")
    if pub in STYLE_PRESETS:  # hedef yayıncı seçildiyse şekil genişliği ona göre
        env.setdefault("MAKALE_DERGI", STYLE_PRESETS[pub])
    env.pop("MAKALE_DB", None)  # uygulama kodu makalenin veritabanına dokunmaz
    log_path = run_dir / "kosu.log"
    t0 = time.time()
    status, code = "ok", None
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        try:
            proc = subprocess.run([interp, str(p), *args], cwd=d, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  timeout=timeout)
            code = proc.returncode
            status = "ok" if code == 0 else "failed"
        except subprocess.TimeoutExpired:
            status = "timeout"
            log.write(f"\n[makale] ZAMAN AŞIMI: {timeout} sn. Uzun eğitimi 'makale app run {rel_script} "
                      f"--timeout N' ile kendiniz çalıştırın.\n")
    secs = round(time.time() - t0, 1)
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    published: list[str] = []
    if status == "ok" and mode == "main":
        try:
            published = _publish(con, out_dir, run_id)
        except ValueError as e:
            status = "failed"
            log_text += f"\n[makale] ÇIKTI AKTARILMADI: {e}\n"
            log_path.write_text(log_text, encoding="utf-8")
    if status == "ok" and mode == "main":
        from .results import ensure_fixed_dir
        b = ensure_fixed_dir(con)
        header = (f"# Koşu {run_id}\n# betik: {rel_script} {' '.join(args)}\n# amaç: {purpose or '-'}\n"
                  f"# kod parmak izi: {code_sha(con)}\n# süre: {secs} sn, çıkış kodu: {code}\n"
                  f"# üretilen: {', '.join(published) or '-'}\n\n")
        dest = b / RUN_LOG_SUBDIR / f"{run_id}.log"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(header + log_text[-200_000:], encoding="utf-8")
        published.append(f"{RUN_LOG_SUBDIR}/{run_id}.log")
        envf = b / "ciktilar" / "ortam.txt"
        if not envf.exists() or get_meta(con, "app_env_python") != _interpreter(con, ".py"):
            envf.write_text(_env_info(con, _interpreter(con, ".py")), encoding="utf-8")
            with tx(con):
                set_meta(con, "app_env_python", _interpreter(con, ".py"))
    with tx(con):
        con.execute("UPDATE runs SET status=?, exit=?, seconds=?, outputs=?, log=? WHERE id=?",
                    (status, code, secs, json.dumps(published, ensure_ascii=False), str(log_path), run_id))
    if status == "ok" and mode == "main":
        from .results import sync_fixed
        sync_fixed(con)
    if status == "ok":
        from . import deney
        deney.advance(con)
    return {"id": run_id, "mode": mode, "status": status, "exit": code, "seconds": secs, "outputs": published,
            "log_tail": log_text[-3000:], "run_dir": str(run_dir)}


def format_run(r: dict, con: sqlite3.Connection | None = None) -> str:
    mode = r.get("mode", "main")
    head = f"Koşu {r['id']} ({MODE_NAMES[mode]}): {r['status']} (çıkış {r['exit']}, {r['seconds']} sn)"
    if r["status"] == "ok" and mode != "main":
        out = Path(r["run_dir"]) / "cikti"
        files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) if out.is_dir() else []
        head += (f"\n{MODE_NAMES[mode]} çıktıları bulgulara AKTARILMAZ (yalnızca ana koşu bulgu üretir): "
                 + (", ".join(files) or "(çıktı yok)"))
        figs = [f for f in files if f.endswith(".png")]
        if figs:
            head += "\nŞekilleri gözle kontrol et (Read): " + ", ".join(f"{RUNS_DIR}/{r['id']}/cikti/{f}" for f in figs)
        if con is not None:
            from . import deney
            head += f"\nDeney hattı: {deney.phase(con)} → {deney.next_step(con)}"
    elif r["status"] == "ok":
        outs = [o for o in r["outputs"] if not o.startswith(RUN_LOG_SUBDIR)]
        head += ("\nBulgulara aktarılan: " + (", ".join(outs) if outs else
                 "(tablo/şekil yok: betik $MAKALE_OUT altına yazmadı)"))
        head += f"\nGünlük: bulgular/{RUN_LOG_SUBDIR}/{r['id']}.log"
        figs = [o for o in outs if o.startswith("sekiller/") and o.endswith(".png")]
        if figs:
            head += (f"\nŞekilleri görsel olarak kontrol et (Read): " +
                     ", ".join(f"{RUNS_DIR}/{r['id']}/cikti/{o}" for o in figs))
    else:
        head += "\nÇıktılar bulgulara AKTARILMADI. Günlüğün sonu:"
    return head + "\n---\n" + r["log_tail"][-1500:]


def list_runs(con: sqlite3.Connection, n: int = 20) -> str:
    rows = con.execute("SELECT * FROM runs ORDER BY started DESC, id DESC LIMIT ?", (n,)).fetchall()
    if not rows:
        return "(koşu yok)"
    out = []
    for r in rows:
        outs = [o for o in json.loads(r["outputs"]) if not o.startswith(RUN_LOG_SUBDIR)]
        out.append(f"{r['id']} | {r['mode']} | {r['status']} | {r['script']} {' '.join(json.loads(r['args']))} | "
                   f"amaç: {r['purpose'] or '-'} | kod {r['code_sha']} | {r['seconds']} sn | {r['started']}"
                   + (f" | → {', '.join(outs)}" if outs else ""))
    return "\n".join(out)


def install_requirements(con: sqlite3.Connection, timeout: int = 1800) -> str:
    """uygulama/.venv oluştur (yoksa) ve requirements.txt'yi kur."""
    d = app_dir(con)
    req = d / "requirements.txt"
    if not req.is_file():
        raise ValueError("uygulama/requirements.txt yok.")
    venv = d / ".venv"
    log = []
    if not venv.is_dir():
        r = subprocess.run([sys.executable, "-m", "venv", str(venv)], capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise ValueError(f"Sanal ortam kurulamadı: {r.stderr[-500:]}")
        log.append("uygulama/.venv oluşturuldu")
    py = app_python(con)
    try:
        r = subprocess.run([py, "-m", "pip", "install", "-r", str(req)], capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace", cwd=d)
    except subprocess.TimeoutExpired:
        return "\n".join(log + [f"ZAMAN AŞIMI ({timeout} sn): kurulumu kendiniz yapın: {py} -m pip install -r {req}"])
    with tx(con):
        set_meta(con, "app_env_python", "")  # ortam.txt bir sonraki koşuda yenilensin
    tail = (r.stdout + r.stderr).strip().splitlines()[-15:]
    return "\n".join(log + [f"pip install: {'tamam' if r.returncode == 0 else 'HATA'}"] + tail)


def set_caption(con: sqlite3.Connection, file: str, caption: str) -> str:
    """bulgular/captions.csv içine (dosya;başlık) satırı yaz ya da güncelle."""
    from .results import ensure_fixed_dir, read_rows
    b = ensure_fixed_dir(con)
    rel = file.replace("\\", "/").removeprefix("bulgular/")
    if not (b / rel).is_file():
        raise ValueError(f"bulgular/ içinde dosya yok: {rel}")
    caption = " ".join(caption.split())
    if not caption or ";" in caption:
        raise ValueError("Başlık boş olamaz ve ';' içeremez.")
    cf = b / "captions.csv"
    rows = [r for r in read_rows(cf) if r and r[0].strip().lower() not in ("dosya", "file")] if cf.is_file() else []
    rows = [r for r in rows if r[0].strip() != rel] + [[rel, caption]]
    cf.write_text("dosya;başlık\n" + "".join(f"{r[0].strip()};{r[1].strip() if len(r) > 1 else ''}\n" for r in rows),
                  encoding="utf-8")
    from .results import sync_fixed
    sync_fixed(con, force=True)
    return "ok"


def status(con: sqlite3.Connection) -> str:
    d = app_dir(con)
    if not d.is_dir():
        return f"Uygulama klasörü yok: {d} (makale app init)"
    files = _code_files(d)
    ok = con.execute("SELECT COUNT(*) AS n FROM runs WHERE status='ok'").fetchone()["n"]
    last = con.execute("SELECT id, status, script FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    tasks = con.execute("SELECT id, payload FROM tasks WHERE role='engineer' AND status IN ('open','claimed') "
                        "ORDER BY id").fetchall()
    gorev = (d / "GOREV.md").read_text(encoding="utf-8", errors="replace") if (d / "GOREV.md").is_file() else ""
    lines = [f"Uygulama klasörü: {d}", f"Python: {app_python(con)}", f"Kod parmak izi: {code_sha(con)}",
             f"Kod/metin dosyaları ({len(files)}): " + ", ".join(p.relative_to(d).as_posix() for p in files[:40]),
             f"Başarılı koşu: {ok}" + (f"; son: {last['id']} {last['status']} {last['script']}" if last else ""),
             "Açık deney istekleri: " + ("; ".join(f"#{t['id']} {t['payload'][:150]}" for t in tasks) or "yok")]
    from . import deney
    lines.append(deney.status_text(con))
    if gorev.strip():
        lines.append("--- GOREV.md ---\n" + gorev[:3000])
    return "\n".join(lines)


def has_ok_run(con: sqlite3.Connection) -> bool:
    return con.execute("SELECT 1 FROM runs WHERE status='ok' LIMIT 1").fetchone() is not None


# ───────────── İsteğe bağlı: üretken yöntem diyagramı (PaperBanana) ─────────────
# YALNIZCA kavramsal/yöntem diyagramı içindir; veri grafiği ASLA üretken modelle çizilmez (sayı uydurma riski).
# Yöntem metni dış servise (OpenAI/Gemini) gönderildiği için kullanıcı açıkça açmalıdır:
#   MAKALE_DIAGRAM_BACKEND=paperbanana  (+ paperbanana kurulu ve API anahtarı tanımlı)

def diagram_backend() -> str | None:
    if os.environ.get("MAKALE_DIAGRAM_BACKEND", "").lower() != "paperbanana":
        return None
    return shutil.which("paperbanana")


def draw_diagram(con: sqlite3.Connection, description_file: str, caption: str, name: str,
                 task_id: int | None = None, by_role: str = "user") -> str:
    exe = diagram_backend()
    if not exe:
        return ("Üretken diyagram arka ucu kapalı (kullanıcı MAKALE_DIAGRAM_BACKEND=paperbanana ayarlamadı ya da "
                "paperbanana kurulu değil). Yöntem/mimari diyagramını kodla çiz: matplotlib (makale_stil) ya da "
                "graphviz ile bir betik yaz ve run_script ile çalıştır.")
    src = _script_path_any(con, description_file)
    from .results import ensure_fixed_dir, slug
    name = slug(name)
    d = app_dir(con).resolve()
    with tx(con):
        run_id = next_id(con, "runs", "K-", 4)
        con.execute("INSERT INTO runs(id, script, args, purpose, task_id, by_role, code_sha, status) "
                    "VALUES(?, 'paperbanana', ?, ?, ?, ?, ?, 'running')",
                    (run_id, json.dumps([src.relative_to(d).as_posix(), caption], ensure_ascii=False),
                     f"yöntem diyagramı: {name}", task_id, by_role, code_sha(con)))
    out_dir = d / RUNS_DIR / run_id / "cikti" / "sekiller"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{name}.png"
    t0 = time.time()
    try:
        r = subprocess.run([exe, "generate", "--input", str(src), "--caption", caption, "--output", str(out),
                            "--format", "png"], capture_output=True, text=True, timeout=1800, cwd=d,
                           encoding="utf-8", errors="replace")
        status = "ok" if r.returncode == 0 and out.is_file() else "failed"
        log, code = (r.stdout + r.stderr)[-3000:], r.returncode
    except subprocess.TimeoutExpired:
        status, log, code = "timeout", "zaman aşımı", None
    outputs = []
    if status == "ok":
        dest = ensure_fixed_dir(con) / "sekiller" / out.name
        shutil.copyfile(out, dest)
        outputs = [f"sekiller/{out.name}"]
    with tx(con):
        con.execute("UPDATE runs SET status=?, exit=?, seconds=?, outputs=?, log=? WHERE id=?",
                    (status, code, round(time.time() - t0, 1), json.dumps(outputs), log[-2000:], run_id))
    if status != "ok":
        return f"Koşu {run_id}: {status}\n{log[-1500:]}"
    from .results import sync_fixed
    sync_fixed(con)
    return (f"Koşu {run_id}: diyagram bulgular/{outputs[0]} olarak eklendi. Görseli Read ile kontrol et "
            f"({RUNS_DIR}/{run_id}/cikti/sekiller/{out.name}); hatalı kutu/ok varsa açıklamayı düzeltip yeniden üret. "
            "Başlığı set_result_caption ile ver.")


def _script_path_any(con: sqlite3.Connection, rel: str) -> Path:
    d = app_dir(con).resolve()
    p = (d / rel).resolve()
    if d not in p.parents or not p.is_file():
        raise ValueError(f"Dosya uygulama klasöründe yok: {rel}")
    return p
