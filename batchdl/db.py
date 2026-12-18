"""SQLite state: runs, sources (URLs as entered), files and an event log.

All access goes through one connection guarded by a lock. synchronous=FULL so a
recorded checkpoint is never ahead of what is on disk after a power cut.
"""
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    status TEXT NOT NULL,            -- draft running paused completed incomplete cancelled
    created REAL NOT NULL,
    finished REAL,
    concurrency INTEGER,             -- NULL = no per-run cap
    note TEXT                        -- why a run was paused (e.g. disk full)
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,
    url TEXT NOT NULL,
    kind TEXT NOT NULL,              -- file folder
    status TEXT NOT NULL,            -- pending listing listed error removed
    error TEXT
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,
    url TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    dest TEXT NOT NULL,
    size INTEGER,
    etag TEXT,
    last_modified TEXT,
    bytes_done INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,            -- queued active paused done skipped failed removed
    retries INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    next_try REAL NOT NULL DEFAULT 0,
    probed INTEGER NOT NULL DEFAULT 0,
    updated REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS files_run_url ON files(run_id, url);
CREATE INDEX IF NOT EXISTS files_run_status ON files(run_id, status);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    run_id INTEGER,
    ts REAL NOT NULL,
    level TEXT NOT NULL,
    msg TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
"""

ACTIVE_RUN = ("running", "paused", "draft")
FINISHED_RUN = ("completed", "incomplete", "cancelled")


class DB:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- helpers -------------------------------------------------------
    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return dict(r) if r else None

    def x(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def close(self):
        with self.lock:
            self.conn.close()

    # -- events ---------------------------------------------------------
    def event(self, run_id, msg, level="info"):
        self.x("INSERT INTO events(run_id, ts, level, msg) VALUES (?,?,?,?)",
               (run_id, time.time(), level, msg))

    def events(self, run_id=None, limit=500):
        if run_id is None:
            rows = self.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self.q("SELECT * FROM events WHERE run_id=? ORDER BY id DESC LIMIT ?",
                          (run_id, limit))
        rows.reverse()
        return rows

    # -- runs -----------------------------------------------------------
    def create_run(self, name, output_dir, status):
        cur = self.x("INSERT INTO runs(name, output_dir, status, created) VALUES (?,?,?,?)",
                     (name, output_dir, status, time.time()))
        return cur.lastrowid

    def run(self, run_id):
        return self.one("SELECT * FROM runs WHERE id=?", (run_id,))

    def runs(self, statuses=None):
        if statuses:
            marks = ",".join("?" * len(statuses))
            return self.q("SELECT * FROM runs WHERE status IN (%s) ORDER BY id" % marks,
                          tuple(statuses))
        return self.q("SELECT * FROM runs ORDER BY id")

    def set_run(self, run_id, **fields):
        if not fields:
            return
        cols = ", ".join("%s=?" % k for k in fields)
        self.x("UPDATE runs SET %s WHERE id=?" % cols, tuple(fields.values()) + (run_id,))

    def delete_run(self, run_id):
        with self.lock:
            self.conn.execute("DELETE FROM files WHERE run_id=?", (run_id,))
            self.conn.execute("DELETE FROM sources WHERE run_id=?", (run_id,))
            self.conn.execute("DELETE FROM events WHERE run_id=?", (run_id,))
            self.conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
            self.conn.commit()

    # -- sources --------------------------------------------------------
    def add_source(self, run_id, url, kind):
        with self.lock:
            r = self.conn.execute("SELECT COALESCE(MAX(pos), -1) + 1 FROM sources WHERE run_id=?",
                                  (run_id,)).fetchone()
            cur = self.conn.execute(
                "INSERT INTO sources(run_id, pos, url, kind, status) VALUES (?,?,?,?,?)",
                (run_id, r[0], url, kind, "pending"))
            self.conn.commit()
            return cur.lastrowid

    def source(self, source_id):
        return self.one("SELECT * FROM sources WHERE id=?", (source_id,))

    def sources(self, run_id):
        return self.q("SELECT * FROM sources WHERE run_id=? ORDER BY pos", (run_id,))

    def set_source(self, source_id, **fields):
        cols = ", ".join("%s=?" % k for k in fields)
        self.x("UPDATE sources SET %s WHERE id=?" % cols, tuple(fields.values()) + (source_id,))

    def next_pending_source(self):
        return self.one(
            "SELECT s.* FROM sources s JOIN runs r ON r.id=s.run_id "
            "WHERE s.status='pending' AND r.status='running' ORDER BY r.id, s.pos LIMIT 1")

    # -- files ----------------------------------------------------------
    def add_file(self, run_id, source_id, pos, url, rel_path, dest, size=None):
        """Insert a file; duplicates of a URL already in the run are ignored."""
        cur = self.x(
            "INSERT OR IGNORE INTO files(run_id, source_id, pos, url, rel_path, dest, size, "
            "status, updated) VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, source_id, pos, url, rel_path, dest, size, "queued", time.time()))
        return cur.rowcount > 0

    def file(self, file_id):
        return self.one("SELECT * FROM files WHERE id=?", (file_id,))

    def files(self, run_id):
        return self.q(
            "SELECT f.* FROM files f JOIN sources s ON s.id=f.source_id WHERE f.run_id=? "
            "ORDER BY s.pos, f.pos", (run_id,))

    def set_file(self, file_id, **fields):
        fields.setdefault("updated", time.time())
        cols = ", ".join("%s=?" % k for k in fields)
        self.x("UPDATE files SET %s WHERE id=?" % cols, tuple(fields.values()) + (file_id,))

    def queued_files(self, run_id, now, limit=50):
        return self.q(
            "SELECT f.* FROM files f JOIN sources s ON s.id=f.source_id "
            "WHERE f.run_id=? AND f.status='queued' AND f.next_try<=? "
            "ORDER BY s.pos, f.pos LIMIT ?", (run_id, now, limit))

    def next_unprobed(self):
        return self.one(
            "SELECT f.* FROM files f JOIN runs r ON r.id=f.run_id JOIN sources s ON s.id=f.source_id "
            "WHERE f.probed=0 AND f.size IS NULL AND f.status='queued' AND r.status='running' "
            "ORDER BY r.id, s.pos, f.pos LIMIT 1")

    def run_counts(self, run_id):
        rows = self.q("SELECT status, COUNT(*) n, COALESCE(SUM(size),0) sz, "
                      "SUM(CASE WHEN size IS NULL THEN 1 ELSE 0 END) unknown, "
                      "COALESCE(SUM(bytes_done),0) done FROM files WHERE run_id=? GROUP BY status",
                      (run_id,))
        return {r["status"]: r for r in rows}

    def recover(self):
        """After a crash or reboot: nothing is really active any more."""
        with self.lock:
            self.conn.execute("UPDATE files SET status='queued' WHERE status='active'")
            self.conn.execute("UPDATE sources SET status='pending' WHERE status='listing'")
            self.conn.commit()
