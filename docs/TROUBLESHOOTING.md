# Troubleshooting & Recovery Guide

This guide covers the most common setup and runtime issues on Windows and Ubuntu/Linux, along with exact steps to fix them.

---

## 1. OCR Issues ("OCR is not available" or 0 text extracted)

### Ubuntu / Debian
```bash
# Install Tesseract engine + English and Hindi language packs
sudo apt update
sudo apt install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin

# Verify installation and languages
tesseract --version
tesseract --list-langs
```
Restart the server (`sudo systemctl restart 'pdfeditor@*'`) after installing.

### Windows
1. Download and install Tesseract from [UB-Mannheim Tesseract](https://github.com/UB-Mannheim/tesseract/wiki).
2. During setup, tick **Additional language data** if you need Hindi (`hin`).
3. Add `C:\Program Files\Tesseract-OCR` to your Windows **System PATH** environment variable.
4. Open a fresh terminal and check `tesseract --version`.

---

## 2. Missing Fonts / Font Fallback Warnings

- **Symptom:** Opening a PDF warns that a font is unavailable, or edited text looks slightly different from surrounding text.
- **Fix:**
  1. Run the local open-source font bank downloader once:
     ```bash
     python download_free_fonts.py
     ```
  2. On Ubuntu, install standard metric-compatible fonts and refresh the font cache:
     ```bash
     sudo apt install -y fontconfig fonts-liberation fonts-crosextra-carlito \
       fonts-crosextra-caladea fonts-dejavu-core fonts-noto-core fonts-lohit-deva
     sudo fc-cache -fv
     ```
  3. Ensure `fonts_cache/` is writable by the user running `server.py`:
     ```bash
     chmod 755 fonts_cache
     ```
  4. Note: Proprietary commercial fonts (like paid Adobe/Monotype fonts) cannot be legally downloaded for free — the editor automatically caches that status and picks the closest metric-compatible local font (e.g., Carlito for Calibri, Liberation Sans for Arial).

---

## 3. Port 8000 Already in Use (`Address already in use`)

Start the server on any free port using the `PDFEDITOR_PORT` environment variable:
- **Linux / macOS:**
  ```bash
  PDFEDITOR_PORT=8085 ./venv/bin/python server.py --no-browser
  ```
- **Windows PowerShell:**
  ```powershell
  $env:PDFEDITOR_PORT=8085
  .\.venv\Scripts\python.exe server.py
  ```

---

## 4. NumPy / OpenCV / Pillow Import Errors on Ubuntu or ARM (Raspberry Pi)

- **Symptom:** `ImportError: libGL.so.1`, `numpy.dtype size changed`, or `broken data stream when writing image file`.
- **Fix:**
  ```bash
  sudo apt install -y libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev
  ./venv/bin/pip install --upgrade --force-reinstall -r requirements.txt
  ```
  Always use `opencv-python-headless` (as listed in `requirements.txt`), **not** full `opencv-python`, on headless Ubuntu servers.

---

## 5. `HTTP 401 Unauthorized` or `HTTP 403 Forbidden` on API Calls

- **When running directly (`localhost:8000`):** Refresh the browser page (`Ctrl+Shift+R`) so a fresh session token is initialized via `/api/session/init`.
- **When running behind Nginx with multiple workers (`8001–8004`):**
  1. Ensure all workers share the **same** HMAC secret via `EnvironmentFile=-/etc/pdfeditor/session.env` (`PDFEDITOR_SESSION_SECRET=<64-hex-chars>`). Without a shared secret, Worker 2 rejects tokens signed by Worker 1!
  2. Verify `deploy/nginx_pdfeditor_locations.conf` forwards `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Session-Id`, and `X-Session-Token`.
  3. Reload Nginx: `sudo nginx -t && sudo systemctl reload nginx`.

---

## 6. `HTTP 502 Bad Gateway` or `HTTP 504 Gateway Timeout` on Large PDFs

- **502 Bad Gateway:** Check that backend workers are running and listening on the expected ports:
  ```bash
  sudo systemctl status 'pdfeditor@*'
  sudo ss -tlnp | grep -E '8000|8001|8002|8003|8004'
  ```
- **504 Timeout (very large 150+ page PDFs during OCR or Enhance Quality):** Increase Nginx `proxy_read_timeout` to `300s` (already configured in `deploy/nginx_pdfeditor_locations.conf`) and run OCR/Enhance on specific page ranges (e.g., `1-20`) rather than all 200 pages at once on low-RAM hardware.

---

## 7. Permission Denied Writing to `logs/` or `temp_compression/`

```bash
mkdir -p logs temp_compression fonts_cache
chmod 755 logs temp_compression fonts_cache
# If using a systemd service user named 'pdfeditor':
sudo chown -R pdfeditor:pdfeditor logs temp_compression fonts_cache
```

---

## 8. Where Are Log Files Stored?

- **Default (Windows & Ubuntu):** Inside `./logs/` in the application directory:
  - `logs/pdf_editor_log_DD_MM_YYYY.txt` — application events, edits, warnings, and errors
  - `logs/server_log_DD_MM_YYYY.txt` — HTTP access logs and heartbeats
- **Custom path:** Set `PDFEDITOR_LOGS_DIR=/your/custom/logs/path` in your environment or systemd service file.
- **Systemd journal (Ubuntu service):**
  ```bash
  sudo journalctl -u pdfeditor@8001 -n 50 --no-pager
  ```

---

## 9. Browser UI Looks Broken or Old Version Loads After Pull/Update

Hard-refresh your browser (`Ctrl+Shift+R` on Windows/Linux, `Cmd+Shift+R` on macOS) or open an Incognito/Private window to confirm no stale cached JavaScript is being served.

---

## 10. Installing Without Admin / `sudo` Access (Corporate or Shared Machines)

You do **not** need Administrator or `sudo` privileges to run PDF Master Editor Pro:

- **Windows (Standard User):** Install Python per-user (from python.org or Microsoft Store), then run `powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1` and `.\.venv\Scripts\python.exe download_free_fonts.py`. Windows built-in English OCR also works without Admin. For offline Hindi OCR without Admin, install Tesseract into `%LOCALAPPDATA%\Tesseract-OCR` and add it to your **User** `PATH`.
- **Ubuntu / Linux (Standard User):** Run `./setup_ubuntu.sh --no-sudo` (skips `sudo apt-get` cleanly), then run `./venv/bin/python download_free_fonts.py` to populate `./fonts_cache/` with 120+ English & Hindi fonts locally. Start on any non-privileged port (`8000`, `8085`, etc.) using `./venv/bin/python server.py --no-browser`. Only system-wide Tesseract OCR or port-80 Nginx/systemd services require `sudo`.
