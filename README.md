# batchdl

[![Tests](https://github.com/AceCJM/batchdl/actions/workflows/tests.yml/badge.svg)](https://github.com/AceCJM/batchdl/actions/workflows/tests.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
![Linux | Windows | Docker](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20Docker-lightgrey)

**A background batch downloader for HTTP directory listings, with a terminal UI and a web interface.**

Paste a list of file and folder URLs into your editor (nano, vim, Notepad...). batchdl walks the folders and downloads everything in order. It runs in the background, so you can log out of SSH or close the window and check back later. Interrupted downloads resume from a checkpoint and are never left corrupted.

It runs on **Linux** and **Windows**, and as a **Docker container, Unraid app or TrueNAS / HexOS app** with a web interface. It is written in pure Python 3 using only the standard library. Nothing to `pip install`.

<p align="center">
  <img src="docs/screenshots/detail.svg" alt="batchdl run view: a folder of films downloading, with per-file progress bars, sizes and speeds" width="868">
</p>

## Features

- **Edit-a-list workflow.** Opens your editor, takes one URL per line, and downloads them in that order. A folder URL downloads everything inside it, recursively and in natural order (Season 2 before Season 10).
- **Runs in the background.** On Linux a systemd user service does the downloading; on Windows a windowless background process that starts when you sign in. Close the UI, your SSH session or the terminal window, then reopen `batchdl` anytime to watch progress.
- **Crash-safe checkpoints.** Partial data is saved to disk (fsync) before progress is recorded. After a crash, reboot or dropped connection, the download resumes with an HTTP `Range` request from the last safe byte. Files only get their final name once complete and size-checked.
- **Edit runs live.** Add URLs, remove URLs or single files, pause or resume a file or a whole run, retry failures, and change concurrency, all while downloads continue.
- **Polite to rate-limited mirrors.** A per-host connection cap and request rate limit, honoring `Retry-After`, and a host-wide cooldown on `429 Too Many Requests`. Network errors retry indefinitely with backoff.
- **Several runs at once**, sharing one global download pool in turn.
- **No double downloads.** Files that already exist with the right size are skipped. Re-adding a folder re-scans it and queues only new files.
- **Disk-space guard.** A run pauses instead of filling the disk.
- **Vim or arrow keys** throughout, plus a scriptable CLI (`batchdl add`, `batchdl status`, ...).
- **Optional web interface** for the same daemon: start batches, watch progress and change settings from a browser or phone. Built in, so still no dependencies.

Works with Apache, nginx, Caddy, lighttpd and Python `http.server` style index pages, or anything that lists entries as `<a href>` links.

## Requirements

**Linux**
- Python **3.9+** (the Debian/Ubuntu `python3` package includes everything needed)
- `nano` or `vim` (or any editor set in Settings)
- systemd, for the background service. Without it, batchdl starts its daemon as a normal background process.

**Windows**
- Windows 10 (1809 or later) or Windows 11
- Python **3.9+** from [python.org](https://www.python.org/downloads/) or `winget install Python.Python.3.13`. No extra packages: batchdl draws its interface with the Windows console API itself.
- Windows Terminal is recommended; the classic console works too. Notepad is used for URL lists unless you pick another editor.

**Docker / Unraid / TrueNAS / HexOS**
- Any amd64 or arm64 Docker host. The image is `ghcr.io/acecjm/batchdl`.

Developed on Debian 13 and Windows 11. CI tests Python 3.11-3.14 on Linux and Windows, and builds and tests the Docker image.

## Install

### Linux

```bash
git clone https://github.com/AceCJM/batchdl.git
cd batchdl
sh install.sh
```

The installer:

1. copies the program to `~/.local/share/batchdl/app` and adds the `batchdl` command to `~/.local/bin`;
2. installs, enables and starts the **systemd user service** `batchdl`;
3. runs `sudo loginctl enable-linger $USER` (it asks once). *Linger* keeps your user services running after you log out and starts them at boot. Without it, downloads stop when your last SSH session closes.

If `~/.local/bin` isn't on your `PATH`, the installer prints the line to add.

**Upgrade:** `git pull && sh install.sh`. **Uninstall:** `sh install.sh --uninstall`. Settings and history are kept in `~/.config/batchdl` and `~/.local/share/batchdl`; delete those folders to remove everything.

### Windows

In PowerShell ([download the ZIP](https://github.com/AceCJM/batchdl/archive/refs/heads/main.zip) instead if you don't have git):

```powershell
git clone https://github.com/AceCJM/batchdl.git
cd batchdl
powershell -ExecutionPolicy Bypass -File install.ps1
```

The installer needs no administrator rights. It:

1. copies the program to `%LOCALAPPDATA%\Programs\batchdl` and adds that folder to your user `PATH`, so `batchdl` works in new terminal windows;
2. starts the downloader in the background (with `pythonw`, so no window), and adds a shortcut to your Startup folder so it starts again each time you sign in.

Downloads keep going when you close the terminal window, and the PC is kept awake while files are downloading (the screen can still turn off; see *Settings*). Windows stops all your programs when you sign out or restart, so downloads pause then and resume from their checkpoints when you sign in again.

**Upgrade:** `git pull`, then run the installer again. **Uninstall:** `powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall`. Settings and history are kept in `%APPDATA%\batchdl` and `%LOCALAPPDATA%\batchdl`; delete those folders to remove everything. Options: `-InstallDir <folder>`, `-NoPath`, `-NoStartup`.

File names that Windows doesn't allow are adjusted when saving: `: * ? " < > |` become `_`, trailing dots and spaces are dropped, and device names such as `CON` or `NUL` get a `_` in front.

### Unraid

batchdl isn't in Community Applications yet, so add its template by hand once:

1. In the Unraid terminal, download the template into your user templates:
   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-batchdl.xml \
     https://raw.githubusercontent.com/AceCJM/batchdl/main/unraid/batchdl.xml
   ```
2. Go to **Docker → Add Container**, and pick **batchdl** from the *Template* list.
3. Check the paths, set a **WebUI password**, and click **Apply**.
4. Open the web interface from the container's icon menu (**WebUI**), or go to `http://<your-server>:8977`.

| Setting | Default | |
|---|---|---|
| Downloads | `/mnt/user/downloads/batchdl` | Mounted at `/downloads`. New batches are saved here unless you pick a folder inside it. |
| Appdata | `/mnt/cache/appdata/batchdl` | Settings, the database and the log. Keep it on a cache or pool drive rather than `/mnt/user`, which is safer for SQLite. |
| WebUI port | `8977` | |
| WebUI password | (empty) | Any user name works. Leave it empty only on a network you trust. |
| PUID / PGID / UMASK | `99` / `100` / `000` | Downloaded files belong to `nobody:users`, like other Unraid apps. |

Updates arrive like any other container (**Check for Updates**). Downloads in progress resume from their checkpoints after an update or a server restart. The terminal interface is still there: `docker exec -it batchdl batchdl`.

### TrueNAS and HexOS

HexOS runs on TrueNAS, so the same custom app works on both. You need TrueNAS 24.10 or later. The Custom App form below is confirmed to work on a real TrueNAS server. The YAML file and the HexOS script haven't been tried on one yet, so please [open an issue](https://github.com/AceCJM/batchdl/issues) if something doesn't work.

1. Open the TrueNAS web interface. On HexOS, there is a link to it in HexOS's **Settings**.
2. Choose or create two folders (datasets): one for batchdl's settings, and one for downloads. The `apps` user (568) must be able to write to the downloads folder. On HexOS, **Settings → Locations** shows where your Downloads, Movies and Shows folders are.
3. Go to **Apps → Discover Apps**, open the **⋮** menu next to *Custom App*, and pick **Install via YAML**.
4. Name it `batchdl`, paste in [`truenas/batchdl.yaml`](truenas/batchdl.yaml), and change the lines marked `CHANGE`: the password and the `/mnt/POOL/...` paths. To save straight into your media folders, add them in the optional part at the end of `volumes`.
5. Save, wait for the app to show as running, then click **Web UI**, or go to `http://<your-server>:8977`. On HexOS the app also shows up with your other installed apps.

**With the form instead of YAML.** *Apps → Discover Apps → Custom App* opens a form. Fill in these parts and leave the rest as it is:

| Section | What to enter |
|---|---|
| Application Name | `batchdl` |
| Image Configuration | Repository `ghcr.io/acecjm/batchdl`, Tag `latest` |
| Container Configuration → Environment Variables | `PUID` = `568`, `PGID` = `568`, `UMASK` = `002`, and `BATCHDL_WEB_PASSWORD` = a password of your choice |
| Security Context Configuration | Leave *Custom User* **off**. batchdl starts as root to prepare its settings folder, then switches to `PUID:PGID` itself. |
| Network Configuration → Ports | Host Port `8977`, Container Port `8977` |
| Portal Configuration | Name `Web UI`, Protocol HTTP, Port `8977`, Path `/` |
| Storage Configuration | Type *Host Path* for each: your settings folder with Mount Path `/config`, and your downloads folder with Mount Path `/downloads`. Add media folders the same way, e.g. with Mount Path `/media`. |

Don't skip `PUID` and `PGID`: without them batchdl runs as 99:100, Unraid's default user, and TrueNAS answers "Permission denied" even when the `apps` user has full control of the folder.

TrueNAS offers an **Update** on the app when there is a newer image. Downloads in progress resume from their checkpoints afterwards.

**HexOS install script.** [`hexos/batchdl.json`](hexos/batchdl.json) does the same without any paths to fill in: it puts the settings on your fast storage, saves to a `batchdl` folder in your Downloads location, adds your Media, Movies, Shows, Music and Videos folders to the folder browser, and makes up a password you can change during the install. It goes in HexOS's **Custom Install** editor, which needs *Expert mode* and *Experimental features* (Settings → Preferences → Advanced Settings). HexOS documents that button on an app's own page, and batchdl isn't in the HexOS catalog yet, so if you can't find a place to paste the script, use the YAML above. The script is pinned to one batchdl version.

### Docker

```bash
docker run -d --name batchdl --restart unless-stopped --stop-timeout 30 \
  -p 8977:8977 \
  -e BATCHDL_WEB_PASSWORD=change-me \
  -e PUID=$(id -u) -e PGID=$(id -g) \
  -v ~/.config/batchdl-docker:/config \
  -v ~/Downloads:/downloads \
  ghcr.io/acecjm/batchdl:latest
```

Or with Compose:

```yaml
services:
  batchdl:
    image: ghcr.io/acecjm/batchdl:latest
    container_name: batchdl
    restart: unless-stopped
    stop_grace_period: 30s
    ports: ["8977:8977"]
    environment:
      BATCHDL_WEB_PASSWORD: change-me
      PUID: "1000"
      PGID: "1000"
    volumes:
      - ./config:/config
      - ./downloads:/downloads
```

Tags: `latest` (newest release), version tags such as `1.4.1` and `1.4`, and `edge` (the main branch). CLI commands work through `docker exec`, e.g. `docker exec batchdl batchdl status`.

## Usage

Run `batchdl`.

<p align="center">
  <img src="docs/screenshots/menu.svg" alt="batchdl main menu: Files (new batch), Active runs, Output directory, Download config, Settings, Other, Quit" width="868">
</p>

| Menu | What it does |
|---|---|
| **Files (new batch)** | Opens your editor for a URL list, then lets you review it, name the run, choose the output folder, and start it now or save it as a draft. |
| **Active runs** | Progress bar, size, speed, ETA and file counts per run, plus runs that finished in the last 24 hours. Open a run to see every file. |
| **Output directory** | The default folder for new batches, chosen with a folder browser or by typing a path. Leave it empty to use the folder you start `batchdl` from. |
| **Download config** | Concurrency, per-host limits, request rate, retries, bandwidth cap, timeouts, and what to do with existing files. |
| **Settings** | Editor, User-Agent, extra headers or cookies, HTTP basic auth, disk-space margin, checkpoint interval, color theme, ASCII-only mode. |
| **Other** | Run history, daemon status (start, restart, stop), event log, daemon log, About. |
| **Quit** | Closes the UI. Downloads keep running. |

**Active runs** shows every run at a glance. Open one to see, and change, each file in it (the screenshot at the top).

<p align="center">
  <img src="docs/screenshots/runs.svg" alt="batchdl active runs list: two completed runs and one running at 8.7 MiB/s" width="868">
</p>

### URL list format

```
# Lines starting with # are ignored. Downloads happen top to bottom.
https://mirror.example.org/pub/videos/Conference-2024/
https://mirror.example.org/pub/isos/debian-13.iso
```

- **A folder URL** (ending in `/`) saves to `<output>/Conference-2024/...`, keeping the subfolders.
- **A file URL** saves to `<output>/debian-13.iso`.
- **A URL without a trailing slash** is checked against the server to find out whether it's a folder or a file.

### Keys

| Everywhere | |
|---|---|
| `j` / `k`, arrows | move |
| `l`, Enter, Right | select / open |
| `h`, Esc, `q`, Left | back |
| `g` / `G` | top / bottom |
| `Ctrl-u` / `Ctrl-d` | page up / down |
| `?` | help for the current screen |

| Inside a run | |
|---|---|
| `a` | add URLs (to the end of the queue) |
| `d` | remove selected URL or file. Downloaded files are never deleted. |
| `space` | pause or unpause the selected file |
| `p` | pause or resume the run |
| `r` | retry failed files |
| `c` | set this run's max concurrent downloads |
| `x` | cancel the run |
| `e` | rename the run |
| `f` | hide or show finished files |
| `L` | the run's event log |
| Enter | collapse or expand a folder; show a file's details |

### Color themes

*Settings → Color theme* changes the highlight color, and the new theme applies immediately. Themes use your terminal's own palette, so they match your color scheme.

| Theme | Use it for |
|---|---|
| `cyan` (default), `blue`, `green`, `magenta`, `yellow` | Picking the highlight color you like |
| `high-contrast` | White highlights, the easiest to read on any dark scheme |
| `light` | Terminals with a light background |
| `mono` | No colors at all, only reverse video and bold |

<p align="center">
  <img src="docs/screenshots/themes.svg" alt="The run view in each of the eight color themes" width="868">
</p>

### Web interface

The Docker image always runs it. On Linux or Windows, add `--web` to the daemon:

```bash
batchdl daemon --web 127.0.0.1:8977        # this machine only
BATCHDL_WEB_PASSWORD=change-me batchdl daemon --web 8977   # every interface, with a password
```

Under the systemd service, add it with `systemctl --user edit batchdl`:

```ini
[Service]
Environment=BATCHDL_WEB=8977
Environment=BATCHDL_WEB_PASSWORD=change-me
```

then `systemctl --user restart batchdl`. The terminal UI and the web page can be used at the same time; they show the same runs.

The page has the same features as the terminal UI: new batches (paste URLs or load a text file, with a live check of what's valid), active runs with per-file progress, pause, resume, add or remove URLs and files, retry, per-run concurrency, history, settings, the event log and the daemon log. It works on phones too.

It also has a few extras of its own, all under **Settings**:

- **Appearance:** Auto (follows your device), Light or Dark, and an accent color.
- **Saved output folders:** name the folders you download to often. They show up as one-click choices under *Save to* on the New batch page, and in the folder browser. On the New batch page, type or browse to a folder and click **+ Save folder**.
- **Presets** for the *Download* and *Connection and disk* settings: **Save as preset…** stores the values shown in that section (for example a gentle profile with one connection per host, or the headers and login for one mirror), and **Apply** switches back to them. The page shows which preset the current settings match.

**Security:** the web interface can start downloads into any folder the daemon can write to. Without `BATCHDL_WEB_PASSWORD`, anyone who can reach the port can use it, so only leave the password off when it listens on `127.0.0.1` or a network you trust. It uses HTTP Basic auth, so put it behind an HTTPS reverse proxy before exposing it to the internet. Set `BATCHDL_BROWSE_ROOT` to limit the folder browser to one folder.

### Command line

```bash
batchdl                                   # open the UI (starts the daemon if needed)
batchdl add urls.txt -o ~/Downloads -n "My batch"   # new run from a file ('-' = stdin)
batchdl add more.txt -r 3                 # add URLs to run #3
batchdl add urls.txt --draft              # create without starting
batchdl status            # active runs     (-a to include finished runs)
batchdl pause 3 | resume 3 | cancel 3 | retry 3
batchdl stop              # stop the daemon (under systemd: systemctl --user stop batchdl)
```

## How it stays safe

| Situation | What batchdl does |
|---|---|
| Power cut or crash mid-file | On restart, cuts `name.part` back to the last checkpoint that was saved to disk (fsync), then resumes with `Range` and `If-Range` |
| File changed on the server | `If-Range` fails, so the server sends the whole file and batchdl starts that file over cleanly |
| Server ignores `Range` | Detected (200 instead of 206), and the file restarts from zero |
| Connection drops or server down | Retries with backoff, without limit. Progress resets the backoff. |
| `429` or `5xx` | Honors `Retry-After` and cools down the whole host. Counts toward *Max retries*. |
| `404` or `403` | Marks the file failed. `r` retries it. |
| Disk nearly full | Pauses the run with a message. Resume with `p` once there's space. |
| File already on disk | Skipped if the size matches (configurable) |

More detail: [docs/architecture.md](docs/architecture.md). Every setting: [docs/configuration.md](docs/configuration.md).

## Troubleshooting

- **`batchdl: command not found`:** add `~/.local/bin` to your `PATH` (`echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.profile`), then log in again.
- **Downloads stop when I log out:** linger isn't enabled. Run `sudo loginctl enable-linger $USER`.
- **Lots of 429 errors:** set *Max connections per host* to 1 and *Requests per second* to 0.5. See [tuning for strict mirrors](docs/configuration.md#tuning-for-strict-mirrors).
- **Boxes or bars look broken:** turn on *Settings → ASCII-only interface*, or use a UTF-8 locale.
- **Some text is hard to read:** try another *Settings → Color theme*. `high-contrast` works with almost any dark color scheme, and `light` suits light backgrounds.
- **Daemon problems:** see `journalctl --user -u batchdl` (Linux) and *Other → Daemon log file*.
- **Docker/Unraid: the folder browser doesn't show my shares (`/mnt` is empty):** the container only sees folders mapped into it. Point the *Downloads* path at the share you want (e.g. `/mnt/user/media`), or add another path; it then shows up under *Mapped folders* in the browser.
- **Docker/Unraid/TrueNAS: "not writable" or permission errors:** the container writes as `PUID:PGID` (99:100 unless you set them; use 568:568, the `apps` user, on TrueNAS and HexOS). The error says which user batchdl runs as. Make the downloads folder writable by that user, or change PUID/PGID to match the folder's owner. The container log (`docker logs batchdl`) warns at start-up if `/downloads` can't be written.
- **Web page: "web interface not started":** the port is taken. Pick another with `--web` or `BATCHDL_WEB`; the daemon keeps running without it.
- **Windows: `batchdl` is not recognized:** open a new terminal window after installing, so it picks up the new `PATH`. Or run `%LOCALAPPDATA%\Programs\batchdl\batchdl.cmd`.
- **Windows: "running scripts is disabled on this system":** start the installer with `powershell -ExecutionPolicy Bypass -File install.ps1` as shown above; this doesn't change any setting.
- **Windows: a download fails with "path not found" for very deep folders:** Windows limits paths to 260 characters unless long paths are turned on. Pick a shorter output folder, or [enable long paths](https://learn.microsoft.com/windows/win32/fileio/maximum-file-path-limitation#enable-long-paths-in-windows-10-version-1607-and-later).

## Development

```bash
python3 -m unittest discover -s tests -v   # engine tests against a local fault-injecting mirror
python3 tests/tui_smoke.py                 # Linux: drives the real UI through a pseudo-terminal
python tests/tui_smoke_windows.py          # Windows: drives the real UI in a hidden console
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Responsible use

batchdl is a general-purpose download tool. Only download content you have the right to access, and respect the mirror's terms and rate limits. The defaults are deliberately gentle.

## License

[GPL-3.0](LICENSE)
