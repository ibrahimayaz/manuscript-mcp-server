"""Deterministik orkestratör.

Akışı kod belirler, ajanlar sohbet etmez. Her görev için TAZE bir `claude -p`
oturumu açılır (bağlam birikmez = az token). Oturum sadece kendi rolünün MCP
araçlarını görür; yerleşik araçlar (web, dosya, bash) kapalıdır, böylece yazar
dışarıdan veya hafızadan "kaynak" getiremez.

Aşamalar: plan → research → experiment (yapay zekâ mühendisi: uygulama/ → bulgular/; deney hattı bitene kadar yazım bekler)
          → write → cards → verify → review → decide → revise → verify → (review ... 'kabul'e kadar)
          → abstract → copyedit → cover (kapak mektubu, 'submission' rolü) → makale export
          → [dergi kararı] makale response start <mektup> → respond (hakeme cevap) → makale response export
Aşamaları tek tek `makale run <aşama>` ile ya da sırayla, sormadan `makale auto` (otopilot.py) ile yürütün.
Kullanıcı yönlendirmesi (`makale guide`) ilgili aşamadaki her oturumun talimatına eklenir.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import assemble, citation, tools
from .db import get_meta, set_meta, tx
from .roles import ROLES

ROOT = Path.cwd()


@dataclass
class Job:
    role: str
    kind: str
    payload: str
    prompt: str
    task_id: int | None = None   # verilmişse başka bir rolün create_task ile açtığı görev üstlenilir
    adopted: bool = False

    def __post_init__(self) -> None:
        self.adopted = self.task_id is not None


# ───────────── Görev başına prompt'lar (kısa tutulur; kurallar server talimatlarında) ─────────────

def _p_research(sid: str, title: str, goal: str, have: int, need: int) -> str:
    return (f"Bölüm {sid} ('{title}'; amaç: {goal or '-'}) için kaynak eksik: {have}/{need} doğrulanmış not. "
            f"Önce search_notes ile mevcut notlara bak, uygun olanları tag_note ile '{sid}' bölümüne bağla. "
            "Sonra find_related_work (gerekirse citation_chain) ile tara, her sonuca karar ver "
            "(add_source_doi ya da screen 'hariç' + gerekçe), eklenen kaynaklardan "
            f"add_note(..., sections=['{sid}']) ile en az {need - have} doğrulanmış not çıkar. "
            "Hedefe ulaşamazsan nedenini submit_result'ta yaz.")


def _p_write(sid: str) -> str:
    return (f"Bölüm {sid} metnini yaz. Sıra: get_write_context('{sid}') (brief, stil, sözlük, kartlar, bölüm, notlar "
            f"ve nesneler tek çağrıda; bunları ayrıca okuma), gerekirse search_notes, write_section, "
            f"run_checks('{sid}') ve check_xrefs; bu bölümdeki error'ları ve üslup uyarılarını (uzun_cümle, "
            "iddialı_ifade, ai_kalıbı, tekrar, kısaltma_tekrarı, akademik_fiil) apply_patch ile düzelt.")


def _p_card(sid: str) -> str:
    return f"get_section('{sid}') oku ve set_card ile kartını yaz."


def _p_verify(sid: str) -> str:
    return (f"Bölüm {sid}'i doğrula: get_verify_context('{sid}') (bölüm, run_checks sonucu ve atıf yapılan notlar tek "
            "çağrıda); sorunları log_issue ile kaydet; "
            f"sorun yoksa set_section_status('{sid}', 'checked').")


def _p_review(rnd: int, prev_v: int | None, last_v: int) -> str:
    if rnd == 1 or prev_v is None:
        return "get_review_criteria ve get_manuscript ile makaleyi oku, submit_review ile raporunu gönder."
    return (f"Tur {rnd}. Tam metni okuma. get_my_review({rnd - 1}), get_responses_to_my_issues ve "
            f"get_diff({prev_v}, {last_v}) ile değişiklikleri incele; submit_review ile yeni raporunu gönder.")


def _p_decide(rnd: int) -> str:
    return (f"Tur {rnd}: review_scores ve get_reviews ile iki raporu oku, gerekirse get_section_cards. "
            "list_issues ile açık sorunlara bak; gereksiz/yanlış talepleri dismiss_issue ile gerekçeli reddet. Kararı "
            "submit_decision ile ver; özetinde yazarın öncelik sırasını belirt.")


def _p_research_task(payload: str) -> str:
    return (f"Başka bir rolün kaynak isteği: {payload or '(ayrıntı yok)'}. İsteği find_related_work / citation_chain / "
            "add_source_doi ile karşıla; her sonuca karar ver (add_source_doi ya da screen 'hariç' + gerekçe), eklenen "
            "kaynaklardan add_note ile doğrulanmış not çıkar ve ilgili bölüme bağla (sections=[...]). "
            "Karşılayamadığını submit_result'ta yaz.")


def _p_exp_design(extra: list[str]) -> str:
    req = (" Tasarıma dahil edilecek deney istekleri: " + " | ".join(extra) + ".") if extra else ""
    return ("Deney hattı, aşama DESIGN (kodlamadan önce): get_app_status ve get_experiment_status; get_brief, "
            "get_outline, search_notes/get_notes ile uygulama konusunu (GOREV.md) ve literatürü oku. YALNIZCA "
            "TASARIM.md'yi doldur: literatürdeki boşluk [N-xxxx] notlarına dayalı (notta olmayan çalışma/sayı uydurma), "
            "bu boşluğa uygun yöntem ve gerekçesi (alternatifler neden seçilmedi), güncel ve güçlü baseline'lar, "
            "veri/bölme ve sızıntı önlemi, metrik + tohum + istatistiksel test, ablation ve planlanan tablo/şekiller, "
            "duman/pilot/ana yapılandırmaları. Kod YAZMA ve betik çalıştırma: sıradaki adım tasarımın hakem "
            "incelemesidir. get_experiment_status tasarım sorunu göstermeyene kadar düzelt." + req)


def _p_design_review() -> str:
    return ("Kodlamadan önce TASARIM İNCELEMESİ (tek tur). get_code_review_package ile brief'i, GOREV.md'yi, TASARIM.md'yi "
            "ve tasarımın dayandığı literatür notlarını oku. Kod ve pilot henüz yok: boşluğun notlarla desteklenip "
            "desteklenmediğine, yöntemin bu boşluğa uygunluğuna, baseline'ların güncelliğine, veri bölmesi ve sızıntı "
            "önlemine, metrik/tohum/istatistiksel teste ve planlanan tablo/şekillerin makale iddiasına yetip yetmediğine "
            "karar ver. submit_code_review ile gönder: verdict 'kodlamaya_gec' ya da 'duzeltme_gerekli'; maddelerde "
            "file='TASARIM.md'. Kodlamadan önce düzeltilmezse işi boşa çıkaracak sorunları 'major' yap.")


def _p_exp_build(extra: list[str], design_reviewed: bool) -> str:
    req = (" Ayrıca tasarıma dahil edilecek deney istekleri: " + " | ".join(extra) + ".") if extra else ""
    if design_reviewed:
        first = ("(1) get_code_issues ile tasarım incelemesinin maddelerini oku; her maddeyi TASARIM.md'de (gerekirse "
                 "planlanan kodda) karşıla ve respond_code_issue ile 'fixed' (ne değişti) ya da gerekçeyle 'declined' "
                 "yanıtla. Açık tasarım maddesi kalırsa hat kod incelemesine geçmez. ")
    else:  # tasarım hakemliğinden önce başlamış hat
        first = ("(1) TASARIM.md'yi doldur: literatürdeki boşluk [N-xxxx] notlarına dayalı, bu boşluğa uygun yöntem ve "
                 "gerekçesi, baseline'lar, veri/bölme, metrik + tohum + istatistiksel test, planlanan tablo ve şekiller, "
                 "duman/pilot/ana yapılandırmaları. ")
    return ("Deney hattı, aşama BUILD: get_app_status ve get_experiment_status; get_brief, get_outline, "
            "search_notes/get_notes ile uygulama konusunu ve literatürü oku. " + first +
            "(2) Kodu TASARIM.md'ye uygun yaz (requirements.txt + install_requirements). (3) run_script(mode='smoke') "
            "hatasız bitene kadar düzelt. (4) run_script(mode='pilot'); pilot tablolarını ve PNG'leri gözle kontrol et. "
            "Ana eğitimi BAŞLATMA: sıradaki adım kod ve pilotun hakem incelemesidir." + req)


def _p_exp_review(cyc: int, max_c: int) -> str:
    return (f"Ana eğitim öncesi KOD İNCELEMESİ, tur {cyc}/{max_c}. get_code_review_package ile tasarımı, pilot "
            "sonuçlarını" + (" ve önceki tur maddelerine verilen yanıtlarla kod farkını" if cyc > 1 else
                             " (varsa tasarım incelemesi maddelerinin karşılanıp karşılanmadığını da)") +
            " oku; gerekli kod dosyalarını read_app_file ile incele. Planlanan tablo ve şekillerin makale için yeterli "
            "olup olmadığına açıkça karar ver. submit_code_review ile raporunu gönder"
            + ("; bu SON turdur: yalnızca ana eğitimden önce mutlaka düzeltilmesi gerekenleri yaz." if cyc == max_c
               else "."))


def _p_exp_fix(cyc: int, extra: list[str]) -> str:
    # Hat sürerken açılan deney istekleri ana koşudan sonra 'tasarıma dahil edildi' diye kapatılır
    # (deney._close_folded_tasks); bu yüzden düzeltme turunda da mühendise gösterilir.
    req = (" Hat sürerken gelen deney istekleri (gerekiyorsa tasarıma ve koda dahil et): " + " | ".join(extra) + ".") \
        if extra else ""
    return (f"Deney hattı, aşama FIX (hakem turu {cyc}): get_code_issues ile hakem kararlarını, yeterlilik "
            "değerlendirmesini ve maddeleri oku. Her maddeyi kodda (ve gerekiyorsa TASARIM.md'de) düzelt; "
            "respond_code_issue ile 'fixed' (ne değişti) ya da gerekçeyle 'declined' yanıtla. YALNIZCA maddelerin "
            "istediğini değiştir. Kod değiştiyse run_script(mode='smoke') ve ardından mode='pilot'; çıktıları gözle "
            "kontrol et. Ana eğitimi bu görevde başlatma." + req)


def _p_exp_main(run_id: str, outputs: list[str]) -> str:
    from .uygulama import RUNS_DIR
    figs = [f"{RUNS_DIR}/{run_id}/cikti/{o}" for o in outputs if o.endswith(".png")]
    return (f"Deney hattı, aşama MAIN: ana eğitim {run_id} orkestratör tarafından çalıştırıldı ve bitti; çıktıları "
            "bulgular/ klasörüne aktarıldı. Kodu DEĞİŞTİRME ve betik ÇALIŞTIRMA. Üretilenler: "
            + (", ".join(outputs) or "(yok)") + ". "
            + ("Şekilleri Read ile gözle kontrol et: " + ", ".join(figs) + ". " if figs else "")
            + "Her tablo ve şekil için set_result_caption ile başlık ver. Gördüğün sorunları (taşan yazı, boş panel, "
              "beklenmedik sayı) düzeltmeden submit_result özetinde yaz.")


def _p_experiment_task(payload: str) -> str:
    return (f"Deney/analiz isteği: {payload or '(ayrıntı yok)'}. get_app_status, isteğin kaynağı bir hakem maddesi ya "
            "da sorunsa list_reviewer_comments / list_issues ile tam metni oku. YALNIZCA isteneni uygula (ana deneyin "
            "kodunu gereksiz yere değiştirme), run_script ile smoke → pilot → main sırasıyla çalıştır, yeni "
            "tablo/şekilleri gözle kontrol et ve "
            "set_result_caption ile başlık ver. submit_result'ta hangi koşunun (K-xxxx) isteği karşıladığını ve "
            "hangi dosyaların üretildiğini yaz; karşılayamadıysan nedenini yaz.")


def _p_abstract() -> str:
    return ("Makalenin ÖZETİNİ yaz; makale kesinleşti ve özet onun SON hâlini yansıtmalı. Sıra: get_abstract_rules "
            "(YAPI rehberi, kelime sınırı ve bağlaç örnekleri), get_brief, get_outline, get_section_cards; Giriş, "
            "Bulgular/[bulgu] ve Sonuç bölümlerini get_section ile TAM oku. Giriş cümlesi önem ve boşluğu, gelişme "
            "amaç-yöntem-bulguları (gövdedeki sayılarla), sonuç cümlesi çıkarımı versin; cümleler etkili geçişlerle "
            "bağlansın. Taslağı bir kez gözden geçir, get_abstract ile sürümü al, write_abstract ile kaydet; reddedilirse "
            "ya da UYARI dönerse düzeltip yeniden kaydet. Ardından ÖNE ÇIKANLARI yaz: get_highlights_rules (en fazla 5 "
            "madde, madde başına kelime sınırı), get_highlights ile sürümü al; her madde tek bir ana bulgu ya da katkı "
            "olsun, özetten cümle kopyalama; write_highlights ile kaydet, reddedilirse gerekçeye göre düzelt.")


def _p_copyedit(sid: str) -> str:
    return (f"Bölüm {sid} dil düzeltimi: get_copyedit_context('{sid}') (stil, sözlük, lint ve bölüm tek çağrıda). "
            "Lint bulgularını ve dil sorunlarını copyedit_patch ile düzelt; "
            "reddedilen yamayı atıf/sayı/alıntıya dokunmadan yeniden yaz.")


def _p_revise(sid: str) -> str:
    return (f"Bölüm {sid} revizyonu: get_revise_context('{sid}') (açık sorunlar, bölüm ve atıf yapılan notlar tek "
            "çağrıda), gerekirse search_notes. Değişiklikleri apply_patch ile yap (tam yeniden yazma). Her sorun için "
            "respond_issue (katılmıyorsan resolved=false ve gerekçe). Sonra run_checks.")


def _p_plan() -> str:
    return ("Planlama (otomatik hat): kullanıcıya soru SORMA; belirsizlikte makul varsayım yap ve varsayımlarını "
            "submit_result özetinde yaz. Sıra: get_brief, get_citation_style, get_outline_template. find_related_work "
            "ile katkının özgünlüğünü kontrol et; gerekirse set_brief ile brief'i netleştir (konuyu değiştirme). "
            "İskeleti temel alarak set_outline ile ana hattı kur: her bölüme net amaç ve hedef kelime; bulgu bölümüne "
            "\"kind\": \"results\", yöntem bölümüne \"kind\": \"methods\". Kilit terimleri set_glossary_term ile, "
            "stil rehberi boşsa kısa bir rehberi set_style_guide ile yaz. Literatür gereken bölümler için "
            "create_task('researcher', 'research', <arama konusu ya da DOI listesi>). Veri gerektiren çalışmada "
            "get_app_status; uygulama/GOREV.md boşsa request_experiment ile deney planını ilet (amaç, veri, deneyler, "
            "baseline'lar, metrikler, tohum sayısı, istenen tablo ve şekiller).")


# ───────────── Kullanıcı yönlendirmesi (makale guide) ─────────────

def active_guidance(con: sqlite3.Connection, stage: str) -> list[sqlite3.Row]:
    return con.execute("SELECT id, stage, text, once FROM guidance WHERE active=1 AND (stage='' OR stage=?) "
                       "ORDER BY id", (stage,)).fetchall()


def guidance_text(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return ""
    items = " ".join(f"({i}) {r['text']}" for i, r in enumerate(rows, 1))
    return (" KULLANICI YÖNLENDİRMESİ (sistem kurallarını — uydurmama, atıf ve veri kuralları — aşmadan bunlara uy; "
            f"diğer üslup/kapsam talimatlarıyla çelişirse bunlar önceliklidir): {items}")


# ───────────── Aşama planlayıcıları ─────────────

def plan_stage(con: sqlite3.Connection, stage: str) -> list[Job]:
    secs = con.execute("SELECT id, status, text, card FROM sections ORDER BY ord").fetchall()
    rnd = int(get_meta(con, "round", "1"))
    jobs: list[Job] = []
    if stage == "plan":
        if not secs:  # ana hat varsa planlama yapılmış sayılır (yeniden planlama: planlayıcı oturumu elle)
            jobs = [Job("planner", "plan", "outline", _p_plan())]
    elif stage == "experiment":
        from . import deney
        ph, cyc = deney.advance(con), deney.cycle(con)
        open_tasks = con.execute("SELECT id, kind, payload FROM tasks WHERE role='engineer' AND status='open' "
                                 "ORDER BY id").fetchall()
        extra = [t["payload"] for t in open_tasks]
        if ph == "design":
            jobs = [Job("engineer", "design", "uygulama", _p_exp_design(extra))]
        elif ph == "design_review":
            done = {r["reviewer"] for r in con.execute("SELECT reviewer FROM code_reviews WHERE cycle=?",
                                                       (deney.DESIGN_CYCLE,))}
            jobs = [Job(r, "design_review", "tasarim", _p_design_review())
                    for r in ("reviewer1", "reviewer2") if r not in done]
        elif ph == "build":
            reviewed = con.execute("SELECT 1 FROM code_reviews WHERE cycle=? LIMIT 1",
                                   (deney.DESIGN_CYCLE,)).fetchone() is not None
            jobs = [Job("engineer", "build", "uygulama", _p_exp_build(extra, reviewed))]
        elif ph == "review":
            done = {r["reviewer"] for r in con.execute("SELECT reviewer FROM code_reviews WHERE cycle=?", (cyc,))}
            jobs = [Job(r, "code_review", str(cyc), _p_exp_review(cyc, deney.MAX_CYCLES))
                    for r in ("reviewer1", "reviewer2") if r not in done]
        elif ph == "fix":
            jobs = [Job("engineer", "fix", str(cyc), _p_exp_fix(cyc, extra))]
        elif ph == "main":
            pass  # ana eğitimi run_stage içinde orkestratör süresiz çalıştırır (_run_main)
        else:  # done: sonraki istekler (hakem/yanıt) yine duman → pilot → ana sırasıyla
            jobs = [Job("engineer", t["kind"], t["payload"], _p_experiment_task(t["payload"]), task_id=t["id"])
                    for t in open_tasks]
    elif stage == "research":
        jobs = [Job("researcher", "research", r["id"],
                    _p_research(r["id"], r["title"], r["goal"], r["verified"], r["need"]))
                for r in tools.coverage_rows() if not r["ok"]]
        # planlayıcı / hakeme cevap rolünün create_task ile açtığı kaynak istekleri
        jobs += [Job("researcher", t["kind"], t["payload"], _p_research_task(t["payload"]), task_id=t["id"])
                 for t in con.execute("SELECT id, kind, payload FROM tasks WHERE role='researcher' AND status='open' "
                                      "ORDER BY id")]
        used, lim = citation.ref_budget(con)
        if lim is not None:  # paralel oturumlar aynı bütçeyi paylaşır: her biri kalanı görür
            note = (f" KAYNAK SINIRI DOLU ({used}/{lim}): yeni kaynak EKLEME (add_source_doi reddedilir); yalnızca "
                    "mevcut kaynaklardan search_notes / add_note ile not çıkar ve bölüme bağla." if used >= lim else
                    f" Kaynak bütçesi: {used}/{lim} kayıtlı, kalan {lim - used} (diğer bölümlerle paylaşılır); yeni "
                    "kaynağı yalnızca mevcut kaynaklardan not çıkaramıyorsan ekle.")
            for j in jobs:
                j.prompt += note
    elif stage == "write":
        jobs = [Job("writer", "write_section", s["id"], _p_write(s["id"])) for s in secs if s["status"] == "todo"]
    elif stage == "cards":
        jobs = [Job("summarizer", "card", s["id"], _p_card(s["id"])) for s in secs if s["text"].strip()]
    elif stage == "verify":
        jobs = [Job("verifier", "verify", s["id"], _p_verify(s["id"])) for s in secs if s["status"] == "draft"]
    elif stage == "review":
        # Fark, hakemlerin önceki turda GERÇEKTEN okuduğu sürümden alınır (editörün assemble_manuscript ile
        # ürettiği ara sürümler araya girse bile).
        last_row = con.execute("SELECT MAX(version) AS v FROM manuscripts").fetchone()
        last = int(get_meta(con, f"review_version:{rnd}", "") or (last_row["v"] or 0))
        prev_meta = get_meta(con, f"review_version:{rnd - 1}", "")
        prev = int(prev_meta) if prev_meta else None
        # Bu tur raporunu göndermiş hakeme yeniden oturum açılmaz (submit_review zaten reddederdi).
        done = {r["reviewer"] for r in con.execute("SELECT reviewer FROM reviews WHERE round=?", (rnd,))}
        jobs = [Job(r, "review", str(rnd), _p_review(rnd, prev, last))
                for r in ("reviewer1", "reviewer2") if r not in done]
    elif stage == "decide":
        jobs = [Job("editor", "decide", str(rnd), _p_decide(rnd))]
    elif stage == "revise":
        # anlam_riski kayıtları yazara değil insana gider
        rows = con.execute("SELECT DISTINCT section_id FROM issues WHERE status='open' "
                           "AND section_id IS NOT NULL AND kind!='anlam_riski'")
        jobs = [Job("writer", "revise", r["section_id"], _p_revise(r["section_id"])) for r in rows]
    elif stage == "copyedit":
        jobs = [Job("copyeditor", "copyedit", s["id"], _p_copyedit(s["id"])) for s in secs if s["text"].strip()]
        if get_meta(con, "abstract"):  # özet yoksa (--force) düzeltilecek metin de yok
            jobs.append(Job("copyeditor", "copyedit", "abstract",
                            "Özetin dil düzeltimi: get_abstract, get_style_guide, get_glossary. Özellikle giriş-gelişme-"
                            "sonuç akışını ve cümle geçişlerini güçlendir (bağlaçlar, tekrar eden cümle başları, gereksiz "
                            "sözcükler); copyedit_patch('abstract', ...) ile düzelt (sayı ve anlam değişmez)."))
    elif stage == "abstract":
        jobs = [Job("writer", "abstract", "abstract", _p_abstract())]
    elif stage == "respond":
        rnd = int(get_meta(con, "resp_round", "0"))
        rows = con.execute("SELECT reviewer, COUNT(*) AS n FROM rev_comments WHERE round=? AND status='open' "
                           "GROUP BY reviewer ORDER BY MIN(ord)", (rnd,)).fetchall()
        if not con.execute("SELECT 1 FROM rev_comments WHERE round=?", (rnd,)).fetchone():
            jobs = [Job("responder", "respond_parse", str(rnd),
                        "Karar mektubunu maddelere ayır: get_decision_letter; editörün ve her hakemin her isteğini "
                        "ayrı madde olarak add_reviewer_comment ile BİREBİR ekle. Bu görevde makaleyi DEĞİŞTİRME ve "
                        "yanıt yazma. Sonunda list_reviewer_comments ile eksik madde kalmadığını kontrol et.")]
        else:
            jobs = [Job("responder", "respond", r["reviewer"],
                        f"'{r['reviewer']}' maddelerini yanıtla ({r['n']} açık madde): list_reviewer_comments('open') "
                        f"içinden yalnızca {r['reviewer']} maddeleri. Her madde için ilgili bölümü oku, YALNIZCA "
                        "istenen yeri revise_for_comment ile küçük yamalarla değiştir, run_checks çalıştır, sonra "
                        "respond_to_comment ile nazik ve somut yanıt yaz. Makalenin geneline dokunma.")
                    for r in rows]
    elif stage == "cover":
        jobs = [Job("submission", "cover", "cover",
                    "Hedef dergi için kapak mektubunun gövdesini yaz: get_submission, get_abstract, get_brief, "
                    "get_section_cards (gerekirse Giriş/Sonuç için get_section), get_cover_letter ile sürümü al, "
                    "write_cover_letter ile kaydet.")]
    else:
        raise ValueError(f"Bilinmeyen aşama: {stage}")
    return jobs


# ───────────── Çalıştırma ─────────────

def _claude() -> str:
    exe = shutil.which("claude")
    if not exe:
        raise SystemExit("claude CLI bulunamadı (PATH).")
    return exe


# Görev türüne göre `claude --effort` (rolün varsayılanını geçersiz kılar): küçük yama ve mektubu maddelere ayırma
# derin düşünme gerektirmez.
EFFORT_BY_KIND = {"revise": "medium", "respond_parse": "low"}


def effort_for(job: Job) -> str | None:
    if ROLES[job.role]["model"] == "haiku":
        return None
    return EFFORT_BY_KIND.get(job.kind) or ROLES[job.role].get("effort")


def mcp_config_for(job: Job) -> Path:
    """Rolün config'i; rol bu görev türü için ayrı (kısa) talimat tanımlıyorsa sunucuya --task ekleyen türev config.
    claude.CMD üzerinden satır içi JSON güvenle aktarılamadığı için türev dosyaya yazılır (roles/.gorev/)."""
    cfg = (ROOT / "roles" / f"{job.role}.json").resolve()
    if job.kind not in ROLES[job.role].get("task_instructions", {}) or not cfg.exists():
        return cfg
    data = json.loads(cfg.read_text(encoding="utf-8"))
    srv = data["mcpServers"]["makale"]
    srv["args"] = [*srv["args"], "--task", job.kind]
    out = cfg.parent / ".gorev" / f"{job.role}-{job.kind}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def command_for(job: Job, budget_usd: float | None) -> list[str]:
    cfg = mcp_config_for(job)
    full_prompt = (f"Görev #{job.task_id} ({job.kind}). {job.prompt} "
                   f"Bitirince submit_result({job.task_id}, '<1-3 cümle özet>') çağır.")
    cmd = [_claude(), "-p", full_prompt,
           "--mcp-config", str(cfg), "--strict-mcp-config",
           "--model", ROLES[job.role]["model"],
           "--output-format", "json"]
    if effort := effort_for(job):
        cmd += ["--effort", effort]
    builtin = ROLES[job.role].get("builtin_tools", [])
    if builtin:
        # Mühendis: yalnızca dosya araçları; kabuk/web yok. Çalışma dizini uygulama/ (bkz. _proc_kwargs).
        # Yazma izni yalnızca çalışma dizini içinde (./**); dontAsk izinli olmayan her şeyi sormadan reddeder,
        # böylece bulgular/ ya da veritabanı dosyasına doğrudan yazılamaz.
        allowed = [f"{t}(./**)" if t in ("Edit", "Write") else t for t in builtin]
        cmd += ["--tools", ",".join(builtin), "--allowedTools", "mcp__makale", *allowed,
                "--permission-mode", "dontAsk"]
    else:
        cmd += ["--tools", "",                    # yerleşik araçlar kapalı
                "--allowedTools", "mcp__makale"]  # sadece kendi MCP araçları
    if budget_usd:
        cmd += ["--max-budget-usd", str(budget_usd)]
    return cmd


def _proc_kwargs(con: sqlite3.Connection, job: Job) -> dict:
    """Mühendis oturumu uygulama/ klasöründe, uzun koşuları bekleyebilecek MCP zaman aşımıyla açılır."""
    if not ROLES[job.role].get("builtin_tools"):
        return {}
    import os
    from . import uygulama
    d = uygulama.ensure_app_dir(con)
    ms = (uygulama.MAX_TIMEOUT + 300) * 1000
    return {"cwd": str(d), "env": dict(os.environ, MCP_TOOL_TIMEOUT=str(ms))}


def _enqueue(con: sqlite3.Connection, job: Job) -> bool:
    """Görevi aç ve orkestratör adına 'claimed' yap (ajan claim için tur harcamasın).
    Üstlenilecek görev artık açık değilse (başkası aldı/kapattı) False döner: oturum açılmaz."""
    with tx(con):
        if job.task_id:  # var olan açık görevi üstlen
            cur = con.execute("UPDATE tasks SET status='claimed', claimed_by='orchestrator', updated=datetime('now') "
                              "WHERE id=? AND status='open'", (job.task_id,))
            return cur.rowcount == 1
        cur = con.execute(
            "INSERT INTO tasks(role, kind, payload, status, claimed_by) VALUES(?,?,?, 'claimed', 'orchestrator')",
            (job.role, job.kind, job.payload),
        )
        job.task_id = cur.lastrowid
        return True


def session_tokens(out: dict) -> tuple:
    """`claude -p --output-format json` sonucundan (girdi, çıktı, önbellekten okunan, önbelleğe yazılan, tur)."""
    u = out.get("usage") or {}
    return (u.get("input_tokens"), u.get("output_tokens"), u.get("cache_read_input_tokens"),
            u.get("cache_creation_input_tokens"), out.get("num_turns"))


def _run_one(con: sqlite3.Connection, job: Job, budget_usd: float | None) -> str:
    proc = subprocess.run(command_for(job, budget_usd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **_proc_kwargs(con, job))
    cost = None
    summary = proc.stderr.strip()[-300:]
    tok = session_tokens({})
    try:
        out = json.loads(proc.stdout)
        cost = out.get("total_cost_usd")
        summary = str(out.get("result", ""))[:300]
        tok = session_tokens(out)
    except (json.JSONDecodeError, AttributeError):
        pass
    with tx(con):
        con.execute("INSERT INTO usage(role, tool, in_chars, out_chars, cost_usd, in_tok, out_tok, cache_read, "
                    "cache_write, turns) VALUES(?,?,0,0,?,?,?,?,?,?)",
                    (job.role, f"session:{job.kind}", cost, *tok))
        row = con.execute("SELECT status FROM tasks WHERE id=?", (job.task_id,)).fetchone()
        if row and row["status"] != "done":
            # Orkestratörün kendi görevleri her aşamada veritabanı durumundan yeniden planlanır: bitmeyen görev
            # 'failed' olur (yeniden açılırsa bir sonraki aşamada aynı iş iki kez yapılır). Başka bir rolün
            # açtığı görev ise başka kimse planlamadığı için yeniden 'open' olur.
            status = "open" if job.adopted else "failed"
            con.execute("UPDATE tasks SET status=?, claimed_by=NULL, result=? WHERE id=?",
                        (status, f"ajan bitirmedi (exit {proc.returncode}): {summary}", job.task_id))
    return f"#{job.task_id} {job.role}/{job.kind} {job.payload}: exit {proc.returncode}" + (
        f", ${cost:.4f}" if cost else "") + (f", {tok[4]} tur" if tok[4] else "")


def _exp_phase(con: sqlite3.Connection) -> str:
    from . import deney
    return deney.advance(con) if get_meta(con, "exp_phase") else ""


def _run_main(con: sqlite3.Connection, dry_run: bool) -> tuple[list[str], list[Job]]:
    """Ana eğitimi orkestratör SÜRESİZ çalıştırır: ajan oturumu MCP araç zaman aşımına takılır, eğitim ise saatler
    sürebilir. Betik ve argümanlar aynı kodla geçen pilottan alınır. Bitince mühendis yalnızca çıktıları kontrol
    edip başlık verir; başarısızsa kullanıcı karar verir."""
    from . import deney, uygulama
    pilot = deney.pilot_ok_current(con)
    if pilot is None:
        return [f"[experiment] Ana eğitim için bu kodla başarılı duman testi + pilot yok. Sonraki adım: "
                f"{deney.next_step(con)}"], []
    args = json.loads(pilot["args"] or "[]")
    cmd = " ".join([pilot["script"], *args])
    if dry_run:
        return [f"[dry-run] orkestratör: ana eğitim '{cmd}' (süre sınırı yok; önce cihaz sorulur: "
                f"{uygulama.devices_text(con)}); bitince engineer çıktıları kontrol edip başlık verir"], []
    # Paylaşımlı makine: cihazı (GPU/CPU, hangi GPU'lar, işçi/çekirdek) her ana eğitimden önce kullanıcı seçer.
    if sys.stdin is not None and sys.stdin.isatty():
        print(f"[experiment] Cihazlar: {uygulama.prompt_devices(con)}", flush=True)
    elif not uygulama.devices(con)["chosen"]:
        return ["[experiment] Ana eğitimden önce cihazı seçin (paylaşımlı makine): makale app gpu 0,3 "
                "--gpu-workers 2 --cpu-workers 4 --cpu-threads 4 (yalnız CPU: makale app gpu cpu --cpu-workers 4); "
                "ya da makale auto'yu terminalde çalıştırın, size sorulur."], []
    print(f"[experiment] Ana eğitim başladı: {cmd} — süre sınırı yok, bitince kaldığı yerden devam edilir. İlerleme: "
          f"makale app runs; günlük: {uygulama.app_dir(con) / uygulama.RUNS_DIR}/<K-xxxx>/kosu.log", flush=True)
    r = uygulama.run_script(con, pilot["script"], args, "ana eğitim (orkestratör, süresiz)", by_role="orchestrator",
                            mode="main", unlimited=True)
    if r["status"] != "ok":
        return [f"[experiment] Ana eğitim {r['id']} başarısız ({r['status']}, çıkış {r['exit']}, {r['seconds']} sn); "
                f"çıktılar bulgulara aktarılmadı. Günlüğe bakıp düzeltin, sonra: makale auto.\n"
                + r["log_tail"][-1500:]], []
    outs = [o for o in r["outputs"] if not o.startswith(uygulama.RUN_LOG_SUBDIR)]
    return ([f"[experiment] Ana eğitim {r['id']} bitti ({r['seconds']} sn); bulgulara aktarılan: "
             + (", ".join(outs) or "(yok)")],
            [Job("engineer", "main", r["id"], _p_exp_main(r["id"], outs))])


def experiment_blockers(con: sqlite3.Connection) -> list[str]:
    """Deney hattı konu → plan → literatür → boşluk sırasına bağlıdır: tasarım bunlar olmadan başlamaz."""
    from . import deney, uygulama
    out = []
    if not con.execute("SELECT 1 FROM sections LIMIT 1").fetchone():
        out.append("ana hat yok (planlayıcı: set_outline)")
    if not (get_meta(con, "brief") or "").strip():
        out.append("brief yok (planlayıcı: set_brief)")
    if not con.execute("SELECT 1 FROM notes WHERE verified=1 LIMIT 1").fetchone():
        out.append("doğrulanmış literatür notu yok; araştırma boşluğu notlara dayanır (makale run research --go)")
    gorev = uygulama.ensure_app_dir(con) / "GOREV.md"
    amac = deney._sections(gorev.read_text(encoding="utf-8", errors="replace")).get("Amaç", "")
    has_request = con.execute("SELECT 1 FROM tasks WHERE role='engineer' AND status='open' LIMIT 1").fetchone()
    if len(amac) < 20 and not has_request:
        out.append(f"uygulama konusu yok: {gorev} içindeki 'Amaç' bölümünü doldurun "
                   "(ya da planlayıcı request_experiment ile deney planı iletsin)")
    return out


def copyedit_allowed(con: sqlite3.Connection) -> bool:
    """Dil düzeltimi içerik kesinleşince yapılır: son editör kararı 'kabul' olmalı."""
    row = con.execute("SELECT decision FROM decisions ORDER BY round DESC LIMIT 1").fetchone()
    return bool(row and row["decision"] == "kabul")


def run_stage(con: sqlite3.Connection, stage: str, parallel: int = 3, dry_run: bool = True,
              budget_usd: float | None = 1.0, force: bool = False) -> list[str]:
    lit = stage in ("plan", "research")
    if stage in ("plan", "research", "write") and citation.missing_settings(con, literature=lit):
        return [f"[{stage}] Önce kullanıcı seçmeli: "
                f"{', '.join(citation.missing_settings(con, literature=lit))}. "
                "Planlama, tarama ve yazım bu seçimlere göre yapılır."]
    from . import results, uygulama
    uygulama.sync_app(con)  # uygulama kodu Yöntem için okunabilir kalsın
    rep = results.sync_fixed(con)  # bulgular/ değiştiyse ajanlar güncel hâlini görsün
    if rep is not None:
        print(f"[bulgular] klasör değişmiş, yeniden içe aktarıldı: {len(rep['tables'])} tablo, "
              f"{len(rep['figures'])} şekil, {len(rep['code'])} kod, {len(rep['text'])} çıktı"
              + (f"; BAŞLIK GEREKLİ: {', '.join(rep['missing_captions'])}" if rep["missing_captions"] else ""))
    if stage == "write" and not force:
        from . import deney
        if deney.pipeline_active(con):
            deney.advance(con)
        if deney.pipeline_active(con):
            return [f"[write] Deney hattı bitmedi (aşama: {deney.phase(con)}); bulgular ana eğitimden sonra gelir. "
                    f"Sonraki adım: {deney.next_step(con)} (ya da --force)."]
    if stage == "write" and not force:
        from . import articletype
        p = articletype.profile(con)
        has_results = con.execute("SELECT 1 FROM sections WHERE kind='results' LIMIT 1").fetchone()
        if p and p["data"] and has_results and not tools.has_user_data():
            return [f"[write] {p['name']}: bulgular yalnızca sabit bulgu klasöründen okunur, ama klasörde tablo, "
                    f"şekil ya da çıktı dosyası yok: {results.ensure_fixed_dir(con)}. Analiz kodunuzu ve "
                    "sonuçlarınızı oraya koyun (ya da --force)."]
    rnd = int(get_meta(con, "round", "1"))
    decided = con.execute("SELECT decision FROM decisions WHERE round=?", (rnd,)).fetchone()
    n_reviews = con.execute("SELECT COUNT(DISTINCT reviewer) AS n FROM reviews WHERE round=?", (rnd,)).fetchone()["n"]
    if stage == "review" and not force and decided:
        # Revizyon kararı turu artırır; bu turda karar varsa 'kabul' ya da 'ret' verilmiştir: süreç bitti.
        return [f"[review] Tur {rnd} için editör kararı zaten verildi ('{decided['decision']}'); yeni hakem turu "
                "açılmaz. Yine de çalıştırmak için --force."]
    if stage == "review" and not force:
        from . import xref
        errs = [f for f in xref.analyze(con) if f.severity == "error"]
        if errs:
            return [f"[review] Şekil/tablo/denklem kontrolünde {len(errs)} hata var; hakemlere gönderilmedi "
                    "(yapısal hataya hakem token'ı harcanmasın). 'makale check' ile gör, düzelt ya da --force."] + \
                   [f"  {e.label}: {e.detail}" for e in errs[:10]]
    if stage == "decide" and not force and n_reviews < 2:
        return [f"[decide] Tur {rnd} için {n_reviews}/2 hakem raporu var; editör iki rapor gelmeden karar veremez. "
                "Önce: makale run review --go (ya da --force)."]
    if stage == "revise" and not force and n_reviews and not decided:
        # Hakem sorunları editör kararından önce yazara gitmez: editör gereksizleri dismiss_issue ile eler.
        return [f"[revise] Tur {rnd} hakem raporları editör kararını bekliyor; reddedilecek talepler için yazar "
                "token'ı harcanmasın. Önce: makale run decide --go (ya da --force)."]
    if stage == "abstract" and not force:
        if not copyedit_allowed(con):
            return ["[abstract] Özet EN SON yazılır: son editör kararı 'kabul' değil (içerik hâlâ değişebilir). "
                    "Yine de çalıştırmak için --force."]
        blockers = tools._abstract_blockers()
        if not get_meta(con, "abstract_words"):
            blockers.append("özet kelime sayısını seçin: makale abstract --words N")
        if not get_meta(con, "keywords_range"):
            blockers.append("anahtar kelime sayısını seçin: makale abstract --keywords 3-5")
        if blockers:
            return ["[abstract] Önce: " + "; ".join(blockers)]
    if stage == "cover":
        blockers = []
        if not force and not copyedit_allowed(con):
            blockers.append("son editör kararı 'kabul' değil (ya da --force)")
        if not tools.submission_settings()["journal_chosen"]:
            blockers.append("hedef dergi ve anonimliği seçin: makale submission")
        if tools.abstract_status() != "güncel":
            blockers.append(f"özet {tools.abstract_status()}: run abstract")
        if blockers:
            return ["[cover] Önce: " + "; ".join(blockers)]
    if stage == "copyedit" and not force and not copyedit_allowed(con):
        return ["[copyedit] Son editör kararı 'kabul' değil; içerik değişecekken dil düzeltimi token israfıdır. "
                "Yine de çalıştırmak için --force."]
    if stage == "copyedit" and not force and tools.abstract_status() != "güncel":
        return [f"[copyedit] Özet {tools.abstract_status()}: önce 'run abstract' (özet de düzeltilecek). "
                "Yine de çalıştırmak için --force."]
    if stage == "review":
        # Turun sürümü bir kez sabitlenir: hakemlerden biri raporunu gönderdiyse (diğerinin oturumu yeniden
        # açılıyorsa) yeni sürüm üretilmez; aksi hâlde iki hakem farklı metinleri değerlendirmiş olurdu.
        if not dry_run and not n_reviews:
            v, _, warnings = assemble.snapshot(con)
            with tx(con):  # bu turun hakemlerinin okuduğu sürüm (sonraki turun diff'i buradan alınır)
                set_meta(con, f"review_version:{get_meta(con, 'round', '1')}", str(v))
            print(f"Makale sürüm {v} birleştirildi. Uyarılar: {warnings or 'yok'}")
    if stage in ("respond", "revise", "write") and not force:
        pending = con.execute("SELECT id, payload FROM tasks WHERE role='engineer' AND status IN ('open','claimed') "
                              "ORDER BY id").fetchall()
        if pending:
            return [f"[{stage}] Bekleyen {len(pending)} deney isteği var; sonuçlar gelmeden metin yazmak token "
                    "israfıdır. Önce: makale run experiment --go (ya da --force)."] + \
                   [f"  #{t['id']} {t['payload'][:120]}" for t in pending]
    if stage == "experiment" and not force:
        from . import deney
        if deney.phase(con) == "design":
            blockers = experiment_blockers(con)
            if blockers:
                return ["[experiment] Deney tasarımı konu, plan ve literatürden sonra yapılır. Önce: "
                        + "; ".join(blockers) + " (ya da --force)."]
    if stage == "respond":
        if not get_meta(con, "resp_round"):
            return ["[respond] Önce kullanıcı karar mektubunu yüklemeli: makale response start <karar.docx|pdf>"]
        parallel = 1  # aynı bölüme farklı maddelerden yama gelebilir: sırayla
    main_lines: list[str] = []
    if stage == "experiment" and _exp_phase(con) == "main":
        main_lines, jobs = _run_main(con, dry_run)
        if not jobs:
            return main_lines
    else:
        jobs = plan_stage(con, stage)
    if not jobs:
        return [f"[{stage}] yapılacak iş yok"]
    guide = active_guidance(con, stage)
    if guide:  # kullanıcının bu aşama için bıraktığı yönlendirme her oturumun talimatına eklenir
        for j in jobs:
            j.prompt += guidance_text(guide)
    if stage == "experiment":
        # Yalnızca kod incelemesinde iki hakem paralel çalışır. Mühendis görevleri (hat bittikten sonra birden
        # çok deney isteği olabilir) aynı uygulama/ klasöründe dosya yazıp betik çalıştırdığı için sırayla.
        parallel = 1 if any(j.role == "engineer" for j in jobs) else 2
    if dry_run:
        out = []
        for j in jobs:
            j.task_id = 0
            out.append(f"[dry-run] {j.role} ({ROLES[j.role]['model']}): {j.prompt}")
        return out
    if stage == "experiment":
        with tx(con):  # hat başladı: yazım ana eğitime kadar bekler
            if not get_meta(con, "exp_phase"):
                set_meta(con, "exp_phase", "design")
                set_meta(con, "exp_cycle", "1")
    jobs = [j for j in jobs if _enqueue(con, j)]
    if not jobs:
        return [f"[{stage}] üstlenilecek görevler artık açık değil; yapılacak iş yok"]
    once = [g["id"] for g in guide if g["once"]]
    if once:  # tek seferlik yönlendirme bu çalıştırmada kullanıldı
        with tx(con):
            con.executemany("UPDATE guidance SET active=0, used=datetime('now') WHERE id=?", [(i,) for i in once])
    with ThreadPoolExecutor(max_workers=parallel) as ex:
        done = list(ex.map(lambda j: _run_one(con, j, budget_usd), jobs))
    if stage == "experiment":
        from . import deney
        ph = deney.advance(con)
        done = main_lines + done
        done.append(f"[experiment] aşama: {ph}, hakem turu {deney.cycle(con)}/{deney.MAX_CYCLES}. "
                    f"Sonraki adım: {deney.next_step(con)}")
    if stage == "respond" and jobs[0].kind == "respond_parse":  # maddeler ayıklandı: yanıtlamaya geç
        rest = plan_stage(con, "respond")
        if rest and rest[0].kind == "respond":
            done += [_run_one(con, j, budget_usd) for j in rest if _enqueue(con, j)]
    return done
