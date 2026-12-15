"""Escrita atômica de arquivos de configuração e cache."""

from __future__ import annotations

import json
import os


def write_json_atomic(path: str, data, mode: int | None = None) -> None:
    """Grava JSON via tmp + fsync + os.replace.

    Um crash no meio da escrita não trunca o arquivo antigo; se `mode` for
    dado, aplica permissões ao temporário antes de publicar.
    """
    pasta = os.path.dirname(path)
    if pasta:
        os.makedirs(pasta, exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)
