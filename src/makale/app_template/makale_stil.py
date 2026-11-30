"""makale_stil: dergi kalitesinde şekil ve tablo kaydı (uygulama/ içindeki kod bunu içe aktarır).

    import makale_stil as ms
    ms.tohum(42)                                   # random / numpy / torch tohumları
    ms.stil("elsevier")                            # dergi ön ayarı: font, çizgi, renk döngüsü
    fig, ax = ms.figur(sutun=1, oran=0.75)         # tek sütun genişliği (mm → inç), yükseklik = genişlik × oran
    ax.plot(x, y, label="Model A")
    ms.kaydet(fig, "ogrenme_egrisi", veri={"epoch": x, "dogruluk": y})
        → $MAKALE_OUT/sekiller/ogrenme_egrisi.png (600 dpi) + .pdf (vektör, gömülü font) + .csv (şeklin verisi)
    ms.tablo_kaydet(satirlar, "karsilastirma", ondalik=3)   → $MAKALE_OUT/tablolar/karsilastirma.csv
    ms.cikti_yaz("istatistik", "t = 4.21, p = 0.001")       → $MAKALE_OUT/ciktilar/istatistik.txt

Kurallar (makale sistemi bunlara güvenir):
  * Sayılar ve grafikler YALNIZCA koşu sırasında hesaplanan değerlerden üretilir; elle sayı yazılmaz.
  * Çıktılar yalnızca $MAKALE_OUT altına yazılır; makale sistemi koşu bitince bulgular/ klasörüne aktarır.
  * Üretken görüntü modeli veri grafiği çizmez: grafikler bu modüldeki deterministik matplotlib ile çizilir.

Bu dosya `makale app init` ile oluşturulur; dilediğiniz gibi düzenleyebilirsiniz (silinirse yeniden yazılır).
"""

from __future__ import annotations

import csv
import os
import random
from pathlib import Path

# Okabe-Ito: renk körü dostu, gri tonda da ayırt edilebilir 8 renk (Nature Methods önerisi)
OKABE_ITO = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000"]
ISARETLER = ["o", "s", "^", "D", "v", "P", "X", "*"]
CIZGILER = ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1)), (0, (1, 1)), (0, (5, 3))]

# Yayıncıların şekil genişlikleri (mm): (tek sütun, 1.5 sütun, çift sütun); yazı boyu (pt)
DERGILER = {
    "elsevier": {"mm": (90, 140, 190), "pt": 8},
    "springer": {"mm": (84, 129, 174), "pt": 8},
    "ieee":     {"mm": (88.9, 136, 181), "pt": 8},
    "nature":   {"mm": (89, 136, 183), "pt": 7},
    "wiley":    {"mm": (80, 125, 168), "pt": 8},
    "mdpi":     {"mm": (85, 128, 170), "pt": 8},
    "tandf":    {"mm": (84, 129, 174), "pt": 8},
    "frontiers": {"mm": (85, 128, 180), "pt": 8},
    "acm":      {"mm": (84, 129, 178), "pt": 8},
}
_aktif = {"dergi": os.environ.get("MAKALE_DERGI", "elsevier").lower()}
if _aktif["dergi"] not in DERGILER:
    _aktif["dergi"] = "elsevier"


def _out() -> Path:
    d = os.environ.get("MAKALE_OUT")
    if not d:
        d = "cikti_yerel"
        print("[makale_stil] UYARI: MAKALE_OUT yok (koşu makale sistemi dışında). Çıktılar ./cikti_yerel/ "
              "altına yazılıyor ve bulgulara AKTARILMAYACAK. Kayıtlı koşu için: makale app run <betik>")
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _ad(ad: str) -> str:
    ad = Path(ad).stem
    if not ad or any(ch in ad for ch in '\\/:*?"<>|'):
        raise ValueError(f"Geçersiz dosya adı: {ad!r}")
    return ad


def mod() -> str:
    """Koşu modu: 'smoke' (duman testi), 'pilot' ya da 'main' (ana eğitim). Makale sistemi $MAKALE_MODE ile verir."""
    m = os.environ.get("MAKALE_MODE", "smoke")
    return m if m in ("smoke", "pilot", "main") else "smoke"


def ayar(duman: dict, pilot: dict, ana: dict) -> dict:
    """Moda göre yapılandırma. Aynı kod üç modda da uçtan uca çalışır; yalnızca boyut değişir:
        cfg = ms.ayar(duman={"epoch": 1, "alt_kume": 64, "tohumlar": [0]},
                      pilot={"epoch": 5, "alt_kume": 2000, "tohumlar": [0, 1]},
                      ana={"epoch": 100, "alt_kume": None, "tohumlar": [0, 1, 2, 3, 4]})"""
    cfg = {"smoke": duman, "pilot": pilot, "main": ana}[mod()]
    print(f"[makale_stil] mod={mod()} ayar={cfg}")
    return dict(cfg)


def cihaz():
    """torch cihazı: makale yalnızca kullanıcının seçtiği GPU'yu gösterir (CUDA_VISIBLE_DEVICES), o da cuda:0'dır;
    GPU yoksa ya da 'cpu' seçildiyse cpu. Model ve tensörleri buna taşı: model.to(ms.cihaz())."""
    import torch
    cpu = os.environ.get("MAKALE_GPU") == "cpu"
    d = torch.device("cuda" if not cpu and torch.cuda.is_available() else "cpu")
    print(f"[makale_stil] cihaz={d} (GPU seçimi: {os.environ.get('MAKALE_GPU', '-')})")
    return d


def isciler() -> list[str]:
    """Kullanıcının seçtiği paralel işçi yuvaları: ör. ['cuda:0', 'cuda:0', 'cuda:1', 'cuda:1', 'cpu', ...].
    cuda:k, görünen k'inci GPU'dur (makale yalnızca seçilen GPU'ları gösterir). Seçim yoksa ['cpu'] ya da ['cuda:0']."""
    gpus = [g for g in os.environ.get("MAKALE_GPUS", "").split(",") if g.strip()]
    gw, cw = int(os.environ.get("MAKALE_GPU_ISCI", "1") or 1), int(os.environ.get("MAKALE_CPU_ISCI", "0") or 0)
    out = [f"cuda:{k}" for k in range(len(gpus)) for _ in range(gw)] + ["cpu"] * cw
    return out or [str(cihaz())]


def ilerleme(n: int, toplam: int, etiket: str = "") -> None:
    """Genel ilerlemeyi günlüğe yaz (3D ofis bundan tahmini bitiş süresini hesaplar). Tüm koşunun ilerlemesini
    ver (ör. biten iş / toplam iş), alt döngülerinkini değil: ms.ilerleme(i + 1, len(isler), "tohum×yöntem")."""
    print(f"[ilerleme] {n}/{toplam}" + (f" {etiket}" if etiket else ""), flush=True)


def isci_hazirla(yuva: str) -> None:
    """Paralel işçi süreci başında: torch varsayılan cihazı ve iş parçacığı sınırları (paylaşımlı makinede CPU'yu
    taşırmamak için; scikit-learn/numpy OpenMP havuzları da sınırlanır)."""
    n = int(os.environ.get("MAKALE_CPU_IPLIK", "4") or 4) if yuva == "cpu" else 2
    try:
        from threadpoolctl import threadpool_limits
        threadpool_limits(n)
    except ImportError:
        pass
    import torch
    torch.set_num_threads(n)
    torch.set_default_device(yuva)
    if yuva.startswith("cuda"):
        torch.cuda.set_device(yuva)


def tohum(seed: int = 42) -> int:
    """Tekrarlanabilirlik: random, numpy ve (varsa) torch / tensorflow tohumlarını ayarla."""
    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)
    try:
        import numpy as np
        np.random.seed(seed)
    except ImportError:
        pass
    try:
        import torch
        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.benchmark = False
    except ImportError:
        pass
    try:
        import tensorflow as tf
        tf.random.set_seed(seed)
    except ImportError:
        pass
    print(f"[makale_stil] tohum={seed}")
    return seed


def stil(dergi: str | None = None) -> None:
    """Matplotlib'i dergi ön ayarına göre yapılandır (font, çizgi kalınlığı, renk/işaret döngüsü, vektör font)."""
    import matplotlib
    matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))
    import matplotlib.pyplot as plt
    from cycler import cycler

    dergi = (dergi or _aktif["dergi"]).lower()
    if dergi not in DERGILER:
        raise ValueError(f"Bilinmeyen dergi ön ayarı: {dergi}. Seçenekler: {', '.join(DERGILER)}")
    _aktif["dergi"] = dergi
    _aktif["uygulandi"] = True
    pt = DERGILER[dergi]["pt"]
    plt.rcdefaults()
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"],
        "mathtext.fontset": "dejavusans",
        "font.size": pt, "axes.titlesize": pt + 1, "axes.labelsize": pt,
        "xtick.labelsize": pt - 1, "ytick.labelsize": pt - 1, "legend.fontsize": pt - 1,
        "axes.linewidth": 0.6, "lines.linewidth": 1.2, "lines.markersize": 3.5,
        "xtick.major.width": 0.6, "ytick.major.width": 0.6, "xtick.major.size": 3, "ytick.major.size": 3,
        "xtick.direction": "out", "ytick.direction": "out",
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": False, "grid.linewidth": 0.4, "grid.alpha": 0.4,
        "axes.prop_cycle": cycler(color=OKABE_ITO) + cycler(marker=ISARETLER) + cycler(linestyle=CIZGILER),
        "legend.frameon": False, "legend.handlelength": 1.8,
        "figure.dpi": 150, "savefig.dpi": 600, "savefig.bbox": "tight", "savefig.pad_inches": 0.02,
        "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none",  # yazılar düzenlenebilir, gömülü
        "axes.unicode_minus": True,
    })


def figur(sutun: float = 1, oran: float = 0.75, nrows: int = 1, ncols: int = 1, **kw):
    """Dergi genişliğinde figür. sutun: 1 (tek), 1.5, 2 (çift). oran: yükseklik / genişlik."""
    import matplotlib.pyplot as plt
    if not _aktif.get("uygulandi"):
        stil()
    mm = DERGILER[_aktif["dergi"]]["mm"]
    w_mm = {1: mm[0], 1.5: mm[1], 2: mm[2]}.get(sutun)
    if w_mm is None:
        raise ValueError("sutun 1, 1.5 ya da 2 olmalı")
    w = w_mm / 25.4
    kw.setdefault("constrained_layout", True)
    return plt.subplots(nrows, ncols, figsize=(w, w * oran), **kw)


def panel_etiketi(ax, harf: str, x: float = -0.18, y: float = 1.04) -> None:
    """Çok panelli şekilde (a), (b) ... etiketi."""
    ax.text(x, y, f"({harf})", transform=ax.transAxes, fontweight="bold", va="bottom", ha="left")


def _satirlar(veri) -> list[list]:
    """DataFrame, {sütun: liste} sözlüğü, sözlük listesi ya da başlık satırlı liste → satırlar."""
    if veri is None:
        return []
    if hasattr(veri, "to_dict") and hasattr(veri, "columns"):  # pandas DataFrame
        cols = [str(c) for c in veri.columns]
        return [cols] + [list(r) for r in veri.itertuples(index=False)]
    if isinstance(veri, dict):
        cols = list(veri)
        n = max(len(list(v)) for v in veri.values())
        cols_v = [list(veri[c]) for c in cols]
        return [cols] + [[cv[i] if i < len(cv) else "" for cv in cols_v] for i in range(n)]
    veri = list(veri)
    if veri and isinstance(veri[0], dict):
        cols = list(veri[0])
        return [cols] + [[r.get(c, "") for c in cols] for r in veri]
    return [list(r) for r in veri]


def _hucre(v, ondalik: int | None):
    try:
        import numpy as np
        if isinstance(v, np.generic):
            v = v.item()
    except ImportError:
        pass
    if isinstance(v, float):
        return f"{v:.{ondalik}f}" if ondalik is not None else f"{v:.10g}"
    return v


def _csv(path: Path, veri, ondalik: int | None) -> Path:
    rows = _satirlar(veri)
    if len(rows) < 2:
        raise ValueError("Tablo boş: başlık satırı ve en az bir veri satırı gerekli")
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        for i, r in enumerate(rows):
            w.writerow(r if i == 0 else [_hucre(v, ondalik) for v in r])
    return path


def kaydet(fig, ad: str, veri=None, pdf: bool = True, png: bool = True) -> list[Path]:
    """Şekli $MAKALE_OUT/sekiller/ altına kaydet: <ad>.png (600 dpi) + <ad>.pdf (vektör) [+ <ad>.csv: şeklin
    verisi; makale sistemi şekli bu veriye bağlar ve metindeki sayıları ona karşı denetler]."""
    import matplotlib.pyplot as plt
    ad = _ad(ad)
    d = _out() / "sekiller"
    d.mkdir(parents=True, exist_ok=True)
    out = []
    if png:
        fig.savefig(d / f"{ad}.png", dpi=600)
        out.append(d / f"{ad}.png")
    if pdf:
        fig.savefig(d / f"{ad}.pdf")
        out.append(d / f"{ad}.pdf")
    if veri is not None:
        out.append(_csv(d / f"{ad}.csv", veri, None))
    plt.close(fig)
    print(f"[makale_stil] şekil: {', '.join(p.name for p in out)}")
    return out


def tablo_kaydet(veri, ad: str, ondalik: int | None = None) -> Path:
    """Sonuç tablosunu $MAKALE_OUT/tablolar/<ad>.csv olarak kaydet. ondalik: kayan sayıların basamak sayısı
    (makalede görünecek biçim; ≤30 satır ve ≤10 sütunluk tablolar doğrudan makale tablosu olur)."""
    d = _out() / "tablolar"
    d.mkdir(parents=True, exist_ok=True)
    p = _csv(d / f"{_ad(ad)}.csv", veri, ondalik)
    print(f"[makale_stil] tablo: {p.name}")
    return p


def cikti_yaz(ad: str, metin: str) -> Path:
    """Test istatistiği, model özeti gibi metin çıktısını $MAKALE_OUT/ciktilar/<ad>.txt olarak kaydet."""
    d = _out() / "ciktilar"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{_ad(ad)}.txt"
    p.write_text(metin if metin.endswith("\n") else metin + "\n", encoding="utf-8")
    return p
