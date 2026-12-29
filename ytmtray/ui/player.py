"""Player: capa, progresso, controles, volume e estado da faixa."""

from __future__ import annotations

import os
import re
import time

from gi.repository import Gdk, GLib, Gtk, Pango

from ..storage import DiskCoverCache
from .common import _click, _fmt
from .widgets import CoverImage

_TECH_ERROR = re.compile(r"\b\w*(?:error|exception)\b|traceback", re.IGNORECASE)
_ERROR_FALLBACK = "Não consegui concluir a ação"


def _friendly_error(msg: str) -> str:
    """Evita vazar nome de exceção/traceback cru no subtítulo do player."""
    msg = (msg or "").strip()
    if not msg or _TECH_ERROR.search(msg):
        return _ERROR_FALLBACK
    return msg


class PlayerBar(Gtk.Box):
    """Topo do popup: capa, título, progresso, controles e volume.

    Recebe o backend e três callbacks explícitos; todo o estado do player
    mora aqui (ver R9).
    """

    def __init__(self, backend, *, on_open_tab, on_toggle_expand,
                 on_state_changed):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.backend = backend
        self._on_open_tab = on_open_tab
        self._on_toggle_expand = on_toggle_expand
        self._on_state_changed = on_state_changed
        self._cover_for = None
        self._progress_vid = None
        self._seeking = False
        self._tick_id = 0
        self._sync = False
        self._error_msg = ""
        self._error_ts = 0.0
        self._like_pending = ""
        self._seek_timer = 0
        self._compact = None

        top = Gtk.Box(spacing=8)
        self.cover = CoverImage(size=64)
        self.cover.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        _click(self.cover, lambda: self._on_open_tab("queue"))
        top.append(self.cover)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        texts.set_valign(Gtk.Align.CENTER)
        texts.set_hexpand(True)
        self.title_lbl = Gtk.Label(label="Nada tocando")
        self.title_lbl.add_css_class("now-title")
        self.title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_lbl.set_max_width_chars(30)
        self.title_lbl.set_xalign(0)
        self.artist_lbl = Gtk.Label(label="Busque e toque")
        self.artist_lbl.add_css_class("dim")
        self.artist_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist_lbl.set_max_width_chars(30)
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
        # atalhos rápidos visíveis só no modo recolhido (expandido já tem as abas)
        self.quick_tabs_box = Gtk.Box(spacing=2)
        for icon, tip, tab in (
            ("system-search-symbolic", "Buscar (Ctrl+F)", "search"),
            ("view-list-symbolic", "Fila", "queue"),
            ("playlist-symbolic", "Playlists", "library"),
        ):
            btn = Gtk.Button.new_from_icon_name(icon)
            btn.add_css_class("flat")
            btn.add_css_class("now-action")
            btn.set_size_request(24, 24)
            btn.set_tooltip_text(tip)
            btn.connect("clicked", lambda *_, t=tab: self._on_open_tab(t))
            self.quick_tabs_box.append(btn)
        right.append(self.quick_tabs_box)
        self.expand_btn = Gtk.Button.new_from_icon_name("pan-down-symbolic")
        self.expand_btn.add_css_class("flat")
        self.expand_btn.add_css_class("now-action")
        self.expand_btn.set_size_request(24, 24)
        self.expand_btn.set_tooltip_text("Expandir")
        self.expand_btn.connect("clicked", lambda *_: self._on_toggle_expand())
        right.append(self.expand_btn)
        top.append(right)

        self.append(top)

        # tempos acima da barra: 0:00 à esquerda, 0:00 à direita
        self.times_box = Gtk.Box(spacing=6)
        self.times_box.set_margin_bottom(0)
        self.time_lbl = Gtk.Label(label="0:00")
        self.dur_lbl = Gtk.Label(label="0:00")
        for lab, align in ((self.time_lbl, 0), (self.dur_lbl, 1)):
            lab.add_css_class("dim")
            lab.add_css_class("caption")
            lab.set_xalign(align)
            lab.set_hexpand(True)
            # mesma margem da trilha (ver css .player-seek): texto nas pontas
            lab.set_margin_start(12)
            lab.set_margin_end(12)
            self.times_box.append(lab)
        # tempos e barra no mesmo bloco (spacing 0): texto encostado na trilha
        seek = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.seek_box = seek
        seek.append(self.times_box)

        self.progress = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.progress.add_css_class("player-seek")
        self.progress.set_draw_value(False)
        self.progress.set_sensitive(False)
        self.progress.connect("change-value", self._on_seek)
        seek.append(self.progress)
        self.append(seek)

        controls = Gtk.Box(spacing=4)
        self.controls_box = controls
        controls.set_halign(Gtk.Align.CENTER)
        self.shuffle_btn = Gtk.ToggleButton()
        self.shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self.shuffle_btn.set_tooltip_text("Aleatório")
        self.shuffle_btn.connect("toggled", lambda b: self._on_shuffle(b))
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
        self.append(controls)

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
        self.append(vol)

        self.player_box = self
        self._sync = True
        self.shuffle_btn.set_active(self.backend.shuffle)
        self._sync = False
        self._apply_repeat()
    def set_expanded(self, on):
        """Modo expandido: mostra os controles; recolhido: só o mini player."""
        if on == self._compact:
            return
        self._compact = on
        for widget in (
            self.seek_box,
            self.controls_box,
            self.vol_box,
            self.quick_tabs_box,
        ):
            widget.set_visible(not on)
        self.compact_play.set_visible(on)
        self.cover.set_size(40 if on else 64)
        self.expand_btn.set_icon_name("pan-up-symbolic" if on else "pan-down-symbolic")
        self.expand_btn.set_tooltip_text("Recolher" if on else "Expandir")

    def set_ticking(self, on: bool):
        """Liga/desliga o loop do player (o Popup chama no notify::visible)."""
        if on:
            if not self._tick_id:
                self._tick_id = GLib.timeout_add(0, self._tick_loop)
        elif self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0

    def _tick_loop(self):
        self._tick_id = 0
        self._tick()
        root = self.get_root()
        if root is None or not root.get_visible():
            return False
        # 500 ms tocando (ou arrastando a barra); 1 s parado
        atraso = 500 if (self.backend.snapshot.get("playing") or self._seeking) else 1000
        self._tick_id = GLib.timeout_add(atraso, self._tick_loop)
        return False

    def _tick(self):
        b = self.backend
        track = b.current
        if self._error_msg and time.monotonic() - self._error_ts >= 5:
            self._error_msg = ""
        if track:
            self.title_lbl.set_text(track.title)
            sub = self._error_msg or track.artist or track.album
            self.artist_lbl.set_text(sub)
            self.artist_lbl.set_visible(bool(sub))
            if self._cover_for != track.video_id:
                cached = self._cover_cache().load(f"cover-{track.video_id}.img")
                if cached or track.thumbnail:
                    # só avança quando há como obter a capa; sem thumbnail ainda
                    # (ex.: play_uri preenchendo), tenta de novo no próximo tick
                    self._cover_for = track.video_id
                    self.cover.clear()
                if cached:
                    self._set_cover(cached, track.video_id)
                elif track.thumbnail:
                    self.backend.fetch_bytes(
                        track.thumbnail,
                        lambda data, vid=track.video_id: self._set_cover(data, vid),
                    )
                else:
                    self.cover.clear()
            if track.video_id != self._progress_vid:
                # trocou de faixa: zera barra e tempos até o mpv informar
                self._progress_vid = track.video_id
                self._cancel_seek()
                self.progress.set_range(0, 1)
                self.progress.set_value(0)
                self.progress.set_sensitive(False)
                self.time_lbl.set_text("0:00")
                self.dur_lbl.set_text("0:00")
        else:
            self.title_lbl.set_text("Nada tocando")
            sub = self._error_msg or "Busque e toque"
            self.artist_lbl.set_text(sub)
            self.artist_lbl.set_visible(True)
            self._cover_for = None
            self.cover.clear()
            self._progress_vid = None
            self._cancel_seek()
            self.progress.set_range(0, 1)
            self.progress.set_value(0)
            self.progress.set_sensitive(False)
            self.time_lbl.set_text("0:00")
            self.dur_lbl.set_text("0:00")
        if track and b.duration > 0 and not self._seeking:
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
            self._sync = True
            self.shuffle_btn.set_active(b.shuffle)
            self._sync = False
        if track and track.video_id != self._like_pending:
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
        self.backend.cycle_repeat()
        self._apply_repeat()
        self._on_state_changed()

    def _apply_repeat(self):
        mode = self.backend.repeat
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

    def _on_shuffle(self, button):
        if getattr(self, "_sync", False):
            return
        self.backend.set_shuffle(button.get_active())
        self._on_state_changed()

    def _on_like(self, active):
        if getattr(self, "_sync", False):
            return
        track = self.backend.current
        if not track:
            return
        self._like_pending = track.video_id
        self.backend.set_like(
            track.video_id, active,
            done=lambda ok, vid=track.video_id: self._like_result(ok, active, vid))

    def _like_result(self, ok, wanted, vid=None):
        if self._like_pending == vid:
            self._like_pending = ""
        if ok:
            return
        self.show_error("Não consegui curtir (login?)")
        self._sync = True
        self.like_btn.set_active(not wanted)
        self._sync = False

    def _cover_cache(self):
        return DiskCoverCache(
            os.path.join(GLib.get_user_cache_dir(), "ytmtray"), "cover-*.img", 32
        )

    def _set_cover(self, data, video_id):
        # cache em disco e artUrl no MPRIS moram no Backend (independem do
        # popup aberto); aqui só exibe a capa do player. A guarda dupla cobre
        # o fetch antigo chegando depois da troca para uma faixa sem capa.
        current = self.backend.current
        if self._cover_for != video_id:
            return
        if current is None or current.video_id != video_id:
            return
        self.cover.set_bytes(data)
        self.backend._set_cover_data(video_id, data)

    def _cancel_seek(self):
        if self._seek_timer:
            GLib.source_remove(self._seek_timer)
            self._seek_timer = 0
        self._seeking = False

    def _on_seek(self, scale, scroll, value):
        if self.backend.duration > 0:
            self._seeking = True
            self.backend.seek(value)
            self.time_lbl.set_text(_fmt(value))
            if self._seek_timer:
                GLib.source_remove(self._seek_timer)
            self._seek_timer = GLib.timeout_add(500, self._clear_seeking)
        return False

    def _clear_seeking(self):
        self._seek_timer = 0
        self._seeking = False
        return False

    def show_error(self, msg):
        self._error_msg = _friendly_error(msg)[:100]
        self._error_ts = time.monotonic()
        self.artist_lbl.set_text(self._error_msg)
        self.artist_lbl.set_visible(True)

    # ---------- util ----------
