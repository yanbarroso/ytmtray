"""Testes do ciclo de vida: Activate/clique duplo no indicador."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ytmtray.main import Application


class _FakePopup:
    def __init__(self, _app, _backend):
        self.visible = False
        self.calls = []

    def show_popup(self):
        self.visible = True
        self.calls.append("show")

    def hide_popup(self):
        self.visible = False
        self.calls.append("hide")

    def toggle(self):
        if self.visible:
            self.hide_popup()
        else:
            self.show_popup()

    def get_visible(self):
        return self.visible


class _FakeApp:
    def __init__(self, hidden=False):
        self._popup = None
        self._tray = None
        self._autoplay_query = None
        self._start_hidden = hidden
        self._shown_at = 0.0
        self.held = 0

    def hold(self):
        self.held += 1

    def _schedule_snapshot(self):
        pass

    _show_popup = Application._show_popup
    _toggle_from_activate = Application._toggle_from_activate


class ActivateTest(unittest.TestCase):
    def _activate(self, app, agora):
        with mock.patch("ytmtray.backend.Backend", lambda: object()), \
                mock.patch("ytmtray.ui.Popup", _FakePopup), \
                mock.patch("ytmtray.tray.start", return_value=None), \
                mock.patch("ytmtray.mpris.start", return_value=None), \
                mock.patch.dict(os.environ, {"YTMTRAY_NO_TRAY": "1"}), \
                mock.patch("ytmtray.main.time.monotonic", return_value=agora):
            Application.do_activate(app)

    def test_primeiro_activate_cold_start_mostra_popup(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show"])

    def test_segundo_activate_imediato_nao_esconde(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self._activate(app, 10.02)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show"])

    def test_activate_depois_do_debounce_continua_alternando(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self._activate(app, 10.5)
        self.assertFalse(app._popup.visible)
        self._activate(app, 10.6)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show", "hide", "show"])

    def test_clique_duplo_ao_abrir_a_partir_de_hidden_termina_aberto(self):
        app = _FakeApp(hidden=True)
        # autostart: cria o popup escondido
        self._activate(app, 10.0)
        self.assertFalse(app._popup.visible)
        # primeiro clique abre; segundo clique imediato não fecha
        self._activate(app, 10.2)
        self._activate(app, 10.23)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show"])
