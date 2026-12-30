"""MPRIS: teclas de mídia do GNOME e widget "Tocando agora"."""

from __future__ import annotations

import asyncio
import sys
import threading

from gi.repository import GLib

from .backend import Backend


def _pub(g):
    return GLib.idle_add(g)


def start(backend: Backend, app=None, on_quit=None) -> threading.Thread:
    """Sobe o servidor MPRIS numa thread com asyncio própria."""
    thread = threading.Thread(target=_run, args=(backend, app, on_quit), daemon=True)
    thread.start()
    return thread


def build_adapter(backend: Backend, app=None, on_quit=None):
    """Adapter MPRIS sobre o cache do backend (instanciável nos testes)."""
    from mpris_server import LoopStatus, PlayerAdapter, PlayState
    from mpris_server.mpris.metadata import MetadataEntries

    class Adapter(PlayerAdapter):
        # ---- raiz (RootAdapter) ----
        def can_quit(self):
            return True

        def quit(self):
            _pub(on_quit or (app.quit if app else lambda: None))

        def can_fullscreen(self):
            return False

        def get_fullscreen(self):
            return False

        def set_fullscreen(self, value):
            pass

        def can_raise(self):
            return False

        def set_raise(self, value):
            pass

        def has_tracklist(self):
            return False

        def get_desktop_entry(self):
            return "dev.yan.ytmtray"

        def get_identity(self):
            return "ytmtray"

        def get_mime_types(self):
            return ["audio/mpeg", "audio/ogg", "audio/webm", "audio/mp4"]

        def get_uri_schemes(self):
            return ["https", "http"]

        # ---- player ----
        # leituras vêm do cache (thread principal) para não tocar no mpv aqui
        def metadata(self):
            """Dict de metadata cru; o mpris_server envolve em GLib.Variant."""
            s = backend.snapshot
            md = {MetadataEntries.TITLE: s["title"] or "ytmtray"}
            if s["artist"]:
                md[MetadataEntries.ARTISTS] = [s["artist"]]
            if s["album"]:
                md[MetadataEntries.ALBUM] = s["album"]
            if s["duration"]:
                md[MetadataEntries.LENGTH] = int(s["duration"] * 1_000_000)
            if s["art"]:
                md[MetadataEntries.ART_URL] = s["art"]
            md[MetadataEntries.TRACK_ID] = f"/dev/yan/ytmtray/{s['video_id'] or 'none'}"
            return md

        def get_current_track(self):
            return None

        def get_playstate(self):
            s = backend.snapshot
            if s["playing"]:
                return PlayState.PLAYING
            return PlayState.PAUSED if s["title"] else PlayState.STOPPED

        def can_play(self):
            return bool(backend.snapshot["title"])

        def can_pause(self):
            return bool(backend.snapshot["title"])

        def can_go_next(self):
            q = backend.queue
            i = backend.current_index
            return len(q) > 1 and (backend.shuffle or i < len(q) - 1)

        def can_go_previous(self):
            return backend.current_index > 0

        def can_seek(self):
            return backend.snapshot["duration"] > 0

        def can_control(self):
            return True

        def get_volume(self):
            return min(1.0, max(0.0, backend.volume / 100))

        def get_current_position(self):
            # MPRIS usa microssegundos
            return int(backend.snapshot["position"] * 1_000_000)

        def get_position(self):
            return self.get_current_position()

        def get_rate(self):
            return 1.0

        def is_mute(self):
            return backend.volume == 0

        def play(self):
            _pub(self._if_paused_resume)

        def pause(self):
            _pub(self._pause)

        def resume(self):
            _pub(self._resume)

        def stop(self):
            _pub(self._stop)

        def open_uri(self, uri):
            _pub(lambda: backend.play_uri(uri))

        def next(self):
            _pub(backend.next)

        def previous(self):
            _pub(backend.previous)

        def seek(self, time, track_id=None):
            # posição absoluta em microssegundos (usado por Seek e SetPosition)
            _pub(lambda: backend.seek(max(0, time / 1_000_000)))

        def set_volume(self, volume):
            _pub(lambda: setattr(backend, "volume", round(volume * 100)))

        def get_shuffle(self):
            return bool(backend.shuffle)

        def set_shuffle(self, value):
            _pub(lambda: backend.set_shuffle(value))

        # LoopStatus do mpris_server deriva destes dois (interfaces/player.py)
        def is_repeating(self):
            return backend.repeat != "off"

        def is_playlist(self):
            return backend.repeat == "all"

        def set_loop_status(self, value):
            mode = {LoopStatus.NONE: "off", LoopStatus.PLAYLIST: "all",
                    LoopStatus.TRACK: "one"}.get(value)
            if mode:
                _pub(lambda: backend.set_repeat(mode))

        @staticmethod
        def _pause():
            if not backend.paused:
                backend.toggle()

        @staticmethod
        def _resume():
            if backend.paused:
                backend.toggle()

        @staticmethod
        def _if_paused_resume():
            if backend.paused:
                backend.toggle()

        @staticmethod
        def _stop():
            backend.stop()

    return Adapter()


def _run(backend: Backend, app=None, on_quit=None):
    try:
        import mpris_server  # noqa: F401
    except Exception as exc:
        print(f"ytmtray: mpris: {type(exc).__name__}: {exc}", file=sys.stderr)
        return

    from mpris_server import EventAdapter, Server

    try:
        server = Server("ytmtray", adapter=build_adapter(backend, app, on_quit))
        events = EventAdapter(root=server.root, player=server.player)
        server.set_event_adapter(events)
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        server.publish()

        def hook(name, value=None):
            """Chamado da thread principal; emite no loop do MPRIS."""

            def run():
                try:
                    if name == "seek":
                        events.on_seek(int(value))
                    else:
                        getattr(events, f"on_{name}")()
                except Exception:
                    pass

            try:
                loop.call_soon_threadsafe(run)
            except RuntimeError:
                pass

        backend.mpris_hook = hook
        loop.run_forever()
    except Exception as exc:
        print(f"ytmtray: mpris: {type(exc).__name__}: {exc}", file=sys.stderr)
