"""Ponto de entrada: Sistema Local de Inteligência e Consolidação Fiscal (SPED Fiscal + EFD-Contribuições).

Uso:
    python -m app.main                 # abre a aplicação (janela nativa se pywebview estiver instalado)
    python -m app.main --browser       # força abertura no navegador local (127.0.0.1)
    python -m app.main --importar DIR  # importa uma pasta sem abrir a interface
    python -m app.main --reconsolidar  # reconstrói a tabela fato
    python -m app.main --demo          # gera arquivos SPED de exemplo e importa
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config  # noqa: E402

log = logging.getLogger("app")


def _cli_import(paths: list[str]) -> None:
    from app.database.engine import get_db
    db = get_db()
    summary = db.import_paths(paths, progress=lambda m, f: print(f"[{f * 100:5.1f}%] {m}", flush=True))
    for r in summary.resultados:
        print(f"{r.acao:12s} {Path(r.arquivo).name} {r.tipo} {r.cnpj} {r.competencia} {r.mensagem}")
    print(f"Concluído em {summary.segundos:.1f}s; competências reconsolidadas: {summary.competencias_reconsolidadas}")


def _free_port(start: int) -> int:
    import socket
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            try:
                sk.bind((config.UI_HOST, port))
                return port
            except OSError:
                continue
    raise RuntimeError("Nenhuma porta livre encontrada")


_PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
body{{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;font-family:'Segoe UI',system-ui,sans-serif;
background:#f6f7f9;color:#111827}} .c{{max-width:520px;padding:32px;text-align:center}} h1{{font-size:18px;margin:16px 0 8px}}
p{{font-size:13.5px;color:#64708a;line-height:1.5;margin:6px 0}} .s{{width:28px;height:28px;border:3px solid #c7d2fe;
border-top-color:#4f46e5;border-radius:50%;margin:0 auto;animation:r 0.9s linear infinite}} @keyframes r{{to{{transform:rotate(360deg)}}}}
code{{font-size:12px;background:#eef0f4;padding:2px 6px;border-radius:4px}}</style></head>
<body><div class="c">{icon}<h1>{title}</h1>{body}</div></body></html>"""


def _page(title: str, body: str, spinner: bool = False) -> str:
    return _PAGE.format(icon='<div class="s"></div>' if spinner else "", title=title, body=body)


LOADING_HTML = _page("Abrindo a Consolidação Fiscal SPED (versão pessoal)…",
                     "<p>Preparando a base de dados.</p><p>Na primeira abertura depois de uma atualização a base é "
                     "reorganizada a partir dos arquivos já importados — em bases grandes isso leva alguns minutos. "
                     "Não é preciso abrir de novo.</p>", spinner=True)


def _error_html(e: Exception) -> str:
    msg = str(e)
    if "lock" in msg.lower():
        return _page("O programa já está aberto",
                     "<p>Outra janela da Consolidação Fiscal SPED (versão pessoal) está usando a base de dados.</p>"
                     "<p>Feche esta janela e use a que já está aberta (veja a barra de tarefas).</p>")
    from html import escape
    return _page("Não foi possível abrir o programa",
                 f"<p>{escape(msg[:400])}</p><p>Detalhes em <code>{escape(str(config.DATA_DIR / 'logs' / 'app.log'))}</code></p>")


def _start_server(native: bool):
    """Cria a API, sobe o servidor em segundo plano e devolve (server, thread, url)."""
    import threading
    import time

    import uvicorn

    from app.api.server import create_app

    app = create_app(native=native)
    port = _free_port(config.UI_PORT)
    url = f"http://{config.UI_HOST}:{port}/"
    server = uvicorn.Server(uvicorn.Config(app, host=config.UI_HOST, port=port, log_level="warning",
                                           access_log=False, timeout_keep_alive=30))
    t = threading.Thread(target=server.run, daemon=True, name="api")
    t.start()
    for _ in range(400):
        if server.started:
            break
        time.sleep(0.05)
    print(f"Consolidação Fiscal SPED em {url}  (dados: {config.DATA_DIR})", flush=True)
    return server, t, url


def run_app(native: bool) -> None:
    """Janela nativa (pywebview): abre na hora com "Abrindo…", prepara a base e o servidor em segundo plano e então
    carrega a interface. Sem pywebview: servidor + navegador (o terminal fica aberto para manter o programa rodando)."""
    import webbrowser

    if native:
        import webview  # type: ignore

        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except Exception:  # noqa: BLE001
            pass
        # Janela ajustável: abre maximizada (ocupa a tela, qualquer resolução), aceita zoom (Ctrl +/−, Ctrl 0,
        # Ctrl + roda do mouse) e seleção/cópia de texto; tamanho mínimo pequeno para telas de notebook.
        opts = dict(width=1440, height=900, min_size=(960, 600), resizable=True, maximized=True, zoomable=True,
                    text_select=True)
        try:
            win = webview.create_window("Consolidação Fiscal SPED — Pessoal", html=LOADING_HTML, **opts)
        except TypeError:   # pywebview antigo sem algum dos parâmetros
            win = webview.create_window("Consolidação Fiscal SPED — Pessoal", html=LOADING_HTML, width=1440, height=900,
                                        min_size=(960, 600))
        holder: dict = {}

        def boot() -> None:
            try:
                holder["server"], holder["thread"], url = _start_server(native=True)
                win.load_url(url)
            except Exception as e:  # noqa: BLE001
                log.exception("Falha ao abrir")
                win.load_html(_error_html(e))

        webview.start(boot)
        if holder.get("server"):
            holder["server"].should_exit = True
            holder["thread"].join(timeout=5)
    else:
        server, t, url = _start_server(native=False)
        webbrowser.open(url)
        try:
            t.join()
        except KeyboardInterrupt:
            server.should_exit = True
    try:
        from app.database.engine import get_db
        get_db().close()
    except Exception:  # noqa: BLE001
        pass


def _redirect_std_if_windowless() -> None:
    """Sem terminal (pythonw.exe no Windows) não há stdout/stderr; o servidor e o registro de eventos precisam deles.
    Nesse caso a saída vai para data/logs/app.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = config.DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    f = open(log_dir / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 — aberto durante todo o programa
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f


def main() -> None:
    _redirect_std_if_windowless()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Consolidação Fiscal SPED (local)")
    ap.add_argument("--browser", action="store_true", help="abrir no navegador em vez de janela nativa")
    ap.add_argument("--importar", nargs="+", metavar="CAMINHO", help="importar pastas/arquivos e sair")
    ap.add_argument("--reconsolidar", action="store_true", help="reconstruir a tabela fato e sair")
    ap.add_argument("--demo", action="store_true", help="gerar e importar arquivos de exemplo")
    args = ap.parse_args()
    config.ensure_dirs()

    if args.demo:
        from tests.sample_data import write_scenario
        dest = config.DATA_DIR / "exemplo_sped"
        write_scenario(dest)
        _cli_import([str(dest)])
    if args.importar:
        _cli_import(args.importar)
    if args.reconsolidar:
        from app.database.engine import get_db
        r = get_db().rebuild_fato(None)
        print(f"{r['linhas']} linhas consolidadas em {r['segundos']:.1f}s")
    if args.importar or args.reconsolidar:
        return

    native = False
    if not args.browser:
        try:
            import webview  # noqa: F401  # type: ignore
            native = True
        except ImportError:
            native = False
    run_app(native)


if __name__ == "__main__":
    main()
