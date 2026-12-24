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

RECOVERY_BASE_DIR = os.environ.get('PDFEDITOR_RECOVERY_DIR') or ('/tmp/pdf_editor_recovery' if os.name != 'nt' else os.path.join(tempfile.gettempdir(), 'pdf_editor_recovery'))

try:
    os.makedirs(RECOVERY_BASE_DIR, exist_ok=True)
except Exception as e:
    sys.stderr.write(f"[WARN] Unable to pre-create RECOVERY_BASE_DIR ({RECOVERY_BASE_DIR}): {e}\n")

# Dedicated Component-Level Universal Daily Rolling Log Path Resolver
def get_daily_log_path(module_prefix: str, dt=None) -> str:
    """Enforces universal daily rolling log filename structure"""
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
_SERVABLE_FONT_MAP = {}
_SERVABLE_FONT_LOCK = threading.Lock()
_FONT_CACHE_INDEX = None
_FONT_CACHE_LOCK = threading.Lock()
_FONT_DOWNLOAD_LOCK = threading.Lock()

# Allowed static public assets served by HTTP GET (explicit allowlist preventing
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

LOG_FILE_LOCK = threading.Lock()

def write_to_log_file(filepath, message, level="INFO", action="", dt=None):
    ts = format_log_timestamp(dt)
    prefix = f"[{level}] [{action}]" if action else f"[{level}]"
    log_entry = f"{ts} :: {prefix} {message}"
    actual_path = str(filepath)
    if not actual_path.endswith('.txt'):
        actual_path += '.txt'
    with LOG_FILE_LOCK:
        try:
            parent = os.path.dirname(actual_path)
            os.makedirs(parent, exist_ok=True)
            with open(actual_path, 'a', encoding='utf-8') as f:
                f.write(log_entry.rstrip('\r\n') + '\n')
        except Exception:
            try:
                fallback = os.path.join(SCRIPT_DIR, 'logs', os.path.basename(actual_path))
                with open(fallback, 'a', encoding='utf-8') as f:
                    f.write(log_entry.rstrip('\r\n') + '\n')
            except Exception:
                pass

def log_server_exception(action_context: str, function_name: str, exc: Exception, exc_info: bool = False):
    """Structured server exception logging. Writes to server_logs with DD_MM_YYYY_HH_mm_SSSSS """
    tb_str = traceback.format_exc() if exc_info else ""
    msg = f"[FUNC: {function_name}] Task: {action_context} | Error: {type(exc).__name__}: {str(exc)}"
    if tb_str and "NoneType: None" not in tb_str:
        msg += f"\nTraceback:\n{tb_str}"
    write_to_log_file(server_logs, msg, level="EXCEPTION", action="ERROR_CAPTURE")

def log_diagnostic_exception(action_context: str, function_name: str, exc: Exception):
    """Structured diagnostic logging for non-fatal recovered exceptions."""
    log_server_exception(action_context, function_name, exc, exc_info=False)


# ENTERPRISE TELEMETRY, SESSION STATE, ANTI-BOT, CONCURRENCY & RATE LIMITING
def _load_or_create_shared_session_secret() -> str:
    """Loads shared HMAC signing secret across multi-worker processes."""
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

# Heavy CPU/RAM job concurrency guard (protects 50 concurrent LAN users from OCR/Compress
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
}

# Sliding-window per-IP rate limiter (mitigates DoS / brute-force while remaining smooth for
RATE_LIMIT_LOCK = threading.Lock()
_RATE_GENERAL_HITS = {}
_RATE_HEAVY_HITS = {}
_RATE_INIT_HITS = {}
_RATE_LAST_PRUNE = 0.0
RATE_LIMIT_GENERAL_PER_MIN = int(os.environ.get('PDFEDITOR_RATE_LIMIT_PER_MIN', 360))
RATE_LIMIT_HEAVY_PER_MIN = int(os.environ.get('PDFEDITOR_HEAVY_RATE_LIMIT_PER_MIN', 45))
RATE_LIMIT_INIT_PER_MIN = int(os.environ.get('PDFEDITOR_INIT_RATE_LIMIT_PER_MIN', 60))


def check_rate_limit(client_ip: str, is_heavy: bool = False, is_init: bool = False) -> tuple:
    """Thread-safe sliding 60-second rate limiter per client IP."""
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
            dq = store.get(ip_key)
            if dq is None:
                dq = collections.deque()
                store[ip_key] = dq
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit:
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

# Known Tor exit subnets / test IP ranges (ISO/Enterprise Network Guard)
KNOWN_TOR_EXIT_SUBNETS = [
    ipaddress.ip_network('185.220.100.0/22'),  # 185.220.100.0 - 185.220.103.255
    ipaddress.ip_network('176.10.99.0/24'),
    ipaddress.ip_network('171.25.193.0/24'),
    ipaddress.ip_network('199.249.230.0/24'),
    ipaddress.ip_network('204.8.156.0/24'),
    ipaddress.ip_network('192.42.116.0/24'),
]


class AntiBotShield:
    """Server-Side Python Middleware Anti-Bot & Tor Interceptor Shield."""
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
        """Inspects incoming HTTP request handler."""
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

    # 2. Detect Browser & major version (order matters: Edge/Samsung/Opera/Firefox before Chrome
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

    # 3. Captured User Name (explicit client display name -> header -> local OS user on loopback ->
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
    """Verifies cryptographic signature against client IP. Returns session_id if valid, else None."""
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
        return session_id
    return None


def ensure_session_metadata(session_id: str, client_ip: str = 'unknown', user_agent: str = '') -> dict:
    """Ensures a lightweight, metadata-only session registry entry exists for a"""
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
                'history': [{
                    'id': str(uuid.uuid4()),
                    'timestamp': format_log_timestamp(),
                    'action': 'SESSION_INITIALIZED',
                    'pageIndex': 0,
                    'details': f"Session active for client IP {client_ip}",
                    'source': 'server_core'
                }]
            }
            SESSION_REGISTRY[session_id] = sess
        else:
            sess['last_heartbeat'] = now
        return sess


def dump_session_recovery_cache(session_id: str, session_data: dict, reason: str = "grace_eviction") -> str:
    """Privacy-hardened audit metadata dump (ZERO PDF bytes ever written to disk)."""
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
    """Append one compact JSONL audit event so all 4 workers share a unified session ledger."""
    if not session_id or str(session_id).lower() == 'default' or not item:
        return
    try:
        os.makedirs(RECOVERY_BASE_DIR, exist_ok=True)
        path = _session_events_jsonl_path(session_id)
        line = json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n'
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line)
        if hasattr(os, 'chmod'):
            try:
                os.chmod(path, 0o600)
            except Exception:
                pass
    except Exception:
        pass


def get_merged_session_history(session_id: str, sess: dict = None) -> tuple:
    """Merge disk-backed cross-worker JSONL audit events with in-memory session events so any"""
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
                for raw_line in f:
                    raw_line = raw_line.strip()
                    if not raw_line:
                        continue
                    try:
                        _absorb(json.loads(raw_line))
                    except Exception:
                        continue
        except Exception:
            pass

    if sess:
        with SESSION_LOCK:
            mem_user = str(sess.get('user_name') or '').strip()
            if mem_user and mem_user != 'User':
                resolved_user = mem_user
            for ev in list(sess.get('history', [])):
                _absorb(ev)

    ordered.sort(key=lambda e: (float(e.get('_ts', 0.0) or 0.0), str(e.get('timestamp', ''))))
    if len(ordered) > 1000:
        ordered = ordered[-1000:]
    clean_out = []
    for ev in ordered:
        cp = dict(ev)
        cp.pop('_ts', None)
        clean_out.append(cp)
    return clean_out, (resolved_user or 'User')


def append_session_action(session_id: str, action: str, details: str, page_index: int = 0, source: str = "client_dispatch", user_name: str = None):
    """Appends an immutable, chronological action history entry into the verified session ledger"""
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
    """Server-Side Grace Eviction Daemon (Stateless Privacy Mode)."""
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
    """POSIX Signal Handlers & Clean Shutdown Propagation Loops (Ubuntu Optimization)."""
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
    """Normalizes highlight and comment colors to two-stops-lighter neon colors across"""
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
    """Destructively flattens redactions directly into the PDF content stream."""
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
            # Permanently remove any overlapping interactive links, form widgets, or annotations under the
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
        img_mode = getattr(pymupdf, 'PDF_REDACT_IMAGE_PIXELS', pymupdf.PDF_REDACT_IMAGE_NONE)
        gfx_mode = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_COVERED', None)
        for page in doc:
            if gfx_mode is not None:
                page.apply_redactions(images=img_mode, graphics=gfx_mode)
            else:
                page.apply_redactions(images=img_mode)

    return redact_count


def build_iso_tounicode_cmap(doc):
    """Constructs a standard ISO 32000-1 compliant 1-byte /ToUnicode CMap stream"""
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
    """Guarantees that page has a dedicated, indirect /Resources dictionary."""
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


def configure_highlight_annot_appearance(doc, hl, stroke_rgb, annot_nm=None):
    """Ensures native PDF Highlight annotations comply with ISO 32000-1 translucency:"""
    if not hl:
        return
    try:
        doc.xref_set_key(hl.xref, "C", f"[{stroke_rgb[0]:.4f} {stroke_rgb[1]:.4f} {stroke_rgb[2]:.4f}]")
        doc.xref_set_key(hl.xref, "F", "4")
        doc.xref_set_key(hl.xref, "CA", "0.25")
        doc.xref_set_key(hl.xref, "ca", "0.25")
        doc.xref_set_key(hl.xref, "BM", "/Multiply")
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
                        "/H << /BM /Multiply /ca 0.25 /CA 0.25 /AIS false >>",
                        ap_obj
                    )
                    doc.update_object(ap_xref, new_ap_obj)
    except Exception as ex_cfg:
        log_diagnostic_exception("Configuring highlight annot appearance", "configure_highlight_annot_appearance", ex_cfg)


def ensure_iso_tounicode_font(doc, page, font_name="F1"):
    """Ensures page /Resources has /Font << /F1 <xref> 0 R >> with an embedded /ToUnicode CMap."""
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
    """ISO 32000-1 Extended Graphic State (/ExtGState) for Transparency."""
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
    """Injects editable ISO 32000-1 text streams with /ToUnicode CMap mapping"""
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
    """Creates or retrieves the standard Base14 typography dictionary (/DR)"""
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
    """Validates that an extracted font binary contains the minimum required OpenType/TrueType"""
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


def extract_page_text_spans(doc, page, page_idx):
    """Extracts structured layout data (blocks, lines, spans) and embedded fonts for a page."""
    text_dict = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)
    spans_list = []
    lines_list = []
    blocks_list = []

    # Detect invisible OCR text spans (render_mode == 3) via get_texttrace() so Edit Text knows
    hidden_ocr_rects = []
    try:
        for tr in page.get_texttrace():
            if tr.get("type") == 3 and tr.get("bbox"):
                hidden_ocr_rects.append(pymupdf.Rect(tr["bbox"]))
    except Exception:
        hidden_ocr_rects = []
    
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
                text_content = span.get("text", "").replace("\u00a0", " ").replace("\u00ad", "-")
                if not text_content:
                    continue
                line_text_parts.append(text_content)
                s_col = span.get("color", 0)
                r_val = (s_col >> 16) & 0xFF
                g_val = (s_col >> 8) & 0xFF
                b_val = s_col & 0xFF
                hex_col = f"#{r_val:02x}{g_val:02x}{b_val:02x}"
                
                font_str = span.get("font", "Helvetica")
                font_lower = font_str.lower()
                flags = span.get("flags", 0)

                # Check bitmask and name tokens for exact numeric font weight (100 - 900)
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
                elif bool(flags & (1 << 4)):
                    font_weight = 700

                is_bold = font_weight >= 600
                # PyMuPDF span flags: 1<<0=superscript, 1<<1=italic, 1<<2=serifed, 1<<3=monospaced, 1<<4=bold
                is_italic = bool(flags & (1 << 1)) or ('italic' in font_lower or 'oblique' in font_lower)
                font_style = 'italic' if is_italic else 'normal'
                is_serif = bool(flags & (1 << 2)) or ('times' in font_lower or 'serif' in font_lower or 'georgia' in font_lower or 'cambria' in font_lower or 'garamond' in font_lower)
                is_mono = bool(flags & (1 << 3)) or ('courier' in font_lower or 'mono' in font_lower or 'consola' in font_lower)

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
                        sr_area = max(0.01, sr.width * sr.height)
                        for hr in hidden_ocr_rects:
                            inter = sr & hr
                            if not inter.is_empty and (inter.width * inter.height) / sr_area >= 0.35:
                                is_ocr_hidden = True
                                break
                    except Exception:
                        is_ocr_hidden = False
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
                    "textDecoration": "none"
                }
                spans_list.append(span_record)
                line_spans.append(span_record)

            if line_spans:
                # Concatenate spans cleanly without injecting artificial spaces when spans already include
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
    seen_xrefs = set()
    try:
        page_fonts = doc.get_page_fonts(page_idx)
        for f_entry in page_fonts:
            f_xref = f_entry[0]
            if f_xref in seen_xrefs:
                continue
            seen_xrefs.add(f_xref)
            try:
                base_name, ext, f_type, buf = doc.extract_font(f_xref)
                clean_name = base_name.split("+")[-1].strip() if base_name else f_entry[3]
                if buf and len(buf) > 0 and is_valid_web_font(buf):
                    b64_buf = base64.b64encode(buf).decode("utf-8")
                    data_uri = f"data:font/{ext or 'ttf'};base64,{b64_buf}"
                    fonts_list.append({
                        "xref": f_xref,
                        "fontName": base_name or f_entry[3],
                        "cleanFontFamily": clean_name,
                        "ext": ext or "ttf",
                        "fontType": f_type,
                        "dataUri": data_uri,
                        "isEmbedded": True
                    })
                else:
                    fonts_list.append({
                        "xref": f_xref,
                        "fontName": f_entry[3],
                        "cleanFontFamily": clean_name if (base_name and clean_name) else f_entry[3],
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
    """Maps font family and formatting flags (isBold, isItalic) to a valid PostScript standard"""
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
    """Returns a guaranteed writable persistent fonts_cache directory for downloading and caching"""
    candidates = [
        os.environ.get('PDFEDITOR_FONTS_CACHE_DIR'),
        os.environ.get('PDFEDITOR_FONTS_DIR'),
        os.path.join(SCRIPT_DIR, 'fonts_cache'),
        os.path.join(TEMP_BASE_DIR, 'fonts_cache'),
        os.path.join(SCRIPT_DIR, 'fonts'),
        os.path.join(tempfile.gettempdir(), 'pdf_editor_fonts_cache'),
        '/tmp/pdf_editor_fonts_cache',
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
    fallback = os.path.join(tempfile.gettempdir(), 'pdf_editor_fonts_cache')
    try:
        os.makedirs(fallback, exist_ok=True)
    except Exception:
        pass
    return fallback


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
    """Cleans a raw PDF font descriptor (e.g. 'ABCDEE+OpenSans-BoldItalic', 'TimesNewRomanPSMT')"""
    raw = str(raw_font_name or '').strip()
    first = raw.split(',')[0].strip('\'" ')
    if first.lower().startswith('pdf-font-'):
        first = first[9:]
    clean = first.split('+')[-1].strip()
    low_full = clean.lower()

    inf_bold = any(tok in low_full for tok in ('bold', 'semibold', 'demibold', 'extrabold', 'black', 'heavy'))
    inf_italic = any(tok in low_full for tok in ('italic', 'oblique'))

    # Strip trailing PostScript / style suffixes cleanly
    fam = clean
    fam = re.sub(r'[-_,]?(BoldItalic|BoldOblique|SemiBoldItalic|ExtraBoldItalic|MediumItalic|LightItalic|Regular|Bold|Italic|Oblique|SemiBold|DemiBold|ExtraBold|Medium|Light|Thin|Black|Heavy|Roman|Book)\b', '', fam, flags=re.IGNORECASE)
    fam = re.sub(r'(PSMT|PS|MT|Std|Pro)$', '', fam)
    fam = fam.replace('-', ' ').replace('_', ' ').replace(',', ' ')
    # Split CamelCase & letter-to-digit boundaries: OpenSans -> Open Sans, Exo2 -> Exo 2, SourceSans3
    fam = re.sub(r'([a-z])([A-Z])', r'\1 \2', fam)
    fam = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', fam)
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
    """Finds the closest ACTUALLY AVAILABLE TrueType/OpenType font across fonts_cache/ and"""
    disp_fam, slug, inf_b, inf_i, _ = _normalize_pdf_font_name(font_name_in)
    b = bool(is_bold)
    it = bool(is_italic)
    f_class = _font_class_from_name(font_name_in)

    # Ordered family preference list: exact metric twin first, then closest class peers in cache /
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
    """Builds and caches a fast filename-indexed list of local/system TrueType/OpenType font files."""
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
            os.path.join(tempfile.gettempdir(), 'pdf_editor_fonts_cache'),
            os.path.join(tempfile.gettempdir(), 'pdf_editor_fonts'),
            '/tmp/pdf_editor_fonts_cache',
            '/tmp/pdf_editor_fonts',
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
    """Searches cached local project fonts/ and system font directories by font basename stem"""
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
        # LaTeX / TeX / Academic Computer Modern & Math symbol fonts (Ubuntu fonts-cmu, fonts-lmodern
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
        # Hindi / Devanagari font families (Ubuntu fonts-noto-core / fonts-lohit-deva + Windows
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
        # Reject short generic PDF subset names (e.g. 'f1', 'tt0', 'c0', 't1') to prevent hijacking
        if len(clean_fam) < 3 or re.fullmatch(r'[a-z]{1,2}\d+', clean_fam):
            return None
        target_patterns = [clean_fam[:12]]

    entries = _build_local_font_index()
    best_fallback = None
    best_fallback_score = -1

    # Pass 1: Strict exact Bold + Italic match across primary & alias patterns (lazily inspects font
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
    if is_italic:
        return None
    return best_fallback


def download_font_with_status(family_name: str, is_bold: bool = False, is_italic: bool = False, target_dir: str = None) -> dict:
    """Safely downloads TrueType/OpenType font binary from Google Fonts CSS2 API (exact family,"""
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

        # Fast hit if this exact file (or twin) is already sitting in fonts_cache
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

        # Query Google Fonts CSS2 API (exact weight/italic first, then base family fallback for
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
    """Backwards-compatible wrapper returning the cached/downloaded font path or None."""
    try:
        res = download_font_with_status(family_name, is_bold, is_italic, target_dir=target_dir)
        return res.get('path')
    except Exception as ex_top:
        log_diagnostic_exception("download_font_silently top-level error", "download_font_silently", ex_top)
        return None


def get_nearest_font(font_name_in: str, size_in, is_bold: bool = False, is_italic: bool = False) -> dict:
    """Resolves the closest ACTUALLY AVAILABLE substitute font across fonts_cache/ and"""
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
    """API handler for /api/check-font:"""
    disp_fam, slug, inf_b, inf_i, _ = _normalize_pdf_font_name(font_req)
    raw_name = str(font_req or 'helv').strip()
    clean_name = raw_name.split(',')[0].strip('\'" ').split('+')[-1]
    clean_family = disp_fam or clean_name

    # Respect explicit boolean is_bold / is_italic flags strictly (never re-force bold from font name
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
    """Resolves the font for inserting text:"""
    raw_name = str(font_name_in or 'helv').strip()
    first_token = raw_name.split(',')[0].strip('\'" ')
    if first_token.lower().startswith('pdf-font-'):
        first_token = first_token[9:]
    clean_name = first_token.split('+')[-1]

    # Respect explicit boolean is_bold / is_italic flags strictly (never re-force bold from font name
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
                # set_simple=False embeds as CID/Identity-H font preserving full Unicode (€, ₹, —, “”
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
    """Safely parses color values from frontend or PyMuPDF (int RGB, hex #RRGGBB, #RGB, rgb(...)"""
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
    """Surgically updates text spans on document pages using PyMuPDF:"""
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
                    if _dr.get('color') is None:
                        continue
                    if _rc.width >= 18 and _rc.height >= 10:
                        # Collect stroked rectangle edges as horizontal & vertical grid lines (handles outer table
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
                # If page has wide right margin (>650pt) and comment-gutter text/box on far right, cap effective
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
                # Prefer the lower quartile left margin (typical body paragraph margin, ignoring centered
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

        # Identify invisible OCR text regions (render_mode == 3) on this page once before applying
        page_hidden_ocr_rects = []
        try:
            for tr in page.get_texttrace():
                if tr.get("type") == 3 and tr.get("bbox"):
                    page_hidden_ocr_rects.append(pymupdf.Rect(tr["bbox"]))
        except Exception:
            page_hidden_ocr_rects = []

        def _sample_true_doc_bg_rgb(target_rect):
            """Samples clean non-ink perimeter pixels right around target_rect on a 144 DPI render and returns median (r,g,b) in [0..1]."""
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
                    return (1.0, 1.0, 1.0)
                pix = page.get_pixmap(clip=clip, dpi=144, alpha=False)
                pw_i, ph_i = pix.width, pix.height
                if pw_i < 3 or ph_i < 3:
                    return (1.0, 1.0, 1.0)
                # Collect pixels along outer 2px border ring of the clipped patch (immediately outside text
                ring_pixels = []
                ring_d = max(1, min(3, min(pw_i, ph_i) // 5))
                for yy in range(ph_i):
                    for xx in range(pw_i):
                        if yy < ring_d or yy >= ph_i - ring_d or xx < ring_d or xx >= pw_i - ring_d:
                            r_p, g_p, b_p = pix.pixel(xx, yy)[:3]
                            luma = 0.299 * r_p + 0.587 * g_p + 0.114 * b_p
                            ring_pixels.append((luma, r_p, g_p, b_p))
                if not ring_pixels:
                    return (1.0, 1.0, 1.0)
                # Exclude darkest 40% (text ink / table rules) and take median of clean paper/background pixels
                ring_pixels.sort(key=lambda t: t[0])
                clean = ring_pixels[int(len(ring_pixels) * 0.40):]
                if not clean:
                    clean = ring_pixels
                rs = sorted(p[1] for p in clean)
                gs = sorted(p[2] for p in clean)
                bs = sorted(p[3] for p in clean)
                mid = len(clean) // 2
                return (rs[mid] / 255.0, gs[mid] / 255.0, bs[mid] / 255.0)
            except Exception:
                return (1.0, 1.0, 1.0)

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

            # Determine if this edit targets invisible OCR text sitting on a scanned raster photo
            is_ocr_hidden = bool(u.get('isOcrHidden', False))
            if not is_ocr_hidden and page_hidden_ocr_rects:
                try:
                    probe_r = pymupdf.Rect(float(orig_bbox[0]), float(orig_bbox[1]), float(orig_bbox[2]), float(orig_bbox[3]))
                    probe_area = max(0.01, probe_r.width * probe_r.height)
                    for hr in page_hidden_ocr_rects:
                        inter = probe_r & hr
                        if not inter.is_empty and (inter.width * inter.height) / probe_area >= 0.30:
                            is_ocr_hidden = True
                            break
                except Exception:
                    pass

            if is_ocr_hidden:
                # For scanned OCR words over a photo, pad slightly so underlying printed pixels are cleanly masked
                pad_y = max(0.8, min(2.0, span_h * 0.10))
                pad_x = 1.1
                r = pymupdf.Rect(
                    max(page.rect.x0, float(orig_bbox[0]) - pad_x),
                    max(page.rect.y0, float(orig_bbox[1]) - pad_y),
                    min(page.rect.x1, float(orig_bbox[2]) + pad_x),
                    min(page.rect.y1, float(orig_bbox[3]) + pad_y),
                )
                bg_rgb = _sample_true_doc_bg_rgb(r)
                page.add_redact_annot(r, fill=bg_rgb)
            else:
                if is_block:
                    safe_y0 = float(orig_bbox[1]) + 1.0
                    safe_y1 = float(orig_bbox[3]) - 1.0
                else:
                    # Tight vertical inset to remove all characters of target span/word without touching adjacent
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

                # Only expand slightly for whole-block edits; NEVER expand single-word/span edits into unrelated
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
            enclosing_cell = None
            for _cr in page_cell_rects:
                if _cr.x0 - 3.0 <= r.x0 and _cr.x1 + 3.0 >= r.x1 and _cr.y0 - 3.0 <= r.y0 and _cr.y1 + 3.0 >= r.y1:
                    if enclosing_cell is None or (_cr.width * _cr.height) < (enclosing_cell.width * enclosing_cell.height):
                        enclosing_cell = _cr

            if enclosing_cell is not None:
                wrap_left_x = max(float(enclosing_cell.x0) + 2.5, float(page.rect.x0) + 12.0)
                wrap_right_x = min(float(enclosing_cell.x1) - 2.5, float(page.rect.x1) - 12.0)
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

            left_margin = wrap_left_x
            max_page_x = wrap_right_x
            max_wrap_x = wrap_right_x

            # Same-line right-hand sibling auto-flow guard:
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
                            # Redact absorbed right siblings cleanly (text only, zero background/image touch!)
                            for _sp, _ in _absorbed:
                                _sb = _sp["bbox"]
                                _sh = max(4.0, float(_sb[3]) - float(_sb[1]))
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

                # Never pass an embedded/subsetted CID font name without a genuine TTF fontfile
                base14_safe = {'helv', 'hebo', 'heit', 'hebi', 'tiro', 'tibo', 'tiit', 'tibi', 'cour', 'cobo', 'coit', 'cobi', 'Helvetica', 'Helvetica-Bold', 'Helvetica-Oblique', 'Helvetica-BoldOblique'}
                if not (f_path and os.path.exists(f_path)) and (fn not in base14_safe):
                    fb_p, _, _ = find_nearest_available_font_file(fn, is_b, is_i)
                    if fb_p and os.path.exists(fb_p):
                        f_path = fb_p
                    else:
                        fn = 'hebi' if (is_b and is_i) else ('hebo' if is_b else ('heit' if is_i else 'helv'))

                # If italic is requested and the chosen TrueType font lacks an italic flag, apply synthetic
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

            # If wrapped edited text genuinely grew onto extra lines (or enlarged significantly in font size),
            col_meta = _detect_page_columns_and_margins(page, orig_bbox)
            edit_active_col = col_meta.get('active_col') if col_meta.get('is_multi_column') else None
            edit_top_m = float(col_meta.get('top_margin', 42.0))
            edit_bot_m = float(col_meta.get('bottom_margin', 42.0))

            if planned_draws and enclosing_cell is None:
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
                    # Check line-level text and non-full-page embedded images/diagrams below (scoped to active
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
                    # Hybrid Option 2 (Backspace/Delete shrinking multi-line paragraph): pull content below up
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

            # Render all planned draws cleanly (flowing any lines past page bottom onto next page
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
                        doc.new_page(width=page.rect.width, height=page.rect.height)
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
    """Parses arbitrary human page ranges into 0-indexed integer list."""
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
    """ISO 32000-1 compliant multi-page vector border injection."""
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
    """Detects printable body margins, running header/footer exclusion zones, median body font"""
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

    # Detect running header / footer zones generically using BOTH horizontal separator rules
    top_margin = 42.0
    bottom_margin = 42.0
    hdr_zone_y = min(84.0, ph * 0.11)
    ftr_zone_y = max(ph - 84.0, ph * 0.88)

    try:
        for _d in (page.get_drawings() or []):
            _dr = _d.get("rect")
            if not _dr:
                continue
            _dw = float(_dr.x1) - float(_dr.x0)
            _dh = float(_dr.y1) - float(_dr.y0)
            if _dw >= pw * 0.42 and _dh <= 3.5:
                if float(_dr.y1) <= hdr_zone_y:
                    top_margin = max(top_margin, min(96.0, float(_dr.y1) + 3.0))
                elif float(_dr.y0) >= ftr_zone_y:
                    bottom_margin = max(bottom_margin, min(96.0, (ph - float(_dr.y0)) + 3.0))
    except Exception:
        pass

    header_cands = [it for it in lines_info if it[3] <= min(68.0, ph * 0.09)]
    body_cands = [it for it in lines_info if it[1] > max(top_margin - 2.0, min(68.0, ph * 0.09)) and it[3] < min(ph - bottom_margin + 2.0, max(ph - 68.0, ph * 0.91))]
    footer_cands = [it for it in lines_info if it[1] >= max(ph - 68.0, ph * 0.91)]

    if header_cands and body_cands:
        hdr_max_y1 = max(it[3] for it in header_cands)
        body_min_y0 = min(it[1] for it in body_cands)
        if (body_min_y0 - hdr_max_y1) >= 4.5:
            top_margin = max(top_margin, min(88.0, hdr_max_y1 + 4.0))
    if footer_cands and body_cands:
        ftr_min_y0 = min(it[1] for it in footer_cands)
        body_max_y1 = max(it[3] for it in body_cands)
        if (ftr_min_y0 - body_max_y1) >= 4.5:
            bottom_margin = max(bottom_margin, min(88.0, (ph - ftr_min_y0) + 4.0))

    # Dominant body horizontal margins (symmetric right margin on single-column pages so Center/Right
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
    """Identifies section/chapter headings so Keep-With-Next protection keeps headings"""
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
    """Rich band collector implementing Trap 1 (multi-column X-overlap scoping), Trap 2 (exact"""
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
                'max_font_size': 0.0,
                'is_bold': False,
                'line_count': 0,
                'text': '',
            })
    except Exception:
        pass

    if not raw_items:
        return []

    if body_median_size is None:
        all_sizes.sort()
        body_median_size = all_sizes[len(all_sizes) // 2] if all_sizes else 11.0

    raw_items.sort(key=lambda t: (t['y0'], t['y1']))
    merged = [dict(raw_items[0])]
    for it in raw_items[1:]:
        prev = merged[-1]
        # Trap 2: NEVER merge across split_at_y! Keep lines strictly above split_at_y separate from lines
        crosses_split = False
        if split_at_y is not None:
            sy = float(split_at_y)
            prev_cy = 0.5 * (prev['y0'] + prev['y1'])
            cur_cy = 0.5 * (it['y0'] + it['y1'])
            if (prev_cy < sy <= cur_cy) or (prev['y1'] <= sy + 2.0 and it['y0'] >= sy - 2.0):
                crosses_split = True

        # Don't merge a heading line with a body line below it, or a full-width barrier with a
        same_role = (
            prev['is_image'] == it['is_image']
            and prev['is_full_width'] == it['is_full_width']
            and abs(prev['max_font_size'] - it['max_font_size']) <= 1.2
        )
        # Only merge tightly overlapping/touching bands (e.g. same visual line split into two spans, or
        if (not crosses_split) and same_role and (it['y0'] <= prev['y1'] + 1.2):
            prev['y1'] = max(prev['y1'], it['y1'])
            prev['x0'] = min(prev['x0'], it['x0'])
            prev['x1'] = max(prev['x1'], it['x1'])
            prev['is_full_width'] = prev['is_full_width'] or it['is_full_width']
            prev['is_image'] = prev['is_image'] or it['is_image']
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
    """Backward-compatible wrapper returning [[y0, y1], ...] horizontal bands for callers"""
    bands = _collect_scoped_vertical_bands(page, min_y=min_y, max_y=max_y)
    return [[b['y0'], b['y1']] for b in bands]


def _stamp_vertical_band_1to1(dst_page, snap_doc, src_page_idx, src_y0, src_y1, dst_y0, clip_x0=None, clip_x1=None, dst_x0=None, text_only=False):
    """Copies an exact 1:1 rectangular region [clip_x0..clip_x1, src_y0..src_y1] from"""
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

        # When text_only=True, strip all background vector graphics/fills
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


def _push_page_content_down_recursive(doc, page_idx, split_y, target_clear_y, top_margin=40.0, bottom_margin=40.0, stats=None, depth=0, max_depth=25, active_col=None, keep_with_next=True):
    """Recursively shifts existing page text, embedded images, drawings, and hyperlinks down to"""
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
        ref_w = doc[-1].rect.width if len(doc) > 0 else 595.28
        ref_h = doc[-1].rect.height if len(doc) > 0 else 841.89
        doc.new_page(-1, width=ref_w, height=ref_h)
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

    # Keep-With-Next Heading Protection!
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
        pg_area_p = max(1.0, pw * ph)
        static_img_xrefs = set()
        moving_img_xrefs = set()
        try:
            for im in (page.get_image_info(xrefs=True) or []):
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

        # If a narrow column overflowed into a full-width barrier on the SAME page, push the barrier down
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
                    doc.new_page(-1, width=pw, height=ph)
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
    """Pulls existing page bands at/below from_y smoothly UP to target_y at 1:1 native PDF vector"""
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

    # Cross-page pull-up: if room opened at bottom of page_idx, pull fitting top bands from page_idx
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
    """Item 6 (Option 1 — Shift+Enter / Push Down):"""
    if stats is None:
        stats = {}
    page = doc[page_idx]
    meta = _detect_page_columns_and_margins(page, line_bbox)
    top_m = float(meta['top_margin'])
    bot_m = float(meta['bottom_margin'])
    active_col = meta['active_col'] if meta['is_multi_column'] else None
    gap = max(4.0, min(400.0, float(delta_y or 16.0)))
    # Clamp split_y below running header zone so pushing near top of body NEVER slices header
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
    """Item 7 (Option 1 — Delete Line):"""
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

    # Redact ONLY text on that exact line (protecting images, borders, background fills, and adjacent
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
    """Item 7 & Item 5 (Option 1 — Close Vacant Space / Pull Up):"""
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

    # Case 2: Trailing blank space on page_idx (or orphaned heading at bottom of page_idx!) -> pull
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


def _reflow_align_headings(doc, page_idx, line_bbox=None, stats=None):
    """Item 5 (Keep Heading With Content / Fix Floating & Orphaned Headings):"""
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

    # Close unnatural top-of-page vacant gap above the first band (if > 18pt below top_margin
    has_cover = False
    try:
        pg_area = max(1.0, pw * ph)
        for im in (page.get_image_info(xrefs=True) or []):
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

    # Check for orphaned heading at the bottom of page_idx (either the explicitly clicked line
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
                # Doesn't fit on Page N — push the orphaned heading cleanly down to top of Page N+1 right above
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
    """Item 8 (Horizontal Alignment & Indent — Left / Center / Right / Indent Left / Indent Right):"""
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

    # Collect exact tight line(s) from page text dict matching the target line (or enclosing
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


# Table Edit Safeguards (table_edit_safe_gaurds_v1.txt — Controls 1, 2, 4)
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
    """Control #4 (Strict Input Sanitization & Resource Caps):"""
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
    """Renders an interactive rich-text table into the target PDF page conforming to ISO 32000-1"""
    table_payload = validate_and_sanitize_table_payload(table_payload)
    page_idx = int(table_payload.get('pageIndex', 0))
    if len(doc) == 0:
        doc.new_page(-1, width=595.28, height=841.89)
    while page_idx >= len(doc):
        doc.new_page(-1, width=595.28, height=841.89)
    page_idx = max(0, min(page_idx, len(doc) - 1))

    # Control #2: Atomic Wipe-and-Redraw — if wipeBounds is supplied (editing/resizing an existing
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

    # Resolve per-row heights safely (clamped to printable page body height to prevent infinite OOM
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
    chunks = []
    cur_p = page_idx
    cur_y = t_y0
    rem_rows = [(idx, r_data, row_heights[idx]) for idx, r_data in enumerate(rows)]

    while rem_rows:
        while cur_p >= len(doc):
            doc.new_page(-1, width=page.rect.width, height=page.rect.height)
        target_p = doc[cur_p]
        max_y = target_p.rect.height - bottom_margin
        start_y = cur_y if cur_p == page_idx else top_margin
        raw_avail = max_y - start_y - (hdr_h if has_headers else 0.0)

        # On the first page, if not even the first row fits above bottom_margin, move cleanly to next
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
            doc.new_page(-1, width=page.rect.width, height=page.rect.height)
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
    """Thread-safe audit logger that:"""
    def __init__(self, base_dir):
        self.lock = threading.Lock()
        self.fallback_dir = os.path.join(SCRIPT_DIR, 'logs')

        # Check if fallback_dir is a symlink pointing to an unwritable location
        if os.path.islink(self.fallback_dir):
            try:
                os.makedirs(self.fallback_dir, exist_ok=True)
                test_f = os.path.join(self.fallback_dir, '.write_test')
                with open(test_f, 'w') as f:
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
            test_file = os.path.join(self.base_dir, '.write_test')
            with open(test_file, 'w') as f:
                f.write('ok')
            os.remove(test_file)
        except Exception as e:
            sys.__stderr__.write(f"[WARN] AuditLogger target '{self.base_dir}' is not writable ({e}). Using local fallback '{self.fallback_dir}'\n")
            self.base_dir = self.fallback_dir
            try:
                os.makedirs(self.base_dir, exist_ok=True)
            except Exception as ex_fb:
                log_diagnostic_exception("Creating fallback log base directory", "AuditLogger.__init__", ex_fb)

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
        return get_daily_log_path('pdf_editor', now)

    def write_user_log(self, filepath, entry_text):
        with self.lock:
            try:
                parent_dir = os.path.dirname(filepath)
                os.makedirs(parent_dir, exist_ok=True)
                with open(filepath, 'a', encoding='utf-8') as f:
                    f.write(entry_text + '\n')
            except Exception as e:
                # Guaranteed fallback: write to local fallback folder
                try:
                    now = datetime.datetime.now()
                    fallback_folder = os.path.join(self.fallback_dir, now.strftime('%d_%m_%Y'))
                    os.makedirs(fallback_folder, exist_ok=True)
                    fallback_file = os.path.join(fallback_folder, os.path.basename(filepath))
                    with open(fallback_file, 'a', encoding='utf-8') as f:
                        f.write(entry_text + '\n')
                except Exception as ex2:
                    sys.__stderr__.write(f"[AUDIT ERROR] Failed to write user log: {e} (Fallback: {ex2})\n")

    def write_console_log(self, entry_text, now=None):
        if now is None:
            now = datetime.datetime.now()
        try:
            daily_file = get_daily_log_path('server_console', now)
            with self.lock:
                with open(daily_file, 'a', encoding='utf-8') as f:
                    f.write(entry_text + '\n')
        except Exception as e:
            log_diagnostic_exception("Writing daily console log", "AuditLogger.write_console_log", e)


audit_logger = AuditLogger(LOGS_BASE_DIR)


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
        # Filter out routine static asset GETs, pings, devtools probes, and CORS OPTIONS preflights
        msg = format % args
        if '/api/session/heartbeat' in msg:
            # Keep heartbeats in server_log only — never clutter pdf_editor_log!
            try:
                client_ip = self.get_client_ip()
                write_to_log_file(server_logs, f"[{client_ip}] {msg}", level='SERVER', action='HTTP_HEARTBEAT')
            except Exception:
                pass
            return
        if any(ignored in msg for ignored in ['GET /', 'OPTIONS ', '/api/ping', '/api/extract-image-rects', '/api/log', '.well-known', 'favicon.ico']):
            if not ('/api/compress' in msg or ' 500 ' in msg or ' 403 ' in msg):
                return
        self.log_event('SERVER', 'HTTP', msg)

    def end_headers(self):
        # Security & smart caching headers (immutable cache for versioned CSS/JS/vendor assets; no-store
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
        """Verifies HMAC session token from (in priority order):"""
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

        if self.path == '/pdf':
            self.path = '/'
        elif self.path.startswith('/pdf/'):
            self.path = self.path[4:]

        # Decode URL escapes & check case-insensitively before any routing
        clean_path = unquote(self.path.split('?')[0]).replace('\\', '/')
        clean_lower = clean_path.lower()
        forbidden_patterns = ['/temp_compression', '/logs', '/backup', '/outputs', '/__pycache__', '/errors', '/temp', '.py', '.bat', '.ps1', '.sh', '.git', '..']
        if any(bad in clean_lower for bad in forbidden_patterns):
            self.log_event('SECURITY_WARN', 'ACCESS_DENIED', f"Blocked unauthorized probe on restricted resource: {self.path}")
            self.send_error(403, "Access Forbidden: Protected Resource")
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
            self.wfile.write(json.dumps({
                'success': True,
                'sessionId': verified_sid,
                'userName': resolved_user,
                'count': len(history_list),
                'history': history_list
            }).encode('utf-8'))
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
            served_path = None
            # 1. Check explicitly registered system/local font map populated by /api/check-font &
            with _SERVABLE_FONT_LOCK:
                mapped = _SERVABLE_FONT_MAP.get(font_filename.lower())
            if mapped and os.path.exists(mapped) and os.path.isfile(mapped):
                served_path = mapped
            else:
                font_candidates = [
                    os.path.join(get_writable_fonts_dir(), font_filename),
                    os.path.join(SCRIPT_DIR, 'fonts_cache', font_filename),
                    os.path.join(TEMP_BASE_DIR, 'fonts_cache', font_filename),
                    os.path.join(SCRIPT_DIR, 'fonts', font_filename),
                    os.path.join(TEMP_BASE_DIR, 'fonts', font_filename),
                    os.path.join(tempfile.gettempdir(), 'pdf_editor_fonts_cache', font_filename),
                    os.path.join(tempfile.gettempdir(), 'pdf_editor_fonts', font_filename),
                    f'/tmp/pdf_editor_fonts_cache/{font_filename}',
                    f'/tmp/pdf_editor_fonts/{font_filename}'
                ]
                for fc in font_candidates:
                    if fc and os.path.exists(fc) and os.path.isfile(fc):
                        served_path = fc
                        break
                # 2. Fallback: look up exact basename in cached OS/fonts_cache index
                if not served_path and font_filename.lower().endswith(('.ttf', '.otf', '.ttc')):
                    for _, fn_low, full_p in _build_local_font_index():
                        if fn_low == font_filename.lower() and os.path.isfile(full_p):
                            served_path = full_p
                            with _SERVABLE_FONT_LOCK:
                                _SERVABLE_FONT_MAP[font_filename.lower()] = full_p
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

        # Browser DevTools automatically probes *.js.map / *.css.map sourcemaps; return silent 204 (never
        if clean_path.lower().endswith('.map') and clean_path.startswith(('/js/', '/css/')):
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        # Strict public static allowlist (prevents serving directory listings, scripts, backups, or
        if not is_allowed_static_path(clean_path):
            self.send_error(403, "Access Forbidden: Resource not in public allowlist")
            return

        # Immutable long-term browser caching for versioned CSS/JS and static vendor libraries
        if (clean_path.startswith('/js/vendor/')
                or ((clean_path.startswith('/css/') or clean_path.startswith('/js/')) and '?v=' in self.path)):
            self._immutable_static_cache = True

        super().do_GET()

    def do_HEAD(self):
        if self.path.startswith('/pdf/'):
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
        if self.path.startswith('/pdf/'):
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
            if not verified_sid and content_length > 0:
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
            # Client/proxy closed connection cleanly before response completed — never log bogus 500
            try:
                write_to_log_file(server_logs, f"Client disconnected mid-response on POST {clean_path}", level="WARN", action="CLIENT_DISCONNECT")
            except Exception:
                pass
        finally:
            if acquired_heavy:
                HEAVY_JOB_SEMAPHORE.release()

    def _dispatch_post(self, clean_path, content_length, verified_sid, pre_parsed_payload):
        # COMMERCIAL PDF FEATURE SUITE ENDPOINTS (Modular commercial_features.py)
        if commercial_features is not None and commercial_features.handle_post_route(
            self,
            content_length,
            verified_sid=verified_sid,
            append_action_fn=append_session_action,
            pre_parsed_payload=pre_parsed_payload,
        ):
            return

        # INFRASTRUCTURE ENDPOINTS: SESSION LIFECYCLE, HEARTBEAT, HISTORY & QUEUE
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
                    'created_at': time.time(),
                    'last_heartbeat': time.time(),
                    'last_interaction': time.time(),
                    'uncommitted_count': 0,
                    'history': [{
                        'id': str(uuid.uuid4()),
                        'timestamp': format_log_timestamp(),
                        'action': 'SESSION_INITIALIZED',
                        'pageIndex': 0,
                        'details': f"Authenticated session initialized | {env_summary}",
                        'source': 'server_core'
                    }]
                }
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
            post_data = self.rfile.read(content_length) if content_length > 0 else b'{}'
            req_user = ''
            try:
                _hp = json.loads(post_data.decode('utf-8')) if post_data else {}
                req_user = str(_hp.get('userName') or '').strip()[:80]
            except Exception:
                req_user = ''
            sess = ensure_session_metadata(verified_sid, self.get_client_ip(), self.headers.get('User-Agent', ''))
            history_list, resolved_user = get_merged_session_history(verified_sid, sess)
            hdr_u = str(self.headers.get('X-User-Name') or req_user or '').strip()[:80]
            if (not resolved_user or resolved_user == 'User') and hdr_u and hdr_u != 'User':
                resolved_user = hdr_u

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'success': True,
                'sessionId': verified_sid,
                'userName': resolved_user,
                'count': len(history_list),
                'history': history_list
            }).encode('utf-8'))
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

        if self.path == '/api/log':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                entries = payload.get('entries') if isinstance(payload, dict) and isinstance(payload.get('entries'), list) else [payload]
                target_file = pdf_editor_logs
                for entry in entries[:60]:
                    if not isinstance(entry, dict):
                        continue
                    source = str(entry.get('source') or entry.get('component') or 'app').lower()
                    action = entry.get('action') or entry.get('actionType', 'LOG')
                    details = entry.get('details', '')
                    level = str(entry.get('level') or 'INFO').upper()
                    target_component_id = entry.get('targetComponentId') or entry.get('targetId', '')
                    stack = entry.get('stack', '')

                    formatted_details = f"[Source: {source}] [Target: {target_component_id}] {details}" if target_component_id else f"[Source: {source}] {details}"
                    if stack:
                        formatted_details += f"\nStack Trace:\n{stack}"

                    write_to_log_file(target_file, formatted_details, level=level, action=action)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'ok', 'count': min(len(entries), 60)}).encode('utf-8'))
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
                        # On owner-password-only PDFs (needs_pass == False), empty/wrong password returns 2 (user)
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
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)

                # Process entirely in-memory with PyMuPDF - NO DISK WRITE
                import pymupdf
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

                # Check comment gutter on first 3 pages only (avoids 90s+ get_drawings() scan on 171-page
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
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                pdf_bytes = base64.b64decode(raw_b64)
                password = payload.get('password', None)
                doc_sig = payload.get('docSignature', payload.get('doc_signature', ''))

                import pymupdf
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
                        # In PDF/Acrobat, comments are Text notes (0), FreeText callouts (2), or Highlights/Rectangles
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

                    # Group incoming annotations by page_index (dropping any annotation/comment intersecting a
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
                                    configure_highlight_annot_appearance(doc, hl, light_hl, a.get('id'))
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
                                                    new_stream = re.sub(r'[\d\.]+\s+w\b', f'{sw} w', ap_stream)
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
                                                    new_stream = re.sub(r'[\d\.]+\s+w\b', f'{sw} w', ap_stream)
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
                                meta = {
                                    'v': 3,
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
                                    'origRect': canvas_orig_rect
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

                                        comment_replies = a.get('replies', [])
                                        if comment_replies and isinstance(comment_replies, list):
                                            for r_idx, rep in enumerate(comment_replies):
                                                rep_text = rep.get('text', '') or ''
                                                rep_author = rep.get('author', 'Reviewer') or 'Reviewer'
                                                rep_id = rep.get('id') or f"{pin_nm}_rep_{r_idx}"
                                                try:
                                                    ra = page.add_text_annot(pin_pt, rep_text, icon="Comment")
                                                    if ra:
                                                        ra.set_colors(stroke=fill_rgb)
                                                        ra.set_flags(pymupdf.PDF_ANNOT_IS_PRINT)
                                                        ra.set_info(title=rep_author, content=rep_text)
                                                        ra.update()
                                                        try:
                                                            doc.xref_set_key(ra.xref, 'C', f'[{fill_rgb[0]:.4f} {fill_rgb[1]:.4f} {fill_rgb[2]:.4f}]')
                                                            doc.xref_set_key(ra.xref, 'F', '4')
                                                            doc.xref_set_key(ra.xref, 'NM', f'({escape_pdf_literal(rep_id)})')
                                                            doc.xref_set_key(ra.xref, 'IRT', f'{ta.xref} 0 R')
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
                    'fonts': fonts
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
                            'isItalic': bool(payload.get('isItalic', False))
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

                # === FIX #4D: Annotation Rect/QuadPoints Relocation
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

                            # --- Coordinate Normalization: Web (top-left) → PDF (bottom-left)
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
                # Smart GC: garbage=3 on tiny 1-3 page Option A slices (<20ms, purges & deduplicates font/XObject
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
                allowed_actions = {'push_down', 'delete_line', 'close_gap', 'align_heading', 'align_horizontal'}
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
                        # If single-page slice found zero local gap at bottom of page, signal caller to retry full doc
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

                    # Option A: If a single-page slice overflowed onto a 2nd page, ask client to retry once with full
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

                    # Option A Single-Page Transfer: if table split onto page 2+, ask client to submit full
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

                    # Preserve URI links inside selected clips (delete from source ONLY in Move mode; duplicate in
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

                    # Detect whether the selected region is text-only (ignore full-page background images >= 80% page
                    has_img_in_clip = False
                    pg_area = max(1.0, float(src_page.rect.width * src_page.rect.height))
                    try:
                        for im_info in (src_page.get_image_info(xrefs=True) or []):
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

                    is_text_only_move = (not has_img_in_clip) and (not bool(payload.get('hasTables', False))) and len(extracted_text_spans) > 0

                    # Defense-in-depth for legacy invisible OCR text (render_mode == 3) sitting over a full-page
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
                    else:
                        # Step A: In Move mode, cleanly lift content from source page using transparent redaction.
                        if not is_copy_mode:
                            for cr in clip_rects:
                                src_page.add_redact_annot(cr, fill=None)
                            if is_text_only_move:
                                no_gfx = getattr(pymupdf, 'PDF_REDACT_LINE_ART_NONE', 0)
                                src_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=no_gfx)
                            else:
                                _apply_clean_redactions(src_page)

                        # Step B: Stamp moved/copied content onto destination page at exact 1:1 vector fidelity!
                        dst_page = doc[dst_page_idx]
                        for cr in clip_rects:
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
                                    sp.add_redact_annot(pr, fill=None)
                                    rm_gfx = getattr(pymupdf, 'PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED', 2)
                                    keep_txt = getattr(pymupdf, 'PDF_REDACT_TEXT_NONE', 1)
                                    sp.apply_redactions(
                                        images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                                        graphics=rm_gfx,
                                        text=keep_txt,
                                    )

                                pad_top = max(pr.y0, keep_r.y0 - 0.35)
                                pad_bot = min(pr.y1, keep_r.y1 + 0.35)
                                pad_left = max(pr.x0, keep_r.x0 - 0.2)
                                pad_right = min(pr.x1, keep_r.x1 + 0.2)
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

                                dst_r = pymupdf.Rect(keep_r.x0 + dx, keep_r.y0 + dy, keep_r.x1 + dx, keep_r.y1 + dy)
                                dst_page.show_pdf_page(dst_r, clip_doc, src_page_idx, clip=keep_r, overlay=True)
                            finally:
                                clip_doc.close()

                    # Re-insert moved links shifted onto destination page
                    for lnk in moved_links:
                        try:
                            lf = pymupdf.Rect(lnk['from'])
                            new_lnk = dict(lnk)
                            new_lnk['from'] = pymupdf.Rect(lf.x0 + dx, lf.y0 + dy, lf.x1 + dx, lf.y1 + dy)
                            dst_page.insert_link(new_lnk)
                        except Exception as ex_il:
                            log_diagnostic_exception("Re-inserting moved link", "move-pdf-region", ex_il)

                    if is_orig_enc and password:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password, permissions=orig_perms)
                    else:
                        out_bytes = doc.tobytes(garbage=1, clean=True, deflate=True)
                finally:
                    doc.close()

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
                skip_download = bool(payload.get('skipDownload', False))

                pdf_bytes = None
                if raw_b64:
                    if ',' in raw_b64:
                        raw_b64 = raw_b64.split(',', 1)[1]
                    try:
                        pdf_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        pdf_bytes = None

                if not pdf_bytes:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': True, 'fonts': [], 'missingToDownload': [], 'summary': {}}).encode('utf-8'))
                    return

                password = payload.get('password', None)
                import pymupdf
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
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
                                if buf and len(buf) > 0 and is_valid_web_font(buf):
                                    font_record["isEmbedded"] = True
                                    b64_buf = base64.b64encode(buf).decode("utf-8")
                                    font_record["dataUri"] = f"data:font/{ext or 'ttf'};base64,{b64_buf}"
                                    if base_name:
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
                    # 2. Download from online font library into persistent fonts_cache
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
                        # 3. Failed or negative-cached -> pick closest available font from fonts_cache/ or system apt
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

                # Pure in-memory compression (no disk I/O race with TempSweeperDaemon)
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
                    password=password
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
    """Multi-threaded HTTP server supporting high concurrency on localhost and local LAN."""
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
    """Background daemon thread that continuously sweeps stale sess_* folders in temp_compression"""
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

    url = f"http://{host}:{port}"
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
