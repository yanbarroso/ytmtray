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

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.playlist_filter = Gtk.SearchEntry()
        self.playlist_filter.set_placeholder_text("Filtrar playlists…")
        self.playlist_filter.connect("search-changed", lambda *_: self._render_playlists())
        page.append(self.playlist_filter)
        self.playlist_list = self._listbox()
        page.append(self._scrolled(self.playlist_list))
        self.playlist_stack.add_named(page, "list")

        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        # Tocar/Embaralhar usam só as faixas já carregadas (paginação de 100)
        self.pl_detail_header = DetailHeader(
            on_back=lambda: self.playlist_stack.set_visible_child_name("list"),
            on_play=lambda: self._play_loaded(self._pl_view, False),
            on_shuffle=lambda: self._play_loaded(self._pl_view, True),
        )
        detail.append(self.pl_detail_header)
        # sort da playlist: reordena a lista e o Tocar/Embaralhar segue essa ordem
        self.pl_sort = Gtk.DropDown.new_from_strings([label for _, label in _PL_SORTS])
        self.pl_sort.set_selected(0)
        self.pl_sort.set_halign(Gtk.Align.END)
        self.pl_sort.set_tooltip_text("Ordenar faixas")
        self.pl_sort.connect("notify::selected", lambda *_: self._pl_sort_changed())

        sort_row = Gtk.Box(spacing=6)
        sort_row.set_halign(Gtk.Align.END)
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
        self.pl_more = Gtk.Spinner()
        self.pl_more.set_visible(False)
        detail.append(self.pl_more)
        self.playlist_stack.add_named(detail, "detail")

        box.append(self.playlist_stack)

        self._pl_detail = None
        self._pl_tracks = []
        self._pl_view = []
        self._pl_sort = "default"
        self._pl_desc = False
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
        if self.stack.get_visible_child_name() == "library" and self.backend.auth:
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
        query = _norm(self.playlist_filter.get_text().strip())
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
            self.playlist_list.append(self._playlist_row(item))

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
        return wrap_row(card)

    def _pl_shuffle(self, item):
        pid = item.get("id", "")
        current = getattr(self, "_pl_detail", None)
        if current and current.get("id") == pid and self._pl_view:
            self._play_loaded(self._pl_view, True)
            return
        # shortcut: embaralha só as primeiras 100; upgrade se o backend ganhar fila completa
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

    def _open_playlist_detail(self, item):
        self._pl_detail = item
        self._pl_tracks = []
        self._pl_view = []
        self._pl_total = 0
        self._pl_has_more = False
        self._pl_page_loading = False
        self._pl_req += 1
        self.pl_detail_header.set_title(item.get("title", "?"))
        self.pl_detail_header.set_subtitle("")
        self.pl_more.stop()
        self.pl_more.set_visible(False)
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
        # ordenar o subconjunto já carregado inverteria só 100 por vez: busca o resto
        if self._pl_sorting() and self._pl_has_more:
            self._pl_fetch_page()

    def _pl_sorting(self):
        return self._pl_sort != "default" or self._pl_desc

    def _pl_rebuild(self):
        """Reconstrói a lista na ordem escolhida, mantendo a posição do scroll."""
        tracks = _pl_sorted(self._pl_tracks, self._pl_sort, self._pl_desc)
        self._pl_view = tracks
        # a lista é reconstruída do zero: guarda e devolve o scroll
        adj = self.pl_scroll.get_vadjustment()
        pos = adj.get_value()
        items = [_PlItem(track, i) for i, track in enumerate(tracks)]
        self.pl_store.splice(0, self.pl_store.get_n_items(), items)
        adj.set_value(pos)

    def _pl_fetch_page(self):
        item = getattr(self, "_pl_detail", None)
        if not item or self._pl_page_loading:
            return
        if self._pl_tracks and not self._pl_has_more:
            return
        self._pl_page_loading = True
        self.pl_more.set_visible(True)
        self.pl_more.start()
        pid = item.get("id", "")
        req = self._pl_req
        offset = len(self._pl_tracks)

        def done(result, pid=pid, req=req):
            # usuário abriu outra playlist enquanto a página voltava
            if req != self._pl_req or not self._pl_detail or self._pl_detail.get("id") != pid:
                return
            self._pl_page_loading = False
            self.pl_more.stop()
            self.pl_more.set_visible(False)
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
            self._pl_rebuild()
            n = len(self._pl_tracks)
            self.pl_detail_header.set_subtitle(
                f"{n} de {self._pl_total}" if self._pl_total else f"{n} músicas"
            )
            # sort ativo: carrega o resto para ordenar o conjunto inteiro
            if self._pl_sorting() and self._pl_has_more:
                self._pl_fetch_page()

        self.backend.playlist_page(pid, offset, 100, done)

    def _on_pl_scroll(self, adj):
        if not self._pl_has_more or self._pl_page_loading:
            return
        if adj.get_value() >= adj.get_upper() - adj.get_page_size() - 120:
            self._pl_fetch_page()
