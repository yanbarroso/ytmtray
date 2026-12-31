"""Ponto de entrada: daemon (backend + mpv) e popup sob demanda (dev.yan.ytmtray)."""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from .core.ipc import IpcClient, IpcServer  # noqa: E402
from .core.remote import RemoteBackend  # noqa: E402

DAEMON_LOG = os.path.expanduser("~/.cache/ytmtray/daemon.log")


def apply_gtk_theme():
    """Respeita o tema do sistema.

    No Ubuntu o GTK4 já aplica Yaru pelo GtkSettings (o gresource do tema é
    carregado só nesse caminho). Forçar GTK_THEME quebra o @import do
    gresource, então só usamos GTK_THEME se pedido em YTMTRAY_GTK_THEME.
    """
    forced = os.environ.get("YTMTRAY_GTK_THEME")
    if forced:
        os.environ["GTK_THEME"] = forced


def _spawn_daemon():
    os.makedirs(os.path.dirname(DAEMON_LOG), exist_ok=True)
    fd = os.open(DAEMON_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.chmod(DAEMON_LOG, 0o600)
    except OSError:
        pass
    try:
        subprocess.Popen(
            [sys.executable, "-m", "ytmtray.main", "--daemon"],
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
        )
    finally:
        os.close(fd)


def _daemon_alive() -> bool:
    """Probe real: exige round-trip __state__ curto, não só connect."""
    client = IpcClient()
    try:
        client.connect()
        client.call("__state__", timeout=0.5)
        return True
    except Exception:
        return False
    finally:
        client.close()


def _ensure_daemon():
    """Garante o daemon vivo; probe+spawn+wait serializados por flock (~3 s)."""
    pasta = GLib.get_user_runtime_dir()
    os.makedirs(pasta, exist_ok=True)
    try:
        fd = os.open(
            os.path.join(pasta, "ytmtray.lock"),
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        fd = None
    try:
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        if _daemon_alive():
            return
        _spawn_daemon()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if _daemon_alive():
                return
            time.sleep(0.1)
        raise RuntimeError("daemon não iniciou")
    finally:
        if fd is not None:
            os.close(fd)


def _spawn_popup_process(hidden=False):
    """Abre (ou alterna) o popup; hidden=True só o deixa pronto, escondido."""
    try:
        subprocess.Popen(
            [sys.executable, "-m", "ytmtray.main", "--popup"]
            + (["--hidden"] if hidden else []),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as exc:
        print(f"ytmtray: popup: {type(exc).__name__}: {exc}", file=sys.stderr)


class Application(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="dev.yan.ytmtray",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._popup = None
        self._autoplay_query = None
        self._start_hidden = False
        self._preload_id = 0
        self._shown_at = 0.0

    def do_shutdown(self):
        if getattr(self, "backend", None) is not None:
            self.backend.close()

    def do_activate(self):
        if self._popup is None:
            from .ui import Popup

            _ensure_daemon()
            self.backend = RemoteBackend()
            self._popup = Popup(self, self.backend)
            self._popup._on_hide = self.quit
            self._popup._on_rest = self._rest
            # --hidden: a extensão pede ao abrir o compacto; o clique só mostra
            if self._start_hidden:
                self._popup.prepare()
                self._rest()
            else:
                self._show_popup()
            if self._autoplay_query:
                self._autoplay(self._autoplay_query)
        else:
            self._toggle_from_activate()

    def _rest(self):
        """Popup pronto e escondido, à espera do próximo clique."""
        self.backend.set_idle(True)
        self._preload_until = time.monotonic() + PRELOAD_TTL_S
        self._preload_id = GLib.timeout_add_seconds(2, self._preload_tick)

    def _preload_tick(self):
        """Escondido e sem uso, ou sem daemon, não vale a memória: encerra."""
        if self.backend.alive and time.monotonic() < self._preload_until:
            return True
        self._preload_id = 0
        self.quit()
        return False

    def _show_popup(self):
        if self._preload_id:
            GLib.source_remove(self._preload_id)
            self._preload_id = 0
            self.backend.set_idle(False)
        self._popup.show_popup()
        self._shown_at = time.monotonic()

    def _toggle_from_activate(self):
        """Clique no indicador: alterna, mas ignora o 2º clique do clique duplo.

        Abrir é idempotente durante a janela de clique duplo; um Activate
        imediato depois de abrir não pode esconder o popup recém-mostrado.
        """
        if self._popup.get_visible():
            if time.monotonic() - self._shown_at < ACTIVATE_DEBOUNCE_S:
                return
            self._popup.hide_popup()
            quit_fn = getattr(self, "quit", None)
            if callable(quit_fn):
                quit_fn()
        else:
            self._show_popup()

    def _autoplay(self, query: str):
        """--play "termo": toca o primeiro resultado (útil pra testar/smoke)."""
        def play(result):
            songs = result[0] if result else []
            if songs:
                self.backend.play_radio(songs[0])

        self.backend.search_all(query, play)


ACTIVATE_DEBOUNCE_S = 0.4
PRELOAD_TTL_S = 60


def _snapshot_delay(playing: bool, has_track: bool) -> int:
    """Intervalo do snapshot: 500 ms tocando, 1 s pausado, 2 s ocioso."""
    if playing:
        return 500
    return 1000 if has_track else 2000


def _schedule_snapshot(backend):
    """Atualiza o snapshot (MPRIS) no ritmo certo: rápido só tocando."""
    backend.update_snapshot()
    atraso = _snapshot_delay(
        bool(backend.snapshot.get("playing")),
        backend.current is not None,
    )
    GLib.timeout_add(atraso, _schedule_snapshot, backend)
    return False


def _daemon_main():
    from . import mpris
    from .backend import CONFIG_DIR, Backend

    backend = Backend()
    backend.restore_player_state(
        os.path.join(CONFIG_DIR, "player-state.json"),
        legacy=os.path.join(CONFIG_DIR, "state.json"),
    )
    loop = GLib.MainLoop()

    def quit_fn():
        GLib.idle_add(loop.quit)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: quit_fn())

    server = IpcServer(
        backend, on_preload=lambda: _spawn_popup_process(hidden=True))
    try:
        server.start()
        mpris.start(backend, on_quit=quit_fn)
        # com a extensão do painel, o SNI vira redundante: YTMTRAY_NO_TRAY=1
        if os.environ.get("YTMTRAY_NO_TRAY") != "1":
            try:
                from . import tray

                tray.start(
                    on_toggle=_spawn_popup_process,
                    on_quit=quit_fn,
                    backend=backend,
                )
            except Exception as exc:
                print(f"ytmtray: tray: {type(exc).__name__}: {exc}", file=sys.stderr)
        _schedule_snapshot(backend)
        loop.run()
    finally:
        backend.close()
        server.stop()
    return 0


def _split_args(
    argv: list[str],
) -> tuple[list[str], str | None, bool, bool, bool]:
    """Separa --play, --hidden, --daemon e --popup dos argumentos do Gtk.Application."""
    args = [argv[0]]
    query = None
    hidden = False
    daemon = False
    popup = False
    i = 1
    while i < len(argv):
        if argv[i] == "--play" and i + 1 < len(argv):
            query = argv[i + 1]
            i += 2
            continue
        if argv[i] == "--hidden":
            hidden = True
            i += 1
            continue
        if argv[i] == "--daemon":
            daemon = True
            i += 1
            continue
        if argv[i] == "--popup":
            popup = True
            i += 1
            continue
        args.append(argv[i])
        i += 1
    return args, query, hidden, daemon, popup


def main(argv=None):
    raw = list(argv if argv is not None else sys.argv)
    if "--ensure-daemon" in raw[1:]:
        _ensure_daemon()
        return 0
    args, query, hidden, daemon, _popup = _split_args(raw)
    if daemon:
        return _daemon_main()
    apply_gtk_theme()
    GLib.set_prgname("dev.yan.ytmtray")
    GLib.set_application_name("YouTube Music")
    app = Application()
    app._autoplay_query = query
    app._start_hidden = hidden
    if hidden:
        # já há um popup: ativá-lo daqui o mostraria sem ninguém pedir
        app.register(None)
        if app.get_is_remote():
            return 0
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
