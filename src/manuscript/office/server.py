"""3D office observer: shows the process (role desks, tool calls, experiment runs, review outcomes) and system
resources (CPU, RAM, GPU/VRAM; estimated end of runs) live in the browser.

Read-only: every request opens its own `PRAGMA query_only=ON` connection and writes nothing, so the
orchestrator's workflow and gates are unaffected. Demo mode never touches a database; it plays a sample
manuscript process in memory.

    manuscript office            # live: watch data/manuscript.db
    manuscript office --demo     # sample process (to try it while the database is empty)
"""
from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlparse

from manuscript.experiment.workspace import RUNS_DIR, AppWorkspace
from manuscript.office.demo import DemoScenario
from manuscript.office.live import LiveStateSource
from manuscript.office.system_monitor import SystemMonitor
from manuscript.storage.database import Database

WEB_DIR = Path(__file__).with_name("web")


class StateSource(Protocol):
    def state(self, cursor: int) -> dict: ...


class Snapshotter(Protocol):
    def snapshot(self) -> dict: ...


class OfficeRequestHandler(BaseHTTPRequestHandler):
    server: OfficeServer

    def log_message(self, *args) -> None:  # keep the console free of request lines
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._send(200, (WEB_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/state":
            try:
                cursor = int(parse_qs(url.query).get("cursor", ["-1"])[0])
            except ValueError:
                cursor = -1
            try:
                body = json.dumps(self.server.state(cursor), ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            except Exception as e:  # let the page show the error instead of crashing
                self._send(500, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
        else:
            self._send(404, b"not found", "text/plain")


class OfficeServer(ThreadingHTTPServer):
    """HTTP server for the office page and its `/api/state` endpoint."""

    daemon_threads = True

    def __init__(self, source: StateSource, monitor: Snapshotter | None = None, host: str = "127.0.0.1",
                 port: int = 8765):
        self.source = source
        self.monitor = monitor
        super().__init__((host, port), OfficeRequestHandler)

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}/"

    def state(self, cursor: int) -> dict:
        data = self.source.state(cursor)
        if self.monitor is not None:
            data["sys"] = self.monitor.snapshot()
        return data


def _live_source(db_path: Path) -> LiveStateSource:
    if not db_path.exists():
        raise SystemExit(f"No database: {db_path}. Run 'manuscript init' first or use --demo.")
    # Open once like other CLI commands so the schema/migrations are current; afterwards only read
    with Database(db_path) as db:
        runs_dir = AppWorkspace(db).root / RUNS_DIR
    return LiveStateSource(db_path, runs_dir)


def serve(db_path: Path | None, port: int = 8765, demo: bool = False, speed: float = 1.0,
          open_browser: bool = True) -> None:
    if demo:
        source: StateSource = DemoScenario(speed)
    else:
        if db_path is None:
            raise SystemExit("No database given. Run 'manuscript init' first or use --demo.")
        source = _live_source(Path(db_path))
    monitor = SystemMonitor().start()
    server = OfficeServer(source, monitor, port=port)
    print(f"3D office: {server.url}  ({'DEMO' if demo else f'live: {db_path}'})  - press Ctrl+C to stop")
    if open_browser:
        threading.Timer(0.6, webbrowser.open, (server.url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()
        server.server_close()
