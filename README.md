# PDF Master Editor Pro (`v0.1`)

![Version](https://img.shields.io/badge/version-0.1.0-2563eb)
![Python](https://img.shields.io/badge/python-3.10%2B-10b981)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Ubuntu%20%7C%20Linux-6366f1)
![License](https://img.shields.io/badge/license-MIT-f59e0b)

A fast, self-hosted, privacy-first **browser-based PDF Editor** built with Python (PyMuPDF + OpenCV + Pillow + openpyxl) and vanilla HTML/CSS/JavaScript (PDF.js + Fabric.js + pdf-lib). Everything runs locally on your machine or your own server — your PDFs are never uploaded to any external cloud service.

> **Feedback Welcome (`v0.1` Initial):** This is our initial open-source release. Please try it out on your real PDFs and share what works well, what bugs you hit, or what features you would like to see next using the [Issues](../../issues) tab.

---

## Table of Contents

1. [What This Application Does & Core Components](#1-what-this-application-does--core-components)
2. [System Dependencies (Windows & Ubuntu)](#2-system-dependencies-windows--ubuntu)
3. [Fail-Proof Installation Guide](#3-fail-proof-installation-guide)
4. [Verify Your Installation](#4-verify-your-installation)
5. [Font Cache & Offline Font Library Setup](#5-font-cache--offline-font-library-setup)
6. [User Guide & Workflows](#6-user-guide--workflows)
7. [Troubleshooting & Common Fixes](#7-troubleshooting--common-fixes)
8. [Production Deployment (Ubuntu + Nginx)](#8-production-deployment-ubuntu--nginx)
9. [Contributing & Feedback](#9-contributing--feedback)

---

## 1. What This Application Does & Core Components

PDF Master Editor Pro gives you a complete Word-style editing workspace in any modern browser (desktop, laptop, tablet, or mobile):

- **Direct PDF Text Editing & Word-Style Flow:** Click any existing PDF word or line to edit text, font, size, color, bold/italic/underline/strikethrough. Includes Word-style **Push Down (`Shift+Enter`)**, **Pull Up / Close Gap**, **Delete Line**, **Left/Center/Right/Indent alignment**, automatic **Keep-With-Next heading protection**, and a live **Selected Text Font Properties popup**.
- **Format Painter:** Copy font family, size, weight, and color from any existing PDF text and apply it to inserted text with one click.
- **Rich Interactive Tables:** Insert and edit multi-row tables with borders, shading, cell formatting, auto-splitting across pages, and automatic reflow of content below.
- **Smart OCR & Images-to-PDF:** Turn camera photos or crooked scans into clean, deskewed, border-cropped, editable PDF vector text (including Hindi/Devanagari support) and append them directly into an open document.
- **High-Fidelity Office Export:** Convert PDFs to editable **Word (`.docx`)** (with native headers/footers, clean isolated images, real tables, and preserved spacing) and **Excel (`.xlsx`)** (multi-page table stitching + typed numeric cells), plus PNG/JPG/TXT export.
- **Enhance Quality Wizard:** 4-stage document cleanup (PDF structural audit, text smoothing, image sharpening/upscaling/shadow cleanup, and document layout uniformity).
- **Annotate, Redact, Fill & Sign:** Text-anchored highlights, underlines, strikethroughs, permanent stream-level redactions, threaded comments, business stamps, arrow callouts, shape library, and reusable signatures.
- **Pages, Compression & Security:** Merge, split/extract, reorder, rotate, crop/auto-trim, auto-deskew, page background colors, headers/footers, watermarks, PDF compression, AES-256 password/permission protection, metadata sanitization, full **Undo/Redo**, and a per-session **Audit Ledger**.

### Application Components

| Component | Path | Role |
|---|---|---|
| Core HTTP & PDF Engine | `server.py` | Multi-threaded Python server handling inline text edits, Word-style reflow, font resolution, annotations, session auth, rate limits, and audit logs. |
| Commercial & Export Suite | `commercial_features.py` | Word (`.docx`) & Excel (`.xlsx`) reconstruction, OCR & smart scan deskew, Enhance Quality pipeline, cropping, bookmarks, links, find/replace, and forms. |
| PDF Compressor | `compress_pdf.py` | Smart target-size and DPI-aware PDF compression without breaking text searchability. |
| Local Font Downloader | `download_free_fonts.py` | Downloads 120+ open-source Google, Adobe, IBM, Microsoft & STIX fonts into `fonts_cache/` for instant local font matching. |
| Security Auditor | `security_scanner.py` | Built-in static security scanner to verify zero high/medium security issues after any local customization. |
| Frontend Workspace | `index.html`, `css/styles.css`, `js/app.js` | Main editor UI, WinWord-style ribbon, landing screen (`js/landing.js`), mobile compatibility (`js/mobile-compat.js`), and responsive header (`js/responsive-header.js`). |
| Inline Text & Reflow Engine | `js/inline-text-editor.js` | Precision word/span editing, Word-style Push/Pull/Delete/Indent floating action bar, and single-page fast round-trip sync. |
| Table & PDF Core | `js/interactive-table-overlay.js`, `js/pdf-editor-engine.js` | Live table editor with guardrails, PDF.js rendering, Fabric.js overlay baking, and Undo/Redo state sync. |
| Feature Dialogs | `js/commercial-features.js` | Client workflows for OCR, Enhance Quality, Export to Word/Excel, Stamps, Signatures, Forms, Crop, and Protect. |

---

## 2. System Dependencies (Windows & Ubuntu)

### Required on Both Operating Systems
- **Python 3.10 or newer** (`python3 --version`)
- **Python packages** (installed automatically via `requirements.txt`):
  - `pymupdf>=1.24.0`
  - `Pillow>=10.0.0`
  - `openpyxl>=3.1.2`
  - `numpy>=1.26.0`
  - `opencv-python-headless>=4.9.0`
- **Modern Web Browser:** Chrome, Edge, Firefox, or Safari.

### Additional OS-Level Packages

| Feature | Windows 10 / 11 | Ubuntu 22.04 / 24.04 / Debian |
|---|---|---|
| **Offline OCR (English + Hindi)** | [UB-Mannheim Tesseract Installer](https://github.com/UB-Mannheim/tesseract/wiki) *(add `C:\Program Files\Tesseract-OCR` to `PATH`)* — Windows built-in OCR also works as fallback. | `sudo apt install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin` |
| **System & Metric-Compatible Fonts** | Pre-installed (`Arial`, `Calibri`, `Times New Roman`, `Nirmala UI` for Hindi). | `sudo apt install -y fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea fonts-dejavu-core fonts-noto-core fonts-noto-extra fonts-lohit-deva` |
| **OpenCV / Pillow Native Libs** | Bundled inside Python wheels. | `sudo apt install -y python3-venv python3-pip libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev` |
| **Multi-User Reverse Proxy *(Optional)*** | Not required for local use. | `sudo apt install -y nginx` |

### Admin / `sudo` Permissions Needed?

**No — standard (non-admin) user access is enough** to install and run the editor on both Windows and Ubuntu:

| Platform | Works Without Admin / `sudo` | Needs Admin / `sudo` *(Optional, One-Time)* |
|---|---|---|
| **Windows 10 / 11** | Full app (`setup_windows.ps1`, `.venv`, `download_free_fonts.py`, `server.py`, Edit Text, Tables, Word/Excel Export, Enhance Quality, Sign, Stamps, Protect, and Windows built-in English OCR). | System-wide Tesseract install in `C:\Program Files\Tesseract-OCR` *(only needed for offline Hindi OCR — or install Tesseract into `%LOCALAPPDATA%\Tesseract-OCR` without Admin)*. |
| **Ubuntu / Debian** | Full app (`./setup_ubuntu.sh --no-sudo`, `./venv`, `download_free_fonts.py` for 120+ local & Hindi fonts, `server.py`, Word/Excel Export, Edit Text, Tables, Enhance Quality). | System-wide `apt` packages (`tesseract-ocr` for OCR, OS fonts, `libgl1` if missing on minimal images) and production `systemd` + Nginx setup on port 80/443. |

---

## 3. Fail-Proof Installation Guide

### Option A: Windows 10 / 11 (Quick Automated Setup)

1. Open **PowerShell** inside the cloned repository folder:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
   ```
   This script verifies Python 3.10+, creates a clean `.venv`, installs all packages from `requirements.txt`, creates `fonts_cache/`, `logs/`, and `temp_compression/`, and runs a self-check.
2. Start the editor:
   ```powershell
   .\.venv\Scripts\python.exe server.py
   ```
   Your default browser will open automatically at **`http://127.0.0.1:8000`**.

#### Manual Windows Steps (if you prefer running step-by-step)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
mkdir fonts_cache, logs, temp_compression -Force
python server.py
```
*(Optional for OCR on Windows: install Tesseract-OCR and verify `tesseract --version` works in a new terminal.)*

---

### Option B: Ubuntu / Debian Linux (Quick Automated Setup)

1. Open a terminal inside the cloned repository folder and run:
   ```bash
   chmod +x setup_ubuntu.sh run_editor.sh
   ./setup_ubuntu.sh
   ```
   This installs OS dependencies (Tesseract OCR + English/Hindi language data + Liberation/Carlito/Noto Devanagari fonts), creates `./venv`, installs Python packages, sets secure folder permissions on `fonts_cache/`, `logs/`, and `temp_compression/`, and runs a verification test.

   > **No `sudo` / Non-Admin Ubuntu User?** Run `./setup_ubuntu.sh --no-sudo` instead — it skips `apt-get`, sets up `./venv` cleanly in your user folder, and you can run `./venv/bin/python download_free_fonts.py` to get 120+ local English & Hindi fonts without `sudo`.
2. Start the editor:
   ```bash
   ./venv/bin/python server.py --no-browser
   ```
   Open **`http://localhost:8000`** in your browser (or `http://<server-ip>:8000` if started with `PDFEDITOR_HOST=0.0.0.0`).

#### Manual Ubuntu Steps
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip \
  tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
  fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
  fonts-dejavu-core fonts-noto-core fonts-lohit-deva libgl1 libglib2.0-0
sudo fc-cache -fv

python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt
mkdir -p fonts_cache logs temp_compression
chmod 755 fonts_cache logs temp_compression

./venv/bin/python server.py --no-browser
```

---

### Option C: Docker (Fastest — Zero Local Dependencies!)

Runs on Windows, macOS, Ubuntu, and Raspberry Pi (`linux/amd64` + `linux/arm64`) with Python, Tesseract English/Hindi OCR, OpenCV, and system fonts already bundled:

```bash
# Run directly from GitHub Container Registry (replace <username>/<repo> in lowercase)
docker run -d --name pdfeditor -p 8000:8000 \
  -v pdfeditor_fonts:/app/fonts_cache \
  ghcr.io/<username>/<repo>:latest
```
Or build and run locally with Docker Compose:
```bash
docker compose up -d --build
```
Then open **`http://localhost:8000`** in your browser. *(Optional: pre-populate 120+ open-source fonts inside the persistent volume once using `docker exec pdfeditor python download_free_fonts.py`.)*

---

## 4. Verify Your Installation

Run these 4 quick checks after starting the server:

1. **API Health Check:**
   ```bash
   curl -s -A "Mozilla/5.0" http://127.0.0.1:8000/api/ping
   ```
   Expected response: `{"status": "ok"}` (HTTP `200`). *(Note: `-A "Mozilla/5.0"` is needed because the built-in AntiBotShield blocks raw script user agents.)*
2. **Core Module & Dependency Check:**
   ```bash
   # Windows: .\.venv\Scripts\python.exe ...
   # Ubuntu:  ./venv/bin/python ...
   python -c "import pymupdf, PIL, openpyxl, numpy, cv2, server, commercial_features; print('ALL MODULES OK')"
   ```
3. **Security Self-Check:**
   ```bash
   python security_scanner.py
   ```
   Expected output: `Security scan complete: PASS | HIGH=0 MEDIUM=0 ...`
4. **Live Browser Smoke Test:**
   - Open `http://127.0.0.1:8000`.
   - Enter your Name and Email on the landing screen and click **Continue**.
   - Click **Open** and load any PDF file.
   - Select any word in reading mode — verify the multi-line **Text Properties** popup shows its Font, Size, Style, and Font Library status.
   - Click **Edit Text**, modify a word, click **✓ Apply**, then click **Save** to confirm the edited PDF downloads cleanly.

---

## 5. Font Cache & Offline Font Library Setup

When you edit a PDF that uses fonts not pre-installed on your OS, the editor checks `fonts_cache/` first, then system fonts, and only falls back to downloading from the internet if a font is missing. Pre-populating `fonts_cache/` makes document opening and text editing **much faster** and allows **100% offline use**.

### Pre-Download 120+ Open-Source Fonts (Recommended)

Run the bundled font downloader once (works on both Windows and Ubuntu):
```bash
# Preview what will be downloaded (dry run)
python download_free_fonts.py --dry-run

# Download all open-source families (Google, Adobe, IBM, Microsoft, STIX, Hindi/Devanagari)
python download_free_fonts.py
```

Useful options:
- `python download_free_fonts.py --source google` — Google Fonts + Hindi Noto families only
- `python download_free_fonts.py --source microsoft` — Microsoft open-source fonts (Cascadia Code/Mono)
- `python download_free_fonts.py --dir /path/to/fonts_cache` — custom cache folder

### Recommended Folder Permissions on Ubuntu/Linux
If running under a dedicated service user (e.g., `pdfeditor`):
```bash
sudo mkdir -p /opt/pdfeditor/fonts_cache
sudo chown -R pdfeditor:pdfeditor /opt/pdfeditor/fonts_cache
sudo chmod 750 /opt/pdfeditor/fonts_cache
```
The server automatically uses `PDFEDITOR_FONTS_CACHE_DIR` if set, or `./fonts_cache` in the project directory by default.

---

## 6. User Guide & Workflows

For the full button-by-button reference, keyboard shortcuts, and step-by-step walkthroughs, open the **[Complete User Guide](docs/USER_GUIDE.md)**.

### Quick Cheat Sheet

| Task | How To Do It |
|---|---|
| **Check a word's font & size** | With no tool active, select any text — a multi-line **Text Properties** popup appears for 6 seconds. |
| **Edit existing PDF text** | Click **Edit Text** (left of toolbar) → click any word → type → press `Ctrl+Enter` or click **✓ Apply**. |
| **Push lines down (like Word Enter)** | In **Edit Text**, press `Enter` inside the box for a line break, or press `Shift+Enter` / click **↓ Push** to insert a `16pt` gap. |
| **Delete a line / close blank gap** | In **Edit Text**, click **⌫ Line** to delete the line and shift content up, or **↑ Pull** to collapse empty space above. |
| **Fix floating / orphaned headings** | Click the **Fix Floating Headings** icon on the formatting bar to reunite stranded headings with their paragraphs. |
| **Align / indent native PDF text** | In **Edit Text**, click **Left / Center / Right** or **← / →** (`Tab` / `Shift+Tab`) — popup stays open for repeated adjustments. |
| **Copy font style** | Click **Format Painter** (brush icon) → click source text → click target text. |
| **Scan photo → editable PDF** | **Convert → Images to PDF** (keeps your open PDF, deskews, crops borders, and runs OCR into real editable text). |
| **Clean up low-quality scans** | Click the **Enhance** button → choose Error Audit, Font Smoothing, Image Enhancement, and Uniformity. |
| **Export to Word or Excel** | **Convert → Export to Word (.docx)** or **Export to Excel (.xlsx)** — automatically includes all your text edits, tables, and overlays. |

---

## 7. Troubleshooting & Common Fixes

| Symptom | Quick Fix |
|---|---|
| **"OCR is not available"** | Install Tesseract (`sudo apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin` on Ubuntu, or install UB-Mannheim Tesseract on Windows and add to `PATH`), then restart `server.py`. |
| **Port 8000 already in use** | Start on another port: `PDFEDITOR_PORT=8085 python server.py` (Linux/macOS) or `$env:PDFEDITOR_PORT=8085; python server.py` (PowerShell). |
| **Font missing or fallback prompt** | Run `python download_free_fonts.py` and confirm `fonts_cache/` is writable by the user running `server.py`. |
| **UI buttons look stale after update** | Perform a hard refresh (`Ctrl+Shift+R` or `Ctrl+F5`) to clear cached JS/CSS. |
| **`HTTP 401` / `403` on API calls** | Behind Nginx, ensure `/api/` forwards `X-Session-Id`, `X-Session-Token`, `X-Forwarded-For`, and `Host` headers (see `deploy/nginx_pdfeditor_locations.conf`). |
| **`Permission denied` on `fonts_cache` or `logs`** | Fix ownership/mode: `chmod 755 fonts_cache logs temp_compression` (or `chown` to your service user). |

See **[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)** for full diagnostics, log locations, and multi-worker Nginx debugging.

---

## 8. Production Deployment (Ubuntu + Nginx)

Ready-to-use multi-worker production templates are included under `deploy/`:
- `deploy/pdfeditor@.service` — Hardened systemd template running 4 parallel workers on ports `8001–8004` with memory limits and shared HMAC session signing.
- `deploy/nginx_pdfeditor_upstream.conf` & `deploy/nginx_pdfeditor_locations.conf` — Nginx reverse-proxy config for hosting under `/pdf/` alongside existing websites, with strict security headers and 100 MB upload support.

---

## 9. Contributing & Feedback

We built this tool to solve real day-to-day PDF editing pain points without subscriptions or cloud uploads.
- Found a bug? Open a **[Bug Report](../../issues/new?template=bug_report.md)**.
- Want a new feature or workflow improvement? Open a **[Feature Request](../../issues/new?template=feature_request.md)**.
- Read **[CONTRIBUTING.md](CONTRIBUTING.md)** for development setup and PR guidelines.

Licensed under the **[MIT License](LICENSE)**.
