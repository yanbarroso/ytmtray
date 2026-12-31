"""IPC local entre o daemon (backend + mpv) e o popup sob demanda.

Mensagens são JSON por linha num socket Unix. O daemon só toca no Backend na
thread principal do GLib; as threads leitoras só fazem parse e agendam.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import socket
import stat
import threading

from gi.repository import GLib

from .ytm import Track

_TRACK_FIELDS = (
    "video_id",
    "title",
    "artist",
    "album",
    "duration",
    "thumbnail",
    "artist_id",
    "album_id",
)

_MAX_LINE = 4 * 1024 * 1024  # teto de uma linha JSON (meta de capa ~centenas de KB)

ASYNC_METHODS = frozenset({
    "search_all",
    "search_filter",
    "artist_tracks",
    "album_tracks",
    "check_auth",
    "refresh_playlists",
    "playlist_page",
    "fetch_bytes",
    "set_like",
    "add_to_playlist",
})

SYNC_METHODS = frozenset({
    "play_now",
    "play_radio",
    "play_tracks",
    "set_queue",
    "enqueue",
    "remove",
    "move",
    "play_next",
    "insert_next",
    "clear_queue",
    "next",
    "previous",
    "toggle",
    "seek",
    "set_shuffle",
    "set_repeat",
    "cycle_repeat",
    "stop",
    "set_volume",
    "is_liked",
    "pin_playlist",
    "abort_prefetch",
    "cancel_prefetch",
    "prefetch_playlist",
    "prefetch",
    "playlist_cached_tracks",
    "playlists_cached",
    "_set_cover_data",
    "update_snapshot",
})

_GET_FIELDS = frozenset({
    "playing",
    "duration",
    "time_pos",
    "volume",
    "snapshot",
    "current_index",
    "queue",
})


def socket_path() -> str:
    return os.path.join(GLib.get_user_runtime_dir(), "ytmtray.sock")


def encode(obj):
    """Converte tipos do app (Track, bytes, tuple) em JSON puro."""
    if isinstance(obj, Track):
        return {"__track__": {campo: getattr(obj, campo) for campo in _TRACK_FIELDS}}
    if isinstance(obj, bytes):
        return {"__bytes__": base64.b64encode(obj).decode("ascii")}
    if isinstance(obj, tuple):
        return {"__tuple__": [encode(v) for v in obj]}
    if isinstance(obj, list):
        return [encode(v) for v in obj]
    if isinstance(obj, dict):
        return {k: encode(v) for k, v in obj.items()}
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    raise TypeError(f"tipo não serializável: {type(obj).__name__}")


def decode(obj):
    """Reconstrói Track, bytes e tuple produzidos por encode()."""
    if isinstance(obj, dict):
        if "__track__" in obj:
            data = obj["__track__"]
            if isinstance(data, dict):
                return Track(**{campo: data.get(campo, "") for campo in _TRACK_FIELDS})
        if "__bytes__" in obj:
            return base64.b64decode(obj["__bytes__"])
        if "__tuple__" in obj:
            return tuple(decode(v) for v in obj["__tuple__"])
        return {k: decode(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [decode(v) for v in obj]
    return obj


class _Connection:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lock = threading.Lock()
        self.closed = False


class IpcServer:
    def __init__(self, backend, path: str | None = None, *, on_preload=None):
        self.backend = backend
        self._on_preload = on_preload
        self.path = path or socket_path()
        self._sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._clients: list[_Connection] = []
        self._clients_lock = threading.Lock()
        self._handlers: list[tuple[str, object]] = []
        self._inode: tuple[int, int] | None = None
        if callable(getattr(backend, "connect", None)):
            try:
                hid = backend.connect("queue-changed", self._on_queue_changed)
                self._handlers.append(("queue-changed", hid))
                hid = backend.connect("error", self._on_error)
                self._handlers.append(("error", hid))
            except Exception:
                self._handlers.clear()

    def _probe_live(self) -> str:
        """live (responde __ping__), stale (recusado), foreign (outro dono), absent."""
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        try:
            try:
                probe.connect(self.path)
            except ConnectionRefusedError:
                return "stale"
            except FileNotFoundError:
                return "absent"
            except OSError:
                return "foreign"
            probe.sendall((json.dumps({"id": 0, "method": "__ping__"}) + "\n").encode())
            data = b""
            while b"\n" not in data and len(data) <= 65536:
                chunk = probe.recv(65536)
                if not chunk:
                    break
                data += chunk
            msg = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
            result = msg.get("result") if isinstance(msg, dict) else None
            return "live" if isinstance(result, dict) and "queue" in result else "foreign"
        except Exception:
            return "foreign"
        finally:
            probe.close()

    def start(self):
        pasta = os.path.dirname(self.path)
        if pasta:
            os.makedirs(pasta, exist_ok=True)
        sonda = self._probe_live()
        if sonda == "live":
            raise OSError("daemon já ativo")
        if sonda == "foreign":
            raise OSError("socket ocupado por outro processo")
        if sonda == "stale":
            try:
                if stat.S_ISSOCK(os.lstat(self.path).st_mode):
                    os.unlink(self.path)
            except FileNotFoundError:
                pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(self.path)
            os.chmod(self.path, 0o600)
            st = os.stat(self.path)
            sock.listen(16)
            sock.settimeout(0.2)
        except Exception:
            sock.close()
            raise
        self._inode = (st.st_dev, st.st_ino)
        self._sock = sock
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="ytm-ipc-accept", daemon=True
        )
        self._accept_thread.start()

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                sock, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn = _Connection(sock)
            with self._clients_lock:
                self._clients.append(conn)
            threading.Thread(
                target=self._read_loop, args=(conn,), name="ytm-ipc-conn", daemon=True
            ).start()

    def _read_loop(self, conn: _Connection):
        buf = b""
        try:
            while not self._stop.is_set():
                try:
                    chunk = conn.sock.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    if isinstance(msg, dict) and msg.get("method") == "__ping__":
                        # dono do socket responde na hora, sem ocupar a main loop
                        self._send(conn, {"id": msg.get("id"), "result": {"queue": []}})
                        continue
                    evt = threading.Event()
                    GLib.idle_add(self._dispatch, conn, msg, evt)
                    evt.wait(5.0)
                if len(buf) > _MAX_LINE:
                    break
        finally:
            with self._clients_lock:
                if conn in self._clients:
                    self._clients.remove(conn)
            with conn.lock:
                conn.closed = True
                try:
                    conn.sock.close()
                except OSError:
                    pass

    def _send(self, conn: _Connection, msg: dict):
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with conn.lock:
            if conn.closed:
                return
            try:
                conn.sock.sendall(data)
            except OSError:
                conn.closed = True

    def _dispatch(self, conn: _Connection, msg: dict, evt: threading.Event):
        try:
            req_id = msg.get("id")
            method = msg.get("method")
            args = decode(msg.get("args", []))
            kwargs = decode(msg.get("kwargs", {}))
            if not isinstance(args, list):
                args = list(args)
            if method == "__state__":
                self._send(conn, {"id": req_id, "result": encode(self._state())})
            elif method == "__set_auth__":
                self.backend.auth = args[0]
                self._send(conn, {"id": req_id, "result": encode(None)})
            elif method == "__preload_popup__" and self._on_preload is not None:
                self._on_preload()
                self._send(conn, {"id": req_id, "result": None})
            elif method == "__get__":
                nome = args[0]
                if nome not in _GET_FIELDS:
                    self._send(conn, {"id": req_id, "error": "unknown method"})
                else:
                    self._send(
                        conn,
                        {"id": req_id, "result": encode(getattr(self.backend, nome))},
                    )
            elif method in ASYNC_METHODS:
                self._dispatch_async(conn, req_id, method, args, kwargs)
            elif method in SYNC_METHODS:
                self._dispatch_sync(conn, req_id, method, args, kwargs)
            else:
                self._send(conn, {"id": req_id, "error": "unknown method"})
        except Exception as exc:
            self._send(conn, {"id": msg.get("id"), "error": type(exc).__name__})
        finally:
            evt.set()

    def _state(self) -> dict:
        return {
            "queue": list(self.backend.queue),
            "index": self.backend.current_index,
            "repeat": self.backend.repeat,
            "shuffle": self.backend.shuffle,
            "auth": self.backend.auth,
        }

    def _dispatch_async(self, conn, req_id, method, args, kwargs):
        def fail(exc):
            self._send(
                conn,
                {"type": "callback", "id": req_id, "result": None},
            )
            self._broadcast({"type": "error", "msg": type(exc).__name__})

        def done(result=None):
            try:
                encoded = encode(result)
            except Exception as exc:
                fail(exc)
                return
            self._send(
                conn,
                {"type": "callback", "id": req_id, "result": encoded},
            )

        try:
            fn = getattr(self.backend, method)
            fn(*args, done=done, **kwargs)
        except Exception as exc:
            fail(exc)

    def _dispatch_sync(self, conn, req_id, method, args, kwargs):
        try:
            if method == "set_volume":
                valor = args[0] if args else kwargs.get("value", 0)
                self.backend.volume = valor
                result = None
            else:
                result = getattr(self.backend, method)(*args, **kwargs)
        except Exception as exc:
            # só o tipo do erro: a mensagem pode conter caminho/token/segredo
            self._send(conn, {"id": req_id, "error": type(exc).__name__})
            return
        self._send(conn, {"id": req_id, "result": encode(result)})

    def _broadcast(self, msg: dict):
        with self._clients_lock:
            clients = list(self._clients)
        for conn in clients:
            self._send(conn, msg)

    def _on_queue_changed(self, *_args):
        self._broadcast({"type": "queue-changed"})

    def _on_error(self, *args):
        msg = args[-1] if args else ""
        self._broadcast({"type": "error", "msg": str(msg)})

    def stop(self):
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._accept_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        with self._clients_lock:
            clients = list(self._clients)
            self._clients.clear()
        for conn in clients:
            with conn.lock:
                conn.closed = True
                try:
                    conn.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    conn.sock.close()
                except OSError:
                    pass
        if callable(getattr(self.backend, "disconnect", None)):
            for _nome, hid in self._handlers:
                try:
                    self.backend.disconnect(hid)
                except Exception:
                    pass
        self._handlers.clear()
        if self._inode is not None:
            try:
                st = os.stat(self.path)
            except FileNotFoundError:
                pass
            else:
                if (st.st_dev, st.st_ino) == self._inode:
                    try:
                        os.unlink(self.path)
                    except FileNotFoundError:
                        pass
            self._inode = None


class IpcClient:
    def __init__(self, path: str | None = None):
        self.path = path or socket_path()
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._pending: dict[int, dict] = {}
        self._pending_lock = threading.Lock()
        self._callbacks: dict[int, object] = {}
        self._callbacks_lock = threading.Lock()
        self._inbox: queue.SimpleQueue = queue.SimpleQueue()
        self._next_id = 1
        self._id_lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._closed = False

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5.0)
        try:
            sock.connect(self.path)
        except Exception:
            sock.close()
            raise
        sock.settimeout(None)
        self._sock = sock
        self._closed = False
        self._reader = threading.Thread(
            target=self._read_loop, name="ytm-ipc-client", daemon=True
        )
        self._reader.start()

    def _new_id(self) -> int:
        with self._id_lock:
            novo = self._next_id
            self._next_id += 1
            return novo

    def _send(self, msg: dict):
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self._send_lock:
            if self._closed or self._sock is None:
                raise RuntimeError("closed")
            self._sock.sendall(data)

    def _read_loop(self):
        buf = b""
        try:
            while not self._closed:
                try:
                    chunk = self._sock.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    self._handle_message(msg)
                if len(buf) > _MAX_LINE:
                    break
        finally:
            self._closed = True
            self._fail_pending("closed")
            with self._callbacks_lock:
                pendentes = list(self._callbacks.items())
                self._callbacks.clear()
            for req_id, cb in pendentes:
                self._inbox.put({
                    "type": "callback",
                    "id": req_id,
                    "result": None,
                    "_callback": cb,
                })

    def _handle_message(self, msg: dict):
        tipo = msg.get("type")
        if tipo in ("callback", "queue-changed", "error"):
            if tipo == "callback":
                msg["result"] = decode(msg.get("result"))
                with self._callbacks_lock:
                    cb = self._callbacks.pop(msg.get("id"), None)
                if cb is not None:
                    msg["_callback"] = cb
            self._inbox.put(msg)
            return
        with self._pending_lock:
            entry = self._pending.pop(msg.get("id"), None)
        if entry is None:
            return
        if "error" in msg:
            entry["error"] = msg.get("error") or "Error"
        else:
            entry["result"] = decode(msg.get("result"))
        entry["event"].set()

    def _fail_pending(self, erro: str):
        with self._pending_lock:
            entries = list(self._pending.values())
            self._pending.clear()
        for entry in entries:
            entry["error"] = erro
            entry["event"].set()

    def call(self, method: str, *args, timeout: float = 30.0, **kwargs):
        req_id = self._new_id()
        entry = {"event": threading.Event(), "result": None, "error": None}
        with self._pending_lock:
            self._pending[req_id] = entry
        try:
            self._send({
                "id": req_id,
                "method": method,
                "args": encode(list(args)),
                "kwargs": encode(kwargs),
            })
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise
        if not entry["event"].wait(timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise RuntimeError("timeout")
        if entry["error"] is not None:
            raise RuntimeError(entry["error"])
        return entry["result"]

    def call_async(self, method: str, callback, *args, **kwargs):
        req_id = self._new_id()
        if callback is not None:
            with self._callbacks_lock:
                self._callbacks[req_id] = callback
        try:
            self._send({
                "id": req_id,
                "method": method,
                "args": encode(list(args)),
                "kwargs": encode(kwargs),
            })
        except Exception:
            with self._callbacks_lock:
                self._callbacks.pop(req_id, None)
            raise
        return req_id

    def drain(self) -> list:
        itens = []
        while True:
            try:
                msg = self._inbox.get_nowait()
            except queue.Empty:
                break
            tipo = msg.get("type")
            if tipo == "callback":
                cb = msg.get("_callback")
                if cb is None:
                    with self._callbacks_lock:
                        cb = self._callbacks.pop(msg.get("id"), None)
                itens.append(("callback", cb, msg.get("result")))
            elif tipo == "queue-changed":
                itens.append(("queue-changed",))
            elif tipo == "error":
                itens.append(("error", msg.get("msg", "")))
        return itens

    def close(self):
        self._closed = True
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._fail_pending("closed")
        thread = self._reader
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
