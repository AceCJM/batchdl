"""Container entry point.

Runs batchdl as PUID:PGID with UMASK, the way Unraid apps usually do, so downloaded
files belong to the normal share user (nobody:users, 99:100 on Unraid).

  entrypoint.py daemon        the background engine with the web interface (default)
  entrypoint.py cli [ARGS]    any batchdl command, e.g. `docker exec -it batchdl batchdl`
"""
import os
import sys

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "batchdl.py")


def _own(path, uid, gid):
    try:
        st = os.lstat(path)
        if st.st_uid != uid or st.st_gid != gid:
            os.lchown(path, uid, gid)
    except OSError as e:
        print("batchdl: cannot change owner of %s: %s" % (path, e), file=sys.stderr)


def drop_privileges():
    """As root: give batchdl's own folders to PUID:PGID, then become that user."""
    if os.getuid() != 0:
        return
    uid = int(os.environ.get("PUID", "99"))
    gid = int(os.environ.get("PGID", "100"))
    if uid == 0:
        return  # explicitly asked to run as root
    own_dirs = {os.environ.get("BATCHDL_CONFIG_DIR", "/config"),
                os.environ.get("BATCHDL_DATA_DIR", "/config"),
                os.environ.get("BATCHDL_RUN_DIR", "/run/batchdl")}
    for d in own_dirs:
        os.makedirs(d, exist_ok=True)
        for root, dirs, files in os.walk(d):  # batchdl's own files only, never the downloads
            _own(root, uid, gid)
            for name in files:
                _own(os.path.join(root, name), uid, gid)
    out = os.environ.get("BATCHDL_OUTPUT_DIR")
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)
    if out and os.path.isdir(out) and not os.access(out, os.W_OK):
        print("batchdl: warning: %s is not writable by %d:%d; check the share's permissions "
              "or PUID/PGID" % (out, uid, gid), file=sys.stderr)


def main(argv):
    mode = argv[1] if len(argv) > 1 else "daemon"
    drop_privileges()
    os.umask(int(os.environ.get("UMASK", "000"), 8))
    if mode == "daemon":
        args = [sys.executable, APP, "daemon"] + argv[2:]
    elif mode == "cli":
        args = [sys.executable, APP] + argv[2:]
    else:  # anything else runs as a batchdl command: docker run IMAGE status
        args = [sys.executable, APP] + argv[1:]
    os.execv(sys.executable, args)


if __name__ == "__main__":
    main(sys.argv)
