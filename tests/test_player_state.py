"""Repetir/aleatório são do daemon; o popup não pode sobrescrevê-los."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from ytmtray.backend import Backend, Track  # noqa: E402


def _roda(ms=60):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


class PlayerStateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "player-state.json")
        self.legacy = os.path.join(tmp.name, "state.json")
        self.b = Backend()

    def _grava(self, path, data):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def _lido(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_cada_mudanca_e_gravada_e_avisada(self):
        self.b.restore_player_state(self.path)
        eventos = []
        self.b.mpris_hook = lambda *a: eventos.append(a)
        self.b.set_repeat("one")
        self.b.set_shuffle(True)
        self.assertEqual(self._lido(), {"repeat": "one", "shuffle": True})
        self.assertEqual(eventos, [("options",), ("options",)])
        # repetir o mesmo valor não regrava nem avisa
        self.b.set_repeat("one")
        self.assertEqual(len(eventos), 2)
        outro = Backend()
        outro.restore_player_state(self.path)
        self.assertEqual((outro.repeat, outro.shuffle), ("one", True))

    def test_migra_do_state_json_so_quando_nao_ha_arquivo_novo(self):
        self._grava(self.legacy, {"repeat": "all", "shuffle": True})
        self.b.restore_player_state(self.path, legacy=self.legacy)
        self.assertEqual((self.b.repeat, self.b.shuffle), ("all", True))
        self._grava(self.path, {"repeat": "off", "shuffle": False})
        self.b.restore_player_state(self.path, legacy=self.legacy)
        self.assertEqual((self.b.repeat, self.b.shuffle), ("off", False))

    def test_arquivo_invalido_usa_o_padrao(self):
        self._grava(self.path, [1, 2])
        self.b.restore_player_state(self.path)
        self.assertEqual((self.b.repeat, self.b.shuffle), ("off", False))

    def test_abrir_o_popup_preserva_repetir_e_aleatorio(self):
        if not Gtk.init_check():
            self.skipTest("sem display gráfico")
        from ytmtray.ui import Popup

        self._grava(self.legacy, {"last_tab": "queue", "repeat": "off", "shuffle": False})
        self.b.check_auth = lambda _cb: None
        self.b.set_repeat("one")
        self.b.set_shuffle(True)
        popup = Popup(None, self.b, state_file=self.legacy)
        self.assertEqual(popup._last_tab, "queue")
        self.assertEqual((self.b.repeat, self.b.shuffle), ("one", True))
        # mudança vinda de fora aparece no botão
        self.b.set_repeat("off")
        fila = popup.tab("queue")
        fila.refresh()
        self.assertEqual(fila.repeat_btn.get_tooltip_text(), "Repetir: desligado")
        self.assertTrue(fila.shuffle_btn.get_active())

    def test_repetir_faixa_toca_o_mesmo_indice_no_eof(self):
        tocadas = []
        self.b._play_index = tocadas.append
        self.b.queue = [Track("a", "A"), Track("b", "B")]
        self.b.index = 0
        self.b.set_repeat("one")
        self.b._retried.add("a")
        self.b._on_end_file({"reason": b"eof"})
        _roda()
        self.assertEqual(tocadas, [0])
        self.assertNotIn("a", self.b._retried)


class PopupBugsTest(unittest.TestCase):
    def setUp(self):
        if not Gtk.init_check():
            self.skipTest("sem display gráfico")
        from ytmtray.ui import Popup

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Backend()
        self.b.check_auth = lambda _cb: None
        self.b._play_index = lambda i: None
        self.b.prefetch = lambda _t: None
        self.tracks = [Track(f"v{i}", f"t{i}", duration=60) for i in range(4)]
        self.popup = Popup(None, self.b, state_file=os.path.join(tmp.name, "s.json"))
        self.search = self.popup.tab("search")
        self.queue = self.popup.tab("queue")

    def _textos(self, widget):
        out = [widget.get_text()] if isinstance(widget, Gtk.Label) else []
        child = widget.get_first_child()
        while child is not None:
            out += self._textos(child)
            child = child.get_next_sibling()
        return out

    def _tocando(self, listbox):
        row, out = listbox.get_first_child(), []
        while row is not None:
            if row.get_child()._title.has_css_class("playing-title"):
                out.append(row.get_child()._track.video_id)
            row = row.get_next_sibling()
        return out

    def test_busca_vazia_orienta_ao_abrir_e_ao_limpar(self):
        self.assertEqual(self._textos(self.search.search_list), ["Digite para buscar"])
        self.search._query = "x"
        self.search._set_results(self.tracks)
        self.search._on_search_changed(self.search.search_entry)
        self.assertEqual(self._textos(self.search.search_list), ["Digite para buscar"])

    def test_destaque_segue_a_faixa_atual_na_busca(self):
        self.b.queue, self.b.index = list(self.tracks), 0
        self.search._set_results(self.tracks)
        self.assertEqual(self._tocando(self.search.search_list), ["v0"])
        self.b.index = 2
        self.b.emit("queue-changed")
        self.assertEqual(self._tocando(self.search.search_list), ["v2"])

    def test_enter_na_linha_toca_uma_vez(self):
        self.b.play_radio = mock.Mock()
        self.search._set_results(self.tracks)
        self.search.search_list.get_row_at_index(1).emit("activate")
        self.b.play_radio.assert_called_once_with(self.tracks[1])

    def test_enter_na_colecao_abre(self):
        self.search._filter = "artists"
        self.search.open_detail = mock.Mock()
        self.search._set_results([("Artista", "UC1", "")])
        self.search.search_list.get_row_at_index(0).emit("activate")
        self.search.open_detail.assert_called_once_with("artist", "UC1", "Artista")

    def test_ativar_no_detalhe_toca_na_ordem_exibida(self):
        detail = self.popup.tab("library").detail
        self.b.set_queue = mock.Mock()
        detail._view = self.tracks
        detail.list_view.emit("activate", 2)
        self.b.set_queue.assert_called_once_with(self.tracks, 2)

    def test_cabecalho_da_fila_some_vazio_e_usa_singular(self):
        self.queue.refresh()
        self.assertFalse(self.queue._top.get_visible())
        self.b.queue, self.b.index = self.tracks[:1], 0
        self.queue.refresh()
        self.assertTrue(self.queue._top.get_visible())
        self.assertEqual(self.queue.queue_footer.get_text(), "1 faixa · 1:00")
        self.b.queue, self.b.index = list(self.tracks), 2
        self.queue.refresh()
        self.assertEqual(self.queue.queue_footer.get_text(), "3 de 4 · 4:00")
        self.b.queue, self.b.index = [], -1
        self.queue.refresh()
        self.assertFalse(self.queue._top.get_visible())

    def test_modos_da_fila_mudam_o_backend(self):
        self.b.queue, self.b.index = list(self.tracks), 2
        self.queue.refresh()
        self.queue.repeat_btn.emit("clicked")
        self.assertEqual(self.b.repeat, "all")
        self.assertTrue(self.queue.repeat_btn.has_css_class("accent"))
        self.queue.shuffle_btn.set_active(True)
        self.assertTrue(self.b.shuffle)
        # a atual vem para o começo e segue marcada
        self.assertEqual(self.b.index, 0)
        self.assertEqual(self._tocando(self.queue.queue_list), ["v2"])

    def test_refletir_o_modo_nao_embaralha_de_novo(self):
        self.b.set_shuffle = mock.Mock()
        self.b.shuffle = True
        self.queue.refresh()
        self.assertTrue(self.queue.shuffle_btn.get_active())
        self.b.set_shuffle.assert_not_called()

    def test_limpar_pede_confirmacao(self):
        self.b.clear_queue = mock.Mock()
        self.b.queue, self.b.index = list(self.tracks), 0
        self.queue.refresh()
        self.assertTrue(self.queue.clear_confirm.is_ancestor(
            self.queue.clear_btn.get_popover()))
        self.b.clear_queue.assert_not_called()
        self.queue.clear_confirm.emit("clicked")
        self.b.clear_queue.assert_called_once_with()

    def test_acoes_do_menu_agem_na_linha_certa(self):
        self.b.queue, self.b.index = list(self.tracks), 0
        ids = lambda: [t.video_id for t in self.b.queue]  # noqa: E731
        dict(self.queue._menu_items(3))["Tocar a seguir"]()
        self.assertEqual(ids(), ["v0", "v3", "v1", "v2"])
        dict(self.queue._menu_items(3))["Subir"]()
        self.assertEqual(ids(), ["v0", "v3", "v2", "v1"])
        dict(self.queue._menu_items(1))["Descer"]()
        self.assertEqual(ids(), ["v0", "v2", "v3", "v1"])
        dict(self.queue._menu_items(1))["Remover da fila"]()
        self.assertEqual(ids(), ["v0", "v3", "v1"])

    def test_arraste_marca_o_lado_em_que_a_faixa_cai(self):
        self.b.queue, self.b.index = list(self.tracks), 0
        self.queue.refresh()
        rows = self.queue._rows
        self.queue._drag_index = 1
        self.queue._mark_drop(rows[3])
        self.assertTrue(rows[3].has_css_class("drop-after"))
        self.queue._mark_drop(rows[0])
        self.assertFalse(rows[3].has_css_class("drop-after"))
        self.assertTrue(rows[0].has_css_class("drop-before"))
        self.queue._mark_drop(rows[1])
        self.assertFalse(rows[1].has_css_class("drop-before"))
        self.queue._mark_drop(None)

    def test_arraste_mantem_o_popup_aberto(self):
        self.assertFalse(self.popup._keeps_open())
        self.b.queue, self.b.index = list(self.tracks), 0
        self.queue.refresh()
        origem = mock.Mock()
        origem.get_widget.return_value = self.queue._rows[1]
        self.queue._on_drag_begin(origem)
        self.assertTrue(self.popup._keeps_open())
        self.queue._on_drag_end(origem)
        self.assertTrue(self.popup._keeps_open())
        _roda(600)
        self.assertFalse(self.popup._keeps_open())

    def test_linha_atual_recebe_fundo_e_icone(self):
        self.b.queue, self.b.index = list(self.tracks), 1
        self.queue.refresh()
        linhas = [r.get_child() for r in self.queue._rows]
        self.assertTrue(linhas[1].has_css_class("playing"))
        self.b.index = 2
        self.queue.refresh()
        self.assertFalse(linhas[1].has_css_class("playing"))
        self.assertTrue(linhas[2].has_css_class("playing"))
        self.assertTrue(linhas[2]._cover._playing_icon.get_visible())

    def test_textos_de_duracao_e_contagem(self):
        from ytmtray.ui.common import _fmt, _plural

        self.assertEqual([_fmt(59), _fmt(3599), _fmt(4500)], ["0:59", "59:59", "1:15:00"])
        self.assertEqual([_plural(1, "música"), _plural("1", "música"), _plural(2, "faixa")],
                         ["1 música", "1 música", "2 faixas"])


class PlayerHeaderTest(unittest.TestCase):
    """Cabeçalho do popup: controles sempre à mão e um só seek por gesto."""

    def setUp(self):
        if not Gtk.init_check():
            self.skipTest("sem display gráfico")
        from ytmtray.ui.player import PlayerBar

        self.b = Backend()
        self.b.seek = mock.Mock()
        self.b.set_like = mock.Mock()
        self.bar = PlayerBar(
            self.b, on_open_tab=lambda *_: None)
        self.botoes = (self.bar.like_btn, self.bar.prev_btn,
                       self.bar.play_btn, self.bar.next_btn)

    def _evento(self, kind):
        # como no GTK real: o argumento do sinal chega None
        controlador = mock.Mock()
        controlador.get_current_event().get_event_type.return_value = kind
        self.bar._on_seek_event(controlador, None)

    def _com_barra(self):
        self.bar.progress.set_range(0, 200)
        self.bar.progress.set_sensitive(True)

    def test_controles_ligam_so_com_faixa(self):
        self.bar._tick()
        self.assertFalse(any(w.get_sensitive() for w in self.botoes))
        self.assertFalse(self.bar.progress.get_sensitive())
        self.b.queue, self.b.index = [Track("a", "A")], 0
        self.bar._tick()
        self.assertTrue(all(w.get_sensitive() for w in self.botoes))
        self.assertTrue(all(w.is_ancestor(self.bar) for w in self.botoes))

    def test_ficar_sem_faixa_limpa_o_curtir_sem_descurtir(self):
        self.b.queue, self.b.index = [Track("a", "A")], 0
        self.b.is_liked = lambda _v: True
        self.bar._tick()
        self.assertTrue(self.bar.like_btn.get_active())
        self.b.queue, self.b.index = [], -1
        self.bar._tick()
        self.assertFalse(self.bar.like_btn.get_active())
        self.b.set_like.assert_not_called()

    def test_arraste_so_envia_ao_soltar(self):
        from gi.repository import Gdk

        self._com_barra()
        self._evento(Gdk.EventType.BUTTON_PRESS)
        for valor in (20, 80, 999):
            self.bar._on_seek(self.bar.progress, None, valor)
        _roda(350)
        self.b.seek.assert_not_called()
        self.assertEqual(self.bar.time_lbl.get_text(), "3:20")
        self._evento(Gdk.EventType.BUTTON_RELEASE)
        self.b.seek.assert_called_once_with(200.0)
        # soltar de novo sem mexer não repete o seek
        self._evento(Gdk.EventType.BUTTON_RELEASE)
        self.b.seek.assert_called_once()

    def test_teclado_agrupa_a_sequencia(self):
        self._com_barra()
        for valor in (10, 20, 30):
            self.bar._on_seek(self.bar.progress, None, valor)
        self.b.seek.assert_not_called()
        _roda(400)
        self.b.seek.assert_called_once_with(30)

    def test_trocar_de_faixa_no_arraste_descarta_o_seek(self):
        from gi.repository import Gdk

        self._com_barra()
        self._evento(Gdk.EventType.BUTTON_PRESS)
        self.bar._on_seek(self.bar.progress, None, 50)
        self.b.queue, self.b.index = [Track("b", "B")], 0
        self.bar._tick()
        self._evento(Gdk.EventType.BUTTON_RELEASE)
        self.b.seek.assert_not_called()


if __name__ == "__main__":
    unittest.main()
