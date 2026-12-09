#!/usr/bin/env bash
# Linux (Debian/Ubuntu): create .venv, install the scraper and the Camoufox browser.
# System libraries for Camoufox need root: run with sudo or as root to install them.
set -euo pipefail
cd "$(dirname "$0")"

if [[ $EUID -eq 0 ]] && command -v apt-get >/dev/null; then
  asound=libasound2
  apt-cache show libasound2t64 >/dev/null 2>&1 && asound=libasound2t64
  apt-get update -qq
  apt-get install -y -qq python3-venv libgtk-3-0 libx11-xcb1 libdbus-glib-1-2 libxt6 \
    "$asound" libxtst6 libpci3 fonts-liberation >/dev/null
fi

python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e .
.venv/bin/python -m camoufox fetch
echo "Done. Start with ./run_scraper.sh (interactive) or ./run_scraper.sh --help"
