"""Writing style: hedged language, AI clichés, repetition, re-defined abbreviations, long sentences, reporting
verbs by source level."""

import json

import pytest

from manuscript.quality import style

from manuscript.storage.database import Database
from manuscript.literature.ingest import SourceLibrary
from manuscript.agents.roles import ROLES


def kinds(text, levels=None, prior=""):
    return [f.kind for f in style.style_check(text, levels, prior)]


def test_assertive_and_ai_patterns():
    assert "assertive_phrase" in kinds("Bu çalışma uykunun notları artırdığını kesinlikle kanıtlamaktadır [N-0001].")
    assert "ai_pattern" in kinds("Günümüzde uyku önemli bir rol oynamaktadır [N-0001].")
    assert "ai_pattern" in kinds("Sleep plays a pivotal role in learning [N-0001].")
    assert kinds("Uyku süresi notlarla ilişkili bulunmuştur [N-0001].") == []


def test_long_sentence():
    long_ = " ".join(["kelime"] * 31) + " [N-0001]."
    assert "long_sentence" in kinds(long_)
    assert "long_sentence" not in kinds(" ".join(["kelime"] * 30) + ".")


def test_repetition():
    t = "Uyku notları etkiler [N-0001]. Uyku ayrıca dikkati etkiler [N-0002]."
    assert "repetition" in kinds(t)
    t = "Okul başlama saati önemlidir. " * 2
    assert kinds(t).count("repetition") >= 1
    phrase = " ".join(f"okul başlama saati konusu {i}." for i in "abcd")
    assert any(f.kind == "repetition" and "okul başlama saati" in f.detail for f in style.style_check(phrase))


def test_abbreviation_redefinition_within_and_across_sections():
    assert "abbreviation_redefined" in kinds("Beden Kitle İndeksi (BKİ) ölçüldü. Sonra Beden Kitle İndeksi (BKİ) yeniden ölçüldü.")
    assert "abbreviation_redefined" in kinds("Beden Kitle İndeksi (BKİ) ölçüldü.", prior="Beden Kitle İndeksi (BKİ) tanımlandı.")
    assert "abbreviation_redefined" not in kinds("BKİ ölçüldü.", prior="Beden Kitle İndeksi (BKİ) tanımlandı.")


def test_reporting_verb_matches_source_level():
    primary_verb = "Smith uyku süresinin notları yükselttiğini bulmuştur [N-0001]."
    assert "reporting_verb" not in kinds(primary_verb, {"N-0001": 1})
    assert "reporting_verb" in kinds(primary_verb, {"N-0001": 2})
    assert "reporting_verb" in kinds(primary_verb, {"N-0001": 3})
    # level 2: fine with a second-hand marker
    assert "reporting_verb" not in kinds("Kaya'nın aktardığına göre Smith etkiyi bulmuştur [N-0001].", {"N-0001": 2})
    # level 3: review verb
    assert "reporting_verb" not in kinds("Derleme, uyku ile başarı arasındaki ilişkiyi özetlemektedir [N-0001].",
                                        {"N-0001": 3})
    # primary source written with second-hand wording
    assert "reporting_verb" in kinds("Smith (aktaran) etkiyi raporlamıştır [N-0001].", {"N-0001": 1})


@pytest.fixture
def con(tools, tmp_path):
    c = Database(tmp_path / "data" / "manuscript.db")
    tools.bind(c, "admin")
    with c.transaction():
        c.set_meta("language", "tr")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Tartışma"}])
    SourceLibrary(c).add(title="Review", authors="Kaya, A.", year=2022, venue="J", doi="10.1/a",
               pages=["Smith (2019) found that sleep improved grades."])
    return c


def test_note_level_stored_shown_and_checked(tools, con):
    with pytest.raises(ValueError, match="level"):
        tools.add_note("S-001", "Smith uyku etkisini bulmuş", "Smith (2019) found that sleep improved grades",
                       page=1, level=4)
    out = tools.add_note("S-001", "Smith uyku etkisini bulmuş (Kaya aktarıyor)",
                         "Smith (2019) found that sleep improved grades", page=1, sections=["1"], level=2)
    nid = out.split()[0]
    assert style.SOURCE_LEVELS[2] in tools.get_section_notes("1")
    tools.write_section("1", f"Beden Kitle İndeksi (BKİ) ölçülmüştür. Smith uykunun notları yükselttiğini "
                             f"bulmuştur [{nid}].", expected_version=0)
    tools.write_section("2", "Beden Kitle İndeksi (BKİ) burada yeniden açıldı.", expected_version=0)
    f1 = json.loads(tools.run_checks("1"))["findings"]
    assert any(f["kind"] == "reporting_verb" for f in f1)
    f2 = json.loads(tools.run_checks("2"))["findings"]
    assert any(f["kind"] == "abbreviation_redefined" for f in f2)      # defined in section 1
    assert tools.set_note_level(nid, 1).startswith("ok")
    f1 = json.loads(tools.run_checks("1"))["findings"]
    assert not any(f["kind"] == "reporting_verb" for f in f1)
    assert "abbreviation_redefined" in tools.lint_section("2")


def test_roles_carry_style_rules():
    w = ROLES["writer"].instructions
    for code in ("long_sentence", "assertive_phrase", "ai_pattern", "repetition", "abbreviation_redefined",
                 "reporting_verb", str(style.MAX_SENTENCE_WORDS)):
        assert code in w, code
    assert "set_note_level" in ROLES["researcher"].tools
    assert "set_note_level" in ROLES["researcher"].instructions
