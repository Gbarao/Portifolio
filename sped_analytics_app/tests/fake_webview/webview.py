"""Substituto do pywebview para testes: registra o que a aplicação faz com a janela (sem interface gráfica)."""
import json
import os
import time
import urllib.request

settings = {}
LOG = os.environ["FAKE_WEBVIEW_LOG"]


def _log(**k):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(k) + "\n")


class Window:
    def load_url(self, url):
        _log(ev="load_url", url=url, ok=urllib.request.urlopen(url + "api/meta", timeout=10).status == 200)

    def load_html(self, html):
        _log(ev="load_html", html=html)


def create_window(title, url=None, html=None, **kw):
    _log(ev="create_window", title=title, has_html=bool(html), maximized=kw.get("maximized"), zoomable=kw.get("zoomable"))
    return Window()


def start(func=None, *a, **k):
    _log(ev="start")
    if func:
        func()
    time.sleep(0.3)   # "usuário fecha a janela"
    _log(ev="closed")
