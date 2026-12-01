"""Optional meaning-based note search (local, multilingual embeddings).

Install:  pip install -e ".[semantic]"   (fastembed + numpy; the model, ~220 MB, downloads on first use)
Disable:  MANUSCRIPT_SEMANTIC=0
Model:    MANUSCRIPT_EMBED_MODEL (default multilingual MiniLM: a Turkish query finds an English note)

Note texts never leave the machine. Vectors are stored in the note_vecs table; missing ones are filled in at
search time.
"""

from __future__ import annotations

import os
from typing import Callable, Sequence

from manuscript.storage.database import Database

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

# list of texts -> one vector per text
Embedder = Callable[[list[str]], Sequence[Sequence[float]]]


def model_name() -> str:
    return os.environ.get("MANUSCRIPT_EMBED_MODEL", DEFAULT_MODEL)


class FastEmbedEmbedder:
    """fastembed model, loaded on first use and shared per model name (loading is slow)."""

    _models: dict[str, object] = {}

    def __init__(self, model: str):
        self.model = model

    def __call__(self, texts: list[str]):
        m = self._models.get(self.model)
        if m is None:
            from fastembed import TextEmbedding
            m = self._models[self.model] = TextEmbedding(self.model)
        return list(m.embed(texts))


def default_embedder() -> Embedder | None:
    """The local embedder, or None when disabled or the optional dependencies are missing."""
    if os.environ.get("MANUSCRIPT_SEMANTIC", "1") == "0":
        return None
    try:
        import fastembed  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return None
    return FastEmbedEmbedder(model_name())


class SemanticIndex:
    """Note vectors in note_vecs (one row per note, tagged with the model that produced it)."""

    def __init__(self, db: Database, embedder: Embedder, model: str | None = None):
        self.db = db
        self.embedder = embedder
        self.model = model or model_name()

    @classmethod
    def open(cls, db: Database) -> SemanticIndex | None:
        """Index with the default embedder; None when semantic search is unavailable."""
        embedder = default_embedder()
        return cls(db, embedder) if embedder is not None else None

    def _embed(self, texts: list[str]):
        import numpy as np

        vecs = np.asarray(self.embedder(texts), dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return vecs / norms

    def index_missing(self) -> int:
        """Index notes without a vector (or with one from another model); returns how many."""
        rows = self.db.execute(
            "SELECT n.id, n.claim, n.quote FROM notes n LEFT JOIN note_vecs v ON v.note_id=n.id "
            "WHERE v.note_id IS NULL OR v.model!=?", (self.model,)).fetchall()
        if not rows:
            return 0
        vecs = self._embed([f"{r['claim']} {r['quote']}" for r in rows])
        with self.db.transaction():
            self.db.executemany("INSERT INTO note_vecs(note_id, model, vec) VALUES(?,?,?) "
                                "ON CONFLICT(note_id) DO UPDATE SET model=excluded.model, vec=excluded.vec",
                                [(r["id"], self.model, v.tobytes()) for r, v in zip(rows, vecs)])
        return len(rows)

    def search(self, query: str, k: int) -> list[tuple[str, float]]:
        """(note id, cosine similarity), best first."""
        import numpy as np

        self.index_missing()
        rows = self.db.execute("SELECT note_id, vec FROM note_vecs WHERE model=?", (self.model,)).fetchall()
        if not rows:
            return []
        mat = np.vstack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows])
        sims = mat @ self._embed([query])[0]
        top = np.argsort(-sims)[:k]
        return [(rows[i]["note_id"], float(sims[i])) for i in top]
