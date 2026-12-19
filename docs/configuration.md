# Configuration

All settings can be changed from the menus (**Download config** and **Settings**) and take effect immediately, including for downloads already running. They are stored as JSON in `~/.config/batchdl/config.json` (mode 600), or `%APPDATA%\batchdl\config.json` on Windows. You can also edit that file by hand; afterwards run `systemctl --user reload batchdl` on Linux, or restart the daemon (*Other → Daemon status → Restart*) on either system, so the running daemon picks up the change.

## Download config

| Key | Menu label | Type | Default | What it does |
|---|---|---|---|---|
| `max_concurrent` | Max concurrent downloads | integer | `2` | Total files downloading at once, across all runs. |
| `max_per_host` | Max connections per host | integer | `2` | Cap per server. Keep low (1-2) for mirrors that send 429 Too Many Requests. |
| `requests_per_sec` | Requests per second (per host) | number | `1.0` | Spacing between new HTTP requests to one server, including folder listings. |
| `max_retries` | Max retries (HTTP errors) | integer | `10` | Retries for HTTP errors like 429/5xx before a file is marked failed. Network drops always retry and never count toward this. |
| `retry_base_delay` | Retry base delay (s) | number | `5.0` | First wait after an error; doubles each retry. |
| `retry_max_delay` | Retry max delay (s) | number | `300.0` | Longest wait between retries. |
| `bandwidth_limit_kbps` | Bandwidth limit (KiB/s, 0=off) | integer | `0` | Global download speed cap. |
| `connect_timeout` | Network timeout (s) | integer | `30` | Give up on a stalled connection after this long, then retry. |
| `existing_files` | Existing files | `skip` / `overwrite` / `rename` | `skip` | skip: keep files that already exist with the right size. overwrite: always download again. rename: save as 'name (1).ext'. |
| `probe_sizes` | Look up file sizes up front | on/off | on | Ask the server for each file's size while listing, for accurate totals, ETA and disk-space checks. Costs one small request per file. |

## Settings

| Key | Menu label | Type | Default | What it does |
|---|---|---|---|---|
| `editor` | Editor | text | (empty) | Command used to edit URL lists. Empty: $VISUAL, $EDITOR, then nano/vim/vi (Notepad on Windows). |
| `user_agent` | User-Agent | text | `batchdl/<version>` | Sent with every request. |
| `headers` | Extra HTTP headers | list | (empty) | Extra 'Name: value' headers, e.g. a Cookie, separated by ';;'. |
| `auth_user` | HTTP basic auth user | text | (empty) | Leave empty if the mirror uses IP access. |
| `auth_pass` | HTTP basic auth password | text (hidden) | (empty) | Stored in config.json (mode 600). |
| `disk_margin_gb` | Keep free disk space (GiB) | number | `2.0` | Pause a run instead of filling the disk past this margin. |
| `keep_part_on_remove` | Keep .part files on remove | on/off | off | When removing a URL or file from a run, keep its partial download. |
| `checkpoint_mb` | Checkpoint every (MiB) | integer | `8` | How often partial downloads are flushed to disk and recorded. |
| `keep_awake` | Keep the PC awake while downloading | on/off | on | Windows only: stops sleep while files are downloading. The screen can still turn off. Has no effect on Linux. |
| `theme` | Color theme | `cyan` / `blue` / `green` / `magenta` / `yellow` / `high-contrast` / `light` / `mono` | `cyan` | Highlight color of the interface. Uses your terminal's own palette. light: for terminals with a light background. high-contrast: white highlights. mono: no colors, reverse video only. |
| `ascii_ui` | ASCII-only interface | on/off | off | Use plain characters if boxes look broken. |
| `output_dir` | Default output directory | path | (empty) | Empty means the directory you start batchdl from. |

### Web interface only

These are set from the web page; the terminal UI leaves them alone.

| Key | Setting | Values | Default | Notes |
|---|---|---|---|---|
| `web_theme` | Web theme | `auto` / `light` / `dark` | `auto` | auto follows the device's light or dark setting. |
| `web_accent` | Web accent color | `cyan` / `blue` / `green` / `purple` / `pink` / `orange` | `cyan` | Color of buttons, links and progress bars. |
| `output_presets` | Saved output folders | list of `{"name", "path"}` | `[]` | One-click choices on the New batch page and in the folder browser. |
| `download_presets` | Download presets | list of `{"name", "values"}` | `[]` | Named sets of the Download settings (`max_concurrent` … `if_exists`). |
| `connection_presets` | Connection and disk presets | list of `{"name", "values"}` | `[]` | Named sets of `user_agent`, `headers`, `auth_user`, `auth_pass`, `disk_margin_gb`, `keep_part_on_remove`, `checkpoint_mb`. A preset's `auth_pass` is stored in config.json like the main one, and never sent to the browser. |

## Per-run settings

Inside a run (Active runs → open a run) press `c` to cap that run's concurrent downloads. The global *Max concurrent downloads* and *Max connections per host* limits still apply on top, so several runs together never exceed them.

## Tuning for strict mirrors

If a mirror answers **429 Too Many Requests**, it is limiting connections or request rate per IP:

- Set *Max connections per host* to `1` and *Requests per second* to `0.5` or `1`.
- Raise *Max connections per host* one step at a time; drop back when 429s start.
- Turning off *Look up file sizes up front* saves one request per file during listing, at the cost of less accurate totals and ETA until each file starts.

batchdl already honours `Retry-After` and pauses the whole host during a 429 cooldown, so occasional 429s are handled without failing files.

## File locations

| Path | Contents |
|---|---|
| `~/.config/batchdl/config.json` | Settings |
| `~/.local/share/batchdl/state.db` | Runs, URLs, per-file progress and checkpoints (SQLite) |
| `~/.local/share/batchdl/batchdl.log` | Daemon log (rotated at 2 MiB, 3 kept) |
| `~/.local/share/batchdl/daemon.sock` | Socket the interface uses to talk to the daemon |
| `~/.local/share/batchdl/app/` | Installed program |
| `~/.config/systemd/user/batchdl.service` | systemd user unit |

On Windows the same files live in `%APPDATA%\batchdl` (settings) and `%LOCALAPPDATA%\batchdl` (state, log, and `daemon.port`, which holds the port and access token instead of a socket). The program is installed in `%LOCALAPPDATA%\Programs\batchdl`, with a `batchdl.lnk` shortcut in your Startup folder.

In the Docker image, everything (settings, state, log) is in `/config`, and the socket is in `/run/batchdl`.

## Environment variables

| Variable | Effect |
|---|---|
| `BATCHDL_CONFIG_DIR` | Folder for `config.json` (the tests use this) |
| `BATCHDL_DATA_DIR` | Folder for the database and log |
| `BATCHDL_RUN_DIR` | Folder for the socket and pid file. Defaults to `BATCHDL_DATA_DIR`. |
| `BATCHDL_OUTPUT_DIR` | Default output folder when the settings don't name one |
| `BATCHDL_WEB` | Start the web interface: `PORT`, `HOST:PORT` or `[IPv6]:PORT`. Same as `batchdl daemon --web`. |
| `BATCHDL_WEB_PASSWORD` | Password for the web interface (HTTP Basic auth, any user name). No password if unset. |
| `BATCHDL_BROWSE_ROOT` | Limit the web folder browser and new batches to this folder and below |

Docker image only:

| Variable | Default | Effect |
|---|---|---|
| `PUID`, `PGID` | `99`, `100` | User and group the daemon runs as; downloads belong to them. `PUID=0` runs as root. |
| `UMASK` | `000` | Permission mask for new files and folders |

The web interface edits the settings above except *Editor*, *Color theme*, *ASCII-only interface* and *Keep the PC awake*, which only affect the terminal or Windows.
