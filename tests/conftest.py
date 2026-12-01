import pytest

from manuscript.mcp_server.tools import Toolbox


@pytest.fixture(autouse=True)
def _no_real_embeddings(monkeypatch):
    """No real model download in tests; semantic tests inject a fake embedder."""
    monkeypatch.setenv("MANUSCRIPT_SEMANTIC", "0")


@pytest.fixture(autouse=True)
def _results_dir(tmp_path, monkeypatch):
    """Each test gets its own fixed results folder: tmp_path/results."""
    monkeypatch.setenv("MANUSCRIPT_RESULTS_DIR", str(tmp_path / "results"))


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    """`manuscript init/roles/run` write roles/*.json and .mcp.json to the WORKING DIRECTORY; keep tests from
    overwriting the project's real configs with a temporary database path."""
    monkeypatch.chdir(tmp_path)


class ToolSession:
    """Successive agent sessions on one database: bind() opens a new role's Toolbox, like a new MCP session."""

    def __init__(self):
        self.toolbox = None

    def bind(self, db, role: str) -> None:
        self.toolbox = Toolbox(db, role)

    def __getattr__(self, name):
        toolbox = self.__dict__.get("toolbox")
        if toolbox is None:
            raise RuntimeError("bind(db, role) first")
        return getattr(toolbox, name)


@pytest.fixture
def tools():
    """MCP tools of the currently bound role (see ToolSession)."""
    return ToolSession()
