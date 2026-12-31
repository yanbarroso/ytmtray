"""Testes do IPC (codec, servidor/cliente e RemoteBackend), sem display."""

import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import GLib

from ytmtray.core.ipc import IpcClient, IpcServer, decode, encode
from ytmtray.core.remote import RemoteBackend
from ytmtray.core.ytm import Track


def _pump_until(pred, timeout=5.0):
    """Itera o contexto principal do GLib até pred() virar verdadeiro."""
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not pred():
        while ctx.pending():
            ctx.iteration(False)
        if pred():
            return
        if time.monotonic() >= deadline:
            raise AssertionError("timeout esperando condição")
        time.sleep(0.002)


def _run_with_main(fn, timeout=5.0):
    """Roda fn numa thread enquanto a thread principal bombeia o GLib."""
    box = {}
    done = threading.Event()

    def runner():
        try:
            box["value"] = fn()
        except BaseException as exc:
            box["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    _pump_until(done.is_set, timeout)
    thread.join(timeout)
    if "error" in box:
        raise box["error"]
    return box.get("value")


class _StubBackend:
    """Dublê simples do Backend: atributos, conectores e métodos usados."""

    def __init__(self):
        self.queue = [
            Track("a", "Faixa A", "Art", duration=10),
            Track("b", "Faixa B", "Art", duration=20),
        ]
        self.index = 0
        self.repeat = "off"
        self.shuffle = False
        self.auth = True
        self.playing = False
        self.duration = 100.0
        self.time_pos = 1.5
        self.volume = 70
        self.snapshot = {
            "title": "Faixa A",
            "artist": "Art",
            "playing": False,
            "duration": 100.0,
            "position": 1.5,
        }
        self.liked = set()
        self.calls = []
        self.handlers = {}
        self._handler_id = 1
        self.fail_secret = False
        self.fail_async = False
        self.bad_result = False
        self.hold_async = False

    @property
    def current_index(self):
        return self.index

    @property
    def current(self):
        if 0 <= self.index < len(self.queue):
            return self.queue[self.index]
        return None

    def connect(self, name, callback):
        hid = self._handler_id
        self._handler_id += 1
        self.handlers.setdefault(name, []).append((hid, callback))
        return hid

    def disconnect(self, hid):
        for lista in self.handlers.values():
            lista[:] = [(i, cb) for i, cb in lista if i != hid]

    def emit(self, name, *args):
        for _hid, callback in list(self.handlers.get(name, [])):
            callback(self, *args)

    def is_liked(self, video_id):
        return video_id in self.liked

    def set_repeat(self, mode):
        if mode in ("off", "all", "one"):
            self.repeat = mode

    def set_shuffle(self, on):
        self.shuffle = bool(on)

    def cycle_repeat(self):
        self.repeat = {"off": "all", "all": "one", "one": "off"}[self.repeat]
        return self.repeat

    def next(self):
        if self.index + 1 < len(self.queue):
            self.index += 1

    def toggle(self):
        self.playing = not self.playing

    def playlists_cached(self):
        if self.fail_secret:
            raise ValueError("segredo token")
        return [{"id": "p1", "title": "Playlist"}]

    def search_filter(self, query, kind, done):
        self.calls.append(("search_filter", query, kind))
        if self.fail_async:
            raise ValueError("segredo async")
        if self.hold_async:
            return
        if self.bad_result:
            done(object())
            return
        done([Track("s1", f"{query}-{kind}", "Art")])

    def set_like(self, video_id, on, done=None):
        if on:
            self.liked.add(video_id)
        else:
            self.liked.discard(video_id)
        if done:
            done(True)

    def add_to_playlist(self, playlist_id, video_id, done=None):
        # contrato real: Backend.add_to_playlist -> YtmLibrary.add_playlist_items
        # retorna True (ytm.py:164-166), entregue em done(True) via _async.
        self.calls.append(("add_to_playlist", playlist_id, video_id))
        if done:
            GLib.idle_add(done, True)


class CodecTest(unittest.TestCase):
    def test_track_bytes_tuple_e_aninhados(self):
        track = Track(
            "vid", "Título", "Artista", "Álbum", 123, "http://thumb",
            "aid", "alid",
        )
        obj = {
            "track": track,
            "dados": b"\x00\x01abc",
            "par": ("x", 2, (True, None)),
            "lista": [1, 2.5, False, "ok", {"t": track}],
        }
        encoded = encode(obj)
        self.assertEqual(encoded["track"]["__track__"]["video_id"], "vid")
        self.assertIn("__bytes__", encoded["dados"])
        self.assertIn("__tuple__", encoded["par"])
        self.assertIsInstance(encoded["par"]["__tuple__"], list)
        decoded = decode(encoded)
        self.assertEqual(decoded["track"], track)
        self.assertIsInstance(decoded["track"], Track)
        self.assertEqual(decoded["dados"], b"\x00\x01abc")
        self.assertEqual(decoded["par"], ("x", 2, (True, None)))
        self.assertEqual(decoded["lista"][4]["t"], track)
        self.assertIs(decoded["lista"][2], False)
        self.assertIsNone(decoded["par"][2][1])


class IpcIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ytmipc-")
        self.path = os.path.join(self._tmp.name, "ytmtray.sock")
        self.stub = _StubBackend()
        self.server = IpcServer(self.stub, self.path)
        self.server.start()
        self.client = IpcClient(self.path)
        self.client.connect()

    def tearDown(self):
        self.client.close()
        self.server.stop()
        self._tmp.cleanup()

    def test_chamada_sync_devolve_resultado(self):
        self.stub.liked.add("v1")
        result = _run_with_main(lambda: self.client.call("is_liked", "v1"))
        self.assertTrue(result)

    def test_pre_carga_so_existe_se_o_daemon_oferecer(self):
        with self.assertRaises(RuntimeError):
            _run_with_main(lambda: self.client.call("__preload_popup__"))
        pedidos = []
        self.server._on_preload = lambda: pedidos.append(1)
        _run_with_main(lambda: self.client.call("__preload_popup__"))
        self.assertEqual(pedidos, [1])

    def test_callback_async_chega_no_drain(self):
        recebidos = []

        def cb(value):
            recebidos.append(value)

        self.client.call_async("search_filter", cb, "oi", "songs")
        itens = []

        def poll():
            itens.extend(self.client.drain())
            return any(i[0] == "callback" for i in itens)

        _pump_until(poll)
        callbacks = [i for i in itens if i[0] == "callback"]
        self.assertEqual(len(callbacks), 1)
        _tipo, got_cb, result = callbacks[0]
        self.assertIs(got_cb, cb)
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], Track)
        self.assertEqual(result[0].title, "oi-songs")

    def test_state_conteudo(self):
        self.stub.repeat = "one"
        self.stub.shuffle = True
        self.stub.auth = False
        state = _run_with_main(lambda: self.client.call("__state__"))
        self.assertEqual(len(state["queue"]), 2)
        self.assertIsInstance(state["queue"][0], Track)
        self.assertEqual(state["index"], 0)
        self.assertEqual(state["repeat"], "one")
        self.assertTrue(state["shuffle"])
        self.assertFalse(state["auth"])

    def test_metodo_desconhecido_e_erro(self):
        with self.assertRaises(RuntimeError) as ctx:
            _run_with_main(lambda: self.client.call("metodo_que_nao_existe"))
        self.assertEqual(str(ctx.exception), "unknown method")

    def test_excecao_sync_nao_vaza_mensagem(self):
        self.stub.fail_secret = True
        with self.assertRaises(RuntimeError) as ctx:
            _run_with_main(lambda: self.client.call("playlists_cached"))
        self.assertEqual(str(ctx.exception), "ValueError")
        self.assertNotIn("segredo", str(ctx.exception))

    def test_broadcast_queue_changed_e_error(self):
        # garante que o accept já registrou a conexão antes do broadcast
        _pump_until(lambda: bool(self.server._clients))
        self.stub.emit("queue-changed")
        itens = []

        def poll_queue():
            itens.extend(self.client.drain())
            return ("queue-changed",) in itens

        _pump_until(poll_queue)
        self.assertIn(("queue-changed",), itens)

        itens.clear()
        self.stub.emit("error", "falhou algo")

        def poll_error():
            itens.extend(self.client.drain())
            return any(i[0] == "error" for i in itens)

        _pump_until(poll_error)
        self.assertIn(("error", "falhou algo"), itens)

    def test_async_excecao_devolve_none_e_error_sem_mensagem(self):
        self.stub.fail_async = True

        def cb(_value):
            pass

        self.client.call_async("search_filter", cb, "q", "songs")
        drenados = []

        def poll():
            drenados.extend(self.client.drain())
            return any(i[0] == "callback" for i in drenados)

        _pump_until(poll)
        callbacks = [i for i in drenados if i[0] == "callback"]
        self.assertEqual(len(callbacks), 1)
        self.assertIs(callbacks[0][1], cb)
        self.assertIsNone(callbacks[0][2])

        def poll_erro():
            drenados.extend(self.client.drain())
            return any(i[0] == "error" for i in drenados)

        _pump_until(poll_erro)
        self.assertIn(("error", "ValueError"), drenados)
        self.assertNotIn("segredo", repr(drenados))
        with self.client._callbacks_lock:
            self.assertEqual(self.client._callbacks, {})

    def test_async_encode_falho_devolve_none_e_error(self):
        self.stub.bad_result = True

        def cb(_value):
            pass

        self.client.call_async("search_filter", cb, "q", "songs")
        drenados = []

        def poll():
            drenados.extend(self.client.drain())
            return (
                any(i[0] == "callback" for i in drenados)
                and any(i[0] == "error" for i in drenados)
            )

        _pump_until(poll)
        callbacks = [i for i in drenados if i[0] == "callback"]
        self.assertEqual(len(callbacks), 1)
        self.assertIs(callbacks[0][1], cb)
        self.assertIsNone(callbacks[0][2])
        self.assertIn(("error", "TypeError"), drenados)
        with self.client._callbacks_lock:
            self.assertEqual(self.client._callbacks, {})

    def test_eof_do_daemon_entrega_callback_none_no_drain(self):
        self.stub.hold_async = True

        def cb(_value):
            pass

        self.client.call_async("search_filter", cb, "q", "songs")
        _pump_until(lambda: ("search_filter", "q", "songs") in self.stub.calls)
        self.server.stop()
        drenados = []

        def poll():
            drenados.extend(self.client.drain())
            return any(i[0] == "callback" for i in drenados)

        _pump_until(poll)
        callbacks = [i for i in drenados if i[0] == "callback"]
        self.assertEqual(len(callbacks), 1)
        self.assertIs(callbacks[0][1], cb)
        self.assertIsNone(callbacks[0][2])
        with self.client._callbacks_lock:
            self.assertEqual(self.client._callbacks, {})


class IpcServerStartTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ytmipc-")
        self.path = os.path.join(self._tmp.name, "ytmtray.sock")

    def tearDown(self):
        self._tmp.cleanup()

    def test_segundo_servidor_recusa_socket_vivo_e_nao_desliga_primeiro(self):
        a = IpcServer(_StubBackend(), self.path)
        a.start()
        client = IpcClient(self.path)
        try:
            client.connect()
            b = IpcServer(_StubBackend(), self.path)
            with self.assertRaises(OSError) as ctx:
                b.start()
            self.assertEqual(str(ctx.exception), "daemon já ativo")
            b.stop()
            self.assertTrue(os.path.exists(self.path))
            state = _run_with_main(lambda: client.call("__state__"))
            self.assertEqual(len(state["queue"]), 2)
        finally:
            client.close()
            a.stop()

    def test_start_remove_socket_stale_e_aplica_chmod_600(self):
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(self.path)
        stale.close()
        a = IpcServer(_StubBackend(), self.path)
        a.start()
        client = IpcClient(self.path)
        try:
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
            client.connect()
            state = _run_with_main(lambda: client.call("__state__"))
            self.assertEqual(len(state["queue"]), 2)
        finally:
            client.close()
            a.stop()

    def test_stop_nao_remove_socket_de_sucessor(self):
        a = IpcServer(_StubBackend(), self.path)
        a.start()
        try:
            os.unlink(self.path)
            sucessor = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sucessor.bind(self.path)
            try:
                a.stop()
                self.assertTrue(os.path.exists(self.path))
            finally:
                sucessor.close()
        finally:
            a.stop()
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass


class RemoteBackendTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ytmipc-")
        self.path = os.path.join(self._tmp.name, "ytmtray.sock")
        self.stub = _StubBackend()
        self.server = IpcServer(self.stub, self.path)
        self.server.start()
        self.remote = None

    def tearDown(self):
        if self.remote is not None:
            self.remote.close()
        self.server.stop()
        self._tmp.cleanup()

    def _make_remote(self):
        self.remote = _run_with_main(lambda: RemoteBackend(self.path))
        return self.remote

    def test_estado_inicial_queue_e_current(self):
        self.stub.index = 1
        remote = self._make_remote()
        self.assertEqual(len(remote.queue), 2)
        self.assertIsInstance(remote.queue[0], Track)
        self.assertEqual(remote.current_index, 1)
        self.assertEqual(remote.current.video_id, "b")
        self.assertEqual(remote.queue_duration, 30)
        self.assertEqual(remote.repeat, "off")
        self.assertFalse(remote.shuffle)
        self.assertTrue(remote.auth)

    def test_sair_do_modo_ocioso_poe_a_fila_em_dia(self):
        remote = self._make_remote()
        _run_with_main(lambda: remote.set_idle(True))
        self.stub.index = 1
        self.server._broadcast({"type": "queue-changed"})
        time.sleep(0.05)
        self.assertEqual(remote.current_index, 0)
        _run_with_main(lambda: remote.set_idle(False))
        self.assertEqual(remote.current_index, 1)
        self.assertTrue(remote.alive)

    def test_next_muta_stub_e_atualiza_cache(self):
        self.stub.index = 0
        remote = self._make_remote()
        _run_with_main(lambda: remote.next())
        self.assertEqual(self.stub.index, 1)
        self.assertEqual(remote.current_index, 1)
        self.assertEqual(remote.current.video_id, "b")

    def test_set_shuffle_atualiza_cache(self):
        remote = self._make_remote()
        _run_with_main(lambda: remote.set_shuffle(True))
        self.assertTrue(self.stub.shuffle)
        self.assertTrue(remote.shuffle)

    def test_cycle_repeat_devolve_resultado_e_atualiza_cache(self):
        remote = self._make_remote()
        result = _run_with_main(lambda: remote.cycle_repeat())
        self.assertEqual(result, "all")
        self.assertEqual(remote.repeat, "all")

    def test_volume_setter_e_getter(self):
        self.stub.volume = 70
        remote = self._make_remote()
        _run_with_main(lambda: setattr(remote, "volume", 40))
        self.assertEqual(self.stub.volume, 40)
        self.assertEqual(_run_with_main(lambda: remote.volume), 40)

    def test_search_async_callback_no_drain(self):
        remote = self._make_remote()
        result = []
        threads = []

        def cb(value):
            result.append(value)
            threads.append(threading.current_thread())

        remote.search_filter("q", "songs", cb)
        _pump_until(lambda: bool(result))
        self.assertEqual(result[0][0].title, "q-songs")
        self.assertIs(threads[0], threading.main_thread())

    def test_add_to_playlist_async_callback_no_drain(self):
        remote = self._make_remote()
        result = []

        remote.add_to_playlist("p1", "v1", result.append)
        _pump_until(lambda: bool(result))
        # contrato verificado em ytm.py:164-166 -> backend.py:585-589:
        # add_playlist_items retorna True e Backend._async entrega True em done.
        self.assertIs(result[0], True)
        self.assertIn(("add_to_playlist", "p1", "v1"), self.stub.calls)


if __name__ == "__main__":
    unittest.main()
