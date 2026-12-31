// Indicador do ytmtray no painel do GNOME: capa + titulo + controles.
// Left click abre o popup GTK (instancia unica do app); o resto vem do MPRIS.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import Pango from 'gi://Pango';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Slider} from 'resource:///org/gnome/shell/ui/slider.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const PLAYER = 'org.mpris.MediaPlayer2.ytmtray';
const PLAYER_PATH = '/org/mpris/MediaPlayer2';
const PLAYER_IFACE = 'org.mpris.MediaPlayer2.Player';
const APP = 'dev.yan.ytmtray';
const APP_PATH = '/dev/yan/ytmtray';
// o popup chama este serviço para voltar ao compacto
const PANEL = 'dev.yan.ytmtray.Panel';
const PANEL_PATH = '/dev/yan/ytmtray/Panel';
const PANEL_XML = `<node><interface name="${PANEL}">
  <method name="ShowCompact"/>
</interface></node>`;
// pré-carga que não apareceu nesse tempo falhou
const PRELOAD_WAIT_MS = 5000;
const POPUP_W = 360;
// centro da setinha do popup: distância da borda direita e do topo da janela
// (margem 10 e botão de 34 no GTK; margem 10, metade da capa de 48 e 1 de borda)
const ARROW_RIGHT = 28;
const ARROW_TOP = 35;
// base do painel + 6px: é o vão que o BoxPointer do shell deixa nos popups
// (Yaru: -boxpointer-gap 4px + -arrow-rise do menu); 4px ficava 2px alto
const POPUP_GAP = 6;
const REPEAT_NAMES = {
    None: 'Repetir: desligado',
    Playlist: 'Repetir: fila',
    Track: 'Repetir: esta faixa',
};
const PANEL_POSITIONS = ['left', 'center', 'right'];
const ICON_TYPES = ['album-art', 'playing-status', 'app-icon', 'none'];
const CLICK_ACTIONS = ['open-popup', 'play-pause', 'next-track', 'previous-track',
    'volume-up', 'volume-down', 'nothing', 'open-menu'];

const YtmIndicator = GObject.registerClass(
class YtmIndicator extends PanelMenu.Button {
    _init(settings, extension) {
        // o menu se prende à borda do item que não se move quando o título muda;
        // preso ao centro, ele pulava de lugar a cada troca de faixa
        const side = settings
            ? PANEL_POSITIONS[settings.get_enum('panel-position')] : 'left';
        super._init(side === 'right' ? 1.0 : 0.0, 'ytmtray', false);
        if (side !== 'center')
            this.menu.setSourceAlignment(side === 'right' ? 1.0 : 0.0);
        this._settings = settings || null;
        this._extension = extension || null;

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
        this._menuArtUrl = null;
        this._seekTimer = 0;
        this._volBeforeMute = 0;
        this._likedFor = null;
        this._liked = false;
        this._plFor = null;
        this._plToken = 0;
        this._appUp = false;
        this._preloadUntil = 0;
        this._wantPopup = 0;
        this._arrowAt = null;

        this._box = new St.BoxLayout({
            style_class: 'panel-status-indicators-box',
            y_align: Clutter.ActorAlign.CENTER,
        });
        const box = this._box;
        this._icon = new St.Icon({
            icon_name: 'media-playback-start-symbolic',
            icon_size: this._int('icon-size', 18),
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
        this._appIcon = null;
        try {
            this._appIcon = GioUnix.DesktopAppInfo.new(`${APP}.desktop`)?.get_icon() ?? null;
        } catch (e) { /* sem .desktop: app-icon cai pro símbolo */ }
        this.applySettings();

        // o app pode nascer depois da extensao (autostart/login)
        this._watcherId = Gio.bus_watch_name(
            Gio.BusType.SESSION,
            PLAYER,
            Gio.BusNameWatcherFlags.NONE,
            () => { if (!this._destroyed) this._update(); },
            () => { if (!this._destroyed) this._update(); });

        // processo do popup: visível ou pré-carregado e escondido
        this._appWatchId = Gio.bus_watch_name(
            Gio.BusType.SESSION,
            APP,
            Gio.BusNameWatcherFlags.NONE,
            () => {
                this._appUp = true;
                this._preloadUntil = 0;
                if (this._cancelWantPopup())
                    this._activateApp();
            },
            () => {
                this._appUp = false;
                // o expandido acabou de fechar e o compacto ficou aberto
                if (!this._destroyed && this.menu.isOpen)
                    this._preloadApp();
            });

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

    // ---------- configurações ----------

    _bool(key, def) {
        try { return this._settings.get_boolean(key); } catch (e) { return def; }
    }

    _int(key, def) {
        try { return this._settings.get_int(key); } catch (e) { return def; }
    }

    _str(key, def) {
        try { return this._settings.get_string(key); } catch (e) { return def; }
    }

    _enum(key, values, def) {
        try { return values[this._settings.get_enum(key)] ?? def; } catch (e) { return def; }
    }

    applySettings() {
        if (!this._settings)
            return;
        this._icon.set_style(`margin-right: ${this._int('icon-spacing', 0)}px;`);
        this._icon.icon_size = this._int('icon-size', 18);
        const showNextPrev = this._bool('show-next-previous', true);
        if (this._nextItem) this._nextItem.visible = showNextPrev;
        if (this._prevItem) this._prevItem.visible = showNextPrev;
        if (this._sepItem) this._sepItem.visible = showNextPrev;
        if (this._quitItem) this._quitItem.visible = this._bool('show-quit-item', true);
        this._render(this._props);
    }

    _placeEnabled() {
        return this._bool('place-popup-below-indicator', true);
    }

    _doAction(action) {
        switch (action) {
        case 'open-menu':
            this.menu.toggle();
            return true;
        case 'open-popup':
            this._arrowAt = null;
            if (this._placeEnabled()) {
                this._hidePopupUntilPlaced();
                this._activateApp();
                this._placePopup();
            } else {
                this._activateApp();
            }
            return true;
        case 'play-pause':
            this._call('PlayPause');
            return true;
        case 'next-track':
            this._call('Next');
            return true;
        case 'previous-track':
            this._call('Previous');
            return true;
        case 'volume-up':
            this._nudgeVolume(this._int('scroll-step', 5));
            return true;
        case 'volume-down':
            this._nudgeVolume(-this._int('scroll-step', 5));
            return true;
        case 'nothing':
            return true;
        default:
            return false;
        }
    }

    _menuIconButton(name, iconName, cb, className = 'ytm-menu-btn', iconSize = 20) {
        const icon = new St.Icon({icon_name: iconName, icon_size: iconSize});
        const btn = new St.Button({
            style_class: className, child: icon,
            accessible_name: name, can_focus: true,
            // sem CENTER a linha estica o botão até a altura do maior
            x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER,
        });
        btn.connect('clicked', cb);
        return {btn, icon};
    }

    _setEnabled(actor, on) {
        actor.reactive = on;
        actor.can_focus = on;
        actor.opacity = on ? 255 : 102;
    }

    _setToggle(btn, on) {
        if (on)
            btn.add_style_class_name('ytm-on');
        else
            btn.remove_style_class_name('ytm-on');
    }

    _setProp(name, variant) {
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, 'org.freedesktop.DBus.Properties', 'Set',
            new GLib.Variant('(ssv)', [PLAYER_IFACE, name, variant]), null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                try { Gio.DBus.session.call_finish(res); } catch (e) {
                    console.error(`[ytmtray-ext] Set ${name} falhou: ${e.message}`);
                }
                this._poll();
            });
    }

    // IPC do daemon p/ curtir e playlists (o MPRIS não tem): 1 chamada = 1 conexão
    _ipcCall(method, args, cb, timeoutMs = 5000) {
        const path = GLib.build_filenamev(
            [GLib.get_user_runtime_dir(), 'ytmtray.sock']);
        const client = new Gio.SocketClient({family: Gio.SocketFamily.UNIX});
        client.connect_async(new Gio.UnixSocketAddress({path}), null, (src, res) => {
            let conn = null;
            try { conn = src.connect_finish(res); } catch (e) {
                cb(null, e.message);
                return;
            }
            const out = conn.get_output_stream();
            // só o DataInputStream lê por linha; sem ele toda resposta se perdia
            const input = new Gio.DataInputStream({base_stream: conn.get_input_stream()});
            let done = false;
            const finish = (result, error) => {
                if (done)
                    return;
                done = true;
                try { conn.close(null); } catch (e) {}
                cb(result, error);
            };
            GLib.timeout_add(GLib.PRIORITY_DEFAULT, timeoutMs, () => {
                finish(null, 'timeout');
                return GLib.SOURCE_REMOVE;
            });
            const payload = new TextEncoder().encode(
                JSON.stringify({id: 1, method, args, kwargs: {}}) + '\n');
            out.write_all_async(payload, GLib.PRIORITY_DEFAULT, null, (_o, r) => {
                try { _o.write_all_finish(r); } catch (e) {
                    finish(null, e.message);
                    return;
                }
                const readOne = () => {
                    input.read_line_async(GLib.PRIORITY_DEFAULT, null, (_i, rr) => {
                        let line = null;
                        try { [line] = _i.read_line_finish(rr); } catch (e) {
                            finish(null, e.message);
                            return;
                        }
                        if (!line) {
                            finish(null, 'eof');
                            return;
                        }
                        let msg = null;
                        try {
                            msg = JSON.parse(line instanceof Uint8Array
                                ? new TextDecoder().decode(line) : String(line));
                        } catch (e) {
                            readOne();
                            return;
                        }
                        if (!msg || msg.id !== 1) {
                            readOne();
                            return;
                        }
                        finish(msg.error ? null : msg.result, msg.error || null);
                    });
                };
                readOne();
            });
        });
    }

    _applyLikeStyle() {
        if (!this._likeBtn)
            return;
        this._setToggle(this._likeBtn, this._liked);
        this._likeBtn.accessible_name = this._liked ? 'Descurtir' : 'Curtir';
    }

    _toggleLike() {
        const vid = this._likedFor;
        if (!vid)
            return;
        const wanted = !this._liked;
        this._liked = wanted;
        this._applyLikeStyle();
        this._ipcCall('set_like', [vid, wanted], (res, err) => {
            if (!this._destroyed && (err || res === false) && this._likedFor === vid) {
                this._liked = !wanted;
                this._applyLikeStyle();
            }
        });
    }

    // ---------- adicionar à playlist ----------

    _togglePlaylists() {
        if (this._plFor)
            this._closePlaylists();
        else if (this._likedFor)
            this._openPlaylists(this._likedFor);
    }

    _closePlaylists() {
        this._plFor = null;
        this._plToken++;
        this._plBox.visible = false;
        this._plList.destroy_all_children();
        this._moreBtn.remove_style_class_name('ytm-open');
    }

    _openPlaylists(vid) {
        // guarda a faixa: trocar de música fecha a lista (ver _render)
        this._plFor = vid;
        const token = ++this._plToken;
        this._plBox.visible = true;
        this._moreBtn.add_style_class_name('ytm-open');
        this._plMessage('Carregando…');
        this._ipcCall('playlists_cached', [], (items, err) => {
            if (this._destroyed || token !== this._plToken)
                return;
            // curtidas não aceita adicionar: é o botão do coração
            const list = (Array.isArray(items) ? items : [])
                .filter(p => p?.id && p.id !== 'LM' && !p.liked);
            if (err || !list.length) {
                this._plMessage(err ? 'Não consegui carregar as playlists'
                    : 'Nenhuma playlist. Veja a aba Playlists do player completo.');
                return;
            }
            this._plList.destroy_all_children();
            for (const p of list) {
                const label = new St.Label({
                    text: p.title || '?',
                    x_expand: true, x_align: Clutter.ActorAlign.START,
                });
                label.clutter_text.ellipsize = Pango.EllipsizeMode.END;
                const btn = new St.Button({
                    style_class: 'ytm-pl-item', child: label,
                    accessible_name: p.title || '?', can_focus: true, x_expand: true,
                });
                btn.connect('clicked', () => this._addToPlaylist(p, vid));
                btn.connect('key-focus-in', () => this._revealPlaylist(btn));
                this._plList.add_child(btn);
            }
        });
    }

    _plMessage(text) {
        this._plList.destroy_all_children();
        const label = new St.Label({text, style_class: 'ytm-pl-message'});
        label.clutter_text.line_wrap = true;
        this._plList.add_child(label);
    }

    // Tab até um item fora da área visível rola a lista
    _revealPlaylist(btn) {
        const adj = this._plScroll.vadjustment;
        const {y1, y2} = btn.get_allocation_box();
        if (y1 < adj.value)
            adj.value = y1;
        else if (y2 > adj.value + adj.page_size)
            adj.value = y2 - adj.page_size;
    }

    _addToPlaylist(playlist, vid) {
        this._closePlaylists();
        this._moreBtn.grab_key_focus();
        this._ipcCall('add_to_playlist', [playlist.id, vid], (res, err) => {
            if (this._destroyed)
                return;
            const ok = !err && res;
            this._showMessageOsd(
                ok ? 'object-select-symbolic' : 'dialog-warning-symbolic',
                ok ? `Adicionada a ${playlist.title}`
                    : 'Não consegui adicionar à playlist (login?)');
        }, 20000);
    }

    // Slider nativo: onPreview roda a cada mudança do usuário, onCommit só ao concluir
    _makeSlider(name, onPreview, onCommit) {
        const slider = new Slider(0);
        slider.add_style_class_name('ytm-slider');
        slider.accessible_name = name;
        // DrawingArea não pinta fundo nem box-shadow: o foco aparece no contêiner
        const actor = new St.Bin({
            style_class: 'ytm-slider-box', child: slider,
            x_expand: true, y_align: Clutter.ActorAlign.CENTER,
        });
        slider.connect('key-focus-in',
            () => actor.add_style_class_name('ytm-slider-focus'));
        slider.connect('key-focus-out',
            () => actor.remove_style_class_name('ytm-slider-focus'));
        let dragging = false;
        let syncing = false;
        let holdUntil = 0;
        const commit = () => {
            // o daemon aplica de forma assíncrona: ignora o valor antigo do 1º poll
            holdUntil = GLib.get_monotonic_time() + 400000;
            onCommit(slider.value);
        };
        slider.connect('drag-begin', () => { dragging = true; });
        slider.connect('drag-end', () => {
            dragging = false;
            commit();
        });
        slider.connect('notify::value', () => {
            if (syncing)
                return;
            onPreview(slider.value);
            if (!dragging)
                commit();  // teclado e scroll
        });
        return {
            actor,
            slider,
            // false = usuário mexendo; quem chama não deve sobrescrever o rótulo
            sync: value => {
                if (dragging || GLib.get_monotonic_time() < holdUntil)
                    return false;
                syncing = true;
                slider.value = value;
                syncing = false;
                return true;
            },
        };
    }

    _toggleMute() {
        const vol = this._props.Volume;
        if (typeof vol !== 'number')
            return;
        if (vol > 0) {
            this._volBeforeMute = vol;
            this._applyVolume(0);
        } else {
            this._applyVolume(this._volBeforeMute || 0.7);
        }
    }

    _fmtUs(us) {
        const sec = Math.max(0, Math.floor((us || 0) / 1e6));
        const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
        const ss = String(s).padStart(2, '0');
        return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
    }

    _seekTo(ratio) {
        const len = this._props.Metadata?.['mpris:length'] ?? 0;
        const pos = this._props.Position ?? 0;
        if (len <= 0)
            return;
        const target = Math.round(ratio * len);
        const offset = Math.round(target - pos);
        // Seek é relativo: o próximo, antes do poll, tem que partir daqui
        this._props.Position = target;
        Gio.DBus.session.call(
            PLAYER, PLAYER_PATH, PLAYER_IFACE, 'Seek',
            new GLib.Variant('(x)', [offset]), null,
            Gio.DBusCallFlags.NONE, -1, null,
            (_src, res) => {
                try { Gio.DBus.session.call_finish(res); } catch (e) {
                    console.error(`[ytmtray-ext] Seek falhou: ${e.message}`);
                }
                this._poll();
            });
    }

    _setMenuCover(url) {
        if (url === this._menuArtUrl)
            return;
        this._menuArtUrl = url;
        let img = '';
        if (url && url.startsWith('file://')) {
            try {
                const path = GLib.uri_unescape_string(url.substring(7), null)
                    .replace(/"/g, '\\"');
                if (Gio.File.new_for_path(path).query_exists(null))
                    img = `background-image: url("${path}");`;
            } catch (e) { img = ''; }
        }
        this._menuCoverBin.style = img;
        this._menuCoverIcon.visible = !img;
    }

    // Player compacto no menu do Shell, espelho do recolhido do app;
    // o expandido continua sendo o popup do app (botão expandir).
    _buildCompactSection() {
        const section = new PopupMenu.PopupMenuSection();
        const box = new St.BoxLayout({
            // com a capa de 48px, repete o cabeçalho do popup: a setinha não se move
            vertical: true, style: 'width: 340px; margin: 4px 3px;',
        });

        const top = new St.BoxLayout({});
        this._menuCoverIcon = new St.Icon({
            icon_name: 'audio-x-generic-symbolic', icon_size: 24,
            x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER,
        });
        this._menuCoverBin = new St.Bin({
            child: this._menuCoverIcon, style_class: 'ytm-cover',
        });
        top.add_child(this._menuCoverBin);
        const texts = new St.BoxLayout({
            vertical: true, x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._menuTitle = new St.Label({text: 'Nada tocando', style_class: 'ytm-menu-title'});
        this._menuTitle.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this._menuArtist = new St.Label({
            text: 'Busque e toque', style_class: 'ytm-menu-artist',
        });
        this._menuArtist.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        texts.add_child(this._menuTitle);
        texts.add_child(this._menuArtist);
        const openPopup = () => {
            // pelo ícone: a margem CSS entra na largura do botão
            const icon = this._expandIcon;
            const [ax, ay] = icon.get_transformed_position();
            const arrowAt = [ax + icon.width / 2, ay + icon.height / 2];
            if (this.menu.isOpen)
                this.menu.toggle();
            this._doAction('open-popup');
            this._arrowAt = arrowAt;
        };
        // só clicável sem faixa ("Busque e toque"); ver _render
        this._menuTextBtn = new St.Button({
            style_class: 'ytm-text-btn', child: texts, x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
            accessible_name: 'Buscar música',
        });
        this._menuTextBtn.connect('clicked', openPopup);
        top.add_child(this._menuTextBtn);
        const like = this._menuIconButton('Curtir', 'emblem-favorite-symbolic',
            () => this._toggleLike(), 'ytm-flat-btn ytm-head-btn ytm-like-btn', 16);
        this._likeBtn = like.btn;
        this._likeBtn.set_style('margin-left: 8px;');
        top.add_child(this._likeBtn);
        const more = this._menuIconButton('Adicionar à playlist', 'view-more-symbolic',
            () => this._togglePlaylists(), 'ytm-flat-btn ytm-head-btn', 16);
        this._moreBtn = more.btn;
        this._moreBtn.set_style('margin-left: 2px;');
        top.add_child(this._moreBtn);
        const expand = this._menuIconButton('Abrir player completo',
            'pan-down-symbolic', openPopup, 'ytm-flat-btn ytm-head-btn', 16);
        this._expandIcon = expand.icon;
        expand.btn.set_style('margin-left: 2px; margin-right: 1px;');
        top.add_child(expand.btn);
        box.add_child(top);

        this._seek = this._makeSlider('Posição da faixa',
            ratio => {
                const len = this._props.Metadata?.['mpris:length'] ?? 0;
                this._menuTime.text = this._fmtUs(ratio * len);
            },
            ratio => this._seekTo(ratio));
        this._seek.actor.set_style('margin-top: 10px;');
        box.add_child(this._seek.actor);

        this._menuTimes = new St.BoxLayout({style: 'margin-top: 4px;'});
        this._menuTime = new St.Label({text: '0:00', style_class: 'ytm-time', x_expand: true});
        this._menuDur = new St.Label({text: '0:00', style_class: 'ytm-time'});
        this._menuTimes.add_child(this._menuTime);
        this._menuTimes.add_child(this._menuDur);
        box.add_child(this._menuTimes);

        const controls = new St.BoxLayout({
            x_align: Clutter.ActorAlign.CENTER,
            style: 'margin-top: 8px; spacing: 12px;',
        });
        const shuffle = this._menuIconButton('Aleatório', 'media-playlist-shuffle-symbolic', () => {
            this._setProp('Shuffle',
                GLib.Variant.new_boolean(!(this._props.Shuffle ?? false)));
        });
        this._shuffleBtn = shuffle.btn;
        const prev = this._menuIconButton('Faixa anterior', 'media-skip-backward-symbolic',
            () => this._call('Previous'));
        const play = this._menuIconButton('Tocar', 'media-playback-start-symbolic',
            () => this._call('PlayPause'), 'ytm-menu-btn ytm-play-btn', 24);
        this._menuPlayBtn = play.btn;
        this._menuPlayIcon = play.icon;
        const next = this._menuIconButton('Próxima faixa', 'media-skip-forward-symbolic',
            () => this._call('Next'));
        const repeat = this._menuIconButton('Repetir', 'media-playlist-repeat-symbolic', () => {
            const cur = this._props.LoopStatus ?? 'None';
            const nxt = cur === 'None' ? 'Playlist' : cur === 'Playlist' ? 'Track' : 'None';
            this._setProp('LoopStatus', GLib.Variant.new_string(nxt));
            // o 1º clique repete a fila, não a faixa: diz qual modo ficou
            this._showRepeatOsd(nxt);
        });
        this._repeatBtn = repeat.btn;
        this._repeatIcon = repeat.icon;
        this._prevBtn = prev.btn;
        this._nextBtn = next.btn;
        controls.add_child(shuffle.btn);
        controls.add_child(prev.btn);
        controls.add_child(play.btn);
        controls.add_child(next.btn);
        controls.add_child(repeat.btn);
        box.add_child(controls);

        const volRow = new St.BoxLayout({style: 'margin-top: 10px; spacing: 8px;'});
        const mute = this._menuIconButton('Silenciar', 'audio-volume-medium-symbolic',
            () => this._toggleMute(), 'ytm-flat-btn ytm-vol-btn', 18);
        this._muteBtn = mute.btn;
        this._volIcon = mute.icon;
        volRow.add_child(this._muteBtn);
        this._vol = this._makeSlider('Volume',
            ratio => { this._volLabel.text = `${Math.round(ratio * 100)}%`; },
            ratio => this._applyVolume(ratio));
        volRow.add_child(this._vol.actor);
        this._volLabel = new St.Label({
            text: '0%', style_class: 'ytm-vol-label',
            y_align: Clutter.ActorAlign.CENTER,
        });
        volRow.add_child(this._volLabel);
        box.add_child(volRow);

        // ⋯: aparece embaixo, sem empurrar os controles
        this._plBox = new St.BoxLayout({
            vertical: true, visible: false, style_class: 'ytm-pl-box',
        });
        this._plBox.add_child(new St.Label({
            text: 'Adicionar à playlist', style_class: 'ytm-pl-title',
        }));
        this._plList = new St.BoxLayout({vertical: true, x_expand: true});
        this._plScroll = new St.ScrollView({
            style_class: 'ytm-pl-scroll', child: this._plList,
            hscrollbar_policy: St.PolicyType.NEVER,
            vscrollbar_policy: St.PolicyType.AUTOMATIC,
        });
        this._plBox.add_child(this._plScroll);
        box.add_child(this._plBox);

        section.actor.add_child(box);
        this.menu.addMenuItem(section);

        // com o menu aberto, posição só vem de poll (PropertiesChanged não traz)
        this.menu.connect('open-state-changed', (_menu, open) => {
            if (this._destroyed)
                return;
            if (open) {
                // só um dos dois aberto: o popup encerra e reabre limpo
                this._findPopupWindow()?.delete(global.get_current_time());
                this._cancelWantPopup();
                this._preloadApp();
                this._poll();
                if (!this._seekTimer) {
                    this._seekTimer = GLib.timeout_add(
                        GLib.PRIORITY_DEFAULT, 500, () => {
                            this._poll();
                            return GLib.SOURCE_CONTINUE;
                        });
                }
            } else {
                this._closePlaylists();
                if (this._seekTimer) {
                    GLib.source_remove(this._seekTimer);
                    this._seekTimer = 0;
                }
            }
        });
    }

    _buildMenu() {
        this._buildCompactSection();
    }

    _bindEvents() {
        this.connect('captured-event', (_actor, event) => {
            const type = event.type();
            if (type === Clutter.EventType.BUTTON_PRESS) {
                const button = event.get_button();
                if (button === Clutter.BUTTON_PRIMARY) {
                    const action = this._enum('left-click-action', CLICK_ACTIONS, 'open-popup');
                    return this._doAction(action) ? Clutter.EVENT_STOP : Clutter.EVENT_PROPAGATE;
                }
                if (button === Clutter.BUTTON_MIDDLE) {
                    const action = this._enum('middle-click-action', CLICK_ACTIONS, 'play-pause');
                    return this._doAction(action) ? Clutter.EVENT_STOP : Clutter.EVENT_PROPAGATE;
                }
                return Clutter.EVENT_PROPAGATE;  // botão direito abre o menu
            }
            if (type === Clutter.EventType.SCROLL) {
                const dir = event.get_scroll_direction();
                let sign = 0;
                if (dir === Clutter.ScrollDirection.UP) {
                    sign = 1;
                } else if (dir === Clutter.ScrollDirection.DOWN) {
                    sign = -1;
                } else if (dir === Clutter.ScrollDirection.SMOOTH) {
                    // Wayland entrega scroll suave; acumula até um "dente"
                    const [, dy] = event.get_scroll_delta();
                    this._scrollAccum += dy;
                    if (Math.abs(this._scrollAccum) < 1.0)
                        return Clutter.EVENT_STOP;
                    sign = this._scrollAccum < 0 ? 1 : -1;
                    this._scrollAccum = 0;
                }
                if (!sign)
                    return Clutter.EVENT_STOP;
                const action = this._enum(sign > 0 ? 'scroll-up-action' : 'scroll-down-action',
                    CLICK_ACTIONS, sign > 0 ? 'volume-up' : 'volume-down');
                return this._doAction(action) ? Clutter.EVENT_STOP : Clutter.EVENT_PROPAGATE;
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
        if (!this._bool('show-osd', true))
            return;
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

    _showRepeatOsd(loop) {
        this._showMessageOsd(loop === 'Track'
            ? 'media-playlist-repeat-song-symbolic' : 'media-playlist-repeat-symbolic',
        REPEAT_NAMES[loop]);
    }

    _showMessageOsd(name, text) {
        try {
            Main.osdWindowManager.showAll(
                new Gio.ThemedIcon({name}), text, null, null);
        } catch (e) {
            console.error(`[ytmtray-ext] osd falhou: ${e.message}`);
        }
    }

    // Sobe o popup escondido enquanto o usuário está no compacto. Quem lança é
    // o daemon: criar processo daqui trava o Shell por uns 30 ms.
    _preloadApp() {
        const agora = GLib.get_monotonic_time();
        if (this._appUp || agora < this._preloadUntil)
            return;
        this._preloadUntil = agora + PRELOAD_WAIT_MS * 1000;
        this._ipcCall('__preload_popup__', [], (_res, err) => {
            if (!err || this._destroyed)
                return;
            // daemon fora do ar ou antigo: segue a abertura normal
            this._preloadUntil = 0;
            if (this._cancelWantPopup())
                this._activateApp();
        });
    }

    _cancelWantPopup() {
        if (!this._wantPopup)
            return false;
        GLib.source_remove(this._wantPopup);
        this._wantPopup = 0;
        return true;
    }

    _activateApp() {
        if (this._destroyed)
            return;
        const falta = this._preloadUntil - GLib.get_monotonic_time();
        if (!this._appUp && falta > 0) {
            // clicou antes de a pré-carga terminar: abre assim que ela surgir,
            // em vez de lançar um segundo processo
            if (!this._wantPopup) {
                this._wantPopup = GLib.timeout_add(
                    GLib.PRIORITY_DEFAULT, Math.ceil(falta / 1000) + 1, () => {
                        this._wantPopup = 0;
                        this._activateApp();
                        return GLib.SOURCE_REMOVE;
                    });
            }
            return;
        }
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
        // com o compacto aberto o popup nunca recebe foco e não fecha sozinho
        if (this.menu.isOpen) {
            this.menu.close();
            win.activate(global.get_current_time());
        }
        if (!this._placeEnabled())
            return;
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
        const panelBottom = mon.y + Main.layoutManager.panelBox.height;
        // vindo do compacto, a setinha de voltar cai sobre a de expandir; sem
        // ele, alinha com o ícone. Se passar da tela, encosta na borda
        const [left, top] = this._arrowAt
            ? [this._arrowAt[0] - width + ARROW_RIGHT, this._arrowAt[1] - ARROW_TOP]
            : [ix - 8, panelBottom + POPUP_GAP];
        const x = Math.min(
            Math.max(mon.x + 4, Math.round(left)),
            mon.x + mon.width - width - 4);
        const y = Math.max(panelBottom, Math.round(top));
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

    // ---------- render ----------

    _update() {
        this._poll();
    }

    _render(props) {
        const status = props['PlaybackStatus'] ?? 'Stopped';
        const meta = props['Metadata'] ?? {};
        const title = meta['xesam:title'] ?? '';
        const artist = (meta['xesam:artist'] ?? [])[0] ?? '';
        const album = meta['xesam:album'] ?? '';
        const artUrl = meta['mpris:artUrl'] ?? '';
        const hasTrack = status !== 'Stopped' && !!title && title !== 'ytmtray';

        const parts = [];
        if (this._bool('show-title', true) && title)
            parts.push(title);
        if (this._bool('show-artist', true) && artist)
            parts.push(artist);
        if (this._bool('show-album', false) && album)
            parts.push(album);
        let text = hasTrack ? parts.join(this._str('separator', ' · ')) : '';
        const maxW = this._int('max-text-width', 300);
        this._label.style = maxW > 0 ? `max-width: ${maxW}px;` : '';
        this._label.text = text;
        this._label.visible = hasTrack && !!text;
        this.visible = hasTrack || !this._bool('hide-when-idle', false);

        const iconType = this._enum('icon-type', ICON_TYPES, 'album-art');
        this._icon.visible = iconType !== 'none';
        if (iconType === 'album-art') {
            this._setArt(hasTrack ? artUrl : '');
            if (!this._hasArt) {
                this._icon.set_gicon(null);
                this._icon.icon_name = status === 'Playing'
                    ? 'media-playback-pause-symbolic'
                    : 'media-playback-start-symbolic';
            }
        } else if (iconType === 'app-icon') {
            if (this._appIcon)
                this._icon.set_gicon(this._appIcon);
            else
                this._icon.icon_name = 'media-playback-start-symbolic';
        } else if (iconType === 'playing-status') {
            this._icon.set_gicon(null);
            this._icon.icon_name = status === 'Playing'
                ? 'media-playback-pause-symbolic'
                : 'media-playback-start-symbolic';
        }
        if (iconType !== 'album-art') {
            // volta pra capa reaplica mesmo com a mesma URL
            this._artUrl = null;
            this._hasArt = false;
        }

        if (this._menuTitle) {
            this._menuTitle.text = hasTrack ? (title || 'Nada tocando') : 'Nada tocando';
            this._menuArtist.text = hasTrack ? (artist || album || '') : 'Busque e toque';
            this._setMenuCover(hasTrack ? artUrl : '');
            this._menuPlayIcon.icon_name = status === 'Playing'
                ? 'media-playback-pause-symbolic' : 'media-playback-start-symbolic';
            this._menuPlayBtn.accessible_name = status === 'Playing' ? 'Pausar' : 'Tocar';
            const len = meta['mpris:length'] ?? 0;
            const pos = this._props.Position ?? 0;
            this._menuDur.text = this._fmtUs(len);
            const ratio = len > 0 ? Math.min(1, Math.max(0, pos / len)) : 0;
            if (this._seek.sync(ratio))
                this._menuTime.text = this._fmtUs(pos);

            this._menuTextBtn.reactive = !hasTrack;
            this._menuTextBtn.can_focus = !hasTrack;
            const canSeek = hasTrack && len > 0 && this._props.CanSeek !== false;
            this._setEnabled(this._seek.slider, canSeek);
            this._menuTimes.opacity = canSeek ? 255 : 102;
            this._setEnabled(this._prevBtn, this._props.CanGoPrevious ?? hasTrack);
            this._setEnabled(this._nextBtn, this._props.CanGoNext ?? hasTrack);
            this._setEnabled(this._menuPlayBtn, this._props.CanPlay ?? hasTrack);

            this._setToggle(this._shuffleBtn, !!this._props.Shuffle);
            const loop = this._props.LoopStatus ?? 'None';
            this._repeatIcon.icon_name = loop === 'Track'
                ? 'media-playlist-repeat-song-symbolic'
                : 'media-playlist-repeat-symbolic';
            this._setToggle(this._repeatBtn, loop !== 'None');
            this._repeatBtn.accessible_name = REPEAT_NAMES[loop] ?? 'Repetir';

            const vol = this._props.Volume ?? 0;
            if (this._vol.sync(vol))
                this._volLabel.text = `${Math.round(vol * 100)}%`;
            this._muteBtn.accessible_name = vol <= 0 ? 'Restaurar som' : 'Silenciar';
            this._volIcon.icon_name = vol <= 0 ? 'audio-volume-muted-symbolic'
                : vol < 0.34 ? 'audio-volume-low-symbolic'
                : vol < 0.67 ? 'audio-volume-medium-symbolic'
                : 'audio-volume-high-symbolic';

            // curtir não existe no MPRIS: estado vem do IPC, só na troca de faixa
            // (o daemon publica o id em mpris:trackid, não em xesam:url)
            const vid = (meta['mpris:trackid'] ?? '')
                .match(/^\/dev\/yan\/ytmtray\/([\w-]{11})$/)?.[1] ?? null;
            this._setEnabled(this._likeBtn, hasTrack && !!vid);
            this._setEnabled(this._moreBtn, hasTrack && !!vid);
            if (this._plFor && this._plFor !== vid)
                this._closePlaylists();
            if (vid !== this._likedFor) {
                this._likedFor = vid;
                this._liked = false;
                this._applyLikeStyle();
                if (vid) {
                    this._ipcCall('is_liked', [vid], (res, err) => {
                        if (!err && this._likedFor === vid) {
                            this._liked = !!res;
                            this._applyLikeStyle();
                        }
                    });
                }
            }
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
        this._cancelWantPopup();
        if (this._appWatchId) {
            Gio.bus_unwatch_name(this._appWatchId);
            this._appWatchId = 0;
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
        if (this._seekTimer) {
            GLib.source_remove(this._seekTimer);
            this._seekTimer = 0;
        }
        this._polling = false;
        super.destroy();
    }
});

export default class YtmTrayExtension extends Extension {
    enable() {
        this._settings = this.getSettings();
        this._addIndicator();
        // aqui, e não no indicador, que é recriado ao mudar de posição
        this._service = Gio.DBusExportedObject.wrapJSObject(PANEL_XML, {
            ShowCompact: () => this._indicator?.menu.open(),
        });
        this._service.export(Gio.DBus.session, PANEL_PATH);
        this._ownerId = Gio.bus_own_name_on_connection(
            Gio.DBus.session, PANEL, Gio.BusNameOwnerFlags.NONE, null, null);
        this._settingsChangedId = this._settings.connect('changed', (_s, key) => {
            if (key === 'panel-position' || key === 'panel-index' || key === '') {
                this._addIndicator();
            } else {
                this._indicator?.applySettings();
            }
        });
    }

    _addIndicator() {
        this._indicator?.destroy();
        this._indicator = new YtmIndicator(this._settings, this);
        const pos = PANEL_POSITIONS[this._settings.get_enum('panel-position')] ?? 'left';
        const idx = this._settings.get_int('panel-index');
        Main.panel.addToStatusArea(this.uuid, this._indicator, idx, pos);
    }

    disable() {
        if (this._ownerId) {
            Gio.bus_unown_name(this._ownerId);
            this._ownerId = 0;
        }
        this._service?.unexport();
        this._service = null;
        if (this._settings && this._settingsChangedId) {
            this._settings.disconnect(this._settingsChangedId);
            this._settingsChangedId = 0;
        }
        this._indicator?.destroy();
        this._indicator = null;
    }
}
