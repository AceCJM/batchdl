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
```

The unit tests start a local HTTP mirror that supports `Range` and can inject faults: one-off 429s, dropped connections, slow transfers. Add a test there for any engine or downloader change.

The UI smoke test sends keystrokes and checks for expected text. If you change menu order or labels, update its key sequences too.

## Adding a setting

1. Add it to `SCHEMA` in `batchdl/config.py` (default, type, label, help) and to `DOWNLOAD_KEYS` or `SETTINGS_KEYS`. The UI form picks it up automatically.
2. Read it from `self.cfg` in the engine. It's reloaded live on `reload_config`.
3. Regenerate the table in `docs/configuration.md`.

## Pull requests

- Keep each PR to one change, and explain what it does.
- Make sure both test commands pass.
- Add a line to `CHANGELOG.md` under *Unreleased*.
