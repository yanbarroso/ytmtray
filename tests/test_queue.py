"""Testes da fila: ordem real, rádio e operações."""

import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import GLib

from ytmtray.backend import Backend, Track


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

    def test_play_next_com_atual_na_ultima_move_para_o_fim(self):
        self.b.queue = [Track("a", "A"), Track("b", "B"), Track("c", "C")]
        self.b.index = 2
        self.b.play_next(0)
        self.assertEqual([t.title for t in self.b.queue], ["B", "C", "A"])
        self.assertEqual(self.b.queue[self.b.index].title, "C")
        proxima = self.b._next_index(wrap=False)
        self.assertEqual(self.b.queue[proxima].title, "A")

    def test_next_wrap(self):
        self.b.index = 3
        self.assertIsNone(self.b._next_index(wrap=False))
        self.assertEqual(self.b._next_index(wrap=True), 0)
        # aleatório não sorteia no "próxima": segue a ordem da fila
        self.b.set_shuffle(True)
        self.b.index = 0
        self.assertEqual(self.b._next_index(wrap=False), 1)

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

    def test_retry_stream_segunda_falha_pula_faixa(self):
        b = Backend()
        b.queue = [Track("v1", "t1")]
        b.index = 0
        erros = []
        b.connect("error", lambda _b, msg: erros.append(msg))
        b._store_stream("v1", ("url", "ua"))
        calls = []
        b._play_index = lambda i: calls.append(i)
        b._retry_stream()
        self.assertNotIn("v1", b._streams)
        self.assertEqual(calls, [0])
        b._retry_stream()
        self.assertEqual(calls, [0])
        self.assertEqual(erros, ["Não consegui tocar esta faixa"])

    def test_clear_queue_e_remove_ultima_bumpam_geracao(self):
        gen = self.b._generation
        self.b.clear_queue()
        self.assertGreater(self.b._generation, gen)
        gen = self.b._generation
        self.b.queue = [Track("x", "x")]
        self.b.index = 0
        self.b.remove(0)
        self.assertGreater(self.b._generation, gen)

    def test_set_queue_vazio_para_mpv_e_bumpa_geracao(self):
        self.b._mpv = mock.Mock()
        gen = self.b._generation
        self.b.set_queue([])
        self.assertGreater(self.b._generation, gen)
        self.b._mpv.command.assert_called_once_with("stop")

    def test_set_shuffle_handler_ve_shuffle_true(self):
        vistos = []
        self.b.connect("queue-changed", lambda *_: vistos.append(self.b.shuffle))
        self.b.set_shuffle(True)
        self.assertEqual(vistos, [True])

    def test_end_file_antigo_nao_avanca_nem_retry_depois_de_clear_queue(self):
        b = Backend()
        b.queue = [Track("a", "a"), Track("b", "b")]
        b.index = 0
        played = []
        b._play_index = lambda i: played.append(i)
        loop = GLib.MainLoop()
        b._on_end_file({"reason": 0})
        b._on_end_file({"reason": 4})
        b.clear_queue()
        GLib.timeout_add(20, loop.quit)
        loop.run()
        self.assertEqual(played, [])

    def test_like_falha_chama_done_false(self):
        def boom():
            raise RuntimeError("sem login")
        self.b.ytm.ensure_yt = boom
        results = []

        def done(ok):
            results.append(ok)
            loop.quit()

        loop = GLib.MainLoop()
        self.b.set_like("v", True, done=done)
        GLib.timeout_add_seconds(2, loop.quit)
        loop.run()
        self.assertEqual(results, [False])

    def test_end_file_com_objeto_mpv_avanca_e_ignora_stop(self):
        class _Data:
            def __init__(self, reason):
                self.reason = reason

        class _Event:
            def __init__(self, reason):
                self.data = _Data(reason)

        loop = GLib.MainLoop()
        self.b._play_index = lambda i: (self.played.append(i), loop.quit())
        # stop (2) não deve avançar
        self.b._on_end_file(_Event(2))
        GLib.idle_add(loop.quit)
        loop.run()
        self.assertEqual(self.b.index, 0)
        self.assertEqual(self.played, [])

        # eof (0) deve avançar para a faixa 1
        loop = GLib.MainLoop()
        self.b._play_index = lambda i: (self.played.append(i), loop.quit())
        self.b._on_end_file(_Event(0))
        GLib.timeout_add_seconds(2, loop.quit)
        loop.run()
        self.assertEqual(self.b.index, 1)
        self.assertEqual(self.played, [1])

    def test_play_index_para_faixa_anterior_e_deduplica_resolve(self):
        import threading

        b = Backend()
        b.queue = [Track("v1", "t1"), Track("v2", "t2")]
        b.index = 0
        cmds = []

        class _Mpv:
            idle_active = False
            pause = False

            def command(self, *args):
                cmds.append(args)

        b._mpv = _Mpv()
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_resolve(track):
            calls.append(track.video_id)
            started.set()
            release.wait(timeout=2)
            return (f"http://stream/{track.video_id}", "ua")

        # o resolve agora mora no colaborador: o fake entra na nova costura
        b.streams.resolve = fake_resolve
        b._start_stream = lambda stream, track: None

        # prefetch começa a resolver v2
        b.prefetch([b.queue[1]])
        self.assertTrue(started.wait(timeout=1))
        # usuário troca para v2 enquanto o prefetch ainda roda
        b.index = 1
        b._play_index(1)
        # deve ter parado a faixa anterior imediatamente
        self.assertEqual(cmds, [("stop",)])
        release.set()
        # aguarda o resolve concluir
        deadline = time.time() + 2
        while b._cached_stream("v2") is None and time.time() < deadline:
            time.sleep(0.01)
        # só 1 chamada ao _resolve (reaproveitou o prefetch)
        self.assertEqual(calls, ["v2"])

    def test_play_index_obsoleto_nao_resolve(self):
        class _Pool:
            def __init__(self):
                self.tasks = []

            def submit(self, fn, *_a, **_k):
                self.tasks.append(fn)

        b = Backend()
        pool = _Pool()
        b._play_pool = pool
        b.queue = [Track("v1", "t1"), Track("v2", "t2")]
        b.index = 0
        calls = []
        b.streams.resolve_cached = lambda track, notify=True: calls.append(track.video_id)
        b._start_stream = lambda stream, track: None
        b._play_index(0)
        self.assertEqual(len(pool.tasks), 1)
        b._generation += 1  # trocou de faixa antes do work rodar
        pool.tasks[0]()
        self.assertEqual(calls, [])

    def test_prefetch_ignora_geracao_obsoleta(self):
        class _Pool:
            def __init__(self):
                self.tasks = []

            def submit(self, fn, *_a, **_k):
                self.tasks.append(fn)

        b = Backend()
        b.streams._pool = _Pool()
        calls = []
        b.streams.resolve_cached = lambda track, notify=True: calls.append(track.video_id)
        b.prefetch([Track("v1", "t1")])
        self.assertEqual(len(b.streams._pool.tasks), 1)
        b._generation += 1
        b.streams._pool.tasks[0]()
        self.assertEqual(calls, [])
        self.assertEqual(b.streams._prefetch_pending, set())


class UnplayableSkipTest(unittest.TestCase):
    def _run_until(self, cond):
        loop = GLib.MainLoop()

        def esperar():
            if cond():
                loop.quit()
                return False
            return True

        GLib.timeout_add(10, esperar)
        GLib.timeout_add_seconds(2, loop.quit)
        loop.run()

    def test_pula_faixa_indisponivel(self):
        b = Backend()
        b.queue = [Track("ruim", "ruim"), Track("boa", "boa")]
        b.index = 0
        tocadas, erros = [], []
        b._resolve_cached = lambda track, notify=True: (
            None if track.video_id == "ruim" else ("http://ok", "ua"))
        b._start_stream = lambda stream, track: tocadas.append(track.video_id)
        b.connect("error", lambda _b, msg: erros.append(msg))
        b._play_index(0)
        self._run_until(lambda: bool(tocadas))
        self.assertEqual(tocadas, ["boa"])
        self.assertEqual(b.index, 1)
        self.assertEqual(erros, [])

    def test_todas_indisponiveis_mostra_erro_uma_vez(self):
        b = Backend()
        b.queue = [Track("a", "a"), Track("b", "b")]
        b.index = 0
        erros = []
        b._resolve_cached = lambda track, notify=True: None
        b._start_stream = lambda stream, track: None
        b.connect("error", lambda _b, msg: erros.append(msg))
        b._play_index(0)
        self._run_until(lambda: bool(erros))
        self.assertEqual(erros, ["Não consegui tocar esta faixa"])


class QueueOrderTest(unittest.TestCase):
    def test_play_radio_anexa_sem_apagar_mudancas_da_fila(self):
        import threading

        b = Backend()
        b._play_index = lambda i: None
        started = threading.Event()
        release = threading.Event()

        class _YT:
            def get_watch_playlist(self, **_kw):
                started.set()
                release.wait(timeout=2)
                return {"tracks": [
                    {"videoId": "r1", "title": "r1"},
                    {"videoId": "r2", "title": "r2"},
                ]}

        b.ytm.ensure_yt = lambda: _YT()
        b.play_radio(Track("v0", "t0"))
        self.assertTrue(started.wait(timeout=1))
        # o usuário mexe na fila antes de a rádio chegar
        b.enqueue(Track("x", "x"))
        release.set()
        loop = GLib.MainLoop()

        def esperar():
            if len(b.queue) >= 3:
                loop.quit()
                return False
            return True

        GLib.timeout_add(20, esperar)
        GLib.timeout_add_seconds(2, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual([t.title for t in b.queue], ["t0", "x", "r1", "r2"])

    def test_play_radio_soma_duracoes_derivadas_de_length(self):
        b = Backend()
        b._play_index = lambda i: None

        class _YT:
            def get_watch_playlist(self, **_kw):
                return {"tracks": [
                    {"videoId": "r1", "title": "r1", "length": "3:07"},
                    {"videoId": "r2", "title": "r2", "length": "1:02:03"},
                ]}

        b.ytm.ensure_yt = lambda: _YT()
        b.play_radio(Track("v0", "t0", duration=10))
        loop = GLib.MainLoop()

        def esperar():
            if len(b.queue) >= 3:
                loop.quit()
                return False
            return True

        GLib.timeout_add(20, esperar)
        GLib.timeout_add_seconds(2, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual([t.video_id for t in b.queue], ["v0", "r1", "r2"])
        self.assertEqual(b.queue_duration, 10 + 187 + 3723)

    def test_lista_da_fila_segue_a_ordem_real(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._play_index = lambda i: None
        popup = Popup(None, b)
        b.queue = [Track(f"v{i}", f"t{i}") for i in range(4)]
        b.index = 1
        popup.tab("queue")
        popup.tab("queue").refresh()

        def titulos():
            out = []

            def rotulo(w):
                if isinstance(w, Gtk.Label):
                    return w.get_text()
                c = w.get_first_child()
                while c:
                    t = rotulo(c)
                    if t:
                        return t
                    c = c.get_next_sibling()
                return None

            r = popup.tab("queue").queue_list.get_first_child()
            while r:
                out.append(rotulo(r))
                r = r.get_next_sibling()
            return out

        self.assertEqual(titulos(), ["t0", "t1", "t2", "t3"])
        # ao mudar a ordem, a lista exibida acompanha a fila e "próxima"
        # continua sendo a linha logo abaixo da atual
        b.move(3, 0)
        popup.tab("queue").refresh()
        self.assertEqual(titulos(), ["t3", "t0", "t1", "t2"])
        prox = b._next_index(wrap=False)
        self.assertEqual(titulos()[b.index + 1], b.queue[prox].title)
        # sem overlay de fade: a área rolável recorta os cantos arredondados
        scrolled = popup.tab("queue").get_last_child()
        self.assertIsInstance(scrolled, Gtk.ScrolledWindow)
        self.assertEqual(scrolled.get_overflow(), Gtk.Overflow.HIDDEN)


class ShuffleQueueTest(unittest.TestCase):
    """⇄ gera uma fila nova: atual na frente, resto embaralhado, próxima segue a ordem."""

    def setUp(self):
        self.b = Backend()
        self.b._start_stream = lambda stream, track: None
        self.tracks = [Track(f"v{i}", f"t{i}") for i in range(6)]
        for t in self.tracks:
            self.b._store_stream(t.video_id, (f"http://stream/{t.video_id}", "ua"))

    def test_fila_embaralhada_mantem_todas_e_a_escolhida_na_frente(self):
        self.b.set_shuffle(True)
        self.b.set_queue(list(self.tracks), 0)
        self.assertEqual(self.b.index, 0)
        self.assertEqual(self.b.queue[0].video_id, "v0")
        self.assertEqual(
            sorted(t.video_id for t in self.b.queue),
            sorted(t.video_id for t in self.tracks),
        )

    def test_start_escolhido_vira_a_primeira(self):
        self.b.set_shuffle(True)
        self.b.set_queue(list(self.tracks), 3)
        self.assertEqual(self.b.queue[0].video_id, "v3")
        self.assertEqual(self.b.index, 0)

    def test_next_segue_a_ordem_da_fila(self):
        self.b.set_shuffle(True)
        self.b.set_queue(list(self.tracks), 0)
        ordem = [t.video_id for t in self.b.queue]
        for i in range(1, len(ordem)):
            self.b.next()
            self.assertEqual(self.b.index, i)
            self.assertEqual(self.b.queue[self.b.index].video_id, ordem[i])

    def test_ligar_shuffle_reordena_sem_trocar_a_faixa(self):
        self.b.set_queue(list(self.tracks), 2)
        atual = self.b.queue[self.b.index].video_id
        self.b.set_shuffle(True)
        self.assertEqual(self.b.index, 0)
        self.assertEqual(self.b.queue[0].video_id, atual)
        self.assertEqual(len(self.b.queue), len(self.tracks))

    def test_fim_da_fila_com_shuffle_recomeca(self):
        self.b.set_shuffle(True)
        self.b.set_queue(list(self.tracks), 0)
        self.b.index = len(self.b.queue) - 1
        self.assertEqual(self.b._next_index(wrap=False), 0)

    def test_play_tracks_liga_o_modo(self):
        self.b.play_tracks(list(self.tracks), shuffle=True)
        self.assertTrue(self.b.shuffle)
        self.assertEqual(len(self.b.queue), len(self.tracks))
        self.assertEqual(self.b.index, 0)

    def test_shuffle_escolhe_inicio_aleatorio(self):
        with mock.patch("ytmtray.backend.random.randrange", return_value=4):
            self.b.play_tracks(list(self.tracks), shuffle=True)
        self.assertEqual(self.b.queue[0].video_id, "v4")
        self.assertEqual(sorted(t.video_id for t in self.b.queue),
                         sorted(t.video_id for t in self.tracks))

    def test_tocar_ordenado_respeita_o_toggle(self):
        self.b.set_shuffle(False)
        self.b.play_tracks(list(self.tracks), shuffle=False)
        self.assertEqual(
            [t.video_id for t in self.b.queue],
            [t.video_id for t in self.tracks],
        )
        self.b.set_shuffle(True)
        self.b.play_tracks(list(self.tracks), shuffle=False)
        self.assertTrue(self.b.shuffle)
        self.assertEqual(self.b.queue[0].video_id, "v0")
        self.assertEqual(len(self.b.queue), len(self.tracks))
