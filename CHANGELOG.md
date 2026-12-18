# Changelog

## [Unreleased]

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
