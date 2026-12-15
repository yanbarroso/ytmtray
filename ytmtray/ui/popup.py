"""Janela do popup: CSS, abas, Revealer, atalhos e state.json."""

from __future__ import annotations

import json
import os

from gi.repository import Gdk, Gio, GLib, Gtk

from ..backend import CONFIG_DIR, Backend
from ..storage import write_json_atomic
from .common import CSS, POPUP_H, POPUP_RADIUS, POPUP_W, STATE_FILE, TABS
from .player import PlayerMixin
from .playlists import PlaylistsMixin
from .queue import QueueMixin
from .search import SearchMixin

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
        break
    schema = source.lookup(schema_name, False) if source else None
    return Gio.Settings.new_full(schema, None, None) if schema else None


def _power_saver_active() -> bool:
    """Modo economia de energia do sistema (mesma fonte que o Blur my Shell usa)."""
    try:
        return bool(Gio.PowerProfileMonitor.dup_default().get_power_saver_enabled())
    except Exception:
        return False


class Popup(Gtk.Window, PlayerMixin, SearchMixin, QueueMixin, PlaylistsMixin):
    def __init__(self, app, backend: Backend):
        super().__init__(application=app)
        self.backend = backend
        self._seeking = False
        self._cover_for = None
        self._progress_vid = None
        self._seeking = False
        self._tick_id = 0
        self._layer = None
        self._blur_on = None
        self._search_timer = 0
        self._results = None
        self._shown = 18
        self._sync = False
        self._filter = "songs"
        self._query = ""
        self._playlists = []
        self._playlists_loading = False
        self._error_msg = ""
        self._error_ts = 0.0
        self._compact = None
        self._applied_h = 0
        self._expanded = False
        self._last_tab = "search"
        self._built = set()
        self._auth = None
        self._restored = False
        self._load_state()

        self._setup_layer()
        self.set_decorated(False)
        self.set_title("YouTube Music")
        self.set_default_size(POPUP_W, 240)
        self.set_resizable(False)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("popup-card")
        for side, value in (("top", 12), ("bottom", 12), ("start", 12), ("end", 12)):
            getattr(card, f"set_margin_{side}")(value)
        self.set_child(card)

        # Gtk.Box não aplica padding de CSS: o inset interno vem de margens
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(body, f"set_margin_{side}")(10)
        card.append(body)

        body.append(self._build_now_playing())
        self.shuffle_btn.set_active(self.backend.shuffle)
        self._apply_repeat()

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
        switcher.set_halign(Gtk.Align.CENTER)
        tabs.append(switcher)
        tabs.append(self.stack)

        self._pages = {}
        for key, title in (("search", "Buscar"), ("queue", "Fila"), ("library", "Playlists")):
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.stack.add_titled(page, key, title)
            self._pages[key] = page
        self.stack.connect("notify::visible-child", lambda *_: self._on_tab_changed())
        self.revealer.set_child(tabs)
        body.append(self.revealer)

        self._load_css()
        self._apply_blur_shell()
        self._watch_blur_shell()
        # o scale factor só é conhecido depois do mapeamento: reaplica para o
        # raio do blur casar com o card em telas fracionárias
        self.connect("map", lambda *_: self._apply_blur_shell())
        self._setup_keys()

        backend.connect("queue-changed", lambda *_: self._refresh_queue())
        backend.connect("error", lambda _b, msg: self._show_error(msg))
        self._refresh_queue()
        # valida o login antes de pedir playlists (falha cedo e explica)
        backend.check_auth(self._show_auth)
        # aplica estado/tamanho final ANTES do primeiro present() para não
        # redimensionar depois do map (o que fazia o Mutter recentralizar)
        self._restore_state()

        # o timer do player segue a visibilidade: parado com o popup fechado
        self.connect("notify::visible", lambda *_: self._sync_tick())

    # ---------- construção ----------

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
            with open(STATE_FILE) as fh:
                data = json.load(fh)
        except Exception:
            return
        if data.get("last_tab") in TABS:
            self._last_tab = data["last_tab"]
        self._expanded = bool(data.get("expanded"))
        self.backend.set_repeat(data.get("repeat", "off"))
        self.backend.set_shuffle(bool(data.get("shuffle")))

    def _save_state(self):
        try:
            write_json_atomic(STATE_FILE, {
                "expanded": self._expanded,
                "last_tab": self._last_tab,
                "repeat": self.backend.repeat,
                "shuffle": self.backend.shuffle,
            })
        except Exception:
            pass

    def _monitor_height(self):
        display = self.get_display()
        surface = self.get_surface()
        mon = display.get_monitor_at_surface(surface) if surface else None
        if mon is None:
            mon = display.get_monitors().get_item(0)
        return mon.get_geometry().height if mon else 720

    def _surface_scale(self) -> float:
        """Scale fracionário do monitor (ex.: 1.25); o do widget é inteiro (2)."""
        try:
            display = self.get_display()
            surface = self.get_surface()
            mon = display.get_monitor_at_surface(surface) if surface else None
            if mon is None:
                mon = display.get_monitors().get_item(0)
            if mon is not None:
                return float(mon.get_scale())
        except Exception:
            pass
        return float(max(1, self.get_scale_factor()))

    def _expanded_height(self):
        """Altura fixa quando expandido: limitada a 70% do monitor, sem pular entre abas."""
        limit = int(self._monitor_height() * 0.7)
        return max(320, min(POPUP_H, limit))

    def _set_max_height(self):
        """Reserva altura fixa para a área das abas, mantendo o topo imóvel."""
        expanded_h = self._expanded_height()
        tabs_h = max(220, expanded_h - self._card_chrome() - 6)
        self.tabs_box.set_size_request(-1, tabs_h)

    def _ensure_page(self, key):
        if key in self._built:
            return
        builder = {
            "search": self._build_search,
            "queue": self._build_queue,
            "library": self._build_playlists,
        }[key]
        self._pages[key].append(builder())
        self._built.add(key)
        if key == "queue":
            self._refresh_queue()
        elif key == "library":
            self._apply_auth()

    def _on_tab_changed(self):
        name = self.stack.get_visible_child_name()
        if name not in TABS:
            return
        self._last_tab = name
        self._ensure_page(name)
        self._style_tabs(name)
        self._save_state()

    def set_expanded(self, on, tab=None, focus=False, animate=True):
        if tab in TABS:
            self._last_tab = tab
        self._expanded = bool(on)
        # mini antes de medir: o topo encolhe junto com a expansão
        self._set_mini(on)
        self._ensure_page(self._last_tab)
        if self.stack.get_visible_child_name() != self._last_tab:
            self.stack.set_visible_child_name(self._last_tab)
        self._style_tabs(self._last_tab)
        if on:
            self._set_max_height()
        if not animate:
            self.revealer.set_transition_duration(0)
        self.revealer.set_reveal_child(on)
        if not animate:
            self.revealer.set_transition_duration(200)
        self.expand_btn.set_icon_name("pan-up-symbolic" if on else "pan-down-symbolic")
        self.expand_btn.set_tooltip_text("Recolher" if on else "Expandir")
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
        if not hasattr(self, "search_entry"):
            return False
        self.search_entry.grab_focus()
        n = len(self.search_entry.get_text())
        self.search_entry.select_region(n, n)
        return False

    def toggle_expanded(self):
        self.set_expanded(not self._expanded)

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

    def _listbox(self):
        lb = Gtk.ListBox()
        lb.add_css_class("boxed-list")
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        return lb

    @staticmethod
    def _scrolled(child):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_vexpand(True)
        sw.set_child(child)
        return sw

    # ---------- busca ----------

    def _loading(self, listbox):
        self._clear(listbox)
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        spinner = Gtk.Spinner()
        spinner.start()
        for side, value in (("top", 18), ("bottom", 18)):
            getattr(spinner, f"set_margin_{side}")(value)
        row.set_child(spinner)
        listbox.append(row)

    def _clear(self, listbox):
        while (child := listbox.get_first_child()) is not None:
            listbox.remove(child)

    def _empty(self, listbox, text):
        row = Gtk.ListBoxRow()
        lab = Gtk.Label(label=text)
        lab.add_css_class("dim")
        lab.set_wrap(True)
        lab.set_justify(Gtk.Justification.CENTER)
        for side, value in (("top", 14), ("bottom", 14)):
            getattr(lab, f"set_margin_{side}")(value)
        row.set_child(lab)
        listbox.append(row)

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
        try:
            # o popup sempre tem foco: com dynamic-opacity o BMS apaga o blur da
            # janela em foco, então ele precisa estar desligado para o blur aparecer
            if settings.get_boolean("dynamic-opacity"):
                settings.set_boolean("dynamic-opacity", False)
            # static-blur depende do ator de fundo do desktop e aqui não renderiza
            if settings.get_boolean("static-blur"):
                settings.set_boolean("static-blur", False)
            if not settings.get_boolean("enable-all"):
                # wm_class no Wayland; "ytmtray" cobre o caso de rodar sem app-id
                nomes = list(settings.get_strv("whitelist"))
                faltando = [n for n in ("dev.yan.ytmtray", "ytmtray") if n not in nomes]
                if faltando:
                    settings.set_strv("whitelist", nomes + faltando)
            # raio vem de POPUP_RADIUS (mesma fonte do CSS); BMS usa pixels
            # físicos, converte com o scale fracionário do monitor
            raio = round(POPUP_RADIUS * max(1.0, self._surface_scale()))
            if settings.get_int("corner-radius") != raio:
                settings.set_int("corner-radius", raio)
        except Exception:
            return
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
        """Altura fora do conteúdo: margens do card + body + mini player + spacing."""
        card = self.get_child()
        margens = card.get_margin_top() + card.get_margin_bottom()
        return margens + 20 + 40 + 10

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
            if self._expanded:
                self.set_expanded(False)
            else:
                self.hide_popup()
            return True
        if (state & _Gdk.ModifierType.CONTROL_MASK) and keyval in (
            _Gdk.KEY_f, _Gdk.KEY_F
        ):
            self.set_expanded(True, tab="search", focus=True)
            return True
        return False

    def show_popup(self):
        self._restore_state()
        self.present()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.ON_DEMAND)
        if self._expanded and self._last_tab == "search":
            self._focus_search()

    def hide_popup(self):
        self.hide()
        if self._layer:
            self._layer.set_keyboard_mode(self, self._layer.KeyboardMode.NONE)

    def toggle(self):
        if self.get_visible():
            self.hide_popup()
        else:
            self.show_popup()
