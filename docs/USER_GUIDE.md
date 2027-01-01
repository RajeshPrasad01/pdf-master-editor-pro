# PDF Master Editor Pro (v0.2) — User Guide

Welcome to **PDF Master Editor Pro v0.2**. This guide covers everyday editing, large-file streaming (up to 2 GB), Appearance & Workspace Layouts, Bookmarks vs. Table of Contents, Office conversions, PII auto-redaction, interactive forms, PAdES digital signing, offline OCR, live Print Preview, and ISO Document Properties.

---

## 1. Opening, Streaming & Navigating Documents

1. Launch the server (`python server.py` locally, `./run_editor.sh` on Ubuntu, or visit your Docker/Nginx URL).
2. Enter your display name (and optional email) on the Landing Screen.
   - Toggle **Exclude E-mail from PDF metadata** if you do not want your email embedded in saved PDF Info/XMP properties.
   - Review the **GNU AGPL-3.0 & Third-Party Licensing Terms** notice below the buttons, then click **Continue** (or select a PDF immediately).
3. **Open a PDF:** Click **Choose PDF File** / **File -> Open** (or drag and drop a PDF into the workspace).
   - **Small PDFs (< 1 MB):** Open immediately in browser memory.
   - **Large PDFs (1 MB – 2 GB):** Upload in `5 MB` raw binary chunks to your isolated streaming session (`streaming_sessions/`), linearize automatically via `qpdf`, and stream pages on demand via HTTP `206 Partial Content` byte-range requests while keeping browser RAM lean.
   - **Active Safety Scan:** Incoming PDFs are inspected by `pdf_sanitizer.py` to strip potentially dangerous `/JavaScript`, `/OpenAction`, `/Launch`, or `/RichMedia` triggers before editing.
4. **Bottom Status Bar & Quick Navigation Pad:**
   - The bottom status bar displays current/total pages, page word count, active selection word count, pinned object/selection coordinates and dimensions, Single-Page / Two-Page reading toggle, and a smooth zoom slider.
   - Toggle the compact right-edge **Quick Navigation Pad** (via the right dock or **View -> Quick Navigation**) for instant `Home`, `End`, `Previous`, `Next`, `Up/Down`, and `GoTo Page` jumps.
5. **Saving:**
   - **Save (`Ctrl+S`):** Downloads the updated PDF with ISO 32000-1 Info + ISO 16684-1 XMP revision history.
   - **Save As Copy (`Ctrl+Shift+S`):** Exports an independent copy under a custom filename.

---

## 2. Appearance Studio, Themes & Workspace Layouts

Open the round **Account Initials** menu in the top-right corner and click **Appearance** to launch the live **Appearance & Workspace Layout** dialog:

- **10 Live Color Themes (Instant Preview):**
  - **Light Palettes:** *Crisp Daylight*, *Dragon Silver*, *Neutral Studio*, *Warm Paper*, *Nordic Sage*.
  - **Dark Palettes:** *Obsidian Dragon*, *Carbon Studio*, *Ninja Cyber*, *Slate Studio*, *Phantom Violet*.
- **4 Adaptive Workspace Layouts:**
  - **Auto (Smart Fit):** Automatically adapts across phones (Touch Compact), laptops (Classic Ribbon), and wide 4K/5K displays (3-Pane Studio).
  - **Classic Ribbon:** Centered compact top ribbon that never over-stretches on wide monitors.
  - **Studio Workspace:** Auto-docks Pages (left), Document Canvas (center), and Comments (right) side-by-side on wide displays.
  - **Focus Mode:** Edge-to-edge document canvas with a compact floating pill toolbar.
- **Resizable Left Sidebar:** Drag the divider edge of any left-rail panel (`Organize`, `Bookmarks / TOC`, `Convert`, `Protect`, etc.) up to 2× width or retract it cleanly via **Hide**.
- **Landing Visual Toggle:** Toggle **Show Dragon** / **Hide Dragon** on the workspace landing screen inside Account Details.

---

## 3. Insert Text, Edit Text & Smart Paragraph Reflow

### Insert New Text
1. Click **Insert -> Text** (or the top-bar **Insert Text** button).
2. Click anywhere on the page, type your content, and style it live with font family, size, Bold (`B`), Italic (`I`), Underline (`U`), Strikethrough (`S`), color, and alignment.

### Edit Existing PDF Text Directly (With Span Isolation &amp; Box Auto-Outgrow)
1. Click **Edit Text** (highlights Dark Purple when active) on the top toolbar and click any word, line, or fenced paragraph.
2. **Span-Level Formatting Isolation:** Select any newly typed or existing words and change color, font, size, Bold, Italic, Underline, or Strikethrough — surrounding text keeps its exact original styling both in the editor and in the saved PDF.
3. **Container-Fenced Selection &amp; Box Auto-Outgrow:** Card boxes, table cells, headers, and footers are fenced so editing or `Ctrl+A` never bleeds across adjacent cards; **Box Auto-Outgrow** expands bordered cards cleanly without erasing borders or horizontal rules.
4. **Automatic Font Matching:** Internal PDF font references (such as `F1`/`F2`) resolve to actual typeface names matched against embedded or local metric-compatible open-source fonts (`Carlito`, `Lato`, `Liberation`).

### Smart Select, Copy & Move
1. Click **Select (Copy/Move)** (highlights Dark Blue when active) and drag across text, an embedded graphic, or a styled card.
2. Toggle **Text + Region**, **Box + Text**, or **Text Only** on the floating selection bar and drag to relocate or copy cleanly; overlapping moved text stays selectable on its own top layer instead of fusing into underlying text, and `Ctrl+Z` restores exact pre-move coordinates at any zoom level.
3. **Smart Paragraph Merge:** Drop selected text onto the end of another paragraph to merge seamlessly with natural spacing and font matching. When overflow creates a continuation page, page headers and footers are automatically cloned with incremented page numbers.

---

## 4. Bookmarks & Table of Contents (`Bookmarks / TOC`)

The left-rail **Bookmarks / TOC** panel separates outline bookmarks from document tables of contents:

- **Bookmarks:** Expand the **Bookmarks** section to add, rename, nest, expand/collapse, drag-reorder, or delete user-driven outline entries.
- **Table of Contents (ToC):** Expand the **Table of Contents** section to run **Auto** (Smart ToC detection that cleanly ignores table cells when *Ignore Table Cells* is checked), collapse/expand heading tiers, drag-reorder chapters, save the ToC outline, or **Insert Printable Clickable ToC Page** at a chosen page position (e.g., Page 2) with working internal page links.

---

## 5. Shapes, Tables, Markups, Comments & Page Tools

- **Shapes Library (18 Vector Shapes):** Categorized gallery (*Basic Shapes*, *Lines & Arrows*, *Flowchart, Callouts & Symbols*) with instant search, Outline/Filled toggle, and drag-to-draw placement (`Shift` locks 1:1 ratio, `Esc` cancels).
- **Interactive Tables:** Click **Insert -> Table** or edit existing tables inline with multi-page splitting and reflow.
- **0.00pt Text Markups & Format Painter:** Apply **H (Highlight)** (rendered cleanly behind text so words stay selectable for editing/commenting), **Underline**, **Strikethrough**, **Area Highlight**, or copy font + Bold/Italic/Underline/Strikethrough/Color formatting via **Format Painter**.
- **Threaded Right-Hand Comments Panel:** Browse comments organized by page with author, timestamp, wrapped text, nested multi-user reply chains (author edit-lock preserves earlier reviewers' comments while allowing replies), click-to-jump navigation, and **Export Comments Review Summary**.
- **Page Tools (`Organize` & `Pages`):** Fast viewport-prioritized visual drag-and-drop **Page Arrangement Matrix** (renders large 200+ page merged documents smoothly without blank cards), **Detect & Delete Blank Pages** (including styled dark blank pages), **Page Background Color** (with curated swatches + custom picker working even on dark vector covers), **Crop Pages & Auto Trim**, **Embedded Image Crop & Replace**, and overwrite-safe **Headers, Footers & Bates Numbers** (with Document Colors + Custom Color).

---

## 6. Interactive Forms Studio (`Forms`)

1. Open **Forms** from the left rail to **Create New Form**, **Insert Form into Document**, **Modify Existing Form Fields**, or **Auto-Detect Fillable Form Fields**.
2. Click **Auto-Scan / Rescan Fields** directly inside Modify Existing Forms to detect flat visual fields on any page in one click.
3. Add text inputs, multi-line fields, dropdowns, checkboxes, radio groups, dates, signatures, and native aspect-ratio resizable images.
4. Open **Settings & Theme** to choose preset palettes or pick a **custom brand color**, upload an auto-trimmed **company logo** (page 1 or all pages, non-overlapping title layout), and pair seamlessly with watermarks.

---

## 7. Digital Certificate Signing — PAdES (`Cert Sign`)

1. Open **Cert Sign** from the left rail.
2. **Sign with Digital Certificate:** Upload a `.p12` / `.pfx` bundle (or PEM certificate + private key), enter the passphrase, select `SHA-256` / `SHA-384` / `SHA-512`, optionally attach a handwritten signature graphic and place the visible stamp box on a page, select a certification level (`P1`–`P3`), and optionally add a trusted RFC 3161 TSA timestamp URL.
3. **Generate Test Certificate (`.p12`):** Generates a verified PKCS#12 bundle in RAM (with `AuthorityKeyIdentifier` and automatic round-trip verification) for testing or internal departmental workflows.
4. **Verify Signatures:** Click **Verify** in the drawer header to inspect cryptographic integrity, signer identity, certificate chain, and timestamp status — also surfaced inside **File -> Document Properties -> Compliance & Legal**.
5. **Security Guarantee:** Private keys and passphrases stay exclusively in volatile RAM, never touch disk or logs, and are zero-wiped immediately after signing.

---

## 8. Offline OCR, Conversions & Security (`Convert`, `Protect`, `Enhance Quality`)

- **OCR — Make Searchable &amp; Editable Word Export:** Run offline Tesseract OCR (with Auto-Deskew and Smart Multi-Column Reading Order) on `All`, current, or custom page ranges. Review extracted text, **Copy Text**, **Accept & Apply Changes** (immediately editable), **Reject & Retry**, or **Close**. Exporting an OCR-processed PDF to **Word (`.docx`)** reconstructs recognized pages and objects into editable tables, styled boxes, formatted paragraphs, and non-text graphic cutouts.
- **Export Formats:**
  - **Export PDF (`.pdf`)**, **Export to Word (`.docx`)**, **Export to PowerPoint (`.pptx`)**, **Export Pages to PNG / JPG**, **Extract Text (`.txt`)** — all with All / Current / Custom page range selection.
  - **Export Tables to Excel (`.xlsx`):** Detects regular, borderless, and side-by-side tables and exports *only* detected tables with original header colors and typography plus a per-page export summary.
  - **Convert to PDF/A-2b (Archival):** Converts documents to archival ISO PDF/A-2b locally.
- **Office / HTML / MD to PDF:** Drag and drop one or many `.docx`, `.xlsx`, `.pptx`, `.html`, `.md`, `.txt`, image, or `.pdf` files into the interactive multi-file preview grid. Click any file row to enlarge its snapshot (`← Grid` returns to the split grid), drag tiles or list rows with smooth edge auto-scrolling to set merge order, drag a tile outside the box to remove it, then download or insert at a chosen page of your open PDF.
- **Permanent Redaction & Local PII Auto-Redaction (`Protect`):** Permanently strip underlying PDF text streams manually or run **Search & Auto-Redact (PII)** locally (detects emails, Luhn-verified cards, Verhoeff-verified national IDs, phones, and SSNs with selective preview before permanent purge).
- **Compare Two PDFs (`Edit -> Compare Two PDFs`):** Reports text changes, formatting updates, paragraph merges, and object edits with a structured executive export report.
- **Smart Compression & Enhance Quality:** Ratio-guided compression and 4-stage scan cleanup (deskew, contrast/denoise, binarization preview, apply).

---

## 9. Live Print Studio, Document Properties & Audit Ledger

- **Print Studio (`File -> Print` or `Ctrl+P`):** Detects local printers, displays exact page counts, and expands **More Settings** into a side-by-side **Live Print Preview** updating dynamically as you change Paper Size, Pages per Sheet, Margins, Scale, Background Graphics, Selection Only, or Custom Headers & Footers. Press `Esc` anytime to close.
- **Document Properties (`File -> Document Properties`):** Inspects ISO 32000-1 Info, Engineering dimensions, Legal Compliance (including live verified PAdES signatures), and XMP revision history.
- **Audit Ledger (`Protect -> Audit Ledger`):** Deterministic, multi-worker chronological log of all actions with zero credential or PDF-byte leakage.

---

## 10. Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl + S` | Save PDF |
| `Ctrl + Shift + S` | Save As Copy |
| `Ctrl + P` | Open Print Studio |
| `Ctrl + Z` | Undo |
| `Ctrl + Y` / `Ctrl + Shift + Z` | Redo |
| `Ctrl + F` | Find & Replace in Document |
| `Ctrl + Shift + H` | Hide / Restore Top Toolbar |
| `Esc` | Cancel active drawing/selection or close the topmost modal |

---

## 11. Licensing & Third-Party Notices

By using PDF Master Editor Pro (or optional helpers like `download_free_fonts.py`), you agree to abide by this project's **[GNU AGPL-3.0 License](../LICENSE)** and the respective licensing terms of all third-party software and font vendors listed in **[NOTICE](../NOTICE)** and **[THIRD_PARTY_LICENSES.md](../THIRD_PARTY_LICENSES.md)**.
