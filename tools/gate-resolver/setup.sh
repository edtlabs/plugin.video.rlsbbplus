#!/bin/sh
# One-time setup: check Chrome and Xvfb, then build a venv with the OCR stack.
set -e
cd "$(dirname "$0")"

need() {
  command -v "$1" >/dev/null 2>&1
}

need python3 || { echo "python3 is required" >&2; exit 1; }
need xvfb-run || {
  echo "xvfb-run is required (Debian/Ubuntu: sudo apt install xvfb)" >&2
  exit 1
}
if [ -z "$GATE_CHROME_BINARY" ]; then
  for browser in google-chrome google-chrome-stable chromium chromium-browser; do
    if command -v "$browser" >/dev/null 2>&1; then
      GATE_CHROME_BINARY=$(command -v "$browser")
      break
    fi
  done
fi
if [ -z "$GATE_CHROME_BINARY" ]; then
  echo "Chrome or Chromium is required; install google-chrome," >&2
  echo "or set GATE_CHROME_BINARY to its path" >&2
  exit 1
fi
if [ ! -x "$GATE_CHROME_BINARY" ]; then
  echo "GATE_CHROME_BINARY is not executable: $GATE_CHROME_BINARY" >&2
  exit 1
fi
echo "using Chrome: $GATE_CHROME_BINARY"

python3 -m venv --system-site-packages .venv
.venv/bin/pip install --upgrade pip >/dev/null
.venv/bin/pip install -r requirements.txt
.venv/bin/python - <<'PY'
import cv2
import ddddocr
import requests
import selenium
from PIL import Image  # noqa: F401 - checked, not used here
print("imports ok")
PY
echo "ready: ./run.sh  (it prints the URL to set in RLSBB+)"
