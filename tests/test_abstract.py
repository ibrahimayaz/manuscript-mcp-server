"""The abstract is written LAST and reflects the final state of the paper."""

import asyncio
import json

import pytest

from manuscript.publishing import export
from manuscript.publishing.freshness import abstract_status

from manuscript.agents import orchestrator

from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.mcp_session import build_role_server

ABSTRACT = ("Uyku süresinin akademik başarıyla ilişkisi ilgi görmektedir, ancak ergenlerdeki etkisi belirsizdir. "
            "Bu amaçla çalışma, uyku süresi ile akademik başarı ilişkisini incelemektedir. "
            "Bulgular, deney grubunda ortalamanın 3,4 olduğunu göstermiştir. "
            "Sonuç olarak bulgular, uykunun önemli olabileceğine işaret etmektedir.")
KW = ["uyku", "akademik başarı", "ergenler"]


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "t.db")
    tools.bind(c, "admin")
    with c.transaction():
        c.set_meta("language", "tr")
        c.set_meta("citation_style", "apa")
        c.set_meta("article_type", "research")
        c.set_meta("abstract_words", "250")
        c.set_meta("keywords_range", "3-5")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}])
    SourceLibrary(c).add(title="S", authors="Kaya, A.", year=2022, pages=["Sleep matters for grades."])
    tools.add_note("S-001", "Uyku önemli", "Sleep matters for grades", page=1)
    tools.write_section("1", "Uyku akademik başarı için önemlidir [N-0001].", 0)
    tools.write_section("2", "Deney grubunda ortalama 3,4 bulunmuştur.", 0)
    tools.bind(c, "writer")
    return c


def version(tools, con):
    return json.loads(tools.get_abstract())["version"]


# ───────────── When it can be written ─────────────

def test_abstract_blocked_until_content_complete(tools, con):
    tools.bind(con, "admin")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}, {"id": "3", "title": "Sonuç"}])
    tools.bind(con, "writer")
    with pytest.raises(ValueError, match="empty section: 3"):
        tools.write_abstract(ABSTRACT, KW, 0)


def test_abstract_blocked_by_open_issues_and_missing_sources(tools, con):
    tools.bind(con, "verifier")
    tools.log_issue("2", "major", "overclaim", "İddia fazla güçlü")
    tools.bind(con, "writer")
    with pytest.raises(ValueError, match="1 open issue"):
        tools.write_abstract(ABSTRACT, KW, 0)
    con.execute("UPDATE issues SET status='answered'")
    tools.write_section("1", "Alan büyümektedir [SOURCE NEEDED].", 1)
    with pytest.raises(ValueError, match="SOURCE NEEDED"):
        tools.write_abstract(ABSTRACT, KW, 0)


# ───────────── Content rules ─────────────

@pytest.mark.parametrize("text,msg", [
    (ABSTRACT + " Kaya bunu doğrular [N-0001].", "citation"),
    (ABSTRACT + " Ayrıntılar @tbl:x içindedir.", "table/figure"),
    (ABSTRACT + " Ayrıntılar Tablo 2 içindedir.", "table/figure"),
    (ABSTRACT.replace("3,4", "3,9"), "not in the manuscript body"),
    (ABSTRACT + " Katılımcı sayısı 7 idi.", "not in the manuscript body"),   # single digits are checked too
    ("kelime " * 260, "limit 250"),
])
def test_abstract_content_rules(tools, con, text, msg):
    with pytest.raises(ValueError, match=msg):
        tools.write_abstract(text, KW, 0)


def test_keyword_count_follows_user_choice(tools, con):
    with pytest.raises(ValueError, match="1 keywords; 3-5 required"):
        tools.write_abstract(ABSTRACT, ["uyku"], 0)
    with pytest.raises(ValueError, match="6 keywords; 3-5 required"):
        tools.write_abstract(ABSTRACT, ["a", "b", "c", "d", "e", "f"], 0)
    with con.transaction():
        con.set_meta("keywords_range", "5-5")
    with pytest.raises(ValueError, match="3 keywords; 5 required"):
        tools.write_abstract(ABSTRACT, KW, 0)


def test_keyword_quality(tools, con):
    with pytest.raises(ValueError, match="duplicate keyword: uyku"):
        tools.write_abstract(ABSTRACT, ["Uyku", "uyku", "başarı"], 0)
    with pytest.raises(ValueError, match="longer than 4 words"):
        tools.write_abstract(ABSTRACT, ["uyku", "başarı", "ergenlerde uyku süresi ile akademik başarı"], 0)


def test_structured_abstract_rules_for_systematic(tools, con):
    with con.transaction():
        con.set_meta("article_type", "systematic")
    rules = json.loads(tools.get_abstract_rules())
    assert rules["structured"] and rules["headings"] == ["Amaç", "Yöntem", "Bulgular", "Sonuç"]
    assert rules["type_default_words"] == 300 and rules["max_words"] == 250  # the user's choice wins


# ───────────── Reflects the final state: staleness ─────────────

def test_abstract_goes_stale_when_content_changes(tools, con):
    assert tools.write_abstract(ABSTRACT, KW, 0).startswith("ok v1")
    assert abstract_status(con) == "current"
    tools.apply_patch("2", [{"old": "3,4", "new": "3,6"}], 1)   # content changed
    assert abstract_status(con) == "STALE"
    with pytest.raises(ValueError, match="not in the manuscript body"):
        tools.write_abstract(ABSTRACT, KW, 1)                    # the old number is no longer in the body
    tools.write_abstract(ABSTRACT.replace("3,4", "3,6"), KW, 1)
    assert abstract_status(con) == "current"


def test_copyedit_does_not_make_abstract_stale(tools, con):
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.bind(con, "copyeditor")
    tools.copyedit_patch("1", [{"old": "için önemlidir", "new": "açısından önemlidir"}], 1)
    assert abstract_status(con) == "current"


def test_copyedit_abstract_is_protected(tools, con):
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="numbers"):
        tools.copyedit_patch("abstract", [{"old": "3,4", "new": "3,5"}], 1)
    out = tools.copyedit_patch("abstract", [{"old": "işaret etmektedir", "new": "kanıtlamaktadır"}], 1)
    assert "meaning-risk" in out and "[abstract]" in tools.list_issues("meaning_risk")


# ───────────── Pipeline order ─────────────

def test_pipeline_order_decide_abstract_copyedit(tools, con):
    tools.bind(con, "admin")
    assert "accept" in orchestrator.run_stage(con, "abstract")[0]
    assert "accept" in orchestrator.run_stage(con, "copyedit")[0]
    tools.bind(con, "editor")
    tools.submit_decision("accept", "ok")
    tools.bind(con, "admin")
    assert orchestrator.run_stage(con, "abstract")[0].startswith("[dry-run] writer")
    assert "missing" in orchestrator.run_stage(con, "copyedit")[0]       # abstract first
    tools.bind(con, "writer")
    tools.write_abstract(ABSTRACT, KW, 0)
    out = orchestrator.run_stage(con, "copyedit")
    assert out[0].startswith("[dry-run] copyeditor") and any("Copyedit the abstract" in o for o in out)


def test_abstract_never_scheduled_in_writing_stages(tools, con):
    tools.bind(con, "admin")
    for stage in ("write", "revise", "cards", "verify"):
        assert all(j.payload != "abstract" for j in orchestrator.plan_stage(con, stage))


# ───────────── Output ─────────────

def test_abstract_in_preview_and_pandoc(tools, con):
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.bind(con, "admin")
    tools.assemble_manuscript()
    text = tools.get_manuscript()
    assert "**Özet.** Uyku süresinin" in text and "**Anahtar kelimeler:** uyku, akademik başarı, ergenler" in text
    assert text.index("**Özet.**") < text.index("## 1 Giriş")
    md, _, warnings = export.build_sources(con)
    assert 'abstract: "Uyku süresinin' in md and 'abstract-title: "Özet"' in md and '"ergenler"' in md
    assert "**Anahtar kelimeler:** uyku, akademik başarı, ergenler" in md
    assert not any("Özet" in w for w in warnings)


def test_export_warns_when_abstract_missing_or_stale(tools, con):
    _, _, w = export.build_sources(con)
    assert any("No abstract" in x for x in w)
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.apply_patch("1", [{"old": "önemlidir", "new": "çok önemlidir"}], 1)
    _, _, w = export.build_sources(con)
    assert any("STALE" in x for x in w)


def test_only_writer_writes_abstract(tmp_path):
    def names(role):
        return {t.name for t in asyncio.run(build_role_server(role, str(tmp_path / f"{role}.db")).list_tools())}
    assert "write_abstract" in names("writer")
    assert "write_abstract" not in names("copyeditor") and "get_abstract" in names("copyeditor")
    assert not {"write_abstract", "get_abstract"} & names("reviewer1")


# ───────────── The word count is asked from the user ─────────────

def test_abstract_stage_needs_user_word_limit(tools, con):
    with con.transaction():
        con.execute("DELETE FROM meta WHERE key='abstract_words'")
    tools.bind(con, "editor")
    tools.submit_decision("accept", "ok")
    tools.bind(con, "admin")
    assert "choose the abstract word count" in orchestrator.run_stage(con, "abstract")[0]


def test_user_word_limit_applies(tools, con):
    with con.transaction():
        con.set_meta("abstract_words", "60")
    rules = json.loads(tools.get_abstract_rules())
    assert rules["max_words"] == 60 and rules["max_words_set_by_user"] and rules["type_default_words"] == 250
    long_ok = ABSTRACT + " Ayrıca bu ilişki farklı okul türlerinde benzer biçimde gözlenmiştir ve ileride daha "                          "geniş örneklemlerle sınanmalıdır."
    with pytest.raises(ValueError, match="limit 60"):
        tools.write_abstract(long_ok + " " + long_ok, KW, 0)


def test_cli_init_asks_abstract_words(tmp_path, monkeypatch, capsys):
    from manuscript.cli.main import main
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "init", "--title", "T", "--language", "tr", "--style", "apa", "--type", "short",
          "--abstract-words", "120", "--keywords", "3-5", "--years", "2015-2025", "--access", "all"])
    assert "Abstract word limit: 120" in capsys.readouterr().out
    main(["--db", db, "abstract", "--words", "150"])
    assert "Word limit: 150" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="50-1000"):
        main(["--db", db, "abstract", "--words", "10"])


# ───────────── Opening-development-conclusion structure and transitions ─────────────

def test_too_few_sentences_rejected(tools, con):
    with pytest.raises(ValueError, match="at least 4 sentences"):
        tools.write_abstract("Uyku önemlidir. Ortalama 3,4 bulunmuştur. Sonuç budur.", KW, 0)


def test_overlong_sentence_rejected(tools, con):
    long_sentence = "Bu çalışma " + "uyku ve başarı ilişkisini " * 12 + "incelemektedir."
    with pytest.raises(ValueError, match="over 40 words"):
        tools.write_abstract(ABSTRACT + " " + long_sentence, KW, 0)


def test_weak_transitions_and_short_abstract_warned(tools, con):
    weak = ("Bu alan önemlidir ancak boşluk vardır. Bu çalışma ilişkiyi incelemektedir. "
            "Bu araştırmada ortalama 3,4 bulunmuştur. Bu sonuç uykunun önemli olabileceğine işaret etmektedir.")
    out = tools.write_abstract(weak, KW, 0)
    assert out.startswith("ok") and "start with the same word (sentence [2, 3, 4])" in out
    assert "far below the limit (250)" in out


def test_structured_abstract_needs_all_headings(tools, con):
    with con.transaction():
        con.set_meta("article_type", "systematic")
    partial = "Amaç: Uyku ilişkisini incelemek. Yöntem: Tarama yapıldı. Bulgular: Ortalama 3,4 bulundu."
    with pytest.raises(ValueError, match="missing headings: Sonuç"):
        tools.write_abstract(partial, KW, 0)
    assert tools.write_abstract(partial + " Sonuç: Uyku önemli olabilir.", KW, 0).startswith("ok")


def test_writer_gets_structure_guide(tools, con):
    rules = json.loads(tools.get_abstract_rules())
    assert "OPENING" in rules["guide"] and "TRANSITIONS" in rules["guide"] and "Bu amaçla" in rules["connectors"]
    tools.bind(con, "admin")
    tools.bind(con, "editor")
    tools.submit_decision("accept", "ok")
    tools.bind(con, "admin")
    job = orchestrator.plan_stage(con, "abstract")[0]
    assert "effective transitions" in job.prompt and "Review the draft" in job.prompt


def test_abstract_stage_needs_user_keyword_count(tools, con):
    with con.transaction():
        con.execute("DELETE FROM meta WHERE key='keywords_range'")
    tools.bind(con, "editor")
    tools.submit_decision("accept", "ok")
    tools.bind(con, "admin")
    assert "choose the keyword count" in orchestrator.run_stage(con, "abstract")[0]


def test_cli_keywords_setting(tmp_path, monkeypatch, capsys):
    from manuscript.cli.main import main
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "k.db")
    main(["--db", db, "init", "--title", "T", "--language", "en", "--style", "apa", "--type", "research",
          "--abstract-words", "200", "--keywords", "4-6", "--years", "2015-2025", "--access", "all"])
    assert "Keyword count: 4-6" in capsys.readouterr().out
    main(["--db", db, "abstract", "--keywords", "5"])
    assert "Keyword count: 5" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="must look like"):
        main(["--db", db, "abstract", "--keywords", "beş"])
    with pytest.raises(SystemExit, match="1-15"):
        main(["--db", db, "abstract", "--keywords", "6-3"])
