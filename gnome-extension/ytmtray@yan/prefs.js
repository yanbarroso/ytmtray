// Preferências do indicador ytmtray (engrenagem nas extensões do GNOME).

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences, gettext as _} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

export default class YtmTrayPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();

        const page = new Adw.PreferencesPage({
            title: _('Geral'),
            icon_name: 'media-playback-start-symbolic',
        });
        window.add(page);

        // ---------- Posição ----------
        const posGroup = new Adw.PreferencesGroup({
            title: _('Posição'),
            description: _('Onde o indicador fica na barra superior'),
        });
        page.add(posGroup);
        posGroup.add(this._makeComboRow(settings, 'panel-position', _('Seção do painel'),
            _('Em que área da barra superior o indicador fica'),
            this._makeStringList([_('Esquerda'), _('Centro'), _('Direita')])));
        posGroup.add(this._makeSpinRow(settings, 'panel-index',
            _('Índice na seção'), _('Ordem dentro da seção (0 é o primeiro)'), 0, 20, 1));
        posGroup.add(this._makeSwitchRow(settings, 'hide-when-idle',
            _('Ocultar sem faixa'), _('Esconder o indicador inteiro quando nada está tocando')));

        // ---------- Aparência ----------
        const iconGroup = new Adw.PreferencesGroup({title: _('Ícone')});
        page.add(iconGroup);
        iconGroup.add(this._makeComboRow(settings, 'icon-type', _('Fonte do ícone'),
            _('Capa do álbum, símbolo de reprodução, ícone do app ou nenhum'),
            this._makeStringList([
                _('Capa do álbum'), _('Status de reprodução'),
                _('Ícone do app'), _('Nenhum'),
            ])));
        iconGroup.add(this._makeSpinRow(settings, 'icon-size',
            _('Tamanho do ícone'), _('Tamanho em pixels'), 8, 64, 1));
        iconGroup.add(this._makeSpinRow(settings, 'icon-spacing',
            _('Espaço ícone–texto'), _('Espaço em pixels entre o ícone e o texto'), 0, 32, 1));

        // ---------- Texto ----------
        const labelGroup = new Adw.PreferencesGroup({title: _('Texto')});
        page.add(labelGroup);
        labelGroup.add(this._makeSwitchRow(settings, 'show-title', _('Mostrar título')));
        labelGroup.add(this._makeSwitchRow(settings, 'show-artist', _('Mostrar artista')));
        labelGroup.add(this._makeSwitchRow(settings, 'show-album', _('Mostrar álbum')));
        labelGroup.add(this._makeEntryRow(settings, 'separator', _('Separador')));
        labelGroup.add(this._makeSpinRow(settings, 'max-text-width',
            _('Largura máxima do texto'), _('Largura máxima em pixels (0 = sem limite)'), 0, 1000, 10));

        // ---------- Cliques e rolagem ----------
        const clickGroup = new Adw.PreferencesGroup({
            title: _('Cliques e rolagem'),
            description: _('O que cada gesto no indicador faz'),
        });
        page.add(clickGroup);
        const actions = this._makeStringList([
            _('Abrir popup'), _('Tocar / pausar'), _('Próxima faixa'),
            _('Faixa anterior'), _('Aumentar volume'), _('Diminuir volume'), _('Nada'),
            _('Abrir menu compacto'),
        ]);
        clickGroup.add(this._makeComboRow(settings, 'left-click-action',
            _('Clique esquerdo'), null, actions));
        clickGroup.add(this._makeComboRow(settings, 'middle-click-action',
            _('Clique do meio'), null, actions));
        clickGroup.add(this._makeComboRow(settings, 'scroll-up-action',
            _('Rolar para cima'), null, actions));
        clickGroup.add(this._makeComboRow(settings, 'scroll-down-action',
            _('Rolar para baixo'), null, actions));
        clickGroup.add(this._makeSpinRow(settings, 'scroll-step',
            _('Passo do volume'), _('Porcentagem por dente do scroll'), 1, 25, 1));
        clickGroup.add(this._makeSwitchRow(settings, 'show-osd',
            _('Mostrar OSD de volume'), _('Mostrar o OSD ao mudar o volume rolando')));

        // ---------- Popup e menu ----------
        const popupGroup = new Adw.PreferencesGroup({title: _('Popup e menu')});
        page.add(popupGroup);
        popupGroup.add(this._makeSwitchRow(settings, 'place-popup-below-indicator',
            _('Popup abaixo do ícone'),
            _('Posicionar o popup do player logo abaixo do indicador')));
        popupGroup.add(this._makeSwitchRow(settings, 'show-next-previous',
            _('Próxima/Anterior no menu'), null));
        popupGroup.add(this._makeSwitchRow(settings, 'show-quit-item',
            _('“Sair do ytmtray” no menu'), null));
    }

    _makeStringList(labels) {
        const model = new Gtk.StringList();
        for (const label of labels)
            model.append(label);
        return model;
    }

    _makeSpinRow(settings, key, title, subtitle, lower, upper, step) {
        const row = new Adw.SpinRow({
            title,
            subtitle: subtitle ?? '',
            adjustment: new Gtk.Adjustment({
                lower, upper, step_increment: step,
                value: settings.get_int(key),
            }),
        });
        row.connect('notify::value', () => settings.set_int(key, row.value));
        return row;
    }

    _makeSwitchRow(settings, key, title, subtitle = null) {
        const row = new Adw.SwitchRow({title, subtitle: subtitle ?? ''});
        settings.bind(key, row, 'active', Gio.SettingsBindFlags.DEFAULT);
        return row;
    }

    _makeEntryRow(settings, key, title) {
        const row = new Adw.EntryRow({title});
        settings.bind(key, row, 'text', Gio.SettingsBindFlags.DEFAULT);
        return row;
    }

    _makeComboRow(settings, key, title, subtitle, model) {
        const row = new Adw.ComboRow({
            title, subtitle: subtitle ?? '', model,
            selected: settings.get_enum(key),
        });
        row.connect('notify::selected', () => settings.set_enum(key, row.selected));
        return row;
    }
}
