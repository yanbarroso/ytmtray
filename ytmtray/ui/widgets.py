"""Componentes GTK4 reutilizáveis compartilhados por todas as abas."""

from __future__ import annotations

from gi.repository import Gdk, Gtk, Pango

from .common import _click, _fmt, _square_cover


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
            self._apply_bytes(self._raw_data)

    def set_bytes(self, data: bytes) -> bool:
        if not data:
            return False
        self._raw_data = data
        return self._apply_bytes(data)

    def _apply_bytes(self, data: bytes) -> bool:
        try:
            tex = Gdk.Texture.new_for_pixbuf(_square_cover(data, self._size))
            self._pic.set_paintable(tex)
            self._icon.set_visible(False)
            return True
        except Exception:
            return False

    def clear(self):
        self._raw_data = None
        self._pic.set_paintable(None)
        self._icon.set_visible(True)


class TrackRow(Gtk.Box):
    """Linha padrão de música usada em Busca, Detalhe, Playlists e Fila."""

    def __init__(
        self,
        track,
        *,
        playing: bool = False,
        on_play=None,
        actions: list[tuple[str, str, object]] | None = None,
        menu_widget: Gtk.Widget | None = None,
    ):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.add_css_class("track-row")
        self.set_margin_top(6)
        self.set_margin_bottom(6)
        self.set_margin_start(8)
        self.set_margin_end(6)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        texts.set_hexpand(True)
        texts.set_valign(Gtk.Align.CENTER)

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
        texts.append(line)

        sub_text = track.artist or track.album
        if sub_text:
            sub = Gtk.Label(label=sub_text)
            sub.set_ellipsize(Pango.EllipsizeMode.END)
            sub.set_xalign(0)
            sub.add_css_class("dim")
            sub.add_css_class("caption")
            texts.append(sub)

        self.append(texts)

        if track.duration:
            dur = Gtk.Label(label=_fmt(track.duration))
            dur.add_css_class("duration")
            dur.add_css_class("caption")
            dur.set_valign(Gtk.Align.CENTER)
            self.append(dur)

        if actions:
            act_box = Gtk.Box(spacing=0)
            act_box.add_css_class("row-actions")
            act_box.set_valign(Gtk.Align.CENTER)
            for icon, tip, cb in actions:
                btn = Gtk.Button.new_from_icon_name(icon)
                btn.add_css_class("flat")
                btn.set_tooltip_text(tip)
                btn.connect("clicked", lambda *_, fn=cb: fn())
                act_box.append(btn)
            self.append(act_box)

        if menu_widget is not None:
            menu_widget.set_valign(Gtk.Align.CENTER)
            self.append(menu_widget)

        if on_play is not None:
            _click(self, on_play)


class CollectionRow(Gtk.Box):
    """Linha padrão para Artistas, Álbuns e Playlists."""

    def __init__(
        self,
        title: str,
        *,
        subtitle: str = "",
        icon_name: str = "audio-x-generic-symbolic",
        on_click=None,
        on_shuffle=None,
    ):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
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

        if on_shuffle is not None:
            shuf = Gtk.Button.new_from_icon_name("media-playlist-shuffle-symbolic")
            shuf.add_css_class("flat")
            shuf.set_tooltip_text("Embaralhar")
            shuf.set_valign(Gtk.Align.CENTER)
            shuf.connect("clicked", lambda *_: on_shuffle())
            self.append(shuf)

        if on_click is not None:
            _click(self, on_click)


class DetailHeader(Gtk.Box):
    """Cabeçalho padrão de subpágina (Voltar + Título/Contagem + Tocar/Embaralhar)."""

    def __init__(self, *, on_back, on_play, on_shuffle):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        back = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back.add_css_class("flat")
        back.set_tooltip_text("Voltar")
        back.set_valign(Gtk.Align.CENTER)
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

        play = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        play.add_css_class("flat")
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

    def set_title(self, text: str):
        self._title.set_text(text)

    def set_subtitle(self, text: str):
        self._subtitle.set_text(text)
        self._subtitle.set_visible(bool(text))


def wrap_row(child: Gtk.Widget, css_class: str | None = None) -> Gtk.ListBoxRow:
    """Envolve qualquer componente num Gtk.ListBoxRow consistente."""
    row = Gtk.ListBoxRow()
    if css_class:
        row.add_css_class(css_class)
    row.set_child(child)
    return row

