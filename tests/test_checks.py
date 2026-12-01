from manuscript.quality import checks


def test_quote_survives_pdf_hyphenation_and_quotes():
    page = "Bulgular, katılım-\ncıların “belirgin bir artış” gösterdiğini ortaya koymuştur."
    assert checks.quote_found("katılımcıların \"belirgin bir artış\" gösterdiğini", page)


def test_quote_with_ellipsis_must_keep_order():
    page = "Birinci kısım burada. Arada başka şeyler var. İkinci kısım sonra gelir."
    assert checks.quote_found("Birinci kısım burada ... İkinci kısım", page)
    assert not checks.quote_found("İkinci kısım ... Birinci kısım", page)


def test_fabricated_quote_rejected():
    assert not checks.quote_found("tamamen uydurma bir cümle", "Kaynakta başka bir şey yazıyor.")


def test_number_variants_turkish_and_english():
    assert "12.5" in checks.numbers_in("oran %12,5 olarak bulundu")
    assert "12.5" in checks.numbers_in("rate was 12.5%")
    assert "1250" in checks.numbers_in("1.250 katılımcı")


NOTES = {
    "N-0001": {"claim": "Katılımcıların %34'ünde artış görüldü.", "quote": "34% of participants improved",
               "verified": 1, "source_id": "S-001"},
    "N-0002": {"claim": "Örneklem 1.250 kişidir.", "quote": "a sample of 1,250 adults",
               "verified": 0, "source_id": "S-002"},
}


def kinds(text):
    return {f.kind for f in checks.check_text(text, NOTES)}


def test_clean_sentence_passes():
    assert kinds("Katılımcıların %34'ünde iyileşme gözlenmiştir [N-0001].") == set()


def test_number_not_in_source():
    assert "number_not_in_source" in kinds("Katılımcıların %43'ünde iyileşme gözlenmiştir [N-0001].")


def test_uncited_number():
    assert "uncited_number" in kinds("Katılımcıların %34'ünde iyileşme gözlenmiştir.")


def test_unknown_citation():
    assert "unknown_citation" in kinds("Bu etki güçlüdür [N-0999].")


def test_unverified_note_warns():
    assert "unverified_note" in kinds("Örneklem 1.250 yetişkinden oluşur [N-0002].")


def test_thousands_separator_matches_across_languages():
    assert "number_not_in_source" not in kinds("Örneklem 1.250 yetişkinden oluşur [N-0002].")


def test_quote_not_in_source():
    assert "quote_not_in_source" in kinds("Yazarlar “dramatik bir dönüşüm yaşandı” der [N-0001].")


def test_citation_after_period_attaches_to_sentence():
    sents = checks.split_sentences("İlk cümle %34 artış gösterir. [N-0001] İkinci cümle burada.")
    assert len(sents) == 2 and "[N-0001]" in sents[0]


def test_needs_source_marker():
    assert "needs_source" in kinds("Bu alan hızla büyümektedir [SOURCE NEEDED].")
