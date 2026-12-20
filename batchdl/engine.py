"""The scheduler: runs, a shared worker pool, per-host limits, retries and listing."""
import collections
import logging
import os
import random
import shutil
import threading
import time
import traceback

from . import config as config_mod
from .downloader import DiskFull, Job, SkipExisting, download
from .listing import safe_name, url_basename, walk
from .net import (Cancelled, FatalError, RetryableError, fetch_text, host_of, normalize_url,
                  probe, valid_url)

log = logging.getLogger("batchdl")


class TokenBucket:
    def __init__(self, rate_bytes):
        self.lock = threading.Lock()
        self.rate = rate_bytes
        self.tokens = rate_bytes
        self.last = time.monotonic()

    def set_rate(self, rate_bytes):
        with self.lock:
            self.rate = rate_bytes
            self.tokens = min(self.tokens, rate_bytes)

    def consume(self, n):
        with self.lock:
            if self.rate <= 0:
                return
            now = time.monotonic()
            self.tokens = min(self.rate, self.tokens + (now - self.last) * self.rate)
            self.last = now
            self.tokens -= n
            wait = -self.tokens / self.rate if self.tokens < 0 else 0
        if wait > 0:
            time.sleep(min(wait, 5))


class Active:
    def __init__(self, f):
        self.file_id = f["id"]
        self.run_id = f["run_id"]
        self.host = host_of(f["url"])
        self.cancel = threading.Event()
        self.reason = None
        self.start_bytes = int(f.get("bytes_done") or 0)
        self.bytes = self.start_bytes
        self.size = f.get("size")
        self.samples = collections.deque(maxlen=50)
        self.samples.append((time.monotonic(), self.bytes))
        self.started = time.time()

    def update(self, n):
        self.bytes = n
        now = time.monotonic()
        if now - self.samples[-1][0] >= 0.5:
            self.samples.append((now, n))

    def speed(self):
        now = time.monotonic()
        recent = [s for s in self.samples if now - s[0] <= 6]
        if not recent:
            return 0.0
        t0, b0 = recent[0]
        dt = now - t0
        if dt < 0.5:
            return 0.0
        return max(0.0, (self.bytes - b0) / dt)

    def stop(self, reason):
        if self.reason is None:
            self.reason = reason
        self.cancel.set()


class EngineError(Exception):
    pass


class Engine:
    def __init__(self, db):
        self.db = db
        self.cfg = config_mod.load()
        self.cond = threading.Condition(threading.RLock())
        self.active = {}                      # file_id -> Active
        self.host_active = collections.Counter()
        self.host_cooldown = {}               # host -> epoch until which we back off
        self.next_slot = {}                   # host -> monotonic time of next allowed request
        self.slot_lock = threading.Lock()
        self.net_attempts = collections.Counter()  # file_id -> consecutive network failures
        self.bucket = TokenBucket(self.cfg["bandwidth_limit_kbps"] * 1024)
        self.workers = []
        self.stopping = False
        self.rr = 0
        self.started = time.time()
        self.lister = None

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        self.db.recover()
        for r in self.db.runs(["running"]):
            self.db.event(r["id"], "Daemon started; resuming run")
        self._resize_pool()
        self.lister = threading.Thread(target=self._lister_loop, name="lister", daemon=True)
        self.lister.start()

    def stop(self, timeout=20):
        with self.cond:
            self.stopping = True
            for a in self.active.values():
                a.stop("shutdown")
            self.cond.notify_all()
        deadline = time.time() + timeout
        for w in list(self.workers):
            w.join(max(0.1, deadline - time.time()))
        if self.lister:
            self.lister.join(max(0.1, deadline - time.time()))

    def reload_config(self):
        with self.cond:
            self.cfg = config_mod.load()
            self.bucket.set_rate(self.cfg["bandwidth_limit_kbps"] * 1024)
            self._resize_pool()
            self.cond.notify_all()

    def _resize_pool(self):
        with self.cond:
            self.workers = [w for w in self.workers if w.is_alive()]
            want = self.cfg["max_concurrent"]
            while len(self.workers) < want:
                t = threading.Thread(target=self._worker_loop, name="worker", daemon=True)
                self.workers.append(t)
                t.start()
            self.cond.notify_all()

    # ------------------------------------------------------------------ request pacing
    def _cooldown_left(self, host):
        return max(0.0, self.host_cooldown.get(host, 0) - time.time())

    def _set_cooldown(self, host, seconds):
        until = time.time() + seconds
        if until > self.host_cooldown.get(host, 0):
            self.host_cooldown[host] = until

    def _before_request(self, host, cancel=None):
        """Space out requests to one host and wait out any 429 cooldown."""
        while True:
            left = self._cooldown_left(host)
            if left <= 0:
                break
            if self.stopping or (cancel is not None and cancel.is_set()):
                raise Cancelled()
            time.sleep(min(left, 1.0))
        rps = max(0.01, float(self.cfg["requests_per_sec"]))
        with self.slot_lock:
            now = time.monotonic()
            slot = max(now, self.next_slot.get(host, 0))
            self.next_slot[host] = slot + 1.0 / rps
        wait = slot - now
        while wait > 0:
            if self.stopping or (cancel is not None and cancel.is_set()):
                raise Cancelled()
            time.sleep(min(wait, 0.5))
            wait -= 0.5

    def _backoff(self, attempt, retry_after=None):
        if retry_after is not None:
            return max(1.0, retry_after)
        base = float(self.cfg["retry_base_delay"])
        delay = min(float(self.cfg["retry_max_delay"]), base * (2 ** min(attempt, 16)))
        return delay * random.uniform(0.8, 1.2)

    # ------------------------------------------------------------------ workers
    def _worker_loop(self):
        me = threading.current_thread()
        while True:
            with self.cond:
                if self.stopping:
                    return
                idx = self.workers.index(me) if me in self.workers else None
                if idx is None or idx >= self.cfg["max_concurrent"]:
                    # pool was shrunk: the surplus workers exit when idle
                    if me in self.workers:
                        self.workers.remove(me)
                    return
                picked = self._pick()
                if not picked:
                    self.cond.wait(1.0)
                    continue
                a, f = picked
            try:
                self._run_job(a, f)
            except Exception:
                log.error("worker crashed on file %s:\n%s", f["id"], traceback.format_exc())
            finally:
                with self.cond:
                    self.active.pop(a.file_id, None)
                    self.host_active[a.host] -= 1
                    self.cond.notify_all()
                self._check_run_done(a.run_id)

    def _pick(self):
        if len(self.active) >= self.cfg["max_concurrent"]:
            return None
        runs = self.db.runs(["running"])
        if not runs:
            return None
        now = time.time()
        n = len(runs)
        for i in range(n):
            run = runs[(self.rr + i) % n]
            in_run = sum(1 for a in self.active.values() if a.run_id == run["id"])
            if run["concurrency"] and in_run >= run["concurrency"]:
                continue
            for f in self.db.queued_files(run["id"], now):
                if f["id"] in self.active:
                    continue
                host = host_of(f["url"])
                if self._cooldown_left(host) > 0:
                    continue
                if self.host_active[host] >= self.cfg["max_per_host"]:
                    continue
                self.db.set_file(f["id"], status="active")
                a = Active(f)
                self.active[f["id"]] = a
                self.host_active[host] += 1
                self.rr = (self.rr + i + 1) % n
                return a, f
        return None

    def _check_space(self, dest, need):
        d = os.path.dirname(dest) or "."
        try:
            free = shutil.disk_usage(d).free
        except OSError:
            return
        margin = float(self.cfg["disk_margin_gb"]) * 1024 ** 3
        if free - margin < need:
            raise DiskFull("Not enough disk space: need %s, %s free (keeping %s spare)" % (
                human(need), human(free), human(margin)))

    def _run_job(self, a, f):
        db = self.db
        cfg = dict(self.cfg)
        fid = f["id"]

        def on_meta(**kw):
            kw = {k: v for k, v in kw.items() if v is not None}
            if "size" in kw:
                a.size = kw["size"]
            if kw:
                db.set_file(fid, **kw)
                if "dest" in kw:
                    f["dest"] = kw["dest"]

        job = Job(f, cfg, a.cancel,
                  before_request=lambda: self._before_request(a.host, a.cancel),
                  throttle=self.bucket.consume,
                  on_progress=a.update,
                  on_checkpoint=lambda n: db.set_file(fid, bytes_done=n),
                  on_meta=on_meta,
                  check_space=lambda need: self._check_space(f["dest"], need))
        try:
            _, dest, size = download(job)
            db.set_file(fid, status="done", bytes_done=size, size=size, error=None, retries=0)
            self.net_attempts.pop(fid, None)
            db.event(f["run_id"], "Done: %s (%s)" % (f["rel_path"], human(size)))
        except SkipExisting:
            db.set_file(fid, status="skipped", bytes_done=a.size or 0, error="already exists")
            db.event(f["run_id"], "Skipped (already exists): %s" % f["rel_path"])
        except Cancelled:
            reason = a.reason or "shutdown"
            if reason == "remove":
                db.set_file(fid, status="removed")
                self._drop_part(f)
            elif reason == "pause_file":
                db.set_file(fid, status="paused")
            else:  # run paused / cancelled / daemon stopping: back in the queue
                db.set_file(fid, status="queued")
        except DiskFull as e:
            db.set_file(fid, status="queued", error=str(e))
            db.set_run(f["run_id"], status="paused", note=str(e))
            db.event(f["run_id"], "Paused: %s" % e, "error")
            self._pause_actives(f["run_id"], "pause")
        except RetryableError as e:
            self._retry(f, a, str(e), e.retry_after, e.status, e.network)
        except FatalError as e:
            db.set_file(fid, status="failed", error=str(e))
            db.event(f["run_id"], "Failed: %s: %s" % (f["rel_path"], e), "error")
        except Exception as e:  # unexpected bug or OS error: retry, counting toward the limit
            log.error("download error %s:\n%s", f["url"], traceback.format_exc())
            note = config_mod.run_as_note(e) if isinstance(e, PermissionError) else ""
            self._retry(f, a, "%s: %s%s" % (type(e).__name__, e, note), None, None, False)

    def _retry(self, f, a, msg, retry_after, status, network):
        fid = f["id"]
        progressed = a.bytes - a.start_bytes >= 1024 * 1024
        row = self.db.file(fid) or f
        retries = 0 if progressed else int(row.get("retries") or 0)
        if status == 429 or (status and status >= 500):
            self._set_cooldown(a.host, self._backoff(retries, retry_after))
        if network:
            # Connection problems never use up the retry budget (the server or link may be
            # down for hours); they just back off. Progress resets the backoff.
            self.net_attempts[fid] = 0 if progressed else self.net_attempts[fid] + 1
            delay = self._backoff(self.net_attempts[fid])
        else:
            retries += 1
            if retries > int(self.cfg["max_retries"]):
                self.db.set_file(fid, status="failed", retries=retries, error=msg)
                self.db.event(f["run_id"], "Failed after %d retries: %s: %s" % (
                    retries - 1, f["rel_path"], msg), "error")
                return
            delay = self._backoff(retries - 1, retry_after)
        self.db.set_file(fid, status="queued", retries=retries, next_try=time.time() + delay,
                         error="%s (retrying in %ds)" % (msg, delay))
        self.db.event(f["run_id"], "%s: %s, retrying in %ds" % (f["rel_path"], msg, delay), "warn")

    def _drop_part(self, f):
        if self.cfg["keep_part_on_remove"]:
            return
        row = self.db.file(f["id"]) or f
        try:
            os.remove(row["dest"] + ".part")
        except OSError:
            pass

    def _pause_actives(self, run_id, reason):
        with self.cond:
            for a in self.active.values():
                if a.run_id == run_id:
                    a.stop(reason)

    def _check_run_done(self, run_id):
        with self.cond:
            run = self.db.run(run_id)
            if not run or run["status"] != "running":
                return
            busy = self.db.one(
                "SELECT (SELECT COUNT(*) FROM sources WHERE run_id=? AND status IN "
                "('pending','listing')) + (SELECT COUNT(*) FROM files WHERE run_id=? AND status IN "
                "('queued','active','paused')) n", (run_id, run_id))["n"]
            if busy or any(a.run_id == run_id for a in self.active.values()):
                return
            bad = self.db.one(
                "SELECT (SELECT COUNT(*) FROM sources WHERE run_id=? AND status='error') + "
                "(SELECT COUNT(*) FROM files WHERE run_id=? AND status='failed') n",
                (run_id, run_id))["n"]
            status = "incomplete" if bad else "completed"
            self.db.set_run(run_id, status=status, finished=time.time())
            self.db.event(run_id, "Run %s%s" % (status, " (%d failed)" % bad if bad else ""),
                          "error" if bad else "info")

    # ------------------------------------------------------------------ listing / probing
    def _lister_loop(self):
        attempts = collections.Counter()
        while not self.stopping:
            try:
                src = self.db.next_pending_source()
                if src:
                    self._list_source(src, attempts)
                    continue
                if self.cfg["probe_sizes"]:
                    f = self.db.next_unprobed()
                    if f:
                        self._probe_file(f)
                        continue
            except Exception:
                log.error("lister error:\n%s", traceback.format_exc())
                time.sleep(2)
            with self.cond:
                self.cond.wait(2.0)

    def _source_alive(self, sid, run_id):
        if self.stopping:
            return False
        s = self.db.source(sid)
        r = self.db.run(run_id)
        return bool(s and r and s["status"] == "listing" and r["status"] == "running")

    def _list_source(self, src, attempts):
        sid, run_id, url = src["id"], src["run_id"], src["url"]
        run = self.db.run(run_id)
        self.db.set_source(sid, status="listing", error=None)
        host = host_of(url)
        try:
            kind = src["kind"]
            if kind == "auto":
                self._before_request(host)
                info = probe(url, self.cfg)
                if info["is_html"]:
                    kind = "folder"
                    url = url.rstrip("/") + "/"
                else:
                    kind = "file"
                self.db.set_source(sid, kind=kind, url=url)
                if kind == "file":
                    rel = safe_name(url_basename(url))
                    self.db.add_file(run_id, sid, 0, url, rel, os.path.join(run["output_dir"], rel),
                                     info["size"])
                    self.db.x("UPDATE files SET probed=1, etag=COALESCE(etag,?), "
                              "last_modified=COALESCE(last_modified,?) WHERE run_id=? AND url=?",
                              (info["etag"], info["last_modified"], run_id, url))
            elif kind == "file":
                rel = safe_name(url_basename(url))
                self.db.add_file(run_id, sid, 0, url, rel, os.path.join(run["output_dir"], rel))

            if kind == "folder":
                counter = [0]

                def fetch(u):
                    self._before_request(host)
                    return fetch_text(u, self.cfg)

                def on_file(furl, parts):
                    rel = os.path.join(*parts)
                    self.db.add_file(run_id, sid, counter[0], furl, rel,
                                     os.path.join(run["output_dir"], rel))
                    counter[0] += 1
                    if counter[0] % 5 == 1:
                        with self.cond:
                            self.cond.notify_all()

                walk(url, fetch, on_file, should_stop=lambda: not self._source_alive(sid, run_id))
                if not self._source_alive(sid, run_id):
                    s = self.db.source(sid)
                    if s and s["status"] == "listing":
                        self.db.set_source(sid, status="pending")
                    return
                if counter[0] == 0:
                    self.db.event(run_id, "No files found in %s" % url, "warn")
                else:
                    self.db.event(run_id, "Listed %d files in %s" % (counter[0], url))
            s = self.db.source(sid)
            if s and s["status"] == "listing":
                self.db.set_source(sid, status="listed")
            attempts.pop(sid, None)
        except Cancelled:
            self.db.set_source(sid, status="pending")
        except FatalError as e:
            self.db.set_source(sid, status="error", error=str(e))
            self.db.event(run_id, "Cannot read %s: %s" % (url, e), "error")
        except RetryableError as e:
            attempts[sid] += 1
            if e.status == 429 or (e.status and e.status >= 500):
                self._set_cooldown(host, self._backoff(attempts[sid] - 1, e.retry_after))
            if not e.network and attempts[sid] > int(self.cfg["max_retries"]):
                self.db.set_source(sid, status="error", error=str(e))
                self.db.event(run_id, "Giving up on %s: %s" % (url, e), "error")
            else:
                delay = self._backoff(attempts[sid] - 1, e.retry_after)
                self.db.set_source(sid, status="pending", error="%s (retrying in %ds)" % (e, delay))
                self.db.event(run_id, "Listing %s: %s, retrying in %ds" % (url, e, delay), "warn")
                end = time.time() + delay
                while time.time() < end and not self.stopping:
                    time.sleep(0.5)
        finally:
            with self.cond:
                self.cond.notify_all()
            self._check_run_done(run_id)

    def _probe_file(self, f):
        host = host_of(f["url"])
        try:
            self._before_request(host)
            info = probe(f["url"], self.cfg)
            row = self.db.file(f["id"])
            if row and row["size"] is None:
                self.db.set_file(f["id"], size=info["size"], probed=1,
                                 etag=row["etag"] or info["etag"],
                                 last_modified=row["last_modified"] or info["last_modified"])
            else:
                self.db.set_file(f["id"], probed=1)
        except RetryableError as e:
            if e.status == 429:
                self._set_cooldown(host, self._backoff(1, e.retry_after))
            else:
                self.db.set_file(f["id"], probed=1)
        except (FatalError, Cancelled):
            self.db.set_file(f["id"], probed=1)

    # ------------------------------------------------------------------ commands
    def create_run(self, name, output_dir, urls, start=True):
        urls = clean_urls(urls)
        if not urls:
            raise EngineError("No valid http(s) URLs given")
        output_dir = os.path.abspath(os.path.expanduser(output_dir))
        try:
            os.makedirs(output_dir, exist_ok=True)
        except OSError as e:
            raise EngineError("Cannot create %s: %s%s" % (output_dir, e.strerror or e,
                                                         config_mod.run_as_note(e)))
        if not os.access(output_dir, os.W_OK):
            raise EngineError("Output directory is not writable: %s%s" % (
                output_dir, config_mod.run_as_note()))
        name = (name or "").strip() or safe_name(url_basename(urls[0]))
        with self.cond:
            run_id = self.db.create_run(name, output_dir, "running" if start else "draft")
            for u in urls:
                self.db.add_source(run_id, u, "folder" if u.endswith("/") else "auto")
            self.db.event(run_id, "Created with %d URL(s) -> %s" % (len(urls), output_dir))
            self.cond.notify_all()
        return run_id

    def _need_run(self, run_id):
        run = self.db.run(run_id)
        if not run:
            raise EngineError("No run %s" % run_id)
        return run

    def add_urls(self, run_id, urls):
        run = self._need_run(run_id)
        if run["status"] == "cancelled":
            raise EngineError("Run is cancelled")
        urls = clean_urls(urls)
        if not urls:
            raise EngineError("No valid http(s) URLs given")
        added = rescanned = 0
        with self.cond:
            existing = {s["url"].rstrip("/"): s for s in self.db.sources(run_id)
                        if s["status"] != "removed"}
            for u in urls:
                s = existing.get(u.rstrip("/"))
                if s is None:
                    self.db.add_source(run_id, u, "folder" if u.endswith("/") else "auto")
                    added += 1
                elif s["kind"] == "folder" and s["status"] in ("listed", "error"):
                    # Already in the run: list it again; only new files get queued.
                    self.db.set_source(s["id"], status="pending", error=None)
                    rescanned += 1
            if not added and not rescanned:
                raise EngineError("Those URLs are already in this run")
            if run["status"] in ("completed", "incomplete"):
                self.db.set_run(run_id, status="running", finished=None)
            self.db.event(run_id, "Added %d URL(s)%s" % (
                added, ", re-scanning %d folder(s) for new files" % rescanned if rescanned else ""))
            self.cond.notify_all()
        return added + rescanned

    def start_run(self, run_id):
        return self.resume_run(run_id)

    def pause_run(self, run_id):
        run = self._need_run(run_id)
        if run["status"] not in ("running",):
            raise EngineError("Run is %s" % run["status"])
        with self.cond:
            self.db.set_run(run_id, status="paused", note="Paused by user")
            self._pause_actives(run_id, "pause")
            self.db.event(run_id, "Paused")
        return True

    def resume_run(self, run_id):
        run = self._need_run(run_id)
        if run["status"] not in ("paused", "draft"):
            raise EngineError("Run is %s" % run["status"])
        with self.cond:
            self.db.set_run(run_id, status="running", note=None)
            self.db.x("UPDATE files SET next_try=0 WHERE run_id=? AND status='queued'", (run_id,))
            self.db.event(run_id, "Resumed")
            self.cond.notify_all()
        self._check_run_done(run_id)
        return True

    def cancel_run(self, run_id):
        run = self._need_run(run_id)
        if run["status"] in ("completed", "incomplete", "cancelled"):
            raise EngineError("Run already %s" % run["status"])
        with self.cond:
            self.db.set_run(run_id, status="cancelled", finished=time.time(), note=None)
            self._pause_actives(run_id, "cancel")
            self.db.event(run_id, "Cancelled")
        return True

    def retry_failed(self, run_id):
        self._need_run(run_id)
        with self.cond:
            n = self.db.x("UPDATE files SET status='queued', retries=0, next_try=0, error=NULL "
                          "WHERE run_id=? AND status='failed'", (run_id,)).rowcount
            m = self.db.x("UPDATE sources SET status='pending', error=NULL "
                          "WHERE run_id=? AND status='error'", (run_id,)).rowcount
            self.db.x("UPDATE files SET next_try=0 WHERE run_id=? AND status='queued'", (run_id,))
            run = self.db.run(run_id)
            if run["status"] in ("completed", "incomplete") and (n or m):
                self.db.set_run(run_id, status="running", finished=None)
            self.db.event(run_id, "Retrying %d file(s), %d URL(s)" % (n, m))
            self.cond.notify_all()
        return n + m

    def remove_source(self, source_id):
        src = self.db.source(source_id)
        if not src:
            raise EngineError("No such URL")
        with self.cond:
            self.db.set_source(source_id, status="removed")
            for f in self.db.q("SELECT * FROM files WHERE source_id=? AND status NOT IN "
                               "('done','skipped','removed')", (source_id,)):
                self._remove_file_locked(f)
            self.db.event(src["run_id"], "Removed URL %s" % src["url"])
            self.cond.notify_all()
        self._check_run_done(src["run_id"])
        return True

    def remove_file(self, file_id):
        f = self.db.file(file_id)
        if not f:
            raise EngineError("No such file")
        if f["status"] in ("done", "skipped"):
            raise EngineError("File is already downloaded; delete it from disk if unwanted")
        with self.cond:
            self._remove_file_locked(f)
            self.db.event(f["run_id"], "Removed file %s" % f["rel_path"])
            self.cond.notify_all()
        self._check_run_done(f["run_id"])
        return True

    def _remove_file_locked(self, f):
        a = self.active.get(f["id"])
        if a:
            a.stop("remove")  # the worker marks it removed and drops the .part
        else:
            self.db.set_file(f["id"], status="removed")
            self._drop_part(f)

    def toggle_file(self, file_id):
        f = self.db.file(file_id)
        if not f:
            raise EngineError("No such file")
        with self.cond:
            if f["id"] in self.active:
                self.active[f["id"]].stop("pause_file")
                state = "paused"
            elif f["status"] in ("queued", "failed"):
                self.db.set_file(file_id, status="paused")
                state = "paused"
            elif f["status"] == "paused":
                self.db.set_file(file_id, status="queued", next_try=0, retries=0)
                state = "queued"
                run = self.db.run(f["run_id"])
                if run["status"] in ("completed", "incomplete"):
                    self.db.set_run(f["run_id"], status="running", finished=None)
            else:
                raise EngineError("File is %s" % f["status"])
            self.cond.notify_all()
        self._check_run_done(f["run_id"])
        return state

    def set_run_concurrency(self, run_id, value):
        self._need_run(run_id)
        value = int(value) if value else None
        with self.cond:
            self.db.set_run(run_id, concurrency=value)
            self.cond.notify_all()
        return value

    def rename_run(self, run_id, name):
        self._need_run(run_id)
        self.db.set_run(run_id, name=name.strip() or "run %d" % run_id)
        return True

    def delete_run(self, run_id, delete_parts=True):
        run = self._need_run(run_id)
        if run["status"] in ("running", "paused"):
            raise EngineError("Cancel the run before deleting it")
        if delete_parts:
            for f in self.db.files(run_id):
                if f["status"] not in ("done", "skipped"):
                    try:
                        os.remove(f["dest"] + ".part")
                    except OSError:
                        pass
        self.db.delete_run(run_id)
        return True

    # ------------------------------------------------------------------ status
    def run_summary(self, run):
        rid = run["id"]
        counts = self.db.run_counts(rid)
        g = lambda st, k="n": (counts.get(st) or {}).get(k, 0) or 0
        live = [a for a in self.active.values() if a.run_id == rid]
        live_ids = {a.file_id for a in live}
        statuses = [s for s in counts if s != "removed"]
        files_total = sum(g(s) for s in statuses)
        bytes_total = sum(g(s, "sz") for s in statuses)
        unknown = sum(g(s, "unknown") for s in statuses)
        bytes_done = g("done", "sz") + g("skipped", "sz")
        for st in ("queued", "paused", "failed"):
            bytes_done += g(st, "done")
        act_db = self.db.q("SELECT id, bytes_done FROM files WHERE run_id=? AND status='active'",
                           (rid,))
        for r in act_db:
            if r["id"] not in live_ids:
                bytes_done += r["bytes_done"] or 0
        for a in live:
            bytes_done += a.bytes
        speed = sum(a.speed() for a in live)
        src = self.db.q("SELECT status, COUNT(*) n FROM sources WHERE run_id=? GROUP BY status",
                        (rid,))
        src = {r["status"]: r["n"] for r in src}
        remaining = max(0, bytes_total - bytes_done)
        low_space = False
        if run["status"] in ("running", "paused", "draft") and remaining:
            try:
                free = shutil.disk_usage(run["output_dir"]).free
                low_space = remaining > free - float(self.cfg["disk_margin_gb"]) * 1024 ** 3
            except OSError:
                pass
        return dict(run, files_total=files_total, files_done=g("done") + g("skipped"),
                    files_failed=g("failed"), files_active=len(live),
                    files_queued=g("queued"), files_paused=g("paused"),
                    bytes_total=bytes_total, bytes_done=bytes_done, sizes_unknown=unknown,
                    speed=speed, eta=(remaining / speed) if speed > 0 and not unknown else None,
                    sources_pending=src.get("pending", 0) + src.get("listing", 0),
                    sources_error=src.get("error", 0), sources_total=sum(
                        n for s, n in src.items() if s != "removed"),
                    low_space=low_space)

    def status(self, which="all"):
        with self.cond:
            if which == "active":
                # unfinished runs, plus ones that finished in the last 24h so you can see
                # the result when you log back in
                cutoff = time.time() - 86400
                runs = [r for r in self.db.runs()
                        if r["status"] in ("running", "paused", "draft")
                        or (r["finished"] or 0) >= cutoff]
            elif which == "history":
                runs = self.db.runs(["completed", "incomplete", "cancelled"])
            else:
                runs = self.db.runs()
            out = [self.run_summary(r) for r in runs]
            cooldowns = {h: round(self._cooldown_left(h)) for h in self.host_cooldown
                         if self._cooldown_left(h) > 0}
            return {"runs": out, "speed": sum(a.speed() for a in self.active.values()),
                    "active": len(self.active), "workers": self.cfg["max_concurrent"],
                    "cooldowns": cooldowns, "pid": os.getpid(),
                    "uptime": time.time() - self.started, "version": config_mod.VERSION}

    def run_detail(self, run_id):
        with self.cond:
            run = self._need_run(run_id)
            summary = self.run_summary(run)
            files = self.db.files(run_id)
            for f in files:
                a = self.active.get(f["id"])
                if a:
                    f["bytes_done"] = a.bytes
                    f["speed"] = a.speed()
                    if a.size is not None:
                        f["size"] = a.size
                else:
                    f["speed"] = 0
                    if f["status"] in ("done", "skipped") and f["size"]:
                        f["bytes_done"] = f["size"]
            return {"run": summary, "sources": self.db.sources(run_id), "files": files}


def clean_urls(urls):
    out, seen = [], set()
    for u in urls:
        u = (u or "").strip()
        if not u or u.startswith("#"):
            continue
        if not valid_url(u):
            continue
        n = normalize_url(u)
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def human(n):
    if n is None:
        return "?"
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024
