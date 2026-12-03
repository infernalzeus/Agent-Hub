#!/bin/bash
# ============================================================================
#  Agent Hub - macOS launcher + restart supervisor (the Mac twin of Agent Hub.vbs)
# ----------------------------------------------------------------------------
#  Double-click this in Finder to start Agent Hub. Terminal opens and IS the Hub:
#  close that window (or press Ctrl-C) to stop it.
#    * first run: makes a private Python environment in .venv/ INSIDE this
#      folder (git-ignored) and installs the Hub's one required package
#      (requirements.txt). Nothing is written outside this folder.
#    * opens the Hub in your browser once it is listening.
#    * the header Restart button makes the Hub exit with code 42 and this loop
#      starts it again; the header X (shutdown) exits 0 and the loop ends.
#  Optional things (voices, Whisper, models) are NOT installed here: install
#  them from inside the Hub when you want them.
#
#  Per-machine overrides (git-ignored): "Agent Hub.local.sh" next to this file
#  may set PYTHON=/path/to/python3.x, PORT=8082 or APP_URL=https://your-mac.ts.net
#  Logs: logs/hub_<time>.server.txt (last 5 kept).
# ============================================================================

HUB_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$HUB_DIR" || exit 1

PORT=8081
APP_URL=""
PYTHON=""
[ -f "$HUB_DIR/Agent Hub.local.sh" ] && . "$HUB_DIR/Agent Hub.local.sh"
[ -z "$APP_URL" ] && APP_URL="http://localhost:$PORT"
export HUB_PORT="$PORT"

say_line() { printf '\n[Agent Hub] %s\n' "$1"; }

# --- Already running? Just open it. -----------------------------------------
if nc -z 127.0.0.1 "$PORT" 2>/dev/null; then
    say_line "Already running on port $PORT - opening $APP_URL"
    open "$APP_URL"
    exit 0
fi

# --- Python: the Hub's own environment in .venv/ ----------------------------
VENV="$HUB_DIR/.venv"
if [ ! -x "$VENV/bin/python" ]; then
    if [ -z "$PYTHON" ]; then
        for c in python3.13 python3.12 python3.11 python3.10 python3; do
            if command -v "$c" >/dev/null 2>&1; then PYTHON="$(command -v "$c")"; break; fi
        done
    fi
    if [ -z "$PYTHON" ]; then
        say_line "Python 3 was not found. Install it from https://www.python.org/downloads/macos/ and double-click this file again."
        read -r -p "Press Return to close." _
        exit 1
    fi
    say_line "First run: making the Hub's Python environment in .venv/ (from $PYTHON)"
    "$PYTHON" -m venv "$VENV" || { say_line "Could not make .venv"; read -r -p "Press Return to close." _; exit 1; }
fi
PY="$VENV/bin/python"
if ! "$PY" -c "import aiohttp" >/dev/null 2>&1; then
    say_line "Installing the Hub's required package (requirements.txt) into .venv/"
    "$PY" -m pip install --upgrade pip >/dev/null 2>&1
    "$PY" -m pip install -r "$HUB_DIR/requirements.txt" || { say_line "Install failed - see above"; read -r -p "Press Return to close." _; exit 1; }
fi

# --- Certificates for https downloads ----------------------------------------
# Python from python.org on a Mac ships without trusted certificates until its "Install Certificates" step is run, so every
# https download from the Hub (hand tracking, OpenCode, models, weather) failed. certifi, inside .venv/, carries them.
if ! "$PY" -c "import ssl,urllib.request; urllib.request.urlopen('https://pypi.org', timeout=10)" >/dev/null 2>&1; then
    "$PY" -c "import certifi" >/dev/null 2>&1 || "$PY" -m pip install --quiet certifi
    CERTS="$("$PY" -m certifi 2>/dev/null)"
    [ -n "$CERTS" ] && export SSL_CERT_FILE="$CERTS"
fi

# --- Logs -------------------------------------------------------------------
mkdir -p "$HUB_DIR/logs"
STAMP="$(date +%Y%m%d_%H%M%S)"
SERVER_OUT="$HUB_DIR/logs/hub_${STAMP}.server.txt"
ls -1t "$HUB_DIR"/logs/hub_*.server.txt 2>/dev/null | tail -n +6 | while read -r old; do rm -f "$old"; done

# --- Open the browser once the server answers (up to ~30 s) ------------------
(
    for _ in $(seq 1 60); do
        if nc -z 127.0.0.1 "$PORT" 2>/dev/null; then open "$APP_URL"; exit 0; fi
        sleep 0.5
    done
) &

# --- Supervisor loop: 42 = restart, anything else = stop ---------------------
say_line "Starting on $APP_URL  (this window is the Hub - close it to stop)"
while true; do
    "$PY" app.py 2>&1 | tee -a "$SERVER_OUT"
    code=${PIPESTATUS[0]}
    [ "$code" = "42" ] || break
    say_line "Restarting..."
done
say_line "Agent Hub stopped (exit code $code)."
