"""Constantes, CSS e utilidades compartilhadas pelo popup."""

from __future__ import annotations

import hashlib
import os
import re
import types
import unicodedata
from collections import OrderedDict
from functools import lru_cache

from gi.repository import GdkPixbuf, Gtk

from ..backend import CONFIG_DIR

POPUP_W, POPUP_H = 360, 574
# raio único do card (px lógicos): usado no CSS e convertido pro BMS em popup.py
POPUP_RADIUS = 16
STATE_FILE = os.path.join(CONFIG_DIR, "state.json")
TABS = ("search", "queue", "library")

CSS = """
/* base do card: raio/borda moram só aqui; estados abaixo sobrescrevem só o fundo */
.popup-card {
  background: @theme_bg_color;
  border-radius: __POPUP_RADIUS__px;
  border: 1px solid alpha(@borders, 0.55);
}
/* Blur my Shell ativo: janela transparente; o card recebe o mesmo tint dos
 * popups do shell (.bms-popup-background-dark/light da extensão), sobre o blur */
.popup-window-transparent { background: transparent; }
/* modo economia de energia: sem blur atrás, o card fica sólido com o tom dos
 * popups do shell; a janela continua transparente para os cantos arredondados
 * não virarem um retângulo */
.popup-card.popup-card-opaque {
  background: #36363a;
}
.popup-card-blur {
  background: rgba(30, 30, 33, 0.5);
  border-color: rgba(255, 255, 255, 0.06);
}
.popup-card-blur.popup-card-blur-light {
  background: rgba(255, 255, 255, 0.65);
  border-color: rgba(0, 0, 0, 0.1);
}
.cover {
  border-radius: 8px;
  background: alpha(@theme_fg_color, 0.08);
  box-shadow: 0 2px 6px rgba(0,0,0,0.35);
}
/* barra de progresso do player: a linha já tem os tempos nas pontas */
scale.player-seek trough {
  /* o padrão do tema é quase da cor do card: a trilha some e a barra parece
     começar onde está o preenchimento */
  background-color: alpha(@theme_fg_color, 0.16);
  min-height: 4px;
  border-radius: 2px;
}
scale.player-seek {
  /* área de clique mais alta que a trilha */
  min-height: 24px;
  padding: 0;
}
scale.player-seek slider {
  min-height: 16px;
  min-width: 16px;
}
/* knob só aparece no hover/arraste */
scale slider {
  opacity: 0;
  transition: opacity 120ms ease;
}
scale:hover slider,
scale:active slider {
  opacity: 1;
}
/* foco da busca: 1px de acento em vez do anel grosso */
searchentry:focus-within {
  outline: none;
  box-shadow: none;
}
searchentry entry:focus,
searchentry entry:focus-within {
  outline: 0 solid transparent;
  box-shadow: inset 0 0 0 1px alpha(@accent_bg_color, 0.75);
}
/* foco do teclado: anel neutro, visível também sobre o laranja */
button:focus-visible,
row:focus:focus-visible {  /* :focus: só a linha, não quando o foco é um botão dela */
  outline: 2px solid alpha(@theme_fg_color, 0.8);
  outline-offset: -2px;
}
.play-btn:focus-visible {
  outline-color: @accent_fg_color;
  outline-offset: -4px;
}
/* na barra, o foco mostra o knob, que fora do hover fica escondido */
scale:focus-visible slider {
  opacity: 1;
  outline: 2px solid alpha(@theme_fg_color, 0.8);
  outline-offset: 0;
}
.now-title { font-weight: 700; }
.play-btn {
  background-color: @accent_bg_color;
  background-image: none;
  color: @accent_fg_color;
  border-color: transparent;
  box-shadow: none;
}
.play-btn:hover { background-color: shade(@accent_bg_color, 1.1); }
.play-btn:active { background-color: shade(@accent_bg_color, 0.9); }
.play-btn:disabled {
  background-color: alpha(@theme_fg_color, 0.08);
  color: alpha(@theme_fg_color, 0.4);
}
.song-title { font-weight: 500; }
/* botões de ícone do cabeçalho: sem o padding largo do tema */
.now-action {
  min-width: 0;
  min-height: 0;
  padding: 2px;
}
.dim { opacity: 0.62; }
.chip {
  padding: 2px 9px;
  min-height: 22px;
  background: alpha(@theme_fg_color, 0.08);
  border-color: alpha(@borders, 0.6);
}
.chip:checked {
  background: alpha(@accent_bg_color, 0.20);
  color: @accent_color;
  border-color: transparent;
}
.accent { color: @accent_color; }
.playing-title { color: @accent_color; }
.eq { color: @accent_color; animation: eqpulse 800ms ease-in-out infinite alternate; }
@keyframes eqpulse { from { opacity: 0.35; } to { opacity: 1; } }
.duration { opacity: 0.55; }
/* a duração dá lugar à ação da linha, no mesmo espaço */
.row-swap button { opacity: 0; transition: opacity 120ms ease; }
.row-swap .duration { transition: opacity 120ms ease; }
row:hover .row-swap button,
row:focus-visible .row-swap button,
.row-swap:focus-within button { opacity: 1; }
row:hover .row-swap .duration,
row:focus-visible .row-swap .duration,
.row-swap:focus-within .duration { opacity: 0; }
/* um só estilo de lista (ListBox e ListView) */
list.boxed-list,
listview.track-list {
  background: alpha(@theme_fg_color, 0.04);
  border-radius: 12px;
  border: 1px solid alpha(@borders, 0.4);
  box-shadow: none;
}
list.boxed-list > row,
listview.track-list > row {
  background: transparent;
  border-bottom: 1px solid alpha(@borders, 0.25);
  padding: 0;
}
list.boxed-list > row:last-child,
listview.track-list > row:last-child {
  border-bottom: none;
}
list.boxed-list > row.activatable:hover,
listview.track-list > row:hover {
  background: alpha(@theme_fg_color, 0.05);
}
.track-row { padding: 6px 6px 6px 8px; }
.track-row.playing { background: alpha(@accent_bg_color, 0.14); }
/* tela sem itens: sem o cartão vazio em volta */
list.boxed-list.status-list { background: transparent; border-color: transparent; }
.status-title { font-weight: 700; }
.menu-title { font-weight: 700; }
/* som sobre a capa da faixa atual */
.cover-playing { background: rgba(0, 0, 0, 0.5); color: #ffffff; }
/* onde a faixa arrastada vai cair */
row.drop-before { box-shadow: inset 0 2px 0 0 @accent_bg_color; }
row.drop-after { box-shadow: inset 0 -2px 0 0 @accent_bg_color; }
.popup-tabs > button {
  min-width: 0;
  padding-left: 10px;
  padding-right: 10px;
}
/* neutra: o laranja sólido fica para o play */
.popup-tabs .tab-active {
  background-color: alpha(@theme_fg_color, 0.18);
  background-image: none;
  color: @theme_fg_color;
  border-color: transparent;
  box-shadow: none;
}
.toggle-accent:checked,
button.toggle-accent.accent,
menubutton.toggle-accent.accent > button {
  color: @accent_color;
  background: alpha(@accent_bg_color, 0.14);
}
.like-btn { opacity: 0.55; }
/* apagado sem faixa: a opacidade do tema já basta */
.like-btn:disabled { opacity: 1; }
.like-btn:checked { opacity: 1; color: @accent_color; }
scrolledwindow {
  border-radius: 12px;
}
.dragging { opacity: 0.5; }
"""

CSS = CSS.replace("__POPUP_RADIUS__", str(POPUP_RADIUS))



def _fmt(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60}:{seconds % 60:02d}"


_TECH_ERROR = re.compile(r"\b\w*(?:error|exception)\b|traceback", re.IGNORECASE)
_ERROR_FALLBACK = "Não consegui concluir a ação"


def _friendly_error(msg: str) -> str:
    """Evita vazar nome de exceção/traceback cru no subtítulo do player."""
    msg = (msg or "").strip()
    if not msg or _TECH_ERROR.search(msg):
        return _ERROR_FALLBACK
    return msg


def _a11y_label(widget, text: str):
    """Nome lido pelo leitor de tela, para o que não tem texto nem dica."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])


def _plural(n, singular: str) -> str:
    """'1 faixa', '2 faixas'; aceita o número já formatado pela API."""
    return f"{n} {singular}" if str(n) == "1" else f"{n} {singular}s"


@lru_cache(maxsize=8192)
def _norm(text):
    """case/accent-insensitive para o filtro em memória."""
    text = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def _click(widget, cb):
    """Gtk.ListBoxRow só emite 'activate' em Enter/duplo clique.

    Bound method vai por get_widget(): capturar o método fecharia um ciclo
    widget->gesto->closure->método que o gc do Python não alcança (vaza a
    linha quando ela é descartada, mesmo fora da árvore).
    """
    gesture = Gtk.GestureClick()
    gesture.set_button(1)
    if isinstance(cb, types.MethodType):
        name = cb.__func__.__name__

        def released(g, *_):
            w = g.get_widget()
            fn = getattr(w, name, None) if w is not None else None
            if fn is not None:
                fn()
    else:
        def released(*_):
            cb()
    gesture.connect("released", released)
    widget.add_controller(gesture)


_PIXBUF_CACHE: OrderedDict[tuple[bytes, int], GdkPixbuf.Pixbuf] = OrderedDict()
_PIXBUF_CACHE_MAX = 512


def _square_cover(data: bytes, size: int = 64):
    """Corta no centro e escala para size×size: capa sempre igual no popup."""
    key = (hashlib.blake2b(data, digest_size=16).digest(), size)
    hit = _PIXBUF_CACHE.get(key)
    if hit is not None:
        _PIXBUF_CACHE.move_to_end(key)
        return hit
    loader = GdkPixbuf.PixbufLoader()
    loader.write(data)
    loader.close()
    src = loader.get_pixbuf()
    w, h = src.get_width(), src.get_height()
    side = min(w, h)
    src = src.new_subpixbuf((w - side) // 2, (h - side) // 2, side, side)
    out = src.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
    _PIXBUF_CACHE[key] = out
    if len(_PIXBUF_CACHE) > _PIXBUF_CACHE_MAX:
        _PIXBUF_CACHE.popitem(last=False)
    return out

