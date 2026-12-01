"""Response to reviewers: revising the manuscript according to the requests in the journal's decision letter.

    manuscript response start decision.docx|pdf|txt  → asks "do you want a highlighted manuscript?"; the current
                                                       manuscript is stored as the BASELINE (identical to the one
                                                       sent for review in export/<publisher>/)
    manuscript run respond --go                      → 'responder' role: (1) extracts the comments verbatim from
                                                       the letter, (2) patches only the requested place for each
                                                       comment and writes a polite response
    manuscript response export                       → export/<publisher>/revision_<n>/:
                                                         manuscript.*                revised manuscript (publisher template)
                                                         highlighted_manuscript.*    changes highlighted in yellow (if requested)
                                                         response_to_reviewers.*     point-by-point response letter

ONLY THE REQUESTED PLACE CHANGES: revise_for_comment is the only way to write the manuscript in this stage. Each
patch is tied to a reviewer comment, must be small (it cannot carry long unchanged context) and is recorded.
Rewriting a section, copyediting or rewriting the abstract/highlights is not part of this role.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
from enum import StrEnum
from pathlib import Path

from manuscript.literature.ingest import pdf_pages
from manuscript.profiles.article_types import abstract_rules
from manuscript.profiles.language import current_language
from manuscript.publishing import export, pandoc
from manuscript.publishing.authors import AuthorRegistry
from manuscript.publishing.documents import author_block_markdown
from manuscript.publishing.freshness import Freshness, abstract_status, body_hash, highlights_status
from manuscript.publishing.language_data import (CHANGE_CLAIM_PHRASES, EDITOR_WORDS, RESPECTFUL_PHRASES,
                                                 RESPONSE_LETTER_LABELS, REVIEWER_WORDS, RUDE_PHRASES, for_lang)
from manuscript.publishing.submission import SubmissionPackage, manuscript_declarations
from manuscript.quality import checks
from manuscript.quality.lexicons import merged
from manuscript.quality.style import ASSERTIVE_MARKERS
from manuscript.storage.database import Database


class ResponseAction(StrEnum):
    REVISED = "revised"        # the text changed
    CLARIFIED = "clarified"    # explained without a change
    DECLINED = "declined"      # respectfully not applied, with reasons


MAX_OLD_CHARS = 700         # text replaced by one patch
MAX_CONTEXT_CHARS = 120     # unchanged head + tail shared by old/new (context) at most
MAX_SECTION_SHARE = 0.35    # largest share (characters) of a section one comment may change
MIN_RESPONSE_WORDS = 8
MIN_DECLINE_WORDS = 30
REVISION_DIR = "revision_{round}"

_RUDE = merged(RUDE_PHRASES)
_RESPECTFUL = merged(RESPECTFUL_PHRASES)
_CHANGE_CLAIMS = merged(CHANGE_CLAIM_PHRASES)
_REVIEWER_RE = re.compile(rf"(?i)(?:{'|'.join(merged(REVIEWER_WORDS))})\s*#?\s*(\d+)")
_EDITOR_RE = re.compile(rf"(?i)(?:{'|'.join(merged(EDITOR_WORDS))})")


def read_letter(path: str | Path) -> str:
    """Plain text of a decision letter (.docx/.odt/.rtf/.html via Pandoc, .pdf, .txt, .md)."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"File not found: {p}")
    ext = p.suffix.lower()
    if ext == ".pdf":
        text = "\n\n".join(pdf_pages(p))
    elif ext in (".docx", ".odt", ".rtf", ".html", ".htm"):
        exe = shutil.which("pandoc")
        if not exe:
            raise ValueError("Pandoc is required to read Word files.")
        r = pandoc.run([exe, str(p), "-t", "plain", "--wrap=none"])
        if r.returncode != 0:
            raise ValueError(f"Cannot read the file: {r.stderr.strip()[-300:]}")
        text = r.stdout
    elif ext in (".txt", ".md"):
        text = p.read_text(encoding="utf-8", errors="replace")
    else:
        raise ValueError("Supported formats: .docx, .pdf, .txt, .md")
    text = text.replace("\r\n", "\n").strip()
    if len(text.split()) < 20:
        raise ValueError("No text could be extracted from the letter (maybe a scanned PDF: give the text as .txt).")
    return text


def baseline_snapshot(db: Database) -> dict:
    return {"sections": {r["id"]: r["text"] for r in db.execute("SELECT id, text FROM sections ORDER BY ord")},
            "abstract": db.get_meta("abstract"),
            "abstract_current": abstract_status(db) == Freshness.CURRENT,
            "highlights_current": highlights_status(db) == Freshness.CURRENT}


def _common_prefix_len(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _check_patch(old: str, new: str, i: int) -> None:
    if not old.strip():
        raise ValueError(f"Patch {i}: 'old' cannot be empty (make the short phrase right before the insertion "
                         "point 'old').")
    if len(old) > MAX_OLD_CHARS:
        raise ValueError(f"Patch {i}: 'old' is {len(old)} characters (limit {MAX_OLD_CHARS}). Change only the "
                         "sentence(s) the reviewer asked for; paragraphs or sections are not rewritten.")
    pre = _common_prefix_len(old, new)
    suf = _common_prefix_len(old[pre:][::-1], new[pre:][::-1])
    if old == new:
        raise ValueError(f"Patch {i}: no change.")
    if pre + suf > MAX_CONTEXT_CHARS:
        raise ValueError(f"Patch {i}: unchanged context is {pre + suf} characters (limit {MAX_CONTEXT_CHARS}). "
                         "'old' must contain only the changed part plus just enough context to be unique.")


class ReviewerResponse:
    """One revision round: the user starts it; the responder agent extracts comments, patches and answers."""

    def __init__(self, db: Database):
        self.db = db

    # ── round lifecycle (user) ──

    def start(self, letter_path: str | Path, highlight: bool, out_root: str | Path = "export",
              restart: bool = False) -> str:
        db = self.db
        pub = db.get_meta("submit_publisher")
        if not pub:
            raise ValueError("No target journal/publisher chosen: the manuscript must first be submitted with "
                             "'manuscript export'.")
        prev = Path(out_root) / pub
        if not any((prev / f"manuscript.{e}").is_file() for e in ("docx", "tex", "pdf")):
            raise ValueError(f"The manuscript sent for review was not found: {prev}/manuscript.* "
                             "(run 'manuscript export' first).")
        active = db.get_meta("resp_round")
        exported = db.get_meta("resp_exported") == "1"
        if active and not exported and not restart:
            n = db.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=?", (int(active),)).fetchone()["n"]
            raise ValueError(f"Revision round {active} is open ({n} comments) and not exported yet. Use --restart "
                             "to restart the same round with a new letter.")
        text = read_letter(letter_path)
        same = bool(active) and restart and not exported
        rnd = int(active) if same else int(active or 0) + 1
        with db.transaction():
            if same:
                ids = [r["id"] for r in db.execute("SELECT id FROM rev_comments WHERE round=?", (rnd,))]
                if ids and db.execute(f"SELECT 1 FROM rev_changes WHERE comment_id IN ({','.join('?' * len(ids))}) "
                                      "LIMIT 1", ids).fetchone():
                    raise ValueError("The manuscript was already changed in this round; restarting would lose the "
                                     "changes. Close the round with 'manuscript response export' first.")
                db.execute("DELETE FROM rev_comments WHERE round=?", (rnd,))
            db.set_meta("resp_round", str(rnd))
            db.set_meta("resp_exported", "0")
            db.set_meta("resp_letter", text)
            db.set_meta("resp_letter_file", str(Path(letter_path).resolve()))
            db.set_meta("resp_highlight", "1" if highlight else "0")
            db.set_meta("resp_baseline", json.dumps(baseline_snapshot(db), ensure_ascii=False))
        return (f"Revision round {rnd} started: decision letter of {len(text.split())} words read. "
                f"Highlighted manuscript: {'YES' if highlight else 'no'}. Baseline: {prev}. "
                "Next step: manuscript run respond --go")

    def current_round(self) -> int:
        r = self.db.get_meta("resp_round")
        if not r:
            raise ValueError("No open revision round: the user must run 'manuscript response start <decision letter>'.")
        return int(r)

    def baseline(self) -> dict:
        return json.loads(self.db.get_meta("resp_baseline", "{}") or "{}")

    # ── responder agent ──

    def decision_letter(self) -> str:
        return f"[revision round {self.current_round()}]\n\n" + self.db.get_meta("resp_letter")

    def add_comment(self, reviewer: str, text: str) -> str:
        db = self.db
        rnd = self.current_round()
        reviewer = " ".join(reviewer.split())
        m = _REVIEWER_RE.fullmatch(reviewer)
        if m:
            reviewer, prefix = f"Reviewer {m.group(1)}", f"R{m.group(1)}"
        elif _EDITOR_RE.fullmatch(reviewer):
            reviewer, prefix = "Editor", "E"
        else:
            raise ValueError("reviewer: 'Editor' or 'Reviewer N' (e.g. 'Reviewer 2')")
        if len(text.split()) < 3:
            raise ValueError("Comment too short: copy the relevant sentence(s) of the letter in full.")
        if not checks.quote_found(text, db.get_meta("resp_letter")):
            raise ValueError("Comment text NOT found VERBATIM in the letter: copy it exactly from get_decision_letter "
                             "(you may leave out the item number/bullet).")
        if any(checks.normalize(text) == checks.normalize(r["text"])
               for r in db.execute("SELECT text FROM rev_comments WHERE round=?", (rnd,))):
            raise ValueError("This comment was already added.")
        with db.transaction():
            k = db.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=? AND reviewer=?",
                           (rnd, reviewer)).fetchone()["n"] + 1
            order = db.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=?", (rnd,)).fetchone()["n"] + 1
            cid = f"{prefix}.{k}" if rnd == 1 else f"{rnd}:{prefix}.{k}"
            db.execute("INSERT INTO rev_comments(id, round, reviewer, ord, text) VALUES(?,?,?,?,?)",
                       (cid, rnd, reviewer, order, text.strip()))
        return f"ok {cid} ({reviewer})"

    def list_comments(self, status: str | None = None) -> str:
        db = self.db
        q, args = "SELECT * FROM rev_comments WHERE round=?", [self.current_round()]
        if status:
            q += " AND status=?"
            args.append(status)
        out = []
        for r in db.execute(q + " ORDER BY ord", args).fetchall():
            ch = db.execute("SELECT target, COUNT(*) AS n FROM rev_changes WHERE comment_id=? GROUP BY target",
                            (r["id"],)).fetchall()
            where = ", ".join(f"{c['target']}×{c['n']}" for c in ch) or "-"
            out.append(f"{r['id']} [{r['reviewer']}] {r['status']}"
                       + (f"/{r['action']}" if r["action"] else "") + f" | changes: {where}\n  “{r['text']}”"
                       + (f"\n  RESPONSE: {r['response']}" if r["response"] else ""))
        return "\n".join(out) or "(no comments: read get_decision_letter and extract them with add_reviewer_comment)"

    def _comment(self, cid: str):
        r = self.db.execute("SELECT * FROM rev_comments WHERE id=? AND round=?", (cid, self.current_round())).fetchone()
        if not r:
            raise ValueError(f"No such comment in this round: {cid} (list_reviewer_comments).")
        return r

    def _notes_cited_in(self, text: str) -> dict:
        ids = set(checks.cited_ids(text))
        if not ids:
            return {}
        return {r["id"]: dict(r) for r in self.db.execute(
            f"SELECT * FROM notes WHERE id IN ({','.join('?' * len(ids))})", list(ids))}

    def revise_for_comment(self, comment_id: str, target: str, patches: list[dict],
                           expected_version: int | None = None) -> str:
        db = self.db
        c = self._comment(comment_id)
        if c["status"] == "answered":
            raise ValueError(f"{comment_id} is answered; changes cannot be added to an answered comment.")
        if not patches:
            raise ValueError("patches is empty.")
        base = self.baseline()
        if target == "abstract":
            text = db.get_meta("abstract")
            base_text = base.get("abstract", "")
            cur_v = int(db.get_meta("abstract_version", "0"))
        else:
            s = db.execute("SELECT * FROM sections WHERE id=?", (target,)).fetchone()
            if not s:
                raise ValueError(f"No such section: {target} (get_outline). For the abstract use target='abstract'.")
            text, base_text, cur_v = s["text"], base.get("sections", {}).get(target, ""), s["version"]
        if expected_version is not None and expected_version != cur_v:
            raise ValueError(f"Version conflict: current is v{cur_v} (get_section / get_abstract).")
        new_text = text
        for i, p in enumerate(patches):
            old, new = p.get("old", ""), p.get("new", "")
            _check_patch(old, new, i)
            n = new_text.count(old)
            if n != 1:
                raise ValueError(f"Patch {i}: 'old' occurs {n} times in the text (must be 1). No patch was applied.")
            new_text = new_text.replace(old, new, 1)
        # All changes of this comment on this target must stay a small share of it
        prev = [(r["old"], r["new"]) for r in db.execute(
            "SELECT old, new FROM rev_changes WHERE comment_id=? AND target=?", (comment_id, target))]
        changed = sum(max(len(o), len(n)) for o, n in prev + [(p["old"], p["new"]) for p in patches])
        ref = max(len(base_text or text), 1)
        if changed > max(MAX_OLD_CHARS, MAX_SECTION_SHARE * ref):
            raise ValueError(f"Change for {comment_id} on '{target}' is too broad ({changed} characters, "
                             f"{round(100 * changed / ref)}% of the section; limit {round(100 * MAX_SECTION_SHARE)}%). "
                             "Change only the place the reviewer asked for; the manuscript as a whole is not changed.")
        if target == "abstract":
            lim = abstract_rules(db)["max_words"]
            if len(new_text.split()) > lim:
                raise ValueError(f"The abstract would have {len(new_text.split())} words; limit {lim}.")
        with db.transaction():
            if target == "abstract":
                db.set_meta("abstract", new_text)
                db.set_meta("abstract_version", str(cur_v + 1))
            else:
                db.execute("UPDATE sections SET text=?, version=version+1 WHERE id=?", (new_text, target))
            for p in patches:
                db.execute("INSERT INTO rev_changes(comment_id, target, old, new) VALUES(?,?,?,?)",
                           (comment_id, target, p["old"], p["new"]))
        warn = ""
        if target != "abstract":
            found = [f for f in checks.check_text(new_text, self._notes_cited_in(new_text)) if f.severity == "error"]
            if found:
                warn = (f"\nWARNING: the section has {len(found)} check error(s) (run_checks('{target}')); e.g. "
                        + "; ".join(f"{f.kind}: {f.detail}" for f in found[:2]))
        return f"ok {comment_id} → {target} v{cur_v + 1}: {len(patches)} patch(es)" + warn

    def respond(self, comment_id: str, response: str, action: str) -> str:
        db = self.db
        c = self._comment(comment_id)
        response = response.strip()
        if action not in tuple(ResponseAction):
            raise ValueError("action: revised (the text changed) | clarified (explained without a change) | "
                             "declined (respectfully not applied, with reasons)")
        n_changes = db.execute("SELECT COUNT(*) AS n FROM rev_changes WHERE comment_id=?",
                               (comment_id,)).fetchone()["n"]
        norm = checks.normalize(response)
        respectful = checks.find_markers(norm, _RESPECTFUL)
        claims = checks.find_markers(norm, _CHANGE_CLAIMS)
        problems = []
        if len(response.split()) < MIN_RESPONSE_WORDS:
            problems.append(f"response too short (at least {MIN_RESPONSE_WORDS} words)")
        rude = checks.find_markers(norm, _RUDE)
        if rude and not ("we disagree" in rude and "respectfully disagree" in norm):
            problems.append("impolite/defensive wording: " + ", ".join(rude))
        strong = checks.find_markers(norm, ASSERTIVE_MARKERS)
        if strong:
            problems.append("assertive wording: " + ", ".join(strong))
        if checks.cited_ids(response) or checks.DATA_RE.search(response):
            problems.append("no [N-xxxx] / [D:...] tags in a response (cite literature in the manuscript and "
                            "name the section in the response)")
        if action == ResponseAction.REVISED and not n_changes:
            problems.append("action='revised' but there is no change for this comment at all "
                            "(revise_for_comment first)")
        if action != ResponseAction.REVISED and n_changes:
            problems.append(f"{n_changes} change(s) recorded for this comment; action must be 'revised'")
        if action != ResponseAction.REVISED and claims:
            problems.append("claims a change although none was made: " + ", ".join(claims))
        if action == ResponseAction.DECLINED:
            if not respectful:
                problems.append("a declined request needs respectful wording (e.g. 'respectfully', "
                                "'we appreciate', 'thank you for your understanding')")
            if len(response.split()) < MIN_DECLINE_WORDS:
                problems.append(f"a declined request needs a justification of at least {MIN_DECLINE_WORDS} words")
        if problems:
            raise ValueError(f"Response to {comment_id} rejected: " + "; ".join(problems))
        with db.transaction():
            db.execute("UPDATE rev_comments SET response=?, action=?, status='answered' WHERE id=?",
                       (response, action, comment_id))
        warn = "" if respectful else "\nWARNING: no thanks/appreciation; add a polite opening"
        left = db.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=? AND status='open'",
                          (c["round"],)).fetchone()["n"]
        return f"ok {comment_id}: {action}; open comments: {left}" + warn


# ───────────── Highlighted text ─────────────

_TOKEN_RE = re.compile(r"\$[^$\n]+\$\S*|\[\[[^\]\n]+\]\]|\[[^\]\n]*\]\S*|@\S+|\S+|\s+")


def _mark(tokens: list[str]) -> str:
    """Wraps inserted words in [ ... ]{.mark}; line breaks are never inside a mark."""
    out, buf = [], []

    def flush():
        if not buf:
            return
        s = "".join(buf)
        lead = s[:len(s) - len(s.lstrip())]
        trail = s[len(s.rstrip()):]
        core = s.strip()
        out.append(lead + (f"[{core}]{{.mark}}" if core else "") + trail)
        buf.clear()

    for t in tokens:
        if "\n" in t:
            flush()
            out.append(t)
        else:
            buf.append(t)
    flush()
    return "".join(out)


def highlight_changes(old: str, new: str) -> str:
    """The new text with parts added/changed relative to the old one marked with Pandoc .mark (Word: yellow,
    LaTeX: \\hl). Headings and object placements are never marked."""
    a, b = _TOKEN_RE.findall(old or ""), _TOKEN_RE.findall(new or "")
    out = []
    for op, _, _, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        seg = "".join(b[j1:j2])
        if op in ("insert", "replace") and seg.strip():
            out.append("\n".join(
                ln if checks.PLACE_RE.fullmatch(ln.strip() or "x") or ln.lstrip().startswith("#") or not ln.strip()
                else _mark(_TOKEN_RE.findall(ln))
                for ln in seg.split("\n")))
        else:
            out.append(seg)
    return "".join(out)


# ───────────── Revision package ─────────────

class RevisionPackage:
    """Exports the revised manuscript, the highlighted manuscript and the response letter of the open round."""

    def __init__(self, db: Database):
        self.db = db
        self.round = ReviewerResponse(db)

    def response_letter(self, rnd: int) -> str:
        db = self.db
        lang = current_language(db)
        T = for_lang(RESPONSE_LETTER_LABELS, lang.code)
        titles = {r["id"]: r["title"] for r in db.execute("SELECT id, title FROM sections")}
        md = (f"---\ntitle: {json.dumps(T['title'], ensure_ascii=False)}\n"
              f"subtitle: {json.dumps(db.get_meta('title'), ensure_ascii=False)}\n"
              f"lang: {json.dumps(lang.pandoc)}\n---\n\n{T['intro']}\n\n")
        rows = db.execute("SELECT * FROM rev_comments WHERE round=? ORDER BY ord", (rnd,)).fetchall()
        for who in sorted({r["reviewer"] for r in rows}, key=lambda x: (x != "Editor", x)):
            head = T["editor"] if who == "Editor" else f"{T['reviewer']} {who.split()[-1]}"
            md += f"# {head} {{.unnumbered}}\n\n"
            for k, r in enumerate([x for x in rows if x["reviewer"] == who], 1):
                md += f"**{T['comment']} {k}.** *{r['text'].strip()}*\n\n"
                md += f"**{T['response']}:** {r['response'] or '—'}\n\n"
                targets = [t["target"] for t in db.execute(
                    "SELECT DISTINCT target FROM rev_changes WHERE comment_id=? ORDER BY target", (r["id"],))]
                where = "; ".join(T["abstract"] if t == "abstract" else f"{T['section']} {t} ({titles.get(t, '')})"
                                  for t in targets) or T["none"]
                md += f"*{T['changes']}:* {where}\n\n"
        return md + f"{T['closing']}\n"

    def export(self, formats: list[str], out_root: str | Path = "export", force: bool = False) -> list[str]:
        db = self.db
        rnd = self.round.current_round()
        if not db.execute("SELECT 1 FROM rev_comments WHERE round=?", (rnd,)).fetchone():
            raise ValueError("No reviewer comments in this round: run 'manuscript run respond --go' first.")
        open_ = [r["id"] for r in db.execute(
            "SELECT id FROM rev_comments WHERE round=? AND status='open' ORDER BY ord", (rnd,))]
        if open_ and not force:
            raise ValueError(f"Unanswered comment(s): {', '.join(open_)}. 'manuscript run respond --go' or --force.")
        journal, pub = db.get_meta("submit_journal"), db.get_meta("submit_publisher")
        anonymous = db.get_meta("submit_anonymous") == "1"
        base = self.round.baseline()
        # Unless a reviewer asked, abstract and highlights stay unchanged: current at baseline → still current
        h = body_hash(db)
        with db.transaction():
            if base.get("abstract_current"):
                db.set_meta("abstract_basis", h)
            if base.get("highlights_current"):
                db.set_meta("highlights_basis", h)
        sub = REVISION_DIR.format(round=rnd)
        lines = SubmissionPackage(db).export(formats, out_root, journal, pub, anonymous, subdir=sub)
        out = Path(out_root) / pub / sub
        pdc = pandoc.Pandoc(out)
        files: list[str] = []
        if db.get_meta("resp_highlight") == "1":
            files += self._highlighted_manuscript(pdc, pub, anonymous, base, formats)
        (out / "response_to_reviewers.md").write_text(self.response_letter(rnd), encoding="utf-8")
        files += pdc.convert_documents("response_to_reviewers.md", "response_to_reviewers", formats)
        current = {r["id"]: r["text"] for r in db.execute("SELECT id, text FROM sections")}
        untouched = [sid for sid, t in base.get("sections", {}).items() if t == current.get(sid)]
        changed = sorted(set(base.get("sections", {})) - set(untouched))
        with db.transaction():
            db.set_meta("resp_exported", "1")
        head = (f"Revision package {rnd} → {out}\n  changed sections: {', '.join(changed) or '-'}; "
                f"unchanged: {len(untouched)}")
        return [head, *[f"  {f}" for f in files], *lines]

    def _highlighted_manuscript(self, pdc: pandoc.Pandoc, pub: str, anonymous: bool, base: dict,
                                formats: list[str]) -> list[str]:
        db = self.db
        current = {r["id"]: r["text"] for r in db.execute("SELECT id, text FROM sections")}
        marked = {sid: highlight_changes(base.get("sections", {}).get(sid, ""), t) for sid, t in current.items()}
        ab = db.get_meta("abstract")
        ab_marked = highlight_changes(base.get("abstract", ""), ab) if ab and ab != base.get("abstract", "") else None
        info = AuthorRegistry(db).load()
        lang_key = current_language(db).code
        md = export.build_sources(db, lambda p: f"figures/{Path(p).name}", section_texts=marked, abstract=ab_marked,
                                  author_block="" if anonymous else author_block_markdown(info, lang_key),
                                  declarations=manuscript_declarations(info, lang_key, anonymous)).markdown
        (pdc.out / "highlighted_manuscript.md").write_text(md, encoding="utf-8")
        csl, _ = export.ensure_csl(db)
        ref = pandoc.reference_docx(db, pub)
        return pdc.convert_documents("highlighted_manuscript.md", "highlighted_manuscript", formats,
                                     pandoc.citeproc_args(csl) + (["--reference-doc", str(ref.resolve())] if ref else []))
