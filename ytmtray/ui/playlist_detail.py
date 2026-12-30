"""Detalhe de playlist: lista paginada com filtro local e ordem.

Usado em dois lugares: na subpágina de detalhe da aba Playlists e no detalhe
de playlist vindo da Busca. O estado (faixas, filtro, ordem) é por instância.
"""

from __future__ import annotations

from gi.repository import Gio, GLib, GObject, Gtk

from .common import _a11y_label, _norm, _plural
from .widgets import (
    DetailHeader,
    TrackRow,
    fetch_song_cover,
    load_song_cover,
    make_scrolled,
    refresh_playing,
)


class _PlItem(GObject.Object):
    """Item do Gtk.ListView: embrulha a faixa porque o GTK exige GObject."""

    __gtype_name__ = "YtmtrayPlItem"

    def __init__(self, track, index):
        super().__init__()
        self.track = track
        self.index = index


# ordem de exibição das faixas dentro da playlist (valor, rótulo)
_PL_SORTS = (
    ("default", "Padrão"),
    ("title", "Título"),
    ("artist", "Artista"),
    ("album", "Álbum"),
    ("duration", "Duração"),
)


def _pl_sorted(tracks, order, desc=False):
    """Cópia das faixas na ordem pedida; empate cai no título."""
    tracks = list(tracks)
    if order == "title":
        tracks.sort(key=lambda t: _norm(t.title))
    elif order == "artist":
        tracks.sort(key=lambda t: (_norm(t.artist or ""), _norm(t.title)))
    elif order == "album":
        tracks.sort(key=lambda t: (_norm(t.album or ""), _norm(t.title)))
    elif order == "duration":
        tracks.sort(key=lambda t: (t.duration or 0, _norm(t.title)))
    if desc:
        tracks.reverse()
    return tracks


def _pl_filter(tracks, query):
    """Faixas cujo título, artista ou álbum casam com o texto (sem acento/caixa)."""
    q = _norm(query)
    if not q:
        return list(tracks)
    return [
        t for t in tracks
        if q in _norm(t.title)
        or q in _norm(t.artist or "")
        or q in _norm(t.album or "")
    ]


class PlaylistDetail(Gtk.Box):
    """Subpágina de uma playlist aberta: cabeçalho, filtro + ordem e lista.

    `on_play(tracks, shuffle)` toca a lista exibida; `menu_builder(track, pop)`
    constrói o menu ⋯ da linha; `is_active()` diz se o detalhe está visível
    (só aí o carregamento continua sozinho).
    """

    def __init__(self, backend, *, on_back, on_play, menu_builder, is_active=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._backend = backend
        self._on_back = on_back
        self._on_play = on_play
        self._menu_builder = menu_builder
        self._is_active = is_active or (lambda: True)

        # Tocar/Embaralhar seguem a lista exibida (filtro + ordem)
        self.header = DetailHeader(
            on_back=lambda: self._on_back(),
            on_play=lambda: self._on_play(self._view, False),
            on_shuffle=lambda: self._on_play(self._view, True),
        )
        self.append(self.header)
        # filtro de faixas: restringe o que já está carregado, sem ir na API
        self.track_filter = Gtk.SearchEntry()
        self.track_filter.set_placeholder_text("Filtrar faixas…")
        self.track_filter.set_hexpand(True)
        _a11y_label(self.track_filter, "Filtrar faixas")
        self.track_filter.connect("search-changed", lambda *_: self._filter_changed())
        sort_row = Gtk.Box(spacing=6)
        sort_row.append(self.track_filter)
        # durante a busca o resto da playlist ainda pode estar chegando: o
        # spinner avisa que o resultado é parcial
        self.filter_spin = Gtk.Spinner()
        self.filter_spin.set_visible(False)
        self.filter_spin.set_valign(Gtk.Align.CENTER)
        sort_row.append(self.filter_spin)
        # a ordem vale para a lista e para o Tocar/Embaralhar
        self.sort_btn = Gtk.MenuButton()
        self.sort_btn.set_icon_name("view-sort-descending-symbolic")
        self.sort_btn.add_css_class("flat")
        self.sort_btn.add_css_class("toggle-accent")
        self.sort_btn.set_tooltip_text("Ordem: Padrão")
        self.sort_btn.set_popover(self._sort_popover())
        sort_row.append(self.sort_btn)
        self.append(sort_row)
        # ListView recicla as linhas: 1.000 faixas não viram 1.000 widgets
        self.store = Gio.ListStore(item_type=_PlItem)
        detail_list = Gtk.ListView(model=Gtk.NoSelection(model=self.store))
        detail_list.add_css_class("track-list")
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        detail_list.set_factory(factory)
        detail_list.set_single_click_activate(True)
        detail_list.connect("activate", self._on_activate)
        self.list_view = detail_list
        _a11y_label(detail_list, "Faixas")
        scroll = make_scrolled(detail_list)
        scroll.get_vadjustment().connect("value-changed", self._on_scroll)
        self.scroll = scroll
        self.append(scroll)

        self._detail = None
        self._tracks = []
        self._view = []
        self._sort = "default"
        self._desc = False
        self._query = ""
        self._total = 0
        self._has_more = False
        self._page_loading = False
        self._req = 0
        self._cover_timer = 0

    def _sort_popover(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.sort_checks = {}
        group = None
        for key, label in _PL_SORTS:
            check = Gtk.CheckButton(label=label)
            if group is None:
                group = check
                check.set_active(True)
            else:
                check.set_group(group)
            # trocar o critério emite dois sinais: só o que ligou interessa
            check.connect("toggled", lambda c: c.get_active() and self._sort_changed())
            self.sort_checks[key] = check
            box.append(check)
        box.append(Gtk.Separator())
        self.invert_check = Gtk.CheckButton(label="Inverter")
        self.invert_check.connect("toggled", lambda *_: self._sort_changed())
        box.append(self.invert_check)
        pop = Gtk.Popover()
        pop.set_child(box)
        return pop

    @property
    def view(self):
        """Lista exibida (filtro + ordem): o que Tocar/Embaralhar usam."""
        return self._view

    def view_if_open(self, pid):
        """A lista exibida, se o detalhe aberto for o do `pid` (senão `None`)."""
        if self._detail and self._detail.get("id") == pid and self._view:
            return self._view
        return None

    def open(self, item):
        # abrir manda mais que pré-carregar as outras: para o prefetch
        self._backend.abort_prefetch()
        self._backend.pin_playlist(item.get("id", ""))
        self._detail = item
        self._tracks = []
        self._view = []
        self._total = 0
        self._has_more = False
        self._page_loading = False
        self._req += 1
        self.header.set_title(item.get("title", "?"))
        self.header.set_subtitle("")
        self.store.remove_all()
        self.header.focus_back()
        self._fetch_page()

    def _setup(self, _factory, item):
        # linha criada uma vez; o bind só troca os textos (ListView recicla)
        row = TrackRow(
            menu_builder=self._menu_builder,
            clickable=False,
            cover_size=40,
            hover_action=(
                "list-add-symbolic", "Adicionar à fila", self._backend.enqueue),
        )
        item.set_child(row)

    def _bind(self, _factory, item):
        data = item.get_item()
        current = self._backend.current
        playing = bool(current and data.track.video_id == current.video_id)
        row = item.get_child()
        row.set_track(data.track, playing=playing)
        item.set_accessible_label(row.a11y_text())
        self._schedule_covers()

    def _schedule_covers(self):
        """Espera a lista parar: rolar rápido não baixa a playlist inteira."""
        if self._cover_timer:
            GLib.source_remove(self._cover_timer)
        self._cover_timer = GLib.timeout_add(80, self._load_covers)

    def _load_covers(self):
        """Capas só do que está na tela (a ListView monta ~200 linhas além dela)."""
        self._cover_timer = 0
        height = self.scroll.get_height()
        cell = self.list_view.get_first_child()
        while cell is not None:
            row, cell = cell.get_first_child(), cell.get_next_sibling()
            # fora da tela a linha não é mapeada e a posição dela não vale nada
            if row is None or not row.get_mapped() or row.cover_track is row._track:
                continue
            ok, rect = row.compute_bounds(self.scroll)
            if not ok or rect.origin.y + rect.size.height < 0 or rect.origin.y > height:
                continue
            row.cover_track = row._track
            if not load_song_cover(row):
                fetch_song_cover(self._backend, row)
        return False

    def _on_activate(self, _list, position):
        """Clique ou Enter: toca a partir da linha, na ordem exibida."""
        self._backend.set_queue(self._view, position)

    def refresh_playing(self):
        current = self._backend.current
        refresh_playing(self.list_view, current.video_id if current else None)

    def _sort_changed(self):
        self._sort = next(k for k, c in self.sort_checks.items() if c.get_active())
        self._desc = self.invert_check.get_active()
        nome = dict(_PL_SORTS)[self._sort]
        self.sort_btn.set_tooltip_text(
            f"Ordem: {nome} (invertida)" if self._desc else f"Ordem: {nome}")
        if self._sort != "default" or self._desc:
            self.sort_btn.add_css_class("accent")
        else:
            self.sort_btn.remove_css_class("accent")
        self._rebuild()
        if self._has_more:
            self._fetch_page()

    def _filter_changed(self):
        self._query = self.track_filter.get_text()
        self._rebuild()
        # busca/ordem valem sobre a playlist inteira: pede o resto de uma vez
        if self._query and self._has_more:
            self._fetch_page()

    def _rebuild(self, desde=None):
        """Aplica filtro + ordem, mantendo a posição do scroll.

        ``desde``: índice a partir do qual chegaram faixas novas (paginação).
        ``splice`` emite um único sinal ``items-changed`` em vez de um por faixa.
        """
        if (desde is not None and not self._query
                and self._sort == "default" and not self._desc):
            self._view = list(self._tracks)
            start = self.store.get_n_items()
            novos = [
                _PlItem(self._view[i], i)
                for i in range(start, len(self._view))
            ]
            if novos:
                self.store.splice(start, 0, novos)
            self._update_subtitle()
            return
        tracks = _pl_sorted(
            _pl_filter(self._tracks, self._query), self._sort, self._desc)
        self._view = tracks
        # a lista é reconstruída do zero: guarda e devolve o scroll
        adj = self.scroll.get_vadjustment()
        pos = adj.get_value()
        items = [_PlItem(track, i) for i, track in enumerate(tracks)]
        self.store.splice(0, self.store.get_n_items(), items)
        adj.set_value(pos)
        self._update_subtitle()

    def _update_subtitle(self):
        n = len(self._tracks)
        carregando = self._page_loading or self._has_more
        # busca com o resto ainda chegando: avisa que o resultado é parcial
        self.filter_spin.set_visible(bool(carregando and self._query))
        if carregando and self._query:
            self.filter_spin.start()
        else:
            self.filter_spin.stop()
        if carregando:
            total = f" de {self._total}" if self._total else ""
            texto = "Buscando" if self._query else "Carregando"
            contagem = f" {n}{total}" if n or total else ""
            self.header.set_subtitle(f"{texto}…{contagem}")
        elif self._query:
            mostrados = len(self._view)
            self.header.set_subtitle(
                f"{mostrados} de {n}" if mostrados else "Nada encontrado")
        else:
            # o total da API pode contar faixa indisponível (fica n de n+1)
            self.header.set_subtitle(_plural(n, "faixa"))

    def _fetch_page(self):
        item = self._detail
        if not item or self._page_loading:
            return
        if self._tracks and not self._has_more:
            return
        self._page_loading = True
        self._update_subtitle()
        pid = item.get("id", "")
        req = self._req
        offset = len(self._tracks)
        # página de 100 esparrama o custo de montar a lista: cada página vira
        # um append pequeno, em vez de 1.000 itens de uma vez (travava a UI)
        limit = 100

        def done(result, pid=pid, req=req):
            # usuário abriu outra playlist enquanto a página voltava
            if req != self._req or not self._detail or self._detail.get("id") != pid:
                return
            self._page_loading = False
            result = result or {}
            tracks = result.get("tracks") or []
            self._total = int(result.get("total") or 0)
            self._has_more = bool(result.get("has_more"))
            if not self._tracks:
                self.store.remove_all()
                if not tracks:
                    self._has_more = False
                    self.filter_spin.set_visible(False)
                    self.filter_spin.stop()
                    self.header.set_subtitle("Nada encontrado")
                    return
            before = len(self._tracks)
            self._tracks.extend(tracks)
            if len(self._tracks) == before:
                self._has_more = False  # página vazia: evita laço
            self._rebuild(before)
            # continua carregando enquanto o usuário está no detalhe: sort e
            # busca ficam instantâneos sobre a lista inteira
            if self._has_more and self._is_active():
                self._fetch_page()

        self._backend.playlist_page(pid, offset, limit, done)

    def _on_scroll(self, adj):
        self._schedule_covers()
        if not self._has_more or self._page_loading:
            return
        if adj.get_value() >= adj.get_upper() - adj.get_page_size() - 120:
            self._fetch_page()
