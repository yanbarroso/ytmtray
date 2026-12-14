"""Fila: lista, ações no hover e drag and drop."""

from __future__ import annotations

from gi.repository import Gdk, GObject, Gtk

from .widgets import wrap_row


class QueueMixin:
    def _build_queue(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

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
        box.append(top)

        self.queue_list = self._listbox()
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("drop", self._on_queue_drop)
        self.queue_list.add_controller(target)

        overlay = Gtk.Overlay()
        overlay.set_child(self._scrolled(self.queue_list))
        fade = Gtk.Box()
        fade.add_css_class("fade-bottom")
        fade.set_size_request(-1, 24)
        fade.set_valign(Gtk.Align.END)
        fade.set_can_target(False)
        overlay.add_overlay(fade)
        box.append(overlay)
        return box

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
        dst = self._queue_map.get(row.get_index())
        if dst is None:
            return False
        self.backend.move(src, dst)
        self._refresh_queue()
        return True
    def _refresh_queue(self):
        if not hasattr(self, "queue_list"):
            return
        self._clear(self.queue_list)
        queue = self.backend.queue
        current = self.backend.current_index
        if not queue:
            self._queue_map = {}
            if hasattr(self, "queue_footer"):
                self.queue_footer.set_text("Fila vazia")
            self._empty(self.queue_list, "Fila vazia")
            return

        # shortcut: um TrackRow por faixa; fila longa (milhares) custa caro.
        # Trocar por ListView reciclado só se a fila deixar de ser curta.
        order = []
        if 0 <= current < len(queue):
            order.append(current)
        order += [i for i in range(len(queue)) if i != current]
        self._queue_map = {}

        for pos, i in enumerate(order):
            track = queue[i]
            self._queue_map[pos] = i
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
            widget = self._song_widget(
                track,
                playing=(i == current),
                on_play=lambda i=i: self.backend.set_queue(self.backend.queue, i),
                actions=actions,
            )
            row = wrap_row(widget, css_class="queue-row")
            self._make_draggable(row, i)
            self.queue_list.append(row)

        total = self.backend.queue_duration
        h, rem = divmod(int(total), 3600)
        m, s = divmod(rem, 60)
        dur = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        self.queue_footer.set_text(f"{len(queue)} faixas · {dur}")

    # ---------- playlists ----------
