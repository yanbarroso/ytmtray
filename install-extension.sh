#!/usr/bin/env bash
# Instala/atualiza a extensão do painel (symlink para o repo).
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)/gnome-extension/ytmtray@yan"
DST="$HOME/.local/share/gnome-shell/extensions/ytmtray@yan"
mkdir -p "$(dirname "$DST")"
if [ -e "$DST" ] && [ ! -L "$DST" ]; then
  echo "já existe $DST (não é symlink); mova/remova antes"; exit 1
fi
if ! command -v glib-compile-schemas >/dev/null; then
  echo "glib-compile-schemas não encontrado; instale libglib2.0-dev-bin" >&2
  exit 1
fi
ln -sfn "$SRC" "$DST"
echo "symlink: $DST -> $SRC"
glib-compile-schemas "$SRC/schemas"
echo "schemas compilados em $SRC/schemas"
echo "habilite com: gnome-extensions enable ytmtray@yan   (precisa novo login p/ carregar código novo)"
