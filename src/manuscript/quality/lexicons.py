"""Language resources for checking manuscripts, keyed by language code.

Every check applies the union of all languages (a Turkish manuscript may quote English and vice versa).
Turkish entries are stems: suffixes are free because matching is word-start only.
"""

from __future__ import annotations

from typing import Mapping

Lexicon = Mapping[str, tuple[str, ...]]


def merged(lexicon: Lexicon) -> tuple[str, ...]:
    """All languages of a lexicon, in declaration order."""
    return tuple(m for words in lexicon.values() for m in words)


# Upper-case letters that may start a name or an abbreviation
UPPER_LETTERS = "A-ZÇĞİÖŞÜ"

# Connectors between author names in hand-written citations: "Kaya ve Demir (2020)", "Smith et al. (2020)"
AUTHOR_CONNECTORS: Lexicon = {
    "tr": ("ve", "vd\\."),
    "en": ("and", "&", "et al\\."),
}

# Object names written before a hand-typed number ("Tablo 2", "Figure 3", "Eq. (1)")
OBJECT_NAMES: Lexicon = {
    "tr": ("Şekil", "Tablo", "Denklem", "Eşitlik"),
    "en": ("Figure", "Fig\\.", "Table", "Equation", "Eq\\."),
    "de": ("Abbildung", "Tabelle", "Gleichung"),
    "fr": ("Tableau", "Équation"),
    "es": ("Figura", "Tabla", "Ecuación"),
}

# Abbreviations that need no expansion on first use
KNOWN_ABBREVIATIONS: Lexicon = {
    "tr": ("ABD", "AB", "TL"),
    "en": ("USD", "EUR"),
    "roman": ("II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII"),
}

# Overconfident phrases: academic prose stays hedged whatever the source says
ASSERTIVE_PHRASES: Lexicon = {
    "tr": ("kanıtlamakta", "kanıtlamış", "kanıtladı", "kesinlikle", "şüphesiz", "kuşkusuz", "tartışmasız",
           "açıkça göstermekte", "açıkça ortaya koy", "her zaman", "asla ", "mutlaka", "hiç şüphe",
           "kesin olarak", "devrim niteliğinde", "çığır açan", "son derece", "tamamen çözmekte"),
    "en": ("proves", "proved", "undoubtedly", "unquestionabl", "clearly demonstrat", "definitively",
           "always ", "never ", "groundbreaking", "revolutionary", "beyond doubt"),
}

# Phrases language models overuse
AI_CLICHES: Lexicon = {
    "tr": ("günümüzde", "son yıllarda giderek", "giderek artan bir", "önemli bir rol oyna", "kritik bir rol oyna",
           "hayati bir rol", "kilit bir rol", "büyük önem taşı", "kritik öneme sahip", "ışık tut",
           "derinlemesine", "çok boyutlu bir", "çok yönlü bir", "kapsamlı bir şekilde", "bu bağlamda",
           "bu çerçevede", "bu noktada", "belirtmek gerekir ki", "unutulmamalıdır ki", "altını çizmek gerekir",
           "sonuç olarak söylenebilir ki", "yadsınamaz", "paradigma değişimi", "yol haritası"),
    "en": ("delve", "tapestry", "landscape of", "realm of", "in today's", "ever-evolving", "ever-changing",
           "plays a crucial role", "plays a pivotal role", "plays a vital role", "it is important to note",
           "it is worth noting", "pivotal", "underscore", "shed light", "sheds light", "navigat",
           "multifaceted", "holistic", "seamless", "leverag", "a testament to", "in conclusion "),
}

# Verbs that report a finding directly (fit a primary source only)
PRIMARY_VERBS: Lexicon = {
    "tr": ("bulmuş", "saptamış", "gözlemlemiş", "ölçmüş", "tespit etmiş", "raporlamış", "göstermiş", "elde etmiş"),
    "en": ("found ", "observed", "measured", "detected"),
}

# Markers of a finding reported second-hand (expected for a secondary source)
SECONDARY_MARKERS: Lexicon = {
    "tr": ("aktaran", "aktard", "aktarmakta", "aktarılmakta", "aktarıldığına", "göre", "bildirildiğine"),
    "en": ("cited in", "as reported by", "according to", "reported in"),
}

# Second-hand wording that a primary source should not get
CITED_IN_MARKERS: Lexicon = {
    "tr": ("aktaran",),
    "en": ("cited in", "as cited"),
}

# Reporting verbs to suggest per source level (1 primary, 2 secondary, 3 review/book)
REPORTING_VERB_EXAMPLES: Mapping[str, Mapping[int, str]] = {
    "tr": {
        1: "'bulmuştur', 'saptamıştır', 'gözlemlemiştir', 'raporlamıştır', 'göstermiştir'",
        2: "'... (aktaran)', '...'e göre ... belirtilmektedir', '... aktarmaktadır'",
        3: "'özetlemektedir', 'derlemektedir', 'ileri sürmektedir', 'tartışmaktadır', 'değerlendirmektedir'",
    },
    "en": {
        1: "'found', 'observed', 'reported', 'showed'",
        2: "'as cited in', 'as reported by', 'according to'",
        3: "'summarises', 'reviews', 'argues', 'discusses'",
    },
}

# Hedged alternatives suggested for assertive phrases
HEDGED_EXAMPLES: Lexicon = {
    "tr": ("işaret etmektedir", "düşündürmektedir", "ilişkili bulunmuştur"),
    "en": ("suggests", "indicates", "was associated with"),
}

# Words whose change alters the strength or meaning of a claim (copy editing must keep them)
MEANING_MARKERS: Mapping[str, Lexicon] = {
    "causality": {"tr": ("neden ol", "yol aç", "sonucunda", "etkiler", "etkile", "sağlar"),
                  "en": ("cause", "lead to", "leads to")},
    "association": {"tr": ("ilişki", "ilişkili", "bağlantılı", "korelasyon"),
                    "en": ("associated", "correlat")},
    "certainty": {"tr": ("kanıtla", "kesin", "açıkça göster", "şüphesiz"),
                  "en": ("prove", "clearly", "demonstrat")},
    "hedging": {"tr": ("işaret", "düşündür", "olası", "muhtemel", "olabil", "görece", "sınırlı"),
                "en": ("suggest", "may ", "might")},
    "quantity": {"tr": ("tüm", "bütün", "hiçbir", "her zaman", "bazı", "çoğu", "çoğunluk", "az sayıda", "nadiren"),
                 "en": ("all ", "most", "some ", "few")},
    "significance": {"tr": ("anlamlı", "önemli ölçüde", "belirgin"),
                     "en": ("significant",)},
    "negation": {"tr": ("değil", "yok", "bulunmamış", "gözlenmemiş"),
                 "en": ("not ", "no ")},
}

# ───────────── Humanizer tells ─────────────
# Adapted for academic prose from blader/humanizer (MIT License, Copyright (c) 2025 Siqi Chen), which builds on
# Wikipedia's "Signs of AI writing" (WikiProject AI Cleanup). Patterns that are normal in a paper are left out:
# passive voice (methods), "associated with" (a statistical term), roadmap sentences ("This section presents ...").
# Key: humanizer pattern number. Entries are matched at a word start (suffixes free), like the other lexicons.
HUMANIZER_PHRASES: Mapping[int, Lexicon] = {
    # 2 one-line closers that restate what the paragraph showed
    2: {"en": ("this highlights the", "this underscores the", "this shows the importance", "this demonstrates the "
               "importance", "that distinction matters", "the message is clear", "let that sink in", "overall, ",
               "ultimately, "),
        "tr": ("bunun önemini göstermektedir", "bu da göstermektedir ki", "bu durum açıkça göstermektedir", "nihayetinde",
               "özetle, ", "her şeyden önce")},
    # 3 sayings that sound deep
    3: {"en": ("the real question is", "at its core", "in reality", "what really matters", "fundamentally",
               "the deeper issue", "the heart of the matter", "the architecture of", "the currency of"),
        "tr": ("işin özünde", "asıl soru", "meselenin özü", "meselenin kalbi", "özünde", "gerçekte")},
    # 4 staged run-up before the point
    4: {"en": ("let's dive", "let us dive", "let's explore", "let us explore", "let's break", "here's what",
               "here is what you need", "without further ado", "here's the thing", "the thing is", "let's be honest"),
        "tr": ("gelin birlikte", "hadi ", "şimdi gelin", "işin aslı şu", "açık konuşmak gerekirse")},
    # 5 arguing with no one
    5: {"en": ("to be clear", "this is not to say", "don't get me wrong", "one might be tempted", "some might say",
               "some might argue", "you might think", "it would be easy to"),
        "tr": ("yanlış anlaşılmasın", "şunu belirtmek gerekir ki", "akla gelebilir ki", "bazıları şöyle diyebilir")},
    # 12 overused AI words (figurative uses; a technical 'robust' estimator is fine)
    12: {"en": ("additionally", "align with", "bolstered", "crucial", "deep dive", "delve", "enduring", "enhance",
                "garner", "interplay", "intricate", "intricacies", "landscape", "meticulous", "pivotal",
                "showcase", "tapestry", "testament", "underscore", "vibrant", "realm", "multifaceted", "holistic",
                "seamless", "leverag", "navigat", "ever-evolving", "ever-changing"),
         "tr": ("kritik öneme", "kilit ", "hayati ", "derinlemesine", "titizlikle", "çok boyutlu", "çok yönlü",
                "altını çiz", "ışık tut", "yadsınamaz", "paradigma değişimi", "yol haritası", "giderek artan",
                "günümüzde", "son yıllarda giderek")},
    # 13 inflated significance
    13: {"en": ("stands as a testament", "a pivotal moment", "a crucial moment", "plays a key role", "plays a crucial "
                "role", "plays a pivotal role", "plays a vital role", "underscores its importance", "reflects a broader",
                "lasting legacy", "enduring legacy", "setting the stage for", "evolving landscape", "indelible mark",
                "a step in the right direction", "the future looks bright"),
         "tr": ("önemli bir rol oyna", "kritik bir rol oyna", "hayati bir rol", "kilit bir rol", "büyük önem taşı",
                "dönüm noktası", "kalıcı bir iz", "zemin hazırla", "geleceğe ışık", "yeni bir çağ")},
    # 16 sales language
    16: {"en": ("profound", "exemplifies", "commitment to", "nestled", "in the heart of", "groundbreaking", "renowned",
                "diverse array", "breathtaking", "stunning", "remarkable", "unparalleled", "cutting-edge"),
         "tr": ("eşsiz", "benzersiz", "muazzam", "çarpıcı", "göz alıcı", "son teknoloji", "çığır açan",
                "devrim niteliğinde")},
    # 18 avoiding is / are / has
    18: {"en": ("serves as", "stands as", "functions as", "operates as", "boasts"),
         "tr": ("olarak hizmet ver", "işlevi gör", "rolünü üstlen")},
    # 22 chatbot residue
    22: {"en": ("i hope this helps", "certainly!", "of course!", "great question", "you're absolutely right",
                "let me know", "would you like", "as an ai", "here is a "),
         "tr": ("umarım yardımcı", "elbette!", "harika bir soru", "kesinlikle haklısınız", "bir yapay zeka")},
    # 23 knowledge-limit disclaimers and guesses
    23: {"en": ("as of my last", "my last training", "while specific details are limited", "based on available "
                "information", "not publicly available", "not widely documented", "it is believed that"),
         "tr": ("bilgi kesim", "mevcut bilgilere göre", "bilindiği kadarıyla")},
}

# 15 shallow -ing / -arak tails: ", highlighting ..." adds a claim no source supports
HUMANIZER_ING_TAILS: Lexicon = {
    "en": ("highlighting", "underscoring", "emphasizing", "emphasising", "ensuring", "reflecting", "symbolizing",
           "contributing to", "cultivating", "fostering", "encompassing", "showcasing"),
    "tr": ("vurgulayarak", "yansıtarak", "pekiştirerek", "altını çizerek", "katkıda bulunarak", "simgeleyerek"),
}

# 17 borrowed authority: a crowd invoked without a citation in the same sentence
HUMANIZER_AUTHORITY: Lexicon = {
    "en": ("experts argue", "experts agree", "studies show", "research shows", "research has shown", "it is widely "
           "accepted", "it is widely known", "many researchers", "several publications", "observers have"),
    "tr": ("uzmanlar", "araştırmalar göstermektedir", "çalışmalar göstermektedir", "yaygın olarak kabul",
           "birçok araştırmacı", "pek çok araştırmacı", "literatürde sıklıkla"),
}

# 1 "not X but Y" staging: regex (the formula exists in every language)
HUMANIZER_CONTRAST: Lexicon = {
    "en": (r"\bnot (?:just|only|merely|simply)\b.{1,90}?\bbut\b", r"\bit(?:'|’)?s not\b.{1,60}?[,;] it(?:'|’)?s\b",
           r"\bthis (?:does|did) not mean\b.{1,90}?\bit means\b", r"\bis not about\b.{1,80}?\bit is about\b"),
    "tr": (r"\b(?:sadece|yalnızca|salt|yalnız)\b.{1,90}?\bdeğil\b.{0,20}?\b(?:aynı zamanda|bilakis|tersine)\b",
           r"\bdeğil,\s*(?:aynı zamanda|bilakis)\b", r"\banlamına gelmez\b.{1,60}?\banlamına gelir\b"),
}
