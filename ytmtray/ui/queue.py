"""Fila: cabeçalho com modos, lista e drag and drop."""

from __future__ import annotations

from gi.repository import Gdk, GLib, GObject, Gtk, Pango

from .common import _a11y_label, _plural
from .widgets import (
    clear_listbox,
    make_listbox,
    make_scrolled,
    name_row,
    show_empty,
    show_loading,
    wrap_row,
)


class QueueTab(Gtk.Box):
    """Aba Fila: ordem real da fila, drag and drop e ações no menu ⋯.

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
        self._sync = False
        self._drag_index = -1
        # o Popup não fecha por perda de foco enquanto isto valer
        self.dragging = False
        self._drop_row = None
        self._scroll_token = 0

        top = Gtk.Box(spacing=2)
        info = Gtk.Label(label="Fila vazia")
        info.set_xalign(0)
        info.set_hexpand(True)
        info.set_ellipsize(Pango.EllipsizeMode.END)
        info.add_css_class("dim")
        info.add_css_class("caption")
        self.queue_footer = info
        top.append(info)
        self.shuffle_btn = Gtk.ToggleButton()
        self.shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self.shuffle_btn.set_tooltip_text("Aleatório")
        self.shuffle_btn.connect("toggled", self._on_shuffle)
        self.repeat_btn = Gtk.Button()
        self.repeat_btn.connect("clicked", self._on_repeat)
        self.clear_btn = Gtk.MenuButton()
        self.clear_btn.set_icon_name("edit-clear-all-symbolic")
        self.clear_btn.set_tooltip_text("Limpar fila")
        self.clear_btn.set_popover(self._clear_popover())
        for btn in (self.shuffle_btn, self.repeat_btn):
            btn.add_css_class("toggle-accent")
        for btn in (self.shuffle_btn, self.repeat_btn, self.clear_btn):
            btn.add_css_class("flat")
            top.append(btn)
        self._top = top
        top.set_visible(False)
        self.append(top)

        self.queue_list = make_listbox()
        _a11y_label(self.queue_list, "Fila")
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("motion", self._on_drag_motion)
        target.connect("leave", lambda *_: self._mark_drop(None))
        target.connect("drop", self._on_queue_drop)
        self.queue_list.add_controller(target)

        self._scroll = make_scrolled(self.queue_list)
        self.append(self._scroll)
        self._sync_modes()

    # ---------- cabeçalho ----------

    def _clear_popover(self):
        """Confirma antes: limpar para a música, e não há como retomá-la."""
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(6)
        box.append(Gtk.Label(label="Limpar a fila e parar a música?"))
        self.clear_confirm = Gtk.Button(label="Limpar fila")
        self.clear_confirm.add_css_class("destructive-action")
        self.clear_confirm.connect(
            "clicked", lambda *_: (pop.popdown(), self.backend.clear_queue()))
        box.append(self.clear_confirm)
        pop.set_child(box)
        return pop

    def _on_shuffle(self, button):
        if self._sync:
            return
        self.backend.set_shuffle(button.get_active())
        # a fila muda de ordem e a faixa atual vai para o começo
        self.refresh()
        self.scroll_to_current()

    def _on_repeat(self, _button):
        self.backend.cycle_repeat()
        self._sync_modes()

    def _sync_modes(self):
        """Reflete aleatório/repetir, que também mudam pelo MPRIS e pela extensão."""
        if self.shuffle_btn.get_active() != self.backend.shuffle:
            self._sync = True
            self.shuffle_btn.set_active(self.backend.shuffle)
            self._sync = False
        mode = self.backend.repeat
        self.repeat_btn.set_icon_name(
            "media-playlist-repeat-song-symbolic" if mode == "one"
            else "media-playlist-repeat-symbolic")
        self.repeat_btn.set_tooltip_text(
            {"off": "Repetir: desligado", "all": "Repetir: fila",
             "one": "Repetir: esta faixa"}[mode])
        if mode == "off":
            self.repeat_btn.remove_css_class("accent")
        else:
            self.repeat_btn.add_css_class("accent")

    # ---------- arrastar ----------

    def _make_draggable(self, row, index):
        src = Gtk.DragSource.new()
        src.set_actions(Gdk.DragAction.MOVE)
        src.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(str(index)))
        src.connect("drag-begin", self._on_drag_begin)
        src.connect("drag-end", self._on_drag_end)
        row.add_controller(src)

    def _on_drag_begin(self, src, *_):
        row = src.get_widget()
        if row is not None:
            row.add_css_class("dragging")
            self.dragging = True
            self._drag_index = row.get_index()

    def _on_drag_end(self, src, *_):
        row = src.get_widget()
        if row is not None:
            row.remove_css_class("dragging")
        self._drag_index = -1
        self._mark_drop(None)
        # o foco só volta para a janela um pouco depois de soltar
        GLib.timeout_add(500, self._drag_done)

    def _drag_done(self):
        self.dragging = self._drag_index >= 0
        return False

    def _on_drag_motion(self, _target, _x, y):
        self._mark_drop(self.queue_list.get_row_at_y(int(y)))
        return Gdk.DragAction.MOVE

    def _mark_drop(self, row):
        """Linha no lado em que a faixa vai cair: descendo, ela fica depois."""
        if self._drop_row is not None:
            self._drop_row.remove_css_class("drop-before")
            self._drop_row.remove_css_class("drop-after")
        self._drop_row = row
        if row is None or row.get_index() == self._drag_index:
            return
        depois = 0 <= self._drag_index < row.get_index()
        row.add_css_class("drop-after" if depois else "drop-before")

    def _on_queue_drop(self, _target, value, _x, y):
        self._mark_drop(None)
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

    # ---------- linhas ----------

    def _menu_items(self, i: int):
        """Ações da linha na fila; roda ao abrir o menu, com a posição atual."""
        n, current = len(self.backend.queue), self.backend.current_index
        items = []
        # logo depois da atual já é a próxima
        if i not in (current, current + 1):
            items.append(("Tocar a seguir", lambda: self.backend.play_next(i)))
        if i > 0:
            items.append(("Subir", lambda: self.backend.move(i, i - 1)))
        if i < n - 1:
            items.append(("Descer", lambda: self.backend.move(i, i + 1)))
        items.append(("Remover da fila", lambda: self.backend.remove(i)))
        return items

    def _add_row(self, i: int, track, current: int):
        widget = self._row_factory(
            track,
            playing=(i == current),
            on_play=lambda i=i: self.backend.set_queue(self.backend.queue, i),
            hover_action=(
                "user-trash-symbolic", "Remover da fila",
                lambda _track, i=i: self.backend.remove(i)),
            queue_items=lambda i=i: self._menu_items(i),
            cover=True,
        )
        row = wrap_row(widget, css_class="queue-row")
        self._make_draggable(row, i)
        self.queue_list.append(row)
        return row

    def _footer(self, n: int):
        total = self.backend.queue_duration
        h, rem = divmod(int(total), 3600)
        m, s = divmod(rem, 60)
        dur = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        pos = self.backend.current_index
        onde = f"{pos + 1} de {n}" if n > 1 and pos >= 0 else _plural(n, "faixa")
        self.queue_footer.set_text(f"{onde} · {dur}")
        self._top.set_visible(True)

    def refresh(self):
        """Re-renderiza a lista na ordem real da fila."""
        self._sync_modes()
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
                        self._rows[i].get_child().set_playing(i == current)
                        name_row(self._rows[i])
                self._current = current
            self._footer(n)
            return
        if self._rows and ids[:old_n] == self._ids and meta[:old_n] == self._meta:
            for i in range(old_n, n):
                self._rows.append(self._add_row(i, queue[i], current))
            for i in {self._current, current}:
                if 0 <= i < old_n:
                    self._rows[i].get_child().set_playing(i == current)
                    name_row(self._rows[i])
            self._ids, self._meta, self._current = ids, meta, current
            self._footer(n)
            return

        # remover ou mover uma faixa refaz a lista: guarda a posição da rolagem
        manter = self._rows and len(set(ids) ^ set(self._ids)) <= 1
        pos = self._scroll.get_vadjustment().get_value()
        clear_listbox(self.queue_list)
        self._rows = []
        self._drop_row = None
        self._ids, self._meta, self._current = ids, meta, current
        if not queue:
            if hasattr(self, "queue_footer"):
                self.queue_footer.set_text("Fila vazia")
            self._top.set_visible(False)
            show_empty(
                self.queue_list, "Fila vazia", "Toque algo em Buscar ou Playlists")
            return
        for i, track in enumerate(queue):
            self._rows.append(self._add_row(i, track, current))
        self._footer(n)
        if manter:
            self._restore_scroll(pos)

    def _restore_scroll(self, pos):
        """Devolve a rolagem depois do layout.

        O foco sai da linha destruída e o GTK rola até o novo foco num dos
        quadros seguintes; por isso repete por alguns.
        """
        self._scroll_token += 1
        token = self._scroll_token
        quadros = 0

        def aplica(_widget, _clock):
            nonlocal quadros
            quadros += 1
            if token != self._scroll_token:
                return False
            self._scroll.get_vadjustment().set_value(pos)
            return quadros < 6

        self.add_tick_callback(aplica)

    def scroll_to_current(self):
        """Centraliza a faixa atual ao mostrar a aba (nunca durante o uso)."""
        self._scroll_token += 1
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
        self._drop_row = None
        self._ids, self._meta, self._current = (), (), -1
        self._top.set_visible(False)
        if hasattr(self, "queue_footer"):
            self.queue_footer.set_text("")
        show_loading(self.queue_list)
