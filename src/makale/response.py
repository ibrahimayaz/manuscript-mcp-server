"""Hakeme cevap: dergiden gelen karar mektubundaki hakem isteklerine göre makaleyi revize etme.

    makale response start karar.docx|pdf|txt   → "vurgulanmış manuscript istiyor musunuz?" sorulur;
                                                o anki makale TEMEL sürüm olarak saklanır (export/<yayıncı>/
                                                altındaki, hakeme gönderilmiş manuscript ile aynıdır)
    makale run respond --go                    → 'responder' rolü: (1) mektuptan maddeleri birebir ayıklar,
                                                (2) her madde için yalnızca istenen yeri yamayla değiştirir ve
                                                nazik bir yanıt yazar
    makale response export                     → export/<yayıncı>/revizyon_<n>/:
                                                  manuscript.*                revize makale (yayıncı şablonuyla)
                                                  highlighted_manuscript.*    değişiklikler sarı vurgulu (istendiyse)
                                                  response_to_reviewers.*     madde madde yanıt mektubu

YALNIZCA İSTENEN YER DEĞİŞİR: makale metnine tek yazma yolu revise_for_comment'tir. Her yama bir hakem
maddesine bağlıdır, küçük olmak zorundadır (değişmeyen uzun bağlam taşıyamaz) ve kayda geçer. Bölümü baştan
yazma, dil düzeltimi ya da özet/öne çıkanları yeniden yazma bu rolde yoktur.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

from . import checks, citation
from .db import get_meta, set_meta, tx

ACTIONS = ("revised", "clarified", "declined")
MAX_OLD_CHARS = 700         # bir yamanın değiştirdiği metin parçası
MAX_CONTEXT_CHARS = 120     # old/new arasında değişmeden kalan baş + son kısım (bağlam) üst sınırı
MAX_SECTION_SHARE = 0.35    # bir maddenin bir bölümde değiştirebileceği en fazla pay (karakter)
MIN_RESPONSE_WORDS = 8

# Nazik olmayan, küçümseyen ya da savunmacı ifadeler (yanıt reddedilir)
RUDE = ("yanlış anlamış", "anlamamış", "hakem yanılıyor", "hakemin hatası", "saçma", "gereksiz bir", "zaten belirtilmişti",
        "zaten yazılmıştı", "dikkatle okunsaydı", "dikkatli okunursa", "açıkça görül", "elbette", "tabii ki",
        "katılmıyoruz", "kabul edilemez", "ilgisiz", "misunderstood", "misunderstanding", "the reviewer is wrong",
        "reviewer failed", "obviously", "clearly", "of course", "as already stated", "as we already", "irrelevant",
        "nonsense", "we disagree", "careful reading", "simply wrong", "not our fault", "unreasonable")
RESPECTFUL = ("saygı", "anlayış", "takdir", "değerli", "teşekkür", "respectfully", "appreciate", "understand",
              "thank", "grateful", "valuable")
CHANGE_CLAIMS = ("revize", "revised", "güncelle", "updated", "eklendi", "ekledik", "added", "değiştir", "changed",
                 "çıkarıldı", "removed", "deleted", "rewritten", "yeniden yaz", "düzeltildi", "düzelttik", "corrected")

_LETTER_LABELS = {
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


# ───────────── Başlatma (kullanıcı) ─────────────

def letter_text(path: str | Path) -> str:
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"Dosya yok: {p}")
    ext = p.suffix.lower()
    if ext == ".pdf":
        from .ingest import pdf_pages
        text = "\n\n".join(pdf_pages(p))
    elif ext in (".docx", ".odt", ".rtf", ".html", ".htm"):
        pandoc = shutil.which("pandoc")
        if not pandoc:
            raise ValueError("Word dosyasını okumak için Pandoc gerekli.")
        r = subprocess.run([pandoc, str(p), "-t", "plain", "--wrap=none"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise ValueError(f"Dosya okunamadı: {r.stderr.strip()[-300:]}")
        text = r.stdout
    elif ext in (".txt", ".md"):
        text = p.read_text(encoding="utf-8", errors="replace")
    else:
        raise ValueError("Desteklenen biçimler: .docx, .pdf, .txt, .md")
    text = text.replace("\r\n", "\n").strip()
    if len(text.split()) < 20:
        raise ValueError("Mektuptan metin çıkarılamadı (taranmış PDF olabilir: metni .txt olarak verin).")
    return text


def baseline_snapshot(con: sqlite3.Connection) -> dict:
    from . import tools
    return {"sections": {r["id"]: r["text"] for r in con.execute("SELECT id, text FROM sections ORDER BY ord")},
            "abstract": get_meta(con, "abstract"),
            "abstract_current": tools.abstract_status() == "güncel",
            "highlights_current": tools.highlights_status() == "güncel"}


def start(con: sqlite3.Connection, letter_path: str | Path, highlight: bool, out_root: str | Path = "export",
          restart: bool = False) -> str:
    pub = get_meta(con, "submit_publisher")
    if not pub:
        raise ValueError("Hedef dergi/yayıncı seçilmemiş: makale önce 'makale export' ile gönderilmiş olmalı.")
    prev = Path(out_root) / pub
    if not any((prev / f"manuscript.{e}").is_file() for e in ("docx", "tex", "pdf")):
        raise ValueError(f"Hakeme gönderilen manuscript bulunamadı: {prev}/manuscript.* (önce 'makale export').")
    active = get_meta(con, "resp_round")
    exported = get_meta(con, "resp_exported") == "1"
    if active and not exported and not restart:
        n = con.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=?", (int(active),)).fetchone()["n"]
        raise ValueError(f"{active}. revizyon turu açık ({n} madde) ve henüz export edilmedi. Aynı turu yeni "
                         "mektupla baştan başlatmak için --restart.")
    text = letter_text(letter_path)
    same = bool(active) and restart and not exported
    rnd = int(active) if same else int(active or 0) + 1
    with tx(con):
        if same:
            ids = [r["id"] for r in con.execute("SELECT id FROM rev_comments WHERE round=?", (rnd,))]
            if ids and con.execute(f"SELECT 1 FROM rev_changes WHERE comment_id IN ({','.join('?' * len(ids))}) "
                                   "LIMIT 1", ids).fetchone():
                raise ValueError("Bu turda makalede değişiklik yapılmış; baştan başlatmak değişiklikleri kaybettirir. "
                                 "Önce 'makale response export' ile turu kapatın.")
            con.execute("DELETE FROM rev_comments WHERE round=?", (rnd,))
        set_meta(con, "resp_round", str(rnd))
        set_meta(con, "resp_exported", "0")
        set_meta(con, "resp_letter", text)
        set_meta(con, "resp_letter_file", str(Path(letter_path).resolve()))
        set_meta(con, "resp_highlight", "1" if highlight else "0")
        set_meta(con, "resp_baseline", json.dumps(baseline_snapshot(con), ensure_ascii=False))
    return (f"{rnd}. revizyon turu başladı: {len(text.split())} kelimelik karar mektubu okundu. "
            f"Vurgulanmış manuscript: {'EVET' if highlight else 'hayır'}. Temel sürüm: {prev}. "
            "Sıradaki adım: makale run respond --go")


def _round(con: sqlite3.Connection) -> int:
    r = get_meta(con, "resp_round")
    if not r:
        raise ValueError("Açık revizyon turu yok: kullanıcı 'makale response start <karar mektubu>' çalıştırmalı.")
    return int(r)


def _baseline(con: sqlite3.Connection) -> dict:
    return json.loads(get_meta(con, "resp_baseline", "{}") or "{}")


# ───────────── Ajan araçları (responder) ─────────────

def get_decision_letter(con: sqlite3.Connection) -> str:
    rnd = _round(con)
    return f"[{rnd}. revizyon turu]\n\n" + get_meta(con, "resp_letter")


def add_reviewer_comment(con: sqlite3.Connection, reviewer: str, text: str) -> str:
    rnd = _round(con)
    reviewer = " ".join(reviewer.split())
    m = re.fullmatch(r"(?i)(?:reviewer|referee|hakem)\s*#?\s*(\d+)", reviewer)
    if m:
        reviewer, prefix = f"Reviewer {m.group(1)}", f"R{m.group(1)}"
    elif re.fullmatch(r"(?i)(?:editor|editör|associate editor|academic editor|handling editor)", reviewer):
        reviewer, prefix = "Editor", "E"
    else:
        raise ValueError("reviewer: 'Editor' ya da 'Reviewer N' (ör. 'Reviewer 2')")
    if len(text.split()) < 3:
        raise ValueError("Madde çok kısa: mektuptaki ilgili cümle(ler)i tam kopyala.")
    if not checks.quote_found(text, get_meta(con, "resp_letter")):
        raise ValueError("Madde metni mektupta BİREBİR bulunamadı: get_decision_letter'dan aynen kopyala "
                         "(madde numarasını/işaretini dışarıda bırakabilirsin).")
    if any(checks.normalize(text) == checks.normalize(r["text"])
           for r in con.execute("SELECT text FROM rev_comments WHERE round=?", (rnd,))):
        raise ValueError("Bu madde zaten eklendi.")
    with tx(con):
        k = con.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=? AND reviewer=?",
                        (rnd, reviewer)).fetchone()["n"] + 1
        ord_ = con.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=?", (rnd,)).fetchone()["n"] + 1
        cid = f"{prefix}.{k}" if rnd == 1 else f"{rnd}:{prefix}.{k}"
        con.execute("INSERT INTO rev_comments(id, round, reviewer, ord, text) VALUES(?,?,?,?,?)",
                    (cid, rnd, reviewer, ord_, text.strip()))
    return f"ok {cid} ({reviewer})"


def list_reviewer_comments(con: sqlite3.Connection, status: str | None = None) -> str:
    rnd = _round(con)
    q, args = "SELECT * FROM rev_comments WHERE round=?", [rnd]
    if status:
        q += " AND status=?"
        args.append(status)
    rows = con.execute(q + " ORDER BY ord", args).fetchall()
    out = []
    for r in rows:
        ch = con.execute("SELECT target, COUNT(*) AS n FROM rev_changes WHERE comment_id=? GROUP BY target",
                         (r["id"],)).fetchall()
        where = ", ".join(f"{c['target']}×{c['n']}" for c in ch) or "-"
        out.append(f"{r['id']} [{r['reviewer']}] {r['status']}"
                   + (f"/{r['action']}" if r["action"] else "") + f" | değişiklik: {where}\n  “{r['text']}”"
                   + (f"\n  YANIT: {r['response']}" if r["response"] else ""))
    return "\n".join(out) or "(madde yok: get_decision_letter oku ve add_reviewer_comment ile maddeleri ayıkla)"


def _comment(con: sqlite3.Connection, cid: str) -> sqlite3.Row:
    rnd = _round(con)
    r = con.execute("SELECT * FROM rev_comments WHERE id=? AND round=?", (cid, rnd)).fetchone()
    if not r:
        raise ValueError(f"Bu turda madde yok: {cid} (list_reviewer_comments).")
    return r


def _check_patch(old: str, new: str, i: int) -> None:
    if not old.strip():
        raise ValueError(f"Yama {i}: 'old' boş olamaz (eklenecek yerin hemen önündeki kısa ifadeyi 'old' yap).")
    if len(old) > MAX_OLD_CHARS:
        raise ValueError(f"Yama {i}: 'old' {len(old)} karakter (sınır {MAX_OLD_CHARS}). Yalnızca hakemin istediği "
                         "cümle(ler)i değiştir; paragraf ya da bölüm yeniden yazılmaz.")
    pre = len(_common_prefix(old, new))
    suf = len(_common_prefix(old[pre:][::-1], new[pre:][::-1]))
    if old == new:
        raise ValueError(f"Yama {i}: değişiklik yok.")
    if pre + suf > MAX_CONTEXT_CHARS:
        raise ValueError(f"Yama {i}: değişmeyen bağlam {pre + suf} karakter (sınır {MAX_CONTEXT_CHARS}). 'old' "
                         "yalnızca değişen kısmı ve onu tekil yapacak kadar kısa bağlamı içermeli.")


def _common_prefix(a: str, b: str) -> str:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return a[:n]


def revise_for_comment(con: sqlite3.Connection, comment_id: str, target: str, patches: list[dict],
                       expected_version: int | None = None) -> str:
    from . import articletype
    c = _comment(con, comment_id)
    if c["status"] == "answered":
        raise ValueError(f"{comment_id} yanıtlandı; yanıtlanmış maddeye değişiklik eklenemez.")
    if not patches:
        raise ValueError("patches boş.")
    base = _baseline(con)
    if target == "abstract":
        text = get_meta(con, "abstract")
        base_text = base.get("abstract", "")
        cur_v = int(get_meta(con, "abstract_version", "0"))
    else:
        s = con.execute("SELECT * FROM sections WHERE id=?", (target,)).fetchone()
        if not s:
            raise ValueError(f"Bölüm yok: {target} (get_outline). Özet için target='abstract'.")
        text, base_text, cur_v = s["text"], base.get("sections", {}).get(target, ""), s["version"]
    if expected_version is not None and expected_version != cur_v:
        raise ValueError(f"Sürüm çakışması: güncel v{cur_v} (get_section / get_abstract).")
    new_text = text
    for i, p in enumerate(patches):
        old, new = p.get("old", ""), p.get("new", "")
        _check_patch(old, new, i)
        n = new_text.count(old)
        if n != 1:
            raise ValueError(f"Yama {i}: 'old' metinde {n} kez geçiyor (1 olmalı). Hiçbir yama uygulanmadı.")
        new_text = new_text.replace(old, new, 1)
    # Bu maddenin bu hedefteki toplam değişikliği bölümün küçük bir payını aşmamalı
    prev = [(r["old"], r["new"]) for r in con.execute(
        "SELECT old, new FROM rev_changes WHERE comment_id=? AND target=?", (comment_id, target))]
    changed = sum(max(len(o), len(n)) for o, n in prev + [(p["old"], p["new"]) for p in patches])
    ref = max(len(base_text or text), 1)
    if changed > max(MAX_OLD_CHARS, MAX_SECTION_SHARE * ref):
        raise ValueError(f"{comment_id} için '{target}' üzerinde değişiklik çok geniş ({changed} karakter, bölümün "
                         f"%{round(100 * changed / ref)}'i; sınır %{round(100 * MAX_SECTION_SHARE)}). Yalnızca hakemin "
                         "istediği yeri değiştir; makalenin geneli değiştirilmez.")
    if target == "abstract":
        lim = articletype.abstract_rules(con)["max_words"]
        if len(new_text.split()) > lim:
            raise ValueError(f"Özet {len(new_text.split())} kelime olur; sınır {lim}.")
    with tx(con):
        if target == "abstract":
            set_meta(con, "abstract", new_text)
            set_meta(con, "abstract_version", str(cur_v + 1))
        else:
            con.execute("UPDATE sections SET text=?, version=version+1 WHERE id=?", (new_text, target))
        for p in patches:
            con.execute("INSERT INTO rev_changes(comment_id, target, old, new) VALUES(?,?,?,?)",
                        (comment_id, target, p["old"], p["new"]))
    warn = ""
    if target != "abstract":
        found = [f for f in checks.check_text(new_text, _notes(con, new_text)) if f.severity == "error"]
        if found:
            warn = (f"\nUYARI: bölümde {len(found)} kontrol hatası var (run_checks('{target}')); örn. "
                    + "; ".join(f"{f.kind}: {f.detail}" for f in found[:2]))
    return f"ok {comment_id} → {target} v{cur_v + 1}: {len(patches)} yama" + warn


def _notes(con: sqlite3.Connection, text: str) -> dict:
    ids = set(checks.cited_ids(text))
    if not ids:
        return {}
    return {r["id"]: dict(r) for r in con.execute(
        f"SELECT * FROM notes WHERE id IN ({','.join('?' * len(ids))})", list(ids))}


def respond_to_comment(con: sqlite3.Connection, comment_id: str, response: str, action: str) -> str:
    c = _comment(con, comment_id)
    response = response.strip()
    if action not in ACTIONS:
        raise ValueError("action: revised (metin değişti) | clarified (değişiklik gerekmeden açıklandı) | "
                         "declined (gerekçeyle, saygılı biçimde uygulanmadı)")
    n_changes = con.execute("SELECT COUNT(*) AS n FROM rev_changes WHERE comment_id=?",
                            (comment_id,)).fetchone()["n"]
    norm = checks.normalize(response)
    problems = []
    if len(response.split()) < MIN_RESPONSE_WORDS:
        problems.append(f"yanıt çok kısa (en az {MIN_RESPONSE_WORDS} kelime)")
    rude = checks._has(norm, RUDE)
    if rude and not ("we disagree" in rude and "respectfully disagree" in norm):
        problems.append("nazik olmayan/savunmacı ifade: " + ", ".join(rude))
    strong = checks._has(norm, checks.ASSERTIVE)
    if strong:
        problems.append("iddialı ifade: " + ", ".join(strong))
    if checks.cited_ids(response) or checks.DATA_RE.search(response):
        problems.append("yanıtta [N-xxxx] / [D:...] etiketi olmaz (literatürü makalede an, yanıtta bölümü belirt)")
    claims = checks._has(norm, CHANGE_CLAIMS)
    if action == "revised" and not n_changes:
        problems.append("action='revised' ama bu madde için hiç değişiklik yok (önce revise_for_comment)")
    if action != "revised" and n_changes:
        problems.append(f"bu madde için {n_changes} değişiklik kayıtlı; action='revised' olmalı")
    if action != "revised" and claims:
        problems.append("değişiklik yapılmadığı hâlde değişiklik iddiası: " + ", ".join(claims))
    if action == "declined":
        if not checks._has(norm, RESPECTFUL):
            problems.append("uygulanmayan istekte saygılı bir ifade gerekir (ör. 'saygıyla', 'anlayışınız için', "
                            "'respectfully', 'we appreciate')")
        if len(response.split()) < 30:
            problems.append("uygulanmayan istek için gerekçe en az 30 kelime olmalı")
    if problems:
        raise ValueError(f"{comment_id} yanıtı reddedildi: " + "; ".join(problems))
    with tx(con):
        con.execute("UPDATE rev_comments SET response=?, action=?, status='answered' WHERE id=?",
                    (response, action, comment_id))
    warn = "" if checks._has(norm, RESPECTFUL) else "\nUYARI: teşekkür/takdir ifadesi yok; nazik bir giriş ekle"
    left = con.execute("SELECT COUNT(*) AS n FROM rev_comments WHERE round=? AND status='open'",
                       (c["round"],)).fetchone()["n"]
    return f"ok {comment_id}: {action}; açık madde: {left}" + warn


# ───────────── Vurgulu metin ─────────────

_TOK = re.compile(r"\$[^$\n]+\$\S*|\[\[[^\]\n]+\]\]|\[[^\]\n]*\]\S*|@\S+|\S+|\s+")


def _wrap(tokens: list[str]) -> str:
    """Eklenen sözcükleri [ ... ]{.mark} ile sar; satır sonu, başlık ve yerleşim satırları sarılmaz."""
    out, buf = [], []

    def flush():
        if not buf:
            return
        s = "".join(buf)
        lead = s[:len(s) - len(s.lstrip())]
        trail = s[len(s.rstrip()):]
        core = s.strip()
        out.append(lead + (f"[{core}]{{.mark}}" if core else "") + trail)
        buf.clear()

    for t in tokens:
        if "\n" in t:
            flush()
            out.append(t)
        else:
            buf.append(t)
    flush()
    return "".join(out)


def highlight(old: str, new: str) -> str:
    """Yeni metin; eskiye göre eklenen/değişen kısımlar Pandoc .mark ile vurgulu (Word: sarı, LaTeX: \\hl)."""
    a, b = _TOK.findall(old or ""), _TOK.findall(new or "")
    out = []
    for op, _, _, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        seg = b[j1:j2]
        if op in ("insert", "replace") and "".join(seg).strip():
            lines = "".join(seg).split("\n")
            res = []
            for ln in lines:
                if checks.PLACE_RE.fullmatch(ln.strip() or "x") or ln.lstrip().startswith("#") or not ln.strip():
                    res.append(ln)
                else:
                    res.append(_wrap(_TOK.findall(ln)))
            out.append("\n".join(res))
        else:
            out.append("".join(seg))
    return "".join(out)


# ───────────── Çıktılar ─────────────

def response_letter_md(con: sqlite3.Connection, rnd: int) -> str:
    L = citation.lang(con)
    T = _LETTER_LABELS.get(L["key"], _LETTER_LABELS["en"])
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM sections")}
    title = get_meta(con, "title")
    md = f"---\ntitle: {json.dumps(T['title'], ensure_ascii=False)}\nsubtitle: {json.dumps(title, ensure_ascii=False)}" \
         f"\nlang: {json.dumps(L['pandoc'])}\n---\n\n{T['intro']}\n\n"
    rows = con.execute("SELECT * FROM rev_comments WHERE round=? ORDER BY ord", (rnd,)).fetchall()
    order = sorted({r["reviewer"] for r in rows}, key=lambda x: (x != "Editor", x))
    for who in order:
        head = T["editor"] if who == "Editor" else f"{T['reviewer']} {who.split()[-1]}"
        md += f"# {head} {{.unnumbered}}\n\n"
        for k, r in enumerate([x for x in rows if x["reviewer"] == who], 1):
            md += f"**{T['comment']} {k}.** *{r['text'].strip()}*\n\n"
            md += f"**{T['response']}:** {r['response'] or '—'}\n\n"
            targets = [t["target"] for t in con.execute(
                "SELECT DISTINCT target FROM rev_changes WHERE comment_id=? ORDER BY target", (r["id"],))]
            if targets:
                where = "; ".join(T["abstract"] if t == "abstract" else f"{T['section']} {t} ({titles.get(t, '')})"
                                  for t in targets)
                md += f"*{T['changes']}:* {where}\n\n"
            else:
                md += f"*{T['changes']}:* {T['none']}\n\n"
    return md + f"{T['closing']}\n"


def export_revision(con: sqlite3.Connection, formats: list[str], out_root: str | Path = "export",
                    force: bool = False) -> list[str]:
    from . import submission, tools
    from .export import build_sources
    rnd = _round(con)
    open_ = [r["id"] for r in con.execute("SELECT id FROM rev_comments WHERE round=? AND status='open' ORDER BY ord",
                                          (rnd,))]
    if not con.execute("SELECT 1 FROM rev_comments WHERE round=?", (rnd,)).fetchone():
        raise ValueError("Bu turda hakem maddesi yok: önce 'makale run respond --go'.")
    if open_ and not force:
        raise ValueError(f"Yanıtlanmamış madde(ler): {', '.join(open_)}. 'makale run respond --go' ya da --force.")
    journal, pub = get_meta(con, "submit_journal"), get_meta(con, "submit_publisher")
    anonymous = get_meta(con, "submit_anonymous") == "1"
    base = _baseline(con)
    # Hakem istemedikçe özet ve öne çıkanlar değişmez: temelde güncel idiyse güncel sayılır
    body_hash = tools._body_hash()
    with tx(con):
        if base.get("abstract_current"):
            set_meta(con, "abstract_basis", body_hash)
        if base.get("highlights_current"):
            set_meta(con, "highlights_basis", body_hash)
    sub = f"revizyon_{rnd}"
    lines = submission.export_submission(con, formats, out_root, journal, pub, anonymous, subdir=sub)
    out = Path(out_root) / pub / sub
    pandoc = shutil.which("pandoc")
    files = []

    def conv(src: str, stem: str, extra: list[str] | None = None) -> None:
        for fmt in ("docx", "pdf"):
            if fmt == "pdf" and "pdf" not in formats:
                continue
            args = [pandoc, src, *(extra or []), "-o", f"{stem}.{fmt}"]
            if fmt == "pdf":
                args[2:2] = ["--pdf-engine=xelatex", "-V", "geometry:margin=2.5cm"]
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=out)
            files.append(f"{stem}.{fmt}" if r.returncode == 0 else f"{stem}.{fmt}: HATA {r.stderr.strip()[-300:]}")

    if get_meta(con, "resp_highlight") == "1":
        cur = {r["id"]: r["text"] for r in con.execute("SELECT id, text FROM sections")}
        hl = {sid: highlight(base.get("sections", {}).get(sid, ""), t) for sid, t in cur.items()}
        ab = get_meta(con, "abstract")
        ab_hl = highlight(base.get("abstract", ""), ab) if ab and ab != base.get("abstract", "") else None
        data = submission.load_authors(con)
        lab = submission._LABELS.get(citation.lang(con)["key"], submission._LABELS["en"])
        decl = submission._declarations_md(data, lab, tuple(k for k in submission.DECL_KEYS
                                                            if not anonymous or k not in submission.IDENTIFYING))
        md, _, _ = build_sources(con, lambda p: f"figures/{Path(p).name}", section_texts=hl, abstract=ab_hl,
                                 author_block="" if anonymous else submission.author_block_md(data, lab),
                                 declarations=decl)
        (out / "highlighted_manuscript.md").write_text(md, encoding="utf-8")
        csl, _ = submission.ensure_csl(con)
        cite = ["--citeproc", "--bibliography", "references.bib"] + (["--csl", str(Path(csl).resolve())] if csl else [])
        tpl_root = Path(con.execute("PRAGMA database_list").fetchone()["file"]).parent / "templates"
        ref = next((p for p in (tpl_root / pub / "reference.docx", tpl_root / "reference.docx") if p.is_file()), None)
        conv("highlighted_manuscript.md", "highlighted_manuscript",
             cite + (["--reference-doc", str(ref.resolve())] if ref else []))
    (out / "response_to_reviewers.md").write_text(response_letter_md(con, rnd), encoding="utf-8")
    conv("response_to_reviewers.md", "response_to_reviewers")
    untouched = [sid for sid, t in base.get("sections", {}).items()
                 if t == con.execute("SELECT text FROM sections WHERE id=?", (sid,)).fetchone()["text"]]
    changed = sorted(set(base.get("sections", {})) - set(untouched))
    with tx(con):
        set_meta(con, "resp_exported", "1")
    head = (f"{rnd}. revizyon paketi → {out}\n  değişen bölümler: {', '.join(changed) or '-'}; "
            f"değişmeyen: {len(untouched)}")
    return [head, *[f"  {f}" for f in files], *lines]
