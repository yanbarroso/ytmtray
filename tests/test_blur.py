"""Testes do fallback opaco e preferências do Blur my Shell."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


from ytmtray.backend import Backend


def _require_display():
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    if not Gtk.init_check():
        raise unittest.SkipTest("sem display gráfico")


class BlurPrefsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _require_display()

    def test_popup_nao_sobrescreve_preferencias_globais_do_bms(self):
        from ytmtray.ui import popup as popup_mod

        settings = mock.Mock()
        settings.get_boolean.side_effect = lambda k: {
            "blur": True,
            "enable-all": False,
        }[k]
        settings.get_strv.return_value = ["dev.yan.ytmtray", "ytmtray"]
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

    @classmethod
    def setUpClass(cls):
        _require_display()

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

    def test_bms_ausente_ou_janela_sem_aplicacao_fica_opaco(self):
        from ytmtray.ui import popup as popup_mod

        with mock.patch.object(popup_mod, "_blur_shell_settings", return_value=None):
            self.assertFalse(popup_mod.Popup._blur_available(
                mock.Mock(get_application=lambda: True)))
        apps = mock.Mock(get_boolean=lambda _k: True)
        with mock.patch.object(popup_mod, "_blur_shell_settings", return_value=apps):
            self.assertFalse(popup_mod.Popup._blur_available(
                mock.Mock(get_application=lambda: None)))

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
