"""Componentes GTK4 reutilizáveis compartilhados por todas as abas."""

from __future__ import annotations

import os
import re

from gi.repository import Gdk, GLib, Gtk, Pango

from ..storage import DiskCoverCache
from .common import _a11y_label, _click, _fmt, _square_cover


def make_listbox() -> Gtk.ListBox:
    lb = Gtk.ListBox()
    lb.add_css_class("boxed-list")
    lb.set_selection_mode(Gtk.SelectionMode.NONE)
    return lb


def make_scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw.set_vexpand(True)
    sw.set_overflow(Gtk.Overflow.HIDDEN)
    sw.set_child(child)
    return sw


def clear_listbox(listbox: Gtk.ListBox):
    listbox.remove_css_class("status-list")
    while (child := listbox.get_first_child()) is not None:
        listbox.remove(child)


def show_loading(listbox: Gtk.ListBox):
    clear_listbox(listbox)
    row = Gtk.ListBoxRow()
    row.set_activatable(False)
    spinner = Gtk.Spinner()
    spinner.start()
    for side, value in (("top", 18), ("bottom", 18)):
        getattr(spinner, f"set_margin_{side}")(value)
    row.set_child(spinner)
    listbox.append(row)


def status_box(icon: str, title: str, text: str = "", button=None) -> Gtk.Box:
    """Tela sem itens: ícone, título, instrução e, se houver, a ação principal."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.set_valign(Gtk.Align.CENTER)
    for side, value in (("top", 12), ("bottom", 12), ("start", 24), ("end", 24)):
        getattr(box, f"set_margin_{side}")(value)
    image = Gtk.Image.new_from_icon_name(icon)
    image.set_pixel_size(40)
    image.set_margin_bottom(6)
    image.add_css_class("dim")
    box.append(image)
    for content, css in ((title, "status-title"), (text, "dim")):
        if not content:
            continue
        lab = Gtk.Label(label=content)
        lab.add_css_class(css)
        lab.set_wrap(True)
        lab.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lab.set_justify(Gtk.Justification.CENTER)
        box.append(lab)
    if button is not None:
        button.set_halign(Gtk.Align.CENTER)
        button.set_margin_top(8)
        box.append(button)
    return box


def show_empty(listbox: Gtk.ListBox, title: str, text: str = "",
               icon: str = "audio-x-generic-symbolic"):
    listbox.add_css_class("status-list")
    row = Gtk.ListBoxRow()
    row.set_activatable(False)
    row.set_focusable(False)
    box = status_box(icon, title, text)
    # a lista não estica a linha: aproxima do centro da área
    box.set_margin_top(64)
    row.set_child(box)
    listbox.append(row)


def _song_covers() -> DiskCoverCache:
    return DiskCoverCache(
        os.path.join(GLib.get_user_cache_dir(), "ytmtray", "search-covers"),
        "ss-*.img",
        1024,
    )


def _song_cover_key(track) -> str:
    return f"ss-{re.sub(r'[^A-Za-z0-9_-]', '_', track.video_id)}.img"


def load_song_cover(row) -> bool:
    """Capa da faixa da linha a partir do disco; `False` se só houver na rede."""
    data = _song_covers().load(_song_cover_key(row._track))
    return bool(data) and row.set_cover_data(data)


def fetch_song_cover(backend, row):
    """Baixa a capa; descarta se a linha já mostrar outra faixa (ListView recicla)."""
    track = row._track

    def ready(data):
        if data and row._track is track and row.set_cover_data(data):
            _song_covers().store(_song_cover_key(track), data)

    if track.thumbnail:
        backend.fetch_bytes(track.thumbnail, ready)


class CoverImage(Gtk.Overlay):
    """Capa quadrada com tamanho travado e ícone placeholder centralizado.

    Redimensiona a textura junto com o tamanho pedido para o Gtk.Picture nunca
    esticar além do tamanho configurado (evita a capa mudar de tamanho ao
    trocar de aba ou quando o título muda).
    """

    def __init__(self, size: int = 40, icon_name: str = "audio-x-generic-symbolic"):
        super().__init__()
        self._size = size
        self._raw_data: bytes | None = None
        self._cover_gen = 0

        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.set_hexpand(False)
        self.set_vexpand(False)
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.add_css_class("cover")

        self._pic = Gtk.Picture()
        self._pic.set_can_shrink(True)
        self._pic.set_content_fit(Gtk.ContentFit.COVER)
        self._pic.set_halign(Gtk.Align.CENTER)
        self._pic.set_valign(Gtk.Align.CENTER)
        self._pic.set_hexpand(False)
        self._pic.set_vexpand(False)
        self.set_child(self._pic)

        self._icon = Gtk.Image.new_from_icon_name(icon_name)
        self._icon.set_halign(Gtk.Align.CENTER)
        self._icon.set_valign(Gtk.Align.CENTER)
        self._icon.add_css_class("dim")
        self._icon.set_can_target(False)
        self.add_overlay(self._icon)
        self._playing_icon = None

        self._apply_size(size)

    def _apply_size(self, size: int):
        self._size = size
        self.set_size_request(size, size)
        self._pic.set_size_request(size, size)
        self._icon.set_pixel_size(max(16, size * 3 // 8))

    def set_size(self, size: int):
        if size == self._size:
            return
        self._apply_size(size)
        if self._raw_data:
            self._cover_gen += 1
            self._apply_bytes(self._raw_data)

    def set_playing(self, playing: bool):
        """Ícone de som sobre a capa; criado só na linha que precisar."""
        if self._playing_icon is None:
            if not playing:
                return
            self._playing_icon = Gtk.Image.new_from_icon_name(
                "audio-volume-high-symbolic")
            self._playing_icon.add_css_class("cover-playing")
            self._playing_icon.set_can_target(False)
            self.add_overlay(self._playing_icon)
        self._playing_icon.set_visible(playing)

    def set_bytes(self, data: bytes, *, keep_raw: bool = True) -> bool:
        if not data:
            return False
        self._raw_data = data if keep_raw else None
        # decode fora do caminho síncrono (refresh/abertura): aplica num tick
        self._cover_gen += 1
        gen = self._cover_gen
        GLib.timeout_add(16, self._apply_deferred, data, gen)
        return True

    def _apply_deferred(self, data, gen):
        if gen != self._cover_gen:
            return False
        self._apply_bytes(data)
        return False

    def _apply_bytes(self, data: bytes) -> bool:
        try:
            tex = Gdk.Texture.new_for_pixbuf(_square_cover(data, self._size))
            self._pic.set_paintable(tex)
            self._icon.set_visible(False)
            return True
        except Exception:
            return False

    def clear(self):
        self._cover_gen += 1
        self._raw_data = None
        self._pic.set_paintable(None)
        self._icon.set_visible(True)


def _menu_show(pop):
    """Handler do popover sem capturar a linha (o gesto acha a linha pelo pai)."""
    w = pop.get_parent()
    while w is not None and not isinstance(w, TrackRow):
        w = w.get_parent()
    if w is not None:
        w._menu_build(pop)


def _hover_clicked(btn, action):
    """Chama a ação com a faixa que a linha mostra agora, sem capturar a linha."""
    row = btn.get_ancestor(TrackRow)
    if row is not None and row._track is not None:
        action(row._track)


class TrackRow(Gtk.Box):
    """Linha padrão de música usada em Busca, Detalhe, Playlists e Fila.

    Os widgets são criados uma vez: ``set_track`` só troca textos e classes,
    para a ListView reciclar a linha em vez de reconstruí-la a cada bind.
    """

    def __init__(
        self,
        track=None,
        *,
        playing: bool = False,
        on_play=None,
        hover_action: tuple[str, str, object] | None = None,
        menu_widget: Gtk.Widget | None = None,
        menu_builder=None,
        cover_size: int = 0,
        clickable: bool = True,
    ):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        # respiro vem do css (padding): o fundo da faixa atual é pintado aqui,
        # não na linha da lista. Tocar no pai durante o bind da ListView
        # derruba o app: ele ainda é uma referência flutuante
        self.add_css_class("track-row")

        self._track = None
        self.cover_track = None  # faixa cuja capa já foi pedida (lista reciclada)
        self._on_play = None
        self._menu_builder = menu_builder
        self._menu_track = None
        self._pop = None

        # capa opcional (linhas de música da busca); sem ela a linha é só texto
        self._cover = CoverImage(size=cover_size) if cover_size > 0 else None
        if self._cover is not None:
            self._cover.set_valign(Gtk.Align.CENTER)
            self.append(self._cover)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        texts.set_hexpand(True)
        texts.set_valign(Gtk.Align.CENTER)

        line = Gtk.Box(spacing=4)
        self._eq = Gtk.Image.new_from_icon_name("media-eq-symbolic")
        self._eq.add_css_class("eq")
        self._eq.set_visible(False)
        line.append(self._eq)

        self._title = Gtk.Label(label="")
        self._title.set_ellipsize(Pango.EllipsizeMode.END)
        self._title.set_xalign(0)
        self._title.add_css_class("song-title")
        line.append(self._title)
        texts.append(line)

        self._sub = Gtk.Label(label="")
        self._sub.set_ellipsize(Pango.EllipsizeMode.END)
        self._sub.set_xalign(0)
        self._sub.add_css_class("dim")
        self._sub.add_css_class("caption")
        self._sub.set_visible(False)
        texts.append(self._sub)

        self.append(texts)

        self._dur = Gtk.Label(label="")
        self._dur.add_css_class("duration")
        self._dur.add_css_class("caption")
        self._dur.set_valign(Gtk.Align.CENTER)
        self._dur.set_visible(False)
        if hover_action is None:
            self.append(self._dur)
        else:
            # duração e botão dividem o mesmo espaço (troca no css .row-swap):
            # o título não muda de largura no hover
            icon, tip, cb = hover_action
            btn = Gtk.Button.new_from_icon_name(icon)
            btn.add_css_class("flat")
            btn.set_tooltip_text(tip)
            btn.set_halign(Gtk.Align.CENTER)
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", _hover_clicked, cb)
            swap = Gtk.Overlay()
            swap.add_css_class("row-swap")
            swap.set_size_request(44, -1)
            swap.set_child(self._dur)
            swap.add_overlay(btn)
            swap.set_measure_overlay(btn, True)
            self.append(swap)

        if menu_widget is not None:
            menu_widget.set_valign(Gtk.Align.CENTER)
            self.append(menu_widget)
            if isinstance(menu_widget, Gtk.MenuButton):
                self._pop = menu_widget.get_popover()
        elif menu_builder is not None:
            self._pop = Gtk.Popover()
            self._pop.connect("show", _menu_show)
            btn = Gtk.MenuButton()
            btn.set_icon_name("view-more-symbolic")
            btn.add_css_class("flat")
            btn.set_tooltip_text("Mais opções")
            btn.set_popover(self._pop)
            self.append(btn)

        # botão direito abre o mesmo menu ⋯, sem precisar achar o botão
        if self._pop is not None:
            gesture = Gtk.GestureClick()
            gesture.set_button(3)
            gesture.connect("pressed", self._on_secondary_click)
            self.add_controller(gesture)

        # na ListView quem ativa (clique e Enter) é a própria lista
        if clickable:
            _click(self, self._activate)
        self.set_track(track, playing=playing, on_play=on_play)

    def _activate(self):
        if self._on_play is not None:
            self._on_play()

    def _on_secondary_click(self, gesture, _n, x, y):
        if self._track is None or self._pop is None:
            return
        # popup_at_pointer não existe neste binding: aponta via retângulo
        parent = self._pop.get_parent()
        if parent is not None:
            translated = parent.translate_coordinates(self, int(x), int(y))
            if translated is not None:
                rect = Gdk.Rectangle()
                rect.x, rect.y = translated
                rect.width = rect.height = 1
                self._pop.set_pointing_to(rect)
        self._pop.popup()

    def _menu_build(self, pop):
        """Constrói o corpo do menu no primeiro clique e quando a faixa muda."""
        if self._track is None or self._track is self._menu_track:
            return
        pop.set_child(self._menu_builder(self._track, pop))
        self._menu_track = self._track

    def set_cover_data(self, data: bytes) -> bool:
        """Preenche a capa (só existe se a linha foi criada com cover_size)."""
        if self._cover is None or not data:
            return False
        return self._cover.set_bytes(data, keep_raw=False)

    def set_playing(self, playing: bool):
        if playing:
            self.add_css_class("playing")
        else:
            self.remove_css_class("playing")
        if self._cover is not None:
            self._cover.set_playing(bool(playing))
        # com capa, a própria capa marca a faixa atual (sem ícone de eq)
        self._eq.set_visible(bool(playing) and self._cover is None)
        self._title.remove_css_class("song-title")
        self._title.remove_css_class("playing-title")
        self._title.add_css_class("playing-title" if playing else "song-title")

    def a11y_text(self) -> str:
        track = self._track
        if track is None:
            return ""
        parts = [track.title, track.artist or track.album,
                 _fmt(track.duration) if track.duration else "",
                 "tocando agora" if self.has_css_class("playing") else ""]
        return ", ".join(p for p in parts if p)

    def set_track(self, track, *, playing: bool = False, on_play=None):
        if track is not self._track and self._cover is not None:
            self._cover.clear()
            self.cover_track = None
        self._track = track
        self._on_play = on_play
        self.set_playing(playing)
        if track is None:
            self._title.set_text("")
            self._sub.set_visible(False)
            self._dur.set_visible(False)
            self._menu_track = None
            return
        self._title.set_text(track.title)
        sub_text = track.artist or track.album
        self._sub.set_text(sub_text or "")
        self._sub.set_visible(bool(sub_text))
        self._dur.set_text(_fmt(track.duration) if track.duration else "")
        self._dur.set_visible(bool(track.duration))


class CollectionRow(Gtk.Box):
    """Linha padrão para Artistas, Álbuns e Playlists."""

    def __init__(
        self,
        title: str,
        *,
        subtitle: str = "",
        icon_name: str = "audio-x-generic-symbolic",
        on_click=None,
        on_play=None,
        on_shuffle=None,
        arrow: bool = False,
    ):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._on_click = on_click
        self._a11y = ", ".join(p for p in (title, subtitle) if p)
        self.add_css_class("collection-row")
        self.set_margin_top(6)
        self.set_margin_bottom(6)
        self.set_margin_start(8)
        self.set_margin_end(6)

        self.cover = CoverImage(size=40, icon_name=icon_name)
        self.append(self.cover)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        texts.set_hexpand(True)
        texts.set_valign(Gtk.Align.CENTER)

        title_lbl = Gtk.Label(label=title)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_lbl.set_xalign(0)
        title_lbl.add_css_class("song-title")
        texts.append(title_lbl)

        if subtitle:
            sub_lbl = Gtk.Label(label=subtitle)
            sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            sub_lbl.set_xalign(0)
            sub_lbl.add_css_class("dim")
            sub_lbl.add_css_class("caption")
            texts.append(sub_lbl)

        self.append(texts)

        for icon, tip, cb in (
            ("media-playback-start-symbolic", "Tocar", on_play),
            ("media-playlist-shuffle-symbolic", "Embaralhar", on_shuffle),
        ):
            if cb is None:
                continue
            btn = Gtk.Button.new_from_icon_name(icon)
            btn.add_css_class("flat")
            btn.set_tooltip_text(tip)
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda *_, fn=cb: fn())
            self.append(btn)

        if arrow:
            # a linha abre outra página, não toca
            image = Gtk.Image.new_from_icon_name("go-next-symbolic")
            image.add_css_class("dim")
            image.set_margin_end(8)
            self.append(image)

        if on_click is not None:
            _click(self, self._activate)

    def a11y_text(self) -> str:
        return self._a11y

    def _activate(self):
        if self._on_click is not None:
            self._on_click()


class DetailHeader(Gtk.Box):
    """Cabeçalho padrão de subpágina (Voltar + Título/Contagem + Tocar/Embaralhar)."""

    def __init__(self, *, on_back, on_play, on_shuffle):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        back = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back.add_css_class("flat")
        back.set_tooltip_text("Voltar")
        back.set_valign(Gtk.Align.CENTER)
        self._back = back
        back.connect("clicked", lambda *_: on_back())
        self.append(back)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        texts.set_hexpand(True)
        texts.set_valign(Gtk.Align.CENTER)

        self._title = Gtk.Label(label="")
        self._title.set_xalign(0)
        self._title.set_ellipsize(Pango.EllipsizeMode.END)
        self._title.add_css_class("now-title")
        texts.append(self._title)

        self._subtitle = Gtk.Label(label="")
        self._subtitle.set_xalign(0)
        self._subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        self._subtitle.add_css_class("dim")
        self._subtitle.add_css_class("caption")
        self._subtitle.set_visible(False)
        texts.append(self._subtitle)

        self.append(texts)

        play = Gtk.Button(label="Tocar")
        play.set_tooltip_text("Tocar tudo")
        play.set_valign(Gtk.Align.CENTER)
        play.connect("clicked", lambda *_: on_play())
        self.append(play)

        shuf = Gtk.Button.new_from_icon_name("media-playlist-shuffle-symbolic")
        shuf.add_css_class("flat")
        shuf.set_tooltip_text("Embaralhar")
        shuf.set_valign(Gtk.Align.CENTER)
        shuf.connect("clicked", lambda *_: on_shuffle())
        self.append(shuf)

    def focus_back(self):
        """Ao abrir a subpágina o foco entra nela, não fica na linha escondida."""
        self._back.grab_focus()

    def set_title(self, text: str):
        self._title.set_text(text)

    def set_subtitle(self, text: str):
        self._subtitle.set_text(text)
        self._subtitle.set_visible(bool(text))

    def get_subtitle(self) -> str:
        return self._subtitle.get_text()


def _row_activate(row):
    """Enter na linha: o clique já é tratado pelo gesto do componente."""
    activate = getattr(row.get_child(), "_activate", None)
    if activate is not None:
        activate()


def name_row(row):
    """Dá à linha da lista o nome do conteúdo (faixa ou coleção)."""
    text = getattr(row.get_first_child(), "a11y_text", None)
    if text is not None:
        _a11y_label(row, text())


def refresh_playing(listbox: Gtk.Widget, video_id: str | None):
    """Remarca a faixa atual nas linhas existentes, sem reconstruir a lista."""
    row = listbox.get_first_child()
    while row is not None:
        child = row.get_first_child()
        if isinstance(child, TrackRow) and child._track is not None:
            playing = child._track.video_id == video_id
            if playing != child.has_css_class("playing"):
                child.set_playing(playing)
                name_row(row)
        row = row.get_next_sibling()


def wrap_row(child: Gtk.Widget, css_class: str | None = None) -> Gtk.ListBoxRow:
    """Envolve qualquer componente num Gtk.ListBoxRow consistente."""
    row = Gtk.ListBoxRow()
    if css_class:
        row.add_css_class(css_class)
    row.set_child(child)
    row.connect("activate", _row_activate)
    name_row(row)
    return row

