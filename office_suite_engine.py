"""
High-ROI Local-First PDF Suite Engine for PDF Master Editor Pro.
Covers all 4 local roadmap sprints with zero external cloud API dependencies:
  - Sprint 1: Split by Bookmarks (TOC), Split by Max File Size, Legal Bates Numbering, Blank Page Detection & Removal
  - Sprint 2: Export PDF -> PowerPoint (.pptx), Size Breakdown Analyzer, PDF/A-2b Archival Export, OCR Language Discovery
  - Sprint 3: Multi-Format Creation (DOCX/XLSX/CSV/PPTX/HTML/MD/TXT/Images -> PDF) with Tier 1 Pure-Python + Tier 2 Auto-Detected LibreOffice
  - Sprint 4: In-Place Embedded Image Replace/Crop/Rotate/Flip/Resize, Search & Local PII Auto-Redaction (Luhn/Verhoeff), 1-Click Auto-Detect Form Fields
"""

import base64
import csv
import html
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageOps

LOGGER = logging.getLogger('office_suite_engine')


def _safe_find_tables(page, **kwargs):
    """Run page.find_tables() via shared layout helper."""
    import layout_container_engine as _lce_t
    return _lce_t.safe_find_tables(page, **kwargs)


def _sanitize_office_log(val, max_len: int = 240) -> str:
    raw = str(val or '').replace('\r', ' ').replace('\n', ' ')
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', ' '.join(raw.split()))[:max_len]


def _record_office_failure(handler, audit_fn, clean_path: str, err_msg: str, code: str = 'OFFICE_API_ERR'):
    """Log office/export failures to server logs and audit ledger."""
    safe_code = re.sub(r'[^A-Z0-9_]', '_', str(code or 'OFFICE_API_ERR').upper())[:48] or 'OFFICE_API_ERR'
    safe_path = _sanitize_office_log(clean_path, 120) or '/api/office'
    clean_err = _sanitize_office_log(err_msg, 240) or 'Unknown error'
    detail = f"{safe_path} failed: {clean_err}".replace('\r', ' ').replace('\n', ' ')
    LOGGER.error("[%s] %s", safe_code, detail)
    try:
        if hasattr(handler, 'log_event'):
            handler.log_event('ERROR', safe_code, detail)
    except Exception as log_exc:
        LOGGER.debug("office log_event skipped: %s", str(log_exc).replace('\r', ' ').replace('\n', ' ')[:160])
    action_map = {
        '/api/export-pptx': 'EXPORT_PPTX_FAILED',
        '/api/convert/pdfa': 'CONVERT_PDFA2B_FAILED',
        '/api/convert/to-pdf': 'CONVERT_OFFICE_TO_PDF_FAILED',
        '/api/convert/preview': 'CONVERT_PREVIEW_FAILED',
    }
    try:
        audit_fn(action_map.get(safe_path, 'OFFICE_SUITE_FAILED'), detail)
    except Exception as aud_exc:
        LOGGER.debug("office audit skipped: %s", str(aud_exc).replace('\r', ' ').replace('\n', ' ')[:160])

try:
    import numpy as np
except Exception:
    np = None

try:
    import cv2
except Exception:
    cv2 = None

try:
    from pptx import Presentation
    from pptx.dml.color import RGBColor as PptxRGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt
    HAS_PPTX = True
except Exception:
    HAS_PPTX = False

try:
    import docx as python_docx
    HAS_DOCX = True
except Exception:
    HAS_DOCX = False

try:
    import openpyxl
    HAS_OPENPYXL = True
except Exception:
    HAS_OPENPYXL = False

try:
    import pdf_sanitizer
except Exception:
    pdf_sanitizer = None

try:
    import commercial_features as cf
except Exception:
    cf = None


# Shared Helpers

def _open_pdf(pdf_bytes: bytes, password=None) -> fitz.Document:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    if doc.needs_pass:
        if password and doc.authenticate(password):
            return doc
        doc.close()
        raise ValueError("Document is password-protected. Unlock it first.")
    return doc


def _save_pdf_bytes(doc: fitz.Document, garbage: int = 3) -> bytes:
    return doc.tobytes(garbage=garbage, deflate=True)


def _parse_hex_rgb(hex_color: str, default=(0.12, 0.16, 0.23)) -> tuple:
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)
    except Exception:
        return default


def _parse_page_indices(page_range: str, total_pages: int, current_page_index: int = 0) -> list:
    if total_pages <= 0:
        return []
    raw = str(page_range or "all").strip().lower()
    if raw in ("all", "", "*"):
        return list(range(total_pages))
    if raw == "current":
        idx = max(0, min(total_pages - 1, int(current_page_index or 0)))
        return [idx]
    out = []
    seen = set()
    for part in re.split(r"[,;\s]+", raw):
        if not part:
            continue
        if "-" in part:
            pieces = part.split("-", 1)
            try:
                a = int(pieces[0])
                b = int(pieces[1])
                if a > b:
                    a, b = b, a
                for p in range(max(1, a), min(total_pages, b) + 1):
                    if (p - 1) not in seen:
                        seen.add(p - 1)
                        out.append(p - 1)
            except Exception:
                continue
        else:
            try:
                p = int(part)
                if 1 <= p <= total_pages and (p - 1) not in seen:
                    seen.add(p - 1)
                    out.append(p - 1)
            except Exception:
                continue
    return out


def _safe_filename(title: str, fallback: str = "section") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(title or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    if not cleaned:
        cleaned = fallback
    return cleaned[:60]


def _decode_b64_payload(val: str) -> bytes:
    if not val:
        return b""
    s = str(val)
    if "," in s and s[:40].startswith("data:"):
        s = s.split(",", 1)[1]
    return base64.b64decode(s)


# Runtime Binary & Capability Discovery (100% Local Offline)

_LIBREOFFICE_CACHE = None

def detect_libreoffice_binary() -> str:
    global _LIBREOFFICE_CACHE
    if _LIBREOFFICE_CACHE is not None:
        return _LIBREOFFICE_CACHE
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            _LIBREOFFICE_CACHE = found
            return found
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/usr/local/bin/soffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ]
    for p in candidates:
        if os.path.isfile(p):
            _LIBREOFFICE_CACHE = p
            return p
    _LIBREOFFICE_CACHE = ""
    return ""


OCR_LANG_LABELS = {
    "eng": "English (eng)",
    "hin": "Hindi — हिन्दी (hin)",
    "fra": "French — Français (fra)",
    "deu": "German — Deutsch (deu)",
    "spa": "Spanish — Español (spa)",
    "ita": "Italian — Italiano (ita)",
    "por": "Portuguese — Português (por)",
    "ara": "Arabic — العربية (ara)",
    "rus": "Russian — Русский (rus)",
    "chi_sim": "Chinese Simplified (chi_sim)",
    "chi_tra": "Chinese Traditional (chi_tra)",
    "jpn": "Japanese (jpn)",
    "kor": "Korean (kor)",
    "nld": "Dutch (nld)",
    "pol": "Polish (pol)",
    "tur": "Turkish (tur)",
    "tam": "Tamil (tam)",
    "tel": "Telugu (tel)",
    "mar": "Marathi (mar)",
    "ben": "Bengali (ben)",
    "guj": "Gujarati (guj)",
    "kan": "Kannada (kan)",
    "mal": "Malayalam (mal)",
    "pan": "Punjabi (pan)",
    "urd": "Urdu (urd)",
}


def list_installed_ocr_languages() -> dict:
    ocr_ok, engine, exe = (False, "none", "")
    if cf is not None and hasattr(cf, "_detect_ocr_capability"):
        try:
            ocr_ok, engine, exe = cf._detect_ocr_capability()
        except Exception:
            pass
    installed_codes = []
    if ocr_ok and engine == "tesseract" and exe:
        try:
            proc = subprocess.run(
                [exe, "--list-langs"],
                capture_output=True, text=True, timeout=8, check=False
            )
            raw_lines = (proc.stdout or "") + "\n" + (proc.stderr or "")
            for ln in raw_lines.splitlines():
                code = ln.strip()
                if not code or "list of available" in code.lower() or code.lower() == "osd" or " " in code:
                    continue
                if re.match(r"^[a-zA-Z0-9_+-]+$", code) and code not in installed_codes:
                    installed_codes.append(code)
        except Exception:
            pass
    if not installed_codes:
        installed_codes = ["eng"]
    langs = []
    # Put eng first if installed
    ordered = sorted(installed_codes, key=lambda c: (0 if c == "eng" else 1 if c == "hin" else 2, c))
    for code in ordered:
        langs.append({"code": code, "label": OCR_LANG_LABELS.get(code, code.upper()), "installed": True})
    if "eng" in installed_codes and "hin" in installed_codes:
        langs.insert(2, {"code": "eng+hin", "label": "English + Hindi (eng+hin)", "installed": True})
    return {
        "success": True,
        "ocrAvailable": bool(ocr_ok),
        "engine": engine,
        "languages": langs,
    }


def get_office_suite_capabilities() -> dict:
    lo_bin = detect_libreoffice_binary()
    return {
        "success": True,
        "libreofficeAvailable": bool(lo_bin),
        "pptxExportAvailable": bool(HAS_PPTX),
        "docxImportAvailable": bool(HAS_DOCX),
        "xlsxImportAvailable": bool(HAS_OPENPYXL),
        "htmlStoryAvailable": bool(hasattr(fitz, "Story")),
        "tier1PurePython": True,
    }


# Split by Bookmarks, Split by Max Size, Bates Numbering, Blank Pages

def split_pdf_by_bookmarks(pdf_bytes: bytes, max_level: int = 1, password=None) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        total = len(doc)
        if total == 0:
            return {"success": False, "error": "Document has no pages."}
        lvl_cap = max(1, min(3, int(max_level or 1)))
        toc = doc.get_toc(simple=True) or []
        anchors = []
        seen_pages = set()
        for entry in toc:
            if len(entry) < 3:
                continue
            lvl, title, pno = int(entry[0]), str(entry[1] or "").strip(), int(entry[2])
            if 1 <= lvl <= lvl_cap and 1 <= pno <= total:
                p_idx = pno - 1
                if p_idx not in seen_pages:
                    seen_pages.add(p_idx)
                    anchors.append((p_idx, title or f"Section_{len(anchors) + 1}"))
        if not anchors:
            return {
                "success": False,
                "error": f"No Level 1..{lvl_cap} bookmarks (Table of Contents entries) found in this PDF."
            }
        anchors.sort(key=lambda x: x[0])
        if anchors[0][0] > 0:
            anchors.insert(0, (0, "Front_Matter"))

        zbuf = io.BytesIO()
        parts_meta = []
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, (start_p, title) in enumerate(anchors):
                end_p = (anchors[idx + 1][0] - 1) if (idx + 1 < len(anchors)) else (total - 1)
                if end_p < start_p:
                    continue
                sub = fitz.open()
                sub.insert_pdf(doc, from_page=start_p, to_page=end_p)
                sub_bytes = _save_pdf_bytes(sub, garbage=3)
                sub.close()
                fname = f"{idx + 1:02d}_{_safe_filename(title, f'Chapter_{idx+1}')}.pdf"
                zf.writestr(fname, sub_bytes)
                parts_meta.append({
                    "name": fname,
                    "title": title,
                    "startPage": start_p + 1,
                    "endPage": end_p + 1,
                    "pageCount": (end_p - start_p) + 1,
                    "sizeBytes": len(sub_bytes),
                })
        return {
            "success": True,
            "isZip": True,
            "zipBase64": base64.b64encode(zbuf.getvalue()).decode("ascii"),
            "filename": "split_by_bookmarks.zip",
            "totalParts": len(parts_meta),
            "parts": parts_meta,
        }
    finally:
        doc.close()


def split_pdf_by_max_size(pdf_bytes: bytes, max_mb: float = 5.0, password=None) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        total = len(doc)
        if total == 0:
            return {"success": False, "error": "Document has no pages."}
        max_mb_val = max(0.05, min(500.0, float(max_mb or 5.0)))
        limit_bytes = int(max_mb_val * 1024 * 1024)

        def _build_slice(start_i: int, end_i: int) -> bytes:
            sub = fitz.open()
            try:
                sub.insert_pdf(doc, from_page=start_i, to_page=end_i)
                return _save_pdf_bytes(sub, garbage=3)
            finally:
                sub.close()

        zbuf = io.BytesIO()
        parts_meta = []
        cursor = 0
        part_num = 1
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            while cursor < total:
                # Check if all remaining pages fit in one shot
                rem_bytes = _build_slice(cursor, total - 1)
                if len(rem_bytes) <= limit_bytes:
                    end_i = total - 1
                    chosen_bytes = rem_bytes
                    oversized = False
                else:
                    # Binary search largest end_i in [cursor .
                    lo, hi = cursor, total - 1
                    best_end = cursor
                    best_bytes = None
                    while lo <= hi:
                        mid = (lo + hi) // 2
                        cand = _build_slice(cursor, mid)
                        if len(cand) <= limit_bytes:
                            best_end = mid
                            best_bytes = cand
                            lo = mid + 1
                        else:
                            hi = mid - 1
                    if best_bytes is None:
                        # Single page alone exceeds max_mb — emit it cleanly and flag oversized
                        best_end = cursor
                        best_bytes = _build_slice(cursor, cursor)
                        oversized = True
                    else:
                        oversized = False
                    end_i = best_end
                    chosen_bytes = best_bytes

                fname = f"part_{part_num:02d}_pages_{cursor + 1}-{end_i + 1}.pdf"
                zf.writestr(fname, chosen_bytes)
                parts_meta.append({
                    "name": fname,
                    "startPage": cursor + 1,
                    "endPage": end_i + 1,
                    "pageCount": (end_i - cursor) + 1,
                    "sizeBytes": len(chosen_bytes),
                    "oversized": oversized,
                })
                cursor = end_i + 1
                part_num += 1

        return {
            "success": True,
            "isZip": True,
            "zipBase64": base64.b64encode(zbuf.getvalue()).decode("ascii"),
            "filename": f"split_max_{max_mb_val:g}MB.zip",
            "maxMb": max_mb_val,
            "totalParts": len(parts_meta),
            "parts": parts_meta,
        }
    finally:
        doc.close()


def _strip_bates_marker_from_page(doc, page, pos_key: str):
    """Removes previously stamped /PDFEditorBates_<pos> marked-content blocks so re-applying overwrites cleanly."""
    tag = re.sub(r"[^a-zA-Z0-9_]", "_", str(pos_key or "bottom_right"))
    pat = re.compile(rf"/PDFEditorBates_{re.escape(tag)}\s+BMC[\s\S]*?EMC\s*".encode("latin1"))
    try:
        for xref in (page.get_contents() or []):
            raw = doc.xref_stream(xref)
            if raw and (f"/PDFEditorBates_{tag}".encode("latin1") in raw):
                cleaned = pat.sub(b"", raw)
                if cleaned != raw:
                    doc.update_stream(xref, cleaned)
    except Exception:
        pass


def apply_bates_numbering(
    pdf_bytes: bytes,
    prefix: str = "CASE-",
    start_num: int = 1,
    digits: int = 6,
    suffix: str = "",
    position: str = "bottom-right",
    font_size: float = 10.0,
    color_hex: str = "#1E293B",
    margin_pt: float = 24.0,
    page_range: str = "all",
    current_page_index: int = 0,
    password=None,
) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        indices = _parse_page_indices(page_range, len(doc), current_page_index)
        if not indices:
            return {"success": False, "error": "No pages matched the selected range."}
        pad = max(1, min(12, int(digits or 6)))
        cur_num = max(0, int(start_num if start_num is not None else 1))
        fs = max(6.0, min(36.0, float(font_size or 10.0)))
        margin = max(8.0, min(120.0, float(margin_pt or 24.0)))
        rgb = _parse_hex_rgb(color_hex, (0.12, 0.16, 0.23))
        pos = str(position or "bottom-right").lower().strip()
        pos_tag = re.sub(r"[^a-zA-Z0-9_]", "_", pos)
        pfx = str(prefix or "")[:40]
        sfx = str(suffix or "")[:40]

        start_label = None
        end_label = None
        for p_idx in indices:
            page = doc[p_idx]
            # Overwrite any prior Bates stamp at this corner cleanly
            _strip_bates_marker_from_page(doc, page, pos_tag)
            label = f"{pfx}{cur_num:0{pad}d}{sfx}"
            if start_label is None:
                start_label = label
            end_label = label

            rect = page.rect
            tw = fitz.get_text_length(label, fontname="helv", fontsize=fs)
            if "left" in pos:
                x = rect.x0 + margin
            elif "center" in pos:
                x = rect.x0 + (rect.width - tw) / 2.0
            else:
                x = rect.x1 - margin - tw

            if "top" in pos:
                y = rect.y0 + margin + fs
            else:
                y = rect.y1 - margin

            before_xrefs = list(page.get_contents() or [])
            page.insert_text(
                fitz.Point(x, y),
                label,
                fontname="helv",
                fontsize=fs,
                color=rgb,
                overlay=True,
            )
            after_xrefs = list(page.get_contents() or [])
            new_xrefs = [xr for xr in after_xrefs if xr not in before_xrefs]
            if new_xrefs:
                xr_last = new_xrefs[-1]
                raw_s = doc.xref_stream(xr_last) or b""
                wrapped = f"\n/PDFEditorBates_{pos_tag} BMC\n".encode("latin1") + raw_s + b"\nEMC\n"
                doc.update_stream(xr_last, wrapped)
            cur_num += 1

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "pagesUpdated": len(indices),
            "startBates": start_label,
            "endBates": end_label,
            "nextStartNum": cur_num,
        }
    finally:
        doc.close()


def detect_blank_pages(pdf_bytes: bytes, sensitivity: float = 0.0025, password=None) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        total = len(doc)
        thresh = max(0.0001, min(0.05, float(sensitivity or 0.0025)))
        blanks = []
        for idx in range(total):
            page = doc[idx]
            pr = page.rect
            txt = (page.get_text("text") or "").strip()
            pix = page.get_pixmap(dpi=36, colorspace=fitz.csGRAY, alpha=False)

            is_blank = False
            ink_ratio = 1.0

            # Path A: Classic pure-white blank page
            if len(txt) <= 2:
                if np is not None:
                    arr = np.frombuffer(pix.samples, dtype=np.uint8)
                    ink_ratio = float(np.mean(arr < 242)) if arr.size else 0.0
                else:
                    samples = pix.samples
                    ink_ratio = sum(1 for b in samples if b < 242) / float(max(1, len(samples)))
                if ink_ratio <= thresh:
                    is_blank = True

            # Path B: Styled blank page
            if not is_blank and pr.height > 40 and pr.width > 40:
                body_rect = fitz.Rect(
                    pr.x0 + pr.width * 0.04,
                    pr.y0 + pr.height * 0.12,
                    pr.x1 - pr.width * 0.04,
                    pr.y0 + pr.height * 0.88,
                )
                body_txt = (page.get_text("text", clip=body_rect) or "").strip()
                if len(body_txt) <= 2:
                    # Ensure no embedded image overlaps the body area
                    has_body_img = False
                    try:
                        for img_info in (page.get_image_info(xrefs=False) or []):
                            ib = img_info.get("bbox")
                            if ib and not (fitz.Rect(ib) & body_rect).is_empty:
                                has_body_img = True
                                break
                    except Exception:
                        pass
                    if not has_body_img:
                        body_pix = page.get_pixmap(dpi=36, clip=body_rect, colorspace=fitz.csGRAY, alpha=False)
                        if np is not None:
                            barr = np.frombuffer(body_pix.samples, dtype=np.uint8).astype(np.int16)
                            if barr.size:
                                bg_tone = int(np.median(barr))
                                body_ink = float(np.mean(np.abs(barr - bg_tone) > 16))
                            else:
                                body_ink = 0.0
                        else:
                            bs = list(body_pix.samples)
                            if bs:
                                bg_tone = sorted(bs)[len(bs) // 2]
                                body_ink = sum(1 for b in bs if abs(b - bg_tone) > 16) / float(len(bs))
                            else:
                                body_ink = 0.0
                        if body_ink <= thresh:
                            is_blank = True
                            ink_ratio = body_ink

            if is_blank:
                # Generate compact thumbnail for visual confirmation
                t_pix = page.get_pixmap(dpi=24, alpha=False)
                t_img = Image.frombytes("RGB", [t_pix.width, t_pix.height], t_pix.samples)
                t_img.thumbnail((110, 150))
                tbuf = io.BytesIO()
                t_img.save(tbuf, format="JPEG", quality=68)
                blanks.append({
                    "pageIndex": idx,
                    "pageNumber": idx + 1,
                    "inkRatioPct": round(ink_ratio * 100.0, 4),
                    "thumbBase64": base64.b64encode(tbuf.getvalue()).decode("ascii"),
                })
        return {
            "success": True,
            "totalPages": total,
            "blankCount": len(blanks),
            "blankPages": blanks,
        }
    finally:
        doc.close()


def remove_pages_by_indices(pdf_bytes: bytes, page_indices: list, password=None) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        total = len(doc)
        clean_idx = sorted({int(i) for i in (page_indices or []) if 0 <= int(i) < total}, reverse=True)
        if not clean_idx:
            return {"success": False, "error": "No valid page indices specified."}
        if len(clean_idx) >= total:
            return {"success": False, "error": "Cannot delete every page in the document (at least 1 page must remain)."}
        for i in clean_idx:
            doc.delete_page(i)
        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "removedCount": len(clean_idx),
            "remainingPages": len(doc),
        }
    finally:
        doc.close()


# Export PDF -> PowerPoint (.pptx), Compression Breakdown, PDF/A-2b

def _int_color_to_rgb_tuple(c_int) -> tuple:
    if isinstance(c_int, (tuple, list)) and len(c_int) >= 3:
        if max(c_int[:3]) <= 1.0:
            return tuple(max(0, min(255, int(round(v * 255)))) for v in c_int[:3])
        return tuple(max(0, min(255, int(v))) for v in c_int[:3])
    try:
        ci = int(c_int)
        return ((ci >> 16) & 0xFF, (ci >> 8) & 0xFF, ci & 0xFF)
    except Exception:
        return (15, 23, 42)


def _sample_page_bg_rgb(page: fitz.Page) -> tuple:
    try:
        pix = page.get_pixmap(dpi=24, alpha=False)
        w, h = pix.width, pix.height
        if w < 6 or h < 6:
            return (255, 255, 255)
        pts = [(2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3)]
        vals = [pix.pixel(x, y)[:3] for x, y in pts]
        rs = sorted(v[0] for v in vals)
        gs = sorted(v[1] for v in vals)
        bs = sorted(v[2] for v in vals)
        return (rs[1], gs[1], bs[1])
    except Exception:
        return (255, 255, 255)


def _pptx_is_span_occluded(span_rect: fitz.Rect, text_seq: int, bbox_log: list) -> bool:
    """ISS-094: Detects text covered by a later opaque fill-path patch (e.g. Edit Text whiteout)."""
    if not bbox_log or text_seq < 0:
        return False
    area = max(1.0, span_rect.get_area())
    for idx in range(text_seq + 1, len(bbox_log)):
        op, rect = bbox_log[idx]
        if op == "fill-path" and span_rect.intersects(rect):
            if (span_rect & rect).get_area() >= 0.62 * area:
                return True
    return False


def _pptx_read_bbox_log(page: fitz.Page) -> list:
    bbox_log = []
    try:
        for op, raw_r in (page.get_bboxlog() or []):
            if op in ("fill-path", "fill-text"):
                bbox_log.append((op, fitz.Rect(raw_r)))
    except Exception:
        return []
    return bbox_log


def _pptx_match_text_log_idx(lr: fitz.Rect, bbox_log: list, used_log_bands: set) -> int:
    band_key_base = (round(0.5 * (lr.y0 + lr.y1) / 4.0), round(lr.x0 / 24.0))
    area = max(1.0, lr.get_area())
    for li_b, (op, r_b) in enumerate(bbox_log):
        if op != "fill-text" or (li_b, band_key_base) in used_log_bands:
            continue
        if lr.intersects(r_b) and (lr & r_b).get_area() >= 0.55 * area:
            used_log_bands.add((li_b, band_key_base))
            return li_b
    return -1


def _pptx_line_entry_if_visible(ln: dict, table_rects: list, bbox_log: list, used_log_bands: set, seq: int):
    spans = [sp for sp in (ln.get("spans") or []) if str(sp.get("text") or "").strip()]
    lb = ln.get("bbox")
    if not spans or not lb or len(lb) < 4:
        return None
    lr = fitz.Rect(lb)
    if lr.width < 3.0 or lr.height < 3.0:
        return None
    if any((lr & tr).get_area() >= 0.45 * max(1.0, lr.get_area()) for tr in table_rects):
        return None
    matched_idx = _pptx_match_text_log_idx(lr, bbox_log, used_log_bands)
    if matched_idx >= 0 and _pptx_is_span_occluded(lr, matched_idx, bbox_log):
        return None
    return {"rect": lr, "spans": spans, "seq": seq}


def _pptx_extract_visible_lines(page: fitz.Page, table_rects: list, bbox_log: list) -> list:
    pdict = page.get_text("dict") or {}
    raw_lines = []
    used_log_bands = set()
    for blk in pdict.get("blocks") or []:
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines") or []:
            entry = _pptx_line_entry_if_visible(ln, table_rects, bbox_log, used_log_bands, len(raw_lines))
            if entry is not None:
                raw_lines.append(entry)
    return raw_lines


def _pptx_is_line_shadowed(r1: fitz.Rect, kept: list) -> bool:
    for top in kept:
        r2 = top["rect"]
        if not r1.intersects(r2):
            continue
        inter = r1 & r2
        if inter.height >= 0.55 * max(1.0, min(r1.height, r2.height)) and inter.width >= 0.35 * max(1.0, min(r1.width, r2.width)):
            return True
    return False


def _pptx_dedup_shadow_lines(raw_lines: list) -> list:
    kept = []
    for item in reversed(raw_lines):
        if not _pptx_is_line_shadowed(item["rect"], kept):
            kept.append(item)
    kept.reverse()
    return kept


def _pptx_merge_baseline_lines(kept: list) -> list:
    ordered = sorted(kept, key=lambda it: (round(0.5 * (it["rect"].y0 + it["rect"].y1) / 3.0), it["rect"].x0))
    merged = []
    for item in ordered:
        if not merged:
            merged.append({"rect": fitz.Rect(item["rect"]), "spans": list(item["spans"])})
            continue
        prev = merged[-1]
        pr, cr = prev["rect"], item["rect"]
        min_h = max(1.0, min(pr.height, cr.height))
        same_base = abs(0.5 * (pr.y0 + pr.y1) - 0.5 * (cr.y0 + cr.y1)) <= 0.42 * min_h
        gap_x = cr.x0 - pr.x1
        if same_base and -2.0 <= gap_x <= max(18.0, min_h * 1.4):
            prev["rect"] |= cr
            if gap_x > 1.5 and prev["spans"] and not str(prev["spans"][-1].get("text", "")).endswith(" "):
                sp_copy = dict(item["spans"][0])
                sp_copy["text"] = " " + str(sp_copy.get("text") or "")
                prev["spans"].extend([sp_copy] + list(item["spans"][1:]))
            else:
                prev["spans"].extend(item["spans"])
        else:
            merged.append({"rect": fitz.Rect(cr), "spans": list(item["spans"])})
    return merged


def _pptx_group_paragraph_lines(merged_lines: list) -> list:
    groups = []
    for ln in merged_lines:
        lr = ln["rect"]
        placed = False
        for grp in reversed(groups[-4:]):
            last_r = grp["lines"][-1]["rect"]
            v_gap = lr.y0 - last_r.y1
            line_h = max(6.0, min(lr.height, last_r.height))
            h_aligned = abs(lr.x0 - grp["rect"].x0) <= 28.0 or (lr.x0 >= grp["rect"].x0 - 12.0 and lr.x1 <= grp["rect"].x1 + 36.0)
            if -2.0 <= v_gap <= line_h * 0.95 and h_aligned:
                grp["lines"].append(ln)
                grp["rect"] |= lr
                placed = True
                break
        if not placed:
            groups.append({"rect": fitz.Rect(lr), "lines": [ln]})
    return groups


def _pptx_collect_clean_text_groups(page: fitz.Page, table_rects: list) -> list:
    """Extract visible non-occluded text lines grouped into PowerPoint text boxes."""
    bbox_log = _pptx_read_bbox_log(page)
    raw_lines = _pptx_extract_visible_lines(page, table_rects, bbox_log)
    kept = _pptx_dedup_shadow_lines(raw_lines)
    merged_lines = _pptx_merge_baseline_lines(kept)
    return _pptx_group_paragraph_lines(merged_lines)


def export_pdf_to_pptx(
    pdf_bytes: bytes,
    mode: str = "editable",
    page_range: str = "all",
    current_page_index: int = 0,
    password=None,
) -> dict:
    if not HAS_PPTX:
        return {"success": False, "error": "PowerPoint export is currently unavailable on this server. Please contact your administrator."}
    doc = _open_pdf(pdf_bytes, password)
    try:
        indices = _parse_page_indices(page_range, len(doc), current_page_index)
        if not indices:
            return {"success": False, "error": "No pages matched the selected range."}

        first_rect = doc[indices[0]].rect
        slide_w_in = max(4.0, min(20.0, first_rect.width / 72.0))
        slide_h_in = max(3.0, min(20.0, first_rect.height / 72.0))

        prs = Presentation()
        prs.slide_width = Inches(slide_w_in)
        prs.slide_height = Inches(slide_h_in)
        blank_layout = prs.slide_layouts[6]

        mode_clean = "visual" if str(mode or "").lower().strip() == "visual" else "editable"
        total_tables = 0
        total_images = 0

        for p_idx in indices:
            page = doc[p_idx]
            pw = max(1.0, float(page.rect.width))
            ph = max(1.0, float(page.rect.height))
            sx = slide_w_in / pw
            sy = slide_h_in / ph

            slide = prs.slides.add_slide(blank_layout)

            if mode_clean == "visual":
                pix = page.get_pixmap(dpi=180, alpha=False)
                ibuf = io.BytesIO(pix.tobytes("jpeg"))
                slide.shapes.add_picture(ibuf, Inches(0), Inches(0), width=Inches(slide_w_in), height=Inches(slide_h_in))
                txt = (page.get_text("text") or "").strip()
                if txt:
                    try:
                        slide.notes_slide.notes_text_frame.text = txt[:8000]
                    except Exception:
                        pass
                total_images += 1
                continue

            # Editable Slides Mode
            bg_r, bg_g, bg_b = _sample_page_bg_rgb(page)
            try:
                fill = slide.background.fill
                fill.solid()
                fill.fore_color.rgb = PptxRGBColor(bg_r, bg_g, bg_b)
            except Exception:
                pass

            # 2. Extract Genuine Tables
            table_rects = []
            detected_tables = []
            try:
                if cf is not None and hasattr(cf, "_detect_tables_on_page_for_xlsx"):
                    detected_tables = cf._detect_tables_on_page_for_xlsx(page) or []
            except Exception:
                detected_tables = []

            if not detected_tables:
                try:
                    tf = _safe_find_tables(page)
                    for t in (tf.tables if tf else []):
                        rows_data = t.extract() or []
                        if len(rows_data) >= 2 and any(len(r) >= 2 for r in rows_data):
                            detected_tables.append({
                                "bbox": list(t.bbox),
                                "rows": rows_data,
                            })
                except Exception:
                    pass

            for tbl in detected_tables:
                rows_data = tbl.get("rows") or []
                bbox = tbl.get("bbox")
                if not rows_data or bbox is None:
                    continue
                t_rect = bbox if isinstance(bbox, fitz.Rect) else fitz.Rect(bbox)
                n_rows = len(rows_data)
                n_cols = max((len(r) for r in rows_data), default=0)
                if n_rows < 2 or n_cols < 2 or n_rows > 60 or n_cols > 20:
                    continue
                table_rects.append(t_rect)
                left_in = max(0.05, t_rect.x0 * sx)
                top_in = max(0.05, t_rect.y0 * sy)
                w_in = max(0.5, min(slide_w_in - left_in, t_rect.width * sx))
                h_in = max(0.4, min(slide_h_in - top_in, t_rect.height * sy))
                try:
                    shape = slide.shapes.add_table(n_rows, n_cols, Inches(left_in), Inches(top_in), Inches(w_in), Inches(h_in))
                    ptbl = shape.table
                    for ri, row in enumerate(rows_data):
                        for ci in range(n_cols):
                            raw_c = row[ci] if ci < len(row) else ""
                            if isinstance(raw_c, dict):
                                cell_val = str(raw_c.get("text") or "").strip()
                                cell_bg = raw_c.get("bg_hex") or raw_c.get("fill")
                                cell_fg = raw_c.get("fg_hex") or raw_c.get("color")
                            else:
                                cell_val = str(raw_c if raw_c is not None else "").strip()
                                cell_bg = None
                                cell_fg = None
                            cell = ptbl.cell(ri, ci)
                            cell.text = cell_val
                            for p in cell.text_frame.paragraphs:
                                p.font.size = Pt(9.5 if ri > 0 else 10.0)
                                p.font.bold = (ri == 0)
                                if cell_fg:
                                    fr, fg, fb = _int_color_to_rgb_tuple([int(c * 255) for c in _parse_hex_rgb(cell_fg, (0.06, 0.09, 0.16))])
                                    p.font.color.rgb = PptxRGBColor(fr, fg, fb)
                                elif ri == 0:
                                    p.font.color.rgb = PptxRGBColor(255, 255, 255)
                                else:
                                    p.font.color.rgb = PptxRGBColor(15, 23, 42)
                            if cell_bg:
                                br, bgc, bb_c = [int(round(c * 255)) for c in _parse_hex_rgb(cell_bg, (0.97, 0.98, 0.99))]
                                cell.fill.solid()
                                cell.fill.fore_color.rgb = PptxRGBColor(br, bgc, bb_c)
                            elif ri == 0:
                                cell.fill.solid()
                                cell.fill.fore_color.rgb = PptxRGBColor(30, 41, 59)
                            elif ri % 2 == 1:
                                cell.fill.solid()
                                cell.fill.fore_color.rgb = PptxRGBColor(248, 250, 252)
                    total_tables += 1
                except Exception:
                    pass

            # 3. Embedded Images
            seen_img_boxes = []
            try:
                for info in (page.get_image_info(xrefs=True) or []):
                    xref = info.get("xref", 0)
                    bbox = info.get("bbox")
                    if not xref or not bbox:
                        continue
                    ir = fitz.Rect(bbox)
                    if ir.width < 12 or ir.height < 12:
                        continue
                    # Skip full-page backdrop image (already background)
                    if ir.width >= pw * 0.92 and ir.height >= ph * 0.92:
                        continue
                    if any((ir & prev).get_area() > 0.7 * ir.get_area() for prev in seen_img_boxes):
                        continue
                    seen_img_boxes.append(ir)
                    ext = doc.extract_image(xref)
                    if not ext or not ext.get("image"):
                        continue
                    left_in = max(0.0, ir.x0 * sx)
                    top_in = max(0.0, ir.y0 * sy)
                    w_in = max(0.2, min(slide_w_in - left_in, ir.width * sx))
                    h_in = max(0.2, min(slide_h_in - top_in, ir.height * sy))
                    try:
                        # Normalize via Pillow to PNG/JPEG so CMYK/JBIG2 streams work cleanly
                        im = Image.open(io.BytesIO(ext["image"]))
                        out_ib = io.BytesIO()
                        if im.mode in ("RGBA", "LA", "PA"):
                            im.save(out_ib, format="PNG")
                        else:
                            im.convert("RGB").save(out_ib, format="PNG")
                        out_ib.seek(0)
                        slide.shapes.add_picture(out_ib, Inches(left_in), Inches(top_in), width=Inches(w_in), height=Inches(h_in))
                        total_images += 1
                    except Exception:
                        pass
            except Exception:
                pass

            # 4. Positioned Editable Text Boxes
            text_groups = _pptx_collect_clean_text_groups(page, table_rects)
            for grp in text_groups:
                br = grp["rect"]
                grp_lines = grp["lines"]
                if not grp_lines or br.width < 4 or br.height < 4:
                    continue

                left_in = max(0.05, br.x0 * sx)
                top_in = max(0.05, br.y0 * sy)
                w_in = max(0.4, min(slide_w_in - left_in, (br.width + 16.0) * sx))
                h_in = max(0.22, min(slide_h_in - top_in, (br.height + 10.0) * sy))

                tb = slide.shapes.add_textbox(Inches(left_in), Inches(top_in), Inches(w_in), Inches(h_in))
                tf = tb.text_frame
                tf.word_wrap = True
                tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Pt(1)

                for li, ln_item in enumerate(grp_lines):
                    p = tf.paragraphs[0] if li == 0 else tf.add_paragraph()
                    lr = ln_item["rect"]
                    line_mid = 0.5 * (lr.x0 + lr.x1)
                    if abs(line_mid - (pw / 2.0)) <= pw * 0.04 and lr.width < pw * 0.78:
                        p.alignment = PP_ALIGN.CENTER
                    for sp in ln_item["spans"]:
                        run = p.add_run()
                        run.text = str(sp.get("text") or "")
                        sp_size = float(sp.get("size") or 11.0)
                        run.font.size = Pt(max(6.0, min(72.0, sp_size * (slide_h_in * 72.0 / ph))))
                        flags = int(sp.get("flags") or 0)
                        fname = str(sp.get("font") or "")
                        run.font.bold = bool((flags & 16) or ("bold" in fname.lower()))
                        run.font.italic = bool((flags & 2) or ("italic" in fname.lower()) or ("oblique" in fname.lower()))
                        cr, cg, cb = _int_color_to_rgb_tuple(sp.get("color", 0))
                        if abs(cr - bg_r) + abs(cg - bg_g) + abs(cb - bg_b) < 24:
                            bg_luma = 0.299 * bg_r + 0.587 * bg_g + 0.114 * bg_b
                            cr, cg, cb = (248, 250, 252) if bg_luma < 120 else (15, 23, 42)
                        run.font.color.rgb = PptxRGBColor(cr, cg, cb)

        out = io.BytesIO()
        prs.save(out)
        return {
            "success": True,
            "pptxBase64": base64.b64encode(out.getvalue()).decode("ascii"),
            "filename": "exported_presentation.pptx",
            "slidesCount": len(indices),
            "tablesCount": total_tables,
            "imagesCount": total_images,
            "mode": mode_clean,
        }
    finally:
        doc.close()


def analyze_pdf_size_breakdown(pdf_bytes: bytes, password=None) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        total_file = len(pdf_bytes)
        images_bytes = 0
        fonts_bytes = 0
        metadata_bytes = 0
        streams_bytes = 0
        image_count = 0
        font_count = 0

        xref_len = doc.xref_length()
        for xref in range(1, xref_len):
            try:
                if not doc.xref_is_stream(xref):
                    continue
                raw = doc.xref_stream_raw(xref)
                sz = len(raw) if raw else 0
                if sz <= 0:
                    continue
                obj_str = doc.xref_object(xref, compressed=False) or ""
                if "/Subtype /Image" in obj_str or "/Subtype/Image" in obj_str:
                    images_bytes += sz
                    image_count += 1
                elif any(k in obj_str for k in ("/FontFile", "/Subtype /Type1C", "/Subtype /CIDFontType0C", "/Subtype /OpenType", "/Length1")):
                    fonts_bytes += sz
                    font_count += 1
                elif "/Type /Metadata" in obj_str or "/Subtype /XML" in obj_str:
                    metadata_bytes += sz
                else:
                    streams_bytes += sz
            except Exception:
                continue

        # Also count Font objects if font streams were nested
        if font_count == 0:
            seen_f = set()
            for p in doc:
                for f in (p.get_fonts() or []):
                    seen_f.add(f[0])
            font_count = len(seen_f)

        accounted = max(1, images_bytes + fonts_bytes + metadata_bytes + streams_bytes)
        overhead = max(0, total_file - accounted)
        streams_total = streams_bytes + overhead
        denom = max(1, images_bytes + fonts_bytes + metadata_bytes + streams_total)

        img_pct = round(images_bytes * 100.0 / denom, 1)
        fnt_pct = round(fonts_bytes * 100.0 / denom, 1)
        meta_pct = round(metadata_bytes * 100.0 / denom, 1)
        str_pct = round(max(0.0, 100.0 - img_pct - fnt_pct - meta_pct), 1)

        if img_pct >= 55.0:
            tip = f"Images account for {img_pct}% ({image_count} image(s)) — DPI scaling and JPEG quality yield the biggest reduction."
        elif fnt_pct >= 30.0:
            tip = f"Embedded fonts account for {fnt_pct}% ({font_count} font(s)) — enable Font Subsetting for huge lossless savings."
        else:
            tip = f"Page streams & vectors dominate ({str_pct}%) — Font Subsetting + compressed object streams give clean lossless savings."

        return {
            "success": True,
            "totalBytes": total_file,
            "imagesBytes": images_bytes,
            "fontsBytes": fonts_bytes,
            "metadataBytes": metadata_bytes,
            "streamsBytes": streams_total,
            "imagesPct": img_pct,
            "fontsPct": fnt_pct,
            "metadataPct": meta_pct,
            "streamsPct": str_pct,
            "imageCount": image_count,
            "fontCount": font_count,
            "recommendation": tip,
        }
    finally:
        doc.close()


def convert_to_pdfa2b(pdf_bytes: bytes, password=None) -> dict:
    # Strip any active scripts/actions prohibited by ISO 19005-2 (PDF/A-2b)
    stripped_actions = 0
    work_bytes = pdf_bytes
    if pdf_sanitizer is not None and hasattr(pdf_sanitizer, "sanitize_pdf_bytes"):
        try:
            sres = pdf_sanitizer.sanitize_pdf_bytes(pdf_bytes)
            if isinstance(sres, dict) and sres.get("pdf_bytes"):
                work_bytes = sres["pdf_bytes"]
                stripped_actions = int(sres.get("stripped_count", 0) or 0)
        except Exception:
            pass

    doc = _open_pdf(work_bytes, password)
    try:
        # Remove prohibited catalog keys
        cat = doc.pdf_catalog()
        for key in ("OpenAction", "AA", "JavaScript", "Names/JavaScript"):
            try:
                t, _ = doc.xref_get_key(cat, key)
                if t and t != "null":
                    doc.xref_set_key(cat, key, "null")
                    stripped_actions += 1
            except Exception:
                pass

        # Subset embedded fonts for clean archival size & compliance
        try:
            doc.subset_fonts()
        except Exception:
            pass

        # Attach standard PDF/A-2b XMP conformance packet
        meta = doc.metadata or {}
        title_esc = html.escape(str(meta.get("title") or "Archived Document"))
        author_esc = html.escape(str(meta.get("author") or "PDF Master Editor Pro"))
        xmp_xml = f'''<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">
      <pdfaid:part>2</pdfaid:part>
      <pdfaid:conformance>B</pdfaid:conformance>
    </rdf:Description>
    <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{title_esc}</rdf:li></rdf:Alt></dc:title>
      <dc:creator><rdf:Seq><rdf:li>{author_esc}</rdf:li></rdf:Seq></dc:creator>
    </rdf:Description>
    <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/">
      <xmp:CreatorTool>PDF Master Editor Pro (PDF/A-2b Archival)</xmp:CreatorTool>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
        doc.set_xml_metadata(xmp_xml)

        # Attach sRGB OutputIntent dictionary on catalog
        try:
            oi_xref = doc.get_new_xref()
            doc.update_object(
                oi_xref,
                "<</Type /OutputIntent /S /GTS_PDFA1 /OutputConditionIdentifier (sRGB IEC61966-2.1) "
                "/RegistryName (http://www.color.org) /Info (sRGB IEC61966-2.1)>>"
            )
            doc.xref_set_key(cat, "OutputIntents", f"[{oi_xref} 0 R]")
        except Exception:
            pass

        out_bytes = doc.tobytes(garbage=4, deflate=True, clean=True)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "filename": "archival_pdfa2b.pdf",
            "originalBytes": len(pdf_bytes),
            "archivalBytes": len(out_bytes),
            "pagesCount": len(doc),
            "strippedActions": stripped_actions,
            "conformance": "PDF/A-2b",
        }
    finally:
        doc.close()


# Multi-Format Creation

_STORY_BASE_CSS = """
body { font-family: Helvetica, Arial, sans-serif; font-size: 10.5pt; line-height: 1.5; color: #0f172a; }
h1 { font-size: 19pt; color: #0f172a; margin: 0 0 10pt; border-bottom: 1pt solid #cbd5e1; padding-bottom: 4pt; }
h2 { font-size: 14.5pt; color: #1e3a8a; margin: 14pt 0 6pt; }
h3 { font-size: 12pt; color: #1e293b; margin: 10pt 0 4pt; }
p { margin: 0 0 7pt; }
ul, ol { margin: 4pt 0 8pt; padding-left: 18pt; }
li { margin: 2pt 0; }
blockquote { border-left: 3pt solid #2563eb; margin: 8pt 0; padding: 4pt 10pt; color: #334155; background: #f8fafc; }
pre, code { font-family: Courier, monospace; font-size: 9pt; background: #f1f5f9; }
pre { padding: 8pt; border: 0.5pt solid #cbd5e1; white-space: pre-wrap; }
table { border-collapse: collapse; width: 100%; margin: 8pt 0 12pt; font-size: 9pt; }
th, td { border: 0.6pt solid #cbd5e1; padding: 5pt 6pt; text-align: left; vertical-align: top; }
th { background: #1e293b; color: #ffffff; font-weight: bold; }
.sheet-title { font-size: 13pt; font-weight: bold; color: #1e3a8a; margin: 12pt 0 5pt; }
"""


from html.parser import HTMLParser as _StdHTMLParser

_BLOCKED_CONTAINER_TAGS = frozenset({"script", "iframe", "object", "embed", "applet", "form"})
_BLOCKED_VOID_TAGS = frozenset({"script", "iframe", "object", "embed", "link"})


class _StoryHTMLSanitizer(_StdHTMLParser):
    """Linear O(n) HTML sanitizer stripping active tags, event handlers, and remote URLs."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self._out = []
        self._skip_depth = 0

    def _clean_attrs(self, attrs):
        parts = []
        for name, val in attrs:
            low = (name or "").lower()
            if not low or low.startswith("on"):
                continue
            v = "" if val is None else str(val)
            if low in ("src", "href") and v.lstrip().lower().startswith(("http://", "https://", "javascript:", "vbscript:")):
                v = ""
            esc = v.replace("&", "&amp;").replace('"', "&quot;")
            parts.append(f' {name}="{esc}"')
        return "".join(parts)

    def handle_starttag(self, tag, attrs):
        low = tag.lower()
        if low in _BLOCKED_CONTAINER_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth or low in _BLOCKED_VOID_TAGS:
            return
        self._out.append(f"<{tag}{self._clean_attrs(attrs)}>")

    def handle_startendtag(self, tag, attrs):
        low = tag.lower()
        if self._skip_depth or low in _BLOCKED_CONTAINER_TAGS or low in _BLOCKED_VOID_TAGS:
            return
        self._out.append(f"<{tag}{self._clean_attrs(attrs)}/>")

    def handle_endtag(self, tag):
        low = tag.lower()
        if low in _BLOCKED_CONTAINER_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth or low in _BLOCKED_VOID_TAGS:
            return
        self._out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self._skip_depth:
            self._out.append(data)

    def handle_entityref(self, name):
        if not self._skip_depth:
            self._out.append(f"&{name};")

    def handle_charref(self, name):
        if not self._skip_depth:
            self._out.append(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._out)


def _sanitize_html_for_story(raw_html: str) -> str:
    parser = _StoryHTMLSanitizer()
    parser.feed(str(raw_html or ""))
    parser.close()
    return parser.get_html()


def _render_html_to_pdf_bytes(html_body: str, page_size: str = "A4", landscape: bool = False, extra_css: str = "", archive_dir: str = None) -> bytes:
    dims = {"A4": (595.28, 841.89), "LETTER": (612.0, 792.0), "LEGAL": (612.0, 1008.0)}
    pw, ph = dims.get(str(page_size or "A4").upper(), (595.28, 841.89))
    if landscape:
        pw, ph = ph, pw
    mediabox = fitz.Rect(0, 0, pw, ph)
    margin = 42.0
    where = mediabox + (margin, margin, -margin, -margin)

    safe_html = _sanitize_html_for_story(html_body)
    if "<html" not in safe_html.lower():
        full_html = f"<html><head><meta charset='utf-8'><style>{_STORY_BASE_CSS}\n{extra_css}</style></head><body>{safe_html}</body></html>"
    else:
        full_html = safe_html

    archive = fitz.Archive(archive_dir) if archive_dir else None
    story = fitz.Story(html=full_html, archive=archive)
    buf = io.BytesIO()
    writer = fitz.DocumentWriter(buf)
    more = 1
    pages_written = 0
    while more and pages_written < 500:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        pages_written += 1
    writer.close()
    return buf.getvalue()


def _markdown_to_html(md_text: str) -> str:
    lines = md_text.splitlines()
    out = []
    in_code = False
    in_ul = False
    in_ol = False
    table_buf = []

    def _flush_lists():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def _flush_table():
        nonlocal table_buf
        if not table_buf:
            return
        rows = []
        for raw_r in table_buf:
            cells = [c.strip() for c in raw_r.strip().strip("|").split("|")]
            rows.append(cells)
        out.append("<table>")
        for idx, r in enumerate(rows):
            if idx == 1 and all(re.match(r"^:?-{2,}:?$", c) for c in r if c):
                continue
            tag = "th" if idx == 0 else "td"
            out.append("<tr>" + "".join(f"<{tag}>{_inline_md(c)}</{tag}>" for c in r) + "</tr>")
        out.append("</table>")
        table_buf = []

    def _inline_md(s: str) -> str:
        e = html.escape(s)
        e = re.sub(r"`([^`]+)`", r"<code>\1</code>", e)
        e = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", e)
        e = re.sub(r"__([^_]+)__", r"<strong>\1</strong>", e)
        e = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", e)
        return e

    for ln in lines:
        if ln.strip().startswith("```"):
            _flush_lists()
            _flush_table()
            if not in_code:
                in_code = True
                out.append("<pre>")
            else:
                in_code = False
                out.append("</pre>")
            continue
        if in_code:
            out.append(html.escape(ln) + "\n")
            continue

        if "|" in ln and ln.strip().startswith("|"):
            _flush_lists()
            table_buf.append(ln)
            continue
        else:
            _flush_table()

        st = ln.strip()
        if not st:
            _flush_lists()
            continue
        if re.match(r"^[-*_]{3,}$", st):
            _flush_lists()
            out.append("<hr/>")
            continue
        hash_count = len(st) - len(st.lstrip("#"))
        if 1 <= hash_count <= 4 and len(st) > hash_count and st[hash_count] in (" ", "\t"):
            _flush_lists()
            out.append(f"<h{hash_count}>{_inline_md(st[hash_count:].lstrip(' \t'))}</h{hash_count}>")
            continue
        if st.startswith("> "):
            _flush_lists()
            out.append(f"<blockquote>{_inline_md(st[2:])}</blockquote>")
            continue
        if len(st) >= 2 and st[0] in ("-", "*", "+") and st[1] in (" ", "\t"):
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline_md(st[2:].lstrip(' \t'))}</li>")
            continue
        ol_num, ol_sep, ol_rest = st.partition(".")
        if ol_sep and 1 <= len(ol_num) <= 6 and ol_num.isdigit() and ol_rest[:1] in (" ", "\t"):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{_inline_md(ol_rest[1:].lstrip(' \t'))}</li>")
            continue
        _flush_lists()
        out.append(f"<p>{_inline_md(st)}</p>")

    _flush_lists()
    _flush_table()
    if in_code:
        out.append("</pre>")
    return "\n".join(out)


def _docx_to_pdf_pure_python(raw_bytes: bytes, page_size: str = "A4") -> bytes:
    if not HAS_DOCX:
        raise RuntimeError("python-docx is not installed.")
    document = python_docx.Document(io.BytesIO(raw_bytes))
    with tempfile.TemporaryDirectory(prefix="pdfed_docx_") as tmpd:
        parts = []
        img_counter = 0

        # Map paragraph/table XML elements in exact document order
        body = document.element.body
        para_map = {p._element: p for p in document.paragraphs}
        tbl_map = {t._element: t for t in document.tables}

        for child in body.iterchildren():
            if child in para_map:
                p = para_map[child]
                sname = (p.style.name or "").lower() if p.style else ""
                tag = "p"
                if "heading 1" in sname or sname == "title":
                    tag = "h1"
                elif "heading 2" in sname:
                    tag = "h2"
                elif "heading 3" in sname:
                    tag = "h3"
                run_html = []
                for run in p.runs:
                    t = html.escape(run.text or "")
                    if t:
                        styles = []
                        if run.font and run.font.color and run.font.color.rgb:
                            styles.append(f"color:#{run.font.color.rgb}")
                        if run.font and run.font.size:
                            pt_val = round(run.font.size.pt, 1)
                            styles.append(f"font-size:{pt_val}pt")
                        if run.bold:
                            t = f"<strong>{t}</strong>"
                        if run.italic:
                            t = f"<em>{t}</em>"
                        if run.underline:
                            t = f"<u>{t}</u>"
                        if styles:
                            t = f'<span style="{";".join(styles)}">{t}</span>'
                        run_html.append(t)
                    # Check inline pictures inside run XML
                    for blip in run._element.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}blip"):
                        rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                        if rid and rid in document.part.related_parts:
                            try:
                                img_part = document.part.related_parts[rid]
                                img_counter += 1
                                ext_n = "png" if "png" in str(img_part.content_type).lower() else "jpg"
                                fn = f"img_{img_counter}.{ext_n}"
                                with open(os.path.join(tmpd, fn), "wb") as fh:
                                    fh.write(img_part.blob)
                                run_html.append(f'<br/><img src="{fn}" style="max-width:480pt;"/>')
                            except Exception:
                                pass
                joined = "".join(run_html).strip()
                if joined:
                    parts.append(f"<{tag}>{joined}</{tag}>")
            elif child in tbl_map:
                t = tbl_map[child]
                t_html = ["<table>"]
                for ri, row in enumerate(t.rows):
                    ctag = "th" if ri == 0 else "td"
                    t_html.append("<tr>" + "".join(f"<{ctag}>{html.escape(c.text.strip())}</{ctag}>" for c in row.cells) + "</tr>")
                t_html.append("</table>")
                parts.append("".join(t_html))

        html_body = "\n".join(parts) if parts else "<p>(Empty document)</p>"
        return _render_html_to_pdf_bytes(html_body, page_size=page_size, landscape=False, archive_dir=tmpd)


def _xlsx_to_pdf_pure_python(raw_bytes: bytes, page_size: str = "A4", orientation: str = "auto") -> bytes:
    if not HAS_OPENPYXL:
        raise RuntimeError("openpyxl is not installed.")
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
    html_parts = []
    max_cols_seen = 0

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = list(ws.iter_rows(values_only=False))
        # Trim trailing completely empty rows
        while rows and all((c.value is None or str(c.value).strip() == "") for c in rows[-1]):
            rows.pop()
        if not rows:
            continue
        # Determine last non-empty col
        last_col = 0
        for r in rows:
            for ci, c in enumerate(r):
                if c.value is not None and str(c.value).strip() != "":
                    last_col = max(last_col, ci + 1)
        if last_col == 0:
            continue
        max_cols_seen = max(max_cols_seen, last_col)
        html_parts.append(f'<div class="sheet-title">{html.escape(sheet_name)}</div><table>')
        for ri, r in enumerate(rows[:400]):
            html_parts.append("<tr>")
            for ci in range(last_col):
                cell = r[ci]
                val = "" if cell.value is None else str(cell.value)
                st = []
                try:
                    if cell.fill and cell.fill.fill_type == "solid" and cell.fill.start_color and cell.fill.start_color.rgb:
                        rgb_s = str(cell.fill.start_color.rgb)
                        if len(rgb_s) == 8 and not rgb_s.startswith("00"):
                            st.append(f"background:#{rgb_s[2:]}")
                        elif len(rgb_s) == 6:
                            st.append(f"background:#{rgb_s}")
                    if cell.font and cell.font.bold:
                        st.append("font-weight:bold")
                    if cell.font and cell.font.color and cell.font.color.rgb:
                        frgb = str(cell.font.color.rgb)
                        if len(frgb) == 8 and not frgb.startswith("00"):
                            st.append(f"color:#{frgb[2:]}")
                except Exception:
                    pass
                tag = "th" if (ri == 0 and not st) else "td"
                style_attr = f' style="{";".join(st)}"' if st else ""
                html_parts.append(f"<{tag}{style_attr}>{html.escape(val)}</{tag}>")
            html_parts.append("</tr>")
        html_parts.append("</table>")

    wb.close()
    is_land = (orientation == "landscape") or (orientation == "auto" and max_cols_seen >= 7)
    return _render_html_to_pdf_bytes("\n".join(html_parts) or "<p>(Empty workbook)</p>", page_size=page_size, landscape=is_land)


def _csv_to_pdf_pure_python(raw_bytes: bytes, page_size: str = "A4", orientation: str = "auto") -> bytes:
    txt = raw_bytes.decode("utf-8", errors="replace")
    reader = list(csv.reader(io.StringIO(txt)))
    max_cols = max((len(r) for r in reader), default=0)
    parts = ["<table>"]
    for ri, row in enumerate(reader[:500]):
        tag = "th" if ri == 0 else "td"
        parts.append("<tr>" + "".join(f"<{tag}>{html.escape(c)}</{tag}>" for c in row) + "</tr>")
    parts.append("</table>")
    is_land = (orientation == "landscape") or (orientation == "auto" and max_cols >= 7)
    return _render_html_to_pdf_bytes("".join(parts), page_size=page_size, landscape=is_land)


def _pptx_to_pdf_pure_python(raw_bytes: bytes) -> bytes:
    if not HAS_PPTX:
        raise RuntimeError("python-pptx is not installed.")
    prs = Presentation(io.BytesIO(raw_bytes))
    sw_pt = float(prs.slide_width) / 12700.0
    sh_pt = float(prs.slide_height) / 12700.0
    doc = fitz.open()
    try:
        for slide in prs.slides:
            page = doc.new_page(width=sw_pt, height=sh_pt)
            # Slide background fill
            try:
                bg = slide.background.fill
                if bg and bg.type == 1 and bg.fore_color and bg.fore_color.rgb:
                    hx = str(bg.fore_color.rgb)
                    page.draw_rect(page.rect, fill=_parse_hex_rgb(hx, (1, 1, 1)), width=0)
            except Exception:
                pass

            for sh in slide.shapes:
                x0 = float(sh.left or 0) / 12700.0
                y0 = float(sh.top or 0) / 12700.0
                w = float(sh.width or 0) / 12700.0
                h = float(sh.height or 0) / 12700.0
                rect = fitz.Rect(x0, y0, x0 + max(1.0, w), y0 + max(1.0, h))

                # Picture shape
                if sh.shape_type == 13:  # PICTURE
                    try:
                        page.insert_image(rect, stream=sh.image.blob)
                    except Exception:
                        pass
                    continue

                # Native Table shape
                if sh.has_table:
                    tbl = sh.table
                    n_r = len(tbl.rows)
                    n_c = len(tbl.columns)
                    if n_r > 0 and n_c > 0:
                        cw = rect.width / n_c
                        ch = rect.height / n_r
                        for ri, row in enumerate(tbl.rows):
                            for ci, cell in enumerate(row.cells):
                                cr = fitz.Rect(rect.x0 + ci * cw, rect.y0 + ri * ch, rect.x0 + (ci + 1) * cw, rect.y0 + (ri + 1) * ch)
                                fill_c = (0.12, 0.16, 0.23) if ri == 0 else ((0.97, 0.98, 0.99) if ri % 2 == 1 else (1, 1, 1))
                                txt_c = (1, 1, 1) if ri == 0 else (0.06, 0.09, 0.16)
                                page.draw_rect(cr, color=(0.8, 0.84, 0.88), fill=fill_c, width=0.5)
                                page.insert_textbox(cr + (3, 2, -3, -2), cell.text.strip(), fontsize=9.0, fontname="helv", color=txt_c)
                    continue

                # Text frame shape
                if sh.has_text_frame:
                    y_cur = rect.y0 + 4.0
                    for p in sh.text_frame.paragraphs:
                        ptxt = p.text.strip()
                        if not ptxt:
                            continue
                        fs = 12.0
                        col = (0.06, 0.09, 0.16)
                        is_bold = False
                        for r in p.runs:
                            if r.font and r.font.size:
                                fs = max(6.0, min(64.0, float(r.font.size.pt)))
                            if r.font and r.font.bold:
                                is_bold = True
                            try:
                                if r.font and r.font.color and r.font.color.rgb:
                                    col = _parse_hex_rgb(str(r.font.color.rgb), col)
                            except Exception:
                                pass
                            break
                        box = fitz.Rect(rect.x0, y_cur, rect.x1, rect.y1)
                        if box.height < fs:
                            box = fitz.Rect(rect.x0, y_cur, rect.x1, y_cur + fs * 2.5)
                        page.insert_textbox(box, ptxt, fontsize=fs, fontname="hebo" if is_bold else "helv", color=col)
                        y_cur += fs * 1.45
        return _save_pdf_bytes(doc, garbage=3)
    finally:
        doc.close()


def _libreoffice_convert_to_pdf(raw_bytes: bytes, ext: str, lo_bin: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="pdfed_lo_") as tmpd:
        in_file = os.path.join(tmpd, f"input{ext}")
        prof_dir = os.path.join(tmpd, f"prof_{uuid.uuid4().hex[:8]}")
        out_dir = os.path.join(tmpd, "out")
        os.makedirs(prof_dir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        with open(in_file, "wb") as fh:
            fh.write(raw_bytes)
        prof_uri = Path(prof_dir).as_uri()
        cmd = [
            lo_bin,
            "--headless",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={prof_uri}",
            "--convert-to", "pdf",
            "--outdir", out_dir,
            in_file,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        out_pdf = os.path.join(out_dir, "input.pdf")
        if proc.returncode != 0 or not os.path.isfile(out_pdf):
            raise RuntimeError(f"LibreOffice conversion failed (rc={proc.returncode}): {(proc.stderr or proc.stdout)[:200]}")
        with open(out_pdf, "rb") as fh:
            return fh.read()


def convert_files_to_pdf(
    files_list: list,
    prefer_libreoffice: bool = True,
    page_size: str = "A4",
    orientation: str = "auto",
    existing_pdf_bytes: bytes = None,
    insert_mode: str = "new",
    insert_page_number: int = None,
    current_page_index: int = 0,
    password=None,
) -> dict:
    if not files_list:
        return {"success": False, "error": "Please select at least one file to convert."}
    lo_bin = detect_libreoffice_binary() if prefer_libreoffice else ""
    merged = fitz.open()
    per_file = []
    engines_used = set()

    try:
        for item in files_list:
            name = str(item.get("name") or "file").strip()
            ext = os.path.splitext(name)[1].lower()
            raw = _decode_b64_payload(item.get("base64") or "")
            if not raw:
                per_file.append({"name": name, "ok": False, "pages": 0, "engine": "none", "note": "Empty file"})
                continue

            sub_pdf_bytes = None
            eng = "pure-python"
            note = ""

            if ext == ".pdf":
                sub_pdf_bytes = raw
                eng = "direct-pdf"
            elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
                im = Image.open(io.BytesIO(raw))
                im = ImageOps.exif_transpose(im)
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                ibuf = io.BytesIO()
                im.save(ibuf, format="PNG" if im.mode == "RGBA" else "JPEG", quality=92)
                tmp_d = fitz.open()
                # Fit to standard page maintaining crisp aspect
                w_pt = min(842.0, max(200.0, im.width * 72.0 / 96.0))
                h_pt = w_pt * (im.height / float(max(1, im.width)))
                pg = tmp_d.new_page(width=w_pt, height=h_pt)
                pg.insert_image(pg.rect, stream=ibuf.getvalue())
                sub_pdf_bytes = _save_pdf_bytes(tmp_d, garbage=2)
                tmp_d.close()
                eng = "pillow-pymupdf"
            elif ext in (".html", ".htm"):
                sub_pdf_bytes = _render_html_to_pdf_bytes(raw.decode("utf-8", errors="replace"), page_size=page_size, landscape=(orientation == "landscape"))
                eng = "pymupdf-story"
            elif ext == ".md":
                md_html = _markdown_to_html(raw.decode("utf-8", errors="replace"))
                sub_pdf_bytes = _render_html_to_pdf_bytes(md_html, page_size=page_size, landscape=(orientation == "landscape"))
                eng = "pymupdf-story-md"
            elif ext == ".txt":
                escaped = html.escape(raw.decode("utf-8", errors="replace"))
                sub_pdf_bytes = _render_html_to_pdf_bytes(f"<pre>{escaped}</pre>", page_size=page_size, landscape=(orientation == "landscape"))
                eng = "pymupdf-story-txt"
            elif ext == ".csv":
                sub_pdf_bytes = _csv_to_pdf_pure_python(raw, page_size=page_size, orientation=orientation)
                eng = "csv-story"
            elif ext in (".docx", ".xlsx", ".xls", ".pptx", ".doc", ".ppt", ".odt", ".ods", ".odp", ".rtf"):
                if lo_bin:
                    try:
                        sub_pdf_bytes = _libreoffice_convert_to_pdf(raw, ext, lo_bin)
                        eng = "libreoffice-headless"
                    except Exception as exc_lo:
                        note = f"LibreOffice fallback ({exc_lo})"
                if sub_pdf_bytes is None:
                    if ext == ".docx":
                        sub_pdf_bytes = _docx_to_pdf_pure_python(raw, page_size=page_size)
                        eng = "python-docx+story"
                    elif ext == ".xlsx":
                        sub_pdf_bytes = _xlsx_to_pdf_pure_python(raw, page_size=page_size, orientation=orientation)
                        eng = "openpyxl+story"
                    elif ext == ".pptx":
                        sub_pdf_bytes = _pptx_to_pdf_pure_python(raw)
                        eng = "python-pptx+pymupdf"
                    else:
                        per_file.append({
                            "name": name, "ok": False, "pages": 0, "engine": "unavailable",
                            "note": f"Format {ext} is not supported directly. Please save as .docx, .xlsx, .pptx, or PDF and try again."
                        })
                        continue
            else:
                per_file.append({"name": name, "ok": False, "pages": 0, "engine": "unsupported", "note": f"Unsupported file type: {ext}"})
                continue

            # Run active sanitizer on converted/ingested PDFs before merging
            if pdf_sanitizer is not None and hasattr(pdf_sanitizer, "sanitize_pdf_bytes"):
                try:
                    sres = pdf_sanitizer.sanitize_pdf_bytes(sub_pdf_bytes)
                    if isinstance(sres, dict) and sres.get("pdf_bytes"):
                        sub_pdf_bytes = sres["pdf_bytes"]
                except Exception:
                    pass

            sub_doc = fitz.open(stream=sub_pdf_bytes, filetype="pdf")
            try:
                cnt = len(sub_doc)
                if cnt > 0:
                    merged.insert_pdf(sub_doc)
                    engines_used.add(eng)
                    per_file.append({"name": name, "ok": True, "pages": cnt, "engine": eng, "note": note})
                else:
                    per_file.append({"name": name, "ok": False, "pages": 0, "engine": eng, "note": "Converted to 0 pages"})
            finally:
                sub_doc.close()

        if len(merged) == 0:
            return {"success": False, "error": "None of the uploaded files could be converted into PDF pages.", "perFile": per_file}

        converted_pages = len(merged)
        mode_clean = str(insert_mode or "new").strip().lower()
        merged_into_existing = False
        inserted_at_index = 0

        if existing_pdf_bytes and mode_clean in ("current", "beginning", "end", "custom"):
            host_doc = _open_pdf(existing_pdf_bytes, password)
            try:
                host_len = len(host_doc)
                if mode_clean == "beginning":
                    insert_pos = 0
                elif mode_clean == "end":
                    insert_pos = host_len
                elif mode_clean == "custom":
                    if insert_page_number is None:
                        return {"success": False, "error": "Please enter a single target page number."}
                    try:
                        req_pg = int(insert_page_number)
                    except (TypeError, ValueError):
                        return {"success": False, "error": "Custom insertion position must be a single whole page number."}
                    if req_pg < 1 or req_pg > host_len + 1:
                        return {"success": False, "error": f"Page number must be between 1 and {host_len + 1}."}
                    insert_pos = req_pg - 1
                else:
                    # 'current': insert right after the active page
                    cur_idx = max(0, min(max(0, host_len - 1), int(current_page_index or 0)))
                    insert_pos = min(host_len, cur_idx + 1)

                host_doc.insert_pdf(merged, start_at=insert_pos)
                out_bytes = _save_pdf_bytes(host_doc, garbage=3)
                final_total = len(host_doc)
                merged_into_existing = True
                inserted_at_index = insert_pos
            finally:
                host_doc.close()
        else:
            out_bytes = _save_pdf_bytes(merged, garbage=3)
            final_total = converted_pages

        base_name = _safe_filename(os.path.splitext(files_list[0].get("name", "converted"))[0], "converted")
        out_name = f"{base_name}.pdf" if len(files_list) == 1 else f"{base_name}_merged_{len(files_list)}_files.pdf"
        return {
            "success": True,
            "pdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "filename": out_name,
            "convertedPages": converted_pages,
            "totalPages": final_total,
            "mergedIntoExisting": merged_into_existing,
            "insertedAtIndex": inserted_at_index,
            "enginesUsed": sorted(engines_used),
            "libreofficeUsed": "libreoffice-headless" in engines_used,
            "perFile": per_file,
        }
    finally:
        merged.close()


def _preview_image_file(clean_name: str, ext: str, raw: bytes) -> dict:
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGB")
    im.thumbnail((520, 340))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return {
        "success": True,
        "name": clean_name,
        "ext": ext.lstrip(".") or "img",
        "pageCount": 1,
        "previewImageDataUrl": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
        "textExcerpt": "",
    }


def _preview_converted_pdf(clean_name: str, ext: str, pdf_b64: str) -> dict:
    pdoc = fitz.open(stream=base64.b64decode(pdf_b64), filetype="pdf")
    try:
        total_pg = len(pdoc)
        if total_pg == 0:
            return {"success": False, "error": "Document contains no pages."}
        pg0 = pdoc[0]
        pr = pg0.rect
        clip_h = min(float(pr.height), max(260.0, float(pr.width) * 0.62))
        pix = pg0.get_pixmap(clip=fitz.Rect(pr.x0, pr.y0, pr.x1, pr.y0 + clip_h), dpi=96, alpha=False)
        return {
            "success": True,
            "name": clean_name,
            "ext": ext.lstrip(".") or "doc",
            "pageCount": total_pg,
            "previewImageDataUrl": "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode("ascii"),
            "textExcerpt": (pg0.get_text("text") or "").strip()[:320],
        }
    finally:
        pdoc.close()


def preview_office_file(name: str, b64_data: str, page_size: str = "A4", orientation: str = "auto") -> dict:
    """Generate a first-page PNG snapshot and text excerpt for an uploaded file."""
    clean_name = str(name or "document").strip()
    ext = os.path.splitext(clean_name)[1].lower()
    raw = _decode_b64_payload(b64_data or "")
    if not raw:
        return {"success": False, "error": "Empty file."}
    try:
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            return _preview_image_file(clean_name, ext, raw)
        needs_lo = ext in (".xls", ".doc", ".ppt", ".odt", ".ods", ".odp", ".rtf")
        conv = convert_files_to_pdf(
            files_list=[{"name": clean_name, "base64": b64_data}],
            prefer_libreoffice=needs_lo,
            page_size=page_size,
            orientation=orientation,
        )
        if not conv.get("success") or not conv.get("pdfBase64"):
            per_f = conv.get("perFile") or []
            detail = (per_f[0].get("note") if per_f and isinstance(per_f[0], dict) else "") or conv.get("error") or "Preview unavailable"
            return {
                "success": True,
                "previewUnavailable": True,
                "name": clean_name,
                "ext": ext.lstrip(".") or "file",
                "pageCount": 0,
                "previewImageDataUrl": "",
                "textExcerpt": f"Preview unavailable for {clean_name}: {detail}",
            }
        return _preview_converted_pdf(clean_name, ext, conv["pdfBase64"])
    except Exception as exc:
        return {"success": False, "error": f"Unable to generate preview: {exc}"}


# In-Place Embedded Image Manipulation

def _find_best_image_xref(page: fitz.Page, target_rect: fitz.Rect):
    best_xref = 0
    best_rect = None
    best_iou = 0.0
    for info in (page.get_image_info(xrefs=True) or []):
        xref = int(info.get("xref") or 0)
        bbox = info.get("bbox")
        if not xref or not bbox:
            continue
        ir = fitz.Rect(bbox)
        inter = ir & target_rect
        if inter.is_empty:
            continue
        union_area = max(1.0, ir.get_area() + target_rect.get_area() - inter.get_area())
        iou = inter.get_area() / union_area
        if iou > best_iou:
            best_iou = iou
            best_xref = xref
            best_rect = ir
    return best_xref, best_rect, best_iou


def _xref_usage_count(doc: fitz.Document, target_xref: int) -> int:
    cnt = 0
    for p in doc:
        for info in (p.get_image_info(xrefs=True) or []):
            if int(info.get("xref") or 0) == target_xref:
                cnt += 1
                if cnt > 1:
                    return cnt
    return cnt


def _normalize_image_stream(pil_im: Image.Image) -> bytes:
    buf = io.BytesIO()
    if pil_im.mode in ("RGBA", "LA", "PA"):
        pil_im.convert("RGBA").save(buf, format="PNG")
    else:
        pil_im.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def replace_embedded_image(
    pdf_bytes: bytes,
    page_index: int,
    target_rect: list,
    new_image_b64: str,
    fit_mode: str = "fit",
    password=None,
) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        p_idx = max(0, min(len(doc) - 1, int(page_index or 0)))
        page = doc[p_idx]
        t_rect = fitz.Rect(target_rect)
        raw_new = _decode_b64_payload(new_image_b64)
        if not raw_new:
            return {"success": False, "error": "Replacement image data is empty."}
        pil_new = ImageOps.exif_transpose(Image.open(io.BytesIO(raw_new)))
        new_stream = _normalize_image_stream(pil_new)

        xref, img_rect, iou = _find_best_image_xref(page, t_rect)
        slot = img_rect if (img_rect is not None and iou >= 0.35) else t_rect

        # Compute target placement rect respecting fit_mode
        draw_rect = fitz.Rect(slot)
        if str(fit_mode or "fit").lower() == "fit" and pil_new.width > 0 and pil_new.height > 0:
            scale = min(slot.width / float(pil_new.width), slot.height / float(pil_new.height))
            nw = pil_new.width * scale
            nh = pil_new.height * scale
            cx = (slot.x0 + slot.x1) / 2.0
            cy = (slot.y0 + slot.y1) / 2.0
            draw_rect = fitz.Rect(cx - nw / 2.0, cy - nh / 2.0, cx + nw / 2.0, cy + nh / 2.0)

        if xref and _xref_usage_count(doc, xref) == 1 and str(fit_mode or "fit").lower() == "stretch":
            page.replace_image(xref, stream=new_stream)
        else:
            # Remove only the old image instance cleanly
            page.add_redact_annot(slot, fill=None)
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_REMOVE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                text=fitz.PDF_REDACT_TEXT_NONE,
            )
            page.insert_image(draw_rect, stream=new_stream, keep_proportion=(str(fit_mode or "fit").lower() == "fit"), overlay=True)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "pageIndex": p_idx,
            "newRect": [round(draw_rect.x0, 2), round(draw_rect.y0, 2), round(draw_rect.x1, 2), round(draw_rect.y1, 2)],
        }
    finally:
        doc.close()


def transform_embedded_image(
    pdf_bytes: bytes,
    page_index: int,
    target_rect: list,
    action: str,
    crop_norm: list = None,
    new_rect: list = None,
    password=None,
) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        p_idx = max(0, min(len(doc) - 1, int(page_index or 0)))
        page = doc[p_idx]
        t_rect = fitz.Rect(target_rect)
        act = str(action or "").lower().strip()

        xref, img_rect, iou = _find_best_image_xref(page, t_rect)
        slot = img_rect if (img_rect is not None and iou >= 0.35) else t_rect

        # Extract full-res original image
        pil_im = None
        if xref:
            try:
                ext = doc.extract_image(xref)
                if ext and ext.get("image"):
                    pil_im = Image.open(io.BytesIO(ext["image"]))
                    # Attach soft-mask alpha if PDF stored SMask separately
                    smask_xref = int(ext.get("smask") or 0)
                    if smask_xref > 0:
                        try:
                            mext = doc.extract_image(smask_xref)
                            if mext and mext.get("image"):
                                mask_im = Image.open(io.BytesIO(mext["image"])).convert("L").resize(pil_im.size)
                                pil_im = pil_im.convert("RGBA")
                                pil_im.putalpha(mask_im)
                        except Exception:
                            pass
            except Exception:
                pil_im = None
        if pil_im is None:
            pix = page.get_pixmap(clip=slot, dpi=300, alpha=True)
            pil_im = Image.frombytes("RGBA", [pix.width, pix.height], pix.samples)

        final_rect = fitz.Rect(slot)
        if act == "rotate_cw":
            pil_im = pil_im.rotate(-90, expand=True)
            # Keep center while swapping aspect within page bounds
            cx, cy = (slot.x0 + slot.x1) / 2.0, (slot.y0 + slot.y1) / 2.0
            nw, nh = slot.height, slot.width
            scale = min(1.0, (page.rect.width - 10) / max(1.0, nw), (page.rect.height - 10) / max(1.0, nh))
            nw, nh = nw * scale, nh * scale
            final_rect = fitz.Rect(
                max(2, cx - nw / 2.0), max(2, cy - nh / 2.0),
                min(page.rect.width - 2, cx + nw / 2.0), min(page.rect.height - 2, cy + nh / 2.0)
            )
        elif act == "rotate_ccw":
            pil_im = pil_im.rotate(90, expand=True)
            cx, cy = (slot.x0 + slot.x1) / 2.0, (slot.y0 + slot.y1) / 2.0
            nw, nh = slot.height, slot.width
            scale = min(1.0, (page.rect.width - 10) / max(1.0, nw), (page.rect.height - 10) / max(1.0, nh))
            nw, nh = nw * scale, nh * scale
            final_rect = fitz.Rect(
                max(2, cx - nw / 2.0), max(2, cy - nh / 2.0),
                min(page.rect.width - 2, cx + nw / 2.0), min(page.rect.height - 2, cy + nh / 2.0)
            )
        elif act == "flip_h":
            pil_im = ImageOps.mirror(pil_im)
        elif act == "flip_v":
            pil_im = ImageOps.flip(pil_im)
        elif act == "crop":
            if not crop_norm or len(crop_norm) < 4:
                return {"success": False, "error": "crop_norm [x0, y0, x1, y1] required."}
            nx0 = max(0.0, min(0.98, float(crop_norm[0])))
            ny0 = max(0.0, min(0.98, float(crop_norm[1])))
            nx1 = max(nx0 + 0.02, min(1.0, float(crop_norm[2])))
            ny1 = max(ny0 + 0.02, min(1.0, float(crop_norm[3])))
            pw_i, ph_i = pil_im.size
            pil_im = pil_im.crop((
                int(round(nx0 * pw_i)),
                int(round(ny0 * ph_i)),
                max(int(round(nx0 * pw_i)) + 1, int(round(nx1 * pw_i))),
                max(int(round(ny0 * ph_i)) + 1, int(round(ny1 * ph_i))),
            ))
            final_rect = fitz.Rect(
                slot.x0 + nx0 * slot.width,
                slot.y0 + ny0 * slot.height,
                slot.x0 + nx1 * slot.width,
                slot.y0 + ny1 * slot.height,
            )
        elif act == "resize":
            if not new_rect or len(new_rect) < 4:
                return {"success": False, "error": "new_rect [x0, y0, x1, y1] required."}
            final_rect = fitz.Rect(new_rect)
        else:
            return {"success": False, "error": f"Unknown image transform action: {act}"}

        out_stream = _normalize_image_stream(pil_im)
        if act in ("flip_h", "flip_v") and xref and _xref_usage_count(doc, xref) == 1:
            page.replace_image(xref, stream=out_stream)
        else:
            page.add_redact_annot(slot, fill=None)
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_REMOVE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                text=fitz.PDF_REDACT_TEXT_NONE,
            )
            page.insert_image(final_rect, stream=out_stream, keep_proportion=False, overlay=True)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "pageIndex": p_idx,
            "action": act,
            "newRect": [round(final_rect.x0, 2), round(final_rect.y0, 2), round(final_rect.x1, 2), round(final_rect.y1, 2)],
        }
    finally:
        doc.close()


# Search & Redact All + 1-Click Local PII Auto-Redaction

def _luhn_valid(num_str: str) -> bool:
    digits = [int(c) for c in num_str if c.isdigit()]
    if len(digits) < 13 or len(digits) > 19:
        return False
    checksum = 0
    parity = len(digits) % 2
    for idx, d in enumerate(digits):
        if idx % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return (checksum % 10) == 0


# Standard Verhoeff tables for 12-digit Indian Aadhaar mathematical
_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]


def _verhoeff_valid(num_str: str) -> bool:
    digits = [int(c) for c in num_str if c.isdigit()]
    if len(digits) != 12 or digits[0] < 2:
        return False
    c = 0
    for idx, d in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[idx % 8][d]]
    return c == 0


def _mask_snippet(val: str, category: str) -> str:
    s = str(val or "").strip()
    if len(s) <= 4:
        return "*" * len(s)
    if category == "email" and "@" in s:
        u, dom = s.split("@", 1)
        return (u[0] + "***@" + dom) if u else ("***@" + dom)
    return s[:2] + ("*" * max(2, len(s) - 4)) + s[-2:]


PII_PATTERNS = {
    "email": (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}\b"), None, "Email"),
    "credit_card": (re.compile(r"(?<!\d)(?<!\d[\s\-])(?:\d[ \-]?){13,19}(?!\d)(?![\s\-]\d)"), _luhn_valid, "Credit Card"),
    "aadhaar": (re.compile(r"(?<!\d)(?<!\d[\s\-])[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)(?![\s\-]\d)"), _verhoeff_valid, "Aadhaar"),
    "phone": (
        re.compile(r"(?<!\w)(?<!\d[\s.\-])(?:\+?\d{1,3}[\s.\-]?)?(?:\(\d{2,4}\)|\d{2,5})[\s.\-]?\d{3,5}[\s.\-]?\d{3,5}(?!\w)(?![\s.\-]\d)"),
        lambda m: 10 <= sum(c.isdigit() for c in m) <= 13,
        "Phone",
    ),
    "pan": (re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"), None, "PAN"),
    "ssn": (re.compile(r"\b(?!000|666|9\d\d)\d{3}[\-\s](?!00)\d{2}[\-\s](?!0000)\d{4}\b"), None, "SSN"),
    "ipv4": (re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"), None, "IPv4"),
    "iban": (re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"), None, "IBAN"),
}


def search_redact_preview(
    pdf_bytes: bytes,
    presets: list = None,
    custom_terms: str = "",
    case_sensitive: bool = False,
    whole_word: bool = False,
    use_regex: bool = False,
    page_range: str = "all",
    current_page_index: int = 0,
    password=None,
) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        indices = _parse_page_indices(page_range, len(doc), current_page_index)
        active_set = {str(p).lower().strip() for p in (presets or []) if str(p).lower().strip() in PII_PATTERNS}
        active_presets = [pk for pk in PII_PATTERNS if pk in active_set]
        raw_terms = [t.strip() for t in re.split(r"[\r\n,]+", str(custom_terms or "")) if t.strip()]
        if len(raw_terms) > 25:
            return {"success": False, "error": "Too many custom terms (maximum 25 allowed)."}

        if not active_presets and not raw_terms:
            return {"success": False, "error": "Select at least one PII category or enter a keyword to search."}

        custom_compiled = []
        flags = 0 if case_sensitive else re.IGNORECASE
        def _has_nested_quantifier(expr: str) -> bool:
            depth_start = -1
            for ci, ch in enumerate(expr):
                if ch == '(' and (ci == 0 or expr[ci - 1] != '\\'):
                    depth_start = ci
                elif ch == ')' and depth_start >= 0 and (ci == 0 or expr[ci - 1] != '\\'):
                    inner = expr[depth_start + 1:ci]
                    tail = expr[ci + 1:].lstrip()
                    if ('+' in inner or '*' in inner) and tail and tail[0] in '+*{':
                        return True
                    depth_start = -1
            return False

        for term in raw_terms:
            if len(term) > 120:
                return {"success": False, "error": "Each custom term/regex must be 120 characters or fewer."}
            if use_regex and _has_nested_quantifier(term):
                return {"success": False, "error": f"Potentially unsafe nested quantifier regex blocked: '{term[:32]}'."}
            try:
                if use_regex:
                    pat = re.compile(term, flags)
                else:
                    esc = re.escape(term)
                    pat = re.compile(rf"\b{esc}\b" if whole_word else esc, flags)
                custom_compiled.append((pat, f"Keyword: {term[:24]}"))
            except re.error as exc_re:
                return {"success": False, "error": f"Invalid regex pattern '{term}': {exc_re}"}

        matches = []
        by_cat = {}
        mid = 0

        for p_idx in indices:
            page = doc[p_idx]
            full_text = page.get_text("text") or ""
            if not full_text.strip():
                continue

            found_strings = []  # (raw_text, cat_label, cat_key)
            seen_str_keys = set()

            for pk in active_presets:
                pat, validator, cat_label = PII_PATTERNS[pk]
                for m in pat.finditer(full_text):
                    val = m.group(0).strip()
                    if not val:
                        continue
                    if validator is not None and not validator(val):
                        continue
                    key = (pk, val)
                    if key not in seen_str_keys:
                        seen_str_keys.add(key)
                        found_strings.append((val, cat_label, pk))

            for pat, cat_label in custom_compiled:
                for m in pat.finditer(full_text):
                    val = m.group(0).strip()
                    if not val:
                        continue
                    key = ("keyword", val)
                    if key not in seen_str_keys:
                        seen_str_keys.add(key)
                        found_strings.append((val, cat_label, "keyword"))

            seen_rects_on_page = []
            for raw_val, cat_label, cat_key in found_strings:
                rects = page.search_for(raw_val) or []
                for r in rects:
                    if r.is_empty or r.width < 1 or r.height < 1:
                        continue
                    if any((r & pr).get_area() >= 0.75 * r.get_area() for pr in seen_rects_on_page):
                        continue
                    seen_rects_on_page.append(r)
                    mid += 1
                    by_cat[cat_label] = by_cat.get(cat_label, 0) + 1
                    matches.append({
                        "id": f"m_{mid}",
                        "pageIndex": p_idx,
                        "pageNumber": p_idx + 1,
                        "category": cat_label,
                        "masked": _mask_snippet(raw_val, cat_key),
                        "rect": [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)],
                    })

        return {
            "success": True,
            "totalMatches": len(matches),
            "byCategory": by_cat,
            "matches": matches[:2000],
        }
    finally:
        doc.close()


def apply_redact_matches(
    pdf_bytes: bytes,
    match_items: list,
    overlay_text: str = "[REDACTED]",
    fill_hex: str = "#000000",
    password=None,
) -> dict:
    if not match_items:
        return {"success": False, "error": "No redaction items selected."}
    doc = _open_pdf(pdf_bytes, password)
    try:
        fill_rgb = _parse_hex_rgb(fill_hex, (0.0, 0.0, 0.0))
        luma = 0.299 * fill_rgb[0] + 0.587 * fill_rgb[1] + 0.114 * fill_rgb[2]
        text_rgb = (1.0, 1.0, 1.0) if luma < 0.55 else (0.06, 0.09, 0.16)
        ov = str(overlay_text if overlay_text is not None else "[REDACTED]")[:32]

        by_page = {}
        by_cat = {}
        for item in match_items:
            p_idx = int(item.get("pageIndex", -1))
            rect = item.get("rect")
            if 0 <= p_idx < len(doc) and rect and len(rect) >= 4:
                by_page.setdefault(p_idx, []).append(fitz.Rect(rect))
                cat = str(item.get("category") or "Redaction")
                by_cat[cat] = by_cat.get(cat, 0) + 1

        total_burned = 0
        for p_idx, rects in by_page.items():
            page = doc[p_idx]
            for r in rects:
                pad_r = fitz.Rect(r.x0 - 0.8, r.y0 - 0.5, r.x1 + 0.8, r.y1 + 0.5)
                page.add_redact_annot(
                    pad_r,
                    text=ov,
                    fontname="helv",
                    fontsize=max(5.5, min(9.5, pad_r.height * 0.72)),
                    fill=fill_rgb,
                    text_color=text_rgb,
                )
                total_burned += 1
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            )

        out_bytes = doc.tobytes(garbage=4, deflate=True, clean=True)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "redactedCount": total_burned,
            "pagesAffected": len(by_page),
            "byCategory": by_cat,
        }
    finally:
        doc.close()


# 1-Click Auto-Detect Form Fields ("Prepare Form")

def _nearest_label_for_rect(rect: fitz.Rect, text_spans: list) -> str:
    # Prefer text immediately to the left on same baseline, or
    best_score = 1e9
    best_txt = ""
    cy = (rect.y0 + rect.y1) / 2.0
    for sr, st in text_spans:
        if not st:
            continue
        # Left neighbor
        if sr.x1 <= rect.x0 + 6 and abs(((sr.y0 + sr.y1) / 2.0) - cy) <= max(14.0, rect.height * 0.85):
            dx = max(0.0, rect.x0 - sr.x1)
            if dx <= 150.0 and dx < best_score:
                best_score = dx
                best_txt = st
        # Right neighbor (common for checkboxes: `[ ] Yes`)
        elif rect.width <= 24 and sr.x0 >= rect.x1 - 2 and abs(((sr.y0 + sr.y1) / 2.0) - cy) <= 12.0:
            dx = max(0.0, sr.x0 - rect.x1)
            if dx <= 90.0 and (dx + 2.0) < best_score:
                best_score = dx + 2.0
                best_txt = st
        # Above neighbor
        elif sr.y1 <= rect.y0 + 4 and (rect.y0 - sr.y1) <= 22.0 and abs(sr.x0 - rect.x0) <= 60.0:
            dy = (rect.y0 - sr.y1) + 25.0
            if dy < best_score:
                best_score = dy
                best_txt = st
    cleaned = best_txt.rstrip(":*_- \t\r\n").strip()
    return cleaned[:40]


def auto_detect_form_fields(pdf_bytes: bytes, page_range: str = "current", current_page_index: int = 0, password=None) -> dict:
    doc = _open_pdf(pdf_bytes, password)
    try:
        indices = _parse_page_indices(page_range, len(doc), current_page_index)
        scope_set = set(indices)
        detected = []
        fid = 0

        # Collect existing interactive AcroForm fields across the entire
        existing_total = 0
        existing_in_scope = 0
        existing_pages = []
        existing_summary = []
        for idx_all in range(len(doc)):
            w_list = list(doc[idx_all].widgets() or [])
            if w_list:
                existing_pages.append(idx_all + 1)
                existing_total += len(w_list)
                if idx_all in scope_set:
                    existing_in_scope += len(w_list)
                for w in w_list:
                    existing_summary.append({
                        "pageIndex": idx_all,
                        "pageNumber": idx_all + 1,
                        "name": w.field_name or f"Field_{idx_all + 1}",
                        "fieldType": str(getattr(w, "field_type_string", "Text") or "Text").lower(),
                    })

        for p_idx in indices:
            page = doc[p_idx]
            pw, ph = page.rect.width, page.rect.height

            # Existing AcroForm widget rects to avoid duplicating
            existing_widgets = [w.rect for w in (page.widgets() or []) if w.rect]

            # Gather text spans for label inference & emptiness checks
            text_spans = []
            for blk in (page.get_text("dict") or {}).get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    ltxt = "".join(str(sp.get("text") or "") for sp in ln.get("spans", [])).strip()
                    if ltxt and ln.get("bbox"):
                        text_spans.append((fitz.Rect(ln["bbox"]), ltxt))

            def _has_text_inside(r: fitz.Rect) -> bool:
                inner = fitz.Rect(r.x0 + 2, r.y0 + 2, r.x1 - 2, r.y1 - 2)
                if inner.is_empty:
                    return False
                for sr, _ in text_spans:
                    inter = inner & sr
                    if not inter.is_empty and inter.get_area() >= 0.35 * max(1.0, sr.get_area()):
                        return True
                return False

            page_candidates = []  # (rect, ftype)

            # 1. Inspect vector paths (underlines, checkboxes, empty input rectangles)
            for d in (page.get_drawings() or []):
                dr = d.get("rect")
                if not dr or (dr.width < 1.0 and dr.height < 1.0):
                    continue
                if dr.width > pw * 0.92 and dr.height > ph * 0.92:
                    continue
                # Horizontal underline (e.g., Name: __________________)
                if dr.width >= 48.0 and dr.width <= pw * 0.82 and dr.height <= 3.2:
                    # Skip top/bottom page divider rules
                    if dr.y0 < 45.0 or dr.y1 > ph - 40.0:
                        continue
                    f_rect = fitz.Rect(dr.x0, max(4.0, dr.y0 - 16.0), dr.x1, dr.y0 - 0.5)
                    if not _has_text_inside(f_rect):
                        page_candidates.append((f_rect, "text"))
                # Small square checkbox (7..22pt)
                elif 7.0 <= dr.width <= 22.0 and 7.0 <= dr.height <= 22.0 and 0.72 <= (dr.width / max(0.1, dr.height)) <= 1.38:
                    if not _has_text_inside(dr):
                        page_candidates.append((fitz.Rect(dr), "checkbox"))
                # Empty bordered input rectangle
                elif 55.0 <= dr.width <= pw * 0.85 and 14.0 <= dr.height <= 140.0 and d.get("color"):
                    if not _has_text_inside(dr):
                        ftype = "multiline" if dr.height >= 38.0 else "text"
                        page_candidates.append((fitz.Rect(dr) + (1.5, 1.5, -1.5, -1.5), ftype))

            # 2. Also detect underscore text runs (`_______`) in plain-text forms
            for sr, st in text_spans:
                if re.search(r"_{5,}", st):
                    # Place field directly over the underscore stretch
                    m = re.search(r"_{5,}", st)
                    if m:
                        frac0 = m.start() / float(max(1, len(st)))
                        frac1 = m.end() / float(max(1, len(st)))
                        ux0 = sr.x0 + frac0 * sr.width
                        ux1 = sr.x0 + frac1 * sr.width
                        if (ux1 - ux0) >= 35.0:
                            page_candidates.append((fitz.Rect(ux0, sr.y0 - 1.5, ux1, sr.y1 + 1.5), "text"))

            # Deduplicate overlapping candidates & skip existing widgets
            kept = []
            for cand_r, ftype in page_candidates:
                if any((cand_r & ew).get_area() >= 0.35 * max(1.0, cand_r.get_area()) for ew in existing_widgets):
                    continue
                if any((cand_r & kr).get_area() >= 0.45 * min(max(1.0, cand_r.get_area()), max(1.0, kr.get_area())) for kr, _ in kept):
                    continue
                kept.append((cand_r, ftype))

            kept.sort(key=lambda item: (round(item[0].y0 / 12.0), item[0].x0))
            used_names = set()
            for cand_r, ftype in kept[:80]:
                lbl = _nearest_label_for_rect(cand_r, text_spans)
                low_lbl = lbl.lower()
                if ftype != "checkbox" and ("signature" in low_lbl or "signed by" in low_lbl):
                    ftype = "signature"
                elif ftype == "text" and "date" in low_lbl:
                    ftype = "date"
                base_n = _safe_filename(lbl, f"Field_{p_idx + 1}_{fid + 1}")
                uniq = base_n
                c_i = 2
                while uniq.lower() in used_names:
                    uniq = f"{base_n}_{c_i}"
                    c_i += 1
                used_names.add(uniq.lower())
                fid += 1
                detected.append({
                    "id": f"df_{fid}",
                    "pageIndex": p_idx,
                    "pageNumber": p_idx + 1,
                    "name": uniq,
                    "label": lbl or uniq,
                    "fieldType": ftype,
                    "rect": [round(cand_r.x0, 2), round(cand_r.y0, 2), round(cand_r.x1, 2), round(cand_r.y1, 2)],
                })

        return {
            "success": True,
            "fieldsCount": len(detected),
            "fields": detected,
            "existingFieldsTotal": existing_total,
            "existingFieldsInScope": existing_in_scope,
            "existingFieldPages": existing_pages,
            "existingFields": existing_summary,
            "pagesScanned": len(indices),
        }
    finally:
        doc.close()


def commit_detected_form_fields(pdf_bytes: bytes, fields: list, password=None) -> dict:
    if not fields:
        return {"success": False, "error": "No fields selected to add."}
    doc = _open_pdf(pdf_bytes, password)
    try:
        created = 0
        pages_touched = set()
        used_names = set()
        for p in doc:
            for w in (p.widgets() or []):
                if w.field_name:
                    used_names.add(w.field_name.lower())

        for item in fields:
            p_idx = int(item.get("pageIndex", -1))
            rect = item.get("rect")
            if not (0 <= p_idx < len(doc)) or not rect or len(rect) < 4:
                continue
            page = doc[p_idx]
            ftype = str(item.get("fieldType") or "text").lower().strip()
            raw_name = _safe_filename(item.get("name") or f"Field_{created + 1}", f"Field_{created + 1}")
            fname = raw_name
            k = 2
            while fname.lower() in used_names:
                fname = f"{raw_name}_{k}"
                k += 1
            used_names.add(fname.lower())

            w = fitz.Widget()
            w.rect = fitz.Rect(rect)
            w.field_name = fname
            w.border_color = (0.23, 0.51, 0.96)
            w.border_width = 0.8
            w.fill_color = (0.94, 0.97, 1.0)
            w.text_color = (0.06, 0.09, 0.16)
            w.text_fontsize = 10.0

            if ftype == "checkbox":
                w.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
                w.field_value = "Off"
            elif ftype == "signature":
                w.field_type = fitz.PDF_WIDGET_TYPE_SIGNATURE
            else:
                w.field_type = fitz.PDF_WIDGET_TYPE_TEXT
                w.field_value = ""
                if ftype == "multiline":
                    w.field_flags = fitz.PDF_TX_FIELD_IS_MULTILINE
                elif ftype == "date":
                    w.field_label = "YYYY-MM-DD"

            page.add_widget(w)
            created += 1
            pages_touched.add(p_idx)

        out_bytes = _save_pdf_bytes(doc, garbage=1)
        return {
            "success": True,
            "updatedPdfBase64": base64.b64encode(out_bytes).decode("ascii"),
            "fieldsCreated": created,
            "pagesAffected": len(pages_touched),
        }
    finally:
        doc.close()


# Modular HTTP GET / POST Dispatcher (Plugs cleanly into server.py)

def _send_json(handler, status: int, obj: dict):
    body = json.dumps(obj).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _read_json_body(handler, content_length: int, pre_parsed_payload=None) -> dict:
    if pre_parsed_payload is not None:
        return pre_parsed_payload if isinstance(pre_parsed_payload, dict) else {}
    raw = handler.rfile.read(content_length) if content_length > 0 else b"{}"
    return json.loads(raw.decode("utf-8")) if raw else {}


def handle_get_route(handler, clean_path: str) -> bool:
    if clean_path == "/api/ocr/languages":
        _send_json(handler, 200, list_installed_ocr_languages())
        return True
    if clean_path == "/api/office-suite/status":
        _send_json(handler, 200, get_office_suite_capabilities())
        return True
    return False


def handle_post_route(handler, clean_path: str, content_length: int, verified_sid=None, append_action_fn=None, pre_parsed_payload=None) -> bool:
    routes = {
        "/api/split-bookmarks",
        "/api/split-max-size",
        "/api/bates-number",
        "/api/detect-blank-pages",
        "/api/remove-pages",
        "/api/export-pptx",
        "/api/compress/analyze",
        "/api/convert/pdfa",
        "/api/convert/to-pdf",
        "/api/convert/preview",
        "/api/image/replace",
        "/api/image/transform",
        "/api/redact/search-preview",
        "/api/redact/apply-matches",
        "/api/forms/auto-detect",
        "/api/forms/commit-detected",
    }
    if clean_path not in routes:
        return False

    def _audit(action_code: str, detail: str, p_idx: int = 0):
        if append_action_fn and verified_sid:
            try:
                append_action_fn(verified_sid, action_code, detail, p_idx)
            except Exception:
                pass

    try:
        data = _read_json_body(handler, content_length, pre_parsed_payload)
        pw = data.get("password") or None

        def _pdf_bytes() -> bytes:
            b64 = data.get("pdf_base64") or data.get("pdfBase64") or ""
            raw = _decode_b64_payload(b64)
            if not raw:
                raise ValueError("Missing PDF payload (pdf_base64).")
            return raw

        if clean_path == "/api/split-bookmarks":
            res = split_pdf_by_bookmarks(_pdf_bytes(), max_level=data.get("maxLevel", 1), password=pw)
            if res.get("success"):
                _audit("SPLIT_BOOKMARKS", f"Split PDF by bookmarks into {res.get('totalParts')} file(s)")
        elif clean_path == "/api/split-max-size":
            res = split_pdf_by_max_size(_pdf_bytes(), max_mb=data.get("maxMb", 5.0), password=pw)
            if res.get("success"):
                _audit("SPLIT_MAX_SIZE", f"Split PDF by max size ({data.get('maxMb', 5.0)} MB) into {res.get('totalParts')} part(s)")
        elif clean_path == "/api/bates-number":
            res = apply_bates_numbering(
                _pdf_bytes(),
                prefix=data.get("prefix", "CASE-"),
                start_num=data.get("startNum", 1),
                digits=data.get("digits", 6),
                suffix=data.get("suffix", ""),
                position=data.get("position", "bottom-right"),
                font_size=data.get("fontSize", 10.0),
                color_hex=data.get("color", "#1E293B"),
                margin_pt=data.get("marginPt", 24.0),
                page_range=data.get("pageRange", "all"),
                current_page_index=data.get("currentPageIndex", 0),
                password=pw,
            )
            if res.get("success"):
                _audit("BATES_NUMBERING", f"Applied Bates numbers {res.get('startBates')}..{res.get('endBates')} ({res.get('pagesUpdated')} page(s))")
        elif clean_path == "/api/detect-blank-pages":
            res = detect_blank_pages(_pdf_bytes(), sensitivity=data.get("sensitivity", 0.0025), password=pw)
        elif clean_path == "/api/remove-pages":
            res = remove_pages_by_indices(_pdf_bytes(), page_indices=data.get("pageIndices") or [], password=pw)
            if res.get("success"):
                _audit("REMOVE_BLANK_PAGES", f"Removed {res.get('removedCount')} blank page(s); {res.get('remainingPages')} remaining")
        elif clean_path == "/api/export-pptx":
            res = export_pdf_to_pptx(
                _pdf_bytes(),
                mode=data.get("mode", "editable"),
                page_range=data.get("pageRange", "all"),
                current_page_index=data.get("currentPageIndex", 0),
                password=pw,
            )
            if res.get("success"):
                _audit("EXPORT_PPTX", f"Exported {res.get('slidesCount')} slide(s) to PowerPoint (.pptx, {res.get('mode')} mode)")
        elif clean_path == "/api/compress/analyze":
            res = analyze_pdf_size_breakdown(_pdf_bytes(), password=pw)
        elif clean_path == "/api/convert/pdfa":
            res = convert_to_pdfa2b(_pdf_bytes(), password=pw)
            if res.get("success"):
                _audit("CONVERT_PDFA2B", f"Converted {res.get('pagesCount')} page(s) to PDF/A-2b archival format")
        elif clean_path == "/api/convert/to-pdf":
            ex_b64 = data.get("existingPdfBase64") or ""
            ex_bytes = _decode_b64_payload(ex_b64) if ex_b64 else None
            res = convert_files_to_pdf(
                files_list=data.get("files") or [],
                prefer_libreoffice=bool(data.get("preferLibreOffice", True)),
                page_size=data.get("pageSize", "A4"),
                orientation=data.get("orientation", "auto"),
                existing_pdf_bytes=ex_bytes,
                insert_mode=str(data.get("insertMode") or ("current" if ex_bytes else "new")),
                insert_page_number=data.get("insertPageNumber"),
                current_page_index=int(data.get("currentPageIndex", 0) or 0),
                password=pw,
            )
            if res.get("success"):
                if res.get("mergedIntoExisting"):
                    _audit(
                        "CONVERT_OFFICE_TO_PDF",
                        f"Converted & inserted {res.get('convertedPages')} page(s) at Page {int(res.get('insertedAtIndex', 0)) + 1}",
                        int(res.get("insertedAtIndex", 0)),
                    )
                else:
                    _audit("CONVERT_OFFICE_TO_PDF", f"Created PDF ({res.get('totalPages')} pages) from {len(data.get('files') or [])} local file(s)")
        elif clean_path == "/api/convert/preview":
            res = preview_office_file(
                name=str(data.get("name") or "document"),
                b64_data=str(data.get("base64") or ""),
                page_size=data.get("pageSize", "A4"),
                orientation=data.get("orientation", "auto"),
            )
        elif clean_path == "/api/image/replace":
            res = replace_embedded_image(
                _pdf_bytes(),
                page_index=data.get("pageIndex", 0),
                target_rect=data.get("rect") or [0, 0, 100, 100],
                new_image_b64=data.get("newImageBase64") or "",
                fit_mode=data.get("fitMode", "fit"),
                password=pw,
            )
            if res.get("success"):
                _audit("IMAGE_REPLACE", f"Replaced embedded image on Page {int(data.get('pageIndex', 0)) + 1}", int(data.get("pageIndex", 0)))
        elif clean_path == "/api/image/transform":
            res = transform_embedded_image(
                _pdf_bytes(),
                page_index=data.get("pageIndex", 0),
                target_rect=data.get("rect") or [0, 0, 100, 100],
                action=data.get("action") or "",
                crop_norm=data.get("cropNorm"),
                new_rect=data.get("newRect"),
                password=pw,
            )
            if res.get("success"):
                _audit("IMAGE_TRANSFORM", f"Applied image {data.get('action')} on Page {int(data.get('pageIndex', 0)) + 1}", int(data.get("pageIndex", 0)))
        elif clean_path == "/api/redact/search-preview":
            res = search_redact_preview(
                _pdf_bytes(),
                presets=data.get("presets") or [],
                custom_terms=data.get("customTerms") or "",
                case_sensitive=bool(data.get("caseSensitive", False)),
                whole_word=bool(data.get("wholeWord", False)),
                use_regex=bool(data.get("useRegex", False)),
                page_range=data.get("pageRange", "all"),
                current_page_index=data.get("currentPageIndex", 0),
                password=pw,
            )
        elif clean_path == "/api/redact/apply-matches":
            res = apply_redact_matches(
                _pdf_bytes(),
                match_items=data.get("matches") or [],
                overlay_text=data.get("overlayText", "[REDACTED]"),
                fill_hex=data.get("fillColor", "#000000"),
                password=pw,
            )
            if res.get("success"):
                cats = ", ".join(f"{k}({v})" for k, v in (res.get("byCategory") or {}).items())
                _audit("PII_AUTO_REDACT", f"Permanently redacted {res.get('redactedCount')} item(s) across {res.get('pagesAffected')} page(s): {cats}")
        elif clean_path == "/api/forms/auto-detect":
            res = auto_detect_form_fields(
                _pdf_bytes(),
                page_range=data.get("pageRange", "current"),
                current_page_index=data.get("currentPageIndex", 0),
                password=pw,
            )
        elif clean_path == "/api/forms/commit-detected":
            res = commit_detected_form_fields(
                _pdf_bytes(),
                fields=data.get("fields") or [],
                password=pw,
            )
            if res.get("success"):
                _audit("FORMS_AUTO_DETECT_COMMIT", f"Created {res.get('fieldsCreated')} AcroForm field(s) across {res.get('pagesAffected')} page(s)")
        else:
            return False

        if not res.get("success"):
            _record_office_failure(handler, _audit, clean_path, res.get("error") or "Operation failed", code="OFFICE_ACTION_FAILED")
        _send_json(handler, 200 if res.get("success") else 400, res)
        return True
    except Exception as exc:
        _record_office_failure(handler, _audit, clean_path, str(exc), code="OFFICE_API_ERR")
        _send_json(handler, 500, {"success": False, "error": str(exc)})
        return True
