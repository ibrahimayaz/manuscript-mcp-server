"""AI engineer: the app/ folder, recorded runs, publishing to results and role boundaries."""

import importlib.util
import json
import struct
import zlib

import pytest

from manuscript.agents.roles import ROLES
from manuscript.experiment import devices as devices_module
from manuscript.experiment.devices import DeviceManager
from manuscript.experiment.runner import ScriptRunner
from manuscript.experiment.workspace import APP_FOLDER, STYLE_MODULE, AppWorkspace
from manuscript.profiles import article_types
from manuscript.results import ResultsFolder
from manuscript.storage.database import Database


@pytest.fixture
def app(tmp_path, monkeypatch):
    d = tmp_path / "app"
    monkeypatch.setenv("MANUSCRIPT_APP_DIR", str(d))
    return d


@pytest.fixture
def db(tools, tmp_path, app):
    d = Database(tmp_path / "project" / "t.db")
    tools.bind(d, "admin")
    with d.transaction():
        for k, v in (("language", "en"), ("citation_style", "apa"), ("article_type", "research")):
            d.set_meta(k, v)
    tools.set_outline(article_types.outline_template(d))
    AppWorkspace(d).ensure()
    return d


def _png_bytes():
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b""))


SCRIPT = """
import os, sys
from pathlib import Path
out = Path(os.environ["MANUSCRIPT_OUT"])
acc = sum(range(10)) / 100          # computed value
(out / "tables" / "comparison.csv").write_text(f"model,accuracy\\nA,{acc}\\nB,0.31\\n", encoding="utf-8")
(out / "outputs" / "statistics.txt").write_text("t = 4.21, p = 0.001\\n", encoding="utf-8")
(out / "figures" / "curve.png").write_bytes(bytes.fromhex(sys.argv[1]))
(out / "figures" / "curve.pdf").write_bytes(b"%PDF-1.4\\n%%EOF\\n")
(out / "figures" / "curve.csv").write_text("epoch,loss\\n1,0.9\\n2,0.5\\n", encoding="utf-8")
print("accuracy", acc)
"""


def test_run_publishes_outputs_with_provenance(tools, db, app, tmp_path):
    (app / "train.py").write_text(SCRIPT, encoding="utf-8")
    r = ScriptRunner(db).run("train.py", [_png_bytes().hex()], purpose="main experiment", mode="main", force=True)
    assert r.status == "ok", r.log_tail
    b = tmp_path / "results"
    assert (b / "tables" / "comparison.csv").read_text(encoding="utf-8").startswith("model,accuracy")
    assert (b / "outputs" / "statistics.txt").is_file() and (b / "outputs" / "environment.txt").is_file()
    log = (b / "outputs" / "runs" / f"{r.id}.log").read_text(encoding="utf-8")
    assert "accuracy 0.45" in log and "code fingerprint" in log and "main experiment" in log
    row = db.execute("SELECT * FROM runs WHERE id=?", (r.id,)).fetchone()
    assert row["status"] == "ok" and row["code_sha"] and "tables/comparison.csv" in json.loads(row["outputs"])
    # automatic import: the table becomes a manuscript object, PNG+PDF one figure, the figure's data a CSV
    labels = {r["label"]: r for r in db.execute("SELECT label, data_file FROM objects")}
    assert "tbl:tables_comparison" in labels
    figs = [lb for lb in labels if lb.startswith("fig:")]
    assert figs == ["fig:figures_curve"] and labels["fig:figures_curve"]["data_file"]
    assert r.id == "RUN-0001" and "RUN-0001" in tools.list_runs()


def test_failed_run_publishes_nothing(db, app, tmp_path):
    (app / "broken.py").write_text(
        "import os\nopen(os.environ['MANUSCRIPT_OUT'] + '/tables/t.csv','w').write('a,b\\n1,2\\n')\n"
        "raise SystemExit(3)\n", encoding="utf-8")
    runner = ScriptRunner(db)
    r = runner.run("broken.py", mode="main", force=True)
    assert (r.status, r.exit) == ("failed", 3)
    assert not (tmp_path / "results" / "tables" / "t.csv").exists()
    assert "NOT PUBLISHED" in runner.format(r)


def test_timeout_is_recorded(db, app, tmp_path):
    (app / "long.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    r = ScriptRunner(db).run("long.py", timeout=10, force=True)
    assert r.status == "timeout" and "manuscript app run" in r.log_tail


def test_only_scripts_inside_app_dir(db, app, tmp_path):
    (tmp_path / "outside.py").write_text("print(1)", encoding="utf-8")
    with pytest.raises(ValueError, match="inside the app folder"):
        ScriptRunner(db).run("../outside.py")
    (app / "x.sh").write_text("echo 1", encoding="utf-8")
    with pytest.raises(ValueError, match="Supported"):
        ScriptRunner(db).run("x.sh")
    (app / ".venv").mkdir()
    (app / ".venv" / "y.py").write_text("print(1)", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be run"):
        ScriptRunner(db).run(".venv/y.py")


def test_app_code_is_method_source_not_results(tools, db, app):
    (app / "model.py").write_text("lr = 3e-4\nepochs = 50\n", encoding="utf-8")
    (app / "data").mkdir(exist_ok=True)
    (app / "data" / "train.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (app / "summary.csv").write_text("a,b\n1,2\n", encoding="utf-8")   # a table in the code folder is no result
    assert AppWorkspace(db).sync_to_datasets(force=True)
    ds = tools.list_datasets()
    assert f"{APP_FOLDER}/model.py | code" in ds and "train.csv" not in ds and "summary.csv" not in ds
    assert "epochs = 50" in tools.read_dataset(f"{APP_FOLDER}/model.py")
    assert not db.execute("SELECT 1 FROM objects WHERE label LIKE ?", (f"%{APP_FOLDER}%",)).fetchone()
    assert not ResultsFolder(db).has_results()


def test_set_caption_updates_object(tools, db, app, tmp_path):
    (app / "train.py").write_text(SCRIPT, encoding="utf-8")
    ScriptRunner(db).run("train.py", [_png_bytes().hex()], mode="main", force=True)
    tools.bind(db, "engineer")
    assert tools.set_result_caption("figures/curve.png", "Training loss (mean of 5 seeds)") == "ok"
    cap = db.execute("SELECT caption FROM objects WHERE label='fig:figures_curve'").fetchone()["caption"]
    assert cap == "Training loss (mean of 5 seeds)"
    with pytest.raises(ValueError, match="No such file"):
        tools.set_result_caption("figures/missing.png", "x")


def test_experiment_stage_plans_initial_and_requests(tools, db, app, tmp_path):
    from manuscript.agents.orchestrator import plan_stage, run_stage
    jobs = plan_stage(db, "experiment")
    assert [(j.role, j.kind) for j in jobs] == [("engineer", "design")]   # design first, no code
    tools.bind(db, "responder")
    tools.request_experiment("repeat with 5 seeds, report mean ± SD", ref="R1-2")
    jobs = plan_stage(db, "experiment")   # a request arriving before the pipeline ends is folded into the design
    assert len(jobs) == 1 and jobs[0].kind == "design" and "[R1-2]" in jobs[0].prompt
    with db.transaction():
        db.set_meta("exp_phase", "done")
    jobs = plan_stage(db, "experiment")   # after the pipeline the request is a separate task
    assert len(jobs) == 1 and jobs[0].adopted and "[R1-2]" in jobs[0].prompt
    # text stages wait while an experiment is pending
    out = run_stage(db, "revise", dry_run=True)
    assert out[0].startswith("[revise]") and "[R1-2]" in out[-1] and not any("[dry-run]" in x for x in out)


def test_engineer_command_is_sandboxed(db, app):
    from manuscript.agents.claude_cli import ClaudeCommand, ClaudeSession
    from manuscript.agents.jobs import Job
    command = ClaudeCommand(executable="claude")
    session = ClaudeSession(db, command)
    eng = command.build(Job("engineer", "build", APP_FOLDER, "x"), 1.0)
    assert eng[eng.index("--tools") + 1] == "Read,Edit,Write,Glob,Grep"
    assert "Edit(./**)" in eng and "Write(./**)" in eng and "Bash" not in " ".join(eng)
    assert eng[eng.index("--permission-mode") + 1] == "dontAsk"
    assert session._process_options(Job("engineer", "build", "u", "x"))["cwd"] == str(app)
    w = command.build(Job("writer", "write_section", "1", "x"), 1.0)
    assert w[w.index("--tools") + 1] == "" and "--permission-mode" not in w
    assert session._process_options(Job("writer", "write_section", "1", "x")) == {}
    # a multi-line prompt must not reach the command line (claude.CMD cuts it at the newline): it goes to stdin
    job = Job("engineer", "design", APP_FOLDER, "GOAL: a\nDATA: b", task_id=7)
    assert "\n" not in " ".join(command.build(job, 1.0)) and "DATA: b" in command.prompt(job)


def test_role_boundaries():
    eng = set(ROLES["engineer"].tools)
    assert {"run_script", "set_result_caption", "get_app_status"} <= eng
    assert not eng & {"write_section", "apply_patch", "add_note", "add_table", "revise_for_comment", "get_reviews"}
    assert "request_experiment" in ROLES["responder"].tools and "request_experiment" in ROLES["editor"].tools
    assert "create_task" not in ROLES["editor"].tools
    assert "list_runs" in ROLES["writer"].tools
    assert not ROLES["writer"].builtin_tools


def test_diagram_backend_is_opt_in(tools, db, app, monkeypatch):
    monkeypatch.delenv("MANUSCRIPT_DIAGRAM_BACKEND", raising=False)
    (app / "method.md").write_text("Encoder -> attention -> classifier", encoding="utf-8")
    assert "is off" in tools.draw_diagram("method.md", "Method", "architecture")


def test_style_helper_writes_tables_without_matplotlib(db, tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("paper_style", AppWorkspace(db).root / STYLE_MODULE)
    ps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ps)
    monkeypatch.setenv("MANUSCRIPT_OUT", str(tmp_path / "out"))
    p = ps.save_table([{"model": "A", "f1": 0.81234}, {"model": "B", "f1": 0.7}], "result", decimals=3)
    assert p.read_text(encoding="utf-8").splitlines() == ["model,f1", "A,0.812", "B,0.700"]
    p = ps.save_table({"epoch": [1, 2], "loss": [0.5, 0.25]}, "curve")
    assert p.read_text(encoding="utf-8").splitlines()[2] == "2,0.25"
    with pytest.raises(ValueError):
        ps.save_table([], "empty")
    assert ps.write_output("stat", "t = 1.2").read_text(encoding="utf-8") == "t = 1.2\n"
    monkeypatch.setenv("MANUSCRIPT_MODE", "pilot")
    assert ps.config(smoke={"n": 1}, pilot={"n": 2}, main={"n": 3}) == {"n": 2}
    monkeypatch.setenv("MANUSCRIPT_GPUS", "0,3")
    monkeypatch.setenv("MANUSCRIPT_GPU_WORKERS", "2")
    monkeypatch.setenv("MANUSCRIPT_CPU_WORKERS", "1")
    assert ps.workers() == ["cuda:0", "cuda:0", "cuda:1", "cuda:1", "cpu"]


def test_gpu_selection_reaches_script(db, app, monkeypatch):
    (app / "gpu.py").write_text("import os\nprint('GPU', os.environ.get('CUDA_VISIBLE_DEVICES'), "
                                "os.environ.get('MANUSCRIPT_GPU'))\n", encoding="utf-8")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    devices = DeviceManager(db)
    assert devices.selection().gpu == "0"                                   # default
    assert "GPU 0 0" in ScriptRunner(db).run("gpu.py", mode="main", force=True).log_tail
    monkeypatch.setattr(devices_module, "gpu_count", lambda: 4)
    devices.save(gpus="2")
    assert "GPU 2 2" in ScriptRunner(db).run("gpu.py", mode="main", force=True).log_tail
    devices.save(gpus="CPU")    # GPUs are not hidden (torch crashes on Windows); scripts check MANUSCRIPT_GPU
    assert "GPU None cpu" in ScriptRunner(db).run("gpu.py", mode="main", force=True).log_tail
    for bad in ("4", "x", "-1"):
        with pytest.raises(ValueError):
            devices.save(gpus=bad)
    assert devices.selection().gpu == "cpu"


def test_device_choice_and_prompt(db, app, monkeypatch):
    monkeypatch.setattr(devices_module, "gpu_count", lambda: 4)
    monkeypatch.setattr(devices_module, "gpu_usage", lambda: "GPU0: 5%")
    monkeypatch.setattr(devices_module, "cpu_load", lambda: "10%")
    devices = DeviceManager(db)
    assert not devices.selection().chosen
    devices.save("0,3", gpu_workers=2, cpu_workers=4, cpu_threads=4)
    d = devices.selection()
    assert (d.gpus, d.gpu_workers, d.cpu_workers, d.cpu_threads, d.chosen) == (["0", "3"], 2, 4, 4, True)
    (app / "env.py").write_text("import os\nprint('ENV', *[os.environ.get(k) for k in ('CUDA_VISIBLE_DEVICES', "
                                "'MANUSCRIPT_GPUS', 'MANUSCRIPT_GPU_WORKERS', 'MANUSCRIPT_CPU_WORKERS', "
                                "'MANUSCRIPT_CPU_THREADS')])\n", encoding="utf-8")
    assert "ENV 0,3 0,3 2 4 4" in ScriptRunner(db).run("env.py", mode="main", force=True).log_tail
    for bad in ("0,0", "0,9", "a,1"):
        with pytest.raises(ValueError):
            devices.save(bad)
    # interactive: an invalid answer is asked again, an empty answer keeps the current value
    answers = iter(["gpu", "1,9", "1", "", "y"])
    said = []
    devices.prompt(ask=lambda _: next(answers), out=said.append)
    assert devices.selection().gpus == ["1"] and devices.selection().cpu_workers == 0
    assert any("4 GPU" in x for x in said) and any("GPU0: 5%" in x for x in said)
    answers = iter(["cpu", "6", "8", "y"])
    devices.prompt(ask=lambda _: next(answers), out=said.append)
    d = devices.selection()
    assert d.gpus == [] and d.cpu_workers == 6 and d.cpu_threads == 8
