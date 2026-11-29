"""Yazar üslubu: temkinli dil, AI kalıbı, tekrar, kısaltma tekrarı, uzun cümle, kaynak düzeyine göre akademik fiil."""

import json

import pytest

from makale import checks, tools
from makale.db import connect, set_meta, tx
from makale.ingest import add_source
from makale.roles import ROLES


def kinds(text, levels=None, prior=""):
    return [f.kind for f in checks.style_check(text, levels, prior)]


def test_assertive_and_ai_patterns():
    assert "iddialı_ifade" in kinds("Bu çalışma uykunun notları artırdığını kesinlikle kanıtlamaktadır [N-0001].")
    assert "ai_kalıbı" in kinds("Günümüzde uyku önemli bir rol oynamaktadır [N-0001].")
    assert "ai_kalıbı" in kinds("Sleep plays a pivotal role in learning [N-0001].")
    assert kinds("Uyku süresi notlarla ilişkili bulunmuştur [N-0001].") == []


def test_long_sentence():
    long_ = " ".join(["kelime"] * 31) + " [N-0001]."
    assert "uzun_cümle" in kinds(long_)
    assert "uzun_cümle" not in kinds(" ".join(["kelime"] * 30) + ".")


def test_repetition():
    t = "Uyku notları etkiler [N-0001]. Uyku ayrıca dikkati etkiler [N-0002]."
    assert "tekrar" in kinds(t)
    t = "Okul başlama saati önemlidir. " * 2
    assert kinds(t).count("tekrar") >= 1
    phrase = " ".join(f"okul başlama saati konusu {i}." for i in "abcd")
    assert any(f.kind == "tekrar" and "okul başlama saati" in f.detail for f in checks.style_check(phrase))


def test_abbreviation_redefinition_within_and_across_sections():
    assert "kısaltma_tekrarı" in kinds("Beden Kitle İndeksi (BKİ) ölçüldü. Sonra Beden Kitle İndeksi (BKİ) yeniden ölçüldü.")
    assert "kısaltma_tekrarı" in kinds("Beden Kitle İndeksi (BKİ) ölçüldü.", prior="Beden Kitle İndeksi (BKİ) tanımlandı.")
    assert "kısaltma_tekrarı" not in kinds("BKİ ölçüldü.", prior="Beden Kitle İndeksi (BKİ) tanımlandı.")


def test_reporting_verb_matches_source_level():
    primary_verb = "Smith uyku süresinin notları yükselttiğini bulmuştur [N-0001]."
    assert "akademik_fiil" not in kinds(primary_verb, {"N-0001": 1})
    assert "akademik_fiil" in kinds(primary_verb, {"N-0001": 2})
    assert "akademik_fiil" in kinds(primary_verb, {"N-0001": 3})
    # 2. düzey: aktarma işaretiyle uygun
    assert "akademik_fiil" not in kinds("Kaya'nın aktardığına göre Smith etkiyi bulmuştur [N-0001].", {"N-0001": 2})
    # 3. düzey: derleme fiili
    assert "akademik_fiil" not in kinds("Derleme, uyku ile başarı arasındaki ilişkiyi özetlemektedir [N-0001].",
                                        {"N-0001": 3})
    # birincil kaynak aktarma diliyle yazılmışsa
    assert "akademik_fiil" in kinds("Smith (aktaran) etkiyi raporlamıştır [N-0001].", {"N-0001": 1})


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "data" / "makale.db")
    tools.bind(c, "admin")
    with tx(c):
        set_meta(c, "language", "tr")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Tartışma"}])
    add_source(c, title="Review", authors="Kaya, A.", year=2022, venue="J", doi="10.1/a",
               pages=["Smith (2019) found that sleep improved grades."])
    return c


def test_note_level_stored_shown_and_checked(con):
    with pytest.raises(ValueError, match="level"):
        tools.add_note("S-001", "Smith uyku etkisini bulmuş", "Smith (2019) found that sleep improved grades",
                       page=1, level=4)
    out = tools.add_note("S-001", "Smith uyku etkisini bulmuş (Kaya aktarıyor)",
                         "Smith (2019) found that sleep improved grades", page=1, sections=["1"], level=2)
    nid = out.split()[0]
    assert "2. düzey: ikincil" in tools.get_section_notes("1")
    tools.write_section("1", f"Beden Kitle İndeksi (BKİ) ölçülmüştür. Smith uykunun notları yükselttiğini "
                             f"bulmuştur [{nid}].", expected_version=0)
    tools.write_section("2", "Beden Kitle İndeksi (BKİ) burada yeniden açıldı.", expected_version=0)
    f1 = json.loads(tools.run_checks("1"))["findings"]
    assert any(f["kind"] == "akademik_fiil" for f in f1)
    f2 = json.loads(tools.run_checks("2"))["findings"]
    assert any(f["kind"] == "kısaltma_tekrarı" for f in f2)      # 1. bölümde tanımlanmıştı
    assert tools.set_note_level(nid, 1).startswith("ok")
    f1 = json.loads(tools.run_checks("1"))["findings"]
    assert not any(f["kind"] == "akademik_fiil" for f in f1)
    assert "kısaltma_tekrarı" in tools.lint_section("2")


def test_roles_carry_style_rules():
    w = ROLES["writer"]["instructions"]
    for s in ("iddialı", "kalıp", "Tekrar", "ilk geçtiği yerde", "30 kelime", "2. düzey", "3. düzey"):
        assert s in w, s
    assert "set_note_level" in ROLES["researcher"]["tools"]
    assert "KAYNAK DÜZEYİ" in ROLES["researcher"]["instructions"]
