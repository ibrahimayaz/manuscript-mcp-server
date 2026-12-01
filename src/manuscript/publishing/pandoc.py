"""Running Pandoc and LaTeX for the export packages."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from manuscript.results import project_root
from manuscript.storage.database import Database

PDF_ARGS = ["--pdf-engine=xelatex", "-V", "geometry:margin=2.5cm"]   # plain documents (letters, title page)
_TEMP_LATEX_EXTS = (".aux", ".log", ".out", ".spl", ".toc")


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)


def template_dir(db: Database) -> Path:
    """data/templates/ of the project: official publisher files and reference.docx."""
    return project_root(db) / "data" / "templates"


def reference_docx(db: Database, publisher: str) -> Path | None:
    root = template_dir(db)
    return next((p for p in (root / publisher / "reference.docx", root / "reference.docx") if p.is_file()), None)


def citeproc_args(csl: Path | None, bibliography: str = "references.bib") -> list[str]:
    return ["--citeproc", "--bibliography", bibliography] + (["--csl", str(Path(csl).resolve())] if csl else [])


class Pandoc:
    """Pandoc runs inside one output folder, so file names stay relative (figures/..., references.bib)."""

    def __init__(self, out: Path):
        exe = shutil.which("pandoc")
        if not exe:
            raise SystemExit("Pandoc not found: https://pandoc.org/installing.html")
        self.exe = exe
        self.out = out

    def convert(self, src: str, target: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
        return run([self.exe, src, *(extra or []), "-o", target], self.out)

    def convert_documents(self, src: str, stem: str, formats: list[str], extra: list[str] | None = None) -> list[str]:
        """src → <stem>.docx (always) and <stem>.pdf (when 'pdf' is requested). Returns file/status lines."""
        files = []
        for fmt in ("docx", "pdf"):
            if fmt == "pdf" and "pdf" not in formats:
                continue
            r = self.convert(src, f"{stem}.{fmt}", (PDF_ARGS if fmt == "pdf" else []) + (extra or []))
            files.append(f"{stem}.{fmt}" if r.returncode == 0 else f"{stem}.{fmt}: ERROR {r.stderr.strip()[-300:]}")
        return files

    def common_latex_partial(self) -> tuple[str, bool]:
        """Pandoc's common.latex partial (tables, figures, citeproc definitions) without its babel block: the
        language is loaded separately via \\PassOptionsToPackage so it does not clash with the class.
        Returns (text, babel_removed)."""
        r = run([self.exe, "--print-default-data-file", "templates/common.latex"])
        if r.returncode != 0:
            raise SystemExit("Pandoc 3.x required (templates/common.latex not found).")
        text, n = re.subn(r"\$if\(lang\)\$.*?\n\$endif\$\n(?=\$--\n\$-- pagestyle)", "", r.stdout, flags=re.S)
        return text, n == 1


def class_available(out: Path, cls: str | None) -> bool:
    """The LaTeX class is in the output folder or in the TeX distribution."""
    if cls is None or (out / cls).is_file():
        return True
    if "/" in cls:
        return False
    kp = shutil.which("kpsewhich")
    if not kp:
        return False
    return bool(run([kp, cls]).stdout.strip())


def compile_latex(engine: str, tex_name: str, cwd: Path) -> tuple[bool, str]:
    """(ok, error summary). Two passes for labels and references; temporary files are removed on success."""
    exe = shutil.which(engine)
    if not exe:
        return False, f"{engine} not found"
    for _ in range(2):
        r = run([exe, "-interaction=nonstopmode", "-halt-on-error", tex_name], cwd)
        if r.returncode != 0:
            log = cwd / Path(tex_name).with_suffix(".log")
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
            errs = [ln for ln in tail if ln.startswith("!")][:3] or tail[-5:]
            return False, " | ".join(e.strip() for e in errs) + f" (details: {log.name})"
    for ext in _TEMP_LATEX_EXTS:
        (cwd / Path(tex_name).with_suffix(ext)).unlink(missing_ok=True)
    return True, ""
