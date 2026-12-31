"""Janela do popup: CSS, abas, Revealer, atalhos e state.json."""

from __future__ import annotations

import json
import os
import sys

import gi

gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from ..backend import CONFIG_DIR, Backend  # noqa: E402
from ..storage import write_json_atomic  # noqa: E402
from .common import (  # noqa: E402
    CSS,
    POPUP_H,
    POPUP_W,
    STATE_FILE,
    TABS,
    _friendly_error,
)
from .player import PlayerBar  # noqa: E402
from .playlists import PlaylistsTab  # noqa: E402
from .queue import QueueTab  # noqa: E402
from .search import SearchTab  # noqa: E402

# player compacto: a extensão do painel publica este serviço
PANEL_NAME = "dev.yan.ytmtray.Panel"
PANEL_PATH = "/dev/yan/ytmtray/Panel"

# schema/settings do Blur my Shell (raiz e componente "applications")
BMS_SCHEMA = "org.gnome.shell.extensions.blur-my-shell.applications"
BMS_ROOT_SCHEMA = "org.gnome.shell.extensions.blur-my-shell"
BMS_SCHEMA_DIRS = (
    os.path.expanduser(
        "~/.local/share/gnome-shell/extensions/blur-my-shell@aunetx/schemas"
    ),
    "/usr/share/gnome-shell/extensions/blur-my-shell@aunetx/schemas",
)


def _blur_shell_settings(schema_name: str = BMS_SCHEMA):
    """Settings do Blur my Shell, ou None se não instalado."""
    source = Gio.SettingsSchemaSource.get_default()
    for path in BMS_SCHEMA_DIRS:
        if not os.path.isdir(path):
            continue
        source = Gio.SettingsSchemaSource.new_from_directory(path, source, False)
        if source.lookup(schema_name, False):
            break
    schema = source.lookup(schema_name, False) if source else None
    return Gio.Settings.new_full(schema, None, None) if schema else None


def _power_saver_active() -> bool:
    """Modo economia de energia do sistema (mesma fonte que o Blur my Shell usa)."""
    try:
        return bool(Gio.PowerProfileMonitor.dup_default().get_power_saver_enabled())
    except Exception:
        return False


class Popup(Gtk.Window):
    def __init__(self, app, backend: Backend, *, state_file=None):
        if not Adw.is_initialized():
            Adw.init()  # Adw.Application já faz isso; testes não usam uma
        super().__init__(application=app)
        self.backend = backend
        self._state_file = state_file or STATE_FILE
        self._layer = None
        self._blur_on = None
        self._shown_tab = None
        self._applied_h = 0
        self._expanded = False
        self._last_tab = "search"
        self._tabs = {}
        self._restored = False
        self._auth_checked = False
        self._on_hide = None
        self._on_rest = None
        self._to_compact = False
        self._was_active = False
        self._shown_mono = 0
        self._focus_id = 0
        self._toast_text = ""
        self._prepared = False
        self._load_state()
        # app abre sempre expandido (abas); o compacto vive na extensão
        self._expanded = True

        self._setup_layer()
        self.set_decorated(False)
        self.set_title("YouTube Music")
        self.set_default_size(POPUP_W, 240)
        self.set_resizable(False)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("popup-card")
        # margens zeradas: _apply_blur_shell ancora a janela e zera de novo nos
        # dois estados (com e sem blur); qualquer inset vira vão entre card e tray
        self.set_child(card)

        # Gtk.Box não aplica padding de CSS: o inset interno vem de margens
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(body, f"set_margin_{side}")(10)
        # avisos por cima do conteúdo, sem disputar espaço com o player
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(body)
        self._toast = None
        card.append(self.toasts)

        body.append(self._build_player_bar())

        # abas só aparecem expandido (conteúdo é construído na primeira abertura)
        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.revealer.set_transition_duration(200)
        self.revealer.set_vexpand(True)
        tabs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tabs.set_vexpand(True)
        self.tabs_box = tabs

        switcher = Gtk.StackSwitcher()
        switcher.add_css_class("popup-tabs")
        switcher.set_margin_top(2)
        switcher.set_margin_bottom(2)
        self.tab_switcher = switcher
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        switcher.set_stack(self.stack)
        # três colunas iguais na largura toda
        switcher.get_layout_manager().set_homogeneous(True)
        tabs.append(switcher)
        tabs.append(self.stack)

        self.revealer.set_child(tabs)
        body.append(self.revealer)

        self._load_css()
        self._apply_blur_shell()
        self._watch_blur_shell()
        # o scale factor só é conhecido depois do mapeamento: reaplica para o
        # raio do blur casar com o card em telas fracionárias
        self.connect("map", lambda *_: self._apply_blur_shell())
        self._setup_keys()
        self._watch_panel()

        backend.connect("queue-changed", lambda *_: self._on_queue_changed())
        backend.connect("error", lambda _b, msg: self.show_error(msg))

        # o timer do player segue a visibilidade: parado com o popup fechado
        self.connect("notify::visible",
                     lambda *_: self.player_bar.set_ticking(self.get_visible()))
        # clique fora (perda de foco apos ter sido ativo) fecha como um popup
        self.connect("notify::is-active", self._on_active_changed)
        self.connect("close-request", self._on_close_request)

    def _ensure_tabs(self):
        """Constrói as abas só na primeira abertura (startup escondido é leve)."""
        if self._tabs:
            return
        for key, title, widget in (
            ("search", "Buscar", SearchTab(
                self.backend,
                on_play=lambda tracks, shuffle=False: self._play_loaded(tracks, shuffle),
                on_error=self.show_error,
                on_message=self.show_message,
                on_open_tab=self._open_tab,
                library=lambda: self._tabs["library"],
            )),
            ("queue", "Fila", QueueTab(
                self.backend,
                row_factory=lambda track, playing=False, **kw:
                    self._tabs["search"].song_widget(track, playing, **kw),
            )),
            ("library", "Playlists", PlaylistsTab(
                self.backend,
                on_play=lambda tracks, shuffle=False: self._play_loaded(tracks, shuffle),
                menu_builder=lambda track, pop:
                    self._tabs["search"].track_menu_body(track, pop),
            )),
        ):
            self.stack.add_titled(widget, key, title)
            self._tabs[key] = widget
        self.stack.connect("notify::visible-child", lambda *_: self._on_tab_changed())

    def _on_close_request(self, *_args):
        """X do overview / Quit do dock encerram o app; Esc e toggle só escondem."""
        if not self.get_visible():
            return True  # pedido atrasado do compacto: já está descansando
        if self._to_compact:
            self.hide_popup()
            return True
        app = self.get_application()
        if app is not None:
            app.quit()
            return True
        return False

    def tab(self, name):
        """Devolve a aba (search, queue ou library), construindo sob demanda."""
        self._ensure_tabs()
        return self._tabs[name]

    def _play_loaded(self, tracks, shuffle=False):
        if not tracks:
            self.show_message("Nada para tocar")
            return
        queue_tab = self.tab("queue")
        queue_tab.show_loading()
        if not self._expanded:
            self.set_expanded(True, tab="queue")
        else:
            self.stack.set_visible_child_name("queue")
        self.backend.play_tracks(tracks, shuffle)
        self._open_tab("queue")

    # ---------- construção ----------

    def _build_player_bar(self):
        self.player_bar = PlayerBar(
            self.backend,
            on_open_tab=self._open_tab,
            on_track_menu=lambda track, pop:
                self.tab("search").track_menu_body(track, pop),
            on_error=self.show_error,
            on_compact=self._show_compact,
        )
        return self.player_bar

    # ---------- player compacto ----------

    def _watch_panel(self):
        """A setinha só aparece se houver compacto para onde voltar."""
        def available(on):
            self.player_bar.compact_btn.set_visible(on)

        Gio.bus_watch_name(
            Gio.BusType.SESSION, PANEL_NAME, Gio.BusNameWatcherFlags.NONE,
            lambda *_: available(True), lambda *_: available(False))

    def _show_compact(self):
        """Pede o compacto à extensão; ao abrir, ele mesmo fecha este popup."""
        def done(conn, res):
            try:
                conn.call_finish(res)
                if self.get_visible():
                    self.hide_popup()
            except GLib.Error as exc:
                self._to_compact = False
                print(f"ytmtray: compacto: {exc.message}", file=sys.stderr)
                self.show_error("Não consegui abrir o player compacto")

        # o compacto fecha esta janela por foco ou por pedido: nos dois casos ela
        # só descansa, para expandir de novo sem esperar outro processo
        self._to_compact = self._on_rest is not None
        Gio.bus_get_sync(Gio.BusType.SESSION).call(
            PANEL_NAME, PANEL_PATH, PANEL_NAME, "ShowCompact", None, None,
            Gio.DBusCallFlags.NO_AUTO_START, 2000, None, done)

    # ---------- avisos ----------

    def show_message(self, text):
        """Confirmação ou informação curta."""
        self._show_toast(text)

    def show_error(self, msg):
        """Falha: ícone de alerta e mais tempo na tela."""
        self._show_toast(_friendly_error(msg)[:100], error=True)

    def _show_toast(self, text, error=False):
        # um aviso por vez: o novo substitui o anterior em vez de entrar na fila
        if self._toast is not None:
            self._toast.dismiss()
        toast = Adw.Toast(title="", timeout=5 if error else 3)
        box = Gtk.Box(spacing=8)
        if error:
            box.append(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        label = Gtk.Label(label=text)
        label.set_wrap(True)
        # sem isto o Adw espreme o texto e quebra no meio das palavras
        label.set_natural_wrap_mode(Gtk.NaturalWrapMode.NONE)
        label.set_width_chars(min(len(text), 26))
        label.set_xalign(0)
        box.append(label)
        toast.set_custom_title(box)
        toast.connect("dismissed", self._toast_dismissed)
        self._toast = toast
        self._toast_text = text
        self.toasts.add_toast(toast)
        # o aviso não recebe foco: sem isto o leitor de tela não o lê
        self.announce(text, (
            Gtk.AccessibleAnnouncementPriority.HIGH if error
            else Gtk.AccessibleAnnouncementPriority.MEDIUM))

    def _toast_dismissed(self, toast):
        if self._toast is toast:
            self._toast = None

    def _style_tabs(self, name):
        order = ["search", "queue", "library"]
        buttons = []
        child = self.tab_switcher.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Button):
                buttons.append(child)
            child = child.get_next_sibling()
        for btn in buttons:
            btn.remove_css_class("tab-active")
        if name in order and order.index(name) < len(buttons):
            buttons[order.index(name)].add_css_class("tab-active")

    # ---------- recolhido / expandido ----------

    def _load_state(self):
        try:
            with open(self._state_file) as fh:
                data = json.load(fh)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        if data.get("last_tab") in TABS:
            self._last_tab = data["last_tab"]
        # repetir/aleatório são do daemon: restaurá-los aqui apagava o que o
        # usuário tinha escolhido no menu compacto

    def _save_state(self):
        try:
            write_json_atomic(self._state_file, {
                "expanded": self._expanded,
                "last_tab": self._last_tab,
            })
        except Exception as exc:
            print(f"ytmtray: state: {type(exc).__name__}: {exc}", file=sys.stderr)

    def _monitor_height(self):
        display = self.get_display()
        surface = self.get_surface()
        mon = display.get_monitor_at_surface(surface) if surface else None
        if mon is None:
            mon = display.get_monitors().get_item(0)
        return mon.get_geometry().height if mon else 720

    def _expanded_height(self):
        """Altura fixa quando expandido: limitada a 70% do monitor, sem pular entre abas."""
        limit = int(self._monitor_height() * 0.7)
        return max(320, min(POPUP_H, limit))

    def _set_max_height(self):
        """Reserva altura fixa para a área das abas, mantendo o topo imóvel."""
        expanded_h = self._expanded_height()
        tabs_h = max(220, expanded_h - self._card_chrome() - 6)
        self.tabs_box.set_size_request(-1, tabs_h)

    def _on_queue_changed(self):
        if self._tabs:
            self._tabs["search"].refresh_playing()
            self._tabs["library"].detail.refresh_playing()
        # fila oculta não reconstrói linhas: refresh acontece ao mostrar a aba
        if self._tabs and self.stack.get_visible_child_name() == "queue":
            self._tabs["queue"].refresh()

    def _on_tab_changed(self):
        name = self.stack.get_visible_child_name()
        # preparado e escondido: busca de playlists e fila ficam para o show
        if name not in TABS or self._prepared:
            return
        if self._shown_tab == "library" and name != "library":
            self.tab("library").on_hidden()
        self._shown_tab = name
        self._last_tab = name
        if name == "queue":
            # idle: não atrasa o present() de quem abre já na aba Fila
            GLib.idle_add(lambda: (
                self._tabs["queue"].refresh(),
                self._tabs["queue"].scroll_to_current(),
                False)[-1])
        if name == "library":
            self.tab("library").on_shown()
        self._style_tabs(name)
        self._save_state()

    def set_expanded(self, on, tab=None, focus=False, animate=True):
        if on:
            self._ensure_tabs()
        if tab in TABS:
            self._last_tab = tab
        self._expanded = bool(on)
        if self._tabs and self.stack.get_visible_child_name() != self._last_tab:
            self.stack.set_visible_child_name(self._last_tab)
        self._style_tabs(self._last_tab)
        if on:
            self._set_max_height()
        if not animate:
            self.revealer.set_transition_duration(0)
        self.revealer.set_reveal_child(on)
        if not animate:
            self.revealer.set_transition_duration(200)
        self._save_state()
        if on or not animate:
            # expandindo (ou restaurando sem animação): define o tamanho na hora
            self._resize()
        else:
            # recolhendo com animação: espera o slide-up de 200 ms terminar
            GLib.timeout_add(220, self._resize)
        if on and focus:
            GLib.timeout_add(220, self._focus_search)

    def _focus_search(self):
        self.tab("search").focus_entry()
        return False

    def _open_tab(self, name):
        if self._expanded:
            self.stack.set_visible_child_name(name)
        else:
            self.set_expanded(True, tab=name)

    def _collapsed_height(self):
        if getattr(self, "_collapsed_h", None):
            return self._collapsed_h
        card = self.get_child()
        measure = card.measure(Gtk.Orientation.VERTICAL, POPUP_W)
        # measure() não inclui as margens do próprio card
        margens = card.get_margin_top() + card.get_margin_bottom()
        self._collapsed_h = max(180, measure.natural + margens + 2)
        return self._collapsed_h

    def _resize(self):
        if self._expanded:
            self._set_max_height()
            height = self._expanded_height()
        else:
            height = self._collapsed_height()
        if height != self._applied_h:
            self._applied_h = height
            self.set_default_size(POPUP_W, height)
        return False

    def _restore_state(self):
        if self._restored:
            return
        self._collapsed_height()
        self._restored = True
        if self._expanded:
            self.set_expanded(True, animate=False)
        else:
            self._resize()

    # ---------- busca ----------

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        user_css = os.path.join(CONFIG_DIR, "style.css")
        if os.path.exists(user_css):
            try:
                user = Gtk.CssProvider()
                user.load_from_path(user_css)
                Gtk.StyleContext.add_provider_for_display(
                    Gdk.Display.get_default(), user, Gtk.STYLE_PROVIDER_PRIORITY_USER
                )
            except Exception:
                pass

    # ---------- blur do shell ----------

    def _blur_available(self) -> bool:
        """O Blur my Shell está desenhando blur atrás das janelas agora?

        No modo economia de energia ele pausa todo o blur, mesmo com o
        componente ligado; aí o popup precisa voltar a ser opaco.
        """
        settings = _blur_shell_settings()
        if settings is None or self.get_application() is None:
            return False
        try:
            if not settings.get_boolean("blur"):
                return False
            root = _blur_shell_settings(BMS_ROOT_SCHEMA)
            if (
                root is not None
                and root.get_boolean("power-saver")
                and _power_saver_active()
            ):
                return False
        except Exception:
            return False
        return True

    def _watch_blur_shell(self):
        """Reavalia o fallback quando o modo economia ou o Blur my Shell mudam."""
        self._blur_watch = []
        for name in (BMS_SCHEMA, BMS_ROOT_SCHEMA):
            settings = _blur_shell_settings(name)
            if settings is not None:
                settings.connect("changed", lambda *_: self._apply_blur_shell())
                self._blur_watch.append(settings)
        try:
            self._power_monitor = Gio.PowerProfileMonitor.dup_default()
            self._power_monitor.connect(
                "notify::power-saver-enabled", lambda *_: self._apply_blur_shell()
            )
        except Exception:
            self._power_monitor = None

    def _apply_blur_shell(self):
        """Fica translúcido quando o Blur my Shell desenha blur atrás da janela.

        O blur é do compositor: o card só precisa deixar transparecer. Sem a
        extensão (ou com o blur desligado, inclusive no modo economia de
        energia) fica opaco como antes.
        """
        card = self.get_child()
        if card is None:
            return
        # janela transparente nos dois estados: é o card que desenha o fundo,
        # então os cantos ficam arredondados mesmo sem blur
        self.add_css_class("popup-window-transparent")
        if not self._blur_available():
            if self._blur_on is False:
                return
            self._blur_on = False
            card.remove_css_class("popup-card-blur")
            card.remove_css_class("popup-card-blur-light")
            card.add_css_class("popup-card-opaque")
            # margem 0 nos dois estados: a extensão ancora a janela no painel e
            # qualquer inset vira um vão entre o card e a tray
            for side in ("top", "bottom", "start", "end"):
                getattr(card, f"set_margin_{side}")(0)
            if self._restored:
                self._resize()
            self._repaint_surface()
            return

        settings = _blur_shell_settings()
        self._blur_on = True
        card.remove_css_class("popup-card-opaque")
        card.remove_css_class("popup-card-blur-light")
        try:
            # só garantimos nossa entrada na whitelist; dynamic-opacity,
            # static-blur e corner-radius são preferências globais do usuário
            # (ver README: o blur do ytmtray exige elas configuradas)
            if settings is not None and not settings.get_boolean("enable-all"):
                # wm_class no Wayland; "ytmtray" cobre o caso de rodar sem app-id
                nomes = list(settings.get_strv("whitelist"))
                faltando = [n for n in ("dev.yan.ytmtray", "ytmtray") if n not in nomes]
                if faltando:
                    settings.set_strv("whitelist", nomes + faltando)
        except Exception as exc:
            print(f"ytmtray: whitelist BMS: {type(exc).__name__}: {exc}", file=sys.stderr)
        # sem margem: o blur cobre o retângulo da janela e arredonda os cantos
        for side in ("top", "bottom", "start", "end"):
            getattr(card, f"set_margin_{side}")(0)
        card.add_css_class("popup-card-blur")
        try:
            gtk_settings = Gtk.Settings.get_default()
            escuro = gtk_settings is None or (
                gtk_settings.get_property("gtk-application-prefer-dark-theme")
                or "dark" in (gtk_settings.get_property("gtk-theme-name") or "")
            )
        except Exception:
            escuro = True
        if not escuro:
            card.add_css_class("popup-card-blur-light")
        self._repaint_surface()

    def _repaint_surface(self):
        """Repinta a janela depois de trocar a classe do card.

        O GTK mantém os pixels antigos quando só a classe CSS muda; sem isso o
        blur do shell voltava apenas no próximo mapeamento (fechar e abrir).
        """
        self.queue_draw()
        surface = self.get_surface()
        if surface is not None:
            surface.queue_render()

    def _card_chrome(self):
        """Altura fora do conteúdo: margens do card + body + player + spacing."""
        card = self.get_child()
        margens = card.get_margin_top() + card.get_margin_bottom()
        player = self.player_bar.measure(Gtk.Orientation.VERTICAL, POPUP_W - 20)
        return margens + 20 + player.natural + 10

    # ---------- janela ----------

    def _setup_layer(self):
        """Ancora no painel só onde o compositor suporta (wlr-layer-shell).

        GNOME/Mutter NÃO implementa layer-shell, então lá o popup flutua como
        janela normal. Ancorar no painel do GNOME exige extensão (fase 2).
        """
        if not os.environ.get("WAYLAND_DISPLAY") or os.environ.get("GDK_BACKEND") == "x11":
            return
        try:
            import gi

            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as Layer

            if not Layer.is_supported():
                return
            Layer.init_for_window(self)
            Layer.set_layer(self, Layer.Layer.TOP)
            for edge in (Layer.Edge.TOP, Layer.Edge.RIGHT):
                Layer.set_anchor(self, edge, True)
            Layer.set_margin(self, Layer.Edge.TOP, 6)
            Layer.set_margin(self, Layer.Edge.RIGHT, 6)
            Layer.set_keyboard_mode(self, Layer.KeyboardMode.ON_DEMAND)
            self._layer = Layer
        except Exception:
            self._layer = None

    def _setup_keys(self):
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    def _on_key(self, _c, keyval, _code, state):
        from gi.repository import Gdk as _Gdk

        if keyval == _Gdk.KEY_Escape:
            self.hide_popup()
            return True
        if (state & _Gdk.ModifierType.CONTROL_MASK) and keyval in (
            _Gdk.KEY_f, _Gdk.KEY_F
        ):
            self.set_expanded(True, tab="search", focus=True)
            return True
        return False

    def prepare(self):
        """Adianta tudo que o clique esperaria, sem mostrar nem usar a rede."""
        self._prepared = True
        self._ensure_tabs()
        self._restore_state()
        self.realize()

    def show_popup(self):
        self._shown_mono = GLib.get_monotonic_time()
        if self._focus_id:
            GLib.source_remove(self._focus_id)
        self._focus_id = GLib.timeout_add(200, self._focus_poll)
        self._ensure_tabs()
        if not self._auth_checked:
            self._auth_checked = True
            # valida o login antes de pedir playlists (falha cedo e explica)
            self.backend.check_auth(self.tab("library").show_auth)
        # aplica estado/tamanho final ANTES do primeiro present() para não
        # redimensionar depois do map (o que fazia o Mutter recentralizar)
        self._restore_state()
        if self._prepared:
            self._prepared = False
            self._on_tab_changed()
        self.present()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.ON_DEMAND)
        if self._expanded and self._last_tab == "search":
            self._focus_search()

    def _is_focused(self):
        try:
            return bool(self.get_property("is-active"))
        except Exception:
            return False

    def _keeps_open(self):
        """Popover aberto ou arraste na fila tiram o foco: não é clique fora."""
        if self._tabs and self._tabs["queue"].dragging:
            return True
        stack = [self]
        while stack:
            w = stack.pop()
            if isinstance(w, Gtk.Popover) and w.get_visible():
                return True
            child = w.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        return False

    def _on_active_changed(self, *_):
        if self._is_focused():
            self._was_active = True
            return
        if not self.get_visible() or not self._was_active:
            return
        # graça pós-abertura: o compositor pode ativar/desativar no present
        if GLib.get_monotonic_time() - self._shown_mono < 300_000:
            return
        if self._keeps_open():
            return
        self.hide_popup()

    def _focus_poll(self):
        """Poll de foco: cobre superfícies em que notify::is-active não dispara."""
        if not self.get_visible():
            return False
        if self._is_focused():
            self._was_active = True
            return True
        if self._was_active and GLib.get_monotonic_time() - self._shown_mono >= 300_000:
            if self._keeps_open():
                return True
            self.hide_popup()
            return False
        return True

    def hide_popup(self):
        if self._focus_id:
            GLib.source_remove(self._focus_id)
            self._focus_id = 0
        self.hide()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.NONE)
        if self._to_compact:
            self._to_compact = False
            self._was_active = False
            if self._shown_tab == "library":
                self.tab("library").on_hidden()
            self._prepared = True
            self._on_rest()
        elif self._on_hide is not None:
            self._on_hide()

    def toggle(self):
        if self.get_visible():
            self.hide_popup()
        else:
            self.show_popup()
