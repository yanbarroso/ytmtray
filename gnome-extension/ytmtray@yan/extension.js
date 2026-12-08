// Indicador do ytmtray no painel do GNOME: capa + titulo + controles.
// Left click abre o popup GTK (instancia unica do app); o resto vem do MPRIS.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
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
const POPUP_GAP = 4;

const YtmIndicator = GObject.registerClass(
class YtmIndicator extends PanelMenu.Button {
    _init() {
        super._init(0.0, 'ytmtray', false);

        this._polling = false;
        this._present = false;
        this._artUrl = null;
        this._hasArt = false;
        this._lastKey = '';
        this._watcherId = 0;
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
            () => this._update(),
            () => this._update());

        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1000, () => {
            this._update();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _buildMenu() {
        const open = new PopupMenu.PopupMenuItem('Abrir player');
        open.connect('activate', () => this._activateApp());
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
                console.error(`[ytmtray-ext] clique botao=${button}`);
                if (button === Clutter.BUTTON_PRIMARY) {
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
                console.error(`[ytmtray-ext] scroll dir=${dir} delta=${delta}`);
                if (delta)
                    this._nudgeVolume(delta);
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });
    }

    // ---------- MPRIS ----------

    _poll() {
        if (this._polling)
            return;
        this._polling = true;
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'GetAll',
            new GLib.Variant('(s)', [PLAYER_IFACE]), null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                this._polling = false;
                this._present = true;
                try {
                    this._render(Gio.DBus.session.call_finish(res).recursiveUnpack()[0]);
                } catch (e) {
                    this._present = false;
                    this._render({});
                }
            });
    }

    _call(method) {
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, PLAYER_IFACE, method, null, null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                try {
                    Gio.DBus.session.call_finish(res);
                } catch (e) {
                    console.error(`[ytmtray-ext] ${method} falhou: ${e.message}`);
                }
                this._update();
            });
    }

    _nudgeVolume(delta) {
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'Get',
            new GLib.Variant('(ss)', [PLAYER_IFACE, 'Volume']), null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                let current = 0.7;
                try {
                    const [variant] = Gio.DBus.session.call_finish(res).recursiveUnpack();
                    current = typeof variant === 'number' ? variant : 0.7;
                } catch (e) {
                    console.error(`[ytmtray-ext] volume get falhou: ${e.message}`);
                }
                const value = Math.min(1, Math.max(0, current + delta / 100));
                Gio.DBus.session.call(
                    PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'Set',
                    new GLib.Variant('(ssv)', [
                        PLAYER_IFACE, 'Volume', new GLib.Variant('d', value),
                    ]),
                    null, Gio.DBusCallFlags.NONE, -1, null,
                    (_s2, res2) => {
                        try {
                            Gio.DBus.session.call_finish(res2);
                        } catch (e) {
                            console.error(`[ytmtray-ext] volume set falhou: ${e.message}`);
                        }
                        this._showOsd(value);
                        this._update();
                    });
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
        Gio.DBus.session.call(
            APP, APP_PATH, 'org.freedesktop.Application', 'Activate',
            new GLib.Variant('(a{sv})', [{}]), null, Gio.DBusCallFlags.NONE, -1,
            null, null);
    }

    // A janela do GTK não consegue se posicionar no Wayland; quem move é o
    // compositor, via extensão. Isso deixa o popup logo abaixo do ícone.
    _findPopupWindow() {
        const wins = global.get_window_actors().map(a => a.meta_window);
        for (const win of wins) {
            const cls = (win.get_wm_class() || '').toLowerCase();
            const appId = (win.get_gtk_application_id?.() || '').toLowerCase();
            if (cls.includes('ytmtray') || appId === APP)
                return win;
        }
        return null;
    }

    _placePopup(tries = 12) {
        const win = this._findPopupWindow();
        if (!win || !win.get_compositor_private()) {
            if (tries > 0) {
                GLib.timeout_add(GLib.PRIORITY_DEFAULT, 100, () => {
                    this._placePopup(tries - 1);
                    return GLib.SOURCE_REMOVE;
                });
            }
            return;
        }
        const [ix, iy] = this.get_transformed_position();
        const x = Math.max(0, Math.round(ix + this.width - POPUP_W));
        const y = Math.max(0, Math.round(iy + this.height + POPUP_GAP));
        win.move_frame(true, x, y);
        console.error(`[ytmtray-ext] popup ${x},${y} icone ${ix},${iy}`);
    }

    _quitApp() {
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.mpris.MediaPlayer2', 'Quit', null,
            null, Gio.DBusCallFlags.NONE, -1, null, null);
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

        const key = `${status}|${title}|${this._label.visible}|${this._hasArt}`;
        if (key !== this._lastKey) {
            this._lastKey = key;
            console.error(`[ytmtray-ext] ${key}`);
        }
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
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        if (this._watcherId) {
            Gio.bus_unwatch_name(this._watcherId);
            this._watcherId = 0;
        }
        this._polling = false;
        super.destroy();
    }
});

export default class YtmTrayExtension extends Extension {
    enable() {
        console.error(`[ytmtray-ext] v5 enable uuid=${this.uuid}`);
        this._indicator?.destroy();
        this._indicator = new YtmIndicator();
        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
        const added = !!Main.panel.statusArea[this.uuid];
        console.error(`[ytmtray-ext] no painel: ${added}`);
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
