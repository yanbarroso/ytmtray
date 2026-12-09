"""Popup GTK4/libadwaita do ytmtray (360x520, ancorado no topo-direita)."""

from __future__ import annotations

import glob
import json
import os
import time

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango

from .backend import CONFIG_DIR, Backend, Track

POPUP_W, POPUP_H = 360, 520
STATE_FILE = os.path.join(CONFIG_DIR, "state.json")
TABS = ("search", "queue", "library")

CSS = """
.popup-card {
  background: @theme_bg_color;
  border-radius: 16px;
  border: 1px solid alpha(@borders, 0.55);
  box-shadow: 0 8px 28px rgba(0,0,0,0.35);
}
.cover {
  border-radius: 8px;
  background: alpha(@theme_fg_color, 0.08);
  box-shadow: 0 2px 6px rgba(0,0,0,0.35);
}
/* knob só aparece no hover/arraste */
scale slider {
  opacity: 0;
  transition: opacity 120ms ease;
}
scale:hover slider,
scale:active slider {
  opacity: 1;
}
/* foco da busca: 1px de acento em vez do anel grosso */
searchentry:focus-within {
  outline: none;
  box-shadow: none;
}
searchentry entry:focus,
searchentry entry:focus-within {
  outline: 0 solid transparent;
  box-shadow: inset 0 0 0 1px rgba(233, 84, 32, 0.7);
}
.now-title { font-weight: 700; }
.song-title { font-weight: 500; }
.dim { opacity: 0.62; }
.dim-label { opacity: 0.62; }
.chip {
  padding: 2px 10px;
  min-height: 22px;
  background: alpha(@theme_fg_color, 0.08);
  border-color: alpha(@borders, 0.6);
}
.chip:checked {
  background: #e95420;
  color: white;
  border-color: transparent;
}
.accent { color: #e95420; }
.playing-title { color: #e95420; }
.eq { color: #e95420; animation: eqpulse 800ms ease-in-out infinite alternate; }
@keyframes eqpulse { from { opacity: 0.35; } to { opacity: 1; } }
.duration { opacity: 0.55; }
.row-actions { opacity: 0; transition: opacity 120ms ease; }
.queue-row:hover .row-actions,
.queue-row:focus-within .row-actions { opacity: 1; }
.popup-tabs > button {
  min-width: 0;
  padding-left: 10px;
  padding-right: 10px;
}
.popup-tabs .tab-active {
  background-color: #e95420;
  background-image: none;
  color: white;
  border-color: transparent;
  box-shadow: none;
}
.toggle-accent:checked { color: #e95420; }
.like-btn { opacity: 0.55; }
.like-btn:checked { opacity: 1; color: #e95420; }
.fade-bottom {
  background: linear-gradient(to bottom, transparent, @theme_bg_color);
}
.dragging { opacity: 0.5; }
"""


def _fmt(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _click(widget, cb):
    """Gtk.ListBoxRow só emite 'activate' em Enter/duplo clique."""
    gesture = Gtk.GestureClick()
    gesture.set_button(1)
    gesture.connect("released", lambda *_: cb())
    widget.add_controller(gesture)


def _square_cover(data: bytes, size: int = 64):
    """Corta no centro e escala para size×size: capa sempre igual no popup."""
    loader = GdkPixbuf.PixbufLoader()
    loader.write(data)
    loader.close()
    src = loader.get_pixbuf()
    w, h = src.get_width(), src.get_height()
    side = min(w, h)
    src = src.new_subpixbuf((w - side) // 2, (h - side) // 2, side, side)
    return src.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)


class Popup(Gtk.Window):
    def __init__(self, app, backend: Backend):
        super().__init__(application=app)
        self.backend = backend
        self._seeking = False
        self._cover_for = None
        self._progress_vid = None
        self._layer = None
        self._search_timer = 0
        self._results = None
        self._shown = 18
        self._sync = False
        self._filter = "songs"
        self._query = ""
        self._playlists = []
        self._playlists_loading = False
        self._error_msg = ""
        self._error_ts = 0.0
        self._compact = None
        self._expanded = False
        self._last_tab = "search"
        self._built = set()
        self._auth = None
        self._restored = False
        self._load_state()

        self._layer = None
        self._setup_layer()
        self.set_decorated(False)
        self.set_title("YouTube Music")
        self.set_default_size(POPUP_W, 240)
        self.set_resizable(False)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("popup-card")
        for side, value in (("top", 8), ("bottom", 8), ("start", 8), ("end", 8)):
            getattr(card, f"set_margin_{side}")(value)
        self.set_child(card)

        card.append(self._build_now_playing())

        # abas só aparecem expandido (conteúdo é construído na primeira abertura)
        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.revealer.set_transition_duration(200)
        tabs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.tabs_box = tabs

        switcher = Gtk.StackSwitcher()
        switcher.add_css_class("popup-tabs")
        self.tab_switcher = switcher
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        switcher.set_stack(self.stack)
        switcher.set_halign(Gtk.Align.CENTER)
        tabs.append(switcher)
        tabs.append(self.stack)

        self._pages = {}
        for key, title in (("search", "Buscar"), ("queue", "Fila"), ("library", "Playlists")):
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.stack.add_titled(page, key, title)
            self._pages[key] = page
        self.stack.connect("notify::visible-child", lambda *_: self._on_tab_changed())
        self.revealer.set_child(tabs)
        card.append(self.revealer)

        self._load_css()
        self._setup_keys()

        backend.connect("queue-changed", lambda *_: self._refresh_queue())
        backend.connect("error", lambda _b, msg: self._show_error(msg))
        self._refresh_queue()
        # valida o login antes de pedir playlists (falha cedo e explica)
        backend.check_auth(self._show_auth)

        GLib.timeout_add(500, self._tick)

    # ---------- construção ----------

    def _style_tabs(self, name):
        order = ["search", "queue", "library"]
        buttons = []
        child = self.tab_switcher.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Button):
                buttons.append(child)
            child = child.get_next_sibling()
        for btn in buttons:
            btn.remove_css_class("tab-active")
        if name in order and order.index(name) < len(buttons):
            buttons[order.index(name)].add_css_class("tab-active")

    # ---------- recolhido / expandido ----------

    def _load_state(self):
        try:
            with open(STATE_FILE) as fh:
                data = json.load(fh)
        except Exception:
            return
        if data.get("last_tab") in TABS:
            self._last_tab = data["last_tab"]
        self._expanded = bool(data.get("expanded"))

    def _save_state(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(STATE_FILE, "w") as fh:
                json.dump(
                    {"expanded": self._expanded, "last_tab": self._last_tab}, fh
                )
        except Exception:
            pass

    def _monitor_height(self):
        display = self.get_display()
        surface = self.get_surface()
        mon = display.get_monitor_at_surface(surface) if surface else None
        if mon is None:
            mon = display.get_monitors().get_item(0)
        return mon.get_geometry().height if mon else 720

    def _set_max_height(self):
        """Topo fixo: só a área das abas cresce, até 70% da altura da tela."""
        limit = int(self._monitor_height() * 0.7)
        self._tabs_h = max(180, min(430, limit - 220))
        self.tabs_box.set_size_request(-1, self._tabs_h)

    def _ensure_page(self, key):
        if key in self._built:
            return
        builder = {
            "search": self._build_search,
            "queue": self._build_queue,
            "library": self._build_playlists,
        }[key]
        self._pages[key].append(builder())
        self._built.add(key)
        if key == "queue":
            self._refresh_queue()
        elif key == "library":
            self._apply_auth()

    def _on_tab_changed(self):
        name = self.stack.get_visible_child_name()
        if name not in TABS:
            return
        self._last_tab = name
        self._ensure_page(name)
        self._style_tabs(name)
        self._save_state()

    def set_expanded(self, on, tab=None, focus=False, animate=True):
        if tab in TABS:
            self._last_tab = tab
        self._expanded = bool(on)
        self._ensure_page(self._last_tab)
        if self.stack.get_visible_child_name() != self._last_tab:
            self.stack.set_visible_child_name(self._last_tab)
        self._style_tabs(self._last_tab)
        self._set_mini(on)
        if on:
            self._set_max_height()
        if not animate:
            self.revealer.set_transition_duration(0)
        self.revealer.set_reveal_child(on)
        if not animate:
            self.revealer.set_transition_duration(200)
        self.expand_btn.set_icon_name("pan-up-symbolic" if on else "pan-down-symbolic")
        self.expand_btn.set_tooltip_text("Recolher" if on else "Expandir")
        self._save_state()
        GLib.idle_add(self._resize)
        GLib.timeout_add(240, self._resize)
        if on and focus:
            GLib.timeout_add(220, self._focus_search)

    def _focus_search(self):
        if not hasattr(self, "search_entry"):
            return False
        self.search_entry.grab_focus()
        n = len(self.search_entry.get_text())
        self.search_entry.select_region(n, n)
        return False

    def toggle_expanded(self):
        self.set_expanded(not self._expanded)

    def _open_tab(self, name):
        if self._expanded:
            self.stack.set_visible_child_name(name)
        else:
            self.set_expanded(True, tab=name)

    def _set_mini(self, on):
        if on == self._compact:
            return
        self._compact = on
        for widget in (self.progress, self.times_box, self.controls_box, self.vol_box):
            widget.set_visible(not on)
        self.compact_play.set_visible(on)
        self.cover.set_size_request(40 if on else 64, 40 if on else 64)

    def _collapsed_height(self):
        if getattr(self, "_collapsed_h", None):
            return self._collapsed_h
        measure = self.get_child().measure(Gtk.Orientation.VERTICAL, POPUP_W)
        self._collapsed_h = max(180, measure.natural + 2)
        return self._collapsed_h

    def _resize(self):
        if self._expanded:
            limit = int(self._monitor_height() * 0.7)
            self.set_default_size(POPUP_W, min(limit, 220 + getattr(self, "_tabs_h", 430)))
        else:
            self.set_default_size(POPUP_W, self._collapsed_height())
        return False

    def _restore_state(self):
        if self._restored:
            return
        self._collapsed_height()
        self._restored = True
        if self._expanded:
            self.set_expanded(True, animate=False)
        else:
            self.set_default_size(POPUP_W, self._collapsed_height())

    def _build_now_playing(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        top = Gtk.Box(spacing=10)
        self.cover = Gtk.Picture()
        self.cover.set_size_request(64, 64)
        self.cover.set_content_fit(Gtk.ContentFit.COVER)
        self.cover.add_css_class("cover")
        self.cover.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        _click(self.cover, lambda: self._open_tab("queue"))
        top.append(self.cover)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        texts.set_valign(Gtk.Align.CENTER)
        texts.set_hexpand(True)
        self.title_lbl = Gtk.Label(label="Nada tocando")
        self.title_lbl.add_css_class("now-title")
        self.title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_lbl.set_xalign(0)
        self.artist_lbl = Gtk.Label(label="Busque uma música para começar")
        self.artist_lbl.add_css_class("dim")
        self.artist_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist_lbl.set_xalign(0)
        texts.append(self.title_lbl)
        texts.append(self.artist_lbl)
        top.append(texts)

        # mini player (expandido): capa 40 + título + play/pause
        self.compact_play = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.compact_play.add_css_class("circular")
        self.compact_play.set_size_request(34, 34)
        self.compact_play.set_valign(Gtk.Align.CENTER)
        self.compact_play.set_visible(False)
        self.compact_play.connect("clicked", lambda *_: self.backend.toggle())
        top.append(self.compact_play)

        right = Gtk.Box(spacing=2)
        right.set_valign(Gtk.Align.CENTER)
        for icon, tip, tab in (
            ("system-search-symbolic", "Buscar (Ctrl+F)", "search"),
            ("view-list-symbolic", "Fila", "queue"),
            ("playlist-symbolic", "Playlists", "library"),
        ):
            btn = Gtk.Button.new_from_icon_name(icon)
            btn.add_css_class("flat")
            btn.set_size_request(26, 26)
            btn.set_tooltip_text(tip)
            btn.connect("clicked", lambda *_, t=tab: self._open_tab(t))
            right.append(btn)
        self.expand_btn = Gtk.Button.new_from_icon_name("pan-down-symbolic")
        self.expand_btn.add_css_class("flat")
        self.expand_btn.set_size_request(26, 26)
        self.expand_btn.set_tooltip_text("Expandir")
        self.expand_btn.connect("clicked", lambda *_: self.toggle_expanded())
        right.append(self.expand_btn)
        top.append(right)

        box.append(top)

        self.progress = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.progress.set_draw_value(False)
        self.progress.set_sensitive(False)
        self.progress.connect("change-value", self._on_seek)
        box.append(self.progress)

        times = Gtk.Box(spacing=6)
        self.time_lbl = Gtk.Label(label="0:00")
        self.dur_lbl = Gtk.Label(label="0:00")
        for lab, align in ((self.time_lbl, 0), (self.dur_lbl, 1)):
            lab.add_css_class("dim")
            lab.add_css_class("caption")
            lab.set_xalign(align)
            lab.set_hexpand(True)
            times.append(lab)
        box.append(times)

        controls = Gtk.Box(spacing=4)
        self.controls_box = controls
        controls.set_halign(Gtk.Align.CENTER)
        self.shuffle_btn = Gtk.ToggleButton()
        self.shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self.shuffle_btn.set_tooltip_text("Aleatório")
        self.shuffle_btn.connect("toggled", lambda b: self.backend.set_shuffle(b.get_active()))
        prev = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        prev.connect("clicked", lambda *_: self.backend.previous())
        self.play_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.play_btn.connect("clicked", lambda *_: self.backend.toggle())
        nxt = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        nxt.connect("clicked", lambda *_: self.backend.next())
        self.repeat_btn = Gtk.Button.new_from_icon_name("media-playlist-repeat-symbolic")
        self.repeat_btn.set_tooltip_text("Repetir: desligado")
        self.repeat_btn.connect("clicked", lambda *_: self._on_repeat())
        self.like_btn = Gtk.ToggleButton()
        self.like_btn.set_icon_name("emblem-favorite-symbolic")
        self.like_btn.set_tooltip_text("Curtir no YouTube Music")
        self.like_btn.connect("toggled", lambda b: self._on_like(b.get_active()))
        self.shuffle_btn.add_css_class("toggle-accent")
        self.like_btn.add_css_class("like-btn")
        for btn in (self.shuffle_btn, prev, self.play_btn, nxt, self.repeat_btn, self.like_btn):
            btn.add_css_class("circular")
            btn.set_size_request(32, 32)
            controls.append(btn)
        box.append(controls)

        vol = Gtk.Box(spacing=6)
        self.vol_box = vol
        self.vol_icon = Gtk.Image.new_from_icon_name("audio-volume-medium-symbolic")
        self.vol_icon.add_css_class("dim")
        vol.append(self.vol_icon)
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume.set_draw_value(False)
        self.volume.set_hexpand(True)
        self.volume.set_value(self.backend.volume)
        # change-value só dispara em ação do usuário (set_value programático não)
        self.volume.connect("change-value", self._on_volume)
        vol.append(self.volume)
        self.vol_lbl = Gtk.Label(label=f"{self.backend.volume}%")
        self.vol_lbl.add_css_class("dim")
        self.vol_lbl.add_css_class("caption")
        self.vol_lbl.set_width_chars(4)
        self.vol_lbl.set_xalign(1)
        vol.append(self.vol_lbl)
        box.append(vol)

        times_box = times
        self.times_box = times_box
        return box

    def _build_search(self):
        self.search_stack = Gtk.Stack()
        self.search_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_hexpand(True)
        self.search_entry.set_placeholder_text("Música, artista, álbum ou playlist…")
        self.search_entry.connect("search-changed", self._on_search_changed)
        box.append(self.search_entry)

        strip = Gtk.Box(spacing=4)
        self.chips = {}
        for key, label in (
            ("songs", "Músicas"), ("artists", "Artistas"),
            ("albums", "Álbuns"), ("playlists", "Playlists"),
        ):
            chip = Gtk.ToggleButton(label=label)
            chip.add_css_class("chip")
            chip.connect("toggled", lambda b, k=key: self._on_chip(k))
            strip.append(chip)
            self.chips[key] = chip
        self.chips["songs"].set_active(True)
        box.append(strip)

        self.search_list = self._listbox()
        self.search_scroll = self._scrolled(self.search_list)
        adj = self.search_scroll.get_vadjustment()
        adj.connect("value-changed", self._on_search_scroll)
        box.append(self.search_scroll)
        self.search_stack.add_named(box, "results")

        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        head = Gtk.Box(spacing=4)
        back = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back.add_css_class("flat")
        back.set_tooltip_text("Voltar")
        back.connect("clicked", lambda *_: self.search_stack.set_visible_child_name("results"))
        head.append(back)
        self.detail_title = Gtk.Label(label="")
        self.detail_title.set_hexpand(True)
        self.detail_title.set_xalign(0)
        self.detail_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.detail_title.add_css_class("now-title")
        head.append(self.detail_title)
        self.detail_play = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.detail_play.add_css_class("flat")
        self.detail_play.set_tooltip_text("Tocar tudo")
        self.detail_play.connect("clicked", lambda *_: self._play_detail(False))
        head.append(self.detail_play)
        detail_shuffle = Gtk.Button.new_from_icon_name("media-playlist-shuffle-symbolic")
        detail_shuffle.add_css_class("flat")
        detail_shuffle.set_tooltip_text("Embaralhar")
        detail_shuffle.connect("clicked", lambda *_: self._play_detail(True))
        head.append(detail_shuffle)
        detail.append(head)
        self.detail_list = self._listbox()
        detail.append(self._scrolled(self.detail_list))
        self.search_stack.add_named(detail, "detail")
        self._detail_tracks = []

        return self.search_stack

    def _build_queue(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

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

    def _build_playlists(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.auth_lbl = Gtk.Label(label="Verificando login…")
        self.auth_lbl.set_xalign(0)
        self.auth_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.auth_lbl.set_max_width_chars(40)
        self.auth_lbl.add_css_class("dim-label")
        self.auth_lbl.add_css_class("caption")
        box.append(self.auth_lbl)
        self.playlist_list = self._listbox()
        box.append(self._scrolled(self.playlist_list))
        return box

    def _listbox(self):
        lb = Gtk.ListBox()
        lb.add_css_class("boxed-list")
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        return lb

    @staticmethod
    def _scrolled(child):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_vexpand(True)
        sw.set_child(child)
        return sw

    # ---------- busca ----------

    def _on_chip(self, key):
        chip = self.chips[key]
        if not chip.get_active():
            if not any(c.get_active() for c in self.chips.values()):
                chip.set_active(True)
            return
        for k, other in self.chips.items():
            if k != key and other.get_active():
                other.set_active(False)
        self._filter = key
        if self._query:
            self._run_search(self._query)

    def _on_search_changed(self, entry):
        """Debounce de 400 ms: busca sem precisar de Enter."""
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        query = entry.get_text().strip()
        self._query = query
        if not query:
            self._results = None
            self._clear(self.search_list)
            return
        self._search_timer = GLib.timeout_add(400, lambda: self._run_search(query))

    def _run_search(self, query):
        self._search_timer = 0
        self._shown = 18
        self._loading(self.search_list)
        self.backend.search_filter(query, self._filter, self._set_results)
        return GLib.SOURCE_REMOVE

    def _set_results(self, result):
        self._results = result
        self._render_results()

    def _on_search_scroll(self, adj):
        if not self._results:
            return
        if adj.get_value() >= adj.get_upper() - adj.get_page_size() - 80:
            if self._shown < len(self._results):
                self._shown += 18
                self._render_results()

    def _render_results(self):
        self._clear(self.search_list)
        res = self._results or []
        if not res:
            text = (
                f'Nada encontrado para "{self._query}"'
                if self._query else "Digite para buscar"
            )
            self._empty(self.search_list, text)
            return
        kind = self._filter
        current = self.backend.current
        if kind == "songs":
            self.backend.prefetch(res[:2])
            for track in res[: self._shown]:
                playing = bool(current and track.video_id == current.video_id)
                self.search_list.append(self._song_row(track, playing))
        elif kind == "artists":
            for title, cid in res[: self._shown]:
                self.search_list.append(self._simple_row(
                    title, lambda t=title, c=cid: self._open_detail("artist", c, t)))
        elif kind == "albums":
            for title, bid, who in res[: self._shown]:
                text = f"{title} · {who}" if who else title
                self.search_list.append(self._simple_row(
                    text, lambda t=title, b=bid: self._open_detail("album", b, t)))
        else:
            for title, pid, who in res[: self._shown]:
                text = f"{title} · {who}" if who else title
                self.search_list.append(self._simple_row(
                    text, lambda t=title, p=pid: self._open_detail("playlist", p, t)))

    def _loading(self, listbox):
        self._clear(listbox)
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        spinner = Gtk.Spinner()
        spinner.start()
        for side, value in (("top", 18), ("bottom", 18)):
            getattr(spinner, f"set_margin_{side}")(value)
        row.set_child(spinner)
        listbox.append(row)

    # ---------- detalhe (artista/álbum/playlist) ----------

    def _open_detail(self, kind, browse_id, title):
        self.detail_title.set_text(title)
        self._detail_kind = kind
        self._detail_id = browse_id
        self._detail_tracks = []
        self.search_stack.set_visible_child_name("detail")
        self._loading(self.detail_list)
        if kind == "artist":
            self.backend.artist_tracks(browse_id, self._show_detail)
        elif kind == "album":
            self.backend.album_tracks(browse_id, self._show_detail)
        else:
            self.backend.playlist_tracks(browse_id, self._show_detail)

    def _show_detail(self, tracks):
        self._detail_tracks = tracks
        self._clear(self.detail_list)
        if not tracks:
            self._empty(self.detail_list, "Nada encontrado")
            return
        current = self.backend.current
        for i, track in enumerate(tracks):
            playing = bool(current and track.video_id == current.video_id)
            self.detail_list.append(
                self._song_row(track, playing,
                               on_play=lambda i=i: self.backend.set_queue(self._detail_tracks, i)))

    def _play_detail(self, shuffle):
        if self._detail_tracks:
            self.backend.play_tracks(self._detail_tracks, shuffle)
            self.stack.set_visible_child_name("queue")

    # ---------- menu do item ----------

    def _menu_button(self, label, cb):
        btn = Gtk.Button(label=label)
        btn.add_css_class("flat")
        child = btn.get_child()
        if isinstance(child, Gtk.Label):
            child.set_xalign(0)
        btn.connect("clicked", lambda *_: cb())
        return btn

    def _track_menu(self, track):
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        box.append(self._menu_button(
            "Tocar a seguir",
            lambda: (self.backend.insert_next(track), pop.popdown())))
        box.append(self._menu_button(
            "Adicionar à fila",
            lambda: (self.backend.enqueue(track), pop.popdown())))

        if self._playlists:
            sub = Gtk.Popover()
            sbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            sbox.set_margin_top(4)
            sbox.set_margin_bottom(4)
            for title, pid, _count in self._playlists:
                sbox.append(self._menu_button(
                    title,
                    lambda p=pid: (
                        self.backend.add_to_playlist(
                            p, track.video_id,
                            lambda ok: self._show_error(
                                "Adicionado à playlist" if ok else "Falhou (login?)")),
                        sub.popdown(), pop.popdown())))
            sub.set_child(sbox)
            more = Gtk.MenuButton(label="Adicionar à playlist")
            more.add_css_class("flat")
            more.get_child().set_xalign(0)
            more.set_popover(sub)
            box.append(more)
        else:
            if self.backend.auth and not self._playlists_loading:
                self._load_playlists()
            text = (
                "Adicionar à playlist (carregando…)"
                if self.backend.auth
                else "Adicionar à playlist (sem login)"
            )
            box.append(self._menu_button(
                text,
                lambda: (
                    self._show_error(
                        "Playlists carregando…" if self.backend.auth
                        else "Sem login: refaça o browser.json"
                    ),
                    pop.popdown(),
                )))

        if track.artist_id:
            box.append(self._menu_button(
                "Ir para o artista",
                lambda: (self._open_detail("artist", track.artist_id, track.artist), pop.popdown())))
        if track.album_id:
            box.append(self._menu_button(
                "Ir para o álbum",
                lambda: (self._open_detail("album", track.album_id, track.album), pop.popdown())))

        pop.set_child(box)
        btn = Gtk.MenuButton()
        btn.set_icon_name("view-more-symbolic")
        btn.add_css_class("flat")
        btn.set_tooltip_text("Mais opções")
        btn.set_popover(pop)
        return btn

    def _song_row(self, track, playing=False, on_play=None):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=6)
        for side, value in (("top", 6), ("bottom", 6), ("start", 8), ("end", 6)):
            getattr(box, f"set_margin_{side}")(value)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        texts.set_hexpand(True)
        line = Gtk.Box(spacing=4)
        if playing:
            eq = Gtk.Image.new_from_icon_name("media-eq-symbolic")
            eq.add_css_class("eq")
            line.append(eq)
        title = Gtk.Label(label=track.title)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_xalign(0)
        title.add_css_class("playing-title" if playing else "song-title")
        line.append(title)
        sub = Gtk.Label(label=track.artist or track.album)
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        sub.set_xalign(0)
        sub.add_css_class("dim")
        sub.add_css_class("caption")
        texts.append(line)
        texts.append(sub)
        box.append(texts)

        if track.duration:
            dur = Gtk.Label(label=_fmt(track.duration))
            dur.add_css_class("duration")
            dur.add_css_class("caption")
            dur.set_valign(Gtk.Align.CENTER)
            box.append(dur)

        play = Gtk.Button.new_from_icon_name(
            "media-playback-pause-symbolic" if playing else "media-playback-start-symbolic")
        play.add_css_class("flat")
        play.set_tooltip_text("Tocar")
        if on_play:
            play.connect("clicked", lambda *_: on_play())
        else:
            play.connect("clicked", lambda *_, t=track: self.backend.play_radio(t))
        box.append(play)

        add = Gtk.Button.new_from_icon_name("list-add-symbolic")
        add.add_css_class("flat")
        add.set_tooltip_text("Adicionar à fila")
        add.connect("clicked", lambda *_, t=track: self.backend.enqueue(t))
        box.append(add)

        box.append(self._track_menu(track))

        row.set_child(box)
        if on_play:
            _click(row, on_play)
        else:
            _click(row, lambda t=track: self.backend.play_radio(t))
        return row

    def _queue_loading(self):
        """Garante a aba Fila construída antes de mexer nos widgets dela."""
        self._ensure_page("queue")
        self._loading(self.queue_list)
        if not self._expanded:
            self.set_expanded(True, tab="queue")
        else:
            self.stack.set_visible_child_name("queue")

    def _open_playlist(self, pid, shuffle=False):
        self._queue_loading()
        self.backend.playlist_tracks(
            pid, lambda tracks: self._play_loaded(tracks, shuffle)
        )

    def _play_loaded(self, tracks, shuffle=False):
        if not tracks:
            self._show_error("Nada para tocar")
            return
        self.backend.play_tracks(tracks, shuffle)
        self._open_tab("queue")

    # ---------- fila ----------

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

        order = []
        if 0 <= current < len(queue):
            order.append(current)
        order += [i for i in range(len(queue)) if i != current]
        self._queue_map = {}

        for pos, i in enumerate(order):
            track = queue[i]
            self._queue_map[pos] = i
            row = Gtk.ListBoxRow()
            row.add_css_class("queue-row")
            box = Gtk.Box(spacing=4)
            for side, value in (("top", 4), ("bottom", 4), ("start", 8), ("end", 4)):
                getattr(box, f"set_margin_{side}")(value)

            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            texts.set_hexpand(True)
            line = Gtk.Box(spacing=4)
            if i == current:
                eq = Gtk.Image.new_from_icon_name("media-eq-symbolic")
                eq.add_css_class("eq")
                line.append(eq)
            title = Gtk.Label(label=track.title)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_xalign(0)
            title.add_css_class("playing-title" if i == current else "song-title")
            line.append(title)
            sub = Gtk.Label(label=track.artist or track.album)
            sub.set_ellipsize(Pango.EllipsizeMode.END)
            sub.set_xalign(0)
            sub.add_css_class("dim")
            sub.add_css_class("caption")
            texts.append(line)
            texts.append(sub)
            box.append(texts)

            actions = Gtk.Box(spacing=0)
            actions.add_css_class("row-actions")
            for icon, tip, cb in (
                ("media-skip-forward-symbolic", "Tocar a seguir",
                 lambda *_, i=i: self.backend.play_next(i)),
                ("go-up-symbolic", "Subir", lambda *_, i=i: self.backend.move(i, i - 1)),
                ("go-down-symbolic", "Descer", lambda *_, i=i: self.backend.move(i, i + 1)),
            ):
                btn = Gtk.Button.new_from_icon_name(icon)
                btn.add_css_class("flat")
                btn.set_tooltip_text(tip)
                btn.connect("clicked", cb)
                actions.append(btn)
            box.append(actions)

            remove = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            remove.add_css_class("flat")
            remove.set_tooltip_text("Remover")
            remove.connect("clicked", lambda *_, i=i: self.backend.remove(i))
            box.append(remove)

            row.set_child(box)
            _click(row, lambda i=i: self.backend.set_queue(self.backend.queue, i))
            self._make_draggable(row, i)
            self.queue_list.append(row)

        total = self.backend.queue_duration
        h, rem = divmod(int(total), 3600)
        m, s = divmod(rem, 60)
        dur = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        self.queue_footer.set_text(f"{len(queue)} faixas · {dur}")

    # ---------- playlists ----------

    def _show_auth(self, result):
        self._auth = result
        self.backend.auth = result[0]
        if hasattr(self, "auth_lbl"):
            self._apply_auth()

    def _apply_auth(self):
        if not self._auth:
            return
        ok, msg = self._auth
        if not ok:
            if not getattr(self, "_auth_notified", False):
                self._auth_notified = True
                app = self.get_application()
                if app:
                    note = Gio.Notification.new("Login do YouTube Music")
                    note.set_body(
                        "Sem acesso à biblioteca/playlists. "
                        "Refaça o login (README → Login)."
                    )
                    app.send_notification("ytmtray-auth", note)
            if hasattr(self, "auth_lbl"):
                self.auth_lbl.set_text(f"Login do YouTube Music: {msg}")
                self._clear(self.playlist_list)
                self._empty(
                    self.playlist_list,
                    "Gere ~/.config/ytmtray/browser.json e reinicie o app "
                    "(veja README → Login).",
                )
            return
        if hasattr(self, "auth_lbl"):
            self.auth_lbl.set_text("Login do YouTube Music: OK")
        self._load_playlists()

    def _load_playlists(self, force=False):
        """Carrega a biblioteca uma vez e mantém cache para o menu ⋯."""
        if not self.backend.auth or self._playlists_loading:
            return
        if self._playlists and not force:
            if hasattr(self, "playlist_list"):
                self._render_playlists()
            return
        self._playlists_loading = True

        def show(items):
            self._playlists_loading = False
            self._playlists = list(items)
            if hasattr(self, "playlist_list"):
                self._render_playlists()

        self.backend.library_playlists(show)

    def _render_playlists(self):
        self._clear(self.playlist_list)
        if not self._playlists:
            self._empty(self.playlist_list, "Nenhuma playlist na biblioteca")
            return
        for title, pid, count in self._playlists:
            label = f"{title}  ·  {count}" if count else title
            self.playlist_list.append(
                self._simple_row(
                    label,
                    lambda p=pid: self._open_playlist(p),
                    shuffle_cb=lambda p=pid: self._open_playlist(p, True),
                )
            )

    def _refresh_playlists(self):
        if not hasattr(self, "playlist_list"):
            return
        if not self.backend.auth:
            return
        self._loading(self.playlist_list)
        self._load_playlists(force=True)

    # ---------- estado ----------

    def _tick(self):
        b = self.backend
        track = b.current
        if track:
            self.title_lbl.set_text(track.title)
            if self._error_msg and time.monotonic() - self._error_ts < 5:
                self.artist_lbl.set_text(self._error_msg)
            else:
                self._error_msg = ""
                self.artist_lbl.set_text(track.artist or track.album)
            if self._cover_for != track.video_id and track.thumbnail:
                self._cover_for = track.video_id
                self.backend.fetch_bytes(
                    track.thumbnail,
                    lambda data, vid=track.video_id: self._set_cover(data, vid),
                )
            if track.video_id != self._progress_vid:
                # trocou de faixa: zera barra e tempos até o mpv informar
                self._progress_vid = track.video_id
                self._seeking = False
                self.progress.set_range(0, 1)
                self.progress.set_value(0)
                self.progress.set_sensitive(False)
                self.time_lbl.set_text("0:00")
                self.dur_lbl.set_text("0:00")
        if b.duration > 0 and not self._seeking:
            pos = min(max(b.time_pos, 0.0), b.duration)
            self.progress.set_sensitive(True)
            self.progress.set_range(0, b.duration)
            self.progress.set_value(pos)
            self.time_lbl.set_text(_fmt(pos))
            self.dur_lbl.set_text(_fmt(b.duration))
        icon = "media-playback-pause-symbolic" if b.playing else "media-playback-start-symbolic"
        if self.play_btn.get_icon_name() != icon:
            self.play_btn.set_icon_name(icon)
            self.compact_play.set_icon_name(icon)
        if self.shuffle_btn.get_active() != b.shuffle:
            self.shuffle_btn.set_active(b.shuffle)
        if track:
            liked = b.is_liked(track.video_id)
            if liked != self.like_btn.get_active():
                self._sync = True
                self.like_btn.set_active(liked)
                self._sync = False
        # volume é um só (stream do PipeWire): reflete scroll e Configurações > Som
        vol = b.volume
        if int(self.volume.get_value()) != vol:
            self.volume.set_value(vol)
        self.vol_lbl.set_text(f"{vol}%")
        vi = (
            "audio-volume-muted-symbolic" if vol == 0
            else "audio-volume-low-symbolic" if vol < 34
            else "audio-volume-medium-symbolic" if vol < 67
            else "audio-volume-high-symbolic"
        )
        if self.vol_icon.get_icon_name() != vi:
            self.vol_icon.set_from_icon_name(vi)
        self.vol_icon.set_tooltip_text(f"Volume: {vol}%")
        return True

    def _on_volume(self, _scale, _scroll, value):
        self.backend.volume = int(value)
        return False

    def _on_repeat(self):
        mode = self.backend.cycle_repeat()
        one = mode == "one"
        self.repeat_btn.set_icon_name(
            "media-playlist-repeat-song-symbolic" if one
            else "media-playlist-repeat-symbolic")
        self.repeat_btn.set_tooltip_text(
            {"off": "Repetir: desligado", "all": "Repetir: fila",
             "one": "Repetir: esta faixa"}[mode])
        if one or mode == "all":
            self.repeat_btn.add_css_class("accent")
        else:
            self.repeat_btn.remove_css_class("accent")

    def _on_like(self, active):
        if getattr(self, "_sync", False):
            return
        track = self.backend.current
        if not track:
            return
        self.backend.set_like(
            track.video_id, active,
            done=lambda ok: self._like_result(ok, active))

    def _like_result(self, ok, wanted):
        if ok:
            return
        self._show_error("Não consegui curtir (login?)")
        self._sync = True
        self.like_btn.set_active(not wanted)
        self._sync = False

    def _set_cover(self, data, video_id):
        if self._cover_for != video_id:
            return
        try:
            texture = Gdk.Texture.new_for_pixbuf(_square_cover(data))
            self.cover.set_paintable(texture)
        except Exception:
            pass
        try:
            cache = os.path.join(GLib.get_user_cache_dir(), "ytmtray")
            os.makedirs(cache, exist_ok=True)
            # nome por faixa: artUrl igual em toda faixa nao recarrega a capa
            # no indicador do painel (que compara a URL)
            path = os.path.join(cache, f"cover-{video_id}.img")
            with open(path, "wb") as fh:
                fh.write(data)
            # cache sem poda cresce ~100 MB/mes; mantem as 32 mais recentes
            covers = sorted(
                glob.glob(os.path.join(cache, "cover-*.img")), key=os.path.getmtime
            )
            for old in covers[:-32]:
                os.unlink(old)
            self.backend.set_art(GLib.filename_to_uri(path, None) if hasattr(GLib, "filename_to_uri") else "file://" + path)
        except Exception:
            pass

    def _on_seek(self, scale, scroll, value):
        if self.backend.duration > 0:
            self._seeking = True
            self.backend.seek(value)
            self.time_lbl.set_text(_fmt(value))
            GLib.timeout_add(500, self._clear_seeking)
        return False

    def _clear_seeking(self):
        self._seeking = False
        return False

    def _show_error(self, msg):
        self._error_msg = msg[:100]
        self._error_ts = time.monotonic()
        self.artist_lbl.set_text(self._error_msg)

    # ---------- util ----------

    def _simple_row(self, text, cb, shuffle_cb=None):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=6)
        for side, value in (("top", 6), ("bottom", 6), ("start", 8), ("end", 8)):
            getattr(box, f"set_margin_{side}")(value)
        lab = Gtk.Label(label=text)
        lab.set_ellipsize(Pango.EllipsizeMode.END)
        lab.set_xalign(0)
        lab.set_hexpand(True)
        box.append(lab)
        if shuffle_cb is not None:
            shuf = Gtk.Button.new_from_icon_name("media-playlist-shuffle-symbolic")
            shuf.add_css_class("flat")
            shuf.set_tooltip_text("Tocar aleatório")
            shuf.connect("clicked", lambda *_: shuffle_cb())
            box.append(shuf)
        row.set_child(box)
        _click(row, cb)
        return row

    def _clear(self, listbox):
        while (child := listbox.get_first_child()) is not None:
            listbox.remove(child)

    def _empty(self, listbox, text):
        row = Gtk.ListBoxRow()
        lab = Gtk.Label(label=text)
        lab.add_css_class("dim")
        lab.set_wrap(True)
        lab.set_justify(Gtk.Justification.CENTER)
        for side, value in (("top", 14), ("bottom", 14)):
            getattr(lab, f"set_margin_{side}")(value)
        row.set_child(lab)
        listbox.append(row)

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        user_css = os.path.join(CONFIG_DIR, "style.css")
        if os.path.exists(user_css):
            try:
                user = Gtk.CssProvider()
                user.load_from_path(user_css)
                Gtk.StyleContext.add_provider_for_display(
                    Gdk.Display.get_default(), user, Gtk.STYLE_PROVIDER_PRIORITY_USER
                )
            except Exception:
                pass

    # ---------- janela ----------

    def _setup_layer(self):
        """Ancora no painel só onde o compositor suporta (wlr-layer-shell).

        GNOME/Mutter NÃO implementa layer-shell, então lá o popup flutua como
        janela normal. Ancorar no painel do GNOME exige extensão (fase 2).
        """
        if not os.environ.get("WAYLAND_DISPLAY") or os.environ.get("GDK_BACKEND") == "x11":
            return
        try:
            import gi

            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as Layer

            if not Layer.is_supported():
                return
            Layer.init_for_window(self)
            Layer.set_layer(self, Layer.Layer.TOP)
            for edge in (Layer.Edge.TOP, Layer.Edge.RIGHT):
                Layer.set_anchor(self, edge, True)
            Layer.set_margin(self, Layer.Edge.TOP, 6)
            Layer.set_margin(self, Layer.Edge.RIGHT, 6)
            Layer.set_keyboard_mode(self, Layer.KeyboardMode.ON_DEMAND)
            self._layer = Layer
        except Exception:
            self._layer = None

    def _setup_keys(self):
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    def _on_key(self, _c, keyval, _code, state):
        from gi.repository import Gdk as _Gdk

        if keyval == _Gdk.KEY_Escape:
            if self._expanded:
                self.set_expanded(False)
            else:
                self.hide_popup()
            return True
        if (state & _Gdk.ModifierType.CONTROL_MASK) and keyval in (
            _Gdk.KEY_f, _Gdk.KEY_F
        ):
            self.set_expanded(True, tab="search", focus=True)
            return True
        return False

    def show_popup(self):
        self.present()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.ON_DEMAND)
        self._restore_state()
        if self._expanded and self._last_tab == "search":
            self._focus_search()

    def hide_popup(self):
        self.hide()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.NONE)

    def toggle(self):
        if self.get_visible():
            self.hide_popup()
        else:
            self.show_popup()
