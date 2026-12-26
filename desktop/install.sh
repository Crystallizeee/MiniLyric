#!/usr/bin/env bash
# Pasang MiniLyric Desktop untuk user ini saja (tanpa sudo).
#   bash install.sh              pasang atau update
#   bash install.sh --uninstall  hapus (setting dan cache lirik tetap disimpan)
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APP="$DATA/minilyric/desktop"   # run.sh --unlock mencari proses "desktop/main.py"
ENTRY="$DATA/applications/minilyric.desktop"

if [[ "${1:-}" == "--uninstall" ]]; then
    pkill -f "$APP/main.py" 2>/dev/null || true
    rm -rf "$DATA/minilyric"
    rm -f "$ENTRY"
    echo "MiniLyric sudah dihapus."
    exit 0
fi

check='import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk; import dbus, requests'
if ! python3 -c "$check" >/dev/null 2>&1; then
    echo "Ada dependency yang belum terpasang. Jalankan perintah ini, lalu ulangi install.sh:" >&2
    if command -v pacman >/dev/null; then
        echo "  sudo pacman -S --needed python-gobject gtk3 python-dbus python-requests python-pillow gtk-layer-shell" >&2
    elif command -v dnf >/dev/null; then
        echo "  sudo dnf install python3-gobject gtk3 python3-dbus python3-requests python3-pillow gtk-layer-shell" >&2
    elif command -v apt-get >/dev/null; then
        echo "  sudo apt install python3-gi gir1.2-gtk-3.0 python3-dbus python3-requests python3-pil gir1.2-gtklayershell-0.1" >&2
    else
        echo "  pasang PyGObject, GTK 3, dbus-python, dan requests lewat package manager distro kamu" >&2
    fi
    exit 1
fi
python3 -c 'import PIL' >/dev/null 2>&1 || echo "Catatan: Pillow belum ada, tombol Share belum bisa dipakai."

mkdir -p "$APP/main" "$(dirname "$ENTRY")"
cp "$SRC"/main.py "$SRC"/auto_sync.py "$SRC"/lrc_parser.py "$SRC"/lyrics_service.py \
   "$SRC"/mpris_watcher.py "$SRC"/run.sh "$APP/"
cp "$SRC"/main/__init__.py "$APP/main/"
chmod +x "$APP/run.sh"

cat > "$ENTRY" <<EOF
[Desktop Entry]
Type=Application
Name=MiniLyric
Comment=Lirik melayang yang ikut lagu kamu
Exec="$APP/run.sh" --tray
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Audio;
Actions=ToggleLock;

[Desktop Action ToggleLock]
Name=Kunci / buka kunci widget
Exec="$APP/run.sh" --toggle-lock
EOF

echo "Beres. Cari 'MiniLyric' di menu aplikasi."
echo "Widget kekunci? Klik kanan ikon MiniLyric di menu/dock, pilih 'Kunci / buka kunci widget',"
echo "atau jalankan: \"$APP/run.sh\" --unlock"
