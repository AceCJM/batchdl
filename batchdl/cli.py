"""Command line entry: `batchdl` (TUI), `batchdl daemon`, and script-friendly subcommands."""
import argparse
import os
import sys
import time

from . import config, ipc


def _need_daemon():
    from .daemon import start_background
    if ipc.ping():
        return
    ok, how = start_background()
    if not ok:
        sys.exit("batchdl: could not start the background daemon (see %s)" % config.LOG_PATH)


def _fmt_eta(s):
    if s is None:
        return "--"
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return "%dh%02dm" % (h, m) if h else "%dm%02ds" % (m, sec)


def cmd_status(args):
    from .engine import human
    _need_daemon()
    st = ipc.call("status", which="all" if args.all else "active")
    if not st["runs"]:
        print("No %sruns." % ("" if args.all else "active "))
    for r in st["runs"]:
        pct = (100.0 * r["bytes_done"] / r["bytes_total"]) if r["bytes_total"] else 0
        print("#%-4d %-28s %-10s %5.1f%%  %s/%s  %s/s  ETA %s  files %d/%d%s" % (
            r["id"], r["name"][:28], r["status"], pct, human(r["bytes_done"]),
            human(r["bytes_total"]), human(r["speed"]), _fmt_eta(r["eta"]),
            r["files_done"], r["files_total"],
            ("  FAILED %d" % r["files_failed"]) if r["files_failed"] else ""))
    print("Total speed: %s/s, %d active download(s)" % (human(st["speed"]), st["active"]))


def cmd_add(args):
    from .editor import parse_urls
    text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    urls, bad = parse_urls(text)
    for b in bad:
        print("skipping invalid line: %s" % b, file=sys.stderr)
    if not urls:
        sys.exit("batchdl: no valid URLs")
    _need_daemon()
    cfg = config.load()
    out = os.path.abspath(os.path.expanduser(args.out or cfg["output_dir"] or os.getcwd()))
    if args.run:
        n = ipc.call("add_urls", run_id=args.run, urls=urls)
        print("Added %d URL(s) to run #%d" % (n, args.run))
    else:
        rid = ipc.call("create_run", name=args.name, output_dir=out, urls=urls,
                       start=not args.draft)
        print("Created run #%d with %d URL(s) -> %s" % (rid, len(urls), out))


def cmd_simple(name):
    def f(args):
        _need_daemon()
        ipc.call(name, run_id=args.run)
        print("ok")
    return f


def cmd_daemon(args):
    from .daemon import run
    sys.exit(run(foreground=not args.quiet, web=args.web))


def cmd_stop(args):
    try:
        ipc.call("shutdown")
        print("daemon stopping" + ("" if os.name == "nt" else
                                   " (if it runs under systemd use: systemctl --user stop batchdl)"))
    except ipc.DaemonNotRunning:
        print("daemon is not running")


def cmd_tui(args):
    from .tui import main as tui_main
    tui_main()


def main(argv=None):
    p = argparse.ArgumentParser(prog="batchdl",
                                description="Background batch downloader for HTTP directory mirrors.")
    p.add_argument("--version", action="version", version="batchdl " + config.VERSION)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("tui", help="open the interface (default)").set_defaults(func=cmd_tui)
    d = sub.add_parser("daemon", help="run the background engine")
    d.add_argument("--quiet", action="store_true", help="log only to the log file")
    d.add_argument("--web", metavar="[HOST:]PORT",
                   help="also serve the web interface, e.g. 8977 or 127.0.0.1:8977 "
                        "(or set BATCHDL_WEB; BATCHDL_WEB_PASSWORD sets a password)")
    d.set_defaults(func=cmd_daemon)
    s = sub.add_parser("status", help="print progress of runs")
    s.add_argument("-a", "--all", action="store_true", help="include finished runs")
    s.set_defaults(func=cmd_status)
    a = sub.add_parser("add", help="start a run from a file of URLs ('-' for stdin)")
    a.add_argument("file")
    a.add_argument("-o", "--out", help="output directory (default: setting, else current dir)")
    a.add_argument("-n", "--name", help="run name")
    a.add_argument("-r", "--run", type=int, help="add to an existing run instead")
    a.add_argument("--draft", action="store_true", help="create without starting")
    a.set_defaults(func=cmd_add)
    for name, cmd in (("pause", "pause_run"), ("resume", "resume_run"), ("cancel", "cancel_run"),
                      ("retry", "retry_failed")):
        x = sub.add_parser(name, help="%s a run" % name)
        x.add_argument("run", type=int)
        x.set_defaults(func=cmd_simple(cmd))
    sub.add_parser("stop", help="stop the daemon").set_defaults(func=cmd_stop)
    args = p.parse_args(argv)
    config.ensure_dirs()
    try:
        (getattr(args, "func", None) or cmd_tui)(args)
    except ipc.RemoteError as e:
        sys.exit("batchdl: %s" % e)
    except ipc.DaemonNotRunning as e:
        sys.exit("batchdl: daemon not reachable: %s" % e)
    except KeyboardInterrupt:
        pass
