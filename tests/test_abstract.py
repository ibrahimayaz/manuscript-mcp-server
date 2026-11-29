"""Özet EN SON yazılır ve makalenin son hâlini yansıtır."""

import asyncio
import json

import pytest

from makale import export, orchestrator, tools
from makale.db import connect, set_meta, tx
from makale.ingest import add_source
from makale.server import build_server

ABSTRACT = ("Uyku süresinin akademik başarıyla ilişkisi ilgi görmektedir, ancak ergenlerdeki etkisi belirsizdir. "
            "Bu amaçla çalışma, uyku süresi ile akademik başarı ilişkisini incelemektedir. "
            "Bulgular, deney grubunda ortalamanın 3,4 olduğunu göstermiştir. "
            "Sonuç olarak bulgular, uykunun önemli olabileceğine işaret etmektedir.")
KW = ["uyku", "akademik başarı", "ergenler"]


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    with tx(c):
        set_meta(c, "language", "tr")
        set_meta(c, "citation_style", "apa")
        set_meta(c, "article_type", "research")
        set_meta(c, "abstract_words", "250")
        set_meta(c, "keywords_range", "3-5")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}])
    add_source(c, title="S", authors="Kaya, A.", year=2022, pages=["Sleep matters for grades."])
    tools.add_note("S-001", "Uyku önemli", "Sleep matters for grades", page=1)
    tools.write_section("1", "Uyku akademik başarı için önemlidir [N-0001].", 0)
    tools.write_section("2", "Deney grubunda ortalama 3,4 bulunmuştur.", 0)
    tools.bind(c, "writer")
    return c


def version(con):
    return json.loads(tools.get_abstract())["version"]


# ───────────── Ne zaman yazılabilir ─────────────

def test_abstract_blocked_until_content_complete(con):
    tools.bind(con, "admin")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}, {"id": "3", "title": "Sonuç"}])
    tools.bind(con, "writer")
    with pytest.raises(ValueError, match="boş bölüm: 3"):
        tools.write_abstract(ABSTRACT, KW, 0)


def test_abstract_blocked_by_open_issues_and_missing_sources(con):
    tools.bind(con, "verifier")
    tools.log_issue("2", "major", "abartı", "İddia fazla güçlü")
    tools.bind(con, "writer")
    with pytest.raises(ValueError, match="1 açık sorun"):
        tools.write_abstract(ABSTRACT, KW, 0)
    con.execute("UPDATE issues SET status='answered'")
    tools.write_section("1", "Alan büyümektedir [KAYNAK GEREKLİ].", 1)
    with pytest.raises(ValueError, match="KAYNAK GEREKLİ"):
        tools.write_abstract(ABSTRACT, KW, 0)


# ───────────── İçerik kuralları ─────────────

@pytest.mark.parametrize("text,msg", [
    (ABSTRACT + " Kaya bunu doğrular [N-0001].", "atıf"),
    (ABSTRACT + " Ayrıntılar @tbl:x içindedir.", "tablo/şekil"),
    (ABSTRACT + " Ayrıntılar Tablo 2 içindedir.", "tablo/şekil"),
    (ABSTRACT.replace("3,4", "3,9"), "gövdesinde geçmeyen sayı"),
    (ABSTRACT + " Katılımcı sayısı 7 idi.", "gövdesinde geçmeyen sayı"),   # tek hane de kontrol edilir
    ("kelime " * 260, "sınır 250"),
])
def test_abstract_content_rules(con, text, msg):
    with pytest.raises(ValueError, match=msg):
        tools.write_abstract(text, KW, 0)


def test_keyword_count_follows_user_choice(con):
    with pytest.raises(ValueError, match="1 anahtar kelime; 3-5 gerekli"):
        tools.write_abstract(ABSTRACT, ["uyku"], 0)
    with pytest.raises(ValueError, match="6 anahtar kelime; 3-5 gerekli"):
        tools.write_abstract(ABSTRACT, ["a", "b", "c", "d", "e", "f"], 0)
    with tx(con):
        set_meta(con, "keywords_range", "5-5")
    with pytest.raises(ValueError, match="3 anahtar kelime; 5 gerekli"):
        tools.write_abstract(ABSTRACT, KW, 0)


def test_keyword_quality(con):
    with pytest.raises(ValueError, match="tekrarlanan anahtar kelime: uyku"):
        tools.write_abstract(ABSTRACT, ["Uyku", "uyku", "başarı"], 0)
    with pytest.raises(ValueError, match="4 sözcükten uzun"):
        tools.write_abstract(ABSTRACT, ["uyku", "başarı", "ergenlerde uyku süresi ile akademik başarı"], 0)


def test_structured_abstract_rules_for_systematic(con):
    with tx(con):
        set_meta(con, "article_type", "systematic")
    rules = json.loads(tools.get_abstract_rules())
    assert rules["structured"] and rules["headings"] == ["Amaç", "Yöntem", "Bulgular", "Sonuç"]
    assert rules["type_default_words"] == 300 and rules["max_words"] == 250  # kullanıcının seçimi önce gelir


# ───────────── Son hâli yansıtır: bayatlama ─────────────

def test_abstract_goes_stale_when_content_changes(con):
    assert tools.write_abstract(ABSTRACT, KW, 0).startswith("ok v1")
    assert tools.abstract_status() == "güncel"
    tools.apply_patch("2", [{"old": "3,4", "new": "3,6"}], 1)   # içerik değişti
    assert tools.abstract_status() == "ESKİMİŞ"
    with pytest.raises(ValueError, match="gövdesinde geçmeyen sayı"):
        tools.write_abstract(ABSTRACT, KW, 1)                    # eski sayı artık gövdede yok
    tools.write_abstract(ABSTRACT.replace("3,4", "3,6"), KW, 1)
    assert tools.abstract_status() == "güncel"


def test_copyedit_does_not_make_abstract_stale(con):
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.bind(con, "copyeditor")
    tools.copyedit_patch("1", [{"old": "için önemlidir", "new": "açısından önemlidir"}], 1)
    assert tools.abstract_status() == "güncel"


def test_copyedit_abstract_is_protected(con):
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="sayılar"):
        tools.copyedit_patch("abstract", [{"old": "3,4", "new": "3,5"}], 1)
    out = tools.copyedit_patch("abstract", [{"old": "işaret etmektedir", "new": "kanıtlamaktadır"}], 1)
    assert "anlam riski" in out and "[abstract]" in tools.list_issues("anlam_riski")


# ───────────── Akış sırası ─────────────

def test_pipeline_order_decide_abstract_copyedit(con):
    tools.bind(con, "admin")
    assert "kabul" in orchestrator.run_stage(con, "abstract")[0]
    assert "kabul" in orchestrator.run_stage(con, "copyedit")[0]
    tools.bind(con, "editor")
    tools.submit_decision("kabul", "ok")
    tools.bind(con, "admin")
    assert orchestrator.run_stage(con, "abstract")[0].startswith("[dry-run] writer")
    assert "Özet yok" in orchestrator.run_stage(con, "copyedit")[0]       # özet önce
    tools.bind(con, "writer")
    tools.write_abstract(ABSTRACT, KW, 0)
    out = orchestrator.run_stage(con, "copyedit")
    assert out[0].startswith("[dry-run] copyeditor") and any("Özetin dil düzeltimi" in o for o in out)


def test_abstract_never_scheduled_in_writing_stages(con):
    tools.bind(con, "admin")
    for stage in ("write", "revise", "cards", "verify"):
        assert all(j.payload != "abstract" for j in orchestrator.plan_stage(con, stage))


# ───────────── Çıktı ─────────────

def test_abstract_in_preview_and_pandoc(con):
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


def test_export_warns_when_abstract_missing_or_stale(con):
    _, _, w = export.build_sources(con)
    assert any("Özet yok" in x for x in w)
    tools.write_abstract(ABSTRACT, KW, 0)
    tools.apply_patch("1", [{"old": "önemlidir", "new": "çok önemlidir"}], 1)
    _, _, w = export.build_sources(con)
    assert any("ESKİMİŞ" in x for x in w)


def test_only_writer_writes_abstract(tmp_path):
    def names(role):
        return {t.name for t in asyncio.run(build_server(role, str(tmp_path / f"{role}.db")).list_tools())}
    assert "write_abstract" in names("writer")
    assert "write_abstract" not in names("copyeditor") and "get_abstract" in names("copyeditor")
    assert not {"write_abstract", "get_abstract"} & names("reviewer1")


# ───────────── Kelime sayısı kullanıcıya sorulur ─────────────

def test_abstract_stage_needs_user_word_limit(con):
    with tx(con):
        con.execute("DELETE FROM meta WHERE key='abstract_words'")
    tools.bind(con, "editor")
    tools.submit_decision("kabul", "ok")
    tools.bind(con, "admin")
    assert "özet kelime sayısını seçin" in orchestrator.run_stage(con, "abstract")[0]


def test_user_word_limit_applies(con):
    with tx(con):
        set_meta(con, "abstract_words", "60")
    rules = json.loads(tools.get_abstract_rules())
    assert rules["max_words"] == 60 and rules["max_words_set_by_user"] and rules["type_default_words"] == 250
    long_ok = ABSTRACT + " Ayrıca bu ilişki farklı okul türlerinde benzer biçimde gözlenmiştir ve ileride daha "                          "geniş örneklemlerle sınanmalıdır."
    with pytest.raises(ValueError, match="sınır 60"):
        tools.write_abstract(long_ok + " " + long_ok, KW, 0)


def test_cli_init_asks_abstract_words(tmp_path, monkeypatch, capsys):
    from makale.__main__ import main
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "c.db")
    main(["--db", db, "init", "--title", "T", "--language", "tr", "--style", "apa", "--type", "short",
          "--abstract-words", "120", "--keywords", "3-5", "--years", "2015-2025", "--access", "all"])
    assert "Özet kelime sınırı: 120" in capsys.readouterr().out
    main(["--db", db, "abstract", "--words", "150"])
    assert "Kelime sınırı: 150" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="50-1000"):
        main(["--db", db, "abstract", "--words", "10"])


# ───────────── Giriş-gelişme-sonuç yapısı ve geçişler ─────────────

def test_too_few_sentences_rejected(con):
    with pytest.raises(ValueError, match="en az 4 cümle"):
        tools.write_abstract("Uyku önemlidir. Ortalama 3,4 bulunmuştur. Sonuç budur.", KW, 0)


def test_overlong_sentence_rejected(con):
    long_sentence = "Bu çalışma " + "uyku ve başarı ilişkisini " * 12 + "incelemektedir."
    with pytest.raises(ValueError, match="40 kelimeyi aşan"):
        tools.write_abstract(ABSTRACT + " " + long_sentence, KW, 0)


def test_weak_transitions_and_short_abstract_warned(con):
    weak = ("Bu alan önemlidir ancak boşluk vardır. Bu çalışma ilişkiyi incelemektedir. "
            "Bu araştırmada ortalama 3,4 bulunmuştur. Bu sonuç uykunun önemli olabileceğine işaret etmektedir.")
    out = tools.write_abstract(weak, KW, 0)
    assert out.startswith("ok") and "aynı sözcükle başlıyor (cümle [2, 3, 4])" in out
    assert "sınırın (250) çok altında" in out


def test_structured_abstract_needs_all_headings(con):
    with tx(con):
        set_meta(con, "article_type", "systematic")
    partial = "Amaç: Uyku ilişkisini incelemek. Yöntem: Tarama yapıldı. Bulgular: Ortalama 3,4 bulundu."
    with pytest.raises(ValueError, match="eksik başlık: Sonuç"):
        tools.write_abstract(partial, KW, 0)
    assert tools.write_abstract(partial + " Sonuç: Uyku önemli olabilir.", KW, 0).startswith("ok")


def test_writer_gets_structure_guide(con):
    rules = json.loads(tools.get_abstract_rules())
    assert "GİRİŞ" in rules["guide"] and "GEÇİŞLER" in rules["guide"] and "Bu amaçla" in rules["connectors"]
    tools.bind(con, "admin")
    tools.bind(con, "editor")
    tools.submit_decision("kabul", "ok")
    tools.bind(con, "admin")
    job = orchestrator.plan_stage(con, "abstract")[0]
    assert "etkili geçişlerle" in job.prompt and "gözden geçir" in job.prompt


def test_abstract_stage_needs_user_keyword_count(con):
    with tx(con):
        con.execute("DELETE FROM meta WHERE key='keywords_range'")
    tools.bind(con, "editor")
    tools.submit_decision("kabul", "ok")
    tools.bind(con, "admin")
    assert "anahtar kelime sayısını seçin" in orchestrator.run_stage(con, "abstract")[0]


def test_cli_keywords_setting(tmp_path, monkeypatch, capsys):
    from makale.__main__ import main
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "k.db")
    main(["--db", db, "init", "--title", "T", "--language", "en", "--style", "apa", "--type", "research",
          "--abstract-words", "200", "--keywords", "4-6", "--years", "2015-2025", "--access", "all"])
    assert "Anahtar kelime sayısı: 4-6" in capsys.readouterr().out
    main(["--db", db, "abstract", "--keywords", "5"])
    assert "Anahtar kelime sayısı: 5" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="biçiminde"):
        main(["--db", db, "abstract", "--keywords", "beş"])
    with pytest.raises(SystemExit, match="1-15"):
        main(["--db", db, "abstract", "--keywords", "6-3"])
