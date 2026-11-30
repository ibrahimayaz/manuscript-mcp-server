"""Yapay zekâ mühendisi: uygulama/ klasörü, kayıtlı koşular, bulgulara aktarım ve rol sınırları."""

import importlib.util
import json
import struct
import zlib

import pytest

from makale import articletype, results, tools, uygulama
from makale.db import connect, set_meta, tx
from makale.roles import ROLES


@pytest.fixture
def app(tmp_path, monkeypatch):
    d = tmp_path / "uygulama"
    monkeypatch.setenv("MAKALE_APP_DIR", str(d))
    return d


@pytest.fixture
def con(tmp_path, app):
    c = connect(tmp_path / "proje" / "t.db")
    tools.bind(c, "admin")
    with tx(c):
        for k, v in (("language", "tr"), ("citation_style", "apa"), ("article_type", "research")):
            set_meta(c, k, v)
    tools.set_outline(articletype.outline_template(c))
    uygulama.ensure_app_dir(c)
    return c


def _png_bytes():
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b""))


SCRIPT = """
import os, sys
from pathlib import Path
out = Path(os.environ["MAKALE_OUT"])
acc = sum(range(10)) / 100          # hesaplanan değer
(out / "tablolar" / "karsilastirma.csv").write_text(f"model,dogruluk\\nA,{acc}\\nB,0.31\\n", encoding="utf-8")
(out / "ciktilar" / "istatistik.txt").write_text("t = 4.21, p = 0.001\\n", encoding="utf-8")
(out / "sekiller" / "egri.png").write_bytes(bytes.fromhex(sys.argv[1]))
(out / "sekiller" / "egri.pdf").write_bytes(b"%PDF-1.4\\n%%EOF\\n")
(out / "sekiller" / "egri.csv").write_text("epoch,kayip\\n1,0.9\\n2,0.5\\n", encoding="utf-8")
print("dogruluk", acc)
"""


def test_run_publishes_outputs_with_provenance(con, app, tmp_path):
    (app / "egit.py").write_text(SCRIPT, encoding="utf-8")
    r = uygulama.run_script(con, "egit.py", [_png_bytes().hex()], purpose="ana deney", mode="main", force=True)
    assert r["status"] == "ok", r["log_tail"]
    b = tmp_path / "bulgular"
    assert (b / "tablolar" / "karsilastirma.csv").read_text(encoding="utf-8").startswith("model,dogruluk")
    assert (b / "ciktilar" / "istatistik.txt").is_file() and (b / "ciktilar" / "ortam.txt").is_file()
    log = (b / "ciktilar" / "kosular" / f"{r['id']}.log").read_text(encoding="utf-8")
    assert "dogruluk 0.45" in log and "kod parmak izi" in log and "ana deney" in log
    row = con.execute("SELECT * FROM runs WHERE id=?", (r["id"],)).fetchone()
    assert row["status"] == "ok" and row["code_sha"] and "tablolar/karsilastirma.csv" in json.loads(row["outputs"])
    # otomatik içe aktarma: tablo makale nesnesi, PNG+PDF tek şekil, şeklin verisi CSV
    labels = {r["label"]: r for r in con.execute("SELECT label, data_file FROM objects")}
    assert "tbl:tablolar_karsilastirma" in labels
    figs = [lb for lb in labels if lb.startswith("fig:")]
    assert figs == ["fig:sekiller_egri"] and labels["fig:sekiller_egri"]["data_file"]
    assert "K-0001" in tools.list_runs()


def test_failed_run_publishes_nothing(con, app, tmp_path):
    (app / "bozuk.py").write_text(
        "import os\nopen(os.environ['MAKALE_OUT'] + '/tablolar/t.csv','w').write('a,b\\n1,2\\n')\nraise SystemExit(3)\n",
        encoding="utf-8")
    r = uygulama.run_script(con, "bozuk.py", mode="main", force=True)
    assert (r["status"], r["exit"]) == ("failed", 3)
    assert not (tmp_path / "bulgular" / "tablolar" / "t.csv").exists()
    assert "AKTARILMADI" in uygulama.format_run(r)


def test_timeout_is_recorded(con, app, tmp_path):
    (app / "uzun.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    r = uygulama.run_script(con, "uzun.py", timeout=10, force=True)
    assert r["status"] == "timeout" and "makale app run" in r["log_tail"]


def test_only_scripts_inside_app_dir(con, app, tmp_path):
    (tmp_path / "disari.py").write_text("print(1)", encoding="utf-8")
    with pytest.raises(ValueError, match="içinde olmalı"):
        uygulama.run_script(con, "../disari.py")
    (app / "x.sh").write_text("echo 1", encoding="utf-8")
    with pytest.raises(ValueError, match="Desteklenen"):
        uygulama.run_script(con, "x.sh")
    (app / ".venv").mkdir()
    (app / ".venv" / "y.py").write_text("print(1)", encoding="utf-8")
    with pytest.raises(ValueError, match="çalıştırılamaz"):
        uygulama.run_script(con, ".venv/y.py")


def test_app_code_is_method_source_not_results(con, app):
    (app / "model.py").write_text("lr = 3e-4\nepochs = 50\n", encoding="utf-8")
    (app / "veri").mkdir(exist_ok=True)
    (app / "veri" / "egitim.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (app / "ozet.csv").write_text("a,b\n1,2\n", encoding="utf-8")   # kod klasöründeki tablo bulgu sayılmaz
    assert uygulama.sync_app(con, force=True)
    ds = tools.list_datasets()
    assert "uygulama/model.py | code" in ds and "egitim.csv" not in ds and "ozet.csv" not in ds
    assert "epochs = 50" in tools.read_dataset("uygulama/model.py")
    assert not con.execute("SELECT 1 FROM objects WHERE label LIKE '%uygulama%'").fetchone()
    assert not results.fixed_has_results(con)


def test_set_caption_updates_object(con, app, tmp_path):
    (app / "egit.py").write_text(SCRIPT, encoding="utf-8")
    uygulama.run_script(con, "egit.py", [_png_bytes().hex()], mode="main", force=True)
    tools.bind(con, "engineer")
    assert tools.set_result_caption("sekiller/egri.png", "Eğitim kaybı (5 tohum ortalaması)") == "ok"
    cap = con.execute("SELECT caption FROM objects WHERE label='fig:sekiller_egri'").fetchone()["caption"]
    assert cap == "Eğitim kaybı (5 tohum ortalaması)"
    with pytest.raises(ValueError, match="dosya yok"):
        tools.set_result_caption("sekiller/yok.png", "x")


def test_experiment_stage_plans_initial_and_requests(con, app, tmp_path):
    from makale.orchestrator import plan_stage, run_stage
    jobs = plan_stage(con, "experiment")
    assert [(j.role, j.kind) for j in jobs] == [("engineer", "design")]   # önce tasarım, kod yok
    tools.bind(con, "responder")
    tools.request_experiment("5 farklı tohumla tekrarla, ortalama ± SS ver", ref="R1-2")
    jobs = plan_stage(con, "experiment")   # hat bitmeden gelen istek tasarıma dahil edilir
    assert len(jobs) == 1 and jobs[0].kind == "design" and "[R1-2]" in jobs[0].prompt
    with tx(con):
        set_meta(con, "exp_phase", "done")
    jobs = plan_stage(con, "experiment")   # hat bittikten sonra istek ayrı görevdir
    assert len(jobs) == 1 and jobs[0].adopted and "[R1-2]" in jobs[0].prompt
    # bekleyen deney varken metin aşamaları beklemeye alınır
    out = run_stage(con, "revise", dry_run=True)
    assert "deney isteği" in out[0]


def test_engineer_command_is_sandboxed(con, app, monkeypatch):
    from makale.orchestrator import Job, _proc_kwargs, command_for
    import makale.orchestrator as orch
    monkeypatch.setattr(orch, "_claude", lambda: "claude")
    eng = command_for(Job("engineer", "build", "uygulama", "x"), 1.0)
    assert eng[eng.index("--tools") + 1] == "Read,Edit,Write,Glob,Grep"
    assert "Edit(./**)" in eng and "Write(./**)" in eng and "Bash" not in " ".join(eng)
    assert eng[eng.index("--permission-mode") + 1] == "dontAsk"
    assert _proc_kwargs(con, Job("engineer", "build", "u", "x"))["cwd"] == str(app)
    w = command_for(Job("writer", "write_section", "1", "x"), 1.0)
    assert w[w.index("--tools") + 1] == "" and "--permission-mode" not in w
    assert _proc_kwargs(con, Job("writer", "write_section", "1", "x")) == {}


def test_role_boundaries():
    eng = set(ROLES["engineer"]["tools"])
    assert {"run_script", "set_result_caption", "get_app_status"} <= eng
    assert not eng & {"write_section", "apply_patch", "add_note", "add_table", "revise_for_comment", "get_reviews"}
    assert "request_experiment" in ROLES["responder"]["tools"] and "request_experiment" in ROLES["editor"]["tools"]
    assert "create_task" not in ROLES["editor"]["tools"]
    assert "list_runs" in ROLES["writer"]["tools"]
    assert not ROLES["writer"].get("builtin_tools")


def test_diagram_backend_is_opt_in(con, app, monkeypatch):
    monkeypatch.delenv("MAKALE_DIAGRAM_BACKEND", raising=False)
    (app / "yontem.md").write_text("Kodlayıcı → dikkat → sınıflandırıcı", encoding="utf-8")
    assert "kapalı" in tools.draw_diagram("yontem.md", "Yöntem", "mimari")


def test_style_helper_writes_tables_without_matplotlib(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "makale_stil", uygulama.Path(uygulama.__file__).parent / "app_template" / "makale_stil.py")
    ms = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ms)
    monkeypatch.setenv("MAKALE_OUT", str(tmp_path / "out"))
    p = ms.tablo_kaydet([{"model": "A", "f1": 0.81234}, {"model": "B", "f1": 0.7}], "sonuc", ondalik=3)
    assert p.read_text(encoding="utf-8").splitlines() == ["model,f1", "A,0.812", "B,0.700"]
    p = ms.tablo_kaydet({"epoch": [1, 2], "kayip": [0.5, 0.25]}, "egri")
    assert p.read_text(encoding="utf-8").splitlines()[2] == "2,0.25"
    with pytest.raises(ValueError):
        ms.tablo_kaydet([], "bos")
    assert ms.cikti_yaz("ist", "t = 1.2").read_text(encoding="utf-8") == "t = 1.2\n"


def test_gpu_selection_reaches_script(con, app, monkeypatch):
    (app / "gpu.py").write_text("import os\nprint('GPU', os.environ.get('CUDA_VISIBLE_DEVICES'), "
                                "os.environ.get('MAKALE_GPU'))\n", encoding="utf-8")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    assert uygulama.gpu(con) == "0"                                   # varsayılan
    assert "GPU 0 0" in uygulama.run_script(con, "gpu.py", mode="main", force=True)["log_tail"]
    monkeypatch.setattr(uygulama, "gpu_count", lambda: 4)
    uygulama.set_gpu(con, "2")
    assert "GPU 2 2" in uygulama.run_script(con, "gpu.py", mode="main", force=True)["log_tail"]
    uygulama.set_gpu(con, "CPU")    # GPU'lar gizlenmez (Windows'ta torch çöker); betik MAKALE_GPU'ya bakar
    assert "GPU None cpu" in uygulama.run_script(con, "gpu.py", mode="main", force=True)["log_tail"]
    for bad in ("4", "x", "-1"):
        with pytest.raises(ValueError):
            uygulama.set_gpu(con, bad)
    assert uygulama.gpu(con) == "cpu"


def test_device_choice_and_prompt(con, app, monkeypatch):
    monkeypatch.setattr(uygulama, "gpu_count", lambda: 4)
    monkeypatch.setattr(uygulama, "gpu_usage", lambda: "GPU0: %5")
    monkeypatch.setattr(uygulama, "cpu_load", lambda: "%10")
    assert not uygulama.devices(con)["chosen"]
    uygulama.set_devices(con, "0,3", gpu_workers=2, cpu_workers=4, cpu_threads=4)
    d = uygulama.devices(con)
    assert d == {"gpus": ["0", "3"], "gpu_workers": 2, "cpu_workers": 4, "cpu_threads": 4, "chosen": True}
    (app / "env.py").write_text("import os\nprint('ENV', *[os.environ.get(k) for k in ('CUDA_VISIBLE_DEVICES', "
                                "'MAKALE_GPUS', 'MAKALE_GPU_ISCI', 'MAKALE_CPU_ISCI', 'MAKALE_CPU_IPLIK')])\n",
                                encoding="utf-8")
    assert "ENV 0,3 0,3 2 4 4" in uygulama.run_script(con, "env.py", mode="main", force=True)["log_tail"]
    for bad in ("0,0", "0,9", "a,1"):
        with pytest.raises(ValueError):
            uygulama.set_devices(con, bad)
    # etkileşimli: geçersiz yanıt yeniden sorulur, boş yanıt mevcut değeri korur
    answers = iter(["gpu", "1,9", "1", "", "e"])
    said = []
    uygulama.prompt_devices(con, ask=lambda _: next(answers), out=said.append)
    assert uygulama.devices(con)["gpus"] == ["1"] and uygulama.devices(con)["cpu_workers"] == 0
    assert any("4 GPU" in x for x in said) and any("GPU0: %5" in x for x in said)
    answers = iter(["cpu", "6", "8", "e"])
    uygulama.prompt_devices(con, ask=lambda _: next(answers), out=said.append)
    d = uygulama.devices(con)
    assert d["gpus"] == [] and d["cpu_workers"] == 6 and d["cpu_threads"] == 8
