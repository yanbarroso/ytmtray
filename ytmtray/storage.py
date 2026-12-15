"""Escrita atômica de arquivos e cache de capas em disco."""

from __future__ import annotations

import glob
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


class DiskCoverCache:
    """Capas em disco com poda por mtime (fora da thread principal).

    `folder` é o diretório, `pattern` o glob dos arquivos (ex.:
    `"cover-*.img"`), `max_entries` o teto. Falhas de I/O viram `None`/`False`
    em vez de exceção — capa é opcional.
    """

    def __init__(self, folder: str, pattern: str, max_entries: int):
        self.folder = folder
        self.pattern = pattern
        self.max_entries = max_entries

    def path_for(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def load(self, name: str) -> bytes | None:
        try:
            with open(self.path_for(name), "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def store(self, name: str, data: bytes) -> str | None:
        """Grava e poda as mais antigas; devolve o caminho ou `None`."""
        try:
            os.makedirs(self.folder, exist_ok=True)
            path = self.path_for(name)
            with open(path, "wb") as fh:
                fh.write(data)
            arquivos = sorted(
                glob.glob(os.path.join(self.folder, self.pattern)),
                key=os.path.getmtime,
            )
            for antigo in arquivos[: -self.max_entries]:
                try:
                    os.unlink(antigo)
                except OSError:
                    pass
            return path
        except OSError:
            return None
