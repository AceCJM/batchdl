#!/bin/sh
# Install batchdl for the current user and run its daemon as a systemd user service.
#   ./install.sh            install or upgrade
#   ./install.sh --uninstall remove the program and service (keeps settings and history)
set -eu

APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/batchdl/app"
BIN_DIR="$HOME/.local/bin"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

if [ "$(id -u)" = "0" ]; then
    echo "Run this as the user who will download (not root). It asks for sudo once if needed."
    exit 1
fi

if [ "${1:-}" = "--uninstall" ]; then
    systemctl --user disable --now batchdl.service 2>/dev/null || true
    rm -f "$UNIT_DIR/batchdl.service" "$BIN_DIR/batchdl"
    rm -rf "$APP_DIR"
    systemctl --user daemon-reload 2>/dev/null || true
    echo "batchdl removed. Settings and history remain in ~/.config/batchdl and ~/.local/share/batchdl."
    exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is required:  sudo apt install python3"
    exit 1
fi
python3 - <<'EOF' || { echo "batchdl needs Python 3.9+ with curses and sqlite3:  sudo apt install python3"; exit 1; }
import curses, sqlite3, sys
assert sys.version_info >= (3, 9)
EOF
if ! command -v nano >/dev/null 2>&1 && ! command -v vim >/dev/null 2>&1 && ! command -v vi >/dev/null 2>&1; then
    echo "Note: no nano or vim found. Install one:  sudo apt install nano"
fi

echo "Installing to $APP_DIR"
mkdir -p "$APP_DIR" "$BIN_DIR" "$UNIT_DIR"
rm -rf "$APP_DIR/batchdl"
cp -r "$SRC_DIR/batchdl" "$APP_DIR/"
cp "$SRC_DIR/batchdl.py" "$APP_DIR/"
find "$APP_DIR" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

cat > "$BIN_DIR/batchdl" <<EOF
#!/bin/sh
exec python3 "$APP_DIR/batchdl.py" "\$@"
EOF
chmod 755 "$BIN_DIR/batchdl"

sed "s#@APP_DIR@#$APP_DIR#g" "$SRC_DIR/batchdl.service" > "$UNIT_DIR/batchdl.service"

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    systemctl --user daemon-reload
    systemctl --user enable batchdl.service >/dev/null
    systemctl --user restart batchdl.service
    echo "Daemon running as systemd user service 'batchdl'."
    if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" != "yes" ]; then
        echo "Enabling 'linger' so downloads keep going after you log out and start at boot."
        if sudo -n loginctl enable-linger "$USER" 2>/dev/null; then
            echo "Linger enabled."
        elif [ -t 0 ] && [ -t 1 ] && echo "This needs sudo once:" && sudo loginctl enable-linger "$USER"; then
            echo "Linger enabled."
        else
            echo "Could not enable linger. Run this once:  sudo loginctl enable-linger $USER"
            echo "Without it, downloads stop when your last SSH session closes."
        fi
    fi
else
    echo "systemd user session not available; batchdl will start its daemon itself when you run it."
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo
       echo "Add $BIN_DIR to your PATH (then log in again):"
       echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.profile" ;;
esac

echo
echo "Done. Run:  batchdl"
