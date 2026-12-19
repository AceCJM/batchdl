# Contributing

Bug reports, ideas and pull requests are welcome.

## Ground rules

- **Standard library only.** batchdl must run on a stock Debian/Ubuntu `python3` with nothing to `pip install`.
- **Python 3.9+.** Do not use newer syntax without a good reason. CI tests 3.11 through 3.14 (GitHub no longer provides older versions).
- **Crash safety comes first.** Any change to `downloader.py` or `engine.py` must keep the rule that the recorded `bytes_done` never exceeds what has been saved to disk (fsync). See [docs/architecture.md](docs/architecture.md#crash-safety).
- **Be gentle to mirrors.** Defaults should stay conservative.

## Running the tests

```bash
python3 -m unittest discover -s tests -v   # engine, downloader, listing, daemon crash/resume
python3 tests/tui_smoke.py                 # Linux only: drives the UI in a pseudo-terminal
python tests/tui_smoke_windows.py          # Windows only: drives the UI in a hidden console
```

batchdl runs on Linux and Windows. Keep platform-specific code behind `os.name` checks, and run the tests on both if you touch `daemon.py`, `ipc.py`, `editor.py`, `wincurses.py` or file naming in `listing.py`. CI runs everything on both.

The unit tests start a local HTTP mirror that supports `Range` and can inject faults: one-off 429s, dropped connections, slow transfers. Add a test there for any engine or downloader change.

The UI smoke test sends keystrokes and checks for expected text. If you change menu order or labels, update the key sequences in both smoke tests.

The web API has tests in `TestWeb` (auth, cross-site protection, creating and following a run, settings, the folder browser). For changes to `batchdl/webui/`, run a daemon with `python3 batchdl.py daemon --web 127.0.0.1:8977` and check the page in a browser, including a narrow (phone) window. The page loads no outside resources and has no build step; keep it that way, and keep scripts and styles in their files (the Content-Security-Policy blocks inline ones).

The Docker image is built and tested in CI (`.github/workflows/docker.yml`). To try it locally: `docker build -t batchdl . && docker run --rm -p 8977:8977 batchdl`.

## Adding a setting

1. Add it to `SCHEMA` in `batchdl/config.py` (default, type, label, help) and to `DOWNLOAD_KEYS` or `SETTINGS_KEYS`. The terminal UI picks it up automatically, and so does the web page for download settings; add other settings to `WEB_SETTINGS_KEYS` in `batchdl/web.py` if they make sense in a browser.
2. Read it from `self.cfg` in the engine. It's reloaded live on `reload_config`.
3. Regenerate the table in `docs/configuration.md`.

## Pull requests

- Keep each PR to one change, and explain what it does.
- Make sure both test commands pass.
- Add a line to `CHANGELOG.md` under *Unreleased*.
- A release that changes `VERSION` also changes `hexos/batchdl.json`: the image tag, `metadata.version` and `changeLog`, and a higher `script.version`. A test checks them.
