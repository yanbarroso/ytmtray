"""Player: capa, controles, progresso e estado da faixa."""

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
    """Topo do popup: capa, título e controles; embaixo, o progresso.

    Volume fica no menu compacto e no scroll do painel. Recebe o backend e
    callbacks explícitos; todo o estado do player
    mora aqui (ver R9).
    """

    def __init__(self, backend, *, on_open_tab, on_state_changed,
                 on_track_menu=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.backend = backend
        self._on_open_tab = on_open_tab
        self._on_state_changed = on_state_changed
        self._on_track_menu = on_track_menu
        self._track_pop = Gtk.Popover() if on_track_menu else None
        self._cover_for = None
        self._progress_vid = None
        self._seeking = False
        self._tick_id = 0
        self._sync = False
        self._error_msg = ""
        self._error_ts = 0.0
        self._like_pending = ""
        self._seek_timer = 0
        self._seek_pressed = False
        self._seek_value = None

        top = Gtk.Box(spacing=8)
        self.cover = CoverImage(size=48)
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

        self.like_btn = Gtk.ToggleButton()
        self.like_btn.set_icon_name("emblem-favorite-symbolic")
        self.like_btn.set_tooltip_text("Curtir no YouTube Music")
        self.like_btn.add_css_class("like-btn")
        self.like_btn.connect("toggled", lambda b: self._on_like(b.get_active()))
        self.prev_btn = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        self.prev_btn.set_tooltip_text("Anterior")
        self.prev_btn.connect("clicked", lambda *_: self.backend.previous())
        self.play_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.play_btn.set_tooltip_text("Tocar")
        self.play_btn.add_css_class("play-btn")
        self.play_btn.connect("clicked", lambda *_: self.backend.toggle())
        self.next_btn = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        self.next_btn.set_tooltip_text("Próxima")
        self.next_btn.connect("clicked", lambda *_: self.backend.next())
        controls = Gtk.Box(spacing=2)
        for btn in (self.like_btn, self.prev_btn, self.play_btn, self.next_btn):
            btn.add_css_class("circular")
            btn.set_valign(Gtk.Align.CENTER)
            btn.set_sensitive(False)
            if btn is self.play_btn:
                btn.set_size_request(38, 38)
            else:
                btn.add_css_class("flat")
                btn.set_size_request(32, 32)
            controls.append(btn)
        top.append(controls)

        self.append(top)

        # botão direito na capa/título: menu da faixa atual (mesmo ⋯ das linhas)
        if self._track_pop is not None:
            self._track_pop.set_parent(top)
            for w in (self.cover, texts):
                gesture = Gtk.GestureClick()
                gesture.set_button(3)
                gesture.connect("pressed", self._on_track_secondary)
                w.add_controller(gesture)

        # tempo atual, barra e duração na mesma linha
        seek = Gtk.Box(spacing=6)
        self.time_lbl = Gtk.Label(label="0:00")
        self.dur_lbl = Gtk.Label(label="0:00")
        for lab, align in ((self.time_lbl, 0), (self.dur_lbl, 1)):
            for css in ("dim", "caption", "numeric"):
                lab.add_css_class(css)
            # largura mínima: a barra não muda de tamanho a cada segundo
            lab.set_width_chars(4)
            lab.set_xalign(align)
        self.progress = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.progress.add_css_class("player-seek")
        self.progress.set_draw_value(False)
        self.progress.set_hexpand(True)
        self.progress.set_sensitive(False)
        self.progress.connect("change-value", self._on_seek)
        # a Scale não avisa quando o arraste termina: observa os eventos crus
        presses = Gtk.EventControllerLegacy()
        presses.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        presses.connect("event", self._on_seek_event)
        self.progress.add_controller(presses)
        seek.append(self.time_lbl)
        seek.append(self.progress)
        seek.append(self.dur_lbl)
        self.append(seek)

        # ainda sem lugar na janela: entram no cabeçalho da Fila (etapa 4 do
        # plano em docs/plano-ui-popup); até lá, ficam no menu compacto
        self.shuffle_btn = Gtk.ToggleButton()
        self.shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self.shuffle_btn.set_tooltip_text("Aleatório")
        self.shuffle_btn.add_css_class("toggle-accent")
        self.shuffle_btn.connect("toggled", lambda b: self._on_shuffle(b))
        self.repeat_btn = Gtk.Button.new_from_icon_name("media-playlist-repeat-symbolic")
        self.repeat_btn.set_tooltip_text("Repetir: desligado")
        self.repeat_btn.connect("clicked", lambda *_: self._on_repeat())

        self._sync = True
        self.shuffle_btn.set_active(self.backend.shuffle)
        self._sync = False
        self._apply_repeat()

    def _on_track_secondary(self, gesture, _n, x, y):
        track = self.backend.current
        if track is None or self._on_track_menu is None:
            return
        pop = self._track_pop
        pop.set_child(self._on_track_menu(track, pop))
        # popup_at_pointer não existe neste binding: aponta via retângulo
        parent = pop.get_parent()
        origin = gesture.get_widget()
        if parent is not None and origin is not None:
            translated = parent.translate_coordinates(origin, int(x), int(y))
            if translated is not None:
                rect = Gdk.Rectangle()
                rect.x, rect.y = translated
                rect.width = rect.height = 1
                pop.set_pointing_to(rect)
        pop.popup()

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
        for btn in (self.like_btn, self.prev_btn, self.play_btn, self.next_btn):
            btn.set_sensitive(track is not None)
        if self._error_msg and time.monotonic() - self._error_ts >= 5:
            self._error_msg = ""
        if track:
            self.title_lbl.set_text(track.title)
            self.title_lbl.set_tooltip_text(track.title)
            sub = self._error_msg or track.artist or track.album
            self.artist_lbl.set_text(sub)
            self.artist_lbl.set_tooltip_text(sub)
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
            self.title_lbl.set_tooltip_text(None)
            self._show_liked(False)
            sub = self._error_msg or "Busque e toque"
            self.artist_lbl.set_text(sub)
            self.artist_lbl.set_tooltip_text(sub)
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
        playing = b.playing
        icon = "media-playback-pause-symbolic" if playing else "media-playback-start-symbolic"
        if self.play_btn.get_icon_name() != icon:
            self.play_btn.set_icon_name(icon)
            self.play_btn.set_tooltip_text("Pausar" if playing else "Tocar")
        if self.shuffle_btn.get_active() != b.shuffle:
            self._sync = True
            self.shuffle_btn.set_active(b.shuffle)
            self._sync = False
        if b.repeat != self._repeat_shown:
            self._apply_repeat()
        if track and track.video_id != self._like_pending:
            self._show_liked(b.is_liked(track.video_id))
        return True

    def _show_liked(self, liked):
        """Reflete o estado sem disparar uma curtida."""
        if liked != self.like_btn.get_active():
            self._sync = True
            self.like_btn.set_active(liked)
            self._sync = False

    def _on_repeat(self):
        self.backend.cycle_repeat()
        self._apply_repeat()
        self._on_state_changed()

    def _apply_repeat(self):
        mode = self.backend.repeat
        self._repeat_shown = mode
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
        self._show_liked(not wanted)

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
        self._seek_pressed = False
        self._seek_value = None

    def _on_seek(self, scale, scroll, value):
        """Só mostra o tempo; o seek sai em `_commit_seek`, uma vez."""
        if not scale.get_sensitive():
            return False
        self._seeking = True
        self._seek_value = min(max(value, 0.0), scale.get_adjustment().get_upper())
        self.time_lbl.set_text(_fmt(self._seek_value))
        if self._seek_pressed:
            # um seek anterior não pode liberar a barra no meio deste arraste
            if self._seek_timer:
                GLib.source_remove(self._seek_timer)
                self._seek_timer = 0
        else:
            # teclado e roda não têm "soltar": espera a sequência parar
            self._schedule_seek(250, self._commit_seek)
        return False

    def _on_seek_event(self, controller, _event):
        # o PyGObject entrega None no argumento do sinal; o controlador tem o evento
        event = controller.get_current_event()
        if event is None:
            return False
        kind = event.get_event_type()
        if kind in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.TOUCH_BEGIN):
            self._seek_pressed = True
        elif kind in (
            Gdk.EventType.BUTTON_RELEASE,
            Gdk.EventType.TOUCH_END,
            Gdk.EventType.TOUCH_CANCEL,
        ):
            self._seek_pressed = False
            self._commit_seek()
        return False

    def _schedule_seek(self, delay, callback):
        if self._seek_timer:
            GLib.source_remove(self._seek_timer)
        self._seek_timer = GLib.timeout_add(delay, callback)

    def _commit_seek(self):
        value, self._seek_value = self._seek_value, None
        if value is None:
            return False
        self.backend.seek(value)
        # segura a barra até o mpv informar a posição nova
        self._schedule_seek(500, self._clear_seeking)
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
