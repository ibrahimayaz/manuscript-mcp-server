# makale: az token, düşük halüsinasyon, çok ajanlı makale yazımı

Ortak durum **SQLite**'ta durur. Her Claude oturumu bir **rol** ile MCP server'a bağlanır
ve sadece o rolün araçlarını görür. Ajanlar birbirine metin göndermez, veritabanından dar
parçalar çeker. Akışı **kod** (orkestratör) yönetir.

```
Kurulum ve seçimler → Plan → Literatür → Deney hattı (tasarım → tasarım hakemi → kod → duman → pilot → kod hakemi ≤2 tur
→ ana eğitim → bulgular/) → Literatür (DOI + birebir alıntı) → Yazım (kapalı dünya) → Kartlar
→ Kod kontrolleri + Doğrulayıcı → Kör Hakem 1 ║ Kör Hakem 2 → Editör → Revizyon (yama) → ...
→ Editör "kabul" → Özet + öne çıkanlar → Dil düzeltimi (korumalı yama) → Kapak mektubu
→ Başvuru paketi (export) → [dergi kararı] → Hakeme cevap → Revizyon paketi
```

**İçindekiler:** [Mimari](#mimari) · [Gereksinimler](#gereksinimler) · [Kurulum](#kurulum) ·
[Uçtan uca kullanım](#uçtan-uca-kullanım) · [Komut başvurusu](#komut-başvurusu) ·
[Ortam değişkenleri](#ortam-değişkenleri) · [Yapay zekâ mühendisi](#yapay-zekâ-mühendisi-uygulama-ve-koşular) · [Roller](#roller) · [Sorun giderme](#sorun-giderme)

---

## Mimari

![Makale üretim hattı mimarisi](mimari.png)

> Diyagram kodla üretilir: `.\.venv\Scripts\python scripts\mimari_diyagram.py` → `mimari.svg` + `mimari.png`
> (PNG için Chrome ya da Edge gerekir). Aşama, rol ya da araç değişince `scripts/mimari_diyagram.py`
> içindeki listeler de güncellenmelidir.

### Katmanlar (yukarıdan aşağı istek akışı)

| Katman | Dosya | Görevi |
|---|---|---|
| **Arayüz** | `__main__.py` | `makale` CLI: kullanıcı seçimleri, `run <aşama>`, `export`, `response`. Proje kökünde açılan Claude Code oturumu `.mcp.json` ile **admin** rolüyle bağlanır. |
| **Orkestratör** | `orchestrator.py` | Veritabanının durumundan iş listesini çıkarır (`plan_stage → Job`). Her iş için **taze** bir `claude -p` oturumu açar: yalnızca o rolün MCP araçları açıktır, yerleşik araçlar (web, dosya, bash) kapalıdır. Paralellik ve oturum başına bütçe sınırı uygular. |
| **MCP sunucusu** | `server.py`, `roles.py` | `makale serve --role <rol>`: rolün araç listesini ve talimatını yayınlar. Dil, atıf stili, makale tipi ve literatür kapsamı talimata eklenir. Her araç çağrısı `usage` tablosuna yazılır. |
| **Araçlar** | `tools.py`, `response.py`, `uygulama.py`, `deney.py` | 98 MCP aracı. Hepsi kısa metin döndürür; uzun içerik veritabanına yazılır. |
| **Denetim (0 token)** | `checks.py`, `xref.py` | Model kullanmayan kontroller: atıf, sayı, alıntı, şekil/tablo, terim, kısaltma, üslup, anlam koruma, nezaket. |
| **Veri** | `db.py` | Tek SQLite dosyası (WAL modu, FTS5 arama), 22 tablo. **Bir veritabanı = bir makale.** |
| **Çıktı motoru** | `export.py`, `submission.py` | Pandoc 3 + citeproc + CSL; yayıncı LaTeX sınıfı, `reference.docx`, xelatex. |

### Veri akışı

- **Ajanlar birbirini görmez.** Her ajan yalnızca veritabanından okur ve veritabanına yazar. Bölümlerin
  diğer ajanlara gösterilen hâli ~100 tokenlık **kartlardır**.
- **Sürüm kontrolü:** bölüm, özet, öne çıkanlar ve kapak mektubu `expected_version` ile yazılır. Başka
  bir ajanın değişikliğinin üzerine yazılamaz.
- **Kapılar:** bir aşama, koşulu sağlanmadan çalışmaz. Örnekler: ayarlar seçilmeden plan ve yazım yok;
  `bulgular/` boşsa bulgu bölümü yazılmaz; şekil/tablo hatası varken hakeme gönderilmez; editör "kabul"
  demeden özet, dil düzeltimi ve kapak mektubu yazılmaz. `--force` kapıyı aşar.

### Görev kuyruğu

| Durum | Anlamı |
|---|---|
| `open` | Açık görev. Planlayıcı ya da hakeme cevap rolü `create_task('researcher', 'research', ...)` ile kaynak isteyebilir; bir sonraki `run research` bu görevleri araştırmacıya iletir. |
| `claimed` | Orkestratör görevi bir oturuma vermiş. |
| `done` | Ajan `submit_result` ile bitirmiş. Görevi yalnızca sahibi olan rol kapatabilir. |
| `failed` | Orkestratörün kendi görevi bitmedi. Aşama bir sonraki çalıştırmada veritabanından yeniden planlanır. Başka bir rolün açtığı görev bitmezse yeniden `open` olur. |

### Sorun (issue) yaşam döngüsü

```
doğrulayıcı (V-n) / hakem (R1-n, R2-n) / editör (E-n) / dil editörü (C-n, anlam_riski)
        │ open
        ├── editör dismiss_issue(id, gerekçe) ─→ rejected   (yazara gitmez; hakem 2. turda gerekçeyi görür)
        └── run revise → yazar apply_patch + respond_issue ─→ answered  (itiraz: resolved=false → rejected)
anlam_riski kayıtları yazara değil İNSANA gider: makale issues --kind anlam_riski
```

`run revise` yalnızca **açık** sorunu olan bölümler için yazar oturumu açar. Revizyon görevlerini
editör açmaz, orkestratör açar.

---

## Gereksinimler

| Araç | Ne için | Zorunlu mu |
|---|---|---|
| **Python ≥ 3.11** | paket | evet |
| **Claude Code CLI** (`claude`, PATH'te) | `makale run ...` ajan oturumları | `run` için evet |
| **Pandoc 3.x** (PATH'te) | `export`, `response export`, `.docx` karar mektubu okuma | export için evet |
| **TeX dağıtımı** (MiKTeX / TeX Live, `xelatex`) | PDF çıktısı | PDF için evet |
| Chrome ya da Edge | mimari diyagramının PNG'si | hayır |
| `chktex` | LaTeX çıktısının ek denetimi | hayır |
| İnternet | OpenAlex (tarama, özet, OA PDF), Crossref (metadata) | literatür için evet |

Python bağımlılıkları `pyproject.toml` içindedir: `mcp[cli]`, `pypdf`, `httpx`, `openpyxl`. İsteğe bağlı
gruplar: `dev` (pytest) ve `semantic` (`fastembed`, `numpy`: yerel anlam araması).

---

## Kurulum

Komutlar Windows PowerShell içindir. Proje kökünde çalıştırın (rol config'leri ve `.mcp.json`
**çalışma dizinine** yazılır).

### 1. Sanal ortam ve paket

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -U pip
.\.venv\Scripts\python -m pip install -e ".[dev]"            # geliştirme + testler
.\.venv\Scripts\python -m pip install -e ".[dev,semantic]"   # + anlam tabanlı arama (~220 MB model ilk kullanımda iner)
```

### 2. Dış araçları doğrulayın

```powershell
claude --version
pandoc --version          # 3.x olmalı
xelatex --version         # PDF için
```

### 3. Testler

```powershell
.\.venv\Scripts\python -m pytest -q        # 224 test; ağ ve model indirmesi gerekmez
```

Testler her biri kendi geçici dizininde çalışır. Projenin `roles/*.json`, `.mcp.json` ve `data/`
dosyalarına dokunmazlar.

### 4. Projeyi başlatın

Etkileşimli: eksik seçimler tek tek sorulur.

```powershell
.\.venv\Scripts\python -m makale init --title "Makale başlığı" --brief "Amaç ve katkı" --journal "Hedef dergi"
```

Etkileşimsiz: her şey bayrakla verilir (betik ya da CI için).

```powershell
.\.venv\Scripts\python -m makale init --title "Uyku ve akademik başarı" --brief "Üniversite öğrencilerinde ..." `
  --journal "Sleep Health" --language tr --style apa --type research `
  --abstract-words 250 --keywords 3-5 --years 2015-2025 --access journals
```

`init` şunları üretir:

| Çıktı | Açıklama |
|---|---|
| `data/makale.db` | Veritabanı (`--db` ya da `MAKALE_DB` ile değiştirilebilir) |
| `roles/<rol>.json` | 12 rolün her biri için MCP config'i. `MAKALE_DB` yolu mutlak olarak yazılır. |
| `.mcp.json` | Bu klasörde açılan Claude Code oturumu **admin** rolüyle bağlanır |
| `bulgular/` | Sabit bulgu klasörü (`kod/`, `tablolar/`, `sekiller/`, `ciktilar/`, `captions.csv`, `BENIOKU.txt`) |

Seçilmeden bırakılan ayarlar sonradan `makale language`, `style`, `type`, `literature`, `abstract`
komutlarıyla verilir. Dil, atıf stili ve makale tipi seçilmezse **İngilizce + IEEE + araştırma makalesi** kullanılır;
**literatür kapsamı** seçilmeden tarama başlamaz.

### 5. Rol config'leri

Veritabanının yeri değişince ya da yeni rol eklenince config'leri yeniden üretin. `run` bunu her
çalıştırmada kendiliğinden yapar.

```powershell
.\.venv\Scripts\python -m makale roles
```

> Tüm `roles/*.json` dosyalarındaki `MAKALE_DB`, kullandığınız veritabanını göstermelidir. Yanlış yol,
> ajanların boş bir veritabanıyla çalışması demektir.

---

## Uçtan uca kullanım

`$m` kısaltması için: `function m { .\.venv\Scripts\python -m makale @args }`. Aşağıda açık yazım kullanılmıştır.

`run` komutları **varsayılan olarak dry-run**'dır: ne yapacağını yazar, ajan çalıştırmaz. Gerçekten
çalıştırmak için `--go` verin. `--parallel N` (varsayılan 3) ve `--budget USD` (oturum başına, varsayılan
1.0) maliyeti sınırlar.

### Otopilot: yarı otonom hat (önerilen)

```powershell
.\.venv\Scripts\python -m makale auto                      # sıradaki aşamaları SORMADAN yürütür
.\.venv\Scripts\python -m makale auto --next               # yalnızca sıradaki adımı göster
.\.venv\Scripts\python -m makale auto --max-cost 15 --budget 1 --pause-after plan,experiment
```

Otopilot veritabanının durumuna bakıp sıradaki aşamayı seçer ve çalıştırır: **plan → literatür → deney hattı (veri gerektiren
tipte) → yazım → kartlar → doğrulama → [revizyon] → hakem → editör kararı → (revizyon → doğrulama → hakem …) → 'kabul' →
özet → dil düzeltimi → kapak mektubu**. Planlama da otomatiktir (`run plan`: planlayıcı soru sormaz, varsayımlarını
yazar). Aşamaların kendi kapıları aynen geçerlidir. Özet kelime / anahtar kelime sınırı seçilmemişse tipin varsayılanı
kaydedilir. Başvuru paketi (`makale export`) yazar bilgisi gerektirdiği için size kalır.

**Müdahale (otopilot çalışırken, başka bir terminalden):**

| Komut | Etkisi |
|---|---|
| `makale guide "Edilgen çatı kullanma" --stage write` | Yönlendirme: o aşamadaki her oturumun talimatına eklenir (`--stage` yoksa tüm aşamalar; `--once`: bir kez). Liste: `makale guide`; kaldırma: `makale guide --remove ID` |
| `makale pause` | Çalışan aşama bitince durur. `makale auto` kaldığı yerden sürer (Ctrl+C de durdurur) |
| `claude` (yönetici oturumu), `makale run AŞAMA --go` | Elle düzeltme ya da tek aşama; otopilot yeni durumdan devam eder |
| `makale auto --pause-after plan,review` | Bu aşamalardan sonra durup sizi bekler (varsayılan: hiç durmaz) |

**Otopilot kendiliğinden durur:** yalnızca sizin verebileceğiniz bir şey eksikse (literatür kapsamı, uygulama verisi, bulgu
klasörü), toplam maliyet tavanında (`--max-cost`, varsayılan $25), bir aşama iki kez üst üste ilerleme sağlamazsa, hakem
turu sınırında (`--max-rounds`, varsayılan 4) ve editör 'ret' derse. Kapsam eşiğine 3 tarama turunda ulaşılamazsa ya da
bir turda 3 revizyondan sonra açık sorun kalırsa uyarıyla devam eder. Durumu 3D ofiste (`makale office`) de görürsünüz.

Aşağıdaki adımlar aynı hattın elle yürütülmesidir.

### 0. Bulgularınızı koyun (veri gerektiren makale tiplerinde)

```powershell
# bulgular/kod, bulgular/tablolar, bulgular/sekiller, bulgular/ciktilar altına dosyaları kopyalayın
.\.venv\Scripts\python -m makale add-results                                  # içe aktar + rapor
.\.venv\Scripts\python -m makale caption fig:sekiller_dagilim "Skor dağılımı"  # eksik şekil başlığı
```

### 0b. Uygulama (kodu yapay zekâ mühendisi yazar ve çalıştırır)

```powershell
.\.venv\Scripts\python -m makale app init                     # uygulama/: GOREV.md, TASARIM.md, makale_stil.py, veri/
# uygulama/GOREV.md'ye uygulama konusunu yazın; verileri uygulama/veri/ altına koyun. Önce Plan ve Literatür
# aşamalarını yapın: mühendis yöntemi literatürdeki boşluğa göre seçer.
# Her çağrı bir adım yürütür; "Sonraki adım" satırını izleyin. Brief, ana hat, doğrulanmış literatür notu ve
# GOREV.md 'Amaç' yoksa hat başlamaz.
.\.venv\Scripts\python -m makale run experiment --go --budget 2    # design: yalnızca TASARIM.md (boşluk → yöntem)
.\.venv\Scripts\python -m makale run experiment --go              # design_review: iki hakem tasarımı inceler (kod yok)
.\.venv\Scripts\python -m makale run experiment --go --budget 5    # build: tasarım maddeleri + kod + duman + pilot
.\.venv\Scripts\python -m makale run experiment --go              # review: iki hakem kodu + pilotu inceler (tur 1)
.\.venv\Scripts\python -m makale run experiment --go --budget 5    # fix: düzeltme + duman + pilot
.\.venv\Scripts\python -m makale run experiment --go              # (gerekirse) review tur 2 → fix
.\.venv\Scripts\python -m makale run experiment --go --budget 5    # main: cihaz sorulur, ana eğitim süresiz → bulgular/
.\.venv\Scripts\python -m makale app gpu                      # cihaz seçimi (GPU/CPU, hangi GPU'lar, işçi, çekirdek)
.\.venv\Scripts\python -m makale app gpu 0,3 --gpu-workers 2 --cpu-workers 4 --cpu-threads 4   # sormadan
.\.venv\Scripts\python -m makale app reviews                  # kod hakemi kararları, maddeler, yanıtlar
```

Ayrıntılar: [Yapay zekâ mühendisi](#yapay-zekâ-mühendisi-uygulama-ve-koşular).

### 1. Plan

```powershell
.\.venv\Scripts\python -m makale outline-template                 # tipe göre önerilen iskelet
.\.venv\Scripts\python -m makale outline-template --apply         # ana hat boşsa iskeleti kaydet
claude --mcp-config roles\planner.json --strict-mcp-config --model opus   # planlayıcı oturumu (elle)
```

Planlayıcı ana hattı (`set_outline`), terim sözlüğünü ve brief'i düzenler. Eksik kaynak için
araştırmacıya görev açar.

### 2. Literatür

```powershell
.\.venv\Scripts\python -m makale literature --years 2015-2025 --access journals   # kapsam (bir kez)
.\.venv\Scripts\python -m makale related "uyku akademik başarı" -k 8 --from-year 2020
.\.venv\Scripts\python -m makale chain 10.xxxx/yyyy --direction backward -k 10
.\.venv\Scripts\python -m makale add-doi 10.xxxx/yyyy                         # metadata + özet + OA PDF
.\.venv\Scripts\python -m makale add-pdf makaleler\yilmaz2023.pdf --doi 10.xxxx/yyyy   # kapalı erişim PDF
.\.venv\Scripts\python -m makale coverage --min 5                             # bölüm başına not eşiği
.\.venv\Scripts\python -m makale run research --go                            # eksik bölümler + açık kaynak istekleri
.\.venv\Scripts\python -m makale prisma                                       # tarama kaydı → out/literatur_taramasi.md
```

Not çıkarmayı elle yapmak isterseniz: `claude --mcp-config roles\researcher.json --strict-mcp-config --model haiku`.

### 3. Yazım, kartlar, doğrulama

```powershell
.\.venv\Scripts\python -m makale run write                    # dry-run: hangi bölümler yazılacak
.\.venv\Scripts\python -m makale run write --go --parallel 3 --budget 0.5
.\.venv\Scripts\python -m makale run cards --go               # bölüm özet kartları
.\.venv\Scripts\python -m makale run verify --go              # doğrulayıcı: iddia-not uyumu
.\.venv\Scripts\python -m makale check                        # 0 token deterministik kontrol
```

### 4. Kör hakemlik döngüsü

```powershell
.\.venv\Scripts\python -m makale run review --go     # makaleyi birleştirir, 2 hakem paralel
.\.venv\Scripts\python -m makale scores              # puanlar, eğilim, pozitiflik bayrakları
.\.venv\Scripts\python -m makale run decide --go     # editör: karar + gereksiz talepleri eleme
.\.venv\Scripts\python -m makale run revise --go     # açık sorunu olan bölümler (editörün reddettikleri hariç)
.\.venv\Scripts\python -m makale run verify --go     # değişen bölümler yeniden doğrulanır
# "kabul" kararına kadar: run review → run decide → run revise
```

2. ve sonraki turlarda hakemler tam metni okumaz. Kendi önceki raporlarını, yazarın yanıtlarını ve
**önceki turda okudukları sürümle** yeni sürüm arasındaki farkı okurlar.

### 5. Sonlandırma (editör "kabul" dedikten sonra)

```powershell
.\.venv\Scripts\python -m makale abstract --words 250 --keywords 3-5   # seçilmediyse
.\.venv\Scripts\python -m makale highlights --words 15 --count 5       # isteğe bağlı sınırlar
.\.venv\Scripts\python -m makale run abstract --go     # özet + öne çıkanlar
.\.venv\Scripts\python -m makale run copyedit --go     # dil düzeltimi (bölümler + özet)
.\.venv\Scripts\python -m makale issues --kind anlam_riski             # insan kontrolü
.\.venv\Scripts\python -m makale submission            # hedef dergi, yayıncı, anonimlik
.\.venv\Scripts\python -m makale run cover --go        # kapak mektubu gövdesi
```

### 6. Başvuru paketi

```powershell
# yazarlar.json'u doldurun (ilk export şablonunu oluşturur)
.\.venv\Scripts\python -m makale export                      # dergi, yayıncı, anonimlik sorulur
.\.venv\Scripts\python -m makale export docx latex pdf --journal "Sustainability" --publisher mdpi --anonymous
```

### 7. Hakeme cevap (dergiden karar geldikten sonra)

```powershell
.\.venv\Scripts\python -m makale response start karar_mektubu.docx --highlight
.\.venv\Scripts\python -m makale run respond --go            # maddeleri ayıklar, revize eder, yanıtlar
# hakem ek deney/analiz istediyse responder bunu mühendise iletir ve maddeyi açık bırakır:
.\.venv\Scripts\python -m makale run experiment --go          # yeni koşu → bulgular/ güncellenir
.\.venv\Scripts\python -m makale run respond --go            # yeni sonuçlarla metni ve yanıtı tamamlar
.\.venv\Scripts\python -m makale response                    # durum
.\.venv\Scripts\python -m makale response export             # export/<yayıncı>/revizyon_<n>/
```

### İzleme (her an)

```powershell
.\.venv\Scripts\python -m makale status      # ana hat, görevler, açık sorun sayısı
.\.venv\Scripts\python -m makale issues      # açık sorunlar (--status answered|rejected, --kind ...)
.\.venv\Scripts\python -m makale usage       # oturum başına gerçek token, tur, önbellek oranı ve $; araç bazında yaklaşık token
.\.venv\Scripts\python -m makale assemble    # out/manuscript.md önizleme
.\.venv\Scripts\python -m makale objects     # şekil/tablo/denklem ve güncel numaraları
.\.venv\Scripts\python -m makale lint        # dil denetimi (0 token)
```

### 3D ofis (süreci görsel izleme)

```powershell
.\.venv\Scripts\python -m makale office          # canlı: tarayıcıda 3D ofis açılır (http://127.0.0.1:8765)
.\.venv\Scripts\python -m makale office --demo   # örnek süreç (veritabanına dokunmaz; --speed 2 hızlandırır)
```

Her rolün kendi masası olan bir ofis. Kimin çalıştığı hareketlerden okunur: **çalışan** masasına oturup hızlı
yazar (ekranında kod akar, masasına ışık düşer, etiketi yeşil, başında dönen işaret); **sırada** bekleyen kâğıtlara
bakıp ayak vurur (sarı); **boşta** olan kahve yudumlar (soluk gri); **başarısız** olanın elleri başındadır (kırmızı).
Sürecin kimde olduğunu turuncu **süreç dosyası** gösterir: sahibinin masasında durur, iş el değiştirince yeni sahibe
uçar; sol üstteki panel "Süreç: … — iş" satırını, çalışanları ve sıradakileri yazar, kamera süreci takip eder
(sürükleyince takip kapanır). Araç çağrıları baloncuk olarak görünür; literatür araçlarında kütüphaneye, deney koşularında GPU kabinine, hakem/editör kararlarında toplantı
masasına yürür. İş bir rolden diğerine geçerken kâğıt uçar; "kabul" kararında konfeti, "revizyon"da yazar üzülür.
Sol alttaki **Kaynaklar** paneli sistem kaynaklarını 2 sn'de bir canlı gösterir: CPU, RAM ve her GPU için kullanım,
VRAM ve sıcaklık (çubuk + son 2 dakikanın mini grafiği; GPU bilgisi `nvidia-smi`'den, psutil gerekmez). Koşu
çalışırken (duman, pilot, ana eğitim) üstte geçen süre, ilerleme, **tahmini kalan süre ve bitiş saati** yazar. Tahmin
koşu günlüğündeki ilerleme satırlarından doğrusal hesaplanır: `ms.ilerleme(biten, toplam)` (`[ilerleme] 3/40`) ya da
paralel iş havuzunun `3/40 iş bitti` satırı. Günlükte ilerleme yoksa aynı betiğin aynı moddaki son başarılı koşusunun
süresi kullanılır ("önceki koşuya göre"). Gözlemci veritabanını **yalnızca okur** (`PRAGMA query_only`); iş akışını ve kapıları etkilemez. Ayrı bir terminalde
`makale run ...` çalışırken açık bırakın. Three.js tarayıcıya CDN'den yüklenir (internet gerekir). Karakterler şimdilik
yer tutucu (chibi); `src/makale/ofis_web/index.html` içindeki `ROLES` tablosundan renk ve aksesuar değiştirilebilir.

---

## Komut başvurusu

Genel seçenek: `--db YOL` (varsayılan: `$MAKALE_DB`, yoksa `data/makale.db`). Bu seçenek komut adından
**önce** yazılır: `makale --db proje2\data\makale.db status`.

### Kurulum ve seçimler

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `init` | `--title` (zorunlu), `--brief`, `--journal`, `--language en (varsayılan)\|tr\|de\|fr\|es`, `--style ieee (varsayılan)\|apa\|nature\|vancouver\|ama\|chicago\|harvard\|mla`, `--type research\|review\|systematic\|meta\|short\|case\|conceptual\|methods\|conference`, `--abstract-words N`, `--keywords 3-5`, `--years 2015-2025`, `--access all|oa|journals|gold,hybrid,...`, `--max-refs N`\|oa\|journals\|gold,hybrid,...` | Veritabanı, rol config'leri, `.mcp.json`, `bulgular/`. Verilmeyen seçim sorulur. |
| `language [KEY]` | | Makale dilini göster/seç. Yazılmış bölümler çevrilmez (uyarır). |
| `style [KEY\|dosya.csl]` | `--family numeric\|author-date\|author-page` (özel CSL'de zorunlu) | Atıf stilini göster/seç |
| `type [KEY]` | | Makale tipini göster/seç |
| `outline-template` | `--apply` | Tipe göre iskelet; `--apply` ana hat boşsa kaydeder |
| `literature` | `--years`, `--access` | Literatür kapsamı. Yalnızca `--years` verilirse erişim korunur. |
| `abstract` | `--words N` (50–1000), `--keywords 3-5\|5` (1–15) | Özet sınırları ve durumu |
| `highlights` | `--words N` (5–40), `--count N` (3–5) | Öne çıkan sınırları ve durumu |
| `glossary [TERİM]` | `--avoid "a,b"`, `--note`, `--delete` | Terim sözlüğü: listele / ekle / sil |
| `coverage` | `--min N` | Bölüm kapsamı; `--min` eşiği ayarlar |
| `roles` | | `roles/*.json` ve `.mcp.json`'u yeniden üretir |

### Kaynak ve veri

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `add-doi DOI` | `--no-pdf`, `--reason "gerekçe"` | Crossref metadata + OpenAlex özeti (sayfa 0) + varsa OA PDF. Kapsam dışı eser yalnızca `--reason` ile eklenir. |
| `add-pdf YOL` | `--doi`, `--title`, `--offline` | Yerel PDF (sayfa sayfa saklanır). `--offline`: Crossref'e bağlanmaz. |
| `related "SORGU"` | `-k 8`, `--from-year`, `--to-year` | OpenAlex araması (kapsam uygulanır, yıllar yalnızca daraltır). Sonuçlar eklenmez. |
| `chain DOI` | `--direction backward\|forward`, `-k 10` | Atıf zinciri |
| `sources` | | Kaynak listesi |
| `prisma` | `--out out/literatur_taramasi.md` | Tarama kaydı raporu |
| `embed` | | Notları anlam araması için indeksler (`.[semantic]` gerekli) |
| `add-results [KLASÖR]` | `--name AD` | Boş: sabit `bulgular/` klasörünü içe aktarır. Klasör verilirse ek kaynak olarak alır (bulgu kaynağı sayılmaz). |
| `add-data YOL` | | Veri dosyasını `data/datasets/` altına kopyalar (Yöntem/Tartışma için) |
| `add-figure YOL` | `--label fig:ad` (zorunlu), `--caption` (zorunlu), `--notes N-0001,N-0002`, `--data dosya.csv` | Hazır şekil (png/jpg/pdf) |
| `caption ETİKET "METİN"` | | Tablo/şekil başlığı |
| `objects` | | Şekil/tablo/denklem listesi |

### Orkestratör

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `run AŞAMA` | `--go`, `--parallel 3`, `--budget 1.0`, `--force` | Aşamalar aşağıda. `--force`: write (bulgu klasörü boş), review (şekil/tablo hatası; bu turda zaten "kabul"/"ret" kararı var), decide (iki hakem raporu yok), revise (bu turun raporları editör kararını bekliyor), abstract / copyedit / cover ("kabul" kararı yok) kapılarını aşar. |

| Aşama | Rol (model) | Ne yapar | Kapı |
|---|---|---|---|
| `plan` | planner (opus) | Ana hat yoksa: ana hat, sözlük, stil rehberi, kaynak görevleri, veri tipinde deney planı (soru sormaz) | literatür kapsamı |
| `experiment` | engineer (opus) ║ reviewer1 + reviewer2 | Deney hattının sıradaki adımı: design → design_review → build → review (≤2 tur) → fix → main; hat bitince açık deney istekleri | koşu sırası kodda zorunlu (aşağıya bakın) |
| `research` | researcher (haiku) | Eşiğin altındaki bölümler + açık kaynak istekleri | dil, stil, tip, literatür kapsamı |
| `write` | writer (opus) | `todo` durumundaki bölümler | dil, stil, tip; veri tiplerinde `bulgular/` dolu; başlamış deney hattı ana eğitime ulaşmış |
| `cards` | summarizer (haiku) | Metni olan her bölüm için kart | — |
| `verify` | verifier (haiku) | `draft` durumundaki bölümler | — |
| `review` | reviewer1 (opus) ║ reviewer2 (sonnet) | Makaleyi birleştirir, iki kör rapor | şekil/tablo hatası yok |
| `decide` | editor (opus) | Raporları birleştirir, gereksiz talepleri eler, karar verir | — |
| `revise` | writer (opus) | Açık sorunu olan bölümler | bekleyen deney isteği yok (write ve respond için de geçerli) |
| `abstract` | writer (opus) | Özet + öne çıkanlar | "kabul", boş bölüm/açık sorun yok, kelime ve anahtar kelime sınırı seçili |
| `copyedit` | copyeditor (sonnet) | Bölümler + özet | "kabul", özet güncel |
| `cover` | submission (sonnet) | Kapak mektubu gövdesi | "kabul", dergi seçili, özet güncel |
| `respond` | responder (opus) | Karar mektubunu maddelere ayırır, revize eder, yanıtlar (sırayla) | `response start` yapılmış |

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `auto` | `--budget 1.0`, `--max-cost 25`, `--parallel 3`, `--max-rounds 4`, `--pause-after A,B`, `--next` | Otopilot: aşamaları sormadan yürütür |
| `pause` | | Otopilotu aşama arasında duraklat |
| `guide [METİN]` | `--stage AŞAMA`, `--once`, `--remove ID` | Kullanıcı yönlendirmesi (oturum talimatlarına eklenir) |

### Kontrol ve rapor

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `status` | | Ana hat, görevler, açık sorun sayısı |
| `check [BÖLÜM]` | | Deterministik kontroller (+ bölüm verilmezse şekil/tablo kontrolü) |
| `lint [BÖLÜM]` | | Dil denetimi |
| `issues` | `--kind`, `--status open\|answered\|rejected` | Sorun kayıtları |
| `scores` | | Hakem puanları, eğilim, bayraklar |
| `usage` | | Token ve maliyet raporu |
| `office` | `--demo`, `--speed`, `--port 8765`, `--no-browser` | 3D ofis: süreci tarayıcıda canlı izle (yalnızca okur) |
| `assemble` | `--out out/manuscript.md` | Birleştirilmiş önizleme (yeni sürüm kaydeder) |

### Başvuru ve hakeme cevap

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `submission` | `--journal`, `--publisher free-format\|elsevier\|springer\|nature\|scientific-reports\|mdpi\|sage`, `--anonymous` / `--named` | Başvuru seçimleri (`run cover` öncesi) |
| `export [docx latex pdf]` | `--out export`, `--journal`, `--publisher`, `--anonymous` / `--named` | Başvuru paketi. Terminal yoksa üç seçim de bayrakla verilmeli. |
| `response [start\|status\|export] [MEKTUP]` | `--highlight` / `--no-highlight`, `--restart`, `--force`, `--out export`, biçimler | Karar mektubu (.docx/.pdf/.txt), durum, revizyon paketi |

### MCP sunucusu

| Komut | Seçenekler | Açıklama |
|---|---|---|
| `serve` | `--role planner\|researcher\|writer\|summarizer\|verifier\|reviewer1\|reviewer2\|copyeditor\|editor\|submission\|responder\|admin` | stdio MCP sunucusu. Normalde doğrudan çağrılmaz, `roles/*.json` üzerinden başlar. |

Herhangi bir rolle elle oturum açmak için:

```powershell
claude --mcp-config roles\<rol>.json --strict-mcp-config --model <opus|sonnet|haiku>
```

---

## Ortam değişkenleri

| Değişken | Varsayılan | Etkisi |
|---|---|---|
| `MAKALE_DB` | `data/makale.db` | Veritabanı yolu (`--db` önceliklidir). Rol config'lerine mutlak yol olarak yazılır. |
| `MAKALE_RESULTS_DIR` | `<proje kökü>/bulgular` | Sabit bulgu klasörünün yeri |
| `MAKALE_SEMANTIC` | `1` | `0`: anlam tabanlı aramayı kapatır |
| `MAKALE_EMBED_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | Yerel embedding modeli |
| `OPENALEX_API_KEY` | — | İsteğe bağlı OpenAlex anahtarı. E-posta gönderilmez. |
| `PYTHONIOENCODING` | `utf-8` (config'lerde) | Windows konsolunda Türkçe karakterler |

---

## Dil düzeltimi

`copyeditor` rolü (Sonnet), editör **kabul** kararı verdikten sonra çalışır. İçerik
değişecekken dil düzeltmek token israfıdır; kabulden önce çalıştırmak için `--force` gerekir.
Düzeltmeler doğrudan uygulanır, ama `copyedit_patch` korumalıdır:

| Değişirse | Sonuç |
|---|---|
| Atıf `[N-xxxx]`, sayı, tırnaklı alıntı, `[KAYNAK GEREKLİ]` | **Tüm yamalar reddedilir** (ondalık ayırıcı ve yüzde işaretinin biçim değişikliğine izin verilir) |
| İddianın gücü: nedensellik, ilişki, kesinlik, temkin, nicelik, anlamlılık, olumsuzluk ifadeleri | Yama uygulanır, `anlam_riski` kaydı açılır. Bu kayıt yazara değil **insana** gider: `makale issues --kind anlam_riski` |

Anlamı koruyan dil düzeltimi özeti, öne çıkanları ve kapak mektubunu **eskitmez**.

Model kullanmayan `lint` kontrolü şunları yakalar: sözlükteki kaçınılacak terimler (Türkçe ekler
için kök yazın), ilk geçtiği yerde açılmamış kısaltmalar, karışık ondalık/yüzde biçimi, çift boşluk.
Terim sözlüğünü planlayıcı doldurur, yazar ve dil editörü kullanır.

**Kendi cümlenle yaz (`kaynaktan_kopya`, hata düzeyinde):** yazar kaynağın cümlesini kopyalamaz; anlamı
kendi cümlesiyle ifade eder ve atıf verir. `run_checks`, tırnak dışındaki bir cümle kaynakla **8 ya da daha
fazla ardışık kelime** paylaşıyorsa hata verir. Karşılaştırma, atıf yapılan notların alıntısı ve kaynak
sayfasıyla yapılır; atıfsız cümleler de bölüme bağlı notların alıntılarıyla karşılaştırılır. Birebir
aktarım yalnızca kısa ve tırnak içinde (doğrudan alıntı) yapılabilir. Hakeme cevap yamaları da aynı
denetimden geçer.

**Yazar üslubu** (`run_checks` ve `lint`, 0 token, uyarı düzeyinde; yazar `apply_patch` ile düzeltir):

| Tür | Yakalanan |
|---|---|
| `uzun_cümle` | 30 kelimeyi aşan cümle |
| `iddialı_ifade` | kanıtlamaktadır, kesinlikle, şüphesiz, açıkça göstermektedir, her zaman, çığır açan, proves ... |
| `ai_kalıbı` | günümüzde, önemli bir rol oynamaktadır, ışık tutmaktadır, derinlemesine, bu bağlamda, delve, pivotal ... |
| `tekrar` | aynı cümle, aynı sözcükle başlayan ardışık cümleler, bölümde 3'ten fazla geçen 3 sözcüklü öbek |
| `kısaltma_tekrarı` | daha önce (önceki bölümlerde de) tanımlanmış kısaltmanın yeniden `Açık Adı (KISALTMA)` biçiminde yazılması |
| `akademik_fiil` | atıf yapılan notun kaynak düzeyine uymayan fiil |

**Kaynak düzeyi** (`add_note(..., level=)`, düzeltmek için `set_note_level`): araştırmacı her notu
işaretler, yazar akademik fiili buna göre seçer.

| Düzey | Anlamı | Fiil |
|---|---|---|
| 1 birincil | alıntı kaynağın kendi bulgusu | bulmuştur, saptamıştır, raporlamıştır / found, reported |
| 2 ikincil | kaynak başka bir çalışmanın bulgusunu aktarıyor | ... aktarmaktadır, ...'e göre / as reported by, according to |
| 3 üçüncül | derleme, kitap, ansiklopedi | özetlemektedir, ileri sürmektedir, tartışmaktadır / summarises, argues |

Eski notlar 1. düzey sayılır. Kalıp listeleri `src/makale/checks.py` içinde (`ASSERTIVE`, `AI_PATTERNS`).

## Hakem puanları ve pozitiflik yanlılığı

Hakem raporunda `scores` zorunludur: `overall` (1–10) ve isteğe bağlı `soundness` / `contribution` /
`clarity` (1–4). `submit_review` karar, puan ve sorun sayısı arasındaki tutarsızlıkları
**bayrak** olarak kaydeder. Örnekler: major sorun varken 8 ve üstü puan, birden çok major sorunla
"küçük revizyon" kararı, ilk turda hiç sorun bulmamak. Rapor reddedilmez, çünkü reddetmek
modeli yapay sorun üretmeye iter. Bunun yerine editör `review_scores` ile bayrakları ve tur
tur puan eğilimini görür. Editör gereksiz ya da yanlış talepleri `dismiss_issue` ile gerekçeli eler;
elenen talep yazara gitmez, hakem gerekçeyi sonraki turda görür.

## Makale dili ve atıf stili (varsayılan: İngilizce + IEEE)

`makale init` iki şey sorar: **makale dili** (varsayılan İngilizce; tr, de, fr, es) ve **atıf stili**
(varsayılan IEEE). Enter'a basılırsa ya da terminal yoksa varsayılanlar kaydedilir. Komut satırından da
verilebilir: `init --language tr --style apa`. Sonradan değiştirmek için `makale language` ve `makale style`
kullanılır. Hiç seçilmemiş bir projede de İngilizce ve IEEE geçerlidir; bu yüzden ikisi planlamayı engellemez
(makale tipi de seçilmezse araştırma makalesi geçerlidir). Ajanlar bu ayarları değiştiremez.

| Stil | Aile | Parantez içi | Cümle içi |
|---|---|---|---|
| apa (APA 7) | yazar-tarih | (Kaya, 2022) | Kaya (2022) |
| ieee | numaralı | [3] | Kaya et al. [3] |
| nature | numaralı, üst simge, ≤50 kaynak | ³ | Kaya et al.³ |
| vancouver | numaralı | (3) | Kaya et al. (3) |
| ama | numaralı, üst simge | ³ | Kaya et al.³ |
| chicago | yazar-tarih | (Kaya 2022) | Kaya (2022) |
| harvard | yazar-tarih | (Kaya, 2022) | Kaya (2022) |
| mla (MLA 9) | yazar-sayfa | (Kaya 14) | Kaya |
| `dergi.csl --family ...` | dergiye özel | | |

**Seçimin etkileri:**
- **Planlama:** stilin alanı ve kaynak sınırı (örneğin Nature için en fazla 50 kaynak) planlayıcının talimatına girer.
- **Yazım:** makale dili, numaralı stilde cümleyi yazar adı üzerine kurmama, alıntı kuralları.
- **Dil düzeltimi:** seçilen dilin yazım kuralları.
- **Kapak mektubu:** makale dilinde yazılır (atıf kuralları bu role verilmez, mektupta atıf yoktur).
- **Çıktı:** CSL dosyası ve yerelleştirilmiş terimler (et al./vd., References/Kaynakça, p./s.).

**Etiketler stilden bağımsızdır:** `[N-0001]` parantez içi atıf, `@N-0001` cümle içi atıftır. Stil
değişince metne dokunulmaz. Yazar adı ve yıl elle yazılmaz; `(Kaya, 2022)` veya `[3]` gibi elle
yazılmış atıflar `manual_citation` hatası olarak yakalanır.

## Makale tipi (planlamadan önce seçilir; varsayılan: araştırma makalesi)

`makale init` makale tipini de sorar (`--type`; Enter ya da terminal yoksa `research`). Sonradan `makale type` ile
değiştirilir. Hiç seçilmemiş bir projede araştırma makalesi geçerlidir; derleme vb. için açıkça seçin.

| Tip | İskelet | Tipik uzunluk / kaynak | Bulgular nereden |
|---|---|---|---|
| research | IMRaD | 4–8 bin kelime / 30–60 | **kullanıcının verisi** |
| review (survey) | tematik + taksonomi | 8–15 bin / 80–200 | literatür sentezi |
| systematic | PRISMA 2020 | 6–10 bin / 40–150 | tarama kaydı + literatür |
| meta | PRISMA + istatistik | 5–9 bin / 40–120 | **kullanıcının verisi** (etki büyüklükleri) |
| short | kısa IMRaD | 1,5–3 bin / 10–20 | **kullanıcının verisi** |
| case | vaka sunumu | 2–5 bin / 15–40 | **kullanıcının verisi** |
| conceptual | kuram + önermeler | 6–10 bin / 50–120 | literatür (ampirik iddia yok) |
| methods | yöntem + değerlendirme | 4–8 bin / 25–60 | **kullanıcının verisi** |
| conference | kısa IMRaD | 3–6 bin / 15–35 | **kullanıcının verisi** |

Uzunluk ve kaynak sayıları tipik aralıklardır; hedef derginin kuralı önceliklidir.

Tipin etkileri:
- **İskelet:** `makale outline-template --apply` önerilen iskeleti makale dilinde kurar.
- **Kapsam eşiği:** bölüm başına gereken not sayısı tipe göre değişir (derlemede 8, araştırmada 4). Bulgu (`kind: results`) ve yöntem (`kind: methods`) bölümleri eşikten muaftır: kapsam raporunda "muaf" görünür ve `run research` onlar için kaynak aramaz. Sistematik derlemenin Bulgular bölümü literatür sentezi olduğu için muaf değildir.
- **Talimatlar:** planlayıcı, yazar, araştırmacı ve hakemler tipe özgü kurallar alır.

### Bulgular yalnızca kullanıcının verisinden gelir

Veri gerektiren tiplerde Bulgular / Değerlendirme / Vaka Sunumu bölümleri `[bulgu]` olarak
işaretlenir (`kind: "results"`). Bu bölümlerde:
- Her sayı cümlede `[D:veri.csv]` etiketi taşımalı ve o veri dosyasında bulunmalıdır.
- Tek haneli sayılar dahil **her sayı** kontrol edilir (diğer bölümlerde `3 grup` gibi tek haneli sayılar yanlış alarm vermesin diye kontrol dışıdır).
- **Literatür notu `[N-xxxx]` bulgu sayısının kaynağı olamaz** (`results_need_data`). Başkasının bulgusunu kendi bulgun gibi sunmak engellenir.
- Tablo ve şekiller `data_file` ile kullanıcının verisine bağlı olmalıdır (`results_object_needs_data`).
- Bulgular **yalnızca sabit `bulgular/` klasöründen** okunur: bulgu bölümünde `[D:bulgular/...]` dışındaki veri etiketi `results_data_outside_folder` hatasıdır (`add-data` dosyaları Yöntem/Tartışma için kullanılabilir, bulgu kaynağı olamaz). Sistematik derlemede `[D:tarama]` geçerlidir.
- `bulgular/` klasöründe tablo, şekil ya da çıktı dosyası yoksa bu tiplerde yazım başlamaz (yalnızca kod yetmez).

### Bulgu klasörü (sabit: `bulgular/`)

Proje kökünde, `data/` klasörünün yanında **sabit** bir `bulgular/` klasörü vardır (`makale init` kurar).
Gerçekte elde ettiğiniz analiz kodunu ve sonuçlarını buraya koyun; bulgular yalnızca buradan okunur.

```
bulgular/
  kod/          analiz.py, model.R, defter.ipynb     → çalıştırılmaz, Yöntem için okunur
  tablolar/     ortalamalar.csv, regresyon.xlsx      → sonuç tabloları
  sekiller/     dagilim.png (+ dagilim.csv)          → şekiller
  ciktilar/     cikti.log, sessionInfo.txt           → test çıktıları, sürümler
  captions.csv  dosya;başlık                         → tablo/şekil başlıkları
  BENIOKU.txt   kullanım notu (içe aktarılmaz)
```

Alt klasör adları öneridir. **Elle içe aktarma gerekmez:** klasör değiştiğinde (dosya eklenince,
silinince ya da güncellenince) `run ...`, `check` ve ajan oturumu açılışında otomatik yeniden okunur.
Raporu hemen görmek için:

```powershell
.\.venv\Scripts\python -m makale add-results                           # sabit klasörü içe aktar + rapor
.\.venv\Scripts\python -m makale caption fig:sekiller_dagilim "Skor dağılımı"   # eksik başlık
```

Klasörün yeri: veritabanı `data/` içindeyse `data/../bulgular`, değilse veritabanının yanındaki
`bulgular/`. `MAKALE_RESULTS_DIR` ortam değişkeniyle değiştirilebilir. `makale add-results <başka_klasör>`
hâlâ çalışır ama o klasör yalnızca ek kaynaktır, bulgu bölümünü besleyemez.

| Dosya | Ne olur |
|---|---|
| `.csv` `.tsv` `.xlsx` | veri kaynağı; küçükler (≤30 satır, ≤10 sütun) doğrudan **makale tablosu** olur. Sayılar dosyadan birebir gelir, yazar yeniden yazmaz. Excel'de formüllerin hesaplanmış değeri alınır. |
| `.png` `.jpg` `.pdf` | makale şekli; aynı adlı CSV varsa (`grafik.png` + `grafik.csv`) o veriye bağlanır |
| `.py` `.R` `.ipynb` `.do` `.sps` … | **asla çalıştırılmaz**; yazar Yöntem bölümünü kodu okuyarak yazar (test, yazılım, parametre). Jupyter çıktıları da okunur. |
| `.txt` `.log` `.md` … | okunabilir kaynak (çıktı günlüğü, paket sürümleri) |
| diğerleri (`.sav`, `.rds` …) | atlanır, raporda listelenir |

- **Başlıklar:** klasör kökündeki `captions.csv` (`dosya;başlık`) ya da `<dosya>.caption.txt` dosyalarından alınır. Yazar ajan şekil başlığı yazamaz, çünkü görseli göremez. Klasörden gelen tabloların içeriğini de değiştiremez.
- **Veri etiketi:** `[D:bulgular/<dosya>]`, örneğin `[D:bulgular/tablolar/ortalamalar.csv]`. Klasör dışına çıkan yollar reddedilir.
- **Yeniden içe aktarma:** analiz güncellenince dosyaları `bulgular/` içinde değiştirmeniz yeterlidir. Tablo içerikleri güncellenir, elle verilen başlıklar korunur.

Tartışma bölümünde kendi bulgu `[D:...]` ile, literatürdeki karşılığı `[N-xxxx]` ile aynı cümlede
karşılaştırılabilir. Sistematik derlemede tarama sayıları `[D:tarama]` ile tarama kaydına karşı
doğrulanır. `[D:...]` etiketleri kaynakçaya girmez ve çıktıdan silinir.

## Özet (en son yazılır)

Özet ana hatta yer almaz; yazım ve revizyon aşamaları ona dokunmaz. Makalenin **son hâlini**
yansıtması için en sonda yazılır:

```
... → decide (kabul) → run abstract → run copyedit (özet dahil) → submission → run cover → export
```

- **Ne zaman:** `run abstract` ancak editör **kabul** kararından sonra çalışır. Araç düzeyinde de boş bölüm, `[KAYNAK GEREKLİ]` işareti veya açık sorun varken özet yazılamaz.
- **İçerik kuralları:** özetteki **her sayı** (tek haneliler dahil) makale gövdesinde geçmelidir; özet gövdede olmayan bir bulguyu raporlayamaz. Özette atıf, veri etiketi ve tablo/şekil anması olmaz. Anahtar kelime sayısı kullanıcının seçimine uymalıdır.
- **Anahtar kelime sayısı kullanıcıya sorulur:** `init` sırasında (`--keywords 3-5` ya da tek sayı `5`), sonradan `makale abstract --keywords ...`. Seçilmeden `run abstract` çalışmaz (varsayılan öneri 3-5). Tekrarlanan anahtar kelimeler ve 4 sözcükten uzun ifadeler reddedilir.
- **Kelime sınırı kullanıcıya sorulur:** `init` sırasında (`--abstract-words`), tipin varsayılanı önerilerek (araştırma 250, derleme 300, kısa bildiri 150). Sonradan `makale abstract --words N` ile değiştirilir. Seçilmeden `run abstract` çalışmaz.
- **Giriş, gelişme ve sonuç:** yazar ajan bir yapı rehberine göre yazar. *Giriş* (1–2 cümle) önemi ve boşluğu verir; *gelişme* amaç, yöntem ve gövdedeki sayılarla bulguları verir; *sonuç* (1–2 cümle) çıkarımı gövdeyle aynı temkin düzeyinde verir. Cümleler bağlaçlarla bağlanır. Yazar önce taslak yazar, geçişler ve tekrar açısından bir kez gözden geçirir, sonra kaydeder.
- **Kodla yapı kontrolü:** 4 cümleden az olan özet (giriş, gelişme ve sonuç kurulamaz) ve 40 kelimeyi aşan cümle reddedilir. Ardışık cümlelerin aynı sözcükle başlaması (zayıf geçiş) ve sınırın çok altında kalan özet için uyarı verilir. Sistematik derleme ve meta-analizde yapılandırılmış özet (Amaç / Yöntem / Bulgular / Sonuç) istenir; tüm başlıklar zorunludur.
- **Dil editörü** özetin akışını ve geçişlerini ayrıca güçlendirir; anlamı ve sayıları değiştiremez.
- **Eskime kontrolü:** özet yazıldıktan sonra bölümler değişirse özet **ESKİMİŞ** olur. Dil düzeltimi ve dışa aktarma bunu bildirir; özet yeniden yazılmadan dil düzeltimi yapılmaz. Dil düzeltiminin anlamı koruyan değişiklikleri özeti eskitmez.
- **Çıktı:** Word/LaTeX/PDF'te özet ve anahtar kelimeler başlığın altında yer alır. Durumu görmek için `makale abstract`.

### Öne çıkanlar (highlights)

`run abstract` görevinde yazar özetten sonra öne çıkanları da yazar (`write_highlights`).

```powershell
.\.venv\Scripts\python -m makale highlights                      # maddeler, durum, sınırlar
.\.venv\Scripts\python -m makale highlights --words 12 --count 4  # madde başına kelime, en fazla madde
```

- **Sınırlar:** en az 3, en fazla 5 madde (`--count` ile 3–5 arası). Madde başına kelime sınırı varsayılan 15'tir; dergi kuralına göre `--words` ile değiştirilir.
- **Reddedilen:** sınırı aşan madde, birden fazla cümle, atıf ya da veri etiketi, tablo/şekil anması, kısaltma tanımı, gövdede geçmeyen sayı, iddialı ifade, kalıp ifade, aynı madde.
- **Uyarı:** aynı sözcükle başlayan maddeler, özetten birebir kopyalanmış madde.
- **Eskime:** bölümler değişirse ESKİMİŞ olur; export uyarır.
- **Çıktı:** her başvuru paketinde ayrı `highlights.docx` / `.pdf`. Elsevier için 85 karakteri aşan maddeler HAZIRLIK.md'de uyarılır.

## Şekil, tablo ve denklemler

Numarayı yazar vermez, sistem verir. "Tablo 2" gibi elle yazılmış numaralar `manual_xref` hatasıdır.

| Yazım | Anlamı | Çıktı (tr / en) |
|---|---|---|
| `@tbl:demo` | metinde anma | Tablo 1 / Table 1 |
| `@eq:model` | denkleme anma | Denklem (1) / Equation (1) |
| `[[fig:akis]]` (ayrı satırda) | yerleşim | başlıklı şekil |

- **Şekiller:** kullanıcı ekler: `makale add-figure dosya.png --label fig:akis --caption "..." [--notes N-0001 | --data veri.csv]`
- **Tablolar:** yazar `add_table` ile ekler. Değerler `note_ids` notlarından ya da kullanıcının veri dosyasından gelmelidir (`makale add-data veri.csv`). Kaynakta olmayan sayı hata verir. CSV ayracı otomatik algılanır; noktalı virgüllü Türkçe CSV'de `3,4` ondalık sayı olarak okunur.
- **Denklemler:** yazar `add_equation` ile LaTeX olarak ekler.
- **Numaralandırma:** şekil ve tablolar ilk anılış sırasına göre, denklemler yerleşim sırasına göre numaralanır.

`check_xrefs` / `makale check` (0 token) şunları yakalar:

| Hata | Açıklama |
|---|---|
| `undefined_ref` / `undefined_place` | tanımsız etikete atıf ya da yerleşim |
| `unplaced` / `unreferenced` | yerleştirilmemiş ya da metinde anılmamış nesne (denklemde yalnızca bilgi) |
| `duplicate_place` | aynı nesne iki kez yerleştirilmiş |
| `placed_before_mention` | nesne ilk anıldığı yerden önce yerleşmiş |
| `order` | yerleşim sırası numara sırasıyla uyuşmuyor (Tablo 2, Tablo 1'den önce) |
| `missing_caption` / `missing_file` | başlık ya da şekil dosyası eksik |
| `value_not_in_source` / `unsourced_values` | tablo/şekil değeri kaynakta yok ya da kaynak verilmemiş |

Bu kontrolde hata varsa `run review` hakemlere göndermez (`--force` ile geçilebilir). Kaynakça ve
atıf sırası ayrıca denetlenmez: Pandoc ve CSL tarafından üretildiği için yapısal olarak doğrudur.

## Başvuru paketi: export (yayıncı şablonu + başlık sayfası + kapak mektubu)

```powershell
.\.venv\Scripts\python -m makale export                     # dergi, yayıncı ve anonimlik SORULUR
.\.venv\Scripts\python -m makale export docx latex pdf --journal "Sustainability" --publisher mdpi --anonymous
.\.venv\Scripts\python -m makale submission                 # seçimleri önceden yap/gör (run cover için gerekli)
```

Export her seferinde kullanıcıya üç şey sorar (önceki seçim varsayılan gelir): **hedef dergi adı**,
**yayıncı şablonu** (dergi adından tahmin edilir: Scientific Reports, Nature ..., MDPI dergileri) ve
**anonim yazar mı?** Terminal yoksa `--journal`, `--publisher` ve `--anonymous`/`--named` zorunludur.
Boş bırakılan dergi adı kabul edilmez.

```
export/
  free-format/  elsevier/  springer/  nature/  scientific-reports/  mdpi/  sage/
     manuscript.tex / .pdf / .docx   yayıncının LaTeX sınıfıyla (+ figures/, references.bib)
     title_page.docx / .pdf          yazarlar, kurumlar, ORCID, sorumlu yazar, kelime sayısı, beyanlar
     cover_letter.docx / .pdf        editöre mektup
     highlights.docx / .pdf          öne çıkanlar (en fazla 5 madde)
     HAZIRLIK.md                     eksik sınıf dosyası, uyarılar, yüklenecek dosyalar listesi
```

| Klasör | LaTeX sınıfı | Not |
|---|---|---|
| `free-format` | article + authblk | ek dosya gerekmez |
| `elsevier` | elsarticle (`review`) | TeX dağıtımıyla gelir |
| `springer` | sn-jnl (`sn-basic` / `sn-mathphys-num`) | Springer Nature şablonu |
| `nature` | sn-jnl (`sn-nature`) | Nature stilini (`makale style nature`) önerir |
| `scientific-reports` | wlscirep | özet ≤200 kelime uyarısı |
| `mdpi` | Definitions/mdpi (dergi anahtarı addan, ör. Applied Sciences → `applsci`) | numaralı atıf ister |
| `sage` | sagej (`sageh` / `sagev`) | `running_title` kullanılır |

**Yayıncı sınıfları:** sn-jnl, mdpi, sagej ve wlscirep lisans gereği pakete gömülmez. Resmi şablonu
`data/templates/<yayıncı>/` altına açın (ör. `data/templates/mdpi/Definitions/mdpi.cls`); export oradan
kopyalar. Sınıf yoksa `.tex` yine üretilir, PDF atlanır ve `HAZIRLIK.md` nereden indirileceğini yazar.
Word için `data/templates/<yayıncı>/reference.docx` (yoksa `data/templates/reference.docx`) kullanılır.
Atıflar citeproc ile seçili CSL'e göre metne işlenir; `references.bib` de pakettedir.

**Yeni dergi/yayıncı şablonu** eklemek için Claude Code'da `dergi-sablonu-ekle` skill'i kullanılır
(`.claude/skills/dergi-sablonu-ekle/`): şablonu koda kalıcı olarak ekler ve test eder.

**Yazar bilgileri `yazarlar.json`** (proje kökü; ilk export'ta şablonu oluşur, doldurulmadan export
çalışmaz). Ajanlar bu dosyayı **göremez**:

```json
{
  "authors": [{"name": "Ayşe Yılmaz", "affiliations": [1], "email": "ayse@uni.edu.tr",
               "orcid": "0000-0001-2345-6789", "corresponding": true}],
  "affiliations": ["Psikoloji Bölümü, ... Üniversitesi, Bitlis, Türkiye"],
  "running_title": "", "funding": "", "conflicts": "", "acknowledgements": "",
  "author_contributions": "", "data_availability": "", "ethics": ""
}
```

**Yapay zekâ kullanım beyanı (sabit):** her başvuru ve revizyon paketinde, beyanların sonunda şu metin
yer alır. Metin kodda sabittir (`submission.AI_STATEMENT`); ajanlar yazamaz ya da değiştiremez,
`yazarlar.json` ile de değiştirilemez, model yorum ekleyemez. Kimlik vermediği için anonim makalede de bulunur.

| Dil | Başlık | Metin |
|---|---|---|
| tr | Yapay zekâ kullanım beyanı | Yapay zekâ (Claude, Anthropic), dil düzeltimi ve LaTeX'e dönüşüm işlemlerinde kullanılmıştır. Tüm hesaplamalar yazarlar tarafından gerçekleştirilmiştir. Tüm sorumluluk kabul edilmektedir. |
| en (ve diğer diller) | Declaration of AI use | Artificial intelligence (Claude, Anthropic) was used for language editing and conversion to LaTeX. All calculations were performed by the authors. The authors accept full responsibility. |

**Anonim (çift kör) başvuru:** makale dosyalarında (tex/pdf/docx) yazar adı, kurum, e-posta, teşekkür,
finansman ve yazar katkıları **bulunmaz**; bunlar yalnızca başlık sayfasına yazılır. Kimlik vermeyen
beyanlar (veri erişilebilirliği, etik, çıkar çatışması) makalede kalır. Metinde yazar soyadı, kurum adı
ya da "our previous study / önceki çalışmamız" gibi ifadeler varsa uyarı verilir.

**Kapak mektubu:** gövdeyi `submission` rolü yazar (`makale run cover --go`). Tarih, hitap, standart
beyanlar (özgünlük, başka dergide değerlendirmede olmama, tüm yazarların onayı, `conflicts` alanı,
anonimse çift kör notu) ve imza (sorumlu yazar, kurum, e-posta) kodla eklenir. Ajan mektubu yoksa ya da
ESKİMİŞse (bölümler veya hedef dergi değişti) başlık + özetten şablon mektup üretilir ve uyarılır.
Mektup makale dilindedir (tr/en; diğer dillerde İngilizce şablon).

## Hakeme cevap (dergiden karar geldikten sonra)

```powershell
.\.venv\Scripts\python -m makale response start karar_mektubu.docx   # PDF ya da .txt de olur; "vurgulu manuscript?" sorulur
.\.venv\Scripts\python -m makale run respond --go                    # responder rolü: maddeleri ayıklar, revize eder, yanıtlar
.\.venv\Scripts\python -m makale response                            # maddeler, yanıtlar, değişiklik yerleri
.\.venv\Scripts\python -m makale response export                     # revizyon paketi
.\.venv\Scripts\python -m makale response start yeni_mektup.pdf --restart   # açık turu yeni mektupla baştan başlat
```

- **Başlangıç:** hakeme gönderilen manuscript `export/<yayıncı>/` altında olmalıdır. `start` o anki makaleyi
  temel sürüm olarak saklar ve "vurgulanmış manuscript istiyor musunuz?" diye sorar. Terminal yoksa
  `--highlight` ya da `--no-highlight` verilmelidir.
- **Maddeler:** responder, mektuptaki her isteği `Editor` / `Reviewer N` altında ayrı madde olarak ekler.
  Madde metni mektupta birebir geçmezse reddedilir.
- **Yalnızca istenen yer değişir:** makaleye tek yazma yolu `revise_for_comment`'tir. Her yama bir maddeye
  bağlıdır. Bir yama en fazla 700 karakteri değiştirebilir ve en fazla 120 karakter değişmeyen bağlam taşıyabilir.
  Bir madde bir bölümün en fazla %35'ini değiştirebilir. Bölümü baştan yazma (`write_section`, `apply_patch`),
  dil düzeltimi ve öne çıkanları yeniden yazma bu rolde yoktur. Özet yalnızca hakem isterse değişir.
- **Yeni kaynak gerekirse:** responder uydurmaz; `create_task('researcher', 'research', ...)` ile kaynak ister ve
  maddeyi açık bırakır. `run research --go` isteği karşılar, ardından `run respond --go` tekrar çalıştırılır.
- **Yanıt üslubu:** her madde `revised` / `clarified` / `declined` olarak yanıtlanır. Şunlar reddedilir: sert ya da
  savunmacı ifadeler ("yanlış anlamış", "zaten belirtmiştik", "obviously", "clearly"), iddialı ifadeler,
  yapılmamış değişikliği yapılmış gibi anlatmak, değişiklik kaydı olmadan `revised` demek. Uygulanmayan
  isteklerde saygılı bir ifade ve en az 30 kelimelik gerekçe zorunludur.
- **Çıktı (`export/<yayıncı>/revizyon_<n>/`):** revize `manuscript.*` (yayıncı şablonuyla), istendiyse
  `highlighted_manuscript.docx/.pdf` (eklenen/değişen metin sarı vurgulu) ve `response_to_reviewers.docx/.pdf`
  (editör ve hakem başlıkları altında yorum, yanıt ve değişikliğin yapıldığı bölüm). Gönderilmiş önceki
  sürüm yerinde kalır. Yanıtlanmamış madde varken export yapılmaz (`--force` ile yapılır).

## Yapay zekâ mühendisi (uygulama ve koşular)

`engineer` rolü araştırmanın uygulamasını kodlar: model, eğitim, simülasyon, analiz. Hakemden gelen
isteklere göre uygulamayı günceller, yeniden çalıştırır ve makale için tablo ve şekilleri üretir.
**Kod ve bulgu ayrı klasördedir:**

```
uygulama/                    KOD (mühendisin çalışma dizini; MAKALE_APP_DIR ile değiştirilebilir)
  GOREV.md                   ne yapılacak: amaç, veri, deneyler, metrikler, istenen tablo/şekiller
  makale_stil.py             dergi kalitesinde şekil/tablo yardımcısı
  requirements.txt  .venv/   bağımlılıklar (makale app install)
  veri/                      girdi verisi (içe aktarılmaz)
  .kosular/K-0001/           koşu günlüğü ve ham çıktı
bulgular/                    BULGULAR (yalnızca başarılı kayıtlı koşuların çıktıları buraya aktarılır)
  tablolar/  sekiller/  ciktilar/  ciktilar/kosular/K-0001.log  ciktilar/ortam.txt  captions.csv
```

### Deney hattı: kodlamadan önce tasarım hakemi, ana eğitimden önce kod hakemi (en fazla 2 tur)

```
design         TASARIM.md (literatürdeki boşluk [N-xxxx] → yöntem); kod yok
design_review  hakem 1 ║ hakem 2: yalnızca tasarım (tek tur; kodlamaya_gec | duzeltme_gerekli)
build   tasarım maddeleri: fixed / declined ── kod ── duman testi ── pilot   (açık tasarım maddesi varken ilerlemez)
                                              │
review  hakem 1: kod, yöntem, veri sızıntısı, istatistik, tekrarlanabilirlik ─┐
        hakem 2: yöntem-boşluk uyumu, baseline, BULGULAR YETERLİ Mİ? ─────────┤
                                                                              ▼
        madde yok ─────────────────────────────────────────────────────→ main
fix     her madde: fixed / declined (≥20 kelime gerekçe) → kod değiştiyse duman + pilot
        biri "duzeltme_gerekli" dediyse ve tur < 2 → review (tur 2: önceki maddeler + yanıtlar + kod farkı)
        değilse (ya da 2. tur bittiyse) ───────────────────────────────→ main
main    ana eğitim → bulgular/ (yalnızca bu koşu bulgu üretir) → done → makale run write
```

- **Literatürden yönteme:** mühendis, Plan ve Literatür aşamalarındaki brief ve notları (`search_notes`, `get_notes`)
  okur. `TASARIM.md` yedi bölümden oluşur: literatürdeki boşluk, yöntem ve gerekçesi, baseline, veri/bölme,
  metrik + tohum + istatistiksel test, planlanan tablo/şekiller, duman/pilot/ana yapılandırmaları. "Literatürdeki
  boşluk" bölümü en az bir `[N-xxxx]` notuna dayanmalıdır (hiç not yoksa tasarım geçmez). Bilinmeyen not kimliği
  ya da boş bölüm varken tasarım hakeme gitmez ve duman testi çalışmaz. `run experiment` brief, ana hat,
  doğrulanmış not ve `GOREV.md` 'Amaç' (ya da planlayıcının deney isteği) olmadan başlamaz (`--force`).
- **Tasarım hakemi (kodlamadan önce, tek tur):** iki hakem `TASARIM.md`'yi ve atıf yaptığı notları inceler
  (`verdict`: `kodlamaya_gec` ya da `duzeltme_gerekli`; major madde varken `kodlamaya_gec` verilemez). Maddeler
  build aşamasında yanıtlanır; kod hakemi 1. turda bu yanıtları da görür. Tasarım hakemi bitmeden duman testi
  çalışmaz.
- **Koşu sırası koddadır (`run_script(mode=...)`):** `smoke` tasarım tamam olmadan ve tasarım hakemi bitmeden çalışmaz. `pilot`, aynı kodla
  başarılı bir duman testi olmadan çalışmaz. `main`, aynı kodla başarılı bir pilot olmadan ve hakem döngüsü
  bitmeden çalışmaz. Kod parmak izi yalnızca kodu, yapılandırmayı ve `requirements.txt`'yi kapsar: kod
  değişirse duman ve pilot yeniden gerekir, `TASARIM.md`'yi düzeltmek gerektirmez.
- **Duman ve pilot çıktısı bulgu değildir:** bunlar `.kosular/` klasöründe kalır ve hakem incelemesinde kullanılır.
  Yalnızca ana koşu `bulgular/` klasörüne yazar. Betik modu `$MAKALE_MODE` değişkeninden okur:
  `cfg = ms.ayar(duman={...}, pilot={...}, ana={...})`.
- **Hakem raporu (`submit_code_review`):** `verdict` (`ana_egitime_gec` ya da `duzeltme_gerekli`), `sufficiency`
  (planlanan tablolar ve şekiller makale için `yeterli` mi `eksik` mi) ve maddeler (`kod`, `yontem`, `veri`,
  `istatistik`, `tekrarlanabilirlik`, `yeterlilik`) içerir. Major madde varken `ana_egitime_gec` verilemez.
  "Eksik" denirse neyin eksik olduğu `yeterlilik` maddesiyle yazılmalıdır. Hakemler aynı kör hakemlerdir; kodu
  `read_app_file` ile okurlar, ama koşu başlatamaz ve makalenin ana hattını göremezler.
- **Hat başlayınca** `write` ana eğitim bitene kadar bekler. Ana eğitimden önce açılmış deney istekleri (ör.
  planlayıcının deney planı) tasarıma dahil edilir ve ana koşuyla kapanır. Hat bittikten sonra gelen istekler
  (manuscript hakemi, hakeme cevap) hakem turu olmadan, yine duman → pilot → ana sırasıyla yapılır.
- `--force` (`makale app run ... --force`, `makale run write --force`) kapıları bilerek aşar; koşu yine kaydedilir.
- **Ana eğitimi orkestratör süresiz çalıştırır** (ajan oturumu MCP araç zaman aşımına takılırdı); betik ve
  argümanlar aynı kodla geçen pilottan alınır. Bitince mühendis yalnızca çıktıları kontrol edip başlık verir.
- **Cihaz seçimi (paylaşımlı makine):** her ana eğitimden önce terminalde anlık GPU doluluğu ve CPU yükü gösterilip
  sorulur: gpu / cpu / ikisi, hangi GPU'lar, GPU başına işçi, CPU işçi ve işçi başına çekirdek sayısı (Enter: mevcut
  seçim). Terminal yoksa (arka planda) seçim yapılmadan ana eğitim başlamaz: `makale app gpu 0,3 --gpu-workers 2
  --cpu-workers 4 --cpu-threads 4` (yalnız CPU: `makale app gpu cpu --cpu-workers 4`). Betik yalnızca seçilen
  GPU'ları görür (`CUDA_VISIBLE_DEVICES`); paralel işçi yuvalarını `ms.isciler()` verir, işçi başında
  `ms.isci_hazirla(yuva)` cihazı ve iş parçacığı sınırını kurar.

**Kayıtlı koşu:** betik yalnızca `run_script` aracıyla (ya da sizin `makale app run` komutunuzla) çalışır.
Betik çıktılarını `$MAKALE_OUT` altına yazar. Ana koşu başarılı biterse tablolar, şekiller ve çıktılar
`bulgular/` klasörüne kopyalanır. `runs` tablosuna kod parmak izi, komut, amaç, süre ve üretilen dosyalar
yazılır. Günlük `bulgular/ciktilar/kosular/<K-id>.log`, paket sürümleri `bulgular/ciktilar/ortam.txt`
olur, böylece Yöntem bölümü yazılım sürümlerini buradan alır. Başarısız ya da zaman aşımına uğrayan
koşunun çıktısı aktarılmaz.

**Uydurmaya karşı:**
- Mühendis oturumu `uygulama/` dizininde açılır. Yalnızca `Read, Edit, Write, Glob, Grep` vardır; kabuk ve
  web yoktur. Yazma izni `./**` ile sınırlıdır (`--permission-mode dontAsk`), yani `bulgular/` klasörüne ya da
  veritabanına doğrudan yazamaz. Bulgu dosyası yalnızca çalışan kodun çıktısıdır.
- Uygulama kodu Yöntem için okunur (`[D:uygulama/egit.py]`), ama bulgu bölümünü besleyemez.
  `uygulama/` içindeki CSV dosyaları makale tablosu olmaz.
- Bekleyen deney isteği varken `write`, `revise` ve `respond` çalışmaz. Böylece sonuç gelmeden metin
  yazılmaz (`--force` kapıyı aşar).

**Şekil kalitesi:** veri grafikleri **üretken görüntü modeliyle çizilmez**. PaperBanana gibi modeller
sayıları uydurabilir. Grafikler `makale_stil` ile deterministik matplotlib kullanılarak çizilir:

| Özellik | Ayrıntı |
|---|---|
| Boyut | Yayıncı sütun genişliği (mm): `ms.figur(sutun=1, 1.5 ya da 2)`. Elsevier, Springer, IEEE, Nature, Wiley, MDPI, T&F, Frontiers, ACM; hedef yayıncı seçiliyse otomatik |
| Biçim | 600 dpi PNG + vektör PDF (gömülü TrueType font, `pdf.fonttype 42`) + şeklin verisi CSV. Aynı adlı PNG/PDF tek şekildir |
| Görünüm | Okabe-Ito renk körü dostu palet + işaret/çizgi döngüsü (gri baskıda da ayırt edilir), sans-serif 7–8 pt, ince eksen, üst/sağ çerçeve yok, `ms.panel_etiketi` |
| Tekrarlanabilirlik | `ms.tohum(seed)`: random, numpy, torch, tensorflow |
| Kontrol | Mühendis her PNG'yi açıp gözle denetler. Başlığı `set_result_caption` ile kendisi verir: yalnızca neyin gösterildiğini yazar, yorum eklemez |

```python
import makale_stil as ms
ms.tohum(42); ms.stil()
fig, ax = ms.figur(sutun=1, oran=0.7)
ax.errorbar(epochs, ort, yerr=ss, label="Önerilen", capsize=2)
ax.set_xlabel("Epoch"); ax.set_ylabel("Doğruluk (%)"); ax.legend()
ms.kaydet(fig, "ogrenme_egrisi", veri={"epoch": epochs, "ortalama": ort, "ss": ss})
ms.tablo_kaydet(sonuclar, "karsilastirma", ondalik=3)
```

**Kavramsal yöntem diyagramı (isteğe bağlı):** mühendis bunu önce kodla çizer (matplotlib ya da graphviz).
Üretken diyagram için `pip install paperbanana` kurulmalı, API anahtarı tanımlanmalı ve
`MAKALE_DIAGRAM_BACKEND=paperbanana` ayarlanmalıdır. Bu durumda `draw_diagram` aracı açılır. Yöntem metni
dış servise (OpenAI/Gemini) gönderilir, bu yüzden bu seçenek varsayılan olarak kapalıdır. Yalnızca
kavramsal diyagram çizer, veri grafiği çizmez.

**Hakem döngüsü:** responder ya da editör, ek deney isteyen maddeyi
`request_experiment(istek, ref='R1-3')` ile mühendise iletir. Madde açık kalır. `run experiment --go`
isteği karşılar ve hangi koşunun (`K-xxxx`) hangi maddeyi karşıladığını raporlar. `run respond --go`
yeni `[D:bulgular/...]` dosyalarıyla metni ve yanıtı tamamlar. Mühendis yalnızca isteneni değiştirir.
Mevcut bir sonucu değiştiren bir düzeltme yaparsa bunu açıkça bildirir.

| Komut | Açıklama |
|---|---|
| `app init` / `app` | Klasörü kur / durum (kod parmak izi, son koşu, açık istekler, GOREV.md) |
| `app run BETİK --mode smoke\|pilot\|main --args "..." --purpose "..." --timeout SN [--force]` | Kayıtlı koşu (uzun ana eğitim için; ajan koşusu varsayılan 1800 sn) |
| `app reviews` | Deney hattı aşaması, kod hakemi kararları, yeterlilik, maddeler ve mühendis yanıtları |
| `app runs` · `app log K-0001` · `app install` | Koşu listesi (mod dahil) · günlük · `requirements.txt` → `uygulama/.venv` |

Ortam: `MAKALE_APP_DIR`, `MAKALE_RUN_TIMEOUT` (ajan koşusu, sn), `MAKALE_RUN_MAX_TIMEOUT`,
`MAKALE_DIAGRAM_BACKEND`. Mühendis oturumları uzun olabilir: `--budget` değerini artırın (ör. 5).

## Literatür araştırması

### Kapsam: tarih aralığı ve erişim türü (taramadan önce sorulur)

`makale init` dil ve atıf stilinin ardından literatür kapsamını da sorar. Komut satırından
`init --years 2015-2025 --access journals` ile verilebilir, sonradan `makale literature` ile
değiştirilebilir. Kapsam seçilmeden `run research` çalışmaz, planlayıcı da başlamaz.

### En fazla kaynak sayısı (planlamadan önce sorulur)

`makale init` (ya da seçilmemişse `makale auto`) makalenin **en fazla kaç kaynak** içereceğini sorar; makale
tipinin tipik aralığı önerilir (ör. araştırma 30–60). Komut satırından `init --max-refs 50` ya da
`makale literature --max-refs 50`. Seçilmeden planlama ve tarama başlamaz. Geçerli sınır, bu seçim ile atıf
stilinin sınırından (ör. Nature 50) küçük olanıdır:
- **Planlayıcı** bütçeyi bölümlere dağıtır, araştırma görevlerini buna göre açar.
- **Araştırmacı** her oturumda "kayıtlı X / en fazla N, kalan K" görür; sınır dolunca yeni kaynak eklenemez
  (`add_source_doi`, `add-doi`, `add-pdf` reddeder), yalnızca mevcut kaynaklardan not çıkarılır.
- **Yazar** en fazla N farklı kaynağa atıf yapar; birleştirme ve dışa aktarım aşımı uyarır.

Erişim iki ayrı düzeyde filtrelenebilir. OpenAlex tek sorguda ikisini birleştiremez, bu yüzden biri seçilir:
- **Dergi düzeyi:** makale hangi tür dergide yayımlandı?
- **Makale düzeyi (`oa_status`):** makalenin kendisi açık mı?

Hibrit dergi isteği dergi düzeyindedir. Makale düzeyindeki `hybrid`, abonelikli dergide **ücret ödenerek açık
yayımlanmış** makale demektir; aynı dergideki kapalı makaleler `closed` sayılır ve bu filtreyle gelmez.

| Erişim seçimi | Düzey | OpenAlex filtresi |
|---|---|---|
| `all` | — | filtre yok (depo, kitap, bildiri, kapalı erişim dahil) |
| `journals` | dergi | **hibrit/abonelikli dergiler + açık ve ücretsiz (diamond) dergiler, kapalı makaleler dahil**: `primary_location.source.type:journal` |
| `hybrid-journal` | dergi | yalnızca abonelikli/hibrit dergiler: `+ primary_location.source.is_oa:false` |
| `oa-journal` | dergi | yalnızca tam açık erişimli dergiler (gold + diamond): `+ primary_location.source.is_oa:true` |
| `oa` | makale | yalnızca açık makaleler: `oa_status` gold, diamond, hybrid, bronze, green |
| virgülle özel | makale | ör. `hybrid,diamond` (dergi ve makale türleri aynı seçimde karıştırılamaz) |

Eski `journals` ön ayarı makale düzeyinde uygulanıyordu ve hibrit dergilerdeki kapalı makaleleri dışarıda
bırakıyordu. Bu ayarla kaydedilmiş veritabanları okunurken dergi düzeyine çevrilir. Arama sonuçlarında her
eserin dergi türü (`hibrit-dergi` / `oa-dergi`) ve makale erişimi görünür.

**Kapalı makaleler hakkında:** hibrit dergilerdeki kapalı makalelerin tam metni otomatik indirilemez.
Araştırmacı bu makalelerden yalnızca özetten (sayfa 0) not çıkarabilir. Tam metin için kurum erişiminizle PDF'i
`makale add-pdf` ile ekleyin. Yeşil (`green`) kopyası olan makalelerde depo PDF'i otomatik denenir.

Makale düzeyi türlerin anlamı:
- **gold:** tamamen açık erişimli dergideki makale (yazar ücreti olabilir)
- **diamond:** okur ve yazar için ücretsiz dergideki makale
- **hybrid:** abonelikli dergide ücret ödenerek açık yayımlanmış makale
- **bronze:** yayıncı sitesinde ücretsiz okunabilir, açık lisansı yok
- **green:** depoda (arXiv, kurumsal arşiv) açık kopyası var
- **closed:** kapalı erişim. Tam metin otomatik indirilemez; kurum erişiminizle `makale add-pdf` kullanın.

Kapsam her aramaya ve atıf zincirine otomatik uygulanır. Ajan kapsamı sadece **daraltabilir**.
Kapsam dışı bir eser (ör. alanın kuramsal temel eseri) yalnızca `outside_range_reason` ile
(CLI'de `add-doi --reason`) eklenebilir ve gerekçe tarama raporuna yazılır. Geriye atıf zinciri,
kapsam dışında kalan en etkili eserleri ayrıca listeler. Sonuçlarda her eserin erişim türü görünür
(`hybrid+PDF hibrit-dergi`: tam metin indirilebilir). Tarama raporu (`makale prisma`) kapsamı başlıkta belirtir.

### Akış

```
section_coverage → (eksik bölümler + rollerin açık kaynak istekleri) → run research
   find_related_work / citation_chain  → tarama kaydına 'bekliyor' olarak girer
   add_source_doi                      → Crossref metadata + özet (sayfa 0) + açık erişim PDF (sayfa 1..n)
   screen(doi,'hariç',gerekçe)         → elenenler gerekçesiyle kaydedilir
   add_note(..., sections=[...])       → alıntı doğrulanır, not bölüme bağlanır
→ section_coverage tekrar → run write (yazar önce get_section_notes kullanır)
```

| Özellik | Açıklama |
|---|---|
| Kapsam raporu | Bölüm başına bağlı / doğrulanmış / tam metinden not sayısı. Eşik: `makale coverage --min 5` |
| `run research` | Eşiğin altındaki bölümler ve planlayıcı/responder'ın `create_task` ile açtığı kaynak istekleri için araştırmacı oturumu açar |
| Açık erişim PDF | OpenAlex'teki OA bağlantılarından indirilir (`data/pdfs/`). PDF dönmeyen yayıncı sayfaları ve metinsiz taranmış PDF'ler reddedilir. Sonradan denemek için `fetch_fulltext` |
| Tarama kaydı | Her sorgu, sonuç sayısı, dahil/hariç kararı ve gerekçesi. `makale prisma` yöntem bölümü için Markdown rapor üretir |
| Atıf zinciri | `citation_chain(doi, 'backward' \| 'forward')`: kaynakça ve sonradan atıf yapanlar, en çok atıf alanlar önce |
| Anlam tabanlı arama | `pip install -e ".[semantic]"`: yerel çok dilli model (~220 MB, ilk kullanımda iner). Türkçe sorgu İngilizce notu bulur. Kelime aramasıyla RRF ile birleştirilir. Not metinleri dışarı gönderilmez. Kapatmak için `MAKALE_SEMANTIC=0` |

OpenAlex API anahtarı isteğe bağlıdır; varsa `OPENALEX_API_KEY` ortam değişkeni olarak verin.
E-posta gönderilmez.

## Roller

| Rol | Model | Araç | Görebildikleri / yapabildikleri | Nasıl çalışır |
|---|---|---|---|---|
| planner | opus | 23 | brief, ana hat, sözlük, notlarda arama, iskelet; araştırmacıya kaynak isteği (`create_task`) | elle oturum |
| researcher | haiku | 18 | tarama, atıf zinciri, kaynak ekleme, sayfa okuma, **doğrulanan** not, tarama kararı | `run research` |
| writer | opus | 34 | bağlam paketleri (`get_write_context`, `get_revise_context`), kendi bölümü, diğerlerinin **kartları**, notlar, kontroller, yama, tablo/denklem, özet, öne çıkanlar, sorunlara yanıt | `run write / revise / abstract` |
| summarizer | haiku | 4 | bölüm okuma, kart yazma | `run cards` |
| verifier | haiku | 13 | bağlam paketi (`get_verify_context`), kontroller, notlar, veri okuma, sorun açma, bölümü `checked` yapma | `run verify` |
| reviewer1 / reviewer2 | opus / sonnet | 11 | **sadece** birleştirilmiş makale, kriterler, diff, kendi raporu, kendi sorunlarına yanıtlar | `run review` |
| editor | opus | 25 | hakem raporları, puanlar, kartlar, sorunlar; karar, sorun ekleme (`log_issue`), gereksiz talebi eleme (`dismiss_issue`), kullanım raporu | `run decide` |
| copyeditor | sonnet | 10 | bağlam paketi (`get_copyedit_context`), sözlük, stil, lint, **yalnızca** korumalı dil yaması | `run copyedit` |
| submission | sonnet | 10 | başvuru seçimleri (salt okunur), özet, kartlar, bölümler; **yalnızca** kapak mektubu yazar | `run cover` |
| responder | opus | 27 | karar mektubu, hakem maddeleri, maddeye bağlı yama, yanıt, kaynak isteği | `run respond` |
| engineer | opus | 23 + dosya araçları | `uygulama/` içinde Read/Edit/Write/Glob/Grep (kabuk yok); literatür notları (salt okunur); TASARIM.md; **kayıtlı koşu** (smoke → pilot → main); kod hakemi maddelerine yanıt; bulgu başlığı; makale metnini değiştiremez | `run experiment` |
| admin | opus | 98 | tüm araçlar (kurulum ve hata ayıklama) | `.mcp.json` ile Claude Code |

Körlük **araç listesiyle** sağlanır: hakemler ana hattı, kartları, notların iç yapısını ve diğer
hakemin raporunu göremez. `get_reviews` yalnızca editörde (ve admin'de) vardır. Yazar kaynak ve not
ekleyemez. Testler bunu doğrular.

**Görev sorumlulukları çakışmaz:** revizyon görevlerini editör değil orkestratör açar; editörün
işi kararı vermek ve sorun listesini düzenlemektir (`log_issue`, `dismiss_issue`). Kaynak istekleri
yalnızca `researcher` rolüne açılır ve `run research` ile karşılanır.

**submission (başvuru hazırlayıcı):** editör **kabul** verdikten, özet güncelken ve kullanıcı hedef
dergiyi seçmişken (`makale submission`) çalışır: `makale run cover --go`. Kapak mektubunun gövdesini
makale dilinde yazar. Hedef dergiyi, şablonu ve anonimliği değiştiremez; yazar bilgilerini göremez.
`write_cover_letter` reddeder: selamlama/kapanış, atıf ya da veri etiketi, tablo/şekil anması, gövdede
geçmeyen sayı, 120–450 kelime dışı uzunluk, tek paragraf. Dergi hakkında bilinmeyen olgu (kapsam metni,
etki faktörü) uydurmaması talimatla istenir.

## Halüsinasyon katmanları

1. **Alıntı doğrulama:** `add_note` alıntıyı PDF metninde arar, bulamazsa notu reddeder.
2. **Kapalı dünya:** Yazar sadece `[N-0001]` notlarına atıf yapar. Yerleşik araçları (web, dosya) kapalıdır.
3. **Kaynakça kodla üretilir:** Uydurma kaynak teknik olarak mümkün değildir.
4. **Deterministik kontroller** (`checks.py`): bilinmeyen atıf, kaynakta olmayan sayı (TR/EN biçimleri), birebir olmayan alıntı, atıfsız sayı, kaynaktan tırnaksız kopya.
5. **Doğrulayıcı ajan:** iddia-not uyumu, abartı, nedensellik hataları.
6. **İnsan son okuma:** kaynağın yanlış yorumlanması tamamen otomatik yakalanamaz.

## Token tasarrufu

- Her görev **taze** bir `claude -p` oturumunda çalışır, bağlam birikmez.
- Araçlar kısa metin döndürür (`structured_output=False`, tekrar yok).
- Diğer bölümler için ~100 tokenlık kartlar kullanılır, revizyonlar yama ile yapılır.
- 2. tur hakemleri tam metin yerine diff okur.
- **Bağlam paketleri:** görevin açılış okumaları tek araç çağrısıdır (`get_write_context`, `get_revise_context`,
  `get_verify_context`, `get_copyedit_context`). Her tur o ana kadarki bağlamı yeniden gönderdiği için 6-7 ayrı
  okuma yerine tek çağrı hem tur hem token kazandırır; ajan bir okumayı atlayıp eksik bağlamla da yazamaz.
- **Göreve özel talimat:** rol, görev türü için kısa talimat tanımlıyorsa (`ROLES[rol]["task_instructions"]`)
  orkestratör sunucuyu `serve --task <tür>` ile açar (türev config: `roles/.gorev/`). Örnek: özet görevinde yazar
  tablo/şekil kurallarını, bölüm yazımında özet kurallarını almaz; mektubu maddelere ayıran hakeme cevap rolü
  yanıt üslubu kurallarını almaz. Elle açılan oturum tam talimatı görür.
- **Effort:** derin düşünme gerektirmeyen işler düşük `claude --effort` ile çalışır: dil editörü ve başvuru
  hazırlayıcı `medium` (`ROLES[rol]["effort"]`), revizyon yaması `medium`, mektubu maddelere ayırma `low`
  (`orchestrator.EFFORT_BY_KIND`). Bölüm yazımı, hakemlik ve karar Claude Code varsayılanında kalır; haiku
  rollerine bayrak verilmez.
- **Ölçüm:** her oturumun gerçek girdi/çıktı tokeni, önbellekten okunan/yazılan token, tur sayısı ve maliyeti
  `usage` tablosuna yazılır; araç çağrıları karakter olarak loglanır (`makale usage`). Bir değişikliğin
  kazancını görmek için aynı aşamayı önce/sonra çalıştırıp `tur ort` ve `girdi` sütunlarını karşılaştırın.

## Sorun giderme

| Belirti | Neden / çözüm |
|---|---|
| Ajan "ana hat boş", "kaynak yok" diyor ama veritabanı dolu | `roles/*.json` içindeki `MAKALE_DB` başka bir dosyayı gösteriyor. Proje kökünde `makale roles` çalıştırın. |
| `claude CLI bulunamadı (PATH)` | Claude Code'u kurun ya da PATH'e ekleyin. `run` yalnızca `--go` ile `claude`'u çağırır. |
| `Pandoc bulunamadı` / `Pandoc 3.x gerekli` | Pandoc 3 kurun: https://pandoc.org/installing.html |
| PDF üretilmiyor | `xelatex` yok ya da yayıncı sınıfı eksik; `export/<yayıncı>/HAZIRLIK.md`'ye bakın. |
| `run write` "bulgu klasöründe dosya yok" diyor | Veri gerektiren tiplerde `bulgular/` içinde tablo, şekil ya da çıktı olmalı (`makale add-results`). |
| `run abstract` / `copyedit` / `cover` çalışmıyor | Son editör kararı "kabul" değil ya da özet ESKİMİŞ; mesajdaki adımı yapın (`--force` kapıyı aşar). |
| `Başvuru seçimleri ... sorulamadı (terminal yok)` | Betikten çalıştırıyorsunuz: `--journal`, `--publisher`, `--anonymous`/`--named` verin. |
| `Görev alınmış durumda değil` | Görev zaten bitmiş ya da hiç alınmamış; `makale status` ile görevleri görün. Bitmeyen orkestratör görevleri `failed` olur; aşamayı yeniden çalıştırın. |
| Türkçe karakterler bozuk | `PYTHONIOENCODING=utf-8` (rol config'lerinde zaten var); PowerShell'de `chcp 65001`. |

## Dosyalar

```
src/makale/__main__.py     komut satırı (makale ...)
src/makale/db.py           şema (22 tablo), bağlantı (WAL), işlemler, sıralı kimlik
src/makale/roles.py        rol → araçlar, talimatlar, model
src/makale/server.py       rol bazlı MCP server + kullanım loglama
src/makale/tools.py        MCP araçları (98)
src/makale/deney.py        deney hattı: tasarım denetimi, duman/pilot/ana sırası, ana eğitim öncesi kod hakemi (≤2 tur)
src/makale/uygulama.py     uygulama/ klasörü, kayıtlı koşular, bulgulara aktarım + köken kaydı, isteğe bağlı diyagram
src/makale/app_template/   makale_stil.py (dergi kalitesinde şekil/tablo yardımcısı; uygulama/ içine kopyalanır)
src/makale/orchestrator.py aşamalar (12), görev kuyruğu, paralel claude -p işçileri
src/makale/checks.py       deterministik kontroller (model yok)
src/makale/xref.py         şekil/tablo/denklem numaralandırma ve sıra kontrolü
src/makale/ingest.py       PDF, Crossref, OpenAlex (arama, atıf zinciri, OA PDF)
src/makale/litscope.py     literatür kapsamı: tarih aralığı ve erişim türü
src/makale/semantic.py     isteğe bağlı çok dilli anlam araması
src/makale/assemble.py     birleştirme, numaralı atıf, kaynakça, diff
src/makale/citation.py     makale dili, atıf stilleri, önizleme, BibTeX/Pandoc dönüşümü
src/makale/articletype.py  makale tipleri: iskelet, uzunluk, bulgu kuralı, özet kuralları, rol talimatları
src/makale/results.py      sabit bulgu klasörü (bulgular/): otomatik eşitleme, içe aktarma (kod çalıştırılmaz)
src/makale/export.py       Pandoc kaynağı (gövde, kaynakça, beyanlar) + CSL
src/makale/submission.py   başvuru paketi: yayıncı LaTeX şablonları, başlık sayfası, kapak mektubu, anonimlik
src/makale/response.py     hakeme cevap: karar mektubu, maddeler, maddeye bağlı yama, revizyon paketi
scripts/mimari_diyagram.py mimari.svg + mimari.png üretir
.claude/skills/dergi-sablonu-ekle/   yeni yayıncı şablonu ekleme skill'i
roles/*.json, .mcp.json    rol başına MCP config'leri (makale init / roles üretir)
uygulama/                  araştırmanın uygulama kodu (yapay zekâ mühendisi); .kosular/ koşu günlükleri
bulgular/                  analiz sonuçları (kullanıcının ya da kayıtlı koşuların ürettiği)
data/                      makale.db, pdfs/, datasets/, figures/, templates/
tests/                     274 test (pytest)
```

## Sonraki adımlar

- Not çıkarmayı Claude API **Citations** özelliğiyle yapmak.
- `run all`: aşamaları zincirleyen, tur sınırlı tam döngü.
- Planlama aşamasını da orkestratöre almak (`run plan`).
