"""Autopilot: picks the next stage from the state and runs it without asking; pause, cost ceiling, no progress and
user guidance (guide)."""

import pytest

from manuscript.agents.autopilot import Autopilot, needs_experiment
from manuscript.agents.orchestrator import run_stage
from manuscript.cli.main import main
from manuscript.mcp_server.tools import Toolbox
from manuscript.profiles import literature_scope
from manuscript.publishing.freshness import body_hash
from manuscript.storage.database import Database


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    with d.transaction():
        d.set_meta("title", "Test")
        d.set_meta("brief", "Goal: trial")
        d.set_meta("article_type", "review")   # no experiment pipeline
        d.set_meta("min_notes", "0")           # keep the coverage threshold from slowing the tests
    literature_scope.save_scope(d, 2015, 2025, None)
    with d.transaction():
        d.set_meta("max_refs", "60")
    return d


def _stage(db, skip=None):
    return Autopilot(db).next_step(skip).stage


def _run(db, runner, **kw):
    kw.setdefault("out", lambda s: None)
    return Autopilot(db, runner=runner, **kw).run()


def fake_runner(log, effects=None):
    """Simulates each stage's result in the database (no real agent)."""
    def run(db, stage, **kw):
        log.append(stage)
        if effects and stage in effects:
            res = effects[stage](db)
            if res is not None:
                return res
        rnd = int(db.get_meta("round", "1") or 1)
        with db.transaction():
            if stage == "write":
                db.execute("UPDATE sections SET text='Text '||id, status='draft', version=version+1")
            elif stage == "cards":
                db.execute("UPDATE sections SET card='card', card_version=version WHERE text!=''")
            elif stage == "verify":
                db.execute("UPDATE sections SET status='checked' WHERE status='draft'")
            elif stage == "review":
                for r in ("reviewer1", "reviewer2"):
                    db.execute("INSERT INTO reviews(round, reviewer, decision, summary, raw) VALUES(?,?,?,?,?)",
                               (rnd, r, "minor revision" if rnd == 1 else "accept", "s", "{}"))
            elif stage == "decide":
                dec = "minor revision" if rnd == 1 else "accept"
                db.execute("INSERT INTO decisions(round, decision, summary) VALUES(?,?,?)", (rnd, dec, "s"))
                if rnd == 1:
                    db.set_meta("round", "2")
                    db.execute("INSERT INTO issues(id, section_id, origin, round, severity, kind, text) "
                               "VALUES('R1-1','1','reviewer1',1,'major','content','missing')")
            elif stage == "revise":
                db.execute("UPDATE issues SET status='answered' WHERE status='open'")
                db.execute("UPDATE sections SET text=text||' (revised)', status='draft', version=version+1 "
                           "WHERE id='1'")
            elif stage == "abstract":
                db.set_meta("abstract", "Abstract")
        if stage == "plan":
            Toolbox(db).set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Discussion"}])
        if stage == "abstract":
            with db.transaction():
                db.set_meta("abstract_basis", body_hash(db))
        return [f"#1 role/{stage} x: exit 0"]
    return run


def test_stops_when_user_setting_missing(tmp_path):
    d = Database(tmp_path / "empty.db")
    st = Autopilot(d).next_step()
    assert st.stage is None and "literature scope" in st.reason


def test_full_pipeline_runs_without_asking(db):
    log, lines = [], []
    res = _run(db, fake_runner(log), out=lines.append)
    assert res == "done"
    assert log == ["plan", "write", "verify", "cards", "review", "decide",          # round 1 -> minor revision
                   "revise", "verify", "cards", "review", "decide",                # round 2 -> accept
                   "abstract", "humanize", "copyedit"]
    assert db.get_meta("auto_state") == "done"
    # abstract limits were not chosen: the type defaults were saved without asking
    assert db.get_meta("abstract_words") and db.get_meta("keywords_range") == "3-5"
    assert "manuscript export" in lines[-1] and "manuscript submission" in lines[-1]   # no journal: cover skipped


def test_research_type_starts_experiment_only_after_literature(db):
    with db.transaction():
        db.set_meta("article_type", "research")
    Toolbox(db).set_outline([{"id": "1", "title": "Intro"}, {"id": "4", "title": "Results", "kind": "results"}])
    assert needs_experiment(db)
    st = Autopilot(db).next_step()
    assert st.stage is None and "experiment pipeline cannot start" in st.reason and "literature note" in st.reason


def test_verifier_issues_go_to_revise_before_review(db):
    Toolbox(db).set_outline([{"id": "1", "title": "Intro"}])
    with db.transaction():
        db.execute("UPDATE sections SET text='x', status='draft', card='k', version=1, card_version=1")
        db.execute("INSERT INTO issues(id, section_id, origin, round, severity, kind, text) "
                   "VALUES('V-1','1','verifier',1,'major','citation','unsourced claim')")
    assert _stage(db) == "revise"
    assert _stage(db, skip={"revise"}) == "review"   # revision cap reached: open issues are left to the reviewers


def test_pause_stops_between_stages(db):
    def pause(d):
        Autopilot(d).request_pause()
    log = []
    res = _run(db, fake_runner(log, {"plan": pause}))
    assert res == "paused" and log == ["plan"]
    assert db.get_meta("auto_state") == "paused"
    # resume: from where it stopped (plan is not repeated)
    log2 = []
    assert _run(db, fake_runner(log2)) == "done"
    assert log2[0] == "write"


def test_pause_after_option(db):
    log = []
    res = _run(db, fake_runner(log), pause_after=("verify",))
    assert res == "paused" and log == ["plan", "write", "verify"]


def test_stops_when_no_progress(db):
    log, lines = [], []
    noop = {"write": lambda d: ["#9 writer/write_section 1: exit 1"]}   # a session ran but nothing changed
    res = _run(db, fake_runner(log, noop), out=lines.append)
    assert res == "stopped" and log == ["plan", "write", "write"]
    assert "made no progress" in lines[-1]


def test_stops_when_stage_gate_blocks(db):
    blocked = {"write": lambda d: ["[write] The experiment pipeline has not finished (phase: build)"]}
    lines = []
    res = _run(db, fake_runner([], blocked), out=lines.append)
    assert res == "stopped" and "pipeline has not finished" in lines[-1]


def test_stops_at_cost_ceiling(db):
    def costly(d):
        with d.transaction():
            d.execute("INSERT INTO usage(role, tool, in_chars, out_chars, cost_usd) "
                      "VALUES('planner','session:plan',0,0,2.5)")
    log, lines = [], []
    res = _run(db, fake_runner(log, {"plan": costly}), max_cost=2.0, out=lines.append)
    assert res == "stopped" and log == ["plan"] and "ceiling" in lines[-1]


def test_guidance_is_added_to_stage_prompts(db):
    with db.transaction():
        db.execute("INSERT INTO guidance(stage, text) VALUES('', 'Use short sentences')")
        db.execute("INSERT INTO guidance(stage, text, once) VALUES('plan', 'At most 6 sections', 1)")
        db.execute("INSERT INTO guidance(stage, text) VALUES('write', 'Writer only')")
    out = run_stage(db, "plan")   # dry run
    assert out[0].startswith("[dry-run] planner")
    assert "USER GUIDANCE" in out[0] and "short sentences" in out[0] and "At most 6" in out[0]
    assert "Writer only" not in out[0]
    # a dry run does not use up one-time guidance
    assert db.execute("SELECT active FROM guidance WHERE once=1").fetchone()["active"] == 1


def test_cli_guide_and_next(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = str(tmp_path / "c.db")
    main(["--db", path, "init", "--title", "T", "--years", "2015-2025", "--access", "journals", "--max-refs", "60"])
    capsys.readouterr()
    main(["--db", path, "guide", "Avoid the passive voice", "--stage", "write"])
    out = capsys.readouterr().out
    assert "#1" in out and "[write] Avoid" in out
    main(["--db", path, "guide", "--remove", "1"])
    assert "#1" in capsys.readouterr().out
    main(["--db", path, "auto", "--next"])
    assert ": plan: " in capsys.readouterr().out
    with pytest.raises(SystemExit, match="Unknown stage"):
        main(["--db", path, "guide", "x", "--stage", "yok"])


def _write_wave(db):
    """Writes only the sections of the next writing wave (like the real write stage)."""
    from manuscript.agents.planning import next_writing_wave
    ids = [s["id"] for s in next_writing_wave(db.execute("SELECT * FROM sections").fetchall())]
    with db.transaction():
        db.executemany("UPDATE sections SET text='Text '||id, status='draft', version=version+1 WHERE id=?",
                       [(i,) for i in ids])
    return [f"#1 writer/write x: exit 0"]


def test_sections_are_written_in_waves_with_cards_between(db):
    def plan(d):
        Toolbox(d).set_outline([{"id": "1", "title": "Introduction", "kind": "introduction"},
                                {"id": "2", "title": "Method", "kind": "methods"},
                                {"id": "3", "title": "Discussion", "kind": "discussion"}])
        return ["#1 planner/plan x: exit 0"]
    log = []
    assert _run(db, fake_runner(log, {"plan": plan, "write": _write_wave})) == "done"
    assert log[:8] == ["plan", "write", "cards", "write", "cards", "write", "verify", "cards"]
    assert [s for s in run_stage(db, "write") if "[dry-run]" in s] == []


def test_last_round_revision_is_made_before_the_round_limit_stops(db):
    Toolbox(db).set_outline([{"id": "1", "title": "Intro"}])
    with db.transaction():
        db.execute("UPDATE sections SET text='x', status='checked', version=1, card='k', card_version=1")
        db.execute("INSERT INTO decisions(round, decision, summary) VALUES(3, 'minor revision', 's')")
        db.set_meta("round", "4")
        db.execute("INSERT INTO issues(id, section_id, origin, round, severity, kind, text) "
                   "VALUES('R1-9','1','reviewer1',3,'minor','content','clarify')")
    log, lines = [], []
    assert _run(db, fake_runner(log), out=lines.append) == "stopped"
    assert log == ["revise", "verify", "cards"] and "round limit reached (3)" in lines[-1]


def test_open_issues_at_accept_are_revised_before_the_abstract(db):
    Toolbox(db).set_outline([{"id": "1", "title": "Intro"}])
    with db.transaction():
        db.execute("UPDATE sections SET text='x', status='checked', version=1, card='k', card_version=1")
        db.execute("INSERT INTO reviews(round, reviewer, decision, summary, raw) VALUES(1, 'reviewer1', 'accept', "
                   "'s', '{}')")
        db.execute("INSERT INTO decisions(round, decision, summary) VALUES(1, 'accept', 's')")
        db.execute("INSERT INTO issues(id, section_id, origin, round, severity, kind, text) "
                   "VALUES('R1-1','1','reviewer1',1,'minor','style','typo')")
    log = []
    assert _run(db, fake_runner(log)) == "done"
    assert log == ["revise", "verify", "abstract", "humanize", "copyedit"]


def test_a_session_that_only_records_its_task_is_no_progress(db):
    def task_only(d):
        with d.transaction():
            d.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('writer', 'write_section', '1', 'done')")
        return ["#9 writer/write_section 1: exit 0"]
    log = []
    assert _run(db, fake_runner(log, {"write": task_only})) == "stopped" and log == ["plan", "write", "write"]
