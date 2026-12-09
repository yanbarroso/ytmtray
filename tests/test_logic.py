"""Testes das partes puras/lógicas: fila, cache, auth e argumentos."""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from gi.repository import GLib

from ytmtray.auth import _from_curl
from ytmtray.backend import Backend, Track, _track_from_api
from ytmtray.main import _split_args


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



class _MpvStub:
    """Dublê do mpv: só o que o snapshot lê."""

    def __init__(self):
        self.pause = True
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

    def test_split_args(self):
        args, query, hidden = _split_args(["app", "--hidden", "--play", "x", "-v"])
        self.assertEqual(args, ["app", "-v"])
        self.assertEqual(query, "x")
        self.assertTrue(hidden)


if __name__ == "__main__":
    unittest.main()
