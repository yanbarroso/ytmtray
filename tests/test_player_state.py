"""Repetir/aleatório são do daemon; o popup não pode sobrescrevê-los."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from ytmtray.backend import Backend, Track  # noqa: E402


def _roda(ms=60):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


class PlayerStateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "player-state.json")
        self.legacy = os.path.join(tmp.name, "state.json")
        self.b = Backend()

    def _grava(self, path, data):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def _lido(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_cada_mudanca_e_gravada_e_avisada(self):
        self.b.restore_player_state(self.path)
        eventos = []
        self.b.mpris_hook = lambda *a: eventos.append(a)
        self.b.set_repeat("one")
        self.b.set_shuffle(True)
        self.assertEqual(self._lido(), {"repeat": "one", "shuffle": True})
        self.assertEqual(eventos, [("options",), ("options",)])
        # repetir o mesmo valor não regrava nem avisa
        self.b.set_repeat("one")
        self.assertEqual(len(eventos), 2)
        outro = Backend()
        outro.restore_player_state(self.path)
        self.assertEqual((outro.repeat, outro.shuffle), ("one", True))

    def test_migra_do_state_json_so_quando_nao_ha_arquivo_novo(self):
        self._grava(self.legacy, {"repeat": "all", "shuffle": True})
        self.b.restore_player_state(self.path, legacy=self.legacy)
        self.assertEqual((self.b.repeat, self.b.shuffle), ("all", True))
        self._grava(self.path, {"repeat": "off", "shuffle": False})
        self.b.restore_player_state(self.path, legacy=self.legacy)
        self.assertEqual((self.b.repeat, self.b.shuffle), ("off", False))

    def test_arquivo_invalido_usa_o_padrao(self):
        self._grava(self.path, [1, 2])
        self.b.restore_player_state(self.path)
        self.assertEqual((self.b.repeat, self.b.shuffle), ("off", False))

    def test_abrir_o_popup_preserva_repetir_e_aleatorio(self):
        if not Gtk.init_check():
            self.skipTest("sem display gráfico")
        from ytmtray.ui import Popup

        self._grava(self.legacy, {"last_tab": "queue", "repeat": "off", "shuffle": False})
        self.b.check_auth = lambda _cb: None
        self.b.set_repeat("one")
        self.b.set_shuffle(True)
        popup = Popup(None, self.b, state_file=self.legacy)
        self.assertEqual(popup._last_tab, "queue")
        self.assertEqual((self.b.repeat, self.b.shuffle), ("one", True))
        # mudança vinda de fora aparece no botão
        self.b.set_repeat("off")
        popup.player_bar._tick()
        self.assertEqual(popup.player_bar.repeat_btn.get_tooltip_text(), "Repetir: desligado")

    def test_repetir_faixa_toca_o_mesmo_indice_no_eof(self):
        tocadas = []
        self.b._play_index = tocadas.append
        self.b.queue = [Track("a", "A"), Track("b", "B")]
        self.b.index = 0
        self.b.set_repeat("one")
        self.b._retried.add("a")
        self.b._on_end_file({"reason": b"eof"})
        _roda()
        self.assertEqual(tocadas, [0])
        self.assertNotIn("a", self.b._retried)


if __name__ == "__main__":
    unittest.main()
