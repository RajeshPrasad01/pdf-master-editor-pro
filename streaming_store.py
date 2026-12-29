"""
PDF Master Editor Pro — Phase 2 Streaming Session Store & Disk Undo Journal.
Manages immutable base PDFs, 5 MB chunked binary uploads, manifest.json page
tables, per-page override PDFs, append-only history.jsonl Undo/Redo, and
zero-RAM HTTP 206 / X-Accel-Redirect range serving across multi-worker pools.
"""

import base64
import contextlib
import datetime
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import pymupdf
    fitz = pymupdf
except ImportError:
    try:
        import fitz
        pymupdf = fitz
    except ImportError:
        fitz = None
        pymupdf = None

try:
    import pdf_sanitizer
except Exception:
    pdf_sanitizer = None

try:
    import job_sandbox
except Exception:
    job_sandbox = None


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

STREAMING_MODE = os.environ.get('PDFEDITOR_STREAMING_MODE', '1').strip().lower() not in ('0', 'false', 'no', 'off')
SESSIONS_DIR = os.environ.get('PDFEDITOR_SESSIONS_DIR') or os.path.join(SCRIPT_DIR, 'sessions_store')
CHUNK_SIZE_BYTES = int(os.environ.get('PDFEDITOR_CHUNK_SIZE_BYTES', 5 * 1024 * 1024))
MAX_UPLOAD_CHUNK_BYTES = int(os.environ.get('PDFEDITOR_MAX_UPLOAD_CHUNK_BYTES', 16 * 1024 * 1024))
MAX_DOC_BYTES = int(os.environ.get('PDFEDITOR_MAX_DOC_BYTES', 1024 * 1024 * 1024))
SESSION_QUOTA_BYTES = int(os.environ.get('PDFEDITOR_SESSION_MAX_BYTES', 2 * 1024 * 1024 * 1024))
GLOBAL_QUOTA_BYTES = int(os.environ.get('PDFEDITOR_GLOBAL_STORE_MAX_BYTES', 20 * 1024 * 1024 * 1024))
IDLE_TTL_SEC = int(os.environ.get('PDFEDITOR_SESSION_IDLE_TTL_SEC', 7200))
ACCEL_INTERNAL_PREFIX = os.environ.get('PDFEDITOR_ACCEL_PREFIX', '/internal_pdf_stream_store').rstrip('/')
LINEARIZE_THRESHOLD_BYTES = int(os.environ.get('PDFEDITOR_LINEARIZE_THRESHOLD_BYTES', 2 * 1024 * 1024))
AUTO_SANITIZE_ON_INGEST = os.environ.get('PDFEDITOR_AUTO_SANITIZE', '1').strip().lower() not in ('0', 'false', 'no', 'off')
RANGE_STREAM_THRESHOLD_BYTES = int(os.environ.get('PDFEDITOR_RANGE_STREAM_THRESHOLD_BYTES', 1 * 1024 * 1024))


def find_qpdf_binary() -> str:
    env_bin = (os.environ.get('PDFEDITOR_QPDF_BIN') or '').strip()
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    found = shutil.which('qpdf')
    if found:
        return found
    for cand in ('/usr/bin/qpdf', '/usr/local/bin/qpdf', r'C:\Program Files\qpdf\bin\qpdf.exe'):
        if os.path.isfile(cand):
            return cand
    return ''


def is_pdf_linearized_on_disk(pdf_path: str) -> bool:
    try:
        with open(pdf_path, 'rb') as f:
            head = f.read(2048)
        return b'/Linearized' in head
    except OSError:
        return False


def linearize_pdf_on_disk(pdf_path: str, force: bool = False) -> bool:
    """
    Phase 3: Runs `qpdf --linearize` on PDFs > LINEARIZE_THRESHOLD_BYTES so Page 1 objects
    sit at byte offset 0 for instant HTTP 206 byte-range rendering.
    Falls back cleanly (returns False) if qpdf is absent or document is encrypted.
    """
    if not os.path.isfile(pdf_path):
        return False
    if is_pdf_linearized_on_disk(pdf_path):
        return True
    size = os.path.getsize(pdf_path)
    if not force and size < LINEARIZE_THRESHOLD_BYTES:
        return False
    qpdf_bin = find_qpdf_binary()
    if not qpdf_bin:
        return False
    tmp_out = f'{pdf_path}.lin_{uuid.uuid4().hex[:8]}.pdf'
    try:
        proc = subprocess.run(
            [qpdf_bin, '--linearize', pdf_path, tmp_out],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=90,
            check=False,
        )
        # qpdf exit 0 = success, exit 3 = succeeded with non-fatal warnings
        if proc.returncode in (0, 3) and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 100:
            ok, _ = validate_pdf_header_on_disk(tmp_out)
            if ok:
                os.replace(tmp_out, pdf_path)
                if os.name != 'nt':
                    try:
                        os.chmod(pdf_path, 0o640)
                    except Exception:
                        pass
                return True
    except Exception:
        pass
    finally:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass
    return False

_SAFE_ID_RE = re.compile(r'^[a-zA-Z0-9_-]{4,80}$')
_DOC_LOCKS = {}
_DOC_LOCKS_GUARD = threading.Lock()
_JANITOR_STARTED = False

try:
    os.makedirs(SESSIONS_DIR, exist_ok=True)
except Exception:
    pass


def get_streaming_config() -> dict:
    return {
        'streamingMode': bool(STREAMING_MODE),
        'chunkSizeBytes': CHUNK_SIZE_BYTES,
        'maxUploadChunkBytes': MAX_UPLOAD_CHUNK_BYTES,
        'maxDocBytes': MAX_DOC_BYTES,
        'sessionQuotaBytes': SESSION_QUOTA_BYTES,
        'idleTtlSec': IDLE_TTL_SEC,
        'qpdfAvailable': bool(find_qpdf_binary()),
        'linearizeThresholdBytes': LINEARIZE_THRESHOLD_BYTES,
        'rangeStreamThresholdBytes': RANGE_STREAM_THRESHOLD_BYTES,
        'autoSanitizeEnabled': bool(AUTO_SANITIZE_ON_INGEST and pdf_sanitizer is not None),
        'jobSandboxEnabled': bool(job_sandbox is not None and job_sandbox.JOB_SANDBOX_ENABLED),
        'phase': '1+2+3+4',
    }


def _safe_id(val: str, label: str = 'id') -> str:
    s = str(val or '').strip()
    if not _SAFE_ID_RE.match(s):
        raise ValueError(f'Invalid {label}')
    return s


def _ensure_within_store(path: str) -> str:
    real_root = os.path.realpath(SESSIONS_DIR)
    real_target = os.path.realpath(path)
    if real_target != real_root and not real_target.startswith(real_root + os.sep):
        raise PermissionError('Path escapes session store boundary')
    return real_target


def get_session_dir(session_id: str, create: bool = False) -> str:
    sid = _safe_id(session_id, 'session_id')
    sdir = os.path.join(SESSIONS_DIR, sid)
    if create:
        os.makedirs(sdir, exist_ok=True)
        if os.name != 'nt':
            try:
                os.chmod(sdir, 0o2750)
            except Exception:
                pass
    _ensure_within_store(sdir)
    return sdir


def get_doc_dir(session_id: str, doc_id: str, create: bool = False) -> str:
    sdir = get_session_dir(session_id, create=create)
    did = _safe_id(doc_id, 'doc_id')
    ddir = os.path.join(sdir, did)
    if create:
        for sub in ('', 'pages', 'merged', 'uploads', 'exports'):
            p = os.path.join(ddir, sub) if sub else ddir
            os.makedirs(p, exist_ok=True)
            if os.name != 'nt':
                try:
                    os.chmod(p, 0o2750)
                except Exception:
                    pass
    _ensure_within_store(ddir)
    return ddir


def _get_thread_lock(key: str) -> threading.RLock:
    with _DOC_LOCKS_GUARD:
        lk = _DOC_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _DOC_LOCKS[key] = lk
        return lk


@contextlib.contextmanager
def doc_lock(doc_dir: str):
    """Cross-thread + cross-worker advisory lock on a document directory."""
    tlock = _get_thread_lock(doc_dir)
    lock_file = os.path.join(doc_dir, '.doc.lock')
    with tlock:
        fh = None
        try:
            os.makedirs(doc_dir, exist_ok=True)
            fh = open(lock_file, 'a+b')
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fh is not None:
                try:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    fh.close()
                except Exception:
                    pass


def _atomic_write_json(path: str, data: dict):
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        f.flush()
    os.replace(tmp, path)
    if os.name != 'nt':
        try:
            os.chmod(path, 0o640)
        except Exception:
            pass


def _atomic_write_bytes(path: str, raw: bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, 'wb') as f:
        f.write(raw)
        f.flush()
    os.replace(tmp, path)
    if os.name != 'nt':
        try:
            os.chmod(path, 0o640)
        except Exception:
            pass


def _dir_size_bytes(root: str) -> int:
    total = 0
    if not os.path.isdir(root):
        return 0
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                pass
    return total


def _touch_session(session_dir: str):
    try:
        marker = os.path.join(session_dir, '.last_active')
        with open(marker, 'w', encoding='utf-8') as f:
            f.write(str(time.time()))
    except Exception:
        pass


def check_quotas(session_id: str, incoming_bytes: int = 0):
    if incoming_bytes < 0 or incoming_bytes > MAX_DOC_BYTES:
        raise ValueError(f'File size exceeds max supported limit ({MAX_DOC_BYTES // (1024 * 1024)} MB).')
    sdir = get_session_dir(session_id, create=True)
    sess_used = _dir_size_bytes(sdir)
    if sess_used + incoming_bytes > SESSION_QUOTA_BYTES:
        raise MemoryError(
            f'Session storage quota exceeded ({SESSION_QUOTA_BYTES // (1024 * 1024)} MB limit). '
            'Close unused documents or compress the PDF.'
        )
    global_used = _dir_size_bytes(SESSIONS_DIR)
    if global_used + incoming_bytes > GLOBAL_QUOTA_BYTES:
        purge_expired_sessions(force_reclaim_bytes=incoming_bytes)
        global_used = _dir_size_bytes(SESSIONS_DIR)
        if global_used + incoming_bytes > GLOBAL_QUOTA_BYTES:
            raise MemoryError('Server temporary document store is busy/full. Please retry shortly.')


def validate_pdf_header_on_disk(file_path: str) -> tuple:
    """Inspect first 1 KB on disk for executable magic bytes and %PDF- signature."""
    if not os.path.isfile(file_path):
        return False, 'Uploaded file not found on disk.'
    size = os.path.getsize(file_path)
    if size < 5:
        return False, 'File is empty or too small to be a valid PDF.'
    with open(file_path, 'rb') as f:
        head = f.read(1024)
    if head.startswith(b'MZ'):
        return False, 'Executable binary signature (MZ) rejected.'
    if head.startswith(b'\x7fELF'):
        return False, 'Executable binary signature (ELF) rejected.'
    if head.startswith(b'\xca\xfe\xba\xbe') or head.startswith(b'#!'):
        return False, 'Executable or script header rejected.'
    if b'%PDF-' not in head:
        return False, 'No valid %PDF- header found in uploaded file.'
    return True, ''


def _manifest_path(doc_dir: str) -> str:
    return os.path.join(doc_dir, 'manifest.json')


def _history_path(doc_dir: str) -> str:
    return os.path.join(doc_dir, 'history.jsonl')


def load_manifest(session_id: str, doc_id: str) -> tuple:
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    mpath = _manifest_path(doc_dir)
    if not os.path.isfile(mpath):
        raise FileNotFoundError(f'Document {doc_id} not found in session store.')
    with open(mpath, 'r', encoding='utf-8') as f:
        manifest = json.load(f)
    _touch_session(os.path.dirname(doc_dir))
    return doc_dir, manifest


def _save_manifest(doc_dir: str, manifest: dict):
    manifest['updatedAt'] = time.time()
    _atomic_write_json(_manifest_path(doc_dir), manifest)


def _read_history_lines(doc_dir: str) -> list:
    hpath = _history_path(doc_dir)
    if not os.path.isfile(hpath):
        return []
    entries = []
    with open(hpath, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except Exception:
                continue
    return entries


def _write_history_lines(doc_dir: str, entries: list):
    hpath = _history_path(doc_dir)
    tmp = f"{hpath}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        for item in entries:
            f.write(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n')
        f.flush()
    os.replace(tmp, hpath)


def _append_history_entry(doc_dir: str, manifest: dict, entry: dict):
    """Appends one compact revision entry, truncating redo tail if cursor < len."""
    entries = _read_history_lines(doc_dir)
    cursor = int(manifest.get('undoCursor', len(entries)))
    if cursor < len(entries):
        entries = entries[:cursor]
    entries.append(entry)
    _write_history_lines(doc_dir, entries)
    manifest['undoCursor'] = len(entries)
    manifest['historyCount'] = len(entries)


def get_document_history_summary(session_id: str, doc_id: str) -> list:
    """Returns active (non-undone) revision entries from history.jsonl for Document Properties & XMP History."""
    try:
        doc_dir, manifest = load_manifest(session_id, doc_id)
        entries = _read_history_lines(doc_dir)
        cursor = int(manifest.get('undoCursor', len(entries)))
        return entries[:max(0, min(cursor, len(entries)))]
    except Exception:
        return []


def _format_pdf_date(dt: datetime.datetime) -> str:
    """Formats an aware datetime into ISO 32000-1 PDF Date string D:YYYYMMDDHHmmSS+HH'MM'."""
    if dt.tzinfo is None:
        dt = dt.astimezone()
    off = dt.utcoffset() or datetime.timedelta(0)
    total_min = int(round(off.total_seconds() / 60))
    sign = '+' if total_min >= 0 else '-'
    abs_min = abs(total_min)
    hh, mm = divmod(abs_min, 60)
    return f"D:{dt.strftime('%Y%m%d%H%M%S')}{sign}{hh:02d}'{mm:02d}'"


def _pdf_date_to_iso(pdf_date_str: str) -> str:
    """Converts PDF date D:YYYYMMDDHHmmSS+HH'MM' into ISO-8601 YYYY-MM-DDTHH:MM:SS+HH:MM."""
    if not pdf_date_str:
        return ''
    s = str(pdf_date_str).strip()
    if re.match(r'^\d{4}-\d{2}-\d{2}T', s):
        return s
    clean = re.sub(r'^D:', '', s)
    m = re.match(r"^(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([+\-Z])?(\d{2})?'?(\d{2})?'?", clean)
    if not m:
        return s
    y = m.group(1)
    mo = m.group(2) or '01'
    d = m.group(3) or '01'
    h = m.group(4) or '00'
    mi = m.group(5) or '00'
    se = m.group(6) or '00'
    tzs = m.group(7) or ''
    tzh = m.group(8) or '00'
    tzm = m.group(9) or '00'
    tz_part = 'Z' if tzs == 'Z' else (f"{tzs}{tzh}:{tzm}" if tzs in ('+', '-') else 'Z')
    return f"{y}-{mo}-{d}T{h}:{mi}:{se}{tz_part}"


def _now_with_tz_offset(tz_offset_minutes=None) -> datetime.datetime:
    """Returns current aware datetime using client JS getTimezoneOffset() (minutes west of UTC) or server local tz."""
    if tz_offset_minutes is not None:
        try:
            # JS getTimezoneOffset() is negative for UTC+ zones (e.g. -330 for IST UTC+05:30)
            off_min = -int(tz_offset_minutes)
            if -840 <= off_min <= 840:
                tz = datetime.timezone(datetime.timedelta(minutes=off_min))
                return datetime.datetime.now(tz)
        except Exception:
            pass
    return datetime.datetime.now().astimezone()


def _strip_email_from_text(value: str, target_email: str) -> str:
    if not value or not target_email:
        return str(value or '').strip()
    esc = re.escape(target_email.strip())
    out = re.sub(r'\s*<\s*' + esc + r'\s*>', '', str(value), flags=re.IGNORECASE)
    out = re.sub(r'\bemail\s*:\s*' + esc, '', out, flags=re.IGNORECASE)
    out = re.sub(esc, '', out, flags=re.IGNORECASE)
    out = '; '.join(part.strip() for part in out.split(';') if part.strip())
    out = out.strip(' ;,')
    return ' '.join(out.split())


def _pdf_literal_escape(val: str) -> str:
    s = str(val or '').replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
    return f"({s})"


def parse_xmp_metadata(xmp_xml: str) -> dict:
    """Parses ISO 16684-1 XMP XML into structured IDs, dates, standards, and stEvt history events."""
    out = {
        'documentId': '',
        'originalDocumentId': '',
        'instanceId': '',
        'createDate': '',
        'modifyDate': '',
        'metadataDate': '',
        'creatorTool': '',
        'producer': '',
        'lastModifiedBy': '',
        'standards': [],
        'history': [],
    }
    if not xmp_xml or not str(xmp_xml).strip():
        return out
    raw = str(xmp_xml)

    def _find_val(tag_local):
        m = re.search(rf'<[^>\s]*:?{tag_local}[^>]*>([^<]+)</', raw, flags=re.IGNORECASE)
        if m:
            return html_lib.unescape(m.group(1)).strip()
        m2 = re.search(rf'\b[a-zA-Z0-9_-]+:{tag_local}\s*=\s*["\']([^"\']+)["\']', raw, flags=re.IGNORECASE)
        if m2:
            return html_lib.unescape(m2.group(1)).strip()
        return ''

    out['documentId'] = _find_val('DocumentID')
    out['originalDocumentId'] = _find_val('OriginalDocumentID')
    out['instanceId'] = _find_val('InstanceID')
    out['createDate'] = _find_val('CreateDate')
    out['modifyDate'] = _find_val('ModifyDate')
    out['metadataDate'] = _find_val('MetadataDate')
    out['creatorTool'] = _find_val('CreatorTool')
    out['producer'] = _find_val('Producer')
    out['lastModifiedBy'] = _find_val('LastModifiedBy')

    pdfa_part = _find_val('part') if 'pdfaid' in raw.lower() else ''
    pdfa_conf = _find_val('conformance') if 'pdfaid' in raw.lower() else ''
    if pdfa_part:
        out['standards'].append(f"PDF/A-{pdfa_part}{pdfa_conf.lower()}" if pdfa_conf else f"PDF/A-{pdfa_part}")
    pdfx_ver = _find_val('GTS_PDFXVersion')
    if pdfx_ver:
        out['standards'].append(pdfx_ver)
    m_ua = re.search(r'pdfuaid:part[^>]*>([^<]+)<|pdfuaid:part\s*=\s*["\']([^"\']+)["\']', raw, flags=re.IGNORECASE)
    if m_ua:
        ua_p = (m_ua.group(1) or m_ua.group(2) or '').strip()
        if ua_p:
            out['standards'].append(f"PDF/UA-{ua_p}")

    # Parse xmpMM:History rdf:li stEvt:* entries cleanly via ElementTree (with regex fallback)
    try:
        m_rdf = re.search(r'<rdf:RDF\b.*?</rdf:RDF>', raw, flags=re.DOTALL | re.IGNORECASE)
        if m_rdf:
            root = ET.fromstring(m_rdf.group(0))
            for elem in root.iter():
                local = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag
                if local == 'History':
                    for li in elem.iter():
                        li_local = li.tag.split('}')[-1] if '}' in li.tag else li.tag
                        if li_local != 'li':
                            continue
                        ev = {}
                        for k_attr, v_attr in (li.attrib or {}).items():
                            kl = k_attr.split('}')[-1] if '}' in k_attr else k_attr
                            if kl in ('action', 'when', 'instanceID', 'softwareAgent', 'changed', 'parameters'):
                                ev[kl] = str(v_attr).strip()
                        for ch in li.iter():
                            cl = ch.tag.split('}')[-1] if '}' in ch.tag else ch.tag
                            if cl in ('action', 'when', 'instanceID', 'softwareAgent', 'changed', 'parameters') and (ch.text or '').strip():
                                ev[cl] = (ch.text or '').strip()
                        if ev.get('action') or ev.get('when') or ev.get('parameters'):
                            out['history'].append(ev)
                    break
    except Exception:
        pass

    return out


def _xml_esc(val: str) -> str:
    return (
        str(val or '')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
        .replace('"', '&quot;')
        .replace("'", '&apos;')
    )


def _build_iso_xmp_xml(
    title: str,
    authors: list,
    subject: str,
    keywords: str,
    creator_tool: str,
    producer: str,
    create_date_iso: str,
    modify_date_iso: str,
    doc_id: str,
    orig_doc_id: str,
    inst_id: str,
    last_modified_by: str,
    history_events: list,
    preserved_standards: list = None,
) -> str:
    """Builds a standards-compliant ISO 16684-1 / ISO 32000-1 XMP packet with full xmpMM:History."""
    author_items = ''.join(f'          <rdf:li>{_xml_esc(a)}</rdf:li>\n' for a in (authors or []) if str(a).strip())
    history_items = []
    for ev in (history_events or [])[-120:]:
        act = _xml_esc(ev.get('action') or 'edited')
        when = _xml_esc(ev.get('when') or modify_date_iso)
        iid = _xml_esc(ev.get('instanceID') or inst_id)
        agent = _xml_esc(ev.get('softwareAgent') or 'PDF Master Editor Pro')
        changed = _xml_esc(ev.get('changed') or '/content')
        params = _xml_esc(ev.get('parameters') or '')
        history_items.append(
            f'          <rdf:li rdf:parseType="Resource">\n'
            f'            <stEvt:action>{act}</stEvt:action>\n'
            f'            <stEvt:instanceID>{iid}</stEvt:instanceID>\n'
            f'            <stEvt:when>{when}</stEvt:when>\n'
            f'            <stEvt:softwareAgent>{agent}</stEvt:softwareAgent>\n'
            f'            <stEvt:changed>{changed}</stEvt:changed>\n'
            f'            <stEvt:parameters>{params}</stEvt:parameters>\n'
            f'          </rdf:li>'
        )
    history_xml = '\n'.join(history_items)

    std_blocks = []
    for st in (preserved_standards or []):
        m_a = re.match(r'^PDF/A-(\d+)([a-zA-Z]*)$', str(st).strip(), flags=re.IGNORECASE)
        if m_a:
            part_v, conf_v = m_a.group(1), (m_a.group(2) or 'B').upper()
            std_blocks.append(
                f'    <rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">\n'
                f'      <pdfaid:part>{_xml_esc(part_v)}</pdfaid:part>\n'
                f'      <pdfaid:conformance>{_xml_esc(conf_v)}</pdfaid:conformance>\n'
                f'    </rdf:Description>'
            )
    std_xml = ('\n' + '\n'.join(std_blocks)) if std_blocks else ''

    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="PDF Master Editor Pro ISO-16684-1">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '    <rdf:Description rdf:about=""\n'
        '      xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
        '      xmlns:pdf="http://ns.adobe.com/pdf/1.3/"\n'
        '      xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
        '      xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"\n'
        '      xmlns:stEvt="http://ns.adobe.com/xap/1.0/sType/ResourceEvent#"\n'
        '      xmlns:pdfx="http://ns.adobe.com/pdfx/1.3/">\n'
        f'      <dc:format>application/pdf</dc:format>\n'
        f'      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{_xml_esc(title)}</rdf:li></rdf:Alt></dc:title>\n'
        + (f'      <dc:creator><rdf:Seq>\n{author_items}      </rdf:Seq></dc:creator>\n' if author_items else '')
        + (f'      <dc:description><rdf:Alt><rdf:li xml:lang="x-default">{_xml_esc(subject)}</rdf:li></rdf:Alt></dc:description>\n' if subject else '')
        + (f'      <pdf:Keywords>{_xml_esc(keywords)}</pdf:Keywords>\n' if keywords else '')
        + f'      <pdf:Producer>{_xml_esc(producer)}</pdf:Producer>\n'
        + (f'      <xmp:CreatorTool>{_xml_esc(creator_tool)}</xmp:CreatorTool>\n' if creator_tool else '')
        + (f'      <xmp:CreateDate>{_xml_esc(create_date_iso)}</xmp:CreateDate>\n' if create_date_iso else '')
        + f'      <xmp:ModifyDate>{_xml_esc(modify_date_iso)}</xmp:ModifyDate>\n'
        + f'      <xmp:MetadataDate>{_xml_esc(modify_date_iso)}</xmp:MetadataDate>\n'
        + f'      <xmpMM:DocumentID>{_xml_esc(doc_id)}</xmpMM:DocumentID>\n'
        + f'      <xmpMM:OriginalDocumentID>{_xml_esc(orig_doc_id)}</xmpMM:OriginalDocumentID>\n'
        + f'      <xmpMM:InstanceID>{_xml_esc(inst_id)}</xmpMM:InstanceID>\n'
        + (f'      <pdfx:LastModifiedBy>{_xml_esc(last_modified_by)}</pdfx:LastModifiedBy>\n' if last_modified_by else '')
        + (
            '      <xmpMM:History>\n'
            '        <rdf:Seq>\n'
            f'{history_xml}\n'
            '        </rdf:Seq>\n'
            '      </xmpMM:History>\n'
            if history_xml else ''
        )
        + '    </rdf:Description>'
        + std_xml
        + '\n  </rdf:RDF>\n'
        '</x:xmpmeta>\n'
        '<?xpacket end="w"?>'
    )


def apply_iso_metadata_and_xmp(
    target_doc,
    base_meta: dict = None,
    base_xmp: str = '',
    user_meta: dict = None,
    history_entries: list = None,
    save_strategy: str = 'save',
):
    """
    Preserves original PDF Info metadata & CreationDate, updates ModDate + LastModifiedBy
    (strictly honoring excludeEmailFromPdf), and writes a standards-compliant ISO 16684-1
    XMP Metadata packet including full xmpMM:History revision events.
    """
    bm = dict(base_meta or target_doc.metadata or {})
    um = dict(user_meta or {}) if isinstance(user_meta, dict) else {}
    now_dt = _now_with_tz_offset(um.get('tzOffsetMinutes'))
    now_pdf = _format_pdf_date(now_dt)
    now_iso = now_dt.isoformat(timespec='seconds')

    mod_name = str(um.get('modifierName') or '').strip()[:80]
    mod_email = str(um.get('modifierEmail') or '').strip()[:120]
    exclude_email = bool(um.get('excludeEmailFromPdf', True))
    if not mod_name and um.get('author'):
        # Backward-compat with callers passing pre-formatted author
        raw_a = str(um.get('author')).strip()
        m_em = re.search(r'<([^>]+)>', raw_a)
        if m_em and exclude_email:
            mod_name = _strip_email_from_text(raw_a, m_em.group(1))
        else:
            mod_name = raw_a

    modifier_identity = ''
    if mod_name:
        modifier_identity = f"{mod_name} <{mod_email}>" if (mod_email and not exclude_email) else mod_name

    # Preserve original core Info fields (never wipe original Title/Author/CreationDate/Producer!)
    title = str(um.get('title') or bm.get('title') or '').strip()
    subject = str(um.get('subject') or bm.get('subject') or '').strip()
    keywords = str(um.get('keywords') or bm.get('keywords') or '').strip()
    orig_creator = str(bm.get('creator') or '').strip()
    creator = str(um.get('creator') or orig_creator or 'PDF Master Editor Pro').strip()
    orig_producer = str(bm.get('producer') or '').strip()
    if orig_producer and 'pdf master editor pro' not in orig_producer.lower():
        producer = f"{orig_producer}; PDF Master Editor Pro"
    else:
        producer = orig_producer or 'PDF Master Editor Pro'

    orig_creation_date = str(bm.get('creationDate') or '').strip()
    creation_date = orig_creation_date or now_pdf
    mod_date = now_pdf

    # Author merge: keep original author intact, append modifier identity without duplication
    orig_author = str(bm.get('author') or '').strip()
    author_segments = [s.strip() for s in orig_author.split(';') if s.strip()]
    if exclude_email and mod_email:
        author_segments = [_strip_email_from_text(s, mod_email) for s in author_segments]
        author_segments = [s for s in author_segments if s]
        keywords = _strip_email_from_text(keywords, mod_email)
        subject = _strip_email_from_text(subject, mod_email)
        creator = _strip_email_from_text(creator, mod_email)
        producer = _strip_email_from_text(producer, mod_email)

    if modifier_identity:
        low_name = mod_name.lower()
        low_email = mod_email.lower()
        matched_i = -1
        for i_seg, seg in enumerate(author_segments):
            sl = seg.lower()
            if sl == low_name or sl.startswith(low_name + ' <') or (low_email and low_email in sl):
                matched_i = i_seg
                break
        if matched_i >= 0:
            author_segments[matched_i] = modifier_identity
        else:
            author_segments.append(modifier_identity)

    if not exclude_email and mod_email:
        kw_parts = [k.strip() for k in keywords.replace(',', ';').split(';') if k.strip()]
        if not any(mod_email.lower() in k.lower() for k in kw_parts):
            kw_parts.append(f"Email: {mod_email}")
        keywords = '; '.join(kw_parts)

    final_author = '; '.join(author_segments)
    new_meta = {
        'title': title,
        'author': final_author,
        'subject': subject,
        'keywords': keywords,
        'creator': creator,
        'producer': producer,
        'creationDate': creation_date,
        'modDate': mod_date,
        'trapped': str(bm.get('trapped') or ''),
    }
    target_doc.set_metadata(new_meta)

    # Store custom /LastModifiedBy (and conditionally /ContactEmail) on PDF Info dict
    try:
        info_ref = target_doc.xref_get_key(-1, 'Info')
        if info_ref and info_ref[0] == 'xref':
            info_xref = int(str(info_ref[1]).split()[0])
            if modifier_identity:
                target_doc.xref_set_key(info_xref, 'LastModifiedBy', _pdf_literal_escape(modifier_identity))
            if exclude_email:
                target_doc.xref_set_key(info_xref, 'ContactEmail', 'null')
                target_doc.xref_set_key(info_xref, 'AuthorEmail', 'null')
            elif mod_email:
                target_doc.xref_set_key(info_xref, 'ContactEmail', _pdf_literal_escape(mod_email))
    except Exception:
        pass

    # Build ISO 16684-1 XMP Metadata with xmpMM:History revision events
    parsed_xmp = parse_xmp_metadata(base_xmp or (target_doc.get_xml_metadata() or ''))
    doc_id = parsed_xmp.get('documentId') or f"uuid:{uuid.uuid4()}"
    orig_doc_id = parsed_xmp.get('originalDocumentId') or doc_id
    new_inst_id = f"uuid:{uuid.uuid4()}"
    create_date_iso = parsed_xmp.get('createDate') or _pdf_date_to_iso(creation_date)

    ev_list = list(parsed_xmp.get('history') or [])
    if not ev_list:
        orig_desc = f"Original document created"
        if orig_author:
            orig_desc += f" by {orig_author}"
        if orig_producer:
            orig_desc += f" ({orig_producer})"
        ev_list.append({
            'action': 'created',
            'instanceID': f"uuid:{uuid.uuid4()}",
            'when': create_date_iso or now_iso,
            'softwareAgent': orig_creator or orig_producer or 'Original PDF Producer',
            'changed': '/',
            'parameters': orig_desc,
        })

    # Append active edits from streaming history.jsonl + client sessionActions
    seen_sigs = {(e.get('when', ''), e.get('parameters', '')) for e in ev_list}
    for he in (history_entries or []):
        if not isinstance(he, dict):
            continue
        ts_val = he.get('ts')
        try:
            if isinstance(ts_val, (int, float)) and ts_val > 0:
                ev_dt = datetime.datetime.fromtimestamp(float(ts_val), tz=now_dt.tzinfo)
                ev_when = ev_dt.isoformat(timespec='seconds')
            elif isinstance(ts_val, str) and ts_val.strip():
                ev_when = _pdf_date_to_iso(ts_val)
            else:
                ev_when = now_iso
        except Exception:
            ev_when = now_iso
        act_code = str(he.get('action') or 'EDIT').upper()
        st_act = 'converted' if 'OCR' in act_code else ('signed' if 'SIGN' in act_code else 'edited')
        det = str(he.get('details') or act_code).strip()[:220]
        if exclude_email and mod_email:
            det = _strip_email_from_text(det, mod_email)
        param_str = f"{det} | Modified by: {modifier_identity}" if modifier_identity else det
        sig_k = (ev_when, param_str)
        if sig_k not in seen_sigs:
            seen_sigs.add(sig_k)
            ev_list.append({
                'action': st_act,
                'instanceID': f"uuid:{uuid.uuid4()}",
                'when': ev_when,
                'softwareAgent': 'PDF Master Editor Pro',
                'changed': '/pages' if ('PAGE' in act_code or 'REORDER' in act_code or 'MERGE' in act_code) else '/content',
                'parameters': param_str,
            })

    for sa in (um.get('sessionActions') or []):
        if not isinstance(sa, dict):
            continue
        det = str(sa.get('details') or sa.get('action') or '').strip()[:220]
        if not det:
            continue
        if exclude_email and mod_email:
            det = _strip_email_from_text(det, mod_email)
        ev_when = str(sa.get('when') or now_iso).strip()
        param_str = f"{det} | Modified by: {modifier_identity}" if modifier_identity else det
        sig_k = (ev_when, param_str)
        if sig_k not in seen_sigs:
            seen_sigs.add(sig_k)
            ev_list.append({
                'action': 'edited',
                'instanceID': f"uuid:{uuid.uuid4()}",
                'when': ev_when,
                'softwareAgent': 'PDF Master Editor Pro',
                'changed': '/content',
                'parameters': param_str,
            })

    save_param = f"Saved PDF ({save_strategy})"
    if modifier_identity:
        save_param += f" | Modified by: {modifier_identity}"
    ev_list.append({
        'action': 'saved',
        'instanceID': new_inst_id,
        'when': now_iso,
        'softwareAgent': 'PDF Master Editor Pro',
        'changed': '/content; /metadata',
        'parameters': save_param,
    })

    xmp_xml = _build_iso_xmp_xml(
        title=title,
        authors=author_segments,
        subject=subject,
        keywords=keywords,
        creator_tool=creator,
        producer=producer,
        create_date_iso=create_date_iso,
        modify_date_iso=now_iso,
        doc_id=doc_id,
        orig_doc_id=orig_doc_id,
        inst_id=new_inst_id,
        last_modified_by=modifier_identity,
        history_events=ev_list,
        preserved_standards=parsed_xmp.get('standards'),
    )
    try:
        target_doc.set_xml_metadata(xmp_xml)
    except Exception:
        pass
    return new_meta
def _make_page_uid(idx: int) -> str:
    return f"p_{idx + 1:04d}_{uuid.uuid4().hex[:6]}"


def _extract_doc_page_descriptors(pdf_path: str, source_tag: str, rel_source_file: str, password: str = None) -> tuple:
    """Opens PDF directly from disk via PyMuPDF (minimal RAM) and returns page descriptors + security info."""
    if pymupdf is None:
        raise RuntimeError('PyMuPDF is required for streaming document inspection.')
    doc = pymupdf.open(pdf_path)
    try:
        is_enc = bool(doc.is_encrypted)
        unlocked = True
        if is_enc:
            if password is not None:
                unlocked = bool(doc.authenticate(password))
            else:
                unlocked = bool(doc.authenticate(''))
        perms_raw = int(getattr(doc, 'permissions', 0) or 0)
        permissions = {
            'canPrint': bool(perms_raw & pymupdf.PDF_PERM_PRINT) if is_enc else True,
            'canModify': bool(perms_raw & pymupdf.PDF_PERM_MODIFY) if is_enc else True,
            'canCopy': bool(perms_raw & pymupdf.PDF_PERM_COPY) if is_enc else True,
            'canAnnotate': bool(perms_raw & pymupdf.PDF_PERM_ANNOTATE) if is_enc else True,
            'canAssemble': bool(perms_raw & pymupdf.PDF_PERM_ASSEMBLE) if is_enc else True,
        }
        pages = []
        if unlocked:
            for i in range(len(doc)):
                pg = doc[i]
                rect = pg.rect
                rot = int((getattr(pg, 'rotation', 0) or 0) % 360)
                cb = pg.cropbox
                pages.append({
                    'pageUid': _make_page_uid(i),
                    'source': source_tag,
                    'sourceFile': rel_source_file,
                    'sourcePageIndex': i,
                    'overrideFile': None,
                    'rotation': rot,
                    'width': round(float(rect.width), 3),
                    'height': round(float(rect.height), 3),
                    'viewBox': [
                        round(float(cb.x0), 3),
                        round(float(cb.y0), 3),
                        round(float(cb.x1), 3),
                        round(float(cb.y1), 3),
                    ],
                    'rev': 1,
                })
        return pages, {'isEncrypted': is_enc, 'unlocked': unlocked, 'permissions': permissions}
    finally:
        doc.close()


# ==============================================================================
# 1. CHUNKED BINARY UPLOAD APIs (init -> upload-chunk -> finalize / merge-finalize)
# ==============================================================================

def init_upload(session_id: str, filename: str = 'document.pdf', file_size: int = 0, purpose: str = 'base', doc_id: str = None) -> dict:
    file_size = int(file_size or 0)
    check_quotas(session_id, file_size)
    purpose = 'merge' if str(purpose).lower() == 'merge' else 'base'
    if purpose == 'merge':
        if not doc_id:
            raise ValueError('docId is required for merge uploads.')
        doc_dir = get_doc_dir(session_id, doc_id, create=False)
        if not os.path.isfile(_manifest_path(doc_dir)):
            raise FileNotFoundError(f'Document {doc_id} not found.')
    else:
        doc_id = f"doc_{uuid.uuid4().hex[:16]}"
        doc_dir = get_doc_dir(session_id, doc_id, create=True)

    upload_id = f"up_{uuid.uuid4().hex[:12]}"
    part_path = os.path.join(doc_dir, 'uploads', f'{upload_id}.part')
    meta_path = os.path.join(doc_dir, 'uploads', f'{upload_id}.meta.json')

    with open(part_path, 'wb') as f:
        pass
    clean_name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]+', '_', str(filename or 'document.pdf'))[:180]
    meta = {
        'uploadId': upload_id,
        'docId': doc_id,
        'purpose': purpose,
        'filename': clean_name,
        'expectedSize': file_size,
        'receivedBytes': 0,
        'chunksReceived': 0,
        'createdAt': time.time(),
    }
    _atomic_write_json(meta_path, meta)
    _touch_session(os.path.dirname(doc_dir))
    return {
        'success': True,
        'docId': doc_id,
        'uploadId': upload_id,
        'chunkSize': CHUNK_SIZE_BYTES,
        'maxDocBytes': MAX_DOC_BYTES,
    }


def write_upload_chunk(session_id: str, doc_id: str, upload_id: str, chunk_index: int, total_chunks: int, chunk_bytes: bytes, chunk_offset: int = None) -> dict:
    if len(chunk_bytes) > MAX_UPLOAD_CHUNK_BYTES:
        raise ValueError(f'Chunk exceeds maximum chunk size ({MAX_UPLOAD_CHUNK_BYTES // (1024 * 1024)} MB).')
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    uid = _safe_id(upload_id, 'upload_id')
    part_path = os.path.join(doc_dir, 'uploads', f'{uid}.part')
    meta_path = os.path.join(doc_dir, 'uploads', f'{uid}.meta.json')
    if not os.path.isfile(meta_path):
        raise FileNotFoundError('Upload session expired or not found.')

    with doc_lock(doc_dir):
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        new_total = int(meta.get('receivedBytes', 0)) + len(chunk_bytes)
        if new_total > MAX_DOC_BYTES:
            raise ValueError(f'Document exceeds max size ({MAX_DOC_BYTES // (1024 * 1024)} MB).')
        if chunk_offset is not None and chunk_offset >= 0:
            mode = 'r+b' if os.path.exists(part_path) else 'wb'
            with open(part_path, mode) as pf:
                pf.seek(int(chunk_offset))
                pf.write(chunk_bytes)
        else:
            with open(part_path, 'ab') as pf:
                pf.write(chunk_bytes)
        meta['receivedBytes'] = os.path.getsize(part_path)
        meta['chunksReceived'] = int(meta.get('chunksReceived', 0)) + 1
        meta['lastChunkIndex'] = int(chunk_index)
        meta['totalChunks'] = int(total_chunks)
        _atomic_write_json(meta_path, meta)
        _touch_session(os.path.dirname(doc_dir))
        return {
            'success': True,
            'docId': doc_id,
            'uploadId': uid,
            'chunkIndex': int(chunk_index),
            'receivedBytes': meta['receivedBytes'],
        }


def finalize_upload(session_id: str, doc_id: str, upload_id: str, password: str = None) -> dict:
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    uid = _safe_id(upload_id, 'upload_id')
    part_path = os.path.join(doc_dir, 'uploads', f'{uid}.part')
    meta_path = os.path.join(doc_dir, 'uploads', f'{uid}.meta.json')
    if not os.path.isfile(part_path):
        raise FileNotFoundError('Uploaded data file missing.')

    valid, reason = validate_pdf_header_on_disk(part_path)
    if not valid:
        try:
            os.remove(part_path)
            if os.path.exists(meta_path):
                os.remove(meta_path)
        except OSError:
            pass
        raise ValueError(reason)

    with doc_lock(doc_dir):
        filename = 'document.pdf'
        if os.path.isfile(meta_path):
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)
                filename = meta.get('filename', filename)
            try:
                os.remove(meta_path)
            except OSError:
                pass

        base_path = os.path.join(doc_dir, 'base.pdf')
        os.replace(part_path, base_path)
        if os.name != 'nt':
            try:
                os.chmod(base_path, 0o640)
            except Exception:
                pass

        # Phase 4: Automatic bomb guard & active-script sanitization on ingest (/JavaScript, /OpenAction, /AA, /Launch, /RichMedia, exec /EmbeddedFiles)
        security_report = {'scanned': False, 'threatsDetected': 0, 'threatsStripped': 0, 'categories': [], 'details': []}
        if AUTO_SANITIZE_ON_INGEST and pdf_sanitizer is not None:
            try:
                security_report = pdf_sanitizer.scan_and_sanitize_pdf_file(base_path, password=password)
            except ValueError:
                try:
                    os.remove(base_path)
                except OSError:
                    pass
                raise

        pages, sec_info = _extract_doc_page_descriptors(base_path, 'base', 'base.pdf', password=password)

        # Phase 3: Auto-linearize large unencrypted PDFs via qpdf for instant HTTP 206 Page 1 streaming
        is_linearized = False
        if not sec_info.get('isEncrypted'):
            is_linearized = linearize_pdf_on_disk(base_path, force=False)
        else:
            is_linearized = is_pdf_linearized_on_disk(base_path)

        now = time.time()
        manifest = {
            'docId': doc_id,
            'sessionId': session_id,
            'filename': filename,
            'rev': 1,
            'baseFile': 'base.pdf',
            'baseSize': os.path.getsize(base_path),
            'isLinearized': bool(is_linearized),
            'isEncrypted': sec_info['isEncrypted'],
            'unlocked': sec_info['unlocked'],
            'permissions': sec_info['permissions'],
            'securityReport': security_report,
            'hasRedactions': False,
            'hasStructuralEdits': False,
            'createdAt': now,
            'updatedAt': now,
            'undoCursor': 0,
            'historyCount': 0,
            'pages': pages,
            'overlays': {},
        }
        _save_manifest(doc_dir, manifest)
        _write_history_lines(doc_dir, [])
        _touch_session(os.path.dirname(doc_dir))
        return {
            'success': True,
            'docId': doc_id,
            'rev': 1,
            'filename': filename,
            'fileSize': manifest['baseSize'],
            'pageCount': len(pages),
            'isLinearized': bool(is_linearized),
            'isEncrypted': sec_info['isEncrypted'],
            'unlocked': sec_info['unlocked'],
            'permissions': sec_info['permissions'],
            'securityReport': security_report,
            'streamUrl': f'/api/docs/{doc_id}/stream?rev=1',
            'pages': pages,
            'canUndo': False,
            'canRedo': False,
        }


def finalize_merge_upload(session_id: str, doc_id: str, upload_id: str, insert_index: int = -1, password: str = None) -> dict:
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    uid = _safe_id(upload_id, 'upload_id')
    part_path = os.path.join(doc_dir, 'uploads', f'{uid}.part')
    meta_path = os.path.join(doc_dir, 'uploads', f'{uid}.meta.json')
    if not os.path.isfile(part_path):
        raise FileNotFoundError('Uploaded merge PDF missing.')

    valid, reason = validate_pdf_header_on_disk(part_path)
    if not valid:
        try:
            os.remove(part_path)
            if os.path.exists(meta_path):
                os.remove(meta_path)
        except OSError:
            pass
        raise ValueError(reason)

    with doc_lock(doc_dir):
        _, manifest = load_manifest(session_id, doc_id)
        if os.path.exists(meta_path):
            try:
                os.remove(meta_path)
            except OSError:
                pass

        merge_rel = f"merged/m_{uuid.uuid4().hex[:10]}.pdf"
        merge_abs = os.path.join(doc_dir, merge_rel)
        os.replace(part_path, merge_abs)
        if os.name != 'nt':
            try:
                os.chmod(merge_abs, 0o640)
            except Exception:
                pass

        # Phase 4: Auto-sanitize appended + PDF before attaching it to the document!
        security_report = {'scanned': False, 'threatsDetected': 0, 'threatsStripped': 0, 'categories': [], 'details': []}
        if AUTO_SANITIZE_ON_INGEST and pdf_sanitizer is not None:
            try:
                security_report = pdf_sanitizer.scan_and_sanitize_pdf_file(merge_abs, password=password)
            except ValueError:
                try:
                    os.remove(merge_abs)
                except OSError:
                    pass
                raise

        inserted_pages, _ = _extract_doc_page_descriptors(merge_abs, 'merged', merge_rel, password=password)
        cur_pages = list(manifest.get('pages', []))
        if insert_index < 0 or insert_index > len(cur_pages):
            insert_index = len(cur_pages)

        new_rev = int(manifest.get('rev', 1)) + 1
        for p in inserted_pages:
            p['rev'] = new_rev
        prev_pages_snap = [dict(p) for p in cur_pages]
        cur_pages[insert_index:insert_index] = inserted_pages
        manifest['pages'] = cur_pages
        manifest['rev'] = new_rev
        manifest['hasStructuralEdits'] = True

        _append_history_entry(doc_dir, manifest, {
            'rev': new_rev,
            'ts': time.time(),
            'type': 'merge_pages',
            'action': 'MERGE_PDF',
            'insertIndex': insert_index,
            'insertedPageUids': [p['pageUid'] for p in inserted_pages],
            'prevPages': prev_pages_snap,
            'newPages': [dict(p) for p in cur_pages],
        })
        _save_manifest(doc_dir, manifest)
        return {
            'success': True,
            'docId': doc_id,
            'rev': new_rev,
            'insertIndex': insert_index,
            'insertedPages': inserted_pages,
            'pageCount': len(cur_pages),
            'securityReport': security_report,
            'canUndo': manifest['undoCursor'] > 0,
            'canRedo': manifest['undoCursor'] < manifest['historyCount'],
        }


# ==============================================================================
# 2. SINGLE-PAGE & SLIDING-WINDOW ACCESSORS + DELTA OVERRIDE COMMITS
# ==============================================================================

def resolve_page_entry(manifest: dict, page_uid: str = None, page_index: int = None) -> tuple:
    pages = manifest.get('pages', [])
    if page_uid:
        for idx, p in enumerate(pages):
            if p.get('pageUid') == page_uid:
                return idx, p
    if page_index is not None:
        idx = int(page_index)
        if 0 <= idx < len(pages):
            return idx, pages[idx]
    raise IndexError(f'Page not found (pageUid={page_uid}, pageIndex={page_index})')


_SAFE_REL_PATH_RE = re.compile(r'^[A-Za-z0-9._/\-]+$')


def _safe_doc_child_path(doc_dir: str, rel_file: str) -> str:
    """Resolves a manifest-referenced relative path strictly inside doc_dir and SESSIONS_DIR."""
    clean_rel = str(rel_file or '').replace('\\', '/').lstrip('/')
    if not clean_rel or '..' in clean_rel.split('/') or not _SAFE_REL_PATH_RE.fullmatch(clean_rel):
        return ''
    real_store = os.path.realpath(SESSIONS_DIR)
    real_doc = os.path.normpath(os.path.realpath(doc_dir))
    if not real_doc.startswith(real_store + os.sep):
        raise PermissionError('Path escapes session store boundary')
    real_cand = os.path.normpath(os.path.realpath(os.path.join(real_doc, clean_rel)))
    if not real_cand.startswith(real_doc + os.sep) or not real_cand.startswith(real_store + os.sep):
        return ''
    return _ensure_within_store(real_cand)


def _open_source_for_entry(doc_dir: str, entry: dict, password: str = None):
    real_store = os.path.realpath(SESSIONS_DIR)
    real_doc = os.path.normpath(os.path.realpath(doc_dir))
    if not real_doc.startswith(real_store + os.sep):
        raise PermissionError('Path escapes session store boundary')
    if entry.get('overrideFile'):
        ov_abs = _safe_doc_child_path(real_doc, entry['overrideFile'])
        if ov_abs:
            ov_norm = os.path.normpath(ov_abs)
            if ov_norm.startswith(real_store + os.sep) and ov_norm.startswith(real_doc + os.sep) and os.path.isfile(ov_norm):
                d = pymupdf.open(ov_norm)
                if d.is_encrypted and password:
                    d.authenticate(password)
                return d, 0, True
    if entry.get('source') == 'blank' or not entry.get('sourceFile'):
        d = pymupdf.open()
        d.new_page(width=float(entry.get('width', 595.28)), height=float(entry.get('height', 841.89)))
        return d, 0, True
    src_abs = _safe_doc_child_path(doc_dir, entry['sourceFile'])
    if not src_abs:
        raise PermissionError('Invalid source file reference in manifest')
    d = pymupdf.open(src_abs)
    if d.is_encrypted and password is not None:
        d.authenticate(password)
    return d, int(entry.get('sourcePageIndex', 0)), False


def open_single_page_doc(doc_dir: str, entry: dict, password: str = None):
    """Returns a standalone 1-page PyMuPDF document for the given logical page entry."""
    src_doc, src_idx, is_already_single = _open_source_for_entry(doc_dir, entry, password=password)
    if is_already_single and len(src_doc) == 1:
        return src_doc
    try:
        one = pymupdf.open()
        one.insert_pdf(src_doc, from_page=src_idx, to_page=src_idx)
        rot = int((entry.get('rotation', 0) or 0) % 360)
        if rot and len(one) == 1 and int((one[0].rotation or 0) % 360) != rot:
            one[0].set_rotation(rot)
        return one
    finally:
        src_doc.close()


def open_page_window_doc(doc_dir: str, manifest: dict, page_indices: list, password: str = None):
    """Opens a compact multi-page working PyMuPDF document containing ONLY the requested page indices."""
    real_store = os.path.realpath(SESSIONS_DIR)
    real_doc = os.path.normpath(os.path.realpath(doc_dir))
    if not real_doc.startswith(real_store + os.sep):
        raise PermissionError('Path escapes session store boundary')
    work = pymupdf.open()
    open_cache = {}
    pages = manifest.get('pages', [])
    try:
        for p_idx in page_indices:
            entry = pages[p_idx]
            if entry.get('overrideFile'):
                ov_abs = _safe_doc_child_path(real_doc, entry['overrideFile'])
                if ov_abs:
                    ov_norm = os.path.normpath(ov_abs)
                    if ov_norm.startswith(real_store + os.sep) and ov_norm.startswith(real_doc + os.sep) and os.path.isfile(ov_norm):
                        d = pymupdf.open(ov_norm)
                        try:
                            if d.is_encrypted and password:
                                d.authenticate(password)
                            work.insert_pdf(d, from_page=0, to_page=0)
                        finally:
                            d.close()
                        continue
            if entry.get('source') == 'blank' or not entry.get('sourceFile'):
                work.new_page(width=float(entry.get('width', 595.28)), height=float(entry.get('height', 841.89)))
                continue
            src_abs = _safe_doc_child_path(doc_dir, entry['sourceFile'])
            if not src_abs:
                raise PermissionError('Invalid source file reference in manifest')
            src_doc = open_cache.get(src_abs)
            if src_doc is None:
                src_doc = pymupdf.open(src_abs)
                if src_doc.is_encrypted and password is not None:
                    src_doc.authenticate(password)
                open_cache[src_abs] = src_doc
            s_idx = int(entry.get('sourcePageIndex', 0))
            work.insert_pdf(src_doc, from_page=s_idx, to_page=s_idx)
            rot = int((entry.get('rotation', 0) or 0) % 360)
            if rot and int((work[-1].rotation or 0) % 360) != rot:
                work[-1].set_rotation(rot)
        return work
    finally:
        for d in open_cache.values():
            try:
                d.close()
            except Exception:
                pass


def extract_single_page_slice_bytes(doc, page_idx: int) -> tuple:
    """Extracts 1 page from a PyMuPDF doc as optimized PDF bytes + refreshed geometry meta."""
    one = pymupdf.open()
    try:
        one.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        pg = one[0]
        rect = pg.rect
        cb = pg.cropbox
        meta = {
            'width': round(float(rect.width), 3),
            'height': round(float(rect.height), 3),
            'rotation': int((getattr(pg, 'rotation', 0) or 0) % 360),
            'viewBox': [round(float(cb.x0), 3), round(float(cb.y0), 3), round(float(cb.x1), 3), round(float(cb.y1), 3)],
        }
        raw = one.tobytes(garbage=3, deflate=True)
        return raw, meta
    finally:
        one.close()


def get_single_page_file_or_bytes(session_id: str, doc_id: str, page_uid: str = None, page_index: int = None, password: str = None) -> tuple:
    """Returns (rel_file_or_None, pdf_bytes_or_None, entry, rev) for fast 1-page binary serving."""
    doc_dir, manifest = load_manifest(session_id, doc_id)
    real_store = os.path.realpath(SESSIONS_DIR)
    real_doc = os.path.normpath(os.path.realpath(doc_dir))
    if not real_doc.startswith(real_store + os.sep):
        raise PermissionError('Path escapes session store boundary')
    idx, entry = resolve_page_entry(manifest, page_uid=page_uid, page_index=page_index)
    rev = int(manifest.get('rev', 1))
    if entry.get('overrideFile'):
        ov_abs = _safe_doc_child_path(real_doc, entry['overrideFile'])
        if ov_abs:
            ov_norm = os.path.normpath(ov_abs)
            if ov_norm.startswith(real_store + os.sep) and ov_norm.startswith(real_doc + os.sep) and os.path.isfile(ov_norm):
                return entry['overrideFile'], None, entry, rev
    one = open_single_page_doc(doc_dir, entry, password=password)
    try:
        raw = one.tobytes(garbage=3, deflate=True)
        return None, raw, entry, rev
    finally:
        one.close()


def commit_page_overrides(
    session_id: str,
    doc_id: str,
    overrides_map: dict,
    action_name: str,
    details: str = '',
    insert_overflow_after_uid: str = None,
    overflow_pages_bytes: list = None,
    mark_redacted: bool = False,
) -> dict:
    """
    Atomically writes 1 or more single-page override PDFs into pages/,
    updates manifest.json, and appends ONE single Undo record to history.jsonl.
    overrides_map: { page_uid: (pdf_bytes, meta_dict) }
    overflow_pages_bytes: list of (pdf_bytes, meta_dict) newly generated overflow pages
    """
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    with doc_lock(doc_dir):
        _, manifest = load_manifest(session_id, doc_id)
        new_rev = int(manifest.get('rev', 1)) + 1
        pages = list(manifest.get('pages', []))
        prev_pages_snap = [dict(p) for p in pages]
        changes = {}
        affected_uids = []
        affected_indices = []

        uid_to_idx = {p['pageUid']: i for i, p in enumerate(pages)}
        for p_uid, (pdf_bytes, meta) in overrides_map.items():
            if p_uid not in uid_to_idx:
                continue
            p_idx = uid_to_idx[p_uid]
            entry = dict(pages[p_idx])
            prev_ov = entry.get('overrideFile')
            prev_meta = {
                'width': entry.get('width'),
                'height': entry.get('height'),
                'rotation': entry.get('rotation', 0),
                'viewBox': entry.get('viewBox'),
                'rev': entry.get('rev', 1),
            }
            ov_rel = f"pages/{_safe_id(p_uid, 'page_uid')}_r{new_rev}.pdf"
            _atomic_write_bytes(os.path.join(doc_dir, ov_rel), pdf_bytes)
            entry['overrideFile'] = ov_rel
            entry['rev'] = new_rev
            if isinstance(meta, dict):
                for k in ('width', 'height', 'rotation', 'viewBox'):
                    if k in meta and meta[k] is not None:
                        entry[k] = meta[k]
            pages[p_idx] = entry
            affected_uids.append(p_uid)
            affected_indices.append(p_idx)
            changes[p_uid] = {
                'prevOverride': prev_ov,
                'newOverride': ov_rel,
                'prevMeta': prev_meta,
                'newMeta': {
                    'width': entry.get('width'),
                    'height': entry.get('height'),
                    'rotation': entry.get('rotation', 0),
                    'viewBox': entry.get('viewBox'),
                    'rev': new_rev,
                },
            }

        added_pages_out = []
        if overflow_pages_bytes:
            insert_pos = len(pages)
            if insert_overflow_after_uid and insert_overflow_after_uid in uid_to_idx:
                insert_pos = uid_to_idx[insert_overflow_after_uid] + 1
            for k, (ov_bytes, ov_meta) in enumerate(overflow_pages_bytes):
                ov_uid = _make_page_uid(insert_pos + k)
                ov_rel = f"pages/{ov_uid}_r{new_rev}.pdf"
                _atomic_write_bytes(os.path.join(doc_dir, ov_rel), ov_bytes)
                new_entry = {
                    'pageUid': ov_uid,
                    'source': 'override',
                    'sourceFile': ov_rel,
                    'sourcePageIndex': 0,
                    'overrideFile': ov_rel,
                    'rotation': int((ov_meta or {}).get('rotation', 0) or 0),
                    'width': (ov_meta or {}).get('width', 595.28),
                    'height': (ov_meta or {}).get('height', 841.89),
                    'viewBox': (ov_meta or {}).get('viewBox', [0, 0, 595.28, 841.89]),
                    'rev': new_rev,
                }
                pages.insert(insert_pos + k, new_entry)
                added_pages_out.append(new_entry)
                affected_uids.append(ov_uid)
                affected_indices.append(insert_pos + k)

        manifest['pages'] = pages
        manifest['rev'] = new_rev
        if mark_redacted:
            manifest['hasRedactions'] = True
        if added_pages_out:
            manifest['hasStructuralEdits'] = True

        entry_type = 'multi_override' if (len(changes) > 1 or added_pages_out) else 'page_override'
        hist_item = {
            'rev': new_rev,
            'ts': time.time(),
            'type': entry_type,
            'action': str(action_name or 'PAGE_EDIT')[:64],
            'details': str(details or '')[:300],
            'changes': changes,
            'addedPages': added_pages_out,
        }
        if added_pages_out:
            hist_item['prevPages'] = prev_pages_snap
            hist_item['newPages'] = [dict(p) for p in pages]
        _append_history_entry(doc_dir, manifest, hist_item)
        _save_manifest(doc_dir, manifest)
        return {
            'rev': new_rev,
            'undoCursor': manifest['undoCursor'],
            'historyCount': manifest['historyCount'],
            'canUndo': manifest['undoCursor'] > 0,
            'canRedo': manifest['undoCursor'] < manifest['historyCount'],
            'affectedPageUids': affected_uids,
            'affectedPageIndices': affected_indices,
            'addedPages': added_pages_out,
            'pages': [
                {
                    'pageUid': p['pageUid'],
                    'source': p.get('source', 'base'),
                    'rotation': int(p.get('rotation', 0) or 0),
                    'width': p.get('width', 595.28),
                    'height': p.get('height', 841.89),
                    'viewBox': p.get('viewBox', [0, 0, p.get('width', 595.28), p.get('height', 841.89)]),
                }
                for p in pages
            ],
            'pageCount': len(pages),
        }


def save_overlay(session_id: str, doc_id: str, page_uid: str, overlay_data: dict, record_undo: bool = False) -> dict:
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    p_uid = _safe_id(page_uid, 'page_uid')
    with doc_lock(doc_dir):
        _, manifest = load_manifest(session_id, doc_id)
        overlays = manifest.setdefault('overlays', {})
        prev_ov = overlays.get(p_uid)
        overlays[p_uid] = overlay_data if isinstance(overlay_data, dict) else {'version': 1, 'objects': []}
        new_rev = int(manifest.get('rev', 1))
        if record_undo:
            new_rev += 1
            manifest['rev'] = new_rev
            _append_history_entry(doc_dir, manifest, {
                'rev': new_rev,
                'ts': time.time(),
                'type': 'overlay',
                'action': 'OVERLAY_EDIT',
                'pageUid': p_uid,
                'prevOverlay': prev_ov,
                'newOverlay': overlays[p_uid],
            })
        _save_manifest(doc_dir, manifest)
        return {
            'success': True,
            'docId': doc_id,
            'rev': new_rev,
            'pageUid': p_uid,
            'canUndo': manifest.get('undoCursor', 0) > 0,
            'canRedo': manifest.get('undoCursor', 0) < manifest.get('historyCount', 0),
        }


def apply_structure_op(session_id: str, doc_id: str, op: str, params: dict) -> dict:
    """Fast <5 ms page-table mutations (reorder, delete, rotate, add_blank) backed by history.jsonl."""
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    op = str(op or '').strip().lower()
    with doc_lock(doc_dir):
        _, manifest = load_manifest(session_id, doc_id)
        pages = list(manifest.get('pages', []))
        prev_pages_snap = [dict(p) for p in pages]
        affected_uids = []
        new_rev = int(manifest.get('rev', 1)) + 1

        if op == 'rotate':
            idx, entry = resolve_page_entry(manifest, page_uid=params.get('pageUid'), page_index=params.get('pageIndex'))
            deg = int(params.get('degrees', 90) or 90)
            updated = dict(entry)
            updated['rotation'] = int(((updated.get('rotation', 0) or 0) + deg) % 360)
            if abs(deg) % 180 == 90:
                updated['width'], updated['height'] = updated.get('height', 841.89), updated.get('width', 595.28)
            updated['rev'] = new_rev
            pages[idx] = updated
            affected_uids.append(updated['pageUid'])
        elif op == 'delete':
            idx, entry = resolve_page_entry(manifest, page_uid=params.get('pageUid'), page_index=params.get('pageIndex'))
            affected_uids.append(entry['pageUid'])
            pages.pop(idx)
        elif op == 'reorder':
            mapping = params.get('mapping')
            if isinstance(mapping, list) and len(mapping) == len(pages):
                pages = [pages[int(i)] for i in mapping]
            else:
                from_idx = int(params.get('fromIndex', 0))
                to_idx = int(params.get('toIndex', 0))
                moved = pages.pop(from_idx)
                pages.insert(to_idx, moved)
                affected_uids.append(moved['pageUid'])
        elif op == 'add_blank':
            at_idx = int(params.get('atIndex', len(pages)))
            if at_idx < 0 or at_idx > len(pages):
                at_idx = len(pages)
            w = float(params.get('width', 595.28) or 595.28)
            h = float(params.get('height', 841.89) or 841.89)
            b_uid = _make_page_uid(at_idx)
            blank_entry = {
                'pageUid': b_uid,
                'source': 'blank',
                'sourceFile': None,
                'sourcePageIndex': 0,
                'overrideFile': None,
                'rotation': 0,
                'width': round(w, 3),
                'height': round(h, 3),
                'viewBox': [0, 0, round(w, 3), round(h, 3)],
                'rev': new_rev,
            }
            pages.insert(at_idx, blank_entry)
            affected_uids.append(b_uid)
        else:
            raise ValueError(f'Unsupported structure op: {op}')

        manifest['pages'] = pages
        manifest['rev'] = new_rev
        manifest['hasStructuralEdits'] = True
        _append_history_entry(doc_dir, manifest, {
            'rev': new_rev,
            'ts': time.time(),
            'type': 'page_structure',
            'action': f'STRUCTURE_{op.upper()}',
            'op': op,
            'affectedPageUids': affected_uids,
            'prevPages': prev_pages_snap,
            'newPages': [dict(p) for p in pages],
        })
        _save_manifest(doc_dir, manifest)
        return {
            'success': True,
            'docId': doc_id,
            'rev': new_rev,
            'pageCount': len(pages),
            'pages': pages,
            'affectedPageUids': affected_uids,
            'canUndo': manifest['undoCursor'] > 0,
            'canRedo': manifest['undoCursor'] < manifest['historyCount'],
        }


# ==============================================================================
# 3. DISK-BACKED UNDO / REDO (< 5 ms POINTER FLIP IN manifest.json)
# ==============================================================================

def _apply_history_transition(manifest: dict, entry: dict, direction: str) -> tuple:
    """Applies one history.jsonl entry backward ('undo') or forward ('redo') to manifest."""
    is_undo = (direction == 'undo')
    etype = entry.get('type')
    affected_uids = []
    structural_changed = False

    if etype in ('page_override', 'multi_override'):
        if entry.get('prevPages') and entry.get('newPages'):
            manifest['pages'] = [dict(p) for p in (entry['prevPages'] if is_undo else entry['newPages'])]
            structural_changed = True
        pages = manifest.get('pages', [])
        uid_to_idx = {p['pageUid']: i for i, p in enumerate(pages)}
        for p_uid, ch in (entry.get('changes') or {}).items():
            affected_uids.append(p_uid)
            if p_uid in uid_to_idx:
                idx = uid_to_idx[p_uid]
                ent = dict(pages[idx])
                ent['overrideFile'] = ch.get('prevOverride') if is_undo else ch.get('newOverride')
                meta = (ch.get('prevMeta') if is_undo else ch.get('newMeta')) or {}
                for k in ('width', 'height', 'rotation', 'viewBox', 'rev'):
                    if k in meta and meta[k] is not None:
                        ent[k] = meta[k]
                pages[idx] = ent
        for ap in (entry.get('addedPages') or []):
            if ap.get('pageUid') and ap['pageUid'] not in affected_uids:
                affected_uids.append(ap['pageUid'])
    elif etype == 'overlay':
        p_uid = entry.get('pageUid')
        if p_uid:
            affected_uids.append(p_uid)
            overlays = manifest.setdefault('overlays', {})
            val = entry.get('prevOverlay') if is_undo else entry.get('newOverlay')
            if val is None:
                overlays.pop(p_uid, None)
            else:
                overlays[p_uid] = val
    elif etype in ('merge_pages', 'page_structure'):
        target_pages = entry.get('prevPages') if is_undo else entry.get('newPages')
        if isinstance(target_pages, list):
            manifest['pages'] = [dict(p) for p in target_pages]
            structural_changed = True
        for uid in (entry.get('insertedPageUids') or entry.get('affectedPageUids') or []):
            affected_uids.append(uid)

    uid_to_idx = {p['pageUid']: i for i, p in enumerate(manifest.get('pages', []))}
    affected_indices = [uid_to_idx[u] for u in affected_uids if u in uid_to_idx]
    return affected_uids, affected_indices, structural_changed


def step_history(session_id: str, doc_id: str, direction: str = 'undo') -> dict:
    doc_dir = get_doc_dir(session_id, doc_id, create=False)
    is_undo = (direction == 'undo')
    with doc_lock(doc_dir):
        _, manifest = load_manifest(session_id, doc_id)
        entries = _read_history_lines(doc_dir)
        cursor = int(manifest.get('undoCursor', len(entries)))

        if is_undo:
            if cursor <= 0 or not entries:
                return {'success': False, 'error': 'Nothing to undo in server document journal.', 'canUndo': False, 'canRedo': cursor < len(entries)}
            entry = entries[cursor - 1]
            new_cursor = cursor - 1
        else:
            if cursor >= len(entries):
                return {'success': False, 'error': 'Nothing to redo in server document journal.', 'canUndo': cursor > 0, 'canRedo': False}
            entry = entries[cursor]
            new_cursor = cursor + 1

        affected_uids, affected_indices, structural_changed = _apply_history_transition(manifest, entry, direction)
        manifest['undoCursor'] = new_cursor
        manifest['historyCount'] = len(entries)
        manifest['rev'] = int(manifest.get('rev', 1)) + 1
        _save_manifest(doc_dir, manifest)

        return {
            'success': True,
            'docId': doc_id,
            'direction': direction,
            'rev': manifest['rev'],
            'undoCursor': new_cursor,
            'historyCount': len(entries),
            'canUndo': new_cursor > 0,
            'canRedo': new_cursor < len(entries),
            'entryType': entry.get('type'),
            'action': entry.get('action'),
            'structuralChanged': structural_changed,
            'affectedPageUids': affected_uids,
            'affectedPageIndices': affected_indices,
            'pageCount': len(manifest.get('pages', [])),
            'pages': manifest.get('pages', []) if structural_changed else None,
            'overlays': {u: manifest.get('overlays', {}).get(u) for u in affected_uids} if entry.get('type') == 'overlay' else None,
        }


# ==============================================================================
# 4. DISK ASSEMBLY & HTTP 206 BYTE-RANGE / X-ACCEL-REDIRECT SERVING
# ==============================================================================

def assemble_document_to_file(session_id: str, doc_id: str, password: str = None) -> tuple:
    """Assembles manifest page table + overrides + merged docs straight to disk without loading full doc into browser RAM."""
    doc_dir, manifest = load_manifest(session_id, doc_id)
    rev = int(manifest.get('rev', 1))
    out_rel = f"exports/assembled_r{rev}.pdf"
    out_abs = os.path.join(doc_dir, out_rel)

    with doc_lock(doc_dir):
        pages = manifest.get('pages', [])
        # Fast path: zero overrides and zero structural edits -> return base.pdf directly!
        if (not manifest.get('hasStructuralEdits') and
                all(p.get('source') == 'base' and not p.get('overrideFile') for p in pages)):
            base_abs = os.path.join(doc_dir, manifest.get('baseFile', 'base.pdf'))
            if os.path.isfile(base_abs):
                return manifest.get('baseFile', 'base.pdf'), base_abs, manifest

        if os.path.isfile(out_abs):
            return out_rel, out_abs, manifest

        out_doc = pymupdf.open()
        open_cache = {}
        try:
            # Preserve base document metadata, XMP XML, and bookmarks (TOC) during assembly
            base_abs_a = os.path.join(doc_dir, manifest.get('baseFile', 'base.pdf'))
            base_meta_a, base_xmp_a, base_toc_a = {}, '', []
            if os.path.isfile(base_abs_a):
                try:
                    _bd_a = pymupdf.open(base_abs_a)
                    if _bd_a.is_encrypted and password is not None:
                        _bd_a.authenticate(password)
                    base_meta_a = dict(_bd_a.metadata or {})
                    base_xmp_a = _bd_a.get_xml_metadata() or ''
                    base_toc_a = _bd_a.get_toc(simple=False) or []
                    _bd_a.close()
                except Exception:
                    pass

            for entry in pages:
                if entry.get('overrideFile'):
                    ov_abs = os.path.join(doc_dir, entry['overrideFile'])
                    if os.path.isfile(ov_abs):
                        ov_doc = pymupdf.open(ov_abs)
                        try:
                            if ov_doc.is_encrypted and password:
                                ov_doc.authenticate(password)
                            out_doc.insert_pdf(ov_doc, from_page=0, to_page=0)
                        finally:
                            ov_doc.close()
                        continue
                if entry.get('source') == 'blank' or not entry.get('sourceFile'):
                    out_doc.new_page(width=float(entry.get('width', 595.28)), height=float(entry.get('height', 841.89)))
                    continue
                src_abs = os.path.join(doc_dir, entry['sourceFile'])
                src_doc = open_cache.get(src_abs)
                if src_doc is None:
                    src_doc = pymupdf.open(src_abs)
                    if src_doc.is_encrypted and password is not None:
                        src_doc.authenticate(password)
                    open_cache[src_abs] = src_doc
                s_idx = int(entry.get('sourcePageIndex', 0))
                out_doc.insert_pdf(src_doc, from_page=s_idx, to_page=s_idx)
                rot = int((entry.get('rotation', 0) or 0) % 360)
                if rot and int((out_doc[-1].rotation or 0) % 360) != rot:
                    out_doc[-1].set_rotation(rot)

            if base_meta_a:
                try:
                    out_doc.set_metadata(base_meta_a)
                except Exception:
                    pass
            if base_xmp_a:
                try:
                    out_doc.set_xml_metadata(base_xmp_a)
                except Exception:
                    pass
            if base_toc_a and len(out_doc) > 0:
                try:
                    safe_toc_a = [row for row in base_toc_a if len(row) >= 3 and 1 <= int(row[2]) <= len(out_doc)]
                    if safe_toc_a:
                        out_doc.set_toc(safe_toc_a)
                except Exception:
                    pass

            tmp_abs = f"{out_abs}.{uuid.uuid4().hex[:8]}.tmp"
            save_gc = 3 if manifest.get('hasRedactions') else 0
            out_doc.save(tmp_abs, garbage=save_gc, deflate=True)
            os.replace(tmp_abs, out_abs)
            if os.name != 'nt':
                try:
                    os.chmod(out_abs, 0o640)
                except Exception:
                    pass
            return out_rel, out_abs, manifest
        finally:
            out_doc.close()
            for d in open_cache.values():
                try:
                    d.close()
                except Exception:
                    pass


def _parse_css_rgb(color_str, default=(0.0, 0.0, 0.0)):
    if not color_str or not isinstance(color_str, str):
        return default
    s = color_str.strip().lower()
    if s in ('transparent', 'none', ''):
        return None
    m6 = re.match(r'^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$', s)
    if m6:
        return (int(m6.group(1), 16) / 255.0, int(m6.group(2), 16) / 255.0, int(m6.group(3), 16) / 255.0)
    m3 = re.match(r'^#?([0-9a-f])([0-9a-f])([0-9a-f])$', s)
    if m3:
        return (int(m3.group(1) * 2, 16) / 255.0, int(m3.group(2) * 2, 16) / 255.0, int(m3.group(3) * 2, 16) / 255.0)
    mr = re.match(r'^rgba?\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)', s)
    if mr:
        return (min(255, int(mr.group(1))) / 255.0, min(255, int(mr.group(2))) / 255.0, min(255, int(mr.group(3))) / 255.0)
    return default


def _bake_overlay_objects_onto_page(page, overlay_objs: list, extra_redactions: list = None) -> int:
    """
    Phase 3 Native Vector Baking: draws 72-DPI PDF-point Fabric overlay JSON natively
    onto a PyMuPDF page (crisp Bézier curves, Highlight/Underline/StrikeOut annotations,
    vector shapes, images, text, and destructive stream redactions).
    Returns number of physical redactions applied.
    """
    if not overlay_objs and not extra_redactions:
        return 0
    redactions_to_apply = list(extra_redactions or [])

    for obj in (overlay_objs or []):
        if not isinstance(obj, dict) or obj.get('visible') is False:
            continue
        otype = str(obj.get('type') or '').lower()
        sx = float(obj.get('scaleX', 1.0) or 1.0)
        sy = float(obj.get('scaleY', 1.0) or 1.0)
        left = float(obj.get('left', 0.0) or 0.0)
        top = float(obj.get('top', 0.0) or 0.0)
        w = max(0.5, float(obj.get('width', 0.0) or 0.0) * abs(sx))
        h = max(0.5, float(obj.get('height', 0.0) or 0.0) * abs(sy))
        if obj.get('originX') == 'center':
            left -= w / 2.0
        if obj.get('originY') == 'center':
            top -= h / 2.0
        rect = pymupdf.Rect(left, top, left + w, top + h)

        # 1. Permanent Redaction Boxes (ALWAYS physically purged!)
        if obj.get('isRedactionObject'):
            fill_c = _parse_css_rgb(obj.get('fill'), (0.0, 0.0, 0.0)) or (0.0, 0.0, 0.0)
            redactions_to_apply.append({'rect': [rect.x0, rect.y0, rect.x1, rect.y1], 'fill': fill_c})
            continue

        # 2. Native PDF Highlights / Underlines / Strikethroughs
        if obj.get('isHighlightObject'):
            try:
                hl_c = _parse_css_rgb(obj.get('highlightColor') or obj.get('fill'), (1.0, 1.0, 0.0)) or (1.0, 1.0, 0.0)
                an = page.add_highlight_annot(rect)
                an.set_colors(stroke=hl_c)
                an.set_opacity(float(obj.get('opacity', 0.35) or 0.35))
                an.update()
            except Exception:
                pass
            continue

        if obj.get('isUnderlineObject') or obj.get('isStrikethroughObject'):
            try:
                col = _parse_css_rgb(obj.get('stroke') or obj.get('underlineColor') or obj.get('strikethroughColor'), (0.0, 0.0, 0.0))
                an = page.add_underline_annot(rect) if obj.get('isUnderlineObject') else page.add_strikeout_annot(rect)
                if col:
                    an.set_colors(stroke=col)
                an.update()
            except Exception:
                pass
            continue

        # 3. Freehand Bézier Vector Paths (crisp native PDF vectors, never blurry raster!)
        if otype == 'path' and isinstance(obj.get('path'), list) and len(obj['path']) > 0:
            try:
                stroke_c = _parse_css_rgb(obj.get('stroke'), (0.0, 0.0, 0.0))
                fill_c = _parse_css_rgb(obj.get('fill'), None)
                sw = max(0.5, float(obj.get('strokeWidth', 2.0) or 2.0) * max(abs(sx), abs(sy)))
                op = float(obj.get('opacity', 1.0) or 1.0)
                po = obj.get('pathOffset') or {'x': 0.0, 'y': 0.0}
                ox = float(po.get('x', 0.0) or 0.0)
                oy = float(po.get('y', 0.0) or 0.0)
                # Fabric path coordinates are offset by pathOffset relative to object center
                cx = left + w / 2.0
                cy = top + h / 2.0

                def _pt(px, py):
                    return pymupdf.Point(cx + (float(px) - ox) * sx, cy + (float(py) - oy) * sy)

                shp = page.new_shape()
                cur = None
                for seg in obj['path']:
                    if not isinstance(seg, list) or not seg:
                        continue
                    cmd = str(seg[0]).upper()
                    if cmd == 'M' and len(seg) >= 3:
                        cur = _pt(seg[1], seg[2])
                    elif cmd == 'L' and len(seg) >= 3 and cur is not None:
                        nxt = _pt(seg[1], seg[2])
                        shp.draw_line(cur, nxt)
                        cur = nxt
                    elif cmd == 'Q' and len(seg) >= 5 and cur is not None:
                        ctrl = _pt(seg[1], seg[2])
                        nxt = _pt(seg[3], seg[4])
                        shp.draw_quad(cur, ctrl, nxt) if hasattr(shp, 'draw_quad') else shp.draw_bezier(cur, ctrl, ctrl, nxt)
                        cur = nxt
                    elif cmd == 'C' and len(seg) >= 7 and cur is not None:
                        c1 = _pt(seg[1], seg[2])
                        c2 = _pt(seg[3], seg[4])
                        nxt = _pt(seg[5], seg[6])
                        shp.draw_bezier(cur, c1, c2, nxt)
                        cur = nxt
                shp.finish(color=stroke_c, fill=fill_c, width=sw, stroke_opacity=op, fill_opacity=op, lineCap=1, lineJoin=1)
                shp.commit(overlay=True)
            except Exception:
                pass
            continue

        # 4. Vector Shapes (Rect, Ellipse, Circle, Line)
        if otype in ('rect', 'ellipse', 'circle', 'line'):
            try:
                stroke_c = _parse_css_rgb(obj.get('stroke'), None)
                fill_c = _parse_css_rgb(obj.get('fill'), None)
                sw = max(0.5, float(obj.get('strokeWidth', 1.5) or 1.5))
                op = float(obj.get('opacity', 1.0) or 1.0)
                shp = page.new_shape()
                if otype == 'rect':
                    shp.draw_rect(rect)
                elif otype in ('ellipse', 'circle'):
                    shp.draw_oval(rect)
                elif otype == 'line':
                    shp.draw_line(pymupdf.Point(rect.x0, rect.y0), pymupdf.Point(rect.x1, rect.y1))
                shp.finish(color=stroke_c, fill=fill_c, width=sw, stroke_opacity=op, fill_opacity=op)
                shp.commit(overlay=True)
            except Exception:
                pass
            continue

        # 5. Text Objects (IText / Textbox / Watermark)
        if otype in ('i-text', 'textbox', 'text') and obj.get('text'):
            try:
                txt = str(obj.get('text') or '')
                fs = max(5.0, float(obj.get('fontSize', 14.0) or 14.0) * abs(sy))
                col = _parse_css_rgb(obj.get('fill'), (0.0, 0.0, 0.0)) or (0.0, 0.0, 0.0)
                is_b = str(obj.get('fontWeight', '')).lower() in ('bold', '700', '800', '900')
                is_i = str(obj.get('fontStyle', '')).lower() in ('italic', 'oblique')
                fn = 'hebi' if (is_b and is_i) else ('hebo' if is_b else ('heit' if is_i else 'helv'))
                page.insert_textbox(rect + (0, 0, 12, fs * 0.6), txt, fontsize=fs, fontname=fn, color=col, overlay=True)
            except Exception:
                pass
            continue

        # 6. Embedded Images / Stamps / Signatures (data URL)
        if otype == 'image' and isinstance(obj.get('src'), str) and obj['src'].startswith('data:image/'):
            try:
                _, b64_part = obj['src'].split(',', 1)
                img_bytes = base64.b64decode(b64_part)
                page.insert_image(rect, stream=img_bytes, overlay=True)
            except Exception:
                pass

    # Apply permanent destructive stream redactions (if any)
    redacted_count = 0
    if redactions_to_apply:
        for rd in redactions_to_apply:
            r_arr = rd.get('rect') or rd.get('bbox')
            if not r_arr or len(r_arr) < 4:
                continue
            rc = pymupdf.Rect(float(r_arr[0]), float(r_arr[1]), float(r_arr[2]), float(r_arr[3]))
            f_col = rd.get('fill', (0.0, 0.0, 0.0))
            if isinstance(f_col, (list, tuple)) and len(f_col) >= 3 and any(v > 1.0 for v in f_col[:3]):
                f_col = (f_col[0] / 255.0, f_col[1] / 255.0, f_col[2] / 255.0)
            page.add_redact_annot(rc, fill=tuple(f_col[:3]) if isinstance(f_col, (list, tuple)) else (0.0, 0.0, 0.0))
            redacted_count += 1
        if redacted_count > 0:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)

    return redacted_count


def save_document_smart(
    session_id: str,
    doc_id: str,
    overlays_override: dict = None,
    redactions: list = None,
    metadata: dict = None,
    password: str = None,
    force_full_rebuild: bool = False,
) -> dict:
    """
    Phase 3 Smart Dual-Path Save:
      - Path A ('incremental'): Copies base.pdf and appends ONLY modified page overlays/XRef at EOF (~1-2s on 1 GB).
        ONLY eligible when zero redactions, zero structural edits, and zero single-page stream overrides.
      - Path B ('full_rebuild'): Bakes dirty overlays & physical redactions 1 page at a time, assembles final
        page order straight to disk (with garbage=3 so 0% of redacted bytes survive!), ready for zero-RAM download.
    """
    doc_dir, manifest = load_manifest(session_id, doc_id)
    with doc_lock(doc_dir):
        _, manifest = load_manifest(session_id, doc_id)
        if isinstance(overlays_override, dict):
            ov_map = manifest.setdefault('overlays', {})
            for k, v in overlays_override.items():
                if v and isinstance(v, dict) and v.get('objects'):
                    ov_map[k] = v
                elif k in ov_map and v is not None:
                    ov_map.pop(k, None)
            _save_manifest(doc_dir, manifest)

        pages = manifest.get('pages', [])
        overlays_map = manifest.get('overlays') or {}
        redactions_by_idx = {}
        for rd in (redactions or []):
            p_i = int(rd.get('pageIndex', rd.get('page_index', 0)))
            redactions_by_idx.setdefault(p_i, []).append(rd)

        has_overlay_redacts = any(
            any(isinstance(o, dict) and o.get('isRedactionObject') for o in (overlays_map.get(p['pageUid']) or {}).get('objects', []))
            for p in pages
        )
        has_any_redactions = bool(manifest.get('hasRedactions') or redactions_by_idx or has_overlay_redacts)
        has_structural = bool(manifest.get('hasStructuralEdits'))
        has_overrides = any(bool(p.get('overrideFile')) or p.get('source') != 'base' for p in pages)

        # Security Rule: Permanent Redactions ALWAYS force Path B full rebuild!
        use_incremental = (
            not force_full_rebuild
            and not has_any_redactions
            and not has_structural
            and not has_overrides
            and not manifest.get('isEncrypted')
        )

        rev = int(manifest.get('rev', 1))
        out_rel = f'exports/saved_r{rev}_{uuid.uuid4().hex[:6]}.pdf'
        out_abs = os.path.join(doc_dir, out_rel)
        os.makedirs(os.path.dirname(out_abs), exist_ok=True)
        total_redacted = 0

        all_hist_entries = _read_history_lines(doc_dir)
        hist_cursor = int(manifest.get('undoCursor', len(all_hist_entries)))
        active_hist_entries = all_hist_entries[:max(0, min(hist_cursor, len(all_hist_entries)))]
        base_abs = os.path.join(doc_dir, manifest.get('baseFile', 'base.pdf'))

        if use_incremental:
            # PATH A — True PDF Incremental Save (copies base.pdf, modifies ONLY dirty pages, appends XRef at EOF)
            shutil.copyfile(base_abs, out_abs)
            doc = pymupdf.open(out_abs)
            try:
                orig_meta_a = dict(doc.metadata or {})
                orig_xmp_a = doc.get_xml_metadata() or ''
                for idx, entry in enumerate(pages):
                    ov_objs = (overlays_map.get(entry['pageUid']) or {}).get('objects') or []
                    if ov_objs:
                        _bake_overlay_objects_onto_page(doc[idx], ov_objs)
                apply_iso_metadata_and_xmp(
                    doc,
                    base_meta=orig_meta_a,
                    base_xmp=orig_xmp_a,
                    user_meta=metadata,
                    history_entries=active_hist_entries,
                    save_strategy='incremental',
                )
                try:
                    doc.saveIncr()
                    strategy = 'incremental'
                except Exception:
                    tmp_inc = f'{out_abs}.tmp'
                    doc.save(tmp_inc, garbage=2, deflate=True)
                    doc.close()
                    os.replace(tmp_inc, out_abs)
                    doc = None
                    strategy = 'full_rebuild'
            finally:
                if doc is not None:
                    doc.close()
        else:
            # PATH B — Full Disk Assembly Save (bakes overlays & redactions 1 page at a time, purges redacted streams!)
            base_meta_b, base_xmp_b, base_toc_b = {}, '', []
            if os.path.isfile(base_abs):
                try:
                    _bd = pymupdf.open(base_abs)
                    if _bd.is_encrypted and password is not None:
                        _bd.authenticate(password)
                    base_meta_b = dict(_bd.metadata or {})
                    base_xmp_b = _bd.get_xml_metadata() or ''
                    base_toc_b = _bd.get_toc(simple=False) or []
                    _bd.close()
                except Exception:
                    pass

            out_doc = pymupdf.open()
            open_cache = {}
            try:
                for idx, entry in enumerate(pages):
                    # Load 1 page into isolated single-page doc to bake overlays/redactions at <50 MB RAM
                    one = open_single_page_doc(doc_dir, entry, password=password)
                    try:
                        ov_objs = (overlays_map.get(entry['pageUid']) or {}).get('objects') or []
                        extra_rds = redactions_by_idx.get(idx) or []
                        if ov_objs or extra_rds:
                            total_redacted += _bake_overlay_objects_onto_page(one[0], ov_objs, extra_redactions=extra_rds)
                        out_doc.insert_pdf(one, from_page=0, to_page=0)
                    finally:
                        one.close()

                # Restore original bookmarks/outline safely clamped to final page count
                if base_toc_b and len(out_doc) > 0:
                    try:
                        safe_toc_b = [row for row in base_toc_b if len(row) >= 3 and 1 <= int(row[2]) <= len(out_doc)]
                        if safe_toc_b:
                            out_doc.set_toc(safe_toc_b)
                    except Exception:
                        pass

                # Preserve original CreationDate/Title/Author/Producer + write ModDate, LastModifiedBy & ISO XMP History!
                apply_iso_metadata_and_xmp(
                    out_doc,
                    base_meta=base_meta_b,
                    base_xmp=base_xmp_b,
                    user_meta=metadata,
                    history_entries=active_hist_entries,
                    save_strategy='full_rebuild',
                )

                tmp_abs = f'{out_abs}.tmp'
                save_gc = 4 if has_any_redactions else 3
                out_doc.save(tmp_abs, garbage=save_gc, deflate=True, clean=bool(has_any_redactions))
                os.replace(tmp_abs, out_abs)
            finally:
                out_doc.close()
                for d in open_cache.values():
                    try:
                        d.close()
                    except Exception:
                        pass
            strategy = 'full_rebuild'

        if os.name != 'nt':
            try:
                os.chmod(out_abs, 0o640)
            except Exception:
                pass

        manifest['lastSavedFile'] = out_rel
        manifest['lastSaveStrategy'] = strategy
        if total_redacted > 0:
            manifest['hasRedactions'] = True
        _save_manifest(doc_dir, manifest)

        return {
            'success': True,
            'docId': doc_id,
            'rev': rev,
            'strategy': strategy,
            'fileSize': os.path.getsize(out_abs),
            'filename': manifest.get('filename', 'document.pdf'),
            'redactedCount': total_redacted,
            'downloadUrl': f'/api/docs/{doc_id}/download?rev={rev}&saved=1',
        }


def serve_pdf_file_or_bytes(handler, session_id: str, doc_id: str, rel_path: str = None, raw_bytes: bytes = None, filename: str = None, as_attachment: bool = False):
    """
    Serves a PDF via Nginx X-Accel-Redirect (zero-copy HTTP 206) when behind Nginx,
    or streams exact HTTP 206 Partial Content ranges directly from disk in 64 KB chunks.
    """
    use_accel = (str(handler.headers.get('X-PDF-Accel-Enabled', '')).strip() == '1')
    safe_sid = _safe_id(session_id, 'session_id')
    safe_did = _safe_id(doc_id, 'doc_id')

    if use_accel and rel_path and raw_bytes is None:
        clean_rel = str(rel_path).replace('\\', '/').lstrip('/')
        if (
            not clean_rel
            or '..' in clean_rel.split('/')
            or not _SAFE_REL_PATH_RE.fullmatch(clean_rel)
        ):
            handler.send_error(403, 'Invalid internal path')
            return
        accel_target = f'{ACCEL_INTERNAL_PREFIX}/{safe_sid}/{safe_did}/{clean_rel}'
        if '\r' in accel_target or '\n' in accel_target:
            handler.send_error(403, 'Invalid redirect path')
            return
        safe_accel_target = accel_target.replace('\r', '').replace('\n', '')
        handler.send_response(200)
        handler.send_header('Content-Type', 'application/pdf')
        handler.send_header('X-Accel-Redirect', safe_accel_target)
        handler.send_header('Accept-Ranges', 'bytes')
        handler._custom_cache_control = True
        handler.send_header('Cache-Control', 'private, no-cache, must-revalidate')
        if as_attachment and filename:
            safe_fn = re.sub(r'["\\\r\n]', '_', filename)
            handler.send_header('Content-Disposition', f'attachment; filename="{safe_fn}"')
        handler.end_headers()
        return

    abs_path = None
    if raw_bytes is not None:
        total_len = len(raw_bytes)
    else:
        doc_dir = get_doc_dir(session_id, doc_id, create=False)
        abs_path = _ensure_within_store(os.path.join(doc_dir, rel_path))
        if not os.path.isfile(abs_path):
            handler.send_error(404, 'PDF stream file not found')
            return
        total_len = os.path.getsize(abs_path)

    range_hdr = (handler.headers.get('Range') or '').strip()
    start = 0
    end = total_len - 1
    is_partial = False

    if range_hdr.lower().startswith('bytes=') and total_len > 0:
        spec = range_hdr[6:].split(',', 1)[0].strip()
        if '-' in spec:
            s_part, e_part = spec.split('-', 1)
            try:
                if s_part == '':
                    suffix = int(e_part)
                    start = max(0, total_len - suffix)
                    end = total_len - 1
                else:
                    start = int(s_part)
                    end = int(e_part) if e_part != '' else (total_len - 1)
                if start >= total_len or start < 0 or end < start:
                    handler.send_response(416)
                    handler.send_header('Content-Range', f'bytes */{total_len}')
                    handler.end_headers()
                    return
                end = min(end, total_len - 1)
                is_partial = True
            except ValueError:
                is_partial = False

    content_len = (end - start + 1) if total_len > 0 else 0
    handler.send_response(206 if is_partial else 200)
    handler.send_header('Content-Type', 'application/pdf')
    handler.send_header('Accept-Ranges', 'bytes')
    handler.send_header('Content-Length', str(content_len))
    if is_partial:
        handler.send_header('Content-Range', f'bytes {start}-{end}/{total_len}')
    handler._custom_cache_control = True
    handler.send_header('Cache-Control', 'private, no-cache, must-revalidate')
    if as_attachment and filename:
        safe_fn = re.sub(r'["\\\r\n]', '_', filename)
        handler.send_header('Content-Disposition', f'attachment; filename="{safe_fn}"')
    handler.end_headers()

    if content_len <= 0:
        return
    if raw_bytes is not None:
        handler.wfile.write(raw_bytes[start:end + 1])
    else:
        CHUNK = 65536
        remaining = content_len
        with open(abs_path, 'rb') as f:
            f.seek(start)
            while remaining > 0:
                buf = f.read(min(CHUNK, remaining))
                if not buf:
                    break
                handler.wfile.write(buf)
                remaining -= len(buf)


# ==============================================================================
# 5. IDLE JANITOR & SESSION CLEANUP
# ==============================================================================

def delete_session_store(session_id: str):
    try:
        sdir = get_session_dir(session_id, create=False)
        if os.path.isdir(sdir):
            shutil.rmtree(sdir, ignore_errors=True)
    except Exception:
        pass


def purge_expired_sessions(force_reclaim_bytes: int = 0) -> int:
    """Deletes idle session folders older than IDLE_TTL_SEC; if disk is near cap, evicts oldest sessions."""
    if not os.path.isdir(SESSIONS_DIR):
        return 0
    now = time.time()
    removed = 0
    sessions = []
    for name in os.listdir(SESSIONS_DIR):
        sdir = os.path.join(SESSIONS_DIR, name)
        if not os.path.isdir(sdir):
            continue
        marker = os.path.join(sdir, '.last_active')
        try:
            mtime = os.path.getmtime(marker) if os.path.isfile(marker) else os.path.getmtime(sdir)
        except OSError:
            mtime = now
        sessions.append((mtime, sdir))

    for mtime, sdir in list(sessions):
        if (now - mtime) > IDLE_TTL_SEC:
            shutil.rmtree(sdir, ignore_errors=True)
            removed += 1
            sessions.remove((mtime, sdir))

    if force_reclaim_bytes > 0 and sessions:
        sessions.sort(key=lambda x: x[0])
        reclaimed = 0
        for mtime, sdir in sessions:
            if (now - mtime) < 300:
                continue
            sz = _dir_size_bytes(sdir)
            shutil.rmtree(sdir, ignore_errors=True)
            reclaimed += sz
            removed += 1
            if reclaimed >= force_reclaim_bytes:
                break
    return removed


def start_janitor_daemon(interval_seconds: int = 300):
    global _JANITOR_STARTED
    if _JANITOR_STARTED:
        return
    _JANITOR_STARTED = True

    def _loop():
        while True:
            time.sleep(interval_seconds)
            try:
                purge_expired_sessions()
            except Exception:
                pass

    t = threading.Thread(target=_loop, name='StreamingSessionJanitor', daemon=True)
    t.start()
