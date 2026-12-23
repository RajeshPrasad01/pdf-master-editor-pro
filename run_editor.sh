#!/usr/bin/env bash
cd "$(dirname "$0")"
echo "=================================================="
echo "         Starting PDF Master Editor Pro...        "
echo "=================================================="
echo ""
echo "Server running at: http://localhost:8000"
echo "Press Ctrl+C to stop the server."
echo ""
python3 server.py
