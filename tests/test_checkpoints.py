"""Surviving a shutdown: paper_style saves finished jobs and loop states; the runner gives a run the same checkpoint
folder until it succeeds and marks runs whose process died as interrupted."""

import os

import pytest

from manuscript.experiment.app_template import paper_style as ps
from manuscript.experiment.runner import RunLedger, ScriptRunner
from manuscript.experiment.workspace import AppWorkspace
from manuscript.storage.database import Database

CALLS: list[str] = []


def square(x):
    CALLS.append(f"square{x}")
    return x * x


def fails_once(x):
    CALLS.append(f"fails{x}")
    if not os.environ.get("CKPT_TEST_FIXED"):
        raise RuntimeError("power cut")
    return -x


def resumable_loop(n):
    """A long loop that saves its state every step and resumes from it."""
    st = ps.load_state("loop", {"i": 0, "acc": []})
    for i in range(st["i"], n):
        CALLS.append(f"step{i}")
        st["acc"].append(i)
        st["i"] = i + 1
        ps.save_state("loop", st)
        if i == 1 and not os.environ.get("CKPT_TEST_FIXED"):
            raise RuntimeError("power cut")
    return sum(st["acc"])


@pytest.fixture
def checkpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUSCRIPT_CHECKPOINT", str(tmp_path / "ckpt"))
    for var in ("MANUSCRIPT_GPUS", "MANUSCRIPT_CPU_WORKERS", "CKPT_TEST_FIXED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ps, "workers", lambda: ["cpu"])
    CALLS.clear()
    return tmp_path / "ckpt"


def test_finished_jobs_are_not_rerun_after_a_crash(checkpoint, monkeypatch, capsys):
    jobs = [("a", square, (2,)), ("b", fails_once, (5,)), ("c", square, (3,))]
    with pytest.raises(RuntimeError, match="power cut"):
        ps.run_jobs(jobs)
    assert CALLS == ["square2", "fails5"]
    monkeypatch.setenv("CKPT_TEST_FIXED", "1")
    CALLS.clear()
    assert ps.run_jobs(jobs) == [4, -5, 9]
    assert CALLS == ["fails5", "square3"]                       # job 'a' came from the checkpoint
    assert "1 restored from the checkpoint" in capsys.readouterr().out
    with pytest.raises(ValueError, match="unique"):
        ps.run_jobs([("a", square, (1,)), ("a", square, (2,))])


def test_a_long_job_resumes_from_its_saved_state(checkpoint, monkeypatch):
    with pytest.raises(RuntimeError):
        ps.run_jobs([("train", resumable_loop, (4,))])
    assert CALLS == ["step0", "step1"]
    monkeypatch.setenv("CKPT_TEST_FIXED", "1")
    CALLS.clear()
    assert ps.run_jobs([("train", resumable_loop, (4,))]) == [0 + 1 + 2 + 3]
    assert CALLS == ["step2", "step3"]                           # continued after the saved step
    assert not any((checkpoint / "states").iterdir())            # a finished job drops its states


RESUMING_SCRIPT = """
import os, sys
from pathlib import Path
saved = Path(os.environ["MANUSCRIPT_CHECKPOINT"]) / "half.txt"
if not saved.exists():
    saved.write_text("first half done", encoding="utf-8")
    sys.exit(3)                     # the machine stopped here
print("resumed after:", saved.read_text(encoding="utf-8"))
"""


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUSCRIPT_APP_DIR", str(tmp_path / "app"))
    d = Database(tmp_path / "project" / "t.db")
    AppWorkspace(d).ensure()
    (tmp_path / "app" / "train.py").write_text(RESUMING_SCRIPT, encoding="utf-8")
    return d


def test_runner_resumes_in_the_same_checkpoint_until_success(db, tmp_path):
    runner = ScriptRunner(db)
    first = runner.run("train.py", mode="smoke", force=True)
    ws = AppWorkspace(db)
    folder = ws.checkpoint_dir("smoke", "train.py", [])
    assert first.status == "failed" and (folder / "half.txt").is_file()   # the saved work survives the failure
    second = runner.run("train.py", mode="smoke", force=True)
    assert second.ok and "resuming: 1 saved files" in second.log_tail and "first half done" in second.log_tail
    assert not folder.exists()                                           # success removes the checkpoint
    (tmp_path / "app" / "train.py").write_text(RESUMING_SCRIPT + "\n# changed\n", encoding="utf-8")
    assert ws.checkpoint_dir("smoke", "train.py", []) != folder          # changed code starts fresh
    assert ws.checkpoint_dir("smoke", "train.py", ["--seeds", "5"]) != ws.checkpoint_dir("smoke", "train.py", [])


def test_runs_of_a_dead_process_become_interrupted(db):
    with db.transaction():
        db.execute("INSERT INTO runs(id, script, status, mode, pid) VALUES('RUN-0001', 'train.py', 'running', "
                   "'main', 999999999)")
        db.execute("INSERT INTO runs(id, script, status, mode, pid) VALUES('RUN-0002', 'train.py', 'running', "
                   "'main', ?)", (os.getpid(),))
    assert RunLedger(db).mark_interrupted() == ["RUN-0001"]
    status = dict(db.execute("SELECT id, status FROM runs").fetchall())
    assert status == {"RUN-0001": "interrupted", "RUN-0002": "running"}


def test_parallel_workers_save_each_finished_job(checkpoint, monkeypatch):
    monkeypatch.setattr(ps, "workers", lambda: ["cpu", "cpu"])
    jobs = [(f"sq{i}", square, (i,)) for i in range(4)]
    assert ps.run_jobs(jobs) == [0, 1, 4, 9]
    assert len(list((checkpoint / "jobs").glob("*.pkl"))) == 4
    CALLS.clear()
    assert ps.run_jobs(jobs) == [0, 1, 4, 9] and CALLS == []     # everything restored, nothing rerun


# ───────────── Data preparation: resumable download, prepare runs ─────────────

def _serve(tmp_path, payload: bytes, honour_range: bool):
    """A tiny HTTP server that honours (or ignores) Range requests."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            rng = self.headers.get("Range")
            if rng and honour_range:
                start = int(rng.split("=")[1].split("-")[0])
                body, code = payload[start:], 206
            else:
                body, code = payload, 200
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/data.bin"


@pytest.mark.parametrize("honour_range", [True, False])
def test_download_resumes_a_cut_file_and_checks_the_sum(tmp_path, honour_range):
    import hashlib
    payload = bytes(range(256)) * 5000
    srv, url = _serve(tmp_path, payload, honour_range)
    try:
        folder = tmp_path / "data"
        folder.mkdir()
        (folder / "data.bin.part").write_bytes(payload[:300_000])         # cut by a shutdown
        path = ps.download(url, sha256=hashlib.sha256(payload).hexdigest(), folder=str(folder))
        assert path.read_bytes() == payload and not (folder / "data.bin.part").exists()
        assert ps.download(url, folder=str(folder)) == path                # finished: not downloaded again
        with pytest.raises(ValueError, match="Checksum"):
            ps.download(url, name="other.bin", sha256="0" * 64, folder=str(folder))
        assert not (folder / "other.bin").exists()
    finally:
        srv.shutdown()


def test_extract_unpacks_once(tmp_path):
    import zipfile
    archive = tmp_path / "set.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("a.csv", "x\n1\n")
    dest = ps.extract(archive)
    assert (dest / "a.csv").read_text() == "x\n1\n" and dest == tmp_path / "set"
    (dest / "a.csv").write_text("changed")
    assert ps.extract(archive) == dest and (dest / "a.csv").read_text() == "changed"   # not unpacked again


def test_prepare_run_waits_for_the_design_review(db):
    from manuscript.experiment.pipeline import ExperimentPipeline
    with db.transaction():
        db.set_meta("exp_phase", "design")
    with pytest.raises(ValueError, match="design review not finished"):
        ScriptRunner(db).run("train.py", mode="prepare")
    with db.transaction():
        db.set_meta("exp_phase", "build")
    assert ExperimentPipeline(db).gate_problems("prepare") == []
