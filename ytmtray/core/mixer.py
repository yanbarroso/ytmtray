"""Mixer do app no PipeWire (extraído do backend; ver R8)."""

from __future__ import annotations

import sys

from gi.repository import GLib


class StreamVolume:
    """Volume do app no PipeWire: o mesmo slider de Configurações > Som.

    O mpv fica em 100% e quem atenua é o stream. Assim o slider do popup, o
    scroll no ícone, o MPRIS e o slider por aplicativo do sistema são um só.
    """

    def __init__(self, initial: int = 70):
        self._mc = None
        self._stream = None
        self.ok = False
        self._vol = max(0, min(100, int(initial)))

    @property
    def has_stream(self) -> bool:
        return self._stream is not None

    def start(self):
        """Chamar da thread principal, com o loop GLib já rodando."""
        try:
            import ctypes

            import gi

            # Gvc é a lib do shell (não está no GI path padrão)
            ctypes.CDLL(
                "/usr/lib/gnome-shell/libgvc.so", mode=ctypes.RTLD_GLOBAL
            )
            gi.require_version("GIRepository", "3.0")
            from gi.repository import GIRepository

            GIRepository.Repository.dup_default().prepend_search_path(
                "/usr/lib/gnome-shell"
            )
            gi.require_version("Gvc", "1.0")
            from gi.repository import Gvc
        except Exception as exc:
            print(f"ytmtray: mixer: {type(exc).__name__}: {exc}", file=sys.stderr)
            return False

        self._Gvc = Gvc
        self._mc = Gvc.MixerControl(name="ytmtray")
        self._mc.connect("state-changed", self._on_state)
        self._mc.connect(
            "stream-added",
            lambda _c, sid: self._adopt(self._mc.lookup_stream_id(sid)),
        )
        self._mc.connect("stream-removed", self._on_removed)
        self._mc.open()
        self.ok = True
        return True

    def _on_state(self, _mc, _state):
        if self._mc.get_state() == self._Gvc.MixerControlState.READY:
            for stream in self._mc.get_sink_inputs():
                self._adopt(stream)

    def _on_removed(self, _mc, sid):
        if self._stream and self._stream.get_id() == sid:
            self._stream = None

    def _adopt(self, stream):
        if not stream or stream.get_application_id() != "ytmtray":
            return
        if stream is self._stream:
            return
        self._stream = stream
        stream.connect("notify::volume", self._on_stream_volume)
        self._apply()

    def _on_stream_volume(self, stream, _pspec):
        max_norm = self._mc.get_vol_max_norm()
        if max_norm:
            self._vol = round(stream.get_volume() / max_norm * 100)

    def _apply(self):
        if not (self._stream and self._mc):
            return False
        max_norm = self._mc.get_vol_max_norm()
        if not max_norm:
            return False
        self._stream.set_volume(int(max_norm * self._vol / 100))
        self._stream.push_volume()
        return False

    @property
    def value(self) -> int:
        return self._vol

    @value.setter
    def value(self, vol: int):
        self._vol = max(0, min(100, int(vol)))
        # o MPRIS chama de outra thread; Gvc só na thread principal
        GLib.idle_add(self._apply)
