"""Windows-only smoke test: run the interface in a hidden console, type keys into it and
read the screen back through the console API.
Run:  python tests/tui_smoke_windows.py
"""
import ctypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

if os.name != "nt":
    sys.exit("This test runs on Windows only (see tests/tui_smoke.py for Linux).")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="batchdl-tui-")
MIRROR = os.path.join(TMP, "mirror")
WORK = os.path.join(TMP, "work")
os.makedirs(os.path.join(MIRROR, "Show", "Season 1"))
os.makedirs(WORK)
for name, size in (("Show/Season 1/E01.mkv", 300000), ("Show/Season 1/E02.mkv", 200000),
                   ("Movie.mkv", 500000)):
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

editor = os.path.join(TMP, "fake_editor.py")
with open(editor, "w") as f:
    f.write("import os, sys\nwith open(sys.argv[-1], 'a') as f:\n"
            "    f.write(os.environ['FAKE_URLS'] + '\\n')\n")

env = dict(os.environ, BATCHDL_DATA_DIR=os.path.join(TMP, "data"),
           BATCHDL_CONFIG_DIR=os.path.join(TMP, "config"),
           EDITOR='"%s" "%s"' % (sys.executable, editor), VISUAL="",
           FAKE_URLS="%sShow/\n%sMovie.mkv" % (BASE, BASE))

# ----------------------------------------------------------------------------- console
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
k32.AttachConsole.argtypes = [wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
u32 = ctypes.WinDLL("user32")
u32.VkKeyScanW.argtypes = [wintypes.WCHAR]
u32.VkKeyScanW.restype = ctypes.c_short


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]


class CSBI(ctypes.Structure):
    _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", wintypes.WORD),
                ("srWindow", SMALL_RECT), ("dwMaximumWindowSize", COORD)]


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                ("uChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


class INPUT_RECORD(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("KeyEvent", KEY_EVENT_RECORD), ("_pad", ctypes.c_byte * 16)]
    _fields_ = [("EventType", wintypes.WORD), ("Event", _U)]


GENERIC_RW, SHARE_RW, OPEN_EXISTING = 0xC0000000, 3, 3
VK = {"up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "\r": 0x0D, "\x1b": 0x1B}


def con(name):
    h = k32.CreateFileW(name, GENERIC_RW, SHARE_RW, None, OPEN_EXISTING, 0, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise OSError("cannot open %s: %d" % (name, ctypes.get_last_error()))
    return h


def screen():
    """The visible text of the console, one string per row."""
    h = con("CONOUT$")  # opened fresh: the active (alternate) screen buffer
    try:
        info = CSBI()
        k32.GetConsoleScreenBufferInfo(h, ctypes.byref(info))
        left, w = info.srWindow.Left, info.srWindow.Right - info.srWindow.Left + 1
        rows = []
        buf = ctypes.create_unicode_buffer(w + 1)
        n = wintypes.DWORD()
        for y in range(info.srWindow.Top, info.srWindow.Bottom + 1):
            k32.ReadConsoleOutputCharacterW(h, buf, w, COORD(left, y), ctypes.byref(n))
            rows.append(buf.value[:n.value].rstrip())
        return rows
    finally:
        k32.CloseHandle(h)


def press(keys):
    """Type keys: a string of characters, or a list mixing characters and names in VK."""
    h = con("CONIN$")
    try:
        for key in keys:
            if key in VK:
                vk, ch = VK[key], "\r" if key == "\r" else ("\x1b" if key == "\x1b" else "\x00")
            else:
                ch = key
                vk = u32.VkKeyScanW(ch) & 0xFF if ch >= " " else ord(ch) + 0x40
            recs = (INPUT_RECORD * 2)()
            for i, down in enumerate((True, False)):
                recs[i].EventType = 1
                e = recs[i].Event.KeyEvent
                e.bKeyDown, e.wRepeatCount, e.wVirtualKeyCode, e.uChar = down, 1, vk, ch
            n = wintypes.DWORD()
            k32.WriteConsoleInputW(h, recs, 2, ctypes.byref(n))
            time.sleep(0.08)
    finally:
        k32.CloseHandle(h)


LOG = []


def step(keys, wait=0.6, expect=None, label=""):
    press(keys)
    deadline = time.time() + max(wait, 0.3)
    while True:
        time.sleep(0.2)
        txt = "\n".join(screen())
        squashed = re.sub(r"\s+", "", txt)
        ok = expect is None or re.sub(r"\s+", "", expect) in squashed
        if "Traceback" in txt:
            raise AssertionError("%s: traceback\n%s" % (label, txt))
        if (ok and time.time() >= deadline - wait / 2) or time.time() >= deadline:
            break
    if not ok:
        raise AssertionError("%s: expected %r\n--- screen ---\n%s" % (label, expect, txt))
    LOG.append("ok   %s" % label)
    return txt


STDOUT_IS_CONSOLE = sys.stdout.isatty()


def report(lines):
    """Print, even though this process has been attached to the test's console."""
    k32.FreeConsole()
    # A pipe or file still works; a console handle has to be reopened on the parent's console.
    if STDOUT_IS_CONSOLE and k32.AttachConsole(0xFFFFFFFF):
        sys.stdout = open("CONOUT$", "w", encoding="utf-8")
    for line in lines:
        print(line)
    sys.stdout.flush()


CREATE_NO_WINDOW = 0x08000000
proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "batchdl.py")], cwd=WORK, env=env,
                        creationflags=CREATE_NO_WINDOW)
failed = None
try:
    k32.FreeConsole()
    for _ in range(100):  # attach as soon as the console exists
        if k32.AttachConsole(proc.pid):
            break
        time.sleep(0.02)
    else:
        raise OSError("AttachConsole failed: %d" % ctypes.get_last_error())
    step("", 6, "Files (new batch)", "main menu shows")
    step("jjj\r", 1, "Max concurrent downloads", "open Download config (j x3, Enter)")
    step("j\r", 0.8, "Max connections per host", "edit prompt opens")
    step("\x151\r", 0.8, "Saved", "save value 1 (Ctrl-U clears)")
    step("h", 0.5, "Files (new batch)", "back to main with h")
    step("gjjjj\r", 0.8, "Keep the PC awake while downloading", "Settings has keep-awake")
    step("Gkk\r", 0.8, "high-contrast", "theme choice dialog")
    step("G\r", 0.8, "Color theme = mono", "switch to mono theme")
    step("Gkk\r", 0.8, "high-contrast", "theme choice dialog again")
    step("g\r", 0.8, "Color theme = cyan", "switch back to cyan")
    step("q", 0.5, "Main menu", "back with q")
    step(["down", "down", "up", "up"], 0.4, None, "arrow keys move")
    step(["g", "j", "right"], 0.8, "No active runs", "right arrow opens Active runs")
    step(["left"], 0.5, "Files (new batch)", "left arrow goes back")
    step("gjj\r", 0.8, "Browse folders", "open Output directory")
    step("\r", 0.8, "Use this folder", "folder browser")
    for _ in range(20):
        txt = step("gjj\r", 0.5, None, "parent folder")
        if "Pick a drive" in txt:
            break
    step("", 0.3, "Pick a drive", "drive list above the drive root")
    step("g\r", 0.6, "Use this folder", "open a drive")
    step("h", 0.5, "Browse folders", "leave browser without picking")
    step("h", 0.5, "Files (new batch)", "back to main")
    step("g\r", 3.0, "Review the batch", "new batch via editor")
    step("", 0.2, "Movie.mkv", "review lists URLs")
    step("\r", 4.0, "Run #1", "start run opens detail")
    step("", 15.0, "COMPLETED", "run completes")
    step("L", 1.0, "Created with 2 URL", "event log")
    step("h", 0.6, None, "back from log")
    step("f", 0.6, "hidden", "toggle finished files")
    step("f", 0.6, "shown", "toggle finished files back")
    step("h", 1.0, "Files (new batch)", "back to main")
    step("gj\r", 1.5, "completed", "active runs list")
    step("h", 0.5, None, "back")
    step("gjjjjj\rj\r", 1.5, "pid", "daemon status shows pid")
    step("hh", 0.5, "Files (new batch)", "back to main")
    step("q", 0.5, None, "quit")
    proc.wait(15)
    LOG.append("exit status %s" % proc.returncode)
    assert proc.returncode == 0, proc.returncode
    for rel in ("Show/Season 1/E01.mkv", "Show/Season 1/E02.mkv", "Movie.mkv"):
        a, b = os.path.join(MIRROR, rel), os.path.join(WORK, rel)
        assert open(a, "rb").read() == open(b, "rb").read(), rel
    LOG.append("ok   downloaded files match the mirror")
    LOG.append("ALL WINDOWS TUI SMOKE CHECKS PASSED")
except Exception as e:  # report after detaching from the test console
    failed = e
finally:
    if proc.poll() is None:
        proc.kill()
    subprocess.run([sys.executable, os.path.join(ROOT, "batchdl.py"), "stop"], env=env,
                   capture_output=True, creationflags=CREATE_NO_WINDOW)
    srv.shutdown()
    time.sleep(1.0)
    shutil.rmtree(TMP, ignore_errors=True)
    report(LOG + (["FAIL " + str(failed)] if failed else []))
    if failed:
        sys.exit(1)
