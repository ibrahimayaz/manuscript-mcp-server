"""Optional generative method diagram (PaperBanana).

ONLY for conceptual/method diagrams; data plots are NEVER drawn by a generative model (risk of invented numbers).
The method text is sent to an external service (OpenAI/Gemini), so the user must opt in explicitly:
    MANUSCRIPT_DIAGRAM_BACKEND=paperbanana  (+ paperbanana installed and an API key configured)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time

from manuscript.experiment.runner import RESULTS_LABEL, RunLedger
from manuscript.experiment.workspace import RUN_OUTPUT_DIR, RUNS_DIR, AppWorkspace
from manuscript.results import ResultsFolder, slug
from manuscript.storage.database import Database

BACKEND = "paperbanana"
DIAGRAM_TIMEOUT = 1800


class DiagramRenderer:
    def __init__(self, db: Database):
        self.db = db
        self.workspace = AppWorkspace(db)
        self.ledger = RunLedger(db)

    @staticmethod
    def backend() -> str | None:
        """Path of the generator when the user enabled it, else None."""
        if os.environ.get("MANUSCRIPT_DIAGRAM_BACKEND", "").lower() != BACKEND:
            return None
        return shutil.which(BACKEND)

    def draw(self, description_file: str, caption: str, name: str, task_id: int | None = None,
             by_role: str = "user") -> str:
        exe = self.backend()
        if not exe:
            return ("The generative diagram backend is off (the user did not set MANUSCRIPT_DIAGRAM_BACKEND="
                    "paperbanana, or paperbanana is not installed). Draw the method/architecture diagram in code: "
                    "write a script with matplotlib (paper_style) or graphviz and run it with run_script.")
        ws = self.workspace
        src = ws.resolve_file(description_file)
        name = slug(name)
        d = ws.root.resolve()
        run_id = self.ledger.start(BACKEND, [src.relative_to(d).as_posix(), caption], f"method diagram: {name}",
                                   task_id, by_role, ws.code_sha())
        out_dir = ws.run_output_dir(run_id) / "figures"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{name}.png"
        t0 = time.time()
        try:
            r = subprocess.run([exe, "generate", "--input", str(src), "--caption", caption, "--output", str(out),
                                "--format", "png"], capture_output=True, text=True, timeout=DIAGRAM_TIMEOUT, cwd=d,
                               encoding="utf-8", errors="replace")
            status = "ok" if r.returncode == 0 and out.is_file() else "failed"
            log, code = (r.stdout + r.stderr)[-3000:], r.returncode
        except subprocess.TimeoutExpired:
            status, log, code = "timeout", "timeout", None
        outputs = []
        if status == "ok":
            dest = ResultsFolder(self.db).ensure() / "figures" / out.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out, dest)
            outputs = [f"figures/{out.name}"]
        self.ledger.finish(run_id, status, code, round(time.time() - t0, 1), outputs, log[-2000:])
        if status != "ok":
            return f"Run {run_id}: {status}\n{log[-1500:]}"
        ResultsFolder(self.db).sync()
        return (f"Run {run_id}: diagram added as {RESULTS_LABEL}/{outputs[0]}. Check the image with Read "
                f"({RUNS_DIR}/{run_id}/{RUN_OUTPUT_DIR}/figures/{out.name}); if a box/arrow is wrong, fix the "
                "description and generate again. Give the caption with set_result_caption.")
