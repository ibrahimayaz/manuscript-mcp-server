---
name: add-journal-template
description: Adds a new journal/publisher LaTeX template to the manuscript project's export, or fixes an existing one (IEEE, Wiley, Taylor & Francis, Frontiers, Elsevier/Springer/MDPI variants, etc.). Use for requests like "add a template for journal X", "produce LaTeX for publisher Y", "the export does not support journal Z", "author/abstract/keywords come out wrong in the template". Not for a one-off export (that is `manuscript export`), but for adding template support to the code permanently.
---

# Adding a journal template

The export is deterministic code (`src/manuscript/publishing/`). This skill does **not** have LaTeX written by
hand: it adds the new publisher to the code and tests it, so every later export gives the same output without
spending tokens.

| File | Role |
|---|---|
| `publishers.py` | `Publisher` entries (`PUBLISHERS`), `guess_publisher()`, `MDPI_JOURNAL_KEYS` / `mdpi_key()` |
| `latex_templates.py` | front-matter builders registered with `@front_matter("<key>")`, `LatexTemplateBuilder`, `tex()` |
| `submission.py` | `SubmissionPackage.export()`: runs everything, publisher-specific warnings (`_style_warnings`) |
| `authors.py` | `AuthorInfo` / `Author` read from `authors.json` |

## 0. Decide: new publisher, or a journal of an existing publisher?

First look at the `PUBLISHERS` keys (free-format, elsevier, springer, nature, scientific-reports, mdpi, sage).

| Situation | What to do |
|---|---|
| The journal uses an existing publisher's class (e.g. an Elsevier journal) | Only add a mapping to `guess_publisher()` (if needed). Steps 5–6. |
| MDPI journal whose key is not listed | Add `"journal name in lower case": "cls key"` to `MDPI_JOURNAL_KEYS`. Verify the key against the `\DeclareOption`/journal list in `Definitions/mdpi.cls`. Steps 5–6. |
| The publisher's class is different (its `.cls` is not listed) | Full flow: steps 1–7. |
| Bug in an existing template | Fix the corresponding front-matter builder, steps 5–6. |

If unsure, ask the user: the journal name and which official LaTeX template it uses.

## 1. Get the official template

- Find the official source (the publisher's "LaTeX author support/template" page or the official Overleaf
  template). Note the URL for the `download_hint` of the `Publisher` entry.
- Class files are **not bundled into `src/` for licensing reasons**. Ask the user to unpack the template into
  `data/templates/<publisher-key>/` (or download it yourself if the user allows). The export copies this folder
  as is into the output (except `reference.docx`), keeping sub-folders (e.g. MDPI `Definitions/mdpi.cls`).
- Classes that ship with the TeX distribution (`kpsewhich <name>.cls` finds them) need no copy.

## 2. Read the class: extract the front-matter contract

Read the template's sample `.tex` and the `.cls` and note:

- `\documentclass` options: review/double-spacing mode (`review`, `submit`, `manuscript`...), numbered vs.
  author-date citation option, journal selector key.
- Macros for title, author, affiliation, corresponding author, e-mail, ORCID and their **order**.
- Abstract and keyword format: environment (`\begin{abstract}`) or macro (`\abstract{}`), keyword separator
  (`, ` / `; ` / ` \sep `).
- Whether `\maketitle` is needed, before or after `\begin{document}`.
- Engine: pdflatex (most) or xelatex/lualatex.
- Whether the class itself loads `natbib`/`biblatex`/`hyperref`/`babel` (clash risk).
- Recommended CSL (e.g. `nature`, `ieee`, `apa`), abstract word limit.

## 3. `Publisher` entry (`publishers.py`)

```python
Publisher("ieee", "IEEE (IEEEtran)", "IEEEtran.cls", "pdflatex",
          "Where to download it + URL (written to PREPARATION.md)",
          csl="ieee",            # optional: recommended CSL → warning when a different style is selected
          numeric=True,          # optional: warning unless citations are numbered
          abstract_max=250,      # optional: abstract word limit warning
          highlights_chars=85),  # optional: character limit per highlight
```

- The key is lower case with hyphens; the output folder becomes `export/<key>/`.
- `cls`: path relative to the output folder (like `Definitions/mdpi.cls`) or a name looked up in the TeX
  distribution. `None` only for formats that need no extra files.

## 4. Front-matter builder (`latex_templates.py`)

```python
@front_matter("ieee")
def _ieee(ctx: FrontMatterContext) -> FrontMatter:
    ...
    return FrontMatter(preamble, head, body)
```

- `preamble`: `\documentclass[...]{...}` + `FONTS` + class-specific packages. Pandoc's `common.latex` partial
  (tables, figures, citeproc definitions), `amsmath` and `hyperref` are added automatically afterwards.
- `head`: what comes **before** `\begin{document}` (title/author macros in most classes).
- `body`: what comes **after** `\begin{document}`, before the text (`\maketitle`, frontmatter environment...).

Placeholders (turned into Pandoc variables):

| Placeholder | Meaning |
|---|---|
| `@@TITLE@@` | manuscript title |
| `@@ABSTRACT@@` | abstract |
| `@@IFABSTRACT@@ ... @@ENDIF@@` | skipped when there is no abstract (not written yet); the abstract **and the keywords** must be inside this block |
| `@@KEYWORDS:<separator>@@` | keywords joined with the separator (`@@KEYWORDS:, @@`, `@@KEYWORDS: \sep @@`) |

Rules:

- Every user-supplied text (author name, affiliation, e-mail, journal name, running title) is escaped with
  **`tex()`**. The test data contains affiliations/names with `&`, `_`, `%`, `'`.
- Write `$` normally (`$^{1}$`): the template builder turns them into `$$` for Pandoc.
- **Anonymous**: `ctx.anonymous` is true and `ctx.authors` / `ctx.affiliations` are empty. No name, e-mail or
  affiliation may be written. If the class requires an empty author macro, give it empty (`\author{}`); do not
  drop the line.
- Corresponding author: `ctx.info.corresponding` (there is always one; otherwise the first author is
  assigned). Its label in the manuscript language: `ctx.corresponding_label`.
- `Author` fields: `name`, `given_names`, `surname`, `email`, `orcid`, `corresponding`, `affiliations` (1-based
  positions in `ctx.affiliations`; `affiliation_marks` joins them with commas).
- Citation family for class options: `ctx.family` (`"numeric"`, `"author-date"`, `"author-page"`); see the
  springer and sage builders.
- If a journal selector key is needed, write a table + helper like MDPI's and add a warning for unlisted
  journals in `SubmissionPackage._style_warnings` (next to the MDPI warning).
- References are rendered into the text by citeproc; `\bibitem[\citeproctext]` lines are turned into `\item[]`
  afterwards. This usually works even if the class loads `natbib`/`biblatex`; if not, disable it with a class
  option in the preamble, do not touch body generation.

## 5. Other touch points

- `guess_publisher()`: guessing the publisher from the journal name (only clear, unambiguous mappings).
- The CLI `--publisher` help (`src/manuscript/cli/commands/submission.py`) lists `PUBLISHERS` automatically.
- `README.md`: the `export/` folder list and the "Folder | LaTeX class | Note" table; if the class is not
  bundled, the "Publisher classes" paragraph.
- `submission.py` module docstring: the list of non-bundled classes.
- A publisher-specific Word style can go to `data/templates/<key>/reference.docx` (optional).

## 6. Test and verify (not done until all pass)

1. `tests/test_submission.py` → add a row to the parameter list of `test_latex_template_per_publisher`, with
   expectations for the class line, an author macro (with the Turkish-character name "Ayşe Yılmaz"), the
   corresponding author/e-mail mark and the keyword macro. The test also checks automatically that no name leaks
   into the anonymous version. If you wrote a class-specific helper (journal key etc.), add a test like
   `test_publisher_guess_and_mdpi_key`.
2. Run the tests:
   ```powershell
   .\.venv\Scripts\python -m pytest tests\test_submission.py -q
   ```
3. Real compilation (does not change the project; works on a temporary copy of the database):
   ```powershell
   $env:PYTHONIOENCODING='utf-8'; .\.venv\Scripts\python .claude\skills\add-journal-template\scripts\try_export.py <key> "<Journal Name>"
   ```
   It produces a named and an anonymous package and reports name leaks in the anonymous `.tex`, missing
   information in the named one and chktex warnings. Expected: two `manuscript.tex` files and, when the class is
   available, two `manuscript.pdf` files. Without the class, a **SKIPPED** PDF and the `download_hint` text in
   PREPARATION.md are correct; then tell the user to put the class into `data/templates/<key>/`.
4. If the PDF compiled, open its first page (Read the PDF) and check that title, author order, affiliation
   numbers, corresponding author, abstract and keywords are where the template's sample puts them.
   Note: when the project database has no abstract yet, the abstract block is hidden by `@@IFABSTRACT@@`; the
   abstract format is verified by the pytest in step 1.
5. On a compilation error look at the first `!` line in the `.log` file. Typical causes: reloading a package the
   class already loads with different options (`hyperref`, `babel`), a missing mandatory macro (e.g. the class
   expecting `\journal`, `\runninghead`), the wrong engine.

## 7. Report to the user

Briefly: the added publisher key, where the class file must go (and whether it is there), test result,
compilation result, remaining warnings (e.g. `manuscript style <name>` for the recommended CSL).
