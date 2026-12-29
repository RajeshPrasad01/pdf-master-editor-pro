#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

NO_SUDO=0
for arg in "$@"; do
  if [[ "$arg" = "--no-sudo" ]]; then
    NO_SUDO=1
  fi
done

SUDO=""
if [[ "$(id -u)" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
fi

echo "========================================================"
echo "   PDF Master Editor Pro (v0.2) - Ubuntu/Debian Setup"
echo "========================================================"

APT_PACKAGES=(
  python3 python3-venv python3-pip
  tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin qpdf
  fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea
  fonts-dejavu-core fonts-noto-core fonts-lohit-deva
  libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev
)

# Optional OS packages (Tesseract OCR, QPDF linearization, fonts, OpenCV libs)
if [[ "$NO_SUDO" -eq 1 ]]; then
  echo "[1/5] Skipping apt packages (--no-sudo mode). Local venv install only; no system service installed."
elif command -v apt-get >/dev/null 2>&1 && ( [[ "$(id -u)" -eq 0 ]] || ( [[ -n "$SUDO" ]] && $SUDO -n true 2>/dev/null ) ); then
  echo "[1/5] Installing OS packages (Tesseract OCR, QPDF, fonts, OpenCV libs)..."
  $SUDO apt-get update -qq
  $SUDO apt-get install -y --no-install-recommends "${APT_PACKAGES[@]}"
  $SUDO fc-cache -fv >/dev/null 2>&1 || true
elif command -v apt-get >/dev/null 2>&1 && [[ -n "$SUDO" ]]; then
  echo "[1/5] Requesting sudo to install OCR/QPDF/fonts (or re-run with --no-sudo for non-admin local run)..."
  if $SUDO apt-get update -qq && $SUDO apt-get install -y --no-install-recommends "${APT_PACKAGES[@]}"; then
    $SUDO fc-cache -fv >/dev/null 2>&1 || true
  else
    echo "[WARN] apt-get skipped. Continuing in non-admin local mode."
  fi
else
  echo "[1/5] Continuing in standard user mode (no admin privileges required)."
fi

# Verify Python 3.10+ and venv support
if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 is not installed. Install Python 3.10+ (e.g. sudo apt install python3 python3-venv) and re-run." >&2
  exit 1
fi
python3 -c "import sys; assert sys.version_info >= (3, 10), f'Need Python 3.10+, found {sys.version}'"
echo "[2/5] Python $(python3 --version) verified."

if ! python3 -m venv --help >/dev/null 2>&1; then
  echo "[ERROR] Python's 'venv' module is missing. Install it with: sudo apt-get install -y python3-venv" >&2
  exit 1
fi

# Create venv & install Python dependencies (prefer prebuilt wheels for fast, compiler-free setup)
if [[ ! -x "venv/bin/python" ]]; then
  echo "[3/5] Creating Python virtual environment (./venv)..."
  python3 -m venv venv
else
  echo "[3/5] Reusing existing ./venv..."
fi
./venv/bin/python -m pip install --upgrade pip --quiet || true
./venv/bin/python -m pip install --prefer-binary -r requirements.txt

# Prepare runtime directories
echo "[4/5] Creating runtime directories (fonts_cache, logs, temp_compression, streaming_sessions)..."
mkdir -p fonts_cache logs temp_compression streaming_sessions
chmod 755 fonts_cache logs temp_compression streaming_sessions

# Verify ALL v0.2 third-party packages and runtime modules
echo "[5/5] Verifying installed Python packages, v0.2 modules & optional CLIs..."
./venv/bin/python -c "import pymupdf, PIL, openpyxl, docx, pptx, numpy, cv2, pyhanko, pyhanko_certvalidator, cryptography, asn1crypto, certifi, server, streaming_store, streaming_routes, pdf_sanitizer, job_sandbox, commercial_features, office_suite_engine, layout_container_engine, compress_pdf, cert_signing, print_engine, doc_properties; print('CORE_V02_MODULES_OK')"
tesseract --version 2>/dev/null | head -n 1 || echo "  [INFO] Optional Tesseract CLI not found (install tesseract-ocr for offline OCR)."
qpdf --version 2>/dev/null | head -n 1 || echo "  [INFO] Optional QPDF CLI not found (install qpdf for Fast Web View linearization)."

echo ""
echo "Setup complete! (Runs directly in user mode — does NOT install systemd services.)"
echo "License: GNU AGPL-3.0 (see LICENSE, NOTICE & THIRD_PARTY_LICENSES.md)."
echo "By using this application, you agree to abide by GNU AGPL-3.0 and respective third-party vendor licenses."
echo "For multi-worker systemd + Nginx deployment, see deploy/setup_ubuntu_service.sh (requires sudo)."
echo "Next steps:"
echo "  1. (Optional) Download open-source fonts (prompts [Y/N] for third-party font licenses):"
echo "     ./venv/bin/python download_free_fonts.py"
echo "  2. Launch PDF Master Editor Pro:"
echo "     ./run_editor.sh --no-browser"
echo "  3. Open http://127.0.0.1:8000 in your browser."
