"""Download one file with resume, periodic fsync checkpoints and atomic completion.

Crash safety:
  * data goes to <dest>.part; every checkpoint the file is fsynced *before* the byte
    count is recorded, so the recorded count never exceeds what is safely on disk;
  * on resume the .part is truncated back to the recorded count (anything after it
    may be torn) and the rest is requested with Range + If-Range;
  * when complete and the size checks out, the .part is fsynced and renamed into place.
"""
import errno
import http.client
import os
import socket
import time

from .config import run_as_note
from .net import Cancelled, FatalError, RetryableError, content_range_total, open_url

CHUNK = 256 * 1024


class DiskFull(Exception):
    pass


class SkipExisting(Exception):
    pass


def fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def unique_path(dest):
    base, ext = os.path.splitext(dest)
    n = 1
    while True:
        cand = "%s (%d)%s" % (base, n, ext)
        if not os.path.exists(cand) and not os.path.exists(cand + ".part"):
            return cand
        n += 1


class Job:
    """Everything the downloader needs about one file, plus hooks back into the engine."""

    def __init__(self, file_row, cfg, cancel_event, before_request=None, throttle=None,
                 on_progress=None, on_checkpoint=None, on_meta=None, check_space=None):
        self.f = file_row
        self.cfg = cfg
        self.cancel = cancel_event
        self.before_request = before_request or (lambda: None)
        self.throttle = throttle or (lambda n: None)
        self.on_progress = on_progress or (lambda n: None)
        self.on_checkpoint = on_checkpoint or (lambda n: None)
        self.on_meta = on_meta or (lambda **kw: None)
        self.check_space = check_space or (lambda need: None)


def download(job):
    """Returns ('done'|'skipped', dest, size). Raises RetryableError, FatalError,
    Cancelled, DiskFull."""
    f, cfg = job.f, job.cfg
    dest = f["dest"]
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)

    # Where to resume from: never trust more than the last recorded checkpoint.
    start = 0
    if os.path.exists(part):
        on_disk = os.path.getsize(part)
        start = min(on_disk, int(f.get("bytes_done") or 0))
        if on_disk != start:
            with open(part, "r+b") as fh:
                fh.truncate(start)
                fh.flush()
                os.fsync(fh.fileno())
    validator = f.get("etag") or f.get("last_modified")
    if start > 0 and not validator:
        # Without an ETag/Last-Modified we cannot tell if the file changed; still resume,
        # the final size check catches most problems.
        pass

    headers = {}
    if start > 0:
        headers["Range"] = "bytes=%d-" % start
        if validator:
            headers["If-Range"] = validator

    if job.cancel.is_set():
        raise Cancelled()
    job.before_request()
    resp = open_url(f["url"], cfg, headers)
    try:
        status = getattr(resp, "status", None) or resp.getcode()
        h = resp.headers
        total = f.get("size")

        if status == 416:
            # Range not satisfiable: either we already have everything, or the file shrank.
            _, srv_total = content_range_total(h.get("Content-Range"))
            if srv_total is not None and srv_total == start and start > 0:
                total = start
                job.on_meta(size=total)
                return _finish(job, part, dest, total)
            _reset_part(part)
            job.on_checkpoint(0)
            raise RetryableError("Server rejected resume (416); restarting file")

        if status == 206:
            got_start, srv_total = content_range_total(h.get("Content-Range"))
            if got_start != start:
                _reset_part(part)
                job.on_checkpoint(0)
                raise RetryableError("Server resumed at the wrong offset; restarting file")
            if srv_total is not None:
                total = srv_total
        elif status == 200:
            if start > 0:
                # Range ignored or file changed (If-Range failed): start over cleanly.
                start = 0
            cl = h.get("Content-Length")
            if cl is not None and cl.isdigit():
                total = int(cl)
        else:
            raise FatalError("Unexpected HTTP status %s" % status)

        job.on_meta(size=total, etag=h.get("ETag"), last_modified=h.get("Last-Modified"))

        # Existing complete file handling (needs the size, so done after headers arrive).
        if start == 0 and os.path.exists(dest):
            policy = cfg.get("existing_files", "skip")
            if policy == "skip" and total is not None and os.path.getsize(dest) == total:
                raise SkipExisting()
            if policy == "rename":
                dest = unique_path(dest)
                part = dest + ".part"
                job.on_meta(dest=dest)

        if total is not None:
            job.check_space(total - start)

        mode = "r+b" if start > 0 else "wb"
        written = start
        ckpt_bytes = max(1, int(cfg.get("checkpoint_mb", 8))) * 1024 * 1024
        last_ckpt_bytes = start
        last_ckpt_time = time.monotonic()
        try:
            fh = open(part, mode)
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise DiskFull(str(e))
            raise FatalError("Cannot write %s: %s%s" % (part, e.strerror or e, run_as_note(e)))
        with fh:
            fh.seek(start)
            if start == 0:
                fh.truncate(0)
            job.on_checkpoint(start)
            while True:
                if job.cancel.is_set():
                    _checkpoint(fh, job, written)
                    raise Cancelled()
                try:
                    chunk = resp.read(CHUNK)
                except (socket.timeout, TimeoutError, ConnectionError,
                        http.client.HTTPException, OSError) as e:
                    _checkpoint(fh, job, written)
                    raise RetryableError("Connection lost: %s" % (e or type(e).__name__),
                                         network=True)
                if not chunk:
                    break
                try:
                    fh.write(chunk)
                except OSError as e:
                    if e.errno == errno.ENOSPC:
                        _checkpoint(fh, job, last_ckpt_bytes, sync_only=True)
                        raise DiskFull(str(e))
                    raise
                written += len(chunk)
                job.on_progress(written)
                job.throttle(len(chunk))
                now = time.monotonic()
                if written - last_ckpt_bytes >= ckpt_bytes or now - last_ckpt_time >= 5:
                    _checkpoint(fh, job, written)
                    last_ckpt_bytes, last_ckpt_time = written, now
            fh.flush()
            os.fsync(fh.fileno())
            job.on_checkpoint(written)

        if total is not None and written != total:
            raise RetryableError("Incomplete: got %d of %d bytes" % (written, total), network=True)
        if total is None:
            total = written
            job.on_meta(size=total)
        return _finish(job, part, dest, total)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _checkpoint(fh, job, nbytes, sync_only=False):
    try:
        fh.flush()
        os.fsync(fh.fileno())
    except OSError:
        return
    if not sync_only:
        job.on_checkpoint(nbytes)


def _reset_part(part):
    try:
        os.remove(part)
    except FileNotFoundError:
        pass


def _finish(job, part, dest, total):
    size = os.path.getsize(part)
    if size != total:
        raise RetryableError("Size check failed: have %d, expected %d" % (size, total))
    replace_file(part, dest)
    fsync_dir(os.path.dirname(dest) or ".")
    return "done", dest, total


def replace_file(src, dest, tries=10):
    """os.replace, retried briefly on Windows, where a virus scanner or indexer may hold
    a freshly written file open for a moment."""
    for i in range(tries):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if os.name != "nt" or i == tries - 1:
                raise
            time.sleep(0.5)
