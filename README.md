# PDF Master Editor Pro (`v0.1`)

![Version](https://img.shields.io/badge/version-0.1.0-2563eb)
![Python](https://img.shields.io/badge/python-3.10%2B-10b981)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Ubuntu%20%7C%20Docker-6366f1)
![License](https://img.shields.io/badge/license-AGPL--3.0-f59e0b)

A fast, self-hosted, privacy-first **browser-based PDF Editor** built with Python (PyMuPDF + OpenCV + Pillow + openpyxl) and vanilla HTML/CSS/JavaScript (PDF.js + Fabric.js + pdf-lib). Everything runs locally on your machine, Docker container, or your own server — your PDFs are never uploaded to any external cloud service.

> **Highlights in `v0.1` (`v0.1.0`):** Redesigned Left-Rail + Centered Editorial UI with **Light & Dark Mode**, **18-shape Draw.io/Word Shapes Library** with drag-to-draw, **5-tab Smileys Emoji Picker**, **10×–15× faster Word export & PDF compression** on 150+ page PDFs, cross-worker **Audit Ledger** sync, rebuilt **Mobile & Android UI**, and full **GNU AGPL-3.0 & third-party license compliance**. See [CHANGELOG.md](CHANGELOG.md).

---

## Table of Contents

1. [What This Application Does & Core Components](#1-what-this-application-does--core-components)
2. [System Dependencies (Windows & Ubuntu)](#2-system-dependencies-windows--ubuntu)
3. [Fail-Proof Installation Guide (Windows, Ubuntu & Docker)](#3-fail-proof-installation-guide-windows-ubuntu--docker)
4. [Verify Your Installation](#4-verify-your-installation)
5. [Font Cache & Offline Font Library Setup](#5-font-cache--offline-font-library-setup)
6. [User Guide & Workflows](#6-user-guide--workflows)
7. [Troubleshooting & Common Fixes](#7-troubleshooting--common-fixes)
8. [Production Deployment (Ubuntu + Nginx)](#8-production-deployment-ubuntu--nginx)
9. [Licensing & Third-Party Notices](#9-licensing--third-party-notices)
10. [Contributing & Feedback](#10-contributing--feedback)

---

## 1. What This Application Does & Core Components

PDF Master Editor Pro gives you a complete Word-style editing workspace in any modern browser (desktop, laptop, tablet, or phone):

- **Modern Pro Workspace:** Left vertical tool rail (**Organize**, **Bookmarks**, **Sign**, **Convert**, **Protect**, **Enhance Quality**) with collapsible drawer, overlap-free 2/3/4-row centered top bar, **Light & Dark Mode**, Hide/Restore workspace bars (`Ctrl+Shift+H`), persistent **Color Square Popover**, bottom-right floating **Inspector** card, and full mobile slide-over + bottom quick bar.
- **Direct PDF Text Editing & Word-Style Flow:** Click any existing PDF word or line to edit text, font, size, color, bold/italic/underline/strikethrough. Includes Word-style **Push Down (`Shift+Enter`)**, **Pull Up / Close Gap**, **Delete Line**, **Left/Center/Right/Indent alignment**, and automatic **Keep-With-Next heading protection**.
- **Draw.io / Word Shapes Library & Tabbed Emoji Picker:** Pick from 18 categorized vector shapes (Basic, Lines & Arrows, Flowchart & Callouts) with live search, Outline/Filled toggle, and drag-to-draw directly on any page — plus a compact 5-tab Emoji picker (**Smileys & Faces**, **Gestures**, **Status**, **Office**, **Arrows**).
- **Format Painter & Rich Interactive Tables:** Copy font typography with one click, and insert/edit multi-row tables with borders, shading, auto-splitting across pages, and recursive reflow.
- **Smart OCR & Images-to-PDF:** Turn camera photos or crooked scans into clean, deskewed, border-cropped, editable PDF vector text (English + Hindi/Devanagari) and append them into an open PDF.
- **Fast High-Fidelity Office Export:** Convert large PDFs to editable **Word (`.docx`)** (native headers/footers, cached isolated images, real tables, preserved spacing) and **Excel (`.xlsx`)** (multi-page table stitching + typed cells), plus PNG/JPG/TXT export.
- **Enhance Quality, Compression & Security:** 4-stage visual enhancement wizard, fast DPI-aware target-size PDF compression, text-anchored highlights, permanent stream redactions, threaded comments, stored signatures, AES-256 protection, full **Undo/Redo**, and cross-worker **Audit Ledger**.

### Application Components

| Component | Path | Role |
|---|---|---|
| Core HTTP & PDF Engine | `server.py` | Multi-threaded Python server handling inline edits, reflow, font matching, annotations, batched logging, session auth, and cross-worker audit logs. |
| Export & Enhancement Suite | `commercial_features.py` | Fast Word (`.docx`) & Excel (`.xlsx`) export, OCR & scan deskew, Enhance Quality pipeline, crop, bookmarks, links, find/replace, and forms. |
| PDF Compressor | `compress_pdf.py` | Fast DPI-aware target-size and manual PDF compression with XRef image caching and wall-clock time guard. |
| Local Font Downloader | `download_free_fonts.py` | Downloads 120+ open-source Google, Adobe, IBM, Microsoft & STIX fonts into `fonts_cache/` for instant local font matching. |
| Security Auditor | `security_scanner.py` | Built-in static security scanner to verify zero high/medium security issues. |
| Frontend Workspace | `index.html`, `css/styles.css`, `js/app.js` | Pro left-rail workspace, Light/Dark themes, landing screen (`js/landing.js`), mobile drawer (`js/mobile-compat.js`), and responsive header (`js/responsive-header.js`). |
| Inline Text & Reflow Engine | `js/inline-text-editor.js` | Precision word/span editing, Word-style Push/Pull/Delete/Indent flow bar, and single-page fast sync. |
| Table & PDF Core | `js/interactive-table-overlay.js`, `js/pdf-editor-engine.js` | Live table editor, PDF.js rendering, Fabric.js overlay baking, and Undo/Redo state sync. |
| Feature Dialogs | `js/commercial-features.js` | Shapes library, 5-tab Emoji picker, OCR, Enhance Quality, Word/Excel export, Stamps, Signatures, Forms, and Protect. |

---

## 2. System Dependencies (Windows & Ubuntu)

### Required on Both Operating Systems
- **Python 3.10 or newer** (`python3 --version`)
- **Python packages** (installed via `requirements.txt`): `pymupdf>=1.24.0`, `Pillow>=10.0.0`, `openpyxl>=3.1.2`, `numpy>=1.26.0`, `opencv-python-headless>=4.9.0`
- **Modern Web Browser:** Chrome, Edge, Firefox, or Safari (Desktop or Mobile).

### Additional OS-Level Packages

| Feature | Windows 10 / 11 | Ubuntu 22.04 / 24.04 / Debian |
|---|---|---|
| **Offline OCR (English + Hindi)** | [UB-Mannheim Tesseract Installer](https://github.com/UB-Mannheim/tesseract/wiki) *(or built-in Windows English OCR fallback)* | `sudo apt install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin` |
| **Metric-Compatible Fonts** | Pre-installed (`Arial`, `Calibri`, `Times New Roman`, `Nirmala UI`). | `sudo apt install -y fontconfig fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea fonts-dejavu-core fonts-noto-core fonts-lohit-deva` |
| **OpenCV / Pillow Native Libs** | Bundled inside Python wheels. | `sudo apt install -y python3-venv python3-pip libgl1 libglib2.0-0 libjpeg-dev zlib1g-dev` |
| **Multi-User Reverse Proxy *(Optional)*** | Not required for local use. | `sudo apt install -y nginx` |

### Admin / `sudo` Permissions Needed?
**No** — standard non-admin users can install and run the full editor on both Windows (`setup_windows.ps1`) and Ubuntu (`./setup_ubuntu.sh --no-sudo`) plus download 120+ local fonts with `download_free_fonts.py`. Admin/`sudo` is only needed for system-wide Tesseract OCR or port-80 Nginx/systemd services.

---

## 3. Fail-Proof Installation Guide (Windows, Ubuntu & Docker)

### Option A: Docker (Fastest — Zero Local Setup)

Runs on Windows, macOS, Ubuntu, and Raspberry Pi (`linux/amd64` + `linux/arm64`) with Python, Tesseract English/Hindi OCR, OpenCV, and fonts pre-installed:

```bash
# pull and run directly from github container registry (all lowercase)
docker pull ghcr.io/rajeshprasad01/pdf-master-editor-pro:v0.1.0
docker run -d --name pdfeditor -p 8000:8000 \
  -v pdfeditor_fonts:/app/fonts_cache \
  ghcr.io/rajeshprasad01/pdf-master-editor-pro:v0.1.0
```

Or build and run locally with Docker Compose:
```bash
docker compose up -d --build
```
Then open **`http://localhost:8000`** in your browser. *(Optional: populate 120+ open-source fonts once inside the volume via `docker exec -it pdfeditor python download_free_fonts.py` — you will be prompted to accept third-party font licenses `[Y/N]`.)*

---

### Option B: Windows 10 / 11

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
.\.venv\Scripts\python.exe server.py
```
Opens automatically at **`http://127.0.0.1:8000`**.

---

### Option C: Ubuntu / Debian Linux

```bash
chmod +x setup_ubuntu.sh run_editor.sh
./setup_ubuntu.sh            # or ./setup_ubuntu.sh --no-sudo without admin
./venv/bin/python server.py --no-browser
```
Open **`http://localhost:8000`** in your browser.

---

## 4. Verify Your Installation

1. **API Health Check:**
   ```bash
   curl -s -A "Mozilla/5.0" http://127.0.0.1:8000/api/ping
   ```
   Expected: `{"status": "ok"}`.
2. **Module & Security Self-Check:**
   ```bash
   python -c "import pymupdf, PIL, openpyxl, numpy, cv2, server, commercial_features, compress_pdf; print('ALL MODULES OK')"
   python security_scanner.py
   ```
3. **Browser Smoke Test:** Open `http://127.0.0.1:8000` → enter your name → click **Continue** → open any PDF → try **Edit Text**, **Insert → Shapes Library**, **Emoji (Smileys)**, **Light/Dark Mode** (top-right initials circle), and **Save**.

---

## 5. Font Cache & Offline Font Library Setup

Pre-populate `fonts_cache/` once so documents open faster and work 100% offline. When launched, the downloader displays third-party font licensing terms and waits for you to confirm **`Y`/`Yes`** (or **`N`/`No`** to abort):

```bash
python download_free_fonts.py --dry-run   # preview after accepting license terms
python download_free_fonts.py             # download 120+ open-source families
```

---

## 6. User Guide & Workflows

See **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** for the full visual layout reference, shortcuts, and step-by-step workflows.

| Task | How To Do It |
|---|---|
| **Switch Light / Dark Mode or Menu Rows** | Click your round **Initials badge** (top-right) → choose **Light / Dark Mode** or **Auto / 2 / 3 / 4 Rows**. |
| **Inspect Font Properties** | Select any text in default mode → floating **Inspector** card appears at bottom-right. |
| **Edit Existing PDF Text** | **Edit → Edit Text** → click any word → type → `Ctrl+Enter` or **✓ Apply**. |
| **Draw Vector Shapes** | **Insert → Shapes Library** → search or pick any of 18 shapes (Outline/Filled) → drag on page to draw. |
| **Insert Smileys & Emojis** | Click the **Emoji** button on Row 2 → choose from 5 tabs (**Smileys**, **Gestures**, **Status**, **Office**, **Arrows**). |
| **Highlight or Redact Quickly** | Select text/object → click **H** (Highlight) or **Redact** on Row 2 (or **Edit → Area Highlight**). |
| **Organize / Convert / Protect / Enhance** | Use the **Left Tool Rail** (**Organize**, **Bookmarks**, **Sign**, **Convert**, **Protect**, **Enhance Quality**) — or tap `☰` on mobile. |

---

## 7. Troubleshooting & Common Fixes

See **[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)** for full diagnostics, OCR setup, multi-worker Nginx checks, and non-admin installation notes.

---

## 8. Production Deployment (Ubuntu + Nginx)

Production templates are in `deploy/`:
- `deploy/pdfeditor@.service` — 4-worker hardened systemd service (`ports 8001–8004`) with shared HMAC secret.
- `deploy/nginx_pdfeditor_upstream.conf` & `deploy/nginx_pdfeditor_locations.conf` — Nginx `/pdf/` reverse proxy with `300s` timeouts for heavy routes (`ocr-pdf`, `compress`, `compress-probe`, `export-docx`, `export-xlsx`, `enhance-pdf`).

---

## 9. Licensing & Third-Party Notices

> **Terms Notice:** By downloading, deploying, or using this application, you agree to abide by this project's **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** and the respective licensing terms of all third-party software and font providers listed below. Click any provider below to view its latest official license page directly on the vendor's website.

- **Core App & PDF Engine (`GNU AGPL-3.0`):** Distributed under [GNU AGPL-3.0](https://www.gnu.org/licenses/agpl-3.0.en.html) to comply with **[PyMuPDF (MuPDF)](https://github.com/pymupdf/PyMuPDF/blob/main/COPYING)** *(commercial closed-source deployments require a separate [Artifex Commercial License](https://artifex.com/licensing/))*.
- **Apache License 2.0 Components:** **[Mozilla PDF.js](https://github.com/mozilla/pdf.js/blob/master/LICENSE)** *(original notice preserved in `js/vendor/LICENSE-PDFJS-APACHE-2.0.txt`)*, **[Tesseract OCR](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE)**, and **[OpenCV](https://opencv.org/license/)** — see [NOTICE](NOTICE).
- **MIT / MIT-CMU / BSD-3-Clause Components:** **[Fabric.js](https://github.com/fabricjs/fabric.js/blob/master/LICENSE)** (`js/vendor/LICENSE-FABRIC-MIT.txt`), **[pdf-lib](https://github.com/Hopding/pdf-lib/blob/master/LICENSE.md)** (`js/vendor/LICENSE-PDFLIB-MIT.txt`), **[Pillow](https://github.com/python-pillow/Pillow/blob/main/LICENSE)**, **[openpyxl](https://foss.heptapod.net/openpyxl/openpyxl/-/blob/branch/default/LICENCE.rst)**, and **[NumPy](https://github.com/numpy/numpy/blob/main/LICENSE.txt)**.
- **Bundled Fonts (`SIL OFL-1.1`):** Carlito, Lato (`fonts/OFL.txt`), Montserrat, Poppins, and Source Sans 3 (`css/fonts/OFL.txt`) — see [SIL Open Font License](https://openfontlicense.org/).

Full component table: **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)** & **[NOTICE](NOTICE)**.

---

## 10. Contributing & Feedback

Open a **[Bug Report](../../issues/new?template=bug_report.md)** or **[Feature Request](../../issues/new?template=feature_request.md)**, or read **[CONTRIBUTING.md](CONTRIBUTING.md)**.
