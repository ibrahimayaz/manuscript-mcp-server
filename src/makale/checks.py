"""Model kullanmayan, deterministik halüsinasyon kontrolleri.

Bu katman ucuzdur (0 token) ve en sık uydurma türlerini yakalar:
  * var olmayan atıf kimliği
  * kaynakta geçmeyen sayı
  * kaynakta birebir geçmeyen alıntı
  * doğrulanmamış nota dayanan iddia
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass

NEEDS_SOURCE = "[KAYNAK GEREKLİ]"

CITE_RE = re.compile(r"\[\s*(N-\d{4}(?:\s*[,;]\s*N-\d{4})*)\s*\]")
NARR_RE = re.compile(r"(?<![\w@])@(N-\d{4})")   # cümle içi atıf: @N-0001 → Kaya (2022)
NOTE_ID_RE = re.compile(r"N-\d{4}")
# Modelin elle yazdığı atıflar (yazar/yıl uydurma riski): (Kaya, 2022), Kaya vd. (2022), [3], [1-4]
_UP = "A-ZÇĞİÖŞÜ"
MANUAL_CITE_RES = [
    re.compile(rf"\(\s*[{_UP}][\w'’-]+(?:\s+(?:ve|and|&|vd\.|et al\.)[^()]{{0,40}}?)?,?\s+(?:1[89]|20)\d\d[a-z]?(?:\s*[,;][^()]*)?\)"),
    re.compile(rf"[{_UP}][\w'’-]+(?:\s+(?:ve|and|&|vd\.|et al\.)(?:\s+[{_UP}][\w'’-]+)?)?\s+\((?:1[89]|20)\d\d[a-z]?\)"),
    re.compile(r"\[\d{1,3}(?:\s*[-–,]\s*\d{1,3})*\]"),
]


_ANY_CITE_RE = re.compile(CITE_RE.pattern + "|" + NARR_RE.pattern)

# Şekil / tablo / denklem: metinde @fig:x ile anılır, ayrı satırda [[fig:x]] ile yerleştirilir
LABEL = r"(?:fig|tbl|eq):[a-z0-9_-]+"
XREF_RE = re.compile(rf"(?<![\w@])@({LABEL})")
PLACE_RE = re.compile(rf"^[ \t]*\[\[({LABEL})\]\][ \t]*$", re.M)
# Elle yazılmış nesne numarası ("Tablo 2", "Figure 3", "Eq. (1)"): numarayı sistem verir
MANUAL_XREF_RE = re.compile(
    r"(?<!\w)(?:Şekil|Tablo|Denklem|Eşitlik|Figure|Fig\.|Table|Equation|Eq\.|Abbildung|Tabelle|Gleichung|"
    r"Tableau|Équation|Figura|Tabla|Ecuación)\s*\(?\d+\)?", re.I)


# Kullanıcının kendi verisine dayanan cümle: [D:olcum.csv] (veri dosyası) ya da [D:tarama] (tarama kaydı).
# Kaynakçaya girmez; çıktıda silinir. Cümledeki sayılar o veriyle doğrulanır.
DATA_RE = re.compile(r"\[D:([\w./\-]+)\]")   # alt klasör: [D:bulgular/tablolar/t1.csv]
# Sabit bulgu klasörü: bulgu bölümlerindeki veri etiketleri yalnızca buraya (ya da [D:tarama]) işaret edebilir.
RESULTS_FOLDER = "bulgular"
SCREENING_TAG = "tarama"


def strip_cites(text: str, repl: str = " ") -> str:
    """Atıf, veri ve nesne etiketlerini metinden çıkar (sayı kontrolü etiketteki rakamları saymasın)."""
    text = DATA_RE.sub(repl, PLACE_RE.sub(repl, text))
    return XREF_RE.sub(repl, NARR_RE.sub(repl, CITE_RE.sub(repl, text)))


# "%12,5", "12.5%", "1.250", "0,03" ...
NUM_RE = re.compile(r"(?<![\w.,])%?\s?(\d+(?:[.,]\d+)*)\s?%?(?![\w])")
QUOTE_RE = re.compile(r"[“\"]([^”\"]{8,})[”\"]")
SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+(?=[\"“(\[@A-ZÇĞİÖŞÜ0-9])")
_HYPHEN_BREAK = re.compile(r"(\w)[-­]\s*\n\s*(\w)")
_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "‘": "'", "’": "'"})
_DASHES = re.compile(r"[‐-―]")


def normalize(s: str) -> str:
    """Karşılaştırma için metni sadeleştir (PDF satır sonu tireleri, tırnaklar, boşluk)."""
    s = unicodedata.normalize("NFKC", s)
    s = _HYPHEN_BREAK.sub(r"\1\2", s)
    s = s.translate(_QUOTES)
    s = _DASHES.sub("-", s)
    s = re.sub(r"\s+", " ", s)
    return s.casefold().strip()


def quote_found(quote: str, haystack: str) -> bool:
    """Alıntı kaynak metninde birebir (normalize edilmiş) geçiyor mu?

    '...' veya '…' ile kısaltılmış alıntılarda her parça sırayla aranır.
    """
    hay = normalize(haystack)
    parts = [normalize(p) for p in re.split(r"\.\.\.|…|\[\.\.\.\]", quote)]
    parts = [p.strip(" .,;:\"'") for p in parts]
    parts = [p for p in parts if p]
    if not parts:
        return False
    pos = 0
    for p in parts:
        i = hay.find(p, pos)
        if i < 0:
            return False
        pos = i + len(p)
    return True


# Kaynaktan kopya: cümle (tırnaklı doğrudan alıntılar hariç) kaynakla bu kadar ardışık kelimeyi paylaşıyorsa
# kendi cümlesiyle yazılmamış sayılır.
COPY_RUN_WORDS = 8


def _words(s: str) -> list[str]:
    return re.findall(r"[^\W_]+", normalize(s))


def copied_run(sentence: str, source: str, n: int = COPY_RUN_WORDS) -> str:
    """Cümlenin kaynakla birebir paylaştığı en uzun ardışık kelime dizisi (en az n kelime); yoksa ''.
    Tırnak içindeki doğrudan alıntılar ve atıf/veri etiketleri karşılaştırmaya girmez."""
    sw = _words(QUOTE_RE.sub(" ", strip_cites(sentence)))
    if len(sw) < n or not source:
        return ""
    src = _words(source)
    grams = {tuple(src[i:i + n]) for i in range(len(src) - n + 1)}
    joined = " " + " ".join(src) + " "
    best: list[str] = []
    for i in range(len(sw) - n + 1):
        if tuple(sw[i:i + n]) not in grams:
            continue
        j = i + n
        while j < len(sw) and " " + " ".join(sw[i:j + 1]) + " " in joined:
            j += 1
        if j - i > len(best):
            best = sw[i:j]
    return " ".join(best)


def number_variants(token: str) -> set[str]:
    """'1.250' hem 1250 (TR binlik) hem 1.25 (EN ondalık) olabilir: iki yorumu da döndür."""
    out: set[str] = set()
    t = token.strip()
    # binlik ayırıcı yorumu: 1.250.000 / 1,250,000
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", t):
        out.add(str(int(re.sub(r"[.,]", "", t))))
    # ondalık yorumu: son ayırıcı ondalık
    m = re.fullmatch(r"(\d+(?:[.,]\d+)*?)(?:[.,](\d+))?", t)
    if m:
        whole = re.sub(r"[.,]", "", m.group(1))
        frac = (m.group(2) or "").rstrip("0")
        out.add(f"{int(whole)}.{frac}" if frac else str(int(whole)))
    return out


def numbers_in(text: str) -> set[str]:
    vals: set[str] = set()
    for m in NUM_RE.finditer(text):
        vals |= number_variants(m.group(1))
    return vals


def _significant_numbers(text: str, include_single: bool = False) -> list[str]:
    """Kontrol edilecek sayılar. Varsayılan: tek haneli tam sayılar (ör. '3 grup') hariç, yanlış alarm
    üretmesin diye. include_single=True (bulgu bölümü): HER sayı kontrol edilir; '7 katılımcı' gibi
    küçük bir bulgu sayısı da kullanıcının verisinde bulunmalıdır."""
    out = []
    for m in NUM_RE.finditer(text):
        tok = m.group(1)
        if not include_single and re.fullmatch(r"\d", tok):
            continue
        out.append(tok)
    return out


def split_sentences(text: str) -> list[str]:
    sents: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        para = PLACE_RE.sub("", para).strip()
        if not para or para.startswith("#"):
            continue
        for s in SENT_SPLIT_RE.split(para):
            s = s.strip()
            if not s:
                continue
            # Nokta sonrasına konmuş atıf etiketi ("... gösterir. [N-0001] Sonraki")
            # önceki cümleye aittir.
            m = re.match(r"(?:" + CITE_RE.pattern + r"[\s.]*)+", s)
            if sents and m:
                sents[-1] += " " + m.group(0).strip()
                s = s[m.end():].strip()
                if not s:
                    continue
            sents.append(s)
    return sents


def cited_ids(text: str) -> list[str]:
    """Parantez içi ve cümle içi atıflardaki not kimlikleri, metindeki sırasıyla."""
    ids: list[str] = []
    for m in _ANY_CITE_RE.finditer(text):
        ids.extend(NOTE_ID_RE.findall(m.group(0)))
    return ids


@dataclass
class Finding:
    kind: str
    severity: str  # error | warning | info
    sentence: str
    detail: str = ""


def check_text(text: str, notes: dict[str, dict], page_texts: dict[str, str] | None = None,
               data_texts: dict[str, str] | None = None, results: bool = False,
               copy_sources: str = "") -> list[Finding]:
    """Bir bölüm metnini notlara ve kullanıcının verisine karşı kontrol et.

    notes: {"N-0001": {"claim":..., "quote":..., "verified": 1, "source_id": "S-001"}}
    page_texts: {"N-0001": "<notun sayfasının tam metni>"} (alıntı kontrolü için, isteğe bağlı)
    data_texts: {"olcum.csv": "<veri dosyası metni>", "tarama": "<tarama raporu>"} ([D:...] etiketleri için)
    results: bulgu bölümü. Sayılar YALNIZCA kullanıcının verisinden gelebilir; literatür notu bulgu
             sayısının kaynağı olamaz (başka çalışmanın bulgusunu kendi bulgusu gibi sunma riski).
    copy_sources: atıfsız cümlelerin de karşılaştırılacağı kaynak metni (ör. bölüme bağlı notların alıntıları);
             kaynaktan tırnaksız kopya 'kaynaktan_kopya' hatasıdır.
    """
    page_texts = page_texts or {}
    data_texts = data_texts or {}
    findings: list[Finding] = []
    for sent in split_sentences(text):
        short = sent if len(sent) <= 160 else sent[:157] + "..."
        ids = cited_ids(sent)
        data = DATA_RE.findall(sent)
        body = strip_cites(sent, "")
        for d in data:
            if d not in data_texts:
                findings.append(Finding("unknown_data", "error", short,
                                        f"Veri etiketi tanımsız: [D:{d}] (list_datasets; tarama kaydı için [D:tarama])."))
        if results:
            for d in data:
                if d in data_texts and d != SCREENING_TAG and not d.startswith(RESULTS_FOLDER + "/"):
                    findings.append(Finding("results_data_outside_folder", "error", short,
                                            f"Bulgu bölümü yalnızca sabit '{RESULTS_FOLDER}/' klasöründen beslenir: "
                                            f"[D:{d}] bu klasörde değil (dosyayı {RESULTS_FOLDER}/ klasörüne koyun)."))
            data = [d for d in data if d == SCREENING_TAG or d.startswith(RESULTS_FOLDER + "/")]
        known_data = [d for d in data if d in data_texts]

        if NEEDS_SOURCE in sent:
            findings.append(Finding("needs_source", "warning", short, "Yazar kaynak bulamadığını işaretledi."))

        unknown = [i for i in ids if i not in notes]
        for i in unknown:
            findings.append(Finding("unknown_citation", "error", short, f"{i} veritabanında yok."))
        known = [i for i in ids if i in notes]

        for i in known:
            if not notes[i].get("verified"):
                findings.append(Finding("unverified_note", "warning", short,
                                        f"{i} notunun alıntısı kaynak metninde doğrulanmamış."))

        nums = _significant_numbers(body.replace(NEEDS_SOURCE, ""), include_single=results)
        if nums and results:
            if not known_data:
                findings.append(Finding("results_need_data", "error", short,
                                        "Bulgu bölümünde sayı kullanıcının verisinden gelmeli: [D:dosya] etiketi ekle "
                                        "(literatür notu bulgu kaynağı olamaz): " + ", ".join(nums)))
            else:
                available = numbers_in(" ".join(data_texts[d] for d in known_data))
                missing = [n for n in nums if not (number_variants(n) & available)]
                if missing:
                    findings.append(Finding("number_not_in_source", "error", short,
                                            "Veride geçmiyor: " + ", ".join(missing)))
        elif nums:
            if not known and not known_data:
                findings.append(Finding("uncited_number", "error", short,
                                        "Sayı içeren cümlede atıf ya da veri etiketi yok: " + ", ".join(nums)))
            else:
                pool = " ".join(notes[i]["claim"] + " " + notes[i]["quote"] for i in known)
                pool += " " + " ".join(page_texts.get(i, "") for i in known)
                pool += " " + " ".join(data_texts[d] for d in known_data)
                available = numbers_in(pool)
                missing = [n for n in nums if not (number_variants(n) & available)]
                if missing:
                    where = "atıf yapılan notlarda" + (" ve veride" if known_data else "")
                    if known_data and not known:
                        where = "veride"
                    findings.append(Finding("number_not_in_source", "error", short,
                                            f"{where.capitalize()} geçmiyor: " + ", ".join(missing)))

        src = " ".join(notes[i]["quote"] + " " + page_texts.get(i, "") for i in known) + " " + copy_sources
        run = copied_run(sent, src)
        if run:
            findings.append(Finding("kaynaktan_kopya", "error", short,
                                    f"Kaynakla {len(run.split())} ardışık kelime aynı: “{run[:100]}”. Kaynak cümlesini "
                                    "kopyalama: anlamı kendi cümlenle yaz ve atıf ver. Birebir aktarman gerekiyorsa "
                                    "kısa tut ve tırnak içine al (doğrudan alıntı)."))

        for m in QUOTE_RE.finditer(body):
            q = m.group(1)
            pool = " ".join(notes[i]["quote"] + " " + page_texts.get(i, "") for i in known)
            if not known or not quote_found(q, pool):
                findings.append(Finding("quote_not_in_source", "error", short,
                                        f"Alıntı kaynakta birebir bulunamadı: “{q[:80]}”"))

        for rx in MANUAL_CITE_RES:
            for mm in rx.finditer(body):
                findings.append(Finding("manual_citation", "error", short,
                                        f"Elle yazılmış atıf: '{mm.group(0)}'. Yazar/yıl uydurulmuş olabilir; "
                                        "[N-xxxx] veya @N-xxxx etiketi kullan."))

        for mm in MANUAL_XREF_RE.finditer(body):
            findings.append(Finding("manual_xref", "error", short,
                                    f"Elle yazılmış nesne numarası: '{mm.group(0)}'. @fig:/@tbl:/@eq: etiketi kullan; "
                                    "numarayı sistem verir."))

        if not ids and not data and NEEDS_SOURCE not in sent and not nums:
            findings.append(Finding("uncited_sentence", "info", short,
                                    "Atıfsız cümle (genel ifade değilse kaynak gerekir)."))
    return findings


def abstract_structure(text: str, rules: dict) -> tuple[list[str], list[str]]:
    """Özetin yapısal kontrolü: (red_gerekçeleri, uyarılar). Yazı kalitesini değil, giriş-gelişme-sonuç
    kurgusunun ve geçişlerin ölçülebilir önkoşullarını denetler."""
    errors, warns = [], []
    sents = [s for s in SENT_SPLIT_RE.split(" ".join(text.split())) if s.strip()]
    if rules.get("structured"):
        missing = [h for h in rules["headings"] if not re.search(rf"(^|\s){re.escape(h)}\s*:", text)]
        if missing:
            errors.append("yapılandırılmış özette eksik başlık: " + ", ".join(missing) + " ('Başlık: ...' biçiminde)")
    elif len(sents) < rules["min_sentences"]:
        errors.append(f"{len(sents)} cümle; giriş-gelişme-sonuç için en az {rules['min_sentences']} cümle gerekir")
    long_ = [i + 1 for i, s in enumerate(sents) if len(s.split()) > rules["max_sentence_words"]]
    if long_:
        errors.append(f"{rules['max_sentence_words']} kelimeyi aşan cümle(ler): {long_} (böl)")
    firsts = [normalize(s.split()[0]).strip(",.;:") for s in sents if s.split()]
    rep = [i + 1 for i in range(1, len(firsts)) if firsts[i] == firsts[i - 1]]
    if rep:
        warns.append(f"ardışık cümleler aynı sözcükle başlıyor (cümle {rep}): geçişleri çeşitlendir")
    words = len(text.split())
    if words < 0.6 * rules["max_words"]:
        warns.append(f"{words} kelime; sınırın ({rules['max_words']}) çok altında, bulgular yeterince verilmemiş olabilir")
    return errors, warns


def summarize(findings: list[Finding]) -> dict:
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    return {"counts": counts, "findings": [asdict(f) for f in findings]}


# ═════════════════════ Dil düzeltimi: anlam koruma ve lint ═════════════════════

QUOTE_ANY_RE = re.compile(r"[“\"]([^”\"]+)[”\"]")


def invariants(text: str) -> dict:
    """Dil düzeltiminde DEĞİŞMEMESİ gerekenler: atıflar (sırasıyla), sayılar, alıntılar, işaretler."""
    body = strip_cites(text)
    return {
        "atıflar": cited_ids(text),
        "sayılar": sorted(normalize(m.group(1)).replace(",", ".") for m in NUM_RE.finditer(body)),
        "alıntılar": [normalize(q) for q in QUOTE_ANY_RE.findall(body)],
        "[KAYNAK GEREKLİ]": text.count(NEEDS_SOURCE),
        "nesne atıfları": XREF_RE.findall(text),
        "veri etiketleri": DATA_RE.findall(text),
        "nesne yerleşimleri": PLACE_RE.findall(text),
    }


def invariant_violations(old: str, new: str) -> list[str]:
    a, b = invariants(old), invariants(new)
    return [k for k in a if a[k] != b[k]]


# Anlamı (iddianın gücünü) değiştiren ifadeler. Kök eşleşmesi: Türkçe ekler serbest.
MEANING_MARKERS: dict[str, tuple[str, ...]] = {
    "nedensellik": ("neden ol", "yol aç", "sonucunda", "etkiler", "etkile", "sağlar", "cause", "lead to", "leads to"),
    "ilişki": ("ilişki", "ilişkili", "bağlantılı", "korelasyon", "associated", "correlat"),
    "kesinlik": ("kanıtla", "kesin", "açıkça göster", "şüphesiz", "prove", "clearly", "demonstrat"),
    "temkin": ("işaret", "düşündür", "olası", "muhtemel", "olabil", "görece", "sınırlı", "suggest", "may ", "might"),
    "nicelik": ("tüm", "bütün", "hiçbir", "her zaman", "bazı", "çoğu", "çoğunluk", "az sayıda", "nadiren",
                "all ", "most", "some ", "few"),
    "anlamlılık": ("anlamlı", "önemli ölçüde", "belirgin", "significant"),
    "olumsuzluk": ("değil", "yok", "bulunmamış", "gözlenmemiş", "not ", "no "),
}


def meaning_profile(text: str) -> dict[str, int]:
    t = " " + normalize(strip_cites(text)) + " "
    return {cat: sum(t.count(" " + m) + t.count("-" + m) for m in marks) for cat, marks in MEANING_MARKERS.items()}


def meaning_changes(old: str, new: str) -> list[str]:
    a, b = meaning_profile(old), meaning_profile(new)
    return [f"{k} {a[k]}→{b[k]}" for k in a if a[k] != b[k]]


ABBR_RE = re.compile(r"(?<![\w-])([A-ZÇĞİÖŞÜ]{2,6})(?![\w-])")
ABBR_IGNORE = {"ABD", "AB", "TL", "USD", "EUR", "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII"}
DEC_TR = re.compile(r"(?<![\d.,])\d+,\d{1,2}(?![\d.,])")       # 12,5
DEC_EN = re.compile(r"(?<![\d.,])\d+\.\d{1,2}(?![\d.,])")      # 12.5  (3 haneli kısım binlik olabilir: hariç)
PCT_PRE = re.compile(r"%\s?\d")
PCT_POST = re.compile(r"\d\s?%")


def _variant_re(variant: str) -> re.Pattern:
    # Kelime başında eşleş, sonundaki Türkçe eklere izin ver ("örnek grup" → "örnek grubu" için kök yazılmalı)
    return re.compile(r"(?<![\wçğıöşü])" + re.escape(normalize(variant)))


def lint_sections(sections: list[tuple[str, str]], glossary: dict[str, list[str]]) -> list[dict]:
    """Model kullanmayan dil denetimi. sections: [(id, metin)] makale sırasıyla.
    glossary: {tercih_edilen_terim: [kaçınılacak varyantlar]}"""
    out: list[dict] = []
    seen_abbr: set[str] = set()
    dec_tr = dec_en = pct_pre = pct_post = 0
    for sid, text in sections:
        body = strip_cites(text)
        norm = normalize(body)
        for term, variants in glossary.items():
            for v in variants:
                n = len(_variant_re(v).findall(norm))
                if n:
                    out.append({"section": sid, "kind": "terim", "severity": "warning",
                                "detail": f"'{v}' {n} kez geçiyor → sözlükte tercih edilen: '{term}'"})
        for m in ABBR_RE.finditer(body):
            ab = m.group(1)
            if ab in seen_abbr or ab in ABBR_IGNORE:
                continue
            seen_abbr.add(ab)
            before = body[max(0, m.start() - 1):m.start()]
            if before != "(":
                out.append({"section": sid, "kind": "kısaltma", "severity": "warning",
                            "detail": f"'{ab}' ilk geçtiği yerde açılmamış (beklenen: 'Açık Adı ({ab})')"})
        for pat, msg in ((r"[^\S\n]{2,}", "çift boşluk"), (r"[^\S\n]+[,.;:!?](?!\d)", "noktalama öncesi boşluk")):
            n = len(re.findall(pat, text))  # orijinal metin: atıf silme yapay boşluk üretmesin
            if n:
                out.append({"section": sid, "kind": "biçim", "severity": "info", "detail": f"{msg}: {n}"})
        c_tr, c_en = len(DEC_TR.findall(body)), len(DEC_EN.findall(body))
        c_pre, c_post = len(PCT_PRE.findall(body)), len(PCT_POST.findall(body))
        dec_tr, dec_en, pct_pre, pct_post = dec_tr + c_tr, dec_en + c_en, pct_pre + c_pre, pct_post + c_post
    if dec_tr and dec_en:
        out.append({"section": "*", "kind": "sayı biçimi", "severity": "warning",
                    "detail": f"ondalık ayırıcı karışık: virgül {dec_tr}, nokta {dec_en} (stil rehberine göre birini seç)"})
    if pct_pre and pct_post:
        out.append({"section": "*", "kind": "sayı biçimi", "severity": "warning",
                    "detail": f"yüzde biçimi karışık: '%12' {pct_pre}, '12%' {pct_post}"})
    prior = ""
    for sid, text in sections:
        out += [{"section": sid, "kind": f.kind, "severity": f.severity, "detail": f"{f.detail} — {f.sentence}"}
                for f in style_check(text, prior_text=prior)]
        prior += "\n\n" + text
    return out


# ═════════════════════ Yazar üslubu: temkin, AI kalıbı, tekrar, kısaltma, kaynak düzeyi ═════════════════════

MAX_SENTENCE_WORDS = 30

# Kaynak düzeyi (notes.level): hangi akademik fiil ailesinin kullanılacağını belirler
LEVELS = {1: "birincil", 2: "ikincil (aktarılan)", 3: "üçüncül (derleme/kitap)"}
LEVEL_VERBS = {
    1: "kendi bulgusu: 'bulmuştur', 'saptamıştır', 'gözlemlemiştir', 'raporlamıştır', 'göstermiştir' / "
       "'found', 'observed', 'reported', 'showed'",
    2: "aktarılan bulgu: '... (aktaran)', '...'e göre ... belirtilmektedir', '... aktarmaktadır' / "
       "'as cited in', 'as reported by', 'according to'",
    3: "derleme/sentez: 'özetlemektedir', 'derlemektedir', 'ileri sürmektedir', 'tartışmaktadır', "
       "'değerlendirmektedir' / 'summarises', 'reviews', 'argues', 'discusses'",
}

# Doğrudan bulgu bildiren fiiller (birincil kaynak için uygun; 2.-3. düzeyde uygunsuz)
_PRIMARY_VERBS = ("bulmuş", "saptamış", "gözlemlemiş", "ölçmüş", "tespit etmiş", "raporlamış", "göstermiş",
                  "elde etmiş", "found ", "observed", "measured", "detected")
# Aktarma işaretleri (2. düzey için beklenir)
_SECONDARY_MARKS = ("aktaran", "aktard", "aktarmakta", "aktarılmakta", "aktarıldığına", "göre", "bildirildiğine",
                    "cited in", "as reported by", "according to", "reported in")

# İddialı/kesin ifadeler: kaynakta ne yazarsa yazsın akademik metinde temkinli dil kullanılır
ASSERTIVE = ("kanıtlamakta", "kanıtlamış", "kanıtladı", "kesinlikle", "şüphesiz", "kuşkusuz", "tartışmasız",
             "açıkça göstermekte", "açıkça ortaya koy", "her zaman", "asla ", "mutlaka", "hiç şüphe",
             "kesin olarak", "devrim niteliğinde", "çığır açan", "son derece", "tamamen çözmekte",
             "proves", "proved", "undoubtedly", "unquestionabl", "clearly demonstrat", "definitively",
             "always ", "never ", "groundbreaking", "revolutionary", "beyond doubt")

# Dil modellerinin sık kullandığı kalıplar
AI_PATTERNS = ("günümüzde", "son yıllarda giderek", "giderek artan bir", "önemli bir rol oyna", "kritik bir rol oyna",
               "hayati bir rol", "kilit bir rol", "büyük önem taşı", "kritik öneme sahip", "ışık tut",
               "derinlemesine", "çok boyutlu bir", "çok yönlü bir", "kapsamlı bir şekilde", "bu bağlamda",
               "bu çerçevede", "bu noktada", "belirtmek gerekir ki", "unutulmamalıdır ki", "altını çizmek gerekir",
               "sonuç olarak söylenebilir ki", "yadsınamaz", "paradigma değişimi", "yol haritası",
               "delve", "tapestry", "landscape of", "realm of", "in today's", "ever-evolving", "ever-changing",
               "plays a crucial role", "plays a pivotal role", "plays a vital role", "it is important to note",
               "it is worth noting", "pivotal", "underscore", "shed light", "sheds light", "navigat",
               "multifaceted", "holistic", "seamless", "leverag", "a testament to", "in conclusion ")

ABBR_DEF_RE = re.compile(r"([A-Za-zÇĞİÖŞÜçğıöşü][\w'’-]*(?:\s+[\w'’-]+){0,6})\s*\(([A-ZÇĞİÖŞÜ]{2,6})s?\)")


def _has(text_norm: str, marks: tuple[str, ...]) -> list[str]:
    """Sözcük başında eşleşen işaretler (Türkçe ekler serbest; noktalama yok sayılır)."""
    t = " " + re.sub(r"[^\w'’-]+", " ", text_norm) + " "
    return [m.strip() for m in marks if (" " + m) in t]


def _first_word(s: str) -> str:
    w = s.split()
    return normalize(w[0]).strip(",.;:\"'“”()") if w else ""


def style_check(text: str, levels: dict[str, int] | None = None, prior_text: str = "") -> list[Finding]:
    """Yazar üslubu (0 token): uzun cümle, iddialı ifade, AI kalıbı, tekrar, yeniden tanımlanan kısaltma ve
    kaynak düzeyiyle uyumsuz akademik fiil. levels: {not_id: 1|2|3}; prior_text: önceki bölümler (kısaltma)."""
    levels = levels or {}
    out: list[Finding] = []
    sents = split_sentences(text)
    defined = {m.group(2) for m in ABBR_DEF_RE.finditer(strip_cites(prior_text))}
    firsts: list[str] = []
    seen_sents: set[str] = set()
    for sent in sents:
        short = sent if len(sent) <= 160 else sent[:157] + "..."
        body = strip_cites(sent).replace(NEEDS_SOURCE, " ")
        norm = normalize(body)
        n = len(body.split())
        if n > MAX_SENTENCE_WORDS:
            out.append(Finding("uzun_cümle", "warning", short,
                               f"{n} kelime (sınır {MAX_SENTENCE_WORDS}): iki ya da daha fazla cümleye böl"))
        hits = _has(norm, ASSERTIVE)
        if hits:
            out.append(Finding("iddialı_ifade", "warning", short,
                               f"kesin/iddialı ifade: {', '.join(hits)} → temkinli dil ('işaret etmektedir', "
                               "'düşündürmektedir', 'ilişkili bulunmuştur')"))
        hits = _has(norm, AI_PATTERNS)
        if hits:
            out.append(Finding("ai_kalıbı", "warning", short,
                               f"kalıp ifade: {', '.join(hits)} → doğrudan ve somut söyle ya da çıkar"))
        key = re.sub(r"\W+", " ", norm).strip()
        if key and key in seen_sents:
            out.append(Finding("tekrar", "warning", short, "aynı cümle bölümde birden fazla geçiyor"))
        seen_sents.add(key)
        fw = _first_word(body)
        if fw and firsts and firsts[-1] == fw and len(fw) > 2:
            out.append(Finding("tekrar", "warning", short, f"ardışık cümleler aynı sözcükle başlıyor: '{fw}'"))
        firsts.append(fw)
        for m in ABBR_DEF_RE.finditer(body):
            ab = m.group(2)
            if ab in defined:
                out.append(Finding("kısaltma_tekrarı", "warning", short,
                                   f"'{ab}' daha önce tanımlandı: açılımı ve parantezi tekrar yazma, yalnızca '{ab}' kullan"))
            defined.add(ab)
        lv = [levels[i] for i in cited_ids(sent) if i in levels]
        if lv and min(lv) >= 2:
            verbs = _has(norm, _PRIMARY_VERBS)
            if verbs and not (max(lv) == 2 and _has(norm, _SECONDARY_MARKS)):
                L = max(lv)
                out.append(Finding("akademik_fiil", "warning", short,
                                   f"atıf {LEVELS[L]} kaynağa dayanıyor ama doğrudan bulgu fiili var "
                                   f"({', '.join(verbs)}) → {LEVEL_VERBS[L]}"))
        elif lv and max(lv) == 1 and _has(norm, ("aktaran", "cited in", "as cited")):
            out.append(Finding("akademik_fiil", "warning", short,
                               "atıf birincil kaynağa ama cümle aktarma diliyle yazılmış → " + LEVEL_VERBS[1]))
    # Bölüm içinde 3'ten fazla tekrarlanan 3 sözcüklü öbek (atıf/sayı hariç)
    words = re.findall(r"[^\W\d_]+", normalize(strip_cites(text)))
    grams: dict[str, int] = {}
    for i in range(len(words) - 2):
        g = " ".join(words[i:i + 3])
        if all(len(w) > 2 for w in words[i:i + 3]):
            grams[g] = grams.get(g, 0) + 1
    for g, c in sorted(grams.items(), key=lambda x: -x[1]):
        if c > 3:
            out.append(Finding("tekrar", "warning", "*", f"'{g}' öbeği {c} kez geçiyor: farklı ifade et ya da birleştir"))
    return out
