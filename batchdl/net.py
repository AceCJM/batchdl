"""HTTP helpers: request building, error classification, URL normalisation."""
import base64
import email.utils
import http.client
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

_SAFE_PATH = "/:@!$&'()*+,;=-._~"


class RetryableError(Exception):
    """Temporary problem. retry_after: seconds the server asked us to wait.
    network=True means a connection problem, which never uses up the retry budget."""

    def __init__(self, msg, retry_after=None, status=None, network=False):
        super().__init__(msg)
        self.retry_after = retry_after
        self.status = status
        self.network = network


class FatalError(Exception):
    """Permanent problem (404, 403, bad URL...): retrying will not help."""


class Cancelled(Exception):
    pass


def normalize_url(url):
    """Re-quote the path so 'a b' and 'a%20b' compare equal and are safe to request."""
    p = urllib.parse.urlsplit(url.strip())
    path = urllib.parse.quote(urllib.parse.unquote(p.path), safe=_SAFE_PATH) or "/"
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def host_of(url):
    return urllib.parse.urlsplit(url).netloc.lower()


def valid_url(url):
    p = urllib.parse.urlsplit(url)
    return p.scheme in ("http", "https") and bool(p.netloc)


def parse_retry_after(value):
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def build_request(url, cfg, headers=None, method="GET"):
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent", cfg.get("user_agent") or "batchdl")
    req.add_header("Accept-Encoding", "identity")
    for h in cfg.get("headers") or []:
        name, _, value = h.partition(":")
        req.add_header(name.strip(), value.strip())
    if cfg.get("auth_user"):
        token = base64.b64encode(("%s:%s" % (cfg["auth_user"], cfg.get("auth_pass", ""))).encode())
        req.add_header("Authorization", "Basic " + token.decode())
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    return req


def open_url(url, cfg, headers=None, method="GET"):
    """Open a URL; returns the response or raises RetryableError/FatalError.
    416 is returned to the caller as a response-like HTTPError (it needs special handling)."""
    req = build_request(url, cfg, headers, method)
    try:
        return urllib.request.urlopen(req, timeout=cfg.get("connect_timeout", 30))
    except urllib.error.HTTPError as e:
        code = e.code
        if code == 416:
            return e
        ra = parse_retry_after(e.headers.get("Retry-After") if e.headers else None)
        e.close()
        if code == 429:
            raise RetryableError("HTTP 429 Too Many Requests", ra, code)
        if code in (408, 425, 500, 502, 503, 504, 520, 521, 522, 523, 524):
            raise RetryableError("HTTP %d %s" % (code, e.reason), ra, code)
        raise FatalError("HTTP %d %s" % (code, e.reason))
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise FatalError("TLS certificate error: %s" % reason)
        raise RetryableError("Network error: %s" % reason, network=True)
    except (socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException, OSError) as e:
        raise RetryableError("Network error: %s" % (e or type(e).__name__), network=True)


def content_range_total(value):
    """'bytes 100-199/1000' -> (100, 1000); total may be None for '*'."""
    if not value:
        return None, None
    try:
        unit, _, rest = value.partition(" ")
        rng, _, total = rest.partition("/")
        start = int(rng.split("-")[0])
        return start, (None if total.strip() == "*" else int(total))
    except (ValueError, IndexError):
        return None, None


def probe(url, cfg):
    """Fetch the size and validators of a file with a 1-byte range request.
    Returns dict(size, etag, last_modified, is_html)."""
    resp = open_url(url, cfg, {"Range": "bytes=0-0"})
    try:
        status = getattr(resp, "status", None) or resp.getcode()
        h = resp.headers
        size = None
        if status == 206:
            _, size = content_range_total(h.get("Content-Range"))
        elif status == 200 and h.get("Content-Length"):
            size = int(h.get("Content-Length"))
        ctype = (h.get("Content-Type") or "").lower()
        return {"size": size, "etag": h.get("ETag"), "last_modified": h.get("Last-Modified"),
                "is_html": ctype.startswith("text/html") or ctype.startswith("application/xhtml")}
    finally:
        resp.close()


def fetch_text(url, cfg, limit=20 * 1024 * 1024):
    resp = open_url(url, cfg)
    try:
        status = getattr(resp, "status", None) or resp.getcode()
        if status >= 400:
            raise FatalError("HTTP %d" % status)
        data = resp.read(limit)
        final_url = resp.geturl()
        charset = resp.headers.get_content_charset() or "utf-8"
    except (socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException) as e:
        raise RetryableError("Network error: %s" % e, network=True)
    finally:
        resp.close()
    return data.decode(charset, errors="replace"), final_url
