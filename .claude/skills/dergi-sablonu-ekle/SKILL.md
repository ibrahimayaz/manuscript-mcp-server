---
name: dergi-sablonu-ekle
description: makale projesinin export'una yeni bir dergi/yayıncı LaTeX şablonu ekler ya da var olanı düzeltir (IEEE, Wiley, Taylor & Francis, Frontiers, Elsevier/Springer/MDPI varyantları vb.). "X dergisi için şablon ekle", "Y yayıncısına göre LaTeX çıkar", "export Z dergisini desteklemiyor", "şablonda yazar/özet/anahtar kelime yanlış çıkıyor" gibi isteklerde kullan. Tek seferlik export almak için değil (o `makale export`), şablon desteğini kalıcı olarak koda eklemek için.
---

# Dergi şablonu ekleme

Export deterministik koddur (`src/makale/submission.py`). Bu skill LaTeX'i elle **yazdırmaz**: yeni
yayıncıyı koda ekler, test eder, böylece sonraki tüm export'lar token harcamadan aynı çıktıyı verir.

## 0. Karar: yeni yayıncı mı, mevcut yayıncıya dergi mi?

Önce `submission.PUBLISHERS` anahtarlarına bak (free-format, elsevier, springer, nature,
scientific-reports, mdpi, sage).

| Durum | Yapılacak |
|---|---|
| Dergi mevcut bir yayıncının sınıfını kullanıyor (ör. Elsevier dergisi) | Sadece `guess_publisher()`'a eşleme ekle (gerekirse). Adım 5–6. |
| MDPI dergisi, anahtar listede yok | `MDPI_KEYS`'e `"dergi adı küçük harf": "cls anahtarı"` ekle. Anahtarı `Definitions/mdpi.cls` içindeki `\DeclareOption`/journal listesinden doğrula. Adım 5–6. |
| Yayıncının sınıfı farklı (`.cls` yok listede) | Tam akış: Adım 1–7. |
| Mevcut şablonda hata | İlgili `_front()` dalını düzelt, adım 5–6. |

Emin değilsen kullanıcıya sor: dergi adı ve hangi resmi LaTeX şablonunu kullandığı.

## 1. Resmi şablonu edin

- Resmi kaynağı bul (yayıncının "LaTeX author support/template" sayfası ya da Overleaf'teki resmi şablon).
  URL'yi `PUBLISHERS[...]["get"]` için not al.
- Sınıf dosyaları **lisans gereği `src/` içine gömülmez**. Kullanıcıdan şablonu
  `data/templates/<yayıncı-anahtarı>/` altına açmasını iste (ya da kullanıcı izin verirse sen indir).
  Export bu klasörü olduğu gibi çıktıya kopyalar (`reference.docx` hariç), alt klasörler korunur
  (ör. MDPI `Definitions/mdpi.cls`).
- TeX dağıtımında hazır gelen sınıflar (`kpsewhich <ad>.cls` sonuç veriyorsa) için kopya gerekmez.

## 2. Sınıfı oku: ön madde sözleşmesini çıkar

Şablonun örnek `.tex` dosyasını ve `.cls`'i oku, şunları not et:

- `\documentclass` seçenekleri: inceleme/çift satır aralığı modu (`review`, `submit`, `manuscript`...),
  numaralı vs. yazar-tarih atıf seçeneği, dergi seçici anahtar.
- Başlık, yazar, kurum, sorumlu yazar, e-posta, ORCID makroları ve **sıralaması**.
- Özet ve anahtar kelime biçimi: ortam mı (`\begin{abstract}`), makro mu (`\abstract{}`), anahtar
  kelime ayracı (`, ` / `; ` / ` \sep `).
- `\maketitle` gerekli mi, `\begin{document}`'tan önce mi sonra mı.
- Motor: pdflatex mi (çoğu), xelatex/lualatex mi.
- Sınıfın kendisi `natbib`/`biblatex`/`hyperref`/`babel` yüklüyor mu (çakışma riski).
- Önerilen CSL (ör. `nature`, `ieee`, `apa`), özet kelime sınırı.

## 3. `PUBLISHERS` kaydı (`src/makale/submission.py`)

```python
"ieee": {"name": "IEEE (IEEEtran)", "cls": "IEEEtran.cls", "engine": "pdflatex",
         "csl": "ieee",            # isteğe bağlı: önerilen CSL → stil farklıysa uyarı
         "numeric": True,          # isteğe bağlı: numaralı atıf zorunluysa uyarı
         "abstract_max": 250,      # isteğe bağlı: özet kelime sınırı uyarısı
         "get": "Nereden indirileceği + URL (HAZIRLIK.md'ye yazılır)"},
```

- Anahtar küçük harf, tireli; çıktı klasörü `export/<anahtar>/` olur.
- `cls`: çıktı klasörüne göre yol (`Definitions/mdpi.cls` gibi) ya da TeX dağıtımında aranacak ad.
  `None` yalnızca ek dosya gerektirmeyen biçimler içindir.

## 4. `_front()` dalı

`_front(pub, data, journal, L, fam)` üç parça döndürür: **`(pre, head, body)`**

- `pre`: `\documentclass[...]{...}` + `FONTS` + sınıfa özgü paketler. Pandoc'un `common.latex`
  parçası (tablolar, şekiller, citeproc tanımları), `amsmath`, `hyperref` sonra otomatik eklenir.
- `head`: `\begin{document}`'tan **önce** gelenler (başlık/yazar makroları çoğu sınıfta burada).
- `body`: `\begin{document}`'tan **sonra**, gövdeden önce gelenler (`\maketitle`, frontmatter ortamı...).

Yer tutucular (Pandoc değişkenlerine `fill()` çevirir):

| Yer tutucu | Anlamı |
|---|---|
| `@@TITLE@@` | makale başlığı |
| `@@ABSTRACT@@` | özet |
| `@@IFABSTRACT@@ ... @@ENDIF@@` | özet yoksa (henüz yazılmadıysa) arası atlanır; özet **ve anahtar kelimeler** bu bloğun içinde olmalı |
| `@@KEYWORDS:<ayraç>@@` | anahtar kelimeler, ayraçla birleştirilmiş (`@@KEYWORDS:, @@`, `@@KEYWORDS: \sep @@`) |

Kurallar:

- Kullanıcıdan gelen her metin (yazar adı, kurum, e-posta, dergi adı, running title) **`tex()`** ile
  kaçırılır. `&`, `_`, `%`, `'` içeren kurum/isimler test verisinde var.
- `$` işaretlerini normal yaz (`$^{1}$`): `fill()` bunları Pandoc için `$$`'a çevirir.
- **Anonim**: `data is None` → `authors`/`affs` boş listedir. Hiçbir isim, e-posta, kurum yazılmamalı.
  Sınıf boş yazar makrosu istiyorsa boş ver (`\author{}`), satırı silme.
- Sorumlu yazar: `_corr(data)` (her zaman bir tane var; yoksa ilk yazar atanmıştır). Etiketi
  `L_corr(L)` makale dilindedir.
- Yazar kurum numaraları `a["affiliations"]` içinde 1'den başlar; `affs` listesi 0 indekslidir.
- Ad/soyad ayrı isteniyorsa `_split_name(name)` → `(ad, soyad)`.
- Atıf ailesine göre sınıf seçeneği gerekiyorsa `fam` kullan (`"numeric"`, `"author-date"`,
  `"author-page"`); örnek: springer ve sage dalları.
- Dergi seçici anahtar gerekiyorsa MDPI örneğindeki gibi bir sözlük + yardımcı işlev yaz ve listede
  olmayan dergi için `export_submission`'a uyarı ekle (MDPI uyarısının yanına).
- Kaynakça citeproc tarafından metne işlenir; `\bibitem[\citeproctext]` satırları sonradan `\item[]`'e
  çevrilir. Sınıf `natbib`/`biblatex` yüklese de genelde sorun çıkmaz; çıkarsa `pre`'de sınıf
  seçeneğiyle kapat, gövde üretimine dokunma.
- Yeni dalı `raise ValueError(pub)` satırından önce, var olan dallara benzer biçimde ekle.

## 5. Diğer dokunma noktaları

- `guess_publisher()`: dergi adından yayıncı tahmini (yalnızca kesin ve belirgin eşlemeler).
- `src/makale/__main__.py` → `_submission_args` içindeki `--publisher` yardım metnine anahtarı ekle.
- `README.md`: `export/` klasör listesi ve "Klasör | LaTeX sınıfı | Not" tablosu; sınıf gömülmüyorsa
  "Yayıncı sınıfları" paragrafı.
- `submission.py` modül docstring'i: gömülmeyen sınıflar listesi.
- Word için yayıncıya özgü stil varsa `data/templates/<anahtar>/reference.docx` (isteğe bağlı).

## 6. Test ve doğrulama (hepsi geçmeden bitmiş sayma)

1. `tests/test_submission.py` → `test_latex_template_per_publisher` parametre listesine yeni satır ekle:
   sınıf satırı, bir yazar makrosu (Türkçe karakterli "Ayşe Yılmaz"), sorumlu yazar/e-posta işareti ve
   anahtar kelime makrosu beklentileriyle. Test anonim sürümde isim sızmadığını da otomatik denetler.
   Sınıfa özgü yardımcı işlev yazdıysan (dergi anahtarı vb.) `test_publisher_guess_and_mdpi_key`
   benzeri bir test ekle.
2. Testleri çalıştır:
   ```powershell
   .\.venv\Scripts\python -m pytest tests\test_submission.py -q
   ```
3. Gerçek derleme (projeyi değiştirmez, veritabanının geçici kopyasıyla çalışır):
   ```powershell
   $env:PYTHONIOENCODING='utf-8'; .\.venv\Scripts\python .claude\skills\dergi-sablonu-ekle\scripts\dene_export.py <anahtar> "<Dergi Adı>"
   ```
   İsimli ve anonim paketi üretir, anonim `.tex`'te isim sızıntısını, isimlide eksik bilgiyi ve
   chktex uyarılarını raporlar. Beklenen: iki `manuscript.tex` ve sınıf mevcutsa iki
   `manuscript.pdf`. Sınıf yoksa PDF'in **ATLANDI** olması ve HAZIRLIK.md'de `get` metninin görünmesi
   doğrudur; bu durumda kullanıcıya sınıfı `data/templates/<anahtar>/` altına koymasını söyle.
4. PDF derlendiyse ilk sayfasını aç (Read ile PDF) ve başlık, yazar sırası, kurum numaraları, sorumlu
   yazar, özet ve anahtar kelimelerin şablondaki örnekle aynı yerde olduğunu kontrol et.
   Not: proje veritabanında özet henüz yoksa özet bloğu `@@IFABSTRACT@@` nedeniyle görünmez; özet
   biçimi 1. adımdaki pytest ile doğrulanır.
5. Derleme hatasında `.log` dosyasındaki ilk `!` satırına bak. Tipik nedenler: sınıfın zaten yüklediği
   paketin farklı seçenekle tekrar yüklenmesi (`hyperref`, `babel`), eksik zorunlu makro (ör. sınıfın
   `\journal`, `\runninghead` beklemesi), yanlış motor.

## 7. Kullanıcıya rapor

Kısaca: eklenen yayıncı anahtarı, sınıf dosyasının nereye konması gerektiği (ve konup konmadığı),
test sonucu, derleme sonucu, kalan uyarılar (ör. önerilen CSL için `makale style <ad>`).
