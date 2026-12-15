#!/bin/sh
# Start the RLSBB+ gate resolver under a virtual display.
# It listens on this host's Tailscale address when it has one, else on the LAN
# address. Pass --bind <address> to choose one yourself.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "run ./setup.sh first" >&2
  exit 1
fi
if ! command -v xvfb-run >/dev/null 2>&1; then
  echo "xvfb-run is missing (Debian/Ubuntu: sudo apt install xvfb)" >&2
  exit 1
fi
if [ -z "$GATE_CHROME_BINARY" ]; then
  for browser in google-chrome google-chrome-stable chromium chromium-browser; do
    if command -v "$browser" >/dev/null 2>&1; then
      GATE_CHROME_BINARY=$(command -v "$browser")
      break
    fi
  done
fi
if [ -z "$GATE_CHROME_BINARY" ]; then
  echo "Chrome not found; install google-chrome or set GATE_CHROME_BINARY" >&2
  exit 1
fi
if [ ! -x "$GATE_CHROME_BINARY" ]; then
  echo "GATE_CHROME_BINARY is not executable: $GATE_CHROME_BINARY" >&2
  exit 1
fi
export GATE_CHROME_BINARY
# The values the box was tested with. A cold browser attempt can still exceed
# the add-on's 20 s resolver timeout; the periodic warm-up is what normally
# keeps the gate on the fast path.
export GATE_BROWSER_WAIT="${GATE_BROWSER_WAIT:-90}"
export GATE_WARM_CHECK="${GATE_WARM_CHECK:-300}"
export GATE_WARM_AFTER="${GATE_WARM_AFTER:-1200}"
exec xvfb-run -a .venv/bin/python resolver.py "$@"
