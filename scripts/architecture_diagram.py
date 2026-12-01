"""Architecture diagram of the manuscript system: writes architecture.svg and architecture.png to the project root.

    .venv\\Scripts\\python scripts\\architecture_diagram.py              # architecture.svg + architecture.png
    .venv\\Scripts\\python scripts\\architecture_diagram.py --out docs   # into another folder

The PNG is rendered headless (2x scale) with an installed Chrome or Edge; without a browser only the SVG is written.
The counts in the footer and the role models are read from the code; the stages, layers and files drawn are kept
here by hand: update them when the code changes.
"""
import argparse
import re
import shutil
import subprocess
import tempfile
from html import escape
from pathlib import Path

from manuscript.agents.planning import StagePlanner
from manuscript.agents.roles import ALL_TOOLS, ROLES
from manuscript.publishing.publishers import PUBLISHERS
from manuscript.storage.database import SCHEMA

W = 1600
C = dict(bg="#f5f7fa", surface="#ffffff", sunk="#eef1f5", ink="#15202b", muted="#5b6878", line="#cfd6de",
         accent="#1f56c9", accent_soft="#e4ecfb", gate="#b5650b", gate_soft="#fcefdc",
         opus="#5b3cc4", sonnet="#0f7b6c", haiku="#a8392f", user="#3d4a57", code="#1f56c9")
SANS = "'Segoe UI', 'Inter', Arial, sans-serif"
MONO = "Consolas, 'Cascadia Mono', monospace"

out: list[str] = []


def t(x, y, s, size=13, weight=400, fill=None, family=SANS, anchor="start", ls=0):
    out.append(f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
               f'fill="{fill or C["ink"]}" text-anchor="{anchor}" letter-spacing="{ls}">{escape(s)}</text>')


def rect(x, y, w, h, fill, stroke=None, r=8, dash=None, sw=1):
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}"'
               + (f' stroke="{stroke}" stroke-width="{sw}"' if stroke else "")
               + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")


def mono_w(s, size=11.5):
    return len(s) * size * 0.55


def pill(x, y, s, fill=None, dot=None, size=11.5, h=22):
    w = mono_w(s, size) + (26 if dot else 16)
    rect(x, y, w, h, fill or C["sunk"], r=h / 2 if dot else 5)
    tx = x + 8
    if dot:
        out.append(f'<circle cx="{x + 11}" cy="{y + h / 2}" r="4" fill="{dot}"/>')
        tx = x + 20
    t(tx, y + h / 2 + 4, s, size=size, family=MONO)
    return w


def arrow(x1, y1, x2, y2, color=None, dash=None, sw=1.6):
    out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color or C["muted"]}" stroke-width="{sw}"'
               + (f' stroke-dasharray="{dash}"' if dash else "") + ' marker-end="url(#ah)"/>')


def model(role: str) -> str:
    return ROLES[role].model


# ── Title + legend ──
t(48, 66, "Manuscript Production Pipeline", size=34, weight=700)
t(48, 94, "Deterministic orchestrator · MCP tools isolated per role · a check layer that uses no model",
  size=15, fill=C["muted"])
lx = 1000
for name, col in (("Opus", C["opus"]), ("Sonnet", C["sonnet"]), ("Haiku", C["haiku"]),
                  ("User", C["user"]), ("Code · 0 tokens", C["code"])):
    out.append(f'<circle cx="{lx + 5}" cy="62" r="5" fill="{col}"/>')
    t(lx + 15, 66, name, size=12.5, fill=C["muted"])
    lx += 28 + len(name) * 6.7
rect(1000, 80, 12, 12, C["gate_soft"], C["gate"], r=2)
t(1018, 91, "Gate: the stage does not run until its condition holds", size=12.5, fill=C["muted"])

# ── 1 · Stages ──
t(48, 142, "1 · END-TO-END FLOW", size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
PH = [
    ("01", ["Planning"], [("user", "user"), ("planner", model("planner"))],
     ["language · style · type", "outline · brief"], ["no planning until", "settings are chosen"]),
    ("02", ["Literature"], [("researcher", model("researcher"))],
     ["sources · notes (levels 1-3)", "+ roles' source requests"], ["notes threshold", "per section 3–8"]),
    ("03", ["Experiment", "pipeline"],
     [("engineer", model("engineer")), ("reviewer1", model("reviewer1")), ("reviewer2", model("reviewer2"))],
     ["design→smoke→pilot", "code review ≤2 → main"], ["no main run without", "pilot + review"]),
    ("04", ["Writing"], [("writer", model("writer"))], ["waves: body → discussion", "→ introduction"],
     ["results/ empty:", "no writing"]),
    ("05", ["Cards and", "verification"], [("summarizer", model("summarizer")), ("verifier", model("verifier"))],
     ["section cards", "issue records"], None),
    ("06", ["Blind review", "loop"],
     [("reviewer1", model("reviewer1")), ("reviewer2", model("reviewer2")), ("editor", model("editor")),
      ("writer", model("writer"))],
     ["decision · needless asks", "dropped: dismiss_issue"], ["xref errors: not", "sent to reviewers"]),
    ("07", ["Finishing"],
     [("writer", model("writer")), ("humanizer", model("humanizer")), ("copyeditor", model("copyeditor")),
      ("submission", model("submission"))],
     ["abstract → humanize", "→ copyedit → cover"], ["does not start", "without “accept”"]),
    ("08", ["Submission", "package"], [("user", "user"), ("pandoc", "code")],
     ["export/<publisher>/", ".tex · .pdf · .docx"], None),
    ("09", ["Response to", "reviewers"],
     [("decision letter", "user"), ("responder", model("responder")), ("engineer", model("engineer"))],
     ["revision_<n>/", "highlighted · response"], ["no export while", "items are open"]),
]
NW, GAP, NY, NH = 151, 18, 186, 190
for i, (no, name, roles, outs, gate) in enumerate(PH):
    x = 48 + i * (NW + GAP)
    loop, after = no == "06", no == "09"
    rect(x, NY, NW, NH, C["surface"], C["accent"] if loop else C["line"], r=10, dash="5 4" if after else None,
         sw=2 if loop else 1)
    t(x + 12, NY + 22, no, size=12, weight=700, fill=C["accent"], family=MONO)
    for k, ln in enumerate(name):
        t(x + 12, NY + 44 + k * 18, ln, size=14.5, weight=600)
    for k, (r, m) in enumerate(roles):
        pill(x + 10, NY + 84 + k * 25, r, dot=C[m], size=11)
    for k, ln in enumerate(outs):
        t(x + NW / 2, NY + NH + 20 + k * 15, ln, size=11.5, fill=C["muted"], anchor="middle",
          family=MONO if any(ch in ln for ch in "[/.") else SANS)
    if gate:
        gy = NY + NH + 46
        rect(x + 8, gy, NW - 16, 40, C["gate_soft"], C["gate"], r=6)
        for k, ln in enumerate(gate):
            t(x + NW / 2, gy + 17 + k * 14, ln, size=11, fill=C["gate"], anchor="middle", weight=600 if k == 0 else 400)
    if i < len(PH) - 1:
        arrow(x + NW + 1, NY + NH / 2, x + NW + GAP - 2, NY + NH / 2, dash="4 3" if no == "08" else None)
# loop arc (stage 06)
x6 = 48 + 5 * (NW + GAP)
out.append(f'<path d="M {x6 + NW - 26} {NY} C {x6 + NW - 26} {NY - 34}, {x6 + 26} {NY - 34}, {x6 + 26} {NY - 4}" '
           f'fill="none" stroke="{C["accent"]}" stroke-width="1.8" marker-end="url(#aha)"/>')
t(x6 + NW / 2, NY - 30, "review → decide → revise", size=11, fill=C["accent"], anchor="middle", family=MONO)
# the decision letter comes from the journal
x9 = 48 + 8 * (NW + GAP)
t(x9 + NW / 2, NY - 12, "journal decision", size=11, fill=C["muted"], anchor="middle")

# ── 2 · Layers: one row per package group, top = closest to the user ──
AY = 520
t(48, AY - 10, "2 · LAYERS  (src/manuscript/)", size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
LAYERS = [
    ("Interface", "cli/ · office/", ["manuscript CLI", "command registry", "run <stage> --go", "auto · guide",
                                     "3D office (live)", "Claude Code (admin)"], False),
    ("Agents", "agents/", ["Orchestrator", "StagePlanner → Job", "StageGates", "JobQueue", "Autopilot",
                           "claude -p", "mcp_session"], False),
    ("MCP server", "mcp_server/", ["tools visible per role", "role + task instructions", "language/style rules",
                                   "blind review isolation"], False),
    ("Tools", "mcp_server/tools/", ["Toolbox", "section / patch", "note (verbatim)", "screening · chain",
                                    "objects", "review · decision", "abstract"], False),
    ("Domain", "experiment/ literature/", ["experiment pipeline", "runner · devices", "ingest · semantic",
                                           "results/ import", "profiles: language · style"], False),
    ("Checks · 0 tokens", "quality/", ["citation · number · quote", "xref", "term · abbreviation",
                                       "hedging · AI pattern", "reporting verb", "meaning kept"], True),
    ("Data", "storage/ · SQLite WAL", ["Database", "sections", "sources · pages", "notes · FTS5 · MiniLM",
                                       "tasks · issues", "reviews", "runs", "legacy upgrade"], False),
    ("Output engine", "publishing/", ["assembly", "Pandoc 3", "citeproc + CSL", "publisher LaTeX template",
                                      "xelatex / pdflatex", "revision package"], False),
]
LX, LW, LH = 64, 1064, 58
for k, (name, sub, tags, check) in enumerate(LAYERS):
    y = AY + k * LH
    rect(LX, y, LW, LH, C["accent_soft"] if check else C["surface"], C["line"], r=0)
    t(LX + 16, y + 26, name, size=14.5, weight=600)
    t(LX + 16, y + 44, sub, size=11.5, fill=C["muted"], family=MONO)
    px = LX + 222
    for tag in tags:
        if px + mono_w(tag, 11.5) + 16 > LX + LW - 12:
            print("DOES NOT FIT:", name, tag)
            continue
        px += pill(px, y + 18, tag, fill=C["surface"] if check else C["sunk"], size=11.5) + 8
LAYERS_H = LH * len(LAYERS)
out.append(f'<rect x="{LX}" y="{AY}" width="{LW}" height="{LAYERS_H}" rx="10" fill="none" stroke="{C["line"]}"/>')
# request flow arrow
arrow(46, AY + 10, 46, AY + LAYERS_H - 8, color=C["accent"], sw=2)
out.append(f'<text x="38" y="{AY + LAYERS_H / 2}" font-family="{MONO}" font-size="11" fill="{C["accent"]}" '
           f'text-anchor="middle" transform="rotate(-90 38 {AY + LAYERS_H / 2})">request flow</text>')

# right column
RX, RW = 1176, 376


def side(y, title, rows, h):
    rect(RX, y, RW, h, C["surface"], C["line"], r=10)
    t(RX + 16, y + 26, title, size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
    for k, (a, b) in enumerate(rows):
        t(RX + 16, y + 52 + k * 24, a, size=13, weight=600, family=MONO if "/" in a or "." in a else SANS)
        t(RX + RW - 16, y + 52 + k * 24, b, size=12, fill=C["muted"], anchor="end")


side(AY, "EXTERNAL SERVICES", [("Claude", "Opus · Sonnet · Haiku"), ("OpenAlex", "search · abstract · OA PDF"),
                               ("Crossref", "source metadata"), ("CSL repository", "citation styles")], 4 * LH - 8)
side(AY + 4 * LH + 8, "LOCAL FILES", [("app/", "code · recorded runs"), ("results/", "tables · figures · provenance"),
                                      ("data/manuscript.db", "shared state"), ("authors.json", "hidden from agents"),
                                      ("roles/*.json", "MCP config per role"), ("data/templates/", "publisher classes"),
                                      ("export/", "submission + revision")],
     LAYERS_H - 4 * LH - 8)
# connections from a layer to the right column
for row, lab in ((1.5, "session"), (4.5, "HTTP"), (6.5, "reads"), (7.5, "writes")):
    y = AY + row * LH
    arrow(LX + LW + 2, y, RX - 4, y)
    t((LX + LW + RX) / 2, y - 6, lab, size=10.5, fill=C["muted"], anchor="middle", family=MONO)

# ── 3 · Safeguards ──
GY = AY + LAYERS_H + 50
t(48, GY - 10, "3 · SAFEGUARDS AGAINST FABRICATION", size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
G = [("Closed world", "cites only notes in the database"), ("Verbatim quote", "not in the source: rejected"),
     ("Number check", "every number in a note or data"), ("Role isolation", "blind review at tool level"),
     ("Meaning kept", "citations · numbers · quotes"), ("Only what was asked", "a patch tied to a review item")]
gw = (1504 - 5 * 14) / 6
for k, (a, b) in enumerate(G):
    x = 48 + k * (gw + 14)
    rect(x, GY, gw, 70, C["surface"], C["line"], r=10)
    out.append(f'<rect x="{x}" y="{GY + 14}" width="3" height="42" fill="{C["accent"]}"/>')
    t(x + 16, GY + 31, a, size=14, weight=600)
    t(x + 16, GY + 52, b, size=12, fill=C["muted"])

H = GY + 70 + 74
N_TABLES = len(re.findall(r"CREATE TABLE", SCHEMA))
t(48, H - 26, f"{len(ROLES)} roles · {len(ALL_TOOLS)} MCP tools · {N_TABLES} SQLite tables · "
              f"{len(StagePlanner.stages())} orchestrator stages · {len(PUBLISHERS)} publisher templates",
  size=12.5, fill=C["muted"])
t(W - 48, H - 26, "source: src/manuscript/", size=12.5, fill=C["muted"], anchor="end", family=MONO)

svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
       f'<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
       f'<path d="M0,0 L10,5 L0,10 z" fill="{C["muted"]}"/></marker>'
       f'<marker id="aha" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
       f'<path d="M0,0 L10,5 L0,10 z" fill="{C["accent"]}"/></marker></defs>'
       f'<rect width="{W}" height="{H}" fill="{C["bg"]}"/>' + "".join(out) + "</svg>")


def _browser() -> str | None:
    for name in ("chrome", "msedge", "google-chrome", "chromium"):
        if shutil.which(name):
            return shutil.which(name)
    for path in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                 r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                 r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(path).is_file():
            return path
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate the manuscript architecture diagram")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1]),
                    help="output folder (default: the project root)")
    ap.add_argument("--name", default="architecture", help="file name (without extension)")
    a = ap.parse_args()
    out_dir = Path(a.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path, png_path = out_dir / f"{a.name}.svg", out_dir / f"{a.name}.png"
    svg_path.write_text(svg, encoding="utf-8")
    print(f"SVG: {svg_path}")
    exe = _browser()
    if not exe:
        print("Chrome/Edge not found: PNG skipped (open the SVG in a browser and export it).")
        return
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "diagram.html"
        page.write_text(f'<!doctype html><meta charset="utf-8"><style>html,body{{margin:0;background:{C["bg"]}}}'
                        f'</style>{svg}', encoding="utf-8")
        shot = Path(tmp) / "shot.png"
        subprocess.run([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
                        f"--window-size={W},{H}", f"--user-data-dir={Path(tmp) / 'profile'}",
                        f"--screenshot={shot}", page.as_uri()],
                       capture_output=True, timeout=120)
        if not shot.is_file():
            print("PNG not produced (the browser took no screenshot).")
            return
        shutil.copyfile(shot, png_path)
    print(f"PNG: {png_path} ({2 * W}x{2 * H})")


if __name__ == "__main__":
    main()
