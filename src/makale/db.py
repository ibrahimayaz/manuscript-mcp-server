"""SQLite deposu: tüm ajanların paylaştığı tek gerçek kaynak.

Bir veritabanı = bir makale. Böylece araçlar proje kimliği taşımaz (daha az token).
WAL modu, birden fazla MCP sürecinin (her oturum bir süreç) aynı dosyayı
güvenle paylaşmasını sağlar.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sections(
    id           TEXT PRIMARY KEY,          -- "1", "2.3" ...
    ord          INTEGER NOT NULL,
    title        TEXT NOT NULL,
    goal         TEXT NOT NULL DEFAULT '',
    target_words INTEGER,
    text         TEXT NOT NULL DEFAULT '',
    card         TEXT NOT NULL DEFAULT '',  -- ~100 tokenlık özet kartı
    version      INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'todo',  -- todo | draft | checked | final
    kind         TEXT NOT NULL DEFAULT ''       -- 'results': sayılar YALNIZCA kullanıcının verisinden; 'methods': yöntem (not eşiğinden muaf)
);

CREATE TABLE IF NOT EXISTS sources(
    id          TEXT PRIMARY KEY,           -- "S-001"
    title       TEXT NOT NULL,
    authors     TEXT NOT NULL DEFAULT '',
    year        INTEGER,
    venue       TEXT NOT NULL DEFAULT '',
    doi         TEXT,
    path        TEXT,
    meta_origin TEXT NOT NULL DEFAULT 'manual'   -- manual | crossref
);

CREATE TABLE IF NOT EXISTS pages(
    source_id TEXT NOT NULL REFERENCES sources(id),
    page      INTEGER NOT NULL,
    text      TEXT NOT NULL,
    PRIMARY KEY(source_id, page)
);

CREATE TABLE IF NOT EXISTS notes(
    id         TEXT PRIMARY KEY,            -- "N-0001"
    source_id  TEXT NOT NULL REFERENCES sources(id),
    claim      TEXT NOT NULL,               -- notun söylediği (yorum)
    quote      TEXT NOT NULL,               -- kaynaktan birebir alıntı
    page       INTEGER,
    verified   INTEGER NOT NULL DEFAULT 0,  -- alıntı kaynak metninde bulundu mu
    created_by TEXT,
    sections   TEXT NOT NULL DEFAULT ''     -- ilgili bölümler: ",1,2.3," (kapsam raporu için)
);

-- Literatür tarama kaydı (PRISMA benzeri raporlama için)
CREATE TABLE IF NOT EXISTS searches(
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL DEFAULT (datetime('now')),
    role      TEXT NOT NULL,
    engine    TEXT NOT NULL,                -- openalex | openalex:backward | openalex:forward
    query     TEXT NOT NULL,
    filters   TEXT NOT NULL DEFAULT '',
    n_results INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS screening(
    doi       TEXT PRIMARY KEY,             -- küçük harf, öneksiz
    title     TEXT NOT NULL,
    year      INTEGER,
    search_id INTEGER REFERENCES searches(id),  -- ilk bulunduğu tarama
    decision  TEXT NOT NULL DEFAULT 'bekliyor', -- bekliyor | dahil | hariç
    reason    TEXT NOT NULL DEFAULT '',
    source_id TEXT,
    updated   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Şekil / tablo / denklem. Numara saklanmaz: her seferinde metindeki sıradan hesaplanır.
CREATE TABLE IF NOT EXISTS objects(
    label      TEXT PRIMARY KEY,            -- "fig:uyku", "tbl:demografi", "eq:model"
    kind       TEXT NOT NULL,               -- fig | tbl | eq
    caption    TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',    -- fig: dosya yolu, tbl: Markdown tablo, eq: LaTeX
    note_ids   TEXT NOT NULL DEFAULT '[]',  -- tablo/şekil değerlerinin kaynağı olan notlar (JSON)
    data_file  TEXT,                        -- veya kullanıcının verdiği veri dosyası (data/datasets/)
    created_by TEXT,
    origin     TEXT NOT NULL DEFAULT ''     -- 'user_results:<klasör>': kullanıcının bulgu klasöründen
);

-- İçe aktarılan bulgu klasörlerinin dosyaları (kod asla çalıştırılmaz)
CREATE TABLE IF NOT EXISTS results_files(
    path   TEXT PRIMARY KEY,                -- "bulgular/tablolar/t1.csv" ([D:...] etiketiyle aynı)
    folder TEXT NOT NULL,
    kind   TEXT NOT NULL,                   -- table | figure | code | text
    size   INTEGER NOT NULL,
    sha    TEXT NOT NULL,
    label  TEXT                             -- oluşturulan tablo/şekil etiketi
);

-- Terim sözlüğü: tercih edilen terim ve kaçınılacak varyantları (dil tutarlılığı)
CREATE TABLE IF NOT EXISTS glossary(
    term  TEXT PRIMARY KEY,
    avoid TEXT NOT NULL DEFAULT '[]',       -- JSON liste
    note  TEXT NOT NULL DEFAULT ''
);

-- Anlam tabanlı arama için not vektörleri (isteğe bağlı)
CREATE TABLE IF NOT EXISTS note_vecs(
    note_id TEXT PRIMARY KEY REFERENCES notes(id),
    model   TEXT NOT NULL,
    vec     BLOB NOT NULL                   -- float32, normalize edilmiş
);

CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    claim, quote, content='notes', content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts(rowid, claim, quote) VALUES (new.rowid, new.claim, new.quote);
END;
CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, claim, quote)
    VALUES ('delete', old.rowid, old.claim, old.quote);
END;
CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, claim, quote)
    VALUES ('delete', old.rowid, old.claim, old.quote);
    INSERT INTO notes_fts(rowid, claim, quote) VALUES (new.rowid, new.claim, new.quote);
END;

CREATE TABLE IF NOT EXISTS tasks(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    role       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',    -- open | claimed | done | failed (orkestratör görevi bitmedi)
    claimed_by TEXT,
    result     TEXT,
    created    TEXT NOT NULL DEFAULT (datetime('now')),
    updated    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS issues(
    id         TEXT PRIMARY KEY,            -- "V-3", "R1-2", "E-1"
    section_id TEXT,
    origin     TEXT NOT NULL,               -- rolü açan
    round      INTEGER NOT NULL DEFAULT 1,
    severity   TEXT NOT NULL,               -- major | minor | info
    kind       TEXT NOT NULL,
    text       TEXT NOT NULL,
    suggestion TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',    -- open | answered | resolved | rejected
    response   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS reviews(
    round    INTEGER NOT NULL,
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL,
    summary  TEXT NOT NULL,
    raw      TEXT NOT NULL,
    overall  INTEGER,
    scores   TEXT NOT NULL DEFAULT '{}',
    created  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY(round, reviewer)
);

CREATE TABLE IF NOT EXISTS decisions(
    round    INTEGER PRIMARY KEY,
    decision TEXT NOT NULL,
    summary  TEXT NOT NULL,
    created  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Dergiden gelen karar mektubu: hakem maddeleri ve her maddeye bağlı değişiklikler (hakeme cevap)
CREATE TABLE IF NOT EXISTS rev_comments(
    id       TEXT PRIMARY KEY,              -- "R1.3", "E.1" (tur önekiyle: "2:R1.3")
    round    INTEGER NOT NULL,
    reviewer TEXT NOT NULL,                 -- "Editor", "Reviewer 1"
    ord      INTEGER NOT NULL,
    text     TEXT NOT NULL,                 -- mektuptan birebir
    response TEXT NOT NULL DEFAULT '',
    action   TEXT NOT NULL DEFAULT '',      -- revised | clarified | declined
    status   TEXT NOT NULL DEFAULT 'open'   -- open | answered
);

CREATE TABLE IF NOT EXISTS rev_changes(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    comment_id TEXT NOT NULL REFERENCES rev_comments(id),
    target     TEXT NOT NULL,               -- bölüm kimliği ya da 'abstract'
    old        TEXT NOT NULL,
    new        TEXT NOT NULL,
    created    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS manuscripts(
    version INTEGER PRIMARY KEY,
    text    TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS usage(
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL DEFAULT (datetime('now')),
    role      TEXT NOT NULL,
    tool      TEXT NOT NULL,
    in_chars  INTEGER NOT NULL,
    out_chars INTEGER NOT NULL,
    cost_usd  REAL                          -- orkestratörün oturum kayıtları için
);

-- Uygulama koşuları (yapay zekâ mühendisi): uygulama/ içindeki betiğin kayıtlı çalıştırılması.
-- bulgular/ klasörüne aktarılan her üretilmiş dosyanın kökeni buradadır (hangi kod, hangi komut).
CREATE TABLE IF NOT EXISTS runs(
    id       TEXT PRIMARY KEY,              -- K-0001
    script   TEXT NOT NULL,                 -- uygulama/ içine göreli yol
    args     TEXT NOT NULL DEFAULT '[]',    -- JSON liste
    purpose  TEXT NOT NULL DEFAULT '',      -- neden çalıştırıldı (ör. 'R1-3: 5 tohumla tekrar')
    task_id  INTEGER,
    by_role  TEXT NOT NULL DEFAULT '',
    code_sha TEXT NOT NULL DEFAULT '',      -- uygulama kodunun parmak izi (koşu anı)
    status   TEXT NOT NULL,                 -- running | ok | failed | timeout
    exit     INTEGER,
    seconds  REAL,
    mode     TEXT NOT NULL DEFAULT 'main',  -- smoke (duman testi) | pilot | main (ana koşu: yalnızca bu bulgu üretir)
    outputs  TEXT NOT NULL DEFAULT '[]',    -- bulgular/ altına aktarılan dosyalar (JSON)
    log      TEXT NOT NULL DEFAULT '',      -- günlük dosyasının yolu
    started  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Kullanıcı yönlendirmesi (makale guide): ilgili aşamanın her oturum talimatına eklenir.
-- stage '' = tüm aşamalar; once=1: bir kez kullanılır (aşama gerçekten çalışınca active=0 olur).
CREATE TABLE IF NOT EXISTS guidance(
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    stage   TEXT NOT NULL DEFAULT '',
    text    TEXT NOT NULL,
    once    INTEGER NOT NULL DEFAULT 0,
    active  INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL DEFAULT (datetime('now')),
    used    TEXT
);

-- Ana eğitimden ÖNCE kod + pilot sonuç incelemesi (mühendis-hakem döngüsü, en fazla 2 tur)
CREATE TABLE IF NOT EXISTS code_reviews(
    cycle       INTEGER NOT NULL,
    reviewer    TEXT NOT NULL,
    verdict     TEXT NOT NULL,              -- ana_egitime_gec | duzeltme_gerekli (tur 0 = tasarım: kodlamaya_gec)
    summary     TEXT NOT NULL DEFAULT '',
    sufficiency TEXT NOT NULL DEFAULT '{}', -- planlanan tablo/şekiller makale için yeterli mi (JSON)
    raw         TEXT NOT NULL DEFAULT '',
    pilot_run   TEXT,                       -- incelenen pilot koşu (K-xxxx)
    code_sha    TEXT NOT NULL DEFAULT '',
    created     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY(cycle, reviewer)
);

CREATE TABLE IF NOT EXISTS code_issues(
    id         TEXT PRIMARY KEY,            -- KR1-3 (hakem 1), KR2-1 (hakem 2)
    cycle      INTEGER NOT NULL,
    reviewer   TEXT NOT NULL,
    severity   TEXT NOT NULL,               -- major | minor
    kind       TEXT NOT NULL,               -- kod | yontem | veri | istatistik | tekrarlanabilirlik | yeterlilik
    file       TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL,
    suggestion TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',    -- open | fixed | declined
    response   TEXT NOT NULL DEFAULT ''
);
"""


def db_path() -> Path:
    return Path(os.environ.get("MAKALE_DB", "data/makale.db")).resolve()


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p, timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


# Eski veritabanlarına sonradan eklenen sütunlar: (tablo, sütun, tanım)
_ADDED_COLUMNS = [
    ("reviews", "overall", "INTEGER"),          # 1-10 genel puan
    ("reviews", "scores", "TEXT NOT NULL DEFAULT '{}'"),  # alt puanlar + uyarı bayrakları (JSON)
    ("notes", "sections", "TEXT NOT NULL DEFAULT ''"),
    ("sections", "kind", "TEXT NOT NULL DEFAULT ''"),
    ("objects", "origin", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "level", "INTEGER NOT NULL DEFAULT 1"),
    # orkestratör oturumlarının gerçek token kullanımı (claude -p JSON çıktısı; araç satırlarında NULL)
    ("usage", "in_tok", "INTEGER"),
    ("usage", "out_tok", "INTEGER"),
    ("usage", "cache_read", "INTEGER"),
    ("usage", "cache_write", "INTEGER"),
    ("usage", "turns", "INTEGER"),
    ("runs", "mode", "TEXT NOT NULL DEFAULT 'main'"),  # smoke | pilot | main  # kaynak düzeyi: 1 birincil, 2 aktarılan, 3 derleme/kitap
]


def _migrate(con: sqlite3.Connection) -> None:
    for table, col, decl in _ADDED_COLUMNS:
        cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


@contextmanager
def tx(con: sqlite3.Connection):
    """Yazma kilidini baştan alan işlem (paralel ajanlarda yarış durumunu önler)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    else:
        con.execute("COMMIT")


def get_meta(con: sqlite3.Connection, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def next_id(con: sqlite3.Connection, table: str, prefix: str, width: int) -> str:
    """'N-0007' gibi sıralı kimlik üretir. tx() içinde çağrılmalı."""
    row = con.execute(
        f"SELECT id FROM {table} WHERE id LIKE ? ORDER BY length(id) DESC, id DESC LIMIT 1",
        (prefix + "%",),
    ).fetchone()
    n = int(row["id"][len(prefix):]) + 1 if row else 1
    return f"{prefix}{n:0{width}d}" if width else f"{prefix}{n}"
