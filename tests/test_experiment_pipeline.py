"""Experiment pipeline: design -> smoke -> pilot -> review (code + pilot + sufficiency) -> fix -> ... (<=2 cycles) -> main."""

import json

import pytest

from manuscript.agents.claude_cli import ClaudeSession
from manuscript.experiment import devices as devices_module
from manuscript.experiment import runner as runner_module
from manuscript.experiment.devices import DeviceManager
from manuscript.experiment.documents import DESIGN_FILE, DESIGN_SECTIONS, TASK_FILE, TASK_GOAL_HEADING
from manuscript.experiment.pipeline import MAX_ENGINEER_SESSIONS, ExperimentPipeline, Phase
from manuscript.experiment.runner import ScriptRunner
from manuscript.experiment.workspace import AppWorkspace
from manuscript.profiles import article_types
from manuscript.storage.database import Database

SCRIPT = """
import os
from pathlib import Path
mode = os.environ["MANUSCRIPT_MODE"]
epochs = {"smoke": 1, "pilot": 3, "main": 10}[mode]
acc = 0.5 + 0.04 * epochs
out = Path(os.environ["MANUSCRIPT_OUT"])
(out / "tables" / "result.csv").write_text(f"model,accuracy\\nA,{acc:.2f}\\n", encoding="utf-8")
print("mode", mode, "accuracy", acc)
"""

DESIGN = f"""# Method design
## {DESIGN_SECTIONS[0]}
Existing methods give unstable results on small datasets [N-0001]; this study addresses that.
## {DESIGN_SECTIONS[1]}
Regularised learning; chosen because it lowers the variance on small data.
## {DESIGN_SECTIONS[2]}
Logistic regression and a standard neural network, common baselines in the literature.
## {DESIGN_SECTIONS[3]}
Stratified 70/15/15 split; scaling is fitted on the training set only.
## {DESIGN_SECTIONS[4]}
Accuracy and F1, five seeds, paired t-test with Holm correction.
## {DESIGN_SECTIONS[5]}
Table: method comparison (mean ± SD). Figure: learning curve.
## {DESIGN_SECTIONS[6]}
smoke: 1 epoch, 64 samples; pilot: 3 epochs; main: 10 epochs, five seeds.
"""


def review(verdict, issues=(), suf=("sufficient", "sufficient")):
    return json.dumps({"verdict": verdict, "summary": "summary",
                       "sufficiency": {"tables": suf[0], "figures": suf[1], "missing": []},
                       "issues": [dict(severity=s, kind=k, file="train.py", text=t, suggestion="suggestion")
                                  for s, k, t in issues]})


@pytest.fixture
def db(tools, tmp_path, monkeypatch):
    app = tmp_path / "app"
    monkeypatch.setenv("MANUSCRIPT_APP_DIR", str(app))
    d = Database(tmp_path / "project" / "t.db")
    tools.bind(d, "admin")
    with d.transaction():
        for k, v in (("language", "en"), ("citation_style", "apa"), ("article_type", "research"),
                     ("exp_phase", "build"), ("exp_cycle", "1")):
            d.set_meta(k, v)
        d.execute("INSERT INTO sources(id, title) VALUES('S-001', 'Source')")
        d.execute("INSERT INTO notes(id, source_id, claim, quote, verified) VALUES('N-0001','S-001','claim','quote',1)")
    tools.set_outline(article_types.outline_template(d))
    AppWorkspace(d).ensure()
    (app / "train.py").write_text(SCRIPT, encoding="utf-8")
    return d


def pipeline(db) -> ExperimentPipeline:
    return ExperimentPipeline(db)


def design_path(db):
    return AppWorkspace(db).root / DESIGN_FILE


def run(db, mode):
    r = ScriptRunner(db).run("train.py", mode=mode, by_role="engineer")
    assert r.status == "ok", r.log_tail
    return r


def test_design_gate_requires_literature_grounded_design(db):
    probs = pipeline(db).design_problems()
    assert any(DESIGN_SECTIONS[0] in p for p in probs)          # empty template
    with pytest.raises(ValueError, match="design document"):
        ScriptRunner(db).run("train.py", mode="smoke")
    d = design_path(db)
    d.write_text(DESIGN.replace("[N-0001]", ""), encoding="utf-8")
    assert any("[N-xxxx]" in p for p in pipeline(db).design_problems())  # with notes, the gap must cite them
    d.write_text(DESIGN.replace("N-0001", "N-0099"), encoding="utf-8")
    assert any("unknown note" in p for p in pipeline(db).design_problems())
    d.write_text(DESIGN, encoding="utf-8")
    assert pipeline(db).design_problems() == []


def test_order_smoke_pilot_main_and_pilot_not_published(db, tmp_path):
    design_path(db).write_text(DESIGN, encoding="utf-8")
    with pytest.raises(ValueError, match="no successful smoke test"):
        ScriptRunner(db).run("train.py", mode="pilot")
    run(db, "smoke")
    p = run(db, "pilot")
    assert "NOT PUBLISHED" in ScriptRunner(db).format(p)
    assert not (tmp_path / "results" / "tables" / "result.csv").exists()   # a pilot is not a result
    assert pipeline(db).phase == Phase.REVIEW                                # pilot -> reviewers
    with pytest.raises(ValueError, match="review loop not finished"):
        ScriptRunner(db).run("train.py", mode="main")
    # changed code needs a new smoke test
    (AppWorkspace(db).root / "train.py").write_text(SCRIPT + "\n# changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no successful smoke test"):
        ScriptRunner(db).run("train.py", mode="pilot")


def test_full_loop_two_cycles_then_main(tools, db, tmp_path):
    from manuscript.agents.orchestrator import plan_stage, run_stage
    app = AppWorkspace(db).root
    (app / DESIGN_FILE).write_text(DESIGN, encoding="utf-8")
    assert [j.kind for j in plan_stage(db, "experiment")] == ["build"]
    run(db, "smoke"); run(db, "pilot")
    blocked = run_stage(db, "write", dry_run=True)[0]
    assert blocked.startswith("[write]") and pipeline(db).next_step() in blocked

    # Cycle 1: both reviewers get the package and review
    jobs = plan_stage(db, "experiment")
    assert sorted(j.role for j in jobs) == ["reviewer1", "reviewer2"] and jobs[0].kind == "code_review"
    tools.bind(db, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "PILOT" in pkg and DESIGN_SECTIONS[0] in pkg and "train.py" in pkg and "accuracy" in pkg
    assert "mode = os.environ" in tools.read_app_file("train.py")
    with pytest.raises(ValueError, match="major issue"):
        tools.submit_code_review(review("proceed_to_main", [("major", "data", "leakage")]))
    tools.submit_code_review(review("needs_fixes", [("major", "data", "Scaling is fitted on all data.")]))
    tools.bind(db, "reviewer2")
    with pytest.raises(ValueError, match="sufficiency"):
        tools.submit_code_review(review("needs_fixes", [("minor", "code", "x")], suf=("insufficient", "sufficient")))
    tools.submit_code_review(review("needs_fixes", [("major", "sufficiency", "No ablation table.")],
                                    suf=("insufficient", "sufficient")))
    assert pipeline(db).advance() == Phase.FIX and [j.kind for j in plan_stage(db, "experiment")] == ["fix"]

    # The engineer fixes and answers; the code changed, so smoke + pilot are needed
    tools.bind(db, "engineer")
    assert "CR1-1" in tools.get_code_issues() and "CR2-1" in tools.get_code_issues()
    with pytest.raises(ValueError, match="at least 20 words"):
        tools.respond_code_issue("CR2-1", "Not needed.", "declined")
    tools.respond_code_issue("CR1-1", "train.py: scaling is now fitted on the training set only.", "fixed")
    tools.respond_code_issue("CR2-1", "train.py: added the ablation run and its table.", "fixed")
    (app / "train.py").write_text(SCRIPT + "\n# scaling fixed, ablation\n", encoding="utf-8")
    assert pipeline(db).advance() == Phase.FIX          # the pilot ran with old code: not enough
    run(db, "smoke"); run(db, "pilot")
    assert pipeline(db).phase == Phase.REVIEW and pipeline(db).cycle == 2

    # Cycle 2: the reviewer sees the previous issues, the answers and the code diff
    tools.bind(db, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "CR1-1" in pkg and "fixed" in pkg and "scaling fixed" in pkg
    tools.submit_code_review(review("needs_fixes", [("minor", "statistics", "Report the Holm correction.")]))
    tools.bind(db, "reviewer2")
    tools.submit_code_review(review("proceed_to_main"))
    assert pipeline(db).advance() == Phase.FIX
    tools.bind(db, "engineer")
    tools.respond_code_issue("CR1-2", "train.py: corrected p values are added to the output.", "fixed")
    (app / "train.py").write_text(SCRIPT + "\n# holm\n", encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    assert pipeline(db).phase == Phase.MAIN           # no new review cycle after cycle 2 (at most 2)

    tools.bind(db, "responder")
    tools.request_experiment("Early request")          # a request opened before the main training is folded in
    m = run(db, "main")
    assert (tmp_path / "results" / "tables" / "result.csv").read_text(encoding="utf-8") == "model,accuracy\nA,0.90\n"
    assert pipeline(db).phase == Phase.DONE and m.mode == "main"
    assert not db.execute("SELECT 1 FROM tasks WHERE role='engineer' AND status='open'").fetchone()
    assert pipeline(db).next_step() not in run_stage(db, "write", dry_run=True)[0]


def test_approval_without_issues_goes_straight_to_main(tools, db):
    design_path(db).write_text(DESIGN, encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    for r in ("reviewer1", "reviewer2"):
        tools.bind(db, r)
        tools.submit_code_review(review("proceed_to_main"))
    assert pipeline(db).advance() == Phase.MAIN
    tools.bind(db, "reviewer1")
    with pytest.raises(ValueError, match="No code review"):
        tools.submit_code_review(review("proceed_to_main"))


def test_main_run_by_orchestrator_without_timeout_then_engineer_captions(tools, db, tmp_path, monkeypatch):
    from manuscript.agents import orchestrator
    design_path(db).write_text(DESIGN, encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    for r in ("reviewer1", "reviewer2"):
        tools.bind(db, r)
        tools.submit_code_review(review("proceed_to_main"))
    with db.transaction():  # an earlier agent attempt hit the MCP limit: not given to an agent again
        db.execute("INSERT INTO runs(id, script, status, mode, seconds, code_sha) "
                   "VALUES('RUN-0099','train.py','timeout','main',1800,?)", (AppWorkspace(db).code_sha(),))
    assert pipeline(db).advance() == Phase.MAIN
    dry = orchestrator.run_stage(db, "experiment", dry_run=True)[0]
    assert dry.startswith("[dry-run]") and "train.py" in dry
    # shared machine: no main training before devices are chosen (cannot ask without a terminal)
    out = orchestrator.run_stage(db, "experiment", dry_run=False)
    assert len(out) == 1 and pipeline(db).phase == Phase.MAIN
    assert not db.execute("SELECT 1 FROM runs WHERE mode='main' AND status='ok'").fetchone()
    monkeypatch.setattr(devices_module, "gpu_count", lambda: 4)
    DeviceManager(db).save("cpu", cpu_workers=2)
    timeouts, real = [], runner_module.subprocess.run

    def spy(*a, **k):
        timeouts.append(k.get("timeout"))
        return real(*a, **k)
    monkeypatch.setattr(runner_module.subprocess, "run", spy)
    jobs_run = []
    monkeypatch.setattr(ClaudeSession, "run", lambda self, j, b: jobs_run.append(j) or f"#1 {j.role}/{j.kind} x: exit 0")
    out = orchestrator.run_stage(db, "experiment", dry_run=False)
    assert timeouts[0] is None                  # the main training has no time limit
    main = db.execute("SELECT * FROM runs WHERE mode='main' AND status='ok'").fetchone()
    assert main is not None and main["by_role"] == "orchestrator"
    assert any(main["id"] in x for x in out) and pipeline(db).phase == Phase.DONE
    assert [j.kind for j in jobs_run] == ["main"] and "set_result_caption" in jobs_run[0].prompt
    assert main["id"] in jobs_run[0].prompt


def test_minor_only_fix_then_main_without_rereview(tools, db):
    design_path(db).write_text(DESIGN, encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    tools.bind(db, "reviewer1")
    tools.submit_code_review(review("proceed_to_main", [("minor", "code", "Unclear variable name.")]))
    tools.bind(db, "reviewer2")
    tools.submit_code_review(review("proceed_to_main"))
    assert pipeline(db).advance() == Phase.FIX
    tools.bind(db, "engineer")
    tools.respond_code_issue("CR1-1", "The variable was not renamed because it is used in a single place and its "
                                      "meaning is defined in a comment; the change would not affect the output.",
                             "declined")
    assert pipeline(db).advance() == Phase.MAIN   # code unchanged: the pilot holds; approved -> no re-review


def test_engineer_and_reviewer_tools():
    from manuscript.agents.roles import ROLES
    eng = set(ROLES["engineer"].tools)
    assert {"search_notes", "get_notes", "get_code_issues", "respond_code_issue"} <= eng
    assert "submit_code_review" not in eng
    for r in ("reviewer1", "reviewer2"):
        assert {"get_code_review_package", "read_app_file", "submit_code_review"} <= set(ROLES[r].tools)
        assert "run_script" not in ROLES[r].tools and "get_outline" not in ROLES[r].tools


def _design_review(verdict, issues=()):
    return json.dumps({"verdict": verdict, "summary": "design",
                       "sufficiency": {"tables": "sufficient", "figures": "sufficient", "missing": []},
                       "issues": [dict(severity=s, kind=k, file=DESIGN_FILE, text=t, suggestion="suggestion")
                                  for s, k, t in issues]})


def test_design_review_before_coding(tools, db):
    from manuscript.agents.orchestrator import plan_stage
    with db.transaction():
        db.execute("DELETE FROM meta WHERE key IN ('exp_phase', 'exp_cycle')")
    assert pipeline(db).phase == Phase.DESIGN and [j.kind for j in plan_stage(db, "experiment")] == ["design"]
    design_path(db).write_text(DESIGN, encoding="utf-8")
    assert pipeline(db).advance() == Phase.DESIGN_REVIEW
    with pytest.raises(ValueError, match="design review not finished"):   # no code runs before design approval
        ScriptRunner(db).run("train.py", mode="smoke")
    jobs = plan_stage(db, "experiment")
    assert sorted(j.role for j in jobs) == ["reviewer1", "reviewer2"] and jobs[0].kind == "design_review"

    tools.bind(db, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "DESIGN REVIEW" in pkg and "N-0001: claim" in pkg and "PILOT" not in pkg
    with pytest.raises(ValueError, match="proceed_to_coding"):
        tools.submit_code_review(_design_review("proceed_to_main"))
    with pytest.raises(ValueError, match="major issue"):
        tools.submit_code_review(_design_review("proceed_to_coding", [("major", "method", "x")]))
    tools.submit_code_review(_design_review("needs_fixes", [("major", "data", "No held-out test set.")]))
    assert [j.role for j in plan_stage(db, "experiment")] == ["reviewer2"]   # no session for a reviewer who reported
    tools.bind(db, "reviewer2")
    tools.submit_code_review(_design_review("proceed_to_coding"))
    assert pipeline(db).advance() == Phase.BUILD and pipeline(db).cycle == 1
    job = plan_stage(db, "experiment")[0]
    assert job.kind == "build" and "get_code_issues" in job.prompt

    # With an open design issue, smoke + pilot do not move the pipeline to code review
    run(db, "smoke"); run(db, "pilot")
    assert pipeline(db).phase == Phase.BUILD
    tools.bind(db, "engineer")
    assert "Design review" in tools.get_code_issues() and "CR1-1" in tools.get_code_issues()
    tools.respond_code_issue("CR1-1", f"{DESIGN_FILE}: a 15% test set is held out first.", "fixed")
    assert pipeline(db).advance() == Phase.REVIEW and pipeline(db).cycle == 1
    tools.bind(db, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "PILOT" in pkg and "Issues of the design review" in pkg and "CR1-1" in pkg


def test_design_gap_needs_notes_even_without_any(db):
    with db.transaction():
        db.execute("DELETE FROM notes")
    design_path(db).write_text(DESIGN.replace("[N-0001]", ""), encoding="utf-8")
    assert any("no literature notes" in p for p in pipeline(db).design_problems())


def test_experiment_requires_plan_literature_and_topic(tools, db):
    from manuscript.agents.orchestrator import run_stage
    with db.transaction():
        db.execute("DELETE FROM meta WHERE key IN ('exp_phase', 'exp_cycle')")
        db.execute("UPDATE notes SET verified=0")
    msg = run_stage(db, "experiment")[0]
    assert "set_brief" in msg and "run research" in msg and TASK_GOAL_HEADING in msg
    tools.set_brief(brief="Stable learning on small data.")
    with db.transaction():
        db.execute("UPDATE notes SET verified=1")
    task = AppWorkspace(db).root / TASK_FILE
    task.write_text(task.read_text(encoding="utf-8").replace(
        f"## {TASK_GOAL_HEADING}\n",
        f"## {TASK_GOAL_HEADING}\nTrain the regularised model on dataset X and compare it with baselines.\n"),
        encoding="utf-8")
    assert run_stage(db, "experiment")[0].startswith("[dry-run] engineer")


# ───────────── Limits: engineer rounds, unreviewed last-cycle fixes, later requests ─────────────

def _to_last_cycle_with_major_fix(tools, db):
    """Cycle 1 -> needs_fixes; cycle 2 -> a major issue that is fixed without a re-review."""
    app = AppWorkspace(db).root
    design_path(db).write_text(DESIGN, encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    for r in ("reviewer1", "reviewer2"):
        tools.bind(db, r)
        tools.submit_code_review(review("needs_fixes", [("minor", "code", f"{r} nit")]))
    pipeline(db).advance()
    tools.bind(db, "engineer")
    for iid in ("CR1-1", "CR2-1"):
        tools.respond_code_issue(iid, "train.py: renamed the variable as asked.", "fixed")
    (app / "train.py").write_text(SCRIPT + "\n# c1\n", encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    assert pipeline(db).phase == Phase.REVIEW and pipeline(db).cycle == 2
    tools.bind(db, "reviewer1")
    tools.submit_code_review(review("needs_fixes", [("major", "data", "Test data leaks into training.")]))
    tools.bind(db, "reviewer2")
    tools.submit_code_review(review("proceed_to_main"))
    pipeline(db).advance()
    tools.bind(db, "engineer")
    tools.respond_code_issue("CR1-2", "train.py: the test split is now held out before scaling.", "fixed")
    (app / "train.py").write_text(SCRIPT + "\n# c2\n", encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")


def test_engineer_round_limit_stops_the_experiment_stage(db):
    from manuscript.agents.orchestrator import run_stage
    design_path(db).write_text(DESIGN, encoding="utf-8")
    p = pipeline(db)
    for _ in range(MAX_ENGINEER_SESSIONS):
        assert run_stage(db, "experiment")[0].startswith("[dry-run] engineer")
        p.count_engineer_round(True)
    msg = run_stage(db, "experiment")[0]
    assert "engineer rounds ran in phase 'build'" in msg and "--force" in msg
    assert run_stage(db, "experiment", force=True)[0].startswith("[dry-run] engineer")
    p.count_engineer_round(False)                 # a stage without an engineer session is not a round
    assert p.engineer_sessions() == MAX_ENGINEER_SESSIONS


def test_last_cycle_major_fix_needs_user_approval(tools, db, monkeypatch):
    from manuscript.agents.orchestrator import run_stage
    _to_last_cycle_with_major_fix(tools, db)
    p = pipeline(db)
    assert p.phase == Phase.MAIN and [r["id"] for r in p.unreviewed_major_issues()] == ["CR1-2"]
    assert "manuscript app approve" in run_stage(db, "experiment")[0]          # no main training, not even planned
    with pytest.raises(ValueError, match="not re-reviewed"):
        ScriptRunner(db).run("train.py", mode="main")
    # option 1: one more review cycle for the fix
    assert "cycle 3" in p.extend_review()
    assert p.phase == Phase.REVIEW and p.last_cycle == 3
    tools.bind(db, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "cycle 3/3" in pkg and "CR1-2" in pkg and "held out before scaling" in pkg
    for r in ("reviewer1", "reviewer2"):
        tools.bind(db, r)
        tools.submit_code_review(review("proceed_to_main"))
    assert p.advance() == Phase.MAIN and not p.unreviewed_major_issues()


def test_last_cycle_major_fix_approved_by_user(tools, db):
    _to_last_cycle_with_major_fix(tools, db)
    p = pipeline(db)
    assert "approved" in p.approve_main()
    assert not p.unreviewed_major_issues() and run(db, "main").mode == "main"
    assert p.advance() == Phase.DONE
    with pytest.raises(ValueError, match="Nothing to approve"):
        p.approve_main()
    with pytest.raises(ValueError, match="no extra cycle"):
        p.extend_review()


def _finish_main_loop(tools, db):
    design_path(db).write_text(DESIGN, encoding="utf-8")
    run(db, "smoke"); run(db, "pilot")
    for r in ("reviewer1", "reviewer2"):
        tools.bind(db, r)
        tools.submit_code_review(review("proceed_to_main"))
    pipeline(db).advance()
    run(db, "main")
    assert pipeline(db).advance() == Phase.DONE


def test_later_request_gets_a_review_cycle_and_an_orchestrated_main_run(tools, db, tmp_path):
    from manuscript.agents.orchestrator import plan_stage, run_stage
    _finish_main_loop(tools, db)
    tools.bind(db, "responder")
    tools.request_experiment("Add two more seeds", ref="R1-2")
    jobs = plan_stage(db, "experiment")
    p = pipeline(db)
    assert p.phase == Phase.REQUEST and p.cycle == 2 and p.first_cycle == p.last_cycle == 2
    assert len(jobs) == 1 and jobs[0].adopted and "Do NOT run mode='main'" in jobs[0].prompt
    assert "experiment requests are pending" in run_stage(db, "revise")[0]
    with db.transaction():  # the engineer implemented it and closed the task
        db.execute("UPDATE tasks SET status='done', result='seeds added' WHERE kind='experiment'")
    (AppWorkspace(db).root / "train.py").write_text(SCRIPT + "\n# more seeds\n", encoding="utf-8")
    assert p.advance() == Phase.REQUEST             # changed code without a pilot: not reviewable yet
    assert [j.kind for j in plan_stage(db, "experiment")] == ["request"]
    assert "experiment request is still in the pipeline" in run_stage(db, "revise")[0]
    run(db, "smoke"); run(db, "pilot")
    assert p.advance() == Phase.REVIEW and p.cycle == 2
    jobs = plan_stage(db, "experiment")
    assert sorted(j.role for j in jobs) == ["reviewer1", "reviewer2"] and "experiment requests" in jobs[0].prompt
    tools.bind(db, "reviewer1")
    pkg = tools.get_code_review_package()
    assert "Add two more seeds" in pkg and "more seeds" in pkg and "cycle 2/2" in pkg
    for r in ("reviewer1", "reviewer2"):
        tools.bind(db, r)
        tools.submit_code_review(review("proceed_to_main"))
    assert p.advance() == Phase.MAIN and not p.unreviewed_major_issues()
    assert "main training" in run_stage(db, "experiment")[0]       # the orchestrator runs it (dry run here)
    run(db, "main")
    assert p.advance() == Phase.DONE


def test_request_without_code_change_returns_to_done(tools, db):
    _finish_main_loop(tools, db)
    tools.bind(db, "responder")
    tools.request_experiment("Report the existing F1 table")
    assert pipeline(db).advance() == Phase.REQUEST
    with db.transaction():
        db.execute("UPDATE tasks SET status='done', result='answered from results/tables' WHERE kind='experiment'")
    assert pipeline(db).advance() == Phase.DONE
