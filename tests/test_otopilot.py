"""Otopilot: sıradaki aşamayı durumdan seçer, sormadan yürütür; duraklatma, maliyet tavanı, ilerlemesizlik ve
kullanıcı yönlendirmesi (guide)."""

import pytest

from makale import litscope, orchestrator, otopilot, tools
from makale.__main__ import main
from makale.db import connect, get_meta, set_meta, tx


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    with tx(c):
        set_meta(c, "title", "Test")
        set_meta(c, "brief", "Amaç: deneme")
        set_meta(c, "article_type", "review")   # deney hattı yok
        set_meta(c, "min_notes", "0")           # kapsam eşiği testleri yavaşlatmasın
    litscope.set_scope(c, 2015, 2025, None)
    with tx(c):
        set_meta(c, "max_refs", "60")
    return c


def _stages(con, **kw):
    return otopilot.next_step(con, **kw).stage


def fake_runner(log, effects=None):
    """Her aşamanın sonucunu veritabanında taklit eder (gerçek ajan yok)."""
    def run(con, stage, **kw):
        log.append(stage)
        if effects and stage in effects:
            res = effects[stage](con)
            if res is not None:
                return res
        rnd = int(get_meta(con, "round", "1") or 1)
        with tx(con):
            if stage == "plan":
                pass
            elif stage == "write":
                con.execute("UPDATE sections SET text='Metin '||id, status='draft', version=version+1")
            elif stage == "cards":
                con.execute("UPDATE sections SET card='kart'")
            elif stage == "verify":
                con.execute("UPDATE sections SET status='checked' WHERE status='draft'")
            elif stage == "review":
                for r in ("reviewer1", "reviewer2"):
                    con.execute("INSERT INTO reviews(round, reviewer, decision, summary, raw) VALUES(?,?,?,?,?)",
                                (rnd, r, "küçük revizyon" if rnd == 1 else "kabul", "s", "{}"))
            elif stage == "decide":
                dec = "küçük revizyon" if rnd == 1 else "kabul"
                con.execute("INSERT INTO decisions(round, decision, summary) VALUES(?,?,?)", (rnd, dec, "s"))
                if rnd == 1:
                    set_meta(con, "round", "2")
                    con.execute("INSERT INTO issues(id, section_id, origin, round, severity, kind, text) "
                                "VALUES('R1-1','1','reviewer1',1,'major','icerik','eksik')")
            elif stage == "revise":
                con.execute("UPDATE issues SET status='answered' WHERE status='open'")
                con.execute("UPDATE sections SET text=text||' (revize)', status='draft', version=version+1 "
                            "WHERE id='1'")
            elif stage == "abstract":
                set_meta(con, "abstract", "Özet")
        if stage == "plan":
            tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Discussion"}])
        if stage == "abstract":
            with tx(con):
                set_meta(con, "abstract_basis", tools._body_hash())
        return [f"#1 role/{stage} x: exit 0"]
    return run


def test_stops_when_user_setting_missing(tmp_path):
    c = connect(tmp_path / "bos.db")
    tools.bind(c, "admin")
    st = otopilot.next_step(c)
    assert st.stage is None and "literatür kapsamı" in st.reason


def test_full_pipeline_runs_without_asking(con):
    log, lines = [], []
    res = otopilot.run(con, runner=fake_runner(log), out=lines.append)
    assert res == "done"
    assert log == ["plan", "write", "cards", "verify", "review", "decide",          # tur 1 → küçük revizyon
                   "revise", "cards", "verify", "review", "decide",                # tur 2 → kabul
                   "abstract", "copyedit"]
    assert get_meta(con, "auto_state") == "done"
    # özet sınırları seçilmemişti: sormadan tipin varsayılanı kaydedildi
    assert get_meta(con, "abstract_words") and get_meta(con, "keywords_range") == "3-5"
    assert "makale export" in lines[-1] and "makale submission" in lines[-1]   # dergi seçilmedi: kapak atlandı


def test_research_type_starts_experiment_only_after_literature(con):
    with tx(con):
        set_meta(con, "article_type", "research")
    tools.set_outline([{"id": "1", "title": "Intro"}, {"id": "4", "title": "Results", "kind": "results"}])
    assert otopilot.needs_experiment(con)
    st = otopilot.next_step(con)
    assert st.stage is None and "Deney hattı başlayamıyor" in st.reason and "literatür notu" in st.reason


def test_verifier_issues_go_to_revise_before_review(con):
    tools.set_outline([{"id": "1", "title": "Intro"}])
    with tx(con):
        con.execute("UPDATE sections SET text='x', status='draft', card='k'")
        set_meta(con, "auto_cards_sig", otopilot.text_sig(con))
        con.execute("INSERT INTO issues(id, section_id, origin, round, severity, kind, text) "
                    "VALUES('V-1','1','verifier',1,'major','atif','kaynaksız iddia')")
    assert _stages(con) == "revise"
    assert _stages(con, skip={"revise"}) == "review"   # revizyon tavanı dolduysa açık sorun hakeme kalır


def test_pause_stops_between_stages(con):
    def pause(c):
        otopilot.request_pause(c)
    log = []
    res = otopilot.run(con, runner=fake_runner(log, {"plan": pause}), out=lambda s: None)
    assert res == "paused" and log == ["plan"]
    assert get_meta(con, "auto_state") == "paused"
    # devam: kaldığı yerden (plan tekrar edilmez)
    log2 = []
    assert otopilot.run(con, runner=fake_runner(log2), out=lambda s: None) == "done"
    assert log2[0] == "write"


def test_pause_after_option(con):
    log = []
    res = otopilot.run(con, runner=fake_runner(log), pause_after=("verify",), out=lambda s: None)
    assert res == "paused" and log == ["plan", "write", "cards", "verify"]


def test_stops_when_no_progress(con):
    log, lines = [], []
    noop = {"write": lambda c: ["#9 writer/write_section 1: exit 1"]}   # oturum açıldı ama hiçbir şey değişmedi
    res = otopilot.run(con, runner=fake_runner(log, noop), out=lines.append)
    assert res == "stopped" and log == ["plan", "write", "write"]
    assert "ilerleme sağlamadı" in lines[-1]


def test_stops_when_stage_gate_blocks(con):
    blocked = {"write": lambda c: ["[write] Deney hattı bitmedi (aşama: build)"]}
    lines = []
    res = otopilot.run(con, runner=fake_runner([], blocked), out=lines.append)
    assert res == "stopped" and "Deney hattı bitmedi" in lines[-1]


def test_stops_at_cost_ceiling(con):
    def costly(c):
        with tx(c):
            c.execute("INSERT INTO usage(role, tool, in_chars, out_chars, cost_usd) VALUES('planner','session:plan',0,0,2.5)")
    log, lines = [], []
    res = otopilot.run(con, max_cost=2.0, runner=fake_runner(log, {"plan": costly}), out=lines.append)
    assert res == "stopped" and log == ["plan"] and "tavan" in lines[-1]


def test_guidance_is_added_to_stage_prompts(con):
    with tx(con):
        con.execute("INSERT INTO guidance(stage, text) VALUES('', 'Kısa cümleler kullan')")
        con.execute("INSERT INTO guidance(stage, text, once) VALUES('plan', 'Bölüm sayısı en fazla 6', 1)")
        con.execute("INSERT INTO guidance(stage, text) VALUES('write', 'Yalnız yazara')")
    out = orchestrator.run_stage(con, "plan")   # dry-run
    assert out[0].startswith("[dry-run] planner")
    assert "KULLANICI YÖNLENDİRMESİ" in out[0] and "Kısa cümleler" in out[0] and "en fazla 6" in out[0]
    assert "Yalnız yazara" not in out[0]
    # dry-run tek seferlik yönlendirmeyi tüketmez
    assert con.execute("SELECT active FROM guidance WHERE once=1").fetchone()["active"] == 1


def test_cli_guide_and_next(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "init", "--title", "T", "--years", "2015-2025", "--access", "journals", "--max-refs", "60"])
    capsys.readouterr()
    main(["--db", db, "guide", "Edilgen çatı kullanma", "--stage", "write"])
    out = capsys.readouterr().out
    assert "#1 eklendi" in out and "[write] Edilgen" in out
    main(["--db", db, "guide", "--remove", "1"])
    assert "kaldırıldı" in capsys.readouterr().out
    main(["--db", db, "auto", "--next"])
    assert "Sıradaki adım: plan" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="Bilinmeyen aşama"):
        main(["--db", db, "guide", "x", "--stage", "yok"])
