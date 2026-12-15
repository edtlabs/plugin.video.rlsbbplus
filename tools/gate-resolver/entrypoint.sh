#!/bin/sh
# Start a virtual display, then the resolver. xvfb-run hangs in this container
# before it starts the command, so start Xvfb directly instead.
set -e

Xvfb :99 -screen 0 1440x1000x24 -ac -nolisten tcp &
export DISPLAY=:99
sleep 1

exec python /app/resolver.py "$@"
