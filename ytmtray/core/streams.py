"""Resolução de URLs de áudio via yt-dlp em subprocesso (ver R8).

Importar yt_dlp no processo custa ~80 MB de RSS; o binário externo resolve
isso. Deduplicação por video_id (`_inflight`) e cache com TTL completam.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

_RESOLVE_ERROR_MSG = "Não consegui tocar esta faixa"


def _ytdlp_path() -> str:
    """yt-dlp do venv (com plugin de PO token) ou o do PATH."""
    candidate = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
    return candidate if os.path.exists(candidate) else "yt-dlp"


def _log_detail(detail: str):
    detail = " ".join(str(detail).split())
    if detail:
        print(f"ytmtray: falha ao resolver stream: {detail[:200]}", file=sys.stderr)


class StreamResolver:
    """Cache TTL + singleflight de URLs de stream (thread-safe)."""

    _STREAM_TTL = 5 * 3600  # URLs do googlevideo expiram (~6 h)
    _STREAM_MAX = 300

    def __init__(self, *, on_error=None, pool=None):
        # video_id -> (url, user-agent, timestamp)
        self._streams: dict[str, tuple[str, str, float]] = {}
        # video_id -> {"event": Event, "notify": bool, "result": resultado}
        self._inflight: dict[str, dict] = {}
        # video_ids já submetidos ao pool mas ainda não em resolve_cached
        self._prefetch_pending: set[str] = set()
        self._inflight_lock = threading.Lock()
        # ordem de locks: _inflight_lock -> _cache_lock (nunca o contrário)
        self._cache_lock = threading.Lock()
        # um yt-dlp por vez: chamadas concorrentes caem no desafio anti-bot
        self._run_lock = threading.Lock()
        self._on_error = on_error
        self._pool = pool

    def _fail(self, message: str):
        if self._on_error is not None:
            self._on_error(message)

    def resolve(self, track) -> tuple[str, str] | None:
        """Resolve em subprocesso: importar yt_dlp no processo custa ~80 MB."""
        try:
            with self._run_lock:
                proc = subprocess.run(
                    [
                        _ytdlp_path(), "-j", "--no-warnings", "--no-playlist",
                        "-f", "bestaudio/best", track.url,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
            if proc.returncode != 0 or not proc.stdout:
                raise RuntimeError(
                    (proc.stderr or f"yt-dlp saiu com código {proc.returncode}")[:200]
                )
            info = json.loads(proc.stdout)
            headers = info.get("http_headers") or {}
            return info["url"], headers.get("User-Agent", "")
        except subprocess.TimeoutExpired:
            _log_detail("timeout de 45s no yt-dlp")
            return None
        except Exception as exc:
            _log_detail(f"{type(exc).__name__}: {exc}")
            return None

    def store(self, video_id: str, result):
        with self._cache_lock:
            self._streams[video_id] = (result[0], result[1], time.time())
            if len(self._streams) > self._STREAM_MAX:
                oldest = sorted(self._streams, key=lambda k: self._streams[k][2])
                for key in oldest[: len(self._streams) - self._STREAM_MAX]:
                    self._streams.pop(key, None)

    def cached(self, video_id: str):
        with self._cache_lock:
            item = self._streams.get(video_id)
            if not item:
                return None
            if time.time() - item[2] > self._STREAM_TTL:
                self._streams.pop(video_id, None)
                return None
            return item[0], item[1]

    def evict(self, video_id: str):
        with self._cache_lock:
            self._streams.pop(video_id, None)

    def resolve_cached(self, track, *, notify: bool = True) -> tuple[str, str] | None:
        """Resolve com deduplicação: se já houver prefetch em curso, aguarda."""
        cached = self.cached(track.video_id)
        if cached:
            return cached
        with self._inflight_lock:
            cached = self.cached(track.video_id)
            if cached:
                return cached
            entry = self._inflight.get(track.video_id)
            if entry is None:
                entry = {
                    "event": threading.Event(),
                    "notify": notify,
                    "result": None,
                }
                self._inflight[track.video_id] = entry
                owner = True
            else:
                entry["notify"] = entry["notify"] or notify
                owner = False
        if not owner:
            entry["event"].wait()
            return entry["result"]
        result = None
        should_emit = False
        try:
            result = self.resolve(track)
            if result:
                self.store(track.video_id, result)
            with self._inflight_lock:
                entry["result"] = result
                should_emit = result is None and entry["notify"]
                self._inflight.pop(track.video_id, None)
        except BaseException:
            with self._inflight_lock:
                self._inflight.pop(track.video_id, None)
            raise
        finally:
            entry["event"].set()
        if should_emit:
            self._fail(_RESOLVE_ERROR_MSG)
        return result

    def prefetch(self, tracks, *, allow=None, token=None):
        """Resolve URLs em background para tocar sem espera."""
        if self._pool is None:
            return
        for track in tracks:
            if not track or self.cached(track.video_id):
                continue
            vid = track.video_id
            key = (vid, token)
            with self._inflight_lock:
                if vid in self._inflight or key in self._prefetch_pending:
                    continue
                self._prefetch_pending.add(key)

            def task(t=track, k=key):
                try:
                    if allow is not None and not allow():
                        return
                    # falha especulativa não vira erro na UI: só loga no stderr
                    self.resolve_cached(t, notify=False)
                finally:
                    with self._inflight_lock:
                        self._prefetch_pending.discard(k)

            try:
                self._pool.submit(task)
            except Exception:
                with self._inflight_lock:
                    self._prefetch_pending.discard(key)
                raise
