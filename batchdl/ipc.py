"""Daemon <-> client protocol: one JSON request line, one JSON reply line per connection.

Uses a Unix socket (mode 600) on Linux. Where AF_UNIX is unavailable (Windows, for
development only) it falls back to TCP on 127.0.0.1 with the port in a file.
"""
import json
import os
import socket
import socketserver
import threading

from . import config

HAS_UNIX = hasattr(socket, "AF_UNIX")


class DaemonNotRunning(Exception):
    pass


class RemoteError(Exception):
    pass


def _make_handler(dispatch):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                line = self.rfile.readline(16 * 1024 * 1024)
                if not line:
                    return
                req = json.loads(line.decode("utf-8"))
                try:
                    result = dispatch(req)
                    reply = {"ok": True, "result": result}
                except Exception as e:  # reported to the client, daemon keeps running
                    reply = {"ok": False, "error": str(e) or type(e).__name__}
                self.wfile.write((json.dumps(reply, default=str) + "\n").encode("utf-8"))
            except (OSError, ValueError):
                pass
    return Handler


if HAS_UNIX:
    class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True
else:
    _Server = None


class _TCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(dispatch):
    """Start the server in a background thread; returns the server object."""
    handler = _make_handler(dispatch)
    if HAS_UNIX:
        try:
            os.unlink(config.SOCKET_PATH)
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        try:
            srv = _Server(config.SOCKET_PATH, handler)
        finally:
            os.umask(old)
        os.chmod(config.SOCKET_PATH, 0o600)
    else:
        srv = _TCPServer(("127.0.0.1", 0), handler)
        with open(config.TCP_PORT_FILE, "w") as f:
            f.write(str(srv.server_address[1]))
    t = threading.Thread(target=srv.serve_forever, name="ipc", daemon=True)
    t.start()
    return srv


def shutdown(srv):
    srv.shutdown()
    srv.server_close()
    for p in (config.SOCKET_PATH, config.TCP_PORT_FILE):
        try:
            os.unlink(p)
        except OSError:
            pass


def _connect(timeout):
    if HAS_UNIX:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(config.SOCKET_PATH)
        except (FileNotFoundError, ConnectionRefusedError, OSError) as e:
            s.close()
            raise DaemonNotRunning(str(e))
        return s
    try:
        with open(config.TCP_PORT_FILE) as f:
            port = int(f.read().strip())
    except (OSError, ValueError) as e:
        raise DaemonNotRunning(str(e))
    try:
        return socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError as e:
        raise DaemonNotRunning(str(e))


def call(cmd, timeout=15, **args):
    s = _connect(timeout)
    try:
        req = dict(args, cmd=cmd)
        s.sendall((json.dumps(req) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    except socket.timeout:
        raise RemoteError("daemon did not answer in time")
    except OSError as e:
        raise DaemonNotRunning(str(e))
    finally:
        s.close()
    if not buf:
        raise DaemonNotRunning("no reply")
    reply = json.loads(buf.decode("utf-8"))
    if not reply.get("ok"):
        raise RemoteError(reply.get("error") or "error")
    return reply.get("result")


def ping(timeout=2):
    try:
        return call("ping", timeout=timeout)
    except (DaemonNotRunning, RemoteError, ValueError):
        return None
