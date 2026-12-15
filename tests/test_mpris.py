"""Testes do snapshot MPRIS."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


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
