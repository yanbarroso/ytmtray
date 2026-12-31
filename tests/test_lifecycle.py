"""Testes do ciclo de vida: Activate/clique duplo no indicador."""

import fcntl
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ytmtray.main import Application


class _FakePopup:
    def __init__(self, _app, _backend):
        self.visible = False
        self.calls = []
        self._on_hide = None

    def prepare(self):
        self.calls.append("prepare")

    def show_popup(self):
        self.visible = True
        self.calls.append("show")

    def hide_popup(self):
        self.visible = False
        self.calls.append("hide")
        if callable(self._on_hide):
            self._on_hide()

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
        self._preload_id = 0
        self.held = 0
        self.quitted = False
        self.quit_calls = 0

    def hold(self):
        self.held += 1

    def quit(self):
        self.quitted = True
        self.quit_calls += 1

    def _schedule_snapshot(self):
        pass

    _show_popup = Application._show_popup
    _rest = Application._rest
    _preload_tick = Application._preload_tick
    _toggle_from_activate = Application._toggle_from_activate


class ActivateTest(unittest.TestCase):
    def setUp(self):
        self.backend = mock.Mock(alive=True)
        self._backend = lambda: self.backend

    def _activate(self, app, agora):
        with mock.patch("ytmtray.main._ensure_daemon", lambda: None), \
                mock.patch("ytmtray.main.RemoteBackend", self._backend), \
                mock.patch("ytmtray.ui.Popup", _FakePopup), \
                mock.patch.dict(os.environ, {"YTMTRAY_NO_TRAY": "1"}), \
                mock.patch("ytmtray.main.time.monotonic", return_value=agora):
            Application.do_activate(app)

    def test_primeiro_activate_cold_start_mostra_popup(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show"])

    def test_segundo_activate_imediato_nao_esconde_nem_quita(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self._activate(app, 10.02)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show"])
        self.assertFalse(app.quitted)
        self.assertEqual(app.quit_calls, 0)

    def test_activate_depois_do_debounce_esconde_e_quita(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self.assertEqual(app.quit_calls, 0)
        self._activate(app, 10.5)
        self.assertFalse(app._popup.visible)
        self.assertEqual(app._popup.calls, ["show", "hide"])
        self.assertTrue(app.quitted)
        self.assertGreaterEqual(app.quit_calls, 1)

    def test_mostrar_de_novo_apos_quit_recria_app(self):
        app = _FakeApp(hidden=False)
        self._activate(app, 10.0)
        self._activate(app, 10.5)
        self.assertTrue(app.quitted)
        # processo real encerrou: novo Activate é novo Application
        app2 = _FakeApp(hidden=False)
        self._activate(app2, 10.6)
        self.assertFalse(app2.quitted)
        self.assertTrue(app2._popup.visible)
        self.assertEqual(app2._popup.calls, ["show"])

    def test_clique_duplo_ao_abrir_a_partir_de_hidden_termina_aberto(self):
        app = _FakeApp(hidden=True)
        # autostart: cria o popup escondido
        self._activate(app, 10.0)
        self.assertFalse(app._popup.visible)
        # primeiro clique abre; segundo clique imediato não fecha
        self._activate(app, 10.2)
        self._activate(app, 10.23)
        self.assertTrue(app._popup.visible)
        self.assertEqual(app._popup.calls, ["prepare", "show"])
        self.assertFalse(app.quitted)

    def _tick(self, app, agora):
        with mock.patch("ytmtray.main.time.monotonic", return_value=agora):
            return app._preload_tick()

    def test_escondido_sem_uso_encerra(self):
        app = _FakeApp(hidden=True)
        self._activate(app, 10.0)
        self.backend.set_idle.assert_called_once_with(True)
        self.assertTrue(self._tick(app, 60.0))
        self.assertFalse(app.quitted)
        self.assertFalse(self._tick(app, 71.0))
        self.assertTrue(app.quitted)

    def test_escondido_encerra_se_o_daemon_cair(self):
        app = _FakeApp(hidden=True)
        self._activate(app, 10.0)
        self.backend.alive = False
        self.assertFalse(self._tick(app, 12.0))
        self.assertTrue(app.quitted)

    def test_mostrar_cancela_o_prazo(self):
        app = _FakeApp(hidden=True)
        self._activate(app, 10.0)
        self.assertTrue(app._preload_id)
        self._activate(app, 11.0)
        self.assertFalse(app._preload_id)
        self.backend.set_idle.assert_called_with(False)

    def test_segunda_pre_carga_nao_mostra_o_popup_existente(self):
        from ytmtray import main as main_mod

        with mock.patch.object(main_mod, "Application") as fabrica, \
                mock.patch.object(main_mod.GLib, "set_prgname"), \
                mock.patch.object(main_mod.GLib, "set_application_name"):
            fabrica.return_value.get_is_remote.return_value = True
            self.assertEqual(main_mod.main(["x", "--popup", "--hidden"]), 0)
            fabrica.return_value.run.assert_not_called()
            fabrica.return_value.get_is_remote.return_value = False
            main_mod.main(["x", "--popup", "--hidden"])
            fabrica.return_value.run.assert_called_once()


class EnsureDaemonTest(unittest.TestCase):
    def _assert_lock_livre(self, caminho):
        fd = os.open(caminho, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def test_ensure_daemon_serializa_probe_spawn_e_solta_lock(self):
        from ytmtray import main as main_mod

        with tempfile.TemporaryDirectory(prefix="ytmlock-") as tmp:
            estado = {"vivo": False, "spawns": 0}

            def fake_alive():
                return estado["vivo"]

            def fake_spawn():
                estado["spawns"] += 1
                estado["vivo"] = True

            with mock.patch.object(
                main_mod.GLib, "get_user_runtime_dir", return_value=tmp
            ), mock.patch.object(
                main_mod, "_daemon_alive", fake_alive
            ), mock.patch.object(
                main_mod, "_spawn_daemon", fake_spawn
            ):
                main_mod._ensure_daemon()
                main_mod._ensure_daemon()

            self.assertEqual(estado["spawns"], 1)
            caminho = os.path.join(tmp, "ytmtray.lock")
            self.assertTrue(os.path.exists(caminho))
            self._assert_lock_livre(caminho)

    def test_ensure_daemon_libera_lock_quando_spawn_falha(self):
        from ytmtray import main as main_mod

        with tempfile.TemporaryDirectory(prefix="ytmlock-") as tmp:
            def fake_spawn():
                raise RuntimeError("falhou")

            with mock.patch.object(
                main_mod.GLib, "get_user_runtime_dir", return_value=tmp
            ), mock.patch.object(
                main_mod, "_daemon_alive", lambda: False
            ), mock.patch.object(
                main_mod, "_spawn_daemon", fake_spawn
            ):
                with self.assertRaises(RuntimeError):
                    main_mod._ensure_daemon()

            self._assert_lock_livre(os.path.join(tmp, "ytmtray.lock"))

    def test_main_flag_ensure_daemon(self):
        from ytmtray import main as main_mod

        with mock.patch.object(main_mod, "_ensure_daemon") as ensure:
            self.assertEqual(main_mod.main(["ytmtray", "--ensure-daemon"]), 0)
            ensure.assert_called_once()
