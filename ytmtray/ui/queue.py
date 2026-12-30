"""Fila: lista, ações no hover e drag and drop."""

from __future__ import annotations

from gi.repository import Gdk, GObject, Gtk

from .common import _plural
from .widgets import (
    clear_listbox,
    make_listbox,
    make_scrolled,
    show_empty,
    show_loading,
    wrap_row,
)


def _drag_begin(src, *_):
    w = src.get_widget()
    if w is not None:
        w.add_css_class("dragging")


def _drag_end(src, *_):
    w = src.get_widget()
    if w is not None:
        w.remove_css_class("dragging")


class QueueTab(Gtk.Box):
    """Aba Fila: ordem real da fila, drag and drop e ações por linha.

    As linhas vêm de fora via ``row_factory`` (o SearchTab sabe montar
    TrackRow com menu ⋯); o resto é estado interno (ver R9).
    """

    def __init__(self, backend, *, row_factory):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.backend = backend
        self._row_factory = row_factory
        self._ids: tuple[str, ...] = ()
        self._meta: tuple = ()
        self._current = -1
        self._rows: list[Gtk.ListBoxRow] = []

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
        self._top = top
        top.set_visible(False)
        self.append(top)

        self.queue_list = make_listbox()
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("drop", self._on_queue_drop)
        self.queue_list.add_controller(target)

        self._scroll = make_scrolled(self.queue_list)
        self.append(self._scroll)

    def _make_draggable(self, row, index):
        src = Gtk.DragSource.new()
        src.set_actions(Gdk.DragAction.MOVE)
        src.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(str(index)))
        src.connect("drag-begin", _drag_begin)
        src.connect("drag-end", _drag_end)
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
        return True

    def _actions(self, i: int, n: int, current: int):
        actions = []
        if i != current:
            actions.append((
                "media-skip-forward-symbolic",
                "Tocar a seguir",
                lambda i=i: self.backend.play_next(i),
            ))
        if i > 0:
            actions.append((
                "go-up-symbolic", "Subir", lambda i=i: self.backend.move(i, i - 1)
            ))
        if i < n - 1:
            actions.append((
                "go-down-symbolic", "Descer", lambda i=i: self.backend.move(i, i + 1)
            ))
        actions.append((
            "user-trash-symbolic", "Remover", lambda i=i: self.backend.remove(i)
        ))
        return actions

    def _add_row(self, i: int, track, current: int, n: int):
        widget = self._row_factory(
            track,
            playing=(i == current),
            on_play=lambda i=i: self.backend.set_queue(self.backend.queue, i),
            actions=self._actions(i, n, current),
            cover=True,
        )
        row = wrap_row(widget, css_class="queue-row")
        self._make_draggable(row, i)
        self.queue_list.append(row)
        return row

    def _update_row(self, i: int, n: int, current: int):
        child = self._rows[i].get_child()
        child.set_playing(i == current)
        child.set_actions(self._actions(i, n, current))

    def _footer(self, n: int):
        total = self.backend.queue_duration
        h, rem = divmod(int(total), 3600)
        m, s = divmod(rem, 60)
        dur = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        self.queue_footer.set_text(f"{_plural(n, 'faixa')} · {dur}")
        self._top.set_visible(True)

    def refresh(self):
        """Re-renderiza a lista na ordem real da fila."""
        queue = self.backend.queue
        current = self.backend.current_index
        ids = tuple(t.video_id for t in queue)
        meta = tuple(
            (t.title, t.artist, t.album, t.duration, t.thumbnail, t.artist_id, t.album_id)
            for t in queue
        )
        n = len(queue)
        old_n = len(self._rows)
        # shortcut: um TrackRow por faixa; fila longa (milhares) custa caro.
        # Trocar por ListView reciclado só se a fila deixar de ser curta.
        # Exibe na ordem real da fila (atual só destacada, não fixada no topo):
        # é a ordem que "próxima" e o arrastar seguem.
        if self._rows and ids == self._ids and meta == self._meta:
            if self._current != current:
                for i in {self._current, current}:
                    if 0 <= i < n:
                        self._update_row(i, n, current)
                self._current = current
            self._footer(n)
            return
        if self._rows and ids[:old_n] == self._ids and meta[:old_n] == self._meta:
            for i in range(old_n, n):
                self._rows.append(self._add_row(i, queue[i], current, n))
            for i in {self._current, current, old_n - 1}:
                if 0 <= i < old_n:
                    self._update_row(i, n, current)
            self._ids, self._meta, self._current = ids, meta, current
            self._footer(n)
            return

        clear_listbox(self.queue_list)
        self._rows = []
        self._ids, self._meta, self._current = ids, meta, current
        if not queue:
            if hasattr(self, "queue_footer"):
                self.queue_footer.set_text("Fila vazia")
            self._top.set_visible(False)
            show_empty(self.queue_list, "Fila vazia")
            return
        for i, track in enumerate(queue):
            self._rows.append(self._add_row(i, track, current, n))
        self._footer(n)

    def scroll_to_current(self):
        """Centraliza a faixa atual ao mostrar a aba (nunca durante o uso)."""
        tentativas = 0

        def aplica(_widget, _clock):
            nonlocal tentativas
            tentativas += 1
            if not 0 <= self._current < len(self._rows):
                return False
            ok, rect = self._rows[self._current].compute_bounds(self.queue_list)
            adj = self._scroll.get_vadjustment()
            # linhas novas só têm posição depois do layout
            if not ok or rect.size.height <= 0 or adj.get_page_size() <= 0:
                return tentativas < 20
            centro = rect.origin.y + rect.size.height / 2
            adj.set_value(centro - adj.get_page_size() / 2)
            return False

        self.add_tick_callback(aplica)

    def show_loading(self):
        """Spinner enquanto a fila nova chega (tocar algo)."""
        clear_listbox(self.queue_list)
        self._rows = []
        self._ids, self._meta, self._current = (), (), -1
        self._top.set_visible(False)
        if hasattr(self, "queue_footer"):
            self.queue_footer.set_text("")
        show_loading(self.queue_list)
