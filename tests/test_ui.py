"""Testes de UI headless: detalhe, polling e widgets."""

import os
import sys
import time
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
            popup.tab("library").open_playlist({"id": "PL1", "title": "Grande"})
            popup.tab("library").detail.sort.set_selected(1)          # Título
            popup.tab("library").detail.desc_btn.set_active(True)     # Decrescente
            titles = [
                popup.tab("library").detail.store.get_item(i).track.title
                for i in range(popup.tab("library").detail.store.get_n_items())
            ]

        # sort precisa ordenar o conjunto inteiro numa única chamada ao backend
        self.assertEqual(offsets, [0, 100, 200])
        self.assertEqual(len(titles), 250)
        self.assertEqual(titles[0], "Faixa 249")
        self.assertEqual(titles[-1], "Faixa 000")
        self.assertEqual(popup.tab("library").detail.view[0].title, "Faixa 249")
        # terminou de carregar: não fica "N de total" (total da API conta faixas
        # indisponíveis, então o número final pode ser menor)
        self.assertEqual(popup.tab("library").detail.header.get_subtitle(), "250 músicas")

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
            popup.tab("library").open_playlist({"id": "PL1", "title": "Grande"})

            self.assertEqual(offsets, [0, 100, 200])
            self.assertEqual(popup.tab("library").detail.store.get_n_items(), 250)
            self.assertEqual(popup.tab("library").detail.header.get_subtitle(), "250 músicas")

            # busca é local: filtra sem chamar a API de novo
            popup.tab("library").detail.track_filter.set_text("Faixa 24")
            popup.tab("library").detail._filter_changed()
            self.assertEqual(offsets, [0, 100, 200])
            self.assertEqual(popup.tab("library").detail.store.get_n_items(), 10)
            self.assertEqual(popup.tab("library").detail.header.get_subtitle(), "10 de 250")

            popup.tab("library").detail.track_filter.set_text("zzz")
            popup.tab("library").detail._filter_changed()
            self.assertEqual(popup.tab("library").detail.store.get_n_items(), 0)
            self.assertEqual(popup.tab("library").detail.header.get_subtitle(), "Nada encontrado")

            # limpar a busca volta ao conjunto inteiro
            popup.tab("library").detail.track_filter.set_text("")
            popup.tab("library").detail._filter_changed()
            self.assertEqual(popup.tab("library").detail.store.get_n_items(), 250)

    def test_playlist_da_busca_usa_o_mesmo_detalhe_reciclado(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        tracks = [Track(f"v{i}", f"Faixa {i:03d}", "Art", duration=i) for i in range(250)]
        offsets = []

        def fake_page(_self, _pid, offset, limit, cb):
            offsets.append((_pid, offset))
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
            popup.set_expanded(True, tab="search", animate=False)
            popup.tab("search").open_detail("playlist", "PL9", "Da Busca")

            self.assertEqual(
                popup.tab("search").search_detail_pages.get_visible_child_name(), "playlist")
            self.assertEqual(popup.tab("search").search_detail.store.get_n_items(), 250)
            self.assertEqual(
                popup.tab("search").search_detail.header.get_subtitle(), "250 músicas")
            self.assertEqual([p for p, _ in offsets], ["PL9"] * 3)
            # instância própria, separada da aba Playlists
            popup.tab("library")
            self.assertIsNot(popup.tab("search").search_detail, popup.tab("library").detail)

            # artista continua no caminho antigo (sem paginação)
            b.artist_tracks = lambda bid, cb: cb([Track("a", "t")])
            popup.tab("search").open_detail("artist", "C1", "Artista")
            self.assertEqual(
                popup.tab("search").search_detail_pages.get_visible_child_name(), "tracks")
            self.assertEqual(len(popup.tab("search")._detail_tracks), 1)

    def test_resultados_da_busca_mostram_capa(self):
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf, Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 60, 60)
        _, png = pb.save_to_bufferv("png", [], [])

        b = Backend()
        b.check_auth = lambda _cb: None
        b.fetch_bytes = lambda url, cb: cb(png)
        popup = Popup(None, b)
        popup.set_expanded(True, tab="search", animate=False)
        popup.tab("search")._filter = "artists"
        popup.tab("search")._query = "x"
        popup.tab("search")._results = [("Artista", "UC123", "http://x/capa.jpg")]
        popup.tab("search")._shown = 18
        popup.tab("search")._render_results()
        _run_once(lambda done: GLib.timeout_add(200, lambda: (done(None), False)[-1]))

        row = popup.tab("search").search_list.get_first_child().get_child()
        self.assertIsNotNone(row.cover._pic.get_paintable())
        self.assertIsNone(row.cover._raw_data)

        # sem cover: mantém o ícone genérico
        popup.tab("search")._results = [("Outro", "UC456", "")]
        popup.tab("search")._render_results()
        row = popup.tab("search").search_list.get_first_child().get_child()
        self.assertIsNone(row.cover._pic.get_paintable())
        self.assertIsNone(row.cover._raw_data)

    def test_musicas_da_busca_e_fila_mostram_capa(self):
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf, Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup
        from ytmtray.ui.widgets import CoverImage

        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 60, 60)
        _, png = pb.save_to_bufferv("png", [], [])

        b = Backend()
        b.check_auth = lambda _cb: None
        b.fetch_bytes = lambda url, cb: cb(png)
        popup = Popup(None, b)
        popup.set_expanded(True, tab="search", animate=False)
        popup.tab("search")._filter = "songs"
        popup.tab("search")._query = "x"
        tracks = [
            Track("v1", "Faixa", "Art", duration=180, thumbnail="http://x/capa.jpg"),
            Track("v2", "Sem capa", "Art", duration=180),
        ]
        popup.tab("search")._results = tracks
        popup.tab("search")._shown = 18
        popup.tab("search")._render_results()
        # capa decodifica fora do caminho síncrono: roda o loop p/ aplicar
        _run_once(lambda done: GLib.timeout_add(200, lambda: (done(None), False)[-1]))

        def capa_da_linha(row):
            out = []

            def walk(w):
                if isinstance(w, CoverImage):
                    out.append(w)
                    return
                c = w.get_first_child()
                while c:
                    walk(c)
                    c = c.get_next_sibling()

            walk(row)
            return out[0] if out else None

        capa = capa_da_linha(popup.tab("search").search_list.get_first_child().get_child())
        self.assertIsNotNone(capa)
        self.assertIsNotNone(capa._pic.get_paintable())
        self.assertIsNone(capa._raw_data)
        sem_capa = capa_da_linha(
            popup.tab("search").search_list.get_first_child().get_next_sibling().get_child())
        self.assertTrue(sem_capa is None or sem_capa._pic.get_paintable() is None)

        # fila também mostra capa; sem ícone de equalizador na faixa atual
        b.queue = list(tracks)
        b.index = 0
        popup.tab("queue")
        popup.tab("queue").refresh()
        _run_once(lambda done: GLib.timeout_add(200, lambda: (done(None), False)[-1]))
        fila = popup.tab("queue").queue_list.get_first_child().get_child()
        capa_fila = capa_da_linha(fila)
        self.assertIsNotNone(capa_fila)
        self.assertIsNotNone(capa_fila._pic.get_paintable())
        self.assertIsNone(capa_fila._raw_data)
        self.assertFalse(fila._eq.get_visible())
        self.assertTrue(fila._title.has_css_class("playing-title"))
        sem_capa_fila = capa_da_linha(
            popup.tab("queue").queue_list.get_first_child().get_next_sibling().get_child())
        self.assertTrue(sem_capa_fila is None or sem_capa_fila._pic.get_paintable() is None)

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
            popup.tab("library").open_playlist({"id": "PL1", "title": "Grande"})
            self.assertEqual(len(pend), 1)

            # busca numa faixa que ainda não chegou: precisa avisar
            popup.tab("library").detail.track_filter.set_text("Faixa 24")
            popup.tab("library").detail._filter_changed()
            self.assertEqual(popup.tab("library").detail.store.get_n_items(), 0)
            self.assertEqual(
                popup.tab("library").detail.header.get_subtitle(), "Buscando… 100 de 250")
            self.assertTrue(popup.tab("library").detail.filter_spin.get_visible())

            pend[0]({"tracks": tracks[100:], "total": 250, "has_more": False})
            self.assertEqual(
                popup.tab("library").detail.header.get_subtitle(), "10 de 250")
            self.assertFalse(popup.tab("library").detail.filter_spin.get_visible())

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
        popup.tab("library").hover("P1")
        popup.tab("library").hover("P2")
        popup.tab("library").hover("P3")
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
        popup.player_bar.cover.set_bytes(png)

        self.assertEqual(popup.player_bar.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 64)
        self.assertEqual(popup.player_bar.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 64)

        popup.set_expanded(True, tab="search", animate=False)
        for tab in ("search", "queue", "library", "search"):
            popup._open_tab(tab)
            self.assertEqual(
                popup.player_bar.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 40
            )
            self.assertEqual(
                popup.player_bar.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 40
            )

        popup.set_expanded(False, animate=False)
        self.assertEqual(popup.player_bar.cover.measure(Gtk.Orientation.HORIZONTAL, -1).natural, 64)
        self.assertEqual(popup.player_bar.cover.measure(Gtk.Orientation.VERTICAL, -1).natural, 64)

    def test_refresh_da_fila_nao_retem_geracoes_antigas(self):
        import gc
        import weakref

        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._play_index = lambda _i: None
        b.fetch_bytes = lambda url, cb: None
        popup = Popup(None, b)
        qt = popup.tab("queue")
        gens = []
        for gen in range(3):
            b.queue = [
                Track(f"g{gen}v{i}", f"g{gen}t{i}", thumbnail="http://x/capa.jpg")
                for i in range(50)
            ]
            b.index = 0
            qt.refresh()
            refs = []
            child = qt.queue_list.get_first_child()
            while child:
                refs.append(weakref.ref(child))
                child = child.get_next_sibling()
            gens.append(refs)
            gc.collect()
            self.assertEqual(len(refs), 50)
            self.assertEqual(sum(1 for r in refs if r() is not None), 50)
            self.assertLessEqual(
                sum(sum(1 for r in g if r() is not None) for g in gens), 50
            )
        b.queue = []
        b.index = -1
        qt.refresh()
        gc.collect()
        self.assertEqual(sum(sum(1 for r in g if r() is not None) for g in gens), 0)

    def test_fila_caminhos_rapidos_preservam_estado_e_indices(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        from ytmtray.ui import Popup

        b = Backend()
        b.check_auth = lambda _cb: None
        b._play_index = lambda _i: None
        b.fetch_bytes = lambda url, cb: None
        popup = Popup(None, b)
        qt = popup.tab("queue")
        tracks = [Track(f"v{i}", f"t{i}") for i in range(3)]
        b.queue = list(tracks)
        b.index = 0
        qt.refresh()
        rows = list(qt._rows)

        def tips(row):
            box = row.get_child()._actions_box
            out = []
            c = box.get_first_child()
            while c:
                out.append(c.get_tooltip_text())
                c = c.get_next_sibling()
            return out

        def drag_index(row):
            from gi.repository import Gdk

            ctrls = row.observe_controllers()
            src = next(ctrls.get_item(i) for i in range(ctrls.get_n_items())
                       if isinstance(ctrls.get_item(i), Gtk.DragSource))
            seen = []
            orig = Gdk.ContentProvider.new_for_value

            def capture(v):
                seen.append(v)
                return orig(v)

            with mock.patch.object(Gdk.ContentProvider, "new_for_value", side_effect=capture):
                src.emit("prepare", 0.0, 0.0)
            return seen[0]

        self.assertIn("Tocar a seguir", tips(rows[1]))
        self.assertNotIn("Tocar a seguir", tips(rows[0]))
        # só a faixa atual mudou: reutiliza as linhas e troca só as ações
        b.index = 2
        qt.refresh()
        self.assertEqual(qt._rows, rows)
        self.assertTrue(rows[2].get_child()._title.has_css_class("playing-title"))
        self.assertFalse(rows[0].get_child()._title.has_css_class("playing-title"))
        self.assertIn("Tocar a seguir", tips(rows[0]))
        self.assertNotIn("Tocar a seguir", tips(rows[2]))
        # prefixo igual: anexa só o sufixo, com índice de drag correto
        b.queue = tracks + [Track("v3", "t3")]
        qt.refresh()
        self.assertEqual(qt._rows[:3], rows)
        self.assertEqual(len(qt._rows), 4)
        self.assertEqual(drag_index(qt._rows[3]), "3")
        self.assertIn("Descer", tips(rows[2]))


class PlayerErrorTest(unittest.TestCase):
    def _barra(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")
        from ytmtray.ui.player import PlayerBar

        b = Backend()
        b.queue = [Track("v", "Rape Me", "Nirvana")]
        b.index = 0
        return PlayerBar(
            b,
            on_open_tab=lambda *_: None,
            on_toggle_expand=lambda: None,
            on_state_changed=lambda: None,
        )

    def test_erro_amigavel_aparece_e_volta_ao_artista(self):
        bar = self._barra()
        bar.show_error("Não consegui tocar esta faixa")
        self.assertEqual(bar.artist_lbl.get_text(), "Não consegui tocar esta faixa")
        bar._tick()
        self.assertEqual(bar.artist_lbl.get_text(), "Não consegui tocar esta faixa")
        bar._error_ts = time.monotonic() - 6
        bar._tick()
        self.assertEqual(bar.artist_lbl.get_text(), "Nirvana")

    def test_show_error_sanitiza_excecao_crua(self):
        bar = self._barra()
        bar.show_error("resolve: RuntimeError")
        texto = bar.artist_lbl.get_text()
        self.assertNotIn("RuntimeError", texto)
        self.assertIn("Não consegui", texto)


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
        self.assertNotEqual(popup.player_bar._tick_id, 0)
        popup.hide()
        roda()
        self.assertEqual(popup.player_bar._tick_id, 0)


class PopupStateTest(unittest.TestCase):
    def test_estado_nao_dicionario_nao_quebra(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        if not Gtk.init_check():
            self.skipTest("sem display gráfico")

        import tempfile

        from ytmtray.ui import Popup

        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "state.json")
            with open(state, "w", encoding="utf-8") as fh:
                fh.write("[1, 2, 3]")
            b = Backend()
            b.check_auth = lambda _cb: None
            popup = Popup(None, b, state_file=state)
            self.assertEqual(popup._last_tab, "search")

    def _popup_tmp(self, data):
        import json
        import tempfile

        from ytmtray.ui import Popup

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = os.path.join(tmp.name, "state.json")
        with open(state, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        b = Backend()
        b.check_auth = lambda _cb: None
        return Popup(None, b, state_file=state)

    def test_app_abre_sempre_expandido(self):
        _gtk_or_skip(self)
        popup = self._popup_tmp({"expanded": False, "last_tab": "queue"})
        self.assertTrue(popup._expanded)
        self.assertEqual(popup._last_tab, "queue")
        popup._restore_state()
        self.assertTrue(popup.revealer.get_reveal_child())

    def test_esc_esconde_direto(self):
        _gtk_or_skip(self)
        from gi.repository import Gdk

        popup = self._popup_tmp({"last_tab": "search"})
        popup._on_hide = mock.Mock()
        self.assertTrue(popup._on_key(None, Gdk.KEY_Escape, 0, 0))
        popup._on_hide.assert_called_once_with()


def _gtk_or_skip(case):
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    if not Gtk.init_check():
        case.skipTest("sem display gráfico")
    return Gtk


class SecondaryClickMenuTest(unittest.TestCase):
    def test_botao_direito_na_linha_abre_menu_da_linha(self):
        Gtk = _gtk_or_skip(self)
        from ytmtray.ui.widgets import TrackRow

        track = Track("v1", "Faixa", "Art")
        row = TrackRow(track, menu_builder=lambda t, pop: Gtk.Box())
        self.assertIsNotNone(row._pop)
        pop = mock.Mock()
        pop.get_parent.return_value = row
        row._pop = pop
        row._on_secondary_click(mock.Mock(), 1, 5, 5)
        pop.popup.assert_called_once_with()

    def test_botao_direito_sem_faixa_nao_abre_menu(self):
        _gtk_or_skip(self)
        from ytmtray.ui.widgets import TrackRow

        row = TrackRow(menu_builder=lambda t, pop: None)
        pop = mock.Mock()
        row._pop = pop
        row._on_secondary_click(mock.Mock(), 1, 0, 0)
        pop.set_pointing_to.assert_not_called()
        pop.popup.assert_not_called()

    def test_botao_direito_no_player_abre_menu_da_faixa_atual(self):
        _gtk_or_skip(self)
        from ytmtray.ui.player import PlayerBar

        track = Track("v1", "Tocando", "Art")
        b = Backend()
        b.queue = [track]
        b.index = 0
        seen = []

        def menu_body(t, pop):
            seen.append(t)
            return mock.Mock()

        bar = PlayerBar(
            b,
            on_open_tab=lambda *_: None,
            on_toggle_expand=lambda: None,
            on_state_changed=lambda: None,
            on_track_menu=menu_body,
        )
        pop = mock.Mock()
        pop.get_parent.return_value = bar
        bar._track_pop = pop
        gesture = mock.Mock()
        gesture.get_widget.return_value = bar
        bar._on_track_secondary(gesture, 1, 5, 5)
        self.assertEqual(seen, [track])
        pop.set_child.assert_called_once()
        pop.popup.assert_called_once_with()

    def test_botao_direito_no_player_sem_faixa_nao_abre(self):
        _gtk_or_skip(self)
        from ytmtray.ui.player import PlayerBar

        b = Backend()
        seen = []
        bar = PlayerBar(
            b,
            on_open_tab=lambda *_: None,
            on_toggle_expand=lambda: None,
            on_state_changed=lambda: None,
            on_track_menu=lambda t, pop: seen.append(t),
        )
        bar._track_pop = mock.Mock()
        bar._on_track_secondary(mock.Mock(), 1, 0, 0)
        self.assertEqual(seen, [])
        bar._track_pop.popup.assert_not_called()


class LazyQueueRefreshTest(unittest.TestCase):
    def test_fila_so_constroi_ao_mostrar_a_aba(self):
        _gtk_or_skip(self)
        import tempfile

        from ytmtray.ui import Popup

        with tempfile.TemporaryDirectory() as d:
            b = Backend()
            b.check_auth = lambda _cb: None
            b.queue = [Track(f"v{i}", f"F{i}", "Art") for i in range(3)]
            b.index = 0
            popup = Popup(None, b, state_file=os.path.join(d, "state.json"))
            popup._ensure_tabs()
            queue = popup._tabs["queue"]
            # _ensure_tabs não paga mais o refresh da fila (caminho de abertura)
            self.assertEqual(queue._rows, [])
            popup.stack.set_visible_child_name("queue")
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)
            self.assertEqual(len(queue._rows), 3)
