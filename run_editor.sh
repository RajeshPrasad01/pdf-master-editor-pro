#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PY_BIN="./venv/bin/python"
if [[ ! -x "$PY_BIN" ]]; then
  PY_BIN="python3"
fi
echo "=================================================="
echo "     Starting PDF Master Editor Pro (v0.2)...     "
echo "=================================================="
echo "License: GNU AGPL-3.0 (see LICENSE, NOTICE & THIRD_PARTY_LICENSES.md)."
echo "Server running at: http://127.0.0.1:8000"
echo "Press Ctrl+C to stop the server."
exec "$PY_BIN" server.py "$@"
