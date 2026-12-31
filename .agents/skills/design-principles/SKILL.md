---
name: design-principles
description: Como decidir no ytmtray quando há mais de um caminho. Use ao escolher desenho, revisar uma mudança ou avaliar uma ideia.
---

# Princípios do ytmtray

O ytmtray é um player leve de YouTube Music para o painel do GNOME. O uso do dono decide; o código
e o README precisam permitir que outra pessoa instale sozinha.

## Quando dois princípios brigam

Vence o que vem antes:

1. **Abrir e responder rápido.** Clique, popup e troca de aba respondem na hora.
2. **Tocar sem falhar.** A música não para, e a próxima é a que a fila mostra.
3. **Ser leve.** Pouca memória e pouco processador, principalmente parado.
4. **Visual e acabamento.**

Rapidez não justifica tocar a faixa errada, perder dado salvo ou mostrar informação falsa.

## Padrões

- Rede, disco pesado e `yt-dlp` ficam fora da thread principal. A interface mostra que está
  carregando; nunca congela.
- Prefira preparar antes a fazer esperar, com teto de memória e cancelamento.
- A fila exibida é a fila tocada. O que chega depois, como a rádio, não desfaz a ordem do usuário.
- Resposta atrasada não pinta a tela da faixa seguinte.
- Informação velha sem aviso é pior que esperar: não guarde em disco o que o usuário não tem como
  saber que envelheceu.
- Parado, o app quase não trabalha: sem consulta periódica sem motivo.
- Siga o tema e os componentes do GNOME. Não altere configuração global nem de outra extensão além
  do que já é documentado.
- Erro ao usuário diz o que aconteceu em palavras simples. O detalhe técnico vai para o log.
- Escolha a menor mudança que resolve. Reaproveite o que existe e apague o que ficou sem uso.

## Limites

- Senhas e cookies ficam só no arquivo de sessão, com permissão 600. Nunca em log, teste ou commit.
- Arquivo de estado é gravado de forma atômica.
- Sem login, busca e reprodução continuam funcionando.

## Quem decide

**O dono decide antes de fazer:**
- Visual: layout, cor, posição de botão e texto visível.
- Comportamento: algo que já funciona passa a agir diferente.
- Passar de 200 MB de memória. Leve a medição junto.

Corrigir um erro para voltar ao comportamento documentado não conta como mudança.

**O agente decide e conta no relato:** dependência nova, formato de dado salvo e mudança na extensão.
Dado antigo precisa continuar abrindo. Se a extensão exigir logout, avise; não encerre a sessão.

Nos demais casos, decida por estes princípios e siga.
