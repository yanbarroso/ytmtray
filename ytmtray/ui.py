"""Popup GTK4/libadwaita do ytmtray (360x520, ancorado no topo-direita)."""

from __future__ import annotations

import glob
import os

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from .backend import CONFIG_DIR, Backend, Track

POPUP_W, POPUP_H = 360, 520

CSS = """
.popup-card {
  background: @theme_bg_color;
  border-radius: 16px;
  border: 1px solid alpha(@borders, 0.55);
  box-shadow: 0 8px 28px rgba(0,0,0,0.35);
}
.cover { border-radius: 8px; background: alpha(@theme_fg_color, 0.08); }
.now-title { font-weight: 700; }
.dim { opacity: 0.62; }
.dim-label { opacity: 0.62; }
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
        self._layer = None

        self._layer = None
        self._setup_layer()
        self.set_decorated(False)
        self.set_title("YouTube Music")
        self.set_default_size(POPUP_W, POPUP_H)
        self.set_resizable(False)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("popup-card")
        for side, value in (("top", 8), ("bottom", 8), ("start", 8), ("end", 8)):
            getattr(card, f"set_margin_{side}")(value)
        self.set_child(card)

        card.append(self._build_now_playing())
        card.append(Gtk.Separator())

        switcher = Gtk.StackSwitcher()
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        switcher.set_stack(self.stack)
        switcher.set_halign(Gtk.Align.CENTER)
        card.append(switcher)
        card.append(self.stack)

        self.stack.add_titled(self._build_search(), "search", "Buscar")
        self.stack.add_titled(self._build_queue(), "queue", "Fila")
        self.stack.add_titled(self._build_playlists(), "library", "Playlists")

        self._load_css()
        self._setup_keys()

        backend.connect("queue-changed", lambda *_: self._refresh_queue())
        backend.connect("error", lambda _b, msg: self._show_error(msg))
        self._refresh_queue()
        # valida o login antes de pedir playlists (falha cedo e explica)
        backend.check_auth(self._show_auth)

        GLib.timeout_add(500, self._tick)

    # ---------- construção ----------

    def _build_now_playing(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        top = Gtk.Box(spacing=10)
        self.cover = Gtk.Picture()
        self.cover.set_size_request(64, 64)
        self.cover.set_content_fit(Gtk.ContentFit.COVER)
        self.cover.add_css_class("cover")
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
            times.append(lab)
        box.append(times)

        controls = Gtk.Box(spacing=6)
        controls.set_halign(Gtk.Align.CENTER)
        prev = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        prev.connect("clicked", lambda *_: self.backend.previous())
        self.play_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.play_btn.connect("clicked", lambda *_: self.backend.toggle())
        nxt = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        nxt.connect("clicked", lambda *_: self.backend.next())
        for btn in (prev, self.play_btn, nxt):
            btn.add_css_class("circular")
            btn.set_size_request(38, 38)
            controls.append(btn)
        box.append(controls)

        vol = Gtk.Box(spacing=6)
        icon = Gtk.Image.new_from_icon_name("audio-volume-medium-symbolic")
        icon.add_css_class("dim")
        vol.append(icon)
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume.set_draw_value(False)
        self.volume.set_hexpand(True)
        self.volume.set_value(self.backend.volume)
        # change-value só dispara em ação do usuário (set_value programático não)
        self.volume.connect("change-value", self._on_volume)
        vol.append(self.volume)
        box.append(vol)
        return box

    def _build_search(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_hexpand(True)
        self.search_entry.set_placeholder_text("Música, artista, álbum ou playlist…")
        self.search_entry.connect("activate", self._on_search)
        box.append(self.search_entry)

        self.search_list = self._listbox()
        box.append(self._scrolled(self.search_list))
        return box

    def _build_queue(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.queue_list = self._listbox()
        box.append(self._scrolled(self.queue_list))
        return box

    def _build_playlists(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.auth_lbl = Gtk.Label(label="Verificando login…")
        self.auth_lbl.set_xalign(0)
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

    def _on_search(self, entry):
        query = entry.get_text().strip()
        if not query:
            return
        self._clear(self.search_list)
        row = Gtk.ListBoxRow()
        spinner = Gtk.Spinner()
        spinner.start()
        row.set_child(spinner)
        self.search_list.append(row)
        self.backend.search_all(query, self._show_results)

    def _heading(self, listbox, text):
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        row.set_selectable(False)
        lab = Gtk.Label(label=text.upper())
        lab.set_xalign(0)
        lab.add_css_class("dim-label")
        lab.add_css_class("caption")
        for side, value in (("top", 8), ("bottom", 2), ("start", 8), ("end", 8)):
            getattr(lab, f"set_margin_{side}")(value)
        row.set_child(lab)
        listbox.append(row)

    def _show_results(self, result):
        songs, artists, albums, playlists = result
        self._clear(self.search_list)
        self.backend.prefetch(songs[:2])  # 1o clique toca quase na hora
        if songs:
            self._heading(self.search_list, "Músicas")
            for track in songs:
                self.search_list.append(self._song_row(track))
        if artists:
            self._heading(self.search_list, "Artistas")
            for title, cid in artists:
                self.search_list.append(
                    self._simple_row(
                        title,
                        lambda c=cid: self._play_artist(c),
                        shuffle_cb=lambda c=cid: self._play_artist(c, True),
                    )
                )
        if albums:
            self._heading(self.search_list, "Álbuns")
            for title, bid, who in albums:
                text = f"{title} · {who}" if who else title
                self.search_list.append(
                    self._simple_row(
                        text,
                        lambda b=bid: self._play_album(b),
                        shuffle_cb=lambda b=bid: self._play_album(b, True),
                    )
                )
        if playlists:
            self._heading(self.search_list, "Playlists")
            for title, pid, who in playlists:
                text = f"{title} · {who}" if who else title
                self.search_list.append(
                    self._simple_row(
                        text,
                        lambda p=pid: self._open_playlist(p),
                        shuffle_cb=lambda p=pid: self._open_playlist(p, True),
                    )
                )
        if not (songs or artists or albums or playlists):
            self._empty(self.search_list, "Nada encontrado")

    def _song_row(self, track):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=6)
        for side, value in (("top", 6), ("bottom", 6), ("start", 8), ("end", 6)):
            getattr(box, f"set_margin_{side}")(value)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        texts.set_hexpand(True)
        title = Gtk.Label(label=track.title)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_xalign(0)
        title.add_css_class("now-title")
        sub = Gtk.Label(label=track.artist or track.album)
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        sub.set_xalign(0)
        sub.add_css_class("dim")
        sub.add_css_class("caption")
        texts.append(title)
        texts.append(sub)
        box.append(texts)

        play = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        play.add_css_class("flat")
        play.set_tooltip_text("Tocar e rádio do YouTube Music")
        play.connect("clicked", lambda *_, t=track: self.backend.play_radio(t))
        box.append(play)

        add = Gtk.Button.new_from_icon_name("list-add-symbolic")
        add.add_css_class("flat")
        add.set_tooltip_text("Adicionar à fila")
        add.connect("clicked", lambda *_, t=track: self.backend.enqueue(t))
        box.append(add)

        row.set_child(box)
        _click(row, lambda t=track: self.backend.play_radio(t))
        return row

    def _play_artist(self, channel_id, shuffle=False):
        self.backend.artist_tracks(
            channel_id, lambda tracks: self._play_loaded(tracks, shuffle)
        )

    def _play_album(self, browse_id, shuffle=False):
        self.backend.album_tracks(
            browse_id, lambda tracks: self._play_loaded(tracks, shuffle)
        )

    def _open_playlist(self, pid, shuffle=False):
        self.backend.playlist_tracks(
            pid, lambda tracks: self._play_loaded(tracks, shuffle)
        )

    def _play_loaded(self, tracks, shuffle=False):
        if not tracks:
            self._show_error("Nada para tocar")
            return
        self.backend.play_tracks(tracks, shuffle)
        self.stack.set_visible_child_name("queue")

    # ---------- fila ----------

    def _refresh_queue(self):
        if not hasattr(self, "queue_list"):
            return
        self._clear(self.queue_list)
        if not self.backend.queue:
            self._empty(self.queue_list, "Fila vazia")
            return
        current = self.backend.current_index
        for i, track in enumerate(self.backend.queue):
            row = Gtk.ListBoxRow()
            box = Gtk.Box(spacing=4)
            for side, value in (("top", 4), ("bottom", 4), ("start", 8), ("end", 4)):
                getattr(box, f"set_margin_{side}")(value)
            num = Gtk.Label(label=str(i + 1))
            num.set_width_chars(2)
            num.add_css_class("dim")
            box.append(num)
            title = Gtk.Label(label=track.title)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_xalign(0)
            title.set_hexpand(True)
            if i == current:
                title.add_css_class("now-title")
            box.append(title)
            for icon, tip, cb in (
                ("go-up-symbolic", "Subir", lambda *_, i=i: self.backend.move(i, i - 1)),
                ("go-down-symbolic", "Descer", lambda *_, i=i: self.backend.move(i, i + 1)),
                ("user-trash-symbolic", "Remover", lambda *_, i=i: self.backend.remove(i)),
            ):
                btn = Gtk.Button.new_from_icon_name(icon)
                btn.add_css_class("flat")
                btn.set_tooltip_text(tip)
                btn.connect("clicked", cb)
                box.append(btn)
            row.set_child(box)
            _click(row, lambda i=i: self.backend.set_queue(self.backend.queue, i))
            self.queue_list.append(row)

    # ---------- playlists ----------

    def _show_auth(self, result):
        ok, msg = result
        self.backend.auth = ok
        if ok:
            self.auth_lbl.set_text("Login do YouTube Music: OK")
            self._refresh_playlists()
            return
        self.auth_lbl.set_text(f"Login do YouTube Music: {msg}")
        app = self.get_application()
        if app:
            note = Gio.Notification.new("Login do YouTube Music")
            note.set_body("Sem acesso à biblioteca/playlists. Refaça o login (README → Login).")
            app.send_notification("ytmtray-auth", note)
        self._clear(self.playlist_list)
        self._empty(
            self.playlist_list,
            "Gere ~/.config/ytmtray/browser.json e reinicie o app "
            "(veja README → Login).",
        )

    def _refresh_playlists(self):
        if not hasattr(self, "playlist_list"):
            return
        if not self.backend.auth:
            return

        def show(items):
            self._clear(self.playlist_list)
            if not items:
                self._empty(self.playlist_list, "Nenhuma playlist na biblioteca")
                return
            for title, pid, count in items:
                label = f"{title}  ·  {count}" if count else title
                self.playlist_list.append(
                    self._simple_row(
                        label,
                        lambda p=pid: self._open_playlist(p),
                        shuffle_cb=lambda p=pid: self._open_playlist(p, True),
                    )
                )

        self.backend.library_playlists(show)

    # ---------- estado ----------

    def _tick(self):
        b = self.backend
        track = b.current
        if track:
            self.title_lbl.set_text(track.title)
            self.artist_lbl.set_text(track.artist or track.album)
            if self._cover_for != track.video_id and track.thumbnail:
                self._cover_for = track.video_id
                self.backend.fetch_bytes(
                    track.thumbnail,
                    lambda data, vid=track.video_id: self._set_cover(data, vid),
                )
        if b.duration > 0 and not self._seeking:
            self.progress.set_sensitive(True)
            self.progress.set_range(0, b.duration)
            self.progress.set_value(b.time_pos)
            self.dur_lbl.set_text(_fmt(b.duration))
        self.time_lbl.set_text(_fmt(b.time_pos))
        icon = "media-playback-pause-symbolic" if b.playing else "media-playback-start-symbolic"
        if self.play_btn.get_icon_name() != icon:
            self.play_btn.set_icon_name(icon)
        # volume é um só (stream do PipeWire): reflete scroll e Configurações > Som
        if int(self.volume.get_value()) != b.volume:
            self.volume.set_value(b.volume)
        return True

    def _on_volume(self, _scale, _scroll, value):
        self.backend.volume = int(value)
        return False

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
            self.backend.seek(value)
            self.time_lbl.set_text(_fmt(value))
        return False

    def _show_error(self, msg):
        self.artist_lbl.set_text(msg[:100])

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
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    def _on_key(self, _c, keyval, _code, _state):
        from gi.repository import Gdk as _Gdk

        if keyval == _Gdk.KEY_Escape:
            self.hide_popup()
            return True
        if keyval == _Gdk.KEY_space and self.search_entry.has_focus():
            return False
        return False

    def show_popup(self):
        self.present()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.ON_DEMAND)
        self.search_entry.grab_focus()

    def hide_popup(self):
        self.hide()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.NONE)

    def toggle(self):
        if self.get_visible():
            self.hide_popup()
        else:
            self.show_popup()
