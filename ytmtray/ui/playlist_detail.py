"""Detalhe de playlist: lista paginada com filtro local e ordem.

Usado em dois lugares: na subpágina de detalhe da aba Playlists e no detalhe
de playlist vindo da Busca. O estado (faixas, filtro, ordem) é por instância.
"""

from __future__ import annotations

from gi.repository import Gio, GObject, Gtk

from .common import _norm, _plural
from .widgets import DetailHeader, TrackRow, make_scrolled, refresh_playing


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
        # busca + filtros na mesma linha
        # busca dentro da playlist: filtra o que já está carregado, sem ir na API
        self.track_filter = Gtk.SearchEntry()
        self.track_filter.set_placeholder_text("Buscar na playlist…")
        self.track_filter.set_hexpand(True)
        self.track_filter.connect("search-changed", lambda *_: self._filter_changed())
        # sort da playlist: reordena a lista e o Tocar/Embaralhar segue essa ordem
        self.sort = Gtk.DropDown.new_from_strings([label for _, label in _PL_SORTS])
        self.sort.set_selected(0)
        self.sort.set_halign(Gtk.Align.END)
        self.sort.set_tooltip_text("Ordenar faixas")
        self.sort.connect("notify::selected", lambda *_: self._sort_changed())

        sort_row = Gtk.Box(spacing=6)
        sort_row.append(self.track_filter)
        # durante a busca o resto da playlist ainda pode estar chegando: o
        # spinner avisa que o resultado é parcial
        self.filter_spin = Gtk.Spinner()
        self.filter_spin.set_visible(False)
        self.filter_spin.set_valign(Gtk.Align.CENTER)
        sort_row.append(self.filter_spin)
        self.desc_btn = Gtk.ToggleButton()
        self.desc_btn.set_icon_name("view-sort-ascending-symbolic")
        self.desc_btn.add_css_class("flat")
        self.desc_btn.set_tooltip_text("Ordem crescente")
        self.desc_btn.connect("toggled", lambda *_: self._sort_changed())
        sort_row.append(self.sort)
        sort_row.append(self.desc_btn)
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
        self._fetch_page()

    def _setup(self, _factory, item):
        # linha criada uma vez; o bind só troca os textos (ListView recicla)
        item.set_child(TrackRow(
            menu_builder=self._menu_builder, clickable=False))

    def _bind(self, _factory, item):
        data = item.get_item()
        current = self._backend.current
        playing = bool(current and data.track.video_id == current.video_id)
        item.get_child().set_track(
            data.track,
            playing=playing,
            actions=[(
                "list-add-symbolic",
                "Adicionar à fila",
                lambda t=data.track: self._backend.enqueue(t),
            )],
        )

    def _on_activate(self, _list, position):
        """Clique ou Enter: toca a partir da linha, na ordem exibida."""
        self._backend.set_queue(self._view, position)

    def refresh_playing(self):
        current = self._backend.current
        refresh_playing(self.list_view, current.video_id if current else None)

    def _sort_changed(self):
        self._sort = _PL_SORTS[self.sort.get_selected()][0]
        self._desc = self.desc_btn.get_active()
        self.desc_btn.set_icon_name(
            "view-sort-descending-symbolic" if self._desc
            else "view-sort-ascending-symbolic")
        self.desc_btn.set_tooltip_text(
            "Ordem decrescente" if self._desc else "Ordem crescente")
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
            self.header.set_subtitle(_plural(n, "música"))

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
        if not self._has_more or self._page_loading:
            return
        if adj.get_value() >= adj.get_upper() - adj.get_page_size() - 120:
            self._fetch_page()
