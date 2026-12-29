"""Testes de núcleo: parse, auth, threads e escrita atômica."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import GLib

from ytmtray.auth import _cookie_header, _from_curl
from ytmtray.backend import Backend
from ytmtray.core.ytm import _track_from_api
from ytmtray.main import _split_args


class TrackParseTest(unittest.TestCase):
    def test_thumbnail_em_todas_as_formas(self):
        # busca: lista "thumbnails"
        self.assertEqual(
            _track_from_api({"videoId": "a", "thumbnails": [{"url": "u1"}]}).thumbnail,
            "u1",
        )
        # rádio (get_watch_playlist): "thumbnail" também é lista de dicts
        self.assertEqual(
            _track_from_api({"videoId": "b", "thumbnail": [{"url": "u2"}]}).thumbnail,
            "u2",
        )
        # variação: "thumbnail" como string
        self.assertEqual(
            _track_from_api({"videoId": "c", "thumbnail": "u3"}).thumbnail, "u3"
        )
        self.assertEqual(_track_from_api({"videoId": "d"}).thumbnail, "")


class AuthArgsTest(unittest.TestCase):
    def test_from_curl(self):
        curl = "curl 'https://music.youtube.com' -H 'cookie: SID=1' -H 'x-goog: a'"
        out = _from_curl(curl)
        self.assertIn("cookie: SID=1", out)
        self.assertIn("x-goog: a", out)
        self.assertIsNone(_from_curl("GET / HTTP/1.1\nHost: x"))

    def test_cookie_header_so_youtube_e_exige_papisid(self):
        class C:
            def __init__(self, domain, name, value):
                self.domain, self.name, self.value = domain, name, value

        cookies = [
            # google.com não é enviado a music.youtube.com e quebra a sessão
            C(".google.com", "__Secure-3PAPISID", "ruim"),
            C(".youtube.com", "__Secure-3PAPISID", "abc"),
            C(".youtube.com", "SID", "def"),
            C("music.youtube.com", "PREF", "ghi"),
            C(".example.com", "OUTRO", "jkl"),
        ]
        self.assertEqual(
            _cookie_header(cookies),
            "__Secure-3PAPISID=abc; SID=def; PREF=ghi",
        )
        self.assertIsNone(_cookie_header([C(".google.com", "__Secure-3PAPISID", "x")]))

    def test_split_args(self):
        args, query, hidden = _split_args(["app", "--hidden", "--play", "x", "-v"])
        self.assertEqual(args, ["app", "-v"])
        self.assertEqual(query, "x")
        self.assertTrue(hidden)


class StreamResolveErrorTest(unittest.TestCase):
    def test_falha_do_ytdlp_nao_vaza_nome_da_excecao(self):
        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        msgs = []
        resolver = StreamResolver(on_error=msgs.append)
        proc = mock.Mock(
            returncode=1, stdout="", stderr="ERROR: [youtube] sign in required\n"
        )
        err = io.StringIO()
        with mock.patch("ytmtray.core.streams.subprocess.run", return_value=proc), \
                mock.patch("sys.stderr", err):
            self.assertIsNone(resolver.resolve_cached(Track("v", "Rape Me")))
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("RuntimeError", msgs[0])
        self.assertNotIn("Error", msgs[0])
        self.assertIn("Não consegui", msgs[0])
        # o stderr técnico continua disponível para diagnóstico
        self.assertIn("sign in required", err.getvalue())

    def test_timeout_tambem_nao_vaza_excecao(self):
        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        msgs = []
        resolver = StreamResolver(on_error=msgs.append)
        with mock.patch(
            "ytmtray.core.streams.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["yt-dlp"], 45),
        ), mock.patch("sys.stderr", io.StringIO()):
            self.assertIsNone(resolver.resolve_cached(Track("v", "Rape Me")))
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("TimeoutExpired", msgs[0])
        self.assertIn("Não consegui", msgs[0])

    def test_signal_de_erro_do_backend_chega_amigavel(self):
        from ytmtray.core.ytm import Track

        b = Backend()
        received = []
        b.connect("error", lambda _b, msg: received.append(msg))
        proc = mock.Mock(returncode=1, stdout="", stderr="ERROR: unavailable\n")
        with mock.patch("ytmtray.core.streams.subprocess.run", return_value=proc), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertIsNone(b._resolve_cached(Track("v", "Rape Me")))
        loop = GLib.MainLoop()

        def parar():
            if received:
                loop.quit()
                return False
            return True

        GLib.timeout_add(10, parar)
        GLib.timeout_add_seconds(1, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual(received, ["Não consegui tocar esta faixa"])


class StreamPrefetchErrorTest(unittest.TestCase):
    def test_falha_no_prefetch_so_loga_e_nao_avisa_ui(self):
        from concurrent.futures import ThreadPoolExecutor

        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        msgs = []
        pool = ThreadPoolExecutor(max_workers=1)
        resolver = StreamResolver(on_error=msgs.append, pool=pool)
        track = Track("v", "Rape Me")
        proc = mock.Mock(returncode=1, stdout="", stderr="ERROR: unavailable\n")
        err = io.StringIO()
        with mock.patch("ytmtray.core.streams.subprocess.run", return_value=proc), \
                mock.patch("sys.stderr", err):
            resolver.prefetch([track])
            pool.shutdown(wait=True)
            self.assertEqual(msgs, [])
            self.assertIn("falha ao resolver stream", err.getvalue())

            # em foreground a falha vira erro amigável uma única vez
            self.assertIsNone(resolver.resolve_cached(track))
        self.assertEqual(msgs, ["Não consegui tocar esta faixa"])

    def test_resolucoes_concorrentes_nao_rodam_ytdlp_juntas(self):
        import json
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor

        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        ativos = 0
        maximo = 0
        lock = threading.Lock()

        def fake_run(*_args, **_kwargs):
            nonlocal ativos, maximo
            with lock:
                ativos += 1
                maximo = max(maximo, ativos)
            time.sleep(0.05)
            with lock:
                ativos -= 1
            return mock.Mock(
                returncode=0,
                stdout=json.dumps({"url": "http://a", "http_headers": {}}),
                stderr="",
            )

        resolver = StreamResolver(on_error=lambda _m: None)
        tracks = [Track("a", "A"), Track("b", "B")]
        with mock.patch("ytmtray.core.streams.subprocess.run", side_effect=fake_run):
            with ThreadPoolExecutor(max_workers=2) as pool:
                out = list(pool.map(resolver.resolve_cached, tracks))
        self.assertEqual(maximo, 1)
        self.assertEqual(out, [("http://a", ""), ("http://a", "")])

    def test_falha_em_foreground_avisa_uma_vez(self):
        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        msgs = []
        resolver = StreamResolver(on_error=msgs.append)
        proc = mock.Mock(returncode=1, stdout="", stderr="ERROR: unavailable\n")
        with mock.patch("ytmtray.core.streams.subprocess.run", return_value=proc), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertIsNone(resolver.resolve_cached(Track("v", "Rape Me")))
        self.assertEqual(msgs, ["Não consegui tocar esta faixa"])


class StreamInflightTest(unittest.TestCase):
    """Singleflight: waiter espera o owner e o erro sai uma vez só."""

    def _track_waiter_entry(self, resolver, track, count, entered):
        import threading

        ev = resolver._inflight[track.video_id]["event"]
        orig_wait = ev.wait
        seen = 0
        lock = threading.Lock()

        def tracked_wait(*args, **kwargs):
            nonlocal seen
            with lock:
                seen += 1
                if seen >= count:
                    entered.set()
            return orig_wait(*args, **kwargs)

        ev.wait = tracked_wait

    def test_waiter_de_prefetch_em_falha_espera_owner_sem_erro_duplicado(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        started = threading.Event()
        gate = threading.Event()
        entered = threading.Event()
        waiter_out = []

        def fake_run(*_args, **_kwargs):
            started.set()
            gate.wait()
            return mock.Mock(returncode=1, stdout="", stderr="ERROR: unavailable\n")

        msgs = []
        pool = ThreadPoolExecutor(max_workers=1)
        resolver = StreamResolver(on_error=msgs.append, pool=pool)
        track = Track("v", "Rape Me")
        run_mock = mock.Mock(side_effect=fake_run)
        with mock.patch("ytmtray.core.streams.subprocess.run", run_mock), \
                mock.patch("sys.stderr", io.StringIO()):
            resolver.prefetch([track])
            self.assertTrue(started.wait(2))
            self._track_waiter_entry(resolver, track, 1, entered)

            waiter = threading.Thread(
                target=lambda: waiter_out.append(
                    resolver.resolve_cached(track, notify=True)
                )
            )
            waiter.start()
            self.assertTrue(entered.wait(2))
            gate.set()
            waiter.join(2)
            pool.shutdown(wait=True)

        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(waiter_out, [None])
        self.assertEqual(msgs, ["Não consegui tocar esta faixa"])

    def test_dois_waiters_e_owner_em_falha_emitem_uma_vez(self):
        import threading

        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        started = threading.Event()
        gate = threading.Event()
        entered = threading.Event()
        out = []
        lock = threading.Lock()

        def fake_run(*_args, **_kwargs):
            started.set()
            gate.wait()
            return mock.Mock(returncode=1, stdout="", stderr="ERROR: unavailable\n")

        def call(resolver, track):
            res = resolver.resolve_cached(track, notify=True)
            with lock:
                out.append(res)

        msgs = []
        resolver = StreamResolver(on_error=msgs.append)
        track = Track("v", "Rape Me")
        run_mock = mock.Mock(side_effect=fake_run)
        with mock.patch("ytmtray.core.streams.subprocess.run", run_mock), \
                mock.patch("sys.stderr", io.StringIO()):
            threads = [threading.Thread(target=call, args=(resolver, track))]
            threads[0].start()
            self.assertTrue(started.wait(2))
            self._track_waiter_entry(resolver, track, 2, entered)
            for _ in range(2):
                t = threading.Thread(target=call, args=(resolver, track))
                threads.append(t)
                t.start()
            self.assertTrue(entered.wait(2))
            gate.set()
            for t in threads:
                t.join(2)
                self.assertFalse(t.is_alive())

        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(out, [None, None, None])
        self.assertEqual(msgs, ["Não consegui tocar esta faixa"])

    def test_waiter_recebe_mesmo_resultado_de_owner_demorado(self):
        import json
        import threading

        from ytmtray.core.streams import StreamResolver
        from ytmtray.core.ytm import Track

        started = threading.Event()
        gate = threading.Event()
        entered = threading.Event()
        waiter_out = []

        # owner fica bloqueado até gate; waiter só espera o Event do voo,
        # não um relógio (não existe timeout para estourar aqui).
        def fake_run(*_args, **_kwargs):
            started.set()
            gate.wait()
            return mock.Mock(
                returncode=0,
                stdout=json.dumps({"url": "http://ok", "http_headers": {}}),
                stderr="",
            )

        msgs = []
        resolver = StreamResolver(on_error=msgs.append)
        track = Track("v", "Rape Me")
        with mock.patch("ytmtray.core.streams.subprocess.run", side_effect=fake_run), \
                mock.patch("sys.stderr", io.StringIO()):
            owner_out = []
            owner = threading.Thread(
                target=lambda: owner_out.append(
                    resolver.resolve_cached(track, notify=False)
                )
            )
            owner.start()
            self.assertTrue(started.wait(2))
            self._track_waiter_entry(resolver, track, 1, entered)
            waiter = threading.Thread(
                target=lambda: waiter_out.append(
                    resolver.resolve_cached(track, notify=True)
                )
            )
            waiter.start()
            self.assertTrue(entered.wait(2))
            gate.set()
            waiter.join(2)
            owner.join(2)

        self.assertEqual(owner_out, [("http://ok", "")])
        self.assertEqual(waiter_out, owner_out)
        self.assertEqual(msgs, [])


class ThreadPoolTest(unittest.TestCase):
    def test_async_usa_pool_de_trabalho(self):
        b = Backend()
        submits = []

        class _Pool:
            def submit(self, fn, *a, **k):
                submits.append(fn)

        b._work_pool = _Pool()
        out = []
        b._async(lambda x: x + 1, 1, done=lambda v: out.append(v))
        self.assertEqual(len(submits), 1)
        submits[0]()
        loop = GLib.MainLoop()

        def esperar():
            if out:
                loop.quit()
                return False
            return True

        GLib.timeout_add(10, esperar)
        GLib.timeout_add_seconds(1, lambda: (loop.quit(), False)[-1])
        loop.run()
        self.assertEqual(out, [2])

    def test_fetch_bytes_deduplica_url_em_voo(self):
        import threading
        import urllib.request

        b = Backend()
        start = threading.Event()
        release = threading.Event()
        chamadas = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self):
                return b"img"

        def fake_open(url, timeout=15):
            chamadas.append(url)
            start.set()
            release.wait(timeout=2)
            return _Resp()

        out = []
        with mock.patch.object(urllib.request, "urlopen", fake_open):
            b.fetch_bytes("http://x/capa", lambda d: out.append(("a", d)))
            b.fetch_bytes("http://x/capa", lambda d: out.append(("b", d)))
            self.assertTrue(start.wait(timeout=1))
            release.set()
            loop = GLib.MainLoop()

            def esperar():
                if len(out) >= 2:
                    loop.quit()
                    return False
                return True

            GLib.timeout_add(20, esperar)
            GLib.timeout_add_seconds(2, lambda: (loop.quit(), False)[-1])
            loop.run()
        self.assertEqual(chamadas, ["http://x/capa"])
        self.assertEqual(sorted(out), [("a", b"img"), ("b", b"img")])


class StreamVolumeTest(unittest.TestCase):
    def test_valor_limitado_e_apply_sem_max_norm(self):
        from ytmtray.core.mixer import StreamVolume

        v = StreamVolume(150)
        self.assertEqual(v.value, 100)
        v.value = -5
        self.assertEqual(v.value, 0)
        v.value = 42
        self.assertEqual(v.value, 42)
        v._mc = mock.Mock()
        v._mc.get_vol_max_norm.return_value = 0
        v._stream = mock.Mock()
        self.assertFalse(v._apply())
        v._stream.set_volume.assert_not_called()
        v._mc.get_vol_max_norm.return_value = 65536
        self.assertFalse(v._apply())
        v._stream.set_volume.assert_called_once_with(int(65536 * 42 / 100))
        v._stream.push_volume.assert_called_once_with()


class DiskCoverCacheTest(unittest.TestCase):
    def test_grava_le_e_poda_as_mais_antigas(self):
        from ytmtray.storage import DiskCoverCache

        with tempfile.TemporaryDirectory() as d:
            cache = DiskCoverCache(d, "cover-*.img", 2)
            self.assertIsNone(cache.load("cover-a.img"))
            self.assertEqual(cache.store("cover-a.img", b"a"), os.path.join(d, "cover-a.img"))
            os.utime(os.path.join(d, "cover-a.img"), (1000, 1000))
            cache.store("cover-b.img", b"b")
            os.utime(os.path.join(d, "cover-b.img"), (2000, 2000))
            cache.store("cover-c.img", b"c")
            self.assertEqual(sorted(os.listdir(d)), ["cover-b.img", "cover-c.img"])
            self.assertEqual(cache.load("cover-b.img"), b"b")

    def test_falha_de_io_vira_none(self):
        from ytmtray.storage import DiskCoverCache

        cache = DiskCoverCache("/proc/nao-existe/ytmtray", "cover-*.img", 2)
        self.assertIsNone(cache.store("cover-a.img", b"a"))
        self.assertIsNone(cache.load("cover-a.img"))

    def test_max_entries_zero_nao_poda(self):
        from ytmtray.storage import DiskCoverCache

        with tempfile.TemporaryDirectory() as d:
            cache = DiskCoverCache(d, "cover-*.img", 0)
            cache.store("cover-a.img", b"a")
            cache.store("cover-b.img", b"b")
            self.assertEqual(sorted(os.listdir(d)), ["cover-a.img", "cover-b.img"])

    def test_caminho_fora_da_pasta_e_rejeitado(self):
        from ytmtray.storage import DiskCoverCache

        with tempfile.TemporaryDirectory() as d:
            cache = DiskCoverCache(d, "cover-*.img", 2)
            cache.store("cover-a.img", b"a")
            self.assertIsNone(cache.load("../fora.img"))
            self.assertIsNone(cache.store("../fora.img", b"x"))
            with self.assertRaises(ValueError):
                cache.path_for("")
            self.assertEqual(os.listdir(d), ["cover-a.img"])


class AtomicWriteTest(unittest.TestCase):
    def test_grava_json_criando_diretorio_e_permissao(self):
        import json

        from ytmtray.storage import write_json_atomic

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "state.json")
            write_json_atomic(path, {"a": 1}, mode=0o600)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"a": 1})
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            # o .tmp some depois do replace
            self.assertEqual(os.listdir(os.path.dirname(path)), ["state.json"])

    def test_falha_no_meio_preserva_arquivo_antigo(self):
        import json

        from ytmtray.storage import write_json_atomic

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            write_json_atomic(path, {"ok": True})
            with self.assertRaises(TypeError):
                write_json_atomic(path, {"x": object()})
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"ok": True})
            self.assertEqual(os.listdir(d), ["state.json"])

    def test_falha_nao_deixa_tmp(self):
        from ytmtray.storage import write_json_atomic

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            with self.assertRaises(TypeError):
                write_json_atomic(path, {"x": object()})
            self.assertEqual(os.listdir(d), [])
