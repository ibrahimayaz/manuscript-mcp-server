"""Internal peer review: the assembled manuscript, blind reviewer reports and the editor's decision."""

from __future__ import annotations

import json

from manuscript.mcp_server.services import IssueKind, ReviewDecision, compact_json
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.mcp_server.tools.issues import REVIEWER_PREFIX
from manuscript.publishing.assembly import ManuscriptAssembler

SUB_SCORES = ("soundness", "contribution", "clarity")  # each 1-4 (NeurIPS-like)
REVIEW_DECISIONS = tuple(ReviewDecision)


def consistency_flags(decision: str, overall: int, n_major: int, n_minor: int, rnd: int) -> list[str]:
    """Simple heuristic flags for positivity bias and decision-score-issue mismatch. They do not reject the report;
    they signal the editor (so as not to encourage inventing issues)."""
    flags = []
    if overall >= 8 and n_major >= 1:
        flags.append("high score + major issue")
    if overall >= 6 and n_major >= 3:
        flags.append("above-average score + many major issues")
    if decision in (ReviewDecision.ACCEPT, ReviewDecision.MINOR_REVISION) and n_major >= 2:
        flags.append("mild decision + several major issues")
    if decision == ReviewDecision.ACCEPT and overall <= 5:
        flags.append("accept decision + low score")
    if decision == ReviewDecision.REJECT and overall >= 6:
        flags.append("reject decision + high score")
    if rnd == 1 and n_major + n_minor == 0:
        flags.append("no issues in the first round (possible positivity bias)")
    return flags


def _is_score(v, low: int, high: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and low <= v <= high


def validate_scores(report: dict) -> dict:
    sc = report.get("scores")
    if not isinstance(sc, dict):
        raise ValueError('"scores" is required: {"overall":1-10, "soundness":1-4, "contribution":1-4, "clarity":1-4}')
    if not _is_score(sc.get("overall"), 1, 10):
        raise ValueError("scores.overall must be an integer from 1 to 10.")
    out = {"overall": sc["overall"]}
    for k in SUB_SCORES:
        v = sc.get(k)
        if v is None:
            continue
        if not _is_score(v, 1, 4):
            raise ValueError(f"scores.{k} must be an integer from 1 to 4.")
        out[k] = v
    return out


class ManuscriptTools(ToolGroup):
    def assemble_manuscript(self) -> str:
        """Merge the sections, number the citations, generate the reference list IN CODE, save a new version."""
        v, text, warnings = ManuscriptAssembler(self.db).snapshot()
        return compact_json({"version": v, "words": len(text.split()), "warnings": warnings[:20]})

    def get_manuscript(self, version: int | None = None) -> str:
        """The assembled manuscript (default: latest version)."""
        if version is None:
            row = self.db.execute("SELECT * FROM manuscripts ORDER BY version DESC LIMIT 1").fetchone()
        else:
            row = self.db.execute("SELECT * FROM manuscripts WHERE version=?", (version,)).fetchone()
        if not row:
            raise ValueError("No assembled manuscript yet.")
        return f"<!-- version {row['version']} -->\n{row['text']}"

    def get_diff(self, from_version: int, to_version: int | None = None) -> str:
        """Difference between two manuscript versions (second-round reviewers read this instead of the full text)."""
        return ManuscriptAssembler(self.db).diff(from_version, to_version)


class ReviewTools(ToolGroup):
    def submit_review(self, report_json: str) -> str:
        """Submit a review report. JSON:
        {"decision":"accept|minor revision|major revision|reject","summary":"...",
         "scores":{"overall":1-10,"soundness":1-4,"contribution":1-4,"clarity":1-4},
         "issues":[{"section":"3.2","severity":"major|minor","kind":"methodology","text":"...","suggestion":"..."}]}
        overall scale: 1-3 reject, 4-5 weak, 6 borderline, 7-8 good, 9-10 very strong.
        Submitted once per round; the issues are forwarded to the writer automatically."""
        role = self.ctx.role
        if role not in REVIEWER_PREFIX:
            raise ValueError("Reviewers only.")
        try:
            rep = json.loads(report_json)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON: {e}") from e
        if rep.get("decision") not in REVIEW_DECISIONS:
            raise ValueError(f"decision must be one of: {', '.join(REVIEW_DECISIONS)}")
        scores = validate_scores(rep)
        issues = rep.get("issues") or []
        known = {r["id"] for r in self.db.execute("SELECT id FROM sections")}
        for i, it in enumerate(issues):
            if it.get("severity") not in ("major", "minor"):
                raise ValueError(f"issues[{i}].severity must be major|minor")
            if it.get("section") not in known:
                raise ValueError(f"issues[{i}].section unknown: {it.get('section')}. Use the number in the headings.")
        rnd = self.ctx.round()
        n_major = sum(1 for it in issues if it["severity"] == "major")
        flags = consistency_flags(rep["decision"], scores["overall"], n_major, len(issues) - n_major, rnd)
        scores["flags"] = flags
        with self.db.transaction():
            if self.db.execute("SELECT 1 FROM reviews WHERE round=? AND reviewer=?", (rnd, role)).fetchone():
                raise ValueError("You already submitted a report for this round.")
            self.db.execute("INSERT INTO reviews(round, reviewer, decision, summary, raw, overall, scores) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (rnd, role, rep["decision"], rep.get("summary", ""), report_json, scores["overall"],
                             compact_json(scores)))
            ids = []
            for it in issues:
                iid = self.db.next_id("issues", REVIEWER_PREFIX[role], 0)
                self.db.execute("INSERT INTO issues(id,section_id,origin,round,severity,kind,text,suggestion) "
                                "VALUES(?,?,?,?,?,?,?,?)",
                                (iid, it["section"], role, rnd, it["severity"], it.get("kind", IssueKind.GENERAL),
                                 it["text"], it.get("suggestion", "")))
                ids.append(iid)
        msg = f"ok round {rnd}: score {scores['overall']}/10, {len(ids)} issues ({', '.join(ids)})"
        return msg + (f"; flags for the editor: {'; '.join(flags)}" if flags else "")

    def review_scores(self) -> str:
        """[Editor] Reviewer scores of all rounds, issue counts, warning flags and score trend."""
        rows = self.db.execute("SELECT * FROM reviews ORDER BY round, reviewer").fetchall()
        if not rows:
            return "(no reports)"
        lines = ["round | reviewer | overall | soundness/contribution/clarity | decision | major/minor | flags"]
        trend: dict[str, list[str]] = {}
        for r in rows:
            sc = json.loads(r["scores"] or "{}")
            cnt = {x["severity"]: x["n"] for x in self.db.execute(
                "SELECT severity, COUNT(*) AS n FROM issues WHERE origin=? AND round=? GROUP BY severity",
                (r["reviewer"], r["round"]))}
            overall = r["overall"] if r["overall"] is not None else "-"
            subs = "/".join(str(sc.get(k, "-")) for k in SUB_SCORES)
            lines.append(f"{r['round']} | {r['reviewer']} | {overall} | {subs} | {r['decision']} | "
                         f"{cnt.get('major', 0)}/{cnt.get('minor', 0)} | {'; '.join(sc.get('flags', [])) or '-'}")
            trend.setdefault(r["reviewer"], []).append(str(overall))
        lines.append("")
        lines += [f"trend {k}: {' → '.join(v)}" for k, v in trend.items()]
        return "\n".join(lines)

    def get_my_review(self, round: int | None = None) -> str:
        """Your own previous report (you cannot see the other reviewer's)."""
        rnd = round or self.ctx.round() - 1 or 1
        row = self.db.execute("SELECT raw FROM reviews WHERE round=? AND reviewer=?",
                              (rnd, self.ctx.role)).fetchone()
        return row["raw"] if row else "(no report)"

    def get_responses_to_my_issues(self) -> str:
        """The writer's answers to the issues you opened (for round 2)."""
        rows = self.db.execute("SELECT * FROM issues WHERE origin=? ORDER BY round, id", (self.ctx.role,)).fetchall()
        return "\n".join(f"{r['id']} (round {r['round']}, {r['status']}) {r['text'][:120]}\n"
                         f"  ↳ answer: {r['response'] or '-'}" for r in rows) or "(no issues)"

    def get_reviews(self, round: int | None = None) -> str:
        """[Editor] All reviewer reports of a round."""
        rnd = round or self.ctx.round()
        rows = self.db.execute("SELECT * FROM reviews WHERE round=? ORDER BY reviewer", (rnd,)).fetchall()
        return "\n\n".join(f"## {r['reviewer']} — {r['decision']}\n{r['raw']}" for r in rows) or "(no reports)"

    def submit_decision(self, decision: str, summary: str) -> str:
        """[Editor] Decision of the round. A revision decision advances the round by one."""
        if decision not in REVIEW_DECISIONS:
            raise ValueError(f"decision: {', '.join(REVIEW_DECISIONS)}")
        rnd = self.ctx.round()
        with self.db.transaction():
            self.db.execute("INSERT INTO decisions(round, decision, summary) VALUES(?,?,?) "
                            "ON CONFLICT(round) DO UPDATE SET decision=excluded.decision, summary=excluded.summary",
                            (rnd, decision, summary))
            if ReviewDecision(decision).is_revision:
                self.db.set_meta("round", str(rnd + 1))
        return f"ok round {rnd}: {decision}"
