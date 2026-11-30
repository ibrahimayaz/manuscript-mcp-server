"""Komut satırı: python -m makale <komut>"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import tools
from .db import connect, db_path, get_meta, set_meta, tx
from .roles import ROLES


def _write_role_configs(db: Path) -> list[Path]:
    """Her rol için Claude Code MCP config'i: claude --mcp-config roles/<rol>.json --strict-mcp-config"""
    out_dir = Path("roles")
    out_dir.mkdir(exist_ok=True)
    paths = []
    for role in ROLES:
        cfg = {"mcpServers": {"makale": {
            "command": sys.executable,
            "args": ["-m", "makale", "serve", "--role", role],
            "env": {"MAKALE_DB": str(db), "PYTHONIOENCODING": "utf-8"},
        }}}
        p = out_dir / f"{role}.json"
        p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        paths.append(p)
    # Proje kökünde açılan normal Claude Code oturumu admin rolüyle bağlansın
    Path(".mcp.json").write_text(
        json.dumps({"mcpServers": {"makale": json.loads((out_dir / "admin.json").read_text("utf-8"))
                                   ["mcpServers"]["makale"]}}, indent=2, ensure_ascii=False),
        encoding="utf-8")
    return paths


# ───────────── Başvuru seçimleri (export öncesi kullanıcıya sorulur) ─────────────

def _ask_submission(con, a, always_ask: bool) -> tuple[str, str, bool]:
    """Hedef dergi, yayıncı şablonu ve anonimlik. Export'ta her seferinde sorulur (önceki seçim varsayılan);
    terminal yoksa bayraklarla verilmelidir."""
    from . import submission
    from .db import get_meta
    prev_j = get_meta(con, "submit_journal") or get_meta(con, "journal")
    prev_p = get_meta(con, "submit_publisher")
    prev_a = get_meta(con, "submit_anonymous")
    journal = a.journal or (_ask_text("Hedef dergi adı?", prev_j) if always_ask or not prev_j else prev_j)
    publisher = a.publisher
    if publisher is None:
        default = submission.guess_publisher(journal or "") or prev_p or "free-format"
        publisher = _ask("Yayıncı şablonu?", [(k, v["name"]) for k, v in submission.PUBLISHERS.items()], default) \
            if always_ask or not prev_p else prev_p
    anonymous = a.anonymous
    if anonymous is None:
        if always_ask or prev_a == "":
            ans = _ask("Anonim yazar mı? (çift kör hakemlik: makalede yazar bilgisi olmaz, başlık sayfası ayrı)",
                       [("1", "Evet, anonim"), ("0", "Hayır, yazar adlarıyla")], prev_a or "1")
        else:
            ans = prev_a
        anonymous = None if ans is None else ans == "1"
    missing = [n for n, v in (("--journal", journal), ("--publisher", publisher),
                              ("--anonymous / --named", anonymous)) if v is None]
    if missing:
        raise SystemExit("Başvuru seçimleri kullanıcıya ait ve sorulamadı (terminal yok): "
                         + ", ".join(missing) + " verin.")
    if publisher not in submission.PUBLISHERS:
        raise SystemExit(f"Bilinmeyen yayıncı: {publisher}. Seçenekler: {', '.join(submission.PUBLISHERS)}")
    return journal, publisher, anonymous


# ───────────── Dil ve atıf stili seçimi (planlamadan önce kullanıcıya sorulur) ─────────────

def _ask(title: str, options: list[tuple[str, str]], default: str | None) -> str | None:
    """Etkileşimli menü; terminal değilse None döner (ayar seçilmemiş kalır)."""
    if not sys.stdin.isatty():
        return None
    print(f"\n{title}")
    for i, (key, label) in enumerate(options, 1):
        print(f"  {i}) {label}" + ("  [varsayılan]" if key == default else ""))
    while True:
        try:
            ans = input("Seçiminiz (numara" + (", Enter = varsayılan" if default else "") + "): ").strip()
        except EOFError:  # girdi kapalı (ör. betik içinden çağrı): seçim yapılmamış say
            print("\n(seçim yapılmadı)")
            return None
        if not ans and default:
            return default
        if ans.isdigit() and 1 <= int(ans) <= len(options):
            return options[int(ans) - 1][0]
        print("Geçersiz seçim.")


def _lang_options():
    from .citation import LANGS
    return [(k, v["name"]) for k, v in LANGS.items()]


def _style_options():
    from .citation import STYLES
    fam = {"author-date": "yazar-tarih", "numeric": "numaralı", "author-page": "yazar-sayfa"}
    return [(k, f"{v['name']:<22} {fam[v['family']]:<12} örn. {v['paren']}") for k, v in STYLES.items()]


def _set_language(con, key: str) -> str:
    from .citation import LANGS
    if key not in LANGS:
        raise SystemExit(f"Bilinmeyen dil: {key}. Seçenekler: {', '.join(LANGS)}")
    written = con.execute("SELECT COUNT(*) AS n FROM sections WHERE trim(text)!=''").fetchone()["n"]
    with tx(con):
        set_meta(con, "language", key)
    msg = f"Makale dili: {LANGS[key]['name']}"
    if written:
        msg += (f"\n  UYARI: {written} bölüm zaten yazılmış; dil değişikliği metni çevirmez. "
                "Bölümleri yeniden yazdırmanız gerekir.")
    return msg


def _set_style(con, key: str, family: str | None = None) -> str:
    from .citation import STYLES
    if key not in STYLES and not key.endswith(".csl"):
        raise SystemExit(f"Bilinmeyen stil: {key}. Seçenekler: {', '.join(STYLES)} ya da bir .csl dosyası")
    if key.endswith(".csl"):
        path = Path(key).resolve()
        if not path.is_file():
            raise SystemExit(f"CSL dosyası yok: {path}")
        key = str(path)
        if family not in ("numeric", "author-date", "author-page"):
            raise SystemExit("Özel CSL için --family numeric | author-date | author-page verin.")
    with tx(con):
        set_meta(con, "citation_style", key)
        if family:
            set_meta(con, "citation_family", family)
    name = STYLES[key]["name"] if key in STYLES else key
    return (f"Atıf stili: {name}. Metindeki [N-xxxx]/@N-xxxx etiketleri stilden bağımsızdır; "
            "değişiklik sadece çıktıyı ve yeni oturumların yazım kurallarını etkiler.")


def _parse_years(text: str) -> tuple[int, int]:
    try:
        a, b = (int(x) for x in text.replace("–", "-").split("-"))
    except ValueError:
        raise SystemExit(f"Yıl aralığı 'BAŞLANGIÇ-BİTİŞ' olmalı, ör. 2015-2025 (verilen: {text})")
    return a, b


def _ask_text(prompt: str, default: str | None) -> str | None:
    """Serbest metin sorusu; terminal yoksa ya da yanıt ve varsayılan boşsa None (seçilmemiş)."""
    if not sys.stdin.isatty():
        return None
    try:
        ans = input(prompt + (f" [{default}]" if default else "") + ": ").strip()
    except EOFError:
        print("\n(seçim yapılmadı)")
        return None
    return ans or default or None


def _choose_literature(con, years: str | None, access: str | None) -> str | None:
    """Literatür tarih aralığı ve erişim türü: verilmeyen sorulur (terminal yoksa seçilmemiş kalır)."""
    from . import litscope
    cur = litscope.get(con)
    if years is None:
        y = litscope.this_year()
        print("\nLiteratür taraması hangi yılları kapsasın?")
        f = _ask_text("  Başlangıç yılı", str(cur["from"] if cur else y - 10))
        t = _ask_text("  Bitiş yılı", str(cur["to"] if cur else y)) if f else None
        if not f or not t:
            return None
        years = f"{f}-{t}"
    if access is None:
        opts = [(k, litscope.PRESET_LABELS[k]) for k in litscope.PRESETS] + [("custom", "Özel seçim")]
        access = _ask("Hangi erişim türlerinden kaynak aransın?", opts, "all")
        if access is None:
            return None
        if access == "custom":
            print("  Makale düzeyi: " + "; ".join(f"{k} = {v}" for k, v in litscope.ACCESS.items()))
            print("  Dergi düzeyi (makale düzeyiyle karıştırılamaz): "
                  + "; ".join(f"{k} = {v}" for k, v in litscope.JOURNALS.items()))
            access = _ask_text("  Virgülle seçin", "hybrid-journal,oa-journal")
            if access is None:
                return None
    try:
        return litscope.set_scope(con, *_parse_years(years), *litscope.parse_scope(access))
    except ValueError as e:
        raise SystemExit(str(e))


def _set_max_refs(con, n: int) -> str:
    from . import citation
    if not 1 <= n <= 1000:
        raise SystemExit("En fazla kaynak sayısı 1-1000 arasında olmalı.")
    with tx(con):
        set_meta(con, "max_refs", str(n))
    used, lim = citation.ref_budget(con)
    msg = f"En fazla kaynak sayısı: {n}" + (f" (atıf stilinin sınırı nedeniyle geçerli sınır {lim})" if lim != n else "")
    if used > lim:
        msg += (f". UYARI: şu an {used} kaynak kayıtlı; yeni kaynak eklenmez ve makalede en fazla {lim} kaynağa "
                "atıf yapılmalı")
    return msg


def _choose_max_refs(con, n: int | None) -> str | None:
    """Planlamadan önce: makalenin en fazla kaç kaynak içereceği (kaynaklar bu sınıra göre eklenir)."""
    from . import articletype, citation
    if n is None:
        if citation.user_max_refs(con) is not None or not sys.stdin.isatty():
            return None
        p = articletype.profile(con)
        lo, hi = p["refs"] if p else (30, 60)
        ans = _ask_text(f"Makale en fazla kaç kaynak içersin? ({p['name'] if p else 'makale'} için tipik "
                        f"{lo}-{hi}; hedef derginin kuralı)", str(hi))
        if ans is None:
            return None
        try:
            n = int(ans)
        except ValueError:
            raise SystemExit(f"Sayı bekleniyordu: {ans}")
    return _set_max_refs(con, n)


def _type_options():
    from .articletype import TYPES
    return [(k, f"{v['name']:<46} ~{v['words'][0]}-{v['words'][1]} kelime, {v['refs'][0]}-{v['refs'][1]} kaynak")
            for k, v in TYPES.items()]


def _set_type(con, key: str) -> str:
    from .articletype import TYPES
    if key not in TYPES:
        raise SystemExit(f"Bilinmeyen makale tipi: {key}. Seçenekler: {', '.join(TYPES)}")
    with tx(con):
        set_meta(con, "article_type", key)
    t = TYPES[key]
    return (f"Makale tipi: {t['name']} (tipik {t['words'][0]}-{t['words'][1]} kelime, {t['refs'][0]}-{t['refs'][1]} "
            f"kaynak; bölüm başına {t['min_notes']} doğrulanmış not). İskelet: makale outline-template")


def _set_abstract_words(con, n: int) -> str:
    if not 50 <= n <= 1000:
        raise SystemExit("Özet kelime sınırı 50-1000 arasında olmalı.")
    with tx(con):
        set_meta(con, "abstract_words", str(n))
    return f"Özet kelime sınırı: {n}"


def _set_keywords(con, text: str) -> str:
    t = str(text).replace("–", "-").replace(" ", "")
    try:
        lo, hi = (int(x) for x in t.split("-")) if "-" in t else (int(t), int(t))
    except ValueError:
        raise SystemExit(f"Anahtar kelime sayısı '3-5' ya da '5' biçiminde olmalı (verilen: {text})")
    if not (1 <= lo <= hi <= 15):
        raise SystemExit("Anahtar kelime sayısı 1-15 arasında ve en az ≤ en çok olmalı.")
    with tx(con):
        set_meta(con, "keywords_range", f"{lo}-{hi}")
    return f"Anahtar kelime sayısı: {lo}-{hi}" if lo != hi else f"Anahtar kelime sayısı: {lo}"


def _choose_keywords(con, text: str | None) -> str | None:
    if text is None:
        if get_meta(con, "keywords_range"):
            return None
        text = _ask_text("Kaç anahtar kelime olsun? (aralık 3-5 ya da tek sayı 5; hedef derginin kuralı)", "3-5")
        if text is None:
            return None
    return _set_keywords(con, text)


def _choose_abstract_words(con, n: int | None) -> str | None:
    from . import articletype
    if n is None:
        if get_meta(con, "abstract_words"):
            return None
        default = articletype.abstract_rules(con)["type_default_words"]
        ans = _ask_text("Özet en fazla kaç kelime olsun? (hedef derginin kuralı)", str(default))
        if ans is None:
            return None
        try:
            n = int(ans)
        except ValueError:
            raise SystemExit(f"Sayı bekleniyordu: {ans}")
    return _set_abstract_words(con, n)


def _choose_settings(con, language: str | None, style: str | None, lit_years: str | None = None,
                     lit_access: str | None = None, article_type: str | None = None,
                     abstract_words: int | None = None, keywords: str | None = None,
                     max_refs: int | None = None) -> list[str]:
    from . import litscope
    from .citation import DEFAULT_LANG, DEFAULT_STYLE, lang_chosen, missing_settings, style_chosen
    msgs = []
    # Seçilmemişse sorulur (Enter = varsayılan); terminal yoksa varsayılan kaydedilir: İngilizce + IEEE + araştırma
    lang = language or (None if lang_chosen(con) else
                        _ask("Makale dili?", _lang_options(), DEFAULT_LANG) or DEFAULT_LANG)
    if lang:
        msgs.append(_set_language(con, lang))
    st = style or (None if style_chosen(con) else
                   _ask("Atıf stili? (planlama buna göre yapılır)", _style_options(), DEFAULT_STYLE) or DEFAULT_STYLE)
    if st:
        msgs.append(_set_style(con, st))
    from .articletype import DEFAULT_TYPE, type_chosen
    at = article_type or (None if type_chosen(con) else
                          _ask("Makale tipi? (iskelet, uzunluk ve kaynak hedefi buna göre)", _type_options(),
                               DEFAULT_TYPE) or DEFAULT_TYPE)
    if at:
        msgs.append(_set_type(con, at))
    m = _choose_abstract_words(con, abstract_words)
    if m:
        msgs.append(m)
    m = _choose_keywords(con, keywords)
    if m:
        msgs.append(m)
    if lit_years or lit_access or litscope.get(con) is None:
        m = _choose_literature(con, lit_years, lit_access)
        if m:
            msgs.append(m)
    m = _choose_max_refs(con, max_refs)
    if m:
        msgs.append(m)
    miss = missing_settings(con, literature=True)
    if miss:
        msgs.append("SEÇİLMEDİ: " + ", ".join(miss) + " — literatür taraması bu seçimden sonra başlar.")
    return msgs


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="makale")
    ap.add_argument("--db", help="Veritabanı yolu (varsayılan: $MAKALE_DB veya data/makale.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="Veritabanını ve rol config'lerini oluştur")
    p.add_argument("--title", required=True)
    p.add_argument("--brief", default="")
    p.add_argument("--journal", default="")
    p.add_argument("--language", help="Makale dili: en (varsayılan), tr, de, fr, es; verilmezse sorulur "
                                      "(Enter ya da terminal yoksa: en)")
    p.add_argument("--style", help="Atıf stili: ieee (varsayılan), apa, nature, vancouver, ama, chicago, harvard, mla; "
                                   "verilmezse sorulur (Enter ya da terminal yoksa: ieee)")
    p.add_argument("--type", help="Makale tipi: research, review, systematic, meta, short, case, conceptual, "
                                  "methods, conference; verilmezse sorulur (Enter ya da terminal yoksa: research)")
    p.add_argument("--abstract-words", type=int, help="Özet kelime sınırı; verilmezse sorulur (tipin varsayılanı önerilir)")
    p.add_argument("--keywords", help="Anahtar kelime sayısı: aralık (3-5) ya da tek sayı (5); verilmezse sorulur")
    p.add_argument("--years", help="Literatür tarih aralığı, ör. 2015-2025; verilmezse sorulur")
    p.add_argument("--access", help="Erişim: all | oa | journals (hibrit/abonelikli + açık/ücretsiz dergilerin tüm "
                                    "makaleleri) | hybrid-journal | oa-journal | "
                                    "virgülle: gold,diamond,hybrid,bronze,green,closed; verilmezse sorulur")
    p.add_argument("--max-refs", type=int, help="Makalenin en fazla kaynak sayısı; verilmezse sorulur "
                                                "(kaynaklar bu sınıra göre eklenir)")

    p = sub.add_parser("type", help="Makale tipini göster/seç")
    p.add_argument("key", nargs="?")

    p = sub.add_parser("outline-template", help="Makale tipine göre önerilen bölüm iskeletini göster/uygula")
    p.add_argument("--apply", action="store_true", help="Ana hat boşsa iskeleti ana hat olarak kaydet")

    p = sub.add_parser("literature", help="Literatür kapsamını (tarih aralığı, erişim türü) göster/seç")
    p.add_argument("--years", help="ör. 2015-2025")
    p.add_argument("--access", help="all | oa | journals | hybrid-journal,oa-journal | gold,diamond,hybrid,...")
    p.add_argument("--max-refs", type=int, help="Makalenin en fazla kaynak sayısı (planlama ve tarama buna göre)")

    p = sub.add_parser("language", help="Makale dilini göster/seç")
    p.add_argument("key", nargs="?")

    p = sub.add_parser("style", help="Atıf stilini göster/seç (veya dergiye özel .csl dosyası)")
    p.add_argument("key", nargs="?")
    p.add_argument("--family", choices=["numeric", "author-date", "author-page"], help="özel CSL için")

    def _submission_args(p):
        p.add_argument("--journal", help="Hedef dergi adı (verilmezse sorulur)")
        p.add_argument("--publisher", help="Yayıncı şablonu: free-format, elsevier, springer, nature, "
                                           "scientific-reports, mdpi, sage (verilmezse sorulur)")
        g = p.add_mutually_exclusive_group()
        g.add_argument("--anonymous", dest="anonymous", action="store_const", const=True,
                       help="Anonim (çift kör): makalede yazar bilgisi yok, başlık sayfası ayrı")
        g.add_argument("--named", dest="anonymous", action="store_const", const=False,
                       help="Yazar adlarıyla")

    p = sub.add_parser("export", help="Başvuru paketi: yayıncı şablonuyla makale + başlık sayfası + kapak mektubu "
                                      "(export/<yayıncı>/)")
    p.add_argument("formats", nargs="*", default=["docx", "latex", "pdf"],
                   help="docx latex pdf (varsayılan: hepsi)")
    p.add_argument("--out", default="export")
    _submission_args(p)

    p = sub.add_parser("response", help="Hakeme cevap: karar mektubunu yükle (start), durumu gör, "
                                        "revizyon paketini üret (export)")
    p.add_argument("action", nargs="?", default="status", choices=["start", "status", "export"])
    p.add_argument("letter", nargs="?", help="start: karar mektubu (.docx / .pdf / .txt)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--highlight", dest="highlight", action="store_const", const=True, default=None,
                   help="Değişiklikleri vurgulanmış manuscript de üret")
    g.add_argument("--no-highlight", dest="highlight", action="store_const", const=False)
    p.add_argument("--restart", action="store_true", help="Açık turu yeni mektupla baştan başlat")
    p.add_argument("--force", action="store_true", help="export: yanıtlanmamış madde varken de üret")
    p.add_argument("--out", default="export")
    p.add_argument("formats", nargs="*", default=["docx", "latex", "pdf"])

    p = sub.add_parser("submission", help="Hedef dergi, yayıncı şablonu ve anonimliği seç/göster (run cover öncesi)")
    _submission_args(p)

    p = sub.add_parser("serve", help="MCP server (stdio)")
    p.add_argument("--role", default="admin", choices=list(ROLES))
    p.add_argument("--task", help="Görev türü (orkestratör verir): rolün o göreve özel kısa talimatı yüklenir")

    p = sub.add_parser("add-pdf", help="PDF kaynak ekle")
    p.add_argument("path")
    p.add_argument("--doi")
    p.add_argument("--title")
    p.add_argument("--offline", action="store_true", help="Crossref'e bağlanma")

    p = sub.add_parser("add-figure", help="Hazır şekil dosyası ekle (png/jpg/pdf)")
    p.add_argument("path")
    p.add_argument("--label", required=True, help="fig:kisa_ad")
    p.add_argument("--caption", required=True)
    p.add_argument("--notes", help="Şekildeki değerlerin kaynağı olan notlar: N-0001,N-0002")
    p.add_argument("--data", help="Şekildeki değerlerin kaynağı olan veri dosyası (add-data ile eklenmiş)")

    p = sub.add_parser("add-results", help="Sabit bulgu klasörünü (bulgular/) şimdi içe aktar ve raporla; "
                                           "klasör verilirse onu ek kaynak olarak al (kod çalıştırılmaz)")
    p.add_argument("folder", nargs="?", help="Boş: sabit bulgular/ klasörü")
    p.add_argument("--name", help="Etiketlerde kullanılacak ad (varsayılan: klasör adı)")

    p = sub.add_parser("caption", help="Tablo/şekil başlığını ver")
    p.add_argument("label")
    p.add_argument("text")

    p = sub.add_parser("add-data", help="Veri dosyası ekle (tablo/şekil değerleri için kaynak)")
    p.add_argument("path")

    sub.add_parser("objects", help="Şekil/tablo/denklem listesi (güncel numaralarıyla)")
    p = sub.add_parser("abstract", help="Özeti ve durumunu (güncel / ESKİMİŞ) göster; --words ile kelime sınırını seç")
    p.add_argument("--words", type=int, help="Özet kelime sınırı (dergi kuralına göre)")
    p.add_argument("--keywords", help="Anahtar kelime sayısı: aralık (3-5) ya da tek sayı (5)")
    p = sub.add_parser("highlights", help="Öne çıkanları (en fazla 5 madde) ve durumunu göster; sınırları seç")
    p.add_argument("--words", type=int, help="Madde başına kelime sınırı (dergi kuralına göre; varsayılan 15)")
    p.add_argument("--count", type=int, help="En fazla madde sayısı (3-5; varsayılan 5)")

    p = sub.add_parser("add-doi", help="DOI ile kaynak ekle: Crossref metadata + OpenAlex özeti + varsa açık erişim "
                                       "PDF (literatür kapsamı uygulanır)")
    p.add_argument("doi")
    p.add_argument("--no-pdf", action="store_true", help="Açık erişim PDF'ini indirme")
    p.add_argument("--reason", default="", help="Kapsam (yıl/erişim) dışındaki eser için gerekçe")

    sub.add_parser("status", help="Ana hat, görevler, sorunlar")
    sub.add_parser("sources", help="Kaynak listesi")

    p = sub.add_parser("check", help="Deterministik kontroller")
    p.add_argument("section", nargs="?", help="Bölüm id (boşsa hepsi)")

    p = sub.add_parser("assemble", help="Makaleyi birleştir ve out/ altına yaz")
    p.add_argument("--out", default="out/manuscript.md")

    sub.add_parser("usage", help="Token/maliyet raporu")
    sub.add_parser("scores", help="Hakem puanları, eğilim ve pozitiflik bayrakları")

    sub.add_parser("roles", help="Rol config'lerini (roles/*.json, .mcp.json) yeniden üret")

    p = sub.add_parser("lint", help="Dil denetimi (model kullanmaz)")
    p.add_argument("section", nargs="?")

    p = sub.add_parser("glossary", help="Terim sözlüğü: listele / ekle / sil")
    p.add_argument("term", nargs="?")
    p.add_argument("--avoid", help="Virgülle ayrılmış kaçınılacak varyantlar (Türkçe ekler için kök yazın)")
    p.add_argument("--note", default="")
    p.add_argument("--delete", action="store_true")

    p = sub.add_parser("issues", help="Açık sorun kayıtları")
    p.add_argument("--kind", help="ör. anlam_riski")
    p.add_argument("--status", default="open")

    p = sub.add_parser("coverage", help="Bölüm bazında kaynak kapsamı")
    p.add_argument("--min", type=int, help="Bölüm başına gereken doğrulanmış not sayısını ayarla")

    p = sub.add_parser("prisma", help="Literatür tarama kaydını (yöntem bölümü için) yaz")
    p.add_argument("--out", default="out/literatur_taramasi.md")

    sub.add_parser("embed", help="Notları anlam tabanlı arama için indeksle")

    p = sub.add_parser("chain", help="Atıf zinciri (backward: kaynakça, forward: atıf yapanlar)")
    p.add_argument("doi")
    p.add_argument("--direction", choices=["backward", "forward"], default="backward")
    p.add_argument("-k", type=int, default=10)

    p = sub.add_parser("related", help="OpenAlex'te ilgili literatür ara")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=8)
    p.add_argument("--from-year", type=int, help="Kapsamı daraltır (genişletmez)")
    p.add_argument("--to-year", type=int, help="Kapsamı daraltır (genişletmez)")

    p = sub.add_parser("app", help="Uygulama klasörü (uygulama/) ve kayıtlı koşular: yapay zekâ mühendisinin işi")
    p.add_argument("action", nargs="?", default="status",
                   choices=["init", "status", "run", "runs", "install", "log", "reviews", "gpu"])
    p.add_argument("script", nargs="?", help="run: uygulama/ içine göreli betik yolu; log: koşu kimliği (K-0001); "
                                            "gpu: GPU numarası ya da cpu")
    p.add_argument("--args", default="", help='Betik argümanları, ör. "--epochs 50 --seed 1"')
    p.add_argument("--purpose", default="", help="Koşunun amacı (köken kaydına yazılır)")
    p.add_argument("--timeout", type=int, help="Saniye (varsayılan 1800; elle koşuda sınır 7 gün)")
    p.add_argument("--mode", choices=["smoke", "pilot", "main"], default="main",
                   help="smoke (duman testi) → pilot → main (ana eğitim; yalnızca bu bulgu üretir)")
    p.add_argument("--force", action="store_true",
                   help="Sıra kapısını aş (tasarım / duman / pilot / hakem döngüsü); koşu yine kaydedilir")
    p.add_argument("--gpu", help="Bu ve sonraki koşuların GPU'ları (0 ya da 0,3 ya da cpu)")
    p.add_argument("--gpu-workers", type=int, help="gpu: GPU başına paralel işçi")
    p.add_argument("--cpu-workers", type=int, help="gpu: CPU işçi sayısı (0: CPU işçisi yok)")
    p.add_argument("--cpu-threads", type=int, help="gpu: CPU işçisi başına çekirdek (iş parçacığı)")

    p = sub.add_parser("office", help="3D ofis: süreci tarayıcıda canlı izle (yalnızca okur; --demo: örnek süreç)")
    p.add_argument("--demo", action="store_true", help="Veritabanına dokunmadan örnek bir makale sürecini oynat")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--speed", type=float, default=1.0, help="Demo hızı (2 = iki kat)")
    p.add_argument("--no-browser", action="store_true", help="Tarayıcıyı otomatik açma")

    p = sub.add_parser("run", help="Orkestratör aşaması çalıştır")
    p.add_argument("stage", choices=["plan", "experiment", "research", "write", "cards", "verify", "review", "decide",
                                     "revise", "abstract", "copyedit", "cover", "respond"])
    p.add_argument("--force", action="store_true",
                   help="Ön koşul engelini aş: write (bulgu klasörü boş), review (şekil/tablo hatası), abstract / "
                        "copyedit / cover ('kabul' kararı yok)")
    p.add_argument("--parallel", type=int, default=3)
    p.add_argument("--go", action="store_true", help="Gerçekten çalıştır (varsayılan: dry-run)")
    p.add_argument("--budget", type=float, default=1.0, help="Oturum başına USD üst sınırı")

    p = sub.add_parser("auto", help="Otopilot: sıradaki aşamaları SORMADAN yürütür (plan → … → kabul → özet → "
                                    "redaksiyon → kapak); müdahale: guide / pause")
    p.add_argument("--budget", type=float, default=1.0, help="Oturum başına USD üst sınırı")
    p.add_argument("--max-cost", type=float, default=25.0, help="Bu otopilot çalışmasının toplam USD tavanı")
    p.add_argument("--parallel", type=int, default=3)
    p.add_argument("--max-rounds", type=int, default=4, help="En fazla hakem turu (sonra durur)")
    p.add_argument("--pause-after", default="",
                   help="Bu aşamalardan sonra durup sizi bekle (virgülle: plan,experiment,review). Varsayılan: hiç")
    p.add_argument("--next", action="store_true", help="Yalnızca sıradaki adımı göster (çalıştırmaz)")
    p.add_argument("--gpu", help="Deney koşularının GPU'ları (0,3 ya da cpu); verilmezse ana eğitimden önce sorulur")

    sub.add_parser("pause", help="Otopilotu duraklat (çalışan aşama biter, sonra durur; devam: makale auto)")

    p = sub.add_parser("guide", help="Yönlendirme: sonraki oturumların talimatına eklenir (listele / ekle / kaldır)")
    p.add_argument("text", nargs="?", help="Yönlendirme metni (verilmezse liste)")
    p.add_argument("--stage", default="", help="Yalnızca bu aşamada (plan, research, experiment, write, revise, ...); "
                                               "verilmezse tüm aşamalar")
    p.add_argument("--once", action="store_true", help="Bir kez kullan (aşama bir kez çalışınca düşer)")
    p.add_argument("--remove", type=int, metavar="ID", help="Yönlendirmeyi kaldır")

    a = ap.parse_args(argv)
    db = Path(a.db).resolve() if a.db else db_path()

    if a.cmd == "office":
        from .ofis import serve as office
        office(db, port=a.port, demo=a.demo, speed=a.speed, open_browser=not a.no_browser)
        return

    if a.cmd == "serve":
        from .server import serve
        serve(a.role, str(db), a.task)
        return

    con = connect(db)
    tools.bind(con, "admin")

    if a.cmd == "init":
        with tx(con):
            set_meta(con, "title", a.title)
            set_meta(con, "brief", a.brief)
            set_meta(con, "journal", a.journal)
            if not get_meta(con, "round"):
                set_meta(con, "round", "1")
        paths = _write_role_configs(db)
        print(f"Veritabanı: {db}\nRol config'leri: {', '.join(str(p) for p in paths)}\n.mcp.json (admin) yazıldı.")
        from . import results
        print(f"Bulgu klasörü: {results.ensure_fixed_dir(con)}  (analiz kodunuzu ve sonuçlarınızı buraya koyun; "
              f"bulgular yalnızca buradan okunur)")
        from . import uygulama
        print(f"Uygulama klasörü: {uygulama.ensure_app_dir(con)}  (kod burada; kayıtlı koşuların çıktıları "
              f"bulgular/ klasörüne aktarılır: makale app run <betik> ya da makale run experiment --go)")
        for m in _choose_settings(con, a.language, a.style, a.years, a.access, a.type, a.abstract_words,
                                  a.keywords, a.max_refs):
            print(m)
    elif a.cmd == "add-pdf":
        from .ingest import add_pdf
        print(add_pdf(con, a.path, doi=a.doi, title=a.title, offline=a.offline))
    elif a.cmd == "add-doi":
        try:
            print(tools.add_source_doi(a.doi, fetch_pdf=not a.no_pdf, outside_range_reason=a.reason))
        except ValueError as e:
            raise SystemExit(str(e))
    elif a.cmd == "status":
        print(f"# {get_meta(con, 'title')}  (tur {get_meta(con, 'round', '1')})\n")
        print(tools.get_outline(), "\n")
        print("Görevler:\n" + tools.list_tasks())
        n = con.execute("SELECT COUNT(*) AS n FROM issues WHERE status='open'").fetchone()["n"]
        print(f"\nAçık sorun: {n}")
    elif a.cmd == "sources":
        print(tools.list_sources())
    elif a.cmd == "check":
        from . import results
        if results.sync_fixed(con) is not None:
            print("── bulgular/ değişmiş: yeniden içe aktarıldı")
        ids =[a.section] if a.section else [r["id"] for r in con.execute("SELECT id FROM sections ORDER BY ord")]
        for sid in ids:
            print(f"── {sid}: {tools.run_checks(sid)}")
        if not a.section:
            from . import xref
            found = [f for f in xref.analyze(con) if f.severity != "info"]
            print(f"── şekil/tablo/denklem: {len(found)} bulgu")
            for f in found:
                print(f"   [{f.severity}] {f.label} ({f.section}): {f.detail}")
    elif a.cmd == "assemble":
        from .assemble import snapshot
        v, text, warnings = snapshot(con)
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"Sürüm {v} → {out}  ({len(text.split())} kelime)")
        for w in warnings:
            print("  uyarı:", w)
    elif a.cmd == "usage":
        print(tools.usage_report())
    elif a.cmd == "scores":
        print(tools.review_scores())
    elif a.cmd == "type":
        from . import articletype
        key = a.key or _ask("Makale tipi?", _type_options(), articletype.type_key(con))
        if key:
            print(_set_type(con, key))
        p_ = articletype.profile(con)
        print("Geçerli makale tipi: " + p_["name"] + ("" if articletype.type_chosen(con) else " (varsayılan)"))
    elif a.cmd == "outline-template":
        from . import articletype
        tpl = articletype.outline_template(con) if articletype.profile(con) else None
        if tpl is None:
            raise SystemExit("Önce makale tipini seçin: makale type")
        for s_ in tpl:
            print(f"{s_['id']} | {s_['title']} | ~{s_['target_words']} kelime | {s_['goal']}")
        if a.apply:
            if con.execute("SELECT COUNT(*) AS n FROM sections").fetchone()["n"]:
                raise SystemExit("Ana hat boş değil; iskelet uygulanmadı (planlayıcı set_outline ile düzenler).")
            print(tools.set_outline(tpl))
    elif a.cmd == "literature":
        from . import litscope
        if a.years or a.access or sys.stdin.isatty():
            cur = litscope.get(con)
            years = a.years or (None if not cur or not a.access else f"{cur['from']}-{cur['to']}")
            acc = a.access
            if a.years and not a.access and cur:  # sadece yıl değişiyorsa erişimi koru
                acc = litscope.as_text(cur)
            if a.years or a.access or not a.max_refs:
                m = _choose_literature(con, years, acc)
                if m:
                    print(m)
        m = _choose_max_refs(con, a.max_refs)
        if m:
            print(m)
        from . import citation
        used, lim = citation.ref_budget(con)
        print("Geçerli literatür kapsamı: " + litscope.describe(litscope.get(con)))
        print(f"Kaynak sınırı: {f'{used}/{lim} kayıtlı' if lim else 'seçilmedi (makale literature --max-refs N)'}")
    elif a.cmd in ("language", "style"):
        from . import citation
        if a.cmd == "language":
            key = a.key or _ask("Makale dili?", _lang_options(), citation.lang_key(con))
            if key:
                print(_set_language(con, key))
            print(f"Geçerli dil: {citation.lang(con)['name']}" + ("" if citation.lang_chosen(con) else " (varsayılan)"))
        else:
            key = a.key or _ask("Atıf stili?", _style_options(), citation.style_key(con))
            if key:
                print(_set_style(con, key, a.family))
            p_ = citation.profile(con)
            print(f"Geçerli stil: {p_['name']} ({p_['family']})" + ("" if citation.style_chosen(con) else " (varsayılan)"))
    elif a.cmd == "export":
        from .export import FORMATS
        from . import submission
        bad = [f for f in a.formats if f not in FORMATS]
        if bad:
            raise SystemExit(f"Bilinmeyen biçim: {bad}. Seçenekler: {FORMATS}")
        journal, publisher, anonymous = _ask_submission(con, a, always_ask=True)
        try:
            lines = submission.export_submission(con, a.formats, Path(a.out), journal, publisher, anonymous)
        except ValueError as e:
            raise SystemExit(str(e))
        for line in lines:
            print(line)
    elif a.cmd == "response":
        from . import response
        tools.bind(con, "admin")
        try:
            if a.action == "start":
                if not a.letter:
                    raise SystemExit("Karar mektubu dosyası gerekli: makale response start <karar.docx|pdf>")
                hl = a.highlight
                if hl is None:
                    ans = _ask("Değişiklikleri yapmadan önce: vurgulanmış manuscript (highlighted_manuscript) de "
                               "üretilsin mi? (değişen yerler sarı vurgulu)",
                               [("1", "Evet, revize manuscript ile birlikte vurgulu sürüm de üret"),
                                ("0", "Hayır, yalnızca revize manuscript")], "1")
                    if ans is None:
                        raise SystemExit("Soru sorulamadı (terminal yok): --highlight ya da --no-highlight verin.")
                    hl = ans == "1"
                print(response.start(con, a.letter, hl, a.out, restart=a.restart))
            elif a.action == "export":
                for line in response.export_revision(con, a.formats or ["docx", "latex", "pdf"], a.out,
                                                     force=a.force):
                    print(line)
            else:
                if not get_meta(con, "resp_round"):
                    print("Açık revizyon turu yok. Başlatmak için: makale response start <karar mektubu>")
                else:
                    print(f"Tur {get_meta(con, 'resp_round')} | vurgulu manuscript: "
                          f"{'evet' if get_meta(con, 'resp_highlight') == '1' else 'hayır'} | export: "
                          f"{'yapıldı' if get_meta(con, 'resp_exported') == '1' else 'bekliyor'}")
                    print(response.list_reviewer_comments(con))
        except ValueError as e:
            raise SystemExit(str(e))
    elif a.cmd == "submission":
        from . import submission
        if a.journal or a.publisher or a.anonymous is not None or sys.stdin.isatty():
            journal, publisher, anonymous = _ask_submission(con, a, always_ask=False)
            print(submission.set_choices(con, journal, publisher, anonymous))
        tools.bind(con, "admin")
        s = tools.submission_settings()
        print(f"Hedef dergi: {s['journal'] or '-'} | şablon: {s['publisher'] or '-'} | anonim: "
              f"{'-' if s['anonymous'] is None else ('evet' if s['anonymous'] else 'hayır')}")
        print(f"Kapak mektubu: {tools.cover_letter_status()} | yazar bilgileri: "
              f"{submission.ensure_authors_file(con)}")
    elif a.cmd == "add-figure":
        notes = [n.strip() for n in (a.notes or "").split(",") if n.strip()]
        print(tools.add_figure(a.label, a.path, a.caption, notes or None, a.data))
    elif a.cmd == "add-results":
        from . import results
        if a.folder is None:
            d = results.ensure_fixed_dir(con)
            print(f"Sabit bulgu klasörü: {d}")
            print(results.format_report(results.sync_fixed(con, force=True)))
            if not results.fixed_has_results(con):
                print("UYARI: klasörde tablo, şekil ya da çıktı dosyası yok; bulgu bölümü yazılamaz.")
        else:
            print(results.format_report(results.import_folder(con, a.folder, a.name)))
            print("Not: bulgu bölümleri yalnızca sabit bulgular/ klasöründen beslenir; bu klasör ek kaynak "
                  "(ör. Yöntem/Tartışma) olarak kullanılabilir.")
    elif a.cmd == "caption":
        row = con.execute("SELECT 1 FROM objects WHERE label=?", (a.label,)).fetchone()
        if not row:
            raise SystemExit(f"Nesne yok: {a.label} (makale objects)")
        print(tools.update_object(a.label, caption=a.text))
    elif a.cmd == "add-data":
        import shutil
        src = Path(a.path).resolve()
        if not src.is_file():
            raise SystemExit(f"Dosya yok: {src}")
        dest = db.parent / "datasets" / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        print(f"{dest.name} eklendi → {dest}")
    elif a.cmd == "objects":
        print(tools.list_objects())
    elif a.cmd == "abstract":
        if a.words is not None:
            print(_set_abstract_words(con, a.words))
        if a.keywords is not None:
            print(_set_keywords(con, a.keywords))
        from . import articletype
        r = articletype.abstract_rules(con)
        print(f"Kelime sınırı: {r['max_words']}" + ("" if r["max_words_set_by_user"] else
              " (tipin varsayılanı; seçmek için: makale abstract --words N)"))
        print(f"Anahtar kelime sayısı: {r['keywords']}" + ("" if r["keywords_set_by_user"] else
              " (varsayılan; seçmek için: makale abstract --keywords 3-5)"))
        ab = json.loads(tools.get_abstract())
        print(f"Durum: {ab['status']} (v{ab['version']})")
        if ab["abstract"]:
            print(f"\n{ab['abstract']}\n\nAnahtar kelimeler: {', '.join(ab['keywords'])}")
    elif a.cmd == "highlights":
        with tx(con):
            if a.words is not None:
                if not 5 <= a.words <= 40:
                    raise SystemExit("Madde başına kelime sınırı 5-40 arasında olmalı.")
                set_meta(con, "highlights_words", str(a.words))
            if a.count is not None:
                if not 3 <= a.count <= tools.HIGHLIGHTS_MAX:
                    raise SystemExit(f"Madde sayısı 3-{tools.HIGHLIGHTS_MAX} arasında olmalı.")
                set_meta(con, "highlights_count", str(a.count))
        r = tools.highlights_rules()
        print(f"Madde sayısı: {r['min_items']}-{r['max_items']}" + ("" if r["max_items_set_by_user"] else
              " (varsayılan; seçmek için: makale highlights --count N)"))
        print(f"Madde başına kelime sınırı: {r['max_words']}" + ("" if r["max_words_set_by_user"] else
              " (varsayılan; seçmek için: makale highlights --words N)"))
        h = json.loads(tools.get_highlights())
        print(f"Durum: {h['status']} (v{h['version']})")
        for item in h["highlights"]:
            print(f"  - {item}  ({len(item.split())} kelime, {len(item)} karakter)")
    elif a.cmd == "roles":
        print(", ".join(str(p) for p in _write_role_configs(db)))
    elif a.cmd == "lint":
        print(tools.lint_section(a.section))
    elif a.cmd == "glossary":
        if a.term and a.delete:
            print(tools.delete_glossary_term(a.term))
        elif a.term:
            print(tools.set_glossary_term(a.term, (a.avoid or "").split(","), a.note))
        else:
            print(tools.get_glossary())
    elif a.cmd == "issues":
        print(tools.list_issues(a.kind, a.status))
    elif a.cmd == "coverage":
        if a.min is not None:
            with tx(con):
                set_meta(con, "min_notes", str(a.min))
        print(tools.section_coverage())
    elif a.cmd == "prisma":
        text = tools.screening_report()
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(text, f"\n\n→ {out}")
    elif a.cmd == "embed":
        from . import semantic
        if not semantic.enabled():
            raise SystemExit('Anlam tabanlı arama kurulu değil: pip install -e ".[semantic]"')
        print(f"{semantic.index_missing(con)} not indekslendi ({semantic.model_name()})")
    elif a.cmd == "chain":
        print(tools.citation_chain(a.doi, a.direction, a.k))
    elif a.cmd == "related":
        try:
            print(tools.find_related_work(a.query, k=a.k, from_year=a.from_year, to_year=a.to_year))
        except ValueError as e:
            raise SystemExit(str(e))
    elif a.cmd == "app":
        from . import uygulama
        d = uygulama.ensure_app_dir(con)
        if a.action in ("init", "status"):
            if a.action == "init":
                print(f"Uygulama klasörü hazır: {d}\nGOREV.md'yi doldurun, verileri veri/ altına koyun; sonra "
                      "'makale run experiment --go' ya da 'makale app run <betik>'.")
            print(uygulama.status(con))
        elif a.action == "run":
            if a.gpu:
                try:
                    uygulama.set_gpu(con, a.gpu)
                except ValueError as e:
                    raise SystemExit(str(e))
            if not a.script:
                raise SystemExit("Betik verin: makale app run egit.py --args \"--epochs 50\"")
            import shlex
            if a.timeout:  # elle koşu: kullanıcı uzun eğitimi bilerek başlatır
                uygulama.MAX_TIMEOUT = max(uygulama.MAX_TIMEOUT, min(a.timeout, 7 * 24 * 3600))
            try:
                r = uygulama.run_script(con, a.script, shlex.split(a.args, posix=True), a.purpose, a.timeout,
                                        by_role="user", mode=a.mode, force=a.force)
            except ValueError as e:
                raise SystemExit(f"{e}\n(Kapıyı bilerek aşmak için --force)")
            print(uygulama.format_run(r, con))
        elif a.action == "reviews":
            from . import deney
            print(deney.status_text(con))
            for c in range(1, deney.cycle(con) + 1):
                if c != deney.cycle(con) or deney.phase(con) not in ("review", "fix"):
                    rows = con.execute("SELECT * FROM code_issues WHERE cycle=? ORDER BY rowid", (c,)).fetchall()
                    print(f"\nTur {c}:" + "".join(f"\n  {r['id']} [{r['severity']}/{r['kind']}] {r['text']}"
                                                  f"\n    → {r['status']}: {r['response']}" for r in rows))
        elif a.action == "runs":
            print(uygulama.list_runs(con, 50))
        elif a.action == "install":
            print(uygulama.install_requirements(con))
        elif a.action == "gpu":
            given = (a.script, a.gpu_workers, a.cpu_workers, a.cpu_threads)
            try:
                if any(v is not None for v in given):
                    uygulama.set_devices(con, a.script, a.gpu_workers, a.cpu_workers, a.cpu_threads)
                elif sys.stdin.isatty():  # değer verilmedi: doluluğu gösterip sor
                    uygulama.prompt_devices(con)
            except ValueError as e:
                raise SystemExit(str(e))
            print(f"Cihazlar: {uygulama.devices_text(con)}\n(değiştirmek: makale app gpu [0,3|cpu] --gpu-workers N "
                  "--cpu-workers N --cpu-threads N; değersiz: sorar)")
        elif a.action == "log":
            if not a.script:
                raise SystemExit("Koşu kimliği verin: makale app log K-0001")
            print(tools.get_run_log(a.script, 20000))
    elif a.cmd == "auto":
        from . import otopilot, uygulama
        _write_role_configs(db)
        m = _choose_max_refs(con, None)  # planlamadan önce sorulur (terminal yoksa otopilot durup ister)
        if m:
            print(m)
        if a.gpu:
            try:
                uygulama.set_gpu(con, a.gpu)
            except ValueError as e:
                raise SystemExit(str(e))
        if a.next:
            st = otopilot.next_step(con, max_rounds=a.max_rounds)
            print(f"Sıradaki adım: {st.stage}: {st.reason}" if st.stage else
                  ("Bitti: " if st.done else "Duruyor: ") + st.reason)
            return
        pause_after = tuple(x.strip() for x in a.pause_after.split(",") if x.strip())
        bad = [x for x in pause_after if x not in otopilot.STAGES]
        if bad:
            raise SystemExit(f"Bilinmeyen aşama: {', '.join(bad)}. Seçenekler: {', '.join(otopilot.STAGES)}")
        try:
            otopilot.run(con, budget_usd=a.budget, max_cost=a.max_cost, parallel=a.parallel,
                         max_rounds=a.max_rounds, pause_after=pause_after)
        except KeyboardInterrupt:
            with tx(con):
                set_meta(con, "auto_state", "paused")
                set_meta(con, "auto_msg", "Ctrl+C ile durduruldu")
            print("\n⏸ Durduruldu (Ctrl+C). Yarım kalan oturumun görevi bir sonraki çalıştırmada yeniden planlanır; "
                  "devam: makale auto")
    elif a.cmd == "pause":
        from . import otopilot
        print(otopilot.request_pause(con))
    elif a.cmd == "guide":
        from .otopilot import STAGES
        if a.remove:
            with tx(con):
                n = con.execute("UPDATE guidance SET active=0 WHERE id=? AND active=1", (a.remove,)).rowcount
            print(f"Yönlendirme #{a.remove} kaldırıldı." if n else f"Etkin yönlendirme #{a.remove} yok.")
        elif a.text:
            if a.stage and a.stage not in STAGES + ("respond",):
                raise SystemExit(f"Bilinmeyen aşama: {a.stage}. Seçenekler: {', '.join(STAGES)}, respond")
            with tx(con):
                cur = con.execute("INSERT INTO guidance(stage, text, once) VALUES(?,?,?)",
                                  (a.stage, a.text.strip(), int(a.once)))
            print(f"Yönlendirme #{cur.lastrowid} eklendi ({a.stage or 'tüm aşamalar'}"
                  f"{', bir kez' if a.once else ''}); sonraki oturumların talimatına eklenecek.")
        rows = con.execute("SELECT id, stage, text, once FROM guidance WHERE active=1 ORDER BY id").fetchall()
        if not a.text and not a.remove or rows:
            print("Etkin yönlendirmeler:" if rows else "Etkin yönlendirme yok.")
            for r in rows:
                print(f"  #{r['id']} [{r['stage'] or 'tümü'}{', bir kez' if r['once'] else ''}] {r['text']}")
    elif a.cmd == "run":
        from .orchestrator import run_stage
        _write_role_configs(db)  # yeni eklenen rollerin config'i de hazır olsun
        for line in run_stage(con, a.stage, parallel=a.parallel, dry_run=not a.go, budget_usd=a.budget,
                              force=a.force):
            print(line)
        if a.stage == "copyedit" and a.go:
            print("\nİnsan kontrolü bekleyen anlam riskleri:\n" + tools.list_issues("anlam_riski"))


if __name__ == "__main__":
    main()
