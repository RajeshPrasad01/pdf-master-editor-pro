# Changelog

All notable changes to PDF Master Editor Pro are documented in this file.

## [0.2.2] - 2027-01-01 (Rich-Text Span Isolation, Interactive Batch Preview, Streaming Save Hardening & OpenSSF Supply-Chain)

### Added & Enhanced
- **Rich-Text Span Isolation & Fenced Edit Text (`js/inline-text-editor.js`, `server.py`):**
  - Modifying color, font family, size, bold, italic, underline, or strikethrough on a selected sub-range or newly typed text inside **Edit Text** now splits runs cleanly and preserves surrounding spans' exact original styling in both the editor and the saved PDF content stream.
  - Added container fences (`card`, `table_cell`, `header`, `footer`, `ocr`, `body`) so line/paragraph selection and `Ctrl+A` never bleed across adjacent bordered cards or tables.
  - Updated active toolbar indicators so **Select** highlights in high-contrast Dark Blue and **Edit Text** highlights in Dark Purple across all Light/Dark themes.
- **Interactive Multi-File Office / HTML / MD to PDF Preview (`js/office-suite.js`, `office_suite_engine.py`):**
  - Upgraded the drag-and-drop preview into a responsive multi-document split grid with FLIP drag-to-reorder animations, drag-outside-to-remove, click-row-to-enlarge (`← Grid` toggle), and smooth 60fps edge auto-scrolling for 20+ file queues across both tiles and file-list rows.
  - Isolated all modal drag/drop events so multi-file drops never leak to the main editor's global open-PDF confirmation dialog.
  - Added graceful preview handling for legacy/ODF/RTF formats (invoking optional host LibreOffice when available) without HTTP 400 console errors.
- **OCR-to-DOCX Editable Reconstruction (`commercial_features.py`, `layout_container_engine.py`):**
  - Running **OCR — Make Searchable** and exporting to Word (`.docx`) now reconstructs OCR'd pages and embedded OCR'd objects into editable Word tables, styled cards/boxes, formatted paragraphs with sampled ink colors/weights, and clean non-text graphic cutouts while preserving vector borders and internal horizontal dividers.
- **Viewport-Prioritized Page Arrangement Matrix (`js/app.js`):**
  - Fixed blank thumbnail cards on large multi-page PDFs (e.g., 200+ merged pages) by tracking true sidebar paint state and rendering visible matrix cards first via a bounded 4-way `IntersectionObserver` LIFO queue with snapshot caching and zero-flash selection updates.
- **Non-Destructive Layered Move & Windows Optional CLI Opt-In (`server.py`, `setup_windows.ps1`):**
  - Overlapping text moved with **Select -> Move** now stays selectable as an independent layer instead of fusing permanently with underlying text.
  - Added a license-compliant opt-in `winget` prompt in `setup_windows.ps1` for optional Tesseract OCR and QPDF CLIs (displaying Apache-2.0 license URLs and requiring explicit user consent).

### Security, Reliability & Supply-Chain Hardening
- **Streaming Save Parity & Vector Overlay Fidelity (`streaming_store.py`, `streaming_routes.py`, `js/streaming-memory-manager.js`, `js/pdf-editor-engine.js`, `js/commercial-features.js`):**
  - Resolved GitHub Issue `#15` findings: enforced `expectedPages` state validation on save, synchronized page reorder / Undo / Redo / image delete mutations cleanly, eliminated sticky `clientDesynced` state after batch replace, preserved curved pen Bézier paths + `pathOffset`, baked `triangle`/`polygon`/`group`/rotated semi-transparent watermarks natively with `overlayWarnings`, fixed rotation after `overrideFile` and reset to `0°`, remapped TOC & internal `LINK_GOTO` links, supported Unicode (`₹`, Hindi) and textbox overflow, and enforced `finalize_upload` size integrity checks.
- **Windows OOM Protection & Audit Failure Logging (`job_sandbox.py`, `commercial_features.py`, `office_suite_engine.py`):**
  - Replaced large stdout pipes with temp-file IPC in `job_sandbox.py` and passed `use_layout=False` on PyMuPDF 2.3+ `find_tables()` via shared `layout_container_engine.safe_find_tables()`, eliminating Windows OOM crashes during DOCX/XLSX export.
  - Recorded export/conversion failures consistently in both rolling server logs and the session Audit Ledger.
- **OpenSSF Supply-Chain & Best Practices (`scorecard.yml`, `docker-publish.yml`, `codeql.yml`, `Dockerfile`):**
  - Achieved **OpenSSF Best Practices Passing** (`#19104`), added automated **OpenSSF Scorecard** SARIF workflow, pinned Docker base image to an immutable SHA-256 digest, added dual-architecture (`amd64` + `arm64`) Trivy vulnerability scanning, and enabled Sigstore SLSA build provenance attestations.
  - Removed unused imports, dead helpers, and duplicate table-finder code while verifying Cognitive Complexity `<= 15` on all new functions and `0` HIGH/MEDIUM security findings.

---

## [0.2.1] - 2026-12-29 (SonarQube Cloud Security & Reliability Hardening + Ubuntu Systemd Fix)

### Security & Supply-Chain Hardening
- **Reflected XSS & HTTP Header Injection Defense:** Added display-name allow-list sanitization and explicit `Content-Type: application/json; charset=utf-8` on `/api/session/history`, plus strict regex and CR/LF rejection on `X-Accel-Redirect` paths in `streaming_store.py`.
- **Canonical Path Containment:** Hardened font download destinations (`download_free_fonts.py`), manifest child path resolution (`streaming_store.py`), and static `/fonts/` serving (`server.py`) with `os.path.realpath` + `os.path.commonpath` checks.
- **Reproducible, Hash-Verified Docker & CI Supply Chain:** Pinned all GitHub Actions in `docker-publish.yml` and `codeql.yml` to immutable 40-character commit SHAs, generated a multi-arch SHA-256 hash-locked `requirements.docker.txt` enforced via `pip install --only-binary :all: --require-hashes`, tightened `deploy/setup_ubuntu_service.sh` permissions (`750`/`700`), upgraded preset TSA URLs to `https://`, replaced SHA-1 with SHA-256 image hashing, replaced `Math.random()` with Web Crypto API, and moved optional CIDR blocklists to `PDFEDITOR_BLOCKED_CIDRS`.
- **Eliminated All Shared `/tmp` Paths & Ubuntu `ProtectHome=read-only` Crash:** Replaced hardcoded `/tmp/pdf_editor_...` literals with a writable-first, memoized `_get_private_runtime_dir()` resolver preferring app-private `ReadWritePaths` (`TEMP_BASE_DIR`, `PDFEDITOR_SESSIONS_DIR/_runtime`) with exclusive `0o700` `tempfile.mkdtemp()` fallback, resolving HTTP 500 errors on `/api/document-fonts` and `/api/save-text-edit` under hardened `systemd` sandboxes.

### Reliability, Performance & Accessibility
- **26 ReDoS Regex Hardening Fixes:** Linearized all potentially backtracking regular expressions across `server.py`, `streaming_store.py`, `office_suite_engine.py`, `print_engine.py`, `commercial_features.py`, `doc_properties.py`, and `js/pdf-editor-engine.js`.
- **Logic & CSS Guards:** Guarded rate-limiter empty deque edge cases (`limit <= 0`), fixed CSS `border-color` / `border-top-color` shorthand ordering, standardized 4-tuple deskew returns, replaced exact float `== 0.0` checks with epsilon tolerances, and modernized Bash (`[[ ... ]]`) & JS (`Number.parseInt`).
- **WCAG / Semantic HTML Accessibility (156 Fixes):** Upgraded all 11 Document Properties tables to semantic `<th scope="row">` headers and ensured 100% explicit label/ARIA association across all 274 form controls in `index.html`.
- **SonarQube Cloud Automatic Analysis Configuration:** Added `.sonarcloud.properties` and verified 0 failures across the full Playwright v5 human-grade E2E & Lighthouse test suite.

---

## [0.2.0] - 2026-12-29 (v0.2 Release — Streaming PDF Engine up to 2 GB, Appearance Studio, Office Suite, Forms Studio & PAdES Signing)

### Added
- **Streaming PDF Engine (Phases 1–4) for Large Documents (up to 2 GB):**
  - Chunked binary uploads (`5 MB` default chunks) with isolated per-session disk storage (`streaming_store.py`), automatic `qpdf` Fast Web View linearization, and HTTP `206 Partial Content` byte-range streaming (`streaming_routes.py`) with Nginx `X-Accel-Redirect` zero-copy offload.
  - Progressive LRU canvas cache & viewport virtualization (`js/streaming-memory-manager.js`) that renders visible pages first and evicts off-screen canvases to keep browser RAM flat.
  - Disk-backed version history & delta checkpoints so Undo/Redo (`Ctrl+Z` / `Ctrl+Y`) remains exact across large documents and zoom changes, plus clean custom filename export in **Save As Copy**.
  - Active PDF security sanitizer (`pdf_sanitizer.py`) stripping `/JavaScript`, `/JS`, `/OpenAction`, `/AA`, `/Launch`, and `/RichMedia` payloads on ingest, plus isolated subprocess sandboxing (`job_sandbox.py`) with per-session storage quotas and idle TTL cleanup.
- **Appearance & Workspace Layout Studio (10 Live Themes + 4 Layouts):**
  - Unified **Appearance & Workspace Layout** dialog under Account Details with instant live preview across 10 curated palettes (5 Light: *Crisp Daylight*, *Dragon Silver*, *Neutral Studio*, *Warm Paper*, *Nordic Sage*; 5 Dark: *Obsidian Dragon*, *Carbon Studio*, *Ninja Cyber*, *Slate Studio*, *Phantom Violet*).
  - 4 adaptive workspace layouts (**Auto Smart Fit**, **Classic Ribbon**, **Studio Workspace**, **Focus Mode** with floating pill toolbar) supporting phones, laptops, and 4K/5K monitors, plus a **Show/Hide Dragon** landing toggle and dynamically resizable, retractable left sidebar.
- **Dedicated Bookmarks vs. Table of Contents Split & Quick Navigation Pad:**
  - Separated **Bookmarks / TOC** panel into collapsible **Bookmarks** (user-driven outline entries) and **Table of Contents** (Smart Auto-ToC generator that cleanly ignores table cells, hierarchical expand/collapse trees, drag-and-drop reordering, and **Insert Printable Clickable ToC Page** into any target page).
  - Compact right-edge **Quick Navigation Pad** (`Home`, `End`, `Prev`, `Next`, `Up/Down`, and `GoTo Page`), toggleable from the right dock and `View` menu.
- **Office Suite, Archival Conversion & Local PII Auto-Redaction (`office_suite_engine.py`, `js/office-suite.js`):**
  - **Export to PowerPoint (`.pptx`)** preserving visual slide fidelity and text editability.
  - **Convert to PDF/A-2b (Archival)** with embedded sRGB output intent and ISO metadata compliance.
  - **Office / HTML / Markdown to PDF** with enlarged theme-aware drag-and-drop box, instant first-page document preview, and insert-at-page placement (*Current*, *Start*, *End*, or single *Custom Page*).
  - **Search & Auto-Redact (PII):** Local offline scanning for emails, credit cards (Luhn-verified), government IDs (Verhoeff-verified), phone numbers, and SSNs with selective preview and permanent stream purge.
  - **Detect & Delete Blank Pages** (dual-path detection catching both white and colored/styled blank pages with zero false positives) and **Embedded Image Crop & Replace**.
- **Create & Modify Interactive Forms Studio (`js/form-builder.js`):**
  - Dedicated left-rail **Forms** panel for creating standalone forms, inserting forms at chosen page positions, modifying existing AcroForms, and 1-click **Auto-Scan / Rescan** for flat form fields.
  - **Settings & Theme** customization with custom color swatch picker, auto-trimmed company logo header (page 1 or all pages, non-overlapping title layout), aspect-locked resizable images, and watermark compatibility.
- **Digital Certificate Signing — PAdES (`cert_signing.py`, `js/cert-signing.js`):**
  - Left-rail **Cert Sign** studio supporting PKCS#12 (`.p12` / `.pfx`) and PEM keys via `pyHanko`, visible/invisible handwritten + metadata signature stamps, certification levels (`P1` / `P2` / `P3`), RFC 3161 TSA timestamping with SSRF IP blocking, and `SHA-256` / `SHA-384` / `SHA-512` enforcement.
  - Built-in private `.p12` generator with in-RAM round-trip verification, `AuthorityKeyIdentifier`, confirm-passphrase validation, and instant signature verification drawer.
  - Strict RAM-only key handling — private keys and passphrases are never persisted to disk or audit logs and are explicitly zero-wiped after signing.
- **ISO 32000-1 & ISO 16684-1 XMP Document Properties (`doc_properties.py`):**
  - Authoritative inspection across **General Data**, **Engineering & Design**, **Compliance & Legal** (including live verified PAdES signature details), and **Changes & History** (forensic revision timeline & `xmpMM:History`) while honoring the **Exclude E-mail from PDF metadata** toggle.
- **Word-Style Bottom Status Bar & Live Print Studio (`js/status-bar.js`, `js/print-studio.js`, `print_engine.py`):**
  - Compact workspace-aligned status bar displaying current/total pages, page word count, active selection word count, pinned coordinates/dimensions, Single/Two-Page reading toggle, and zoom slider.
  - Print Studio with **Live Dynamic Print Preview** (updates immediately for Paper Size, Pages per Sheet, Margins, Scale, and Custom Headers & Footers), printer discovery, scroll-safe footer buttons, and clean `Esc` dismissal.
- **Threaded Right-Hand Comments Panel & Pro Compare / Comment Reports:**
  - Collapsible right-hand **Comments** panel organized by page with author attribution, light timestamps, wrapped text, nested multi-user reply chains (edit-locked to original author), and click-to-jump navigation.
  - Upgraded **Compare Two PDFs** (detecting text, formatting, paragraph merge, and object changes) and **Comments Review Summary** HTML/PDF export reports.
- **Hardened Input Validation & Repository Automation:**
  - Added `js/input-validator.js` validating custom page ranges (supporting `All`), numeric bounds, and safe strings with immediate inline red highlights.
  - Added `SECURITY.md`, `.github/workflows/codeql.yml`, `.github/dependabot.yml`, `sonar-project.properties`, `.coderabbit.yaml`, GitHub Pages showcase (`docs/index.html`), and production `systemd` + Nginx templates in `deploy/`.

### Improved & Fixed
- **0.00pt Glyph Alignment for Highlight, Underline, Strikethrough & Redact:** Eliminated horizontal drift across all zoom levels and ensured highlights layer cleanly behind text so words remain selectable for commenting and editing.
- **Dynamic Box Auto-Outgrow & Card/Paragraph Move (`layout_container_engine.py`):** Editing text inside styled cards automatically expands boxes cleanly without white seam lines or page-edge clipping; **Select -> Move** supports moving styled boxes intact (`Box + Text`), merging paragraphs seamlessly, and cloning headers/footers with incremented page numbers on overflow pages.
- **Multi-Column Offline OCR & Tables-Only Excel Export:** Added auto-deskew and smart multi-column reading order to offline OCR alongside Accept/Reject/Close preview; **Export Tables to Excel (`.xlsx`)** detects side-by-side and borderless tables cleanly and exports only tables while preserving colors and typography.
- **Dark-Cover Page Background Color & Document Color Swatches:** Fixed ISO leading-dot PDF color operator neutralization so Page Background Color updates dark vector covers cleanly, added curated palette presets + custom picker, and prevented duplicate header/footer stacking on re-apply.
- **Multi-Worker Deterministic Audit Ledger & Zero Startup Warnings:** Persisted canonical session initialization to shared JSONL across workers, added full client/server logging for color and edit failures, fixed `Escape` modal stacking precedence, and eliminated `pymupdf` / `pyHanko` startup deprecation warnings.

---

## [0.1.0] - 2026-12-24 (v0.1 Public Release — Pro UI, Licensing Compliance & Performance)

### Added
- **Pro Left-Rail + Centered Editorial Workspace Layout:** Left vertical tool rail (`Organize`, `Bookmarks`, `Sign`, `Convert`, `Protect`, `Enhance Quality`), adaptive 2/3/4-row top menu bar, quick **H (Highlight)** and **Redact** buttons, Account dropdown with Light/Dark switcher, persistent Color Square popover, and floating Inspector card.
- **Vector Shapes Library (18 Shapes):** Categorized SVG gallery with instant search, Outline/Filled toggle, and drag-to-draw placement.
- **5-Tab Emoji Dropdown Picker:** Compact popover with Smileys, Gestures, Status, Office, and Arrows tabs.
- **Direct PDF Text Editing, Tables, Format Painter & OCR:** Inline word/phrase editing, Enter/Push/Pull/Line reflow, live table editing, English + Hindi OCR, 4-stage Enhance Quality wizard, permanent redaction, AES-256 encryption, and Undo/Redo.
- **Open-Source Licensing Compliance (`GNU AGPL-3.0`):** Added `LICENSE`, `NOTICE`, `THIRD_PARTY_LICENSES.md`, alongside vendor/font licenses, landing-page third-party terms notice, and interactive `[Y/N]` prompt in `download_free_fonts.py`.

### Improved & Fixed
- 10×–15× faster Word (`.docx`) export and PDF compression with ratio-guided tier jumping and 45s safety guard.
- Batched client telemetry `/api/log` eliminating HTTP 429 floods and cross-worker JSONL Audit Ledger.
- Responsive mobile/phone UI (`<= 767px`) and zero-scroll laptop landing page.
