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
        fake.get_application.return_value = app
        self.assertTrue(Popup._on_close_request(fake))
        app.quit.assert_called_once_with()

    def test_sem_aplicacao_deixa_gtk_fechar(self):
        from ytmtray.ui.popup import Popup

        fake = mock.Mock()
        fake.get_application.return_value = None
        self.assertFalse(Popup._on_close_request(fake))
