"""Settings and paths for batchdl."""
import json
import os
import threading

VERSION = "1.2.0"

HOME = os.path.expanduser("~")
if os.name == "nt":  # %APPDATA%\batchdl for settings, %LOCALAPPDATA%\batchdl for state
    _CONFIG_BASE = os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")
    _DATA_BASE = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
else:
    _CONFIG_BASE = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
    _DATA_BASE = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")
CONFIG_DIR = os.environ.get("BATCHDL_CONFIG_DIR") or os.path.join(_CONFIG_BASE, "batchdl")
DATA_DIR = os.environ.get("BATCHDL_DATA_DIR") or os.path.join(_DATA_BASE, "batchdl")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
DB_PATH = os.path.join(DATA_DIR, "state.db")
# The socket and pid file can live apart from the data (the container keeps them in /run,
# off network or FUSE file systems that may not support sockets or locks).
RUN_DIR = os.environ.get("BATCHDL_RUN_DIR") or DATA_DIR
SOCKET_PATH = os.path.join(RUN_DIR, "daemon.sock")
TCP_PORT_FILE = os.path.join(RUN_DIR, "daemon.port")  # Windows: port and access token
LOG_PATH = os.path.join(DATA_DIR, "batchdl.log")
PID_PATH = os.path.join(RUN_DIR, "daemon.pid")

# key -> (default, type, label, help)
# type is one of: int, float, str, bool, choice:<a|b|c>, path, headers
SCHEMA = {
    # Download config
    "max_concurrent": (2, "int", "Max concurrent downloads",
                       "Total files downloading at once, across all runs."),
    "max_per_host": (2, "int", "Max connections per host",
                     "Cap per server. Keep low (1-2) for mirrors that send 429 Too Many Requests."),
    "requests_per_sec": (1.0, "float", "Requests per second (per host)",
                         "Spacing between new HTTP requests to one server, including folder listings."),
    "max_retries": (10, "int", "Max retries (HTTP errors)",
                    "Retries for HTTP errors like 429/5xx before a file is marked failed. "
                    "Network drops always retry and never count toward this."),
    "retry_base_delay": (5.0, "float", "Retry base delay (s)",
                         "First wait after an error; doubles each retry."),
    "retry_max_delay": (300.0, "float", "Retry max delay (s)",
                        "Longest wait between retries."),
    "bandwidth_limit_kbps": (0, "int", "Bandwidth limit (KiB/s, 0=off)",
                             "Global download speed cap."),
    "connect_timeout": (30, "int", "Network timeout (s)",
                        "Give up on a stalled connection after this long, then retry."),
    "existing_files": ("skip", "choice:skip|overwrite|rename", "Existing files",
                       "skip: keep files that already exist with the right size. "
                       "overwrite: always download again. rename: save as 'name (1).ext'."),
    "probe_sizes": (True, "bool", "Look up file sizes up front",
                    "Ask the server for each file's size while listing, for accurate totals, "
                    "ETA and disk-space checks. Costs one small request per file."),
    # Settings
    "output_dir": (os.environ.get("BATCHDL_OUTPUT_DIR", ""), "path", "Default output directory",
                   "Empty means the directory you start batchdl from."),
    "editor": ("", "str", "Editor",
               "Command used to edit URL lists. Empty: $VISUAL, $EDITOR, then nano/vim/vi (Notepad on Windows)."),
    "user_agent": ("batchdl/" + VERSION, "str", "User-Agent", "Sent with every request."),
    "headers": ([], "headers", "Extra HTTP headers",
                "Extra 'Name: value' headers, e.g. a Cookie, separated by ';;'."),
    "auth_user": ("", "str", "HTTP basic auth user", "Leave empty if the mirror uses IP access."),
    "auth_pass": ("", "secret", "HTTP basic auth password", "Stored in config.json (mode 600)."),
    "disk_margin_gb": (2.0, "float", "Keep free disk space (GiB)",
                       "Pause a run instead of filling the disk past this margin."),
    "keep_part_on_remove": (False, "bool", "Keep .part files on remove",
                            "When removing a URL or file from a run, keep its partial download."),
    "checkpoint_mb": (8, "int", "Checkpoint every (MiB)",
                      "How often partial downloads are flushed to disk and recorded."),
    "keep_awake": (True, "bool", "Keep the PC awake while downloading",
                   "Windows only: stops sleep while files are downloading. The screen can still "
                   "turn off. Has no effect on Linux."),
    "ascii_ui": (False, "bool", "ASCII-only interface", "Use plain characters if boxes look broken."),
    "theme": ("cyan", "choice:cyan|blue|green|magenta|yellow|high-contrast|light|mono",
              "Color theme", "Highlight color of the interface. Uses your terminal's own palette. "
              "light: for terminals with a light background. high-contrast: white highlights. "
              "mono: no colors, reverse video only."),
}

DOWNLOAD_KEYS = ["max_concurrent", "max_per_host", "requests_per_sec", "max_retries",
                 "retry_base_delay", "retry_max_delay", "bandwidth_limit_kbps",
                 "connect_timeout", "existing_files", "probe_sizes"]
SETTINGS_KEYS = ["editor", "user_agent", "headers", "auth_user", "auth_pass",
                 "disk_margin_gb", "keep_part_on_remove", "checkpoint_mb", "theme", "ascii_ui"]
if os.name == "nt":
    SETTINGS_KEYS.insert(SETTINGS_KEYS.index("theme"), "keep_awake")

_lock = threading.Lock()


def defaults():
    return {k: (list(v[0]) if isinstance(v[0], list) else v[0]) for k, v in SCHEMA.items()}


def coerce(key, value):
    """Convert a value (often a string typed in the UI) to the key's type. Raises ValueError."""
    typ = SCHEMA[key][1]
    if typ == "int":
        v = int(str(value).strip())
        if v < 0:
            raise ValueError("must be 0 or more")
        if key in ("max_concurrent", "max_per_host", "checkpoint_mb", "connect_timeout") and v < 1:
            raise ValueError("must be at least 1")
        return v
    if typ == "float":
        v = float(str(value).strip())
        if v < 0:
            raise ValueError("must be 0 or more")
        if key == "requests_per_sec" and v <= 0:
            raise ValueError("must be more than 0")
        return v
    if typ == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on", "y")
    if typ.startswith("choice:"):
        opts = typ.split(":", 1)[1].split("|")
        if value not in opts:
            raise ValueError("must be one of " + ", ".join(opts))
        return value
    if typ == "headers":
        if isinstance(value, list):
            items = value
        else:
            items = [h.strip() for h in str(value).split(";;")]
        out = []
        for h in items:
            if not h:
                continue
            if ":" not in h:
                raise ValueError("header '%s' needs 'Name: value'" % h)
            out.append(h)
        return out
    if typ == "path":
        v = str(value).strip()
        return os.path.abspath(os.path.expanduser(v)) if v else ""
    return str(value)


def load():
    cfg = defaults()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k, v in data.items():
            if k in SCHEMA:
                try:
                    cfg[k] = coerce(k, v)
                except (ValueError, TypeError):
                    pass
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        pass
    return cfg


def save(cfg):
    with _lock:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({k: cfg[k] for k in SCHEMA if k in cfg}, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)


def display(key, value):
    typ = SCHEMA[key][1]
    if typ == "secret":
        return "********" if value else "(not set)"
    if typ == "bool":
        return "on" if value else "off"
    if typ == "headers":
        return ";; ".join(value) if value else "(none)"
    if typ == "path":
        return value or "(current directory)"
    if key == "bandwidth_limit_kbps" and not value:
        return "off"
    if key == "editor" and not value:
        return "(auto)"
    return str(value)


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    os.makedirs(RUN_DIR, exist_ok=True)
    for d in {DATA_DIR, RUN_DIR}:
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
