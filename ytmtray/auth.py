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
import shutil
import signal
import subprocess
import sys
import time

from .storage import BROWSER_JSON, CONFIG_DIR

# ordem de preferência no modo automático
BROWSERS = ("brave", "chrome", "chromium", "edge", "vivaldi", "opera", "firefox")
AUTH_COOKIE = "__Secure-3PAPISID"

# nome no yt-dlp -> binários procurados no PATH (login em perfil próprio)
LOGIN_BROWSERS = (
    ("chromium", ("chromium", "chromium-browser")),
    ("chrome", ("google-chrome", "google-chrome-stable")),
    ("brave", ("brave-browser", "brave")),
    ("edge", ("microsoft-edge",)),
    ("vivaldi", ("vivaldi",)),
    ("whale", ("naver-whale",)),
)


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
        return False, f"falha ao validar login ({type(exc).__name__})"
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
        print(f"falhou ({type(exc).__name__})")
        return 1
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(f"ok: {BROWSER_JSON}")
    print("reinicie o ytmtray para carregar as playlists.")
    return 0


def _publish(cookie_header: str, filepath: str, on_fail=None) -> bool:
    """Grava cookies em tmp, valida e publica via os.replace."""
    import tempfile

    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(filepath), prefix=".browser-")
    os.close(fd)
    try:
        _write_browser_json(cookie_header, tmp)
        ok, msg = _validate(tmp)
    except Exception as exc:
        ok, msg = False, f"falha ao validar login ({type(exc).__name__})"
    if not ok:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if on_fail is not None:
            on_fail(msg)
        return False
    try:
        os.replace(tmp, filepath)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


def _auto(names, filepath: str) -> int:
    for name in names:
        try:
            cookie = _from_browser(name)
        except Exception:
            continue
        if not cookie:
            continue
        msg = [""]
        if not _publish(cookie, filepath, lambda m: msg.__setitem__(0, m)):
            print(f"{name}: cookies encontrados, mas o login falhou ({msg[0]})")
            continue
        print(f"ok: login importado do {name} -> {filepath}")
        print("reinicie o ytmtray para carregar as playlists.")
        return 0
    return 2


def _login_browser_order(browser: str | None = None):
    if browser is None:
        return LOGIN_BROWSERS
    for name, bins in LOGIN_BROWSERS:
        if browser == name:
            return ((name, bins),)
    return ()


def _find_login_browser(browser: str | None = None):
    """Primeiro binário Chromium disponível: (nome yt-dlp, caminho) ou None."""
    for name, bins in _login_browser_order(browser):
        for binary in bins:
            path = shutil.which(binary)
            if path:
                return name, path
    return None


def _extract_managed(browser_name: str, profile: str) -> str | None:
    from yt_dlp.cookies import extract_cookies_from_browser

    jar = extract_cookies_from_browser(
        browser_name, profile=profile, logger=_QuietLogger()
    )
    return _cookie_header(jar)


def _stop_proc(proc) -> None:
    """Encerra proc e seu grupo sem levantar exceção; nunca mata processo alheio."""
    # pgid capturado antes do poll(): poll() colhe o líder e getpgid(pid)
    # vira ESRCH, mas o pgid segue válido enquanto houver membro no grupo
    pgid = None
    try:
        cand = os.getpgid(proc.pid)
        if cand == proc.pid:
            pgid = cand
    except Exception:
        pass

    def _group(sig):
        if pgid is None:
            return False
        try:
            os.killpg(pgid, sig)
            return True
        except Exception:
            return False

    try:
        exited = proc.poll() is not None
    except Exception:
        exited = False
    if exited:
        # líder já morreu: ainda pode haver filhos no grupo (wrapper sem exec)
        _group(signal.SIGKILL)
        return
    if not _group(signal.SIGTERM):
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
        return
    except Exception:
        pass
    if not _group(signal.SIGKILL):
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _login_window(
    filepath: str,
    *,
    timeout: float = 300,
    interval: float = 1.0,
    launch=None,
    extract=None,
    validate_cookie=None,
    browser: str | None = None,
) -> int:
    """Abre janela Chromium com perfil próprio e espera o login.

    Devolve 0 quando publica o browser.json validado, 2 em falha/timeout.
    """
    found = _find_login_browser(browser)
    if not found:
        return 2
    browser_name, binary = found
    profile_dir = os.path.join(CONFIG_DIR, "login-profile")
    if os.path.islink(profile_dir):
        return 2
    os.makedirs(profile_dir, exist_ok=True, mode=0o700)
    try:
        os.chmod(profile_dir, 0o700)
    except Exception:
        pass
    cookie_dir = os.path.join(profile_dir, "Default")
    argv = [
        binary,
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "https://music.youtube.com",
    ]
    if launch is None:
        launch = lambda cmd: subprocess.Popen(  # noqa: E731
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    if extract is None:
        extract = _extract_managed
    publish = validate_cookie or _publish
    print(f"abrindo {binary} para login em https://music.youtube.com ...")
    try:
        proc = launch(argv)
    except Exception:
        return 2
    deadline = time.monotonic() + timeout
    last_tried = None
    last_try_at = 0.0

    def try_publish(cookie):
        nonlocal last_tried, last_try_at
        if not cookie:
            return False
        now = time.monotonic()
        if cookie == last_tried and now - last_try_at < 10:
            return False
        last_tried = cookie
        last_try_at = now
        try:
            return bool(publish(cookie, filepath))
        except Exception:
            return False

    while True:
        exited = False
        try:
            exited = proc.poll() is not None
        except Exception:
            pass
        if exited:
            try:
                cookie = extract(browser_name, cookie_dir)
            except Exception:
                cookie = None
            if try_publish(cookie):
                _stop_proc(proc)
                print(f"ok: login importado do navegador -> {filepath}")
                print("reinicie o ytmtray para carregar as playlists.")
                return 0
            return 2
        try:
            cookie = extract(browser_name, cookie_dir)
        except Exception:
            cookie = None
        if try_publish(cookie):
            _stop_proc(proc)
            print(f"ok: login importado do navegador -> {filepath}")
            print("reinicie o ytmtray para carregar as playlists.")
            return 0
        if time.monotonic() >= deadline:
            _stop_proc(proc)
            return 2
        time.sleep(interval)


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
    if _login_window(BROWSER_JSON, browser=args.browser) == 0:
        return 0
    print(
        "Nenhum navegador logado no music.youtube.com foi encontrado.\n"
        "Entre em https://music.youtube.com no seu navegador e rode de novo, ou\n"
        "use --manual para colar os headers do DevTools."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
