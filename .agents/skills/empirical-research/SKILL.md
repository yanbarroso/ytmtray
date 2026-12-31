---
name: empirical-research
description: Como checar uma ideia ou dúvida técnica com prova antes de adotar. Use para recurso novo, troca de biblioteca, ganho de desempenho ou causa desconhecida.
---

# Pesquisa com prova

Ideia não entra por parecer boa. Entra quando sobrevive a uma tentativa honesta de derrubá-la.

## Passos

1. **Escreva a pergunta** e o resultado que faria você desistir, antes de começar.
2. **Confira se cabe.** Compare com `design-principles` e `project-goals`. Fora do escopo: pare aqui.
3. **Leia a fonte primária:** código da versão instalada, documentação oficial ou a resposta real do
   serviço. Post e resumo servem de pista, não de prova.
4. **Faça o menor protótipo** que possa derrubar a ideia, fora da branch principal. Comece pela parte
   mais arriscada.
5. **Meça contra o que existe.** Mesma máquina e mesma tarefa, alternando as versões: A, B, B, A.
   Repita o bastante para enxergar a variação.
6. **Decida:** adotar, descartar ou sem conclusão. Empate mantém o que já existe.

## Regras

- Dúvida que um teste responde não vira pergunta ao dono. Gosto e prioridade viram.
- Rode com dados de teste. Não use a sessão, os cookies nem o app aberto do dono.
- Ganho sem causa conhecida é suspeito: ache o motivo antes de relatar.
- Não mude a meta depois de ver o resultado.
- Resultado negativo também é resultado: registre para ninguém repetir.
- O protótipo é descartado. O código final passa pela entrega normal.

## Relato

Pergunta, o que derrubaria a ideia, fontes, comando e números, decisão e o que não foi testado.
Decisão difícil de desfazer vira um registro em `docs/adr/`.
