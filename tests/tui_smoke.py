"""Linux-only smoke test: drive the curses UI through a pseudo-terminal with keystrokes.
Run:  python3 tests/tui_smoke.py
"""
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="batchdl-tui-")
MIRROR = os.path.join(TMP, "mirror")
WORK = os.path.join(TMP, "work")
os.makedirs(os.path.join(MIRROR, "Show", "Season 1"))
os.makedirs(WORK)
for name, size in (("Show/Season 1/E01.mkv", 300000), ("Show/Season 1/E02.mkv", 200000),
                   ("Movie.mkv", 500000), ("Extra.mkv", 100000)):
    with open(os.path.join(MIRROR, name), "wb") as f:
        f.write(os.urandom(size))


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=MIRROR, **kw)

    def log_message(self, *a):
        pass


class QS(ThreadingHTTPServer):
    def handle_error(self, *a):
        pass


srv = QS(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d/" % srv.server_address[1]

editor = os.path.join(TMP, "fake-editor.sh")
with open(editor, "w") as f:
    f.write('#!/bin/sh\nprintf "%s\\n" "$FAKE_URLS" >> "$1"\n')
os.chmod(editor, 0o755)

env = dict(os.environ, TERM="xterm-256color", BATCHDL_DATA_DIR=os.path.join(TMP, "data"),
           BATCHDL_CONFIG_DIR=os.path.join(TMP, "config"), EDITOR=editor, VISUAL="",
           LANG="C.UTF-8", LC_ALL="C.UTF-8",
           FAKE_URLS="%sShow/\n%sMovie.mkv" % (BASE, BASE))

out = []


def spawn():
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(WORK)
        os.execvpe(sys.executable, [sys.executable, os.path.join(ROOT, "batchdl.py")], env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 150, 0, 0))
    return pid, fd


def pump(fd, secs):
    end = time.time() + secs
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            try:
                data = os.read(fd, 65536)
            except OSError:
                return
            if not data:
                return
            out.append(data.decode("utf-8", "replace"))


def text_since(mark):
    raw = "".join(out[mark:])
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\x1b[=>]", " ", raw)


PREV = [0]


def step(fd, keys, wait=0.6, expect=None, label=""):
    # Curses only redraws what changed, so look at output since the previous step too.
    mark = PREV[0]
    PREV[0] = len(out)
    for k in keys:
        os.write(fd, k.encode())
        pump(fd, 0.08)
    pump(fd, wait)
    txt = text_since(mark)
    squashed = re.sub(r"\s+", "", txt)
    if "Traceback" in txt:
        print("FAIL %s: traceback\n%s" % (label, txt[-3000:]))
        sys.exit(1)
    if expect and re.sub(r"\s+", "", expect) not in squashed:
        print("FAIL %s: expected %r\n--- screen text ---\n%s" % (label, expect, txt[-2500:]))
        sys.exit(1)
    print("ok   %s" % label)


pid, fd = spawn()
try:
    step(fd, "", 4, "Files (new batch)", "main menu shows")
    step(fd, "jjj\r", 1, "Max concurrent downloads", "open Download config (j x3, Enter)")
    step(fd, "j\r", 0.8, "Max connections per host", "edit prompt opens")
    step(fd, "\x151\r", 0.8, "Saved", "save value 1")
    step(fd, "jjjjjjj\r", 0.8, "Existing files", "choice dialog")
    step(fd, "\x1b", 0.5, None, "cancel choice with Esc")
    step(fd, "h", 0.5, "Files (new batch)", "back to main with h")
    step(fd, "gjjjj\r", 0.8, "User-Agent", "open Settings")
    step(fd, "?", 0.6, "Keys", "help popup")
    step(fd, "\r", 0.4, None, "close help")
    step(fd, "Gkk\r", 0.8, "high-contrast", "theme choice dialog")
    step(fd, "G\r", 0.8, "Color theme = mono", "switch to mono theme")
    step(fd, "Gkk\r", 0.8, "high-contrast", "theme choice dialog again")
    step(fd, "g\r", 0.8, "Color theme = cyan", "switch back to cyan")
    step(fd, "q", 0.5, "Main menu", "back with q")
    step(fd, ["\x1b[B", "\x1b[B", "\x1b[A"], 0.4, None, "arrow keys move")
    step(fd, ["\x1b[A"], 0.4, None, "arrow up")
    step(fd, ["g", "j", "\x1b[C"], 0.8, "No active runs", "right arrow opens Active runs")
    step(fd, ["\x1b[D"], 0.5, "Files (new batch)", "left arrow goes back")
    step(fd, "gjjjjj\r", 0.8, "Run history", "open Other menu")
    step(fd, "j\r", 1.2, "pid", "daemon status shows pid")
    step(fd, "hh", 0.5, "Files (new batch)", "back to main")
    step(fd, "gjj\r", 0.8, "Browse folders", "open Output directory")
    step(fd, "\r", 0.8, "Use this folder", "folder browser")
    step(fd, "s", 0.8, "Default output directory saved", "pick folder with s")
    step(fd, "h", 0.5, "Files (new batch)", "back to main")
    step(fd, "g\r", 2.0, "Review the batch", "new batch via editor")
    step(fd, "", 0.2, "Movie.mkv", "review lists URLs")
    step(fd, "\r", 4.0, "Run #1", "start run opens detail")
    step(fd, "", 4.0, "COMPLETED", "run completes")
    step(fd, "a", 3.0, "Added", "re-add URLs: re-scan, no duplicates")
    step(fd, "", 2.0, None, "wait for re-scan")
    assert "(0/0 files)" not in text_since(PREV[0]), "duplicate empty source shown"
    step(fd, "L", 1.0, "Created with 2 URL", "event log")
    step(fd, "h", 0.6, None, "back from log")
    step(fd, "f", 0.6, "hidden", "toggle finished files")
    step(fd, "f", 0.6, "shown", "toggle finished files back")
    step(fd, "G ", 0.8, None, "space on last row")
    step(fd, "c", 0.6, "concurrent downloads for this run", "concurrency prompt")
    step(fd, "2\r", 0.8, "Concurrency set to 2", "set concurrency")
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 70, 0, 0))
    os.kill(pid, signal.SIGWINCH)
    step(fd, "", 1.0, None, "resize to 70x20")
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 150, 0, 0))
    os.kill(pid, signal.SIGWINCH)
    step(fd, "h", 1.0, "Files (new batch)", "back to main after resize")
    step(fd, "gj\r", 1.5, "completed", "active runs list")
    step(fd, "h", 0.5, None, "back")
    step(fd, "gjjjjj\rj\r", 1.0, None, "open daemon status again")
    step(fd, "hh", 0.5, None, "back to main")
    step(fd, "q", 1.5, None, "quit")
    _, status = os.waitpid(pid, 0)
    pump(fd, 0.3)
    print("exit status", status)
    assert status == 0, status
    for rel in ("Show/Season 1/E01.mkv", "Show/Season 1/E02.mkv", "Movie.mkv"):
        a, b = os.path.join(MIRROR, rel), os.path.join(WORK, rel)
        assert open(a, "rb").read() == open(b, "rb").read(), rel
    print("ok   downloaded files match the mirror")
    st = subprocess.run([sys.executable, os.path.join(ROOT, "batchdl.py"), "status", "-a"],
                        env=env, capture_output=True, text=True)
    print(st.stdout.strip())
    print("ALL TUI SMOKE CHECKS PASSED")
finally:
    try:
        os.kill(pid, 9)
    except OSError:
        pass
    subprocess.run([sys.executable, os.path.join(ROOT, "batchdl.py"), "stop"], env=env,
                   capture_output=True)
    srv.shutdown()
    time.sleep(0.5)
    shutil.rmtree(TMP, ignore_errors=True)
