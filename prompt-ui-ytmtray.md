# Tarefa: corrigir e refinar o player compacto do ytmtray (GNOME Shell 50)

Projeto: `/home/souza/projects/pessoal/ytmtray`

Edite somente:

- `gnome-extension/ytmtray@yan/extension.js`
- `gnome-extension/ytmtray@yan/stylesheet.css`

Não toque no popup GTK (`ytmtray/ui/*`, `style.css`), no daemon, nas preferências nem no indicador do painel.
Os dois arquivos já têm mudanças não commitadas. Preserve-as: nada de `git checkout`, `restore` ou `stash`. Não faça commit.

Os números de linha são de 2026-12-30. Localize pelo nome do símbolo se mudarem.

## Parte 1: bugs

### 1.1 Barras de volume e de progresso

Onde: `_buildCompactSection()` (`_seekTrack` ~464-477, `_volTrack` ~521-533), `_attachBarDrag()` (~345) e `_render()` (~941 e ~951).

Problemas:

- O preenchimento fica centralizado no trilho. Em 70%, sobra o mesmo vão dos dois lados. A barra de progresso usa a mesma construção.
- O trilho de progresso é esticado até 324px, mas o preenchimento é calculado sobre 300. Ele nunca chega ao fim.
- A área de clique tem só 4px de altura, e não há indicador de posição.
- O arraste não captura o ponteiro. Soltar fora do trilho deixa `dragging` preso em `true`.
- O poll de 500ms redesenha a barra durante o arraste, e ela pula para trás.
- O progresso envia vários `Seek` relativos durante o arraste, todos calculados com um `Position` possivelmente antigo. Os deslocamentos podem se somar e errar o ponto final.
- `lastSeek` nunca é limpo. Clicar de novo no mesmo ponto não faz seek.

Correção: troque as duas barras pelo `Slider` nativo do Shell e apague `_attachBarDrag`, `_seekFill`, `_seekTrack`, `_volFill`, `_volTrack` e `lastSeek`.

```js
import {Slider} from 'resource:///org/gnome/shell/ui/slider.js';
```

Crie um helper único para os dois:

```js
// Slider nativo: onPreview roda a cada mudança do usuário, onCommit só ao concluir
_makeSlider(name, onPreview, onCommit) {
    const slider = new Slider(0);
    slider.add_style_class_name('ytm-slider');
    slider.accessible_name = name;
    slider.y_align = Clutter.ActorAlign.CENTER;
    const state = {slider, dragging: false, syncing: false};
    slider.connect('drag-begin', () => { state.dragging = true; });
    slider.connect('drag-end', () => {
        state.dragging = false;
        onCommit(slider.value);
    });
    slider.connect('notify::value', () => {
        if (state.syncing)
            return;
        onPreview(slider.value);
        if (!state.dragging)
            onCommit(slider.value);  // teclado e scroll
    });
    state.sync = value => {
        if (state.dragging)
            return;
        state.syncing = true;
        slider.value = value;
        state.syncing = false;
    };
    return state;
}
```

- Progresso: `onPreview` atualiza só `_menuTime` com `ratio * mpris:length`. `onCommit` chama `_seekTo(ratio)`.
- Volume: `onPreview` atualiza só `_volLabel`. `onCommit` chama `_applyVolume(ratio)`.
- Em `_render()`, use `this._seek.sync(ratio)` e `this._vol.sync(vol)`. Durante o arraste, também não sobrescreva `_menuTime` nem `_volLabel`.
- Não fixe largura: o `Slider` já tem `x_expand: true`. O volume passa a ocupar a linha toda (hoje sobram 40px à direita).

### 1.2 Botões ovais

Onde: laço `for (const b of [prev, play, ...])` e botões de `controls` (~479-512).

O CSS pede 40×40, mas a linha estica todos até 48px, a altura do play.
Defina `y_align: Clutter.ActorAlign.CENTER` e `x_align: Clutter.ActorAlign.CENTER` no `St.Button`, dentro de `_menuIconButton()`. Os botões devem ficar circulares.

### 1.3 Capa colada no texto

Onde: `_setMenuCover()` (~412).

A atribuição a `_menuCoverBin.style` apaga o `margin-right: 10px` definido na criação.
Mova tamanho, raio, margem e fundo para uma classe `.ytm-cover`. Deixe inline só o `background-image`. Margem direita: 12px.

## Parte 2: hierarquia visual

### 2.1 Play é a ação principal

Hoje o laranja sólido está no aleatório ativo, que chama mais atenção que o play.

- Play: 48px, fundo `#e95420`, ícone branco.
- Aleatório, repetir e curtir ativos: fundo `rgba(233, 84, 32, 0.20)` e ícone `#ff7a4d`.
- Inativos: mantenha o fundo atual `rgba(255, 255, 255, 0.08)`.

### 2.2 Curtir vai para o cabeçalho

Curtir é ação sobre a faixa, não controle de reprodução.
Mova `_likeBtn` para `top`, entre os textos e o botão expandir.

- Curtir e expandir: 32×32, ícone 18, 4px entre eles.
- Ordem dos controles: aleatório, anterior, play, próxima, repetir. O play fica no centro exato.
- Espaço entre os controles: 12px.
- Título e artista continuam com reticências e não podem empurrar os botões.

### 2.3 Tempos abaixo da barra

Ordem vertical: cabeçalho, barra de progresso, tempos, controles, volume.
Tempo atual à esquerda e duração à direita, com 4px entre a barra e os tempos.

### 2.4 Capa vazia

Sem capa, mostre um quadrado 64×64 com raio 8px, fundo `rgba(255, 255, 255, 0.08)` e a nota musical em `rgba(255, 255, 255, 0.65)`.
Com capa, use `background-size: cover`.

## Parte 3: estados e interação

### 3.1 Nada tocando

Hoje todos os controles parecem ativos, e curtir ignora o clique sem avisar.
Em `_render()`, crie um helper `_setEnabled(actor, on)` que ajuste `reactive`, `can_focus` e `opacity` (255 ou 102).

- Sem faixa: desabilite progresso, tempos e curtir.
- Anterior: siga `CanGoPrevious`. Próxima: `CanGoNext`. Progresso: `CanSeek` e duração maior que zero. Todos vêm em `this._props`.
- Aleatório, repetir e volume continuam ativos, pois são preferências.
- Play: siga `CanPlay`. Antes, confira o que `can_play()` retorna em `ytmtray/mpris.py` sem faixa.
- Torne o bloco "Nada tocando / Busque e toque" clicável só sem faixa. O clique fecha o menu e chama `this._doAction('open-popup')`, como o botão expandir.

### 3.2 Mudo no ícone de volume

Troque `_volIcon` solto por um botão plano de 32×32 que contenha o ícone.
O clique guarda o volume atual e aplica 0. Novo clique restaura o valor guardado, ou 0.7 se não houver.

### 3.3 Hover, clique e foco

Adicione estados `:hover`, `:active` e `:focus` a todos os botões, inclusive play e botões ativos.
O `:hover` genérico não pode apagar o laranja.
Defina `can_focus: true` e use contorno visível no foco: `box-shadow: inset 0 0 0 2px rgba(255, 255, 255, 0.7)`.

### 3.4 Nomes acessíveis

`_menuIconButton()` passa a receber um nome e a definir `accessible_name`:
Aleatório, Faixa anterior, Tocar/Pausar, Próxima faixa, Repetir, Curtir/Descurtir, Abrir player completo, Silenciar/Restaurar som.
Atualize os nomes que dependem do estado em `_render()` e `_applyLikeStyle()`.

## CSS de referência

Remova `.ytm-seek-track` e `.ytm-seek-fill`. Mantenha `.ytmtray-label`.

```css
.ytm-slider {
  color: #ffffff;
  height: 20px;
  -barlevel-height: 4px;
  -barlevel-background-color: rgba(255, 255, 255, 0.25);
  -barlevel-active-background-color: #e95420;
  -slider-handle-radius: 6px;
}

.ytm-cover {
  width: 64px;
  height: 64px;
  margin-right: 12px;
  border-radius: 8px;
  background-color: rgba(255, 255, 255, 0.08);
  background-size: cover;
  color: rgba(255, 255, 255, 0.65);
}

.ytm-flat-btn {
  width: 32px;
  height: 32px;
  border-radius: 16px;
  color: #ffffff;
}

.ytm-on {
  background-color: rgba(233, 84, 32, 0.20);
  color: #ff7a4d;
}

.ytm-on:hover {
  background-color: rgba(233, 84, 32, 0.32);
}

.ytm-play-btn {
  width: 48px;
  height: 48px;
  border-radius: 24px;
  background-color: #e95420;
}

.ytm-play-btn:hover {
  background-color: #f0693a;
}
```

`.ytm-on` e `.ytm-play-btn` precisam vir depois de `.ytm-menu-btn` e `.ytm-flat-btn` para vencer a cascata.
`.ytm-vol-label`: largura 36px, alinhada à direita, com `y_align` centralizado.

## Limites

- Mantenha a largura útil de 324px, a paleta escura, o MPRIS, o IPC de curtir e o poll de 500ms.
- Não adicione dependências.
- Preserve os comentários existentes que continuarem válidos.
- Preserve a limpeza em `destroy()`. Todo timer novo deve ser removido ali.

## Critérios de aceite

1. Volume em 0%, 50%, 70% e 100%: o preenchimento começa na esquerda e termina na posição correta.
2. No fim da faixa, a barra de progresso chega ao fim do trilho.
3. Ao arrastar, a barra não pula. Soltar fora dela encerra o arraste e envia um único `Seek`.
4. Clicar duas vezes no mesmo ponto faz seek nas duas vezes.
5. Todos os botões são circulares, e o play está no centro horizontal.
6. Título longo termina em reticências, sem deslocar curtir e expandir.
7. Sem faixa, os controles sem função ficam apagados e não recebem clique.
8. Tab percorre todos os controles habilitados com foco visível. As setas alteram os sliders.
9. Mudo e restauração preservam o volume anterior.

## Validação

- O Shell guarda o módulo em cache. É preciso logout/login para carregar o novo `extension.js`. Peça isso ao usuário e não encerre a sessão por conta própria.
- Depois do login, confira os erros: `journalctl --user -b -g ytmtray`.
- Diga claramente quais critérios foram verificados e quais dependem de teste visual do usuário.
