# Player e popup

A pessoa controla a faixa atual no alto do popup e o esconde sem parar a música.

## Sub-features

- `player-pausar`: pausa e retoma do mesmo ponto.
- `player-pular`: vai para a próxima ou volta.
- `popup-esconder`: Esc esconde e a música continua.
- `popup-reabrir`: volta mostrando a faixa certa.

## How to get to it (user POV)

- Botões `Anterior`, `Pausar` ou `Tocar`, e `Próxima`, no alto do popup.
- `Escape` esconde. O clique no ícone do painel abre ou esconde.

## Driving it with app.py

Preconditions: uma faixa tocando, como em [buscar.md](buscar.md).

- **Pausar:** `$A clicar Pausar`. O botão vira `Tocar`, e `$A som` diz `Paused` com a posição parada.
- **Retomar:** `$A clicar Tocar` e `$A som`: `Playing`, avançando do mesmo ponto.
- **Pular:** `$A clicar Próxima` e `$A som`: a faixa é a segunda da fila.
- **Esconder:** `$A tecla Escape`. `$A doutor` mostra `NÃO janela visível`, o esperado aqui, e `$A som`
  continua `Playing`.
- **Reabrir:** `$A popup` e `$A ver`: o alto mostra a mesma faixa que `$A som`.

## Gotchas

- `Anterior` com mais de alguns segundos tocados pode voltar ao começo da faixa em vez de trocar.
- Sem nada tocando, os três botões aparecem como `desativado`.
