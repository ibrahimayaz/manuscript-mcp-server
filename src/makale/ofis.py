"""3D ofis gözlemcisi: süreci (rollerin masaları, araç çağrıları, deney koşuları, hakem kararları) ve sistem
kaynaklarını (CPU, RAM, GPU/VRAM; koşuların tahmini bitişi) tarayıcıda canlı gösterir.

Yalnızca OKUR: her istek kendi bağlantısını `PRAGMA query_only=ON` ile açar, veritabanına hiçbir şey yazmaz;
orkestratörün iş akışını ve kapılarını etkilemez. Demo kipi veritabanına hiç dokunmaz, bellekte örnek bir
makale sürecini oynatır.

    makale office            # canlı: data/makale.db'yi izle
    makale office --demo     # örnek süreç (veritabanı boşken denemek için)
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WEB_DIR = Path(__file__).with_name("ofis_web")

# Masa sırası istemcideki yerleşimle aynıdır (admin = siz, giriş masası)
ROLE_ORDER = ["planner", "researcher", "summarizer", "verifier", "writer", "copyeditor", "responder",
              "submission", "engineer", "reviewer1", "reviewer2", "editor", "admin"]

# Görev türü -> orkestratör aşaması (duvardaki pano için)
KIND_STAGE = {
    "design": "experiment", "design_review": "experiment", "build": "experiment", "code_review": "experiment",
    "fix": "experiment", "main": "experiment", "research": "research", "write_section": "write",
    "card": "cards", "verify": "verify", "review": "review", "decide": "decide", "revise": "revise",
    "copyedit": "copyedit", "abstract": "abstract", "respond_parse": "respond", "respond": "respond",
    "cover": "cover",
}
ROLE_STAGE = {"planner": "plan", "researcher": "research", "engineer": "experiment", "writer": "write",
              "summarizer": "cards", "verifier": "verify", "reviewer1": "review", "reviewer2": "review",
              "editor": "decide", "copyeditor": "copyedit", "submission": "cover", "responder": "respond"}

FIRST_EVENTS = 15  # ilk açılışta geçmişten gösterilecek araç çağrısı sayısı (animasyonsuz)


# Koşu günlüğündeki ilerleme satırları: ms.ilerleme() çıktısı ya da paralel iş havuzunun "n/m iş bitti" satırı
PROGRESS_RE = re.compile(r"\[ilerleme\]\s*(\d+)\s*/\s*(\d+)|(\d+)\s*/\s*(\d+)\s+iş bitti")
LOG_TAIL = 64_000  # günlüğün sonundan okunan bayt


def _log_progress(path: Path) -> tuple[int, int] | None:
    """Günlükteki son ilerleme satırı (biten, toplam); yoksa None."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - LOG_TAIL))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    last = None
    for m in PROGRESS_RE.finditer(text):
        n, tot = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if int(tot) > 0:
            last = (min(int(n), int(tot)), int(tot))
    return last


def run_eta(con: sqlite3.Connection, run: dict, now: float | None = None) -> dict:
    """Çalışan koşu için geçen süre, ilerleme ve tahmini kalan süre (sn). Önce günlükteki ilerlemeden doğrusal
    tahmin; ilerleme yoksa aynı betiğin aynı moddaki son başarılı koşusunun süresinden."""
    now = time.time() if now is None else now
    try:
        started = datetime.strptime(run["started"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except (KeyError, TypeError, ValueError):
        return {}
    elapsed = max(0.0, now - started)
    out: dict = {"elapsed": round(elapsed)}
    try:
        from .uygulama import RUNS_DIR, app_dir
        prog = _log_progress(app_dir(con) / RUNS_DIR / run["id"] / "kosu.log")
    except Exception:
        prog = None
    if prog:
        n, tot = prog
        out["progress"] = [n, tot]
        if n > 0:
            out["eta"] = round(elapsed * (tot - n) / n)
            out["eta_basis"] = "ilerleme"
        return out
    prev = _rows(con, "SELECT seconds FROM runs WHERE status='ok' AND mode=? AND script=? AND id<>? "
                      "AND seconds IS NOT NULL ORDER BY started DESC LIMIT 1", (run["mode"], run["script"], run["id"]))
    if prev:
        out["eta"] = round(max(0.0, prev[0]["seconds"] - elapsed))
        out["eta_basis"] = "önceki koşu"
        out["typical"] = round(prev[0]["seconds"])
    return out


def _stage_of(kind: str, role: str) -> str:
    return KIND_STAGE.get(kind) or ROLE_STAGE.get(role, "")


def _empty_roles() -> dict[str, dict]:
    return {r: {"state": "idle", "task": "", "payload": "", "active": 0, "queued": 0, "done": 0}
            for r in ROLE_ORDER}


# ───────────────────────────── canlı kip (veritabanından) ─────────────────────────────

def _rows(con: sqlite3.Connection, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError:  # eski veritabanında tablo yoksa
        return []


def live_state(con: sqlite3.Connection, cursor: int) -> dict:
    meta = {r["key"]: r["value"] for r in _rows(con, "SELECT key, value FROM meta")}
    roles = _empty_roles()
    stage, stage_ts = "", ""
    for t in _rows(con, "SELECT role, kind, payload, status, updated FROM tasks ORDER BY updated, id"):
        r = roles.get(t["role"])
        if r is None:
            continue
        st = t["status"]
        if st == "claimed":
            r["active"] += 1
            r["task"], r["payload"] = t["kind"], t["payload"]
            if t["updated"] >= stage_ts:
                stage, stage_ts = _stage_of(t["kind"], t["role"]), t["updated"]
        elif st == "open":
            r["queued"] += 1
            if not r["active"]:
                r["task"], r["payload"] = t["kind"], t["payload"]
        elif st == "done":
            r["done"] += 1
        r["last"] = st
        if not stage_ts and t["updated"] >= stage_ts:  # çalışan yoksa son görülen iş
            stage = _stage_of(t["kind"], t["role"])
    for r in roles.values():
        r["state"] = ("working" if r["active"] else "queued" if r["queued"]
                      else "failed" if r.pop("last", "") == "failed" else "idle")
        r.pop("last", None)
        if r["state"] == "idle":
            r["task"] = r["payload"] = ""

    if cursor < 0:
        rows = list(reversed(_rows(con, "SELECT id, ts, role, tool FROM usage ORDER BY id DESC LIMIT ?",
                                   (FIRST_EVENTS,))))
    else:
        rows = _rows(con, "SELECT id, ts, role, tool FROM usage WHERE id>? ORDER BY id LIMIT 200", (cursor,))
    events = [{"id": u["id"], "ts": u["ts"], "role": u["role"], "tool": u["tool"], "history": cursor < 0}
              for u in rows]
    new_cursor = max([cursor] + [e["id"] for e in events])
    if cursor < 0 and not events:
        new_cursor = 0

    run = _rows(con, "SELECT id, mode, status, script, purpose, started, seconds FROM runs "
                     "ORDER BY started DESC, id DESC LIMIT 1")
    run = dict(run[0]) if run else None
    if run and run["status"] == "running":
        run.update(run_eta(con, run))
    rnd = int(meta.get("round") or 1)
    dec = _rows(con, "SELECT round, decision FROM decisions ORDER BY round DESC LIMIT 1")
    revs = _rows(con, "SELECT reviewer, decision FROM reviews WHERE round=?", (rnd,))
    crev = _rows(con, "SELECT cycle, reviewer, verdict FROM code_reviews ORDER BY rowid DESC LIMIT 1")

    def count(table: str) -> int:
        row = _rows(con, f"SELECT COUNT(*) AS n FROM {table}")
        return row[0]["n"] if row else 0

    return {
        "mode": "live",
        "title": meta.get("title", ""),
        "round": rnd,
        "exp_phase": meta.get("exp_phase", ""),
        "stage": stage,
        "auto": {"state": meta.get("auto_state", ""), "msg": meta.get("auto_msg", "")},
        "roles": roles,
        "events": events,
        "cursor": new_cursor,
        "run": run,
        "decision": dict(dec[0]) if dec else None,
        "reviews": [dict(r) for r in revs],
        "code_review": dict(crev[0]) if crev else None,
        "stats": {"sources": count("sources"), "notes": count("notes"), "sections": count("sections"),
                  "runs": count("runs")},
    }


# ───────────────────────────── demo kipi (bellekte) ─────────────────────────────

def _demo_script() -> list[tuple]:
    """(bekleme_sn, eylem, argümanlar...) — tüm hat: plan → literatür → deney → yazım → hakem → kabul."""
    s: list[tuple] = []

    def job(role, kind, payload, tools, dur=1.6):
        s.append((0.8, "claim", role, kind, payload))
        for t in tools:
            s.append((dur, "tool", role, t))
        s.append((1.0, "done", role))

    s.append((1.0, "meta", "title", "Lightweight Vision Transformers for Crop Disease Detection"))
    job("planner", "plan", "", ["get_outline_template", "set_brief", "set_outline", "create_task"])
    s.append((0.5, "stat", "sections", 7))
    for i in range(2):
        s.append((0.6, "queue", "researcher", "research", f"S{i + 1}"))
    job("researcher", "research", "S1", ["find_related_work", "screen", "add_source_doi", "fetch_fulltext",
                                         "read_source_page", "add_note", "add_note"])
    s.append((0.2, "stat", "sources", 9)); s.append((0.1, "stat", "notes", 14))
    job("researcher", "research", "S2", ["citation_chain", "add_source_doi", "read_source_page", "add_note",
                                         "add_note"])
    s.append((0.2, "stat", "sources", 16)); s.append((0.1, "stat", "notes", 27))
    # deney hattı
    s.append((0.5, "phase", "design"))
    job("engineer", "design", "uygulama", ["get_brief", "search_notes", "get_app_status"])
    s.append((0.5, "phase", "design_review"))
    s.append((0.3, "queue", "reviewer2", "design_review", "tasarim"))
    job("reviewer1", "design_review", "tasarim", ["get_code_review_package", "submit_code_review"])
    s.append((0.2, "crev", 0, "reviewer1", "kodlamaya_gec"))
    job("reviewer2", "design_review", "tasarim", ["get_code_review_package", "submit_code_review"])
    s.append((0.2, "crev", 0, "reviewer2", "duzeltme_gerekli"))
    s.append((0.5, "phase", "build"))
    s.append((0.8, "claim", "engineer", "build", "uygulama"))
    s.append((1.2, "tool", "engineer", "respond_code_issue"))
    s.append((1.2, "tool", "engineer", "install_requirements"))
    s.append((0.8, "run", "K-0001", "smoke", "running")); s.append((0.1, "tool", "engineer", "run_script"))
    s.append((3.0, "run", "K-0001", "smoke", "failed"))
    s.append((1.0, "tool", "engineer", "get_run_log"))
    s.append((0.8, "run", "K-0002", "smoke", "running")); s.append((0.1, "tool", "engineer", "run_script"))
    s.append((3.0, "run", "K-0002", "smoke", "ok"))
    s.append((0.8, "run", "K-0003", "pilot", "running")); s.append((0.1, "tool", "engineer", "run_script"))
    s.append((4.0, "run", "K-0003", "pilot", "ok"))
    s.append((1.0, "done", "engineer"))
    s.append((0.5, "phase", "review"))
    s.append((0.3, "queue", "reviewer2", "code_review", "1"))
    job("reviewer1", "code_review", "1", ["get_code_review_package", "read_app_file", "submit_code_review"])
    s.append((0.2, "crev", 1, "reviewer1", "ana_egitime_gec"))
    job("reviewer2", "code_review", "1", ["get_code_review_package", "read_app_file", "submit_code_review"])
    s.append((0.2, "crev", 1, "reviewer2", "ana_egitime_gec"))
    s.append((0.5, "phase", "main"))
    s.append((0.8, "claim", "engineer", "main", "uygulama"))
    s.append((0.8, "run", "K-0004", "main", "running")); s.append((0.1, "tool", "engineer", "run_script"))
    s.append((7.0, "run", "K-0004", "main", "ok"))
    s.append((1.0, "tool", "engineer", "set_result_caption"))
    s.append((1.0, "done", "engineer")); s.append((0.3, "phase", "done"))
    # yazım (bölümler paralel)
    for sec in ("S1", "S2", "S3"):
        s.append((0.3, "queue", "writer", "write_section", sec))
    for sec in ("S1", "S2", "S3"):
        job("writer", "write_section", sec, ["get_section_notes", "write_section", "run_checks"], 1.3)
    job("summarizer", "card", "S1-S3", ["get_section", "set_card"], 1.0)
    job("verifier", "verify", "S1-S3", ["get_notes", "run_checks", "check_xrefs", "set_section_status"], 1.2)
    # hakem turu 1 → revizyon
    for rnd, decision, d1, d2 in ((1, "revizyon", "major", "minor"), (2, "kabul", "kabul", "kabul")):
        s.append((0.5, "round", rnd))
        s.append((0.3, "queue", "reviewer2", "review", str(rnd)))
        job("reviewer1", "review", str(rnd), ["get_manuscript", "get_review_criteria", "submit_review"])
        s.append((0.1, "review", "reviewer1", d1))
        job("reviewer2", "review", str(rnd), ["get_manuscript", "get_diff", "submit_review"])
        s.append((0.1, "review", "reviewer2", d2))
        job("editor", "decide", str(rnd), ["get_reviews", "review_scores", "submit_decision"])
        s.append((0.1, "decision", rnd, decision))
        if decision == "revizyon":
            s.append((1.5, "pause"))
            job("writer", "revise", "S3", ["get_issues_for_section", "apply_patch", "respond_issue"])
            job("verifier", "verify", "S3", ["get_notes", "run_checks", "set_section_status"], 1.0)
    s.append((2.0, "pause"))
    job("writer", "abstract", "abstract", ["get_abstract_rules", "write_abstract"])
    job("copyeditor", "copyedit", "S1-S3", ["lint_section", "copyedit_patch", "copyedit_patch"], 1.0)
    job("submission", "cover", "cover", ["get_submission", "write_cover_letter"])
    s.append((6.0, "end"))
    return s


class Demo:
    """Bellekte oynayan örnek süreç; canlı kiple aynı biçimde durum üretir. Bitince baştan başlar."""

    def __init__(self, speed: float = 1.0):
        self.speed = max(0.1, speed)
        self.lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.script = _demo_script()
        self.pos = 0
        self.next_at = time.monotonic() + 1.0
        self.roles = _empty_roles()
        self.meta = {"title": "", "round": 1, "exp_phase": "", "stage": ""}
        self.events: list[dict] = []
        self.eid = getattr(self, "eid", 0)
        self.run = None
        self.decision = None
        self.reviews: list[dict] = []
        self.code_review = None
        self.stats = {"sources": 0, "notes": 0, "sections": 0, "runs": 0}

    def _apply(self, step: tuple) -> None:
        act, args = step[1], step[2:]
        if act == "meta":
            self.meta[args[0]] = args[1]
        elif act == "stat":
            self.stats[args[0]] = args[1]
        elif act in ("claim", "queue"):
            role, kind, payload = args
            r = self.roles[role]
            if act == "claim":
                r["queued"] = max(0, r["queued"] - 1)
                r.update(state="working", task=kind, payload=payload, active=1)
                self.meta["stage"] = _stage_of(kind, role)
            else:
                r["queued"] += 1
                if r["state"] == "idle":
                    r.update(state="queued", task=kind, payload=payload)
        elif act == "done":
            r = self.roles[args[0]]
            r["done"] += 1
            r["active"] = 0
            r.update(state="queued" if r["queued"] else "idle", task="" if not r["queued"] else r["task"],
                     payload="" if not r["queued"] else r["payload"])
        elif act == "tool":
            self.eid += 1
            self.events.append({"id": self.eid, "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "role": args[0],
                                "tool": args[1], "history": False})
            self.events = self.events[-200:]
        elif act == "phase":
            self.meta["exp_phase"] = args[0]
        elif act == "run":
            self.run = {"id": args[0], "mode": args[1], "status": args[2], "script": "train.py", "purpose": ""}
            if args[2] == "running":
                self.stats["runs"] += 1
                # bir sonraki adımın beklemesi = koşu süresi; ETA gösterimi için (ölçek: demo hızı)
                nxt = self.script[self.pos + 1][0] if self.pos + 1 < len(self.script) else 1.0
                self.run_clock = (time.monotonic(), nxt / self.speed)
        elif act == "crev":
            self.code_review = {"cycle": args[0], "reviewer": args[1], "verdict": args[2]}
        elif act == "round":
            self.meta["round"] = args[0]
            self.reviews = []
        elif act == "review":
            self.reviews.append({"reviewer": args[0], "decision": args[1]})
        elif act == "decision":
            self.decision = {"round": args[0], "decision": args[1]}
        elif act == "end":
            self._reset()

    def state(self, cursor: int) -> dict:
        with self.lock:
            now = time.monotonic()
            while now >= self.next_at and self.pos < len(self.script):
                step = self.script[self.pos]
                self.pos += 1
                self._apply(step)
                if self.pos < len(self.script):
                    jitter = random.uniform(0.85, 1.15)
                    self.next_at += self.script[self.pos][0] * jitter / self.speed
            evs = [e for e in self.events if e["id"] > cursor] if cursor >= 0 else []
            run = dict(self.run) if self.run else None
            if run and run["status"] == "running" and getattr(self, "run_clock", None):
                t0, dur = self.run_clock
                el = min(now - t0, dur)
                tot = 40 if run["mode"] == "main" else 12
                run.update(elapsed=round(el * 60), progress=[int(tot * el / dur), tot],  # demo: 1 sn = 1 dk
                           eta=round((dur - el) * 60), eta_basis="ilerleme")
            return {
                "mode": "demo", "title": self.meta["title"], "round": self.meta["round"],
                "exp_phase": self.meta["exp_phase"], "stage": self.meta["stage"],
                "auto": {"state": "running", "msg": "demo"},
                "roles": json.loads(json.dumps(self.roles)), "events": evs, "cursor": self.eid,
                "run": run, "decision": self.decision, "reviews": list(self.reviews),
                "code_review": self.code_review, "stats": dict(self.stats),
            }


# ───────────────────────────── HTTP sunucusu ─────────────────────────────

def make_handler(db: Path | None, demo: Demo | None, monitor=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:  # konsolu istek satırlarıyla doldurma
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                self._send(200, (WEB_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                try:
                    cursor = int(parse_qs(url.query).get("cursor", ["-1"])[0])
                except ValueError:
                    cursor = -1
                try:
                    if demo is not None:
                        data = demo.state(cursor)
                    else:
                        con = sqlite3.connect(db, timeout=5)
                        con.row_factory = sqlite3.Row
                        con.execute("PRAGMA query_only=ON")
                        try:
                            data = live_state(con, cursor)
                        finally:
                            con.close()
                    if monitor is not None:
                        data["sys"] = monitor.snapshot()
                    self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                except Exception as e:  # sayfa çökmeden hatayı göstersin
                    self._send(500, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

    return Handler


def serve(db: Path | None, port: int = 8765, demo: bool = False, speed: float = 1.0,
          open_browser: bool = True) -> None:
    if not demo:
        if db is None or not Path(db).exists():
            raise SystemExit(f"Veritabanı yok: {db}. Önce 'makale init' çalıştırın ya da --demo kullanın.")
        from .db import connect  # şema/göçler güncel olsun (diğer CLI komutları gibi); sonra yalnızca okunur
        connect(db).close()
    from .sysmon import SysMonitor
    monitor = SysMonitor().start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Path(db) if db else None,
                                                                  Demo(speed) if demo else None, monitor))
    url = f"http://127.0.0.1:{port}/"
    print(f"3D ofis: {url}  ({'DEMO' if demo else f'canlı: {db}'})  — durdurmak için Ctrl+C")
    if open_browser:
        threading.Timer(0.6, webbrowser.open, (url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()
        srv.server_close()
