# PDF Master Editor Pro (`v0.1`) — Complete User Guide

Welcome! This guide explains the workspace layout, tools, shortcuts, and common workflows in simple English.

---

## 1. Getting Started (Landing Screen)

When you open the editor, you first see the **Workspace Sign-In** screen (designed to fit on one screen without scrolling on laptops and desktops):
1. **Full Name (Required):** Shown in your round top-right Initials badge, comment cards, PDF Author metadata, and the Audit Ledger.
2. **Email Address (Optional):** Validated if entered; leave blank if you prefer.
3. **"Do not use this address in PDF document":** Keep checked if you do **not** want your email embedded in saved PDF metadata.
4. Review the **GNU AGPL-3.0 & Third-Party Licensing Terms** notice below the buttons, then click **Continue** to enter the workspace (or **Clear** to reset).

---

## 2. Workspace Layout (`v0.1`)

### Left Vertical Tool Rail & Collapsible Drawer
- **Organize:** Vertical page thumbnails, drag-to-reorder, rotate, delete, `+ Page` (insert blank page), and `+ PDF` (merge another PDF).
- **Bookmarks:** View, add, edit, and write Table of Contents bookmarks into the PDF.
- **Sign:** Draw/type/upload signatures, reuse **Stored Signatures**, and insert Business Stamps or Circular Seals.
- **Convert:** Offline **OCR (Make Searchable)**, **Extract Text (.txt)**, **Export to Word (.docx)**, **Export Tables to Excel (.xlsx)**, **Export Pages to PNG/JPG**, **Images to PDF**, and **Batch Multi-PDF Studio**.
- **Protect:** **Compress PDF** (Manual or Strict Target Size), **Password & Permissions (AES-256)**, **Flatten & Sanitize Metadata**, and **Audit Ledger**.
- **Enhance Quality:** 4-stage visual cleanup wizard (Error Audit, Font Smoothing, Image Enhancement, Document Uniformity) with scope selection (`Current Page`, `All Pages`, or `Selected Pages`).
- **◀ Hide:** Collapses the left rail cleanly into a fixed **▶ Tools** tab on the left edge.

### Top Bar (Row 1 — Navigation & Session)
- **File:** Open PDF (`Ctrl+O`), Save (`Ctrl+S`), Save As Copy (`_copy_N`), Document Properties, Images to PDF, Batch Studio, Reject Changes, Close Document.
- **Edit:** Select (Copy/Move), Edit Text, Find & Replace (`Ctrl+F`), Text Highlight (locked `/QuadPoints`), Area Highlight (locked at `0°`), Add Comment, Underline, Strike, Business Stamps, Circular Seal, Arrow Callout, Compare Two PDFs, Export Comments, Permanent Redact, and Cut/Copy/Paste/Delete.
- **Insert:** Text Box, Interactive Table, Image/Logo, Hyperlink / Page Jump (`Ctrl+Click` to test live), Fill & Sign, Interactive AcroForms, Headers/Footers/Bates Numbers, Freehand Draw, Rectangle, **Shapes Library (18 Shapes)**, Watermark, and Page Borders.
- **Pages:** Arrange Pages Matrix, Insert Blank Page, Merge PDF, Split/Extract Pages, Crop & Auto-Trim, Auto-Deskew Scans, Bookmarks, and Page Background Color (single, all, or selected pages).
- **Center Controls:** Security Status badge (`Unprotected` / `Protected`), Zoom (`−`, `%`, `+`), **View** (`Single Page`, `Two-Page Book Spread`, `Eye-Comfort Dark Reading`), and **Find**.
- **Right Controls:** **Save**, round **User Initials Dropdown** (Account details, Email metadata toggle, **Light / Dark Mode**, **Top Menu Arrangement: Auto / 2 / 3 / 4 Rows**), and **▲ Hide Top Bar** (`Ctrl+Shift+H` / fixed **▼ Show Top Menu** restore tab).

### Formatting Bar (Row 2 — Quick Tools)
- **History & Clipboard:** Undo (`Ctrl+Z`), Redo (`Ctrl+Y`), Cut, Copy, Paste, Delete.
- **Typography:** Font Family (includes detected **Document Fonts** + Standard + **Hindi/Devanagari** + Monospace), Font Size (`pt`), Increase/Decrease by 1pt, **B**, *I*, **U**, **S**, **Format Painter**, **H (Highlight)**, and **Redact**.
- **Layout & Insert:** Left/Center/Right Align, Left/Right Indent, **Bullets Library**, and **5-Tab Emoji Picker** (**Smileys & Faces**, **Gestures**, **Status**, **Office**, **Arrows**).
- **Word-Style Flow & Styling:** Push Down (`Shift+Enter`), Pull Up, Delete Selected Line, Fix Floating Headings, **Color Square Popover** (swatches + rainbow spectrum + hex + custom picker), and Stroke Width (`px`/`pt`).

### Mobile & Phone Workspace (`<= 767px`)
- Compact zero-overflow 2-row phone header (`☰`, `pdfEditor`, `File/Edit/Insert/Pages`, `Save`, `RP`, `Zoom`, `View`, `Find`).
- Tapping **`☰`** opens the full-height **Tools & Panels** slide-over drawer with quick tabs for **Organize**, **Bookmarks**, **Sign**, **Convert**, **Protect**, and **✨ Enhance**.
- Fixed bottom thumb bar (**Organize**, **Edit**, **Tools**, **Insert**, **✨ Enhance**, **Undo**, **Save**) keeps daily actions within reach.

---

## 3. Key Step-by-Step Workflows

### A. Inspecting Font Properties (Floating Inspector Card)
1. In default reading mode (no tool active), drag to select any text on the PDF.
2. A compact floating **Inspector** card pops up at the **bottom-right** showing Font, Size, Style, and Font Library status (hover to pause auto-hide, or press `Esc` / `×`).

### B. Editing Existing PDF Text (Word-Style)
1. Open **Edit → Edit Text** and click any word or drag across a phrase.
2. Type edits and format using Row 2 controls.
3. Press `Enter` for a line break, `Shift+Enter` / **↓ Push** to add vertical space, **↑ Pull** to close gaps, **⌫ Line** to delete a line, or `←`/`→` to align horizontally. The action bar stays open for repeated nudges until you click outside or press `Esc`.
4. Press `Ctrl+Enter` or click **✓ Apply** to commit.

### C. Drawing Shapes (Draw.io / MS Word–Style Shapes Library)
1. Click **Insert → Shapes Library...** (18 shapes across **Basic Shapes**, **Lines & Arrows**, and **Flowchart, Callouts & Symbols**).
2. Optional: filter with the search box and pick **Outline** or **Filled**.
3. Click any shape tile — the modal closes and enters crosshair draw mode with a top banner.
4. **Drag on any page** to draw the shape at your chosen size (hold `Shift` for equal 1:1 ratio, or single-click to drop a neat default size; press `Esc` to cancel).
5. Use corner handles to resize, top handle to tilt, or the floating Object toolbar to Flip, Rotate, toggle Fill/Hollow, or layer Front/Back.

### D. Inserting Smileys & Emojis
1. Click the **Emoji** button on Row 2.
2. Pick from **Smileys & Faces** (open by default), **Gestures**, **Status**, **Office**, or **Arrows**.
3. Click any emoji — if editing a Text Box it inserts inline; otherwise it inserts a crisp resizable emoji object onto the active page.

### E. Compressing Large PDFs
1. Open **Protect → Compress PDF** from the left rail.
2. Wait briefly for the fast component probe (`< 8s` even on 150+ page PDFs).
3. Choose either **Manual Optimization** (Quality, DPI scale, Color/Grayscale/B&W) **or** **Target Maximum File Size** (auto-tunes quality and DPI to stay strictly below your target limit).
4. Review the before/after size and Page 1 preview, then click **Apply / Save**.

### F. Exporting to Word (`.docx`) & Excel (`.xlsx`)
1. Open **Convert → Export to Word (.docx)** or **Export Tables to Excel (.xlsx)** from the left rail.
2. All live text edits, tables, highlights, comments, and overlays are automatically baked before export.

---

## 4. Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+O` / `Ctrl+S` | Open PDF / Save PDF |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo |
| `Ctrl+F` | Find & Replace |
| `Ctrl+B` / `Ctrl+I` / `Ctrl+U` | Bold / Italic / Underline |
| `Ctrl+]` / `Ctrl+[` | Increase / Decrease font size by 1pt |
| `Ctrl+Shift+H` | Hide / Show Top Menu Bar |
| `Enter` / `Ctrl+Enter` *(Edit Text)* | New line / Apply edit |
| `Shift+Enter` *(Edit Text)* | Push line & lower content down (`+16pt`) |
| `Tab` / `Shift+Tab` *(Edit Text)* | Indent line Right / Left |
| `Ctrl+Click` *(on hyperlink)* | Test inserted hyperlink / page jump live |
| `Esc` | Cancel edit / exit active tool / close popover or drawer |
| `Del` | Delete selected object |
