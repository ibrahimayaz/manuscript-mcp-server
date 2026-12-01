"""The app and its recorded runs (engineer role) and the pre-training code review (engineer ↔ reviewers).

Code lives in app/, results in results/. Only files produced by a recorded run (run_script) enter results/;
the agent cannot write a number or table by hand.
"""

from __future__ import annotations

from pathlib import Path

from manuscript.experiment.diagram import DiagramRenderer
from manuscript.experiment.pipeline import REQUEST_TASK_KIND, ExperimentPipeline
from manuscript.experiment.runner import RunLedger, ScriptRunner, app_status, set_result_caption
from manuscript.experiment.workspace import AppWorkspace
from manuscript.mcp_server.tools.context import ToolGroup

ENGINEER = "engineer"
MAX_RUNS_LISTED = 100
MIN_LOG_CHARS, MAX_LOG_CHARS = 500, 20000


class ExperimentTools(ToolGroup):
    def get_app_status(self) -> str:
        """App folder: code files, code fingerprint, Python environment, TASK.md, last run, open experiment requests."""
        AppWorkspace(self.db).ensure()
        return app_status(self.db)

    def run_script(self, script: str, mode: str, args: list[str] | None = None, purpose: str = "",
                   timeout_s: int | None = None, task_id: int | None = None) -> str:
        """Run a script in app/ (.py/.R/.jl) as a RECORDED RUN. mode 'prepare': a data download/unpack script
        (after the design review; writes into data/, resumable: call again to continue). Run modes (order enforced,
        same code):
        'smoke' (few steps, small subset; DESIGN.md must be filled) -> 'pilot' (short but meaningful run; the reviewers
        examine it) -> 'main' (main training; only after the review loop). The script reads the mode from
        $MANUSCRIPT_MODE (paper_style.config) and writes outputs only under $MANUSCRIPT_OUT. ONLY a successful main run
        publishes its tables/figures/outputs to results/ with provenance. Changed code needs smoke+pilot again.
        Timeout: smoke 300 s (max 900), others 1800 s. The pipeline's main training is run by the orchestrator."""
        runner = ScriptRunner(self.db)
        return runner.format(runner.run(script, args, purpose, timeout_s, task_id, self.ctx.role, mode=mode))

    def install_requirements(self) -> str:
        """Install app/requirements.txt into the app/.venv virtual environment (created if missing)."""
        return AppWorkspace(self.db).install_requirements()

    def list_runs(self, n: int = 20) -> str:
        """Recorded app runs: id | mode | status | script | purpose | code fingerprint | duration | published files.
        Shows which run a number in the results came from."""
        return RunLedger(self.db).summary(max(1, min(int(n), MAX_RUNS_LISTED)))

    def get_run_log(self, run_id: str, tail_chars: int = 4000) -> str:
        """The end of a run's log (for debugging)."""
        row = self.db.execute("SELECT log, status FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise ValueError(f"No such run: {run_id}")
        p = Path(row["log"]) if row["log"] else None
        text = p.read_text(encoding="utf-8", errors="replace") if p and p.is_file() else (row["log"] or "")
        n = max(MIN_LOG_CHARS, min(int(tail_chars), MAX_LOG_CHARS))
        return f"[{row['status']}]\n" + text[-n:]

    def set_result_caption(self, file: str, caption: str) -> str:
        """Caption a run output in results/ (e.g. 'figures/learning_curve.png', 'tables/comparison.csv'). The caption
        only says what is shown (variables, units, what error bars mean, how many seeds); no interpretation and nothing
        that is not in the code."""
        return set_result_caption(self.db, file, caption)

    def draw_diagram(self, description_file: str, caption: str, name: str, task_id: int | None = None) -> str:
        """OPTIONAL: generate a conceptual method/architecture diagram with PaperBanana (only if the user enabled
        MANUSCRIPT_DIAGRAM_BACKEND=paperbanana). description_file: text file in app/ describing the method. NEVER use
        it for DATA PLOTS: data plots are drawn from code with paper_style."""
        return DiagramRenderer(self.db).draw(description_file, caption, name, task_id, self.ctx.role)

    def request_experiment(self, request: str, ref: str = "") -> str:
        """Open a new experiment/analysis request for the AI engineer (e.g. a reviewer asks for 'more seeds',
        'ablation', 'another metric'). ref: related issue/comment id (R1-3, E-2, C-4 ...). The next 'run experiment'
        handles it."""
        if not request.strip():
            raise ValueError("The request cannot be empty.")
        payload = (f"[{ref}] " if ref else "") + request.strip()
        with self.db.transaction():
            cur = self.db.execute("INSERT INTO tasks(role, kind, payload) VALUES(?,?,?)",
                                  (ENGINEER, REQUEST_TASK_KIND, payload))
        return f"task {cur.lastrowid}"


class CodeReviewTools(ToolGroup):
    @property
    def _pipeline(self) -> ExperimentPipeline:
        return ExperimentPipeline(self.db)

    def get_experiment_status(self) -> str:
        """Experiment pipeline: phase (design/design_review/build/review/fix/main/done/request), review cycle, design
        document status, smoke+pilot with the current code, open code issues and the next step."""
        return self._pipeline.status_text()

    def get_code_review_package(self) -> str:
        """REVIEWER: the package to review. Design review (before coding): brief, TASK.md, DESIGN.md and the cited
        notes. Code review: brief, TASK.md, DESIGN.md (literature gap -> method), code file list, smoke test, the PILOT
        run's log and tables/figure data; in later cycles also the previous issues, the engineer's answers and the code
        diff."""
        return self._pipeline.review_package(self.ctx.role)

    def read_app_file(self, path: str, start_line: int = 1, n_lines: int = 300) -> str:
        """Read an app code file with line numbers (from the list in get_code_review_package)."""
        return self._pipeline.read_app_file(path, start_line, n_lines)

    def submit_code_review(self, report_json: str) -> str:
        """REVIEWER: submit the code + pilot review before the main training. JSON:
        {"verdict":"proceed_to_main|needs_fixes","summary":"...",   (design review: proceed_to_coding|needs_fixes)
         "sufficiency":{"tables":"sufficient|insufficient","figures":"sufficient|insufficient","missing":["..."]},
         "issues":[{"severity":"major|minor","kind":"code|method|data|statistics|reproducibility|sufficiency",
                    "file":"train.py","text":"...","suggestion":"..."}]}
        sufficiency: are the planned tables and figures (pilot outputs) SUFFICIENT to support the paper's claim?
        If not, state what is missing in a kind='sufficiency' issue (e.g. baseline, ablation, seeds, test).
        No 'proceed_to_main' while a major issue exists. Once per cycle."""
        return self._pipeline.submit_code_review(self.ctx.role, report_json)

    def get_code_issues(self, status: str | None = "open") -> str:
        """ENGINEER: this cycle's review (design review in build, code cycle in fix): verdicts, sufficiency
        assessment and issues (CR1-n, CR2-n)."""
        return self._pipeline.list_code_issues(status)

    def respond_code_issue(self, issue_id: str, response: str, action: str) -> str:
        """ENGINEER: answer a code issue. action: fixed (fixed in the code: what changed in which file) | declined
        (not applied: an evidence-based reason of at least 20 words). After fixing, rerun smoke + pilot."""
        return self._pipeline.respond_code_issue(issue_id, response, action)
