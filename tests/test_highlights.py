"""Öne çıkanlar (highlights): en fazla 5 madde, madde başına kelime sınırı, export'ta ayrı dosya."""

import json
import shutil

import pytest

from makale import submission, tools
from makale.__main__ import main
from makale.db import connect, set_meta, tx
from makale.ingest import add_source
from makale.roles import ROLES

needs_pandoc = pytest.mark.skipif(not shutil.which("pandoc"), reason="pandoc yok")

AUTHORS = {"authors": [{"name": "Ayşe Yılmaz", "affiliations": [1], "email": "ayse@uni.edu.tr", "corresponding": True}],
           "affiliations": ["Bitlis Eren University"]}
GOOD = ["Sleep duration was associated with higher grades in adolescents.",
        "In our sample, 34% of students improved after 12 weeks.",
        "Grades rose by 0.42 standard deviations.",
        "Schools may consider later start times."]


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(submission, "ensure_csl", lambda c: (None, ""))
    c = connect(tmp_path / "data" / "makale.db")
    tools.bind(c, "admin")
    with tx(c):
        for k, v in (("language", "en"), ("article_type", "research")):
            set_meta(c, k, v)
    tools.set_brief(title="Sleep and Grades")
    tools.set_outline([{"id": "1", "title": "Introduction"}, {"id": "2", "title": "Results"}])
    add_source(c, title="Sleep study", authors="Kaya, A.", year=2022, venue="J", doi="10.1/a",
               pages=["34% of participants improved"])
    tools.add_note("S-001", "34% improved", "34% of participants improved", page=1)
    tools.write_section("1", "Sleep duration predicts grades [N-0001]. In our sample, 34% of students improved "
                             "after 12 weeks.", expected_version=0)
    tools.write_section("2", "Grades rose by 0.42 standard deviations after 12 weeks.", expected_version=0)
    with tx(c):
        set_meta(c, "abstract", "Sleep matters. We studied adolescents. 34% improved. Sleep should be protected.")
        set_meta(c, "abstract_basis", tools._body_hash())
    return c


def test_valid_highlights_saved_and_status(con):
    out = tools.write_highlights(GOOD, expected_version=0)
    assert out.startswith("ok v1: 4 madde")
    h = json.loads(tools.get_highlights())
    assert h["highlights"] == GOOD and h["status"] == "güncel"
    tools.write_section("2", "Grades rose by 0.42 standard deviations.", expected_version=1)
    assert tools.highlights_status() == "ESKİMİŞ"


@pytest.mark.parametrize("items,msg", [
    (GOOD + ["Fifth point about sleep.", "Sixth point about sleep."], "6 madde"),
    (GOOD[:2], "2 madde"),
    (GOOD[:3] + ["Sleep " * 16], "16 kelime"),
    (GOOD[:3] + ["Sleep predicts grades [N-0001]."], "atıf"),
    (GOOD[:3] + ["Grades rose by 55%."], "gövdede geçmeyen sayı: 55"),
    (GOOD[:3] + ["This study clearly demonstrates the effect."], "iddialı ifade"),
    (GOOD[:3] + ["Sleep plays a pivotal role in learning."], "kalıp ifade"),
    (GOOD[:3] + ["Results are shown in Table 2."], "tablo/şekil"),
    (GOOD[:3] + ["Body Mass Index (BMI) was measured."], "kısaltma"),
    (GOOD[:3] + [GOOD[0]], "aynı"),
    (GOOD[:3] + ["Sleep helps. Grades rise."], "tek cümle"),
])
def test_rejections(con, items, msg):
    with pytest.raises(ValueError, match=msg):
        tools.write_highlights(items, expected_version=0)


def test_user_word_and_count_limits(con, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("MAKALE_DB", str(tmp_path / "data" / "makale.db"))
    main(["highlights", "--words", "8", "--count", "4"])
    out = capsys.readouterr().out
    assert "3-4" in out and "kelime sınırı: 8" in out
    tools.bind(con, "admin")
    with pytest.raises(ValueError, match="5 madde; 3-4"):
        tools.write_highlights(GOOD + ["Later starts may help."], expected_version=0)
    with pytest.raises(ValueError, match="9 kelime"):
        tools.write_highlights(GOOD[:3], expected_version=0)   # 1. madde 9 kelime
    with pytest.raises(SystemExit):
        main(["highlights", "--count", "6"])


@needs_pandoc
def test_export_writes_highlights_file_and_elsevier_char_limit(con, tmp_path):
    (tmp_path / "yazarlar.json").write_text(json.dumps(AUTHORS), encoding="utf-8")
    lines = submission.export_submission(con, ["docx"], tmp_path / "export", "Sleep Journal", "elsevier", False)
    assert any("Öne çıkanlar (highlights) yok" in ln for ln in lines)
    long_item = "Sleep duration was associated with higher academic grades among adolescent school students."
    tools.write_highlights(GOOD[:3] + [long_item], expected_version=0)
    lines = submission.export_submission(con, ["docx"], tmp_path / "export", "Sleep Journal", "elsevier", False)
    d = tmp_path / "export" / "elsevier"
    assert (d / "highlights.docx").is_file() and (d / "highlights.md").is_file()
    assert "- Grades rose by 0.42" in (d / "highlights.md").read_text(encoding="utf-8")
    assert any("85 karakter" in ln and "[4]" in ln for ln in lines)
    assert "highlights" in (d / "HAZIRLIK.md").read_text(encoding="utf-8")


def test_writer_has_highlight_tools():
    assert {"write_highlights", "get_highlights", "get_highlights_rules"} <= set(ROLES["writer"]["tools"])
    assert "ÖNE ÇIKANLAR" in ROLES["writer"]["instructions"]
