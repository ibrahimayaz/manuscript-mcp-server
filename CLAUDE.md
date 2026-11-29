# makale — geliştirici notları (Claude için)

Çok ajanlı makale yazım sistemi: SQLite ortak durum + rol bazlı MCP sunucusu + `claude -p` işçileri açan
deterministik orkestratör. Kullanıcı belgesi `README.md` (~77 KB): **bütünüyle okuma**; gerekiyorsa başlığa
`grep -n "^#" README.md` ile git ve yalnızca o bölümü oku.

## Komutlar
- Testler: `.venv/Scripts/python.exe -m pytest -q` (~90 sn, tamamı geçmeli). Tek dosya: `... -m pytest -q tests/test_x.py`
- CLI: `.venv/Scripts/python.exe -m makale <komut>` (`status`, `run <aşama> [--go]`, `auto`, `usage`, `roles`)
- Diyagram: `.venv/Scripts/python.exe scripts/mimari_diyagram.py` (rol/araç/aşama sayısı değişince güncelle)

## Dosya haritası (src/makale/)
| Dosya | İçerik |
|---|---|
| `roles.py` | rol → araç listesi, talimat, model; `task_instructions` (görev türüne özel kısa talimat), `effort` |
| `server.py` | `build_server(role, db, task)`: rolün araçlarını yayınlar, talimata dil/stil/tip kurallarını ekler, her çağrıyı `usage`'a loglar |
| `tools.py` | MCP araçlarının çoğu (bölüm, not, görev, kontrol, hakem, özet, bağlam paketleri `get_*_context`, `usage_report`) |
| `orchestrator.py` | `plan_stage` (aşama → `Job`), görev prompt'ları `_p_*`, `command_for` (claude -p bayrakları), `EFFORT_BY_KIND`, `_run_one` (token/tur kaydı) |
| `otopilot.py` | `makale auto`: aşamaları sırayla, kapılarla yürütür |
| `db.py` | şema (`SCHEMA`), eski DB'ler için `_ADDED_COLUMNS` göçü, `tx()` (BEGIN IMMEDIATE) |
| `checks.py`, `xref.py` | modelsiz deterministik kontroller (atıf, sayı, alıntı, üslup; şekil/tablo/denklem) |
| `response.py` / `submission.py` / `export.py` | hakeme cevap / başvuru paketi ve yayıncı şablonları / Pandoc kaynağı |
| `deney.py`, `uygulama.py` | yapay zekâ mühendisinin deney hattı ve kayıtlı koşular |
| `citation.py`, `articletype.py`, `litscope.py` | dil+atıf stili, makale tipi, literatür kapsamı kuralları (talimata eklenir) |
| `__main__.py` | CLI; `_write_role_configs` → `roles/*.json` ve `.mcp.json` |

## Kurallar ve tuzaklar
- **Yeni MCP aracı:** `tools.py`'de docstring'li fonksiyon (docstring = araç açıklaması, kısa tut) + `roles.py`'de
  ilgili rollerin listesine ekle (admin `ALL_TOOLS` ile otomatik alır). Körlük araç listesiyle sağlanır: hakemlere
  kart/ana hat/not aracı ekleme. README'deki araç sayıları (Mimari, Roller, Dosyalar) ve diyagram güncellenir.
- Araçlar kısa metin döndürür; JSON için `_j()` (sıkıştırılmış). Uzun içerik veritabanına yazılır.
- Yeni sütun: `SCHEMA` yerine (ya da yanında) `_ADDED_COLUMNS`'a ekle; yoksa eski veritabanları bozulur.
- Testler geçici dizinde çalışır (`conftest.py`: cwd, bulgular/, semantik arama kapalı).
- `claude` Windows'ta `claude.CMD`: alt sürece satır içi JSON verme, dosyaya yaz (`mcp_config_for`).
- Ana Claude Code oturumunda `makale` MCP'si kapalı (`.claude/settings.local.json`); admin rolü 98 araç yükler.
- Dil: kod yorumları, talimatlar ve kullanıcı mesajları Türkçe.
