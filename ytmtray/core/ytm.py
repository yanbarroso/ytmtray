"""Cliente do YouTube Music: busca, playlists e paginação (ver R8).

Nada aqui toca widget: rede roda nas threads do Backend e o resultado volta
para a thread principal pelo `run_async` injetado; erros saem por `on_error`.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass

from ..storage import write_json_atomic

CACHE_DIR = os.path.expanduser(os.environ.get("YTMTRAY_CACHE", "~/.cache/ytmtray"))
PLAYLISTS_CACHE = os.path.join(CACHE_DIR, "playlists.json")
# teto do cache de sessão de playlists (ver GLOSSARY.md e docs/adr/0001)
_MAX_PLAYLISTS = 3
class _LockedYT:
    """Serializa o uso da sessão `requests` do ytmusicapi entre threads.

    `_yt_lock` só protegia a construção do objeto; o `Session` interno não é
    thread-safe, e prefetch, busca e likes chamam a mesma instância ao mesmo
    tempo. O lock é reentrante porque uma chamada de alto nível do ytmusicapi
    chama métodos internos do próprio objeto.
    """

    def __init__(self, yt, lock):
        self._yt = yt
        self._lock = lock

    def __getattr__(self, name):
        attr = getattr(self._yt, name)
        if not callable(attr):
            return attr

        def chamada(*args, **kwargs):
            with self._lock:
                return attr(*args, **kwargs)

        return chamada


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


def _seconds_from_length(length) -> int:
    if not isinstance(length, str):
        return 0
    parts = length.split(":")
    if len(parts) not in (2, 3) or not all(p.isascii() and p.isdigit() for p in parts):
        return 0
    nums = [int(p) for p in parts]
    if nums[-1] >= 60 or len(parts[-1]) != 2:
        return 0
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if nums[1] >= 60 or len(parts[1]) != 2:
        return 0
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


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
    duration = int(item.get("duration_seconds") or 0)
    if not duration:
        duration = _seconds_from_length(item.get("length"))
    return Track(
        video_id=item.get("videoId") or "",
        title=item.get("title") or "?",
        artist=artist,
        album=album_name,
        duration=duration,
        thumbnail=_largest_thumb(thumbs),
        artist_id=artist_id,
        album_id=album_id,
    )


class YtmLibrary:
    """Estado e chamadas do ytmusicapi; o Backend delega e mantém a fachada."""

    def __init__(self, *, browser_json, run_async, on_error=None):
        self._browser_json = browser_json
        self._run_async = run_async
        self._on_error = on_error
        self.yt = None
        self.auth = False
        self._yt_lock = threading.RLock()
        # pid -> {"offset", "token", "pending", "total", "started", "tracks",
        # "done"}: uma estrutura só por playlist, que serve tanto a paginação da
        # UI quanto o prefetch (ver GLOSSARY.md: cache de sessão).
        self._playlist_state: dict[str, dict] = {}
        # locks das playlists em cache
        self._playlist_locks: dict[str, threading.Lock] = {}
        self._playlist_lock = threading.Lock()
        # ordem LRU: o último é o mais recente
        self._state_order: list[str] = []
        self._prefetch_queue: list[str] = []
        self._prefetch_active: set[str] = set()
        self._prefetch_current: str | None = None
        self._prefetch_abort = threading.Event()
        self._prefetch_gen = 0
        self._prefetch_thread: threading.Thread | None = None
        self._prefetch_lock = threading.Lock()
        # playlist aberta no detalhe: o LRU não pode despejá-la
        self._pinned_pid: str | None = None

    def _fail(self, message: str):
        if self._on_error is not None:
            self._on_error(message)

    # ---------- faixas avulsas ----------

    def watch_playlist_tracks(self, video_id: str, limit: int = 25) -> list:
        """Sugestões da rádio para uma faixa (sem a própria faixa)."""
        data = self.ensure_yt().get_watch_playlist(
            videoId=video_id, radio=True, limit=limit
        )
        return [
            _track_from_api(t)
            for t in data.get("tracks") or []
            if t.get("videoId") and t.get("videoId") != video_id
        ][: limit - 1]

    def get_song(self, video_id: str) -> dict:
        return self.ensure_yt().get_song(video_id) or {}

    def add_playlist_items(self, playlist_id: str, video_ids: list) -> bool:
        self.ensure_yt().add_playlist_items(playlist_id, video_ids)
        return True

    def rate_song(self, video_id: str, like: bool):
        self.ensure_yt().rate_song(video_id, "LIKE" if like else "INDIFFERENT")

    def ensure_yt(self):
        if self.yt is not None:
            return _LockedYT(self.yt, self._yt_lock)
        with self._yt_lock:
            if self.yt is None:
                from ytmusicapi import YTMusic

                if os.path.exists(self._browser_json):
                    self.yt = YTMusic(self._browser_json)
                    self.auth = True
                else:
                    self.yt = YTMusic()
                    self.auth = False
            return _LockedYT(self.yt, self._yt_lock)

    def search_all(self, query: str, done):
        """Busca geral: devolve (músicas, artistas, álbuns, playlists)."""

        def work():
            yt = self.ensure_yt()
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
                cover = _largest_thumb(item.get("thumbnails"))
                if kind == "artist" and browse:
                    artists.append(
                        (item.get("artist") or item.get("title") or "?", browse, cover))
                elif kind == "album" and browse:
                    by = item.get("artists") or []
                    who = ", ".join(a.get("name", "") for a in by if isinstance(a, dict))
                    albums.append((item.get("title") or "?", browse, who, cover))
                elif kind == "playlist" and browse.startswith("VL"):
                    playlists.append(
                        (item.get("title") or "?", browse, item.get("author") or "", cover)
                    )
            return songs, artists, albums, playlists

        self._run_async(work, done=done)

    def search_filter(self, query: str, kind: str, done):
        """Busca de uma categoria só (chips da aba Buscar)."""

        def work():
            yt = self.ensure_yt()
            if kind == "songs":
                res = yt.search(query, filter="songs", limit=20)
                return [_track_from_api(i) for i in res if i.get("videoId")]
            if kind == "artists":
                out = []
                for i in yt.search(query, filter="artists", limit=20):
                    bid = i.get("browseId")
                    if bid:
                        out.append((
                            i.get("artist") or i.get("title") or "?",
                            bid,
                            _largest_thumb(i.get("thumbnails")),
                        ))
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
                        out.append((
                            i.get("title") or "?",
                            bid,
                            by,
                            _largest_thumb(i.get("thumbnails")),
                        ))
                return out
            out = []
            for i in yt.search(query, filter="playlists", limit=20):
                bid = i.get("browseId") or ""
                if bid.startswith("VL"):
                    out.append((
                        i.get("title") or "?",
                        bid,
                        i.get("author") or "",
                        _largest_thumb(i.get("thumbnails")),
                    ))
            return out

        self._run_async(work, done=done)

    def artist_tracks(self, channel_id, done):
        def work():
            data = self.ensure_yt().get_artist(channel_id)
            songs = (data.get("songs") or {}).get("results") or []
            return [_track_from_api(t) for t in songs if t.get("videoId")]

        self._run_async(work, done=done)

    def album_tracks(self, browse_id, done):
        def work():
            data = self.ensure_yt().get_album(browse_id)
            return [_track_from_api(t) for t in data.get("tracks") or [] if t.get("videoId")]

        self._run_async(work, done=done)

    def check_auth(self, done):
        """Valida o browser.json de verdade (get_account_info), não só o arquivo."""

        def work():
            if not os.path.exists(self._browser_json):
                return (False, f"sem {self._browser_json}")
            try:
                import json

                with self._yt_lock:
                    self.yt = None  # re-auth: recarrega browser.json
                yt = self.ensure_yt()
                # menu de conta cru: vale também para conta sem playlists
                resp = yt._send_request("account/account_menu", {})
                if '"accountName"' in json.dumps(resp):
                    return (True, "")
                return (False, "cookies expirados ou sem sessão (refaça o login)")
            except Exception as exc:
                return (False, f"falha ao validar login ({type(exc).__name__})")

        self._run_async(work, done=done)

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
            items = self.ensure_yt().get_library_playlists(limit=None)
            out = [_playlist_info(p) for p in items if p.get("playlistId")]
            try:
                write_json_atomic(PLAYLISTS_CACHE, out)
            except Exception as exc:
                # cache antigo fica intacto; a UI ainda recebe a lista fresca
                self._fail(f"cache playlists: {type(exc).__name__}: {exc}"[:140])
            return out

        self._run_async(work, done=done)

    def playlist_page(self, playlist_id, offset, limit, done):
        """Página incremental de uma playlist, sem baixar a playlist inteira."""
        pid = playlist_id
        offset = max(0, int(offset))
        limit = max(1, int(limit))

        def work():
            return self._playlist_page_sync(pid, offset, limit)

        self._run_async(work, done=done)

    def prefetch_playlist(self, pid: str, *, priority: bool = False):
        """Baixa uma playlist visível em segundo plano (cache de sessão).

        ``priority`` é o hover: interrompe o prefetch em curso e fura a fila.
        O prefetch do scroll só entra quando nada está na frente, para não
        competir com a UI.
        """
        if not pid:
            return
        with self._prefetch_lock:
            st = self._playlist_state.get(pid)
            if (st is not None and st["done"]) or pid == self._prefetch_current:
                return
            if priority:
                self._prefetch_queue.clear()
                self._prefetch_queue.append(pid)
                self._prefetch_gen += 1  # o fill em curso vê a troca e para
            elif not self._prefetch_queue and not self._prefetch_current:
                self._prefetch_queue.append(pid)
            if self._prefetch_thread is None and self._prefetch_queue:
                self._prefetch_abort.clear()
                self._prefetch_thread = threading.Thread(
                    target=self._prefetch_worker, daemon=True)
                self._prefetch_thread.start()

    def abort_prefetch(self):
        """Abrir uma playlist manda: para a fila e o prefetch em curso."""
        with self._prefetch_lock:
            self._prefetch_queue.clear()
            self._prefetch_gen += 1
            self._prefetch_current = None

    def cancel_prefetch(self):
        """Saiu da aba Playlists: mata o carregamento e solta a memória."""
        with self._prefetch_lock:
            self._prefetch_gen += 1
            self._prefetch_queue.clear()
            self._prefetch_abort.set()
            self._prefetch_current = None
            self._pinned_pid = None
            self._playlist_state.clear()
            self._state_order.clear()

    def playlist_cached_tracks(self, pid: str) -> list | None:
        """Faixas do cache de sessão, se a playlist inteira já foi baixada."""
        with self._prefetch_lock:
            st = self._playlist_state.get(pid)
            if st is not None and st["done"] and st["tracks"]:
                return list(st["tracks"])
        return None

    def pin_playlist(self, pid: str | None):
        """Playlist aberta no detalhe fica protegida do despejo do LRU."""
        with self._prefetch_lock:
            self._pinned_pid = pid or None

    def _lock_for(self, pid: str) -> threading.Lock:
        with self._playlist_lock:
            lock = self._playlist_locks.get(pid)
            if lock is None:
                lock = threading.Lock()
                self._playlist_locks[pid] = lock
            return lock

    def _state(self, pid: str, *, create: bool = True):
        """Estado em memória da playlist, com o teto LRU do cache de sessão."""
        with self._prefetch_lock:
            st = self._playlist_state.get(pid)
            if st is None:
                if not create:
                    return None
                st = {
                    "offset": 0,
                    "token": None,
                    "pending": [],
                    "total": 0,
                    "started": False,
                    "tracks": [],
                    "done": False,
                }
                self._playlist_state[pid] = st
            if pid in self._state_order:
                self._state_order.remove(pid)
            self._state_order.append(pid)
            while len(self._state_order) > _MAX_PLAYLISTS:
                vitima = next(
                    (
                        p
                        for p in self._state_order
                        if p not in self._prefetch_active and p != self._pinned_pid
                    ),
                    None,
                )
                if vitima is None:
                    break
                self._state_order.remove(vitima)
                self._playlist_state.pop(vitima, None)
            return st

    def _prefetch_worker(self):
        while True:
            with self._prefetch_lock:
                if self._prefetch_abort.is_set() or not self._prefetch_queue:
                    self._prefetch_thread = None
                    self._prefetch_current = None
                    return
                pid = self._prefetch_queue.pop()
                gen = self._prefetch_gen
                self._prefetch_current = pid
                self._prefetch_active.add(pid)
            try:
                self._prefetch_fill(pid, gen)
            except Exception:
                import traceback

                traceback.print_exc()
            finally:
                with self._prefetch_lock:
                    self._prefetch_active.discard(pid)
                    if self._prefetch_current == pid:
                        self._prefetch_current = None

    def _prefetch_fill(self, pid: str, gen: int):
        """Percorre a cadeia de continuações até o fim do estado da playlist."""
        while True:
            st = self._state(pid)
            if st["done"]:
                return
            self._playlist_page_sync(pid, len(st["tracks"]), 100, prefetch=True)
            with self._prefetch_lock:
                if self._prefetch_gen != gen or self._prefetch_abort.is_set():
                    # parcial fica: quem abrir a playlist continua daqui
                    return
            if st["done"]:
                return
            # respiro entre páginas: a UI (e o slide das abas) precisa de frames
            time.sleep(0.12)

    def _cached_page(self, pid: str, offset: int, limit: int):
        """Fatia o cache de sessão; espera o prefetch crescer se faltar faixa."""
        deadline = time.monotonic() + 25
        while True:
            st = self._state(pid, create=False)
            # prefetch que ninguém vai continuar não se espera
            ativo = pid == self._prefetch_current
            if st is not None:
                with self._lock_for(pid):
                    have = len(st["tracks"])
                    if st["done"] or have > offset or not ativo:
                        if have <= offset and not st["done"]:
                            return None  # parcial sem dono: cai na cadeia
                        page = st["tracks"][offset : offset + limit]
                        total = have if st["done"] else (st["total"] or have)
                        return {
                            "tracks": page,
                            "total": total,
                            "has_more": (not st["done"]) or offset + len(page) < have,
                        }
            elif not ativo:
                return None
            if time.monotonic() > deadline:
                return None
            time.sleep(0.05)

    def _playlist_page_sync(self, pid: str, offset: int, limit: int,
                            *, prefetch: bool = False) -> dict:
        if not prefetch:
            cached = self._cached_page(pid, offset, limit)
            if cached is not None:
                return cached
        with self._lock_for(pid):
            st = self._state(pid)
            have = len(st["tracks"])
            if not st["started"] and offset > have:
                # sem cadeia guardada não tem como pular até offset sem baixar
                return self._playlist_page_fallback(pid, offset, limit)
            alvo = offset + limit
            yt = None
            while len(st["tracks"]) < alvo:
                if st["pending"]:
                    faltam = alvo - len(st["tracks"])
                    lote = st["pending"][:faltam]
                    del st["pending"][:faltam]
                    st["tracks"].extend(_track_from_api(t) for t in lote)
                    continue
                if st["started"] and not st["token"]:
                    break
                if yt is None:
                    yt = self.ensure_yt()
                token = st["token"] if st["started"] else None
                items, next_token, total = self._fetch_playlist_page(yt, pid, token)
                if next_token == token:
                    next_token = None  # API repetiu a continuação: quebra o laço
                st["started"] = True
                if total:
                    st["total"] = total
                st["token"] = next_token
                st["pending"] = [t for t in items if t.get("videoId")]
                if not st["pending"] and not next_token:
                    break
            st["offset"] = len(st["tracks"])
            st["done"] = not (st["pending"] or st["token"])
            page = st["tracks"][offset:alvo]
            total = len(st["tracks"]) if st["done"] else (st["total"] or st["offset"])
            return {
                "tracks": page,
                "total": total,
                "has_more": (not st["done"]) or offset + len(page) < len(st["tracks"]),
            }

    def _playlist_page_fallback(self, pid: str, offset: int, limit: int) -> dict:
        # shortcut: sem estado de continuação (ex.: UI recarregou), refaz até
        # offset+limit; para de valer quando a versão do ytmusicapi mudar.
        pl = self.ensure_yt().get_playlist(pid, limit=offset + limit)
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

