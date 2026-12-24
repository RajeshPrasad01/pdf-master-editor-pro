# Troubleshooting & Recovery Guide (`v0.1`)

Quick fixes for the most common installation, Docker, Nginx, and runtime issues on Windows and Ubuntu/Linux.

---

## 1. OCR Issues ("OCR is not available" or 0 text extracted)

### Ubuntu / Debian
```bash
sudo apt update
sudo apt install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin
tesseract --version && tesseract --list-langs
```
Restart the service after installing: `sudo systemctl restart 'pdfeditor@*'`.

### Windows
Install [UB-Mannheim Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) (tick Hindi `hin` if needed), add `C:\Program Files\Tesseract-OCR` (or `%LOCALAPPDATA%\Tesseract-OCR` without Admin) to `PATH`, and restart your terminal.

---

## 2. Missing Fonts / Font Fallback Warnings

1. Run the local open-source font bank downloader once (enter `Y` when prompted to accept third-party font licensing terms):
   ```bash
   python download_free_fonts.py
   ```
2. On Ubuntu, install metric-compatible system fonts and rebuild cache:
   ```bash
   sudo apt install -y fontconfig fonts-liberation fonts-crosextra-carlito \
     fonts-crosextra-caladea fonts-dejavu-core fonts-noto-core fonts-lohit-deva
   sudo fc-cache -fv
   ```
3. Confirm `fonts_cache/` is writable: `chmod 755 fonts_cache`.

---

## 3. Port 8000 Already in Use

- **Linux / macOS:** `PDFEDITOR_PORT=8085 ./venv/bin/python server.py --no-browser`
- **Windows PowerShell:** `$env:PDFEDITOR_PORT=8085; .\.venv\Scripts\python.exe server.py`
- **Docker:** `docker run -d -p 8085:8000 ghcr.io/rajeshprasad01/pdf-master-editor-pro:v0.1.0`

---

## 4. `HTTP 504 Gateway Time-out` on Large PDF Compression or Word Export

- Verify Nginx uses the latest `deploy/nginx_pdfeditor_locations.conf` so `compress`, `compress-probe`, `export-docx`, `export-xlsx`, `ocr-pdf`, and `enhance-pdf` all receive `proxy_read_timeout 300s;`.
- Reload Nginx after updating:
  ```bash
  sudo nginx -t && sudo systemctl reload nginx
  ```
- In `v0.1` (`v0.1.0`), both `export_to_docx` and `compress_pdf` include XRef caching, smart pre-filters, and a 45-second search budget so even 170+ page PDFs finish well below Nginx timeouts.

---

## 5. `HTTP 429 Too Many Requests` Behind Nginx

- `v0.1` batches browser telemetry logs into a single `/api/log` request with automatic backoff and silences repetitive PDF.js font warnings.
- If you upgraded from an earlier build, hard-refresh the browser (`Ctrl+Shift+R` / clear mobile site cache) so the latest `js/app.js` loads.

---

## 6. `HTTP 401` / Incomplete Audit Ledger Across Multiple Workers (`8001–8004`)

1. Make sure all workers share the same HMAC secret via `EnvironmentFile=-/etc/pdfeditor/session.env` (`PDFEDITOR_SESSION_SECRET=<64-hex-chars>`).
2. Make sure all workers share the same `PDFEDITOR_TEMP_DIR` (used for the metadata-only cross-worker `_events.jsonl` audit ledger, zero PDF bytes).
3. Verify `deploy/nginx_pdfeditor_locations.conf` forwards `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Session-Id`, `X-Session-Token`, and `X-User-Name`.

---

## 7. Mobile Layout Looks Stale After Update

Mobile Chrome/Safari aggressively caches CSS/JS. Clear site cache for your server URL (or open an incognito tab) so `?v=1.0.92` assets load cleanly.

---

## 8. Logs & Diagnostics

- **Application logs:** `logs/pdf_editor_log_DD_MM_YYYY.txt`
- **HTTP server logs:** `logs/server_log_DD_MM_YYYY.txt`
- **Docker logs:** `docker logs -f pdfeditor`
- **Ubuntu systemd journal:** `sudo journalctl -u pdfeditor@8001 -n 50 --no-pager`

---

## 9. Installing Without Admin / `sudo` Access

- **Windows:** Run `powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1` and `.\.venv\Scripts\python.exe download_free_fonts.py`. Windows built-in English OCR works without Admin.
- **Ubuntu:** Run `./setup_ubuntu.sh --no-sudo`, then `./venv/bin/python download_free_fonts.py`, and launch on any unprivileged port (`8000` / `8085`).
