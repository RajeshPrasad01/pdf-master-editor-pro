#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

NO_SUDO=0
for arg in "$@"; do
  if [ "$arg" = "--no-sudo" ]; then
    NO_SUDO=1
  fi
done

echo "========================================================"
echo "   PDF Master Editor Pro (v0.1) - Ubuntu/Debian Setup"
echo "========================================================"

# 1. Install OS packages when sudo is available (skip cleanly if --no-sudo or non-admin)
if [ "$NO_SUDO" -eq 1 ]; then
  echo "[1/5] Skipping system apt packages (--no-sudo mode). Using local venv + fonts_cache."
elif command -v apt-get >/dev/null 2>&1 && command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null || [ "$(id -u)" -eq 0 ]; then
  echo "[1/5] Installing system packages, OCR engines, and fonts..."
  sudo apt-get update -qq
  sudo apt-get install -y \
    python3 python3-venv python3-pip \
    tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
    fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    fonts-dejavu-core fonts-noto-core fonts-lohit-deva \
    libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev
  sudo fc-cache -fv >/dev/null 2>&1 || true
elif command -v apt-get >/dev/null 2>&1 && command -v sudo >/dev/null 2>&1; then
  echo "[1/5] Installing system packages via sudo (or re-run with --no-sudo if you don't have admin access)..."
  if sudo apt-get update -qq && sudo apt-get install -y \
    python3 python3-venv python3-pip \
    tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
    fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    fonts-dejavu-core fonts-noto-core fonts-lohit-deva \
    libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev; then
    sudo fc-cache -fv >/dev/null 2>&1 || true
  else
    echo "[WARN] sudo apt-get skipped/declined. Continuing in standard user mode (run download_free_fonts.py for local fonts)."
  fi
else
  echo "[1/5] No apt-get/sudo detected. Continuing in standard user mode (no admin needed)."
fi

# 2. Verify Python 3.10+
python3 -c "import sys; assert sys.version_info >= (3, 10), f'Need Python 3.10+, found {sys.version}'"
echo "[2/5] Python $(python3 --version) verified."

# 3. Create venv & install Python dependencies
if [ ! -x "venv/bin/python" ]; then
  echo "[3/5] Creating Python virtual environment (./venv)..."
  python3 -m venv venv
fi
./venv/bin/pip install --upgrade pip --quiet
./venv/bin/pip install -r requirements.txt

# 4. Prepare writable runtime folders
echo "[4/5] Creating runtime directories (fonts_cache, logs, temp_compression)..."
mkdir -p fonts_cache logs temp_compression
chmod 755 fonts_cache logs temp_compression

# 5. Self-check
echo "[5/5] Verifying Python modules & Tesseract OCR..."
./venv/bin/python -c "import pymupdf, PIL, openpyxl, numpy, cv2, server, commercial_features; print('CORE_MODULES_OK')"
tesseract --version | head -n 1 || true

echo ""
echo "Setup complete!"
echo "License: GNU AGPL-3.0 (see LICENSE, NOTICE & THIRD_PARTY_LICENSES.md)."
echo "Next steps:"
echo "  1. (Recommended) Download local open-source fonts (prompts [Y/N] for third-party font terms):"
echo "     ./venv/bin/python download_free_fonts.py"
echo "  2. Start PDF Master Editor Pro:"
echo "     ./venv/bin/python server.py --no-browser"
echo "  3. Open http://127.0.0.1:8000 in your browser."
