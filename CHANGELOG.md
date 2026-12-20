# Changelog

## [Unreleased]

## [1.4.1] - 2026-12-20

### Added
- README: how to install batchdl with TrueNAS's *Custom App* form, including the `PUID` and `PGID` it needs.

### Changed
- "Permission denied" and "not writable" errors say which user batchdl runs as and, in the container, that `PUID` and `PGID` set it.

## [1.4.0] - 2026-12-19

### Added
- **TrueNAS and HexOS.** `truenas/batchdl.yaml` installs batchdl as a custom app with TrueNAS's *Install via YAML*, which also works on a HexOS server. `hexos/batchdl.json` is a HexOS install script that sets up the folders, port and password by itself. CI installs the YAML with Docker Compose. Neither has been tried on a real TrueNAS or HexOS server yet.

## [1.3.0] - 2026-12-19

### Added
- Web interface themes: Auto (follows the device), Light or Dark, with six accent colors. Saved in batchdl's settings, so every browser gets the same look.
- Saved output folders: save a folder under a name and pick it with one click on the New batch page or in the folder browser. Manage them in Settings → Output folders.
- Presets for the Download and Connection and disk settings: save the current values under a name and switch back to them later. The page shows which preset the current settings match. Saved passwords are never sent to the browser.
- Docker: the web folder browser explains that only folders mapped into the container are visible, and has shortcuts to each mapped folder.

### Fixed
- Saving settings in the terminal UI no longer overwrites changes saved from the web interface meanwhile.
- The web log page no longer shows a stray "null" next to the Run events tab.

## [1.2.0] - 2026-12-18

### Added
- **Web interface.** `batchdl daemon --web [HOST:]PORT` (or `BATCHDL_WEB`) serves a web page from the daemon, with the same features as the terminal UI: new batches with live URL checking, active runs with per-file progress and live edits, history, settings, and the event and daemon logs. It works on phones. `BATCHDL_WEB_PASSWORD` turns on a password; `BATCHDL_BROWSE_ROOT` limits it to one folder. No new dependencies.
- **Docker image and Unraid app.** `ghcr.io/acecjm/batchdl` (amd64 and arm64) runs the daemon with the web interface on port 8977, with `/config` and `/downloads` volumes, `PUID`/`PGID`/`UMASK`, and a health check. `unraid/batchdl.xml` is an Unraid template. CI builds, tests and publishes the image.
- `BATCHDL_OUTPUT_DIR` sets the default output folder, and `BATCHDL_RUN_DIR` moves the socket and pid file.

## [1.1.0] - 2026-12-18

### Added
- **Windows support.** batchdl now runs on Windows 10 (1809+) and 11 with Python 3.9+ and still needs no extra packages:
  - `install.ps1` installs it for the current user (no administrator rights), adds `batchdl` to the `PATH`, and starts the downloader at sign-in with a Startup-folder shortcut.
  - The interface draws itself with the Windows console API (`batchdl/wincurses.py`), since Python for Windows has no curses. Works in Windows Terminal and the classic console.
  - The background process runs windowless and survives closing the terminal. Its local connection is protected with a random token.
  - New setting *Keep the PC awake while downloading* (on by default) stops Windows sleeping during downloads.
  - File names Windows rejects are adjusted (`: * ? " < > |`, trailing dots, `CON`, `NUL`...).
  - The folder browser lists drives above `C:\`. URL lists open in Notepad by default; GUI editors that return at once are waited for.
- A Windows smoke test (`tests/tui_smoke_windows.py`) and Windows jobs in CI.

## [1.0.2] - 2026-12-18

### Added
- **Color themes:** *Settings → Color theme* offers cyan (default), blue, green, magenta, yellow, high-contrast, light (for light terminal backgrounds) and mono. A new theme applies immediately.
- `g` / `G` jump to the first or last option in choice dialogs.

### Fixed
- The top bar title and the highlighted row were hard to read in many terminal themes. Bold black text is drawn as dark gray, which sat on the cyan highlight. Text on a colored background is no longer bold when its foreground is black.

## [1.0.1] - 2026-12-17

### Fixed
- Active runs and the run view no longer cut off columns on terminals narrower than about 120 columns. The bar shrinks first, then the Size column is dropped, then the Name column narrows.
- Key hints at the bottom of the screen are trimmed to fit, always keeping `? help`.
- Folder URLs in the run view are shown with percent-escapes decoded (`Open Movies/`, not `Open%20Movies/`).

### Added
- README screenshots of the main menu, active runs and run view.

## [1.0.0] - 2026-12-17

First release.

- **Terminal UI** with arrow or vim keys: new batch via your editor, active runs, run detail, output directory picker with a folder browser, download config, settings, history, daemon status, logs.
- **Background daemon** run as a systemd user service, with an installer that enables linger.
- **Recursive folder downloads** from HTTP directory indexes, in natural order.
- **Crash-safe resume:** fsync checkpoints, truncate to the last checkpoint on restart, `Range` + `If-Range`, size check, atomic rename.
- **Live edits:** add or remove URLs and files, pause or resume a file or run, retry failed files, change concurrency per run.
- **Rate limiting:** a per-host connection cap and request pacing, `Retry-After` support, a host cooldown on 429, and endless backoff on network errors.
- **Downloads:** skip, overwrite or rename existing files; a disk-space guard; a global bandwidth limit; basic auth and custom headers.
- **CLI:** `add`, `status`, `pause`, `resume`, `cancel`, `retry`, `stop`.
