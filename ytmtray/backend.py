"""Backend: ytmusicapi (busca, playlists) + mpv (audio e fila).

Nada aqui bloqueia a UI: rede e mpv rodam em threads e o resultado volta
para a thread principal por GObject signals (que o GTK já despacha no loop).
"""

from __future__ import annotations

import os
import random
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields

from gi.repository import GLib, GObject

from .core.mixer import StreamVolume
from .core.streams import StreamResolver, _ytdlp_path
from .core.ytm import Track, YtmLibrary
from .storage import (
    BROWSER_JSON,
    DiskCoverCache,
    read_json_dict,
    write_json_atomic,
)
from .storage import CONFIG_DIR as CONFIG_DIR


def _log_tech(context: str, exc: Exception):
    detail = " ".join(f"{type(exc).__name__}: {exc}".split())
    print(f"ytmtray: {context}: {detail[:200]}", file=sys.stderr)


def _track_from_dict(data) -> Track | None:
    """Faixa salva em disco; `None` se faltar algo ou o tipo não bater."""
    if not isinstance(data, dict):
        return None
    values = {}
    for field in fields(Track):
        value = data.get(field.name, "" if field.name != "duration" else 0)
        # bool é int em Python, mas não é duração
        kind = int if field.name == "duration" else str
        if not isinstance(value, kind) or isinstance(value, bool):
            return None
        values[field.name] = value
    if not values["video_id"] or not values["title"]:
        return None
    return Track(**values)


class Backend(GObject.Object):
    __gsignals__ = {
        "queue-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__()
        self.queue: list[Track] = []
        self.index = -1
        self._mpv = None
        # rede leve (capas, listas) x trabalho com ytmusicapi/yt-dlp; evita
        # abrir dezenas de threads por renderização de lista
        self._io_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ytm-io")
        self._work_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ytm-work")
        self._stream_pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="ytm-stream"
        )
        # play do usuário não espera prefetch na fila do _stream_pool
        self._play_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="ytm-play"
        )
        # url -> callbacks esperando o mesmo download em voo
        self._bytes_inflight: dict[str, list] = {}
        self._bytes_lock = threading.Lock()
        # faixas cujo stream já foi re-resolvido uma vez após erro
        self._retried: set[str] = set()
        # faixas que falharam ao resolver nesta fila (pula indisponível)
        self._unplayable: set[str] = set()
        # callback opcional (mpris) para emitir PropertiesChanged
        self.mpris_hook = None
        # video_id cuja capa já foi pedida (independe da visibilidade do popup)
        self._cover_vid = ""
        self._mixer = StreamVolume(70)
        self._mixer.start()
        # resolução de streams (yt-dlp): estado mora no colaborador; aqui só
        # delegação para manter a API que a UI e os testes usam
        self.streams = StreamResolver(
            on_error=lambda msg: GLib.idle_add(self.emit, "error", msg),
            pool=self._stream_pool,
        )
        self._generation = 0
        self.repeat = "off"
        self.shuffle = False
        # só o daemon grava repetir, aleatório e a última faixa
        # (ver restore_player_state)
        self._player_state_file = None
        self._last_track: dict | None = None
        self._last_volume = 70
        self._liked: set[str] = set()
        # cliente do YouTube Music: busca, playlists e paginação vivem no
        # colaborador (ver R8); aqui fica a fachada que a UI e os testes usam
        self.ytm = YtmLibrary(
            browser_json=BROWSER_JSON,
            run_async=self._async,
            on_error=lambda msg: GLib.idle_add(self.emit, "error", msg),
        )
        # cache para a thread do MPRIS (evita tocar no mpv fora da thread principal)
        self.snapshot = {
            "title": "",
            "artist": "",
            "album": "",
            "video_id": "",
            "duration": 0.0,
            "position": 0.0,
            "playing": False,
            "art": "",
        }

    # ---------- estado salvo: repetir, aleatório e última faixa ----------

    def restore_player_state(self, path: str, legacy: str | None = None):
        """Restaura repetir, aleatório e a última faixa; passa a gravá-los em `path`.

        A faixa volta pausada e no início: o stream só é resolvido no play.
        Só o daemon chama: ele é o dono desse estado, que muda pelo popup,
        pelo MPRIS ou pela extensão. `legacy` é o state.json antigo do popup.
        """
        data = read_json_dict(path)
        if data is None and legacy:
            data = read_json_dict(legacy)
        data = data or {}
        if data.get("repeat") in ("off", "all", "one"):
            self.repeat = data["repeat"]
        self.shuffle = bool(data.get("shuffle"))
        self._player_state_file = path
        track = _track_from_dict(data.get("track"))
        if track is not None and not self.queue:
            self._last_track = asdict(track)
            self.queue = [track]
            self.index = 0
            # o MPRIS sobe depois: já encontra a faixa
            self.update_snapshot()

    def _save_player_state(self):
        if not self._player_state_file:
            return
        data = {"repeat": self.repeat, "shuffle": self.shuffle}
        if self._last_track:
            data["track"] = self._last_track
        try:
            write_json_atomic(self._player_state_file, data)
        except OSError as exc:
            _log_tech("player-state", exc)

    def _remember_track(self):
        """Grava a faixa que está tocando, se mudou; esvaziar a fila não a apaga."""
        if not self._player_state_file or not self.snapshot["playing"]:
            return
        track = self.current
        data = asdict(track) if track else None
        if data and data != self._last_track:
            self._last_track = data
            self._save_player_state()

    def _options_changed(self):
        """Repetir/aleatório mudou: grava e avisa o MPRIS."""
        self._save_player_state()
        if self.mpris_hook:
            self.mpris_hook("options")

    def update_snapshot(self):
        track = self.current
        prev = self.snapshot.copy()
        vid = track.video_id if track else ""
        self.snapshot.update(
            title=track.title if track else "",
            artist=track.artist if track else "",
            album=track.album if track else "",
            video_id=vid,
            duration=self.duration,
            position=self.time_pos,
            playing=self.playing,
        )
        self._remember_track()
        cover_changed = vid != self._cover_vid
        if cover_changed:
            self._cover_vid = vid
            # capa da faixa anterior não vale para a nova
            self.snapshot["art"] = ""
            self._fetch_cover(track)
        if not self.mpris_hook:
            return
        if prev["playing"] != self.snapshot["playing"]:
            self.mpris_hook("playback")
        if cover_changed or any(
            prev[key] != self.snapshot[key]
            for key in ("title", "artist", "album", "video_id", "duration")
        ):
            self.mpris_hook("title")
        # cobre também o slider do sistema (Gvc), que não passa pelo setter
        vol = self.volume
        if vol != self._last_volume:
            self._last_volume = vol
            self.mpris_hook("volume")

    def _cover_cache(self) -> DiskCoverCache:
        return DiskCoverCache(
            os.path.join(GLib.get_user_cache_dir(), "ytmtray"), "cover-*.img", 32
        )

    def _fetch_cover(self, track: Track | None):
        """Busca a capa da faixa atual mesmo com o popup fechado."""
        if track is None or not track.thumbnail:
            return
        vid = track.video_id
        cached = self._cover_cache().load(f"cover-{vid}.img")
        if cached:
            self._set_cover_data(vid, cached)
            return
        self.fetch_bytes(track.thumbnail, lambda data, v=vid: self._set_cover_data(v, data))

    def _set_cover_data(self, video_id: str, data: bytes):
        track = self.current
        if track is None or track.video_id != video_id:
            return
        path = self._cover_cache().store(f"cover-{video_id}.img", data)
        if path is not None:
            uri = (
                GLib.filename_to_uri(path, None)
                if hasattr(GLib, "filename_to_uri")
                else "file://" + path
            )
            self.set_art(uri)

    def set_art(self, path: str):
        if self.snapshot.get("art") == path:
            return
        self.snapshot["art"] = path
        if self.mpris_hook:
            self.mpris_hook("title")

    # ---------- ytmusicapi (colaborador em ytmtray.core.ytm) ----------

    @property
    def auth(self) -> bool:
        return self.ytm.auth

    @auth.setter
    def auth(self, value: bool):
        self.ytm.auth = value

    def search_all(self, query: str, done):
        """Busca geral: devolve (músicas, artistas, álbuns, playlists)."""
        self.ytm.search_all(query, done)

    def search_filter(self, query: str, kind: str, done):
        """Busca de uma categoria só (chips da aba Buscar)."""
        self.ytm.search_filter(query, kind, done)

    def artist_tracks(self, channel_id, done):
        self.ytm.artist_tracks(channel_id, done)

    def album_tracks(self, browse_id, done):
        self.ytm.album_tracks(browse_id, done)

    def check_auth(self, done):
        """Valida o browser.json de verdade (get_account_menu), não só o arquivo."""
        self.ytm.check_auth(done)

    def playlists_cached(self) -> list[dict]:
        """Lista salva em ~/.cache/ytmtray/playlists.json, sem rede."""
        return self.ytm.playlists_cached()

    def refresh_playlists(self, done):
        """Busca as playlists da biblioteca, grava o cache e chama done(lista)."""
        self.ytm.refresh_playlists(done)

    def playlist_page(self, playlist_id, offset, limit, done):
        """Página incremental de uma playlist, sem baixar a playlist inteira."""
        self.ytm.playlist_page(playlist_id, offset, limit, done)

    def prefetch_playlist(self, pid: str, *, priority: bool = False):
        self.ytm.prefetch_playlist(pid, priority=priority)

    def abort_prefetch(self):
        """Abrir uma playlist manda: para a fila e o carregamento em curso."""
        self.ytm.abort_prefetch()

    def cancel_prefetch(self):
        """Saiu da aba Playlists: mata o carregamento e solta a memória."""
        self.ytm.cancel_prefetch()

    def playlist_cached_tracks(self, pid: str) -> list | None:
        """Faixas do cache de sessão, se a playlist inteira já foi baixada."""
        return self.ytm.playlist_cached_tracks(pid)

    def pin_playlist(self, pid: str | None):
        """Playlist aberta no detalhe fica protegida do despejo do LRU."""
        self.ytm.pin_playlist(pid)


    def _async(self, fn, *args, done=None, pool: str = "work"):
        def run():
            try:
                result = fn(*args)
            except Exception as exc:  # rede, parse, auth expirada
                _log_tech("falha em operação assíncrona", exc)
                GLib.idle_add(self.emit, "error", "Não consegui concluir a ação")
                if done:
                    GLib.idle_add(done, None)
                return
            if done:
                GLib.idle_add(done, result)

        executor = self._io_pool if pool == "io" else self._work_pool
        executor.submit(run)

    def play_radio(self, track: Track):
        """Toca a faixa e monta a fila com as sugestões do YouTube Music."""
        self._unplayable.clear()
        self._retried.clear()
        self.queue = [track]
        self.index = 0
        self._play_and_emit(0)

        def work():
            return self.ytm.watch_playlist_tracks(track.video_id)

        def apply(tracks):
            if not tracks:
                return
            # enquanto a rádio resolvia o usuário pode ter trocado de faixa ou
            # mudado a fila: só anexa as sugestões novas, sem substituir a
            # lista nem mexer no índice
            if not self.queue or self.index != 0:
                return
            if self.queue[0].video_id != track.video_id:
                return
            conhecidos = {t.video_id for t in self.queue}
            novas = [t for t in tracks if t.video_id not in conhecidos]
            if not novas:
                return
            self.queue.extend(novas)
            self.emit("queue-changed")
            self.prefetch(self.queue[self.index + 1 : self.index + 3])

        self._async(work, done=apply)

    def play_tracks(self, tracks, shuffle: bool = False):
        if not tracks:
            return
        # ⇄ liga o modo aleatório; "Tocar" não desliga o toggle
        start = 0
        if shuffle:
            if not self.shuffle:
                self.shuffle = True
                self._options_changed()
            start = random.randrange(len(tracks))
        self.set_queue(tracks, start)

    def fetch_bytes(self, url: str, done):
        if not url:
            return
        with self._bytes_lock:
            callbacks = self._bytes_inflight.get(url)
            if callbacks is not None:
                if done:
                    callbacks.append(done)
                return
            self._bytes_inflight[url] = [done] if done else []

        def run():
            import urllib.request

            try:
                with urllib.request.urlopen(url, timeout=15) as resp:
                    data = resp.read()
            except Exception as exc:
                with self._bytes_lock:
                    self._bytes_inflight.pop(url, None)
                _log_tech("falha ao carregar imagem", exc)
                return
            with self._bytes_lock:
                callbacks = self._bytes_inflight.pop(url, [])
            for cb in callbacks:
                GLib.idle_add(cb, data)

        self._io_pool.submit(run)

    # ---------- mpv ----------

    @property
    def mpv(self):
        if self._mpv is None:
            import mpv

            self._mpv = mpv.MPV(
                ytdl=True,
                video=False,
                audio_display="no",
                idle=True,
                ytdl_format="bestaudio/best",
                cache="yes",
                demuxer_max_bytes=10_000_000,
                demuxer_max_back_bytes=3_000_000,
                demuxer_readahead_secs=5,
                volume=100 if self._mixer.ok else self._mixer.value,
                audio_client_name="ytmtray",
                # YouTube exige PO token: o yt-dlp do venv tem o plugin
                # bgutil-ytdlp-pot-provider; o do PATH (apt) não tem.
                script_opts=f"ytdl_hook-ytdl_path={_ytdlp_path()}",
            )
            self._mpv.event_callback("end-file")(self._on_end_file)
        return self._mpv

    # estado lido pela UI
    @property
    def playing(self) -> bool:
        return bool(
            self._mpv
            and not getattr(self._mpv, "idle_active", False)
            and not self._mpv.pause
            and self.current_index >= 0
        )

    @property
    def paused(self) -> bool:
        if self._mpv is None:
            # faixa restaurada: o mpv só nasce no primeiro play
            return self.current is not None
        return bool(self._mpv.pause)

    @property
    def time_pos(self) -> float:
        return float(self._mpv.time_pos or 0.0) if self._mpv else 0.0

    @property
    def duration(self) -> float:
        return float(self._mpv.duration or 0.0) if self._mpv else 0.0

    @property
    def current_index(self) -> int:
        return self.index

    @property
    def current(self) -> Track | None:
        i = self.current_index
        return self.queue[i] if 0 <= i < len(self.queue) else None

    @property
    def volume(self) -> int:
        return self._mixer.value

    @volume.setter
    def volume(self, value: int):
        value = max(0, min(100, int(value)))
        changed = value != self._mixer.value
        self._mixer.value = value
        # sem Gvc o mpv precisa atenuar
        if self._mpv and not self._mixer.ok:
            self._mpv.volume = value
        if changed:
            self._last_volume = value
            if self.mpris_hook:
                self.mpris_hook("volume")

    # comandos
    def play_now(self, track: Track):
        self._unplayable.clear()
        self._retried.clear()
        self.queue = [track]
        self.index = 0
        self._play_and_emit(0)

    def set_queue(self, tracks: list[Track], start: int = 0):
        if not tracks:
            self.clear_queue()
            return
        self.queue = list(tracks)
        self._unplayable.clear()
        self._retried.clear()
        start = max(0, min(start, len(tracks) - 1))
        if self.shuffle and len(tracks) > 1:
            start = self._shuffle_from(start)
        self.index = start
        self._play_and_emit(self.index)

    def _shuffle_from(self, start: int) -> int:
        """Nova fila: a faixa escolhida vira a primeira e o resto vem embaralhado."""
        atual = self.queue[start]
        resto = [t for i, t in enumerate(self.queue) if i != start]
        random.shuffle(resto)
        self.queue = [atual] + resto
        return 0

    def enqueue(self, track: Track):
        if not self.queue:
            self.play_now(track)
            return
        self.queue.append(track)
        self.emit("queue-changed")
        self.prefetch(self.queue[self.index + 1 : self.index + 3])

    def remove(self, index: int):
        if not (0 <= index < len(self.queue)):
            return
        was_current = index == self.index
        self.queue.pop(index)
        if index < self.index:
            self.index -= 1
        elif was_current:
            self.index = min(index, len(self.queue) - 1)
        try:
            if was_current:
                if self.queue:
                    self._play_index(self.index)
                else:
                    # nada mais na fila: invalida resolve em voo e para a faixa removida
                    self._generation += 1
                    self.index = -1
                    if self._mpv:
                        try:
                            self._mpv.command("stop")
                        except Exception:
                            pass
        finally:
            self.emit("queue-changed")

    def move(self, src: int, dst: int):
        n = len(self.queue)
        if not (0 <= src < n and 0 <= dst < n) or src == dst:
            return
        track = self.queue.pop(src)
        self.queue.insert(dst, track)
        if src == self.index:
            self.index = dst
        elif src < self.index <= dst:
            self.index -= 1
        elif dst <= self.index < src:
            self.index += 1
        self.emit("queue-changed")

    def play_uri(self, uri: str):
        """MPRIS OpenUri: toca um link do YouTube Music."""
        import urllib.parse as up

        try:
            qs = up.parse_qs(up.urlparse(uri).query)
            vid = (qs.get("v") or [""])[0]
        except Exception:
            vid = ""
        if not vid:
            return
        track = Track(video_id=vid, title=vid)
        self.play_now(track)

        def fill():
            try:
                info = self.ytm.get_song(vid)
                details = info.get("videoDetails") or {}
                title = details.get("title") or info.get("title") or vid
                author = details.get("author") or ""
                thumbs = (details.get("thumbnail") or {}).get("thumbnails") or []
                thumbnail = thumbs[-1].get("url", "") if thumbs else ""
                names = [a.get("name", "") for a in info.get("artists") or []]
                artist = ", ".join(n for n in names if n) or author
            except Exception as exc:
                _log_tech("falha ao preencher faixa de URI", exc)
                return

            def apply():
                track.title = title
                track.thumbnail = thumbnail
                track.artist = artist
                # a faixa nasceu sem thumbnail; com ela, o próximo snapshot
                # busca a capa (o _cover_vid já foi marcado na troca)
                current = self.current
                if track.thumbnail and current is not None and current.video_id == track.video_id:
                    self._cover_vid = ""
                self.emit("queue-changed")
                return False

            GLib.idle_add(apply)

        self._work_pool.submit(fill)

    def stop(self):
        """MPRIS Stop: pausa e volta ao início, sem alternar estado."""
        if self._mpv:
            self._mpv.pause = True
            try:
                self._mpv.time_pos = 0
            except Exception:
                pass

    def toggle(self):
        if self._mpv:
            if self._mpv.pause is None:
                # nenhum arquivo carregado ainda: toca a faixa atual
                self._mpv.pause = False
                if self.current_index >= 0:
                    self._play_index(self.current_index)
            else:
                self._mpv.pause = not self._mpv.pause
        elif self.current is not None:
            self._play_index(self.current_index)

    def next(self):
        idx = self._next_index(wrap=False)
        if idx is not None:
            self.index = idx
            self._play_and_emit(self.index)

    def _next_index(self, wrap: bool):
        n = len(self.queue)
        if n == 0:
            return None
        if self.index + 1 < n:
            return self.index + 1
        # aleatório segue a ordem da fila embaralhada; no fim, recomeça
        return 0 if (wrap or self.shuffle) else None

    def previous(self):
        if self.index > 0:
            self.index -= 1
            self._play_and_emit(self.index)

    def set_repeat(self, mode: str):
        if mode in ("off", "all", "one") and mode != self.repeat:
            self.repeat = mode
            self._options_changed()
            # o popup guarda o estado em cache e o renova neste sinal
            self.emit("queue-changed")

    def cycle_repeat(self) -> str:
        self.set_repeat({"off": "all", "all": "one", "one": "off"}[self.repeat])
        return self.repeat

    def set_shuffle(self, on: bool):
        on = bool(on)
        if on == self.shuffle:
            return
        self.shuffle = on
        self._options_changed()
        if on and len(self.queue) > 1 and self.index >= 0:
            # vira uma fila nova: a faixa atual toca primeiro, o resto segue
            self.index = self._shuffle_from(self.index)
            self.prefetch(self.queue[1:3])
        self.emit("queue-changed")

    def clear_queue(self):
        self._generation += 1
        self.queue = []
        self.index = -1
        self._unplayable.clear()
        self._retried.clear()
        if self._mpv:
            try:
                self._mpv.command("stop")
            except Exception:
                pass
        self.emit("queue-changed")

    @property
    def queue_duration(self) -> int:
        return sum(t.duration for t in self.queue)

    def insert_next(self, track: Track):
        if not self.queue:
            self.play_now(track)
            return
        self.queue.insert(self.index + 1, track)
        self.emit("queue-changed")
        self.prefetch(self.queue[self.index + 1 : self.index + 3])

    def add_to_playlist(self, playlist_id: str, video_id: str, done=None):
        def work():
            return self.ytm.add_playlist_items(playlist_id, [video_id])

        self._async(work, done=done)

    def play_next(self, index: int):
        """Move a faixa para logo depois da atual."""
        if not (0 <= index < len(self.queue)) or index == self.index:
            return
        dst = min(self.index + 1, len(self.queue) - 1)
        if index < dst and self.index != len(self.queue) - 1:
            dst -= 1
        self.move(index, dst)

    def set_like(self, video_id: str, on: bool, done=None):
        if not video_id:
            return

        def work():
            self.ytm.rate_song(video_id, on)
            if on:
                self._liked.add(video_id)
            else:
                self._liked.discard(video_id)
            return True

        def run():
            ok = False
            try:
                ok = work()
            except Exception as exc:
                _log_tech("falha ao curtir", exc)
                if done is None:
                    GLib.idle_add(self.emit, "error", "Não consegui curtir (login?)")
            if done:
                GLib.idle_add(done, ok)

        self._work_pool.submit(run)

    def is_liked(self, video_id: str) -> bool:
        return video_id in self._liked

    _MPV_END_REASONS = {
        0: "eof",
        1: "restarted",
        2: "stop",
        3: "quit",
        4: "error",
        5: "redirect",
    }

    @classmethod
    def _end_file_reason(cls, event) -> str | None:
        """Extrai o motivo de end-file (MpvEvent ctypes do python-mpv ou dict)."""
        if isinstance(event, dict):
            reason = event.get("reason")
            if isinstance(reason, bytes):
                return reason.decode("utf-8", "ignore")
            if isinstance(reason, int):
                return cls._MPV_END_REASONS.get(reason)
            return reason
        data = getattr(event, "data", None)
        reason = getattr(data, "reason", None)
        if isinstance(reason, int):
            return cls._MPV_END_REASONS.get(reason)
        return None

    def _on_end_file(self, event):
        reason = self._end_file_reason(event)
        gen = self._generation
        if reason == "error":
            # URL do cache pode ter expirado/403: descarta e resolve de novo
            GLib.idle_add(self._retry_stream, gen)
            return
        if reason != "eof":
            return

        def advance():
            if gen != self._generation:
                return False
            track = self.current
            if track is None:
                return False
            # tocou até o fim: uma falha futura merece nova tentativa
            self._retried.discard(track.video_id)
            if self.repeat == "one":
                self._play_index(self.index)
                return False
            idx = self._next_index(wrap=self.repeat == "all")
            if idx is None:
                return False
            self.index = idx
            self._play_and_emit(self.index)
            return False

        GLib.idle_add(advance)

    def _retry_stream(self, gen=None):
        if gen is not None and gen != self._generation:
            return False
        track = self.current
        if track is None:
            return False
        if track.video_id in self._retried:
            self._skip_unplayable(track)
            return False
        self._retried.add(track.video_id)
        self.streams.evict(track.video_id)
        self._play_index(self.index)
        return False

    def seek(self, seconds: float):
        if self._mpv:
            self._mpv.time_pos = max(0.0, seconds)
            if self.mpris_hook:
                self.mpris_hook("seek", int(max(0.0, seconds) * 1_000_000))

    # ---------- resolução de stream (yt-dlp) em background ----------
    # Estado e lógica moram em ytmtray.core.streams; aqui só delegação para
    # manter a API que a UI e os testes usam.

    _STREAM_TTL = StreamResolver._STREAM_TTL
    _STREAM_MAX = StreamResolver._STREAM_MAX

    @property
    def _streams(self):
        return self.streams._streams

    def _store_stream(self, video_id: str, result):
        self.streams.store(video_id, result)

    def _cached_stream(self, video_id: str):
        return self.streams.cached(video_id)

    def _resolve_cached(self, track: Track, *, notify: bool = True) -> tuple[str, str] | None:
        return self.streams.resolve_cached(track, notify=notify)

    def prefetch(self, tracks):
        """Resolve URLs em background para tocar sem espera."""
        gen = self._generation
        self.streams.prefetch(tracks, allow=lambda: gen == self._generation, token=gen)

    def _play_and_emit(self, index: int):
        """Toca e avisa a fila; o aviso sai mesmo se tocar falhar."""
        try:
            self._play_index(index)
        finally:
            self.emit("queue-changed")

    def _play_index(self, index: int):
        if not (0 <= index < len(self.queue)):
            return
        track = self.queue[index]
        self._generation += 1
        generation = self._generation

        cached = self._cached_stream(track.video_id)
        if cached:
            self._start_stream(cached, track)
            self.prefetch(self.queue[index + 1 : index + 3])
            return

        # interrompe a faixa anterior na hora em vez de deixá-la tocando
        # enquanto o yt-dlp resolve a nova URL
        if self._mpv:
            try:
                self._mpv.command("stop")
            except Exception:
                pass

        def work():
            if generation != self._generation:
                return
            result = self._resolve_cached(track, notify=False)

            def apply():
                if generation == self._generation:
                    if result:
                        self._start_stream(result, track)
                        self.prefetch(self.queue[self.index + 1 : self.index + 3])
                    else:
                        self._skip_unplayable(track)
                return False

            GLib.idle_add(apply)

        self._play_pool.submit(work)

    def _skip_unplayable(self, track: Track):
        """Faixa indisponível não trava a fila: pula para a próxima que toca."""
        self._unplayable.add(track.video_id)
        n = len(self.queue)
        wrap = self.shuffle or self.repeat == "all"
        idx = self.index
        for _ in range(n):
            if idx + 1 < n:
                idx += 1
            elif wrap:
                idx = 0
            else:
                break
            if self.queue[idx].video_id not in self._unplayable:
                self.index = idx
                self._play_and_emit(idx)
                return
        self._unplayable.clear()
        self.emit("error", "Não consegui tocar esta faixa")

    def _start_stream(self, stream, track: Track):
        url, user_agent = stream
        self.mpv.http_header_fields = f"User-Agent: {user_agent}" if user_agent else ""
        self.mpv.loadfile(url, "replace")
        self.mpv.pause = False

    def close(self):
        """Encerra mpv e pools sem esperar tarefas em voo."""
        if self._mpv is not None:
            try:
                self._mpv.terminate()
            except Exception:
                pass
        for pool in (self._io_pool, self._work_pool, self._stream_pool, self._play_pool):
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
