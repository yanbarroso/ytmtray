"""Testes de playlists: sort, cache, paginação e shuffle."""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


from tests._helpers import _run_once
from ytmtray.backend import Backend, Track
from ytmtray.core import ytm as ytm_mod
from ytmtray.core.ytm import _playlist_info


class PlaylistSortTest(unittest.TestCase):
    """Ordenação das faixas no detalhe da playlist."""

    def setUp(self):
        from ytmtray.ui.playlist_detail import _pl_filter, _pl_sorted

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

    def test_norm_unica_e_cached(self):
        from ytmtray.ui import playlist_detail, playlists
        from ytmtray.ui.common import _norm

        self.assertIs(playlists._norm, _norm)
        self.assertIs(playlist_detail._norm, _norm)
        self.assertEqual(_norm("Árvore"), "arvore")
        self.assertIs(_norm("Árvore"), _norm("Árvore"))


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
        self.b.ytm.ensure_yt = lambda: _FakeLibraryYT()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "playlists.json")
        patches = [
            mock.patch.object(ytm_mod, "CACHE_DIR", self.tmp.name),
            mock.patch.object(ytm_mod, "PLAYLISTS_CACHE", self.cache),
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
        self.b.ytm.ensure_yt = lambda: object()
        self.pages = _FakePlaylistPages()
        self.b.ytm._fetch_playlist_page = self.pages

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
        self.assertIn("P", self.b.ytm._playlist_state)

        self.b.cancel_prefetch()
        self.assertNotIn("P", self.b.ytm._playlist_state)
        self.page(0, 1)
        self.assertEqual(len(self.pages.calls), 4)  # voltou para a rede

    def test_prefetch_baixa_a_playlist_inteira(self):
        self.b.prefetch_playlist("P")
        for _ in range(200):
            if self.b.ytm._playlist_state.get("P", {}).get("done"):
                break
            time.sleep(0.01)
        entry = self.b.ytm._playlist_state.get("P") or {}
        self.assertTrue(entry.get("done"))
        self.assertEqual(
            [t.video_id for t in entry["tracks"]], ["a", "b", "c", "d", "e"])

    def test_abort_prefetch_no_meio_nao_rebaixa(self):
        # prefetch baixa a 1ª página, aborta, e a UI continua da 2ª
        self.b.ytm._playlist_page_sync("P", 0, 2, prefetch=True)
        self.b.abort_prefetch()
        self.b.ytm._playlist_page_fallback = mock.Mock(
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
        self.assertEqual(sorted(self.b.ytm._playlist_state), ["P2", "P3", "P4"])

    def test_lru_nao_descarta_playlist_fixada(self):
        self.b.pin_playlist("P1")
        for pid in ("P1", "P2", "P3", "P4"):
            self.page(0, 1, pid=pid)
        self.assertIn("P1", self.b.ytm._playlist_state)
        self.assertNotIn("P2", self.b.ytm._playlist_state)

    def test_cached_page_le_sob_lock_da_playlist(self):
        self.page(0, 5)  # deixa o estado completo em memória
        eventos = []

        class _Ctx:
            def __enter__(self):
                eventos.append("enter")

            def __exit__(self, *_a):
                eventos.append("exit")

        self.b.ytm._lock_for = lambda _pid: _Ctx()
        out = self.b.ytm._playlist_page_sync("P", 0, 2)
        self.assertEqual([t.video_id for t in out["tracks"]], ["a", "b"])
        self.assertEqual(eventos, ["enter", "exit"])

    def test_ytmusicapi_usa_lock_de_sessao(self):
        import threading

        from ytmtray.core.ytm import _LockedYT

        lock = threading.RLock()

        class _YT:
            def chamar(self):
                return lock._is_owned()

        yt = _LockedYT(_YT(), lock)
        self.assertTrue(yt.chamar())
        self.assertFalse(lock._is_owned())

    def test_hover_preempta_o_prefetch_em_curso(self):
        self.b.ytm._playlist_page_sync("A", 0, 1, prefetch=True)
        self.b.ytm._prefetch_current = "A"
        gen = self.b.ytm._prefetch_gen
        self.b.prefetch_playlist("B", priority=True)
        self.assertEqual(self.b.ytm._prefetch_queue, ["B"])
        self.assertEqual(self.b.ytm._prefetch_gen, gen + 1)

    def test_prefetch_nao_rebaixa_playlist_pronta(self):
        self.page(0, 100)
        calls = len(self.pages.calls)
        self.b.prefetch_playlist("P")
        self.assertEqual(len(self.pages.calls), calls)
        self.assertTrue(self.b.ytm._playlist_state["P"]["done"])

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
        self.b.ytm.ensure_yt = lambda: yt
        page = self.page(4, 3)
        self.assertEqual([t.video_id for t in page["tracks"]], ["4", "5", "6"])
        self.assertEqual(page["total"], 10)
        self.assertTrue(page["has_more"])
        self.assertEqual(yt.limits, [("P", 7)])


class ShuffleCacheTest(unittest.TestCase):
    def test_playlist_cached_tracks_so_quando_completa(self):
        b = Backend()
        b.ytm._playlist_state["P"] = {"tracks": [Track("a", "a")], "done": False}
        self.assertIsNone(b.playlist_cached_tracks("P"))
        b.ytm._playlist_state["P"] = {"tracks": [Track("a", "a")], "done": True}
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
        b.ytm._playlist_state["P"] = {
            "tracks": [Track(f"v{i}", f"t{i}") for i in range(5)],
            "done": True,
        }
        popup = Popup(None, b)
        tocadas = []
        popup._play_loaded = lambda tracks, shuffle=False: tocadas.append(
            ([t.title for t in tracks], shuffle))
        popup.tab("library").shuffle({"id": "P", "title": "Grande"})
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
        popup.tab("library").shuffle({"id": "P", "title": "Grande"})
        self.assertEqual(pedidos, [("P", 0, 100)])

    def test_botao_shuffle_da_lista_dispara_shuffle(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        popup = Popup(None, b)
        tab = popup.tab("library")
        chamadas = []
        tab.shuffle = lambda item: chamadas.append(item)
        row = tab._playlist_row({"id": "P", "title": "Grande", "count": 5})

        def achar_botao(w):
            if isinstance(w, Gtk.Button) and w.get_tooltip_text() == "Embaralhar":
                return w
            c = w.get_first_child()
            while c:
                achado = achar_botao(c)
                if achado:
                    return achado
                c = c.get_next_sibling()
            return None

        botao = achar_botao(row)
        self.assertIsNotNone(botao)
        botao.emit("clicked")
        self.assertEqual([i["id"] for i in chamadas], ["P"])
