# PDF Master Editor Pro — Complete User Guide

Welcome! This guide explains every menu, button, popup, shortcut, and real-world workflow in simple English so you can get the best results from PDF Master Editor Pro.

---

## 1. Getting Started (Landing Screen)

When you open the application, you first see the **Workspace Sign-In** screen:
1. **Full Name (Required):** Used as your Reviewer name in comments and recorded in the document's Author metadata & Audit Ledger.
2. **Email Address (Optional):** Leave blank if you prefer; if entered, it is validated for proper email format.
3. **"Do not use this address in PDF document" checkbox:** Keep this checked when entering an email if you do **not** want your email address written into saved PDF metadata for privacy.
4. Click **Continue** to enter the main editor, or **Clear** to reset the form.

---

## 2. Understanding the Workspace Layout

### Top Header Ribbon (Row 1)
- **File:** Open PDF, Create Blank PDF, Save PDF, Print, Document Metadata Inspector, and Close Document.
- **Insert:** Insert Text Box, Insert Image, Insert Interactive Table, Insert Shapes (rectangle, rounded box, circle, arrow, line, callout, triangle, star, checkmark, etc.), Insert Hyperlink / Page Jump.
- **Annotate:** Highlight (text-anchored), Area Highlight, Underline, Strikethrough, Redact (permanent text removal), Freehand Draw, Sticky Comments, Business Stamps, and Arrow Callouts.
- **Pages:** Insert Blank Page, Merge Another PDF, Split / Extract Pages, Delete Page, Rotate Left/Right, Reorder Pages (thumbnail drag or Page Matrix), Crop & Auto-Trim Margins, Auto-Deskew Crooked Scans, Page Background Color, Page Borders, Watermark, and Headers & Footers.
- **Convert:**
  - **Images to PDF (Smart OCR):** Add scanned JPG/PNG pages into your existing open PDF (auto-deskews, strips dark borders, converts printed text into editable vector text).
  - **Export to Word (`.docx`):** Reconstructs headings, flowing paragraphs, native Word headers/footers, isolated images, tables, comments, and vertical spacing.
  - **Export to Excel (`.xlsx`):** Extracts structured tables with multi-page table stitching and typed numbers/currency/percentages.
  - **Export to Images (PNG/JPG)** & **Extract Plain Text (`.txt`)**.
- **Forms & Sign:** Fill active AcroForm PDF fields, Flatten Form Fields, Draw/Type/Upload Signatures, and reuse saved signatures from **Signatures Stored**.
- **Protect & Tools:** Compress PDF, Password & Permission Protection (AES-256), Flatten & Sanitize Privacy Metadata, Compare Two PDFs, Find & Replace (`Ctrl+F`), and Audit Ledger.
- **Enhance (Green/Pink Highlighted Button):** 4-stage visual quality restoration wizard for poor scans or uneven documents.
- **Right Controls:** Undo (`Ctrl+Z`), Redo (`Ctrl+Y`), Zoom (`-`, `%`, `+`), **Open**, and **Save**.

### Formatting & Quick Tools Bar (Row 2)
- **Left Core Pills (Always Ready):**
  - **Select:** Select, move, resize, or copy text/images/objects.
  - **Edit Text:** Directly edit existing text inside the PDF.
  - **Highlight:** Highlight selected text or images.
  - **Sign:** Open signature pad & Stored Signatures.
  - **Stamp:** Insert business stamps & arrow callouts.
- **Clipboard:** Cut (`Ctrl+X`), Copy (`Ctrl+C`), Paste (`Ctrl+V`), Delete Selected (`Del`).
- **Font Controls:** Font Family (includes **Document Fonts** detected in your PDF + Standard + Modern + **Hindi/Devanagari** + Monospace), Font Size (`pt`), Increase Size (`aA`), Decrease Size (`Aa`).
- **Style & Format Painter:** **B** (Bold), *I* (Italic), **U** (Underline), **S** (Strikethrough), and **Format Painter** (brush icon).
- **Alignment & Indent:** Align Left, Center, Right, Move/Indent Left (`Shift+Tab`), Move/Indent Right (`Tab`), Bullet Library, and Insert Emoji.
- **Word-Style Line & Paragraph Flow:**
  - **↓ Push Down (`Shift+Enter`):** Insert blank vertical space and shift lines below downward.
  - **↑ Pull Up / Close Gap:** Remove extra vacant space above a line and align paragraphs neatly under headings.
  - **⌫ Delete Line:** Delete an entire line cleanly and shift remaining content up.
  - **Fix Floating Headings:** Reunite headings stranded at the bottom of a page with their paragraphs on the next page, and remove awkward top-of-page gaps.
- **Colors & Line Width:** Color picker + quick swatches and Stroke/Border thickness (`1px`–`20px`).

### Left Sidebar
- **Pages Tab:** Visual thumbnails to jump to any page, reorder, rotate, or delete pages.
- **Bookmarks Tab:** View, add, edit, or delete PDF Table of Contents bookmarks.
- **Comments Panel (Right):** View threaded comments, reply, mark important, filter, or jump straight to the annotated spot.

---

## 3. Step-by-Step Workflows

### Workflow A: Inspecting Font Properties Before Editing
1. Make sure **no tool** is selected (default pointer mode).
2. Click and drag to select any word, phrase, or line on the PDF.
3. A dark multi-line **Text Properties** popup automatically appears below your selection for 6 seconds (hover over it to pause the timer, or press `Esc` / click `×` to close):
   - Shows **Font**, **Size (`pt`)**, **Style**, and **Library status** (`✓ Available` or `⚠ Not in Font Library` with fallback).
   - Selecting text with 2–3 styles stacks each style cleanly.
   - Selecting text with more than 3 styles displays a *"Multi-font selection"* hint asking you to pick a single style.

### Workflow B: Editing Existing PDF Text (Word-Style)
1. Click **Edit Text** on the left of the formatting bar.
2. Click any word or drag across a phrase to open the inline edit box.
3. Type your changes. Use the top bar to change Font, Size, Bold, Italic, Underline, Strikethrough, or Color.
4. **Keystrokes inside the edit box:**
   - `Enter` — inserts a new line inside the paragraph (pushes lines below down automatically when applied).
   - `Ctrl+Enter` or **✓ Apply** or clicking outside — saves your edit into the PDF.
   - `Esc` — cancels and immediately restores the original untouched text.
5. **Using the Floating Flow Bar (`↓ Push`, `↑ Pull`, `⌫ Line`, `←`, `→`):**
   - Click `↓ Push` (or press `Shift+Enter`) to push the line and everything below it down by `16pt`. Multi-column pages stay isolated so the side column does not move, and headings stay attached to their paragraphs!
   - Click `↑ Pull` to close empty whitespace above the line.
   - Click `⌫ Line` to remove the entire line and pull lower lines up cleanly.
   - Click `←` or `→` (or top **Align Left / Center / Right**) to align text horizontally while preserving original fonts and shaded backgrounds.
   - The popup stays open after each arrow/flow click so you can nudge multiple times smoothly. Click outside, press `Esc`, or click **Edit Text** again when done.

### Workflow C: Matching Fonts with Format Painter
1. Click the **Format Painter** (brush) button on the formatting bar (double-click it to lock for multiple uses).
2. Click any existing text in the PDF whose font style you want to copy.
3. Click your newly inserted text box or target text — the font family, size, weight, and color are copied cleanly without changing any background color.

### Workflow D: Adding & Editing Tables
1. Click **Insert → Insert Table** and pick Rows, Columns, and styling.
2. Click inside any cell to type or format text (bold, color, alignment, bullets).
3. Click **Apply Table**. If the table is taller than the remaining space on the page, it automatically splits onto the next page and pushes existing content down cleanly.
4. To edit a previously inserted table later, simply turn on **Edit Text** and click inside the table — the full table editor re-opens automatically with all existing cell content preserved.

### Workflow E: Turning Camera Photos / Scans into Editable PDF Pages
1. Open your existing PDF (or create a new blank page where you want the scan inserted).
2. Click **Convert → Images to PDF**.
3. Choose one or more JPG/PNG scan images and keep **Auto-Deskew / Border Crop** and **Run OCR** enabled.
4. Choose whether to **Insert into current document** (keeps your open PDF intact) or **Create new PDF**.
5. The scanned page is straightened, dark borders are trimmed, and printed text is converted into real editable/selectable PDF text that works with Edit Text, Highlight, Select, and Export to Word.

### Workflow F: Enhancing Low-Quality Documents
1. Click the **Enhance** button on the top bar.
2. Tick the improvements you want:
   - **Error Audit & Repair:** Checks PDF structure and repairs broken streams.
   - **Font & Text Smoothing:** Sharpens jagged or pixelated raster text.
   - **Image Enhancements:** Removes gray shadows/speckles, sharpens edges, and smartly upscales low-res images.
   - **Document Uniformity:** Centers misaligned tables/images and normalizes uneven line spacing.
3. Watch the live progress bar and review the per-stage percentage report. Every enhancement supports **Undo (`Ctrl+Z`)** and is logged in the Audit Ledger.

### Workflow G: Exporting to Word (`.docx`) & Excel (`.xlsx`)
1. Finish any edits (text edits, inserted text boxes, tables, highlights, stamps, vertical moves).
2. Click **Convert → Export to Word (.docx)** or **Convert → Export to Excel (.xlsx)**.
3. The app automatically commits any open edit box and bakes all live overlays before exporting so **every single change** appears in your `.docx` or `.xlsx` file.

### Workflow H: Highlights, Redactions, Signatures & Comments
- **Text Highlights / Underline / Strikethrough:** Click **Highlight** (or select text and use the quick popup). Text markups are anchored to exact character coordinates (`QuadPoints`) so they cannot be accidentally rotated. Use **Undo** to remove them.
- **Permanent Redaction:** Click **Annotate → Redact** and drag over sensitive text/areas. On Save/Export, the underlying text is permanently stripped from the PDF stream (not just covered with a black box).
- **Signatures:** Click **Sign**, draw/type/upload a crisp high-resolution signature, optionally store it under **Signatures Stored**, and place/resize it anywhere on the page.

---

## 4. Keyboard Shortcuts Reference

| Shortcut | Action |
|---|---|
| `Ctrl+O` | Open PDF file |
| `Ctrl+S` | Save / Download edited PDF |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo |
| `Ctrl+F` | Find & Replace |
| `Ctrl+B` / `Ctrl+I` / `Ctrl+U` | Bold / Italic / Underline active text |
| `Ctrl+]` / `Ctrl+[` | Increase / Decrease font size by 1pt |
| `Enter` *(in Edit Text)* | Insert line break inside active paragraph |
| `Ctrl+Enter` *(in Edit Text)* | Apply active text edit |
| `Shift+Enter` *(in Edit Text)* | Push line and content below down (`+16pt`) |
| `Tab` / `Shift+Tab` *(in Edit Text)* | Indent active line Right (`+18pt`) / Left (`-18pt`) |
| `Esc` | Cancel active edit / exit active tool / close popup |
| `Del` | Delete selected canvas object |

---

## 5. Action Queue & Audit Ledger
- **Action Queue:** If you trigger multiple actions back-to-back while a heavy operation (like OCR or Enhance Quality) is running, new actions queue automatically in first-come, first-served order and display in the progress bar. Closing the document while actions are queued warns you before discarding.
- **Audit Ledger:** Open **Tools → Audit Ledger** to view a timestamped log of every action performed (edits, reflow shifts, signs, stamps, redactions, conversions, enhancements, device/browser used, and user name).
