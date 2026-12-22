"""Fila: lista, ações no hover e drag and drop."""

from __future__ import annotations

from gi.repository import Gdk, GObject, Gtk

from .widgets import (
    clear_listbox,
    make_listbox,
    make_scrolled,
    show_empty,
    show_loading,
    wrap_row,
)


class QueueTab(Gtk.Box):
    """Aba Fila: ordem real da fila, drag and drop e ações por linha.

    As linhas vêm de fora via ``row_factory`` (o SearchTab sabe montar
    TrackRow com menu ⋯); o resto é estado interno (ver R9).
    """

    def __init__(self, backend, *, row_factory):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.backend = backend
        self._row_factory = row_factory
        self._queue_map = {}

        top = Gtk.Box(spacing=6)
        info = Gtk.Label(label="Fila vazia")
        info.set_xalign(0)
        info.set_hexpand(True)
        info.add_css_class("dim")
        info.add_css_class("caption")
        self.queue_footer = info
        top.append(info)
        clear = Gtk.Button(label="Limpar fila")
        clear.add_css_class("flat")
        clear.add_css_class("caption")
        clear.connect("clicked", lambda *_: self.backend.clear_queue())
        top.append(clear)
        self.append(top)

        self.queue_list = make_listbox()
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("drop", self._on_queue_drop)
        self.queue_list.add_controller(target)

        overlay = Gtk.Overlay()
        overlay.set_child(make_scrolled(self.queue_list))
        fade = Gtk.Box()
        fade.add_css_class("fade-bottom")
        fade.set_size_request(-1, 24)
        fade.set_valign(Gtk.Align.END)
        fade.set_can_target(False)
        overlay.add_overlay(fade)
        self.append(overlay)

    def _make_draggable(self, row, index):
        src = Gtk.DragSource.new()
        src.set_actions(Gdk.DragAction.MOVE)
        src.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(str(index)))
        src.connect("drag-begin", lambda *_: row.add_css_class("dragging") or None)
        src.connect("drag-end", lambda *_: row.remove_css_class("dragging") or None)
        row.add_controller(src)

    def _on_queue_drop(self, _target, value, _x, y):
        try:
            src = int(value)
        except (TypeError, ValueError):
            return False
        row = self.queue_list.get_row_at_y(int(y))
        if row is None:
            return False
        # a lista é exibida na ordem real da fila: posição == índice
        dst = row.get_index()
        self.backend.move(src, dst)
        self.refresh()
        return True
    def refresh(self):
        """Re-renderiza a lista na ordem real da fila."""
        clear_listbox(self.queue_list)
        queue = self.backend.queue
        current = self.backend.current_index
        if not queue:
            if hasattr(self, "queue_footer"):
                self.queue_footer.set_text("Fila vazia")
            show_empty(self.queue_list, "Fila vazia")
            return

        # shortcut: um TrackRow por faixa; fila longa (milhares) custa caro.
        # Trocar por ListView reciclado só se a fila deixar de ser curta.
        # Exibe na ordem real da fila (atual só destacada, não fixada no topo):
        # é a ordem que "próxima" e o arrastar seguem.
        for i, track in enumerate(queue):
            actions = [
                (
                    "media-skip-forward-symbolic",
                    "Tocar a seguir",
                    lambda i=i: self.backend.play_next(i),
                ),
                ("go-up-symbolic", "Subir", lambda i=i: self.backend.move(i, i - 1)),
                ("go-down-symbolic", "Descer", lambda i=i: self.backend.move(i, i + 1)),
                ("user-trash-symbolic", "Remover", lambda i=i: self.backend.remove(i)),
            ]
            widget = self._row_factory(
                track,
                playing=(i == current),
                on_play=lambda i=i: self.backend.set_queue(self.backend.queue, i),
                actions=actions,
                cover=True,
            )
            row = wrap_row(widget, css_class="queue-row")
            self._make_draggable(row, i)
            self.queue_list.append(row)

        total = self.backend.queue_duration
        h, rem = divmod(int(total), 3600)
        m, s = divmod(rem, 60)
        dur = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        self.queue_footer.set_text(f"{len(queue)} faixas · {dur}")

    def show_loading(self):
        """Spinner enquanto a fila nova chega (tocar algo)."""
        clear_listbox(self.queue_list)
        show_loading(self.queue_list)
