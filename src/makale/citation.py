"""Atıf stilleri: profil, yazım kuralları, önizleme ve Pandoc/BibTeX dönüşümü.

Stil projenin başında KULLANICIYA sorulur (makale init / makale style) ve planlamayı,
yazımı, kontrolleri ve çıktıyı belirler. Ajanlar stili değiştiremez.

Yazarın kullandığı etiketler (stil bağımsız; stil değişince metne dokunulmaz):
  [N-0001] veya [N-0001, N-0002]  → parantez içi atıf   (Kaya, 2022)   /  [3]
  @N-0001                          → cümle içi atıf      Kaya (2022)    /  Kaya vd. [3]
Yazar adı ve yıl ASLA elle yazılmaz; sistem kaynak tablosundan üretir.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata

from .checks import CITE_RE, NARR_RE, NOTE_ID_RE, QUOTE_ANY_RE
from .db import get_meta

STYLES: dict[str, dict] = {
    "apa": {
        "name": "APA 7", "csl": "apa", "family": "author-date",
        "paren": "(Kaya, 2022)", "narr": "Kaya (2022)",
        "quotes": "Doğrudan alıntıya izin var; sayfa numarası (s. 14) sistem tarafından eklenir. 40 kelimeden uzun alıntıdan kaçın.",
        "max_refs": None,
        "planning": "Sosyal bilimler/eğitim/psikoloji. Literatür bölümünde çalışmaları yazar adıyla karşılaştırmak yaygındır (cümle içi atıf).",
    },
    "ieee": {
        "name": "IEEE", "csl": "ieee", "family": "numeric",
        "paren": "[3]", "narr": "Kaya vd. [3]",
        "quotes": "Doğrudan alıntı nadirdir; bulguyu yorumlayarak aktar.",
        "max_refs": None,
        "planning": "Mühendislik/bilgisayar. Numaralar ilk geçiş sırasına göre verilir; giriş bölümünde ilgili çalışmalar gruplanarak atıflanır ([1]-[4]).",
    },
    "nature": {
        "name": "Nature", "csl": "nature", "family": "numeric",
        "paren": "üst simge ³", "narr": "Kaya vd.³",
        "quotes": "Doğrudan alıntı kullanma; yorumlayarak aktar.",
        "max_refs": 50,
        "planning": "Doğa bilimleri. Kaynak sayısı sınırlıdır (makale ~50): kaynakları bölümlere dikkatle dağıt, "
                    "her iddia için en güçlü 1-2 kaynağı seç. Metin kısa ve yoğun olmalı.",
    },
    "vancouver": {
        "name": "Vancouver", "csl": "vancouver", "family": "numeric",
        "paren": "(3)", "narr": "Kaya vd. (3)",
        "quotes": "Doğrudan alıntı nadirdir; yorumlayarak aktar.",
        "max_refs": None,
        "planning": "Tıp/sağlık bilimleri. Numaralar ilk geçiş sırasına göredir.",
    },
    "ama": {
        "name": "AMA", "csl": "american-medical-association", "family": "numeric",
        "paren": "üst simge ³", "narr": "Kaya vd.³",
        "quotes": "Doğrudan alıntı nadirdir; yorumlayarak aktar.",
        "max_refs": None,
        "planning": "Tıp dergileri (JAMA vb.).",
    },
    "chicago": {
        "name": "Chicago (yazar-tarih)", "csl": "chicago-author-date", "family": "author-date",
        "paren": "(Kaya 2022)", "narr": "Kaya (2022)",
        "quotes": "Doğrudan alıntıya izin var; sayfa numarası sistem tarafından eklenir.",
        "max_refs": None,
        "planning": "Tarih, sosyal bilimler.",
    },
    "harvard": {
        "name": "Harvard", "csl": "harvard-cite-them-right", "family": "author-date",
        "paren": "(Kaya, 2022)", "narr": "Kaya (2022)",
        "quotes": "Doğrudan alıntıya izin var; sayfa numarası sistem tarafından eklenir.",
        "max_refs": None,
        "planning": "İşletme, sosyal bilimler.",
    },
    "mla": {
        "name": "MLA 9", "csl": "modern-language-association", "family": "author-page",
        "paren": "(Kaya 14)", "narr": "Kaya",
        "quotes": "Doğrudan alıntı yaygındır; sayfa numarası sistem tarafından eklenir.",
        "max_refs": None,
        "planning": "Dil, edebiyat, beşeri bilimler. Metin yorumu ve alıntı ağırlıklıdır.",
    },
}


LANGS: dict[str, dict] = {
    "en": {"name": "English", "pandoc": "en-US", "and": "and", "etal": "et al.", "nd": "n.d.", "refs": "References", "page": "p.", "fig": "Figure", "tbl": "Table", "eq": "Equation", "abstract": "Abstract", "keywords": "Keywords"},
    "tr": {"name": "Türkçe", "pandoc": "tr-TR", "and": "ve", "etal": "vd.", "nd": "t.y.", "refs": "Kaynakça", "page": "s.", "fig": "Şekil", "tbl": "Tablo", "eq": "Denklem", "abstract": "Özet", "keywords": "Anahtar kelimeler"},
    "de": {"name": "Deutsch", "pandoc": "de-DE", "and": "und", "etal": "u. a.", "nd": "o. J.", "refs": "Literatur", "page": "S.", "fig": "Abbildung", "tbl": "Tabelle", "eq": "Gleichung", "abstract": "Zusammenfassung", "keywords": "Schlüsselwörter"},
    "fr": {"name": "Français", "pandoc": "fr-FR", "and": "et", "etal": "et al.", "nd": "s.d.", "refs": "Références", "page": "p.", "fig": "Figure", "tbl": "Tableau", "eq": "Équation", "abstract": "Résumé", "keywords": "Mots-clés"},
    "es": {"name": "Español", "pandoc": "es-ES", "and": "y", "etal": "et al.", "nd": "s.f.", "refs": "Referencias", "page": "p.", "fig": "Figura", "tbl": "Tabla", "eq": "Ecuación", "abstract": "Resumen", "keywords": "Palabras clave"},
}
DEFAULT_LANG = "en"      # makale dili seçilmemişse İngilizce
DEFAULT_STYLE = "ieee"   # atıf stili seçilmemişse IEEE


def lang_key(con: sqlite3.Connection) -> str:
    """Seçilen makale dili; seçilmemişse varsayılan (İngilizce)."""
    return get_meta(con, "language", "") or DEFAULT_LANG


def lang_chosen(con: sqlite3.Connection) -> bool:
    return bool(get_meta(con, "language", ""))


def lang(con: sqlite3.Connection) -> dict:
    return {"key": lang_key(con), **LANGS[lang_key(con)]}


def style_key(con: sqlite3.Connection) -> str:
    """Seçilen atıf stili; seçilmemişse varsayılan (IEEE)."""
    return get_meta(con, "citation_style", "") or DEFAULT_STYLE


def style_chosen(con: sqlite3.Connection) -> bool:
    return bool(get_meta(con, "citation_style", ""))


def user_max_refs(con: sqlite3.Connection) -> int | None:
    """Kullanıcının seçtiği en fazla kaynak sayısı (planlamadan önce sorulur)."""
    v = get_meta(con, "max_refs", "")
    return int(v) if v else None


def max_refs(con: sqlite3.Connection) -> int | None:
    """Geçerli kaynak sınırı: kullanıcı seçimi ile atıf stilinin sınırından (ör. Nature 50) küçük olanı."""
    vals = [v for v in (user_max_refs(con), (profile(con) or {}).get("max_refs")) if v]
    return min(vals) if vals else None


def ref_budget(con: sqlite3.Connection) -> tuple[int, int | None]:
    """(kayıtlı kaynak sayısı, sınır)."""
    return con.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"], max_refs(con)


def budget_rule(con: sqlite3.Connection) -> str:
    used, lim = ref_budget(con)
    if lim is None:
        return ""
    left = max(0, lim - used)
    return (f" KAYNAK BÜTÇESİ: {used}/{lim} kaynak kayıtlı, kalan {left}. Sınır dolunca yeni kaynak eklenemez; önce "
            "mevcut kaynaklardan not çıkar, yeni kaynağı yalnızca gerçekten gerekliyse ve en güçlü adaysa ekle.")


def missing_settings(con: sqlite3.Connection, literature: bool = False) -> list[str]:
    """Kullanıcının seçmesi gereken ayarlar. literature=True: literatür taraması için kapsam ve kaynak sınırı da
    gerekir."""
    from . import litscope
    # dil (varsayılan İngilizce), atıf stili (IEEE) ve makale tipi (araştırma) seçilmese de planlama başlar
    out = []
    if literature and litscope.get(con) is None:
        out.append("literatür kapsamı: tarih aralığı ve erişim türü (makale literature)")
    if literature and user_max_refs(con) is None:
        out.append("en fazla kaynak sayısı (makale literature --max-refs N)")
    return out


def profile(con: sqlite3.Connection) -> dict | None:
    key = style_key(con)
    if not key:
        return None
    if key in STYLES:
        return {"key": key, **STYLES[key]}
    # Özel CSL dosyası (dergiye özel stil): aile bilgisi meta'dan
    fam = get_meta(con, "citation_family", "numeric")
    return {"key": key, "name": f"Özel ({key})", "csl": key, "family": fam,
            "paren": "(Kaya, 2022)" if fam != "numeric" else "[3]",
            "narr": "Kaya (2022)" if fam != "numeric" else "Kaya vd. [3]",
            "quotes": "Dergi kurallarına uy.", "max_refs": None, "planning": "Dergiye özel stil."}


def rules_for(role: str, con: sqlite3.Connection) -> str:
    """Rol talimatına eklenecek dil + stil kuralları (kısa: ~100-150 token)."""
    from . import litscope
    p, L = profile(con), lang(con)
    missing = missing_settings(con, literature=role in ("planner", "researcher"))
    if missing and role == "planner":
        return (f"EKSİK AYAR: {', '.join(missing)}. Plana BAŞLAMA; kullanıcıdan bu ayarları seçmesini iste "
                "(dil varsayılanı İngilizce, stil varsayılanı IEEE; diğer stiller: APA, Nature, Vancouver, AMA, Chicago, "
                "Harvard, MLA; "
                "literatür için başlangıç-bitiş yılı ve erişim türü; makalenin en fazla kaynak sayısı).")
    from . import articletype
    lit = litscope.rules(litscope.get(con)) if role in ("planner", "researcher") else ""
    lit = articletype.rules_for(role, con) + lit
    lang_rule = (f"MAKALE DİLİ: {L['name']}. Makale metnini, bölüm başlıklarını, kartları ve sözlük terimlerini "
                 f"bu dilde yaz (bu talimatların dili Türkçe olsa bile).")
    if role == "submission":  # kapak mektubunda atıf yok: yalnızca dil kuralı
        return (f"MAKALE DİLİ: {L['name']}. Kapak mektubunu bu dilde yaz (bu talimatların dili Türkçe olsa bile)."
                + articletype.rules_for(role, con))
    if p is None:
        return lang_rule + " ATIF STİLİ HENÜZ SEÇİLMEDİ: etiketleri [N-xxxx] ve @N-xxxx olarak kullan." + lit
    ex = lambda s: s.replace(" vd.", " " + L["etal"])  # noqa: E731  örnekler makale dilinde
    base = (f"{lang_rule} ATIF STİLİ: {p['name']} ({p['family']}). Parantez içi: [N-0001] → {ex(p['paren'])}. "
            f"Cümle içi: @N-0001 → {ex(p['narr'])}. Yazar adını ve yılı ASLA elle yazma; daima etiket kullan.")
    lim = max_refs(con)
    if role == "planner":
        cap = (f" KAYNAK SINIRI: makale en fazla {lim} kaynak içerir (kullanıcı seçimi). Bu bütçeyi bölümlere dağıt "
               "(her bölümün amacında yaklaşık kaynak sayısını belirt; toplam sınırı aşmasın) ve araştırma görevlerini "
               "buna göre aç." + budget_rule(con)) if lim else ""
        return f"{base} Planlama notu: {p['planning']}{cap}{lit}"
    if role == "researcher":
        return base + budget_rule(con) + lit
    if role == "writer":
        extra = (" Numaralı stilde cümleyi yazar adı üzerine kurma; bulguyu öne çıkar."
                 if p["family"] == "numeric" else
                 " Çalışmaları karşılaştırırken cümle içi atıf (@N-xxxx) kullanabilirsin.")
        cap = f" Makalenin tamamında en fazla {lim} farklı kaynağa atıf yapılır." if lim else ""
        return f"{base} Alıntı: {p['quotes']}{extra}{cap}{lit}"
    if role == "copyeditor":
        return (f"{base} {L['name']} dilinin yazım ve akademik üslup kurallarını uygula. [N-xxxx] ve @N-xxxx "
                "etiketlerine dokunma." + lit)
    return base + lit


# ───────────── Yazar adları ve anahtarlar ─────────────

def families(authors: str) -> list[str]:
    out = []
    for a in (authors or "").split(";"):
        a = a.strip()
        if a:
            out.append(a.split(",")[0].strip())
    return out


def _ascii(s: str) -> str:
    s = s.replace("ı", "i").replace("İ", "I")
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def bib_keys(sources: list[sqlite3.Row]) -> dict[str, str]:
    """Kaynak id → BibTeX anahtarı (kaya2022, kaya2022a ...). Kaynak sırasına göre deterministik."""
    keys: dict[str, str] = {}
    used: set[str] = set()
    for s in sorted(sources, key=lambda r: r["id"]):
        fam = (families(s["authors"]) or [s["title"].split()[0] if s["title"] else "anon"])[0]
        base = re.sub(r"[^a-z0-9]", "", _ascii(fam).lower()) or "anon"
        base += str(s["year"] or "nd")
        key, i = base, 0
        while key in used:
            key = base + "abcdefghijklmnopqrstuvwxyz"[i]
            i += 1
        used.add(key)
        keys[s["id"]] = key
    return keys


def _names(fams: list[str], L: dict) -> str:
    if not fams:
        return "Anon."
    if len(fams) == 1:
        return fams[0]
    if len(fams) == 2:
        return f"{fams[0]} {L['and']} {fams[1]}"
    return f"{fams[0]} {L['etal']}"


# ───────────── Önizleme (hakemlerin okuduğu Markdown) ─────────────

def render_preview(con: sqlite3.Connection, text: str, order: dict[str, int], warnings: list[str]) -> str:
    """Etiketleri seçili stile benzer biçimde metne çevirir (son biçimi Pandoc verir).
    order: numaralı stillerde kaynak → numara (ilk geçiş sırası; yerinde güncellenir)."""
    p, L = profile(con), lang(con)
    fam = p["family"] if p else "numeric"
    note_src = {r["id"]: r["source_id"] for r in con.execute("SELECT id, source_id FROM notes")}
    src = {r["id"]: r for r in con.execute("SELECT * FROM sources")}

    def number(sid: str) -> int:
        if sid not in order:
            order[sid] = len(order) + 1
        return order[sid]

    def sources_of(ids: list[str]) -> list[str]:
        out = []
        for nid in ids:
            sid = note_src.get(nid)
            if sid is None:
                warnings.append(f"Bilinmeyen not: {nid}")
            elif sid not in out:
                out.append(sid)
        return out

    def paren(m: re.Match) -> str:
        sids = sources_of(NOTE_ID_RE.findall(m.group(1)))
        if not sids:
            return "[?]"
        if fam == "numeric":
            return "[" + ", ".join(str(n) for n in sorted(number(s) for s in sids)) + "]"
        for s in sids:
            number(s)
        if fam == "author-page":
            return "(" + "; ".join(_names(families(src[s]["authors"]), L) for s in sids) + ")"
        return "(" + "; ".join(f"{_names(families(src[s]['authors']), L)}, {src[s]['year'] or L['nd']}"
                               for s in sids) + ")"

    def narr(m: re.Match) -> str:
        sids = sources_of([m.group(1)])
        if not sids:
            return "[?]"
        s = sids[0]
        n = number(s)
        name = _names(families(src[s]["authors"]), L)
        if fam == "numeric":
            return f"{name} [{n}]"
        if fam == "author-page":
            return name
        return f"{name} ({src[s]['year'] or L['nd']})"

    return _drop_data_tags(NARR_RE.sub(narr, CITE_RE.sub(paren, text)))


def _drop_data_tags(text: str) -> str:
    """[D:...] etiketleri kaynakçaya girmez; çıktıdan önceki boşlukla birlikte silinir."""
    from .checks import DATA_RE
    return re.sub(r"[ \t]*" + DATA_RE.pattern, "", text)


# ───────────── Pandoc ─────────────

def _bib_escape(s: str) -> str:
    return re.sub(r"([&%$#_])", r"\\\1", s or "")


def bibtex(sources: list[sqlite3.Row], keys: dict[str, str]) -> str:
    out = []
    for s in sources:
        authors = " and ".join(a.strip() for a in (s["authors"] or "").split(";") if a.strip())
        kind = "article" if s["venue"] else "misc"
        fields = [f"  title = {{{{{_bib_escape(s['title'])}}}}}"]  # çift süslü: büyük harfler korunur
        if authors:
            fields.append(f"  author = {{{_bib_escape(authors)}}}")
        if s["year"]:
            fields.append(f"  year = {{{s['year']}}}")
        if s["venue"]:
            fields.append(f"  journal = {{{_bib_escape(s['venue'])}}}")
        if s["doi"]:
            fields.append(f"  doi = {{{s['doi']}}}")
        out.append(f"@{kind}{{{keys[s['id']]},\n" + ",\n".join(fields) + "\n}")
    return "\n\n".join(out) + "\n"


def to_pandoc(con: sqlite3.Connection, text: str, keys: dict[str, str], warnings: list[str]) -> str:
    """[N-..] → [@key; @key2], @N-.. → @key. Yazar-tarih stillerinde doğrudan alıntı içeren
    cümleye sayfa yer belirteci (makale dilinde: p. / s. / S.) eklenir. Numaralı stillerde cümle
    içi atıf 'Kaya vd. [@key]' olur: Pandoc bu stillerde yazar adı basmaz; ad kaynak tablosundan gelir."""
    notes = {r["id"]: r for r in con.execute("SELECT id, source_id, page FROM notes")}
    src = {r["id"]: r for r in con.execute("SELECT id, authors FROM sources")}
    p, L = profile(con), lang(con)
    numeric = p is not None and p["family"] == "numeric"

    def key_of(nid: str) -> str | None:
        n = notes.get(nid)
        if n is None:
            warnings.append(f"Bilinmeyen not: {nid}")
            return None
        return keys.get(n["source_id"])

    def paren(m: re.Match) -> str:
        ids = NOTE_ID_RE.findall(m.group(1))
        # Bu atıftan önceki cümle parçasında doğrudan alıntı var mı?
        start = max(text.rfind(". ", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
        has_quote = bool(QUOTE_ANY_RE.search(text[start:m.start()]))
        parts, seen = [], set()
        for nid in ids:
            k = key_of(nid)
            if not k or k in seen:
                continue
            seen.add(k)
            pg = notes[nid]["page"]
            locate = has_quote and pg and pg > 0 and not numeric
            parts.append(f"@{k}, {L['page']} {pg}" if locate else f"@{k}")
        return "[" + "; ".join(parts) + "]" if parts else "[?]"

    def narr(m: re.Match) -> str:
        k = key_of(m.group(1))
        if not k:
            return "[?]"
        if numeric:
            return f"{_names(families(src[notes[m.group(1)]['source_id']]['authors']), L)} [@{k}]"
        return f"@{k}"

    return _drop_data_tags(NARR_RE.sub(narr, CITE_RE.sub(paren, text)))
