---
name: project-goals
description: O que é sucesso no ytmtray, em que ordem e como medir. Use ao priorizar trabalho, escrever aceite ou julgar se uma mudança vale a pena.
---

# Metas do ytmtray

## Foco atual

Polir o que existe: corrigir erros, ganhar rapidez e melhorar acabamento. Recurso novo é exceção e
precisa de pedido do dono.

## Metas, em ordem

| Meta | Como saber |
|---|---|
| **Rápido** | Abrir o popup, trocar de aba e tocar um item não ficam mais lentos que antes da mudança, além da variação normal da medição |
| **Toca sem falhar** | A próxima faixa é a que a fila mostra; faixa indisponível é pulada; erro de uma faixa não trava as outras |
| **Leve** | Até 200 MB de memória com o popup aberto e música tocando. Referência do README: cerca de 89 MB parado, 148 MB tocando e 159 MB com o popup aberto |
| **Acabado** | Nada muda de tamanho ou pisca sem motivo; teclado e leitor de tela funcionam |
| **Instalável** | Seguir o README basta para outra pessoa instalar |

Os tempos de referência ainda não foram medidos. Até existirem, compare a versão anterior com a
nova na mesma máquina, alternando as duas. Se não mediu, diga "não medido".

## Ordem do trabalho

1. Não toca, trava ou perde dado.
2. Ficou mais lento ou pesado.
3. Erro com contorno.
4. Acabamento.
5. Recurso novo pedido pelo dono.

Quebra causada por mudança do YouTube entra no nível 1.

## Fora do escopo

Não proponha nem implemente:
- Baixar música para ouvir sem internet.
- Vídeo ou clipe.
- Outros serviços, rádio on-line ou arquivos locais.

Suporte a outros sistemas não é proibido, mas não é o foco.

## Mínimo para entregar

- Lint e testes passam.
- Erro corrigido tem um teste que falhava antes.
- O relato diz o que foi conferido no app aberto e o que não foi.
