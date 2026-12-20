"""End-to-end tests against a local mirror with Range support and fault injection.
Run from the batchdl folder:  python -m unittest discover -s tests -v
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="batchdl-test-")
os.environ["BATCHDL_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["BATCHDL_CONFIG_DIR"] = os.path.join(TMP, "config")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from batchdl import config, downloader, listing, net  # noqa: E402
from batchdl.db import DB  # noqa: E402
from batchdl.engine import Engine  # noqa: E402

MIRROR = os.path.join(TMP, "mirror")


class Faults:
    lock = threading.Lock()
    once_429 = set()        # paths answering 429 once
    drop_after = {}         # path -> bytes, connection dropped once after that many
    delay = 0.0             # seconds to sleep per 64 KiB chunk
    requests = []


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=MIRROR, **kw)

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        with Faults.lock:
            Faults.requests.append((path, self.headers.get("Range")))
            if path in Faults.once_429:
                Faults.once_429.discard(path)
                self.send_response(429)
                self.send_header("Retry-After", "1")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        fs = self.translate_path(self.path)
        if os.path.isdir(fs):
            return super().do_GET()
        if not os.path.isfile(fs):
            self.send_error(404)
            return
        size = os.path.getsize(fs)
        etag = '"%x-%x"' % (int(os.path.getmtime(fs)), size)
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if_range = self.headers.get("If-Range")
        partial = False
        if rng and (not if_range or if_range == etag):
            a, _, b = rng.replace("bytes=", "").partition("-")
            start = int(a)
            end = int(b) if b else size - 1
            if start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            end = min(end, size - 1)
            partial = True
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("ETag", etag)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with Faults.lock:
            drop = Faults.drop_after.pop(path, None)
        sent = 0
        with open(fs, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                if drop is not None and sent + len(chunk) > drop:
                    self.wfile.write(chunk[:max(0, drop - sent)])
                    self.wfile.flush()
                    self.close_connection = True
                    try:
                        self.connection.shutdown(2)
                    except OSError:
                        pass
                    return
                self.wfile.write(chunk)
                sent += len(chunk)
                left -= len(chunk)
                if Faults.delay:
                    time.sleep(Faults.delay)


def make_file(rel, size, seed):
    p = os.path.join(MIRROR, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    block = hashlib.sha256(str(seed).encode()).digest() * 2048  # 64 KiB pattern
    with open(p, "wb") as f:
        left = size
        i = 0
        while left > 0:
            b = (block[i % 7:] + block[:i % 7])[:min(len(block), left)]
            f.write(b)
            left -= len(b)
            i += 1
    return p


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


TREE = {
    "Media/TV_Shows/Show Name/Season 1/S01E01 Pilot.mkv": 3_000_000,
    "Media/TV_Shows/Show Name/Season 1/S01E02.mkv": 2_500_000,
    "Media/TV_Shows/Show Name/Season 2/S02E01.mkv": 1_000_000,
    "Media/TV_Shows/Show Name/Season 10/S10E01.mkv": 1_000_000,
    "Media/TV_Shows/Show Name/info.nfo": 1234,
    "Media/Movies/Big Movie (2020).mkv": 25_000_000,
    "Media/Movies/Small.mkv": 400_000,
}


def setUpModule():
    global SERVER, BASE
    for i, (rel, size) in enumerate(TREE.items()):
        make_file(rel, size, i)
    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            pass  # aborted connections are expected (fault injection, cancelled downloads)

    SERVER = QuietServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    BASE = "http://127.0.0.1:%d/" % SERVER.server_address[1]
    cfg = config.defaults()
    cfg.update(requests_per_sec=200, retry_base_delay=0.3, retry_max_delay=2, max_concurrent=3,
               max_per_host=3, disk_margin_gb=0, checkpoint_mb=1, connect_timeout=5)
    config.ensure_dirs()
    config.save(cfg)


def tearDownModule():
    SERVER.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)


def wait_for(pred, timeout=60, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


class TestListing(unittest.TestCase):
    def test_walk_order_and_names(self):
        cfg = config.load()
        got = []
        listing.walk(BASE + "Media/TV_Shows/Show%20Name/", lambda u: net.fetch_text(u, cfg),
                     lambda u, parts: got.append("/".join(parts)))
        self.assertEqual(got, [
            "Show Name/info.nfo",
            "Show Name/Season 1/S01E01 Pilot.mkv",
            "Show Name/Season 1/S01E02.mkv",
            "Show Name/Season 2/S02E01.mkv",
            "Show Name/Season 10/S10E01.mkv",
        ])

    def test_parse_index_filters_parent_and_sort_links(self):
        html = ('<a href="../">Parent</a><a href="?C=N;O=D">Name</a><a href="/">root</a>'
                '<a href="https://other.example/x">x</a><a href="Season%201/">Season 1/</a>'
                '<a href="ep%202.mkv">ep 2.mkv</a><a href="ep%2010.mkv">ep 10.mkv</a>')
        dirs, files = listing.parse_index(html, "http://h/Media/Show/")
        self.assertEqual([d[0] for d in dirs], ["Season 1"])
        self.assertEqual([f[0] for f in files], ["ep 2.mkv", "ep 10.mkv"])

    def test_safe_name(self):
        self.assertEqual(listing.safe_name("../a/b"), ".._a_b")
        self.assertEqual(listing.safe_name(".."), "_")


class TestDownloader(unittest.TestCase):
    def _job(self, row, cancel=None, ckpts=None):
        cfg = config.load()
        ckpts = ckpts if ckpts is not None else []

        def on_meta(**kw):
            row.update({k: v for k, v in kw.items() if v is not None})

        def on_ckpt(n):
            row["bytes_done"] = n
            ckpts.append(n)
        return downloader.Job(row, cfg, cancel or threading.Event(), on_checkpoint=on_ckpt,
                              on_meta=on_meta)

    def test_resume_after_dropped_connection(self):
        rel = "Media/Movies/Big Movie (2020).mkv"
        dest = os.path.join(TMP, "out1", "big.mkv")
        url = net.normalize_url(BASE + rel)
        row = {"url": url, "dest": dest, "bytes_done": 0, "size": None, "etag": None,
               "last_modified": None}
        Faults.drop_after["/" + rel] = 7_000_000
        with self.assertRaises(net.RetryableError):
            downloader.download(self._job(row))
        self.assertFalse(os.path.exists(dest))
        part = os.path.getsize(dest + ".part")
        self.assertEqual(part, row["bytes_done"])
        self.assertTrue(0 < part <= 7_000_000)
        Faults.requests.clear()
        status, path, size = downloader.download(self._job(row))
        self.assertEqual(status, "done")
        self.assertEqual(Faults.requests[-1][1], "bytes=%d-" % part)  # really resumed
        self.assertEqual(sha(dest), sha(os.path.join(MIRROR, rel)))
        self.assertFalse(os.path.exists(dest + ".part"))

    def test_torn_tail_is_truncated_to_checkpoint(self):
        rel = "Media/TV_Shows/Show Name/Season 1/S01E01 Pilot.mkv"
        src = os.path.join(MIRROR, rel)
        dest = os.path.join(TMP, "out2", "ep.mkv")
        os.makedirs(os.path.dirname(dest))
        with open(src, "rb") as f:
            good = f.read(1_000_000)
        with open(dest + ".part", "wb") as f:  # checkpointed 1 MB, then 300 KB of garbage
            f.write(good + b"\xff" * 300_000)
        row = {"url": net.normalize_url(BASE + rel), "dest": dest, "bytes_done": 1_000_000,
               "size": None, "etag": None, "last_modified": None}
        downloader.download(self._job(row))
        self.assertEqual(sha(dest), sha(src))

    def test_server_ignoring_range_restarts_cleanly(self):
        rel = "Media/Movies/Small.mkv"
        dest = os.path.join(TMP, "out3", "small.mkv")
        os.makedirs(os.path.dirname(dest))
        with open(dest + ".part", "wb") as f:
            f.write(b"x" * 1000)
        # stale validator -> server sends 200 full body
        row = {"url": net.normalize_url(BASE + rel), "dest": dest, "bytes_done": 1000,
               "size": None, "etag": '"stale"', "last_modified": None}
        downloader.download(self._job(row))
        self.assertEqual(sha(dest), sha(os.path.join(MIRROR, rel)))

    def test_skip_existing(self):
        rel = "Media/Movies/Small.mkv"
        dest = os.path.join(TMP, "out4", "small.mkv")
        os.makedirs(os.path.dirname(dest))
        shutil.copy(os.path.join(MIRROR, rel), dest)
        row = {"url": net.normalize_url(BASE + rel), "dest": dest, "bytes_done": 0,
               "size": None, "etag": None, "last_modified": None}
        with self.assertRaises(downloader.SkipExisting):
            downloader.download(self._job(row))


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.dbpath = os.path.join(TMP, "e-%s.db" % self._testMethodName)
        self.db = DB(self.dbpath)
        self.eng = Engine(self.db)
        self.eng.start()
        self.out = os.path.join(TMP, "eng-" + self._testMethodName)

    def tearDown(self):
        Faults.delay = 0
        self.eng.stop()
        self.db.close()

    def run_status(self, rid):
        return self.db.run(rid)["status"]

    def test_folder_and_file_with_429(self):
        Faults.once_429.add("/Media/Movies/Small.mkv")
        rid = self.eng.create_run("t", self.out, [BASE + "Media/TV_Shows/Show%20Name/",
                                                  BASE + "Media/Movies/Small.mkv"])
        self.assertTrue(wait_for(lambda: self.run_status(rid) in ("completed", "incomplete"), 60),
                        self.eng.run_detail(rid))
        self.assertEqual(self.run_status(rid), "completed")
        for rel in TREE:
            if rel.startswith("Media/TV_Shows/"):
                local = os.path.join(self.out, rel[len("Media/TV_Shows/"):])
                self.assertEqual(sha(local), sha(os.path.join(MIRROR, rel)), rel)
        self.assertEqual(sha(os.path.join(self.out, "Small.mkv")),
                         sha(os.path.join(MIRROR, "Media/Movies/Small.mkv")))
        msgs = [e["msg"] for e in self.db.events(rid)]
        self.assertTrue(any("429" in m for m in msgs), msgs)
        summary = self.eng.status()["runs"][0]
        self.assertEqual(summary["files_done"], 6)
        self.assertEqual(summary["bytes_done"], summary["bytes_total"])

    def test_add_and_remove_while_running(self):
        Faults.delay = 0.02  # ~3 MB/s per connection
        rid = self.eng.create_run("t", self.out, [BASE + "Media/Movies/Big%20Movie%20(2020).mkv",
                                                  BASE + "Media/TV_Shows/Show%20Name/Season%2010/"])
        self.assertTrue(wait_for(lambda: self.eng.status()["active"] > 0, 20))
        self.eng.add_urls(rid, [BASE + "Media/Movies/Small.mkv"])
        big = [s for s in self.db.sources(rid) if "Big" in s["url"]][0]
        self.eng.remove_source(big["id"])
        Faults.delay = 0
        self.assertTrue(wait_for(lambda: self.run_status(rid) in ("completed", "incomplete"), 60))
        self.assertEqual(self.run_status(rid), "completed")
        self.assertTrue(os.path.exists(os.path.join(self.out, "Small.mkv")))
        self.assertTrue(os.path.exists(os.path.join(self.out, "Season 10", "S10E01.mkv")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "Big Movie (2020).mkv")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "Big Movie (2020).mkv.part")))
        files = {f["rel_path"]: f["status"] for f in self.db.files(rid)}
        self.assertEqual(files["Big Movie (2020).mkv"], "removed")

    def test_pause_resume_and_404(self):
        Faults.delay = 0.02
        rid = self.eng.create_run("t", self.out, [BASE + "Media/Movies/Big%20Movie%20(2020).mkv",
                                                  BASE + "Media/Movies/missing.mkv"])
        self.assertTrue(wait_for(lambda: self.eng.status()["active"] > 0, 20))
        time.sleep(1)
        self.eng.pause_run(rid)
        self.assertTrue(wait_for(lambda: self.eng.status()["active"] == 0, 10))
        f = [x for x in self.db.files(rid) if "Big" in x["rel_path"]][0]
        self.assertEqual(f["status"], "queued")
        self.assertGreater(f["bytes_done"], 0)
        Faults.delay = 0
        self.eng.resume_run(rid)
        self.assertTrue(wait_for(lambda: self.run_status(rid) in ("completed", "incomplete"), 60))
        self.assertEqual(self.run_status(rid), "incomplete")  # the 404
        self.assertEqual(sha(os.path.join(self.out, "Big Movie (2020).mkv")),
                         sha(os.path.join(MIRROR, "Media/Movies/Big Movie (2020).mkv")))


class TestDaemonCrash(unittest.TestCase):
    """Kill the daemon process hard mid-download, restart it, check the file is intact."""

    def cli(self, *args, timeout=30):
        return subprocess.run([sys.executable, os.path.join(ROOT, "batchdl.py")] + list(args),
                              capture_output=True, text=True, timeout=timeout)

    def test_kill_and_resume(self):
        from batchdl import ipc
        Faults.delay = 0.03
        out = os.path.join(TMP, "crash-out")
        urlfile = os.path.join(TMP, "urls.txt")
        with open(urlfile, "w") as f:
            f.write("# comment\n%sMedia/Movies/Big%%20Movie%%20(2020).mkv\nnot a url\n" % BASE)
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "batchdl.py"), "daemon",
                                 "--quiet"])
        try:
            self.assertTrue(wait_for(lambda: ipc.ping() is not None, 15))
            r = self.cli("add", urlfile, "-o", out, "-n", "crash")
            self.assertEqual(r.returncode, 0, r.stderr)
            part = os.path.join(out, "Big Movie (2020).mkv.part")
            self.assertTrue(wait_for(lambda: os.path.exists(part) and os.path.getsize(part) > 4e6,
                                     30))
        finally:
            proc.kill()  # no chance to checkpoint: simulates power loss / crash
            proc.wait()
        Faults.delay = 0
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "batchdl.py"), "daemon",
                                 "--quiet"])
        try:
            self.assertTrue(wait_for(lambda: ipc.ping() is not None, 15))
            self.assertTrue(wait_for(lambda: "completed" in self.cli("status", "-a").stdout, 60),
                            self.cli("status", "-a").stdout)
            self.assertEqual(sha(os.path.join(out, "Big Movie (2020).mkv")),
                             sha(os.path.join(MIRROR, "Media/Movies/Big Movie (2020).mkv")))
            self.assertTrue(any(rng and rng.startswith("bytes=") and rng != "bytes=0-0"
                                for _, rng in Faults.requests), "download was not resumed")
        finally:
            try:
                ipc.call("shutdown")
            except Exception:
                pass
            proc.wait(30)


class TestPortability(unittest.TestCase):
    """The Windows-specific pieces, tested on every platform."""

    def test_windows_safe_names(self):
        f = listing.safe_name
        self.assertEqual(f("Ep 1: Pilot?.mkv", windows=True), "Ep 1_ Pilot_.mkv")
        self.assertEqual(f('a<b>|c*"d".srt', windows=True), "a_b__c__d_.srt")
        self.assertEqual(f("CON", windows=True), "_CON")
        self.assertEqual(f("nul.txt", windows=True), "_nul.txt")
        self.assertEqual(f("COM10.txt", windows=True), "COM10.txt")
        self.assertEqual(f("Movie (2020). ", windows=True), "Movie (2020)")
        self.assertEqual(f("...", windows=True), "_")
        # Linux keeps names as they are apart from slashes and control characters
        self.assertEqual(f("Ep 1: Pilot?.mkv", windows=False), "Ep 1: Pilot?.mkv")
        self.assertEqual(f("CON", windows=False), "CON")

    def test_editor_command_split(self):
        from batchdl.editor import split_command
        self.assertEqual(split_command('"C:\\Program Files\\Ed\\ed.exe" -n', windows=True),
                         ["C:\\Program Files\\Ed\\ed.exe", "-n"])
        self.assertEqual(split_command("notepad", windows=True), ["notepad"])
        self.assertEqual(split_command("vim -u NONE", windows=False), ["vim", "-u", "NONE"])
        self.assertEqual(split_command(sys.executable), [sys.executable])  # an existing path stays whole

    def test_console_backend_keys_and_colours(self):
        from batchdl import wincurses as wc
        self.assertEqual(wc.key_from_event(0x26, "\x00"), wc.KEY_UP)
        self.assertEqual(wc.key_from_event(0x0D, "\r"), "\n")
        self.assertEqual(wc.key_from_event(0x08, "\x08"), wc.KEY_BACKSPACE)
        self.assertEqual(wc.key_from_event(0x48, "h"), "h")
        self.assertEqual(wc.key_from_event(0x55, "\x15"), "\x15")  # Ctrl-U
        self.assertIsNone(wc.key_from_event(0x10, "\x00"))  # Shift on its own
        wc.init_pair(1, wc.COLOR_BLACK, wc.COLOR_CYAN)
        wc.init_pair(2, wc.COLOR_CYAN, -1)
        self.assertEqual(wc.sgr(wc.color_pair(1)), "\x1b[0;30;46m")
        self.assertEqual(wc.sgr(wc.color_pair(2) | wc.A_BOLD), "\x1b[0;1;36m")
        self.assertEqual(wc.sgr(wc.A_REVERSE), "\x1b[0;7m")

    def test_console_backend_buffer(self):
        import io
        from batchdl import wincurses as wc

        class Out(io.StringIO):
            def fileno(self):
                raise OSError

        out = Out()
        scr = wc._Screen(out)  # 80x24 when there is no console
        self.assertEqual(scr.getmaxyx(), (24, 80))
        scr.addstr(0, 78, "abcdef")  # clipped at the edge, no error
        scr.addstr(23, 79, "z")  # bottom-right cell is fine
        with self.assertRaises(wc.error):
            scr.addstr(24, 0, "x")
        scr.refresh()
        first = out.getvalue()
        self.assertIn("ab", first)
        self.assertNotIn("abc", first)
        out.seek(0)
        out.truncate()
        scr.addstr(5, 0, "changed")
        scr.refresh()
        second = out.getvalue()
        self.assertIn("\x1b[6;1H", second)  # only the changed row is redrawn
        self.assertNotIn("\x1b[1;1H", second)

    def test_tcp_ipc_requires_token(self):
        import socket
        from batchdl import ipc
        srv = ipc._TCPServer(("127.0.0.1", 0), ipc._make_handler(lambda req: req["cmd"], "s3cret"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def ask(req):
                c = socket.create_connection(srv.server_address, timeout=5)
                c.sendall((json.dumps(req) + "\n").encode())
                data = c.makefile("rb").readline()
                c.close()
                return data
            self.assertEqual(ask({"cmd": "ping"}), b"")
            self.assertEqual(ask({"cmd": "ping", "token": "wrong"}), b"")
            self.assertEqual(json.loads(ask({"cmd": "ping", "token": "s3cret"})),
                             {"ok": True, "result": "ping"})
        finally:
            srv.shutdown()
            srv.server_close()


class TestTuiSettingsSave(unittest.TestCase):
    def test_keeps_changes_made_elsewhere(self):
        import copy
        from batchdl import tui
        saved = config.load()
        try:
            app = tui.App.__new__(tui.App)  # no screen needed for saving
            app.cfg = config.load()
            app._cfg_base = copy.deepcopy(app.cfg)
            app.call = lambda *a, **kw: None
            other = config.load()  # meanwhile, the web interface saves a preset and a setting
            other["download_presets"] = [{"name": "Web", "values": {"max_per_host": 1}}]
            other["user_agent"] = "from-web"
            config.save(other)
            app.cfg["max_retries"] = 3  # the terminal UI changes one setting
            app.save_cfg()
            cfg = config.load()
            self.assertEqual((cfg["max_retries"], cfg["user_agent"], cfg["download_presets"][0]["name"]),
                             (3, "from-web", "Web"))
        finally:
            config.save(saved)


class TestWeb(unittest.TestCase):
    """The web interface's HTTP API, against a real engine and the local mirror."""

    def setUp(self):
        import base64
        from batchdl import daemon, web
        self.saved_cfg = config.load()
        self.db = DB(os.path.join(TMP, "w-%s.db" % self._testMethodName))
        self.eng = Engine(self.db)
        self.eng.start()
        self.stop = threading.Event()
        self.srv = web.serve("127.0.0.1:0", daemon.make_dispatch(self.eng, self.db, self.stop),
                             password="s3cret")
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.auth = "Basic " + base64.b64encode(b"any:s3cret").decode()
        self.out = os.path.join(TMP, "web-" + self._testMethodName)
        os.makedirs(self.out, exist_ok=True)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.eng.stop()
        self.db.close()
        config.save(self.saved_cfg)

    def req(self, path, body=None, auth=True, headers=None):
        import urllib.error
        import urllib.request
        h = {"X-Batchdl": "1"}
        if auth:
            h["Authorization"] = self.auth
        h.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(self.url + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                raw, code, ctype = resp.read(), resp.status, resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raw, code, ctype = e.read(), e.code, e.headers.get("Content-Type", "")
        return code, (json.loads(raw) if "json" in ctype else raw)

    def test_password_and_cross_site_protection(self):
        self.assertEqual(self.req("/api/health", auth=False)[0], 200)
        self.assertEqual(self.req("/", auth=False)[0], 401)
        self.assertEqual(self.req("/api/status", auth=False)[0], 401)
        code, page = self.req("/")
        self.assertEqual(code, 200)
        self.assertIn(b"app.js", page)
        self.assertEqual(self.req("/../web.py")[0], 404)
        # writes need the custom header, and a matching Origin when one is sent
        self.assertEqual(self.req("/api/cmd", {"cmd": "pause_run", "run_id": 1},
                                  headers={"X-Batchdl": ""})[0], 403)
        self.assertEqual(self.req("/api/cmd", {"cmd": "pause_run", "run_id": 1},
                                  headers={"Origin": "http://evil.example"})[0], 403)
        code, r = self.req("/api/cmd", {"cmd": "shutdown"})
        self.assertEqual(code, 400)  # not one of the commands the page may send
        self.assertFalse(self.stop.is_set())

    def test_create_run_and_follow_it(self):
        text = "# films\n%sMedia/Movies/Small.mkv\nnot a url\n%sMedia/TV_Shows/Show%%20Name/Season%%202/\n" % (
            BASE, BASE)
        code, r = self.req("/api/check_urls", {"text": text})
        self.assertEqual((code, len(r["result"]["urls"]), r["result"]["bad"]), (200, 2, ["not a url"]))
        self.assertEqual(self.req("/api/runs", {"text": "nothing", "output_dir": self.out})[0], 400)
        self.assertEqual(self.req("/api/runs", {"text": text, "output_dir": "relative/dir"})[0], 400)
        code, r = self.req("/api/runs", {"text": text, "output_dir": self.out, "name": "web run"})
        self.assertEqual(code, 200, r)
        rid = r["result"]["run_id"]
        self.assertTrue(wait_for(lambda: self.req("/api/run/%d" % rid)[1]["result"]["run"]["status"]
                                 == "completed", 60))
        detail = self.req("/api/run/%d" % rid)[1]["result"]
        self.assertEqual(detail["run"]["name"], "web run")
        self.assertEqual(sha(os.path.join(self.out, "Small.mkv")),
                         sha(os.path.join(MIRROR, "Media/Movies/Small.mkv")))
        self.assertEqual(sha(os.path.join(self.out, "Season 2", "S02E01.mkv")),
                         sha(os.path.join(MIRROR, "Media/TV_Shows/Show Name/Season 2/S02E01.mkv")))
        st = self.req("/api/status?which=history")[1]["result"]
        self.assertEqual([x["id"] for x in st["runs"]], [rid])
        self.assertTrue(self.req("/api/events?run_id=%d" % rid)[1]["result"])
        code, r = self.req("/api/cmd", {"cmd": "rename_run", "run_id": rid, "name": "renamed"})
        self.assertEqual(code, 200)
        code, r = self.req("/api/cmd", {"cmd": "delete_run", "run_id": rid})
        self.assertEqual(code, 200)
        code, r = self.req("/api/run/%d" % rid)
        self.assertEqual(code, 400)
        self.assertIn("No run", r["error"])

    def test_settings(self):
        cfg = self.req("/api/config")[1]["result"]
        keys = [f["key"] for f in cfg["download"] + cfg["settings"]]
        self.assertIn("max_concurrent", keys)
        self.assertNotIn("editor", keys)  # terminal-only settings stay out
        code, r = self.req("/api/config", {"values": {"max_concurrent": 0, "nope": 1}})
        self.assertEqual(code, 400)
        self.assertEqual(set(r["errors"]), {"max_concurrent", "nope"})
        code, r = self.req("/api/config", {"values": {
            "max_concurrent": "4", "headers": "Cookie: a=b\n\nX-Test: 1",
            "auth_pass": {"value": "hunter2"}, "output_dir": self.out}})
        self.assertEqual(code, 200, r)
        saved = config.load()
        self.assertEqual((saved["max_concurrent"], saved["headers"], saved["auth_pass"]),
                         (4, ["Cookie: a=b", "X-Test: 1"], "hunter2"))
        self.assertEqual(self.eng.cfg["max_concurrent"], 4)  # daemon reloaded
        secret = [f for f in self.req("/api/config")[1]["result"]["settings"]
                  if f["key"] == "auth_pass"][0]
        self.assertEqual((secret["value"], secret["set"]), ("", True))  # never sent back
        self.req("/api/config", {"values": {"auth_pass": {"clear": True}}})
        self.assertEqual(config.load()["auth_pass"], "")

    def test_appearance(self):
        c = self.req("/api/config")[1]["result"]["appearance"]
        self.assertEqual((c["theme"], c["accent"]), ("auto", "cyan"))
        code, r = self.req("/api/config", {"values": {"web_theme": "dark", "web_accent": "green"}})
        self.assertEqual(code, 200, r)
        self.assertEqual((config.load()["web_theme"], config.load()["web_accent"]), ("dark", "green"))
        code, r = self.req("/api/config", {"values": {"web_accent": "plaid"}})
        self.assertEqual((code, list(r["errors"])), (400, ["web_accent"]))
        self.assertEqual(self.req("/theme.js")[0], 200)

    def test_folder_presets(self):
        movies = os.path.join(self.out, "Movies")
        os.makedirs(movies, exist_ok=True)
        P = lambda **kw: self.req("/api/presets", dict(kind="folders", **kw))
        code, r = P(action="save", name="  Movies ", path=movies)
        self.assertEqual(code, 200, r)
        self.assertEqual(r["result"]["presets"]["folders"], [{"name": "Movies", "path": movies}])
        self.assertEqual(P(action="save", name="", path=movies)[0], 400)
        self.assertEqual(P(action="save", name="x", path="relative")[0], 400)
        P(action="save", name="TV", path=self.out)
        self.assertEqual(P(action="rename", name="tv", new_name="movies")[0], 400)  # name taken
        P(action="rename", name="tv", new_name="Shows")
        r = self.req("/api/browse?path=" + urllib.parse.quote(movies))[1]["result"]
        self.assertEqual([p["name"] for p in r["saved"]], ["Movies", "Shows"])
        P(action="apply", name="Movies")
        self.assertEqual(config.load()["output_dir"], movies)
        P(action="delete", name="Movies")
        self.assertEqual(P(action="delete", name="Movies")[0], 404)
        self.assertEqual([p["name"] for p in config.load()["output_presets"]], ["Shows"])
        self.assertTrue(os.path.isdir(movies))  # only the shortcut goes

    def test_settings_presets(self):
        P = lambda **kw: self.req("/api/presets", kw)
        code, r = P(kind="download", action="save", name="Gentle",
                    values={"max_per_host": "1", "requests_per_sec": "0.5"})
        self.assertEqual(code, 200, r)
        gentle = r["result"]["presets"]["download"][0]
        self.assertEqual((gentle["values"]["max_per_host"], gentle["values"]["max_concurrent"]),
                         (1, config.load()["max_concurrent"]))  # unsent keys keep current values
        self.assertIsNone(r["result"]["active"]["download"])
        code, r = P(kind="download", action="save", name="Bad", values={"max_concurrent": 0})
        self.assertEqual((code, list(r["errors"])), (400, ["max_concurrent"]))
        code, r = P(kind="connection", action="save", name="Mirror A",
                    values={"headers": "Cookie: a=b\nX-Y: 1", "auth_user": "me",
                            "auth_pass": {"value": "pw1"}})
        self.assertEqual(code, 200, r)
        view = r["result"]["presets"]["connection"][0]["values"]
        self.assertEqual((view["headers"], view["auth_pass"]), ("Cookie: a=b\nX-Y: 1", {"set": True}))
        self.assertNotIn("pw1", json.dumps(r))  # secrets never go back to the page
        self.assertEqual(config.load()["auth_pass"], "")  # saving a preset changes nothing
        code, r = P(kind="connection", action="apply", name="mirror a")
        self.assertEqual(code, 200, r)
        cfg = config.load()
        self.assertEqual((cfg["auth_user"], cfg["auth_pass"], cfg["headers"]),
                         ("me", "pw1", ["Cookie: a=b", "X-Y: 1"]))
        self.assertEqual(r["result"]["active"]["connection"], "Mirror A")
        self.assertEqual(self.eng.cfg["auth_pass"], "pw1")  # daemon reloaded
        P(kind="download", action="apply", name="Gentle")
        self.assertEqual((config.load()["max_per_host"], config.load()["requests_per_sec"]), (1, 0.5))
        self.assertEqual(P(kind="nope", action="save", name="x")[0], 400)
        self.assertEqual(P(kind="download", action="explode", name="x")[0], 400)

    def test_folder_browser(self):
        os.makedirs(os.path.join(self.out, "b dir"), exist_ok=True)
        r = self.req("/api/browse?path=" + urllib.parse.quote(self.out))[1]["result"]
        self.assertEqual((r["path"], r["dirs"], r["writable"]), (self.out, ["b dir"], True))
        code, r = self.req("/api/mkdir", {"path": self.out, "name": "new one"})
        self.assertEqual(code, 200)
        self.assertTrue(os.path.isdir(os.path.join(self.out, "new one")))
        self.assertEqual(self.req("/api/mkdir", {"path": self.out, "name": "../x"})[0], 400)
        self.assertEqual(self.req("/api/browse?path=relative")[0], 400)

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_permission_errors_name_the_user(self):
        # Access is faked, since root (as in some containers) can open any folder.
        from unittest import mock
        who = "batchdl runs as user %d:%d" % (os.geteuid(), os.getegid())
        denied = PermissionError(13, "Permission denied")
        url = "/api/browse?path=" + urllib.parse.quote(self.out)
        with mock.patch("batchdl.web.os.scandir", side_effect=denied):
            code, r = self.req(url)
            self.assertEqual((code, r["error"]), (400, "Cannot open %s: Permission denied (%s)"
                                                  % (self.out, who)))
            with mock.patch.dict(os.environ, {"BATCHDL_CONTAINER": "1"}):
                self.assertIn("PUID and PGID", self.req(url)[1]["error"])
        with mock.patch("batchdl.web.os.scandir", side_effect=OSError(5, "Input/output error")):
            self.assertNotIn("runs as user", self.req(url)[1]["error"])  # not about permissions
        with mock.patch("batchdl.engine.os.access", return_value=False):
            with self.assertRaisesRegex(Exception, who):
                self.eng.create_run("x", self.out, ["http://127.0.0.1:1/a.bin"], start=False)

    def test_container_folder_note(self):
        from batchdl import web
        media = os.path.join(self.out, "media share")
        os.makedirs(media, exist_ok=True)
        esc = media.replace(" ", "\\040")
        info = os.path.join(TMP, "mountinfo")
        with open(info, "w", encoding="utf-8") as f:
            f.write("20 1 0:30 / / rw - overlay overlay rw\n"
                    "21 20 0:31 / /proc rw - proc proc rw\n"
                    "22 20 0:40 /media %s rw,relatime - fuse.shfs shfs rw\n" % esc +
                    "23 20 8:1 /appdata %s rw - xfs /dev/sdb1 rw\n" % config.CONFIG_DIR.replace(" ", "\\040") +
                    "24 20 8:1 /hosts /etc/hosts rw - xfs /dev/sdb1 rw\n"
                    "25 20 8:1 /gone /no/such/dir rw - xfs /dev/sdb1 rw\n")
        old_info, web.MOUNTINFO = web.MOUNTINFO, info
        try:
            self.assertEqual(web.mapped_folders(), [media])
            r = self.req("/api/browse?path=" + urllib.parse.quote(self.out))[1]["result"]
            self.assertNotIn("container", r)
            os.environ["BATCHDL_CONTAINER"] = "1"
            r = self.req("/api/browse?path=" + urllib.parse.quote(self.out))[1]["result"]
            self.assertEqual((r["container"], r["mapped"]), (True, [media]))
        finally:
            web.MOUNTINFO = old_info
            os.environ.pop("BATCHDL_CONTAINER", None)

    def test_listen_spec(self):
        from batchdl.web import parse_listen
        self.assertEqual(parse_listen("8977"), ("0.0.0.0", 8977))
        self.assertEqual(parse_listen("127.0.0.1:80"), ("127.0.0.1", 80))
        self.assertEqual(parse_listen("[::]:8977"), ("::", 8977))
        with self.assertRaises(ValueError):
            parse_listen("70000")


class TestAppTemplates(unittest.TestCase):
    """The HexOS script and TrueNAS YAML, against the rules HexOS's catalog checks."""

    def test_hexos_script(self):
        with open(os.path.join(ROOT, "hexos", "batchdl.json"), encoding="utf-8") as f:
            text = f.read()
        s = json.loads(text)
        app, req = s["app_values"], s["requirements"]
        # released together with the image it names
        self.assertEqual(app["image"]["tag"], config.VERSION)
        self.assertEqual(s["metadata"]["version"], config.VERSION)
        self.assertIn(config.VERSION, s["script"]["changeLog"])
        self.assertRegex(s["script"]["version"], r"^\d+\.\d+\.\d+$")
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "hexos", s["metadata"]["icon"])))
        self.assertEqual(set(re.findall(r"\$LOCATION\((\w+)\)", text)), set(req["locations"]))
        self.assertEqual({int(p) for p in re.findall(r"\$PORT\((\d+)\)", text)}, set(req["ports"]))
        self.assertEqual(set(re.findall(r"\$QUESTION\((\w+)\)", text)),
                         {q["key"] for q in s["installation_questions"]})
        # every mounted folder is made first, and nothing is mounted twice
        made = {d["path"] for d in s["ensure_directories_exists"]}
        self.assertLessEqual({m["host_path_config"]["path"] for m in app["storage"]}, made)
        mounts = [m["mount_path"] for m in app["storage"]]
        self.assertEqual(len(mounts), len(set(mounts)))
        self.assertLessEqual({"/config", "/downloads"}, set(mounts))

    def test_truenas_yaml(self):
        with open(os.path.join(ROOT, "truenas", "batchdl.yaml"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        for key in ("services:", "x-portals:"):  # TrueNAS reads both at the top level
            self.assertIn(key, lines)
        for line in lines:
            self.assertNotIn("\t", line)
            if "/mnt/POOL" in line and not line.lstrip().startswith("#"):
                self.assertIn("CHANGE", line)


if __name__ == "__main__":
    unittest.main()
