"""A small stand-in for the `curses` module on the Windows console.

Python for Windows ships without curses. This module implements the part of the
curses API that batchdl's interface uses, with the Win32 console API (through
ctypes) for input and VT escape sequences for output, so batchdl needs no extra
packages on Windows. Works in Windows Terminal and the classic console on
Windows 10 1809 or later.
"""
import ctypes
import os
import sys
import time
from ctypes import wintypes


class error(Exception):
    pass


A_NORMAL = 0
A_COLOR = 0xFF00
A_REVERSE = A_STANDOUT = 1 << 18
A_DIM = 1 << 20
A_BOLD = 1 << 21

COLOR_BLACK, COLOR_RED, COLOR_GREEN, COLOR_YELLOW = 0, 1, 2, 3
COLOR_BLUE, COLOR_MAGENTA, COLOR_CYAN, COLOR_WHITE = 4, 5, 6, 7
COLORS, COLOR_PAIRS = 8, 256

# Same values as ncurses, so code comparing them behaves identically.
KEY_DOWN, KEY_UP, KEY_LEFT, KEY_RIGHT, KEY_HOME, KEY_BACKSPACE = 258, 259, 260, 261, 262, 263
KEY_DC, KEY_IC, KEY_NPAGE, KEY_PPAGE, KEY_ENTER, KEY_END, KEY_RESIZE = 330, 331, 338, 339, 343, 360, 410

_VK = {0x26: KEY_UP, 0x28: KEY_DOWN, 0x25: KEY_LEFT, 0x27: KEY_RIGHT, 0x24: KEY_HOME,
       0x23: KEY_END, 0x21: KEY_PPAGE, 0x22: KEY_NPAGE, 0x2E: KEY_DC, 0x2D: KEY_IC,
       0x08: KEY_BACKSPACE, 0x0D: "\n", 0x1B: "\x1b", 0x09: "\t"}

_ENABLE_PROCESSED_INPUT = 0x0001
_ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
_ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
_ENABLE_MOUSE_INPUT = 0x0010
_ENABLE_WINDOW_INPUT = 0x0008
_KEY_EVENT = 0x0001
_WAIT_OBJECT_0 = 0

if os.name == "nt":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetStdHandle.restype = wintypes.HANDLE
    _k32.GetStdHandle.argtypes = [wintypes.DWORD]
    _k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.ReadConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.DWORD)]
else:  # importable elsewhere so its pure parts can be unit tested
    _k32 = None


class _COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class _SMALL_RECT(ctypes.Structure):
    _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]


class _CSBI(ctypes.Structure):
    _fields_ = [("dwSize", _COORD), ("dwCursorPosition", _COORD), ("wAttributes", wintypes.WORD),
                ("srWindow", _SMALL_RECT), ("dwMaximumWindowSize", _COORD)]


class _KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                ("uChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


class _EVENT(ctypes.Union):
    _fields_ = [("KeyEvent", _KEY_EVENT_RECORD), ("_pad", ctypes.c_byte * 16)]


class _INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("Event", _EVENT)]


_pairs = {0: (-1, -1)}
_scr = None


def has_colors():
    return True


def start_color():
    pass


def use_default_colors():
    pass


def init_pair(n, fg, bg):
    if not 0 < n < COLOR_PAIRS:
        raise error("bad color pair %r" % n)
    _pairs[n] = (fg, bg)


def color_pair(n):
    return (n & 0xFF) << 8


def pair_number(attr):
    return (attr & A_COLOR) >> 8


def _need_screen():
    if _scr is None:
        raise error("initscr() has not been called")
    return _scr


def curs_set(visibility):
    s = _need_screen()
    old, s._cursor = s._cursor, 1 if visibility else 0
    return old


def def_prog_mode():
    pass


def reset_prog_mode():
    _need_screen()._enter()


def endwin():
    _need_screen()._leave()


def unget_wch(ch):
    _need_screen()._pending.insert(0, ch)


def napms(ms):
    time.sleep(ms / 1000.0)


def initscr():
    global _scr
    _scr = _Screen()
    _scr._enter()
    return _scr


def wrapper(func, *args, **kwds):
    scr = None
    try:
        scr = initscr()
        return func(scr, *args, **kwds)
    finally:
        if scr is not None:
            scr._leave()


def sgr(attr):
    """The VT escape sequence that selects `attr` (resetting everything else)."""
    parts = ["0"]
    if attr & A_BOLD:
        parts.append("1")
    if attr & A_DIM:
        parts.append("2")
    if attr & A_REVERSE:
        parts.append("7")
    fg, bg = _pairs.get(pair_number(attr), (-1, -1))
    if fg is not None and fg >= 0:
        parts.append(str(30 + fg))
    if bg is not None and bg >= 0:
        parts.append(str(40 + bg))
    return "\x1b[" + ";".join(parts) + "m"


def _clean(ch):
    return "?" if ch < " " or "\x7f" <= ch < "\xa0" else ch


class _Screen:
    """The whole terminal as one window. Drawing goes to a buffer; refresh() writes the
    rows that changed since the last refresh."""

    def __init__(self, out=None):
        self._out = out or sys.stdout
        self._hscreen = None
        self._h, self._w = self._size()
        self._new = self._blank()
        self._old = None
        self._cy = self._cx = 0
        self._cursor = 1
        self._delay = -1
        self._pending = []
        self._modes = None
        self._active = False

    # -- console setup
    def _size(self):
        if self._hscreen is not None:
            # The buffer on screen (the alternate one while we run): its window is the size.
            info = _CSBI()
            if _k32.GetConsoleScreenBufferInfo(self._hscreen, ctypes.byref(info)):
                r = info.srWindow
                return max(1, r.Bottom - r.Top + 1), max(1, r.Right - r.Left + 1)
        try:
            s = os.get_terminal_size(self._out.fileno())
            return max(1, s.lines), max(1, s.columns)
        except (OSError, ValueError, AttributeError):
            return 24, 80

    def _handles(self):
        return _k32.GetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF)), \
            _k32.GetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF))

    def _enter(self):
        if _k32 is not None:
            hin, hout = self._handles()
            mi, mo = wintypes.DWORD(), wintypes.DWORD()
            if not (_k32.GetConsoleMode(hin, ctypes.byref(mi)) and
                    _k32.GetConsoleMode(hout, ctypes.byref(mo))):
                raise error("batchdl's interface needs a Windows console")
            if self._modes is None:
                self._modes = (mi.value, mo.value)
            _k32.SetConsoleMode(hout, mo.value | _ENABLE_VIRTUAL_TERMINAL_PROCESSING)
            _k32.SetConsoleMode(hin, (mi.value | _ENABLE_PROCESSED_INPUT) &
                                ~(_ENABLE_VIRTUAL_TERMINAL_INPUT | _ENABLE_MOUSE_INPUT |
                                  _ENABLE_WINDOW_INPUT | 0x0002 | 0x0004))  # no line input/echo
            self._hin = hin
        # alternate screen, no auto-wrap (so the bottom-right cell can be written), clear
        self._write("\x1b[?1049h\x1b[?7l\x1b[0m\x1b[2J\x1b[H")
        if _k32 is not None:
            self._close_screen_handle()
            h = _k32.CreateFileW("CONOUT$", 0x80000000, 3, None, 3, 0, None)  # GENERIC_READ
            if h and h != wintypes.HANDLE(-1).value:
                self._hscreen = h
        self._old = None
        self._active = True
        self._check_resize()

    def _close_screen_handle(self):
        if self._hscreen is not None:
            _k32.CloseHandle(self._hscreen)
            self._hscreen = None

    def _leave(self):
        if not self._active:
            return
        self._active = False
        self._write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
        if _k32 is not None:
            self._close_screen_handle()
        if _k32 is not None and self._modes:
            hin, hout = self._handles()
            _k32.SetConsoleMode(hin, self._modes[0])
            _k32.SetConsoleMode(hout, self._modes[1])

    def _write(self, s):
        try:
            self._out.write(s)
            self._out.flush()
        except (OSError, ValueError):
            pass

    # -- drawing
    def _blank(self):
        return [[(" ", 0)] * self._w for _ in range(self._h)]

    def _check_resize(self):
        h, w = self._size()
        if (h, w) == (self._h, self._w):
            return False
        self._h, self._w = h, w
        self._new = self._blank()
        self._old = None
        return True

    def getmaxyx(self):
        return self._h, self._w

    def keypad(self, flag):
        pass

    def nodelay(self, flag):
        self._delay = 0 if flag else -1

    def timeout(self, ms):
        self._delay = ms

    def erase(self):
        self._check_resize()
        self._new = self._blank()

    def clear(self):
        self.erase()
        self._old = None

    def move(self, y, x):
        if not (0 <= y < self._h and 0 <= x < self._w):
            raise error("move() outside the window")
        self._cy, self._cx = y, x

    def addstr(self, *args):
        if len(args) in (3, 4):
            y, x, text = args[:3]
            attr = args[3] if len(args) == 4 else 0
        elif len(args) in (1, 2):
            y, x, text = self._cy, self._cx, args[0]
            attr = args[1] if len(args) == 2 else 0
        else:
            raise TypeError("addstr() takes 1 to 4 arguments")
        if not (0 <= y < self._h and 0 <= x < self._w):
            raise error("addstr() outside the window")
        row = self._new[y]
        for ch in str(text):
            if x >= self._w:
                break
            row[x] = (_clean(ch), attr)
            x += 1
        self._cy, self._cx = y, min(x, self._w - 1)

    def addnstr(self, *args):
        if len(args) >= 4:
            y, x, text, n = args[:4]
            return self.addstr(y, x, str(text)[:n], *args[4:])
        text, n = args[:2]
        return self.addstr(str(text)[:n], *args[2:])

    def refresh(self):
        out = []
        full = self._old is None
        if full:
            out.append("\x1b[0m\x1b[2J")
        cur = None
        for y, row in enumerate(self._new):
            if not full and self._old[y] == row:
                continue
            out.append("\x1b[%d;1H" % (y + 1))
            for ch, attr in row:
                if attr != cur:
                    out.append(sgr(attr))
                    cur = attr
                out.append(ch)
        out.append("\x1b[0m")
        if self._cursor:
            out.append("\x1b[%d;%dH\x1b[?25h" % (self._cy + 1, self._cx + 1))
        else:
            out.append("\x1b[?25l")
        self._old = [list(r) for r in self._new]
        self._write("".join(out))

    noutrefresh = refresh

    # -- input
    def get_wch(self):
        if self._pending:
            return self._pending.pop(0)
        deadline = None if self._delay < 0 else time.monotonic() + self._delay / 1000.0
        while True:
            if self._check_resize():
                return KEY_RESIZE
            wait = 100 if deadline is None else max(0, min(100, int((deadline - time.monotonic()) * 1000)))
            if _k32.WaitForSingleObject(self._hin, wait) == _WAIT_OBJECT_0:
                key = self._read_event()
                if key is not None:
                    return key
            elif deadline is not None and time.monotonic() >= deadline:
                raise error("no input")

    def getch(self):
        k = self.get_wch()
        return ord(k) if isinstance(k, str) else k

    def _read_event(self):
        rec = _INPUT_RECORD()
        n = wintypes.DWORD()
        if not _k32.ReadConsoleInputW(self._hin, ctypes.byref(rec), 1, ctypes.byref(n)) or not n.value:
            return None
        if rec.EventType != _KEY_EVENT:
            return None
        ke = rec.Event.KeyEvent
        if not ke.bKeyDown:
            return None
        key = key_from_event(ke.wVirtualKeyCode, ke.uChar)
        if key is not None and ke.wRepeatCount > 1:
            self._pending.extend([key] * (ke.wRepeatCount - 1))
        return key


def key_from_event(vk, char):
    """Translate a console key-down event to what curses' get_wch() would return."""
    if vk in _VK:
        return _VK[vk]
    if char and char != "\x00":
        return char
    return None  # a modifier on its own (Shift, Ctrl, ...)
