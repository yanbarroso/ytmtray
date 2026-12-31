# Fila

A pessoa vê o que vai tocar, muda a ordem, remove faixas e limpa a fila.

## Sub-features

- `fila-seguir`: "Tocar a seguir" põe a faixa logo depois da atual.
- `fila-mover`: "Subir" e "Descer" trocam a faixa de lugar.
- `fila-remover`: tira uma faixa sem parar a música.
- `fila-limpar`: pede confirmação, esvazia a fila e para a música.

## How to get to it (user POV)

- Aba `Fila`.
- Botão `Mais opções` de cada linha.
- Botão `Limpar fila`, no topo da aba.

## Driving it with app.py

Preconditions: uma faixa tocando, como em [buscar.md](buscar.md), e `$A clicar Fila`.

- **Ver a ordem:** `$A ver | grep "list item"`. A atual termina com `tocando agora`.
- **Tocar a seguir:** `$A clicar "Mais opções" --em "<linha>"` e
  `$A clicar "Tocar a seguir" --em "<linha>"`. A faixa fica logo abaixo da atual. Confirme com
  `$A clicar Próxima` e `$A som`: é ela que toca.
- **A partir da última:** `$A clicar "<última linha>"` a põe para tocar. Repita "Tocar a seguir" com uma
  faixa de cima. A resposta certa é a mesma: ela vai para logo depois da atual e toca em seguida.
- **Mover:** o mesmo menu tem `Subir` e `Descer`.
- **Remover:** `$A clicar "Remover da fila" --em "<linha>"`. A linha some e `$A som` segue na mesma faixa.
- **Limpar:** `$A clicar "Limpar fila"` abre a pergunta; o segundo `$A clicar "Limpar fila"` confirma.

## Gotchas

- A faixa atual e a seguinte não têm "Tocar a seguir": já estão no lugar.
- Clicar numa linha distante leva até 15 segundos, porque o script anda pela lista com as setas.
- Sem confirmar, o primeiro clique em "Limpar fila" não muda nada.
- Cada faixa dura 60 segundos no teste. Se demorar, a atual muda sozinha: pause antes de examinar.
