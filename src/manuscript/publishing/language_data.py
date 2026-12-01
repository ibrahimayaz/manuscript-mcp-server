"""Language resources for submission and revision documents, keyed by manuscript language code.

Text that ends up in a manuscript package (headings, letter phrases, month names) must be in the manuscript's
language; anything missing for a language falls back to English.
"""

from __future__ import annotations

import re

FALLBACK_LANG = "en"

# Headings and labels of the title page, declarations and highlights files
SUBMISSION_LABELS = {
    "en": {"authors": "Authors", "corresponding": "Corresponding author", "running_title": "Running title",
           "word_count": "Word count", "main_text": "main text", "abstract": "abstract",
           "objects": "Tables / Figures", "declarations": "Declarations", "funding": "Funding",
           "conflicts": "Conflicts of interest", "acknowledgements": "Acknowledgements",
           "author_contributions": "Author contributions", "data_availability": "Data availability",
           "ethics": "Ethics statement", "title_page": "Title page", "highlights": "Highlights",
           "ai_use": "Declaration of AI use"},
    "tr": {"authors": "Yazarlar", "corresponding": "Sorumlu yazar", "running_title": "Kısa başlık",
           "word_count": "Kelime sayısı", "main_text": "ana metin", "abstract": "özet",
           "objects": "Tablo / Şekil", "declarations": "Beyanlar", "funding": "Finansman",
           "conflicts": "Çıkar çatışması", "acknowledgements": "Teşekkür",
           "author_contributions": "Yazar katkıları", "data_availability": "Veri erişilebilirliği",
           "ethics": "Etik beyan", "title_page": "Başlık sayfası", "highlights": "Öne çıkanlar",
           "ai_use": "Yapay zekâ kullanım beyanı"},
}

# Declaration of AI use: FIXED standard text chosen by the user. Neither agents nor authors.json can change it.
# It closes the declarations of every submission and revision package (also anonymous ones: it does not
# identify anyone). Other manuscript languages use the English text.
AI_STATEMENT = {
    "tr": "Yapay zekâ (Claude, Anthropic), dil düzeltimi ve LaTeX'e dönüşüm işlemlerinde kullanılmıştır. Tüm "
          "hesaplamalar yazarlar tarafından gerçekleştirilmiştir. Tüm sorumluluk kabul edilmektedir.",
    "en": "Artificial intelligence (Claude, Anthropic) was used for language editing and conversion to LaTeX. All "
          "calculations were performed by the authors. The authors accept full responsibility.",
}

# Fixed parts of the cover letter (the agent writes only the body)
COVER_LETTER_TEXT = {
    "en": {"to": "To the Editor-in-Chief", "dear": "Dear Editor,", "close": "Sincerely,",
           "submit": "We are pleased to submit our {type} entitled “{title}” for consideration for publication in "
                     "{journal}.",
           "summary": "In brief, the study can be summarised as follows. {abstract}",
           "standard": "We confirm that this manuscript is original, has not been published previously and is not "
                       "under consideration for publication elsewhere. All authors have approved the manuscript and "
                       "agree with its submission to {journal}.",
           "blind": "The manuscript has been prepared for double-blind peer review; author information is provided "
                    "in a separate title page.",
           "thanks": "Thank you for considering our manuscript. We look forward to hearing from you."},
    "tr": {"to": "Editörlüğe", "dear": "Sayın Editör,", "close": "Saygılarımızla,",
           "submit": "“{title}” başlıklı {type} çalışmamızı {journal} dergisinde yayımlanmak üzere değerlendirmenize "
                     "sunuyoruz.",
           "summary": "Çalışma kısaca şöyle özetlenebilir: {abstract}",
           "standard": "Bu çalışmanın özgün olduğunu, daha önce yayımlanmadığını ve başka bir dergide "
                       "değerlendirme sürecinde bulunmadığını beyan ederiz. Tüm yazarlar makaleyi onaylamış ve "
                       "{journal} dergisine gönderilmesini kabul etmiştir.",
           "blind": "Makale çift kör hakemlik için hazırlanmıştır; yazar bilgileri ayrı başlık sayfasında sunulmuştur.",
           "thanks": "Değerlendirmeniz için teşekkür eder, olumlu yanıtınızı bekleriz."},
}

# Article type as named in the cover letter ("our {type} entitled ...")
ARTICLE_TYPE_NAMES = {
    "en": {"research": "research article", "review": "review article", "systematic": "systematic review",
           "meta": "meta-analysis", "short": "short communication", "case": "case study",
           "conceptual": "conceptual paper", "methods": "methods paper", "conference": "conference paper"},
    "tr": {"research": "araştırma makalesi", "review": "derleme / survey", "systematic": "sistematik derleme",
           "meta": "meta-analiz", "short": "kısa bildiri / mektup", "case": "vaka çalışması",
           "conceptual": "kuramsal / kavramsal makale", "methods": "yöntem / teknik makale",
           "conference": "konferans bildirisi"},
}

# Languages without an entry use the English month name (strftime %B)
MONTH_NAMES = {
    "tr": ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım",
           "Aralık"),
}

BABEL_LANGUAGES = {"en": "english", "tr": "turkish", "de": "ngerman", "fr": "french", "es": "spanish"}

# Phrases that reveal the authors' identity in an anonymous manuscript
SELF_REFERENCE_PATTERNS = {
    "en": r"(?:in )?our (?:previous|prior|earlier)(?: (?:work|study|studies|paper|research))?",
    "tr": r"(?:daha )?önceki (?:çalışma|araştırma)(?:mız|larımız)\w*",
}
SELF_REFERENCE_RE = re.compile(r"\b(" + "|".join(SELF_REFERENCE_PATTERNS.values()) + ")", re.IGNORECASE)

# Response to reviewers: headings and fixed paragraphs
RESPONSE_LETTER_LABELS = {
    "tr": {"title": "Hakem Yorumlarına Yanıt", "editor": "Editör", "reviewer": "Hakem", "comment": "Yorum",
           "response": "Yanıt", "changes": "Değişiklik", "section": "Bölüm", "abstract": "Özet",
           "none": "Metinde değişiklik yapılmadı.",
           "intro": "Sayın Editör,\n\nMakalemizi değerlendirdiğiniz ve hakemlerin değerli yorumlarını ilettiğiniz için "
                    "teşekkür ederiz. Yorumların her birini dikkatle inceledik ve makaleyi bu doğrultuda revize ettik. "
                    "Aşağıda her yoruma ayrı ayrı yanıt verdik; metindeki değişikliklerin yerini her yanıtın altında "
                    "belirttik.",
           "closing": "Yorumlarınızın makalenin niteliğine katkı sağladığını düşünüyoruz. İlginiz için tekrar "
                      "teşekkür ederiz.\n\nSaygılarımızla,"},
    "en": {"title": "Response to Reviewers", "editor": "Editor", "reviewer": "Reviewer", "comment": "Comment",
           "response": "Response", "changes": "Changes", "section": "Section", "abstract": "Abstract",
           "none": "No change was made to the text.",
           "intro": "Dear Editor,\n\nThank you for evaluating our manuscript and for forwarding the valuable comments "
                    "of the reviewers. We have carefully considered each comment and revised the manuscript "
                    "accordingly. Below we respond to each comment individually; the location of each change in "
                    "the text is given under the corresponding response.",
           "closing": "We believe the comments have improved the quality of the manuscript. Thank you again for "
                      "your consideration.\n\nYours sincerely,"},
}

# Tone lexicons for responses to reviewers (matched against normalised text in every language)
RUDE_PHRASES = {
    "tr": ("yanlış anlamış", "anlamamış", "hakem yanılıyor", "hakemin hatası", "saçma", "gereksiz bir",
           "zaten belirtilmişti", "zaten yazılmıştı", "dikkatle okunsaydı", "dikkatli okunursa", "açıkça görül",
           "elbette", "tabii ki", "katılmıyoruz", "kabul edilemez", "ilgisiz"),
    "en": ("misunderstood", "misunderstanding", "the reviewer is wrong", "reviewer failed", "obviously", "clearly",
           "of course", "as already stated", "as we already", "irrelevant", "nonsense", "we disagree",
           "careful reading", "simply wrong", "not our fault", "unreasonable"),
}
RESPECTFUL_PHRASES = {
    "tr": ("saygı", "anlayış", "takdir", "değerli", "teşekkür"),
    "en": ("respectfully", "appreciate", "understand", "thank", "grateful", "valuable"),
}
CHANGE_CLAIM_PHRASES = {
    "tr": ("revize", "güncelle", "eklendi", "ekledik", "değiştir", "çıkarıldı", "yeniden yaz", "düzeltildi",
           "düzelttik"),
    "en": ("revised", "updated", "added", "changed", "removed", "deleted", "rewritten", "corrected"),
}
# Reviewer / editor names accepted when parsing a decision letter
REVIEWER_WORDS = {"en": ("reviewer", "referee"), "tr": ("hakem",)}
EDITOR_WORDS = {"en": ("editor", "associate editor", "academic editor", "handling editor"), "tr": ("editör",)}


def for_lang(table: dict, lang_key: str):
    """Entry of a language-keyed table, falling back to English."""
    return table.get(lang_key, table[FALLBACK_LANG])

