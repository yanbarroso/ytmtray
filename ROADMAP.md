# Roadmap de melhorias — ytmtray

Documento de planejamento das melhorias levantadas na revisão de arquitetura
(2026-12-15), com detalhes de implementação. Cada item tem ID estável para
referenciar em commits e issues. O glossário de termos fica em [`GLOSSARY.md`](./GLOSSARY.md);
decisões estruturais vão para [`docs/adr/`](./docs/adr/).

## Resumo

| Fase | Itens | Foco | Status |
|---|---|---|---|
| 0 — Correções e base | R0–R3 | Fila/ordem, concorrência do backend, pool de threads, escrita atômica | R0–R3 feitos |
| 1 — Consumo e UX | R4–R7, R10 (parte), R12 | Polling ocioso, detalhe único, shuffle com cache, capas na busca, BMS, limpezas | R4–R6, R10, R12 feitos; falta R7 |
| 2 — Arquitetura | R8–R9 | Fatiar `Backend`, trocar mixins por componentes | feito |
| 3 — Ferramental | R11 | `pyproject.toml`, `ruff`, `pytest`, testes divididos | feito |

Convenções: cada item termina com testes passando (`./.venv/bin/python -m unittest discover -s tests -q`)
e um commit próprio (ou um por sub-etapa quando indicado).

## Decisões tomadas (2026-12-15)

- **Escopo desta rodada:** R0 (bug da fila), R1, R2, R3, R4, R6 e R12 (BMS).
- **R5:** extrair `PlaylistDetail` como widget reutilizável
  (`ytmtray/ui/playlist_detail.py`), usado pela aba Playlists e pela busca; só
  para playlists, artista/álbum continuam no detalhe da busca. Feito em rodada
  seguinte, junto do R10.
- **R10:** feito junto do R5 — `DiskCoverCache`, remoção de `_open_playlist` e
  da margem inicial do card, área de clique do seek (24 px com margens
  negativas, visual idêntico), constantes documentadas onde usadas. Desvio
  consciente: a poda por `mtime` continua na thread principal (glob + poucos
  unlinks, custo desprezível) em vez de ir para o pool `io`.
- **R12 (BMS):** o popup deixa de gravar `dynamic-opacity`, `static-blur` e
  `corner-radius`; só garante a própria entrada na `whitelist` e lê o estado. O
  README documenta os gsettings necessários.
- **R11:** `ruff` (0.17.7) e `pytest` (9.2.0) foram instalados no `.venv`;
  `pyproject.toml` e divisão de `tests/test_logic.py` ficam para a rodada 5.

## Fase 0 — Correções e base

### R0 — Ordem da fila (feito em `8595bbd`)

**Bug:** tocar uma faixa pela busca monta a fila da rádio; ao arrastar linhas
na fila e avançar, a ordem exibida não era a ordem tocada, e a chegada
assíncrona da rádio podia substituir a fila mexida pelo usuário.

**Causas e correção:**
1. `queue.py::_refresh_queue` exibia a faixa atual fixada no topo (`[atual] +
   resto`), mas `next()`/`previous()` andam por índice em `queue`. Sempre que
   `index != 0` (após arrastar ou "Subir/Descer"), a linha logo abaixo da atual
   não era a próxima faixa -> agora a lista mostra a ordem real da fila, com a
   atual só destacada; o drop usa `row.get_index()` direto (posição == índice).
2. `play_radio.apply` fazia `self.queue = [track] + tracks` e `index = 0`:
   substituía a fila inteira quando as sugestões chegavam. Agora só anexa
   vídeos ainda ausentes, respeitando trocas de faixa/índice e mudanças do
   usuário.
3. Testes: `QueueOrderTest` (exibição na ordem real + próxima = linha de baixo;
   rádio não apaga faixa enfileirada antes).

---

### R1 — Segurança de concorrência no estado de playlists e no `ytmusicapi` (feito em `09b4cbf`)

**Onde:** `ytmtray/backend.py` (`_cached_page`, `_state`, `_playlist_page_sync`, `_ensure_yt`).

**Problemas:**
- `_cached_page` lê `st["tracks"]` e `st["done"]` sem `_prefetch_lock` e sem o
  lock da playlist enquanto `_playlist_page_sync` faz `extend` na outra thread.
  Listas Python aguentam a leitura concorrente na prática, mas `done`/`total`
  podem ser vistos fora de ordem e gerar `has_more` incoerente.
- `_state()` aplica o LRU de 3 descartando o mais antigo fora de
  `_prefetch_active`; o `pid` aberto no detalhe pode ser despejado se o
  usuário alternar entre 4 playlists, e a UI fica com `_pl_tracks` sem cache.
- `_yt_lock` só protege a criação de `self.yt`; `requests.Session` interno do
  `ytmusicapi` é usado ao mesmo tempo por prefetch, busca, like e playlists.

**Implementação:**
1. `_cached_page` passa a pegar o lock da playlist (`self._playlist_locks[pid]`,
   criado sob `_playlist_lock`) antes de ler o snapshot; copia a fatia e solta
   o lock imediatamente. O laço de espera continua igual (sleep 50 ms).
2. `_state()` recebe `pin: bool = False` (ou um `_pinned_pid` no backend) e
   nunca descarta o `pid` fixado; a UI fixa/desafixa no `_open_playlist_detail`
   e ao voltar à lista.
3. `_yt_lock` vira um `RLock` usado como guarda de sessão em todas as chamadas
   ao `ytmusicapi` (envolver em um helper `_yt_call(fn, *args)`); chamadas
   pesadas continuam fora da thread principal. Testes usam `_fetch_playlist_page`
   mockado, então o helper precisa aceitar o fake.

**Testes:** novo `test_lru_nao_descarta_playlist_fixada`, `test_cached_page_usa_lock_da_playlist`
(com um fake de `threading.Lock` que registra aquisição), e o teste atual de
teto de 3 continua válido.

**Risco:** baixo. `RLock` serializa chamadas de rede entre si (prefetch para
durante busca), o que é aceitável e já acontece no GIL para o parse.

---

### R2 — Pool de threads para rede e bytes (feito em `b9fb03c`)

**Onde:** `ytmtray/backend.py` (`_async`, `fetch_bytes`, threads avulsas em
`_preload_next`, `_resolve_stream`, `_playlist_page_fallback`, `refresh_playlists`).

**Problema:** cada chamada cria `threading.Thread(...).start()`. Renderizar uma
lista de playlists sem cache de capas abre dezenas de threads simultâneas;
`fetch_bytes` é chamado uma vez por capa visível.

**Implementação:**
1. Criar em `Backend.__init__` dois `ThreadPoolExecutor(max_workers=N)`:
   `self._io_pool` (N=6) para rede leve (`fetch_bytes`, capas, refresh de
   listas) e `self._work_pool` (N=2) para operações com `_yt_lock`/yt-dlp
   (`search_all`, `playlist_page`, `prefetch`). Registro no `shutdown` se
   houver; daemon via `thread_idle_hook`? Python ≥3.9 não tem `daemon` no
   executor — as threads do executor morrem no fim do processo (o `atexit`
   default junta), então aceitável para app de bandeja.
2. `_async` ganha parâmetro `pool` (`"work"` ou `"io"`, default `"work"`) e
   despacha via `executor.submit`; `fetch_bytes` usa `"io"`.
3. Trocar as demais `threading.Thread(...).start()` explícitas pelos pools,
   preservando as funções `work()`/locks internos.
4. `fetch_bytes` ganha deduplicação opcional por URL em voo (dict URL →
   lista de callbacks) para não baixar a mesma capa duas vezes; seguro porque
   chamadas vêm da thread principal.

**Testes:** `test_async_usa_pool` (mock de `submit`), e a suíte atual (os testes
que chamam `_run_once` com callbacks deve continuar funcionando; if a callback
`done` vem de `GLib.idle_add`, nada muda).

**Risco:** ordem de término de callbacks pode mudar entre buscas; cada UI já
descarta por token (`_pl_req`, `_render_token`, etc.).

---

### R3 — Escrita atômica no `state.json` (feito em `58abb0b`)

**Onde:** `ytmtray/ui/popup.py::_save_state`.

**Problema:** `open(..., "w")` direto pode truncar o arquivo se o app cair no
meio; `playlists.json` e `browser.json` já usam `tmp + fsync + os.replace`.

**Implementação:** extrair `ytmtray/storage.py` com `write_json_atomic(path, data, mode=0o600)`
e usar em `_save_state`, `refresh_playlists` e `auth.py` (mantendo o 0600 deste).
Aproveitar para testar o helper com arquivo existente e diretório inexistente.

**Testes:** `AtomicWriteTest` (3 testes). `PlaylistCacheTest` continua igual.

---

## Fase 1 — Consumo e UX

### R12 — Blur my Shell: só whitelist e leitura (feito em `e6c86f3`)

`_apply_blur_shell` não grava mais `dynamic-opacity`, `static-blur` nem
`corner-radius` no schema global do BMS; só acrescenta `dev.yan.ytmtray` e
`ytmtray` à `whitelist` quando falta. README documenta os gsettings
necessários (incluindo `corner-radius` = `16 × scale` do monitor).
Testes: `BlurPrefsTest` (não sobrescreve preferências; garante whitelist).

### R4 — Parar polling ocioso (feito em `2b7f90e`)

**Onde:** `ytmtray/main.py` (`GLib.timeout_add(500, self._refresh_snapshot)`) e
`ytmtray/ui/player.py::_tick` (`GLib.timeout_add(500, ...)`).

**Problema:** dois timers de 500 ms acordam o processo 4×/s mesmo com o popup
fechado e sem música tocando; `_tick` atualiza labels invisíveis.

**Implementação:**
1. `Backend` ganha um método `is_playing()` (ou expõe `snapshot["playing"]`).
   `_refresh_snapshot` re-agenda com intervalo adaptativo: 500 ms enquanto
   `playing`; 1000 ms se houver algo carregado e pausado; 2000 ms quando nada
   tocando. Usar `GLib.timeout_add` com retorno `True` e um `self._snap_ms`
   mutável (evita remover/recriar timer).
2. `_tick` é pausado em `hide_popup()` (novo método no popup, ligado ao
   `notify::visible` ou ao hide da janela) e retomado em `show_popup()`, com
   um refresh imediato ao mostrar; continua 500 ms apenas enquanto a janela
   está visível **e** algo está tocando (ou atualizando seek em andamento —
   respeitar `_seeking`).

**Testes:** headless com mock de `GLib.timeout_add` contando chamadas de
`_tick` antes/depois de esconder; manual: `pgrep`/top com app parado.

**Risco:** o MPRIS precisa de updates regulares de `Position` só quando
tocando — coberto pelo intervalo 500 ms no estado `playing`.

---

### R5 — Detalhe único de playlist (Buscar ≡ Playlists) (feito)

**Onde:** `ytmtray/ui/playlist_detail.py` (novo), `search.py`, `playlists.py`,
`backend.py` (`playlist_tracks` removido).

**Problema:** abrir playlist pela aba Buscar usa `Gtk.ListBox` sem reciclagem,
sem filtro, sem ordenação e corta em 200 faixas; pela aba Playlists usa o
detalhe completo (ListView reciclado, prefetch, filtro, sort).

**Implementação (feita):** `PlaylistDetail(Gtk.Box)` em
`ytmtray/ui/playlist_detail.py` com os ajudantes `_PlItem`, `_PL_SORTS`,
`_pl_sorted`, `_pl_filter` e todo o estado por instância (`_tracks`, `_view`,
filtro, ordem, paginação). Recebe `backend`, `on_back`, `on_play`,
`menu_builder` e `is_active()`. A aba Playlists instancia na subpágina
`detail`; a busca instancia outro na subpágina `playlist` do detalhe e usa
para `kind == "playlist"` (artista/álbum continuam no detalhe antigo).
`backend.playlist_tracks` (truncado em 200, sem reciclagem) removido.
`_play_loaded` continua no popup e entra como `on_play`; `_pl_shuffle`
consulta `detail.view_if_open(pid)`.
1. `search.py` deixa de montar detalhe de playlist próprio: ao clicar numa
   playlist vinda da busca, chamar `_open_playlist_detail(item)` do mixin de
   Playlists e abrir a subpágina de detalhe dentro do stack de busca? Ou
   alternar a aba Playlists. A segunda é mais simples, mas muda o contexto do
   usuário. A primeira exige extrair o detalhe para um widget reutilizável.
2. Plano de extração (se a opção "widget reutilizável" for escolhida):
   - `ytmtray/ui/playlist_detail.py` com `PlaylistDetail(Gtk.Box)` recebendo
     `backend`, `on_back`, `on_play`, `on_shuffle` e os métodos hoje espalhados
     em `PlaylistsMixin` (`_pl_*`, exceto a lista de playlists).
   - `PlaylistsMixin` instancia `PlaylistDetail` na subpágina `detail`.
   - `SearchMixin` instancia o mesmo widget para `kind == "playlist"` (e
     mantém `_detail_*` para artista/álbum até um passo posterior).
   - `backend.playlist_tracks` fica só para artista/álbum ou é removido se
     ninguém mais usar.
3. Abrir playlist pela busca dispara o mesmo `prefetch_playlist`/cache de
   sessão (o widget chama `playlist_page`).
4. `_pl_detail` e estado de filtro/ordem precisam ser por instância do widget,
   não no `Popup` — é o pré-requisito do R9 (componentes por aba).

**Testes:** novo teste headless que abre playlist pela busca e confere
`pl_store` reciclado (ListView), filtro e sort; teste existente
`test_detalhe_carrega_tudo_sozinho_e_filtra` continua.

**Risco:** médio (mexe em dois mixins e no estado da UI). Fazer em passo
separado se R9 não estiver incluído.

---

### R6 — Embaralhar da lista de playlists usa o cache de sessão (feito em `68675ee`)

**Onde:** `ytmtray/ui/playlists.py::_pl_shuffle`.

**Problema:** `limit=100` fixo no `playlist_page`; se o hover/prefetch já
baixou a playlist inteira no cache de sessão, joga as faixas fora.

**Implementação:** em `_pl_shuffle`, se o cache de sessão do `pid` já estiver
`done` (ou tiver ≥ as faixas), usar `state["tracks"]` inteiro; caso contrário
manter o `playlist_page` de 100 como hoje. Adicionar método
`Backend.playlist_cached_tracks(pid) -> list | None` para não vazar o dict.
Aproveitar para corrigir o comentário `shortcut:` (vira condição real).

**Testes:** `test_shuffle_usa_cache_completo_quando_existe` (popula estado,
chama `_pl_shuffle` com mock de `_play_loaded`, confere lista inteira) e
`test_shuffle_sem_cache_pede_100`.

---

### R7 — Capas nas linhas de coleção da Busca (feito em `7534355` + capas nas músicas)

**Onde:** `ytmtray/ui/search.py`, `ytmtray/backend.py`, `ytmtray/ui/widgets.py`.

**Problema:** a API já devolve `thumbnails` por item; `CollectionRow` já tem
`CoverImage`, mas a busca mostra só o ícone genérico.

**Implementação (feita):** tuplas da busca ganham a capa
(`_largest_thumb(item.get("thumbnails"))`) em `search_all` e `search_filter`;
`CollectionRow` recebe a capa com padrão disco-antes-da-rede
(`DiskCoverCache` em `search-covers/`, chave = browse id). Extensão pedida
depois: `TrackRow` ganhou slot opcional de capa (`cover_size` +
`set_cover_data`) e `_song_widget(..., cover=True)` nas listas de música da
busca (resultados + detalhe de artista/álbum), com `DiskCoverCache`
(`ss-<video_id>.img`, teto 128). Fila e detalhe de playlist continuam só
texto, por densidade e custo do rebuild integral.

**Testes:** teste existente de parse da busca ganha assert da chave `cover`; UI
headless com mock de `fetch_bytes` conferindo `card.cover`.

---

## Fase 2 — Arquitetura

### R8 — Fatiar `Backend` em colaboradores (mantendo fachada) (feito)

**Onde:** `ytmtray/backend.py` (1.271 → ~670 linhas), `ytmtray/core/` novo.

**Problema:** quatro responsabilidades: `ytmusicapi` (busca, playlists,
paginação/prefetch, cache), resolução de stream (`yt-dlp`, `_inflight`, cache
TTL), mixer (`_StreamVolume` via `ctypes`/`libgvc`) e fila/mpv.

**Implementação:**
1. Criar pacote `ytmtray/core/` com:
   - `ytm.py`: `YtmLibrary` — `_ensure_yt`, busca, `playlist_page` + estado
     único/LRU/prefetch, likes, playlists; recebe `on_error` (callback do
     backend) e usa o lock de sessão do R1.
   - `streams.py`: `StreamResolver` — `yt-dlp` em subprocesso, `_inflight`,
     cache TTL de URLs, retry.
   - `mixer.py`: `StreamVolume` — o `_StreamVolume` atual (`libgvc`).
2. `Backend` permanece a API pública (UI e testes não mudam): instancia os
   colaboradores e delega; propriedades (`queue`, `current`, `snapshot`,
   `volume`, `repeat`, `shuffle`) ficam nele.
3. Emitir sinais de `Backend` (`queue-changed`, `error`) a partir dos
   colaboradores via callbacks injetados, sem misturar `GObject` neles.
4. Fazer em 3 commits pequenos (mixer, streams, ytm), rodando a suíte em cada.

**Testes:** suíte verde a cada fatia (76 testes nos dois runners); mocks que
cutucavam privados (`_ensure_yt`, `_fetch_playlist_page`, `_playlist_state`)
migrados para a nova costura (`b.ytm.*`); `test_play_index_..._deduplica_resolve`
agora fixa o fake em `b.streams.resolve`.

**Feito em 3 commits** (mixer, streams, ytm): `StreamVolume` (ex-`_StreamVolume`),
`StreamResolver` (yt-dlp em subprocesso, singleflight, TTL) e `YtmLibrary`
(`ensure_yt` com `_LockedYT`, busca, `playlist_page` + estado único/LRU/prefetch,
likes, `watch_playlist_tracks`, `get_song`, `add_playlist_items`, `rate_song`).
`Track` mora em `core.ytm` e é re-exportado por `backend` (imports existentes
continuam valendo). `library_playlists` removido (sem chamador). Desvio do
plano: mocks de privados precisaram mudar de costura — inevitável ao mover o
estado; documentado aqui.

**Risco:** médio; é refactor mecânico, mas a paginação tem detalhes (estado
único, `pending`, fallback). Fazer por último na fase 2.

---

### R9 — Componentes por aba em vez de mixins acoplados (feito)

**Onde:** `ytmtray/ui/popup.py` (herda 4 mixins), `player.py`, `search.py`,
`queue.py`, `playlists.py`.

**Problema:** os mixins compartilham ~45 atributos `self._*` e chamam métodos
uns dos outros (`PlaylistsMixin` → `_track_menu_body`, `_play_loaded`;
`QueueMixin` → `_song_widget`; `SearchMixin` → `_playlists`, `_load_playlists`).

**Implementação:** converter cada mixin em widget `Gtk.Box` que recebe
`backend` + callbacks explícitos:
- `PlayerBar` (hoje `PlayerMixin`): `on_open_tab(tab)`, `on_expand()`.
- `SearchTab`: `on_play(tracks, shuffle)`, `on_enqueue(track)`.
- `QueueTab`: `on_error(msg)`, `on_open_tab(tab)`.
- `PlaylistsTab`: `on_play(tracks, shuffle)`, `on_error(msg)`.
`Popup` compõe os widgets e conecta os callbacks; menu de faixa e
`TrackRow` ficam em `widgets.py` (dependências compartilhadas explícitas).

**Risco:** alto, mas fatiado em 4 commits verdes (helpers+PlayerBar, API
pública da biblioteca, SearchTab+QueueTab+Popup, PlaylistsTab). `mpris`/`tray`
intactos (só usam backend + `show`/`hide`/`toggle`). `_refresh_playlists`
(sem chamador) removido no caminho.

---

### R10 — Limpezas e duplicações (feito em `ec4baca`)

**Itens (todos feitos):**
1. **Helper de cache de capas em disco** (`DiskCoverCache(subdir, max_entries)`):
   unifica `playlists.py::_pl_cover_path/_pl_cover_bytes` (64 capas) e
   `player.py` (~32 capas), mantendo poda por `mtime` fora da thread principal
   (mover `os.scandir`/`unlink` para o pool `io` do R2).
2. **Remover código morto:** `SearchMixin._open_playlist` (sem chamador);
   margem inicial 12 do card em `popup.py` (sempre sobrescrita para 0 em
   `_apply_blur_shell`).
3. **Área de clique da barra de progresso:** hoje `scale.player-seek` tem
   `min-height: 14px` (commit `5e7bf76`) para colar os tempos; recuperar área
   de 24–28 px com `margin-top: -6px` no `self.progress` (ou `min-height` maior
   compensado por margem negativa na linha dos tempos), validando o visual
   renderizado antes/depois.
4. **Constantes de layout:** `POPUP_RADIUS` já existe; verificar outras (12 da
   margem da trilha / 250 ms do hover / 400 ms do debounce do scroll) e
   comentar origem ou mover para `common.py` só se repetirem.

---

## Fase 3 — Ferramental

### R11 — `pyproject.toml`, `ruff`, `pytest` e testes divididos (feito)

**Onde:** raiz do repo, `tests/`.

**Implementação:**
- `pyproject.toml` com `[project]` mínimo (name/version/python), `[tool.ruff]`
  line-length 100, target py312, lint rules `E,F,I,UP` (não aplicar `E501` em
  debug/scripts antigos), e `[tool.pytest.ini_options] testpaths=["tests"]`.
- Verificar se `ruff`/`pytest` estão instalados no venv (se não, adicionar ao
  `requirements-dev.txt` e instalar via pip; sem rede, apenas configurar e
  rodar o `unittest` como hoje).
- Quebrar `tests/test_logic.py` em `test_queue.py`, `test_playlists.py`,
  `test_ui.py`, `test_mpris.py`, `test_core.py`, `test_blur.py` mantendo
  imports/fakes compartilhados num `tests/_helpers.py` (com
  `tests/__init__.py` para o import de pacote funcionar nos dois runners).
- Rodar ruff e corrigir só erros novos/seguros (sem reformatar massa):
  `ruff check --fix` (imports não usados/ordem); `ruff format` não aplicado
  (reformaria 12 arquivos). Exceção: a sonda `import mpris_server` em
  `mpris.py` ganhou `# noqa: F401` em vez de ser removida — ela é o teste de
  disponibilidade da dependência opcional.

**Resultado:** 72 testes verdes nos dois runners (`pytest tests -q` e
`unittest discover -s tests -q`); `ruff check ytmtray tests` limpo.

---

## Ordem sugerida de execução

1. **Rodada 1:** R1, R2, R3, R4, R6 — correções e ganhos rápidos, baixo risco. ✅
2. **Rodada 2:** R5 (detalhe único) + R10. ✅
3. **Rodada 3:** R8 (fatiar backend). ✅
4. **Rodada 4:** R9 (componentes por aba) — o maior, fazer por último. ✅
5. **Rodada 5:** R7, R11 e itens que sobrarem. ✅ (R7 e R11 feitos junto da rodada 3)

## Backlog (fora do roadmap, pedido do usuário em 2026-12-15)

### R13 — Embaralhar inteligente (smart shuffle)

Copiar os players grandes: aleatoriedade que não é aleatória — faixas da fila
que ainda não tocaram têm prioridade sobre as já tocadas.

**Desenho (a validar antes de implementar):**
- Histórico por fila: `set` de `video_id`s já iniciados na geração atual da fila;
  zera em `set_queue`/`play_radio`/`clear_queue` (fila nova = histórico novo).
- `_next_index` com shuffle: sorteia só entre os ainda não tocados; quando todos
  já tocaram, reseta e sorteia de novo (ciclo "ouvir tudo antes de repetir").
- Marcar como tocado no `_play_index` (faixa que começou de verdade); decidir
  com o usuário se pular manualmente conta como "ouvida".
- `repeat one` continua repetindo a atual; `repeat all` + shuffle respeita o ciclo.
- Só sessão, sem disco.
- Teste: avançar N vezes com shuffle numa fila de N e conferir que ninguém
  repetiu antes de esgotar.

## Critérios de aceite gerais

- `./.venv/bin/python -m unittest discover -s tests -q` verde a cada commit.
- Nenhum `timeout_add` de 500 ms rodando com o popup fechado e sem áudio.
- UI nunca acessa estado interno do `Backend` fora dos métodos públicos.
- `# shortcut:` para cada limitação intencional; ADR nova quando mudar
  contrato de arquitetura (ex.: R8/R9).
