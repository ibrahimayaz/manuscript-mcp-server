"""Deney hattı: tasarım → duman → pilot → hakem (kod + pilot + yeterlilik) → düzeltme → ... (≤2 tur) → ana eğitim."""

import json

import pytest

from makale import articletype, deney, tools, uygulama
from makale.db import connect, set_meta, tx

SCRIPT = """
import os
from pathlib import Path
mode = os.environ["MAKALE_MODE"]
epochs = {"smoke": 1, "pilot": 3, "main": 10}[mode]
acc = 0.5 + 0.04 * epochs
out = Path(os.environ["MAKALE_OUT"])
(out / "tablolar" / "sonuc.csv").write_text(f"model,dogruluk\\nA,{acc:.2f}\\n", encoding="utf-8")
print("mod", mode, "dogruluk", acc)
"""

DESIGN = """# Yöntem tasarımı
## Literatürdeki boşluk
Mevcut yöntemler küçük veri setlerinde kararsız sonuç veriyor [N-0001]; bu çalışma bunu ele alıyor.
## Önerilen yöntem ve gerekçe
Düzenlileştirilmiş öğrenme; küçük veride varyansı düşürdüğü için seçildi.
## Karşılaştırma yöntemleri (baseline)
Lojistik regresyon ve standart sinir ağı, literatürdeki yaygın temeller.
## Veri ve ön işleme
Tabakalı %70/15/15 bölme; ölçekleme yalnızca eğitim kümesine uydurulur.
## Değerlendirme: metrikler ve istatistiksel test
Doğruluk ve F1, beş tohum, eşleştirilmiş t-testi ve Holm düzeltmesi.
## Planlanan tablolar ve şekiller
Tablo: yöntem karşılaştırması (ortalama ± SS). Şekil: öğrenme eğrisi.
## Koşu yapılandırmaları (duman / pilot / ana)
duman: 1 epoch, 64 örnek; pilot: 3 epoch; ana: 10 epoch, beş tohum.
"""


def review(verdict, issues=(), suf=("yeterli", "yeterli")):
    return json.dumps({"verdict": verdict, "summary": "özet",
                       "sufficiency": {"tablolar": suf[0], "sekiller": suf[1], "eksikler": []},
                       "issues": [dict(severity=s, kind=k, file="egit.py", text=t, suggestion="öneri")
                                  for s, k, t in issues]}, ensure_ascii=False)


@pytest.fixture
def con(tmp_path, monkeypatch):
    app = tmp_path / "uygulama"
    monkeypatch.setenv("MAKALE_APP_DIR", str(app))
    c = connect(tmp_path / "proje" / "t.db")
    tools.bind(c, "admin")
    with tx(c):
        for k, v in (("language", "tr"), ("citation_style", "apa"), ("article_type", "research"),
                     ("exp_phase", "build"), ("exp_cycle", "1")):
            set_meta(c, k, v)
        c.execute("INSERT INTO sources(id, title) VALUES('S-001', 'Kaynak')")
        c.execute("INSERT INTO notes(id, source_id, claim, quote, verified) VALUES('N-0001','S-001','iddia','alıntı',1)")
    tools.set_outline(articletype.outline_template(c))
    uygulama.ensure_app_dir(c)
    (app / "egit.py").write_text(SCRIPT, encoding="utf-8")
    return c


def run(con, mode):
    r = uygulama.run_script(con, "egit.py", mode=mode, by_role="engineer")
    assert r["status"] == "ok", r["log_tail"]
    return r


def test_design_gate_requires_literature_grounded_design(con):
    probs = deney.design_problems(con)
    assert any("Literatürdeki boşluk" in p for p in probs)          # şablon boş
    with pytest.raises(ValueError, match="tasarım belgesi"):
        uygulama.run_script(con, "egit.py", mode="smoke")
    d = uygulama.app_dir(con) / deney.DESIGN_FILE
    d.write_text(DESIGN.replace("[N-0001]", ""), encoding="utf-8")
    assert any("[N-xxxx]" in p for p in deney.design_problems(con))  # not varken boşluk notlara dayanmalı
    d.write_text(DESIGN.replace("N-0001", "N-0099"), encoding="utf-8")
    assert any("bilinmeyen not" in p for p in deney.design_problems(con))
    d.write_text(DESIGN, encoding="utf-8")
    assert deney.design_problems(con) == []


def test_order_smoke_pilot_main_and_pilot_not_published(con, tmp_path):
    (uygulama.app_dir(con) / deney.DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    with pytest.raises(ValueError, match="duman testi yok"):
        uygulama.run_script(con, "egit.py", mode="pilot")
    run(con, "smoke")
    p = run(con, "pilot")
    assert "AKTARILMAZ" in uygulama.format_run(p, con)
    assert not (tmp_path / "bulgular" / "tablolar" / "sonuc.csv").exists()   # pilot bulgu değildir
    assert deney.phase(con) == "review"                                      # pilot → hakeme
    with pytest.raises(ValueError, match="hakem döngüsü bitmedi"):
        uygulama.run_script(con, "egit.py", mode="main")
    # kod değişirse duman testi yeniden gerekir
    (uygulama.app_dir(con) / "egit.py").write_text(SCRIPT + "\n# değişti\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duman testi yok"):
        uygulama.run_script(con, "egit.py", mode="pilot")


def test_full_loop_two_cycles_then_main(con, tmp_path):
    from makale.orchestrator import plan_stage, run_stage
    app = uygulama.app_dir(con)
    (app / deney.DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    assert [j.kind for j in plan_stage(con, "experiment")] == ["build"]
    run(con, "smoke"); run(con, "pilot")
    assert run_stage(con, "write", dry_run=True)[0].startswith("[write] Deney hattı bitmedi")

    # Tur 1: iki hakem paket alır ve inceler
    jobs = plan_stage(con, "experiment")
    assert sorted(j.role for j in jobs) == ["reviewer1", "reviewer2"] and jobs[0].kind == "code_review"
    tools.bind(con, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "PİLOT" in pkg and "Literatürdeki boşluk" in pkg and "egit.py" in pkg and "dogruluk" in pkg
    assert "mode = os.environ" in tools.read_app_file("egit.py")
    with pytest.raises(ValueError, match="Major sorun varken"):
        tools.submit_code_review(review("ana_egitime_gec", [("major", "veri", "sızıntı")]))
    tools.submit_code_review(review("duzeltme_gerekli", [("major", "veri", "Ölçekleme tüm veriye uydurulmuş.")]))
    tools.bind(con, "reviewer2")
    with pytest.raises(ValueError, match="yeterlilik"):
        tools.submit_code_review(review("duzeltme_gerekli", [("minor", "kod", "x")], suf=("eksik", "yeterli")))
    tools.submit_code_review(review("duzeltme_gerekli", [("major", "yeterlilik", "Ablation tablosu yok.")],
                                    suf=("eksik", "yeterli")))
    assert deney.advance(con) == "fix" and [j.kind for j in plan_stage(con, "experiment")] == ["fix"]

    # Mühendis düzeltir ve yanıtlar; kod değiştiği için duman + pilot gerekir
    tools.bind(con, "engineer")
    assert "KR1-1" in tools.get_code_issues() and "KR2-1" in tools.get_code_issues()
    with pytest.raises(ValueError, match="20 kelimelik"):
        tools.respond_code_issue("KR2-1", "Gerek yok.", "declined")
    tools.respond_code_issue("KR1-1", "egit.py: ölçekleme yalnızca eğitim kümesine uyduruluyor.", "fixed")
    tools.respond_code_issue("KR2-1", "egit.py: ablation koşusu ve tablosu eklendi.", "fixed")
    (app / "egit.py").write_text(SCRIPT + "\n# ölçekleme düzeltildi, ablation\n", encoding="utf-8")
    assert deney.advance(con) == "fix"          # pilot eski kodla: yeterli değil
    run(con, "smoke"); run(con, "pilot")
    assert deney.phase(con) == "review" and deney.cycle(con) == 2

    # Tur 2: hakem önceki maddeleri, yanıtları ve kod farkını görür
    tools.bind(con, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "KR1-1" in pkg and "fixed" in pkg and "ölçekleme düzeltildi" in pkg
    tools.submit_code_review(review("duzeltme_gerekli", [("minor", "istatistik", "Holm düzeltmesini raporla.")]))
    tools.bind(con, "reviewer2")
    tools.submit_code_review(review("ana_egitime_gec"))
    assert deney.advance(con) == "fix"
    tools.bind(con, "engineer")
    tools.respond_code_issue("KR1-2", "egit.py: düzeltilmiş p değerleri çıktıya eklendi.", "fixed")
    (app / "egit.py").write_text(SCRIPT + "\n# holm\n", encoding="utf-8")
    run(con, "smoke"); run(con, "pilot")
    assert deney.phase(con) == "main"           # 2. tur sonrası yeni hakem turu yok (en fazla 2)

    tools.bind(con, "responder")
    tools.request_experiment("Erken gelen istek")      # ana eğitimden önce açılan istek tasarıma dahil
    m = run(con, "main")
    assert (tmp_path / "bulgular" / "tablolar" / "sonuc.csv").read_text(encoding="utf-8") == "model,dogruluk\nA,0.90\n"
    assert deney.phase(con) == "done" and m["mode"] == "main"
    assert not con.execute("SELECT 1 FROM tasks WHERE role='engineer' AND status='open'").fetchone()
    assert not run_stage(con, "write", dry_run=True)[0].startswith("[write] Deney hattı bitmedi")


def test_approval_without_issues_goes_straight_to_main(con):
    (uygulama.app_dir(con) / deney.DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    run(con, "smoke"); run(con, "pilot")
    for r in ("reviewer1", "reviewer2"):
        tools.bind(con, r)
        tools.submit_code_review(review("ana_egitime_gec"))
    assert deney.advance(con) == "main"
    tools.bind(con, "reviewer1")
    with pytest.raises(ValueError, match="kod incelemesi yok"):
        tools.submit_code_review(review("ana_egitime_gec"))


def test_main_run_by_orchestrator_without_timeout_then_engineer_captions(con, tmp_path, monkeypatch):
    from makale import orchestrator
    (uygulama.app_dir(con) / deney.DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    run(con, "smoke"); run(con, "pilot")
    for r in ("reviewer1", "reviewer2"):
        tools.bind(con, r)
        tools.submit_code_review(review("ana_egitime_gec"))
    with tx(con):  # önceki ajan denemesi MCP sınırına takılmıştı: yeniden ajana verilmez
        con.execute("INSERT INTO runs(id, script, status, mode, seconds, code_sha) "
                    "VALUES('K-0099','egit.py','timeout','main',1800,?)", (uygulama.code_sha(con),))
    assert deney.advance(con) == "main"
    assert "süre sınırı yok" in orchestrator.run_stage(con, "experiment", dry_run=True)[0]
    # paylaşımlı makine: cihaz seçilmeden (terminal yokken soramaz) ana eğitim başlamaz
    out = orchestrator.run_stage(con, "experiment", dry_run=False)
    assert len(out) == 1 and "cihazı seçin" in out[0] and deney.phase(con) == "main"
    monkeypatch.setattr(uygulama, "gpu_count", lambda: 4)
    uygulama.set_devices(con, "cpu", cpu_workers=2)
    timeouts, real = [], uygulama.subprocess.run

    def spy(*a, **k):
        timeouts.append(k.get("timeout"))
        return real(*a, **k)
    monkeypatch.setattr(uygulama.subprocess, "run", spy)
    jobs_run = []
    monkeypatch.setattr(orchestrator, "_run_one", lambda c, j, b: jobs_run.append(j) or f"#1 {j.role}/{j.kind} x: exit 0")
    out = orchestrator.run_stage(con, "experiment", dry_run=False)
    assert timeouts[0] is None                  # ana eğitim süre sınırsız
    main = con.execute("SELECT * FROM runs WHERE mode='main' AND status='ok'").fetchone()
    assert main is not None and main["by_role"] == "orchestrator"
    assert any(f"Ana eğitim {main['id']} bitti" in x for x in out) and deney.phase(con) == "done"
    assert [j.kind for j in jobs_run] == ["main"] and "set_result_caption" in jobs_run[0].prompt
    assert "ÇALIŞTIRMA" in jobs_run[0].prompt


def test_minor_only_fix_then_main_without_rereview(con):
    (uygulama.app_dir(con) / deney.DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    run(con, "smoke"); run(con, "pilot")
    tools.bind(con, "reviewer1")
    tools.submit_code_review(review("ana_egitime_gec", [("minor", "kod", "Değişken adı belirsiz.")]))
    tools.bind(con, "reviewer2")
    tools.submit_code_review(review("ana_egitime_gec"))
    assert deney.advance(con) == "fix"
    tools.bind(con, "engineer")
    tools.respond_code_issue("KR1-1", "Değişken adı yeniden adlandırılmadı çünkü kodda tek yerde ve anlamı yorum "
                                      "satırında açıkça tanımlandı; değişiklik çıktıyı etkilemez ve okunurluk yeterli.",
                             "declined")
    assert deney.advance(con) == "main"   # kod değişmedi: mevcut pilot geçerli; onay vardı → yeniden inceleme yok


def test_engineer_and_reviewer_tools():
    from makale.roles import ROLES
    eng = set(ROLES["engineer"]["tools"])
    assert {"search_notes", "get_notes", "get_code_issues", "respond_code_issue"} <= eng
    assert "submit_code_review" not in eng
    for r in ("reviewer1", "reviewer2"):
        assert {"get_code_review_package", "read_app_file", "submit_code_review"} <= set(ROLES[r]["tools"])
        assert "run_script" not in ROLES[r]["tools"] and "get_outline" not in ROLES[r]["tools"]


def _design_review(verdict, issues=()):
    return json.dumps({"verdict": verdict, "summary": "tasarım",
                       "sufficiency": {"tablolar": "yeterli", "sekiller": "yeterli", "eksikler": []},
                       "issues": [dict(severity=s, kind=k, file="TASARIM.md", text=t, suggestion="öneri")
                                  for s, k, t in issues]}, ensure_ascii=False)


def test_design_review_before_coding(con):
    from makale.orchestrator import plan_stage
    with tx(con):
        con.execute("DELETE FROM meta WHERE key IN ('exp_phase', 'exp_cycle')")
    app = uygulama.app_dir(con)
    assert deney.phase(con) == "design" and [j.kind for j in plan_stage(con, "experiment")] == ["design"]
    (app / deney.DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    assert deney.advance(con) == "design_review"
    with pytest.raises(ValueError, match="tasarım hakem incelemesi bitmedi"):   # kod tasarım onayından önce koşmaz
        uygulama.run_script(con, "egit.py", mode="smoke")
    jobs = plan_stage(con, "experiment")
    assert sorted(j.role for j in jobs) == ["reviewer1", "reviewer2"] and jobs[0].kind == "design_review"

    tools.bind(con, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "TASARIM İNCELEMESİ" in pkg and "N-0001: iddia" in pkg and "PİLOT" not in pkg
    with pytest.raises(ValueError, match="kodlamaya_gec"):
        tools.submit_code_review(_design_review("ana_egitime_gec"))
    with pytest.raises(ValueError, match="Major sorun varken"):
        tools.submit_code_review(_design_review("kodlamaya_gec", [("major", "yontem", "x")]))
    tools.submit_code_review(_design_review("duzeltme_gerekli", [("major", "veri", "Test kümesi ayrılmamış.")]))
    assert [j.role for j in plan_stage(con, "experiment")] == ["reviewer2"]   # raporu gelen hakeme oturum açılmaz
    tools.bind(con, "reviewer2")
    tools.submit_code_review(_design_review("kodlamaya_gec"))
    assert deney.advance(con) == "build" and deney.cycle(con) == 1
    job = plan_stage(con, "experiment")[0]
    assert job.kind == "build" and "tasarım incelemesinin maddelerini" in job.prompt

    # Açık tasarım maddesi varken duman + pilot hattı kod incelemesine taşımaz
    run(con, "smoke"); run(con, "pilot")
    assert deney.phase(con) == "build"
    tools.bind(con, "engineer")
    assert "Tasarım incelemesi" in tools.get_code_issues() and "KR1-1" in tools.get_code_issues()
    tools.respond_code_issue("KR1-1", "TASARIM.md: %15 test kümesi en başta ayrıldı.", "fixed")
    assert deney.advance(con) == "review" and deney.cycle(con) == 1
    tools.bind(con, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "PİLOT" in pkg and "Tasarım incelemesindeki maddelerin" in pkg and "KR1-1" in pkg


def test_design_gap_needs_notes_even_without_any(con):
    with tx(con):
        con.execute("DELETE FROM notes")
    (uygulama.app_dir(con) / deney.DESIGN_FILE).write_text(DESIGN.replace("[N-0001]", ""), encoding="utf-8")
    assert any("literatür notu yok" in p for p in deney.design_problems(con))


def test_experiment_requires_plan_literature_and_topic(con):
    from makale.orchestrator import run_stage
    with tx(con):
        con.execute("DELETE FROM meta WHERE key IN ('exp_phase', 'exp_cycle')")
        con.execute("UPDATE notes SET verified=0")
    msg = run_stage(con, "experiment")[0]
    assert "brief yok" in msg and "doğrulanmış literatür notu yok" in msg and "Amaç" in msg
    tools.set_brief(brief="Küçük veride kararlı öğrenme.")
    with tx(con):
        con.execute("UPDATE notes SET verified=1")
    g = uygulama.app_dir(con) / "GOREV.md"
    g.write_text(g.read_text(encoding="utf-8").replace(
        "## Amaç\n", "## Amaç\nX veri setinde düzenlileştirilmiş modeli eğit ve temellerle karşılaştır.\n"),
        encoding="utf-8")
    assert run_stage(con, "experiment")[0].startswith("[dry-run] engineer")
