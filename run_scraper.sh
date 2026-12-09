#!/usr/bin/env bash
# Linux: run the scraper from .venv. Without arguments interactive, see --help.
# Relative paths (--output-dir, --cache-dir) refer to the current directory.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
exec "$here/.venv/bin/python" "$here/main.py" "$@"
