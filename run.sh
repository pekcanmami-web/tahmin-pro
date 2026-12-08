#!/usr/bin/env bash
# Linux / macOS launcher (Windows users: use run.bat)
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
[ -f .env ] || { cp .env.example .env; echo "Created .env - add your API key(s), then run again."; exit 0; }
python tahmin_pro.py
