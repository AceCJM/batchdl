"""The optional web interface, served by the daemon itself.

Start it with `batchdl daemon --web [HOST:]PORT` or the BATCHDL_WEB environment variable.
BATCHDL_WEB_PASSWORD turns on a password (HTTP basic auth, any user name). The page is
static (webui/); everything else is a small JSON API over the daemon's own commands.
"""
import base64
import hmac
import json
import logging
import os
import re
import string
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config
from .editor import parse_urls

log = logging.getLogger("batchdl")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webui")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
}
# Settings the web page offers. Editor, theme and the like only apply to the terminal UI.
WEB_DOWNLOAD_KEYS = list(config.DOWNLOAD_KEYS)
WEB_SETTINGS_KEYS = list(config.CONNECTION_KEYS)
APPEARANCE_KEYS = ["web_theme", "web_accent"]
# Daemon commands the page may send as they are (POST /api/cmd).
COMMANDS = {"pause_run", "resume_run", "cancel_run", "retry_failed", "remove_source",
            "remove_file", "toggle_file", "set_run_concurrency", "rename_run", "delete_run"}
MAX_BODY = 4 * 1024 * 1024
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                "script-src 'self'; connect-src 'self'; frame-ancestors 'self'; "
                                "base-uri 'none'; form-action 'none'"),
}


class ApiError(Exception):
    def __init__(self, msg, status=400, extra=None):
        super().__init__(msg)
        self.status = status
        self.extra = extra or {}


def parse_listen(spec):
    """'8977' -> ('0.0.0.0', 8977); '127.0.0.1:8977'; '[::]:8977'."""
    spec = str(spec).strip()
    host, port = "0.0.0.0", spec
    if spec.startswith("["):
        host, _, port = spec[1:].partition("]")
        port = port.lstrip(":")
    elif ":" in spec:
        host, port = spec.rsplit(":", 1)
    port = int(port)
    if not 0 <= port <= 65535:
        raise ValueError("port out of range")
    return host or "0.0.0.0", port


def _browse_root():
    root = os.environ.get("BATCHDL_BROWSE_ROOT", "").strip()
    return os.path.realpath(root) if root else ""


def _allowed(path):
    root = _browse_root()
    if not root:
        return True
    real = os.path.realpath(path)
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _check_dir_arg(path, what="folder"):
    path = (path or "").strip()
    if not path:
        raise ApiError("Choose a %s" % what)
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        raise ApiError("Use a full path, starting with %s" % ("a drive letter" if os.name == "nt"
                                                               else "/"))
    path = os.path.abspath(path)
    if not _allowed(path):
        raise ApiError("Outside the allowed folder %s" % _browse_root())
    return path


MOUNTINFO = "/proc/self/mountinfo"
# File systems the container runtime sets up itself, never folders mapped from the host.
_SYSTEM_FS = {"proc", "sysfs", "tmpfs", "devpts", "mqueue", "cgroup", "cgroup2", "overlay",
              "shm", "devtmpfs", "securityfs", "debugfs", "tracefs", "binfmt_misc", "nsfs"}


def in_container():
    """Set by the Docker image, where only folders mapped into the container are visible."""
    return os.environ.get("BATCHDL_CONTAINER") == "1"


def mapped_folders():
    """Folders mapped into the container from the host, for shortcuts in the folder browser.
    Leaves out system mounts and batchdl's own appdata."""
    try:
        with open(MOUNTINFO, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    own = {os.path.realpath(config.CONFIG_DIR), os.path.realpath(config.DATA_DIR),
           os.path.realpath(config.RUN_DIR)}
    found = set()
    for line in lines:
        left, _, right = line.partition(" - ")
        fields, rest = left.split(), right.split()
        if len(fields) < 5 or not rest or rest[0] in _SYSTEM_FS:
            continue
        mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
        top = mp.split("/")[1] if mp.startswith("/") else ""
        if mp == "/" or top in ("proc", "sys", "dev", "etc", "run", "app"):
            continue
        if os.path.realpath(mp) in own or not os.path.isdir(mp) or not _allowed(mp):
            continue
        found.add(mp)
    return sorted(found, key=str.lower)


def browse(path):
    """List the subfolders of path. An empty path starts at the default output folder."""
    if not path:
        cfg = config.load()
        path = cfg["output_dir"] or _browse_root() or os.path.expanduser("~")
        while path and not os.path.isdir(path):  # start at the nearest folder that exists
            up = os.path.dirname(path)
            if up == path:
                break
            path = up
    if os.name == "nt" and path == "drives":
        drives = ["%s:\\" % d for d in string.ascii_uppercase if os.path.isdir("%s:\\" % d)]
        return {"path": "", "parent": None, "dirs": drives, "writable": False, "drives": True}
    path = _check_dir_arg(path)
    if not os.path.isdir(path):
        raise ApiError("Not a folder: %s" % path, 404)
    dirs = []
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_dir():
                        dirs.append(e.name)
                except OSError:
                    pass
    except OSError as e:
        raise ApiError("Cannot open %s: %s%s" % (path, e.strerror or e, config.run_as_note(e)))
    dirs.sort(key=str.lower)
    parent = os.path.dirname(path)
    if parent == path or not _allowed(parent):
        parent = "drives" if os.name == "nt" and not _browse_root() and parent == path else None
    res = {"path": path, "parent": parent, "dirs": dirs[:5000], "sep": os.sep,
           "writable": os.access(path, os.W_OK), "drives": False}
    res["saved"] = [p for p in config.load()["output_presets"] if _allowed(p["path"])]
    if in_container():
        res["container"] = True
        res["mapped"] = mapped_folders()
    return res


def config_view():
    cfg = config.load()

    def field(k):
        default, typ, label, help_ = config.SCHEMA[k]
        f = {"key": k, "label": label, "help": help_, "type": typ.split(":")[0]}
        if typ.startswith("choice:"):
            f["options"] = typ.split(":", 1)[1].split("|")
        if typ == "secret":
            f["value"], f["set"] = "", bool(cfg[k])
        elif typ == "headers":
            f["value"] = "\n".join(cfg[k])
            f["help"] = "Extra 'Name: value' headers sent with every request, one per line (e.g. a Cookie)."
        else:
            f["value"] = cfg[k]
        return f

    return {"download": [field(k) for k in WEB_DOWNLOAD_KEYS],
            "settings": [field(k) for k in WEB_SETTINGS_KEYS],
            "output_dir": cfg["output_dir"],
            "appearance": {"theme": cfg["web_theme"], "accent": cfg["web_accent"],
                           "themes": _choices("web_theme"), "accents": _choices("web_accent")},
            "presets": {"folders": cfg["output_presets"],
                        "download": [_preset_view(p) for p in cfg["download_presets"]],
                        "connection": [_preset_view(p) for p in cfg["connection_presets"]]},
            "active": {g: _active_preset(cfg, g) for g in config.PRESET_GROUPS}}


def _choices(key):
    return config.SCHEMA[key][1].split(":", 1)[1].split("|")


def _form_value(k, v):
    """A stored value as the page's form shows it."""
    typ = config.SCHEMA[k][1]
    if typ == "secret":
        return {"set": bool(v)}  # never sent to the browser
    if typ == "headers":
        return "\n".join(v)
    return v


def _preset_view(p):
    return {"name": p["name"], "values": {k: _form_value(k, v) for k, v in p["values"].items()}}


def _active_preset(cfg, group):
    """The preset whose values all match the current settings, if any."""
    for p in cfg[group + "_presets"]:
        if p["values"] and all(cfg.get(k) == v for k, v in p["values"].items()):
            return p["name"]
    return None


def _parse_value(cfg, k, v):
    """A value from the page's form, converted for storage. Raises ValueError or ApiError."""
    typ = config.SCHEMA[k][1]
    if typ == "secret":  # {"clear": true}, {"value": "..."}, or anything else to keep it
        if isinstance(v, dict):
            if v.get("clear"):
                return ""
            if v.get("value"):
                return str(v["value"])
        return cfg[k]
    if typ == "headers" and isinstance(v, str):
        v = [h.strip() for h in v.splitlines()]
    if k == "output_dir" and str(v).strip():
        v = _check_dir_arg(v)
    return config.coerce(k, v)


def save_config(values):
    if not isinstance(values, dict):
        raise ApiError("Expected an object of settings")
    cfg = config.load()
    errors = {}
    for k, v in values.items():
        if k not in WEB_DOWNLOAD_KEYS + WEB_SETTINGS_KEYS + APPEARANCE_KEYS + ["output_dir"]:
            errors[k] = "not a setting"
            continue
        try:
            cfg[k] = _parse_value(cfg, k, v)
        except (ValueError, TypeError) as e:
            errors[k] = str(e) or "invalid value"
        except ApiError as e:
            errors[k] = str(e)
    if errors:
        raise ApiError("Some settings were not saved", 400, {"errors": errors})
    config.save(cfg)
    return cfg


def _find(presets, name):
    for i, p in enumerate(presets):
        if p["name"].lower() == name.lower():
            return i
    return -1


def change_presets(data):
    """Save, rename, delete or apply a preset. Returns True if the settings changed (apply)."""
    kind, action = data.get("kind"), data.get("action")
    key = {"folders": "output_presets", "download": "download_presets",
           "connection": "connection_presets"}.get(kind)
    if not key or action not in ("save", "rename", "delete", "apply"):
        raise ApiError("Unknown preset action")
    cfg = config.load()
    presets = cfg[key]
    try:
        name = config.preset_name(data.get("name"))
    except ValueError as e:
        raise ApiError(str(e))
    i = _find(presets, name)
    if action != "save" and i < 0:
        raise ApiError("No preset named '%s'" % name, 404)
    if action == "save":
        if kind == "folders":
            new = {"name": name, "path": _check_dir_arg(data.get("path"), "folder")}
        else:
            values, errors = data.get("values") or {}, {}
            if not isinstance(values, dict):
                raise ApiError("Expected an object of settings")
            stored = {}
            for k in config.PRESET_GROUPS[kind]:
                try:
                    stored[k] = _parse_value(cfg, k, values[k]) if k in values else cfg[k]
                except (ValueError, TypeError, ApiError) as e:
                    errors[k] = str(e) or "invalid value"
            if errors:
                raise ApiError("Fix the highlighted settings first", 400, {"errors": errors})
            new = {"name": name, "values": stored}
        if i >= 0:
            presets[i] = new
        else:
            presets.append(new)
    elif action == "rename":
        try:
            new_name = config.preset_name(data.get("new_name"))
        except ValueError as e:
            raise ApiError(str(e))
        j = _find(presets, new_name)
        if j >= 0 and j != i:
            raise ApiError("There is already a preset named '%s'" % presets[j]["name"])
        presets[i]["name"] = new_name
    elif action == "delete":
        del presets[i]
    else:  # apply
        if kind == "folders":
            cfg["output_dir"] = _check_dir_arg(presets[i]["path"], "folder")
        else:
            cfg.update(presets[i]["values"])
    config.save(cfg)
    return action == "apply"


def tail_log(lines=200):
    try:
        with open(config.LOG_PATH, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 256 * 1024))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return data.splitlines()[-lines:]


def make_handler(dispatch, password=None):
    password = password or None

    class Handler(BaseHTTPRequestHandler):
        server_version = "batchdl"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep the daemon log for downloads
            pass

        # -- helpers ------------------------------------------------------
        def _send(self, status, body, ctype, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status, obj):
            body = json.dumps(obj, default=str).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8",
                       {"Cache-Control": "no-store"})

        def _authorized(self):
            if not password:
                return True
            h = self.headers.get("Authorization", "")
            if not h.startswith("Basic "):
                return False
            try:
                _, _, given = base64.b64decode(h[6:].strip()).decode("utf-8").partition(":")
            except (ValueError, UnicodeDecodeError):
                return False
            return hmac.compare_digest(given.encode("utf-8"), password.encode("utf-8"))

        def _deny(self):
            body = b"Password required"
            self._send(401, body, "text/plain; charset=utf-8",
                       {"WWW-Authenticate": 'Basic realm="batchdl", charset="UTF-8"'})

        def _same_origin(self):
            """Refuse writes from other sites: they cannot send our custom header without a
            CORS preflight (which we never answer), and their Origin would not match."""
            if self.headers.get("X-Batchdl") != "1":
                return False
            origin = self.headers.get("Origin")
            if origin:
                host = self.headers.get("Host", "")
                if urllib.parse.urlsplit(origin).netloc.lower() != host.lower():
                    return False
            return True

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError("Bad Content-Length")
            if n > MAX_BODY:
                raise ApiError("Request too large", 413)
            raw = self.rfile.read(n) if n else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                raise ApiError("Request body is not JSON")
            if not isinstance(data, dict):
                raise ApiError("Request body must be a JSON object")
            return data

        def _call(self, cmd, **kw):
            kw["cmd"] = cmd
            return dispatch(kw)

        # -- routing ------------------------------------------------------
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/api/health":
                return self._json(200, {"ok": True, "version": config.VERSION})
            if not self._authorized():
                return self._deny()
            if url.path in STATIC:
                return self._static(*STATIC[url.path])
            if not url.path.startswith("/api/"):
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            self._api(lambda: self._get(url.path, q))

        def do_POST(self):
            url = urllib.parse.urlsplit(self.path)
            if not self._authorized():
                return self._deny()
            if not self._same_origin():
                return self._json(403, {"error": "Request refused (cross-site or missing header)"})
            self._api(lambda: self._post(url.path, self._body()))

        def _static(self, name, ctype):
            try:
                with open(os.path.join(STATIC_DIR, name), "rb") as f:
                    body = f.read()
            except OSError:
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            self._send(200, body, ctype, {"Cache-Control": "no-cache"})

        def _api(self, fn):
            try:
                self._json(200, {"ok": True, "result": fn()})
            except ApiError as e:
                self._json(e.status, dict({"ok": False, "error": str(e)}, **e.extra))
            except (ValueError, KeyError, TypeError) as e:
                self._json(400, {"ok": False, "error": str(e) or e.__class__.__name__})
            except Exception as e:  # engine errors (EngineError) and the like
                if e.__class__.__name__ == "EngineError":
                    return self._json(400, {"ok": False, "error": str(e)})
                log.exception("web request %s %s failed", self.command, self.path)
                self._json(500, {"ok": False, "error": "Internal error: %s" % e})

        def _get(self, path, q):
            if path == "/api/status":
                st = self._call("status", which=q.get("which", "active"))
                st["password"] = bool(password)
                return st
            if path.startswith("/api/run/"):
                return self._call("run_detail", run_id=int(path.rsplit("/", 1)[1]))
            if path == "/api/events":
                rid = q.get("run_id")
                return self._call("events", run_id=int(rid) if rid else None,
                                  limit=min(2000, int(q.get("limit", 500))))
            if path == "/api/config":
                return config_view()
            if path == "/api/browse":
                return browse(q.get("path", ""))
            if path == "/api/log":
                return tail_log(min(2000, int(q.get("lines", 300))))
            if path == "/api/info":
                info = self._call("ping")
                info.update(config_dir=config.CONFIG_DIR, data_dir=config.DATA_DIR,
                            log_path=config.LOG_PATH, password=bool(password))
                return info
            raise ApiError("Not found", 404)

        def _post(self, path, data):
            if path == "/api/cmd":
                cmd = data.pop("cmd", None)
                if cmd not in COMMANDS:
                    raise ApiError("Unknown command")
                return self._call(cmd, **data)
            if path == "/api/runs":
                urls, bad = parse_urls(str(data.get("text", "")))
                if not urls:
                    raise ApiError("No valid http(s) URLs found", 400, {"bad": bad})
                out = _check_dir_arg(data.get("output_dir") or config.load()["output_dir"],
                                     "output folder")
                rid = self._call("create_run", name=data.get("name") or None, output_dir=out,
                                 urls=urls, start=bool(data.get("start", True)))
                return {"run_id": rid, "urls": len(urls), "bad": bad}
            if path == "/api/add_urls":
                urls, bad = parse_urls(str(data.get("text", "")))
                if not urls:
                    raise ApiError("No valid http(s) URLs found", 400, {"bad": bad})
                n = self._call("add_urls", run_id=int(data["run_id"]), urls=urls)
                return {"added": n, "bad": bad}
            if path == "/api/check_urls":
                urls, bad = parse_urls(str(data.get("text", "")))
                return {"urls": urls, "bad": bad}
            if path == "/api/config":
                save_config(data.get("values"))
                self._call("reload_config")
                return config_view()
            if path == "/api/presets":
                if change_presets(data):
                    self._call("reload_config")
                return config_view()
            if path == "/api/mkdir":
                parent = _check_dir_arg(data.get("path"))
                name = str(data.get("name", "")).strip()
                if not name or name in (".", "..") or "/" in name or os.sep in name:
                    raise ApiError("Enter a folder name")
                new = os.path.join(parent, name)
                try:
                    os.makedirs(new, exist_ok=True)
                except OSError as e:
                    raise ApiError("Cannot create %s: %s%s" % (new, e.strerror or e,
                                                              config.run_as_note(e)))
                return {"path": new}
            raise ApiError("Not found", 404)

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"


class _Server6(_Server):
    address_family = __import__("socket").AF_INET6


def serve(spec, dispatch, password=None):
    """Start the web server in a background thread and return it."""
    host, port = parse_listen(spec)
    if password is None:
        password = os.environ.get("BATCHDL_WEB_PASSWORD", "")
    srv = (_Server6 if ":" in host else _Server)((host, port), make_handler(dispatch, password))
    threading.Thread(target=srv.serve_forever, name="web", daemon=True).start()
    log.info("web interface on http://%s:%d/%s", host if host not in ("0.0.0.0", "::") else
             "<this machine>", srv.server_address[1], " (password on)" if password else "")
    if not password and host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("web interface has no password; set BATCHDL_WEB_PASSWORD to add one")
    return srv
