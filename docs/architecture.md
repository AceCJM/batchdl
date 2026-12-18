# Architecture

batchdl has two halves that talk over a local connection (a Unix socket on Linux, TCP on 127.0.0.1 with a secret token on Windows):

```
 batchdl (UI / CLI)  ──JSON over ~/.local/share/batchdl/daemon.sock──▶  batchdl daemon
   curses screens                                                       ├─ engine (scheduler)
   editor round-trip                                                    ├─ worker threads ─▶ downloader
                                                                        ├─ lister thread  ─▶ listing / probing
                                                                        └─ SQLite state.db (WAL)
```

The **daemon** owns all state and does all network I/O. It runs as the systemd user service `batchdl` on Linux, as a windowless `pythonw` process started at sign-in on Windows, and as the main process of the Docker image. The **UI** is a thin client: it polls the daemon about once a second and sends commands. Closing it changes nothing.

The optional **web interface** is a second thin client that lives inside the daemon process:

```
 browser ──HTTP (Basic auth)──▶ web.py (ThreadingHTTPServer, in the daemon)
   webui/index.html, app.js        ├─ /api/... ─▶ the same dispatch() the IPC socket uses
                                    └─ static files from batchdl/webui/
```

It calls the daemon's command handler directly rather than going through the socket, so both clients see exactly the same commands and state.

## Modules

| File | Role |
|---|---|
| `batchdl.py` | Entry point. Puts the package on `sys.path` and calls `cli.main`. |
| `batchdl/cli.py` | Argument parsing: UI (default), `daemon`, `add`, `status`, `pause`/`resume`/`cancel`/`retry`, `stop`. |
| `batchdl/config.py` | Settings schema (type, default, label and help text for each key), load/save, paths. |
| `batchdl/db.py` | SQLite schema and queries. One connection behind a lock, `journal_mode=WAL`, `synchronous=FULL`. |
| `batchdl/net.py` | Request building (User-Agent, headers, basic auth), sorting errors into retryable or fatal, URL normalization, probes. |
| `batchdl/listing.py` | Parses directory-index HTML and walks it depth-first in natural sort order. |
| `batchdl/downloader.py` | Downloads one file: resume, checkpoints, size check, atomic rename. |
| `batchdl/engine.py` | Runs, worker pool, per-host limits, request pacing, backoff, the lister thread, live commands, status snapshots. |
| `batchdl/ipc.py` | One JSON request and one JSON reply per connection. Linux: a Unix socket (mode 600). Windows: TCP on 127.0.0.1; the port and a random 256-bit token go in `daemon.port` in the user's private data folder, and requests without the token are dropped. |
| `batchdl/daemon.py` | Daemon main loop, signal handling (SIGTERM checkpoints and exits, SIGHUP reloads config), single-instance lock (`flock`, or `msvcrt.locking` on Windows), keeping Windows awake while downloading, starting it from the UI (detached, and out of the terminal's job object on Windows). |
| `batchdl/editor.py` | Opens `$EDITOR`/nano/vim (Notepad on Windows) on a temp file and parses the URL list. Waits for GUI editors that return at once. |
| `batchdl/tui.py` | curses UI: screen stack, menus, lists, prompts, folder browser. |
| `batchdl/web.py` | Optional web interface, started by `daemon --web` or `BATCHDL_WEB`. A JSON API over `http.server` that calls the daemon's `dispatch` for run commands, plus settings, folder browsing and log endpoints. HTTP Basic auth when `BATCHDL_WEB_PASSWORD` is set; writes need an `X-Batchdl` header and a same-origin `Origin`, which blocks cross-site requests; a strict Content-Security-Policy. Only a list of run commands is reachable (not `shutdown` or `reload_config`). |
| `batchdl/webui/` | The page: `index.html`, `app.js` (no framework or build step; a hash router and a one-second poller), `style.css` (light and dark), `icon.svg`. |
| `docker/entrypoint.py` | Container start-up: as root, gives `/config` to `PUID:PGID`, drops privileges, applies `UMASK`, then execs the daemon. `docker/batchdl` runs CLI commands the same way for `docker exec`. |
| `batchdl/wincurses.py` | Windows only: the part of the curses API the UI uses, built on the console API (input) and VT escape sequences (output), since Python for Windows has no curses. Redraws only the rows that changed. |

## Data model

- **runs**: a batch. It has a name, an output directory, a status (`draft`, `running`, `paused`, `completed`, `incomplete`, `cancelled`) and an optional per-run concurrency cap.
- **sources**: the URLs as entered, with their position in the list and a kind (`file`, `folder`, or `auto` until it's probed). Status is `pending`, `listing`, `listed`, `error` or `removed`.
- **files**: one row per file to download. It records the URL, relative and destination paths, size, ETag and Last-Modified, the **confirmed** byte count, status (`queued`, `active`, `paused`, `done`, `skipped`, `failed`, `removed`), retry count, error and next-try time.
- **events**: a per-run log shown in the UI.

Download order is the source position, then the file position within that source. That matches the order of the lines in the editor.

## Scheduling

- A pool of `max_concurrent` worker threads. Each worker picks the next file round-robin across running runs. Within a run it takes the first queued file whose host is under `max_per_host`, not in a cooldown, and whose retry time has passed.
- `requests_per_sec` spaces out new HTTP requests to each host. That covers folder listings and size probes too.
- On `429` or `5xx`, the host gets a cooldown: `Retry-After` if the server sends one, otherwise an exponential backoff with some randomness. Workers skip hosts that are cooling down.
- One **lister** thread expands folder sources as they come up, inserting files as it finds them so downloads start immediately. When idle, it probes the sizes of queued files (a 1-byte `Range` request) so totals and ETA are accurate.
- A run is `completed` when nothing is pending, queued, active or paused. If any file or URL failed, it's `incomplete` instead.

## Crash safety

The core rule: **the recorded byte count never exceeds what is safely on disk.**

1. Data is written to `dest.part`.
2. Every `checkpoint_mb` MiB or 5 seconds, the file is flushed and fsynced, and only *then* is `bytes_done` written to SQLite (`synchronous=FULL`).
3. On resume, `dest.part` is truncated to `bytes_done`. Anything written after the last checkpoint may be torn, so it's discarded. Then the rest is requested with `Range: bytes=N-` and `If-Range: <ETag or Last-Modified>`.
4. The response is checked:
   - `206` with the expected `Content-Range` start: append.
   - `200`: the server ignored the range or the file changed, so restart from zero.
   - `416`: either the file is already complete, or restart.
5. At the end, the length must equal `Content-Length`. Then the file is fsynced, renamed into place with `os.replace`, and the directory is fsynced. Only then is it marked `done`.

On daemon start, any `active` file goes back to `queued`, and any `listing` source goes back to `pending`. If a crash happened between the rename and the database update, the file exists with the right size and the skip-existing check marks it done without downloading again.

Stopping the daemon (SIGTERM, which is what `systemctl stop` sends and what happens on shutdown) cancels workers. Each one checkpoints before exiting, and the unit allows 60 seconds for that.

## Retries

| Error | Counts toward `max_retries` | Backoff |
|---|---|---|
| Connection refused, reset or timeout; short read | No (retries indefinitely) | Exponential, capped at `retry_max_delay`. Reset when the file makes 1 MiB of progress. |
| 429, 408, 425, 5xx | Yes | `Retry-After`, or exponential. The whole host cools down. |
| 404, 403, 401, other 4xx | Fails immediately | none |
| Disk full | No | Pauses the run |

## IPC protocol

Each request is one line of JSON, `{"cmd": "...", ...args}`. Each reply is `{"ok": true, "result": ...}` or `{"ok": false, "error": "..."}`.

Commands: `ping`, `status`, `run_detail`, `create_run`, `add_urls`, `pause_run`, `resume_run`, `cancel_run`, `retry_failed`, `remove_source`, `remove_file`, `toggle_file`, `set_run_concurrency`, `rename_run`, `delete_run`, `events`, `reload_config`, `shutdown`.

The socket is created with mode 600 inside a 700 directory, so only your user can control the daemon.
