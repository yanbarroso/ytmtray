"""Login do ytmusicapi: gera ~/.config/ytmtray/browser.json.

Uso:
    .venv/bin/python -m ytmtray.auth              # importa cookies do navegador
    .venv/bin/python -m ytmtray.auth --browser brave
    .venv/bin/python -m ytmtray.auth --manual     # cola headers (DevTools)

O modo automático lê os cookies de um navegador onde você já esteja logado no
music.youtube.com (Brave, Chrome, Chromium, Edge, Firefox, ...). Sem sessão
ativa, o script explica o que fazer; `--manual` cola os headers do DevTools.
"""

from __future__ import annotations

import argparse
import os
import sys

from .storage import BROWSER_JSON, CONFIG_DIR

# ordem de preferência no modo automático
BROWSERS = ("brave", "chrome", "chromium", "edge", "vivaldi", "opera", "firefox")
AUTH_COOKIE = "__Secure-3PAPISID"


def _from_curl(text: str) -> str | None:
    """Aceita também `curl '...' -H 'k: v' ... -b 'cookie'` do DevTools."""
    import re

    if "curl" not in text:
        return None
    found = re.findall(r"-H\s+'([^']+)'", text) + re.findall(r"-H\s+\"([^\"]+)\"", text)
    cookies = (
        re.findall(r"-b\s+'([^']+)'", text)
        + re.findall(r'-b\s+"([^"]+)"', text)
        + re.findall(r"--cookie\s+'([^']+)'", text)
        + re.findall(r'--cookie\s+"([^"]+)"', text)
    )
    if cookies:
        found.append(f"cookie: {cookies[0]}")
    return "\n".join(found) if found else None


def _cookie_header(cookies) -> str | None:
    """Header Cookie com o que o navegador enviaria a music.youtube.com."""
    parts = []
    for c in cookies:
        domain = (c.domain or "").lstrip(".").lower()
        if domain != "youtube.com" and not domain.endswith(".youtube.com"):
            continue
        parts.append(f"{c.name}={c.value}")
    if not parts:
        return None
    header = "; ".join(parts)
    return header if f"{AUTH_COOKIE}=" in header else None


class _QuietLogger:
    def debug(self, message):
        pass

    def info(self, message):
        pass

    def warning(self, message, **_kwargs):
        pass

    def error(self, message):
        pass


def _from_browser(name: str) -> str | None:
    """Lê os cookies do navegador; None se não logado/indisponível."""
    from yt_dlp.cookies import extract_cookies_from_browser

    jar = extract_cookies_from_browser(name, logger=_QuietLogger())
    return _cookie_header(jar)


def _write_browser_json(cookie: str, filepath: str) -> None:
    import ytmusicapi

    # ytmusicapi recalcula o SAPISIDHASH a cada requisição a partir do cookie,
    # então a authorization abaixo é só o marcador que escolhe o modo browser.
    raw = "\n".join(
        [
            f"cookie: {cookie}",
            "x-goog-authuser: 0",
            "authorization: SAPISIDHASH 0_0",
            "origin: https://music.youtube.com",
        ]
    )
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    ytmusicapi.setup(filepath=filepath, headers_raw=raw)
    os.chmod(filepath, 0o600)


def _validate(filepath: str) -> tuple[bool, str]:
    """Confere a sessão no account_menu cru (independe do parser do ytmusicapi)."""
    import json

    from ytmusicapi import YTMusic

    try:
        yt = YTMusic(filepath)
        resp = yt._send_request("account/account_menu", {})
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:140]
    if '"accountName"' in json.dumps(resp):
        return True, ""
    return False, "cookies sem sessão ativa (faça login no navegador)"


def _manual() -> int:
    import tempfile

    import ytmusicapi

    print(
        "Cole os headers do music.youtube.com (ou um comando 'Copy as cURL') "
        "e finalize com Ctrl+D:"
    )
    raw = sys.stdin.read()
    if not raw.strip():
        print("nada colado; abortando")
        return 1
    headers = _from_curl(raw) or raw
    os.makedirs(CONFIG_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CONFIG_DIR, prefix=".browser-")
    os.close(fd)
    try:
        ytmusicapi.setup(filepath=tmp, headers_raw=headers)
        os.chmod(tmp, 0o600)
        ok, msg = _validate(tmp)
        if not ok:
            print(f"login inválido ({msg})")
            return 1
        os.replace(tmp, BROWSER_JSON)
    except Exception as exc:
        print(f"falhou: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(f"ok: {BROWSER_JSON}")
    print("reinicie o ytmtray para carregar as playlists.")
    return 0


def _auto(names, filepath: str) -> int:
    import tempfile

    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    for name in names:
        try:
            cookie = _from_browser(name)
        except Exception:
            continue
        if not cookie:
            continue
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(filepath), prefix=".browser-")
        os.close(fd)
        try:
            _write_browser_json(cookie, tmp)
            ok, msg = _validate(tmp)
        except Exception as exc:
            ok, msg = False, f"{type(exc).__name__}: {exc}"[:140]
        if not ok:
            os.unlink(tmp)
            print(f"{name}: cookies encontrados, mas o login falhou ({msg})")
            continue
        os.replace(tmp, filepath)
        print(f"ok: login importado do {name} -> {filepath}")
        print("reinicie o ytmtray para carregar as playlists.")
        return 0
    return 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="gera browser.json para o ytmtray")
    parser.add_argument(
        "--browser",
        choices=BROWSERS,
        help="navegador de onde ler os cookies (padrão: tenta todos)",
    )
    parser.add_argument(
        "--manual",
        action="store_true",
        help="colar headers do DevTools em vez de ler os cookies",
    )
    args = parser.parse_args(argv)
    if args.manual:
        return _manual()
    names = [args.browser] if args.browser else list(BROWSERS)
    if _auto(names, BROWSER_JSON) == 0:
        return 0
    print(
        "Nenhum navegador logado no music.youtube.com foi encontrado.\n"
        "Entre em https://music.youtube.com no seu navegador e rode de novo, ou\n"
        "use --manual para colar os headers do DevTools."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
