"""Fachada remota do Backend: o popup fala com o daemon via IPC."""

from __future__ import annotations

import sys

from gi.repository import GLib, GObject

from .ipc import IpcClient


class RemoteBackend(GObject.Object):
    __gsignals__ = {
        "queue-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, path: str | None = None):
        super().__init__()
        self._client = IpcClient(path)
        self._client.connect()
        self._queue = []
        self._index = -1
        self._repeat = "off"
        self._shuffle = False
        self._auth = False
        self._drain_id = 0
        try:
            self._refresh_state()
        except Exception:
            self._client.close()
            raise
        self._drain_id = GLib.timeout_add(16, self._drain)

    # ---------- estado em cache (__state__) ----------

    def _refresh_state(self):
        state = self._client.call("__state__")
        self._queue = list(state.get("queue") or [])
        self._index = int(state.get("index", -1))
        self._repeat = state.get("repeat", "off")
        self._shuffle = bool(state.get("shuffle"))
        self._auth = bool(state.get("auth"))

    def _call_and_refresh(self, method: str, *args, **kwargs):
        result = self._client.call(method, *args, **kwargs)
        self._refresh_state()
        return result

    @property
    def queue(self):
        return self._queue

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def current(self):
        i = self._index
        return self._queue[i] if 0 <= i < len(self._queue) else None

    @property
    def repeat(self) -> str:
        return self._repeat

    @property
    def shuffle(self) -> bool:
        return self._shuffle

    @property
    def auth(self) -> bool:
        return self._auth

    @auth.setter
    def auth(self, value: bool):
        self._client.call("__set_auth__", bool(value))
        self._auth = bool(value)

    @property
    def queue_duration(self) -> int:
        return sum(t.duration for t in self._queue)

    # ---------- propriedades escalares (__get__) ----------

    @property
    def playing(self) -> bool:
        return bool(self._client.call("__get__", "playing"))

    @property
    def duration(self) -> float:
        return float(self._client.call("__get__", "duration"))

    @property
    def time_pos(self) -> float:
        return float(self._client.call("__get__", "time_pos"))

    @property
    def volume(self) -> int:
        return int(self._client.call("__get__", "volume"))

    @volume.setter
    def volume(self, value: int):
        self._client.call("set_volume", int(value))

    @property
    def snapshot(self) -> dict:
        return self._client.call("__get__", "snapshot")

    # ---------- comandos síncronos ----------

    def play_now(self, track):
        return self._call_and_refresh("play_now", track)

    def play_radio(self, track):
        return self._call_and_refresh("play_radio", track)

    def play_tracks(self, tracks, shuffle: bool = False):
        return self._call_and_refresh("play_tracks", tracks, shuffle)

    def set_queue(self, tracks, start: int = 0):
        return self._call_and_refresh("set_queue", tracks, start)

    def enqueue(self, track):
        return self._call_and_refresh("enqueue", track)

    def remove(self, index: int):
        return self._call_and_refresh("remove", index)

    def move(self, src: int, dst: int):
        return self._call_and_refresh("move", src, dst)

    def play_next(self, index: int):
        return self._call_and_refresh("play_next", index)

    def insert_next(self, track):
        return self._call_and_refresh("insert_next", track)

    def clear_queue(self):
        return self._call_and_refresh("clear_queue")

    def next(self):
        return self._call_and_refresh("next")

    def previous(self):
        return self._call_and_refresh("previous")

    def toggle(self):
        return self._client.call("toggle")

    def seek(self, seconds: float):
        return self._client.call("seek", seconds)

    def set_shuffle(self, on: bool):
        return self._call_and_refresh("set_shuffle", bool(on))

    def set_repeat(self, mode: str):
        return self._call_and_refresh("set_repeat", mode)

    def cycle_repeat(self) -> str:
        return self._call_and_refresh("cycle_repeat")

    def stop(self):
        return self._client.call("stop")

    def is_liked(self, video_id: str) -> bool:
        return bool(self._client.call("is_liked", video_id))

    def pin_playlist(self, pid: str | None):
        return self._client.call("pin_playlist", pid)

    def abort_prefetch(self):
        return self._client.call("abort_prefetch")

    def cancel_prefetch(self):
        return self._client.call("cancel_prefetch")

    def prefetch_playlist(self, pid: str, *, priority: bool = False):
        return self._client.call("prefetch_playlist", pid, priority=priority)

    def prefetch(self, tracks):
        return self._client.call("prefetch", tracks)

    def playlist_cached_tracks(self, pid: str):
        return self._client.call("playlist_cached_tracks", pid)

    def playlists_cached(self):
        return self._client.call("playlists_cached")

    def add_to_playlist(self, playlist_id: str, video_id: str, done=None):
        return self._client.call_async("add_to_playlist", done, playlist_id, video_id)

    def _set_cover_data(self, video_id: str, data: bytes):
        return self._client.call("_set_cover_data", video_id, data)

    def update_snapshot(self):
        self._client.call("update_snapshot")
        return self.snapshot

    # ---------- comandos assíncronos ----------

    def search_all(self, query: str, done):
        return self._client.call_async("search_all", done, query)

    def search_filter(self, query: str, kind: str, done):
        return self._client.call_async("search_filter", done, query, kind)

    def artist_tracks(self, channel_id, done):
        return self._client.call_async("artist_tracks", done, channel_id)

    def album_tracks(self, browse_id, done):
        return self._client.call_async("album_tracks", done, browse_id)

    def check_auth(self, done):
        return self._client.call_async("check_auth", done)

    def refresh_playlists(self, done):
        return self._client.call_async("refresh_playlists", done)

    def playlist_page(self, playlist_id, offset, limit, done):
        return self._client.call_async(
            "playlist_page", done, playlist_id, offset, limit
        )

    def fetch_bytes(self, url: str, done):
        return self._client.call_async("fetch_bytes", done, url)

    def set_like(self, video_id: str, on: bool, done=None):
        return self._client.call_async("set_like", done, video_id, on)

    # ---------- drenagem no loop principal ----------

    @property
    def alive(self) -> bool:
        return not self._client._closed

    def set_idle(self, idle: bool):
        """Popup escondido não precisa olhar as mensagens 60 vezes por segundo."""
        if self._drain_id:
            GLib.source_remove(self._drain_id)
        self._drain_id = GLib.timeout_add(500 if idle else 16, self._drain)
        if not idle:
            self._drain()  # em dia antes de aparecer

    def _drain(self) -> bool:
        queue_changed = False
        for item in self._client.drain():
            tipo = item[0]
            if tipo == "queue-changed":
                queue_changed = True
            elif tipo == "error":
                self.emit("error", item[1])
            elif tipo == "callback":
                cb, result = item[1], item[2]
                if cb is not None:
                    try:
                        cb(result)
                    except Exception as exc:
                        print(
                            f"ytmtray: callback ipc: {type(exc).__name__}: {exc}",
                            file=sys.stderr,
                        )
        if queue_changed:
            try:
                self._refresh_state()
            except Exception as exc:
                self.emit("error", type(exc).__name__)
                return True
            self.emit("queue-changed")
        return True

    def close(self):
        if self._drain_id:
            try:
                GLib.source_remove(self._drain_id)
            except Exception:
                pass
            self._drain_id = 0
        self._client.close()
