# Changelog

All notable changes to PDF Master Editor Pro are documented in this file.

## [0.1.0] - 2026-12-24 (v0.1 Public Release — Pro UI, Licensing Compliance & Performance)

### Added
- **Pro Left-Rail + Centered Editorial Workspace Layout:**
  - Left vertical tool rail (`Organize`, `Bookmarks`, `Sign`, `Convert`, `Protect`, `Enhance Quality`) with collapsible adjacent drawer and pinned `Hide` footer.
  - Centered, overlap-free top menu bar with automatic 2-Row / 3-Row / 4-Row stacking (`Auto | 2 | 3 | 4 Rows`), Hide/Restore tabs (`Ctrl+Shift+H`), and quick Row 2 **H (Highlight)** and **Redact** buttons.
  - Round **User Initials Account Dropdown** showing Full Name, E-mail, PDF metadata privacy toggle, **Light Mode / Dark Mode** switcher, top menu row selector, and direct **GNU AGPL-3.0 & Third-Party Licenses** link.
  - Persistent **Color Square Popover** with quick swatches, full rainbow spectrum, custom native picker, and hex input.
  - Bottom-right floating Roboto **Inspector** card for selected text properties.
- **Draw.io / MS Word–Style Shapes Library (18 Vector Shapes):** Categorized SVG gallery (`Basic Shapes`, `Lines & Arrows`, `Flowchart, Callouts & Symbols`) with instant search, Outline/Filled toggle, and interactive **drag-to-draw directly on the page** (`Shift` locks 1:1 ratio, single-click places default size, `Esc` cancels).
- **5-Tab Emoji Dropdown Picker:** Compact popover with **Smileys & Faces** (default), **Gestures & Reactions**, **Status & Badges**, **Office & Documents**, and **Arrows & Symbols**.
- **Direct PDF Text Editing & Word-Style Flow:** Precision word/phrase editing, live `Enter` newline reflow, `Shift+Enter` / `↓ Push` spacing, `↑ Pull` gap closing, `⌫ Line` deletion, `←`/`→` and Left/Center/Right text alignment, multi-column isolation, and automatic Keep-With-Next heading protection.
- **Interactive Tables, Format Painter, OCR & Enhance Quality:** Live table cell editing with cross-page splitting & recursive reflow, typography-only Format Painter, English + Hindi/Devanagari OCR & scan deskew, 4-stage visual enhancement wizard, text-anchored `/QuadPoints` markups, permanent stream redactions, AES-256 protection, and full Undo/Redo.
- **Open-Source Licensing Compliance (`GNU AGPL-3.0`):**
  - Updated repository and Docker distribution license to **GNU AGPL-3.0** (matching `PyMuPDF` copyleft terms) with Apache-2.0 `NOTICE`, `THIRD_PARTY_LICENSES.md`, and alongside copyright/license notices for bundled vendor JS (`js/vendor/`) and fonts (`fonts/`, `css/fonts/`).
  - Added third-party terms agreement & direct vendor license links on the Landing Page and Account dropdown.
  - Added interactive `[Y/N]` third-party license acceptance prompt to `download_free_fonts.py` before downloading external fonts.

### Improved & Fixed
- **10×–15× Faster Word (`.docx`) Export on Large PDFs:** Disabled image decoding during text extraction, reused page drawings/lines, added document-wide XRef media caching with zero-reencode PNG/JPEG pass-through, skipped flat background boxes in vector rasterization, and added a multi-column table pre-filter — cutting 171-page exports from `>300s` (504 timeout) to under 1 minute.
- **15× Faster PDF Compression & Probe:** Eliminated slow full-stream `clean=True` rebuilds during `/api/compress-probe` and `/api/compress`, cached effective DPI maps and extracted image streams across passes, added ratio-guided tier jumping + a 45-second time guard, and added `compress-probe` to Nginx's 300s heavy route config.
- **Zero HTTP 429 Log Floods & Cross-Worker Audit Ledger:** Batched client telemetry `/api/log` into a single JSON request with automatic 429 backoff, silenced repetitive PDF.js font noise, and added a metadata-only cross-worker JSONL audit ledger.
- **Mobile & Phone UI Overhaul (`<= 767px`):** Zero-overflow 2-row compact phone header, full-height slide-over **Tools & Panels** drawer positioned above the backdrop, working docked bottom toolbar, and zero-scroll single-screen desktop/laptop landing page.
- **Edit → Area Highlight:** Fixed pointer activation and Undo/Redo recording for locked-rotation area highlights.
