"""Terminal interface (curses). Arrow keys or vim keys: j/k move, l/Enter select, h/Esc/q back."""
import copy
import locale
import os
import sys
import time
from urllib.parse import unquote

if os.name == "nt":
    from . import wincurses as curses  # Python for Windows has no curses
else:
    import curses

from . import config, ipc
from .editor import edit_urls
from .engine import human

UP, DOWN, LEFT, RIGHT, ENTER, BACK, TOP, BOTTOM, PGUP, PGDN, HELP = (
    "up", "down", "left", "right", "enter", "back", "top", "bottom", "pgup", "pgdn", "help")


def norm_key(ch):
    """Map a get_wch() value to an action name, or return the character itself."""
    if isinstance(ch, int):
        return {curses.KEY_UP: UP, curses.KEY_DOWN: DOWN, curses.KEY_LEFT: BACK,
                curses.KEY_RIGHT: ENTER, curses.KEY_ENTER: ENTER, curses.KEY_HOME: TOP,
                curses.KEY_END: BOTTOM, curses.KEY_PPAGE: PGUP, curses.KEY_NPAGE: PGDN,
                curses.KEY_BACKSPACE: BACK, curses.KEY_RESIZE: "resize"}.get(ch, ch)
    return {"k": UP, "j": DOWN, "h": BACK, "l": ENTER, "\n": ENTER, "\r": ENTER,
            "\x1b": BACK, "q": BACK, "g": TOP, "G": BOTTOM, "?": HELP,
            "\x02": PGUP, "\x06": PGDN, "\x15": PGUP, "\x04": PGDN}.get(ch, ch)


def fmt_eta(s):
    if s is None:
        return "--"
    s = int(s)
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    if d:
        return "%dd%02dh" % (d, h)
    if h:
        return "%dh%02dm" % (h, m)
    return "%dm%02ds" % (m, sec)


COLOR_KEYS = ("button", "sel", "title", "good", "warn", "bad", "dim", "bar", "accent")

# Colour themes, built from the 8 basic terminal colours so they follow the terminal's palette.
# accent: headings, folders and active downloads. sel: the highlighted row.
# bar: the top title bar. button: unselected main-menu buttons. Each pair is (fg, bg).
_K, _W = curses.COLOR_BLACK, curses.COLOR_WHITE
THEMES = {
    "cyan": {"accent": curses.COLOR_CYAN, "sel": (_K, curses.COLOR_CYAN),
             "bar": (_K, curses.COLOR_CYAN), "button": (_K, _W)},
    "blue": {"accent": curses.COLOR_BLUE, "sel": (_W, curses.COLOR_BLUE),
             "bar": (_W, curses.COLOR_BLUE), "button": (_K, _W)},
    "green": {"accent": curses.COLOR_GREEN, "sel": (_K, curses.COLOR_GREEN),
              "bar": (_K, curses.COLOR_GREEN), "button": (_K, _W)},
    "magenta": {"accent": curses.COLOR_MAGENTA, "sel": (_W, curses.COLOR_MAGENTA),
                "bar": (_W, curses.COLOR_MAGENTA), "button": (_K, _W)},
    "yellow": {"accent": curses.COLOR_YELLOW, "sel": (_K, curses.COLOR_YELLOW),
               "bar": (_K, curses.COLOR_YELLOW), "button": (_K, _W)},
    "high-contrast": {"accent": _W, "sel": (_K, _W), "bar": (_K, _W), "button": (_W, _K)},
    "light": {"accent": curses.COLOR_BLUE, "sel": (_W, curses.COLOR_BLUE),
              "bar": (_W, curses.COLOR_BLUE), "button": (_W, _K)},
}


def windows_drives():
    import string
    return [d + ":\\" for d in string.ascii_uppercase if os.path.isdir(d + ":\\")]


def unicode_ok(cfg):
    """Whether to draw with Unicode block and arrow characters."""
    if cfg.get("ascii_ui"):
        return False
    if os.name == "nt":
        return True  # the Windows console takes Unicode whatever the code page
    return "utf" in (locale.getpreferredencoding() or "").lower()


def fit_hints(text, width):
    """Shorten a key-hint footer ('a add  d remove  ? help') to fit, dropping hints from
    the end but keeping the last one (help)."""
    if len(text) <= width:
        return text
    items = text.split("  ")
    last, items = items[-1], items[:-1]
    while items and len("  ".join(items + [last])) > width:
        items.pop()
    return "  ".join(items + [last])


def fmt_speed(b):
    return (human(b) + "/s") if b else "-"


# ======================================================================= App
class App:
    def __init__(self, stdscr):
        self.scr = stdscr
        self.cfg = config.load()
        self._cfg_base = copy.deepcopy(self.cfg)
        self.stack = []
        self.toast = None
        self.toast_until = 0
        self.running = True
        self.cwd = os.getcwd()
        self.utf = unicode_ok(self.cfg)
        self.daemon_ok = bool(ipc.ping())
        self._init_colors()

    # -- colours / drawing helpers
    def _init_colors(self):
        """Set up colour pairs for the configured theme. Safe to call again to switch themes."""
        self.c = {}
        self._boldable = {}
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        theme = self.cfg.get("theme") or "cyan"
        if theme not in THEMES and theme != "mono":
            theme = "cyan"
        if theme == "mono" or not curses.has_colors():
            for k in COLOR_KEYS:
                self.c[k] = {"sel": curses.A_REVERSE | curses.A_BOLD, "bar": curses.A_REVERSE,
                             "title": curses.A_BOLD, "accent": curses.A_BOLD, "bad": curses.A_BOLD,
                             "dim": curses.A_DIM}.get(k, curses.A_NORMAL)
                self._boldable[k] = True
            return
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK
        t = THEMES[theme]
        light = theme == "light"
        pairs = {"button": t["button"], "sel": t["sel"], "bar": t["bar"],
                 "title": (t["accent"], bg), "accent": (t["accent"], bg),
                 "good": (curses.COLOR_GREEN, bg),
                 "warn": (curses.COLOR_MAGENTA if light else curses.COLOR_YELLOW, bg),
                 "bad": (curses.COLOR_RED, bg),
                 "dim": (-1 if (light and bg == -1) else curses.COLOR_WHITE, bg)}
        for i, k in enumerate(COLOR_KEYS, start=1):
            fg, b = pairs[k]
            curses.init_pair(i, fg, b)
            self.c[k] = curses.color_pair(i)
            # Bold black is drawn as dark grey by most terminals: unreadable on a coloured
            # background. Only embolden text whose foreground isn't black.
            self._boldable[k] = fg != curses.COLOR_BLACK
        for k in ("title", "sel"):
            self.c[k] = self.bold(k)
        if not light:
            self.c["dim"] |= curses.A_DIM

    def bold(self, key):
        """The attribute for `key`, in bold if that stays readable."""
        return self.c[key] | (curses.A_BOLD if self._boldable.get(key) else 0)

    def put(self, y, x, text, attr=0, width=None):
        h, w = self.scr.getmaxyx()
        if y < 0 or y >= h or x >= w:
            return
        if x < 0:
            text = text[-x:]
            x = 0
        maxw = w - x if width is None else min(width, w - x)
        text = str(text)[:max(0, maxw)]
        try:
            self.scr.addstr(y, x, text, attr)
        except curses.error:
            pass  # writing the bottom-right cell raises; harmless

    def fill(self, y, x, width, attr):
        self.put(y, x, " " * max(0, width), attr)

    def bar(self, frac, width):
        frac = max(0.0, min(1.0, frac or 0.0))
        n = int(round(frac * width))
        full, empty = ("\u2588", "\u2591") if self.utf else ("#", "-")
        return full * n + empty * (width - n)

    def g(self, name):
        u = {"sel": "\u25b8", "folder": "\u25be", "folder_c": "\u25b8", "warn": "\u26a0",
             "dot": "\u00b7", "check": "\u2713", "cross": "\u2717", "pause": "\u2016",
             "arrow": "\u2193", "wait": "\u2026"}
        a = {"sel": ">", "folder": "v", "folder_c": ">", "warn": "!", "dot": "-",
             "check": "+", "cross": "x", "pause": "=", "arrow": "v", "wait": "~"}
        return (u if self.utf else a)[name]

    # -- messages
    def say(self, msg, secs=4):
        self.toast = msg
        self.toast_until = time.time() + secs

    def call(self, cmd, quiet=False, **kw):
        """Call the daemon; returns the result or None (with a message) on error."""
        try:
            r = ipc.call(cmd, **kw)
            self.daemon_ok = True
            return r
        except ipc.DaemonNotRunning:
            self.daemon_ok = False
            if not quiet:
                self.say("Daemon is not running. Other > Daemon status to start it.")
        except ipc.RemoteError as e:
            if not quiet:
                self.say(str(e))
        return None

    def save_cfg(self):
        # Write only what changed here, on top of the file as it is now, so settings and
        # presets saved meanwhile from the web interface are kept.
        fresh = config.load()
        for k, v in self.cfg.items():
            if v != self._cfg_base.get(k):
                fresh[k] = v
        config.save(fresh)
        self.cfg = fresh
        self._cfg_base = copy.deepcopy(fresh)
        self.call("reload_config", quiet=True)

    # -- screen stack
    def push(self, screen):
        self.stack.append(screen)
        screen.refresh_data()

    def pop(self):
        if self.stack:
            self.stack.pop()
        if not self.stack:
            self.running = False
        else:
            self.stack[-1].refresh_data()

    def suspend(self, fn):
        """Leave curses to run an interactive program (the editor)."""
        curses.def_prog_mode()
        curses.endwin()
        try:
            return fn()
        finally:
            curses.reset_prog_mode()
            try:
                curses.curs_set(0)
            except curses.error:
                pass
            self.scr.clear()
            self.scr.refresh()

    _ESC_SEQ = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT,
                "D": curses.KEY_LEFT, "H": curses.KEY_HOME, "F": curses.KEY_END}

    def read_key(self, timeout_ms=250):
        self.scr.timeout(timeout_ms)
        try:
            ch = self.scr.get_wch()
        except curses.error:
            return None
        if ch != "\x1b":
            return ch
        # Some terminals/SSH clients send arrows as raw ESC [ A even in keypad mode;
        # decode those here so they are not mistaken for Esc (back).
        self.scr.timeout(40)
        try:
            nxt = self.scr.get_wch()
        except curses.error:
            return "\x1b"
        if nxt not in ("[", "O"):
            curses.unget_wch(nxt)
            return "\x1b"
        seq = ""
        while True:
            try:
                c = self.scr.get_wch()
            except curses.error:
                break
            if not isinstance(c, str):
                break
            seq += c
            if c.isalpha() or c == "~" or len(seq) > 6:
                break
        if seq and seq[-1] in self._ESC_SEQ:
            return self._ESC_SEQ[seq[-1]]
        return {"5~": curses.KEY_PPAGE, "6~": curses.KEY_NPAGE, "3~": curses.KEY_DC,
                "1~": curses.KEY_HOME, "4~": curses.KEY_END}.get(seq, None)

    def draw_frame(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        top = self.stack[-1]
        title = " batchdl %s %s " % (self.g("dot"), top.title)
        self.fill(0, 0, w, self.c["bar"])
        self.put(0, 1, title, self.bold("bar"))
        right = "daemon: %s " % ("running" if self.daemon_ok else "NOT RUNNING")
        self.put(0, max(0, w - len(right) - 1), right, self.c["bar"])
        try:
            top.draw(h, w)
        except curses.error:
            pass
        footer = top.footer()
        if self.toast and time.time() < self.toast_until:
            self.fill(h - 1, 0, w, self.c["sel"])
            self.put(h - 1, 1, self.toast, self.c["sel"])
        else:
            self.put(h - 1, 1, fit_hints(footer, w - 2), self.c["dim"])
        self.scr.refresh()

    def loop(self):
        while self.running and self.stack:
            top = self.stack[-1]
            if time.time() - top.last_refresh >= top.interval:
                top.refresh_data()
            self.draw_frame()
            ch = self.read_key()
            if ch is None:
                continue
            k = norm_key(ch)
            if k == "resize":
                continue
            if k == HELP:
                show_help(self, top)
                continue
            top.on_key(k)


# ======================================================================= modal helpers
def _box(app, h, w, title):
    sh, sw = app.scr.getmaxyx()
    h, w = min(h, sh - 2), min(w, sw - 2)
    y, x = (sh - h) // 2, (sw - w) // 2
    for i in range(h):
        app.fill(y + i, x, w, app.c["button"])
    app.put(y, x + 2, " %s " % title, app.c["sel"])
    return y, x, h, w


def prompt(app, title, initial="", secret=False, hint=None):
    """Single-line text entry. Returns the string, or None if cancelled with Esc."""
    buf = list(initial or "")
    pos = len(buf)
    try:
        curses.curs_set(1)
    except curses.error:
        pass
    try:
        while True:
            app.draw_frame()
            y, x, h, w = _box(app, 7 if hint else 6, max(50, min(100, len(initial or "") + 10)),
                              title)
            field_w = w - 4
            text = "".join("*" for _ in buf) if secret else "".join(buf)
            start = max(0, pos - field_w + 1)
            app.fill(y + 2, x + 2, field_w, curses.A_NORMAL)
            app.put(y + 2, x + 2, text[start:start + field_w], curses.A_NORMAL)
            if hint:
                app.put(y + 3, x + 2, hint[:field_w], app.c["button"])
            app.put(y + h - 2, x + 2, "Enter: OK   Esc: cancel   Ctrl-U: clear", app.c["button"])
            try:
                app.scr.move(y + 2, x + 2 + pos - start)
            except curses.error:
                pass
            app.scr.refresh()
            ch = app.read_key(500)
            if ch is None:
                continue
            if ch in ("\n", "\r", curses.KEY_ENTER):
                return "".join(buf)
            if ch == "\x1b":
                return None
            if ch in (curses.KEY_BACKSPACE, "\x7f", "\b", "\x08"):
                if pos > 0:
                    del buf[pos - 1]
                    pos -= 1
            elif ch == curses.KEY_DC:
                if pos < len(buf):
                    del buf[pos]
            elif ch == curses.KEY_LEFT:
                pos = max(0, pos - 1)
            elif ch == curses.KEY_RIGHT:
                pos = min(len(buf), pos + 1)
            elif ch in (curses.KEY_HOME, "\x01"):
                pos = 0
            elif ch in (curses.KEY_END, "\x05"):
                pos = len(buf)
            elif ch == "\x15":
                buf, pos = [], 0
            elif isinstance(ch, str) and ch.isprintable():
                buf.insert(pos, ch)
                pos += 1
    finally:
        try:
            curses.curs_set(0)
        except curses.error:
            pass


def choose(app, title, options, current=0, text=None):
    """Pick one of options (list of labels). Returns index or None."""
    sel = current
    lines = text.split("\n") if text else []
    while True:
        app.draw_frame()
        width = max([len(o) for o in options] + [len(l) for l in lines] + [len(title) + 4]) + 8
        y, x, h, w = _box(app, len(options) + len(lines) + 4 + (1 if lines else 0), width, title)
        row = y + 2
        for l in lines:
            app.put(row, x + 3, l, app.c["button"])
            row += 1
        if lines:
            row += 1
        for i, o in enumerate(options):
            attr = app.c["sel"] if i == sel else app.c["button"]
            app.fill(row + i, x + 2, w - 4, attr)
            app.put(row + i, x + 3, ("%s " % app.g("sel") if i == sel else "  ") + o, attr)
        app.scr.refresh()
        ch = app.read_key(500)
        if ch is None:
            continue
        k = norm_key(ch)
        if k == UP:
            sel = (sel - 1) % len(options)
        elif k == DOWN:
            sel = (sel + 1) % len(options)
        elif k == TOP:
            sel = 0
        elif k == BOTTOM:
            sel = len(options) - 1
        elif k == ENTER:
            return sel
        elif k == BACK:
            return None
        elif isinstance(k, str) and k.lower() in ("y", "n") and options[:2] == ["Yes", "No"]:
            return 0 if k.lower() == "y" else 1


def confirm(app, question, default_no=True):
    r = choose(app, "Confirm", ["Yes", "No"], 1 if default_no else 0, question)
    return r == 0


def info(app, title, text):
    choose(app, title, ["OK"], 0, text)


HELP_COMMON = [
    ("j / Down", "move down"), ("k / Up", "move up"), ("l / Enter / Right", "select / open"),
    ("h / Esc / q / Left", "back"), ("g / G", "top / bottom"), ("Ctrl-u / Ctrl-d", "page up / down"),
    ("?", "this help")]


def show_help(app, screen):
    rows = HELP_COMMON + list(screen.help_keys())
    text = "\n".join("%-20s %s" % r for r in rows)
    info(app, "Keys", text)


# ======================================================================= screens
class Screen:
    title = ""
    interval = 1.0

    def __init__(self, app):
        self.app = app
        self.last_refresh = 0

    def refresh_data(self):
        self.last_refresh = time.time()

    def draw(self, h, w):
        pass

    def on_key(self, k):
        if k == BACK:
            self.app.pop()

    def footer(self):
        return "j/k move  l/Enter select  h/Esc back  ? help"

    def help_keys(self):
        return []


class ListScreen(Screen):
    """A scrollable list of rows; subclasses fill self.rows with (key, payload)."""

    def __init__(self, app):
        super().__init__(app)
        self.rows = []
        self.sel = 0
        self.top = 0

    def selected(self):
        if 0 <= self.sel < len(self.rows):
            return self.rows[self.sel]
        return None

    def keep_selection(self, old_key):
        for i, r in enumerate(self.rows):
            if r[0] == old_key:
                self.sel = i
                return
        self.sel = min(self.sel, max(0, len(self.rows) - 1))

    def move(self, k, page):
        n = len(self.rows)
        if not n:
            return
        if k == UP:
            self.sel = max(0, self.sel - 1)
        elif k == DOWN:
            self.sel = min(n - 1, self.sel + 1)
        elif k == TOP:
            self.sel = 0
        elif k == BOTTOM:
            self.sel = n - 1
        elif k == PGUP:
            self.sel = max(0, self.sel - page)
        elif k == PGDN:
            self.sel = min(n - 1, self.sel + page)

    def draw_rows(self, y0, height, w, render):
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + height:
            self.top = self.sel - height + 1
        self.top = max(0, min(self.top, max(0, len(self.rows) - height)))
        for i in range(height):
            idx = self.top + i
            if idx >= len(self.rows):
                break
            render(y0 + i, idx, self.rows[idx], idx == self.sel, w)
        if len(self.rows) > height:
            pct = "%d/%d" % (self.sel + 1, len(self.rows))
            self.app.put(y0 + height, w - len(pct) - 2, pct, self.app.c["dim"])


class MenuScreen(Screen):
    """Centered buttons, like the main menu mockup."""

    def __init__(self, app, title, items, header=None):
        super().__init__(app)
        self.title = title
        self.items = items  # list of (label, callable)
        self.sel = 0
        self.header = header

    def subtitle(self):
        return None

    def draw(self, h, w):
        app = self.app
        n = len(self.items)
        gap = 1 if h >= n * 2 + 8 else 0
        bw = max(30, max(len(l) for l, _ in self.items) + 10)
        bw = min(bw, w - 2)
        block = n * (1 + gap) - gap
        y = max(2, (h - block) // 2)
        x = max(0, (w - bw) // 2)
        head = self.header or "batchdl"
        app.put(max(1, y - 3), max(0, (w - len(head)) // 2), head, app.c["title"])
        sub = self.subtitle()
        if sub:
            app.put(max(1, y - 2), max(0, (w - len(sub)) // 2), sub, app.c["dim"])
        for i, (label, _) in enumerate(self.items):
            row = y + i * (1 + gap)
            on = i == self.sel
            attr = app.c["sel"] if on else app.c["button"]
            app.fill(row, x, bw, attr)
            text = ("%s %s %s" % (app.g("sel"), label, " ")) if on else label
            app.put(row, x + (bw - len(text)) // 2, text, attr)

    def on_key(self, k):
        if k == UP:
            self.sel = (self.sel - 1) % len(self.items)
        elif k == DOWN:
            self.sel = (self.sel + 1) % len(self.items)
        elif k == TOP:
            self.sel = 0
        elif k == BOTTOM:
            self.sel = len(self.items) - 1
        elif k == ENTER:
            self.items[self.sel][1]()
        elif k == BACK:
            self.app.pop()
        elif isinstance(k, str) and k.isdigit() and 0 < int(k) <= len(self.items):
            self.sel = int(k) - 1
            self.items[self.sel][1]()


class MainMenu(MenuScreen):
    title = "Main menu"
    interval = 2.0

    def __init__(self, app):
        items = [("Files (new batch)", lambda: new_batch(app)),
                 ("Active runs", lambda: app.push(RunsScreen(app, "active"))),
                 ("Output directory", lambda: app.push(OutputDirScreen(app))),
                 ("Download config", lambda: app.push(ConfigScreen(app, "Download config",
                                                                   config.DOWNLOAD_KEYS))),
                 ("Settings", lambda: app.push(ConfigScreen(app, "Settings", config.SETTINGS_KEYS))),
                 ("Other", lambda: app.push(OtherMenu(app))),
                 ("Quit", self.quit)]
        super().__init__(app, "Main menu", items)
        self.status = None

    def quit(self):
        self.app.running = False

    def refresh_data(self):
        super().refresh_data()
        self.status = self.app.call("status", quiet=True, which="active")

    def subtitle(self):
        st = self.status
        if not st:
            return "daemon not running" if not self.app.daemon_ok else None
        running = sum(1 for r in st["runs"] if r["status"] == "running")
        paused = sum(1 for r in st["runs"] if r["status"] == "paused")
        parts = ["%d running" % running]
        if paused:
            parts.append("%d paused" % paused)
        parts.append(fmt_speed(st["speed"]))
        return (" %s " % self.app.g("dot")).join(parts)

    def on_key(self, k):
        if k == BACK:
            self.quit()
        else:
            super().on_key(k)

    def footer(self):
        return "j/k move  l/Enter select  q quit (downloads keep running)  ? help"


class OtherMenu(MenuScreen):
    def __init__(self, app):
        items = [("Run history", lambda: app.push(RunsScreen(app, "history"))),
                 ("Daemon status", lambda: app.push(DaemonScreen(app))),
                 ("All events", lambda: app.push(LogScreen(app, None))),
                 ("Daemon log file", lambda: app.push(FileLogScreen(app))),
                 ("About", lambda: info(app, "About", ABOUT % (config.VERSION, config.CONFIG_PATH,
                                                               config.DB_PATH, config.LOG_PATH,
                                                               BACKGROUND_NOTE))),
                 ("Back", app.pop)]
        super().__init__(app, "Other", items, header="Other")


ABOUT = """batchdl %s
Background batch downloader for HTTP directory mirrors.

Config:   %s
State:    %s
Log:      %s

%s"""

if os.name == "nt":
    BACKGROUND_NOTE = """Downloads run in a background process, so closing this window
does not stop them. They keep going while you are signed in to
Windows and resume when you sign in again. Partial files are
checkpointed and resume."""
else:
    BACKGROUND_NOTE = """Downloads run in a background daemon (systemd user service
'batchdl'), so closing this screen or your SSH session does
not stop them. Partial files are checkpointed and resume."""


# ----------------------------------------------------------------------- new batch
def new_batch(app, existing=None):
    try:
        urls, bad = app.suspend(lambda: edit_urls(app.cfg, existing))
    except RuntimeError as e:
        app.say(str(e))
        return
    if not urls:
        app.say("No URLs entered" + (" (%d invalid line(s) ignored)" % len(bad) if bad else ""))
        return
    app.push(BatchReview(app, urls, bad))


class BatchReview(ListScreen):
    title = "New batch"
    interval = 3600

    def __init__(self, app, urls, bad):
        super().__init__(app)
        self.urls = urls
        self.bad = bad
        from .listing import url_basename
        self.name = url_basename(urls[0]) if len(urls) == 1 else "%s +%d" % (
            url_basename(urls[0]), len(urls) - 1)
        self.out = app.cfg["output_dir"] or app.cwd
        self.build()

    def build(self):
        self.rows = [("start", "Start downloading now"), ("draft", "Save as draft (start later)"),
                     ("name", "Name: %s" % self.name), ("out", "Output: %s" % self.out),
                     ("edit", "Edit URLs (%d)" % len(self.urls)), ("cancel", "Cancel")]

    def draw(self, h, w):
        app = self.app
        app.put(2, 2, "Review the batch", app.c["title"])

        def render(y, idx, row, on, w):
            attr = app.c["sel"] if on else 0
            app.fill(y, 2, 46, attr) if on else None
            app.put(y, 3, ("%s %s" % (app.g("sel"), row[1])) if on else "  " + row[1], attr)

        self.draw_rows(4, len(self.rows), w - 2, render)
        y = 5 + len(self.rows)
        app.put(y, 2, "URLs, in download order:", app.c["accent"])
        y += 1
        for i, u in enumerate(self.urls):
            if y >= h - 3:
                app.put(y, 4, "... and %d more" % (len(self.urls) - i), app.c["dim"])
                y += 1
                break
            kind = "folder" if u.endswith("/") else "file/auto"
            app.put(y, 4, "%2d. [%s] %s" % (i + 1, kind, u), 0, w - 6)
            y += 1
        if self.bad:
            app.put(min(y, h - 2), 2, "%s %d invalid line(s) were ignored (must start with http:// "
                    "or https://)" % (app.g("warn"), len(self.bad)), app.c["warn"])

    def on_key(self, k):
        app = self.app
        if k in (UP, DOWN, TOP, BOTTOM, PGUP, PGDN):
            self.move(k, 5)
            return
        if k == BACK:
            app.pop()
            return
        if k != ENTER:
            return
        key = self.selected()[0]
        if key in ("start", "draft"):
            rid = app.call("create_run", name=self.name, output_dir=self.out, urls=self.urls,
                           start=(key == "start"))
            if rid:
                app.pop()
                app.say("Run #%d %s" % (rid, "started" if key == "start" else "saved as draft"))
                app.push(RunDetail(app, rid))
        elif key == "name":
            v = prompt(app, "Run name", self.name)
            if v is not None and v.strip():
                self.name = v.strip()
        elif key == "out":
            app.push(OutputDirScreen(app, current=self.out, on_pick=self._set_out))
        elif key == "edit":
            urls, bad = app.suspend(lambda: edit_urls(app.cfg, self.urls))
            if urls:
                self.urls, self.bad = urls, bad
            else:
                app.say("Empty list - kept the previous URLs")
        elif key == "cancel":
            app.pop()
        self.build()

    def _set_out(self, path):
        self.out = path
        self.build()


# ----------------------------------------------------------------------- runs list
STATUS_ATTR = {"running": "good", "paused": "warn", "draft": "dim", "completed": "good",
               "incomplete": "bad", "cancelled": "dim"}


class RunsScreen(ListScreen):
    def __init__(self, app, which):
        super().__init__(app)
        self.which = which
        self.title = "Active runs" if which == "active" else "Run history"
        self.data = None

    def refresh_data(self):
        super().refresh_data()
        old = self.selected()
        self.data = self.app.call("status", quiet=True, which=self.which)
        runs = self.data["runs"] if self.data else []
        if self.which == "history":
            runs = list(reversed(runs))
        self.rows = [(r["id"], r) for r in runs]
        self.keep_selection(old[0] if old else None)

    def draw(self, h, w):
        app = self.app
        if self.data is None:
            app.put(2, 2, "Daemon not running. Other > Daemon status to start it.", app.c["bad"])
            return
        if not self.rows:
            app.put(2, 2, "No active runs. Choose Files (new batch) on the main menu, "
                    "or press n." if self.which == "active" else "No finished runs yet.",
                    app.c["dim"])
            return
        # Fit the columns to the terminal: shrink the bar, then drop Size, then narrow Name.
        avail = w - 3
        name_w, show_size = 24, True
        bar_w = avail - 96          # 96 = every other column at full width, with spaces
        if bar_w < 12:
            show_size = False
            bar_w = avail - 76
            if bar_w < 8:
                name_w = max(12, name_w - (8 - bar_w))
                bar_w = max(6, avail - 76 + (24 - name_w))
        bar_w = min(bar_w, 22)
        size_col = " %-19s" if show_size else "%s"
        fmt = "%-4s %-" + str(name_w) + "s %-10s %s %6s" + size_col + " %-11s %-7s %s"
        app.put(2, 2, fmt % ("#", "Name", "Status", "Progress".ljust(bar_w), "",
                             "Size" if show_size else "", "Speed", "ETA", "Files"),
                app.c["accent"], w - 3)

        def render(y, idx, row, on, w):
            r = row[1]
            frac = (r["bytes_done"] / r["bytes_total"]) if r["bytes_total"] else 0
            if r["status"] in ("completed",):
                frac = 1.0
            pct = "%5.1f%%" % (100 * frac)
            size = "%s/%s%s" % (human(r["bytes_done"]), human(r["bytes_total"]),
                                "+" if r["sizes_unknown"] else "")
            files = "%d/%d" % (r["files_done"], r["files_total"])
            extra = []
            if r["files_failed"]:
                extra.append("%d failed" % r["files_failed"])
            if r["sources_pending"]:
                extra.append("listing")
            if r["low_space"]:
                extra.append("LOW DISK")
            if r["status"] == "paused" and r.get("note") and r["note"] != "Paused by user":
                extra.append(r["note"])
            line = (fmt + " %s") % (
                r["id"], r["name"][:name_w], r["status"], app.bar(frac, bar_w), pct,
                size[:19] if show_size else "", fmt_speed(r["speed"])[:11],
                fmt_eta(r["eta"]), files, "  ".join(extra))
            attr = app.c["sel"] if on else app.c.get(STATUS_ATTR.get(r["status"], "dim"), 0)
            if on:
                app.fill(y, 1, w - 1, attr)
            app.put(y, 2, line, attr, w - 3)

        self.draw_rows(3, h - 6, w, render)
        st = self.data
        tail = "Total %s, %d downloading" % (fmt_speed(st["speed"]), st["active"])
        if st.get("cooldowns"):
            tail += "   server cooldown: " + ", ".join("%s %ds" % kv for kv in st["cooldowns"].items())
        app.put(h - 2, 2, tail, app.c["dim"])

    def footer(self):
        if self.which == "active":
            return "Enter open  n new  p pause/resume  x cancel  r retry failed  h back  ? help"
        return "Enter open  r retry failed  D delete from history  h back  ? help"

    def help_keys(self):
        return [("Enter", "open run"), ("n", "new batch"), ("p", "pause / resume / start draft"),
                ("x", "cancel run"), ("r", "retry failed files"),
                ("D", "delete run from history (finished runs)"), ("e", "rename run")]

    def on_key(self, k):
        app = self.app
        if k in (UP, DOWN, TOP, BOTTOM, PGUP, PGDN):
            self.move(k, 10)
            return
        if k == BACK:
            app.pop()
            return
        if k == "n":
            new_batch(app)
            return
        row = self.selected()
        if not row:
            return
        r = row[1]
        if k == ENTER:
            app.push(RunDetail(app, r["id"]))
        else:
            run_action(app, r, k)
        self.refresh_data()


def run_action(app, r, k):
    """Keys shared by the runs list and the run detail screen."""
    rid = r["id"]
    if k == "p":
        if r["status"] == "running":
            if app.call("pause_run", run_id=rid):
                app.say("Paused (partial files kept, resumes where it stopped)")
        elif r["status"] in ("paused", "draft"):
            if app.call("resume_run", run_id=rid):
                app.say("Resumed" if r["status"] == "paused" else "Started")
        else:
            app.say("Run is %s" % r["status"])
    elif k == "x":
        if r["status"] in ("completed", "incomplete", "cancelled"):
            app.say("Run already %s" % r["status"])
        elif confirm(app, "Cancel run '%s'?\nFinished files stay on disk." % r["name"]):
            if app.call("cancel_run", run_id=rid):
                app.say("Cancelled")
    elif k == "r":
        n = app.call("retry_failed", run_id=rid)
        if n is not None:
            app.say("Retrying %d item(s)" % n if n else "Nothing failed")
    elif k == "e":
        v = prompt(app, "Rename run", r["name"])
        if v is not None:
            app.call("rename_run", run_id=rid, name=v)
    elif k == "D":
        if r["status"] in ("running", "paused"):
            app.say("Cancel the run first (x)")
            return False
        c = choose(app, "Delete run", ["Delete run and its .part files", "Delete run, keep .part files",
                                       "Keep it"], 2,
                   "Remove '%s' from history?\nDownloaded files are never deleted." % r["name"])
        if c in (0, 1):
            if app.call("delete_run", run_id=rid, delete_parts=(c == 0)):
                app.say("Deleted from history")
                return True
    return False


# ----------------------------------------------------------------------- run detail
FILE_ATTR = {"done": "good", "skipped": "good", "active": "accent", "failed": "bad",
             "paused": "warn", "queued": 0, "removed": "dim"}


class RunDetail(ListScreen):
    def __init__(self, app, run_id):
        super().__init__(app)
        self.run_id = run_id
        self.title = "Run #%d" % run_id
        self.data = None
        self.collapsed = set()
        self.show_done = True

    def refresh_data(self):
        super().refresh_data()
        old = self.selected()
        d = self.app.call("run_detail", quiet=True, run_id=self.run_id)
        if d is None:
            if self.app.daemon_ok:  # run deleted
                self.app.pop()
            return
        self.data = d
        self.title = "Run #%d: %s" % (self.run_id, d["run"]["name"])
        by_src = {}
        for f in d["files"]:
            by_src.setdefault(f["source_id"], []).append(f)
        rows = []
        for s in d["sources"]:
            if s["status"] == "removed":
                continue
            fl = [f for f in by_src.get(s["id"], []) if f["status"] != "removed"]
            rows.append((("s", s["id"]), s, fl))
            if s["id"] in self.collapsed:
                continue
            for f in fl:
                if not self.show_done and f["status"] in ("done", "skipped"):
                    continue
                rows.append((("f", f["id"]), f, None))
        self.rows = rows
        self.keep_selection(old[0] if old else None)

    def draw(self, h, w):
        app = self.app
        if not self.data:
            app.put(2, 2, "Loading..." if app.daemon_ok else "Daemon not running.", app.c["dim"])
            return
        r = self.data["run"]
        frac = (r["bytes_done"] / r["bytes_total"]) if r["bytes_total"] else 0
        if r["status"] == "completed":
            frac = 1.0
        app.put(2, 2, r["name"], app.c["title"])
        app.put(2, 4 + len(r["name"]), r["status"].upper(),
                app.c.get(STATUS_ATTR.get(r["status"], "dim"), 0) | curses.A_BOLD)
        app.put(3, 2, "Output: %s" % r["output_dir"], app.c["dim"])
        stats = "%5.1f%%  %s / %s%s   %s   ETA %s   files %d/%d   concurrency %s" % (
            100 * frac, human(r["bytes_done"]), human(r["bytes_total"]),
            " (+%d unknown)" % r["sizes_unknown"] if r["sizes_unknown"] else "",
            fmt_speed(r["speed"]), fmt_eta(r["eta"]), r["files_done"], r["files_total"],
            r["concurrency"] or "auto")
        bar_w = max(10, min(30, w - 5 - len(stats)))
        app.put(4, 2, "%s %s" % (app.bar(frac, bar_w), stats), 0, w - 3)
        notes = []
        if r["files_failed"]:
            notes.append(("%d failed (r to retry)" % r["files_failed"], "bad"))
        if r["sources_pending"]:
            notes.append(("listing folders...", "accent"))
        if r["low_space"]:
            notes.append(("%s not enough free disk space for the rest" % app.g("warn"), "bad"))
        if r.get("note") and r["status"] == "paused":
            notes.append((r["note"], "warn"))
        x = 2
        for text, c in notes:
            app.put(5, x, text, app.c[c])
            x += len(text) + 3
        name_w = max(20, w - 52)

        def render(y, idx, row, on, w):
            key, obj, fl = row
            if key[0] == "s":
                s = obj
                done = sum(1 for f in fl if f["status"] in ("done", "skipped"))
                icon = app.g("folder_c") if s["id"] in self.collapsed else app.g("folder")
                state = {"pending": "waiting to list", "listing": "listing...",
                         "listed": "%d/%d files" % (done, len(fl)), "error": "ERROR"}.get(
                    s["status"], s["status"])
                text = "%s [%s] %s  (%s)" % (icon, s["kind"], unquote(s["url"]), state)
                if s.get("error"):
                    text += "  " + s["error"]
                attr = app.c["sel"] if on else (app.c["bad"] if s["status"] == "error"
                                                else app.c["accent"] | curses.A_BOLD)
            else:
                f = obj
                size = f["size"]
                frac = (f["bytes_done"] / size) if size else 0
                icon = {"done": app.g("check"), "skipped": app.g("check"), "failed": app.g("cross"),
                        "paused": app.g("pause"), "active": app.g("arrow"),
                        "queued": app.g("wait")}.get(f["status"], " ")
                name = f["rel_path"]
                if len(name) > name_w:
                    name = "..." + name[-(name_w - 3):]
                if f["status"] == "active":
                    right = "%s %5.1f%% %9s %11s" % (app.bar(frac, 12), 100 * frac,
                                                     human(size), fmt_speed(f.get("speed")))
                elif f["status"] in ("done", "skipped"):
                    right = "%-12s %6s %9s" % ("done" if f["status"] == "done" else "existed", "",
                                               human(size))
                else:
                    right = "%-12s %5.1f%% %9s" % (f["status"], 100 * frac, human(size))
                text = "   %s %-*s %s" % (icon, name_w, name, right)
                if f.get("error") and f["status"] in ("failed", "queued", "paused"):
                    text += "  " + f["error"]
                attr = app.c["sel"] if on else app.c.get(FILE_ATTR.get(f["status"]), 0) or 0
            if on:
                app.fill(y, 1, w - 1, attr)
            app.put(y, 2, text, attr, w - 3)

        self.draw_rows(7, h - 9, w, render)

    def footer(self):
        return ("a add URLs  d remove  space pause file  p pause run  r retry  c concurrency  "
                "x cancel  L log  ? help")

    def help_keys(self):
        return [("a", "add URLs to this run (opens the editor)"),
                ("d", "remove selected URL (and its files) or file"),
                ("space", "pause / unpause the selected file"),
                ("Enter", "folder: collapse/expand; file: details"),
                ("p", "pause / resume the whole run"), ("r", "retry failed files"),
                ("c", "set this run's max concurrent downloads"), ("x", "cancel run"),
                ("e", "rename run"), ("f", "hide / show finished files"), ("L", "event log")]

    def on_key(self, k):
        app = self.app
        if k in (UP, DOWN, TOP, BOTTOM, PGUP, PGDN):
            self.move(k, 10)
            return
        if k == BACK:
            app.pop()
            return
        if not self.data:
            return
        r = self.data["run"]
        row = self.selected()
        if k == "a":
            try:
                urls, bad = app.suspend(lambda: edit_urls(app.cfg))
            except RuntimeError as e:
                app.say(str(e))
                return
            if urls:
                n = app.call("add_urls", run_id=self.run_id, urls=urls)
                if n:
                    app.say("Added %d URL(s) to the end of the queue" % n)
            else:
                app.say("Nothing added")
        elif k == "d" and row:
            key, obj, _ = row
            if key[0] == "s":
                if confirm(app, "Remove this URL and its unfinished files?\n%s\n"
                           "Files already downloaded stay on disk." % obj["url"]):
                    app.call("remove_source", source_id=obj["id"])
            else:
                if obj["status"] in ("done", "skipped"):
                    app.say("Already downloaded - delete it from disk if you don't want it")
                elif confirm(app, "Remove this file from the run?\n%s" % obj["rel_path"]):
                    app.call("remove_file", file_id=obj["id"])
        elif k == " " and row and row[0][0] == "f":
            st = app.call("toggle_file", file_id=row[1]["id"])
            if st:
                app.say("File %s" % st)
        elif k == ENTER and row:
            key, obj, _ = row
            if key[0] == "s":
                self.collapsed ^= {obj["id"]}
            else:
                info(app, "File", "%s\n\nURL:    %s\nSaved:  %s\nStatus: %s\nSize:   %s\n"
                     "Have:   %s\nRetries: %s\n%s" % (
                         obj["rel_path"], obj["url"], obj["dest"], obj["status"], human(obj["size"]),
                         human(obj["bytes_done"]), obj["retries"], obj.get("error") or ""))
        elif k == "c":
            v = prompt(app, "Max concurrent downloads for this run (empty = global setting)",
                       str(r["concurrency"] or ""))
            if v is not None:
                try:
                    val = int(v) if v.strip() else None
                    if val is not None and val < 1:
                        raise ValueError
                    app.call("set_run_concurrency", run_id=self.run_id, value=val)
                    app.say("Concurrency set to %s (global max %d, per host %d still apply)" % (
                        val or "auto", app.cfg["max_concurrent"], app.cfg["max_per_host"]))
                except ValueError:
                    app.say("Enter a whole number of 1 or more")
        elif k == "f":
            self.show_done = not self.show_done
            app.say("Finished files %s" % ("shown" if self.show_done else "hidden"))
        elif k == "L":
            app.push(LogScreen(app, self.run_id))
            return
        elif k in ("p", "x", "r", "e", "D"):
            if run_action(app, r, k) and k == "D":
                app.pop()
                return
        self.refresh_data()


# ----------------------------------------------------------------------- logs
class LogScreen(ListScreen):
    interval = 2.0

    def __init__(self, app, run_id):
        super().__init__(app)
        self.run_id = run_id
        self.title = "Events" + (" for run #%d" % run_id if run_id else "")
        self.follow = True

    def refresh_data(self):
        super().refresh_data()
        ev = self.app.call("events", quiet=True, run_id=self.run_id, limit=1000) or []
        self.rows = [(e["id"], e) for e in ev]
        if self.follow:
            self.sel = max(0, len(self.rows) - 1)

    def draw(self, h, w):
        app = self.app
        if not self.rows:
            app.put(2, 2, "No events yet.", app.c["dim"])
            return

        def render(y, idx, row, on, w):
            e = row[1]
            ts = time.strftime("%m-%d %H:%M:%S", time.localtime(e["ts"]))
            rid = "" if self.run_id else "#%s " % e["run_id"]
            attr = app.c["sel"] if on else app.c.get({"error": "bad", "warn": "warn"}.get(
                e["level"], ""), 0)
            app.put(y, 2, "%s  %s%s" % (ts, rid, e["msg"]), attr, w - 3)

        self.draw_rows(2, h - 4, w, render)

    def on_key(self, k):
        if k in (UP, DOWN, TOP, BOTTOM, PGUP, PGDN):
            self.move(k, 10)
            self.follow = self.sel == len(self.rows) - 1
        elif k == BACK:
            self.app.pop()


class FileLogScreen(LogScreen):
    title = "Daemon log"

    def __init__(self, app):
        super().__init__(app, None)
        self.title = "Daemon log (%s)" % config.LOG_PATH

    def refresh_data(self):
        Screen.refresh_data(self)
        try:
            with open(config.LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 200000))
                lines = f.read().splitlines()[-2000:]
        except OSError as e:
            lines = ["(cannot read log: %s)" % e]
        self.rows = [(i, l) for i, l in enumerate(lines)]
        if self.follow:
            self.sel = max(0, len(self.rows) - 1)

    def draw(self, h, w):
        app = self.app

        def render(y, idx, row, on, w):
            line = row[1]
            attr = app.c["sel"] if on else (app.c["bad"] if " ERROR " in line else 0)
            app.put(y, 2, line, attr, w - 3)

        self.draw_rows(2, h - 4, w, render)


# ----------------------------------------------------------------------- output dir
class OutputDirScreen(ListScreen):
    title = "Output directory"
    interval = 3600

    def __init__(self, app, current=None, on_pick=None):
        super().__init__(app)
        self.on_pick = on_pick
        self.current = current if current is not None else app.cfg["output_dir"]
        self.build()

    def build(self):
        self.rows = [("browse", "Browse folders..."), ("type", "Type a path...")]
        if self.on_pick:
            self.rows.append(("cwd", "Use current directory (%s)" % self.app.cwd))
            if self.app.cfg["output_dir"]:
                self.rows.append(("default", "Use default (%s)" % self.app.cfg["output_dir"]))
        else:
            self.rows.append(("clear", "Use the directory batchdl is started from"))
        self.rows.append(("back", "Back"))

    def draw(self, h, w):
        app = self.app
        label = "This batch saves to:" if self.on_pick else "Default output directory for new batches:"
        app.put(2, 2, label, app.c["accent"])
        cur = self.current or "(the directory you run batchdl from: %s)" % app.cwd
        app.put(3, 4, cur, curses.A_BOLD)
        if self.current:
            try:
                import shutil
                free = shutil.disk_usage(self.current if os.path.isdir(self.current)
                                         else os.path.dirname(self.current) or "/").free
                app.put(4, 4, "%s free" % human(free), app.c["dim"])
            except OSError:
                pass

        def render(y, idx, row, on, w):
            attr = app.c["sel"] if on else 0
            if on:
                app.fill(y, 2, 60, attr)
            app.put(y, 3, ("%s %s" % (app.g("sel"), row[1])) if on else "  " + row[1], attr)

        self.draw_rows(6, len(self.rows), w, render)

    def pick(self, path):
        if path:
            path = os.path.abspath(os.path.expanduser(path))
            if not os.path.isdir(path):
                if not confirm(app=self.app, question="%s does not exist. Create it?" % path,
                               default_no=False):
                    return
                try:
                    os.makedirs(path, exist_ok=True)
                except OSError as e:
                    self.app.say("Cannot create: %s" % e)
                    return
            if not os.access(path, os.W_OK):
                self.app.say("Not writable: %s" % path)
                return
        self.current = path
        if self.on_pick:
            self.on_pick(path or self.app.cwd)
            self.app.pop()
        else:
            self.app.cfg["output_dir"] = path
            self.app.save_cfg()
            self.app.say("Default output directory saved")

    def on_key(self, k):
        app = self.app
        if k in (UP, DOWN, TOP, BOTTOM):
            self.move(k, 5)
            return
        if k == BACK:
            app.pop()
            return
        if k != ENTER:
            return
        key = self.selected()[0]
        if key == "browse":
            start = self.current or app.cwd
            while start and not os.path.isdir(start):
                start = os.path.dirname(start)
            app.push(DirBrowser(app, start or "/", self.pick))
        elif key == "type":
            v = prompt(app, "Output directory", self.current or app.cwd,
                       hint="~ is allowed; the folder is created if missing")
            if v is not None and v.strip():
                self.pick(v.strip())
        elif key == "cwd":
            self.pick(app.cwd)
        elif key == "default":
            self.pick(app.cfg["output_dir"])
        elif key == "clear":
            self.pick("")
        elif key == "back":
            app.pop()


class DirBrowser(ListScreen):
    interval = 3600

    def __init__(self, app, path, on_pick):
        super().__init__(app)
        self.path = os.path.abspath(path)
        self.on_pick = on_pick
        self.hidden = False
        self.load()

    @property
    def title(self):
        return "Browse: " + (self.path or "drives")

    def load(self):
        if not self.path:  # Windows: the list of drives
            self.rows = [("drive", d) for d in windows_drives()]
            self.sel = min(self.sel, max(0, len(self.rows) - 1))
            return
        rows = [("use", "[ Use this folder ]"), ("mkdir", "[ New folder here... ]")]
        parent = os.path.dirname(self.path)
        if parent != self.path:
            rows.append(("up", ".. (parent folder)"))
        elif os.name == "nt":
            rows.append(("up", ".. (all drives)"))
        try:
            names = sorted((n for n in os.listdir(self.path)
                            if os.path.isdir(os.path.join(self.path, n))
                            and (self.hidden or not n.startswith("."))), key=str.lower)
        except OSError as e:
            names = []
            self.app.say("Cannot list: %s" % e)
        rows += [("dir", n + os.sep) for n in names]
        self.rows = rows
        self.sel = min(self.sel, len(rows) - 1)

    def draw(self, h, w):
        app = self.app
        app.put(2, 2, self.path or "Pick a drive", app.c["title"])

        def render(y, idx, row, on, w):
            attr = app.c["sel"] if on else (app.c["accent"] if row[0] not in ("dir", "drive") else 0)
            if on:
                app.fill(y, 1, w - 2, attr)
            app.put(y, 3, row[1], attr, w - 4)

        self.draw_rows(4, h - 6, w, render)

    def footer(self):
        return "l/Enter open  h back  . show hidden  ~ home  s use this folder  ? help"

    def on_key(self, k):
        app = self.app
        if k in (UP, DOWN, TOP, BOTTOM, PGUP, PGDN):
            self.move(k, 10)
            return
        if k == BACK:
            app.pop()
            return
        if k == ".":
            self.hidden = not self.hidden
            self.load()
            return
        if k == "~":
            self.path, self.sel = os.path.expanduser("~"), 0
            self.load()
            return
        if k == "s" and self.path:
            app.pop()
            self.on_pick(self.path)
            return
        if k != ENTER or not self.rows:
            return
        key, label = self.selected()
        if key == "use":
            app.pop()
            self.on_pick(self.path)
        elif key == "mkdir":
            v = prompt(app, "New folder name in " + self.path)
            if v and v.strip():
                try:
                    os.makedirs(os.path.join(self.path, v.strip()), exist_ok=True)
                    self.path, self.sel = os.path.join(self.path, v.strip()), 0
                except OSError as e:
                    app.say("Cannot create: %s" % e)
            self.load()
        elif key == "up":
            old = os.path.basename(self.path) + os.sep if os.path.dirname(self.path) != self.path \
                else self.path
            self.path = os.path.dirname(self.path) if os.path.dirname(self.path) != self.path else ""
            self.load()
            self.keep_selection("dir")
            for i, r in enumerate(self.rows):
                if r[1] == old:
                    self.sel = i
        elif key == "drive":
            self.path, self.sel = label, 0
            self.load()
        elif key == "dir":
            self.path, self.sel = os.path.join(self.path, label[:-1]), 0
            self.load()


# ----------------------------------------------------------------------- config forms
class ConfigScreen(ListScreen):
    interval = 3600

    def __init__(self, app, title, keys):
        super().__init__(app)
        self.title = title
        self.keys = keys
        self.rows = [(k, k) for k in keys] + [("__back", None)]

    def draw(self, h, w):
        app = self.app
        lw = max(len(config.SCHEMA[k][2]) for k in self.keys) + 4

        def render(y, idx, row, on, w):
            attr = app.c["sel"] if on else 0
            if on:
                app.fill(y, 1, w - 2, attr)
            if row[0] == "__back":
                app.put(y, 3, "Back", attr)
                return
            k = row[0]
            label = config.SCHEMA[k][2]
            val = config.display(k, app.cfg[k])
            app.put(y, 3, label.ljust(lw, " "), attr)
            app.put(y, 3 + lw, val, attr | (0 if on else curses.A_BOLD), w - lw - 5)

        self.draw_rows(2, min(len(self.rows), h - 8), w, render)
        row = self.selected()
        if row and row[0] != "__back":
            help_text = config.SCHEMA[row[0]][3]
            y = h - 5
            for line in _wrap(help_text, w - 6)[:3]:
                app.put(y, 3, line, app.c["dim"])
                y += 1

    def footer(self):
        return "l/Enter change  h back  changes apply immediately  ? help"

    def on_key(self, k):
        app = self.app
        if k in (UP, DOWN, TOP, BOTTOM, PGUP, PGDN):
            self.move(k, 10)
            return
        if k == BACK:
            app.pop()
            return
        if k != ENTER:
            return
        key = self.selected()[0]
        if key == "__back":
            app.pop()
            return
        default, typ, label, help_text = config.SCHEMA[key]
        cur = app.cfg[key]
        if typ == "bool":
            new = not cur
        elif typ.startswith("choice:"):
            opts = typ.split(":", 1)[1].split("|")
            i = choose(app, label, opts, opts.index(cur) if cur in opts else 0, help_text)
            if i is None:
                return
            new = opts[i]
        elif typ == "path":
            app.push(OutputDirScreen(app))
            return
        elif typ == "headers":
            v = prompt(app, label, ";; ".join(cur), hint="Name: value;; Name2: value2")
            if v is None:
                return
            new = v
        else:
            v = prompt(app, label, "" if typ == "secret" else str(cur), secret=(typ == "secret"),
                       hint="default: %s" % config.display(key, default))
            if v is None:
                return
            new = v
        try:
            app.cfg[key] = config.coerce(key, new)
        except (ValueError, TypeError) as e:
            app.say("Not saved: %s" % e)
            return
        app.save_cfg()
        if key == "ascii_ui":
            app.utf = unicode_ok(app.cfg)
        if key == "theme":
            app._init_colors()
        app.say("Saved %s = %s" % (label, config.display(key, app.cfg[key])))


def _wrap(text, width):
    words, lines, cur = text.split(), [], ""
    for wd in words:
        if len(cur) + len(wd) + 1 > width and cur:
            lines.append(cur)
            cur = wd
        else:
            cur = (cur + " " + wd).strip()
    if cur:
        lines.append(cur)
    return lines


# ----------------------------------------------------------------------- daemon
class DaemonScreen(MenuScreen):
    interval = 2.0

    def __init__(self, app):
        items = [("Start daemon", self.start), ("Restart daemon", self.restart),
                 ("Stop daemon", self.stop), ("Back", app.pop)]
        super().__init__(app, "Daemon status", items, header="Daemon")
        self.st = None

    def refresh_data(self):
        super().refresh_data()
        self.st = self.app.call("status", quiet=True, which="active")

    def subtitle(self):
        st = self.st
        if not st:
            return "not running"
        up = fmt_eta(st["uptime"])
        cd = ""
        if st.get("cooldowns"):
            cd = "  cooldown: " + ", ".join("%s %ds" % kv for kv in st["cooldowns"].items())
        return "running  pid %d  up %s  v%s  %d/%d downloading  %s%s" % (
            st["pid"], up, st["version"], st["active"], st["workers"], fmt_speed(st["speed"]), cd)

    def start(self):
        from .daemon import start_background
        self.app.say("Starting...")
        self.app.draw_frame()
        ok, how = start_background()
        self.app.say(("Daemon running (%s)" % how) if ok else "Failed to start - see the log file")
        self.refresh_data()

    def restart(self):
        from .daemon import restart_background
        if not confirm(self.app, "Restart the daemon?\nActive downloads pause briefly and resume."):
            return
        self.app.say("Restarting...")
        self.app.draw_frame()
        ok, how = restart_background()
        self.app.say(("Daemon restarted (%s)" % how) if ok else "Restart failed - see the log file")
        self.refresh_data()

    def stop(self):
        from .daemon import systemd_unit_installed
        if not confirm(self.app, "Stop the daemon?\nAll downloads pause until it starts again\n"
                       "(it starts again %s, or when you open batchdl)."
                       % ("when you sign in" if os.name == "nt" else "at boot")):
            return
        if systemd_unit_installed():
            import subprocess
            subprocess.run(["systemctl", "--user", "stop", "batchdl.service"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        else:
            self.app.call("shutdown", quiet=True)
        time.sleep(1)
        self.refresh_data()
        self.app.say("Daemon stopped")


# ======================================================================= entry
def main():
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("batchdl: the interface needs a terminal (use 'batchdl status' in scripts)")
    if not ipc.ping():
        from .daemon import start_background
        print("Starting the batchdl daemon...")
        ok, how = start_background()
        if not ok:
            print("Could not start it; see %s. Opening the interface anyway." % config.LOG_PATH)
            time.sleep(2)

    def run(stdscr):
        app = App(stdscr)
        app.push(MainMenu(app))
        app.loop()

    curses.wrapper(run)
    st = None
    try:
        st = ipc.call("status", which="active", timeout=3)
    except (ipc.DaemonNotRunning, ipc.RemoteError):
        pass
    if st and any(r["status"] == "running" for r in st["runs"]):
        print("Downloads continue in the background. Run 'batchdl' to check on them.")
