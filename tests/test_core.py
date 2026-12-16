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
            self.assertIsNone(resolver.resolve(Track("v", "Rape Me")))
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
            self.assertIsNone(resolver.resolve(Track("v", "Rape Me")))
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
            self.assertIsNone(b.streams.resolve(Track("v", "Rape Me")))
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


class DiskCoverCacheTest(unittest.TestCase):
    def test_grava_le_e_poda_as_mais_antigas(self):
        import time

        from ytmtray.storage import DiskCoverCache

        with tempfile.TemporaryDirectory() as d:
            cache = DiskCoverCache(d, "cover-*.img", 2)
            self.assertIsNone(cache.load("cover-a.img"))
            self.assertEqual(cache.store("cover-a.img", b"a"), os.path.join(d, "cover-a.img"))
            time.sleep(0.02)
            cache.store("cover-b.img", b"b")
            time.sleep(0.02)
            cache.store("cover-c.img", b"c")
            self.assertEqual(sorted(os.listdir(d)), ["cover-b.img", "cover-c.img"])
            self.assertEqual(cache.load("cover-b.img"), b"b")

    def test_falha_de_io_vira_none(self):
        from ytmtray.storage import DiskCoverCache

        cache = DiskCoverCache("/proc/nao-existe/ytmtray", "cover-*.img", 2)
        self.assertIsNone(cache.store("cover-a.img", b"a"))
        self.assertIsNone(cache.load("cover-a.img"))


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
