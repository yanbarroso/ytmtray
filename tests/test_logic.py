"""Testes das partes puras/lógicas: fila, cache, auth e argumentos."""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from gi.repository import GLib

from ytmtray import backend as backend_mod
from ytmtray.auth import _cookie_header, _from_curl
from ytmtray.backend import Backend, Track, _playlist_info, _track_from_api
from ytmtray.main import _snapshot_delay, _split_args


def _run_once(call):
    """Roda `call(done)` até done ou 2 s; devolve o valor passado a done."""
    loop = GLib.MainLoop()
    result = []

    def done(value):
        result.append(value)
        loop.quit()

    call(done)
    GLib.timeout_add_seconds(2, loop.quit)
    loop.run()
    return result[0] if result else None


class QueueLogicTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.played = []
        self.b._play_index = lambda i: self.played.append(i)
        self.b.queue = [Track(str(i), f"t{i}") for i in range(4)]
        self.b.index = 0

    def test_move_atual_para_baixo(self):
        self.b.move(0, 2)
        self.assertEqual(self.b.index, 2)
        self.assertEqual([t.title for t in self.b.queue], ["t1", "t2", "t0", "t3"])

    def test_move_outra_antes_da_atual(self):
        self.b.index = 2
        self.b.move(0, 3)
        self.assertEqual(self.b.index, 1)
        self.assertEqual(self.b.queue[self.b.index].title, "t2")

    def test_remove_antes_da_atual_ajusta_indice(self):
        self.b.index = 2
        self.b.remove(1)
        self.assertEqual(self.b.index, 1)
        self.assertEqual(self.b.queue[self.b.index].title, "t2")
        self.assertEqual(self.played, [])

    def test_remove_atual_toca_a_proxima(self):
        self.b.index = 1
        self.b.remove(1)
        self.assertEqual(self.b.index, 1)
        self.assertEqual(self.played, [1])
        self.assertEqual(self.b.queue[self.b.index].title, "t2")

    def test_remove_ultima_da_fila_zera(self):
        self.b.queue = [Track("x", "x")]
        self.b.index = 0
        self.b.remove(0)
        self.assertEqual(self.b.queue, [])
        self.assertEqual(self.b.index, -1)

    def test_remove_depois_da_atual_nao_toca(self):
        self.b.index = 1
        self.b.remove(3)
        self.assertEqual(self.b.index, 1)
        self.assertEqual(self.played, [])
        self.assertEqual(len(self.b.queue), 3)

    def test_play_next_move_para_depois_da_atual(self):
        self.b.index = 1
        self.b.play_next(3)
        self.assertEqual(self.b.queue[2].title, "t3")

    def test_next_wrap_e_shuffle(self):
        self.b.index = 3
        self.assertIsNone(self.b._next_index(wrap=False))
        self.assertEqual(self.b._next_index(wrap=True), 0)
        self.b.set_shuffle(True)
        idx = self.b._next_index(wrap=False)
        self.assertIn(idx, (0, 1, 2))
        self.assertNotEqual(idx, self.b.index)

    def test_repeat_cycle(self):
        self.assertEqual(self.b.cycle_repeat(), "all")
        self.assertEqual(self.b.cycle_repeat(), "one")
        self.assertEqual(self.b.cycle_repeat(), "off")

    def test_cache_de_stream_expira(self):
        self.b._store_stream("v", ("url", "ua"))
        self.assertEqual(self.b._cached_stream("v"), ("url", "ua"))
        url, ua, _ts = self.b._streams["v"]
        self.b._streams["v"] = (url, ua, time.time() - self.b._STREAM_TTL - 1)
        self.assertIsNone(self.b._cached_stream("v"))
        self.assertNotIn("v", self.b._streams)

    def test_cache_respeita_limite(self):
        for i in range(self.b._STREAM_MAX):
            self.b._streams[f"v{i}"] = ("u", "a", float(i))
        self.b._store_stream("new", ("u", "a"))
        self.assertEqual(len(self.b._streams), self.b._STREAM_MAX)
        self.assertNotIn("v0", self.b._streams)
        self.assertIn("new", self.b._streams)

    def test_retry_stream_so_uma_vez(self):
        self.b.queue = [Track("v1", "t1")]
        self.b.index = 0
        self.b._store_stream("v1", ("url", "ua"))
        calls = []
        self.b._play_index = lambda i: calls.append(i)
        self.b._retry_stream()
        self.assertNotIn("v1", self.b._streams)
        self.assertEqual(calls, [0])
        self.b._retry_stream()
        self.assertEqual(calls, [0])

    def test_like_falha_chama_done_false(self):
        def boom():
            raise RuntimeError("sem login")
        self.b._ensure_yt = boom
        results = []

        def done(ok):
            results.append(ok)
            loop.quit()

        loop = GLib.MainLoop()
        self.b.set_like("v", True, done=done)
        GLib.timeout_add_seconds(2, loop.quit)
        loop.run()
        self.assertEqual(results, [False])

    def test_end_file_com_objeto_mpv_avanca_e_ignora_stop(self):
        class _Data:
            def __init__(self, reason):
                self.reason = reason

        class _Event:
            def __init__(self, reason):
                self.data = _Data(reason)

        loop = GLib.MainLoop()
        self.b._play_index = lambda i: (self.played.append(i), loop.quit())
        # stop (2) não deve avançar
        self.b._on_end_file(_Event(2))
        GLib.idle_add(loop.quit)
        loop.run()
        self.assertEqual(self.b.index, 0)
        self.assertEqual(self.played, [])

        # eof (0) deve avançar para a faixa 1
        loop = GLib.MainLoop()
        self.b._play_index = lambda i: (self.played.append(i), loop.quit())
        self.b._on_end_file(_Event(0))
        GLib.timeout_add_seconds(2, loop.quit)
        loop.run()
        self.assertEqual(self.b.index, 1)
        self.assertEqual(self.played, [1])

    def test_play_index_para_faixa_anterior_e_deduplica_resolve(self):
        import threading

        b = Backend()
        b.queue = [Track("v1", "t1"), Track("v2", "t2")]
        b.index = 0
        cmds = []

        class _Mpv:
            idle_active = False
            pause = False

            def command(self, *args):
                cmds.append(args)

        b._mpv = _Mpv()
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_resolve(track):
            calls.append(track.video_id)
            started.set()
            release.wait(timeout=2)
            return (f"http://stream/{track.video_id}", "ua")

        b._resolve = fake_resolve
        b._start_stream = lambda stream, track: None

        # prefetch começa a resolver v2
        b.prefetch([b.queue[1]])
        self.assertTrue(started.wait(timeout=1))
        # usuário troca para v2 enquanto o prefetch ainda roda
        b.index = 1
        b._play_index(1)
        # deve ter parado a faixa anterior imediatamente
        self.assertEqual(cmds, [("stop",)])
        release.set()
        # aguarda o resolve concluir
        deadline = time.time() + 2
        while b._cached_stream("v2") is None and time.time() < deadline:
            time.sleep(0.01)
        # só 1 chamada ao _resolve (reaproveitou o prefetch)
        self.assertEqual(calls, ["v2"])


class _MpvStub:
    """Dublê do mpv: só o que o snapshot lê."""

    def __init__(self):
        self.pause = True
        self.idle_active = False
        self.time_pos = 0.0
        self.duration = 0.0
        self.volume = 70


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.events = []
        self.b.mpris_hook = lambda *args: self.events.append(args)
        self.b._mpv = _MpvStub()

    def test_snapshot_emite_title_e_playback_uma_vez(self):
        self.b.queue = [Track("v1", "Song", "Art", duration=100)]
        self.b.index = 0
        self.b._mpv.pause = False
        self.b.update_snapshot()
        self.assertIn(("playback",), self.events)
        self.assertIn(("title",), self.events)
        self.events.clear()
        self.b.update_snapshot()
        self.assertEqual(self.events, [])

    def test_art_so_emite_quando_muda(self):
        self.b.set_art("file:///a")
        self.b.set_art("file:///a")
        self.assertEqual(self.events, [("title",)])

    def test_volume_emite_quando_snapshot_detecta(self):
        self.b.volume = 55
        self.b.update_snapshot()
        self.assertIn(("volume",), self.events)
        self.events.clear()
        self.b.update_snapshot()
        self.assertEqual(self.events, [])

    def test_seek_emite_microssegundos(self):
        self.b.seek(12.5)
        self.assertEqual(self.events[-1], ("seek", 12500000))


class TrackParseTest(unittest.TestCase):
    def test_thumbnail_em_todas_as_formas(self):
        # busca: lista "thumbnails"
        self.assertEqual(
            _track_from_api({"videoId": "a", "thumbnails": [{"url": "u1"}]}).thumbnail,
            "u1",
        )
        # rádio (get_watch_playlist): "thumbnail" também é lista de dicts
        self.assertEqual(
            _track_from_api({"videoId": "b", "thumbnail": [{"url": "u2"}]}).thumbnail,
            "u2",
        )
        # variação: "thumbnail" como string
        self.assertEqual(
            _track_from_api({"videoId": "c", "thumbnail": "u3"}).thumbnail, "u3"
        )
        self.assertEqual(_track_from_api({"videoId": "d"}).thumbnail, "")


class AuthArgsTest(unittest.TestCase):
    def test_from_curl(self):
        curl = "curl 'https://music.youtube.com' -H 'cookie: SID=1' -H 'x-goog: a'"
        out = _from_curl(curl)
        self.assertIn("cookie: SID=1", out)
        self.assertIn("x-goog: a", out)
        self.assertIsNone(_from_curl("GET / HTTP/1.1\nHost: x"))

    def test_cookie_header_so_youtube_e_exige_papisid(self):
        class C:
            def __init__(self, domain, name, value):
                self.domain, self.name, self.value = domain, name, value

        cookies = [
            # google.com não é enviado a music.youtube.com e quebra a sessão
            C(".google.com", "__Secure-3PAPISID", "ruim"),
            C(".youtube.com", "__Secure-3PAPISID", "abc"),
            C(".youtube.com", "SID", "def"),
            C("music.youtube.com", "PREF", "ghi"),
            C(".example.com", "OUTRO", "jkl"),
        ]
        self.assertEqual(
            _cookie_header(cookies),
            "__Secure-3PAPISID=abc; SID=def; PREF=ghi",
        )
        self.assertIsNone(_cookie_header([C(".google.com", "__Secure-3PAPISID", "x")]))

    def test_split_args(self):
        args, query, hidden = _split_args(["app", "--hidden", "--play", "x", "-v"])
        self.assertEqual(args, ["app", "-v"])
        self.assertEqual(query, "x")
        self.assertTrue(hidden)


class PlaylistSortTest(unittest.TestCase):
    """Ordenação das faixas no detalhe da playlist."""

    def setUp(self):
        from ytmtray.ui.playlists import _pl_filter, _pl_sorted

        self.sort = _pl_sorted
        self.filter = _pl_filter
        self.tracks = [
            Track("a1", "Zebra", "Ana", "B", 200),
            Track("b2", "Árvore", "Zé", "A", 130),
            Track("c3", "barco", "Bia", "C", 300),
            Track("d4", "Céu", "Ana", "A", 90),
        ]

    def titles(self, order):
        return [t.title for t in self.sort(self.tracks, order)]

    def titles_desc(self, order):
        return [t.title for t in self.sort(self.tracks, order, True)]

    def test_default_mantem_ordem_da_api(self):
        self.assertEqual(self.titles("default"), ["Zebra", "Árvore", "barco", "Céu"])

    def test_titulo_ignora_caixa_e_acento(self):
        self.assertEqual(self.titles("title"), ["Árvore", "barco", "Céu", "Zebra"])

    def test_artista_e_album(self):
        self.assertEqual(self.titles("artist"), ["Céu", "Zebra", "barco", "Árvore"])
        self.assertEqual(self.titles("album"), ["Árvore", "Céu", "Zebra", "barco"])

    def test_duracao_numerica(self):
        self.assertEqual(self.titles("duration"), ["Céu", "Árvore", "Zebra", "barco"])

    def test_decrescente_inverte(self):
        self.assertEqual(self.titles_desc("title"), ["Zebra", "Céu", "barco", "Árvore"])
        self.assertEqual(
            self.titles_desc("duration"), ["barco", "Zebra", "Árvore", "Céu"])

    def test_busca_filtra_titulo_artista_e_album(self):
        # sem acento/caixa e casando em qualquer um dos três campos
        self.assertEqual(
            [t.title for t in self.filter(self.tracks, "ze")], ["Zebra", "Árvore"])
        self.assertEqual([t.title for t in self.filter(self.tracks, "bar")], ["barco"])
        self.assertEqual([t.title for t in self.filter(self.tracks, "ceu")], ["Céu"])
        self.assertEqual(
            [t.title for t in self.filter(self.tracks, "ana")], ["Zebra", "Céu"])
        self.assertEqual(self.filter(self.tracks, ""), self.tracks)
        self.assertEqual(self.filter(self.tracks, "nada"), [])

    def test_padrao_decrescente_inverte_a_ordem_da_api(self):
        self.assertEqual(
            self.titles_desc("default"), ["Céu", "barco", "Árvore", "Zebra"])

    def test_nao_altera_lista_original(self):
        self.sort(self.tracks, "title")
        self.assertEqual(self.tracks[0].title, "Zebra")


class PlaylistInfoTest(unittest.TestCase):
    def test_converte_campos_e_maior_capa(self):
        info = _playlist_info(
            {
                "playlistId": "PL1",
                "title": "Minha lista",
                "count": "12",
                "thumbnails": [
                    {"url": "small", "width": 60},
                    {"url": "big", "width": 226},
                ],
                "updated": "2024-05-01",
            }
        )
        self.assertEqual(info["id"], "PL1")
        self.assertEqual(info["count"], 12)
        self.assertEqual(info["cover"], "big")
        self.assertEqual(info["updated"], "2024-05-01")
        self.assertFalse(info["liked"])

    def test_liked_por_id_e_por_titulo(self):
        self.assertTrue(_playlist_info({"playlistId": "LM", "title": "x"})["liked"])
        self.assertTrue(
            _playlist_info({"playlistId": "P", "title": "Liked Music"})["liked"]
        )
        self.assertTrue(
            _playlist_info({"playlistId": "P", "title": "Músicas curtidas"})["liked"]
        )
        self.assertFalse(
            _playlist_info({"playlistId": "P", "title": "Curtidas antigas"})["liked"]
        )
        self.assertEqual(_playlist_info({"playlistId": "P"})["count"], 0)
        self.assertEqual(_playlist_info({"playlistId": "P"})["cover"], "")
        self.assertEqual(
            _playlist_info({"playlistId": "P", "count": "1,080"})["count"], 1080
        )


class _FakeLibraryYT:
    def get_library_playlists(self, limit=25):
        return [
            {
                "playlistId": "P1",
                "title": "Alpha",
                "count": "3",
                "thumbnails": [
                    {"url": "u60", "width": 60},
                    {"url": "u226", "width": 226},
                ],
            },
            {"playlistId": "LM", "title": "Liked Music", "count": "10"},
            {"playlistId": "P2", "title": "Músicas curtidas", "count": "x"},
            {"playlistId": "", "title": "sem id"},
        ]


class PlaylistCacheTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.b._ensure_yt = lambda: _FakeLibraryYT()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "playlists.json")
        patches = [
            mock.patch.object(backend_mod, "CACHE_DIR", self.tmp.name),
            mock.patch.object(backend_mod, "PLAYLISTS_CACHE", self.cache),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_refresh_grava_e_preserva_ordem(self):
        out = _run_once(self.b.refresh_playlists)
        self.assertEqual([p["id"] for p in out], ["P1", "LM", "P2"])
        self.assertEqual(out[0]["cover"], "u226")
        self.assertTrue(out[1]["liked"])
        self.assertTrue(out[2]["liked"])
        self.assertEqual(out[2]["count"], 0)
        self.assertEqual(self.b.playlists_cached(), out)
        self.assertEqual(os.listdir(self.tmp.name), ["playlists.json"])

    def test_cache_ausente_retorna_lista_vazia(self):
        self.assertEqual(self.b.playlists_cached(), [])

    def test_cache_corrompido_retorna_lista_vazia(self):
        with open(self.cache, "w", encoding="utf-8") as fh:
            fh.write("{nao e json")
        self.assertEqual(self.b.playlists_cached(), [])


class _FakePlaylistPages:
    def __init__(self):
        self.pages = {
            None: ([{"videoId": "a"}, {"videoId": "b"}], "t1", 5),
            "t1": ([{"videoId": "c"}, {"videoId": "d"}], "t2", None),
            "t2": ([{"videoId": "e"}], None, None),
        }
        self.calls = []

    def __call__(self, _yt, _pid, token):
        self.calls.append(token)
        return self.pages[token]


class PlaylistPageTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.b._ensure_yt = lambda: object()
        self.pages = _FakePlaylistPages()
        self.b._fetch_playlist_page = self.pages

    def page(self, offset, limit, pid="P"):
        return _run_once(
            lambda done: self.b.playlist_page(pid, offset, limit, done)
        )

    def test_pagina_incremental_sem_rebaixar(self):
        first = self.page(0, 2)
        self.assertEqual([t.video_id for t in first["tracks"]], ["a", "b"])
        self.assertEqual(first["total"], 5)
        self.assertTrue(first["has_more"])

        second = self.page(2, 2)
        self.assertEqual([t.video_id for t in second["tracks"]], ["c", "d"])
        self.assertTrue(second["has_more"])

        third = self.page(4, 5)
        self.assertEqual([t.video_id for t in third["tracks"]], ["e"])
        self.assertFalse(third["has_more"])
        self.assertEqual(self.pages.calls, [None, "t1", "t2"])

    def test_cache_evita_rede_ao_reabrir(self):
        self.page(0, 100)  # baixa a playlist inteira (5 faixas) e cacheia
        self.assertEqual(len(self.pages.calls), 3)

        again = self.page(0, 2)
        self.assertEqual([t.video_id for t in again["tracks"]], ["a", "b"])
        self.assertEqual(len(self.pages.calls), 3)  # veio do cache

    def test_cache_completo_nao_tem_mais_paginas(self):
        self.page(0, 100)
        again = self.page(0, 100)
        self.assertEqual(again["total"], 5)
        self.assertFalse(again["has_more"])

    def test_cancel_prefetch_solta_a_memoria(self):
        self.page(0, 100)
        self.assertIn("P", self.b._playlist_state)

        self.b.cancel_prefetch()
        self.assertNotIn("P", self.b._playlist_state)
        self.page(0, 1)
        self.assertEqual(len(self.pages.calls), 4)  # voltou para a rede

    def test_prefetch_baixa_a_playlist_inteira(self):
        self.b.prefetch_playlist("P")
        for _ in range(200):
            if self.b._playlist_state.get("P", {}).get("done"):
                break
            time.sleep(0.01)
        entry = self.b._playlist_state.get("P") or {}
        self.assertTrue(entry.get("done"))
        self.assertEqual(
            [t.video_id for t in entry["tracks"]], ["a", "b", "c", "d", "e"])

    def test_abort_prefetch_no_meio_nao_rebaixa(self):
        # prefetch baixa a 1ª página, aborta, e a UI continua da 2ª
        self.b._playlist_page_sync("P", 0, 2, prefetch=True)
        self.b.abort_prefetch()
        self.b._playlist_page_fallback = mock.Mock(
            side_effect=AssertionError("nao deveria cair no fallback"))

        a = self.page(0, 2)
        b = self.page(2, 2)
        c = self.page(4, 2)
        self.assertEqual([t.video_id for t in a["tracks"]], ["a", "b"])
        self.assertEqual([t.video_id for t in b["tracks"]], ["c", "d"])
        self.assertEqual([t.video_id for t in c["tracks"]], ["e"])
        self.assertFalse(c["has_more"])
        self.assertEqual(self.pages.calls, [None, "t1", "t2"])

    def test_teto_de_tres_playlists_no_cache(self):
        for pid in ("P1", "P2", "P3", "P4"):
            self.page(0, 1, pid=pid)
        self.assertEqual(sorted(self.b._playlist_state), ["P2", "P3", "P4"])

    def test_lru_nao_descarta_playlist_fixada(self):
        self.b.pin_playlist("P1")
        for pid in ("P1", "P2", "P3", "P4"):
            self.page(0, 1, pid=pid)
        self.assertIn("P1", self.b._playlist_state)
        self.assertNotIn("P2", self.b._playlist_state)

    def test_cached_page_le_sob_lock_da_playlist(self):
        self.page(0, 5)  # deixa o estado completo em memória
        eventos = []

        class _Ctx:
            def __enter__(self):
                eventos.append("enter")

            def __exit__(self, *_a):
                eventos.append("exit")

        self.b._lock_for = lambda _pid: _Ctx()
        out = self.b._playlist_page_sync("P", 0, 2)
        self.assertEqual([t.video_id for t in out["tracks"]], ["a", "b"])
        self.assertEqual(eventos, ["enter", "exit"])

    def test_ytmusicapi_usa_lock_de_sessao(self):
        import threading

        from ytmtray.backend import _LockedYT

        lock = threading.RLock()

        class _YT:
            def chamar(self):
                return lock._is_owned()

        yt = _LockedYT(_YT(), lock)
        self.assertTrue(yt.chamar())
        self.assertFalse(lock._is_owned())

    def test_hover_preempta_o_prefetch_em_curso(self):
        self.b._playlist_page_sync("A", 0, 1, prefetch=True)
        self.b._prefetch_current = "A"
        gen = self.b._prefetch_gen
        self.b.prefetch_playlist("B", priority=True)
        self.assertEqual(self.b._prefetch_queue, ["B"])
        self.assertEqual(self.b._prefetch_gen, gen + 1)

    def test_prefetch_nao_rebaixa_playlist_pronta(self):
        self.page(0, 100)
        calls = len(self.pages.calls)
        self.b.prefetch_playlist("P")
        self.assertEqual(len(self.pages.calls), calls)
        self.assertTrue(self.b._playlist_state["P"]["done"])

    def test_offset_menor_que_o_lote_nao_perde_faixas(self):
        first = self.page(0, 1)
        self.assertEqual([t.video_id for t in first["tracks"]], ["a"])
        self.assertTrue(first["has_more"])
        second = self.page(1, 1)
        self.assertEqual([t.video_id for t in second["tracks"]], ["b"])
        third = self.page(2, 1)
        self.assertEqual([t.video_id for t in third["tracks"]], ["c"])
        # veio do mesmo lote inicial, sem outra requisição
        self.assertEqual(self.pages.calls, [None, "t1"])

    def test_offset_sem_estado_usa_fallback(self):
        class _YT:
            def __init__(self):
                self.limits = []

            def get_playlist(self, pid, limit=100):
                self.limits.append((pid, limit))
                return {
                    "trackCount": 10,
                    "tracks": [{"videoId": str(i)} for i in range(10)],
                }

        yt = _YT()
        self.b._ensure_yt = lambda: yt
        page = self.page(4, 3)
        self.assertEqual([t.video_id for t in page["tracks"]], ["4", "5", "6"])
        self.assertEqual(page["total"], 10)
        self.assertTrue(page["has_more"])
        self.assertEqual(yt.limits, [("P", 7)])


class UiWidgetsTest(unittest.TestCase):
    def test_sort_da_playlist_carrega_todas_as_paginas(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        offsets = []

        def fake_page(_self, _pid, offset, limit, cb):
            offsets.append(offset)
            chunk = tracks[offset:offset + limit]
            cb({
                "tracks": chunk,
                "total": len(tracks),
                "has_more": offset + limit < len(tracks),
            })

        b = Backend()
        b.check_auth = lambda _cb: None
        with mock.patch.object(Backend, "playlist_page", fake_page):
            popup = Popup(None, b)
            popup.set_expanded(True, tab="library", animate=False)
            popup._open_playlist_detail({"id": "PL1", "title": "Grande"})
            popup.pl_sort.set_selected(1)          # Título
            popup.pl_desc_btn.set_active(True)     # Decrescente
            titles = [
                popup.pl_store.get_item(i).track.title
                for i in range(popup.pl_store.get_n_items())
            ]

        # sort precisa ordenar o conjunto inteiro numa única chamada ao backend
        self.assertEqual(offsets, [0, 100, 200])
        self.assertEqual(len(titles), 250)
        self.assertEqual(titles[0], "Faixa 249")
        self.assertEqual(titles[-1], "Faixa 000")
        self.assertEqual(popup._pl_view[0].title, "Faixa 249")
        # terminou de carregar: não fica "N de total" (total da API conta faixas
        # indisponíveis, então o número final pode ser menor)
        self.assertEqual(popup.pl_detail_header.get_subtitle(), "250 músicas")

    def test_detalhe_carrega_tudo_sozinho_e_filtra(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        offsets = []

        def fake_page(_self, _pid, offset, limit, cb):
            offsets.append(offset)
            chunk = tracks[offset:offset + limit]
            cb({
                "tracks": chunk,
                "total": len(tracks),
                "has_more": offset + limit < len(tracks),
            })

        b = Backend()
        b.check_auth = lambda _cb: None
        with mock.patch.object(Backend, "playlist_page", fake_page):
            popup = Popup(None, b)
            popup.set_expanded(True, tab="library", animate=False)
            # sem escolher ordenação: o detalhe carrega o resto sozinho
            popup._open_playlist_detail({"id": "PL1", "title": "Grande"})

            self.assertEqual(offsets, [0, 100, 200])
            self.assertEqual(popup.pl_store.get_n_items(), 250)
            self.assertEqual(popup.pl_detail_header.get_subtitle(), "250 músicas")

            # busca é local: filtra sem chamar a API de novo
            popup.pl_track_filter.set_text("Faixa 24")
            popup._pl_filter_changed()
            self.assertEqual(offsets, [0, 100, 200])
            self.assertEqual(popup.pl_store.get_n_items(), 10)
            self.assertEqual(popup.pl_detail_header.get_subtitle(), "10 de 250")

            popup.pl_track_filter.set_text("zzz")
            popup._pl_filter_changed()
            self.assertEqual(popup.pl_store.get_n_items(), 0)
            self.assertEqual(popup.pl_detail_header.get_subtitle(), "Nada encontrado")

            # limpar a busca volta ao conjunto inteiro
            popup.pl_track_filter.set_text("")
            popup._pl_filter_changed()
            self.assertEqual(popup.pl_store.get_n_items(), 250)

    def test_busca_avisa_enquanto_o_resto_carrega(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        pend = []

        def fake_page(_self, _pid, offset, limit, cb):
            if offset == 0:
                cb({"tracks": tracks[:100], "total": 250, "has_more": True})
            else:
                pend.append(cb)

        b = Backend()
        b.check_auth = lambda _cb: None
        with mock.patch.object(Backend, "playlist_page", fake_page):
            popup = Popup(None, b)
            popup.set_expanded(True, tab="library", animate=False)
            popup._open_playlist_detail({"id": "PL1", "title": "Grande"})
            self.assertEqual(len(pend), 1)

            # busca numa faixa que ainda não chegou: precisa avisar
            popup.pl_track_filter.set_text("Faixa 24")
            popup._pl_filter_changed()
            self.assertEqual(popup.pl_store.get_n_items(), 0)
            self.assertEqual(
                popup.pl_detail_header.get_subtitle(), "Buscando… 100 de 250")
            self.assertTrue(popup.pl_filter_spin.get_visible())

            pend[0]({"tracks": tracks[100:], "total": 250, "has_more": False})
            self.assertEqual(
                popup.pl_detail_header.get_subtitle(), "10 de 250")
            self.assertFalse(popup.pl_filter_spin.get_visible())

    def test_hover_tem_debounce_e_so_o_ultimo_prefetca(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        pedidos = []
        b.prefetch_playlist = lambda pid, priority=False: pedidos.append(pid)

        popup = Popup(None, b)
        popup.set_expanded(True, tab="library", animate=False)
        # mouse atravessando três linhas em menos de 250 ms
        popup._pl_hover("P1")
        popup._pl_hover("P2")
        popup._pl_hover("P3")
        _run_once(lambda done: GLib.timeout_add(400, lambda: (done(None), False)[-1]))
        self.assertEqual(pedidos, ["P3"])

    def test_capa_mantem_tamanho_fixo_entre_abas(self):
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import GdkPixbuf, Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 120, 80)
        _, png = pb.save_to_bufferv("png", [], [])

        b = Backend()
        b.check_auth = lambda _cb: None
        popup = Popup(None, b)
        # state.json do usuário pode abrir expandido: garante o estado recolhido
        popup.set_expanded(False, animate=False)
        popup.cover.set_bytes(png)

        self.assertEqual(popup.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 64)
        self.assertEqual(popup.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 64)

        popup.set_expanded(True, tab="search", animate=False)
        for tab in ("search", "queue", "library", "search"):
            popup._open_tab(tab)
            self.assertEqual(
                popup.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 40
            )
            self.assertEqual(
                popup.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 40
            )

        popup.set_expanded(False, animate=False)
        self.assertEqual(popup.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 64)
        self.assertEqual(popup.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 64)


class QueueOrderTest(unittest.TestCase):
    def test_play_radio_anexa_sem_apagar_mudancas_da_fila(self):
        import threading

        b = Backend()
        b._play_index = lambda i: None
        started = threading.Event()
        release = threading.Event()

        class _YT:
            def get_watch_playlist(self, **_kw):
                started.set()
                release.wait(timeout=2)
                return {"tracks": [
                    {"videoId": "r1", "title": "r1"},
                    {"videoId": "r2", "title": "r2"},
                ]}

        b._ensure_yt = lambda: _YT()
        b.play_radio(Track("v0", "t0"))
        self.assertTrue(started.wait(timeout=1))
        # o usuário mexe na fila antes de a rádio chegar
        b.enqueue(Track("x", "x"))
        release.set()
        loop = GLib.MainLoop()

        def esperar():
            if len(b.queue) >= 3:
                loop.quit()
                return False
            return True

        GLib.timeout_add(20, esperar)
        GLib.timeout_add_seconds(2, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual([t.title for t in b.queue], ["t0", "x", "r1", "r2"])

    def test_lista_da_fila_segue_a_ordem_real(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._play_index = lambda i: None
        b.queue = [Track(f"v{i}", f"t{i}") for i in range(4)]
        b.index = 1
        popup = Popup(None, b)
        popup._ensure_page("queue")
        popup._refresh_queue()

        def titulos():
            out = []

            def rotulo(w):
                if isinstance(w, Gtk.Label):
                    return w.get_text()
                c = w.get_first_child()
                while c:
                    t = rotulo(c)
                    if t:
                        return t
                    c = c.get_next_sibling()
                return None

            r = popup.queue_list.get_first_child()
            while r:
                out.append(rotulo(r))
                r = r.get_next_sibling()
            return out

        self.assertEqual(titulos(), ["t0", "t1", "t2", "t3"])
        # ao mudar a ordem, a lista exibida acompanha a fila e "próxima"
        # continua sendo a linha logo abaixo da atual
        b.move(3, 0)
        popup._refresh_queue()
        self.assertEqual(titulos(), ["t3", "t0", "t1", "t2"])
        prox = b._next_index(wrap=False)
        self.assertEqual(titulos()[b.index + 1], b.queue[prox].title)


class ThreadPoolTest(unittest.TestCase):
    def test_async_usa_pool_de_trabalho(self):
        b = Backend()
        submits = []

        class _Pool:
            def submit(self, fn, *a, **k):
                submits.append(fn)

        b._work_pool = _Pool()
        out = []
        b._async(lambda x: x + 1, 1, done=lambda v: out.append(v))
        self.assertEqual(len(submits), 1)
        submits[0]()
        loop = GLib.MainLoop()

        def esperar():
            if out:
                loop.quit()
                return False
            return True

        GLib.timeout_add(10, esperar)
        GLib.timeout_add_seconds(1, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual(out, [2])

    def test_fetch_bytes_deduplica_url_em_voo(self):
        import threading
        import urllib.request

        b = Backend()
        start = threading.Event()
        release = threading.Event()
        chamadas = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self):
                return b"img"

        def fake_open(url, timeout=15):
            chamadas.append(url)
            start.set()
            release.wait(timeout=2)
            return _Resp()

        out = []
        with mock.patch.object(urllib.request, "urlopen", fake_open):
            b.fetch_bytes("http://x/capa", lambda d: out.append(("a", d)))
            b.fetch_bytes("http://x/capa", lambda d: out.append(("b", d)))
            self.assertTrue(start.wait(timeout=1))
            release.set()
            loop = GLib.MainLoop()

            def esperar():
                if len(out) >= 2:
                    loop.quit()
                    return False
                return True

            GLib.timeout_add(20, esperar)
            GLib.timeout_add_seconds(2, lambda: (loop.quit(), False)[-1])
            loop.run()
        self.assertEqual(chamadas, ["http://x/capa"])
        self.assertEqual(sorted(out), [("a", b"img"), ("b", b"img")])


class AtomicWriteTest(unittest.TestCase):
    def test_grava_json_criando_diretorio_e_permissao(self):
        import json

        from ytmtray.storage import write_json_atomic

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "state.json")
            write_json_atomic(path, {"a": 1}, mode=0o600)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"a": 1})
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            # o .tmp some depois do replace
            self.assertEqual(os.listdir(os.path.dirname(path)), ["state.json"])

    def test_falha_no_meio_preserva_arquivo_antigo(self):
        import json

        from ytmtray.storage import write_json_atomic

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            write_json_atomic(path, {"ok": True})
            with self.assertRaises(TypeError):
                write_json_atomic(path, {"x": object()})
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"ok": True})


class PollingTest(unittest.TestCase):
    def test_intervalo_do_snapshot_por_estado(self):
        self.assertEqual(_snapshot_delay(True, True), 500)
        self.assertEqual(_snapshot_delay(False, True), 1000)
        self.assertEqual(_snapshot_delay(False, False), 2000)

    def test_tick_para_com_popup_fechado_e_volta_ao_mostrar(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._play_index = lambda _i: None
        popup = Popup(None, b)

        def roda(ms=60):
            loop = GLib.MainLoop()
            GLib.timeout_add(ms, lambda: (loop.quit(), False)[-1])
            GLib.timeout_add_seconds(1, lambda: (loop.quit(), False)[-1])
            loop.run()

        popup.present()
        roda()
        self.assertNotEqual(popup._tick_id, 0)
        popup.hide()
        roda()
        self.assertEqual(popup._tick_id, 0)


class ShuffleCacheTest(unittest.TestCase):
    def test_playlist_cached_tracks_so_quando_completa(self):
        b = Backend()
        b._playlist_state["P"] = {"tracks": [Track("a", "a")], "done": False}
        self.assertIsNone(b.playlist_cached_tracks("P"))
        b._playlist_state["P"] = {"tracks": [Track("a", "a")], "done": True}
        self.assertEqual([t.video_id for t in b.playlist_cached_tracks("P")], ["a"])
        self.assertIsNone(b.playlist_cached_tracks("outra"))

    def test_shuffle_usa_cache_completo_quando_existe(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._playlist_state["P"] = {
            "tracks": [Track(f"v{i}", f"t{i}") for i in range(5)],
            "done": True,
        }
        popup = Popup(None, b)
        tocadas = []
        popup._play_loaded = lambda tracks, shuffle=False: tocadas.append(
            ([t.title for t in tracks], shuffle))
        popup._pl_shuffle({"id": "P", "title": "Grande"})
        self.assertEqual(len(tocadas), 1)
        self.assertEqual(len(tocadas[0][0]), 5)
        self.assertTrue(tocadas[0][1])

    def test_shuffle_sem_cache_pede_100(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        pedidos = []
        b.playlist_page = lambda pid, offset, limit, cb: pedidos.append((pid, offset, limit))
        popup = Popup(None, b)
        popup._pl_shuffle({"id": "P", "title": "Grande"})
        self.assertEqual(pedidos, [("P", 0, 100)])


class BlurPrefsTest(unittest.TestCase):
    def test_popup_nao_sobrescreve_preferencias_globais_do_bms(self):
        from ytmtray.ui import popup as popup_mod

        settings = mock.Mock()
        settings.get_boolean.side_effect = lambda k: {
            "blur": True,
            "enable-all": False,
        }[k]
        settings.get_strv.return_value = ["dev.yan.ytmtray", "ytmtray"]
        settings.get_int.return_value = 16
        root = mock.Mock()
        root.get_boolean.return_value = False

        def fake_settings(name=popup_mod.BMS_SCHEMA):
            return root if name == popup_mod.BMS_ROOT_SCHEMA else settings

        backend = Backend()
        backend.check_auth = lambda _cb: None
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gio, Gtk

        app = Gtk.Application(application_id="dev.yan.blurprefs1",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        with mock.patch.object(popup_mod, "_blur_shell_settings", side_effect=fake_settings), \
                mock.patch.object(popup_mod, "_power_saver_active", return_value=False):
            popup = popup_mod.Popup(app, backend)
        self.assertIn("popup-card-blur", popup.get_child().get_css_classes())
        settings.set_boolean.assert_not_called()
        settings.set_int.assert_not_called()
        settings.set_strv.assert_not_called()

    def test_popup_garante_whitelist_quando_falta(self):
        from ytmtray.ui import popup as popup_mod

        settings = mock.Mock()
        settings.get_boolean.side_effect = lambda k: {
            "blur": True,
            "enable-all": False,
        }[k]
        settings.get_strv.return_value = []
        root = mock.Mock()
        root.get_boolean.return_value = False

        def fake_settings(name=popup_mod.BMS_SCHEMA):
            return root if name == popup_mod.BMS_ROOT_SCHEMA else settings

        backend = Backend()
        backend.check_auth = lambda _cb: None
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gio, Gtk

        app = Gtk.Application(application_id="dev.yan.blurprefs2",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        with mock.patch.object(popup_mod, "_blur_shell_settings", side_effect=fake_settings):
            popup_mod.Popup(app, backend)
        settings.set_strv.assert_called_once_with(
            "whitelist", ["dev.yan.ytmtray", "ytmtray"])


class BlurFallbackTest(unittest.TestCase):
    """O popup fica opaco quando o Blur my Shell pausa o blur no modo economia."""

    def _available(self, blur=True, power_saver=True, energy=False):
        from ytmtray.ui import popup as popup_mod

        apps = mock.Mock(get_boolean=lambda _k: blur)
        root = mock.Mock(get_boolean=lambda _k: power_saver)
        with mock.patch.object(
            popup_mod,
            "_blur_shell_settings",
            side_effect=lambda name=popup_mod.BMS_SCHEMA: (
                root if name == popup_mod.BMS_ROOT_SCHEMA else apps
            ),
        ), mock.patch.object(popup_mod, "_power_saver_active", return_value=energy):
            return popup_mod.Popup._blur_available(
                mock.Mock(get_application=lambda: True)
            )

    def test_modo_economia_pausa_o_blur(self):
        self.assertTrue(self._available(energy=False))
        self.assertFalse(self._available(energy=True))
        self.assertFalse(self._available(blur=False))

    def test_bms_sem_power_saver_ignora_o_modo(self):
        self.assertTrue(self._available(power_saver=False, energy=True))

    def test_raio_tem_fonte_unica(self):
        from ytmtray.ui.common import CSS, POPUP_RADIUS

        self.assertIn(f"border-radius: {POPUP_RADIUS}px", CSS)
        self.assertNotIn("__POPUP_RADIUS__", CSS)
        # props repetidas moram só na base; o estado opaco sobrescreve só o fundo
        opaque = CSS.split(".popup-card.popup-card-opaque {")[1].split("}")[0]
        self.assertNotIn("border:", opaque)
        self.assertNotIn("box-shadow", opaque)
        self.assertNotIn("box-shadow", CSS.split(".popup-card {")[1].split("}")[0])

    def test_popup_fica_opaco_e_arredondado_sem_blur(self):
        from ytmtray.ui import popup as popup_mod

        backend = Backend()
        backend.check_auth = lambda _cb: None
        with mock.patch.object(popup_mod.Popup, "_blur_available", return_value=False):
            popup = popup_mod.Popup(None, backend)
        card = popup.get_child()
        self.assertIn("popup-card-opaque", card.get_css_classes())
        self.assertNotIn("popup-card-blur", card.get_css_classes())
        self.assertEqual(card.get_margin_top(), 0)
        # janela transparente mesmo sem blur: senão os cantos viram retângulo
        self.assertIn("popup-window-transparent", popup.get_css_classes())


if __name__ == "__main__":
    unittest.main()
