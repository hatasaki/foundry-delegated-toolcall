#!/usr/bin/env sh
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
if [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  exec "$ROOT_DIR/.venv/bin/python" "$SCRIPT_DIR/package_function.py"
elif command -v python3 >/dev/null 2>&1; then
  exec python3 "$SCRIPT_DIR/package_function.py"
elif command -v python >/dev/null 2>&1; then
  exec python "$SCRIPT_DIR/package_function.py"
else
  echo "Python 3 with pip is required." >&2
  exit 1
fi