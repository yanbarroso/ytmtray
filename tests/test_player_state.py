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

    # ---------- última música ----------

    def _toca(self, backend, track):
        """Simula o mpv tocando `track`, como o snapshot do daemon vê."""
        backend._mpv = mock.Mock(idle_active=False, pause=False,
                                 time_pos=30.0, duration=184.0)
        backend.queue, backend.index = [track], 0
        backend.update_snapshot()

    def _reinicia(self):
        novo = Backend()
        novo.restore_player_state(self.path)
        return novo

    def test_ultima_musica_volta_pausada(self):
        self.b.restore_player_state(self.path)
        faixa = Track("v1", "Farol", "Lia", "Mar", 184, "", "UC1", "MP1")
        self._toca(self.b, faixa)
        novo = self._reinicia()
        self.assertEqual((novo.queue, novo.index), ([faixa], 0))
        self.assertEqual((novo.playing, novo.paused), (False, True))
        # o MPRIS sobe depois e já encontra a faixa
        self.assertEqual(novo.snapshot["title"], "Farol")
        self.assertIsNone(novo._mpv)

    def test_play_toca_a_musica_restaurada(self):
        self._grava(self.path, {"track": {"video_id": "v1", "title": "Farol"}})
        novo = self._reinicia()
        novo._play_index = mock.Mock()
        novo.toggle()
        novo._play_index.assert_called_once_with(0)

    def test_limpar_a_fila_ou_mudar_modo_nao_apaga_a_ultima(self):
        self.b.restore_player_state(self.path)
        self._toca(self.b, Track("v1", "Farol"))
        self.b.clear_queue()
        self.b.update_snapshot()
        self.b.set_repeat("all")
        self.assertEqual(self._reinicia().current.video_id, "v1")

    def test_so_grava_quando_a_musica_muda(self):
        self.b.restore_player_state(self.path)
        with mock.patch("ytmtray.backend.write_json_atomic") as grava:
            faixa = Track("v1", "v1")
            self._toca(self.b, faixa)
            self.b.update_snapshot()
            self.assertEqual(grava.call_count, 1)
            faixa.title = "Farol"  # link aberto: o título chega depois
            self.b.update_snapshot()
            self.assertEqual(grava.call_count, 2)
            # carregando ou pausada: ainda não foi ouvida
            self.b._mpv.pause = True
            self.b.queue = [Track("v2", "Outra")]
            self.b.update_snapshot()
            self.assertEqual(grava.call_count, 2)

    def test_faixa_salva_invalida_cai_no_vazio(self):
        for track in (None, [], {}, {"video_id": "v"}, {"video_id": "", "title": "x"},
                      {"video_id": 1, "title": "x"},
                      {"video_id": "v", "title": "x", "duration": "3:04"}):
            with self.subTest(track=track):
                self._grava(self.path, {"repeat": "all", "track": track})
                novo = self._reinicia()
                self.assertIsNone(novo.current)
                self.assertFalse(novo.paused)
                self.assertEqual(novo.repeat, "all")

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
        self.assertEqual(self._textos(self.search.search_list)[0], "O que você quer ouvir?")
        self.search._query = "x"
        self.search._set_results(self.tracks)
        self.search._on_search_changed(self.search.search_entry)
        self.assertEqual(self._textos(self.search.search_list)[0], "O que você quer ouvir?")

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

    # ---------- buscar, menu, playlists e login ----------

    def _botoes(self, widget):
        out = [widget] if isinstance(widget, Gtk.Button) else []
        child = widget.get_first_child()
        while child is not None:
            out += self._botoes(child)
            child = child.get_next_sibling()
        return out

    def _clica(self, widget, texto):
        for btn in self._botoes(widget):
            if texto in self._textos(btn):
                btn.emit("clicked")
                return
        self.fail(f"sem botão {texto!r}: {self._textos(widget)}")

    def _com_playlists(self, auth=True):
        library = self.popup.tab("library")
        self.b.auth = auth
        self.b.playlists_cached = lambda: []
        self.b.refresh_playlists = lambda _done: None
        library.playlists = [("Estrada", "P1", "2"), ("Treino", "P2", "3")]
        return library

    def test_preparar_nao_usa_a_rede_e_mostrar_busca(self):
        from ytmtray.ui import Popup

        pedidos = []
        self.b.auth = True
        self.b.check_auth = lambda _done: None
        self.b.playlists_cached = lambda: []
        self.b.refresh_playlists = lambda _done: pedidos.append(1)
        with tempfile.TemporaryDirectory() as tmp:
            estado = os.path.join(tmp, "state.json")
            with open(estado, "w") as fh:
                json.dump({"last_tab": "library"}, fh)
            popup = Popup(None, self.b, state_file=estado)
            popup.prepare()
            self.assertEqual(popup.stack.get_visible_child_name(), "library")
            self.assertFalse(popup.get_visible())
            self.assertEqual(pedidos, [])
            with mock.patch.object(popup, "present"):
                popup.show_popup()
            self.assertEqual(pedidos, [1])
            GLib.source_remove(popup._focus_id)
            popup._focus_id = 0
            popup.destroy()

    def test_voltar_ao_compacto_descansa_em_vez_de_encerrar(self):
        p = self.popup
        p._on_rest, p._on_hide = mock.Mock(), mock.Mock()
        app = mock.Mock()
        with mock.patch.object(p, "get_visible", return_value=True), \
                mock.patch.object(p, "get_application", return_value=app):
            p._to_compact = True
            self.assertTrue(p._on_close_request())
        p._on_rest.assert_called_once_with()
        self.assertTrue(p._prepared)
        # o pedido de fechar pode chegar depois da perda de foco
        with mock.patch.object(p, "get_visible", return_value=False), \
                mock.patch.object(p, "get_application", return_value=app):
            self.assertTrue(p._on_close_request())
        app.quit.assert_not_called()
        p._on_hide.assert_not_called()
        # fechar de outro jeito continua encerrando
        p.hide_popup()
        p._on_hide.assert_called_once_with()

    def test_sem_resultado_repete_o_termo(self):
        self.search._query = "zzz"
        self.search._set_results([])
        textos = self._textos(self.search.search_list)
        self.assertEqual(textos[0], 'Nada encontrado para "zzz"')
        self.assertIn("filtro", textos[1])

    def test_adicionar_a_playlist_no_mesmo_menu(self):
        self._com_playlists()
        self.b.add_to_playlist = mock.Mock()
        pop = mock.Mock()
        corpo = self.search.track_menu_body(self.tracks[0], pop)
        self._clica(corpo, "Adicionar à playlist")
        self.assertEqual(corpo.get_visible_child_name(), "playlists")
        self._clica(corpo.get_visible_child(), "Treino")
        pid, vid, done = self.b.add_to_playlist.call_args.args
        self.assertEqual((pid, vid), ("P2", "v0"))
        done(True)
        self.assertEqual(self.popup._toast_text, "Adicionada à playlist")
        done(False)
        self.assertIn("Não consegui", self.popup._toast_text)

    def test_menu_sem_login_avisa_mesmo_com_lista_salva(self):
        self._com_playlists(auth=False)
        corpo = self.search.track_menu_body(self.tracks[0], mock.Mock())
        self._clica(corpo, "Adicionar à playlist (sem login)")
        self.assertIn("Sem login", self.popup._toast_text)

    def test_sem_login_e_sem_lista_mostra_tela_unica(self):
        library = self.popup.tab("library")
        self.b.playlists_cached = lambda: []
        library.show_auth((False, "sem /x/browser.json"))
        self.assertEqual(library.playlist_stack.get_visible_child_name(), "auth")
        self.assertFalse(library.auth_banner.get_visible())
        # o motivo técnico fica só na dica
        self.assertNotIn("browser.json", " ".join(self._textos(library.auth_page)))
        self.b.refresh_playlists = lambda _done: None
        library.show_auth((True, ""))
        self.assertEqual(library.playlist_stack.get_visible_child_name(), "list")

    def test_sem_login_com_lista_salva_mantem_a_lista(self):
        library = self.popup.tab("library")
        library._pl_hidden = False
        self.b.prefetch_playlist = lambda *_a, **_k: None
        self.b.playlists_cached = lambda: [{"id": "P1", "title": "Estrada", "count": 1}]
        library.show_auth((False, "expirou"))
        self.assertEqual(library.playlist_stack.get_visible_child_name(), "list")
        self.assertTrue(library.auth_banner.get_visible())
        self.assertEqual(self._textos(library.playlist_list), ["Estrada", "1 faixa"])

    def test_tocar_e_embaralhar_na_linha_da_playlist(self):
        library = self.popup.tab("library")
        library._on_play = mock.Mock()
        self.b.playlist_cached_tracks = lambda _pid: self.tracks
        library.play({"id": "P1"})
        library.shuffle({"id": "P1"})
        self.assertEqual(library._on_play.call_args_list,
                         [mock.call(self.tracks, False), mock.call(self.tracks, True)])

    def test_ordem_e_inversao_num_menu_so(self):
        detail = self.popup.tab("library").detail
        detail._tracks = [Track("b", "B"), Track("a", "A"), Track("c", "C")]
        detail.sort_checks["title"].set_active(True)
        self.assertEqual([t.title for t in detail.view], ["A", "B", "C"])
        detail.invert_check.set_active(True)
        self.assertEqual([t.title for t in detail.view], ["C", "B", "A"])
        self.assertEqual(detail.sort_btn.get_tooltip_text(), "Ordem: Título (invertida)")

    def test_capa_atrasada_nao_entra_na_linha_reciclada(self):
        from ytmtray.ui import widgets

        pedidos = []
        self.b.fetch_bytes = lambda _url, cb: pedidos.append(cb)
        a, b = (Track(v, v, thumbnail=f"http://x/{v}") for v in ("ca", "cb"))
        row = widgets.TrackRow(a, cover_size=40)
        row.set_cover_data = mock.Mock(return_value=False)
        widgets.fetch_song_cover(self.b, row)
        row.set_track(b)
        pedidos[0](b"capa de a")
        row.set_cover_data.assert_not_called()

    # ---------- acessibilidade ----------

    def test_todo_botao_so_com_icone_tem_dica(self):
        # sem rótulo, o GTK usa a dica como nome acessível
        self.b.queue, self.b.index = list(self.tracks), 0
        self.popup.tab("queue").refresh()
        library = self.popup.tab("library")
        library._pl_hidden = False
        self.b.prefetch_playlist = lambda *_a, **_k: None
        library._set_playlists([{"id": "P1", "title": "Estrada", "count": 1}])
        self.search._query = "x"
        self.search._set_results(self.tracks)
        botoes = self._botoes(self.popup)
        self.assertGreater(len(botoes), 15)
        for btn in botoes:
            if isinstance(btn.get_parent(), Gtk.MenuButton):
                btn = btn.get_parent()
            self.assertTrue(
                btn.get_tooltip_text() or any(self._textos(btn)), btn)

    def test_nome_da_linha_diz_a_faixa_e_se_esta_tocando(self):
        from ytmtray.ui import widgets

        row = widgets.TrackRow(Track("v", "Farol", "Lia", duration=184))
        self.assertEqual(row.a11y_text(), "Farol, Lia, 3:04")
        row.set_playing(True)
        self.assertEqual(row.a11y_text(), "Farol, Lia, 3:04, tocando agora")
        self.assertEqual(
            widgets.CollectionRow("Estrada", subtitle="84 faixas").a11y_text(),
            "Estrada, 84 faixas")

    def test_campos_listas_e_barra_tem_nome(self):
        library = self.popup.tab("library")
        for widget in (
            self.popup.player_bar.progress, self.search.search_entry,
            self.search.search_list, self.search.detail_list,
            self.popup.tab("queue").queue_list, library.pl_list_filter,
            library.playlist_list, library.detail.track_filter,
            library.detail.list_view,
        ):
            self.assertTrue(Gtk.test_accessible_has_property(
                widget, Gtk.AccessibleProperty.LABEL), widget)

    def test_aviso_e_lido_pelo_leitor_de_tela(self):
        self.popup.announce = mock.Mock()
        self.popup.show_error("Não consegui tocar esta faixa")
        self.popup.announce.assert_called_once_with(
            "Não consegui tocar esta faixa", Gtk.AccessibleAnnouncementPriority.HIGH)

    def test_linha_fora_da_tela_nao_baixa_capa(self):
        detail = self.popup.tab("library").detail
        self.b.fetch_bytes = mock.Mock()
        row = mock.Mock(_track=self.tracks[0], cover_track=None)
        row.get_mapped.return_value = False
        cell = mock.Mock()
        cell.get_first_child.return_value = row
        cell.get_next_sibling.return_value = None
        detail.list_view = mock.Mock()
        detail.list_view.get_first_child.return_value = cell
        detail._load_covers()
        self.b.fetch_bytes.assert_not_called()
        self.assertIsNone(row.cover_track)

    def test_acao_do_hover_usa_a_faixa_que_a_linha_mostra(self):
        from ytmtray.ui import widgets

        acao = mock.Mock()
        row = widgets.TrackRow(
            self.tracks[0], hover_action=("list-add-symbolic", "Adicionar à fila", acao))
        row.set_track(self.tracks[1])
        self._botoes(row)[0].emit("clicked")
        acao.assert_called_once_with(self.tracks[1])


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

    def test_menu_da_faixa_atual_segue_a_faixa(self):
        from ytmtray.ui.player import PlayerBar

        feitos = []
        bar = PlayerBar(
            self.b, on_open_tab=lambda *_: None,
            on_track_menu=lambda t, _pop: feitos.append(t.video_id) or Gtk.Box())
        bar._tick()
        self.assertFalse(bar.more_btn.get_sensitive())
        for vid in ("a", "b"):
            self.b.queue, self.b.index = [Track(vid, vid)], 0
            bar._tick()
            self.assertTrue(bar.more_btn.get_sensitive())
            bar._build_track_menu(bar.more_btn.get_popover())
        self.assertEqual(feitos, ["a", "b"])

    def test_setinha_do_compacto_funciona_sem_faixa(self):
        from ytmtray.ui.player import PlayerBar

        volta = mock.Mock()
        bar = PlayerBar(self.b, on_open_tab=lambda *_: None, on_compact=volta)
        # escondida até a extensão responder
        self.assertFalse(bar.compact_btn.get_visible())
        bar._tick()
        self.assertTrue(bar.compact_btn.get_sensitive())
        bar.compact_btn.emit("clicked")
        volta.assert_called_once_with()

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
