import pytest


@pytest.fixture(autouse=True)
def _no_real_embeddings(monkeypatch):
    """Testlerde gerçek model indirilmesin; anlam testleri sahte embedder enjekte eder."""
    monkeypatch.setenv("MAKALE_SEMANTIC", "0")


@pytest.fixture(autouse=True)
def _results_dir(tmp_path, monkeypatch):
    """Sabit bulgu klasörü her testte kendi geçici dizininde: tmp_path/bulgular."""
    monkeypatch.setenv("MAKALE_RESULTS_DIR", str(tmp_path / "bulgular"))


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    """`makale init/roles/run` roles/*.json ve .mcp.json'u ÇALIŞMA DİZİNİNE yazar; testler projenin gerçek
    config'lerini geçici veritabanı yoluyla ezmesin."""
    monkeypatch.chdir(tmp_path)
