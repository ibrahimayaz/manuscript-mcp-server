"""3D ofis gözlemcisi: veritabanını yalnızca okur, durumu doğru çıkarır; demo kipi tüm hattı oynatır."""

import json
import sqlite3
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from makale import ofis
from makale.db import connect, set_meta, tx


def _ro(path):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    return con


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "m.db"
    con = connect(path)
    with tx(con):
        set_meta(con, "title", "Deneme Makalesi")
        set_meta(con, "exp_phase", "build")
        set_meta(con, "round", "1")
        con.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('researcher','research','S1','done')")
        con.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('writer','write_section','S2','claimed')")
        con.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('writer','write_section','S3','open')")
        con.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('verifier','verify','S1','failed')")
        con.execute("INSERT INTO tasks(role, kind, payload, status) VALUES('reviewer1','review','1','open')")
        for tool in ("search_notes", "write_section", "session:write_section"):
            con.execute("INSERT INTO usage(role, tool, in_chars, out_chars) VALUES('writer', ?, 1, 1)", (tool,))
        con.execute("INSERT INTO runs(id, script, status, mode) VALUES('K-0001','train.py','running','pilot')")
    con.close()
    return path


def test_live_state_reads_roles_events_and_run(db):
    con = _ro(db)
    s = ofis.live_state(con, -1)
    assert s["title"] == "Deneme Makalesi" and s["exp_phase"] == "build"
    roles = s["roles"]
    assert roles["writer"]["state"] == "working" and roles["writer"]["task"] == "write_section"
    assert roles["writer"]["queued"] == 1
    assert roles["researcher"]["state"] == "idle" and roles["researcher"]["done"] == 1
    assert roles["verifier"]["state"] == "failed"
    assert roles["reviewer1"]["state"] == "queued"
    assert s["stage"] == "write"
    assert [e["tool"] for e in s["events"]] == ["search_notes", "write_section", "session:write_section"]
    assert all(e["history"] for e in s["events"])  # ilk açılışta geçmiş animasyonsuz gösterilir
    assert s["run"]["mode"] == "pilot" and s["run"]["status"] == "running"
    # imleçten sonra yeni olay yok
    again = ofis.live_state(con, s["cursor"])
    assert again["events"] == []


def test_live_state_never_writes(db):
    con = _ro(db)
    ofis.live_state(con, -1)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("INSERT INTO meta(key, value) VALUES('x','y')")


def test_live_state_empty_database(tmp_path):
    path = tmp_path / "bos.db"
    connect(path).close()
    s = ofis.live_state(_ro(path), -1)
    assert s["cursor"] == 0 and s["events"] == [] and s["run"] is None
    assert set(s["roles"]) == set(ofis.ROLE_ORDER)
    assert all(r["state"] == "idle" for r in s["roles"].values())


def test_demo_plays_whole_pipeline():
    demo = ofis.Demo()
    seen_states, tools, phases, decisions = set(), set(), set(), set()
    for step in demo.script:  # zamanı beklemeden tüm adımları uygula
        if step[1] == "end":
            break
        demo._apply(step)
        for role, r in demo.roles.items():
            seen_states.add((role, r["state"]))
        phases.add(demo.meta["exp_phase"])
        if demo.decision:
            decisions.add(demo.decision["decision"])
    tools = {e["tool"] for e in demo.events}
    assert {"design", "design_review", "build", "review", "main", "done"} <= phases
    assert decisions == {"revizyon", "kabul"}
    assert ("engineer", "working") in seen_states and ("writer", "queued") in seen_states
    assert {"run_script", "submit_review", "submit_decision", "write_cover_letter"} <= tools
    assert all(r["state"] == "idle" for r in demo.roles.values())  # sonunda herkes işini bitirmiş
    s = demo.state(0)
    assert s["mode"] == "demo" and set(s["roles"]) == set(ofis.ROLE_ORDER)


def test_http_endpoints(db):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ofis.make_handler(db, None))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "three" in page and "/api/state" in page
        data = json.loads(urllib.request.urlopen(base + "/api/state?cursor=-1").read())
        assert data["mode"] == "live" and data["roles"]["writer"]["state"] == "working"
    finally:
        srv.shutdown()
        srv.server_close()


def test_log_progress_and_eta(db, tmp_path, monkeypatch):
    app = tmp_path / "uygulama"
    monkeypatch.setenv("MAKALE_APP_DIR", str(app))
    con = _ro(db)
    run = dict(con.execute("SELECT id, mode, status, script, started FROM runs").fetchone())
    t0 = ofis.datetime.strptime(run["started"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ofis.timezone.utc).timestamp()
    # günlük yok, önceki koşu yok: yalnızca geçen süre
    assert ofis.run_eta(con, run, now=t0 + 100) == {"elapsed": 100}
    log = app / ".kosular" / run["id"] / "kosu.log"
    log.parent.mkdir(parents=True)
    log.write_text("[dghfl] 8 iş, 4 işçi\n[dghfl] 1/8 iş bitti\n[ilerleme] 2/8 tohum\n", encoding="utf-8")
    e = ofis.run_eta(con, run, now=t0 + 100)
    assert e["progress"] == [2, 8] and e["eta"] == 300 and e["eta_basis"] == "ilerleme"
    s = ofis.live_state(con, -1)
    assert s["run"]["progress"] == [2, 8] and "eta" in s["run"]


def test_eta_falls_back_to_previous_run(db):
    con = sqlite3.connect(db)
    with tx(con):
        con.execute("INSERT INTO runs(id, script, status, mode, seconds, started) "
                    "VALUES('K-0000','train.py','ok','pilot',600,'2026-01-01 00:00:00')")
    con.close()
    con = _ro(db)
    run = dict(con.execute("SELECT id, mode, status, script, started FROM runs WHERE id='K-0001'").fetchone())
    t0 = ofis.datetime.strptime(run["started"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ofis.timezone.utc).timestamp()
    e = ofis.run_eta(con, run, now=t0 + 200)
    assert e["eta"] == 400 and e["eta_basis"] == "önceki koşu"


def test_sysmon_snapshot_and_nvidia_parse():
    from makale import sysmon
    g = sysmon.parse_nvidia_smi("0, NVIDIA GeForce RTX 3090, 87, 20480, 24576, 71\n1, Tesla, [N/A], 0, 16384, 40\n")
    assert g[0] == {"index": 0, "name": "NVIDIA GeForce RTX 3090", "util": 87.0, "mem_used": 20480.0,
                    "mem_total": 24576.0, "temp": 71.0}
    assert g[1]["util"] is None
    m = sysmon.SysMonitor()
    m.sample()
    m.sample()
    snap = m.snapshot()
    assert snap["ram"] is None or snap["ram"]["total"] > 0
    assert snap["cpu"] is None or 0 <= snap["cpu"] <= 100
    assert len(snap["history"]["cpu"]) == 2


def test_http_state_includes_sys(db):
    class Fake:
        def snapshot(self):
            return {"cpu": 12.0, "gpus": []}

    srv = ThreadingHTTPServer(("127.0.0.1", 0), ofis.make_handler(db, None, Fake()))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/state").read())
        assert data["sys"]["cpu"] == 12.0
    finally:
        srv.shutdown()
        srv.server_close()
