"""Otopilot: yarı otonom hat. Sıradaki aşamayı veritabanı durumundan seçer ve SORMADAN çalıştırır:

    plan → research → experiment (veri gerektiren tipte) → write → cards → verify → [revise] → review → decide
    → (revizyon: revise → verify → cards → review …) → 'kabul' → abstract → copyedit → cover → bitti (export: siz)

Aşamaların kendi kapıları (deney sırası, inceleme → karar → revizyon, özet en son …) aynen geçerlidir; otopilot
yalnızca sırayı yürütür. Kullanıcı istediği an müdahale eder:

    makale guide "metin" [--stage write] [--once]   # sonraki oturumların talimatına eklenir
    makale pause                                     # otopilot aşama arasında durur; 'makale auto' kaldığı yerden sürer
    yönetici oturumu (claude), makale run <aşama>    # elle düzeltme; otopilot durumdan devam eder

Durma koşulları: yalnızca sizin verebileceğiniz bir şey eksik (ör. literatür kapsamı, uygulama verisi), toplam
maliyet tavanı, iki kez üst üste ilerleme olmaması, hakem turu sınırı, editörün 'ret' kararı, duraklatma.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from typing import Callable

from . import citation, deney, tools
from .db import get_meta, set_meta, tx

STAGES = ("plan", "research", "experiment", "write", "cards", "verify", "revise", "review", "decide", "abstract",
          "copyedit", "cover")
MAX_ROUNDS = 4          # en fazla hakem turu (sonra durur: insan karar versin)
RESEARCH_ROUNDS = 3     # kapsam eşiğine ulaşılamazsa en fazla bu kadar tarama turu, sonra uyarıyla devam
REVISE_PER_ROUND = 3    # tur başına en fazla revizyon oturumu (sonra açık sorunlar hakeme kalır)
_JOB_LINE = re.compile(r"^#\d+ \S+/\S+ .*: exit -?\d+")


@dataclass
class Step:
    stage: str | None   # None: dur
    reason: str
    done: bool = False  # hat tamamlandı


def _sections(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute("SELECT id, status, text, card, kind, version FROM sections ORDER BY ord").fetchall()


def text_sig(con: sqlite3.Connection) -> str:
    h = hashlib.sha1()
    for s in _sections(con):
        h.update(f"{s['id']}\x00{s['text']}\x01".encode("utf-8"))
    return h.hexdigest()


def _round(con: sqlite3.Connection) -> int:
    return int(get_meta(con, "round", "1") or 1)


def _last_decision(con: sqlite3.Connection) -> str:
    row = con.execute("SELECT decision FROM decisions ORDER BY round DESC LIMIT 1").fetchone()
    return row["decision"] if row else ""


def needs_experiment(con: sqlite3.Connection) -> bool:
    """Veri gerektiren tipte (bulgu bölümü varsa) deney hattı: kullanıcı kendi bulgularını koyduysa atlanır."""
    from . import articletype
    p = articletype.profile(con)
    if not p or not p["data"]:
        return False
    if not con.execute("SELECT 1 FROM sections WHERE kind='results' LIMIT 1").fetchone():
        return False
    ph = get_meta(con, "exp_phase")
    open_req = con.execute("SELECT 1 FROM tasks WHERE role='engineer' AND status='open' LIMIT 1").fetchone()
    if ph and ph != "done":
        return True
    if ph == "done":
        return bool(open_req)  # hat bitti; yalnızca sonradan gelen deney istekleri
    return bool(open_req) or not tools.has_user_data()


def next_step(con: sqlite3.Connection, skip: set[str] | None = None, max_rounds: int = MAX_ROUNDS) -> Step:
    skip = skip or set()
    miss = citation.missing_settings(con, literature=True)
    if miss:
        return Step(None, "Önce sizin seçmeniz gereken ayar: " + ", ".join(miss))
    secs = _sections(con)
    if not secs:
        return Step("plan", "ana hat yok: planlayıcı ana hattı, sözlüğü ve görevleri kurar")
    if "research" not in skip:
        deficit = [r for r in tools.coverage_rows() if not r["ok"]]
        req = con.execute("SELECT COUNT(*) AS n FROM tasks WHERE role='researcher' AND status='open'").fetchone()["n"]
        if deficit or req:
            parts = [f"{len(deficit)} bölümde not eşiği altında"] if deficit else []
            parts += [f"{req} açık kaynak isteği"] if req else []
            return Step("research", "literatür eksik: " + ", ".join(parts))
    if needs_experiment(con):
        if not get_meta(con, "exp_phase"):
            from .orchestrator import experiment_blockers
            blockers = experiment_blockers(con)
            if blockers:
                return Step(None, "Deney hattı başlayamıyor: " + "; ".join(blockers))
        return Step("experiment", f"deney hattı ({deney.phase(con)}): {deney.next_step(con)}")
    if any(s["status"] == "todo" for s in secs):
        n = sum(s["status"] == "todo" for s in secs)
        return Step("write", f"{n} bölüm yazılmadı")

    last = _last_decision(con)
    if last == "ret":
        return Step(None, "Editör makaleyi reddetti; nasıl devam edileceğine siz karar verin (makale scores, "
                          "makale issues).")
    if last != "kabul":
        has_text = any(s["text"].strip() for s in secs)
        if has_text and "cards" not in skip and get_meta(con, "auto_cards_sig") != text_sig(con):
            return Step("cards", "bölüm kartları metinle güncel değil")
        issue_secs = {r["section_id"] for r in con.execute(
            "SELECT DISTINCT section_id FROM issues WHERE status='open' AND section_id IS NOT NULL "
            "AND kind!='anlam_riski'")}
        drafts = [s["id"] for s in secs if s["status"] == "draft"]
        # doğrulayıcının sorun bulduğu taslak önce yazara gider; yanıtlanınca yeniden doğrulanır
        if "revise" not in skip and any(d in issue_secs for d in drafts):
            return Step("revise", f"doğrulamada sorun bulunan bölümler: {', '.join(d for d in drafts if d in issue_secs)}")
        if any(d not in issue_secs for d in drafts):
            return Step("verify", f"{sum(d not in issue_secs for d in drafts)} bölüm doğrulanmadı")
        rnd = _round(con)
        if rnd > max_rounds:
            return Step(None, f"Hakem turu sınırına ulaşıldı ({max_rounds}); son raporlara bakıp siz karar verin "
                              "(ya da makale auto --max-rounds N).")
        n_rev = con.execute("SELECT COUNT(DISTINCT reviewer) AS n FROM reviews WHERE round=?", (rnd,)).fetchone()["n"]
        if not n_rev:
            issues = con.execute("SELECT COUNT(*) AS n FROM issues WHERE status='open' AND section_id IS NOT NULL "
                                 "AND kind!='anlam_riski'").fetchone()["n"]
            if issues and "revise" not in skip:
                return Step("revise", f"{issues} açık sorun (hakem / doğrulayıcı / sizin kayıtlarınız)")
            return Step("review", f"tur {rnd}: iki hakem makaleyi değerlendirir")
        if n_rev < 2:
            return Step("review", f"tur {rnd}: {n_rev}/2 hakem raporu")
        return Step("decide", f"tur {rnd}: editör kararı")

    # 'kabul' sonrası sonlandırma
    if tools.abstract_status() != "güncel":
        return Step("abstract", f"özet {tools.abstract_status()}")
    if get_meta(con, "auto_copyedit_round") != str(_round(con)):
        return Step("copyedit", "dil düzeltimi yapılmadı")
    if tools.submission_settings()["journal_chosen"] and tools.cover_letter_status() != "güncel":
        return Step("cover", f"kapak mektubu {tools.cover_letter_status()}")
    note = "" if tools.submission_settings()["journal_chosen"] else \
        " Kapak mektubu için hedef dergiyi seçin (makale submission), sonra makale auto."
    return Step(None, "Makale tamamlandı: 'kabul', özet ve dil düzeltimi hazır. Başvuru paketi: makale export." + note,
                done=True)


def progress_sig(con: sqlite3.Connection) -> tuple:
    """İlerleme imzası: aşamadan sonra değişmediyse iş yapılamamıştır."""
    one = lambda sql: tuple(con.execute(sql).fetchone())  # noqa: E731
    return (
        one("SELECT COUNT(*), SUM(status='done'), SUM(status='failed') FROM tasks"),
        one("SELECT COUNT(*), SUM(verified) FROM notes"),
        one("SELECT COUNT(*) FROM sources"),
        tuple((s["id"], s["status"], s["version"], len(s["card"])) for s in _sections(con)),
        one("SELECT COUNT(*) FROM reviews"), one("SELECT COUNT(*) FROM decisions"),
        one("SELECT COUNT(*) FROM code_reviews"), one("SELECT COUNT(*) FROM runs"),
        one("SELECT COUNT(*), SUM(status='open') FROM issues"),
        tuple(get_meta(con, k) for k in ("round", "exp_phase", "exp_cycle", "abstract_version",
                                          "cover_letter_version", "brief")),
    )


def _spent(con: sqlite3.Connection, since_id: int) -> float:
    row = con.execute("SELECT SUM(cost_usd) AS c FROM usage WHERE id>? AND tool LIKE 'session:%'",
                      (since_id,)).fetchone()
    return float(row["c"] or 0.0)


def _ensure_abstract_settings(con: sqlite3.Connection) -> list[str]:
    """Özet kelime ve anahtar kelime sayısı seçilmemişse makale tipinin varsayılanı kaydedilir (sormadan)."""
    from . import articletype
    msgs = []
    with tx(con):
        if not get_meta(con, "abstract_words"):
            n = articletype.abstract_rules(con)["type_default_words"]
            set_meta(con, "abstract_words", str(n))
            msgs.append(f"özet kelime sınırı seçilmemişti: tipin varsayılanı {n} kaydedildi")
        if not get_meta(con, "keywords_range"):
            set_meta(con, "keywords_range", "3-5")
            msgs.append("anahtar kelime sayısı seçilmemişti: 3-5 kaydedildi")
    return msgs


def _state(con: sqlite3.Connection, state: str, msg: str) -> None:
    with tx(con):
        set_meta(con, "auto_state", state)
        set_meta(con, "auto_msg", msg[:500])


def request_pause(con: sqlite3.Connection) -> str:
    with tx(con):
        set_meta(con, "auto_pause", "1")
    return ("Duraklatma istendi: otopilot çalışan aşamayı bitirince durur. Devam etmek için: makale auto")


def run(con: sqlite3.Connection, budget_usd: float = 1.0, max_cost: float = 25.0, parallel: int = 3,
        max_rounds: int = MAX_ROUNDS, pause_after: tuple[str, ...] = (), max_steps: int = 200,
        out: Callable[[str], None] = print, runner: Callable | None = None) -> str:
    """Hattı sormadan yürütür. Dönüş: 'done' | 'paused' | 'stopped'. runner: testler için run_stage yerine."""
    from . import orchestrator
    runner = runner or orchestrator.run_stage
    with tx(con):
        set_meta(con, "auto_pause", "0")
    since = con.execute("SELECT COALESCE(MAX(id), 0) AS m FROM usage").fetchone()["m"]
    skip: set[str] = set()
    stalls: Counter = Counter()
    research_runs, revise_runs, last_round = 0, 0, _round(con)
    from .uygulama import gpu
    out(f"Otopilot başladı (oturum başına ${budget_usd}, toplam tavan ${max_cost}, deney GPU'su: {gpu(con)}). "
        "Müdahale: makale guide \"…\", "
        "durdurma: makale pause")
    for _ in range(max_steps):
        if get_meta(con, "auto_pause") == "1":
            _state(con, "paused", "kullanıcı duraklattı")
            out("⏸ Duraklatıldı. Devam etmek için: makale auto")
            return "paused"
        spent = _spent(con, since)
        if spent >= max_cost:
            msg = f"Toplam maliyet tavanına ulaşıldı (${spent:.2f} ≥ ${max_cost}); devam: makale auto --max-cost N"
            _state(con, "stopped", msg)
            out("■ " + msg)
            return "stopped"
        if _round(con) != last_round:  # yeni hakem turu: revizyon atlaması sıfırlanır
            last_round, revise_runs = _round(con), 0
            skip.discard("revise")
        step = next_step(con, skip, max_rounds)
        if step.stage is None:
            _state(con, "done" if step.done else "stopped", step.reason)
            out(("✔ " if step.done else "■ ") + step.reason)
            return "done" if step.done else "stopped"
        if step.stage == "abstract":
            for m in _ensure_abstract_settings(con):
                out("  · " + m)
        _state(con, "running", f"{step.stage}: {step.reason}")
        out(f"[{time.strftime('%H:%M:%S')}] ▶ {step.stage}: {step.reason}")
        before = progress_sig(con)
        lines = runner(con, step.stage, parallel=parallel, dry_run=False, budget_usd=budget_usd)
        for line in lines:
            out("    " + line)
        if step.stage == "cards":
            with tx(con):
                set_meta(con, "auto_cards_sig", text_sig(con))
        if step.stage == "copyedit" and any(_JOB_LINE.match(x) for x in lines):
            with tx(con):
                set_meta(con, "auto_copyedit_round", str(_round(con)))
        if step.stage == "research":
            research_runs += 1
        if step.stage == "revise":
            revise_runs += 1
            if revise_runs >= REVISE_PER_ROUND:
                skip.add("revise")
                out(f"  ! bu turda {REVISE_PER_ROUND} revizyon oturumu yapıldı; kalan açık sorunlar hakeme bırakılıyor")
        if not any(_JOB_LINE.match(x) for x in lines):
            # aşama kendi kapısında durdu (ör. eksik veri) ya da yapacak iş bulamadı: insan gerekir
            msg = f"{step.stage} aşaması çalışmadı: " + (lines[0] if lines else "çıktı yok")
            _state(con, "stopped", msg)
            out("■ " + msg)
            return "stopped"
        if progress_sig(con) == before:
            stalls[step.stage] += 1
            if step.stage in ("research", "revise", "cards"):
                skip.add(step.stage)
                out(f"  ! {step.stage} ilerleme sağlamadı; bu aşama atlanıp devam ediliyor")
            elif stalls[step.stage] >= 2:
                msg = (f"{step.stage} iki kez üst üste ilerleme sağlamadı; durumu inceleyin (makale status, "
                       "makale issues) ve makale auto ile sürdürün")
                _state(con, "stopped", msg)
                out("■ " + msg)
                return "stopped"
        else:
            stalls[step.stage] = 0
        if step.stage == "research" and research_runs >= RESEARCH_ROUNDS and "research" not in skip:
            skip.add("research")
            out(f"  ! {RESEARCH_ROUNDS} tarama turundan sonra kapsam eşiği hâlâ eksik olabilir; uyarıyla devam "
                "(makale coverage)")
        if step.stage in pause_after:
            with tx(con):
                set_meta(con, "auto_pause", "0")
            _state(con, "paused", f"{step.stage} sonrası duraklama (--pause-after)")
            out(f"⏸ '{step.stage}' bitti, istenen duraklama. İnceleyin; devam: makale auto")
            return "paused"
    _state(con, "stopped", f"adım sınırı ({max_steps})")
    return "stopped"
