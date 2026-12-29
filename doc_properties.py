#!/usr/bin/env python3
"""
ISO 32000-1 / ISO 16684-1 Forensic Document Properties Inspector (/api/document-properties).

Extracts complete, authoritative metadata across all 4 Document Properties tabs directly
from the live PDF (streaming disk store or uploaded bytes):
  1. General Data (core Info metadata, LastModifiedBy, PDF version, file size, linearized, tagged)
  2. Engineering & Design (Media/Crop/Bleed/Trim boxes, resolved embedded fonts, color spaces, ICC, non-ghost images, vector paths, geospatial)
  3. Compliance & Legal (real encryption + permissions bitmask, AcroForm widgets, cryptographic /Sig verification via pyHanko, TOC, hyperlinks)
  4. Changes & History (Creation/Mod timestamps, timezone offsets, %%EOF incremental revisions, ISO XMP xmpMM:History + active session edits)
"""

import base64
import datetime
import json
import os
import re

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf


def _format_pdf_date_display(date_str: str) -> tuple:
    """Parses PDF date D:YYYYMMDDHHmmSS+HH'MM' or ISO-8601 into (human_str, tz_label)."""
    if not date_str:
        return ('Not Recorded', '')
    s = str(date_str).strip()
    m_iso = re.match(r'^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(Z|[+\-]\d{2}:?\d{2})?', s)
    if m_iso:
        y, mo, d, h, mi = m_iso.group(1), m_iso.group(2), m_iso.group(3), m_iso.group(4), m_iso.group(5)
        se = m_iso.group(6) or '00'
        tz = m_iso.group(7) or ''
        if tz == 'Z':
            tz_lbl = 'UTC+00:00'
        elif tz:
            tz_clean = tz if ':' in tz else f"{tz[:3]}:{tz[3:]}"
            tz_lbl = f"UTC{tz_clean}"
        else:
            tz_lbl = ''
        return (f"{y}-{mo}-{d} {h}:{mi}:{se}" + (f" ({tz_lbl})" if tz_lbl else ''), tz_lbl)

    clean = re.sub(r'^D:', '', s)
    m = re.match(r"^(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([+\-Z])?(\d{2})?'?(\d{2})?'?", clean)
    if not m:
        return (s, '')
    y = m.group(1)
    mo = m.group(2) or '01'
    d = m.group(3) or '01'
    h = m.group(4) or '00'
    mi = m.group(5) or '00'
    se = m.group(6) or '00'
    tzs = m.group(7) or ''
    tzh = m.group(8) or '00'
    tzm = m.group(9) or '00'
    if tzs == 'Z':
        tz_lbl = 'UTC+00:00'
    elif tzs in ('+', '-'):
        tz_lbl = f"UTC{tzs}{tzh}:{tzm}"
    else:
        tz_lbl = ''
    return (f"{y}-{mo}-{d} {h}:{mi}:{se}" + (f" ({tz_lbl})" if tz_lbl else ''), tz_lbl)


def _detect_paper_size_label(w_pt: float, h_pt: float) -> str:
    a, b = min(w_pt, h_pt), max(w_pt, h_pt)
    presets = [
        ('A4', 595.28, 841.89),
        ('US Letter', 612.0, 792.0),
        ('US Legal', 612.0, 1008.0),
        ('A3', 841.89, 1190.55),
        ('A5', 419.53, 595.28),
        ('B5', 498.9, 708.66),
        ('Tabloid', 792.0, 1224.0),
    ]
    for name, pw, ph in presets:
        if abs(a - pw) <= 4.5 and abs(b - ph) <= 4.5:
            return name
    return 'Custom'


def _format_box_dims(rect) -> str:
    w_pt = float(rect.width)
    h_pt = float(rect.height)
    w_in = w_pt / 72.0
    h_in = h_pt / 72.0
    w_mm = w_pt * 0.352778
    h_mm = h_pt * 0.352778
    return f"{w_pt:.1f} × {h_pt:.1f} pt ({w_in:.2f} × {h_in:.2f} in / {w_mm:.1f} × {h_mm:.1f} mm)"


def _format_bytes_human(n_bytes: int) -> str:
    if n_bytes >= 1024 * 1024:
        return f"{n_bytes / (1024 * 1024):.2f} MB ({n_bytes:,} bytes)"
    if n_bytes >= 1024:
        return f"{n_bytes / 1024:.1f} KB ({n_bytes:,} bytes)"
    return f"{n_bytes:,} bytes"


def inspect_document_properties_full(
    pdf_bytes: bytes = None,
    pdf_path: str = None,
    page_index: int = 0,
    password: str = None,
    session_history: list = None,
    streaming_manifest: dict = None,
    hooks: dict = None,
) -> dict:
    hooks = hooks or {}
    build_font_map_fn = hooks.get('build_page_font_alias_map')
    is_synth_font_fn = hooks.get('is_synthetic_pdf_font_name', lambda _s: False)
    is_ghost_img_fn = hooks.get('is_ghost_deleted_image', lambda im: int(im.get('width', 0) or 0) <= 2 and int(im.get('height', 0) or 0) <= 2)
    parse_xmp_fn = hooks.get('parse_xmp_metadata')
    verify_sigs_fn = hooks.get('verify_pdf_signatures')

    if pdf_bytes is None and pdf_path and os.path.isfile(pdf_path):
        with open(pdf_path, 'rb') as fp:
            pdf_bytes = fp.read()
    if not pdf_bytes:
        raise ValueError("No PDF document bytes available for property inspection.")

    total_bytes = len(pdf_bytes)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        is_enc = bool(doc.is_encrypted)
        if is_enc and password:
            doc.authenticate(password)
        elif is_enc:
            try:
                doc.authenticate('')
            except Exception:
                pass

        total_pages = len(doc)
        active_idx = max(0, min(max(0, total_pages - 1), int(page_index or 0)))

        # 1. Raw binary forensic checks (Header version, Linearized, %%EOF revisions, startxref)
        head_2k = pdf_bytes[:2048].decode('latin1', errors='ignore')
        m_ver = re.search(r'%PDF-(\d+\.\d+)', head_2k[:64])
        pdf_version = f"PDF {m_ver.group(1)}" if m_ver else str((doc.metadata or {}).get('format') or 'PDF 1.7')
        is_linearized = ('/Linearized' in head_2k)

        revisions = []
        last_end = 0
        for m_eof in re.finditer(rb'%%EOF', pdf_bytes):
            end_pos = m_eof.end()
            while end_pos < total_bytes and pdf_bytes[end_pos] in (0x0D, 0x0A, 0x20):
                end_pos += 1
            rev_num = len(revisions) + 1
            delta = end_pos - last_end
            revisions.append({
                'index': rev_num,
                'endOffset': end_pos,
                'sizeBytes': end_pos,
                'sizeFormatted': f"{end_pos / (1024*1024):.2f} MB" if end_pos >= 1024*1024 else f"{end_pos / 1024:.1f} KB",
                'deltaBytes': delta,
                'deltaFormatted': f"{delta / (1024*1024):.2f} MB" if delta >= 1024*1024 else f"{delta / 1024:.1f} KB",
                'isOriginal': rev_num == 1,
                'label': 'Original Base Document' if rev_num == 1 else f'Incremental Update Revision #{rev_num - 1}',
            })
            last_end = end_pos

        eof_count = len(revisions) if revisions else 1
        startxref_count = len(re.findall(rb'startxref', pdf_bytes))

        # 2. PDF Info Dictionary + Custom /LastModifiedBy + ISO 16684-1 XMP Metadata
        meta = dict(doc.metadata or {})
        raw_xmp = ''
        try:
            raw_xmp = doc.get_xml_metadata() or ''
        except Exception:
            raw_xmp = ''

        if callable(parse_xmp_fn):
            xmp_parsed = parse_xmp_fn(raw_xmp)
        else:
            xmp_parsed = {
                'documentId': '', 'originalDocumentId': '', 'instanceId': '', 'createDate': '',
                'modifyDate': '', 'metadataDate': '', 'creatorTool': '', 'producer': '',
                'lastModifiedBy': '', 'standards': [], 'history': [],
            }

        info_last_mod_by = ''
        try:
            info_ref = doc.xref_get_key(-1, 'Info')
            if info_ref and info_ref[0] == 'xref':
                info_xref = int(str(info_ref[1]).split()[0])
                lmb_k = doc.xref_get_key(info_xref, 'LastModifiedBy')
                if lmb_k and lmb_k[0] in ('string', 'utf8') and lmb_k[1]:
                    info_last_mod_by = str(lmb_k[1]).strip()
        except Exception:
            info_last_mod_by = ''

        if not info_last_mod_by:
            info_last_mod_by = xmp_parsed.get('lastModifiedBy') or ''
        if not info_last_mod_by and xmp_parsed.get('history'):
            for _ev in reversed(xmp_parsed['history']):
                _p_str = str(_ev.get('parameters') or '')
                _low_p = _p_str.lower()
                _mb_pos = _low_p.rfind('modified by:')
                if _mb_pos >= 0:
                    _cand = _p_str[_mb_pos + len('modified by:'):].strip()
                    if _cand and '|' not in _cand:
                        info_last_mod_by = _cand
                        break

        is_tagged = False
        try:
            cat_xref = doc.pdf_catalog()
            if cat_xref > 0:
                cat_obj = doc.xref_object(cat_xref) or ''
                if '/StructTreeRoot' in cat_obj or ('/MarkInfo' in cat_obj and '/Marked true' in cat_obj):
                    is_tagged = True
        except Exception:
            is_tagged = False

        # 3. Tab 2: Engineering & Design
        media_box_str = 'N/A'
        crop_box_str = 'N/A'
        bleed_box_str = 'Not Defined (Uses MediaBox)'
        aspect_ratio_str = 'N/A'
        if total_pages > 0:
            ap = doc[active_idx]
            mb = ap.mediabox
            cb = ap.cropbox
            paper_lbl = _detect_paper_size_label(mb.width, mb.height)
            media_box_str = f"{_format_box_dims(mb)} [{paper_lbl}]"
            same_crop = (abs(cb.x0 - mb.x0) < 0.5 and abs(cb.y0 - mb.y0) < 0.5 and abs(cb.x1 - mb.x1) < 0.5 and abs(cb.y1 - mb.y1) < 0.5)
            crop_box_str = f"{_format_box_dims(cb)}" + (" (Same as MediaBox)" if same_crop else " (Cropped)")

            bleed_parts = []
            try:
                pg_obj_str = doc.xref_object(ap.xref) or ''
                if '/BleedBox' in pg_obj_str:
                    m_bb = re.search(r'/BleedBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]', pg_obj_str)
                    if m_bb:
                        br = pymupdf.Rect([float(m_bb.group(i)) for i in range(1, 5)])
                        bleed_parts.append(f"Bleed: {br.width:.1f} × {br.height:.1f} pt")
                if '/TrimBox' in pg_obj_str:
                    m_tb = re.search(r'/TrimBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]', pg_obj_str)
                    if m_tb:
                        tr = pymupdf.Rect([float(m_tb.group(i)) for i in range(1, 5)])
                        bleed_parts.append(f"Trim: {tr.width:.1f} × {tr.height:.1f} pt")
            except Exception:
                pass
            if bleed_parts:
                bleed_box_str = ' | '.join(bleed_parts)

            eff_r = ap.rect
            rot_deg = int((ap.rotation or 0) % 360)
            orient = 'Landscape' if eff_r.width > eff_r.height else ('Portrait' if eff_r.height > eff_r.width else 'Square')
            aspect_ratio_str = f"{orient} ({eff_r.width / max(1.0, eff_r.height):.2f} : 1)" + (f" • Rotated {rot_deg}°" if rot_deg else '')

        font_map = {}
        color_spaces_set = set()
        icc_profile_refs = set()
        unique_img_xrefs = set()
        total_img_placements = 0
        active_page_vectors = 0
        total_vectors = 0
        has_geospatial = False
        form_field_count = 0
        form_types_set = set()
        total_links = 0

        font_scan_limit = min(total_pages, 60)
        vector_scan_limit = min(total_pages, 50)
        widget_type_names = {
            getattr(pymupdf, 'PDF_WIDGET_TYPE_TEXT', 7): 'Text Fields',
            getattr(pymupdf, 'PDF_WIDGET_TYPE_CHECKBOX', 2): 'Checkboxes',
            getattr(pymupdf, 'PDF_WIDGET_TYPE_RADIOBUTTON', 5): 'Radio Buttons',
            getattr(pymupdf, 'PDF_WIDGET_TYPE_COMBOBOX', 3): 'Dropdowns',
            getattr(pymupdf, 'PDF_WIDGET_TYPE_LISTBOX', 4): 'List Boxes',
            getattr(pymupdf, 'PDF_WIDGET_TYPE_SIGNATURE', 6): 'Signature Fields',
            getattr(pymupdf, 'PDF_WIDGET_TYPE_BUTTON', 1): 'Buttons',
        }

        for p_i in range(total_pages):
            pg = doc[p_i]
            try:
                total_links += len(pg.get_links() or [])
            except Exception:
                pass
            try:
                for w in (pg.widgets() or []):
                    form_field_count += 1
                    wt_lbl = widget_type_names.get(getattr(w, 'field_type', -1), 'Form Fields')
                    form_types_set.add(wt_lbl)
            except Exception:
                pass

            try:
                for im in (pg.get_image_info(xrefs=True) or []):
                    if is_ghost_img_fn(im):
                        continue
                    total_img_placements += 1
                    ix = int(im.get('xref', 0) or 0)
                    if ix > 0:
                        unique_img_xrefs.add(ix)
                    cs_nm = str(im.get('cs-name') or '').strip()
                    if cs_nm:
                        color_spaces_set.add(cs_nm)
            except Exception:
                pass

            if (p_i < font_scan_limit or p_i == active_idx) and callable(build_font_map_fn):
                try:
                    _, _, pf_entries = build_font_map_fn(doc, p_i)
                    seen_page_fkeys = set()
                    for item_fe in (pf_entries or []):
                        if isinstance(item_fe, tuple) and len(item_fe) == 2:
                            f_tup, ident = item_fe
                            f_ext = str(f_tup[1] or '').strip() if len(f_tup) > 1 else ''
                            ftype = str(f_tup[2] or '').strip() if len(f_tup) > 2 else ''
                            raw_nm = str(f_tup[3] or '').strip() if len(f_tup) > 3 else ''
                            ident = ident if isinstance(ident, dict) else {}
                        elif isinstance(item_fe, dict):
                            ident = item_fe
                            raw_nm = str(ident.get('rawName') or '')
                            ftype = str(ident.get('fontType') or '')
                            f_ext = 'ttf' if ident.get('isEmbedded', True) else 'n/a'
                        else:
                            continue
                        disp_nm = str(ident.get('fontName') or ident.get('cleanFamily') or raw_nm).strip()
                        if not disp_nm or is_synth_font_fn(disp_nm):
                            disp_nm = str(ident.get('cleanFamily') or disp_nm or 'Embedded Font').strip()
                        is_embedded = bool(f_ext and f_ext.lower() != 'n/a')
                        is_sub = bool(re.match(r'^[A-Z]{6}\+', raw_nm)) or (is_embedded and ftype in ('Type0', 'TrueType', 'CIDFontType2'))
                        fkey = disp_nm.lower()
                        if fkey not in font_map:
                            font_map[fkey] = {
                                'name': disp_nm,
                                'rawName': raw_nm,
                                'type': ftype,
                                'status': 'Embedded Subset' if is_sub else ('Embedded' if is_embedded else 'Standard / System'),
                                'pages': 1,
                            }
                            seen_page_fkeys.add(fkey)
                        elif fkey not in seen_page_fkeys:
                            font_map[fkey]['pages'] += 1
                            seen_page_fkeys.add(fkey)
                except Exception:
                    pass

            if p_i < vector_scan_limit or p_i == active_idx:
                try:
                    d_cnt = len(pg.get_drawings() or [])
                    total_vectors += d_cnt
                    if p_i == active_idx:
                        active_page_vectors = d_cnt
                except Exception:
                    pass

            if p_i < 10 or p_i == active_idx:
                try:
                    pg_def = doc.xref_object(pg.xref) or ''
                    if '/VP' in pg_def or '/LGIDict' in pg_def or '/Measure' in pg_def:
                        has_geospatial = True
                    if '/DeviceCMYK' in pg_def:
                        color_spaces_set.add('DeviceCMYK')
                    if '/DeviceRGB' in pg_def:
                        color_spaces_set.add('DeviceRGB')
                    if '/DeviceGray' in pg_def:
                        color_spaces_set.add('DeviceGray')
                    if '/Separation' in pg_def:
                        color_spaces_set.add('Spot Color (Separation)')
                    if '/ICCBased' in pg_def:
                        color_spaces_set.add('ICCBased')
                        icc_profile_refs.add(p_i)
                except Exception:
                    pass

        try:
            cat_x = doc.pdf_catalog()
            if cat_x > 0 and '/OutputIntents' in (doc.xref_object(cat_x) or ''):
                icc_profile_refs.add(-1)
                color_spaces_set.add('ICCBased')
        except Exception:
            pass

        if not color_spaces_set:
            color_spaces_set.add('DeviceRGB')
        fonts_out = sorted(font_map.values(), key=lambda x: (-x['pages'], x['name'].lower()))
        for fe_o in fonts_out:
            if fe_o.get('type'):
                fe_o['status'] = f"{fe_o['status']} ({fe_o['type']})"

        # 4. Tab 3: Compliance & Legal
        enc_label = 'None (Unencrypted)'
        perm_print = 'Allowed (High Resolution)'
        perm_copy = 'Allowed (Unrestricted)'
        perm_modify = 'Allowed (Full Editing)'
        perm_annotate = 'Allowed'
        perm_forms = 'Allowed'

        if is_enc:
            enc_v, enc_r = 0, 0
            try:
                enc_ref = doc.xref_get_key(-1, 'Encrypt')
                if enc_ref and enc_ref[0] == 'xref':
                    enc_obj = doc.xref_object(int(str(enc_ref[1]).split()[0])) or ''
                    mv = re.search(r'/V\s+(\d+)', enc_obj)
                    mr = re.search(r'/R\s+(\d+)', enc_obj)
                    enc_v = int(mv.group(1)) if mv else 0
                    enc_r = int(mr.group(1)) if mr else 0
            except Exception:
                pass
            if enc_v >= 5 or enc_r >= 5:
                enc_label = 'AES-256 Bit (ISO 32000-2 Standard Security)'
            elif enc_v == 4 or enc_r == 4:
                enc_label = 'AES-128 Bit (ISO 32000-1 Standard Security)'
            elif enc_v == 2 or enc_r == 3:
                enc_label = 'RC4-128 Bit (Legacy Security)'
            else:
                enc_label = 'Encrypted (Standard Security Handler)'

            perms_raw = int(getattr(doc, 'permissions', 0) or 0)
            can_print = bool(perms_raw & pymupdf.PDF_PERM_PRINT)
            can_print_hq = bool(perms_raw & getattr(pymupdf, 'PDF_PERM_PRINT_HQ', pymupdf.PDF_PERM_PRINT))
            perm_print = 'Allowed (High Resolution)' if (can_print and can_print_hq) else ('Allowed (Low Resolution)' if can_print else 'Restricted by Policy')
            perm_copy = 'Allowed' if bool(perms_raw & pymupdf.PDF_PERM_COPY) else 'Restricted by Policy'
            perm_modify = 'Allowed' if bool(perms_raw & pymupdf.PDF_PERM_MODIFY) else 'Restricted by Policy'
            perm_annotate = 'Allowed' if bool(perms_raw & pymupdf.PDF_PERM_ANNOTATE) else 'Restricted by Policy'
            perm_forms = 'Allowed' if bool(perms_raw & getattr(pymupdf, 'PDF_PERM_FORM', pymupdf.PDF_PERM_ANNOTATE)) else 'Restricted by Policy'

        toc = []
        try:
            toc = doc.get_toc(simple=True) or []
        except Exception:
            toc = []
        top_toc = sum(1 for row in toc if row and int(row[0]) == 1)
        bookmarks_str = f"{len(toc)} Entry(s) ({top_toc} Top-Level Section(s))" if toc else '0 (None)'

        verified_sigs = []
        has_dss = False
        all_sigs_intact = True
        if callable(verify_sigs_fn):
            try:
                vr = verify_sigs_fn(pdf_bytes)
                if vr and vr.get('success') and vr.get('signed'):
                    has_dss = bool(vr.get('hasDss'))
                    all_sigs_intact = bool(vr.get('allIntact', True))
                    for s in (vr.get('signatures') or []):
                        if not s.get('intact') or not s.get('valid'):
                            st_lbl = 'INVALID — Document Tampered or Signature Corrupted'
                            st_tier = 'invalid'
                        elif s.get('trusted'):
                            st_lbl = 'Valid & Trusted (CA Verified)'
                            st_tier = 'trusted'
                        elif s.get('isSelfSigned'):
                            st_lbl = 'Cryptographically Intact (Self-Signed)'
                            st_tier = 'intact'
                        else:
                            st_lbl = 'Cryptographically Intact (Unverified Root CA)'
                            st_tier = 'intact'
                        time_parts = []
                        if s.get('signingTime'):
                            time_parts.append(s['signingTime'])
                        if s.get('timestamped') and s.get('timestampTime'):
                            time_parts.append(f"RFC 3161 TSA: {s['timestampTime']}")
                        verified_sigs.append({
                            'fieldName': s.get('fieldName', 'Signature'),
                            'signer': s.get('signerName', 'Unknown Signer'),
                            'company': s.get('signerOrganization') or s.get('issuerName') or 'Not Specified',
                            'issuer': s.get('issuerName', ''),
                            'serialNumber': s.get('serialNumber', ''),
                            'isSelfSigned': bool(s.get('isSelfSigned', False)),
                            'mdAlgorithm': s.get('mdAlgorithm') or 'SHA256',
                            'subFilter': s.get('subFilter') or '/ETSI.CAdES.detached',
                            'status': st_lbl,
                            'statusTier': st_tier,
                            'validity': ' • '.join(time_parts) if time_parts else 'Timestamp Not Embedded',
                            'reason': s.get('reason') or 'Not Specified',
                            'location': s.get('location') or 'Not Specified',
                            'handler': f"{s.get('subFilter') or '/ETSI.CAdES.detached'} ({s.get('mdAlgorithm') or 'SHA256'})" + (' • LTV /DSS' if s.get('hasDss') else ''),
                            'pageIndex': int(s.get('pageIndex', 0) or 0),
                            'visible': bool(s.get('rect')),
                        })
            except Exception:
                pass

        # 5. Tab 4: Changes & History (Timestamps, Timezones, ISO XMP xmpMM:History + Active Session)
        raw_cdate = str(meta.get('creationDate') or xmp_parsed.get('createDate') or '').strip()
        raw_mdate = str(meta.get('modDate') or xmp_parsed.get('modifyDate') or '').strip()
        created_fmt, created_tz = _format_pdf_date_display(raw_cdate)
        modified_fmt, modified_tz = _format_pdf_date_display(raw_mdate)
        xmp_date_fmt, _ = _format_pdf_date_display(xmp_parsed.get('metadataDate') or xmp_parsed.get('modifyDate') or '')

        tz_parts = []
        if created_tz:
            tz_parts.append(f"Created: {created_tz}")
        if modified_tz and modified_tz != created_tz:
            tz_parts.append(f"Modified: {modified_tz}")
        tz_display = ' • '.join(tz_parts) if tz_parts else (created_tz or modified_tz or 'Not Specified in PDF')

        timeline = []
        for idx_x, ev in enumerate(xmp_parsed.get('history') or []):
            w_fmt, _ = _format_pdf_date_display(ev.get('when') or '')
            timeline.append({
                'index': idx_x + 1,
                'source': 'xmp',
                'action': str(ev.get('action') or 'edited').capitalize(),
                'when': w_fmt if w_fmt != 'Not Recorded' else str(ev.get('when') or ''),
                'softwareAgent': str(ev.get('softwareAgent') or 'PDF Engine'),
                'changed': str(ev.get('changed') or '/content'),
                'parameters': str(ev.get('parameters') or ''),
            })

        if not timeline and (raw_cdate or meta.get('producer') or meta.get('author')):
            orig_summary = 'Original base document'
            if meta.get('author'):
                orig_summary += f" by {meta['author']}"
            timeline.append({
                'index': 1,
                'source': 'info',
                'action': 'Created',
                'when': created_fmt,
                'softwareAgent': str(meta.get('creator') or meta.get('producer') or 'Original PDF Producer'),
                'changed': '/',
                'parameters': orig_summary,
            })

        live_session_count = 0
        for he in (session_history or []):
            if not isinstance(he, dict):
                continue
            ts_v = he.get('ts')
            when_s = ''
            try:
                if isinstance(ts_v, (int, float)) and ts_v > 0:
                    dt_h = datetime.datetime.fromtimestamp(float(ts_v)).astimezone()
                    when_s, _ = _format_pdf_date_display(dt_h.isoformat(timespec='seconds'))
            except Exception:
                when_s = ''
            live_session_count += 1
            timeline.append({
                'index': len(timeline) + 1,
                'source': 'session',
                'action': str(he.get('action') or 'EDIT').replace('_', ' ').title(),
                'when': when_s or 'Current Session',
                'softwareAgent': 'PDF Master Editor Pro (Current Session)',
                'changed': f"Rev {he.get('rev', '')}".strip(),
                'parameters': str(he.get('details') or ''),
            })

        if eof_count > 1:
            inc_status = f"{eof_count} Incremental PDF Save Layers Detected"
        elif live_session_count > 0:
            inc_status = f"1 Base PDF Revision + {live_session_count} Active Session Edit(s)"
        else:
            inc_status = 'Clean Single Base Revision (No Appended %%EOF Layers)'

        if streaming_manifest and streaming_manifest.get('baseSize') and not streaming_manifest.get('hasStructuralEdits') and not live_session_count:
            size_display = _format_bytes_human(int(streaming_manifest['baseSize']))
        else:
            size_display = _format_bytes_human(total_bytes)

        return {
            'success': True,
            'general': {
                'title': str(meta.get('title') or '').strip() or 'Not Specified',
                'author': str(meta.get('author') or '').strip() or 'Not Specified',
                'lastModifiedBy': info_last_mod_by or 'Not Recorded',
                'subject': str(meta.get('subject') or '').strip() or 'None',
                'keywords': str(meta.get('keywords') or '').strip() or 'None',
                'creator': str(meta.get('creator') or xmp_parsed.get('creatorTool') or '').strip() or 'Not Specified',
                'producer': str(meta.get('producer') or xmp_parsed.get('producer') or '').strip() or 'Not Specified',
                'version': pdf_version,
                'fileSize': size_display,
                'fileSizeBytes': total_bytes,
                'pageCount': total_pages,
                'linearized': is_linearized,
                'tagged': is_tagged,
            },
            'engineering': {
                'mediaBox': media_box_str,
                'cropBox': crop_box_str,
                'bleedBox': bleed_box_str,
                'aspectRatio': aspect_ratio_str,
                'fonts': fonts_out,
                'colorSpaces': sorted(color_spaces_set),
                'iccProfiles': f"Embedded ICC Profile(s) Detected ({len(icc_profile_refs)} reference(s))" if icc_profile_refs else 'None Detected',
                'imageCount': (
                    f"{len(unique_img_xrefs)} Unique Image(s) ({total_img_placements} Placement(s) across {total_pages} Page(s))"
                    if total_img_placements > 0 else '0 (None)'
                ),
                'vectorCount': (
                    f"{active_page_vectors:,} Vector Path(s) on Page {active_idx + 1} ({total_vectors:,} Total"
                    + (f" across {total_pages} Page(s))" if total_pages <= vector_scan_limit else f" in first {vector_scan_limit} Page(s))")
                ),
                'geospatial': 'Geodetic Coordinate Registration (/VP /Measure Active)' if has_geospatial else 'No Geospatial Grid (/GEO)',
            },
            'compliance': {
                'encryption': enc_label,
                'permPrint': perm_print,
                'permCopy': perm_copy,
                'permModify': perm_modify,
                'permAnnotate': perm_annotate,
                'permForms': perm_forms,
                'formFieldsCount': f"{form_field_count} Interactive Field(s)" if form_field_count > 0 else '0 (None)',
                'formTypes': ', '.join(sorted(form_types_set)) if form_types_set else 'None',
                'signaturesCount': len(verified_sigs),
                'allSignaturesIntact': all_sigs_intact,
                'hasDss': has_dss,
                'signatures': verified_sigs,
                'bookmarksCount': bookmarks_str,
                'hyperlinksCount': f"{total_links} Embedded Link(s)" if total_links > 0 else '0 (None)',
            },
            'history': {
                'createdDate': created_fmt,
                'modifiedDate': modified_fmt,
                'lastModifiedBy': info_last_mod_by or 'Not Recorded',
                'timezoneOffset': tz_display,
                'eofCount': eof_count,
                'xrefStates': f"{max(1, startxref_count)} XRef Revision Table(s)",
                'incrementalStatus': inc_status,
                'revisions': revisions,
                'xmpHistory': timeline,
                'xmpDocId': xmp_parsed.get('documentId') or 'Not Embedded (Added on Next Save)',
                'xmpInstId': xmp_parsed.get('instanceId') or 'Not Embedded (Added on Next Save)',
                'xmpDate': xmp_date_fmt if xmp_date_fmt != 'Not Recorded' else 'Not Embedded (Added on Next Save)',
                'pdfaStandard': ', '.join(xmp_parsed.get('standards') or []) or 'Standard PDF (ISO 32000)',
            },
        }
    finally:
        doc.close()


def handle_post_route(handler, clean_path: str, content_length: int, verified_sid: str = None, pre_parsed_payload: dict = None, hooks: dict = None) -> bool:
    if clean_path != '/api/document-properties':
        return False

    try:
        if pre_parsed_payload is not None:
            payload = pre_parsed_payload
        else:
            raw_body = handler.rfile.read(content_length) if content_length > 0 else b'{}'
            payload = json.loads(raw_body.decode('utf-8')) if raw_body else {}

        page_idx = int(payload.get('pageIndex', 0) or 0)
        password = payload.get('password') or None
        raw_b64 = payload.get('pdf_base64') or payload.get('pdfBase64') or ''
        req_doc_id = payload.get('docId') or ''

        pdf_bytes = None
        pdf_path = None
        session_history = []
        manifest = None
        streaming_mod = (hooks or {}).get('streaming_store')

        if raw_b64:
            s_b64 = str(raw_b64).strip()
            if ',' in s_b64 and s_b64.startswith('data:'):
                s_b64 = s_b64.split(',', 1)[1]
            pdf_bytes = base64.b64decode(s_b64)

        if req_doc_id and verified_sid and streaming_mod is not None:
            try:
                session_history = streaming_mod.get_document_history_summary(verified_sid, req_doc_id)
                if pdf_bytes is None:
                    _, abs_p, manifest = streaming_mod.assemble_document_to_file(verified_sid, req_doc_id, password=password)
                    pdf_path = abs_p
                else:
                    _, manifest = streaming_mod.load_manifest(verified_sid, req_doc_id)
            except Exception:
                pass

        res = inspect_document_properties_full(
            pdf_bytes=pdf_bytes,
            pdf_path=pdf_path,
            page_index=page_idx,
            password=password,
            session_history=session_history,
            streaming_manifest=manifest,
            hooks=hooks,
        )
        body = json.dumps(res).encode('utf-8')
        handler.send_response(200)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True
    except Exception as exc:
        err_body = json.dumps({'success': False, 'error': str(exc)}).encode('utf-8')
        handler.send_response(400)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(err_body)))
        handler.end_headers()
        handler.wfile.write(err_body)
        return True
