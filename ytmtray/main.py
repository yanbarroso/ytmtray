"""Ponto de entrada: Adw.Application única (dev.yan.ytmtray)."""

from __future__ import annotations

import os
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402


def apply_gtk_theme():
    """Respeita o tema do sistema.

    No Ubuntu o GTK4 já aplica Yaru pelo GtkSettings (o gresource do tema é
    carregado só nesse caminho). Forçar GTK_THEME quebra o @import do
    gresource, então só usamos GTK_THEME se pedido em YTMTRAY_GTK_THEME.
    """
    forced = os.environ.get("YTMTRAY_GTK_THEME")
    if forced:
        os.environ["GTK_THEME"] = forced


class Application(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="dev.yan.ytmtray",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._popup = None
        self._tray = None
        self._autoplay_query = None
        self._start_hidden = False
        self._shown_at = 0.0

    def do_shutdown(self):
        if getattr(self, "backend", None) is not None:
            self.backend.close()
        super().do_shutdown()

    def do_activate(self):
        if self._popup is None:
            from . import mpris
            from .backend import Backend
            from .ui import Popup

            self.backend = Backend()
            self._popup = Popup(self, self.backend)
            # com a extensão do painel, o SNI vira redundante: YTMTRAY_NO_TRAY=1
            self._tray = None
            if os.environ.get("YTMTRAY_NO_TRAY") != "1":
                from . import tray

                try:
                    self._tray = tray.start(self, self._popup, self.backend)
                except Exception as exc:
                    print(f"ytmtray: tray: {type(exc).__name__}: {exc}", file=sys.stderr)
            mpris.start(self.backend, self)
            self.hold()  # mantém vivo sem janela visível
            self._schedule_snapshot()
            # autostart usa --hidden: o painel abre com o primeiro clique
            if not self._start_hidden:
                self._show_popup()
            if self._autoplay_query:
                self._autoplay(self._autoplay_query)
        else:
            self._toggle_from_activate()

    def _show_popup(self):
        self._popup.show_popup()
        self._shown_at = time.monotonic()

    def _toggle_from_activate(self):
        """Clique no indicador: alterna, mas ignora o 2º clique do clique duplo.

        Abrir é idempotente durante a janela de clique duplo; um Activate
        imediato depois de abrir não pode esconder o popup recém-mostrado.
        """
        if self._popup.get_visible():
            if time.monotonic() - self._shown_at < ACTIVATE_DEBOUNCE_S:
                return
            self._popup.hide_popup()
        else:
            self._show_popup()

    def _autoplay(self, query: str):
        """--play "termo": toca o primeiro resultado (útil pra testar/smoke)."""
        def play(result):
            songs = result[0] if result else []
            if songs:
                self.backend.play_radio(songs[0])

        self.backend.search_all(query, play)

    def _schedule_snapshot(self):
        """Atualiza o snapshot (MPRIS) no ritmo certo: rápido só tocando."""
        self.backend.update_snapshot()
        atraso = _snapshot_delay(
            bool(self.backend.snapshot.get("playing")),
            self.backend.current is not None,
        )
        GLib.timeout_add(atraso, self._schedule_snapshot)
        return False


ACTIVATE_DEBOUNCE_S = 0.4


def _snapshot_delay(playing: bool, has_track: bool) -> int:
    """Intervalo do snapshot: 500 ms tocando, 1 s pausado, 2 s ocioso."""
    if playing:
        return 500
    return 1000 if has_track else 2000


def _split_args(argv: list[str]) -> tuple[list[str], str | None, bool]:
    """Separa --play "termo" e --hidden dos argumentos do Gtk.Application."""
    args = [argv[0]]
    query = None
    hidden = False
    i = 1
    while i < len(argv):
        if argv[i] == "--play" and i + 1 < len(argv):
            query = argv[i + 1]
            i += 2
            continue
        if argv[i] == "--hidden":
            hidden = True
            i += 1
            continue
        args.append(argv[i])
        i += 1
    return args, query, hidden


def main(argv=None):
    apply_gtk_theme()
    GLib.set_prgname("dev.yan.ytmtray")
    GLib.set_application_name("YouTube Music")
    args, query, hidden = _split_args(list(argv if argv is not None else sys.argv))
    app = Application()
    app._autoplay_query = query
    app._start_hidden = hidden
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
