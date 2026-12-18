"""Directory-index parsing (Apache, nginx, Caddy, lighttpd, python http.server...)."""
import os
import posixpath
import re
import urllib.parse
from html.parser import HTMLParser

from .net import normalize_url

_BAD_CHARS = re.compile(r'[\x00-\x1f/\\]')
_BAD_CHARS_WIN = re.compile(r'[\x00-\x1f/\\<>:"|?*]')
_RESERVED_WIN = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$', re.I)


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.links.append(v)


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def safe_name(name, windows=None):
    """Make one path component safe for the local filesystem. On Windows, also replace
    the characters Windows forbids, drop trailing dots and spaces, and avoid device names
    such as CON or NUL."""
    if windows is None:
        windows = os.name == "nt"
    name = (_BAD_CHARS_WIN if windows else _BAD_CHARS).sub("_", name).strip()
    if windows:
        name = name.rstrip(". ")
        if _RESERVED_WIN.match(name):
            name = "_" + name
    if name in ("", ".", ".."):
        name = "_"
    return name[:255]


def url_basename(url):
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    return urllib.parse.unquote(posixpath.basename(path)) or urllib.parse.urlsplit(url).netloc


def parse_index(html, base_url):
    """Return (dirs, files) as lists of (name, absolute_url) for direct children of base_url."""
    base = normalize_url(base_url)
    if not base.endswith("/"):
        base += "/"
    bp = urllib.parse.urlsplit(base)
    base_path = urllib.parse.unquote(bp.path)
    parser = _LinkParser()
    parser.feed(html)
    dirs, files, seen = [], [], set()
    for href in parser.links:
        if href.startswith(("mailto:", "javascript:", "#")):
            continue
        absu = urllib.parse.urljoin(base, href)
        p = urllib.parse.urlsplit(absu)
        if p.query or p.scheme not in ("http", "https") or p.netloc.lower() != bp.netloc.lower():
            continue
        path = urllib.parse.unquote(p.path)
        if not path.startswith(base_path) or len(path) <= len(base_path):
            continue
        rest = path[len(base_path):]
        is_dir = rest.endswith("/")
        name = rest.rstrip("/")
        if not name or "/" in name or name in (".", ".."):
            continue
        url = normalize_url(absu)
        if url in seen:
            continue
        seen.add(url)
        (dirs if is_dir else files).append((name, url))
    dirs.sort(key=lambda t: natural_key(t[0]))
    files.sort(key=lambda t: natural_key(t[0]))
    return dirs, files


def walk(base_url, fetch, on_file, should_stop=lambda: False, max_depth=32):
    """Depth-first walk. fetch(url) -> (html, final_url). on_file(url, [rel parts]).
    Files of a folder come before its subfolders, subfolders in natural order
    (so Season 2 comes before Season 10)."""
    root = normalize_url(base_url)
    if not root.endswith("/"):
        root += "/"
    visited = set()

    def visit(url, parts, depth):
        if should_stop() or url in visited or depth > max_depth:
            return
        visited.add(url)
        html, final = fetch(url)
        if final and normalize_url(final).rstrip("/") != url.rstrip("/"):
            final_n = normalize_url(final)
            url = final_n if final_n.endswith("/") else final_n + "/"
        dirs, files = parse_index(html, url)
        for name, furl in files:
            if should_stop():
                return
            on_file(furl, parts + [safe_name(name)])
        for name, durl in dirs:
            visit(durl, parts + [safe_name(name)], depth + 1)

    visit(root, [safe_name(url_basename(root))], 0)
