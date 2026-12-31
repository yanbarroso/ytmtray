# ytmtray

Player leve de YouTube Music para Ubuntu/GNOME: ícone na bandeja, popup compacto
(GTK4 + libadwaita) e áudio pelo mpv (libmpv, sem Electron, sem WebView).

O popup abre sempre com as abas. No topo, o player: capa 48px, título/artista,
curtir/anterior/play/próxima e a barra de progresso entre os tempos. O seek é
enviado ao soltar a barra. O volume fica no menu compacto da extensão. A setinha
volta para esse menu, e o `⋯` ao lado do coração adiciona a faixa a uma
playlist nos dois modos. Abaixo, as abas: Buscar com debounce, chips de filtro e view de
detalhe (tocar tudo/embaralhar); Fila com aleatório, repetir, limpar, posição e
duração total, drag and drop e ações no menu ⋯; Playlists
com login verificado. Conteúdo de cada aba é construído só na primeira
abertura; altura limitada a 70% da tela com rolagem interna.

Ao abrir o menu compacto, a extensão pede ao daemon para deixar o popup pronto e
escondido; o clique só o mostra. Sem uso, esse processo encerra em 60 s. Com um
daemon que não conhece o pedido, o popup abre do jeito normal, só mais devagar.

Atalhos: **Ctrl+F** foca a busca; **Esc** fecha. `expanded` e `last_tab` ficam em `~/.config/ytmtray/state.json`; `repeat`, `shuffle`
e a última música são do daemon e ficam em `player-state.json`, na mesma pasta.
Ao reiniciar, a última música volta pausada. Ao tocar uma música da busca, o app monta a fila com as sugestões
do YouTube Music (a mesma rádio do site). MPRIS integrado (teclas de mídia e
widget "Tocando agora" do GNOME), com `PropertiesChanged` para atualização
instantânea do painel. O login é validado no início da sessão: se
os cookies estiverem velhos, aparece aviso na aba Playlists e uma notificação.

## Estado / medições

- Ubuntu 26.04, GNOME 50.1, Wayland, tema `Yaru-dark`.
- RSS medido (`ps -o rss`): ~89 MB parado, **~148 MB tocando** e ~159 MB com
  o popup aberto — abaixo do alvo de 200 MB. Sem processo mpv separado:
  `libmpv` roda dentro do processo Python. `run.sh` define
  `MALLOC_ARENA_MAX=2` (threads) e `GSK_RENDERER=cairo` (o renderer GL custava
  ~60 MB só ao mapear o popup).
- Ícone na bandeja via StatusNotifierItem (`trayer`), extensão
  `ubuntu-appindicators` do Ubuntu.

## Limitações conhecidas

1. **GNOME/Mutter não suporta layer shell**, então o popup não consegue se
   posicionar sozinho. A extensão move a janela para logo abaixo do ícone com
   `Meta.Window.move_frame` (efeito de dropdown). Sem a extensão, o compositor
   decide a posição. Em compositores com wlr-layer-shell o app ancora direto.
2. O volume é um só: o stream do app no PipeWire (o mesmo slider de
   Configurações → Som → Aplicativos). O mpv fica em 100% e quem atenua é o
   stream via Gvc, então popup, scroll no ícone, MPRIS e o slider do sistema
   mostram o mesmo valor.
3. A fila mostra o que foi enfileirado a partir da busca/playlist; playlists da
   biblioteca exigem login (abaixo).
4. YouTube exige **PO token**: o mpv é configurado para usar o `yt-dlp` do venv,
   que precisa do plugin `bgutil-ytdlp-pot-provider` (passo 3).

## 1. Dependências do sistema

```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 mpv libmpv2 yt-dlp \
                 python3-venv gir1.2-ayatanaappindicator3-0.1 \
                 gir1.2-gtk4layershell-1.0 libgtk4-layer-shell0
```

`yt-dlp` do apt existe só como fallback; o app usa o do venv (ver abaixo).

## 2. Python (venv com system-site-packages, para enxergar PyGObject)

```bash
cd ~/projects/pessoal/ytmtray
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
```

## 3. PO token (obrigatório para tocar no YouTube atual)

```bash
git clone --depth 1 --branch 2.0.2 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git ~/bgutil-ytdlp-pot-provider
cd ~/bgutil-ytdlp-pot-provider/server && npm ci && npx tsc
```

O plugin Python (`bgutil-ytdlp-pot-provider`) já vem no `requirements.txt`.
O `ytmtray/core/streams.py` aponta o mpv para `.venv/bin/yt-dlp` e o plugin
funciona no modo script (usa `node` do PATH).

Atualizar depois: `.venv/bin/pip install -U yt-dlp`.

## 4. Rodar

```bash
./run.sh            # assegura o daemon e abre o popup
./run.sh            # segunda chamada apenas alterna o popup aberto
./run.sh --play "taylor swift wildest dreams"   # smoke test: toca o 1º resultado
./run.sh --daemon   # só o daemon (backend + mpv + MPRIS, sem janela)
./run.sh --hidden   # assegura o daemon em segundo plano e sai
```

O daemon fica sem janela (não aparece no dock) e segura Backend, mpv e
MPRIS; o popup é um processo separado, criado sob demanda e encerrado ao
fechar/esconder, que fala com o daemon por um socket Unix.

## 5. Login (playlists / biblioteca)

Entre no <https://music.youtube.com> no seu navegador (Firefox, Brave, Chrome,
Chromium, Edge, Vivaldi ou Opera) e rode:

```bash
.venv/bin/python -m ytmtray.auth
```

O script lê os cookies do navegador já logado, monta o
`~/.config/ytmtray/browser.json` (permissão 600) e valida a sessão. Escolher um
navegador específico: `--browser brave`; Firefox snap, Brave/Chrome com
keyring e perfis alternativos são detectados pelo `yt-dlp`. Se nenhum navegador
com sessão ativa for encontrado, o script (e o botão Reautenticar) abre uma
janela do navegador com perfil próprio em `~/.config/ytmtray/login-profile`
para você fazer login.

Ainda existe o modo manual, para quando você não quer (ou não pode) ler os
cookies do navegador:

```bash
.venv/bin/python -m ytmtray.auth --manual
```

Cole os *request headers* de uma requisição autenticada do `music.youtube.com`
(DevTools → Network → qualquer `POST /youtubei/v1/...` → *Copy request headers*),
finalize com Ctrl+D.

Depois de gerar o arquivo, reinicie o app. O app valida o login no início
(menu da conta); cookies velhos mostram um aviso na aba Playlists (motivo na dica) e disparam
uma notificação. Contas sem playlists na biblioteca continuam válidas.

Sem login, busca e reprodução continuam funcionando.

## 6. Tema e CSS

- O app segue o tema do sistema via GtkSettings/libadwaita (dark/light e cor de
  destaque do Ubuntu). Detectar: `gsettings get org.gnome.desktop.interface gtk-theme`.
- Forçar outro tema (caso queira): `YTMTRAY_GTK_THEME=Yaru-blue-dark ./run.sh`.
  Não forçamos por padrão: no Ubuntu o Yaru é aplicado por gresource e o
  `GTK_THEME` a seco quebra o `@import` do tema.
- Customização fina: copie `style.css` para `~/.config/ytmtray/style.css`.
  Ele é carregado com prioridade maior que o CSS interno (transparência, cores,
  raio das bordas, etc.).

### Blur my Shell

Com a extensão [Blur my Shell](https://github.com/aunetx/blur-my-shell) e o
componente **Applications** ligado, o popup fica translúcido e o blur fica atrás
da janela (o blur é do compositor; o app só deixa transparecer).

O app detecta o schema `org.gnome.shell.extensions.blur-my-shell.applications`:

- `blur` desligado → popup opaco, como sem a extensão;
- `blur` ligado → popup translúcido e `dev.yan.ytmtray` (+ `ytmtray`) entram na
  `whitelist` automaticamente (se `enable-all` estiver desligado).

O popup só grava a própria entrada na `whitelist`; as demais chaves são
preferências globais do BMS e ficam como o usuário deixou. Para o blur do
ytmtray aparecer, configure:

```sh
D=~/.local/share/gnome-shell/extensions/blur-my-shell@aunetx/schemas
G=$GSETTINGS_SCHEMA_DIR
for chave in "blur true" "dynamic-opacity false" "static-blur false"; do
  GSETTINGS_SCHEMA_DIR=$D gsettings set \
    org.gnome.shell.extensions.blur-my-shell.applications $chave
done
# raio do card (16 px lógicos) em pixels físicos: 16 × scale fracionário
GSETTINGS_SCHEMA_DIR=$D gsettings set \
  org.gnome.shell.extensions.blur-my-shell.applications corner-radius 16
```

- `dynamic-opacity=false`: o popup sempre tem foco, e com `true` o BMS apaga o
  blur da janela em foco.
- `static-blur=false`: o `static-blur` não renderiza aqui.
- `corner-radius`: precisa casar com `POPUP_RADIUS` (16) convertido pelo scale
  do monitor (a 1.25× → 20; a 2× → 32), senão os cantos do blur não acompanham
  a curva do card.

## 7. Painel do GNOME (extensão)

O ícone na bandeja (SNI) virou um indicador no painel, estilo MediaLine:
capa do álbum + "título · artista", ícone play/pause, e:

- clique esquerdo: abre o popup GTK (busca, fila, playlists, volume, seek)
- clique do meio: play/pause
- scroll: volume do app, com o OSD de volume do GNOME (igual ao MediaLine)
- clique direito: menu (abrir, tocar/pausar, próxima, anterior, sair)

Instalação (symlink para o repo):

```bash
./install-extension.sh
gnome-extensions enable ytmtray@yan
```

O shell **cacheia o módulo ESM**: mudou o `extension.js`, precisa
logout/login para carregar. Habilitar/desabilitar não recarrega.

Com a extensão ativa, o `run.sh` exporta `YTMTRAY_NO_TRAY=1` e o ícone SNI
não é criado (sem duplicidade). Para voltar ao tray: `YTMTRAY_NO_TRAY=0 ./run.sh`.

MediaLine e ytmtray mostram o mesmo player no painel ao mesmo tempo —
use um: `gnome-extensions disable medialine@funinkina.co.in`.

## 8. Integração com o desktop

- `.desktop`: `~/.local/share/applications/dev.yan.ytmtray.desktop`
- Autostart: `~/.config/autostart/ytmtray.desktop` (apague para desativar).
  Usa `run.sh --hidden` para o popup não abrir sozinho no login; o primeiro
  clique no ícone abre.
- Atalho que alterna o popup: **Super+Shift+Y** (custom keybinding
  `ytmtray toggle`). Mude em Configurações → Teclado → Atalhos personalizados.

## Testes

```bash
.venv/bin/python -m unittest discover -s tests
```

Cobrem lógica da fila e do backend, resolução de streams, mixer, parse de
faixas, autenticação, armazenamento, MPRIS e widgets GTK (quando há display).

## Estrutura

```
ytmtray/
  backend.py   fila + mpv (fachada para os colaboradores)
  core/        ytmusicapi, resolução de streams e mixer do PipeWire
    ytm.py       busca, playlists, paginação e cache de sessão
    streams.py   yt-dlp em subprocesso, cache TTL e singleflight
    mixer.py     volume do stream no PipeWire (Gvc)
    ipc.py       protocolo JSON/socket entre daemon e popup
    remote.py    RemoteBackend (fachada IPC usada pelo popup)
  storage.py   escrita atômica, cache de capas e caminhos de configuração
  ui/          popup GTK4/libadwaita
    popup.py     janela, CSS, Revealer, atalhos, state.json
    player.py    capa, controles e progresso
    search.py    busca, chips, detalhe, menu ⋯
    queue.py     fila, hover, drag and drop
    playlists.py login e lista da biblioteca
    playlist_detail.py detalhe paginado com filtro e ordenação
    widgets.py   componentes compartilhados (TrackRow, CollectionRow, ...)
    common.py    constantes, CSS e utilidades
  tray.py      ícone StatusNotifierItem (trayer)
  mpris.py     MPRIS (teclas de mídia, widget do GNOME)
  auth.py      gera browser.json
  main.py      daemon (--daemon) e Gtk.Application do popup (--popup)
run.sh         launcher (venv)
```

## Solução de problemas

- **"Requested format is not available" / 403**: PO token ausente ou `yt-dlp`
  antigo. Refaça o passo 3 e atualize o yt-dlp do venv.
- **Ícone não aparece**: confirme `gnome-extensions list --enabled | grep appindicator`
  e `busctl --user list | grep StatusNotifierItem`.
- **Sem MPRIS**: `busctl --user get-property org.mpris.MediaPlayer2.ytmtray ...`.
- **Popup não abre com o atalho**: rode `./run.sh` no terminal e veja o log.

A extensão GNOME Shell que ancora o popup no painel já existe em
`gnome-extension/ytmtray@yan/` (instalação na seção 7).
