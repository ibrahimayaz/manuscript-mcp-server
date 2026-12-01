"""Deterministic checks of a section and the issue log (verifier, editor, reviewers, writer's answers)."""

from __future__ import annotations

from manuscript.mcp_server.services import compact_json, screening_report
from manuscript.mcp_server.tools.context import ToolGroup
from manuscript.quality import checks, style
from manuscript.results import dataset_text, resolve_dataset

SEVERITIES = ("major", "minor", "info")
REVIEWER_PREFIX = {"reviewer1": "R1-", "reviewer2": "R2-"}
ISSUE_PREFIX = {**REVIEWER_PREFIX, "verifier": "V-", "editor": "E-"}
OTHER_PREFIX = "X-"


class IssueTools(ToolGroup):
    def run_checks(self, section_id: str, include_info: bool = False) -> str:
        """Deterministic checks of a section: unknown citation, number/quote not in the source, unquoted copy from a
        source (8+ consecutive words: write in your own words), unverified note; style: long sentence, assertive
        phrase, AI pattern, repetition, redefined abbreviation, reporting verb not matching the source level.
        include_info=True also lists sentences without citations."""
        s = self.ctx.section(section_id)
        ids = set(checks.cited_ids(s["text"]))
        notes: dict[str, dict] = {}
        page_texts: dict[str, str] = {}
        if ids:
            for r in self.db.execute(f"SELECT * FROM notes WHERE id IN ({','.join('?' * len(ids))})", list(ids)):
                notes[r["id"]] = dict(r)
                if r["page"] is not None:
                    p = self.db.execute("SELECT text FROM pages WHERE source_id=? AND page=?",
                                        (r["source_id"], r["page"])).fetchone()
                    if p:
                        page_texts[r["id"]] = p["text"]
        data_texts: dict[str, str] = {}
        for d in set(checks.DATA_RE.findall(s["text"])):
            if d == checks.SCREENING_TAG:
                data_texts[d] = screening_report(self.db)
            else:
                p = resolve_dataset(self.db, d)
                if p is not None:
                    data_texts[d] = dataset_text(p)
        # sentences copied without a citation: compared with the quotes of the notes linked to the section
        copy_sources = " ".join(r["quote"] for r in self.db.execute("SELECT quote FROM notes WHERE sections LIKE ?",
                                                                    (f"%,{section_id},%",)))
        found = checks.check_text(s["text"], notes, page_texts, data_texts, results=s["kind"] == "results",
                                  copy_sources=copy_sources)
        prior = "\n\n".join(r["text"] for r in self.db.execute(
            "SELECT text FROM sections WHERE ord < ? ORDER BY ord", (s["ord"],)))
        found += style.style_check(s["text"], {k: v.get("level", 1) for k, v in notes.items()}, prior)
        if not include_info:
            found = [f for f in found if f.severity != "info"]
        return compact_json(checks.summarize(found))

    def log_issue(self, section_id: str, severity: str, kind: str, text: str, suggestion: str = "") -> str:
        """Open an issue for a section. severity: major | minor | info."""
        if severity not in SEVERITIES:
            raise ValueError("severity: major | minor | info")
        with self.db.transaction():
            self.ctx.section(section_id)
            iid = self.db.next_id("issues", ISSUE_PREFIX.get(self.ctx.role, OTHER_PREFIX), 0)
            self.db.execute("INSERT INTO issues(id,section_id,origin,round,severity,kind,text,suggestion) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (iid, section_id, self.ctx.role, self.ctx.round(), severity, kind, text, suggestion))
        return iid

    def get_issues_for_section(self, section_id: str, status: str = "open") -> str:
        """Issues of a section (the list the writer works through in a revision)."""
        rows = self.db.execute("SELECT * FROM issues WHERE section_id=? AND status=? ORDER BY id",
                               (section_id, status)).fetchall()
        return "\n".join(f"{r['id']} [{r['severity']}/{r['kind']}] {r['text']}"
                         + (f" → suggestion: {r['suggestion']}" if r["suggestion"] else "")
                         for r in rows) or "(no issues)"

    def respond_issue(self, issue_id: str, response: str, resolved: bool = True) -> str:
        """Answer an issue. resolved=False: a reasoned objection to the suggestion."""
        with self.db.transaction():
            cur = self.db.execute("UPDATE issues SET response=?, status=? WHERE id=?",
                                  (response, "answered" if resolved else "rejected", issue_id))
            if cur.rowcount == 0:
                raise ValueError("No such issue.")
        return "ok"

    def dismiss_issue(self, issue_id: str, reason: str) -> str:
        """[Editor] Reject an unnecessary or wrong request with a reason: the issue becomes 'rejected' and does not
        go to the writer in the revision; the reason is written as the issue's response (the reviewer sees it next
        round)."""
        if not reason.strip():
            raise ValueError("A reason for the rejection is required.")
        with self.db.transaction():
            cur = self.db.execute("UPDATE issues SET response=?, status='rejected' WHERE id=? AND status='open'",
                                  (f"Editor: {reason.strip()}", issue_id))
            if cur.rowcount == 0:
                raise ValueError("No such open issue.")
        return "ok"

    def list_issues(self, kind: str | None = None, status: str = "open") -> str:
        """Issue records (filter by kind and status), e.g. kind='meaning_risk'."""
        q, args = "SELECT * FROM issues WHERE status=?", [status]
        if kind:
            q += " AND kind=?"
            args.append(kind)
        rows = self.db.execute(q + " ORDER BY id", args).fetchall()
        return "\n".join(f"{r['id']} [{r['section_id']}] {r['severity']}/{r['kind']}: {r['text']}" for r in rows) \
            or "(no records)"
