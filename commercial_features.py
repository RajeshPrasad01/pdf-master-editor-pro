#!/usr/bin/env python3
"""
Commercial PDF Feature Suite Backend Module for PDF Master Editor Pro.
Provides offline, security-hardened API handlers for all 10 commercial features:
  1. Offline OCR (Tesseract CLI / Windows native WinRT OCR) + Scanned/Form/TOC detection
  2. Interactive AcroForm field extraction, filling & optional flattening
  3. Dynamic Headers, Footers & Bates Numbering (apply & remove)
  4. Visual Page Cropping, Auto-Trim White Margins & OpenCV Auto-Deskew
  5. Business Stamps & Arrow Callouts (native vector/canvas support)
  6. Split/Extract Pages, PDF -> Word (.docx), PDF -> Excel (.xlsx), PNG/JPG export, Images -> PDF
  7. Visual Side-by-Side PDF Comparison (word diff + pixel diff bounding boxes)
  8. Native Bookmarks (TOC) Editor & Clickable Hyperlink / Page-Jump Tool
  9. One-Click Flatten PDF & Privacy Metadata Sanitizer (with live audit)
 10. Document-Wide Find & Replace + Batch Multi-PDF Studio (ZIP export)
"""

import base64
import datetime
import difflib
import gc
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from xml.sax.saxutils import escape as xml_escape

import pymupdf as fitz  # PyMuPDF
from PIL import Image, ImageChops, ImageFile, ImageOps

# Prevent Pillow 'broken data stream when writing image file' OSError
ImageFile.MAXBLOCK = max(getattr(ImageFile, 'MAXBLOCK', 65536), 8 * 1024 * 1024)
ImageFile.LOAD_TRUNCATED_IMAGES = True


def _safe_find_tables(page, **kwargs):
    """Run page.find_tables() via shared layout helper."""
    import layout_container_engine as _lce_t
    return _lce_t.safe_find_tables(page, **kwargs)

try:
    import numpy as np
except ImportError:
    np = None

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import openpyxl
    from openpyxl.styles import Font as XLFont, PatternFill as XLFill, Alignment as XLAlign, Border as XLBorder, Side as XLSide
except ImportError:
    openpyxl = None

try:
    import compress_pdf as compress_mod
except ImportError:
    compress_mod = None

LOGGER = logging.getLogger("pdfeditor.commercial")
if not LOGGER.handlers:
    LOGGER.addHandler(logging.NullHandler())

COMMERCIAL_ROUTES = {
    '/api/detect-scanned',
    '/api/ocr-pdf',
    '/api/extract-all-text',
    '/api/form-fields/extract',
    '/api/form-fields/save',
    '/api/forms/build',
    '/api/headers-footers',
    '/api/crop-pages',
    '/api/deskew-pages',
    '/api/split-extract',
    '/api/export-docx',
    '/api/export-xlsx',
    '/api/detect-page-tables',
    '/api/export-images',
    '/api/images-to-pdf',
    '/api/compare-pdfs',
    '/api/bookmarks/get',
    '/api/bookmarks/set',
    '/api/bookmarks/auto-generate',
    '/api/user-bookmarks/set',
    '/api/toc/insert-page',
    '/api/toc/remove-page',
    '/api/links/add',
    '/api/inspect-metadata',
    '/api/flatten-sanitize',
    '/api/search-pdf',
    '/api/search-replace-pdf',
    '/api/batch-process',
    '/api/enhance-pdf',
    '/api/page-background',
    '/api/document-colors',
    '/api/insert-blank-page',
}

_XML_ILLEGAL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\ud800-\udfff\ufffe\uffff]')


def _sanitize_xml_text(val) -> str:
    """Strip XML 1.0 / OpenXML illegal control characters so Word (.docx) & Excel (.xlsx) never fail to open."""
    if val is None:
        return ''
    return _XML_ILLEGAL_RE.sub('', str(val))

# ed PowerShell script for Windows native WinRT OCR
_WINRT_OCR_PS1 = r'''
param(
    [Parameter(Mandatory=$true)][string]$ImagePath,
    [string]$LangTag = "en-US",
    [Parameter(Mandatory=$true)][string]$OutJsonPath
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$fullPath = (Resolve-Path -LiteralPath $ImagePath).Path
$bytes = [System.IO.File]::ReadAllBytes($fullPath)
$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$writer = [Windows.Storage.Streams.DataWriter]::new($stream.GetOutputStreamAt(0))
$writer.WriteBytes($bytes)
$null = Await-WinRT ($writer.StoreAsync()) ([System.UInt32])
$null = Await-WinRT ($writer.FlushAsync()) ([System.Boolean])
$writer.DetachStream() | Out-Null
$writer.Dispose()
$stream.Seek(0)
$decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

$engine = $null
try {
    $langObj = [Windows.Globalization.Language]::new($LangTag)
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($langObj)) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langObj)
    }
} catch {
    $engine = $null
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    $avail = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
    if ($avail.Count -gt 0) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($avail[0])
    }
}
if ($null -eq $engine) {
    throw "No Windows OCR language pack available."
}

$ocrResult = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$words = New-Object System.Collections.ArrayList
$linesOut = New-Object System.Collections.ArrayList
foreach ($line in $ocrResult.Lines) {
    $cleanLine = ($line.Text -replace '[\x00-\x1F]', ' ').Trim()
    if ($cleanLine.Length -gt 0) { $null = $linesOut.Add($cleanLine) }
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        $cleanWord = ($w.Text -replace '[\x00-\x1F]', ' ').Trim()
        if ($cleanWord.Length -eq 0) { continue }
        $null = $words.Add(@{
            text = $cleanWord
            x = [Math]::Round([double]$r.X, 2)
            y = [Math]::Round([double]$r.Y, 2)
            w = [Math]::Round([double]$r.Width, 2)
            h = [Math]::Round([double]$r.Height, 2)
        })
    }
}
$stream.Dispose()
$outObj = @{
    text = ($linesOut -join "`n")
    words = $words
}
$jsonStr = $outObj | ConvertTo-Json -Depth 5 -Compress
[System.IO.File]::WriteAllText($OutJsonPath, $jsonStr, [System.Text.UTF8Encoding]::new($false))
'''

_OCR_CAPABILITY_CACHE = None


def _decode_b64_bytes(raw_b64: str) -> bytes:
    if not raw_b64:
        return b''
    if ',' in raw_b64[:80]:
        raw_b64 = raw_b64.split(',', 1)[1]
    return base64.b64decode(raw_b64)


def _open_pdf_bytes(pdf_bytes: bytes, password=None) -> fitz.Document:
    if not pdf_bytes:
        raise ValueError("Missing PDF bytes in request payload.")
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    if doc.needs_pass:
        if password and doc.authenticate(str(password)):
            return doc
        doc.authenticate("")
        if doc.needs_pass:
            doc.close()
            raise ValueError("PDF is password-protected; unlock it first.")
    return doc


def _save_pdf_bytes(doc: fitz.Document, garbage: int = 3, clean: bool = False) -> bytes:
    buf = io.BytesIO()
    doc.save(buf, garbage=garbage, deflate=True, clean=clean)
    return buf.getvalue()


def _parse_hex_color(hex_str: str, default=(0.15, 0.15, 0.15)):
    if not hex_str or not isinstance(hex_str, str):
        return default
    s = hex_str.strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(c * 2 for c in s)
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)
    except ValueError:
        return default


def _parse_page_range(range_str, total_pages: int, current_page_index: int = 0):
    """Parse 'all', 'current', 'even', 'odd', or '1-3, 5, 8-10' into sorted unique 0-based page indices."""
    if total_pages <= 0:
        return []
    if not range_str or str(range_str).strip().lower() == 'all':
        return list(range(total_pages))
    low = str(range_str).strip().lower()
    if low == 'current':
        idx = max(0, min(total_pages - 1, int(current_page_index or 0)))
        return [idx]
    if low == 'even':
        return [i for i in range(total_pages) if (i + 1) % 2 == 0]
    if low == 'odd':
        return [i for i in range(total_pages) if (i + 1) % 2 == 1]

    indices = set()
    for part in low.split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            pieces = part.split('-', 1)
            try:
                a = max(1, int(pieces[0].strip()))
                b = min(total_pages, int(pieces[1].strip()))
                if a > b:
                    a, b = b, a
                for p in range(a, b + 1):
                    indices.add(p - 1)
            except ValueError:
                safe_part = str(part).replace('\r', '').replace('\n', '')[:64]
                LOGGER.debug("Ignoring malformed page range segment: %s", safe_part)
        else:
            try:
                p = int(part)
                if 1 <= p <= total_pages:
                    indices.add(p - 1)
            except ValueError:
                safe_part = str(part).replace('\r', '').replace('\n', '')[:64]
                LOGGER.debug("Ignoring non-integer page number: %s", safe_part)
    return sorted(indices)


def _detect_ocr_capability():
    """Detect available offline OCR engine (Tesseract CLI first, then Windows WinRT OCR)."""
    global _OCR_CAPABILITY_CACHE
    if _OCR_CAPABILITY_CACHE is not None:
        return _OCR_CAPABILITY_CACHE

    tess = shutil.which("tesseract")
    if tess:
        _OCR_CAPABILITY_CACHE = (True, "tesseract", tess)
        return _OCR_CAPABILITY_CACHE

    if sys.platform == "win32":
        pwsh = shutil.which("powershell") or shutil.which("powershell.exe")
        if pwsh:
            try:
                probe = subprocess.run(
                    [
                        pwsh, "-NoProfile", "-NonInteractive", "-Command",
                        "[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime] | Out-Null; "
                        "([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | Measure-Object).Count"
                    ],
                    capture_output=True, text=True, timeout=8, shell=False
                )
                count_str = (probe.stdout or "").strip()
                if probe.returncode == 0 and count_str.isdigit() and int(count_str) > 0:
                    _OCR_CAPABILITY_CACHE = (True, "windows_ocr", pwsh)
                    return _OCR_CAPABILITY_CACHE
            except Exception as exc:
                LOGGER.warning("Windows OCR capability probe failed: %s", exc)

    _OCR_CAPABILITY_CACHE = (False, "none", None)
    return _OCR_CAPABILITY_CACHE


_DEVANAGARI_FONT_CACHE = None


def _find_devanagari_font_file():
    """Locate an installed Devanagari / Hindi TrueType/OpenType font across Linux (Ubuntu) & Windows."""
    global _DEVANAGARI_FONT_CACHE
    if _DEVANAGARI_FONT_CACHE is not None:
        return _DEVANAGARI_FONT_CACHE or None

    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        # Local bundled fonts/
        os.path.join(script_dir, "fonts", "NotoSansDevanagari-Regular.ttf"),
        os.path.join(script_dir, "fonts", "NotoSerifDevanagari-Regular.ttf"),
        os.path.join(script_dir, "fonts", "Lohit-Devanagari.ttf"),
        # Ubuntu / Debian standard paths
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerifDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
        "/usr/share/fonts/truetype/Gargi/Gargi.ttf",
        "/usr/share/fonts/truetype/samyak-fonts/Samyak-Devanagari.ttf",
        "/usr/share/fonts/truetype/deva/Nakula.ttf",
        "/usr/share/fonts/truetype/deva/Sahadeva.ttf",
        # Windows standard paths
        os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", "Nirmala.ttc"),
        os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", "mangal.ttf"),
        os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", "kokila.ttf"),
        os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", "aparaj.ttf"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            _DEVANAGARI_FONT_CACHE = p
            return p

    # Fallback recursive scan on Linux /usr/share/fonts for any
    for root_dir in (os.path.join(script_dir, "fonts"), "/usr/share/fonts", "/usr/local/share/fonts"):
        if not os.path.isdir(root_dir):
            continue
        for r_dir, _, files in os.walk(root_dir):
            for fn in files:
                low = fn.lower()
                if low.endswith((".ttf", ".otf", ".ttc")) and any(
                    tok in low for tok in ("devanagari", "deva", "nirmala", "mangal", "lohit-deva", "gargi")
                ) and "bold" not in low:
                    full_p = os.path.join(r_dir, fn)
                    _DEVANAGARI_FONT_CACHE = full_p
                    return full_p

    _DEVANAGARI_FONT_CACHE = ""
    return None


def _run_tesseract_words(tess_exe: str, png_path: str, lang: str = "eng"):
    tess_lang_map = {
        "en": "eng",
        "en-us": "eng",
        "en-gb": "eng",
        "eng": "eng",
        "hi": "hin",
        "hi-in": "hin",
        "hin": "hin",
        "eng+hin": "eng+hin",
        "hin+eng": "eng+hin",
        "fra": "fra",
        "fr-fr": "fra",
        "deu": "deu",
        "de-de": "deu",
        "spa": "spa",
        "es-es": "spa",
    }
    raw_l = str(lang or "eng").strip().lower()
    mapped = tess_lang_map.get(raw_l)
    if mapped:
        clean_lang = mapped
    else:
        clean_lang = re.sub(r'[^a-zA-Z0-9_+]', '', str(lang or "eng")) or "eng"

    def _invoke_tess(psm_mode: str):
        r = subprocess.run(
            [tess_exe, png_path, "stdout", "-l", clean_lang, "--oem", "1", "--psm", psm_mode, "tsv"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, shell=False
        )
        if r.returncode != 0:
            err_txt = (r.stderr or "").strip()
            if "Failed loading language" in err_txt and "hin" in clean_lang:
                raise RuntimeError(
                    "Hindi OCR language support is not enabled on this server. Please choose another available language or contact your administrator."
                )
            raise RuntimeError(f"Tesseract failed: {err_txt[:240]}")
        w_out = []
        for line in r.stdout.splitlines()[1:]:
            cols = line.split('\t')
            if len(cols) >= 12:
                txt = cols[11].strip()
                if not txt:
                    continue
                try:
                    x = float(cols[6])
                    y = float(cols[7])
                    w = float(cols[8])
                    h = float(cols[9])
                    conf = float(cols[10]) if cols[10] not in ('', '-1') else 50.0
                except ValueError:
                    continue
                if conf < 15.0:
                    continue
                w_out.append({"text": txt, "x": x, "y": y, "w": w, "h": h, "conf": conf})
        return w_out

    # Automatic multi-PSM recall: try auto page segmentation (3), then
    best_words = _invoke_tess("3")
    if len(best_words) < 6:
        for alt_psm in ("6", "11"):
            try:
                cand = _invoke_tess(alt_psm)
                if len(cand) > len(best_words):
                    best_words = cand
                if len(best_words) >= 15:
                    break
            except Exception:
                continue
    full_text = " ".join(w["text"] for w in best_words)
    return full_text, best_words


def _run_windows_ocr_words(pwsh_exe: str, png_path: str, lang: str = "en-US"):
    lang_map = {
        "eng": "en-US",
        "en": "en-US",
        "en-us": "en-US",
        "en-gb": "en-GB",
        "hin": "hi-IN",
        "hi": "hi-IN",
        "hi-in": "hi-IN",
        "eng+hin": "hi-IN",
        "hin+eng": "hi-IN",
        "fra": "fr-FR",
        "deu": "de-DE",
        "spa": "es-ES",
    }
    tag = lang_map.get(str(lang or "en-US").lower(), "en-US")
    ps1_path = None
    out_json_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".ps1", delete=False, encoding="utf-8") as tf:
            tf.write(_WINRT_OCR_PS1)
            ps1_path = tf.name
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as jf:
            out_json_path = jf.name
        res = subprocess.run(
            [pwsh_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps1_path, png_path, tag, out_json_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, shell=False
        )
        if res.returncode != 0:
            raise RuntimeError(f"Windows OCR failed: {(res.stderr or res.stdout or '').strip()[:280]}")
        if not os.path.exists(out_json_path):
            return "", []
        with open(out_json_path, "r", encoding="utf-8-sig", errors="replace") as rf:
            raw_out = rf.read().strip()
        if not raw_out:
            return "", []
        # Strip any stray ASCII control characters outside standard JSON
        safe_json = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', ' ', raw_out)
        parsed = json.loads(safe_json, strict=False)
        words_raw = parsed.get("words") or []
        if isinstance(words_raw, dict):
            words_raw = [words_raw]
        return str(parsed.get("text") or ""), words_raw
    finally:
        for fp in (ps1_path, out_json_path):
            if fp and os.path.exists(fp):
                try:
                    os.remove(fp)
                except OSError as exc:
                    LOGGER.debug("Cleanup temp OCR file notice: %s", exc)


def _order_quad_points(pts):
    """Order 4 (x, y) corner points as [top-left, top-right, bottom-right, bottom-left]."""
    pts = np.array(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(-1)
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(diff)]
    bl = pts[np.argmax(diff)]
    return np.array([tl, tr, br, bl], dtype=np.float32)


def _detect_paper_quads(rgb_arr, max_docs=4):
    """
    Detect ONE OR MULTIPLE bright/neutral paper document sheets sitting on a darker or colored
    desk/table/scanner surface (even when embedded inside a white A4 PDF page!).
    Returns list of dicts [{ 'quad': 4x2 float32, 'angle': deg, 'area_ratio': float }, ...]
    ordered cleanly top-to-bottom, left-to-right.
    """
    if np is None or cv2 is None:
        return []
    full_h, full_w = rgb_arr.shape[:2]
    if full_h < 80 or full_w < 80:
        return []

    # Strip any pure-white PDF page letterbox margins so we analyze the
    gray_full = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY)
    non_pure_white = gray_full < 248
    ys_nz, xs_nz = np.where(non_pure_white)
    if xs_nz.size < 400 or ys_nz.size < 400:
        return []
    ox0 = max(0, int(xs_nz.min()))
    oy0 = max(0, int(ys_nz.min()))
    ox1 = min(full_w, int(xs_nz.max()) + 1)
    oy1 = min(full_h, int(ys_nz.max()) + 1)
    roi = rgb_arr[oy0:oy1, ox0:ox1]
    h, w = roi.shape[:2]
    if h < 80 or w < 80:
        return []

    scale = min(1.0, 960.0 / float(max(h, w)))
    sw = max(40, int(round(w * scale)))
    sh = max(40, int(round(h * scale)))
    small = cv2.resize(roi, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1.0 else roi

    # Compare outer photo frame (desk/surface) vs bright neutral paper
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB)
    L = lab[:, :, 0].astype(np.float32)
    S = hsv[:, :, 1].astype(np.float32)

    rim = max(4, int(min(sw, sh) * 0.025))
    border_mask = np.zeros((sh, sw), dtype=bool)
    border_mask[:rim, :] = True
    border_mask[-rim:, :] = True
    border_mask[:, :rim] = True
    border_mask[:, -rim:] = True

    interior = L[int(sh * 0.12):int(sh * 0.88), int(sw * 0.12):int(sw * 0.88)]
    paper_l = float(np.percentile(interior, 78))
    border_l = float(np.median(L[border_mask]))
    interior_s = float(np.percentile(S[int(sh * 0.12):int(sh * 0.88), int(sw * 0.12):int(sw * 0.88)], 35))
    border_s = float(np.median(S[border_mask]))

    contrast_l = paper_l - border_l
    contrast_s = border_s - interior_s
    if contrast_l < 12.0 and contrast_s < 16.0:
        return []

    # Build clean paper mask handling BOTH shadowed neutral paper on
    if contrast_s >= 14.0:
        s_thresh = min(82.0, max(interior_s + 22.0, interior_s + contrast_s * 0.45))
        l_floor = max(48.0, min(border_l - 12.0, paper_l - 95.0))
        paper_mask = ((S <= s_thresh) & (L >= l_floor)).astype(np.uint8) * 255
    else:
        l_thresh = max(border_l + contrast_l * 0.34, paper_l - 75.0)
        paper_mask = (L >= l_thresh).astype(np.uint8) * 255

    # Close internal ink/table gaps without fusing two separate
    k_close = cv2.getStructuringElement(cv2.MORPH_RECT, (17, 17))
    k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    paper_mask = cv2.morphologyEx(paper_mask, cv2.MORPH_CLOSE, k_close, iterations=2)
    paper_mask = cv2.morphologyEx(paper_mask, cv2.MORPH_OPEN, k_open, iterations=1)

    fc_res = cv2.findContours(paper_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = fc_res[0] if len(fc_res) == 2 else fc_res[1]
    if not contours:
        return []

    img_area = float(sw * sh)
    # Sort largest contours first and keep distinct non-overlapping documents
    sorted_cnts = sorted(contours, key=cv2.contourArea, reverse=True)
    detected = []
    accepted_boxes = []

    for cnt in sorted_cnts[:10]:
        area = float(cv2.contourArea(cnt))
        area_ratio = area / max(1.0, img_area)
        if area_ratio < 0.08 or area_ratio > 0.99:
            continue
        bx, by, bw_c, bh_c = cv2.boundingRect(cnt)
        # Skip if mostly overlapping an already accepted larger sheet
        overlapped = False
        for ax, ay, aw, ah in accepted_boxes:
            ix0, iy0 = max(bx, ax), max(by, ay)
            ix1, iy1 = min(bx + bw_c, ax + aw), min(by + bh_c, ay + ah)
            if ix1 > ix0 and iy1 > iy0:
                inter_a = float((ix1 - ix0) * (iy1 - iy0))
                if inter_a / max(1.0, float(bw_c * bh_c)) > 0.45:
                    overlapped = True
                    break
        if overlapped:
            continue

        hull = cv2.convexHull(cnt)
        peri = cv2.arcLength(hull, True)
        quad = None
        for eps_f in (0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.065):
            approx = cv2.approxPolyDP(hull, eps_f * peri, True)
            pts_a = np.asarray(approx, dtype=np.float32).reshape(-1, 2)
            if len(pts_a) == 4:
                quad = pts_a
                break
        if quad is None:
            rect = cv2.minAreaRect(hull)
            quad = np.asarray(cv2.boxPoints(rect), dtype=np.float32).reshape(4, 2)

        ordered = _order_quad_points(quad)
        top_w = float(np.linalg.norm(ordered[1] - ordered[0]))
        bot_w = float(np.linalg.norm(ordered[2] - ordered[3]))
        left_h = float(np.linalg.norm(ordered[3] - ordered[0]))
        right_h = float(np.linalg.norm(ordered[2] - ordered[1]))
        if min(top_w, bot_w) < sw * 0.14 or min(left_h, right_h) < sh * 0.14:
            continue

        top_ang = math.degrees(math.atan2(ordered[1][1] - ordered[0][1], ordered[1][0] - ordered[0][0]))
        bot_ang = math.degrees(math.atan2(ordered[2][1] - ordered[3][1], ordered[2][0] - ordered[3][0]))
        left_ang = math.degrees(math.atan2(ordered[3][0] - ordered[0][0], ordered[3][1] - ordered[0][1]))
        right_ang = math.degrees(math.atan2(ordered[2][0] - ordered[1][0], ordered[2][1] - ordered[1][1]))
        max_edge_tilt = max(abs(top_ang), abs(bot_ang), abs(left_ang), abs(right_ang))

        full_quad = ordered / float(scale)
        full_quad[:, 0] = np.clip(full_quad[:, 0] + ox0, 0, full_w - 1)
        full_quad[:, 1] = np.clip(full_quad[:, 1] + oy0, 0, full_h - 1)

        accepted_boxes.append((bx, by, bw_c, bh_c))
        detected.append({
            'quad': full_quad,
            'angle': round(max_edge_tilt, 2),
            'area_ratio': round(area_ratio, 3),
            'cx': float(full_quad[:, 0].mean()),
            'cy': float(full_quad[:, 1].mean()),
        })
        if len(detected) >= max_docs:
            break

    # If a single dominant full-sheet exists (>45% area), drop tiny
    if len(detected) > 1:
        max_ar = max(d['area_ratio'] for d in detected)
        detected = [d for d in detected if d['area_ratio'] >= max(0.08, max_ar * 0.22)]

    # Order naturally: reading order (top-to-bottom bands, then left-to-right)
    detected.sort(key=lambda d: (round(d['cy'] / max(1.0, full_h * 0.28)), d['cx']))
    return detected


def _detect_paper_quad(rgb_arr):
    """Single-document compatibility wrapper returning primary detected paper sheet."""
    quads = _detect_paper_quads(rgb_arr, max_docs=1)
    return quads[0] if quads else None


def _warp_paper_quad(rgb_arr, quad, trim_border_pct=0.007):
    """Apply crisp perspective dewarp + tiny inward inset to remove every trace of brown desk border."""
    tl, tr, br, bl = quad
    w_top = float(np.linalg.norm(tr - tl))
    w_bot = float(np.linalg.norm(br - bl))
    h_left = float(np.linalg.norm(bl - tl))
    h_right = float(np.linalg.norm(br - tr))
    dst_w = max(100, int(round(max(w_top, w_bot))))
    dst_h = max(100, int(round(max(h_left, h_right))))

    dst_pts = np.array([[0, 0], [dst_w - 1, 0], [dst_w - 1, dst_h - 1], [0, dst_h - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(quad.astype(np.float32), dst_pts)
    warped = cv2.warpPerspective(rgb_arr, M, (dst_w, dst_h), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))

    # Strip tiny outer edge fringe (~0.7%) so zero dark shadow / wooden
    if trim_border_pct > 0 and dst_w > 160 and dst_h > 160:
        ix = max(2, int(round(dst_w * trim_border_pct)))
        iy = max(2, int(round(dst_h * trim_border_pct)))
        warped = warped[iy:dst_h - iy, ix:dst_w - ix]
    return warped


def _clean_scan_illumination(pil_img: Image.Image) -> Image.Image:
    """
    Google-Scan style Lab L-channel illumination normalization:
    Evens out camera shadows & gray paper cast into crisp white paper while preserving
    100% of original ink colors (blue pen signatures, hospital logos, stamps, barcodes).
    """
    if np is None or cv2 is None:
        return pil_img
    try:
        rgb = np.array(pil_img.convert("RGB"))
        h, w = rgb.shape[:2]
        if h < 80 or w < 80:
            return pil_img
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
        L = lab[:, :, 0].astype(np.float32)
        # Only whiten if paper looks noticeably shadowed/dim
        p85 = float(np.percentile(L, 85))
        if p85 >= 242.0:
            return pil_img
        # Estimate smooth paper lighting surface at low resolution for speed
        sc = min(1.0, 400.0 / float(max(h, w)))
        sw = max(20, int(round(w * sc)))
        sh = max(20, int(round(h * sc)))
        L_small = cv2.resize(L, (sw, sh), interpolation=cv2.INTER_AREA)
        k_sz = max(15, (min(sw, sh) // 12) | 1)
        k_el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
        bg_small = cv2.morphologyEx(L_small, cv2.MORPH_CLOSE, k_el)
        bg_small = cv2.GaussianBlur(bg_small, (0, 0), sigmaX=max(5.0, k_sz * 0.45))
        bg_full = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)
        # Normalize L smoothly against local paper illumination
        ratio = L / np.maximum(bg_full, 40.0)
        # Gentle white-point lift keeping dark text/ink deeply contrasted
        L_norm = np.clip((ratio - 0.12) / 0.86 * 255.0, 0.0, 255.0)
        # Blend 82% normalized + 18% original L so subtle halftones & logos
        L_out = np.clip(L_norm * 0.82 + L * 0.18, 0.0, 255.0).astype(np.uint8)
        lab[:, :, 0] = L_out
        clean_rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
        return Image.fromarray(clean_rgb, mode="RGB")
    except Exception:
        return pil_img


def _prepare_ocr_contrast_image(pil_img: Image.Image) -> Image.Image:
    """
    Produces a dedicated high-contrast temporary grayscale image for OCR recognition only
    (does NOT modify the visible color PDF page).
    Polarity-aware: detects dark-background colored boxes (e.g., white text on dark-red/navy
    banners) via local median background and cleanly inverts ONLY those dark regions into
    razor-sharp black text on pure white so Tesseract & Windows OCR never misread or bleach them!
    """
    if np is None or cv2 is None:
        return pil_img
    try:
        gray = np.array(pil_img.convert("L"))
        h, w = gray.shape[:2]
        if h < 60 or w < 60:
            return pil_img

        # Estimate true local background luminance via downscaled median filter
        sc = min(1.0, 320.0 / float(max(h, w)))
        sw = max(24, int(round(w * sc)))
        sh = max(24, int(round(h * sc)))
        g_sm = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA)
        k_med = max(11, (min(sw, sh) // 16) | 1)
        if k_med > 31:
            k_med = 31
        bg_med_sm = cv2.medianBlur(g_sm, k_med)
        bg_med = cv2.resize(bg_med_sm, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)

        # Light regions: gentle illumination normalization against paper
        light_norm = np.clip((gray.astype(np.float32) / np.maximum(bg_med, 125.0)) * 246.0, 0.0, 255.0)

        # Dark colored regions (e.g
        inv_gray = 255.0 - gray.astype(np.float32)
        inv_bg = np.maximum(255.0 - bg_med, 125.0)
        dark_inv_norm = np.clip((inv_gray / inv_bg) * 246.0, 0.0, 255.0)

        # Smooth blend mask for dark boxes (bg_med < 118) vs light paper
        dark_mask = (bg_med < 118.0).astype(np.uint8) * 255
        if np.any(dark_mask > 0):
            dark_mask = cv2.morphologyEx(dark_mask, cv2.MORPH_OPEN, np.ones((5, 5), dtype=np.uint8))
            dil_px = max(9, int(round(min(h, w) * 0.012)) | 1)
            dark_mask = cv2.dilate(dark_mask, np.ones((dil_px, dil_px), dtype=np.uint8), iterations=1)
            # Restrict dilated mask strictly to pixels that are actually inside
            dark_alpha = cv2.GaussianBlur(dark_mask.astype(np.float32) / 255.0, (5, 5), 0)
            combined = (dark_alpha * dark_inv_norm + (1.0 - dark_alpha) * light_norm).astype(np.uint8)
        else:
            combined = light_norm.astype(np.uint8)

        # Gentle unsharp mask for crisp 7pt-11pt characters without ringing halos
        blur = cv2.GaussianBlur(combined, (0, 0), 0.9)
        sharp = cv2.addWeighted(combined, 1.25, blur, -0.25, 0)
        return Image.fromarray(sharp, mode="L").convert("RGB")
    except Exception:
        return pil_img


def _compose_docs_single_page(doc_imgs: list) -> Image.Image:
    """
    Packs 2+ straightened documents detected on a single photo onto ONE crisp white page,
    automatically picking side-by-side vs stacked layout for maximum legibility.
    """
    if not doc_imgs:
        return None
    if len(doc_imgs) == 1:
        return doc_imgs[0]

    gap = 28
    pad = 24
    # Evaluate horizontal side-by-side vs vertical stack on A4 proportions
    target_dim = max(1200, min(2200, max(max(im.width, im.height) for im in doc_imgs)))

    # Option A: Stacked vertically (normalized width = target_dim)
    v_scaled = []
    v_h_total = pad * 2 + gap * (len(doc_imgs) - 1)
    for im in doc_imgs:
        sc = target_dim / float(max(1, im.width))
        nw, nh = target_dim, max(100, int(round(im.height * sc)))
        v_scaled.append(im.resize((nw, nh), Image.LANCZOS))
        v_h_total += nh
    v_w_total = target_dim + pad * 2
    v_aspect = max(v_w_total, v_h_total) / float(max(1, min(v_w_total, v_h_total)))

    # Option B: Side-by-side horizontally (normalized height = target_dim)
    h_scaled = []
    h_w_total = pad * 2 + gap * (len(doc_imgs) - 1)
    for im in doc_imgs:
        sc = target_dim / float(max(1, im.height))
        nw, nh = max(100, int(round(im.width * sc))), target_dim
        h_scaled.append(im.resize((nw, nh), Image.LANCZOS))
        h_w_total += nw
    h_h_total = target_dim + pad * 2
    h_aspect = max(h_w_total, h_h_total) / float(max(1, min(h_w_total, h_h_total)))

    # Pick whichever layout is closer to a standard page ratio (~1.35–1.45)
    if abs(h_aspect - 1.414) <= abs(v_aspect - 1.414):
        canvas = Image.new("RGB", (h_w_total, h_h_total), (255, 255, 255))
        cur_x = pad
        for im in h_scaled:
            canvas.paste(im, (cur_x, pad))
            cur_x += im.width + gap
        return canvas
    else:
        canvas = Image.new("RGB", (v_w_total, v_h_total), (255, 255, 255))
        cur_y = pad
        for im in v_scaled:
            canvas.paste(im, (pad, cur_y))
            cur_y += im.height + gap
        return canvas


def _analyze_scan_structure(pil_img: Image.Image, words: list, sx_pdf: float, sy_pdf: float, docs_detected: int = 1) -> dict:
    """
    Deep Scan Document Intelligence:
    Detects ruled tables (with row/column estimates), handwritten blue/ink signatures & notes,
    and logos/barcodes/graphic regions on a scanned document image.
    """
    result = {
        'documentsDetected': max(1, int(docs_detected or 1)),
        'wordsRecognized': len(words or []),
        'tablesDetected': 0,
        'signaturesDetected': 0,
        'graphicsDetected': 0,
        'tables': [],
        'signatures': [],
        'graphics': [],
    }
    if np is None or cv2 is None:
        return result

    try:
        rgb = np.array(pil_img.convert("RGB"))
        h, w = rgb.shape[:2]
        if h < 100 or w < 100:
            return result
        sc = min(1.0, 1100.0 / float(max(h, w)))
        sw = max(60, int(round(w * sc)))
        sh = max(60, int(round(h * sc)))
        small_rgb = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA) if sc < 1.0 else rgb
        gray = cv2.cvtColor(small_rgb, cv2.COLOR_RGB2GRAY)
        bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 10)

        # 1. Ruled Table Detection (horizontal + vertical line intersections)
        hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, sw // 16), 1))
        vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, sh // 20)))
        h_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
        v_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)
        grid = cv2.add(h_lines, v_lines)
        grid_closed = cv2.dilate(grid, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)), iterations=1)
        fc_t = cv2.findContours(grid_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        t_cnts = fc_t[0] if len(fc_t) == 2 else fc_t[1]
        table_boxes = []
        for cnt in t_cnts:
            tx, ty, tw, th = cv2.boundingRect(cnt)
            if tw < sw * 0.25 or th < sh * 0.04:
                continue
            # Must contain BOTH horizontal and vertical lines
            roi_h = h_lines[ty:ty + th, tx:tx + tw]
            roi_v = v_lines[ty:ty + th, tx:tx + tw]
            if int((roi_h > 0).sum()) < tw * 0.8 or int((roi_v > 0).sum()) < th * 0.6:
                continue
            # Estimate rows/cols from horizontal/vertical line peaks
            row_proj = (roi_h.sum(axis=1) > (tw * 255 * 0.22)).astype(np.uint8)
            col_proj = (roi_v.sum(axis=0) > (th * 255 * 0.22)).astype(np.uint8)
            h_runs = max(1, int(np.sum(np.diff(np.concatenate([[0], row_proj, [0]])) == 1)) - 1)
            v_runs = max(1, int(np.sum(np.diff(np.concatenate([[0], col_proj, [0]])) == 1)) - 1)
            table_boxes.append((tx, ty, tw, th))
            result['tables'].append({
                'bbox': [
                    round((tx / sc) * sx_pdf, 1),
                    round((ty / sc) * sy_pdf, 1),
                    round(((tx + tw) / sc) * sx_pdf, 1),
                    round(((ty + th) / sc) * sy_pdf, 1),
                ],
                'rows': h_runs,
                'cols': v_runs,
            })
        result['tablesDetected'] = len(result['tables'])

        # 2. Handwritten Ink Signatures & Notes Detection
        hsv = cv2.cvtColor(small_rgb, cv2.COLOR_RGB2HSV)
        H_ch, S_ch, V_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        # Pen blue/indigo/violet ink mask
        blue_ink = ((H_ch >= 92) & (H_ch <= 145) & (S_ch >= 52) & (V_ch <= 205)).astype(np.uint8) * 255
        blue_ink = cv2.morphologyEx(blue_ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (37, 17)))
        fc_s = cv2.findContours(blue_ink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        s_cnts = fc_s[0] if len(fc_s) == 2 else fc_s[1]
        for cnt in s_cnts:
            sx_b, sy_b, sw_b, sh_b = cv2.boundingRect(cnt)
            if sw_b >= sw * 0.05 and sh_b >= sh * 0.015 and (sw_b * sh_b) >= 420:
                result['signatures'].append({
                    'bbox': [
                        round((sx_b / sc) * sx_pdf, 1),
                        round((sy_b / sc) * sy_pdf, 1),
                        round(((sx_b + sw_b) / sc) * sx_pdf, 1),
                        round(((sy_b + sh_b) / sc) * sy_pdf, 1),
                    ],
                    'kind': 'handwritten_ink',
                })
        result['signaturesDetected'] = len(result['signatures'])

        # 3. Logos, Barcodes & Non-Text Visual Graphics
        non_text_mask = bw.copy()
        non_text_mask[grid_closed > 0] = 0
        non_text_mask[blue_ink > 0] = 0
        # Mask out OCR text boxes
        for w_it in (words or []):
            wx0 = max(0, int(w_it.get("x", 0) * sc) - 4)
            wy0 = max(0, int(w_it.get("y", 0) * sc) - 4)
            wx1 = min(sw, int((w_it.get("x", 0) + w_it.get("w", 0)) * sc) + 4)
            wy1 = min(sh, int((w_it.get("y", 0) + w_it.get("h", 0)) * sc) + 4)
            non_text_mask[wy0:wy1, wx0:wx1] = 0
        non_text_mask = cv2.morphologyEx(non_text_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11)))
        non_text_mask = cv2.morphologyEx(non_text_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
        fc_g = cv2.findContours(non_text_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        g_cnts = fc_g[0] if len(fc_g) == 2 else fc_g[1]
        for cnt in g_cnts:
            gx, gy, gw, gh = cv2.boundingRect(cnt)
            if gw >= 22 and gh >= 16 and (gw * gh) >= 550 and (gw * gh) < (sw * sh * 0.35):
                fill_density = float((non_text_mask[gy:gy + gh, gx:gx + gw] > 0).sum()) / float(max(1, gw * gh))
                if fill_density >= 0.18:
                    result['graphics'].append({
                        'bbox': [
                            round((gx / sc) * sx_pdf, 1),
                            round((gy / sc) * sy_pdf, 1),
                            round(((gx + gw) / sc) * sx_pdf, 1),
                            round(((gy + gh) / sc) * sy_pdf, 1),
                        ],
                        'kind': 'barcode_or_logo',
                    })
        result['graphicsDetected'] = len(result['graphics'])
    except Exception as exc_an:
        LOGGER.debug("Scan structure analysis notice: %s", exc_an)

    return result


def _compute_skew_angle(gray_arr) -> float:
    """
    Estimate document content/text skew angle in degrees within [-15, 15].
    Explicitly ignores outer image borders (6% margin) so a straight photo border NEVER masks a tilted document!
    """
    if np is None:
        return 0.0
    h, w = gray_arr.shape[:2]
    if h < 60 or w < 60:
        return 0.0

    # Downscale for speed while keeping line orientation crisp
    scale = min(1.0, 1000.0 / max(h, w))
    if scale < 1.0 and cv2 is not None:
        small = cv2.resize(gray_arr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        small = gray_arr

    if cv2 is not None:
        sh, sw = small.shape[:2]
        # Crop inner 88% so straight outer JPEG/PDF frame borders NEVER
        my, mx = max(6, int(sh * 0.06)), max(6, int(sw * 0.06))
        inner = small[my:sh - my, mx:sw - mx]
        if inner.shape[0] < 40 or inner.shape[1] < 40:
            inner = small

        # Adaptive threshold works cleanly even on uneven camera lighting /
        blur = cv2.GaussianBlur(inner, (3, 3), 0)
        bw = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 11)

        # Normalize HoughLinesP output across all OpenCV / NumPy versions
        def _iter_hough_segments(lines_arr, limit=150):
            if lines_arr is None:
                return []
            arr = np.asarray(lines_arr)
            if arr.size < 4 or (arr.size % 4) != 0:
                return []
            return [
                (int(seg[0]), int(seg[1]), int(seg[2]), int(seg[3]))
                for seg in arr.reshape(-1, 4)[:limit]
            ]

        # 1. Measure angles of horizontal ruled lines & dilated text rows
        angles = []
        # Raw horizontal ruled lines (receipt dividers, table borders)
        raw_lines = cv2.HoughLinesP(bw, 1, np.pi / 720.0, threshold=70, minLineLength=max(45, int(inner.shape[1] * 0.16)), maxLineGap=10)
        for x1, y1, x2, y2 in _iter_hough_segments(raw_lines, 150):
            dx = x2 - x1
            dy = y2 - y1
            if abs(dx) < 30:
                continue
            ang = math.degrees(math.atan2(dy, dx))
            if -15.0 <= ang <= 15.0:
                angles.append(ang)

        # Dilated text bands
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (23, 3))
        dilated = cv2.dilate(bw, kernel, iterations=1)
        txt_lines = cv2.HoughLinesP(dilated, 1, np.pi / 720.0, threshold=60, minLineLength=max(40, int(inner.shape[1] * 0.14)), maxLineGap=12)
        for x1, y1, x2, y2 in _iter_hough_segments(txt_lines, 150):
            dx = x2 - x1
            dy = y2 - y1
            if abs(dx) < 25:
                continue
            ang = math.degrees(math.atan2(dy, dx))
            if -15.0 <= ang <= 15.0:
                angles.append(ang)

        # Require strong multi-line consensus (>= 5 segments with tight IQR <
        if len(angles) >= 5:
            arr_a = np.asarray(angles, dtype=np.float64)
            q25, med, q75 = np.percentile(arr_a, [25.0, 50.0, 75.0])
            iqr = float(q75 - q25)
            if iqr < 1.5 and 0.50 <= abs(float(med)) <= 12.0:
                return round(float(med), 2)
            # If the page has >= 5 crisp near-horizontal lines clustered tightly
            if iqr < 1.5 and abs(float(med)) < 0.50:
                return 0.0

        # 2. Fallback: high-resolution projection variance maximization
        ih, iw = bw.shape
        center = (iw / 2.0, ih / 2.0)
        base_score = float(np.var(bw.sum(axis=1).astype(np.float64)))
        best_angle = 0.0
        best_score = base_score
        for deg in np.linspace(-10.0, 10.0, 81):
            if abs(float(deg)) < 0.45:
                continue
            M = cv2.getRotationMatrix2D(center, float(deg), 1.0)
            rot = cv2.warpAffine(bw, M, (iw, ih), flags=cv2.INTER_NEAREST, borderValue=0)
            proj = rot.sum(axis=1).astype(np.float64)
            score = float(np.var(proj))
            if score > best_score:
                best_score = score
                best_angle = float(deg)
        if abs(best_angle) >= 0.60 and best_score > base_score * 1.18:
            return round(-best_angle, 2)
        return 0.0
    return 0.0


def _deskew_pil_image(pil_img: Image.Image, clean_lighting: bool = True, return_doc_count: bool = True):
    """
    Google-grade multi-document straightening & border removal for flatbed scans AND smartphone photos:
    1) Detects 1 or multiple (2-4) paper sheets on a desk/surface, removes brown desk borders completely,
       perspective-dewarps each sheet, fine-deskews internal text lines, and evens scan lighting in Lab space.
    2) If 2+ documents are found on one photo, packs all straightened sheets cleanly onto ONE crisp page!
    Always returns a 4-tuple: (straightened_pil_img, reported_angle_deg, did_perspective_warp, docs_detected).
    """
    if np is None:
        return (pil_img, 0.0, False, 1)

    rgb = np.array(pil_img.convert("RGB"))
    did_warp = False
    reported_angle = 0.0
    docs_detected = 1

    # Stage 1: Multi-document paper quad detection & border-free
    quads = _detect_paper_quads(rgb, max_docs=4)
    if quads:
        valid_quads = [q for q in quads if (len(quads) >= 2 or q['angle'] >= 0.25 or q['area_ratio'] < 0.95)]
        if valid_quads:
            docs_detected = len(valid_quads)
            warped_docs = []
            max_ang = 0.0
            for q in valid_quads:
                w_rgb = _warp_paper_quad(rgb, q['quad'], trim_border_pct=0.007)
                doc_im = Image.fromarray(w_rgb, mode="RGB")
                # Fine internal text micro-deskew on each individual sheet
                g_sub = np.array(doc_im.convert("L"))
                f_ang = _compute_skew_angle(g_sub)
                if 0.25 <= abs(f_ang) <= 15.0:
                    doc_im = doc_im.rotate(f_ang, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))
                    max_ang = max(max_ang, round(q['angle'] + abs(f_ang), 2))
                else:
                    max_ang = max(max_ang, q['angle'])
                if clean_lighting:
                    doc_im = _clean_scan_illumination(doc_im)
                warped_docs.append(doc_im)
            pil_img = _compose_docs_single_page(warped_docs)
            did_warp = True
            reported_angle = round(max_ang, 2)

    if not did_warp:
        # Stage 2: Fine internal text-line micro-deskew
        gray = np.array(pil_img.convert("L"))
        fine_angle = _compute_skew_angle(gray)
        if 0.25 <= abs(fine_angle) <= 15.0:
            pil_img = pil_img.rotate(fine_angle, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))
            reported_angle = fine_angle

    return pil_img, reported_angle, did_warp, docs_detected


# FEATURE 1: SCANNED DETECTION, OFFLINE OCR & TEXT EXTRACTION

def detect_scanned_pages(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total_pages = len(doc)
        scanned_pages = []
        unocr_image_pages = []
        unocr_image_count = 0
        form_field_count = 0
        is_form_doc = bool(getattr(doc, 'is_form_pdf', False))
        # On large multi-hundred-page PDFs (e.g
        if total_pages <= 25:
            sample_indices = list(range(total_pages))
            sampled = False
        else:
            first_set = list(range(min(12, total_pages)))
            rest_count = total_pages - len(first_set)
            step = max(1, rest_count // 12)
            sample_indices = sorted(set(first_set + list(range(len(first_set), total_pages, step))[:12] + [total_pages - 1]))
            sampled = True

        t0 = time.monotonic()
        for idx in sample_indices:
            if (time.monotonic() - t0) > 10.0:
                sampled = True
                break
            page = doc[idx]
            txt = (page.get_text("text") or "").strip()
            imgs = page.get_images(full=False)
            page_area = max(1.0, page.rect.width * page.rect.height)

            if imgs:
                # Collect any invisible OCR text rects (render_mode == 3) on this page
                ocr_rects = []
                try:
                    for tr in (page.get_texttrace() or []):
                        if tr.get("type") == 3 and tr.get("bbox"):
                            ocr_rects.append(fitz.Rect(tr["bbox"]))
                except Exception:
                    ocr_rects = []

                img_area = 0.0
                page_unocr_hits = 0
                for img in imgs[:16]:
                    try:
                        for rect in page.get_image_rects(img[0]):
                            if rect.width < 40.0 or rect.height < 28.0:
                                continue
                            img_area += max(0.0, rect.width * rect.height)
                            # Consider image covered by OCR if any render_mode==3 span lies inside it
                            has_ocr_overlay = any((rect & orct).get_area() > 2.0 for orct in ocr_rects)
                            if not has_ocr_overlay:
                                page_unocr_hits += 1
                    except Exception as exc:
                        LOGGER.debug("Image rect lookup skipped on page %d: %s", idx, exc)

                if page_unocr_hits > 0:
                    unocr_image_pages.append(idx)
                    unocr_image_count += page_unocr_hits

                if len(txt) < 25 and (img_area / page_area >= 0.18 or img_area <= 1e-6):
                    scanned_pages.append(idx)

            if is_form_doc or total_pages <= 25:
                widgets = list(page.widgets() or [])
                form_field_count += len(widgets)

        toc = doc.get_toc() or []
        ocr_ok, ocr_engine, _ = _detect_ocr_capability()
        return {
            'success': True,
            'totalPages': total_pages,
            'scannedPages': scanned_pages,
            'scannedCount': len(scanned_pages),
            'unOcrImagePages': unocr_image_pages,
            'unOcrImageCount': unocr_image_count,
            'sampled': sampled,
            'hasForms': bool(is_form_doc or form_field_count > 0),
            'formFieldCount': form_field_count,
            'bookmarkCount': len(toc),
            'ocrAvailable': ocr_ok,
            'ocrEngine': ocr_engine,
        }
    finally:
        doc.close()


def ocr_pdf(pdf_bytes: bytes, page_range='all', language='eng', auto_deskew=False, password=None, current_page=0, multi_column=True):
    ocr_ok, ocr_engine, ocr_exe = _detect_ocr_capability()
    if not ocr_ok:
        return {
            'success': False,
            'error': 'Offline OCR is currently unavailable on this server. Please contact your administrator.'
        }

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc), current_page_index=int(current_page or 0))
        if not indices:
            return {'success': False, 'error': 'No valid pages matched the selected page range.'}

        # Adaptive DPI + per-page GC keeps peak memory well below 250 MB even
        dpi = 250 if len(indices) <= 5 else 200
        total_words = 0
        total_converted_words = 0
        extracted_pages = []
        deskewed_count = 0
        total_docs_detected = 0
        total_tables_detected = 0
        total_sigs_detected = 0
        total_graphics_detected = 0
        page_analyses = []

        def _is_noisy_ocr_token(txt_s, conf_v):
            t = str(txt_s or "").strip()
            if not t:
                return True
            alnum_cnt = sum(1 for c in t if c.isalnum())
            # Pure punctuation / stray graphic symbols from photos (e.g
            if alnum_cnt == 0:
                return conf_v < 78.0 or len(t) > 2
            # Very short 1-2 char tokens with low confidence are almost always
            if len(t) <= 2 and conf_v < 62.0:
                return True
            if len(t) == 1 and t.lower() not in ('a', 'i', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9') and conf_v < 75.0:
                return True
            if conf_v < 38.0:
                return True
            # Mixed weird symbol+digit noise like "$4=" or "a0"
            if len(t) <= 3 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t) and conf_v < 75.0:
                return True
            return False

        def _run_ocr_on_pil(img_pil, tmp_dir, tag_name):
            # Enhance illumination & local contrast on a temporary grayscale
            ocr_in = _prepare_ocr_contrast_image(img_pil)
            png_p = os.path.join(tmp_dir, f"{tag_name}.png")
            ocr_in.save(png_p, format="PNG")
            if ocr_engine == "tesseract":
                return _run_tesseract_words(ocr_exe, png_p, language)
            return _run_windows_ocr_words(ocr_exe, png_p, language)

        with tempfile.TemporaryDirectory(prefix="pdfeditor_ocr_") as tmpdir:
            for p_idx in indices:
                page = doc[p_idx]
                # Never rasterize/deskew a hybrid page that already contains crisp
                existing_native_words = page.get_text("words") or []
                page_has_native_text = len(existing_native_words) >= 6
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                del pix
                docs_on_page = 1
                page_modified = False

                if auto_deskew and not page_has_native_text:
                    pil_img, angle, did_warp, docs_on_page = _deskew_pil_image(
                        pil_img, clean_lighting=True, return_doc_count=True
                    )
                    if did_warp or abs(angle) >= 0.25:
                        deskewed_count += 1
                        page_modified = True

                # Primary OCR pass on contrast-normalized scan
                page_text, words = _run_ocr_on_pil(pil_img, tmpdir, f"page_{p_idx}_0")

                # Auto-Orientation Recovery (0 / 90 / 270 / 180 deg) for scanned
                if not page_has_native_text and len(words) < 8:
                    best_rot = 0
                    best_txt, best_words = page_text, words
                    for rot_deg in (90, 270, 180):
                        cand_img = pil_img.rotate(rot_deg, expand=True)
                        try:
                            c_txt, c_words = _run_ocr_on_pil(cand_img, tmpdir, f"page_{p_idx}_r{rot_deg}")
                            if len(c_words) > len(best_words):
                                best_rot = rot_deg
                                best_txt, best_words = c_txt, c_words
                                if len(best_words) >= 25:
                                    break
                        except Exception:
                            continue
                    if best_rot != 0 and len(best_words) >= max(4, len(words) + 4):
                        pil_img = pil_img.rotate(best_rot, expand=True)
                        page_text, words = best_txt, best_words
                        page_modified = True
                        if not auto_deskew:
                            deskewed_count += 1

                if page_modified:
                    img_buf = io.BytesIO()
                    pil_img.save(img_buf, format="JPEG", quality=93)
                    # Cleanly replace page with exact aspect-matched upright straightened
                    if pil_img.height >= pil_img.width:
                        new_w = 595.28
                        new_h = new_w * (pil_img.height / float(max(1, pil_img.width)))
                    else:
                        new_w = 841.89
                        new_h = new_w * (pil_img.height / float(max(1, pil_img.width)))
                    new_page = doc.new_page(pno=p_idx + 1, width=new_w, height=new_h)
                    new_page.insert_image(new_page.rect, stream=img_buf.getvalue())
                    doc.delete_page(p_idx)
                    page = doc[p_idx]

                # Exact pixel-to-PDF scale derived from final pil_img & page rect so
                sx_pdf = page.rect.width / float(max(1, pil_img.width))
                sy_pdf = page.rect.height / float(max(1, pil_img.height))

                # Deep Document Structure Analysis
                analysis = _analyze_scan_structure(pil_img, words, sx_pdf, sy_pdf, docs_detected=docs_on_page)
                analysis['pageIndex'] = p_idx
                page_analyses.append(analysis)
                total_docs_detected += analysis['documentsDetected']
                total_tables_detected += analysis['tablesDetected']
                total_sigs_detected += analysis['signaturesDetected']
                total_graphics_detected += analysis['graphicsDetected']

                # Collect existing VISIBLE native vector text rects (render_mode = 3)
                existing_hidden_rects = []
                try:
                    for _tr in (page.get_texttrace() or []):
                        if _tr.get("type") == 3 and _tr.get("bbox"):
                            existing_hidden_rects.append(fitz.Rect(_tr["bbox"]))
                except Exception:
                    pass

                existing_visible_text_rects = []
                try:
                    for _blk in (page.get_text("dict") or {}).get("blocks", []):
                        if _blk.get("type") != 0:
                            continue
                        for _ln in _blk.get("lines", []):
                            for _sp in _ln.get("spans", []):
                                if not str(_sp.get("text") or "").strip():
                                    continue
                                _sb = _sp.get("bbox")
                                if not _sb or len(_sb) < 4:
                                    continue
                                _sr = fitz.Rect(_sb)
                                if _sr.is_empty or _sr.width < 1 or _sr.height < 1:
                                    continue
                                # Skip already-hidden render_mode=3 spans
                                _is_hid = any(
                                    (_sr & _hr).get_area() >= 0.45 * _sr.get_area()
                                    for _hr in existing_hidden_rects
                                )
                                if not _is_hid:
                                    existing_visible_text_rects.append(_sr)
                except Exception:
                    pass

                def _overlaps_existing_native_text(w_rect):
                    wa = max(1.0, w_rect.get_area())
                    for nr in existing_visible_text_rects:
                        inter = w_rect & nr
                        if not inter.is_empty and (inter.get_area() / wa) >= 0.28:
                            return True
                    return False

                # Polarity-aware ink & bold sampler: detects true outer border
                pil_rgb_arr = np.array(pil_img.convert("RGB"), dtype=np.uint8) if np is not None else None
                def _sample_ocr_ink_and_bold(x0_p, y0_p, w_p, h_p):
                    if pil_rgb_arr is None:
                        return (0.08, 0.08, 0.12), False
                    ih, iw = pil_rgb_arr.shape[:2]
                    px0 = max(0, min(iw - 1, int(round(x0_p))))
                    py0 = max(0, min(ih - 1, int(round(y0_p))))
                    px1 = max(px0 + 1, min(iw, int(round(x0_p + w_p))))
                    py1 = max(py0 + 1, min(ih, int(round(y0_p + h_p))))
                    patch = pil_rgb_arr[py0:py1, px0:px1]
                    if patch.size == 0:
                        return (0.08, 0.08, 0.12), False
                    # Sample 3px ring just outside word box to determine true local
                    bx0, by0 = max(0, px0 - 3), max(0, py0 - 3)
                    bx1, by1 = min(iw, px1 + 3), min(ih, py1 + 3)
                    ring_chunks = []
                    if by0 < py0: ring_chunks.append(pil_rgb_arr[by0:py0, bx0:bx1].reshape(-1, 3))
                    if py1 < by1: ring_chunks.append(pil_rgb_arr[py1:by1, bx0:bx1].reshape(-1, 3))
                    if bx0 < px0: ring_chunks.append(pil_rgb_arr[py0:py1, bx0:px0].reshape(-1, 3))
                    if px1 < bx1: ring_chunks.append(pil_rgb_arr[py0:py1, px1:bx1].reshape(-1, 3))
                    if ring_chunks:
                        bg_rgb = np.median(np.concatenate(ring_chunks, axis=0), axis=0).astype(np.float32)
                    else:
                        bg_rgb = np.median(patch.reshape(-1, 3), axis=0).astype(np.float32)
                    # Measure color distance from background
                    dist = np.linalg.norm(patch.astype(np.float32) - bg_rgb, axis=2)
                    p85_d = float(np.percentile(dist, 85))
                    ink_thresh = max(32.0, p85_d * 0.72)
                    ink_mask = dist >= ink_thresh
                    if not np.any(ink_mask):
                        # Fallback to farthest 15% pixels
                        ink_mask = dist >= max(18.0, float(np.percentile(dist, 85)))
                    if not np.any(ink_mask):
                        bg_lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
                        return ((1.0, 1.0, 1.0) if bg_lum < 120.0 else (0.08, 0.08, 0.12)), False
                    ink_pixels = patch[ink_mask]
                    # Pick the 80th percentile of distance among ink pixels so
                    ink_dists = dist[ink_mask]
                    core_mask = ink_dists >= float(np.percentile(ink_dists, 50))
                    core_pixels = ink_pixels[core_mask] if np.any(core_mask) else ink_pixels
                    med_ink = np.median(core_pixels, axis=0)
                    # Snap near-white ink on dark backgrounds to clean white and
                    if med_ink[0] > 218 and med_ink[1] > 218 and med_ink[2] > 218:
                        ink_rgb = (1.0, 1.0, 1.0)
                    elif med_ink[0] < 38 and med_ink[1] < 38 and med_ink[2] < 38:
                        ink_rgb = (0.06, 0.06, 0.08)
                    else:
                        ink_rgb = (
                            max(0.0, min(1.0, float(med_ink[0]) / 255.0)),
                            max(0.0, min(1.0, float(med_ink[1]) / 255.0)),
                            max(0.0, min(1.0, float(med_ink[2]) / 255.0)),
                        )
                    ink_density = float(np.mean(dist >= max(42.0, p85_d * 0.75)))
                    return ink_rgb, (ink_density >= 0.40)

                # Use true typographic ascender/descender em estimation + line-median
                def _est_ocr_word_em(txt_s, h_val):
                    has_asc = bool(re.search(r'[A-Z0-9bdfhklt!@#$%^&*()\[\]{}|/\\?]', txt_s))
                    has_desc = bool(re.search(r'[gjpqy,;()_]', txt_s))
                    if has_asc and has_desc:
                        ratio = 0.90
                    elif has_asc or has_desc:
                        ratio = 0.72
                    else:
                        ratio = 0.54
                    return max(6.0, min(72.0, h_val / ratio)), has_desc

                # Group NEW image-only OCR words into horizontal visual lines
                ocr_lines = []
                for w_item in words:
                    w_txt = str(w_item.get("text") or "").strip()
                    if not w_txt:
                        continue
                    conf = float(w_item.get("conf", 80.0) if w_item.get("conf") is not None else 80.0)
                    if _is_noisy_ocr_token(w_txt, conf):
                        continue
                    x_px = float(w_item.get("x", 0.0))
                    y_px = float(w_item.get("y", 0.0))
                    w_px = max(2.0, float(w_item.get("w", 10.0)))
                    h_px = max(4.0, float(w_item.get("h", 10.0)))
                    x0 = x_px * sx_pdf
                    y0 = y_px * sy_pdf
                    w_pt = max(2.0, w_px * sx_pdf)
                    h_pt = max(4.0, h_px * sy_pdf)
                    w_rect = fitz.Rect(x0, y0, x0 + w_pt, y0 + h_pt)
                    if _overlaps_existing_native_text(w_rect):
                        continue
                    ink_rgb, is_bold_est = _sample_ocr_ink_and_bold(x_px, y_px, w_px, h_px)
                    em_est, has_desc = _est_ocr_word_em(w_txt, h_pt)
                    yc = y0 + h_pt * 0.5
                    entry = {
                        "text": w_txt, "x0": x0, "y0": y0, "w_pt": w_pt, "h_pt": h_pt,
                        "em_est": em_est, "has_desc": has_desc, "yc": yc,
                        "conf": conf, "ink_rgb": ink_rgb, "is_bold": is_bold_est,
                        "rect": w_rect,
                    }
                    placed = False
                    for ln in ocr_lines:
                        if abs(yc - ln["yc"]) <= max(5.5, ln["avg_h"] * 0.65):
                            ln["items"].append(entry)
                            n_it = len(ln["items"])
                            ln["yc"] = sum(it["yc"] for it in ln["items"]) / n_it
                            ln["avg_h"] = sum(it["h_pt"] for it in ln["items"]) / n_it
                            placed = True
                            break
                    if not placed:
                        ocr_lines.append({"yc": yc, "avg_h": h_pt, "items": [entry]})

                # Drop pure photographic noise lines
                clean_ocr_lines = []
                for ln in ocr_lines:
                    ln["items"].sort(key=lambda it: it["x0"])
                    ln_alnum = sum(1 for it in ln["items"] for ch in it["text"] if ch.isalnum())
                    avg_conf = sum(it["conf"] for it in ln["items"]) / max(1, len(ln["items"]))
                    if ln_alnum < 2 or avg_conf < 45.0:
                        continue
                    if len(ln["items"]) <= 2 and ln_alnum < 4 and avg_conf < 68.0:
                        continue
                    clean_ocr_lines.append(ln)

                # XY-Cut Multi-Column Reading-Order Engine: prevents 2-column /
                if multi_column and len(clean_ocr_lines) >= 4:
                    pw_pt = float(page.rect.width)
                    gutter_min = max(24.0, pw_pt * 0.065)
                    gutter_bins = {}
                    for ln in clean_ocr_lines:
                        its = ln["items"]
                        for k_i in range(len(its) - 1):
                            right_prev = its[k_i]["x0"] + its[k_i]["w_pt"]
                            left_next = its[k_i + 1]["x0"]
                            gap = left_next - right_prev
                            mid_x = (right_prev + left_next) * 0.5
                            if gap >= gutter_min and (pw_pt * 0.24) <= mid_x <= (pw_pt * 0.76):
                                bkey = int(round(mid_x / 18.0)) * 18
                                gutter_bins[bkey] = gutter_bins.get(bkey, 0) + 1
                    best_bin = max(gutter_bins.items(), key=lambda kv: kv[1]) if gutter_bins else None
                    if best_bin and best_bin[1] >= 3:
                        split_x = float(best_bin[0])
                        top_full = []
                        left_col = []
                        right_col = []
                        split_ys = []
                        for ln in clean_ocr_lines:
                            l_items = [it for it in ln["items"] if (it["x0"] + it["w_pt"] * 0.5) < split_x]
                            r_items = [it for it in ln["items"] if (it["x0"] + it["w_pt"] * 0.5) >= split_x]
                            if l_items and r_items:
                                gap_lr = r_items[0]["x0"] - (l_items[-1]["x0"] + l_items[-1]["w_pt"])
                                if gap_lr >= gutter_min * 0.75:
                                    split_ys.append(ln["yc"])
                                    left_col.append({"yc": ln["yc"], "avg_h": ln["avg_h"], "items": l_items})
                                    right_col.append({"yc": ln["yc"], "avg_h": ln["avg_h"], "items": r_items})
                                else:
                                    top_full.append(ln)
                            elif l_items:
                                left_col.append(ln)
                            else:
                                right_col.append(ln)
                        if split_ys:
                            min_split_y = min(split_ys) - 8.0
                            headers = [ln for ln in top_full if ln["yc"] < min_split_y]
                            footers = [ln for ln in top_full if ln["yc"] >= min_split_y]
                            headers.sort(key=lambda x: x["yc"])
                            left_col.sort(key=lambda x: x["yc"])
                            right_col.sort(key=lambda x: x["yc"])
                            footers.sort(key=lambda x: x["yc"])
                            clean_ocr_lines = headers + left_col + right_col + footers

                ocr_lines = clean_ocr_lines

                # Adobe Acrobat "Searchable Image (Exact)" Strategy:
                converted_word_ids = set()

                # Prepare clean fonts
                has_non_latin = any(
                    any(ord(ch) > 255 for ch in it["text"])
                    for ln in ocr_lines for it in ln["items"]
                )
                ocr_unicode_fn = None
                ocr_unicode_fobj = None
                if has_non_latin:
                    deva_path = _find_devanagari_font_file()
                    if deva_path:
                        try:
                            page.insert_font(fontname="ocr_deva", fontfile=deva_path, set_simple=False)
                            ocr_unicode_fn = "ocr_deva"
                            ocr_unicode_fobj = fitz.Font(fontfile=deva_path)
                        except Exception as exc_f:
                            LOGGER.debug("Devanagari OCR font embed fallback: %s", exc_f)

                for ln in ocr_lines:
                    # Prefer ascender-bearing words when computing unified line em so
                    asc_ems = sorted(
                        it["em_est"] for it in ln["items"]
                        if re.search(r'[A-Z0-9bdfhklt]', it["text"])
                    )
                    all_ems = sorted(it["em_est"] for it in ln["items"])
                    line_em = asc_ems[len(asc_ems) // 2] if asc_ems else (all_ems[len(all_ems) // 2] if all_ems else 12.0)

                    # Compute ONE unified baseline across all words on the horizontal line
                    base_samples = []
                    for it in ln["items"]:
                        b_ratio = 0.78 if it["has_desc"] else 0.95
                        est_b = it["y0"] + it["h_pt"] * b_ratio
                        it["_est_base"] = est_b
                        if len(it["text"]) >= 3:
                            base_samples.append(est_b)
                    if not base_samples:
                        base_samples = [it["_est_base"] for it in ln["items"]]
                    base_samples.sort()
                    line_baseline_y = min(page.rect.height - 1.0, base_samples[len(base_samples) // 2])

                    # Normalize line ink color & bold weight across the line so short
                    ln_r = sorted(it["ink_rgb"][0] for it in ln["items"])[len(ln["items"]) // 2]
                    ln_g = sorted(it["ink_rgb"][1] for it in ln["items"])[len(ln["items"]) // 2]
                    ln_b = sorted(it["ink_rgb"][2] for it in ln["items"])[len(ln["items"]) // 2]
                    line_ink = (ln_r, ln_g, ln_b)
                    bold_votes = sum(1 for it in ln["items"] if it["is_bold"] and len(it["text"]) >= 4)
                    long_words = sum(1 for it in ln["items"] if len(it["text"]) >= 4)
                    line_is_bold = (long_words > 0 and bold_votes > long_words * 0.55)

                    # If this whole line is converted inside a host image box, fit the
                    converted_items_on_ln = [it for it in ln["items"] if id(it) in converted_word_ids]
                    if len(converted_items_on_ln) >= 2:
                        host_ir = converted_items_on_ln[0].get("_host_img_rect")
                        ln_left_x = converted_items_on_ln[0]["x0"]
                        ln_max_x = (float(host_ir.x1) - 6.0) if host_ir else (float(page.rect.width) - 12.0)
                        ln_avail_w = max(20.0, ln_max_x - ln_left_x)
                        ln_joined = " ".join(it["text"] for it in converted_items_on_ln)
                        ln_fn = "hebo" if line_is_bold else "helv"
                        if not any(ord(ch) > 255 for ch in ln_joined):
                            est_line_w = fitz.get_text_length(ln_joined, fontname=ln_fn, fontsize=line_em)
                            if est_line_w > ln_avail_w * 0.96 and est_line_w > 0:
                                line_em = max(6.0, round(line_em * (ln_avail_w * 0.94 / est_line_w), 2))

                    prev_drawn_right = -1e9
                    prev_orig_x0 = -1e9
                    for it in ln["items"]:
                        is_converted = (id(it) in converted_word_ids)
                        word_needs_unicode = any(ord(ch) > 255 for ch in it["text"])
                        if word_needs_unicode and ocr_unicode_fn:
                            use_fn = ocr_unicode_fn
                        else:
                            use_fn = "hebo" if line_is_bold else "helv"
                        # Smooth word font size cleanly to line median unless genuinely a
                        raw_em = it["em_est"]
                        if abs(raw_em - line_em) / max(1.0, line_em) <= 0.36:
                            fs = line_em
                        else:
                            fs = min(raw_em, line_em * 1.15) if is_converted else raw_em
                        if use_fn == "ocr_deva" and ocr_unicode_fobj is not None:
                            try:
                                est_w = ocr_unicode_fobj.text_length(it["text"], fontsize=fs)
                            except Exception:
                                est_w = len(it["text"]) * fs * 0.52
                        else:
                            est_w = fitz.get_text_length(it["text"], fontname=use_fn, fontsize=fs)
                        if est_w > it["w_pt"] * 1.42 and est_w > 0:
                            fs = max(line_em * 0.85, fs * (it["w_pt"] * 1.12 / est_w))
                        fs = max(6.0, min(72.0, round(fs, 2)))

                        # Snap normal words onto the exact unified line baseline
                        if abs(it["_est_base"] - line_baseline_y) <= max(4.5, line_em * 0.45):
                            baseline_y = line_baseline_y
                        else:
                            baseline_y = min(page.rect.height - 1.0, it["_est_base"])

                        draw_x = it["x0"]
                        if is_converted and prev_drawn_right > -1e8:
                            min_sp = max(2.0, fs * 0.26)
                            if draw_x < prev_drawn_right + min_sp and (it["x0"] >= prev_orig_x0 - 2.0 or (prev_drawn_right - draw_x) < fs * 4.5):
                                draw_x = prev_drawn_right + min_sp
                        try:
                            page.insert_text(
                                fitz.Point(draw_x, baseline_y),
                                it["text"] + " ",
                                fontsize=fs,
                                fontname=use_fn,
                                color=line_ink,
                                fill=line_ink,
                                render_mode=0 if is_converted else 3,
                                overlay=True,
                            )
                            total_words += 1
                            if is_converted:
                                total_converted_words += 1
                                word_w_drawn = fitz.get_text_length(it["text"], fontname=use_fn, fontsize=fs) if use_fn != "ocr_deva" else est_w
                                prev_drawn_right = max(prev_drawn_right, draw_x + word_w_drawn)
                                prev_orig_x0 = it["x0"]
                        except Exception as exc:
                            LOGGER.debug("OCR word insert skipped: %s", exc)

                # Build clean extracted text preview
                clean_preview_parts = []
                if page_has_native_text:
                    native_clean = "\n".join(
                        ln_s.strip() for ln_s in (page.get_text("text") or "").splitlines() if ln_s.strip()
                    )
                    if native_clean:
                        clean_preview_parts.append(native_clean)
                else:
                    for ln in ocr_lines:
                        ln_txt = " ".join(it["text"] for it in ln["items"]).strip()
                        if ln_txt:
                            clean_preview_parts.append(ln_txt)
                extracted_pages.append(f"--- Page {p_idx + 1} ---\n" + "\n".join(clean_preview_parts))

                # Explicitly release per-page image/numpy buffers to prevent 1200MB
                pil_rgb_arr = None
                pil_img = None
                gc.collect()

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        summary_parts = [
            f"{total_docs_detected} doc(s)",
            f"{total_words} words",
        ]
        if total_tables_detected:
            summary_parts.append(f"{total_tables_detected} table(s)")
        if total_sigs_detected:
            summary_parts.append(f"{total_sigs_detected} signature/note region(s)")
        if total_graphics_detected:
            summary_parts.append(f"{total_graphics_detected} graphic/barcode(s)")
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'ocrEngine': ocr_engine,
            'pagesProcessed': len(indices),
            'pageNumbers': [i + 1 for i in indices],
            'wordsRecognized': total_words,
            'convertedWords': total_converted_words,
            'deskewedPages': deskewed_count,
            'documentsDetected': total_docs_detected,
            'tablesDetected': total_tables_detected,
            'signaturesDetected': total_sigs_detected,
            'graphicsDetected': total_graphics_detected,
            'summaryText': " • ".join(summary_parts),
            'pageAnalyses': page_analyses,
            'extractedText': "\n\n".join(extracted_pages),
        }
    finally:
        doc.close()


def extract_all_text(pdf_bytes: bytes, password=None, page_range='all', current_page=0):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc), current_page_index=int(current_page or 0))
        if not indices:
            return {'success': False, 'error': 'No valid pages matched the requested page selection.'}
        chunks = []
        total_chars = 0
        for idx in indices:
            txt = (doc[idx].get_text("text") or "").strip()
            total_chars += len(txt)
            chunks.append(f"=== Page {idx + 1} ===\n{txt}")
        return {
            'success': True,
            'pageCount': len(indices),
            'pageNumbers': [i + 1 for i in indices],
            'charCount': total_chars,
            'text': "\n\n".join(chunks),
        }
    finally:
        doc.close()


# FEATURE 2: INTERACTIVE ACROFORMS EXTRACT & SAVE / FLATTEN

def extract_form_fields(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        fields = []
        type_map = {
            fitz.PDF_WIDGET_TYPE_TEXT: 'text',
            fitz.PDF_WIDGET_TYPE_CHECKBOX: 'checkbox',
            fitz.PDF_WIDGET_TYPE_RADIOBUTTON: 'radio',
            fitz.PDF_WIDGET_TYPE_COMBOBOX: 'dropdown',
            fitz.PDF_WIDGET_TYPE_LISTBOX: 'listbox',
            fitz.PDF_WIDGET_TYPE_SIGNATURE: 'signature',
        }
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            for w_idx, w in enumerate(page.widgets() or []):
                ftype = type_map.get(w.field_type, 'text')
                r = w.rect
                val = w.field_value
                if isinstance(val, bool):
                    is_checked = val
                    val_str = "Yes" if val else "Off"
                else:
                    val_str = "" if val is None else str(val)
                    is_checked = val_str not in ("", "Off", "No", "False", "0")
                opts = []
                if w.choice_values:
                    for item in w.choice_values:
                        if isinstance(item, (list, tuple)) and item:
                            opts.append(str(item[0]))
                        else:
                            opts.append(str(item))
                fields.append({
                    'id': f"p{p_idx}_w{w_idx}",
                    'pageIndex': p_idx,
                    'widgetIndex': w_idx,
                    'fieldName': w.field_name or f"field_{p_idx}_{w_idx}",
                    'fieldLabel': w.field_label or w.field_name or f"Field {w_idx + 1}",
                    'fieldType': ftype,
                    'value': val_str,
                    'isChecked': bool(is_checked) if ftype in ('checkbox', 'radio') else False,
                    'options': opts,
                    'rect': [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)],
                    'pageWidth': round(pw, 2),
                    'pageHeight': round(ph, 2),
                    'readOnly': bool(w.field_flags & 1),
                    'multiline': bool(w.field_flags & (1 << 12)),
                })
        locked_form_pages = []
        try:
            cat_val = doc.xref_get_key(doc.pdf_catalog(), "PDFEditorLockedFormPages")
            if cat_val and cat_val[0] == "string" and cat_val[1]:
                for tok in str(cat_val[1]).split(","):
                    tok_s = tok.strip()
                    if tok_s.isdigit():
                        p_num = int(tok_s)
                        if 1 <= p_num <= len(doc) and p_num not in locked_form_pages:
                            locked_form_pages.append(p_num)
        except Exception:
            pass
        form_theme = None
        try:
            th_val = doc.xref_get_key(doc.pdf_catalog(), "PDFEditorFormTheme")
            if th_val and th_val[0] == "string" and th_val[1]:
                raw_th = str(th_val[1]).strip()
                if raw_th.startswith('(') and raw_th.endswith(')'):
                    raw_th = raw_th[1:-1]
                form_theme = json.loads(raw_th)
        except Exception:
            form_theme = None
        return {
            'success': True,
            'fieldCount': len(fields),
            'fields': fields,
            'hasLockedForms': bool(locked_form_pages),
            'lockedFormPages': locked_form_pages,
            'formTheme': form_theme,
        }
    finally:
        doc.close()


def save_form_fields(pdf_bytes: bytes, updates: list, flatten: bool = False, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        by_page_idx = {}
        by_name = {}
        for item in (updates or []):
            p_idx = item.get('pageIndex')
            w_idx = item.get('widgetIndex')
            if p_idx is not None and w_idx is not None:
                by_page_idx[(int(p_idx), int(w_idx))] = item
            if item.get('fieldName'):
                by_name[str(item['fieldName'])] = item

        updated_count = 0
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            for w_idx, w in enumerate(page.widgets() or []):
                match = by_page_idx.get((p_idx, w_idx)) or by_name.get(w.field_name or "")
                if not match:
                    continue
                if w.field_type == fitz.PDF_WIDGET_TYPE_CHECKBOX:
                    checked = bool(match.get('isChecked', False))
                    if checked:
                        on_val = w.on_state() if hasattr(w, 'on_state') else True
                        w.field_value = on_val if on_val else True
                    else:
                        w.field_value = False
                elif w.field_type == fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                    if match.get('isChecked'):
                        on_val = w.on_state() if hasattr(w, 'on_state') else True
                        w.field_value = on_val if on_val else True
                    else:
                        w.field_value = "Off"
                else:
                    w.field_value = str(match.get('value', ''))
                w.update()
                updated_count += 1

        locked_pages = []
        if flatten:
            for p_idx in range(len(doc)):
                if list(doc[p_idx].widgets() or []):
                    locked_pages.append(p_idx + 1)
            doc.bake(annots=False, widgets=True)
            if locked_pages:
                try:
                    existing_locked = []
                    prev_v = doc.xref_get_key(doc.pdf_catalog(), "PDFEditorLockedFormPages")
                    if prev_v and prev_v[0] == "string" and prev_v[1]:
                        existing_locked = [int(x.strip()) for x in str(prev_v[1]).split(",") if x.strip().isdigit()]
                    merged_locked = sorted(set(existing_locked + locked_pages))
                    doc.xref_set_key(doc.pdf_catalog(), "PDFEditorLockedFormPages", f"({','.join(str(p) for p in merged_locked)})")
                except Exception:
                    pass

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'fieldsUpdated': updated_count,
            'flattened': bool(flatten),
            'lockedFormPages': locked_pages,
        }
    finally:
        doc.close()


def _hex_to_rgb01(hex_str: str, default=(0.15, 0.39, 0.92)):
    s = str(hex_str or '').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(c * 2 for c in s)
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)
    except Exception:
        return default


def _trim_logo_image_pil(raw_bytes: bytes) -> tuple:
    """
    Auto-trims transparent or uniform white outer padding from an uploaded company logo
    so it fits neatly at the top of generated form pages with zero excess whitespace.
    Returns (trimmed_png_bytes, width_px, height_px).
    """
    im = Image.open(io.BytesIO(raw_bytes))
    if im.mode in ('P', 'LA'):
        im = im.convert('RGBA')
    elif im.mode not in ('RGB', 'RGBA'):
        im = im.convert('RGB')

    bbox = None
    if im.mode == 'RGBA':
        alpha = im.split()[3]
        ab = alpha.getbbox()
        if ab:
            im = im.crop(ab)
        # Also trim pure-white outer margin on opaque logos saved as RGBA
        rgb_im = Image.new('RGB', im.size, (255, 255, 255))
        rgb_im.paste(im, mask=im.split()[3])
        bg = Image.new('RGB', rgb_im.size, (255, 255, 255))
        diff = ImageChops.difference(rgb_im, bg).convert('L')
        diff = diff.point(lambda p: 255 if p > 12 else 0)
        bbox = diff.getbbox()
    else:
        bg = Image.new('RGB', im.size, (255, 255, 255))
        diff = ImageChops.difference(im, bg).convert('L')
        diff = diff.point(lambda p: 255 if p > 12 else 0)
        bbox = diff.getbbox()

    if bbox:
        pad = 2
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(im.width, bbox[2] + pad)
        y1 = min(im.height, bbox[3] + pad)
        if (x1 - x0) >= 8 and (y1 - y0) >= 8:
            im = im.crop((x0, y0, x1, y1))

    # Cap huge logo resolutions cleanly so generated form PDFs stay crisp
    max_px = 900
    if im.width > max_px or im.height > max_px:
        im.thumbnail((max_px, max_px), getattr(Image, 'Resampling', Image).LANCZOS)

    out_buf = io.BytesIO()
    im.save(out_buf, format='PNG', optimize=True)
    return out_buf.getvalue(), im.width, im.height


def build_or_modify_pdf_form(spec: dict, existing_pdf_bytes: bytes = None, password=None):
    """
    Create a brand-new interactive AcroForm PDF, insert form page(s) into an existing PDF,
    or modify existing AcroForm fields (edit/delete existing widgets + add new questions/sections).
    Generates real ISO 32000-1 AcroForm widgets (Text, Multiline, Checkbox, ComboBox, Grids, Scales, Dates),
    supports auto-trimmed Company Logo (first page or every page, non-overlapping title),
    aspect-preserving resizable images, and optional translucent form watermark.
    """
    mode = str(spec.get('mode') or 'new').strip().lower()
    form_title = str(spec.get('title') or 'Untitled Form').strip() or 'Untitled Form'
    form_desc = str(spec.get('description') or '').strip()
    footer_note = str(spec.get('footerNote') or '').strip()
    theme_hex = str(spec.get('themeColor') or '#2563eb').strip()
    theme_rgb = _hex_to_rgb01(theme_hex, (0.15, 0.39, 0.92))
    page_size = str(spec.get('pageSize') or 'a4').strip().lower()
    pw, ph = (612.0, 792.0) if page_size == 'letter' else (595.28, 841.89)
    font_pref = str(spec.get('fontFamily') or 'helv').strip().lower()
    if 'times' in font_pref or 'serif' in font_pref:
        fn_reg, fn_bold = 'tiro', 'tibo'
    elif 'cour' in font_pref or 'mono' in font_pref:
        fn_reg, fn_bold = 'cour', 'cobo'
    else:
        fn_reg, fn_bold = 'helv', 'hebo'
    base_fs = max(9.0, min(14.0, float(spec.get('fontSize') or 10.5)))

    # Company Logo configuration
    logo_b64 = str(spec.get('companyLogoDataUrl') or '').strip()
    logo_placement = str(spec.get('logoPlacement') or 'first_page').strip().lower()
    if logo_placement not in ('first_page', 'every_page'):
        logo_placement = 'first_page'
    logo_align = str(spec.get('logoAlign') or 'left').strip().lower()
    if logo_align not in ('left', 'center', 'right'):
        logo_align = 'left'
    logo_size_key = str(spec.get('logoSize') or 'standard').strip().lower()
    logo_max_h_pt = {'compact': 30.0, 'standard': 42.0, 'large': 54.0}.get(logo_size_key, 42.0)
    logo_max_w_pt = {'compact': 140.0, 'standard': 185.0, 'large': 230.0}.get(logo_size_key, 185.0)
    trimmed_logo_bytes = None
    logo_draw_w, logo_draw_h = 0.0, 0.0
    if logo_b64 and ',' in logo_b64:
        try:
            raw_logo = base64.b64decode(logo_b64.split(',', 1)[1])
            trimmed_logo_bytes, lw_px, lh_px = _trim_logo_image_pil(raw_logo)
            if lw_px > 0 and lh_px > 0:
                scale_l = min(logo_max_h_pt / float(lh_px), logo_max_w_pt / float(lw_px))
                logo_draw_w = max(14.0, lw_px * scale_l)
                logo_draw_h = max(14.0, lh_px * scale_l)
        except Exception as exc_lg:
            LOGGER.debug("Company logo trim skipped: %s", exc_lg)
            trimmed_logo_bytes = None

    # Optional diagonal watermark on generated form pages
    wm_text = str(spec.get('watermarkText') or '').strip()[:80]
    wm_color = _hex_to_rgb01(str(spec.get('watermarkColor') or '#dc2626').strip(), (0.86, 0.15, 0.15))
    wm_opacity = max(0.06, min(0.50, float(spec.get('watermarkOpacity') or 0.16)))

    items = spec.get('items') or []
    existing_edits = spec.get('existingFieldEdits') or []
    deleted_field_names = set(str(n) for n in (spec.get('deletedFieldNames') or []) if n)
    insert_after_page = int(spec.get('insertAfterPage', 0) or 0)
    insert_at_page_num = int(spec.get('insertAtPageNum', 1) or 1)
    filename_stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', form_title).strip() or 'interactive_form'

    margin_x = 44.0
    margin_top = 42.0
    margin_bot = 46.0
    content_w = pw - 2.0 * margin_x
    light_bg = (0.975, 0.982, 0.992)
    border_col = (0.82, 0.85, 0.90)
    text_dark = (0.09, 0.12, 0.18)
    text_muted = (0.38, 0.44, 0.52)
    widget_fill = (0.985, 0.992, 1.0)
    widget_bdr = (0.58, 0.64, 0.72)

    def _wrap_text_lines(text_val, fontname, fontsize, max_w):
        out = []
        for para in str(text_val or '').splitlines():
            words = para.split()
            if not words:
                out.append('')
                continue
            cur = words[0]
            for w in words[1:]:
                cand = f"{cur} {w}"
                if fitz.get_text_length(cand, fontname=fontname, fontsize=fontsize) <= max_w:
                    cur = cand
                else:
                    out.append(cur)
                    cur = w
            out.append(cur)
        return out or ['']

    def _safe_field_name(prefix, idx, raw_label):
        slug = re.sub(r'[^a-zA-Z0-9_]+', '_', str(raw_label or '').strip()).strip('_')[:28] or f'item_{idx}'
        return f"{prefix}_{idx}_{slug}"

    def _build_form_pages_doc():
        fdoc = fitz.open()
        cur_page = [None]
        cur_y = [margin_top]
        used_names = set()
        widgets_created = [0]

        def _uniq_name(base_nm):
            nm = base_nm
            k = 2
            while nm in used_names:
                nm = f"{base_nm}_{k}"
                k += 1
            used_names.add(nm)
            return nm

        def _new_page(draw_main_header=False, section_title=None, section_desc=None):
            pg = fdoc.new_page(width=pw, height=ph)
            cur_page[0] = pg
            is_first_pg = (len(fdoc) == 1)
            pg.draw_rect(fitz.Rect(0, 0, pw, 6), color=None, fill=theme_rgb)
            y = margin_top

            # Dedicated top Company Logo band
            if trimmed_logo_bytes and logo_draw_w > 0 and logo_draw_h > 0:
                if is_first_pg or logo_placement == 'every_page':
                    if logo_align == 'center':
                        lx0 = margin_x + (content_w - logo_draw_w) * 0.5
                    elif logo_align == 'right':
                        lx0 = margin_x + content_w - logo_draw_w
                    else:
                        lx0 = margin_x
                    logo_rect = fitz.Rect(lx0, y - 10.0, lx0 + logo_draw_w, y - 10.0 + logo_draw_h)
                    try:
                        pg.insert_image(logo_rect, stream=trimmed_logo_bytes, keep_proportion=True)
                        y = logo_rect.y1 + 12.0
                    except Exception:
                        pass

            if draw_main_header:
                title_lines = _wrap_text_lines(form_title, fn_bold, 17.0, content_w - 28)
                desc_lines = _wrap_text_lines(form_desc, fn_reg, base_fs, content_w - 28) if form_desc else []
                card_h = 18 + len(title_lines) * 22 + (len(desc_lines) * (base_fs + 4) + 6 if desc_lines else 0) + 12
                hdr_rect = fitz.Rect(margin_x, y, margin_x + content_w, y + card_h)
                pg.draw_rect(hdr_rect, color=border_col, fill=(1, 1, 1), width=0.8)
                pg.draw_rect(fitz.Rect(margin_x, y, margin_x + content_w, y + 7), color=None, fill=theme_rgb)
                ty = y + 25
                for tl in title_lines:
                    pg.insert_text(fitz.Point(margin_x + 14, ty), tl, fontsize=17.0, fontname=fn_bold, color=text_dark)
                    ty += 22
                if desc_lines:
                    ty += 2
                    for dl in desc_lines:
                        pg.insert_text(fitz.Point(margin_x + 14, ty), dl, fontsize=base_fs, fontname=fn_reg, color=text_muted)
                        ty += base_fs + 4
                y = hdr_rect.y1 + 14
            elif section_title:
                s_lines = _wrap_text_lines(section_title, fn_bold, 13.5, content_w - 24)
                d_lines = _wrap_text_lines(section_desc, fn_reg, base_fs - 0.5, content_w - 24) if section_desc else []
                sh = 14 + len(s_lines) * 18 + (len(d_lines) * (base_fs + 3) + 4 if d_lines else 0) + 10
                s_rect = fitz.Rect(margin_x, y, margin_x + content_w, y + sh)
                pg.draw_rect(s_rect, color=theme_rgb, fill=light_bg, width=0.8)
                pg.draw_rect(fitz.Rect(margin_x, y, margin_x + 4, y + sh), color=None, fill=theme_rgb)
                sy = y + 20
                for sl in s_lines:
                    pg.insert_text(fitz.Point(margin_x + 14, sy), sl, fontsize=13.5, fontname=fn_bold, color=theme_rgb)
                    sy += 18
                for dl in d_lines:
                    pg.insert_text(fitz.Point(margin_x + 14, sy), dl, fontsize=base_fs - 0.5, fontname=fn_reg, color=text_muted)
                    sy += base_fs + 3
                y = s_rect.y1 + 12
            cur_y[0] = y
            return pg

        def _ensure_space(need_h):
            if cur_page[0] is None:
                _new_page(draw_main_header=True)
            elif cur_y[0] + need_h > ph - margin_bot:
                _new_page(draw_main_header=False)

        _new_page(draw_main_header=True)

        q_num = 0
        for idx, item in enumerate(items, 1):
            itype = str(item.get('type') or 'short_answer').strip().lower()
            label = str(item.get('label') or '').strip()
            help_txt = str(item.get('description') or '').strip()
            required = bool(item.get('required', False))
            default_val = str(item.get('defaultValue') or '')
            options = [str(o).strip() for o in (item.get('options') or []) if str(o).strip()]
            rows_lbl = [str(r).strip() for r in (item.get('rows') or []) if str(r).strip()]
            cols_lbl = [str(c).strip() for c in (item.get('columns') or []) if str(c).strip()]

            if itype == 'section':
                _new_page(draw_main_header=False, section_title=label or f"Section {idx}", section_desc=help_txt)
                continue

            if itype == 'title_desc':
                t_lines = _wrap_text_lines(label or 'Section Note', fn_bold, 12.0, content_w - 24)
                d_lines = _wrap_text_lines(help_txt, fn_reg, base_fs - 0.5, content_w - 24) if help_txt else []
                box_h = 12 + len(t_lines) * 16 + len(d_lines) * (base_fs + 3) + 10
                _ensure_space(box_h + 8)
                pg = cur_page[0]
                r_box = fitz.Rect(margin_x, cur_y[0], margin_x + content_w, cur_y[0] + box_h)
                pg.draw_rect(r_box, color=border_col, fill=light_bg, width=0.6)
                pg.draw_rect(fitz.Rect(margin_x, cur_y[0], margin_x + 3.5, cur_y[0] + box_h), color=None, fill=theme_rgb)
                ty = cur_y[0] + 18
                for tl in t_lines:
                    pg.insert_text(fitz.Point(margin_x + 12, ty), tl, fontsize=12.0, fontname=fn_bold, color=text_dark)
                    ty += 16
                for dl in d_lines:
                    pg.insert_text(fitz.Point(margin_x + 12, ty), dl, fontsize=base_fs - 0.5, fontname=fn_reg, color=text_muted)
                    ty += base_fs + 3
                cur_y[0] = r_box.y1 + 10
                continue

            if itype == 'image':
                img_b64 = str(item.get('imageDataUrl') or '')
                if img_b64 and ',' in img_b64:
                    try:
                        img_raw = base64.b64decode(img_b64.split(',', 1)[1])
                        im_pil = Image.open(io.BytesIO(img_raw))
                        nat_w_px = max(1, im_pil.width)
                        nat_h_px = max(1, im_pil.height)
                        aspect = nat_h_px / float(nat_w_px)

                        max_inner_w = content_w - 24.0
                        max_inner_h = ph - margin_top - margin_bot - 90.0
                        size_mode = str(item.get('sizeMode') or 'original').strip().lower()
                        img_align = str(item.get('align') or 'center').strip().lower()
                        keep_prop = True

                        if size_mode == 'original':
                            # Original size at 96 DPI -> 72pt/inch (0.75 pt/px), scaled down
                            disp_w = nat_w_px * 0.75
                            disp_h = nat_h_px * 0.75
                        elif size_mode == 'small':
                            disp_w = max_inner_w * 0.35
                            disp_h = disp_w * aspect
                        elif size_mode == 'medium':
                            disp_w = max_inner_w * 0.60
                            disp_h = disp_w * aspect
                        elif size_mode == 'large':
                            disp_w = max_inner_w * 0.85
                            disp_h = disp_w * aspect
                        elif size_mode == 'fit':
                            disp_w = max_inner_w
                            disp_h = disp_w * aspect
                        elif size_mode == 'stretch':
                            w_pct = max(15.0, min(100.0, float(item.get('widthPct') or 75.0)))
                            disp_w = max_inner_w * (w_pct / 100.0)
                            custom_h = float(item.get('heightPt') or 0)
                            if custom_h >= 24.0:
                                disp_h = min(max_inner_h, custom_h)
                                keep_prop = bool(item.get('lockAspect', False))
                                if keep_prop:
                                    disp_w = min(max_inner_w, disp_h / max(0.05, aspect))
                            else:
                                disp_h = disp_w * aspect
                                keep_prop = False
                        else:
                            disp_w = min(max_inner_w, nat_w_px * 0.75)
                            disp_h = disp_w * aspect

                        # Proportionally clamp to available card width & height when
                        if keep_prop:
                            if disp_w > max_inner_w:
                                disp_w = max_inner_w
                                disp_h = disp_w * aspect
                            if disp_h > max_inner_h:
                                disp_h = max_inner_h
                                disp_w = disp_h / max(0.05, aspect)
                        else:
                            disp_w = max(24.0, min(max_inner_w, disp_w))
                            disp_h = max(24.0, min(max_inner_h, disp_h))

                        cap_h = 18 if label else 0
                        _ensure_space(disp_h + cap_h + 24)
                        pg = cur_page[0]
                        card_r = fitz.Rect(margin_x, cur_y[0], margin_x + content_w, cur_y[0] + disp_h + cap_h + 18)
                        pg.draw_rect(card_r, color=border_col, fill=(1, 1, 1), width=0.6)
                        y_im = cur_y[0] + 10
                        if label:
                            pg.insert_text(fitz.Point(margin_x + 12, y_im + 10), label, fontsize=base_fs, fontname=fn_bold, color=text_dark)
                            y_im += 18
                        if img_align == 'left':
                            img_x0 = margin_x + 12.0
                        elif img_align == 'right':
                            img_x0 = margin_x + content_w - 12.0 - disp_w
                        else:
                            img_x0 = margin_x + (content_w - disp_w) * 0.5
                        pg.insert_image(
                            fitz.Rect(img_x0, y_im, img_x0 + disp_w, y_im + disp_h),
                            stream=img_raw,
                            keep_proportion=keep_prop,
                        )
                        cur_y[0] = card_r.y1 + 10
                    except Exception:
                        pass
                continue

            q_num += 1
            q_heading = f"{q_num}. {label or 'Question'}" + (" *" if required else "")
            q_lines = _wrap_text_lines(q_heading, fn_bold, base_fs + 0.5, content_w - 24)
            h_lines = _wrap_text_lines(help_txt, fn_reg, base_fs - 1.2, content_w - 24) if help_txt else []
            hdr_block_h = len(q_lines) * (base_fs + 4) + (len(h_lines) * (base_fs + 2) + 3 if h_lines else 0) + 12

            if itype == 'paragraph':
                body_h = 68.0
            elif itype in ('multiple_choice', 'checkboxes'):
                if not options:
                    options = ['Option 1', 'Option 2']
                body_h = max(24.0, len(options) * 20.0 + 4.0)
            elif itype in ('linear_scale', 'rating'):
                body_h = 44.0
            elif itype in ('mc_grid', 'checkbox_grid'):
                if not rows_lbl:
                    rows_lbl = ['Row 1', 'Row 2']
                if not cols_lbl:
                    cols_lbl = ['Column 1', 'Column 2', 'Column 3']
                body_h = 22.0 + len(rows_lbl) * 22.0 + 6.0
            elif itype == 'signature':
                body_h = 54.0
            else:
                body_h = 28.0

            card_total_h = hdr_block_h + body_h + 14.0
            _ensure_space(card_total_h + 8.0)
            pg = cur_page[0]
            card_r = fitz.Rect(margin_x, cur_y[0], margin_x + content_w, cur_y[0] + card_total_h)
            pg.draw_rect(card_r, color=border_col, fill=(1, 1, 1), width=0.6)

            ty = cur_y[0] + 16.0
            for ql in q_lines:
                pg.insert_text(fitz.Point(margin_x + 12, ty), ql, fontsize=base_fs + 0.5, fontname=fn_bold, color=text_dark)
                ty += base_fs + 4.0
            for hl in h_lines:
                pg.insert_text(fitz.Point(margin_x + 12, ty), hl, fontsize=base_fs - 1.2, fontname=fn_reg, color=text_muted)
                ty += base_fs + 2.0

            wy = cur_y[0] + hdr_block_h + 2.0
            wx0 = margin_x + 12.0
            wx1 = margin_x + content_w - 12.0
            base_fnm = str(item.get('fieldName') or _safe_field_name('q', q_num, label))

            def _add_text_widget(rect_w, fname_w, val_w='', multiline=False, fs_w=10.0):
                w = fitz.Widget()
                w.field_type = fitz.PDF_WIDGET_TYPE_TEXT
                w.field_name = _uniq_name(fname_w)
                w.rect = rect_w
                w.field_value = str(val_w or '')
                w.text_fontsize = fs_w
                w.text_font = 'Helv'
                w.text_color = text_dark
                w.fill_color = widget_fill
                w.border_color = widget_bdr
                w.border_width = 0.8
                if multiline:
                    w.field_flags = getattr(fitz, 'PDF_TX_FIELD_IS_MULTILINE', 4096)
                pg.add_widget(w)
                widgets_created[0] += 1

            def _add_checkbox_widget(rect_w, fname_w, checked=False):
                w = fitz.Widget()
                w.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
                w.field_name = _uniq_name(fname_w)
                w.rect = rect_w
                w.field_value = bool(checked)
                w.fill_color = (1, 1, 1)
                w.border_color = theme_rgb
                w.border_width = 1.0
                pg.add_widget(w)
                widgets_created[0] += 1

            if itype == 'short_answer':
                val_rule = str(item.get('validation') or '').strip()
                if val_rule and not help_txt:
                    pg.insert_text(fitz.Point(wx1 - 110, wy - 5), f"Format: {val_rule}", fontsize=8.0, fontname=fn_reg, color=text_muted)
                _add_text_widget(fitz.Rect(wx0, wy, wx1, wy + 22), base_fnm, default_val, multiline=False, fs_w=base_fs)
            elif itype == 'paragraph':
                _add_text_widget(fitz.Rect(wx0, wy, wx1, wy + 62), base_fnm, default_val, multiline=True, fs_w=base_fs)
            elif itype in ('multiple_choice', 'checkboxes'):
                for oi, opt_txt in enumerate(options, 1):
                    cy = wy + (oi - 1) * 20.0
                    _add_checkbox_widget(fitz.Rect(wx0, cy + 1, wx0 + 13, cy + 14), f"{base_fnm}_opt{oi}")
                    pg.insert_text(fitz.Point(wx0 + 20, cy + 11.5), opt_txt[:95], fontsize=base_fs, fontname=fn_reg, color=text_dark)
            elif itype == 'dropdown':
                if not options:
                    options = ['Option 1', 'Option 2', 'Option 3']
                w = fitz.Widget()
                w.field_type = fitz.PDF_WIDGET_TYPE_COMBOBOX
                w.field_name = _uniq_name(base_fnm)
                w.rect = fitz.Rect(wx0, wy, min(wx1, wx0 + 260), wy + 22)
                w.choice_values = options
                w.field_value = default_val if default_val in options else options[0]
                w.text_fontsize = base_fs
                w.text_font = 'Helv'
                w.text_color = text_dark
                w.fill_color = widget_fill
                w.border_color = widget_bdr
                w.border_width = 0.8
                pg.add_widget(w)
                widgets_created[0] += 1
            elif itype in ('linear_scale', 'rating'):
                s_min = 1 if itype == 'rating' else max(0, min(1, int(item.get('scaleMin', 1) or 1)))
                s_max = max(3, min(10, int(item.get('scaleMax', 5) or 5)))
                low_lbl = str(item.get('lowLabel') or ('Low' if itype == 'linear_scale' else '1 Star')).strip()
                high_lbl = str(item.get('highLabel') or ('High' if itype == 'linear_scale' else f'{s_max} Stars')).strip()
                n_steps = (s_max - s_min) + 1
                step_w = min(46.0, (wx1 - wx0 - 110.0) / max(1, n_steps))
                start_x = wx0 + 55.0
                pg.insert_text(fitz.Point(wx0, wy + 24), low_lbl[:14], fontsize=8.5, fontname=fn_reg, color=text_muted)
                for si, sval in enumerate(range(s_min, s_max + 1)):
                    cx = start_x + si * step_w
                    lbl_s = f"{sval}" if itype == 'linear_scale' else f"{sval}*"
                    pg.insert_text(fitz.Point(cx + 3, wy + 9), lbl_s, fontsize=9.0, fontname=fn_bold, color=text_dark)
                    _add_checkbox_widget(fitz.Rect(cx + 1, wy + 13, cx + 14, wy + 26), f"{base_fnm}_{sval}")
                pg.insert_text(fitz.Point(start_x + n_steps * step_w + 4, wy + 24), high_lbl[:14], fontsize=8.5, fontname=fn_reg, color=text_muted)
            elif itype in ('mc_grid', 'checkbox_grid'):
                lbl_col_w = max(120.0, (wx1 - wx0) * 0.36)
                col_w = ((wx1 - wx0) - lbl_col_w) / max(1, len(cols_lbl))
                pg.draw_rect(fitz.Rect(wx0, wy, wx1, wy + 20), color=border_col, fill=light_bg, width=0.5)
                for ci, cname in enumerate(cols_lbl):
                    pg.insert_text(fitz.Point(wx0 + lbl_col_w + ci * col_w + 4, wy + 13), cname[:14], fontsize=8.5, fontname=fn_bold, color=text_dark)
                for ri, rname in enumerate(rows_lbl):
                    ry = wy + 20.0 + ri * 22.0
                    pg.draw_rect(fitz.Rect(wx0, ry, wx1, ry + 22), color=border_col, fill=(1, 1, 1) if ri % 2 == 0 else light_bg, width=0.4)
                    pg.insert_text(fitz.Point(wx0 + 4, ry + 14), rname[:26], fontsize=8.5, fontname=fn_reg, color=text_dark)
                    for ci, cname in enumerate(cols_lbl):
                        bx = wx0 + lbl_col_w + ci * col_w + max(2.0, (col_w - 12.0) * 0.45)
                        _add_checkbox_widget(fitz.Rect(bx, ry + 5, bx + 12, ry + 17), f"{base_fnm}_r{ri+1}_c{ci+1}")
            elif itype == 'date':
                _add_text_widget(fitz.Rect(wx0, wy, wx0 + 145, wy + 22), base_fnm, default_val or 'YYYY-MM-DD', multiline=False, fs_w=base_fs)
                pg.insert_text(fitz.Point(wx0 + 152, wy + 15), '(Date: YYYY-MM-DD)', fontsize=8.5, fontname=fn_reg, color=text_muted)
            elif itype == 'time':
                _add_text_widget(fitz.Rect(wx0, wy, wx0 + 120, wy + 22), base_fnm, default_val or 'HH:MM', multiline=False, fs_w=base_fs)
                pg.insert_text(fitz.Point(wx0 + 128, wy + 15), '(Time: HH:MM)', fontsize=8.5, fontname=fn_reg, color=text_muted)
            elif itype == 'signature':
                pg.draw_rect(fitz.Rect(wx0, wy, wx0 + 280, wy + 44), color=theme_rgb, fill=light_bg, width=0.7)
                _add_text_widget(fitz.Rect(wx0 + 4, wy + 4, wx0 + 276, wy + 34), base_fnm, default_val, multiline=False, fs_w=12.0)
                pg.insert_text(fitz.Point(wx0 + 4, wy + 42), 'Sign / Type Full Name', fontsize=7.8, fontname=fn_reg, color=text_muted)
            else:
                _add_text_widget(fitz.Rect(wx0, wy, wx1, wy + 22), base_fnm, default_val, multiline=False, fs_w=base_fs)

            cur_y[0] = card_r.y1 + 10.0

        for fi in range(len(fdoc)):
            fpg = fdoc[fi]
            ft_left = footer_note[:75] if footer_note else f"{form_title[:60]} — Interactive PDF Form"
            fpg.insert_text(fitz.Point(margin_x, ph - 20), ft_left, fontsize=8.0, fontname=fn_reg, color=text_muted)
            pg_lbl = f"Page {fi + 1} / {len(fdoc)}"
            fpg.insert_text(fitz.Point(pw - margin_x - 46, ph - 20), pg_lbl, fontsize=8.0, fontname=fn_reg, color=text_muted)

            # Optional translucent diagonal watermark across form pages (e.g
            if wm_text:
                try:
                    wm_fs = max(24.0, min(58.0, (pw * 0.72) / max(4.0, len(wm_text) * 0.55)))
                    tw_wm = fitz.get_text_length(wm_text, fontname='hebo', fontsize=wm_fs)
                    cx, cy = pw * 0.5, ph * 0.5
                    ang_rad = math.radians(38.0)
                    # Center rotated text cleanly around page midpoint using PyMuPDF
                    sh_wm = fpg.new_shape()
                    sh_wm.insert_text(
                        fitz.Point(cx - tw_wm * 0.5, cy + wm_fs * 0.3),
                        wm_text,
                        fontsize=wm_fs,
                        fontname='hebo',
                        color=wm_color,
                        fill_opacity=wm_opacity,
                        stroke_opacity=wm_opacity,
                        morph=(fitz.Point(cx, cy), fitz.Matrix(38.0)),
                    )
                    sh_wm.commit(overlay=True)
                except Exception as exc_wm:
                    LOGGER.debug("Form watermark render notice: %s", exc_wm)

        return fdoc, widgets_created[0]

    def _save_form_theme_catalog(target_doc):
        try:
            theme_meta = {
                'themeColor': theme_hex,
                'fontFamily': font_pref,
                'footerNote': footer_note,
                'pageSize': page_size,
                'logoPlacement': logo_placement,
                'logoAlign': logo_align,
                'logoSize': logo_size_key,
                'watermarkText': wm_text,
                'watermarkColor': str(spec.get('watermarkColor') or '#dc2626').strip(),
                'watermarkOpacity': wm_opacity,
            }
            raw_j = json.dumps(theme_meta, separators=(',', ':')).replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            target_doc.xref_set_key(target_doc.pdf_catalog(), "PDFEditorFormTheme", f"({raw_j})")
        except Exception:
            pass

    if mode == 'new' or not existing_pdf_bytes:
        fdoc, w_cnt = _build_form_pages_doc()
        try:
            _save_form_theme_catalog(fdoc)
            out_bytes = _save_pdf_bytes(fdoc, garbage=3)
            return {
                'success': True,
                'mode': 'new',
                'filename': f"{filename_stem}.pdf",
                'pageCount': len(fdoc),
                'widgetsCreated': w_cnt,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            }
        finally:
            fdoc.close()

    doc = _open_pdf_bytes(existing_pdf_bytes, password)
    fdoc = None
    try:
        modified_existing = 0
        deleted_existing = 0
        theme_applied_pages = 0

        if mode == 'modify_existing':
            edit_map = {str(e.get('name') or ''): e for e in existing_edits if e.get('name')}
            apply_theme_changes = bool(spec.get('applyThemeChanges', True))
            theme_color_changed = bool(spec.get('themeColorChanged', False))
            font_changed = bool(spec.get('fontChanged', False))
            footer_changed = bool(spec.get('footerChanged', False))
            wm_changed = bool(spec.get('watermarkChanged', False))

            # Inspect previous theme metadata (if stored) to detect theme changes
            prev_theme = {}
            try:
                th_v = doc.xref_get_key(doc.pdf_catalog(), "PDFEditorFormTheme")
                if th_v and th_v[0] == "string" and th_v[1]:
                    s_th = str(th_v[1]).strip()
                    if s_th.startswith('(') and s_th.endswith(')'):
                        s_th = s_th[1:-1]
                    prev_theme = json.loads(s_th)
            except Exception:
                prev_theme = {}

            if prev_theme:
                if str(prev_theme.get('themeColor') or '').lower() != theme_hex.lower():
                    theme_color_changed = True
                if str(prev_theme.get('fontFamily') or '').lower() != font_pref.lower():
                    font_changed = True
                if str(prev_theme.get('footerNote') or '') != footer_note:
                    footer_changed = True
                if str(prev_theme.get('watermarkText') or '') != wm_text:
                    wm_changed = True
            elif apply_theme_changes:
                # For external/older forms with no saved catalog tag, honor any
                if theme_hex:
                    theme_color_changed = True

            def _is_saturated_accent_rgb(rgb_tuple):
                if not rgb_tuple or len(rgb_tuple) < 3:
                    return False
                r, g, b = float(rgb_tuple[0]), float(rgb_tuple[1]), float(rgb_tuple[2])
                mx, mn = max(r, g, b), min(r, g, b)
                if mx <= 0.05:
                    return False
                sat = (mx - mn) / mx
                # Saturated non-gray color
                return sat >= 0.24 and (mx - mn) >= 0.12

            form_page_indices = []
            for p_idx in range(len(doc)):
                if list(doc[p_idx].widgets() or []):
                    form_page_indices.append(p_idx)
            if not form_page_indices and len(doc) > 0:
                form_page_indices = list(range(len(doc)))

            widget_font_name = 'TiRo' if fn_reg == 'tiro' else ('Cour' if fn_reg == 'cour' else 'Helv')
            # Blend accent color slightly lighter for crisp widget outlines
            widget_accent_bdr = (
                min(1.0, theme_rgb[0] * 0.78 + 0.16),
                min(1.0, theme_rgb[1] * 0.78 + 0.16),
                min(1.0, theme_rgb[2] * 0.78 + 0.16),
            )

            for p_idx in range(len(doc)):
                page = doc[p_idx]
                is_form_pg = p_idx in form_page_indices
                for w in list(page.widgets() or []):
                    wname = str(w.field_name or '')
                    if wname in deleted_field_names:
                        try:
                            page.delete_widget(w)
                            deleted_existing += 1
                        except Exception:
                            pass
                        continue
                    changed = False
                    if wname in edit_map:
                        ed = edit_map[wname]
                        if 'value' in ed and ed['value'] is not None:
                            if w.field_type == fitz.PDF_WIDGET_TYPE_CHECKBOX:
                                w.field_value = bool(ed['value'])
                            else:
                                w.field_value = str(ed['value'])
                            changed = True
                        if 'options' in ed and isinstance(ed['options'], list) and len(ed['options']) > 0:
                            if w.field_type in (fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX):
                                w.choice_values = [str(o) for o in ed['options']]
                                changed = True
                    if is_form_pg and theme_color_changed:
                        try:
                            w.border_color = widget_accent_bdr
                            changed = True
                        except Exception:
                            pass
                    if is_form_pg and font_changed and w.field_type in (
                        fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX
                    ):
                        try:
                            w.text_font = widget_font_name
                            changed = True
                        except Exception:
                            pass
                    if changed:
                        try:
                            w.update()
                            modified_existing += 1
                        except Exception:
                            pass

                if not is_form_pg:
                    continue

                pg_w, pg_h = float(page.rect.width), float(page.rect.height)
                pg_touched = False

                # 1. Recolor accent strips, section bars, and colored borders to the
                if theme_color_changed:
                    recolored_bars = 0
                    try:
                        for drw in list(page.get_drawings() or []):
                            dr = drw.get('rect')
                            if not dr or dr.is_empty:
                                continue
                            fill_c = drw.get('fill')
                            stroke_c = drw.get('color')
                            is_top_banner = (dr.y0 <= 2.0 and dr.y1 <= 12.0 and dr.width >= pg_w * 0.5)
                            is_hdr_strip = (dr.height <= 12.0 and dr.width >= pg_w * 0.45 and _is_saturated_accent_rgb(fill_c))
                            is_left_bar = (dr.width <= 9.0 and dr.height >= 14.0 and _is_saturated_accent_rgb(fill_c))
                            if is_top_banner or is_hdr_strip or is_left_bar:
                                page.draw_rect(dr, color=None, fill=theme_rgb, overlay=True)
                                recolored_bars += 1
                            elif _is_saturated_accent_rgb(stroke_c) and dr.width >= 30.0 and dr.height >= 16.0:
                                sw_w = max(0.7, float(drw.get('width') or 0.8))
                                page.draw_rect(dr, color=theme_rgb, fill=None, width=sw_w, overlay=True)
                                recolored_bars += 1
                    except Exception as exc_rc:
                        LOGGER.debug("Form accent recolor notice on page %d: %s", p_idx, exc_rc)
                    if recolored_bars == 0:
                        # Clean top accent strip on third-party forms that had no colored
                        page.draw_rect(fitz.Rect(0, 0, pg_w, 6.0), color=None, fill=theme_rgb, overlay=True)
                    pg_touched = True

                # 2. Optional Company Logo stamp on First Page or Every Page
                if trimmed_logo_bytes and logo_draw_w > 0 and logo_draw_h > 0:
                    is_first_form_pg = (p_idx == form_page_indices[0])
                    if is_first_form_pg or logo_placement == 'every_page':
                        if logo_align == 'center':
                            lx0 = margin_x + (pg_w - 2.0 * margin_x - logo_draw_w) * 0.5
                        elif logo_align == 'right':
                            lx0 = pg_w - margin_x - logo_draw_w
                        else:
                            lx0 = margin_x
                        logo_rect = fitz.Rect(lx0, 10.0, lx0 + logo_draw_w, 10.0 + logo_draw_h)
                        try:
                            page.insert_image(logo_rect, stream=trimmed_logo_bytes, keep_proportion=True, overlay=True)
                            pg_touched = True
                        except Exception:
                            pass

                # 3. Optional Footer Note update
                if footer_changed and footer_note:
                    try:
                        ft_rect = fitz.Rect(margin_x - 2.0, pg_h - 30.0, pg_w - margin_x - 54.0, pg_h - 10.0)
                        page.draw_rect(ft_rect, color=None, fill=(1, 1, 1), overlay=True)
                        page.insert_text(fitz.Point(margin_x, pg_h - 20.0), footer_note[:75], fontsize=8.0, fontname=fn_reg, color=text_muted, overlay=True)
                        pg_touched = True
                    except Exception:
                        pass

                # 4. Optional Watermark stamp
                if wm_text and (wm_changed or not prev_theme.get('watermarkText')):
                    try:
                        wm_fs = max(24.0, min(58.0, (pg_w * 0.72) / max(4.0, len(wm_text) * 0.55)))
                        tw_wm = fitz.get_text_length(wm_text, fontname='hebo', fontsize=wm_fs)
                        cx, cy = pg_w * 0.5, pg_h * 0.5
                        sh_wm = page.new_shape()
                        sh_wm.insert_text(
                            fitz.Point(cx - tw_wm * 0.5, cy + wm_fs * 0.3),
                            wm_text,
                            fontsize=wm_fs,
                            fontname='hebo',
                            color=wm_color,
                            fill_opacity=wm_opacity,
                            stroke_opacity=wm_opacity,
                            morph=(fitz.Point(cx, cy), fitz.Matrix(38.0)),
                        )
                        sh_wm.commit(overlay=True)
                        pg_touched = True
                    except Exception:
                        pass

                if pg_touched:
                    theme_applied_pages += 1

            _save_form_theme_catalog(doc)

        w_added = 0
        pages_added = 0
        inserted_at_index = len(doc)
        if items:
            fdoc, w_added = _build_form_pages_doc()
            pages_added = len(fdoc)
            if mode == 'prepend':
                inserted_at_index = 0
                doc.insert_pdf(fdoc, start_at=0)
            elif mode == 'insert_before_current':
                pos = max(0, min(len(doc), insert_after_page))
                inserted_at_index = pos
                doc.insert_pdf(fdoc, start_at=pos)
            elif mode == 'insert_after_current':
                pos = max(0, min(len(doc), insert_after_page + 1))
                inserted_at_index = pos
                doc.insert_pdf(fdoc, start_at=pos)
            elif mode == 'insert_after_page':
                # insertAtPageNum is 1-based
                pos = max(0, min(len(doc), insert_at_page_num))
                inserted_at_index = pos
                doc.insert_pdf(fdoc, start_at=pos)
            else:
                inserted_at_index = len(doc)
                doc.insert_pdf(fdoc)
            _save_form_theme_catalog(doc)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'mode': mode,
            'pageCount': len(doc),
            'pagesAdded': pages_added,
            'insertedAtPage': inserted_at_index + 1,
            'widgetsCreated': w_added,
            'fieldsModified': modified_existing,
            'fieldsDeleted': deleted_existing,
            'themeAppliedPages': theme_applied_pages,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
        }
    finally:
        if fdoc is not None:
            fdoc.close()
        doc.close()


# FEATURE 3: HEADERS, FOOTERS & DYNAMIC BATES NUMBERING

_HF_MARKER_PREFIX = "PDFEDITOR_HF_RECTS:"


def _strip_hf_slot_markers(doc, page, slot_keys=None):
    """Strips marked /PDFEditorHF_<slot> BMC ... EMC blocks cleanly without white-box artifacts (Issue 23)."""
    keys = list(slot_keys) if slot_keys else ['topLeft', 'topCenter', 'topRight', 'bottomLeft', 'bottomCenter', 'bottomRight']
    try:
        for xref in list(page.get_contents() or []):
            raw = doc.xref_stream(xref)
            if not raw or b"/PDFEditorHF_" not in raw:
                continue
            updated = raw
            for sk in keys:
                pat = re.compile(rf"/PDFEditorHF_{re.escape(sk)}\s+BMC[\s\S]*?EMC\s*".encode("latin1"))
                updated = pat.sub(b"", updated)
            if updated != raw:
                doc.update_stream(xref, updated)
    except Exception:
        pass


def apply_headers_footers(pdf_bytes: bytes, config: dict, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        mode = str(config.get('mode') or 'apply').lower()
        total_pages = len(doc)

        # Read any legacy keyword-stored slot rects for backward compatibility
        meta = dict(doc.metadata or {})
        kw = meta.get('keywords') or ''
        prev_rects = {}
        if _HF_MARKER_PREFIX in kw:
            try:
                marker_part = kw.split(_HF_MARKER_PREFIX, 1)[1].split('||', 1)[0]
                prev_rects = json.loads(marker_part)
            except Exception as exc:
                LOGGER.debug("Previous header/footer marker parse skipped: %s", exc)
            before = kw.split(_HF_MARKER_PREFIX, 1)[0]
            after_parts = kw.split(_HF_MARKER_PREFIX, 1)[1].split('||', 1)
            after = after_parts[1] if len(after_parts) > 1 else ''
            meta['keywords'] = (before + after).strip(' ;')

        if mode == 'remove':
            for p_idx in _parse_page_range(config.get('pageRange', 'all'), total_pages):
                p = doc[p_idx]
                _strip_hf_slot_markers(doc, p)
                old_list = prev_rects.get(str(p_idx)) or []
                if old_list:
                    for r_coords in old_list:
                        p.add_redact_annot(fitz.Rect(r_coords), fill=None)
                    p.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=getattr(fitz, 'PDF_REDACT_LINE_ART_NONE', 0))
                elif config.get('forceMarginStrip'):
                    strip_h = float(config.get('marginY', 30) or 30) + 8.0
                    p.add_redact_annot(fitz.Rect(0, 0, p.rect.width, strip_h), fill=None)
                    p.add_redact_annot(fitz.Rect(0, p.rect.height - strip_h, p.rect.width, p.rect.height), fill=None)
                    p.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=getattr(fitz, 'PDF_REDACT_LINE_ART_NONE', 0))
            doc.set_metadata(meta)
            out_bytes = _save_pdf_bytes(doc, garbage=1)
            return {
                'success': True,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
                'pagesModified': total_pages,
                'mode': 'remove',
            }

        slots = {
            'topLeft': str(config.get('topLeft') or ''),
            'topCenter': str(config.get('topCenter') or ''),
            'topRight': str(config.get('topRight') or ''),
            'bottomLeft': str(config.get('bottomLeft') or ''),
            'bottomCenter': str(config.get('bottomCenter') or ''),
            'bottomRight': str(config.get('bottomRight') or ''),
        }
        font_size = max(6.0, min(28.0, float(config.get('fontSize', 10) or 10)))
        color = _parse_hex_color(config.get('color', '#334155'), (0.2, 0.25, 0.33))
        margin_x = max(12.0, min(144.0, float(config.get('marginX', 36) or 36)))
        margin_y = max(10.0, min(100.0, float(config.get('marginY', 24) or 24)))
        skip_first = bool(config.get('skipFirstPage', False))
        bates_prefix = str(config.get('batesPrefix') or 'DOC-')
        bates_start = int(config.get('batesStart', 1) or 1)
        bates_digits = max(1, min(10, int(config.get('batesDigits', 4) or 4)))
        filename = str(config.get('filename') or 'document.pdf')
        date_str = str(config.get('dateStr') or datetime.date.today().strftime('%Y-%m-%d'))

        indices = _parse_page_range(config.get('pageRange', 'all'), total_pages)
        active_slot_keys = [k for k, v in slots.items() if v.strip()]
        recorded_rects = {}
        bates_counter = bates_start
        pages_modified = 0

        for p_idx in indices:
            if skip_first and p_idx == 0:
                continue
            page = doc[p_idx]
            pw = page.rect.width
            ph = page.rect.height
            # Strip ONLY the slots being re-applied on this page
            _strip_hf_slot_markers(doc, page, active_slot_keys)
            bates_val = f"{bates_prefix}{str(bates_counter).zfill(bates_digits)}"
            bates_counter += 1

            def expand_tokens(tmpl: str) -> str:
                return (
                    tmpl.replace('{page}', str(p_idx + 1))
                        .replace('{total}', str(total_pages))
                        .replace('{date}', date_str)
                        .replace('{filename}', filename)
                        .replace('{bates}', bates_val)
                )

            slot_w = max(60.0, (pw - 2.0 * margin_x) / 3.0)
            box_h = font_size + 8.0
            top_y0 = max(4.0, margin_y - font_size * 0.4)
            bot_y0 = max(4.0, ph - margin_y - font_size * 0.9)

            placements = [
                ('topLeft',      fitz.Rect(margin_x, top_y0, margin_x + slot_w, top_y0 + box_h), fitz.TEXT_ALIGN_LEFT),
                ('topCenter',    fitz.Rect(margin_x + slot_w, top_y0, pw - margin_x - slot_w, top_y0 + box_h), fitz.TEXT_ALIGN_CENTER),
                ('topRight',     fitz.Rect(pw - margin_x - slot_w, top_y0, pw - margin_x, top_y0 + box_h), fitz.TEXT_ALIGN_RIGHT),
                ('bottomLeft',   fitz.Rect(margin_x, bot_y0, margin_x + slot_w, bot_y0 + box_h), fitz.TEXT_ALIGN_LEFT),
                ('bottomCenter', fitz.Rect(margin_x + slot_w, bot_y0, pw - margin_x - slot_w, bot_y0 + box_h), fitz.TEXT_ALIGN_CENTER),
                ('bottomRight',  fitz.Rect(pw - margin_x - slot_w, bot_y0, pw - margin_x, bot_y0 + box_h), fitz.TEXT_ALIGN_RIGHT),
            ]

            p_rects = []
            for key, rect, align in placements:
                raw_txt = slots[key].strip()
                if not raw_txt:
                    continue
                txt = expand_tokens(raw_txt)
                text_w = fitz.get_text_length(txt, fontname="helv", fontsize=font_size)
                draw_rect = fitz.Rect(rect)
                if text_w + 6 > draw_rect.width:
                    if align == fitz.TEXT_ALIGN_CENTER:
                        mid = pw / 2.0
                        half = min((pw - 2 * margin_x) / 2.0, text_w / 2.0 + 6.0)
                        draw_rect = fitz.Rect(mid - half, rect.y0, mid + half, rect.y1)
                    elif align == fitz.TEXT_ALIGN_LEFT:
                        draw_rect.x1 = min(pw - margin_x, draw_rect.x0 + text_w + 8.0)
                    elif align == fitz.TEXT_ALIGN_RIGHT:
                        draw_rect.x0 = max(margin_x, draw_rect.x1 - text_w - 8.0)

                # Also cleanly strip any pre-existing un-marked text sitting right
                slot_clear = fitz.Rect(draw_rect.x0 - 2.0, draw_rect.y0 - 1.0, draw_rect.x1 + 2.0, draw_rect.y1 + 1.0)
                if (page.get_text("text", clip=slot_clear) or "").strip():
                    page.add_redact_annot(slot_clear, fill=None)
                    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=getattr(fitz, 'PDF_REDACT_LINE_ART_NONE', 0))

                before_xrs = list(page.get_contents() or [])
                page.insert_textbox(draw_rect, txt, fontsize=font_size, fontname="helv", color=color, align=align)
                after_xrs = list(page.get_contents() or [])
                new_xrs = [xr for xr in after_xrs if xr not in before_xrs]
                if new_xrs:
                    xr_last = new_xrs[-1]
                    raw_s = doc.xref_stream(xr_last) or b""
                    wrapped = f"\n/PDFEditorHF_{key} BMC\n".encode("latin1") + raw_s + b"\nEMC\n"
                    doc.update_stream(xr_last, wrapped)

                p_rects.append([round(draw_rect.x0 - 1, 2), round(draw_rect.y0 - 1, 2), round(draw_rect.x1 + 1, 2), round(draw_rect.y1 + 1, 2)])

            if p_rects:
                recorded_rects[str(p_idx)] = p_rects
                pages_modified += 1

        if recorded_rects:
            existing_kw = (meta.get('keywords') or '').strip()
            marker = f"{_HF_MARKER_PREFIX}{json.dumps(recorded_rects, separators=(',', ':'))}||"
            meta['keywords'] = f"{existing_kw} {marker}".strip()
            doc.set_metadata(meta)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'pagesModified': pages_modified,
            'mode': 'apply',
        }
    finally:
        doc.close()


# FEATURE 4: VISUAL PAGE CROPPING, AUTO-TRIM & AUTO-DESKEW

def crop_pages(pdf_bytes: bytes, config: dict, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    out_doc = fitz.open()
    try:
        total_pages = len(doc)
        current_idx = int(config.get('currentPageIndex', 0) or 0)
        indices = set(_parse_page_range(config.get('pageRange', 'current'), total_pages, current_idx))
        if not indices:
            return {'success': False, 'error': 'No pages matched selection.'}

        auto_trim = bool(config.get('autoTrim', False))
        crop_rect_in = config.get('cropRect')  # [x0, y0, x1, y1] in PDF points relative to current page rect
        margins = config.get('margins') or {}  # top, right, bottom, left in PDF points
        pad_pt = max(0.0, float(config.get('autoTrimPadding', 14.0) or 14.0))

        cropped = 0
        for p_idx in range(total_pages):
            if p_idx not in indices:
                out_doc.insert_pdf(doc, from_page=p_idx, to_page=p_idx)
                continue

            page = doc[p_idx]
            cur_box = page.rect  # normalized (0, 0, w, h)
            clip_rect = None
            warped_paper_img = None

            if auto_trim:
                pix = page.get_pixmap(dpi=150, alpha=False)
                if np is not None:
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    # First check if this is a camera photo of a white paper sheet
                    quad_info = _detect_paper_quad(arr) if pix.n >= 3 else None
                    if quad_info is not None and quad_info['area_ratio'] < 0.96:
                        warped = _warp_paper_quad(arr, quad_info['quad'])
                        warped_paper_img = Image.fromarray(warped, mode="RGB")
                    else:
                        gray = arr.mean(axis=2) if pix.n >= 3 else arr[:, :, 0]
                        non_white = gray < 246
                        ys, xs = np.where(non_white)
                        if xs.size > 10 and ys.size > 10:
                            sx = cur_box.width / float(pix.width)
                            sy = cur_box.height / float(pix.height)
                            nx0 = max(cur_box.x0, float(xs.min()) * sx - pad_pt)
                            ny0 = max(cur_box.y0, float(ys.min()) * sy - pad_pt)
                            nx1 = min(cur_box.x1, float(xs.max()) * sx + pad_pt)
                            ny1 = min(cur_box.y1, float(ys.max()) * sy + pad_pt)
                            if (nx1 - nx0) >= 36.0 and (ny1 - ny0) >= 36.0:
                                clip_rect = fitz.Rect(nx0, ny0, nx1, ny1)
            elif isinstance(crop_rect_in, (list, tuple)) and len(crop_rect_in) == 4:
                rx0, ry0, rx1, ry1 = [float(v) for v in crop_rect_in]
                if rx1 < rx0:
                    rx0, rx1 = rx1, rx0
                if ry1 < ry0:
                    ry0, ry1 = ry1, ry0
                nx0 = max(cur_box.x0, min(cur_box.x1 - 36.0, rx0))
                ny0 = max(cur_box.y0, min(cur_box.y1 - 36.0, ry0))
                nx1 = max(nx0 + 36.0, min(cur_box.x1, rx1))
                ny1 = max(ny0 + 36.0, min(cur_box.y1, ry1))
                clip_rect = fitz.Rect(nx0, ny0, nx1, ny1)
            else:
                m_top = max(0.0, float(margins.get('top', 0) or 0))
                m_right = max(0.0, float(margins.get('right', 0) or 0))
                m_bottom = max(0.0, float(margins.get('bottom', 0) or 0))
                m_left = max(0.0, float(margins.get('left', 0) or 0))
                nx0 = max(cur_box.x0, cur_box.x0 + m_left)
                ny0 = max(cur_box.y0, cur_box.y0 + m_top)
                nx1 = min(cur_box.x1, cur_box.x1 - m_right)
                ny1 = min(cur_box.y1, cur_box.y1 - m_bottom)
                if (nx1 - nx0) >= 36.0 and (ny1 - ny0) >= 36.0:
                    clip_rect = fitz.Rect(nx0, ny0, nx1, ny1)

            if warped_paper_img is not None:
                # Emit clean normalized page containing ONLY the desk-trimmed, perspective-straightened paper sheet
                img_buf = io.BytesIO()
                warped_paper_img.save(img_buf, format="JPEG", quality=93)
                new_w = min(cur_box.width, cur_box.width * 0.96)
                new_h = new_w * (warped_paper_img.height / float(max(1, warped_paper_img.width)))
                new_p = out_doc.new_page(width=new_w, height=new_h)
                new_p.insert_image(new_p.rect, stream=img_buf.getvalue())
                cropped += 1
            elif clip_rect is not None and clip_rect.width >= 36.0 and clip_rect.height >= 36.0:
                # Rebuild onto a clean normalized (0, 0, w, h) page via show_pdf_page
                new_p = out_doc.new_page(width=clip_rect.width, height=clip_rect.height)
                new_p.show_pdf_page(new_p.rect, doc, p_idx, clip=clip_rect)
                cropped += 1
            else:
                out_doc.insert_pdf(doc, from_page=p_idx, to_page=p_idx)

        # Preserve document metadata & TOC cleanly
        try:
            if doc.metadata:
                out_doc.set_metadata(doc.metadata)
            toc = doc.get_toc(simple=True)
            if toc:
                out_doc.set_toc(toc)
        except Exception as exc:
            LOGGER.debug("Metadata/TOC copy after crop notice: %s", exc)

        out_bytes = _save_pdf_bytes(out_doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'pagesCropped': cropped,
        }
    finally:
        out_doc.close()
        doc.close()


def _is_born_digital_page(page) -> bool:
    """
    Returns True if the page is a born-digital vector PDF page that should NEVER be rasterized or deskewed.
    Scanned pages either have very little native text (< 15 chars) OR contain a single full-page scan image
    covering >= 65% of the page area (such as an OCR'd scan).
    """
    try:
        pw = max(1.0, float(page.rect.width))
        ph = max(1.0, float(page.rect.height))
        page_area = pw * ph
        imgs = page.get_image_info(xrefs=True) or []
        for item in imgs:
            bbox = item.get('bbox')
            if bbox and len(bbox) == 4:
                iw = abs(float(bbox[2]) - float(bbox[0]))
                ih = abs(float(bbox[3]) - float(bbox[1]))
                if (iw * ih) >= 0.65 * page_area and iw >= pw * 0.72 and ih >= ph * 0.65:
                    return False
        txt_len = len((page.get_text("text") or "").strip())
        if txt_len >= 15:
            return True
        if len(page.get_drawings() or []) >= 3 and not imgs:
            return True
        return False
    except Exception:
        return False


def deskew_pages(pdf_bytes: bytes, page_range='all', current_page_index=0, password=None):
    if np is None:
        return {'success': False, 'error': 'NumPy is required for Auto-Deskew.'}

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc), current_page_index)
        if not indices:
            return {'success': False, 'error': 'No pages matched selection.'}

        results = []
        deskewed_count = 0
        for p_idx in indices:
            page = doc[p_idx]
            # Never deskew or rasterize born-digital vector pages
            if _is_born_digital_page(page):
                results.append({
                    'pageIndex': p_idx,
                    'angleDetected': 0.0,
                    'perspectiveWarped': False,
                    'documentsDetected': 1,
                    'deskewed': False,
                    'skippedBornDigital': True,
                })
                continue
            pix = page.get_pixmap(dpi=200, alpha=False)
            pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            fixed_img, angle, did_warp, docs_found = _deskew_pil_image(pil_img, clean_lighting=True, return_doc_count=True)
            if did_warp or abs(angle) >= 0.50:
                img_buf = io.BytesIO()
                fixed_img.save(img_buf, format="JPEG", quality=93)
                new_w = 595.28 if fixed_img.height >= fixed_img.width else 841.89
                new_h = new_w * (fixed_img.height / float(max(1, fixed_img.width)))
                new_page = doc.new_page(pno=p_idx + 1, width=new_w, height=new_h)
                new_page.insert_image(new_page.rect, stream=img_buf.getvalue())
                doc.delete_page(p_idx)
                deskewed_count += 1
                results.append({'pageIndex': p_idx, 'angleDetected': angle, 'perspectiveWarped': did_warp, 'documentsDetected': docs_found, 'deskewed': True})
            else:
                results.append({'pageIndex': p_idx, 'angleDetected': 0.0, 'perspectiveWarped': False, 'documentsDetected': 1, 'deskewed': False})

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'deskewedCount': deskewed_count,
            'results': results,
        }
    finally:
        doc.close()


# FEATURE 6: SPLIT / EXTRACT & PDF <-> WORD / EXCEL / IMAGES

def split_extract_pages(pdf_bytes: bytes, mode='extract_range', range_str='1', every_n=1, filename='document.pdf', password=None, current_page=0):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total = len(doc)
        stem = os.path.splitext(os.path.basename(filename or 'document.pdf'))[0]
        stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', stem).strip() or 'document'

        if mode == 'extract_range':
            indices = _parse_page_range(range_str, total, current_page_index=int(current_page or 0))
            if not indices:
                return {'success': False, 'error': 'No valid pages found in range.'}
            out_doc = fitz.open()
            for idx in indices:
                out_doc.insert_pdf(doc, from_page=idx, to_page=idx)
            out_bytes = _save_pdf_bytes(out_doc, garbage=3)
            out_doc.close()
            is_all_pages = (len(indices) == total and indices == list(range(total)))
            if is_all_pages:
                out_fname = f"{stem}_exported.pdf"
            elif len(indices) == 1:
                out_fname = f"{stem}_page_{indices[0]+1}.pdf"
            else:
                out_fname = f"{stem}_pages_{indices[0]+1}-{indices[-1]+1}.pdf"
            return {
                'success': True,
                'isZip': False,
                'mimeType': 'application/pdf',
                'filename': out_fname,
                'fileBase64': base64.b64encode(out_bytes).decode('ascii'),
                'pageCount': len(indices),
                'pageNumbers': [i + 1 for i in indices],
            }

        step = 1 if mode == 'split_single_pages' else max(1, int(every_n or 1))
        zip_buf = io.BytesIO()
        parts = []
        with zipfile.ZipFile(zip_buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            part_num = 1
            for start in range(0, total, step):
                end = min(total - 1, start + step - 1)
                part_doc = fitz.open()
                part_doc.insert_pdf(doc, from_page=start, to_page=end)
                part_bytes = _save_pdf_bytes(part_doc, garbage=3)
                part_doc.close()
                part_name = f"{stem}_part{part_num:02d}_p{start+1}-{end+1}.pdf" if start != end else f"{stem}_page_{start+1:03d}.pdf"
                zf.writestr(part_name, part_bytes)
                parts.append(part_name)
                part_num += 1

        return {
            'success': True,
            'isZip': True,
            'mimeType': 'application/zip',
            'filename': f"{stem}_split_{len(parts)}_files.zip",
            'fileBase64': base64.b64encode(zip_buf.getvalue()).decode('ascii'),
            'partCount': len(parts),
            'parts': parts,
        }
    finally:
        doc.close()


def _clean_pdf_font_name_for_office(raw_font: str) -> str:
    """Strip PDF 6-char subset prefix (e.g. ABCDEF+Calibri-Bold) and style suffixes for clean Word/Excel font mapping."""
    if not raw_font:
        return "Calibri"
    name = str(raw_font).strip()
    if "+" in name:
        name = name.split("+", 1)[1]
    base = re.sub(
        r'[-_,](BoldItalic|BoldOblique|SemiBoldItalic|SemiBold|DemiBold|ExtraBold|MediumItalic|Medium|LightItalic|Light|Bold|Italic|Oblique|Regular|Roman|Normal|MT|PSMT|PS)$',
        '',
        name,
        flags=re.IGNORECASE,
    ).strip()
    low = (base or name).lower().replace(' ', '')
    alias_map = {
        'carlito': 'Calibri',
        'caladea': 'Cambria',
        'arimo': 'Arial',
        'tinos': 'Times New Roman',
        'cousine': 'Courier New',
        'liberationsans': 'Arial',
        'liberationserif': 'Times New Roman',
        'liberationmono': 'Courier New',
        'helvetica': 'Arial',
        'helveticaneue': 'Arial',
        'times': 'Times New Roman',
        'timesroman': 'Times New Roman',
        'courier': 'Courier New',
        'dejavusans': 'Segoe UI',
        'aptos': 'Aptos',
        'aptosdisplay': 'Aptos Display',
        'segoeui': 'Segoe UI',
        'georgia': 'Georgia',
        'verdana': 'Verdana',
        'tahoma': 'Tahoma',
        'garamond': 'Garamond',
        'lato': 'Lato',
        'roboto': 'Roboto',
        'montserrat': 'Montserrat',
        'opensans': 'Open Sans',
    }
    if low in alias_map:
        return alias_map[low]
    # Generic internal PDF resource font aliases (e.g
    if re.match(r'^(?:[ftcr]\d+|c\d+_\d+|cidfont.*)$', low):
        return 'Calibri'
    clean = re.sub(r'[^A-Za-z0-9 \-]', '', base or name).strip()
    return clean or "Calibri"


def _rgb_tuple_to_hex6(rgb) -> str:
    """Convert a PyMuPDF (r,g,b) 0..1 tuple or 0..255 tuple to uppercase 6-char hex."""
    if not rgb or len(rgb) < 3:
        return ""
    vals = [float(c) for c in rgb[:3]]
    if max(vals) <= 1.0:
        vals = [c * 255.0 for c in vals]
    return f"{max(0, min(255, int(round(vals[0])))):02X}{max(0, min(255, int(round(vals[1])))):02X}{max(0, min(255, int(round(vals[2])))):02X}"


def _sample_card_interior_fill_hex(page, card_rect: fitz.Rect) -> str:
    """ISS-093: Samples true visual card interior RGB via low-DPI perimeter strip when vector fill is absent."""
    try:
        clip = fitz.Rect(card_rect) & page.rect
        if clip.width < 12.0 or clip.height < 12.0:
            return ""
        pix = page.get_pixmap(clip=clip, dpi=36, alpha=False)
        w, h, n = pix.width, pix.height, pix.n
        if w < 6 or h < 6 or n < 3:
            return ""
        raw = pix.samples
        pad_x = max(1, min(4, w // 10))
        pad_y = max(1, min(4, h // 10))
        rs, gs, bs = [], [], []
        for x in range(pad_x, w - pad_x, max(1, (w - 2 * pad_x) // 12)):
            for y in (pad_y, h - 1 - pad_y):
                idx = (y * w + x) * n
                rs.append(raw[idx]); gs.append(raw[idx + 1]); bs.append(raw[idx + 2])
        for y in range(pad_y, h - pad_y, max(1, (h - 2 * pad_y) // 10)):
            for x in (pad_x, w - 1 - pad_x):
                idx = (y * w + x) * n
                rs.append(raw[idx]); gs.append(raw[idx + 1]); bs.append(raw[idx + 2])
        if not rs:
            return ""
        rs.sort(); gs.sort(); bs.sort()
        mid = len(rs) // 2
        return f"{rs[mid]:02X}{gs[mid]:02X}{bs[mid]:02X}"
    except Exception:
        return ""


def _filter_line_spans_inside_clip(ln: dict, clip: fitz.Rect) -> list:
    kept = []
    for sp in ln.get("spans") or []:
        if not str(sp.get("text") or "").strip():
            continue
        sb = sp.get("bbox")
        if not sb or len(sb) < 4:
            continue
        cx = 0.5 * (float(sb[0]) + float(sb[2]))
        cy = 0.5 * (float(sb[1]) + float(sb[3]))
        if (clip.x0 - 1.5) <= cx <= (clip.x1 + 1.5) and (clip.y0 - 1.5) <= cy <= (clip.y1 + 1.5):
            kept.append(sp)
    return kept


def _extract_card_scoped_lines(page, card_rect: fitz.Rect, text_flags: int) -> list:
    """Extract visual lines confined inside one card bbox."""
    clip = fitz.Rect(card_rect) & page.rect
    if clip.is_empty:
        return []
    td = page.get_text("dict", clip=clip, flags=text_flags) or {}
    raw_lines = []
    for blk in td.get("blocks") or []:
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines") or []:
            kept_spans = _filter_line_spans_inside_clip(ln, clip)
            if not kept_spans:
                continue
            bbox = (
                min(float(s["bbox"][0]) for s in kept_spans),
                min(float(s["bbox"][1]) for s in kept_spans),
                max(float(s["bbox"][2]) for s in kept_spans),
                max(float(s["bbox"][3]) for s in kept_spans),
            )
            raw_lines.append({"bbox": bbox, "spans": kept_spans})
    return _merge_same_baseline_lines(raw_lines, tab_gap_pt=18.0) if raw_lines else []


def _line_consumed_by_regions(line_bbox, regions: list) -> bool:
    """Returns True if a line (including multi-card merged baselines) is covered >=45% across excluded regions."""
    lr = fitz.Rect(line_bbox)
    area = max(1.0, lr.get_area())
    covered = 0.0
    for tr in regions:
        if lr.intersects(tr):
            covered += (lr & tr).get_area()
            if covered >= 0.45 * area:
                return True
    return False


def _map_rgb_to_word_highlight(rgb) -> str:
    """Map an annotation RGB tuple (0..1) to the closest valid ISO OOXML <w:highlight> preset name."""
    if not rgb or len(rgb) < 3:
        return "yellow"
    r, g, b = [float(c) * (255.0 if max(rgb[:3]) <= 1.0 else 1.0) for c in rgb[:3]]
    presets = {
        "yellow": (255, 255, 0),
        "green": (0, 255, 0),
        "cyan": (0, 255, 255),
        "magenta": (255, 0, 255),
        "blue": (0, 0, 255),
        "red": (255, 0, 0),
        "lightGray": (192, 192, 192),
    }
    return min(presets.keys(), key=lambda k: (r - presets[k][0]) ** 2 + (g - presets[k][1]) ** 2 + (b - presets[k][2]) ** 2)


def _sample_rect_fill_hex(drawings: list, target_rect: fitz.Rect, page_rect: fitz.Rect) -> str:
    """Find the dominant non-white solid vector fill covering a table cell or box."""
    if not drawings or target_rect.is_empty:
        return ""
    t_area = max(1.0, float(target_rect.get_area()))
    p_area = max(1.0, float(page_rect.get_area()))
    best_hex = ""
    best_score = 0.0
    for d in drawings:
        fill = d.get("fill")
        dr = d.get("rect")
        if not fill or not dr or len(fill) < 3:
            continue
        # Ignore full-page white backdrop fills
        if dr.get_area() >= 0.78 * p_area and all(float(c) >= 0.95 for c in fill[:3]):
            continue
        inter = target_rect & dr
        if inter.is_empty:
            continue
        cov = float(inter.get_area()) / t_area
        if cov < 0.45:
            continue
        # Prefer tight cell-level fill rects over large outer container boxes
        tightness = min(1.0, t_area / max(1.0, float(dr.get_area())))
        score = cov * (0.5 + 0.5 * tightness)
        hx = _rgb_tuple_to_hex6(fill)
        if hx and hx != "FFFFFF" and score > best_score:
            best_score = score
            best_hex = hx
    return best_hex


_DOCX_TEXT_FLAGS = (
    getattr(fitz, "TEXT_PRESERVE_LIGATURES", 1)
    | getattr(fitz, "TEXT_PRESERVE_WHITESPACE", 2)
)


def _extract_vector_graphic_rects(page: fitz.Page, drawings: list, table_rects: list, text_rects: list, image_rects: list) -> list:
    """
    Cluster isolated vector artwork (logos, charts, diagrams, vector signatures) outside tables & text
    so they are rendered cleanly into Word as inline PNG graphics instead of being silently dropped!
    """
    pw = max(1.0, float(page.rect.width))
    ph = max(1.0, float(page.rect.height))
    p_area = pw * ph
    is_dense_vector_page = len(drawings or []) > 250
    cand_rects = []
    for d in (drawings or []):
        dr = d.get("rect")
        if not dr or dr.is_empty:
            continue
        dr = dr & page.rect
        if dr.width < 2.0 and dr.height < 2.0:
            continue
        if dr.get_area() >= 0.65 * p_area:
            continue
        if (dr.height <= 3.5 and dr.width >= pw * 0.45) or (dr.width <= 3.5 and dr.height >= ph * 0.45):
            continue
        # Skip single flat solid-fill background boxes (code blocks, callout
        d_items = d.get("items") or []
        is_flat_fill_box = (
            d.get("color") is None
            and d.get("fill") is not None
            and (
                len(d_items) <= 2
                or (
                    len(d_items) <= 24
                    and dr.width >= pw * 0.42
                    and dr.height >= 16.0
                    and d.get("fill") not in (None,)
                    and all(it[0] in ("l", "re", "c") for it in d_items)
                    and abs((dr.width * dr.height) - dr.get_area()) < 1.0
                )
            )
        )
        if is_flat_fill_box:
            continue
        if table_rects and any(dr.intersects(tr) and (dr & tr).get_area() >= 0.4 * max(1.0, dr.get_area()) for tr in table_rects):
            continue
        if image_rects and any(dr.intersects(ir) and (dr & ir).get_area() >= 0.5 * max(1.0, dr.get_area()) for ir in image_rects):
            continue
        if (not is_dense_vector_page) and text_rects and any(dr.intersects(tx) and (dr & tx).get_area() >= 0.65 * max(1.0, dr.get_area()) for tx in text_rects):
            continue
        cand_rects.append(fitz.Rect(dr))

    if not cand_rects:
        return []

    if is_dense_vector_page and len(cand_rects) > 120:
        grid_bins = {}
        for r in cand_rects:
            gx = int(r.x0 // 40.0)
            gy = int(r.y0 // 40.0)
            key = (gx, gy)
            if key in grid_bins:
                grid_bins[key] = grid_bins[key] | r
            else:
                grid_bins[key] = fitz.Rect(r)
        cand_rects = list(grid_bins.values())

    clusters = []
    cluster_counts = []
    for r in cand_rects:
        merged = False
        for idx_c, cr in enumerate(clusters):
            exp = fitz.Rect(cr.x0 - 10, cr.y0 - 10, cr.x1 + 10, cr.y1 + 10)
            if exp.intersects(r):
                clusters[idx_c] = cr | r
                cluster_counts[idx_c] += 1
                merged = True
                break
        if not merged:
            clusters.append(fitz.Rect(r))
            cluster_counts.append(1)

    changed = True
    while changed and len(clusters) > 1:
        changed = False
        new_cl = []
        new_cnt = []
        for r, cnt in zip(clusters, cluster_counts):
            fused = False
            for idx_c, cr in enumerate(new_cl):
                exp = fitz.Rect(cr.x0 - 8, cr.y0 - 8, cr.x1 + 8, cr.y1 + 8)
                if exp.intersects(r):
                    new_cl[idx_c] = cr | r
                    new_cnt[idx_c] += cnt
                    fused = True
                    changed = True
                    break
            if not fused:
                new_cl.append(r)
                new_cnt.append(cnt)
        clusters = new_cl
        cluster_counts = new_cnt

    out = []
    for cr, cnt in zip(clusters, cluster_counts):
        if cr.width < 26.0 or cr.height < 22.0:
            continue
        if cr.get_area() >= 0.72 * p_area:
            continue
        # Require at least 2 distinct vector drawing primitives so lone
        if cnt < 2:
            continue
        txt_cov = sum((cr & tx).get_area() for tx in text_rects if cr.intersects(tx))
        if txt_cov > 0.35 * max(1.0, cr.get_area()):
            continue
        out.append(cr)
    if len(out) > 8:
        out.sort(key=lambda r: r.get_area(), reverse=True)
        out = out[:8]
    return out


def _clean_office_text(raw: str) -> str:
    """Sanitize XML text and strip invisible PDF layout noise (U+200B zero-width space, BOM, soft hyphen)."""
    s = _sanitize_xml_text(raw or "")
    return s.replace("\u200b", "").replace("\ufeff", "").replace("\u00ad", "")


def _is_verified_pdf_table(page: fitz.Page, tbl, drawings: list) -> bool:
    """
    Generic table validator shared by Word (.docx) & Excel (.xlsx) exports.
    Rejects PyMuPDF find_tables() false positives (empty tables, single-column shaded callout/NOTE
    boxes with thin decorative left accent bars, code snippets) while preserving genuine multi-column
    structured tables across all PDF types.
    """
    try:
        tr = fitz.Rect(tbl.bbox)
    except Exception:
        return False
    if tr.width < 36.0 or tr.height < 16.0:
        return False

    rows = tbl.extract() or []
    if not rows:
        return False

    # Count non-empty cells and verify at least 2 distinct columns
    n_cols = max((len(r) for r in rows), default=0)
    if n_cols < 2:
        return False

    non_empty_cells = 0
    non_empty_cols = set()
    non_empty_rows = 0
    for r in rows:
        row_has = False
        for ci, c in enumerate(r):
            if _clean_office_text(str(c or "")).strip():
                non_empty_cells += 1
                non_empty_cols.add(ci)
                row_has = True
        if row_has:
            non_empty_rows += 1

    if non_empty_cells < 2 or len(non_empty_cols) < 2:
        return False

    # Verify substantial multi-column geometry
    substantial_col_xs = set()
    try:
        for row_obj in (getattr(tbl, "rows", None) or []):
            for c_box in (getattr(row_obj, "cells", None) or []):
                if c_box is not None:
                    cr = fitz.Rect(c_box)
                    if cr.width >= 18.0 and cr.height >= 10.0:
                        substantial_col_xs.add(int(round(cr.x0 / 8.0)))
    except Exception:
        pass
    if substantial_col_xs and len(substantial_col_xs) < 2:
        return False

    # Require either >= 2 non-empty rows OR explicit stroked border
    if non_empty_rows >= 2:
        return True
    stroked_hits = 0
    for d in (drawings or []):
        if d.get("color") is None:
            continue
        dr = d.get("rect")
        if dr and dr.intersects(fitz.Rect(tr.x0 - 2, tr.y0 - 2, tr.x1 + 2, tr.y1 + 2)):
            stroked_hits += 1
            if stroked_hits >= 2:
                return True
    return False


def _build_word_drawing_xml(rid: str, doc_pr_id: int, cx_emu: int, cy_emu: int, img_name: str, behind_text: bool = False) -> str:
    safe_name = xml_escape(img_name)
    graphic_xml = (
        f'<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:nvPicPr>'
        f'<pic:cNvPr id="{doc_pr_id}" name="{safe_name}"/>'
        f'<pic:cNvPicPr/>'
        f'</pic:nvPicPr>'
        f'<pic:blipFill>'
        f'<a:blip r:embed="{rid}"/>'
        f'<a:stretch><a:fillRect/></a:stretch>'
        f'</pic:blipFill>'
        f'<pic:spPr>'
        f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx_emu}" cy="{cy_emu}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'</pic:spPr>'
        f'</pic:pic>'
        f'</a:graphicData>'
        f'</a:graphic>'
    )
    if behind_text:
        return (
            f'<w:drawing>'
            f'<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="0" '
            f'behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1">'
            f'<wp:simplePos x="0" y="0"/>'
            f'<wp:positionH relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:positionH>'
            f'<wp:positionV relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:positionV>'
            f'<wp:extent cx="{cx_emu}" cy="{cy_emu}"/>'
            f'<wp:effectExtent l="0" t="0" r="0" b="0"/>'
            f'<wp:wrapNone/>'
            f'<wp:docPr id="{doc_pr_id}" name="{safe_name}"/>'
            f'<wp:cNvGraphicFramePr>'
            f'<a:graphicFrameLocks xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/>'
            f'</wp:cNvGraphicFramePr>'
            f'{graphic_xml}'
            f'</wp:anchor>'
            f'</w:drawing>'
        )
    return (
        f'<w:drawing>'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx_emu}" cy="{cy_emu}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:docPr id="{doc_pr_id}" name="{safe_name}"/>'
        f'<wp:cNvGraphicFramePr>'
        f'<a:graphicFrameLocks xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/>'
        f'</wp:cNvGraphicFramePr>'
        f'{graphic_xml}'
        f'</wp:inline>'
        f'</w:drawing>'
    )


def _extract_clean_raster_png(doc: fitz.Document, info: dict, xref_cache: dict = None):
    """
    Extract an isolated raster image directly from its PDF XRef (compositing /SMask transparency
    and applying CTM orientation) with document-wide XRef caching & zero-reencode pass-through
    for clean PNG/JPEG bitmaps. Returns (image_bytes, ext) or None.
    """
    xref = int(info.get("xref") or 0)
    if xref <= 0:
        return None
    tfm = info.get("transform")
    rot_deg = 0
    if tfm and len(tfm) >= 4:
        a, b, c, d = float(tfm[0]), float(tfm[1]), float(tfm[2]), float(tfm[3])
        if abs(a) < 1e-3 and abs(d) < 1e-3 and (abs(b) > 1e-3 or abs(c) > 1e-3):
            if b > 0 and c < 0:
                rot_deg = -90
            elif b < 0 and c > 0:
                rot_deg = 90
        elif a < -1e-3 and d < -1e-3:
            rot_deg = 180

    cache_key = (xref, rot_deg)
    if xref_cache is not None and cache_key in xref_cache:
        return xref_cache[cache_key]

    try:
        base = doc.extract_image(xref)
        if not base or not base.get("image"):
            if xref_cache is not None:
                xref_cache[cache_key] = None
            return None

        bw = int(base.get("width") or 0)
        bh = int(base.get("height") or 0)
        if bw <= 2 and bh <= 2:
            if xref_cache is not None:
                xref_cache[cache_key] = None
            return None

        smask_xref = int(base.get("smask") or 0)
        ext_low = str(base.get("ext") or "").lower()
        cs_name = str(base.get("colorspace") or "")

        if smask_xref == 0 and rot_deg == 0 and bw <= 1800 and bh <= 1800:
            if ext_low == "png":
                res = (base["image"], "png")
                if xref_cache is not None:
                    xref_cache[cache_key] = res
                return res
            if ext_low in ("jpeg", "jpg") and str(cs_name) not in ("4", "DeviceCMYK"):
                res = (base["image"], "jpg")
                if xref_cache is not None:
                    xref_cache[cache_key] = res
                return res

        if Image is None:
            return None
        pil_im = Image.open(io.BytesIO(base["image"]))
        pil_im.load()
        if pil_im.width <= 2 and pil_im.height <= 2:
            if xref_cache is not None:
                xref_cache[cache_key] = None
            return None

        if smask_xref > 0:
            try:
                mask_d = doc.extract_image(smask_xref)
                if mask_d and mask_d.get("image"):
                    mask_im = Image.open(io.BytesIO(mask_d["image"])).convert("L")
                    if mask_im.size != pil_im.size:
                        mask_im = mask_im.resize(pil_im.size, Image.BILINEAR)
                    pil_im = pil_im.convert("RGBA")
                    pil_im.putalpha(mask_im)
            except Exception:
                pass

        if pil_im.mode not in ("RGB", "RGBA"):
            pil_im = pil_im.convert("RGBA" if "A" in pil_im.getbands() else "RGB")

        if rot_deg != 0:
            pil_im = pil_im.rotate(rot_deg, expand=True)

        max_dim = 1800
        if pil_im.width > max_dim or pil_im.height > max_dim:
            sc = max_dim / float(max(pil_im.width, pil_im.height))
            pil_im = pil_im.resize(
                (max(1, int(round(pil_im.width * sc))), max(1, int(round(pil_im.height * sc)))),
                Image.BILINEAR,
            )

        out_io = io.BytesIO()
        if pil_im.mode == "RGB" and ext_low in ("jpeg", "jpg"):
            pil_im.save(out_io, format="JPEG", quality=88)
            res = (out_io.getvalue(), "jpg")
        else:
            pil_im.save(out_io, format="PNG", compress_level=1, optimize=False)
            res = (out_io.getvalue(), "png")
        if xref_cache is not None:
            xref_cache[cache_key] = res
        return res
    except Exception:
        if xref_cache is not None:
            xref_cache[cache_key] = None
        return None


def _render_vector_clips_no_text(doc: fitz.Document, page_idx: int, clip_rects: list, dpi: int = 150) -> list:
    """
    Batch-render isolated non-text vector graphic/chart clips for a page using ONE single-page
    text-stripped scratch copy (eliminates per-clip PDF clone & redaction overhead!).
    Returns list of (fitz.Rect, png_bytes).
    """
    if not clip_rects:
        return []
    out = []
    scratch = fitz.open()
    try:
        scratch.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        sp = scratch[0]
        try:
            sp.add_redact_annot(sp.rect, fill=None)
            sp.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE,
                graphics=getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0),
                text=getattr(fitz, "PDF_REDACT_TEXT_REMOVE", 0),
            )
        except Exception:
            pass
        for clip_r in clip_rects:
            try:
                pix = sp.get_pixmap(clip=clip_r & sp.rect, dpi=dpi, alpha=False)
                if pix.width >= 4 and pix.height >= 4:
                    out.append((clip_r, pix.tobytes("png")))
            except Exception:
                continue
    except Exception:
        return out
    finally:
        scratch.close()
    return out


def _render_vector_clip_no_text(doc: fitz.Document, page_idx: int, clip_r: fitz.Rect, dpi: int = 150) -> bytes:
    """Single-clip wrapper around _render_vector_clips_no_text."""
    res = _render_vector_clips_no_text(doc, page_idx, [clip_r], dpi=dpi)
    return res[0][1] if res else None


def _build_span_run_xml(sp: dict, annot_overlays: list = None, override_text: str = None) -> str:
    """Build one ISO OOXML <w:r> element for a single PyMuPDF text span."""
    txt = _clean_office_text(override_text if override_text is not None else (sp.get("text") or ""))
    if not txt:
        return ""
    sp_rect = fitz.Rect(sp.get("bbox", [0, 0, 0, 0]))
    raw_font = str(sp.get("font") or "")
    clean_font = _clean_pdf_font_name_for_office(raw_font)
    flags = int(sp.get("flags", 0) or 0)
    low_f = raw_font.lower()
    is_bold = bool(flags & 16) or ('bold' in low_f) or ('black' in low_f) or ('semibold' in low_f)
    is_italic = bool(flags & 2) or ('italic' in low_f) or ('oblique' in low_f)
    is_underline = False
    is_strike = False
    hl_name = ""

    for ov in (annot_overlays or []):
        ov_r = ov.get("rect")
        if ov_r and sp_rect.intersects(ov_r) and (sp_rect & ov_r).get_area() >= 0.30 * max(1.0, sp_rect.get_area()):
            kind = ov.get("kind")
            if kind == "highlight" and not hl_name:
                hl_name = ov.get("colorName", "yellow")
            elif kind == "underline":
                is_underline = True
            elif kind == "strike":
                is_strike = True

    sz_pt = max(6.0, min(72.0, float(sp.get("size", 11.0) or 11.0)))
    sz_half = max(12, min(144, int(round(sz_pt * 2.0))))
    color_int = int(sp.get("color", 0) or 0)
    hex_col = f"{(color_int >> 16) & 255:02X}{(color_int >> 8) & 255:02X}{color_int & 255:02X}"
    ef = xml_escape(clean_font)
    rpr_parts = [f'<w:rFonts w:ascii="{ef}" w:hAnsi="{ef}" w:cs="{ef}"/>']
    if is_bold:
        rpr_parts.append('<w:b/>')
    if is_italic:
        rpr_parts.append('<w:i/>')
    if is_strike:
        rpr_parts.append('<w:strike/>')
    rpr_parts.append(f'<w:color w:val="{hex_col}"/>')
    rpr_parts.append(f'<w:sz w:val="{sz_half}"/><w:szCs w:val="{sz_half}"/>')
    if hl_name:
        rpr_parts.append(f'<w:highlight w:val="{hl_name}"/>')
    if is_underline:
        rpr_parts.append('<w:u w:val="single"/>')
    return f'<w:r><w:rPr>{"".join(rpr_parts)}</w:rPr><w:t xml:space="preserve">{xml_escape(txt)}</w:t></w:r>'


def _extract_rich_runs_from_lines(lines_list: list, annot_overlays: list = None, preserve_breaks: bool = False) -> list:
    """Build ISO OOXML <w:r> XML runs from PyMuPDF text lines, preserving fonts, sizes, colors, styles, tabs & markup."""
    runs = []
    annot_overlays = annot_overlays or []
    prev_tail = ""
    for li, ln in enumerate(lines_list):
        if li > 0:
            if preserve_breaks:
                runs.append('<w:r><w:br/></w:r>')
            elif not prev_tail.endswith((" ", "-", "\t")):
                runs.append('<w:r><w:t xml:space="preserve"> </w:t></w:r>')
        seg_list = ln.get("_tab_segments")
        if seg_list:
            for si, seg in enumerate(seg_list):
                if si > 0:
                    runs.append('<w:r><w:tab/></w:r>')
                for sp in seg.get("spans", []):
                    if sp.get("render_mode", 0) == 3:
                        continue
                    r_xml = _build_span_run_xml(sp, annot_overlays)
                    if r_xml:
                        runs.append(r_xml)
                        prev_tail = _clean_office_text(sp.get("text") or "")
        else:
            for sp in ln.get("spans", []):
                if sp.get("render_mode", 0) == 3:
                    continue
                r_xml = _build_span_run_xml(sp, annot_overlays)
                if r_xml:
                    runs.append(r_xml)
                    prev_tail = _clean_office_text(sp.get("text") or "")
    return runs


def _build_word_table_xml(page: fitz.Page, tbl, drawings: list, avail_w_pt: float, left_margin_pt: float, annot_overlays: list) -> str:
    """
    Build a high-fidelity ISO OpenXML <w:tbl> with exact <w:tblGrid> column widths, merged cells
    (<w:gridSpan> + <w:vMerge>), sampled cell background shading, clean borders, and rich formatted runs.
    """
    tb_rect = fitz.Rect(tbl.bbox)
    raw_rows = tbl.extract() or []
    if not raw_rows:
        return ""

    # Derive canonical sorted column X-edges and row Y-edges from actual
    x_coords = [round(float(tb_rect.x0), 1), round(float(tb_rect.x1), 1)]
    y_coords = [round(float(tb_rect.y0), 1), round(float(tb_rect.y1), 1)]
    cell_rects_all = []
    try:
        for row_obj in (getattr(tbl, "rows", None) or []):
            for c_box in (getattr(row_obj, "cells", None) or []):
                if c_box is not None:
                    r = fitz.Rect(c_box)
                    cell_rects_all.append(r)
                    x_coords.extend([round(float(r.x0), 1), round(float(r.x1), 1)])
                    y_coords.extend([round(float(r.y0), 1), round(float(r.y1), 1)])
    except Exception:
        cell_rects_all = []

    def _cluster_edges(vals, tol=3.5):
        sv = sorted(vals)
        out = []
        for v in sv:
            if not out or (v - out[-1]) > tol:
                out.append(v)
        return out

    col_edges = _cluster_edges(x_coords, tol=4.0)
    row_edges = _cluster_edges(y_coords, tol=3.5)

    n_cols = max(1, len(col_edges) - 1)
    n_rows = max(1, len(row_edges) - 1)

    # against degenerate grid detection: fall back cleanly to raw_rows
    use_exact_grid = (len(cell_rects_all) > 0 and n_cols >= 1 and n_rows >= 1 and n_cols <= 40 and n_rows <= 400)
    if not use_exact_grid:
        n_rows = len(raw_rows)
        n_cols = max((len(r) for r in raw_rows), default=1)
        col_w_pt = [avail_w_pt / float(max(1, n_cols))] * n_cols
        col_edges = [tb_rect.x0 + i * (tb_rect.width / float(max(1, n_cols))) for i in range(n_cols + 1)]
        row_edges = [tb_rect.y0 + i * (tb_rect.height / float(max(1, n_rows))) for i in range(n_rows + 1)]
    else:
        col_w_pt = [max(18.0, col_edges[i + 1] - col_edges[i]) for i in range(n_cols)]

    # Scale widths proportionally ONLY if total table width exceeds Word
    total_w_pt = sum(col_w_pt)
    if total_w_pt > avail_w_pt and total_w_pt > 1.0:
        sc = avail_w_pt / total_w_pt
        col_w_pt = [max(16.0, w * sc) for w in col_w_pt]
        total_w_pt = sum(col_w_pt)

    col_w_twips = [max(320, int(round(w * 20.0))) for w in col_w_pt]
    tbl_w_twips = sum(col_w_twips)

    # Determine table alignment relative to printable page margins
    right_margin_x = left_margin_pt + avail_w_pt
    left_gap = max(0.0, tb_rect.x0 - left_margin_pt)
    right_gap = max(0.0, right_margin_x - tb_rect.x1)
    if left_gap > 16.0 and right_gap > 16.0 and abs(left_gap - right_gap) <= 24.0:
        tbl_jc = "center"
    elif left_gap > 36.0 and right_gap <= 14.0:
        tbl_jc = "right"
    else:
        tbl_jc = "left"

    # Map every grid slot (r, c) -> owner cell rect + span info
    grid_owner = [[None for _ in range(n_cols)] for _ in range(n_rows)]
    if use_exact_grid:
        def _nearest_edge(val, edges):
            return min(range(len(edges)), key=lambda i: abs(edges[i] - val))
        for cr in cell_rects_all:
            c0 = _nearest_edge(cr.x0, col_edges)
            c1 = max(c0 + 1, min(n_cols, _nearest_edge(cr.x1, col_edges)))
            r0 = _nearest_edge(cr.y0, row_edges)
            r1 = max(r0 + 1, min(n_rows, _nearest_edge(cr.y1, row_edges)))
            if r0 >= n_rows or c0 >= n_cols:
                continue
            cell_obj = {"r0": r0, "r1": r1, "c0": c0, "c1": c1, "rect": cr}
            for rr in range(r0, r1):
                for cc in range(c0, c1):
                    if grid_owner[rr][cc] is None:
                        grid_owner[rr][cc] = cell_obj

    # Fill any uncovered grid cells cleanly
    for rr in range(n_rows):
        for cc in range(n_cols):
            if grid_owner[rr][cc] is None:
                fallback_r = fitz.Rect(col_edges[cc], row_edges[rr], col_edges[cc + 1], row_edges[rr + 1])
                grid_owner[rr][cc] = {"r0": rr, "r1": rr + 1, "c0": cc, "c1": cc + 1, "rect": fallback_r}

    tbl_parts = [
        '<w:tbl>'
        '<w:tblPr>'
        f'<w:tblW w:w="{tbl_w_twips}" w:type="dxa"/>'
        f'<w:jc w:val="{tbl_jc}"/>'
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '</w:tblBorders>'
        '<w:tblLayout w:type="fixed"/>'
        '<w:tblCellMar>'
        '<w:top w:w="60" w:type="dxa"/><w:left w:w="90" w:type="dxa"/>'
        '<w:bottom w:w="60" w:type="dxa"/><w:right w:w="90" w:type="dxa"/>'
        '</w:tblCellMar>'
        '</w:tblPr>'
        '<w:tblGrid>' + ''.join(f'<w:gridCol w:w="{w}"/>' for w in col_w_twips) + '</w:tblGrid>'
    ]

    for rr in range(n_rows):
        tr_pr = '<w:trPr><w:tblHeader/><w:cantSplit/></w:trPr>' if rr == 0 else '<w:trPr><w:cantSplit/></w:trPr>'
        tbl_parts.append(f'<w:tr>{tr_pr}')
        cc = 0
        while cc < n_cols:
            cell_obj = grid_owner[rr][cc]
            col_span = max(1, cell_obj["c1"] - cell_obj["c0"])
            row_span = max(1, cell_obj["r1"] - cell_obj["r0"])
            is_vmerge_cont = (rr > cell_obj["r0"])
            # Skip interior horizontally merged columns
            if cc > cell_obj["c0"]:
                cc += 1
                continue

            span_w_twips = sum(col_w_twips[cc:min(n_cols, cc + col_span)])
            tc_pr_parts = [f'<w:tcW w:w="{span_w_twips}" w:type="dxa"/>']
            if col_span > 1:
                tc_pr_parts.append(f'<w:gridSpan w:val="{col_span}"/>')
            if row_span > 1:
                tc_pr_parts.append('<w:vMerge/>' if is_vmerge_cont else '<w:vMerge w:val="restart"/>')

            fill_hex = _sample_rect_fill_hex(drawings, cell_obj["rect"], page.rect)
            if not fill_hex and rr == 0 and not is_vmerge_cont:
                fill_hex = "F1F5F9"
            if fill_hex:
                tc_pr_parts.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
            tc_pr_parts.append('<w:vAlign w:val="center"/>')

            if is_vmerge_cont:
                tbl_parts.append(f'<w:tc><w:tcPr>{"".join(tc_pr_parts)}</w:tcPr><w:p/></w:tc>')
                cc += col_span
                continue

            # Extract rich text paragraphs directly inside cell rect
            cr = cell_obj["rect"]
            clip_r = fitz.Rect(cr.x0 - 0.5, cr.y0 - 0.5, cr.x1 + 0.5, cr.y1 + 0.5) & page.rect
            c_dict = page.get_text("dict", clip=clip_r, flags=_DOCX_TEXT_FLAGS) or {}
            cell_paras = []
            for blk in c_dict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                b_lines = blk.get("lines", [])
                if not b_lines:
                    continue
                runs_xml = _extract_rich_runs_from_lines(b_lines, annot_overlays)
                if not runs_xml:
                    continue
                # Estimate cell horizontal alignment
                bx0 = min(ln["bbox"][0] for ln in b_lines if ln.get("bbox"))
                bx1 = max(ln["bbox"][2] for ln in b_lines if ln.get("bbox"))
                lg = max(0.0, bx0 - cr.x0)
                rg = max(0.0, cr.x1 - bx1)
                if cr.width > 20 and lg > 6.0 and rg > 6.0 and abs(lg - rg) <= 10.0:
                    c_jc = "center"
                elif cr.width > 20 and lg > 12.0 and rg <= 7.0:
                    c_jc = "right"
                else:
                    c_jc = "left"
                cell_paras.append(
                    f'<w:p><w:pPr><w:spacing w:before="20" w:after="20" w:line="240" w:lineRule="auto"/>'
                    f'<w:jc w:val="{c_jc}"/></w:pPr>{"".join(runs_xml)}</w:p>'
                )

            # Fallback to tbl.extract() plain string if clipped dict yielded empty
            if not cell_paras and rr < len(raw_rows) and cc < len(raw_rows[rr]) and raw_rows[rr][cc]:
                fallback_txt = xml_escape(_sanitize_xml_text(raw_rows[rr][cc]).strip())
                b_tag = '<w:b/>' if rr == 0 else ''
                cell_paras.append(
                    f'<w:p><w:pPr><w:spacing w:before="20" w:after="20"/></w:pPr>'
                    f'<w:r><w:rPr>{b_tag}<w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr>'
                    f'<w:t xml:space="preserve">{fallback_txt}</w:t></w:r></w:p>'
                )
            if not cell_paras:
                cell_paras.append('<w:p/>')

            tbl_parts.append(f'<w:tc><w:tcPr>{"".join(tc_pr_parts)}</w:tcPr>{"".join(cell_paras)}</w:tc>')
            cc += col_span
        tbl_parts.append('</w:tr>')

    tbl_parts.append('</w:tbl>')
    return ''.join(tbl_parts)


_DOCX_PAGE_NUM_RE = re.compile(r'^\s*(\d{1,5})\s*(?:/|of)\s*(\d{1,5})\s*$', re.IGNORECASE)
_DOCX_BULLET_RE = re.compile(r'^(?:[•◦▪■★➤✓✔✗✘–—\-*]|\d{1,3}[.)]|[a-zA-Z][.)])\s+')
_DOCX_MONO_HINTS = ('courier', 'consolas', 'mono', 'menlo', 'inconsolata', 'sourcecode', 'fira code', 'dejavu sans mono')


def _norm_hf_sig(txt: str) -> str:
    """Digit-normalized signature for detecting repeating running headers & footers across pages."""
    s = re.sub(r'\d+', '#', _clean_office_text(txt or '').strip().lower())
    return re.sub(r'\s+', ' ', s).strip()


def _group_lines_by_baseline(raw_lines: list) -> list:
    ordered = sorted(raw_lines, key=lambda l: (round(float(l["bbox"][1]), 1), float(l["bbox"][0])))
    rows = []
    for ln in ordered:
        lb = ln.get("bbox")
        if not lb or len(lb) < 4:
            continue
        vis_spans = [sp for sp in (ln.get("spans") or []) if sp.get("render_mode", 0) != 3 and _clean_office_text(sp.get("text") or "").strip()]
        if not vis_spans:
            continue
        y0, y1 = float(lb[1]), float(lb[3])
        cy, lh = 0.5 * (y0 + y1), max(6.0, y1 - y0)
        item = (float(lb[0]), float(lb[2]), y0, y1, vis_spans)
        match = next((r for r in reversed(rows[-4:]) if abs(cy - r["_cy"]) <= max(3.5, max(r["_h"], lh) * 0.36)), None)
        if match is not None:
            match["_items"].append(item)
            match["_cy"] = 0.5 * (match["_cy"] + cy)
            match["_h"] = max(match["_h"], lh)
        else:
            rows.append({"_cy": cy, "_h": lh, "_items": [item]})
    return rows


def _maybe_insert_join_space(prev: dict, ix0: float, iy0: float, iy1: float, ispans: list, gap: float):
    if not prev["spans"]:
        return
    is_ocr_pair = bool(prev["spans"][-1].get("_ocr_word") and ispans[0].get("_ocr_word"))
    if not (gap >= 1.5 or (is_ocr_pair and gap >= -3.0)):
        return
    last_t = prev["spans"][-1].get("text") or ""
    first_t = ispans[0].get("text") or ""
    if not last_t.endswith(" ") and not first_t.startswith(" "):
        prev["spans"].append({
            "text": " ",
            "font": ispans[0].get("font", "Helvetica"),
            "size": ispans[0].get("size", 11.0),
            "color": ispans[0].get("color", 0),
            "flags": 0,
            "bbox": [prev["x1"], iy0, ix0, iy1],
        })


def _merge_baseline_row_segments(items: list, tab_gap_pt: float) -> list:
    ordered = sorted(items, key=lambda it: it[0])
    segments = [{"x0": ordered[0][0], "x1": ordered[0][1], "y0": ordered[0][2], "y1": ordered[0][3], "spans": list(ordered[0][4])}]
    for (ix0, ix1, iy0, iy1, ispans) in ordered[1:]:
        prev = segments[-1]
        gap = ix0 - prev["x1"]
        if gap >= tab_gap_pt:
            segments.append({"x0": ix0, "x1": ix1, "y0": iy0, "y1": iy1, "spans": list(ispans)})
            continue
        _maybe_insert_join_space(prev, ix0, iy0, iy1, ispans, gap)
        prev["spans"].extend(ispans)
        prev["x1"] = max(prev["x1"], ix1)
        prev["y0"] = min(prev["y0"], iy0)
        prev["y1"] = max(prev["y1"], iy1)
    return segments


def _merge_same_baseline_lines(raw_lines: list, tab_gap_pt: float = 24.0) -> list:
    """Group PyMuPDF lines sharing a horizontal baseline into visual lines."""
    if not raw_lines:
        return []
    out = []
    for row in _group_lines_by_baseline(raw_lines):
        segments = _merge_baseline_row_segments(row["_items"], tab_gap_pt)
        all_spans = [sp for seg in segments for sp in seg["spans"]]
        x0 = min(seg["x0"] for seg in segments)
        y0 = min(seg["y0"] for seg in segments)
        x1 = max(seg["x1"] for seg in segments)
        y1 = max(seg["y1"] for seg in segments)
        max_sz = max(float(sp.get("size", 11.0) or 11.0) for sp in all_spans)
        fonts_low = [str(sp.get("font") or "").lower() for sp in all_spans]
        is_mono = any(any(mh in fl for mh in _DOCX_MONO_HINTS) for fl in fonts_low)
        bold_chars = sum(len(_clean_office_text(sp.get("text") or "").strip()) for sp in all_spans if (int(sp.get("flags", 0) or 0) & 16) or ('bold' in str(sp.get("font") or "").lower()))
        tot_chars = max(1, sum(len(_clean_office_text(sp.get("text") or "").strip()) for sp in all_spans))
        full_txt = " ".join("".join(_clean_office_text(sp.get("text") or "") for sp in seg["spans"]).strip() for seg in segments).strip()
        out.append({
            "bbox": [x0, y0, x1, y1],
            "spans": all_spans,
            "_tab_segments": segments if len(segments) > 1 else None,
            "_size": max_sz,
            "_font_clean": _clean_pdf_font_name_for_office(all_spans[0].get("font") or ""),
            "_is_bold": (bold_chars / tot_chars) >= 0.65,
            "_is_mono": is_mono,
            "_text": full_txt,
        })
    out.sort(key=lambda l: (round(l["bbox"][1], 1), l["bbox"][0]))
    return out


def _detect_doc_running_hf_and_margins(doc: fitz.Document) -> dict:
    """
    Document-wide generic analyzer (works on ANY PDF, 1 page or 500 pages):
      1. Computes stable body-text margins & median body font size per page-size bucket.
      2. Detects running Header and Footer zones (via cross-page repeating normalized signatures,
         standard page-number patterns, and wide top/bottom horizontal separator rules).
    """
    total_pages = len(doc)
    top_sig_pages = {}
    bot_sig_pages = {}
    page_cache = []
    body_lefts = []
    body_rights = []
    body_sizes = []

    for p_idx in range(total_pages):
        pg = doc[p_idx]
        pw, ph = max(144.0, float(pg.rect.width)), max(144.0, float(pg.rect.height))
        hdr_lim = min(84.0, ph * 0.11)
        ftr_lim = max(ph - 84.0, ph * 0.88)

        hdr_rule_y = None
        ftr_rule_y = None
        p_drawings = []
        try:
            p_drawings = pg.get_drawings() or []
            for d in p_drawings:
                dr = d.get("rect")
                if not dr:
                    continue
                if (dr.x1 - dr.x0) >= pw * 0.42 and (dr.y1 - dr.y0) <= 3.5:
                    if dr.y1 <= hdr_lim:
                        hdr_rule_y = max(hdr_rule_y or 0.0, float(dr.y1))
                    elif dr.y0 >= ftr_lim:
                        ftr_rule_y = min(ftr_rule_y if ftr_rule_y is not None else ph, float(dr.y0))
        except Exception:
            p_drawings = []

        td = pg.get_text("dict", flags=_DOCX_TEXT_FLAGS) or {}
        raw_lines = [ln for b in td.get("blocks", []) if b.get("type") == 0 for ln in b.get("lines", [])]
        vis_lines = _merge_same_baseline_lines(raw_lines, tab_gap_pt=24.0)

        top_cands = []
        bot_cands = []
        for ln in vis_lines:
            lx0, ly0, lx1, ly1 = ln["bbox"]
            if ly1 <= (hdr_rule_y + 2.0 if hdr_rule_y else min(58.0, ph * 0.085)):
                top_cands.append(ln)
                sig = _norm_hf_sig(ln["_text"])
                if sig:
                    top_sig_pages.setdefault(sig, set()).add(p_idx)
            elif ly0 >= (ftr_rule_y - 2.0 if ftr_rule_y else max(ph - 64.0, ph * 0.90)):
                bot_cands.append(ln)
                sig = _norm_hf_sig(ln["_text"])
                if sig:
                    bot_sig_pages.setdefault(sig, set()).add(p_idx)
            else:
                if (lx1 - lx0) >= pw * 0.25:
                    body_lefts.append(lx0)
                    body_rights.append(lx1)
                body_sizes.append(ln["_size"])

        page_cache.append({
            "pw": pw, "ph": ph, "hdr_rule_y": hdr_rule_y, "ftr_rule_y": ftr_rule_y,
            "top_cands": top_cands, "bot_cands": bot_cands,
            "drawings": p_drawings, "all_vis_lines": vis_lines,
        })

    body_sizes.sort()
    body_median_sz = body_sizes[len(body_sizes) // 2] if body_sizes else 11.0
    body_lefts.sort()
    body_rights.sort()
    doc_left_m = max(36.0, min(84.0, body_lefts[int(len(body_lefts) * 0.12)])) if body_lefts else 54.0
    doc_right_edge = body_rights[int(len(body_rights) * 0.90)] if body_rights else 540.0

    # Decide exact header/footer lines per page
    min_rep = 2 if total_pages >= 2 else 999
    per_page_hf = []
    for p_idx, pc in enumerate(page_cache):
        pw, ph = pc["pw"], pc["ph"]
        hdr_rule_y = pc["hdr_rule_y"]
        ftr_rule_y = pc["ftr_rule_y"]

        hdr_lines = []
        for ln in pc["top_cands"]:
            sig = _norm_hf_sig(ln["_text"])
            is_above_rule = bool(hdr_rule_y and ln["bbox"][3] <= hdr_rule_y + 2.5)
            repeats = len(top_sig_pages.get(sig, set())) >= min_rep
            if is_above_rule or repeats:
                hdr_lines.append(ln)

        ftr_lines = []
        for ln in pc["bot_cands"]:
            sig = _norm_hf_sig(ln["_text"])
            is_below_rule = bool(ftr_rule_y and ln["bbox"][1] >= ftr_rule_y - 2.5)
            repeats = len(bot_sig_pages.get(sig, set())) >= min_rep
            is_pgnum = bool(_DOCX_PAGE_NUM_RE.match(ln["_text"]) or re.match(r'^(?:page\s+)?\d{1,5}$', ln["_text"], re.I))
            if is_below_rule or repeats or is_pgnum:
                ftr_lines.append(ln)

        hdr_y_cut = max(
            [ln["bbox"][3] for ln in hdr_lines] + ([hdr_rule_y] if hdr_rule_y else []),
            default=0.0,
        )
        ftr_y_cut = min(
            [ln["bbox"][1] for ln in ftr_lines] + ([ftr_rule_y] if ftr_rule_y else []),
            default=ph,
        )
        hdr_sig = "|".join(_norm_hf_sig(ln["_text"]) for ln in hdr_lines) + (f"|R{int(bool(hdr_rule_y))}" if hdr_lines else "")
        ftr_sig = "|".join(_norm_hf_sig(ln["_text"]) for ln in ftr_lines) + (f"|R{int(bool(ftr_rule_y))}" if ftr_lines else "")

        per_page_hf.append({
            "hdr_lines": hdr_lines,
            "ftr_lines": ftr_lines,
            "hdr_rule_y": hdr_rule_y,
            "ftr_rule_y": ftr_rule_y,
            "hdr_y_cut": hdr_y_cut,
            "ftr_y_cut": ftr_y_cut,
            "hdr_sig": hdr_sig,
            "ftr_sig": ftr_sig,
            "geom_key": (int(round(pw / 4.0)), int(round(ph / 4.0))),
            "drawings": pc.get("drawings") or [],
            "all_vis_lines": pc.get("all_vis_lines") or [],
        })

    return {
        "body_median_sz": body_median_sz,
        "doc_left_m": doc_left_m,
        "doc_right_edge": doc_right_edge,
        "per_page_hf": per_page_hf,
    }


def _reconstruct_paragraphs_from_lines(vis_lines: list, col_left: float, col_right: float, body_median_sz: float, drawings: list, page_rect: fitz.Rect) -> list:
    """
    Generic Cross-Block Paragraph Reconstructor (solves single-line PDF block fragmentation!):
    Groups consecutive visual lines into true flowing paragraphs while cleanly breaking on:
      - Headings, monospace/code blocks, bullet/numbered list starts, tab-split rows,
      - Significant horizontal indent changes, or intentional vertical spacing gaps.
    """
    if not vis_lines:
        return []
    col_w = max(80.0, col_right - col_left)

    def _is_heading_line(ln):
        if ln["_is_mono"] or ln.get("_tab_segments"):
            return False
        t = ln["_text"]
        if len(t) > 125:
            return False
        if ln["_size"] >= body_median_sz * 1.18:
            return True
        if ln["_is_bold"] and ln["_size"] >= body_median_sz * 0.98 and len(t) <= 85 and not t.endswith(('.', ',', ';')):
            return True
        return False

    groups = [[vis_lines[0]]]
    for ln in vis_lines[1:]:
        prev = groups[-1][-1]
        p_b = prev["bbox"]
        c_b = ln["bbox"]
        line_h = max(8.0, p_b[3] - p_b[1])
        v_gap = c_b[1] - p_b[3]

        same_mono = (prev["_is_mono"] == ln["_is_mono"])
        same_sz = abs(prev["_size"] - ln["_size"]) <= 1.1
        same_fam = (prev["_font_clean"].lower() == ln["_font_clean"].lower()) or same_mono
        starts_bullet = bool(_DOCX_BULLET_RE.match(ln["_text"]))
        has_tabs = bool(prev.get("_tab_segments") or ln.get("_tab_segments"))
        prev_hdr = _is_heading_line(prev)
        cur_hdr = _is_heading_line(ln)
        dx0 = c_b[0] - p_b[0]

        # Monospace/code blocks merge consecutive tightly spaced lines with
        if prev["_is_mono"] and ln["_is_mono"] and -2.0 <= v_gap <= max(7.0, line_h * 0.75) and abs(dx0) <= 48.0:
            groups[-1].append(ln)
            continue

        # Never merge across headings, tabs, font-size changes, bullet
        if has_tabs or starts_bullet or prev_hdr or cur_hdr or (not same_mono) or (not same_sz) or (not same_fam):
            groups.append([ln])
            continue
        if v_gap < -2.5 or v_gap > max(6.0, line_h * 0.65):
            groups.append([ln])
            continue

        # Check horizontal continuity:
        aligned_left = abs(dx0) <= 6.0
        hanging_cont = (len(groups[-1]) == 1 and 0.0 < dx0 <= 32.0 and bool(_DOCX_BULLET_RE.match(prev["_text"])))
        first_line_cont = (len(groups[-1]) == 1 and -32.0 <= dx0 < -4.0)
        # Ensure previous line actually wrapped near the right margin
        prev_fill_ratio = (p_b[2] - p_b[0]) / max(1.0, col_right - p_b[0])
        prev_ends_sentence = prev["_text"].rstrip().endswith(('.', '!', '?', ':'))
        looks_wrapped = (prev_fill_ratio >= 0.72) or (not prev_ends_sentence and prev_fill_ratio >= 0.45)

        if (aligned_left or hanging_cont or first_line_cont) and looks_wrapped:
            groups[-1].append(ln)
        else:
            groups.append([ln])

    return groups


def _build_hf_part_xml(
    root_tag: str,
    lines_list: list,
    logo_item: dict,
    has_rule: bool,
    rule_pos: str,
    avail_w_pt: float,
    left_m: float,
    pw: float,
    right_m: float,
    use_dynamic_page_fields: bool,
    doc_pr_id_box: list,
) -> tuple:
    """
    Build valid OOXML word/header*.xml (<w:hdr>) or word/footer*.xml (<w:ftr>) with right tab stops,
    optional separator border rule, optional dynamic PAGE/SECTIONPAGES fields, and optional header logo.
    Returns (part_xml, part_rels_list).
    """
    part_rels = []
    avail_tw = max(1440, int(round(avail_w_pt * 20.0)))
    bdr_xml = ""
    if has_rule:
        side = "bottom" if rule_pos == "bottom" else "top"
        bdr_xml = f'<w:pBdr><w:{side} w:val="single" w:sz="4" w:space="4" w:color="94A3B8"/></w:pBdr>'

    paras = []

    def _emit_hf_runs(spans_list):
        out_r = []
        for sp in spans_list:
            txt_clean = _clean_office_text(sp.get("text") or "")
            if not txt_clean:
                continue
            m_pg = _DOCX_PAGE_NUM_RE.match(txt_clean) if use_dynamic_page_fields else None
            if m_pg:
                # Preserve exact font/size/color styling on dynamic PAGE /
                sz_pt = max(6.0, min(36.0, float(sp.get("size", 9.0) or 9.0)))
                sz_half = max(12, int(round(sz_pt * 2.0)))
                cf = xml_escape(_clean_pdf_font_name_for_office(str(sp.get("font") or "")))
                ci = int(sp.get("color", 0) or 0)
                hx = f"{(ci >> 16) & 255:02X}{(ci >> 8) & 255:02X}{ci & 255:02X}"
                rpr = f'<w:rPr><w:rFonts w:ascii="{cf}" w:hAnsi="{cf}" w:cs="{cf}"/><w:color w:val="{hx}"/><w:sz w:val="{sz_half}"/><w:szCs w:val="{sz_half}"/></w:rPr>'
                out_r.append(f'<w:fldSimple w:instr=" PAGE "><w:r>{rpr}<w:t>{xml_escape(m_pg.group(1))}</w:t></w:r></w:fldSimple>')
                out_r.append(f'<w:r>{rpr}<w:t xml:space="preserve">/</w:t></w:r>')
                out_r.append(f'<w:fldSimple w:instr=" SECTIONPAGES "><w:r>{rpr}<w:t>{xml_escape(m_pg.group(2))}</w:t></w:r></w:fldSimple>')
            else:
                r_x = _build_span_run_xml(sp)
                if r_x:
                    out_r.append(r_x)
        return out_r

    # If a header logo sits alongside the first header line (e.g
    logo_used = False
    logo_run_xml = ""
    if logo_item and logo_item.get("img_fname"):
        rid_h = "rId1"
        part_rels.append((
            rid_h,
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            f'media/{logo_item["img_fname"]}',
        ))
        cx_emu = max(12700, int(round(logo_item["w_pt"] * 12700.0)))
        cy_emu = max(12700, int(round(logo_item["h_pt"] * 12700.0)))
        doc_pr_id_box[0] += 1
        logo_run_xml = f'<w:r>{_build_word_drawing_xml(rid_h, doc_pr_id_box[0], cx_emu, cy_emu, logo_item["img_fname"])}</w:r>'

    for li, ln in enumerate(lines_list):
        segs = ln.get("_tab_segments")
        lb = ln["bbox"]
        p_bdr = bdr_xml if (li == len(lines_list) - 1 and rule_pos == "bottom") or (li == 0 and rule_pos == "top") else ""
        if segs and len(segs) >= 2:
            # Left + Right (or Left + Center + Right) cleanly pinned with OOXML
            tabs_xml = f'<w:tabs><w:tab w:val="right" w:pos="{avail_tw}"/></w:tabs>'
            if len(segs) >= 3:
                tabs_xml = f'<w:tabs><w:tab w:val="center" w:pos="{avail_tw // 2}"/><w:tab w:val="right" w:pos="{avail_tw}"/></w:tabs>'
            runs_xml = []
            if logo_run_xml and not logo_used and li == 0:
                runs_xml.append(logo_run_xml)
                runs_xml.append('<w:r><w:t xml:space="preserve">  </w:t></w:r>')
                logo_used = True
            for si, seg in enumerate(segs[:3]):
                if si > 0:
                    runs_xml.append('<w:r><w:tab/></w:r>')
                runs_xml.extend(_emit_hf_runs(seg["spans"]))
            paras.append(
                f'<w:p><w:pPr>{p_bdr}{tabs_xml}<w:spacing w:before="0" w:after="40"/><w:jc w:val="left"/></w:pPr>'
                f'{"".join(runs_xml)}</w:p>'
            )
        else:
            lg = max(0.0, lb[0] - left_m)
            rg = max(0.0, (pw - right_m) - lb[2])
            if logo_run_xml and not logo_used and li == 0 and lg > 60.0:
                # Logo on left + right-aligned header title on same baseline via
                tabs_xml = f'<w:tabs><w:tab w:val="right" w:pos="{avail_tw}"/></w:tabs>'
                runs_xml = [logo_run_xml, '<w:r><w:tab/></w:r>'] + _emit_hf_runs(ln["spans"])
                logo_used = True
                paras.append(
                    f'<w:p><w:pPr>{p_bdr}{tabs_xml}<w:spacing w:before="0" w:after="40"/><w:jc w:val="left"/></w:pPr>'
                    f'{"".join(runs_xml)}</w:p>'
                )
            else:
                mid_x = 0.5 * (lb[0] + lb[2])
                col_mid = left_m + 0.5 * avail_w_pt
                if lg > 48.0 and rg <= 24.0:
                    jc = "right"
                elif abs(mid_x - col_mid) <= 14.0 and lg > 24.0 and rg > 24.0:
                    jc = "center"
                else:
                    jc = "left"
                runs_xml = _emit_hf_runs(ln["spans"])
                paras.append(
                    f'<w:p><w:pPr>{p_bdr}<w:spacing w:before="0" w:after="40"/><w:jc w:val="{jc}"/></w:pPr>'
                    f'{"".join(runs_xml)}</w:p>'
                )

    if logo_run_xml and not logo_used:
        paras.insert(0, f'<w:p><w:pPr>{bdr_xml if not paras else ""}<w:spacing w:before="0" w:after="40"/></w:pPr>{logo_run_xml}</w:p>')

    if not paras:
        paras.append('<w:p/>')

    xml_str = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:{root_tag} '
        f'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        f'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        f'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        + ''.join(paras)
        + f'</w:{root_tag}>'
    )
    return xml_str, part_rels


def _get_page_hidden_ocr_rects(page: fitz.Page) -> list:
    """ISS-109: Detects genuine OCR invisible text rects (PDF render_mode == 3) via PyMuPDF texttrace."""
    out = []
    try:
        for tr in (page.get_texttrace() or []):
            if tr.get("type") == 3 and tr.get("bbox"):
                r = fitz.Rect(tr["bbox"])
                if not r.is_empty and r.width >= 1.0 and r.height >= 1.0:
                    out.append(r)
    except Exception:
        pass
    return out


def _rect_matches_any_ocr_trace(rect: fitz.Rect, hidden_ocr_rects: list, min_ratio: float = 0.35) -> bool:
    """Cumulative overlap check: PyMuPDF merges adjacent word-level render_mode==3 traces into wider line spans."""
    if not hidden_ocr_rects or rect.is_empty:
        return False
    area = max(1.0, rect.get_area())
    covered = 0.0
    for hr in hidden_ocr_rects:
        if rect.intersects(hr):
            covered += (rect & hr).get_area()
            if covered / area >= min_ratio:
                return True
    return False


def _append_line_span_meta(span_meta: list, ln: dict):
    for sp in (ln.get("spans") or []):
        sb = sp.get("bbox")
        if sb and len(sb) >= 4:
            span_meta.append((fitz.Rect(sb), sp))


def _collect_page_dict_span_meta(page: fitz.Page) -> list:
    span_meta = []
    try:
        tdict = page.get_text("dict", flags=_DOCX_TEXT_FLAGS) or {}
    except Exception:
        return span_meta
    for blk in (tdict.get("blocks") or []):
        if blk.get("type") != 0:
            continue
        for ln in (blk.get("lines") or []):
            _append_line_span_meta(span_meta, ln)
    return span_meta


def _find_best_overlapping_span(wr: fitz.Rect, span_meta: list):
    best_sp = None
    best_ov = 0.0
    for sr, sp in span_meta:
        if wr.intersects(sr):
            ov = (wr & sr).get_area()
            if ov > best_ov:
                best_ov = ov
                best_sp = sp
    return best_sp


def _build_ocr_word_span(w, hidden_ocr_rects: list, native_text_rects: list, span_meta: list):
    if len(w) < 5:
        return None
    txt = _clean_office_text(str(w[4] or "")).strip()
    if not txt:
        return None
    wr = fitz.Rect(float(w[0]), float(w[1]), float(w[2]), float(w[3]))
    if wr.is_empty or wr.width < 1.0 or wr.height < 1.0:
        return None
    if not _rect_matches_any_ocr_trace(wr, hidden_ocr_rects, 0.35):
        return None
    wa = max(1.0, wr.get_area())
    if any(wr.intersects(nr) and ((wr & nr).get_area() / wa) >= 0.45 for nr in native_text_rects):
        return None
    best_sp = _find_best_overlapping_span(wr, span_meta)
    return {
        "text": txt,
        "bbox": [float(wr.x0), float(wr.y0), float(wr.x1), float(wr.y1)],
        "size": float(best_sp.get("size", 11.0)) if best_sp else max(7.0, min(48.0, float(wr.height) * 0.85)),
        "font": str(best_sp.get("font") or "Helvetica") if best_sp else "Helvetica",
        "flags": int(best_sp.get("flags", 0) or 0) if best_sp else 0,
        "color": int(best_sp.get("color", 0) or 0) if best_sp else 0,
        "render_mode": 3,
        "_ocr_word": True,
    }


def _extract_page_ocr_hidden_spans(page: fitz.Page, hidden_ocr_rects: list, native_text_rects: list) -> list:
    """Extract word-level hidden OCR spans not duplicating visible native text."""
    if not hidden_ocr_rects:
        return []
    span_meta = _collect_page_dict_span_meta(page)
    try:
        words = page.get_text("words", flags=_DOCX_TEXT_FLAGS) or []
    except Exception:
        words = []
    out = []
    for w in words:
        sp = _build_ocr_word_span(w, hidden_ocr_rects, native_text_rects, span_meta)
        if sp is not None:
            out.append(sp)
    return out


def _find_tightest_image_entry(sr: fitz.Rect, entry_rects: list) -> int:
    cx, cy = 0.5 * (sr.x0 + sr.x1), 0.5 * (sr.y0 + sr.y1)
    best_i = -1
    best_area = float("inf")
    for idx, ir in entry_rects:
        if ir.width < 16.0 or ir.height < 12.0:
            continue
        if (ir.x0 - 3.0) <= cx <= (ir.x1 + 3.0) and (ir.y0 - 3.0) <= cy <= (ir.y1 + 3.0):
            ia = ir.get_area()
            if ia < best_area:
                best_area = ia
                best_i = idx
    return best_i


def _map_ocr_spans_to_image_entries(ocr_spans: list, raw_img_entries: list, page_rect: fitz.Rect) -> tuple:
    """Assign each OCR span to its tightest enclosing raster image entry."""
    by_idx = {}
    unassigned = []
    if not ocr_spans or not raw_img_entries:
        return by_idx, list(ocr_spans or [])
    entry_rects = [(i, (e["rect"] & page_rect)) for i, e in enumerate(raw_img_entries)]
    for sp in ocr_spans:
        best_i = _find_tightest_image_entry(fitz.Rect(sp["bbox"]), entry_rects)
        if best_i >= 0:
            by_idx.setdefault(best_i, []).append(sp)
        else:
            unassigned.append(sp)
    return by_idx, unassigned


def _ocr_span_qualifies_image(spans: list) -> bool:
    """
    Gate rule (ISS-109): Only convert an image when OCR actually recognized real readable words inside it.
    Guards against camera photos with stray 1-2 char OCR noise specks while converting genuine OCR'd scans/screenshots.
    """
    if not spans:
        return False
    real_words = 0
    alpha_chars = 0
    alnum_chars = 0
    for s in spans:
        t = _clean_office_text(s.get("text") or "").strip()
        for tok in t.split():
            cleaned_tok = re.sub(r'[^A-Za-z0-9\u0900-\u097F]', '', tok)
            if len(cleaned_tok) >= 2 and any(ch.isalpha() for ch in cleaned_tok):
                real_words += 1
            alpha_chars += sum(1 for ch in cleaned_tok if ch.isalpha())
            alnum_chars += len(cleaned_tok)
    return (real_words >= 2 and alnum_chars >= 8 and alpha_chars >= 4) or (real_words >= 1 and alpha_chars >= 8)


def _sample_patch_bg_rgb(rgb_arr, px0: int, py0: int, px1: int, py1: int, patch):
    ih, iw = rgb_arr.shape[:2]
    bx0, by0 = max(0, px0 - 3), max(0, py0 - 3)
    bx1, by1 = min(iw, px1 + 3), min(ih, py1 + 3)
    rims = []
    if by0 < py0:
        rims.append(rgb_arr[by0:py0, bx0:bx1].reshape(-1, 3))
    if py1 < by1:
        rims.append(rgb_arr[py1:by1, bx0:bx1].reshape(-1, 3))
    if bx0 < px0:
        rims.append(rgb_arr[py0:py1, bx0:px0].reshape(-1, 3))
    if px1 < bx1:
        rims.append(rgb_arr[py0:py1, px1:bx1].reshape(-1, 3))
    src = np.concatenate(rims, axis=0) if rims else patch.reshape(-1, 3)
    return np.median(src, axis=0).astype(np.float32)


def _estimate_ink_color_and_bold(patch, bg_rgb, py0: int, py1: int, col_int: int, is_bold: bool) -> tuple:
    dist = np.linalg.norm(patch.astype(np.float32) - bg_rgb, axis=2)
    ink_mask = dist >= max(30.0, float(np.percentile(dist, 85)) * 0.70)
    if np.count_nonzero(ink_mask) >= 4:
        ink_px = patch[ink_mask]
        ink_d = dist[ink_mask]
        core = ink_px[ink_d >= float(np.percentile(ink_d, 50))]
        med = np.median(core if core.size else ink_px, axis=0)
        rc, gc, bc = int(round(float(med[0]))), int(round(float(med[1]))), int(round(float(med[2])))
        chroma = max(rc, gc, bc) - min(rc, gc, bc)
        bg_lum = 0.299 * float(bg_rgb[0]) + 0.587 * float(bg_rgb[1]) + 0.114 * float(bg_rgb[2])
        if bg_lum >= 128.0 and chroma < 24 and max(rc, gc, bc) < 95:
            rc, gc, bc = 31, 35, 40
        elif bg_lum < 110.0 and chroma < 24 and min(rc, gc, bc) > 205:
            rc, gc, bc = 255, 255, 255
        col_int = ((rc & 255) << 16) | ((gc & 255) << 8) | (bc & 255)
    if not is_bold and cv2 is not None and np.count_nonzero(ink_mask) >= 12:
        try:
            dt = cv2.distanceTransform(ink_mask.astype(np.uint8) * 255, cv2.DIST_L2, 3)
            nz = dt[dt > 0]
            if nz.size > 0 and (float(np.percentile(nz, 80)) / max(8.0, float(py1 - py0))) >= 0.098:
                is_bold = True
        except Exception:
            pass
    return col_int, is_bold


def _sample_ocr_span_visual_style(sp: dict, img_rect: fitz.Rect, rgb_arr, gray_arr) -> dict:
    """Recover ink color and bold weight for an OCR span from host pixels."""
    out = dict(sp)
    out["render_mode"] = 0
    sr = fitz.Rect(sp["bbox"])
    orig_flags = int(sp.get("flags", 0) or 0)
    orig_font = str(sp.get("font") or "Helvetica")
    is_bold = bool(orig_flags & 16) or ("bold" in orig_font.lower())
    col_int = int(sp.get("color", 0) or 0)

    if rgb_arr is None or gray_arr is None or img_rect.width <= 1.0 or img_rect.height <= 1.0:
        if is_bold:
            out["flags"] = orig_flags | 16
        return out

    ih, iw = rgb_arr.shape[:2]
    sx, sy = iw / float(img_rect.width), ih / float(img_rect.height)
    px0 = max(0, min(iw - 1, int(round((sr.x0 - img_rect.x0) * sx))))
    py0 = max(0, min(ih - 1, int(round((sr.y0 - img_rect.y0) * sy))))
    px1 = max(px0 + 1, min(iw, int(round((sr.x1 - img_rect.x0) * sx))))
    py1 = max(py0 + 1, min(ih, int(round((sr.y1 - img_rect.y0) * sy))))
    out["_px_bbox"] = (px0, py0, px1, py1)
    patch = rgb_arr[py0:py1, px0:px1]
    if patch.size == 0:
        return out

    bg_rgb = _sample_patch_bg_rgb(rgb_arr, px0, py0, px1, py1, patch)
    col_int, is_bold = _estimate_ink_color_and_bold(patch, bg_rgb, py0, py1, col_int, is_bold)
    out["color"] = col_int
    out["flags"] = (orig_flags | 16) if is_bold else (orig_flags & ~16)
    if is_bold and "bold" not in orig_font.lower():
        out["font"] = "Helvetica-Bold"
    elif not is_bold and orig_font.lower() in ("helv", ""):
        out["font"] = "Helvetica"
    return out


def _ocr_cluster_1d_positions(proj_1d, min_len_px: float, cluster_gap: int = 8) -> list:
    idxs = np.where(proj_1d >= min_len_px)[0]
    if idxs.size == 0:
        return []
    pos = []
    grp = [int(idxs[0])]
    for v in idxs[1:]:
        if int(v) - grp[-1] <= cluster_gap:
            grp.append(int(v))
        else:
            pos.append(float(sum(grp)) / len(grp))
            grp = [int(v)]
    pos.append(float(sum(grp)) / len(grp))
    return pos


def _ocr_sample_region_fill_hex(rgb_arr, paper_rgb, x0: int, y0: int, x1: int, y1: int) -> str:
    """Samples clean interior fill hex distinct from page paper (returns '' when same as paper)."""
    if rgb_arr is None or x1 <= x0 + 6 or y1 <= y0 + 6:
        return ""
    ih, iw = rgb_arr.shape[:2]
    rx0, ry0 = max(0, x0 + 4), max(0, y0 + 4)
    rx1, ry1 = min(iw, x1 - 4), min(ih, y1 - 4)
    if rx1 <= rx0 + 4 or ry1 <= ry0 + 4:
        return ""
    # Sample interior perimeter strips so dark text inside the card does
    band = max(3, min(10, (rx1 - rx0) // 6, (ry1 - ry0) // 6))
    strips = [
        rgb_arr[ry0:ry0 + band, rx0:rx1].reshape(-1, 3),
        rgb_arr[ry1 - band:ry1, rx0:rx1].reshape(-1, 3),
        rgb_arr[ry0:ry1, rx0:rx0 + band].reshape(-1, 3),
        rgb_arr[ry0:ry1, rx1 - band:rx1].reshape(-1, 3),
    ]
    all_px = np.concatenate([s for s in strips if s.size > 0], axis=0)
    if all_px.size == 0:
        return ""
    med = np.median(all_px, axis=0)
    if paper_rgb is not None and float(np.linalg.norm(med - paper_rgb)) < 16.0:
        return ""
    return f"{int(round(float(med[0]))):02X}{int(round(float(med[1]))):02X}{int(round(float(med[2]))):02X}"


def _ocr_infer_columns_from_spans(spans: list, tx_pt: float, tw_pt: float) -> list:
    """Infers consistent vertical column split points for horizontal-ruled or borderless OCR tables."""
    if len(spans) < 4:
        return []
    # Build horizontal coverage histogram in 2pt bins across the table width
    n_bins = max(16, int(math.ceil(tw_pt / 2.0)))
    cov = [0] * n_bins
    for sp in spans:
        b0 = max(0, min(n_bins - 1, int((float(sp["bbox"][0]) - tx_pt) / 2.0)))
        b1 = max(b0 + 1, min(n_bins, int(math.ceil((float(sp["bbox"][2]) - tx_pt) / 2.0))))
        for bi in range(b0, b1):
            cov[bi] += 1
    # Locate wide zero-coverage gutters (>= 12pt = 6 bins) strictly
    nz = [i for i, c in enumerate(cov) if c > 0]
    if not nz:
        return []
    lo_b, hi_b = nz[0], nz[-1]
    splits = []
    run_start = -1
    for bi in range(lo_b, hi_b + 1):
        if cov[bi] == 0:
            if run_start < 0:
                run_start = bi
        else:
            if run_start >= 0 and (bi - run_start) >= 6:
                splits.append(tx_pt + (run_start + bi) * 1.0)
            run_start = -1
    if not splits:
        return []
    return [tx_pt] + splits + [tx_pt + tw_pt]


def _ocr_spans_inside_rect(enriched_spans: list, used_ids: set, r_pdf: fitz.Rect, pad: float = 3.0) -> list:
    return [
        sp for sp in enriched_spans
        if id(sp) not in used_ids
        and (r_pdf.x0 - pad) <= 0.5 * (sp["bbox"][0] + sp["bbox"][2]) <= (r_pdf.x1 + pad)
        and (r_pdf.y0 - pad) <= 0.5 * (sp["bbox"][1] + sp["bbox"][3]) <= (r_pdf.y1 + pad)
    ]


def _ocr_pad_axis_edges(positions: list, span_px: int) -> list:
    if not positions:
        return positions
    if positions[0] > 12:
        positions.insert(0, 0.0)
    if (span_px - positions[-1]) > 12:
        positions.append(float(span_px))
    return positions


def _ocr_build_ruled_table_struct(ctx: dict, tx: int, ty: int, r_pdf: fitz.Rect, inside: list, row_ys: list, col_xs: list, inferred_cols: list, is_full_grid: bool):
    n_r = len(row_ys) - 1
    sx_pt, sy_pt = ctx["sx_pt"], ctx["sy_pt"]
    img_rect = ctx["img_rect"]
    col_xs_pt = [img_rect.x0 + (tx + cx) * sx_pt for cx in col_xs] if is_full_grid else inferred_cols
    col_xs_px = [tx + cx for cx in col_xs] if is_full_grid else [(cx_pt - img_rect.x0) / max(1e-6, sx_pt) for cx_pt in inferred_cols]
    n_c = len(col_xs_pt) - 1
    if not (2 <= n_r <= 80 and 2 <= n_c <= 18):
        return None
    row_ys_pt = [img_rect.y0 + (ty + ry) * sy_pt for ry in row_ys]
    row_ys_px = [ty + ry for ry in row_ys]
    cells = [[[] for _ in range(n_c)] for _ in range(n_r)]
    fills = [["" for _ in range(n_c)] for _ in range(n_r)]
    for sp in inside:
        scx = 0.5 * (sp["bbox"][0] + sp["bbox"][2])
        scy = 0.5 * (sp["bbox"][1] + sp["bbox"][3])
        rh = min(range(n_r), key=lambda r: 0.0 if row_ys_pt[r] <= scy <= row_ys_pt[r + 1] else min(abs(scy - row_ys_pt[r]), abs(scy - row_ys_pt[r + 1])))
        ch = min(range(n_c), key=lambda c: 0.0 if col_xs_pt[c] <= scx <= col_xs_pt[c + 1] else min(abs(scx - col_xs_pt[c]), abs(scx - col_xs_pt[c + 1])))
        cells[rh][ch].append(sp)
    for rr in range(n_r):
        for cc in range(n_c):
            fills[rr][cc] = _ocr_sample_region_fill_hex(
                ctx["rgb_arr"], ctx["paper_rgb"],
                int(col_xs_px[cc]), int(row_ys_px[rr]),
                int(col_xs_px[cc + 1]), int(row_ys_px[rr + 1]),
            )
    return {
        "rect": r_pdf, "row_ys_pt": row_ys_pt, "col_xs_pt": col_xs_pt,
        "cells": cells, "fills": fills, "style": "grid" if is_full_grid else "h_ruled",
    }


def _ocr_classify_ruled_contour(ctx: dict, rect_px: tuple, h_lines, v_lines, consumed_px: list, enriched_spans: list, res: dict):
    tx, ty, tw_px, th_px = rect_px
    if any(abs(tx - a) <= 6 and abs(ty - b) <= 6 and abs((tx + tw_px) - c) <= 6 and abs((ty + th_px) - d) <= 6 for (a, b, c, d) in consumed_px):
        return
    r_pdf = ctx["px_to_pdf"](tx, ty, tx + tw_px, ty + th_px)
    inside = _ocr_spans_inside_rect(enriched_spans, res["used_span_ids"], r_pdf, pad=3.0)
    if not inside:
        return
    ih, iw = ctx["ih"], ctx["iw"]
    row_ys = _ocr_pad_axis_edges(_ocr_cluster_1d_positions(h_lines[ty:ty + th_px, tx:tx + tw_px].sum(axis=1) / 255.0, max(20.0, tw_px * 0.28), max(6, int(ih * 0.006))), th_px)
    col_xs = _ocr_pad_axis_edges(_ocr_cluster_1d_positions(v_lines[ty:ty + th_px, tx:tx + tw_px].sum(axis=0) / 255.0, max(16.0, th_px * 0.24), max(6, int(iw * 0.007))), tw_px)
    is_full_grid = (len(row_ys) >= 3 and len(col_xs) >= 3 and len(inside) >= 2)
    inferred_cols = _ocr_infer_columns_from_spans(inside, r_pdf.x0, r_pdf.width) if (not is_full_grid and len(row_ys) >= 3 and len(inside) >= 4) else []
    if is_full_grid or len(inferred_cols) >= 3:
        tbl = _ocr_build_ruled_table_struct(ctx, tx, ty, r_pdf, inside, row_ys, col_xs, inferred_cols, is_full_grid)
        if tbl is not None:
            res["used_span_ids"].update(id(sp) for sp in inside)
            res["tables"].append(tbl)
            consumed_px.append((tx, ty, tx + tw_px, ty + th_px))
        return
    if len(row_ys) >= 2 and len(col_xs) >= 2 and not any((r_pdf & t["rect"]).get_area() >= 0.35 * max(1.0, t["rect"].get_area()) for t in res["tables"]):
        fill_hex = _ocr_sample_region_fill_hex(ctx["rgb_arr"], ctx["paper_rgb"], tx, ty, tx + tw_px, ty + th_px)
        if tw_px > iw * 0.88 and th_px > ih * 0.72 and not fill_hex:
            return
        res["used_span_ids"].update(id(sp) for sp in inside)
        res["boxes"].append({"rect": r_pdf, "spans": inside, "fill_hex": fill_hex, "stroke_hex": fill_hex or "CBD5E1"})
        consumed_px.append((tx, ty, tx + tw_px, ty + th_px))


def _ocr_detect_ruled_structures(ctx: dict, enriched_spans: list, res: dict):
    gray_arr, iw, ih = ctx["gray_arr"], ctx["iw"], ctx["ih"]
    if gray_arr is None or cv2 is None or iw < 60 or ih < 40:
        return None
    try:
        bw = cv2.adaptiveThreshold(cv2.GaussianBlur(gray_arr, (3, 3), 0), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 9)
        h_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(26, iw // 18), 1)))
        v_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(22, ih // 20))))
        grid_u = cv2.dilate(cv2.bitwise_or(h_lines, v_lines), cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)), iterations=1)
        contours, _ = cv2.findContours(grid_u, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
        cands = []
        for cnt in contours:
            tx, ty, tw_px, th_px = cv2.boundingRect(cnt)
            if tw_px >= max(36, int(iw * 0.14)) and th_px >= max(18, int(ih * 0.035)) and not (tw_px > iw * 0.96 and th_px > ih * 0.96):
                cands.append((tx, ty, tw_px, th_px))
        cands.sort(key=lambda r: r[2] * r[3])
        consumed_px = []
        for rect_px in cands:
            _ocr_classify_ruled_contour(ctx, rect_px, h_lines, v_lines, consumed_px, enriched_spans, res)
        return grid_u
    except Exception as exc_og:
        LOGGER.debug("OCR raster table/box detection notice: %s", exc_og)
        return None


def _ocr_try_add_shaded_box(ctx: dict, cnt, existing: list, enriched_spans: list, res: dict):
    iw, ih = ctx["iw"], ctx["ih"]
    bx, by, bw_px, bh_px = cv2.boundingRect(cnt)
    if bw_px < max(54, int(iw * 0.16)) or bh_px < max(24, int(ih * 0.035)) or (bw_px > iw * 0.94 and bh_px > ih * 0.86):
        return
    if (float(cv2.contourArea(cnt)) / float(max(1, bw_px * bh_px))) < 0.72:
        return
    r_pdf = ctx["px_to_pdf"](bx, by, bx + bw_px, by + bh_px)
    if any((r_pdf & er).get_area() >= 0.30 * max(1.0, min(r_pdf.get_area(), er.get_area())) for er in existing):
        return
    inside = _ocr_spans_inside_rect(enriched_spans, res["used_span_ids"], r_pdf, pad=2.0)
    fill_hex = _ocr_sample_region_fill_hex(ctx["rgb_arr"], ctx["paper_rgb"], bx, by, bx + bw_px, by + bh_px) if inside else ""
    if inside and fill_hex:
        res["used_span_ids"].update(id(sp) for sp in inside)
        res["boxes"].append({"rect": r_pdf, "spans": inside, "fill_hex": fill_hex, "stroke_hex": fill_hex})
        existing.append(r_pdf)


def _ocr_detect_shaded_boxes(ctx: dict, enriched_spans: list, res: dict):
    rgb_arr, paper_rgb, iw, ih = ctx["rgb_arr"], ctx["paper_rgb"], ctx["iw"], ctx["ih"]
    if rgb_arr is None or cv2 is None or paper_rgb is None or iw < 60 or ih < 40:
        return
    try:
        diff_bg = np.linalg.norm(rgb_arr.astype(np.float32) - paper_rgb.astype(np.float32), axis=2)
        tinted = (diff_bg >= 22.0).astype(np.uint8) * 255
        tinted = cv2.morphologyEx(tinted, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (19, 13)))
        tinted = cv2.morphologyEx(tinted, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 11)))
        scnts, _ = cv2.findContours(tinted, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    except Exception as exc_sh:
        LOGGER.debug("OCR shaded card detection notice: %s", exc_sh)
        return
    existing = [t["rect"] for t in res["tables"]] + [b["rect"] for b in res["boxes"]]
    for cnt in scnts:
        _ocr_try_add_shaded_box(ctx, cnt, existing, enriched_spans, res)


def _ocr_flush_borderless_run(buf: list, res: dict):
    if len(buf) < 3:
        return
    flat_sp = [sp for ln in buf for sp in ln["spans"]]
    rx0 = min(ln["bbox"][0] for ln in buf)
    ry0 = min(ln["bbox"][1] for ln in buf)
    rx1 = max(ln["bbox"][2] for ln in buf)
    ry1 = max(ln["bbox"][3] for ln in buf)
    cols_pt = _ocr_infer_columns_from_spans(flat_sp, rx0 - 2.0, (rx1 - rx0) + 4.0)
    if len(cols_pt) < 3 or len(cols_pt) > 12:
        return
    n_r, n_c = len(buf), len(cols_pt) - 1
    cells = [[[] for _ in range(n_c)] for _ in range(n_r)]
    for ri, ln in enumerate(buf):
        for sp in ln["spans"]:
            scx = 0.5 * (sp["bbox"][0] + sp["bbox"][2])
            ch = min(range(n_c), key=lambda c: 0.0 if cols_pt[c] <= scx <= cols_pt[c + 1] else min(abs(scx - cols_pt[c]), abs(scx - cols_pt[c + 1])))
            cells[ri][ch].append(sp)
    multi_rows = sum(1 for row in cells if sum(1 for cell in row if cell) >= 2)
    if multi_rows < max(3, int(n_r * 0.65)):
        return
    res["used_span_ids"].update(id(sp) for sp in flat_sp)
    res["tables"].append({
        "rect": fitz.Rect(rx0, ry0, rx1, ry1),
        "row_ys_pt": [ln["bbox"][1] for ln in buf] + [buf[-1]["bbox"][3]],
        "col_xs_pt": cols_pt,
        "cells": cells,
        "fills": [["" for _ in range(n_c)] for _ in range(n_r)],
        "style": "borderless",
    })


def _ocr_detect_borderless_tables(enriched_spans: list, res: dict):
    rem_spans = [sp for sp in enriched_spans if id(sp) not in res["used_span_ids"]]
    if len(rem_spans) < 6:
        return
    rem_lines = _merge_same_baseline_lines([{"bbox": sp["bbox"], "spans": [sp]} for sp in rem_spans], tab_gap_pt=22.0)
    run_buf = []
    for ln in rem_lines:
        segs = ln.get("_tab_segments")
        if segs and len(segs) >= 2:
            if run_buf and (ln["bbox"][1] - run_buf[-1]["bbox"][3]) > max(22.0, run_buf[-1]["_size"] * 2.4):
                _ocr_flush_borderless_run(run_buf, res)
                run_buf = []
            run_buf.append(ln)
        else:
            _ocr_flush_borderless_run(run_buf, res)
            run_buf = []
    _ocr_flush_borderless_run(run_buf, res)


def _ocr_build_non_text_mask(ctx: dict, grid_mask, enriched_spans: list, tables: list):
    iw, ih = ctx["iw"], ctx["ih"]
    bw_g = cv2.adaptiveThreshold(cv2.GaussianBlur(ctx["gray_arr"], (3, 3), 0), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 11)
    if grid_mask is not None:
        bw_g[grid_mask > 0] = 0
    for sp in enriched_spans:
        pb = sp.get("_px_bbox")
        if pb:
            bw_g[max(0, pb[1] - 5):min(ih, pb[3] + 5), max(0, pb[0] - 6):min(iw, pb[2] + 6)] = 0
    img_rect, sx_pt, sy_pt = ctx["img_rect"], ctx["sx_pt"], ctx["sy_pt"]
    for t in tables:
        tr = t["rect"]
        bw_g[max(0, int((tr.y0 - img_rect.y0) / max(1e-6, sy_pt)) - 3):min(ih, int((tr.y1 - img_rect.y0) / max(1e-6, sy_pt)) + 3),
             max(0, int((tr.x0 - img_rect.x0) / max(1e-6, sx_pt)) - 3):min(iw, int((tr.x1 - img_rect.x0) / max(1e-6, sx_pt)) + 3)] = 0
    bw_g = cv2.morphologyEx(bw_g, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11)))
    return cv2.morphologyEx(bw_g, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))


def _ocr_detect_graphic_cutouts(ctx: dict, pil_img: Image.Image, grid_mask, enriched_spans: list, res: dict):
    iw, ih = ctx["iw"], ctx["ih"]
    if ctx["rgb_arr"] is None or ctx["gray_arr"] is None or cv2 is None or iw < 80 or ih < 60:
        return
    try:
        bw_g = _ocr_build_non_text_mask(ctx, grid_mask, enriched_spans, res["tables"])
        g_cnts, _ = cv2.findContours(bw_g, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    except Exception as exc_gx:
        LOGGER.debug("OCR non-text graphic cutout notice: %s", exc_gx)
        return
    for cnt in g_cnts:
        gx, gy, gw, gh = cv2.boundingRect(cnt)
        if gw < 24 or gh < 18 or (gw * gh) < 620 or (gw * gh) > (iw * ih * 0.65):
            continue
        if (float(np.count_nonzero(bw_g[gy:gy + gh, gx:gx + gw])) / float(max(1, gw * gh))) < 0.16:
            continue
        g_pdf = ctx["px_to_pdf"](gx, gy, gx + gw, gy + gh)
        if any(g_pdf.intersects(fitz.Rect(sp["bbox"])) for sp in enriched_spans):
            continue
        buf_g = io.BytesIO()
        pil_img.crop((max(0, gx - 2), max(0, gy - 2), min(iw, gx + gw + 2), min(ih, gy + gh + 2))).save(buf_g, format="PNG")
        res["graphics"].append({"rect": g_pdf, "png": buf_g.getvalue()})


def _detect_ocr_raster_structures(pil_img: Image.Image, img_rect: fitz.Rect, enriched_spans: list) -> dict:
    """Detect tables, bordered/shaded boxes, and graphic cutouts inside an OCR image."""
    res = {"tables": [], "boxes": [], "graphics": [], "used_span_ids": set()}
    if not enriched_spans:
        return res
    rgb_arr = np.array(pil_img.convert("RGB"), dtype=np.uint8) if np is not None else None
    gray_arr = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY) if (rgb_arr is not None and cv2 is not None) else None
    ih, iw = (rgb_arr.shape[:2] if rgb_arr is not None else (pil_img.height, pil_img.width))
    sx_pt = float(img_rect.width) / float(max(1, iw))
    sy_pt = float(img_rect.height) / float(max(1, ih))
    paper_rgb = None
    if rgb_arr is not None:
        flat = rgb_arr.reshape(-1, 3)
        luma = flat.mean(axis=1)
        bright = flat[luma >= np.percentile(luma, 65)]
        paper_rgb = np.median(bright, axis=0) if bright.size else np.array([250.0, 250.0, 250.0])
    ctx = {
        "rgb_arr": rgb_arr, "gray_arr": gray_arr, "paper_rgb": paper_rgb,
        "ih": ih, "iw": iw, "sx_pt": sx_pt, "sy_pt": sy_pt, "img_rect": img_rect,
        "px_to_pdf": lambda a, b, c, d: fitz.Rect(img_rect.x0 + a * sx_pt, img_rect.y0 + b * sy_pt, img_rect.x0 + c * sx_pt, img_rect.y0 + d * sy_pt),
    }
    grid_mask = _ocr_detect_ruled_structures(ctx, enriched_spans, res)
    _ocr_detect_shaded_boxes(ctx, enriched_spans, res)
    _ocr_detect_borderless_tables(enriched_spans, res)
    _ocr_detect_graphic_cutouts(ctx, pil_img, grid_mask, enriched_spans, res)
    return res


def _ocr_table_cell_align(ln: dict, c_x0: float, c_x1: float) -> str:
    l_txt = (ln.get("_text") or "").strip()
    lx0, lx1 = float(ln["bbox"][0]), float(ln["bbox"][2])
    lg, rg = max(0.0, lx0 - c_x0), max(0.0, c_x1 - lx1)
    if re.match(r'^[\$\u20b9\u20ac\u00a3\-+]?\d[\d,\.]*%?$', l_txt) and lg > rg + 8.0:
        return "right"
    if abs(0.5 * (lx0 + lx1) - 0.5 * (c_x0 + c_x1)) <= 8.0 and lg > 10.0 and rg > 10.0:
        return "center"
    return "left"


def _build_ocr_table_cell_xml(c_spans: list, f_hex: str, c_tw: int, c_x0: float, c_x1: float, annot_overlays: list) -> str:
    shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{f_hex}"/>' if f_hex else ''
    c_lines = _merge_same_baseline_lines([{"bbox": sp["bbox"], "spans": [sp]} for sp in c_spans], tab_gap_pt=40.0) if c_spans else []
    p_xmls = []
    for ln in c_lines:
        runs = _extract_rich_runs_from_lines([ln], annot_overlays, preserve_breaks=False)
        if runs:
            jc = _ocr_table_cell_align(ln, c_x0, c_x1)
            p_xmls.append(f'<w:p><w:pPr><w:spacing w:before="20" w:after="40"/><w:jc w:val="{jc}"/></w:pPr>{"".join(runs)}</w:p>')
    if not p_xmls:
        p_xmls.append('<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p>')
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{c_tw}" w:type="dxa"/>{shd}'
        f'<w:tcMar><w:top w:w="70" w:type="dxa"/><w:left w:w="100" w:type="dxa"/><w:bottom w:w="70" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tcMar>'
        f'<w:vAlign w:val="center"/></w:tcPr>{"".join(p_xmls)}</w:tc>'
    )


def _build_ocr_table_row_xml(r: int, row_cells: list, row_fills: list, col_tws: list, col_xs: list, style: str, annot_overlays: list) -> str:
    tr_pr = '<w:trPr><w:tblHeader/></w:trPr>' if r == 0 else ''
    tc_xmls = []
    for c, c_spans in enumerate(row_cells):
        f_hex = row_fills[c] if c < len(row_fills) else ""
        if r == 0 and not f_hex and style != "borderless":
            f_hex = "F1F5F9"
        tc_xmls.append(_build_ocr_table_cell_xml(c_spans, f_hex, col_tws[c], float(col_xs[c]), float(col_xs[c + 1]), annot_overlays))
    return f'<w:tr>{tr_pr}{"".join(tc_xmls)}</w:tr>'


def _build_ocr_table_docx_xml(tbl_struct: dict, avail_w_pt: float, annot_overlays: list) -> str:
    """Render a detected OCR table into native OOXML <w:tbl>."""
    col_xs, cells, fills = tbl_struct["col_xs_pt"], tbl_struct["cells"], tbl_struct["fills"]
    style = tbl_struct.get("style", "grid")
    n_r, n_c = len(cells), len(col_xs) - 1
    if n_r < 1 or n_c < 1:
        return ""
    raw_ws = [max(24.0, float(col_xs[c + 1] - col_xs[c])) for c in range(n_c)]
    tot_raw = max(1.0, sum(raw_ws))
    tot_tw = max(1200, int(round(min(avail_w_pt, max(avail_w_pt * 0.55, float(tbl_struct["rect"].width))) * 20.0)))
    col_tws = [max(420, int(round(tot_tw * (w / tot_raw)))) for w in raw_ws]
    bdr_color = "94A3B8" if style == "grid" else "CBD5E1"
    v_bdr = f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{bdr_color}"/><w:right w:val="single" w:sz="4" w:space="0" w:color="{bdr_color}"/>' if style == "grid" else '<w:left w:val="none"/><w:right w:val="none"/>'
    iv_bdr = f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{bdr_color}"/>' if style == "grid" else '<w:insideV w:val="none"/>'
    tbl_bdr = (
        f'<w:tblBorders>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{bdr_color}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{bdr_color}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{bdr_color}"/>'
        f'{v_bdr}{iv_bdr}</w:tblBorders>'
    )
    grid_xml = ''.join(f'<w:gridCol w:w="{tw}"/>' for tw in col_tws)
    tr_xmls = [_build_ocr_table_row_xml(r, cells[r], fills[r] if r < len(fills) else [], col_tws, col_xs, style, annot_overlays) for r in range(n_r)]
    return f'<w:tbl><w:tblPr><w:tblW w:w="{tot_tw}" w:type="dxa"/>{tbl_bdr}</w:tblPr><w:tblGrid>{grid_xml}</w:tblGrid>{"".join(tr_xmls)}</w:tbl>'


def _build_ocr_box_cell_xml(bx: dict, cw_tw: int, body_median_sz: float, page_rect: fitz.Rect, annot_overlays: list) -> str:
    br = bx["rect"]
    fhex = bx.get("fill_hex") or ""
    shex = bx.get("stroke_hex") or (fhex or "CBD5E1")
    shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{fhex}"/>' if fhex else ''
    bdr = (
        f'<w:tcBorders>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{shex}"/>'
        f'<w:left w:val="single" w:sz="6" w:space="0" w:color="{shex}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{shex}"/>'
        f'<w:right w:val="single" w:sz="6" w:space="0" w:color="{shex}"/></w:tcBorders>'
    )
    b_lines = _merge_same_baseline_lines([{"bbox": sp["bbox"], "spans": [sp]} for sp in bx["spans"]], tab_gap_pt=24.0)
    b_pgs = _reconstruct_paragraphs_from_lines(b_lines, br.x0 + 4.0, br.x1 - 4.0, body_median_sz, [], page_rect)
    p_xmls = [
        f'<w:p><w:pPr><w:spacing w:before="0" w:after="80" w:line="252" w:lineRule="auto"/></w:pPr>{"".join(runs)}</w:p>'
        for runs in (_extract_rich_runs_from_lines(pg, annot_overlays, preserve_breaks=False) for pg in b_pgs) if runs
    ] or ['<w:p/>']
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{cw_tw}" w:type="dxa"/>{shd}{bdr}'
        f'<w:tcMar><w:top w:w="120" w:type="dxa"/><w:left w:w="150" w:type="dxa"/><w:bottom w:w="120" w:type="dxa"/><w:right w:w="150" w:type="dxa"/></w:tcMar>'
        f'<w:vAlign w:val="top"/></w:tcPr>{"".join(p_xmls)}</w:tc>'
    )


def _build_ocr_box_row_docx_xml(box_row: list, avail_w_pt: float, body_median_sz: float, page_rect: fitz.Rect, annot_overlays: list) -> str:
    """Render horizontally aligned OCR boxes as a styled OOXML row."""
    n_b = len(box_row)
    if n_b == 0:
        return ""
    total_tw = max(1200, int(round(avail_w_pt * 20.0)))
    gut_tw = 180 if n_b > 1 else 0
    sum_w = max(1.0, sum(float(b["rect"].width) for b in box_row))
    avail_tw = max(1000, total_tw - (n_b - 1) * gut_tw)
    grid_cols, tc_xmls = [], []
    for bi, bx in enumerate(box_row):
        cw_tw = max(900, int(round(avail_tw * (float(bx["rect"].width) / sum_w))))
        if bi > 0:
            grid_cols.append(f'<w:gridCol w:w="{gut_tw}"/>')
            tc_xmls.append(
                f'<w:tc><w:tcPr><w:tcW w:w="{gut_tw}" w:type="dxa"/>'
                f'<w:tcBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/></w:tcBorders></w:tcPr>'
                f'<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p></w:tc>'
            )
        grid_cols.append(f'<w:gridCol w:w="{cw_tw}"/>')
        tc_xmls.append(_build_ocr_box_cell_xml(bx, cw_tw, body_median_sz, page_rect, annot_overlays))
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="{total_tw}" w:type="dxa"/>'
        f'<w:tblBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
        f'</w:tblPr><w:tblGrid>{"".join(grid_cols)}</w:tblGrid><w:tr>{"".join(tc_xmls)}</w:tr></w:tbl>'
    )


def _ocr_group_horizontal_rows(items: list, min_ov: float, max_x_gap: float) -> list:
    ordered = sorted(items, key=lambda it: (round(it["rect"].y0, 1), round(it["rect"].x0, 1)))
    used, rows = set(), []
    for i, a in enumerate(ordered):
        if i in used:
            continue
        row = [a]
        used.add(i)
        for j in range(i + 1, len(ordered)):
            if j in used:
                continue
            b = ordered[j]
            ov_y = min(a["rect"].y1, b["rect"].y1) - max(a["rect"].y0, b["rect"].y0)
            if ov_y >= min_ov * max(1.0, min(a["rect"].height, b["rect"].height)) and (b["rect"].x0 >= a["rect"].x1 - max_x_gap or a["rect"].x0 >= b["rect"].x1 - max_x_gap):
                row.append(b)
                used.add(j)
        row.sort(key=lambda it: it["rect"].x0)
        rows.append(row)
    return rows


def _ocr_emit_table_rows(tables: list, avail_w_pt: float, annot_overlays: list, tables_exported_box: list, out_elems: list):
    for pair in _ocr_group_horizontal_rows(tables, 0.40, 4.0):
        if len(pair) == 1:
            t_xml = _build_ocr_table_docx_xml(pair[0], avail_w_pt, annot_overlays)
            if t_xml:
                tables_exported_box[0] += 1
                out_elems.append((pair[0]["rect"], "table", t_xml))
            continue
        gut_tw, tot_tw = 180, int(round(avail_w_pt * 20.0))
        sub_w = max(120.0, (avail_w_pt - (len(pair) - 1) * 10.0) / float(len(pair)))
        c_tw = max(1000, (tot_tw - (len(pair) - 1) * gut_tw) // len(pair))
        gcols, tcs, union_r = [], [], fitz.Rect(pair[0]["rect"])
        for pi_t, tp in enumerate(pair):
            union_r |= tp["rect"]
            sub_xml = _build_ocr_table_docx_xml(tp, sub_w, annot_overlays)
            if sub_xml:
                tables_exported_box[0] += 1
            if pi_t > 0:
                gcols.append(f'<w:gridCol w:w="{gut_tw}"/>')
                tcs.append(f'<w:tc><w:tcPr><w:tcW w:w="{gut_tw}" w:type="dxa"/></w:tcPr><w:p/></w:tc>')
            gcols.append(f'<w:gridCol w:w="{c_tw}"/>')
            tcs.append(f'<w:tc><w:tcPr><w:tcW w:w="{c_tw}" w:type="dxa"/><w:vAlign w:val="top"/></w:tcPr>{sub_xml or ""}<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p></w:tc>')
        outer_xml = (
            f'<w:tbl><w:tblPr><w:tblW w:w="{tot_tw}" w:type="dxa"/>'
            f'<w:tblBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
            f'</w:tblPr><w:tblGrid>{"".join(gcols)}</w:tblGrid><w:tr>{"".join(tcs)}</w:tr></w:tbl>'
        )
        out_elems.append((union_r, "table", outer_xml))


def _ocr_emit_box_rows(boxes: list, avail_w_pt: float, body_median_sz: float, page_rect: fitz.Rect, annot_overlays: list, out_elems: list):
    for brow in _ocr_group_horizontal_rows(boxes, 0.45, 6.0):
        b_union = fitz.Rect(brow[0]["rect"])
        for bx in brow[1:]:
            b_union |= bx["rect"]
        b_xml = _build_ocr_box_row_docx_xml(brow, avail_w_pt, body_median_sz, page_rect, annot_overlays)
        if b_xml:
            out_elems.append((b_union, "table", b_xml))


def _ocr_emit_free_paragraphs(rem_spans: list, img_rect: fitz.Rect, left_m: float, col_right_edge: float, avail_w_pt: float, body_median_sz: float, page_rect: fitz.Rect, annot_overlays: list, out_elems: list):
    if not rem_spans:
        return
    rem_lines = _merge_same_baseline_lines([{"bbox": sp["bbox"], "spans": [sp]} for sp in rem_spans], tab_gap_pt=24.0)
    reg_left, reg_right = max(left_m, float(img_rect.x0)), min(col_right_edge, float(img_rect.x1))
    if reg_right - reg_left < 120.0:
        reg_left, reg_right = left_m, col_right_edge
    ocr_med_sz = sorted(ln["_size"] for ln in rem_lines)[len(rem_lines) // 2] if rem_lines else body_median_sz
    col_mid = left_m + 0.5 * avail_w_pt
    for pg in _reconstruct_paragraphs_from_lines(rem_lines, reg_left, reg_right, ocr_med_sz, [], page_rect):
        runs_xml = _extract_rich_runs_from_lines(pg, annot_overlays, preserve_breaks=False)
        if not runs_xml:
            continue
        pr = fitz.Rect(min(l["bbox"][0] for l in pg), min(l["bbox"][1] for l in pg), max(l["bbox"][2] for l in pg), max(l["bbox"][3] for l in pg))
        lg, rg = max(0.0, pr.x0 - left_m), max(0.0, col_right_edge - pr.x1)
        if abs(0.5 * (pr.x0 + pr.x1) - col_mid) <= 12.0 and lg > 28.0 and rg > 28.0 and len(pg) <= 2:
            jc = "center"
        elif lg > 72.0 and rg <= 18.0 and len(pg) <= 2:
            jc = "right"
        else:
            jc = "left"
        ind_xml = f'<w:ind w:left="{int(round(lg * 20.0))}"/>' if (jc == "left" and 8.0 < lg < avail_w_pt * 0.65) else ""
        out_elems.append((pr, "text", {"jc": jc, "ind": ind_xml, "tabs": "", "shd": "", "p_bdr": "", "line_tw": 252, "runs": "".join(runs_xml)}))


def _ocr_emit_graphics(graphics: list, page_rect: fitz.Rect, left_m: float, col_right_edge: float, avail_w_pt: float, register_media_fn, next_rid_box: list, doc_rels: list, doc_pr_id_box: list, out_elems: list):
    for g in graphics:
        gr = g["rect"] & page_rect
        if gr.width < 10.0 or gr.height < 8.0:
            continue
        fname = register_media_fn(g["png"], "png")
        rid = f"rId{next_rid_box[0]}"
        next_rid_box[0] += 1
        doc_rels.append((rid, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image', f'media/{fname}'))
        dw_pt, dh_pt = float(gr.width), float(gr.height)
        if dw_pt > avail_w_pt * 0.6:
            sc = (avail_w_pt * 0.6) / dw_pt
            dw_pt, dh_pt = dw_pt * sc, dh_pt * sc
        doc_pr_id_box[0] += 1
        drawing_xml = _build_word_drawing_xml(rid, doc_pr_id_box[0], max(12700, int(round(dw_pt * 12700.0))), max(12700, int(round(dh_pt * 12700.0))), fname, behind_text=False)
        mid_x = 0.5 * (gr.x0 + gr.x1)
        g_jc = "center" if abs(mid_x - (left_m + 0.5 * avail_w_pt)) <= 24.0 else ("right" if (col_right_edge - gr.x1) <= 24.0 and (gr.x0 - left_m) > 48.0 else "left")
        out_elems.append((gr, "image", {"jc": g_jc, "drawing": drawing_xml}))


def _reconstruct_ocr_image_to_docx_elements(
    img_rect: fitz.Rect, img_bytes: bytes, ocr_spans: list, avail_w_pt: float, avail_h_pt: float,
    left_m: float, col_right_edge: float, body_median_sz: float, page_rect: fitz.Rect, annot_overlays: list,
    register_media_fn, next_rid_box: list, doc_rels: list, doc_pr_id_box: list, tables_exported_box: list,
) -> list:
    """Convert an OCR'd image into editable Word tables, boxes, paragraphs, and graphic cutouts."""
    out_elems = []
    pil_img, rgb_arr, gray_arr = None, None, None
    try:
        pil_img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        if np is not None:
            rgb_arr = np.array(pil_img, dtype=np.uint8)
            if cv2 is not None:
                gray_arr = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY)
    except Exception:
        pil_img = None
    enriched = [_sample_ocr_span_visual_style(sp, img_rect, rgb_arr, gray_arr) for sp in ocr_spans]
    struct = _detect_ocr_raster_structures(pil_img, img_rect, enriched) if pil_img is not None else {"tables": [], "boxes": [], "graphics": [], "used_span_ids": set()}
    _ocr_emit_table_rows(struct["tables"], avail_w_pt, annot_overlays, tables_exported_box, out_elems)
    _ocr_emit_box_rows(struct["boxes"], avail_w_pt, body_median_sz, page_rect, annot_overlays, out_elems)
    rem_spans = [sp for sp in enriched if id(sp) not in struct["used_span_ids"]]
    _ocr_emit_free_paragraphs(rem_spans, img_rect, left_m, col_right_edge, avail_w_pt, body_median_sz, page_rect, annot_overlays, out_elems)
    _ocr_emit_graphics(struct["graphics"], page_rect, left_m, col_right_edge, avail_w_pt, register_media_fn, next_rid_box, doc_rels, doc_pr_id_box, out_elems)

    return out_elems


def export_to_docx(pdf_bytes: bytes, filename='document.pdf', password=None, page_range='all', current_page=0):
    """
    Pure-CPU High-Fidelity Generic PDF -> Word (.docx) Reconstruction Engine (ZERO ML/DL, ZERO extra pip deps).
    Supports exporting the whole document or custom page ranges (e.g. '3, 4, 5-7').
    """
    src_doc = _open_pdf_bytes(pdf_bytes, password)
    sub_doc = None
    try:
        indices = _parse_page_range(page_range, len(src_doc), current_page_index=int(current_page or 0))
        if not indices:
            return {'success': False, 'error': 'No valid pages matched the requested page selection.'}
        if len(indices) < len(src_doc):
            sub_doc = fitz.open()
            for pi in indices:
                sub_doc.insert_pdf(src_doc, from_page=pi, to_page=pi)
            doc = sub_doc
        else:
            doc = src_doc
        stem = os.path.splitext(os.path.basename(filename or 'document.pdf'))[0]
        stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', stem).strip() or 'document'

        total_pages = len(doc)
        doc_analysis = _detect_doc_running_hf_and_margins(doc)
        body_median_sz = float(doc_analysis["body_median_sz"])
        per_page_hf = doc_analysis["per_page_hf"]

        body_xml = []
        media_files = {}   # "word/media/img_1.png" -> bytes
        extra_parts = {}   # "word/header1.xml" -> xml_str, "word/_rels/header1.xml.rels" -> xml_str
        ct_overrides = [
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>',
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>',
        ]
        doc_rels = [
            ('rId1', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles', 'styles.xml'),
        ]
        next_rid = 2
        doc_pr_id_box = [0]
        comments_list = []
        images_embedded = 0
        tables_exported = 0
        hdr_counter = 0
        ftr_counter = 0
        hf_part_cache = {}  # cache_key -> (hdr_rid, ftr_rid)
        media_digest_cache = {}  # sha1_bytes -> img_fname (deduplicates repeated logos across pages!)
        xref_media_cache = {}    # (xref, rot_deg) -> (bytes, ext)

        def _register_media_png(img_bytes: bytes, ext: str = "png") -> str:
            nonlocal images_embedded
            h_key = hashlib.sha256(img_bytes).hexdigest()
            if h_key in media_digest_cache:
                return media_digest_cache[h_key]
            images_embedded += 1
            safe_ext = "jpg" if str(ext or "").lower() in ("jpg", "jpeg") else "png"
            fname = f"img_{images_embedded}.{safe_ext}"
            media_files[f"word/media/{fname}"] = img_bytes
            media_digest_cache[h_key] = fname
            return fname

        def _make_section_xml(p_idx_cur: int, pw: float, ph: float, left_m: float, right_m: float, top_m: float, bot_m: float, hdr_logo_item: dict, page_hf_info: dict, use_dyn_pgnum: bool, restart_pgnum: bool) -> str:
            nonlocal next_rid, hdr_counter, ftr_counter
            avail_w_pt = max(180.0, pw - left_m - right_m)
            logo_key = hdr_logo_item["img_fname"] if hdr_logo_item else ""
            hf_key = (
                page_hf_info["hdr_sig"],
                page_hf_info["ftr_sig"],
                logo_key,
                int(round(avail_w_pt / 4.0)),
                bool(use_dyn_pgnum),
            )
            if hf_key in hf_part_cache:
                hdr_rid, ftr_rid = hf_part_cache[hf_key]
            else:
                hdr_rid = ""
                ftr_rid = ""
                if page_hf_info["hdr_lines"] or hdr_logo_item:
                    hdr_counter += 1
                    h_name = f"header{hdr_counter}.xml"
                    h_xml, h_rels = _build_hf_part_xml(
                        "hdr", page_hf_info["hdr_lines"], hdr_logo_item,
                        bool(page_hf_info["hdr_rule_y"]), "bottom",
                        avail_w_pt, left_m, pw, right_m, False, doc_pr_id_box
                    )
                    extra_parts[f"word/{h_name}"] = h_xml
                    if h_rels:
                        extra_parts[f"word/_rels/{h_name}.rels"] = (
                            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                            + ''.join(f'<Relationship Id="{r}" Type="{t}" Target="{tg}"/>' for r, t, tg in h_rels)
                            + '</Relationships>'
                        )
                    ct_overrides.append(
                        f'<Override PartName="/word/{h_name}" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
                    )
                    hdr_rid = f"rId{next_rid}"
                    next_rid += 1
                    doc_rels.append((hdr_rid, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/header', h_name))

                if page_hf_info["ftr_lines"]:
                    ftr_counter += 1
                    f_name = f"footer{ftr_counter}.xml"
                    f_xml, f_rels = _build_hf_part_xml(
                        "ftr", page_hf_info["ftr_lines"], None,
                        bool(page_hf_info["ftr_rule_y"]), "top",
                        avail_w_pt, left_m, pw, right_m, use_dyn_pgnum, doc_pr_id_box
                    )
                    extra_parts[f"word/{f_name}"] = f_xml
                    if f_rels:
                        extra_parts[f"word/_rels/{f_name}.rels"] = (
                            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                            + ''.join(f'<Relationship Id="{r}" Type="{t}" Target="{tg}"/>' for r, t, tg in f_rels)
                            + '</Relationships>'
                        )
                    ct_overrides.append(
                        f'<Override PartName="/word/{f_name}" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
                    )
                    ftr_rid = f"rId{next_rid}"
                    next_rid += 1
                    doc_rels.append((ftr_rid, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer', f_name))

                hf_part_cache[hf_key] = (hdr_rid, ftr_rid)

            pg_w_tw = int(round(pw * 20.0))
            pg_h_tw = int(round(ph * 20.0))
            orient_attr = ' w:orient="landscape"' if pw > ph + 10.0 else ''
            # Keep comfortable top/bottom margins when native headers/footers are
            eff_top = max(top_m, 54.0 if hdr_rid else 36.0)
            eff_bot = max(bot_m, 54.0 if ftr_rid else 36.0)
            parts = ['<w:sectPr>']
            if hdr_rid:
                parts.append(f'<w:headerReference w:type="default" r:id="{hdr_rid}"/>')
            if ftr_rid:
                parts.append(f'<w:footerReference w:type="default" r:id="{ftr_rid}"/>')
            parts.append(f'<w:pgSz w:w="{pg_w_tw}" w:h="{pg_h_tw}"{orient_attr}/>')
            parts.append(
                f'<w:pgMar w:top="{int(round(eff_top * 20))}" w:right="{int(round(right_m * 20))}" '
                f'w:bottom="{int(round(eff_bot * 20))}" w:left="{int(round(left_m * 20))}" '
                f'w:header="360" w:footer="360" w:gutter="0"/>'
            )
            if restart_pgnum:
                parts.append('<w:pgNumType w:start="1"/>')
            parts.append('</w:sectPr>')
            return ''.join(parts)

        # Pre-check which pages share a repeating section
        def _page_section_key(pi: int):
            hf = per_page_hf[pi]
            return (hf["geom_key"], hf["hdr_sig"], hf["ftr_sig"])

        sect_run_counts = {}
        for pi in range(total_pages):
            sk = _page_section_key(pi)
            sect_run_counts[sk] = sect_run_counts.get(sk, 0) + 1

        last_sect_xml = (
            '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
            '<w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080" w:header="360" w:footer="360" w:gutter="0"/></w:sectPr>'
        )
        prev_section_key_seen = None

        for p_idx in range(total_pages):
            page = doc[p_idx]
            pw = max(144.0, float(page.rect.width))
            ph = max(144.0, float(page.rect.height))
            p_area = pw * ph
            hf_info = per_page_hf[p_idx]
            hdr_y_cut = float(hf_info["hdr_y_cut"])
            ftr_y_cut = float(hf_info["ftr_y_cut"])

            # Reuse drawings & visual lines already extracted once in
            drawings = hf_info.pop("drawings", None)
            if drawings is None:
                try:
                    drawings = page.get_drawings() or []
                except Exception:
                    drawings = []

            # 1. Annotations (Highlights, Underlines, StrikeOuts, and Comment Notes)
            annot_overlays = []
            page_comments = []
            try:
                for annot in (page.annots() or []):
                    a_type = int(annot.type[0]) if annot.type else -1
                    a_rect = fitz.Rect(annot.rect)
                    a_colors = annot.colors or {}
                    a_rgb = a_colors.get("stroke") or a_colors.get("fill") or (1.0, 1.0, 0.0)
                    if a_type == 8:
                        annot_overlays.append({"kind": "highlight", "rect": a_rect, "colorName": _map_rgb_to_word_highlight(a_rgb)})
                    elif a_type == 9:
                        annot_overlays.append({"kind": "underline", "rect": a_rect})
                    elif a_type == 11:
                        annot_overlays.append({"kind": "strike", "rect": a_rect})
                    c_txt = _clean_office_text((annot.info or {}).get("content") or "").strip()
                    if c_txt:
                        c_author = _clean_office_text((annot.info or {}).get("title") or "Reviewer").strip() or "Reviewer"
                        page_comments.append({
                            "id": len(comments_list),
                            "author": c_author,
                            "date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "text": c_txt,
                            "rect": a_rect,
                            "attached": False,
                        })
                        comments_list.append(page_comments[-1])
            except Exception:
                pass

            # 2. Reuse pre-merged visual lines on this page, separating genuine
            hidden_ocr_rects = _get_page_hidden_ocr_rects(page)
            all_vis_lines = hf_info.pop("all_vis_lines", None)
            if all_vis_lines is None:
                text_dict = page.get_text("dict", flags=_DOCX_TEXT_FLAGS) or {}
                raw_text_blocks = [b for b in text_dict.get("blocks", []) if b.get("type") == 0 and b.get("lines")]
                all_raw_lines = [ln for b in raw_text_blocks for ln in b.get("lines", [])]
                all_vis_lines = _merge_same_baseline_lines(all_raw_lines, tab_gap_pt=24.0)
            if hidden_ocr_rects:
                # Filter out lines made purely of hidden OCR spans so they are routed
                filtered_vis = []
                for ln in all_vis_lines:
                    vis_only = [
                        sp for sp in (ln.get("spans") or [])
                        if sp.get("render_mode", 0) != 3 and not _rect_matches_any_ocr_trace(fitz.Rect(sp["bbox"]), hidden_ocr_rects, 0.42)
                    ]
                    if vis_only:
                        ln_copy = dict(ln)
                        ln_copy["spans"] = vis_only
                        filtered_vis.append(ln_copy)
                all_vis_lines = filtered_vis
            body_vis_lines = [
                ln for ln in all_vis_lines
                if (ln["bbox"][1] >= hdr_y_cut - 1.0 or not hf_info["hdr_lines"])
                and (ln["bbox"][3] <= ftr_y_cut + 1.0 or not hf_info["ftr_lines"])
            ]
            # Extra filter: exclude exact header/footer lines already placed in
            hdr_line_boxes = [fitz.Rect(h["bbox"]) for h in hf_info["hdr_lines"]]
            ftr_line_boxes = [fitz.Rect(f["bbox"]) for f in hf_info["ftr_lines"]]
            body_vis_lines = [
                ln for ln in body_vis_lines
                if not any((fitz.Rect(ln["bbox"]) & hb).get_area() >= 0.65 * max(1.0, fitz.Rect(ln["bbox"]).get_area()) for hb in hdr_line_boxes)
                and not any((fitz.Rect(ln["bbox"]) & fb).get_area() >= 0.65 * max(1.0, fitz.Rect(ln["bbox"]).get_area()) for fb in ftr_line_boxes)
            ]
            text_rects = [fitz.Rect(ln["bbox"]) for ln in body_vis_lines]
            page_ocr_spans = _extract_page_ocr_hidden_spans(page, hidden_ocr_rects, text_rects) if hidden_ocr_rects else []

            # 3. Extract STRICTLY VERIFIED multi-column tables
            table_objs = []
            table_rects = []
            body_draw_count = 0
            h_rule_ys = set()
            v_rule_xs = set()
            cell_col_xs = set()
            for d in drawings:
                dr = d.get("rect")
                if not dr or dr.is_empty:
                    continue
                if dr.y1 <= hdr_y_cut + 2.0 or dr.y0 >= ftr_y_cut - 2.0:
                    continue
                if dr.get_area() >= 0.65 * p_area:
                    continue
                if dr.width >= 16.0 or dr.height >= 10.0:
                    body_draw_count += 1
                    if body_draw_count >= 450:
                        break
                if dr.height <= 3.5 and dr.width >= 36.0:
                    h_rule_ys.add(int(round(dr.y0 / 4.0)))
                elif dr.width <= 3.5 and dr.height >= 16.0:
                    v_rule_xs.add(int(round(dr.x0 / 4.0)))
                elif dr.width >= 20.0 and dr.height >= 10.0 and dr.width <= pw * 0.78:
                    cell_col_xs.add(int(round(dr.x0 / 12.0)))
                    if d.get("color") is not None:
                        h_rule_ys.add(int(round(dr.y0 / 4.0)))
                        h_rule_ys.add(int(round(dr.y1 / 4.0)))
                        v_rule_xs.add(int(round(dr.x0 / 4.0)))
                        v_rule_xs.add(int(round(dr.x1 / 4.0)))

            tab_body_lines = [ln for ln in body_vis_lines if ln.get("_tab_segments")]
            def _is_toc_trailing_page_num(raw_txt: str) -> bool:
                s_val = (raw_txt or "").rstrip()
                if not s_val:
                    return False
                idx = len(s_val)
                while idx > 0 and s_val[idx - 1].isdigit() and (len(s_val) - idx) < 4:
                    idx -= 1
                if idx == len(s_val) or (idx > 0 and s_val[idx - 1].isdigit()):
                    return False
                return s_val[:idx].endswith((" ", "\t", "..."))
            toc_like_lines = sum(
                1 for ln in tab_body_lines
                if _is_toc_trailing_page_num(ln.get("_text") or "")
            )
            is_toc_page = len(tab_body_lines) >= 4 and (toc_like_lines / float(max(1, len(tab_body_lines)))) >= 0.60
            has_grid_geometry = (len(v_rule_xs) >= 3 and len(h_rule_ys) >= 2) or (len(cell_col_xs) >= 2 and body_draw_count >= 4)
            has_ruled_multi_col = (len(h_rule_ys) >= 2 and len(tab_body_lines) >= 2 and not is_toc_page)
            has_borderless_multi_col = (len(tab_body_lines) >= 4 and len(body_vis_lines) >= 4 and not is_toc_page)
            should_probe_tables = (len(drawings) < 350) and (body_draw_count < 300) and (has_grid_geometry or has_ruled_multi_col or has_borderless_multi_col)
            if should_probe_tables:
                try:
                    t_clip = fitz.Rect(0.0, max(0.0, hdr_y_cut), pw, min(ph, ftr_y_cut))
                    if has_grid_geometry or has_ruled_multi_col:
                        finder = _safe_find_tables(page, clip=t_clip)
                    else:
                        finder = _safe_find_tables(page, clip=t_clip, vertical_strategy="text", horizontal_strategy="text")
                    for tbl in (finder.tables if finder else []):
                        if _is_verified_pdf_table(page, tbl, drawings):
                            tr = fitz.Rect(tbl.bbox)
                            if tr.y1 <= hdr_y_cut + 2.0 or tr.y0 >= ftr_y_cut - 2.0:
                                continue
                            table_objs.append(tbl)
                            table_rects.append(tr)
                except Exception as exc_t:
                    LOGGER.debug("export_to_docx find_tables page %d notice: %s", p_idx, exc_t)

            # 4. Extract CLEAN ISOLATED raster images via fast get_images +
            body_image_items = []  # {'rect': Rect, 'png': bytes, 'ext': 'png'|'jpg', 'behind': bool}
            ocr_reconstruct_items = []  # {'rect': Rect, 'img_bytes': bytes, 'ocr_spans': list}
            hdr_logo_item = None
            seen_img_boxes = []
            seen_xref_rects = {}  # xref -> list of rects
            try:
                raw_img_entries = []
                seen_page_xrefs = set()
                for img_tup in (page.get_images(full=True) or []):
                    im_xref = int(img_tup[0] or 0)
                    im_w_px = int(img_tup[2] or 0)
                    im_h_px = int(img_tup[3] or 0)
                    if im_xref <= 0 or im_xref in seen_page_xrefs:
                        continue
                    seen_page_xrefs.add(im_xref)
                    if im_w_px <= 2 and im_h_px <= 2:
                        continue
                    try:
                        placements = page.get_image_rects(im_xref, transform=True) or []
                    except Exception:
                        placements = []
                    for pl in placements:
                        if isinstance(pl, (tuple, list)) and len(pl) >= 2:
                            r_box, mat = fitz.Rect(pl[0]), pl[1]
                            tfm = (float(mat.a), float(mat.b), float(mat.c), float(mat.d)) if hasattr(mat, "a") else None
                        else:
                            r_box, tfm = fitz.Rect(pl), None
                        raw_img_entries.append({
                            "xref": im_xref,
                            "width": im_w_px,
                            "height": im_h_px,
                            "rect": r_box,
                            "transform": tfm,
                        })

                raw_img_entries.sort(key=lambda inf: inf["width"] * inf["height"], reverse=True)
                ocr_by_img_idx, unassigned_ocr_spans = _map_ocr_spans_to_image_entries(page_ocr_spans, raw_img_entries, page.rect)
                for entry_idx, info in enumerate(raw_img_entries):
                    ir = info["rect"] & page.rect
                    if ir.width < 12.0 or ir.height < 10.0:
                        continue
                    if any((ir & sr).get_area() >= 0.45 * max(1.0, min(ir.get_area(), sr.get_area())) for sr in seen_img_boxes):
                        continue
                    ix = info["xref"]
                    if ix in seen_xref_rects:
                        if any(abs(ir.y0 - prev_r.y0) <= 45.0 and abs(ir.x0 - prev_r.x0) <= 24.0 for prev_r in seen_xref_rects[ix]):
                            continue

                    extracted = _extract_clean_raster_png(doc, info, xref_cache=xref_media_cache)
                    if extracted:
                        img_bytes, img_ext = extracted
                    else:
                        fb_png = _render_vector_clip_no_text(doc, p_idx, ir, dpi=150)
                        if not fb_png:
                            continue
                        img_bytes, img_ext = fb_png, "png"

                    seen_img_boxes.append(ir)
                    seen_xref_rects.setdefault(ix, []).append(ir)

                    matched_ocr = ocr_by_img_idx.get(entry_idx) or []
                    if _ocr_span_qualifies_image(matched_ocr):
                        ocr_reconstruct_items.append({
                            "rect": ir,
                            "img_bytes": img_bytes,
                            "ocr_spans": matched_ocr,
                        })
                        continue

                    if ir.get_area() >= 0.78 * p_area:
                        if len(body_vis_lines) <= 10:
                            body_image_items.append({"rect": fitz.Rect(0, 0, pw, ph), "png": img_bytes, "ext": img_ext, "behind": True})
                        continue

                    if (hdr_y_cut > 0.0 and ir.y1 <= hdr_y_cut + 4.0 and ir.height <= 64.0 and ir.width <= pw * 0.45) and hdr_logo_item is None:
                        logo_fname = _register_media_png(img_bytes, img_ext)
                        hdr_logo_item = {"img_fname": logo_fname, "w_pt": float(ir.width), "h_pt": float(ir.height), "rect": ir}
                        continue

                    if ftr_y_cut < ph and ir.y0 >= ftr_y_cut - 2.0 and ir.height <= 42.0:
                        continue

                    body_image_items.append({"rect": ir, "png": img_bytes, "ext": img_ext, "behind": False})
                # Preserve any orphan OCR spans not inside a direct image rect as
                if unassigned_ocr_spans:
                    for uo in unassigned_ocr_spans:
                        uo["render_mode"] = 0
                    body_vis_lines.extend(_merge_same_baseline_lines([{"bbox": uo["bbox"], "spans": [uo]} for uo in unassigned_ocr_spans], tab_gap_pt=24.0))
            except Exception as exc_im:
                LOGGER.debug("export_to_docx image_info page %d notice: %s", p_idx, exc_im)

            vec_rects = _extract_vector_graphic_rects(page, drawings, table_rects, text_rects, seen_img_boxes)
            vec_rects_body = [
                vr for vr in vec_rects
                if not (hdr_y_cut > 0 and vr.y1 <= hdr_y_cut + 2.0)
                and not (ftr_y_cut < ph and vr.y0 >= ftr_y_cut - 2.0)
            ]
            if vec_rects_body:
                for vr, v_png in _render_vector_clips_no_text(doc, p_idx, vec_rects_body, dpi=150):
                    body_image_items.append({"rect": vr, "png": v_png, "ext": "png", "behind": False})

            # 5. Stable document-aware margins
            left_m = max(36.0, min(78.0, float(doc_analysis["doc_left_m"])))
            if body_vis_lines:
                p_min_x = min(ln["bbox"][0] for ln in body_vis_lines)
                if 28.0 <= p_min_x < left_m:
                    left_m = max(36.0, p_min_x)
            right_m = max(36.0, min(78.0, pw - float(doc_analysis["doc_right_edge"])))
            if right_m < 36.0 or right_m > pw * 0.25:
                right_m = left_m
            top_m = max(42.0, min(80.0, hdr_y_cut + 8.0 if hdr_y_cut > 0 else 54.0))
            bot_m = max(42.0, min(80.0, (ph - ftr_y_cut) + 8.0 if ftr_y_cut < ph else 54.0))
            avail_w_pt = max(180.0, pw - left_m - right_m)
            avail_h_pt = max(180.0, ph - top_m - bot_m)
            col_right_edge = pw - right_m

            # Emit behind-text cover art OR dark/colored full-page vector background (Issue 15)
            cover_bg_xmls = []
            has_behind_art = any(it.get("behind") for it in body_image_items)
            if not has_behind_art:
                try:
                    import layout_container_engine as _lce_bg
                    pg_bg_rgb = _lce_bg.detect_page_background_rgb(page)
                    lum_bg = 0.299 * pg_bg_rgb[0] + 0.587 * pg_bg_rgb[1] + 0.114 * pg_bg_rgb[2]
                    if lum_bg < 0.93:
                        bg_im = Image.new("RGB", (16, 22), (int(pg_bg_rgb[0] * 255), int(pg_bg_rgb[1] * 255), int(pg_bg_rgb[2] * 255)))
                        bg_buf = io.BytesIO()
                        bg_im.save(bg_buf, format="PNG")
                        body_image_items.insert(0, {"rect": fitz.Rect(0, 0, pw, ph), "png": bg_buf.getvalue(), "ext": "png", "behind": True})
                except Exception:
                    pass
            for item in body_image_items:
                if not item["behind"]:
                    continue
                fname = _register_media_png(item["png"], item.get("ext", "png"))
                rid = f"rId{next_rid}"
                next_rid += 1
                doc_rels.append((rid, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image', f'media/{fname}'))
                doc_pr_id_box[0] += 1
                cx_emu = int(round(pw * 12700.0))
                cy_emu = int(round(ph * 12700.0))
                cover_bg_xmls.append(
                    f'<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr>'
                    f'<w:r>{_build_word_drawing_xml(rid, doc_pr_id_box[0], cx_emu, cy_emu, fname, behind_text=True)}</w:r></w:p>'
                )

            # Assemble page body elements as (rect, kind, builder_payload) for
            elements = []

            # A) Verified Tables
            tbl_entries = []
            for tbl in table_objs:
                tr = fitz.Rect(tbl.bbox)
                tbl_entries.append((tr, tbl))
            used_tbl_idx = set()
            for ti, (tr_a, tbl_a) in enumerate(tbl_entries):
                if ti in used_tbl_idx:
                    continue
                row_pair = [(tr_a, tbl_a)]
                used_tbl_idx.add(ti)
                for tj in range(ti + 1, len(tbl_entries)):
                    if tj in used_tbl_idx:
                        continue
                    tr_b, tbl_b = tbl_entries[tj]
                    ov_y = min(tr_a.y1, tr_b.y1) - max(tr_a.y0, tr_b.y0)
                    min_h = max(1.0, min(tr_a.height, tr_b.height))
                    if ov_y / min_h >= 0.40 and (tr_b.x0 >= tr_a.x1 - 4.0 or tr_a.x0 >= tr_b.x1 - 4.0):
                        row_pair.append((tr_b, tbl_b))
                        used_tbl_idx.add(tj)
                row_pair.sort(key=lambda pair: pair[0].x0)
                if len(row_pair) == 1:
                    tbl_xml = _build_word_table_xml(page, row_pair[0][1], drawings, avail_w_pt, left_m, annot_overlays)
                    if tbl_xml:
                        tables_exported += 1
                        elements.append((row_pair[0][0], "table", tbl_xml))
                else:
                    # Render side-by-side tables inside a clean borderless outer Word
                    gutter_tw = 200
                    total_tw = int(round(avail_w_pt * 20.0))
                    n_cols = len(row_pair)
                    sub_avail_pt = max(120.0, (avail_w_pt - (n_cols - 1) * 10.0) / float(n_cols))
                    cell_tw = max(1200, (total_tw - (n_cols - 1) * gutter_tw) // n_cols)
                    grid_cols = []
                    tc_xmls = []
                    union_r = fitz.Rect(row_pair[0][0])
                    for ci_t, (tr_c, tbl_c) in enumerate(row_pair):
                        union_r |= tr_c
                        sub_xml = _build_word_table_xml(page, tbl_c, drawings, sub_avail_pt, tr_c.x0, annot_overlays)
                        if sub_xml:
                            tables_exported += 1
                        if ci_t > 0:
                            grid_cols.append(f'<w:gridCol w:w="{gutter_tw}"/>')
                            tc_xmls.append(f'<w:tc><w:tcPr><w:tcW w:w="{gutter_tw}" w:type="dxa"/></w:tcPr><w:p/></w:tc>')
                        grid_cols.append(f'<w:gridCol w:w="{cell_tw}"/>')
                        tc_xmls.append(
                            f'<w:tc><w:tcPr><w:tcW w:w="{cell_tw}" w:type="dxa"/><w:vAlign w:val="top"/></w:tcPr>'
                            f'{sub_xml or ""}<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p></w:tc>'
                        )
                    outer_xml = (
                        f'<w:tbl><w:tblPr><w:tblW w:w="{total_tw}" w:type="dxa"/>'
                        f'<w:tblBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
                        f'</w:tblPr><w:tblGrid>{"".join(grid_cols)}</w:tblGrid><w:tr>{"".join(tc_xmls)}</w:tr></w:tbl>'
                    )
                    elements.append((union_r, "table", outer_xml))

            # A2) Multi-Card / Box Grids & Callout Boxes
            card_rects_consumed = []
            try:
                import layout_container_engine as _lce_docx
                cinfo_dx = _lce_docx.detect_card_containers(page, drawings=drawings, exclude_table_bboxes=table_rects)
                card_rows_dx = cinfo_dx.get("rows") or []
                for crow in card_rows_dx:
                    valid_row = [c for c in crow if c.get("bbox") and float(c["bbox"].width) >= 60.0 and float(c["bbox"].height) >= 28.0]
                    if not valid_row:
                        continue
                    valid_row.sort(key=lambda c: float(c["bbox"].x0))
                    row_union = fitz.Rect(valid_row[0]["bbox"])
                    for cc in valid_row:
                        row_union |= fitz.Rect(cc["bbox"])
                        card_rects_consumed.append(fitz.Rect(cc["bbox"]))

                    total_tw = int(round(avail_w_pt * 20.0))
                    n_c = len(valid_row)
                    gut_tw = 180 if n_c > 1 else 0
                    sum_w = max(1.0, sum(float(c["bbox"].width) for c in valid_row))
                    avail_tw = max(1200, total_tw - (n_c - 1) * gut_tw)
                    grid_cols_c = []
                    tc_xmls_c = []
                    for ci_c, cc in enumerate(valid_row):
                        cb = fitz.Rect(cc["bbox"])
                        cw_tw = max(1000, int(round(avail_tw * (float(cb.width) / sum_w))))
                        if ci_c > 0:
                            grid_cols_c.append(f'<w:gridCol w:w="{gut_tw}"/>')
                            tc_xmls_c.append(
                                f'<w:tc><w:tcPr><w:tcW w:w="{gut_tw}" w:type="dxa"/>'
                                f'<w:tcBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/></w:tcBorders></w:tcPr>'
                                f'<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p></w:tc>'
                            )
                        grid_cols_c.append(f'<w:gridCol w:w="{cw_tw}"/>')
                        fhex = _rgb_tuple_to_hex6(cc["fill_color"]) if cc.get("fill_color") else ""
                        if not fhex or fhex == "FFFFFF":
                            sampled_hex = _sample_card_interior_fill_hex(page, cb)
                            if sampled_hex and sampled_hex != "FFFFFF":
                                fhex = sampled_hex
                        shex = _rgb_tuple_to_hex6(cc["stroke_color"]) if cc.get("stroke_color") else (fhex or "CBD5E1")
                        shd_c = f'<w:shd w:val="clear" w:color="auto" w:fill="{fhex}"/>' if fhex else ''
                        acc_l = cc.get("accent_left")
                        left_bdr = (
                            f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{_rgb_tuple_to_hex6(acc_l["color"])}"/>'
                            if (acc_l and acc_l.get("color")) else f'<w:left w:val="single" w:sz="6" w:space="0" w:color="{shex}"/>'
                        )
                        # Check for colored top accent bar on top of card (e.g
                        top_bdr = f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{shex}"/>'
                        for d_top in drawings:
                            dr_t = d_top.get("rect")
                            df_t = d_top.get("fill")
                            if dr_t and df_t and 1.2 <= dr_t.height <= 8.0 and dr_t.width >= cb.width * 0.7:
                                if abs(dr_t.y0 - cb.y0) <= 4.0 and abs(dr_t.x0 - cb.x0) <= 6.0:
                                    t_hex = _rgb_tuple_to_hex6(df_t)
                                    if t_hex:
                                        top_bdr = f'<w:top w:val="single" w:sz="24" w:space="0" w:color="{t_hex}"/>'
                                        break
                        bdr_c = (
                            f'<w:tcBorders>{top_bdr}{left_bdr}'
                            f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{shex}"/>'
                            f'<w:right w:val="single" w:sz="6" w:space="0" w:color="{shex}"/></w:tcBorders>'
                        )
                        # Detect internal horizontal divider rules strictly inside this card
                        card_h_rules = []
                        for d_hr in drawings:
                            dr_h = d_hr.get("rect")
                            if not dr_h:
                                continue
                            if (
                                0.0 <= float(dr_h.height) <= 2.8
                                and float(dr_h.width) >= float(cb.width) * 0.42
                                and float(dr_h.x0) >= float(cb.x0) + 2.0
                                and float(dr_h.x1) <= float(cb.x1) - 2.0
                                and float(dr_h.y0) >= float(cb.y0) + 8.0
                                and float(dr_h.y1) <= float(cb.y1) - 8.0
                            ):
                                hr_col = d_hr.get("fill") or d_hr.get("color")
                                hr_hex = _rgb_tuple_to_hex6(hr_col) if hr_col else "D1D9E0"
                                card_h_rules.append((0.5 * (float(dr_h.y0) + float(dr_h.y1)), hr_hex or "D1D9E0"))
                        card_h_rules.sort(key=lambda x: x[0])

                        # Extract lines strictly clipped inside this card rect
                        card_lns = _extract_card_scoped_lines(page, cb, _DOCX_TEXT_FLAGS)
                        if not card_lns:
                            card_lns = [
                                ln for ln in body_vis_lines
                                if fitz.Rect(ln["bbox"]).intersects(cb)
                                and (fitz.Rect(ln["bbox"]) & cb).get_area() >= 0.60 * max(1.0, fitz.Rect(ln["bbox"]).get_area())
                            ]
                        card_pgs = _reconstruct_paragraphs_from_lines(card_lns, cb.x0 + 4.0, cb.x1 - 4.0, body_median_sz, [], page.rect)
                        cell_p_xmls = []
                        used_rule_idxs = set()
                        for cpg_idx, cpg in enumerate(card_pgs):
                            c_runs = _extract_rich_runs_from_lines(cpg, annot_overlays, preserve_breaks=False)
                            if not c_runs:
                                continue
                            pg_y1 = max(float(ln["bbox"][3]) for ln in cpg)
                            next_y0 = (
                                min(float(ln["bbox"][1]) for ln in card_pgs[cpg_idx + 1])
                                if (cpg_idx + 1) < len(card_pgs) else float(cb.y1)
                            )
                            p_bdr_xml = ""
                            for r_idx, (ry, rhex) in enumerate(card_h_rules):
                                if r_idx in used_rule_idxs:
                                    continue
                                if (pg_y1 - 2.0) <= ry <= (next_y0 + 2.0):
                                    p_bdr_xml = (
                                        f'<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="6" w:color="{rhex}"/></w:pBdr>'
                                    )
                                    used_rule_idxs.add(r_idx)
                                    break
                            cell_p_xmls.append(
                                f'<w:p><w:pPr>{p_bdr_xml}<w:spacing w:before="0" w:after="80" w:line="252" w:lineRule="auto"/></w:pPr>{"".join(c_runs)}</w:p>'
                            )
                        if not cell_p_xmls:
                            cell_p_xmls.append('<w:p/>')
                        tc_xmls_c.append(
                            f'<w:tc><w:tcPr><w:tcW w:w="{cw_tw}" w:type="dxa"/>{shd_c}{bdr_c}'
                            f'<w:tcMar><w:top w:w="130" w:type="dxa"/><w:left w:w="160" w:type="dxa"/><w:bottom w:w="130" w:type="dxa"/><w:right w:w="160" w:type="dxa"/></w:tcMar>'
                            f'<w:vAlign w:val="top"/></w:tcPr>{"".join(cell_p_xmls)}</w:tc>'
                        )
                    card_tbl_xml = (
                        f'<w:tbl><w:tblPr><w:tblW w:w="{total_tw}" w:type="dxa"/>'
                        f'<w:tblBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
                        f'</w:tblPr><w:tblGrid>{"".join(grid_cols_c)}</w:tblGrid><w:tr>{"".join(tc_xmls_c)}</w:tr></w:tbl>'
                    )
                    elements.append((row_union, "table", card_tbl_xml))
            except Exception as exc_cdx:
                LOGGER.debug("export_to_docx card grid builder notice on page %d: %s", p_idx, exc_cdx)

            # B) Body Images & Isolated Vector Charts
            for item in body_image_items:
                if item["behind"]:
                    continue
                clip_r = item["rect"] & page.rect
                if clip_r.width < 8.0 or clip_r.height < 8.0:
                    continue
                fname = _register_media_png(item["png"], item.get("ext", "png"))
                rid = f"rId{next_rid}"
                next_rid += 1
                doc_rels.append((rid, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image', f'media/{fname}'))
                dw_pt = float(clip_r.width)
                dh_pt = float(clip_r.height)
                if dw_pt > avail_w_pt:
                    sc = avail_w_pt / dw_pt
                    dw_pt *= sc
                    dh_pt *= sc
                if dh_pt > avail_h_pt * 0.88:
                    sc = (avail_h_pt * 0.88) / dh_pt
                    dw_pt *= sc
                    dh_pt *= sc
                cx_emu = max(12700, int(round(dw_pt * 12700.0)))
                cy_emu = max(12700, int(round(dh_pt * 12700.0)))
                lg = max(0.0, clip_r.x0 - left_m)
                rg = max(0.0, col_right_edge - clip_r.x1)
                mid_x = 0.5 * (clip_r.x0 + clip_r.x1)
                col_mid = left_m + 0.5 * avail_w_pt
                if abs(mid_x - col_mid) <= 18.0 and lg > 16.0 and rg > 16.0:
                    img_jc = "center"
                elif lg > 48.0 and rg <= 18.0:
                    img_jc = "right"
                else:
                    img_jc = "left"
                doc_pr_id_box[0] += 1
                drawing_xml = _build_word_drawing_xml(rid, doc_pr_id_box[0], cx_emu, cy_emu, fname, behind_text=False)
                elements.append((clip_r, "image", {"jc": img_jc, "drawing": drawing_xml}))

            # B2) Reconstruct OCR'd Raster Images into Editable Word Tables
            if ocr_reconstruct_items:
                _rid_box = [next_rid]
                _tbl_box = [tables_exported]
                for ocr_it in ocr_reconstruct_items:
                    try:
                        rec_elems = _reconstruct_ocr_image_to_docx_elements(
                            ocr_it["rect"],
                            ocr_it["img_bytes"],
                            ocr_it["ocr_spans"],
                            avail_w_pt,
                            avail_h_pt,
                            left_m,
                            col_right_edge,
                            body_median_sz,
                            page.rect,
                            annot_overlays,
                            _register_media_png,
                            _rid_box,
                            doc_rels,
                            doc_pr_id_box,
                            _tbl_box,
                        )
                        elements.extend(rec_elems)
                    except Exception as exc_ocr_dx:
                        LOGGER.debug("export_to_docx OCR image reconstruction notice on page %d: %s", p_idx, exc_ocr_dx)
                next_rid = _rid_box[0]
                tables_exported = _tbl_box[0]

            # C) Body Text Lines outside Verified Tables & Already-Rendered Card
            excluded_regions = list(table_rects) + list(card_rects_consumed)
            non_tbl_lines = [
                ln for ln in body_vis_lines
                if not _line_consumed_by_regions(ln["bbox"], excluded_regions)
            ]

            # Detect established left-indent / bullet column stops on this page
            x0_buckets = {}
            for ln in non_tbl_lines:
                bk = int(round(ln["bbox"][0] / 4.0)) * 4
                x0_buckets[bk] = x0_buckets.get(bk, 0) + 1
            established_left_stops = [float(bk) for bk, cnt in x0_buckets.items() if cnt >= 2]

            # Detect genuine 2-column text layout BEFORE merging paragraphs
            mid_x_pg = pw * 0.5
            l_col_lns = [ln for ln in non_tbl_lines if ln["bbox"][2] <= mid_x_pg - 4.0]
            r_col_lns = [ln for ln in non_tbl_lines if ln["bbox"][0] >= mid_x_pg + 4.0]
            is_two_col = (
                len(l_col_lns) >= 4 and len(r_col_lns) >= 4
                and min(ln["bbox"][1] for ln in r_col_lns) < max(ln["bbox"][3] for ln in l_col_lns) - 48.0
            )
            if is_two_col:
                col_top = min(min(l["bbox"][1] for l in l_col_lns), min(l["bbox"][1] for l in r_col_lns))
                col_bot = max(max(l["bbox"][3] for l in l_col_lns), max(l["bbox"][3] for l in r_col_lns))
                top_lns = [l for l in non_tbl_lines if l["bbox"][3] <= col_top + 4.0]
                bot_lns = [l for l in non_tbl_lines if l["bbox"][1] >= col_bot - 4.0]
                mid_lns = [l for l in non_tbl_lines if l not in top_lns and l not in bot_lns]
                ml = [l for l in mid_lns if 0.5 * (l["bbox"][0] + l["bbox"][2]) <= mid_x_pg]
                mr = [l for l in mid_lns if 0.5 * (l["bbox"][0] + l["bbox"][2]) > mid_x_pg]
                # Render genuine 2-column narrative blocks side-by-side in a
                ml_pgs = _reconstruct_paragraphs_from_lines(ml, left_m, mid_x_pg - 6.0, body_median_sz, drawings, page.rect)
                mr_pgs = _reconstruct_paragraphs_from_lines(mr, mid_x_pg + 6.0, col_right_edge, body_median_sz, drawings, page.rect)
                if ml_pgs and mr_pgs:
                    tot_2c_tw = int(round(avail_w_pt * 20.0))
                    gut_2c = 280
                    col_2c_tw = max(1400, (tot_2c_tw - gut_2c) // 2)
                    def _pgs_to_cell_xml(pg_list):
                        ps = []
                        for pl in pg_list:
                            r_xml = _extract_rich_runs_from_lines(pl, annot_overlays, preserve_breaks=False)
                            if r_xml:
                                ps.append(f'<w:p><w:pPr><w:spacing w:before="0" w:after="100" w:line="252" w:lineRule="auto"/></w:pPr>{"".join(r_xml)}</w:p>')
                        return "".join(ps) or "<w:p/>"
                    two_col_tbl = (
                        f'<w:tbl><w:tblPr><w:tblW w:w="{tot_2c_tw}" w:type="dxa"/>'
                        f'<w:tblBorders><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
                        f'</w:tblPr><w:tblGrid><w:gridCol w:w="{col_2c_tw}"/><w:gridCol w:w="{gut_2c}"/><w:gridCol w:w="{col_2c_tw}"/></w:tblGrid>'
                        f'<w:tr>'
                        f'<w:tc><w:tcPr><w:tcW w:w="{col_2c_tw}" w:type="dxa"/><w:vAlign w:val="top"/></w:tcPr>{_pgs_to_cell_xml(ml_pgs)}</w:tc>'
                        f'<w:tc><w:tcPr><w:tcW w:w="{gut_2c}" w:type="dxa"/></w:tcPr><w:p/></w:tc>'
                        f'<w:tc><w:tcPr><w:tcW w:w="{col_2c_tw}" w:type="dxa"/><w:vAlign w:val="top"/></w:tcPr>{_pgs_to_cell_xml(mr_pgs)}</w:tc>'
                        f'</w:tr></w:tbl>'
                    )
                    elements.append((fitz.Rect(left_m, col_top, col_right_edge, col_bot), "table", two_col_tbl))
                    para_groups = (
                        _reconstruct_paragraphs_from_lines(top_lns, left_m, col_right_edge, body_median_sz, drawings, page.rect)
                        + _reconstruct_paragraphs_from_lines(bot_lns, left_m, col_right_edge, body_median_sz, drawings, page.rect)
                    )
                else:
                    para_groups = (
                        _reconstruct_paragraphs_from_lines(top_lns, left_m, col_right_edge, body_median_sz, drawings, page.rect)
                        + ml_pgs + mr_pgs
                        + _reconstruct_paragraphs_from_lines(bot_lns, left_m, col_right_edge, body_median_sz, drawings, page.rect)
                    )
            else:
                para_groups = _reconstruct_paragraphs_from_lines(non_tbl_lines, left_m, col_right_edge, body_median_sz, drawings, page.rect)

            col_mid = left_m + 0.5 * avail_w_pt
            for pg_lines in para_groups:
                is_code_blk = all(ln["_is_mono"] for ln in pg_lines)
                runs_xml = _extract_rich_runs_from_lines(pg_lines, annot_overlays, preserve_breaks=is_code_blk)
                if not runs_xml:
                    continue
                pr_x0 = min(ln["bbox"][0] for ln in pg_lines)
                pr_y0 = min(ln["bbox"][1] for ln in pg_lines)
                pr_x1 = max(ln["bbox"][2] for ln in pg_lines)
                pr_y1 = max(ln["bbox"][3] for ln in pg_lines)
                p_rect = fitz.Rect(pr_x0, pr_y0, pr_x1, pr_y1)
                first_x0 = pg_lines[0]["bbox"][0]

                # Strict generic alignment classifier
                lg = max(0.0, pr_x0 - left_m)
                rg = max(0.0, col_right_edge - pr_x1)
                p_mid = 0.5 * (pr_x0 + pr_x1)
                is_on_left_stop = any(abs(first_x0 - sx) <= 4.5 for sx in established_left_stops)
                has_tab_segs = any(ln.get("_tab_segments") for ln in pg_lines)

                if has_tab_segs or is_code_blk:
                    p_jc = "left"
                elif len(pg_lines) >= 2 and lg <= 14.0 and rg <= 14.0 and all((col_right_edge - ln["bbox"][2]) <= 14.0 for ln in pg_lines[:-1]):
                    p_jc = "both"
                elif (
                    not is_on_left_stop
                    and abs(p_mid - col_mid) <= 9.0
                    and lg > 24.0
                    and rg > 24.0
                    and (
                        len(pg_lines) == 1
                        or (
                            all(abs(0.5 * (ln["bbox"][0] + ln["bbox"][2]) - col_mid) <= 11.0 for ln in pg_lines)
                            and (max(ln["bbox"][0] for ln in pg_lines) - min(ln["bbox"][0] for ln in pg_lines) > 4.0)
                        )
                    )
                ):
                    p_jc = "center"
                elif not is_on_left_stop and len(pg_lines) <= 2 and lg > 72.0 and rg <= 16.0:
                    p_jc = "right"
                else:
                    p_jc = "left"

                ind_xml = ""
                if p_jc == "left" and lg > 8.0 and lg < avail_w_pt * 0.65:
                    ind_xml = f'<w:ind w:left="{int(round(lg * 20.0))}"/>'

                # Explicit tab stops for same-baseline split lines (e.g. '1.1   Copyright', TOC entries)
                tabs_xml = ""
                if has_tab_segs:
                    tab_stops = []
                    for ln in pg_lines:
                        segs = ln.get("_tab_segments") or []
                        for seg in segs[1:]:
                            seg_rg = col_right_edge - seg["x1"]
                            if seg_rg <= 14.0:
                                tab_stops.append(("right", int(round(avail_w_pt * 20.0))))
                            else:
                                pos_tw = max(360, int(round(max(0.0, seg["x0"] - left_m) * 20.0)))
                                tab_stops.append(("left", pos_tw))
                    if tab_stops:
                        uniq_ts = sorted(set(tab_stops), key=lambda t: t[1])
                        tabs_xml = '<w:tabs>' + ''.join(f'<w:tab w:val="{tv}" w:pos="{tp}"/>' for tv, tp in uniq_ts) + '</w:tabs>'

                # Preserve shaded callout / code block background + left accent
                shd_xml = ""
                p_bdr_xml = ""
                fill_hex = _sample_rect_fill_hex(drawings, p_rect, page.rect)
                if fill_hex and fill_hex not in ("FFFFFF", "FEFEFE"):
                    shd_xml = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill_hex}"/>'
                    # Check for thin colored left accent bar right beside the callout box
                    for d in drawings:
                        df = d.get("fill")
                        dr = d.get("rect")
                        if df and dr and 1.0 <= dr.width <= 8.0 and dr.height >= p_rect.height * 0.7:
                            if abs(dr.x1 - p_rect.x0) <= 24.0 and dr.y0 <= p_rect.y0 + 12.0 and dr.y1 >= p_rect.y1 - 12.0:
                                bar_hex = _rgb_tuple_to_hex6(df)
                                if bar_hex and bar_hex != fill_hex:
                                    p_bdr_xml = f'<w:pBdr><w:left w:val="single" w:sz="24" w:space="8" w:color="{bar_hex}"/></w:pBdr>'
                                    break

                # Attach any PDF comments overlapping this paragraph
                attached_cids = []
                for cm in page_comments:
                    if not cm["attached"] and p_rect.intersects(cm["rect"]):
                        cm["attached"] = True
                        attached_cids.append(cm["id"])
                c_starts = ''.join(f'<w:commentRangeStart w:id="{cid}"/>' for cid in attached_cids)
                c_ends = ''.join(
                    f'<w:commentRangeEnd w:id="{cid}"/><w:r><w:commentReference w:id="{cid}"/></w:r>'
                    for cid in attached_cids
                )

                # Estimate natural line spacing from actual multi-line PDF leading
                line_twips = 252
                if len(pg_lines) >= 2:
                    avg_step = (pg_lines[-1]["bbox"][1] - pg_lines[0]["bbox"][1]) / float(len(pg_lines) - 1)
                    avg_sz = max(7.0, sum(l["_size"] for l in pg_lines) / float(len(pg_lines)))
                    ratio = max(1.0, min(1.8, avg_step / max(6.0, avg_sz * 1.15)))
                    line_twips = int(round(ratio * 240.0))

                elements.append((p_rect, "text", {
                    "jc": p_jc, "ind": ind_xml, "tabs": tabs_xml, "shd": shd_xml,
                    "p_bdr": p_bdr_xml, "line_tw": line_twips,
                    "runs": f'{c_starts}{"".join(runs_xml)}{c_ends}',
                }))

            # Unattached page comments
            unattached = [cm for cm in page_comments if not cm["attached"]]
            if unattached:
                c_starts = ''.join(f'<w:commentRangeStart w:id="{cm["id"]}"/>' for cm in unattached)
                c_ends = ''.join(
                    f'<w:commentRangeEnd w:id="{cm["id"]}"/><w:r><w:commentReference w:id="{cm["id"]}"/></w:r>'
                    for cm in unattached
                )
                for cm in unattached:
                    cm["attached"] = True
                elements.append((
                    fitz.Rect(left_m, ph - bot_m, left_m + 100, ph - bot_m + 12),
                    "comment_anchor",
                    f'<w:p>{c_starts}<w:r><w:rPr><w:sz w:val="16"/><w:color w:val="64748B"/></w:rPr>'
                    f'<w:t>[Page {p_idx + 1} Notes]</w:t></w:r>{c_ends}</w:p>',
                ))

            # Order body elements cleanly
            if is_two_col:
                ordered = elements  # Already ordered top -> left col -> right col -> bottom
            else:
                ordered = sorted(elements, key=lambda e: (round(e[0].y0, 1), round(e[0].x0, 1)))

            # Emit cover behind-text background first (if any)
            for bg_x in cover_bg_xmls:
                body_xml.append(bg_x)

            # Emit body elements with REAL vertical spacing computed from actual PDF y-deltas!
            prev_y1 = top_m
            for idx_e, (e_rect, e_kind, e_data) in enumerate(ordered):
                if idx_e == 0:
                    gap_pt = max(0.0, float(e_rect.y0) - top_m)
                    # Cap first-element top offset cleanly
                    before_tw = min(4800, int(round(gap_pt * 20.0))) if gap_pt >= 6.0 else 0
                else:
                    raw_gap = float(e_rect.y0) - prev_y1
                    gap_pt = max(0.0, raw_gap)
                    before_tw = min(4800, int(round(gap_pt * 20.0)))

                if e_kind == "table":
                    if before_tw >= 120:
                        body_xml.append(f'<w:p><w:pPr><w:spacing w:before="{before_tw}" w:after="0"/></w:pPr></w:p>')
                    body_xml.append(e_data)
                elif e_kind == "image":
                    body_xml.append(
                        f'<w:p><w:pPr><w:spacing w:before="{max(40, before_tw)}" w:after="60"/><w:jc w:val="{e_data["jc"]}"/></w:pPr>'
                        f'<w:r>{e_data["drawing"]}</w:r></w:p>'
                    )
                elif e_kind == "text":
                    body_xml.append(
                        f'<w:p><w:pPr>'
                        f'{e_data["p_bdr"]}{e_data["shd"]}{e_data["tabs"]}'
                        f'<w:spacing w:before="{before_tw}" w:after="40" w:line="{e_data["line_tw"]}" w:lineRule="auto"/>'
                        f'{e_data["ind"]}<w:jc w:val="{e_data["jc"]}"/>'
                        f'</w:pPr>{e_data["runs"]}</w:p>'
                    )
                else:
                    body_xml.append(e_data)
                prev_y1 = max(prev_y1, float(e_rect.y1))

            # Build section XML ONLY at real section boundaries
            cur_sk = _page_section_key(p_idx)
            is_last_page = (p_idx == total_pages - 1)
            nxt_sk = _page_section_key(p_idx + 1) if not is_last_page else None
            ends_section = is_last_page or (nxt_sk != cur_sk)

            if ends_section:
                use_dyn_pg = (sect_run_counts.get(cur_sk, 0) >= 2)
                restart_num = bool(use_dyn_pg and prev_section_key_seen is not None and prev_section_key_seen != cur_sk and p_idx >= 1)
                sect_xml = _make_section_xml(p_idx, pw, ph, left_m, right_m, top_m, bot_m, hdr_logo_item, hf_info, use_dyn_pg, restart_num)
                if not is_last_page:
                    body_xml.append(f'<w:p><w:pPr>{sect_xml}</w:pPr></w:p>')
                    prev_section_key_seen = cur_sk
                else:
                    last_sect_xml = sect_xml
            else:
                body_xml.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

        if not body_xml:
            body_xml.append('<w:p><w:r><w:t>(Empty PDF document)</w:t></w:r></w:p>')

        # Optional native Word comments.xml part
        comments_xml = None
        if comments_list:
            c_rid = f"rId{next_rid}"
            next_rid += 1
            doc_rels.append((
                c_rid,
                'http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments',
                'comments.xml',
            ))
            c_items = []
            for cm in comments_list:
                c_items.append(
                    f'<w:comment w:id="{cm["id"]}" w:author="{xml_escape(cm["author"])}" w:date="{cm["date"]}">'
                    f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(cm["text"])}</w:t></w:r></w:p>'
                    f'</w:comment>'
                )
            comments_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                + ''.join(c_items) + '</w:comments>'
            )
            ct_overrides.append(
                '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
            )

        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<w:body>' + ''.join(body_xml) + last_sect_xml + '</w:body></w:document>'
        )

        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:docDefaults><w:rPrDefault><w:rPr>'
            '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
            '<w:sz w:val="22"/><w:szCs w:val="22"/>'
            '</w:rPr></w:rPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
            '<w:name w:val="Normal"/><w:qFormat/>'
            '</w:style>'
            '</w:styles>'
        )

        content_types_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Default Extension="jpg" ContentType="image/jpeg"/>'
            + ''.join(ct_overrides) + '</Types>'
        )

        root_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>'
        )

        doc_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + ''.join(f'<Relationship Id="{rid}" Type="{rtype}" Target="{target}"/>' for rid, rtype, target in doc_rels)
            + '</Relationships>'
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('[Content_Types].xml', content_types_xml)
            zf.writestr('_rels/.rels', root_rels_xml)
            zf.writestr('word/document.xml', document_xml)
            zf.writestr('word/styles.xml', styles_xml)
            zf.writestr('word/_rels/document.xml.rels', doc_rels_xml)
            for ep_path, ep_xml in extra_parts.items():
                zf.writestr(ep_path, ep_xml)
            if comments_xml is not None:
                zf.writestr('word/comments.xml', comments_xml)
            for media_path, media_bytes in media_files.items():
                zf.writestr(media_path, media_bytes)

        return {
            'success': True,
            'filename': f"{stem}.docx",
            'mimeType': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'fileBase64': base64.b64encode(buf.getvalue()).decode('ascii'),
            'pageCount': total_pages,
            'imagesEmbedded': images_embedded,
            'tablesExported': tables_exported,
            'commentsExported': len(comments_list),
            'headersCreated': hdr_counter,
            'footersCreated': ftr_counter,
        }
    finally:
        if sub_doc is not None:
            sub_doc.close()
        src_doc.close()


def _parse_excel_typed_value(raw_str: str):
    """
    Smart pure-CPU Excel data type parser (numbers, currencies, percentages, accounting negatives).
    Returns (typed_value, number_format_or_None, is_numeric_bool).
    Preserves leading-zero IDs (e.g. '00412'), phone numbers, and dates cleanly as strings!
    """
    s = _sanitize_xml_text(raw_str).strip()
    if not s:
        return ("", None, False)
    # Collapse internal newlines only for numeric detection
    if "\n" in s:
        return (s, None, False)

    # 1. Percentage: e.g. 12.5%, -3.4%, (4.2%)
    m_pct = re.match(r'^(\(?)\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*%\s*(\)?)$', s)
    if m_pct and (bool(m_pct.group(1)) == bool(m_pct.group(3))):
        try:
            val = float(m_pct.group(2).replace(',', '')) / 100.0
            if m_pct.group(1):
                val = -abs(val)
            fmt = "0.00%" if '.' in m_pct.group(2) else "0%"
            return (val, fmt, True)
        except ValueError:
            pass

    # 2. Currency or Accounting Negative: e.g. $1,234.56, ₹ 45,000
    s_norm = s.strip()
    is_acct_neg = s_norm.startswith('(') and s_norm.endswith(')')
    s_inner = s_norm[1:-1].strip() if is_acct_neg else s_norm
    m_cur = re.match(
        r'^(?:([₹$€£])[ \t]*|(?:Rs\.?|INR|USD|EUR|GBP)[ \t]+)?([-+]?\d[\d,]*(?:\.\d+)?)$',
        s_inner,
        flags=re.IGNORECASE,
    )
    if m_cur:
        sym = m_cur.group(1) or ""
        num_str = m_cur.group(2)
        has_prefix_word = bool(re.search(r'(?:Rs\.?|INR|USD|EUR|GBP)', s, flags=re.I))
        # Preserve leading-zero codes like "00123" unless formatted as
        digits_only = num_str.lstrip('+-').replace(',', '')
        if not sym and not has_prefix_word and not is_acct_neg and '.' not in digits_only and len(digits_only) > 1 and digits_only.startswith('0'):
            return (s, None, False)
        # Preserve huge reference/account numbers
        if len(digits_only.replace('.', '')) > 15:
            return (s, None, False)
        try:
            is_float = ('.' in num_str)
            val = float(num_str.replace(',', '')) if is_float else int(num_str.replace(',', ''))
            if is_acct_neg:
                val = -abs(val)
            if not sym and has_prefix_word:
                low_s = s.lower()
                if 'rs' in low_s or 'inr' in low_s:
                    sym = '₹'
                elif 'usd' in low_s:
                    sym = '$'
                elif 'eur' in low_s:
                    sym = '€'
                elif 'gbp' in low_s:
                    sym = '£'
            if sym:
                fmt = f'"{sym}"#,##0.00;("{sym}"#,##0.00);"-"' if is_float else f'"{sym}"#,##0;("{sym}"#,##0);"-"'
                return (val, fmt, True)
            if is_acct_neg:
                fmt = '#,##0.00;(#,##0.00);"-"' if is_float else '#,##0;(#,##0);"-"'
                return (val, fmt, True)
            if ',' in num_str or is_float:
                fmt = '#,##0.00' if is_float else '#,##0'
                return (val, fmt, True)
            return (val, '0', True)
        except ValueError:
            pass

    return (s, None, False)


def _extract_borderless_stream_tables(page: fitz.Page) -> list:
    """
    Tier-2 Pure-CPU Borderless Table Extractor (NumPy 1D X-gutter projection + Y-baseline clustering).
    Detects tabular grids on financial statements, invoices, and reports that lack ruled grid lines!
    Returns list of dicts: {'bbox': fitz.Rect, 'rows': [[str, ...]], 'cell_rects': [[fitz.Rect, ...]], 'merges': []}.
    """
    words = page.get_text("words") or []
    if len(words) < 6:
        return []
    pw = max(1.0, float(page.rect.width))

    # 1. Group words into visual rows by vertical center
    words_sorted = sorted(words, key=lambda w: ((w[1] + w[3]) * 0.5, w[0]))
    v_rows = []
    for w in words_sorted:
        yc = (float(w[1]) + float(w[3])) * 0.5
        wh = max(4.0, float(w[3]) - float(w[1]))
        placed = False
        for vr in v_rows:
            if abs(yc - vr["yc"]) <= max(3.2, min(vr["h"], wh) * 0.58):
                vr["words"].append(w)
                n = len(vr["words"])
                vr["yc"] = sum((x[1] + x[3]) * 0.5 for x in vr["words"]) / n
                placed = True
                break
        if not placed:
            v_rows.append({"yc": yc, "h": wh, "words": [w]})

    # 2. Split each visual row into horizontal clusters separated by >=
    row_clusters = []
    for vr in v_rows:
        ws = sorted(vr["words"], key=lambda x: x[0])
        segs = []
        cur = [ws[0]]
        for w in ws[1:]:
            gap = float(w[0]) - float(cur[-1][2])
            est_sp = max(12.0, vr["h"] * 1.35)
            if gap >= est_sp:
                segs.append(cur)
                cur = [w]
            else:
                cur.append(w)
        segs.append(cur)
        y0 = min(x[1] for x in ws)
        y1 = max(x[3] for x in ws)
        row_clusters.append({
            "y0": y0, "y1": y1, "h": vr["h"],
            "segs": [
                (min(x[0] for x in s), max(x[2] for x in s), " ".join(str(x[4]) for x in s).strip())
                for s in segs
            ]
        })

    # 3. Group contiguous bands of multi-column rows (>= 2 columns) into
    bands = []
    cur_band = []
    for rc in row_clusters:
        if len(rc["segs"]) >= 2:
            if cur_band and (rc["y0"] - cur_band[-1]["y1"]) > max(28.0, rc["h"] * 2.8):
                if len(cur_band) >= 3:
                    bands.append(cur_band)
                cur_band = [rc]
            else:
                cur_band.append(rc)
        else:
            if len(cur_band) >= 3:
                bands.append(cur_band)
            cur_band = []
    if len(cur_band) >= 3:
        bands.append(cur_band)

    extracted = []
    for band in bands:
        # Compute 1D horizontal occupancy profile to find clean vertical X-gutters
        w_bins = int(math.ceil(pw)) + 4
        if np is not None:
            occ = np.zeros(w_bins, dtype=np.int32)
            for rc in band:
                for sx0, sx1, _ in rc["segs"]:
                    a = max(0, min(w_bins - 1, int(math.floor(sx0))))
                    b = max(a + 1, min(w_bins, int(math.ceil(sx1))))
                    occ[a:b] += 1
            nonzero = np.where(occ > 0)[0]
            if nonzero.size == 0:
                continue
            bx0, bx1 = int(nonzero[0]), int(nonzero[-1]) + 1
            # Find zero-occupancy gutters >= 7pt wide inside [bx0..bx1]
            col_splits = [float(bx0)]
            run_start = None
            for x in range(bx0, bx1):
                if occ[x] == 0:
                    if run_start is None:
                        run_start = x
                else:
                    if run_start is not None:
                        if (x - run_start) >= 7:
                            col_splits.append((run_start + x) * 0.5)
                        run_start = None
            col_splits.append(float(bx1))
        else:
            col_splits = [0.0, pw]

        n_cols = len(col_splits) - 1
        if n_cols < 2 or n_cols > 30:
            continue

        rows_out = []
        rects_out = []
        for rc in band:
            row_vals = [""] * n_cols
            row_rects = [fitz.Rect(col_splits[c], rc["y0"], col_splits[c + 1], rc["y1"]) for c in range(n_cols)]
            for sx0, sx1, txt in rc["segs"]:
                xc = (sx0 + sx1) * 0.5
                c_idx = 0
                for c in range(n_cols):
                    if col_splits[c] <= xc <= col_splits[c + 1]:
                        c_idx = c
                        break
                    if xc > col_splits[c + 1]:
                        c_idx = c
                row_vals[c_idx] = (row_vals[c_idx] + " " + txt).strip() if row_vals[c_idx] else txt
            if any(v for v in row_vals):
                rows_out.append(row_vals)
                rects_out.append(row_rects)

        if len(rows_out) >= 3:
            bbox = fitz.Rect(col_splits[0], band[0]["y0"], col_splits[-1], band[-1]["y1"])
            extracted.append({
                "bbox": bbox,
                "rows": rows_out,
                "cell_rects": rects_out,
                "merges": [],
                "is_stream": True,
            })
    return extracted


def _extract_lattice_table_struct(page: fitz.Page, tbl) -> dict:
    """Convert a PyMuPDF Lattice Table into unified rows, cell_rects, and exact merge spans (r0,c0,r1,c1)."""
    tb_rect = fitz.Rect(tbl.bbox)
    raw_rows = tbl.extract() or []
    if not raw_rows:
        return None
    x_coords = [round(float(tb_rect.x0), 1), round(float(tb_rect.x1), 1)]
    y_coords = [round(float(tb_rect.y0), 1), round(float(tb_rect.y1), 1)]
    cell_rects_all = []
    try:
        for row_obj in (getattr(tbl, "rows", None) or []):
            for c_box in (getattr(row_obj, "cells", None) or []):
                if c_box is not None:
                    r = fitz.Rect(c_box)
                    cell_rects_all.append(r)
                    x_coords.extend([round(float(r.x0), 1), round(float(r.x1), 1)])
                    y_coords.extend([round(float(r.y0), 1), round(float(r.y1), 1)])
    except Exception:
        cell_rects_all = []

    def _cluster(vals, tol=3.5):
        sv = sorted(vals)
        out = []
        for v in sv:
            if not out or (v - out[-1]) > tol:
                out.append(v)
        return out

    col_edges = _cluster(x_coords, tol=4.0)
    row_edges = _cluster(y_coords, tol=3.5)
    n_cols = len(col_edges) - 1
    n_rows = len(row_edges) - 1

    if cell_rects_all and 1 <= n_cols <= 40 and 1 <= n_rows <= 500:
        def _near(val, edges):
            return min(range(len(edges)), key=lambda i: abs(edges[i] - val))
        rows_txt = [["" for _ in range(n_cols)] for _ in range(n_rows)]
        cell_rects = [[fitz.Rect(col_edges[c], row_edges[r], col_edges[c + 1], row_edges[r + 1]) for c in range(n_cols)] for r in range(n_rows)]
        merges = []
        seen_merges = set()
        for cr in cell_rects_all:
            c0 = _near(cr.x0, col_edges)
            c1 = max(c0 + 1, min(n_cols, _near(cr.x1, col_edges)))
            r0 = _near(cr.y0, row_edges)
            r1 = max(r0 + 1, min(n_rows, _near(cr.y1, row_edges)))
            if r0 >= n_rows or c0 >= n_cols:
                continue
            clip_r = fitz.Rect(cr.x0 - 0.5, cr.y0 - 0.5, cr.x1 + 0.5, cr.y1 + 0.5) & page.rect
            val = _sanitize_xml_text(page.get_text("text", clip=clip_r) or "").strip()
            # Clean multi-space noise while preserving genuine line breaks
            val = "\n".join(re.sub(r'[ \t]+', ' ', ln).strip() for ln in val.splitlines() if ln.strip())
            rows_txt[r0][c0] = val
            cell_rects[r0][c0] = cr
            if (r1 - r0) > 1 or (c1 - c0) > 1:
                mk = (r0, c0, r1 - 1, c1 - 1)
                if mk not in seen_merges:
                    seen_merges.add(mk)
                    merges.append(mk)
        return {"bbox": tb_rect, "rows": rows_txt, "cell_rects": cell_rects, "merges": merges, "is_stream": False}

    n_cols = max((len(r) for r in raw_rows), default=1)
    n_rows = len(raw_rows)
    rows_txt = [[_sanitize_xml_text(r[c] if c < len(r) else "").strip() for c in range(n_cols)] for r in raw_rows]
    cw = tb_rect.width / float(max(1, n_cols))
    rh = tb_rect.height / float(max(1, n_rows))
    cell_rects = [[fitz.Rect(tb_rect.x0 + c * cw, tb_rect.y0 + r * rh, tb_rect.x0 + (c + 1) * cw, tb_rect.y0 + (r + 1) * rh) for c in range(n_cols)] for r in range(n_rows)]
    return {"bbox": tb_rect, "rows": rows_txt, "cell_rects": cell_rects, "merges": [], "is_stream": False}


def _detect_tables_on_page_for_xlsx(page, drawings=None):
    """Shared strict table detector used by both /api/detect-page-tables and export_to_xlsx."""
    if drawings is None:
        try:
            drawings = page.get_drawings() or []
        except Exception:
            drawings = []

    page_tables = []
    # Stage 1: Native PyMuPDF lattice tables
    try:
        finder = _safe_find_tables(page)
        for tbl in (finder.tables if finder else []):
            if not _is_verified_pdf_table(page, tbl, drawings):
                continue
            st = _extract_lattice_table_struct(page, tbl)
            if st and st["rows"] and any(any(c for c in r) for r in st["rows"]):
                page_tables.append(st)
    except Exception as exc:
        LOGGER.debug("table lattice detection skipped: %s", exc)

    # Stage 1.5: Modern borderless-vertical zebra / segmented-rule /
    card_info = None
    try:
        import layout_container_engine as _lce
        zebra_tables = _lce.detect_ruled_zebra_tables(page, drawings, sanitize_fn=_sanitize_xml_text)
        for zt in zebra_tables:
            zbb = zt["bbox"]
            overlaps_existing = any(
                not (zbb & fitz.Rect(et["bbox"])).is_empty
                and ((zbb & fitz.Rect(et["bbox"])).get_area() / max(1.0, min(zbb.get_area(), fitz.Rect(et["bbox"]).get_area()))) >= 0.45
                for et in page_tables
            )
            if not overlaps_existing:
                page_tables.append(zt)
        card_info = _lce.detect_card_containers(page, drawings, exclude_table_bboxes=[fitz.Rect(t["bbox"]) for t in page_tables])
    except Exception as exc_z:
        LOGGER.debug("table zebra/ruled detection skipped: %s", exc_z)

    # Stage 2: Borderless text-stream fallback
    if not page_tables:
        try:
            cand_tables = _extract_borderless_stream_tables(page)
            for ct in cand_tables:
                if card_info is not None:
                    try:
                        if _lce.is_candidate_inside_card_grid(ct.get("bbox"), card_info):
                            continue
                    except Exception:
                        pass
                rows_c = ct.get("rows") or []
                if len(rows_c) < 3:
                    continue
                ncols_c = len(rows_c[0]) if rows_c else 0
                if ncols_c < 2:
                    continue
                total_cells = len(rows_c) * ncols_c
                all_vals = [str(v or "").strip() for r in rows_c for v in r]
                non_empty_vals = [v for v in all_vals if v]
                if not non_empty_vals:
                    continue
                hyphen_breaks = sum(1 for v in non_empty_vals if re.search(r'[A-Za-z]-$', v))
                if hyphen_breaks > 0 and (ncols_c == 2 or (hyphen_breaks / len(non_empty_vals)) >= 0.15):
                    continue
                dense_cols = sum(
                    1 for ci in range(ncols_c)
                    if sum(1 for r in rows_c if ci < len(r) and str(r[ci] or "").strip()) >= max(2, int(len(rows_c) * 0.6))
                )
                if dense_cols < 2:
                    continue
                avg_cell_len = sum(len(v) for v in all_vals) / max(1, total_cells)
                if ncols_c == 2:
                    if avg_cell_len > 55:
                        continue
                    col0 = [str(r[0] or "").strip() for r in rows_c if str(r[0] or "").strip()]
                    col1 = [str(r[1] or "").strip() for r in rows_c if len(r) > 1 and str(r[1] or "").strip()]
                    colon_keys = sum(1 for v in col0 if v.endswith(':'))
                    bullet_keys = sum(1 for v in col0 if re.match(r'^(?:[\u2022\u2023\u25e6\u2043\-\*\u2013\u2014]+|\(?(\d+|[a-zA-Z])[\.\)])$', v))
                    if col0 and ((colon_keys / len(col0)) >= 0.45 or (bullet_keys / len(col0)) >= 0.5):
                        continue
                    ct_bbox = ct.get("bbox")
                    has_table_draw = False
                    if ct_bbox is not None:
                        pad_bb = fitz.Rect(ct_bbox.x0 - 4, ct_bbox.y0 - 4, ct_bbox.x1 + 4, ct_bbox.y1 + 4)
                        draw_hits = 0
                        for drw in drawings:
                            dr = drw.get("rect")
                            if dr and dr.intersects(pad_bb) and (dr.width >= 30.0 or dr.height >= 20.0):
                                draw_hits += 1
                                if draw_hits >= 2:
                                    has_table_draw = True
                                    break
                    num_col1 = sum(1 for v in col1 if _parse_excel_typed_value(v)[2] or re.search(r'\d', v))
                    prose_col1 = sum(1 for v in col1 if len(v) > 28 and (v.endswith('.') or v.endswith(';')))
                    if not has_table_draw and col1:
                        if (prose_col1 / len(col1)) >= 0.4 and (num_col1 / len(col1)) < 0.4:
                            continue
                        if (num_col1 / len(col1)) < 0.25 and avg_cell_len > 26:
                            continue
                page_tables.append(ct)
        except Exception as exc_st:
            LOGGER.debug("table stream detection skipped: %s", exc_st)

    page_tables.sort(key=lambda t: float(t["bbox"].y0))
    return page_tables


def detect_page_tables(pdf_bytes: bytes, page_index: int = 0, password=None):
    """Fast 1-page check to inform the Export Tables modal whether the active page contains any tables."""
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total_pages = len(doc)
        idx = max(0, min(total_pages - 1, int(page_index or 0))) if total_pages > 0 else 0
        if total_pages == 0:
            return {'success': True, 'pageNumber': 1, 'hasTables': False, 'tableCount': 0}
        page = doc[idx]
        tables = _detect_tables_on_page_for_xlsx(page)
        return {
            'success': True,
            'pageNumber': idx + 1,
            'hasTables': len(tables) > 0,
            'tableCount': len(tables),
        }
    finally:
        doc.close()


def export_to_xlsx(pdf_bytes: bytes, filename='document.pdf', password=None, page_range='all', current_page=0):
    """
    Pure-CPU High-Fidelity PDF Tables -> Excel (.xlsx) Reconstruction Engine.
    Strictly exports ONLY genuine tables (never dumps unrelated prose pages), preserving each cell's
    original PDF font family, font size, bold/italic weight, text RGB color, cell fill background color,
    merged cells, borders, and alignment!
    """
    if openpyxl is None:
        return {'success': False, 'error': 'Excel export is currently unavailable on this server. Please contact your administrator.'}

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc), current_page_index=int(current_page or 0))
        if not indices:
            return {'success': False, 'error': 'No valid pages matched the requested page selection.'}

        stem = os.path.splitext(os.path.basename(filename or 'document.pdf'))[0]
        stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', stem).strip() or 'document'

        wb = openpyxl.Workbook()
        default_ws = wb.active
        sheets_added = 0
        tables_found = 0
        stitched_continuations = 0
        table_pages_found = []

        thin_side = XLSide(style='thin', color='CBD5E1')
        cell_border = XLBorder(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        def _norm_header_sig(row_vals):
            return tuple(re.sub(r'\s+', ' ', str(v or '').strip().lower()) for v in row_vals)

        def _sample_cell_text_style(page, rect):
            try:
                clip_r = fitz.Rect(rect.x0 - 0.5, rect.y0 - 0.5, rect.x1 + 0.5, rect.y1 + 0.5) & page.rect
                td = page.get_text("dict", clip=clip_r) or {}
                spans_hit = []
                for blk in td.get("blocks", []):
                    if blk.get("type") != 0:
                        continue
                    for ln in blk.get("lines", []):
                        for sp in ln.get("spans", []):
                            if (sp.get("text") or "").strip():
                                spans_hit.append(sp)
                if spans_hit:
                    sp = max(spans_hit, key=lambda s: len(str(s.get("text") or "").strip()))
                    fl = int(sp.get("flags", 0) or 0)
                    rf = str(sp.get("font") or "")
                    rf_low = rf.lower()
                    clean_fname = _clean_pdf_font_name_for_office(rf) or "Calibri"
                    sz_pt = max(7.0, min(36.0, round(float(sp.get("size", 10.0) or 10.0) * 2.0) / 2.0))
                    is_b = bool(fl & 16) or ('bold' in rf_low or 'black' in rf_low or 'heavy' in rf_low or 'semibold' in rf_low)
                    is_i = bool(fl & 2) or ('italic' in rf_low or 'oblique' in rf_low)
                    ci = int(sp.get("color", 0) or 0)
                    hx = f"{(ci >> 16) & 255:02X}{(ci >> 8) & 255:02X}{ci & 255:02X}"
                    h_align = None
                    sb = sp.get("bbox")
                    if sb and len(sb) == 4 and rect.width > 12:
                        lg = float(sb[0]) - float(rect.x0)
                        rg = float(rect.x1) - float(sb[2])
                        if lg > 6.0 and rg > 6.0 and abs(lg - rg) <= max(6.0, rect.width * 0.14):
                            h_align = "center"
                        elif lg > 10.0 and rg <= 6.0:
                            h_align = "right"
                    return clean_fname, sz_pt, is_b, is_i, hx, h_align
            except Exception:
                pass
            return "Calibri", 10.0, False, False, "0F172A", None

        def _sample_cell_raster_fill_hex(page_rgb_arr, page_rect, c_rect):
            if page_rgb_arr is None or c_rect is None:
                return ""
            try:
                ih, iw = page_rgb_arr.shape[:2]
                sx = iw / max(1.0, float(page_rect.width))
                sy = ih / max(1.0, float(page_rect.height))
                x0 = max(0, min(iw - 1, int(round((c_rect.x0 + 2.0) * sx))))
                y0 = max(0, min(ih - 1, int(round((c_rect.y0 + 2.0) * sy))))
                x1 = max(x0 + 1, min(iw, int(round((c_rect.x1 - 2.0) * sx))))
                y1 = max(y0 + 1, min(ih, int(round((c_rect.y1 - 2.0) * sy))))
                if (x1 - x0) < 3 or (y1 - y0) < 3:
                    return ""
                pts = np.concatenate([
                    page_rgb_arr[y0:min(y1, y0 + 2), x0:x1].reshape(-1, 3),
                    page_rgb_arr[max(y0, y1 - 2):y1, x0:x1].reshape(-1, 3),
                    page_rgb_arr[y0:y1, x0:min(x1, x0 + 2)].reshape(-1, 3),
                    page_rgb_arr[y0:y1, max(x0, x1 - 2):x1].reshape(-1, 3),
                ], axis=0)
                if pts.size == 0:
                    return ""
                med = np.median(pts, axis=0)
                r, g, b = int(round(med[0])), int(round(med[1])), int(round(med[2]))
                if r >= 246 and g >= 246 and b >= 246:
                    return ""
                return f"{r:02X}{g:02X}{b:02X}"
            except Exception:
                return ""

        last_tbl_ctx = None

        def _write_table_rows(ws, page, drawings, page_rgb_arr, struct, start_excel_row, skip_first_row=False):
            rows_data = struct["rows"]
            cell_rects = struct["cell_rects"]
            merges = struct.get("merges") or []
            row_offset = 1 if skip_first_row else 0
            cur_r = start_excel_row
            for r_i in range(row_offset, len(rows_data)):
                row_vals = rows_data[r_i]
                max_lines_in_row = 1
                is_hdr_row = (start_excel_row == 1 and r_i == 0 and not skip_first_row)
                for c_i, raw_val in enumerate(row_vals, 1):
                    typed_val, num_fmt, is_num = _parse_excel_typed_value(raw_val)
                    cell = ws.cell(row=cur_r, column=c_i, value=typed_val)
                    if num_fmt:
                        cell.number_format = num_fmt

                    c_rect = cell_rects[r_i][c_i - 1] if (r_i < len(cell_rects) and (c_i - 1) < len(cell_rects[r_i])) else None
                    f_name, f_size, is_b, is_i, txt_hex, det_align = _sample_cell_text_style(page, c_rect) if c_rect else ("Calibri", 10.0, False, False, "0F172A", None)
                    fill_hex = _sample_rect_fill_hex(drawings, c_rect, page.rect) if c_rect else ""
                    if not fill_hex and c_rect is not None:
                        fill_hex = _sample_cell_raster_fill_hex(page_rgb_arr, page.rect, c_rect)

                    if txt_hex == "FFFFFF" and not fill_hex:
                        txt_hex = "0F172A"

                    cell.font = XLFont(
                        name=f_name,
                        size=f_size,
                        bold=is_b,
                        italic=is_i,
                        color=txt_hex,
                    )
                    if fill_hex:
                        cell.fill = XLFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")

                    h_align = det_align or ("right" if (is_num and not is_hdr_row) else "left")
                    cell.alignment = XLAlign(horizontal=h_align, vertical="center", wrap_text=True)
                    cell.border = cell_border
                    if isinstance(typed_val, str) and "\n" in typed_val:
                        max_lines_in_row = max(max_lines_in_row, typed_val.count("\n") + 1)

                ws.row_dimensions[cur_r].height = max(20, min(140, max_lines_in_row * 16 + 6))
                cur_r += 1

            for (mr0, mc0, mr1, mc1) in merges:
                if skip_first_row and mr1 == 0:
                    continue
                adj_r0 = start_excel_row + max(0, mr0 - row_offset)
                adj_r1 = start_excel_row + max(0, mr1 - row_offset)
                if adj_r1 >= adj_r0 and mc1 >= mc0 and ((adj_r1 > adj_r0) or (mc1 > mc0)):
                    try:
                        ws.merge_cells(start_row=adj_r0, start_column=mc0 + 1, end_row=adj_r1, end_column=mc1 + 1)
                        for br in range(adj_r0, adj_r1 + 1):
                            for bc in range(mc0 + 1, mc1 + 2):
                                ws.cell(row=br, column=bc).border = cell_border
                    except Exception:
                        pass
            return cur_r

        for p_idx in indices:
            page = doc[p_idx]
            ph = max(1.0, float(page.rect.height))
            drawings = []
            try:
                drawings = page.get_drawings() or []
            except Exception:
                drawings = []

            page_tables = _detect_tables_on_page_for_xlsx(page, drawings)

            if page_tables:
                page_rgb_arr = None
                if np is not None:
                    try:
                        pix_c = page.get_pixmap(dpi=72, alpha=False)
                        page_rgb_arr = np.frombuffer(pix_c.samples, dtype=np.uint8).reshape(pix_c.height, pix_c.width, 3).copy()
                        del pix_c
                    except Exception:
                        page_rgb_arr = None

                if (p_idx + 1) not in table_pages_found:
                    table_pages_found.append(p_idx + 1)

                for t_idx, st in enumerate(page_tables, 1):
                    n_cols = len(st["rows"][0]) if st["rows"] else 0
                    if n_cols == 0:
                        continue
                    hdr_sig = _norm_header_sig(st["rows"][0])
                    first_row_nums = sum(1 for v in st["rows"][0] if _parse_excel_typed_value(v)[2])
                    can_stitch = (
                        t_idx == 1
                        and last_tbl_ctx is not None
                        and last_tbl_ctx["page_idx"] == (p_idx - 1)
                        and last_tbl_ctx["n_cols"] == n_cols
                        and float(st["bbox"].y0) <= ph * 0.35
                    )
                    same_header = can_stitch and (hdr_sig == last_tbl_ctx["hdr_sig"]) and any(hdr_sig)
                    headless_cont = can_stitch and not same_header and (first_row_nums >= max(1, n_cols // 2))

                    if same_header or headless_cont:
                        ws = last_tbl_ctx["ws"]
                        next_r = _write_table_rows(ws, page, drawings, page_rgb_arr, st, last_tbl_ctx["next_row"], skip_first_row=same_header)
                        last_tbl_ctx["next_row"] = next_r
                        last_tbl_ctx["page_idx"] = p_idx
                        stitched_continuations += 1
                    else:
                        tables_found += 1
                        sheets_added += 1
                        ws_title = f"Page_{p_idx + 1}_Table_{t_idx}"[:31]
                        ws = wb.create_sheet(title=ws_title)
                        next_r = _write_table_rows(ws, page, drawings, page_rgb_arr, st, start_excel_row=1, skip_first_row=False)
                        ws.freeze_panes = "A2"
                        last_tbl_ctx = {
                            "ws": ws,
                            "n_cols": n_cols,
                            "hdr_sig": hdr_sig,
                            "next_row": next_r,
                            "page_idx": p_idx,
                        }
                page_rgb_arr = None
            else:
                # Strictly tables-only export: never dump unrelated prose pages into Excel
                last_tbl_ctx = None

        if tables_found == 0 or sheets_added == 0:
            return {
                'success': False,
                'error': 'No tables were found on the selected page(s). Choose Whole document or a page containing a table.'
            }

        wb.remove(default_ws)
        for ws in wb.worksheets:
            for col in ws.columns:
                col_letter = col[0].column_letter
                max_len = 8
                for c in col:
                    v = c.value
                    if v is None:
                        continue
                    s_val = str(v)
                    longest_ln = max((len(part) for part in s_val.splitlines()), default=0)
                    if longest_ln > max_len:
                        max_len = longest_ln
                ws.column_dimensions[col_letter].width = min(56, max(11, max_len + 4))

        buf = io.BytesIO()
        wb.save(buf)
        pages_csv = ", ".join(str(p) for p in table_pages_found)
        pg_word = "Page" if len(table_pages_found) == 1 else "Pages"
        summary_msg = f"{pg_word} {pages_csv} had tables ({tables_found} table{'s' if tables_found != 1 else ''} total) and were exported."
        return {
            'success': True,
            'filename': f"{stem}_tables.xlsx",
            'mimeType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'fileBase64': base64.b64encode(buf.getvalue()).decode('ascii'),
            'tablesFound': tables_found,
            'tablePages': table_pages_found,
            'summaryMessage': summary_msg,
            'stitchedContinuations': stitched_continuations,
            'sheetsCreated': sheets_added,
        }
    finally:
        doc.close()


def export_to_images(pdf_bytes: bytes, page_range='all', dpi=150, img_format='png', filename='document.pdf', password=None, current_page=0):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc), current_page_index=int(current_page or 0))
        if not indices:
            return {'success': False, 'error': 'No pages matched selection.'}

        dpi = max(72, min(300, int(dpi or 150)))
        fmt = 'jpg' if str(img_format or 'png').lower() in ('jpg', 'jpeg') else 'png'
        pil_fmt = 'JPEG' if fmt == 'jpg' else 'PNG'
        mime = 'image/jpeg' if fmt == 'jpg' else 'image/png'
        stem = os.path.splitext(os.path.basename(filename or 'document.pdf'))[0]
        stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', stem).strip() or 'document'

        if len(indices) == 1:
            p_idx = indices[0]
            pix = doc[p_idx].get_pixmap(dpi=dpi, alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            out = io.BytesIO()
            img.save(out, format=pil_fmt, quality=92)
            return {
                'success': True,
                'isZip': False,
                'filename': f"{stem}_page_{p_idx+1}.{fmt}",
                'mimeType': mime,
                'fileBase64': base64.b64encode(out.getvalue()).decode('ascii'),
                'pageCount': 1,
            }

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for p_idx in indices:
                pix = doc[p_idx].get_pixmap(dpi=dpi, alpha=False)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                ibuf = io.BytesIO()
                img.save(ibuf, format=pil_fmt, quality=92)
                zf.writestr(f"{stem}_page_{p_idx+1:03d}.{fmt}", ibuf.getvalue())

        return {
            'success': True,
            'isZip': True,
            'filename': f"{stem}_pages_{dpi}dpi.zip",
            'mimeType': 'application/zip',
            'fileBase64': base64.b64encode(zip_buf.getvalue()).decode('ascii'),
            'pageCount': len(indices),
        }
    finally:
        doc.close()


def _sample_existing_pdf_bg_rgb(existing_pdf_bytes: bytes, target_page_index: int = 0, password=None) -> tuple:
    """
    Sample the exact background RGB (0..1 tuple) of the target page in the currently open PDF
    so reconstructed 'Insert as Text' pages match the document's page background color cleanly!
    """
    if not existing_pdf_bytes or np is None:
        return (1.0, 1.0, 1.0)
    try:
        doc = _open_pdf_bytes(existing_pdf_bytes, password)
        try:
            if len(doc) == 0:
                return (1.0, 1.0, 1.0)
            t_idx = max(0, min(len(doc) - 1, int(target_page_index or 0)))

            def _page_corner_rgb(p):
                pix = p.get_pixmap(dpi=36, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                corners = np.concatenate([
                    arr[:4, :4].reshape(-1, 3), arr[:4, -4:].reshape(-1, 3),
                    arr[-4:, :4].reshape(-1, 3), arr[-4:, -4:].reshape(-1, 3),
                ], axis=0)
                med = np.median(corners, axis=0)
                return (float(med[0]) / 255.0, float(med[1]) / 255.0, float(med[2]) / 255.0)

            tgt_page = doc[t_idx]
            rgb = _page_corner_rgb(tgt_page)
            # If the selected target page is an uncolored empty blank page inside
            is_white = all(c >= 0.98 for c in rgb)
            is_empty_page = (
                len((tgt_page.get_text("text") or "").strip()) == 0
                and len(tgt_page.get_drawings() or []) == 0
                and len(tgt_page.get_image_info(xrefs=True) or []) == 0
            )
            if is_white and is_empty_page and len(doc) > 1:
                for alt_idx in (t_idx - 1, t_idx + 1, 0):
                    if 0 <= alt_idx < len(doc) and alt_idx != t_idx:
                        alt_rgb = _page_corner_rgb(doc[alt_idx])
                        if not all(c >= 0.98 for c in alt_rgb):
                            return alt_rgb
            return rgb
        finally:
            doc.close()
    except Exception:
        return (1.0, 1.0, 1.0)


def _find_clean_sans_font_pair():
    """Locate local Regular/Bold sans-serif TTF fonts (Carlito / Arimo / LiberationSans) or return (None, None)."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    search_dirs = [
        os.environ.get('PDFEDITOR_FONTS_CACHE_DIR') or '',
        os.path.join(base_dir, 'fonts_cache'),
        os.path.join(base_dir, 'fonts'),
        '/usr/share/fonts/truetype/crosextra',
        '/usr/share/fonts/truetype/liberation',
        '/usr/share/fonts/truetype/dejavu',
        'C:\\Windows\\Fonts',
    ]
    pairs = [
        ('Carlito-Regular.ttf', 'Carlito-Bold.ttf'),
        ('LiberationSans-Regular.ttf', 'LiberationSans-Bold.ttf'),
        ('Arimo-Regular.ttf', 'Arimo-Bold.ttf'),
        ('arial.ttf', 'arialbd.ttf'),
        ('calibri.ttf', 'calibrib.ttf'),
    ]
    for reg_n, bold_n in pairs:
        reg_p = None
        bold_p = None
        for d in search_dirs:
            if not d or not os.path.isdir(d):
                continue
            cand_r = os.path.join(d, reg_n)
            cand_b = os.path.join(d, bold_n)
            if not reg_p and os.path.isfile(cand_r):
                reg_p = cand_r
            if not bold_p and os.path.isfile(cand_b):
                bold_p = cand_b
        if reg_p:
            return reg_p, (bold_p or reg_p)
    return None, None


def _reconstruct_image_as_editable_pdf_page(
    out_doc: fitz.Document,
    pil_img: Image.Image,
    fit_a4: bool,
    doc_bg_rgb: tuple,
    language: str,
    ocr_engine: str,
    ocr_exe: str,
    tmpdir: str,
    page_tag: str,
):
    """
    Item #15: Reconstruct a scanned image into a clean, 100% editable native PDF page:
      - Painted with the existing open PDF's exact page background color (never the scan's gray/yellow paper!)
      - Editable native vector text (render_mode=0) with estimated font size, bold weight, ink color & alignment
      - Detected ruled tables reconstructed as crisp native vector tables + Interactive Table Editor metadata
      - Non-text visual graphics, logos & handwritten signatures extracted as clean transparent-background PNG cutouts
    """
    def _run_ocr_pass(im_in, tag):
        ocr_im = _prepare_ocr_contrast_image(im_in)
        png_p = os.path.join(tmpdir, f"{tag}.png")
        ocr_im.save(png_p, format="PNG")
        if ocr_engine == "tesseract":
            return _run_tesseract_words(ocr_exe, png_p, language)
        return _run_windows_ocr_words(ocr_exe, png_p, language)

    page_text, words = _run_ocr_pass(pil_img, f"{page_tag}_0")
    if len(words) < 8:
        best_rot = 0
        best_txt, best_words = page_text, words
        for rot_deg in (90, 270, 180):
            try:
                c_txt, c_words = _run_ocr_pass(pil_img.rotate(rot_deg, expand=True), f"{page_tag}_r{rot_deg}")
                if len(c_words) > len(best_words):
                    best_rot, best_txt, best_words = rot_deg, c_txt, c_words
                    if len(best_words) >= 25:
                        break
            except Exception:
                continue
        if best_rot != 0 and len(best_words) >= max(4, len(words) + 4):
            pil_img = pil_img.rotate(best_rot, expand=True)
            page_text, words = best_txt, best_words

    iw, ih = pil_img.size
    if fit_a4:
        pw, ph = (595.28, 841.89) if ih >= iw else (841.89, 595.28)
        margin = 24.0
        scale = min((pw - 2.0 * margin) / max(1, iw), (ph - 2.0 * margin) / max(1, ih))
        off_x = (pw - iw * scale) * 0.5
        off_y = (ph - ih * scale) * 0.5
    else:
        pw = max(144.0, min(841.89, iw * 72.0 / 150.0))
        ph = pw * (ih / float(max(1, iw)))
        scale = pw / float(max(1, iw))
        off_x = 0.0
        off_y = 0.0

    page = out_doc.new_page(width=pw, height=ph)

    # 1. Paint exact document page background color
    r_bg, g_bg, b_bg = [max(0.0, min(1.0, float(v))) for v in doc_bg_rgb]
    bg_stream = (
        f"/PDFEditorBg BMC\nq\n{r_bg:.4f} {g_bg:.4f} {b_bg:.4f} rg\n"
        f"0 0 {pw:.2f} {ph:.2f} re f\nQ\nEMC\n"
    ).encode("ascii")
    bg_xref = out_doc.get_new_xref()
    out_doc.update_object(bg_xref, "<<>>")
    out_doc.update_stream(bg_xref, bg_stream)
    out_doc.xref_set_key(page.xref, "Contents", f"[{bg_xref} 0 R]")

    rgb_arr = np.array(pil_img.convert("RGB"), dtype=np.uint8) if np is not None else None
    gray_arr = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY) if (rgb_arr is not None and cv2 is not None) else None

    # Estimate scan paper background RGB from bright 75th-percentile pixels
    if rgb_arr is not None:
        flat_rgb = rgb_arr.reshape(-1, 3)
        luma = flat_rgb.mean(axis=1)
        bright = flat_rgb[luma >= np.percentile(luma, 65)]
        paper_rgb = np.median(bright, axis=0) if bright.size else np.array([245.0, 245.0, 245.0])
        paper_luma = float(np.mean(paper_rgb))
    else:
        paper_rgb = np.array([245.0, 245.0, 245.0]) if np is not None else None
        paper_luma = 245.0

    # Prepare crisp vector fonts
    reg_fp, bold_fp = _find_clean_sans_font_pair()
    fn_reg, fobj_reg = "helv", fitz.Font("helv")
    fn_bold, fobj_bold = "hebo", fitz.Font("hebo")
    if reg_fp:
        try:
            page.insert_font(fontname="rec_reg", fontfile=reg_fp, set_simple=False)
            fn_reg, fobj_reg = "rec_reg", fitz.Font(fontfile=reg_fp)
        except Exception:
            pass
    if bold_fp:
        try:
            page.insert_font(fontname="rec_bold", fontfile=bold_fp, set_simple=False)
            fn_bold, fobj_bold = "rec_bold", fitz.Font(fontfile=bold_fp)
        except Exception:
            pass

    fn_deva, fobj_deva = None, None
    has_non_latin = any(any(ord(ch) > 255 for ch in str(w.get("text") or "")) for w in words)
    if has_non_latin:
        deva_p = _find_devanagari_font_file()
        if deva_p:
            try:
                page.insert_font(fontname="rec_deva", fontfile=deva_p, set_simple=False)
                fn_deva, fobj_deva = "rec_deva", fitz.Font(fontfile=deva_p)
            except Exception:
                pass

    def _px_to_pt(px, py):
        return (off_x + float(px) * scale, off_y + float(py) * scale)

    def _sample_ink_color_and_bold(px0, py0, px1, py1, h_pt):
        default_col = (0.07, 0.09, 0.14)
        if rgb_arr is None or gray_arr is None:
            return default_col, (h_pt >= 16.0)
        x0 = max(0, min(iw - 1, int(px0)))
        y0 = max(0, min(ih - 1, int(py0)))
        x1 = max(x0 + 1, min(iw, int(math.ceil(px1))))
        y1 = max(y0 + 1, min(ih, int(math.ceil(py1))))
        patch_rgb = rgb_arr[y0:y1, x0:x1]
        patch_gray = gray_arr[y0:y1, x0:x1]
        if patch_rgb.size == 0:
            return default_col, (h_pt >= 16.0)
        # Ink pixels: darker or more saturated than local paper background
        dist = np.linalg.norm(patch_rgb.astype(np.float32) - paper_rgb.astype(np.float32), axis=2)
        ink_mask = (dist > 38.0) | (patch_gray < max(40.0, paper_luma - 45.0))
        ink_pixels = patch_rgb[ink_mask]
        if ink_pixels.shape[0] >= 4:
            # 25th percentile darkest ink avoids anti-aliased edge washout
            c25 = np.percentile(ink_pixels, 25, axis=0)
            r_c, g_c, b_c = float(c25[0]), float(c25[1]), float(c25[2])
            # Snap near-neutral dark gray/charcoal ink to crisp readable dark
            chroma = max(r_c, g_c, b_c) - min(r_c, g_c, b_c)
            if chroma < 24.0 and max(r_c, g_c, b_c) < 110.0:
                col_out = (0.06, 0.08, 0.12)
            else:
                col_out = (r_c / 255.0, g_c / 255.0, b_c / 255.0)
        else:
            col_out = default_col

        # Boldness via stroke thickness proxy (distance transform on ink mask)
        is_bold = False
        try:
            ink_u8 = (ink_mask.astype(np.uint8) * 255)
            if cv2 is not None and int(np.count_nonzero(ink_u8)) >= 10:
                dt = cv2.distanceTransform(ink_u8, cv2.DIST_L2, 3)
                nz = dt[dt > 0]
                if nz.size > 0:
                    stroke_ratio = float(np.percentile(nz, 80)) / max(8.0, float(y1 - y0))
                    if stroke_ratio >= 0.095:
                        is_bold = True
        except Exception:
            pass
        return col_out, is_bold

    def _est_word_em(txt_s, h_pt):
        has_asc = bool(re.search(r'[A-Z0-9bdfhklt!@#$%^&*()\[\]{}|/\\?]', txt_s))
        has_desc = bool(re.search(r'[gjpqy,;()_]', txt_s))
        ratio = 0.90 if (has_asc and has_desc) else (0.72 if (has_asc or has_desc) else 0.54)
        return max(6.5, min(54.0, h_pt / ratio)), has_desc

    # Enrich OCR words with PDF coordinates and consumed flag
    word_objs = []
    for wi, w in enumerate(words):
        txt = str(w.get("text") or "").strip()
        if not txt:
            continue
        px, py = float(w.get("x", 0.0)), float(w.get("y", 0.0))
        pw_px, ph_px = max(2.0, float(w.get("w", 8.0))), max(4.0, float(w.get("h", 10.0)))
        x0, y0 = _px_to_pt(px, py)
        x1, y1 = _px_to_pt(px + pw_px, py + ph_px)
        em_est, has_desc = _est_word_em(txt, max(4.0, y1 - y0))
        word_objs.append({
            "idx": wi, "text": txt,
            "px0": px, "py0": py, "px1": px + pw_px, "py1": py + ph_px,
            "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "cx": (x0 + x1) * 0.5, "cy": (y0 + y1) * 0.5,
            "h_pt": max(4.0, y1 - y0), "em_est": em_est, "has_desc": has_desc,
            "used": False,
        })

    # 2. DETECT & RECONSTRUCT EDITABLE VECTOR TABLES (OpenCV Grid Detection)
    reconstructed_tables = []
    table_px_boxes = []
    if gray_arr is not None and cv2 is not None:
        try:
            blur_g = cv2.GaussianBlur(gray_arr, (3, 3), 0)
            bw = cv2.adaptiveThreshold(blur_g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 11)
            hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(36, iw // 16), 1))
            vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(32, ih // 18)))
            h_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
            v_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)
            grid = cv2.dilate(cv2.bitwise_or(h_lines, v_lines), cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)), iterations=1)
            contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

            def _line_positions(proj_1d, min_len_px, cluster_gap=10):
                idxs = np.where(proj_1d >= min_len_px)[0]
                if idxs.size == 0:
                    return []
                pos = []
                grp = [int(idxs[0])]
                for v in idxs[1:]:
                    if int(v) - grp[-1] <= cluster_gap:
                        grp.append(int(v))
                    else:
                        pos.append(float(sum(grp)) / len(grp))
                        grp = [int(v)]
                pos.append(float(sum(grp)) / len(grp))
                return pos

            for cnt in contours:
                tx, ty, tw_px, th_px = cv2.boundingRect(cnt)
                if tw_px < iw * 0.24 or th_px < ih * 0.06:
                    continue
                sub_h = h_lines[ty:ty + th_px, tx:tx + tw_px]
                sub_v = v_lines[ty:ty + th_px, tx:tx + tw_px]
                row_ys_rel = _line_positions(sub_h.sum(axis=1) / 255.0, max(24, tw_px * 0.30), cluster_gap=max(8, int(ih * 0.007)))
                col_xs_rel = _line_positions(sub_v.sum(axis=0) / 255.0, max(20, th_px * 0.25), cluster_gap=max(8, int(iw * 0.008)))

                # Include outer boundaries cleanly if close lines were slightly broken
                if len(row_ys_rel) >= 2:
                    if row_ys_rel[0] > 14:
                        row_ys_rel.insert(0, 0.0)
                    if (th_px - row_ys_rel[-1]) > 14:
                        row_ys_rel.append(float(th_px))
                if len(col_xs_rel) >= 2:
                    if col_xs_rel[0] > 14:
                        col_xs_rel.insert(0, 0.0)
                    if (tw_px - col_xs_rel[-1]) > 14:
                        col_xs_rel.append(float(tw_px))

                # Also handle horizontal-only ruled bills
                if len(row_ys_rel) < 3 or len(col_xs_rel) < 2:
                    continue
                n_r = len(row_ys_rel) - 1
                n_c = len(col_xs_rel) - 1
                if n_r < 2 or n_c < 2 or n_r > 80 or n_c > 20:
                    continue

                # Check that at least 2 OCR words actually live inside this table box
                tbl_words = [
                    w for w in word_objs
                    if not w["used"]
                    and (tx - 6) <= ((w["px0"] + w["px1"]) * 0.5) <= (tx + tw_px + 6)
                    and (ty - 6) <= ((w["py0"] + w["py1"]) * 0.5) <= (ty + th_px + 6)
                ]
                if len(tbl_words) < 2:
                    continue

                table_px_boxes.append((tx, ty, tx + tw_px, ty + th_px))
                row_ys_abs = [ty + y for y in row_ys_rel]
                col_xs_abs = [tx + x for x in col_xs_rel]
                row_ys_pt = [_px_to_pt(0, y)[1] for y in row_ys_abs]
                col_xs_pt = [_px_to_pt(x, 0)[0] for x in col_xs_abs]

                # Assign words to grid cells
                grid_cells = [[[] for _ in range(n_c)] for _ in range(n_r)]
                for w in tbl_words:
                    wcx = (w["px0"] + w["px1"]) * 0.5
                    wcy = (w["py0"] + w["py1"]) * 0.5
                    r_hit = min(range(n_r), key=lambda r: 0.0 if row_ys_abs[r] <= wcy <= row_ys_abs[r + 1] else min(abs(wcy - row_ys_abs[r]), abs(wcy - row_ys_abs[r + 1])))
                    c_hit = min(range(n_c), key=lambda c: 0.0 if col_xs_abs[c] <= wcx <= col_xs_abs[c + 1] else min(abs(wcx - col_xs_abs[c]), abs(wcx - col_xs_abs[c + 1])))
                    grid_cells[r_hit][c_hit].append(w)
                    w["used"] = True

                # Draw crisp native vector table directly onto the PDF page + build
                shape = page.new_shape()
                border_col = (0.28, 0.34, 0.42)
                header_fill_hex = None
                meta_cols = []
                meta_rows = []
                for rr in range(n_r):
                    row_cells_meta = []
                    for cc in range(n_c):
                        cr = fitz.Rect(col_xs_pt[cc], row_ys_pt[rr], col_xs_pt[cc + 1], row_ys_pt[rr + 1])
                        # Detect genuinely tinted header/cell fill distinct from scan paper
                        cell_fill = None
                        if rgb_arr is not None:
                            cy0, cy1 = max(0, int(row_ys_abs[rr] + 3)), min(ih, int(row_ys_abs[rr + 1] - 3))
                            cx0, cx1 = max(0, int(col_xs_abs[cc] + 3)), min(iw, int(col_xs_abs[cc + 1] - 3))
                            if cy1 > cy0 + 2 and cx1 > cx0 + 2:
                                patch = rgb_arr[cy0:cy1, cx0:cx1].reshape(-1, 3)
                                p_luma = patch.mean(axis=1)
                                bg_p = patch[p_luma >= np.percentile(p_luma, 55)]
                                if bg_p.size:
                                    c_med = np.median(bg_p, axis=0)
                                    if float(np.linalg.norm(c_med - paper_rgb)) > 26.0 and float(np.mean(c_med)) > 90.0:
                                        cell_fill = (float(c_med[0]) / 255.0, float(c_med[1]) / 255.0, float(c_med[2]) / 255.0)
                                        if rr == 0 and not header_fill_hex:
                                            header_fill_hex = "#" + _rgb_tuple_to_hex6(cell_fill)
                        shape.draw_rect(cr)
                        shape.finish(color=border_col, fill=cell_fill, width=0.75)

                        c_words = sorted(grid_cells[rr][cc], key=lambda x: (round(x["cy"] / max(4.0, x["h_pt"] * 0.6)), x["x0"]))
                        c_txt = " ".join(w["text"] for w in c_words).strip()
                        fs_c = 9.5
                        c_col = (0.06, 0.08, 0.12)
                        c_bold = (rr == 0)
                        if c_words:
                            ems = sorted(w["em_est"] for w in c_words)
                            fs_c = max(7.0, min(18.0, ems[len(ems) // 2]))
                            c_col, est_b = _sample_ink_color_and_bold(
                                min(w["px0"] for w in c_words), min(w["py0"] for w in c_words),
                                max(w["px1"] for w in c_words), max(w["py1"] for w in c_words), fs_c
                            )
                            c_bold = c_bold or est_b

                        if c_txt:
                            use_fn = fn_deva if (any(ord(ch) > 255 for ch in c_txt) and fn_deva) else (fn_bold if c_bold else fn_reg)
                            pad_r = fitz.Rect(cr.x0 + 3.0, cr.y0 + 2.0, max(cr.x0 + 8.0, cr.x1 - 3.0), max(cr.y0 + 8.0, cr.y1 - 2.0))
                            # Shrink fontsize gently only if cell text overflows cell box
                            cur_fs = fs_c
                            while cur_fs >= 6.5:
                                rem = page.insert_textbox(pad_r, c_txt, fontsize=cur_fs, fontname=use_fn, color=c_col, align=0)
                                if rem >= 0:
                                    break
                                cur_fs -= 1.0

                        if rr == 0:
                            meta_cols.append({
                                "index": cc,
                                "width": round(float(cr.width), 2),
                                "header": c_txt or f"Column {cc + 1}",
                            })
                        else:
                            row_cells_meta.append({
                                "colIndex": cc,
                                "runs": [{
                                    "text": c_txt,
                                    "color": "#" + (_rgb_tuple_to_hex6(c_col) or "000000"),
                                    "isBold": bool(c_bold),
                                }],
                                "fontSize": round(fs_c, 1),
                                "align": "left",
                            })
                    if rr > 0:
                        meta_rows.append({"cells": row_cells_meta})

                shape.commit(overlay=True)
                t_x0, t_y0 = col_xs_pt[0], row_ys_pt[0]
                t_w = max(20.0, col_xs_pt[-1] - col_xs_pt[0])
                t_h = max(20.0, row_ys_pt[-1] - row_ys_pt[0])
                reconstructed_tables.append({
                    "bounds": {"x0": round(t_x0, 2), "y0": round(t_y0, 2), "w": round(t_w, 2), "h": round(t_h, 2)},
                    "columns": meta_cols,
                    "rows": meta_rows if meta_rows else [{"cells": [{"colIndex": c, "runs": [{"text": "", "color": "#000000"}], "fontSize": 10, "align": "left"} for c in range(n_c)]}],
                    "borderWidth": 0.75,
                    "borderStyle": "solid",
                    "borderColor": "#475569",
                    "innerBorderStyle": "solid",
                    "innerBorderColor": "#64748b",
                    "cellFill": None,
                    "headerFill": header_fill_hex,
                    "headerHeight": round(float(row_ys_pt[1] - row_ys_pt[0]), 2),
                })
        except Exception as exc_tbl:
            LOGGER.debug("Insert-as-Text table reconstruction notice: %s", exc_tbl)

    # 3. EXTRACT NON-TEXT GRAPHICS, LOGOS & SIGNATURES
    graphics_count = 0
    if rgb_arr is not None and cv2 is not None:
        try:
            mask_used = np.zeros((ih, iw), dtype=np.uint8)
            for w in word_objs:
                pad = 6
                cv2.rectangle(
                    mask_used,
                    (max(0, int(w["px0"] - pad)), max(0, int(w["py0"] - pad))),
                    (min(iw - 1, int(w["px1"] + pad)), min(ih - 1, int(w["py1"] + pad))),
                    255,
                    -1,
                )
            for (tx0, ty0, tx1, ty1) in table_px_boxes:
                cv2.rectangle(mask_used, (max(0, int(tx0 - 4)), max(0, int(ty0 - 4))), (min(iw - 1, int(tx1 + 4)), min(ih - 1, int(ty1 + 4))), 255, -1)

            dist_bg = np.linalg.norm(rgb_arr.astype(np.float32) - paper_rgb.astype(np.float32), axis=2)
            gfx_ink = ((dist_bg > 34.0) & (mask_used == 0)).astype(np.uint8) * 255
            # Exclude 1.5% extreme outer border noise
            b_m = max(4, int(min(iw, ih) * 0.015))
            gfx_ink[:b_m, :] = 0
            gfx_ink[-b_m:, :] = 0
            gfx_ink[:, :b_m] = 0
            gfx_ink[:, -b_m:] = 0

            closed = cv2.morphologyEx(gfx_ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (16, 16)))
            g_cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in g_cnts:
                gx, gy, gw_px, gh_px = cv2.boundingRect(cnt)
                if gw_px < 26 or gh_px < 18:
                    continue
                if (gw_px * gh_px) > 0.38 * iw * ih:
                    continue
                aspect = max(gw_px, gh_px) / float(max(1, min(gw_px, gh_px)))
                if aspect > 14.0:
                    continue
                roi_ink = gfx_ink[gy:gy + gh_px, gx:gx + gw_px]
                ink_ratio = float(np.count_nonzero(roi_ink)) / float(max(1, gw_px * gh_px))
                if ink_ratio < 0.025 or ink_ratio > 0.96:
                    continue

                # Build clean RGBA cutout with transparent paper background so it
                crop_rgb = rgb_arr[gy:gy + gh_px, gx:gx + gw_px]
                crop_dist = np.linalg.norm(crop_rgb.astype(np.float32) - paper_rgb.astype(np.float32), axis=2)
                alpha_f = np.clip((crop_dist - 24.0) / 34.0, 0.0, 1.0)
                # Keep interior opaque pixels inside colorful solid logos/photos
                alpha_u8 = (alpha_f * 255.0).astype(np.uint8)
                rgba = np.dstack([crop_rgb, alpha_u8])
                cut_im = Image.fromarray(rgba, mode="RGBA")
                buf_g = io.BytesIO()
                cut_im.save(buf_g, format="PNG", optimize=True)
                rx0, ry0 = _px_to_pt(gx, gy)
                rx1, ry1 = _px_to_pt(gx + gw_px, gy + gh_px)
                page.insert_image(fitz.Rect(rx0, ry0, rx1, ry1), stream=buf_g.getvalue(), overlay=True)
                graphics_count += 1
        except Exception as exc_gfx:
            LOGGER.debug("Insert-as-Text graphics cutout notice: %s", exc_gfx)

    # 4. RECONSTRUCT EDITABLE NATIVE VECTOR TEXT
    free_words = [w for w in word_objs if not w["used"]]
    free_words.sort(key=lambda w: (w["cy"], w["x0"]))
    vis_lines = []
    for w in free_words:
        placed = False
        for ln in vis_lines:
            if abs(w["cy"] - ln["yc"]) <= max(5.0, min(ln["avg_h"], w["h_pt"]) * 0.65):
                ln["words"].append(w)
                n_w = len(ln["words"])
                ln["yc"] = sum(it["cy"] for it in ln["words"]) / n_w
                ln["avg_h"] = sum(it["h_pt"] for it in ln["words"]) / n_w
                placed = True
                break
        if not placed:
            vis_lines.append({"yc": w["cy"], "avg_h": w["h_pt"], "words": [w]})

    words_written = 0
    for ln in vis_lines:
        ws = sorted(ln["words"], key=lambda it: it["x0"])
        if not ws:
            continue
        ems = sorted(it["em_est"] for it in ws)
        line_em = ems[len(ems) // 2]

        # Split visual line into coherent phrases across large column/tab
        phrases = [[ws[0]]]
        for w in ws[1:]:
            prev_w = phrases[-1][-1]
            gap_pt = w["x0"] - prev_w["x1"]
            if gap_pt > max(18.0, line_em * 1.55):
                phrases.append([w])
            else:
                phrases[-1].append(w)

        for ph_words in phrases:
            txt = " ".join(w["text"] for w in ph_words).strip()
            if not txt:
                continue
            p_x0 = ph_words[0]["x0"]
            p_x1 = ph_words[-1]["x1"]
            p_y0 = min(w["y0"] for w in ph_words)
            p_y1 = max(w["y1"] for w in ph_words)
            p_box_w = max(8.0, p_x1 - p_x0)
            ph_ems = sorted(w["em_est"] for w in ph_words)
            ph_em = ph_ems[len(ph_ems) // 2]
            fs = line_em if abs(ph_em - line_em) / max(1.0, line_em) <= 0.25 else ph_em

            ink_col, is_bold = _sample_ink_color_and_bold(
                min(w["px0"] for w in ph_words),
                min(w["py0"] for w in ph_words),
                max(w["px1"] for w in ph_words),
                max(w["py1"] for w in ph_words),
                fs,
            )
            needs_uni = any(ord(ch) > 255 for ch in txt)
            if needs_uni and fn_deva and fobj_deva is not None:
                use_fn, use_fobj = fn_deva, fobj_deva
            elif is_bold:
                use_fn, use_fobj = fn_bold, fobj_bold
            else:
                use_fn, use_fobj = fn_reg, fobj_reg

            # Keep rendered width neatly inside measured phrase width without
            try:
                tw_meas = float(use_fobj.text_length(txt, fontsize=fs))
            except Exception:
                tw_meas = len(txt) * fs * 0.52
            if tw_meas > p_box_w * 1.25 and tw_meas > 1.0:
                fs = max(6.0, fs * min(1.0, (p_box_w * 1.15) / tw_meas))

            # Center single-phrase heading lines nicely if visually centered on
            draw_x = p_x0
            if len(phrases) == 1 and p_x0 > 45.0 and abs(((p_x0 + p_x1) * 0.5) - (pw * 0.5)) <= 18.0:
                try:
                    tw_final = float(use_fobj.text_length(txt, fontsize=fs))
                    draw_x = max(16.0, (pw - tw_final) * 0.5)
                except Exception:
                    draw_x = p_x0

            has_desc = any(w["has_desc"] for w in ph_words)
            base_y = p_y1 - (fs * 0.20 if has_desc else fs * 0.08)
            base_y = max(fs + 2.0, min(ph - 4.0, base_y))
            try:
                page.insert_text(fitz.Point(draw_x, base_y), txt, fontsize=fs, fontname=use_fn, color=ink_col, render_mode=0)
                words_written += len(ph_words)
            except Exception as ex_ins:
                LOGGER.debug("Insert-as-Text phrase fallback: %s", ex_ins)

    total_words_out = words_written + sum(1 for w in word_objs if w["used"])
    return {
        "wordsRecognized": total_words_out,
        "tablesReconstructed": reconstructed_tables,
        "graphicsExtracted": graphics_count,
        "extractedText": page_text,
    }


def images_to_pdf(
    images_list: list,
    fit_a4: bool = True,
    existing_pdf_bytes: bytes = None,
    insert_mode: str = 'new',
    target_page_index: int = 0,
    auto_deskew: bool = True,
    run_ocr: bool = False,
    insert_as_text: bool = False,
    language: str = 'eng',
    password=None,
):
    """
    Converts one or more images into crisp, border-free, straightened PDF page(s).
    - Supports inserting/replacing directly into an existing open PDF (replace_current / insert_after / append)
      OR creating a standalone PDF ('new').
    - Supports Smart Auto-Deskew + brown desk border removal + multi-document single-page packing.
    - Supports BOTH invisible searchable OCR overlay (run_ocr=True) AND full editable native PDF
      reconstruction (insert_as_text=True: editable vector text + editable vector tables + transparent
      graphics/signatures matched to the existing open PDF's page background color!).
    """
    if not images_list:
        return {'success': False, 'error': 'Please provide at least one image.'}

    img_doc = fitz.open()
    total_docs_detected = 0
    deskewed_imgs = 0
    reconstructed_tables_all = []  # [{'pageOffset': int, 'tableData': dict}]
    try:
        pages_added = 0
        # When insert_as_text is requested, verify OCR engine & sample open
        use_text_recon = bool(insert_as_text)
        ocr_ok, ocr_engine, ocr_exe = _detect_ocr_capability() if (use_text_recon or run_ocr) else (False, None, None)
        if use_text_recon and not ocr_ok:
            return {'success': False, 'error': 'Offline OCR engine is required for Insert as Text mode.'}

        doc_bg_rgb = (
            _sample_existing_pdf_bg_rgb(existing_pdf_bytes, target_page_index, password=password)
            if (use_text_recon and existing_pdf_bytes)
            else (1.0, 1.0, 1.0)
        )

        recon_words_total = 0
        recon_graphics_total = 0
        recon_texts = []

        with tempfile.TemporaryDirectory(prefix="pdfeditor_img2txt_") as tmpdir:
            for item_idx, item in enumerate(images_list):
                raw_b64 = item.get('dataBase64') if isinstance(item, dict) else str(item)
                img_bytes = _decode_b64_bytes(raw_b64)
                if not img_bytes:
                    continue
                with Image.open(io.BytesIO(img_bytes)) as im:
                    im = ImageOps.exif_transpose(im)
                    im = im.convert('RGB')

                    # Cap huge smartphone originals cleanly at 2800px max edge for fast
                    max_side = max(im.width, im.height)
                    if max_side > 2800:
                        sc = 2800.0 / float(max_side)
                        im = im.resize((int(round(im.width * sc)), int(round(im.height * sc))), Image.LANCZOS)

                    if auto_deskew:
                        im, ang, did_w, docs_found = _deskew_pil_image(im, clean_lighting=True, return_doc_count=True)
                        total_docs_detected += docs_found
                        if did_w or abs(ang) >= 0.25:
                            deskewed_imgs += 1
                    else:
                        total_docs_detected += 1

                    if use_text_recon:
                        rec = _reconstruct_image_as_editable_pdf_page(
                            out_doc=img_doc,
                            pil_img=im,
                            fit_a4=fit_a4,
                            doc_bg_rgb=doc_bg_rgb,
                            language=language,
                            ocr_engine=ocr_engine,
                            ocr_exe=ocr_exe,
                            tmpdir=tmpdir,
                            page_tag=f"img_{item_idx}",
                        )
                        recon_words_total += int(rec.get("wordsRecognized", 0))
                        recon_graphics_total += int(rec.get("graphicsExtracted", 0))
                        if rec.get("extractedText"):
                            recon_texts.append(rec["extractedText"])
                        for t_meta in (rec.get("tablesReconstructed") or []):
                            reconstructed_tables_all.append({"pageOffset": pages_added, "tableData": t_meta})
                        pages_added += 1
                        continue

                    iw, ih = im.size
                    norm_buf = io.BytesIO()
                    im.save(norm_buf, format='JPEG', quality=93)
                    norm_bytes = norm_buf.getvalue()

                if fit_a4:
                    pw, ph = (595.28, 841.89) if ih >= iw else (841.89, 595.28)
                    margin = 10.0 if auto_deskew else 18.0
                    avail_w = pw - 2 * margin
                    avail_h = ph - 2 * margin
                    scale = min(avail_w / max(1, iw), avail_h / max(1, ih))
                    dw = iw * scale
                    dh = ih * scale
                    x0 = (pw - dw) / 2.0
                    y0 = (ph - dh) / 2.0
                    page = img_doc.new_page(width=pw, height=ph)
                    page.insert_image(fitz.Rect(x0, y0, x0 + dw, y0 + dh), stream=norm_bytes)
                else:
                    pw = max(72.0, min(841.89, iw * 72.0 / 150.0))
                    ph = pw * (ih / float(max(1, iw)))
                    page = img_doc.new_page(width=pw, height=ph)
                    page.insert_image(page.rect, stream=norm_bytes)
                pages_added += 1

        if pages_added == 0:
            return {'success': False, 'error': 'No valid images could be decoded.'}

        ocr_meta = {
            'ocrRan': False,
            'insertAsText': use_text_recon,
            'wordsRecognized': 0,
            'tablesDetected': 0,
            'signaturesDetected': 0,
            'graphicsDetected': 0,
            'extractedText': '',
            'summaryText': '',
            'reconstructedTables': reconstructed_tables_all,
        }
        img_pdf_bytes = _save_pdf_bytes(img_doc, garbage=3)

        if use_text_recon:
            parts = [f"Editable Text ({recon_words_total} words)"]
            if reconstructed_tables_all:
                parts.append(f"{len(reconstructed_tables_all)} editable table(s)")
            if recon_graphics_total:
                parts.append(f"{recon_graphics_total} graphic/signature cutout(s)")
            ocr_meta.update({
                'ocrRan': True,
                'ocrEngine': ocr_engine or '',
                'wordsRecognized': recon_words_total,
                'tablesDetected': len(reconstructed_tables_all),
                'graphicsDetected': recon_graphics_total,
                'extractedText': "\n\n".join(recon_texts),
                'summaryText': " • ".join(parts),
            })
        elif run_ocr and ocr_ok:
            ocr_res = ocr_pdf(img_pdf_bytes, page_range='all', language=language, auto_deskew=False)
            if ocr_res.get('success') and ocr_res.get('updatedPdfBase64'):
                img_pdf_bytes = _decode_b64_bytes(ocr_res['updatedPdfBase64'])
                ocr_parts = [f"{total_docs_detected} doc(s)", f"{ocr_res.get('wordsRecognized', 0)} words"]
                if ocr_res.get('tablesDetected'):
                    ocr_parts.append(f"{ocr_res['tablesDetected']} table(s)")
                if ocr_res.get('signaturesDetected'):
                    ocr_parts.append(f"{ocr_res['signaturesDetected']} signature/note(s)")
                if ocr_res.get('graphicsDetected'):
                    ocr_parts.append(f"{ocr_res['graphicsDetected']} graphic/barcode(s)")
                ocr_meta.update({
                    'ocrRan': True,
                    'ocrEngine': ocr_res.get('ocrEngine', ''),
                    'wordsRecognized': ocr_res.get('wordsRecognized', 0),
                    'tablesDetected': ocr_res.get('tablesDetected', 0),
                    'signaturesDetected': ocr_res.get('signaturesDetected', 0),
                    'graphicsDetected': ocr_res.get('graphicsDetected', 0),
                    'extractedText': ocr_res.get('extractedText', ''),
                    'summaryText': " • ".join(ocr_parts),
                })

        # Merge into existing open PDF if requested, preserving ALL existing
        merged_into_existing = False
        inserted_at_index = 0
        final_page_count = pages_added

        if existing_pdf_bytes and insert_mode in ('replace_current', 'insert_after', 'append'):
            base_doc = _open_pdf_bytes(existing_pdf_bytes, password)
            src_img_doc = fitz.open(stream=img_pdf_bytes, filetype="pdf")
            try:
                base_len = len(base_doc)
                t_idx = max(0, min(base_len - 1, int(target_page_index or 0))) if base_len > 0 else 0
                if insert_mode == 'replace_current' and base_len > 0:
                    # Insert right after t_idx, then delete the replaced empty/target page
                    base_doc.insert_pdf(src_img_doc, start_at=t_idx + 1)
                    base_doc.delete_page(t_idx)
                    inserted_at_index = t_idx
                elif insert_mode == 'insert_after' and base_len > 0:
                    base_doc.insert_pdf(src_img_doc, start_at=t_idx + 1)
                    inserted_at_index = t_idx + 1
                else:
                    base_doc.insert_pdf(src_img_doc)
                    inserted_at_index = base_len
                final_page_count = len(base_doc)
                final_bytes = _save_pdf_bytes(base_doc, garbage=3)
                merged_into_existing = True
            finally:
                src_img_doc.close()
                base_doc.close()
        else:
            final_bytes = img_pdf_bytes

        b64_out = base64.b64encode(final_bytes).decode('ascii')
        return {
            'success': True,
            'pdfBase64': b64_out,
            'updatedPdfBase64': b64_out,
            'pageCount': final_page_count,
            'pagesInserted': pages_added,
            'mergedIntoExisting': merged_into_existing,
            'insertedAtIndex': inserted_at_index,
            'documentsDetected': total_docs_detected,
            'deskewedImages': deskewed_imgs,
            **ocr_meta,
            'filename': 'images_combined.pdf',
        }
    finally:
        img_doc.close()


# FEATURE 7: VISUAL PDF COMPARE (SIDE-BY-SIDE VERSION DIFF)

def _merge_boxes(boxes, pad=2.0):
    if not boxes:
        return []
    merged = []
    for b in boxes:
        x0, y0, x1, y1 = b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad
        placed = False
        for m in merged:
            # Merge adjacent words on same line
            if abs(m[1] - y0) <= 6.0 and abs(m[3] - y1) <= 6.0 and x0 <= m[2] + 8.0 and x1 >= m[0] - 8.0:
                m[0] = min(m[0], x0)
                m[1] = min(m[1], y0)
                m[2] = max(m[2], x1)
                m[3] = max(m[3], y1)
                placed = True
                break
        if not placed:
            merged.append([x0, y0, x1, y1])
    return [[round(v, 2) for v in m] for m in merged]


def _extract_doc_compare_meta(doc) -> dict:
    md = doc.metadata or {}
    total_words = 0
    for pg in doc:
        try:
            total_words += len(pg.get_text("words") or [])
        except Exception:
            pass
    return {
        'pageCount': len(doc),
        'wordCount': total_words,
        'title': str(md.get('title') or '').strip(),
        'author': str(md.get('author') or '').strip(),
        'creator': str(md.get('creator') or '').strip(),
        'creationDate': str(md.get('creationDate') or '').strip(),
        'modDate': str(md.get('modDate') or '').strip(),
    }


def _collect_page_structural_profile(page):
    """Extracts paragraphs, span styles, and non-full-page vector boxes for deep structural & formatting diffs."""
    tdict = page.get_text("dict") or {}
    paragraphs = []
    style_by_text = {}
    for blk in tdict.get("blocks", []):
        if blk.get("type") != 0:
            continue
        lines_txt = []
        for ln in blk.get("lines", []):
            lt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
            if lt:
                lines_txt.append(lt)
            for sp in ln.get("spans", []):
                st = (sp.get("text") or "").strip()
                if len(st) < 3:
                    continue
                key = st.lower()[:40]
                if key not in style_by_text:
                    style_by_text[key] = {
                        'text': st[:80],
                        'font': str(sp.get("font") or ""),
                        'size': round(float(sp.get("size") or 0.0), 1),
                        'flags': int(sp.get("flags") or 0),
                        'color': int(sp.get("color") or 0),
                        'bbox': [round(float(v), 2) for v in (sp.get("bbox") or [0, 0, 0, 0])],
                    }
        full_p = " ".join(lines_txt).strip()
        if full_p:
            paragraphs.append({
                'text': full_p,
                'lineCount': len(lines_txt),
                'bbox': [round(float(v), 2) for v in (blk.get("bbox") or [0, 0, 0, 0])],
            })

    pr = page.rect
    pg_area = max(1.0, float(pr.width * pr.height))
    boxes = []
    for d in (page.get_drawings() or []):
        rr = d.get("rect")
        if not rr:
            continue
        r = fitz.Rect(rr)
        if r.width < 18.0 or r.height < 14.0 or ((r.width * r.height) / pg_area) >= 0.72:
            continue
        boxes.append([round(float(r.x0), 1), round(float(r.y0), 1), round(float(r.x1), 1), round(float(r.y1), 1)])
    return paragraphs, style_by_text, boxes


def compare_pdfs(old_bytes: bytes, new_bytes: bytes, password=None):
    doc_old = _open_pdf_bytes(old_bytes, password)
    doc_new = _open_pdf_bytes(new_bytes, password)
    try:
        old_meta = _extract_doc_compare_meta(doc_old)
        new_meta = _extract_doc_compare_meta(doc_new)
        max_pages = max(len(doc_old), len(doc_new))
        pages_out = []
        changes_summary = []
        change_id = 1
        words_modified_count = 0

        for p_idx in range(max_pages):
            has_old = p_idx < len(doc_old)
            has_new = p_idx < len(doc_new)
            old_img_b64 = None
            new_img_b64 = None
            old_w, old_h = 595.0, 842.0
            new_w, new_h = 595.0, 842.0
            old_boxes = []
            new_boxes = []
            visual_boxes = []

            if has_old:
                po = doc_old[p_idx]
                old_w, old_h = float(po.rect.width), float(po.rect.height)
                pix_o = po.get_pixmap(dpi=100, alpha=False)
                old_img_b64 = "data:image/png;base64," + base64.b64encode(pix_o.tobytes("png")).decode('ascii')
            if has_new:
                pn = doc_new[p_idx]
                new_w, new_h = float(pn.rect.width), float(pn.rect.height)
                pix_n = pn.get_pixmap(dpi=100, alpha=False)
                new_img_b64 = "data:image/png;base64," + base64.b64encode(pix_n.tobytes("png")).decode('ascii')

            if has_old and not has_new:
                changes_summary.append({
                    'id': change_id, 'pageIndex': p_idx, 'kind': 'deleted', 'category': 'page',
                    'oldText': f'Entire Page {p_idx + 1} removed', 'newText': '',
                    'oldRect': [0, 0, old_w, old_h], 'newRect': None
                })
                old_boxes.append([4, 4, old_w - 4, old_h - 4])
                change_id += 1
            elif has_new and not has_old:
                changes_summary.append({
                    'id': change_id, 'pageIndex': p_idx, 'kind': 'added', 'category': 'page',
                    'oldText': '', 'newText': f'New Page {p_idx + 1} inserted',
                    'oldRect': None, 'newRect': [0, 0, new_w, new_h]
                })
                new_boxes.append([4, 4, new_w - 4, new_h - 4])
                change_id += 1
            else:
                words_old = doc_old[p_idx].get_text("words") or []
                words_new = doc_new[p_idx].get_text("words") or []
                seq_old = [w[4] for w in words_old]
                seq_new = [w[4] for w in words_new]

                matcher = difflib.SequenceMatcher(None, seq_old, seq_new, autojunk=False)
                for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                    if tag == 'equal':
                        continue
                    o_sub = words_old[i1:i2]
                    n_sub = words_new[j1:j2]
                    words_modified_count += max(len(o_sub), len(n_sub))
                    o_merged = _merge_boxes([(w[0], w[1], w[2], w[3]) for w in o_sub])
                    n_merged = _merge_boxes([(w[0], w[1], w[2], w[3]) for w in n_sub])
                    old_boxes.extend(o_merged)
                    new_boxes.extend(n_merged)

                    old_txt = " ".join(seq_old[i1:i2])[:140]
                    new_txt = " ".join(seq_new[j1:j2])[:140]
                    kind = 'replaced' if tag == 'replace' else ('deleted' if tag == 'delete' else 'added')
                    changes_summary.append({
                        'id': change_id,
                        'pageIndex': p_idx,
                        'kind': kind,
                        'category': 'text',
                        'oldText': old_txt,
                        'newText': new_txt,
                        'oldRect': o_merged[0] if o_merged else None,
                        'newRect': n_merged[0] if n_merged else None,
                    })
                    change_id += 1

                # Structural Paragraph Merge / Split, Typography Formatting & Vector
                o_paras, o_styles, o_vboxes = _collect_page_structural_profile(doc_old[p_idx])
                n_paras, n_styles, n_vboxes = _collect_page_structural_profile(doc_new[p_idx])

                if len(o_paras) != len(n_paras):
                    if len(o_paras) > len(n_paras):
                        merged_rect = n_paras[0]['bbox'] if n_paras else None
                        merged_snip = f"{len(o_paras)} paragraphs -> {len(n_paras)} paragraphs (paragraph merge/reflow detected)"
                        for np_item in n_paras:
                            matched_olds = [op for op in o_paras if len(op['text']) > 25 and op['text'][:28] in np_item['text']]
                            if len(matched_olds) >= 2:
                                merged_rect = np_item['bbox']
                                merged_snip = f"Merged {len(matched_olds)} paragraphs: \"{np_item['text'][:95]}...\""
                                break
                        if merged_rect:
                            visual_boxes.append(merged_rect)
                        changes_summary.append({
                            'id': change_id, 'pageIndex': p_idx, 'kind': 'layout', 'category': 'paragraph_merge',
                            'oldText': f'{len(o_paras)} paragraph block(s) on Page {p_idx + 1}',
                            'newText': merged_snip,
                            'oldRect': o_paras[0]['bbox'] if o_paras else None,
                            'newRect': merged_rect,
                        })
                        change_id += 1
                    else:
                        split_rect = n_paras[-1]['bbox'] if n_paras else None
                        if split_rect:
                            visual_boxes.append(split_rect)
                        changes_summary.append({
                            'id': change_id, 'pageIndex': p_idx, 'kind': 'layout', 'category': 'paragraph_split',
                            'oldText': f'{len(o_paras)} paragraph block(s) on Page {p_idx + 1}',
                            'newText': f'Split/expanded into {len(n_paras)} paragraph block(s)',
                            'oldRect': o_paras[0]['bbox'] if o_paras else None,
                            'newRect': split_rect,
                        })
                        change_id += 1

                fmt_changes = 0
                for key, o_st in o_styles.items():
                    if fmt_changes >= 10:
                        break
                    n_st = n_styles.get(key)
                    if not n_st:
                        continue
                    diffs = []
                    if abs(o_st['size'] - n_st['size']) >= 0.8:
                        diffs.append(f"size {o_st['size']}pt -> {n_st['size']}pt")
                    if o_st['color'] != n_st['color']:
                        diffs.append(f"color #{o_st['color']:06x} -> #{n_st['color']:06x}")
                    if bool(o_st['flags'] & 16) != bool(n_st['flags'] & 16):
                        diffs.append("Bold toggled")
                    if bool(o_st['flags'] & 2) != bool(n_st['flags'] & 2):
                        diffs.append("Italic toggled")
                    dy_pos = abs(o_st['bbox'][1] - n_st['bbox'][1])
                    dx_pos = abs(o_st['bbox'][0] - n_st['bbox'][0])
                    if not diffs and (dy_pos >= 8.0 or dx_pos >= 12.0):
                        diffs.append(f"repositioned (dx={n_st['bbox'][0]-o_st['bbox'][0]:+.0f}pt, dy={n_st['bbox'][1]-o_st['bbox'][1]:+.0f}pt)")
                    if diffs:
                        visual_boxes.append(n_st['bbox'])
                        changes_summary.append({
                            'id': change_id, 'pageIndex': p_idx, 'kind': 'formatting', 'category': 'style',
                            'oldText': f"\"{o_st['text'][:70]}\"",
                            'newText': f"Formatting/position updated: {', '.join(diffs)}",
                            'oldRect': o_st['bbox'],
                            'newRect': n_st['bbox'],
                        })
                        change_id += 1
                        fmt_changes += 1

                if len(o_vboxes) != len(n_vboxes):
                    changes_summary.append({
                        'id': change_id, 'pageIndex': p_idx, 'kind': 'object', 'category': 'vector_box',
                        'oldText': f'{len(o_vboxes)} vector box/shape object(s)',
                        'newText': f'{len(n_vboxes)} vector box/shape object(s) (box/shape layout modified)',
                        'oldRect': o_vboxes[0] if o_vboxes else None,
                        'newRect': n_vboxes[0] if n_vboxes else None,
                    })
                    change_id += 1

                # RGB Visual Pixel Diff
                if np is not None:
                    try:
                        im_o = Image.open(io.BytesIO(doc_old[p_idx].get_pixmap(dpi=72, alpha=False).tobytes("png"))).convert("RGB")
                        im_n = Image.open(io.BytesIO(doc_new[p_idx].get_pixmap(dpi=72, alpha=False).tobytes("png"))).convert("RGB")
                        if im_n.size != im_o.size:
                            im_n = im_n.resize(im_o.size)
                        diff = np.max(np.abs(np.array(im_o, dtype=np.int16) - np.array(im_n, dtype=np.int16)), axis=2)
                        mask = diff > 22
                        if int(mask.sum()) > 100:
                            gh, gw = mask.shape
                            step_y = max(14, gh // 22)
                            step_x = max(14, gw // 18)
                            sx = new_w / float(gw)
                            sy = new_h / float(gh)
                            raw_v = []
                            for y in range(0, gh, step_y):
                                for x in range(0, gw, step_x):
                                    tile = mask[y:y + step_y, x:x + step_x]
                                    if tile.mean() > 0.03:
                                        raw_v.append((x * sx, y * sy, min(gw, x + step_x) * sx, min(gh, y + step_y) * sy))
                            if raw_v:
                                merged_v = _merge_boxes(raw_v, pad=1.0)[:18]
                                visual_boxes.extend(merged_v)
                                has_layout_rec = any(c['pageIndex'] == p_idx and c['kind'] in ('layout', 'formatting', 'object') for c in changes_summary)
                                if not has_layout_rec and not old_boxes and not new_boxes:
                                    changes_summary.append({
                                        'id': change_id,
                                        'pageIndex': p_idx,
                                        'kind': 'visual',
                                        'category': 'visual',
                                        'oldText': 'Visual / graphic layout changed',
                                        'newText': f'{len(merged_v)} visual region(s) differ',
                                        'oldRect': merged_v[0] if merged_v else None,
                                        'newRect': merged_v[0] if merged_v else None,
                                    })
                                    change_id += 1
                    except Exception as exc:
                        LOGGER.debug("Visual pixel diff skipped on page %d: %s", p_idx, exc)

            pages_out.append({
                'pageIndex': p_idx,
                'hasOld': has_old,
                'hasNew': has_new,
                'oldImage': old_img_b64,
                'newImage': new_img_b64,
                'oldWidth': round(old_w, 2),
                'oldHeight': round(old_h, 2),
                'newWidth': round(new_w, 2),
                'newHeight': round(new_h, 2),
                'deletedRects': old_boxes,
                'addedRects': new_boxes,
                'visualRects': visual_boxes[:25],
            })

        return {
            'success': True,
            'totalPages': max_pages,
            'oldPageCount': len(doc_old),
            'newPageCount': len(doc_new),
            'oldMeta': old_meta,
            'newMeta': new_meta,
            'wordsModified': words_modified_count,
            'totalChanges': len(changes_summary),
            'pages': pages_out,
            'changes': changes_summary,
        }
    finally:
        doc_old.close()
        doc_new.close()


# FEATURE 8: BOOKMARKS (TOC) EDITOR & CLICKABLE HYPERLINKS

def _find_toc_page_indices(doc: fitz.Document) -> list:
    """Detect 0-based page indices of printable ToC pages stamped by PDF Master Editor Pro."""
    found = []
    for p_idx in range(len(doc)):
        try:
            page = doc[p_idx]
            for xr in (page.get_contents() or []):
                raw = doc.xref_stream(xr) or b""
                if b"/PDFEditorTocPage" in raw:
                    found.append(p_idx)
                    break
        except Exception:
            continue
    return found


def _build_toc_page_info(doc: fitz.Document) -> dict:
    indices = _find_toc_page_indices(doc)
    pnums = [i + 1 for i in indices]
    return {
        'inserted': len(pnums) > 0,
        'pageNumbers': pnums,
        'startPage': pnums[0] if pnums else None,
        'count': len(pnums),
    }


def _read_user_bookmarks_from_doc(doc: fitz.Document) -> list:
    """
    ISS-045: Reads strictly user-driven navigation Bookmarks (separate from ToC, never printed)
    stored inside a dedicated UTF-8 JSON PDF stream referenced by /PDFEditorUserBookmarks on the Catalog.
    """
    try:
        cat_xref = doc.pdf_catalog()
        if not cat_xref or cat_xref <= 0:
            return []
        k_type, k_val = doc.xref_get_key(cat_xref, "PDFEditorUserBookmarks")
        if k_type != "xref":
            return []
        st_xref = int(k_val.split()[0])
        raw = doc.xref_stream(st_xref) or b""
        if not raw:
            return []
        parsed = json.loads(raw.decode('utf-8', errors='replace'))
        if not isinstance(parsed, list):
            return []
        total = max(1, len(doc))
        clean = []
        for idx, item in enumerate(parsed):
            if not isinstance(item, dict):
                continue
            title = str(item.get('title') or '').strip()
            if not title:
                continue
            pg = max(1, min(total, int(item.get('page', 1) or 1)))
            rec = {
                'id': str(item.get('id') or f'ubm_{idx + 1}'),
                'title': title[:160],
                'page': pg,
            }
            if isinstance(item.get('y'), (int, float)):
                rec['y'] = round(float(item['y']), 2)
            clean.append(rec)
        return clean
    except Exception:
        return []


def _write_user_bookmarks_to_doc(doc: fitz.Document, items: list) -> list:
    """Writes strictly user-driven Bookmarks into /PDFEditorUserBookmarks Catalog stream (never printed)."""
    total = max(1, len(doc))
    clean = []
    for idx, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        title = str(item.get('title') or '').strip()
        if not title:
            continue
        pg = max(1, min(total, int(item.get('page', 1) or 1)))
        rec = {
            'id': str(item.get('id') or f'ubm_{idx + 1}'),
            'title': title[:160],
            'page': pg,
        }
        if isinstance(item.get('y'), (int, float)):
            rec['y'] = round(float(item['y']), 2)
        clean.append(rec)

    cat_xref = doc.pdf_catalog()
    payload_bytes = json.dumps(clean, ensure_ascii=False).encode('utf-8')
    k_type, k_val = doc.xref_get_key(cat_xref, "PDFEditorUserBookmarks")
    if k_type == "xref":
        st_xref = int(k_val.split()[0])
    else:
        st_xref = doc.get_new_xref()
        doc.update_object(st_xref, "<</Type /PDFEditorUserBookmarks>>")
        doc.xref_set_key(cat_xref, "PDFEditorUserBookmarks", f"{st_xref} 0 R")
    doc.update_stream(st_xref, payload_bytes)
    return clean


def _toc_items_to_pymupdf_list(doc: fitz.Document, items: list) -> list:
    total = max(1, len(doc))
    clean_toc = []
    prev_level = 0
    for item in (items or []):
        title = str(item.get('title') or '').strip()
        if not title:
            continue
        lvl = max(1, int(item.get('level', 1) or 1))
        if not clean_toc:
            lvl = 1
        elif lvl > prev_level + 1:
            lvl = prev_level + 1
        page_num = max(1, min(total, int(item.get('page', 1) or 1)))
        y_raw = item.get('y')
        if y_raw is not None and y_raw != '':
            try:
                p_rect = doc[page_num - 1].rect
                y_clamped = max(0.0, min(float(p_rect.height), float(y_raw)))
                dest = {
                    'kind': fitz.LINK_GOTO,
                    'page': page_num - 1,
                    'to': fitz.Point(0.0, y_clamped),
                    'zoom': 0,
                }
                clean_toc.append([lvl, title, page_num, dest])
            except Exception:
                clean_toc.append([lvl, title, page_num])
        else:
            clean_toc.append([lvl, title, page_num])
        prev_level = lvl
    return clean_toc


def get_bookmarks(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        raw_toc = doc.get_toc(simple=False) or []
        items = []
        for entry in raw_toc:
            if len(entry) >= 3:
                y_val = None
                if len(entry) >= 4 and isinstance(entry[3], dict):
                    to_pt = entry[3].get('to')
                    if to_pt is not None and hasattr(to_pt, 'y'):
                        try:
                            y_val = round(float(to_pt.y), 2)
                        except Exception:
                            y_val = None
                bm_item = {
                    'level': max(1, int(entry[0])),
                    'title': str(entry[1]),
                    'page': max(1, int(entry[2])),
                }
                if y_val is not None:
                    bm_item['y'] = y_val
                items.append(bm_item)
        user_bms = _read_user_bookmarks_from_doc(doc)
        toc_page_info = _build_toc_page_info(doc)
        return {
            'success': True,
            'bookmarks': items,
            'userBookmarks': user_bms,
            'tocPageInfo': toc_page_info,
            'pageCount': len(doc),
        }
    finally:
        doc.close()


def set_bookmarks(pdf_bytes: bytes, bookmarks: list, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        clean_toc = _toc_items_to_pymupdf_list(doc, bookmarks)
        doc.set_toc(clean_toc)
        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'bookmarkCount': len(clean_toc),
            'tocPageInfo': _build_toc_page_info(doc),
        }
    finally:
        doc.close()


def set_user_bookmarks(pdf_bytes: bytes, user_bookmarks: list, password=None):
    """ISS-045: Persist strictly user-driven navigation bookmarks separately from ToC (never printed)."""
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        saved = _write_user_bookmarks_to_doc(doc, user_bookmarks or [])
        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'userBookmarkCount': len(saved),
            'userBookmarks': saved,
        }
    finally:
        doc.close()


def remove_toc_page_from_pdf(pdf_bytes: bytes, password=None) -> dict:
    """
    ISS-046: Cleanly removes previously inserted printable ToC page(s) marked with /PDFEditorTocPage
    and shifts /Outlines & /PDFEditorUserBookmarks page numbers back cleanly.
    """
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        toc_indices = _find_toc_page_indices(doc)
        if not toc_indices:
            return {
                'success': True,
                'removedCount': 0,
                'updatedPdfBase64': base64.b64encode(pdf_bytes).decode('ascii'),
                'tocPageInfo': _build_toc_page_info(doc),
            }

        raw_toc = doc.get_toc(simple=False) or []
        user_bms = _read_user_bookmarks_from_doc(doc)

        def _unshift_pnum(pnum_1based: int) -> int:
            removed_before = sum(1 for idx in toc_indices if (idx + 1) < pnum_1based)
            return max(1, pnum_1based - removed_before)

        for p_idx in sorted(toc_indices, reverse=True):
            if len(doc) > 1:
                doc.delete_page(p_idx)

        new_total = max(1, len(doc))
        adjusted_toc = []
        for entry in raw_toc:
            if len(entry) < 3:
                continue
            pg = min(new_total, _unshift_pnum(int(entry[2])))
            item = {'level': max(1, int(entry[0])), 'title': str(entry[1]), 'page': pg}
            if len(entry) >= 4 and isinstance(entry[3], dict):
                to_pt = entry[3].get('to')
                if to_pt is not None and hasattr(to_pt, 'y'):
                    item['y'] = round(float(to_pt.y), 2)
            adjusted_toc.append(item)

        doc.set_toc(_toc_items_to_pymupdf_list(doc, adjusted_toc))

        if user_bms:
            for ub in user_bms:
                ub['page'] = min(new_total, _unshift_pnum(int(ub.get('page', 1))))
            _write_user_bookmarks_to_doc(doc, user_bms)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'removedCount': len(toc_indices),
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'bookmarks': adjusted_toc,
            'userBookmarks': user_bms,
            'tocPageInfo': _build_toc_page_info(doc),
            'pageCount': len(doc),
        }
    finally:
        doc.close()


def insert_toc_page_into_pdf(
    pdf_bytes: bytes,
    toc_entries: list,
    target_mode: str = 'page2',
    custom_page=None,
    title: str = 'Table of Contents',
    show_leaders: bool = True,
    show_page_numbers: bool = True,
    inherit_style: bool = True,
    password=None,
) -> dict:
    """
    ISS-046: Inserts a clean, printable, clickable-link Table of Contents page (or paginated pages)
    into the main PDF at the user-defined location (Page 2, Beginning, End, or Custom Page #):
      - Automatically replaces any prior /PDFEditorTocPage cleanly without duplicating or double-shifting
      - Automatically shifts target page numbers >= insert_pos + 1 by +toc_page_count
      - Draws crisp hierarchical typography, dotted leader lines, right-aligned page numbers
      - Embeds native ISO 32000 LINK_GOTO clickable links covering every entry row (preserving exact Y dest)
      - Synchronizes native /Outlines and /PDFEditorUserBookmarks to the new page indices
      - Stamps /PDFEditorTocPage marker so the UI checkbox accurately reflects inclusion across saves!
    """
    clean_entries = []
    for item in (toc_entries or []):
        if not isinstance(item, dict):
            continue
        t_txt = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(item.get('title') or '')).strip()
        if not t_txt:
            continue
        rec = {
            'level': max(1, min(4, int(item.get('level', 1) or 1))),
            'title': t_txt[:140],
            'page': max(1, int(item.get('page', 1) or 1)),
        }
        if isinstance(item.get('y'), (int, float)):
            rec['y'] = float(item['y'])
        clean_entries.append(rec)

    if not clean_entries:
        return {'success': False, 'error': 'Create or auto-generate at least one Table of Contents entry first.'}

    clean_title = re.sub(r'<[^<>]{1,120}>|[\x00-\x1f\x7f]+', '', str(title or 'Table of Contents')[:512]).strip()[:80] or 'Table of Contents'

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        if len(doc) == 0:
            return {'success': False, 'error': 'Document has no pages.'}

        user_bms = _read_user_bookmarks_from_doc(doc)

        # 1. Remove any prior generated /PDFEditorTocPage first & unshift
        old_toc_indices = _find_toc_page_indices(doc)
        if old_toc_indices:
            def _unshift(pnum_1based: int) -> int:
                removed_before = sum(1 for idx in old_toc_indices if (idx + 1) < pnum_1based)
                return max(1, pnum_1based - removed_before)

            for p_idx in sorted(old_toc_indices, reverse=True):
                if len(doc) > 1:
                    doc.delete_page(p_idx)
            for rec in clean_entries:
                rec['page'] = min(len(doc), _unshift(rec['page']))
            for ub in user_bms:
                ub['page'] = min(len(doc), _unshift(int(ub.get('page', 1))))

        base_len = len(doc)
        mode_clean = str(target_mode or 'page2').strip().lower()
        if mode_clean == 'beginning':
            insert_pos = 0
        elif mode_clean == 'end':
            insert_pos = base_len
        elif mode_clean == 'custom':
            if custom_page is None or str(custom_page).strip() == '':
                return {'success': False, 'error': 'Enter a single target page number.'}
            raw_cp = str(custom_page).strip()
            if not raw_cp.isdigit():
                return {'success': False, 'error': 'Target page must be a single positive whole number.'}
            cp_num = int(raw_cp)
            if cp_num < 1 or cp_num > base_len + 1:
                return {'success': False, 'error': f'Target page must be between 1 and {base_len + 1}.'}
            insert_pos = cp_num - 1
        else:
            # 'page2' default: after cover page (or page 1 if single-page doc)
            insert_pos = min(base_len, 1)

        # 2. Pick reference page geometry & document accent color
        ref_idx = min(base_len - 1, max(0, insert_pos if insert_pos < base_len else base_len - 1))
        ref_page = doc[ref_idx]
        pw = float(ref_page.rect.width)
        ph = float(ref_page.rect.height)

        accent_rgb = (0.145, 0.388, 0.922)  # #2563EB fallback
        heading_rgb = (0.059, 0.090, 0.165)  # #0F172A
        body_rgb = (0.200, 0.255, 0.333)     # #334155
        muted_rgb = (0.450, 0.500, 0.580)
        if inherit_style:
            try:
                c_res = extract_top_document_colors(pdf_bytes, max_colors=5, password=password)
                for hx in (c_res.get('colors') or []):
                    rgb_c = _parse_hex_color(hx, None)
                    if rgb_c and not all(v > 0.85 for v in rgb_c) and not all(v < 0.18 for v in rgb_c):
                        accent_rgb = rgb_c
                        break
            except Exception:
                pass

        # 3. Paginate ToC entries cleanly across 1 or more ToC pages
        margin_x = max(44.0, min(64.0, pw * 0.09))
        margin_top = 56.0
        margin_bot = 52.0
        header_h = 48.0
        usable_start_y = margin_top + header_h
        usable_end_y = ph - margin_bot

        row_specs = []
        for idx_e, rec in enumerate(clean_entries):
            lv = rec['level']
            if lv == 1:
                fs = 11.2
                row_h = 22.0
                top_pad = 6.0 if idx_e > 0 else 0.0
            elif lv == 2:
                fs = 9.8
                row_h = 18.0
                top_pad = 1.5
            else:
                fs = 9.0
                row_h = 16.0
                top_pad = 0.5
            row_specs.append((rec, fs, row_h, top_pad))

        pages_chunks = []
        cur_chunk = []
        cur_y = usable_start_y
        for spec in row_specs:
            rec, fs, row_h, top_pad = spec
            eff_top = top_pad if cur_chunk else 0.0
            if cur_chunk and (cur_y + eff_top + row_h) > usable_end_y:
                pages_chunks.append(cur_chunk)
                cur_chunk = []
                cur_y = usable_start_y
                eff_top = 0.0
            cur_y += eff_top
            cur_chunk.append((rec, fs, row_h, cur_y))
            cur_y += row_h
        if cur_chunk:
            pages_chunks.append(cur_chunk)

        num_toc_pages = len(pages_chunks)

        # 4. Shift target page numbers >= (insert_pos + 1) by +num_toc_pages
        def _shift(pnum_1based: int) -> int:
            return pnum_1based + num_toc_pages if pnum_1based >= (insert_pos + 1) else pnum_1based

        shifted_entries = []
        for rec in clean_entries:
            s_rec = dict(rec)
            s_rec['page'] = _shift(rec['page'])
            shifted_entries.append(s_rec)

        # 5. Insert blank ToC pages FIRST, then fetch each page FRESH by index
        for k in range(num_toc_pages):
            doc.new_page(pno=insert_pos + k, width=pw, height=ph)

        new_total = len(doc)
        page_heights = [float(doc[i].rect.height) for i in range(new_total)]
        links_created = 0

        for pg_k, chunk in enumerate(pages_chunks):
            tp = doc[insert_pos + pg_k]
            # Clean crisp white editorial background + subtle top accent stripe
            sh = tp.new_shape()
            sh.draw_rect(tp.rect)
            sh.finish(fill=(1.0, 1.0, 1.0), color=None)
            sh.draw_rect(fitz.Rect(0, 0, pw, 5.0))
            sh.finish(fill=accent_rgb, color=None)
            # Header underline rule
            rule_y = margin_top + 28.0
            sh.draw_line(fitz.Point(margin_x, rule_y), fitz.Point(pw - margin_x, rule_y))
            sh.finish(color=accent_rgb, width=1.4)
            # Footer subtle divider
            ftr_rule_y = ph - 36.0
            sh.draw_line(fitz.Point(margin_x, ftr_rule_y), fitz.Point(pw - margin_x, ftr_rule_y))
            sh.finish(color=(0.86, 0.89, 0.93), width=0.6)
            sh.commit(overlay=True)

            hdr_text = clean_title if pg_k == 0 else f"{clean_title} (Continued)"
            tp.insert_text(
                fitz.Point(margin_x, margin_top + 18.0),
                hdr_text,
                fontsize=18.0,
                fontname='hebo',
                color=heading_rgb,
                overlay=True,
            )

            # Render each ToC entry row + clickable LINK_GOTO annotation
            page_num_col_w = 34.0 if show_page_numbers else 0.0
            for (orig_rec, fs, row_h, y_top) in chunk:
                lv = orig_rec['level']
                shifted_pg = max(1, min(new_total, _shift(orig_rec['page'])))
                indent_x = margin_x + (lv - 1) * 16.0
                font_code = 'hebo' if lv == 1 else 'helv'
                txt_col = heading_rgb if lv == 1 else (body_rgb if lv == 2 else muted_rgb)
                baseline_y = y_top + fs + 2.0

                max_title_w = max(80.0, (pw - margin_x - page_num_col_w - 10.0) - indent_x)
                disp_title = orig_rec['title']
                while len(disp_title) > 6 and fitz.get_text_length(disp_title, fontname=font_code, fontsize=fs) > max_title_w:
                    disp_title = disp_title[:-4].rstrip() + '...'

                tp.insert_text(
                    fitz.Point(indent_x, baseline_y),
                    disp_title,
                    fontsize=fs,
                    fontname=font_code,
                    color=txt_col,
                    overlay=True,
                )

                title_w = fitz.get_text_length(disp_title, fontname=font_code, fontsize=fs)
                pg_str = str(shifted_pg)
                pg_w = fitz.get_text_length(pg_str, fontname='hebo' if lv == 1 else 'helv', fontsize=fs) if show_page_numbers else 0.0
                pg_x = pw - margin_x - pg_w

                if show_leaders and show_page_numbers:
                    lead_start = indent_x + title_w + 6.0
                    lead_end = pg_x - 6.0
                    if lead_end - lead_start >= 12.0:
                        dot_unit = ' .'
                        dot_w = max(2.0, fitz.get_text_length(dot_unit, fontname='helv', fontsize=max(8.0, fs - 1.0)))
                        dot_cnt = int((lead_end - lead_start) / dot_w)
                        if dot_cnt >= 2:
                            tp.insert_text(
                                fitz.Point(lead_start, baseline_y),
                                dot_unit * dot_cnt,
                                fontsize=max(8.0, fs - 1.0),
                                fontname='helv',
                                color=(0.70, 0.74, 0.80),
                                overlay=True,
                            )

                if show_page_numbers:
                    tp.insert_text(
                        fitz.Point(pg_x, baseline_y),
                        pg_str,
                        fontsize=fs,
                        fontname='hebo' if lv == 1 else 'helv',
                        color=accent_rgb if lv == 1 else body_rgb,
                        overlay=True,
                    )

                # Native clickable LINK_GOTO covering full row width
                target_idx = shifted_pg - 1
                target_h = page_heights[target_idx] if 0 <= target_idx < len(page_heights) else ph
                y_dest = max(0.0, min(target_h, float(orig_rec.get('y', 0.0) or 0.0)))
                link_rect = fitz.Rect(indent_x - 2.0, y_top, pw - margin_x + 2.0, y_top + row_h)
                tp.insert_link({
                    'kind': fitz.LINK_GOTO,
                    'from': link_rect,
                    'page': target_idx,
                    'to': fitz.Point(0.0, y_dest),
                    'zoom': 0,
                })
                links_created += 1

            # Footer page label
            ftr_txt = f"{clean_title}  •  Page {insert_pos + pg_k + 1} of {new_total}"
            tp.insert_text(
                fitz.Point(margin_x, ph - 22.0),
                ftr_txt,
                fontsize=8.2,
                fontname='helv',
                color=muted_rgb,
                overlay=True,
            )

            # Tag this page cleanly with /PDFEditorTocPage marked-content marker
            marker_xref = doc.get_new_xref()
            doc.update_object(marker_xref, "<<>>")
            doc.update_stream(marker_xref, b"/PDFEditorTocPage BMC\nEMC\n")
            c_xrefs = list(tp.get_contents() or [])
            c_xrefs.append(marker_xref)
            doc.xref_set_key(tp.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in c_xrefs) + "]")

        # 6. Synchronize PDF /Outlines (ToC) and /PDFEditorUserBookmarks to
        doc.set_toc(_toc_items_to_pymupdf_list(doc, shifted_entries))
        if user_bms:
            for ub in user_bms:
                ub['page'] = max(1, min(new_total, _shift(int(ub.get('page', 1)))))
            _write_user_bookmarks_to_doc(doc, user_bms)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'insertedAtPage': insert_pos + 1,
            'tocPageCount': num_toc_pages,
            'totalPages': new_total,
            'linksCreated': links_created,
            'bookmarks': shifted_entries,
            'userBookmarks': user_bms,
            'tocPageInfo': _build_toc_page_info(doc),
        }
    finally:
        doc.close()


def _extract_struct_tree_headings(doc: fitz.Document) -> list:
    """
    Method 1 (100% Accurate on Tagged PDFs): Inspects PDF /StructTreeRoot for <H1>..<H6> elements
    and maps them to exact page numbers and Y-coordinates where resolvable.
    """
    headings = []
    try:
        cat_xref = doc.pdf_catalog()
        if not cat_xref or cat_xref <= 0:
            return []
        st_type, st_val = doc.xref_get_key(cat_xref, "StructTreeRoot")
        if st_type != "xref":
            return []
        root_xref = int(st_val.split()[0])
    except Exception:
        return []

    page_xref_to_num = {doc[i].xref: i + 1 for i in range(len(doc))}
    visited = set()
    heading_re = re.compile(r'^/H([1-6])$')

    def _collect_text_from_xref(xref: int, depth: int = 0) -> str:
        if depth > 6 or xref <= 0:
            return ""
        t_type, t_val = doc.xref_get_key(xref, "ActualText")
        if t_type == "string" and t_val:
            return str(t_val).strip()
        alt_type, alt_val = doc.xref_get_key(xref, "Alt")
        if alt_type == "string" and alt_val:
            return str(alt_val).strip()
        return ""

    def _walk(xref: int, depth: int = 0):
        if xref in visited or depth > 35 or len(headings) >= 300:
            return
        visited.add(xref)
        try:
            s_type, s_val = doc.xref_get_key(xref, "S")
            if s_type == "name":
                m = heading_re.match(s_val.strip())
                if m:
                    lvl = int(m.group(1))
                    pg_type, pg_val = doc.xref_get_key(xref, "Pg")
                    p_num = None
                    if pg_type == "xref":
                        p_num = page_xref_to_num.get(int(pg_val.split()[0]))
                    txt = _collect_text_from_xref(xref)
                    if txt and p_num:
                        y_coord = 0.0
                        try:
                            hits = doc[p_num - 1].search_for(txt[:60])
                            if hits:
                                y_coord = round(float(hits[0].y0), 2)
                        except Exception:
                            pass
                        headings.append({
                            'level': min(4, lvl),
                            'title': txt[:120],
                            'page': p_num,
                            'y': y_coord,
                            'confidence': 'high',
                            'reason': f'PDF Structure Tag <H{lvl}>',
                            'selected': True,
                        })
            k_type, k_val = doc.xref_get_key(xref, "K")
            if k_type == "xref":
                _walk(int(k_val.split()[0]), depth + 1)
            elif k_type == "array":
                for ref_m in re.finditer(r'(\d+)\s+0\s+R', k_val):
                    _walk(int(ref_m.group(1)), depth + 1)
        except Exception:
            return

    _walk(root_xref, 0)
    return headings


def auto_generate_bookmarks(pdf_bytes: bytes, options: dict = None, password=None) -> dict:
    """
    Smart Auto-Bookmark Engine implementing Requirement/auto-bookmarks_v1.txt:
    1. Tries Tagged PDF Structure Tree (<H1>-<H6>) first for 100% deterministic accuracy.
    2. Falls back to disciplined Heuristic Visual Scanner with:
       - Top/bottom margin exclusion (default 8%) + cross-page repeating header/footer filter
       - Table cell & data grid exclusion
       - Wrapped multi-line heading merger (same font/size/color, gap < 1.3x line height)
       - Character length caps (2..120 chars) & pure-numeric noise filter
       - Combined Font Size/Weight + Numbering Regex + Spatial Isolation + Distinct Color scoring
       - Tree depth normalization (no orphaned H3 under H1) & exact Y-coordinate (Inherit Zoom)
       - Conflict detection (existing bookmarks, scanned un-OCR pages, borderline candidates)
    """
    opts = options or {}
    exclude_margins = bool(opts.get('excludeMargins', True))
    margin_pct = max(0.0, min(0.20, float(opts.get('marginPct', 0.08) or 0.08)))
    exclude_tables = bool(opts.get('excludeTables', True))
    include_box_headings = bool(opts.get('includeBoxHeadings', False))
    require_numbering = bool(opts.get('requireNumbering', False))
    max_depth = max(1, min(4, int(opts.get('maxDepth', 3) or 3)))
    min_chars = max(2, int(opts.get('minChars', 2) or 2))
    max_chars = max(20, min(200, int(opts.get('maxChars', 120) or 120)))

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total_pages = len(doc)
        if total_pages == 0:
            return {'success': False, 'error': 'Document has no pages.'}

        existing_toc = doc.get_toc(simple=False) or []
        existing_count = len(existing_toc)
        conflicts = []
        if existing_count > 0:
            conflicts.append({
                'type': 'existing_bookmarks',
                'severity': 'warning',
                'title': f'Document already has {existing_count} Table of Contents entry(ies)',
                'message': 'Choose whether to Replace existing entries, Smart Merge (keep existing + add new), or Append after existing.',
            })

        # Tagged PDF Structure Tree
        tag_headings = _extract_struct_tree_headings(doc)
        if len(tag_headings) >= 2 and not require_numbering:
            # Normalize levels cleanly
            norm = []
            prev_lvl = 0
            for item in tag_headings:
                lvl = max(1, min(max_depth, int(item['level'])))
                if not norm:
                    lvl = 1
                elif lvl > prev_lvl + 1:
                    lvl = prev_lvl + 1
                item['level'] = lvl
                prev_lvl = lvl
                norm.append(item)
            return {
                'success': True,
                'method': 'structure_tags',
                'methodLabel': 'PDF Structure Tags (<H1>–<H6>)',
                'bodyFontSize': 0,
                'existingCount': existing_count,
                'candidates': norm,
                'conflicts': conflicts,
                'scannedPages': [],
                'orphanLevelsFixed': 0,
                'summary': f'Extracted {len(norm)} heading(s) directly from Tagged PDF structure tree.',
            }

        # Heuristic Visual Scanner
        scanned_pages = []
        page_lines = {}
        font_size_weights = {}
        font_color_weights = {}
        repeating_line_counts = {}

        table_rects_by_page = {}
        box_rects_by_page = {}

        for p_idx in range(total_pages):
            page = doc[p_idx]
            pw = max(1.0, float(page.rect.width))
            ph = max(1.0, float(page.rect.height))
            p_drawings = page.get_drawings() or []

            # Full multi-stage table detection
            t_rects = []
            if exclude_tables:
                try:
                    tf = _safe_find_tables(page)
                    for tb in (getattr(tf, 'tables', None) or []):
                        if tb and getattr(tb, 'bbox', None):
                            t_rects.append(fitz.Rect(tb.bbox))
                except Exception:
                    pass
                try:
                    import layout_container_engine as _lce_bm
                    for zt in (_lce_bm.detect_ruled_zebra_tables(page, p_drawings) or []):
                        if zt and zt.get('bbox'):
                            t_rects.append(fitz.Rect(zt['bbox']))
                except Exception:
                    pass
                if not t_rects:
                    try:
                        for bt in (_extract_borderless_stream_tables(page) or []):
                            if bt and bt.get('bbox') and len(bt.get('rows') or []) >= 3:
                                t_rects.append(fitz.Rect(bt['bbox']))
                    except Exception:
                        pass
            table_rects_by_page[p_idx] = t_rects

            # Collect vector card/callout box rects (excluding full-page backgrounds)
            b_rects = []
            try:
                for d in p_drawings:
                    dr = d.get('rect')
                    if not dr:
                        continue
                    r = fitz.Rect(dr)
                    if r.width >= pw * 0.85 and r.height >= ph * 0.85:
                        continue
                    if r.width >= 60 and r.height >= 24 and (d.get('fill') is not None or d.get('color') is not None):
                        b_rects.append(r)
            except Exception:
                pass
            box_rects_by_page[p_idx] = b_rects

            td = page.get_text("dict") or {}
            lines_on_page = []
            visible_chars_on_page = 0

            for blk in td.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                blk_lines = [l for l in blk.get("lines", []) if any(sp.get("render_mode", 0) != 3 and str(sp.get("text", "")).strip() for sp in l.get("spans", []))]
                blk_line_count = len(blk_lines)
                for ln in blk_lines:
                    spans = [sp for sp in ln.get("spans", []) if sp.get("render_mode", 0) != 3 and str(sp.get("text", "")).strip()]
                    if not spans:
                        continue
                    raw_text = "".join(str(sp.get("text", "")) for sp in ln.get("spans", []) if sp.get("render_mode", 0) != 3)
                    clean_text = re.sub(r'\s+', ' ', raw_text).strip()
                    if not clean_text:
                        continue
                    visible_chars_on_page += len(clean_text)

                    # Dominant span metrics weighted by character length
                    dom_span = max(spans, key=lambda s: len(str(s.get("text", "")).strip()))
                    fsize = round(float(dom_span.get("size", 10.0) or 10.0), 1)
                    fname = str(dom_span.get("font", "") or "")
                    fflags = int(dom_span.get("flags", 0) or 0)
                    fcolor = int(dom_span.get("color", 0) or 0)
                    is_bold = bool((fflags & 16) or re.search(r'(?:bold|heavy|black|demi|semibold|extrabold|medium)', fname, re.I))
                    lb = fitz.Rect(ln.get("bbox") or dom_span.get("bbox") or [0, 0, 0, 0])

                    in_top_margin = lb.y1 <= ph * margin_pct
                    in_bot_margin = lb.y0 >= ph * (1.0 - margin_pct)

                    if not (in_top_margin or in_bot_margin):
                        cx_m = (lb.x0 + lb.x1) * 0.5
                        cy_m = (lb.y0 + lb.y1) * 0.5
                        in_tbl_m = any(tr.x0 - 2 <= cx_m <= tr.x1 + 2 and tr.y0 - 2 <= cy_m <= tr.y1 + 2 for tr in t_rects)
                        # Weight non-table prose more strongly so compact table footnotes
                        if not in_tbl_m and fsize >= 8.5:
                            sb = round(fsize * 2.0) / 2.0
                            font_size_weights[sb] = font_size_weights.get(sb, 0) + len(clean_text) * (2 if not is_bold else 1)
                            font_color_weights[fcolor] = font_color_weights.get(fcolor, 0) + len(clean_text)

                    # Track repeating header/footer candidates across pages (normalize digits)
                    norm_key = re.sub(r'\d+', '#', clean_text.lower())
                    y_band = int(round((lb.y0 / ph) * 20))
                    if y_band <= 3 or y_band >= 16:
                        repeating_line_counts[(norm_key, y_band)] = repeating_line_counts.get((norm_key, y_band), set())
                        repeating_line_counts[(norm_key, y_band)].add(p_idx)

                    lines_on_page.append({
                        'text': clean_text,
                        'bbox': lb,
                        'size': fsize,
                        'font': fname,
                        'color': fcolor,
                        'is_bold': is_bold,
                        'in_margin': (in_top_margin or in_bot_margin),
                        'y_band': y_band,
                        'norm_key': norm_key,
                        'blk_lines': blk_line_count,
                        'pw': pw,
                        'ph': ph,
                    })

            if visible_chars_on_page == 0 and len(page.get_images(full=True) or []) > 0:
                scanned_pages.append(p_idx + 1)

            lines_on_page.sort(key=lambda item: (round(item['bbox'].y0, 1), round(item['bbox'].x0, 1)))
            page_lines[p_idx] = lines_on_page

        if scanned_pages:
            conflicts.append({
                'type': 'scanned_pages',
                'severity': 'warning',
                'title': f'{len(scanned_pages)} scanned / image-only page(s) have no text layer',
                'message': f'Pages {", ".join(str(p) for p in scanned_pages[:10])}{"..." if len(scanned_pages) > 10 else ""} contain no selectable text. Run Offline OCR first to include headings on those pages.',
            })

        if not font_size_weights:
            return {
                'success': True,
                'method': 'heuristic_visual',
                'methodLabel': 'Heuristic Visual Scanner',
                'bodyFontSize': 0,
                'existingCount': existing_count,
                'candidates': [],
                'conflicts': conflicts,
                'scannedPages': scanned_pages,
                'orphanLevelsFixed': 0,
                'summary': 'No selectable text headings found. Run Offline OCR if this is a scanned PDF.',
            }

        # Weighted dominant body font size & body text color
        body_size = max(font_size_weights.items(), key=lambda kv: kv[1])[0]
        body_color = max(font_color_weights.items(), key=lambda kv: kv[1])[0]

        numbering_re = re.compile(
            r'^(?:(?:chapter|section|part|appendix|module|phase|unit|article)\s+[\dIVXLCDM]+(?:\.[\d]+)*'
            r'|\d+(?:\.\d+){0,3}[\.\)]?\s+[A-Za-z]'
            r'|[IVXLCDM]{1,5}\.\s+[A-Za-z])',
            re.IGNORECASE,
        )
        pure_noise_re = re.compile(r'^(?:page\s+\d+(?:\s+of\s+\d+)?|[\d\s\.\-/•|,:%$€£]+)$', re.IGNORECASE)

        raw_candidates = []
        for p_idx in range(total_pages):
            lines = page_lines.get(p_idx) or []
            if not lines:
                continue
            t_rects = table_rects_by_page.get(p_idx) or []
            b_rects = box_rects_by_page.get(p_idx) or []

            # Filter margins, repeating headers/footers, table
            y_row_groups = {}
            for ln in lines:
                yb_key = int(round(float(ln['bbox'].y0) / 4.0))
                y_row_groups.setdefault(yb_key, []).append(ln)

            table_caption_re = re.compile(r'^(?:table|tbl\.?|fig\.?|figure)\s+\d+[a-z]?(?:\s*[:.\-—]|$)', re.IGNORECASE)

            filtered = []
            for idx_l, ln in enumerate(lines):
                if exclude_margins and ln['in_margin']:
                    continue
                rep_pages = repeating_line_counts.get((ln['norm_key'], ln['y_band']))
                if rep_pages and len(rep_pages) >= max(3, min(total_pages, 3)):
                    continue

                lb = ln['bbox']
                cx = (lb.x0 + lb.x1) * 0.5
                cy = (lb.y0 + lb.y1) * 0.5
                in_table = any(tr.x0 - 4 <= cx <= tr.x1 + 4 and tr.y0 - 4 <= cy <= tr.y1 + 4 for tr in t_rects)
                # Also exclude table title/caption header bars sitting immediately
                is_table_caption = False
                if exclude_tables and t_rects:
                    for tr in t_rects:
                        if (tr.x0 - 8 <= cx <= tr.x1 + 8) and (tr.y0 - 26 <= cy <= tr.y0 + 4):
                            if table_caption_re.match(ln['text']) or ln['size'] <= body_size * 1.18:
                                is_table_caption = True
                                break
                # Exclude multi-column horizontal table cells / badge strips sharing
                is_tabular_row = False
                if exclude_tables and ln['size'] <= body_size * 1.18:
                    yb_key = int(round(float(lb.y0) / 4.0))
                    row_peers = y_row_groups.get(yb_key) or []
                    if len(row_peers) >= 2:
                        # Check if peers are horizontally distinct columns on the same baseline
                        distinct_cols = sum(
                            1 for peer in row_peers
                            if peer is not ln and (peer['bbox'].x0 >= lb.x1 - 2 or peer['bbox'].x1 <= lb.x0 + 2)
                        )
                        if distinct_cols >= 1 and not re.match(r'^(?:left|right)\s+column\b', ln['text'], re.I):
                            # If any peer on this row is inside/near a table OR there are 3+
                            near_tbl = any(
                                tr.y0 - 30 <= cy <= tr.y1 + 12 for tr in t_rects
                            )
                            if near_tbl or distinct_cols >= 2 or len(ln['text']) <= 28:
                                is_tabular_row = True

                if exclude_tables and (in_table or is_table_caption or is_tabular_row):
                    continue

                in_box = any(br.x0 - 2 <= cx <= br.x1 + 2 and br.y0 - 2 <= cy <= br.y1 + 2 for br in b_rects)

                # Compute vertical isolation (whitespace above this line)
                gap_above = lb.y0
                if idx_l > 0:
                    prev_b = lines[idx_l - 1]['bbox']
                    if abs(prev_b.y0 - lb.y0) > 2.0:
                        gap_above = max(0.0, lb.y0 - prev_b.y1)

                ln_copy = dict(ln)
                ln_copy['in_box'] = in_box
                ln_copy['gap_above'] = gap_above
                filtered.append(ln_copy)

            # Merge consecutive wrapped lines sharing exact font, size (~0.6pt)
            merged = []
            for ln in filtered:
                if merged:
                    prev = merged[-1]
                    same_font = prev['font'] == ln['font']
                    same_size = abs(prev['size'] - ln['size']) <= 0.6
                    same_color = prev['color'] == ln['color']
                    same_box = prev['in_box'] == ln['in_box']
                    line_h = max(6.0, float(prev['bbox'].height))
                    v_gap = float(ln['bbox'].y0) - float(prev['bbox'].y1)
                    x_aligned = abs(float(ln['bbox'].x0) - float(prev['bbox'].x0)) <= max(36.0, prev['pw'] * 0.14)
                    if (
                        same_font and same_size and same_color and same_box and x_aligned
                        and -2.0 <= v_gap <= line_h * 1.30
                        and (len(prev['text']) + 1 + len(ln['text'])) <= max_chars
                        and not prev['text'].endswith(('.', '!', '?'))
                    ):
                        prev['text'] = f"{prev['text']} {ln['text']}".strip()
                        prev['bbox'] = fitz.Rect(
                            min(prev['bbox'].x0, ln['bbox'].x0),
                            min(prev['bbox'].y0, ln['bbox'].y0),
                            max(prev['bbox'].x1, ln['bbox'].x1),
                            max(prev['bbox'].y1, ln['bbox'].y1),
                        )
                        continue
                merged.append(ln)

            # Score each candidate line
            for ln in merged:
                txt = ln['text']
                if len(txt) < min_chars or len(txt) > max_chars:
                    continue
                if pure_noise_re.match(txt):
                    continue
                # Ignore lowercase continuation lines, prose sentences, or non-bold
                has_num = bool(numbering_re.match(txt))
                if require_numbering and not has_num:
                    continue
                if txt[0].islower() and not has_num:
                    continue
                if txt.endswith('.') and not has_num and len(txt) > 45:
                    continue
                if not ln['is_bold'] and not has_num and ln.get('blk_lines', 1) >= 2 and ln['size'] < body_size * 1.45:
                    continue
                if not ln['is_bold'] and not has_num and len(txt.split()) > 10 and ln['size'] < body_size * 1.45:
                    continue

                size_ratio = ln['size'] / max(6.0, body_size)
                is_large = size_ratio >= 1.15
                is_very_large = size_ratio >= 1.38
                is_distinct_color = (ln['color'] != body_color)
                alpha_chars = [c for c in txt if c.isalpha()]
                is_all_caps = len(alpha_chars) >= 4 and all(c.isupper() for c in alpha_chars) and len(txt) <= 72
                is_isolated = ln['gap_above'] >= max(8.0, ln['size'] * 0.85)

                score = 0
                reasons = []
                if is_very_large:
                    score += 4
                    reasons.append(f'{ln["size"]:.1f}pt (≫ {body_size:.1f}pt body)')
                elif is_large:
                    score += 3
                    reasons.append(f'{ln["size"]:.1f}pt (> {body_size:.1f}pt body)')
                if ln['is_bold']:
                    score += 2
                    reasons.append('Bold')
                if has_num:
                    score += 3
                    reasons.append('Numbered section')
                if is_isolated:
                    score += 1
                    reasons.append('Spaced')
                if is_distinct_color and (ln['is_bold'] or is_large):
                    score += 1
                    reasons.append('Accent color')
                if is_all_caps and (ln['is_bold'] or is_large or is_isolated):
                    score += 1
                    reasons.append('ALL CAPS')

                # Suppress ordinary callout/card titles unless box headings enabled
                if ln['in_box']:
                    if not include_box_headings and not (is_very_large or (is_large and has_num)):
                        if score >= 5 and ln['is_bold'] and (is_large or has_num):
                            # Keep as borderline review item (unselected by default)
                            raw_candidates.append({
                                'title': txt,
                                'page': p_idx + 1,
                                'y': round(float(ln['bbox'].y0), 2),
                                'size': ln['size'],
                                'is_bold': ln['is_bold'],
                                'has_num': has_num,
                                'score': score,
                                'confidence': 'review',
                                'reason': 'Inside box/card • ' + ', '.join(reasons),
                                'selected': False,
                            })
                        continue
                    elif include_box_headings and score >= 4:
                        reasons.append('Card heading')

                # Acceptance thresholds
                if score >= 5 or (is_very_large and len(txt) >= 3):
                    conf = 'high'
                    sel = True
                elif score == 4 and (is_large or (ln['is_bold'] and (has_num or is_isolated))):
                    conf = 'review'
                    sel = True
                else:
                    continue

                raw_candidates.append({
                    'title': txt,
                    'page': p_idx + 1,
                    'y': round(float(ln['bbox'].y0), 2),
                    'size': ln['size'],
                    'is_bold': ln['is_bold'],
                    'has_num': has_num,
                    'score': score,
                    'confidence': conf,
                    'reason': ', '.join(reasons),
                    'selected': sel,
                })

        # Cluster distinct heading tiers -> Level 1..max_depth & normalize
        def _norm_tier_size(sz_val: float) -> float:
            if sz_val >= 16.5:
                return 18.0
            return round(sz_val, 0)

        size_tiers = sorted({_norm_tier_size(c['size']) for c in raw_candidates if c['selected']}, reverse=True)
        if not size_tiers:
            size_tiers = sorted({_norm_tier_size(c['size']) for c in raw_candidates}, reverse=True)

        # Collapse tiers closer than 1.5pt into the same level
        merged_tiers = []
        for sz in size_tiers:
            if not merged_tiers or abs(merged_tiers[-1] - sz) >= 1.5:
                merged_tiers.append(sz)

        def _tier_for_candidate(c):
            # Explicit numeric hierarchy e.g. 1.2 -> H2, 1.2.3 -> H3
            m_num = re.match(r'^(\d+(?:\.\d+)+)\b', c['title'])
            if m_num:
                dots = m_num.group(1).count('.')
                return max(2, min(max_depth, dots + 1))
            sz = _norm_tier_size(c['size'])
            best_i = 0
            best_d = 999.0
            for idx_t, t_sz in enumerate(merged_tiers[:max_depth]):
                d = abs(sz - t_sz)
                if d < best_d:
                    best_d = d
                    best_i = idx_t
            lvl = best_i + 1
            if not c['is_bold'] and lvl < max_depth and len(merged_tiers) == 1:
                lvl += 1
            return max(1, min(max_depth, lvl))

        candidates = []
        prev_lvl = 0
        orphan_fixed = 0
        review_count = 0
        for c in raw_candidates:
            lvl = _tier_for_candidate(c)
            if c['selected']:
                if prev_lvl == 0 and lvl > 1:
                    lvl = 1
                    orphan_fixed += 1
                elif prev_lvl > 0 and lvl > prev_lvl + 1:
                    lvl = prev_lvl + 1
                    orphan_fixed += 1
                prev_lvl = lvl
            if c['confidence'] == 'review':
                review_count += 1
            candidates.append({
                'level': lvl,
                'title': c['title'],
                'page': c['page'],
                'y': c['y'],
                'confidence': c['confidence'],
                'reason': c['reason'],
                'selected': c['selected'],
            })

        if review_count > 0:
            conflicts.append({
                'type': 'ambiguous_candidates',
                'severity': 'info',
                'title': f'{review_count} borderline heading(s) flagged for review',
                'message': 'Review checked/unchecked items labeled "Review" below before clicking Create Bookmarks.',
            })

        selected_count = sum(1 for c in candidates if c['selected'])
        return {
            'success': True,
            'method': 'heuristic_visual',
            'methodLabel': 'Heuristic Visual Scanner',
            'bodyFontSize': round(float(body_size), 1),
            'existingCount': existing_count,
            'candidates': candidates,
            'conflicts': conflicts,
            'scannedPages': scanned_pages,
            'orphanLevelsFixed': orphan_fixed,
            'summary': f'Detected {selected_count} high-confidence heading(s) ({len(candidates)} total candidates) across {total_pages} page(s) using {body_size:.1f}pt body baseline.',
        }
    finally:
        doc.close()


def extract_top_document_colors(pdf_bytes: bytes, max_colors: int = 5, password=None) -> dict:
    """
    ISS-022: Extracts the top N (default 5) dominant brand/text/accent colors used across the PDF
    so Headers/Footers & Bates pickers show real Document Colors alongside Custom Color.
    """
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total = len(doc)
        if total == 0:
            return {'success': True, 'colors': []}
        # Sample up to 20 evenly distributed pages for fast extraction even
        if total <= 20:
            sample_indices = list(range(total))
        else:
            step = total / 20.0
            sample_indices = sorted({min(total - 1, int(round(i * step))) for i in range(20)})

        buckets = {}  # quantized (r_q, g_q, b_q) -> [weight, sum_r, sum_g, sum_b]

        def _add_rgb(r255: float, g255: float, b255: float, weight: float):
            if weight <= 0:
                return
            r = max(0, min(255, int(round(r255))))
            g = max(0, min(255, int(round(g255))))
            b = max(0, min(255, int(round(b255))))
            # Skip near-pure white page paper color so swatches stay useful for
            if r >= 246 and g >= 246 and b >= 246:
                return
            key = (r // 18, g // 18, b // 18)
            entry = buckets.get(key)
            if entry is None:
                buckets[key] = [weight, r * weight, g * weight, b * weight]
            else:
                entry[0] += weight
                entry[1] += r * weight
                entry[2] += g * weight
                entry[3] += b * weight

        for p_idx in sample_indices:
            page = doc[p_idx]
            try:
                td = page.get_text("dict") or {}
                for blk in td.get("blocks", []):
                    if blk.get("type") != 0:
                        continue
                    for ln in blk.get("lines", []):
                        for sp in ln.get("spans", []):
                            if sp.get("render_mode", 0) == 3:
                                continue
                            txt_len = len(str(sp.get("text", "")).strip())
                            if txt_len <= 0:
                                continue
                            c_int = int(sp.get("color", 0) or 0)
                            _add_rgb((c_int >> 16) & 255, (c_int >> 8) & 255, c_int & 255, txt_len * 3.0)
            except Exception:
                pass
            try:
                for d in (page.get_drawings() or []):
                    dr = d.get("rect")
                    area = max(10.0, float(dr.width * dr.height)) if dr else 20.0
                    w_scale = min(180.0, (area ** 0.5) * 0.6)
                    for col_key in ("fill", "color"):
                        col = d.get(col_key)
                        if col and isinstance(col, (tuple, list)) and len(col) >= 3:
                            _add_rgb(float(col[0]) * 255.0, float(col[1]) * 255.0, float(col[2]) * 255.0, w_scale)
            except Exception:
                pass

        ranked = sorted(buckets.values(), key=lambda x: x[0], reverse=True)
        picked = []
        for wt, sr, sg, sb in ranked:
            r = int(round(sr / wt))
            g = int(round(sg / wt))
            b = int(round(sb / wt))
            # Ensure picked swatches are visually distinct
            if any(((r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2) < (38 ** 2) for pr, pg, pb in picked):
                continue
            picked.append((r, g, b))
            if len(picked) >= max(1, int(max_colors or 5)):
                break

        hex_colors = [f"#{r:02X}{g:02X}{b:02X}" for r, g, b in picked]
        if not hex_colors:
            hex_colors = ["#1E293B", "#0F172A", "#334155", "#2563EB", "#475569"]
        return {
            'success': True,
            'colors': hex_colors[:max_colors],
        }
    finally:
        doc.close()


def insert_styled_blank_page(pdf_bytes: bytes, insert_at_index: int = -1, ref_page_index: int = -1, password=None) -> dict:
    """
    ISS-030: Inserts a new blank page inheriting default page properties from the reference page:
    - Exact page dimensions (width, height)
    - Page background color (from /PDFEditorBg, full-page vector backdrop, or corner pixel median)
    - Recurring header & footer bands (top/bottom 9% text + thin divider lines) with auto-incremented page numbers!
    """
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        old_total = len(doc)
        if old_total == 0:
            new_p = doc.new_page(width=595.28, height=841.89)
            out_bytes = _save_pdf_bytes(doc, garbage=1)
            return {
                'success': True,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
                'insertedAtIndex': 0,
                'pageCount': len(doc),
                'inheritedBackgroundHex': '#FFFFFF',
                'inheritedHeaderCount': 0,
                'inheritedFooterCount': 0,
            }

        insert_pos = old_total if insert_at_index < 0 else max(0, min(old_total, int(insert_at_index)))
        if ref_page_index < 0:
            ref_idx = max(0, min(old_total - 1, insert_pos - 1 if insert_pos > 0 else 0))
        else:
            ref_idx = max(0, min(old_total - 1, int(ref_page_index)))

        ref_page = doc[ref_idx]
        pw = float(ref_page.rect.width)
        ph = float(ref_page.rect.height)

        # 1. Detect reference page background color
        bg_rgb = (1.0, 1.0, 1.0)
        bg_detected = False
        try:
            for d in (ref_page.get_drawings() or []):
                dr = d.get('rect')
                fill = d.get('fill')
                if dr and fill and isinstance(fill, (tuple, list)) and len(fill) >= 3:
                    r = fitz.Rect(dr)
                    if r.width >= pw * 0.85 and r.height >= ph * 0.85:
                        bg_rgb = (float(fill[0]), float(fill[1]), float(fill[2]))
                        bg_detected = True
        except Exception:
            pass
        if not bg_detected and np is not None:
            try:
                pix = ref_page.get_pixmap(dpi=18, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                corners = np.concatenate([
                    arr[:3, :3].reshape(-1, 3), arr[:3, -3:].reshape(-1, 3),
                    arr[-3:, :3].reshape(-1, 3), arr[-3:, -3:].reshape(-1, 3),
                ], axis=0)
                med = np.median(corners, axis=0)
                bg_rgb = (float(med[0]) / 255.0, float(med[1]) / 255.0, float(med[2]) / 255.0)
            except Exception:
                pass
        bg_hex = f"#{int(round(bg_rgb[0]*255)):02X}{int(round(bg_rgb[1]*255)):02X}{int(round(bg_rgb[2]*255)):02X}"
        is_white_bg = all(c >= 0.985 for c in bg_rgb)

        # 2. Extract header/footer spans and thin divider rules from
        header_spans = []
        footer_spans = []
        hf_rules = []
        try:
            td = ref_page.get_text("dict") or {}
            for blk in td.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    lb = fitz.Rect(ln.get("bbox") or [0, 0, 0, 0])
                    is_hdr = lb.y1 <= ph * 0.095
                    is_ftr = lb.y0 >= ph * 0.905
                    if not (is_hdr or is_ftr):
                        continue
                    for sp in ln.get("spans", []):
                        if sp.get("render_mode", 0) == 3:
                            continue
                        stxt = str(sp.get("text", ""))
                        if not stxt.strip():
                            continue
                        origin = sp.get("origin") or [lb.x0, lb.y1]
                        c_int = int(sp.get("color", 0) or 0)
                        item = {
                            'text': stxt,
                            'origin': (float(origin[0]), float(origin[1])),
                            'size': max(6.0, float(sp.get("size", 9.0) or 9.0)),
                            'font': str(sp.get("font", "") or ""),
                            'flags': int(sp.get("flags", 0) or 0),
                            'color': (((c_int >> 16) & 255) / 255.0, ((c_int >> 8) & 255) / 255.0, (c_int & 255) / 255.0),
                        }
                        if is_hdr:
                            header_spans.append(item)
                        else:
                            footer_spans.append(item)
        except Exception:
            pass

        try:
            for d in (ref_page.get_drawings() or []):
                dr = d.get("rect")
                if not dr:
                    continue
                r = fitz.Rect(dr)
                if r.width >= pw * 0.20 and r.height <= 3.5 and (r.y1 <= ph * 0.11 or r.y0 >= ph * 0.89):
                    hf_rules.append({
                        'rect': r,
                        'fill': d.get('fill'),
                        'color': d.get('color'),
                        'width': float(d.get('width') or 0.75),
                    })
        except Exception:
            pass

        # 3. Insert the new page and apply inherited background + headers/footers
        new_page = doc.new_page(pno=insert_pos, width=pw, height=ph)
        new_total = len(doc)
        ref_pnum = ref_idx + 1
        new_pnum = insert_pos + 1

        if not is_white_bg:
            mb = new_page.mediabox
            r_c, g_c, b_c = bg_rgb
            bg_stream = (
                f"/PDFEditorBg BMC\nq\n"
                f"{r_c:.4f} {g_c:.4f} {b_c:.4f} rg\n"
                f"{mb.x0:.2f} {mb.y0:.2f} {mb.width:.2f} {mb.height:.2f} re f\n"
                f"Q\nEMC\n"
            ).encode("ascii")
            bg_xref = doc.get_new_xref()
            doc.update_object(bg_xref, "<<>>")
            doc.update_stream(bg_xref, bg_stream)
            doc.xref_set_key(new_page.xref, "Contents", f"[{bg_xref} 0 R]")

        def _update_page_num_text(txt: str) -> str:
            # Update "Page X of Y" / "X / Y" / "Page X" / standalone page number
            s = re.sub(
                rf'(\bpage\s+){ref_pnum}(\s+of\s+){old_total}\b',
                rf'\g<1>{new_pnum}\g<2>{new_total}',
                txt,
                flags=re.IGNORECASE,
            )
            if s != txt:
                return s
            s = re.sub(
                rf'(\bpage\s+){ref_pnum}\b',
                rf'\g<1>{new_pnum}',
                txt,
                flags=re.IGNORECASE,
            )
            if s != txt:
                return s
            s = re.sub(
                rf'\b0?{ref_pnum}(\s*/\s*)0?{old_total}\b',
                lambda m: f"{str(new_pnum).zfill(2) if m.group(0).startswith('0') else new_pnum}{m.group(1)}{str(new_total).zfill(2) if m.group(0).split('/')[-1].strip().startswith('0') else new_total}",
                txt,
            )
            if s != txt:
                return s
            if txt.strip() in (str(ref_pnum), f"{ref_pnum:02d}"):
                return f"{new_pnum:02d}" if txt.strip().startswith('0') and len(txt.strip()) == 2 else str(new_pnum)
            return txt

        def _pick_builtin_font(fname: str, flags: int) -> str:
            low = fname.lower()
            is_bold = bool((flags & 16) or 'bold' in low or 'heavy' in low or 'demi' in low)
            is_ital = bool((flags & 2) or 'italic' in low or 'oblique' in low)
            if 'courier' in low or 'mono' in low or 'consolas' in low:
                return 'cobi' if (is_bold and is_ital) else ('cobo' if is_bold else ('coit' if is_ital else 'cour'))
            if 'times' in low or 'serif' in low or 'georgia' in low:
                return 'tibi' if (is_bold and is_ital) else ('tibo' if is_bold else ('tiit' if is_ital else 'tiro'))
            return 'hebi' if (is_bold and is_ital) else ('hebo' if is_bold else ('heit' if is_ital else 'helv'))

        if hf_rules:
            shape = new_page.new_shape()
            for rl in hf_rules:
                rr = rl['rect']
                if rr.height <= 1.2:
                    shape.draw_line(fitz.Point(rr.x0, (rr.y0 + rr.y1) * 0.5), fitz.Point(rr.x1, (rr.y0 + rr.y1) * 0.5))
                    shape.finish(color=rl['color'] or rl['fill'] or (0.6, 0.6, 0.6), width=max(0.5, rl['width']))
                else:
                    shape.draw_rect(rr)
                    shape.finish(fill=rl['fill'], color=rl['color'], width=rl['width'] if rl['color'] else 0)
            shape.commit(overlay=True)

        for sp in (header_spans + footer_spans):
            try:
                updated_txt = _update_page_num_text(sp['text'])
                font_code = _pick_builtin_font(sp['font'], sp['flags'])
                new_page.insert_text(
                    fitz.Point(sp['origin'][0], sp['origin'][1]),
                    updated_txt,
                    fontsize=sp['size'],
                    fontname=font_code,
                    color=sp['color'],
                    overlay=True,
                )
            except Exception:
                pass

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'insertedAtIndex': insert_pos,
            'pageCount': len(doc),
            'inheritedBackgroundHex': bg_hex,
            'inheritedHeaderCount': len(header_spans),
            'inheritedFooterCount': len(footer_spans),
        }
    finally:
        doc.close()


def add_link(pdf_bytes: bytes, page_index: int, rect: list, link_type: str, target, draw_underline: bool = True, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        p_idx = int(page_index or 0)
        if p_idx < 0 or p_idx >= len(doc):
            return {'success': False, 'error': 'Invalid page index.'}
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return {'success': False, 'error': 'Invalid link rectangle.'}

        r = fitz.Rect([float(v) for v in rect]).normalize()
        if r.width < 4 or r.height < 4:
            return {'success': False, 'error': 'Link region is too small.'}

        page = doc[p_idx]
        ltype = str(link_type or 'uri').lower()
        if ltype == 'goto':
            target_page = max(1, min(len(doc), int(target or 1))) - 1
            tp_rect = doc[target_page].rect
            page.insert_link({
                'kind': fitz.LINK_GOTO,
                'from': r,
                'page': target_page,
                'to': fitz.Point(0, 0),
                'zoom': 0,
            })
            try:
                tp_xref = doc[target_page].xref
                for lnk in (page.get_links() or []):
                    lxref = int(lnk.get('xref', 0) or 0)
                    lf = lnk.get('from')
                    if lxref > 0 and lf and abs(lf.x0 - r.x0) < 2 and abs(lf.y0 - r.y0) < 2:
                        doc.xref_set_key(lxref, "A", f"<< /S /GoTo /D [ {tp_xref} 0 R /XYZ 0 {tp_rect.height:.2f} 0 ] >>")
                        doc.xref_set_key(lxref, "Border", "[ 0 0 0 ]")
                        break
            except Exception as ex_lk:
                LOGGER.debug("Explicit GoTo /A key notice: %s", ex_lk)
        else:
            uri = str(target or '').strip()
            low_uri = uri.lower()
            if not uri:
                return {'success': False, 'error': 'Target URL is required.'}
            if low_uri.startswith('javascript:') or low_uri.startswith('data:') or low_uri.startswith('vbscript:'):
                return {'success': False, 'error': 'Unsafe URI scheme blocked for security.'}
            if not (low_uri.startswith('http://') or low_uri.startswith('https://') or low_uri.startswith('mailto:')):
                uri = 'https://' + uri
            page.insert_link({
                'kind': fitz.LINK_URI,
                'from': r,
                'uri': uri,
            })

        if draw_underline:
            shape = page.new_shape()
            shape.draw_line(fitz.Point(r.x0, r.y1), fitz.Point(r.x1, r.y1))
            shape.finish(color=(0.145, 0.388, 0.922), width=1.0)
            shape.commit(overlay=True)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'linkCountOnPage': len(page.get_links() or []),
        }
    finally:
        doc.close()


# FEATURE 9: ONE-CLICK FLATTEN PDF & PRIVACY METADATA SANITIZER

def inspect_metadata(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        meta = dict(doc.metadata or {})
        populated_meta = {k: v for k, v in meta.items() if v}
        xmp_xml = doc.get_xml_metadata() or ""
        annot_count = 0
        widget_count = 0
        for page in doc:
            annot_count += sum(1 for _ in (page.annots() or []))
            widget_count += sum(1 for _ in (page.widgets() or []))

        attach_count = doc.embfile_count() if hasattr(doc, 'embfile_count') else 0
        js_hits = 0
        try:
            cat_xref = doc.pdf_catalog()
            cat_str = doc.xref_object(cat_xref, compressed=False) or ""
            for token in ('/JavaScript', '/OpenAction', '/AA'):
                if token in cat_str:
                    js_hits += 1
        except Exception as exc:
            LOGGER.debug("Catalog JS audit notice: %s", exc)

        return {
            'success': True,
            'pageCount': len(doc),
            'metadata': populated_meta,
            'metadataFieldCount': len(populated_meta),
            'hasXmpMetadata': bool(xmp_xml.strip()),
            'annotationCount': annot_count,
            'formFieldCount': widget_count,
            'attachmentCount': attach_count,
            'javascriptSignals': js_hits,
            'fileSizeBytes': len(pdf_bytes),
        }
    finally:
        doc.close()


def flatten_sanitize(pdf_bytes: bytes, options: dict, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        opts = options or {}
        do_flatten_annots = bool(opts.get('flattenAnnotations', True))
        do_flatten_forms = bool(opts.get('flattenForms', True))
        do_strip_meta = bool(opts.get('stripMetadata', True))
        do_strip_attach = bool(opts.get('stripAttachments', True))
        do_strip_js = bool(opts.get('stripJavaScript', True))

        summary = []

        if do_flatten_annots or do_flatten_forms:
            doc.bake(annots=do_flatten_annots, widgets=do_flatten_forms)
            summary.append("Flattened annotations/forms into immutable page content")

        if do_strip_meta:
            doc.set_metadata({})
            try:
                doc.del_xml_metadata()
            except Exception as exc:
                LOGGER.debug("del_xml_metadata notice: %s", exc)
            summary.append("Stripped Info & XMP metadata")

        if do_strip_attach and hasattr(doc, 'embfile_names'):
            names = list(doc.embfile_names() or [])
            for nm in names:
                try:
                    doc.embfile_del(nm)
                except Exception as exc:
                    LOGGER.debug("embfile_del %s notice: %s", nm, exc)
            if names:
                summary.append(f"Removed {len(names)} embedded attachment(s)")

        if do_strip_js:
            removed_js = 0
            try:
                cat_xref = doc.pdf_catalog()
                for key in ('OpenAction', 'AA', 'JavaScript'):
                    val = doc.xref_get_key(cat_xref, key)
                    if val and val[0] != 'null':
                        doc.xref_set_key(cat_xref, key, 'null')
                        removed_js += 1
                # Also strip /AA from pages
                for page in doc:
                    val = doc.xref_get_key(page.xref, 'AA')
                    if val and val[0] != 'null':
                        doc.xref_set_key(page.xref, 'AA', 'null')
                        removed_js += 1
            except Exception as exc:
                LOGGER.debug("Strip JS notice: %s", exc)
            if removed_js > 0:
                summary.append(f"Removed {removed_js} JavaScript/auto-action trigger(s)")

        out_bytes = _save_pdf_bytes(doc, garbage=4, clean=True)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'origBytes': len(pdf_bytes),
            'newBytes': len(out_bytes),
            'summary': summary,
        }
    finally:
        doc.close()


# FEATURE 10A: DOCUMENT SEARCH & REPLACE

def search_pdf_text(pdf_bytes: bytes, find_text: str, match_case: bool = False, password=None):
    """
    Full-document PyMuPDF search covering ALL pages, cards/Form XObjects, tables,
    letter-spaced eyebrows, and OCR invisible layers. Also reports pages with un-OCR'd images.
    """
    query = str(find_text or '').strip()
    if not query:
        return {'success': True, 'hits': [], 'unOcrImagePages': [], 'unOcrImageCount': 0}
    if len(query) > 200:
        return {'success': False, 'error': 'Search term exceeds 200 characters.'}

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        hits = []
        unocr_pages = []
        unocr_count = 0
        q_cmp = query if match_case else query.lower()

        for p_idx in range(len(doc)):
            page = doc[p_idx]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            occ = 0
            seen_rects = []

            # 1. Native PyMuPDF search_for
            quads = page.search_for(query, flags=fitz.TEXT_DEHYPHENATE) or []
            for r in quads:
                if match_case:
                    snip = page.get_text("text", clip=r + (-1, -1, 1, 1))
                    if query not in snip:
                        continue
                hits.append({
                    'pageIndex': p_idx,
                    'occurrenceOnPage': occ,
                    'bbox': [round(float(r.x0), 2), round(float(r.y0), 2), round(float(r.x1), 2), round(float(r.y1), 2)],
                    'pageWidth': round(pw, 2),
                    'pageHeight': round(ph, 2),
                })
                seen_rects.append(r)
                occ += 1

            # 2. Fallback for letter-spaced headings/cards where PDF streams
            if len(query) >= 3:
                try:
                    tdict = page.get_text("dict") or {}
                    for blk in tdict.get("blocks", []):
                        if blk.get("type") != 0:
                            continue
                        for ln in blk.get("lines", []):
                            line_raw = "".join(sp.get("text", "") for sp in ln.get("spans", []))
                            if not line_raw.strip():
                                continue
                            collapsed = re.sub(r'(?<=\b\w)\s+(?=\w\b)', '', line_raw)
                            hay = collapsed if match_case else collapsed.lower()
                            if q_cmp in hay:
                                lb = fitz.Rect(ln["bbox"])
                                if not any((lb & sr).get_area() > 0.35 * max(1.0, sr.get_area()) for sr in seen_rects):
                                    hits.append({
                                        'pageIndex': p_idx,
                                        'occurrenceOnPage': occ,
                                        'bbox': [round(float(lb.x0), 2), round(float(lb.y0), 2), round(float(lb.x1), 2), round(float(lb.y1), 2)],
                                        'pageWidth': round(pw, 2),
                                        'pageHeight': round(ph, 2),
                                    })
                                    seen_rects.append(lb)
                                    occ += 1
                except Exception:
                    pass

            # 3. Check whether this page has embedded images without OCR text
            imgs = page.get_images(full=False)
            if imgs:
                ocr_rects = []
                try:
                    for tr in (page.get_texttrace() or []):
                        if tr.get("type") == 3 and tr.get("bbox"):
                            ocr_rects.append(fitz.Rect(tr["bbox"]))
                except Exception:
                    ocr_rects = []
                pg_unocr = 0
                for img in imgs[:12]:
                    try:
                        for ir in page.get_image_rects(img[0]):
                            if ir.width < 40.0 or ir.height < 28.0:
                                continue
                            if not any((ir & orct).get_area() > 2.0 for orct in ocr_rects):
                                pg_unocr += 1
                    except Exception:
                        pass
                if pg_unocr > 0:
                    unocr_pages.append(p_idx + 1)
                    unocr_count += pg_unocr

            if len(hits) >= 1500:
                break

        return {
            'success': True,
            'hits': hits,
            'totalHits': len(hits),
            'unOcrImagePages': unocr_pages,
            'unOcrImageCount': unocr_count,
        }
    finally:
        doc.close()


def search_replace_pdf(pdf_bytes: bytes, find_text: str, replace_text: str, match_case: bool = False, target_page=None, target_occurrence=None, password=None):
    if not find_text:
        return {'success': False, 'error': 'Search term cannot be empty.'}

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        pages_to_scan = [int(target_page)] if target_page is not None else list(range(len(doc)))
        replacements = 0

        for p_idx in pages_to_scan:
            if p_idx < 0 or p_idx >= len(doc):
                continue
            page = doc[p_idx]
            quads = page.search_for(find_text, flags=fitz.TEXT_DEHYPHENATE)
            if not quads:
                continue

            # Filter case-sensitive matches when requested
            matched_rects = []
            for rect in quads:
                if match_case:
                    snippet = page.get_text("text", clip=rect + (-1, -1, 1, 1))
                    if find_text not in snippet:
                        continue
                matched_rects.append(rect)

            if target_occurrence is not None:
                occ = int(target_occurrence)
                if 0 <= occ < len(matched_rects):
                    matched_rects = [matched_rects[occ]]
                else:
                    matched_rects = []

            if not matched_rects:
                continue

            # Collect original font size & color from overlapping spans before
            text_dict = page.get_text("dict") or {}
            all_spans = []
            for blk in text_dict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    for sp in ln.get("spans", []):
                        all_spans.append(sp)

            jobs = []
            for r in matched_rects:
                best_sp = None
                best_overlap = 0.0
                for sp in all_spans:
                    sr = fitz.Rect(sp["bbox"])
                    inter = (sr & r).get_area()
                    if inter > best_overlap:
                        best_overlap = inter
                        best_sp = sp
                fs = float(best_sp.get("size", 11.0)) if best_sp else max(8.0, r.height * 0.8)
                col_int = int(best_sp.get("color", 0)) if best_sp else 0
                rgb = (((col_int >> 16) & 255) / 255.0, ((col_int >> 8) & 255) / 255.0, (col_int & 255) / 255.0)
                flags = int(best_sp.get("flags", 0)) if best_sp else 0
                is_bold = bool(flags & (1 << 4))
                is_italic = bool(flags & (1 << 1))
                fname = "hebo" if (is_bold and not is_italic) else ("heit" if (is_italic and not is_bold) else ("hebi" if (is_bold and is_italic) else "helv"))
                origin_y = float(best_sp["origin"][1]) if (best_sp and best_sp.get("origin")) else (r.y1 - max(1.5, r.height * 0.18))
                jobs.append((r, fs, rgb, fname, origin_y))
                # Use fill=None (transparent text-only redaction) so dark
                page.add_redact_annot(fitz.Rect(r.x0 - 0.5, r.y0 + 0.3, r.x1 + 0.5, r.y1 - 0.3), fill=None)

            no_gfx_sr = getattr(fitz, 'PDF_REDACT_LINE_ART_NONE', 0)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=no_gfx_sr)

            for r, fs, rgb, fname, origin_y in jobs:
                if replace_text:
                    page.insert_text(
                        fitz.Point(r.x0, origin_y),
                        replace_text,
                        fontsize=fs,
                        fontname=fname,
                        color=rgb,
                        render_mode=0,
                        overlay=True,
                    )
                replacements += 1

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'replacementsCount': replacements,
        }
    finally:
        doc.close()


# FEATURE 10B: BATCH MULTI-PDF STUDIO

def batch_process_pdfs(files_list: list, operation: str, options: dict):
    if not files_list:
        return {'success': False, 'error': 'Please upload at least one PDF file for batch processing.'}

    op = str(operation or 'compress').lower()
    opts = options or {}
    zip_buf = io.BytesIO()
    results = []

    with zipfile.ZipFile(zip_buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        used_names = set()
        for idx, item in enumerate(files_list):
            fname = os.path.basename(str(item.get('filename') or f"document_{idx+1}.pdf"))
            fname = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', fname).strip() or f"document_{idx+1}.pdf"
            if not fname.lower().endswith('.pdf'):
                fname += '.pdf'
            raw_bytes = _decode_b64_bytes(item.get('pdfBase64') or '')
            orig_len = len(raw_bytes)
            if not raw_bytes:
                results.append({'filename': fname, 'success': False, 'origBytes': 0, 'newBytes': 0, 'message': 'Empty file'})
                continue

            try:
                out_bytes = raw_bytes
                msg = 'Processed'
                if op == 'flatten':
                    r = flatten_sanitize(raw_bytes, opts)
                    out_bytes = _decode_b64_bytes(r['updatedPdfBase64'])
                    msg = '; '.join(r.get('summary') or ['Flattened & sanitized'])
                elif op == 'headers':
                    cfg = dict(opts)
                    cfg['filename'] = fname
                    r = apply_headers_footers(raw_bytes, cfg)
                    out_bytes = _decode_b64_bytes(r['updatedPdfBase64'])
                    msg = f"Applied headers/footers on {r.get('pagesModified', 0)} page(s)"
                elif op == 'watermark':
                    doc = _open_pdf_bytes(raw_bytes)
                    wm_text = str(opts.get('text') or 'CONFIDENTIAL')
                    wm_color = _parse_hex_color(opts.get('color', '#94a3b8'), (0.58, 0.64, 0.72))
                    wm_size = max(16.0, min(96.0, float(opts.get('size', 44) or 44)))
                    for page in doc:
                        cx = page.rect.width / 2.0
                        cy = page.rect.height / 2.0
                        tw = fitz.get_text_length(wm_text, fontname="hebo", fontsize=wm_size)
                        pt = fitz.Point(cx - tw / 2.0, cy)
                        page.insert_text(
                            pt, wm_text, fontsize=wm_size, fontname="hebo",
                            color=wm_color, morph=(fitz.Point(cx, cy), fitz.Matrix(35)),
                            fill_opacity=max(0.08, min(0.8, float(opts.get('opacity', 0.22) or 0.22))),
                            overlay=True,
                        )
                    out_bytes = _save_pdf_bytes(doc, garbage=1)
                    doc.close()
                    msg = f'Stamped watermark "{wm_text}"'
                elif op == 'ocr':
                    r = ocr_pdf(raw_bytes, page_range='all', language=opts.get('language', 'eng'), auto_deskew=bool(opts.get('autoDeskew', False)))
                    if not r.get('success'):
                        raise RuntimeError(r.get('error', 'OCR failed'))
                    out_bytes = _decode_b64_bytes(r['updatedPdfBase64'])
                    msg = f"OCR recognized {r.get('wordsRecognized', 0)} word(s)"
                else:
                    # Default: Smart Compress
                    if compress_mod is not None and hasattr(compress_mod, 'compress_pdf_document'):
                        with tempfile.TemporaryDirectory(prefix="pdfeditor_batch_") as tmpd:
                            in_p = os.path.join(tmpd, "in.pdf")
                            out_p = os.path.join(tmpd, "out.pdf")
                            with open(in_p, 'wb') as f_in:
                                f_in.write(raw_bytes)
                            compress_mod.compress_pdf_document(
                                in_p, out_p,
                                quality=str(opts.get('quality') or 'medium'),
                                color_mode=str(opts.get('colorMode') or 'original'),
                                dpi=int(opts.get('dpi', 144) or 144),
                            )
                            if os.path.exists(out_p):
                                with open(out_p, 'rb') as f_out:
                                    cand = f_out.read()
                                out_bytes = cand if len(cand) < orig_len else raw_bytes
                        msg = f"Compressed {orig_len // 1024} KB -> {len(out_bytes) // 1024} KB"
                    else:
                        doc = _open_pdf_bytes(raw_bytes)
                        out_bytes = _save_pdf_bytes(doc, garbage=4, clean=True)
                        doc.close()
                        msg = f"Optimized {orig_len // 1024} KB -> {len(out_bytes) // 1024} KB"

                out_name = fname
                if out_name in used_names:
                    stem, ext = os.path.splitext(fname)
                    out_name = f"{stem}_{idx+1}{ext}"
                used_names.add(out_name)
                zf.writestr(out_name, out_bytes)
                results.append({
                    'filename': out_name,
                    'success': True,
                    'origBytes': orig_len,
                    'newBytes': len(out_bytes),
                    'message': msg,
                })
            except Exception as exc:
                results.append({
                    'filename': fname,
                    'success': False,
                    'origBytes': orig_len,
                    'newBytes': 0,
                    'message': str(exc),
                })

    return {
        'success': True,
        'zipFilename': f"batch_{op}_{len(files_list)}_pdfs.zip",
        'zipBase64': base64.b64encode(zip_buf.getvalue()).decode('ascii'),
        'results': results,
    }


# FEATURE 11: ENHANCE QUALITY SUITE

def _extract_xref_pil_rgba(doc, xref: int):
    """Safely extracts an image XRef as PIL Image (RGB or RGBA with smask preserved), resilient to truncated streams."""
    from PIL import ImageFile
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    img_meta = doc.extract_image(xref) or {}
    try:
        base_pix = fitz.Pixmap(doc, xref)
    except Exception:
        raw_img = img_meta.get("image")
        if not raw_img:
            raise
        pil_fb = Image.open(io.BytesIO(raw_img))
        pil_fb.load()
        if pil_fb.mode not in ("RGB", "RGBA"):
            pil_fb = pil_fb.convert("RGBA" if "A" in pil_fb.mode else "RGB")
        return pil_fb, (pil_fb.mode == "RGBA"), str(img_meta.get("ext") or "png").lower()
    smask_xref = int(img_meta.get("smask", 0) or 0)
    has_alpha = False
    if smask_xref > 0:
        try:
            mask_pix = fitz.Pixmap(doc, smask_xref)
            pix = fitz.Pixmap(base_pix, mask_pix)
            has_alpha = True
        except Exception:
            pix = base_pix
    else:
        pix = base_pix

    if pix.colorspace and pix.colorspace.n >= 4:
        pix = fitz.Pixmap(fitz.csRGB, pix)
        has_alpha = bool(pix.alpha)
    elif pix.n == 1:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    elif pix.n == 2:
        pix = fitz.Pixmap(fitz.csRGB, pix)
        has_alpha = True
    else:
        has_alpha = bool(pix.alpha)

    mode = "RGBA" if pix.alpha else "RGB"
    pil_img = Image.frombytes(mode, [pix.width, pix.height], pix.samples)
    return pil_img, (mode == "RGBA"), str(img_meta.get("ext") or "png").lower()


_PIL_LANCZOS = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC)


def _sanitize_image_xref(doc, xref: int, target_colorspace: str = "/DeviceRGB") -> int:
    """
    Repairs PyMuPDF page.replace_image() / xref_copy() dictionary defects that break
    strict PDF viewers (especially Adobe Acrobat Reader, Foxit, and pdf-lib re-saves):
      1. Fixes '/Interpolate null' (illegal per ISO 32000-1 Table 89 — must be boolean) -> '/Interpolate true'
      2. Replaces synthetic MuPDF '[ /ICCBased ... ]' profiles with clean '/DeviceRGB' (or '/DeviceGray')
      3. Strips any stray '<Key> null' entries from the Image XObject (and its /SMask if present)
    Returns number of defects fixed on this xref.
    """
    fixed = 0
    if xref <= 0 or not doc.xref_is_image(xref):
        return 0
    try:
        raw_before = doc.xref_object(xref, compressed=False) or ""
        # 1. Fix /Interpolate null (or missing/non-boolean) -> valid boolean true
        tp_i, val_i = doc.xref_get_key(xref, "Interpolate")
        if tp_i == "null" or val_i == "null" or tp_i not in ("bool", "none"):
            doc.xref_set_key(xref, "Interpolate", "true")
            fixed += 1
        elif tp_i == "none":
            doc.xref_set_key(xref, "Interpolate", "true")

        # 2. Replace indirect /ICCBased ColorSpace injected by PyMuPDF
        if target_colorspace:
            tp_cs, val_cs = doc.xref_get_key(xref, "ColorSpace")
            if tp_cs in ("xref", "array") and ("ICCBased" in val_cs or tp_cs == "xref"):
                try:
                    cs_resolved = doc.xref_object(int(val_cs.split()[0])) if tp_cs == "xref" else val_cs
                except Exception:
                    cs_resolved = val_cs
                if "ICCBased" in str(cs_resolved):
                    doc.xref_set_key(xref, "ColorSpace", target_colorspace)
                    fixed += 1

        # 3. Strip any remaining keys whose value is literally 'null' without
        keys = doc.xref_get_keys(xref)
        has_null_key = False
        kept_entries = []
        for k in keys:
            tp, val = doc.xref_get_key(xref, k)
            if tp == "null" or val == "null":
                has_null_key = True
                fixed += 1
                continue
            kept_entries.append(f"/{k} {val}")
        if has_null_key and kept_entries:
            doc.update_object(xref, "<< " + " ".join(kept_entries) + " >>")

        # 4. Sanitize attached /SMask XObject (if RGBA transparency mask exists)
        tp_sm, val_sm = doc.xref_get_key(xref, "SMask")
        if tp_sm == "xref":
            try:
                sm_xr = int(val_sm.split()[0])
                if sm_xr > 0 and doc.xref_is_image(sm_xr):
                    fixed += _sanitize_image_xref(doc, sm_xr, target_colorspace="/DeviceGray")
            except Exception:
                pass
    except Exception as exc:
        LOGGER.debug("Sanitize image xref %s notice: %s", xref, exc)
    return fixed


def _replace_image_cleanly(doc, page, xref: int, pil_img: Image.Image, has_alpha: bool = False, prefer_png: bool = False):
    """Replaces an image XRef in place and guarantees ISO 32000-1 Adobe Acrobat compatibility."""
    enh_bytes = _encode_pil_for_pdf(pil_img, has_alpha=has_alpha, prefer_png=prefer_png)
    page.replace_image(xref, stream=enh_bytes)
    target_cs = "/DeviceGray" if (not has_alpha and pil_img.mode == "L") else "/DeviceRGB"
    _sanitize_image_xref(doc, xref, target_colorspace=target_cs)


def _encode_pil_for_pdf(pil_img: Image.Image, has_alpha: bool = False, prefer_png: bool = False) -> bytes:
    """
    Robustly encodes a PIL Image to PNG or JPEG bytes without triggering Pillow's
    'broken data stream when writing image file' MAXBLOCK overflow on large/upscaled images.
    """
    ImageFile.MAXBLOCK = max(getattr(ImageFile, 'MAXBLOCK', 65536), 8 * 1024 * 1024)
    if has_alpha or pil_img.mode == "RGBA" or prefer_png:
        out_im = pil_img if pil_img.mode in ("RGB", "RGBA") else pil_img.convert("RGB")
        try:
            buf = io.BytesIO()
            out_im.save(buf, format="PNG", compress_level=6)
            return buf.getvalue()
        except OSError:
            buf = io.BytesIO()
            out_im.copy().save(buf, format="PNG", compress_level=3, optimize=False)
            return buf.getvalue()
    else:
        out_im = pil_img.convert("RGB") if pil_img.mode != "RGB" else pil_img
        try:
            buf = io.BytesIO()
            out_im.save(buf, format="JPEG", quality=92, subsampling=0)
            return buf.getvalue()
        except OSError:
            # Safe fallback: non-optimized JPEG, or lossless PNG if JPEG encoder
            try:
                buf = io.BytesIO()
                out_im.copy().save(buf, format="JPEG", quality=90, optimize=False)
                return buf.getvalue()
            except OSError:
                buf = io.BytesIO()
                out_im.copy().save(buf, format="PNG", compress_level=3)
                return buf.getvalue()


def _is_text_like_raster(rgb_arr) -> bool:
    """Heuristically distinguishes text/document scans & screenshots from natural photographs."""
    if np is None or cv2 is None or rgb_arr is None or rgb_arr.size == 0:
        return False
    h, w = rgb_arr.shape[:2]
    if h < 24 or w < 24:
        return False
    scale = min(1.0, 512.0 / max(h, w))
    small = cv2.resize(rgb_arr, (max(16, int(w * scale)), max(16, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb_arr
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    bright_ratio = float(np.mean(gray > 195))
    dark_ratio = float(np.mean(gray < 115))
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    low_sat_ratio = float(np.mean(hsv[:, :, 1] < 45))
    # Document/text images have mostly bright neutral paper + sharp dark
    if bright_ratio >= 0.45 and low_sat_ratio >= 0.60 and 0.004 <= dark_ratio <= 0.45:
        return True
    # Also detect screenshots with light UI background and sharp bimodal
    edges = cv2.Canny(gray, 70, 170)
    edge_ratio = float(np.mean(edges > 0))
    return bright_ratio >= 0.38 and low_sat_ratio >= 0.55 and edge_ratio >= 0.025


def _sharpen_and_smooth_raster_text(pil_img: Image.Image, strength: str = "balanced") -> tuple:
    """
    Smoothens dotted/broken/pixelated raster text without altering fonts:
      1. Smart Lanczos super-resolution upscaling (up to 2x, capped at 3200px)
      2. Edge-preserving bilateral de-noising (eliminates JPEG ringing around glyphs)
      3. Gentle ink-only morphological closing (reconnects dotted/broken strokes)
      4. Adaptive unsharp-mask edge sharpening for razor-crisp character edges
    Returns (enhanced_pil, methods_used_list)
    """
    has_alpha = pil_img.mode == "RGBA"
    alpha_band = pil_img.split()[3] if has_alpha else None
    rgb_im = pil_img.convert("RGB")
    methods = []

    if np is None or cv2 is None:
        from PIL import ImageFilter
        out = rgb_im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=135, threshold=2))
        methods.append("PIL unsharp mask")
        if has_alpha and alpha_band is not None:
            out.putalpha(alpha_band)
        return out, methods

    arr = np.array(rgb_im, dtype=np.uint8)
    h, w = arr.shape[:2]

    # 1. Super-resolution upscaling for low/medium-res raster text
    max_side = max(h, w)
    if max_side < 2200:
        up_factor = 2.0 if max_side <= 1400 else min(2.0, 2600.0 / max_side)
        if up_factor > 1.15:
            nw = min(3200, int(round(w * up_factor)))
            nh = min(3200, int(round(h * up_factor)))
            arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
            if has_alpha and alpha_band is not None:
                alpha_band = alpha_band.resize((nw, nh), _PIL_LANCZOS)
            methods.append(f"{up_factor:.1f}x Lanczos upscale")

    # 2. Edge-preserving bilateral smoothing
    sigma_c = {"gentle": 18, "balanced": 28, "strong": 38}.get(strength, 28)
    arr = cv2.bilateralFilter(arr, d=5, sigmaColor=sigma_c, sigmaSpace=sigma_c)
    methods.append("edge-preserving bilateral smoothing")

    # 3. Gentle stroke-repair on dark text pixels
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
    l_ch = lab[:, :, 0]
    if strength in ("balanced", "strong"):
        # Morphological erosion on L-channel darkens 1px gaps inside dark strokes
        k_sz = 2 if strength == "balanced" else 3
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
        closed_dark = cv2.erode(l_ch, kernel, iterations=1)
        # Apply gently only where pixels are near dark strokes
        dark_mask = (l_ch < 175).astype(np.float32)
        blend_w = 0.22 if strength == "balanced" else 0.35
        l_repaired = l_ch.astype(np.float32) * (1.0 - dark_mask * blend_w) + closed_dark.astype(np.float32) * (dark_mask * blend_w)
        l_ch = np.clip(l_repaired, 0, 255).astype(np.uint8)
        methods.append("broken-stroke repair")

    # 4. Crisp unsharp masking on luminance channel (avoids color fringing)
    amt = {"gentle": 0.75, "balanced": 1.25, "strong": 1.7}.get(strength, 1.25)
    blur_l = cv2.GaussianBlur(l_ch, (0, 0), sigmaX=1.15)
    sharp_l = cv2.addWeighted(l_ch, 1.0 + amt, blur_l, -amt, 0)
    lab[:, :, 0] = np.clip(sharp_l, 0, 255).astype(np.uint8)
    out_rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    methods.append("luminance unsharp sharpening")

    out_im = Image.fromarray(out_rgb, mode="RGB")
    if has_alpha and alpha_band is not None:
        out_im.putalpha(alpha_band)
    return out_im, methods


def _enhance_embedded_image_pil(
    pil_img: Image.Image,
    eff_dpi: float = 150.0,
    strength: str = "balanced",
    bg_cleanup: bool = True,
    upscale_denoise: bool = True,
) -> tuple:
    """
    Multi-step image quality enhancer for both photos/diagrams and scanned document pages.
    Returns (enhanced_pil, applied_steps_list, prefer_png_bool)
    """
    has_alpha = pil_img.mode == "RGBA"
    alpha_band = pil_img.split()[3] if has_alpha else None
    rgb_im = pil_img.convert("RGB")
    applied = []

    if np is None or cv2 is None:
        from PIL import ImageEnhance, ImageFilter
        out = ImageEnhance.Contrast(rgb_im).enhance(1.12)
        out = out.filter(ImageFilter.UnsharpMask(radius=1.1, percent=125, threshold=2))
        applied.append("contrast & sharpen")
        if has_alpha and alpha_band is not None:
            out.putalpha(alpha_band)
        return out, applied, has_alpha

    arr = np.array(rgb_im, dtype=np.uint8)
    h, w = arr.shape[:2]
    is_doc_like = _is_text_like_raster(arr)

    # 1. Background shadow cleanup on document/scan images
    if bg_cleanup and is_doc_like:
        cleaned_pil = _clean_scan_illumination(Image.fromarray(arr, mode="RGB"))
        clean_arr = np.array(cleaned_pil, dtype=np.uint8)
        # Blend by strength so 'gentle' stays subtle while
        mix = {"gentle": 0.55, "balanced": 0.85, "strong": 1.0}.get(strength, 0.85)
        arr = np.clip(arr.astype(np.float32) * (1.0 - mix) + clean_arr.astype(np.float32) * mix, 0, 255).astype(np.uint8)
        applied.append("background shadow cleanup")

    # 2. De-noising & dust/speckle removal
    if upscale_denoise:
        max_dim = max(h, w)
        if max_dim <= 1600:
            h_den = {"gentle": 3, "balanced": 5, "strong": 7}.get(strength, 5)
            arr = cv2.fastNlMeansDenoisingColored(arr, None, h_den, h_den, 7, 15)
            applied.append("de-noising & speckle removal")
        else:
            sc_bil = {"gentle": 20, "balanced": 32, "strong": 44}.get(strength, 32)
            arr = cv2.bilateralFilter(arr, d=5, sigmaColor=sc_bil, sigmaSpace=sc_bil)
            applied.append("fast edge-preserving de-noising")

    # 3. Smart upscaling on low-resolution images
    if upscale_denoise and (eff_dpi < 165.0 or max(h, w) < 900) and max(h, w) < 1800:
        up_scale = 2.0 if (eff_dpi < 115.0 or max(h, w) < 650) else 1.5
        nw = min(2800, int(round(w * up_scale)))
        nh = min(2800, int(round(h * up_scale)))
        if nw > w + 16 or nh > h + 16:
            arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
            if has_alpha and alpha_band is not None:
                alpha_band = alpha_band.resize((nw, nh), _PIL_LANCZOS)
            applied.append(f"{up_scale:.1f}x smart upscale")

    # 4. CLAHE local contrast + unsharp mask sharpening on Lab L-channel
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
    l_ch = lab[:, :, 0]
    clip_lim = {"gentle": 1.3, "balanced": 1.8, "strong": 2.4}.get(strength, 1.8)
    clahe = cv2.createCLAHE(clipLimit=clip_lim, tileGridSize=(8, 8))
    l_clahe = clahe.apply(l_ch)
    # Blend CLAHE smoothly so photos & documents both look natural, never
    c_mix = 0.35 if is_doc_like else (0.40 if strength == "gentle" else (0.55 if strength == "balanced" else 0.72))
    l_out = np.clip(l_ch.astype(np.float32) * (1.0 - c_mix) + l_clahe.astype(np.float32) * c_mix, 0, 255).astype(np.uint8)

    sharp_amt = {"gentle": 0.6, "balanced": 1.0, "strong": 1.45}.get(strength, 1.0)
    blur_l = cv2.GaussianBlur(l_out, (0, 0), sigmaX=1.2)
    l_sharp = cv2.addWeighted(l_out, 1.0 + sharp_amt, blur_l, -sharp_amt, 0)
    lab[:, :, 0] = np.clip(l_sharp, 0, 255).astype(np.uint8)
    out_rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    applied.append("contrast & edge sharpening")

    out_im = Image.fromarray(out_rgb, mode="RGB")
    if has_alpha and alpha_band is not None:
        out_im.putalpha(alpha_band)
    return out_im, applied, (has_alpha or is_doc_like)


def enhance_pdf_stage(pdf_bytes: bytes, stage: str, options: dict = None, password: str = None) -> dict:
    """
    Executes one modular stage of the Enhance Quality pipeline:
      - 'review_errors'      : Structural PDF audit & automatic stream/XRef/CropBox repair
      - 'smoothen_fonts'     : Preserves 100% original fonts; cleans vector streams & sharpens/smooths raster text
      - 'enhance_images'     : De-noise, shadow cleanup, smart upscaling, contrast, sharpening, optional deskew/trim
      - 'uniformity_profile' : Extracts dominant document font, size, color, stroke & background profile
    """
    opts = options if isinstance(options, dict) else {}
    strength = str(opts.get('strength') or 'balanced').strip().lower()
    if strength not in ('gentle', 'balanced', 'strong'):
        strength = 'balanced'

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total_pages = len(doc)
        if total_pages == 0:
            return {'success': False, 'error': 'Document contains 0 pages.'}

        page_range_opt = str(opts.get('pageRange') or 'all').strip() or 'all'
        current_page_idx = int(opts.get('currentPageIndex', 0) or 0)
        target_indices = _parse_page_range(page_range_opt, total_pages, current_page_idx)
        if not target_indices:
            return {'success': False, 'error': f"No pages matched selected range '{page_range_opt}'."}
        target_count = len(target_indices)
        scope_label = (
            f"Page {target_indices[0] + 1}" if target_count == 1
            else (f"all {total_pages} page(s)" if target_count == total_pages else f"{target_count} selected page(s)")
        )

        # STAGE A: REVIEW DOCUMENT FOR ERRORS & AUTO-REPAIR
        if stage == 'review_errors':
            errors_found = 0
            errors_fixed = 0
            issues = []
            repaired = []
            failures = []

            # 1. Validate XRef table & detect orphan/broken objects
            xref_len = doc.xref_length()
            broken_xrefs = 0
            for xr in range(1, xref_len):
                try:
                    _ = doc.xref_object(xr, compressed=True)
                except Exception:
                    broken_xrefs += 1
            if broken_xrefs > 0:
                errors_found += broken_xrefs
                issues.append(f"{broken_xrefs} malformed XRef object(s) detected")

            # 2. Check & repair page boxes, content streams, invalid annotations
            streams_cleaned = 0
            cropbox_fixed = 0
            bad_annots_removed = 0
            missing_tounicode = 0
            corrupt_images = 0
            checked_img_xrefs = set()

            for p_idx in target_indices:
                page = doc[p_idx]
                # 2a. MediaBox / CropBox validity
                try:
                    mb = page.mediabox
                    cb = page.cropbox
                    if cb.is_empty or cb.width < 10 or cb.height < 10 or (cb.x0 < mb.x0 - 2 or cb.y0 < mb.y0 - 2 or cb.x1 > mb.x1 + 2 or cb.y1 > mb.y1 + 2):
                        errors_found += 1
                        page.set_cropbox(mb)
                        errors_fixed += 1
                        cropbox_fixed += 1
                except Exception as ex_box:
                    errors_found += 1
                    failures.append(f"Page {p_idx + 1} box check: {str(ex_box)[:60]}")

                # 2b. Clean & sanitize page content streams
                try:
                    page.clean_contents(sanitize=True)
                    streams_cleaned += 1
                except Exception as ex_cln:
                    errors_found += 1
                    failures.append(f"Page {p_idx + 1} stream repair failed: {str(ex_cln)[:60]}")

                # 2c. Validate annotations (remove zero-size / broken rects)
                try:
                    for annot in list(page.annots() or []):
                        ar = annot.rect
                        if ar.is_empty or not (math.isfinite(ar.x0) and math.isfinite(ar.y0) and math.isfinite(ar.x1) and math.isfinite(ar.y1)):
                            errors_found += 1
                            page.delete_annot(annot)
                            errors_fixed += 1
                            bad_annots_removed += 1
                except Exception:
                    pass

                # 2d. Inspect embedded fonts for missing Unicode mapping (warning only
                try:
                    for f_rec in doc.get_page_fonts(p_idx):
                        f_xref = f_rec[0]
                        if f_xref > 0:
                            obj_s = doc.xref_object(f_xref, compressed=True) or ""
                            if "/ToUnicode" not in obj_s and "/Encoding" not in obj_s and "/Subtype /Type1" not in obj_s:
                                missing_tounicode += 1
                except Exception:
                    pass

                # 2e. Inspect embedded image streams for corruption or invalid
                try:
                    for img_t in page.get_images(full=True):
                        ix = img_t[0]
                        if ix in checked_img_xrefs:
                            continue
                        checked_img_xrefs.add(ix)
                        info = doc.extract_image(ix)
                        if not info or not info.get("image") or int(info.get("width", 0)) <= 0 or int(info.get("height", 0)) <= 0:
                            errors_found += 1
                            corrupt_images += 1
                            failures.append(f"Corrupt image stream xref {ix} on Page {p_idx + 1}")
                        else:
                            # Auto-repair invalid '/Interpolate null' or stray null keys on Image
                            raw_img_obj = doc.xref_object(ix, compressed=False) or ""
                            if " null" in raw_img_obj:
                                errors_found += 1
                                img_cs = "/DeviceGray" if int(info.get("colorspace", 3) or 3) == 1 else "/DeviceRGB"
                                if _sanitize_image_xref(doc, ix, target_colorspace=img_cs) > 0:
                                    errors_fixed += 1
                                    repaired.append(f"Repaired invalid image metadata on xref {ix} (Page {p_idx + 1})")
                except Exception:
                    pass

            # Rebuild clean deduplicated XRef table & strip orphan objects
            orig_size = len(pdf_bytes)
            out_bytes = _save_pdf_bytes(doc, garbage=4, clean=True)
            new_size = len(out_bytes)
            if broken_xrefs > 0:
                # Re-verify XRef health after garbage=4 rebuild
                v_doc = _open_pdf_bytes(out_bytes, password)
                try:
                    post_broken = 0
                    for xr in range(1, v_doc.xref_length()):
                        try:
                            _ = v_doc.xref_object(xr, compressed=True)
                        except Exception:
                            post_broken += 1
                    repaired_xr = max(0, broken_xrefs - post_broken)
                    errors_fixed += repaired_xr
                    if repaired_xr > 0:
                        repaired.append(f"Rebuilt {repaired_xr} broken XRef object(s)")
                    if post_broken > 0:
                        failures.append(f"{post_broken} XRef(s) could not be rebuilt")
                finally:
                    v_doc.close()

            if cropbox_fixed > 0:
                repaired.append(f"Repaired {cropbox_fixed} invalid CropBox boundary(ies)")
            if bad_annots_removed > 0:
                repaired.append(f"Removed {bad_annots_removed} broken zero-area annotation(s)")
            repaired.append(f"Audited & sanitized {streams_cleaned}/{target_count} page stream(s) ({scope_label}) + XRef table ({orig_size // 1024} KB -> {new_size // 1024} KB)")
            if missing_tounicode > 0:
                issues.append(f"{missing_tounicode} legacy font ref(s) lack Unicode map (visuals intact)")

            unfixed = max(0, errors_found - errors_fixed)
            if unfixed == 0 and not failures:
                pct = 100
                st_flag = 'success'
            elif errors_fixed > 0 or streams_cleaned == target_count:
                pct = max(60, min(95, int(round(100.0 * (target_count + errors_fixed) / max(1, target_count + errors_found)))))
                st_flag = 'partial'
            else:
                pct = 40
                st_flag = 'failed'

            if errors_found == 0:
                summary = f"Document healthy — 0 critical errors across {scope_label}; sanitized streams & XRef table."
            else:
                summary = f"Found {errors_found} error(s), auto-repaired {errors_fixed} across {scope_label}."

            return {
                'success': True,
                'stage': 'review_errors',
                'status': st_flag,
                'percent': pct,
                'errorsFound': errors_found,
                'errorsFixed': errors_fixed,
                'warningsCount': len(issues),
                'repairedItems': repaired,
                'issues': issues,
                'failures': failures,
                'summary': summary,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            }

        # STAGE B: SMOOTHEN FONTS & SHARPEN TEXT (ZERO FONT CHANGES)
        if stage == 'smoothen_fonts':
            vector_pages = 0
            preserved_fonts = set()
            raster_imgs_found = 0
            raster_imgs_smoothed = 0
            processed_xrefs = set()
            methods_set = []
            failures = []
            scanned_pages_needing_ocr = []

            for p_idx in target_indices:
                page = doc[p_idx]
                # Preserve all existing vector fonts 100% untouched
                for f_rec in doc.get_page_fonts(p_idx):
                    if f_rec[3]:
                        preserved_fonts.add(str(f_rec[3]))
                txt_len = len((page.get_text("text") or "").strip())
                if txt_len > 10:
                    vector_pages += 1
                    try:
                        page.clean_contents(sanitize=True)
                    except Exception as ex_vc:
                        failures.append(f"Page {p_idx + 1} vector stream cleanup: {str(ex_vc)[:55]}")

                # Inspect images on this page for raster/scanned/image-embedded text
                img_infos = page.get_image_info(xrefs=True)
                has_large_scan = False
                pw, ph = page.rect.width, page.rect.height
                for item in img_infos:
                    xr = int(item.get('xref', 0) or 0)
                    if xr <= 0 or xr in processed_xrefs:
                        continue
                    bbox = item.get('bbox')
                    if bbox and len(bbox) == 4:
                        bw = abs(bbox[2] - bbox[0])
                        bh = abs(bbox[3] - bbox[1])
                        if bw >= pw * 0.65 and bh >= ph * 0.55:
                            has_large_scan = True
                    try:
                        pil_im, has_alpha, _ = _extract_xref_pil_rgba(doc, xr)
                        if pil_im.width < 32 or pil_im.height < 32:
                            continue
                        rgb_arr = np.array(pil_im.convert("RGB"), dtype=np.uint8) if np is not None else None
                        if _is_text_like_raster(rgb_arr) or has_large_scan:
                            raster_imgs_found += 1
                            processed_xrefs.add(xr)
                            enh_im, m_list = _sharpen_and_smooth_raster_text(pil_im, strength=strength)
                            _replace_image_cleanly(doc, page, xr, enh_im, has_alpha=has_alpha, prefer_png=True)
                            raster_imgs_smoothed += 1
                            for m in m_list:
                                if m not in methods_set:
                                    methods_set.append(m)
                    except Exception as ex_rf:
                        failures.append(f"Image xref {xr} on Page {p_idx + 1}: {str(ex_rf)[:55]}")

                if has_large_scan and txt_len < 25:
                    scanned_pages_needing_ocr.append(p_idx + 1)

            out_bytes = _save_pdf_bytes(doc, garbage=3, clean=True)
            ocr_words_added = 0
            if opts.get('addOcrLayer') and scanned_pages_needing_ocr:
                try:
                    page_range_str = ",".join(str(p) for p in scanned_pages_needing_ocr)
                    ocr_res = ocr_pdf(
                        out_bytes,
                        page_range=page_range_str,
                        language=str(opts.get('language') or 'eng'),
                        auto_deskew=False,
                        password=password,
                    )
                    if ocr_res.get('success') and ocr_res.get('updatedPdfBase64'):
                        out_bytes = _decode_b64_bytes(ocr_res['updatedPdfBase64'])
                        ocr_words_added = int(ocr_res.get('wordsRecognized', 0) or 0)
                        methods_set.append(f"searchable OCR layer ({ocr_words_added} words)")
                except Exception as ex_ocr:
                    failures.append(f"OCR layer skipped: {str(ex_ocr)[:60]}")

            if vector_pages > 0 and "vector stream anti-alias cleanup" not in methods_set:
                methods_set.insert(0, "vector stream anti-alias cleanup")

            total_targets = max(1, vector_pages + raster_imgs_found)
            completed_targets = vector_pages + raster_imgs_smoothed
            pct = 100 if (not failures and completed_targets >= total_targets) else max(
                10, min(98, int(round(100.0 * completed_targets / total_targets)))
            )
            st_flag = 'success' if not failures else ('partial' if completed_targets > 0 else 'failed')
            method_txt = ", ".join(methods_set) if methods_set else "vector font integrity validation"
            summary = (
                f"Preserved {len(preserved_fonts)} original font(s) untouched; "
                f"cleaned {vector_pages} vector text page(s) & smoothed {raster_imgs_smoothed}/{raster_imgs_found} raster text image(s)"
                + (f" + added {ocr_words_added} OCR words." if ocr_words_added > 0 else ".")
            )

            return {
                'success': True,
                'stage': 'smoothen_fonts',
                'status': st_flag,
                'percent': pct,
                'methodApplied': method_txt,
                'fontsPreservedCount': len(preserved_fonts),
                'vectorPagesChecked': vector_pages,
                'rasterImagesFound': raster_imgs_found,
                'rasterImagesSmoothed': raster_imgs_smoothed,
                'ocrWordsAdded': ocr_words_added,
                'failures': failures,
                'summary': summary,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            }

        # STAGE C: IMAGE ENHANCEMENTS
        if stage == 'enhance_images':
            bg_cleanup = bool(opts.get('bgCleanup', True))
            upscale_denoise = bool(opts.get('upscaleDenoise', True))
            deskew_crop = bool(opts.get('deskewCrop', False))

            deskewed_pages = 0
            failures = []
            applied_set = []

            # Optional deskew & dark scan border trimming on SCANNED target pages ONLY
            if deskew_crop:
                try:
                    base_bytes = _save_pdf_bytes(doc, garbage=1)
                    dsk_res = deskew_pages(
                        base_bytes,
                        page_range=page_range_opt,
                        current_page_index=current_page_idx,
                        password=password,
                    )
                    if dsk_res.get('success') and dsk_res.get('updatedPdfBase64') and int(dsk_res.get('deskewedCount', 0) or 0) > 0:
                        doc.close()
                        doc = _open_pdf_bytes(_decode_b64_bytes(dsk_res['updatedPdfBase64']), password)
                        deskewed_pages = int(dsk_res.get('deskewedCount', 0) or 0)
                        applied_set.append(f"auto-deskew & border trim ({deskewed_pages} scanned page(s))")
                except Exception as ex_dk:
                    failures.append(f"Deskew step warning: {str(ex_dk)[:60]}")

            total_imgs = 0
            enhanced_imgs = 0
            skipped_imgs = 0
            failed_imgs = 0
            seen_xrefs = set()

            for p_idx in target_indices:
                if p_idx >= len(doc):
                    continue
                page = doc[p_idx]
                for item in page.get_image_info(xrefs=True):
                    xr = int(item.get('xref', 0) or 0)
                    if xr <= 0 or xr in seen_xrefs:
                        continue
                    seen_xrefs.add(xr)
                    total_imgs += 1
                    try:
                        pil_im, has_alpha, _ = _extract_xref_pil_rgba(doc, xr)
                        if pil_im.width < 16 or pil_im.height < 16:
                            skipped_imgs += 1
                            continue

                        bbox = item.get('bbox')
                        eff_dpi = 150.0
                        if bbox and len(bbox) == 4:
                            bw_in = max(0.05, abs(bbox[2] - bbox[0]) / 72.0)
                            bh_in = max(0.05, abs(bbox[3] - bbox[1]) / 72.0)
                            eff_dpi = min(pil_im.width / bw_in, pil_im.height / bh_in)

                        enh_im, steps_used, pref_png = _enhance_embedded_image_pil(
                            pil_im,
                            eff_dpi=eff_dpi,
                            strength=strength,
                            bg_cleanup=bg_cleanup,
                            upscale_denoise=upscale_denoise,
                        )
                        _replace_image_cleanly(doc, page, xr, enh_im, has_alpha=has_alpha, prefer_png=pref_png)
                        enhanced_imgs += 1
                        for stp in steps_used:
                            if stp not in applied_set:
                                applied_set.append(stp)
                    except Exception as ex_im:
                        failed_imgs += 1
                        failures.append(f"Image xref {xr} (Page {p_idx + 1}): {str(ex_im)[:55]}")

            out_bytes = _save_pdf_bytes(doc, garbage=3, clean=True)
            eligible = max(0, total_imgs - skipped_imgs)
            if total_imgs == 0:
                pct = 100
                st_flag = 'success'
                summary = "No embedded raster images found in this document (100% vector content)."
            else:
                pct = int(round(100.0 * enhanced_imgs / max(1, eligible))) if eligible > 0 else 100
                st_flag = 'success' if failed_imgs == 0 else ('partial' if enhanced_imgs > 0 else 'failed')
                applied_str = ", ".join(applied_set) if applied_set else "quality optimization"
                summary = f"Enhanced {enhanced_imgs}/{eligible} image(s) ({applied_str})" + (
                    f"; {skipped_imgs} tiny mask(s) skipped" if skipped_imgs else ""
                ) + (f"; {failed_imgs} failed." if failed_imgs else ".")

            return {
                'success': True,
                'stage': 'enhance_images',
                'status': st_flag,
                'percent': pct,
                'totalImages': total_imgs,
                'enhancedCount': enhanced_imgs,
                'deskewedPages': deskewed_pages,
                'skippedCount': skipped_imgs,
                'failedCount': failed_imgs,
                'enhancementsApplied': applied_set,
                'failures': failures,
                'summary': summary,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            }

        # STAGE D: DOCUMENT UNIFORMITY PROFILE
        if stage == 'uniformity_profile':
            style_weights = {}
            line_ratios = []
            stroke_widths = []
            stroke_colors = {}
            sample_chars = 0
            bg_samples = []

            scan_indices = target_indices[:15]
            for p_idx in scan_indices:
                page = doc[p_idx]
                try:
                    tdict = page.get_text("dict") or {}
                    for blk in tdict.get("blocks", []):
                        if blk.get("type") != 0:
                            continue
                        prev_line_y = None
                        prev_line_sz = None
                        for ln in blk.get("lines", []):
                            l_spans = ln.get("spans", [])
                            if not l_spans:
                                continue
                            cur_y = float(ln["bbox"][1]) if ln.get("bbox") else None
                            cur_sz = None
                            for sp in l_spans:
                                txt = (sp.get("text") or "").strip()
                                if not txt:
                                    continue
                                n_ch = len(txt)
                                sample_chars += n_ch
                                raw_f = str(sp.get("font") or "Helvetica")
                                sz = round(float(sp.get("size", 11.0) or 11.0) * 2.0) / 2.0
                                if cur_sz is None:
                                    cur_sz = sz
                                c_int = int(sp.get("color", 0) or 0)
                                hex_c = f"#{(c_int >> 16) & 255:02x}{(c_int >> 8) & 255:02x}{c_int & 255:02x}"
                                flags = int(sp.get("flags", 0) or 0)
                                is_b = bool(flags & 16) or ("bold" in raw_f.lower())
                                is_i = bool(flags & 2) or ("italic" in raw_f.lower() or "oblique" in raw_f.lower())
                                # Slightly favor body-size fonts (7..18pt) over giant cover titles
                                body_w = n_ch * (1.5 if 7.5 <= sz <= 16.0 else 0.45)
                                key = (raw_f, sz, hex_c, is_b, is_i)
                                style_weights[key] = style_weights.get(key, 0.0) + body_w
                            if prev_line_y is not None and cur_y is not None and prev_line_sz and prev_line_sz > 4:
                                dy = cur_y - prev_line_y
                                if prev_line_sz * 0.9 <= dy <= prev_line_sz * 2.1:
                                    line_ratios.append(dy / prev_line_sz)
                            prev_line_y = cur_y
                            prev_line_sz = cur_sz
                except Exception:
                    pass

                # Inspect native vector rules/borders for stroke uniformity
                try:
                    for drw in (page.get_drawings() or [])[:200]:
                        sw = drw.get("width")
                        sc = drw.get("color")
                        if sw and 0.35 <= float(sw) <= 5.0:
                            stroke_widths.append(float(sw))
                        if sc and len(sc) >= 3:
                            hx = f"#{int(round(sc[0]*255)):02x}{int(round(sc[1]*255)):02x}{int(round(sc[2]*255)):02x}"
                            stroke_colors[hx] = stroke_colors.get(hx, 0) + 1
                except Exception:
                    pass

                # Sample page corner background color on first 3 pages
                if p_idx < 3 and np is not None:
                    try:
                        pix = page.get_pixmap(dpi=36, alpha=False)
                        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                        corners = np.concatenate([
                            arr[:4, :4].reshape(-1, 3), arr[:4, -4:].reshape(-1, 3),
                            arr[-4:, :4].reshape(-1, 3), arr[-4:, -4:].reshape(-1, 3)
                        ], axis=0)
                        bg_samples.append(np.median(corners, axis=0))
                    except Exception:
                        pass

            if style_weights:
                best_key = max(style_weights.keys(), key=lambda k: style_weights[k])
                raw_font, dom_size, dom_color, dom_bold, dom_italic = best_key
            else:
                raw_font, dom_size, dom_color, dom_bold, dom_italic = ("Helvetica", 11.0, "#111827", False, False)

            clean_font = raw_font.split("+")[-1]
            clean_font = re.sub(r'[-_,](BoldItalic|BoldOblique|Bold|Italic|Oblique|Regular|MT|PSMT|PS)$', '', clean_font, flags=re.I).strip() or "Helvetica"
            dom_lh = round(float(sorted(line_ratios)[len(line_ratios) // 2]), 2) if line_ratios else 1.18
            dom_sw = round(float(sorted(stroke_widths)[len(stroke_widths) // 2]), 2) if stroke_widths else 1.25
            dom_sw = max(0.75, min(3.0, dom_sw))
            dom_sc = max(stroke_colors.keys(), key=lambda k: stroke_colors[k]) if stroke_colors else "#334155"
            if bg_samples and np is not None:
                med_bg = [int(round(v)) for v in np.median(np.array(bg_samples), axis=0)]
            else:
                med_bg = [255, 255, 255]

            profile = {
                'rawPdfFont': raw_font,
                'cleanFont': clean_font,
                'fontSize': dom_size,
                'color': dom_color,
                'isBold': dom_bold,
                'isItalic': dom_italic,
                'lineHeight': dom_lh,
                'strokeWidth': dom_sw,
                'strokeColor': dom_sc,
                'pageBgRgb': med_bg,
                'sampleChars': sample_chars,
            }
            return {
                'success': True,
                'stage': 'uniformity_profile',
                'status': 'success',
                'percent': 100,
                'profile': profile,
                'summary': f"Matched dominant style: {clean_font} {dom_size}pt ({dom_color}), stroke {dom_sw}pt ({dom_sc}).",
            }

        # STAGE E: DOCUMENT UNIFORMITY LAYOUT (ALIGN TABLES/IMAGES & FIX SPACING)
        if stage == 'uniformity_layout':
            table_align = str(opts.get('tableAlign') or '').strip().lower()
            image_align = str(opts.get('imageAlign') or '').strip().lower()
            fix_spacing = bool(opts.get('fixTextSpacing', False))
            margin_pt = 36.0
            tables_moved = 0
            images_moved = 0
            lines_spaced = 0
            failures = []
            mutated_any = False
            ul_t0 = time.monotonic()
            ul_time_budget = max(45.0, float(os.environ.get('PDFEDITOR_ENHANCE_STAGE_BUDGET_SEC', '95')))
            src_snap_cache = None

            for p_idx in target_indices:
                if (time.monotonic() - ul_t0) > ul_time_budget:
                    break
                page = doc[p_idx]
                pw = float(page.rect.width)

                # Run expensive page.find_tables() AT MOST ONCE per page and share
                cached_tables = []
                if table_align in ('left', 'center', 'right') or fix_spacing:
                    try:
                        finder = _safe_find_tables(page)
                        cached_tables = list(finder.tables) if (finder and getattr(finder, 'tables', None)) else []
                    except Exception:
                        cached_tables = []

                if table_align in ('left', 'center', 'right') and cached_tables:
                    try:
                        tables = cached_tables
                        ph = float(page.rect.height)
                        # Only align genuine multi-cell tables
                        def _is_genuine_table(tbl_obj):
                            sub_c = [
                                fitz.Rect(cb) for cb in (getattr(tbl_obj, 'cells', None) or [])
                                if cb and len(cb) == 4 and (cb[2] - cb[0]) >= 18.0 and (cb[3] - cb[1]) >= 12.0
                            ]
                            if len(sub_c) < 4:
                                return False
                            xs = {round(c.x0, 0) for c in sub_c}
                            ys = {round(c.y0, 0) for c in sub_c}
                            return len(xs) >= 2 and len(ys) >= 2
                        real_tables = [tbl for tbl in tables if _is_genuine_table(tbl)]
                        if real_tables:
                            if src_snap_cache is None:
                                src_snap_cache = doc.tobytes(garbage=0)
                            src_snap = src_snap_cache
                            for tbl in real_tables:
                                tb = fitz.Rect(tbl.bbox) & page.rect
                                if tb.width < 24 or tb.height < 24 or tb.width >= pw * 0.88 or tb.height >= ph * 0.85:
                                    continue
                                target_x0 = margin_pt if table_align == 'left' else (max(margin_pt, pw - margin_pt - tb.width) if table_align == 'right' else max(margin_pt, (pw - tb.width) * 0.5))
                                if abs(target_x0 - tb.x0) < 3.0:
                                    continue
                                dst_r = fitz.Rect(target_x0, tb.y0, target_x0 + tb.width, tb.y1)
                                # Safety check: skip shifting if destination overlaps unrelated
                                collides_text = False
                                for _blk in (page.get_text("dict") or {}).get("blocks", []):
                                    if _blk.get("type") != 0:
                                        continue
                                    for _ln in _blk.get("lines", []):
                                        _lb = _ln.get("bbox")
                                        if not _lb:
                                            continue
                                        _lr = fitz.Rect(_lb)
                                        if tb.intersects(_lr):
                                            continue
                                        if dst_r.intersects(_lr):
                                            collides_text = True
                                            break
                                    if collides_text:
                                        break
                                if collides_text:
                                    continue
                                clip_doc = fitz.open(stream=src_snap, filetype='pdf')
                                try:
                                    # Cleanly strip out-of-table content on clip_doc so no neighbor
                                    cp = clip_doc[p_idx]
                                    pr_c = cp.rect
                                    outer_strips = [
                                        fitz.Rect(pr_c.x0, pr_c.y0, pr_c.x1, max(pr_c.y0, tb.y0 - 0.5)),
                                        fitz.Rect(pr_c.x0, min(pr_c.y1, tb.y1 + 0.5), pr_c.x1, pr_c.y1),
                                        fitz.Rect(pr_c.x0, tb.y0, max(pr_c.x0, tb.x0 - 0.5), tb.y1),
                                        fitz.Rect(min(pr_c.x1, tb.x1 + 0.5), tb.y0, pr_c.x1, tb.y1),
                                    ]
                                    for _st in outer_strips:
                                        if _st.width > 0.5 and _st.height > 0.5:
                                            cp.add_redact_annot(_st, fill=None)
                                    gfx_rm = getattr(fitz, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
                                    if gfx_rm is not None:
                                        cp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE, graphics=gfx_rm)
                                    else:
                                        cp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE)

                                    page.add_redact_annot(tb, fill=None)
                                    if gfx_rm is not None:
                                        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=gfx_rm)
                                    else:
                                        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
                                    page.show_pdf_page(dst_r, clip_doc, p_idx, clip=tb, overlay=True)
                                    tables_moved += 1
                                    mutated_any = True
                                finally:
                                    clip_doc.close()
                    except Exception as ex_t:
                        failures.append(f"Table align P{p_idx + 1}: {str(ex_t)[:50]}")

                if image_align in ('left', 'center', 'right'):
                    try:
                        ph = float(page.rect.height)
                        pg_area_ia = max(1.0, pw * ph)
                        # Snapshot non-empty text rects so we never shift an image onto text
                        txt_rects_ia = []
                        for _blk in (page.get_text("dict") or {}).get("blocks", []):
                            if _blk.get("type") == 0 and _blk.get("bbox"):
                                _tr = fitz.Rect(_blk["bbox"])
                                if not _tr.is_empty:
                                    txt_rects_ia.append(_tr)
                        for item in list(page.get_image_info(xrefs=True) or []):
                            xr = int(item.get('xref', 0) or 0)
                            bbox = item.get('bbox')
                            if xr <= 0 or not bbox or len(bbox) != 4:
                                continue
                            raw_ir = fitz.Rect(bbox)
                            # Skip off-page/negative-coord artifacts, tiny icons, full-page
                            if raw_ir.y0 < -2.0 or raw_ir.y1 > ph + 4.0:
                                continue
                            ir = raw_ir & page.rect
                            if ir.width < 24 or ir.height < 24 or ir.width >= pw * 0.82 or ir.height >= ph * 0.75:
                                continue
                            if (ir.width * ir.height) / pg_area_ia >= 0.45:
                                continue
                            target_x0 = margin_pt if image_align == 'left' else (max(margin_pt, pw - margin_pt - ir.width) if image_align == 'right' else max(margin_pt, (pw - ir.width) * 0.5))
                            if abs(target_x0 - ir.x0) < 3.0:
                                continue
                            new_r = fitz.Rect(target_x0, ir.y0, target_x0 + ir.width, ir.y1)
                            # Skip if moving image horizontally would collide with text sitting
                            if any(new_r.intersects(_tr) and not ir.intersects(_tr) for _tr in txt_rects_ia):
                                continue
                            pil_im, has_alpha, _ = _extract_xref_pil_rgba(doc, xr)
                            img_bytes = _encode_pil_for_pdf(pil_im, has_alpha=has_alpha, prefer_png=has_alpha)
                            # Transparent redaction removes ONLY the old image occurrence without
                            page.add_redact_annot(ir, fill=None)
                            no_gfx_ia = getattr(fitz, 'PDF_REDACT_LINE_ART_NONE', 0)
                            keep_txt_ia = getattr(fitz, 'PDF_REDACT_TEXT_NONE', 1)
                            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE, graphics=no_gfx_ia, text=keep_txt_ia)
                            new_xr = page.insert_image(new_r, stream=img_bytes, overlay=True)
                            if new_xr and new_xr > 0:
                                _sanitize_image_xref(doc, new_xr, target_colorspace="/DeviceRGB")
                            images_moved += 1
                            mutated_any = True
                    except Exception as ex_i:
                        failures.append(f"Image align P{p_idx + 1}: {str(ex_i)[:50]}")

                if fix_spacing:
                    try:
                        # Exclude invisible OCR text spans (render_mode == 3) so we NEVER
                        hidden_ocr_rects_fs = []
                        try:
                            for _tr in (page.get_texttrace() or []):
                                if _tr.get("type") == 3 and _tr.get("bbox"):
                                    hidden_ocr_rects_fs.append(fitz.Rect(_tr["bbox"]))
                        except Exception:
                            pass

                        # Reuse table regions already scanned once above so we never
                        table_rects = [
                            fitz.Rect(tb_obj.bbox) for tb_obj in cached_tables
                            if getattr(tb_obj, 'bbox', None)
                        ]

                        # Extract visible word-level tokens with exact geometry, baseline
                        raw_dict = page.get_text("rawdict") or {}
                        word_tokens = []
                        line_uid = 0
                        for blk in raw_dict.get("blocks", []):
                            if blk.get("type") != 0:
                                continue
                            for ln in blk.get("lines", []):
                                line_uid += 1
                                for sp in ln.get("spans", []):
                                    chars = sp.get("chars") or []
                                    if not chars:
                                        continue
                                    sp_bb = sp.get("bbox")
                                    if sp_bb and hidden_ocr_rects_fs:
                                        _sr_chk = fitz.Rect(sp_bb)
                                        if not _sr_chk.is_empty and any((_sr_chk & _hr).get_area() >= 0.45 * _sr_chk.get_area() for _hr in hidden_ocr_rects_fs):
                                            continue
                                    sz = max(5.0, float(sp.get("size", 10.5) or 10.5))
                                    c_int = int(sp.get("color", 0) or 0)
                                    col = (((c_int >> 16) & 255) / 255.0, ((c_int >> 8) & 255) / 255.0, (c_int & 255) / 255.0)
                                    flags = int(sp.get("flags", 0) or 0)
                                    rf = str(sp.get("font") or "")
                                    rfl = rf.lower()
                                    is_b = bool(flags & 16) or ("bold" in rfl)
                                    is_i = bool(flags & 2) or ("italic" in rfl or "oblique" in rfl)
                                    raw_span_str = "".join(c.get("c", "") for c in chars)
                                    has_multi_sp = bool(re.search(r'[ \t]{2,}', raw_span_str))

                                    cur_chars = []
                                    had_leading_sp = False
                                    def _flush_word(ch_list, lead_sp):
                                        if not ch_list:
                                            return
                                        w_txt = "".join(c.get("c", "") for c in ch_list)
                                        if not w_txt.strip():
                                            return
                                        wx0 = min(c["bbox"][0] for c in ch_list)
                                        wy0 = min(c["bbox"][1] for c in ch_list)
                                        wx1 = max(c["bbox"][2] for c in ch_list)
                                        wy1 = max(c["bbox"][3] for c in ch_list)
                                        w_rect_chk = fitz.Rect(wx0, wy0, wx1, wy1)
                                        if any(tr.intersects(w_rect_chk) for tr in table_rects):
                                            return
                                        if hidden_ocr_rects_fs and not w_rect_chk.is_empty:
                                            if any((w_rect_chk & _hr).get_area() >= 0.45 * w_rect_chk.get_area() for _hr in hidden_ocr_rects_fs):
                                                return
                                        fo = ch_list[0].get("origin") or [wx0, wy1 - sz * 0.2]
                                        word_tokens.append({
                                            'text': w_txt,
                                            'x0': float(wx0), 'y0': float(wy0), 'x1': float(wx1), 'y1': float(wy1),
                                            'base_y': float(fo[1]),
                                            'size': sz, 'color': col, 'font': rf,
                                            'is_b': is_b, 'is_i': is_i,
                                            'has_multi_sp': has_multi_sp,
                                            'line_uid': line_uid,
                                            'lead_sp': bool(lead_sp),
                                            'trail_sp': False,
                                        })

                                    for ch in chars:
                                        c_ch = ch.get("c", "")
                                        if c_ch in (' ', '\t', '\u00a0'):
                                            if cur_chars:
                                                _flush_word(cur_chars, had_leading_sp)
                                                if word_tokens:
                                                    word_tokens[-1]['trail_sp'] = True
                                                cur_chars = []
                                            had_leading_sp = True
                                        else:
                                            cur_chars.append(ch)
                                    _flush_word(cur_chars, had_leading_sp)

                        # Cluster words across the entire page into visual lines by baseline Y
                        word_tokens.sort(key=lambda w: (round(w['base_y'], 1), w['x0']))
                        visual_lines = []
                        for wt in word_tokens:
                            placed = False
                            for vl in visual_lines:
                                tol = max(2.4, min(vl['size'], wt['size']) * 0.38)
                                if abs(wt['base_y'] - vl['base_y']) <= tol:
                                    vl['words'].append(wt)
                                    placed = True
                                    break
                            if not placed:
                                visual_lines.append({'base_y': wt['base_y'], 'size': wt['size'], 'words': [wt]})

                        # Resolve exact or closest available font across fonts_cache/, legacy
                        base_dir_cf = os.path.dirname(os.path.abspath(__file__))
                        cache_dirs_cf = [
                            os.environ.get('PDFEDITOR_FONTS_CACHE_DIR') or '',
                            os.path.join(base_dir_cf, 'fonts_cache'),
                            os.path.join(base_dir_cf, 'temp_compression', 'fonts_cache'),
                            os.path.join(base_dir_cf, 'fonts'),
                        ]
                        _uf_cache = {}
                        def _pick_uniform_font(raw_font_name, is_b, is_i):
                            ck = (str(raw_font_name or '').lower(), bool(is_b), bool(is_i))
                            if ck in _uf_cache:
                                return _uf_cache[ck]
                            low = ck[0]
                            # Try server.py's full fonts_cache + Ubuntu/Windows system font
                            try:
                                import sys as _sys_cf
                                srv_mod = _sys_cf.modules.get('__main__') or _sys_cf.modules.get('server')
                                if srv_mod and hasattr(srv_mod, 'find_local_font_file'):
                                    p_loc = srv_mod.find_local_font_file(raw_font_name, is_b, is_i)
                                    if not p_loc and hasattr(srv_mod, 'find_nearest_available_font_file'):
                                        p_loc, _, _ = srv_mod.find_nearest_available_font_file(raw_font_name, is_b, is_i)
                                    if p_loc and os.path.isfile(p_loc):
                                        ah = hashlib.md5(os.path.basename(p_loc).lower().encode('utf-8')).hexdigest()[:8]
                                        alias = f"FUnif_{ah}_{'BI' if (is_b and is_i) else ('B' if is_b else ('I' if is_i else 'R'))}"
                                        res = (alias, p_loc, fitz.Font(fontfile=p_loc))
                                        _uf_cache[ck] = res
                                        return res
                            except Exception:
                                pass
                            if 'times' in low or ('serif' in low and 'sans' not in low):
                                fn = 'tibi' if (is_b and is_i) else ('tibo' if is_b else ('tiit' if is_i else 'tiro'))
                                res = (fn, None, fitz.Font(fn))
                                _uf_cache[ck] = res
                                return res
                            if 'cour' in low or 'mono' in low or 'consola' in low:
                                fn = 'cobi' if (is_b and is_i) else ('cobo' if is_b else ('coit' if is_i else 'cour'))
                                res = (fn, None, fitz.Font(fn))
                                _uf_cache[ck] = res
                                return res
                            # Direct scan of fonts_cache / legacy fonts / Ubuntu system fonts
                            var_tag = 'BoldItalic' if (is_b and is_i) else ('Bold' if is_b else ('Italic' if is_i else 'Regular'))
                            cand_files = []
                            if 'lato' in low:
                                cand_files.append(f"Lato-{var_tag}.ttf")
                            cand_files.extend([f"Carlito-{var_tag}.ttf", f"Arimo-{var_tag}.ttf", f"LiberationSans-{var_tag}.ttf"])
                            for d_c in cache_dirs_cf:
                                if not d_c or not os.path.isdir(d_c):
                                    continue
                                for cf in cand_files:
                                    fp = os.path.join(d_c, cf)
                                    if os.path.isfile(fp):
                                        ah = hashlib.md5(cf.lower().encode('utf-8')).hexdigest()[:8]
                                        res = (f"FUnif_{ah}", fp, fitz.Font(fontfile=fp))
                                        _uf_cache[ck] = res
                                        return res
                            fn = 'hebi' if (is_b and is_i) else ('hebo' if is_b else ('heit' if is_i else 'helv'))
                            res = (fn, None, fitz.Font(fn))
                            _uf_cache[ck] = res
                            return res

                        # Merge intra-word kerning splits (e.g
                        for vl in visual_lines:
                            ws_raw = sorted(vl['words'], key=lambda w: w['x0'])
                            merged_ws = []
                            for w in ws_raw:
                                if merged_ws:
                                    pw = merged_ws[-1]
                                    g = w['x0'] - pw['x1']
                                    sp_est = max(2.0, min(pw['size'], w['size']) * 0.25)
                                    no_explicit_sp = (not pw['trail_sp']) and (not w['lead_sp'])
                                    same_line = (pw['line_uid'] == w['line_uid'])
                                    same_style = (pw['is_b'] == w['is_b'] and pw['is_i'] == w['is_i'] and abs(pw['size'] - w['size']) < 0.25 and pw['color'] == w['color'])
                                    is_punct_attach = (
                                        (w['text'] and w['text'][0] in '.,;:!?)%]}' and -0.6 <= g <= sp_est * 0.35) or
                                        (pw['text'] and pw['text'][-1] in '([{"' and -0.6 <= g <= sp_est * 0.35)
                                    )
                                    if same_line and no_explicit_sp and ((-0.6 <= g <= sp_est * 0.22 and same_style) or is_punct_attach):
                                        if same_style:
                                            pw['text'] += w['text']
                                            pw['x1'] = max(pw['x1'], w['x1'])
                                            pw['y0'] = min(pw['y0'], w['y0'])
                                            pw['y1'] = max(pw['y1'], w['y1'])
                                            pw['trail_sp'] = w['trail_sp']
                                            pw['has_multi_sp'] = pw['has_multi_sp'] or w['has_multi_sp']
                                            continue
                                        else:
                                            w['join_no_space'] = True
                                merged_ws.append(w)
                            vl['words'] = merged_ws

                        # Detect real multi-column tab stops
                        col_stop_counts = {}
                        for vl in visual_lines:
                            ws = vl['words']
                            for idx_w in range(1, len(ws)):
                                if (ws[idx_w]['x0'] - ws[idx_w - 1]['x1']) > 26.0:
                                    bucket = round(ws[idx_w]['x0'] / 4.0) * 4.0
                                    col_stop_counts[bucket] = col_stop_counts.get(bucket, 0) + 1
                        real_col_stops = {bx for bx, cnt in col_stop_counts.items() if cnt >= 3}

                        segments_to_fix = []
                        for vl in visual_lines:
                            ws = vl['words']
                            if len(ws) < 2:
                                continue
                            # Split into prose segments ONLY at genuine column tab stops
                            segs = [[ws[0]]]
                            for idx_w in range(1, len(ws)):
                                prev_w = ws[idx_w - 1]
                                cur_w = ws[idx_w]
                                gap_w = cur_w['x0'] - prev_w['x1']
                                col_jump = max(110.0, max(prev_w['size'], cur_w['size']) * 10.0)
                                at_col_stop = (gap_w > 26.0 and any(abs(cur_w['x0'] - bx) <= 4.0 for bx in real_col_stops))
                                is_kv_gap = (gap_w > 28.0 and prev_w['text'].endswith(':'))
                                if gap_w > col_jump or at_col_stop or is_kv_gap:
                                    segs.append([cur_w])
                                else:
                                    segs[-1].append(cur_w)

                            for seg in segs:
                                if len(seg) < 2:
                                    continue
                                gaps = [
                                    seg[i + 1]['x0'] - seg[i]['x1']
                                    for i in range(len(seg) - 1)
                                    if not seg[i + 1].get('join_no_space')
                                ]
                                if not gaps:
                                    continue
                                med_sz = sorted(w['size'] for w in seg)[len(seg) // 2]
                                _, _, f_ref = _pick_uniform_font(seg[0]['font'], seg[0]['is_b'], seg[0]['is_i'])
                                try:
                                    normal_sp = max(2.0, float(f_ref.text_length(' ', fontsize=med_sz)))
                                except Exception:
                                    normal_sp = max(2.0, med_sz * 0.27)

                                # Only normalize genuinely broken spacing
                                has_wide_gap = any(g > max(normal_sp * 2.8, normal_sp + 5.5) for g in gaps)
                                has_jammed_gap = any(g < -0.5 for g in gaps)
                                has_uneven_spread = (len(gaps) >= 3 and (max(gaps) - min(gaps)) > max(5.5, normal_sp * 2.4))
                                has_lit_multi = any(w['has_multi_sp'] for w in seg)

                                if has_wide_gap or has_jammed_gap or has_uneven_spread or has_lit_multi:
                                    seg_rect = fitz.Rect(
                                        min(w['x0'] for w in seg) - 0.5,
                                        min(w['y0'] for w in seg) + 0.3,
                                        max(w['x1'] for w in seg) + 0.5,
                                        max(w['y1'] for w in seg) - 0.3,
                                    )
                                    segments_to_fix.append((seg_rect, seg, vl['base_y']))

                        if segments_to_fix:
                            for seg_rect, _, _ in segments_to_fix:
                                page.add_redact_annot(seg_rect, fill=None)
                            no_gfx = getattr(fitz, 'PDF_REDACT_LINE_ART_NONE', 0)
                            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=no_gfx)

                            for seg_rect, seg, base_y in segments_to_fix:
                                # Group consecutive words with identical style into seamless
                                runs = []
                                for wi_s, w in enumerate(seg):
                                    fn, fp, fobj = _pick_uniform_font(w['font'], w['is_b'], w['is_i'])
                                    key = (fn, fp, round(w['size'], 2), tuple(round(c, 3) for c in w['color']))
                                    prefix_sp = "" if (wi_s == 0 or w.get('join_no_space')) else " "
                                    if runs and runs[-1]['key'] == key:
                                        runs[-1]['text'] += prefix_sp + w['text']
                                    else:
                                        runs.append({'key': key, 'fn': fn, 'fp': fp, 'fobj': fobj, 'size': w['size'], 'color': w['color'], 'text': prefix_sp + w['text']})

                                cur_x = seg[0]['x0']
                                for run in runs:
                                    txt_out = run['text']
                                    ins_kw = {'fontname': run['fn'], 'fontsize': run['size'], 'color': run['color'], 'overlay': True}
                                    if run['fp']:
                                        ins_kw['fontfile'] = run['fp']
                                    page.insert_text(fitz.Point(cur_x, base_y), txt_out, **ins_kw)
                                    try:
                                        cur_x += float(run['fobj'].text_length(txt_out, fontsize=run['size']))
                                    except Exception:
                                        cur_x += len(txt_out) * run['size'] * 0.5
                                lines_spaced += 1
                                mutated_any = True
                    except Exception as ex_s:
                        failures.append(f"Spacing P{p_idx + 1}: {str(ex_s)[:50]}")

            out_bytes = _save_pdf_bytes(doc, garbage=3, clean=True) if mutated_any else None
            parts = []
            if table_align in ('left', 'center', 'right'):
                parts.append(f"aligned {tables_moved} table(s) to {table_align}")
            if image_align in ('left', 'center', 'right'):
                parts.append(f"aligned {images_moved} image(s) to {image_align}")
            if fix_spacing:
                parts.append(f"normalized spacing on {lines_spaced} text line(s)")
            summary = "Uniformity layout: " + (", ".join(parts) if parts else "no layout changes requested") + "."
            res_dict = {
                'success': True,
                'stage': 'uniformity_layout',
                'status': 'success' if not failures else 'partial',
                'percent': 100 if not failures else 80,
                'tablesMoved': tables_moved,
                'imagesMoved': images_moved,
                'linesSpaced': lines_spaced,
                'failures': failures,
                'summary': summary,
            }
            if out_bytes is not None:
                res_dict['updatedPdfBase64'] = base64.b64encode(out_bytes).decode('ascii')
            return res_dict

        return {'success': False, 'error': f"Unknown enhancement stage: '{stage}'"}
    finally:
        doc.close()


def _strip_pdfeditor_bg_markers(doc: fitz.Document, page: fitz.Page):
    """Remove any previously applied /PDFEditorBg BMC ... EMC blocks from page content streams."""
    marker_re = re.compile(rb'/PDFEditorBg\s+BMC\b.*?EMC\s*', flags=re.DOTALL)
    for cx in (page.get_contents() or []):
        try:
            raw = doc.xref_stream(cx)
            if raw and b'/PDFEditorBg' in raw:
                cleaned = marker_re.sub(b'', raw)
                if cleaned != raw:
                    doc.update_stream(cx, cleaned)
        except Exception:
            pass


def _neutralize_fullpage_white_backdrops(doc: fitz.Document, page: fitz.Page) -> int:
    """
    Neutralize opaque full-page white background fill rectangles (e.g. from Chrome/Word/LibreOffice exports)
    by converting their paint operator from `f`/`f*` to `n` (end-path no-op), preserving CTM & clipping 100%!
    """
    pw = max(1.0, float(page.rect.width))
    ph = max(1.0, float(page.rect.height))
    has_white_full = False
    try:
        for d in (page.get_drawings() or []):
            fill = d.get('fill')
            rect = d.get('rect')
            if fill and rect and len(fill) >= 3:
                if rect.width >= pw * 0.85 and rect.height >= ph * 0.85:
                    has_white_full = True
                    break
    except Exception:
        pass
    if not has_white_full:
        return 0

    # Anchor directly on PDF `re f/B` tokens
    _num = rb'[-+]?(?:\d+(?:\.\d*)?|\.\d+)'
    re_paint_pat = re.compile(rb'(?<=\s)re(?:\s+h)?\s+(f\*?|B\*?)(?=\s|$)')
    color_before_pat = re.compile(
        rb'(?:' + _num + rb'\s+' + _num + rb'\s+' + _num + rb'\s+rg'
        rb'|' + _num + rb'\s+g'
        rb'|' + _num + rb'\s+' + _num + rb'\s+' + _num + rb'\s+' + _num + rb'\s+k'
        rb')(?=\s|$)'
    )
    barrier_pat = re.compile(rb'\b(?:Q|BT|ET|Do)\b')

    neutralized = 0
    for cx in (page.get_contents() or []):
        try:
            raw = doc.xref_stream(cx)
            if not raw or b're' not in raw:
                continue
            out_parts = []
            last_end = 0
            changed = False
            for m in re_paint_pat.finditer(raw):
                # Parse the 4 rectangle numbers (x y w h) immediately preceding `re`
                head_slice = raw[max(0, m.start() - 96):m.start()].strip()
                toks = head_slice.split()
                if len(toks) < 4:
                    continue
                try:
                    rw = abs(float(toks[-2]))
                    rh = abs(float(toks[-1]))
                except Exception:
                    continue
                if rw < pw * 0.80 or rh < ph * 0.80:
                    continue
                prefix_window = raw[max(0, m.start() - 280):m.start()]
                last_barrier = None
                for bm in barrier_pat.finditer(prefix_window):
                    last_barrier = bm.end()
                scope_window = prefix_window[last_barrier:] if last_barrier is not None else prefix_window
                if not color_before_pat.search(scope_window):
                    continue
                op = m.group(1)
                repl_op = b'S' if op.startswith(b'B') else b'n'
                op_start = m.start(1)
                op_end = m.end(1)
                out_parts.append(raw[last_end:op_start])
                out_parts.append(repl_op)
                last_end = op_end
                neutralized += 1
                changed = True
            if changed:
                out_parts.append(raw[last_end:])
                doc.update_stream(cx, b''.join(out_parts))
        except Exception:
            pass
    return neutralized


def _apply_multiply_bg_overlay(doc: fitz.Document, page: fitz.Page, rgb: tuple):
    """
    Fallback for pages whose opaque white background lives inside a nested Form XObject:
    applies a clean ISO 32000-1 `/BM /Multiply` tint wrapped in `/PDFEditorBg BMC ... EMC` so
    white (1,1,1) maps cleanly to exact target `rgb` while black text stays crisp jet-black!
    """
    r, g, b = [max(0.0, min(1.0, float(v))) for v in rgb]
    gs_xref = doc.get_new_xref()
    doc.update_object(gs_xref, "<</Type /ExtGState /BM /Multiply /ca 1 /CA 1>>")
    # Attach ExtGState resource safely on the page
    res_type, res_val = doc.xref_get_key(page.xref, "Resources")
    gs_name = "PEBgMul"
    if res_type == "xref":
        res_xref = int(res_val.split()[0])
        egs_type, egs_val = doc.xref_get_key(res_xref, "ExtGState")
        if egs_type == "xref":
            egs_xref = int(egs_val.split()[0])
            doc.xref_set_key(egs_xref, gs_name, f"{gs_xref} 0 R")
        elif egs_type == "dict":
            inner = egs_val.strip()[2:-2].strip()
            doc.xref_set_key(res_xref, "ExtGState", f"<<{inner} /{gs_name} {gs_xref} 0 R>>")
        else:
            doc.xref_set_key(res_xref, "ExtGState", f"<</{gs_name} {gs_xref} 0 R>>")
    else:
        page.wrap_contents()
        egs_type, egs_val = doc.xref_get_key(page.xref, "Resources/ExtGState")
        if egs_type == "xref":
            egs_xref = int(egs_val.split()[0])
            doc.xref_set_key(egs_xref, gs_name, f"{gs_xref} 0 R")
        elif egs_type == "dict":
            inner = egs_val.strip()[2:-2].strip()
            doc.xref_set_key(page.xref, "Resources/ExtGState", f"<<{inner} /{gs_name} {gs_xref} 0 R>>")
        else:
            doc.xref_set_key(page.xref, "Resources/ExtGState", f"<</{gs_name} {gs_xref} 0 R>>")

    mb = page.mediabox
    ov_stream = (
        f"\n/PDFEditorBg BMC\nq\n/{gs_name} gs\n"
        f"{r:.4f} {g:.4f} {b:.4f} rg\n"
        f"{mb.x0:.2f} {mb.y0:.2f} {mb.width:.2f} {mb.height:.2f} re f\n"
        f"Q\nEMC\n"
    ).encode("ascii")
    ov_xref = doc.get_new_xref()
    doc.update_object(ov_xref, "<<>>")
    doc.update_stream(ov_xref, ov_stream)
    contents = list(page.get_contents() or [])
    contents.append(ov_xref)
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in contents) + "]")


def apply_page_background(pdf_bytes: bytes, color_hex: str = '#ffffff', page_range: str = 'current', current_page_index: int = 0, password=None) -> dict:
    """
    Applies a solid page background fill cleanly on ANY page (born-digital, white-backdrop exports like
    Word/Chrome/LibreOffice, previously tinted pages, AND newly inserted blank pages with empty streams).
    """
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total_pages = len(doc)
        if total_pages == 0:
            return {'success': False, 'error': 'Document has no pages.'}
        indices = _parse_page_range(page_range or 'current', total_pages, int(current_page_index or 0))
        if not indices:
            return {'success': False, 'error': 'No pages matched selection.'}
        rgb = _parse_hex_color(color_hex or '#ffffff', (1.0, 1.0, 1.0))
        is_target_white = all(c >= 0.985 for c in rgb)

        for p_idx in indices:
            page = doc[p_idx]
            # 1. Remove any prior /PDFEditorBg background layer so changing
            _strip_pdfeditor_bg_markers(doc, page)
            # 2. Neutralize any opaque full-page backdrop rects in the page
            _neutralize_fullpage_white_backdrops(doc, page)

            # 3. Prepend clean marked background fill
            mb = page.mediabox
            r, g, b = rgb
            bg_stream = (
                f"/PDFEditorBg BMC\nq\n"
                f"{r:.4f} {g:.4f} {b:.4f} rg\n"
                f"{mb.x0:.2f} {mb.y0:.2f} {mb.width:.2f} {mb.height:.2f} re f\n"
                f"Q\nEMC\n"
            ).encode("ascii")
            bg_xref = doc.get_new_xref()
            doc.update_object(bg_xref, "<<>>")
            doc.update_stream(bg_xref, bg_stream)

            # Ensure existing contents are safely wrapped in q ... Q before prepending
            existing_contents = list(page.get_contents() or [])
            if existing_contents:
                try:
                    page.wrap_contents()
                    existing_contents = list(page.get_contents() or [])
                except Exception:
                    pass
            new_contents = [bg_xref] + existing_contents
            doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in new_contents) + "]")

            # 4. Self-verify with a fast 18-DPI corner probe: if an opaque white
            if not is_target_white and np is not None:
                try:
                    pix = page.get_pixmap(dpi=18, alpha=False)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                    corners = np.concatenate([
                        arr[:3, :3].reshape(-1, 3), arr[:3, -3:].reshape(-1, 3),
                        arr[-3:, :3].reshape(-1, 3), arr[-3:, -3:].reshape(-1, 3),
                    ], axis=0)
                    med_rgb = np.median(corners, axis=0)
                    tgt_rgb = np.array([r * 255.0, g * 255.0, b * 255.0])
                    if float(np.mean(np.abs(med_rgb - tgt_rgb))) > 18.0 and float(np.min(med_rgb)) >= 245.0:
                        _apply_multiply_bg_overlay(doc, page, rgb)
                except Exception:
                    pass

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'pagesUpdated': len(indices),
            'color': color_hex,
        }
    finally:
        doc.close()


# UNIFIED HTTP ROUTE DISPATCHER

def _sanitize_log_text(val, max_len: int = 240) -> str:
    raw = str(val or '').replace('\r', ' ').replace('\n', ' ')
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', ' '.join(raw.split()))[:max_len]


def _failure_audit_code_for_route(path: str) -> str:
    mapping = {
        '/api/export-docx': 'CONVERT_EXPORT_DOCX_FAILED',
        '/api/export-xlsx': 'CONVERT_EXPORT_XLSX_FAILED',
        '/api/export-images': 'CONVERT_EXPORT_IMAGES_FAILED',
        '/api/ocr-pdf': 'CONVERT_OCR_FAILED',
        '/api/split-extract': 'PAGES_SPLIT_EXTRACT_FAILED',
        '/api/images-to-pdf': 'CONVERT_IMAGES_TO_PDF_FAILED',
        '/api/enhance-pdf': 'ENHANCE_PDF_FAILED',
    }
    return mapping.get(path, 'COMMERCIAL_ACTION_FAILED')


def _record_commercial_failure(handler, audit_fn, path: str, err_msg: str, code: str = 'COMMERCIAL_API_ERR', filename: str = ''):
    """Guarantees export and commercial failures are logged to server logs and Audit Ledger."""
    clean_code = re.sub(r'[^A-Z0-9_]', '_', str(code or 'COMMERCIAL_API_ERR').upper())[:48] or 'COMMERCIAL_API_ERR'
    clean_path = _sanitize_log_text(path, 120) or '/api/commercial'
    clean_err = _sanitize_log_text(err_msg, 240) or 'Unknown error'
    clean_file = _sanitize_log_text(filename, 80)
    detail = f"{clean_path} failed{f' ({clean_file})' if clean_file else ''}: {clean_err}".replace('\r', ' ').replace('\n', ' ')
    LOGGER.error("[%s] %s", clean_code, detail)
    try:
        handler.log_event('ERROR', clean_code, detail)
    except Exception as log_exc:
        LOGGER.debug("log_event failed: %s", str(log_exc).replace('\r', ' ').replace('\n', ' ')[:160])
    try:
        audit_fn(_failure_audit_code_for_route(clean_path), detail)
    except Exception as aud_exc:
        LOGGER.debug("Failure audit skipped: %s", str(aud_exc).replace('\r', ' ').replace('\n', ' ')[:160])


def _send_json(handler, status_code: int, payload: dict):
    body = json.dumps(payload).encode('utf-8')
    handler.send_response(status_code)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


try:
    import job_sandbox
except Exception:
    job_sandbox = None


def _run_heavy_job(func_name: str, args: tuple = (), kwargs: dict = None):
    """Phase 4: Runs CPU/RAM-heavy PDF operations inside isolated subprocess with RLIMIT_AS."""
    kwargs = kwargs or {}
    if job_sandbox is not None and job_sandbox.JOB_SANDBOX_ENABLED:
        return job_sandbox.run_in_sandbox('commercial_features', func_name, args=args, kwargs=kwargs)
    return globals()[func_name](*args, **kwargs)


def handle_post_route(handler, content_length: int, verified_sid: str = None, append_action_fn=None, pre_parsed_payload: dict = None) -> bool:
    """
    Intercept and handle commercial feature POST routes.
    Returns True if handled, False if server.py should continue its own route matching.
    Every action records cleanly into the session's Audit Ledger via append_action_fn.
    """
    path = handler.path.split('?', 1)[0]
    if path not in COMMERCIAL_ROUTES:
        return False

    if pre_parsed_payload is not None:
        payload = pre_parsed_payload
    else:
        try:
            raw_body = handler.rfile.read(content_length) if content_length > 0 else b'{}'
            payload = json.loads(raw_body.decode('utf-8')) if raw_body else {}
        except Exception as exc:
            _send_json(handler, 400, {'success': False, 'error': f'Invalid JSON payload: {exc}'})
            return True

    def _audit(action_code: str, details: str, page_idx: int = 0):
        try:
            if verified_sid and callable(append_action_fn):
                append_action_fn(verified_sid, action_code, details, page_index=int(page_idx or 0), source="server_commercial")
        except Exception as ex_aud:
            LOGGER.debug("Audit record skipped: %s", ex_aud)

    try:
        password = payload.get('password')
        pdf_b64 = payload.get('pdf_base64') or payload.get('pdfBase64') or ''

        def _resolve_pdf_bytes():
            if pdf_b64:
                return _decode_b64_bytes(pdf_b64)
            req_doc_id = payload.get('docId')
            if req_doc_id and verified_sid:
                try:
                    import streaming_store
                    _, abs_p, _ = streaming_store.assemble_document_to_file(verified_sid, req_doc_id, password=password)
                    real_store = os.path.realpath(streaming_store.SESSIONS_DIR)
                    norm_p = os.path.normpath(os.path.realpath(abs_p))
                    if norm_p.startswith(real_store + os.sep):
                        with open(norm_p, 'rb') as fp:
                            return fp.read()
                except Exception:
                    pass
            return _decode_b64_bytes(pdf_b64)

        if path == '/api/detect-scanned':
            res = detect_scanned_pages(_resolve_pdf_bytes(), password=password)
        elif path == '/api/ocr-pdf':
            res = _run_heavy_job(
                'ocr_pdf',
                args=(_decode_b64_bytes(pdf_b64),),
                kwargs={
                    'page_range': payload.get('pageRange', 'all'),
                    'language': payload.get('language', 'eng'),
                    'auto_deskew': bool(payload.get('autoDeskew', False)),
                    'password': password,
                    'current_page': int(payload.get('currentPage', 0) or 0),
                    'multi_column': bool(payload.get('multiColumn', True)),
                },
            )
            detail_s = res.get('summaryText') or f"{res.get('wordsRecognized', 0)} words on {res.get('pagesProcessed', 0)} page(s)"
            handler.log_event('SUCCESS' if res.get('success') else 'WARNING', 'COMMERCIAL_OCR', f"OCR completed ({detail_s})")
            if res.get('success'):
                _audit('CONVERT_OCR', f"Smart Offline OCR completed ({detail_s}, lang={payload.get('language', 'eng')})")
        elif path == '/api/extract-all-text':
            res = extract_all_text(
                _decode_b64_bytes(pdf_b64),
                password=password,
                page_range=payload.get('pageRange', 'all'),
                current_page=payload.get('currentPage', 0),
            )
            if res.get('success'):
                _audit('CONVERT_EXTRACT_TEXT', f"Extracted {res.get('charCount', 0)} characters across {res.get('pageCount', 0)} page(s)")
        elif path == '/api/form-fields/extract':
            res = extract_form_fields(_decode_b64_bytes(pdf_b64), password=password)
        elif path == '/api/form-fields/save':
            res = save_form_fields(
                _decode_b64_bytes(pdf_b64),
                updates=payload.get('fields') or [],
                flatten=bool(payload.get('flatten', False)),
                password=password,
            )
            handler.log_event('SUCCESS', 'COMMERCIAL_ACROFORM', f"Saved {res.get('fieldsUpdated', 0)} form field(s) (flatten={res.get('flattened')})")
            if res.get('success'):
                _audit('SIGN_ACROFORM_SAVE', f"Saved {res.get('fieldsUpdated', 0)} interactive form field(s) (flatten={res.get('flattened')})")
        elif path == '/api/forms/build':
            existing_b = _decode_b64_bytes(pdf_b64) if pdf_b64 else None
            res = build_or_modify_pdf_form(
                payload,
                existing_pdf_bytes=existing_b,
                password=password,
            )
            if res.get('success'):
                _audit(
                    'FORM_STUDIO_BUILD',
                    f"Form Studio ({res.get('mode', 'new')}): created {res.get('widgetsCreated', 0)} widget(s), modified {res.get('fieldsModified', 0)}, deleted {res.get('fieldsDeleted', 0)}"
                )
        elif path == '/api/headers-footers':
            res = apply_headers_footers(_decode_b64_bytes(pdf_b64), payload, password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_HEADERS_FOOTERS', f"Headers/Footers ({res.get('mode')}) on {res.get('pagesModified', 0)} page(s)")
            if res.get('success'):
                _audit('INSERT_HEADERS_FOOTERS', f"Headers/Footers ({res.get('mode', 'apply')}) applied on {res.get('pagesModified', 0)} page(s)")
        elif path == '/api/crop-pages':
            res = crop_pages(_resolve_pdf_bytes(), payload, password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_CROP', f"Cropped {res.get('pagesCropped', 0)} page(s)")
            if res.get('success'):
                _audit('PAGES_CROP', f"Cropped/Auto-Trimmed {res.get('pagesCropped', 0)} page(s)")
        elif path == '/api/deskew-pages':
            res = _run_heavy_job(
                'deskew_pages',
                args=(_decode_b64_bytes(pdf_b64),),
                kwargs={
                    'page_range': payload.get('pageRange', 'all'),
                    'current_page_index': payload.get('currentPageIndex', 0),
                    'password': password,
                },
            )
            handler.log_event('SUCCESS', 'COMMERCIAL_DESKEW', f"Auto-Deskew straightened {res.get('deskewedCount', 0)} page(s)")
            if res.get('success'):
                _audit('PAGES_DESKEW', f"Auto-Deskew straightened {res.get('deskewedCount', 0)} page(s)")
        elif path == '/api/split-extract':
            res = split_extract_pages(
                _decode_b64_bytes(pdf_b64),
                mode=payload.get('mode', 'extract_range'),
                range_str=payload.get('pageRange', '1'),
                every_n=payload.get('everyN', 1),
                filename=payload.get('filename', 'document.pdf'),
                password=password,
                current_page=payload.get('currentPage', 0),
            )
            if res.get('success'):
                _audit('PAGES_SPLIT_EXTRACT', f"Split/Extract ({payload.get('mode', 'extract_range')}) -> {res.get('filename', 'output')}")
        elif path == '/api/export-docx':
            res = _run_heavy_job(
                'export_to_docx',
                args=(_decode_b64_bytes(pdf_b64),),
                kwargs={
                    'filename': payload.get('filename', 'document.pdf'),
                    'password': password,
                    'page_range': payload.get('pageRange', 'all'),
                    'current_page': payload.get('currentPage', 0),
                },
            )
            if res.get('success'):
                _audit('CONVERT_EXPORT_DOCX', f"Exported PDF to Word (.docx): {res.get('filename', 'document.docx')} (pages={payload.get('pageRange', 'all')})")
        elif path == '/api/detect-page-tables':
            res = detect_page_tables(
                _decode_b64_bytes(pdf_b64),
                page_index=int(payload.get('pageIndex', payload.get('currentPage', 0)) or 0),
                password=password,
            )
        elif path == '/api/export-xlsx':
            res = _run_heavy_job(
                'export_to_xlsx',
                args=(_decode_b64_bytes(pdf_b64),),
                kwargs={
                    'filename': payload.get('filename', 'document.pdf'),
                    'password': password,
                    'page_range': payload.get('pageRange', 'all'),
                    'current_page': payload.get('currentPage', 0),
                },
            )
            if res.get('success'):
                _audit('CONVERT_EXPORT_XLSX', f"Exported {res.get('tablesFound', 0)} PDF table(s) to Excel (.xlsx): {res.get('filename', 'tables.xlsx')} (pages={payload.get('pageRange', 'all')})")
        elif path == '/api/export-images':
            res = export_to_images(
                _decode_b64_bytes(pdf_b64),
                page_range=payload.get('pageRange', 'all'),
                dpi=payload.get('dpi', 150),
                img_format=payload.get('format', 'png'),
                filename=payload.get('filename', 'document.pdf'),
                password=password,
                current_page=payload.get('currentPage', 0),
            )
            if res.get('success'):
                _audit('CONVERT_EXPORT_IMAGES', f"Exported {res.get('pageCount', 0)} page(s) to {str(payload.get('format', 'png')).upper()} @ {payload.get('dpi', 150)} DPI")
        elif path == '/api/images-to-pdf':
            existing_b = _decode_b64_bytes(pdf_b64) if pdf_b64 else None
            res = images_to_pdf(
                payload.get('images') or [],
                fit_a4=bool(payload.get('fitA4', True)),
                existing_pdf_bytes=existing_b,
                insert_mode=str(payload.get('insertMode') or ('replace_current' if existing_b else 'new')),
                target_page_index=int(payload.get('targetPageIndex', 0) or 0),
                auto_deskew=bool(payload.get('autoDeskew', True)),
                run_ocr=bool(payload.get('runOcr', True)),
                insert_as_text=bool(payload.get('insertAsText', False)),
                language=str(payload.get('language', 'eng') or 'eng'),
                password=password,
            )
            if res.get('success'):
                summary_s = res.get('summaryText') or f"{res.get('pagesInserted', 1)} page(s)"
                action_verb = "Inserted scanned image(s) into open PDF" if res.get('mergedIntoExisting') else "Created PDF from image(s)"
                handler.log_event('SUCCESS', 'COMMERCIAL_IMAGES_TO_PDF', f"{action_verb} ({summary_s})")
                _audit('CONVERT_IMAGES_TO_PDF', f"{action_verb} ({summary_s})", page_idx=res.get('insertedAtIndex', 0))
        elif path == '/api/compare-pdfs':
            old_b = _decode_b64_bytes(payload.get('oldPdfBase64') or '')
            new_b = _decode_b64_bytes(payload.get('newPdfBase64') or '')
            res = compare_pdfs(old_b, new_b, password=password)
            if res.get('success'):
                _audit('ANNOTATE_COMPARE_PDF', f"Visual PDF Compare found {res.get('totalChanges', 0)} change(s)")
        elif path == '/api/bookmarks/get':
            res = get_bookmarks(_resolve_pdf_bytes(), password=password)
        elif path == '/api/bookmarks/set':
            res = set_bookmarks(_decode_b64_bytes(pdf_b64), payload.get('bookmarks') or [], password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_TOC', f"Saved {res.get('bookmarkCount', 0)} Table of Contents entry(ies)")
            if res.get('success'):
                _audit('PAGES_TOC_SAVE', f"Updated PDF Table of Contents ({res.get('bookmarkCount', 0)} entry(ies))")
        elif path == '/api/bookmarks/auto-generate':
            res = auto_generate_bookmarks(
                _resolve_pdf_bytes(),
                options=payload.get('options') or payload,
                password=password,
            )
            handler.log_event('INFO', 'COMMERCIAL_AUTO_TOC', f"Auto-Generate Table of Contents scan ({res.get('method', 'heuristic')}) found {len(res.get('candidates') or [])} candidate(s)")
        elif path == '/api/user-bookmarks/set':
            res = set_user_bookmarks(_decode_b64_bytes(pdf_b64), payload.get('userBookmarks') or [], password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_USER_BOOKMARKS', f"Saved {res.get('userBookmarkCount', 0)} user bookmark(s)")
            if res.get('success'):
                _audit('PAGES_USER_BOOKMARKS', f"Saved {res.get('userBookmarkCount', 0)} user navigation bookmark(s) (non-printing)")
        elif path == '/api/toc/insert-page':
            res = insert_toc_page_into_pdf(
                _decode_b64_bytes(pdf_b64),
                toc_entries=payload.get('bookmarks') or [],
                target_mode=str(payload.get('targetMode') or 'page2'),
                custom_page=payload.get('customPage'),
                title=str(payload.get('title') or 'Table of Contents'),
                show_leaders=bool(payload.get('showLeaders', True)),
                show_page_numbers=bool(payload.get('showPageNumbers', True)),
                inherit_style=bool(payload.get('inheritStyle', True)),
                password=password,
            )
            handler.log_event('SUCCESS' if res.get('success') else 'WARNING', 'TOC_INSERT_PAGE', f"Inserted printable ToC ({res.get('tocPageCount', 0)} page(s), {res.get('linksCreated', 0)} clickable link(s)) at Page {res.get('insertedAtPage', 1)}")
            if res.get('success'):
                _audit('PAGES_TOC_INSERT', f"Inserted printable Table of Contents ({res.get('linksCreated', 0)} links) at Page {res.get('insertedAtPage', 1)}", page_idx=max(0, int(res.get('insertedAtPage', 1)) - 1))
        elif path == '/api/toc/remove-page':
            res = remove_toc_page_from_pdf(_decode_b64_bytes(pdf_b64), password=password)
            handler.log_event('SUCCESS' if res.get('success') else 'WARNING', 'TOC_REMOVE_PAGE', f"Removed {res.get('removedCount', 0)} printable ToC page(s)")
            if res.get('success') and res.get('removedCount', 0) > 0:
                _audit('PAGES_TOC_REMOVE', f"Removed {res.get('removedCount', 0)} printable Table of Contents page(s) from document")
        elif path == '/api/document-colors':
            res = extract_top_document_colors(
                _resolve_pdf_bytes(),
                max_colors=int(payload.get('maxColors', 5) or 5),
                password=password,
            )
        elif path == '/api/insert-blank-page':
            res = insert_styled_blank_page(
                _decode_b64_bytes(pdf_b64),
                insert_at_index=int(payload.get('insertAtIndex', -1)),
                ref_page_index=int(payload.get('refPageIndex', -1)),
                password=password,
            )
            handler.log_event('SUCCESS' if res.get('success') else 'WARNING', 'PAGE_INSERT', f"Inserted styled blank page at position {int(res.get('insertedAtIndex', 0)) + 1} (bg={res.get('inheritedBackgroundHex', '#FFFFFF')})")
            if res.get('success'):
                _audit('PAGE_INSERT', f"Inserted blank page at Page {int(res.get('insertedAtIndex', 0)) + 1} inheriting background {res.get('inheritedBackgroundHex', '#FFFFFF')} & running headers/footers", page_idx=int(res.get('insertedAtIndex', 0)))
        elif path == '/api/links/add':
            res = add_link(
                _decode_b64_bytes(pdf_b64),
                page_index=payload.get('pageIndex', 0),
                rect=payload.get('rect') or [],
                link_type=payload.get('linkType', 'uri'),
                target=payload.get('target'),
                draw_underline=bool(payload.get('drawUnderline', True)),
                password=password,
            )
            handler.log_event('SUCCESS', 'COMMERCIAL_LINK', f"Inserted {payload.get('linkType', 'uri')} link on page {int(payload.get('pageIndex', 0)) + 1}")
            if res.get('success'):
                _audit('INSERT_HYPERLINK', f"Inserted {payload.get('linkType', 'uri')} hyperlink on Page {int(payload.get('pageIndex', 0)) + 1}", page_idx=int(payload.get('pageIndex', 0)))
        elif path == '/api/inspect-metadata':
            res = inspect_metadata(_decode_b64_bytes(pdf_b64), password=password)
        elif path == '/api/flatten-sanitize':
            res = flatten_sanitize(_decode_b64_bytes(pdf_b64), payload.get('options') or payload, password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_SANITIZE', f"Flatten & Sanitize completed ({len(res.get('summary') or [])} actions)")
            if res.get('success'):
                _audit('PROTECT_FLATTEN_SANITIZE', f"Flattened & Sanitized PDF ({', '.join(res.get('summary') or ['completed'])[:140]})")
        elif path == '/api/search-pdf':
            res = search_pdf_text(
                _decode_b64_bytes(pdf_b64),
                find_text=payload.get('findText', ''),
                match_case=bool(payload.get('matchCase', False)),
                password=password,
            )
            handler.log_event('INFO', 'COMMERCIAL_SEARCH', f"Search \"{str(payload.get('findText', ''))[:40]}\" -> {res.get('totalHits', 0)} match(es)")
        elif path == '/api/search-replace-pdf':
            res = search_replace_pdf(
                _decode_b64_bytes(pdf_b64),
                find_text=payload.get('findText', ''),
                replace_text=payload.get('replaceText', ''),
                match_case=bool(payload.get('matchCase', False)),
                target_page=payload.get('targetPage'),
                target_occurrence=payload.get('targetOccurrence'),
                password=password,
            )
            handler.log_event('SUCCESS', 'COMMERCIAL_REPLACE', f"Find & Replace updated {res.get('replacementsCount', 0)} match(es)")
            if res.get('success'):
                _audit('EDIT_SEARCH_REPLACE', f"Replaced {res.get('replacementsCount', 0)} match(es) of \"{str(payload.get('findText', ''))[:40]}\"")
        elif path == '/api/batch-process':
            res = batch_process_pdfs(
                files_list=payload.get('files') or [],
                operation=payload.get('operation', 'compress'),
                options=payload.get('options') or {},
            )
            handler.log_event('SUCCESS', 'COMMERCIAL_BATCH', f"Batch {payload.get('operation', 'compress')} completed on {len(payload.get('files') or [])} file(s)")
            if res.get('success'):
                _audit('CONVERT_BATCH_STUDIO', f"Batch {payload.get('operation', 'compress')} processed {len(payload.get('files') or [])} PDF(s)")
        elif path == '/api/enhance-pdf':
            stage_name = str(payload.get('stage') or 'review_errors').strip()
            res = _run_heavy_job(
                'enhance_pdf_stage',
                args=(_decode_b64_bytes(pdf_b64),),
                kwargs={
                    'stage': stage_name,
                    'options': payload.get('options') or {},
                    'password': password,
                },
            )
            handler.log_event(
                'SUCCESS' if res.get('success') else 'WARNING',
                f'ENHANCE_{stage_name.upper()}',
                f"Enhance Quality [{stage_name}] -> {res.get('percent', 0)}% | {res.get('summary', '')}",
            )
            if res.get('success') and stage_name != 'uniformity_profile':
                _audit(
                    f"ENHANCE_{stage_name.upper()}",
                    f"Enhance Quality ({stage_name}): {res.get('percent', 0)}% — {str(res.get('summary', ''))[:180]}",
                )
        elif path == '/api/page-background':
            res = apply_page_background(
                _resolve_pdf_bytes(),
                color_hex=str(payload.get('color') or '#ffffff'),
                page_range=str(payload.get('pageRange') or 'current'),
                current_page_index=int(payload.get('currentPageIndex', 0) or 0),
                password=password,
            )
            handler.log_event('SUCCESS' if res.get('success') else 'WARNING', 'PAGES_BACKGROUND', f"Page background {payload.get('color')} on {res.get('pagesUpdated', 0)} page(s)")
            if res.get('success'):
                _audit('PAGES_BACKGROUND', f"Applied background color {payload.get('color')} to {res.get('pagesUpdated', 0)} page(s)")
        else:
            return False

        status = 200 if res.get('success') else 400
        if not res.get('success'):
            _record_commercial_failure(
                handler, _audit, path,
                res.get('error') or 'Operation returned unsuccessful status',
                code=str(res.get('code') or 'COMMERCIAL_ACTION_FAILED'),
                filename=str(payload.get('filename') or ''),
            )
        _send_json(handler, status, res)
        return True
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        safe_p = str(path).replace('\r', '').replace('\n', '')[:120]
        LOGGER.warning("Client disconnected before response completed on %s", safe_p)
        return True
    except Exception as exc:
        if job_sandbox is not None and isinstance(exc, job_sandbox.SandboxJobError):
            try:
                _record_commercial_failure(
                    handler, _audit, path, str(exc),
                    code=str(exc.code or 'SANDBOX_ERROR'),
                    filename=str(payload.get('filename') or ''),
                )
                _send_json(handler, exc.http_status, {'success': False, 'code': exc.code, 'error': str(exc)})
            except Exception:
                pass
            return True
        safe_p = str(path).replace('\r', '').replace('\n', '')[:120]
        safe_exc = str(exc).replace('\r', ' ').replace('\n', ' ')[:240]
        LOGGER.error("Commercial route %s error: %s", safe_p, safe_exc)
        _record_commercial_failure(
            handler, _audit, path, str(exc),
            code='COMMERCIAL_API_ERR',
            filename=str(payload.get('filename') or ''),
        )
        try:
            _send_json(handler, 500, {'success': False, 'error': str(exc)})
        except Exception:
            pass
        return True
