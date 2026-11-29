"""Yeni/değiştirilmiş yayıncı şablonunu GERÇEK projeye dokunmadan dener.

    .venv\\Scripts\\python .claude\\skills\\dergi-sablonu-ekle\\scripts\\dene_export.py <yayıncı> "<Dergi Adı>" [--cikti KLASÖR]

- data/makale.db geçici bir klasöre kopyalanır (set_choices kullanıcının seçimlerini değiştirmesin diye).
- Örnek yazarlar.json yazılır (Türkçe karakter, kesme işareti, & ve iki kurum içerir).
- Hem İSİMLİ hem ANONİM paket üretilir (latex + pdf); sonuç satırları, PDF durumu ve chktex özeti yazdırılır.
- data/templates/<yayıncı>/ varsa kopyaya da taşınır, böylece sınıf dosyası bulunur.
Çıkış kodu: isimli ya da anonim .tex üretilemezse 1.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]          # proje kökü
sys.path.insert(0, str(ROOT / "src"))

from makale import submission, tools  # noqa: E402
from makale.db import connect  # noqa: E402

AUTHORS = {
    "authors": [
        {"name": "Ayşe Yılmaz", "affiliations": [1, 2], "email": "ayse@uni.edu.tr",
         "orcid": "0000-0001-2345-6789", "corresponding": True},
        {"name": "John O'Brien", "affiliations": [2], "email": "john@ex.ac.uk", "orcid": ""},
    ],
    "affiliations": ["Department of Psychology, Bitlis Eren University, Bitlis, Türkiye",
                     "School of Education & Training, Example University, London, UK"],
    "running_title": "Kısa başlık",
    "funding": "Grant 123 & Co.", "conflicts": "None.", "acknowledgements": "We thank İsmail Çağlar.",
    "author_contributions": "AY designed the study.", "data_availability": "On request.", "ethics": "",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("publisher")
    ap.add_argument("journal")
    ap.add_argument("--cikti", help="Çıktı klasörü (varsayılan: geçici klasör, silinmez)")
    a = ap.parse_args()
    if a.publisher not in submission.PUBLISHERS:
        print(f"Bilinmeyen yayıncı: {a.publisher}. Kayıtlı: {', '.join(submission.PUBLISHERS)}")
        return 1
    src_db = ROOT / "data" / "makale.db"
    if not src_db.is_file():
        print(f"{src_db} yok: önce bir proje veritabanı gerekli.")
        return 1

    work = Path(a.cikti).resolve() if a.cikti else Path(tempfile.mkdtemp(prefix="dergi_sablon_"))
    (work / "data").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_db, work / "data" / "makale.db")
    for sub in ("csl", "datasets"):
        if (ROOT / "data" / sub).is_dir():
            shutil.copytree(ROOT / "data" / sub, work / "data" / sub, dirs_exist_ok=True)
    tpl = ROOT / "data" / "templates" / a.publisher
    if tpl.is_dir():
        shutil.copytree(tpl, work / "data" / "templates" / a.publisher, dirs_exist_ok=True)
    (work / "yazarlar.json").write_text(json.dumps(AUTHORS, ensure_ascii=False, indent=2), encoding="utf-8")

    con = connect(work / "data" / "makale.db")
    tools.bind(con, "admin")
    ok = True
    for label, anon in (("isimli", False), ("anonim", True)):
        out_root = work / f"export_{label}"
        print(f"\n=== {label.upper()} → {out_root / a.publisher}")
        try:
            lines = submission.export_submission(con, ["latex", "pdf"], out_root, a.journal, a.publisher, anon)
        except Exception as e:  # noqa: BLE001
            print(f"HATA: {type(e).__name__}: {e}")
            ok = False
            continue
        print("\n".join(lines))
        tex = out_root / a.publisher / "manuscript.tex"
        if not tex.is_file():
            ok = False
            continue
        body = tex.read_text(encoding="utf-8")
        if anon:
            leaks = [s for s in ("Yılmaz", "O'Brien", "ayse@", "Bitlis Eren") if s in body]
            if leaks:
                print(f"ANONİMLİK İHLALİ: {leaks}")
                ok = False
        else:
            missing = [s for s in ("Yılmaz", "O'Brien", "ayse@uni.edu.tr", "Bitlis Eren", "Education \\& Training")
                       if s not in body]
            if missing:
                print(f"İsimli .tex içinde eksik: {missing}")
        chk = shutil.which("chktex")
        if chk:
            r = subprocess.run([chk, "-q", "-n1", "-n2", "-n8", "-n24", "-n36", "manuscript.tex"],
                               cwd=tex.parent, capture_output=True, text=True, encoding="utf-8", errors="replace")
            warns = [ln for ln in r.stdout.splitlines() if ln.startswith(("Warning", "Error"))]
            print(f"chktex: {len(warns)} uyarı" + "".join(f"\n  {w}" for w in warns[:8]))
    print(f"\nÇalışma klasörü: {work}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
