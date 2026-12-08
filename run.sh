#!/usr/bin/env bash
# Inicia o ytmtray (ou alterna o popup, se já estiver rodando).
cd "$(dirname "$0")"
exec ./.venv/bin/python -m ytmtray.main "$@"
