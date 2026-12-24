#!/usr/bin/env python3
"""Commercial PDF Feature Suite Backend Module for PDF Master Editor Pro."""

import base64
import datetime
import difflib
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

import fitz  # PyMuPDF
from PIL import Image, ImageFile, ImageOps

# Prevent Pillow 'broken data stream when writing image file' OSError on large upscaled/optimized
ImageFile.MAXBLOCK = max(getattr(ImageFile, 'MAXBLOCK', 65536), 8 * 1024 * 1024)
ImageFile.LOAD_TRUNCATED_IMAGES = True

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
    '/api/headers-footers',
    '/api/crop-pages',
    '/api/deskew-pages',
    '/api/split-extract',
    '/api/export-docx',
    '/api/export-xlsx',
    '/api/export-images',
    '/api/images-to-pdf',
    '/api/compare-pdfs',
    '/api/bookmarks/get',
    '/api/bookmarks/set',
    '/api/links/add',
    '/api/inspect-metadata',
    '/api/flatten-sanitize',
    '/api/search-replace-pdf',
    '/api/batch-process',
    '/api/enhance-pdf',
    '/api/page-background',
}

_XML_ILLEGAL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\ud800-\udfff\ufffe\uffff]')


def _sanitize_xml_text(val) -> str:
    """Strip XML 1.0 / OpenXML illegal control characters so Word (.docx) & Excel (.xlsx) never fail to open."""
    if val is None:
        return ''
    return _XML_ILLEGAL_RE.sub('', str(val))

# Fixed PowerShell script for Windows native WinRT OCR (writes clean UTF-8 JSON file; zero stdout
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
                LOGGER.debug("Ignoring malformed page range segment: %s", part)
        else:
            try:
                p = int(part)
                if 1 <= p <= total_pages:
                    indices.add(p - 1)
            except ValueError:
                LOGGER.debug("Ignoring non-integer page number: %s", part)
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
        # Local bundled fonts
        os.path.join(script_dir, "fonts", "NotoSansDevanagari-Regular.ttf"),
        os.path.join(script_dir, "fonts", "NotoSerifDevanagari-Regular.ttf"),
        os.path.join(script_dir, "fonts", "Lohit-Devanagari.ttf"),
        # Ubuntu / Debian standard paths (fonts-noto-core, fonts-lohit-deva, fonts-deva)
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

    # Fallback recursive scan on Linux /usr/share/fonts for any Devanagari font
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
                    "Hindi OCR language pack is not installed on this server. "
                    "Run: sudo apt install -y tesseract-ocr-hin && sudo systemctl restart pdfeditor"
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
                if conf < 10.0 and len(txt) <= 1:
                    continue
                w_out.append({"text": txt, "x": x, "y": y, "w": w, "h": h})
        return w_out

    # Automatic multi-PSM recall: try auto page segmentation (3), then uniform block (6), then sparse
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
        # Strip any stray ASCII control characters outside standard JSON whitespace before parsing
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
    """Detect ONE OR MULTIPLE bright/neutral paper document sheets sitting on a darker or colored"""
    if np is None or cv2 is None:
        return []
    full_h, full_w = rgb_arr.shape[:2]
    if full_h < 80 or full_w < 80:
        return []

    # Strip any pure-white PDF page letterbox margins so we analyze the actual photo rectangle!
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

    # Compare outer photo frame (desk/surface) vs bright neutral paper interior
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

    # Build clean paper mask handling BOTH shadowed neutral paper on colored/wooden desks AND bright
    if contrast_s >= 14.0:
        s_thresh = min(82.0, max(interior_s + 22.0, interior_s + contrast_s * 0.45))
        l_floor = max(48.0, min(border_l - 12.0, paper_l - 95.0))
        paper_mask = ((S <= s_thresh) & (L >= l_floor)).astype(np.uint8) * 255
    else:
        l_thresh = max(border_l + contrast_l * 0.34, paper_l - 75.0)
        paper_mask = (L >= l_thresh).astype(np.uint8) * 255

    # Close internal ink/table gaps without fusing two separate side-by-side documents together!
    k_close = cv2.getStructuringElement(cv2.MORPH_RECT, (17, 17))
    k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    paper_mask = cv2.morphologyEx(paper_mask, cv2.MORPH_CLOSE, k_close, iterations=2)
    paper_mask = cv2.morphologyEx(paper_mask, cv2.MORPH_OPEN, k_open, iterations=1)

    fc_res = cv2.findContours(paper_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = fc_res[0] if len(fc_res) == 2 else fc_res[1]
    if not contours:
        return []

    img_area = float(sw * sh)
    # Sort largest contours first and keep distinct non-overlapping documents (>= 8% of frame each)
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

    # If a single dominant full-sheet exists (>45% area), drop tiny desk/glare artifacts (<12% of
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

    # Strip tiny outer edge fringe (~0.7%) so zero dark shadow / wooden desk sliver remains on edges
    if trim_border_pct > 0 and dst_w > 160 and dst_h > 160:
        ix = max(2, int(round(dst_w * trim_border_pct)))
        iy = max(2, int(round(dst_h * trim_border_pct)))
        warped = warped[iy:dst_h - iy, ix:dst_w - ix]
    return warped


def _clean_scan_illumination(pil_img: Image.Image) -> Image.Image:
    """Google-Scan style Lab L-channel illumination normalization:"""
    if np is None or cv2 is None:
        return pil_img
    try:
        rgb = np.array(pil_img.convert("RGB"))
        h, w = rgb.shape[:2]
        if h < 80 or w < 80:
            return pil_img
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
        L = lab[:, :, 0].astype(np.float32)
        # Only whiten if paper looks noticeably shadowed/dim (p85 < 238 or uneven p85-p25 lighting)
        p85 = float(np.percentile(L, 85))
        if p85 >= 242.0:
            return pil_img
        # Estimate smooth paper lighting surface at low resolution for speed & smooth gradients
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
        # Blend 82% normalized + 18% original L so subtle halftones & logos never blow out
        L_out = np.clip(L_norm * 0.82 + L * 0.18, 0.0, 255.0).astype(np.uint8)
        lab[:, :, 0] = L_out
        clean_rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
        return Image.fromarray(clean_rgb, mode="RGB")
    except Exception:
        return pil_img


def _prepare_ocr_contrast_image(pil_img: Image.Image) -> Image.Image:
    """Produces a dedicated high-contrast temporary grayscale image for OCR recognition only"""
    if np is None or cv2 is None:
        return pil_img
    try:
        gray = np.array(pil_img.convert("L"))
        h, w = gray.shape[:2]
        if h < 60 or w < 60:
            return pil_img
        sc = min(1.0, 480.0 / float(max(h, w)))
        sw = max(20, int(round(w * sc)))
        sh = max(20, int(round(h * sc)))
        g_sm = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA)
        k_sz = max(15, (min(sw, sh) // 14) | 1)
        bg_sm = cv2.morphologyEx(g_sm, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz)))
        bg_sm = cv2.GaussianBlur(bg_sm, (0, 0), sigmaX=max(5.0, k_sz * 0.4))
        bg = cv2.resize(bg_sm, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
        norm = np.clip((gray.astype(np.float32) / np.maximum(bg, 35.0)) * 250.0, 0.0, 255.0).astype(np.uint8)
        clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
        enhanced = clahe.apply(norm)
        # Gentle unsharp mask for crisp 7pt–8pt printed characters
        blur = cv2.GaussianBlur(enhanced, (0, 0), 1.0)
        sharp = cv2.addWeighted(enhanced, 1.35, blur, -0.35, 0)
        return Image.fromarray(sharp, mode="L").convert("RGB")
    except Exception:
        return pil_img


def _compose_docs_single_page(doc_imgs: list) -> Image.Image:
    """Packs 2+ straightened documents detected on a single photo onto ONE crisp white page,"""
    if not doc_imgs:
        return None
    if len(doc_imgs) == 1:
        return doc_imgs[0]

    gap = 28
    pad = 24
    # Evaluate horizontal side-by-side vs vertical stack on A4 proportions (1:1.414 or 1.414:1)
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
    """Deep Scan Document Intelligence:"""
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
            # Must contain BOTH horizontal and vertical lines (a real bordered box/table)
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

        # 2. Handwritten Ink Signatures & Notes Detection (blue/purple pen ink clusters outside OCR
        hsv = cv2.cvtColor(small_rgb, cv2.COLOR_RGB2HSV)
        H_ch, S_ch, V_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        # Pen blue/indigo/violet ink mask (Hue 92..145 in OpenCV 0..179, vivid pen ink, darker than paper)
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

        # 3. Logos, Barcodes & Non-Text Visual Graphics (dense ink outside printed OCR word boxes & table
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
    """Estimate document content/text skew angle in degrees within [-15, 15]."""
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
        # Crop inner 88% so straight outer JPEG/PDF frame borders NEVER register as 0-degree lines!
        my, mx = max(6, int(sh * 0.06)), max(6, int(sw * 0.06))
        inner = small[my:sh - my, mx:sw - mx]
        if inner.shape[0] < 40 or inner.shape[1] < 40:
            inner = small

        # Adaptive threshold works cleanly even on uneven camera lighting / shadows!
        blur = cv2.GaussianBlur(inner, (3, 3), 0)
        bw = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 11)

        # Normalize HoughLinesP output across all OpenCV / NumPy versions: (N,1,4), (N,4), or (4,)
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

        # 1. Measure angles of horizontal ruled lines & dilated text rows inside the document body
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

        # Require strong multi-line consensus (>= 5 segments with tight IQR < 1.5 deg) so stray
        if len(angles) >= 5:
            arr_a = np.asarray(angles, dtype=np.float64)
            q25, med, q75 = np.percentile(arr_a, [25.0, 50.0, 75.0])
            iqr = float(q75 - q25)
            if iqr < 1.5 and 0.50 <= abs(float(med)) <= 12.0:
                return round(float(med), 2)
            # If the page has >= 5 crisp near-horizontal lines clustered tightly near 0 deg, it is ALREADY
            if iqr < 1.5 and abs(float(med)) < 0.50:
                return 0.0

        # 2. Fallback: high-resolution projection variance maximization across [-10..10]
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


def _deskew_pil_image(pil_img: Image.Image, clean_lighting: bool = True, return_doc_count: bool = False):
    """Google-grade multi-document straightening & border removal for flatbed scans AND smartphone"""
    if np is None:
        return (pil_img, 0.0, False, 1) if return_doc_count else (pil_img, 0.0, False)

    rgb = np.array(pil_img.convert("RGB"))
    did_warp = False
    reported_angle = 0.0
    docs_detected = 1

    # Stage 1: Multi-document paper quad detection & border-free perspective warp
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
        # Stage 2: Fine internal text-line micro-deskew (ignores outer image borders!)
        gray = np.array(pil_img.convert("L"))
        fine_angle = _compute_skew_angle(gray)
        if 0.25 <= abs(fine_angle) <= 15.0:
            pil_img = pil_img.rotate(fine_angle, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))
            reported_angle = fine_angle

    if return_doc_count:
        return pil_img, reported_angle, did_warp, docs_detected
    return pil_img, reported_angle, did_warp


# SCANNED DETECTION, OFFLINE OCR & TEXT EXTRACTION

def detect_scanned_pages(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total_pages = len(doc)
        scanned_pages = []
        form_field_count = 0
        is_form_doc = bool(getattr(doc, 'is_form_pdf', False))
        # On large multi-hundred-page PDFs (e.g. 171-page guides), scan first 12 pages + evenly sampled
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
            # Only inspect image rects on sparse-text pages (< 25 chars) — 50x faster on digital technical
            if len(txt) < 25:
                imgs = page.get_images(full=False)
                if imgs:
                    page_area = max(1.0, page.rect.width * page.rect.height)
                    img_area = 0.0
                    for img in imgs[:12]:
                        try:
                            for rect in page.get_image_rects(img[0]):
                                img_area += max(0.0, rect.width * rect.height)
                        except Exception as exc:
                            LOGGER.debug("Image rect lookup skipped on page %d: %s", idx, exc)
                    if img_area / page_area >= 0.18 or img_area == 0.0:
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
            'sampled': sampled,
            'hasForms': bool(is_form_doc or form_field_count > 0),
            'formFieldCount': form_field_count,
            'bookmarkCount': len(toc),
            'ocrAvailable': ocr_ok,
            'ocrEngine': ocr_engine,
        }
    finally:
        doc.close()


def ocr_pdf(pdf_bytes: bytes, page_range='all', language='eng', auto_deskew=False, password=None):
    ocr_ok, ocr_engine, ocr_exe = _detect_ocr_capability()
    if not ocr_ok:
        return {
            'success': False,
            'error': 'No offline OCR engine is available on this machine (install tesseract-ocr on Linux or enable Windows OCR).'
        }

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc))
        if not indices:
            return {'success': False, 'error': 'No valid pages matched the selected page range.'}

        dpi = 250
        total_words = 0
        extracted_pages = []
        deskewed_count = 0
        total_docs_detected = 0
        total_tables_detected = 0
        total_sigs_detected = 0
        total_graphics_detected = 0
        page_analyses = []

        def _run_ocr_on_pil(img_pil, tmp_dir, tag_name):
            # Enhance illumination & local contrast on a temporary grayscale image for maximum OCR recall
            ocr_in = _prepare_ocr_contrast_image(img_pil)
            png_p = os.path.join(tmp_dir, f"{tag_name}.png")
            ocr_in.save(png_p, format="PNG")
            if ocr_engine == "tesseract":
                return _run_tesseract_words(ocr_exe, png_p, language)
            return _run_windows_ocr_words(ocr_exe, png_p, language)

        with tempfile.TemporaryDirectory(prefix="pdfeditor_ocr_") as tmpdir:
            for p_idx in indices:
                page = doc[p_idx]
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                docs_on_page = 1
                page_modified = False

                if auto_deskew:
                    pil_img, angle, did_warp, docs_on_page = _deskew_pil_image(
                        pil_img, clean_lighting=True, return_doc_count=True
                    )
                    if did_warp or abs(angle) >= 0.25:
                        deskewed_count += 1
                        page_modified = True

                # Primary OCR pass on contrast-normalized scan
                page_text, words = _run_ocr_on_pil(pil_img, tmpdir, f"page_{p_idx}_0")

                # Auto-Orientation Recovery (0 / 90 / 270 / 180 deg):
                if len(words) < 8:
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
                    # Cleanly replace page with exact aspect-matched upright straightened sheet (no double overlay!)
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

                # Exact pixel-to-PDF scale derived from final pil_img & page rect so OCR word boxes align 1:1!
                sx_pdf = page.rect.width / float(max(1, pil_img.width))
                sy_pdf = page.rect.height / float(max(1, pil_img.height))

                # Deep Document Structure Analysis (tables, signatures/notes, logos/barcodes, doc count)
                analysis = _analyze_scan_structure(pil_img, words, sx_pdf, sy_pdf, docs_detected=docs_on_page)
                analysis['pageIndex'] = p_idx
                page_analyses.append(analysis)
                total_docs_detected += analysis['documentsDetected']
                total_tables_detected += analysis['tablesDetected']
                total_sigs_detected += analysis['signaturesDetected']
                total_graphics_detected += analysis['graphicsDetected']

                # Collect existing VISIBLE native vector text rects (render_mode != 3) so hybrid pages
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

                # Sample ink RGB and estimated bold weight for an OCR word directly from pil_img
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
                    lum = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
                    # Estimate local background brightness from 85th percentile and ink from darkest 15%
                    bg_lum = float(np.percentile(lum, 85))
                    q15 = float(np.percentile(lum, 15))
                    ink_mask = lum <= min(q15 + 12.0, bg_lum - 28.0)
                    if not np.any(ink_mask):
                        return (0.08, 0.08, 0.12), False
                    ink_pixels = patch[ink_mask]
                    med_ink = np.median(ink_pixels, axis=0)
                    ink_rgb = (
                        max(0.0, min(1.0, float(med_ink[0]) / 255.0)),
                        max(0.0, min(1.0, float(med_ink[1]) / 255.0)),
                        max(0.0, min(1.0, float(med_ink[2]) / 255.0)),
                    )
                    # Estimate bold if dense dark foreground exceeds ~36% of tight glyph box
                    ink_density = float(np.mean(lum < (bg_lum - 45.0)))
                    return ink_rgb, (ink_density >= 0.36)

                # Use true typographic ascender/descender em estimation + line-median normalization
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

                # Group NEW image-only OCR words into horizontal visual lines (skipping native-text duplicates!)
                ocr_lines = []
                for w_item in words:
                    w_txt = str(w_item.get("text") or "").strip()
                    if not w_txt:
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
                    conf = float(w_item.get("conf", 80.0) if w_item.get("conf") is not None else 80.0)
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

                # Convert image-backed OCR text lines into REAL visible editable/movable vector text
                page_imgs_info = list(page.get_image_info(xrefs=True) or [])
                img_erase_map = {}  # xref -> (img_rect, [pdf_word_rects])
                converted_word_ids = set()

                for ln in ocr_lines:
                    ln["items"].sort(key=lambda it: it["x0"])
                    # Skip giant stylized graphic logos (height > 40pt) or single low-confidence artifacts
                    if ln["avg_h"] > 40.0:
                        continue
                    ln_alnum = sum(1 for it in ln["items"] for ch in it["text"] if ch.isalnum())
                    if ln_alnum < 2:
                        continue
                    avg_conf = sum(it["conf"] for it in ln["items"]) / max(1, len(ln["items"]))
                    if avg_conf < 28.0:
                        continue
                    # Match each word to its underlying embedded raster image xref
                    for it in ln["items"]:
                        wr = it["rect"]
                        for im_inf in page_imgs_info:
                            xr = int(im_inf.get("xref", 0) or 0)
                            ib = im_inf.get("bbox")
                            if xr <= 0 or not ib or len(ib) != 4:
                                continue
                            ir = fitz.Rect(ib)
                            if ir.width < 20 or ir.height < 12:
                                continue
                            inter = wr & ir
                            if not inter.is_empty and (inter.get_area() / max(1.0, wr.get_area())) >= 0.60:
                                img_erase_map.setdefault(xr, (ir, []))[1].append(wr)
                                converted_word_ids.add(id(it))
                                break

                # Cleanly erase ONLY text-ink pixels inside each converted OCR rect from the underlying image XRef
                erased_xrefs = set()
                for xr, (ir, w_rects) in img_erase_map.items():
                    if not w_rects:
                        continue
                    try:
                        im_pil, has_alpha, _ = _extract_xref_pil_rgba(doc, xr)
                        if np is not None:
                            im_arr = np.array(im_pil.convert("RGB"), dtype=np.uint8)
                            ih, iw = im_arr.shape[:2]
                            sx_im = iw / max(1.0, float(ir.width))
                            sy_im = ih / max(1.0, float(ir.height))
                            inpaint_mask = np.zeros((ih, iw), dtype=np.uint8)
                            for wr in w_rects:
                                pad_pt = max(1.5, min(3.0, wr.height * 0.16))
                                x0_i = max(0, int(math.floor((wr.x0 - ir.x0 - pad_pt) * sx_im)))
                                y0_i = max(0, int(math.floor((wr.y0 - ir.y0 - pad_pt) * sy_im)))
                                x1_i = min(iw, int(math.ceil((wr.x1 - ir.x0 + pad_pt) * sx_im)))
                                y1_i = min(ih, int(math.ceil((wr.y1 - ir.y0 + pad_pt) * sy_im)))
                                if x1_i <= x0_i + 1 or y1_i <= y0_i + 1:
                                    continue
                                # Sample clean local background ring just outside this word rect
                                rx0 = max(0, x0_i - 4)
                                ry0 = max(0, y0_i - 4)
                                rx1 = min(iw, x1_i + 4)
                                ry1 = min(ih, y1_i + 4)
                                ring_pts = []
                                if ry0 < y0_i:
                                    ring_pts.append(im_arr[ry0:y0_i, rx0:rx1].reshape(-1, 3))
                                if y1_i < ry1:
                                    ring_pts.append(im_arr[y1_i:ry1, rx0:rx1].reshape(-1, 3))
                                if rx0 < x0_i:
                                    ring_pts.append(im_arr[y0_i:y1_i, rx0:x0_i].reshape(-1, 3))
                                if x1_i < rx1:
                                    ring_pts.append(im_arr[y0_i:y1_i, x1_i:rx1].reshape(-1, 3))
                                if ring_pts:
                                    bg_med = np.median(np.concatenate(ring_pts, axis=0), axis=0).astype(np.float32)
                                else:
                                    bg_med = np.array([255.0, 255.0, 255.0], dtype=np.float32)
                                sub = im_arr[y0_i:y1_i, x0_i:x1_i].astype(np.float32)
                                diff = np.linalg.norm(sub - bg_med, axis=2)
                                fg = (diff > 24.0).astype(np.uint8) * 255
                                if cv2 is not None:
                                    fg = cv2.dilate(fg, np.ones((3, 3), dtype=np.uint8), iterations=1)
                                    inpaint_mask[y0_i:y1_i, x0_i:x1_i] = np.maximum(inpaint_mask[y0_i:y1_i, x0_i:x1_i], fg)
                                else:
                                    im_arr[y0_i:y1_i, x0_i:x1_i][fg > 0] = bg_med.astype(np.uint8)
                            if cv2 is not None and np.any(inpaint_mask > 0):
                                im_arr = cv2.inpaint(im_arr, inpaint_mask, 3, cv2.INPAINT_TELEA)
                            out_im = Image.fromarray(im_arr, mode="RGB")
                            if has_alpha and im_pil.mode == "RGBA":
                                out_im.putalpha(im_pil.split()[3])
                            _replace_image_cleanly(doc, page, xr, out_im, has_alpha=has_alpha, prefer_png=has_alpha)
                            erased_xrefs.add(xr)
                    except Exception as ex_er:
                        LOGGER.debug("OCR image text erase fallback for xref %s: %s", xr, ex_er)

                # If an image XRef failed to erase cleanly, fall back those words to render_mode=3 so text never
                if len(erased_xrefs) < len(img_erase_map):
                    converted_word_ids.clear()
                    for ln in ocr_lines:
                        for it in ln["items"]:
                            wr = it["rect"]
                            for xr in erased_xrefs:
                                ir = img_erase_map[xr][0]
                                if not (wr & ir).is_empty and ((wr & ir).get_area() / max(1.0, wr.get_area())) >= 0.60:
                                    converted_word_ids.add(id(it))
                                    break

                # Prepare clean fonts (Carlito/Helvetica Regular & Bold + optional Devanagari Unicode)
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
                    ems = sorted(it["em_est"] for it in ln["items"])
                    line_em = ems[len(ems) // 2] if ems else 12.0
                    # Normalize line ink color & bold weight across the line so short words don't flicker bold
                    ln_r = sorted(it["ink_rgb"][0] for it in ln["items"])[len(ln["items"]) // 2]
                    ln_g = sorted(it["ink_rgb"][1] for it in ln["items"])[len(ln["items"]) // 2]
                    ln_b = sorted(it["ink_rgb"][2] for it in ln["items"])[len(ln["items"]) // 2]
                    line_ink = (ln_r, ln_g, ln_b)
                    bold_votes = sum(1 for it in ln["items"] if it["is_bold"] and len(it["text"]) >= 4)
                    long_words = sum(1 for it in ln["items"] if len(it["text"]) >= 4)
                    line_is_bold = (long_words > 0 and bold_votes > long_words * 0.55)

                    for it in ln["items"]:
                        is_converted = (id(it) in converted_word_ids)
                        word_needs_unicode = any(ord(ch) > 255 for ch in it["text"])
                        if word_needs_unicode and ocr_unicode_fn:
                            use_fn = ocr_unicode_fn
                        else:
                            use_fn = "hebo" if (is_converted and line_is_bold) else "helv"
                        # Smooth word font size cleanly to line median unless genuinely a larger/smaller heading token
                        raw_em = it["em_est"]
                        if abs(raw_em - line_em) / max(1.0, line_em) <= 0.28:
                            fs = line_em
                        else:
                            fs = raw_em
                        if use_fn == "ocr_deva" and ocr_unicode_fobj is not None:
                            try:
                                est_w = ocr_unicode_fobj.text_length(it["text"], fontsize=fs)
                            except Exception:
                                est_w = len(it["text"]) * fs * 0.52
                        else:
                            est_w = fitz.get_text_length(it["text"], fontname=use_fn, fontsize=fs)
                        if est_w > it["w_pt"] * 1.38 and est_w > 0:
                            fs = max(line_em * 0.86, fs * (it["w_pt"] * 1.15 / est_w))
                        fs = max(6.0, min(72.0, round(fs, 2)))
                        baseline_ratio = 0.78 if it["has_desc"] else 0.96
                        baseline_y = min(page.rect.height - 1.0, it["y0"] + it["h_pt"] * baseline_ratio)
                        try:
                            page.insert_text(
                                fitz.Point(it["x0"], baseline_y),
                                it["text"] + " ",
                                fontsize=fs,
                                fontname=use_fn,
                                color=line_ink if is_converted else (0, 0, 0),
                                render_mode=0 if is_converted else 3,
                                overlay=True,
                            )
                            total_words += 1
                        except Exception as exc:
                            LOGGER.debug("OCR word insert skipped: %s", exc)

                extracted_pages.append(f"--- Page {p_idx + 1} ---\n{page_text.strip()}")

        out_bytes = _save_pdf_bytes(doc, garbage=3)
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
            'wordsRecognized': total_words,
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


def extract_all_text(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        chunks = []
        total_chars = 0
        for idx in range(len(doc)):
            txt = (doc[idx].get_text("text") or "").strip()
            total_chars += len(txt)
            chunks.append(f"=== Page {idx + 1} ===\n{txt}")
        return {
            'success': True,
            'pageCount': len(doc),
            'charCount': total_chars,
            'text': "\n\n".join(chunks),
        }
    finally:
        doc.close()


# INTERACTIVE ACROFORMS EXTRACT & SAVE / FLATTEN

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
        return {
            'success': True,
            'fieldCount': len(fields),
            'fields': fields,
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

        if flatten:
            doc.bake(annots=False, widgets=True)

        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'fieldsUpdated': updated_count,
            'flattened': bool(flatten),
        }
    finally:
        doc.close()


# HEADERS, FOOTERS & DYNAMIC BATES NUMBERING

_HF_MARKER_PREFIX = "PDFEDITOR_HF_RECTS:"


def apply_headers_footers(pdf_bytes: bytes, config: dict, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        mode = str(config.get('mode') or 'apply').lower()
        total_pages = len(doc)

        # First clean any previously applied headers/footers stamped by this editor (stored in keywords
        meta = dict(doc.metadata or {})
        kw = meta.get('keywords') or ''
        prev_rects = {}
        if _HF_MARKER_PREFIX in kw:
            try:
                marker_part = kw.split(_HF_MARKER_PREFIX, 1)[1].split('||', 1)[0]
                prev_rects = json.loads(marker_part)
            except Exception as exc:
                LOGGER.debug("Previous header/footer marker parse skipped: %s", exc)
            # Strip marker from keywords
            before = kw.split(_HF_MARKER_PREFIX, 1)[0]
            after_parts = kw.split(_HF_MARKER_PREFIX, 1)[1].split('||', 1)
            after = after_parts[1] if len(after_parts) > 1 else ''
            meta['keywords'] = (before + after).strip(' ;')

        if prev_rects:
            for p_str, rect_list in prev_rects.items():
                try:
                    p_idx = int(p_str)
                    if 0 <= p_idx < total_pages:
                        page = doc[p_idx]
                        for r_coords in rect_list:
                            page.add_redact_annot(fitz.Rect(r_coords), fill=(1, 1, 1))
                        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
                except Exception as exc:
                    LOGGER.debug("Cleanup old header/footer on page %s skipped: %s", p_str, exc)

        if mode == 'remove':
            # If no marker was stored, redact standard narrow top/bottom header-footer margins only if
            if not prev_rects and config.get('forceMarginStrip'):
                strip_h = float(config.get('marginY', 30) or 30) + 8.0
                for idx in _parse_page_range(config.get('pageRange', 'all'), total_pages):
                    p = doc[idx]
                    p.add_redact_annot(fitz.Rect(0, 0, p.rect.width, strip_h), fill=(1, 1, 1))
                    p.add_redact_annot(fitz.Rect(0, p.rect.height - strip_h, p.rect.width, p.rect.height), fill=(1, 1, 1))
                    p.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
            doc.set_metadata(meta)
            out_bytes = _save_pdf_bytes(doc, garbage=3)
            return {
                'success': True,
                'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
                'pagesModified': len(prev_rects) or total_pages,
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
        recorded_rects = {}
        bates_counter = bates_start
        pages_modified = 0

        for p_idx in indices:
            if skip_first and p_idx == 0:
                continue
            page = doc[p_idx]
            pw = page.rect.width
            ph = page.rect.height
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
                # Expand box width gently if center/single slot has longer text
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

                page.insert_textbox(draw_rect, txt, fontsize=font_size, fontname="helv", color=color, align=align)
                p_rects.append([round(draw_rect.x0 - 1, 2), round(draw_rect.y0 - 1, 2), round(draw_rect.x1 + 1, 2), round(draw_rect.y1 + 1, 2)])

            if p_rects:
                recorded_rects[str(p_idx)] = p_rects
                pages_modified += 1

        if recorded_rects:
            existing_kw = (meta.get('keywords') or '').strip()
            marker = f"{_HF_MARKER_PREFIX}{json.dumps(recorded_rects, separators=(',', ':'))}||"
            meta['keywords'] = f"{existing_kw} {marker}".strip()
            doc.set_metadata(meta)

        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'pagesModified': pages_modified,
            'mode': 'apply',
        }
    finally:
        doc.close()


# VISUAL PAGE CROPPING, AUTO-TRIM & AUTO-DESKEW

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
                    # First check if this is a camera photo of a white paper sheet sitting on a darker desk!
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
                # Emit clean normalized page containing ONLY the desk-trimmed, perspective-straightened paper
                img_buf = io.BytesIO()
                warped_paper_img.save(img_buf, format="JPEG", quality=93)
                new_w = min(cur_box.width, cur_box.width * 0.96)
                new_h = new_w * (warped_paper_img.height / float(max(1, warped_paper_img.width)))
                new_p = out_doc.new_page(width=new_w, height=new_h)
                new_p.insert_image(new_p.rect, stream=img_buf.getvalue())
                cropped += 1
            elif clip_rect is not None and clip_rect.width >= 36.0 and clip_rect.height >= 36.0:
                # Rebuild onto a clean normalized (0, 0, w, h) page via show_pdf_page so MediaBox == CropBox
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
    """Returns True if the page is a born-digital vector PDF page that should NEVER be rasterized"""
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
            # CRITICAL: Never deskew or rasterize born-digital vector pages (prevents tilting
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

        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'deskewedCount': deskewed_count,
            'results': results,
        }
    finally:
        doc.close()


# SPLIT / EXTRACT & PDF <-> WORD / EXCEL / IMAGES

def split_extract_pages(pdf_bytes: bytes, mode='extract_range', range_str='1', every_n=1, filename='document.pdf', password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total = len(doc)
        stem = os.path.splitext(os.path.basename(filename or 'document.pdf'))[0]
        stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', stem).strip() or 'document'

        if mode == 'extract_range':
            indices = _parse_page_range(range_str, total)
            if not indices:
                return {'success': False, 'error': 'No valid pages found in range.'}
            out_doc = fitz.open()
            for idx in indices:
                out_doc.insert_pdf(doc, from_page=idx, to_page=idx)
            out_bytes = _save_pdf_bytes(out_doc, garbage=3)
            out_doc.close()
            return {
                'success': True,
                'isZip': False,
                'mimeType': 'application/pdf',
                'filename': f"{stem}_extracted_p{indices[0]+1}-{indices[-1]+1}.pdf",
                'fileBase64': base64.b64encode(out_bytes).decode('ascii'),
                'pageCount': len(indices),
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
    """Cluster isolated vector artwork (logos, charts, diagrams, vector signatures) outside tables"""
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
        # Skip single flat solid-fill background boxes (code blocks, callout shading, note accents) —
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
        # Require at least 2 distinct vector drawing primitives so lone decorative frames are never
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
    """Generic table validator shared by Word (.docx) & Excel (.xlsx) exports."""
    try:
        tr = fitz.Rect(tbl.bbox)
    except Exception:
        return False
    if tr.width < 36.0 or tr.height < 16.0:
        return False

    rows = tbl.extract() or []
    if not rows:
        return False

    # Count non-empty cells and verify at least 2 distinct columns actually carry content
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

    # Verify substantial multi-column geometry (reject decorative 3pt accent bar + 1 body column!)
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

    # Require either >= 2 non-empty rows OR explicit stroked border geometry inside/around the table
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
    """Extract an isolated raster image directly from its PDF XRef (compositing /SMask transparency"""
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
    """Batch-render isolated non-text vector graphic/chart clips for a page using ONE single-page"""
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
    """Build a high-fidelity ISO OpenXML <w:tbl> with exact <w:tblGrid> column widths, merged cells"""
    tb_rect = fitz.Rect(tbl.bbox)
    raw_rows = tbl.extract() or []
    if not raw_rows:
        return ""

    # Derive canonical sorted column X-edges and row Y-edges from actual cell bboxes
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

    # Guard against degenerate grid detection: fall back cleanly to raw_rows grid if mismatch is
    use_exact_grid = (len(cell_rects_all) > 0 and n_cols >= 1 and n_rows >= 1 and n_cols <= 40 and n_rows <= 400)
    if not use_exact_grid:
        n_rows = len(raw_rows)
        n_cols = max((len(r) for r in raw_rows), default=1)
        col_w_pt = [avail_w_pt / float(max(1, n_cols))] * n_cols
        col_edges = [tb_rect.x0 + i * (tb_rect.width / float(max(1, n_cols))) for i in range(n_cols + 1)]
        row_edges = [tb_rect.y0 + i * (tb_rect.height / float(max(1, n_rows))) for i in range(n_rows + 1)]
    else:
        col_w_pt = [max(18.0, col_edges[i + 1] - col_edges[i]) for i in range(n_cols)]

    # Scale widths proportionally ONLY if total table width exceeds Word printable content width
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

    # Map every grid slot (r, c) -> owner cell rect + span info (handles both horizontal & vertical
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

            # Extract rich text paragraphs directly inside cell rect (NO image decoding via _DOCX_TEXT_FLAGS!)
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


def _merge_same_baseline_lines(raw_lines: list, tab_gap_pt: float = 24.0) -> list:
    """Groups PyMuPDF lines that sit on the exact same horizontal baseline (e.g., '1.1' +"""
    if not raw_lines:
        return []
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
        cy = 0.5 * (y0 + y1)
        lh = max(6.0, y1 - y0)
        placed = False
        for row in reversed(rows[-4:]):
            r_cy = row["_cy"]
            r_h = max(row["_h"], lh)
            if abs(cy - r_cy) <= max(3.5, r_h * 0.36):
                row["_items"].append((float(lb[0]), float(lb[2]), y0, y1, vis_spans))
                row["_cy"] = 0.5 * (row["_cy"] + cy)
                row["_h"] = r_h
                placed = True
                break
        if not placed:
            rows.append({"_cy": cy, "_h": lh, "_items": [(float(lb[0]), float(lb[2]), y0, y1, vis_spans)]})

    out = []
    for row in rows:
        items = sorted(row["_items"], key=lambda it: it[0])
        segments = [{"x0": items[0][0], "x1": items[0][1], "y0": items[0][2], "y1": items[0][3], "spans": list(items[0][4])}]
        for (ix0, ix1, iy0, iy1, ispans) in items[1:]:
            prev = segments[-1]
            gap = ix0 - prev["x1"]
            if gap >= tab_gap_pt:
                segments.append({"x0": ix0, "x1": ix1, "y0": iy0, "y1": iy1, "spans": list(ispans)})
            else:
                # Merge cleanly with single space if separated by >= 1.5pt
                if gap >= 1.5 and prev["spans"]:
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
                prev["spans"].extend(ispans)
                prev["x1"] = max(prev["x1"], ix1)
                prev["y0"] = min(prev["y0"], iy0)
                prev["y1"] = max(prev["y1"], iy1)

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
    """Document-wide generic analyzer (works on ANY PDF, 1 page or 500 pages):"""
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
    """Generic Cross-Block Paragraph Reconstructor (solves single-line PDF block fragmentation!):"""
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

        # Monospace/code blocks merge consecutive tightly spaced lines with explicit line breaks
        if prev["_is_mono"] and ln["_is_mono"] and -2.0 <= v_gap <= max(7.0, line_h * 0.75) and abs(dx0) <= 48.0:
            groups[-1].append(ln)
            continue

        # Never merge across headings, tabs, font-size changes, bullet starts, or large vertical gaps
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
        # Ensure previous line actually wrapped near the right margin (unless it ended mid-sentence)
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
    """Build valid OOXML word/header*.xml (<w:hdr>) or word/footer*.xml (<w:ftr>) with right tab"""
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
                # Preserve exact font/size/color styling on dynamic PAGE / SECTIONPAGES fields!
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

    # If a header logo sits alongside the first header line (e.g. logo on left, title on right)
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
            # Left + Right (or Left + Center + Right) cleanly pinned with OOXML tab stops!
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
                # Logo on left + right-aligned header title on same baseline via right tab stop!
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


def export_to_docx(pdf_bytes: bytes, filename='document.pdf', password=None):
    """Pure-CPU High-Fidelity Generic PDF -> Word (.docx) Reconstruction Engine (ZERO ML/DL, ZERO"""
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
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
            h_key = hashlib.sha1(img_bytes).hexdigest()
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
            # Keep comfortable top/bottom margins when native headers/footers are present so Word never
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

        # Pre-check which pages share a repeating section (enables dynamic PAGE/SECTIONPAGES fields)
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

            # Reuse drawings & visual lines already extracted once in _detect_doc_running_hf_and_margins!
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

            # 2. Reuse pre-merged visual lines on this page, excluding running header/footer bands
            all_vis_lines = hf_info.pop("all_vis_lines", None)
            if all_vis_lines is None:
                text_dict = page.get_text("dict", flags=_DOCX_TEXT_FLAGS) or {}
                raw_text_blocks = [b for b in text_dict.get("blocks", []) if b.get("type") == 0 and b.get("lines")]
                all_raw_lines = [ln for b in raw_text_blocks for ln in b.get("lines", [])]
                all_vis_lines = _merge_same_baseline_lines(all_raw_lines, tab_gap_pt=24.0)
            body_vis_lines = [
                ln for ln in all_vis_lines
                if (ln["bbox"][1] >= hdr_y_cut - 1.0 or not hf_info["hdr_lines"])
                and (ln["bbox"][3] <= ftr_y_cut + 1.0 or not hf_info["ftr_lines"])
            ]
            # Extra filter: exclude exact header/footer lines already placed in <w:hdr>/<w:ftr>
            hdr_line_boxes = [fitz.Rect(h["bbox"]) for h in hf_info["hdr_lines"]]
            ftr_line_boxes = [fitz.Rect(f["bbox"]) for f in hf_info["ftr_lines"]]
            body_vis_lines = [
                ln for ln in body_vis_lines
                if not any((fitz.Rect(ln["bbox"]) & hb).get_area() >= 0.65 * max(1.0, fitz.Rect(ln["bbox"]).get_area()) for hb in hdr_line_boxes)
                and not any((fitz.Rect(ln["bbox"]) & fb).get_area() >= 0.65 * max(1.0, fitz.Rect(ln["bbox"]).get_area()) for fb in ftr_line_boxes)
            ]
            text_rects = [fitz.Rect(ln["bbox"]) for ln in body_vis_lines]

            # 3. Extract STRICTLY VERIFIED multi-column tables (generic multi-column pre-filter skips pure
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
            toc_like_lines = sum(1 for ln in tab_body_lines if re.search(r'(?:\.{3,}|\s)\d{1,4}\s*$', ln.get("_text", "")))
            is_toc_page = len(tab_body_lines) >= 4 and (toc_like_lines / float(max(1, len(tab_body_lines)))) >= 0.60
            has_grid_geometry = (len(v_rule_xs) >= 3 and len(h_rule_ys) >= 2) or (len(cell_col_xs) >= 2 and body_draw_count >= 4)
            has_ruled_multi_col = (len(h_rule_ys) >= 2 and len(tab_body_lines) >= 2 and not is_toc_page)
            has_borderless_multi_col = (len(tab_body_lines) >= 4 and len(body_vis_lines) >= 4 and not is_toc_page)
            should_probe_tables = (len(drawings) < 350) and (body_draw_count < 300) and (has_grid_geometry or has_ruled_multi_col or has_borderless_multi_col)
            if should_probe_tables:
                try:
                    t_clip = fitz.Rect(0.0, max(0.0, hdr_y_cut), pw, min(ph, ftr_y_cut))
                    if has_grid_geometry or has_ruled_multi_col:
                        finder = page.find_tables(clip=t_clip)
                    else:
                        finder = page.find_tables(clip=t_clip, vertical_strategy="text", horizontal_strategy="text")
                    for tbl in (finder.tables if finder else []):
                        if _is_verified_pdf_table(page, tbl, drawings):
                            tr = fitz.Rect(tbl.bbox)
                            if tr.y1 <= hdr_y_cut + 2.0 or tr.y0 >= ftr_y_cut - 2.0:
                                continue
                            table_objs.append(tbl)
                            table_rects.append(tr)
                except Exception as exc_t:
                    LOGGER.debug("export_to_docx find_tables page %d notice: %s", p_idx, exc_t)

            # 4. Extract CLEAN ISOLATED raster images via fast get_images + get_image_rects + XRef cache!
            body_image_items = []  # {'rect': Rect, 'png': bytes, 'ext': 'png'|'jpg', 'behind': bool}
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
                for info in raw_img_entries:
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

            # 5. Stable document-aware margins (never distorted by page numbers or single indented pages!)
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

            # Emit behind-text cover art at the very start of the page
            cover_bg_xmls = []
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

            # Assemble page body elements as (rect, kind, builder_payload) for true reading order + real
            elements = []

            # A) Verified Tables
            for tbl in table_objs:
                tr = fitz.Rect(tbl.bbox)
                tbl_xml = _build_word_table_xml(page, tbl, drawings, avail_w_pt, left_m, annot_overlays)
                if tbl_xml:
                    tables_exported += 1
                    elements.append((tr, "table", tbl_xml))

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

            # C) Body Text Lines outside Verified Tables -> Cross-Block Paragraph Reconstruction!
            non_tbl_lines = [
                ln for ln in body_vis_lines
                if not any(
                    fitz.Rect(ln["bbox"]).intersects(tr)
                    and (fitz.Rect(ln["bbox"]) & tr).get_area() > 0.45 * max(1.0, fitz.Rect(ln["bbox"]).get_area())
                    for tr in table_rects
                )
            ]

            # Detect established left-indent / bullet column stops on this page (prevents false center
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
                para_groups = (
                    _reconstruct_paragraphs_from_lines(top_lns, left_m, col_right_edge, body_median_sz, drawings, page.rect)
                    + _reconstruct_paragraphs_from_lines(ml, left_m, mid_x_pg - 6.0, body_median_sz, drawings, page.rect)
                    + _reconstruct_paragraphs_from_lines(mr, mid_x_pg + 6.0, col_right_edge, body_median_sz, drawings, page.rect)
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

                # Strict generic alignment classifier (eliminates false centering on indented bullets/body!)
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

                # Preserve shaded callout / code block background + left accent border cleanly!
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

            # Order body elements cleanly (preserving 2-column reading order when applicable)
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
                    # Cap first-element top offset cleanly (allow real cover/pushed spacing up to 240pt!)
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

            # Build section XML ONLY at real section boundaries (avoids creating unused orphan header/footer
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
        doc.close()


def _parse_excel_typed_value(raw_str: str):
    """Smart pure-CPU Excel data type parser (numbers, currencies, percentages, accounting"""
    s = _sanitize_xml_text(raw_str).strip()
    if not s:
        return ("", None, False)
    # Collapse internal newlines only for numeric detection; keep multiline strings intact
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

    # 2. Currency or Accounting Negative: e.g. $1,234.56, ₹ 45,000, ($1,200.00), (450.50), Rs. 1,200
    m_cur = re.match(
        r'^(\(?)\s*(?:([₹$€£])|(?:Rs\.?|INR|USD|EUR|GBP)\s+)?\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*(\)?)$',
        s,
        flags=re.IGNORECASE,
    )
    if m_cur and (bool(m_cur.group(1)) == bool(m_cur.group(4))):
        sym = m_cur.group(2) or ""
        num_str = m_cur.group(3)
        is_acct_neg = bool(m_cur.group(1))
        has_prefix_word = bool(re.search(r'(?:Rs\.?|INR|USD|EUR|GBP)', s, flags=re.I))
        # Preserve leading-zero codes like "00123" unless formatted as currency/decimal
        digits_only = num_str.lstrip('+-').replace(',', '')
        if not sym and not has_prefix_word and not is_acct_neg and '.' not in digits_only and len(digits_only) > 1 and digits_only.startswith('0'):
            return (s, None, False)
        # Preserve huge reference/account numbers (> 15 digits lose IEEE-754 precision in Excel!)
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
    """Tier-2 Pure-CPU Borderless Table Extractor (NumPy 1D X-gutter projection + Y-baseline"""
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

    # 2. Split each visual row into horizontal clusters separated by >= 14pt column gaps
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

    # 3. Group contiguous bands of multi-column rows (>= 2 columns) into table candidates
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


def export_to_xlsx(pdf_bytes: bytes, filename='document.pdf', password=None):
    """Pure-CPU High-Fidelity PDF -> Excel (.xlsx) Reconstruction Engine (ZERO ML/DL, ZERO extra"""
    if openpyxl is None:
        return {'success': False, 'error': 'openpyxl is not installed on the server.'}

    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        stem = os.path.splitext(os.path.basename(filename or 'document.pdf'))[0]
        stem = re.sub(r'[^a-zA-Z0-9_\-. ]', '_', stem).strip() or 'document'

        wb = openpyxl.Workbook()
        default_ws = wb.active
        sheets_added = 0
        tables_found = 0
        stitched_continuations = 0

        thin_side = XLSide(style='thin', color='CBD5E1')
        cell_border = XLBorder(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
        default_hdr_fill = XLFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")

        def _norm_header_sig(row_vals):
            return tuple(re.sub(r'\s+', ' ', str(v or '').strip().lower()) for v in row_vals)

        def _sample_cell_text_style(page, rect):
            try:
                clip_r = fitz.Rect(rect.x0 - 0.5, rect.y0 - 0.5, rect.x1 + 0.5, rect.y1 + 0.5) & page.rect
                td = page.get_text("dict", clip=clip_r) or {}
                for blk in td.get("blocks", []):
                    if blk.get("type") != 0:
                        continue
                    for ln in blk.get("lines", []):
                        for sp in ln.get("spans", []):
                            if (sp.get("text") or "").strip():
                                fl = int(sp.get("flags", 0) or 0)
                                rf = str(sp.get("font") or "").lower()
                                is_b = bool(fl & 16) or ('bold' in rf)
                                is_i = bool(fl & 2) or ('italic' in rf or 'oblique' in rf)
                                ci = int(sp.get("color", 0) or 0)
                                hx = f"{(ci >> 16) & 255:02X}{(ci >> 8) & 255:02X}{ci & 255:02X}"
                                return is_b, is_i, hx
            except Exception:
                pass
            return False, False, "0F172A"

        # State for multi-page table stitching
        last_tbl_ctx = None  # {'ws', 'n_cols', 'hdr_sig', 'next_row', 'page_idx', 'col_types'}

        def _write_table_rows(ws, page, drawings, struct, start_excel_row, skip_first_row=False):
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
                    is_b, is_i, txt_hex = _sample_cell_text_style(page, c_rect) if c_rect else (False, False, "0F172A")
                    fill_hex = _sample_rect_fill_hex(drawings, c_rect, page.rect) if c_rect else ""

                    # Ensure readable contrast if sampled text color is pure white on unshaded cell
                    if txt_hex == "FFFFFF" and not fill_hex:
                        txt_hex = "0F172A"

                    cell.font = XLFont(
                        name="Calibri",
                        size=10,
                        bold=(is_b or is_hdr_row),
                        italic=is_i,
                        color=txt_hex,
                    )
                    if fill_hex:
                        cell.fill = XLFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")
                    elif is_hdr_row:
                        cell.fill = default_hdr_fill

                    h_align = "right" if (is_num and not is_hdr_row) else "left"
                    cell.alignment = XLAlign(horizontal=h_align, vertical="center", wrap_text=True)
                    cell.border = cell_border
                    if isinstance(typed_val, str) and "\n" in typed_val:
                        max_lines_in_row = max(max_lines_in_row, typed_val.count("\n") + 1)

                ws.row_dimensions[cur_r].height = max(20, min(120, max_lines_in_row * 16 + 6))
                cur_r += 1

            # Apply merged cells cleanly (adjusting row coordinates for stitching offset)
            for (mr0, mc0, mr1, mc1) in merges:
                if skip_first_row and mr1 == 0:
                    continue
                adj_r0 = start_excel_row + max(0, mr0 - row_offset)
                adj_r1 = start_excel_row + max(0, mr1 - row_offset)
                if adj_r1 >= adj_r0 and mc1 >= mc0 and ((adj_r1 > adj_r0) or (mc1 > mc0)):
                    try:
                        ws.merge_cells(start_row=adj_r0, start_column=mc0 + 1, end_row=adj_r1, end_column=mc1 + 1)
                        # Re-apply border across all cells inside merged range so Excel renders unbroken gridlines
                        for br in range(adj_r0, adj_r1 + 1):
                            for bc in range(mc0 + 1, mc1 + 2):
                                ws.cell(row=br, column=bc).border = cell_border
                    except Exception:
                        pass
            return cur_r

        for p_idx in range(len(doc)):
            page = doc[p_idx]
            ph = max(1.0, float(page.rect.height))
            drawings = []
            try:
                drawings = page.get_drawings() or []
            except Exception:
                drawings = []

            # Tier 1: Strictly verified lattice tables via PyMuPDF find_tables()
            page_tables = []
            try:
                finder = page.find_tables()
                for tbl in (finder.tables if finder else []):
                    if not _is_verified_pdf_table(page, tbl, drawings):
                        continue
                    st = _extract_lattice_table_struct(page, tbl)
                    if st and st["rows"] and any(any(c for c in r) for r in st["rows"]):
                        page_tables.append(st)
            except Exception as exc:
                LOGGER.debug("export_to_xlsx lattice skipped on page %d: %s", p_idx, exc)

            # Tier 2: Borderless Stream fallback via NumPy 1D X-gutter clustering when no lattice tables found
            if not page_tables:
                try:
                    page_tables = _extract_borderless_stream_tables(page)
                except Exception as exc_st:
                    LOGGER.debug("export_to_xlsx stream fallback skipped on page %d: %s", p_idx, exc_st)

            page_tables.sort(key=lambda t: float(t["bbox"].y0))

            if page_tables:
                for t_idx, st in enumerate(page_tables, 1):
                    n_cols = len(st["rows"][0]) if st["rows"] else 0
                    if n_cols == 0:
                        continue
                    hdr_sig = _norm_header_sig(st["rows"][0])
                    first_row_nums = sum(1 for v in st["rows"][0] if _parse_excel_typed_value(v)[2])
                    # Check if this first table on Page N+1 stitches cleanly onto trailing table from Page N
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
                        next_r = _write_table_rows(ws, page, drawings, st, last_tbl_ctx["next_row"], skip_first_row=same_header)
                        last_tbl_ctx["next_row"] = next_r
                        last_tbl_ctx["page_idx"] = p_idx
                        stitched_continuations += 1
                    else:
                        tables_found += 1
                        sheets_added += 1
                        ws_title = f"P{p_idx + 1}_Table_{t_idx}"[:31]
                        ws = wb.create_sheet(title=ws_title)
                        next_r = _write_table_rows(ws, page, drawings, st, start_excel_row=1, skip_first_row=False)
                        ws.freeze_panes = "A2"
                        last_tbl_ctx = {
                            "ws": ws,
                            "n_cols": n_cols,
                            "hdr_sig": hdr_sig,
                            "next_row": next_r,
                            "page_idx": p_idx,
                        }
            else:
                # Clear stitch context across non-table pages; keep clean text fallback sheet if page has text
                last_tbl_ctx = None
                lines = [ln.strip() for ln in (page.get_text("text") or "").splitlines() if ln.strip()]
                if lines:
                    ws = wb.create_sheet(title=f"Page_{p_idx + 1}_Text"[:31])
                    sheets_added += 1
                    for r_i, ln in enumerate(lines, 1):
                        cols = re.split(r'\t+|\s{2,}', ln)
                        for c_i, val in enumerate(cols, 1):
                            t_val, n_fmt, is_num = _parse_excel_typed_value(val)
                            c = ws.cell(row=r_i, column=c_i, value=t_val)
                            if n_fmt:
                                c.number_format = n_fmt
                            c.alignment = XLAlign(horizontal="right" if is_num else "left", vertical="top", wrap_text=True)

        if sheets_added > 0:
            wb.remove(default_ws)
            # Auto-fit column widths across every sheet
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
        else:
            default_ws.title = "Empty"
            default_ws.cell(row=1, column=1, value="No tables or text found in PDF.")

        buf = io.BytesIO()
        wb.save(buf)
        return {
            'success': True,
            'filename': f"{stem}.xlsx",
            'mimeType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'fileBase64': base64.b64encode(buf.getvalue()).decode('ascii'),
            'tablesFound': tables_found,
            'stitchedContinuations': stitched_continuations,
            'sheetsCreated': max(1, sheets_added),
        }
    finally:
        doc.close()


def export_to_images(pdf_bytes: bytes, page_range='all', dpi=150, img_format='png', filename='document.pdf', password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        indices = _parse_page_range(page_range, len(doc))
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
    """Sample the exact background RGB (0..1 tuple) of the target page in the currently open PDF"""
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
            # If the selected target page is an uncolored empty blank page inside a tinted document,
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
    """Reconstruct a scanned image into a clean, 100% editable native PDF page:"""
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

    # 1. Paint exact document page background color (wrapped in /PDFEditorBg so it can be re-tinted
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

    # Prepare crisp vector fonts (Regular, Bold, and Devanagari if Indic words detected)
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
            # Snap near-neutral dark gray/charcoal ink to crisp readable dark slate/black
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

                # Also handle horizontal-only ruled bills (e.g., header divider + row dividers without vertical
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

                # Draw crisp native vector table directly onto the PDF page + build Interactive Table Editor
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

    # 3. EXTRACT NON-TEXT GRAPHICS, LOGOS & SIGNATURES (MATCHED TO DOC BACKGROUND!)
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

                # Build clean RGBA cutout with transparent paper background so it blends natively onto doc_bg_rgb!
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

    # 4. RECONSTRUCT EDITABLE NATIVE VECTOR TEXT (FONT SIZE, BOLD, COLOR, ALIGNMENT)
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

        # Split visual line into coherent phrases across large column/tab gaps so aligned fields stay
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

            # Keep rendered width neatly inside measured phrase width without overlapping adjacent column
            try:
                tw_meas = float(use_fobj.text_length(txt, fontsize=fs))
            except Exception:
                tw_meas = len(txt) * fs * 0.52
            if tw_meas > p_box_w * 1.25 and tw_meas > 1.0:
                fs = max(6.0, fs * min(1.0, (p_box_w * 1.15) / tw_meas))

            # Center single-phrase heading lines nicely if visually centered on the page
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
    """Converts one or more images into crisp, border-free, straightened PDF page(s)."""
    if not images_list:
        return {'success': False, 'error': 'Please provide at least one image.'}

    img_doc = fitz.open()
    total_docs_detected = 0
    deskewed_imgs = 0
    reconstructed_tables_all = []  # [{'pageOffset': int, 'tableData': dict}]
    try:
        pages_added = 0
        # When insert_as_text is requested, verify OCR engine & sample open PDF's page background color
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

                    # Cap huge smartphone originals cleanly at 2800px max edge for fast sharp processing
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

        # Merge into existing open PDF if requested, preserving ALL existing pages cleanly!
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


# VISUAL PDF COMPARE (SIDE-BY-SIDE VERSION DIFF)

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


def compare_pdfs(old_bytes: bytes, new_bytes: bytes, password=None):
    doc_old = _open_pdf_bytes(old_bytes, password)
    doc_new = _open_pdf_bytes(new_bytes, password)
    try:
        max_pages = max(len(doc_old), len(doc_new))
        pages_out = []
        changes_summary = []
        change_id = 1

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
                    'id': change_id, 'pageIndex': p_idx, 'kind': 'deleted',
                    'oldText': f'Entire Page {p_idx + 1} removed', 'newText': '',
                    'oldRect': [0, 0, old_w, old_h], 'newRect': None
                })
                old_boxes.append([4, 4, old_w - 4, old_h - 4])
                change_id += 1
            elif has_new and not has_old:
                changes_summary.append({
                    'id': change_id, 'pageIndex': p_idx, 'kind': 'added',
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
                        'oldText': old_txt,
                        'newText': new_txt,
                        'oldRect': o_merged[0] if o_merged else None,
                        'newRect': n_merged[0] if n_merged else None,
                    })
                    change_id += 1

                # Visual/image diff using NumPy if no text diff captured graphic changes
                if np is not None:
                    try:
                        im_o = Image.open(io.BytesIO(doc_old[p_idx].get_pixmap(dpi=72, alpha=False).tobytes("png"))).convert("L")
                        im_n = Image.open(io.BytesIO(doc_new[p_idx].get_pixmap(dpi=72, alpha=False).tobytes("png"))).convert("L")
                        if im_n.size != im_o.size:
                            im_n = im_n.resize(im_o.size)
                        diff = np.abs(np.array(im_o, dtype=np.int16) - np.array(im_n, dtype=np.int16))
                        mask = diff > 28
                        if int(mask.sum()) > 120:
                            # Divide into coarse 24x24 grid tiles to find visual diff regions
                            gh, gw = mask.shape
                            step_y = max(16, gh // 20)
                            step_x = max(16, gw // 16)
                            sx = new_w / float(gw)
                            sy = new_h / float(gh)
                            raw_v = []
                            for y in range(0, gh, step_y):
                                for x in range(0, gw, step_x):
                                    tile = mask[y:y + step_y, x:x + step_x]
                                    if tile.mean() > 0.05:
                                        raw_v.append((x * sx, y * sy, min(gw, x + step_x) * sx, min(gh, y + step_y) * sy))
                            if raw_v and not old_boxes and not new_boxes:
                                visual_boxes = _merge_boxes(raw_v, pad=1.0)[:15]
                                changes_summary.append({
                                    'id': change_id,
                                    'pageIndex': p_idx,
                                    'kind': 'visual',
                                    'oldText': 'Visual / graphic layout changed',
                                    'newText': f'{len(visual_boxes)} visual region(s) differ',
                                    'oldRect': visual_boxes[0] if visual_boxes else None,
                                    'newRect': visual_boxes[0] if visual_boxes else None,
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
                'visualRects': visual_boxes,
            })

        return {
            'success': True,
            'totalPages': max_pages,
            'oldPageCount': len(doc_old),
            'newPageCount': len(doc_new),
            'totalChanges': len(changes_summary),
            'pages': pages_out,
            'changes': changes_summary,
        }
    finally:
        doc_old.close()
        doc_new.close()


# BOOKMARKS (TOC) EDITOR & CLICKABLE HYPERLINKS

def get_bookmarks(pdf_bytes: bytes, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        raw_toc = doc.get_toc(simple=True) or []
        items = []
        for entry in raw_toc:
            if len(entry) >= 3:
                items.append({
                    'level': max(1, int(entry[0])),
                    'title': str(entry[1]),
                    'page': max(1, int(entry[2])),
                })
        return {
            'success': True,
            'bookmarks': items,
            'pageCount': len(doc),
        }
    finally:
        doc.close()


def set_bookmarks(pdf_bytes: bytes, bookmarks: list, password=None):
    doc = _open_pdf_bytes(pdf_bytes, password)
    try:
        total = len(doc)
        clean_toc = []
        prev_level = 0
        for item in (bookmarks or []):
            title = str(item.get('title') or '').strip()
            if not title:
                continue
            lvl = max(1, int(item.get('level', 1) or 1))
            # PyMuPDF TOC spec requires first entry level=1 and level jumps of at most +1
            if not clean_toc:
                lvl = 1
            elif lvl > prev_level + 1:
                lvl = prev_level + 1
            page_num = max(1, min(total, int(item.get('page', 1) or 1)))
            clean_toc.append([lvl, title, page_num])
            prev_level = lvl

        doc.set_toc(clean_toc)
        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'bookmarkCount': len(clean_toc),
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

        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'linkCountOnPage': len(page.get_links() or []),
        }
    finally:
        doc.close()


# ONE-CLICK FLATTEN PDF & PRIVACY METADATA SANITIZER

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


# DOCUMENT SEARCH & REPLACE (NATIVE PDF TEXT)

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

            # Collect original font size & color from overlapping spans before redacting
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
                page.add_redact_annot(fitz.Rect(r.x0 - 0.5, r.y0 + 0.3, r.x1 + 0.5, r.y1 - 0.3), fill=(1, 1, 1))

            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)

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

        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'replacementsCount': replacements,
        }
    finally:
        doc.close()


# BATCH MULTI-PDF STUDIO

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
                    out_bytes = _save_pdf_bytes(doc, garbage=3)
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


# ENHANCE QUALITY SUITE (ERRORS, FONT SMOOTHING, IMAGES, UNIFORMITY)

def _extract_xref_pil_rgba(doc, xref: int):
    """Safely extracts an image XRef as PIL Image (RGB or RGBA with smask preserved)."""
    base_pix = fitz.Pixmap(doc, xref)
    img_meta = doc.extract_image(xref) or {}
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
    """Repairs PyMuPDF page.replace_image() / xref_copy() dictionary defects that break"""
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

        # 2. Replace indirect /ICCBased ColorSpace injected by PyMuPDF insert_image with direct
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

        # 3. Strip any remaining keys whose value is literally 'null' without touching the binary image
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
    """Robustly encodes a PIL Image to PNG or JPEG bytes without triggering Pillow's"""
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
            # Safe fallback: non-optimized JPEG, or lossless PNG if JPEG encoder rejects dimensions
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
    # Document/text images have mostly bright neutral paper + sharp dark strokes
    if bright_ratio >= 0.45 and low_sat_ratio >= 0.60 and 0.004 <= dark_ratio <= 0.45:
        return True
    # Also detect screenshots with light UI background and sharp bimodal contrast
    edges = cv2.Canny(gray, 70, 170)
    edge_ratio = float(np.mean(edges > 0))
    return bright_ratio >= 0.38 and low_sat_ratio >= 0.55 and edge_ratio >= 0.025


def _sharpen_and_smooth_raster_text(pil_img: Image.Image, strength: str = "balanced") -> tuple:
    """Smoothens dotted/broken/pixelated raster text without altering fonts:"""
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

    # 2. Edge-preserving bilateral smoothing (removes jagged compression halos while keeping glyph
    sigma_c = {"gentle": 18, "balanced": 28, "strong": 38}.get(strength, 28)
    arr = cv2.bilateralFilter(arr, d=5, sigmaColor=sigma_c, sigmaSpace=sigma_c)
    methods.append("edge-preserving bilateral smoothing")

    # 3. Gentle stroke-repair on dark text pixels (reconnects dotted/broken letters without altering
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
    l_ch = lab[:, :, 0]
    if strength in ("balanced", "strong"):
        # Morphological erosion on L-channel darkens 1px gaps inside dark strokes; blend ONLY inside dark
        k_sz = 2 if strength == "balanced" else 3
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
        closed_dark = cv2.erode(l_ch, kernel, iterations=1)
        # Apply gently only where pixels are near dark strokes (avoid thickening bright areas)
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
    """Multi-step image quality enhancer for both photos/diagrams and scanned document pages."""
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

    # 1. Background shadow cleanup on document/scan images (keeps colored logos/ink vivid!)
    if bg_cleanup and is_doc_like:
        cleaned_pil = _clean_scan_illumination(Image.fromarray(arr, mode="RGB"))
        clean_arr = np.array(cleaned_pil, dtype=np.uint8)
        # Blend by strength so 'gentle' stays subtle while 'balanced'/'strong' fully whiten gray shadows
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

    # 3. Smart upscaling on low-resolution images (low DPI or small pixel width)
    if upscale_denoise and (eff_dpi < 165.0 or max(h, w) < 900) and max(h, w) < 1800:
        up_scale = 2.0 if (eff_dpi < 115.0 or max(h, w) < 650) else 1.5
        nw = min(2800, int(round(w * up_scale)))
        nh = min(2800, int(round(h * up_scale)))
        if nw > w + 16 or nh > h + 16:
            arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
            if has_alpha and alpha_band is not None:
                alpha_band = alpha_band.resize((nw, nh), _PIL_LANCZOS)
            applied.append(f"{up_scale:.1f}x smart upscale")

    # 4. CLAHE local contrast + unsharp mask sharpening on Lab L-channel (preserves natural color
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
    l_ch = lab[:, :, 0]
    clip_lim = {"gentle": 1.3, "balanced": 1.8, "strong": 2.4}.get(strength, 1.8)
    clahe = cv2.createCLAHE(clipLimit=clip_lim, tileGridSize=(8, 8))
    l_clahe = clahe.apply(l_ch)
    # Blend CLAHE smoothly so photos & documents both look natural, never over-cooked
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
    """Executes one modular stage of the Enhance Quality pipeline:"""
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

            # 2. Check & repair page boxes, content streams, invalid annotations, and font maps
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

                # 2b. Clean & sanitize page content streams (repairs syntax/operator anomalies)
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

                # 2d. Inspect embedded fonts for missing Unicode mapping (warning only — never replaces fonts!)
                try:
                    for f_rec in doc.get_page_fonts(p_idx):
                        f_xref = f_rec[0]
                        if f_xref > 0:
                            obj_s = doc.xref_object(f_xref, compressed=True) or ""
                            if "/ToUnicode" not in obj_s and "/Encoding" not in obj_s and "/Subtype /Type1" not in obj_s:
                                missing_tounicode += 1
                except Exception:
                    pass

                # 2e. Inspect embedded image streams for corruption or invalid Adobe-breaking dictionary keys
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
                            # Auto-repair invalid '/Interpolate null' or stray null keys on Image XObjects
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

        # STAGE B: SMOOTHEN FONTS & SHARPEN TEXT (ZERO FONT CHANGES!)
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

        # STAGE C: IMAGE ENHANCEMENTS (UPSCALE, DE-NOISE, SHADOWS, DESKEW/TRIM, SHARPEN)
        if stage == 'enhance_images':
            bg_cleanup = bool(opts.get('bgCleanup', True))
            upscale_denoise = bool(opts.get('upscaleDenoise', True))
            deskew_crop = bool(opts.get('deskewCrop', False))

            deskewed_pages = 0
            failures = []
            applied_set = []

            # Optional deskew & dark scan border trimming on SCANNED target pages ONLY (skips born-digital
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

        # STAGE D: DOCUMENT UNIFORMITY PROFILE (ANALYZE DOMINANT STYLE FOR HARMONIZATION)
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

            for p_idx in target_indices:
                page = doc[p_idx]
                pw = float(page.rect.width)

                if table_align in ('left', 'center', 'right'):
                    try:
                        finder = page.find_tables()
                        tables = finder.tables if finder else []
                        ph = float(page.rect.height)
                        # Only align genuine multi-cell tables (>=4 substantial cells >=18x12pt, never 1x1 callouts with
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
                            src_snap = doc.tobytes(garbage=0)
                            for tbl in real_tables:
                                tb = fitz.Rect(tbl.bbox) & page.rect
                                if tb.width < 24 or tb.height < 24 or tb.width >= pw * 0.88 or tb.height >= ph * 0.85:
                                    continue
                                target_x0 = margin_pt if table_align == 'left' else (max(margin_pt, pw - margin_pt - tb.width) if table_align == 'right' else max(margin_pt, (pw - tb.width) * 0.5))
                                if abs(target_x0 - tb.x0) < 3.0:
                                    continue
                                dst_r = fitz.Rect(target_x0, tb.y0, target_x0 + tb.width, tb.y1)
                                # Safety check: skip shifting if destination overlaps unrelated outside text!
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
                                    # Cleanly strip out-of-table content on clip_doc so no neighbor text/images bleed in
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
                        # Snapshot non-empty text rects so we never shift an image onto text!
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
                            # Skip off-page/negative-coord artifacts, tiny icons, full-page covers, or giant banners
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
                            # Skip if moving image horizontally would collide with text sitting beside it!
                            if any(new_r.intersects(_tr) and not ir.intersects(_tr) for _tr in txt_rects_ia):
                                continue
                            pil_im, has_alpha, _ = _extract_xref_pil_rgba(doc, xr)
                            img_bytes = _encode_pil_for_pdf(pil_im, has_alpha=has_alpha, prefer_png=has_alpha)
                            # Transparent redaction removes ONLY the old image occurrence without painting a white box over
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
                        # Exclude invisible OCR text spans (render_mode == 3) so we NEVER turn hidden OCR text into
                        hidden_ocr_rects_fs = []
                        try:
                            for _tr in (page.get_texttrace() or []):
                                if _tr.get("type") == 3 and _tr.get("bbox"):
                                    hidden_ocr_rects_fs.append(fitz.Rect(_tr["bbox"]))
                        except Exception:
                            pass

                        # Exclude table regions so table column spacing is never collapsed
                        table_rects = []
                        try:
                            tf = page.find_tables()
                            if tf and getattr(tf, 'tables', None):
                                for tb_obj in tf.tables:
                                    if getattr(tb_obj, 'bbox', None):
                                        table_rects.append(fitz.Rect(tb_obj.bbox))
                        except Exception:
                            pass

                        # Extract visible word-level tokens with exact geometry, baseline origin & style across ALL blocks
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

                        # Resolve exact or closest available font across fonts_cache/, legacy fonts/, and OS/Ubuntu apt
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
                            # Try server.py's full fonts_cache + Ubuntu/Windows system font resolver if loaded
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

                        # Merge intra-word kerning splits (e.g. "Fi"+"le" or "Note"+":") from the same PDF line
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

                        # Detect real multi-column tab stops (>= 3 visual lines starting a right column at same X ±3pt)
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
                            # Split into prose segments ONLY at genuine column tab stops, key-value colons, or extreme jumps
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

                                # Only normalize genuinely broken spacing (literal double spaces, huge broken gaps from edits, or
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
                                # Group consecutive words with identical style into seamless single-spaced runs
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
    """Neutralize opaque full-page white background fill rectangles (e.g. from"""
    pw = max(1.0, float(page.rect.width))
    ph = max(1.0, float(page.rect.height))
    has_white_full = False
    try:
        for d in (page.get_drawings() or []):
            fill = d.get('fill')
            rect = d.get('rect')
            if fill and rect and len(fill) >= 3:
                if all(float(c) >= 0.96 for c in fill[:3]) and rect.width >= pw * 0.85 and rect.height >= ph * 0.85:
                    has_white_full = True
                    break
    except Exception:
        pass
    if not has_white_full:
        return 0

    # Replace white-fill + full-page rectangle paint blocks: `1 1 1 rg ... x y w h re f` -> `... re n`
    white_rect_pat = re.compile(
        rb'((?:1(?:\.0+)?\s+1(?:\.0+)?\s+1(?:\.0+)?\s+rg|1(?:\.0+)?\s+g)'
        rb'(?:\s+[^\n]{0,60}){0,3}\s+'
        rb'[-+]?\d*\.?\d+\s+[-+]?\d*\.?\d+\s+'
        rb'([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+re(?:\s+h)?\s+)(f\*?|B\*?)\b'
    )
    neutralized = 0
    for cx in (page.get_contents() or []):
        try:
            raw = doc.xref_stream(cx)
            if not raw:
                continue
            def _repl(m):
                nonlocal neutralized
                try:
                    rw = abs(float(m.group(2)))
                    rh = abs(float(m.group(3)))
                except Exception:
                    return m.group(0)
                if rw >= pw * 0.80 and rh >= ph * 0.80:
                    neutralized += 1
                    return m.group(1) + b'n'
                return m.group(0)
            updated = white_rect_pat.sub(_repl, raw)
            if updated != raw:
                doc.update_stream(cx, updated)
        except Exception:
            pass
    return neutralized


def _apply_multiply_bg_overlay(doc: fitz.Document, page: fitz.Page, rgb: tuple):
    """Fallback for pages whose opaque white background lives inside a nested Form XObject:"""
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
    """Applies a solid page background fill cleanly on ANY page (born-digital, white-backdrop"""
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
            # 1. Remove any prior /PDFEditorBg background layer so changing colors repeatedly always works!
            _strip_pdfeditor_bg_markers(doc, page)
            # 2. Neutralize any opaque full-page white backdrop rects in the page stream
            if not is_target_white:
                _neutralize_fullpage_white_backdrops(doc, page)

            # 3. Prepend clean marked background fill (works identically on blank content-less pages & full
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

            # 4. Self-verify with a fast 18-DPI corner probe: if an opaque white Form XObject still hides the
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

        out_bytes = _save_pdf_bytes(doc, garbage=3)
        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'pagesUpdated': len(indices),
            'color': color_hex,
        }
    finally:
        doc.close()


# UNIFIED HTTP ROUTE DISPATCHER (CALLED FROM server.py CustomHTTPRequestHandler.do_POST)

def _send_json(handler, status_code: int, payload: dict):
    body = json.dumps(payload).encode('utf-8')
    handler.send_response(status_code)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def handle_post_route(handler, content_length: int, verified_sid: str = None, append_action_fn=None, pre_parsed_payload: dict = None) -> bool:
    """Intercept and handle commercial feature POST routes."""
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

        if path == '/api/detect-scanned':
            res = detect_scanned_pages(_decode_b64_bytes(pdf_b64), password=password)
        elif path == '/api/ocr-pdf':
            res = ocr_pdf(
                _decode_b64_bytes(pdf_b64),
                page_range=payload.get('pageRange', 'all'),
                language=payload.get('language', 'eng'),
                auto_deskew=bool(payload.get('autoDeskew', False)),
                password=password,
            )
            detail_s = res.get('summaryText') or f"{res.get('wordsRecognized', 0)} words on {res.get('pagesProcessed', 0)} page(s)"
            handler.log_event('SUCCESS' if res.get('success') else 'WARNING', 'COMMERCIAL_OCR', f"OCR completed ({detail_s})")
            if res.get('success'):
                _audit('CONVERT_OCR', f"Smart Offline OCR completed ({detail_s}, lang={payload.get('language', 'eng')})")
        elif path == '/api/extract-all-text':
            res = extract_all_text(_decode_b64_bytes(pdf_b64), password=password)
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
        elif path == '/api/headers-footers':
            res = apply_headers_footers(_decode_b64_bytes(pdf_b64), payload, password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_HEADERS_FOOTERS', f"Headers/Footers ({res.get('mode')}) on {res.get('pagesModified', 0)} page(s)")
            if res.get('success'):
                _audit('INSERT_HEADERS_FOOTERS', f"Headers/Footers ({res.get('mode', 'apply')}) applied on {res.get('pagesModified', 0)} page(s)")
        elif path == '/api/crop-pages':
            res = crop_pages(_decode_b64_bytes(pdf_b64), payload, password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_CROP', f"Cropped {res.get('pagesCropped', 0)} page(s)")
            if res.get('success'):
                _audit('PAGES_CROP', f"Cropped/Auto-Trimmed {res.get('pagesCropped', 0)} page(s)")
        elif path == '/api/deskew-pages':
            res = deskew_pages(
                _decode_b64_bytes(pdf_b64),
                page_range=payload.get('pageRange', 'all'),
                current_page_index=payload.get('currentPageIndex', 0),
                password=password,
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
            )
            if res.get('success'):
                _audit('PAGES_SPLIT_EXTRACT', f"Split/Extract ({payload.get('mode', 'extract_range')}) -> {res.get('filename', 'output')}")
        elif path == '/api/export-docx':
            res = export_to_docx(_decode_b64_bytes(pdf_b64), filename=payload.get('filename', 'document.pdf'), password=password)
            if res.get('success'):
                _audit('CONVERT_EXPORT_DOCX', f"Exported PDF to Word (.docx): {res.get('filename', 'document.docx')}")
        elif path == '/api/export-xlsx':
            res = export_to_xlsx(_decode_b64_bytes(pdf_b64), filename=payload.get('filename', 'document.pdf'), password=password)
            if res.get('success'):
                _audit('CONVERT_EXPORT_XLSX', f"Exported PDF tables to Excel (.xlsx): {res.get('filename', 'tables.xlsx')}")
        elif path == '/api/export-images':
            res = export_to_images(
                _decode_b64_bytes(pdf_b64),
                page_range=payload.get('pageRange', 'all'),
                dpi=payload.get('dpi', 150),
                img_format=payload.get('format', 'png'),
                filename=payload.get('filename', 'document.pdf'),
                password=password,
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
            res = get_bookmarks(_decode_b64_bytes(pdf_b64), password=password)
        elif path == '/api/bookmarks/set':
            res = set_bookmarks(_decode_b64_bytes(pdf_b64), payload.get('bookmarks') or [], password=password)
            handler.log_event('SUCCESS', 'COMMERCIAL_BOOKMARKS', f"Saved {res.get('bookmarkCount', 0)} bookmark(s)")
            if res.get('success'):
                _audit('PAGES_BOOKMARKS', f"Updated PDF Table of Contents ({res.get('bookmarkCount', 0)} bookmark(s))")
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
            res = enhance_pdf_stage(
                _decode_b64_bytes(pdf_b64),
                stage=stage_name,
                options=payload.get('options') or {},
                password=password,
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
                _decode_b64_bytes(pdf_b64),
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
        _send_json(handler, status, res)
        return True
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        LOGGER.warning("Client disconnected before response completed on %s", path)
        return True
    except Exception as exc:
        tb = traceback.format_exc()
        LOGGER.error("Commercial route %s error: %s\n%s", path, exc, tb)
        try:
            handler.log_event('ERROR', 'COMMERCIAL_API_ERR', f"{path} failed: {exc}")
        except Exception as log_exc:
            LOGGER.debug("log_event failed: %s", log_exc)
        try:
            _send_json(handler, 500, {'success': False, 'error': str(exc)})
        except Exception:
            pass
        return True
