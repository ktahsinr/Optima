#!/bin/bash
# Smart Desktop Optimizer (CSE323) - installer.
# Run it as your normal user (NOT with sudo):   bash ~/Downloads/install_sdo.sh
# It asks for your password once (for apt and to add the 'sdo' command).
set -e
if [ "$(id -u)" = 0 ]; then
    echo "Please run this WITHOUT sudo:  bash $0"
    exit 1
fi
DEST="$HOME/sdo"
echo "== Smart Desktop Optimizer installer =="

if [ -z "$SDO_SKIP_APT" ]; then
    echo "-- Installing tools (python3-rich, python3-matplotlib, bpftrace). This can take a few minutes..."
    sudo apt-get update -q
    sudo apt-get install -y -q python3-rich python3-matplotlib bpftrace
fi

echo "-- Unpacking the code into $DEST"
mkdir -p "$DEST"
sed -n '/^__PAYLOAD_BELOW__$/,$p' "$0" | tail -n +2 | base64 -d | tar -xz -C "$DEST"
chmod +x "$DEST/bin/sdo"

if [ -z "$SDO_SKIP_APT" ]; then
    echo "-- Adding the 'sdo' command"
    sudo ln -sf "$DEST/bin/sdo" /usr/local/bin/sdo
fi

echo "-- Installing the GNOME extension 'SDO Focus Reporter'"
EXT="$HOME/.local/share/gnome-shell/extensions/sdo-focus@cse323.local"
mkdir -p "$EXT"
cp "$DEST/extension/sdo-focus@cse323.local/"* "$EXT/"
if command -v gsettings >/dev/null && gsettings list-schemas | grep -qx org.gnome.shell; then
    gsettings set org.gnome.shell disable-user-extensions false || true
    gsettings set org.gnome.shell disable-extension-version-validation true 2>/dev/null || true
    CUR="$(gsettings get org.gnome.shell enabled-extensions || echo "[]")"
    NEW="$(python3 -c '
import ast, sys
s = sys.argv[1].replace("@as ", "")
cur = ast.literal_eval(s) if s.strip() else []
uuid = "sdo-focus@cse323.local"
if uuid not in cur:
    cur.append(uuid)
print(str(list(cur)))' "$CUR")"
    gsettings set org.gnome.shell enabled-extensions "$NEW"
    gnome-extensions enable sdo-focus@cse323.local 2>/dev/null || true
else
    echo "   (GNOME settings not found: enable the extension later with: gnome-extensions enable sdo-focus@cse323.local)"
fi

if [ ! -d "$DEST/.git" ] && command -v git >/dev/null; then
    git -C "$DEST" init -q && echo "results/" > "$DEST/.gitignore" || true
fi

cat <<'MSG'

== Done! ==
IMPORTANT: log out and log in again once, so GNOME loads the extension.
(Top-right corner of the screen -> power icon -> Log Out, then log back in.)

After logging in again, open Terminal and run:
    sdo doctor
Every line should say [ OK ] except "daemon running" (you start that next).
MSG
exit 0
__PAYLOAD_BELOW__
