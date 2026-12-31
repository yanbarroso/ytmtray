"""Busca, chips, detalhe de artista/álbum/playlist e menu ⋯."""

from __future__ import annotations

import os

from gi.repository import GLib, Gtk, Pango

from ..storage import DiskCoverCache
from .common import _a11y_label, _plural
from .playlist_detail import PlaylistDetail
from .widgets import (
    CollectionRow,
    DetailHeader,
    TrackRow,
    clear_listbox,
    fetch_song_cover,
    load_song_cover,
    make_listbox,
    make_scrolled,
    refresh_playing,
    show_empty,
    show_loading,
    wrap_row,
)


class SearchTab(Gtk.Box):
    """Aba Buscar: busca com chips, resultados e detalhe artista/álbum/playlist.

    Recebe o backend e callbacks explícitos; todo o estado da busca
    mora aqui. O detalhe de playlist é um PlaylistDetail próprio; artista e
    álbum usam o detalhe simples com TrackRows (ver R9).
    """

    def __init__(self, backend, *, on_play, on_error, on_message,
                 on_open_tab, library):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.backend = backend
        self._on_play = on_play
        self._on_error = on_error
        self._on_message = on_message
        self._on_open_tab = on_open_tab
        self._library = library
        self._search_timer = 0
        self._search_token = 0
        self._detail_token = 0
        self._results = None
        self._shown = 20
        self._filter = "songs"
        self._query = ""
        self._detail_tracks = []
        self._search_covers = DiskCoverCache(
            os.path.join(GLib.get_user_cache_dir(), "ytmtray", "search-covers"),
            "sr-*.img",
            64,
        )
        self.search_stack = Gtk.Stack()
        self.search_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_hexpand(True)
        _a11y_label(self.search_entry, "Buscar no YouTube Music")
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

        self.search_list = make_listbox()
        _a11y_label(self.search_list, "Resultados")
        self.search_scroll = make_scrolled(self.search_list)
        adj = self.search_scroll.get_vadjustment()
        adj.connect("value-changed", self._on_search_scroll)
        box.append(self.search_scroll)
        self.search_stack.add_named(box, "results")

        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.detail_header = DetailHeader(
            on_back=lambda: self.search_stack.set_visible_child_name("results"),
            on_play=lambda: self._play_detail(False),
            on_shuffle=lambda: self._play_detail(True),
        )
        detail.append(self.detail_header)
        self.detail_list = make_listbox()
        _a11y_label(self.detail_list, "Faixas")
        detail.append(make_scrolled(self.detail_list))
        self.search_detail_pages = Gtk.Stack()
        self.search_detail_pages.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.search_detail_pages.add_named(detail, "tracks")
        self.search_detail = PlaylistDetail(
            self.backend,
            on_back=self._search_detail_back,
            on_play=on_play,
            menu_builder=self.track_menu_body,
            is_active=lambda: (
                self.search_stack.get_visible_child_name() == "detail"
                and self.search_detail_pages.get_visible_child_name() == "playlist"
            ),
        )
        self.search_detail_pages.add_named(self.search_detail, "playlist")
        self.search_stack.add_named(self.search_detail_pages, "detail")
        self.append(self.search_stack)
        self._render_results()

    def refresh_playing(self):
        """A faixa atual mudou: remarca resultados e detalhes já montados."""
        current = self.backend.current
        vid = current.video_id if current else None
        refresh_playing(self.search_list, vid)
        refresh_playing(self.detail_list, vid)
        self.search_detail.refresh_playing()

    def focus_entry(self):
        """Foca a busca (chamado ao abrir a aba com Ctrl+F)."""
        self.search_entry.grab_focus()
        n = len(self.search_entry.get_text())
        self.search_entry.select_region(n, n)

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
            if self._search_timer:
                GLib.source_remove(self._search_timer)
                self._search_timer = 0
            self._search_token += 1
            self._run_search(self._query)

    def _on_search_changed(self, entry):
        """Debounce de 400 ms: busca sem precisar de Enter."""
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        self._search_token += 1
        query = entry.get_text().strip()
        self._query = query
        if not query:
            self._results = None
            self._render_results()
            return
        self._search_timer = GLib.timeout_add(400, lambda: self._run_search(query))

    def _run_search(self, query):
        self._search_timer = 0
        self._shown = 20
        show_loading(self.search_list)
        token = self._search_token
        self.backend.search_filter(
            query, self._filter, lambda res, t=token: self._set_results(res, t)
        )
        return GLib.SOURCE_REMOVE

    def _set_results(self, result, token=None):
        if token is not None and token != self._search_token:
            return
        self._results = result or []
        self._render_results()

    def _on_search_scroll(self, adj):
        if not self._results:
            return
        if adj.get_value() >= adj.get_upper() - adj.get_page_size() - 80:
            if self._shown < len(self._results):
                self._shown += 20
                self._render_results()

    def _render_results(self):
        clear_listbox(self.search_list)
        res = self._results or []
        if not res:
            if self._query:
                show_empty(
                    self.search_list, f'Nada encontrado para "{self._query}"',
                    "Tente outro termo ou troque o filtro acima",
                    icon="system-search-symbolic")
            else:
                show_empty(
                    self.search_list, "O que você quer ouvir?",
                    "Digite para buscar no YouTube Music",
                    icon="system-search-symbolic")
            return
        kind = self._filter
        current = self.backend.current
        if kind == "songs":
            self.backend.prefetch(res[:2])
            for track in res[: self._shown]:
                playing = bool(current and track.video_id == current.video_id)
                self.search_list.append(wrap_row(
                    self.song_widget(track, playing, cover=True)))
        elif kind == "artists":
            for title, cid, cover in res[: self._shown]:
                self.search_list.append(wrap_row(self._collection_row(
                    title,
                    cid,
                    cover,
                    icon_name="avatar-default-symbolic",
                    on_click=lambda t=title, c=cid: self.open_detail("artist", c, t),
                )))
        elif kind == "albums":
            for title, bid, who, cover in res[: self._shown]:
                self.search_list.append(wrap_row(self._collection_row(
                    title,
                    bid,
                    cover,
                    subtitle=who,
                    icon_name="media-optical-cd-audio-symbolic",
                    on_click=lambda t=title, b=bid: self.open_detail("album", b, t),
                )))
        else:
            for title, pid, who, cover in res[: self._shown]:
                self.search_list.append(wrap_row(self._collection_row(
                    title,
                    pid,
                    cover,
                    subtitle=who,
                    icon_name="playlist-symbolic",
                    on_click=lambda t=title, p=pid: self.open_detail("playlist", p, t),
                )))

    def _collection_row(self, title, browse_id, cover_url, **kwargs):
        """CollectionRow com capa: disco antes da rede (ver R7)."""
        import re

        row = CollectionRow(title, arrow=True, **kwargs)
        if not cover_url:
            return row
        key = f"sr-{re.sub(r'[^A-Za-z0-9_-]', '_', browse_id)}.img"
        data = self._search_covers.load(key)
        if data:
            row.cover.set_bytes(data, keep_raw=False)
            return row
        def ready(data, k=key, w=row.cover):
            self._search_cover_ready(w, k, data)

        self.backend.fetch_bytes(cover_url, ready)
        return row

    def _search_cover_ready(self, cover, key, data):
        if data and cover.set_bytes(data, keep_raw=False):
            self._search_covers.store(key, data)

    def open_detail(self, kind, browse_id, title):
        self._on_open_tab("search")
        self._detail_token += 1
        token = self._detail_token
        self.search_stack.set_visible_child_name("detail")
        if kind == "playlist":
            self.search_detail_pages.set_visible_child_name("playlist")
            self.search_detail.open({"id": browse_id, "title": title})
            return
        self.backend.pin_playlist(None)
        self.search_detail_pages.set_visible_child_name("tracks")
        self.detail_header.set_title(title)
        self.detail_header.set_subtitle("")
        self.detail_header.focus_back()
        self._detail_tracks = []
        show_loading(self.detail_list)

        def cb(res):
            self._show_detail(res, token)

        if kind == "artist":
            self.backend.artist_tracks(browse_id, cb)
        else:
            self.backend.album_tracks(browse_id, cb)

    def _search_detail_back(self):
        self.backend.pin_playlist(None)
        self.search_stack.set_visible_child_name("results")

    def _show_detail(self, tracks, token=None):
        if token is not None and token != self._detail_token:
            return
        tracks = tracks or []
        self._detail_tracks = tracks
        clear_listbox(self.detail_list)
        if not tracks:
            self.detail_header.set_subtitle("")
            show_empty(self.detail_list, "Nada encontrado")
            return
        self.detail_header.set_subtitle(_plural(len(tracks), "faixa"))
        current = self.backend.current
        for i, track in enumerate(tracks):
            playing = bool(current and track.video_id == current.video_id)
            self.detail_list.append(wrap_row(
                self.song_widget(
                    track,
                    playing,
                    on_play=lambda i=i: self.backend.set_queue(self._detail_tracks, i),
                    cover=True,
                )
            ))

    def _play_detail(self, shuffle):
        if self._detail_tracks:
            self.backend.play_tracks(self._detail_tracks, shuffle)
            self._on_open_tab("queue")

    # ---------- menu do item ----------

    def _menu_button(self, label, cb):
        btn = Gtk.Button(label=label)
        btn.add_css_class("flat")
        child = btn.get_child()
        if isinstance(child, Gtk.Label):
            child.set_xalign(0)
            child.set_ellipsize(Pango.EllipsizeMode.END)
            child.set_max_width_chars(28)
        btn.connect("clicked", lambda *_: cb())
        return btn

    def _track_menu(self, track, queue_items=None):
        """Menu ⋯ construído só no primeiro clique: 100 linhas = 100 popovers vazios.

        ``queue_items`` devolve as ações da linha na fila; elas dependem da
        posição, então esse menu é refeito a cada abertura.
        """
        pop = Gtk.Popover()

        def build(_pop):
            if queue_items is not None:
                _pop.set_child(self.track_menu_body(track, _pop, queue_items()))
            elif _pop.get_child() is None:
                _pop.set_child(self.track_menu_body(track, _pop))

        pop.connect("show", build)
        btn = Gtk.MenuButton()
        btn.set_icon_name("view-more-symbolic")
        btn.add_css_class("flat")
        btn.set_tooltip_text("Mais opções")
        btn.set_popover(pop)
        return btn

    def track_menu_body(self, track, pop, queue_items=None):
        """Menu da faixa: fila, playlist e navegação, separados por linhas."""
        pages = Gtk.Stack()
        pages.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        pages.set_vhomogeneous(False)
        # reabrir o menu começa sempre na primeira página
        pages.connect("unmap", lambda s: s.set_visible_child_name("main"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        pages.add_named(box, "main")

        if queue_items is None:
            queue_items = [
                ("Tocar a seguir", lambda: self.backend.insert_next(track)),
                ("Adicionar à fila", lambda: self.backend.enqueue(track)),
            ]
        for label, action in queue_items:
            # fecha antes: a ação pode refazer a lista e destruir esta linha
            box.append(self._menu_button(
                label, lambda fn=action: (pop.popdown(), fn())))

        box.append(Gtk.Separator())
        box.append(self._playlist_item(track, pop, pages))

        links = []
        if track.artist_id:
            links.append(("Ir para o artista", "artist", track.artist_id, track.artist))
        if track.album_id:
            links.append(("Ir para o álbum", "album", track.album_id, track.album))
        if links:
            box.append(Gtk.Separator())
        for label, kind, browse_id, title in links:
            box.append(self._menu_button(
                label,
                lambda k=kind, b=browse_id, t=title: (
                    pop.popdown(), self.open_detail(k, b, t))))
        return pages

    def _playlist_item(self, track, pop, pages):
        library = self._library()
        if library.playlists and self.backend.auth:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            # mesmo recuo dos itens só com texto
            btn.add_css_class("text-button")
            line = Gtk.Box(spacing=8)
            label = Gtk.Label(label="Adicionar à playlist")
            label.set_xalign(0)
            label.set_hexpand(True)
            line.append(label)
            line.append(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            btn.set_child(line)
            btn.connect("clicked", lambda *_: self._open_playlists_page(track, pop, pages))
            return btn
        if self.backend.auth:
            if not library.playlists_loading:
                library.ensure_loaded()
            text = "Adicionar à playlist (carregando…)"
            aviso = "Playlists carregando…"
        else:
            text = "Adicionar à playlist (sem login)"
            aviso = "Sem login: reautentique na aba Playlists"
        return self._menu_button(
            text, lambda: (pop.popdown(), self._on_message(aviso)))

    def _open_playlists_page(self, track, pop, pages):
        """Lista de playlists no mesmo menu, com altura limitada e rolagem."""
        old = pages.get_child_by_name("playlists")
        if old is not None:
            pages.remove(old)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        top = Gtk.Box(spacing=4)
        back = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back.add_css_class("flat")
        back.set_tooltip_text("Voltar")
        back.connect("clicked", lambda *_: pages.set_visible_child_name("main"))
        top.append(back)
        title = Gtk.Label(label="Adicionar à playlist")
        title.add_css_class("menu-title")
        top.append(title)
        page.append(top)

        items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for name, pid, _count in self._library().playlists:
            if pid == "LM":
                continue  # curtidas: é o botão do coração, não aceita adicionar
            items.append(self._menu_button(
                name, lambda p=pid: (pop.popdown(), self._add_to_playlist(p, track))))
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_propagate_natural_width(True)
        scroll.set_max_content_height(220)
        scroll.set_child(items)
        page.append(scroll)
        pages.add_named(page, "playlists")
        pages.set_visible_child_name("playlists")

    def _add_to_playlist(self, pid, track):
        def done(ok):
            if ok:
                self._on_message("Adicionada à playlist")
            else:
                self._on_error("Não consegui adicionar à playlist (login?)")

        self.backend.add_to_playlist(pid, track.video_id, done)

    def song_widget(self, track, playing=False, on_play=None,
                    cover=False, hover_action=None, queue_items=None):
        """Constrói o componente único TrackRow com ação padrão e menu ⋯.

        ``cover`` liga a capa (40px com cache em disco) nas linhas de música da
        busca, do detalhe e da fila. ``hover_action`` troca o "Adicionar à
        fila" do hover; ele e ``queue_items`` são da fila (ver QueueTab).
        """
        row = TrackRow(
            track,
            playing=playing,
            on_play=on_play or (lambda t=track: self.backend.play_radio(t)),
            hover_action=hover_action or (
                "list-add-symbolic", "Adicionar à fila", self.backend.enqueue),
            menu_widget=self._track_menu(track, queue_items),
            cover_size=40 if cover else 0,
        )
        if cover and not load_song_cover(row):
            fetch_song_cover(self.backend, row)
        return row
