#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == "--unlock" || "${1:-}" == "--toggle-lock" ]]; then
    if pkill -USR1 -f "desktop/main.py"; then
        echo "Toggled MiniLyric Desktop click-through lock."
    else
        echo "MiniLyric Desktop is not running." >&2
        exit 1
    fi
    exit 0
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${DISPLAY:-}" && "${1:-}" != "--wayland" ]]; then
    export GDK_BACKEND=x11
fi
exec python3 "$SCRIPT_DIR/main.py" "$@"
