# Plano: popup expandido do ytmtray e os dois bugs da extensão

> **Situação em 2026-12-30:** Partes 1, 2 e 3 aplicadas (resultado do cabeçalho em `etapa-3-cabecalho.png`). Etapa 4 aplicada: itens 2.1, 4.1 e 4.2 (resultado em `etapa-4-fila-e-cores.png`). Etapa 5 aplicada: itens 4.3 a 4.7 (resultado em `etapa-5-abas.png`). Etapa 6 aplicada: item 4.8 e comparativo com as capturas originais (`comparativo-1.png` a `comparativo-3.png`). Plano concluído; resta só a seção "Para depois".

Base: branch `feat/compact-player-ui`, 2026-12-30. Localize pelo nome do símbolo se as linhas mudarem.
Há mudanças não commitadas no repositório. Preserve-as: nada de `checkout`, `restore` ou `stash`. Não faça commit sem pedido.

As capturas usam a interface real com faixas fictícias, num ambiente isolado e sem o Blur my Shell. Nas capturas 08, 11, 15 e 18, a segunda linha aparece em hover porque o ponteiro estava sobre ela.

| Folha | Conteúdo |
|---|---|
| [folha-1.png](folha-1.png) | Buscar: vazio, músicas, hover, menu da faixa, artistas, álbuns |
| [folha-2.png](folha-2.png) | Buscar: playlists, detalhe de artista, carregando, sem resultado. Fila e hover da fila |
| [folha-3.png](folha-3.png) | Fila vazia. Playlists: lista, detalhe, filtro, sem login. Erro no player |

Imagens individuais em [capturas/](capturas/).

## Parte 1: bugs da extensão

Arquivo: `gnome-extension/ytmtray@yan/extension.js`.

### 1.1 Compacto muda de lugar ao trocar de faixa (reproduzido)

Causa: o menu é alinhado ao **centro** do item do painel, e a largura do item segue o título (`max-text-width` está em 0, sem limite).
Além disso, a posição é recalculada com a largura **anterior** à troca. Por isso o deslocamento parece aleatório.

| Título | Largura do item | X do menu hoje | X com a correção |
|---|---|---|---|
| Longo (ao abrir) | 356 | 250 | 75 |
| "Mar" | 140 | 250 | 75 |
| Médio | 257 | 142 | 75 |
| Longo | 356 | 200 | 75 |
| "Mar" | 140 | 250 | 75 |

Correção: ancorar na borda fixa do item com `this.menu.setSourceAlignment(...)`, depois de criar o menu e sempre que `panel-position` mudar.

- `left`: `0`. O menu também fica alinhado ao popup do app, que já usa a borda esquerda.
- `right`: `1`, com o alinhamento da seta (`_arrowAlignment`) também em `1`.
- `center`: mantenha `0.5`. O centro do item não se move.

Só a posição `left`, a que está em uso, foi testada.

### 1.2 Compacto e expandido abertos juntos (reproduzido)

Captura: [bug-dois-menus.png](bug-dois-menus.png), primeiro quadro.

Causa: o app encerra ao ser escondido, então cada abertura leva cerca de 1 segundo.
Se o compacto estiver aberto quando a janela aparece, ele retém o foco. O popup nunca fica ativo, `_was_active` continua `False`, e a regra de fechar ao perder o foco não dispara.

Correção em `_prepareAndPlace(win)`:

1. Se `this.menu.isOpen`, chame `this.menu.close()`.
2. Depois de posicionar, chame `win.activate(global.get_current_time())`.

No sentido contrário, abrir o compacto já fecha o popup, desde que ele tenha recebido foco. Garanta a regra também no código: em `open-state-changed` com `open === true`, se `_findPopupWindow()` existir, feche o popup.

O deslocamento permanente relatado ao abrir os dois não apareceu isoladamente no teste. A causa provável é a 1.1. Confirme no uso real depois das duas correções.

## Parte 2: bugs do popup

### 2.0 Repetir faixa é desligado sozinho (reproduzido)

Teste com mpv real e áudio local: `one` e `all` repetem corretamente no fim da faixa. O defeito é o modo ser apagado antes disso.

Causa: `popup.py::_load_state()` roda a cada abertura do popup e chama `backend.set_repeat()` com o valor de `state.json`. Esse arquivo só é gravado pelo popup, então ignora o que foi escolhido no compacto. Ligar repetir no compacto e abrir o expandido volta o modo para `off`. O aleatório tem o mesmo problema.

Correção:

1. O daemon passa a ser o dono de `repeat` e `shuffle`: restaura uma vez ao iniciar e grava a cada mudança, venha do popup, do IPC ou do MPRIS.
2. `Popup._load_state()` restaura só `last_tab`. Os botões leem o estado atual do backend.
3. Um único processo grava cada arquivo. Use `player-state.json` no daemon e aproveite uma vez os valores antigos de `state.json`.
4. `set_repeat()`, `cycle_repeat()` e `set_shuffle()` avisam o MPRIS, para o compacto refletir a mudança na hora.
5. `player.py::_tick()` também sincroniza o botão de repetir. Hoje só sincroniza o aleatório.

Deixe o modo claro no compacto: o primeiro clique liga a repetição da **fila**, e o segundo, a da **faixa**. Use `Repetir: fila` e `Repetir: esta faixa` no nome acessível e numa dica visível.

Risco a conferir no uso real: em `_retry_stream()`, a segunda falha de URL da mesma faixa pula para a próxima, e `_retried` só é limpo ao trocar a fila. Limpe a faixa de `_retried` quando ela terminar com `eof`.

### Demais bugs

| # | Problema | Onde | Correção |
|---|---|---|---|
| 2.1 | Título da Fila tem cerca de 40px: quatro botões invisíveis reservam o espaço (captura 11) | `queue.py::_actions`, `widgets.py::TrackRow` | Ver 4.2 |
| 2.2 | Busca vazia mostra um bloco cinza sem texto (01). `Digite para buscar` existe, mas nunca aparece | `search.py::_on_search_changed` e `__init__` | Mostrar o estado vazio ao iniciar e ao limpar |
| 2.3 | O destaque da faixa atual fica na faixa antiga em Buscar e nos detalhes (confirmado) | `popup.py::_on_queue_changed` só atualiza a Fila | Criar `refresh_playing()` em `SearchTab` e `PlaylistDetail`. Chamar em `queue-changed` e na troca de aba, sem reconstruir a lista |
| 2.4 | Enter numa linha não toca nem abre (confirmado) | `make_listbox()` e `Gtk.ListView` | Conectar `row-activated` no ListBox e `activate` no ListView. Manter um único disparo por clique |
| 2.5 | Fila longa abre no topo, longe da faixa atual (confirmado) | `queue.py::refresh` | Rolar até a atual ao mostrar a aba. Não rolar durante o uso |
| 2.6 | "1 faixas", "1 músicas" | `queue.py::_footer`, `playlist_detail.py`, `playlists.py`, `search.py` | Helper `_plural_faixas(n)` em `common.py` |
| 2.7 | Fila acima de 1 hora está certa, mas faixa acima de 1 hora vira `75:00` | `common.py::_fmt` | Usar `h:mm:ss` a partir de 3600 segundos |
| 2.8 | "Limpar fila" aparece com a fila vazia (13) | `queue.py` | Esconder o cabeçalho quando não houver faixas |

## Parte 3: cabeçalho do player

Onde: `player.py::PlayerBar`, em especial `set_expanded()`.

Hoje o popup abre sempre expandido, e `set_expanded(True)` esconde progresso, anterior, próxima, curtir e volume. Para pular uma faixa é preciso sair do popup.

Novo cabeçalho, em duas linhas:

1. Capa 48px, título e artista, curtir, anterior, play, próxima.
2. Tempo atual, barra de progresso, duração, tudo na mesma linha.

- Play: 38px, laranja sólido `@accent_bg_color`, como na extensão. Os demais: 32px, planos.
- Reaproveite `like_btn`, `prev`, `nxt`, `progress`, `time_lbl` e `dur_lbl`. Não crie cópias.
- Enviar `backend.seek()` só ao soltar a barra. Durante o arraste, atualizar apenas o tempo.
- Aleatório e repetir vão para o cabeçalho da Fila (4.2). Volume fica no compacto e no scroll do painel.
- Sem faixa: curtir, anterior, próxima e progresso desabilitados.
- Remova o que ficar sem uso: `compact_play`, `controls_box`, `vol_box`, `on_toggle_expand` e o modo recolhido, se nenhum teste ou chamada depender deles.

Altura:

- `popup.py::_card_chrome()` tem o valor fixo `40` do player antigo. Troque pela altura medida de `player_bar`.
- `POPUP_H`: de 520 para 560. O limite de 70% do monitor continua.

## Parte 4: abas

### 4.1 Hierarquia de cor

O laranja sólido hoje marca aba, filtro e foco ao mesmo tempo. Reserve-o para o play e para a ação principal dos estados vazios.

- Abas: largura total, três colunas iguais. Ativa com `alpha(@theme_fg_color, 0.18)`.
- Filtros (`.chip:checked`): fundo `alpha(@accent_bg_color, 0.20)`, texto `@accent_color`.
- Linha tocando: fundo `alpha(@accent_bg_color, 0.14)`, título em `@accent_color` e ícone de som sobre a capa.
- Listas: um só estilo para `boxed-list` e `track-list`, com o fundo do segundo e divisórias mais leves.
- Espaço entre capa e texto: 8px em `TrackRow` e `CollectionRow` (hoje 6 e 8).

### 4.2 Fila

- Cabeçalho: `3 de 12 · 48:42` à esquerda. Aleatório, repetir e limpar à direita, só com ícones.
- Linha: capa, título e artista, duração, `⋯`. Mova `Tocar a seguir`, `Subir`, `Descer` e `Remover` para o menu `⋯`.
- No hover, a duração dá lugar a um único botão de remover. Use um `Gtk.Stack` de largura fixa, para o título não mudar de tamanho.
- Arrastar continua. Mostre a linha de destino durante o arraste.
- Limpar: agir na hora e mostrar um aviso com `Desfazer`, restaurando fila e índice. Confira antes se o backend consegue restaurar sem reiniciar a faixa. Se não conseguir, peça confirmação.
  Conferido: `clear_queue()` descarrega a faixa no mpv, e restaurar reiniciaria a música. Ficou a confirmação.

### 4.3 Buscar

- Vazio: ícone, `O que você quer ouvir?` e `Digite para buscar no YouTube Music`.
- Sem resultado: repetir o termo e sugerir trocar o filtro.
- Artistas, álbuns e playlists: seta discreta à direita, porque a linha abre outra página.
- O botão `+` só aparece no hover, mas reserva espaço sempre. Use a mesma solução da Fila.
- Voltar do detalhe mantém busca, filtro e rolagem.

### 4.4 Playlists

- Linha: botão tocar ao lado do embaralhar.
- `Músicas curtidas`: ícone de coração quando não houver capa.
- Detalhe: botão `Tocar` com texto e embaralhar com ícone.
- Detalhe: faixas com capa de 40px, como nas outras listas. A `ListView` recicla linhas, então descarte a capa que chegar para uma linha já reutilizada.
- Ordem: um botão que abre menu com os critérios e `Inverter`, no lugar do seletor e do botão separados.
- Textos conforme o glossário: `faixas` no lugar de `músicas`, `Filtrar faixas…` no lugar de `Buscar na playlist…`.

### 4.5 Sem login

Hoje a mesma instrução aparece duas vezes, e o filtro continua ativo sobre uma lista vazia (17).
Use uma única tela centralizada: título, instrução curta e botão `Reautenticar`. Esconda o filtro.
Com lista em cache, mantenha a lista e mostre só o aviso no topo.

### 4.6 Menu da faixa

- `Adicionar à playlist` está desalinhado dos demais itens (04). Alinhe todos à esquerda.
- Ordem: fila, playlist, navegação, com separadores.
- Limite a altura da lista de playlists e permita rolagem.

### 4.7 Avisos

Erros e confirmações entram no lugar do artista, sem distinção visual (18). `Adicionado à playlist` passa pelo mesmo caminho de erro.
Use `Adw.ToastOverlay` em volta do conteúdo, com `show_message(texto)` e `show_error(texto)`. Mantenha `_friendly_error()`.

### 4.8 Acessibilidade

- Nome acessível em todo botão só com ícone.
- Foco visível em linhas, abas e botões.
- Ações escondidas precisam aparecer também com foco do teclado.

## Para depois: lembrar a última música

Pedido em 2026-12-30. Não implementado e fora das etapas abaixo.

- Salvar a última música ouvida e restaurá-la quando o daemon iniciar, inclusive após reiniciar o computador.
- O estado sem música ("Nada tocando") vira só fallback: primeira execução, arquivo ausente ou inválido.
- Onde: `backend.py::restore_player_state()` e `player-state.json`, que já guardam repetir e aleatório no daemon.
- Sugestão: restaurar pausada, sem tocar sozinha, e resolver o stream só no play.
- A decidir: salvar também a posição na faixa e a fila inteira, ou só a música.

## Ordem de execução

1. **Bugs da extensão** (Parte 1).
2. **Bugs do popup** (Parte 2, exceto 2.1).
3. **Cabeçalho do player** (Parte 3).
4. **Fila** (4.2, resolve 2.1) e hierarquia de cor (4.1).
5. **Buscar, Playlists, sem login, menu e avisos** (4.3 a 4.7).
6. **Acessibilidade** (4.8) e novas capturas para comparar.

Cada etapa termina com os testes passando e pode ser entregue sozinha.

## Limites

- Largura de 360px, `Esc`, `Ctrl+F`, blur e modo opaco continuam funcionando.
- `CSS` do usuário em `~/.config/ytmtray/style.css` continua com prioridade. Não renomeie `.popup-card`, `.now-title`, `.cover` nem `.dim`.
- Sem dependência nova. `Adw` já é usado pelo app.
- Não altere prefetch, cache de sessão nem paginação.

## Critérios de aceite

1. Trocar de faixa cinco vezes com o compacto aberto: o menu não se move.
2. Compacto e expandido nunca ficam visíveis juntos, inclusive ao abrir um enquanto o outro ainda carrega.
3. É possível pular, voltar, curtir e avançar a faixa sem sair do popup.
4. Na Fila, o título ocupa pelo menos 150px e não muda de largura no hover.
5. A faixa atual fica destacada em todas as listas logo após a troca.
6. Enter toca a faixa ou abre a coleção em todas as listas, uma única vez.
7. A Fila abre com a faixa atual visível.
8. Nenhuma tela mostra bloco vazio sem texto.
9. Só o play e a ação principal usam laranja sólido.
10. Ligar repetir faixa no compacto, abrir e fechar o expandido: o modo continua ligado, e a faixa repete ao terminar.

## Validação

- `./.venv/bin/python -m pytest -q`, com testes novos para 2.0, 2.2 a 2.7 e para o cabeçalho.
- Repita as capturas no mesmo ambiente isolado e compare com as desta pasta.
- Mudanças na extensão exigem logout/login. Peça ao usuário, não encerre a sessão.
