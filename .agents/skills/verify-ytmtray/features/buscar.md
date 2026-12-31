# Buscar e tocar

A pessoa busca por texto, filtra por tipo e toca uma faixa. Ao tocar, o app monta uma fila de sugestões.

## Sub-features

- `busca-resultados`: mostra faixas com título, artista e duração.
- `busca-filtro`: troca entre Músicas, Artistas, Álbuns e Playlists.
- `busca-vazia`: avisa quando nada foi encontrado.
- `busca-tocar`: toca a faixa escolhida e enche a fila.

## How to get to it (user POV)

- Aba `Buscar`, que é a primeira ao abrir.
- `Control_L+f` com o popup aberto.

## Driving it with app.py

Preconditions: sessão recém-aberta e internet.

- **Buscar:** `$A escrever "Buscar no YouTube Music" "Tom Jobim Wave"` e `$A esperar "Tom Jobim, "`.
  `$A ver` lista os `list item` em `Resultados`.
- **Tocar:** `$A clicar "<título da linha>"` e `$A esperar "Pausar"`. `$A som` mostra a mesma faixa,
  `Playing`, com a posição avançando.
- **Fila sugerida:** `$A clicar Fila`. O topo mostra `1 de 25`, ou número parecido.
- **Filtrar:** `$A clicar Buscar`, `$A clicar Artistas` e `$A ver`. O filtro fica `ligado`.
- **Vazia:** busque `zzqqxxyy9182 kkjjhh`. Aparece `Nada encontrado para "zzqqxxyy9182 kkjjhh"`.

## Gotchas

- Há também uma aba e um filtro chamados `Playlists`: `--vez 2` escolhe o segundo.
- O player mostra 1:00 em toda faixa, porque o áudio do teste é fixo. A duração real fica na lista.
