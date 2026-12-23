#!/bin/sh
set -eu
bundle=$(dirname -- "$(readlink -f -- "$0")")
exec python3 -B "$bundle/app/install_bridge.py" "$@"
