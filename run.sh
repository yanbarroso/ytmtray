#!/usr/bin/env bash
# Inicia o ytmtray (ou alterna o popup, se já estiver rodando).
cd "$(dirname "$0")"
# o painel e cuidado pela extensao GNOME (ytmtray@yan); sem SNI duplicado
export YTMTRAY_NO_TRAY=1
exec ./.venv/bin/python -m ytmtray.main "$@"
