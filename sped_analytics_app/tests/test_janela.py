"""Abertura sem terminal (pythonw): janela aparece na hora, servidor sobe em segundo plano, saída vai para o log,
e uma segunda abertura com a base em uso mostra aviso em vez de falhar em silêncio."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ("import sys; sys.stdout = None; sys.stderr = None; sys.argv = ['app']; "   # como o pythonw.exe: sem console
       "from app.main import main; main()")


def _run(tmp_path, data_dir, log):
    env = {**os.environ, "SPED_DATA_DIR": str(data_dir), "FAKE_WEBVIEW_LOG": str(log),
           "PYTHONPATH": os.pathsep.join([str(ROOT / "tests" / "fake_webview"), str(ROOT)]), "SPED_UI_PORT": "8899"}
    p = subprocess.run([sys.executable, "-c", RUN], cwd=ROOT, env=env, timeout=120, capture_output=True, text=True)
    return p, [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_abre_sem_terminal_e_grava_log(tmp_path):
    p, ev = _run(tmp_path, tmp_path / "data", tmp_path / "ev.jsonl")
    assert p.returncode == 0, p.stderr
    assert [e["ev"] for e in ev] == ["create_window", "start", "load_url", "closed"]
    assert ev[0]["has_html"] and ev[0]["maximized"] and ev[0]["zoomable"]       # janela já abre com "Abrindo…"
    assert ev[2]["ok"]                                                          # interface carregada do servidor local
    log = (tmp_path / "data" / "logs" / "app.log").read_text(encoding="utf-8")
    assert "Consolidação Fiscal SPED em http://127.0.0.1:" in log


def test_segunda_abertura_mostra_aviso(tmp_path):
    data = tmp_path / "data"
    holder = subprocess.Popen([sys.executable, "-c",
                               "import sys, time; from app.database.engine import SpedDatabase; db = SpedDatabase(); "
                               "print('ok', flush=True); time.sleep(60)"],
                              cwd=ROOT, env={**os.environ, "SPED_DATA_DIR": str(data), "PYTHONPATH": str(ROOT)},
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ok"
        p, ev = _run(tmp_path, data, tmp_path / "ev.jsonl")
        assert p.returncode == 0, p.stderr
        html = next(e["html"] for e in ev if e["ev"] == "load_html")
        assert "já está aberto" in html
    finally:
        holder.kill()
