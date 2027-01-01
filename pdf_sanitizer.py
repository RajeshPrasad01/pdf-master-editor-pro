"""
PDF Master Editor Pro — Phase 4 Active-Script Sanitizer & PDF Bomb Guard.
Runs automatically on Open (/api/docs/finalize) and + PDF Append (/api/docs/merge-finalize):
  1. Object-count & decompression-bomb guard (protects workers against xref / stream bombs).
  2. Deep inspection & automatic neutralization of /JavaScript, /JS, /OpenAction, /AA,
     /Launch, /SubmitForm, /ImportData, /RichMedia, and executable /EmbeddedFiles.
"""

import os
import re
import tempfile
import uuid

import pymupdf


def _validate_pdf_disk_path(pdf_path: str) -> str:
    """Resolve and verify pdf_path sits inside an authorized store or temp directory."""
    norm_p = os.path.normpath(os.path.realpath(str(pdf_path or '')))
    allowed_roots = [
        os.path.realpath(tempfile.gettempdir()),
        os.path.realpath(os.environ.get('PDFEDITOR_SESSIONS_DIR', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'streaming_sessions'))),
        os.path.realpath(os.path.dirname(os.path.abspath(__file__))),
    ]
    for root in allowed_roots:
        if norm_p.startswith(root + os.sep):
            return norm_p
    raise PermissionError('PDF sanitizer path escapes allowed directories')


MAX_XREF_OBJECTS = int(os.environ.get('PDFEDITOR_MAX_XREF_OBJECTS', 150000))
MAX_STREAM_UNCOMPRESSED_BYTES = int(os.environ.get('PDFEDITOR_MAX_STREAM_BYTES', 250 * 1024 * 1024))
MAX_INFLATION_RATIO = float(os.environ.get('PDFEDITOR_MAX_INFLATION_RATIO', 120.0))

DANGEROUS_EMBEDDED_EXTS = (
    '.exe', '.com', '.bat', '.cmd', '.msi', '.vbs', '.vbe', '.js', '.jse',
    '.wsf', '.wsh', '.scr', '.pif', '.hta', '.cpl', '.jar', '.ps1', '.sh',
    '.bash', '.dll', '.sys', '.apk', '.elf', '.dylib', '.reg', '.lnk',
)

# Active PDF dictionary keys that can execute scripts or launch
ACTIVE_KEYS_TO_STRIP = (
    'JavaScript',
    'JS',
    'OpenAction',
    'AA',
    'RichMedia',
)

DANGEROUS_ACTION_SUBTYPES = ('/JavaScript', '/Launch', '/SubmitForm', '/ImportData', '/GoToE')


def inspect_pdf_bomb_bounds(pdf_path: str, password: str = None) -> tuple:
    """
    Fast pre-flight structural bomb check directly from disk.
    Returns (is_safe: bool, reason: str, stats: dict).
    """
    safe_path = _validate_pdf_disk_path(pdf_path)
    doc = pymupdf.open(safe_path)
    try:
        if doc.is_encrypted:
            if password is not None:
                doc.authenticate(password)
            else:
                doc.authenticate('')
        xref_len = int(doc.xref_length())
        if xref_len > MAX_XREF_OBJECTS:
            return False, f'PDF rejected: object count ({xref_len:,}) exceeds safe bound ({MAX_XREF_OBJECTS:,}).', {'xrefCount': xref_len}

        # Fast decompression-bomb check: skip JPEG/image streams and only
        file_size = max(1, os.path.getsize(safe_path))
        checked_streams = 0
        max_ratio = 0.0
        max_stream_bytes = 0
        step = max(1, xref_len // 120)
        for xref in range(1, xref_len, step):
            if checked_streams >= 25:
                break
            try:
                if not doc.xref_is_stream(xref):
                    continue
                if doc.xref_is_image(xref) or doc.xref_is_font(xref):
                    continue
                raw_len = len(doc.xref_stream_raw(xref) or b'')
                if raw_len <= 0 or raw_len > 2 * 1024 * 1024:
                    continue
                checked_streams += 1
                dec = doc.xref_stream(xref)
                dec_len = len(dec) if dec else 0
                if dec_len > max_stream_bytes:
                    max_stream_bytes = dec_len
                ratio = dec_len / max(1, raw_len)
                if ratio > max_ratio:
                    max_ratio = ratio
                if dec_len > MAX_STREAM_UNCOMPRESSED_BYTES and ratio > MAX_INFLATION_RATIO:
                    return (
                        False,
                        f'PDF rejected: decompression bomb detected in stream xref {xref} ({dec_len // (1024*1024)} MB inflated, {ratio:.0f}x ratio).',
                        {'xrefCount': xref_len, 'maxStreamBytes': dec_len, 'maxRatio': round(ratio, 1)},
                    )
            except Exception:
                continue

        return True, '', {
            'xrefCount': xref_len,
            'fileSize': file_size,
            'checkedStreams': checked_streams,
            'maxRatio': round(max_ratio, 1),
        }
    finally:
        doc.close()


def _object_has_dangerous_action(obj_str: str) -> list:
    found = []
    if not obj_str:
        return found
    for sub in DANGEROUS_ACTION_SUBTYPES:
        if re.search(re.escape(sub) + r'(?![A-Za-z0-9])', obj_str):
            found.append(sub)
    if re.search(r'/JS(?![A-Za-z0-9])', obj_str) or re.search(r'/JavaScript(?![A-Za-z0-9])', obj_str):
        if '/JavaScript' not in found:
            found.append('/JavaScript')
    if re.search(r'/RichMedia(?![A-Za-z0-9])', obj_str):
        found.append('/RichMedia')
    return found


def _strip_xref_key(doc, xref: int, key: str):
    """Sets key to null AND physically deletes the /Key null entry from the PDF dictionary."""
    try:
        doc.xref_set_key(xref, key, 'null')
        obj_str = doc.xref_object(xref, compressed=False) or ''
        cleaned = re.sub(r'/' + re.escape(key) + r'\s+null\b', '', obj_str)
        if cleaned != obj_str:
            doc.update_object(xref, cleaned)
    except Exception:
        pass


def scan_and_sanitize_pdf_file(pdf_path: str, password: str = None) -> dict:
    """
    Scans a PDF on disk for active scripts & executable triggers, strips all threats in-place
    atomically if found, and returns a structured security report.
    """
    safe_path = _validate_pdf_disk_path(pdf_path)
    is_safe, bomb_reason, bomb_stats = inspect_pdf_bomb_bounds(safe_path, password=password)
    if not is_safe:
        raise ValueError(bomb_reason)

    doc = pymupdf.open(safe_path)
    categories = set()
    details = []
    threats_stripped = 0
    modified = False

    try:
        is_enc = bool(doc.is_encrypted)
        if is_enc:
            unlocked = doc.authenticate(password if password is not None else '')
            if not unlocked:
                return {
                    'scanned': True,
                    'threatsDetected': 0,
                    'threatsStripped': 0,
                    'categories': [],
                    'details': [],
                    'stats': bomb_stats,
                    'skippedReason': 'locked_encrypted',
                }

        xref_len = int(doc.xref_length())

        # 1. Inspect Catalog (/OpenAction, /AA, /Names -> /JavaScript)
        cat_xref = doc.pdf_catalog()
        if cat_xref and cat_xref > 0:
            for key in ('OpenAction', 'AA', 'JavaScript', 'JS'):
                ktype, kval = doc.xref_get_key(cat_xref, key)
                if ktype != 'null':
                    categories.add(f'/{key}')
                    details.append(f'Stripped /{key} from PDF Catalog (xref {cat_xref})')
                    _strip_xref_key(doc, cat_xref, key)
                    threats_stripped += 1
                    modified = True

            # Clean Catalog /Names/JavaScript tree
            nt, nv = doc.xref_get_key(cat_xref, 'Names')
            if nt == 'xref':
                m_ref = re.match(r'^(\d+)\s+0\s+R$', nv.strip())
                if m_ref:
                    names_xref = int(m_ref.group(1))
                    jst, _ = doc.xref_get_key(names_xref, 'JavaScript')
                    if jst != 'null':
                        categories.add('/JavaScript')
                        details.append(f'Stripped /Names/JavaScript name tree (xref {names_xref})')
                        _strip_xref_key(doc, names_xref, 'JavaScript')
                        threats_stripped += 1
                        modified = True
            elif nt == 'dict' and '/JavaScript' in nv:
                categories.add('/JavaScript')
                details.append('Stripped inline /Names/JavaScript dictionary in Catalog')
                doc.xref_set_key(cat_xref, 'Names/JavaScript', 'null')
                threats_stripped += 1
                modified = True

        # 2. Scan non-image/non-font dictionary xrefs for /JavaScript, /JS
        for xref in range(1, xref_len):
            try:
                if doc.xref_is_image(xref) or doc.xref_is_font(xref):
                    continue
                obj_str = doc.xref_object(xref, compressed=False) or ''
            except Exception:
                continue
            if not obj_str or obj_str.strip() in ('null', '<<>>'):
                continue
            # Fast substring pre-filter
            if not any(tok in obj_str for tok in ('/JavaScript', '/JS', '/OpenAction', '/AA', '/RichMedia', '/Launch', '/SubmitForm', '/ImportData', '/GoToE', '/A')):
                continue

            # Strip active keys directly from any dictionary xref
            for key in ACTIVE_KEYS_TO_STRIP:
                if f'/{key}' in obj_str:
                    kt, _ = doc.xref_get_key(xref, key)
                    if kt != 'null':
                        categories.add(f'/{key}')
                        details.append(f'Stripped /{key} on object xref {xref}')
                        _strip_xref_key(doc, xref, key)
                        threats_stripped += 1
                        modified = True

            # Neutralize /A (Action) dictionaries that point to /JavaScript
            if '/A' in obj_str:
                at, av = doc.xref_get_key(xref, 'A')
                if at == 'dict':
                    hits = _object_has_dangerous_action(av)
                    if hits:
                        for h in hits:
                            categories.add(h)
                        details.append(f'Neutralized inline /A action ({", ".join(hits)}) on xref {xref}')
                        _strip_xref_key(doc, xref, 'A')
                        threats_stripped += 1
                        modified = True
                elif at == 'xref':
                    m_a = re.match(r'^(\d+)\s+0\s+R$', av.strip())
                    if m_a:
                        a_xref = int(m_a.group(1))
                        try:
                            a_str = doc.xref_object(a_xref, compressed=False) or ''
                            hits = _object_has_dangerous_action(a_str)
                            if hits:
                                for h in hits:
                                    categories.add(h)
                                details.append(f'Neutralized referenced /A action ({", ".join(hits)}) on xref {xref} -> {a_xref}')
                                _strip_xref_key(doc, xref, 'A')
                                threats_stripped += 1
                                modified = True
                        except Exception:
                            pass

            # Neutralize standalone Action dictionaries with /S /Launch, /S
            if '/S' in obj_str:
                st, sv = doc.xref_get_key(xref, 'S')
                if st == 'name' and sv.strip() in DANGEROUS_ACTION_SUBTYPES:
                    categories.add(sv.strip())
                    details.append(f'Neutralized standalone {sv.strip()} action object xref {xref}')
                    try:
                        doc.xref_set_key(xref, 'S', '/NullAction')
                        for subk in ('F', 'Win', 'Unix', 'Mac', 'JS', 'JavaScript', 'URI'):
                            kt2, _ = doc.xref_get_key(xref, subk)
                            if kt2 != 'null':
                                _strip_xref_key(doc, xref, subk)
                        threats_stripped += 1
                        modified = True
                    except Exception:
                        pass

        # 3. Scan & delete executable / script EmbeddedFiles
        try:
            emb_names = list(doc.embfile_names() or [])
            for ename in emb_names:
                low = str(ename or '').strip().lower()
                if any(low.endswith(ext) for ext in DANGEROUS_EMBEDDED_EXTS):
                    try:
                        doc.embfile_del(ename)
                        categories.add('/EmbeddedFiles')
                        details.append(f'Deleted dangerous embedded file "{ename}"')
                        threats_stripped += 1
                        modified = True
                    except Exception:
                        pass
        except Exception:
            pass

        if modified:
            tmp_out = f'{safe_path}.sanitized_{uuid.uuid4().hex[:8]}.tmp'
            if is_enc and password:
                doc.save(
                    tmp_out,
                    garbage=3,
                    deflate=True,
                    encryption=pymupdf.PDF_ENCRYPT_AES_256,
                    user_pw=password,
                    owner_pw=password,
                    permissions=doc.permissions,
                )
            else:
                doc.save(tmp_out, garbage=3, deflate=True)
            doc.close()
            doc = None
            os.replace(tmp_out, safe_path)
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass

    return {
        'scanned': True,
        'threatsDetected': threats_stripped,
        'threatsStripped': threats_stripped,
        'categories': sorted(categories),
        'details': details[:40],
        'stats': bomb_stats,
    }
