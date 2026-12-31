#!/usr/bin/python3
"""Abre o ytmtray numa tela virtual isolada e o usa como uma pessoa usaria.

Cada comando é um processo separado; a sessão fica aberta entre eles até `fechar`.
Usa o Python do sistema, que tem o Atspi, e abre o app com o .venv do projeto.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import warnings
import wave
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)

PROJETO = Path(__file__).resolve().parents[3]
CASA = Path.home() / ".cache" / "ytmtray-verify"
# Uma sessão por cópia do projeto: duas cópias podem rodar lado a lado.
SESSAO = CASA / f"sessao-{str(PROJETO).strip('/').replace('/', '-')[-80:]}.json"
APP = "dev.yan.ytmtray"
SEGUNDOS_FAIXA = 60
MPRIS = "org.mpris.MediaPlayer2.ytmtray"

# Som próprio com uma saída nula: anda no tempo certo e não chega às caixas.
SAIDA_NULA = """context.objects = [ { factory = adapter args = {
  factory.name = support.null-audio-sink node.name = nula media.class = Audio/Sink
  audio.position = [ FL FR ] object.linger = true } } ]
"""
# Sem acesso às placas de som, câmeras e Bluetooth do PC.
SEM_PLACAS = """wireplumber.profiles = { main = {
  hardware.audio = disabled hardware.bluetooth = disabled hardware.video-capture = disabled
} }
"""
# No lugar do yt-dlp: devolve sempre o mesmo áudio local. O YouTube barra quem pede muitas
# faixas, e o teste não pode depender disso. Busca, capas e rádio continuam reais.
YTDLP = """#!/bin/sh
printf '{{"url": "%s", "http_headers": {{}}}}\\n' '{}'
"""
# Barramento de sistema próprio e vazio: a tela virtual não fala com o GDM nem com a rede do PC.
SISTEMA = """<busconfig><listen>unix:path={}</listen><policy context="default">
<allow user="*"/><allow own="*"/><allow send_destination="*"/><allow receive_sender="*"/>
</policy></busconfig>
"""
DENTRO = """
echo "$DBUS_SESSION_BUS_ADDRESS" > "$XDG_RUNTIME_DIR/barramento"
dbus-daemon --nofork --config-file="$XDG_RUNTIME_DIR/sistema.conf" &
until [ -S "$XDG_RUNTIME_DIR/sistema" ]; do sleep 0.05; done
gsettings set org.gnome.desktop.interface toolkit-accessibility true
gsettings set org.gnome.desktop.interface color-scheme prefer-dark
gsettings set org.gnome.desktop.interface gtk-theme Yaru-dark
gsettings set org.gnome.desktop.interface icon-theme Yaru
gsettings set org.gnome.desktop.notifications show-banners false
pipewire > "$XDG_RUNTIME_DIR/som.log" 2>&1 &
until [ -S "$XDG_RUNTIME_DIR/pipewire-0" ]; do sleep 0.05; done
wireplumber >> "$XDG_RUNTIME_DIR/som.log" 2>&1 &
pipewire-pulse >> "$XDG_RUNTIME_DIR/som.log" 2>&1 &
gnome-shell --headless --wayland --no-x11 --virtual-monitor 1280x800 \\
  --wayland-display tela > "$XDG_RUNTIME_DIR/shell.log" 2>&1 &
wait
"""


def ambiente(base: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(base / "casa"),
        "XDG_RUNTIME_DIR": str(base / "run"),
        "XDG_CURRENT_DESKTOP": "GNOME",
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "WAYLAND_DISPLAY": "tela",
        "GDK_BACKEND": "wayland",
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={base}/run/sistema",
        # O mesmo que o run.sh define.
        "YTMTRAY_NO_TRAY": "1",
        "MALLOC_ARENA_MAX": "2",
        "GSK_RENDERER": "cairo",
    }


def erro(texto: str) -> None:
    raise SystemExit(f"ERRO: {texto}")


def lida() -> dict:
    if not SESSAO.exists():
        erro("nenhuma sessão aberta. Rode `abrir` antes.")
    return json.loads(SESSAO.read_text())


def processos(base: str) -> list[int]:
    """Só os processos desta sessão: os que nasceram com a pasta dela no ambiente."""
    marca = f"XDG_RUNTIME_DIR={base}/run".encode()
    achados = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == os.getpid():
            continue
        try:
            if marca in (p / "environ").read_bytes().split(b"\0"):
                achados.append(int(p.name))
        except OSError:
            continue
    return achados


def do_app(base: str) -> list[tuple[int, str]]:
    saida = []
    for pid in processos(base):
        try:
            args = Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")
        except OSError:
            continue
        if "ytmtray.main" in args:
            saida.append((pid, "daemon" if "--daemon" in args else "popup"))
    return saida


def espera(condicao, segundos: float, passo: float = 0.2):
    fim = time.monotonic() + segundos
    while True:
        valor = condicao()
        if valor or time.monotonic() >= fim:
            return valor
        time.sleep(passo)


def anota(texto: str) -> None:
    """Todo comando fica registrado junto das fotos."""
    print(texto)
    if SESSAO.exists():
        hora = datetime.datetime.now().strftime("%H:%M:%S")
        with open(Path(lida()["provas"]) / "passos.log", "a", encoding="utf-8") as fh:
            fh.write(f"[{hora}] $ {' '.join(sys.argv[1:])}\n{texto}\n")


# ---------- interface ----------


def conecta():
    """Entra no barramento da sessão antes de carregar o Atspi."""
    s = lida()
    os.environ.update(ambiente(Path(s["base"])))
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = s["barramento"]
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    Atspi.init()
    return Atspi


def janela(Atspi):
    mesa = Atspi.get_desktop(0)
    mesa.clear_cache()
    for i in range(mesa.get_child_count()):
        app = mesa.get_child_at_index(i)
        if app is not None and app.get_name() == APP and app.get_child_count():
            return app
    return None


def visiveis(Atspi, raiz):
    """(profundidade, nó) do que está na tela, na ordem da interface."""
    pilha = [(0, raiz)]
    while pilha:
        k, no = pilha.pop()
        if no is None:
            continue
        try:
            if k and not no.get_state_set().contains(Atspi.StateType.SHOWING):
                continue
            yield k, no
            filhos = [no.get_child_at_index(i) for i in range(no.get_child_count())]
        except Exception:  # o nó sumiu enquanto a tela mudava
            continue
        pilha.extend((k + 1, f) for f in reversed(filhos))


ACOES = ("click", "activate", "toggle")


def acao_de(Atspi, no) -> int | None:
    for i in range(no.get_n_actions() if no.get_action_iface() else 0):
        if Atspi.Action.get_action_name(no, i) in ACOES:
            return i
    return None


def linhas(Atspi) -> list[tuple[str, str, object]]:
    """(tipo, texto, nó) do que uma pessoa enxerga ou pode acionar."""
    raiz = janela(Atspi)
    if raiz is None:
        erro("a janela do app não está aberta. Rode `doutor`.")
    saida = []
    linha = ""  # o nome da linha da lista já traz os textos de dentro dela
    for _k, no in visiveis(Atspi, raiz):
        nome = (no.get_name() or "").strip()
        tipo = no.get_role_name()
        if tipo in ("application", "frame") or not nome:
            continue
        if tipo == "list item":
            linha = nome
        if tipo == "label" and nome in linha or tipo == "button" and acao_de(Atspi, no) is None:
            continue
        marcas = no.get_state_set()
        for estado, texto in (
            (Atspi.StateType.CHECKED, "marcado"),
            (Atspi.StateType.PRESSED, "ligado"),
            (Atspi.StateType.SELECTED, "selecionado"),
        ):
            if marcas.contains(estado):
                tipo += f", {texto}"
        if not marcas.contains(Atspi.StateType.SENSITIVE) and acao_de(Atspi, no) is not None:
            tipo += ", desativado"
        saida.append((tipo, nome, no))
    return saida


def acha(Atspi, nome: str, vez: int, serve, em: str | None = None):
    """Primeiro o nome exato; se não houver, um que contenha o texto."""
    todos = linhas(Atspi)
    if em:  # só dentro da linha da lista que contém este texto
        inicio = [i for i, (t, n, _) in enumerate(todos)
                  if t.startswith("list item") and em.lower() in n.lower()]
        if not inicio:
            return None
        resto = todos[inicio[0] + 1:]
        fim = next((i for i, (t, _n, _) in enumerate(resto) if t.startswith("list item")), len(resto))
        todos = resto[:fim]
    achados = [no for _t, n, no in todos if n == nome and serve(no)]
    if not achados:
        achados = [no for _t, n, no in todos if nome.lower() in n.lower() and serve(no)]
    return achados[vez - 1] if len(achados) >= vez else None


class Teclado:
    """Teclas de verdade, pelo teclado virtual da tela isolada."""

    NOME = "org.gnome.Mutter.RemoteDesktop"

    def _chama(self, objeto, interface, metodo, args=None):
        return self.bus.call_sync(self.NOME, objeto, interface, metodo, args, None, 0, 5000, None)

    def __enter__(self):
        from gi.repository import Gio

        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        raiz = "/org/gnome/Mutter/RemoteDesktop"
        self.sessao = self._chama(raiz, self.NOME, "CreateSession").unpack()[0]
        self._chama(self.sessao, f"{self.NOME}.Session", "Start")
        return self

    def __exit__(self, *_):
        time.sleep(0.2)
        self._chama(self.sessao, f"{self.NOME}.Session", "Stop")

    def aperta(self, tecla: str) -> None:
        import gi

        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, GLib

        codigos = [Gdk.keyval_from_name(t) for t in tecla.split("+")]
        if Gdk.KEY_VoidSymbol in codigos:
            erro(f"tecla desconhecida: {tecla!r}. Exemplos: Return, Escape, Down, Control_L+f")
        for desce, ordem in ((True, codigos), (False, codigos[::-1])):
            for c in ordem:
                args = GLib.Variant("(ub)", (c, desce))
                self._chama(self.sessao, f"{self.NOME}.Session", "NotifyKeyboardKeysym", args)
                time.sleep(0.03)
        time.sleep(0.12)


def aciona_linha(Atspi, alvo) -> bool:
    """Linha de lista não tem ação própria: chega nela por Tab e setas e aperta Enter."""

    def itens():
        return [no for _t, _n, no in linhas(Atspi) if no.get_role() == Atspi.Role.LIST_ITEM]

    with Teclado() as teclado:
        for _ in range(60):
            todos = itens()
            if alvo not in todos:
                return False
            com_foco = [n for n in todos if n.get_state_set().contains(Atspi.StateType.FOCUSED)]
            if not com_foco:
                teclado.aperta("Tab")
            elif com_foco[0] == alvo:
                teclado.aperta("Return")
                return True
            else:
                desce = todos.index(com_foco[0]) < todos.index(alvo)
                teclado.aperta("Down" if desce else "Up")
    return False


# ---------- comandos ----------


def grava(arquivo: Path, texto: str) -> None:
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(texto)


def monta_python(base: Path) -> None:
    """Um .venv de fachada: os mesmos pacotes do projeto, com o yt-dlp trocado."""
    som = base / "faixa.wav"
    with wave.open(str(som), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * 8000 * SEGUNDOS_FAIXA)
    real, venv = PROJETO / ".venv", base / "venv"
    (venv / "bin").mkdir(parents=True)
    shutil.copy(real / "pyvenv.cfg", venv)
    (venv / "lib").symlink_to((real / "lib").resolve())
    (venv / "bin/python").symlink_to((real / "bin/python").resolve())
    grava(venv / "bin/yt-dlp", YTDLP.format(som))
    (venv / "bin/yt-dlp").chmod(0o755)


def abrir(_a) -> None:
    if SESSAO.exists():
        erro("já há uma sessão aberta para esta cópia. Rode `fechar` antes.")
    if not (PROJETO / ".venv/bin/python").exists():
        erro(f"{PROJETO}/.venv não existe")
    # Caminho curto: o socket do Wayland não aceita mais de 108 caracteres.
    base = Path(tempfile.mkdtemp(prefix="ytmv-", dir="/tmp"))
    for pasta in ("casa", "run"):
        (base / pasta).mkdir(mode=0o700)
    grava(base / "casa/.config/pipewire/pipewire.conf.d/nula.conf", SAIDA_NULA)
    grava(base / "casa/.config/wireplumber/wireplumber.conf.d/sem-placas.conf", SEM_PLACAS)
    monta_python(base)
    (base / "run/sistema.conf").write_text(SISTEMA.format(base / "run/sistema"))
    provas = CASA / "provas" / datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    provas.mkdir(parents=True)
    env = ambiente(base)
    fora = {k: v for k, v in env.items() if k != "WAYLAND_DISPLAY"}
    with open(base / "sessao.log", "w") as log:
        subprocess.Popen(
            ["dbus-run-session", "--", "bash", "-c", DENTRO],
            env=fora, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )
    CASA.mkdir(parents=True, exist_ok=True)
    s = {"base": str(base), "provas": str(provas), "barramento": ""}
    SESSAO.write_text(json.dumps(s))
    if not espera(lambda: (base / "run/tela").exists(), 20):
        fecha_tudo(s)
        erro(f"a tela virtual não abriu:\n{(base / 'run/shell.log').read_text()[-1500:]}")
    s["barramento"] = (base / "run/barramento").read_text().strip()
    SESSAO.write_text(json.dumps(s))
    abre_popup(s)
    Atspi = conecta()
    # Pronto quer dizer utilizável: a janela existe e já mostra controles.
    if not espera(lambda: janela(Atspi) and len(linhas(Atspi)) > 5, 20):
        texto = (base / "app.log").read_text()[-1500:]
        fecha_tudo(s)
        erro(f"o app não mostrou a janela:\n{texto}")
    fecha_visao_geral()
    # Sem um teclado ligado, a janela perde o foco e o popup se esconde.
    subprocess.Popen(
        [sys.executable, __file__, "_teclado"],
        env=os.environ | {"HOME": str(CASA.parents[1])},  # `conecta` trocou o HOME
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(0.5)
    anota(f"app aberto a partir de {PROJETO}\nprovas em {provas}")


def fecha_visao_geral() -> None:
    """O GNOME começa na visão geral, que cobre o popup e prende o teclado."""
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    args = GLib.Variant("(ssv)", ("org.gnome.Shell", "OverviewActive", GLib.Variant("b", False)))
    bus.call_sync(
        "org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Set",
        args, None, 0, 5000, None,
    )
    time.sleep(0.5)


def abre_popup(s: dict) -> None:
    env = ambiente(Path(s["base"])) | {"DBUS_SESSION_BUS_ADDRESS": s["barramento"]}
    with open(Path(s["base"]) / "app.log", "a") as log:
        subprocess.Popen(
            [f"{s['base']}/venv/bin/python", "-m", "ytmtray.main", "--popup"],
            cwd=PROJETO, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True,
        )


def popup(_a) -> None:
    """O mesmo que clicar no ícone do painel: abre ou esconde o popup."""
    abre_popup(lida())
    time.sleep(1.5)
    anota("popup aberto" if janela(conecta()) else "popup fechado")


def doutor(_a) -> None:
    s = lida()
    vivos = do_app(s["base"])
    certos = all(os.readlink(f"/proc/{p}/cwd") == str(PROJETO) for p, _ in vivos)
    commit = subprocess.run(
        ["git", "log", "-1", "--format=%h %s"], cwd=PROJETO, capture_output=True, text=True
    ).stdout.strip()
    sujo = subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJETO, capture_output=True, text=True
    ).stdout.strip()
    tipos = [t for _, t in vivos]
    itens = {
        "tela virtual aberta": (Path(s["base"]) / "run/tela").exists(),
        "daemon rodando": "daemon" in tipos,
        "popup rodando": "popup" in tipos,
        "código desta cópia": bool(vivos) and certos,
        "janela visível": janela(conecta()) is not None,
    }
    corpo = "\n".join(f"{'ok ' if v else 'NÃO'} {k}" for k, v in itens.items())
    anota(f"{corpo}\ncommit: {commit}{' (com mudança sem commit)' if sujo else ''}")
    if not all(itens.values()):
        raise SystemExit(1)


def _teclado(_a) -> None:
    conecta()
    with Teclado() as teclado:
        teclado.aperta("Shift_L")
        signal.pause()


def ver(_a) -> None:
    anota("\n".join(f"{t}: {n}" for t, n, _ in linhas(conecta())))


def clicar(a) -> None:
    Atspi = conecta()

    def serve(no):
        return acao_de(Atspi, no) is not None or no.get_role() == Atspi.Role.LIST_ITEM

    no = espera(lambda: acha(Atspi, a.nome, a.vez, serve, a.em), 5)
    if not no:
        erro(f"nenhum controle clicável com o nome {a.nome!r}. Rode `ver`.")
    if not no.get_state_set().contains(Atspi.StateType.SENSITIVE):
        erro(f"{a.nome!r} está desativado")
    # Guarda o nome antes: o clique pode trocar o texto do botão.
    alvo = f"{no.get_role_name()} {no.get_name()!r}"
    i = acao_de(Atspi, no)
    if i is not None:
        Atspi.Action.do_action(no, i)
    elif not aciona_linha(Atspi, no):
        erro(f"não cheguei a {alvo} pelo teclado")
    time.sleep(0.6)
    anota(f"clicou em {alvo}{f', na linha {a.em!r}' if a.em else ''}")


def tecla(a) -> None:
    conecta()
    with Teclado() as teclado:
        teclado.aperta(a.tecla)
    time.sleep(0.6)
    anota(f"apertou {a.tecla}")


def escrever(a) -> None:
    Atspi = conecta()
    no = espera(lambda: acha(Atspi, a.campo, 1, lambda n: n.get_editable_text_iface()), 5)
    if not no:
        erro(f"nenhum campo de texto com o nome {a.campo!r}. Rode `ver`.")
    Atspi.EditableText.set_text_contents(no, a.texto)
    i = acao_de(Atspi, no)
    if i is not None:
        Atspi.Action.do_action(no, i)
    anota(f"escreveu {a.texto!r} em {no.get_name()!r} e confirmou")


def esperar(a) -> None:
    Atspi = conecta()

    def achou():
        tem = any(a.texto.lower() in n.lower() for _t, n, _ in linhas(Atspi))
        return tem != a.sumir

    ok = espera(achou, a.segundos)
    verbo = "sumiu" if a.sumir else "apareceu"
    if not ok:
        anota(f"FALHOU: {a.texto!r} não {verbo} em {a.segundos:g} s")
        raise SystemExit(1)
    anota(f"{verbo}: {a.texto!r}")


def som(_a) -> None:
    """O que o app diz ao sistema (MPRIS): confere o som sem depender da tela."""
    conecta()
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SESSION)

    def pega(campo):
        return bus.call_sync(
            MPRIS, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", ("org.mpris.MediaPlayer2.Player", campo)), None, 0, 5000, None,
        ).unpack()[0]

    antes = pega("Position")
    time.sleep(2)
    depois, meta = pega("Position"), pega("Metadata")
    anota(
        f"estado: {pega('PlaybackStatus')}\n"
        f"faixa: {meta.get('xesam:title', '-')} | {', '.join(meta.get('xesam:artist', [])) or '-'}"
        f" | {meta.get('mpris:length', 0) / 1e6:.0f} s\n"
        f"posição: {antes / 1e6:.1f} s -> {depois / 1e6:.1f} s em 2 s"
    )


def foto(a) -> None:
    s = lida()
    conecta()
    from gi.repository import Gio, GLib

    if not a.nome.replace("-", "").replace("_", "").isalnum():
        erro("nome da foto: só letras, números, - e _")
    destino = Path(s["provas"]) / f"{a.nome}.png"
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    # O GNOME só aceita foto pedida por um programa dele; nesta tela isolada, usamos o nome.
    bus.call_sync(
        "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
        GLib.Variant("(su)", ("org.gnome.SettingsDaemon.MediaKeys", 0)), None, 0, -1, None,
    )

    def tenta():
        try:
            return bus.call_sync(
                "org.gnome.Shell.Screenshot", "/org/gnome/Shell/Screenshot",
                "org.gnome.Shell.Screenshot", "Screenshot",
                GLib.Variant("(bbs)", (False, False, str(destino))), None, 0, 10000, None,
            ).unpack()[0]
        except GLib.Error as exc:
            if "not allowed" in exc.message:
                return False
            raise

    if not espera(tenta, 5) or not destino.exists():
        erro("a tela virtual recusou a foto")
    anota(f"foto em {destino}")


def fecha_tudo(s: dict) -> None:
    for sinal in (signal.SIGTERM, signal.SIGKILL):
        for pid in processos(s["base"]):
            try:
                os.kill(pid, sinal)
            except ProcessLookupError:
                pass
        if espera(lambda: not processos(s["base"]), 5):
            break
    shutil.rmtree(s["base"], ignore_errors=True)
    SESSAO.unlink(missing_ok=True)


def fechar(_a) -> None:
    s = lida()
    for nome in ("app.log", "casa/.cache/ytmtray/daemon.log"):
        origem = Path(s["base"]) / nome
        if origem.exists():
            shutil.copy(origem, Path(s["provas"]) / origem.name)
    anota("fechando")
    fecha_tudo(s)
    sobrou = processos(s["base"])
    print(f"fechado; processos restantes: {len(sobrou)}\nprovas em {s['provas']}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="comando", required=True)
    for nome, faz, ajuda in (
        ("abrir", abrir, "abre a tela virtual e o app"),
        ("doutor", doutor, "diz se a sessão serve para testar"),
        ("ver", ver, "lista o que está na tela"),
        ("som", som, "diz o que está tocando e se avança"),
        ("popup", popup, "abre ou esconde o popup, como o clique no painel"),
        ("fechar", fechar, "encerra tudo e guarda as provas"),
    ):
        sub.add_parser(nome, help=ajuda).set_defaults(faz=faz)
    c = sub.add_parser("clicar", help="aciona um controle pelo nome")
    c.add_argument("nome")
    c.add_argument("--vez", type=int, default=1, help="qual deles, se houver vários iguais")
    c.add_argument("--em", help="só dentro da linha da lista que contém este texto")
    c.set_defaults(faz=clicar)
    c = sub.add_parser("tecla", help="aperta uma tecla, como Escape ou Control_L+f")
    c.add_argument("tecla")
    c.set_defaults(faz=tecla)
    c = sub.add_parser("escrever", help="preenche um campo e confirma com Enter")
    c.add_argument("campo")
    c.add_argument("texto")
    c.set_defaults(faz=escrever)
    c = sub.add_parser("esperar", help="espera um texto aparecer ou sumir")
    c.add_argument("texto")
    c.add_argument("--segundos", type=float, default=15)
    c.add_argument("--sumir", action="store_true")
    c.set_defaults(faz=esperar)
    c = sub.add_parser("foto", help="guarda uma foto da tela")
    c.add_argument("nome")
    c.set_defaults(faz=foto)
    if sys.argv[1:] == ["_teclado"]:
        return _teclado(None)
    a = p.parse_args()
    a.faz(a)


if __name__ == "__main__":
    main()
