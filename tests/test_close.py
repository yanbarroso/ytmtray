"""Teste de fechar janela: X do overview / Quit do dock encerram o app."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class CloseRequestTest(unittest.TestCase):
    def test_fechar_janela_encerra_app(self):
        from ytmtray.ui.popup import Popup

        app = mock.Mock()
        fake = mock.Mock()
        fake._to_compact = False
        fake.get_application.return_value = app
        self.assertTrue(Popup._on_close_request(fake))
        app.quit.assert_called_once_with()

    def test_sem_aplicacao_deixa_gtk_fechar(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake._to_compact = False
        fake.get_application.return_value = None
        self.assertFalse(Popup._on_close_request(fake))

    def test_perda_de_foco_apos_ativo_esconde_popup(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_property.return_value = False
        fake._is_focused = lambda: Popup._is_focused(fake)
        fake._keeps_open = lambda: False
        fake.get_visible.return_value = True
        fake._was_active = True
        fake._shown_mono = 0
        Popup._on_active_changed(fake)
        fake.hide_popup.assert_called_once_with()

    def test_perda_de_foco_na_graca_nao_esconde(self):
        from gi.repository import GLib

        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_property.return_value = False
        fake._is_focused = lambda: Popup._is_focused(fake)
        fake.get_visible.return_value = True
        fake._was_active = True
        fake._shown_mono = GLib.get_monotonic_time()
        Popup._on_active_changed(fake)
        fake.hide_popup.assert_not_called()

    def test_sem_ter_sido_ativo_nao_esconde(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_property.return_value = False
        fake._is_focused = lambda: Popup._is_focused(fake)
        fake.get_visible.return_value = True
        fake._was_active = False
        fake._shown_mono = 0
        Popup._on_active_changed(fake)
        fake.hide_popup.assert_not_called()

    def test_poll_sem_foco_esconde(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_property.return_value = False
        fake._is_focused = lambda: Popup._is_focused(fake)
        fake._keeps_open = lambda: False
        fake.get_visible.return_value = True
        fake._was_active = True
        fake._shown_mono = 0
        self.assertFalse(Popup._focus_poll(fake))
        fake.hide_popup.assert_called_once_with()

    def test_poll_com_popover_aberto_nao_esconde(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_property.return_value = False
        fake._is_focused = lambda: Popup._is_focused(fake)
        fake._keeps_open = lambda: True
        fake.get_visible.return_value = True
        fake._was_active = True
        fake._shown_mono = 0
        self.assertTrue(Popup._focus_poll(fake))
        fake.hide_popup.assert_not_called()

    def test_poll_com_foco_marca_ativo_e_segue(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_property.return_value = True
        fake._is_focused = lambda: Popup._is_focused(fake)
        fake.get_visible.return_value = True
        fake._was_active = False
        fake._shown_mono = 0
        self.assertTrue(Popup._focus_poll(fake))
        self.assertTrue(fake._was_active)
        fake.hide_popup.assert_not_called()
