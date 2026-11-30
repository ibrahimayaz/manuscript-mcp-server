"""Deney hattı: tasarım → TASARIM HAKEMİ → kod → duman testi → pilot → HAKEM (kod + pilot + yeterlilik) → düzeltme
→ duman → pilot → (en fazla 2 kod hakemi turu) → ana eğitim. Bulgu yalnızca ana koşudan gelir.

Aşama (meta 'exp_phase') veritabanının durumundan ilerletilir (advance); orkestratör her aşamada bir iş planlar:

    design         mühendis: yalnızca TASARIM.md (literatürdeki boşluk → yöntem, [N-xxxx] ile); kod yok
    design_review  hakem 1 ║ hakem 2: kodlamadan ÖNCE yalnızca tasarımı inceler (tek tur, maddeler tur 0)
    build   mühendis: tasarım maddelerini yanıtlar (fixed/declined), kod, duman testi, pilot
    review  hakem 1 (kod/yöntem/geçerlilik) ║ hakem 2 (katkı/literatür/bulguların yeterliliği): pilotu ve kodu inceler
    fix     mühendis: her hakem maddesini düzeltir ya da gerekçeyle reddeder; değişen kodla duman + pilot
            → hakemlerden biri 'duzeltme_gerekli' dediyse ve tur < 2 ise review (tur+1); değilse main
    main    mühendis: ana eğitim (yalnızca bu koşunun çıktısı bulgular/ klasörüne girer)
    done    hat tamam; sonraki deney istekleri (request_experiment) yine duman → pilot → ana sırasıyla yapılır

Kapılar (uygulama.run_script): duman testi tasarım belgesi ve tasarım hakemliği olmadan, pilot aynı kodla başarılı
duman testi olmadan, ana koşu aynı kodla başarılı pilot olmadan ve hakem döngüsü bitmeden çalışmaz.
Tasarım hakemliğinden önce açılmış bir hat (exp_phase='build' ile başlamış eski projeler) tasarım turu olmadan sürer.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import sqlite3
from pathlib import Path

from .db import get_meta, next_id, set_meta, tx

MAX_CYCLES = 2
DESIGN_CYCLE = 0  # tasarım incelemesinin maddeleri ve raporları bu tur numarasıyla saklanır
VERDICTS = ("ana_egitime_gec", "duzeltme_gerekli")
DESIGN_VERDICTS = ("kodlamaya_gec", "duzeltme_gerekli")
ISSUE_KINDS = ("kod", "yontem", "veri", "istatistik", "tekrarlanabilirlik", "yeterlilik")
CODE_REVIEW_PREFIX = {"reviewer1": "KR1-", "reviewer2": "KR2-"}
MIN_DECLINE_WORDS = 20
DESIGN_FILE = "TASARIM.md"
DESIGN_SECTIONS = (
    "Literatürdeki boşluk",
    "Önerilen yöntem ve gerekçe",
    "Karşılaştırma yöntemleri (baseline)",
    "Veri ve ön işleme",
    "Değerlendirme: metrikler ve istatistiksel test",
    "Planlanan tablolar ve şekiller",
    "Koşu yapılandırmaları (duman / pilot / ana)",
)
DESIGN_TEXT = "# Yöntem tasarımı\n\nBu belgeyi yapay zekâ mühendisi doldurur; hakemler kodla birlikte inceler.\n\n" + "".join(
    f"## {s}\n<!-- {h} -->\n\n" for s, h in zip(DESIGN_SECTIONS, (
        "Literatür notlarına dayanarak ([N-xxxx]) mevcut yöntemlerin eksiği; bu çalışma neyi kapatıyor",
        "Seçilen yöntem ve bu boşluğa neden uygun olduğu; alternatifler neden seçilmedi",
        "Karşılaştırılacak yöntemler ve neden bunlar (literatürdeki güncel/güçlü temeller)",
        "Veri seti, bölme (eğitim/doğrulama/test), sızıntı önlemleri, ön işleme",
        "Metrikler, tohum sayısı, güven aralığı, istatistiksel test ve çoklu karşılaştırma düzeltmesi",
        "Makaleye girecek her tablo ve şekil: ne gösterecek, hangi soruyu yanıtlayacak; ablation",
        "duman: birkaç adım, küçük alt küme (hata yakalama); pilot: kısa ama anlamlı koşu; ana: tam eğitim",
    )))


# ───────────── Durum ─────────────

def phase(con: sqlite3.Connection) -> str:
    return get_meta(con, "exp_phase") or "design"


def cycle(con: sqlite3.Connection) -> int:
    return int(get_meta(con, "exp_cycle") or "1")


def issue_cycle(con: sqlite3.Connection) -> int:
    """Şu an incelenen/yanıtlanan maddelerin turu: tasarım incelemesi ve onu izleyen build'de 0, sonra kod turu."""
    return DESIGN_CYCLE if phase(con) in ("design", "design_review", "build") else cycle(con)


def pipeline_active(con: sqlite3.Connection) -> bool:
    """Deney hattı başlamış ama ana eğitime ulaşmamış mı (yazım bu sırada bekler)?"""
    ph = get_meta(con, "exp_phase")
    return bool(ph) and ph != "done"


def _set(con: sqlite3.Connection, ph: str, cyc: int | None = None) -> None:
    with tx(con):
        set_meta(con, "exp_phase", ph)
        if cyc is not None:
            set_meta(con, "exp_cycle", str(cyc))


def _last_run(con: sqlite3.Connection, mode: str, sha: str | None = None) -> sqlite3.Row | None:
    q, args = "SELECT * FROM runs WHERE mode=? AND status='ok'", [mode]
    if sha is not None:
        q += " AND code_sha=?"
        args.append(sha)
    return con.execute(q + " ORDER BY id DESC LIMIT 1", args).fetchone()


def pilot_ok_current(con: sqlite3.Connection) -> sqlite3.Row | None:
    from .uygulama import code_sha
    sha = code_sha(con)
    if not _last_run(con, "smoke", sha):
        return None
    return _last_run(con, "pilot", sha)


# ───────────── Tasarım belgesi ─────────────

def _sections(text: str) -> dict[str, str]:
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            cur = m.group(1)
            out[cur] = ""
        elif cur is not None:
            out[cur] += line + "\n"
    return {k: re.sub(r"<!--.*?-->", "", v, flags=re.S).strip() for k, v in out.items()}


def design_problems(con: sqlite3.Connection) -> list[str]:
    from .uygulama import app_dir
    p = app_dir(con) / DESIGN_FILE
    if not p.is_file():
        return [f"{DESIGN_FILE} yok"]
    secs = _sections(p.read_text(encoding="utf-8", errors="replace"))
    probs = [f"'{s}' bölümü eksik ya da boş" for s in DESIGN_SECTIONS if len(secs.get(s, "")) < 20]
    gap = secs.get(DESIGN_SECTIONS[0], "")
    cited = set(re.findall(r"N-\d{4}", " ".join(secs.values())))
    known = {r["id"] for r in con.execute("SELECT id FROM notes")}
    if cited - known:
        probs.append("bilinmeyen not kimliği: " + ", ".join(sorted(cited - known)))
    # Boşluk her zaman literatüre dayanır: not hiç yoksa da kaynaksız "boşluk" kabul edilmez.
    if not known:
        probs.append(f"literatür notu yok: '{DESIGN_SECTIONS[0]}' notlara dayanmalı (önce makale run research)")
    elif not re.search(r"N-\d{4}", gap):
        probs.append(f"'{DESIGN_SECTIONS[0]}' literatür notlarına [N-xxxx] dayanmıyor (search_notes)")
    return probs


# ───────────── İlerletme ─────────────

def _snapshot(con: sqlite3.Connection, cyc: int) -> None:
    """Hakeme giden kodun kopyası (sonraki turun farkı buradan alınır)."""
    from .uygulama import RUNS_DIR, _code_files, app_dir
    d = app_dir(con)
    snap = d / RUNS_DIR / f"inceleme_{cyc}"
    if snap.exists():
        shutil.rmtree(snap)
    for p in _code_files(d):
        dest = snap / p.relative_to(d)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dest)


def advance(con: sqlite3.Connection) -> str:
    """Veritabanı durumuna göre aşamayı ilerlet; yeni aşamayı döndür."""
    from .uygulama import code_sha
    for _ in range(6):  # birden çok geçiş aynı anda sağlanmış olabilir
        ph, cyc = phase(con), cycle(con)
        if ph == "design":
            if not design_problems(con):
                _snapshot(con, DESIGN_CYCLE)
                _set(con, "design_review")
                continue
        elif ph == "design_review":
            n = con.execute("SELECT COUNT(*) AS n FROM code_reviews WHERE cycle=?", (DESIGN_CYCLE,)).fetchone()["n"]
            if n >= len(CODE_REVIEW_PREFIX):
                _set(con, "build")  # maddeler (varsa) build'de yanıtlanır
                continue
        elif ph == "build":
            open_design = con.execute("SELECT 1 FROM code_issues WHERE cycle=? AND status='open' LIMIT 1",
                                      (DESIGN_CYCLE,)).fetchone()
            if not design_problems(con) and not open_design and pilot_ok_current(con):
                _snapshot(con, 1)
                _set(con, "review", 1)
                continue
        elif ph == "review":
            n = con.execute("SELECT COUNT(*) AS n FROM code_reviews WHERE cycle=?", (cyc,)).fetchone()["n"]
            if n >= len(CODE_REVIEW_PREFIX):
                has_issues = con.execute("SELECT 1 FROM code_issues WHERE cycle=? LIMIT 1", (cyc,)).fetchone()
                _set(con, "fix" if has_issues else "main")
                continue
        elif ph == "fix":
            open_ = con.execute("SELECT 1 FROM code_issues WHERE cycle=? AND status='open' LIMIT 1",
                                (cyc,)).fetchone()
            if not open_ and pilot_ok_current(con):
                rereview = con.execute(
                    "SELECT 1 FROM code_reviews WHERE cycle=? AND verdict='duzeltme_gerekli' LIMIT 1", (cyc,)).fetchone()
                if rereview and cyc < MAX_CYCLES:
                    _snapshot(con, cyc + 1)
                    _set(con, "review", cyc + 1)
                else:
                    _set(con, "main")
                continue
        elif ph == "main":
            run = _last_run(con, "main", code_sha(con))
            if run:
                _close_folded_tasks(con, run["id"])
                _set(con, "done")
                continue
        break
    return phase(con)


def _close_folded_tasks(con: sqlite3.Connection, run_id: str) -> None:
    """Ana eğitimden önce açılmış deney istekleri (ör. planlayıcının deney planı) tasarıma dahil edilmiştir."""
    started = con.execute("SELECT started FROM runs WHERE id=?", (run_id,)).fetchone()["started"]
    with tx(con):
        con.execute("UPDATE tasks SET status='done', result=?, updated=datetime('now') "
                    "WHERE role='engineer' AND status='open' AND created<=?",
                    (f"deney hattına dahil edildi; ana koşu {run_id}", started))


def next_step(con: sqlite3.Connection) -> str:
    ph, cyc = phase(con), cycle(con)
    return {
        "design": "mühendis: literatürdeki boşluğa dayalı yöntem tasarımı, yalnızca TASARIM.md  (makale run experiment --go)",
        "design_review": "hakem incelemesi: kodlamadan önce tasarım (yöntem, baseline, metrik, planlanan tablo/şekil)  "
                         "(makale run experiment --go)",
        "build": "mühendis: tasarım maddelerini yanıtla + kod + duman testi + pilot  (makale run experiment --go)",
        "review": f"hakem incelemesi, tur {cyc}/{MAX_CYCLES}: kod + pilot + yeterlilik  (makale run experiment --go)",
        "fix": f"mühendis: tur {cyc} hakem maddelerini düzelt + duman + pilot  (makale run experiment --go)",
        "main": "ana eğitim: orkestratör süre sınırı olmadan çalıştırır, mühendis çıktılara başlık verir  "
                "(makale run experiment --go)",
        "done": "deney hattı tamam: bulgular/ hazır, yazıma geçilebilir (makale run write --go)",
    }[ph]


# ───────────── Hakem incelemesi ─────────────

def _app_rel_files(con: sqlite3.Connection) -> list[str]:
    from .uygulama import _code_files, app_dir
    d = app_dir(con)
    return [p.relative_to(d).as_posix() for p in _code_files(d)]


def _run_outputs(con: sqlite3.Connection, run: sqlite3.Row, limit: int = 2500) -> str:
    from .uygulama import RUNS_DIR, app_dir
    out = app_dir(con) / RUNS_DIR / run["id"] / "cikti"
    parts = []
    for p in sorted(out.rglob("*")) if out.is_dir() else []:
        if not p.is_file():
            continue
        rel = p.relative_to(out).as_posix()
        if p.suffix.lower() in (".csv", ".tsv", ".txt", ".md", ".json", ".log"):
            t = p.read_text(encoding="utf-8", errors="replace")
            parts.append(f"### {rel}\n{t[:limit]}" + ("\n…(kesildi)" if len(t) > limit else ""))
        else:
            parts.append(f"### {rel} ({p.stat().st_size} bayt; görsel: verisi aynı adlı .csv'de)")
    return "\n".join(parts) or "(çıktı yok)"


def review_package(con: sqlite3.Connection, reviewer: str) -> str:
    from .uygulama import RUNS_DIR, app_dir, code_sha
    if phase(con) == "design_review":
        return design_package(con)
    if phase(con) != "review":
        return f"Şu an kod incelemesi yok (aşama: {phase(con)})."
    cyc = cycle(con)
    d = app_dir(con)
    pilot = pilot_ok_current(con)
    smoke = _last_run(con, "smoke", code_sha(con))
    design = (d / DESIGN_FILE).read_text(encoding="utf-8", errors="replace") if (d / DESIGN_FILE).is_file() else ""
    gorev = (d / "GOREV.md").read_text(encoding="utf-8", errors="replace") if (d / "GOREV.md").is_file() else ""
    lines = [f"KOD İNCELEMESİ — tur {cyc}/{MAX_CYCLES} (ana eğitimden önce). Makale: {get_meta(con, 'title')}",
             f"Brief: {get_meta(con, 'brief')[:1500]}",
             f"--- GOREV.md ---\n{gorev[:2500]}", f"--- {DESIGN_FILE} ---\n{design[:6000]}",
             "--- Kod dosyaları (read_app_file ile oku) ---\n" + "\n".join(_app_rel_files(con))]
    if smoke:
        lines.append(f"--- Duman testi {smoke['id']}: ok, {smoke['seconds']} sn ---")
    if pilot:
        log = Path(pilot["log"]).read_text(encoding="utf-8", errors="replace") if pilot["log"] else ""
        lines.append(f"--- PİLOT {pilot['id']}: {pilot['script']} {' '.join(json.loads(pilot['args']))}, "
                     f"{pilot['seconds']} sn (kısa koşu: sayılar ana sonucun ön göstergesidir) ---\n"
                     f"Günlüğün sonu:\n{log[-2500:]}\nPilot çıktıları:\n{_run_outputs(con, pilot)}")
    if cyc > 1:
        prev = con.execute("SELECT * FROM code_issues WHERE cycle=? AND reviewer=? ORDER BY rowid",
                           (cyc - 1, reviewer)).fetchall()
        lines.append(f"--- Tur {cyc - 1}'deki maddelerin ve mühendisin yanıtları ---\n" + "\n".join(
            f"{r['id']} [{r['severity']}/{r['kind']}] {r['text']}\n  → {r['status']}: {r['response']}" for r in prev))
        lines.append("--- Kod farkı (önceki tur → şimdi) ---\n" + code_diff(con, cyc - 1))
    else:
        prev = con.execute("SELECT * FROM code_issues WHERE cycle=? AND reviewer=? ORDER BY rowid",
                           (DESIGN_CYCLE, reviewer)).fetchall()
        if prev:  # tasarım maddelerinin karşılanıp karşılanmadığını kodla birlikte denetle
            lines.append("--- Tasarım incelemesindeki maddelerin ve mühendisin yanıtları ---\n" + "\n".join(
                f"{r['id']} [{r['severity']}/{r['kind']}] {r['text']}\n  → {r['status']}: {r['response']}"
                for r in prev))
    return "\n\n".join(lines)


def design_package(con: sqlite3.Connection) -> str:
    """Kodlamadan önceki tasarım incelemesi: brief, GOREV.md, TASARIM.md ve tasarımın dayandığı literatür notları."""
    from .uygulama import app_dir
    d = app_dir(con)
    design = (d / DESIGN_FILE).read_text(encoding="utf-8", errors="replace") if (d / DESIGN_FILE).is_file() else ""
    gorev = (d / "GOREV.md").read_text(encoding="utf-8", errors="replace") if (d / "GOREV.md").is_file() else ""
    ids = sorted(set(re.findall(r"N-\d{4}", design)))
    notes = con.execute(f"SELECT id, claim, quote FROM notes WHERE id IN ({','.join('?' * len(ids))})",
                        ids).fetchall() if ids else []
    return "\n\n".join([
        f"TASARIM İNCELEMESİ (kodlamadan önce, tek tur). Makale: {get_meta(con, 'title')}",
        f"Brief: {get_meta(con, 'brief')[:1500]}",
        f"--- GOREV.md ---\n{gorev[:2500]}",
        f"--- {DESIGN_FILE} ---\n{design[:8000]}",
        "--- Tasarımda atıf yapılan literatür notları ---\n" + ("\n".join(
            f"{n['id']}: {n['claim']} — “{n['quote'][:300]}”" for n in notes) or "(yok)"),
        "Henüz kod ve pilot yok: yalnızca yöntem seçimini, boşluk-yöntem uyumunu, baseline'ları, veri bölmesini ve "
        "sızıntı önlemini, metrik/tohum/istatistiksel testi ve planlanan tablo/şekillerin yeterliliğini değerlendir.",
    ])


def code_diff(con: sqlite3.Connection, since_cycle: int, max_chars: int = 8000) -> str:
    from .uygulama import RUNS_DIR, app_dir
    d = app_dir(con)
    snap = d / RUNS_DIR / f"inceleme_{since_cycle}"
    now = {f: (d / f).read_text(encoding="utf-8", errors="replace").splitlines() for f in _app_rel_files(con)}
    old = {p.relative_to(snap).as_posix(): p.read_text(encoding="utf-8", errors="replace").splitlines()
           for p in snap.rglob("*") if p.is_file()} if snap.is_dir() else {}
    out = []
    for f in sorted(set(now) | set(old)):
        out += difflib.unified_diff(old.get(f, []), now.get(f, []), f"onceki/{f}", f"simdi/{f}", lineterm="", n=2)
    text = "\n".join(out) or "(kod değişmedi)"
    return text[:max_chars] + ("\n…(kesildi)" if len(text) > max_chars else "")


def read_app_file(con: sqlite3.Connection, path: str, start: int = 1, n_lines: int = 300) -> str:
    from .uygulama import app_dir
    if path.replace("\\", "/") not in _app_rel_files(con):
        raise ValueError(f"Okunabilir kod dosyası değil: {path}. Liste: get_code_review_package.")
    lines = (app_dir(con) / path).read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, int(start))
    n = max(20, min(int(n_lines), 800))
    chunk = lines[start - 1:start - 1 + n]
    tail = f"\n…({len(lines)} satırdan {start}-{start + len(chunk) - 1})" if len(lines) > len(chunk) else ""
    return "\n".join(f"{i:4d} {ln}" for i, ln in enumerate(chunk, start)) + tail


def submit_code_review(con: sqlite3.Connection, reviewer: str, report_json: str) -> str:
    from .uygulama import code_sha
    if reviewer not in CODE_REVIEW_PREFIX:
        raise ValueError("Sadece hakemler.")
    design = phase(con) == "design_review"
    if phase(con) != "review" and not design:
        raise ValueError(f"Şu an kod incelemesi yok (aşama: {phase(con)}).")
    try:
        rep = json.loads(report_json)
    except json.JSONDecodeError as e:
        raise ValueError(f"Geçersiz JSON: {e}") from e
    verdicts = DESIGN_VERDICTS if design else VERDICTS
    if rep.get("verdict") not in verdicts:
        raise ValueError(f"verdict şunlardan biri olmalı: {verdicts}"
                         + (" (tasarım incelemesi: kod henüz yok)" if design else ""))
    issues = rep.get("issues") or []
    for i, it in enumerate(issues):
        if it.get("severity") not in ("major", "minor"):
            raise ValueError(f"issues[{i}].severity major|minor olmalı")
        if it.get("kind") not in ISSUE_KINDS:
            raise ValueError(f"issues[{i}].kind şunlardan biri olmalı: {ISSUE_KINDS}")
        if not str(it.get("text", "")).strip():
            raise ValueError(f"issues[{i}].text boş")
    suf = rep.get("sufficiency") or {}
    for k in ("tablolar", "sekiller"):
        if suf.get(k) not in ("yeterli", "eksik"):
            raise ValueError(f"sufficiency.{k} 'yeterli' ya da 'eksik' olmalı (planlanan {k} makale için yeterli mi?)")
    if "eksik" in (suf["tablolar"], suf["sekiller"]) and not any(it["kind"] == "yeterlilik" for it in issues):
        raise ValueError("Bulgular 'eksik' ise neyin eksik olduğunu kind='yeterlilik' maddesiyle yaz.")
    n_major = sum(it["severity"] == "major" for it in issues)
    if rep["verdict"] == "ana_egitime_gec" and n_major:
        raise ValueError("Major sorun varken 'ana_egitime_gec' denemez: major sorun ana eğitimden önce düzeltilmeli.")
    if rep["verdict"] == "kodlamaya_gec" and n_major:
        raise ValueError("Major sorun varken 'kodlamaya_gec' denemez: major tasarım sorunu kodlamadan önce düzeltilmeli.")
    if rep["verdict"] == "duzeltme_gerekli" and not issues:
        raise ValueError("'duzeltme_gerekli' için en az bir madde yaz.")
    cyc = DESIGN_CYCLE if design else cycle(con)
    pilot = None if design else pilot_ok_current(con)
    with tx(con):
        if con.execute("SELECT 1 FROM code_reviews WHERE cycle=? AND reviewer=?", (cyc, reviewer)).fetchone():
            raise ValueError("Bu tur için kod incelemen zaten var.")
        con.execute("INSERT INTO code_reviews(cycle, reviewer, verdict, summary, sufficiency, raw, pilot_run, code_sha) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (cyc, reviewer, rep["verdict"], rep.get("summary", ""), json.dumps(suf, ensure_ascii=False),
                     report_json, pilot["id"] if pilot else None, code_sha(con)))
        ids = []
        for it in issues:
            iid = next_id(con, "code_issues", CODE_REVIEW_PREFIX[reviewer], 0)
            con.execute("INSERT INTO code_issues(id, cycle, reviewer, severity, kind, file, text, suggestion) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (iid, cyc, reviewer, it["severity"], it["kind"], it.get("file", ""), it["text"],
                         it.get("suggestion", "")))
            ids.append(iid)
    label = "tasarım incelemesi" if design else f"tur {cyc}"
    return f"ok {label}: {rep['verdict']}, {len(ids)} madde ({', '.join(ids) or '-'})"


def list_code_issues(con: sqlite3.Connection, status: str | None = "open") -> str:
    cyc = issue_cycle(con)
    q, args = "SELECT * FROM code_issues WHERE cycle=?", [cyc]
    if status:
        q += " AND status=?"
        args.append(status)
    rows = con.execute(q + " ORDER BY rowid", args).fetchall()
    revs = con.execute("SELECT reviewer, verdict, summary, sufficiency FROM code_reviews WHERE cycle=?", (cyc,)).fetchall()
    title = "Tasarım incelemesi (kodlamadan önce)" if cyc == DESIGN_CYCLE else f"Kod incelemesi tur {cyc}/{MAX_CYCLES}"
    head = [f"{title}:"] + [
        f"  {r['reviewer']}: {r['verdict']} | yeterlilik {r['sufficiency']} | {r['summary'][:300]}" for r in revs]
    body = [f"{r['id']} [{r['severity']}/{r['kind']}] {r['file'] or '-'}: {r['text']}"
            + (f"\n  öneri: {r['suggestion']}" if r["suggestion"] else "")
            + (f"\n  → {r['status']}: {r['response']}" if r["status"] != "open" else "") for r in rows]
    return "\n".join(head + (body or ["(madde yok)"]))


def respond_code_issue(con: sqlite3.Connection, issue_id: str, response: str, action: str) -> str:
    if action not in ("fixed", "declined"):
        raise ValueError("action: fixed (kodda düzeltildi) | declined (gerekçeyle uygulanmadı)")
    row = con.execute("SELECT * FROM code_issues WHERE id=?", (issue_id,)).fetchone()
    if not row:
        raise ValueError(f"Madde yok: {issue_id}")
    ph = phase(con)
    ok = (ph == "fix" and row["cycle"] == cycle(con)) or (ph == "build" and row["cycle"] == DESIGN_CYCLE)
    if not ok:
        raise ValueError(f"{issue_id} şu an yanıtlanamaz (aşama: {ph}, tur {cycle(con)}).")
    words = len(response.split())
    if action == "declined" and words < MIN_DECLINE_WORDS:
        raise ValueError(f"Uygulanmayan maddede en az {MIN_DECLINE_WORDS} kelimelik, kanıta dayalı gerekçe yaz.")
    if action == "fixed" and words < 5:
        raise ValueError("Neyi, hangi dosyada nasıl değiştirdiğini yaz.")
    with tx(con):
        con.execute("UPDATE code_issues SET status=?, response=? WHERE id=?", (action, response.strip(), issue_id))
    return "ok"


def status_text(con: sqlite3.Connection) -> str:
    ph, cyc = phase(con), cycle(con)
    probs = design_problems(con)
    pilot = pilot_ok_current(con)
    lines = [f"Deney hattı: {ph} (hakem turu {cyc}/{MAX_CYCLES})",
             f"Tasarım ({DESIGN_FILE}): " + ("tamam" if not probs else "; ".join(probs)),
             "Güncel kodla duman+pilot: " + (pilot["id"] if pilot else "yok"),
             "Sonraki adım: " + next_step(con)]
    if ph in ("review", "fix", "design_review") or (ph == "build" and con.execute(
            "SELECT 1 FROM code_reviews WHERE cycle=? LIMIT 1", (DESIGN_CYCLE,)).fetchone()):
        lines.append(list_code_issues(con, None))
    return "\n".join(lines)
