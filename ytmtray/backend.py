"""Backend: ytmusicapi (busca, playlists) + mpv (audio e fila).

Nada aqui bloqueia a UI: rede e mpv rodam em threads e o resultado volta
para a thread principal por GObject signals (que o GTK já despacha no loop).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass

from gi.repository import GLib, GObject

CONFIG_DIR = os.path.expanduser(
    os.environ.get("YTMTRAY_CONFIG", "~/.config/ytmtray")
)
BROWSER_JSON = os.path.join(CONFIG_DIR, "browser.json")
CACHE_DIR = os.path.expanduser(os.environ.get("YTMTRAY_CACHE", "~/.cache/ytmtray"))
PLAYLISTS_CACHE = os.path.join(CACHE_DIR, "playlists.json")


def _ytdlp_path() -> str:
    """yt-dlp do venv (com plugin de PO token) ou o do PATH."""
    candidate = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
    return candidate if os.path.exists(candidate) else "yt-dlp"


@dataclass
class Track:
    video_id: str
    title: str
    artist: str = ""
    album: str = ""
    duration: int = 0
    thumbnail: str = ""
    artist_id: str = ""
    album_id: str = ""

    @property
    def url(self) -> str:
        return f"https://music.youtube.com/watch?v={self.video_id}"


_LIKED_TITLES = {"liked music", "músicas curtidas"}


def _largest_thumb(thumbs) -> str:
    if isinstance(thumbs, str):
        return thumbs
    if not isinstance(thumbs, list):
        return ""
    valid = [t for t in thumbs if isinstance(t, dict) and t.get("url")]
    if not valid:
        return ""
    return max(valid, key=lambda t: int(t.get("width") or 0)).get("url", "")


def _playlist_info(item: dict) -> dict:
    """Converte um item de get_library_playlists no dict da aba Playlists."""
    pid = item.get("playlistId") or item.get("id") or ""
    title = item.get("title") or "?"
    digits = "".join(ch for ch in str(item.get("count") or "") if ch.isdigit())
    count = int(digits) if digits else 0
    return {
        "id": pid,
        "title": title,
        "count": count,
        "cover": _largest_thumb(item.get("thumbnails")),
        "updated": item.get("updated") or "",
        "liked": pid in ("LM", "VLLM") or title.strip().casefold() in _LIKED_TITLES,
    }


def _track_from_api(item: dict) -> Track:
    artists = item.get("artists") or []
    artist = ", ".join(a.get("name", "") for a in artists if isinstance(a, dict))
    artist_id = next(
        (a.get("id") for a in artists if isinstance(a, dict) and a.get("id")), ""
    )
    album = item.get("album")
    album_name = album.get("name", "") if isinstance(album, dict) else (album or "")
    album_id = album.get("id", "") if isinstance(album, dict) else ""
    # itens da rádio (get_watch_playlist) usam "thumbnail" (lista ou string)
    thumbs = item.get("thumbnails") or item.get("thumbnail") or []
    if isinstance(thumbs, str):
        thumb = thumbs
    else:
        thumb = thumbs[-1].get("url", "") if thumbs else ""
    return Track(
        video_id=item.get("videoId", ""),
        title=item.get("title", "?"),
        artist=artist,
        album=album_name,
        duration=int(item.get("duration_seconds") or 0),
        thumbnail=thumb,
        artist_id=artist_id,
        album_id=album_id,
    )


class _StreamVolume:
    """Volume do app no PipeWire: o mesmo slider de Configurações > Som.

    O mpv fica em 100% e quem atenua é o stream. Assim o slider do popup, o
    scroll no ícone, o MPRIS e o slider por aplicativo do sistema são um só.
    """

    def __init__(self, initial: int = 70):
        self._mc = None
        self._stream = None
        self.ok = False
        self._vol = max(0, min(100, int(initial)))

    @property
    def has_stream(self) -> bool:
        return self._stream is not None

    def start(self):
        """Chamar da thread principal, com o loop GLib já rodando."""
        try:
            import ctypes

            import gi

            # Gvc é a lib do shell (não está no GI path padrão)
            ctypes.CDLL(
                "/usr/lib/gnome-shell/libgvc.so", mode=ctypes.RTLD_GLOBAL
            )
            gi.require_version("GIRepository", "3.0")
            from gi.repository import GIRepository

            GIRepository.Repository.dup_default().prepend_search_path(
                "/usr/lib/gnome-shell"
            )
            gi.require_version("Gvc", "1.0")
            from gi.repository import Gvc
        except Exception:
            return False

        self._Gvc = Gvc
        self._mc = Gvc.MixerControl(name="ytmtray")
        self._mc.connect("state-changed", self._on_state)
        self._mc.connect(
            "stream-added",
            lambda _c, sid: self._adopt(self._mc.lookup_stream_id(sid)),
        )
        self._mc.connect("stream-removed", self._on_removed)
        self._mc.open()
        self.ok = True
        return True

    def _on_state(self, _mc, _state):
        if self._mc.get_state() == self._Gvc.MixerControlState.READY:
            for stream in self._mc.get_sink_inputs():
                self._adopt(stream)

    def _on_removed(self, _mc, sid):
        if self._stream and self._stream.get_id() == sid:
            self._stream = None

    def _adopt(self, stream):
        if not stream or stream.get_application_id() != "ytmtray":
            return
        if stream is self._stream:
            return
        self._stream = stream
        stream.connect("notify::volume", self._on_stream_volume)
        self._apply()

    def _on_stream_volume(self, stream, _pspec):
        max_norm = self._mc.get_vol_max_norm()
        if max_norm:
            self._vol = round(stream.get_volume() / max_norm * 100)

    def _apply(self):
        if not (self._stream and self._mc):
            return False
        max_norm = self._mc.get_vol_max_norm()
        self._stream.set_volume(int(max_norm * self._vol / 100))
        self._stream.push_volume()
        return False

    @property
    def value(self) -> int:
        return self._vol

    @value.setter
    def value(self, vol: int):
        self._vol = max(0, min(100, int(vol)))
        # o MPRIS chama de outra thread; Gvc só na thread principal
        GLib.idle_add(self._apply)


class Backend(GObject.Object):
    __gsignals__ = {
        "queue-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__()
        self.yt = None
        self.auth = False
        self.queue: list[Track] = []
        self.index = -1
        self._mpv = None
        self._lock = threading.Lock()
        self._yt_lock = threading.Lock()
        # faixas cujo stream já foi re-resolvido uma vez após erro
        self._retried: set[str] = set()
        # callback opcional (mpris) para emitir PropertiesChanged
        self.mpris_hook = None
        self._mixer = _StreamVolume(70)
        self._mixer.start()
        # video_id -> (url, user-agent, timestamp); URLs do YouTube expiram
        self._streams: dict[str, tuple[str, str, float]] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._inflight_lock = threading.Lock()
        self._generation = 0
        self.repeat = "off"
        self.shuffle = False
        self._last_volume = 70
        self._liked: set[str] = set()
        # pid -> {"offset", "token", "pending", "total", "started"}; pending é
        # só o resto de uma página da API (<= ~100), nunca a playlist inteira.
        self._playlist_state: dict[str, dict] = {}
        # lock por playlist: o prefetch de uma não trava a UI que abre outra
        self._playlist_locks: dict[str, threading.Lock] = {}
        self._playlist_lock = threading.Lock()
        # pid -> {"tracks": [...], "total": int, "done": bool}
        # cache só em memória: sai da aba Playlists e some (ver cancel_prefetch)
        self._playlist_cache: dict[str, dict] = {}
        self._prefetch_queue: list[str] = []
        self._prefetch_active: set[str] = set()
        self._prefetch_abort = threading.Event()
        self._prefetch_gen = 0
        self._prefetch_thread: threading.Thread | None = None
        self._prefetch_lock = threading.Lock()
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

    def update_snapshot(self):
        track = self.current
        prev = self.snapshot.copy()
        self.snapshot.update(
            title=track.title if track else "",
            artist=track.artist if track else "",
            album=track.album if track else "",
            video_id=track.video_id if track else "",
            duration=self.duration,
            position=self.time_pos,
            playing=self.playing,
        )
        if not self.mpris_hook:
            return
        if prev["playing"] != self.snapshot["playing"]:
            self.mpris_hook("playback")
        if any(
            prev[key] != self.snapshot[key]
            for key in ("title", "artist", "album", "video_id", "duration")
        ):
            self.mpris_hook("title")
        # cobre também o slider do sistema (Gvc), que não passa pelo setter
        vol = self.volume
        if vol != self._last_volume:
            self._last_volume = vol
            self.mpris_hook("volume")

    def set_art(self, path: str):
        if self.snapshot.get("art") == path:
            return
        self.snapshot["art"] = path
        if self.mpris_hook:
            self.mpris_hook("title")

    # ---------- ytmusicapi ----------

    def _ensure_yt(self):
        if self.yt is not None:
            return self.yt
        with self._yt_lock:
            if self.yt is None:
                from ytmusicapi import YTMusic

                if os.path.exists(BROWSER_JSON):
                    self.yt = YTMusic(BROWSER_JSON)
                    self.auth = True
                else:
                    self.yt = YTMusic()
                    self.auth = False
        return self.yt

    def _async(self, fn, *args, done=None):
        def run():
            try:
                result = fn(*args)
            except Exception as exc:  # rede, parse, auth expirada
                GLib.idle_add(self.emit, "error", f"{type(exc).__name__}: {exc}")
                return
            if done:
                GLib.idle_add(done, result)

        threading.Thread(target=run, daemon=True).start()

    def search_all(self, query: str, done):
        """Busca geral: devolve (músicas, artistas, álbuns, playlists)."""

        def work():
            yt = self._ensure_yt()
            # busca mista dá artistas/álbuns/playlists; a de músicas traz duração
            res = yt.search(query, limit=25)
            songs = [
                _track_from_api(i)
                for i in yt.search(query, filter="songs", limit=20)
                if i.get("videoId")
            ]
            artists, albums, playlists = [], [], []
            for item in res:
                kind = item.get("resultType")
                browse = item.get("browseId") or ""
                if kind == "artist" and browse:
                    artists.append((item.get("artist") or item.get("title") or "?", browse))
                elif kind == "album" and browse:
                    by = item.get("artists") or []
                    who = ", ".join(a.get("name", "") for a in by if isinstance(a, dict))
                    albums.append((item.get("title") or "?", browse, who))
                elif kind == "playlist" and browse.startswith("VL"):
                    playlists.append(
                        (item.get("title") or "?", browse, item.get("author") or "")
                    )
            return songs, artists, albums, playlists

        self._async(work, done=done)

    def search_filter(self, query: str, kind: str, done):
        """Busca de uma categoria só (chips da aba Buscar)."""

        def work():
            yt = self._ensure_yt()
            if kind == "songs":
                res = yt.search(query, filter="songs", limit=20)
                return [_track_from_api(i) for i in res if i.get("videoId")]
            if kind == "artists":
                out = []
                for i in yt.search(query, filter="artists", limit=20):
                    bid = i.get("browseId")
                    if bid:
                        out.append((i.get("artist") or i.get("title") or "?", bid))
                return out
            if kind == "albums":
                out = []
                for i in yt.search(query, filter="albums", limit=20):
                    bid = i.get("browseId")
                    if bid:
                        by = ", ".join(
                            a.get("name", "") for a in i.get("artists") or []
                            if isinstance(a, dict)
                        )
                        out.append((i.get("title") or "?", bid, by))
                return out
            out = []
            for i in yt.search(query, filter="playlists", limit=20):
                bid = i.get("browseId") or ""
                if bid.startswith("VL"):
                    out.append((i.get("title") or "?", bid, i.get("author") or ""))
            return out

        self._async(work, done=done)

    def artist_tracks(self, channel_id, done):
        def work():
            data = self._ensure_yt().get_artist(channel_id)
            songs = (data.get("songs") or {}).get("results") or []
            return [_track_from_api(t) for t in songs if t.get("videoId")]

        self._async(work, done=done)

    def album_tracks(self, browse_id, done):
        def work():
            data = self._ensure_yt().get_album(browse_id)
            return [_track_from_api(t) for t in data.get("tracks") or [] if t.get("videoId")]

        self._async(work, done=done)

    def check_auth(self, done):
        """Valida o browser.json de verdade (get_account_info), não só o arquivo."""

        def work():
            if not os.path.exists(BROWSER_JSON):
                return (False, "sem ~/.config/ytmtray/browser.json")
            try:
                import json

                yt = self._ensure_yt()
                # menu de conta cru: vale também para conta sem playlists
                resp = yt._send_request("account/account_menu", {})
                if '"accountName"' in json.dumps(resp):
                    return (True, "")
                return (False, "cookies expirados ou sem sessão (refaça o login)")
            except Exception as exc:
                return (False, f"{type(exc).__name__}: {exc}"[:140])

        self._async(work, done=done)

    def play_radio(self, track: Track):
        """Toca a faixa e monta a fila com as sugestões do YouTube Music."""
        self.queue = [track]
        self.index = 0
        self.emit("queue-changed")
        self._play_index(0)

        def work():
            data = self._ensure_yt().get_watch_playlist(
                videoId=track.video_id, radio=True, limit=25
            )
            return [
                _track_from_api(t)
                for t in data.get("tracks") or []
                if t.get("videoId") and t.get("videoId") != track.video_id
            ][:24]

        def apply(tracks):
            # o usuário pode ter trocado de faixa enquanto resolvia
            if not self.queue or self.queue[0].video_id != track.video_id:
                return
            self.queue = [track] + tracks
            self.index = 0
            self.emit("queue-changed")
            self.prefetch(self.queue[1:3])

        self._async(work, done=apply)

    def play_tracks(self, tracks, shuffle: bool = False):
        if not tracks:
            return
        if shuffle:
            import random

            tracks = list(tracks)
            random.shuffle(tracks)
        self.set_queue(tracks, 0)

    def library_playlists(self, done):
        def work():
            out = []
            for p in self._ensure_yt().get_library_playlists(limit=50):
                pid = p.get("playlistId") or ""
                if pid:
                    out.append((p.get("title", "?"), pid, str(p.get("count") or "")))
            return out

        self._async(work, done=done)

    def playlist_tracks(self, playlist_id, done):
        def work():
            pl = self._ensure_yt().get_playlist(playlist_id, limit=200)
            return [_track_from_api(t) for t in pl.get("tracks", []) if t.get("videoId")]

        self._async(work, done=done)

    # ---------- playlists (aba nova) ----------

    def playlists_cached(self) -> list[dict]:
        """Lista salva em ~/.cache/ytmtray/playlists.json, sem rede."""
        try:
            with open(PLAYLISTS_CACHE, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def refresh_playlists(self, done):
        """Busca as playlists da biblioteca, grava o cache e chama done(lista)."""

        def work():
            items = self._ensure_yt().get_library_playlists(limit=50)
            out = [_playlist_info(p) for p in items if p.get("playlistId")]
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                tmp = PLAYLISTS_CACHE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(out, fh, ensure_ascii=False)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, PLAYLISTS_CACHE)
            except Exception as exc:
                # cache antigo fica intacto; a UI ainda recebe a lista fresca
                GLib.idle_add(
                    self.emit,
                    "error",
                    f"cache playlists: {type(exc).__name__}: {exc}"[:140],
                )
            return out

        self._async(work, done=done)

    def playlist_page(self, playlist_id, offset, limit, done):
        """Página incremental de uma playlist, sem baixar a playlist inteira."""
        pid = playlist_id
        offset = max(0, int(offset))
        limit = max(1, int(limit))

        def work():
            return self._playlist_page_sync(pid, offset, limit)

        self._async(work, done=done)

    def prefetch_playlist(self, pid: str, *, priority: bool = False):
        """Baixa uma playlist visível em segundo plano (só memória).

        ``priority`` é o hover: fura a fila. O prefetch do scroll só entra
        quando nada está na frente, para não competir com a UI.
        """
        if not pid:
            return
        with self._prefetch_lock:
            entry = self._playlist_cache.get(pid)
            if (entry and entry.get("done")) or pid in self._prefetch_active:
                return
            if priority:
                self._prefetch_queue.clear()
                self._prefetch_queue.append(pid)
            elif not self._prefetch_queue and not self._prefetch_active:
                self._prefetch_queue.append(pid)
            if self._prefetch_thread is None and self._prefetch_queue:
                self._prefetch_abort.clear()
                self._prefetch_thread = threading.Thread(
                    target=self._prefetch_worker, daemon=True)
                self._prefetch_thread.start()

    def abort_prefetch(self):
        """Abrir uma playlist manda: para a fila e o carregamento em curso."""
        with self._prefetch_lock:
            self._prefetch_queue.clear()
            self._prefetch_abort.set()

    def cancel_prefetch(self):
        """Saiu da aba Playlists: mata o carregamento e solta a memória."""
        with self._prefetch_lock:
            self._prefetch_gen += 1
            self._prefetch_queue.clear()
            self._prefetch_abort.set()
            self._playlist_cache.clear()
        with self._playlist_lock:
            self._playlist_state.clear()

    def _prefetch_worker(self):
        while True:
            with self._prefetch_lock:
                if self._prefetch_abort.is_set() or not self._prefetch_queue:
                    self._prefetch_thread = None
                    return
                pid = self._prefetch_queue.pop()
                gen = self._prefetch_gen
                self._prefetch_active.add(pid)
            try:
                self._prefetch_fill(pid, gen)
            except Exception:
                import traceback
                traceback.print_exc()
            finally:
                with self._prefetch_lock:
                    self._prefetch_active.discard(pid)

    def _prefetch_fill(self, pid: str, gen: int):
        """Percorre a cadeia de continuações gravando cada página no cache."""
        with self._prefetch_lock:
            entry = self._playlist_cache.get(pid)
            tracks: list = list(entry["tracks"]) if entry else []
            total = entry["total"] if entry else 0
        offset = len(tracks)
        while True:
            page = self._playlist_page_sync(pid, offset, 100, prefetch=True)
            tracks.extend(page["tracks"])
            offset += len(page["tracks"])
            total = page["total"] or total
            with self._prefetch_lock:
                if self._prefetch_gen != gen:
                    return
                if tracks:
                    self._playlist_cache[pid] = {
                        "tracks": list(tracks), "total": total, "done": False}
            if self._prefetch_abort.is_set() or not page["has_more"] or not page["tracks"]:
                break
            # respiro entre páginas: a UI (e o slide das abas) precisa de frames
            time.sleep(0.12)
        if self._prefetch_abort.is_set():
            return
        with self._prefetch_lock:
            if self._prefetch_gen != gen:
                return
            if tracks:
                self._playlist_cache[pid] = {
                    "tracks": list(tracks), "total": len(tracks), "done": True}
            else:
                # nada veio (auth vencida?): não marcar como cacheado
                self._playlist_cache.pop(pid, None)

    def _cache_page(self, pid: str, offset: int, limit: int):
        """Fatia o cache em memória; espera o prefetch crescer se faltar faixa."""
        deadline = time.monotonic() + 25
        while True:
            with self._prefetch_lock:
                entry = self._playlist_cache.get(pid)
                # abortado = ninguém vai crescer o cache: não espera
                ativo = pid in self._prefetch_active and not self._prefetch_abort.is_set()
            if entry is not None:
                have = len(entry["tracks"])
                done = entry["done"]
                if done or have > offset or not ativo:
                    if have <= offset and not done:
                        return None  # cache parcial sem dono: cai na cadeia
                    page = entry["tracks"][offset:offset + limit]
                    # terminou: o total da API conta faixa indisponível
                    total = have if done else (entry["total"] or have)
                    has_more = (offset + len(page) < have) if done else True
                    return {
                        "tracks": page,
                        "total": total,
                        "has_more": has_more,
                    }
            elif not ativo:
                return None
            if time.monotonic() > deadline:
                return None
            time.sleep(0.05)

    def _playlist_page_sync(self, pid: str, offset: int, limit: int,
                            *, prefetch: bool = False) -> dict:
        if not prefetch:
            cached = self._cache_page(pid, offset, limit)
            if cached is not None:
                return cached
        with self._playlist_lock:
            lock = self._playlist_locks.get(pid)
            if lock is None:
                lock = threading.Lock()
                self._playlist_locks[pid] = lock
        with lock:
            st = self._playlist_state.get(pid)
            if st is not None and offset < st["offset"]:
                # já buscamos esse trecho (ex.: prefetch abortado no meio da
                # página): devolve do buffer sem rebaixar nem cair no fallback
                page = st["all"][offset:offset + limit]
                has_more = (offset + len(page) < st["offset"]) or bool(
                    st["pending"] or st["token"]
                )
                total = st["total"] or st["offset"]
                if not has_more and st["all"]:
                    total = len(st["all"])
                return {
                    "tracks": page,
                    "total": total,
                    "has_more": has_more,
                }
            if st is None or st["offset"] != offset:
                st = {
                    "offset": 0,
                    "token": None,
                    "pending": [],
                    "total": 0,
                    "started": False,
                    "all": [],
                }
                self._playlist_state[pid] = st
            # sem token guardado não tem como pular até offset sem baixar antes
            if offset and not st["started"]:
                return self._playlist_page_fallback(pid, offset, limit)

            yt = self._ensure_yt()
            page: list[dict] = []
            while len(page) < limit:
                if st["pending"]:
                    take = min(limit - len(page), len(st["pending"]))
                    page.extend(st["pending"][:take])
                    del st["pending"][:take]
                    continue
                if st["started"] and not st["token"]:
                    break
                token = st["token"] if st["started"] else None
                tracks, next_token, total = self._fetch_playlist_page(yt, pid, token)
                st["started"] = True
                if total:
                    st["total"] = total
                st["token"] = next_token
                tracks = [t for t in tracks if t.get("videoId")]
                if not tracks:
                    if not next_token:
                        break
                    continue
                st["pending"].extend(tracks)
            st["offset"] += len(page)
            total = st["total"] or st["offset"]
            has_more = bool(st["pending"] or st["token"])
            tracks_out = [_track_from_api(t) for t in page]
            st["all"].extend(tracks_out)
            if not prefetch and not has_more and st["all"]:
                # playlist completa: a próxima abertura não vai na rede
                with self._prefetch_lock:
                    self._playlist_cache[pid] = {
                        "tracks": list(st["all"]), "total": len(st["all"]), "done": True}
            return {
                "tracks": tracks_out,
                "total": total,
                "has_more": has_more,
            }

    def _playlist_page_fallback(self, pid: str, offset: int, limit: int) -> dict:
        # shortcut: sem estado de continuação (ex.: UI recarregou), refaz até
        # offset+limit; para de valer quando a versão do ytmusicapi mudar.
        pl = self._ensure_yt().get_playlist(pid, limit=offset + limit)
        tracks = [t for t in pl.get("tracks", []) if t.get("videoId")]
        total = int(pl.get("trackCount") or len(tracks))
        page = tracks[offset : offset + limit]
        return {
            "tracks": [_track_from_api(t) for t in page],
            "total": total,
            "has_more": offset + len(page) < total,
        }

    def _fetch_playlist_page(self, yt, pid: str, token: str | None):
        """Uma requisição: página inicial ou continuação. Nunca a lista toda."""
        from ytmusicapi.continuations import get_continuation_token
        from ytmusicapi.navigation import (
            CONTENT,
            EDITABLE_PLAYLIST_DETAIL_HEADER,
            HEADER,
            RESPONSIVE_HEADER,
            SECTION,
            SECTION_LIST_ITEM,
            TAB_CONTENT,
            TWO_COLUMN_RENDERER,
            nav,
        )
        from ytmusicapi.parsers.playlists import (
            CONTINUATION_ITEMS,
            parse_playlist_header_meta,
            parse_playlist_items,
        )

        if token:
            response = yt._send_request("browse", {"continuation": token})
            items = nav(response, CONTINUATION_ITEMS, True) or []
            if not items:
                return [], None, None
            return parse_playlist_items(items), get_continuation_token(items), None

        browse_id = pid if pid.startswith("VL") else "VL" + pid
        response = yt._send_request("browse", {"browseId": browse_id}, "")
        header_data = (
            nav(response, [*TWO_COLUMN_RENDERER, *TAB_CONTENT, *SECTION_LIST_ITEM], True)
            or {}
        )
        owned = EDITABLE_PLAYLIST_DETAIL_HEADER[0] in header_data
        if owned:
            header = nav(
                header_data,
                [*EDITABLE_PLAYLIST_DETAIL_HEADER, *HEADER, *RESPONSIVE_HEADER],
                True,
            ) or {}
        else:
            header = nav(header_data, RESPONSIVE_HEADER, True) or {}
        meta = parse_playlist_header_meta(header) if header else {}
        section_list = nav(
            response, [*TWO_COLUMN_RENDERER, "secondaryContents", *SECTION], True
        )
        if section_list is None:
            section_list = nav(
                response,
                [*TWO_COLUMN_RENDERER, *TAB_CONTENT, *SECTION_LIST_ITEM, *SECTION],
                True,
            ) or {}
        content_data = nav(section_list, [*CONTENT, "musicPlaylistShelfRenderer"], True) or {}
        contents = content_data.get("contents") or []
        tracks = parse_playlist_items(
            contents, is_collaborative="collaborators" in meta
        )
        next_token = get_continuation_token(contents) if contents else None
        return tracks, next_token, int(meta.get("trackCount") or 0)

    def fetch_bytes(self, url: str, done):
        def work():
            with urllib.request.urlopen(url, timeout=15) as resp:
                return resp.read()

        self._async(work, done=done)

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
                volume=70 if not self._mixer.ok else 100,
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
        return bool(self._mpv and self._mpv.pause)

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
        self._mixer.value = value
        # sem Gvc (ou antes do stream existir) o mpv precisa atenuar
        if self._mpv and (not self._mixer.ok or not self._mixer.has_stream):
            self._mpv.volume = value

    # comandos
    def play_now(self, track: Track):
        self.queue = [track]
        self.index = 0
        self.emit("queue-changed")
        self._play_index(0)

    def set_queue(self, tracks: list[Track], start: int = 0):
        self.queue = list(tracks)
        if not tracks:
            self.index = -1
            self.emit("queue-changed")
            return
        self.index = max(0, min(start, len(tracks) - 1))
        self.emit("queue-changed")
        self._play_index(self.index)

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
        self.emit("queue-changed")
        if was_current:
            if self.queue:
                self._play_index(self.index)
            elif self._mpv:
                # nada mais na fila: para a faixa removida
                try:
                    self._mpv.command("stop")
                except Exception:
                    pass
                self.index = -1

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
                info = self._ensure_yt().get_song(vid) or {}
                details = info.get("videoDetails") or {}
                track.title = details.get("title") or info.get("title") or vid
                author = details.get("author") or ""
                thumbs = (details.get("thumbnail") or {}).get("thumbnails") or []
                if thumbs:
                    track.thumbnail = thumbs[-1].get("url", "")
                names = [a.get("name", "") for a in info.get("artists") or []]
                track.artist = ", ".join(n for n in names if n) or author
            except Exception:
                pass
            GLib.idle_add(self.emit, "queue-changed")

        threading.Thread(target=fill, daemon=True).start()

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

    def next(self):
        idx = self._next_index(wrap=False)
        if idx is not None:
            self.index = idx
            self.emit("queue-changed")
            self._play_index(self.index)

    def _next_index(self, wrap: bool):
        n = len(self.queue)
        if n == 0:
            return None
        if self.shuffle and n > 1:
            import random

            return random.choice([i for i in range(n) if i != self.index])
        if self.index + 1 < n:
            return self.index + 1
        return 0 if wrap else None

    def previous(self):
        if self.index > 0:
            self.index -= 1
            self.emit("queue-changed")
            self._play_index(self.index)

    def set_repeat(self, mode: str):
        if mode in ("off", "all", "one"):
            self.repeat = mode

    def cycle_repeat(self) -> str:
        self.repeat = {"off": "all", "all": "one", "one": "off"}[self.repeat]
        return self.repeat

    def set_shuffle(self, on: bool):
        self.shuffle = bool(on)

    def clear_queue(self):
        self.queue = []
        self.index = -1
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
            self._ensure_yt().add_playlist_items(playlist_id, [video_id])
            return True

        self._async(work, done=done)

    def play_next(self, index: int):
        """Move a faixa para logo depois da atual."""
        if not (0 <= index < len(self.queue)) or index == self.index:
            return
        dst = min(self.index + 1, len(self.queue) - 1)
        if index < dst:
            dst -= 1
        self.move(index, dst)

    def set_like(self, video_id: str, on: bool, done=None):
        if not video_id:
            return

        def work():
            self._ensure_yt().rate_song(
                video_id, "LIKE" if on else "INDIFFERENT"
            )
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
                GLib.idle_add(
                    self.emit, "error", f"{type(exc).__name__}: {exc}"[:120]
                )
            if done:
                GLib.idle_add(done, ok)

        threading.Thread(target=run, daemon=True).start()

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
        if reason == "error":
            # URL do cache pode ter expirado/403: descarta e resolve de novo
            GLib.idle_add(self._retry_stream)
            return
        if reason != "eof":
            return

        def advance():
            track = self.current
            if track is None:
                return False
            if self.repeat == "one":
                self._play_index(self.index)
                return False
            idx = self._next_index(wrap=self.repeat == "all")
            if idx is None:
                return False
            self.index = idx
            self.emit("queue-changed")
            self._play_index(self.index)
            return False

        GLib.idle_add(advance)

    def _retry_stream(self):
        track = self.current
        if track is None or track.video_id in self._retried:
            return False
        self._retried.add(track.video_id)
        self._streams.pop(track.video_id, None)
        self._play_index(self.index)
        return False

    def seek(self, seconds: float):
        if self._mpv:
            self._mpv.time_pos = max(0.0, seconds)
            if self.mpris_hook:
                self.mpris_hook("seek", int(max(0.0, seconds) * 1_000_000))

    # ---------- resolução de stream (yt-dlp) em background ----------

    def _resolve(self, track: Track) -> tuple[str, str] | None:
        """Resolve em subprocesso: importar yt_dlp no processo custa ~80 MB."""
        import json
        import subprocess

        try:
            proc = subprocess.run(
                [
                    _ytdlp_path(), "-j", "--no-warnings", "--no-playlist",
                    "-f", "bestaudio/best", track.url,
                ],
                capture_output=True,
                text=True,
                timeout=45,
            )
            if proc.returncode != 0 or not proc.stdout:
                raise RuntimeError((proc.stderr or "yt-dlp falhou")[:120])
            info = json.loads(proc.stdout)
            headers = info.get("http_headers") or {}
            return info["url"], headers.get("User-Agent", "")
        except Exception as exc:
            GLib.idle_add(self.emit, "error", f"resolve: {type(exc).__name__}")
            return None

    _STREAM_TTL = 5 * 3600  # URLs do googlevideo expiram (~6 h)
    _STREAM_MAX = 300

    def _store_stream(self, video_id: str, result):
        self._streams[video_id] = (result[0], result[1], time.time())
        if len(self._streams) > self._STREAM_MAX:
            oldest = sorted(self._streams, key=lambda k: self._streams[k][2])
            for key in oldest[: len(self._streams) - self._STREAM_MAX]:
                self._streams.pop(key, None)

    def _cached_stream(self, video_id: str):
        item = self._streams.get(video_id)
        if not item:
            return None
        if time.time() - item[2] > self._STREAM_TTL:
            self._streams.pop(video_id, None)
            return None
        return item[0], item[1]

    def _resolve_cached(self, track: Track) -> tuple[str, str] | None:
        """Resolve com deduplicação: se já houver prefetch em curso, aguarda."""
        cached = self._cached_stream(track.video_id)
        if cached:
            return cached
        with self._inflight_lock:
            cached = self._cached_stream(track.video_id)
            if cached:
                return cached
            ev = self._inflight.get(track.video_id)
            if ev is None:
                ev = threading.Event()
                self._inflight[track.video_id] = ev
                owner = True
            else:
                owner = False
        if not owner:
            ev.wait(timeout=45)
            return self._cached_stream(track.video_id)
        try:
            result = self._resolve(track)
            if result:
                self._store_stream(track.video_id, result)
            return result
        finally:
            with self._inflight_lock:
                self._inflight.pop(track.video_id, None)
            ev.set()

    def prefetch(self, tracks):
        """Resolve URLs em background para tocar sem espera."""
        for track in tracks:
            if not track or self._cached_stream(track.video_id):
                continue
            with self._inflight_lock:
                if track.video_id in self._inflight:
                    continue
            threading.Thread(
                target=self._resolve_cached, args=(track,), daemon=True
            ).start()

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
            result = self._resolve_cached(track)
            if not result:
                return

            def apply():
                if generation == self._generation:
                    self._start_stream(result, track)
                    self.prefetch(self.queue[self.index + 1 : self.index + 3])
                return False

            GLib.idle_add(apply)

        threading.Thread(target=work, daemon=True).start()

    def _start_stream(self, stream, track: Track):
        url, user_agent = stream
        with self._lock:
            if user_agent:
                self.mpv.http_header_fields = f"User-Agent: {user_agent}"
            self.mpv.loadfile(url, "replace")
            self.mpv.pause = False
