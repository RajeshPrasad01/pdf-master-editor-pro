import http.server
import socketserver
import webbrowser
import os
import sys
import json
import base64
import uuid
import secrets
import shutil
import threading
import datetime
import traceback
import signal
import subprocess
import time
import re
import colorsys
import html
import math
import tempfile
import hmac
import hashlib
import ipaddress
import struct
import getpass
import ctypes
import io
import collections
import logging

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

import compress_pdf
try:
    import commercial_features
except Exception as _cf_exc:
    sys.stderr.write(f"[ERROR] Failed to import commercial_features module (commercial API routes will return 404!): {_cf_exc}\n")
    traceback.print_exc(file=sys.stderr)
    commercial_features = None
try:
    import cert_signing
except Exception as _cs_exc:
    sys.stderr.write(f"[WARN] Failed to import cert_signing module: {_cs_exc}\n")
    cert_signing = None
try:
    import print_engine
except Exception as _pe_exc:
    sys.stderr.write(f"[WARN] Failed to import print_engine module: {_pe_exc}\n")
    print_engine = None
try:
    import doc_properties
except Exception as _dp_exc:
    sys.stderr.write(f"[WARN] Failed to import doc_properties module: {_dp_exc}\n")
    doc_properties = None
try:
    import office_suite_engine
except Exception as _ose_exc:
    sys.stderr.write(f"[WARN] Failed to import office_suite_engine module: {_ose_exc}\n")
    office_suite_engine = None
try:
    import streaming_store
    import streaming_routes
    import job_sandbox
except Exception as _st_exc:
    sys.stderr.write(f"[WARN] Failed to import streaming modules: {_st_exc}\n")
    streaming_store = None
    streaming_routes = None
    job_sandbox = None

def get_logged_in_os_username():
    """Return the logged-in OS user's display name (or login username) for comment authorship."""
    if os.name == 'nt':
        try:
            GetUserNameExW = ctypes.windll.secur32.GetUserNameExW
            NameDisplay = 3
            size = ctypes.pointer(ctypes.c_ulong(0))
            GetUserNameExW(NameDisplay, None, size)
            if size.contents.value > 1:
                buf = ctypes.create_unicode_buffer(size.contents.value)
                if GetUserNameExW(NameDisplay, buf, size):
                    display = re.sub(r'[\x00-\x1f\x7f]+', '', buf.value).strip()
                    if display:
                        return display
        except Exception:
            pass
    for candidate in (
        lambda: getpass.getuser(),
        lambda: os.environ.get('USERNAME', ''),
        lambda: os.environ.get('USER', ''),
    ):
        try:
            val = re.sub(r'[\x00-\x1f\x7f]+', '', str(candidate() or '')).strip()
            if val:
                return val
        except Exception:
            continue
    return 'User'


DEFAULT_HOST = os.environ.get('PDFEDITOR_HOST', '127.0.0.1')
DEFAULT_PORT = int(os.environ.get('PDFEDITOR_PORT', 8000))
MAX_UPLOAD_SIZE = int(os.environ.get('PDFEDITOR_MAX_UPLOAD_SIZE', 100 * 1024 * 1024))  # 100 MB max request body limit
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LOGS_BASE_DIR = os.environ.get('PDFEDITOR_LOGS_DIR') or os.path.join(SCRIPT_DIR, 'logs')
TEMP_BASE_DIR = os.environ.get('PDFEDITOR_TEMP_DIR') or os.path.join(SCRIPT_DIR, 'temp_compression')

# Ensure core directories exist safely
try:
    os.makedirs(LOGS_BASE_DIR, exist_ok=True)
except Exception as e:
    sys.stderr.write(f"[WARN] Unable to pre-create LOGS_BASE_DIR ({LOGS_BASE_DIR}): {e}\n")

try:
    os.makedirs(TEMP_BASE_DIR, exist_ok=True)
except Exception as e:
    sys.stderr.write(f"[WARN] Unable to pre-create TEMP_BASE_DIR ({TEMP_BASE_DIR}): {e}\n")

_PRIVATE_RUNTIME_DIRS = {}
_PRIVATE_RUNTIME_LOCK = threading.Lock()


def _get_private_runtime_dir(subdir: str) -> str:
    """Returns a writable, app-private runtime directory (avoids hardcoded shared /tmp paths
    and remains resilient under systemd ProtectHome=read-only sandboxes)."""
    safe_sub = re.sub(r'[^A-Za-z0-9_-]', '', str(subdir or 'cache')) or 'cache'
    cached = _PRIVATE_RUNTIME_DIRS.get(safe_sub)
    if cached and os.path.isdir(cached):
        return cached
    with _PRIVATE_RUNTIME_LOCK:
        cached = _PRIVATE_RUNTIME_DIRS.get(safe_sub)
        if cached and os.path.isdir(cached):
            return cached
        sessions_root = os.environ.get('PDFEDITOR_SESSIONS_DIR', '').strip()
        candidates = [
            os.path.join(TEMP_BASE_DIR, safe_sub) if TEMP_BASE_DIR else None,
            os.path.join(sessions_root, '_runtime', safe_sub) if sessions_root else None,
            os.path.join(os.path.expanduser('~'), '.cache', 'pdfeditor', safe_sub),
            os.path.join(SCRIPT_DIR, '.cache', safe_sub),
        ]
        for base in candidates:
            if not base:
                continue
            try:
                os.makedirs(base, mode=0o700, exist_ok=True)
                probe = os.path.join(base, f'.probe_{os.getpid()}')
                with open(probe, 'wb') as pf:
                    pf.write(b'1')
                os.remove(probe)
                _PRIVATE_RUNTIME_DIRS[safe_sub] = base
                return base
            except OSError:
                continue
        fallback = tempfile.mkdtemp(prefix=f'pdfeditor_{safe_sub}_')
        _PRIVATE_RUNTIME_DIRS[safe_sub] = fallback
        return fallback


# Shared cross-worker audit & recovery directory (MUST NOT live in /tmp under systemd PrivateTmp=true,
# otherwise each of the 4 workers sees a different private /tmp and Audit Ledger Refresh jumps/loses entries!)
def _resolve_shared_audit_dir() -> str:
    candidates = [
        os.environ.get('PDFEDITOR_AUDIT_DIR'),
        os.environ.get('PDFEDITOR_RECOVERY_DIR'),
        os.path.join(os.environ.get('PDFEDITOR_SESSIONS_DIR', ''), '_audit_events') if os.environ.get('PDFEDITOR_SESSIONS_DIR') else None,
        os.path.join(TEMP_BASE_DIR, '_audit_events') if TEMP_BASE_DIR else None,
        os.path.join(SCRIPT_DIR, 'temp_compression', '_audit_events'),
    ]
    for cand in candidates:
        if not cand:
            continue
        try:
            os.makedirs(cand, exist_ok=True)
            probe = os.path.join(cand, f'.probe_{os.getpid()}')
            with open(probe, 'wb') as pf:
                pf.write(b'1')
            os.remove(probe)
            return cand
        except Exception:
            continue
    return _get_private_runtime_dir('recovery')

RECOVERY_BASE_DIR = _resolve_shared_audit_dir()

try:
    os.makedirs(RECOVERY_BASE_DIR, exist_ok=True)
except Exception as e:
    sys.stderr.write(f"[WARN] Unable to pre-create RECOVERY_BASE_DIR ({RECOVERY_BASE_DIR}): {e}\n")

# Dedicated Component-Level Universal Daily Rolling Log Path Resolver
def get_daily_log_path(module_prefix: str, dt=None) -> str:
    """
    Enforces universal daily rolling log filename structure: logs/[module_prefix]_log_DD_MM_YYYY.txt
    Consolidates all session traces into a single file per module per 24-hour cycle.
    """
    if dt is None:
        dt = datetime.datetime.now()
    clean_prefix = str(module_prefix).strip().lower()
    if clean_prefix.endswith('_logs'):
        clean_prefix = clean_prefix[:-5]
    elif clean_prefix.endswith('_log'):
        clean_prefix = clean_prefix[:-4]
    
    date_str = dt.strftime('%d_%m_%Y')
    filename = f"{clean_prefix}_log_{date_str}.txt"
    return os.path.join(LOGS_BASE_DIR, filename)

class DailyLogPathProxy:
    """Dynamic path proxy ensuring rolling 24-hour date rollover without restarting server."""
    def __init__(self, prefix):
        self.prefix = prefix
    def __fspath__(self):
        return get_daily_log_path(self.prefix)
    def __str__(self):
        return get_daily_log_path(self.prefix)
    def __repr__(self):
        return get_daily_log_path(self.prefix)

app_logs = DailyLogPathProxy('app')
pdf_editor_engine_logs = DailyLogPathProxy('engine')
inline_text_editor_logs = DailyLogPathProxy('inline_text_editor')
interactive_table_overlay_logs = DailyLogPathProxy('interactive_table_overlay')
server_logs = DailyLogPathProxy('server')
pdf_editor_logs = DailyLogPathProxy('pdf_editor')

# Stateless PDF processing architecture: ZERO server-side cross-request PDF byte buffers
# (Eliminates cross-tenant memory leakage and horizontal multi-worker state drift)
_SERVABLE_FONT_MAP = {}
_SERVABLE_FONT_LOCK = threading.Lock()
_FONT_CACHE_INDEX = None
_FONT_CACHE_LOCK = threading.Lock()
_FONT_DOWNLOAD_LOCK = threading.Lock()

# Allowed static public assets served by HTTP GET (explicit allowlist preventing source/log/backup disclosure)
PUBLIC_STATIC_FILES = {'/', '/index.html', '/favicon.ico'}
PUBLIC_STATIC_PREFIXES = ('/css/', '/js/', '/images/')
PUBLIC_IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.ico')

def is_allowed_static_path(raw_path: str) -> bool:
    from urllib.parse import unquote
    decoded = unquote(raw_path.split('?', 1)[0]).replace('\\', '/')
    norm = os.path.normpath(decoded).replace('\\', '/')
    if not norm.startswith('/'):
        norm = '/' + norm
    if '..' in decoded or '..' in norm:
        return False
    low = norm.lower()
    if low in PUBLIC_STATIC_FILES:
        return True
    if any(low.startswith(pref) for pref in PUBLIC_STATIC_PREFIXES):
        if low.startswith('/images/') and not low.endswith(PUBLIC_IMAGE_EXTENSIONS):
            return False
        # Verify resolved realpath stays strictly inside SCRIPT_DIR
        target = os.path.realpath(os.path.join(SCRIPT_DIR, norm.lstrip('/')))
        root_real = os.path.realpath(SCRIPT_DIR)
        return target.startswith(root_real + os.sep) and os.path.isfile(target)
    return False

ALLOWED_ORIGINS = set(
    o.strip().rstrip('/')
    for o in os.environ.get('PDFEDITOR_ALLOWED_ORIGINS', '').split(',')
    if o.strip()
)

def is_allowed_origin(origin: str, host_header: str = '') -> bool:
    if not origin:
        return False
    clean_o = origin.strip().rstrip('/')
    if clean_o in ALLOWED_ORIGINS:
        return True
    from urllib.parse import urlparse
    try:
        parsed = urlparse(clean_o)
        if parsed.scheme in ('http', 'https') and parsed.hostname in ('127.0.0.1', 'localhost', '::1'):
            return True
        if host_header and parsed.netloc and parsed.netloc.lower() == host_header.strip().lower():
            return True
    except Exception:
        return False
    return False

def escape_pdf_literal(val: str) -> str:
    return str(val or '').replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')

def doc_has_encryption(doc) -> bool:
    try:
        if getattr(doc, 'is_encrypted', False):
            return True
        trailer = doc.pdf_trailer() or ''
        return '/Encrypt' in trailer
    except Exception:
        return bool(getattr(doc, 'is_encrypted', False))

def format_log_timestamp(dt=None):
    if dt is None:
        dt = datetime.datetime.now()
    dd = dt.strftime('%d')
    mm = dt.strftime('%m')
    yyyy = dt.strftime('%Y')
    HH = dt.strftime('%H')
    mi = dt.strftime('%M')
    # SSSSS: 5 digits (seconds + milliseconds)
    sssss = f"{dt.strftime('%S')}{dt.microsecond // 1000:03d}"
    return f"{dd}_{mm}_{yyyy}_{HH}_{mi}_{sssss}"

LOG_FILE_LOCK = threading.RLock()

def _ensure_writable_log_dir(path_str: str) -> str:
    """Returns a guaranteed-writable directory path for daily logs."""
    candidates = [path_str, os.path.join(SCRIPT_DIR, 'logs'), os.path.join(SCRIPT_DIR, 'local_logs')]
    for cand in candidates:
        if not cand:
            continue
        try:
            os.makedirs(cand, exist_ok=True)
            return cand
        except Exception:
            continue
    return tempfile.gettempdir()

def write_to_log_file(filepath, message, level="INFO", action="", dt=None):
    ts = format_log_timestamp(dt)
    prefix = f"[{level}] [{action}]" if action else f"[{level}]"
    log_entry = f"{ts} :: {prefix} {message}"
    actual_path = str(filepath)
    if not actual_path.endswith('.txt'):
        actual_path += '.txt'
    with LOG_FILE_LOCK:
        try:
            parent = os.path.dirname(actual_path) or LOGS_BASE_DIR
            os.makedirs(parent, exist_ok=True)
            with open(actual_path, 'a', encoding='utf-8') as f:
                f.write(log_entry.rstrip('\r\n') + '\n')
                f.flush()
        except Exception as primary_err:
            try:
                fb_dir = _ensure_writable_log_dir(os.path.join(SCRIPT_DIR, 'logs'))
                fallback = os.path.join(fb_dir, os.path.basename(actual_path))
                with open(fallback, 'a', encoding='utf-8') as f:
                    f.write(log_entry.rstrip('\r\n') + '\n')
                    f.flush()
            except Exception as fb_err:
                try:
                    sys.__stderr__.write(
                        f"[LOG WRITE ERROR] primary={primary_err}; fallback={fb_err}; entry={log_entry[:180]}\n"
                    )
                    sys.__stderr__.flush()
                except Exception:
                    pass

def log_server_exception(action_context: str, function_name: str, exc: Exception, exc_info: bool = False):
    """
    Structured server exception logging. Writes to server_logs with DD_MM_YYYY_HH_mm_SSSSS :: format.
    """
    tb_str = traceback.format_exc() if exc_info else ""
    msg = f"[FUNC: {function_name}] Task: {action_context} | Error: {type(exc).__name__}: {str(exc)}"
    if tb_str and "NoneType: None" not in tb_str:
        msg += f"\nTraceback:\n{tb_str}"
    write_to_log_file(server_logs, msg, level="EXCEPTION", action="ERROR_CAPTURE")

def log_diagnostic_exception(action_context: str, function_name: str, exc: Exception):
    """
    Structured diagnostic logging for non-fatal recovered exceptions.
    Records timestamp, task context, failing function, and exact error reason in server_logs.
    """
    log_server_exception(action_context, function_name, exc, exc_info=False)


# ==============================================================================
# ENTERPRISE TELEMETRY, SESSION STATE, ANTI-BOT, CONCURRENCY & RATE LIMITING
# ==============================================================================
def _load_or_create_shared_session_secret() -> str:
    """
    Loads shared HMAC signing secret across multi-worker processes.
    Priority:
      1. Environment variable PDFEDITOR_SESSION_SECRET (systemd EnvironmentFile)
      2. Restricted 0o600 shared secret file inside TEMP_BASE_DIR
      3. Process-local cryptographically secure fallback
    """
    env_secret = (os.environ.get('PDFEDITOR_SESSION_SECRET') or '').strip()
    if len(env_secret) >= 32:
        return env_secret
    secret_path = os.path.join(TEMP_BASE_DIR, '.session_secret')
    try:
        os.makedirs(TEMP_BASE_DIR, exist_ok=True)
        if os.path.isfile(secret_path):
            with open(secret_path, 'r', encoding='utf-8') as sf:
                existing = sf.read().strip()
            if len(existing) >= 32:
                return existing
        generated = secrets.token_hex(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(secret_path, flags, 0o600)
            try:
                os.write(fd, generated.encode('utf-8'))
            finally:
                os.close(fd)
            return generated
        except FileExistsError:
            with open(secret_path, 'r', encoding='utf-8') as sf:
                existing = sf.read().strip()
            if len(existing) >= 32:
                return existing
    except Exception:
        pass
    return secrets.token_hex(32)


SESSION_SECRET_KEY = _load_or_create_shared_session_secret()
SESSION_REGISTRY = {}
SESSION_LOCK = threading.Lock()
GLOBAL_SHUTDOWN_IN_PROGRESS = False

# Heavy CPU/RAM job concurrency guard (protects 50 concurrent LAN users from OCR/Compress exhaustion)
_DEFAULT_MAX_HEAVY = max(2, min(6, (os.cpu_count() or 4) - 1))
HEAVY_JOB_MAX_CONCURRENCY = max(1, int(os.environ.get('PDFEDITOR_MAX_HEAVY_JOBS', _DEFAULT_MAX_HEAVY)))
HEAVY_JOB_SEMAPHORE = threading.BoundedSemaphore(HEAVY_JOB_MAX_CONCURRENCY)
HEAVY_JOB_ACQUIRE_TIMEOUT = float(os.environ.get('PDFEDITOR_HEAVY_WAIT_SEC', 45.0))
HEAVY_ROUTES = {
    '/api/ocr-pdf',
    '/api/deskew-pages',
    '/api/compress',
    '/api/images-to-pdf',
    '/api/compare-pdfs',
    '/api/batch-process',
    '/api/export-docx',
    '/api/export-images',
    '/api/flatten-sanitize',
    '/api/apply-redactions',
    '/api/enhance-pdf',
    '/api/page-background',
    '/api/export-pptx',
    '/api/convert/to-pdf',
    '/api/convert/preview',
    '/api/convert/pdfa',
    '/api/split-bookmarks',
    '/api/split-max-size',
    '/api/redact/apply-matches',
    '/api/forms/auto-detect',
    '/api/image/replace',
    '/api/image/transform',
}

# Sliding-window per-IP rate limiter (mitigates DoS / brute-force while remaining smooth for normal editing)
RATE_LIMIT_LOCK = threading.Lock()
_RATE_GENERAL_HITS = {}
_RATE_HEAVY_HITS = {}
_RATE_INIT_HITS = {}
_RATE_LAST_PRUNE = 0.0
RATE_LIMIT_GENERAL_PER_MIN = int(os.environ.get('PDFEDITOR_RATE_LIMIT_PER_MIN', 360))
RATE_LIMIT_HEAVY_PER_MIN = int(os.environ.get('PDFEDITOR_HEAVY_RATE_LIMIT_PER_MIN', 45))
RATE_LIMIT_INIT_PER_MIN = int(os.environ.get('PDFEDITOR_INIT_RATE_LIMIT_PER_MIN', 60))


def check_rate_limit(client_ip: str, is_heavy: bool = False, is_init: bool = False) -> tuple:
    """
    Thread-safe sliding 60-second rate limiter per client IP.
    Returns: (allowed: bool, retry_after_seconds: int)
    """
    global _RATE_LAST_PRUNE
    now = time.monotonic()
    cutoff = now - 60.0
    ip_key = str(client_ip or 'unknown')

    with RATE_LIMIT_LOCK:
        if (now - _RATE_LAST_PRUNE) > 120.0:
            for bucket in (_RATE_GENERAL_HITS, _RATE_HEAVY_HITS, _RATE_INIT_HITS):
                for k in list(bucket.keys()):
                    dq = bucket[k]
                    while dq and dq[0] < cutoff:
                        dq.popleft()
                    if not dq:
                        bucket.pop(k, None)
            _RATE_LAST_PRUNE = now

        def _check_bucket(store, limit):
            if limit <= 0:
                return False, 60
            dq = store.get(ip_key)
            if dq is None:
                dq = collections.deque()
                store[ip_key] = dq
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit and dq:
                retry_after = max(1, int(math.ceil(60.0 - (now - dq[0]))))
                return False, retry_after
            dq.append(now)
            return True, 0

        ok, retry = _check_bucket(_RATE_GENERAL_HITS, RATE_LIMIT_GENERAL_PER_MIN)
        if not ok:
            return False, retry
        if is_init:
            ok_i, retry_i = _check_bucket(_RATE_INIT_HITS, RATE_LIMIT_INIT_PER_MIN)
            if not ok_i:
                return False, retry_i
        if is_heavy:
            ok_h, retry_h = _check_bucket(_RATE_HEAVY_HITS, RATE_LIMIT_HEAVY_PER_MIN)
            if not ok_h:
                return False, retry_h
        return True, 0

def _load_blocked_subnets() -> list:
    """Loads optional operator-configured CIDR blocklist from PDFEDITOR_BLOCKED_CIDRS env var."""
    raw = os.environ.get('PDFEDITOR_BLOCKED_CIDRS', '').strip()
    nets = []
    for token in raw.split(','):
        cidr = token.strip()
        if not cidr:
            continue
        try:
            nets.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    return nets


# Optional blocked CIDR subnets (configured via PDFEDITOR_BLOCKED_CIDRS env var)
KNOWN_TOR_EXIT_SUBNETS = _load_blocked_subnets()

_SAFE_DISPLAY_NAME_RE = re.compile(r'[^A-Za-z0-9 ._\-@()+]')


def _sanitize_display_name(raw_val, max_len: int = 80) -> str:
    """Strips HTML/control characters from user-supplied display names before echoing in JSON."""
    cleaned = _SAFE_DISPLAY_NAME_RE.sub('', str(raw_val or '')).strip()
    return cleaned[:max_len]


class AntiBotShield:
    """
    Module 1: Server-Side Python Middleware Anti-Bot & Tor Interceptor Shield.
    Analyzes user-agent signatures, automated headless headers, navigator footprint leaks,
    and client IP space against known public Tor exit nodes and scraping subnets.
    """
    BOT_USER_AGENT_PATTERNS = [
        re.compile(r'headlesschrome', re.IGNORECASE),
        re.compile(r'puppeteer', re.IGNORECASE),
        re.compile(r'playwright', re.IGNORECASE),
        re.compile(r'selenium', re.IGNORECASE),
        re.compile(r'phantomjs', re.IGNORECASE),
        re.compile(r'webdriver', re.IGNORECASE),
        re.compile(r'python-requests', re.IGNORECASE),
        re.compile(r'aiohttp', re.IGNORECASE),
        re.compile(r'curl/', re.IGNORECASE),
        re.compile(r'wget/', re.IGNORECASE),
        re.compile(r'scrapy', re.IGNORECASE),
        re.compile(r'\bbot\b', re.IGNORECASE),
        re.compile(r'\bspider\b', re.IGNORECASE),
        re.compile(r'\bcrawler\b', re.IGNORECASE),
    ]

    @classmethod
    def inspect(cls, handler) -> tuple:
        """
        Inspects incoming HTTP request handler.
        Returns: (is_blocked: bool, block_reason: str)
        """
        headers = handler.headers
        client_ip = handler.get_client_ip()

        user_agent = headers.get('User-Agent', '')

        # 1. Automated User-Agent check
        for pattern in cls.BOT_USER_AGENT_PATTERNS:
            if pattern.search(user_agent):
                return True, f"Automated Bot User-Agent detected ({user_agent[:45]})"

        # 2. WebDriver & Automation Headers
        x_requested_with = headers.get('X-Requested-With', '').lower()
        if 'webdriver' in x_requested_with:
            return True, "Automated WebDriver header detected (X-Requested-With)"

        sec_ch_ua = headers.get('Sec-Ch-Ua', '')
        if 'headless' in sec_ch_ua.lower() or 'webdriver' in sec_ch_ua.lower():
            return True, "Headless client footprint detected in Sec-Ch-Ua"

        if headers.get('X-Headless') or headers.get('X-WebDriver') or headers.get('X-Puppeteer'):
            return True, "Headless automation marker detected in custom headers"

        # 3. Tor Exit Node & Scraping Proxy Network Guard
        if headers.get('X-Tor-Exit') or headers.get('Tor-Exit-Node') or headers.get('CF-IPCountry') == 'T1':
            return True, "Tor Exit Node signature detected in network headers"

        # Check client IP against known Tor exit subnets
        try:
            ip_obj = ipaddress.ip_address(client_ip)
            if not (ip_obj.is_loopback or ip_obj.is_private):
                for subnet in KNOWN_TOR_EXIT_SUBNETS:
                    if ip_obj in subnet:
                        return True, f"Client IP {client_ip} matched known public Tor exit node subnet ({subnet})"
        except ValueError:
            pass

        sim_tor = [s.strip() for s in os.environ.get('SIMULATE_TOR_IPS', '').split(',') if s.strip()]
        if client_ip in sim_tor:
            return True, f"Simulated Tor Exit Node IP blocked ({client_ip})"

        return False, ""


def parse_client_environment(user_agent: str, client_meta: dict = None, client_ip: str = '', header_user: str = '') -> dict:
    """Parse exact Device, OS, Browser (+ version), Viewport, Touch, and Captured User for audit logs."""
    ua = str(user_agent or '')
    meta = client_meta if isinstance(client_meta, dict) else {}
    low = ua.lower()

    # 1. Detect Device & OS (handles iPadOS 13+ desktop-class UA via client maxTouchPoints hint)
    max_tp = int(meta.get('maxTouchPoints') or 0)
    plat = str(meta.get('platform') or '').lower()
    hint_dev = str(meta.get('deviceType') or '').strip()
    is_ipad = ('ipad' in low) or ('macintosh' in low and max_tp > 1) or (plat == 'macintel' and max_tp > 1) or (hint_dev.lower() == 'ipad')
    if is_ipad:
        device = 'iPad'
        m_os = re.search(r'OS (\d+[_\.]\d+)', ua)
        os_name = f"iPadOS {m_os.group(1).replace('_', '.')}" if m_os else 'iPadOS'
    elif 'iphone' in low or 'ipod' in low:
        device = 'iPhone'
        m_os = re.search(r'OS (\d+[_\.]\d+)', ua)
        os_name = f"iOS {m_os.group(1).replace('_', '.')}" if m_os else 'iOS'
    elif 'android' in low:
        m_os = re.search(r'Android\s+([\d\.]+)', ua, re.I)
        os_name = f"Android {m_os.group(1)}" if m_os else 'Android'
        device = 'Android Phone' if ('mobile' in low) else 'Android Tablet'
    elif 'cros' in low:
        device, os_name = 'Chromebook', 'ChromeOS'
    elif 'windows' in low:
        device = 'Windows Desktop'
        os_name = 'Windows 10/11' if 'windows nt 10' in low else 'Windows'
    elif 'macintosh' in low or 'mac os x' in low:
        device = 'Mac Desktop'
        m_os = re.search(r'Mac OS X (\d+[_\.]\d+)', ua)
        os_name = f"macOS {m_os.group(1).replace('_', '.')}" if m_os else 'macOS'
    elif 'linux' in low:
        device, os_name = 'Linux Desktop', 'Linux'
    else:
        device, os_name = (hint_dev or 'Unknown Device'), 'Unknown OS'

    # 2. Detect Browser & major version (order matters: Edge/Samsung/Opera/Firefox before Chrome before Safari)
    def _ver(pat):
        m = re.search(pat, ua, re.I)
        return m.group(1) if m else ''

    if re.search(r'EdgA?/|EdgiOS/|Edge/', ua):
        browser = f"Edge {_ver(r'Edg(?:A|iOS|e)?/([\d\.]+)')}".strip()
    elif 'samsungbrowser/' in low:
        browser = f"Samsung Internet {_ver(r'SamsungBrowser/([\d\.]+)')}".strip()
    elif 'opr/' in low or 'opera/' in low:
        browser = f"Opera {_ver(r'(?:OPR|Opera)/([\d\.]+)')}".strip()
    elif 'firefox/' in low or 'fxios/' in low:
        browser = f"Firefox {_ver(r'(?:Firefox|FxiOS)/([\d\.]+)')}".strip()
    elif 'crios/' in low:
        browser = f"Chrome iOS {_ver(r'CriOS/([\d\.]+)')}".strip()
    elif 'chrome/' in low:
        browser = f"Chrome {_ver(r'Chrome/([\d\.]+)')}".strip()
    elif 'safari/' in low:
        browser = f"Safari {_ver(r'Version/([\d\.]+)')}".strip()
    else:
        browser = 'Unknown Browser'

    # 3. Captured User Name (explicit client display name -> header -> local OS user on loopback -> 'User')
    raw_user = str(meta.get('userName') or meta.get('displayName') or header_user or '').strip()
    raw_user = re.sub(r'[\x00-\x1f\x7f<>"]+', '', raw_user)[:64].strip()
    if not raw_user or raw_user.lower() == 'user':
        if client_ip in ('127.0.0.1', '::1', 'localhost'):
            raw_user = get_logged_in_os_username()
        else:
            raw_user = raw_user or 'User'

    vp = str(meta.get('viewport') or '').strip()[:32]
    touch = bool(meta.get('touch')) or (max_tp > 0) or is_ipad or ('iphone' in low) or ('android' in low)
    return {
        'user_name': raw_user,
        'device': device,
        'os': os_name,
        'browser': browser,
        'viewport': vp or 'unknown',
        'touch': touch,
    }


def create_session_token(session_id: str, client_ip: str) -> str:
    message = f"{session_id}:{client_ip}".encode('utf-8')
    sig = hmac.new(SESSION_SECRET_KEY.encode('utf-8'), message, hashlib.sha256).hexdigest()
    return f"{session_id}.{sig}"


def verify_session_token(token_str: str, client_ip: str):
    """
    Verifies cryptographic signature against client IP. Returns session_id if valid, else None.
    Explicitly rejects empty or legacy 'default' session IDs.
    """
    if not token_str or '.' not in token_str:
        return None
    parts = token_str.split('.', 1)
    if len(parts) != 2:
        return None
    session_id, sig = parts
    if not session_id or session_id.lower() == 'default' or len(session_id) < 16:
        return None
    expected = hmac.new(SESSION_SECRET_KEY.encode('utf-8'), f"{session_id}:{client_ip}".encode('utf-8'), hashlib.sha256).hexdigest()
    if hmac.compare_digest(sig, expected):
        try:
            return uuid.UUID(hex=session_id).hex
        except ValueError:
            return html.escape(session_id, quote=True)
    return None


def ensure_session_metadata(session_id: str, client_ip: str = 'unknown', user_agent: str = '') -> dict:
    """
    Ensures a lightweight, metadata-only session registry entry exists for a
    cryptographically verified session_id (enabling stateless multi-worker handoff).
    Never stores raw PDF bytes in server memory.
    """
    if not session_id or str(session_id).lower() == 'default':
        return None
    now = time.time()
    with SESSION_LOCK:
        sess = SESSION_REGISTRY.get(session_id)
        if sess is None:
            if len(SESSION_REGISTRY) >= 1000:
                oldest_sid = min(SESSION_REGISTRY.keys(), key=lambda k: SESSION_REGISTRY[k].get('last_heartbeat', 0))
                SESSION_REGISTRY.pop(oldest_sid, None)
            sess = {
                'session_id': session_id,
                'client_ip': client_ip,
                'user_agent': user_agent,
                'created_at': now,
                'last_heartbeat': now,
                'last_interaction': now,
                'uncommitted_count': 0,
                # Do NOT synthesize a per-worker SESSION_INITIALIZED event here;
                # the single canonical SESSION_INITIALIZED is persisted to shared JSONL on /api/session/init.
                'history': []
            }
            SESSION_REGISTRY[session_id] = sess
        else:
            sess['last_heartbeat'] = now
        return sess


def dump_session_recovery_cache(session_id: str, session_data: dict, reason: str = "grace_eviction") -> str:
    """
    Privacy-hardened audit metadata dump (ZERO PDF bytes ever written to disk).
    Prevents sensitive multi-user documents from ever persisting unencrypted in /tmp.
    """
    try:
        os.makedirs(RECOVERY_BASE_DIR, exist_ok=True)
        if hasattr(os, 'chmod'):
            try:
                os.chmod(RECOVERY_BASE_DIR, 0o700)
            except Exception:
                pass
        safe_sid = re.sub(r'[^a-zA-Z0-9_-]', '', str(session_id or ''))[:64] or 'session'
        filename = f"{safe_sid}_audit.json"
        recovery_path = os.path.join(RECOVERY_BASE_DIR, filename)

        recovery_payload = {
            'sessionId': safe_sid,
            'clientIp': session_data.get('client_ip'),
            'createdAt': session_data.get('created_at'),
            'lastHeartbeat': session_data.get('last_heartbeat'),
            'lastInteraction': session_data.get('last_interaction'),
            'evictedAt': time.time(),
            'evictedAtFormatted': format_log_timestamp(),
            'reason': reason,
            'historyCount': len(session_data.get('history', [])),
            'history': session_data.get('history', [])[-250:]
        }
        with open(recovery_path, 'w', encoding='utf-8') as f:
            json.dump(recovery_payload, f, indent=2)
        if hasattr(os, 'chmod'):
            try:
                os.chmod(recovery_path, 0o600)
            except Exception:
                pass
        return recovery_path
    except Exception as e:
        log_diagnostic_exception(f"Dumping audit metadata for session {session_id}", "dump_session_recovery_cache", e)
        return ""


def _session_events_jsonl_path(session_id: str) -> str:
    """Shared cross-worker JSONL audit ledger path (metadata only, ZERO PDF bytes)."""
    safe_sid = re.sub(r'[^a-zA-Z0-9_-]', '', str(session_id or ''))[:64] or 'session'
    return os.path.join(RECOVERY_BASE_DIR, f"{safe_sid}_events.jsonl")


def _persist_session_event_jsonl(session_id: str, item: dict):
    """Append one compact JSONL audit event atomically with file lock so all 4 workers share ONE strict ledger."""
    if not session_id or str(session_id).lower() == 'default' or not item:
        return
    try:
        os.makedirs(RECOVERY_BASE_DIR, exist_ok=True)
        path = _session_events_jsonl_path(session_id)
        line = json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n'
        with open(path, 'a', encoding='utf-8') as f:
            try:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
            try:
                f.write(line)
                f.flush()
            finally:
                try:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
        if hasattr(os, 'chmod'):
            try:
                os.chmod(path, 0o640)
            except Exception:
                pass
    except Exception:
        pass


def get_merged_session_history(session_id: str, sess: dict = None) -> tuple:
    """
    Merge disk-backed shared cross-worker JSONL audit events with in-memory session events so EVERY worker
    in the 4-worker pool returns the EXACT same deterministic, chronological, complete audit trail.
    """
    by_id = {}
    ordered = []
    resolved_user = ''

    def _absorb(ev):
        nonlocal resolved_user
        if not isinstance(ev, dict):
            return
        eid = ev.get('id') or f"{ev.get('timestamp','')}|{ev.get('action','')}|{ev.get('details','')}"
        u = str(ev.get('user') or '').strip()
        if u and u != 'User':
            resolved_user = u
        if eid not in by_id:
            by_id[eid] = ev
            ordered.append(ev)

    path = _session_events_jsonl_path(session_id)
    if session_id and os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                try:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_SH)
                except Exception:
                    pass
                try:
                    for raw_line in f:
                        raw_line = raw_line.strip()
                        if not raw_line:
                            continue
                        try:
                            _absorb(json.loads(raw_line))
                        except Exception:
                            continue
                finally:
                    try:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                    except Exception:
                        pass
        except Exception:
            pass

    if sess:
        with SESSION_LOCK:
            mem_user = str(sess.get('user_name') or '').strip()
            if mem_user and mem_user != 'User':
                resolved_user = mem_user
            for ev in list(sess.get('history', [])):
                _absorb(ev)

    # Strictly deterministic total ordering: (epoch_ts, timestamp_str, id) so Refresh NEVER re-orders or flips rows!
    ordered.sort(key=lambda e: (float(e.get('_ts', 0.0) or 0.0), str(e.get('timestamp', '')), str(e.get('id', ''))))
    if len(ordered) > 1000:
        ordered = ordered[-1000:]
    clean_out = []
    for ev in ordered:
        cp = dict(ev)
        cp.pop('_ts', None)
        clean_out.append(cp)
    return clean_out, (resolved_user or 'User')


def append_session_action(session_id: str, action: str, details: str, page_index: int = 0, source: str = "client_dispatch", user_name: str = None):
    """
    Module 5: Appends an immutable, chronological action history entry into the verified session ledger
    and mirrors it to the shared cross-worker JSONL file (metadata-only, zero PDF bytes).
    """
    if not session_id or str(session_id).lower() == 'default':
        return None
    now = time.time()
    with SESSION_LOCK:
        sess = SESSION_REGISTRY.get(session_id)
        if sess is None:
            sess = {
                'session_id': session_id,
                'client_ip': 'verified',
                'user_agent': '',
                'created_at': now,
                'last_heartbeat': now,
                'last_interaction': now,
                'uncommitted_count': 0,
                'history': []
            }
            SESSION_REGISTRY[session_id] = sess
        eff_user = str(user_name or sess.get('user_name') or '').strip()[:80]
        if eff_user and eff_user != 'User':
            sess['user_name'] = eff_user
        item = {
            'id': str(uuid.uuid4()),
            'timestamp': format_log_timestamp(),
            '_ts': now,
            'action': str(action or 'ACTION')[:80],
            'pageIndex': int(page_index or 0),
            'details': str(details or '')[:600],
            'source': str(source or 'server')[:40]
        }
        if eff_user and eff_user != 'User':
            item['user'] = eff_user
        sess['history'].append(item)
        if len(sess['history']) > 1000:
            sess['history'] = sess['history'][-1000:]
        sess['last_interaction'] = now
        sess['last_heartbeat'] = now
        sess['uncommitted_count'] = sess.get('uncommitted_count', 0) + 1
    _persist_session_event_jsonl(session_id, item)
    return item


def start_session_eviction_daemon(interval_seconds=30, eviction_timeout_seconds=1800):
    """
    Module 4: Server-Side Grace Eviction Daemon (Stateless Privacy Mode).
    Evicts idle session metadata after eviction_timeout_seconds and sweeps stale audit files.
    """
    def eviction_worker():
        while True:
            time.sleep(interval_seconds)
            try:
                now = time.time()
                evicted = []
                with SESSION_LOCK:
                    for sid, sess in list(SESSION_REGISTRY.items()):
                        last_hb = sess.get('last_heartbeat', now)
                        if (now - last_hb) > eviction_timeout_seconds:
                            evicted.append((sid, dict(sess)))
                            SESSION_REGISTRY.pop(sid, None)

                for sid, sess in evicted:
                    dump_path = dump_session_recovery_cache(sid, sess, reason="network_starvation_eviction")
                    client_ip = sess.get('client_ip', 'unknown')
                    msg = (f"[SESSION_EVICTED] Session [{sid[:8]}] evicted after "
                           f">{eviction_timeout_seconds}s idle. Client IP: {client_ip}. "
                           f"Audit summary written to: {dump_path}")
                    write_to_log_file(server_logs, msg, level="INFO", action="EVICTION_IDLE")

                # Sweep stale recovery/audit JSON & JSONL files older than 24 hours
                if os.path.exists(RECOVERY_BASE_DIR):
                    for fn in os.listdir(RECOVERY_BASE_DIR):
                        if fn.endswith(('.json', '.jsonl')):
                            fp = os.path.join(RECOVERY_BASE_DIR, fn)
                            try:
                                if (now - os.path.getmtime(fp)) > 86400:
                                    os.remove(fp)
                            except Exception:
                                pass
            except Exception as e:
                log_diagnostic_exception("Eviction daemon sweep iteration", "start_session_eviction_daemon", e)

    daemon = threading.Thread(target=eviction_worker, daemon=True, name="SessionEvictionDaemon")
    daemon.start()


def setup_posix_signal_handlers(httpd_server=None):
    """
    Module 6: POSIX Signal Handlers & Clean Shutdown Propagation Loops (Ubuntu Optimization).
    Registers SIGTERM, SIGINT, and SIGHUP.
    Blocks immediate process termination, executes emergency disk dump for all active sessions,
    and cleanly terminates with exit code 0.
    """
    def _perform_clean_shutdown(sig_name):
        write_to_log_file(server_logs, f"[POSIX_SIGNAL] Intercepted {sig_name}. Initiating emergency shutdown protocol...", level="WARN", action="SIGNAL_INTERCEPT")

        backed_up_count = 0
        with SESSION_LOCK:
            sessions_snap = [(sid, dict(sess)) for sid, sess in SESSION_REGISTRY.items()]
        for sid, sess in sessions_snap:
            try:
                dump_session_recovery_cache(sid, sess, reason=f"emergency_shutdown_{sig_name.lower()}")
                backed_up_count += 1
            except Exception as ex_dump:
                log_diagnostic_exception(f"Emergency dumping session {sid}", "emergency_shutdown", ex_dump)

        write_to_log_file(server_logs, f"[SHUTDOWN_PROPAGATION] Persisted {backed_up_count} active in-memory session dumps to {RECOVERY_BASE_DIR}", level="INFO", action="EMERGENCY_DUMP")
        cleanup_temp_directories()

        try:
            if httpd_server and hasattr(httpd_server, 'shutdown'):
                httpd_server.shutdown()
            if httpd_server and hasattr(httpd_server, 'socket') and httpd_server.socket:
                httpd_server.socket.close()
        except Exception as ex_sock:
            log_diagnostic_exception("Closing HTTP socket", "emergency_shutdown", ex_sock)

        write_to_log_file(server_logs, f"[PROCESS_TERMINATE] Clean shutdown completed. Exiting os._exit(0).", level="INFO", action="SHUTDOWN")
        os._exit(0)

    def emergency_shutdown(sig, frame):
        """Async-signal-safe stub: never acquires locks directly inside signal frame."""
        global GLOBAL_SHUTDOWN_IN_PROGRESS
        if GLOBAL_SHUTDOWN_IN_PROGRESS:
            return
        GLOBAL_SHUTDOWN_IN_PROGRESS = True
        try:
            sig_name = signal.Signals(sig).name
        except Exception:
            sig_name = f"Signal-{sig}"
        threading.Thread(target=_perform_clean_shutdown, args=(sig_name,), daemon=True).start()

    for sig in [signal.SIGINT, signal.SIGTERM]:
        try:
            signal.signal(sig, emergency_shutdown)
        except Exception as e:
            log_diagnostic_exception(f"Registering signal {sig}", "setup_posix_signal_handlers", e)

    if hasattr(signal, 'SIGHUP'):
        try:
            signal.signal(signal.SIGHUP, emergency_shutdown)
        except Exception as e:
            log_diagnostic_exception("Registering SIGHUP", "setup_posix_signal_handlers", e)


NEON_HEX = ['#ffff80', '#a6f5ff', '#ffb3b3', '#b3ffb3', '#ffb3da', '#ffd1a4', '#e1bee7']
NEON_RGB = {
    # Two-stops lighter palette (high-luminance, non-occluding pastel neon)
    '#ffff80': (1.0, 1.0, 128.0 / 255.0),                     # Light Neon Yellow
    '#a6f5ff': (166.0 / 255.0, 245.0 / 255.0, 1.0),           # Light Neon Blue
    '#ffb3b3': (1.0, 179.0 / 255.0, 179.0 / 255.0),           # Light Neon Red
    '#b3ffb3': (179.0 / 255.0, 1.0, 179.0 / 255.0),           # Light Neon Green
    '#ffb3da': (1.0, 179.0 / 255.0, 218.0 / 255.0),           # Light Neon Pink
    '#ffd1a4': (1.0, 209.0 / 255.0, 164.0 / 255.0),           # Light Neon Orange
    '#e1bee7': (225.0 / 255.0, 190.0 / 255.0, 231.0 / 255.0),  # Light Neon Purple
    # Legacy palette backward-compatibility mapping
    '#ffff00': (1.0, 1.0, 128.0 / 255.0),
    '#00f5ff': (166.0 / 255.0, 245.0 / 255.0, 1.0),
    '#ff3131': (1.0, 179.0 / 255.0, 179.0 / 255.0),
    '#39ff14': (179.0 / 255.0, 1.0, 179.0 / 255.0),
    '#ff1493': (1.0, 179.0 / 255.0, 218.0 / 255.0),
    '#ff6600': (1.0, 209.0 / 255.0, 164.0 / 255.0),
    '#b026ff': (225.0 / 255.0, 190.0 / 255.0, 231.0 / 255.0),
    '#fffadc': (1.0, 250.0 / 255.0, 220.0 / 255.0),
    '#f5ebdd': (245.0 / 255.0, 235.0 / 255.0, 221.0 / 255.0),
    '#dff1f1': (223.0 / 255.0, 241.0 / 255.0, 241.0 / 255.0),
}
LIGHT_NEON_RGB = NEON_RGB
LIGHT_NEON_HEX = NEON_HEX


def to_light_neon_rgb(rgb_or_hex):
    """
    Normalizes highlight and comment colors to two-stops-lighter neon colors across
    edit, read, and cross-platform export states. Ensures text beneath is readable.
    """
    if isinstance(rgb_or_hex, str):
        clean = rgb_or_hex.strip().lower()
        if clean in NEON_RGB:
            return NEON_RGB[clean]
        if clean.startswith('#') and len(clean) == 7:
            try:
                raw_r = int(clean[1:3], 16) / 255.0
                raw_g = int(clean[3:5], 16) / 255.0
                raw_b = int(clean[5:7], 16) / 255.0
                # Lighten raw hex if dark (luminance boost)
                lum = 0.299 * raw_r + 0.587 * raw_g + 0.114 * raw_b
                if lum < 0.65:
                    raw_r = raw_r + (1.0 - raw_r) * 0.45
                    raw_g = raw_g + (1.0 - raw_g) * 0.45
                    raw_b = raw_b + (1.0 - raw_b) * 0.45
                return (min(1.0, raw_r), min(1.0, raw_g), min(1.0, raw_b))
            except Exception:
                return NEON_RGB['#ffff80']
        return NEON_RGB['#ffff80']
    elif isinstance(rgb_or_hex, (list, tuple)) and len(rgb_or_hex) >= 3:
        vals = [float(c) / 255.0 if float(c) > 1.0 else float(c) for c in rgb_or_hex[:3]]
        lum = 0.299 * vals[0] + 0.587 * vals[1] + 0.114 * vals[2]
        if lum < 0.65:
            vals = [v + (1.0 - v) * 0.45 for v in vals]
        return tuple(min(1.0, max(0.0, v)) for v in vals)
    return NEON_RGB['#ffff80']


def apply_destructive_redactions(doc, redactions):
    """
    Destructively flattens redactions directly into the PDF content stream.
    Permanently deletes underlying text strings and image binary data at specified coordinates,
    replacing them with immutable solid vector shapes (defaults to solid black).
    Leaves ZERO residual redact annotation layers in the document.
    """
    import pymupdf
    redact_count = 0
    if not redactions:
        return 0

    for r in redactions:
        p_idx = int(r.get('pageIndex', r.get('page_index', 0)))
        bbox = r.get('rect', r.get('bbox'))
        if not bbox or not (0 <= p_idx < len(doc)):
            continue

        rx0, ry0, rx1, ry1 = None, None, None, None
        if isinstance(bbox, dict):
            if 'left' in bbox and 'top' in bbox and 'width' in bbox and 'height' in bbox:
                l = float(bbox['left'])
                t = float(bbox['top'])
                w = float(bbox['width'])
                h = float(bbox['height'])
                rx0, ry0, rx1, ry1 = l, t, l + w, t + h
            elif 'x0' in bbox and 'y0' in bbox and 'x1' in bbox and 'y1' in bbox:
                rx0, ry0, rx1, ry1 = float(bbox['x0']), float(bbox['y0']), float(bbox['x1']), float(bbox['y1'])
        elif isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
            rx0, ry0, rx1, ry1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])

        if rx0 is not None:
            page = doc[p_idx]
            norm_x0 = min(rx0, rx1)
            norm_y0 = min(ry0, ry1)
            norm_x1 = max(rx0, rx1)
            norm_y1 = max(ry0, ry1)

            fill_rgb = r.get('fill', r.get('color', [0, 0, 0]))
            if isinstance(fill_rgb, str):
                fill_norm = parse_color(fill_rgb)
            elif isinstance(fill_rgb, (list, tuple)) and len(fill_rgb) >= 3:
                vals = [float(fill_rgb[0]), float(fill_rgb[1]), float(fill_rgb[2])]
                if any(v > 1.0 for v in vals):
                    fill_norm = tuple(max(0.0, min(1.0, v / 255.0)) for v in vals)
                else:
                    fill_norm = tuple(max(0.0, min(1.0, v)) for v in vals)
            else:
                fill_norm = (0.0, 0.0, 0.0)

            rect = pymupdf.Rect(norm_x0, norm_y0, norm_x1, norm_y1)
            # Permanently remove any overlapping interactive links, form widgets, or annotations under the redaction box
            try:
                for lnk in list(page.get_links() or []):
                    l_rect = lnk.get('from')
                    if l_rect and pymupdf.Rect(l_rect).intersects(rect):
                        page.delete_link(lnk)
            except Exception as ex_rl:
                log_diagnostic_exception("Deleting link inside redaction rect", "apply_destructive_redactions", ex_rl)
            try:
                for wgt in list(page.widgets() or []):
                    if wgt and wgt.rect and wgt.rect.intersects(rect):
                        page.delete_widget(wgt)
            except Exception as ex_rw:
                log_diagnostic_exception("Deleting form widget inside redaction rect", "apply_destructive_redactions", ex_rw)
            try:
                while True:
                    hit_a = None
                    for cand_a in page.annots():
                        if not cand_a or getattr(cand_a, 'xref', 0) <= 0:
                            continue
                        if isinstance(cand_a.type, (tuple, list)) and cand_a.type[0] == 12:
                            continue  # Skip Redact annotations themselves
                        if cand_a.rect and cand_a.rect.intersects(rect):
                            hit_a = cand_a
                            break
                    if hit_a is None:
                        break
                    page.delete_annot(hit_a)
            except Exception as ex_ra:
                log_diagnostic_exception("Deleting annotation inside redaction rect", "apply_destructive_redactions", ex_ra)

            page.add_redact_annot(rect, fill=fill_norm)
            redact_count += 1

    if redact_count > 0:
        # Pixel-level image redaction + covered vector/line-art removal so redacted text, images,
        # shapes, and inserted overlays are permanently destroyed without wiping surrounding page content
        img_mode = getattr(pymupdf, 'PDF_REDACT_IMAGE_PIXELS', pymupdf.PDF_REDACT_IMAGE_NONE)
        gfx_mode = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
        for page in doc:
            if gfx_mode is not None:
                page.apply_redactions(images=img_mode, graphics=gfx_mode)
            else:
                page.apply_redactions(images=img_mode)

    return redact_count


def build_iso_tounicode_cmap(doc):
    """
    Constructs a standard ISO 32000-1 compliant 1-byte /ToUnicode CMap stream
    matching single-byte Type1 /WinAnsiEncoding fonts.
    """
    cmap_content = """/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /CustomToUnicode def
/CMapType 2 def
1 begincodespacerange <00> <FF> endcodespacerange
2 beginbfrange
<20> <7E> <0020>
<80> <FF> <0080>
endbfrange
endcmap CMapName currentdict /CMap defineresource pop end end"""
    cmap_xref = doc.get_new_xref()
    doc.update_object(cmap_xref, "<< >>")
    doc.update_stream(cmap_xref, cmap_content.encode("latin1"))
    return cmap_xref


def ensure_page_resources(doc, page):
    """
    Guarantees that page has a dedicated, indirect /Resources dictionary.
    If /Resources is an inline dictionary or missing, it is promoted to a new indirect object.
    Also cleans up any invalid /ExtGState or /Font key improperly placed directly on the /Page object.
    """
    # Clean up any malformed /ExtGState placed directly on /Page
    try:
        if doc.xref_get_key(page.xref, "ExtGState")[0] != "null":
            doc.xref_set_key(page.xref, "ExtGState", "null")
    except Exception as ex_extg:
        log_diagnostic_exception("Clean up ExtGState on page", "ensure_indirect_resources", ex_extg)

    res_info = doc.xref_get_key(page.xref, "Resources")
    if res_info[0] == "xref":
        return int(res_info[1].split()[0])
    elif res_info[0] == "dict":
        res_dict = res_info[1].strip()
        res_xref = doc.get_new_xref()
        doc.update_object(res_xref, res_dict)
        doc.xref_set_key(page.xref, "Resources", f"{res_xref} 0 R")
        return res_xref
    else:
        res_xref = doc.get_new_xref()
        doc.update_object(res_xref, "<< >>")
        doc.xref_set_key(page.xref, "Resources", f"{res_xref} 0 R")
        return res_xref


def configure_highlight_annot_appearance(doc, hl, stroke_rgb, annot_nm=None, page=None, rect=None):
    """
    Ensures native PDF Highlight annotations comply with ISO 32000-1 translucency:
    Uses /BM /Multiply /ca 0.28 on bright paper, and switches automatically to /BM /Normal /ca 0.42
    on dark/photographic backgrounds (e.g. cover images) so highlights stay vividly visible in front!
    """
    if not hl:
        return
    try:
        use_normal_blend = False
        if page is not None and rect is not None:
            try:
                clip_r = pymupdf.Rect(rect) & page.rect
                if not clip_r.is_empty and clip_r.width >= 2 and clip_r.height >= 2:
                    pix_chk = page.get_pixmap(clip=clip_r, dpi=36, alpha=False)
                    if pix_chk.samples and len(pix_chk.samples) >= 3:
                        s_buf = pix_chk.samples
                        step = max(3, (len(s_buf) // 180) * 3)
                        tot_lum, cnt_lum = 0.0, 0
                        for idx_p in range(0, len(s_buf) - 2, step):
                            tot_lum += 0.299 * s_buf[idx_p] + 0.587 * s_buf[idx_p + 1] + 0.114 * s_buf[idx_p + 2]
                            cnt_lum += 1
                        if cnt_lum > 0 and (tot_lum / cnt_lum) < 185.0:
                            use_normal_blend = True
            except Exception:
                use_normal_blend = False

        bm_val = "/Normal" if use_normal_blend else "/Multiply"
        alpha_val = "0.42" if use_normal_blend else "0.28"

        doc.xref_set_key(hl.xref, "C", f"[{stroke_rgb[0]:.4f} {stroke_rgb[1]:.4f} {stroke_rgb[2]:.4f}]")
        doc.xref_set_key(hl.xref, "F", "4")
        doc.xref_set_key(hl.xref, "CA", alpha_val)
        doc.xref_set_key(hl.xref, "ca", alpha_val)
        doc.xref_set_key(hl.xref, "BM", bm_val)
        if annot_nm:
            doc.xref_set_key(hl.xref, "NM", f"({escape_pdf_literal(annot_nm)})")

        # Update /AP /N Form XObject ExtGState /H
        ap_info = doc.xref_get_key(hl.xref, "AP")
        if ap_info[0] in ("xref", "dict") and "/N" in ap_info[1]:
            m_ap = re.search(r"/N\s+(\d+)\s+0\s+R", ap_info[1])
            if m_ap:
                ap_xref = int(m_ap.group(1))
                ap_obj = doc.xref_object(ap_xref)
                if "/H" in ap_obj and "/ca" not in ap_obj:
                    new_ap_obj = re.sub(
                        r"/H\s*<<[^>]*>>",
                        f"/H << /BM {bm_val} /ca {alpha_val} /CA {alpha_val} /AIS false >>",
                        ap_obj
                    )
                    doc.update_object(ap_xref, new_ap_obj)
    except Exception as ex_cfg:
        log_diagnostic_exception("Configuring highlight annot appearance", "configure_highlight_annot_appearance", ex_cfg)


def ensure_iso_tounicode_font(doc, page, font_name="F1"):
    """
    Ensures page /Resources has /Font << /F1 <xref> 0 R >> with an embedded /ToUnicode CMap.
    """
    res_xref = ensure_page_resources(doc, page)

    existing_fonts = doc.xref_get_key(res_xref, "Font")
    if existing_fonts[0] in ("xref", "dict") and f"/{font_name}" in existing_fonts[1]:
        return font_name

    base_font_map = {
        "HeBo": "Helvetica-Bold",
        "HeOb": "Helvetica-Oblique",
        "HeBO": "Helvetica-BoldOblique",
        "Helv": "Helvetica",
        "TiRo": "Times-Roman",
        "TiBo": "Times-Bold",
        "TiIt": "Times-Italic",
        "TiBI": "Times-BoldItalic",
        "Cour": "Courier",
        "CoBo": "Courier-Bold",
        "CoOb": "Courier-Oblique",
        "CoBO": "Courier-BoldOblique",
    }
    base_font = base_font_map.get(font_name, "Helvetica")

    cmap_xref = build_iso_tounicode_cmap(doc)
    font_xref = doc.get_new_xref()
    font_dict = f"""<<
  /Type /Font
  /Subtype /Type1
  /BaseFont /{base_font}
  /Encoding /WinAnsiEncoding
  /ToUnicode {cmap_xref} 0 R
>>"""
    doc.update_object(font_xref, font_dict)

    if existing_fonts[0] == "xref":
        fx = int(existing_fonts[1].split()[0])
        cur_obj = doc.xref_object(fx).strip()
        if f"/{font_name}" not in cur_obj:
            if cur_obj.startswith("<<") and cur_obj.endswith(">>"):
                new_obj = f"<< {cur_obj[2:-2].strip()} /{font_name} {font_xref} 0 R >>"
            else:
                new_obj = f"<< /{font_name} {font_xref} 0 R >>"
            doc.update_object(fx, new_obj)
    elif existing_fonts[0] == "dict":
        cur_dict = existing_fonts[1].strip()
        if f"/{font_name}" not in cur_dict:
            if cur_dict.startswith("<<") and cur_dict.endswith(">>"):
                inner = cur_dict[2:-2].strip()
                new_dict = f"<< {inner} /{font_name} {font_xref} 0 R >>"
            else:
                new_dict = f"<< /{font_name} {font_xref} 0 R >>"
            doc.xref_set_key(res_xref, "Font", new_dict)
    else:
        doc.xref_set_key(res_xref, "Font", f"<< /{font_name} {font_xref} 0 R >>")

    return font_name


def apply_iso_extgstate_highlights(doc, highlights_by_page):
    """
    ISO 32000-1 Extended Graphic State (/ExtGState) for Transparency.
    Ensures page /Resources has /ExtGState << /GS_Highlight <xref> 0 R >> with /Type /ExtGState /BM /Multiply /ca 0.25 /CA 0.25.
    Injects vector fill stream: q /GS_Highlight gs <r> <g> <b> rg <x> <y> <w> <h> re f Q.
    """
    if not highlights_by_page:
        return 0

    gs_xref = doc.get_new_xref()
    doc.update_object(gs_xref, "<< /Type /ExtGState /BM /Multiply /ca 0.25 /CA 0.25 /AIS false >>")

    count = 0
    for p_idx, hl_list in highlights_by_page.items():
        if p_idx < 0 or p_idx >= len(doc) or not hl_list:
            continue
        page = doc[p_idx]
        page_h = page.rect.height

        res_xref = ensure_page_resources(doc, page)

        # Safely insert /GS_Highlight into /Resources /ExtGState
        extg_info = doc.xref_get_key(res_xref, "ExtGState")
        if extg_info[0] == "xref":
            target_xref = int(extg_info[1].split()[0])
            cur_obj = doc.xref_object(target_xref).strip()
            if "/GS_Highlight" not in cur_obj:
                if cur_obj.startswith("<<") and cur_obj.endswith(">>"):
                    new_obj = f"<< {cur_obj[2:-2].strip()} /GS_Highlight {gs_xref} 0 R >>"
                else:
                    new_obj = f"<< /GS_Highlight {gs_xref} 0 R >>"
                doc.update_object(target_xref, new_obj)
        elif extg_info[0] == "dict":
            cur_dict = extg_info[1].strip()
            if "/GS_Highlight" not in cur_dict:
                if cur_dict.startswith("<<") and cur_dict.endswith(">>"):
                    inner = cur_dict[2:-2].strip()
                    new_dict = f"<< {inner} /GS_Highlight {gs_xref} 0 R >>"
                else:
                    new_dict = f"<< /GS_Highlight {gs_xref} 0 R >>"
                doc.xref_set_key(res_xref, "ExtGState", new_dict)
        else:
            doc.xref_set_key(res_xref, "ExtGState", f"<< /GS_Highlight {gs_xref} 0 R >>")

        stream_chunks = []
        for hl in hl_list:
            rect_coords = hl.get("rect", [])
            if len(rect_coords) != 4:
                continue
            x0, y0, x1, y1 = [float(v) for v in rect_coords]
            min_x, max_x = min(x0, x1), max(x0, x1)
            min_y, max_y = min(y0, y1), max(y0, y1)
            w = max_x - min_x
            h = max_y - min_y
            if w <= 0 or h <= 0:
                continue

            pdf_x = min_x
            pdf_y = page_h - max_y

            col_hex = hl.get("color", "#ffff00").lstrip("#")
            if len(col_hex) == 6:
                r_c = int(col_hex[0:2], 16) / 255.0
                g_c = int(col_hex[2:4], 16) / 255.0
                b_c = int(col_hex[4:6], 16) / 255.0
            else:
                r_c, g_c, b_c = 0.98, 0.92, 0.02

            chunk = (
                f"q\n"
                f"/GS_Highlight gs\n"
                f"{r_c:.4f} {g_c:.4f} {b_c:.4f} rg\n"
                f"{pdf_x:.2f} {pdf_y:.2f} {w:.2f} {h:.2f} re\n"
                f"f\n"
                f"Q\n"
            )
            stream_chunks.append(chunk)
            count += 1

        if stream_chunks:
            full_hl_stream = "".join(stream_chunks).encode("latin1")
            s_xref = doc.get_new_xref()
            doc.update_object(s_xref, "<< >>")
            doc.update_stream(s_xref, full_hl_stream)

            existing_contents = page.get_contents()
            new_contents = existing_contents + [s_xref]
            contents_arr_str = " ".join(f"{x} 0 R" for x in new_contents)
            doc.xref_set_key(page.xref, "Contents", f"[ {contents_arr_str} ]")

    return count


def inject_iso_text_and_decorations(doc, texts_by_page):
    """
    Injects editable ISO 32000-1 text streams with /ToUnicode CMap mapping
    and explicit underline vector paths directly beneath the text base matrix.
    """
    if not texts_by_page:
        return 0
    count = 0
    for p_idx, text_list in texts_by_page.items():
        if p_idx < 0 or p_idx >= len(doc) or not text_list:
            continue
        page = doc[p_idx]
        page_h = page.rect.height
        font_name = ensure_iso_tounicode_font(doc, page, "F1")

        stream_chunks = []
        for item in text_list:
            chunks = item.get("chunks", [])
            x = float(item.get("x", 72))
            top_y = float(item.get("y", 100))
            font_size = float(item.get("fontSize", 12))
            pdf_y = page_h - top_y - (font_size * 0.8)

            if not chunks:
                raw_text = str(item.get("text", "")).strip()
                if not raw_text:
                    continue
                chunks = [{
                    "text": raw_text,
                    "color": item.get("color", "#000000"),
                    "fontSize": font_size,
                    "underline": bool(item.get("underline", False)),
                    "isBold": bool(item.get("isBold", False)),
                    "isItalic": bool(item.get("isItalic", False))
                }]

            stream_body = []
            stream_body.append("q")
            stream_body.append("BT")
            stream_body.append(f"1 0 0 1 {x:.2f} {pdf_y:.2f} Tm")

            cur_x = x
            underline_segments = []

            for ch_idx, ch in enumerate(chunks):
                ch_text = str(ch.get("text", ""))
                if not ch_text:
                    continue
                ch_size = float(ch.get("fontSize", font_size))
                ch_bold = bool(ch.get("isBold", False))
                ch_italic = bool(ch.get("isItalic", False))
                ch_underline = bool(ch.get("underline", False))

                ch_fam = str(ch.get("fontFamily", item.get("fontFamily", "Helvetica"))).lower()
                if "times" in ch_fam or ("serif" in ch_fam and "sans" not in ch_fam):
                    if ch_bold and ch_italic:
                        f_name = ensure_iso_tounicode_font(doc, page, "TiBI")
                    elif ch_bold:
                        f_name = ensure_iso_tounicode_font(doc, page, "TiBo")
                    elif ch_italic:
                        f_name = ensure_iso_tounicode_font(doc, page, "TiIt")
                    else:
                        f_name = ensure_iso_tounicode_font(doc, page, "TiRo")
                elif "courier" in ch_fam or "mono" in ch_fam:
                    if ch_bold and ch_italic:
                        f_name = ensure_iso_tounicode_font(doc, page, "CoBO")
                    elif ch_bold:
                        f_name = ensure_iso_tounicode_font(doc, page, "CoBo")
                    elif ch_italic:
                        f_name = ensure_iso_tounicode_font(doc, page, "CoOb")
                    else:
                        f_name = ensure_iso_tounicode_font(doc, page, "Cour")
                else:
                    if ch_bold and ch_italic:
                        f_name = ensure_iso_tounicode_font(doc, page, "HeBO")
                    elif ch_bold:
                        f_name = ensure_iso_tounicode_font(doc, page, "HeBo")
                    elif ch_italic:
                        f_name = ensure_iso_tounicode_font(doc, page, "HeOb")
                    else:
                        f_name = ensure_iso_tounicode_font(doc, page, "Helv")

                c_hex = str(ch.get("color", "#000000")).lstrip("#")
                if len(c_hex) == 6:
                    r_c = int(c_hex[0:2], 16) / 255.0
                    g_c = int(c_hex[2:4], 16) / 255.0
                    b_c = int(c_hex[4:6], 16) / 255.0
                else:
                    r_c, g_c, b_c = 0.0, 0.0, 0.0

                escaped_text = ch_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

                if ch_idx > 0:
                    stream_body.append(f"1 0 0 1 {cur_x:.2f} {pdf_y:.2f} Tm")

                stream_body.append(f"/{f_name} {ch_size:.2f} Tf")
                stream_body.append(f"{r_c:.4f} {g_c:.4f} {b_c:.4f} rg")
                stream_body.append(f"({escaped_text}) Tj")

                ch_width = float(ch.get("width", 0))
                if ch_width <= 0:
                    ch_width = len(ch_text) * ch_size * 0.55

                if ch_underline:
                    underline_segments.append((cur_x, cur_x + ch_width, pdf_y - (ch_size * 0.15), max(0.75, ch_size * 0.08), (r_c, g_c, b_c)))

                cur_x += ch_width

            stream_body.append("ET")

            for u_start, u_end, u_y, u_sw, u_col in underline_segments:
                stream_body.append(f"{u_col[0]:.4f} {u_col[1]:.4f} {u_col[2]:.4f} RG")
                stream_body.append(f"{u_sw:.2f} w")
                stream_body.append(f"{u_start:.2f} {u_y:.2f} m")
                stream_body.append(f"{u_end:.2f} {u_y:.2f} l")
                stream_body.append("S")

            stream_body.append("Q\n")
            stream_chunks.append("\n".join(stream_body))
            count += 1

        if stream_chunks:
            full_text_stream = "".join(stream_chunks).encode("latin1", errors="replace")
            s_xref = doc.get_new_xref()
            doc.update_object(s_xref, "<< >>")
            doc.update_stream(s_xref, full_text_stream)

            existing_contents = page.get_contents()
            new_contents = existing_contents + [s_xref]
            contents_arr_str = " ".join(f"{x} 0 R" for x in new_contents)
            doc.xref_set_key(page.xref, "Contents", f"[ {contents_arr_str} ]")

    return count


def ensure_standard_font_resources(doc):
    """
    Creates or retrieves the standard Base14 typography dictionary (/DR)
    referenced by the Document Catalog's /AcroForm and /FreeText annotations.
    """
    cat_xref = doc.pdf_catalog()
    acro_info = doc.xref_get_key(cat_xref, 'AcroForm')
    if acro_info[0] != 'null' and acro_info[0] in ('dict', 'xref'):
        dr_match = re.search(r'/DR\s+(\d+)\s+0\s+R', acro_info[1])
        if dr_match:
            return int(dr_match.group(1))

    font_defs = {
        'Helv': '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
        'HeBo': '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>',
        'HeOb': '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique /Encoding /WinAnsiEncoding >>',
        'HeBO': '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-BoldOblique /Encoding /WinAnsiEncoding >>',
        'TiRo': '<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding /WinAnsiEncoding >>',
        'TiBo': '<< /Type /Font /Subtype /Type1 /BaseFont /Times-Bold /Encoding /WinAnsiEncoding >>',
        'TiIt': '<< /Type /Font /Subtype /Type1 /BaseFont /Times-Italic /Encoding /WinAnsiEncoding >>',
        'TiBI': '<< /Type /Font /Subtype /Type1 /BaseFont /Times-BoldItalic /Encoding /WinAnsiEncoding >>',
        'Cour': '<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>',
        'CoBo': '<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Bold /Encoding /WinAnsiEncoding >>',
        'CoOb': '<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Oblique /Encoding /WinAnsiEncoding >>',
        'CoBO': '<< /Type /Font /Subtype /Type1 /BaseFont /Courier-BoldOblique /Encoding /WinAnsiEncoding >>',
        'ZaDb': '<< /Type /Font /Subtype /Type1 /BaseFont /ZapfDingbats >>'
    }
    font_xrefs = {}
    for fname, fdict in font_defs.items():
        fx = doc.get_new_xref()
        doc.update_object(fx, fdict)
        font_xrefs[fname] = fx

    font_subdict = " ".join(f"/{fn} {fx} 0 R" for fn, fx in font_xrefs.items())
    dr_xref = doc.get_new_xref()
    doc.update_object(dr_xref, f"<< /Font << {font_subdict} >> >>")

    # Preserve existing /AcroForm fields instead of overwriting the dictionary!
    if acro_info[0] == 'xref':
        acro_xref = int(acro_info[1].split()[0])
        doc.xref_set_key(acro_xref, 'DR', f"{dr_xref} 0 R")
        if doc.xref_get_key(acro_xref, 'DA')[0] == 'null':
            doc.xref_set_key(acro_xref, 'DA', "(/Helv 12 Tf 0 g)")
    elif acro_info[0] == 'dict':
        cur_dict = acro_info[1].strip()
        if cur_dict.startswith('<<') and cur_dict.endswith('>>'):
            inner = cur_dict[2:-2].strip()
            add_da = "" if "/DA" in inner else " /DA (/Helv 12 Tf 0 g)"
            doc.xref_set_key(cat_xref, 'AcroForm', f"<< {inner} /DR {dr_xref} 0 R{add_da} >>")
        else:
            doc.xref_set_key(cat_xref, 'AcroForm', f"<< /DR {dr_xref} 0 R /DA (/Helv 12 Tf 0 g) >>")
    else:
        doc.xref_set_key(cat_xref, 'AcroForm', f"<< /DR {dr_xref} 0 R /DA (/Helv 12 Tf 0 g) >>")
    return dr_xref

def is_valid_web_font(buf: bytes) -> bool:
    """
    Validates that an extracted font binary contains the minimum required OpenType/TrueType tables
    (specifically 'OS/2', 'cmap', 'head') required by browser OpenType Sanitizer (OTS).
    Subset fonts extracted from PDFs frequently omit the 'OS/2' table, causing modern browsers to
    reject the font with 'OTS parsing error: OS/2: missing required table'.
    """
    if not buf or len(buf) < 12:
        return False
    tag = buf[:4]
    # TrueType / OpenType sfnt headers (0x00010000, 'true', 'OTTO')
    if tag in (b'\x00\x01\x00\x00', b'true', b'OTTO'):
        try:
            num_tables = struct.unpack('>H', buf[4:6])[0]
            if len(buf) < 12 + num_tables * 16:
                return False
            has_os2 = False
            has_cmap = False
            has_head = False
            for i in range(num_tables):
                t_tag = buf[12 + i * 16 : 16 + i * 16]
                if t_tag == b'OS/2':
                    has_os2 = True
                elif t_tag == b'cmap':
                    has_cmap = True
                elif t_tag == b'head':
                    has_head = True
            return has_os2 and has_cmap and has_head
        except Exception:
            return False
    elif tag == b'wOFF':
        try:
            num_tables = struct.unpack('>H', buf[12:14])[0]
            for i in range(num_tables):
                t_tag = buf[44 + i * 20 : 48 + i * 20]
                if t_tag == b'OS/2':
                    return True
            return False
        except Exception:
            return False
    elif tag == b'wOF2':
        return True
    return False


_SYNTHETIC_PDF_FONT_RE = re.compile(
    r'^(?:'
    r'cidfont\s*\+?\s*f?\d+|'
    r'(?:[a-z]{6}\+)?(?:f|t|c|g|r|tt|t1|c0|c2|cf|fn|font)\s*[_-]?\s*\d+(?:[_-]\d+)?|'
    r'g_d\d+_f\d+|'
    r'identity[-_]?[hv]'
    r')$',
    re.IGNORECASE,
)


def _is_synthetic_pdf_font_name(raw_name: str) -> bool:
    """Returns True when a PDF font name is a synthetic slot/CID placeholder (e.g. CIDFont+F2, F1, F 2, F12, TT0, C2_0)."""
    s = str(raw_name or '').strip().strip('\'" ')
    if not s:
        return True
    first = s.split(',')[0].strip()
    if _SYNTHETIC_PDF_FONT_RE.match(first):
        return True
    tail = first.split('+')[-1].strip()
    if _SYNTHETIC_PDF_FONT_RE.match(tail):
        return True
    slug = re.sub(r'[^a-z0-9]', '', tail.lower())
    if len(slug) < 3 or re.fullmatch(r'(?:f|t|c|g|r|tt)\d+', slug) or re.fullmatch(r'[a-z]{1,2}\d+', slug):
        return True
    return False


def _parse_sfnt_name_table(data: bytes) -> dict:
    """Parse TrueType/OpenType 'name' table (IDs 1=Family, 2=Subfamily, 4=FullName, 6=PostScript, 16=TypoFamily, 17=TypoSubfamily)."""
    if not data or len(data) < 12:
        return {}
    try:
        base_off = 0
        if data[:4] == b'ttcf' and len(data) >= 16:
            num_fonts = struct.unpack('>I', data[8:12])[0]
            if num_fonts > 0:
                base_off = struct.unpack('>I', data[12:16])[0]
        if base_off + 12 > len(data):
            return {}
        sfnt, num_tables = struct.unpack('>IH', data[base_off:base_off + 6])
        if sfnt not in (0x00010000, 0x4F54544F, 0x74727565):
            return {}
        name_off = 0
        for i in range(min(num_tables, 128)):
            pos = base_off + 12 + i * 16
            if pos + 16 > len(data):
                break
            if data[pos:pos + 4] == b'name':
                name_off = struct.unpack('>I', data[pos + 8:pos + 12])[0]
                break
        if not name_off or name_off + 6 > len(data):
            return {}
        _, count, str_offset = struct.unpack('>HHH', data[name_off:name_off + 6])
        str_base = name_off + str_offset
        best = {}
        for i in range(min(count, 512)):
            rec_pos = name_off + 6 + i * 12
            if rec_pos + 12 > len(data):
                break
            plat, enc, lang, name_id, length, offset = struct.unpack('>HHHHHH', data[rec_pos:rec_pos + 12])
            if name_id not in (1, 2, 4, 6, 16, 17) or length == 0:
                continue
            raw = data[str_base + offset:str_base + offset + length]
            if not raw:
                continue
            if plat in (0, 3):
                val = raw.decode('utf-16-be', errors='ignore').strip('\x00 ').strip()
            elif plat == 1 and enc == 0:
                val = raw.decode('mac_roman', errors='ignore').strip('\x00 ').strip()
            else:
                val = raw.decode('latin-1', errors='ignore').strip('\x00 ').strip()
            if not val:
                continue
            score = 2 if (plat == 3 and lang == 0x0409) else (1 if plat == 3 else 0)
            prev = best.get(name_id)
            if prev is None or score > prev[0]:
                best[name_id] = (score, val)
        return {k: v[1] for k, v in best.items()}
    except Exception:
        return {}


def _inspect_pdf_font_descriptor(doc, f_xref: int) -> dict:
    """Fallback metadata lookup via PDF /FontDescriptor & /DescendantFonts when binary name tables are absent."""
    info = {"family": "", "fontName": "", "isBold": False, "isItalic": False, "isSerif": False, "isMono": False}
    try:
        visited = set()
        queue = [int(f_xref)]
        while queue and len(visited) < 8:
            xr = queue.pop(0)
            if xr <= 0 or xr in visited:
                continue
            visited.add(xr)
            obj = doc.xref_object(xr, compressed=True) or ''
            m_fam = re.search(r'/FontFamily\s*\(([^)]+)\)', obj)
            if m_fam and not info["family"]:
                cand = m_fam.group(1).strip()
                if cand and not _is_synthetic_pdf_font_name(cand):
                    info["family"] = cand
            m_fn = re.search(r'/FontName\s*/([^\s/<>\[\]()]+)', obj)
            if m_fn and not info["fontName"]:
                cand = m_fn.group(1).strip()
                if cand and not _is_synthetic_pdf_font_name(cand):
                    info["fontName"] = cand
            m_fl = re.search(r'/Flags\s+(\d+)', obj)
            if m_fl:
                fl = int(m_fl.group(1))
                if fl & 1:
                    info["isMono"] = True
                if fl & 2:
                    info["isSerif"] = True
                if fl & 64:
                    info["isItalic"] = True
                if fl & (1 << 18):
                    info["isBold"] = True
            for ref_m in re.finditer(r'/(?:FontDescriptor|DescendantFonts)\s*(?:\[\s*)?(\d+)\s+0\s+R', obj):
                queue.append(int(ref_m.group(1)))
    except Exception:
        pass
    return info


def _resolve_embedded_font_identity(doc, f_xref: int, raw_basefont: str, slot_name: str = "", extracted=None) -> dict:
    """
    Resolves the true human-readable font family & style for a PDF font xref.
    Eliminates synthetic PDF print-driver names (CIDFont+F1, CIDFont+F2, F1, F12, TT0, C2_0)
    by inspecting FreeType (pymupdf.Font), embedded SFNT 'name' tables, and PDF /FontDescriptor.
    """
    if extracted is None:
        try:
            extracted = doc.extract_font(f_xref)
        except Exception:
            extracted = ("", "", "", b"")
    base_name, ext, f_type, buf = extracted if extracted else ("", "", "", b"")
    raw_name = str(base_name or raw_basefont or "").strip()
    is_synth = _is_synthetic_pdf_font_name(raw_name) or _is_synthetic_pdf_font_name(raw_basefont)

    res_name = ""
    res_family = ""
    is_bold = False
    is_italic = False
    is_serif = False
    is_mono = False
    font_weight = 400
    resolved_from_binary = False

    # Tier 1 + Tier 2: Inspect embedded font binary via FreeType & OpenType 'name' table
    if buf and len(buf) > 32:
        sfnt_names = _parse_sfnt_name_table(buf)
        ft_name = ""
        try:
            ft_font = pymupdf.Font(fontbuffer=buf)
            ft_name = str(getattr(ft_font, 'name', '') or '').strip()
            ft_flags = getattr(ft_font, 'flags', {}) or {}
            if isinstance(ft_flags, dict):
                is_bold = bool(ft_flags.get('bold'))
                is_italic = bool(ft_flags.get('italic'))
                is_serif = bool(ft_flags.get('serif'))
                is_mono = bool(ft_flags.get('mono'))
        except Exception:
            ft_name = ""

        # Typographic Family (16) -> Family (1) -> FullName (4) -> FreeType name -> PostScript (6)
        sfnt_fam = sfnt_names.get(16) or sfnt_names.get(1) or ""
        sfnt_sub = sfnt_names.get(17) or sfnt_names.get(2) or ""
        sfnt_full = sfnt_names.get(4) or ""
        sfnt_ps = sfnt_names.get(6) or ""

        sub_low = f"{sfnt_sub} {sfnt_full} {ft_name}".lower()
        if any(k in sub_low for k in ('black', 'heavy')):
            font_weight = 900
            is_bold = True
        elif 'extrabold' in sub_low:
            font_weight = 800
            is_bold = True
        elif any(k in sub_low for k in ('bold', 'semibold', 'demibold')) or is_bold:
            font_weight = 600 if ('semi' in sub_low or 'demi' in sub_low) else 700
            is_bold = True
        elif 'medium' in sub_low:
            font_weight = 500
        elif 'light' in sub_low:
            font_weight = 300
        if 'italic' in sub_low or 'oblique' in sub_low:
            is_italic = True

        # Choose the cleanest non-synthetic family & full name
        for cand in (sfnt_fam, ft_name, sfnt_full, sfnt_ps):
            if cand and not _is_synthetic_pdf_font_name(cand):
                res_family = cand
                break
        for cand in (ft_name, sfnt_full, sfnt_ps, sfnt_fam):
            if cand and not _is_synthetic_pdf_font_name(cand):
                res_name = cand
                break
        if res_family or res_name:
            resolved_from_binary = True

    # Tier 3: PDF /FontDescriptor /FontFamily & /FontName fallback
    if not res_family and is_synth:
        desc_meta = _inspect_pdf_font_descriptor(doc, f_xref)
        if desc_meta["family"] or desc_meta["fontName"]:
            res_family = desc_meta["family"] or desc_meta["fontName"]
            res_name = desc_meta["fontName"] or desc_meta["family"]
            resolved_from_binary = True
        is_bold = is_bold or desc_meta["isBold"]
        is_italic = is_italic or desc_meta["isItalic"]
        is_serif = is_serif or desc_meta["isSerif"]
        is_mono = is_mono or desc_meta["isMono"]

    # Clean up resolved family (strip trailing 'Regular' / 'Rg' / style suffixes without truncating 'Times New Roman')
    if res_family:
        clean_fam = res_family.strip()
        _fam_suffixes = ('bolditalic', 'boldoblique', 'regular', 'normal', 'oblique', 'italic', 'bold', 'rg', 'bd', 'it')
        _low_fam = clean_fam.lower()
        for _sfx in _fam_suffixes:
            if _low_fam.endswith(_sfx) and len(clean_fam) > len(_sfx):
                _head = clean_fam[:-len(_sfx)]
                if _head and _head[-1] in ' \t_-':
                    clean_fam = _head.rstrip(' \t_-').strip()
                    break
        if not clean_fam.lower().endswith('new roman') and clean_fam.lower().endswith('roman'):
            _head_r = clean_fam[:-5]
            if _head_r and _head_r[-1] in '-_':
                clean_fam = _head_r.rstrip('-_').strip()
        if clean_fam and not _is_synthetic_pdf_font_name(clean_fam):
            res_family = clean_fam
    if not res_family and not is_synth:
        disp_f, _, inf_b, inf_i, _ = _normalize_pdf_font_name(raw_name)
        res_family = disp_f or raw_name.split('+')[-1].strip()
        res_name = raw_name
        is_bold = is_bold or inf_b
        is_italic = is_italic or inf_i

    # Build style-carrying fontName when resolved from a synthetic basefont (e.g. "Arial-Bold", "Arial-Italic", "Calibri")
    if is_synth and res_family:
        if is_bold and is_italic:
            res_name = f"{res_family}-BoldItalic"
        elif is_bold:
            res_name = f"{res_family}-Bold"
        elif is_italic:
            res_name = f"{res_family}-Italic"
        else:
            res_name = res_family
        if font_weight == 400 and is_bold:
            font_weight = 700
    elif not res_name:
        res_name = raw_name or "Helvetica"

    return {
        "resolved": bool(is_synth and resolved_from_binary and res_family),
        "isSynthetic": bool(is_synth and not resolved_from_binary),
        "fontName": res_name,
        "cleanFamily": res_family or (raw_name.split('+')[-1].strip() if not is_synth else ""),
        "rawPdfFont": raw_basefont or base_name or slot_name,
        "isBold": is_bold,
        "isItalic": is_italic,
        "isSerif": is_serif,
        "isMono": is_mono,
        "fontWeight": font_weight,
        "extracted": (base_name, ext, f_type, buf),
    }


def _build_page_font_alias_map(doc, page_num: int):
    """
    Scans doc.get_page_fonts(page_num) once and resolves synthetic font IDs (CIDFont+F1..Fn, F1..Fn)
    to their true embedded TrueType/OpenType identities.
    Returns (basefont_map, slot_map, entries_with_identities).
    """
    basefont_map = {}
    slot_map = {}
    entries = []
    seen_xrefs = set()
    try:
        page_fonts = doc.get_page_fonts(page_num)
    except Exception:
        page_fonts = []
    for f_entry in page_fonts:
        f_xref = f_entry[0]
        raw_bf = str(f_entry[3] or '').strip()
        slot_nm = str(f_entry[4] or '').strip()
        ident = _resolve_embedded_font_identity(doc, f_xref, raw_bf, slot_nm)
        if f_xref not in seen_xrefs:
            seen_xrefs.add(f_xref)
            entries.append((f_entry, ident))
        if raw_bf:
            basefont_map[raw_bf] = ident
            basefont_map[raw_bf.lower()] = ident
        ext_bn = str((ident.get("extracted") or ("",))[0] or "").strip()
        if ext_bn and ext_bn not in basefont_map:
            basefont_map[ext_bn] = ident
            basefont_map[ext_bn.lower()] = ident
        if slot_nm and slot_nm not in slot_map:
            slot_map[slot_nm] = ident
            slot_map[slot_nm.lower()] = ident
    return basefont_map, slot_map, entries


def _is_ghost_deleted_image(im) -> bool:
    """Returns True for 1x1 transparent PNG placeholders left behind by PyMuPDF's page.delete_image()."""
    if not isinstance(im, dict):
        return False
    return int(im.get("width", 0) or 0) <= 2 and int(im.get("height", 0) or 0) <= 2


def _compute_ocr_hidden_overlap(target_rect, hidden_ocr_rects, min_ratio=0.25) -> bool:
    """Returns True when invisible OCR (render_mode=3) rects cumulatively cover target_rect (handles multi-word lines)."""
    if not hidden_ocr_rects or target_rect is None or target_rect.is_empty:
        return False
    probe_area = max(0.01, float(target_rect.width * target_rect.height))
    x_intervals = []
    area_sum = 0.0
    for hr in hidden_ocr_rects:
        inter = target_rect & hr
        if not inter.is_empty and inter.height >= max(1.0, float(target_rect.height) * 0.25):
            area_sum += float(inter.width * inter.height)
            x_intervals.append((float(inter.x0), float(inter.x1)))
    if not x_intervals:
        return False
    if (area_sum / probe_area) >= min_ratio:
        return True
    x_intervals.sort()
    merged_w = 0.0
    cur_s, cur_e = x_intervals[0]
    for s, e in x_intervals[1:]:
        if s <= cur_e + 3.5:
            cur_e = max(cur_e, e)
        else:
            merged_w += (cur_e - cur_s)
            cur_s, cur_e = s, e
    merged_w += (cur_e - cur_s)
    return (merged_w / max(1.0, float(target_rect.width))) >= max(0.32, min_ratio)


def _sample_pix_bg_and_ink_rgb(pix, page_rect, target_rect, bg_rgb=None):
    """Samples median background and contrasting foreground ink RGB in [0..1] from a rendered page pixmap."""
    try:
        pw_i, ph_i = int(pix.width), int(pix.height)
        if pw_i < 3 or ph_i < 3:
            return ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0))
        sx = pw_i / max(1.0, float(page_rect.width))
        sy = ph_i / max(1.0, float(page_rect.height))
        x0 = max(0, min(pw_i - 1, int(round((float(target_rect.x0) - float(page_rect.x0)) * sx))))
        y0 = max(0, min(ph_i - 1, int(round((float(target_rect.y0) - float(page_rect.y0)) * sy))))
        x1 = max(x0 + 1, min(pw_i, int(round((float(target_rect.x1) - float(page_rect.x0)) * sx))))
        y1 = max(y0 + 1, min(ph_i, int(round((float(target_rect.y1) - float(page_rect.y0)) * sy))))

        if bg_rgb is None:
            pad = max(2, int(round(3.5 * sx)))
            ox0, oy0 = max(0, x0 - pad), max(0, y0 - pad)
            ox1, oy1 = min(pw_i, x1 + pad), min(ph_i, y1 + pad)
            ring_r, ring_g, ring_b = [], [], []
            step_x = max(1, (ox1 - ox0) // 48)
            for xx in range(ox0, ox1, step_x):
                for yy in (oy0, min(ph_i - 1, oy0 + 1), max(0, oy1 - 2), oy1 - 1):
                    p_rgb = pix.pixel(xx, yy)[:3]
                    ring_r.append(p_rgb[0]); ring_g.append(p_rgb[1]); ring_b.append(p_rgb[2])
            step_y = max(1, (oy1 - oy0) // 16)
            for yy in range(oy0, oy1, step_y):
                for xx in (ox0, ox1 - 1):
                    p_rgb = pix.pixel(xx, yy)[:3]
                    ring_r.append(p_rgb[0]); ring_g.append(p_rgb[1]); ring_b.append(p_rgb[2])
            if ring_r:
                ring_r.sort(); ring_g.sort(); ring_b.sort()
                mid = len(ring_r) // 2
                bg_rgb = (ring_r[mid] / 255.0, ring_g[mid] / 255.0, ring_b[mid] / 255.0)
            else:
                bg_rgb = (1.0, 1.0, 1.0)

        br, bg, bb = float(bg_rgb[0]), float(bg_rgb[1]), float(bg_rgb[2])
        bg_luma = 0.299 * br + 0.587 * bg + 0.114 * bb

        # Sample interior stroke pixels farthest in RGB distance from bg_rgb
        in_step_x = max(1, (x1 - x0) // 72)
        in_step_y = max(1, (y1 - y0) // 24)
        cands = []
        for yy in range(y0, y1, in_step_y):
            for xx in range(x0, x1, in_step_x):
                pr_v, pg_v, pb_v = pix.pixel(xx, yy)[:3]
                rf, gf, bf = pr_v / 255.0, pg_v / 255.0, pb_v / 255.0
                d2 = (rf - br) ** 2 + (gf - bg) ** 2 + (bf - bb) ** 2
                if d2 >= 0.045:
                    cands.append((d2, rf, gf, bf))

        if not cands:
            ink_rgb = (1.0, 1.0, 1.0) if bg_luma < 0.45 else (0.0, 0.0, 0.0)
            return (bg_rgb, ink_rgb)

        cands.sort(key=lambda t: t[0], reverse=True)
        top_n = max(4, min(len(cands), max(8, len(cands) // 6)))
        top_slice = cands[:top_n]
        rs = sorted(t[1] for t in top_slice)
        gs = sorted(t[2] for t in top_slice)
        bs = sorted(t[3] for t in top_slice)
        mid = len(top_slice) // 2
        ir, ig, ib = rs[mid], gs[mid], bs[mid]
        ink_luma = 0.299 * ir + 0.587 * ig + 0.114 * ib
        chroma = max(ir, ig, ib) - min(ir, ig, ib)

        if bg_luma < 0.45:
            if ink_luma > 0.70 and chroma < 0.28:
                ir, ig, ib = 1.0, 1.0, 1.0
            elif ink_luma <= bg_luma + 0.08:
                ir, ig, ib = 1.0, 1.0, 1.0
        elif bg_luma > 0.65:
            if ink_luma < 0.24 and chroma < 0.20:
                ir, ig, ib = 0.0, 0.0, 0.0

        return (bg_rgb, (round(ir, 4), round(ig, 4), round(ib, 4)))
    except Exception:
        return ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0))


def extract_page_text_spans(doc, page, page_idx):
    """
    Extracts structured layout data (blocks, lines, spans) and embedded fonts for a page.
    Iso-decouples character tracking (/Tc) from word spacing (/Tw) via space-delimited run tokenization.
    """
    text_dict = page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)
    basefont_alias_map, slot_alias_map, page_font_entries = _build_page_font_alias_map(doc, page.number)
    spans_list = []
    lines_list = []
    blocks_list = []

    # Detect invisible OCR text spans (render_mode == 3) via get_texttrace() so Edit Text knows
    # whether old letters live in the vector stream (fill=False) vs baked into a scanned photo!
    hidden_ocr_rects = []
    try:
        for tr in page.get_texttrace():
            if tr.get("type") == 3 and tr.get("bbox"):
                hidden_ocr_rects.append(pymupdf.Rect(tr["bbox"]))
    except Exception:
        hidden_ocr_rects = []

    # Cache ONE lightweight page raster when invisible OCR text is present so MuPDF's default #000000
    # fill color on render_mode=3 spans can be upgraded to true sampled ink (e.g. white text on red banners).
    ocr_color_pix = None
    if hidden_ocr_rects:
        try:
            ocr_color_pix = page.get_pixmap(dpi=96, alpha=False)
        except Exception:
            ocr_color_pix = None
    
    for b_idx, block in enumerate(text_dict.get("blocks", [])):
        if block.get("type", 0) != 0:
            continue
        block_bbox = [round(float(c), 2) for c in block.get("bbox", [0, 0, 0, 0])]
        block_lines = []
        block_spans = []
        for l_idx, line in enumerate(block.get("lines", [])):
            line_bbox = [round(float(c), 2) for c in line.get("bbox", [0, 0, 0, 0])]
            line_spans = []
            line_text_parts = []
            for s_idx, span in enumerate(line.get("spans", [])):
                raw_chars = span.get("chars")
                char_bounds = []
                if isinstance(raw_chars, list) and len(raw_chars) > 0:
                    sb_fallback = span.get("bbox", [0, 0, 0, 0])
                    text_parts = []
                    for ch_item in raw_chars:
                        ch_s = str(ch_item.get("c", "")).replace("\u00a0", " ").replace("\u00ad", "-")
                        if not ch_s:
                            continue
                        cb = ch_item.get("bbox", sb_fallback)
                        try:
                            cx0 = round(float(cb[0]), 2)
                            cx1 = round(float(cb[2]), 2)
                            if math.isnan(cx0) or math.isinf(cx0) or math.isnan(cx1) or math.isinf(cx1):
                                cx0, cx1 = round(float(sb_fallback[0]), 2), round(float(sb_fallback[2]), 2)
                        except Exception:
                            cx0, cx1 = 0.0, 0.0
                        if len(ch_s) == 1:
                            text_parts.append(ch_s)
                            char_bounds.append([cx0, cx1])
                        else:
                            step = (cx1 - cx0) / float(len(ch_s))
                            for ci, single_ch in enumerate(ch_s):
                                text_parts.append(single_ch)
                                char_bounds.append([round(cx0 + ci * step, 2), round(cx0 + (ci + 1) * step, 2)])
                    text_content = "".join(text_parts)
                else:
                    text_content = span.get("text", "").replace("\u00a0", " ").replace("\u00ad", "-")
                if not text_content:
                    continue
                line_text_parts.append(text_content)
                s_col = span.get("color", 0)
                r_val = (s_col >> 16) & 0xFF
                g_val = (s_col >> 8) & 0xFF
                b_val = s_col & 0xFF
                hex_col = f"#{r_val:02x}{g_val:02x}{b_val:02x}"
                
                raw_font_str = span.get("font", "Helvetica")
                font_str = raw_font_str
                font_alias = basefont_alias_map.get(raw_font_str) or basefont_alias_map.get(raw_font_str.lower())
                if font_alias is None and _is_synthetic_pdf_font_name(raw_font_str):
                    tail_slot = raw_font_str.split('+')[-1].strip()
                    font_alias = slot_alias_map.get(tail_slot) or slot_alias_map.get(tail_slot.lower())
                resolved_font_family = ""
                if font_alias and (font_alias.get("resolved") or (font_alias.get("cleanFamily") and _is_synthetic_pdf_font_name(raw_font_str))):
                    font_str = font_alias.get("fontName") or font_alias.get("cleanFamily") or raw_font_str
                    resolved_font_family = font_alias.get("cleanFamily") or ""

                font_lower = font_str.lower()
                flags = span.get("flags", 0)

                # Check bitmask, embedded TTF metadata, and name tokens for exact numeric font weight (100 - 900)
                font_weight = 400
                if any(tok in font_lower for tok in ['black', 'heavy']):
                    font_weight = 900
                elif 'extrabold' in font_lower:
                    font_weight = 800
                elif any(tok in font_lower for tok in ['bold', 'semibold', 'demibold']):
                    font_weight = 700 if 'bold' in font_lower and 'semi' not in font_lower and 'demi' not in font_lower else 600
                elif 'medium' in font_lower:
                    font_weight = 500
                elif 'light' in font_lower:
                    font_weight = 300
                elif any(tok in font_lower for tok in ['thin', 'hairline']):
                    font_weight = 200
                elif bool(flags & (1 << 4)) or (font_alias and font_alias.get("isBold")):
                    font_weight = max(700, int(font_alias.get("fontWeight", 700)) if font_alias else 700)

                is_bold = font_weight >= 600
                # PyMuPDF span flags: 1<<0=superscript, 1<<1=italic, 1<<2=serifed, 1<<3=monospaced, 1<<4=bold
                is_italic = bool(flags & (1 << 1)) or ('italic' in font_lower or 'oblique' in font_lower) or bool(font_alias and font_alias.get("isItalic"))
                font_style = 'italic' if is_italic else 'normal'
                is_serif = bool(flags & (1 << 2)) or ('times' in font_lower or 'serif' in font_lower or 'georgia' in font_lower or 'cambria' in font_lower or 'garamond' in font_lower) or bool(font_alias and font_alias.get("isSerif") and 'arial' not in font_lower and 'calibri' not in font_lower and 'sans' not in font_lower)
                is_mono = bool(flags & (1 << 3)) or ('courier' in font_lower or 'mono' in font_lower or 'consola' in font_lower) or bool(font_alias and font_alias.get("isMono"))

                # Never expose raw synthetic PDF font slot IDs (F1, F2, F12, CIDFont+F2) when no embedded name exists
                if _is_synthetic_pdf_font_name(font_str):
                    if is_mono:
                        font_str = "Courier New"
                        resolved_font_family = "Courier New"
                    elif is_serif:
                        font_str = "Times New Roman"
                        resolved_font_family = "Times New Roman"
                    else:
                        font_str = "Arial"
                        resolved_font_family = "Arial"
                    font_lower = font_str.lower()

                if is_mono:
                    fallback_family = "Courier New, Courier, monospace"
                elif is_serif:
                    fallback_family = "Times New Roman, Times, Georgia, serif"
                else:
                    fallback_family = "Helvetica Neue, Helvetica, Arial, sans-serif"

                # Defensive sub-pixel font size and bounding box validation
                page_rect = page.rect
                try:
                    f_size = float(span.get("size", 12))
                    if math.isnan(f_size) or math.isinf(f_size) or f_size <= 0:
                        f_size = 11.0
                except Exception:
                    f_size = 11.0

                try:
                    raw_bbox = span.get("bbox", [0, 0, 0, 0])
                    s_bbox = [round(float(c), 2) for c in raw_bbox]
                    if any(math.isnan(c) or math.isinf(c) for c in s_bbox) or s_bbox[2] <= s_bbox[0] or s_bbox[3] <= s_bbox[1]:
                        s_bbox = [round(page_rect.x0 + 36, 2), round(page_rect.y0 + 36, 2), round(page_rect.x0 + 150, 2), round(page_rect.y0 + 36 + f_size * 1.2, 2)]
                except Exception:
                    s_bbox = [round(page_rect.x0 + 36, 2), round(page_rect.y0 + 36, 2), round(page_rect.x0 + 150, 2), round(page_rect.y0 + 36 + f_size * 1.2, 2)]

                w_actual = max(0.1, s_bbox[2] - s_bbox[0])
                n_chars = max(1, len(text_content))

                # Space-Delimited Word Run Tokenization & /Tw vs /Tc Decoupling
                words = text_content.split(' ')
                space_count = len(words) - 1
                t_c = 0.0
                t_w = 0.0

                try:
                    f_lookup = 'helv'
                    if is_mono:
                        f_lookup = 'cour'
                    elif is_serif:
                        f_lookup = 'tiro'
                    
                    # Compute un-tracked intrinsic layout width for each word block independently
                    word_lengths = []
                    for w in words:
                        try:
                            wl = pymupdf.get_text_length(w, fontname=font_str, fontsize=f_size)
                        except Exception:
                            try:
                                wl = pymupdf.get_text_length(w, fontname=f_lookup, fontsize=f_size)
                            except Exception:
                                wl = len(w) * f_size * 0.5
                        word_lengths.append(wl)

                    w_words_natural = sum(word_lengths)
                    try:
                        w_space_natural = pymupdf.get_text_length(' ', fontname=font_str, fontsize=f_size)
                    except Exception:
                        try:
                            w_space_natural = pymupdf.get_text_length(' ', fontname=f_lookup, fontsize=f_size)
                        except Exception:
                            w_space_natural = f_size * 0.25

                    w_natural = w_words_natural + (space_count * w_space_natural)
                    delta_w = w_actual - w_natural

                    if space_count == 0:
                        if n_chars >= 2:
                            t_c = delta_w / (n_chars - 1)
                        t_w = 0.0
                    else:
                        chars_data = span.get("chars")
                        if chars_data and len(chars_data) >= 2:
                            # Compute glyph delta between non-space adjacent characters
                            intra_deltas = []
                            for ci in range(len(chars_data) - 1):
                                ch_curr = chars_data[ci]
                                ch_next = chars_data[ci + 1]
                                if ch_curr.get("c") != ' ' and ch_next.get("c") != ' ':
                                    curr_orig = ch_curr.get("origin", [0, 0])[0]
                                    next_orig = ch_next.get("origin", [0, 0])[0]
                                    disp = next_orig - curr_orig
                                    c_len = pymupdf.get_text_length(ch_curr.get("c", ""), fontname=f_lookup, fontsize=f_size)
                                    intra_deltas.append(disp - c_len)
                            if intra_deltas:
                                t_c = sum(intra_deltas) / len(intra_deltas)
                            t_w = (delta_w - ((n_chars - 1) * t_c)) / space_count
                        else:
                            # Span level: allocate expansion delta primarily to word spacing if inter-word
                            if abs(delta_w) > 0.1:
                                t_w = delta_w / space_count
                                t_c = 0.0
                            else:
                                t_c = 0.0
                                t_w = 0.0

                    # Numerical metric validation
                    if math.isnan(t_c) or math.isinf(t_c):
                        t_c = 0.0
                    if math.isnan(t_w) or math.isinf(t_w):
                        t_w = 0.0

                    # Noise filtering and extreme metric distortion protection
                    if abs(t_c) < 0.04 or abs(t_c) > (f_size * 0.4):
                        t_c = 0.0
                    # If word spacing is negative or excessively large, it is a font metric mismatch artifact
                    if t_w < -1.5 or t_w > (f_size * 0.5):
                        t_w = 0.0
                    elif abs(t_w) < 0.05:
                        t_w = 0.0
                except Exception as ex_sp:
                    t_c = 0.0
                    t_w = 0.0

                raw_origin = span.get("origin", [s_bbox[0], s_bbox[3]])
                try:
                    s_origin = [round(float(raw_origin[0]), 2), round(float(raw_origin[1]), 2)]
                    if any(math.isnan(c) or math.isinf(c) for c in s_origin):
                        s_origin = [s_bbox[0], s_bbox[3]]
                except Exception:
                    s_origin = [s_bbox[0], s_bbox[3]]

                structural_path_id = f"p{page_idx}_b{b_idx}_l{l_idx}_s{s_idx}"
                is_ocr_hidden = False
                if hidden_ocr_rects:
                    try:
                        sr = pymupdf.Rect(s_bbox)
                        is_ocr_hidden = _compute_ocr_hidden_overlap(sr, hidden_ocr_rects, min_ratio=0.25)
                    except Exception:
                        is_ocr_hidden = False
                # MuPDF always reports fill color #000000 for render_mode=3 OCR spans regardless of RG/rg;
                # sample the real foreground ink color from the cached raster pixmap so dark banners report crisp white!
                if is_ocr_hidden and s_col == 0 and ocr_color_pix is not None:
                    try:
                        _, sampled_ink = _sample_pix_bg_and_ink_rgb(ocr_color_pix, page.rect, pymupdf.Rect(s_bbox))
                        r_val = max(0, min(255, int(round(sampled_ink[0] * 255))))
                        g_val = max(0, min(255, int(round(sampled_ink[1] * 255))))
                        b_val = max(0, min(255, int(round(sampled_ink[2] * 255))))
                        hex_col = f"#{r_val:02x}{g_val:02x}{b_val:02x}"
                    except Exception:
                        pass
                span_record = {
                    "spanId": structural_path_id,
                    "structuralPathId": structural_path_id,
                    "blockId": f"p{page_idx}_b{b_idx}",
                    "lineId": f"p{page_idx}_b{b_idx}_l{l_idx}",
                    "pageIndex": page_idx,
                    "text": text_content,
                    "bbox": s_bbox,
                    "origin": s_origin,
                    "size": round(f_size, 2),
                    "font": font_str,
                    "fontFamily": resolved_font_family or font_str,
                    "rawPdfFont": raw_font_str,
                    "flags": flags,
                    "fontWeight": font_weight,
                    "fontStyle": font_style,
                    "isBold": is_bold,
                    "isItalic": is_italic,
                    "isSerif": is_serif,
                    "isMono": is_mono,
                    "isOcrHidden": is_ocr_hidden,
                    "fallbackFamily": fallback_family,
                    "color": hex_col,
                    "rgb": [r_val / 255.0, g_val / 255.0, b_val / 255.0],
                    "ascender": round(float(span.get("ascender", 0.8)), 3),
                    "descender": round(float(span.get("descender", -0.2)), 3),
                    "letterSpacing": round(float(t_c), 3),
                    "wordSpacing": round(float(t_w), 3),
                    "textDecoration": "none",
                    "charBounds": char_bounds
                }
                spans_list.append(span_record)
                line_spans.append(span_record)

            if line_spans:
                # Concatenate spans cleanly without injecting artificial spaces when spans already include whitespace or abut tightly
                joined_line = ""
                for idx_sp, sp_rec in enumerate(line_spans):
                    part_t = sp_rec["text"]
                    if idx_sp > 0:
                        prev_sp = line_spans[idx_sp - 1]
                        prev_t = prev_sp["text"]
                        gap_x = sp_rec["bbox"][0] - prev_sp["bbox"][2]
                        if not prev_t.endswith(" ") and not part_t.startswith(" ") and gap_x > max(1.5, sp_rec["size"] * 0.18):
                            joined_line += " "
                    joined_line += part_t
                line_record = {
                    "lineId": f"p{page_idx}_b{b_idx}_l{l_idx}",
                    "blockId": f"p{page_idx}_b{b_idx}",
                    "pageIndex": page_idx,
                    "bbox": line_bbox,
                    "text": joined_line,
                    "spans": line_spans,
                    "dir": line.get("dir", (1.0, 0.0)),
                    "wmode": line.get("wmode", 0)
                }
                lines_list.append(line_record)
                block_lines.append(line_record)
                block_spans.extend(line_spans)

        if block_lines:
            blocks_list.append({
                "blockId": f"p{page_idx}_b{b_idx}",
                "pageIndex": page_idx,
                "bbox": block_bbox,
                "lines": block_lines,
                "spans": block_spans,
                "text": "\n".join(l["text"] for l in block_lines),
                "lineCount": len(block_lines)
            })

    fonts_list = []
    try:
        for f_entry, ident in page_font_entries:
            f_xref = f_entry[0]
            try:
                base_name, ext, f_type, buf = ident.get("extracted") or ("", "", "", b"")
                raw_pdf_fn = base_name or f_entry[3]
                effective_fn = ident.get("fontName") or raw_pdf_fn
                clean_name = ident.get("cleanFamily") or (effective_fn.split("+")[-1].strip() if effective_fn else f_entry[3])
                if buf and len(buf) > 0 and is_valid_web_font(buf):
                    b64_buf = base64.b64encode(buf).decode("utf-8")
                    data_uri = f"data:font/{ext or 'ttf'};base64,{b64_buf}"
                    fonts_list.append({
                        "xref": f_xref,
                        "fontName": effective_fn,
                        "rawPdfFont": raw_pdf_fn,
                        "cleanFontFamily": clean_name,
                        "ext": ext or "ttf",
                        "fontType": f_type,
                        "dataUri": data_uri,
                        "isEmbedded": True
                    })
                else:
                    fonts_list.append({
                        "xref": f_xref,
                        "fontName": effective_fn,
                        "rawPdfFont": raw_pdf_fn,
                        "cleanFontFamily": clean_name,
                        "ext": None,
                        "fontType": f_entry[2],
                        "dataUri": None,
                        "isEmbedded": False
                    })
            except Exception as ex_fe:
                log_diagnostic_exception("Processing font entry", "extract_page_text_spans", ex_fe)
    except Exception as ex_f:
        log_diagnostic_exception("Extracting page fonts", "extract_page_text_spans", ex_f)

    return spans_list, fonts_list, lines_list, blocks_list
def resolve_standard_postscript_font(font_name_in: str, is_bold: bool, is_italic: bool) -> str:
    """
    Maps font family and formatting flags (isBold, isItalic) to a valid PostScript standard
    variant string compliant with ISO 32000-1 / PyMuPDF standard font chains.
    """
    fn = str(font_name_in or 'helv').strip().lower()
    if 'times' in fn or 'serif' in fn:
        if is_bold and is_italic:
            return 'Times-BoldItalic'
        elif is_bold:
            return 'Times-Bold'
        elif is_italic:
            return 'Times-Italic'
        else:
            return 'Times-Roman'
    elif 'courier' in fn or 'mono' in fn:
        if is_bold and is_italic:
            return 'Courier-BoldOblique'
        elif is_bold:
            return 'Courier-Bold'
        elif is_italic:
            return 'Courier-Oblique'
        else:
            return 'Courier'
    else:
        # Default Helvetica / Sans-serif family
        if is_bold and is_italic:
            return 'Helvetica-BoldOblique'
        elif is_bold:
            return 'Helvetica-Bold'
        elif is_italic:
            return 'Helvetica-Oblique'
        else:
            return 'helv'


def get_writable_fonts_dir() -> str:
    """
    Returns a guaranteed writable persistent fonts_cache directory for downloading and caching fonts.
    Resilient against read-only root filesystems and systemd ProtectHome sandboxes.
    """
    candidates = [
        os.environ.get('PDFEDITOR_FONTS_CACHE_DIR'),
        os.environ.get('PDFEDITOR_FONTS_DIR'),
        os.path.join(SCRIPT_DIR, 'fonts_cache'),
        os.path.join(TEMP_BASE_DIR, 'fonts_cache'),
        os.path.join(SCRIPT_DIR, 'fonts'),
    ]
    for p in candidates:
        if not p:
            continue
        try:
            os.makedirs(p, exist_ok=True)
            test_f = os.path.join(p, f'.write_test_{os.getpid()}')
            with open(test_f, 'wb') as f:
                f.write(b'1')
            os.remove(test_f)
            return p
        except Exception:
            continue
    return _get_private_runtime_dir('fonts_cache')


_NEGATIVE_FONT_CACHE_TTL_NOT_FOUND = 86400   # 24 hours for unknown/custom font names
_NEGATIVE_FONT_CACHE_TTL_NETWORK = 120       # 2 minutes for offline / transient network failures
_NEGATIVE_FONT_CACHE_MEM = {}
_NEGATIVE_FONT_CACHE_MTIME = 0.0

_GOOGLE_FONT_METRIC_TWINS = {
    'calibri': 'Carlito',
    'aptos': 'Carlito',
    'aptosdisplay': 'Carlito',
    'aptosnarrow': 'Carlito',
    'aptosslab': 'Carlito',
    'cambria': 'Caladea',
    'arial': 'Arimo',
    'helvetica': 'Arimo',
    'helv': 'Arimo',
    'helveticaneue': 'Arimo',
    'timesnewroman': 'Tinos',
    'times': 'Tinos',
    'timesroman': 'Tinos',
    'couriernew': 'Cousine',
    'courier': 'Cousine',
    'cour': 'Cousine',
    'georgia': 'Gelasio',
    'consolas': 'Inconsolata',
    'segoeui': 'Inter',
    'segoe': 'Inter',
    'verdana': 'PT Sans',
    'tahoma': 'Arimo',
    'trebuchetms': 'Fira Sans',
    'trebuchet': 'Fira Sans',
    'garamond': 'EB Garamond',
    'palatino': 'EB Garamond',
    'palatinolinotype': 'EB Garamond',
    'bookantiqua': 'EB Garamond',
    'comicsansms': 'Comic Neue',
    'comicsans': 'Comic Neue',
    'impact': 'Anton',
    'exo2': 'Exo 2',
    'myriadpro': 'Source Sans 3',
    'myriad': 'Source Sans 3',
    'sourcesanspro': 'Source Sans 3',
    'minionpro': 'Source Serif 4',
    'minion': 'Source Serif 4',
    'sourceserifpro': 'Source Serif 4',
    'nirmalaui': 'Noto Sans Devanagari',
    'nirmala': 'Noto Sans Devanagari',
    'mangal': 'Noto Sans Devanagari',
}


def _is_path_in_fonts_cache(full_p: str) -> bool:
    if not full_p:
        return False
    rp = os.path.realpath(full_p)
    for d in (
        get_writable_fonts_dir(),
        os.path.join(SCRIPT_DIR, 'fonts_cache'),
        os.path.join(TEMP_BASE_DIR, 'fonts_cache'),
        os.path.join(SCRIPT_DIR, 'fonts'),
    ):
        if d:
            try:
                rd = os.path.realpath(d)
                if rp.startswith(rd + os.sep):
                    return True
            except Exception:
                pass
    return False


def _normalize_pdf_font_name(raw_font_name: str):
    """
    Cleans a raw PDF font descriptor (e.g. 'ABCDEE+OpenSans-BoldItalic', 'TimesNewRomanPSMT')
    into (display_spaced_family, compact_slug, inferred_bold, inferred_italic, is_resolvable).
    """
    raw = str(raw_font_name or '').strip()
    first = raw.split(',')[0].strip('\'" ')
    if first.lower().startswith('pdf-font-'):
        first = first[9:]
    clean = first.split('+')[-1].strip()
    low_full = clean.lower()

    inf_bold = any(tok in low_full for tok in ('bold', 'semibold', 'demibold', 'extrabold', 'black', 'heavy'))
    inf_italic = any(tok in low_full for tok in ('italic', 'oblique'))

    # Strip trailing PostScript / style suffixes cleanly (preserve 'Times New Roman' & 'Book Antiqua')
    fam = clean
    fam = re.sub(r'[-_,]?(BoldItalic|BoldOblique|SemiBoldItalic|ExtraBoldItalic|MediumItalic|LightItalic|Regular|Bold|Italic|Oblique|SemiBold|DemiBold|ExtraBold|Medium|Light|Thin|Black|Heavy)\b', '', fam, flags=re.IGNORECASE)
    fam = re.sub(r'[-_,](Roman|Book)\b', '', fam, flags=re.IGNORECASE)
    fam = re.sub(r'(PSMT|PS|MT|Std|Pro)$', '', fam)
    fam = fam.replace('-', ' ').replace('_', ' ').replace(',', ' ')
    # Split CamelCase & letter-to-digit boundaries: OpenSans -> Open Sans, Exo2 -> Exo 2, SourceSans3 -> Source Sans 3
    fam = re.sub(r'([a-z])([A-Z])', r'\1 \2', fam)
    fam = re.sub(r'(?<=[A-Z])(?=[A-Z][a-z])', ' ', fam)
    fam = re.sub(r'([A-Za-z])(\d)', r'\1 \2', fam)
    fam = re.sub(r'[^A-Za-z0-9 ]', ' ', fam)
    fam = re.sub(r'\s+', ' ', fam).strip()

    slug = re.sub(r'[^a-z0-9]', '', fam.lower())
    is_generic_id = (len(slug) < 3) or bool(re.fullmatch(r'[a-z]{1,2}\d+', slug)) or bool(re.fullmatch(r'g\d+|f\d+|t\d+|c\d+|tt\d+', slug))
    is_resolvable = (not is_generic_id) and (len(fam) <= 52)
    return fam, slug, inf_bold, inf_italic, is_resolvable


def _neg_cache_file_path() -> str:
    return os.path.join(get_writable_fonts_dir(), '.negative_cache.json')


def _neg_cache_key(slug: str, is_bold: bool, is_italic: bool) -> str:
    return f"{slug.lower()}|{1 if is_bold else 0}|{1 if is_italic else 0}"


def _load_negative_font_cache() -> dict:
    global _NEGATIVE_FONT_CACHE_MEM, _NEGATIVE_FONT_CACHE_MTIME
    path = _neg_cache_file_path()
    now = time.time()
    try:
        if os.path.exists(path):
            st_mtime = os.path.getmtime(path)
            if st_mtime != _NEGATIVE_FONT_CACHE_MTIME:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    _NEGATIVE_FONT_CACHE_MEM = {
                        k: v for k, v in data.items()
                        if isinstance(v, dict) and (now - float(v.get('ts', 0))) < float(v.get('ttl', _NEGATIVE_FONT_CACHE_TTL_NOT_FOUND))
                    }
                    _NEGATIVE_FONT_CACHE_MTIME = st_mtime
    except Exception:
        pass
    return _NEGATIVE_FONT_CACHE_MEM


def _check_negative_font_cache(slug: str, is_bold: bool, is_italic: bool):
    if not slug:
        return None
    with _FONT_DOWNLOAD_LOCK:
        cache = _load_negative_font_cache()
        now = time.time()
        for key in (_neg_cache_key(slug, is_bold, is_italic), _neg_cache_key(slug, False, False)):
            ent = cache.get(key)
            if isinstance(ent, dict):
                ttl = float(ent.get('ttl', _NEGATIVE_FONT_CACHE_TTL_NOT_FOUND))
                if (now - float(ent.get('ts', 0))) < ttl:
                    return ent
    return None


_FONTS_CACHE_MAX_BYTES = int(os.environ.get('PDFEDITOR_FONTS_CACHE_MAX_MB', '2048')) * 1024 * 1024  # 2 GB cap (preserves pre-downloaded local font pack)
_FONTS_CACHE_MAX_FILES = int(os.environ.get('PDFEDITOR_FONTS_CACHE_MAX_FILES', '5000'))               # 5000 cached fonts max


def _enforce_fonts_cache_quota(cache_dir: str, reserve_bytes: int = 0):
    """Enforces disk & file-count caps on fonts_cache/ by LRU-evicting oldest cached font files."""
    if not cache_dir or not os.path.isdir(cache_dir):
        return
    try:
        items = []
        total_sz = 0
        for fn in os.listdir(cache_dir):
            if not fn.lower().endswith(('.ttf', '.otf', '.ttc')):
                continue
            fp = os.path.join(cache_dir, fn)
            if not os.path.isfile(fp):
                continue
            try:
                st = os.stat(fp)
                items.append((st.st_mtime, st.st_size, fp))
                total_sz += st.st_size
            except Exception:
                continue
        if len(items) < _FONTS_CACHE_MAX_FILES and (total_sz + reserve_bytes) <= _FONTS_CACHE_MAX_BYTES:
            return
        # Oldest modified first (LRU eviction)
        items.sort(key=lambda x: x[0])
        while items and (len(items) >= _FONTS_CACHE_MAX_FILES or (total_sz + reserve_bytes) > _FONTS_CACHE_MAX_BYTES):
            _, f_sz, old_fp = items.pop(0)
            try:
                os.remove(old_fp)
                total_sz = max(0, total_sz - f_sz)
            except Exception:
                pass
    except Exception as ex_q:
        log_diagnostic_exception("Enforcing fonts_cache quota", "_enforce_fonts_cache_quota", ex_q)


def _record_negative_font_cache(slug: str, is_bold: bool, is_italic: bool, reason: str, ttl_sec: int = _NEGATIVE_FONT_CACHE_TTL_NOT_FOUND):
    global _NEGATIVE_FONT_CACHE_MEM, _NEGATIVE_FONT_CACHE_MTIME
    if not slug:
        return
    path = _neg_cache_file_path()
    now = time.time()
    key = _neg_cache_key(slug, is_bold, is_italic)
    with _FONT_DOWNLOAD_LOCK:
        cache = _load_negative_font_cache()
        cache[key] = {'ts': round(now, 2), 'ttl': int(ttl_sec), 'reason': str(reason or 'Font unavailable')}
        # Keep negative cache compact (max 1500 entries)
        if len(cache) > 1500:
            items = sorted(cache.items(), key=lambda kv: float(kv[1].get('ts', 0)), reverse=True)[:1200]
            cache = dict(items)
        _NEGATIVE_FONT_CACHE_MEM = cache
        try:
            tmp_p = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
            with open(tmp_p, 'w', encoding='utf-8') as f:
                json.dump(cache, f, indent=1)
            if os.name != 'nt':
                try:
                    os.chmod(tmp_p, 0o640)
                except Exception:
                    pass
            os.replace(tmp_p, path)
            _NEGATIVE_FONT_CACHE_MTIME = os.path.getmtime(path)
        except Exception as ex_nc:
            log_diagnostic_exception("Writing font negative cache", "_record_negative_font_cache", ex_nc)


def _font_class_from_name(raw_name: str) -> str:
    low = str(raw_name or '').lower()
    if any(k in low for k in ('devanagari', 'deva', 'nirmala', 'mangal', 'lohit', 'hindi', 'kokila', 'aparaj', 'utsaah')):
        return 'devanagari'
    if any(k in low for k in ('cour', 'mono', 'consola', 'inconsolata', 'cousine', 'fixed', 'code', 'menlo', 'monaco')):
        return 'mono'
    if any(k in low for k in ('times', 'serif', 'georgia', 'cambria', 'caladea', 'garamond', 'palatino', 'tinos', 'gelasio', 'merriweather', 'playfair', 'lora', 'book', 'antiqua', 'baskerville', 'century', 'minion')):
        if 'sans' not in low:
            return 'serif'
    return 'sans'


def find_nearest_available_font_file(font_name_in: str, is_bold: bool = False, is_italic: bool = False):
    """
    Finds the closest ACTUALLY AVAILABLE TrueType/OpenType font across fonts_cache/ and
    Ubuntu/Windows OS system fonts (whichever matches class, metric twin, and weight/italic closest).
    Returns (full_path, display_name, source_label) or (None, None, None).
    """
    disp_fam, slug, inf_b, inf_i, _ = _normalize_pdf_font_name(font_name_in)
    b = bool(is_bold)
    it = bool(is_italic)
    f_class = _font_class_from_name(font_name_in)

    # Ordered family preference list: exact metric twin first, then closest class peers in cache / Ubuntu apt / Windows
    class_peers = {
        'devanagari': ['notosansdevanagari', 'lohitdevanagari', 'nirmala', 'mangal', 'gargi'],
        'mono': ['cousine', 'liberationmono', 'dejavusansmono', 'inconsolata', 'consola', 'cour', 'couriernew', 'ubuntumono', 'notosansmono'],
        'serif': ['caladea', 'tinos', 'liberationserif', 'gelasio', 'ebgaramond', 'dejavuserif', 'georgia', 'cambria', 'times', 'notoserif'],
        'sans': ['carlito', 'arimo', 'liberationsans', 'calibri', 'arial', 'inter', 'roboto', 'opensans', 'lato', 'dejavusans', 'ubuntu', 'notosans', 'segoeui'],
    }
    preferred = []
    twin = _GOOGLE_FONT_METRIC_TWINS.get(slug)
    if twin:
        preferred.append(re.sub(r'[^a-z0-9]', '', twin.lower()))
    if slug and len(slug) >= 3:
        preferred.append(slug)
    for peer in class_peers.get(f_class, class_peers['sans']):
        if peer not in preferred:
            preferred.append(peer)

    entries = _build_local_font_index()
    best_tuple = None
    best_score = -10**9

    for stem, fn_lower, full_p in entries:
        if not os.path.isfile(full_p):
            continue
        # Find best matching rank in preferred list
        fam_rank = None
        matched_pat = None
        for idx_p, pat in enumerate(preferred):
            if stem == pat or stem.startswith(pat):
                fam_rank = idx_p
                matched_pat = pat
                break
        if fam_rank is None:
            continue

        cand_b, cand_i = _get_font_style_flags(full_p, fn_lower)
        suffix = stem[len(matched_pat):]
        is_weight_var = any(tok in suffix for tok in ('light', 'thin', 'narrow', 'cond', 'semi', 'black', 'heavy', 'ultralight')) or suffix in ('l', 'sl', 'n', 'nb', 'ni', 'nbi', 'k')
        in_cache = _is_path_in_fonts_cache(full_p)

        # Higher score = closer font!
        score = (1000 - fam_rank * 40)
        if cand_b == b and cand_i == it:
            score += 300
        elif cand_b == b:
            score += 120
        elif not b and cand_b:
            score -= 220  # Never prefer bold when regular was requested
        if not is_weight_var:
            score += 35
        if in_cache:
            score += 8  # Slight tie-breaker for fonts_cache when exact quality is equal
        score -= min(20, len(suffix))

        if score > best_score:
            best_score = score
            # Build clean human-readable display name from basename
            base_disp = os.path.splitext(os.path.basename(full_p))[0]
            base_disp = re.sub(r'([a-z])([A-Z])', r'\1 \2', base_disp).replace('_', ' ').strip()
            src_label = 'fonts_cache' if in_cache else 'system'
            best_tuple = (full_p, base_disp, src_label)

    if best_tuple:
        return best_tuple
    return None, None, None


_FONT_FLAGS_CACHE = {}

def _get_font_style_flags(full_p: str, fn_lower: str):
    """Lazily reads genuine bold/italic flags from TrueType/OpenType metadata and caches per path."""
    cached = _FONT_FLAGS_CACHE.get(full_p)
    if cached is not None:
        return cached
    is_b = None
    is_i = None
    try:
        f_meta = pymupdf.Font(fontfile=full_p)
        is_b = bool(f_meta.flags.get('bold', 0))
        is_i = bool(f_meta.flags.get('italic', 0))
    except Exception:
        pass
    if is_b is None:
        is_b = any(tok in fn_lower for tok in ('bold', 'bd.', 'bd_', '-bd', 'heavy', 'black')) or fn_lower.endswith(('bd.ttf', 'bi.ttf', 'z.ttf'))
    if is_i is None:
        is_i = any(tok in fn_lower for tok in ('italic', 'oblique', 'it.', 'it_', '-it')) or fn_lower.endswith(('bi.ttf', 'z.ttf'))
    res = (is_b, is_i)
    _FONT_FLAGS_CACHE[full_p] = res
    return res


_FONT_CACHE_DIR_MTIME = None

def _build_local_font_index():
    """Builds and caches a fast filename-indexed list of local/system TrueType/OpenType font files.
    Auto-invalidates across multi-worker processes whenever fonts_cache/ mtime changes on disk."""
    global _FONT_CACHE_INDEX, _FONT_CACHE_DIR_MTIME
    cache_dir_now = get_writable_fonts_dir()
    try:
        cur_mtime = os.path.getmtime(cache_dir_now) if cache_dir_now and os.path.isdir(cache_dir_now) else None
    except Exception:
        cur_mtime = None
    with _FONT_CACHE_LOCK:
        if _FONT_CACHE_INDEX is not None and cur_mtime == _FONT_CACHE_DIR_MTIME:
            return _FONT_CACHE_INDEX
        search_dirs = [
            get_writable_fonts_dir(),
            os.path.join(SCRIPT_DIR, 'fonts_cache'),
            os.path.join(TEMP_BASE_DIR, 'fonts_cache'),
            os.path.join(SCRIPT_DIR, 'fonts'),
            os.path.join(TEMP_BASE_DIR, 'fonts'),
            _PRIVATE_RUNTIME_DIRS.get('fonts_cache'),
            os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts'),
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Microsoft', 'Windows', 'Fonts'),
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Microsoft', 'FontCache', '4', 'CloudFonts'),
            '/usr/share/fonts',
            '/usr/local/share/fonts',
            os.path.expanduser('~/.fonts'),
            os.path.expanduser('~/.local/share/fonts'),
        ]
        entries = []
        seen_paths = set()
        for s_dir in search_dirs:
            if not s_dir or not os.path.exists(s_dir):
                continue
            for root, _, files in os.walk(s_dir):
                for fn in files:
                    if fn.lower().endswith(('.ttf', '.otf', '.ttc')):
                        full_p = os.path.join(root, fn)
                        if full_p in seen_paths:
                            continue
                        seen_paths.add(full_p)
                        stem = os.path.splitext(fn)[0].lower().replace(' ', '').replace('-', '').replace('_', '')
                        fn_lower = fn.lower()
                        entries.append((stem, fn_lower, full_p))
        _FONT_CACHE_INDEX = entries
        _FONT_CACHE_DIR_MTIME = cur_mtime
        return entries


def find_local_font_file(family_name: str, is_bold: bool = False, is_italic: bool = False) -> str:
    """
    Searches cached local project fonts/ and system font directories by font basename stem
    (never matching directory paths or 1-2 char subset IDs like 'F1'/'TT0').
    """
    clean_fam = str(family_name or '').split('+')[-1].lower().replace(' ', '').replace('-', '').replace('_', '')
    for token in ['regular', 'bolditalic', 'bold', 'italic', 'oblique', 'mt', 'ps']:
        clean_fam = clean_fam.replace(token, '')

    token_aliases = {
        'aptosdisplay': ['aptosdisplay', 'carlito', 'calibri'],
        'aptosnarrow': ['aptosnarrow', 'carlito', 'calibri'],
        'aptosslab': ['aptosslab', 'carlito', 'calibri'],
        'aptos': ['aptos', 'carlito', 'calibri'],
        'carlito': ['carlito', 'calibri'],
        'calibri': ['calibri', 'carlito'],
        'liberationsans': ['liberationsans', 'arial'],
        'liberationserif': ['liberationserif', 'times'],
        'liberationmono': ['liberationmono', 'cour'],
        'arimo': ['arimo', 'arial'],
        'tinos': ['tinos', 'times'],
        'cousine': ['cousine', 'cour'],
        'roboto': ['roboto'],
        'opensans': ['opensans'],
        'lato': ['lato'],
        'montserrat': ['montserrat'],
        'arial': ['arial', 'arimo', 'liberationsans', 'nimbussans', 'texgyreheros', 'carlito'],
        'times': ['times', 'tinos', 'liberationserif', 'nimbusroman', 'texgyretermes'],
        'segoe': ['segoeui', 'selawik', 'segoe', 'inter', 'carlito'],
        'selawik': ['selawik', 'segoeui', 'inter'],
        'cascadia': ['cascadiacode', 'cascadiamono', 'consola', 'cousine'],
        'georgia': ['georgia', 'gelasio', 'tinos', 'liberationserif'],
        'verdana': ['verdana', 'dejavusans', 'ptsans', 'arimo'],
        'tahoma': ['tahoma', 'arimo', 'dejavusans', 'arial', 'liberationsans'],
        'trebuchet': ['trebuc', 'trebuchet', 'firasans', 'arimo', 'arial'],
        'consola': ['consola', 'inconsolata', 'cascadiamono', 'cousine', 'cour'],
        'cambria': ['cambria', 'caladea', 'liberationserif', 'times'],
        'courier': ['cour', 'cousine', 'liberationmono', 'nimbusmonops', 'texgyrecursor', 'courier'],
        'cour': ['cour', 'cousine', 'liberationmono'],
        'palatino': ['pala', 'palatino', 'texgyrepagella', 'p052', 'ebgaramond', 'times'],
        'bookantiqua': ['bookantiqua', 'texgyrepagella', 'p052', 'ebgaramond', 'tinos'],
        'bookman': ['bookman', 'texgyrebonum', 'urwbookman', 'tinos'],
        'avantgarde': ['avantgarde', 'texgyreadventor', 'urwgothic', 'arimo'],
        'century': ['century', 'texgyreschola', 'c059', 'tinos'],
        'garamond': ['gara', 'ebgaramond', 'garamond', 'cormorantgaramond', 'times'],
        'comic': ['comic', 'comicneue', 'arial'],
        'inter': ['inter', 'selawik', 'segoeui', 'arial', 'liberationsans'],
        'helvetica': ['arimo', 'liberationsans', 'texgyreheros', 'nimbussans', 'arial', 'carlito'],
        'helv': ['arimo', 'liberationsans', 'texgyreheros', 'nimbussans', 'arial', 'carlito'],
        # Adobe Open-Source Source family + Myriad / Minion metric counterparts
        'myriad': ['myriad', 'sourcesans3', 'sourcesanspro', 'sourcesans', 'arimo'],
        'minion': ['minion', 'sourceserif4', 'sourceserifpro', 'sourceserif', 'tinos'],
        'sourcesans': ['sourcesans3', 'sourcesanspro', 'sourcesans'],
        'sourceserif': ['sourceserif4', 'sourceserifpro', 'sourceserif'],
        'sourcecode': ['sourcecodepro', 'sourcecode', 'cascadiacode', 'jetbrainsmono'],
        # IBM Plex open-source family
        'ibmplexsans': ['ibmplexsans'],
        'ibmplexserif': ['ibmplexserif'],
        'ibmplexmono': ['ibmplexmono'],
        # Google Fonts with digit suffixes
        'exo2': ['exo2'],
        # LaTeX / TeX / Academic Computer Modern & Math symbol fonts (Ubuntu fonts-cmu, fonts-lmodern, fonts-stix)
        'cmsy': ['cmunrm', 'stixtwomath', 'stix', 'lmroman', 'standardsymbols', 'dejavusans'],
        'cmmi': ['cmunti', 'cmunrm', 'stixtwomath', 'lmroman', 'dejavuserif'],
        'cmex': ['cmunrm', 'stixtwomath', 'lmroman', 'dejavusans'],
        'cmr': ['cmunrm', 'lmroman', 'stixtwotext', 'tinos', 'liberationserif'],
        'cmbx': ['cmunbx', 'cmunrm', 'lmroman', 'tinos'],
        'cmti': ['cmunti', 'cmunrm', 'lmroman', 'tinos'],
        'cmss': ['cmunss', 'lmsans', 'arimo', 'liberationsans'],
        'cmtt': ['cmuntt', 'lmmono', 'cousine', 'liberationmono'],
        'stix': ['stixtwotext', 'stixtwomath', 'stix', 'tinos'],
        'symbol': ['standardsymbols', 'stixtwomath', 'cmunrm', 'dejavusans'],
        'dingbats': ['d050000l', 'dingbats', 'dejavusans'],
        # Hindi / Devanagari font families (Ubuntu fonts-noto-core / fonts-lohit-deva + Windows Nirmala/Mangal)
        'notosansdevanagari': ['notosansdevanagari', 'lohitdevanagari', 'nirmala', 'mangal', 'gargi'],
        'notoserifdevanagari': ['notoserifdevanagari', 'notosansdevanagari', 'lohitdevanagari', 'nirmala', 'mangal'],
        'lohitdevanagari': ['lohitdevanagari', 'notosansdevanagari', 'nirmala', 'mangal'],
        'nirmala': ['nirmala', 'notosansdevanagari', 'lohitdevanagari', 'mangal'],
        'mangal': ['mangal', 'nirmala', 'notosansdevanagari', 'lohitdevanagari'],
        'kokila': ['kokila', 'nirmala', 'notosansdevanagari', 'lohitdevanagari'],
        'aparajita': ['aparaj', 'nirmala', 'notosansdevanagari', 'lohitdevanagari'],
        'utsaah': ['utsaah', 'nirmala', 'notosansdevanagari', 'lohitdevanagari'],
        'devanagari': ['notosansdevanagari', 'lohitdevanagari', 'nirmala', 'mangal', 'gargi'],
        'hindi': ['notosansdevanagari', 'lohitdevanagari', 'nirmala', 'mangal', 'gargi'],
    }

    target_patterns = []
    for k, vals in token_aliases.items():
        if k in clean_fam:
            target_patterns = vals
            break
    if not target_patterns:
        # Reject short generic PDF subset names (e.g. 'f1', 'tt0', 'c0', 't1') to prevent hijacking arbitrary system fonts
        if len(clean_fam) < 3 or re.fullmatch(r'[a-z]{1,2}\d+', clean_fam):
            return None
        target_patterns = [clean_fam[:12]]

    entries = _build_local_font_index()
    best_fallback = None
    best_fallback_score = -1

    # Pass 1: Strict exact Bold + Italic match across primary & alias patterns (lazily inspects font metadata)
    for pat_idx, pat in enumerate(target_patterns):
        exact_candidates = []
        for stem, fn_lower, full_p in entries:
            if stem == pat or stem.startswith(pat):
                is_b, is_i = _get_font_style_flags(full_p, fn_lower)
                # Prefer canonical regular face over Light/Thin/Semilight/Narrow/Condensed/Black variants
                suffix = stem[len(pat):]
                is_weight_variant = any(tok in suffix for tok in ('light', 'thin', 'narrow', 'cond', 'semi', 'black', 'heavy', 'ultralight')) or suffix in ('l', 'sl', 'n', 'nb', 'ni', 'nbi', 'k')
                if is_b == is_bold and is_i == is_italic:
                    rank = (0 if not is_weight_variant else 1, len(suffix), full_p)
                    exact_candidates.append((rank, full_p))
                elif not is_italic and is_b == is_bold:
                    # Never silently substitute a bold font when regular (non-bold) text was requested!
                    score = 10 + (5 if not is_weight_variant else 0) - pat_idx
                    if score > best_fallback_score:
                        best_fallback_score = score
                        best_fallback = full_p
        if exact_candidates:
            exact_candidates.sort(key=lambda x: x[0])
            return exact_candidates[0][1]

    # Pass 2: If italic was requested and no exact family/alias italic existed, return None so
    # resolve_document_font falls back cleanly to standard italic PostScript font (Helvetica-Oblique / Times-Italic)
    if is_italic:
        return None
    return best_fallback


def download_font_with_status(family_name: str, is_bold: bool = False, is_italic: bool = False, target_dir: str = None) -> dict:
    """
    Safely downloads TrueType/OpenType font binary from Google Fonts CSS2 API (exact family,
    CamelCase-expanded name, or metric-compatible Google Fonts twin) into persistent fonts_cache/.
    Enforces strict filename sanitization, URL allowlisting, persistent negative-caching of
    unknown/custom fonts, thread/atomic-write safety, and detailed failure reporting.
    """
    disp_fam, slug, inf_b, inf_i, is_resolvable = _normalize_pdf_font_name(family_name)
    b = bool(is_bold)
    it = bool(is_italic)

    if target_dir is None:
        target_dir = get_writable_fonts_dir()
    else:
        try:
            os.makedirs(target_dir, exist_ok=True)
        except Exception:
            target_dir = get_writable_fonts_dir()

    if not is_resolvable or not slug:
        return {
            'path': None,
            'status': 'failed',
            'downloaded': False,
            'isTwin': False,
            'resolvedFamily': disp_fam or str(family_name or ''),
            'reason': 'Embedded subset font ID cannot be resolved from online font library',
        }

    # Check persistent negative cache first so unknown/custom fonts never stall repeated opens
    neg_hit = _check_negative_font_cache(slug, b, it)
    if neg_hit is not None:
        return {
            'path': None,
            'status': 'negative_cached',
            'downloaded': False,
            'isTwin': False,
            'resolvedFamily': disp_fam,
            'reason': neg_hit.get('reason') or 'Previously unavailable in online font library',
        }

    if b and it:
        variant, weight, italic = "BoldItalic", 700, 1
    elif b:
        variant, weight, italic = "Bold", 700, 0
    elif it:
        variant, weight, italic = "Italic", 400, 1
    else:
        variant, weight, italic = "Regular", 400, 0

    # Build ordered list of (query_family_title, is_twin) candidates
    candidates = []
    seen_c = set()
    def _add_cand(name_str, is_twin_flag):
        if not name_str:
            return
        cleaned = re.sub(r'[^A-Za-z0-9 ]', ' ', str(name_str)).strip()
        cleaned = re.sub(r'\s+', ' ', cleaned)
        k = cleaned.lower()
        if len(k) >= 3 and k not in seen_c:
            seen_c.add(k)
            candidates.append((cleaned, is_twin_flag))

    _add_cand(disp_fam, False)
    twin_name = _GOOGLE_FONT_METRIC_TWINS.get(slug)
    if twin_name:
        _add_cand(twin_name, True)

    import urllib.request
    import urllib.error
    from urllib.parse import quote

    def _valid_sfnt(buf_bytes: bytes) -> bool:
        return bool(buf_bytes and len(buf_bytes) > 1000 and buf_bytes[:4] in (b'\x00\x01\x00\x00', b'true', b'OTTO'))

    def _atomic_write_font(dest_p: str, data_bytes: bytes):
        with _FONT_DOWNLOAD_LOCK:
            _enforce_fonts_cache_quota(os.path.dirname(dest_p), reserve_bytes=len(data_bytes))
            tmp_path = f"{dest_p}.{uuid.uuid4().hex[:8]}.tmp"
            with open(tmp_path, "wb") as f_out:
                f_out.write(data_bytes)
            if os.name != 'nt':
                try:
                    os.chmod(tmp_path, 0o640)
                except Exception:
                    pass
            os.replace(tmp_path, dest_p)
        global _FONT_CACHE_INDEX
        with _FONT_CACHE_LOCK:
            _FONT_CACHE_INDEX = None

    saw_network_err = False
    last_reason = 'Not found in online font library'
    real_target_dir = os.path.realpath(target_dir)

    for cand_title, is_twin in candidates:
        compact_name = re.sub(r'[^A-Za-z0-9]', '', cand_title.title())
        if len(compact_name) < 3:
            continue
        dest_filename = f"{compact_name}-{variant}.ttf"
        dest_path = os.path.realpath(os.path.join(real_target_dir, dest_filename))
        if not dest_path.startswith(real_target_dir + os.sep):
            continue

        # Fast hit if this exact file (or twin) is already sitting in fonts_cache/
        if os.path.exists(dest_path) and os.path.getsize(dest_path) > 1000:
            try:
                with open(dest_path, "rb") as f_chk:
                    if f_chk.read(4) in (b'\x00\x01\x00\x00', b'true', b'OTTO'):
                        return {
                            'path': dest_path,
                            'status': 'cached',
                            'downloaded': False,
                            'isTwin': is_twin,
                            'resolvedFamily': cand_title,
                            'reason': '',
                        }
            except Exception as ex_sig:
                log_diagnostic_exception("Checking cached font header", "download_font_with_status", ex_sig)

        # Query Google Fonts CSS2 API (exact weight/italic first, then base family fallback for single-weight fonts)
        fam_query = quote(cand_title).replace('%20', '+')
        css_urls = [
            f"https://fonts.googleapis.com/css2?family={fam_query}:ital,wght@{italic},{weight}&display=swap",
        ]
        if italic == 0 and weight == 400:
            css_urls.append(f"https://fonts.googleapis.com/css2?family={fam_query}&display=swap")
        elif weight == 700 and italic == 0:
            css_urls.append(f"https://fonts.googleapis.com/css2?family={fam_query}:wght@700&display=swap")

        for css_url in css_urls:
            try:
                req = urllib.request.Request(css_url, headers={'User-Agent': 'Mozilla/5.0 (Linux; U; Android 2.2) AppleWebKit/533.1'})
                with urllib.request.urlopen(req, timeout=3.5) as resp:
                    css = resp.read().decode('utf-8', errors='ignore')
                matches = re.findall(r'url\((https://fonts\.gstatic\.com/[^)]+)\)', css)
                if matches:
                    font_url = matches[0]
                    req_f = urllib.request.Request(font_url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req_f, timeout=4.5) as f_resp:
                        data = f_resp.read(10 * 1024 * 1024)
                    if _valid_sfnt(data):
                        _atomic_write_font(dest_path, data)
                        write_to_log_file(
                            server_logs,
                            f"Downloaded font into fonts_cache: {cand_title} ({variant}) {'[metric twin for ' + disp_fam + ']' if is_twin else ''} <- {font_url} -> {dest_filename}",
                            level="INFO",
                            action="FONT_DOWNLOAD"
                        )
                        return {
                            'path': dest_path,
                            'status': 'downloaded_twin' if is_twin else 'downloaded',
                            'downloaded': True,
                            'isTwin': is_twin,
                            'resolvedFamily': cand_title,
                            'reason': '',
                        }
            except urllib.error.HTTPError as he:
                if he.code in (400, 404):
                    last_reason = f"Font '{disp_fam}' not found in Google Fonts library"
                else:
                    saw_network_err = True
                    last_reason = f"Online font library returned HTTP {he.code}"
            except Exception as ex_gf:
                saw_network_err = True
                last_reason = "Online font library unreachable (offline or network timeout)"
                log_diagnostic_exception("Google Fonts download attempt", "download_font_with_status", ex_gf)
                break  # Avoid stalling on second URL if offline/DNS failed

    # Record in persistent negative cache (24h for not-found, 2min for transient network failure)
    ttl = _NEGATIVE_FONT_CACHE_TTL_NETWORK if saw_network_err else _NEGATIVE_FONT_CACHE_TTL_NOT_FOUND
    _record_negative_font_cache(slug, b, it, last_reason, ttl_sec=ttl)
    write_to_log_file(
        server_logs,
        f"Font download unavailable for '{disp_fam}' ({variant}): {last_reason} (negative-cached {ttl}s)",
        level="WARN",
        action="FONT_FALLBACK"
    )
    return {
        'path': None,
        'status': 'failed',
        'downloaded': False,
        'isTwin': False,
        'resolvedFamily': disp_fam,
        'reason': last_reason,
    }


def download_font_silently(family_name: str, is_bold: bool = False, is_italic: bool = False, target_dir: str = None) -> str:
    """
    Backwards-compatible wrapper returning the cached/downloaded font path or None.
    """
    try:
        res = download_font_with_status(family_name, is_bold, is_italic, target_dir=target_dir)
        return res.get('path')
    except Exception as ex_top:
        log_diagnostic_exception("download_font_silently top-level error", "download_font_silently", ex_top)
        return None


def get_nearest_font(font_name_in: str, size_in, is_bold: bool = False, is_italic: bool = False) -> dict:
    """
    Resolves the closest ACTUALLY AVAILABLE substitute font across fonts_cache/ and
    Ubuntu/Windows OS system fonts, falling back to Base-14 only if none exist.
    """
    disp_fam, slug, inf_b, inf_i, _ = _normalize_pdf_font_name(font_name_in)
    b = bool(is_bold or inf_b)
    it = bool(is_italic or inf_i)

    fb_path, fb_disp, fb_src = find_nearest_available_font_file(font_name_in, b, it)
    fallback_url = None
    if fb_path and os.path.isfile(fb_path):
        rel_fn = os.path.basename(fb_path)
        with _SERVABLE_FONT_LOCK:
            _SERVABLE_FONT_MAP[rel_fn.lower()] = fb_path
        fallback_url = f"/fonts/{rel_fn}"
        nearest_font_display = fb_disp
        fallback_source = fb_src
    else:
        f_class = _font_class_from_name(font_name_in)
        nearest_fam = 'Courier New' if f_class == 'mono' else ('Times New Roman' if f_class == 'serif' else 'Helvetica')
        variant = "BoldItalic" if (b and it) else ("Bold" if b else ("Italic" if it else ""))
        nearest_font_display = f"{nearest_fam}-{variant}" if variant else nearest_fam
        fallback_source = 'base14'

    try:
        sz_val = float(size_in)
        sz_str = f"{int(sz_val)}pt" if sz_val.is_integer() else f"{round(sz_val, 1)}pt"
    except Exception:
        sz_str = f"{size_in}pt" if str(size_in).isdigit() else str(size_in or "12pt")

    font_type_display = disp_fam or str(font_name_in or 'Helvetica').split('+')[-1]
    if _is_synthetic_pdf_font_name(font_type_display) or _is_synthetic_pdf_font_name(font_name_in):
        font_type_display = "Embedded PDF Font"
    src_note = " (from server fonts_cache)" if fallback_source == 'fonts_cache' else (" (from system fonts)" if fallback_source == 'system' else "")
    return {
        "fontType": font_type_display,
        "size": sz_str,
        "nearestFont": nearest_font_display,
        "nearestSize": sz_str,
        "fallbackSource": fallback_source,
        "fallbackFontUrl": fallback_url,
        "message": f"The font type needed is {font_type_display}, {sz_str} and is not available to use. Nearest available font is {nearest_font_display}{src_note}, {sz_str} — do you want to use it?"
    }


def handle_check_font(font_req: str, size_req, is_bold: bool, is_italic: bool) -> dict:
    """
    API handler for /api/check-font:
    1. Checks if font exists locally (fonts_cache/ or system directories).
    2. If not (and not negative-cached), attempts download from online font library into fonts_cache/.
    3. If available or downloaded, returns available=True with fontUrl.
    4. If not available and download fails, returns available=False with closest available cache/system fallback.
    """
    # Defensive guard: never look up or prompt synthetic PDF slot IDs like 'F 2', 'F12', 'CIDFont+F2'
    if _is_synthetic_pdf_font_name(font_req):
        fb_path, fb_disp, fb_src = find_nearest_available_font_file("Arial", bool(is_bold), bool(is_italic))
        if fb_path and os.path.isfile(fb_path):
            rel_fn = os.path.basename(fb_path)
            with _SERVABLE_FONT_LOCK:
                _SERVABLE_FONT_MAP[rel_fn.lower()] = fb_path
            return {
                "success": True,
                "available": True,
                "fontName": fb_disp or "Arial",
                "fontFamily": (fb_disp or "Arial").split('-')[0],
                "fontFile": rel_fn,
                "fontUrl": f"/fonts/{rel_fn}",
                "source": "fonts_cache" if _is_path_in_fonts_cache(fb_path) else "system",
                "size": size_req,
                "downloaded": False,
            }

    disp_fam, slug, inf_b, inf_i, _ = _normalize_pdf_font_name(font_req)
    raw_name = str(font_req or 'helv').strip()
    clean_name = raw_name.split(',')[0].strip('\'" ').split('+')[-1]
    clean_family = disp_fam or clean_name

    # Respect explicit boolean is_bold / is_italic flags strictly (never re-force bold from font name when is_bold=False!)
    b = bool(is_bold)
    it = bool(is_italic)

    font_path = find_local_font_file(clean_family, b, it)
    was_downloaded = False
    dl_reason = ''

    if not font_path:
        try:
            dl_res = download_font_with_status(clean_family, b, it)
            font_path = dl_res.get('path')
            was_downloaded = bool(dl_res.get('downloaded', False))
            dl_reason = dl_res.get('reason', '')
        except Exception as ex_dl:
            log_diagnostic_exception("Font download in handle_check_font", "handle_check_font", ex_dl)
            font_path = None
            dl_reason = 'Font download failed'

    if font_path and os.path.exists(font_path):
        rel_fn = os.path.basename(font_path)
        with _SERVABLE_FONT_LOCK:
            _SERVABLE_FONT_MAP[rel_fn.lower()] = font_path
        return {
            "success": True,
            "available": True,
            "fontName": clean_name,
            "fontFamily": clean_family,
            "fontFile": rel_fn,
            "fontUrl": f"/fonts/{rel_fn}",
            "source": "fonts_cache" if _is_path_in_fonts_cache(font_path) else "system",
            "size": size_req,
            "downloaded": was_downloaded
        }
    else:
        nearest_info = get_nearest_font(clean_name, size_req, b, it)
        return {
            "success": True,
            "available": False,
            "fontType": nearest_info["fontType"],
            "size": nearest_info["size"],
            "nearestFont": nearest_info["nearestFont"],
            "nearestSize": nearest_info["nearestSize"],
            "fallbackSource": nearest_info.get("fallbackSource"),
            "fallbackFontUrl": nearest_info.get("fallbackFontUrl"),
            "reason": dl_reason,
            "message": nearest_info["message"]
        }


def _is_indic_text(text_val: str) -> bool:
    """Returns True if string contains Devanagari or other complex Indic script characters."""
    return bool(text_val and re.search(r'[\u0900-\u0D7F]', text_val))


def _is_devanagari_font_path(font_path: str) -> bool:
    if not font_path:
        return False
    low = os.path.basename(font_path).lower()
    return any(tok in low for tok in ('devanagari', 'deva', 'nirmala', 'mangal', 'lohit-deva', 'gargi', 'nakula', 'sahadeva', 'kokila', 'aparaj', 'utsaah'))


def find_devanagari_font_file(is_bold: bool = False) -> str:
    """Finds the best local/system Devanagari TrueType/OpenType font across Ubuntu and Windows."""
    for fam in ('NotoSansDevanagari', 'LohitDevanagari', 'Nirmala', 'Mangal', 'Devanagari'):
        p = find_local_font_file(fam, is_bold=is_bold, is_italic=False)
        if p and os.path.exists(p):
            return p
    if is_bold:
        for fam in ('NotoSansDevanagari', 'LohitDevanagari', 'Nirmala', 'Mangal', 'Devanagari'):
            p = find_local_font_file(fam, is_bold=False, is_italic=False)
            if p and os.path.exists(p):
                return p
    for direct in (
        '/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf' if is_bold else '/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf',
        '/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf',
        '/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf',
        os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts', 'Nirmala.ttc'),
        os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts', 'mangal.ttf'),
    ):
        if direct and os.path.isfile(direct):
            return direct
    return None


def resolve_document_font(doc, page, font_name_in: str, is_bold: bool, is_italic: bool, embed_on_page: bool = True):
    """
    Resolves the font for inserting text:
    1. Check local project fonts/ cache and system fonts (Windows / Linux cross-platform).
    2. If not found, attempt silent download from the internet (Google Fonts / GitHub).
    3. If matched/downloaded, return (alias, font_obj, chosen_font_path).
       CRITICAL: When embed_on_page=False (planning phase BEFORE redactions/reflow), do NOT call
       page.insert_font() yet — PyMuPDF's apply_redactions() strips unused fonts from /Resources /Font,
       which would otherwise leave raw 2-byte glyph IDs (gibberish) on subsequent insert_text() calls!
    4. Otherwise, fall back to standard PostScript base 14 fonts (Helvetica, Times, Courier).
       Return (f_ps, None, None).
    """
    raw_name = str(font_name_in or 'helv').strip()
    first_token = raw_name.split(',')[0].strip('\'" ')
    if first_token.lower().startswith('pdf-font-'):
        first_token = first_token[9:]
    clean_name = first_token.split('+')[-1]

    # Respect explicit boolean is_bold / is_italic flags strictly (never re-force bold from font name when is_bold=False!)
    b = bool(is_bold)
    it = bool(is_italic)

    clean_family = clean_name
    for token in ['-Regular', '-BoldItalic', '-Bold', '-Italic', '-Oblique', ',Bold', ',Italic', 'Regular', 'BoldItalic', 'Bold', 'Italic', 'Oblique']:
        clean_family = clean_family.replace(token, '')
    clean_family = clean_family.replace('-', ' ').replace('_', ' ').strip()
    if not clean_family:
        clean_family = clean_name

    chosen_font_path = find_local_font_file(clean_family, b, it)
    if not chosen_font_path:
        try:
            chosen_font_path = download_font_silently(clean_family, b, it)
        except Exception as ex_dl:
            log_diagnostic_exception("Silent font download in resolve_document_font", "resolve_document_font", ex_dl)
            chosen_font_path = None

    if not chosen_font_path:
        # Closest available fallback across fonts_cache/ and Ubuntu/Windows system fonts before Base-14
        fb_path, _, _ = find_nearest_available_font_file(raw_name, b, it)
        if fb_path and os.path.exists(fb_path):
            chosen_font_path = fb_path

    if chosen_font_path and os.path.exists(chosen_font_path):
        # Collision-free font alias using hash of full family + path
        fam_hash = hashlib.md5(f"{clean_family.lower()}:{os.path.basename(chosen_font_path).lower()}".encode('utf-8')).hexdigest()[:10]
        alias = f'f_{fam_hash}_{1 if b else 0}_{1 if it else 0}'
        try:
            f_obj = pymupdf.Font(fontfile=chosen_font_path)
            if embed_on_page and page is not None:
                # set_simple=False embeds as CID/Identity-H font preserving full Unicode (€, ₹, —, “”, Hindi/CJK/Arabic)
                page.insert_font(fontname=alias, fontfile=chosen_font_path, set_simple=False)
            return alias, f_obj, chosen_font_path
        except Exception as ex_ins1:
            log_diagnostic_exception("Inserting CID Unicode font", "resolve_document_font", ex_ins1)
            try:
                f_obj = pymupdf.Font(fontfile=chosen_font_path)
                if embed_on_page and page is not None:
                    page.insert_font(fontname=alias, fontfile=chosen_font_path)
                return alias, f_obj, chosen_font_path
            except Exception as ex_ins2:
                log_diagnostic_exception("Inserting font fallback", "resolve_document_font", ex_ins2)

    # Standard PDF 14 base fonts fallback
    f_ps = resolve_standard_postscript_font(first_token, is_bold, is_italic)
    return f_ps, None, None


def parse_color(val):
    """
    Safely parses color values from frontend or PyMuPDF (int RGB, hex #RRGGBB, #RGB, rgb(...), rgba(...), [r,g,b] tuple/list).
    Preserves exact light, grey, dark, or accent colors instead of defaulting to black.
    """
    if val is None or val == '':
        return (0.0, 0.0, 0.0)
    if isinstance(val, int):
        r = ((val >> 16) & 0xFF) / 255.0
        g = ((val >> 8) & 0xFF) / 255.0
        b = (val & 0xFF) / 255.0
        return (r, g, b)
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        if any(float(c) > 1.0 for c in val[:3]):
            return tuple(max(0.0, min(1.0, float(c) / 255.0)) for c in val[:3])
        return tuple(max(0.0, min(1.0, float(c))) for c in val[:3])
    s = str(val).strip()
    if s.isdigit():
        if len(s) != 6:
            v = int(s)
            return (((v >> 16) & 0xFF) / 255.0, ((v >> 8) & 0xFF) / 255.0, (v & 0xFF) / 255.0)
    m = re.match(r'rgba?\s*\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)', s, re.I)
    if m:
        return tuple(max(0.0, min(1.0, float(m.group(i)) / 255.0)) for i in (1, 2, 3))
    s = s.lstrip('#')
    if len(s) == 3:
        s = ''.join([c * 2 for c in s])
    if len(s) >= 6:
        try:
            return tuple(int(s[i:i+2], 16) / 255.0 for i in (0, 2, 4))
        except ValueError as ex_hex:
            log_diagnostic_exception("Parsing hex color value", "parse_color", ex_hex)
    NAMED_COLORS = {
        'black': (0.0, 0.0, 0.0),
        'white': (1.0, 1.0, 1.0),
        'gray': (0.502, 0.502, 0.502),
        'grey': (0.502, 0.502, 0.502),
        'lightgray': (0.827, 0.827, 0.827),
        'lightgrey': (0.827, 0.827, 0.827),
        'darkgray': (0.663, 0.663, 0.663),
        'darkgrey': (0.663, 0.663, 0.663),
        'red': (1.0, 0.0, 0.0),
        'blue': (0.0, 0.0, 1.0),
        'green': (0.0, 0.502, 0.0),
    }
    if s.lower() in NAMED_COLORS:
        return NAMED_COLORS[s.lower()]
    return (0.0, 0.0, 0.0)


def surgical_update_page_text_spans(doc, updates, reflow_stats_out=None):
    """
    Surgically updates text spans on document pages using PyMuPDF:
    1. Exact rawdict character-level sub-span bbox refinement (when charStart/charEnd provided) prevents
       clipping adjacent letters or leaving ghost slivers.
    2. Localized transparent redaction removes ONLY text glyphs (never background images/graphics).
    3. Inserts new text at exact baseline origin using matching font, size, color, and margin wrapping.
    4. Only triggers downward content reflow when text truly wraps to extra lines or grows taller,
       while preserving 100% of full-page covers, letterheads, header logos, and footers.
    """
    if not updates or not isinstance(updates, list):
        return 0
    if reflow_stats_out is None:
        reflow_stats_out = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0}
    modified_count = 0
    by_page = {}
    for u in updates:
        p_idx = int(u.get('pageIndex', 0))
        by_page.setdefault(p_idx, []).append(u)

    for p_idx, page_updates in by_page.items():
        if p_idx < 0 or p_idx >= len(doc):
            continue
        page = doc[p_idx]

        # Snapshot natural page text margins & table cells BEFORE redactions so long wrapped edits
        # follow the document's true left/right margins and never spill into right comment gutters!
        page_body_left_x = None
        page_body_right_x = None
        page_line_metrics = []
        page_cell_rects = []
        try:
            _pr = page.rect
            _eff_right = float(_pr.x1)
            # Detect right-side comment gutter (pages widened past standard A4/Letter for margin comments)
            try:
                _drws = page.get_drawings() or []
                _h_lines = []
                _v_lines = []
                for _dr in _drws:
                    _rc = _dr.get('rect')
                    if not _rc:
                        continue
                    # Only treat STROKED lines/borders (color is not None) as table grid walls!
                    # Borderless shaded callout/NOTE background fills (color=None) are NOT fixed table cells.
                    if _dr.get('color') is None:
                        continue
                    if _rc.width >= 18 and _rc.height >= 10:
                        # Collect stroked rectangle edges as horizontal & vertical grid lines (handles outer table borders!)
                        if _rc.width >= 40 and _rc.height >= 16 and _rc.width < _pr.width * 0.96 and _rc.height < _pr.height * 0.92:
                            _h_lines.append((float(_rc.y0), float(_rc.x0), float(_rc.x1)))
                            _h_lines.append((float(_rc.y1), float(_rc.x0), float(_rc.x1)))
                            _v_lines.append((float(_rc.x0), float(_rc.y0), float(_rc.y1)))
                            _v_lines.append((float(_rc.x1), float(_rc.y0), float(_rc.y1)))
                    elif _rc.width >= 30 and _rc.height <= 2.5:
                        _h_lines.append((0.5 * (float(_rc.y0) + float(_rc.y1)), float(_rc.x0), float(_rc.x1)))
                    elif _rc.height >= 16 and _rc.width <= 2.5:
                        _v_lines.append((0.5 * (float(_rc.x0) + float(_rc.x1)), float(_rc.y0), float(_rc.y1)))

                # PyMuPDF native table cell detection — ONLY genuine multi-column tables with >=2 substantial
                # side-by-side cells (width>=18pt, height>=12pt, distinct X columns >=2) backed by actual stroked
                # lines! Eliminates borderless gray NOTE/callout boxes that find_tables() otherwise mistakes for tables.
                if hasattr(page, 'find_tables') and (len(_h_lines) >= 2 or len(_v_lines) >= 2):
                    try:
                        _tf = page.find_tables()
                        for _tb in (getattr(_tf, 'tables', None) or []):
                            _tb_cells = getattr(_tb, 'cells', None) or []
                            _real_cells = []
                            for _cb in _tb_cells:
                                if _cb and len(_cb) == 4:
                                    _cr = pymupdf.Rect(_cb)
                                    if _cr.width >= 18.0 and _cr.height >= 12.0:
                                        _real_cells.append(_cr)
                            # Require >=2 distinct columns of substantial cells (not stacked 1-column callout boxes!)
                            _col_xs = []
                            for _rc_x in sorted(_c.x0 for _c in _real_cells):
                                if not _col_xs or abs(_rc_x - _col_xs[-1]) >= 15.0:
                                    _col_xs.append(_rc_x)
                            if len(_real_cells) >= 2 and len(_col_xs) >= 2:
                                page_cell_rects.extend(_real_cells)
                    except Exception:
                        pass

                # Grid-line intersection reconstruction — require >=2 substantial (>=18x12pt) cells
                # so single-box callouts/borders with thin decorative accent bars are never treated as tables!
                if len(_h_lines) >= 2 and len(_v_lines) >= 2:
                    def _cluster_coords(vals, tol=2.5):
                        sv = sorted(vals)
                        out = [sv[0]]
                        for v in sv[1:]:
                            if abs(v - out[-1]) > tol:
                                out.append(v)
                        return out
                    _xs = _cluster_coords([v[0] for v in _v_lines])
                    _ys = _cluster_coords([h[0] for h in _h_lines])
                    if (len(_xs) >= 3 or len(_ys) >= 3) and len(_xs) <= 24 and len(_ys) <= 60:
                        _grid_cells = []
                        for _yi in range(len(_ys) - 1):
                            _cy0, _cy1 = _ys[_yi], _ys[_yi + 1]
                            if (_cy1 - _cy0) < 12.0:
                                continue
                            for _xi in range(len(_xs) - 1):
                                _cx0, _cx1 = _xs[_xi], _xs[_xi + 1]
                                if (_cx1 - _cx0) < 18.0:
                                    continue
                                # Verify all 4 walls exist along this cell boundary
                                _has_top = any(abs(hy - _cy0) <= 2.5 and hx0 <= _cx0 + 3.0 and hx1 >= _cx1 - 3.0 for hy, hx0, hx1 in _h_lines)
                                _has_bot = any(abs(hy - _cy1) <= 2.5 and hx0 <= _cx0 + 3.0 and hx1 >= _cx1 - 3.0 for hy, hx0, hx1 in _h_lines)
                                _has_lft = any(abs(vx - _cx0) <= 2.5 and vy0 <= _cy0 + 3.0 and vy1 >= _cy1 - 3.0 for vx, vy0, vy1 in _v_lines)
                                _has_rgt = any(abs(vx - _cx1) <= 2.5 and vy0 <= _cy0 + 3.0 and vy1 >= _cy1 - 3.0 for vx, vy0, vy1 in _v_lines)
                                if _has_top and _has_bot and _has_lft and _has_rgt:
                                    _grid_cells.append(pymupdf.Rect(_cx0, _cy0, _cx1, _cy1))
                        if len(_grid_cells) >= 2:
                            page_cell_rects.extend(_grid_cells)
                # If page has wide right margin (>650pt) and comment-gutter text/box on far right, cap effective width
                if _pr.width > 660.0:
                    _cand_r = []
                    for _blk in (page.get_text("dict") or {}).get("blocks", []):
                        if _blk.get("type") == 0:
                            for _ln in _blk.get("lines", []):
                                _lb = _ln.get("bbox")
                                if _lb and _lb[0] < 540.0 and _lb[2] <= 610.0:
                                    _cand_r.append(float(_lb[2]))
                    if len(_cand_r) >= 4:
                        _cand_r.sort()
                        _eff_right = max(520.0, min(610.0, _cand_r[int(len(_cand_r) * 0.92)] + 12.0))
            except Exception:
                pass

            _x0s = []
            _x1s = []
            for _blk in (page.get_text("dict") or {}).get("blocks", []):
                if _blk.get("type") != 0:
                    continue
                for _ln in _blk.get("lines", []):
                    _lb = _ln.get("bbox")
                    if not _lb or _lb[0] >= _eff_right - 10.0:
                        continue
                    _txt_l = "".join((sp.get("text") or "") for sp in _ln.get("spans", [])).strip()
                    if len(_txt_l) < 3:
                        continue
                    _x0 = float(_lb[0])
                    _x1 = min(float(_lb[2]), _eff_right)
                    page_line_metrics.append((_x0, float(_lb[1]), _x1, float(_lb[3])))
                    if _x1 - _x0 > 60.0:
                        _x0s.append(_x0)
                        _x1s.append(_x1)
            if _x0s:
                _x0s.sort()
                # Prefer the lower quartile left margin (typical body paragraph margin, ignoring centered headings)
                page_body_left_x = _x0s[max(0, int(len(_x0s) * 0.25))]
            _sym_left = max(36.0, min(96.0, page_body_left_x if page_body_left_x is not None else 54.0))
            _sym_right = max(_pr.x0 + 260.0, _eff_right - _sym_left)
            if _x1s:
                _x1s.sort()
                _p90_right = _x1s[int(len(_x1s) * 0.90)]
                page_body_right_x = min(_eff_right - 12.0, max(_sym_right, _p90_right))
            else:
                page_body_right_x = min(_eff_right - 12.0, _sym_right)
        except Exception:
            page_body_left_x = None
            page_body_right_x = float(page.rect.x1) - 36.0

        # Identify invisible OCR text regions (render_mode == 3) on this page once before applying redactions
        page_hidden_ocr_rects = []
        try:
            for tr in page.get_texttrace():
                if tr.get("type") == 3 and tr.get("bbox"):
                    page_hidden_ocr_rects.append(pymupdf.Rect(tr["bbox"]))
        except Exception:
            page_hidden_ocr_rects = []

        def _sample_true_doc_bg_and_ink_rgb(target_rect):
            """Samples clean perimeter background AND interior foreground ink RGB in [0..1] at 144 DPI."""
            try:
                pr = page.rect
                pad_out = 5.0
                clip = pymupdf.Rect(
                    max(pr.x0, target_rect.x0 - pad_out),
                    max(pr.y0, target_rect.y0 - pad_out),
                    min(pr.x1, target_rect.x1 + pad_out),
                    min(pr.y1, target_rect.y1 + pad_out),
                )
                if clip.width < 2 or clip.height < 2:
                    return ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0))
                pix = page.get_pixmap(clip=clip, dpi=144, alpha=False)
                pw_i, ph_i = pix.width, pix.height
                if pw_i < 3 or ph_i < 3:
                    return ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0))
                ring_pixels = []
                ring_d = max(1, min(3, min(pw_i, ph_i) // 5))
                for yy in range(ph_i):
                    for xx in range(pw_i):
                        if yy < ring_d or yy >= ph_i - ring_d or xx < ring_d or xx >= pw_i - ring_d:
                            r_p, g_p, b_p = pix.pixel(xx, yy)[:3]
                            ring_pixels.append((r_p, g_p, b_p))
                if ring_pixels:
                    rs = sorted(p[0] for p in ring_pixels)
                    gs = sorted(p[1] for p in ring_pixels)
                    bs = sorted(p[2] for p in ring_pixels)
                    mid = len(ring_pixels) // 2
                    bg_rgb = (rs[mid] / 255.0, gs[mid] / 255.0, bs[mid] / 255.0)
                else:
                    bg_rgb = (1.0, 1.0, 1.0)
                _, ink_rgb = _sample_pix_bg_and_ink_rgb(pix, clip, target_rect, bg_rgb=bg_rgb)
                return (bg_rgb, ink_rgb)
            except Exception:
                return ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0))

        # Collect non-ghost raster image rects once so OCR edits over a photo/banner stay cleanly bounded inside it
        page_raster_img_rects = []
        try:
            _pg_area_te = max(1.0, float(page.rect.width * page.rect.height))
            for _im_te in (page.get_image_info(xrefs=True) or []):
                if _is_ghost_deleted_image(_im_te):
                    continue
                _ib_te = _im_te.get("bbox")
                if _ib_te and len(_ib_te) == 4:
                    _ir_te = pymupdf.Rect(_ib_te)
                    if _ir_te.width >= 20.0 and _ir_te.height >= 12.0:
                        page_raster_img_rects.append(_ir_te)
        except Exception:
            page_raster_img_rects = []

        redactions_to_apply = []
        for u in page_updates:
            orig_bbox = u.get('originalBbox') or u.get('bbox')
            if not orig_bbox or len(orig_bbox) != 4:
                continue

            is_block = bool(u.get('isBlock') or (u.get('blockId') and not u.get('spanId')))
            is_subspan = bool(u.get('isSubSpan') or u.get('exactBbox'))
            exact_neighbor_left_x = None
            exact_neighbor_right_x = None

            # Refine sub-span bbox & exact PostScript baseline directly from PyMuPDF rawdict character boxes
            # so browser canvas font-measurement drift can NEVER clip neighboring letters or leave ghost slivers!
            parent_bbox = u.get('parentSpanBbox')
            char_start = u.get('charStart')
            char_end = u.get('charEnd')
            orig_sel_txt = str(u.get('originalText') or '')
            if is_subspan and parent_bbox and len(parent_bbox) == 4 and char_start is not None and char_end is not None:
                try:
                    cs = int(char_start)
                    ce = int(char_end)
                    p_clip = pymupdf.Rect(
                        float(parent_bbox[0]) - 2.0,
                        float(parent_bbox[1]) - 2.5,
                        float(parent_bbox[2]) + 2.0,
                        float(parent_bbox[3]) + 2.5,
                    )
                    rd = page.get_text("rawdict", clip=p_clip) or {}
                    p_cy = 0.5 * (float(parent_bbox[1]) + float(parent_bbox[3]))
                    p_h = max(4.0, float(parent_bbox[3]) - float(parent_bbox[1]))
                    line_chars = []
                    for _b in rd.get("blocks", []):
                        if _b.get("type") != 0:
                            continue
                        for _l in _b.get("lines", []):
                            for _sp in _l.get("spans", []):
                                for _ch in (_sp.get("chars") or []):
                                    _cb = _ch.get("bbox")
                                    if not _cb or len(_cb) < 4:
                                        continue
                                    _ccy = 0.5 * (float(_cb[1]) + float(_cb[3]))
                                    _ccx = 0.5 * (float(_cb[0]) + float(_cb[2]))
                                    if (abs(_ccy - p_cy) <= max(4.0, p_h * 0.55)
                                            and float(parent_bbox[0]) - 2.5 <= _ccx <= float(parent_bbox[2]) + 2.5):
                                        line_chars.append(_ch)
                    line_chars.sort(key=lambda c: float(c["bbox"][0]))
                    if line_chars:
                        raw_str = "".join(str(c.get("c", "")) for c in line_chars)
                        # Match exact charStart:charEnd, or locate orig_sel_txt nearest to cs
                        m_start, m_end = -1, -1
                        if 0 <= cs < ce <= len(line_chars):
                            cand = raw_str[cs:ce].replace("\u00a0", " ")
                            if cand.strip() == orig_sel_txt.replace("\u00a0", " ").strip():
                                m_start, m_end = cs, ce
                        if m_start < 0 and orig_sel_txt.strip():
                            needle = orig_sel_txt.replace("\u00a0", " ").strip()
                            hay = raw_str.replace("\u00a0", " ")
                            best_pos = -1
                            best_delta = 10**9
                            pos = hay.find(needle)
                            while pos != -1:
                                delta = abs(pos - cs)
                                if delta < best_delta:
                                    best_delta = delta
                                    best_pos = pos
                                pos = hay.find(needle, pos + 1)
                            if best_pos >= 0:
                                m_start = best_pos
                                m_end = best_pos + len(needle)
                        if 0 <= m_start < m_end <= len(line_chars):
                            picked_chars = line_chars[m_start:m_end]
                            ex_x0 = min(float(c["bbox"][0]) for c in picked_chars)
                            ex_y0 = min(float(c["bbox"][1]) for c in picked_chars)
                            ex_x1 = max(float(c["bbox"][2]) for c in picked_chars)
                            ex_y1 = max(float(c["bbox"][3]) for c in picked_chars)
                            orig_bbox = [ex_x0, ex_y0, ex_x1, ex_y1]
                            u = dict(u)
                            u['originalBbox'] = orig_bbox
                            if not bool(u.get('hasMoved', False)):
                                u['bbox'] = orig_bbox
                                first_orig = picked_chars[0].get("origin")
                                if first_orig and len(first_orig) >= 2:
                                    u['origin'] = [ex_x0, float(first_orig[1])]
                            if m_start > 0:
                                prev_nonsp = [c for c in line_chars[:m_start] if str(c.get("c", "")).strip()]
                                if prev_nonsp:
                                    exact_neighbor_left_x = float(prev_nonsp[-1]["bbox"][2])
                            if m_end < len(line_chars):
                                next_nonsp = [c for c in line_chars[m_end:] if str(c.get("c", "")).strip()]
                                if next_nonsp:
                                    exact_neighbor_right_x = float(next_nonsp[0]["bbox"][0])
                except Exception:
                    pass

            span_h = max(4.0, float(orig_bbox[3] - orig_bbox[1]))

            # Determine if this edit targets invisible OCR text sitting on a scanned raster photo/banner
            is_ocr_hidden = bool(u.get('isOcrHidden', False))
            probe_r = pymupdf.Rect(float(orig_bbox[0]), float(orig_bbox[1]), float(orig_bbox[2]), float(orig_bbox[3]))
            if not is_ocr_hidden and page_hidden_ocr_rects:
                try:
                    is_ocr_hidden = _compute_ocr_hidden_overlap(probe_r, page_hidden_ocr_rects, min_ratio=0.25)
                except Exception:
                    pass

            u['_is_ocr_hidden_resolved'] = is_ocr_hidden
            if is_ocr_hidden:
                # Find enclosing raster image box (if any) so redaction mask & text wrap stay cleanly inside it
                host_ir = None
                for _ir_c in page_raster_img_rects:
                    _ov = _ir_c & probe_r
                    if not _ov.is_empty and (_ov.get_area() / max(0.01, probe_r.get_area())) >= 0.65:
                        if host_ir is None or _ir_c.get_area() < host_ir.get_area():
                            host_ir = _ir_c
                u['_ocr_host_img_rect'] = host_ir

                # Sample background & ink first, then snap vertical mask edges strictly to the clean
                # pure-background gap rows above & below this OCR line so adjacent lines are NEVER clipped!
                pad_x = 1.4
                mx0 = max(page.rect.x0, float(orig_bbox[0]) - pad_x)
                mx1 = min(page.rect.x1, float(orig_bbox[2]) + pad_x)
                my0 = max(page.rect.y0, float(orig_bbox[1]))
                my1 = min(page.rect.y1, float(orig_bbox[3]))
                if host_ir is not None:
                    mx0 = max(mx0, float(host_ir.x0) + 1.0)
                    my0 = max(my0, float(host_ir.y0) + 1.0)
                    mx1 = min(mx1, float(host_ir.x1) - 1.0)
                    my1 = min(my1, float(host_ir.y1) - 1.0)
                base_r = pymupdf.Rect(mx0, my0, max(mx0 + 1.0, mx1), max(my0 + 1.0, my1))
                bg_rgb, ink_rgb = _sample_true_doc_bg_and_ink_rgb(base_r)

                # Pixel-accurate vertical row scan: locate exact ink extent inside base_r and stop strictly
                # at the clean background trough between adjacent lines (zero clipping of line above/below!)
                try:
                    _scan_clip = pymupdf.Rect(
                        max(page.rect.x0, mx0),
                        max(page.rect.y0, my0 - 1.5),
                        min(page.rect.x1, mx1),
                        min(page.rect.y1, my1 + 1.5),
                    )
                    if _scan_clip.width >= 4.0 and _scan_clip.height >= 4.0:
                        _spix = page.get_pixmap(clip=_scan_clip, dpi=144, alpha=False)
                        _sw, _sh = int(_spix.width), int(_spix.height)
                        if _sw >= 4 and _sh >= 6:
                            _br, _bg, _bb = bg_rgb[0] * 255.0, bg_rgb[1] * 255.0, bg_rgb[2] * 255.0
                            _step_x = max(1, _sw // 120)
                            _row_has_ink = []
                            for _yy in range(_sh):
                                _ink_px = 0
                                for _xx in range(0, _sw, _step_x):
                                    _pr, _pg, _pb = _spix.pixel(_xx, _yy)[:3]
                                    if ((_pr - _br) ** 2 + (_pg - _bg) ** 2 + (_pb - _bb) ** 2) >= 2400.0:
                                        _ink_px += 1
                                        if _ink_px >= 2:
                                            break
                                _row_has_ink.append(_ink_px >= 2)
                            _mid_y = _sh // 2
                            # Find the ink band containing _mid_y (walk up/down to first clean background row)
                            _seed_y = _mid_y
                            if not _row_has_ink[_seed_y]:
                                for _d in range(1, max(2, _sh // 3)):
                                    if _mid_y - _d >= 0 and _row_has_ink[_mid_y - _d]:
                                        _seed_y = _mid_y - _d
                                        break
                                    if _mid_y + _d < _sh and _row_has_ink[_mid_y + _d]:
                                        _seed_y = _mid_y + _d
                                        break
                            if _row_has_ink[_seed_y]:
                                _top_r = _seed_y
                                while _top_r > 0 and _row_has_ink[_top_r - 1]:
                                    _top_r -= 1
                                _bot_r = _seed_y
                                while _bot_r < _sh - 1 and _row_has_ink[_bot_r + 1]:
                                    _bot_r += 1
                                # Include 1px safety cushion only if that neighbor row is clean background
                                if _top_r > 0 and not _row_has_ink[_top_r - 1]:
                                    _top_r -= 1
                                if _bot_r < _sh - 1 and not _row_has_ink[_bot_r + 1]:
                                    _bot_r += 1
                                _pt_per_px = float(_scan_clip.height) / float(_sh)
                                my0 = float(_scan_clip.y0) + _top_r * _pt_per_px
                                my1 = float(_scan_clip.y0) + (_bot_r + 1) * _pt_per_px
                except Exception:
                    pass

                r = pymupdf.Rect(mx0, my0, max(mx0 + 1.0, mx1), max(my0 + 1.0, my1))
                u['_ocr_bg_rgb'] = bg_rgb
                u['_ocr_ink_rgb'] = ink_rgb
                page.add_redact_annot(r, fill=bg_rgb)
            else:
                if is_block:
                    safe_y0 = float(orig_bbox[1]) + 1.0
                    safe_y1 = float(orig_bbox[3]) - 1.0
                else:
                    # Tight vertical inset to remove all characters of target span/word without touching adjacent lines
                    inset_y = max(0.25, min(1.2, span_h * 0.05))
                    safe_y0 = float(orig_bbox[1]) + inset_y
                    safe_y1 = float(orig_bbox[3]) - inset_y

                # Tight horizontal bounds clamped safely away from adjacent neighbor characters!
                pad_x = 0.12 if is_subspan else 0.15
                rx0 = float(orig_bbox[0]) - pad_x
                rx1 = float(orig_bbox[2]) + pad_x
                if exact_neighbor_left_x is not None:
                    rx0 = max(rx0, exact_neighbor_left_x + 0.25)
                if exact_neighbor_right_x is not None:
                    rx1 = min(rx1, exact_neighbor_right_x - 0.25)
                if rx1 <= rx0 + 0.5:
                    rx0 = float(orig_bbox[0])
                    rx1 = float(orig_bbox[2])
                r = pymupdf.Rect(rx0, safe_y0, rx1, safe_y1)

                # Only expand slightly for whole-block edits; NEVER expand single-word/span edits into unrelated neighbor words
                if is_block and not is_subspan:
                    try:
                        page_words = page.get_text("words")
                        for w in page_words:
                            if float(w[1]) >= float(orig_bbox[1]) - 1.5 and float(w[3]) <= float(orig_bbox[3]) + 1.5:
                                if float(w[0]) >= float(orig_bbox[0]) - 1.5 and float(w[2]) <= float(orig_bbox[2]) + 1.5:
                                    r.x0 = min(r.x0, float(w[0]) - 0.5)
                                    r.x1 = max(r.x1, float(w[2]) + 0.5)
                    except Exception as ex_wov:
                        log_diagnostic_exception("Expanding block bbox with word overlap", "surgical_update_page_text_spans", ex_wov)

                # Normal digital text: fill=False removes ONLY the text glyphs and draws ZERO background box,
                # preserving the exact true document background (colors, shading, table cells, gradients, graphics)!
                explicit_rbboxes = u.get('redactBboxes')
                if is_block and isinstance(explicit_rbboxes, list) and len(explicit_rbboxes) > 1:
                    for _rb in explicit_rbboxes:
                        if isinstance(_rb, (list, tuple)) and len(_rb) >= 4:
                            _sub_r = pymupdf.Rect(
                                float(_rb[0]) - 0.15,
                                float(_rb[1]) + 0.35,
                                float(_rb[2]) + 0.15,
                                float(_rb[3]) - 0.35,
                            )
                            if _sub_r.width >= 1.0 and _sub_r.height >= 1.0:
                                page.add_redact_annot(_sub_r, fill=False)
                else:
                    page.add_redact_annot(r, fill=False)

            redactions_to_apply.append(u)

        if redactions_to_apply:
            no_gfx_te = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=no_gfx_te)

        for u in redactions_to_apply:
            new_text = str(u.get('newText', ''))
            runs = u.get('runs') or u.get('chunks')
            if not new_text and not runs:
                # Hybrid Option 2 (Backspace/Delete emptying a whole line): if no other visible text
                # remains on this line in the active column (and not inside a table cell), pull lines below up!
                orig_bbox_empty = u.get('originalBbox') or u.get('bbox')
                if orig_bbox_empty and len(orig_bbox_empty) >= 4 and bool(u.get('pullUpOnEmpty', True)):
                    try:
                        _er = pymupdf.Rect(orig_bbox_empty)
                        _in_tbl = any(
                            _cr.x0 - 3.0 <= _er.x0 and _cr.x1 + 3.0 >= _er.x1 and _cr.y0 - 3.0 <= _er.y0 and _cr.y1 + 3.0 >= _er.y1
                            for _cr in page_cell_rects
                        )
                        if not _in_tbl:
                            _cm = _detect_page_columns_and_margins(page, orig_bbox_empty)
                            _ac = _cm.get('active_col') if _cm.get('is_multi_column') else None
                            _cx0 = _ac[0] if _ac else 0.0
                            _cx1 = _ac[1] if _ac else float(page.rect.width)
                            _still_has_text = False
                            for _blk in (page.get_text("dict") or {}).get("blocks", []):
                                if _blk.get("type") != 0:
                                    continue
                                for _ln in _blk.get("lines", []):
                                    _lb = _ln.get("bbox")
                                    if not _lb:
                                        continue
                                    _lt = "".join(sp.get("text", "") for sp in _ln.get("spans", []) if sp.get("render_mode", 0) != 3).strip()
                                    if not _lt:
                                        continue
                                    if float(_lb[3]) > float(orig_bbox_empty[1]) + 1.5 and float(_lb[1]) < float(orig_bbox_empty[3]) - 1.5:
                                        if float(_lb[0]) < _cx1 - 1.5 and float(_lb[2]) > _cx0 + 1.5:
                                            _still_has_text = True
                                            break
                                if _still_has_text:
                                    break
                            if not _still_has_text:
                                _pull_page_content_up_recursive(
                                    doc, p_idx,
                                    from_y=float(orig_bbox_empty[3]) + 0.4,
                                    target_y=max(float(_cm.get('top_margin', 42.0)), float(orig_bbox_empty[1])),
                                    top_margin=float(_cm.get('top_margin', 42.0)),
                                    bottom_margin=float(_cm.get('bottom_margin', 42.0)),
                                    active_col=_ac,
                                    cross_page=False,
                                    stats=reflow_stats_out,
                                )
                                page = doc[p_idx]
                    except Exception as ex_empty_pull:
                        log_diagnostic_exception("Auto pull-up reflow on emptied line", "surgical_update_page_text_spans", ex_empty_pull)
                modified_count += 1
                continue

            orig_bbox = u.get('originalBbox') or u.get('bbox')
            is_block = bool(u.get('isBlock') or (u.get('blockId') and not u.get('spanId')))
            try:
                r = pymupdf.Rect(orig_bbox)
                if any(math.isnan(c) or math.isinf(c) for c in [r.x0, r.y0, r.x1, r.y1]):
                    r = pymupdf.Rect(36, 36, 150, 50)
            except Exception:
                r = pymupdf.Rect(36, 36, 150, 50)

            origin = u.get('origin')
            try:
                if origin and len(origin) >= 2 and not any(math.isnan(float(c)) or math.isinf(float(c)) for c in origin[:2]):
                    pt = pymupdf.Point(float(origin[0]), float(origin[1]))
                elif is_block:
                    init_sz = float(u.get('size', 12))
                    pt = pymupdf.Point(float(orig_bbox[0]), float(orig_bbox[1]) + max(8.0, init_sz * 0.85))
                else:
                    pt = pymupdf.Point(r.x0, r.y1 - (r.height * 0.2))
            except Exception:
                pt = pymupdf.Point(r.x0, r.y1 - (r.height * 0.2))

            # Determine true document paragraph left/right margins for natural multi-line wrapping:
            # 1) Inspect Phase B/C layout containers (modern zebra/ruled table cell OR card/box container)
            # 2) Fallback to native stroked table cell, then page paragraph margins!
            container_ctx = {'type': 'none'}
            try:
                import layout_container_engine as _lce
                container_ctx = _lce.inspect_edit_container(page, orig_bbox, _drws if '_drws' in locals() else None)
            except Exception:
                container_ctx = {'type': 'none'}

            enclosing_cell = None
            if container_ctx.get('type') == 'table_row' and container_ctx.get('cellBbox'):
                enclosing_cell = pymupdf.Rect(container_ctx['cellBbox'])
            else:
                for _cr in page_cell_rects:
                    if _cr.x0 - 3.0 <= r.x0 and _cr.x1 + 3.0 >= r.x1 and _cr.y0 - 3.0 <= r.y0 and _cr.y1 + 3.0 >= r.y1:
                        if enclosing_cell is None or (_cr.width * _cr.height) < (enclosing_cell.width * enclosing_cell.height):
                            enclosing_cell = _cr

            if enclosing_cell is not None:
                _c_pad_l = 6.0 if container_ctx.get('type') == 'table_row' else 2.5
                _c_pad_r = 6.0 if container_ctx.get('type') == 'table_row' else 2.5
                wrap_left_x = max(float(enclosing_cell.x0) + _c_pad_l, min(float(orig_bbox[0]), float(enclosing_cell.x0) + _c_pad_l + 6.0))
                wrap_right_x = min(float(enclosing_cell.x1) - _c_pad_r, float(page.rect.x1) - 12.0)
            elif container_ctx.get('type') == 'box' and container_ctx.get('boxBbox'):
                # Clamp wrapping strictly inside the enclosing box/card padding so text never overflows box edges!
                _box_wl = float(container_ctx.get('wrapLeft', float(orig_bbox[0])))
                _box_wr = float(container_ctx.get('wrapRight', float(orig_bbox[2]) + 40.0))
                wrap_left_x = max(_box_wl - 2.0, min(float(orig_bbox[0]), _box_wl + 10.0))
                wrap_right_x = max(wrap_left_x + 40.0, _box_wr)
            else:
                # Find leftmost span on the SAME horizontal line so mid-line edits wrap back to line start!
                same_line_x0s = [
                    lm[0] for lm in page_line_metrics
                    if abs(lm[1] - float(orig_bbox[1])) <= max(5.0, r.height * 0.65) and lm[0] <= float(orig_bbox[0]) + 4.0
                ]
                if same_line_x0s:
                    para_left_x = min(same_line_x0s)
                elif page_body_left_x is not None and page_body_left_x < float(orig_bbox[0]) - 8.0:
                    para_left_x = page_body_left_x
                else:
                    para_left_x = float(orig_bbox[0])

                wrap_left_x = max(float(page.rect.x0) + 20.0, min(float(orig_bbox[0]), para_left_x))
                default_right = float(page.rect.x1) - max(32.0, min(60.0, wrap_left_x - float(page.rect.x0)))
                doc_right_bound = page_body_right_x if page_body_right_x is not None else default_right
                wrap_right_x = max(wrap_left_x + 140.0, min(float(page.rect.x1) - 24.0, max(doc_right_bound, float(orig_bbox[2]))))
                if u.get('_is_ocr_hidden_resolved') and u.get('_ocr_host_img_rect') is not None:
                    _hir = u['_ocr_host_img_rect']
                    _inner_pad_r = max(8.0, min(14.0, float(_hir.x1) - float(orig_bbox[2])))
                    wrap_left_x = max(wrap_left_x, float(_hir.x0) + 4.0)
                    wrap_right_x = min(wrap_right_x, float(_hir.x1) - _inner_pad_r)

            left_margin = wrap_left_x
            max_page_x = wrap_right_x
            max_wrap_x = wrap_right_x

            # Same-line right-hand sibling auto-flow guard:
            # If the edited span has contiguous un-edited text spans immediately to its right on the SAME
            # horizontal line (e.g. a code/bold span followed by regular sentence text) and the edit changes
            # horizontal width or wraps, absorb those right-hand siblings with their exact original typography
            # so edited text NEVER collides with or overlaps text to its right on the same line!
            if enclosing_cell is None and not is_block and not bool(u.get('hasMoved', False)):
                try:
                    _u_sz = float(u.get('origSize') or u.get('size') or 12.0)
                    _y_tol = max(3.5, _u_sz * 0.45)
                    _max_gap = max(22.0, _u_sz * 2.4)
                    _cand_sibs = []
                    for _blk in (page.get_text("dict") or {}).get("blocks", []):
                        if _blk.get("type") != 0:
                            continue
                        for _ln in _blk.get("lines", []):
                            for _sp in _ln.get("spans", []):
                                _stxt = str(_sp.get("text") or "")
                                if not _stxt.strip():
                                    continue
                                _sb = _sp.get("bbox")
                                _so = _sp.get("origin")
                                if not _sb or len(_sb) < 4:
                                    continue
                                _sy = float(_so[1]) if (_so and len(_so) >= 2) else float(_sb[3]) - float(_sp.get("size", 12)) * 0.2
                                if abs(_sy - float(pt.y)) <= _y_tol and float(_sb[0]) >= float(r.x1) - 2.5 and float(_sb[0]) < wrap_right_x:
                                    _cand_sibs.append(_sp)
                    _cand_sibs.sort(key=lambda sp: float(sp["bbox"][0]))
                    _absorbed = []
                    _prev_x1 = float(r.x1)
                    for _sp in _cand_sibs:
                        _gap = float(_sp["bbox"][0]) - _prev_x1
                        if _gap <= _max_gap:
                            _absorbed.append((_sp, _gap))
                            _prev_x1 = max(_prev_x1, float(_sp["bbox"][2]))
                        else:
                            break
                    if _absorbed:
                        _orig_plain = str(u.get('originalText') or '')
                        _new_plain = "".join(str(c.get('text', '')) for c in runs) if (runs and isinstance(runs, list)) else new_text
                        _likely_changed_w = (
                            ('\n' in _new_plain)
                            or abs(len(_new_plain) - len(_orig_plain)) >= 2
                            or len(_new_plain) * _u_sz * 0.52 > (r.width + 2.0)
                        )
                        if _likely_changed_w:
                            # Redact absorbed right siblings cleanly (masking raster pixels too when editing OCR text!)
                            _sib_is_ocr = bool(u.get('_is_ocr_hidden_resolved'))
                            _sib_bg_rgb = u.get('_ocr_bg_rgb')
                            for _sp, _ in _absorbed:
                                _sb = _sp["bbox"]
                                _sh = max(4.0, float(_sb[3]) - float(_sb[1]))
                                if _sib_is_ocr and _sib_bg_rgb is not None:
                                    _py = max(1.0, min(2.0, _sh * 0.14))
                                    page.add_redact_annot(
                                        pymupdf.Rect(float(_sb[0]) - 1.2, float(_sb[1]) - _py, float(_sb[2]) + 1.2, float(_sb[3]) + _py),
                                        fill=_sib_bg_rgb,
                                    )
                                else:
                                    _iy = max(0.25, min(1.2, _sh * 0.05))
                                    page.add_redact_annot(
                                        pymupdf.Rect(float(_sb[0]) - 0.15, float(_sb[1]) + _iy, float(_sb[2]) + 0.15, float(_sb[3]) - _iy),
                                        fill=False,
                                    )
                            _no_gfx_sib = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
                            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=_no_gfx_sib)

                            # Convert single-string edit into runs so absorbed siblings keep their exact native font/color!
                            if not (runs and isinstance(runs, list) and len(runs) > 0):
                                runs = [{
                                    'text': new_text,
                                    'fontFamily': str(u.get('fontName', u.get('font', 'helv'))),
                                    'fontSize': float(u.get('fontSize') or u.get('sizePt') or u.get('size') or 12.0),
                                    'color': u.get('color', '#000000'),
                                    'isBold': bool(u.get('isBold', False)),
                                    'isItalic': bool(u.get('isItalic', False)),
                                    'underline': bool(u.get('underline', False)),
                                    'strikethrough': bool(u.get('strikethrough', u.get('linethrough', False))),
                                }]
                            else:
                                runs = [dict(c) for c in runs]

                            for _sp, _gap in _absorbed:
                                _stxt = str(_sp.get("text") or "")
                                _last_txt = str(runs[-1].get('text', '')) if runs else ''
                                _needs_sp = (
                                    bool(_last_txt) and not _last_txt[-1].isspace()
                                    and bool(_stxt) and not _stxt[0].isspace()
                                    and _gap > max(1.0, _u_sz * 0.10)
                                )
                                _scol_int = int(_sp.get("color", 0) or 0)
                                if _sib_is_ocr and _scol_int == 0 and u.get('_ocr_ink_rgb') is not None:
                                    _oi = u['_ocr_ink_rgb']
                                    _scol_hex = f"#{int(round(_oi[0]*255)):02x}{int(round(_oi[1]*255)):02x}{int(round(_oi[2]*255)):02x}"
                                else:
                                    _scol_hex = f"#{(_scol_int >> 16) & 255:02x}{(_scol_int >> 8) & 255:02x}{_scol_int & 255:02x}"
                                _sflags = int(_sp.get("flags", 0) or 0)
                                _sfont = str(_sp.get("font") or "helv")
                                _sbold = bool(_sflags & 16) or ('bold' in _sfont.lower())
                                _sital = bool(_sflags & 2) or ('italic' in _sfont.lower()) or ('oblique' in _sfont.lower())
                                runs.append({
                                    'text': (' ' if _needs_sp else '') + _stxt,
                                    'fontFamily': _sfont,
                                    'fontSize': float(_sp.get("size") or _u_sz),
                                    'color': _scol_hex,
                                    'isBold': _sbold,
                                    'isItalic': _sital,
                                    'underline': False,
                                    'strikethrough': False,
                                })
                                orig_bbox = [
                                    float(orig_bbox[0]),
                                    min(float(orig_bbox[1]), float(_sp["bbox"][1])),
                                    max(float(orig_bbox[2]), float(_sp["bbox"][2])),
                                    max(float(orig_bbox[3]), float(_sp["bbox"][3])),
                                ]
                except Exception as ex_sib:
                    log_diagnostic_exception("Absorbing same-line right siblings", "surgical_update_page_text_spans", ex_sib)

            # Per-page post-reflow embedded font cache: fonts are ONLY embedded AFTER all redactions &
            # _push_page_content_down_recursive() complete, using a guaranteed collision-free fresh alias!
            # This 100% eliminates the PyMuPDF apply_redactions() font-purge gibberish bug.
            _post_reflow_font_aliases = {}

            def _ensure_post_reflow_font_alias(p_obj, f_path_in, is_b_in, is_i_in):
                cache_k = (id(p_obj), os.path.abspath(f_path_in).lower(), bool(is_b_in), bool(is_i_in))
                if cache_k in _post_reflow_font_aliases:
                    return _post_reflow_font_aliases[cache_k]
                existing_aliases = set()
                try:
                    for ft in (p_obj.get_fonts(full=True) or []):
                        if len(ft) >= 5 and ft[4]:
                            existing_aliases.add(str(ft[4]))
                except Exception:
                    pass
                h8 = hashlib.md5(f"{os.path.basename(f_path_in).lower()}:{is_b_in}:{is_i_in}".encode('utf-8')).hexdigest()[:8]
                seq = 0
                fresh_alias = f"fe_{h8}_{seq}"
                while fresh_alias in existing_aliases:
                    seq += 1
                    fresh_alias = f"fe_{h8}_{seq}"
                try:
                    p_obj.insert_font(fontname=fresh_alias, fontfile=f_path_in, set_simple=False)
                except Exception:
                    p_obj.insert_font(fontname=fresh_alias, fontfile=f_path_in)
                _post_reflow_font_aliases[cache_k] = fresh_alias
                return fresh_alias

            def _insert_clean_text_run(p_obj, pos, text_to_ins, fn, sz, col, is_b, is_i, is_u, w_measured, f_path=None, is_s=False):
                if not text_to_ins:
                    return True
                inserted = False

                # Complex Indic / Hindi (Devanagari) shaping via PyMuPDF's built-in HarfBuzz HTMLBox engine!
                # Standard insert_text() does not run OpenType GSUB/GPOS shaping (matras & conjuncts break).
                if _is_indic_text(text_to_ins) and hasattr(p_obj, "insert_htmlbox"):
                    try:
                        deva_path = f_path if (f_path and os.path.exists(f_path) and _is_devanagari_font_path(f_path)) else find_devanagari_font_file(is_b)
                        r_255 = max(0, min(255, int(round(col[0] * 255))))
                        g_255 = max(0, min(255, int(round(col[1] * 255))))
                        b_255 = max(0, min(255, int(round(col[2] * 255))))
                        decor_parts = []
                        if is_u:
                            decor_parts.append("underline")
                        if is_s:
                            decor_parts.append("line-through")
                        decor_css = " ".join(decor_parts) if decor_parts else "none"

                        face_css = ""
                        arch = None
                        fam_css = "sans-serif"
                        if deva_path and os.path.exists(deva_path):
                            f_dir = os.path.dirname(deva_path)
                            f_base = os.path.basename(deva_path)
                            face_css = f"@font-face {{ font-family: IndicShaped; src: url('{f_base}'); }}"
                            fam_css = "IndicShaped, sans-serif"
                            arch = pymupdf.Archive(f_dir)

                        css = (
                            f"{face_css} "
                            f"body {{ margin:0; padding:0; font-family:{fam_css}; font-size:{sz:.2f}pt; "
                            f"font-weight:{700 if is_b else 400}; font-style:{'italic' if is_i else 'normal'}; "
                            f"color:rgb({r_255},{g_255},{b_255}); text-decoration:{decor_css}; "
                            f"line-height:1.15; white-space:nowrap; }}"
                        )
                        box_x0 = float(pos[0])
                        box_y0 = max(float(p_obj.rect.y0), float(pos[1]) - sz * 0.92)
                        box_x1 = min(float(p_obj.rect.x1) - 4.0, max(box_x0 + max(80.0, float(w_measured) * 1.45 + 36.0), box_x0 + sz * len(text_to_ins) * 1.2 + 24.0))
                        box_y1 = min(float(p_obj.rect.y1) - 2.0, box_y0 + max(sz * 2.2, 22.0))
                        html_rect = pymupdf.Rect(box_x0, box_y0, max(box_x0 + 24.0, box_x1), max(box_y0 + 14.0, box_y1))
                        escaped_txt = html.escape(text_to_ins)
                        p_obj.insert_htmlbox(html_rect, escaped_txt, css=css, archive=arch, overlay=True)
                        return True
                    except Exception as ex_indic:
                        log_diagnostic_exception("HarfBuzz Indic insert_htmlbox fallback", "surgical_update_page_text_spans", ex_indic)

                # Item #4: Never pass an embedded/subsetted CID font name without a genuine TTF fontfile
                # (subset PDF fonts lack newly typed glyphs and cause gibberish output!)
                base14_safe = {'helv', 'hebo', 'heit', 'hebi', 'tiro', 'tibo', 'tiit', 'tibi', 'cour', 'cobo', 'coit', 'cobi', 'Helvetica', 'Helvetica-Bold', 'Helvetica-Oblique', 'Helvetica-BoldOblique'}
                if not (f_path and os.path.exists(f_path)) and (fn not in base14_safe):
                    fb_p, _, _ = find_nearest_available_font_file(fn, is_b, is_i)
                    if fb_p and os.path.exists(fb_p):
                        f_path = fb_p
                    else:
                        fn = 'hebi' if (is_b and is_i) else ('hebo' if is_b else ('heit' if is_i else 'helv'))

                # If italic is requested and the chosen TrueType font lacks an italic flag, apply synthetic oblique slant
                morph_arg = None
                if is_i and f_path and os.path.exists(f_path):
                    try:
                        f_chk = pymupdf.Font(fontfile=f_path)
                        if not bool(f_chk.flags.get('italic', 0)):
                            morph_arg = (pymupdf.Point(pos[0], pos[1]), pymupdf.Matrix(1, 0, -0.21, 1, 0, 0))
                    except Exception:
                        pass
                try:
                    if f_path and os.path.exists(f_path):
                        # Register fresh collision-free Identity-H alias AFTER all redactions/reflows!
                        active_fn = _ensure_post_reflow_font_alias(p_obj, f_path, is_b, is_i)
                        ins_kwargs = {"fontname": active_fn, "fontsize": sz, "color": col, "render_mode": 0}
                    else:
                        ins_kwargs = {"fontname": fn, "fontsize": sz, "color": col, "render_mode": 0}
                    if morph_arg is not None:
                        ins_kwargs["morph"] = morph_arg
                    p_obj.insert_text(pos, text_to_ins, **ins_kwargs)
                    inserted = True
                except Exception:
                    try:
                        if is_b and is_i:
                            f_alt = 'Helvetica-BoldOblique'
                        elif is_b:
                            f_alt = 'Helvetica-Bold'
                        elif is_i:
                            f_alt = 'Helvetica-Oblique'
                        else:
                            f_alt = 'helv'
                        p_obj.insert_text(pos, text_to_ins, fontname=f_alt, fontsize=sz, color=col)
                        inserted = True
                    except Exception:
                        try:
                            # Valid PyMuPDF Base-14 short names: hebi, hebo, heit, helv
                            if is_b and is_i:
                                f_short = 'hebi'
                            elif is_b:
                                f_short = 'hebo'
                            elif is_i:
                                f_short = 'heit'
                            else:
                                f_short = 'helv'
                            p_obj.insert_text(pos, text_to_ins, fontname=f_short, fontsize=sz, color=col)
                            inserted = True
                        except Exception as ex_ins_alt:
                            log_diagnostic_exception("Inserting text alternative font", "surgical_update_page_text_spans", ex_ins_alt)
                if inserted and is_u:
                    try:
                        p_obj.draw_line((pos[0], pos[1] + sz * 0.15), (pos[0] + w_measured, pos[1] + sz * 0.15), color=col, width=max(0.75, sz * 0.08))
                    except Exception as ex_ul:
                        log_diagnostic_exception("Drawing text run underline", "surgical_update_page_text_spans", ex_ul)
                if inserted and is_s:
                    try:
                        p_obj.draw_line((pos[0], pos[1] - sz * 0.28), (pos[0] + w_measured, pos[1] - sz * 0.28), color=col, width=max(0.75, sz * 0.08))
                    except Exception as ex_st:
                        log_diagnostic_exception("Drawing text run strikethrough", "surgical_update_page_text_spans", ex_st)
                return inserted

            # Plan all wrapped text runs first so we know exact final height and can push content below down
            # BEFORE writing new lines (zero overlap with existing paragraphs, lists, tables, or images!)
            planned_draws = []  # (x, y, text_str, fn, sz, col_tuple, is_b, is_i, is_u, w_meas, f_path, is_s)
            max_line_h_seen = max(10.0, float(u.get('size', 12) or 12) * 1.25)

            if runs and isinstance(runs, list) and len(runs) > 0:
                cur_x = pt.x
                cur_y = pt.y
                u_desc = u.get('descriptors', {})
                u_user_size = (
                    u_desc.get('sizePt') or
                    u_desc.get('fontSize') or
                    u.get('fontSize') or
                    u.get('sizePt') or
                    None
                )
                target_user_sz = None
                if u_user_size:
                    try:
                        val_parsed = float(u_user_size)
                        if val_parsed > 0 and not math.isnan(val_parsed) and not math.isinf(val_parsed):
                            target_user_sz = val_parsed
                    except Exception:
                        target_user_sz = None

                for ch in runs:
                    ch_text = str(ch.get('text', ''))
                    if not ch_text:
                        continue
                    try:
                        ch_size = float(
                            ch.get('fontSize') or
                            ch.get('size') or
                            target_user_sz or
                            u.get('size', 12)
                        )
                        if math.isnan(ch_size) or math.isinf(ch_size) or ch_size <= 0:
                            ch_size = 11.0
                    except Exception:
                        ch_size = 11.0

                    if ch.get('isPx') or ch.get('inPixels'):
                        ch_size = ch_size * (72.0 / 96.0)

                    explicit_run_sz = ch.get('fontSize') or ch.get('size')
                    if not explicit_run_sz and target_user_sz is not None and ch_size > (target_user_sz * 1.35):
                        ch_size = target_user_sz

                    col_val = ch.get('color', u.get('color', '#000000'))
                    r_c, g_c, b_c = parse_color(col_val)
                    # Rescue OCR render_mode=3 default #000000 over dark raster banners using pre-redaction sampled ink
                    if u.get('_is_ocr_hidden_resolved') and u.get('_ocr_ink_rgb') is not None and not u.get('colorExplicit'):
                        if r_c <= 0.05 and g_c <= 0.05 and b_c <= 0.05:
                            _obg = u.get('_ocr_bg_rgb') or (1.0, 1.0, 1.0)
                            if (0.299 * _obg[0] + 0.587 * _obg[1] + 0.114 * _obg[2]) < 0.45:
                                r_c, g_c, b_c = u['_ocr_ink_rgb']

                    ch_bold = bool(ch.get('isBold', u.get('isBold', False)))
                    ch_italic = bool(ch.get('isItalic', u.get('isItalic', False)))
                    ch_underline = bool(ch.get('underline', u.get('underline', False)))
                    ch_strike = bool(ch.get('strikethrough', ch.get('linethrough', u.get('strikethrough', False))))
                    font_name_in = str(ch.get('fontFamily', ch.get('font', u.get('font', 'helv'))))
                    if _is_indic_text(ch_text) and not _is_devanagari_font_path(font_name_in):
                        font_name_in = 'Noto Sans Devanagari'
                    f_name, f_obj, f_path = resolve_document_font(doc, page, font_name_in, ch_bold, ch_italic, embed_on_page=False)

                    base14_safe = {'helv', 'hebo', 'heit', 'hebi', 'tiro', 'tibo', 'tiit', 'tibi', 'cour', 'cobo', 'coit', 'cobi', 'Helvetica', 'Helvetica-Bold', 'Helvetica-Oblique', 'Helvetica-BoldOblique'}
                    if not (f_path and os.path.exists(f_path)) and (f_name not in base14_safe):
                        fb_p, _, _ = find_nearest_available_font_file(font_name_in, ch_bold, ch_italic)
                        if fb_p and os.path.exists(fb_p):
                            f_path = fb_p
                            fb_hash = hashlib.md5(os.path.basename(fb_p).lower().encode('utf-8')).hexdigest()[:8]
                            f_name = f"F_FB_{fb_hash}_{'BI' if (ch_bold and ch_italic) else ('B' if ch_bold else ('I' if ch_italic else 'R'))}"
                            try:
                                f_obj = pymupdf.Font(fontfile=f_path)
                            except Exception:
                                f_obj = None
                        else:
                            f_name = 'hebi' if (ch_bold and ch_italic) else ('hebo' if ch_bold else ('heit' if ch_italic else 'helv'))
                            f_obj = None

                    def _exact_text_w(s_val):
                        if not s_val:
                            return 0.0
                        if f_obj:
                            try:
                                w_v = float(f_obj.text_length(s_val, fontsize=ch_size))
                                if w_v > 0:
                                    return w_v
                            except Exception:
                                pass
                        try:
                            w_v = float(pymupdf.get_text_length(s_val, fontname=f_name, fontsize=ch_size))
                            if w_v > 0:
                                return w_v
                        except Exception:
                            pass
                        return len(s_val) * ch_size * 0.5

                    line_h = ch_size * 1.28
                    max_line_h_seen = max(max_line_h_seen, line_h)

                    text_parts = ch_text.split('\n')
                    for part_idx, l_str in enumerate(text_parts):
                        if part_idx > 0:
                            cur_y += line_h
                            cur_x = wrap_left_x
                        clean_str = l_str.replace('\r', '').replace('\n', '')
                        if not clean_str:
                            continue

                        words_in_part = clean_str.split(' ')
                        line_buffer = []

                        for wi, w_str in enumerate(words_in_part):
                            cand_str = ' '.join(line_buffer + [w_str])
                            cand_w = _exact_text_w(cand_str)
                            if (len(line_buffer) > 0 or cur_x > wrap_left_x + 1.0) and (cur_x + cand_w) > wrap_right_x and w_str != '':
                                if line_buffer:
                                    sub_line_str = ' '.join(line_buffer)
                                    actual_sub_w = _exact_text_w(sub_line_str)
                                    planned_draws.append((cur_x, cur_y, sub_line_str, f_name, ch_size, (r_c, g_c, b_c), ch_bold, ch_italic, ch_underline, actual_sub_w, f_path, ch_strike))
                                cur_y += line_h
                                cur_x = wrap_left_x
                                line_buffer = [w_str]
                            else:
                                line_buffer.append(w_str)

                        if line_buffer:
                            sub_line_str = ' '.join(line_buffer)
                            actual_sub_w = _exact_text_w(sub_line_str)
                            planned_draws.append((cur_x, cur_y, sub_line_str, f_name, ch_size, (r_c, g_c, b_c), ch_bold, ch_italic, ch_underline, actual_sub_w, f_path, ch_strike))
                            cur_x += actual_sub_w
            else:
                u_desc_h = u.get('descriptors', {})
                u_user_size_h = (
                    u.get('fontSize') or
                    u.get('sizePt') or
                    u_desc_h.get('fontSize') or
                    u_desc_h.get('sizePt') or
                    None
                )
                try:
                    font_size = float(u_user_size_h or u.get('size', 12))
                    if math.isnan(font_size) or math.isinf(font_size) or font_size <= 0:
                        font_size = 11.0
                except Exception:
                    font_size = 11.0

                if u.get('isPx') or u.get('inPixels'):
                    font_size = font_size * (72.0 / 96.0)

                col_val = u.get('color', '#000000')
                r_c, g_c, b_c = parse_color(col_val)
                if u.get('_is_ocr_hidden_resolved') and u.get('_ocr_ink_rgb') is not None and not u.get('colorExplicit'):
                    if r_c <= 0.05 and g_c <= 0.05 and b_c <= 0.05:
                        _obg = u.get('_ocr_bg_rgb') or (1.0, 1.0, 1.0)
                        if (0.299 * _obg[0] + 0.587 * _obg[1] + 0.114 * _obg[2]) < 0.45:
                            r_c, g_c, b_c = u['_ocr_ink_rgb']

                font_name_in = str(u.get('fontName', u.get('font', 'helv')))
                if _is_indic_text(new_text) and not _is_devanagari_font_path(font_name_in):
                    font_name_in = 'Noto Sans Devanagari'
                is_bold = bool(u.get('isBold', False))
                is_italic = bool(u.get('isItalic', False))
                is_underline = bool(u.get('underline', False))
                is_strike = bool(u.get('strikethrough', u.get('linethrough', False)))
                f_name, f_obj, f_path = resolve_document_font(doc, page, font_name_in, is_bold, is_italic, embed_on_page=False)

                line_h = font_size * 1.28
                max_line_h_seen = max(max_line_h_seen, line_h)
                cur_x = pt.x
                cur_y = pt.y
                text_lines = new_text.split('\n')
                for line_idx, l_str in enumerate(text_lines):
                    if line_idx > 0:
                        cur_y += line_h
                        cur_x = wrap_left_x
                    clean_str = l_str.replace('\r', '').replace('\n', '')
                    if not clean_str or not "".join(clean_str.splitlines()):
                        continue

                    words_in_part = clean_str.split(' ')
                    line_buffer = []
                    line_buffer_width = 0.0

                    for wi, w_str in enumerate(words_in_part):
                        w_len = 0.0
                        if f_obj:
                            try:
                                w_len = f_obj.text_length(w_str, fontsize=font_size)
                            except Exception:
                                w_len = 0.0
                        if w_len <= 0:
                            try:
                                w_len = pymupdf.get_text_length(w_str, fontname=f_name, fontsize=font_size)
                            except Exception:
                                w_len = len(w_str) * font_size * 0.5

                        sp_len = 0.0
                        if f_obj:
                            try:
                                sp_len = f_obj.text_length(' ', fontsize=font_size)
                            except Exception:
                                sp_len = 0.0
                        if sp_len <= 0:
                            try:
                                sp_len = pymupdf.get_text_length(' ', fontname=f_name, fontsize=font_size)
                            except Exception:
                                sp_len = font_size * 0.25

                        added_width = (sp_len if len(line_buffer) > 0 else 0.0) + w_len
                        if (len(line_buffer) > 0 or cur_x > wrap_left_x + 1.0) and (cur_x + line_buffer_width + added_width) > wrap_right_x and w_str != '':
                            if line_buffer:
                                sub_line_str = ' '.join(line_buffer)
                                planned_draws.append((cur_x, cur_y, sub_line_str, f_name, font_size, (r_c, g_c, b_c), is_bold, is_italic, is_underline, line_buffer_width, f_path, is_strike))
                            cur_y += line_h
                            cur_x = wrap_left_x
                            line_buffer = [w_str]
                            line_buffer_width = w_len
                        else:
                            line_buffer.append(w_str)
                            line_buffer_width += added_width

                    if line_buffer:
                        sub_line_str = ' '.join(line_buffer)
                        planned_draws.append((cur_x, cur_y, sub_line_str, f_name, font_size, (r_c, g_c, b_c), is_bold, is_italic, is_underline, line_buffer_width, f_path, is_strike))
                        cur_x += line_buffer_width

            # For single-line OCR edits inside a raster image box (e.g. bolding a line inside a red banner),
            # if wider bold metrics caused trailing words to wrap or crowd the right edge, fit cleanly on 1 line!
            if u.get('_is_ocr_hidden_resolved') and u.get('_ocr_host_img_rect') is not None and not is_block and planned_draws:
                _plain_chk = "".join(str(c.get('text', '')) for c in runs) if (runs and isinstance(runs, list)) else new_text
                _distinct_ys_ocr = sorted({round(item[1], 1) for item in planned_draws})
                _max_drawn_x1 = max(float(item[0]) + float(item[9]) for item in planned_draws)
                if '\n' not in _plain_chk and (len(_distinct_ys_ocr) > 1 or _max_drawn_x1 > float(wrap_right_x)):
                    _avail_line_w = max(40.0, float(wrap_right_x) - float(pt.x) - 1.0)
                    _tot_w_ocr = sum(float(item[9]) for item in planned_draws) + max(0, len(planned_draws) - 1) * 2.5
                    _scale_ocr = max(0.76, min(0.98, _avail_line_w / max(1.0, _tot_w_ocr)))
                    _refit = []
                    _rx = float(pt.x)
                    _ry = float(pt.y)
                    for idx_o, item in enumerate(planned_draws):
                        (_ox, _oy, _otxt, _ofn, _osz, _ocol, _ob, _oi, _ou, _ow, _ofp, _os) = item
                        _nsz = max(6.0, round(_osz * _scale_ocr, 2))
                        _txt_o = ((' ' if (idx_o > 0 and _refit and not _refit[-1][2].endswith(' ') and not _otxt.startswith(' ')) else '') + _otxt)
                        try:
                            if _ofp and os.path.exists(_ofp):
                                _nw = float(pymupdf.Font(fontfile=_ofp).text_length(_txt_o, fontsize=_nsz))
                            else:
                                _nw = float(pymupdf.get_text_length(_txt_o, fontname=_ofn, fontsize=_nsz))
                        except Exception:
                            _nw = _ow * _scale_ocr
                        _refit.append((_rx, _ry, _txt_o, _ofn, _nsz, _ocol, _ob, _oi, _ou, _nw, _ofp, _os))
                        _rx += _nw
                    planned_draws = _refit

            # If wrapped edited text genuinely grew onto extra lines (or enlarged significantly in font size),
            # automatically push content below down while preserving 100% of background/cover/header/footer images!
            # Single-line same-size edits NEVER falsely trigger downward reflow.
            col_meta = _detect_page_columns_and_margins(page, orig_bbox)
            edit_active_col = col_meta.get('active_col') if col_meta.get('is_multi_column') else None
            edit_top_m = float(col_meta.get('top_margin', 42.0))
            edit_bot_m = float(col_meta.get('bottom_margin', 42.0))

            # Phase B & C: Dynamic Table Row expansion & Dynamic Box/Card 9-slice redraw with 2/3-box symmetry lock!
            container_handled_reflow = False
            allow_auto_grow = bool(u.get('autoGrowContainer', True))
            if allow_auto_grow and planned_draws and container_ctx.get('type') == 'table_row':
                try:
                    import layout_container_engine as _lce
                    _tr_res = _lce.expand_table_row_for_edit(
                        doc,
                        p_idx,
                        container_ctx,
                        orig_bbox,
                        planned_draws,
                        stamp_band_fn=_stamp_vertical_band_1to1,
                        create_cont_page_fn=_create_continuation_page_with_chrome,
                        reflow_stats_out=reflow_stats_out,
                    )
                    if _tr_res.get('expanded'):
                        page = doc[p_idx]
                        container_handled_reflow = True
                except Exception as ex_tr:
                    log_diagnostic_exception("Dynamic table row expansion", "surgical_update_page_text_spans", ex_tr)
            elif allow_auto_grow and planned_draws and container_ctx.get('type') == 'box':
                try:
                    import layout_container_engine as _lce
                    _sym_mode = str(u.get('boxSymmetryMode') or 'row').strip().lower()
                    _bx_res = _lce.expand_box_container_for_edit(
                        doc,
                        p_idx,
                        container_ctx,
                        orig_bbox,
                        planned_draws,
                        symmetry_mode=_sym_mode,
                        stamp_band_fn=_stamp_vertical_band_1to1,
                        create_cont_page_fn=_create_continuation_page_with_chrome,
                        reflow_stats_out=reflow_stats_out,
                    )
                    if _bx_res.get('expanded'):
                        page = doc[p_idx]
                        container_handled_reflow = True
                except Exception as ex_bx:
                    log_diagnostic_exception("Dynamic box container expansion", "surgical_update_page_text_spans", ex_bx)

            if planned_draws and enclosing_cell is None and (not container_handled_reflow) and container_ctx.get('type') != 'box':
                distinct_ys = sorted({round(item[1], 1) for item in planned_draws})
                orig_h_est = max(6.0, float(orig_bbox[3]) - float(orig_bbox[1]))
                orig_sz_est = float(u.get('origSize') or (orig_h_est * 0.85) or u.get('size') or 12.0)
                max_new_sz = max(float(item[4]) for item in planned_draws)
                new_top_y = min(item[1] - item[4] * 0.85 for item in planned_draws)
                new_bottom_y = max(item[1] + item[4] * 0.30 for item in planned_draws)
                new_h_est = max(6.0, new_bottom_y - new_top_y)
                orig_bottom_y = float(orig_bbox[3])
                did_grow_vertically = (len(distinct_ys) > 1) or (max_new_sz > orig_sz_est + 1.5) or (new_bottom_y > orig_bottom_y + 1.8)
                if did_grow_vertically and new_bottom_y > orig_bottom_y + 1.5:
                    split_y = orig_bottom_y + 0.6
                    target_clear_y = new_bottom_y + max(4.0, max_line_h_seen * 0.28)
                    # Check line-level text and non-full-page embedded images/diagrams below (scoped to active column!)
                    pg_area_chk = max(1.0, float(page.rect.width * page.rect.height))
                    c_x0 = edit_active_col[0] if edit_active_col else 0.0
                    c_x1 = edit_active_col[1] if edit_active_col else float(page.rect.width)
                    has_collision_below = False
                    try:
                        for _blk in (page.get_text("dict") or {}).get("blocks", []):
                            if _blk.get("type") != 0:
                                continue
                            for _ln in _blk.get("lines", []):
                                _lb = _ln.get("bbox")
                                if _lb and float(_lb[1]) >= split_y - 3.0 and float(_lb[1]) < target_clear_y + 8.0:
                                    if float(_lb[0]) < c_x1 - 1.5 and float(_lb[2]) > c_x0 + 1.5:
                                        has_collision_below = True
                                        break
                            if has_collision_below:
                                break
                        if not has_collision_below:
                            for _im in (page.get_image_info(xrefs=True) or []):
                                if int(_im.get("width", 0) or 0) <= 2 and int(_im.get("height", 0) or 0) <= 2:
                                    continue  # Skip 1x1 transparent placeholders left by delete_image()
                                _ib = _im.get("bbox")
                                if not _ib or len(_ib) < 4:
                                    continue
                                _ia = (float(_ib[2]) - float(_ib[0])) * (float(_ib[3]) - float(_ib[1]))
                                if (_ia / pg_area_chk) >= 0.50:
                                    continue  # Never treat full-page background/cover image as a collision!
                                if float(_ib[1]) >= split_y - 3.0 and float(_ib[1]) < target_clear_y + 8.0:
                                    if float(_ib[0]) < c_x1 - 1.5 and float(_ib[2]) > c_x0 + 1.5:
                                        has_collision_below = True
                                        break
                    except Exception:
                        has_collision_below = True
                    if has_collision_below:
                        try:
                            _push_page_content_down_recursive(
                                doc,
                                p_idx,
                                split_y=split_y,
                                target_clear_y=target_clear_y,
                                top_margin=edit_top_m,
                                bottom_margin=edit_bot_m,
                                stats=reflow_stats_out,
                                active_col=edit_active_col,
                                keep_with_next=True,
                            )
                            page = doc[p_idx]
                        except Exception as ex_push:
                            log_diagnostic_exception("Auto push-down reflow during Edit Text", "surgical_update_page_text_spans", ex_push)
                elif (orig_h_est - new_h_est) >= max(10.0, max_line_h_seen * 0.72) and (orig_bottom_y - new_bottom_y) >= 8.0:
                    # Hybrid Option 2 (Backspace/Delete shrinking multi-line paragraph): pull content below up cleanly!
                    try:
                        pull_target = new_bottom_y + max(3.5, max_line_h_seen * 0.25)
                        _pull_page_content_up_recursive(
                            doc,
                            p_idx,
                            from_y=orig_bottom_y + 0.5,
                            target_y=pull_target,
                            top_margin=edit_top_m,
                            bottom_margin=edit_bot_m,
                            active_col=edit_active_col,
                            cross_page=False,
                            stats=reflow_stats_out,
                        )
                        page = doc[p_idx]
                    except Exception as ex_pull:
                        log_diagnostic_exception("Auto pull-up reflow on text shrink", "surgical_update_page_text_spans", ex_pull)
            elif (not planned_draws) and enclosing_cell is None and bool(u.get('pullUpOnEmpty', True)):
                # Hybrid Option 2: User backspaced/deleted the entire text of a line; if no other text remains
                # on that line in the active column, close the vacated vertical line space automatically!
                try:
                    c_x0 = edit_active_col[0] if edit_active_col else 0.0
                    c_x1 = edit_active_col[1] if edit_active_col else float(page.rect.width)
                    line_still_has_text = False
                    for _blk in (page.get_text("dict") or {}).get("blocks", []):
                        if _blk.get("type") != 0:
                            continue
                        for _ln in _blk.get("lines", []):
                            _lb = _ln.get("bbox")
                            if not _lb:
                                continue
                            _ltxt = "".join(sp.get("text", "") for sp in _ln.get("spans", [])).strip()
                            if not _ltxt:
                                continue
                            if float(_lb[3]) > float(orig_bbox[1]) + 1.5 and float(_lb[1]) < float(orig_bbox[3]) - 1.5:
                                if float(_lb[0]) < c_x1 - 1.5 and float(_lb[2]) > c_x0 + 1.5:
                                    line_still_has_text = True
                                    break
                        if line_still_has_text:
                            break
                    if not line_still_has_text:
                        _pull_page_content_up_recursive(
                            doc,
                            p_idx,
                            from_y=float(orig_bbox[3]) + 0.5,
                            target_y=max(edit_top_m, float(orig_bbox[1])),
                            top_margin=edit_top_m,
                            bottom_margin=edit_bot_m,
                            active_col=edit_active_col,
                            cross_page=False,
                            stats=reflow_stats_out,
                        )
                        page = doc[p_idx]
                except Exception as ex_pull_empty:
                    log_diagnostic_exception("Auto pull-up reflow on emptied line", "surgical_update_page_text_spans", ex_pull_empty)

            # Render all planned draws cleanly (flowing any lines past page bottom onto next page automatically)
            page_bottom_limit = float(page.rect.y1) - max(36.0, edit_bot_m - 4.0)
            overflow_draws = []
            for (dx, dy, dtxt, dfn, dsz, dcol, db, di, du, dw, dfp, ds) in planned_draws:
                if dy <= page_bottom_limit:
                    _insert_clean_text_run(page, (dx, dy), dtxt, dfn, dsz, dcol, db, di, du, dw, dfp, is_s=ds)
                else:
                    overflow_draws.append((dx, dy, dtxt, dfn, dsz, dcol, db, di, du, dw, dfp, ds))

            if overflow_draws:
                try:
                    next_idx = p_idx + 1
                    if next_idx >= len(doc):
                        _create_continuation_page_with_chrome(doc, p_idx, stats=reflow_stats_out)
                        if reflow_stats_out is not None:
                            reflow_stats_out['overflowPagesAdded'] = int(reflow_stats_out.get('overflowPagesAdded', 0) or 0) + 1
                    first_ov_y = overflow_draws[0][1]
                    last_ov_bottom = max(it[1] + it[4] * 0.28 for it in overflow_draws)
                    ov_height = (last_ov_bottom - first_ov_y) + max_line_h_seen + 12.0
                    _push_page_content_down_recursive(doc, next_idx, split_y=edit_top_m - 6.0, target_clear_y=edit_top_m + ov_height, top_margin=edit_top_m, bottom_margin=edit_bot_m, stats=reflow_stats_out, active_col=edit_active_col, keep_with_next=True)
                    next_pg = doc[next_idx]
                    y_shift = (edit_top_m + overflow_draws[0][4] * 0.85) - first_ov_y
                    for (dx, dy, dtxt, dfn, dsz, dcol, db, di, du, dw, dfp, ds) in overflow_draws:
                        _insert_clean_text_run(next_pg, (dx, dy + y_shift), dtxt, dfn, dsz, dcol, db, di, du, dw, dfp, is_s=ds)
                except Exception as ex_ov:
                    log_diagnostic_exception("Overflow Edit Text lines onto next page", "surgical_update_page_text_spans", ex_ov)

            modified_count += 1

    return modified_count

def parse_page_range_string(range_str, total_pages):
    """
    Parses arbitrary human page ranges into 0-indexed integer list.
    Supports:
    - 'all' or '*' or empty: all pages [0, ..., total_pages - 1]
    - single page: '1' -> [0]
    - comma-delimited: '1, 2, 4' -> [0, 1, 3]
    - hyphenated: '2-5' -> [1, 2, 3, 4]
    - word-based: '2 to 5' -> [1, 2, 3, 4]
    - combined: '1, 3-5, 8 to 10'
    """
    if not range_str or str(range_str).strip().lower() in ('all', '*'):
        return list(range(total_pages))

    pages = set()
    tokens = str(range_str).replace(';', ',').split(',')
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        # Check 'to' syntax
        if ' to ' in token.lower():
            m = re.match(r'(\d+)\s+to\s+(\d+)', token, re.I)
            if m:
                s, e = int(m.group(1)), int(m.group(2))
                for p in range(min(s, e), max(s, e) + 1):
                    if 1 <= p <= total_pages:
                        pages.add(p - 1)
                continue
        # Check '-' syntax
        if '-' in token:
            parts = token.split('-', 1)
            if parts[0].strip().isdigit() and parts[1].strip().isdigit():
                s, e = int(parts[0].strip()), int(parts[1].strip())
                for p in range(min(s, e), max(s, e) + 1):
                    if 1 <= p <= total_pages:
                        pages.add(p - 1)
                continue
        # Single page number
        if token.isdigit():
            p = int(token)
            if 1 <= p <= total_pages:
                pages.add(p - 1)

    result = sorted(list(pages))
    return result


def add_vector_page_borders(doc, payload):
    """
    ISO 32000-1 compliant multi-page vector border injection.
    Draws cleanly in PyMuPDF visible page coordinates (Shape.draw_rect natively respects page rotation).
    """
    import pymupdf
    expected_pages = payload.get('pageCount', payload.get('total_pages', len(doc)))
    try:
        exp_int = int(expected_pages)
        while len(doc) < exp_int:
            doc.new_page(-1, width=595.28, height=841.89)
    except Exception as ex_exp:
        log_diagnostic_exception("Checking expected page count for borders", "add_vector_page_borders", ex_exp)
    total_pages = len(doc)
    page_range_raw = payload.get('pageRange', 'all')
    if isinstance(page_range_raw, list):
        target_pages = [p for p in page_range_raw if isinstance(p, int) and 0 <= p < total_pages]
    else:
        target_pages = parse_page_range_string(page_range_raw, total_pages)
        if not target_pages and str(page_range_raw or '').strip().lower() not in ('', 'all'):
            raise ValueError(f"Invalid page range '{page_range_raw}'. Valid pages are 1 to {total_pages}.")

    style = str(payload.get('style', 'solid')).lower()
    color_hex = str(payload.get('color', '#2563eb'))
    color_rgb = parse_color(color_hex)
    stroke_width = max(0.25, float(payload.get('width', 1.5)))
    margin = max(0.0, float(payload.get('margin', 36.0)))

    dash_patterns = {
        'dashed': "[6 3] 0",
        'dotted': "[2 2] 0",
        'broken': "[8 3 2 3] 0",
        'solid': None
    }
    dashes = dash_patterns.get(style, None)

    modified_pages = []
    for pno in target_pages:
        page = doc[pno]
        page_rect = page.rect

        # Query visible page dimensions and draw directly in visual page coordinates
        # (PyMuPDF Shape.draw_rect applies the page's derotation automatically!)
        vis_w = page_rect.width
        vis_h = page_rect.height
        m = float(margin)
        if 2 * m >= vis_w or 2 * m >= vis_h:
            m = max(2.0, min(vis_w, vis_h) * 0.05)

        border_rect = pymupdf.Rect(page_rect.x0 + m, page_rect.y0 + m, page_rect.x1 - m, page_rect.y1 - m).normalize()
        if border_rect.width <= 0 or border_rect.height <= 0:
            continue

        shape = page.new_shape()
        shape.draw_rect(border_rect)
        shape.finish(color=color_rgb, width=stroke_width, dashes=dashes)
        shape.commit()
        modified_pages.append(pno)

    return modified_pages


_HEADING_NUM_RE = re.compile(r'^\d+(?:\.\d+)*\.?\s+\S')


def _detect_page_columns_and_margins(page, ref_bbox=None):
    """
    Detects printable body margins, running header/footer exclusion zones, median body font size,
    and multi-column horizontal bounds around ref_bbox (Trap 1 guard from Delete_line_backspace_introduction_v1.txt).
    """
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    lines_info = []
    sizes = []
    try:
        td = page.get_text("dict") or {}
        for blk in td.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                lb = ln.get("bbox")
                if not lb or len(lb) < 4:
                    continue
                spans = ln.get("spans", []) or []
                vis_spans = [sp for sp in spans if int(sp.get("flags", 0) or 0) >= 0 and sp.get("render_mode", 0) != 3 and str(sp.get("text", "")).strip()]
                if not vis_spans:
                    continue
                txt = "".join(sp.get("text", "") for sp in vis_spans).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])
                max_sz = max(float(sp.get("size", 11.0) or 11.0) for sp in vis_spans)
                lines_info.append((x0, y0, x1, y1, max_sz, txt))
                if 50.0 <= y0 <= ph - 50.0:
                    sizes.append(max_sz)
    except Exception:
        pass

    sizes.sort()
    body_median_size = sizes[len(sizes) // 2] if sizes else 11.0

    # Detect running header / footer zones generically using horizontal separator rules,
    # colored header/footer banners or page-number badges, small header/footer logos, AND top/bottom text bands!
    top_margin = 42.0
    bottom_margin = 42.0
    hdr_zone_y = min(84.0, ph * 0.11)
    ftr_zone_y = max(ph - 84.0, ph * 0.885)
    header_y1 = 0.0
    footer_y0 = ph

    header_cands = [it for it in lines_info if it[3] <= min(72.0, ph * 0.095)]
    footer_cands = [it for it in lines_info if it[1] >= max(ph - 72.0, ph * 0.905)]
    body_cands = [
        it for it in lines_info
        if it[1] > min(72.0, ph * 0.095) and it[3] < max(ph - 72.0, ph * 0.905)
    ]
    body_min_y0 = min((it[1] for it in body_cands), default=None)
    body_max_y1 = max((it[3] for it in body_cands), default=None)

    # Filter header/footer text candidates cleanly away from body text
    if header_cands:
        if body_min_y0 is None or (body_min_y0 - max(it[3] for it in header_cands)) >= 4.0:
            hdr_max_y1 = max(it[3] for it in header_cands)
            header_y1 = max(header_y1, hdr_max_y1 + 2.0)
            top_margin = max(top_margin, min(88.0, hdr_max_y1 + 4.0))
    if footer_cands:
        if body_max_y1 is None or (min(it[1] for it in footer_cands) - body_max_y1) >= 4.0:
            ftr_min_y0 = min(it[1] for it in footer_cands)
            footer_y0 = min(footer_y0, ftr_min_y0 - 2.0)
            bottom_margin = max(bottom_margin, min(88.0, (ph - ftr_min_y0) + 4.0))

    # Include header/footer rules, banners, and page-number badges strictly outside body text
    try:
        for _d in (page.get_drawings() or []):
            _dr = _d.get("rect")
            if not _dr:
                continue
            _dw = float(_dr.x1) - float(_dr.x0)
            _dh = float(_dr.y1) - float(_dr.y0)
            is_rule = (_dw >= pw * 0.42 and _dh <= 3.5)
            is_chrome_box = (_dw >= 14.0 and _dh <= 64.0 and (_d.get("fill") is not None or _d.get("color") is not None))
            if is_rule or is_chrome_box:
                if float(_dr.y1) <= hdr_zone_y and (body_min_y0 is None or float(_dr.y1) <= body_min_y0 - 2.0):
                    header_y1 = max(header_y1, float(_dr.y1) + 1.5)
                    top_margin = max(top_margin, min(96.0, float(_dr.y1) + (4.0 if is_rule else 10.0)))
                elif float(_dr.y0) >= ftr_zone_y and (body_max_y1 is None or float(_dr.y0) >= body_max_y1 + 2.0):
                    footer_y0 = min(footer_y0, float(_dr.y0) - 1.5)
                    bottom_margin = max(bottom_margin, min(96.0, (ph - float(_dr.y0)) + (4.0 if is_rule else 6.0)))
    except Exception:
        pass

    # Include small header/footer logos (skipping full-page cover images and 1x1 deleted ghosts)
    try:
        _pg_area_hf = max(1.0, pw * ph)
        for _im in (page.get_image_info(xrefs=True) or []):
            if _is_ghost_deleted_image(_im):
                continue
            _ib = _im.get("bbox")
            if not _ib or len(_ib) < 4:
                continue
            _iw, _ih = float(_ib[2]) - float(_ib[0]), float(_ib[3]) - float(_ib[1])
            if _iw < 8.0 or _ih < 4.0 or _ih > 64.0 or ((_iw * _ih) / _pg_area_hf) >= 0.30:
                continue
            if float(_ib[3]) <= hdr_zone_y and (body_min_y0 is None or float(_ib[3]) <= body_min_y0 - 2.0):
                header_y1 = max(header_y1, float(_ib[3]) + 1.5)
                top_margin = max(top_margin, min(96.0, float(_ib[3]) + 8.0))
            elif float(_ib[1]) >= ftr_zone_y and (body_max_y1 is None or float(_ib[1]) >= body_max_y1 + 2.0):
                footer_y0 = min(footer_y0, float(_ib[1]) - 1.5)
                bottom_margin = max(bottom_margin, min(96.0, (ph - float(_ib[1])) + 6.0))
    except Exception:
        pass

    # Keep header_y1/footer_y0 cleanly bounded away from body text & re-filter body_cands with final margins
    if body_min_y0 is not None and header_y1 > 0.0:
        header_y1 = min(header_y1, max(0.0, body_min_y0 - 1.5))
        top_margin = min(top_margin, max(42.0, body_min_y0))
    if body_max_y1 is not None and footer_y0 < ph:
        footer_y0 = max(footer_y0, min(ph, body_max_y1 + 1.5))

    body_cands = [
        it for it in lines_info
        if it[1] >= max(header_y1 - 0.5, 0.0) and it[3] <= min(footer_y0 + 0.5, ph)
    ]

    # Dominant body horizontal margins (symmetric right margin on single-column pages so Center/Right align cleanly to page!)
    if body_cands:
        xs0 = sorted(it[0] for it in body_cands)
        xs1 = sorted(it[2] for it in body_cands)
        body_left = max(18.0, min(pw * 0.35, xs0[max(0, int(len(xs0) * 0.12))]))
        xs1_90 = xs1[min(len(xs1) - 1, int(len(xs1) * 0.90))]
        body_right = min(pw - 18.0, max(pw - body_left, xs1_90))
    else:
        body_left = 36.0
        body_right = max(120.0, pw - 36.0)

    result = {
        'body_left': body_left,
        'body_right': body_right,
        'top_margin': top_margin,
        'bottom_margin': bottom_margin,
        'header_y1': round(header_y1, 2),
        'footer_y0': round(footer_y0, 2),
        'body_median_size': body_median_size,
        'is_multi_column': False,
        'active_col': (0.0, pw),
        'align_left': body_left,
        'align_right': body_right,
    }

    # Trap 1: Multi-column / side-by-side floating object detection around ref_bbox
    if ref_bbox and len(ref_bbox) >= 4:
        rx0, ry0, rx1, ry1 = float(ref_bbox[0]), float(ref_bbox[1]), float(ref_bbox[2]), float(ref_bbox[3])
        ref_w = max(1.0, rx1 - rx0)
        printable_w = max(80.0, body_right - body_left)
        # Full-width spans (>= 62% of body width) belong to the full page flow
        if ref_w < printable_w * 0.62:
            # Look for side-by-side text or non-cover images overlapping vertically with [ry0 - 24, ry1 + 120]
            side_left_x1 = None
            side_right_x0 = None
            gutter_min = 14.0
            for (lx0, ly0, lx1, ly1, _, _) in body_cands:
                if ly1 < ry0 - 24.0 or ly0 > ry1 + 120.0:
                    continue
                if lx1 <= rx0 - gutter_min:
                    side_left_x1 = lx1 if side_left_x1 is None else max(side_left_x1, lx1)
                elif lx0 >= rx1 + gutter_min:
                    side_right_x0 = lx0 if side_right_x0 is None else min(side_right_x0, lx0)

            # Also check side-by-side body images (e.g. floating sidebar / diagram beside text)
            try:
                pg_area = max(1.0, pw * ph)
                for im in (page.get_image_info(xrefs=True) or []):
                    if int(im.get("width", 0) or 0) <= 2 and int(im.get("height", 0) or 0) <= 2:
                        continue
                    ib = im.get("bbox")
                    if not ib or len(ib) < 4:
                        continue
                    iw, ih = float(ib[2]) - float(ib[0]), float(ib[3]) - float(ib[1])
                    if iw < 36.0 or ih < 24.0 or ((iw * ih) / pg_area) >= 0.50:
                        continue
                    if float(ib[3]) < ry0 - 16.0 or float(ib[1]) > ry1 + 120.0:
                        continue
                    if float(ib[2]) <= rx0 - gutter_min:
                        side_left_x1 = float(ib[2]) if side_left_x1 is None else max(side_left_x1, float(ib[2]))
                    elif float(ib[0]) >= rx1 + gutter_min:
                        side_right_x0 = float(ib[0]) if side_right_x0 is None else min(side_right_x0, float(ib[0]))
            except Exception:
                pass

            if side_left_x1 is not None or side_right_x0 is not None:
                col_x0 = ((side_left_x1 + rx0) * 0.5) if side_left_x1 is not None else 0.0
                col_x1 = ((rx1 + side_right_x0) * 0.5) if side_right_x0 is not None else pw
                if (col_x1 - col_x0) >= max(40.0, ref_w + 4.0) and (col_x1 - col_x0) < pw * 0.85:
                    # Compute tight alignment bounds inside this column
                    col_lines = [it for it in body_cands if it[0] >= col_x0 - 2.0 and it[2] <= col_x1 + 2.0]
                    c_align_l = min((it[0] for it in col_lines), default=max(body_left, col_x0 + 4.0))
                    c_align_r = max((it[2] for it in col_lines), default=min(body_right, col_x1 - 4.0))
                    result['is_multi_column'] = True
                    result['active_col'] = (max(0.0, col_x0), min(pw, col_x1))
                    result['align_left'] = c_align_l
                    result['align_right'] = max(c_align_l + 40.0, c_align_r)

    return result


def _is_heading_band(band, body_median_size=11.0):
    """
    Identifies section/chapter headings so Keep-With-Next protection (Item 5) keeps headings
    glued to their following body paragraph instead of leaving orphaned headings at page bottom.
    """
    if not band or band.get('is_image'):
        return False
    txt = str(band.get('text', '') or '').strip()
    if not txt or len(txt) > 130 or int(band.get('line_count', 1)) > 2:
        return False
    sz = float(band.get('max_font_size', 11.0) or 11.0)
    is_bold = bool(band.get('is_bold', False))
    bm = max(8.0, float(body_median_size or 11.0))
    if sz >= bm * 1.16:
        return True
    if is_bold and sz >= bm * 0.98 and len(txt) <= 95 and not txt.endswith(('.', ',', ';')):
        return True
    if _HEADING_NUM_RE.match(txt) and len(txt) <= 100 and (is_bold or sz >= bm * 1.04):
        return True
    return False


def _collect_scoped_vertical_bands(page, min_y=0.0, max_y=None, split_at_y=None, active_col=None, body_median_size=None):
    """
    Rich band collector implementing Trap 1 (multi-column X-overlap scoping), Trap 2 (exact
    cursor_line_y0 mid-paragraph splitting), and Item 5 (heading metadata detection).
    Returns sorted list of band dicts: {y0, y1, x0, x1, is_full_width, is_heading, is_image,
    max_font_size, is_bold, line_count, text}.
    """
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    pg_area = max(1.0, pw * ph)
    y_cap = ph if max_y is None else float(max_y)
    col_narrow = bool(active_col and (float(active_col[1]) - float(active_col[0])) < pw * 0.85)
    cx0 = float(active_col[0]) if col_narrow else 0.0
    cx1 = float(active_col[1]) if col_narrow else pw

    raw_items = []
    all_sizes = []

    # 1. Text lines
    try:
        td = page.get_text("dict") or {}
        for blk in td.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                lb = ln.get("bbox")
                if not lb or len(lb) < 4:
                    continue
                spans = ln.get("spans", []) or []
                vis_spans = [sp for sp in spans if sp.get("render_mode", 0) != 3 and str(sp.get("text", "")).strip()]
                if not vis_spans:
                    continue
                txt = "".join(sp.get("text", "") for sp in vis_spans).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])
                if not (y1 > min_y + 0.5 and y0 < y_cap - 0.5):
                    continue
                is_fw = (x1 - x0) >= pw * 0.62
                if col_narrow and not is_fw:
                    if not (x0 < cx1 - 1.5 and x1 > cx0 + 1.5):
                        continue
                max_sz = max(float(sp.get("size", 11.0) or 11.0) for sp in vis_spans)
                all_sizes.append(max_sz)
                bold_chars = sum(
                    len(str(sp.get("text", "")).strip())
                    for sp in vis_spans
                    if (int(sp.get("flags", 0) or 0) & 16) or ('bold' in str(sp.get("font", "")).lower())
                )
                tot_chars = max(1, sum(len(str(sp.get("text", "")).strip()) for sp in vis_spans))
                raw_items.append({
                    'y0': max(0.0, y0),
                    'y1': min(ph, y1),
                    'x0': max(0.0, x0),
                    'x1': min(pw, x1),
                    'is_full_width': is_fw,
                    'is_image': False,
                    'max_font_size': max_sz,
                    'is_bold': (bold_chars / tot_chars) >= 0.65,
                    'line_count': 1,
                    'text': txt,
                })
    except Exception:
        pass

    # 2. Non-full-page embedded body images strictly within [min_y, y_cap]
    try:
        for im in (page.get_image_info(xrefs=True) or []):
            if int(im.get("width", 0) or 0) <= 2 and int(im.get("height", 0) or 0) <= 2:
                continue  # Skip 1x1 transparent placeholders left by delete_image()
            ib = im.get("bbox")
            if not ib or len(ib) < 4:
                continue
            x0, y0, x1, y1 = float(ib[0]), float(ib[1]), float(ib[2]), float(ib[3])
            iw, ih = x1 - x0, y1 - y0
            if iw < 4.0 or ih < 4.0 or ((iw * ih) / pg_area) >= 0.50:
                continue  # Never shift full-page cover, letterhead, background, or watermark images
            if y0 < min_y - 4.0 or y1 > y_cap + 4.0:
                continue  # Ignore images spanning into running headers, footers, or full-height sidebars
            if not (y1 > min_y + 0.5 and y0 < y_cap - 0.5):
                continue
            is_fw = iw >= pw * 0.62
            if col_narrow and not is_fw:
                if not (x0 < cx1 - 1.5 and x1 > cx0 + 1.5):
                    continue
            raw_items.append({
                'y0': max(0.0, y0),
                'y1': min(ph, y1),
                'x0': max(0.0, x0),
                'x1': min(pw, x1),
                'is_full_width': is_fw,
                'is_image': True,
                'is_card': False,
                'max_font_size': 0.0,
                'is_bold': False,
                'line_count': 0,
                'text': '',
            })
    except Exception:
        pass

    # 3. Non-full-page vector boxes/cards (ensures Backspace pull & push-down NEVER slice rounded top/bottom card borders!)
    card_rects = []
    try:
        for d in (page.get_drawings() or []):
            rr = d.get("rect")
            if not rr:
                continue
            r = pymupdf.Rect(rr)
            if r.width < 18.0 or r.height < 14.0:
                continue
            if (r.width * r.height) / pg_area >= 0.65:
                continue  # Ignore full-page backgrounds & outer page borders
            if r.y0 < min_y - 6.0 or r.y1 > y_cap + 6.0:
                continue
            if not (r.y1 > min_y + 0.5 and r.y0 < y_cap - 0.5):
                continue
            if col_narrow and not (r.x0 < cx1 - 1.5 and r.x1 > cx0 + 1.5):
                continue
            card_rects.append(r)
    except Exception:
        card_rects = []

    for cr in card_rects:
        raw_items.append({
            'y0': max(0.0, float(cr.y0) - 1.2),
            'y1': min(ph, float(cr.y1) + 1.2),
            'x0': max(0.0, float(cr.x0) - 1.0),
            'x1': min(pw, float(cr.x1) + 1.0),
            'is_full_width': float(cr.width) >= pw * 0.62,
            'is_image': False,
            'is_card': True,
            'max_font_size': 0.0,
            'is_bold': False,
            'line_count': 0,
            'text': '',
        })

    if not raw_items:
        return []

    if body_median_size is None:
        all_sizes.sort()
        body_median_size = all_sizes[len(all_sizes) // 2] if all_sizes else 11.0

    raw_items.sort(key=lambda t: (t['y0'], t['y1']))
    merged = [dict(raw_items[0])]
    for it in raw_items[1:]:
        prev = merged[-1]
        crosses_split = False
        if split_at_y is not None:
            sy = float(split_at_y)
            prev_cy = 0.5 * (prev['y0'] + prev['y1'])
            cur_cy = 0.5 * (it['y0'] + it['y1'])
            if (prev_cy < sy <= cur_cy) or (prev['y1'] <= sy + 2.0 and it['y0'] >= sy - 2.0):
                crosses_split = True

        # Atomic card containment: any text/drawing enclosed inside or horizontally paired with a card merges into ONE intact vertical band!
        involves_card = bool(prev.get('is_card') or it.get('is_card'))
        overlaps_y = (it['y0'] <= prev['y1'] + 1.5)
        same_role = (
            (involves_card and overlaps_y)
            or (
                prev['is_image'] == it['is_image']
                and prev['is_full_width'] == it['is_full_width']
                and abs(prev['max_font_size'] - it['max_font_size']) <= 1.2
            )
        )
        if (not crosses_split) and same_role and overlaps_y:
            prev['y1'] = max(prev['y1'], it['y1'])
            prev['x0'] = min(prev['x0'], it['x0'])
            prev['x1'] = max(prev['x1'], it['x1'])
            prev['is_full_width'] = prev['is_full_width'] or it['is_full_width']
            prev['is_image'] = prev['is_image'] or it['is_image']
            prev['is_card'] = bool(prev.get('is_card') or it.get('is_card'))
            prev['max_font_size'] = max(prev['max_font_size'], it['max_font_size'])
            prev['is_bold'] = prev['is_bold'] and it['is_bold']
            prev['line_count'] += (1 if (it['y0'] > prev['y0'] + max(4.0, prev['max_font_size'] * 0.5)) else 0)
            if it['text']:
                prev['text'] = (prev['text'] + ' ' + it['text']).strip() if prev['text'] else it['text']
        else:
            merged.append(dict(it))

    for b in merged:
        b['is_heading'] = _is_heading_band(b, body_median_size)
    return merged


def _collect_atomic_vertical_bands(page, min_y=0.0, max_y=None):
    """
    Backward-compatible wrapper returning [[y0, y1], ...] horizontal bands for callers expecting pairs.
    """
    bands = _collect_scoped_vertical_bands(page, min_y=min_y, max_y=max_y)
    return [[b['y0'], b['y1']] for b in bands]


def _stamp_vertical_band_1to1(dst_page, snap_doc, src_page_idx, src_y0, src_y1, dst_y0, clip_x0=None, clip_x1=None, dst_x0=None, text_only=False):
    """
    Copies an exact 1:1 rectangular region [clip_x0..clip_x1, src_y0..src_y1] from snap_doc[src_page_idx]
    onto dst_page at (dst_x0, dst_y0) using native PDF vector/XObject show_pdf_page.
    - Supports multi-column horizontal clipping (Trap 1) and text-only horizontal stamping (Item 8 / Trap 3 & 4).
    - Strips ALL static/background/cover/out-of-band images on clip_doc via transparent delete_image()
      so full-page cover/letterhead/header/sidebar images are NEVER duplicated or shifted over themselves!
    - Preserves 100% of vector text fonts, sizes, colors, kerning, and (when text_only=False) in-band diagrams/drawings.
    """
    sp_ref = snap_doc[src_page_idx]
    pr = sp_ref.rect
    pg_area = max(1.0, float(pr.width * pr.height))
    y0 = max(pr.y0, float(src_y0))
    y1 = min(pr.y1, float(src_y1))
    x0 = pr.x0 if clip_x0 is None else max(pr.x0, float(clip_x0))
    x1 = pr.x1 if clip_x1 is None else min(pr.x1, float(clip_x1))
    dx0 = x0 if dst_x0 is None else float(dst_x0)
    h = y1 - y0
    w = x1 - x0
    if h <= 0.5 or w <= 0.5:
        return
    clip_doc = pymupdf.open()
    try:
        clip_doc.insert_pdf(snap_doc, from_page=src_page_idx, to_page=src_page_idx)
        cp = clip_doc[0]

        # Delete images that are full-page cover/background (>=50% page area), out-of-band,
        # OR ALL images when text_only=True (Item 8 horizontal text alignment over backgrounds/images).
        try:
            exclude_xrefs = set()
            for im in (cp.get_image_info(xrefs=True) or []):
                xr = im.get("xref")
                ib = im.get("bbox")
                if not xr:
                    continue
                if text_only or not ib or len(ib) < 4:
                    exclude_xrefs.add(int(xr))
                    continue
                iw = max(0.0, float(ib[2]) - float(ib[0]))
                ih = max(0.0, float(ib[3]) - float(ib[1]))
                area_ratio = (iw * ih) / pg_area
                is_static_or_outside = (
                    area_ratio >= 0.50
                    or float(ib[1]) < y0 - 4.0
                    or float(ib[3]) > y1 + 4.0
                    or float(ib[0]) < x0 - 4.0
                    or float(ib[2]) > x1 + 4.0
                )
                if is_static_or_outside:
                    exclude_xrefs.add(int(xr))
            for xr in exclude_xrefs:
                try:
                    cp.delete_image(xr)
                except Exception:
                    pass
        except Exception:
            pass

        # When text_only=True (Item 8 horizontal align), strip all background vector graphics/fills
        # while keeping 100% of vector text intact using PDF_REDACT_TEXT_NONE!
        if text_only:
            txt_none = getattr(pymupdf, 'PDF_REDACT_TEXT_NONE', None)
            gfx_touch = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED', None)
            if txt_none is not None and gfx_touch is not None:
                try:
                    cp.add_redact_annot(pr, fill=None)
                    cp.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=gfx_touch,
                        text=txt_none,
                    )
                except Exception:
                    pass

        # Strip ONLY off-band text (and off-band vector graphics when text_only=False)
        # Keep 0.35pt outward pad around [x0, y0, x1, y1] so target glyphs' ascenders/descenders are never clipped!
        gfx_mode = (
            getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
            if text_only
            else getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
        )
        added = False
        if y0 - 0.35 > pr.y0 + 0.5:
            cp.add_redact_annot(pymupdf.Rect(pr.x0, pr.y0, pr.x1, y0 - 0.35), fill=None)
            added = True
        if y1 + 0.35 < pr.y1 - 0.5:
            cp.add_redact_annot(pymupdf.Rect(pr.x0, y1 + 0.35, pr.x1, pr.y1), fill=None)
            added = True
        if x0 - 0.35 > pr.x0 + 0.5:
            cp.add_redact_annot(pymupdf.Rect(pr.x0, pr.y0, x0 - 0.35, pr.y1), fill=None)
            added = True
        if x1 + 0.35 < pr.x1 - 0.5:
            cp.add_redact_annot(pymupdf.Rect(x1 + 0.35, pr.y0, pr.x1, pr.y1), fill=None)
            added = True
        if added:
            if gfx_mode is not None:
                cp.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=gfx_mode)
            else:
                cp.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
        clip_r = pymupdf.Rect(x0, y0, x1, y1)
        dst_r = pymupdf.Rect(dx0, float(dst_y0), dx0 + w, float(dst_y0) + h)
        dst_page.show_pdf_page(dst_r, clip_doc, 0, clip=clip_r, overlay=True)
    finally:
        clip_doc.close()


_ROMAN_VALS = [('m', 1000), ('cm', 900), ('d', 500), ('cd', 400), ('c', 100), ('xc', 90), ('l', 50), ('xl', 40), ('x', 10), ('ix', 9), ('v', 5), ('iv', 4), ('i', 1)]


def _roman_to_int(s: str):
    if not s or not re.fullmatch(r'[ivxlcdm]+', s.lower()):
        return None
    low = s.lower()
    idx, total = 0, 0
    for sym, val in _ROMAN_VALS:
        while low[idx:idx + len(sym)] == sym:
            total += val
            idx += len(sym)
    if idx != len(low) or total <= 0 or total > 100:
        return None
    return total if _int_to_roman(total, lower=True) == low else None


def _int_to_roman(n: int, lower: bool = True) -> str:
    out = []
    rem = int(n)
    for sym, val in _ROMAN_VALS:
        while rem >= val:
            out.append(sym)
            rem -= val
    res = ''.join(out)
    return res if lower else res.upper()


def _fmt_same_pad(orig_digits: str, new_num: int) -> str:
    if len(orig_digits) > 1 and orig_digits.startswith('0'):
        return str(new_num).zfill(len(orig_digits))
    return str(new_num)


def _increment_page_number_text(raw_text: str, prev_page_num=None, prev_total_pages=None):
    """
    Detects running header/footer page numbers and increments them cleanly without altering
    years (1900-2100), dates (e.g. '7-10 May 2025'), or numbers inside document titles.
    Returns (updated_text, matched_bool).
    """
    if not raw_text:
        return (raw_text, False)
    s = str(raw_text)
    stripped = s.strip()
    if not stripped:
        return (raw_text, False)

    # 1. Explicit "Page X of Y" / "Pg. X / Y" anywhere in header/footer text
    m_lbl_of = re.search(r'\b(page|pg\.?|p\.)(\s*)(\d{1,4})(\s*(?:of|/)\s*)(\d{1,4})\b', s, flags=re.IGNORECASE)
    if m_lbl_of:
        n1, n2 = int(m_lbl_of.group(3)), int(m_lbl_of.group(5))
        if 1 <= n1 <= 9999 and 1 <= n2 <= 9999:
            new_n1 = n1 + 1
            new_n2 = n2 + 1 if ((prev_total_pages is not None and n2 == prev_total_pages) or new_n1 > n2) else n2
            repl = f"{m_lbl_of.group(1)}{m_lbl_of.group(2)}{_fmt_same_pad(m_lbl_of.group(3), new_n1)}{m_lbl_of.group(4)}{_fmt_same_pad(m_lbl_of.group(5), new_n2)}"
            return (s[:m_lbl_of.start()] + repl + s[m_lbl_of.end():], True)

    # 2. Standalone "X of Y" / "X / Y" (e.g. "5 / 47" or "- 5 of 47 -")
    m_bare_of = re.match(r'^([-–—|•(\[\s]{0,12})(\d{1,4})([ \t]{0,4}(?:of|/)[ \t]{0,4})(\d{1,4})([-–—|•)\]\s]{0,12})$', s, flags=re.IGNORECASE)
    if m_bare_of:
        n1, n2 = int(m_bare_of.group(2)), int(m_bare_of.group(4))
        if 1 <= n1 <= 9999 and 1 <= n2 <= 9999 and n1 <= n2 + 1 and not (1900 <= n1 <= 2100):
            new_n1 = n1 + 1
            new_n2 = n2 + 1 if ((prev_total_pages is not None and n2 == prev_total_pages) or new_n1 > n2) else n2
            return (f"{m_bare_of.group(1)}{_fmt_same_pad(m_bare_of.group(2), new_n1)}{m_bare_of.group(3)}{_fmt_same_pad(m_bare_of.group(4), new_n2)}{m_bare_of.group(5)}", True)

    # 3. Explicit labeled page number: "Page 5", "Pg. 5", "p. 5" (even alongside header/footer title)
    m_lbl = re.search(r'\b(page|pg\.?|p\.)([ \t]{0,4})(\d{1,4})\b', s, flags=re.IGNORECASE)
    if m_lbl:
        n1 = int(m_lbl.group(3))
        if 1 <= n1 <= 9999 and (not (1900 <= n1 <= 2100) or (prev_page_num is not None and abs(n1 - prev_page_num) <= 2)):
            repl = f"{m_lbl.group(1)}{m_lbl.group(2)}{_fmt_same_pad(m_lbl.group(3), n1 + 1)}"
            return (s[:m_lbl.start()] + repl + s[m_lbl.end():], True)

    # 4. Standalone or decorated Arabic integer: "5", "05", "- 5 -", "| 5 |", "(5)", "[5]", "5."
    m_solo = re.match(r'^([-–—|•(\[\s]{0,12})(\d{1,4})([-–—|•)\].\s]{0,12})$', s)
    if m_solo:
        n1 = int(m_solo.group(2))
        if 1 <= n1 <= 9999:
            is_year = (1900 <= n1 <= 2100)
            if (not is_year) or (prev_page_num is not None and abs(n1 - prev_page_num) <= 2):
                return (f"{m_solo.group(1)}{_fmt_same_pad(m_solo.group(2), n1 + 1)}{m_solo.group(3)}", True)

    # 5. Standalone Roman numeral (e.g. "ii" -> "iii", "IV" -> "V")
    m_rom = re.match(r'^([-–—|•(\[\s]{0,12})([ivxlcdmIVXLCDM]{1,6})([-–—|•)\]\s]{0,12})$', s)
    if m_rom:
        tok = m_rom.group(2)
        if tok.islower() or tok.isupper():
            r_val = _roman_to_int(tok)
            if r_val is not None and (len(tok) >= 2 or (prev_page_num is not None and r_val == prev_page_num)):
                return (f"{m_rom.group(1)}{_int_to_roman(r_val + 1, lower=tok.islower())}{m_rom.group(3)}", True)

    return (raw_text, False)


def _create_continuation_page_with_chrome(doc, template_page_idx, stats=None, logical_prev_page_num=None, logical_total_pages=None):
    """
    Appends a new continuation page sized to doc[template_page_idx], clones the previous page's
    running header and footer at 1:1 native vector/image fidelity (logos, colored banners, rules,
    badges), and smartly increments any detected header/footer page number in its matching font.
    """
    if len(doc) == 0:
        return doc.new_page(-1, width=595.28, height=841.89)

    tpl_idx = max(0, min(len(doc) - 1, int(template_page_idx)))
    src_page = doc[tpl_idx]
    pw = float(src_page.rect.width)
    ph = float(src_page.rect.height)

    # Detect header/footer chrome zones and resolve embedded font aliases BEFORE mutating doc
    meta = _detect_page_columns_and_margins(src_page)
    hdr_y1 = float(meta.get('header_y1', 0.0) or 0.0)
    ftr_y0 = float(meta.get('footer_y0', ph) or ph)
    try:
        basefont_alias_map, slot_alias_map, _ = _build_page_font_alias_map(doc, tpl_idx)
    except Exception:
        basefont_alias_map, slot_alias_map = {}, {}

    page_num_offset = int((stats or {}).get('pageNumOffset', 0) or 0)
    prev_pnum = int(logical_prev_page_num) if logical_prev_page_num is not None else (tpl_idx + 1 + page_num_offset)
    prev_total = int(logical_total_pages) if logical_total_pages is not None else int((stats or {}).get('logicalTotalPages') or len(doc))

    # Extract lightweight 1-page snapshot of template page (never serializes the full PDF!)
    tpl_doc = None
    if hdr_y1 > 2.0 or ftr_y0 < ph - 2.0:
        try:
            tpl_doc = pymupdf.open()
            tpl_doc.insert_pdf(doc, from_page=tpl_idx, to_page=tpl_idx)
        except Exception:
            if tpl_doc is not None:
                try:
                    tpl_doc.close()
                except Exception:
                    pass
            tpl_doc = None

    new_page = doc.new_page(-1, width=pw, height=ph)
    if tpl_doc is None:
        return new_page

    try:
        if hdr_y1 > 2.0:
            _stamp_vertical_band_1to1(new_page, tpl_doc, 0, 0.0, hdr_y1, 0.0)
        if ftr_y0 < ph - 2.0:
            _stamp_vertical_band_1to1(new_page, tpl_doc, 0, ftr_y0, ph, ftr_y0)

        # Collect small filled vector boxes/badges in header/footer zones so incremented numbers stay centered inside badges
        chrome_badges = []
        try:
            for _d in (new_page.get_drawings() or []):
                _dr = _d.get("rect")
                if not _dr or _d.get("fill") is None:
                    continue
                _dw, _dh = float(_dr.x1) - float(_dr.x0), float(_dr.y1) - float(_dr.y0)
                if 12.0 <= _dw <= 120.0 and 12.0 <= _dh <= 64.0:
                    if float(_dr.y1) <= hdr_y1 + 4.0 or float(_dr.y0) >= ftr_y0 - 4.0:
                        chrome_badges.append(pymupdf.Rect(_dr))
        except Exception:
            chrome_badges = []

        # Scan cloned header & footer text lines for page numbers and prepare surgical text-only updates
        pnum_updates = []
        try:
            td = new_page.get_text("dict") or {}
            for blk in td.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    lb = ln.get("bbox")
                    if not lb or len(lb) < 4:
                        continue
                    in_hdr = (hdr_y1 > 2.0 and float(lb[3]) <= hdr_y1 + 3.0)
                    in_ftr = (ftr_y0 < ph - 2.0 and float(lb[1]) >= ftr_y0 - 3.0)
                    if not (in_hdr or in_ftr):
                        continue
                    vis_spans = [sp for sp in (ln.get("spans") or []) if sp.get("render_mode", 0) != 3 and str(sp.get("text", "")).strip()]
                    if not vis_spans:
                        continue
                    line_txt = "".join(str(sp.get("text", "")) for sp in vis_spans)
                    new_line_txt, matched = _increment_page_number_text(line_txt, prev_page_num=prev_pnum, prev_total_pages=prev_total)
                    if not matched or new_line_txt == line_txt:
                        continue
                    # Pick dominant non-whitespace span for style
                    dom_sp = max(vis_spans, key=lambda sp: len(str(sp.get("text", "")).strip()))
                    # Tight bbox covering only non-whitespace spans so trailing empty space doesn't skew centering
                    sx0 = min(float(sp["bbox"][0]) for sp in vis_spans if sp.get("bbox"))
                    sy0 = min(float(sp["bbox"][1]) for sp in vis_spans if sp.get("bbox"))
                    sx1 = max(float(sp["bbox"][2]) for sp in vis_spans if sp.get("bbox"))
                    sy1 = max(float(sp["bbox"][3]) for sp in vis_spans if sp.get("bbox"))
                    raw_fn = str(dom_sp.get("font") or "helv")
                    f_alias = basefont_alias_map.get(raw_fn) or basefont_alias_map.get(raw_fn.lower())
                    if f_alias is None and _is_synthetic_pdf_font_name(raw_fn):
                        tail_slot = raw_fn.split('+')[-1].strip()
                        f_alias = slot_alias_map.get(tail_slot) or slot_alias_map.get(tail_slot.lower())
                    resolved_fn = (f_alias.get("fontName") or f_alias.get("cleanFamily") or raw_fn) if f_alias else raw_fn
                    fl = int(dom_sp.get("flags", 0) or 0)
                    is_b = bool(fl & 16) or ('bold' in resolved_fn.lower()) or bool(f_alias and f_alias.get("isBold"))
                    is_i = bool(fl & 2) or ('italic' in resolved_fn.lower() or 'oblique' in resolved_fn.lower()) or bool(f_alias and f_alias.get("isItalic"))
                    sz = max(6.0, min(36.0, float(dom_sp.get("size", 10.0) or 10.0)))
                    ci = int(dom_sp.get("color", 0) or 0)
                    col = (((ci >> 16) & 255) / 255.0, ((ci >> 8) & 255) / 255.0, (ci & 255) / 255.0)
                    orig_pt = dom_sp.get("origin")
                    base_y = float(orig_pt[1]) if (orig_pt and len(orig_pt) >= 2) else (sy1 - sz * 0.2)
                    pnum_updates.append({
                        'bbox': pymupdf.Rect(sx0, sy0, sx1, sy1),
                        'text': new_line_txt.strip(),
                        'font': resolved_fn,
                        'size': sz,
                        'is_b': is_b,
                        'is_i': is_i,
                        'color': col,
                        'base_y': base_y,
                    })
        except Exception as ex_pn:
            log_diagnostic_exception("Scanning continuation chrome page numbers", "_create_continuation_page_with_chrome", ex_pn)

        if pnum_updates:
            for pu in pnum_updates:
                rb = pu['bbox']
                new_page.add_redact_annot(
                    pymupdf.Rect(max(0.0, rb.x0 - 1.2), max(0.0, rb.y0 - 0.8), min(pw, rb.x1 + 1.2), min(ph, rb.y1 + 0.8)),
                    fill=None,
                )
            no_gfx_pn = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
            new_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=no_gfx_pn)

            for pu in pnum_updates:
                rb = pu['bbox']
                fn_alias, f_obj_pn, f_path_pn = resolve_document_font(doc, new_page, pu['font'], pu['is_b'], pu['is_i'], embed_on_page=True)
                try:
                    if f_obj_pn is not None:
                        new_w = float(f_obj_pn.text_length(pu['text'], fontsize=pu['size']))
                    else:
                        new_w = float(pymupdf.get_text_length(pu['text'], fontname=fn_alias, fontsize=pu['size']))
                except Exception:
                    new_w = len(pu['text']) * pu['size'] * 0.55

                # Keep incremented number neatly aligned (centered inside badge, or preserving right/center/left alignment)
                enclosing_badge = None
                for br in chrome_badges:
                    if br.contains(pymupdf.Point(0.5 * (rb.x0 + rb.x1), 0.5 * (rb.y0 + rb.y1))):
                        enclosing_badge = br
                        break
                if enclosing_badge is not None:
                    # Preserve badge internal alignment while preventing right-edge overflow when digits grow (e.g. 9 -> 10)
                    right_pad = max(2.0, enclosing_badge.x1 - rb.x1)
                    if right_pad <= 10.0 and (enclosing_badge.x1 - right_pad - new_w) >= enclosing_badge.x0 + 2.0:
                        draw_x = enclosing_badge.x1 - right_pad - new_w
                    else:
                        draw_x = max(enclosing_badge.x0 + 2.0, 0.5 * (enclosing_badge.x0 + enclosing_badge.x1) - 0.5 * new_w)
                elif rb.x0 > pw * 0.65:
                    draw_x = max(12.0, rb.x1 - new_w)
                elif abs(0.5 * (rb.x0 + rb.x1) - 0.5 * pw) <= pw * 0.14:
                    draw_x = max(12.0, 0.5 * (rb.x0 + rb.x1) - 0.5 * new_w)
                else:
                    draw_x = rb.x0

                ins_kw = {
                    'fontsize': pu['size'],
                    'fontname': fn_alias,
                    'color': pu['color'],
                    'overlay': True,
                }
                if f_path_pn:
                    ins_kw['fontfile'] = f_path_pn
                try:
                    new_page.insert_text(pymupdf.Point(draw_x, pu['base_y']), pu['text'], **ins_kw)
                except Exception:
                    fb = 'hebi' if (pu['is_b'] and pu['is_i']) else ('hebo' if pu['is_b'] else ('heit' if pu['is_i'] else 'helv'))
                    new_page.insert_text(pymupdf.Point(draw_x, pu['base_y']), pu['text'], fontsize=pu['size'], fontname=fb, color=pu['color'], overlay=True)
    finally:
        try:
            tpl_doc.close()
        except Exception:
            pass

    return new_page


def _push_page_content_down_recursive(doc, page_idx, split_y, target_clear_y, top_margin=40.0, bottom_margin=40.0, stats=None, depth=0, max_depth=25, active_col=None, keep_with_next=True):
    """
    Recursively shifts existing page text, embedded images, drawings, and hyperlinks down to
    keep [split_y, target_clear_y] clear without altering any font, style, size, or image quality.
    - Trap 1: Scopes horizontal redaction & stamping to active_col on multi-column layouts so adjacent
      columns and sidebars are never accidentally shifted!
    - Trap 2: Splits multi-line paragraphs cleanly at split_y without moving lines above the cursor!
    - Item 5: Enforces Keep-With-Next heading protection so headings never stay orphaned at page bottom
      when their section body overflows onto page_idx + 1!
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('overflowPagesAdded', 0)
    stats.setdefault('bandsMoved', 0)
    stats.setdefault('linksMoved', 0)
    stats.setdefault('headingsKeptWithNext', 0)
    if depth >= max_depth or page_idx < 0:
        return stats
    while page_idx >= len(doc):
        _create_continuation_page_with_chrome(doc, len(doc) - 1, stats=stats)
        stats['overflowPagesAdded'] += 1

    page = doc[page_idx]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    max_y = max(top_margin + 40.0, ph - float(bottom_margin))
    col_narrow = bool(active_col and (float(active_col[1]) - float(active_col[0])) < pw * 0.85)
    erase_x0 = max(0.0, float(active_col[0])) if col_narrow else 0.0
    erase_x1 = min(pw, float(active_col[1])) if col_narrow else pw

    # Collect scoped indivisible visual bands with Trap 1 X-scoping & Trap 2 mid-paragraph split!
    all_bands = _collect_scoped_vertical_bands(
        page, min_y=0.0, max_y=max_y + 2.0, split_at_y=split_y, active_col=(erase_x0, erase_x1) if col_narrow else None
    )
    if not all_bands:
        return stats

    # Split into untouched bands strictly above split_y vs candidate moving bands at/below split_y
    above_bands = [b for b in all_bands if (0.5 * (b['y0'] + b['y1'])) < split_y and b['y1'] <= split_y + 2.0]
    moving_bands = [b for b in all_bands if b not in above_bands]
    if not moving_bands:
        return stats

    # Trap 1 barrier: If scoped to a narrow column and we hit a full-width barrier below,
    # check if our shift would collide with it; if so, widen to full width from the barrier downward (handled cleanly by separating!).
    barrier_band = None
    if col_narrow:
        col_only_moving = []
        for b in moving_bands:
            if b.get('is_full_width'):
                barrier_band = b
                break
            col_only_moving.append(b)
        moving_bands = col_only_moving
        if not moving_bands:
            return stats

    first_moving_y0 = moving_bands[0]['y0']
    if first_moving_y0 >= target_clear_y - 0.5:
        # Already enough blank vertical space on this page — stop recursion here!
        return stats

    shift_dy = float(target_clear_y) - float(first_moving_y0)
    if shift_dy <= 0.5:
        return stats

    # Effective page/column floor for stay_bands
    eff_max_y = min(max_y, barrier_band['y0'] - 4.0) if barrier_band else max_y

    # Partition moving_bands cleanly into bands that still fit vs bands that overflow
    stay_bands = []
    overflow_bands = []
    for b in moving_bands:
        if not overflow_bands and (b['y1'] + shift_dy) <= (eff_max_y + 1.0):
            stay_bands.append(b)
        else:
            overflow_bands.append(b)

    # Item 5: Keep-With-Next Heading Protection!
    # Never leave a heading stranded at the bottom of stay_bands when its following paragraph overflows to Page N+1!
    if keep_with_next and overflow_bands and stay_bands and not barrier_band:
        while stay_bands and stay_bands[-1].get('is_heading') and (len(stay_bands) > 1 or above_bands):
            orphan_hdr = stay_bands.pop()
            overflow_bands.insert(0, orphan_hdr)
            stats['headingsKeptWithNext'] += 1

    # Snapshot unmodified doc bytes BEFORE redacting moving bands on page_idx
    snap_bytes = doc.tobytes(garbage=0)
    snap_doc = pymupdf.open(stream=snap_bytes, filetype="pdf")
    try:
        above_floor = (above_bands[-1]['y1'] + 0.5) if above_bands else 0.0
        # Trap 3: Inset top edge safely so we NEVER clip descenders of the line immediately above!
        erase_y0 = max(above_floor, first_moving_y0 - 0.6)
        # Never clip into barrier_band or running footer
        erase_y1_cap = (barrier_band['y0'] - 0.6) if barrier_band else (max_y + 6.0)
        erase_y1 = min(erase_y1_cap, moving_bands[-1]['y1'] + 5.5)

        # Capture hyperlinks inside moving region before redaction
        stay_links = []
        ov_links = []
        stay_max_y1 = (stay_bands[-1]['y1'] + 1.0) if stay_bands else erase_y0
        try:
            for lnk in list(page.get_links() or []):
                lf = lnk.get('from')
                if not lf:
                    continue
                lr = pymupdf.Rect(lf)
                cx = 0.5 * (lr.x0 + lr.x1)
                cy = 0.5 * (lr.y0 + lr.y1)
                if erase_y0 <= cy <= erase_y1 and (erase_x0 - 1.0) <= cx <= (erase_x1 + 1.0):
                    if stay_bands and cy <= stay_max_y1:
                        stay_links.append(dict(lnk))
                    else:
                        ov_links.append(dict(lnk))
                    page.delete_link(lnk)
        except Exception:
            pass

        # Identify strictly in-band moving body images BEFORE redacting, while protecting ALL full-page
        # covers, letterheads, header logos, footers, adjacent columns, and tall sidebar graphics!
        pg_area_p = max(1.0, pw * ph)
        static_img_xrefs = set()
        moving_img_xrefs = set()
        try:
            for im in (page.get_image_info(xrefs=True) or []):
                if _is_ghost_deleted_image(im):
                    continue
                xr = im.get("xref")
                ib = im.get("bbox")
                if not xr or not ib or len(ib) < 4:
                    continue
                iw = max(0.0, float(ib[2]) - float(ib[0]))
                ih = max(0.0, float(ib[3]) - float(ib[1]))
                area_ratio = (iw * ih) / pg_area_p
                outside_region = (
                    area_ratio >= 0.50
                    or float(ib[1]) < erase_y0 - 4.0
                    or float(ib[3]) > erase_y1 + 4.0
                    or float(ib[0]) < erase_x0 - 4.0
                    or float(ib[2]) > erase_x1 + 4.0
                )
                if outside_region:
                    static_img_xrefs.add(int(xr))
                else:
                    moving_img_xrefs.add(int(xr))
            moving_img_xrefs -= static_img_xrefs
        except Exception:
            moving_img_xrefs = set()

        # Erase ONLY moving text & covered vector graphics within [erase_x0, erase_y0, erase_x1, erase_y1]
        erase_rect = pymupdf.Rect(erase_x0, erase_y0, erase_x1, erase_y1)
        page.add_redact_annot(erase_rect, fill=None)
        gfx_mode = (
            getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
            if col_narrow
            else getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
        )
        if gfx_mode is not None:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=gfx_mode)
        else:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)

        # Remove ONLY the strictly moving body images from their old positions so they don't duplicate
        for m_xr in moving_img_xrefs:
            try:
                page.delete_image(m_xr)
            except Exception:
                pass

        # Re-stamp stay_bands shifted down by +shift_dy at exact 1:1 fidelity
        if stay_bands:
            s_y0 = max(above_floor, stay_bands[0]['y0'] - 0.5)
            s_y1 = min(erase_y1_cap, stay_bands[-1]['y1'] + 0.5)
            if overflow_bands:
                s_y1 = min(s_y1, max(s_y0 + 1.0, (stay_bands[-1]['y1'] + overflow_bands[0]['y0']) * 0.5))
            _stamp_vertical_band_1to1(
                page, snap_doc, page_idx, s_y0, s_y1, s_y0 + shift_dy,
                clip_x0=erase_x0, clip_x1=erase_x1, dst_x0=erase_x0
            )
            for lnk in stay_links:
                try:
                    lf = pymupdf.Rect(lnk['from'])
                    nl = dict(lnk)
                    nl['from'] = pymupdf.Rect(lf.x0, lf.y0 + shift_dy, lf.x1, lf.y1 + shift_dy)
                    page.insert_link(nl)
                    stats['linksMoved'] += 1
                except Exception:
                    pass

        if (page_idx + 1) not in stats['pagesShifted']:
            stats['pagesShifted'].append(page_idx + 1)
        stats['bandsMoved'] += len(moving_bands)

        # If a narrow column overflowed into a full-width barrier on the SAME page, push the barrier down first
        # and then stamp the column overflow cleanly above the shifted barrier!
        if overflow_bands and barrier_band:
            ov_h = (overflow_bands[-1]['y1'] - overflow_bands[0]['y0']) + 6.0
            ov_target_clear = (stay_bands[-1]['y1'] + shift_dy + ov_h + 6.0) if stay_bands else (target_clear_y + ov_h + 4.0)
            _push_page_content_down_recursive(
                doc, page_idx,
                split_y=barrier_band['y0'] - 1.0,
                target_clear_y=ov_target_clear,
                top_margin=top_margin, bottom_margin=bottom_margin,
                stats=stats, depth=depth + 1, max_depth=max_depth,
                active_col=None, keep_with_next=keep_with_next,
            )
            page = doc[page_idx]
            ov_dst_y0 = (stay_bands[-1]['y1'] + shift_dy + 4.0) if stay_bands else target_clear_y
            ov_y0 = max(above_floor, overflow_bands[0]['y0'] - 0.5)
            ov_y1 = min(erase_y1_cap, overflow_bands[-1]['y1'] + 0.5)
            _stamp_vertical_band_1to1(
                page, snap_doc, page_idx, ov_y0, ov_y1, ov_dst_y0,
                clip_x0=erase_x0, clip_x1=erase_x1, dst_x0=erase_x0
            )
        elif overflow_bands:
            # Recursively push overflow_bands onto page_idx + 1 (chunking if taller than 1 full body height!)
            max_body_h = max(60.0, max_y - top_margin)
            ov_groups = []
            cur_g = [overflow_bands[0]]
            for b in overflow_bands[1:]:
                if (b['y1'] - cur_g[0]['y0']) <= max_body_h:
                    cur_g.append(b)
                else:
                    ov_groups.append(cur_g)
                    cur_g = [b]
            ov_groups.append(cur_g)

            for g in reversed(ov_groups):
                g_y0 = max(above_floor, g[0]['y0'] - 0.5)
                g_y1 = min(ph, g[-1]['y1'] + 0.5)
                g_h = max(1.0, g_y1 - g_y0)

                if (page_idx + 1) >= len(doc):
                    _create_continuation_page_with_chrome(doc, page_idx, stats=stats)
                    stats['overflowPagesAdded'] += 1

                _push_page_content_down_recursive(
                    doc,
                    page_idx + 1,
                    split_y=top_margin - 6.0,
                    target_clear_y=top_margin + g_h + 8.0,
                    top_margin=top_margin,
                    bottom_margin=bottom_margin,
                    stats=stats,
                    depth=depth + 1,
                    max_depth=max_depth,
                    active_col=(erase_x0, erase_x1) if col_narrow else None,
                    keep_with_next=keep_with_next,
                )

                next_page = doc[page_idx + 1]
                _stamp_vertical_band_1to1(
                    next_page, snap_doc, page_idx, g_y0, g_y1, top_margin,
                    clip_x0=erase_x0, clip_x1=erase_x1, dst_x0=erase_x0
                )
                dy_ov = top_margin - g_y0
                for lnk in ov_links:
                    try:
                        lf = pymupdf.Rect(lnk['from'])
                        cy = 0.5 * (lf.y0 + lf.y1)
                        if (g_y0 - 2.0) <= cy <= (g_y1 + 2.0):
                            nl = dict(lnk)
                            nl['from'] = pymupdf.Rect(lf.x0, lf.y0 + dy_ov, lf.x1, lf.y1 + dy_ov)
                            next_page.insert_link(nl)
                            stats['linksMoved'] += 1
                    except Exception:
                        pass
    finally:
        snap_doc.close()

    return stats


def _pull_page_content_up_recursive(doc, page_idx, from_y, target_y, top_margin=42.0, bottom_margin=42.0, active_col=None, cross_page=True, stats=None, depth=0, max_depth=12):
    """
    Pulls existing page bands at/below from_y smoothly UP to target_y at 1:1 native PDF vector fidelity
    (Item 7: Delete Line / Backspace Shrink / Close Vacant Space & Item 5: Align Paragraphs With Heading).
    - Trap 1: Scopes horizontal redaction & stamping to active_col on multi-column layouts.
    - Trap 2: Splits cleanly at from_y so lines above the gap remain untouched.
    - Trap 3: Insets redaction boundaries safely and preserves full-page covers/headers/footers.
    - Item 5: When cross_page=True and bottom space opens up on page_idx, pulls fitting bands from
      page_idx + 1 cleanly WITHOUT ever leaving a heading orphaned at the bottom of page_idx!
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('overflowPagesAdded', 0)
    stats.setdefault('bandsMoved', 0)
    stats.setdefault('linksMoved', 0)
    stats.setdefault('crossPagePulled', 0)
    if depth >= max_depth or page_idx < 0 or page_idx >= len(doc):
        return stats

    page = doc[page_idx]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    max_y = max(top_margin + 40.0, ph - float(bottom_margin))
    col_narrow = bool(active_col and (float(active_col[1]) - float(active_col[0])) < pw * 0.85)
    erase_x0 = max(0.0, float(active_col[0])) if col_narrow else 0.0
    erase_x1 = min(pw, float(active_col[1])) if col_narrow else pw

    all_bands = _collect_scoped_vertical_bands(
        page, min_y=0.0, max_y=max_y + 2.0, split_at_y=from_y, active_col=(erase_x0, erase_x1) if col_narrow else None
    )

    above_bands = [b for b in all_bands if (0.5 * (b['y0'] + b['y1'])) < from_y and b['y1'] <= from_y + 2.0]
    moving_bands = [b for b in all_bands if b not in above_bands]

    # Trap 1: Stop before any full-width barrier if scoped to a narrow column
    barrier_band = None
    if col_narrow and moving_bands:
        col_moving = []
        for b in moving_bands:
            if b.get('is_full_width'):
                barrier_band = b
                break
            col_moving.append(b)
        moving_bands = col_moving

    above_floor = (above_bands[-1]['y1'] + 1.0) if above_bands else top_margin
    safe_target_y = max(above_floor, float(target_y))
    new_last_y1 = above_bands[-1]['y1'] if above_bands else safe_target_y

    if moving_bands:
        first_moving_y0 = moving_bands[0]['y0']
        shift_up = first_moving_y0 - safe_target_y
        if shift_up > 0.5:
            snap_bytes = doc.tobytes(garbage=0)
            snap_doc = pymupdf.open(stream=snap_bytes, filetype="pdf")
            try:
                erase_y0 = max(above_floor - 0.3, first_moving_y0 - 0.6)
                erase_y1_cap = (barrier_band['y0'] - 0.6) if barrier_band else (max_y + 5.0)
                erase_y1 = min(erase_y1_cap, moving_bands[-1]['y1'] + 4.5)

                moved_links = []
                try:
                    for lnk in list(page.get_links() or []):
                        lf = lnk.get('from')
                        if not lf:
                            continue
                        lr = pymupdf.Rect(lf)
                        cx, cy = 0.5 * (lr.x0 + lr.x1), 0.5 * (lr.y0 + lr.y1)
                        if erase_y0 <= cy <= erase_y1 and (erase_x0 - 1.0) <= cx <= (erase_x1 + 1.0):
                            moved_links.append(dict(lnk))
                            page.delete_link(lnk)
                except Exception:
                    pass

                pg_area_p = max(1.0, pw * ph)
                static_img_xrefs = set()
                moving_img_xrefs = set()
                try:
                    for im in (page.get_image_info(xrefs=True) or []):
                        if _is_ghost_deleted_image(im):
                            continue
                        xr = im.get("xref")
                        ib = im.get("bbox")
                        if not xr or not ib or len(ib) < 4:
                            continue
                        iw, ih = max(0.0, float(ib[2]) - float(ib[0])), max(0.0, float(ib[3]) - float(ib[1]))
                        outside = (
                            ((iw * ih) / pg_area_p) >= 0.50
                            or float(ib[1]) < erase_y0 - 4.0
                            or float(ib[3]) > erase_y1 + 4.0
                            or float(ib[0]) < erase_x0 - 4.0
                            or float(ib[2]) > erase_x1 + 4.0
                        )
                        if outside:
                            static_img_xrefs.add(int(xr))
                        else:
                            moving_img_xrefs.add(int(xr))
                    moving_img_xrefs -= static_img_xrefs
                except Exception:
                    moving_img_xrefs = set()

                page.add_redact_annot(pymupdf.Rect(erase_x0, erase_y0, erase_x1, erase_y1), fill=None)
                gfx_mode = (
                    getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
                    if col_narrow
                    else getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
                )
                if gfx_mode is not None:
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=gfx_mode)
                else:
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)

                for m_xr in moving_img_xrefs:
                    try:
                        page.delete_image(m_xr)
                    except Exception:
                        pass

                s_y0 = max(above_floor - 0.3, moving_bands[0]['y0'] - 0.5)
                s_y1 = min(erase_y1_cap, moving_bands[-1]['y1'] + 0.5)
                dst_y0 = max(top_margin - 2.0, s_y0 - shift_up)
                _stamp_vertical_band_1to1(
                    page, snap_doc, page_idx, s_y0, s_y1, dst_y0,
                    clip_x0=erase_x0, clip_x1=erase_x1, dst_x0=erase_x0
                )
                actual_dy = dst_y0 - s_y0
                for lnk in moved_links:
                    try:
                        lf = pymupdf.Rect(lnk['from'])
                        nl = dict(lnk)
                        nl['from'] = pymupdf.Rect(lf.x0, lf.y0 + actual_dy, lf.x1, lf.y1 + actual_dy)
                        page.insert_link(nl)
                        stats['linksMoved'] += 1
                    except Exception:
                        pass

                new_last_y1 = dst_y0 + (s_y1 - s_y0)
                if (page_idx + 1) not in stats['pagesShifted']:
                    stats['pagesShifted'].append(page_idx + 1)
                stats['bandsMoved'] += len(moving_bands)
            finally:
                snap_doc.close()
        else:
            new_last_y1 = moving_bands[-1]['y1']

    # Cross-page pull-up: if room opened at bottom of page_idx, pull fitting top bands from page_idx + 1
    if cross_page and (not barrier_band) and (page_idx + 1) < len(doc):
        next_page = doc[page_idx + 1]
        next_meta = _detect_page_columns_and_margins(next_page)
        next_top_m = float(next_meta.get('top_margin', top_margin))
        next_bot_m = float(next_meta.get('bottom_margin', bottom_margin))
        next_max_y = max(next_top_m + 40.0, float(next_page.rect.height) - next_bot_m)

        # Do not pull content off a full-page cover/illustration page
        next_is_cover = False
        try:
            n_area = max(1.0, float(next_page.rect.width * next_page.rect.height))
            for im in (next_page.get_image_info(xrefs=True) or []):
                if _is_ghost_deleted_image(im):
                    continue
                ib = im.get("bbox")
                if ib and ((float(ib[2]) - float(ib[0])) * (float(ib[3]) - float(ib[1]))) / n_area >= 0.50:
                    next_is_cover = True
                    break
        except Exception:
            pass

        if not next_is_cover:
            next_bands = _collect_scoped_vertical_bands(
                next_page, min_y=next_top_m - 6.0, max_y=next_max_y + 2.0,
                active_col=(erase_x0, erase_x1) if col_narrow else None,
                body_median_size=next_meta.get('body_median_size'),
            )
            if next_bands:
                dst_start_y = max(top_margin, new_last_y1 + 6.0)
                avail_h = max_y - dst_start_y
                pull_subset = []
                base_y0 = next_bands[0]['y0']
                for nb in next_bands:
                    if (nb['y1'] - base_y0) <= avail_h - 4.0:
                        pull_subset.append(nb)
                    else:
                        break
                # Item 5 Keep-With-Next guard: NEVER pull a heading onto bottom of page_idx without its content!
                while pull_subset and pull_subset[-1].get('is_heading') and len(pull_subset) < len(next_bands):
                    pull_subset.pop()

                if pull_subset:
                    p_y0 = max(next_top_m - 4.0, pull_subset[0]['y0'] - 0.5)
                    p_y1 = min(next_max_y + 2.0, pull_subset[-1]['y1'] + 0.5)
                    snap_b2 = doc.tobytes(garbage=0)
                    snap_d2 = pymupdf.open(stream=snap_b2, filetype="pdf")
                    try:
                        # Stamp pulled bands onto bottom of page_idx
                        _stamp_vertical_band_1to1(
                            page, snap_d2, page_idx + 1, p_y0, p_y1, dst_start_y,
                            clip_x0=erase_x0, clip_x1=erase_x1, dst_x0=erase_x0
                        )
                        # Erase pulled bands from top of page_idx + 1
                        next_page.add_redact_annot(pymupdf.Rect(erase_x0, p_y0, erase_x1, p_y1 + 0.6), fill=None)
                        gfx_m2 = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
                        if gfx_m2 is not None:
                            next_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=gfx_m2)
                        else:
                            next_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
                        # Delete moved body images on next_page
                        try:
                            n_area = max(1.0, float(next_page.rect.width * next_page.rect.height))
                            for im in (next_page.get_image_info(xrefs=True) or []):
                                if _is_ghost_deleted_image(im):
                                    continue
                                xr, ib = im.get("xref"), im.get("bbox")
                                if not xr or not ib:
                                    continue
                                iw, ih = float(ib[2]) - float(ib[0]), float(ib[3]) - float(ib[1])
                                if ((iw * ih) / n_area) < 0.50 and float(ib[1]) >= p_y0 - 4.0 and float(ib[3]) <= p_y1 + 4.0:
                                    if float(ib[0]) >= erase_x0 - 4.0 and float(ib[2]) <= erase_x1 + 4.0:
                                        next_page.delete_image(int(xr))
                        except Exception:
                            pass
                        # Move links in pulled bands
                        dy_cp = dst_start_y - p_y0
                        try:
                            for lnk in list(next_page.get_links() or []):
                                lf = lnk.get('from')
                                if not lf:
                                    continue
                                lr = pymupdf.Rect(lf)
                                cy = 0.5 * (lr.y0 + lr.y1)
                                if p_y0 - 1.0 <= cy <= p_y1 + 1.0:
                                    nl = dict(lnk)
                                    nl['from'] = pymupdf.Rect(lr.x0, lr.y0 + dy_cp, lr.x1, lr.y1 + dy_cp)
                                    page.insert_link(nl)
                                    next_page.delete_link(lnk)
                                    stats['linksMoved'] += 1
                        except Exception:
                            pass

                        if (page_idx + 1) not in stats['pagesShifted']:
                            stats['pagesShifted'].append(page_idx + 1)
                        if (page_idx + 2) not in stats['pagesShifted']:
                            stats['pagesShifted'].append(page_idx + 2)
                        stats['crossPagePulled'] += len(pull_subset)
                        stats['bandsMoved'] += len(pull_subset)
                    finally:
                        snap_d2.close()

                    # Recursively close the gap left at top of page_idx + 1!
                    _pull_page_content_up_recursive(
                        doc, page_idx + 1,
                        from_y=p_y1 + 0.5,
                        target_y=next_top_m,
                        top_margin=next_top_m,
                        bottom_margin=next_bot_m,
                        active_col=active_col,
                        cross_page=cross_page,
                        stats=stats,
                        depth=depth + 1,
                        max_depth=max_depth,
                    )

    return stats


def _reflow_push_down(doc, page_idx, split_y, delta_y=16.0, line_bbox=None, stats=None):
    """
    Item 6 (Option 1 — Shift+Enter / Push Down):
    Inserts a vertical gap of delta_y points right at split_y (splitting paragraphs cleanly per Trap 2,
    scoping to active column per Trap 1, and protecting headings per Item 5).
    """
    if stats is None:
        stats = {}
    page = doc[page_idx]
    meta = _detect_page_columns_and_margins(page, line_bbox)
    top_m = float(meta['top_margin'])
    bot_m = float(meta['bottom_margin'])
    active_col = meta['active_col'] if meta['is_multi_column'] else None
    gap = max(4.0, min(400.0, float(delta_y or 16.0)))
    # Clamp split_y below running header zone so pushing near top of body NEVER slices header logos/rules
    sy = max(top_m - 0.5, float(split_y))

    # Find exact top of the first band at/below sy so we shift by exactly +gap points!
    bands = _collect_scoped_vertical_bands(
        page, min_y=0.0, max_y=float(page.rect.height) - bot_m + 2.0,
        split_at_y=sy, active_col=active_col, body_median_size=meta['body_median_size']
    )
    moving = [b for b in bands if not ((0.5 * (b['y0'] + b['y1'])) < sy and b['y1'] <= sy + 2.0)]
    if not moving:
        return stats
    target_clear_y = moving[0]['y0'] + gap
    return _push_page_content_down_recursive(
        doc, page_idx,
        split_y=sy,
        target_clear_y=target_clear_y,
        top_margin=top_m,
        bottom_margin=bot_m,
        stats=stats,
        active_col=active_col,
        keep_with_next=True,
    )


def _reflow_delete_line(doc, page_idx, line_bbox, pull_up=True, cross_page=False, stats=None):
    """
    Item 7 (Option 1 — Delete Line):
    Redacts the targeted text line with Trap 3 vertical inset (0.5pt-0.8pt) + PDF_REDACT_IMAGE_NONE
    + PDF_REDACT_LINE_ART_NONE so adjacent ascenders/descenders and background boxes are never clipped,
    then pulls subsequent column bands UP cleanly to fill the deleted line's vertical height!
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('bandsMoved', 0)
    stats.setdefault('linesDeleted', 0)

    page = doc[page_idx]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    meta = _detect_page_columns_and_margins(page, line_bbox)
    top_m = float(meta['top_margin'])
    bot_m = float(meta['bottom_margin'])
    active_col = meta['active_col'] if meta['is_multi_column'] else None

    lx0, ly0, lx1, ly1 = [float(v) for v in line_bbox[:4]]
    lh = max(4.0, ly1 - ly0)
    # Trap 3 vertical inset (0.5pt-0.85pt clamped for tiny fonts)
    v_inset = min(0.85, max(0.45, lh * 0.08))
    if active_col:
        rx0, rx1 = max(0.0, active_col[0]), min(pw, active_col[1])
    else:
        rx0, rx1 = max(0.0, min(lx0 - 1.0, meta['body_left'] - 4.0)), min(pw, max(lx1 + 1.0, meta['body_right'] + 4.0))

    # Redact ONLY text on that exact line (protecting images, borders, background fills, and adjacent lines!)
    redact_r = pymupdf.Rect(rx0, ly0 + v_inset, rx1, max(ly0 + v_inset + 0.5, ly1 - v_inset))
    page.add_redact_annot(redact_r, fill=None)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0),
    )

    # Remove any hyperlink whose center was on the deleted line
    try:
        for lnk in list(page.get_links() or []):
            lf = lnk.get('from')
            if not lf:
                continue
            lr = pymupdf.Rect(lf)
            cx, cy = 0.5 * (lr.x0 + lr.x1), 0.5 * (lr.y0 + lr.y1)
            if ly0 <= cy <= ly1 and rx0 <= cx <= rx1:
                page.delete_link(lnk)
    except Exception:
        pass

    stats['linesDeleted'] += 1
    if (page_idx + 1) not in stats['pagesShifted']:
        stats['pagesShifted'].append(page_idx + 1)

    if pull_up:
        _pull_page_content_up_recursive(
            doc, page_idx,
            from_y=ly1 + 0.4,
            target_y=max(top_m, ly0),
            top_margin=top_m,
            bottom_margin=bot_m,
            active_col=active_col,
            cross_page=cross_page,
            stats=stats,
        )
    return stats


def _reflow_close_gap(doc, page_idx, target_y, line_bbox=None, cross_page=True, stats=None):
    """
    Item 7 & Item 5 (Option 1 — Close Vacant Space / Pull Up):
    Collapses empty vertical whitespace above target_y (or pulls next page's content up when invoked
    in trailing empty space below the last band on page_idx!).
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('bandsMoved', 0)
    stats.setdefault('gapClosedPt', 0.0)

    page = doc[page_idx]
    ph = float(page.rect.height)
    meta = _detect_page_columns_and_margins(page, line_bbox)
    top_m = float(meta['top_margin'])
    bot_m = float(meta['bottom_margin'])
    max_y = max(top_m + 40.0, ph - bot_m)
    active_col = meta['active_col'] if meta['is_multi_column'] else None

    bands = _collect_scoped_vertical_bands(
        page, min_y=0.0, max_y=max_y + 2.0, split_at_y=target_y,
        active_col=active_col, body_median_size=meta['body_median_size']
    )

    ty = float(target_y)
    above = [b for b in bands if b['y1'] <= ty + 2.0 and (0.5 * (b['y0'] + b['y1'])) < ty]
    below = [b for b in bands if b not in above]

    # Case 1: Target band exists on this page with vacant space directly above it
    if below:
        first_below = below[0]
        std_gap = max(4.0, float(meta['body_median_size']) * 0.45)
        desired_y = (above[-1]['y1'] + std_gap) if above else top_m
        vacant = first_below['y0'] - desired_y
        if vacant > 2.0:
            stats['gapClosedPt'] = round(vacant, 2)
            return _pull_page_content_up_recursive(
                doc, page_idx,
                from_y=first_below['y0'] - 0.5,
                target_y=desired_y,
                top_margin=top_m,
                bottom_margin=bot_m,
                active_col=active_col,
                cross_page=cross_page,
                stats=stats,
            )
        # If there's no big gap right above first_below, check if there's an obvious gap right BELOW it
        # (e.g. user clicked a heading that has a large empty gap before its body paragraph!)
        if len(below) >= 2:
            b0, b1 = below[0], below[1]
            std_gap2 = max(4.0, float(meta['body_median_size']) * 0.55)
            vacant_after = b1['y0'] - (b0['y1'] + std_gap2)
            if vacant_after > 3.0:
                stats['gapClosedPt'] = round(vacant_after, 2)
                return _pull_page_content_up_recursive(
                    doc, page_idx,
                    from_y=b1['y0'] - 0.5,
                    target_y=b0['y1'] + std_gap2,
                    top_margin=top_m,
                    bottom_margin=bot_m,
                    active_col=active_col,
                    cross_page=cross_page,
                    stats=stats,
                )

    # Case 2: Trailing blank space on page_idx (or orphaned heading at bottom of page_idx!) -> pull from Page N+1
    if cross_page and (page_idx + 1) < len(doc):
        tail_y = above[-1]['y1'] if above else (below[-1]['y1'] if below else top_m)
        return _pull_page_content_up_recursive(
            doc, page_idx,
            from_y=tail_y + 1.0,
            target_y=tail_y + 1.0,
            top_margin=top_m,
            bottom_margin=bot_m,
            active_col=active_col,
            cross_page=True,
            stats=stats,
        )

    return stats


def _reflow_join_prev_line(doc, page_idx, line_bbox, stats=None):
    """
    Backspace / Join With Previous Line:
    Pulls the selected line backward onto the end of the preceding paragraph line and cleanly
    re-wraps the broken paragraph across [para_left, para_right] with zero text overlap,
    preserving each word's original font, size, bold/italic weight, and RGB color, then shifts
    following page content up if the paragraph becomes shorter.
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('bandsMoved', 0)
    stats.setdefault('linesJoined', 0)
    stats.setdefault('linesSaved', 0)

    page = doc[page_idx]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    meta = _detect_page_columns_and_margins(page, line_bbox)
    top_m = float(meta['top_margin'])
    bot_m = float(meta['bottom_margin'])
    active_col = meta['active_col'] if meta['is_multi_column'] else None
    body_sz = max(7.0, float(meta.get('body_median_size') or 11.0))

    lx0, ly0, lx1, ly1 = [float(v) for v in line_bbox[:4]]
    lcy = 0.5 * (ly0 + ly1)

    # Collect visual text lines within the active column (excluding headers/footers)
    raw_lines = []
    for blk in (page.get_text("dict") or {}).get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            spans = [sp for sp in (ln.get("spans") or []) if str(sp.get("text") or "").strip()]
            if not spans:
                continue
            bb = ln.get("bbox")
            if not bb or len(bb) < 4:
                continue
            x0, y0, x1, y1 = [float(v) for v in bb[:4]]
            if active_col and (x1 < active_col[0] + 2.0 or x0 > active_col[1] - 2.0):
                continue
            raw_lines.append({
                'bbox': [x0, y0, x1, y1],
                'cy': 0.5 * (y0 + y1),
                'h': max(4.0, y1 - y0),
                'spans': spans,
            })

    # Merge fragments sitting on the same visual horizontal line
    raw_lines.sort(key=lambda r: (round(r['cy'], 1), r['bbox'][0]))
    vis_lines = []
    for rl in raw_lines:
        if vis_lines and abs(rl['cy'] - vis_lines[-1]['cy']) <= max(3.5, min(rl['h'], vis_lines[-1]['h']) * 0.45):
            prev = vis_lines[-1]
            prev['bbox'] = [
                min(prev['bbox'][0], rl['bbox'][0]),
                min(prev['bbox'][1], rl['bbox'][1]),
                max(prev['bbox'][2], rl['bbox'][2]),
                max(prev['bbox'][3], rl['bbox'][3]),
            ]
            prev['cy'] = 0.5 * (prev['bbox'][1] + prev['bbox'][3])
            prev['h'] = max(4.0, prev['bbox'][3] - prev['bbox'][1])
            prev['spans'].extend(rl['spans'])
            prev['spans'].sort(key=lambda sp: float((sp.get('bbox') or [0])[0]))
        else:
            vis_lines.append(rl)

    if not vis_lines:
        return stats

    # Identify clicked target line index
    cur_idx = None
    best_dist = 1e9
    for idx_i, vl in enumerate(vis_lines):
        d = abs(vl['cy'] - lcy)
        if d < best_dist and d <= max(10.0, vl['h'] * 1.15):
            best_dist = d
            cur_idx = idx_i
    if cur_idx is None:
        return stats

    # If there is no preceding paragraph line, nudge line left cleanly without overlapping any left text
    if cur_idx == 0:
        _reflow_align_horizontal(doc, page_idx, line_bbox=vis_lines[cur_idx]['bbox'], mode='indent_left', step_pt=18.0, scope='line', stats=stats)
        return stats

    prev_ln = vis_lines[cur_idx - 1]
    cur_ln = vis_lines[cur_idx]
    v_gap = cur_ln['bbox'][1] - prev_ln['bbox'][3]
    max_join_gap = max(36.0, body_sz * 3.4)
    if v_gap > max_join_gap:
        # Large vertical gap -> pull line up cleanly instead of forcing across unrelated sections
        _reflow_close_gap(doc, page_idx, target_y=cur_ln['bbox'][1], line_bbox=cur_ln['bbox'], cross_page=False, stats=stats)
        return stats

    # Collect contiguous paragraph lines from prev_ln onward so re-wrapping fixes the entire broken tail cleanly
    para_lines = [prev_ln, cur_ln]
    # Estimate normal line-to-line step from nearby lines
    step_samples = []
    for k in range(max(1, cur_idx - 3), min(len(vis_lines), cur_idx + 5)):
        dy = vis_lines[k]['bbox'][1] - vis_lines[k - 1]['bbox'][1]
        if 6.0 <= dy <= max(28.0, body_sz * 2.1):
            step_samples.append(dy)
    line_step = sorted(step_samples)[len(step_samples) // 2] if step_samples else max(12.0, prev_ln['h'] * 1.22)
    base_size_ref = float((prev_ln['spans'][0].get('size') if prev_ln['spans'] else body_sz) or body_sz)
    bullet_re = re.compile(r'^\s*(?:[•○■★➤✓\-*]|\d+[\.\)])\s+')

    for nxt_i in range(cur_idx + 1, len(vis_lines)):
        nxt = vis_lines[nxt_i]
        prev_tail = para_lines[-1]
        gap_nxt = nxt['bbox'][1] - prev_tail['bbox'][3]
        if gap_nxt > max(8.5, base_size_ref * 0.85):
            break
        nxt_txt = " ".join(str(sp.get('text') or '').strip() for sp in nxt['spans']).strip()
        if bullet_re.match(nxt_txt):
            break
        nxt_sz = float((nxt['spans'][0].get('size') if nxt['spans'] else base_size_ref) or base_size_ref)
        if abs(nxt_sz - base_size_ref) > max(2.2, base_size_ref * 0.22):
            break
        # Stop if an image intersects between prev_tail and nxt
        para_lines.append(nxt)

    # Determine safe left & right margins for the paragraph (using column/body margins so wrapping matches surrounding lines)
    if active_col:
        para_left = max(active_col[0], min(ln['bbox'][0] for ln in para_lines))
        para_right = min(active_col[1], max(float(meta.get('body_right') or active_col[1]), max(ln['bbox'][2] for ln in para_lines)))
    else:
        para_left = min(ln['bbox'][0] for ln in para_lines)
        para_right = max(float(meta.get('body_right') or (pw - 36.0)), max(ln['bbox'][2] for ln in para_lines))
    max_width = max(80.0, para_right - para_left)

    # Tokenize every line in para_lines into styled word tokens (preserving per-word font, size, color, bold, italic)
    def _int_to_rgb(c_int):
        try:
            ci = int(c_int or 0)
            return (((ci >> 16) & 255) / 255.0, ((ci >> 8) & 255) / 255.0, (ci & 255) / 255.0)
        except Exception:
            return (0.0, 0.0, 0.0)

    word_tokens = []
    for li_idx, pl in enumerate(para_lines):
        for sp in pl['spans']:
            raw_t = str(sp.get('text') or '')
            if not raw_t.strip():
                continue
            f_raw = str(sp.get('font') or 'Helvetica')
            flags = int(sp.get('flags') or 0)
            fl_low = f_raw.lower()
            is_b = bool((flags & 16) or ('bold' in fl_low) or ('black' in fl_low) or ('heavy' in fl_low))
            is_i = bool((flags & 2) or ('italic' in fl_low) or ('oblique' in fl_low))
            sz = max(6.0, min(72.0, float(sp.get('size') or base_size_ref)))
            col_rgb = _int_to_rgb(sp.get('color', 0))
            parts = [w for w in re.split(r'\s+', raw_t.strip()) if w]
            for w in parts:
                # Re-join hyphenated line-break word cleanly if previous line ended with hyphen
                if (
                    word_tokens
                    and li_idx > 0
                    and word_tokens[-1]['from_line'] == li_idx - 1
                    and word_tokens[-1]['text'].endswith('-')
                    and len(word_tokens[-1]['text']) >= 3
                    and w[0].islower()
                ):
                    word_tokens[-1]['text'] = word_tokens[-1]['text'][:-1] + w
                    word_tokens[-1]['from_line'] = li_idx
                else:
                    word_tokens.append({
                        'text': w,
                        'font': f_raw,
                        'size': sz,
                        'color': col_rgb,
                        'is_bold': is_b,
                        'is_italic': is_i,
                        'from_line': li_idx,
                    })

    if not word_tokens:
        return stats

    # Pre-resolve fonts (embed_on_page=False BEFORE redactions so we measure exact widths without losing font resources!)
    font_plan_cache = {}
    def _plan_font(tok):
        key = (tok['font'], tok['is_bold'], tok['is_italic'])
        if key not in font_plan_cache:
            alias, f_obj, f_path = resolve_document_font(doc, None, tok['font'], tok['is_bold'], tok['is_italic'], embed_on_page=False)
            font_plan_cache[key] = (alias, f_obj, f_path)
        return font_plan_cache[key]

    def _measure(tok, txt_s):
        alias, f_obj, _ = _plan_font(tok)
        if f_obj is not None:
            try:
                return float(f_obj.text_length(txt_s, fontsize=tok['size']))
            except Exception:
                pass
        try:
            return float(pymupdf.get_text_length(txt_s, fontname=alias, fontsize=tok['size']))
        except Exception:
            return len(txt_s) * tok['size'] * 0.52

    # Greedily pack tokens into wrapped lines (guaranteed zero horizontal overlap!)
    wrapped_lines = []
    cur_wline = []
    cur_x_used = 0.0
    for tok in word_tokens:
        sp_w = _measure(tok, ' ') if cur_wline else 0.0
        tok_w = _measure(tok, tok['text'])
        if cur_wline and (cur_x_used + sp_w + tok_w) > (max_width + 1.5):
            wrapped_lines.append(cur_wline)
            cur_wline = [tok]
            cur_x_used = tok_w
        else:
            cur_wline.append(tok)
            cur_x_used += sp_w + tok_w
    if cur_wline:
        wrapped_lines.append(cur_wline)

    # Redact ONLY the old paragraph lines using Trap 3 vertical inset (protecting images, graphics, adjacent lines)
    old_last_y1 = para_lines[-1]['bbox'][3]
    for pl in para_lines:
        px0, py0, px1, py1 = pl['bbox']
        v_ins = min(0.85, max(0.42, (py1 - py0) * 0.08))
        rr = pymupdf.Rect(max(0.0, px0 - 1.0), py0 + v_ins, min(pw, px1 + 1.5), max(py0 + v_ins + 0.5, py1 - v_ins))
        page.add_redact_annot(rr, fill=None)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0),
    )

    # Embed needed fonts AFTER apply_redactions so /Resources /Font stays 100% intact
    embedded_aliases = {}
    for key, (alias, f_obj, f_path) in font_plan_cache.items():
        if f_path and os.path.exists(f_path):
            try:
                page.insert_font(fontname=alias, fontfile=f_path, set_simple=False)
                embedded_aliases[key] = alias
            except Exception:
                embedded_aliases[key] = resolve_standard_postscript_font(key[0], key[1], key[2])
        else:
            embedded_aliases[key] = alias

    # Anchor baseline from prev_ln's true origin baseline
    first_origin = None
    for sp in prev_ln['spans']:
        og = sp.get('origin')
        if og and len(og) >= 2:
            first_origin = float(og[1])
            break
    if first_origin is None:
        first_origin = prev_ln['bbox'][3] - base_size_ref * 0.22

    # Render each re-wrapped line with exact non-overlapping X progression
    last_drawn_y1 = prev_ln['bbox'][3]
    for row_i, wline in enumerate(wrapped_lines):
        baseline_y = first_origin + row_i * line_step
        cur_x = para_left
        # Group consecutive tokens with identical style into contiguous strings for crisp kerning
        merged_runs = []
        for tok in wline:
            st_key = (tok['font'], round(tok['size'], 2), tok['color'], tok['is_bold'], tok['is_italic'])
            if merged_runs and merged_runs[-1]['st_key'] == st_key:
                merged_runs[-1]['text'] += ' ' + tok['text']
            else:
                merged_runs.append({'st_key': st_key, 'tok': tok, 'text': tok['text']})

        for r_idx, run in enumerate(merged_runs):
            tok = run['tok']
            f_key = (tok['font'], tok['is_bold'], tok['is_italic'])
            use_alias = embedded_aliases.get(f_key, 'helv')
            draw_txt = (' ' if r_idx > 0 else '') + run['text']
            try:
                page.insert_text(
                    pymupdf.Point(cur_x, baseline_y),
                    draw_txt,
                    fontsize=tok['size'],
                    fontname=use_alias,
                    color=tok['color'],
                    overlay=True,
                )
            except Exception:
                page.insert_text(
                    pymupdf.Point(cur_x, baseline_y),
                    draw_txt,
                    fontsize=tok['size'],
                    fontname='helv',
                    color=tok['color'],
                    overlay=True,
                )
            cur_x += _measure(tok, draw_txt)
        last_drawn_y1 = max(last_drawn_y1, baseline_y + base_size_ref * 0.24)

    lines_saved = len(para_lines) - len(wrapped_lines)
    stats['linesJoined'] = 1
    stats['linesSaved'] = max(0, lines_saved)
    if (page_idx + 1) not in stats['pagesShifted']:
        stats['pagesShifted'].append(page_idx + 1)

    # Pull subsequent page content UP smoothly when joining saved 1+ lines!
    if lines_saved > 0 and (old_last_y1 - last_drawn_y1) > 2.5:
        _pull_page_content_up_recursive(
            doc, page_idx,
            from_y=old_last_y1 + 0.5,
            target_y=last_drawn_y1 + max(3.5, base_size_ref * 0.32),
            top_margin=top_m,
            bottom_margin=bot_m,
            active_col=active_col,
            cross_page=False,
            stats=stats,
        )
    elif lines_saved < 0 and (last_drawn_y1 - old_last_y1) > 2.5:
        # Rarely if font metrics expanded by a line, push content below down safely to prevent overlap!
        _reflow_push_down(
            doc, page_idx,
            split_y=old_last_y1 + 0.5,
            delta_y=(last_drawn_y1 - old_last_y1) + 2.0,
            line_bbox=para_lines[-1]['bbox'],
            stats=stats,
        )

    return stats


def _reflow_align_headings(doc, page_idx, line_bbox=None, stats=None):
    """
    Item 5 (Keep Heading With Content / Fix Floating & Orphaned Headings):
    1. If page_idx has unnatural empty whitespace above its first band (e.g. heading pushed partway down
       top of page after an earlier reflow), pulls the heading + section cleanly up to top_margin!
    2. If page_idx ends with an orphaned heading whose section body sits at the top of page_idx + 1:
       - If heading + first body block from page_idx + 1 fit on page_idx, pulls the body block up.
       - Otherwise, pushes the orphaned heading cleanly down onto top of page_idx + 1 right above its body
         so heading & section are glued together with zero floating gap!
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('bandsMoved', 0)
    stats.setdefault('headingsFixed', 0)
    stats.setdefault('needsNextPage', False)

    page = doc[page_idx]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    meta = _detect_page_columns_and_margins(page, line_bbox)
    top_m = float(meta['top_margin'])
    bot_m = float(meta['bottom_margin'])
    max_y = max(top_m + 40.0, ph - bot_m)
    active_col = meta['active_col'] if meta['is_multi_column'] else None

    bands = _collect_scoped_vertical_bands(
        page, min_y=top_m - 12.0, max_y=max_y + 2.0,
        active_col=active_col, body_median_size=meta['body_median_size']
    )
    if not bands:
        return stats

    # Step 1: Close unnatural top-of-page vacant gap above the first band (if > 18pt below top_margin
    # and not a cover page with a large top banner/cover image)
    has_cover = False
    try:
        pg_area = max(1.0, pw * ph)
        for im in (page.get_image_info(xrefs=True) or []):
            if _is_ghost_deleted_image(im):
                continue
            ib = im.get("bbox")
            if ib and ((float(ib[2]) - float(ib[0])) * (float(ib[3]) - float(ib[1]))) / pg_area >= 0.45:
                has_cover = True
                break
    except Exception:
        pass

    if not has_cover and (bands[0]['y0'] - top_m) >= 18.0:
        _pull_page_content_up_recursive(
            doc, page_idx,
            from_y=bands[0]['y0'] - 0.5,
            target_y=top_m,
            top_margin=top_m,
            bottom_margin=bot_m,
            active_col=active_col,
            cross_page=False,
            stats=stats,
        )
        stats['headingsFixed'] += 1
        bands = _collect_scoped_vertical_bands(
            doc[page_idx], min_y=top_m - 12.0, max_y=max_y + 2.0,
            active_col=active_col, body_median_size=meta['body_median_size']
        )

    # Step 2: Check for orphaned heading at the bottom of page_idx (either the explicitly clicked line
    # or the last band on page_idx)
    if bands and bands[-1].get('is_heading'):
        orphan_hdr = bands[-1]
        if (page_idx + 1) >= len(doc):
            # Signal to Option A single-page caller that we need the multi-page doc to check Page N+1!
            stats['needsNextPage'] = True
            return stats

        next_page = doc[page_idx + 1]
        next_meta = _detect_page_columns_and_margins(next_page)
        next_top_m = float(next_meta['top_margin'])
        next_max_y = max(next_top_m + 40.0, float(next_page.rect.height) - float(next_meta['bottom_margin']))
        next_bands = _collect_scoped_vertical_bands(
            next_page, min_y=next_top_m - 6.0, max_y=next_max_y + 2.0,
            active_col=active_col, body_median_size=next_meta['body_median_size']
        )
        if next_bands and not next_bands[0].get('is_heading'):
            first_next_h = next_bands[0]['y1'] - next_bands[0]['y0']
            avail_below_hdr = max_y - (orphan_hdr['y1'] + 6.0)
            if first_next_h <= avail_below_hdr - 4.0:
                # Fits! Pull first paragraph(s) from Page N+1 up under the heading on Page N!
                _pull_page_content_up_recursive(
                    doc, page_idx,
                    from_y=orphan_hdr['y1'] + 1.0,
                    target_y=orphan_hdr['y1'] + 1.0,
                    top_margin=top_m,
                    bottom_margin=bot_m,
                    active_col=active_col,
                    cross_page=True,
                    stats=stats,
                )
                stats['headingsFixed'] += 1
            else:
                # Doesn't fit on Page N — push the orphaned heading cleanly down to top of Page N+1 right above its body!
                _push_page_content_down_recursive(
                    doc, page_idx,
                    split_y=orphan_hdr['y0'] - 0.5,
                    target_clear_y=max_y + 10.0,
                    top_margin=top_m,
                    bottom_margin=bot_m,
                    stats=stats,
                    active_col=active_col,
                    keep_with_next=False,
                )
                stats['headingsFixed'] += 1

    return stats


def _reflow_align_horizontal(doc, page_idx, line_bbox, mode='left', step_pt=18.0, scope='line', stats=None):
    """
    Item 8 (Horizontal Alignment & Indent — Left / Center / Right / Indent Left / Indent Right):
    - Trap 3: Insets target redaction rect vertically by 0.5pt-0.85pt with PDF_REDACT_IMAGE_NONE &
      PDF_REDACT_LINE_ART_NONE so adjacent lines and background shading/borders are untouched.
    - Trap 4: Uses 1:1 pure vector text stamping (_stamp_vertical_band_1to1 with text_only=True)
      to preserve 100% of original embedded fonts, kerning, bold/italic mixed runs, and colors,
      returning exact new bbox & dx so frontend updates Zustand store without drift!
    """
    if stats is None:
        stats = {}
    stats.setdefault('pagesShifted', [])
    stats.setdefault('bandsMoved', 0)

    page = doc[page_idx]
    pw = float(page.rect.width)
    ph = float(page.rect.height)
    meta = _detect_page_columns_and_margins(page, line_bbox)
    align_left = float(meta['align_left'])
    align_right = float(meta['align_right'])
    col_x0, col_x1 = meta['active_col'] if meta['is_multi_column'] else (0.0, pw)
    lx0, ly0, lx1, ly1 = [float(v) for v in line_bbox[:4]]
    lcy = 0.5 * (ly0 + ly1)

    # Collect exact tight line(s) from page text dict matching the target line (or enclosing paragraph if scope='paragraph')
    target_lines = []
    try:
        td = page.get_text("dict") or {}
        best_blk = None
        best_line_rect = None
        best_dist = 1e9
        for blk in td.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                lb = ln.get("bbox")
                if not lb or len(lb) < 4:
                    continue
                txt = "".join(sp.get("text", "") for sp in ln.get("spans", []) if sp.get("render_mode", 0) != 3).strip()
                if not txt:
                    continue
                if float(lb[0]) >= col_x1 - 1.0 or float(lb[2]) <= col_x0 + 1.0:
                    continue
                cy = 0.5 * (float(lb[1]) + float(lb[3]))
                if abs(cy - lcy) <= max(6.0, (ly1 - ly0) * 0.7):
                    # Prefer line horizontally overlapping line_bbox
                    h_ov = min(float(lb[2]), lx1) - max(float(lb[0]), lx0)
                    dist = abs(cy - lcy) - (50.0 if h_ov > -4.0 else 0.0)
                    if dist < best_dist:
                        best_dist = dist
                        best_blk = blk
                        best_line_rect = [float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])]

        if scope == 'paragraph' and best_blk is not None:
            for ln in best_blk.get("lines", []):
                lb = ln.get("bbox")
                if not lb or len(lb) < 4:
                    continue
                txt = "".join(sp.get("text", "") for sp in ln.get("spans", []) if sp.get("render_mode", 0) != 3).strip()
                if txt:
                    target_lines.append([float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])])
        elif best_line_rect is not None:
            # Merge any same-row spans inside the same column so the whole visual line moves cleanly together
            row_x0, row_y0, row_x1, row_y1 = best_line_rect
            row_cy = 0.5 * (row_y0 + row_y1)
            for blk in td.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    lb = ln.get("bbox")
                    if not lb or len(lb) < 4:
                        continue
                    txt = "".join(sp.get("text", "") for sp in ln.get("spans", []) if sp.get("render_mode", 0) != 3).strip()
                    if not txt:
                        continue
                    if float(lb[0]) >= col_x0 - 2.0 and float(lb[2]) <= col_x1 + 2.0:
                        if abs(0.5 * (float(lb[1]) + float(lb[3])) - row_cy) <= max(3.5, (row_y1 - row_y0) * 0.35):
                            row_x0 = min(row_x0, float(lb[0]))
                            row_y0 = min(row_y0, float(lb[1]))
                            row_x1 = max(row_x1, float(lb[2]))
                            row_y1 = max(row_y1, float(lb[3]))
            target_lines.append([row_x0, row_y0, row_x1, row_y1])
    except Exception:
        pass

    if not target_lines:
        target_lines = [[lx0, ly0, lx1, ly1]]

    mode_l = str(mode or 'left').lower().strip()
    step = max(2.0, min(144.0, float(step_pt or 18.0)))
    min_x_clamp = max(12.0, col_x0 + 2.0)
    max_x_clamp = min(pw - 12.0, col_x1 - 2.0)

    # Compute exact horizontal displacement dx for every target line
    line_plans = []
    for (tx0, ty0, tx1, ty1) in target_lines:
        tw = max(1.0, tx1 - tx0)
        if mode_l == 'left':
            dst_x = align_left
        elif mode_l == 'center':
            dst_x = align_left + max(0.0, (align_right - align_left - tw) * 0.5)
        elif mode_l == 'right':
            dst_x = align_right - tw
        elif mode_l == 'indent_left':
            dst_x = max(min_x_clamp, tx0 - step)
        elif mode_l == 'indent_right':
            dst_x = min(max(min_x_clamp, max_x_clamp - tw), tx0 + step)
        else:
            dst_x = tx0
        dst_x = max(min_x_clamp, min(max(min_x_clamp, max_x_clamp - tw), dst_x))
        dx = dst_x - tx0
        if abs(dx) >= 0.4:
            line_plans.append((tx0, ty0, tx1, ty1, dst_x, dx))

    if not line_plans:
        return {
            'moved': False,
            'dx': 0.0,
            'updatedBbox': [lx0, ly0, lx1, ly1],
            'stats': stats,
        }

    snap_bytes = doc.tobytes(garbage=0)
    snap_doc = pymupdf.open(stream=snap_bytes, filetype="pdf")
    try:
        # 1. Capture & relocate any links on the moved lines
        reloc_links = []
        try:
            for lnk in list(page.get_links() or []):
                lf = lnk.get('from')
                if not lf:
                    continue
                lr = pymupdf.Rect(lf)
                cx, cy = 0.5 * (lr.x0 + lr.x1), 0.5 * (lr.y0 + lr.y1)
                for (tx0, ty0, tx1, ty1, dst_x, dx) in line_plans:
                    if (ty0 - 1.0) <= cy <= (ty1 + 1.0) and (tx0 - 2.0) <= cx <= (tx1 + 2.0):
                        nl = dict(lnk)
                        nl['from'] = pymupdf.Rect(lr.x0 + dx, lr.y0, lr.x1 + dx, lr.y1)
                        reloc_links.append(nl)
                        page.delete_link(lnk)
                        break
        except Exception:
            pass

        # 2. Trap 3: Inset redaction vertically by 0.5pt-0.85pt with IMAGES_NONE & LINE_ART_NONE
        for (tx0, ty0, tx1, ty1, _, _) in line_plans:
            lh = max(4.0, ty1 - ty0)
            v_inset = min(0.85, max(0.45, lh * 0.08))
            r_red = pymupdf.Rect(
                max(0.0, tx0 - 0.5),
                ty0 + v_inset,
                min(pw, tx1 + 0.5),
                max(ty0 + v_inset + 0.5, ty1 - v_inset),
            )
            page.add_redact_annot(r_red, fill=None)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0),
        )

        # 3. Trap 4: Pure text-only 1:1 vector Form XObject stamping at exact new dst_x
        for (tx0, ty0, tx1, ty1, dst_x, dx) in line_plans:
            clip_x0 = max(0.0, tx0 - 0.5)
            clip_x1 = min(pw, tx1 + 0.5)
            pad_l = tx0 - clip_x0
            _stamp_vertical_band_1to1(
                page, snap_doc, page_idx,
                src_y0=max(0.0, ty0 - 0.35),
                src_y1=min(ph, ty1 + 0.35),
                dst_y0=max(0.0, ty0 - 0.35),
                clip_x0=clip_x0,
                clip_x1=clip_x1,
                dst_x0=max(0.0, dst_x - pad_l),
                text_only=True,
            )

        for nl in reloc_links:
            try:
                page.insert_link(nl)
            except Exception:
                pass
    finally:
        snap_doc.close()

    if (page_idx + 1) not in stats['pagesShifted']:
        stats['pagesShifted'].append(page_idx + 1)
    stats['bandsMoved'] += len(line_plans)

    # Return primary line's updated bbox & dx so frontend syncs Zustand store immediately (Trap 4!)
    p0 = line_plans[0]
    primary_dx = p0[5]
    return {
        'moved': True,
        'dx': round(primary_dx, 2),
        'newX0': round(p0[4], 2),
        'updatedBbox': [round(p0[4], 2), round(p0[1], 2), round(p0[4] + (p0[2] - p0[0]), 2), round(p0[3], 2)],
        'linesMoved': len(line_plans),
        'stats': stats,
    }


# ==============================================================================
# Table Edit Safeguards (table_edit_safe_gaurds_v1.txt — Controls 1, 2, 4)
# Strict Input Sanitization, Whitelisted Schema, Resource Caps & Atomic Wipe-Redraw
# ==============================================================================
TABLE_MAX_ROWS = 50
TABLE_MAX_COLS = 20
TABLE_MAX_CELL_CHARS = 2000
TABLE_MAX_TOTAL_CHARS = 100000

_TABLE_SAFE_COLOR_RE = re.compile(
    r'^(transparent|#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\)|rgba\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*(?:0|1|0?\.\d+)\s*\))$',
    re.IGNORECASE,
)
_TABLE_SAFE_FONT_RE = re.compile(r'^[A-Za-z0-9 _,\-]+$')
_TABLE_CTRL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_TABLE_ALLOWED_ALIGN = {'left', 'center', 'right', 'justify'}
_TABLE_ALLOWED_BORDER = {'solid', 'dashed', 'dotted', 'double', 'none'}
_TABLE_ALLOWED_WEIGHT = {'normal', 'bold', '400', '500', '600', '700', '800'}
_TABLE_ALLOWED_STYLE = {'normal', 'italic', 'oblique'}


def _sanitize_table_plain_text(val, max_chars=TABLE_MAX_CELL_CHARS):
    if val is None:
        return ''
    s = _TABLE_CTRL_CHARS_RE.sub('', str(val)).replace('\r\n', '\n').replace('\r', '\n')
    if len(s) > max_chars:
        raise ValueError(f"Table cell text exceeds maximum allowed limit of {max_chars} characters (got {len(s)}).")
    return s


def _sanitize_table_color(val, fallback='#000000'):
    if val is None or val == '':
        return fallback
    s = str(val).strip()
    if _TABLE_SAFE_COLOR_RE.match(s):
        return s
    return fallback


def _sanitize_table_font(val, fallback='sans-serif'):
    if not val:
        return fallback
    cleaned = str(val).replace('"', '').replace("'", '').strip()[:64]
    if cleaned and _TABLE_SAFE_FONT_RE.match(cleaned) and cleaned.lower() != 'none':
        return cleaned
    return fallback


def _sanitize_table_enum(val, allowed, fallback):
    if val is None:
        return fallback
    s = str(val).strip().lower()
    return s if s in allowed else fallback


def _clamp_table_float(val, lo, hi, fallback):
    try:
        v = float(val)
        if math.isnan(v) or math.isinf(v):
            return fallback
        return max(lo, min(hi, v))
    except Exception:
        return fallback


def validate_and_sanitize_table_payload(table_payload):
    """
    Control #4 (Strict Input Sanitization & Resource Caps):
    Enforces hard structural caps (max 50 rows, 20 cols, 2,000 chars/cell, 100,000 total chars)
    and accepts ONLY a whitelisted structured JSON schema (plain text + validated style fields).
    Eliminates XSS, CSS injection, malformed HTML/CSS crashes in insert_htmlbox(), and worker DoS.
    """
    if not isinstance(table_payload, dict):
        raise ValueError("Invalid table payload: expected JSON object.")

    raw_cols = table_payload.get('columns') or []
    raw_rows = table_payload.get('rows') or []
    if not isinstance(raw_cols, list) or not isinstance(raw_rows, list):
        raise ValueError("Invalid table payload: columns and rows must be lists.")
    if len(raw_cols) > TABLE_MAX_COLS:
        raise ValueError(f"Table column count ({len(raw_cols)}) exceeds maximum allowed limit of {TABLE_MAX_COLS}.")
    if len(raw_rows) > TABLE_MAX_ROWS:
        raise ValueError(f"Table row count ({len(raw_rows)}) exceeds maximum allowed limit of {TABLE_MAX_ROWS}.")

    total_chars = 0
    clean_cols = []
    for idx, col in enumerate(raw_cols):
        if not isinstance(col, dict):
            col = {}
        hdr_txt = _sanitize_table_plain_text(col.get('header', ''), TABLE_MAX_CELL_CHARS)
        total_chars += len(hdr_txt)
        clean_cols.append({
            'index': int(col.get('index', idx)),
            'width': _clamp_table_float(col.get('width', 100.0), 20.0, 2000.0, 100.0),
            'header': hdr_txt,
            'fontSize': _clamp_table_float(col.get('fontSize', 10.0), 6.0, 72.0, 10.0),
            'fontFamily': _sanitize_table_font(col.get('fontFamily'), 'sans-serif'),
            'color': _sanitize_table_color(col.get('color'), '#0f172a'),
            'fontWeight': _sanitize_table_enum(col.get('fontWeight'), _TABLE_ALLOWED_WEIGHT, 'bold' if col.get('isBold', True) else 'normal'),
            'fontStyle': _sanitize_table_enum(col.get('fontStyle'), _TABLE_ALLOWED_STYLE, 'italic' if col.get('isItalic', False) else 'normal'),
            'isBold': bool(col.get('isBold', True)),
            'isItalic': bool(col.get('isItalic', False)),
            'align': _sanitize_table_enum(col.get('align'), _TABLE_ALLOWED_ALIGN, 'left'),
            'backgroundColor': _sanitize_table_color(col.get('backgroundColor'), 'transparent') if col.get('backgroundColor') else None,
        })

    clean_rows = []
    for r_item in raw_rows:
        if not isinstance(r_item, dict):
            r_item = {}
        raw_cells = r_item.get('cells') or []
        if not isinstance(raw_cells, list):
            raw_cells = []
        if len(raw_cells) > TABLE_MAX_COLS:
            raise ValueError(f"Table row cell count ({len(raw_cells)}) exceeds maximum allowed limit of {TABLE_MAX_COLS}.")
        clean_cells = []
        for c_i, cell in enumerate(raw_cells):
            if not isinstance(cell, dict):
                cell = {}
            raw_runs = cell.get('runs')
            clean_runs = []
            cell_char_len = 0
            if isinstance(raw_runs, list) and len(raw_runs) > 0:
                for run in raw_runs[:200]:
                    if not isinstance(run, dict):
                        continue
                    r_txt = _sanitize_table_plain_text(run.get('text', ''), TABLE_MAX_CELL_CHARS)
                    cell_char_len += len(r_txt)
                    if cell_char_len > TABLE_MAX_CELL_CHARS:
                        raise ValueError(f"Table cell text exceeds maximum allowed limit of {TABLE_MAX_CELL_CHARS} characters.")
                    clean_runs.append({
                        'text': r_txt,
                        'color': _sanitize_table_color(run.get('color'), '#000000'),
                        'isBold': bool(run.get('isBold') or run.get('bold')),
                        'isItalic': bool(run.get('isItalic') or run.get('italic')),
                        'underline': bool(run.get('underline')),
                        'strikethrough': bool(run.get('strikethrough') or run.get('isStrike')),
                        'fontSize': _clamp_table_float(run['fontSize'], 6.0, 72.0, 10.0) if run.get('fontSize') else None,
                        'fontFamily': _sanitize_table_font(run.get('fontFamily'), '') if run.get('fontFamily') else None,
                        'backgroundColor': _sanitize_table_color(run.get('backgroundColor'), 'transparent') if run.get('backgroundColor') else None,
                    })
            else:
                c_txt = _sanitize_table_plain_text(cell.get('text', ''), TABLE_MAX_CELL_CHARS)
                cell_char_len = len(c_txt)
                if c_txt:
                    clean_runs = [{'text': c_txt, 'color': _sanitize_table_color(cell.get('color'), '#000000')}]
            total_chars += cell_char_len
            if total_chars > TABLE_MAX_TOTAL_CHARS:
                raise ValueError(f"Total table character count exceeds maximum allowed limit of {TABLE_MAX_TOTAL_CHARS}.")
            clean_cells.append({
                'colIndex': int(cell.get('colIndex', c_i)),
                'runs': clean_runs,
                'fontSize': _clamp_table_float(cell.get('fontSize', 10.0), 6.0, 72.0, 10.0),
                'fontFamily': _sanitize_table_font(cell.get('fontFamily'), 'sans-serif'),
                'color': _sanitize_table_color(cell.get('color'), '#000000'),
                'align': _sanitize_table_enum(cell.get('align'), _TABLE_ALLOWED_ALIGN, 'left'),
                'backgroundColor': _sanitize_table_color(cell.get('backgroundColor'), 'transparent') if cell.get('backgroundColor') else None,
            })
        clean_rows.append({
            'height': _clamp_table_float(r_item['height'], 16.0, 2000.0, 26.0) if r_item.get('height') else None,
            'backgroundColor': _sanitize_table_color(r_item.get('backgroundColor'), 'transparent') if r_item.get('backgroundColor') else None,
            'cells': clean_cells,
        })

    sanitized = dict(table_payload)
    sanitized['columns'] = clean_cols
    sanitized['rows'] = clean_rows
    sanitized['borderWidth'] = _clamp_table_float(table_payload.get('borderWidth', 0.5), 0.0, 8.0, 0.5)
    sanitized['borderStyle'] = _sanitize_table_enum(table_payload.get('borderStyle'), _TABLE_ALLOWED_BORDER, 'solid')
    sanitized['borderColor'] = _sanitize_table_color(table_payload.get('borderColor'), '#000000')
    sanitized['innerBorderStyle'] = _sanitize_table_enum(table_payload.get('innerBorderStyle'), _TABLE_ALLOWED_BORDER, 'solid')
    sanitized['innerBorderColor'] = _sanitize_table_color(table_payload.get('innerBorderColor'), '#cbd5e1')
    if table_payload.get('cellFill'):
        sanitized['cellFill'] = _sanitize_table_color(table_payload.get('cellFill'), 'transparent')
    if table_payload.get('headerFill'):
        sanitized['headerFill'] = _sanitize_table_color(table_payload.get('headerFill'), '#eff6ff')
    return sanitized


def render_table_to_pdf(doc, table_payload):
    """
    Renders an interactive rich-text table into the target PDF page conforming to ISO 32000-1
    and all 5 architectural safeguards (table_edit_safe_gaurds_v1.txt):
    1. Boundary & Page-Overflow Guardrails (bottom-margin ceiling, collision detection & safe reflow).
    2. Atomic Wipe-and-Redraw Transactions (cleanly redacts old wipeBounds before redrawing from scratch).
    3. Structured JSON Single Source of Truth (plain text + whitelisted style runs).
    4. Strict Input Sanitization & Resource Caps (max 50 rows, 20 cols, 2000 chars/cell, regex CSS allowlist).
    5. Snapshot-Based Undo/Redo Recovery (pairs with pre-edit page bytes on client undo stack).
    """
    table_payload = validate_and_sanitize_table_payload(table_payload)
    page_idx = int(table_payload.get('pageIndex', 0))
    if len(doc) == 0:
        doc.new_page(-1, width=595.28, height=841.89)
    while page_idx >= len(doc):
        doc.new_page(-1, width=595.28, height=841.89)
    page_idx = max(0, min(page_idx, len(doc) - 1))

    # Control #2: Atomic Wipe-and-Redraw — if wipeBounds is supplied (editing/resizing an existing table),
    # cleanly redact the exact old table bounding box(es) in the SAME transaction before redrawing!
    wipe_list = table_payload.get('wipeBounds')
    if wipe_list:
        if isinstance(wipe_list, dict):
            wipe_list = [wipe_list]
        if isinstance(wipe_list, list):
            gfx_rm = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
            wiped_pages = set()
            for wb in wipe_list:
                if not isinstance(wb, dict):
                    continue
                wp_idx = int(wb.get('pageIndex', page_idx))
                if 0 <= wp_idx < len(doc):
                    wp = doc[wp_idx]
                    wx0 = float(wb.get('x0', 0))
                    wy0 = float(wb.get('y0', 0))
                    ww = float(wb.get('w', 0))
                    wh = float(wb.get('h', 0))
                    if ww > 4 and wh > 4:
                        wrect = pymupdf.Rect(wx0 - 2.0, wy0 - 2.0, wx0 + ww + 2.0, wy0 + wh + 2.0) & wp.rect
                        if not wrect.is_empty:
                            wp.add_redact_annot(wrect, fill=None)
                            wiped_pages.add(wp_idx)
            for wp_idx in wiped_pages:
                wp = doc[wp_idx]
                if gfx_rm is not None:
                    wp.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=gfx_rm)
                else:
                    wp.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)

    page = doc[page_idx]
    bounds = table_payload.get('tableBounds', {})
    t_x0 = float(bounds.get('x0', 72))
    t_y0 = float(bounds.get('y0', 100))
    t_w = float(bounds.get('w', 468))
    t_h = float(bounds.get('h', 120))

    columns = table_payload.get('columns', [])
    rows = table_payload.get('rows', [])

    if not columns:
        columns = [{'index': 0, 'width': t_w, 'header': ''}]

    # Auto-fit column widths if exceeding page width
    right_margin = 36.0
    left_margin = max(18.0, t_x0)
    max_table_w = page.rect.width - left_margin - right_margin
    total_cols_w = sum(float(c.get('width', 100)) for c in columns)
    if total_cols_w > max_table_w and total_cols_w > 0:
        scale_w = max_table_w / total_cols_w
        for c in columns:
            c['width'] = float(c.get('width', 100)) * scale_w
        t_w = max_table_w
        t_x0 = left_margin
    else:
        t_w = total_cols_w

    has_headers = any(bool(c.get('header')) for c in columns)
    hdr_h = float(table_payload.get('headerHeight', 26.0)) if has_headers else 0.0

    num_rows = max(1, len(rows))
    avail_h = max(20.0 * num_rows, t_h - hdr_h)
    default_row_h = avail_h / num_rows

    def _safe_css_font(val, fallback='sans-serif'):
        if not val:
            return fallback
        cleaned = str(val).replace('"', '').replace("'", '').replace(';', '').strip()
        return cleaned if cleaned and cleaned.lower() != 'none' else fallback

    def _safe_css_val(val, fallback):
        if val is None:
            return fallback
        s = str(val).replace('"', '').replace("'", '').replace(';', '').strip()
        return s if s and s.lower() != 'none' else fallback

    border_width = float(table_payload.get('borderWidth', 0.5))
    border_color_rgb = parse_color(table_payload.get('borderColor', '#000000'))
    border_style = str(table_payload.get('borderStyle', 'solid')).lower()

    inner_border_color_str = table_payload.get('innerBorderColor', '#cbd5e1')
    inner_border_color_rgb = parse_color(inner_border_color_str) if inner_border_color_str else (0.8, 0.84, 0.88)
    inner_border_style = str(table_payload.get('innerBorderStyle', 'solid')).lower()

    cell_fill = table_payload.get('cellFill')
    cell_fill_rgb = parse_color(cell_fill) if (cell_fill and str(cell_fill).lower() != 'transparent') else None
    header_fill = table_payload.get('headerFill')
    header_fill_rgb = parse_color(header_fill) if (header_fill and str(header_fill).lower() != 'transparent') else (parse_color('#eff6ff') if has_headers else None)

    def get_dash_pattern(style_name):
        s = style_name.strip().lower()
        if s == 'dashed':
            return "[3 3] 0"
        elif s == 'dotted':
            return "[1 2] 0"
        return None

    outer_dashes = get_dash_pattern(border_style)
    inner_dashes = get_dash_pattern(inner_border_style)

    bottom_margin = float(table_payload.get('bottomMargin', 40.0))
    top_margin = float(table_payload.get('topMargin', 40.0))

    # Resolve per-row heights safely (clamped to printable page body height to prevent infinite OOM pagination!)
    max_printable_body_h = max(40.0, page.rect.height - top_margin - bottom_margin - (hdr_h if has_headers else 0.0))
    row_heights = []
    for r_item in rows:
        rh = r_item.get('height') if isinstance(r_item, dict) else None
        try:
            rh_val = float(rh) if rh and float(rh) > 0 else default_row_h
        except Exception:
            rh_val = default_row_h
        row_heights.append(max(16.0, min(rh_val, max_printable_body_h)))

    # Multi-page partitioning of rows (guaranteed termination: always places >=1 row per chunk!)
    # If the chosen Y on page_idx cannot fit even header + 1st row cleanly, split cleanly to next page!
    chunks = []
    cur_p = page_idx
    cur_y = t_y0
    rem_rows = [(idx, r_data, row_heights[idx]) for idx, r_data in enumerate(rows)]

    while rem_rows:
        while cur_p >= len(doc):
            _create_continuation_page_with_chrome(doc, len(doc) - 1)
        target_p = doc[cur_p]
        max_y = target_p.rect.height - bottom_margin
        start_y = cur_y if cur_p == page_idx else top_margin
        raw_avail = max_y - start_y - (hdr_h if has_headers else 0.0)

        # On the first page, if not even the first row fits above bottom_margin, move cleanly to next page!
        if cur_p == page_idx and raw_avail < min(rem_rows[0][2], 18.0):
            cur_p += 1
            cur_y = top_margin
            continue

        avail_for_rows = max(20.0, raw_avail)

        chunk_slice = []
        used_h = 0.0
        for item in rem_rows:
            ih = min(item[2], avail_for_rows) if not chunk_slice else item[2]
            if chunk_slice and (used_h + ih) > avail_for_rows:
                break
            chunk_slice.append((item[0], item[1], ih))
            used_h += ih

        # Safety guard: always advance at least 1 row
        if not chunk_slice:
            first_item = rem_rows[0]
            chunk_slice = [(first_item[0], first_item[1], min(first_item[2], avail_for_rows))]

        rem_rows = rem_rows[len(chunk_slice):]
        chunks.append({
            'page_idx': cur_p,
            'start_y': start_y,
            'rows': chunk_slice,
            'has_header': has_headers
        })
        cur_p += 1
        cur_y = top_margin

    if not chunks:
        chunks.append({
            'page_idx': page_idx,
            'start_y': t_y0,
            'rows': [],
            'has_header': has_headers
        })

    # Smart recursive content shift-down:
    # Reserve vertical space for each table chunk (both on initial page if overlapping existing content
    # AND on every continuation page) while preserving 100% original fonts, sizes, styles & embedded images!
    reflow_stats = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0}
    enable_reflow = bool(table_payload.get('reflowContent', True))
    if enable_reflow:
        for ch in chunks:
            ch_p = ch['page_idx']
            ch_y0 = ch['start_y']
            ch_h = (hdr_h if ch['has_header'] else 0.0) + sum(r_tup[2] for r_tup in ch['rows'])
            if ch_h <= 1.0:
                continue
            is_cont_page = (ch_p != page_idx)
            split_anchor = (top_margin - 6.0) if is_cont_page else (ch_y0 - 2.0)
            clear_target = ch_y0 + ch_h + 10.0
            try:
                _push_page_content_down_recursive(
                    doc,
                    ch_p,
                    split_y=split_anchor,
                    target_clear_y=clear_target,
                    top_margin=top_margin,
                    bottom_margin=bottom_margin,
                    stats=reflow_stats,
                )
            except Exception as ex_rf:
                log_diagnostic_exception(f"Recursive table reflow on page {ch_p + 1}", "render_table_to_pdf", ex_rf)

    # Render each page chunk
    first_rendered_bounds = None
    rendered_chunks = []
    for ch in chunks:
        p_idx = ch['page_idx']
        while p_idx >= len(doc):
            _create_continuation_page_with_chrome(doc, len(doc) - 1)
        cur_page = doc[p_idx]
        c_y0 = ch['start_y']
        c_rows = ch['rows']
        c_num_rows = len(c_rows)
        c_avail_h = sum(r_tup[2] for r_tup in c_rows)
        c_total_h = (hdr_h if has_headers else 0.0) + c_avail_h
        chunk_rect = {
            'pageIndex': int(p_idx),
            'x0': round(t_x0, 2),
            'y0': round(c_y0, 2),
            'w': round(t_w, 2),
            'h': round(c_total_h, 2)
        }
        rendered_chunks.append(chunk_rect)
        if first_rendered_bounds is None:
            first_rendered_bounds = {
                'x0': round(t_x0, 2),
                'y0': round(c_y0, 2),
                'w': round(t_w, 2),
                'h': round(c_total_h, 2)
            }

        # Precompute Y offsets for each row in this chunk
        row_y_offsets = []
        acc_y = c_y0 + (hdr_h if has_headers else 0.0)
        for _, _, r_h_item in c_rows:
            row_y_offsets.append((acc_y, acc_y + r_h_item))
            acc_y += r_h_item

        shape = cur_page.new_shape()

        # Step A: Header background
        if has_headers and header_fill_rgb:
            hdr_bg_rect = pymupdf.Rect(t_x0, c_y0, t_x0 + t_w, c_y0 + hdr_h)
            shape.draw_rect(hdr_bg_rect)
            shape.finish(fill=header_fill_rgb, width=0)

        # Header cell individual backgrounds
        if has_headers:
            for col_idx, col in enumerate(columns):
                col_bg = col.get('backgroundColor')
                if col_bg and str(col_bg).lower() != 'transparent':
                    col_bg_rgb = parse_color(col_bg)
                    if col_bg_rgb:
                        c_x0 = t_x0 + sum(float(columns[k].get('width', 100)) for k in range(col_idx))
                        c_w = float(col.get('width', 100))
                        shape.draw_rect(pymupdf.Rect(c_x0, c_y0, c_x0 + c_w, c_y0 + hdr_h))
                        shape.finish(fill=col_bg_rgb, width=0)

        # Body background
        if cell_fill_rgb and c_avail_h > 0:
            body_bg_rect = pymupdf.Rect(t_x0, c_y0 + (hdr_h if has_headers else 0.0), t_x0 + t_w, c_y0 + c_total_h)
            shape.draw_rect(body_bg_rect)
            shape.finish(fill=cell_fill_rgb, width=0)

        # Row and cell level background overrides
        for local_idx, (orig_r_idx, r_data, _) in enumerate(c_rows):
            cur_r_y0, cur_r_y1 = row_y_offsets[local_idx]
            row_bg = r_data.get('backgroundColor')
            if row_bg and str(row_bg).lower() != 'transparent':
                row_bg_rgb = parse_color(row_bg)
                if row_bg_rgb:
                    shape.draw_rect(pymupdf.Rect(t_x0, cur_r_y0, t_x0 + t_w, cur_r_y1))
                    shape.finish(fill=row_bg_rgb, width=0)

            for cell in r_data.get('cells', []):
                c_bg = cell.get('backgroundColor')
                if c_bg and str(c_bg).lower() != 'transparent':
                    c_bg_rgb = parse_color(c_bg)
                    c_idx = int(cell.get('colIndex', 0))
                    if c_bg_rgb and c_idx < len(columns):
                        c_x0 = t_x0 + sum(float(columns[k].get('width', 100)) for k in range(c_idx))
                        c_w = float(columns[c_idx].get('width', 100))
                        shape.draw_rect(pymupdf.Rect(c_x0, cur_r_y0, c_x0 + c_w, cur_r_y1))
                        shape.finish(fill=c_bg_rgb, width=0)

        # Inner grid lines
        if inner_border_style != 'none':
            if has_headers:
                p1 = pymupdf.Point(t_x0, c_y0 + hdr_h)
                p2 = pymupdf.Point(t_x0 + t_w, c_y0 + hdr_h)
                shape.draw_line(p1, p2)
                shape.finish(color=inner_border_color_rgb, width=border_width, dashes=inner_dashes)

            for r_idx in range(1, c_num_rows):
                y_div = row_y_offsets[r_idx][0]
                p1 = pymupdf.Point(t_x0, y_div)
                p2 = pymupdf.Point(t_x0 + t_w, y_div)
                shape.draw_line(p1, p2)
                shape.finish(color=inner_border_color_rgb, width=border_width, dashes=inner_dashes)

            for col_idx in range(len(columns) - 1):
                col_x = t_x0 + sum(float(columns[k].get('width', 100)) for k in range(col_idx + 1))
                p1 = pymupdf.Point(col_x, c_y0)
                p2 = pymupdf.Point(col_x, c_y0 + c_total_h)
                shape.draw_line(p1, p2)
                shape.finish(color=inner_border_color_rgb, width=border_width, dashes=inner_dashes)

        # Outer border
        if border_style != 'none' and border_width > 0:
            outer_rect = pymupdf.Rect(t_x0, c_y0, t_x0 + t_w, c_y0 + c_total_h)
            shape.draw_rect(outer_rect)
            shape.finish(color=border_color_rgb, width=border_width, dashes=outer_dashes)
            if border_style == 'double':
                inset = max(1.5, border_width + 1.0)
                inner_outer = pymupdf.Rect(t_x0 + inset, c_y0 + inset, t_x0 + t_w - inset, c_y0 + c_total_h - inset)
                if inner_outer.width > 4 and inner_outer.height > 4:
                    shape.draw_rect(inner_outer)
                    shape.finish(color=border_color_rgb, width=max(0.5, border_width * 0.75))

        shape.commit()

        # HTML/Text insertion (double-quoted safe CSS styles, never 'None')
        if has_headers:
            for col_idx, col in enumerate(columns):
                col_x0 = t_x0 + sum(float(columns[k].get('width', 100)) for k in range(col_idx))
                col_w = float(col.get('width', 100))
                hdr_rect = pymupdf.Rect(col_x0, c_y0, col_x0 + col_w, c_y0 + hdr_h)
                hdr_text = html.escape(str(col.get('header', '') or '')).replace('\n', '<br/>')
                hdr_align = _safe_css_val(col.get('align'), 'left')
                hdr_font = _safe_css_font(col.get('fontFamily'), 'sans-serif')
                hdr_size = float(col.get('fontSize') or 10.0)
                hdr_color = _safe_css_val(col.get('color'), '#0f172a')
                hdr_weight = _safe_css_val(col.get('fontWeight'), 'bold' if col.get('isBold', True) else 'normal')
                hdr_style = _safe_css_val(col.get('fontStyle'), 'italic' if col.get('isItalic', False) else 'normal')
                hdr_html = (
                    f'<div style="font-family:{hdr_font}, sans-serif; font-size:{hdr_size}pt; font-weight:{hdr_weight}; '
                    f'font-style:{hdr_style}; color:{hdr_color}; line-height:1.25; text-align:{hdr_align}; padding:4pt 6pt; word-break:break-word;">'
                    f'{hdr_text}</div>'
                )
                try:
                    cur_page.insert_htmlbox(hdr_rect, hdr_html)
                except Exception:
                    try:
                        cur_page.insert_textbox(hdr_rect, str(col.get('header', '') or ''), fontsize=hdr_size)
                    except Exception as ex_thdr:
                        log_diagnostic_exception("Inserting table header textbox fallback", "render_table_to_pdf", ex_thdr)

        for local_idx, (orig_r_idx, r_data, _) in enumerate(c_rows):
            cur_r_y0, cur_r_y1 = row_y_offsets[local_idx]
            cells = r_data.get('cells', [])
            for cell in cells:
                col_idx = int(cell.get('colIndex', 0))
                if col_idx >= len(columns):
                    continue
                col_x0 = t_x0 + sum(float(columns[k].get('width', 100)) for k in range(col_idx))
                col_w = float(columns[col_idx].get('width', 100))
                cell_rect = pymupdf.Rect(col_x0, cur_r_y0, col_x0 + col_w, cur_r_y1)

                runs = cell.get('runs', [])
                if not runs and cell.get('text'):
                    runs = [{'text': cell['text'], 'color': '#000000'}]

                spans_html = []
                for r in runs:
                    raw_txt = str(r.get('text', ''))
                    if not raw_txt:
                        continue
                    txt = html.escape(raw_txt).replace('\n', '<br/>')
                    col_hex = _safe_css_val(r.get('color'), '#000000')
                    weight = 'bold' if (r.get('isBold') or r.get('bold')) else 'normal'
                    style_it = 'italic' if (r.get('isItalic') or r.get('italic')) else 'normal'
                    decors = []
                    if r.get('underline'):
                        decors.append('underline')
                    if r.get('strikethrough') or r.get('isStrike'):
                        decors.append('line-through')
                    decor = " ".join(decors) if decors else 'none'
                    extra_styles = []
                    if r.get('fontSize'):
                        try:
                            extra_styles.append(f"font-size:{float(r['fontSize'])}pt")
                        except Exception as ex_fs:
                            log_diagnostic_exception("Parsing run fontSize", "render_table_to_pdf", ex_fs)
                    if r.get('fontFamily'):
                        extra_styles.append(f"font-family:{_safe_css_font(r['fontFamily'])}")
                    if r.get('backgroundColor') and str(r.get('backgroundColor')).lower() != 'transparent':
                        extra_styles.append(f"background-color:{_safe_css_val(r['backgroundColor'], 'transparent')}")
                    extra_str = ("; " + "; ".join(extra_styles)) if extra_styles else ""
                    spans_html.append(
                        f'<span style="color:{col_hex}; font-weight:{weight}; font-style:{style_it}; text-decoration:{decor}{extra_str};">{txt}</span>'
                    )

                cell_body = "".join(spans_html) or "&nbsp;"
                raw_fs = float(cell.get('fontSize') or 10.0)
                font_size = max(4.0, raw_fs) if raw_fs > 0 else 10.0
                align = _safe_css_val(cell.get('align'), 'left')
                cell_font = _safe_css_font(cell.get('fontFamily'), 'sans-serif')
                cell_bg = cell.get('backgroundColor')
                bg_style = f"background-color:{_safe_css_val(cell_bg, 'transparent')}; " if cell_bg and str(cell_bg).lower() != 'transparent' else ""
                cell_html = (
                    f'<div style="font-family:{cell_font}, sans-serif; font-size:{font_size}pt; {bg_style}'
                    f'line-height:1.25; text-align:{align}; padding:3pt 4pt; word-break:break-word; overflow-wrap:break-word;">'
                    f'{cell_body}</div>'
                )
                try:
                    cur_page.insert_htmlbox(cell_rect, cell_html)
                except Exception:
                    try:
                        raw_cell_txt = "".join(r.get('text', '') for r in runs)
                        cur_page.insert_textbox(cell_rect, raw_cell_txt, fontsize=font_size)
                    except Exception as ex_tcell:
                        log_diagnostic_exception("Inserting table cell textbox fallback", "render_table_to_pdf", ex_tcell)

    res_bounds = first_rendered_bounds or {
        'x0': round(t_x0, 2),
        'y0': round(t_y0, 2),
        'w': round(t_w, 2),
        'h': round(t_h, 2)
    }
    res_bounds['chunks'] = rendered_chunks or [{
        'pageIndex': int(page_idx),
        'x0': res_bounds['x0'],
        'y0': res_bounds['y0'],
        'w': res_bounds['w'],
        'h': res_bounds['h']
    }]
    res_bounds['reflow'] = reflow_stats
    return res_bounds


class AuditLogger:
    """
    Thread-safe audit logger that:
    1. Organizes logs into datewise folders: logs/<DD_MM_YYYY>/
    2. Writes user machine logs in format: pdfeditor_log_<ip>_<DD_MM_YYYY>_<HH_mm_SSSS>.txt (4-digit seconds)
    3. Captures all console logs and server activity to structured text logs.
    4. Automatically falls back to local logs/ directory if external mount is not yet accessible.
    """
    def __init__(self, base_dir):
        global LOGS_BASE_DIR
        self.lock = LOG_FILE_LOCK
        self.fallback_dir = os.path.join(SCRIPT_DIR, 'logs')

        # Check if fallback_dir is a symlink pointing to an unwritable location
        if os.path.islink(self.fallback_dir):
            try:
                os.makedirs(self.fallback_dir, exist_ok=True)
                test_f = os.path.join(self.fallback_dir, '.write_test')
                with open(test_f, 'w', encoding='utf-8') as f:
                    f.write('ok')
                os.remove(test_f)
            except Exception:
                # Broken/unwritable symlink: unbind and create real directory
                try:
                    os.unlink(self.fallback_dir)
                    os.makedirs(self.fallback_dir, exist_ok=True)
                except Exception:
                    self.fallback_dir = os.path.join(SCRIPT_DIR, 'local_logs')
                    os.makedirs(self.fallback_dir, exist_ok=True)

        self.base_dir = base_dir
        try:
            os.makedirs(self.base_dir, exist_ok=True)
            test_file = os.path.join(self.base_dir, f'.write_test_{os.getpid()}')
            with open(test_file, 'w', encoding='utf-8') as f:
                f.write('ok')
            os.remove(test_file)
        except Exception as e:
            sys.__stderr__.write(f"[WARN] AuditLogger target '{self.base_dir}' is not writable ({e}). Using local fallback '{self.fallback_dir}'\n")
            self.base_dir = _ensure_writable_log_dir(self.fallback_dir)
        # Keep global LOGS_BASE_DIR synchronized so DailyLogPathProxy never writes to a dead mount
        LOGS_BASE_DIR = self.base_dir

    def get_date_folder(self, now=None):
        if now is None:
            now = datetime.datetime.now()
        folder = os.path.join(self.base_dir, now.strftime('%d_%m_%Y'))
        try:
            os.makedirs(folder, exist_ok=True)
            return folder
        except Exception:
            fallback = os.path.join(self.fallback_dir, now.strftime('%d_%m_%Y'))
            try:
                os.makedirs(fallback, exist_ok=True)
            except Exception as ex_d:
                log_diagnostic_exception("Creating fallback date directory", "AuditLogger.get_date_folder", ex_d)
            return fallback

    def get_request_log_path(self, client_ip=None, now=None):
        if now is None:
            now = datetime.datetime.now()
        # Daily Rolling Log File Registry (Module: pdf_editor)
        # Format: logs/pdf_editor_log_DD_MM_YYYY.txt
        return get_daily_log_path('pdf_editor', now)

    def write_user_log(self, filepath, entry_text):
        with self.lock:
            try:
                parent_dir = os.path.dirname(filepath) or self.base_dir
                os.makedirs(parent_dir, exist_ok=True)
                with open(filepath, 'a', encoding='utf-8') as f:
                    f.write(entry_text + '\n')
                    f.flush()
            except Exception as e:
                # Guaranteed fallback: write to local fallback folder
                try:
                    fallback_folder = _ensure_writable_log_dir(self.fallback_dir)
                    fallback_file = os.path.join(fallback_folder, os.path.basename(filepath))
                    with open(fallback_file, 'a', encoding='utf-8') as f:
                        f.write(entry_text + '\n')
                        f.flush()
                except Exception as ex2:
                    sys.__stderr__.write(f"[AUDIT ERROR] Failed to write user log: {e} (Fallback: {ex2})\n")

    def write_console_log(self, entry_text, now=None):
        if now is None:
            now = datetime.datetime.now()
        try:
            daily_file = get_daily_log_path('server_console', now)
            with self.lock:
                os.makedirs(os.path.dirname(daily_file) or self.base_dir, exist_ok=True)
                with open(daily_file, 'a', encoding='utf-8') as f:
                    f.write(entry_text + '\n')
                    f.flush()
        except Exception as e:
            log_diagnostic_exception("Writing daily console log", "AuditLogger.write_console_log", e)


audit_logger = AuditLogger(LOGS_BASE_DIR)


class _ServerLogBridgeHandler(logging.Handler):
    """Bridges Python stdlib logging (pdfeditor.* / module loggers) into server_logs reliably."""
    def emit(self, record):
        try:
            msg = self.format(record)
            lvl = record.levelname.upper()
            action = (record.name or 'PYTHON_LOG').upper().replace('.', '_')[:40]
            write_to_log_file(server_logs, msg, level=lvl, action=action)
        except Exception:
            pass


def _configure_python_logging_bridge():
    try:
        bridge = _ServerLogBridgeHandler()
        bridge.setLevel(logging.INFO)
        bridge.setFormatter(logging.Formatter('%(name)s: %(message)s'))
        for logger_name in ('', 'pdfeditor', 'commercial_features', 'cert_signing', 'print_engine', 'office_suite_engine', 'streaming_store'):
            lg = logging.getLogger(logger_name)
            if not any(isinstance(h, _ServerLogBridgeHandler) for h in lg.handlers):
                lg.addHandler(bridge)
            if lg.level == logging.NOTSET or lg.level > logging.INFO:
                lg.setLevel(logging.INFO)
    except Exception as ex_lg:
        sys.__stderr__.write(f"[WARN] Python logging bridge setup skipped: {ex_lg}\n")


_configure_python_logging_bridge()


class ConsoleToTextRedirector:
    """Redirects stdout and stderr to server_logs text file without throwing logs at console."""
    def __init__(self, original_stream, is_stderr=False):
        self.original_stream = original_stream
        self.is_stderr = is_stderr

    def write(self, message):
        clean = message.rstrip('\r\n')
        if clean:
            if any(k in clean for k in ['Starting PDF Master Editor Pro', 'Server running at', 'Press Ctrl+C']):
                try:
                    self.original_stream.write(message)
                    self.original_stream.flush()
                except Exception:
                    pass
            tag = 'STDERR' if self.is_stderr else 'CONSOLE'
            level = 'WARN' if self.is_stderr else 'INFO'
            write_to_log_file(server_logs, clean, level=level, action=tag)

    def flush(self):
        try:
            self.original_stream.flush()
        except Exception:
            pass


# Redirect standard streams to capture all console logs into text files
sys.stdout = ConsoleToTextRedirector(sys.stdout, is_stderr=False)
sys.stderr = ConsoleToTextRedirector(sys.stderr, is_stderr=True)


class CustomHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    timeout = 60

    def get_client_ip(self):
        """Extracts client IP safely; trusted proxies prefer X-Real-IP over spoofable X-Forwarded-For."""
        peer_ip = self.client_address[0] if (hasattr(self, 'client_address') and self.client_address) else '127.0.0.1'
        if peer_ip in ('::1', '::ffff:127.0.0.1', '0:0:0:0:0:0:0:1'):
            peer_ip = '127.0.0.1'
        elif peer_ip.startswith('::ffff:'):
            peer_ip = peer_ip[7:]
        trusted_proxies = {'127.0.0.1', '::1'}
        extra_proxies = os.environ.get('PDFEDITOR_TRUSTED_PROXIES', '')
        for p in extra_proxies.split(','):
            if p.strip():
                trusted_proxies.add(p.strip())
        if peer_ip in trusted_proxies:
            # Prefer X-Real-IP set by trusted reverse proxy (cannot be spoofed by client header chain)
            xri = self.headers.get('X-Real-IP')
            if xri:
                cand = xri.strip()
                if cand.startswith('::ffff:'):
                    cand = cand[7:]
                return '127.0.0.1' if cand in ('::1', '0:0:0:0:0:0:0:1') else cand
            xff = self.headers.get('X-Forwarded-For')
            if xff:
                # Take the rightmost non-trusted hop (closest to our proxy) to prevent XFF spoofing
                parts = [p.strip() for p in xff.split(',') if p.strip()]
                for cand in reversed(parts):
                    if cand.startswith('::ffff:'):
                        cand = cand[7:]
                    norm_c = '127.0.0.1' if cand in ('::1', '0:0:0:0:0:0:0:1') else cand
                    if norm_c not in trusted_proxies:
                        return norm_c
                if parts:
                    cand = parts[-1]
                    return '127.0.0.1' if cand in ('::1', '::ffff:127.0.0.1') else cand
        return peer_ip

    def get_request_log_file(self):
        if not hasattr(self, '_req_log_file'):
            client_ip = self.get_client_ip()
            now = datetime.datetime.now()
            self._req_log_file = audit_logger.get_request_log_path(client_ip, now)
        return self._req_log_file

    def log_event(self, level, action, details):
        client_ip = self.get_client_ip()
        msg = f"[{client_ip}] {details}"
        write_to_log_file(server_logs, msg, level=level, action=action)
        try:
            req_log_file = self.get_request_log_file()
            ts = format_log_timestamp()
            audit_logger.write_user_log(req_log_file, f"{ts} :: [{level}] [{action}] - [{client_ip}] {details}")
        except Exception as ex_le:
            sys.stderr.write(f"[WARN] log_event user log write failed: {ex_le}\n")

    def log_message(self, format, *args):
        # Filter out noisy static asset GETs, pings, devtools probes, and CORS OPTIONS preflights,
        # while always recording API calls (including GET /api/*) and any 4xx/5xx errors.
        msg = format % args
        if '/api/session/heartbeat' in msg:
            try:
                client_ip = self.get_client_ip()
                write_to_log_file(server_logs, f"[{client_ip}] {msg}", level='SERVER', action='HTTP_HEARTBEAT')
            except Exception:
                pass
            return
        is_error_status = any(code in msg for code in (' 400 ', ' 401 ', ' 403 ', ' 404 ', ' 422 ', ' 429 ', ' 500 ', ' 502 ', ' 503 '))
        is_api_call = '/api/' in msg
        static_noise = (
            'GET /css/', 'GET /js/', 'GET /images/', 'GET /favicon.ico',
            'GET / HTTP/', 'GET /index.html', 'OPTIONS ',
            '/api/ping', '/api/extract-image-rects', '/api/log', '.well-known'
        )
        if not is_error_status and any(noise in msg for noise in static_noise):
            if not ('/api/compress' in msg):
                return
        if not is_error_status and not is_api_call and 'GET /' in msg:
            return
        self.log_event('SERVER', 'HTTP', msg)

    def end_headers(self):
        # Security & smart caching headers (immutable cache for versioned CSS/JS/vendor assets; no-store for HTML & API)
        if getattr(self, '_immutable_static_cache', False):
            self.send_header('Cache-Control', 'public, max-age=31536000, immutable')
        elif not getattr(self, '_custom_cache_control', False):
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
        origin = self.headers.get('Origin', '')
        host_hdr = self.headers.get('Host', '')
        if origin and is_allowed_origin(origin, host_hdr):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Access-Control-Allow-Credentials', 'true')
            self.send_header('Vary', 'Origin')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Session-Id, X-Session-Token, X-User-Name')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        self.send_header('Referrer-Policy', 'strict-origin-when-cross-origin')
        self.send_header('Permissions-Policy', 'camera=(), microphone=(), geolocation=(), payment=()')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: https://cdnjs.cloudflare.com; "
            "worker-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: blob: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
            "img-src 'self' data: blob:; "
            "connect-src 'self' blob: data:; "
            "frame-src 'self' blob:; "
            "child-src 'self' blob:; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "frame-ancestors 'self'; "
            "form-action 'self'"
        )
        self._custom_cache_control = False
        self._immutable_static_cache = False
        super().end_headers()

    def _read_post_body(self):
        raw_cl = self.headers.get('Content-Length', '0')
        try:
            content_length = int(raw_cl)
        except (TypeError, ValueError):
            self.send_error(400, "Invalid Content-Length header")
            return None
        if content_length < 0:
            self.send_error(400, "Invalid negative Content-Length header")
            return None
        if content_length > MAX_UPLOAD_SIZE:
            self.log_event('SECURITY_WARN', 'PAYLOAD_TOO_LARGE', f"Blocked oversized POST ({content_length / (1024*1024):.1f} MB exceeds {MAX_UPLOAD_SIZE / (1024*1024):.0f} MB limit) on {self.path}")
            self.send_error(413, f"Payload Too Large: Request size exceeds {MAX_UPLOAD_SIZE // (1024*1024)} MB limit")
            return None
        return self.rfile.read(content_length) if content_length > 0 else b''

    def _extract_cookie_value(self, cookie_name: str):
        raw_cookie = self.headers.get('Cookie', '')
        if not raw_cookie:
            return None
        for part in raw_cookie.split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                if k.strip() == cookie_name:
                    return v.strip().strip('"')
        return None

    def _resolve_verified_session(self, payload=None, query_token=None):
        """
        Verifies HMAC session token from (in priority order):
          1. X-Session-Token header
          2. HttpOnly SameSite=Strict cookie (pdfeditor_sid)
          3. Explicit query_token or JSON payload['token']
        Returns verified session_id if valid, else None.
        """
        client_ip = self.get_client_ip()
        candidates = [
            self.headers.get('X-Session-Token'),
            self._extract_cookie_value('pdfeditor_sid'),
            query_token,
            payload.get('token') if isinstance(payload, dict) else None,
        ]
        for tok in candidates:
            if tok:
                sid = verify_session_token(str(tok).strip(), client_ip)
                if sid:
                    return sid
        return None

    def do_GET(self):
        from urllib.parse import unquote
        is_bot, bot_reason = AntiBotShield.inspect(self)
        if is_bot:
            self.log_event('SECURITY_BLOCK', 'BOT_INTERCEPT', f"Blocked {bot_reason} from IP {self.get_client_ip()} on GET {self.path}")
            self.send_response(403)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'status': 'forbidden',
                'error': 'Access Denied: Unrecognized Environment or Automated Script Detected.'
            }).encode('utf-8'))
            return

        if self.path == '/pdf-stream':
            self.path = '/'
        elif self.path.startswith('/pdf-stream/'):
            self.path = self.path[11:]
        elif self.path == '/pdf':
            self.path = '/'
        elif self.path.startswith('/pdf/'):
            self.path = self.path[4:]

        # Decode URL escapes & check case-insensitively before any routing
        clean_path = unquote(self.path.split('?')[0]).replace('\\', '/')
        forbidden_patterns = ['/temp_compression', '/logs', '/backup', '/outputs', '/__pycache__', '/errors', '/temp', '.py', '.bat', '.ps1', '.sh', '.git', '..']
        clean_lower = clean_path.lower()
        if any(bad in clean_lower for bad in forbidden_patterns):
            self.log_event('SECURITY_WARN', 'ACCESS_DENIED', f"Blocked unauthorized probe on restricted resource: {self.path}")
            self.send_error(403, "Access Forbidden: Protected Resource")
            return

        if streaming_routes is not None and streaming_routes.handle_get_route(self, clean_path):
            return

        if office_suite_engine is not None and office_suite_engine.handle_get_route(self, clean_path):
            return

        if clean_path == '/api/ping':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'status': 'ok'}).encode('utf-8'))
            return

        if clean_path == '/api/session/history':
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            q_token = params.get('token', [None])[0]
            verified_sid = self._resolve_verified_session(query_token=q_token)
            if not verified_sid:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': 'Valid session token required.'}).encode('utf-8'))
                return

            sess = ensure_session_metadata(verified_sid, self.get_client_ip(), self.headers.get('User-Agent', ''))
            history_list, resolved_user = get_merged_session_history(verified_sid, sess)
            hdr_u = str(self.headers.get('X-User-Name') or '').strip()[:80]
            if (not resolved_user or resolved_user == 'User') and hdr_u and hdr_u != 'User':
                resolved_user = hdr_u

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            safe_sid = html.escape(str(verified_sid or ''), quote=True)
            safe_user = html.escape(_sanitize_display_name(resolved_user) or 'User', quote=True)
            self.wfile.write(json.dumps({
                'success': True,
                'sessionId': safe_sid,
                'userName': safe_user,
                'count': len(history_list),
                'history': history_list
            }, ensure_ascii=True).encode('utf-8'))
            return

        if clean_path == '/api/session/audit-trail':
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            q_token = params.get('token', [None])[0]
            verified_sid = self._resolve_verified_session(query_token=q_token)
            if not verified_sid:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': 'Valid session token required.'}).encode('utf-8'))
                return

            sess = ensure_session_metadata(verified_sid, self.get_client_ip(), self.headers.get('User-Agent', ''))
            history_list, resolved_user = get_merged_session_history(verified_sid, sess)
            events = []
            for item in history_list:
                events.append({
                    'timestamp': item.get('timestamp', ''),
                    'level': 'INFO',
                    'action': item.get('action', 'ACTION'),
                    'user': item.get('user') or resolved_user,
                    'description': item.get('details', ''),
                    'pageIndex': item.get('pageIndex', 0),
                    'source': item.get('source', 'server'),
                    'raw': f"{item.get('timestamp', '')} :: [INFO] [{item.get('action', 'ACTION')}] {item.get('details', '')}"
                })

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'success': True,
                'userName': resolved_user,
                'count': len(events),
                'events': events
            }).encode('utf-8'))
            return

        if clean_path == '/api/current-user':
            # Multi-user identity resolution:
            # 1. Trusted reverse-proxy SSO header (X-Remote-User / X-Forwarded-User / Remote-User)
            # 2. Local loopback desktop mode -> OS logged-in display name
            # 3. Remote LAN multi-user mode -> client-side per-browser display name (never leaks server service account)
            peer_ip = self.client_address[0] if (hasattr(self, 'client_address') and self.client_address) else '127.0.0.1'
            if peer_ip in ('::1', '::ffff:127.0.0.1', '0:0:0:0:0:0:0:1'):
                peer_ip = '127.0.0.1'
            elif peer_ip.startswith('::ffff:'):
                peer_ip = peer_ip[7:]
            trusted_proxies = {'127.0.0.1', '::1'}
            for p in os.environ.get('PDFEDITOR_TRUSTED_PROXIES', '').split(','):
                if p.strip():
                    trusted_proxies.add(p.strip())
            sso_user = ''
            if peer_ip in trusted_proxies:
                for hdr in ('X-Remote-User', 'X-Forwarded-User', 'Remote-User'):
                    val = re.sub(r'[\x00-\x1f\x7f]+', '', str(self.headers.get(hdr, '') or '')).strip()
                    if val:
                        sso_user = val[:80]
                        break
            client_ip = self.get_client_ip()
            if sso_user:
                resp_user = {'user': sso_user, 'isRemoteMultiUser': True, 'source': 'sso_proxy'}
            elif client_ip in ('127.0.0.1', '::1'):
                resp_user = {'user': get_logged_in_os_username(), 'isRemoteMultiUser': False, 'source': 'os_local'}
            else:
                resp_user = {'user': '', 'isRemoteMultiUser': True, 'source': 'client_profile'}
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(resp_user).encode('utf-8'))
            return

        if clean_path == '/api/check-font':
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            font_req = params.get('font', [''])[0]
            size_req = params.get('size', ['12'])[0]
            is_bold = params.get('isBold', ['false'])[0].lower() in ('true', '1', 'yes')
            is_italic = params.get('isItalic', ['false'])[0].lower() in ('true', '1', 'yes')
            res = handle_check_font(font_req, size_req, is_bold, is_italic)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(res).encode('utf-8'))
            return

        if clean_path.startswith('/fonts/'):
            font_filename = os.path.basename(clean_path)
            _safe_font_chars = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-')
            _safe_font_exts = frozenset({'.ttf', '.otf', '.ttc', '.woff', '.woff2'})
            _f_stem, _f_ext = os.path.splitext(font_filename)
            if (
                len(font_filename) > 128
                or _f_ext.lower() not in _safe_font_exts
                or not _f_stem
                or '..' in _f_stem
                or not set(_f_stem).issubset(_safe_font_chars)
            ):
                self.send_error(404, "Font not found")
                return
            served_path = None
            # 1. Check explicitly registered system/local font map populated by /api/check-font & /api/document-fonts
            with _SERVABLE_FONT_LOCK:
                mapped = _SERVABLE_FONT_MAP.get(font_filename.lower())
            if mapped and os.path.isfile(mapped):
                served_path = mapped
            else:
                font_base_dirs = [
                    get_writable_fonts_dir(),
                    os.path.join(SCRIPT_DIR, 'fonts_cache'),
                    os.path.join(TEMP_BASE_DIR, 'fonts_cache'),
                    os.path.join(SCRIPT_DIR, 'fonts'),
                    os.path.join(TEMP_BASE_DIR, 'fonts'),
                    _PRIVATE_RUNTIME_DIRS.get('fonts_cache'),
                ]
                for base_dir in font_base_dirs:
                    if not base_dir or not os.path.isdir(base_dir):
                        continue
                    real_base = os.path.realpath(base_dir)
                    try:
                        dir_entries = os.listdir(real_base)
                    except OSError:
                        continue
                    matched_entry = next((e for e in dir_entries if e == font_filename), None)
                    if not matched_entry:
                        continue
                    real_fc = os.path.normpath(os.path.realpath(os.path.join(real_base, matched_entry)))
                    if not real_fc.startswith(real_base + os.sep):
                        continue
                    if os.path.isfile(real_fc):
                        served_path = real_fc
                        break
                # 2. Fallback: look up exact basename in cached OS/fonts_cache index
                if not served_path and font_filename.lower().endswith(('.ttf', '.otf', '.ttc')):
                    for _, fn_low, full_p in _build_local_font_index():
                        if fn_low == font_filename.lower() and os.path.isfile(full_p):
                            served_path = full_p
                            with _SERVABLE_FONT_LOCK:
                                _SERVABLE_FONT_MAP[font_filename.lower()] = full_p
                            break
                # 3. Multi-worker live fallback: another worker may have just downloaded this font into fonts_cache/
                if not served_path and font_filename.lower().endswith(('.ttf', '.otf', '.ttc')):
                    target_low = font_filename.lower()
                    live_dirs = [
                        get_writable_fonts_dir(),
                        os.path.join(SCRIPT_DIR, 'fonts_cache'),
                        os.path.join(SCRIPT_DIR, 'fonts'),
                    ]
                    for ldir in live_dirs:
                        if not ldir or not os.path.isdir(ldir):
                            continue
                        try:
                            for root_d, _, files_d in os.walk(ldir):
                                for fn_d in files_d:
                                    if fn_d.lower() == target_low:
                                        cand_p = os.path.join(root_d, fn_d)
                                        if os.path.isfile(cand_p):
                                            served_path = cand_p
                                            with _SERVABLE_FONT_LOCK:
                                                _SERVABLE_FONT_MAP[target_low] = cand_p
                                            break
                                if served_path:
                                    break
                        except Exception:
                            pass
                        if served_path:
                            break
            if served_path:
                try:
                    with open(served_path, 'rb') as ff:
                        f_bytes = ff.read()
                    self.send_response(200)
                    content_type = 'font/otf' if served_path.lower().endswith('.otf') else 'font/ttf'
                    self.send_header('Content-Type', content_type)
                    self.send_header('Content-Length', str(len(f_bytes)))
                    self._custom_cache_control = True
                    self.send_header('Cache-Control', 'public, max-age=86400')
                    self.end_headers()
                    self.wfile.write(f_bytes)
                    return
                except Exception as ex_sf:
                    log_diagnostic_exception("Serving font file", "do_GET", ex_sf)
            self.send_error(404, "Font not found")
            return

        if '.well-known' in clean_path or clean_path == '/favicon.ico':
            if clean_path == '/favicon.ico' and os.path.exists(os.path.join(SCRIPT_DIR, 'favicon.ico')):
                super().do_GET()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{}')
            return

        # Browser DevTools automatically probes *.js.map / *.css.map sourcemaps; return silent 204 (never 403 alarm!)
        if clean_path.lower().endswith('.map') and clean_path.startswith(('/js/', '/css/')):
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        # Strict public static allowlist (prevents serving directory listings, scripts, backups, or sample files)
        if not is_allowed_static_path(clean_path):
            self.send_error(403, "Access Forbidden: Resource not in public allowlist")
            return

        # Immutable long-term browser caching for versioned CSS/JS and static vendor libraries
        if (clean_path.startswith('/js/vendor/')
                or ((clean_path.startswith('/css/') or clean_path.startswith('/js/')) and '?v=' in self.path)):
            self._immutable_static_cache = True

        super().do_GET()

    def do_HEAD(self):
        if self.path.startswith('/pdf-stream/'):
            self.path = self.path[11:]
        elif self.path == '/pdf-stream':
            self.path = '/'
        elif self.path.startswith('/pdf/'):
            self.path = self.path[4:]
        elif self.path == '/pdf':
            self.path = '/'
        clean_path = self.path.split('?', 1)[0]
        if not is_allowed_static_path(clean_path):
            self.send_error(403, "Access Forbidden: Resource not in public allowlist")
            return
        super().do_HEAD()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        from urllib.parse import unquote
        if self.path.startswith('/pdf-stream/'):
            self.path = self.path[11:]
        elif self.path.startswith('/pdf/'):
            self.path = self.path[4:]

        is_bot, bot_reason = AntiBotShield.inspect(self)
        if is_bot:
            self.log_event('SECURITY_BLOCK', 'BOT_INTERCEPT', f"Blocked {bot_reason} from IP {self.get_client_ip()} on POST {self.path}")
            self.send_response(403)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'status': 'forbidden',
                'error': 'Access Denied: Unrecognized Environment or Automated Script Detected.'
            }).encode('utf-8'))
            return

        # Strict positive integer Content-Length validation (prevents negative -1 OOM / ValueError)
        raw_cl = self.headers.get('Content-Length', '0')
        try:
            content_length = int(raw_cl)
        except (TypeError, ValueError):
            self.send_error(400, "Invalid Content-Length header")
            return
        if content_length < 0:
            self.send_error(400, "Negative Content-Length not allowed")
            return
        if content_length > MAX_UPLOAD_SIZE:
            self.log_event('SECURITY_WARN', 'PAYLOAD_TOO_LARGE', f"Blocked oversized POST ({content_length / (1024*1024):.1f} MB exceeds {MAX_UPLOAD_SIZE / (1024*1024):.0f} MB limit) on {self.path}")
            self.send_error(413, f"Payload Too Large: Request size exceeds {MAX_UPLOAD_SIZE // (1024*1024)} MB limit")
            return

        # Multi-tenant security check on decoded, lowercased POST path
        clean_path = unquote(self.path.split('?')[0]).replace('\\', '/')
        forbidden_patterns = ['/temp_compression', '/logs', '/backup', '/outputs', '/__pycache__', '.py', '.bat', '.ps1', '.sh', '.git', '..']
        if any(bad in clean_path.lower() for bad in forbidden_patterns):
            self.log_event('SECURITY_WARN', 'ACCESS_DENIED', f"Blocked unauthorized POST on restricted resource: {self.path}")
            self.send_error(403, "Access Forbidden: Protected Resource")
            return

        # Per-IP sliding-window rate limiter (DoS & heavy-job flood mitigation)
        client_ip = self.get_client_ip()
        is_heavy = clean_path in HEAVY_ROUTES
        is_init = (clean_path == '/api/session/init')
        rl_ok, retry_after = check_rate_limit(client_ip, is_heavy=is_heavy, is_init=is_init)
        if not rl_ok:
            self.log_event('SECURITY_WARN', 'RATE_LIMIT_EXCEEDED', f"Rate limit hit on {clean_path} from IP {client_ip} (retry after {retry_after}s)")
            self.send_response(429)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Retry-After', str(retry_after))
            self.end_headers()
            self.wfile.write(json.dumps({
                'success': False,
                'error': f'Too many requests. Please wait {retry_after} second(s) and retry.'
            }).encode('utf-8'))
            return

        # Global HMAC Session Auth Gate on ALL /api/* POST endpoints (except public bootstrap routes)
        public_post_routes = {'/api/session/init', '/api/ping', '/api/check-font', '/api/log'}
        verified_sid = None
        pre_parsed_payload = None
        if clean_path.startswith('/api/') and clean_path not in public_post_routes:
            verified_sid = self._resolve_verified_session(None)
            if not verified_sid and content_length > 0 and clean_path != '/api/docs/upload-chunk':
                # Fallback: inspect JSON body once for callers passing token inside payload, then rewind rfile
                raw_peek = self.rfile.read(content_length)
                self.rfile = io.BytesIO(raw_peek)
                try:
                    pre_parsed_payload = json.loads(raw_peek.decode('utf-8')) if raw_peek else {}
                except Exception:
                    pre_parsed_payload = None
                verified_sid = self._resolve_verified_session(pre_parsed_payload)
            if not verified_sid:
                self.log_event('SECURITY_WARN', 'AUTH_REQUIRED', f"Blocked unauthenticated POST to {clean_path} from IP {client_ip}")
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': False,
                    'code': 'AUTH_REQUIRED',
                    'error': 'Valid authenticated session token required.'
                }).encode('utf-8'))
                return
            ensure_session_metadata(verified_sid, client_ip, self.headers.get('User-Agent', ''))

        # Concurrency semaphore for CPU/RAM-heavy PDF operations (OCR, Compress, Deskew, Export, Batch)
        acquired_heavy = False
        if is_heavy:
            acquired_heavy = HEAVY_JOB_SEMAPHORE.acquire(timeout=HEAVY_JOB_ACQUIRE_TIMEOUT)
            if not acquired_heavy:
                self.log_event('WARN', 'CONCURRENCY_SATURATED', f"Heavy job semaphore timeout on {clean_path} for IP {client_ip}")
                self.send_response(503)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Retry-After', '5')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': False,
                    'error': 'Server is busy processing heavy PDF tasks for other users. Please retry in a few seconds.'
                }).encode('utf-8'))
                return

        try:
            self._dispatch_post(clean_path, content_length, verified_sid, pre_parsed_payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Client/proxy closed connection cleanly before response completed — never log bogus 500 tracebacks
            try:
                write_to_log_file(server_logs, f"Client disconnected mid-response on POST {clean_path}", level="WARN", action="CLIENT_DISCONNECT")
            except Exception:
                pass
        finally:
            if acquired_heavy:
                HEAVY_JOB_SEMAPHORE.release()

    def _dispatch_post(self, clean_path, content_length, verified_sid, pre_parsed_payload):
        # ======================================================================
        # PHASE 2 STREAMING DOCUMENT STORE & DELTA MUTATION ENDPOINTS
        # ======================================================================
        if streaming_routes is not None and streaming_routes.handle_post_route(
            self,
            clean_path,
            content_length,
            verified_sid=verified_sid,
            pre_parsed_payload=pre_parsed_payload,
            hooks={
                'extract_page_text_spans': extract_page_text_spans,
                'surgical_update_page_text_spans': surgical_update_page_text_spans,
                '_reflow_push_down': _reflow_push_down,
                '_reflow_delete_line': _reflow_delete_line,
                '_reflow_close_gap': _reflow_close_gap,
                '_reflow_align_headings': _reflow_align_headings,
                '_reflow_align_horizontal': _reflow_align_horizontal,
                '_reflow_join_prev_line': _reflow_join_prev_line,
                'append_session_action': append_session_action,
                'log_server_exception': log_server_exception,
            },
        ):
            return

        # ======================================================================
        # CRYPTOGRAPHIC CERTIFICATE DIGITAL SIGNING (ISO 32000-1 / PAdES-LTA)
        # ======================================================================
        if cert_signing is not None and cert_signing.handle_post_route(
            self,
            content_length,
            verified_sid=verified_sid,
            append_action_fn=append_session_action,
            pre_parsed_payload=pre_parsed_payload,
        ):
            return

        # ======================================================================
        # ISO 32000-1 / XMP FORENSIC DOCUMENT PROPERTIES (/api/document-properties)
        # ======================================================================
        if doc_properties is not None and doc_properties.handle_post_route(
            self,
            clean_path,
            content_length,
            verified_sid=verified_sid,
            pre_parsed_payload=pre_parsed_payload,
            hooks={
                'build_page_font_alias_map': _build_page_font_alias_map,
                'is_synthetic_pdf_font_name': _is_synthetic_pdf_font_name,
                'is_ghost_deleted_image': _is_ghost_deleted_image,
                'parse_xmp_metadata': streaming_store.parse_xmp_metadata if streaming_store is not None else None,
                'verify_pdf_signatures': cert_signing.verify_pdf_signatures if cert_signing is not None else None,
                'streaming_store': streaming_store,
            },
        ):
            return

        # ======================================================================
        # ENTERPRISE PRINT PREPARATION & PRINTER DISCOVERY (/api/print/*)
        # ======================================================================
        if print_engine is not None and print_engine.handle_post_route(
            self,
            content_length,
            verified_sid=verified_sid,
            append_action_fn=append_session_action,
            pre_parsed_payload=pre_parsed_payload,
        ):
            return

        # ======================================================================
        # HIGH-ROI LOCAL OFFICE, PII REDACTION, SPLIT, IMAGE & FORM SUITE
        # ======================================================================
        if office_suite_engine is not None and office_suite_engine.handle_post_route(
            self,
            clean_path,
            content_length,
            verified_sid=verified_sid,
            append_action_fn=append_session_action,
            pre_parsed_payload=pre_parsed_payload,
        ):
            return

        # ======================================================================
        # COMMERCIAL PDF FEATURE SUITE ENDPOINTS (Modular commercial_features.py)
        # ======================================================================
        if commercial_features is not None and commercial_features.handle_post_route(
            self,
            content_length,
            verified_sid=verified_sid,
            append_action_fn=append_session_action,
            pre_parsed_payload=pre_parsed_payload,
        ):
            return

        # ======================================================================
        # INFRASTRUCTURE ENDPOINTS: SESSION LIFECYCLE, HEARTBEAT, HISTORY & QUEUE
        # ======================================================================
        if self.path == '/api/session/init':
            init_payload = {}
            if content_length > 0:
                raw_init = self.rfile.read(content_length)
                try:
                    init_payload = json.loads(raw_init.decode('utf-8')) if raw_init else {}
                except Exception:
                    init_payload = {}
            client_ip = self.get_client_ip()
            user_agent = self.headers.get('User-Agent', '')
            env_info = parse_client_environment(
                user_agent,
                client_meta=init_payload,
                client_ip=client_ip,
                header_user=self.headers.get('X-User-Name', ''),
            )
            session_id = uuid.uuid4().hex
            token = create_session_token(session_id, client_ip)
            env_summary = (
                f"User: \"{env_info['user_name']}\" | Device: {env_info['device']} ({env_info['os']}) | "
                f"Browser: {env_info['browser']} | Viewport: {env_info['viewport']} | Touch: {env_info['touch']} | IP: {client_ip}"
            )
            init_ts = time.time()
            init_event = {
                'id': f"init_{session_id}",
                '_ts': init_ts,
                'timestamp': format_log_timestamp(),
                'action': 'SESSION_INITIALIZED',
                'pageIndex': 0,
                'details': f"Authenticated session initialized | {env_summary}",
                'source': 'server_core',
                'user': env_info['user_name']
            }
            with SESSION_LOCK:
                # Cap total in-memory metadata sessions to prevent unbounded DoS growth
                if len(SESSION_REGISTRY) >= 1000:
                    oldest_sid = min(SESSION_REGISTRY.keys(), key=lambda k: SESSION_REGISTRY[k].get('last_heartbeat', 0))
                    SESSION_REGISTRY.pop(oldest_sid, None)
                SESSION_REGISTRY[session_id] = {
                    'session_id': session_id,
                    'client_ip': client_ip,
                    'user_agent': user_agent,
                    'user_name': env_info['user_name'],
                    'device': env_info['device'],
                    'os': env_info['os'],
                    'browser': env_info['browser'],
                    'viewport': env_info['viewport'],
                    'touch': env_info['touch'],
                    'created_at': init_ts,
                    'last_heartbeat': init_ts,
                    'last_interaction': init_ts,
                    'uncommitted_count': 0,
                    'history': [init_event]
                }
            # Persist canonical SESSION_INITIALIZED to shared cross-worker JSONL so all 4 workers return identical ledgers
            _persist_session_event_jsonl(session_id, init_event)
            self.log_event('INFO', 'SESSION_INIT', f"Initialized session [{session_id[:8]}] | {env_summary}")
            is_https = (self.headers.get('X-Forwarded-Proto', '').lower() == 'https')
            cookie_val = f"pdfeditor_sid={token}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if is_https else "")
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Set-Cookie', cookie_val)
            self.end_headers()
            self.wfile.write(json.dumps({
                'success': True,
                'sessionId': session_id,
                'token': token,
                'clientEnv': env_info,
                'heartbeatIntervalMs': 25000,
                'partitionTimeoutMs': 300000,
                'maxIdleTimeoutMs': 1800000
            }).encode('utf-8'))
            return

        if self.path == '/api/session/client-profile':
            post_data = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
            except Exception:
                payload = {}
            client_ip = self.get_client_ip()
            env_info = parse_client_environment(
                self.headers.get('User-Agent', ''),
                client_meta=payload,
                client_ip=client_ip,
                header_user=self.headers.get('X-User-Name', ''),
            )
            env_summary = (
                f"User: \"{env_info['user_name']}\" | Device: {env_info['device']} ({env_info['os']}) | "
                f"Browser: {env_info['browser']} | Viewport: {env_info['viewport']} | Touch: {env_info['touch']} | IP: {client_ip}"
            )
            if verified_sid:
                with SESSION_LOCK:
                    sess = SESSION_REGISTRY.get(verified_sid)
                    if sess is not None:
                        sess['user_name'] = env_info['user_name']
                        sess['device'] = env_info['device']
                        sess['os'] = env_info['os']
                        sess['browser'] = env_info['browser']
                        sess['viewport'] = env_info['viewport']
                        sess['touch'] = env_info['touch']
                append_session_action(verified_sid, 'CLIENT_PROFILE_UPDATED', env_summary, page_index=0, source='server_core', user_name=env_info['user_name'])
            self.log_event('INFO', 'CLIENT_PROFILE', f"[{verified_sid[:8] if verified_sid else 'anon'}] {env_summary}")
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True, 'clientEnv': env_info}).encode('utf-8'))
            return

        if self.path == '/api/session/heartbeat':
            post_data = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
            except Exception:
                payload = {}

            client_ip = self.get_client_ip()
            req_sid = payload.get('sessionId') or payload.get('session_id')

            if GLOBAL_SHUTDOWN_IN_PROGRESS:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'status': 'shutdown',
                    'emergencySave': True,
                    'message': 'Server shutdown in progress. Save state locally.'
                }).encode('utf-8'))
                return

            if req_sid and verified_sid != req_sid:
                now_ts = format_log_timestamp()
                disconnect_vector = f"Timestamp: {now_ts} | IP: {client_ip} | SessionMismatch: {req_sid[:8]}"
                self.log_event('WARN', 'SESSION_HEARTBEAT_DROPOUT', f"Ping dropout vector: {disconnect_vector}")
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'status': 'invalid_session',
                    'error': 'Session token mismatch.'
                }).encode('utf-8'))
                return

            sess = ensure_session_metadata(verified_sid, client_ip, self.headers.get('User-Agent', ''))
            with SESSION_LOCK:
                sess['last_heartbeat'] = time.time()
                total_actions = len(sess.get('history', []))

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'status': 'ok',
                'serverTime': time.time(),
                'isShuttingDown': False,
                'totalActions': total_actions
            }).encode('utf-8'))
            return

        if self.path in ('/api/session/history', '/api/session-history'):
            if content_length > 0:
                self.rfile.read(content_length)  # drain body cleanly; never reflect request body into response
            sess = ensure_session_metadata(verified_sid, self.get_client_ip(), self.headers.get('User-Agent', ''))
            history_list, resolved_user = get_merged_session_history(verified_sid, sess)
            safe_sid = html.escape(str(verified_sid or ''), quote=True)
            safe_user = html.escape(_sanitize_display_name(resolved_user) or 'User', quote=True)

            payload_bytes = json.dumps({
                'success': True,
                'sessionId': safe_sid,
                'userName': safe_user,
                'count': len(history_list),
                'history': history_list
            }, ensure_ascii=True).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(payload_bytes)
            return

        if self.path in ('/api/session/record-action', '/api/session/log-action'):
            post_data = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                session_id = verified_sid
                action = payload.get('action', 'CLIENT_ACTION')
                details = payload.get('details', 'Client state mutation')
                req_user_name = str(payload.get('userName') or self.headers.get('X-User-Name') or '').strip()[:80]
                p_raw = payload.get('pageIndex', payload.get('page_index', 0))
                try:
                    p_idx = int(p_raw) if p_raw is not None and str(p_raw).strip().lstrip('-').isdigit() else 0
                except Exception:
                    p_idx = 0
                append_session_action(session_id, action, details, page_index=p_idx, source="client_ui", user_name=(req_user_name if req_user_name and req_user_name != 'User' else None))
                try:
                    with SESSION_LOCK:
                        _s_meta = SESSION_REGISTRY.get(session_id) or {}
                    _u_name = _s_meta.get('user_name') or self.headers.get('X-User-Name') or 'User'
                    _dev = _s_meta.get('device')
                    _brw = _s_meta.get('browser')
                    if not _dev or not _brw:
                        _env = parse_client_environment(self.headers.get('User-Agent', ''), client_ip=self.get_client_ip(), header_user=_u_name)
                        _u_name = _env['user_name']
                        _dev = _env['device']
                        _brw = _env['browser']
                    write_to_log_file(get_daily_log_path('pdf_editor'), f"[{session_id[:8]}] [User: {_u_name} | {_dev} / {_brw}] (Page {p_idx + 1}) {details}", level='INFO', action=action)
                except Exception as ex_log:
                    log_diagnostic_exception("Writing client action log", "record-action", ex_log)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': True}).encode('utf-8'))
                return
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except Exception as ex_rec:
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'error': str(ex_rec)}).encode('utf-8'))
                except Exception:
                    pass
                return

        if self.path == '/api/session/queue-sync':
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                session_id = verified_sid
                mutations = payload.get('mutations', [])

                replayed = 0
                for mut in mutations:
                    m_type = mut.get('type', 'OFFLINE_AUDIT_LOG')
                    m_details = mut.get('details', 'Batched offline audit entry')
                    m_page = int(mut.get('pageIndex', 0))
                    append_session_action(session_id, f"AUDIT_{m_type}", m_details, page_index=m_page, source="queue_audit")
                    replayed += 1

                self.log_event('INFO', 'QUEUE_SYNC', f"Recorded {replayed} offline audit entries for session [{session_id[:8]}]")
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'replayedCount': replayed,
                    'loggedOnly': True,
                    'pdfMutationsApplied': False
                }).encode('utf-8'))
                return
            except Exception as e:
                self.log_event('ERROR', 'QUEUE_SYNC_FAILED', f"Failed replaying queue: {e}")
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path in ('/api/session/liquidate', '/api/liquidate-document', '/api/close-document'):
            if content_length > 0:
                self.rfile.read(content_length)
            try:
                session_id = verified_sid
                is_full_session_end = (self.path == '/api/session/liquidate')
                if is_full_session_end:
                    with SESSION_LOCK:
                        if session_id and session_id in SESSION_REGISTRY:
                            SESSION_REGISTRY.pop(session_id, None)
                            self.log_event('INFO', 'SESSION_LIQUIDATE', f"Cleanly liquidated in-memory session metadata [{session_id[:8]}]")
                    if streaming_store is not None and session_id:
                        streaming_store.delete_session_store(session_id)
                else:
                    append_session_action(session_id, 'DOCUMENT_CLOSED', "Closed active document in browser workspace", page_index=0, source='server_core')

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                if is_full_session_end:
                    self.send_header('Set-Cookie', 'pdfeditor_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict')
                self.end_headers()
                self.wfile.write(json.dumps({'success': True, 'liquidated': is_full_session_end}).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if clean_path == '/api/log':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                entries = payload.get('entries') if isinstance(payload, dict) and isinstance(payload.get('entries'), list) else [payload]
                target_file = pdf_editor_logs
                client_ip = self.get_client_ip()
                written = 0
                for entry in entries[:60]:
                    if not isinstance(entry, dict):
                        continue
                    source = str(entry.get('source') or entry.get('component') or 'app').lower()[:48]
                    action = str(entry.get('action') or entry.get('actionType', 'LOG'))[:80]
                    details = str(entry.get('details', ''))[:4000]
                    level = str(entry.get('level') or 'INFO').upper()[:16]
                    target_component_id = str(entry.get('targetComponentId') or entry.get('targetId', ''))[:80]
                    stack = str(entry.get('stack') or '')[:4000]

                    formatted_details = f"[{client_ip}] [Source: {source}] [Target: {target_component_id}] {details}" if target_component_id else f"[{client_ip}] [Source: {source}] {details}"
                    if stack:
                        formatted_details += f"\nStack Trace:\n{stack}"

                    write_to_log_file(target_file, formatted_details, level=level, action=action)
                    if level in ('ERROR', 'EXCEPTION', 'WARN', 'WARNING', 'SECURITY'):
                        write_to_log_file(server_logs, formatted_details, level=level, action=action)
                    written += 1

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'ok', 'count': written}).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/log", "do_POST", e)
                self.send_response(400)
                self.end_headers()
                return

        if self.path == '/api/check-pdf-security':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', None)

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_encrypted = doc_has_encryption(doc)
                    needs_pass = bool(doc.needs_pass)
                    auth_type = 'none'
                    is_authenticated = False
                    decrypted_b64 = None

                    if is_encrypted:
                        if doc.needs_pass:
                            if password:
                                auth_code = doc.authenticate(password)
                                if auth_code > 0:
                                    is_authenticated = True
                                    auth_type = 'owner' if bool(auth_code & 4) else 'user'
                                    dec_bytes = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, deflate=True)
                                    decrypted_b64 = base64.b64encode(dec_bytes).decode('utf-8')
                        else:
                            # Opened without password prompt (empty user password with owner password)
                            is_authenticated = True
                            auth_type = 'user'
                            if password:
                                auth_code = doc.authenticate(password)
                                if bool(auth_code & 4):
                                    auth_type = 'owner'
                            needs_pass = False
                            dec_bytes = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, deflate=True)
                            decrypted_b64 = base64.b64encode(dec_bytes).decode('utf-8')

                    permissions = {
                        'canPrint': bool(doc.permissions & pymupdf.PDF_PERM_PRINT) if is_encrypted else True,
                        'canModify': bool(doc.permissions & pymupdf.PDF_PERM_MODIFY) if is_encrypted else True,
                        'canCopy': bool(doc.permissions & pymupdf.PDF_PERM_COPY) if is_encrypted else True,
                        'canAnnotate': bool(doc.permissions & pymupdf.PDF_PERM_ANNOTATE) if is_encrypted else True,
                        'canAssemble': bool(doc.permissions & pymupdf.PDF_PERM_ASSEMBLE) if is_encrypted else True,
                    }
                finally:
                    doc.close()

                res = {
                    'success': True,
                    'isEncrypted': is_encrypted,
                    'needsPassword': needs_pass,
                    'isAuthenticated': is_authenticated,
                    'authType': auth_type,
                    'permissions': permissions,
                    'decrypted_pdf_base64': decrypted_b64
                }
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/decrypt-pdf':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', '') or ''

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_encrypted = doc_has_encryption(doc)
                    if not is_encrypted:
                        decrypted_b64 = base64.b64encode(pdf_bytes).decode('utf-8')
                        res = {
                            'success': True,
                            'valid': True,
                            'pdf_base64': decrypted_b64,
                            'isEncrypted': False,
                            'authType': 'none',
                            'permissions': {'canPrint': True, 'canModify': True, 'canCopy': True, 'canAnnotate': True, 'canAssemble': True}
                        }
                    else:
                        if doc.needs_pass:
                            auth_code = doc.authenticate(password)
                            if auth_code == 0:
                                res = {'success': False, 'valid': False, 'error': 'Incorrect password'}
                            else:
                                auth_type = 'owner' if bool(auth_code & 4) else 'user'
                                permissions = {
                                    'canPrint': bool(doc.permissions & pymupdf.PDF_PERM_PRINT),
                                    'canModify': bool(doc.permissions & pymupdf.PDF_PERM_MODIFY),
                                    'canCopy': bool(doc.permissions & pymupdf.PDF_PERM_COPY),
                                    'canAnnotate': bool(doc.permissions & pymupdf.PDF_PERM_ANNOTATE),
                                    'canAssemble': bool(doc.permissions & pymupdf.PDF_PERM_ASSEMBLE),
                                }
                                dec_bytes = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, deflate=True)
                                decrypted_b64 = base64.b64encode(dec_bytes).decode('utf-8')
                                res = {
                                    'success': True,
                                    'valid': True,
                                    'pdf_base64': decrypted_b64,
                                    'isEncrypted': True,
                                    'authType': auth_type,
                                    'permissions': permissions
                                }
                        else:
                            auth_type = 'user'
                            if password:
                                auth_code = doc.authenticate(password)
                                if bool(auth_code & 4):
                                    auth_type = 'owner'
                            permissions = {
                                'canPrint': bool(doc.permissions & pymupdf.PDF_PERM_PRINT),
                                'canModify': bool(doc.permissions & pymupdf.PDF_PERM_MODIFY),
                                'canCopy': bool(doc.permissions & pymupdf.PDF_PERM_COPY),
                                'canAnnotate': bool(doc.permissions & pymupdf.PDF_PERM_ANNOTATE),
                                'canAssemble': bool(doc.permissions & pymupdf.PDF_PERM_ASSEMBLE),
                            }
                            dec_bytes = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, deflate=True)
                            decrypted_b64 = base64.b64encode(dec_bytes).decode('utf-8')
                            res = {
                                'success': True,
                                'valid': True,
                                'pdf_base64': decrypted_b64,
                                'isEncrypted': True,
                                'authType': auth_type,
                                'permissions': permissions
                            }
                finally:
                    doc.close()
                if res.get('success') and res.get('isEncrypted'):
                    append_session_action(verified_sid, 'PROTECT_UNLOCK', f"Unlocked encrypted PDF ({res.get('authType', 'user')} access)", page_index=0, source='server_protect')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/verify-pdf-password':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', '')

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_enc = doc_has_encryption(doc)
                    if not is_enc:
                        res = {'success': True, 'valid': True, 'authType': 'owner', 'permissions': {'canPrint': True, 'canModify': True, 'canCopy': True, 'canAnnotate': True, 'canAssemble': True}}
                    else:
                        auth_code = doc.authenticate(password)
                        # On owner-password-only PDFs (needs_pass == False), empty/wrong password returns 2 (user) instead of >=4 (owner)
                        is_owner = bool(auth_code & 4)
                        if (not doc.needs_pass) and (not is_owner):
                            res = {'success': True, 'valid': False, 'authType': 'user', 'error': 'Incorrect owner password'}
                        elif auth_code > 0:
                            auth_type = 'owner' if is_owner else 'user'
                            permissions = {
                                'canPrint': bool(doc.permissions & pymupdf.PDF_PERM_PRINT),
                                'canModify': bool(doc.permissions & pymupdf.PDF_PERM_MODIFY),
                                'canCopy': bool(doc.permissions & pymupdf.PDF_PERM_COPY),
                                'canAnnotate': bool(doc.permissions & pymupdf.PDF_PERM_ANNOTATE),
                                'canAssemble': bool(doc.permissions & pymupdf.PDF_PERM_ASSEMBLE),
                            }
                            res = {'success': True, 'valid': True, 'authType': auth_type, 'permissions': permissions}
                        else:
                            res = {'success': True, 'valid': False, 'error': 'Incorrect password'}
                finally:
                    doc.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/set-pdf-security':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                action = payload.get('action', 'protect')
                current_password = payload.get('current_password', None)

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_enc = doc_has_encryption(doc)
                    if is_enc:
                        if current_password is None:
                            raise ValueError("Current owner password is required to modify or remove PDF security.")
                        auth_code = doc.authenticate(current_password)
                        if not bool(auth_code & 4):
                            raise ValueError("Current owner password was incorrect.")

                    if action in ('protect', 'change'):
                        user_pw = payload.get('user_password', '') or ''
                        owner_pw = payload.get('owner_password', '') or ''
                        is_restricted = payload.get('is_restricted', False) or bool(owner_pw)
                        actual_owner_pw = owner_pw if (is_restricted and owner_pw) else user_pw
                        perm_dict = payload.get('permissions', {})
                        perm = 0
                        if perm_dict.get('canPrint', True):
                            perm |= pymupdf.PDF_PERM_PRINT
                        if perm_dict.get('canCopy', True):
                            perm |= pymupdf.PDF_PERM_COPY
                        if perm_dict.get('canModify', True):
                            perm |= pymupdf.PDF_PERM_MODIFY
                        if perm_dict.get('canAnnotate', True):
                            perm |= pymupdf.PDF_PERM_ANNOTATE
                        if perm_dict.get('canAssemble', True):
                            perm |= pymupdf.PDF_PERM_ASSEMBLE

                        out_bytes = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=user_pw, owner_pw=actual_owner_pw, permissions=perm, deflate=True)
                        out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                        self.log_event('INFO', 'TASK_SET_SECURITY', f"Applied AES-256 password protection to PDF")
                        append_session_action(verified_sid, 'PROTECT_ENCRYPT', f"Applied AES-256 password protection ({action})", page_index=0, source='server_protect')
                        res = {
                            'success': True,
                            'pdf_base64': out_b64,
                            'isEncrypted': True,
                            'hasUserPassword': bool(user_pw),
                            'hasOwnerPassword': bool(is_restricted and owner_pw),
                            'authType': 'both' if (user_pw and is_restricted and owner_pw) else ('owner' if (is_restricted and owner_pw) else 'user')
                        }
                    elif action == 'remove':
                        clean_doc = pymupdf.open()
                        try:
                            clean_doc.insert_pdf(doc)
                            try:
                                if doc.metadata:
                                    clean_doc.set_metadata(doc.metadata)
                            except Exception:
                                pass
                            out_bytes = clean_doc.tobytes(garbage=4, deflate=True)
                        finally:
                            clean_doc.close()
                        out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                        self.log_event('INFO', 'TASK_REMOVE_SECURITY', f"Permanently removed all User and Owner PDF password protection")
                        append_session_action(verified_sid, 'PROTECT_REMOVE_SECURITY', "Permanently removed PDF password protection", page_index=0, source='server_protect')
                        res = {
                            'success': True,
                            'pdf_base64': out_b64,
                            'isEncrypted': False,
                            'hasUserPassword': False,
                            'hasOwnerPassword': False,
                            'authType': 'none'
                        }
                    else:
                        raise ValueError(f"Unknown action '{action}'")
                finally:
                    doc.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/extract-image-rects':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                req_doc_id = payload.get('docId')
                import pymupdf
                if req_doc_id and not raw_b64 and streaming_store is not None:
                    _, abs_pdf_p, _ = streaming_store.assemble_document_to_file(verified_sid, req_doc_id, password=payload.get('password'))
                    doc = pymupdf.open(abs_pdf_p)
                else:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    pdf_bytes = base64.b64decode(raw_b64)
                    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                if doc.is_encrypted and payload.get('password'):
                    doc.authenticate(payload['password'])
                total_pages = len(doc)
                req_indices = payload.get('pageIndices')
                if isinstance(req_indices, list) and len(req_indices) > 0:
                    scan_indices = [int(i) for i in req_indices if isinstance(i, int) and 0 <= i < total_pages]
                else:
                    max_eager = int(payload.get('maxPages', 20 if total_pages > 25 else total_pages))
                    scan_indices = list(range(min(total_pages, max(1, max_eager))))

                pages_images = [[] for _ in range(total_pages)]
                t_start = time.monotonic()
                time_budget = 8.0

                for page_idx in scan_indices:
                    if (time.monotonic() - t_start) > time_budget:
                        break
                    page = doc[page_idx]
                    rect = page.rect
                    page_w = rect.width
                    page_h = rect.height
                    img_info = page.get_image_info(xrefs=True)
                    page_rects = []
                    for item in img_info:
                        if _is_ghost_deleted_image(item):
                            continue
                        bbox = item.get('bbox')
                        if bbox:
                            x0, y0, x1, y1 = bbox
                            w = x1 - x0
                            h = y1 - y0
                            if w >= 5 and h >= 5:
                                is_full_page = (w >= page_w * 0.8 and h >= page_h * 0.8) or ((w * h) >= (page_w * page_h * 0.65))
                                if not is_full_page:
                                    page_rects.append({
                                        'left': x0,
                                        'top': y0,
                                        'width': w,
                                        'height': h,
                                        'pageWidth': page_w,
                                        'pageHeight': page_h,
                                        'xref': item.get('xref', 0),
                                        'bbox': [x0, y0, x1, y1]
                                    })
                    pages_images[page_idx] = page_rects

                # Check comment gutter on first 3 pages only (avoids 90s+ get_drawings() scan on 171-page technical PDFs!)
                doc_comment_gutter = None
                for p_idx in range(min(3, total_pages)):
                    if (time.monotonic() - t_start) > (time_budget + 2.0):
                        break
                    p = doc[p_idx]
                    pw = p.rect.width
                    ph = p.rect.height
                    try:
                        blocks = p.get_text("blocks")
                        for b in blocks:
                            if len(b) > 4 and b[0] > pw * 0.45:
                                b_text = str(b[4]).lower()
                                if "commented [" in b_text or "[author" in b_text:
                                    detected = round(b[0] - 25)
                                    if 150 < detected < pw - 50:
                                        doc_comment_gutter = detected
                                        break
                    except Exception as ex_cg1:
                        log_diagnostic_exception("Detecting comment gutter via text blocks", "do_POST /api/extract-image-rects", ex_cg1)
                    if doc_comment_gutter:
                        break

                    try:
                        drawings = p.get_drawings()
                        for d in drawings:
                            r = d.get('rect')
                            if r and r.x0 > pw * 0.45:
                                if (r.x1 >= pw - 15) and (r.y1 - r.y0 > 150):
                                    detected = round(r.x0)
                                    if 150 < detected < pw - 50:
                                        doc_comment_gutter = detected
                                        break
                                elif (r.x1 - r.x0) <= 4 and (r.y1 - r.y0 > ph * 0.3):
                                    detected = round(r.x0 - 20)
                                    if 150 < detected < pw - 50:
                                        doc_comment_gutter = detected
                                        break
                    except Exception as ex_cg2:
                        log_diagnostic_exception("Detecting comment gutter via drawings", "do_POST /api/extract-image-rects", ex_cg2)
                    if doc_comment_gutter:
                        break

                response_body = json.dumps({
                    'success': True,
                    'pages': pages_images,
                    'scannedPages': scan_indices,
                    'commentGutter': doc_comment_gutter
                }).encode('utf-8')
                doc.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(response_body)
                return
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except Exception as e:
                log_server_exception("Extracting image rects", "do_POST /api/extract-image-rects", e, exc_info=True)
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                except Exception:
                    pass
                return

        if self.path == '/api/apply-redactions':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                session_id = verified_sid
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                redactions = payload.get('redactions', [])
                password = payload.get('password', None)

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)

                    redact_count = apply_destructive_redactions(doc, redactions)

                    if is_orig_enc and password:
                        sanitized_bytes = doc.tobytes(garbage=4, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        sanitized_bytes = doc.tobytes(garbage=4, clean=True, deflate=True)
                finally:
                    doc.close()

                append_session_action(session_id, 'REDACTION_APPLY', f"Applied {redact_count} destructive redactions across document", page_index=0, source='server_redact')

                sanitized_b64 = base64.b64encode(sanitized_bytes).decode('utf-8')
                self.log_event('SUCCESS', 'TASK_REDACT', f"Applied true stream redaction to {redact_count} areas across document")

                res = {
                    'success': True,
                    'pdf_base64': sanitized_b64,
                    'redactions_applied': redact_count
                }
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.log_event('ERROR', 'TASK_REDACT_FAILED', f"Exception in /api/apply-redactions: {str(e)}")
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/delete-pdf-image':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                session_id = verified_sid
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                page_index = int(payload.get('page_index', 0))
                xref = int(payload.get('xref', 0))
                bbox = payload.get('bbox', None)

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    pwd = payload.get('password')
                    if is_orig_enc and pwd:
                        doc.authenticate(pwd)

                    if 0 <= page_index < len(doc):
                        page = doc[page_index]
                        # Check whether this xref is shared across other pages before globally deleting the XObject
                        xref_used_elsewhere = False
                        if xref > 0:
                            for other_i in range(len(doc)):
                                if other_i == page_index:
                                    continue
                                if any(img[0] == xref for img in doc[other_i].get_images()):
                                    xref_used_elsewhere = True
                                    break

                        if xref > 0 and not xref_used_elsewhere:
                            try:
                                if hasattr(page, 'delete_image'):
                                    page.delete_image(xref)
                                elif hasattr(doc, 'delete_object'):
                                    doc.delete_object(xref)
                            except Exception as ex_xref:
                                log_diagnostic_exception(f"Deleting image XObject xref {xref}", "server.delete-pdf-image", ex_xref)
                        elif bbox and len(bbox) == 4:
                            # Shared image across multiple pages: redact pixels ONLY inside this page's bbox
                            x0, y0, x1, y1 = [float(c) for c in bbox]
                            page.add_redact_annot(pymupdf.Rect(x0, y0, x1, y1), fill=(1, 1, 1))
                            img_mode = getattr(pymupdf, 'PDF_REDACT_IMAGE_PIXELS', pymupdf.PDF_REDACT_IMAGE_NONE)
                            page.apply_redactions(images=img_mode)

                    if is_orig_enc and pwd:
                        sanitized_bytes = doc.tobytes(garbage=1, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=pwd, owner_pw=pwd, permissions=orig_perms)
                    else:
                        sanitized_bytes = doc.tobytes(garbage=1, clean=True, deflate=True)

                    remaining_rects = []
                    if 0 <= page_index < len(doc):
                        p = doc[page_index]
                        pw = p.rect.width
                        ph = p.rect.height
                        img_info = p.get_image_info(xrefs=True)
                        for item in img_info:
                            ibox = item.get('bbox')
                            if ibox:
                                ix0, iy0, ix1, iy1 = ibox
                                iw = ix1 - ix0
                                ih = iy1 - iy0
                                raw_w = item.get('width', 0)
                                raw_h = item.get('height', 0)
                                if iw >= 5 and ih >= 5 and raw_w > 1 and raw_h > 1:
                                    is_full_page = (iw >= pw * 0.8 and ih >= ph * 0.8) or ((iw * ih) >= (pw * ph * 0.65))
                                    if not is_full_page:
                                        remaining_rects.append({
                                            'left': ix0,
                                            'top': iy0,
                                            'width': iw,
                                            'height': ih,
                                            'pageWidth': pw,
                                            'pageHeight': ph,
                                            'xref': item.get('xref', 0),
                                            'bbox': [ix0, iy0, ix1, iy1]
                                        })
                finally:
                    doc.close()

                append_session_action(session_id, 'IMAGE_DELETE', f"Permanently eradicated image XRef {xref} on Page {page_index + 1}", page_index=page_index, source='server_edit')
                sanitized_b64 = base64.b64encode(sanitized_bytes).decode('utf-8')

                self.log_event('INFO', 'TASK_DELETE_PDF_IMAGE', f"Permanently eradicated PDF image on Page {page_index + 1} (xref: {xref})")
                response_body = json.dumps({
                    'success': True,
                    'pdf_base64': sanitized_b64,
                    'remaining_rects': remaining_rects
                }).encode('utf-8')

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(response_body)
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/get-pdf-image':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                page_index = int(payload.get('page_index', 0))
                xref = int(payload.get('xref', 0))
                bbox = payload.get('bbox', None)

                target_dpi = int(payload.get('dpi', 300))
                if target_dpi < 72 or target_dpi > 600:
                    target_dpi = 300

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    if doc_has_encryption(doc) and payload.get('password'):
                        doc.authenticate(payload['password'])
                    image_data_url = None
                    if 0 <= page_index < len(doc):
                        page = doc[page_index]
                        if xref == 0 and bbox and len(bbox) == 4:
                            x0, y0, x1, y1 = bbox
                            for item in page.get_image_info(xrefs=True):
                                if _is_ghost_deleted_image(item):
                                    continue
                                ibox = item.get('bbox')
                                if ibox and abs(ibox[0] - x0) < 15 and abs(ibox[1] - y0) < 15:
                                    xref = item.get('xref', 0)
                                    break
                        if xref > 0:
                            try:
                                base_pix = pymupdf.Pixmap(doc, xref)
                                img_info = doc.extract_image(xref)
                                smask_xref = img_info.get("smask", 0) if img_info else 0
                                if smask_xref > 0:
                                    try:
                                        mask_pix = pymupdf.Pixmap(doc, smask_xref)
                                        pix = pymupdf.Pixmap(base_pix, mask_pix)
                                    except Exception:
                                        pix = base_pix
                                else:
                                    pix = base_pix

                                if pix.n >= 5:
                                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)

                                # Verify if native stream resolution is high enough (at least 75% of target 300 DPI box)
                                use_native = True
                                if bbox and len(bbox) == 4:
                                    bw = abs(bbox[2] - bbox[0])
                                    bh = abs(bbox[3] - bbox[1])
                                    expected_w = bw * (target_dpi / 72.0)
                                    expected_h = bh * (target_dpi / 72.0)
                                    if pix.width < expected_w * 0.75 or pix.height < expected_h * 0.75:
                                        use_native = False

                                if use_native:
                                    img_bytes = pix.tobytes("png")
                                    image_data_url = "data:image/png;base64," + base64.b64encode(img_bytes).decode('utf-8')
                            except Exception as ex_extract:
                                log_diagnostic_exception(f"Extracting native image xref {xref}", "server.get-pdf-image", ex_extract)

                        # High-fidelity vector/raster clip fallback at specified DPI
                        if not image_data_url and bbox and len(bbox) == 4:
                            try:
                                clip_rect = pymupdf.Rect(bbox[0], bbox[1], bbox[2], bbox[3])
                                matrix = pymupdf.Matrix(target_dpi / 72.0, target_dpi / 72.0)
                                clip_pix = page.get_pixmap(matrix=matrix, clip=clip_rect, alpha=True)
                                img_bytes = clip_pix.tobytes("png")
                                image_data_url = "data:image/png;base64," + base64.b64encode(img_bytes).decode('utf-8')
                            except Exception as ex_clip:
                                log_diagnostic_exception(f"Fallback clip rendering bbox {bbox}", "server.get-pdf-image", ex_clip)
                finally:
                    doc.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': True, 'dataUrl': image_data_url, 'image_data_url': image_data_url}).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/get-annotations':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            doc = None
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                req_doc_id = payload.get('docId')
                password = payload.get('password', None)
                doc_sig = payload.get('docSignature', payload.get('doc_signature', ''))

                import pymupdf
                if req_doc_id and not raw_b64 and streaming_store is not None:
                    _, abs_pdf_p, _ = streaming_store.assemble_document_to_file(verified_sid, req_doc_id, password=password)
                    doc = pymupdf.open(abs_pdf_p)
                else:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    pdf_bytes = base64.b64decode(raw_b64)
                    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                if doc_has_encryption(doc) and password:
                    doc.authenticate(password)

                annotations_by_page = []
                for p_idx, page in enumerate(doc):
                    page_annots = []
                    annot_list = list(page.annots())
                    comments_by_key = {}
                    comments_by_xref = {}
                    comments_by_nm = {}
                    pending_replies = []

                    for annot in annot_list:
                        t_id, t_name = annot.type

                        # 1. Skip stand-alone Popup annotations (t_id 16) - they are subordinate UI windows in Acrobat
                        if t_id == 16 or t_name == 'Popup':
                            continue

                        info_content = annot.info.get('content', '') or ''
                        info_title = annot.info.get('title', '') or 'User'
                        info_subject = annot.info.get('subject', '') or ''

                        # Extract /NM, /IRT, /RT per ISO 32000-1
                        nm_val = doc.xref_get_key(annot.xref, 'NM')
                        raw_nm = nm_val[1].strip('()') if (nm_val and nm_val[0] == 'string') else ''

                        irt_val = doc.xref_get_key(annot.xref, 'IRT')
                        parent_xref = None
                        parent_nm = ''
                        if irt_val:
                            if irt_val[0] == 'xref':
                                try:
                                    parent_xref = int(irt_val[1].split()[0])
                                    p_nm_val = doc.xref_get_key(parent_xref, 'NM')
                                    if p_nm_val and p_nm_val[0] == 'string':
                                        parent_nm = p_nm_val[1].strip('()')
                                except Exception as ex_pnm:
                                    log_diagnostic_exception("Getting parent NM key", "get_page_annotations", ex_pnm)
                            elif irt_val[0] == 'string':
                                parent_nm = irt_val[1].strip('()')
                            elif irt_val[0] == 'name':
                                parent_nm = irt_val[1].strip('/')

                        rt_val = doc.xref_get_key(annot.xref, 'RT')
                        raw_rt = rt_val[1].strip('/') if (rt_val and rt_val[0] == 'name') else ''

                        is_editor_pin = bool(raw_nm.endswith('_pin'))
                        is_reply = bool((raw_rt == 'R' or parent_xref is not None or (parent_nm and not parent_nm.endswith('_pin'))) and not is_editor_pin)

                        if is_reply:
                            pending_replies.append({
                                'xref': annot.xref,
                                'parent_xref': parent_xref,
                                'parent_nm': parent_nm,
                                'author': info_title,
                                'text': info_content,
                                'createdAt': annot.info.get('modDate') or annot.info.get('creationDate') or '',
                                'id': raw_nm or f"reply_{annot.xref}"
                            })
                            continue

                        annot_type = None
                        # In PDF/Acrobat, comments are Text notes (0), FreeText callouts (2), or Highlights/Rectangles with content or subject metadata
                        if (t_id in [0, 2] or t_name in ['Text', 'FreeText']) or (info_content.strip() and (t_id in [4, 8, 9, 11] or t_name in ['Highlight', 'Underline', 'StrikeOut', 'Square'])) or (info_subject.startswith('{') and ('"origRect"' in info_subject or '"ax"' in info_subject)):
                            annot_type = 'comment'
                        elif t_id == 8 or t_name == 'Highlight':
                            annot_type = 'highlight'
                        elif t_id == 9 or t_name == 'Underline':
                            annot_type = 'underline'
                        elif t_id == 11 or t_name == 'StrikeOut':
                            annot_type = 'strikethrough'

                        if annot_type:
                            pr = annot.rect
                            rect = [round(pr.x0, 2), round(pr.y0, 2), round(pr.x1, 2), round(pr.y1, 2)]
                            colors = annot.colors or {}
                            col_tuple = colors.get('stroke') or colors.get('fill')
                            if col_tuple and len(col_tuple) >= 3:
                                r_val = int(col_tuple[0] * 255)
                                g_val = int(col_tuple[1] * 255)
                                b_val = int(col_tuple[2] * 255)
                                color_hex = f"#{r_val:02x}{g_val:02x}{b_val:02x}"
                            else:
                                color_hex = '#ffff80' if annot_type == 'comment' else ('#ffff80' if annot_type == 'highlight' else ('#ef4444' if annot_type == 'strikethrough' else '#000000'))

                            sw = 2
                            if annot.border and isinstance(annot.border, dict) and 'width' in annot.border:
                                sw = annot.border['width']
                            else:
                                try:
                                    bs_val = doc.xref_get_key(annot.xref, 'BS')
                                    if bs_val[0] in ('xref', 'dict'):
                                        m_w = re.search(r'/W\s+([\d\.]+)', bs_val[1])
                                        if m_w:
                                            sw = float(m_w.group(1))
                                except Exception as ex_bs:
                                    log_diagnostic_exception("Parsing annotation BS width", "get_page_annotations", ex_bs)

                            if annot_type != 'comment':
                                page_annots.append({
                                    'id': raw_nm or f"annot_{p_idx}_{len(page_annots)}_{annot_type}",
                                    'type': annot_type,
                                    'rect': rect,
                                    'color': color_hex,
                                    'strokeWidth': sw
                                })
                            else:
                                meta = {}
                                if info_subject.startswith('{') and ('"origRect"' in info_subject or '"ax"' in info_subject):
                                    try:
                                        meta = json.loads(info_subject)
                                    except Exception as ex_meta:
                                        log_diagnostic_exception("Parsing comment metadata JSON", "get_page_annotations", ex_meta)

                                orig_r = meta.get('origRect') or rect

                                # Derive canonical key using /NM, /IRT, or metadata
                                if raw_nm.startswith('PDFEDIT_'):
                                    canonical_id = raw_nm[:-4] if raw_nm.endswith('_pin') else raw_nm
                                elif parent_nm.startswith('PDFEDIT_'):
                                    canonical_id = parent_nm
                                elif parent_nm:
                                    canonical_id = parent_nm
                                elif raw_nm:
                                    canonical_id = raw_nm
                                else:
                                    canonical_id = f"coord_{round(orig_r[0])}_{round(orig_r[1])}"

                                # Deduplicate: check by canonical_id, xref, NM, or match companion annotations from Acrobat
                                target_dict = comments_by_key.get(canonical_id)
                                if not target_dict and parent_xref and parent_xref in comments_by_xref:
                                    target_dict = comments_by_xref[parent_xref]
                                if not target_dict and parent_nm and parent_nm in comments_by_nm:
                                    target_dict = comments_by_nm[parent_nm]
                                if not target_dict and info_content.strip() and not is_editor_pin:
                                    for existing_c in comments_by_key.values():
                                        if existing_c.get('text') == info_content.strip() and (existing_c.get('author') == info_title or not existing_c.get('author')):
                                            target_dict = existing_c
                                            break

                                if target_dict:
                                    if is_editor_pin or t_id == 0:  # text pin annot provides pin position
                                        target_dict['pinX'] = round(pr.x0, 2)
                                        target_dict['pinY'] = round(pr.y0, 2)
                                    elif t_id in [4, 8]:  # markup rect
                                        target_dict['rect'] = orig_r
                                    if not target_dict.get('text') and info_content:
                                        target_dict['text'] = info_content
                                    if meta:
                                        if meta.get('color'):
                                            target_dict['color'] = meta.get('color')
                                        if meta.get('strokeColor'):
                                            target_dict['strokeColor'] = meta.get('strokeColor')
                                        if 'paletteIndex' in meta and meta.get('paletteIndex') is not None:
                                            target_dict['paletteIndex'] = meta.get('paletteIndex')
                                        if 'isImportant' in meta:
                                            target_dict['isImportant'] = bool(meta.get('isImportant'))
                                        if meta.get('html'):
                                            target_dict['html'] = meta.get('html')
                                        if meta.get('fontFamily'):
                                            target_dict['fontFamily'] = meta.get('fontFamily')
                                        if meta.get('fontSize') is not None:
                                            target_dict['fontSize'] = meta.get('fontSize')
                                        if meta.get('textColor'):
                                            target_dict['textColor'] = meta.get('textColor')
                                        if meta.get('created'):
                                            target_dict['createdAt'] = meta.get('created')
                                        if isinstance(meta.get('replies'), list) and meta.get('replies'):
                                            target_dict['replies'] = list(meta.get('replies'))
                                    comments_by_xref[annot.xref] = target_dict
                                    if raw_nm:
                                        comments_by_nm[raw_nm] = target_dict
                                else:
                                    raw_created = meta.get('created') or annot.info.get('modDate') or annot.info.get('creationDate') or ''
                                    annot_dict = {
                                        'id': canonical_id,
                                        'type': 'comment',
                                        'rect': orig_r,
                                        'color': meta.get('color', color_hex),
                                        'strokeColor': meta.get('strokeColor', meta.get('color', color_hex)),
                                        'paletteIndex': meta.get('paletteIndex'),
                                        'isImportant': bool(meta.get('isImportant', False)),
                                        'strokeWidth': sw,
                                        'text': meta.get('text', info_content),
                                        'html': meta.get('html', ''),
                                        'fontFamily': meta.get('fontFamily', ''),
                                        'fontSize': meta.get('fontSize'),
                                        'textColor': meta.get('textColor', ''),
                                        'author': meta.get('author', info_title),
                                        'createdAt': raw_created,
                                        'anchorX': float(meta.get('ax', round(pr.x1, 2))),
                                        'anchorY': float(meta.get('ay', round((pr.y0 + pr.y1) / 2.0, 2))),
                                        'targetType': meta.get('targetType', ('object' if (t_id == 4 or t_name == 'Square') else 'text')),
                                        'selectedContent': meta.get('selected', ''),
                                        'replies': list(meta.get('replies')) if isinstance(meta.get('replies'), list) else [],
                                        'pinX': float(meta.get('pinX', (round(pr.x0, 2) if t_id == 0 else (round(pr.x1, 2) + 14)))),
                                        'pinY': float(meta.get('pinY', round(pr.y0, 2))),
                                        'replies': []
                                    }
                                    comments_by_key[canonical_id] = annot_dict
                                    comments_by_xref[annot.xref] = annot_dict
                                    if raw_nm:
                                        comments_by_nm[raw_nm] = annot_dict
                                    page_annots.append(annot_dict)

                    # Pass 2: Attach pending replies directly into parent comments
                    for rep in pending_replies:
                        parent = None
                        if rep['parent_xref'] and rep['parent_xref'] in comments_by_xref:
                            parent = comments_by_xref[rep['parent_xref']]
                        elif rep['parent_nm'] and rep['parent_nm'] in comments_by_nm:
                            parent = comments_by_nm[rep['parent_nm']]
                        elif rep['parent_nm'] and rep['parent_nm'] in comments_by_key:
                            parent = comments_by_key[rep['parent_nm']]

                        if parent is not None:
                            parent.setdefault('replies', []).append({
                                'id': rep['id'],
                                'author': rep['author'],
                                'text': rep['text'],
                                'createdAt': rep['createdAt']
                            })
                        else:
                            # Fallback for orphaned reply: preserve content as standalone comment
                            fallback_dict = {
                                'id': rep['id'],
                                'type': 'comment',
                                'rect': [0, 0, 10, 10],
                                'color': '#ffff80',
                                'strokeWidth': 2,
                                'text': rep['text'],
                                'author': rep['author'],
                                'anchorX': 100.0,
                                'anchorY': 100.0,
                                'targetType': 'text',
                                'selectedContent': '',
                                'pinX': 114.0,
                                'pinY': 90.0,
                                'replies': []
                            }
                            page_annots.append(fallback_dict)

                    annotations_by_page.append({
                        'pageIndex': p_idx,
                        'annots': page_annots
                    })

                res = {'success': True, 'docSignature': doc_sig, 'annotationsByPage': annotations_by_page}
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return
            finally:
                if doc is not None:
                    try:
                        doc.close()
                    except Exception:
                        pass

        if self.path == '/api/save-annotations':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', None)
                annotations_list = payload.get('annotations', [])

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)

                    redactions_list = payload.get('redactions', [])
                    redact_rects_by_page = {}
                    if redactions_list:
                        for rr in redactions_list:
                            rp_idx = int(rr.get('pageIndex', rr.get('page_index', 0)))
                            rb = rr.get('rect', rr.get('bbox'))
                            if isinstance(rb, (list, tuple)) and len(rb) >= 4:
                                redact_rects_by_page.setdefault(rp_idx, []).append(
                                    pymupdf.Rect(min(float(rb[0]), float(rb[2])), min(float(rb[1]), float(rb[3])),
                                                 max(float(rb[0]), float(rb[2])), max(float(rb[1]), float(rb[3])))
                                )
                        apply_destructive_redactions(doc, redactions_list)

                    # Group incoming annotations by page_index (dropping any annotation/comment intersecting a redaction rect!)
                    annots_by_page = {}
                    for a in annotations_list:
                        p_idx = int(a.get('pageIndex', a.get('page_index', 0)))
                        rc = a.get('rect')
                        if p_idx in redact_rects_by_page and isinstance(rc, (list, tuple)) and len(rc) == 4:
                            ar = pymupdf.Rect(min(float(rc[0]), float(rc[2])), min(float(rc[1]), float(rc[3])),
                                              max(float(rc[0]), float(rc[2])), max(float(rc[1]), float(rc[3])))
                            if any(ar.intersects(rr_obj) for rr_obj in redact_rects_by_page[p_idx]):
                                continue
                        annots_by_page.setdefault(p_idx, []).append(a)

                    iso_texts_by_page = {}
                    incoming_texts = payload.get('texts', [])
                    for t in incoming_texts:
                        tp_idx = int(t.get('pageIndex', t.get('page_index', 0)))
                        iso_texts_by_page.setdefault(tp_idx, []).append(t)

                    # Replace only managed markup/comment annotations (preserve existing Square & unmanaged FreeText!)
                    for p_idx, page in enumerate(doc):
                        page_annots_list = annots_by_page.get(p_idx, [])
                        has_incoming_ft = any(a.get('type') in ('freetext', 'textbox') for a in page_annots_list)
                        while True:
                            target_annot = None
                            for cand in page.annots():
                                if not cand or getattr(cand, 'xref', 0) <= 0 or not isinstance(cand.type, (tuple, list)) or len(cand.type) < 2:
                                    continue
                                t_id, t_name = cand.type[0], cand.type[1]
                                if (t_id in [0, 8, 9, 11] or t_name in ['Text', 'Highlight', 'Underline', 'StrikeOut']) or (has_incoming_ft and (t_id == 2 or t_name == 'FreeText')):
                                    target_annot = cand
                                    break
                            if target_annot is None:
                                break
                            page.delete_annot(target_annot)

                        deduped_annots = []
                        seen_type_rects = {}
                        for a in page_annots_list:
                            a_type = a.get('type')
                            rect_coords = a.get('rect')
                            if not rect_coords or len(rect_coords) != 4:
                                continue
                            if a_type in ('highlight', 'underline', 'strikethrough'):
                                key = f"{a_type}_{round(float(rect_coords[0]), 1)}_{round(float(rect_coords[1]), 1)}_{round(float(rect_coords[2]), 1)}_{round(float(rect_coords[3]), 1)}"
                                if key in seen_type_rects:
                                    deduped_annots[seen_type_rects[key]] = a
                                    continue
                                seen_type_rects[key] = len(deduped_annots)
                            deduped_annots.append(a)

                        for a in deduped_annots:
                            a_type = a.get('type')
                            rect_coords = a.get('rect')
                            if not rect_coords or len(rect_coords) != 4:
                                continue

                            cx0, cy0, cx1, cy1 = [float(v) for v in rect_coords]
                            r = pymupdf.Rect(min(cx0, cx1), min(cy0, cy1), max(cx0, cx1), max(cy0, cy1))

                            col_hex = a.get('color', '#ffff00')
                            raw_rgb = parse_color(col_hex)
                            col_hex_clean = str(col_hex or '#000000').lstrip('#')
                            if len(col_hex_clean) != 6:
                                col_hex_clean = f"{int(raw_rgb[0]*255):02x}{int(raw_rgb[1]*255):02x}{int(raw_rgb[2]*255):02x}"

                            sw = float(a.get('strokeWidth', 2))
                            if a_type == 'highlight':
                                # Native /Highlight annotation only (do NOT double-bake permanent vector fill into /Contents!)
                                light_hl = to_light_neon_rgb(col_hex)
                                hl = page.add_highlight_annot(r)
                                if hl:
                                    hl.set_colors(stroke=light_hl)
                                    hl.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                    hl.update()
                                    configure_highlight_annot_appearance(doc, hl, light_hl, a.get('id'), page=page, rect=r)
                            elif a_type == 'underline':
                                ul = page.add_underline_annot(r)
                                if ul:
                                    ul.set_colors(stroke=raw_rgb)
                                    ul.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                    ul.update()
                                    try:
                                        doc.xref_set_key(ul.xref, 'F', '4')
                                        doc.xref_set_key(ul.xref, 'C', f'[{raw_rgb[0]:.4f} {raw_rgb[1]:.4f} {raw_rgb[2]:.4f}]')
                                        if sw > 0:
                                            ap_dict = doc.xref_get_key(ul.xref, 'AP')
                                            if ap_dict[0] in ('xref', 'dict') and '/N' in ap_dict[1]:
                                                m_n = re.search(r'/N\s+(\d+)\s+0\s+R', ap_dict[1])
                                                if m_n:
                                                    ap_xref = int(m_n.group(1))
                                                    ap_stream = doc.xref_stream(ap_xref).decode('latin1', errors='ignore')
                                                    new_stream = re.sub(r'\b\d{1,6}(?:\.\d{1,4})?[ \t]+w\b', f'{sw} w', ap_stream)
                                                    doc.update_stream(ap_xref, new_stream.encode('latin1'))
                                    except Exception as ex_sw:
                                        log_diagnostic_exception("Setting underline properties", "save-annotations", ex_sw)
                            elif a_type == 'strikethrough':
                                st = page.add_strikeout_annot(r)
                                if st:
                                    st.set_colors(stroke=raw_rgb)
                                    st.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                    st.update()
                                    try:
                                        doc.xref_set_key(st.xref, 'F', '4')
                                        doc.xref_set_key(st.xref, 'C', f'[{raw_rgb[0]:.4f} {raw_rgb[1]:.4f} {raw_rgb[2]:.4f}]')
                                        if sw > 0:
                                            ap_dict = doc.xref_get_key(st.xref, 'AP')
                                            if ap_dict[0] in ('xref', 'dict') and '/N' in ap_dict[1]:
                                                m_n = re.search(r'/N\s+(\d+)\s+0\s+R', ap_dict[1])
                                                if m_n:
                                                    ap_xref = int(m_n.group(1))
                                                    ap_stream = doc.xref_stream(ap_xref).decode('latin1', errors='ignore')
                                                    new_stream = re.sub(r'\b\d{1,6}(?:\.\d{1,4})?[ \t]+w\b', f'{sw} w', ap_stream)
                                                    doc.update_stream(ap_xref, new_stream.encode('latin1'))
                                    except Exception as ex_sw:
                                        log_diagnostic_exception("Setting strikethrough properties", "save-annotations", ex_sw)
                            elif a_type == 'comment':
                                comment_text = a.get('text', '') or ''
                                comment_author = a.get('author', 'Reviewer') or 'Reviewer'
                                created_at = a.get('createdAt', '') or ''
                                target_kind = a.get('targetType', 'text')
                                anchor = a.get('anchor')
                                pw = page.rect.width
                                ph = page.rect.height

                                box_w = abs(r.x1 - r.x0)
                                box_h = abs(r.y1 - r.y0)
                                if target_kind == 'text' and box_w > 60 and box_h > 60:
                                    target_kind = 'object'

                                if anchor and len(anchor) >= 2:
                                    pdf_ax = float(anchor[0])
                                    pdf_ay = float(anchor[1])
                                else:
                                    pdf_ax = r.x1
                                    pdf_ay = (r.y0 + r.y1) / 2.0

                                pin_x = a.get('pinX')
                                pin_y = a.get('pinY')
                                if pin_x is not None and pin_y is not None:
                                    pdf_pin_x = max(4.0, min(float(pin_x), pw - 20.0))
                                    pdf_pin_y = max(4.0, min(ph - 20.0, float(pin_y)))
                                else:
                                    pdf_pin_x = min(pdf_ax + 14.0, pw - 28.0)
                                    pdf_pin_y = max(4.0, min(ph - 20.0, pdf_ay - 10.0))

                                pin_pt = pymupdf.Point(pdf_pin_x, pdf_pin_y)
                                is_important = bool(a.get('isImportant', False))
                                if is_important:
                                    col_hex = '#DC2626'
                                    stroke_hex = '#DC2626'
                                    fill_rgb = (0.863, 0.149, 0.149)
                                else:
                                    fill_rgb = to_light_neon_rgb(col_hex)
                                    stroke_hex = a.get('strokeColor', col_hex)

                                canvas_orig_rect = [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]
                                comment_replies_meta = []
                                raw_replies_in = a.get('replies', [])
                                if isinstance(raw_replies_in, list):
                                    for r_idx, rep in enumerate(raw_replies_in[:60]):
                                        if not isinstance(rep, dict):
                                            continue
                                        comment_replies_meta.append({
                                            'id': str(rep.get('id') or f"rep_{r_idx}")[:64],
                                            'parentReplyId': rep.get('parentReplyId') or None,
                                            'parentAuthor': str(rep.get('parentAuthor') or '')[:80],
                                            'depth': max(1, min(5, int(rep.get('depth') or 1))),
                                            'author': str(rep.get('author') or 'Reviewer')[:80],
                                            'text': str(rep.get('text') or '')[:1000],
                                            'createdAt': str(rep.get('createdAt') or '')[:64],
                                        })

                                meta = {
                                    'v': 4,
                                    'ax': round(pdf_ax, 2),
                                    'ay': round(pdf_ay, 2),
                                    'pinX': round(pdf_pin_x, 2),
                                    'pinY': round(pdf_pin_y, 2),
                                    'author': comment_author,
                                    'text': comment_text,
                                    'html': a.get('html', '') or '',
                                    'created': created_at,
                                    'targetType': target_kind,
                                    'selected': a.get('selectedContent', '') or '',
                                    'color': col_hex,
                                    'strokeColor': stroke_hex,
                                    'paletteIndex': a.get('paletteIndex'),
                                    'isImportant': is_important,
                                    'fontFamily': a.get('fontFamily', '') or '',
                                    'fontSize': a.get('fontSize'),
                                    'textColor': a.get('textColor', '') or '',
                                    'origRect': canvas_orig_rect,
                                    'replies': comment_replies_meta,
                                }
                                meta_json = json.dumps(meta)

                                raw_cid = str(a.get('id') or a.get('commentId') or uuid.uuid4().hex[:12])
                                annot_nm = raw_cid if raw_cid.startswith('PDFEDIT_') else f"PDFEDIT_{raw_cid.replace('-', '_')}"
                                pin_nm = f"{annot_nm}_pin"

                                hl_xref = None
                                if target_kind == 'text':
                                    try:
                                        has_existing_hl = False
                                        for ex_a in page.annots():
                                            if ex_a.type[0] == 8 and abs(ex_a.rect.x0 - r.x0) < 3 and abs(ex_a.rect.y0 - r.y0) < 3:
                                                has_existing_hl = True
                                                ex_a.set_info(title=comment_author, content=comment_text, subject=meta_json)
                                                ex_a.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                                ex_a.update()
                                                configure_highlight_annot_appearance(doc, ex_a, fill_rgb, annot_nm)
                                                hl_xref = ex_a.xref
                                                break
                                        if not has_existing_hl:
                                            hl = page.add_highlight_annot(r)
                                            if hl:
                                                hl.set_colors(stroke=fill_rgb)
                                                hl.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                                hl.set_info(title=comment_author, content=comment_text, subject=meta_json)
                                                hl.update()
                                                configure_highlight_annot_appearance(doc, hl, fill_rgb, annot_nm)
                                                hl_xref = hl.xref
                                    except Exception as ex_hl:
                                        log_diagnostic_exception("Adding comment highlight annot", "save-annotations", ex_hl)

                                try:
                                    ta = page.add_text_annot(pin_pt, comment_text, icon="Comment")
                                    if ta:
                                        ta.set_colors(stroke=fill_rgb)
                                        ta.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                        ta.set_info(title=comment_author, content=comment_text, subject=meta_json)
                                        ta.update()
                                        try:
                                            doc.xref_set_key(ta.xref, 'C', f'[{fill_rgb[0]:.4f} {fill_rgb[1]:.4f} {fill_rgb[2]:.4f}]')
                                            doc.xref_set_key(ta.xref, 'F', '4')
                                            doc.xref_set_key(ta.xref, 'NM', f'({escape_pdf_literal(pin_nm)})')
                                            # ISO 32000-1 Table 170: /IRT must be an indirect object reference, not a string literal
                                            if target_kind == 'text' and hl_xref:
                                                doc.xref_set_key(ta.xref, 'IRT', f'{hl_xref} 0 R')
                                        except Exception as ex_tapin:
                                            log_diagnostic_exception("Configuring comment pin xref keys", "save-annotations", ex_tapin)

                                        if comment_replies_meta:
                                            reply_xref_map = {}
                                            for r_idx, rep in enumerate(comment_replies_meta):
                                                rep_text = rep.get('text', '') or ''
                                                rep_author = rep.get('author', 'Reviewer') or 'Reviewer'
                                                rep_id = rep.get('id') or f"{pin_nm}_rep_{r_idx}"
                                                parent_ref_xref = reply_xref_map.get(rep.get('parentReplyId')) or ta.xref
                                                try:
                                                    ra = page.add_text_annot(pin_pt, rep_text, icon="Comment")
                                                    if ra:
                                                        ra.set_colors(stroke=fill_rgb)
                                                        ra.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                                        ra.set_info(title=rep_author, content=rep_text, subject=json.dumps(rep))
                                                        ra.update()
                                                        reply_xref_map[rep_id] = ra.xref
                                                        try:
                                                            doc.xref_set_key(ra.xref, 'C', f'[{fill_rgb[0]:.4f} {fill_rgb[1]:.4f} {fill_rgb[2]:.4f}]')
                                                            doc.xref_set_key(ra.xref, 'F', '4')
                                                            doc.xref_set_key(ra.xref, 'NM', f'({escape_pdf_literal(rep_id)})')
                                                            doc.xref_set_key(ra.xref, 'IRT', f'{parent_ref_xref} 0 R')
                                                            doc.xref_set_key(ra.xref, 'RT', '/R')
                                                        except Exception as ex_rkeys:
                                                            log_diagnostic_exception("Configuring reply annot xref keys", "save-annotations", ex_rkeys)
                                                except Exception as ex_rep:
                                                    log_diagnostic_exception("Adding comment reply annot", "save-annotations", ex_rep)
                                except Exception as ex_ta:
                                    log_diagnostic_exception("Adding comment text annot", "save-annotations", ex_ta)
                            elif a_type in ('freetext', 'textbox'):
                                ft_text = a.get('text', '') or ''
                                if ft_text:
                                    ft_font_size = float(a.get('fontSize', 14))
                                    ft_font_fam = str(a.get('fontFamily', 'Helvetica') or 'Helvetica')
                                    ft_is_bold = bool(a.get('isBold', False)) or ('bold' in str(a.get('fontWeight', '')).lower())
                                    ft_is_italic = bool(a.get('isItalic', False)) or ('italic' in str(a.get('fontStyle', '')).lower())
                                    ft_align = str(a.get('textAlign', 'left')).lower()
                                    align_code = 1 if ft_align == 'center' else (2 if ft_align in ('right', 'end') else 0)

                                    fam_l = ft_font_fam.lower()
                                    if 'times' in fam_l or ('serif' in fam_l and 'sans' not in fam_l):
                                        if ft_is_bold and ft_is_italic:
                                            font_res, pym_font = 'TiBI', 'tibi'
                                        elif ft_is_bold:
                                            font_res, pym_font = 'TiBo', 'tibo'
                                        elif ft_is_italic:
                                            font_res, pym_font = 'TiIt', 'tiit'
                                        else:
                                            font_res, pym_font = 'TiRo', 'tiro'
                                    elif 'courier' in fam_l or 'mono' in fam_l:
                                        if ft_is_bold and ft_is_italic:
                                            font_res, pym_font = 'CoBO', 'cobi'
                                        elif ft_is_bold:
                                            font_res, pym_font = 'CoBo', 'cobo'
                                        elif ft_is_italic:
                                            font_res, pym_font = 'CoOb', 'coit'
                                        else:
                                            font_res, pym_font = 'Cour', 'cour'
                                    else:
                                        if ft_is_bold and ft_is_italic:
                                            font_res, pym_font = 'HeBO', 'hebi'
                                        elif ft_is_bold:
                                            font_res, pym_font = 'HeBo', 'hebo'
                                        elif ft_is_italic:
                                            font_res, pym_font = 'HeOb', 'heit'
                                        else:
                                            font_res, pym_font = 'Helv', 'helv'

                                    try:
                                        dr_xref = ensure_standard_font_resources(doc)
                                        ft = page.add_freetext_annot(
                                            r,
                                            ft_text,
                                            fontsize=ft_font_size,
                                            fontname=pym_font,
                                            text_color=raw_rgb,
                                            align=align_code
                                        )
                                        if ft:
                                            ft.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                            ft.update()
                                            annot_nm = a.get('id') or f"freetext_{ft.xref}"
                                            doc.xref_set_key(ft.xref, 'NM', f'({escape_pdf_literal(annot_nm)})')
                                            doc.xref_set_key(ft.xref, 'DR', f'{dr_xref} 0 R')
                                            doc.xref_set_key(ft.xref, 'DA', f'({raw_rgb[0]:.4f} {raw_rgb[1]:.4f} {raw_rgb[2]:.4f} rg /{font_res} {ft_font_size:.2f} Tf)')
                                            doc.xref_set_key(ft.xref, 'DS', f'({escape_pdf_literal(f"font: {ft_font_fam} {ft_font_size:.1f}pt; text-align: {ft_align}; color: #{col_hex_clean};")})')
                                            doc.xref_set_key(ft.xref, 'Q', str(align_code))
                                            doc.xref_set_key(ft.xref, 'BS', '<</Type/Border/W 0/S/S>>')
                                            ft.update()
                                    except Exception as ex_ft:
                                        log_diagnostic_exception("Adding FreeText annotation", "save-annotations", ex_ft)

                    # Inject pure ISO 32000-1 text streams with /ToUnicode CMap if explicitly provided
                    try:
                        if iso_texts_by_page:
                            inject_iso_text_and_decorations(doc, iso_texts_by_page)
                    except Exception as ex_text_stream:
                        log_diagnostic_exception("Injecting ISO text streams", "save-annotations", ex_text_stream)

                    save_garbage = 4 if redactions_list else 1
                    if is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=save_garbage, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=save_garbage, clean=True, deflate=True)
                finally:
                    doc.close()

                session_id = verified_sid
                append_session_action(session_id, 'ANNOTATION_MUTATION', f"Saved {len(annotations_list)} annotations, {len(redactions_list)} redactions", page_index=0, source='server_annotate')

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': True, 'pdf_base64': out_b64}).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/extract-page-text':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', payload.get('pdfBase64', ''))
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', None)
                page_idx = int(payload.get('pageIndex', payload.get('page_index', 0)))

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                if doc.is_encrypted and password:
                    doc.authenticate(password)

                if page_idx < 0 or page_idx >= len(doc):
                    doc.close()
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'error': f"Page index {page_idx} out of range"}).encode('utf-8'))
                    return

                page = doc[page_idx]
                spans, fonts, lines, blocks = extract_page_text_spans(doc, page, page_idx)
                containers_summary = {'tables': [], 'boxes': []}
                try:
                    import layout_container_engine as _lce
                    containers_summary = _lce.extract_page_containers_summary(page)
                except Exception:
                    pass
                doc.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'pageIndex': page_idx,
                    'spans': spans,
                    'lines': lines,
                    'blocks': blocks,
                    'paragraphs': blocks,
                    'fonts': fonts,
                    'containers': containers_summary
                }).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path in ('/api/save-text-edit', '/api/update-text-spans'):
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', payload.get('pdfBase64', ''))
                session_id = verified_sid

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    pdf_bytes = base64.b64decode(raw_b64)
                if not pdf_bytes:
                    raise ValueError("No PDF source document bytes provided for text edit.")

                password = payload.get('password', None)
                updates = payload.get('updates', [])
                if not updates:
                    p_idx = int(payload.get('pageIndex', payload.get('page_index', 0)))
                    n_txt = payload.get('newText', payload.get('new_text', payload.get('text', '')))
                    o_bbox = payload.get('bbox', payload.get('originalBbox', []))
                    if o_bbox:
                        updates = [{
                            'pageIndex': p_idx,
                            'spanId': payload.get('spanId', payload.get('span_id', '')),
                            'blockId': payload.get('blockId', payload.get('block_id', '')),
                            'isBlock': bool(payload.get('isBlock', False)),
                            'originalText': payload.get('originalText', payload.get('original_text', '')),
                            'newText': n_txt,
                            'runs': payload.get('runs', payload.get('chunks', [])),
                            'chunks': payload.get('chunks', payload.get('runs', [])),
                            'bbox': o_bbox,
                            'origin': payload.get('origin', []),
                            'size': payload.get('size', payload.get('fontSize', 12)),
                            'font': payload.get('font', payload.get('fontName', 'helv')),
                            'color': payload.get('color', '#000000'),
                            'flags': payload.get('flags', 0),
                            'isBold': bool(payload.get('isBold', False)),
                            'isItalic': bool(payload.get('isItalic', False)),
                            'boxSymmetryMode': payload.get('boxSymmetryMode', 'row'),
                            'autoGrowContainer': bool(payload.get('autoGrowContainer', True))
                        }]
                elif payload.get('runs') or payload.get('chunks'):
                    for u in updates:
                        if 'runs' not in u and 'chunks' not in u:
                            u['runs'] = payload.get('runs', payload.get('chunks', []))
                            u['chunks'] = payload.get('chunks', payload.get('runs', []))
                        if 'isBlock' not in u and payload.get('isBlock'):
                            u['isBlock'] = bool(payload.get('isBlock'))
                        if 'blockId' not in u and payload.get('blockId'):
                            u['blockId'] = payload.get('blockId')

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                is_orig_enc = bool(doc.is_encrypted)
                if is_orig_enc and password:
                    doc.authenticate(password)

                single_page_mode = bool(payload.get('singlePageMode', False))
                orig_page_count = len(doc)
                reflow_stats = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0}
                count = surgical_update_page_text_spans(doc, updates, reflow_stats_out=reflow_stats)

                # Option A Stateless Single-Page Transfer: if a single-page slice overflowed onto a 2nd page,
                # notify the client immediately so it transparently retries once with the full multi-page PDF!
                if single_page_mode and orig_page_count == 1 and (len(doc) > 1 or int(reflow_stats.get('overflowPagesAdded', 0)) > 0):
                    doc.close()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'success': True,
                        'needsMultiPageReflow': True,
                        'reflowStats': reflow_stats
                    }).encode('utf-8'))
                    return

                # === FIX #4D: Annotation Rect/QuadPoints Relocation ===
                # Relocates native PDF annotation objects whose bounding boxes were moved
                # by the frontend drag operation. Applies rigorous Y-axis coordinate inversion
                # per ISO 32000-1: PDF page coordinate space uses bottom-left origin (PostScript
                # convention), whereas the frontend canvas uses top-left origin (CSS/web convention).
                # Handles page rotation via pymupdf Rect.transform().
                moved_annotations = payload.get('movedAnnotations', [])
                if moved_annotations:
                    try:
                        for ann_move in moved_annotations:
                            orig_bbox = ann_move.get('originalBbox')
                            new_bbox  = ann_move.get('newBbox')
                            if not orig_bbox or not new_bbox or len(orig_bbox) != 4 or len(new_bbox) != 4:
                                continue

                            # Determine target page index from updates array or top-level payload
                            ann_p_idx = int(payload.get('pageIndex', updates[0].get('pageIndex', 0))) if updates else int(payload.get('pageIndex', 0))
                            if ann_p_idx < 0 or ann_p_idx >= len(doc):
                                continue
                            page = doc[ann_p_idx]

                            # --- Coordinate Normalization: Web (top-left) → PDF (bottom-left) ---
                            # page.rect is the true media boundary in PDF user-space (unrotated).
                            # page.rotation is the stored clockwise page rotation (0/90/180/270).
                            # pymupdf exposes page coordinates in a derotated system where Y increases
                            # downward from the TOP-LEFT — identical to the web canvas convention.
                            # Therefore NO Y-flip is needed when matching by rect proximity.
                            # However, annot.set_rect() expects the same derotated top-left space.
                            # The displacement delta is computed in PDF-point space (already correct).
                            dx = float(new_bbox[0]) - float(orig_bbox[0])
                            dy = float(new_bbox[1]) - float(orig_bbox[1])

                            # Match annotation by rect proximity (3pt tolerance) and height match within ±15%
                            MATCH_TOL = 3.0
                            orig_h = abs(float(orig_bbox[3]) - float(orig_bbox[1]))
                            for annot in list(page.annots()):
                                ar = annot.rect
                                annot_h = abs(ar.y1 - ar.y0)
                                annot_type_id = annot.type[0]
                                is_line_annot = (annot_type_id in [9, 11])
                                height_ratio = (annot_h / orig_h) if orig_h > 0 else 1.0
                                height_match = True if is_line_annot else (0.85 <= height_ratio <= 1.15)
                                # Compare against original bbox top-left corner and verify height match
                                if (abs(ar.x0 - float(orig_bbox[0])) <= MATCH_TOL and
                                        abs(ar.y0 - float(orig_bbox[1])) <= MATCH_TOL and
                                        height_match):
                                    # Translate the annotation rect by (dx, dy)
                                    page_r = page.rect
                                    new_x0 = max(page_r.x0, min(page_r.x1, ar.x0 + dx))
                                    new_y0 = max(page_r.y0, min(page_r.y1, ar.y0 + dy))
                                    new_x1 = max(page_r.x0, min(page_r.x1, ar.x1 + dx))
                                    new_y1 = max(page_r.y0, min(page_r.y1, ar.y1 + dy))
                                    new_rect = pymupdf.Rect(new_x0, new_y0, new_x1, new_y1)

                                    # Relocate Highlight/Underline/StrikeOut via fresh annot (PyMuPDF Annot has no set_vertices())
                                    if annot_type_id in (8, 9, 11):
                                        try:
                                            orig_colors = annot.colors or {}
                                            orig_info = annot.info or {}
                                            orig_flags = annot.flags
                                            stroke_c = orig_colors.get('stroke')
                                            page.delete_annot(annot)
                                            if annot_type_id == 8:
                                                new_a = page.add_highlight_annot(new_rect)
                                            elif annot_type_id == 9:
                                                new_a = page.add_underline_annot(new_rect)
                                            else:
                                                new_a = page.add_strikeout_annot(new_rect)
                                            if new_a:
                                                if stroke_c:
                                                    new_a.set_colors(stroke=stroke_c)
                                                new_a.set_flags(orig_flags)
                                                new_a.set_info(
                                                    title=orig_info.get('title', ''),
                                                    content=orig_info.get('content', ''),
                                                    subject=orig_info.get('subject', '')
                                                )
                                                new_a.update()
                                        except Exception as ex_anv:
                                            log_diagnostic_exception("Recreating moved markup annot", "save-text-edit", ex_anv)
                                    else:
                                        try:
                                            annot.set_rect(new_rect)
                                            annot.update()
                                        except Exception as ex_anr:
                                            log_diagnostic_exception("Setting moved annot rect", "save-text-edit", ex_anr)
                                    break  # Stop after first matching annotation per entry
                    except Exception as ex_annot_reloc:
                        log_diagnostic_exception("Relocating moved annotations", "save-text-edit", ex_annot_reloc)

                # Process deleted native annotations when words are deleted
                deleted_annotations = payload.get('deletedAnnotations', [])
                if deleted_annotations:
                    try:
                        ann_p_idx = int(payload.get('pageIndex', updates[0].get('pageIndex', 0))) if updates else int(payload.get('pageIndex', 0))
                        if 0 <= ann_p_idx < len(doc):
                            page = doc[ann_p_idx]
                            MATCH_TOL = 4.0
                            for del_ann in deleted_annotations:
                                orig_bbox = del_ann.get('originalBbox')
                                if not orig_bbox or len(orig_bbox) != 4:
                                    continue
                                for annot in list(page.annots()):
                                    ar = annot.rect
                                    if (abs(ar.x0 - float(orig_bbox[0])) <= MATCH_TOL and
                                            abs(ar.y0 - float(orig_bbox[1])) <= MATCH_TOL):
                                        page.delete_annot(annot)
                                        break
                    except Exception as ex_del_an:
                        log_diagnostic_exception("Deleting annotations", "save-text-edit", ex_del_an)

                # Extract ground-truth word bounding boxes for the edited page before close
                page_words = []
                try:
                    target_p_idx = int(payload.get('pageIndex', updates[0].get('pageIndex', 0))) if updates else 0
                    if 0 <= target_p_idx < len(doc):
                        for w in doc[target_p_idx].get_text("words"):
                            page_words.append({
                                'bbox': [float(w[0]), float(w[1]), float(w[2]), float(w[3])],
                                'word': str(w[4]),
                                'block': int(w[5]),
                                'line': int(w[6])
                            })
                except Exception as ex_w:
                    log_diagnostic_exception("Extracting words post edit", "save-text-edit", ex_w)

                final_page_count = len(doc)
                orig_perms = doc.permissions
                # Smart GC: garbage=3 on tiny 1-3 page Option A slices (<20ms, purges & deduplicates font/XObject streams!);
                # garbage=0 on full multi-page docs (avoids 35s full-doc stream re-clean on ARM!)
                save_gc = 3 if final_page_count <= 3 else 0
                if is_orig_enc and password:
                    out_bytes = doc.tobytes(garbage=save_gc, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                else:
                    out_bytes = doc.tobytes(garbage=save_gc, deflate=True)
                doc.close()

                append_session_action(session_id, 'TEXT_EDIT', f"Updated {count} text spans", page_index=updates[0].get('pageIndex', 0) if updates else 0, source='server_edit')

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'modifiedCount': count,
                    'updatedCount': count,
                    'updatedPdfBase64': out_b64,
                    'singlePageMode': single_page_mode,
                    'pageCount': final_page_count,
                    'reflowStats': reflow_stats,
                    'words': page_words
                }).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/save-text-edit", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/reflow-shift':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', payload.get('pdfBase64', ''))
                session_id = verified_sid

                if not raw_b64:
                    raise ValueError("No PDF document bytes provided for reflow shift.")
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)

                action = str(payload.get('action', '')).strip().lower()
                allowed_actions = {'push_down', 'delete_line', 'close_gap', 'align_heading', 'align_horizontal', 'join_prev_line'}
                if action not in allowed_actions:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'error': f"Unsupported reflow action: {action}"}).encode('utf-8'))
                    return

                password = payload.get('password', None)
                single_page_mode = bool(payload.get('singlePageMode', False))
                page_idx = int(payload.get('pageIndex', 0))
                line_bbox = payload.get('lineBbox') or payload.get('bbox') or None
                if line_bbox and (not isinstance(line_bbox, list) or len(line_bbox) < 4):
                    line_bbox = None

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)
                    if page_idx < 0 or page_idx >= len(doc):
                        raise ValueError(f"Page index {page_idx} out of range (total pages: {len(doc)})")

                    orig_page_count = len(doc)
                    reflow_stats = {
                        'pagesShifted': [],
                        'overflowPagesAdded': 0,
                        'bandsMoved': 0,
                        'linksMoved': 0,
                        'headingsKeptWithNext': 0,
                        'crossPagePulled': 0,
                    }
                    extra_result = {}
                    audit_code = 'WORD_FLOW_REFLOW'
                    audit_msg = ''

                    if action == 'push_down':
                        delta_y = float(payload.get('deltaY', 16.0) or 16.0)
                        split_y = float(payload.get('splitY', line_bbox[1] if line_bbox else 42.0))
                        _reflow_push_down(doc, page_idx, split_y=split_y, delta_y=delta_y, line_bbox=line_bbox, stats=reflow_stats)
                        audit_code = 'WORD_FLOW_PUSH_DOWN'
                        audit_msg = f"Pushed content down by {round(delta_y, 1)}pt on Page {page_idx + 1} (bands moved: {reflow_stats.get('bandsMoved', 0)}, headings kept with next: {reflow_stats.get('headingsKeptWithNext', 0)})"

                    elif action == 'delete_line':
                        if not line_bbox:
                            raise ValueError("lineBbox is required for delete_line")
                        pull_up = bool(payload.get('pullUp', True))
                        cross_page = bool(payload.get('crossPage', False)) and not single_page_mode
                        _reflow_delete_line(doc, page_idx, line_bbox=line_bbox, pull_up=pull_up, cross_page=cross_page, stats=reflow_stats)
                        audit_code = 'WORD_FLOW_DELETE_LINE'
                        audit_msg = f"Deleted line on Page {page_idx + 1} and pulled {reflow_stats.get('bandsMoved', 0)} band(s) up"

                    elif action == 'close_gap':
                        target_y = float(payload.get('targetY', line_bbox[1] if line_bbox else 42.0))
                        cross_page = bool(payload.get('crossPage', True)) and not single_page_mode
                        _reflow_close_gap(doc, page_idx, target_y=target_y, line_bbox=line_bbox, cross_page=cross_page, stats=reflow_stats)
                        # If single-page slice found zero local gap at bottom of page, signal caller to retry full doc for cross-page pull!
                        if single_page_mode and orig_page_count == 1 and reflow_stats.get('bandsMoved', 0) == 0 and bool(payload.get('allowCrossPageRetry', True)):
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/json')
                            self.end_headers()
                            self.wfile.write(json.dumps({
                                'success': True,
                                'needsMultiPageReflow': True,
                                'reflowStats': reflow_stats,
                            }).encode('utf-8'))
                            return
                        audit_code = 'WORD_FLOW_CLOSE_GAP'
                        audit_msg = f"Closed vacant space ({reflow_stats.get('gapClosedPt', 0)}pt) on Page {page_idx + 1} (bands moved: {reflow_stats.get('bandsMoved', 0)}, cross-page pulled: {reflow_stats.get('crossPagePulled', 0)})"

                    elif action == 'align_heading':
                        _reflow_align_headings(doc, page_idx, line_bbox=line_bbox, stats=reflow_stats)
                        if single_page_mode and orig_page_count == 1 and reflow_stats.get('needsNextPage'):
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/json')
                            self.end_headers()
                            self.wfile.write(json.dumps({
                                'success': True,
                                'needsMultiPageReflow': True,
                                'reflowStats': reflow_stats,
                            }).encode('utf-8'))
                            return
                        audit_code = 'WORD_FLOW_ALIGN_HEADING'
                        audit_msg = f"Aligned floating heading(s) on Page {page_idx + 1} (fixed: {reflow_stats.get('headingsFixed', 0)}, bands moved: {reflow_stats.get('bandsMoved', 0)})"

                    elif action == 'align_horizontal':
                        if not line_bbox:
                            raise ValueError("lineBbox is required for align_horizontal")
                        align_mode = str(payload.get('mode', 'left')).strip().lower()
                        step_pt = float(payload.get('stepPt', 18.0) or 18.0)
                        scope = str(payload.get('scope', 'line')).strip().lower()
                        extra_result = _reflow_align_horizontal(
                            doc, page_idx, line_bbox=line_bbox, mode=align_mode, step_pt=step_pt, scope=scope, stats=reflow_stats
                        )
                        audit_code = 'WORD_FLOW_ALIGN_TEXT'
                        audit_msg = f"Aligned text ({align_mode}, dx={extra_result.get('dx', 0)}pt) on Page {page_idx + 1}"

                    elif action == 'join_prev_line':
                        if not line_bbox:
                            raise ValueError("lineBbox is required for join_prev_line")
                        _reflow_join_prev_line(doc, page_idx, line_bbox=line_bbox, stats=reflow_stats)
                        audit_code = 'WORD_FLOW_BACKSPACE_JOIN'
                        audit_msg = f"Joined line with preceding paragraph line on Page {page_idx + 1} (lines saved: {reflow_stats.get('linesSaved', 0)}, bands moved: {reflow_stats.get('bandsMoved', 0)})"

                    # Option A: If a single-page slice overflowed onto a 2nd page, ask client to retry once with full doc!
                    if single_page_mode and orig_page_count == 1 and (len(doc) > 1 or int(reflow_stats.get('overflowPagesAdded', 0)) > 0):
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps({
                            'success': True,
                            'needsMultiPageReflow': True,
                            'reflowStats': reflow_stats,
                        }).encode('utf-8'))
                        return

                    final_page_count = len(doc)
                    save_gc = 3 if final_page_count <= 3 else 0
                    if is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=save_gc, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=save_gc, deflate=True)
                finally:
                    doc.close()

                self.log_event('INFO', audit_code, audit_msg)
                append_session_action(session_id, audit_code, audit_msg, page_index=page_idx, source='server_reflow')

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                resp_body = {
                    'success': True,
                    'action': action,
                    'updatedPdfBase64': out_b64,
                    'singlePageMode': single_page_mode,
                    'pageCount': final_page_count,
                    'reflowStats': reflow_stats,
                }
                if extra_result:
                    resp_body.update({
                        'moved': extra_result.get('moved', False),
                        'dx': extra_result.get('dx', 0.0),
                        'newX0': extra_result.get('newX0'),
                        'updatedBbox': extra_result.get('updatedBbox'),
                        'linesMoved': extra_result.get('linesMoved', 0),
                    })

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(resp_body).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/reflow-shift", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path in ('/api/insert-table', '/api/save-table'):
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', payload.get('pdfBase64', ''))
                session_id = verified_sid

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    try:
                        pdf_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        pdf_bytes = None

                if not pdf_bytes or len(pdf_bytes) == 0:
                    raise ValueError("Cannot open empty stream. No PDF source document bytes were provided.")

                password = payload.get('password', None)
                single_page_mode = bool(payload.get('singlePageMode', False))

                # Control #4: Validate table caps & schema upfront (return HTTP 400 on cap/schema violation)
                try:
                    payload = validate_and_sanitize_table_payload(payload)
                except ValueError as ve:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'error': str(ve)}).encode('utf-8'))
                    return

                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)
                    orig_tbl_pages = len(doc)

                    rendered_bounds = render_table_to_pdf(doc, payload)
                    final_page_count = len(doc)

                    # Option A Single-Page Transfer: if table split onto page 2+, ask client to submit full multi-page doc once
                    if single_page_mode and orig_tbl_pages == 1 and final_page_count > 1:
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps({
                            'success': True,
                            'needsMultiPageReflow': True,
                            'renderedBounds': rendered_bounds
                        }).encode('utf-8'))
                        return

                    # Smart GC: garbage=3 on 1-3 page Option A slices (<20ms, deduplicates font/XObject streams!),
                    # garbage=0 on large multi-page docs (avoids 35s full-doc clean=True on ARM!)
                    save_gc = 3 if final_page_count <= 3 else 0
                    if is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=save_gc, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=save_gc, deflate=True)
                finally:
                    doc.close()

                reflow_info = (rendered_bounds.get('reflow') if isinstance(rendered_bounds, dict) else {}) or {}
                chunks_list = (rendered_bounds.get('chunks') if isinstance(rendered_bounds, dict) else []) or []
                start_pg_num = int(payload.get('pageIndex', 0)) + 1
                pages_shifted = reflow_info.get('pagesShifted') or []
                ov_added = int(reflow_info.get('overflowPagesAdded', 0) or 0)
                bands_moved = int(reflow_info.get('bandsMoved', 0) or 0)
                if len(chunks_list) > 1 or pages_shifted:
                    spanned_nums = sorted({int(c.get('pageIndex', 0)) + 1 for c in chunks_list})
                    tbl_log_msg = (
                        f"Inserted multi-page table across Page(s) {spanned_nums} ({len(chunks_list)} split part(s)); "
                        f"recursively shifted {bands_moved} content band(s) on Page(s) {pages_shifted}"
                        + (f" (+{ov_added} overflow page(s) appended)" if ov_added > 0 else "")
                    )
                    self.log_event('INFO', 'TABLE_INSERT_SPLIT_REFLOW', tbl_log_msg)
                    append_session_action(session_id, 'TABLE_INSERT_SPLIT_REFLOW', tbl_log_msg, page_index=int(payload.get('pageIndex', 0)), source='server_table')
                else:
                    tbl_log_msg = f"Saved table overlay on Page {start_pg_num}"
                    self.log_event('INFO', 'TABLE_MUTATION', tbl_log_msg)
                    append_session_action(session_id, 'TABLE_MUTATION', tbl_log_msg, page_index=int(payload.get('pageIndex', 0)), source='server_table')

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'updatedPdfBase64': out_b64,
                    'singlePageMode': single_page_mode,
                    'pageCount': final_page_count,
                    'renderedBounds': rendered_bounds,
                    'renderedChunks': (rendered_bounds.get('chunks') if isinstance(rendered_bounds, dict) else None),
                    'reflow': reflow_info,
                }).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/insert-table", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/move-pdf-region':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', payload.get('pdfBase64', ''))
                req_doc_id = payload.get('docId')
                session_id = verified_sid

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    try:
                        pdf_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        pdf_bytes = None

                if not (req_doc_id and streaming_store is not None) and (not pdf_bytes or len(pdf_bytes) == 0):
                    raise ValueError("No PDF source document bytes provided for region relocation.")

                src_page_idx = int(payload.get('sourcePageIndex', 0))
                dst_page_idx = int(payload.get('targetPageIndex', src_page_idx))
                raw_clips = payload.get('clipRects') or []
                union_raw = payload.get('unionRect')
                target_origin = payload.get('targetOrigin')
                op_mode = str(payload.get('mode', 'move') or 'move').strip().lower()
                is_copy_mode = (op_mode == 'copy')
                password = payload.get('password', None)

                import pymupdf
                streaming_move_ctx = None
                if req_doc_id and not pdf_bytes and streaming_store is not None:
                    _ddir, _man = streaming_store.load_manifest(verified_sid, req_doc_id)
                    _s_idx, _s_ent = streaming_store.resolve_page_entry(_man, page_uid=payload.get('sourcePageUid'), page_index=src_page_idx)
                    _d_idx, _d_ent = streaming_store.resolve_page_entry(_man, page_uid=payload.get('targetPageUid'), page_index=dst_page_idx)
                    _win_indices = [_s_idx] if _s_idx == _d_idx else [_s_idx, _d_idx]
                    _win_uids = [_s_ent['pageUid']] if _s_idx == _d_idx else [_s_ent['pageUid'], _d_ent['pageUid']]
                    doc = streaming_store.open_page_window_doc(_ddir, _man, _win_indices, password=password)
                    streaming_move_ctx = {
                        'docId': req_doc_id,
                        'origSrcIdx': _s_idx,
                        'origDstIdx': _d_idx,
                        'winUids': _win_uids,
                        'totalPages': len(_man.get('pages', [])),
                    }
                    src_page_idx = 0
                    dst_page_idx = 0 if _s_idx == _d_idx else 1
                else:
                    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)

                    if src_page_idx < 0 or src_page_idx >= len(doc):
                        raise ValueError(f"Invalid sourcePageIndex: {src_page_idx}")
                    if dst_page_idx < 0 or dst_page_idx >= len(doc):
                        raise ValueError(f"Invalid targetPageIndex: {dst_page_idx}")

                    src_page = doc[src_page_idx]
                    src_bounds = src_page.rect

                    def _to_valid_rect(arr):
                        if not arr or len(arr) < 4:
                            return None
                        x0, y0, x1, y1 = float(arr[0]), float(arr[1]), float(arr[2]), float(arr[3])
                        rx0, rx1 = min(x0, x1), max(x0, x1)
                        ry0, ry1 = min(y0, y1), max(y0, y1)
                        r = pymupdf.Rect(rx0, ry0, rx1, ry1) & src_bounds
                        if r.is_empty or r.width < 0.5 or r.height < 0.5:
                            return None
                        return r

                    clip_rects = []
                    for rc in raw_clips:
                        vr = _to_valid_rect(rc)
                        if vr is not None:
                            clip_rects.append(vr)

                    union_r = _to_valid_rect(union_raw) if union_raw else None
                    if not clip_rects and union_r is not None:
                        clip_rects = [union_r]
                    if not clip_rects:
                        raise ValueError("No valid clipRects provided for region move.")

                    if union_r is None:
                        ux0 = min(r.x0 for r in clip_rects)
                        uy0 = min(r.y0 for r in clip_rects)
                        ux1 = max(r.x1 for r in clip_rects)
                        uy1 = max(r.y1 for r in clip_rects)
                        union_r = pymupdf.Rect(ux0, uy0, ux1, uy1)

                    if not target_origin or len(target_origin) < 2:
                        raise ValueError("targetOrigin [x, y] is required.")
                    tx0, ty0 = float(target_origin[0]), float(target_origin[1])
                    dx = tx0 - union_r.x0
                    dy = ty0 - union_r.y0

                    # Snapshot clean source PDF BEFORE erasing the original region
                    clean_src_bytes = doc.tobytes(garbage=0)

                    img_mode = getattr(pymupdf, 'PDF_REDACT_IMAGE_PIXELS', pymupdf.PDF_REDACT_IMAGE_NONE)
                    gfx_mode = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)

                    def _apply_clean_redactions(pg):
                        if gfx_mode is not None:
                            pg.apply_redactions(images=img_mode, graphics=gfx_mode)
                        else:
                            pg.apply_redactions(images=img_mode)

                    # Preserve URI links inside selected clips (delete from source ONLY in Move mode; duplicate in Copy mode)
                    moved_links = []
                    try:
                        for lnk in list(src_page.get_links() or []):
                            lf = lnk.get('from')
                            if lf:
                                lr = pymupdf.Rect(lf)
                                if any(lr.intersects(cr) for cr in clip_rects):
                                    moved_links.append(dict(lnk))
                                    if not is_copy_mode:
                                        src_page.delete_link(lnk)
                    except Exception as ex_ml:
                        log_diagnostic_exception("Capturing moved links", "move-pdf-region", ex_ml)

                    # Detect whether the selected region is text-only (ignore full-page background images >= 80% page size)
                    # so moving text (even 1 word from a sentence on a colored background!) NEVER lifts or drags the background!
                    has_img_in_clip = False
                    pg_area = max(1.0, float(src_page.rect.width * src_page.rect.height))
                    try:
                        for im_info in (src_page.get_image_info(xrefs=True) or []):
                            if _is_ghost_deleted_image(im_info):
                                continue
                            ib = im_info.get('bbox')
                            if ib and len(ib) == 4:
                                ir = pymupdf.Rect(ib)
                                if (ir.width * ir.height) / pg_area >= 0.78:
                                    continue
                                if any(ir.intersects(cr) for cr in clip_rects):
                                    has_img_in_clip = True
                                    break
                    except Exception:
                        pass

                    extracted_text_spans = []
                    if not has_img_in_clip:
                        try:
                            raw_t = src_page.get_text("rawdict") or {}
                            for blk in raw_t.get("blocks", []):
                                if blk.get("type") != 0:
                                    continue
                                for ln in blk.get("lines", []):
                                    for sp in ln.get("spans", []):
                                        chars = sp.get("chars") or []
                                        picked = []
                                        for ch in chars:
                                            cb = ch.get("bbox")
                                            if not cb or len(cb) < 4:
                                                continue
                                            cx = (cb[0] + cb[2]) * 0.5
                                            cy = (cb[1] + cb[3]) * 0.5
                                            if any(cr.x0 - 1.5 <= cx <= cr.x1 + 1.5 and cr.y0 - 1.5 <= cy <= cr.y1 + 1.5 for cr in clip_rects):
                                                picked.append(ch)
                                        if not picked:
                                            continue
                                        sub_txt = "".join(c.get("c", "") for c in picked)
                                        if not sub_txt.strip():
                                            continue
                                        first_o = picked[0].get("origin") or [picked[0]["bbox"][0], picked[0]["bbox"][3]]
                                        extracted_text_spans.append({
                                            "text": sub_txt,
                                            "origin": first_o,
                                            "bbox": [
                                                min(c["bbox"][0] for c in picked),
                                                min(c["bbox"][1] for c in picked),
                                                max(c["bbox"][2] for c in picked),
                                                max(c["bbox"][3] for c in picked),
                                            ],
                                            "size": sp.get("size", 11.0),
                                            "color": sp.get("color", 0),
                                            "flags": sp.get("flags", 0),
                                            "font": sp.get("font", ""),
                                        })
                        except Exception:
                            extracted_text_spans = []

                    selection_scope = str(payload.get('selectionScope') or 'auto').strip().lower()
                    include_vectors_flag = bool(payload.get('includeVectors', False)) or (selection_scope == 'box')
                    is_delete_mode = (op_mode == 'delete')

                    # When user explicitly chose Box+Text (or Delete on a box/region), expand clip_rects to cover any
                    # intersecting vector card/box container so its fill, rounded border ring, and accent bar move/delete cleanly!
                    box_card_containers_src = []
                    if include_vectors_flag or is_delete_mode:
                        try:
                            import layout_container_engine as _lce_box
                            _cinfo_mv = _lce_box.detect_card_containers(src_page)
                            for _cc in (_cinfo_mv.get("cards") or []):
                                _cb = pymupdf.Rect(_cc["bbox"])
                                if any((_cb & cr).get_area() >= 0.25 * min(_cb.get_area(), max(1.0, cr.get_area())) for cr in clip_rects):
                                    box_card_containers_src.append(_cc)
                        except Exception:
                            box_card_containers_src = []
                        if box_card_containers_src:
                            union_box = None
                            for _cc in box_card_containers_src:
                                _r = pymupdf.Rect(_cc["bbox"])
                                union_box = _r if union_box is None else (union_box | _r)
                            for cr in clip_rects:
                                union_box = cr if union_box is None else (union_box | cr)
                            if union_box is not None:
                                clip_rects = [union_box & src_bounds]

                    # Direct Delete mode: cleanly remove selected text, images, and non-full-page vector boxes (Issue 14)
                    if is_delete_mode:
                        # Remove intersecting non-full-page images cleanly via delete_image (zero white boxes!)
                        try:
                            for im_del in (src_page.get_image_info(xrefs=True) or []):
                                if _is_ghost_deleted_image(im_del):
                                    continue
                                ib = im_del.get('bbox')
                                xr = im_del.get('xref')
                                if xr and ib and len(ib) == 4:
                                    ir = pymupdf.Rect(ib)
                                    if (ir.width * ir.height) / pg_area < 0.78 and any(ir.intersects(cr) for cr in clip_rects):
                                        src_page.delete_image(int(xr))
                        except Exception:
                            pass
                        for cr in clip_rects:
                            pad_del = pymupdf.Rect(
                                max(src_bounds.x0, cr.x0 - 2.0),
                                max(src_bounds.y0, cr.y0 - 2.0),
                                min(src_bounds.x1, cr.x1 + 2.0),
                                min(src_bounds.y1, cr.y1 + 2.0),
                            )
                            src_page.add_redact_annot(pad_del, fill=None)
                        rm_cov_del = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', 2)
                        src_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=rm_cov_del)
                        # Skip stamping on destination since this is pure deletion
                        is_text_only_move = False
                        is_pure_vector_move = False
                        is_hidden_ocr_move = False
                        extracted_text_spans = []
                        has_img_in_clip = False
                        clip_rects = []

                    is_text_only_move = (
                        (not is_delete_mode)
                        and (not has_img_in_clip)
                        and (not include_vectors_flag)
                        and (not bool(payload.get('hasTables', False)))
                        and len(extracted_text_spans) > 0
                    )

                    # Detect movable vector objects (either pure vector move OR Box+Text card move!)
                    movable_vec_drawings = []
                    if (not is_delete_mode) and (not has_img_in_clip) and (not is_text_only_move) and (not bool(payload.get('hasTables', False))):
                        try:
                            import layout_container_engine as _lce
                            movable_vec_drawings = _lce.find_movable_vector_drawings(src_page, clip_rects)
                        except Exception:
                            movable_vec_drawings = []
                    is_pure_vector_move = (len(movable_vec_drawings) > 0) and (len(extracted_text_spans) == 0)
                    is_box_with_text_move = (not is_delete_mode) and include_vectors_flag and (len(box_card_containers_src) > 0 or len(movable_vec_drawings) > 0) and (len(extracted_text_spans) > 0)

                    # Defense-in-depth for legacy invisible OCR text (render_mode == 3) sitting over a full-page cover/scan image:
                    # If the selected text spans are hidden OCR text over raster pixels, erase the baked-in raster glyphs
                    # with exact border-sampled background fill AND write crisp visible vector text (render_mode=0) at (dx, dy)
                    # so moving Highlighted OCR text visibly moves BOTH the text AND its highlight!
                    hidden_ocr_rects_mv = []
                    if is_text_only_move:
                        try:
                            for _tr_mv in (src_page.get_texttrace() or []):
                                if _tr_mv.get("type") == 3 and _tr_mv.get("bbox"):
                                    hidden_ocr_rects_mv.append(pymupdf.Rect(_tr_mv["bbox"]))
                        except Exception:
                            hidden_ocr_rects_mv = []

                    is_hidden_ocr_move = False
                    if is_text_only_move and hidden_ocr_rects_mv:
                        hid_hits = 0
                        for _es in extracted_text_spans:
                            _er = pymupdf.Rect(_es["bbox"])
                            if not _er.is_empty and any((_er & _hr).get_area() >= 0.40 * _er.get_area() for _hr in hidden_ocr_rects_mv):
                                hid_hits += 1
                        is_hidden_ocr_move = (hid_hits > 0 and hid_hits >= len(extracted_text_spans) * 0.5)

                    if is_hidden_ocr_move:
                        # Sample exact background & ink RGB from rendered source page before erasing
                        dst_page = doc[dst_page_idx]
                        _pix_mv = src_page.get_pixmap(dpi=200, alpha=False)
                        _sx_mv = _pix_mv.width / max(1.0, float(src_page.rect.width))
                        _sy_mv = _pix_mv.height / max(1.0, float(src_page.rect.height))

                        def _sample_mv_bg_and_ink(rect_pdf):
                            x0p = max(0, min(_pix_mv.width - 1, int(rect_pdf.x0 * _sx_mv)))
                            y0p = max(0, min(_pix_mv.height - 1, int(rect_pdf.y0 * _sy_mv)))
                            x1p = max(x0p + 1, min(_pix_mv.width, int(rect_pdf.x1 * _sx_mv)))
                            y1p = max(y0p + 1, min(_pix_mv.height, int(rect_pdf.y1 * _sy_mv)))
                            stride = _pix_mv.stride
                            n_ch = _pix_mv.n
                            samples = _pix_mv.samples
                            # Border ring samples for clean background fill
                            bg_r, bg_g, bg_b = [], [], []
                            for px in range(max(0, x0p - 3), min(_pix_mv.width, x1p + 3), 2):
                                for py in (max(0, y0p - 2), min(_pix_mv.height - 1, y1p + 1)):
                                    off = py * stride + px * n_ch
                                    bg_r.append(samples[off]); bg_g.append(samples[off + 1]); bg_b.append(samples[off + 2])
                            if bg_r:
                                bg_r.sort(); bg_g.sort(); bg_b.sort()
                                m_i = len(bg_r) // 2
                                bg_rgb = (bg_r[m_i] / 255.0, bg_g[m_i] / 255.0, bg_b[m_i] / 255.0)
                            else:
                                bg_rgb = (1.0, 1.0, 1.0)
                            # Darkest pixels inside rect for ink color
                            dark_px = []
                            for py in range(y0p, y1p, max(1, (y1p - y0p) // 12)):
                                for px in range(x0p, x1p, max(1, (x1p - x0p) // 32)):
                                    off = py * stride + px * n_ch
                                    rv, gv, bv = samples[off], samples[off + 1], samples[off + 2]
                                    lum = 0.299 * rv + 0.587 * gv + 0.114 * bv
                                    dark_px.append((lum, rv, gv, bv))
                            dark_px.sort(key=lambda t: t[0])
                            if dark_px:
                                top_k = dark_px[:max(1, len(dark_px) // 8)]
                                ink_rgb = (
                                    sum(t[1] for t in top_k) / (255.0 * len(top_k)),
                                    sum(t[2] for t in top_k) / (255.0 * len(top_k)),
                                    sum(t[3] for t in top_k) / (255.0 * len(top_k)),
                                )
                            else:
                                ink_rgb = (0.08, 0.08, 0.12)
                            return bg_rgb, ink_rgb

                        span_ink_colors = []
                        for _es in extracted_text_spans:
                            _bg_c, _ink_c = _sample_mv_bg_and_ink(pymupdf.Rect(_es["bbox"]))
                            span_ink_colors.append((_bg_c, _ink_c))

                        if not is_copy_mode:
                            for cr in clip_rects:
                                bg_fill_c, _ = _sample_mv_bg_and_ink(cr)
                                pad_cr = pymupdf.Rect(
                                    max(src_bounds.x0, cr.x0 - 1.2),
                                    max(src_bounds.y0, cr.y0 - 1.2),
                                    min(src_bounds.x1, cr.x1 + 1.2),
                                    min(src_bounds.y1, cr.y1 + 1.2),
                                )
                                src_page.add_redact_annot(pad_cr, fill=bg_fill_c)
                            no_gfx_ocr = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
                            src_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=no_gfx_ocr)

                        for idx_s, _es in enumerate(extracted_text_spans):
                            _, _ink_c = span_ink_colors[idx_s]
                            _sz = max(6.0, float(_es.get("size") or 11.0))
                            _ox, _oy = float(_es["origin"][0]) + dx, float(_es["origin"][1]) + dy
                            _fl = int(_es.get("flags") or 0)
                            _fn_in = str(_es.get("font") or "helv")
                            _is_b = bool(_fl & 16) or ("bold" in _fn_in.lower())
                            _is_i = bool(_fl & 2) or ("italic" in _fn_in.lower())
                            _fn_use = "hebi" if (_is_b and _is_i) else ("hebo" if _is_b else ("heit" if _is_i else "helv"))
                            try:
                                dst_page.insert_text(
                                    pymupdf.Point(_ox, _oy),
                                    _es["text"],
                                    fontsize=_sz,
                                    fontname=_fn_use,
                                    color=_ink_c,
                                    render_mode=0,
                                    overlay=True,
                                )
                            except Exception as ex_mv_ocr:
                                log_diagnostic_exception("Rendering moved OCR text visibly", "move-pdf-region", ex_mv_ocr)
                    elif is_delete_mode:
                        pass
                    elif is_box_with_text_move:
                        # Move/Copy BOTH vector box container(s) AND enclosed text cleanly (Issue 6)
                        dst_page = doc[dst_page_idx]
                        clean_box_src_bytes = doc.tobytes(garbage=0)
                        if not is_copy_mode:
                            for cr in clip_rects:
                                pad_bx = pymupdf.Rect(
                                    max(src_bounds.x0, cr.x0 - 2.0),
                                    max(src_bounds.y0, cr.y0 - 2.0),
                                    min(src_bounds.x1, cr.x1 + 2.0),
                                    min(src_bounds.y1, cr.y1 + 2.0),
                                )
                                src_page.add_redact_annot(pad_bx, fill=None)
                            rm_cov_bx = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', 2)
                            src_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=rm_cov_bx)
                        import layout_container_engine as _lce_bx
                        if box_card_containers_src:
                            for _cc in box_card_containers_src:
                                _cb = pymupdf.Rect(_cc["bbox"])
                                _new_cb = pymupdf.Rect(_cb.x0 + dx, _cb.y0 + dy, _cb.x1 + dx, _cb.y1 + dy)
                                _lce_bx.draw_rounded_card(
                                    dst_page,
                                    _new_cb,
                                    radius=float(_cc.get("corner_radius") or 0.0),
                                    fill_color=_cc.get("fill_color"),
                                    stroke_color=_cc.get("stroke_color"),
                                    stroke_width=float(_cc.get("stroke_width") or 1.0),
                                    accent_left=_cc.get("accent_left"),
                                    fill_opacity=float(_cc.get("fill_opacity", 1.0)),
                                    stroke_opacity=float(_cc.get("stroke_opacity", 1.0)),
                                )
                        elif movable_vec_drawings:
                            _lce_bx.replay_vector_drawings_translated(dst_page, movable_vec_drawings, dx, dy)
                        # Stamp ONLY vector text cleanly on top of the moved box (zero white background bleed!)
                        snap_bx_doc = pymupdf.open(stream=clean_box_src_bytes, filetype="pdf")
                        try:
                            for cr in clip_rects:
                                _stamp_vertical_band_1to1(
                                    dst_page, snap_bx_doc, src_page_idx,
                                    cr.y0, cr.y1, cr.y0 + dy,
                                    clip_x0=cr.x0, clip_x1=cr.x1, dst_x0=cr.x0 + dx,
                                    text_only=True,
                                )
                        finally:
                            snap_bx_doc.close()
                    elif is_pure_vector_move:
                        # Pure vector object move (transparent replay — never drags full-page white/dark background!)
                        if not is_copy_mode:
                            vec_union = None
                            for vd in movable_vec_drawings:
                                vr = pymupdf.Rect(vd['rect'])
                                vec_union = vr if vec_union is None else (vec_union | vr)
                            if vec_union is not None:
                                erase_vec_r = pymupdf.Rect(
                                    max(src_bounds.x0, vec_union.x0 - 1.5),
                                    max(src_bounds.y0, vec_union.y0 - 1.5),
                                    min(src_bounds.x1, vec_union.x1 + 1.5),
                                    min(src_bounds.y1, vec_union.y1 + 1.5),
                                )
                                src_page.add_redact_annot(erase_vec_r, fill=None)
                                rm_cov = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', 2)
                                src_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=rm_cov)
                        dst_page = doc[dst_page_idx]
                        import layout_container_engine as _lce
                        _lce.replay_vector_drawings_translated(dst_page, movable_vec_drawings, dx, dy)
                    else:
                        # Step A: In Move mode, cleanly lift content from source page using transparent redaction.
                        # For text-only moves, redact ONLY text (keep background color/fill & graphics 100% intact!).
                        if not is_copy_mode:
                            for cr in clip_rects:
                                src_page.add_redact_annot(cr, fill=None)
                            if is_text_only_move:
                                no_gfx = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
                                src_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=no_gfx)
                            else:
                                _apply_clean_redactions(src_page)

                        dst_page = doc[dst_page_idx]
                        merged_paragraph = False
                        merged_bounds = None

                        # Step B1 (Smart Paragraph Merge):
                        # When a text-only selection is moved/copied onto an existing paragraph/line on dst_page,
                        # cleanly append the moved text after the existing paragraph's end (adding a single space
                        # after full stop / punctuation, never garbling or overlapping!) and reflow/wrap neatly!
                        if is_text_only_move and extracted_text_spans:
                            try:
                                def _join_clean_lines(line_strs):
                                    out_s = ""
                                    for ln_s in line_strs:
                                        part = re.sub(r'\s+', ' ', str(ln_s or '')).strip()
                                        if not part:
                                            continue
                                        if not out_s:
                                            out_s = part
                                        elif re.search(r'[A-Za-z]-$', out_s) and part[:1].islower():
                                            out_s = out_s[:-1] + part
                                        else:
                                            out_s = out_s + " " + part
                                    return out_s.strip()

                                # Build reading-order text of moved spans
                                moved_sorted = sorted(extracted_text_spans, key=lambda s: (round(float(s['bbox'][1]) / 4.0), float(s['bbox'][0])))
                                moved_vlines = []
                                for ms in moved_sorted:
                                    yc_m = 0.5 * (float(ms['bbox'][1]) + float(ms['bbox'][3]))
                                    mh = max(6.0, float(ms['bbox'][3]) - float(ms['bbox'][1]))
                                    if moved_vlines and abs(yc_m - moved_vlines[-1]['yc']) <= max(4.0, mh * 0.55):
                                        moved_vlines[-1]['spans'].append(ms)
                                    else:
                                        moved_vlines.append({'yc': yc_m, 'spans': [ms]})
                                moved_line_strs = []
                                for mvl in moved_vlines:
                                    mvl['spans'].sort(key=lambda s: float(s['bbox'][0]))
                                    moved_line_strs.append("".join(str(s.get('text') or '') for s in mvl['spans']))
                                moved_para_text = _join_clean_lines(moved_line_strs)

                                drop_r = pymupdf.Rect(tx0, ty0, tx0 + max(12.0, union_r.width), ty0 + max(10.0, union_r.height))
                                drop_probe = pymupdf.Rect(drop_r.x0 - 4.0, drop_r.y0 - 6.0, drop_r.x1 + 4.0, drop_r.y1 + 6.0)
                                dst_dict = dst_page.get_text("dict") or {}
                                all_dst_blks = [b for b in dst_dict.get("blocks", []) if b.get("type") == 0 and b.get("lines")]

                                best_blk = None
                                best_score = 0.0
                                for blk in all_dst_blks:
                                    br = pymupdf.Rect(blk["bbox"])
                                    if br.is_empty or br.width < 18.0 or br.height < 6.0:
                                        continue
                                    # Extract text length check (skip tiny standalone page numbers / bullets)
                                    b_txt = " ".join(
                                        "".join(str(sp.get("text") or "") for sp in ln.get("spans", []))
                                        for ln in blk.get("lines", [])
                                    ).strip()
                                    if len(b_txt) < 4:
                                        continue
                                    inter = br & drop_probe
                                    if inter.is_empty:
                                        continue
                                    # Prefer blocks whose text actually overlaps the dropped region or drop top-left
                                    score = inter.get_area()
                                    if br.x0 - 8 <= tx0 <= br.x1 + 24 and br.y0 - 8 <= ty0 <= br.y1 + 8:
                                        score += 500.0
                                    if score > best_score:
                                        best_score = score
                                        best_blk = blk

                                if best_blk is not None and len(moved_para_text) >= 2:
                                    br = pymupdf.Rect(best_blk["bbox"])
                                    # Skip merging if target block lives inside a ruled table
                                    in_table = False
                                    try:
                                        if dst_page.get_drawings():
                                            tf = dst_page.find_tables()
                                            for tb in (tf.tables if tf else []):
                                                tbr = pymupdf.Rect(tb.bbox)
                                                if not (tbr & br).is_empty and ((tbr & br).get_area() / max(1.0, br.get_area())) >= 0.5:
                                                    in_table = True
                                                    break
                                    except Exception:
                                        in_table = False

                                    if not in_table:
                                        tgt_lines = best_blk.get("lines", [])
                                        tgt_line_strs = [
                                            "".join(str(sp.get("text") or "") for sp in ln.get("spans", []))
                                            for ln in tgt_lines
                                        ]
                                        existing_para_text = _join_clean_lines(tgt_line_strs)

                                        if existing_para_text:
                                            # Smart English join: preserve sentence punctuation & add exactly one space
                                            if re.search(r'[A-Za-z]-$', existing_para_text) and moved_para_text[:1].islower():
                                                combined_text = existing_para_text[:-1] + moved_para_text
                                            else:
                                                combined_text = existing_para_text.rstrip() + " " + moved_para_text.lstrip()

                                            # Sample dominant body span style from target paragraph
                                            dom_span = None
                                            dom_len = -1
                                            for ln in tgt_lines:
                                                for sp in ln.get("spans", []):
                                                    stxt = str(sp.get("text") or "").strip()
                                                    if len(stxt) > dom_len:
                                                        dom_len = len(stxt)
                                                        dom_span = sp
                                            dom_span = dom_span or {}
                                            m_font_raw = str(dom_span.get("font") or "helv")
                                            try:
                                                _m_bf_map, _m_slot_map, _ = _build_page_font_alias_map(doc, dst_page_idx)
                                            except Exception:
                                                _m_bf_map, _m_slot_map = {}, {}
                                            _m_alias = _m_bf_map.get(m_font_raw) or _m_bf_map.get(m_font_raw.lower())
                                            if _m_alias is None and _is_synthetic_pdf_font_name(m_font_raw):
                                                _m_tail = m_font_raw.split('+')[-1].strip()
                                                _m_alias = _m_slot_map.get(_m_tail) or _m_slot_map.get(_m_tail.lower())
                                            m_font_in = (_m_alias.get("fontName") or _m_alias.get("cleanFamily") or m_font_raw) if _m_alias else m_font_raw
                                            m_sz = max(6.5, min(36.0, float(dom_span.get("size") or 10.5)))
                                            m_flags = int(dom_span.get("flags") or 0)
                                            m_is_b = bool(m_flags & 16) or ("bold" in m_font_in.lower()) or bool(_m_alias and _m_alias.get("isBold"))
                                            m_is_i = bool(m_flags & 2) or ("italic" in m_font_in.lower() or "oblique" in m_font_in.lower()) or bool(_m_alias and _m_alias.get("isItalic"))
                                            m_ci = int(dom_span.get("color") or 0)
                                            m_col = (((m_ci >> 16) & 255) / 255.0, ((m_ci >> 8) & 255) / 255.0, (m_ci & 255) / 255.0)

                                            # Paragraph horizontal bounds (preserve first-line indent if present; use column width for single-line targets)
                                            line_x0s = [float(ln["bbox"][0]) for ln in tgt_lines if ln.get("bbox")]
                                            line_x1s = [float(ln["bbox"][2]) for ln in tgt_lines if ln.get("bbox")]
                                            first_line_x0 = line_x0s[0] if line_x0s else float(br.x0)
                                            body_x0 = min(line_x0s[1:]) if len(line_x0s) > 1 else first_line_x0
                                            if abs(first_line_x0 - body_x0) <= 5.0:
                                                first_line_x0 = body_x0

                                            # Infer column right margin from target block + sibling body blocks on page
                                            col_x1_cands = [max(line_x1s) if line_x1s else float(br.x1)]
                                            for ob in all_dst_blks:
                                                obr = pymupdf.Rect(ob["bbox"])
                                                if abs(obr.x0 - body_x0) <= 24.0 and obr.width >= 120.0:
                                                    col_x1_cands.append(float(obr.x1))
                                            para_x1 = min(float(dst_page.rect.width) - 24.0, max(col_x1_cands))
                                            if (para_x1 - body_x0) < 120.0:
                                                para_x1 = max(para_x1, min(float(dst_page.rect.width) - 36.0, body_x0 + 420.0))

                                            # Compute exact line baseline & spacing
                                            baselines = []
                                            for ln in tgt_lines:
                                                sps = ln.get("spans") or []
                                                if sps and sps[0].get("origin"):
                                                    baselines.append(float(sps[0]["origin"][1]))
                                                elif ln.get("bbox"):
                                                    baselines.append(float(ln["bbox"][3]) - m_sz * 0.2)
                                            first_base_y = baselines[0] if baselines else (float(br.y0) + m_sz * 0.85)
                                            gaps = [baselines[k + 1] - baselines[k] for k in range(len(baselines) - 1) if 4.0 <= (baselines[k + 1] - baselines[k]) <= m_sz * 2.5]
                                            if gaps:
                                                gaps.sort()
                                                line_step = gaps[len(gaps) // 2]
                                            else:
                                                line_step = max(m_sz * 1.24, (float(tgt_lines[0]["bbox"][3]) - float(tgt_lines[0]["bbox"][1])) * 1.15) if tgt_lines else (m_sz * 1.28)

                                            # Phase 1: Plan word wrapping BEFORE redactions/reflow (embed_on_page=False!)
                                            plan_alias, plan_fobj, _ = resolve_document_font(doc, dst_page, m_font_in, m_is_b, m_is_i, embed_on_page=False)

                                            def _measure_w(s_val):
                                                if plan_fobj is not None:
                                                    try:
                                                        return float(plan_fobj.text_length(s_val, fontsize=m_sz))
                                                    except Exception:
                                                        pass
                                                try:
                                                    return float(pymupdf.get_text_length(s_val, fontname=plan_alias, fontsize=m_sz))
                                                except Exception:
                                                    return len(s_val) * m_sz * 0.52

                                            words_m = combined_text.split()
                                            wrapped = []
                                            cur_ln = ""
                                            for w_tok in words_m:
                                                avail_w = max(60.0, para_x1 - (first_line_x0 if len(wrapped) == 0 else body_x0))
                                                cand = (cur_ln + " " + w_tok) if cur_ln else w_tok
                                                if not cur_ln or _measure_w(cand) <= avail_w + 1.0:
                                                    cur_ln = cand
                                                else:
                                                    wrapped.append(cur_ln)
                                                    cur_ln = w_tok
                                            if cur_ln:
                                                wrapped.append(cur_ln)

                                            if wrapped:
                                                old_y1 = float(br.y1)
                                                new_y1 = first_base_y + (len(wrapped) - 1) * line_step + m_sz * 0.28
                                                delta_h = new_y1 - old_y1

                                                dst_meta = _detect_page_columns_and_margins(dst_page, [body_x0, float(br.y0), para_x1, old_y1])
                                                dst_top_m = float(dst_meta.get('top_margin', 42.0))
                                                dst_bot_m = float(dst_meta.get('bottom_margin', 42.0))
                                                dst_active_col = dst_meta.get('active_col') if dst_meta.get('is_multi_column') else None
                                                page_bottom_limit = float(dst_page.rect.height) - max(40.0, dst_bot_m) - 2.0
                                                move_reflow_stats = {
                                                    'pageNumOffset': (streaming_move_ctx['origDstIdx'] - dst_page_idx) if streaming_move_ctx is not None else 0,
                                                    'logicalTotalPages': streaming_move_ctx['totalPages'] if streaming_move_ctx is not None else len(doc),
                                                }

                                                # Partition merged paragraph lines into lines staying on dst_page vs lines overflowing onto next page
                                                fit_lines = []
                                                ov_lines = []
                                                for li_m, ln_txt in enumerate(wrapped):
                                                    ly_m = first_base_y + li_m * line_step
                                                    if not ov_lines and (ly_m + m_sz * 0.28 <= page_bottom_limit or li_m == 0):
                                                        fit_lines.append((first_line_x0 if li_m == 0 else body_x0, ly_m, ln_txt))
                                                    else:
                                                        ov_lines.append((body_x0, ln_txt))

                                                # Push content below down cleanly if the merged paragraph needs more vertical space!
                                                if delta_h > 2.0:
                                                    try:
                                                        _reflow_push_down(
                                                            doc,
                                                            dst_page_idx,
                                                            split_y=old_y1 + 1.5,
                                                            delta_y=delta_h + 2.5,
                                                            line_bbox=[body_x0, float(br.y0), para_x1, old_y1],
                                                            stats=move_reflow_stats,
                                                        )
                                                    except Exception as ex_rp:
                                                        log_diagnostic_exception("Push down during smart paragraph merge", "move-pdf-region", ex_rp)
                                                    finally:
                                                        # PyMuPDF detaches existing Page handles whenever doc.new_page() runs
                                                        # (e.g. overflow page added during push-down); always re-acquire dst_page!
                                                        dst_page = doc[dst_page_idx]
                                                        src_page = doc[src_page_idx]

                                                # Erase old target paragraph text ONLY (preserve any background fills/images!)
                                                pad_tgt = pymupdf.Rect(
                                                    max(0.0, br.x0 - 0.8),
                                                    max(0.0, br.y0 - 0.8),
                                                    min(dst_page.rect.width, br.x1 + 0.8),
                                                    min(dst_page.rect.height, br.y1 + 0.8),
                                                )
                                                dst_page.add_redact_annot(pad_tgt, fill=None)
                                                no_gfx_m = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
                                                dst_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=no_gfx_m)

                                                # Phase 2: Embed resolved font AFTER redactions & write fitting lines onto dst_page!
                                                draw_alias, _, draw_fpath = resolve_document_font(doc, dst_page, m_font_in, m_is_b, m_is_i, embed_on_page=True)
                                                for (lx_m, ly_m, ln_txt) in fit_lines:
                                                    ins_kw = {
                                                        'fontsize': m_sz,
                                                        'fontname': draw_alias,
                                                        'color': m_col,
                                                        'overlay': True,
                                                    }
                                                    if draw_fpath:
                                                        ins_kw['fontfile'] = draw_fpath
                                                    try:
                                                        dst_page.insert_text(pymupdf.Point(lx_m, ly_m), ln_txt, **ins_kw)
                                                    except Exception:
                                                        fb_fn = 'hebi' if (m_is_b and m_is_i) else ('hebo' if m_is_b else ('heit' if m_is_i else 'helv'))
                                                        dst_page.insert_text(pymupdf.Point(lx_m, ly_m), ln_txt, fontsize=m_sz, fontname=fb_fn, color=m_col, overlay=True)

                                                # Phase 3: Roll overflowing paragraph lines cleanly onto next/new continuation page (with copied header/footer + incremented page number!)
                                                if ov_lines:
                                                    cur_ov_idx = dst_page_idx + 1
                                                    rem_ov = list(ov_lines)
                                                    while rem_ov:
                                                        if cur_ov_idx >= len(doc):
                                                            _create_continuation_page_with_chrome(doc, cur_ov_idx - 1, stats=move_reflow_stats)
                                                        ov_pg_h = float(doc[cur_ov_idx].rect.height)
                                                        ov_bot_limit = ov_pg_h - max(40.0, dst_bot_m) - 2.0
                                                        max_lines_pg = max(1, int((ov_bot_limit - (dst_top_m + m_sz * 0.85)) // max(6.0, line_step)) + 1)
                                                        chunk_ov = rem_ov[:max_lines_pg]
                                                        rem_ov = rem_ov[max_lines_pg:]
                                                        ov_block_h = len(chunk_ov) * line_step + 10.0
                                                        _push_page_content_down_recursive(
                                                            doc,
                                                            cur_ov_idx,
                                                            split_y=dst_top_m - 6.0,
                                                            target_clear_y=dst_top_m + ov_block_h,
                                                            top_margin=dst_top_m,
                                                            bottom_margin=dst_bot_m,
                                                            stats=move_reflow_stats,
                                                            active_col=dst_active_col,
                                                            keep_with_next=True,
                                                        )
                                                        ov_pg = doc[cur_ov_idx]
                                                        ov_alias, _, ov_fpath = resolve_document_font(doc, ov_pg, m_font_in, m_is_b, m_is_i, embed_on_page=True)
                                                        for oi_m, (ox_m, otxt) in enumerate(chunk_ov):
                                                            oy_m = dst_top_m + m_sz * 0.85 + oi_m * line_step
                                                            ov_kw = {
                                                                'fontsize': m_sz,
                                                                'fontname': ov_alias,
                                                                'color': m_col,
                                                                'overlay': True,
                                                            }
                                                            if ov_fpath:
                                                                ov_kw['fontfile'] = ov_fpath
                                                            try:
                                                                ov_pg.insert_text(pymupdf.Point(ox_m, oy_m), otxt, **ov_kw)
                                                            except Exception:
                                                                fb_fn = 'hebi' if (m_is_b and m_is_i) else ('hebo' if m_is_b else ('heit' if m_is_i else 'helv'))
                                                                ov_pg.insert_text(pymupdf.Point(ox_m, oy_m), otxt, fontsize=m_sz, fontname=fb_fn, color=m_col, overlay=True)
                                                        cur_ov_idx += 1
                                                    dst_page = doc[dst_page_idx]
                                                    src_page = doc[src_page_idx]

                                                merged_paragraph = True
                                                # Auto-clean emptied source callout/card box if all its text was merged out (Issue 14)
                                                if not is_copy_mode and src_page_idx == dst_page_idx:
                                                    try:
                                                        import layout_container_engine as _lce_ec
                                                        _pre_snap_ec = pymupdf.open(stream=clean_src_bytes, filetype="pdf")
                                                        try:
                                                            _cinfo_ec = _lce_ec.detect_card_containers(_pre_snap_ec[src_page_idx])
                                                            for _cc_ec in (_cinfo_ec.get("cards") or []):
                                                                _cb_ec = pymupdf.Rect(_cc_ec["bbox"])
                                                                if any((_cb_ec & _cr_ec).get_area() > 0 for _cr_ec in clip_rects):
                                                                    rem_txt = (src_page.get_text("text", clip=_cb_ec) or "").strip()
                                                                    if not rem_txt:
                                                                        _er_ec = pymupdf.Rect(
                                                                            max(0.0, _cb_ec.x0 - 2.0),
                                                                            max(0.0, _cb_ec.y0 - 2.0),
                                                                            min(float(src_page.rect.width), _cb_ec.x1 + 2.0),
                                                                            min(float(src_page.rect.height), _cb_ec.y1 + 2.0),
                                                                        )
                                                                        src_page.add_redact_annot(_er_ec, fill=None)
                                                                        src_page.apply_redactions(
                                                                            images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                                                            graphics=getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', 2),
                                                                        )
                                                        finally:
                                                            _pre_snap_ec.close()
                                                    except Exception:
                                                        pass
                                                fit_bottom_y = (fit_lines[-1][1] + m_sz * 0.28) if fit_lines else new_y1
                                                merged_bounds = [
                                                    round(min(first_line_x0, body_x0), 2),
                                                    round(float(br.y0), 2),
                                                    round(para_x1, 2),
                                                    round(fit_bottom_y, 2),
                                                ]
                            except Exception as ex_pm:
                                log_diagnostic_exception("Smart paragraph merge fallback", "move-pdf-region", ex_pm)
                                merged_paragraph = False

                        # Step B2: If dropped onto empty space (no target paragraph merged), stamp 1:1 vector clip!
                        if not merged_paragraph:
                            dst_page = doc[dst_page_idx]
                            # Pure raster image move/copy (Issue 5): extract exact image stream + alpha smask and
                            # insert directly with ZERO show_pdf_page (completely eliminates 1px white border on dark pages!)
                            direct_img_handled = False
                            if has_img_in_clip and not extracted_text_spans and not bool(payload.get('hasTables', False)):
                                try:
                                    img_snap_doc = pymupdf.open(stream=clean_src_bytes, filetype="pdf")
                                    try:
                                        isp = img_snap_doc[src_page_idx]
                                        matched_imgs = []
                                        for _imi in (isp.get_image_info(xrefs=True) or []):
                                            if _is_ghost_deleted_image(_imi):
                                                continue
                                            _xr = _imi.get('xref')
                                            _ib = _imi.get('bbox')
                                            if not _xr or not _ib or len(_ib) != 4:
                                                continue
                                            _ir = pymupdf.Rect(_ib)
                                            if (_ir.width * _ir.height) / pg_area >= 0.78:
                                                continue
                                            if any(not (_ir & cr).is_empty for cr in clip_rects):
                                                matched_imgs.append((int(_xr), _ir))
                                        if matched_imgs:
                                            from PIL import Image as _PilImg
                                            for _xr, _ir in matched_imgs:
                                                if not is_copy_mode:
                                                    try:
                                                        src_page.delete_image(_xr)
                                                    except Exception:
                                                        pass
                                                img_dict = img_snap_doc.extract_image(_xr)
                                                raw_bytes = img_dict.get("image") if img_dict else None
                                                smask_xr = int(img_dict.get("smask") or 0) if img_dict else 0
                                                if raw_bytes:
                                                    if smask_xr > 0:
                                                        sm_dict = img_snap_doc.extract_image(smask_xr)
                                                        if sm_dict and sm_dict.get("image"):
                                                            base_im = _PilImg.open(io.BytesIO(raw_bytes)).convert("RGB")
                                                            mask_im = _PilImg.open(io.BytesIO(sm_dict["image"])).convert("L")
                                                            if mask_im.size != base_im.size:
                                                                mask_im = mask_im.resize(base_im.size)
                                                            base_im.putalpha(mask_im)
                                                            out_buf = io.BytesIO()
                                                            base_im.save(out_buf, format="PNG")
                                                            raw_bytes = out_buf.getvalue()
                                                    dst_ir = pymupdf.Rect(_ir.x0 + dx, _ir.y0 + dy, _ir.x1 + dx, _ir.y1 + dy)
                                                    dst_page.insert_image(dst_ir, stream=raw_bytes, keep_proportion=False, overlay=True)
                                            direct_img_handled = True
                                    finally:
                                        img_snap_doc.close()
                                except Exception as ex_di:
                                    log_diagnostic_exception("Direct image extraction fallback", "move-pdf-region", ex_di)
                                    direct_img_handled = False

                            for cr in ([] if direct_img_handled else clip_rects):
                                clip_doc = pymupdf.open(stream=clean_src_bytes, filetype="pdf")
                                try:
                                    sp = clip_doc[src_page_idx]
                                    pr = sp.rect

                                    keep_r = pymupdf.Rect(cr)
                                    try:
                                        raw_dict = sp.get_text("rawdict", clip=cr + (-2, -4, 2, 4))
                                        for blk in raw_dict.get("blocks", []):
                                            if blk.get("type") != 0:
                                                continue
                                            for ln in blk.get("lines", []):
                                                for span in ln.get("spans", []):
                                                    for ch in span.get("chars", []):
                                                        cb = ch.get("bbox")
                                                        if not cb or len(cb) < 4:
                                                            continue
                                                        cx = (cb[0] + cb[2]) * 0.5
                                                        cy = (cb[1] + cb[3]) * 0.5
                                                        if cr.x0 <= cx <= cr.x1 and cr.y0 <= cy <= cr.y1:
                                                            keep_r |= pymupdf.Rect(cb)
                                    except Exception:
                                        pass
                                    keep_r = keep_r & pr

                                    if is_text_only_move:
                                        # Remove all colored background fills/graphics/images from clip_doc while leaving
                                        # original vector text streams (exact font, exact size, exact letter spacing!) intact!
                                        sp.add_redact_annot(pr, fill=None)
                                        rm_gfx = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED', 2)
                                        keep_txt = getattr(pymupdf, 'PDF_REDACT_TEXT_NONE', 1)
                                        sp.apply_redactions(
                                            images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                                            graphics=rm_gfx,
                                            text=keep_txt,
                                        )

                                    # When moving a raster image without text, tighten keep_r to the exact enclosed image bbox
                                    # so surrounding background pixels & anti-aliased seams are never carried along!
                                    if has_img_in_clip and not extracted_text_spans:
                                        try:
                                            img_union = None
                                            for _imi in (sp.get_image_info(xrefs=True) or []):
                                                if _is_ghost_deleted_image(_imi):
                                                    continue
                                                _ib = _imi.get('bbox')
                                                if _ib and len(_ib) == 4:
                                                    _ir = pymupdf.Rect(_ib)
                                                    if (_ir.width * _ir.height) / pg_area >= 0.78:
                                                        continue
                                                    if not (_ir & cr).is_empty:
                                                        img_union = _ir if img_union is None else (img_union | _ir)
                                            if img_union is not None and not img_union.is_empty:
                                                keep_r = (img_union & pr)
                                        except Exception:
                                            pass

                                    pad_top = max(pr.y0, keep_r.y0)
                                    pad_bot = min(pr.y1, keep_r.y1)
                                    pad_left = max(pr.x0, keep_r.x0)
                                    pad_right = min(pr.x1, keep_r.x1)
                                    outer_strips = [
                                        pymupdf.Rect(pr.x0, pr.y0, pr.x1, pad_top),
                                        pymupdf.Rect(pr.x0, pad_bot, pr.x1, pr.y1),
                                        pymupdf.Rect(pr.x0, pad_top, pad_left, pad_bot),
                                        pymupdf.Rect(pad_right, pad_top, pr.x1, pad_bot),
                                    ]
                                    added_strip = False
                                    for strip in outer_strips:
                                        if strip.width > 0.2 and strip.height > 0.2:
                                            sp.add_redact_annot(strip, fill=None)
                                            added_strip = True
                                    if added_strip:
                                        _apply_clean_redactions(sp)

                                    # Inset clip by 0.25pt when stamping non-text raster/mixed regions to prevent white anti-alias fringes
                                    stamp_clip = keep_r
                                    if (not is_text_only_move) and keep_r.width > 4.0 and keep_r.height > 4.0:
                                        stamp_clip = pymupdf.Rect(keep_r.x0 + 0.25, keep_r.y0 + 0.25, keep_r.x1 - 0.25, keep_r.y1 - 0.25)
                                    dst_r = pymupdf.Rect(stamp_clip.x0 + dx, stamp_clip.y0 + dy, stamp_clip.x1 + dx, stamp_clip.y1 + dy)
                                    dst_page.show_pdf_page(dst_r, clip_doc, src_page_idx, clip=stamp_clip, overlay=True)
                                finally:
                                    clip_doc.close()

                    # Re-insert moved links shifted onto destination page
                    dst_page = doc[dst_page_idx]
                    for lnk in moved_links:
                        try:
                            lf = pymupdf.Rect(lnk['from'])
                            new_lnk = dict(lnk)
                            new_lnk['from'] = pymupdf.Rect(lf.x0 + dx, lf.y0 + dy, lf.x1 + dx, lf.y1 + dy)
                            dst_page.insert_link(new_lnk)
                        except Exception as ex_il:
                            log_diagnostic_exception("Re-inserting moved link", "move-pdf-region", ex_il)

                    if streaming_move_ctx is not None:
                        _overrides = {}
                        _win_uids = streaming_move_ctx['winUids']
                        for _li, _uid in enumerate(_win_uids):
                            if _li < len(doc):
                                _overrides[_uid] = streaming_store.extract_single_page_slice_bytes(doc, _li)
                        _overflow_pages = []
                        if len(doc) > len(_win_uids):
                            for _oi in range(len(_win_uids), len(doc)):
                                _overflow_pages.append(streaming_store.extract_single_page_slice_bytes(doc, _oi))
                        _dst_uid_ref = _win_uids[dst_page_idx] if dst_page_idx < len(_win_uids) else _win_uids[-1]
                        _cm = streaming_store.commit_page_overrides(
                            verified_sid,
                            streaming_move_ctx['docId'],
                            _overrides,
                            action_name='REGION_COPY' if is_copy_mode else 'REGION_MOVE',
                            details=f"{'Copied' if is_copy_mode else 'Moved'} region Page {streaming_move_ctx['origSrcIdx']+1} -> Page {streaming_move_ctx['origDstIdx']+1}",
                            insert_overflow_after_uid=_dst_uid_ref if _overflow_pages else None,
                            overflow_pages_bytes=_overflow_pages if _overflow_pages else None,
                        )
                        streaming_move_ctx['commit'] = _cm
                        out_bytes = b''
                    elif is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True)
                finally:
                    doc.close()

                if streaming_move_ctx is not None:
                    _cm = streaming_move_ctx['commit']
                    _did = streaming_move_ctx['docId']
                    append_session_action(
                        session_id,
                        'REGION_COPY' if is_copy_mode else 'REGION_MOVE',
                        f"{'Copied' if is_copy_mode else 'Moved'} selected region from Page {streaming_move_ctx['origSrcIdx'] + 1} to Page {streaming_move_ctx['origDstIdx'] + 1} (streaming delta)",
                        page_index=streaming_move_ctx['origDstIdx'],
                        source='server_edit',
                    )
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'success': True,
                        'streamingDelta': True,
                        'mode': 'copy' if is_copy_mode else 'move',
                        'docId': _did,
                        'rev': _cm['rev'],
                        'sourcePageIndex': streaming_move_ctx['origSrcIdx'],
                        'targetPageIndex': streaming_move_ctx['origDstIdx'],
                        'affectedPageUids': _cm['affectedPageUids'],
                        'affectedPageIndices': _cm['affectedPageIndices'],
                        'addedPages': _cm.get('addedPages', []),
                        'structuralChanged': bool(_cm.get('addedPages') and _cm.get('pages')),
                        'pages': _cm.get('pages') if _cm.get('addedPages') else None,
                        'pageUrls': {u: f"/api/docs/{_did}/page/{u}?rev={_cm['rev']}" for u in _cm['affectedPageUids']},
                        'canUndo': _cm['canUndo'],
                        'canRedo': _cm['canRedo'],
                        'mergedParagraph': bool(locals().get('merged_paragraph', False)),
                        'mergedBounds': locals().get('merged_bounds', None),
                    }).encode('utf-8'))
                    return

                append_session_action(
                    session_id,
                    'REGION_COPY' if is_copy_mode else 'REGION_MOVE',
                    f"{'Copied' if is_copy_mode else 'Moved'} selected region from Page {src_page_idx + 1} to Page {dst_page_idx + 1}",
                    page_index=dst_page_idx,
                    source='server_edit',
                )

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'mode': 'copy' if is_copy_mode else 'move',
                    'mergedParagraph': bool(locals().get('merged_paragraph', False)),
                    'mergedBounds': locals().get('merged_bounds', None),
                    'updatedPdfBase64': out_b64,
                    'pdf_base64': out_b64,
                    'sourcePageIndex': src_page_idx,
                    'targetPageIndex': dst_page_idx
                }).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/move-pdf-region", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/add-page-borders':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                session_id = verified_sid

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    try:
                        pdf_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        pdf_bytes = None

                if not pdf_bytes or len(pdf_bytes) == 0:
                    raise ValueError("No PDF source document bytes provided.")

                password = payload.get('password', None)
                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)

                    target_pages = add_vector_page_borders(doc, payload)

                    if is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True)
                finally:
                    doc.close()

                desc = f"Added Page Borders [Style: {payload.get('style', 'solid')}, Width: {payload.get('width', 1.5)}pt, Margin: {payload.get('margin', 36)}pt] on Pages: {', '.join(str(p+1) for p in target_pages)}"
                append_session_action(session_id, 'PAGE_BORDERS_ADD', desc, source='server_pages')
                write_to_log_file(pdf_editor_logs, desc, level='INFO', action='PAGE_BORDERS_ADD')

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'updatedPdfBase64': out_b64,
                    'pages': target_pages
                }).encode('utf-8'))
                return
            except ValueError as ve:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(ve)}).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/add-page-borders", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/document-fonts':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                raw_b64 = payload.get('pdf_base64', payload.get('pdfBase64', ''))
                req_doc_id = payload.get('docId')
                skip_download = bool(payload.get('skipDownload', False))

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    try:
                        pdf_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        pdf_bytes = None

                password = payload.get('password', None)
                import pymupdf
                if req_doc_id and not pdf_bytes and streaming_store is not None:
                    _, abs_pdf_p, _ = streaming_store.assemble_document_to_file(verified_sid, req_doc_id, password=password)
                    doc = pymupdf.open(abs_pdf_p)
                elif pdf_bytes:
                    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                else:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': True, 'fonts': [], 'missingToDownload': [], 'summary': {}}).encode('utf-8'))
                    return
                if doc.is_encrypted and password:
                    doc.authenticate(password)

                fonts_map = {}
                missing_map = {}
                seen_xrefs = set()
                for p_idx in range(len(doc)):
                    try:
                        p_fonts = doc.get_page_fonts(p_idx)
                        for f_entry in p_fonts:
                            f_xref = f_entry[0]
                            f_name = f_entry[3]
                            if f_xref in seen_xrefs:
                                continue
                            seen_xrefs.add(f_xref)

                            disp_fam, slug, b_flag, i_flag, is_resolvable = _normalize_pdf_font_name(f_name)
                            clean_family = disp_fam or f_name.split('+')[-1].strip()

                            font_record = {
                                "xref": f_xref,
                                "fontName": f_name,
                                "rawPdfFont": f_name,
                                "cleanFamily": clean_family,
                                "slug": slug,
                                "isBold": b_flag,
                                "isItalic": i_flag,
                                "ext": f_entry[1] or "ttf",
                                "fontType": f_entry[2],
                                "isEmbedded": False,
                                "dataUri": None,
                                "fontUrl": None,
                                "status": "unknown",
                                "source": None,
                                "nearestFallback": None,
                                "nearestFallbackSource": None,
                                "failureReason": None,
                            }
                            try:
                                base_name, ext, f_type, buf = doc.extract_font(f_xref)
                                ident = _resolve_embedded_font_identity(
                                    doc, f_xref, f_name, str(f_entry[4] or ""),
                                    extracted=(base_name, ext, f_type, buf),
                                )
                                if buf and len(buf) > 0 and is_valid_web_font(buf):
                                    font_record["isEmbedded"] = True
                                    b64_buf = base64.b64encode(buf).decode("utf-8")
                                    font_record["dataUri"] = f"data:font/{ext or 'ttf'};base64,{b64_buf}"
                                if ident.get("resolved") or (ident.get("cleanFamily") and _is_synthetic_pdf_font_name(f_name)):
                                    real_fam = ident.get("cleanFamily") or ident.get("fontName")
                                    bn_disp, bn_slug, bn_b, bn_i, bn_res = _normalize_pdf_font_name(real_fam)
                                    font_record["fontName"] = ident.get("fontName") or real_fam
                                    font_record["cleanFamily"] = bn_disp or real_fam
                                    disp_fam = font_record["cleanFamily"]
                                    slug = bn_slug
                                    is_resolvable = bn_res
                                    b_flag = bool(ident.get("isBold") or bn_b)
                                    i_flag = bool(ident.get("isItalic") or bn_i)
                                    font_record["slug"] = bn_slug
                                    font_record["isBold"] = b_flag
                                    font_record["isItalic"] = i_flag
                                elif base_name and not _is_synthetic_pdf_font_name(base_name):
                                    bn_disp, bn_slug, bn_b, bn_i, bn_res = _normalize_pdf_font_name(base_name)
                                    if bn_disp:
                                        font_record["cleanFamily"] = bn_disp
                                        disp_fam = bn_disp
                                        slug = bn_slug
                                        is_resolvable = bn_res
                                        font_record["slug"] = bn_slug
                            except Exception:
                                pass

                            # Always check server fonts_cache/ and Ubuntu/Windows system fonts so server-side editing
                            # has a full-charset TTF/OTF even when the PDF only embedded a partial glyph subset!
                            loc_font = find_local_font_file(disp_fam or clean_family, b_flag, i_flag)
                            if loc_font and os.path.exists(loc_font):
                                fn_base = os.path.basename(loc_font)
                                with _SERVABLE_FONT_LOCK:
                                    _SERVABLE_FONT_MAP[fn_base.lower()] = loc_font
                                in_cache = _is_path_in_fonts_cache(loc_font)
                                font_record["fontUrl"] = f"/fonts/{fn_base}"
                                font_record["status"] = "cached" if in_cache else "system"
                                font_record["source"] = "fonts_cache" if in_cache else "system"
                                if not font_record["isEmbedded"]:
                                    font_record["isEmbedded"] = True
                            else:
                                # Not found in fonts_cache/ or system fonts -> check negative cache or queue for download!
                                neg_ent = _check_negative_font_cache(slug, b_flag, i_flag) if is_resolvable else {
                                    'reason': 'Embedded subset font ID has no external font family name'
                                }
                                if neg_ent is not None:
                                    fb_p, fb_disp, fb_src = find_nearest_available_font_file(f_name, b_flag, i_flag)
                                    font_record["status"] = "embedded" if font_record["isEmbedded"] else "negative_cached"
                                    font_record["source"] = "embedded" if font_record["isEmbedded"] else "negative_cache"
                                    font_record["failureReason"] = neg_ent.get('reason') or 'Unavailable in online font library'
                                    font_record["nearestFallback"] = fb_disp or 'Helvetica'
                                    font_record["nearestFallbackSource"] = fb_src or 'base14'
                                elif skip_download:
                                    font_record["status"] = "needs_download"
                                    font_record["source"] = "pending_download"
                                    m_key = f"{slug}|{1 if b_flag else 0}|{1 if i_flag else 0}"
                                    if m_key not in missing_map:
                                        missing_map[m_key] = {
                                            "fontName": f_name,
                                            "cleanFamily": font_record["cleanFamily"],
                                            "slug": slug,
                                            "isBold": b_flag,
                                            "isItalic": i_flag,
                                        }
                                else:
                                    dl_res = download_font_with_status(disp_fam or clean_family, b_flag, i_flag)
                                    dl_path = dl_res.get('path')
                                    if dl_path and os.path.exists(dl_path):
                                        fn_base = os.path.basename(dl_path)
                                        with _SERVABLE_FONT_LOCK:
                                            _SERVABLE_FONT_MAP[fn_base.lower()] = dl_path
                                        font_record["fontUrl"] = f"/fonts/{fn_base}"
                                        font_record["isEmbedded"] = True
                                        font_record["status"] = dl_res.get('status') or 'downloaded'
                                        font_record["source"] = "fonts_cache"
                                    else:
                                        fb_p, fb_disp, fb_src = find_nearest_available_font_file(f_name, b_flag, i_flag)
                                        font_record["status"] = "embedded" if font_record["isEmbedded"] else "failed"
                                        font_record["failureReason"] = dl_res.get('reason') or 'Not found in online font library'
                                        font_record["nearestFallback"] = fb_disp or 'Helvetica'
                                        font_record["nearestFallbackSource"] = fb_src or 'base14'

                            key = font_record["cleanFamily"].lower()
                            prev_rec = fonts_map.get(key)
                            if prev_rec is None or (font_record["fontUrl"] and not prev_rec.get("fontUrl")) or (font_record["isEmbedded"] and not prev_rec.get("isEmbedded")):
                                fonts_map[key] = font_record
                    except Exception as p_ex:
                        log_diagnostic_exception(f"Extracting fonts on page {p_idx}", "document-fonts", p_ex)

                doc.close()
                fonts_list = list(fonts_map.values())
                missing_list = list(missing_map.values())
                unavail_list = [x for x in fonts_list if x.get('status') in ('negative_cached', 'failed')]
                if unavail_list:
                    unavail_desc = ", ".join(f"{x.get('cleanFamily')} -> {x.get('nearestFallback') or 'fallback'}" for x in unavail_list[:5])
                    msg_u = f"Document font(s) unavailable locally/online: {unavail_desc}"
                    self.log_event('WARN', 'FONT_UNAVAILABLE', msg_u)
                    if verified_sid:
                        append_session_action(verified_sid, 'FONT_UNAVAILABLE', msg_u, page_index=0, source='server_fonts')
                summary = {
                    'total': len(fonts_list),
                    'cached': sum(1 for x in fonts_list if x.get('status') == 'cached'),
                    'system': sum(1 for x in fonts_list if x.get('status') == 'system'),
                    'needsDownload': len(missing_list),
                    'negativeCached': sum(1 for x in fonts_list if x.get('status') == 'negative_cached'),
                    'cacheDir': os.path.basename(get_writable_fonts_dir()),
                }
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'fonts': fonts_list,
                    'missingToDownload': missing_list,
                    'summary': summary,
                }).encode('utf-8'))
                return
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except Exception as e:
                log_server_exception("Handling /api/document-fonts", "do_POST", e, exc_info=True)
                self.log_event('ERROR', 'FONT_SCAN_FAILED', f"Failed scanning document fonts: {e}")
                if verified_sid:
                    append_session_action(verified_sid, 'FONT_SCAN_FAILED', f"Failed scanning document fonts: {e}", page_index=0, source='server_fonts')
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                except Exception:
                    pass
                return

        if self.path == '/api/fonts/download':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                font_name = str(payload.get('fontName') or payload.get('cleanFamily') or '').strip()
                clean_family_in = str(payload.get('cleanFamily') or '').strip()
                is_bold = bool(payload.get('isBold', False))
                is_italic = bool(payload.get('isItalic', False))
                disp_fam, slug, inf_b, inf_i, _ = _normalize_pdf_font_name(clean_family_in or font_name)
                req_family = disp_fam or clean_family_in or font_name

                # 1. Re-check cache & system fonts first (another worker/user may have just cached it)
                loc_path = find_local_font_file(req_family, is_bold, is_italic)
                if loc_path and os.path.exists(loc_path):
                    fn_base = os.path.basename(loc_path)
                    with _SERVABLE_FONT_LOCK:
                        _SERVABLE_FONT_MAP[fn_base.lower()] = loc_path
                    in_cache = _is_path_in_fonts_cache(loc_path)
                    resp_obj = {
                        'success': True,
                        'available': True,
                        'downloaded': False,
                        'status': 'cached' if in_cache else 'system',
                        'source': 'fonts_cache' if in_cache else 'system',
                        'fontName': font_name,
                        'cleanFamily': req_family,
                        'resolvedFamily': req_family,
                        'isTwin': False,
                        'fontFile': fn_base,
                        'fontUrl': f"/fonts/{fn_base}",
                        'reason': '',
                        'nearestFallback': None,
                        'nearestFallbackSource': None,
                    }
                else:
                    # 2. Download from online font library into persistent fonts_cache/
                    dl_res = download_font_with_status(req_family, is_bold, is_italic)
                    dl_path = dl_res.get('path')
                    if dl_path and os.path.exists(dl_path):
                        fn_base = os.path.basename(dl_path)
                        with _SERVABLE_FONT_LOCK:
                            _SERVABLE_FONT_MAP[fn_base.lower()] = dl_path
                        if dl_res.get('downloaded'):
                            dl_msg = f"Downloaded font '{req_family}' ({fn_base}) into fonts_cache"
                            self.log_event('INFO', 'FONT_DOWNLOAD', dl_msg)
                            if verified_sid:
                                append_session_action(verified_sid, 'FONT_DOWNLOAD', dl_msg, page_index=0, source='server_fonts')
                        resp_obj = {
                            'success': True,
                            'available': True,
                            'downloaded': bool(dl_res.get('downloaded', False)),
                            'status': dl_res.get('status') or 'downloaded',
                            'source': 'fonts_cache',
                            'fontName': font_name,
                            'cleanFamily': req_family,
                            'resolvedFamily': dl_res.get('resolvedFamily') or req_family,
                            'isTwin': bool(dl_res.get('isTwin', False)),
                            'fontFile': fn_base,
                            'fontUrl': f"/fonts/{fn_base}",
                            'reason': '',
                            'nearestFallback': None,
                            'nearestFallbackSource': None,
                        }
                    else:
                        # 3. Failed or negative-cached -> pick closest available font from fonts_cache/ or system apt fonts!
                        fb_p, fb_disp, fb_src = find_nearest_available_font_file(font_name or req_family, is_bold, is_italic)
                        fb_url = None
                        if fb_p and os.path.isfile(fb_p):
                            fb_fn = os.path.basename(fb_p)
                            with _SERVABLE_FONT_LOCK:
                                _SERVABLE_FONT_MAP[fb_fn.lower()] = fb_p
                            fb_url = f"/fonts/{fb_fn}"
                        fail_reason = dl_res.get('reason') or 'Not found in online font library'
                        fail_msg = f"Font '{req_family}' unavailable ({fail_reason}). Fallback: '{fb_disp or 'Helvetica'}' ({fb_src or 'base14'})"
                        self.log_event('WARN', 'FONT_UNAVAILABLE', fail_msg)
                        if verified_sid:
                            append_session_action(verified_sid, 'FONT_UNAVAILABLE', fail_msg, page_index=0, source='server_fonts')
                        resp_obj = {
                            'success': True,
                            'available': False,
                            'downloaded': False,
                            'status': dl_res.get('status') or 'failed',
                            'source': fb_src or 'base14',
                            'fontName': font_name,
                            'cleanFamily': req_family,
                            'resolvedFamily': req_family,
                            'isTwin': False,
                            'fontFile': None,
                            'fontUrl': None,
                            'reason': fail_reason,
                            'nearestFallback': fb_disp or 'Helvetica',
                            'nearestFallbackSource': fb_src or 'base14',
                            'fallbackFontUrl': fb_url,
                        }

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(resp_obj).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/fonts/download", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/check-font':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                font_req = payload.get('font', '')
                size_req = payload.get('size', 12)
                is_bold = bool(payload.get('isBold', False))
                is_italic = bool(payload.get('isItalic', False))
                res = handle_check_font(font_req, size_req, is_bold, is_italic)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/check-font", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/reorder-pages':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                session_id = verified_sid
                target_order = payload.get('order', [])

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    try:
                        pdf_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        pdf_bytes = None

                if not pdf_bytes or len(pdf_bytes) == 0:
                    raise ValueError("No PDF source document bytes provided.")

                password = payload.get('password', None)
                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    is_orig_enc = doc_has_encryption(doc)
                    orig_perms = doc.permissions
                    if is_orig_enc and password:
                        doc.authenticate(password)

                    total_pages = len(doc)
                    if (not isinstance(target_order, list)
                            or len(target_order) != total_pages
                            or set(target_order) != set(range(total_pages))):
                        self.send_response(400)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps({
                            'success': False,
                            'error': f'Invalid page order: expected a permutation of 0..{total_pages - 1}'
                        }).encode('utf-8'))
                        return

                    current_order = list(range(total_pages))
                    for target_idx, orig_page in enumerate(target_order):
                        curr_idx = current_order.index(orig_page)
                        if curr_idx != target_idx:
                            doc.move_page(curr_idx, target_idx)
                            p = current_order.pop(curr_idx)
                            current_order.insert(target_idx, p)

                    if is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True)
                finally:
                    doc.close()

                desc = f"Rearranged page order: {', '.join(str(p+1) for p in target_order)}"
                append_session_action(session_id, 'PAGE_REORDER', desc, source='server_pages')
                write_to_log_file(pdf_editor_logs, desc, level='INFO', action='PAGE_REORDER')

                out_b64 = base64.b64encode(out_bytes).decode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': True,
                    'updatedPdfBase64': out_b64,
                    'pageCount': total_pages
                }).encode('utf-8'))
                return
            except Exception as e:
                log_server_exception("Handling /api/reorder-pages", "do_POST", e, exc_info=True)
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/import-table/inspect':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('file_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                file_bytes = base64.b64decode(raw_b64)
                filename = str(payload.get('filename', '')).lower()

                if not file_bytes or len(file_bytes) == 0:
                    raise ValueError("The selected file is empty. Please select a valid spreadsheet or CSV file.")

                if filename.endswith(('.csv', '.tsv', '.txt')):
                    try:
                        text_sample = file_bytes[:8192].decode('utf-8-sig')
                    except UnicodeDecodeError:
                        try:
                            text_sample = file_bytes[:8192].decode('latin-1')
                        except Exception:
                            raise ValueError("Unable to read CSV text encoding. Please ensure the file is saved as UTF-8 or plain text.")

                    first_5_lines = text_sample.splitlines()[:5]
                    sample_block = "\n".join(first_5_lines)
                    counts = {
                        ',': sample_block.count(','),
                        '\t': sample_block.count('\t'),
                        ';': sample_block.count(';')
                    }
                    detected_delim = max(counts, key=counts.get) if any(counts.values()) else (',' if not filename.endswith('.tsv') else '\t')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'success': True,
                        'fileType': 'csv',
                        'sheetNames': ['Sheet1'],
                        'delimiter': detected_delim
                    }).encode('utf-8'))
                    return
                elif filename.endswith(('.xlsx', '.xlsm', '.xltx')):
                    import io
                    import zipfile
                    import openpyxl

                    # Validate ZIP PK magic bytes before calling openpyxl
                    if not file_bytes.startswith(b'PK\x03\x04'):
                        raise ValueError("The selected file is not a valid Excel (.xlsx) spreadsheet. Please ensure the file is a genuine Excel workbook (not a renamed CSV or non-Excel file).")

                    try:
                        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True)
                        sheet_names = list(wb.sheetnames)
                        wb.close()
                    except (zipfile.BadZipFile, openpyxl.utils.exceptions.InvalidFileException):
                        raise ValueError("The selected file is not a valid Excel (.xlsx) spreadsheet. Please ensure the file is a genuine Excel workbook.")
                    except Exception as ex_wb:
                        raise ValueError(f"Unable to read Excel workbook: {str(ex_wb)}")

                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'success': True,
                        'fileType': 'xlsx',
                        'sheetNames': sheet_names
                    }).encode('utf-8'))
                    return
                elif filename.endswith('.xls'):
                    raise ValueError("Legacy Excel (.xls) format is not supported directly. Please open and save the file as Excel Workbook (.xlsx) or CSV (.csv).")
                else:
                    ext_str = f" ({filename.split('.')[-1]})" if '.' in filename else ""
                    raise ValueError(f"Unsupported file format{ext_str}. Please select a valid Excel (.xlsx) spreadsheet or CSV (.csv) file.")
            except Exception as e:
                log_server_exception("Handling /api/import-table/inspect", "do_POST", e, exc_info=True)
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/import-table/extract':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('file_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                file_bytes = base64.b64decode(raw_b64)
                filename = str(payload.get('filename', '')).lower()
                target_sheet = payload.get('sheetName') or payload.get('targetSheet')

                if not file_bytes or len(file_bytes) == 0:
                    raise ValueError("The selected file is empty. Please select a valid spreadsheet or CSV file.")

                if filename.endswith(('.csv', '.tsv', '.txt')):
                    import csv
                    import io
                    try:
                        full_text = file_bytes.decode('utf-8-sig')
                    except UnicodeDecodeError:
                        try:
                            full_text = file_bytes.decode('latin-1')
                        except Exception:
                            raise ValueError("Unable to read CSV text encoding. Please ensure the file is saved as UTF-8 or plain text.")

                    delim = payload.get('delimiter')
                    if not delim:
                        first_5_lines = full_text.splitlines()[:5]
                        sample_block = "\n".join(first_5_lines)
                        counts = {',': sample_block.count(','), '\t': sample_block.count('\t'), ';': sample_block.count(';')}
                        delim = max(counts, key=counts.get) if any(counts.values()) else (',' if not filename.endswith('.tsv') else '\t')

                    reader = csv.reader(io.StringIO(full_text), delimiter=delim)
                    raw_rows = [r for r in reader if any(cell.strip() for cell in r)]
                    if not raw_rows:
                        raise ValueError("The selected CSV file contains no tabular records or rows.")

                    header_row = raw_rows[0]
                    body_rows = raw_rows[1:] if len(raw_rows) > 1 else raw_rows
                    num_cols = max(len(r) for r in raw_rows)

                    columns = []
                    for c_idx in range(num_cols):
                        hdr_text = header_row[c_idx] if (len(raw_rows) > 1 and c_idx < len(header_row)) else f"Col {c_idx + 1}"
                        columns.append({
                            'index': c_idx,
                            'width': 100,
                            'header': hdr_text
                        })

                    rows = []
                    for r_idx, r_data in enumerate(body_rows):
                        cells = []
                        for c_idx in range(num_cols):
                            val = r_data[c_idx] if c_idx < len(r_data) else ""
                            cells.append({
                                'colIndex': c_idx,
                                'text': val,
                                'runs': [{'text': val, 'color': '#000000'}] if val else [],
                                'fontSize': 10,
                                'align': 'left'
                            })
                        rows.append({'cells': cells})

                    append_session_action(verified_sid, 'TABLE_IMPORT', f"Imported CSV table ({len(rows)} rows x {num_cols} cols) from {os.path.basename(filename)}", page_index=0, source='server_table')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'success': True,
                        'sheetName': 'Sheet1',
                        'columns': columns,
                        'rows': rows,
                        'numRows': len(rows),
                        'numCols': num_cols
                    }).encode('utf-8'))
                    return

                elif filename.endswith(('.xlsx', '.xlsm', '.xltx')):
                    import io
                    import zipfile
                    import openpyxl

                    # Validate ZIP PK magic bytes before calling openpyxl
                    if not file_bytes.startswith(b'PK\x03\x04'):
                        raise ValueError("The selected file is not a valid Excel (.xlsx) spreadsheet. Please ensure the file is a genuine Excel workbook (not a renamed CSV or non-Excel file).")

                    try:
                        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=True)
                    except (zipfile.BadZipFile, openpyxl.utils.exceptions.InvalidFileException):
                        raise ValueError("The selected file is not a valid Excel (.xlsx) spreadsheet. Please ensure the file is a genuine Excel workbook.")
                    except Exception as ex_wb:
                        raise ValueError(f"Unable to read Excel workbook: {str(ex_wb)}")

                    try:
                        sheet_name = target_sheet if (target_sheet and target_sheet in wb.sheetnames) else wb.sheetnames[0]
                        ws = wb[sheet_name]

                        raw_grid = []
                        max_cols = 0
                        MAX_IMPORT_ROWS = 2000
                        MAX_IMPORT_COLS = 100
                        for r_i, row in enumerate(ws.iter_rows(max_row=MAX_IMPORT_ROWS, max_col=MAX_IMPORT_COLS)):
                            row_vals = []
                            row_has_content = False
                            for col_idx, cell in enumerate(row):
                                val = str(cell.value) if cell.value is not None else ""
                                if val.strip():
                                    row_has_content = True

                                is_bold = False
                                is_italic = False
                                hex_color = "#000000"

                                if cell.font:
                                    is_bold = bool(cell.font.bold)
                                    is_italic = bool(cell.font.italic)
                                    if cell.font.color:
                                        c = cell.font.color
                                        if getattr(c, 'rgb', None) and isinstance(c.rgb, str):
                                            rgb_str = c.rgb.upper()
                                            if len(rgb_str) == 8:
                                                hex_color = f"#{rgb_str[2:]}"
                                            elif len(rgb_str) == 6:
                                                hex_color = f"#{rgb_str}"

                                align = "left"
                                if cell.alignment and cell.alignment.horizontal:
                                    h_align = str(cell.alignment.horizontal).lower()
                                    if h_align in ('left', 'center', 'right'):
                                        align = h_align

                                row_vals.append({
                                    'colIndex': col_idx,
                                    'text': val,
                                    'isBold': is_bold,
                                    'isItalic': is_italic,
                                    'color': hex_color,
                                    'align': align
                                })
                            if row_has_content:
                                # Trim trailing empty cells on sparse rows
                                while row_vals and not row_vals[-1]['text'].strip():
                                    row_vals.pop()
                                raw_grid.append(row_vals)
                                if len(row_vals) > max_cols:
                                    max_cols = len(row_vals)
                    finally:
                        wb.close()

                    if not raw_grid:
                        raise ValueError(f"Sheet '{sheet_name}' contains no tabular records or rows.")

                    header_row = raw_grid[0]
                    body_rows = raw_grid[1:] if len(raw_grid) > 1 else raw_grid

                    columns = []
                    for c_idx in range(max_cols):
                        hdr_text = header_row[c_idx]['text'] if (len(raw_grid) > 1 and c_idx < len(header_row)) else f"Col {c_idx + 1}"
                        columns.append({
                            'index': c_idx,
                            'width': 100,
                            'header': hdr_text
                        })

                    rows = []
                    for r_idx, r_data in enumerate(body_rows):
                        cells = []
                        for c_idx in range(max_cols):
                            item = r_data[c_idx] if c_idx < len(r_data) else None
                            val = item['text'] if item else ""
                            is_b = item['isBold'] if item else False
                            is_i = item['isItalic'] if item else False
                            col_hex = item['color'] if item else "#000000"
                            align = item['align'] if item else "left"

                            runs = [{
                                'text': val,
                                'isBold': is_b,
                                'isItalic': is_i,
                                'color': col_hex
                            }] if val else []

                            cells.append({
                                'colIndex': c_idx,
                                'text': val,
                                'runs': runs,
                                'fontSize': 10,
                                'align': align
                            })
                        rows.append({'cells': cells})

                    append_session_action(verified_sid, 'TABLE_IMPORT', f"Imported Excel table '{sheet_name}' ({len(rows)} rows x {max_cols} cols) from {os.path.basename(filename)}", page_index=0, source='server_table')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'success': True,
                        'sheetName': sheet_name,
                        'columns': columns,
                        'rows': rows,
                        'numRows': len(rows),
                        'numCols': max_cols
                    }).encode('utf-8'))
                    return
                elif filename.endswith('.xls'):
                    raise ValueError("Legacy Excel (.xls) format is not supported directly. Please open and save the file as Excel Workbook (.xlsx) or CSV (.csv).")
                else:
                    ext_str = f" ({filename.split('.')[-1]})" if '.' in filename else ""
                    raise ValueError(f"Unsupported file format{ext_str}. Please select a valid Excel (.xlsx) spreadsheet or CSV (.csv) file.")
            except Exception as e:
                log_server_exception("Handling /api/import-table/extract", "do_POST", e, exc_info=True)
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/compress-probe':
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', None)
                breakdown = compress_pdf.probe_pdf_components(pdf_bytes, password=password)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': True, 'breakdown': breakdown}).encode('utf-8'))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode('utf-8'))
                return

        if self.path == '/api/compress':
            post_data = self.rfile.read(content_length)
            session_token = secrets.token_hex(16)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                raw_b64 = payload.get('pdf_base64', '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]

                pdf_bytes = base64.b64decode(raw_b64)
                target_size_bytes = payload.get('target_size_bytes', None)
                is_extreme = bool(payload.get('is_extreme', False))
                has_target = target_size_bytes is not None and float(target_size_bytes) > 0
                # Group 2 (Target Maximum File Size or Extreme Mode): reject Group 1 sliders completely
                if has_target or is_extreme:
                    quality_level = 25
                    sharpen_factor = 0.0
                    bg_factor = 1.0
                    color_mode = 'color'
                    scale_factor = 1.0
                else:
                    quality_level = int(payload.get('quality', 25))
                    sharpen_factor = float(payload.get('sharpen', 0.0))
                    bg_factor = float(payload.get('bg_factor', 1.0))
                    color_mode = payload.get('color_mode', 'color')
                    scale_factor = float(payload.get('scale', 1.0))
                password = payload.get('password', None)
                subset_fonts = bool(payload.get('subset_fonts', True))

                if has_target:
                    target_size_bytes = float(target_size_bytes)
                else:
                    target_size_bytes = None

                target_str = f"{float(target_size_bytes)/1024:.1f} KB" if target_size_bytes else "Auto"
                extreme_str = " | Extreme Mode: ON" if is_extreme else ""
                mode_tag = "GROUP 2 (Target/Extreme)" if (target_size_bytes or is_extreme) else f"GROUP 1 ({color_mode}, Q={quality_level}%, Scale={scale_factor*100:.0f}%)"
                self.log_event('INFO', 'TASK_COMPRESS', f"Compression started [Session: {session_token[:8]}] | Input: {len(pdf_bytes)/1024:.1f} KB | {mode_tag} | Target: {target_str}{extreme_str}")

                def server_log(msg):
                    self.log_event('INFO', 'COMPRESS', f"[{session_token[:8]}] {msg}")

                # Phase 4: Run heavy compression inside isolated subprocess with RLIMIT_AS when sandbox is active
                if job_sandbox is not None and job_sandbox.JOB_SANDBOX_ENABLED:
                    compressed_bytes, orig_kb, new_kb, reduction, achieved_within_target = job_sandbox.run_in_sandbox(
                        'compress_pdf',
                        'compress_pdf_bytes',
                        args=(pdf_bytes,),
                        kwargs={
                            'quality_level': quality_level,
                            'sharpen_factor': sharpen_factor,
                            'bg_factor': bg_factor,
                            'target_size_bytes': target_size_bytes,
                            'color_mode': color_mode,
                            'scale_factor': scale_factor,
                            'is_extreme': is_extreme,
                            'log_fn': None,
                            'password': password,
                            'subset_fonts': subset_fonts,
                        },
                    )
                else:
                    compressed_bytes, orig_kb, new_kb, reduction, achieved_within_target = compress_pdf.compress_pdf_bytes(
                        pdf_bytes,
                        quality_level=quality_level,
                        sharpen_factor=sharpen_factor,
                        bg_factor=bg_factor,
                        target_size_bytes=target_size_bytes,
                        color_mode=color_mode,
                        scale_factor=scale_factor,
                        is_extreme=is_extreme,
                        log_fn=server_log,
                        password=password,
                        subset_fonts=subset_fonts,
                    )

                resp_b64 = base64.b64encode(compressed_bytes).decode('utf-8')
                sign_str = f"-{reduction:.1f}%" if reduction >= 0 else f"+{abs(reduction):.1f}%"
                if target_size_bytes and achieved_within_target:
                    user_msg = f"Target achieved: {new_kb:.1f} KB ({sign_str})"
                else:
                    user_msg = f"Optimized to {new_kb:.1f} KB ({sign_str})"

                response_data = {
                    'success': True,
                    'orig_size_kb': round(orig_kb, 2),
                    'new_size_kb': round(new_kb, 2),
                    'reduction_percent': round(reduction, 1),
                    'achieved_within_target': achieved_within_target,
                    'user_message': user_msg,
                    'compressed_pdf_base64': 'data:application/pdf;base64,' + resp_b64
                }

                self.log_event('SUCCESS', 'TASK_COMPRESS', f"Compression finished [Session: {session_token[:8]}] | {orig_kb:.1f} KB -> {new_kb:.1f} KB ({sign_str}) | {user_msg}")
                append_session_action(verified_sid, 'CONVERT_COMPRESS', f"Compressed PDF {orig_kb:.1f} KB -> {new_kb:.1f} KB ({sign_str}) | {mode_tag}", page_index=0, source='server_compress')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(response_data).encode('utf-8'))
                return

            except Exception as e:
                if job_sandbox is not None and isinstance(e, job_sandbox.SandboxJobError):
                    self.log_event('WARNING', e.code, f"Sandboxed compression aborted [Session: {session_token[:8]}]: {e}")
                    self.send_response(e.http_status)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': False, 'code': e.code, 'error': str(e)}).encode('utf-8'))
                    return
                err_msg = str(e)
                tb_str = traceback.format_exc()
                self.log_event('ERROR', 'TASK_COMPRESS_FAILED', f"Exception during compression [Session: {session_token[:8]}]: {err_msg}\n{tb_str}")
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': err_msg}).encode('utf-8'))
                return

        self.send_error(404, "Endpoint not found")


class ThreadedPDFServer(http.server.ThreadingHTTPServer):
    """
    Multi-threaded HTTP server supporting high concurrency on localhost and local LAN.
    Each connection is handled in an independent worker thread with a large TCP listen backlog.
    """
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def cleanup_zombie_chrome_processes():
    """No-op safety stub (never kills unrelated host browser/driver processes)."""
    return


def cleanup_temp_directories():
    """Purge any stale temporary session directories and legacy PDF recovery dumps (preserving fonts/ and .session_secret)."""
    try:
        if os.path.exists(TEMP_BASE_DIR):
            for item in os.listdir(TEMP_BASE_DIR):
                if item in ('fonts', '.session_secret'):
                    continue
                item_path = os.path.join(TEMP_BASE_DIR, item)
                try:
                    if os.path.isdir(item_path):
                        shutil.rmtree(item_path, ignore_errors=True)
                    else:
                        os.remove(item_path)
                except Exception as e:
                    log_diagnostic_exception(f"Removing item {item_path}", "cleanup_temp_directories", e)
        # Purge any legacy unencrypted PDF recovery JSON dumps on startup (privacy hardening)
        if os.path.exists(RECOVERY_BASE_DIR):
            for fn in os.listdir(RECOVERY_BASE_DIR):
                if fn.endswith('.json') and not fn.endswith('_audit.json'):
                    fp = os.path.join(RECOVERY_BASE_DIR, fn)
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
    except Exception as e:
        log_diagnostic_exception("Sweeping temp directory", "cleanup_temp_directories", e)


def start_temp_sweeper(interval_seconds=60, max_age_seconds=600):
    """
    Background daemon thread that continuously sweeps stale sess_* folders in temp_compression
    (never deleting the fonts/ fallback cache).
    """
    def sweeper():
        while True:
            time.sleep(interval_seconds)
            try:
                if os.path.exists(TEMP_BASE_DIR):
                    now_ts = time.time()
                    for item in os.listdir(TEMP_BASE_DIR):
                        if item == 'fonts' or not item.startswith('sess_'):
                            continue
                        item_path = os.path.join(TEMP_BASE_DIR, item)
                        try:
                            if os.path.isdir(item_path):
                                mtime = os.path.getmtime(item_path)
                                if (now_ts - mtime) > max_age_seconds:
                                    shutil.rmtree(item_path, ignore_errors=True)
                        except Exception as e:
                            log_diagnostic_exception(f"Purging expired session folder {item_path}", "start_temp_sweeper", e)
            except Exception as e:
                log_diagnostic_exception("Sweeper iteration tick", "start_temp_sweeper", e)

    sweeper_thread = threading.Thread(target=sweeper, daemon=True, name="TempSweeperDaemon")
    sweeper_thread.start()


def run_server():
    # Clean up any leftover background test processes and stale temp folders before starting
    cleanup_zombie_chrome_processes()
    cleanup_temp_directories()
    start_temp_sweeper(interval_seconds=30, max_age_seconds=60)
    start_session_eviction_daemon(interval_seconds=15, eviction_timeout_seconds=1800)
    if streaming_store is not None:
        streaming_store.start_janitor_daemon(interval_seconds=300)

    os.chdir(SCRIPT_DIR)
    handler = CustomHTTPRequestHandler

    # Bind to an open port starting from DEFAULT_PORT using ThreadedPDFServer
    host = DEFAULT_HOST
    port = DEFAULT_PORT
    httpd = None

    for p in range(port, port + 20):
        try:
            httpd = ThreadedPDFServer((host, p), handler)
            port = p
            break
        except OSError:
            continue

    if not httpd:
        print(f"Error: Could not bind to any port in range {port}-{port+20} on host '{host}'")
        sys.exit(1)

    scheme = 'https' if os.environ.get('PDFEDITOR_TLS', '').strip() == '1' else 'http'
    url = f"{scheme}://{host}:{port}"
    write_to_log_file(server_logs, f"PDF Master Editor Pro server started at {url} (PID={os.getpid()}, logs={LOGS_BASE_DIR})", level="INFO", action="SERVER_START")
    print("==================================================")
    print(f" PDF Master Editor Pro (Multi-Threaded) running at: {url}")
    print(f" Audit Logs Directory: {LOGS_BASE_DIR}")
    print(f" Recovery Cache Directory: {RECOVERY_BASE_DIR}")
    print(" Press Ctrl+C in terminal to stop the server.")
    print("==================================================")

    # Open default browser unless --no-browser flag is passed
    if '--no-browser' not in sys.argv:
        webbrowser.open(url)

    setup_posix_signal_handlers(httpd)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        # Fallback for platforms with non-standard signal dispatch
        sys.exit(0)


if __name__ == '__main__':
    run_server()
