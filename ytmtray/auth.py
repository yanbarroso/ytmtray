"""Login do ytmusicapi: gera ~/.config/ytmtray/browser.json.

Uso:
    .venv/bin/python -m ytmtray.auth

Cole os headers de uma requisição autenticada do music.youtube.com
(DevTools → Network → qualquer POST para /youtubei/v1/... → Copy request headers).
Termine com uma linha vazia e Ctrl+D.
"""

from __future__ import annotations

import os
import sys

from .backend import BROWSER_JSON, CONFIG_DIR


def _from_curl(text: str) -> str | None:
    """Aceita também `curl '...' -H 'k: v' ... -b 'cookie'` do DevTools."""
    import re

    if "curl" not in text:
        return None
    found = re.findall(r"-H\s+'([^']+)'", text) + re.findall(r"-H\s+\"([^\"]+)\"", text)
    cookies = re.findall(r"-b\s+'([^']+)'", text) + re.findall(r"--cookie\s+'([^']+)'", text)
    if cookies:
        found.append(f"cookie: {cookies[0]}")
    return "\n".join(found) if found else None


def main() -> int:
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
    ytmusicapi.setup(filepath=BROWSER_JSON, headers_raw=headers)
    os.chmod(BROWSER_JSON, 0o600)
    print(f"ok: {BROWSER_JSON}")
    print("reinicie o ytmtray para carregar as playlists.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
