# Mapa de verificação do ytmtray

Receitas das funções que uma pessoa usa. Leia este índice e depois o arquivo da função.

## Antes de cada receita

- `$A abrir` e `$A doutor`, com todas as linhas `ok`.
- Uma sessão por receita. Para recomeçar limpo, use `fechar` e `abrir`.

## Como conduzir

- Use os nomes que `$A ver` mostra. Resultados da busca e a fila sugerida mudam a cada vez: escolha uma
  faixa que apareceu na sua tela, não a do exemplo.
- Passe o texto inteiro da linha (`Título, Artista, 3:42`) quando houver títulos parecidos.

## Provas e o que ficou de fora

- Guarde o estado antes, a ação e o estado depois.
- Um caminho que não deu para seguir entra no relato com o comando tentado e o motivo.

## Formato dos arquivos

Um título, um parágrafo e quatro partes, nesta ordem: `Sub-features`,
`How to get to it (user POV)`, `Driving it with app.py` e `Gotchas`. Só caminhos da pessoa, comandos e
o que se vê; detalhes do código ficam fora.

## Funções

- [Buscar e tocar](buscar.md): busca, filtros, resultado vazio e tocar uma faixa.
- [Fila](fila.md): ordem, "Tocar a seguir", remover e limpar.
- [Player e popup](player.md): pausar, pular, esconder e reabrir.
