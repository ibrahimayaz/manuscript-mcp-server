"""Submission package: publisher templates (export/<publisher>/), title page, cover letter, anonymity, submission role."""

import json
import shutil

import pytest

from manuscript.agents import orchestrator
from manuscript.agents.roles import ROLES
from manuscript.cli.main import main
from manuscript.literature.ingest import SourceLibrary
from manuscript.profiles.language import LANGUAGES
from manuscript.publishing import export, pandoc
from manuscript.publishing.authors import AUTHORS_FILE, AuthorRegistry
from manuscript.publishing.choices import SubmissionChoices
from manuscript.publishing.documents import SubmissionDocuments
from manuscript.publishing.freshness import body_hash, cover_letter_status
from manuscript.publishing.latex_templates import LatexTemplateBuilder
from manuscript.publishing.publishers import guess_publisher, mdpi_key
from manuscript.publishing.submission import SubmissionPackage
from manuscript.storage.database import Database

HAS_PANDOC = bool(shutil.which("pandoc"))
needs_pandoc = pytest.mark.skipif(not HAS_PANDOC, reason="no pandoc")

AUTHORS = {
    "authors": [
        {"name": "Ayşe Yılmaz", "affiliations": [1, 2], "email": "ayse@uni.edu.tr", "orcid": "0000-0001-2345-6789",
         "corresponding": True},
        {"name": "John O'Brien", "affiliations": [2], "email": "john@ex.ac.uk"},
    ],
    "affiliations": ["Department of Psychology, Bitlis Eren University, Bitlis, Türkiye",
                     "School of Education, Example University, London, UK"],
    "running_title": "Sleep and grades",
    "funding": "This work was funded by Grant 123 & Co.",
    "conflicts": "The authors declare no competing interests.",
    "acknowledgements": "We thank the participants.",
    "author_contributions": "AY designed the study.",
    "data_availability": "Data are available on request.",
    "ethics": "",
}
BODY = ("Sleep duration predicts grades in adolescents [N-0001]. In our sample, 34% of students improved after "
        "12 weeks, and the effect was 0.42 standard deviations.")


@pytest.fixture
def con(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "ensure_csl", lambda c: (None, ""))
    c = Database(tmp_path / "data" / "manuscript.db")
    tools.bind(c, "admin")
    with c.transaction():
        for k, v in (("language", "en"), ("citation_style", "apa"), ("article_type", "research")):
            c.set_meta(k, v)
    tools.set_brief(title="Sleep & Grades: A $100 Question")
    tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Results"}])
    SourceLibrary(c).add(title="Sleep study", authors="Çelik, A.", year=2022, venue="J. Sleep", doi="10.1/a",
                         pages=["34% of participants improved"])
    tools.add_note("S-001", "34% improved", "34% of participants improved", page=1)
    tools.write_section("1", BODY, expected_version=0)
    tools.write_section("2", "Grades rose by 0.42 standard deviations after 12 weeks.", expected_version=0)
    with c.transaction():
        c.set_meta("abstract", "Sleep matters. We studied adolescents. 34% improved. Sleep should be protected.")
        c.set_meta("abstract_keywords", json.dumps(["sleep", "academic achievement", "adolescents"]))
        c.set_meta("abstract_basis", body_hash(c))
    return c


def write_authors(tmp_path, data=AUTHORS):
    (tmp_path / AUTHORS_FILE).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def export_package(con, tmp_path, formats, journal, publisher, anonymous):
    return SubmissionPackage(con).export(formats, tmp_path / "export", journal, publisher, anonymous)


# ───────────── Author information ─────────────

def test_authors_template_created_and_placeholder_rejected(con, tmp_path):
    with pytest.raises(ValueError, match="fill in the author names"):
        AuthorRegistry(con).load()
    assert (tmp_path / "authors.json").is_file()          # in the project root (next to data/)
    bad = dict(AUTHORS, authors=[dict(AUTHORS["authors"][0], affiliations=[3])])
    write_authors(tmp_path, bad)
    with pytest.raises(ValueError, match="invalid affiliation number"):
        AuthorRegistry(con).load()


# ───────────── Publisher templates ─────────────

@needs_pandoc
@pytest.mark.parametrize("pub,expect", [
    ("free-format", ["\\documentclass[11pt,a4paper]{article}", "\\affil[1]{Department", "\\thanks{"]),
    ("elsevier", ["{elsarticle}", "\\journal{Sleep Journal}", "\\corref{cor1}", "\\address[a1]", "\\sep"]),
    ("springer", ["{sn-jnl}", "\\fnm{Ayşe} \\sur{Yılmaz}", "\\affil*[1]", "\\keywords{"]),
    ("nature", ["[pdflatex,sn-nature]{sn-jnl}"]),
    ("scientific-reports", ["{wlscirep}", "\\author[1,2,*]{Ayşe Yılmaz}", "\\affil[*]{ayse@uni.edu.tr}"]),
    ("mdpi", ["[sustainability,article,submit,pdftex,moreauthors]{Definitions/mdpi}",
              "\\Author{Ayşe Yılmaz $^{1,2,}$*", "\\corres{Correspondence: ayse@uni.edu.tr}", "\\keyword{"]),
    ("sage", ["{sagej}", "\\runninghead{Sleep and grades}", "\\corrauth{Ayşe Yılmaz", "\\affilnum{1}"]),
])
def test_latex_template_per_publisher(con, tmp_path, pub, expect):
    write_authors(tmp_path)
    info = AuthorRegistry(con).load()
    builder = LatexTemplateBuilder(pandoc.Pandoc(tmp_path))
    t = builder.build(pub, info, "Sleep Journal" if pub != "mdpi" else "Sustainability", LANGUAGES["en"],
                      "author-date")
    for e in expect:
        assert e.replace("$", "$$") in t or e in t, (pub, e)
    assert "$body$" in t and "$title$" in t and "O'Brien" in t
    anon = builder.build(pub, None, "J", LANGUAGES["en"], "numeric")
    assert "Yılmaz" not in anon and "ayse@" not in anon and "$body$" in anon


@needs_pandoc
def test_anonymous_free_format_package(con, tmp_path):
    write_authors(tmp_path)
    lines = export_package(con, tmp_path, ["docx", "latex"], "Sleep Journal", "free-format", True)
    d = tmp_path / "export" / "free-format"
    assert "ANONYMOUS" in lines[0] and (d / "PREPARATION.md").is_file()
    tex = (d / "manuscript.tex").read_text(encoding="utf-8")
    assert "Yılmaz" not in tex and "We thank the participants" not in tex and "Grant 123" not in tex
    assert "Data are available on request." in tex                 # a non-identifying declaration stays
    assert "\\bibitem" not in tex and "\\$100" in tex                # no natbib clash; $ escaped
    tp = (d / "title_page.md").read_text(encoding="utf-8")
    assert "Ayşe Yılmaz^1,2,\\*^" in tp and "We thank the participants" in tp and "Sleep and grades" in tp
    cl = (d / "cover_letter.md").read_text(encoding="utf-8")
    assert "*Sleep Journal*" in cl and "double-blind" in cl and "competing interests" in cl
    assert (d / "manuscript.docx").is_file() and (d / "title_page.docx").is_file() and (d / "cover_letter.docx").is_file()
    assert any("not written by the agent" in ln for ln in lines)   # no 'run cover' → template letter


@needs_pandoc
def test_named_docx_contains_author_block(con, tmp_path):
    write_authors(tmp_path)
    export_package(con, tmp_path, ["docx"], "Sleep Journal", "elsevier", False)
    md = (tmp_path / "export" / "elsevier" / "manuscript.pandoc.md").read_text(encoding="utf-8")
    assert "Ayşe Yılmaz^1,2,\\*^" in md and "# Acknowledgements {.unnumbered}" in md
    assert md.index("# Funding") < md.index("::: {#refs}")            # declarations before the references


@needs_pandoc
def test_missing_class_skips_pdf_with_instructions(con, tmp_path):
    write_authors(tmp_path)
    lines = export_package(con, tmp_path, ["latex", "pdf"], "Sustainability", "mdpi", True)
    d = tmp_path / "export" / "mdpi"
    assert (d / "manuscript.tex").is_file() and not (d / "manuscript.pdf").exists()
    assert any("SKIPPED (Definitions/mdpi.cls missing)" in ln for ln in lines)
    assert "https://www.mdpi.com/authors/latex" in (d / "PREPARATION.md").read_text(encoding="utf-8")
    assert any("numbered citations" in ln for ln in lines)          # MDPI requires numbered, style is APA


@needs_pandoc
def test_publisher_files_copied_from_templates_dir(con, tmp_path):
    write_authors(tmp_path)
    t = tmp_path / "data" / "templates" / "mdpi" / "Definitions"
    t.mkdir(parents=True)
    (t / "mdpi.cls").write_text("% fake", encoding="utf-8")
    export_package(con, tmp_path, ["latex"], "Sustainability", "mdpi", False)
    assert (tmp_path / "export" / "mdpi" / "Definitions" / "mdpi.cls").is_file()


@pytest.mark.skipif(not (HAS_PANDOC and shutil.which("pdflatex") and shutil.which("kpsewhich")),
                    reason="no pandoc/pdflatex")
def test_elsevier_pdf_compiles(con, tmp_path):
    if not pandoc.class_available(tmp_path, "elsarticle.cls"):
        pytest.skip("no elsarticle")
    write_authors(tmp_path)
    lines = export_package(con, tmp_path, ["latex", "pdf"], "Sleep Journal", "elsevier", False)
    assert (tmp_path / "export" / "elsevier" / "manuscript.pdf").is_file(), lines


def test_anonymity_warnings(tools, con, tmp_path):
    write_authors(tmp_path)
    tools.write_section("2", "As shown in our previous study by Yılmaz, grades rose by 0.42.", expected_version=1)
    w = SubmissionDocuments(con).anonymity_warnings(AuthorRegistry(con).load())
    assert any("Yılmaz" in x for x in w) and any("our previous study" in x for x in w)


def test_publisher_guess_and_mdpi_key():
    assert guess_publisher("Scientific Reports") == "scientific-reports"
    assert guess_publisher("Nature Communications") == "nature"
    assert guess_publisher("Applied Sciences") == "mdpi"
    assert mdpi_key("Applied Sciences") == ("applsci", True)
    assert guess_publisher("Computers & Education") is None


# ───────────── Cover letter: submission role ─────────────

LETTER = ("We submit our research article on sleep and academic achievement in adolescents. Prior work has "
          "linked short sleep to lower grades, but school-based evidence remains limited, and this gap matters "
          "for educators and families who plan daily routines and school start times.\n\n"
          "In our sample, 34% of students improved after 12 weeks, and grades rose by 0.42 standard deviations. "
          "These findings indicate an association rather than a causal effect, and we discuss the limits of the "
          "design carefully in the manuscript, including the sample, the measures and the follow-up period.\n\n"
          "The topic concerns adolescent development and education, which we believe will interest the readers "
          "of the journal, especially researchers and practitioners working on student wellbeing and learning "
          "in secondary schools.")


def test_role_cannot_change_user_choices():
    tools_ = set(ROLES["submission"].tools)
    assert {"write_cover_letter", "get_submission"} <= tools_
    assert not tools_ & {"set_brief", "write_section", "apply_patch"}
    assert "INVENT" in ROLES["submission"].instructions


def test_cover_letter_requires_choice_and_validates(tools, con):
    with pytest.raises(ValueError, match="No target journal chosen"):
        tools.write_cover_letter(LETTER, 0)
    SubmissionChoices.save(con, "Sleep Journal", "elsevier", True)
    tools.bind(con, "submission")
    with pytest.raises(ValueError, match="salutation"):
        tools.write_cover_letter("Dear Editor,\n\n" + LETTER, 0)
    with pytest.raises(ValueError, match="not in the manuscript body"):
        tools.write_cover_letter(LETTER.replace("34%", "57%"), 0)
    with pytest.raises(ValueError, match="citation"):
        tools.write_cover_letter(LETTER + " [N-0001]", 0)
    assert tools.write_cover_letter(LETTER, 0).startswith("ok: cover letter v1")
    assert cover_letter_status(con) == "current"
    SubmissionChoices.save(con, "Other Journal", "elsevier", True)
    assert cover_letter_status(con) == "STALE"                   # the journal changed


@needs_pandoc
def test_agent_letter_used_in_package(tools, con, tmp_path):
    write_authors(tmp_path)
    SubmissionChoices.save(con, "Sleep Journal", "sage", False)
    tools.write_cover_letter(LETTER, 0)
    lines = export_package(con, tmp_path, ["docx"], "Sleep Journal", "sage", False)
    cl = (tmp_path / "export" / "sage" / "cover_letter.md").read_text(encoding="utf-8")
    assert "34% of students improved" in cl and cl.count("Dear Editor") == 1 and "Ayşe Yılmaz" in cl
    assert not any("not written by the agent" in ln for ln in lines)


def test_cover_stage_gate(con):
    msg = orchestrator.run_stage(con, "cover")[0]
    assert "accept" in msg and "manuscript submission" in msg
    SubmissionChoices.save(con, "Sleep Journal", "springer", False)
    assert orchestrator.run_stage(con, "cover", force=True)[0].startswith("[dry-run] submission (sonnet)")


# ───────────── CLI ─────────────

def test_cli_export_requires_user_answers_without_terminal(con, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "data" / "manuscript.db")
    with pytest.raises(SystemExit, match="--journal, --publisher, --anonymous / --named"):
        main(["--db", db, "export"])


@needs_pandoc
def test_cli_export_with_flags(con, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write_authors(tmp_path)
    db = str(tmp_path / "data" / "manuscript.db")
    main(["--db", db, "export", "docx", "--journal", "Applied Sciences", "--publisher", "mdpi", "--named"])
    out = capsys.readouterr().out
    assert "Target journal: Applied Sciences | template: MDPI | with author names" in out
    assert (tmp_path / "export" / "mdpi" / "cover_letter.docx").is_file()
    main(["--db", db, "submission"])
    assert "anonymous: no" in capsys.readouterr().out
