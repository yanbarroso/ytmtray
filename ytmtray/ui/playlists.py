"""Aba Playlists: aviso de login, lista cache-first e detalhe paginado."""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import unicodedata

from gi.repository import Gio, GLib, GObject, Gtk

from .widgets import CollectionRow, DetailHeader, TrackRow, wrap_row


class _PlItem(GObject.Object):
    """Item do Gtk.ListView: embrulha a faixa porque o GTK exige GObject."""

    __gtype_name__ = "YtmtrayPlItem"

    def __init__(self, track, index):
        super().__init__()
        self.track = track
        self.index = index


def _norm(text):
    """case/accent-insensitive para o filtro em memória."""
    text = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def _pl_order(item):
    """liked no topo; o resto mantém a ordem da API (sort estável)."""
    return 0 if item.get("liked") else 1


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


class PlaylistsMixin:
    def _build_playlists(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        # banner só aparece quando o login falha (nada de linha fixa "OK")
        self.auth_banner = Gtk.Box(spacing=6)
        self.auth_lbl = Gtk.Label(label="")
        self.auth_lbl.set_xalign(0)
        self.auth_lbl.set_hexpand(True)
        self.auth_lbl.set_wrap(True)
        self.auth_lbl.add_css_class("caption")
        self.auth_banner.append(self.auth_lbl)
        self.auth_spinner = Gtk.Spinner()
        self.auth_spinner.set_visible(False)
        self.auth_banner.append(self.auth_spinner)
        self.auth_btn = Gtk.Button(label="Reautenticar")
        self.auth_btn.set_valign(Gtk.Align.CENTER)
        self.auth_btn.connect("clicked", lambda *_: self._reauth())
        self.auth_banner.append(self.auth_btn)
        self.auth_banner.set_visible(False)
        box.append(self.auth_banner)

        self.playlist_stack = Gtk.Stack()
        self.playlist_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._pl_prefetch_timer = 0
        self._pl_hover_timer = 0

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.pl_list_filter = Gtk.SearchEntry()
        self.pl_list_filter.set_placeholder_text("Filtrar playlists…")
        self.pl_list_filter.connect("search-changed", lambda *_: self._render_playlists())
        page.append(self.pl_list_filter)
        self.playlist_list = self._listbox()
        self.playlist_scroll = self._scrolled(self.playlist_list)
        self.playlist_scroll.get_vadjustment().connect(
            "value-changed", lambda *_: self._pl_prefetch_visible())
        page.append(self.playlist_scroll)
        self.playlist_stack.add_named(page, "list")

        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        # Tocar/Embaralhar seguem a lista exibida (filtro + ordem)
        self.pl_detail_header = DetailHeader(
            on_back=self._pl_back,
            on_play=lambda: self._play_loaded(self._pl_view, False),
            on_shuffle=lambda: self._play_loaded(self._pl_view, True),
        )
        detail.append(self.pl_detail_header)
        # busca + filtros na mesma linha
        # busca dentro da playlist: filtra o que já está carregado, sem ir na API
        self.pl_track_filter = Gtk.SearchEntry()
        self.pl_track_filter.set_placeholder_text("Buscar na playlist…")
        self.pl_track_filter.set_hexpand(True)
        self.pl_track_filter.connect("search-changed", lambda *_: self._pl_filter_changed())
        # sort da playlist: reordena a lista e o Tocar/Embaralhar segue essa ordem
        self.pl_sort = Gtk.DropDown.new_from_strings([label for _, label in _PL_SORTS])
        self.pl_sort.set_selected(0)
        self.pl_sort.set_halign(Gtk.Align.END)
        self.pl_sort.set_tooltip_text("Ordenar faixas")
        self.pl_sort.connect("notify::selected", lambda *_: self._pl_sort_changed())

        sort_row = Gtk.Box(spacing=6)
        sort_row.append(self.pl_track_filter)
        # durante a busca o resto da playlist ainda pode estar chegando: o
        # spinner avisa que o resultado é parcial
        self.pl_filter_spin = Gtk.Spinner()
        self.pl_filter_spin.set_visible(False)
        self.pl_filter_spin.set_valign(Gtk.Align.CENTER)
        sort_row.append(self.pl_filter_spin)
        self.pl_desc_btn = Gtk.ToggleButton()
        self.pl_desc_btn.set_icon_name("view-sort-ascending-symbolic")
        self.pl_desc_btn.add_css_class("flat")
        self.pl_desc_btn.set_tooltip_text("Ordem crescente")
        self.pl_desc_btn.connect("toggled", lambda *_: self._pl_sort_changed())
        sort_row.append(self.pl_sort)
        sort_row.append(self.pl_desc_btn)
        detail.append(sort_row)
        # ListView recicla as linhas: 1.000 faixas não viram 1.000 widgets
        self.pl_store = Gio.ListStore(item_type=_PlItem)
        self.pl_detail_list = Gtk.ListView(
            model=Gtk.NoSelection(model=self.pl_store)
        )
        self.pl_detail_list.add_css_class("track-list")
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._pl_setup)
        factory.connect("bind", self._pl_bind)
        self.pl_detail_list.set_factory(factory)
        scroll = self._scrolled(self.pl_detail_list)
        scroll.get_vadjustment().connect("value-changed", self._on_pl_scroll)
        self.pl_scroll = scroll
        detail.append(scroll)
        self.playlist_stack.add_named(detail, "detail")

        box.append(self.playlist_stack)

        self._pl_detail = None
        self._pl_tracks = []
        self._pl_view = []
        self._pl_sort = "default"
        self._pl_desc = False
        self._pl_query = ""
        self._pl_total = 0
        self._pl_has_more = False
        self._pl_page_loading = False
        self._pl_req = 0

        # ao entrar na aba: cache na hora + refresh em segundo plano
        self.stack.connect("notify::visible-child", lambda *_: self._on_lib_visible())
        return box

    # ---------- login ----------

    def _show_auth(self, result):
        self._auth = result
        self.backend.auth = result[0]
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
            if hasattr(self, "auth_banner"):
                self.auth_lbl.set_text(msg or "Sem login no YouTube Music.")
                self.auth_banner.set_visible(True)
                self._clear(self.playlist_list)
                self._empty(
                    self.playlist_list,
                    "Entre em music.youtube.com no navegador e clique em Reautenticar.",
                )
            return
        if hasattr(self, "auth_banner"):
            self.auth_banner.set_visible(False)
        self._load_playlists()

    def _reauth(self):
        """Roda o importador de cookies sem terminal e revalida o login."""
        if getattr(self, "_reauth_proc", None):
            return
        self.auth_btn.set_sensitive(False)
        self.auth_btn.set_label("Verificando…")
        self.auth_spinner.set_visible(True)
        self.auth_spinner.start()
        # cwd na raiz do projeto: `python -m ytmtray.auth` acha o pacote
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "ytmtray.auth"],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            self._reauth_reset()
            self.auth_lbl.set_text(f"Falhou ao iniciar: {exc}")
            return
        self._reauth_proc = proc
        GLib.child_watch_add(proc.pid, self._on_reauth_exit, proc)

    def _on_reauth_exit(self, _pid, status, proc):
        self._reauth_proc = None
        code = os.waitstatus_to_exitcode(status)
        proc.returncode = code  # GLib já esperou a criança; evita aviso do Popen
        out = ""
        try:
            out = proc.stdout.read().decode("utf-8", "replace")
            proc.stdout.close()
        except Exception:
            pass
        self._reauth_reset()
        if code == 0:
            self.backend.check_auth(self._show_auth)
            return
        self.auth_lbl.set_text(
            "Não deu. Entre em music.youtube.com no navegador e tente de novo."
        )
        self.auth_lbl.set_tooltip_text(out.strip()[-300:] or None)

    def _reauth_reset(self):
        self.auth_btn.set_sensitive(True)
        self.auth_btn.set_label("Reautenticar")
        self.auth_spinner.stop()
        self.auth_spinner.set_visible(False)

    # ---------- lista ----------

    def _on_lib_visible(self):
        if self.stack.get_visible_child_name() != "library":
            # saiu da aba: mata o prefetch e solta a memória das playlists
            self.backend.cancel_prefetch()
            return
        if self.backend.auth:
            self._load_playlists(force=True)

    def _load_playlists(self, force=False):
        """Cache-first: renderiza o disco na hora e atualiza em segundo plano."""
        if not self.backend.auth or self._playlists_loading:
            return
        items = getattr(self, "_playlist_items", [])
        if items and not force:
            self._render_playlists()
            return
        if hasattr(self, "playlist_list") and not items:
            cached = self.backend.playlists_cached()
            if cached:
                self._set_playlists(cached)
            else:
                self._loading(self.playlist_list)
        self._playlists_loading = True
        self.backend.refresh_playlists(self._playlists_ready)

    def _playlists_ready(self, items):
        self._playlists_loading = False
        # refresh vazio com lista já cheia cheira a falha de rede: mantém a antiga
        if items or not getattr(self, "_playlist_items", []):
            self._set_playlists(list(items))

    def _set_playlists(self, items):
        self._playlist_items = sorted(items, key=_pl_order)
        # tuplas (title, pid, count) para o menu ⋯ em search.py
        self._playlists = [
            (d.get("title", "?"), d.get("id", ""), str(d.get("count") or ""))
            for d in self._playlist_items
            if d.get("id")
        ]
        self._render_playlists()

    def _render_playlists(self):
        if not hasattr(self, "playlist_list"):
            return
        self._pl_render_token = getattr(self, "_pl_render_token", 0) + 1
        self._clear(self.playlist_list)
        self._playlist_rows = []
        query = _norm(self.pl_list_filter.get_text().strip())
        items = [
            d for d in getattr(self, "_playlist_items", [])
            if not query or query in _norm(d.get("title", ""))
        ]
        if not items:
            self._empty(
                self.playlist_list,
                "Nada encontrado" if query else "Nenhuma playlist na biblioteca",
            )
            return
        for item in items:
            row = self._playlist_row(item)
            self._playlist_rows.append((item.get("id", ""), row))
            self.playlist_list.append(row)
        # depois do layout: pré-carrega o que está na tela
        GLib.idle_add(lambda: (self._pl_prefetch_visible(), False)[-1])

    def _pl_prefetch_visible(self):
        """Depois de 400 ms sem mexer na lista, pré-carrega o que está na tela."""
        if self._pl_prefetch_timer:
            GLib.source_remove(self._pl_prefetch_timer)
        self._pl_prefetch_timer = GLib.timeout_add(400, self._pl_prefetch_now)

    def _pl_prefetch_now(self):
        self._pl_prefetch_timer = 0
        if self.playlist_stack.get_visible_child_name() != "list":
            return False
        adj = self.playlist_scroll.get_vadjustment()
        top = adj.get_value()
        bottom = top + adj.get_page_size()
        for pid, row in self._playlist_rows:
            if not pid:
                continue
            ok, rect = row.compute_bounds(self.playlist_list)
            if not ok:
                continue
            y = rect.origin.y
            if y < bottom and y + rect.size.height > top:
                # uma de cada vez: a fila do prefetch é curta de propósito
                self.backend.prefetch_playlist(pid)
                break
        return False

    def _playlist_row(self, item):
        pid = item.get("id", "")
        subtitle = f"{item['count']} músicas" if item.get("count") else ""
        card = CollectionRow(
            item.get("title", "?"),
            subtitle=subtitle,
            icon_name="playlist-symbolic",
            on_click=lambda it=item: self._open_playlist_detail(it),
            on_shuffle=lambda it=item: self._pl_shuffle(it),
        )
        # disco antes da rede; só linhas renderizadas baixam capa
        path = self._pl_cover_path(pid)
        data = None
        if os.path.exists(path):
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                data = None
        if data:
            self._pl_cover_bytes(card.cover, data, pid, save=False)
        elif item.get("cover"):
            token = self._pl_render_token
            self.backend.fetch_bytes(
                item["cover"],
                lambda b, p=pid, w=card.cover, t=token: self._pl_cover_ready(b, p, w, t),
            )
        row = wrap_row(card)
        # hover com debounce: só pré-carrega a playlist em que o mouse parou
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_, p=pid: self._pl_hover(p))
        motion.connect("leave", lambda *_: self._pl_hover_cancel())
        row.add_controller(motion)
        return row

    def _pl_hover(self, pid):
        self._pl_hover_cancel()
        self._pl_hover_timer = GLib.timeout_add(250, self._pl_hover_fire, pid)

    def _pl_hover_cancel(self):
        if self._pl_hover_timer:
            GLib.source_remove(self._pl_hover_timer)
            self._pl_hover_timer = 0

    def _pl_hover_fire(self, pid):
        self._pl_hover_timer = 0
        self.backend.prefetch_playlist(pid, priority=True)
        return False

    def _pl_shuffle(self, item):
        pid = item.get("id", "")
        current = getattr(self, "_pl_detail", None)
        if current and current.get("id") == pid and self._pl_view:
            self._play_loaded(self._pl_view, True)
            return
        # com a playlist inteira no cache de sessão (prefetch), embaralha tudo
        cached = self.backend.playlist_cached_tracks(pid)
        if cached:
            self._play_loaded(cached, True)
            return
        # shortcut: sem cache, embaralha só as primeiras 100; upgrade se o
        # backend ganhar fila completa para playlists não carregadas
        self.backend.playlist_page(
            pid, 0, 100,
            lambda res: self._play_loaded(res.get("tracks") or [], True),
        )

    def _refresh_playlists(self):
        if not hasattr(self, "playlist_list") or not self.backend.auth:
            return
        if not getattr(self, "_playlist_items", []):
            self._loading(self.playlist_list)
        self._load_playlists(force=True)

    # ---------- capas ----------

    def _pl_cover_path(self, pid):
        return os.path.join(
            GLib.get_user_cache_dir(), "ytmtray", "playlist-covers", f"pl-{pid}.img"
        )

    def _pl_cover_ready(self, data, pid, pic, token):
        # re-renderizou a lista enquanto baixava: descarta
        if token != getattr(self, "_pl_render_token", 0) or not data:
            return
        self._pl_cover_bytes(pic, data, pid, save=True)

    def _pl_cover_bytes(self, cover, data, pid, save):
        if not cover.set_bytes(data):
            return
        if not save:
            return
        try:
            path = self._pl_cover_path(pid)
            folder = os.path.dirname(path)
            os.makedirs(folder, exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)
            # poda por mtime: mantém as 64 capas mais recentes
            covers = sorted(glob.glob(os.path.join(folder, "pl-*.img")), key=os.path.getmtime)
            for old in covers[:-64]:
                os.unlink(old)
        except Exception:
            pass

    # ---------- detalhe paginado ----------

    def _pl_back(self):
        self.playlist_stack.set_visible_child_name("list")
        self._pl_prefetch_visible()

    def _open_playlist_detail(self, item):
        # abrir manda mais que pré-carregar as outras: para o prefetch
        self.backend.abort_prefetch()
        self.backend.pin_playlist(item.get("id", ""))
        self._pl_detail = item
        self._pl_tracks = []
        self._pl_view = []
        self._pl_total = 0
        self._pl_has_more = False
        self._pl_page_loading = False
        self._pl_req += 1
        self.pl_detail_header.set_title(item.get("title", "?"))
        self.pl_detail_header.set_subtitle("")
        self.pl_store.remove_all()
        self.playlist_stack.set_visible_child_name("detail")
        self._pl_fetch_page()

    def _pl_setup(self, _factory, item):
        # linha criada uma vez; o bind só troca os textos (ListView recicla)
        item.set_child(TrackRow(menu_builder=self._track_menu_body))

    def _pl_bind(self, _factory, item):
        data = item.get_item()
        current = self.backend.current
        playing = bool(current and data.track.video_id == current.video_id)
        item.get_child().set_track(
            data.track,
            playing=playing,
            on_play=lambda idx=data.index: self.backend.set_queue(self._pl_view, idx),
            actions=[(
                "list-add-symbolic",
                "Adicionar à fila",
                lambda t=data.track: self.backend.enqueue(t),
            )],
        )

    def _pl_sort_changed(self):
        self._pl_sort = _PL_SORTS[self.pl_sort.get_selected()][0]
        self._pl_desc = self.pl_desc_btn.get_active()
        self.pl_desc_btn.set_icon_name(
            "view-sort-descending-symbolic" if self._pl_desc
            else "view-sort-ascending-symbolic")
        self.pl_desc_btn.set_tooltip_text(
            "Ordem decrescente" if self._pl_desc else "Ordem crescente")
        self._pl_rebuild()
        if self._pl_has_more:
            self._pl_fetch_page()

    def _pl_filter_changed(self):
        self._pl_query = self.pl_track_filter.get_text()
        self._pl_rebuild()
        # busca/ordem valem sobre a playlist inteira: pede o resto de uma vez
        if self._pl_query and self._pl_has_more:
            self._pl_fetch_page()

    def _pl_rebuild(self, desde=None):
        """Aplica filtro + ordem, mantendo a posição do scroll.

        ``desde``: índice a partir do qual chegaram faixas novas (paginação).
        ``splice`` emite um único sinal ``items-changed`` em vez de um por faixa.
        """
        if (desde is not None and not self._pl_query
                and self._pl_sort == "default" and not self._pl_desc):
            self._pl_view = list(self._pl_tracks)
            start = self.pl_store.get_n_items()
            novos = [
                _PlItem(self._pl_view[i], i)
                for i in range(start, len(self._pl_view))
            ]
            if novos:
                self.pl_store.splice(start, 0, novos)
            self._pl_update_subtitle()
            return
        tracks = _pl_sorted(
            _pl_filter(self._pl_tracks, self._pl_query), self._pl_sort, self._pl_desc)
        self._pl_view = tracks
        # a lista é reconstruída do zero: guarda e devolve o scroll
        adj = self.pl_scroll.get_vadjustment()
        pos = adj.get_value()
        items = [_PlItem(track, i) for i, track in enumerate(tracks)]
        self.pl_store.splice(0, self.pl_store.get_n_items(), items)
        adj.set_value(pos)
        self._pl_update_subtitle()

    def _pl_update_subtitle(self):
        n = len(self._pl_tracks)
        carregando = self._pl_page_loading or self._pl_has_more
        # busca com o resto ainda chegando: avisa que o resultado é parcial
        self.pl_filter_spin.set_visible(bool(carregando and self._pl_query))
        if carregando and self._pl_query:
            self.pl_filter_spin.start()
        else:
            self.pl_filter_spin.stop()
        if carregando:
            total = f" de {self._pl_total}" if self._pl_total else ""
            texto = "Buscando" if self._pl_query else "Carregando"
            contagem = f" {n}{total}" if n or total else ""
            self.pl_detail_header.set_subtitle(f"{texto}…{contagem}")
        elif self._pl_query:
            mostrados = len(self._pl_view)
            self.pl_detail_header.set_subtitle(
                f"{mostrados} de {n}" if mostrados else "Nada encontrado")
        else:
            # o total da API pode contar faixa indisponível (fica n de n+1)
            self.pl_detail_header.set_subtitle(f"{n} músicas")

    def _pl_fetch_page(self):
        item = getattr(self, "_pl_detail", None)
        if not item or self._pl_page_loading:
            return
        if self._pl_tracks and not self._pl_has_more:
            return
        self._pl_page_loading = True
        self._pl_update_subtitle()
        pid = item.get("id", "")
        req = self._pl_req
        offset = len(self._pl_tracks)
        # página de 100 esparrama o custo de montar a lista: cada página vira
        # um append pequeno, em vez de 1.000 itens de uma vez (travava a UI)
        limit = 100

        def done(result, pid=pid, req=req):
            # usuário abriu outra playlist enquanto a página voltava
            if req != self._pl_req or not self._pl_detail or self._pl_detail.get("id") != pid:
                return
            self._pl_page_loading = False
            tracks = result.get("tracks") or []
            self._pl_total = int(result.get("total") or 0)
            self._pl_has_more = bool(result.get("has_more"))
            if not self._pl_tracks:
                self.pl_store.remove_all()
                if not tracks:
                    self.pl_detail_header.set_subtitle("Nada encontrado")
                    return
            before = len(self._pl_tracks)
            self._pl_tracks.extend(tracks)
            if len(self._pl_tracks) == before:
                self._pl_has_more = False  # página vazia: evita laço
            self._pl_rebuild(before)
            # continua carregando enquanto o usuário está no detalhe: sort e
            # busca ficam instantâneos sobre a lista inteira
            if self._pl_has_more and self.playlist_stack.get_visible_child_name() == "detail":
                self._pl_fetch_page()

        self.backend.playlist_page(pid, offset, limit, done)

    def _on_pl_scroll(self, adj):
        if not self._pl_has_more or self._pl_page_loading:
            return
        if adj.get_value() >= adj.get_upper() - adj.get_page_size() - 120:
            self._pl_fetch_page()
