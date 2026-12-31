"""Escrita atômica de arquivos e cache de capas em disco."""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import tempfile

CONFIG_DIR = os.path.expanduser(
    os.environ.get("YTMTRAY_CONFIG", "~/.config/ytmtray")
)
BROWSER_JSON = os.path.join(CONFIG_DIR, "browser.json")


def read_json_dict(path: str) -> dict | None:
    """Lê um JSON que deve ser um objeto; `None` se faltar ou for inválido."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json_atomic(path: str, data, mode: int | None = None) -> None:
    """Grava JSON via tmp + fsync + os.replace.

    Um crash no meio da escrita não trunca o arquivo antigo; se `mode` for
    dado, aplica permissões ao temporário antes de publicar.
    """
    pasta = os.path.dirname(path)
    if pasta:
        os.makedirs(pasta, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=pasta or ".", delete=False, suffix=".tmp"
        ) as fh:
            tmp = fh.name
            json.dump(data, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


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
        self._stores = 0

    def path_for(self, name: str) -> str:
        if not name or name in (".", "..") or os.path.basename(name) != name:
            raise ValueError(f"nome inválido: {name!r}")
        return os.path.join(self.folder, name)

    def load(self, name: str) -> bytes | None:
        try:
            path = self.path_for(name)
            with open(path, "rb") as fh:
                data = fh.read()
        except (OSError, ValueError):
            return None
        try:
            os.utime(path)
        except OSError:
            pass
        return data

    @staticmethod
    def _mtime(path: str) -> float:
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0

    def store(self, name: str, data: bytes) -> str | None:
        """Grava e poda as mais antigas; devolve o caminho ou `None`."""
        tmp = None
        try:
            os.makedirs(self.folder, exist_ok=True)
            path = self.path_for(name)
            with tempfile.NamedTemporaryFile(
                "wb", dir=self.folder, delete=False
            ) as fh:
                tmp = fh.name
                fh.write(data)
            os.replace(tmp, path)
            tmp = None
        except (OSError, ValueError):
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            return None
        self._stores += 1
        if self.max_entries > 0:
            # shortcut: glob+sort (stat por arquivo) só a cada 32 gravações;
            # fora disso, só conta entradas para não estourar o teto
            prune = self._stores % 32 == 0
            if not prune:
                try:
                    with os.scandir(self.folder) as it:
                        total = sum(
                            1 for e in it if fnmatch.fnmatchcase(e.name, self.pattern)
                        )
                    prune = total > self.max_entries
                except OSError:
                    pass
            if prune:
                try:
                    arquivos = sorted(
                        glob.glob(os.path.join(glob.escape(self.folder), self.pattern)),
                        key=self._mtime,
                    )
                    for antigo in arquivos[: -self.max_entries]:
                        try:
                            os.unlink(antigo)
                        except OSError:
                            pass
                except OSError:
                    pass
        return path
