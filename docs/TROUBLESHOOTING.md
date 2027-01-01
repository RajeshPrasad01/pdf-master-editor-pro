# Troubleshooting Guide (v0.2)

This guide covers common installation, large-file streaming (up to 2 GB), OCR, Office conversions, certificate signing, and browser issues for **PDF Master Editor Pro v0.2**.

---

## 1. Installation & Startup Issues

### Python version error or Windows Store stub opens instead of Python
- `setup_windows.ps1` automatically skips Microsoft Store stub aliases (`WindowsApps\python.exe`) and searches for a real Python **3.10+** interpreter (`py -3.12`, `py -3.11`, `py -3.10`, `python`).
- If none is found, install Python 3.10+ from [python.org/downloads](https://www.python.org/downloads/), enable **Add python.exe to PATH**, open a new PowerShell window, and re-run `.\setup_windows.ps1`.

### Windows PowerShell blocks `setup_windows.ps1`
Run with a process-scoped execution bypass (no Administrator rights needed):
```powershell
powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
```

### Ubuntu `setup_ubuntu.sh` says `venv` module is missing or prompts for `sudo`
- Pure user-space installation requires no `sudo`:
  ```bash
  ./setup_ubuntu.sh --no-sudo
  ```
- On minimal Ubuntu cloud images where `python3-venv` is not pre-installed, install it once (`sudo apt-get install -y python3-venv`), then re-run `./setup_ubuntu.sh --no-sudo`.
- `sudo` is only needed for OS `apt` packages (`tesseract-ocr`, `qpdf`, metric fonts, OpenCV libs) or installing multi-worker `systemd` services + Nginx via `sudo deploy/setup_ubuntu_service.sh`.

### Missing package (`python-pptx` / `python-docx` / `asn1crypto`) after upgrading from v0.1
Re-run dependency installation inside your virtual environment:
```bash
# Ubuntu / macOS
./venv/bin/python -m pip install --prefer-binary -r requirements.txt
```
```powershell
# Windows PowerShell
.\.venv\Scripts\python.exe -m pip install --prefer-binary -r requirements.txt
```

### Port `8000` is already in use
Override `PDFEDITOR_PORT`:
```bash
# Ubuntu / macOS
PDFEDITOR_PORT=8080 ./run_editor.sh --no-browser
```
```powershell
# Windows PowerShell
$env:PDFEDITOR_PORT=8080; .\.venv\Scripts\python.exe server.py --no-browser
```
Or update the port mapping in `docker-compose.yml` (`"8080:8000"`).

---

## 2. Large PDF Streaming (up to 2 GB) & Nginx Issues

### Large PDFs open slowly or fail behind a reverse proxy
1. Confirm `qpdf` is installed (`qpdf --version`) so large PDFs automatically linearize for Fast Web View byte-range streaming.
2. Confirm `/api/streaming/config` returns `"streamingMode": true`, `"maxDocBytes": 2147483648`, and `"qpdfAvailable": true`.
3. When running behind Nginx, include `deploy/nginx_pdfeditor_locations.conf` inside your `server {}` block and `deploy/nginx_pdfeditor_upstream.conf` inside `http {}`. Key requirements:
   - Chunk upload endpoint `/pdf/api/docs/upload-chunk` uses `client_max_body_size 16M;` with `proxy_request_buffering off;` so files up to 2 GB stream in `5 MB` chunks cleanly.
   - `proxy_read_timeout 300s;` on heavy conversion, OCR, PPTX, PDF/A, PII redaction, and compression routes.
   - Omit `aio on;` inside `/internal_pdf_store/` on platforms where Linux kernel AIO is unsupported.

### Disk space grows in `streaming_sessions/`
Idle sessions are automatically purged after `PDFEDITOR_SESSION_IDLE_TTL_SEC` (default `7200` seconds / 2 hours). Lower this value via environment variable on high-traffic multi-user servers.

---

## 3. OCR, Fonts, Tables & Form Issues

### Offline OCR says Tesseract or QPDF is not installed
- **Ubuntu/Debian:** `sudo apt-get install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin qpdf`
- **Windows:** Re-run `.\setup_windows.ps1` and answer `y` when prompted to install UB-Mannheim Tesseract OCR and QPDF via `winget` (after reviewing their Apache-2.0 license URLs), or pass `-InstallOptionalTools -AcceptThirdPartyLicenses` for unattended setup. Restart your terminal afterwards so `PATH` refreshes.
- **Docker:** `tesseract-ocr`, English (`eng`), Hindi (`hin`), and `qpdf` are pre-installed in the official GHCR `v0.2.2` image.

### Font substitution notice appears during Edit Text
- Run `python download_free_fonts.py` *(interactively prompts `[Y/N]` to confirm third-party open-source font licenses)* to populate `fonts_cache/` with metric-compatible fonts.
- Bundled `Carlito` (Calibri metric equivalent) and `Lato` are included out of the box in `fonts/`.

### Export Tables to Excel reports "Current page contains no tables"
**Export Tables to Excel (`.xlsx`)** intentionally exports only detected tabular regions (including side-by-side and borderless tables, preserving colors and fonts) instead of dumping body paragraphs. Switch to **Whole Document** or **Custom Pages** to scan pages containing tables, or use **Export to Word (`.docx`)** / **Export to PowerPoint (`.pptx`)** for full-page export.

### Modify Existing Forms shows 0 fields on a flat/scanned form
Click **Auto-Scan / Rescan Fields** inside the **Modify Existing Forms** dialog to detect visual form lines, boxes, and checkboxes automatically and convert them into editable AcroForm fields.

---

## 4. Digital Certificate Signing (`.p12` / PAdES) Issues

### "Verify" or "Sign" rejects a `.p12` bundle
1. Confirm the exact passphrase (use the **Show/Hide** eye toggle and watch for leading/trailing spaces).
2. If you generated a private `.p12` inside **Cert Sign**, re-generate it in v0.2 — the generator runs an automatic in-RAM round-trip verification before download and embeds `AuthorityKeyIdentifier`.
3. Ensure your browser did not autofill a saved website password into the passphrase field.

### RFC 3161 TSA Timestamp URL rejected
For SSRF protection, `cert_signing.py` blocks private, loopback, and link-local IP ranges (`127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`). Use a public HTTPS RFC 3161 timestamp authority URL.

---

## 5. Browser Cache, Docker & Logs

### Old buttons, icons, or styles appear after upgrading from v0.1 to v0.2
Perform a hard refresh (`Ctrl + Shift + R` on Windows/Linux, `Cmd + Shift + R` on macOS) to reload the new v0.2 assets and Dragon icon.

### Docker build fails with `"/LICENSE": not found`
Ensure `LICENSE`, `NOTICE`, and `THIRD_PARTY_LICENSES.md` are **not** listed in `.dockerignore`. The v0.2 `.dockerignore` keeps all required license files in the Docker build context while excluding internal release guides and dev tools.

### Checking Logs &amp; Export Failure Diagnostics
- **Local Python Run:** Inspect rolling logs in `logs/` inside the application directory (or custom `PDFEDITOR_LOGS_DIR`).
- **Docker / Compose:** Logs are stored inside the container at `/app/logs` (persisted across restarts in the `pdfeditor_logs` named volume). View live container output via `docker logs -f pdf-master-editor-pro`, or inspect rolling files via `docker exec pdf-master-editor-pro ls -la /app/logs`.
- **Ubuntu Systemd Workers:** Run `journalctl -u pdfeditor@8001 -n 100 --no-pager` and check your configured `PDFEDITOR_LOGS_DIR`.
- **Export / Conversion Failures:** All `.docx`, `.xlsx`, `.pptx`, and `.pdf` conversion failures are recorded in both rolling server logs and the session **Audit Ledger** (`Protect -> Audit Ledger`).

### Verifying GHCR Docker Provenance (SLSA)
Authenticate with GitHub CLI first, then verify the deployed release tag:
```bash
gh auth login
gh attestation verify oci://ghcr.io/rajeshprasad01/pdf-master-editor-pro:v0.2.2 --owner RajeshPrasad01
```
