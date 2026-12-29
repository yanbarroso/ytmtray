// Indicador do ytmtray no painel do GNOME: capa + titulo + controles.
// Left click abre o popup GTK (instancia unica do app); o resto vem do MPRIS.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const PLAYER = 'org.mpris.MediaPlayer2.ytmtray';
const PLAYER_PATH = '/org/mpris/MediaPlayer2';
const PLAYER_IFACE = 'org.mpris.MediaPlayer2.Player';
const APP = 'dev.yan.ytmtray';
const APP_PATH = '/dev/yan/ytmtray';
const MAX_TITLE = 60;
const POPUP_W = 360;
// base do painel + 6px: é o vão que o BoxPointer do shell deixa nos popups
// (Yaru: -boxpointer-gap 4px + -arrow-rise do menu); 4px ficava 2px alto
const POPUP_GAP = 6;

const YtmIndicator = GObject.registerClass(
class YtmIndicator extends PanelMenu.Button {
    _init() {
        super._init(0.0, 'ytmtray', false);

        this._destroyed = false;
        this._polling = false;
        this._artUrl = null;
        this._hasArt = false;
        this._watcherId = 0;
        this._propsSubId = 0;
        this._props = {};
        this._pendingVolume = null;
        this._pendingDelta = 0;
        this._volumeGetInFlight = false;
        this._winHandlers = [];
        this._winCreatedId = 0;
        this._mapId = 0;
        this._placeTimer = 0;
        this._settleTimer = 0;
        this._launchGuardUntil = 0;
        this._scrollAccum = 0;

        const box = new St.BoxLayout({
            style_class: 'panel-status-indicators-box',
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._icon = new St.Icon({
            icon_name: 'media-playback-start-symbolic',
            icon_size: 18,
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'system-status-icon',
        });
        this._label = new St.Label({
            text: '',
            visible: false,
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'ytmtray-label',
        });
        box.add_child(this._icon);
        box.add_child(this._label);
        this.add_child(box);

        this._buildMenu();
        this._bindEvents();

        // o app pode nascer depois da extensao (autostart/login)
        this._watcherId = Gio.bus_watch_name(
            Gio.BusType.SESSION,
            PLAYER,
            Gio.BusNameWatcherFlags.NONE,
            () => { if (!this._destroyed) this._update(); },
            () => { if (!this._destroyed) this._update(); });

        // janela nova (app abrindo): esconde, posiciona após o 1º frame e mostra
        this._winCreatedId = global.display.connect('window-created', (_d, win) => {
            if (this._destroyed)
                return;
            if (this._isOurs(win)) {
                this._prepareAndPlace(win);
                return;
            }
            // no Wayland o app_id pode chegar logo depois do window-created
            let wmId = 0, appId = 0, unmapId = 0;
            const par = [win, () => [wmId, appId, unmapId]];
            this._winHandlers.push(par);
            const cleanup = () => {
                if (wmId) { win.disconnect(wmId); wmId = 0; }
                if (appId) { win.disconnect(appId); appId = 0; }
                if (unmapId) { win.disconnect(unmapId); unmapId = 0; }
                const i = this._winHandlers.indexOf(par);
                if (i >= 0)
                    this._winHandlers.splice(i, 1);
            };
            const check = () => {
                if (this._destroyed)
                    return;
                if (this._isOurs(win)) {
                    cleanup();
                    this._prepareAndPlace(win);
                }
            };
            wmId = win.connect('notify::wm-class', check);
            appId = win.connect('notify::gtk-application-id', check);
            unmapId = win.connect('unmanaged', cleanup);
        });

        // remapeamentos (fechar com Esc e abrir de novo) passam por aqui
        this._mapId = global.window_manager.connect('map', (_wm, actor) => {
            if (this._destroyed)
                return;
            if (!this._isOurs(actor.meta_window))
                return;
            this._prepareAndPlace(actor.meta_window);
        });

        // atualização instantânea: MPRIS emite PropertiesChanged
        this._propsSubId = Gio.DBus.session.signal_subscribe(
            PLAYER,
            'org.freedesktop.DBus.Properties',
            'PropertiesChanged',
            PLAYER_PATH,
            PLAYER_IFACE,
            Gio.DBusSignalFlags.NONE,
            (_conn, _sender, _path, _iface, _signal, params) => {
                if (this._destroyed)
                    return;
                const [, changed] = params.recursiveUnpack();
                Object.assign(this._props, changed);
                if ('Volume' in changed && this._pendingVolume !== null
                    && Math.abs(changed.Volume - this._pendingVolume) < 1e-9) {
                    this._pendingVolume = null;
                    this._pendingDelta = 0;
                }
                // ainda sem o GetAll inicial: poll traz o resto
                if (!('PlaybackStatus' in this._props)) {
                    this._poll();
                    return;
                }
                this._render(this._props);
            });
    }

    _buildMenu() {
        const open = new PopupMenu.PopupMenuItem('Abrir player');
        open.connect('activate', () => {
            this._hidePopupUntilPlaced();
            this._activateApp();
            this._placePopup();
        });
        this.menu.addMenuItem(open);

        this._toggleItem = new PopupMenu.PopupMenuItem('Tocar / pausar');
        this._toggleItem.connect('activate', () => this._call('PlayPause'));
        this.menu.addMenuItem(this._toggleItem);

        const next = new PopupMenu.PopupMenuItem('Próxima');
        next.connect('activate', () => this._call('Next'));
        this.menu.addMenuItem(next);

        const prev = new PopupMenu.PopupMenuItem('Anterior');
        prev.connect('activate', () => this._call('Previous'));
        this.menu.addMenuItem(prev);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const quit = new PopupMenu.PopupMenuItem('Sair do ytmtray');
        quit.connect('activate', () => this._quitApp());
        this.menu.addMenuItem(quit);
    }

    _bindEvents() {
        this.connect('captured-event', (_actor, event) => {
            const type = event.type();
            if (type === Clutter.EventType.BUTTON_PRESS) {
                const button = event.get_button();
                if (button === Clutter.BUTTON_PRIMARY) {
                    this._hidePopupUntilPlaced();
                    this._activateApp();
                    this._placePopup();
                    return Clutter.EVENT_STOP;
                }
                if (button === Clutter.BUTTON_MIDDLE) {
                    this._call('PlayPause');
                    return Clutter.EVENT_STOP;
                }
                return Clutter.EVENT_PROPAGATE;  // botão direito abre o menu
            }
            if (type === Clutter.EventType.SCROLL) {
                const dir = event.get_scroll_direction();
                let delta = 0;
                if (dir === Clutter.ScrollDirection.UP) {
                    delta = 5;
                } else if (dir === Clutter.ScrollDirection.DOWN) {
                    delta = -5;
                } else if (dir === Clutter.ScrollDirection.SMOOTH) {
                    // Wayland entrega scroll suave; acumula até um "dente"
                    const [, dy] = event.get_scroll_delta();
                    this._scrollAccum += dy;
                    if (Math.abs(this._scrollAccum) < 1.0)
                        return Clutter.EVENT_STOP;
                    delta = this._scrollAccum < 0 ? 5 : -5;
                    this._scrollAccum = 0;
                }
                if (delta)
                    this._nudgeVolume(delta);
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });
    }

    // ---------- MPRIS ----------

    _poll() {
        if (this._destroyed || this._polling)
            return;
        this._polling = true;
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'GetAll',
            new GLib.Variant('(s)', [PLAYER_IFACE]), null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                this._polling = false;
                if (this._destroyed)
                    return;
                try {
                    this._props = Gio.DBus.session.call_finish(res).recursiveUnpack()[0];
                    if (typeof this._props.Volume === 'number' && this._pendingVolume !== null
                        && Math.abs(this._props.Volume - this._pendingVolume) < 1e-9) {
                        this._pendingVolume = null;
                        this._pendingDelta = 0;
                    }
                    this._render(this._props);
                } catch (e) {
                    console.error(`[ytmtray-ext] GetAll falhou: ${e.message}`);
                    this._props = {};
                    this._render({});
                }
            });
    }

    _call(method) {
        if (this._destroyed)
            return;
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, PLAYER_IFACE, method, null, null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                if (this._destroyed)
                    return;
                try {
                    Gio.DBus.session.call_finish(res);
                } catch (e) {
                    console.error(`[ytmtray-ext] ${method} falhou: ${e.message}`);
                }
                this._update();
            });
    }

    _nudgeVolume(delta) {
        if (this._destroyed)
            return;
        // scrolls rápidos acumulam no volume local até o MPRIS confirmar
        if (this._pendingVolume === null) {
            if (typeof this._props.Volume === 'number') {
                this._pendingVolume = this._props.Volume;
            } else {
                // sem base em cache: acumula o delta e busca a base uma vez
                this._pendingDelta += delta;
                if (this._volumeGetInFlight)
                    return;
                this._volumeGetInFlight = true;
                Gio.DBus.session.call(
                    PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'Get',
                    new GLib.Variant('(ss)', [PLAYER_IFACE, 'Volume']), null,
                    Gio.DBusCallFlags.NONE, -1, null,
                    (_src, res) => {
                        this._volumeGetInFlight = false;
                        if (this._destroyed)
                            return;
                        let current = typeof this._props.Volume === 'number'
                            ? this._props.Volume : 0.7;
                        try {
                            const [variant] = Gio.DBus.session.call_finish(res).recursiveUnpack();
                            if (typeof variant === 'number')
                                current = variant;
                        } catch (e) {
                            console.error(`[ytmtray-ext] volume get falhou: ${e.message}`);
                        }
                        const acumulados = this._pendingDelta;
                        this._pendingDelta = 0;
                        this._pendingVolume = Math.min(1, Math.max(0, current + acumulados / 100));
                        this._applyVolume(this._pendingVolume);
                    });
                return;
            }
        }
        this._pendingVolume = Math.min(1, Math.max(0, this._pendingVolume + delta / 100));
        this._applyVolume(this._pendingVolume);
    }

    _applyVolume(value) {
        if (this._destroyed)
            return;
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'Set',
            new GLib.Variant('(ssv)', [
                PLAYER_IFACE, 'Volume', new GLib.Variant('d', value),
            ]),
            null, Gio.DBusCallFlags.NONE, -1, null,
            (_s2, res2) => {
                if (this._destroyed)
                    return;
                try {
                    Gio.DBus.session.call_finish(res2);
                } catch (e) {
                    console.error(`[ytmtray-ext] volume set falhou: ${e.message}`);
                }
                this._showOsd(value);
                this._update();
            });
    }

    _showOsd(level) {
        // mesmo OSD do GNOME que o MediaLine usa
        const name = level === 0 ? 'audio-volume-muted-symbolic'
            : level < 0.34 ? 'audio-volume-low-symbolic'
                : level < 0.67 ? 'audio-volume-medium-symbolic'
                    : 'audio-volume-high-symbolic';
        try {
            Main.osdWindowManager.showAll(new Gio.ThemedIcon({name}), null, level, 1.0);
        } catch (e) {
            console.error(`[ytmtray-ext] osd falhou: ${e.message}`);
        }
    }

    _activateApp() {
        if (this._destroyed)
            return;
        Gio.DBus.session.call(
            APP, APP_PATH, 'org.freedesktop.Application', 'Activate',
            new GLib.Variant('(a{sv})', [{}]), null, Gio.DBusCallFlags.NONE, -1,
            null,
            (_conn, res) => {
                if (this._destroyed)
                    return;
                try {
                    Gio.DBus.session.call_finish(res);
                } catch (e) {
                    // só "serviço inexistente" (app fechado) sobe o .desktop;
                    // outros erros são transitórios e não devem spawnar instância
                    if (e instanceof Gio.DBusError
                        && e.code === Gio.DBusError.SERVICE_UNKNOWN) {
                        this._launchApp();
                    } else {
                        console.error(`[ytmtray-ext] Activate falhou: ${e.message}`);
                    }
                }
            });
    }

    _launchApp() {
        // processo fechado: não há serviço D-Bus para ativar, sobe o .desktop;
        // guarda evita um segundo launch quando o clique duplo chega antes do app
        const agora = GLib.get_monotonic_time();
        if (agora < this._launchGuardUntil)
            return;
        this._launchGuardUntil = agora + 1500 * 1000;
        const info = GioUnix.DesktopAppInfo.new(`${APP}.desktop`);
        if (!info) {
            this._launchGuardUntil = 0;
            console.error(`[ytmtray-ext] ${APP}.desktop não encontrado`);
            return;
        }
        try {
            info.launch([], null);
        } catch (e) {
            this._launchGuardUntil = 0;
            console.error(`[ytmtray-ext] launch falhou: ${e.message}`);
        }
    }

    // A janela do GTK não consegue se posicionar no Wayland; quem move é o
    // compositor, via extensão. Isso deixa o popup logo abaixo do ícone.
    _isOurs(win) {
        const cls = (win.get_wm_class() || '').toLowerCase();
        const appId = (win.get_gtk_application_id?.() || '').toLowerCase();
        return cls.includes('ytmtray') || appId === APP;
    }

    _findPopupWindow() {
        for (const actor of global.get_window_actors()) {
            if (this._isOurs(actor.meta_window))
                return actor.meta_window;
        }
        return null;
    }

    // Esconde até estar posicionada: sem isso a janela pisca no centro antes
    // de saltar para baixo do ícone.
    _hidePopupUntilPlaced() {
        const actor = this._findPopupWindow()?.get_compositor_private();
        if (actor)
            actor.opacity = 0;
    }

    _prepareAndPlace(win) {
        const actor = win?.get_compositor_private();
        if (actor)
            actor.opacity = 0;
        if (!this._placeWindow(win))
            this._placePopup();
        else
            this._scheduleSettle();
    }

    _scheduleSettle() {
        if (this._settleTimer)
            GLib.source_remove(this._settleTimer);
        this._settleTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 80, () => {
            this._settleTimer = 0;
            const win = this._findPopupWindow();
            if (win)
                this._placeWindow(win);
            return GLib.SOURCE_REMOVE;
        });
    }

    _placeWindow(win) {
        const actor = win?.get_compositor_private();
        if (!actor)
            return false;
        const rect = win.get_frame_rect();
        // antes do 1º buffer Wayland (0×0), move_frame é sobrescrito pelo Mutter
        if (rect.width <= 0 || rect.height <= 0)
            return false;
        const [ix] = this.get_transformed_position();
        const mon = Main.layoutManager.primaryMonitor;
        const width = rect.width || POPUP_W;
        // alinha a borda esquerda do popup com o ícone; se passar, encosta na tela
        const x = Math.min(
            Math.max(mon.x + 4, Math.round(ix - 8)),
            mon.x + mon.width - width - 4);
        const y = Math.max(
            mon.y,
            Math.round(mon.y + Main.layoutManager.panelBox.height + POPUP_GAP));
        win.move_frame(true, x, y);
        actor.opacity = 255;
        return true;
    }

    _placePopup(tries = 100) {
        const win = this._findPopupWindow();
        if (win && this._placeWindow(win)) {
            this._scheduleSettle();
            return;
        }
        if (tries > 0) {
            if (this._placeTimer)
                GLib.source_remove(this._placeTimer);
            this._placeTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 25, () => {
                this._placeTimer = 0;
                this._placePopup(tries - 1);
                return GLib.SOURCE_REMOVE;
            });
            return;
        }
        // fallback: nunca deixar a janela invisível caso o posicionamento falhe
        const actor = win?.get_compositor_private();
        if (actor)
            actor.opacity = 255;
    }

    _quitApp() {
        if (this._destroyed)
            return;
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.mpris.MediaPlayer2', 'Quit', null,
            null, Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                if (this._destroyed)
                    return;
                try {
                    Gio.DBus.session.call_finish(res);
                } catch (e) {
                    console.error(`[ytmtray-ext] Quit falhou: ${e.message}`);
                }
            });
    }

    // ---------- render ----------

    _update() {
        this._poll();
    }

    _render(props) {
        const status = props['PlaybackStatus'] ?? 'Stopped';
        const meta = props['Metadata'] ?? {};
        const title = meta['xesam:title'] ?? '';
        const artist = (meta['xesam:artist'] ?? [])[0] ?? '';
        const artUrl = meta['mpris:artUrl'] ?? '';
        const hasTrack = status !== 'Stopped' && !!title && title !== 'ytmtray';

        this._setArt(hasTrack ? artUrl : '');

        this._label.text = hasTrack
            ? (artist ? `${title} · ${artist}` : title)
            : '';
        if (this._label.text.length > MAX_TITLE)
            this._label.text = `${this._label.text.slice(0, MAX_TITLE - 1)}…`;
        this._label.visible = hasTrack;

        if (!this._hasArt) {
            this._icon.icon_name = status === 'Playing'
                ? 'media-playback-pause-symbolic'
                : 'media-playback-start-symbolic';
        }
        this._toggleItem.label.text = status === 'Playing' ? 'Pausar' : 'Tocar';

    }

    _setArt(url) {
        if (url === this._artUrl)
            return false;
        this._artUrl = url;

        if (url && url.startsWith('file://')) {
            const file = Gio.File.new_for_uri(url);
            if (file.query_exists(null)) {
                this._icon.set_gicon(new Gio.FileIcon({file}));
                this._hasArt = true;
                return true;
            }
        }
        this._hasArt = false;
        this._icon.set_gicon(null);
        return true;
    }

    destroy() {
        this._destroyed = true;
        for (const [win, ids] of this._winHandlers) {
            for (const id of ids()) {
                if (id)
                    win.disconnect(id);
            }
        }
        this._winHandlers = [];
        if (this._propsSubId) {
            Gio.DBus.session.signal_unsubscribe(this._propsSubId);
            this._propsSubId = 0;
        }
        if (this._watcherId) {
            Gio.bus_unwatch_name(this._watcherId);
            this._watcherId = 0;
        }
        if (this._winCreatedId) {
            global.display.disconnect(this._winCreatedId);
            this._winCreatedId = 0;
        }
        if (this._mapId) {
            global.window_manager.disconnect(this._mapId);
            this._mapId = 0;
        }
        if (this._placeTimer) {
            GLib.source_remove(this._placeTimer);
            this._placeTimer = 0;
        }
        if (this._settleTimer) {
            GLib.source_remove(this._settleTimer);
            this._settleTimer = 0;
        }
        this._polling = false;
        super.destroy();
    }
});

export default class YtmTrayExtension extends Extension {
    enable() {
        this._indicator?.destroy();
        this._indicator = new YtmIndicator();
        // mesmo lugar do MediaLine: caixa da esquerda, depois do app menu
        Main.panel.addToStatusArea(this.uuid, this._indicator, 1, 'left');
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
