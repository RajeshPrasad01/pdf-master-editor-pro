#!/usr/bin/env bash
# Production Multi-Worker Service + Nginx Setup for Ubuntu/Debian (requires sudo)
set -euo pipefail

APP_DIR="${PDFEDITOR_APP_DIR:-/opt/pdfeditor}"
SESSIONS_DIR="/var/lib/pdfeditor/sessions"
AUDIT_DIR="/var/lib/pdfeditor/sessions/_audit_events"
LOGS_DIR="/var/log/pdfeditor"
SECRET_DIR="/etc/pdfeditor"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this production service installer with sudo: sudo $0"
  exit 1
fi

if [[ ! -f "$APP_DIR/server.py" ]] || [[ ! -f "$APP_DIR/requirements.txt" ]]; then
  echo "[ERROR] Expected PDF Master Editor Pro files inside $APP_DIR (missing server.py or requirements.txt)." >&2
  echo "        Set PDFEDITOR_APP_DIR=/path/to/repo or copy the repository to /opt/pdfeditor first." >&2
  exit 1
fi

id -u pdfeditor >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin pdfeditor

apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  python3 python3-venv python3-pip \
  nginx qpdf tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
  fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
  fonts-dejavu-core fonts-noto-core fonts-lohit-deva \
  libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev
fc-cache -fv >/dev/null 2>&1 || true

# Create or sync production virtual environment & verify all v0.2 modules
if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then
  python3 -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/python" -m pip install --upgrade pip --quiet || true
"$APP_DIR/venv/bin/python" -m pip install --prefer-binary -r "$APP_DIR/requirements.txt"
"$APP_DIR/venv/bin/python" -c "import pymupdf, PIL, openpyxl, docx, pptx, numpy, cv2, pyhanko, cryptography, asn1crypto, certifi; print('PROD_DEPS_OK')"

mkdir -p "$SESSIONS_DIR" "$AUDIT_DIR" "$LOGS_DIR" "$SECRET_DIR" "$APP_DIR/temp_compression" "$APP_DIR/fonts_cache"
chown -R pdfeditor:www-data "$SESSIONS_DIR" "$LOGS_DIR" "$APP_DIR/temp_compression" "$APP_DIR/fonts_cache"
chmod 2750 "$SESSIONS_DIR"
chmod 700 "$AUDIT_DIR" "$LOGS_DIR" "$APP_DIR/temp_compression" "$APP_DIR/fonts_cache"

if [[ ! -f "$SECRET_DIR/session.env" ]]; then
  SECRET_HEX=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  printf 'PDFEDITOR_SESSION_SECRET=%s\n' "$SECRET_HEX" > "$SECRET_DIR/session.env"
  chown root:www-data "$SECRET_DIR/session.env"
  chmod 640 "$SECRET_DIR/session.env"
fi

sed "s|/opt/pdfeditor|$APP_DIR|g" "$APP_DIR/deploy/pdfeditor@.service" > /etc/systemd/system/pdfeditor@.service
cp "$APP_DIR/deploy/nginx_pdfeditor_upstream.conf" /etc/nginx/conf.d/pdfeditor_upstream.conf
cp "$APP_DIR/deploy/nginx_pdfeditor_locations.conf" /etc/nginx/snippets/pdfeditor_locations.conf

systemctl daemon-reload
for port in 8001 8002 8003 8004; do
  systemctl enable "pdfeditor@${port}"
  systemctl restart "pdfeditor@${port}"
done

nginx -t && systemctl reload nginx
echo "Production workers (8001..8004) and Nginx /pdf/ proxy are running."
echo "Make sure your active Nginx server {} block contains: include snippets/pdfeditor_locations.conf;"
echo "License: GNU AGPL-3.0 (see LICENSE, NOTICE & THIRD_PARTY_LICENSES.md)."
