"""Literatür kapsamı: tarih aralığı ve erişim türü. Planlamadan önce KULLANICIYA sorulur.

İki ayrı erişim boyutu vardır (OpenAlex tek sorguda ikisini VEYA ile birleştiremez, biri seçilir):
  * MAKALE düzeyi (open_access.oa_status): makalenin kendisi açık mı? 'hybrid' = abonelikli dergide ÜCRET
    ÖDENİP açık yayımlanmış makale; aynı dergideki kapalı makaleler 'closed' sayılır.
  * DERGİ düzeyi (primary_location.source): makale hangi tür dergide? 'hybrid-journal' = abonelikli/hibrit
    dergi (makale kapalı olsa da), 'oa-journal' = tam açık erişimli dergi (gold + ücretsiz diamond).
'hibrit ve ücretsiz dergiler' isteği DERGİ düzeyidir: makale düzeyindeki 'hybrid' filtresi hibrit dergilerin
yalnızca ücretli-açık makalelerini getirir, dergilerin kapalı makalelerinin çoğunu dışarıda bırakır.

Tüm OpenAlex taramalarına (arama, atıf zinciri) otomatik uygulanır. Kapsam dışı bir eser
(ör. alanın kuramsal temel eseri) yalnızca gerekçeyle eklenir; gerekçe tarama raporuna yazılır.
"""

from __future__ import annotations

import datetime as _dt
import json
import sqlite3

from .db import get_meta, set_meta, tx

# OpenAlex open_access.oa_status değerleri
ACCESS: dict[str, str] = {
    "gold": "tamamen açık erişimli dergi (yazar ücreti olabilir)",
    "diamond": "okur ve yazar için ücretsiz açık erişimli dergi",
    "hybrid": "abonelikli dergide açık erişimli yayımlanmış makale",
    "bronze": "yayıncı sitesinde ücretsiz okunabilir, açık lisansı yok",
    "green": "depoda (arXiv, kurumsal arşiv vb.) açık kopyası var",
    "closed": "kapalı erişim (tam metin otomatik indirilemez; kurum erişiminizle PDF'i kendiniz ekleyebilirsiniz)",
}
# Dergi düzeyi türleri (OpenAlex primary_location.source.is_oa)
JOURNALS: dict[str, str] = {
    "hybrid-journal": "abonelikli/hibrit dergi: tüm makaleleri (kapalı olanlar dahil; kapalı makalenin tam metni "
                      "otomatik indirilemez, not özetten çıkarılır ya da PDF'i kendiniz eklersiniz)",
    "oa-journal": "tam açık erişimli dergi: gold (yazar ücretli) ve diamond (okur ve yazar için ücretsiz)",
}
PRESETS: dict[str, list[str] | None] = {
    "all": None,                                              # filtre yok
    "oa": ["gold", "diamond", "hybrid", "bronze", "green"],
    "journals": None,                                         # dergi düzeyi: bkz. PRESET_JOURNALS
}
PRESET_JOURNALS: dict[str, list[str] | None] = {"all": None, "oa": None,
                                                 "journals": ["hybrid-journal", "oa-journal"]}
PRESET_LABELS = {
    "all": "Tümü (kapalı erişim, depo, kitap, bildiri dahil)",
    "oa": "Yalnızca açık erişimli makaleler (gold, diamond, hybrid, bronze, green)",
    "journals": "Hibrit (abonelikli) ve açık/ücretsiz dergilerdeki tüm makaleler (dergi düzeyi; kapalı makaleler dahil)",
}
_OLD_JOURNALS_PRESET = ["gold", "diamond", "hybrid", "bronze"]  # eski 'journals' (makale düzeyi) kaydı


def this_year() -> int:
    return _dt.date.today().year


def get(con: sqlite3.Connection) -> dict | None:
    f, t = get_meta(con, "lit_from"), get_meta(con, "lit_to")
    if not f or not t:
        return None
    acc = json.loads(get_meta(con, "lit_access", "null"))
    jr = get_meta(con, "lit_journals", "")
    journals = json.loads(jr) if jr else None
    if not jr and acc == _OLD_JOURNALS_PRESET:
        # Eski 'journals' ön ayarı ("hibrit + ücretsiz/açık dergiler") makale düzeyinde uygulanıyordu ve hibrit
        # dergilerin kapalı makalelerini dışarıda bırakıyordu; amaç dergi düzeyidir.
        acc, journals = None, PRESET_JOURNALS["journals"]
    return {"from": int(f), "to": int(t), "access": acc, "journals": journals}


def parse_scope(text: str) -> tuple[list[str] | None, list[str] | None]:
    """'all' | 'oa' | 'journals' | virgülle makale türleri (gold,hybrid,...) ya da dergi türleri
    (hybrid-journal,oa-journal) → (makale düzeyi, dergi düzeyi). İki düzey aynı seçimde karıştırılamaz."""
    text = (text or "").strip().lower()
    if text in PRESETS:
        return PRESETS[text], PRESET_JOURNALS[text]
    items = [s.strip() for s in text.replace(";", ",").split(",") if s.strip()]
    bad = [s for s in items if s not in ACCESS and s not in JOURNALS]
    if bad or not items:
        raise ValueError(f"Bilinmeyen erişim türü: {bad or text}. Seçenekler: {', '.join(PRESETS)}; "
                         f"makale düzeyi: {', '.join(ACCESS)}; dergi düzeyi: {', '.join(JOURNALS)}")
    arts, jrs = [s for s in items if s in ACCESS], [s for s in items if s in JOURNALS]
    if arts and jrs:
        raise ValueError("Makale düzeyi (gold, hybrid, ...) ve dergi düzeyi (hybrid-journal, oa-journal) aynı "
                         "seçimde birleştirilemez. Hibrit ve ücretsiz dergiler için: journals")
    if jrs:
        return None, [j for j in JOURNALS if j in set(jrs)]
    return (None if set(arts) == set(ACCESS) else sorted(set(arts), key=list(ACCESS).index)), None


def parse_access(text: str) -> list[str] | None:
    """Geriye uyumluluk: yalnızca makale düzeyi."""
    return parse_scope(text)[0]


def set_scope(con: sqlite3.Connection, year_from: int, year_to: int, access: list[str] | None,
              journals: list[str] | None = None) -> str:
    if not (1800 <= year_from <= year_to <= this_year() + 1):
        raise ValueError(f"Geçersiz aralık: {year_from}-{year_to}")
    if access is not None:  # tek biçim: tanımlı sırada, tekrarsız; hepsi seçiliyse filtre yok
        bad = [a for a in access if a not in ACCESS]
        if bad:
            raise ValueError(f"Bilinmeyen erişim türü: {bad}")
        access = None if set(access) == set(ACCESS) else [a for a in ACCESS if a in set(access)]
    if journals is not None:
        bad = [j for j in journals if j not in JOURNALS]
        if bad:
            raise ValueError(f"Bilinmeyen dergi türü: {bad}")
        if access is not None:
            raise ValueError("Makale düzeyi ve dergi düzeyi erişim aynı anda seçilemez.")
        journals = [j for j in JOURNALS if j in set(journals)] or None
    with tx(con):
        set_meta(con, "lit_from", str(year_from))
        set_meta(con, "lit_to", str(year_to))
        set_meta(con, "lit_access", json.dumps(access))
        set_meta(con, "lit_journals", json.dumps(journals))
    return "Literatür kapsamı: " + describe(get(con))


def as_text(scope: dict) -> str:
    """Kapsamın erişim kısmı, parse_scope'un okuyabileceği biçimde (yalnızca yıl değişirken korumak için)."""
    if scope.get("journals"):
        return ",".join(scope["journals"])
    return ",".join(scope["access"]) if scope["access"] else "all"


def describe(scope: dict | None) -> str:
    if scope is None:
        return "seçilmedi"
    if scope.get("journals"):
        names = {"hybrid-journal": "hibrit/abonelikli dergiler (kapalı makaleler dahil)",
                 "oa-journal": "açık erişimli ve ücretsiz (diamond) dergiler"}
        return f"{scope['from']}–{scope['to']}; dergi türü: " + " + ".join(names[j] for j in scope["journals"])
    acc = "tüm erişim türleri" if scope["access"] is None else ", ".join(scope["access"])
    return f"{scope['from']}–{scope['to']}; erişim: {acc}"


def filters(scope: dict, year_from: int | None = None, year_to: int | None = None,
            access: list[str] | None = None, outside: bool = False) -> list[str]:
    """OpenAlex filtre parçaları. Daraltma serbest; genişletme yalnızca outside=True (gerekçeli)."""
    yf, yt = year_from or scope["from"], year_to or scope["to"]
    if not outside and (yf < scope["from"] or yt > scope["to"]):
        raise ValueError(f"İstenen {yf}–{yt} literatür kapsamının ({scope['from']}–{scope['to']}) dışında. "
                         "Gerekçeyle genişletmek için outside_range_reason ver.")
    acc = access or scope["access"]
    if access and scope["access"] is not None and not outside and set(access) - set(scope["access"]):
        raise ValueError(f"Erişim türü kapsam dışında: {sorted(set(access) - set(scope['access']))}")
    out = [f"publication_year:{yf}-{yt}"]
    if acc:
        out.append("open_access.oa_status:" + "|".join(acc))
    jr = scope.get("journals")
    if jr and not outside:
        out.append("primary_location.source.type:journal")
        if len(jr) == 1:
            out.append("primary_location.source.is_oa:" + ("false" if jr[0] == "hybrid-journal" else "true"))
    return out


def in_scope(scope: dict, year: int | None, oa_status: str | None, source_type: str | None = None,
             source_is_oa: bool | None = None) -> str:
    """Kapsamdaysa boş, değilse nedenini döndürür."""
    if year is None or not (scope["from"] <= year <= scope["to"]):
        return f"yıl {year or '?'} ({scope['from']}–{scope['to']} dışında)"
    if scope["access"] is not None and (oa_status or "closed") not in scope["access"]:
        return f"erişim {oa_status or 'closed'} (izinli: {', '.join(scope['access'])})"
    jr = scope.get("journals")
    if jr:
        if source_type != "journal":
            return f"dergi makalesi değil ({source_type or 'kaynak türü bilinmiyor'})"
        kind = "oa-journal" if source_is_oa else "hybrid-journal"
        if kind not in jr:
            return f"dergi türü {kind} (izinli: {', '.join(jr)})"
    return ""


def rules(scope: dict | None) -> str:
    if scope is None:
        return ""
    return (f" LİTERATÜR KAPSAMI: {describe(scope)}. Taramalar bu kapsamla filtrelenir; kapsam dışı bir eseri "
            "(ör. kuramsal temel eser) yalnızca güçlü gerekçeyle ve outside_range_reason vererek ekle.")
