"""Edit URL lists in vim/nano/$EDITOR."""
import os
import shlex
import shutil
import subprocess
import tempfile

from .net import normalize_url, valid_url

TEMPLATE = """\
# Put one URL per line, then save and quit the editor.
#   Folder:  https://example.org/Media/TV_Shows/Some_Show/     (downloads everything inside)
#   File:    https://example.org/Media/Movies/Some_Movie.mkv
# Downloads happen in the order listed. Lines starting with # are ignored.
# Save an empty list to cancel.

"""


def pick_editor(cfg):
    for cand in (cfg.get("editor"), os.environ.get("VISUAL"), os.environ.get("EDITOR")):
        if cand and shutil.which(shlex.split(cand)[0]):
            return shlex.split(cand)
    for name in ("nano", "vim", "vi", "notepad"):
        if shutil.which(name):
            return [name]
    raise RuntimeError("No text editor found. Install nano or vim, or set one in Settings.")


def edit_text(cfg, initial):
    cmd = pick_editor(cfg)
    fd, path = tempfile.mkstemp(prefix="batchdl-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(initial)
        subprocess.call(cmd + [path])
        with open(path, "r", encoding="utf-8", errors="replace") as f:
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
