#!/bin/bash
# Run the whole exam loop in a network namespace where only loopback exists. No root needed.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --locked --quiet
exec unshare --user --map-root-user --net bash -c \
  'ip link set lo up && exec .venv/bin/python scripts/e2e.py --require-offline'
