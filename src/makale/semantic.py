"""İsteğe bağlı anlam tabanlı not araması (yerel, çok dilli embedding).

Kurulum:  pip install -e ".[semantic]"   (fastembed + numpy; model ilk kullanımda ~220 MB indirilir)
Kapatmak: MAKALE_SEMANTIC=0
Model:    MAKALE_EMBED_MODEL (varsayılan çok dilli MiniLM; Türkçe sorgu İngilizce notu bulur)

Not metinleri dışarı gönderilmez; her şey yerelde hesaplanır.
Vektörler note_vecs tablosunda saklanır, eksik olanlar arama sırasında tamamlanır.
"""

from __future__ import annotations

import os
import sqlite3
from typing import Callable

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

_model = None
# Testlerde sahte embedder enjekte etmek için: list[str] -> list[list[float]]
_embedder: Callable[[list[str]], list] | None = None


def model_name() -> str:
    return os.environ.get("MAKALE_EMBED_MODEL", DEFAULT_MODEL)


def enabled() -> bool:
    if os.environ.get("MAKALE_SEMANTIC", "1") == "0":
        return False
    if _embedder is not None:
        return True
    try:
        import fastembed  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def _embed(texts: list[str]):
    import numpy as np

    global _model
    if _embedder is not None:
        vecs = np.asarray(_embedder(texts), dtype=np.float32)
    else:
        if _model is None:
            from fastembed import TextEmbedding
            _model = TextEmbedding(model_name())
        vecs = np.asarray(list(_model.embed(texts)), dtype=np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vecs / norms


def _note_text(r: sqlite3.Row) -> str:
    return f"{r['claim']} {r['quote']}"


def index_missing(con: sqlite3.Connection) -> int:
    """Vektörü olmayan (ya da başka modelle hesaplanmış) notları indeksle."""
    m = model_name()
    rows = con.execute(
        "SELECT n.id, n.claim, n.quote FROM notes n LEFT JOIN note_vecs v ON v.note_id=n.id "
        "WHERE v.note_id IS NULL OR v.model!=?", (m,)).fetchall()
    if not rows:
        return 0
    vecs = _embed([_note_text(r) for r in rows])
    con.execute("BEGIN IMMEDIATE")
    try:
        for r, v in zip(rows, vecs):
            con.execute("INSERT INTO note_vecs(note_id, model, vec) VALUES(?,?,?) "
                        "ON CONFLICT(note_id) DO UPDATE SET model=excluded.model, vec=excluded.vec",
                        (r["id"], m, v.tobytes()))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return len(rows)


def search(con: sqlite3.Connection, query: str, k: int) -> list[tuple[str, float]]:
    import numpy as np

    index_missing(con)
    rows = con.execute("SELECT note_id, vec FROM note_vecs WHERE model=?", (model_name(),)).fetchall()
    if not rows:
        return []
    mat = np.vstack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows])
    q = _embed([query])[0]
    sims = mat @ q
    top = np.argsort(-sims)[:k]
    return [(rows[i]["note_id"], float(sims[i])) for i in top]
