"""Tries a new/changed publisher template WITHOUT touching the real project.

    .venv\\Scripts\\python .claude\\skills\\add-journal-template\\scripts\\try_export.py <publisher> "<Journal Name>" [--out FOLDER]

- data/manuscript.db is copied to a temporary folder (so saving the submission choices leaves the user's alone).
- A sample authors.json is written (Turkish characters, an apostrophe, & and two affiliations).
- Both a NAMED and an ANONYMOUS package are produced (latex + pdf); result lines, PDF status and a chktex summary
  are printed.
- data/templates/<publisher>/ is copied too when present, so the class file is found.
Exit code 1 when the named or anonymous .tex could not be produced.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]          # project root
sys.path.insert(0, str(ROOT / "src"))

from manuscript.publishing.authors import AUTHORS_FILE  # noqa: E402
from manuscript.publishing.publishers import PUBLISHERS  # noqa: E402
from manuscript.publishing.submission import SubmissionPackage  # noqa: E402
from manuscript.storage.database import DEFAULT_DB_PATH, Database  # noqa: E402

AUTHORS = {
    "authors": [
        {"name": "Ayşe Yılmaz", "affiliations": [1, 2], "email": "ayse@uni.edu.tr",
         "orcid": "0000-0001-2345-6789", "corresponding": True},
        {"name": "John O'Brien", "affiliations": [2], "email": "john@ex.ac.uk", "orcid": ""},
    ],
    "affiliations": ["Department of Psychology, Bitlis Eren University, Bitlis, Türkiye",
                     "School of Education & Training, Example University, London, UK"],
    "running_title": "Short title",
    "funding": "Grant 123 & Co.", "conflicts": "None.", "acknowledgements": "We thank İsmail Çağlar.",
    "author_contributions": "AY designed the study.", "data_availability": "On request.", "ethics": "",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("publisher")
    ap.add_argument("journal")
    ap.add_argument("--out", help="Output folder (default: a temporary folder, not deleted)")
    a = ap.parse_args()
    if a.publisher not in PUBLISHERS:
        print(f"Unknown publisher: {a.publisher}. Registered: {', '.join(PUBLISHERS)}")
        return 1
    src_db = ROOT / DEFAULT_DB_PATH
    if not src_db.is_file():
        print(f"{src_db} not found: a project database is needed first.")
        return 1

    work = Path(a.out).resolve() if a.out else Path(tempfile.mkdtemp(prefix="journal_template_"))
    (work / "data").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_db, work / DEFAULT_DB_PATH)
    for sub in ("csl", "datasets"):
        if (ROOT / "data" / sub).is_dir():
            shutil.copytree(ROOT / "data" / sub, work / "data" / sub, dirs_exist_ok=True)
    tpl = ROOT / "data" / "templates" / a.publisher
    if tpl.is_dir():
        shutil.copytree(tpl, work / "data" / "templates" / a.publisher, dirs_exist_ok=True)
    (work / AUTHORS_FILE).write_text(json.dumps(AUTHORS, ensure_ascii=False, indent=2), encoding="utf-8")

    db = Database(work / DEFAULT_DB_PATH)
    ok = True
    for label, anon in (("named", False), ("anonymous", True)):
        out_root = work / f"export_{label}"
        print(f"\n=== {label.upper()} → {out_root / a.publisher}")
        try:
            lines = SubmissionPackage(db).export(["latex", "pdf"], out_root, a.journal, a.publisher, anon)
        except Exception as e:  # noqa: BLE001
            print(f"ERROR: {type(e).__name__}: {e}")
            ok = False
            continue
        print("\n".join(lines))
        tex = out_root / a.publisher / "manuscript.tex"
        if not tex.is_file():
            ok = False
            continue
        body = tex.read_text(encoding="utf-8")
        if anon:
            leaks = [s for s in ("Yılmaz", "O'Brien", "ayse@", "Bitlis Eren") if s in body]
            if leaks:
                print(f"ANONYMITY VIOLATION: {leaks}")
                ok = False
        else:
            missing = [s for s in ("Yılmaz", "O'Brien", "ayse@uni.edu.tr", "Bitlis Eren", "Education \\& Training")
                       if s not in body]
            if missing:
                print(f"Missing from the named .tex: {missing}")
        chk = shutil.which("chktex")
        if chk:
            r = subprocess.run([chk, "-q", "-n1", "-n2", "-n8", "-n24", "-n36", "manuscript.tex"],
                               cwd=tex.parent, capture_output=True, text=True, encoding="utf-8", errors="replace")
            warns = [ln for ln in r.stdout.splitlines() if ln.startswith(("Warning", "Error"))]
            print(f"chktex: {len(warns)} warning(s)" + "".join(f"\n  {w}" for w in warns[:8]))
    print(f"\nWorking folder: {work}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
