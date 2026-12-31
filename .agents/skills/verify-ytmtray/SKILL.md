---
name: verify-ytmtray
description: Abre o ytmtray numa tela virtual isolada, usa a interface como uma pessoa e guarda a prova. Use para conferir no app aberto uma mudança de busca, fila, player ou popup.
---

# Verificar o ytmtray no app aberto

O app de verdade abre numa tela GNOME virtual, com pastas, som e barramento próprios. Nada aparece na
tela do dono, nada toca nas caixas e o app que ele estiver usando não é tocado.

Rode tudo da raiz do projeto. Cada comando termina sozinho; o app fica aberto entre eles.

```bash
A=.agents/skills/verify-ytmtray/app.py
```

## Launch

```bash
$A abrir
```

Pronto quando imprime `app aberto a partir de <pasta>`. Leva uns 4 segundos. Precisa de `.venv` no
projeto e de `gnome-shell`, `pipewire` e `wireplumber`, que já vêm no Ubuntu com GNOME. A sessão
começa vazia: sem login, sem fila e sem histórico.

## Doctor

```bash
$A doutor
```

Todas as linhas precisam começar com `ok`. Confira também se a pasta e o commit são os da mudança que
você quer testar. Rode de novo sempre que algo parecer estranho.

## Drive

| Comando | O que faz |
|---|---|
| `$A ver` | Lista o que está na tela: tipo, estado e nome |
| `$A clicar "Fila"` | Aciona um controle pelo nome |
| `$A clicar "Mais opções" --em "Latin Lover"` | Aciona o controle dentro de uma linha da lista |
| `$A escrever "Buscar no YouTube Music" "Tom Jobim"` | Preenche o campo e confirma |
| `$A tecla Escape` | Aperta uma tecla, ou uma combinação como `Control_L+f` |
| `$A popup` | Abre ou esconde o popup, como o clique no ícone do painel |
| `$A esperar "Pausar" --segundos 15` | Espera um texto aparecer; com `--sumir`, espera sair |
| `$A som` | Diz a faixa, o estado e se a posição avança |

Use os nomes que `ver` mostra. As receitas de cada função estão em [features/](features/README.md):
leia a da função que mudou antes de começar.

## Evidence

```bash
$A foto antes
```

As fotos e o registro `passos.log`, com cada comando e a saída, ficam em
`~/.cache/ytmtray-verify/provas/<data>/`. `abrir` e `fechar` mostram a pasta.

- Use o caminho da pessoa: botão, menu, teclado. Não chame o código do app por dentro.
- Guarde a ação e o resultado: `ver` ou `foto` antes e depois.
- Confira o efeito por um segundo caminho. O que toca se confere com `som`, não só pelo botão.
- Teste também o que não devia mudar ao lado da mudança.
- Abra as fotos antes de citá-las. Se não consegue ver imagens, diga isso no relato.
- Diga o que não conseguiu testar. Não troque o caminho pedido por outro sem avisar.

Relate: função testada, passos, o que esperava, o que viu, a pasta das provas e o veredito `passou`,
`falhou` ou `não deu para testar`. Você só testa: não corrija o código.

## Cleanup

```bash
$A fechar
```

Feche sempre, mesmo se o teste falhar. Encerra só os processos desta sessão e guarda as provas. Precisa
dizer `processos restantes: 0`. Nunca encerre processos pelo nome: o dono usa o mesmo app.

## Helpers

[app.py](app.py) é o único script. `$A --help` lista os comandos. Usa o Python do sistema.

## O que não é igual ao uso real

- **Áudio:** toda faixa toca o mesmo silêncio de 60 segundos. O YouTube bloqueia quem pede muitas
  faixas. Busca, capas e fila sugerida são reais e usam a internet.
- **Login:** não há. Curtir, playlists da conta e reautenticar não dão para testar aqui.
- **Painel do GNOME:** a extensão não está instalada. Miniplayer e ícone não dão para testar aqui.
- **Velocidade:** a tela é desenhada sem placa de vídeo. Não use para medir tempo ou memória.
