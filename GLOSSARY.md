# ytmtray

Popup GTK que toca YouTube Music: busca, playlists e fila, com o áudio no mpv.
Este glossário fixa o vocabulário da área de carregamento de playlists.

## Playlists

**Playlist**:
Coleção remota de **faixas** no YouTube Music, identificada por um id próprio.
_Avoid_: lista, coleção, álbum

**Detalhe**:
Subpágina que mostra as **faixas** de uma **playlist** aberta.
_Avoid_: view interna, página de playlist

**Abrir playlist**:
Entrar no **detalhe** de uma **playlist**; interrompe o **prefetch** em curso.
_Avoid_: clicar, selecionar

**Playlist curtida**:
A **playlist** que o YouTube Music mantém sozinho com as faixas marcadas com "gostei". Aparece junto com as demais e é a única que o app não cria nem edita.
_Avoid_: Liked Music, favoritas, curtidas

## Carregamento

**Página**:
Lote de **faixas** devolvido pela API numa resposta. Uma **playlist** grande é sempre uma sequência de **páginas**.
_Avoid_: chunk, lote, batch

**Continuação**:
Token opaco que a API devolve junto com uma **página** e que só existe na resposta da página anterior. É o que torna o carregamento de uma **playlist** uma cadeia, não um salto por offset.
_Avoid_: cursor, token, offset

**Total da API**:
Quantidade de **faixas** que a API declara para a **playlist**. Pode contar faixa indisponível, então costuma ser maior que as **faixas carregadas**.
_Avoid_: total, contagem

**Faixas carregadas**:
**Faixas** que o app realmente recebeu e guardou. Nunca passa do **total da API**, e é o número que a interface mostra.
_Avoid_: carregadas, baixadas

**Prefetch**:
Baixar uma **playlist** inteira, **página** por **página**, em segundo plano, sem o usuário ter aberto o **detalhe**. Serve para deixar a abertura instantânea.
_Avoid_: carregamento antecipado, eager load, preload, pré-carregamento

**Cache de sessão**:
**Faixas carregadas** de até três **playlists**, mantidas em memória enquanto a aba Playlists estiver aberta. Morre ao sair da aba e não sobrevive ao fechamento do app.
_Avoid_: cache, cache local, cache em disco

**Carregando**:
Estado do **detalhe** enquanto ainda falta **página**: a interface mostra `Carregando… N de M`.
_Avoid_: sincronizando, buscando dados

## Busca e ordem

**Busca**:
A aba que consulta a API do YouTube Music por texto e devolve músicas, artistas, álbuns e **playlists**.
_Avoid_: usar "busca" para o filtro local

**Filtro de faixas**:
Restrição local, sem rede, das **faixas** de uma **playlist** aberta por título, artista ou álbum. Enquanto o **detalhe** ainda carrega, o filtro trabalha sobre as **faixas carregadas** até o momento.
_Avoid_: busca na playlist, pesquisa

**Ordem**:
Critério de classificação das **faixas** do **detalhe**: Padrão, Título, Artista, Álbum ou Duração. Padrão é a ordem da API.
_Avoid_: sort, ordenação

**Inversão**:
Aplicar a **ordem** ao contrário.
_Avoid_: ordem decrescente, sort desc

**Tocar tudo** e **Embaralhar**:
Ações do **detalhe** que tocam as **faixas carregadas** naquilo que está na tela — **filtro de faixas** e **ordem** inclusos. Com o modo aleatório ligado, a fila é montada embaralhada, a próxima faixa segue a ordem exibida e ao fim recomeça.
_Avoid_: play all, shuffle
