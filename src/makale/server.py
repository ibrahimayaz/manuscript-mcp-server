"""MCP server: rolüne göre araç alt kümesini yayınlar.

Her Claude oturumu kendi rolüyle bir stdio süreci başlatır; hepsi aynı SQLite
dosyasını (WAL) paylaşır. Her araç çağrısı usage tablosuna loglanır.
"""

from __future__ import annotations

import functools
import inspect
import json

from mcp.server.mcpserver import MCPServer

from . import citation, tools
from .db import connect, tx
from .roles import ROLES

LANGUAGE_AWARE = {"planner", "writer", "summarizer", "verifier", "copyeditor", "researcher", "admin", "responder",
                  "submission"}

COMMON = (
    "Ortak kurallar: Yanıtların kısa olsun. Uzun içerik veritabanına yazılır, sohbete değil. "
    "Bir görevi bitirince submit_result ile 1-3 cümlelik özet ver."
)


def _logged(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        out = fn(*args, **kwargs)
        try:
            in_chars = len(json.dumps(kwargs, ensure_ascii=False, default=str)) + sum(len(str(a)) for a in args)
            with tx(tools.con()):
                tools.con().execute(
                    "INSERT INTO usage(role, tool, in_chars, out_chars) VALUES(?,?,?,?)",
                    (tools.role(), fn.__name__, in_chars, len(str(out))),
                )
        except Exception:
            pass  # ölçüm asla aracı bozmamalı
        return out

    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


def build_server(role: str, db_path: str | None = None, task: str | None = None) -> MCPServer:
    """task: orkestratörün görev türü; rol bu tür için kısa talimat tanımlıyorsa (task_instructions) o yüklenir."""
    if role not in ROLES:
        raise SystemExit(f"Bilinmeyen rol: {role}. Seçenekler: {', '.join(ROLES)}")
    con = connect(db_path)
    tools.bind(con, role)
    try:  # oturum, sabit bulgu klasörünün güncel hâlini görsün
        from . import results
        results.sync_fixed(con)
        from . import uygulama
        uygulama.sync_app(con)
    except Exception:
        pass  # klasördeki bozuk bir dosya sunucuyu açılmaz hâle getirmesin; 'makale add-results' hatayı gösterir
    spec = ROLES[role]
    instructions = spec.get("task_instructions", {}).get(task or "", spec["instructions"])
    if role in LANGUAGE_AWARE:
        # Dil ve atıf stili kullanıcının seçimidir; her oturum güncel ayarı başlarken alır.
        instructions += "\n" + citation.rules_for(role, con)
    elif role in ("reviewer1", "reviewer2", "editor"):
        from . import articletype
        instructions += articletype.rules_for(role, con)
    server = MCPServer(name="makale", instructions=instructions + "\n" + COMMON)
    for name in spec["tools"]:
        fn = getattr(tools, name)
        # structured_output=False: sonuç tek kez (metin olarak) gönderilir -> daha az token
        server.add_tool(_logged(fn), name=name, structured_output=False)
    return server


def serve(role: str, db_path: str | None = None, task: str | None = None) -> None:
    build_server(role, db_path, task).run("stdio")
