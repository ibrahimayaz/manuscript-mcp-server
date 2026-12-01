"""Planning documents inside the app folder: TASK.md (what to build), DESIGN.md (method design) and README.txt."""

from __future__ import annotations

import re

TASK_FILE = "TASK.md"
DESIGN_FILE = "DESIGN.md"
README_FILE = "README.txt"
TASK_GOAL_HEADING = "Goal"

TASK_TEXT = f"""# App task

Filled in by the planner from the title and the contribution (or by you); the AI engineer reads it.

## {TASK_GOAL_HEADING}
<!-- What will the app do? E.g. "train model Y on dataset X and compare it with Z" -->

## Data
<!-- datasets: name, official source URL, licence, version/checksum; the engineer downloads public data into
     data/ with a prepare run; data behind a registration/licence form is placed in data/ by you -->

## Experiments / analyses
<!-- Which experiments, which metrics, how many seeds, which statistical test -->

## Requested tables and figures
<!-- E.g. "Table: accuracy/F1 comparison of the models (mean ± SD, 5 seeds)" -->

## Constraints
<!-- Hardware (GPU/CPU), time, libraries to use -->
"""

README_TEXT = """APP FOLDER: the research code lives here, the results in ../results/.

Running (run record + publishing outputs to the results):
  manuscript app run train.py --args "--epochs 50" --purpose "main experiment"
  manuscript run experiment --go   -> AI engineer agent (TASK.md + open experiment requests)

Scripts write their outputs ONLY under $MANUSCRIPT_OUT (paper_style.save_figure / save_table / write_output):
  $MANUSCRIPT_OUT/tables/*.csv   $MANUSCRIPT_OUT/figures/*.png|pdf (+ .csv of the same name)   $MANUSCRIPT_OUT/outputs/*.txt
If the run succeeds they are copied into results/; outputs of a failed run are not published.
Run long trainings yourself with `manuscript app run` (time limit: --timeout seconds).

Shutdown-safe: independent units through paper_style.run_jobs, long loops with save_state / load_state. Saved work
stays in .runs/checkpoints/ ($MANUSCRIPT_CHECKPOINT); after a shutdown run `manuscript auto` (or the same command)
again and the run resumes. Changed code or data start fresh; a successful run removes its checkpoint.
"""

# (heading, hint) pairs of the method design document
_DESIGN_OUTLINE = (
    ("Literature gap",
     "What existing methods lack, based on literature notes ([N-xxxx]); what this study closes"),
    ("Proposed method and rationale",
     "The chosen method and why it fits this gap; why the alternatives were not chosen"),
    ("Baselines",
     "Methods to compare against and why these (current/strong baselines from the literature)"),
    ("Data and preprocessing",
     "Dataset, split (train/validation/test), leakage prevention, preprocessing"),
    ("Evaluation: metrics and statistical tests",
     "Metrics, number of seeds, confidence interval, statistical test and multiple-comparison correction"),
    ("Planned tables and figures",
     "Every table and figure in the paper: what it shows, which question it answers; ablation"),
    ("Run configurations (smoke / pilot / main)",
     "smoke: a few steps on a small subset (catches bugs); pilot: short but meaningful run; main: full training"),
)
DESIGN_SECTIONS = tuple(h for h, _ in _DESIGN_OUTLINE)
DESIGN_TEXT = ("# Method design\n\nThe AI engineer fills in this document; the reviewers examine it together with "
               "the code.\n\n" + "".join(f"## {h}\n<!-- {hint} -->\n\n" for h, hint in _DESIGN_OUTLINE))


def markdown_sections(text: str) -> dict[str, str]:
    """`## Heading` → body (HTML comments removed, stripped)."""
    out: dict[str, str] = {}
    cur = None
    for line in text.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            cur = m.group(1)
            out[cur] = ""
        elif cur is not None:
            out[cur] += line + "\n"
    return {k: re.sub(r"<!--.*?-->", "", v, flags=re.S).strip() for k, v in out.items()}
