"""
PDF Master Editor Pro — Enterprise Print Preparation & Printer Discovery Engine
================================================================================
Provides:
  - /api/print/printers : Safe OS printer discovery (Windows PowerShell / Linux CUPS)
                          identifying installed printers & the default printer.
  - /api/print/prepare  : Pure-CPU PyMuPDF print imposition engine supporting:
                          All / Custom pages, Portrait / Landscape / Auto layout,
                          Paper sizes (A4, Letter, Legal, A3, A5, Original),
                          Pages per sheet (1, 2, 4, 6, 9 N-up), Margins (Default,
                          None, Minimum, Custom mm), Scale (Fit, Actual, Custom %),
                          Headers & Footers, Background Graphics toggle, and
                          Selection-Only crop printing.
"""

import base64
import datetime
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import tempfile

import pymupdf as fitz  # PyMuPDF

LOGGER = logging.getLogger("pdfeditor.print_engine")

PRINT_ROUTES = {
    '/api/print/printers',
    '/api/print/prepare',
}

PAPER_SIZES_PT = {
    'a4': (595.28, 841.89),
    'letter': (612.0, 792.0),
    'legal': (612.0, 1008.0),
    'a3': (841.89, 1190.55),
    'a5': (419.53, 595.28),
}


def _discover_installed_printers():
    """
    Safely enumerates installed local/host printers and detects the default printer.
    Never invokes shell=True and fails gracefully if no print spooler is installed.
    """
    printers = []
    default_name = ""
    sys_name = platform.system().lower()

    try:
        if sys_name == 'windows':
            ps_exe = shutil.which('powershell') or shutil.which('pwsh')
            if ps_exe:
                cmd = [
                    ps_exe, '-NoProfile', '-NonInteractive', '-Command',
                    'Get-CimInstance Win32_Printer | Select-Object Name,Default,PrinterStatus | ConvertTo-Json -Compress'
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=4.5, check=False)
                raw = (proc.stdout or '').strip()
                if raw:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        parsed = [parsed]
                    if isinstance(parsed, list):
                        for item in parsed:
                            nm = str(item.get('Name') or '').strip()
                            if not nm:
                                continue
                            is_def = bool(item.get('Default'))
                            if is_def and not default_name:
                                default_name = nm
                            printers.append({
                                'name': nm,
                                'isDefault': is_def,
                                'kind': 'os_printer',
                                'status': 'Ready',
                            })
        else:
            lpstat = shutil.which('lpstat')
            if lpstat:
                p_def = subprocess.run([lpstat, '-d'], capture_output=True, text=True, timeout=3.0, check=False)
                def_out = (p_def.stdout or '').strip()
                if ':' in def_out:
                    cand_def = def_out.split(':', 1)[1].strip()
                    if cand_def:
                        default_name = cand_def

                p_all = subprocess.run([lpstat, '-p'], capture_output=True, text=True, timeout=3.0, check=False)
                for line in (p_all.stdout or '').splitlines():
                    parts = line.strip().split(None, 2)
                    if len(parts) >= 2 and parts[0].lower() == 'printer':
                        nm = parts[1].strip()
                        st = (parts[2].strip()[:48] if len(parts) >= 3 else '') or 'Ready'
                        printers.append({
                            'name': nm,
                            'isDefault': (nm == default_name),
                            'kind': 'os_printer',
                            'status': st,
                        })
    except Exception as exc:
        LOGGER.debug("Printer discovery fallback: %s", exc)

    # Sort default printer first
    printers.sort(key=lambda x: (0 if x.get('isDefault') else 1, str(x.get('name') or '').lower()))
    return {
        'success': True,
        'platform': platform.system(),
        'defaultPrinter': default_name,
        'printers': printers,
        'canDirectPrint': len(printers) > 0,
    }


_SCRIPT_TAG_RE = re.compile(r'<[ \t]{0,4}/?[ \t]{0,4}(?:script|iframe|object|embed|svg)\b|javascript[ \t]{0,4}:|vbscript[ \t]{0,4}:|\bon[a-z]{2,20}[ \t]{0,4}=', re.I)


def _sanitize_print_text(raw, max_len: int = 120) -> str:
    txt = str(raw or '').strip()
    if _SCRIPT_TAG_RE.search(txt):
        raise ValueError("Unsafe HTML/script content is not allowed in print fields.")
    txt = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', txt)[:1024]
    txt = re.sub(r'<[^<>]{1,120}>', '', txt)
    return txt[:max_len]


def _validate_custom_page_range_strict(range_str: str, total_pages: int):
    s = str(range_str or '').strip()
    if not s:
        raise ValueError("Custom page range is required.")
    if len(s) > 120:
        raise ValueError("Custom page range exceeds maximum length of 120 characters.")
    if s.lower() == 'all':
        return list(range(max(0, int(total_pages or 0))))
    if re.search(r'[^0-9,\s;-]', s):
        raise ValueError("Custom page range may contain only 'All', numbers, commas, and hyphens.")
    out = []
    seen = set()
    for part in re.split(r'[,\s;]+', s):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            halves = part.split('-', 1)
            if not (halves[0].isdigit() and halves[1].isdigit()):
                raise ValueError(f"Invalid range token '{part}'.")
            a, b = int(halves[0]), int(halves[1])
            if a < 1 or b < 1 or a > total_pages or b > total_pages:
                raise ValueError(f"Page range '{part}' is out of bounds (1-{total_pages}).")
            step = 1 if a <= b else -1
            for pg in range(a, b + step, step):
                if (pg - 1) not in seen:
                    seen.add(pg - 1)
                    out.append(pg - 1)
        elif part.isdigit():
            pg = int(part)
            if pg < 1 or pg > total_pages:
                raise ValueError(f"Page {pg} is out of bounds (1-{total_pages}).")
            if (pg - 1) not in seen:
                seen.add(pg - 1)
                out.append(pg - 1)
        else:
            raise ValueError(f"Invalid page token '{part}'.")
    if not out:
        raise ValueError("No valid pages matched your custom page range.")
    return out


def _parse_print_page_range(range_str, total_pages: int, current_page: int = 0):
    if total_pages <= 0:
        return []
    s = str(range_str or 'all').strip().lower()
    if not s or s == 'all':
        return list(range(total_pages))
    if s == 'current':
        idx = max(0, min(total_pages - 1, int(current_page or 0)))
        return [idx]
    if s == 'odd':
        return [i for i in range(total_pages) if (i + 1) % 2 == 1]
    if s == 'even':
        return [i for i in range(total_pages) if (i + 1) % 2 == 0]

    out = []
    seen = set()
    for part in re.split(r'[,\s;]+', s):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            halves = part.split('-', 1)
            if halves[0].isdigit() and halves[1].isdigit():
                a, b = int(halves[0]), int(halves[1])
                step = 1 if a <= b else -1
                for pg in range(a, b + step, step):
                    if 1 <= pg <= total_pages and (pg - 1) not in seen:
                        seen.add(pg - 1)
                        out.append(pg - 1)
        elif part.isdigit():
            pg = int(part)
            if 1 <= pg <= total_pages and (pg - 1) not in seen:
                seen.add(pg - 1)
                out.append(pg - 1)
    return out


def _nup_grid(pages_per_sheet: int):
    mapping = {
        1: (1, 1),
        2: (2, 1),
        4: (2, 2),
        6: (3, 2),
        9: (3, 3),
    }
    return mapping.get(int(pages_per_sheet or 1), (1, 1))


def prepare_print_pdf(pdf_bytes: bytes, opts: dict, password=None):
    """
    Constructs a print-ready PDF matching every requested setting:
    pages, paper size, orientation, pages-per-sheet (N-up), margins, scale,
    headers/footers, background graphics toggle, and selection-only crop.
    """
    if not pdf_bytes:
        return {'success': False, 'error': 'No PDF document bytes provided.'}

    src = fitz.open(stream=pdf_bytes, filetype='pdf')
    if src.is_encrypted and password:
        src.authenticate(str(password))

    out_doc = None
    cleaned_src = None
    try:
        total_src = len(src)
        if total_src == 0:
            return {'success': False, 'error': 'PDF has no pages to print.'}

        pages_mode = str(opts.get('pagesMode') or 'all').strip().lower()
        custom_range = str(opts.get('customPages') or '').strip()
        current_page = int(opts.get('currentPage', 0) or 0)
        selection_only = bool(opts.get('selectionOnly', False))
        selection_rect = opts.get('selectionRect')  # [x0, y0, x1, y1]
        selection_page = int(opts.get('selectionPageIndex', current_page) or 0)

        if selection_only and isinstance(selection_rect, (list, tuple)) and len(selection_rect) == 4:
            indices = [max(0, min(total_src - 1, selection_page))]
        elif pages_mode == 'current':
            indices = _parse_print_page_range('current', total_src, current_page)
        elif pages_mode == 'odd':
            indices = _parse_print_page_range('odd', total_src, current_page)
        elif pages_mode == 'even':
            indices = _parse_print_page_range('even', total_src, current_page)
        elif pages_mode == 'custom':
            try:
                indices = _validate_custom_page_range_strict(custom_range, total_src)
            except ValueError as ve:
                return {'success': False, 'error': str(ve)}
        else:
            indices = list(range(total_src))

        if not indices:
            return {'success': False, 'error': 'No valid pages matched your custom page range.'}

        paper_key = str(opts.get('paperSize') or 'a4').strip().lower()
        layout = str(opts.get('layout') or 'auto').strip().lower()  # auto | portrait | landscape
        try:
            pages_per_sheet = int(opts.get('pagesPerSheet', 1) or 1)
        except (TypeError, ValueError):
            return {'success': False, 'error': 'Pages per sheet must be a valid integer.'}
        if pages_per_sheet not in (1, 2, 4, 6, 9):
            pages_per_sheet = 1

        try:
            copies_val = int(opts.get('copies', 1) or 1)
        except (TypeError, ValueError):
            return {'success': False, 'error': 'Copies must be a whole number between 1 and 50.'}
        if copies_val < 1 or copies_val > 50:
            return {'success': False, 'error': 'Copies must be between 1 and 50.'}

        margin_mode = str(opts.get('margins') or 'default').strip().lower()
        if margin_mode == 'none':
            m_pt = 0.0
        elif margin_mode == 'minimum':
            m_pt = 14.0
        elif margin_mode == 'custom':
            try:
                m_mm = float(opts.get('customMarginMm', 12.0))
            except (TypeError, ValueError):
                return {'success': False, 'error': 'Custom margin must be a valid number (0 - 60 mm).'}
            if m_mm < 0.0 or m_mm > 60.0:
                return {'success': False, 'error': 'Custom margin must be between 0 and 60 mm.'}
            m_pt = m_mm * 72.0 / 25.4
        else:
            m_pt = 28.0 if pages_per_sheet > 1 or bool(opts.get('headersFooters', False)) else 18.0

        scale_mode = str(opts.get('scaleMode') or 'fit').strip().lower()  # fit | actual | custom
        if scale_mode == 'custom':
            try:
                raw_scale = float(opts.get('scalePercent', 100.0))
            except (TypeError, ValueError):
                return {'success': False, 'error': 'Custom scale must be a valid number (25 - 200%).'}
            if raw_scale < 25.0 or raw_scale > 200.0:
                return {'success': False, 'error': 'Custom scale must be between 25% and 200%.'}
            scale_pct = raw_scale / 100.0
        else:
            scale_pct = 1.0
        show_hf = bool(opts.get('headersFooters', False))
        hf_mode = str(opts.get('hfMode') or 'default').strip().lower()
        try:
            custom_header = _sanitize_print_text(opts.get('customHeader') or '', 120) if hf_mode == 'custom' else ''
            custom_footer = _sanitize_print_text(opts.get('customFooter') or '', 120) if hf_mode == 'custom' else ''
            filename = _sanitize_print_text(opts.get('filename') or 'document.pdf', 80) or 'document.pdf'
        except ValueError as ve_txt:
            return {'success': False, 'error': str(ve_txt)}
        include_bg = bool(opts.get('backgroundGraphics', True))

        # Optionally strip non-text raster background graphics/fills for
        work_src = src
        if not include_bg:
            cleaned_src = fitz.open()
            for idx in indices:
                cleaned_src.insert_pdf(src, from_page=idx, to_page=idx)
            keep_txt = getattr(fitz, 'PDF_REDACT_TEXT_NONE', 1)
            rm_gfx = getattr(fitz, 'PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED', 2)
            for cpg in cleaned_src:
                try:
                    cpg.add_redact_annot(cpg.rect, fill=None)
                    cpg.apply_redactions(
                        images=fitz.PDF_REDACT_IMAGE_REMOVE,
                        graphics=rm_gfx,
                        text=keep_txt,
                    )
                except Exception:
                    pass
            work_src = cleaned_src
            work_indices = list(range(len(cleaned_src)))
        else:
            work_indices = indices

        out_doc = fitz.open()
        cols, rows = _nup_grid(pages_per_sheet)
        hf_band = 20.0 if show_hf else 0.0
        date_str = datetime.datetime.now().strftime('%d %b %Y')

        sheet_chunks = [
            work_indices[i:i + pages_per_sheet]
            for i in range(0, len(work_indices), pages_per_sheet)
        ]
        total_sheets = len(sheet_chunks)

        for sh_idx, chunk in enumerate(sheet_chunks):
            first_pg = work_src[chunk[0]]
            src_r0 = first_pg.rect
            if paper_key in PAPER_SIZES_PT:
                sw, sh = PAPER_SIZES_PT[paper_key]
            else:
                sw, sh = float(src_r0.width), float(src_r0.height)

            if layout == 'landscape':
                if sh > sw:
                    sw, sh = sh, sw
            elif layout == 'portrait':
                if sw > sh:
                    sw, sh = sh, sw
            else:
                # Auto orientation: landscape for 2-up / 6-up or naturally landscape pages
                if pages_per_sheet in (2, 6):
                    if sh > sw:
                        sw, sh = sh, sw
                elif src_r0.width > src_r0.height and sh > sw:
                    sw, sh = sh, sw

            out_pg = out_doc.new_page(width=sw, height=sh)
            usable_x0 = m_pt
            usable_y0 = m_pt + hf_band
            usable_x1 = max(usable_x0 + 40.0, sw - m_pt)
            usable_y1 = max(usable_y0 + 40.0, sh - m_pt - hf_band)
            usable_w = usable_x1 - usable_x0
            usable_h = usable_y1 - usable_y0

            gutter = 10.0 if pages_per_sheet > 1 else 0.0
            cell_w = max(20.0, (usable_w - gutter * (cols - 1)) / cols)
            cell_h = max(20.0, (usable_h - gutter * (rows - 1)) / rows)

            for slot_i, p_i in enumerate(chunk):
                spg = work_src[p_i]
                clip_r = spg.rect
                if selection_only and isinstance(selection_rect, (list, tuple)) and len(selection_rect) == 4:
                    sr = fitz.Rect(
                        float(selection_rect[0]),
                        float(selection_rect[1]),
                        float(selection_rect[2]),
                        float(selection_rect[3]),
                    ) & spg.rect
                    if not sr.is_empty and sr.width >= 4 and sr.height >= 4:
                        clip_r = sr

                r_idx = slot_i // cols
                c_idx = slot_i % cols
                cx0 = usable_x0 + c_idx * (cell_w + gutter)
                cy0 = usable_y0 + r_idx * (cell_h + gutter)

                fit_scale = min(cell_w / max(1.0, clip_r.width), cell_h / max(1.0, clip_r.height))
                if scale_mode == 'actual':
                    eff_scale = min(1.0, fit_scale) if pages_per_sheet > 1 else 1.0
                elif scale_mode == 'custom':
                    eff_scale = fit_scale * scale_pct if pages_per_sheet > 1 else scale_pct
                else:
                    eff_scale = fit_scale

                draw_w = clip_r.width * eff_scale
                draw_h = clip_r.height * eff_scale
                dx0 = cx0 + (cell_w - draw_w) * 0.5
                dy0 = cy0 + (cell_h - draw_h) * 0.5
                target_r = fitz.Rect(dx0, dy0, dx0 + draw_w, dy0 + draw_h)

                out_pg.show_pdf_page(target_r, work_src, p_i, clip=clip_r, keep_proportion=True)
                if pages_per_sheet > 1:
                    out_pg.draw_rect(target_r, color=(0.82, 0.85, 0.90), width=0.5)

            if show_hf:
                hf_col = (0.35, 0.40, 0.48)
                top_y = max(12.0, m_pt + 11.0)
                bot_y = min(sh - 8.0, sh - m_pt - 5.0)
                unit_lbl = "Sheet" if pages_per_sheet > 1 else "Page"
                def _expand_hf(tpl: str) -> str:
                    s = re.sub(r'\{filename\}', filename[:64], tpl, flags=re.I)
                    s = re.sub(r'\{date\}', date_str, s, flags=re.I)
                    s = re.sub(r'\{page\}|\{sheet\}', str(sh_idx + 1), s, flags=re.I)
                    s = re.sub(r'\{total\}', str(total_sheets), s, flags=re.I)
                    s = re.sub(r'\{unit\}', unit_lbl, s, flags=re.I)
                    return s[:120]
                if custom_header:
                    out_pg.insert_text(fitz.Point(usable_x0, top_y), _expand_hf(custom_header), fontsize=8.5, fontname='helv', color=hf_col)
                else:
                    out_pg.insert_text(fitz.Point(usable_x0, top_y), filename[:64], fontsize=8.5, fontname='helv', color=hf_col)
                    out_pg.insert_text(fitz.Point(max(usable_x0 + 80.0, usable_x1 - 65.0), top_y), date_str, fontsize=8.5, fontname='helv', color=hf_col)
                pg_txt = _expand_hf(custom_footer) if custom_footer else f"{unit_lbl} {sh_idx + 1} of {total_sheets}"
                est_w = min(usable_w, len(pg_txt) * 4.4)
                out_pg.insert_text(fitz.Point(max(usable_x0, (sw - est_w) * 0.5), bot_y), pg_txt, fontsize=8.5, fontname='helv', color=hf_col)

        out_bytes = out_doc.tobytes(garbage=2, deflate=True)

        # Optional safe direct OS spooling if user specifically chose a
        direct_sent = False
        direct_note = ""
        printer_name = str(opts.get('printerName') or '').strip()
        if bool(opts.get('directPrint', False)) and printer_name and printer_name != '__browser__':
            avail = _discover_installed_printers().get('printers', [])
            valid_map = {p['name']: p['name'] for p in avail if isinstance(p, dict) and p.get('name')}
            trusted_printer = valid_map.get(printer_name)
            if trusted_printer:
                direct_sent, direct_note = _dispatch_to_os_printer(out_bytes, trusted_printer, int(opts.get('copies', 1) or 1))
            else:
                direct_note = f"Printer '{printer_name}' not found on host; falling back to browser print dialog."

        return {
            'success': True,
            'pdfBase64': base64.b64encode(out_bytes).decode('ascii'),
            'selectedPageCount': len(indices),
            'sheetCount': total_sheets,
            'pagesPrinted': [i + 1 for i in indices],
            'directPrinted': direct_sent,
            'directNote': direct_note,
        }
    finally:
        if out_doc is not None:
            out_doc.close()
        if cleaned_src is not None:
            cleaned_src.close()
        src.close()


def _dispatch_to_os_printer(pdf_bytes: bytes, printer_name: str, copies: int = 1):
    """
    Sends a prepared PDF directly to a validated OS printer (CUPS lp on Linux/macOS).
    On Windows (where PDF raw spooling depends on local handler), returns False so the
    browser prints the exact prepared PDF cleanly through the native print preview.
    """
    copies = max(1, min(50, int(copies or 1)))
    sys_name = platform.system().lower()
    if sys_name == 'windows':
        return False, "Prepared print-ready PDF for Windows native Print Dialog."

    lp_exe = shutil.which('lp')
    if not lp_exe:
        return False, "CUPS 'lp' not installed; opening browser print dialog."

    avail = _discover_installed_printers().get('printers', [])
    trusted_printer = next((p['name'] for p in avail if isinstance(p, dict) and p.get('name') == printer_name), None)
    if not trusted_printer:
        return False, "Requested printer is not installed on host; opening browser print dialog."

    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix='pdfed_print_', suffix='.pdf')
        with os.fdopen(fd, 'wb') as fh:
            fh.write(pdf_bytes)
        cmd = [lp_exe, '-d', trusted_printer, '-n', str(copies), '--', tmp_path]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=12.0, check=False)
        if proc.returncode == 0:
            return True, f"Sent {copies} copy/copies directly to printer '{trusted_printer}'."
        err_msg = (proc.stderr or proc.stdout or 'spooler rejected job').strip()[:160]
        return False, f"Direct print fallback ({err_msg}); opening browser print dialog."
    except Exception as exc:
        return False, f"Direct print fallback ({exc}); opening browser print dialog."
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def handle_post_route(handler, content_length=0, verified_sid=None, append_action_fn=None, pre_parsed_payload=None):
    """Dispatches /api/print/* routes from server.py."""
    clean_path = (handler.path or '').split('?', 1)[0]
    if clean_path not in PRINT_ROUTES:
        return False

    try:
        if isinstance(pre_parsed_payload, dict):
            payload = pre_parsed_payload
        else:
            raw_body = handler.rfile.read(content_length) if content_length and content_length > 0 else b'{}'
            payload = json.loads(raw_body.decode('utf-8')) if raw_body else {}

        if clean_path == '/api/print/printers':
            res = _discover_installed_printers()
        elif clean_path == '/api/print/prepare':
            raw_b64 = str(payload.get('pdf_base64') or payload.get('pdfBase64') or '')
            if ',' in raw_b64:
                raw_b64 = raw_b64.split(',', 1)[1]
            pdf_bytes = base64.b64decode(raw_b64) if raw_b64 else b''
            res = prepare_print_pdf(pdf_bytes, payload, password=payload.get('password'))
            if res.get('success') and callable(append_action_fn) and verified_sid:
                try:
                    append_action_fn(
                        verified_sid,
                        'DOCUMENT_PRINT',
                        f"Prepared print job ({res.get('selectedPageCount', 0)} page(s), {res.get('sheetCount', 0)} sheet(s))",
                        page_index=int(payload.get('currentPage', 0) or 0),
                        source='server_print',
                    )
                except Exception:
                    pass
        else:
            res = {'success': False, 'error': 'Unknown print route'}

        status_code = 200 if res.get('success') else 400
        handler.send_response(status_code)
        handler.send_header('Content-Type', 'application/json; charset=utf-8')
        handler.end_headers()
        handler.wfile.write(json.dumps(res).encode('utf-8'))
        return True
    except Exception as exc:
        safe_path = str(clean_path).replace('\r', '').replace('\n', '')[:120]
        safe_exc = str(exc).replace('\r', ' ').replace('\n', ' ')[:240]
        LOGGER.error("Print route failed (%s): %s", safe_path, safe_exc)
        handler.send_response(500)
        handler.send_header('Content-Type', 'application/json; charset=utf-8')
        handler.end_headers()
        handler.wfile.write(json.dumps({'success': False, 'error': str(exc)}).encode('utf-8'))
        return True
