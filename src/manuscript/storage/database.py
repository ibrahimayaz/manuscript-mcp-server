"""SQLite store: the single source of truth shared by every agent.

One database = one manuscript, so tools never carry a project id (fewer tokens). WAL mode lets several MCP
processes (one per agent session) share the same file safely.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

DEFAULT_DB_PATH = "data/manuscript.db"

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
    card         TEXT NOT NULL DEFAULT '',  -- ~100-token summary card
    version      INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'todo',  -- todo | draft | checked | final
    kind         TEXT NOT NULL DEFAULT '',      -- 'results': numbers ONLY from user data; 'methods': exempt from
                                                -- the note quota; 'introduction' / 'discussion': later writing waves
    card_version INTEGER NOT NULL DEFAULT -1    -- section version the card was written from (-1: none)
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
    claim      TEXT NOT NULL,               -- what the note says (interpretation)
    quote      TEXT NOT NULL,               -- verbatim quote from the source
    page       INTEGER,
    verified   INTEGER NOT NULL DEFAULT 0,  -- was the quote found in the source text
    created_by TEXT,
    sections   TEXT NOT NULL DEFAULT ''     -- related sections: ",1,2.3," (coverage report)
);

-- Literature search log (PRISMA-style reporting)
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
    doi       TEXT PRIMARY KEY,             -- lower case, without prefix
    title     TEXT NOT NULL,
    year      INTEGER,
    search_id INTEGER REFERENCES searches(id),  -- search that first found it
    decision  TEXT NOT NULL DEFAULT 'pending',   -- pending | included | excluded
    reason    TEXT NOT NULL DEFAULT '',
    source_id TEXT,
    updated   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Figures / tables / equations. Numbers are not stored: they are derived from the order in the text.
CREATE TABLE IF NOT EXISTS objects(
    label      TEXT PRIMARY KEY,            -- "fig:sleep", "tbl:demographics", "eq:model"
    kind       TEXT NOT NULL,               -- fig | tbl | eq
    caption    TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',    -- fig: file path, tbl: Markdown table, eq: LaTeX
    note_ids   TEXT NOT NULL DEFAULT '[]',  -- notes that source the values (JSON)
    data_file  TEXT,                        -- or a user-supplied data file (data/datasets/)
    created_by TEXT,
    origin     TEXT NOT NULL DEFAULT ''     -- 'user_results:<folder>': from the user's results folder
);

-- Files imported from results folders (code is never executed)
CREATE TABLE IF NOT EXISTS results_files(
    path   TEXT PRIMARY KEY,                -- "results/tables/t1.csv" (same as the [D:...] tag)
    folder TEXT NOT NULL,
    kind   TEXT NOT NULL,                   -- table | figure | code | text
    size   INTEGER NOT NULL,
    sha    TEXT NOT NULL,
    label  TEXT                             -- label of the generated table/figure
);

-- Glossary: preferred term and variants to avoid (terminology consistency)
CREATE TABLE IF NOT EXISTS glossary(
    term  TEXT PRIMARY KEY,
    avoid TEXT NOT NULL DEFAULT '[]',       -- JSON list
    note  TEXT NOT NULL DEFAULT ''
);

-- Note vectors for semantic search (optional)
CREATE TABLE IF NOT EXISTS note_vecs(
    note_id TEXT PRIMARY KEY REFERENCES notes(id),
    model   TEXT NOT NULL,
    vec     BLOB NOT NULL                   -- float32, normalised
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
    status     TEXT NOT NULL DEFAULT 'open',    -- open | claimed | done | failed (orchestrator job did not finish)
    claimed_by TEXT,
    result     TEXT,
    created    TEXT NOT NULL DEFAULT (datetime('now')),
    updated    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS issues(
    id         TEXT PRIMARY KEY,            -- "V-3", "R1-2", "E-1"
    section_id TEXT,
    origin     TEXT NOT NULL,               -- role that opened it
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

-- Decision letter from the journal: reviewer comments and the changes linked to each (response to reviewers)
CREATE TABLE IF NOT EXISTS rev_comments(
    id       TEXT PRIMARY KEY,              -- "R1.3", "E.1" (with round prefix: "2:R1.3")
    round    INTEGER NOT NULL,
    reviewer TEXT NOT NULL,                 -- "Editor", "Reviewer 1"
    ord      INTEGER NOT NULL,
    text     TEXT NOT NULL,                 -- verbatim from the letter
    response TEXT NOT NULL DEFAULT '',
    action   TEXT NOT NULL DEFAULT '',      -- revised | clarified | declined
    status   TEXT NOT NULL DEFAULT 'open'   -- open | answered
);

CREATE TABLE IF NOT EXISTS rev_changes(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    comment_id TEXT NOT NULL REFERENCES rev_comments(id),
    target     TEXT NOT NULL,               -- section id or 'abstract'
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
    cost_usd  REAL                          -- for the orchestrator's session records
);

-- App runs (AI engineer): recorded executions of a script inside app/.
-- Every generated file copied into results/ traces back here (which code, which command).
CREATE TABLE IF NOT EXISTS runs(
    id       TEXT PRIMARY KEY,              -- RUN-0001
    script   TEXT NOT NULL,                 -- path relative to app/
    args     TEXT NOT NULL DEFAULT '[]',    -- JSON list
    purpose  TEXT NOT NULL DEFAULT '',      -- why it ran (e.g. 'R1-3: repeat with 5 seeds')
    task_id  INTEGER,
    by_role  TEXT NOT NULL DEFAULT '',
    code_sha TEXT NOT NULL DEFAULT '',      -- fingerprint of the app code at run time
    status   TEXT NOT NULL,                 -- running | ok | failed | timeout | interrupted
    exit     INTEGER,
    seconds  REAL,
    mode     TEXT NOT NULL DEFAULT 'main',  -- smoke | pilot | main (only the main run produces results)
    outputs  TEXT NOT NULL DEFAULT '[]',    -- files copied into results/ (JSON)
    log      TEXT NOT NULL DEFAULT '',      -- log file path
    started  TEXT NOT NULL DEFAULT (datetime('now')),
    pid      INTEGER                        -- process that runs it (a dead one: interrupted, e.g. by a shutdown)
);

-- User guidance (manuscript guide): appended to every session prompt of the matching stage.
-- stage '' = all stages; once=1: used once (active=0 after the stage actually runs).
CREATE TABLE IF NOT EXISTS guidance(
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    stage   TEXT NOT NULL DEFAULT '',
    text    TEXT NOT NULL,
    once    INTEGER NOT NULL DEFAULT 0,
    active  INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL DEFAULT (datetime('now')),
    used    TEXT
);

-- Code + pilot review BEFORE the main run (engineer-reviewer loop, at most 2 cycles)
CREATE TABLE IF NOT EXISTS code_reviews(
    cycle       INTEGER NOT NULL,
    reviewer    TEXT NOT NULL,
    verdict     TEXT NOT NULL,              -- proceed_to_main | needs_fixes (cycle 0 = design: proceed_to_coding)
    summary     TEXT NOT NULL DEFAULT '',
    sufficiency TEXT NOT NULL DEFAULT '{}', -- are the planned tables/figures sufficient for the paper (JSON)
    raw         TEXT NOT NULL DEFAULT '',
    pilot_run   TEXT,                       -- reviewed pilot run (RUN-xxxx)
    code_sha    TEXT NOT NULL DEFAULT '',
    created     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY(cycle, reviewer)
);

CREATE TABLE IF NOT EXISTS code_issues(
    id         TEXT PRIMARY KEY,            -- CR1-3 (reviewer 1), CR2-1 (reviewer 2)
    cycle      INTEGER NOT NULL,
    reviewer   TEXT NOT NULL,
    severity   TEXT NOT NULL,               -- major | minor
    kind       TEXT NOT NULL,               -- code | method | data | statistics | reproducibility | sufficiency
    file       TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL,
    suggestion TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',    -- open | fixed | declined
    response   TEXT NOT NULL DEFAULT ''
);
"""

# Columns added after the first release: (table, column, declaration)
ADDED_COLUMNS = [
    ("reviews", "overall", "INTEGER"),                      # 1-10 overall score
    ("reviews", "scores", "TEXT NOT NULL DEFAULT '{}'"),    # sub-scores + warning flags (JSON)
    ("notes", "sections", "TEXT NOT NULL DEFAULT ''"),
    ("sections", "kind", "TEXT NOT NULL DEFAULT ''"),
    ("objects", "origin", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "level", "INTEGER NOT NULL DEFAULT 1"),       # source level: 1 primary, 2 secondary, 3 review/book
    # real token usage of orchestrator sessions (claude -p JSON output; NULL on tool rows)
    ("usage", "in_tok", "INTEGER"),
    ("usage", "out_tok", "INTEGER"),
    ("usage", "cache_read", "INTEGER"),
    ("usage", "cache_write", "INTEGER"),
    ("usage", "turns", "INTEGER"),
    ("runs", "mode", "TEXT NOT NULL DEFAULT 'main'"),       # smoke | pilot | main
    ("sections", "card_version", "INTEGER NOT NULL DEFAULT -1"),  # section version of the card (-1: none)
    ("runs", "pid", "INTEGER"),                                      # runner process (interrupted-run detection)
]


def default_db_path() -> Path:
    return Path(os.environ.get("MANUSCRIPT_DB", DEFAULT_DB_PATH)).resolve()


class Database:
    """One open manuscript database. Creates the schema and applies column migrations on open."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.executescript(SCHEMA)
        self._add_missing_columns()

    def _add_missing_columns(self) -> None:
        for table, col, decl in ADDED_COLUMNS:
            cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    # ── raw SQL ──
    def execute(self, sql: str, params: Iterable[Any] | dict = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> sqlite3.Cursor:
        return self._conn.executemany(sql, rows)

    def executescript(self, script: str) -> sqlite3.Cursor:
        return self._conn.executescript(script)

    @contextmanager
    def transaction(self) -> Iterator[Database]:
        """Takes the write lock up front (prevents races between parallel agents)."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── key/value settings ──
    def get_meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def next_id(self, table: str, prefix: str, width: int) -> str:
        """Sequential id such as 'N-0007'. Call inside transaction()."""
        row = self._conn.execute(
            f"SELECT id FROM {table} WHERE id LIKE ? ORDER BY length(id) DESC, id DESC LIMIT 1",
            (prefix + "%",),
        ).fetchone()
        n = int(row["id"][len(prefix):]) + 1 if row else 1
        return f"{prefix}{n:0{width}d}" if width else f"{prefix}{n}"
