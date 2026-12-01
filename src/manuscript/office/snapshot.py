"""Shape of the office state snapshot shared by the live reader and the demo scenario.

All values are stable English codes; the web front end maps them to display labels.
"""
from __future__ import annotations

# Desk order matches the client layout (admin = the user, at the entrance desk)
ROLE_ORDER = ("planner", "researcher", "summarizer", "verifier", "writer", "humanizer", "copyeditor", "responder",
              "submission", "engineer", "reviewer1", "reviewer2", "editor", "admin")

# Task kind -> orchestrator stage (for the wall board)
KIND_STAGE = {
    "design": "experiment", "design_review": "experiment", "build": "experiment", "code_review": "experiment",
    "fix": "experiment", "main": "experiment", "experiment": "experiment", "request": "experiment", "research": "research", "write_section": "write",
    "card": "cards", "verify": "verify", "review": "review", "decide": "decide", "revise": "revise",
    "humanize": "humanize", "copyedit": "copyedit", "abstract": "abstract", "respond_parse": "respond", "respond": "respond",
    "cover": "cover",
}
ROLE_STAGE = {"planner": "plan", "researcher": "research", "engineer": "experiment", "writer": "write",
              "summarizer": "cards", "verifier": "verify", "reviewer1": "review", "reviewer2": "review",
              "editor": "decide", "humanizer": "humanize", "copyeditor": "copyedit", "submission": "cover", "responder": "respond"}

# Basis of a run's remaining-time estimate
ETA_FROM_PROGRESS = "progress"
ETA_FROM_PREVIOUS_RUN = "previous_run"


def experiment_state(phase: str, cycle: int, last_cycle: int, engineer_rounds: int, round_limit: int,
                     needs_approval: bool) -> dict:
    """The experiment block of a snapshot (live and demo produce the same shape)."""
    return {"phase": phase, "cycle": cycle, "last_cycle": last_cycle, "engineer_rounds": engineer_rounds,
            "round_limit": round_limit, "needs_approval": needs_approval}


def stage_of(kind: str, role: str) -> str:
    return KIND_STAGE.get(kind) or ROLE_STAGE.get(role, "")


def empty_roles() -> dict[str, dict]:
    return {r: {"state": "idle", "task": "", "payload": "", "active": 0, "queued": 0, "done": 0}
            for r in ROLE_ORDER}
