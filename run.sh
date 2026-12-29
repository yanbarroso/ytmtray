#!/usr/bin/env bash
# Inicia o ytmtray (ou alterna o popup, se já estiver rodando).
cd "$(dirname "$0")"
# o painel e cuidado pela extensao GNOME (ytmtray@yan); sem SNI duplicado
export YTMTRAY_NO_TRAY="${YTMTRAY_NO_TRAY:-1}"
# várias threads (resolve/prefetch): limita arenas do malloc e reduz RSS
export MALLOC_ARENA_MAX=2
# popup pequeno: cairo gasta ~60 MB menos de RSS que o renderer GL
export GSK_RENDERER=cairo
exec ./.venv/bin/python -m ytmtray.main "$@"
