"""Testes do snapshot MPRIS."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


from gi.repository import GLib

from ytmtray.backend import Backend, Track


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

    def test_capa_buscada_sem_popup_e_ao_trocar_faixa(self):
        import tempfile
        from unittest import mock

        pedidos = []
        self.b.fetch_bytes = lambda url, cb: (pedidos.append(url), cb(b"img-" + url.encode()))
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(GLib, "get_user_cache_dir", return_value=tmp):
                self.b.queue = [
                    Track("v1", "Song", "Art", duration=100, thumbnail="http://x/1"),
                    Track("v2", "Song 2", "Art", duration=100, thumbnail="http://x/2"),
                ]
                self.b.index = 0
                self.b.update_snapshot()
                self.assertEqual(pedidos, ["http://x/1"])
                self.assertIn(("title",), self.events)
                self.assertTrue(os.path.exists(os.path.join(tmp, "ytmtray", "cover-v1.img")))
                self.assertTrue(self.b.snapshot["art"].endswith("cover-v1.img"))

                self.events.clear()
                self.b.index = 1
                self.b.update_snapshot()
                self.assertEqual(pedidos, ["http://x/1", "http://x/2"])
                self.assertTrue(self.b.snapshot["art"].endswith("cover-v2.img"))
                self.assertIn(("title",), self.events)

                # voltar para faixa com capa em cache não baixa de novo
                self.events.clear()
                self.b.index = 0
                self.b.update_snapshot()
                self.assertEqual(pedidos, ["http://x/1", "http://x/2"])
                self.assertTrue(self.b.snapshot["art"].endswith("cover-v1.img"))


class AdapterTest(unittest.TestCase):
    def test_seek_absoluto_e_can_go_next_no_fim(self):
        from ytmtray.mpris import build_adapter

        b = Backend()
        adapter = build_adapter(b)
        seeks = []
        b.seek = lambda s: seeks.append(s)
        adapter.seek(12_500_000)
        adapter.seek(-1_000_000)
        loop = GLib.MainLoop()

        def esperar():
            if len(seeks) >= 2:
                loop.quit()
                return False
            return True

        GLib.timeout_add(10, esperar)
        GLib.timeout_add_seconds(1, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual(seeks, [12.5, 0.0])
        self.assertFalse(hasattr(adapter, "set_position"))

        b.queue = [Track("a", "a"), Track("b", "b")]
        b.index = 1
        b.repeat = "all"
        b.shuffle = False
        self.assertFalse(adapter.can_go_next())
        b.shuffle = True
        self.assertTrue(adapter.can_go_next())

    def test_shuffle_e_loop_pelo_adapter(self):
        from mpris_server import LoopStatus

        from ytmtray.mpris import build_adapter

        b = Backend()
        adapter = build_adapter(b)

        def roda():
            loop = GLib.MainLoop()
            # prioridade menor que a dos comandos: só encerra depois deles
            GLib.idle_add(loop.quit, priority=GLib.PRIORITY_LOW)
            loop.run()

        self.assertFalse(adapter.get_shuffle())
        adapter.set_shuffle(True)
        adapter.set_loop_status(LoopStatus.PLAYLIST)
        roda()
        self.assertTrue(b.shuffle)
        self.assertEqual(b.repeat, "all")
        self.assertTrue(adapter.is_repeating())
        self.assertTrue(adapter.is_playlist())

        b.repeat = "one"
        self.assertTrue(adapter.is_repeating())
        self.assertFalse(adapter.is_playlist())
        adapter.set_loop_status(LoopStatus.NONE)
        roda()
        self.assertEqual(b.repeat, "off")
        self.assertFalse(adapter.is_repeating())
