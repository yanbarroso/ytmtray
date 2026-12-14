# Prefetch de playlists em thread, só em memória e com teto de três

Abrir uma playlist de 1.080 faixas custa ~8 s em 11 requisições encadeadas: cada
**continuação** só existe na resposta da página anterior, então não há como pedir
o final da lista direto nem em paralelo. Para a abertura parecer instantânea, o
app baixa as playlists visíveis na lista em segundo plano (`prefetch_playlist`),
numa thread com o parse do `ytmusicapi`, e guarda as faixas num cache de sessão
limitado a três playlists em LRU. O hover tem prioridade, com debounce de 250 ms,
e um hover novo interrompe o prefetch anterior. Abrir uma playlist aborta o
prefetch; sair da aba Playlists limpa fila, cache e estado. Nada vai para disco.

## Considered Options

- **Cache em disco com TTL** — descartado: playlist de algumas horas atrás aparece
  desatualizada e o usuário não tem como saber. Também inflaria o `state.json`.
- **Prefetch num processo separado** — adiado, não descartado: eliminaria o stall
  residual do parse (23 ms medidos), que segura o GIL, e tornaria o abort
  instantâneo em vez de esperar a página em curso. Custa IPC por pipe e um modo de
  falha a mais; não se paga sem engasgo perceptível.
- **Requisições em paralelo / saltar por offset** — impossível pela forma da API.
- **Prefetch da playlist inteira no hover, sem preempção** — medido em 11
  requisições por playlist; passar o mouse por seis linhas baixaria 66 páginas sem
  o usuário pedir nada.

## Consequences

- A primeira abertura de uma playlist que ainda não foi prefetchada continua
  custando a primeira página dela (~0,9 s medidos), com `Carregando… N de M`.
- Alternar entre quatro ou mais playlists rebaixa a mais antiga.
- O prefetch ocupa a thread principal do Python em fatias curtas: 23 ms no pior
  caso medido, com 120 ms de respiro entre páginas. Com o hover preemptando, o
  parse concorrente para no fim da página em curso.
