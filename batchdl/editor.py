"""Edit URL lists in vim/nano/$EDITOR."""
import os
import shlex
import shutil
import subprocess
import tempfile
import time

from .net import normalize_url, valid_url

TEMPLATE = """\
# Put one URL per line, then save and quit the editor.
#   Folder:  https://example.org/Media/TV_Shows/Some_Show/     (downloads everything inside)
#   File:    https://example.org/Media/Movies/Some_Movie.mkv
# Downloads happen in the order listed. Lines starting with # are ignored.
# Save an empty list to cancel.

"""


# GUI editors that return at once unless told to wait for the file to be closed.
_WAIT_FLAGS = {"code": "--wait", "code-insiders": "--wait", "codium": "--wait",
               "subl": "--wait", "gedit": "--wait", "kate": "--block"}


def split_command(cand, windows=None):
    """Split an editor command line. A path to an existing file is kept whole, so
    C:\\Program Files\\Notepad++\\notepad++.exe works without quotes."""
    if windows is None:
        windows = os.name == "nt"
    cand = cand.strip()
    if os.path.isfile(cand.strip('"')):
        return [cand.strip('"')]
    if windows:  # shlex in POSIX mode would eat the backslashes of Windows paths
        return [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t
                for t in shlex.split(cand, posix=False)]
    return shlex.split(cand)


def pick_editor(cfg):
    for cand in (cfg.get("editor"), os.environ.get("VISUAL"), os.environ.get("EDITOR")):
        if cand and cand.strip():
            cmd = split_command(cand)
            if cmd and shutil.which(cmd[0]):
                name = os.path.splitext(os.path.basename(cmd[0]))[0].lower()
                flag = _WAIT_FLAGS.get(name)
                if flag and flag not in cmd and "-w" not in cmd:
                    cmd.append(flag)
                return cmd
    names = ("notepad", "nano", "vim", "vi") if os.name == "nt" else ("nano", "vim", "vi")
    for name in names:
        if shutil.which(name):
            return [name]
    raise RuntimeError("No text editor found. Install nano or vim, or set one in Settings.")


def edit_text(cfg, initial):
    cmd = pick_editor(cfg)
    fd, path = tempfile.mkstemp(prefix="batchdl-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(initial)
        before = os.stat(path).st_mtime_ns
        started = time.monotonic()
        subprocess.call(cmd + [path])
        if time.monotonic() - started < 2 and os.stat(path).st_mtime_ns == before:
            # The editor handed the file to a window of its own and returned at once.
            try:
                input("\nEdit the list in the editor window, save it, then press Enter here... ")
            except EOFError:
                pass
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def parse_urls(text):
    """Return (urls, bad_lines). Keeps order, drops duplicates and comments."""
    urls, bad, seen = [], [], set()
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        if not valid_url(line):
            bad.append(line)
            continue
        n = normalize_url(line)
        if n in seen:
            continue
        seen.add(n)
        urls.append(n)
    return urls, bad


def edit_urls(cfg, existing=None):
    body = TEMPLATE + ("\n".join(existing) + "\n" if existing else "")
    return parse_urls(edit_text(cfg, body))
