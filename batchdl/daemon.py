"""The background process: owns the database and the download engine."""
import logging
import logging.handlers
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import config, ipc
from .db import DB
from .engine import Engine

log = logging.getLogger("batchdl")


def _setup_logging(foreground):
    config.ensure_dirs()
    log.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(config.LOG_PATH, maxBytes=2 * 1024 * 1024,
                                              backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(fh)
    if foreground:
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        log.addHandler(sh)


def _single_instance():
    """Hold an exclusive lock on the pid file for the daemon's lifetime."""
    fh = open(config.PID_PATH, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(1 << 20)  # lock one byte well past the pid, so the pid stays readable
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def make_dispatch(engine, db, stop):
    """The command handler shared by the local socket and the web interface."""
    def dispatch(req):
        cmd = req.get("cmd")
        a = req
        if cmd == "ping":
            return {"pid": os.getpid(), "version": config.VERSION, "uptime": time.time() - engine.started}
        if cmd == "status":
            return engine.status(a.get("which", "all"))
        if cmd == "run_detail":
            return engine.run_detail(int(a["run_id"]))
        if cmd == "create_run":
            return engine.create_run(a.get("name"), a["output_dir"], a["urls"], a.get("start", True))
        if cmd == "add_urls":
            return engine.add_urls(int(a["run_id"]), a["urls"])
        if cmd == "pause_run":
            return engine.pause_run(int(a["run_id"]))
        if cmd in ("resume_run", "start_run"):
            return engine.resume_run(int(a["run_id"]))
        if cmd == "cancel_run":
            return engine.cancel_run(int(a["run_id"]))
        if cmd == "retry_failed":
            return engine.retry_failed(int(a["run_id"]))
        if cmd == "remove_source":
            return engine.remove_source(int(a["source_id"]))
        if cmd == "remove_file":
            return engine.remove_file(int(a["file_id"]))
        if cmd == "toggle_file":
            return engine.toggle_file(int(a["file_id"]))
        if cmd == "set_run_concurrency":
            return engine.set_run_concurrency(int(a["run_id"]), a.get("value"))
        if cmd == "rename_run":
            return engine.rename_run(int(a["run_id"]), a.get("name", ""))
        if cmd == "delete_run":
            return engine.delete_run(int(a["run_id"]), bool(a.get("delete_parts", True)))
        if cmd == "events":
            rid = a.get("run_id")
            return db.events(int(rid) if rid is not None else None, int(a.get("limit", 500)))
        if cmd == "reload_config":
            engine.reload_config()
            return True
        if cmd == "shutdown":
            stop.set()
            return True
        raise ValueError("unknown command %r" % cmd)

    return dispatch


def run(foreground=True, web=None):
    _setup_logging(foreground)
    lock = _single_instance()
    if lock is None:
        print("batchdl daemon is already running", file=sys.stderr)
        return 1
    db = DB(config.DB_PATH)
    engine = Engine(db)
    stop = threading.Event()
    dispatch = make_dispatch(engine, db, stop)
    engine.start()
    srv = ipc.serve(dispatch)
    log.info("daemon started (pid %d, version %s)", os.getpid(), config.VERSION)
    web = web or os.environ.get("BATCHDL_WEB")
    websrv = None
    if web:
        from . import web as webmod
        try:
            websrv = webmod.serve(web, dispatch)
        except (OSError, ValueError) as e:
            log.error("web interface not started (%s): %s", web, e)

    def on_signal(signum, frame):
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    if hasattr(signal, "SIGBREAK"):  # Windows: Ctrl+Break in a console
        signal.signal(signal.SIGBREAK, on_signal)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda s, f: engine.reload_config())
    awake = KeepAwake()
    try:
        while not stop.is_set():
            stop.wait(1.0)
            awake.update(bool(engine.active) and engine.cfg.get("keep_awake", True))
    finally:
        awake.update(False)
        log.info("daemon stopping: checkpointing active downloads")
        ipc.shutdown(srv)
        if websrv:
            websrv.shutdown()
            websrv.server_close()
        engine.stop()
        db.close()
        log.info("daemon stopped")
    return 0


class KeepAwake:
    """On Windows, stop the PC from going to sleep while files are downloading. The
    display can still turn off. Elsewhere this does nothing."""

    def __init__(self):
        self.on = False

    def update(self, want):
        if os.name != "nt" or want == self.on:
            return
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if want else 0)
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
            self.on = want
            log.info("keeping the PC awake while downloading" if want else "sleep allowed again")
        except (AttributeError, OSError):
            pass


# ---------------------------------------------------------------- starting it
def systemd_unit_installed():
    if not shutil.which("systemctl"):
        return False
    try:
        r = subprocess.run(["systemctl", "--user", "cat", "batchdl.service"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start_background():
    """Start the daemon: via systemd if the unit is installed, else as a detached process.
    Returns (ok, how)."""
    if ipc.ping():
        return True, "already running"
    how = None
    if systemd_unit_installed():
        try:
            subprocess.run(["systemctl", "--user", "start", "batchdl.service"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            how = "systemd"
        except (OSError, subprocess.SubprocessError):
            how = None
    if how is None:
        entry = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "batchdl.py")
        _spawn_detached([background_python(), entry, "daemon", "--quiet"])
        how = "background process"
    for _ in range(40):
        if ipc.ping():
            return True, how
        time.sleep(0.25)
    return False, how


def background_python():
    """The interpreter for the daemon. On Windows pythonw.exe, which never opens a window."""
    if os.name == "nt":
        w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.isfile(w):
            return w
    return sys.executable


def _spawn_detached(cmd):
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              close_fds=True)
    if os.name != "nt":
        subprocess.Popen(cmd, start_new_session=True, **kw)
        return
    # No console, its own process group, and out of the terminal's job object if it has
    # one, so closing the terminal window does not take the downloads with it.
    DETACHED_PROCESS, NEW_PROCESS_GROUP, BREAKAWAY = 0x00000008, 0x00000200, 0x01000000
    try:
        subprocess.Popen(cmd, creationflags=DETACHED_PROCESS | NEW_PROCESS_GROUP | BREAKAWAY, **kw)
    except OSError:  # the job does not allow breaking away
        subprocess.Popen(cmd, creationflags=DETACHED_PROCESS | NEW_PROCESS_GROUP, **kw)


def restart_background():
    if systemd_unit_installed():
        subprocess.run(["systemctl", "--user", "restart", "batchdl.service"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        for _ in range(40):
            if ipc.ping():
                return True, "systemd"
            time.sleep(0.25)
        return False, "systemd"
    try:
        ipc.call("shutdown")
    except (ipc.DaemonNotRunning, ipc.RemoteError):
        pass
    for _ in range(80):
        if not ipc.ping(timeout=1):
            break
        time.sleep(0.25)
    time.sleep(0.5)
    return start_background()
