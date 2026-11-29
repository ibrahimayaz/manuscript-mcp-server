"""Makale mimari diyagramı: proje kökünde mimari.svg ve mimari.png üretir.

    .venv\\Scripts\\python scripts\\mimari_diyagram.py              # mimari.svg + mimari.png
    .venv\\Scripts\\python scripts\\mimari_diyagram.py --out docs   # başka klasöre

PNG, kurulu Chrome ya da Edge ile headless olarak (2x ölçek) çizilir; tarayıcı yoksa yalnızca SVG üretilir.
İçerik (aşamalar, katmanlar, roller, sayılar) bu dosyada elle tutulur: kod değişince burayı da güncelleyin.
"""
import argparse
import shutil
import subprocess
import tempfile
from html import escape
from pathlib import Path

W, H = 1600, 1112
C = dict(bg="#f5f7fa", surface="#ffffff", sunk="#eef1f5", ink="#15202b", muted="#5b6878", line="#cfd6de",
         accent="#1f56c9", accent_soft="#e4ecfb", gate="#b5650b", gate_soft="#fcefdc",
         opus="#5b3cc4", sonnet="#0f7b6c", haiku="#a8392f", user="#3d4a57", code="#1f56c9")
SANS = "'Segoe UI', 'Inter', Arial, sans-serif"
MONO = "Consolas, 'Cascadia Mono', monospace"

out: list[str] = []


def t(x, y, s, size=13, weight=400, fill=None, family=SANS, anchor="start", ls=0):
    out.append(f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
               f'fill="{fill or C["ink"]}" text-anchor="{anchor}" letter-spacing="{ls}">{escape(s)}</text>')


def rect(x, y, w, h, fill, stroke=None, r=8, dash=None, sw=1):
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}"'
               + (f' stroke="{stroke}" stroke-width="{sw}"' if stroke else "")
               + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")


def mono_w(s, size=11.5):
    return len(s) * size * 0.55


def pill(x, y, s, fill=None, dot=None, size=11.5, h=22):
    w = mono_w(s, size) + (26 if dot else 16)
    rect(x, y, w, h, fill or C["sunk"], r=h / 2 if dot else 5)
    tx = x + 8
    if dot:
        out.append(f'<circle cx="{x + 11}" cy="{y + h / 2}" r="4" fill="{dot}"/>')
        tx = x + 20
    t(tx, y + h / 2 + 4, s, size=size, family=MONO)
    return w


def arrow(x1, y1, x2, y2, color=None, dash=None, sw=1.6):
    out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color or C["muted"]}" stroke-width="{sw}"'
               + (f' stroke-dasharray="{dash}"' if dash else "") + ' marker-end="url(#ah)"/>')


# ── Başlık + lejant ──
t(48, 66, "Makale Üretim Hattı", size=34, weight=700)
t(48, 94, "Deterministik orkestratör · rol başına yalıtılmış MCP araçları · model kullanmayan denetim katmanı",
  size=15, fill=C["muted"])
lx = 1000
for name, col in (("Opus", C["opus"]), ("Sonnet", C["sonnet"]), ("Haiku", C["haiku"]),
                  ("Kullanıcı", C["user"]), ("Kod · 0 token", C["code"])):
    out.append(f'<circle cx="{lx + 5}" cy="62" r="5" fill="{col}"/>')
    t(lx + 15, 66, name, size=12.5, fill=C["muted"])
    lx += 28 + len(name) * 6.7
rect(1000, 80, 12, 12, C["gate_soft"], C["gate"], r=2)
t(1018, 91, "Kapı: koşul sağlanmadan aşama çalışmaz", size=12.5, fill=C["muted"])

# ── 1 · Aşamalar ──
t(48, 142, "1 · UÇTAN UCA AKIŞ", size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
PH = [
    ("01", ["Planlama"], [("kullanıcı", "user"), ("planner", "opus")], ["dil · stil · tip", "ana hat · brief"],
     ["ayarlar seçilmeden", "planlama yok"]),
    ("02", ["Literatür"], [("researcher", "haiku")], ["kaynak · not (düzey 1-3)", "+ rollerin kaynak isteği"],
     ["bölüm başına", "not eşiği 3–8"]),
    ("03", ["Deney hattı"], [("engineer", "opus"), ("reviewer1", "opus"), ("reviewer2", "sonnet")],
     ["tasarım→duman→pilot", "kod hakemi ≤2 → ana"], ["pilot + hakem", "olmadan ana yok"]),
    ("04", ["Yazım"], [("writer", "opus")], ["bölümler [N-xxxx]", "[D:bulgular/…]"], ["bulgular/ boşsa", "yazım yok"]),
    ("05", ["Kart ve", "doğrulama"], [("summarizer", "haiku"), ("verifier", "haiku")], ["bölüm kartları", "sorun kayıtları"], None),
    ("06", ["Kör hakemlik", "döngüsü"], [("reviewer1", "opus"), ("reviewer2", "sonnet"), ("editor", "opus"), ("writer", "opus")],
     ["karar · gereksiz talep", "dismiss_issue ile elenir"], ["xref hatası varken", "hakeme gitmez"]),
    ("07", ["Sonlandırma"], [("writer", "opus"), ("copyeditor", "sonnet"), ("submission", "sonnet")],
     ["özet · highlights", "kapak mektubu"], ["“kabul” kararı", "olmadan başlamaz"]),
    ("08", ["Başvuru", "paketi"], [("kullanıcı", "user"), ("pandoc", "code")], ["export/<yayıncı>/", ".tex · .pdf · .docx"], None),
    ("09", ["Hakeme", "cevap"], [("karar mektubu", "user"), ("responder", "opus"), ("engineer", "opus")], ["revizyon_n/", "highlighted · yanıt"],
     ["yanıtsız madde", "varken export yok"]),
]
NW, GAP, NY, NH = 151, 18, 186, 190
for i, (no, name, roles, outs, gate) in enumerate(PH):
    x = 48 + i * (NW + GAP)
    loop, after = no == "06", no == "09"
    rect(x, NY, NW, NH, C["surface"], C["accent"] if loop else C["line"], r=10, dash="5 4" if after else None,
         sw=2 if loop else 1)
    t(x + 12, NY + 22, no, size=12, weight=700, fill=C["accent"], family=MONO)
    for k, ln in enumerate(name):
        t(x + 12, NY + 44 + k * 18, ln, size=14.5, weight=600)
    for k, (r, m) in enumerate(roles):
        pill(x + 10, NY + 84 + k * 25, r, dot=C[m], size=11)
    for k, ln in enumerate(outs):
        t(x + NW / 2, NY + NH + 20 + k * 15, ln, size=11.5, fill=C["muted"], anchor="middle",
          family=MONO if any(ch in ln for ch in "[/.") else SANS)
    if gate:
        gy = NY + NH + 46
        rect(x + 8, gy, NW - 16, 40, C["gate_soft"], C["gate"], r=6)
        for k, ln in enumerate(gate):
            t(x + NW / 2, gy + 17 + k * 14, ln, size=11, fill=C["gate"], anchor="middle", weight=600 if k == 0 else 400)
    if i < len(PH) - 1:
        arrow(x + NW + 1, NY + NH / 2, x + NW + GAP - 2, NY + NH / 2, dash="4 3" if no == "08" else None)
# Döngü yayı (aşama 06)
x6 = 48 + 5 * (NW + GAP)
out.append(f'<path d="M {x6 + NW - 26} {NY} C {x6 + NW - 26} {NY - 34}, {x6 + 26} {NY - 34}, {x6 + 26} {NY - 4}" '
           f'fill="none" stroke="{C["accent"]}" stroke-width="1.8" marker-end="url(#aha)"/>')
t(x6 + NW / 2, NY - 30, "review → decide → revise", size=11, fill=C["accent"], anchor="middle", family=MONO)
# Karar mektubu: dergiden gelir
x9 = 48 + 8 * (NW + GAP)
t(x9 + NW / 2, NY - 12, "dergiden karar", size=11, fill=C["muted"], anchor="middle")

# ── 2 · Altyapı ──
AY = 520
t(48, AY - 10, "2 · ALTYAPI KATMANLARI", size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
LAYERS = [
    ("Arayüz", "kullanıcının girdiği yer", ["makale CLI", "run <aşama> --go", "export", "response", "Claude Code (admin)",
                                             "skill: dergi-sablonu-ekle"], False),
    ("Orkestratör", "orchestrator.py", ["plan_stage → Job", "görev kuyruğu + rol istekleri",
                                         "taze claude -p", "yerleşik araçlar kapalı", "bütçe · paralel"], False),
    ("MCP sunucusu", "server.py · roles.py", ["rol başına araç görünürlüğü", "rol talimatı + dil/stil kuralları",
                                               "kör hakemlik yalıtımı"], False),
    ("Araçlar", "tools.py · response.py", ["bölüm / yama", "not (birebir)", "tarama · atıf zinciri",
                                            "nesneler", "rapor · karar", "özet · highlights", "revise_for_comment"], False),
    ("Denetim · 0 token", "checks · xref · lint", ["atıf · sayı · alıntı", "xref", "terim · kısaltma",
                                                    "temkin · AI kalıbı · tekrar", "akademik fiil", "anlam koruma",
                                                    "nezaket"], True),
    ("Veri", "SQLite · WAL · FTS5", ["sections", "sources · pages", "notes · MiniLM (yerel)", "tasks · issues",
                                      "reviews · decisions", "manuscripts", "rev_comments", "runs"], False),
    ("Çıktı motoru", "export · submission", ["Pandoc 3", "citeproc + CSL", "yayıncı LaTeX şablonu",
                                              "xelatex / pdflatex", "reference.docx"], False),
]
LX, LW, LH = 64, 1064, 58
for k, (name, sub, tags, check) in enumerate(LAYERS):
    y = AY + k * LH
    rect(LX, y, LW, LH, C["accent_soft"] if check else C["surface"], C["line"], r=0)
    t(LX + 16, y + 26, name, size=14.5, weight=600)
    t(LX + 16, y + 44, sub, size=11.5, fill=C["muted"], family=MONO)
    px = LX + 222
    for tag in tags:
        if px + mono_w(tag, 11.5) + 16 > LX + LW - 12:
            print("SIĞMADI:", name, tag)
            continue
        px += pill(px, y + 18, tag, fill=C["surface"] if check else C["sunk"], size=11.5) + 8
out.append(f'<rect x="{LX}" y="{AY}" width="{LW}" height="{LH * len(LAYERS)}" rx="10" fill="none" '
           f'stroke="{C["line"]}"/>')
# istek akışı oku
arrow(46, AY + 10, 46, AY + LH * len(LAYERS) - 8, color=C["accent"], sw=2)
out.append(f'<text x="38" y="{AY + LH * 3.5}" font-family="{MONO}" font-size="11" fill="{C["accent"]}" '
           f'text-anchor="middle" transform="rotate(-90 38 {AY + LH * 3.5})">istek akışı</text>')

# Sağ sütun
RX, RW = 1176, 376


def side(y, title, rows, h):
    rect(RX, y, RW, h, C["surface"], C["line"], r=10)
    t(RX + 16, y + 26, title, size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
    for k, (a, b) in enumerate(rows):
        t(RX + 16, y + 52 + k * 24, a, size=13, weight=600, family=MONO if "/" in a or "." in a else SANS)
        t(RX + RW - 16, y + 52 + k * 24, b, size=12, fill=C["muted"], anchor="end")


side(AY, "DIŞ SERVİSLER", [("Claude", "Opus · Sonnet · Haiku"), ("OpenAlex", "tarama · özet · OA PDF"),
                           ("Crossref", "kaynak metadata"), ("CSL deposu", "atıf stilleri")], 4 * LH - 8)
side(AY + 4 * LH + 8, "YEREL DOSYALAR", [("uygulama/", "kod · koşular"), ("bulgular/", "tablo · şekil · köken"), ("yazarlar.json", "ajanlara kapalı"),
                                         ("data/templates/", "yayıncı sınıfları"), ("export/", "başvuru + revizyon")],
     3 * LH - 8)
# bağlantılar: katmandan yatay
for row, lab in ((1.5, "oturum"), (3.5, "HTTP"), (5.5, "okur"), (6.5, "yazar")):
    y = AY + row * LH
    arrow(LX + LW + 2, y, RX - 4, y)
    t((LX + LW + RX) / 2, y - 6, lab, size=10.5, fill=C["muted"], anchor="middle", family=MONO)

# ── 3 · Güvenceler ──
GY = AY + 7 * LH + 50
t(48, GY - 10, "3 · UYDURMAYA KARŞI GÜVENCELER", size=12, weight=600, fill=C["muted"], family=MONO, ls=1.2)
G = [("Kapalı dünya", "yalnızca veritabanındaki notlara atıf"), ("Birebir alıntı", "kaynakta yoksa not reddedilir"),
     ("Sayı doğrulama", "her sayı notta ya da veride aranır"), ("Rol yalıtımı", "kör hakemlik araç düzeyinde"),
     ("Anlam koruma", "atıf · sayı · alıntı değişmez"), ("Yalnızca istenen yer", "yama hakem maddesine bağlı")]
gw = (1504 - 5 * 14) / 6
for k, (a, b) in enumerate(G):
    x = 48 + k * (gw + 14)
    rect(x, GY, gw, 70, C["surface"], C["line"], r=10)
    out.append(f'<rect x="{x}" y="{GY + 14}" width="3" height="42" fill="{C["accent"]}"/>')
    t(x + 16, GY + 31, a, size=14, weight=600)
    t(x + 16, GY + 52, b, size=12, fill=C["muted"])

t(48, H - 26, "13 rol · 98 MCP aracı · 22 SQLite tablosu · 12 orkestratör aşaması · 7 yayıncı şablonu",
  size=12.5, fill=C["muted"])
t(W - 48, H - 26, "kaynak: src/makale/", size=12.5, fill=C["muted"], anchor="end", family=MONO)

svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
       f'<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
       f'<path d="M0,0 L10,5 L0,10 z" fill="{C["muted"]}"/></marker>'
       f'<marker id="aha" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
       f'<path d="M0,0 L10,5 L0,10 z" fill="{C["accent"]}"/></marker></defs>'
       f'<rect width="{W}" height="{H}" fill="{C["bg"]}"/>' + "".join(out) + "</svg>")


def _browser() -> str | None:
    for name in ("chrome", "msedge", "google-chrome", "chromium"):
        if shutil.which(name):
            return shutil.which(name)
    for path in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                 r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                 r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(path).is_file():
            return path
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Makale mimari diyagramını üret")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1]), help="çıktı klasörü (varsayılan: proje kökü)")
    ap.add_argument("--name", default="mimari", help="dosya adı (uzantısız)")
    a = ap.parse_args()
    out_dir = Path(a.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path, png_path = out_dir / f"{a.name}.svg", out_dir / f"{a.name}.png"
    svg_path.write_text(svg, encoding="utf-8")
    print(f"SVG: {svg_path}")
    exe = _browser()
    if not exe:
        print("Chrome/Edge bulunamadı: PNG atlandı (SVG'yi bir tarayıcıda açıp dışa aktarabilirsiniz).")
        return
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "diyagram.html"
        page.write_text(f'<!doctype html><meta charset="utf-8"><style>html,body{{margin:0;background:{C["bg"]}}}'
                        f'</style>{svg}', encoding="utf-8")
        shot = Path(tmp) / "shot.png"
        subprocess.run([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
                        f"--window-size={W},{H}", f"--user-data-dir={Path(tmp) / 'profil'}",
                        f"--screenshot={shot}", page.as_uri()],
                       capture_output=True, timeout=120)
        if not shot.is_file():
            print("PNG üretilemedi (tarayıcı ekran görüntüsü almadı).")
            return
        shutil.copyfile(shot, png_path)
    print(f"PNG: {png_path} ({2 * W}x{2 * H})")


if __name__ == "__main__":
    main()
