# Changelog

All notable changes to PDF Master Editor Pro are documented in this file.

## [0.1.0] - 2026-12-23 (Initial Open-Source Baseline)

### Added
- **Direct PDF Text Editing & Word-Style Flow:** Precision word/phrase editing, live `Enter` newline reflow, `Shift+Enter` / `↓ Push` spacing, `↑ Pull` gap closing, `⌫ Line` deletion, `←`/`→` and Left/Center/Right text alignment, multi-column isolation, and automatic Keep-With-Next heading protection.
- **Selected Text Font Properties Inspector:** Auto-dismissing multi-line popup showing Font, Size, Style, and Font Library availability (up to 3 styles; clean summary for 4+ styles).
- **Format Painter:** One-click typography copy/apply across PDF text and inserted text boxes.
- **Interactive Tables:** Live cell editing, borders/shading, auto-splitting across pages with recursive reflow, and payload safety caps.
- **High-Fidelity Word (`.docx`) & Excel (`.xlsx`) Export:** Isolated XRef/SMask image extraction, native OOXML headers/footers with tab stops and dynamic page numbers, cross-block paragraph merging, verified multi-column table extraction, and full overlay baking across all export/trim/split operations.
- **Smart Scan OCR & Images-to-PDF:** Automatic deskewing, dark-border cropping, multi-document detection, and raster-to-editable-vector text conversion (English + Hindi/Devanagari).
- **Enhance Quality Suite:** 4-stage wizard for PDF error repair, text smoothing, image enhancement, and document layout uniformity.
- **Annotations, Fill & Sign, Protection & Audit:** Text-anchored markups, permanent stream redactions, threaded comments, stamps, callouts, shape library, Stored Signatures, AES-256 encryption, metadata sanitization, Undo/Redo, Action Queue, and Audit Ledger.
- **Local Font Cache (`fonts_cache/`) & Installer Scripts:** Bundled `download_free_fonts.py`, `setup_windows.ps1`, `setup_ubuntu.sh`, and multi-worker Nginx/systemd deployment templates.
