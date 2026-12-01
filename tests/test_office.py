"""3D office observer: reads the database without writing, derives the state correctly; demo mode plays the
whole pipeline."""

import json
import sqlite3
import threading
import urllib.request
from datetime import datetime, timezone

import pytest

from manuscript.office import system_monitor
from manuscript.office.demo import DemoScenario
from manuscript.experiment.workspace import RUN_LOG_NAME
from manuscript.office.live import LiveStateReader, LiveStateSource, RunEtaEstimator, read_only_connection
from manuscript.office.server import OfficeServer
from manuscript.office.snapshot import ROLE_ORDER
from manuscript.storage.database import Database


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "m.db"
    with Database(path) as d, d.transaction():
        d.set_meta("title", "Test Manuscript")
        d.set_meta("exp_phase", "build")
        d.set_meta("round", "1")
        d.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('researcher','research','S1','done')")
        d.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('writer','write_section','S2','claimed')")
        d.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('writer','write_section','S3','open')")
        d.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('verifier','verify','S1','failed')")
        d.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('reviewer1','review','1','open')")
        for tool in ("search_notes", "write_section", "session:write_section"):
            d.execute("INSERT INTO usage(role, tool, in_chars, out_chars) VALUES('writer', ?, 1, 1)", (tool,))
        d.execute("INSERT INTO runs(id, script, status, mode) VALUES('RUN-0001','train.py','running','pilot')")
    return path


def _reader(conn, runs_dir=None):
    return LiveStateReader(conn, RunEtaEstimator(runs_dir))


def _started(run) -> float:
    return datetime.strptime(run["started"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


def test_live_state_reads_roles_events_and_run(db):
    with read_only_connection(db) as conn:
        s = _reader(conn).snapshot(-1)
        assert s["title"] == "Test Manuscript" and s["exp_phase"] == "build"
        roles = s["roles"]
        assert roles["writer"]["state"] == "working" and roles["writer"]["task"] == "write_section"
        assert roles["writer"]["queued"] == 1
        assert roles["researcher"]["state"] == "idle" and roles["researcher"]["done"] == 1
        assert roles["verifier"]["state"] == "failed"
        assert roles["reviewer1"]["state"] == "queued"
        assert s["stage"] == "write"
        assert [e["tool"] for e in s["events"]] == ["search_notes", "write_section", "session:write_section"]
        assert all(e["history"] for e in s["events"])  # history is shown without animation on first load
        assert s["run"]["mode"] == "pilot" and s["run"]["status"] == "running"
        # no new events after the cursor
        assert _reader(conn).snapshot(s["cursor"])["events"] == []


def test_live_state_never_writes(db):
    with read_only_connection(db) as conn:
        _reader(conn).snapshot(-1)
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO meta(key, value) VALUES('x','y')")


def test_live_state_empty_database(tmp_path):
    path = tmp_path / "empty.db"
    Database(path).close()
    s = LiveStateSource(path, None).state(-1)
    assert s["cursor"] == 0 and s["events"] == [] and s["run"] is None
    assert set(s["roles"]) == set(ROLE_ORDER)
    assert all(r["state"] == "idle" for r in s["roles"].values())


def test_demo_plays_whole_pipeline():
    demo = DemoScenario()
    seen_states, phases, decisions = set(), set(), set()
    for step in demo.script:  # apply every step without waiting
        if step.action == "end":
            break
        demo.apply(step)
        for role, r in demo.roles.items():
            seen_states.add((role, r["state"]))
        phases.add(demo.meta["exp_phase"])
        if demo.decision:
            decisions.add(demo.decision["decision"])
    tools = {e["tool"] for e in demo.events}
    assert {"design", "design_review", "build", "review", "main", "done"} <= phases
    assert decisions == {"major revision", "accept"}
    assert ("engineer", "working") in seen_states and ("writer", "queued") in seen_states
    assert {"run_script", "submit_review", "submit_decision", "write_cover_letter"} <= tools
    assert all(r["state"] == "idle" for r in demo.roles.values())  # everyone finished at the end
    s = demo.state(0)
    assert s["mode"] == "demo" and set(s["roles"]) == set(ROLE_ORDER)
    assert set(s["experiment"]) == set(_reader_experiment_keys()) and s["experiment"]["cycle"] == 1
    writes = [e for e in demo.script if e.action == "claim" and e.args[1] == "write_section"]
    assert [e.args[2] for e in writes] == ["S2", "S3", "S4", "S1"]      # body -> discussion -> introduction
    assert ("humanizer", "working") in seen_states


def _reader_experiment_keys():
    return ("phase", "cycle", "last_cycle", "engineer_rounds", "round_limit", "needs_approval")


def test_live_state_shows_engineer_rounds_and_pending_main_approval(db):
    with Database(db) as d, d.transaction():
        d.set_meta("exp_sessions:build:1", "2")
    with read_only_connection(db) as conn:
        ex = _reader(conn).snapshot(-1)["experiment"]
    assert (ex["engineer_rounds"], ex["round_limit"], ex["needs_approval"]) == (2, 3, False)
    with Database(db) as d, d.transaction():
        d.set_meta("exp_phase", "main")
        d.set_meta("exp_cycle", "2")
        d.execute("INSERT INTO code_issues(id, cycle, reviewer, severity, kind, text) "
                  "VALUES('CR1-2', 2, 'reviewer1', 'major', 'data', 'leak')")
    with read_only_connection(db) as conn:
        ex = _reader(conn).snapshot(-1)["experiment"]
    assert ex["needs_approval"] and ex["round_limit"] == 0 and (ex["cycle"], ex["last_cycle"]) == (2, 2)
    with Database(db) as d, d.transaction():
        d.set_meta("exp_main_approved", "2")
    with read_only_connection(db) as conn:
        assert not _reader(conn).snapshot(-1)["experiment"]["needs_approval"]


def _start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.url.rstrip("/")


def test_http_endpoints(db):
    srv = OfficeServer(LiveStateSource(db, None), port=0)
    base = _start(srv)
    try:
        page = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "three" in page and "/api/state" in page
        data = json.loads(urllib.request.urlopen(base + "/api/state?cursor=-1").read())
        assert data["mode"] == "live" and data["roles"]["writer"]["state"] == "working"
    finally:
        srv.shutdown()
        srv.server_close()


def test_log_progress_and_eta(db, tmp_path):
    runs_dir = tmp_path / "app" / ".runs"
    eta = RunEtaEstimator(runs_dir)
    with read_only_connection(db) as conn:
        run = dict(conn.execute("SELECT id, mode, status, script, started FROM runs").fetchone())
        t0 = _started(run)
        # no log, no previous run: elapsed time only
        assert eta.estimate(conn, run, now=t0 + 100) == {"elapsed": 100}
        log = runs_dir / run["id"] / RUN_LOG_NAME
        log.parent.mkdir(parents=True)
        log.write_text("[exp] 8 jobs, 4 workers\n[exp] 1/8 jobs done\n[progress] 2/8 seeds\n", encoding="utf-8")
        e = eta.estimate(conn, run, now=t0 + 100)
        assert e["progress"] == [2, 8] and e["eta"] == 300 and e["eta_basis"] == "progress"
        s = LiveStateReader(conn, eta).snapshot(-1)
        assert s["run"]["progress"] == [2, 8] and "eta" in s["run"]


def test_eta_falls_back_to_previous_run(db):
    with Database(db) as d, d.transaction():
        d.execute("INSERT INTO runs(id, script, status, mode, seconds, started) "
                  "VALUES('RUN-0000','train.py','ok','pilot',600,'2026-01-01 00:00:00')")
    with read_only_connection(db) as conn:
        run = dict(conn.execute("SELECT id, mode, status, script, started FROM runs WHERE id='RUN-0001'").fetchone())
        e = RunEtaEstimator(None).estimate(conn, run, now=_started(run) + 200)
    assert e["eta"] == 400 and e["eta_basis"] == "previous_run"


def test_system_monitor_snapshot_and_nvidia_parse():
    g = system_monitor.parse_nvidia_smi("0, NVIDIA GeForce RTX 3090, 87, 20480, 24576, 71\n1, Tesla, [N/A], 0, 16384, 40\n")
    assert g[0] == {"index": 0, "name": "NVIDIA GeForce RTX 3090", "util": 87.0, "mem_used": 20480.0,
                    "mem_total": 24576.0, "temp": 71.0}
    assert g[1]["util"] is None
    m = system_monitor.SystemMonitor()
    m.sample()
    m.sample()
    snap = m.snapshot()
    assert snap["ram"] is None or snap["ram"]["total"] > 0
    assert snap["cpu"] is None or 0 <= snap["cpu"] <= 100
    assert len(snap["history"]["cpu"]) == 2


def test_http_state_includes_sys(db):
    class FakeMonitor:
        def snapshot(self):
            return {"cpu": 12.0, "gpus": []}

    srv = OfficeServer(LiveStateSource(db, None), FakeMonitor(), port=0)
    base = _start(srv)
    try:
        data = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert data["sys"]["cpu"] == 12.0
    finally:
        srv.shutdown()
        srv.server_close()
