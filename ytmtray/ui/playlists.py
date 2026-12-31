"""Aba Playlists: aviso de login, lista cache-first e detalhe paginado."""

from __future__ import annotations

import os
import subprocess
import sys

from gi.repository import Gio, GLib, Gtk

from ..storage import DiskCoverCache
from .common import _a11y_label, _norm, _plural
from .playlist_detail import PlaylistDetail
from .widgets import (
    CollectionRow,
    clear_listbox,
    make_listbox,
    make_scrolled,
    show_empty,
    show_loading,
    status_box,
    wrap_row,
)

_AUTH_HINT = "Entre em music.youtube.com no navegador e clique em Reautenticar."


def _pl_order(item):
    """liked no topo; o resto mantém a ordem da API (sort estável)."""
    return 0 if item.get("liked") else 1


class PlaylistsTab(Gtk.Box):
    """Aba Playlists: login, lista cache-first e detalhe paginado.

    Recebe o backend e três callbacks explícitos; todo o estado da aba
    (lista, filtro, prefetch, login) mora aqui (ver R9).
    """

    def __init__(self, backend, *, on_play, menu_builder):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.backend = backend
        self._on_play = on_play
        self._menu_builder = menu_builder
        # estado da biblioteca (era do Popup; ver R9b)
        self.playlists = []
        self.playlists_loading = False
        self._playlist_items = []
        self._auth = None
        self._auth_notified = False
        self._pl_render_token = 0
        self._playlist_rows = []
        self._reauth_proc = None

        # sem login e com a lista salva: aviso no topo, a lista continua
        self.auth_banner = Gtk.Box(spacing=8)
        self.auth_lbl = Gtk.Label(label="")
        self.auth_lbl.set_xalign(0)
        self.auth_lbl.set_hexpand(True)
        self.auth_lbl.set_wrap(True)
        self.auth_lbl.add_css_class("caption")
        self.auth_banner.append(self.auth_lbl)
        # um botão no aviso e outro na tela cheia: nunca visíveis juntos
        self._auth_btns = [self._reauth_button() for _ in range(2)]
        self.auth_banner.append(self._auth_btns[0])
        self.auth_banner.set_visible(False)
        self.append(self.auth_banner)

        self.playlist_stack = Gtk.Stack()
        self.playlist_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._pl_prefetch_timer = 0
        self._pl_hover_timer = 0
        self._pl_hidden = True

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.pl_list_filter = Gtk.SearchEntry()
        self.pl_list_filter.set_placeholder_text("Filtrar playlists…")
        _a11y_label(self.pl_list_filter, "Filtrar playlists")
        self.pl_list_filter.connect("search-changed", lambda *_: self._render_playlists())
        page.append(self.pl_list_filter)
        self.playlist_list = make_listbox()
        _a11y_label(self.playlist_list, "Playlists")
        self.playlist_scroll = make_scrolled(self.playlist_list)
        self.playlist_scroll.get_vadjustment().connect(
            "value-changed", lambda *_: self._pl_prefetch_visible())
        page.append(self.playlist_scroll)
        self.playlist_stack.add_named(page, "list")

        self.detail = PlaylistDetail(
            self.backend,
            on_back=self._pl_back,
            on_play=self._on_play,
            menu_builder=self._menu_builder,
            is_active=lambda: self.playlist_stack.get_visible_child_name() == "detail",
        )
        self.playlist_stack.add_named(self.detail, "detail")

        # sem login e sem nada salvo: tela única, sem filtro
        self._auth_btns[1].add_css_class("suggested-action")
        self.auth_page = status_box(
            "avatar-default-symbolic", "Sem login no YouTube Music",
            _AUTH_HINT, self._auth_btns[1])
        self.auth_page.set_vexpand(True)
        self.auth_hint = self._auth_btns[1].get_prev_sibling()
        self.playlist_stack.add_named(self.auth_page, "auth")

        self.append(self.playlist_stack)

    def on_shown(self):
        self._pl_hidden = False
        if self._auth and not self._auth[0]:
            self._show_no_login()
        elif self._playlist_items and not self._playlist_rows:
            self._render_playlists()
        elif self.playlists_loading and not self._playlist_items:
            show_loading(self.playlist_list)
        # ao entrar na aba: cache na hora + refresh em segundo plano
        if self.backend.auth:
            self.ensure_loaded(force=True)

    def on_hidden(self):
        self._pl_hidden = True
        # saiu da aba: mata timers e o prefetch, solta a memória das playlists
        self._hover_cancel()
        if self._pl_prefetch_timer:
            GLib.source_remove(self._pl_prefetch_timer)
            self._pl_prefetch_timer = 0
        self.backend.cancel_prefetch()

    # ---------- login ----------

    def show_auth(self, result):
        result = result or (False, "Falha ao validar login")
        self._auth = result
        self.backend.auth = result[0]
        self._apply_auth()

    def _apply_auth(self):
        if not self._auth:
            return
        ok, msg = self._auth
        if not ok:
            if not self._auth_notified:
                self._auth_notified = True
                root = self.get_root()
                app = root.get_application() if root is not None else None
                if app:
                    note = Gio.Notification.new("Login do YouTube Music")
                    note.set_body(
                        "Sem acesso à biblioteca/playlists. "
                        "Refaça o login (README → Login)."
                    )
                    app.send_notification("ytmtray-auth", note)
            # o motivo pode ser técnico (arquivo, exceção): fica na dica
            self._auth_note(_AUTH_HINT, "Sem login: mostrando a lista salva.", msg)
            self._show_no_login()
            return
        self.auth_banner.set_visible(False)
        if self.playlist_stack.get_visible_child_name() == "auth":
            self.playlist_stack.set_visible_child_name("list")
        self.ensure_loaded()

    def _auth_note(self, page_text, banner_text, detail=None):
        self.auth_hint.set_text(page_text)
        self.auth_lbl.set_text(banner_text)
        for label in (self.auth_hint, self.auth_lbl):
            label.set_tooltip_text(detail or None)

    def _show_no_login(self):
        """Com lista salva, só avisa no topo; sem ela, mostra a tela de login."""
        if not self._playlist_items:
            cached = self.backend.playlists_cached()
            if cached:
                self._set_playlists(cached)
        has_list = bool(self._playlist_items)
        self.auth_banner.set_visible(has_list)
        if has_list:
            if not self._playlist_rows:
                self._render_playlists()
        elif self.playlist_stack.get_visible_child_name() != "detail":
            self.playlist_stack.set_visible_child_name("auth")

    def _reauth_button(self):
        btn = Gtk.Button(label="Reautenticar")
        btn.set_valign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda *_: self._reauth())
        return btn

    def _reauth(self):
        """Roda o importador de cookies sem terminal e revalida o login."""
        if self._reauth_proc is not None:
            return
        for btn in self._auth_btns:
            btn.set_sensitive(False)
            btn.set_label("Aguardando…")
        self._auth_note(
            "Conclua o login no navegador.", "Conclua o login no navegador.")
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
            texto = "Não consegui abrir o login."
            self._auth_note(texto, texto, type(exc).__name__)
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
            self.backend.check_auth(self.show_auth)
            return
        texto = "Não deu. Entre em music.youtube.com no navegador e tente de novo."
        self._auth_note(texto, texto, out.strip()[-300:])

    def _reauth_reset(self):
        for btn in self._auth_btns:
            btn.set_sensitive(True)
            btn.set_label("Reautenticar")

    # ---------- lista ----------

    def ensure_loaded(self, force=False):
        """Cache-first: renderiza o disco na hora e atualiza em segundo plano."""
        if not self.backend.auth or self.playlists_loading:
            return
        items = self._playlist_items
        if items and not force:
            self._render_playlists()
            return
        if hasattr(self, "playlist_list") and not items:
            cached = self.backend.playlists_cached()
            if cached:
                self._set_playlists(cached)
            elif not self._pl_hidden:
                show_loading(self.playlist_list)
        self.playlists_loading = True
        self.backend.refresh_playlists(self._playlists_ready)

    def _playlists_ready(self, items):
        self.playlists_loading = False
        items = items or []
        # refresh vazio com lista já cheia cheira a falha de rede: mantém a antiga
        if items or not self._playlist_items:
            self._set_playlists(list(items))

    def _set_playlists(self, items):
        self._playlist_items = sorted(items, key=_pl_order)
        # tuplas (title, pid, count) para o menu ⋯ em search.py
        self.playlists = [
            (d.get("title", "?"), d.get("id", ""), str(d.get("count") or ""))
            for d in self._playlist_items
            if d.get("id")
        ]
        self._render_playlists()

    def _render_playlists(self):
        if not hasattr(self, "playlist_list") or self._pl_hidden:
            return
        self._pl_render_token += 1
        clear_listbox(self.playlist_list)
        self._playlist_rows = []
        query = _norm(self.pl_list_filter.get_text().strip())
        items = [
            d for d in self._playlist_items
            if not query or query in _norm(d.get("title", ""))
        ]
        if not items:
            show_empty(
                self.playlist_list,
                "Nenhuma playlist com esse nome" if query
                else "Nenhuma playlist na biblioteca",
                icon="playlist-symbolic",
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
        if self._pl_hidden:
            return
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
        subtitle = _plural(item["count"], "faixa") if item.get("count") else ""
        card = CollectionRow(
            item.get("title", "?"),
            subtitle=subtitle,
            icon_name=(
                "emblem-favorite-symbolic" if item.get("liked")
                else "playlist-symbolic"),
            on_click=lambda it=item: self.open_playlist(it),
            on_play=lambda it=item: self.play(it),
            on_shuffle=lambda it=item: self.shuffle(it),
        )
        # disco antes da rede; só linhas renderizadas baixam capa
        data = self._pl_covers().load(f"pl-{pid}.img")
        if data:
            card.cover.set_bytes(data, keep_raw=False)
        elif item.get("cover"):
            token = self._pl_render_token
            def ready(b, p=pid, t=token, w=card.cover):
                self._pl_cover_ready(b, p, w, t)

            self.backend.fetch_bytes(item["cover"], ready)
        row = wrap_row(card)
        # hover com debounce: só pré-carrega a playlist em que o mouse parou
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_, p=pid: self.hover(p))
        motion.connect("leave", lambda *_: self._hover_cancel())
        row.add_controller(motion)
        return row

    def hover(self, pid):
        self._hover_cancel()
        self._pl_hover_timer = GLib.timeout_add(250, self._pl_hover_fire, pid)

    def _hover_cancel(self):
        if self._pl_hover_timer:
            GLib.source_remove(self._pl_hover_timer)
            self._pl_hover_timer = 0

    def _pl_hover_fire(self, pid):
        self._pl_hover_timer = 0
        self.backend.prefetch_playlist(pid, priority=True)
        return False

    def shuffle(self, item):
        self.play(item, True)

    def play(self, item, shuffle=False):
        pid = item.get("id", "")
        detail = self.detail
        view = detail.view_if_open(pid) if detail is not None else None
        if view is not None:
            self._on_play(view, shuffle)
            return
        # com a playlist inteira no cache de sessão (prefetch), toca tudo
        cached = self.backend.playlist_cached_tracks(pid)
        if cached:
            self._on_play(cached, shuffle)
            return
        # shortcut: sem cache, toca só as primeiras 100; upgrade se o
        # backend ganhar fila completa para playlists não carregadas
        self.backend.playlist_page(
            pid, 0, 100,
            lambda res: self._on_play((res or {}).get("tracks") or [], shuffle),
        )

    # ---------- capas ----------

    def _pl_covers(self):
        return DiskCoverCache(
            os.path.join(GLib.get_user_cache_dir(), "ytmtray", "playlist-covers"),
            "pl-*.img",
            64,
        )

    def _pl_cover_ready(self, data, pid, pic, token):
        # re-renderizou a lista enquanto baixava: descarta
        if token != self._pl_render_token or not data:
            return
        if pic.set_bytes(data, keep_raw=False):
            self._pl_covers().store(f"pl-{pid}.img", data)

    # ---------- detalhe paginado ----------

    def _pl_back(self):
        self.backend.pin_playlist(None)
        self.playlist_stack.set_visible_child_name("list")
        self._pl_prefetch_visible()

    def open_playlist(self, item):
        self.playlist_stack.set_visible_child_name("detail")
        self.detail.open(item)

