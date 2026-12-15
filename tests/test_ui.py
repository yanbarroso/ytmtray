"""Testes de UI headless: detalhe, polling e widgets."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gi.repository import GLib

from tests._helpers import _run_once
from ytmtray.backend import Backend, Track
from ytmtray.main import _snapshot_delay


class UiWidgetsTest(unittest.TestCase):
    def test_sort_da_playlist_carrega_todas_as_paginas(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        offsets = []

        def fake_page(_self, _pid, offset, limit, cb):
            offsets.append(offset)
            chunk = tracks[offset:offset + limit]
            cb({
                "tracks": chunk,
                "total": len(tracks),
                "has_more": offset + limit < len(tracks),
            })

        b = Backend()
        b.check_auth = lambda _cb: None
        with mock.patch.object(Backend, "playlist_page", fake_page):
            popup = Popup(None, b)
            popup.set_expanded(True, tab="library", animate=False)
            popup._open_playlist_detail({"id": "PL1", "title": "Grande"})
            popup.pl_sort.set_selected(1)          # Título
            popup.pl_desc_btn.set_active(True)     # Decrescente
            titles = [
                popup.pl_store.get_item(i).track.title
                for i in range(popup.pl_store.get_n_items())
            ]

        # sort precisa ordenar o conjunto inteiro numa única chamada ao backend
        self.assertEqual(offsets, [0, 100, 200])
        self.assertEqual(len(titles), 250)
        self.assertEqual(titles[0], "Faixa 249")
        self.assertEqual(titles[-1], "Faixa 000")
        self.assertEqual(popup._pl_view[0].title, "Faixa 249")
        # terminou de carregar: não fica "N de total" (total da API conta faixas
        # indisponíveis, então o número final pode ser menor)
        self.assertEqual(popup.pl_detail_header.get_subtitle(), "250 músicas")

    def test_detalhe_carrega_tudo_sozinho_e_filtra(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        offsets = []

        def fake_page(_self, _pid, offset, limit, cb):
            offsets.append(offset)
            chunk = tracks[offset:offset + limit]
            cb({
                "tracks": chunk,
                "total": len(tracks),
                "has_more": offset + limit < len(tracks),
            })

        b = Backend()
        b.check_auth = lambda _cb: None
        with mock.patch.object(Backend, "playlist_page", fake_page):
            popup = Popup(None, b)
            popup.set_expanded(True, tab="library", animate=False)
            # sem escolher ordenação: o detalhe carrega o resto sozinho
            popup._open_playlist_detail({"id": "PL1", "title": "Grande"})

            self.assertEqual(offsets, [0, 100, 200])
            self.assertEqual(popup.pl_store.get_n_items(), 250)
            self.assertEqual(popup.pl_detail_header.get_subtitle(), "250 músicas")

            # busca é local: filtra sem chamar a API de novo
            popup.pl_track_filter.set_text("Faixa 24")
            popup._pl_filter_changed()
            self.assertEqual(offsets, [0, 100, 200])
            self.assertEqual(popup.pl_store.get_n_items(), 10)
            self.assertEqual(popup.pl_detail_header.get_subtitle(), "10 de 250")

            popup.pl_track_filter.set_text("zzz")
            popup._pl_filter_changed()
            self.assertEqual(popup.pl_store.get_n_items(), 0)
            self.assertEqual(popup.pl_detail_header.get_subtitle(), "Nada encontrado")

            # limpar a busca volta ao conjunto inteiro
            popup.pl_track_filter.set_text("")
            popup._pl_filter_changed()
            self.assertEqual(popup.pl_store.get_n_items(), 250)

    def test_busca_avisa_enquanto_o_resto_carrega(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        pend = []

        def fake_page(_self, _pid, offset, limit, cb):
            if offset == 0:
                cb({"tracks": tracks[:100], "total": 250, "has_more": True})
            else:
                pend.append(cb)

        b = Backend()
        b.check_auth = lambda _cb: None
        with mock.patch.object(Backend, "playlist_page", fake_page):
            popup = Popup(None, b)
            popup.set_expanded(True, tab="library", animate=False)
            popup._open_playlist_detail({"id": "PL1", "title": "Grande"})
            self.assertEqual(len(pend), 1)

            # busca numa faixa que ainda não chegou: precisa avisar
            popup.pl_track_filter.set_text("Faixa 24")
            popup._pl_filter_changed()
            self.assertEqual(popup.pl_store.get_n_items(), 0)
            self.assertEqual(
                popup.pl_detail_header.get_subtitle(), "Buscando… 100 de 250")
            self.assertTrue(popup.pl_filter_spin.get_visible())

            pend[0]({"tracks": tracks[100:], "total": 250, "has_more": False})
            self.assertEqual(
                popup.pl_detail_header.get_subtitle(), "10 de 250")
            self.assertFalse(popup.pl_filter_spin.get_visible())

    def test_hover_tem_debounce_e_so_o_ultimo_prefetca(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        pedidos = []
        b.prefetch_playlist = lambda pid, priority=False: pedidos.append(pid)

        popup = Popup(None, b)
        popup.set_expanded(True, tab="library", animate=False)
        # mouse atravessando três linhas em menos de 250 ms
        popup._pl_hover("P1")
        popup._pl_hover("P2")
        popup._pl_hover("P3")
        _run_once(lambda done: GLib.timeout_add(400, lambda: (done(None), False)[-1]))
        self.assertEqual(pedidos, ["P3"])

    def test_capa_mantem_tamanho_fixo_entre_abas(self):
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import GdkPixbuf, Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 120, 80)
        _, png = pb.save_to_bufferv("png", [], [])

        b = Backend()
        b.check_auth = lambda _cb: None
        popup = Popup(None, b)
        # state.json do usuário pode abrir expandido: garante o estado recolhido
        popup.set_expanded(False, animate=False)
        popup.cover.set_bytes(png)

        self.assertEqual(popup.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 64)
        self.assertEqual(popup.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 64)

        popup.set_expanded(True, tab="search", animate=False)
        for tab in ("search", "queue", "library", "search"):
            popup._open_tab(tab)
            self.assertEqual(
                popup.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 40
            )
            self.assertEqual(
                popup.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 40
            )

        popup.set_expanded(False, animate=False)
        self.assertEqual(popup.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 64)
        self.assertEqual(popup.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 64)


class PollingTest(unittest.TestCase):
    def test_intervalo_do_snapshot_por_estado(self):
        self.assertEqual(_snapshot_delay(True, True), 500)
        self.assertEqual(_snapshot_delay(False, True), 1000)
        self.assertEqual(_snapshot_delay(False, False), 2000)

    def test_tick_para_com_popup_fechado_e_volta_ao_mostrar(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._play_index = lambda _i: None
        popup = Popup(None, b)

        def roda(ms=60):
            loop = GLib.MainLoop()
            GLib.timeout_add(ms, lambda: (loop.quit(), False)[-1])
            GLib.timeout_add_seconds(1, lambda: (loop.quit(), False)[-1])
            loop.run()

        popup.present()
        roda()
        self.assertNotEqual(popup._tick_id, 0)
        popup.hide()
        roda()
        self.assertEqual(popup._tick_id, 0)
