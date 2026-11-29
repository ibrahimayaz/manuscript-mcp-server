"""Makale tipi: planlamadan önce KULLANICIYA sorulur (seçilmezse varsayılan: araştırma makalesi).

Belirlediği şeyler: önerilen bölüm iskeleti (makale dilinde), tipik uzunluk ve kaynak sayısı,
bölüm başına gereken doğrulanmış not (kapsam eşiği; bulgu ve yöntem bölümleri muaf), planlayıcı/yazar/hakem odağı ve
bulguların nereden geleceği (literatür mü, kullanıcının verisi mi).

Uzunluk ve kaynak sayıları TİPİK aralıklardır; hedef derginin kuralı her zaman önceliklidir.
"""

from __future__ import annotations

import sqlite3

from .db import get_meta

# Bölüm: (id, İngilizce başlık, Türkçe başlık, amaç, uzunluk payı)
TYPES: dict[str, dict] = {
    "research": {
        "name": "Araştırma makalesi (Research article)", "words": (4000, 8000), "refs": (30, 60), "abstract": (250, False), "min_notes": 4,
        "results": ["4"], "methods": ["3"], "data": True, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Problem, boşluk, amaç ve katkı", 0.15),
            ("2", "Related Work", "İlgili Çalışmalar", "Literatür ve araştırma boşluğu", 0.15),
            ("3", "Method", "Yöntem", "Örneklem, veri toplama, analiz", 0.20),
            ("4", "Results", "Bulgular", "Kullanıcının verisinden bulgular (yorumsuz)", 0.20),
            ("5", "Discussion", "Tartışma", "Bulguların literatürle karşılaştırılması, sınırlılıklar", 0.20),
            ("6", "Conclusion", "Sonuç", "Katkı, öneriler", 0.10),
        ],
        "planning": "IMRaD yapısı. Bulgular bölümü tamamen kullanıcının verisine dayanır; literatür Giriş, İlgili "
                    "Çalışmalar ve Tartışma'da yoğunlaşır. Bulgu klasörü (bulgular/) boşsa kullanıcıdan analiz kodunu ve "
                    "sonuçlarını oraya koymasını iste.",
        "writing": "Bulgular SADECE sabit bulgu klasöründen gelir: sayılı cümleye [D:bulgular/dosya.csv] etiketi koy ya da tabloya "
                   "(add_table, data_file) aktar; literatürden bulgu üretme. Tartışmada kendi bulgunu literatürle [N-xxxx] "
                   "karşılaştır. Yöntem bölümünü geçmiş zamanla, tekrarlanabilir ayrıntıda yaz.",
        "review": "Yöntemin geçerliliği ve tekrarlanabilirliği, bulguların veriden çıkıp çıkmadığı, iddia-kanıt uyumu, "
                  "tartışmanın literatürle ilişkisi, sınırlılıkların dürüstlüğü.",
    },
    "review": {
        "name": "Derleme / Survey (Review article)", "words": (8000, 15000), "refs": (80, 200), "abstract": (300, False), "min_notes": 8,
        "methods": ["2"], "data": False, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Alanın önemi, derlemenin kapsamı ve katkısı", 0.10),
            ("2", "Review Methodology", "Derleme Yöntemi", "Kapsam, tarama stratejisi, seçim ölçütleri", 0.08),
            ("3", "Background and Key Concepts", "Kavramsal Çerçeve", "Temel kavramlar ve tanımlar", 0.12),
            ("4", "Thematic Review", "Tematik İnceleme", "Sınıflandırma (taksonomi) ve temaların sentezi", 0.40),
            ("5", "Comparison and Open Problems", "Karşılaştırma ve Açık Sorunlar", "Yaklaşımların karşılaştırması", 0.15),
            ("6", "Future Directions", "Gelecek Araştırma Yönleri", "Araştırma gündemi", 0.10),
            ("7", "Conclusion", "Sonuç", "Ana çıkarımlar", 0.05),
        ],
        "planning": "Tematik İnceleme'yi bir sınıflandırmaya (taksonomi) göre alt bölümlere ayır (4.1, 4.2 ...). Kaynak "
                    "ihtiyacı yüksek: kapsam eşiği bölüm başına 8 not. Tarama sürecini Derleme Yöntemi'nde özetle.",
        "writing": "Çalışmaları tek tek özetleme; temalar altında karşılaştırarak SENTEZLE (benzerlik, çelişki, boşluk). "
                   "Karşılaştırma tabloları kullan (add_table, note_ids). Her iddia birden çok kaynağa dayansın.",
        "review": "Kapsamın genişliği ve güncelliği, sınıflandırmanın tutarlılığı, sentezin özet ötesine geçip geçmediği, "
                  "eksik önemli çalışmalar, açık sorunlar ve gelecek yönlerinin özgünlüğü.",
    },
    "systematic": {
        "name": "Sistematik derleme (Systematic review, PRISMA)", "words": (6000, 10000), "refs": (40, 150),
        "abstract": (300, True), "min_notes": 6, "methods": ["2"], "data": False, "screening": True,
        "sections": [
            ("1", "Introduction", "Giriş", "Gerekçe ve araştırma soruları", 0.12),
            ("2", "Methods", "Yöntem", "Uygunluk ölçütleri, kaynaklar, tarama, seçim, veri çıkarma, yanlılık riski", 0.25),
            ("3", "Results", "Bulgular", "Seçim akışı, çalışma özellikleri, sentez", 0.33),
            ("4", "Discussion", "Tartışma", "Kanıtın yorumu", 0.18),
            ("5", "Limitations", "Sınırlılıklar", "Derleme sürecinin sınırlılıkları", 0.05),
            ("6", "Conclusion", "Sonuç", "Uygulama ve araştırma için çıkarımlar", 0.07),
        ],
        "planning": "PRISMA 2020 yapısı. Tarama kaydı (makale prisma) Yöntem ve Bulgular'ın temelidir: tüm taramalar "
                    "sistem üzerinden yapılmalı. Araştırma soruları Giriş'te açıkça yazılmalı.",
        "writing": "Tarama sayılarını (bulunan, elenen, dahil edilen) tarama kaydından al ve cümleye [D:tarama] etiketi koy. "
                   "Dahil edilen çalışmaların özelliklerini tabloyla ver. Sentezde her bulguyu kaynağına [N-xxxx] bağla.",
        "review": "PRISMA uyumu, tarama stratejisinin tekrarlanabilirliği, uygunluk ölçütlerinin açıklığı, seçim akışının "
                  "tutarlılığı, yanlılık riski değerlendirmesi, sentezin kanıtla uyumu.",
    },
    "meta": {
        "name": "Meta-analiz (Meta-analysis)", "words": (5000, 9000), "refs": (40, 120), "abstract": (300, True), "min_notes": 6,
        "results": ["3"], "methods": ["2"], "data": True, "screening": True,
        "sections": [
            ("1", "Introduction", "Giriş", "Gerekçe ve hipotezler", 0.12),
            ("2", "Methods", "Yöntem", "Tarama, seçim, etki büyüklüğü hesaplama, istatistiksel model", 0.25),
            ("3", "Results", "Bulgular", "Seçim akışı, birleşik etki, heterojenlik, yayın yanlılığı", 0.33),
            ("4", "Discussion", "Tartışma", "Bulguların yorumu ve sınırlılıklar", 0.22),
            ("5", "Conclusion", "Sonuç", "Çıkarımlar", 0.08),
        ],
        "planning": "PRISMA + istatistiksel analiz. Etki büyüklükleri kullanıcının bulgu klasöründen (bulgular/) gelir; "
                    "tarama sayıları tarama kaydından.",
        "writing": "Etki büyüklüğü, güven aralığı, heterojenlik (I²) gibi değerleri SADECE veri dosyasından al ve [D:dosya] "
                   "etiketi koy; tarama sayıları için [D:tarama]. Orman grafiğini kullanıcı şekil olarak ekler.",
        "review": "Dahil etme ölçütleri, etki büyüklüğü hesaplamasının doğruluğu, model seçimi (sabit/rastgele), "
                  "heterojenlik ve yayın yanlılığı analizi, duyarlılık analizi.",
    },
    "short": {
        "name": "Kısa bildiri / Mektup (Short communication)", "words": (1500, 3000), "refs": (10, 20), "abstract": (150, False), "min_notes": 3,
        "results": ["3"], "methods": ["2"], "data": True, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Problem ve amaç (kısa)", 0.25),
            ("2", "Methods", "Yöntem", "Özlü yöntem", 0.20),
            ("3", "Results", "Bulgular", "Ana bulgu", 0.25),
            ("4", "Discussion", "Tartışma", "Önem ve sınırlılık", 0.30),
        ],
        "planning": "Tek ve net bir bulgu etrafında kurgula; az sayıda bölüm ve kaynak.",
        "writing": "Kısa ve yoğun yaz; tek ana mesaj. Bulgular kullanıcının verisinden ([D:dosya]).",
        "review": "Bulgunun önemi ve hızlı yayına değerliği, yöntemin yeterliliği, iddianın kapsamı.",
    },
    "case": {
        "name": "Vaka çalışması (Case study)", "words": (2000, 5000), "refs": (15, 40), "abstract": (200, False), "min_notes": 3,
        "results": ["2"], "data": True, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Vakanın önemi", 0.15),
            ("2", "Case Description", "Vaka Sunumu", "Bağlam ve olaylar (kullanıcının verisi)", 0.35),
            ("3", "Analysis and Discussion", "Analiz ve Tartışma", "Literatürle ilişkilendirme", 0.35),
            ("4", "Conclusion and Lessons", "Sonuç ve Çıkarımlar", "Genellenebilir dersler", 0.15),
        ],
        "planning": "Vaka bilgisi tamamen kullanıcıdan gelir; literatür Analiz bölümünde.",
        "writing": "Vaka ayrıntılarını SADECE kullanıcının verdiği bilgiden yaz ([D:dosya]); uydurma ayrıntı ekleme. "
                   "Analizde vakayı literatürle [N-xxxx] ilişkilendir, aşırı genelleme yapma.",
        "review": "Vakanın özgünlüğü ve öğreticiliği, betimlemenin yeterliliği, literatürle bağ, genelleme sınırları.",
    },
    "conceptual": {
        "name": "Kuramsal / Kavramsal makale (Conceptual paper)", "words": (6000, 10000), "refs": (50, 120),
        "abstract": (250, False), "min_notes": 6, "data": False, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Kuramsal boşluk ve katkı", 0.12),
            ("2", "Theoretical Background", "Kuramsal Arka Plan", "Mevcut kuramlar", 0.28),
            ("3", "Conceptual Model and Propositions", "Kavramsal Model ve Önermeler", "Model ve önermeler", 0.30),
            ("4", "Discussion and Implications", "Tartışma ve Çıkarımlar", "Kuramsal ve uygulamalı çıkarımlar", 0.22),
            ("5", "Conclusion", "Sonuç", "Katkı ve gelecek araştırma", 0.08),
        ],
        "planning": "Önermeleri (P1, P2 ...) literatürden mantıksal olarak türet; ampirik bulgu iddia etme.",
        "writing": "Her önermenin gerekçesini kaynaklara [N-xxxx] dayandır; önermeleri test edilmiş bulgu gibi sunma.",
        "review": "Kuramsal katkının özgünlüğü, önermelerin mantıksal tutarlılığı ve literatüre dayanması, test edilebilirlik.",
    },
    "methods": {
        "name": "Yöntem / Teknik makale (Methods paper)", "words": (4000, 8000), "refs": (25, 60), "abstract": (250, False), "min_notes": 4,
        "results": ["4"], "methods": ["3"], "data": True, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Mevcut yöntemlerin sınırlılığı ve katkı", 0.15),
            ("2", "Related Methods", "İlgili Yöntemler", "Karşılaştırılan yaklaşımlar", 0.15),
            ("3", "Proposed Method", "Önerilen Yöntem", "Yöntemin ayrıntısı (denklemler)", 0.30),
            ("4", "Evaluation", "Değerlendirme", "Deney düzeni ve sonuçlar (kullanıcının verisi)", 0.25),
            ("5", "Discussion", "Tartışma", "Güçlü/zayıf yönler", 0.10),
            ("6", "Conclusion", "Sonuç", "Katkı", 0.05),
        ],
        "planning": "Yöntemi denklemlerle (add_equation) tanımla; değerlendirme sonuçları kullanıcının verisinden.",
        "writing": "Yöntemi tekrarlanabilir ayrıntıda yaz. Karşılaştırma sonuçları SADECE veri dosyasından ([D:dosya] "
                   "ya da tablo); başka yöntemlerin performansını literatürden alıyorsan [N-xxxx] ile.",
        "review": "Yöntemin yeniliği ve doğruluğu, karşılaştırmanın adilliği, değerlendirmenin yeterliliği, tekrarlanabilirlik.",
    },
    "conference": {
        "name": "Konferans bildirisi (Conference paper)", "words": (3000, 6000), "refs": (15, 35), "abstract": (200, False), "min_notes": 3,
        "results": ["4"], "methods": ["3"], "data": True, "screening": False,
        "sections": [
            ("1", "Introduction", "Giriş", "Problem ve katkı", 0.18),
            ("2", "Related Work", "İlgili Çalışmalar", "Kısa literatür", 0.15),
            ("3", "Method", "Yöntem", "Yaklaşım", 0.25),
            ("4", "Results", "Bulgular", "Kullanıcının verisinden sonuçlar", 0.25),
            ("5", "Conclusion", "Sonuç", "Katkı ve gelecek çalışma", 0.17),
        ],
        "planning": "Sayfa sınırı sıkıdır; katkıyı ilk paragrafta net söyle.",
        "writing": "Özlü yaz; bulgular kullanıcının verisinden ([D:dosya]).",
        "review": "Katkının netliği, yöntem, sonuçların yeterliliği, sunumun konferansa uygunluğu.",
    },
}


DEFAULT_TYPE = "research"  # makale tipi seçilmemişse araştırma makalesi


def type_key(con: sqlite3.Connection) -> str:
    return get_meta(con, "article_type", "") or DEFAULT_TYPE


def type_chosen(con: sqlite3.Connection) -> bool:
    return bool(get_meta(con, "article_type", ""))


def profile(con: sqlite3.Connection) -> dict | None:
    k = type_key(con)
    return {"key": k, **TYPES[k]} if k in TYPES else None


def outline_template(con: sqlite3.Connection) -> list[dict]:
    """Makale dilinde önerilen iskelet; hedef kelime = tipik uzunluğun ortası × bölüm payı."""
    p = profile(con)
    if p is None:
        raise ValueError("Makale tipi seçilmedi (makale type).")
    lang = get_meta(con, "language", "en")
    mid = sum(p["words"]) // 2
    res, met = set(p.get("results", [])), set(p.get("methods", []))
    return [{"id": sid, "title": tr if lang == "tr" else en, "goal": goal, "target_words": round(mid * share, -1),
             "kind": "results" if sid in res else "methods" if sid in met else ""}
            for sid, en, tr, goal, share in p["sections"]]


def rules_for(role: str, con: sqlite3.Connection) -> str:
    p = profile(con)
    if p is None:
        return ""
    head = f" MAKALE TİPİ: {p['name']}."
    if role == "planner":
        res = (" Bulgu bölümlerini set_outline'da \"kind\": \"results\" ile işaretle: bu bölümlerde sayılar "
               "YALNIZCA kullanıcının verisinden gelir." if p["data"] else "")
        res += (" Yöntem bölümünü \"kind\": \"methods\" ile işaretle. Bulgu ve yöntem bölümleri bölüm başına not "
                "eşiğinden muaftır; literatür sentezi olan bölümleri (ör. sistematik derlemede Bulgular) işaretleme.")
        return (f"{head} Tipik uzunluk {p['words'][0]}-{p['words'][1]} kelime, {p['refs'][0]}-{p['refs'][1]} kaynak "
                f"(hedef derginin kuralı önceliklidir). Önerilen iskelet: get_outline_template. {p['planning']}{res}")
    if role == "writer":
        res = (" BULGU BÖLÜMÜ (get_outline'da [bulgu]): bulgular YALNIZCA sabit bulgu klasöründen okunur "
               "(list_datasets'te bulgular/ ile başlayan dosyalar); her sayı cümlede [D:bulgular/...] etiketi taşır; "
               "başka veri dosyası ya da literatür notu [N-xxxx] bulgu sayısının kaynağı OLAMAZ (başkasının bulgusunu "
               "senin bulgun gibi sunmak olur). Klasörden gelen tabloları/şekilleri kullan; yeni bulgu tablosu "
               "gerekirse data_file bulgular/ içinden olmalı." if p["data"] else "")
        return f"{head} {p['writing']}{res}"
    if role in ("reviewer1", "reviewer2", "editor"):
        return f"{head} Bu tipe özgü değerlendirme ölçütleri: {p['review']}"
    if role == "researcher":
        return (f"{head} Bölüm başına hedef: en az {p['min_notes']} doğrulanmış not (bulgu ve yöntem bölümleri hariç); "
                f"toplam {p['refs'][0]}-{p['refs'][1]} kaynak.")
    return head


STRUCTURED = {"en": ["Background", "Methods", "Results", "Conclusions"],
              "tr": ["Amaç", "Yöntem", "Bulgular", "Sonuç"]}


CONNECTORS = {
    "tr": "Bu amaçla, Bu doğrultuda, Bulgular ... göstermiştir, Buna karşın, Ayrıca, Sonuç olarak, Bu bulgular ... işaret etmektedir",
    "en": "To this end, Accordingly, The results show, However, In addition, Consequently, These findings suggest",
}

GUIDE = (
    "YAPI: (1) GİRİŞ, 1-2 cümle: alanın önemi ve araştırma boşluğu (genel bilgiyle değil, boşlukla bitir). "
    "(2) GELİŞME: amaç → yöntem (örneklem/veri/analiz, tek cümle) → ana bulgular (gövdedeki sayılarla, en önemlisi önce). "
    "(3) SONUÇ, 1-2 cümle: çıkarım ve katkı; iddianın gücü gövdedekiyle aynı olsun (gövde 'işaret eder' diyorsa özet "
    "'kanıtlar' demez). GEÇİŞLER: her cümle bir öncekine mantıksal bağla bağlansın; ardışık cümleler aynı sözcükle "
    "başlamasın; tekrar yok; kısaltma ve atıf yok. YÖNTEM: önce taslak yaz, sonra bir kez geçişler, tekrar, sayı ve "
    "kelime sınırı açısından gözden geçir, ardından write_abstract ile kaydet."
)


def abstract_rules(con: sqlite3.Connection) -> dict:
    p = profile(con)
    default_words, structured = p["abstract"] if p else (250, False)
    lang = get_meta(con, "language", "en")
    user = get_meta(con, "abstract_words", "")
    kw = get_meta(con, "keywords_range", "")
    kmin, kmax = (int(x) for x in kw.split("-")) if kw else (3, 5)  # CLI'nin önerdiği varsayılanla aynı
    return {"max_words": int(user) if user else default_words, "max_words_set_by_user": bool(user),
            "keywords_min": kmin, "keywords_max": kmax, "keywords_set_by_user": bool(kw),
            "type_default_words": default_words, "structured": structured,
            "headings": STRUCTURED.get(lang, STRUCTURED["en"]) if structured else [],
            "min_sentences": 4, "max_sentence_words": 40, "keywords": f"{kmin}-{kmax}" if kmin != kmax else str(kmin),
            "guide": GUIDE, "connectors": CONNECTORS.get(lang, CONNECTORS["en"])}
