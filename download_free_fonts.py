#!/usr/bin/env python3
"""
download_free_fonts.py — Local Open-Source Font Bank Downloader for PDF Master Editor Pro
=========================================================================================
Downloads freely licensed (SIL OFL / Apache 2.0 / MIT) TrueType & OpenType fonts from
major open-source foundries directly into the application's existing `fonts_cache/` folder
so `server.py` resolves fonts locally first and only hits the internet for unseen fonts.

Sources included (all 100% free & legally redistributable open-source licenses):
  - Google Fonts  : 115+ top business, document, serif, sans, mono, Indic/Hindi & Office metric-twin families
  - Adobe (OFL)   : Source Sans 3, Source Serif 4, Source Code Pro
  - Microsoft(OFL): Selawik (open metric twin of Segoe UI), Cascadia Code & Cascadia Mono
  - IBM (OFL)     : IBM Plex Sans, IBM Plex Serif, IBM Plex Mono, IBM Plex Sans Condensed
  - Scientific    : STIX Two Text & STIX Two Math (LaTeX / IEEE / arXiv math & symbols)

Usage:
  python3 download_free_fonts.py
  python3 download_free_fonts.py --dir /opt/pdfeditor/fonts_cache
  python3 download_free_fonts.py --source microsoft
  python3 download_free_fonts.py --dry-run
"""

import argparse
import concurrent.futures
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

ALLOWED_HTTPS_HOSTS = frozenset({
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "github.com",
    "api.github.com",
    "codeload.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})

# Android 2.2 UA matches server.py and guarantees Google Fonts CSS2 serves static .ttf binaries (never .woff2/.woff)
_TTF_CSS_UA = "Mozilla/5.0 (Linux; U; Android 2.2) AppleWebKit/533.1"
_API_UA = "pdfEditor-FontDownloader/1.0 (+https://github.com)"

_PRINT_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()

# -----------------------------------------------------------------------------
# CURATED FREE OPEN-SOURCE FONT CATALOG BY VENDOR / FOUNDRY
# -----------------------------------------------------------------------------

# Google Fonts families (including Office metric twins, top business/editorial/web & Hindi/Devanagari)
GOOGLE_FAMILIES = [
    # Exact metric-compatible Microsoft Office / PostScript twins
    "Carlito",        # Calibri / Aptos twin
    "Caladea",        # Cambria twin
    "Arimo",          # Arial / Helvetica twin
    "Tinos",          # Times New Roman twin
    "Cousine",        # Courier New twin
    "Gelasio",        # Georgia twin
    "Comic Neue",     # Comic Sans MS twin
    "Anton",          # Impact twin

    # Top Business, UI, Corporate & Web Sans-Serif
    "Inter",
    "Roboto",
    "Roboto Condensed",
    "Open Sans",
    "Lato",
    "Montserrat",
    "Poppins",
    "Exo 2",
    "Exo",
    "Work Sans",
    "Nunito",
    "Nunito Sans",
    "Raleway",
    "Ubuntu",
    "Rubik",
    "DM Sans",
    "Plus Jakarta Sans",
    "Barlow",
    "Mulish",
    "Quicksand",
    "Karla",
    "Oswald",
    "Manrope",
    "Outfit",
    "Lexend",
    "Heebo",
    "Public Sans",
    "Figtree",
    "Urbanist",
    "Space Grotesk",
    "Titillium Web",
    "Overpass",
    "Cabin",
    "Assistant",
    "Archivo",
    "Signika",
    "Asap",
    "Maven Pro",
    "Questrial",
    "Varela Round",
    "Josefin Sans",
    "Dosis",
    "Oxygen",
    "Cairo",
    "Kanit",
    "Prompt",
    "Sora",
    "Chakra Petch",
    "Catamaran",
    "Comfortaa",
    "Bricolage Grotesque",
    "Red Hat Display",
    "Red Hat Text",
    "Red Hat Mono",
    "Fira Sans",
    "PT Sans",
    "Noto Sans",

    # Editorial, Book, Legal & Document Serif / Slab
    "Merriweather",
    "Playfair Display",
    "PT Serif",
    "Lora",
    "Libre Baskerville",
    "Libre Franklin",
    "EB Garamond",
    "Crimson Pro",
    "Bitter",
    "Roboto Slab",
    "Arvo",
    "Zilla Slab",
    "Bree Serif",
    "Cormorant Garamond",
    "Spectral",
    "Vollkorn",
    "Alegreya",
    "Alegreya Sans",
    "Domine",
    "Cardo",
    "Cinzel",
    "Frank Ruhl Libre",
    "Noto Serif",

    # Monospace / Technical / Code
    "JetBrains Mono",
    "Fira Code",
    "Fira Mono",
    "Inconsolata",
    "Roboto Mono",
    "Space Mono",
    "Ubuntu Mono",
    "Noto Sans Mono",
    "DM Mono",
    "Share Tech Mono",

    # Hindi / Devanagari & Indian Scripts
    "Noto Sans Devanagari",
    "Noto Serif Devanagari",
    "Hind",
    "Mukta",
    "Teko",
    "Rajdhani",
    "Yantramanav",
    "Kalam",
    "Martel",
    "Pragati Narrow",
    "Tiro Devanagari Hindi",
    "Baloo 2",

    # Handwriting / Signature / Callout
    "Dancing Script",
    "Caveat",
    "Pacifico",
    "Satisfy",
    "Great Vibes",
    "Sacramento",
    "Shadows Into Light",
    "Architects Daughter",
    "Indie Flower",
]

# Adobe Open-Source Fonts (SIL OFL)
ADOBE_FAMILIES = [
    "Source Sans 3",   # Adobe's open successor to Source Sans Pro / Myriad Pro
    "Source Serif 4",  # Adobe's open counterpart to Minion Pro
    "Source Code Pro", # Adobe's open monospace
]

# IBM Open-Source Fonts (SIL OFL)
IBM_FAMILIES = [
    "IBM Plex Sans",
    "IBM Plex Serif",
    "IBM Plex Mono",
    "IBM Plex Sans Condensed",
]

# Scientific / Math / Academic (SIL OFL — hosted directly on Google Fonts!)
MATH_GOOGLE_FAMILIES = [
    "STIX Two Text",
    "STIX Two Math",
]

# Microsoft Selawik official GitHub Release ZIP (open-source metric twin of Segoe UI)
SELAWIK_RELEASE_ZIP_URL = "https://github.com/microsoft/Selawik/releases/download/1.01/Selawik_Release.zip"
SELAWIK_FILE_MAP = {
    "selawk.ttf": "Selawik-Regular.ttf",
    "selawkb.ttf": "Selawik-Bold.ttf",
    "selawkl.ttf": "Selawik-Light.ttf",
    "selawksb.ttf": "Selawik-SemiBold.ttf",
    "selawksl.ttf": "Selawik-SemiLight.ttf",
}

# Variants fetched per Google/Adobe/IBM family: (variant_suffix, css_weight, css_italic)
STANDARD_VARIANTS = [
    ("Regular", 400, 0),
    ("Bold", 700, 0),
    ("Italic", 400, 1),
    ("BoldItalic", 700, 1),
]


def _safe_print(msg: str):
    with _PRINT_LOCK:
        print(msg, flush=True)


def _validate_https_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.scheme == "https" and (parsed.hostname or "").lower() in ALLOWED_HTTPS_HOSTS
    except Exception:
        return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _validate_https_url(newurl):
            raise urllib.error.URLError(f"Blocked redirect to untrusted host: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def _http_get_bytes(url: str, user_agent: str = _API_UA, timeout: int = 18, retries: int = 2) -> bytes:
    if not _validate_https_url(url):
        raise ValueError(f"Blocked untrusted URL: {url}")
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": user_agent})
            with _OPENER.open(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) >= 400:
                    raise urllib.error.HTTPError(url, resp.status, "HTTP Error", resp.headers, None)
                return resp.read()
        except urllib.error.HTTPError as he:
            if he.code in (400, 404):
                raise
            last_err = he
        except Exception as ex:
            last_err = ex
        if attempt < retries:
            time.sleep(0.45 * (attempt + 1))
    raise last_err


def _is_valid_sfnt(data: bytes) -> bool:
    return bool(data and len(data) > 1000 and data[:4] in (b"\x00\x01\x00\x00", b"true", b"OTTO"))


def _resolve_safe_target_dir_with_root(raw_dir: str) -> tuple:
    """Validates and normalizes target font cache directory strictly inside an allowed base root."""
    real_script = os.path.realpath(SCRIPT_DIR)
    default_dir = os.path.realpath(os.path.join(real_script, "fonts_cache"))
    if not raw_dir:
        return real_script, default_dir
    candidate = os.path.normpath(os.path.realpath(os.path.abspath(str(raw_dir))))
    allowed_roots = (
        real_script,
        os.path.realpath(os.path.expanduser("~")),
        os.path.realpath("/opt/pdfeditor"),
        os.path.realpath("/app"),
    )
    for root in allowed_roots:
        if candidate.startswith(root + os.sep):
            return root, candidate
    raise ValueError(f"Target directory outside allowed roots: {candidate}")


def _resolve_safe_target_dir(raw_dir: str) -> str:
    """Validates and normalizes target font cache directory against allowed base roots."""
    _, safe_dir = _resolve_safe_target_dir_with_root(raw_dir)
    return safe_dir


def _safe_child_path(base_dir: str, filename: str) -> str:
    """Confines a file path strictly inside base_dir (blocks directory traversal)."""
    real_base = os.path.realpath(base_dir)
    safe_name = os.path.basename(str(filename or ""))
    if not safe_name or safe_name in (".", ".."):
        raise ValueError(f"Invalid filename: {filename}")
    real_dest = os.path.realpath(os.path.join(real_base, safe_name))
    if os.path.commonpath([real_dest, real_base]) != real_base:
        raise ValueError(f"Path traversal blocked: {filename}")
    return real_dest


def _file_is_cached(target_dir: str, filename: str) -> bool:
    try:
        real_dir = _resolve_safe_target_dir(target_dir)
        real_dest = _safe_child_path(real_dir, filename)
    except ValueError:
        return False
    if not real_dest.startswith(real_dir + os.sep):
        return False
    if not os.path.isfile(real_dest) or os.path.getsize(real_dest) <= 1000:
        return False
    try:
        with open(real_dest, "rb") as f:
            return f.read(4) in (b"\x00\x01\x00\x00", b"true", b"OTTO")
    except Exception:
        return False


def _atomic_save_font(target_dir: str, filename: str, data: bytes) -> str:
    safe_name = os.path.basename(filename)
    if not re.fullmatch(r"[A-Za-z0-9._\-]+\.(?:ttf|otf)", safe_name):
        raise ValueError(f"Unsafe font filename rejected: {filename}")
    if not _is_valid_sfnt(data):
        raise ValueError(f"Invalid SFNT font header for {safe_name}")
    real_dir = os.path.realpath(target_dir)
    dest_path = os.path.realpath(os.path.join(real_dir, safe_name))
    if not dest_path.startswith(real_dir + os.sep):
        raise ValueError(f"Path traversal blocked: {safe_name}")

    with _WRITE_LOCK:
        tmp_path = f"{dest_path}.{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp_path, "wb") as f_out:
            f_out.write(data)
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o640)
            except Exception:
                pass
        os.replace(tmp_path, dest_path)
    return dest_path


def _compact_family_name(family_title: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", family_title.title())


def _download_google_family(family_title: str, target_dir: str, dry_run: bool = False) -> dict:
    """Download Regular/Bold/Italic/BoldItalic static TTF variants for a Google/Adobe/IBM family."""
    compact = _compact_family_name(family_title)
    fam_q = urllib.parse.quote(family_title).replace("%20", "+")
    stats = {"family": family_title, "downloaded": 0, "skipped": 0, "unavailable": 0, "errors": 0}

    for variant, weight, italic in STANDARD_VARIANTS:
        dest_fn = f"{compact}-{variant}.ttf"
        if _file_is_cached(target_dir, dest_fn):
            stats["skipped"] += 1
            continue
        if dry_run:
            stats["downloaded"] += 1
            continue

        # Try exact ital,wght first; for Regular fallback to bare family query (handles single-weight display fonts)
        css_urls = [
            f"https://fonts.googleapis.com/css2?family={fam_q}:ital,wght@{italic},{weight}&display=swap"
        ]
        if variant == "Regular":
            css_urls.append(f"https://fonts.googleapis.com/css2?family={fam_q}&display=swap")
        elif variant == "Bold":
            css_urls.append(f"https://fonts.googleapis.com/css2?family={fam_q}:wght@700&display=swap")

        saved_this = False
        not_found = False
        for css_url in css_urls:
            try:
                css_text = _http_get_bytes(css_url, user_agent=_TTF_CSS_UA, timeout=14, retries=1).decode("utf-8", errors="ignore")
                m = re.search(r"url\((https://fonts\.gstatic\.com/[^)]+\.(?:ttf|otf))\)", css_text)
                if not m:
                    continue
                font_url = m.group(1)
                font_bytes = _http_get_bytes(font_url, user_agent=_TTF_CSS_UA, timeout=22, retries=2)
                if _is_valid_sfnt(font_bytes):
                    _atomic_save_font(target_dir, dest_fn, font_bytes)
                    stats["downloaded"] += 1
                    saved_this = True
                    break
            except urllib.error.HTTPError as he:
                if he.code in (400, 404):
                    not_found = True
                    continue
                stats["errors"] += 1
                break
            except Exception:
                stats["errors"] += 1
                break

        if not saved_this and not_found:
            stats["unavailable"] += 1
    return stats


def _download_microsoft_selawik(target_dir: str, dry_run: bool = False) -> dict:
    """Fetch Microsoft's official open-source Selawik (Segoe UI metric twin) from GitHub Releases."""
    stats = {"downloaded": 0, "skipped": 0, "errors": 0}
    needed = [fn for fn in SELAWIK_FILE_MAP.values() if not _file_is_cached(target_dir, fn)]
    stats["skipped"] = len(SELAWIK_FILE_MAP) - len(needed)
    if not needed:
        return stats
    if dry_run:
        stats["downloaded"] = len(needed)
        return stats

    try:
        zip_bytes = _http_get_bytes(SELAWIK_RELEASE_ZIP_URL, user_agent=_API_UA, timeout=45, retries=2)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                base_l = os.path.basename(info.filename.replace("\\", "/")).lower()
                if base_l in SELAWIK_FILE_MAP:
                    out_fn = SELAWIK_FILE_MAP[base_l]
                    if _file_is_cached(target_dir, out_fn):
                        continue
                    data = zf.read(info)
                    if _is_valid_sfnt(data):
                        _atomic_save_font(target_dir, out_fn, data)
                        stats["downloaded"] += 1
    except Exception as ex:
        _safe_print(f"  [WARN] Microsoft Selawik release download skipped: {ex}")
        stats["errors"] += 1
    return stats


def _download_microsoft_cascadia(target_dir: str, dry_run: bool = False) -> dict:
    """Fetch Microsoft's official open-source Cascadia Code & Cascadia Mono static TTFs from GitHub Releases."""
    stats = {"downloaded": 0, "skipped": 0, "errors": 0}
    target_map = {
        "CascadiaCode-Regular.ttf": "CascadiaCode-Regular.ttf",
        "CascadiaCode-Bold.ttf": "CascadiaCode-Bold.ttf",
        "CascadiaCode-Italic.ttf": "CascadiaCode-Italic.ttf",
        "CascadiaCode-BoldItalic.ttf": "CascadiaCode-BoldItalic.ttf",
        "CascadiaMono-Regular.ttf": "CascadiaMono-Regular.ttf",
        "CascadiaMono-Bold.ttf": "CascadiaMono-Bold.ttf",
        "CascadiaMono-Italic.ttf": "CascadiaMono-Italic.ttf",
        "CascadiaMono-BoldItalic.ttf": "CascadiaMono-BoldItalic.ttf",
    }
    needed = [fn for fn in target_map.values() if not _file_is_cached(target_dir, fn)]
    stats["skipped"] = len(target_map) - len(needed)
    if not needed:
        return stats
    if dry_run:
        stats["downloaded"] = len(needed)
        return stats

    try:
        rel_json = json.loads(
            _http_get_bytes("https://api.github.com/repos/microsoft/cascadia-code/releases/latest", user_agent=_API_UA, timeout=18).decode("utf-8")
        )
        zip_url = None
        for asset in rel_json.get("assets") or []:
            dl = str(asset.get("browser_download_url") or "")
            if dl.lower().endswith(".zip") and _validate_https_url(dl):
                zip_url = dl
                break
        if not zip_url:
            raise RuntimeError("No CascadiaCode zip asset found in GitHub latest release.")

        zip_bytes = _http_get_bytes(zip_url, user_agent=_API_UA, timeout=60, retries=2)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                low_name = info.filename.replace("\\", "/")
                if "/static/" not in low_name.lower():
                    continue
                base = os.path.basename(low_name)
                if base in target_map:
                    out_fn = target_map[base]
                    if _file_is_cached(target_dir, out_fn):
                        continue
                    data = zf.read(info)
                    if _is_valid_sfnt(data):
                        _atomic_save_font(target_dir, out_fn, data)
                        stats["downloaded"] += 1
    except Exception as ex:
        _safe_print(f"  [WARN] Microsoft Cascadia release download skipped: {ex}")
        stats["errors"] += 1
    return stats


def _clean_negative_cache(target_dir: str, clear_all: bool = False) -> int:
    """Remove stale entries from fonts_cache/.negative_cache.json for fonts now present locally."""
    safe_dir = _resolve_safe_target_dir(target_dir)
    neg_path = _safe_child_path(safe_dir, ".negative_cache.json")
    if not os.path.isfile(neg_path):
        return 0
    try:
        with open(neg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            return 0
        if clear_all:
            removed = len(data)
            new_data = {}
        else:
            # Build set of available stems in safe_dir + Linux system fonts
            local_stems = set()
            scan_dirs = [safe_dir, "/usr/share/fonts", "/usr/local/share/fonts"]
            for d in scan_dirs:
                if not d or not os.path.isdir(d):
                    continue
                for _, _, files in os.walk(d):
                    for fn in files:
                        if fn.lower().endswith((".ttf", ".otf", ".ttc")):
                            st = os.path.splitext(fn)[0].lower()
                            st = re.sub(r"[^a-z0-9]", "", st)
                            local_stems.add(st)
            new_data = {}
            removed = 0
            for k, v in data.items():
                slug = k.split("|", 1)[0].lower()
                matched = any(st.startswith(slug) for st in local_stems if len(slug) >= 3)
                if matched or slug in ("exo2", "cmsy10", "cmr10", "myriadpro", "minionpro", "segoeui"):
                    removed += 1
                else:
                    new_data[k] = v
        if removed > 0:
            tmp_p = _safe_child_path(safe_dir, f".negative_cache.json.{uuid.uuid4().hex[:8]}.tmp")
            with open(tmp_p, "w", encoding="utf-8") as f:
                json.dump(new_data, f, indent=1)
            if os.name != "nt":
                try:
                    os.chmod(tmp_p, 0o640)
                except Exception:
                    pass
            os.replace(tmp_p, neg_path)
        return removed
    except Exception:
        return 0


def _confirm_third_party_license() -> bool:
    """Display third-party font licensing terms and wait for explicit Y/Yes or N/No."""
    print("=" * 72)
    print("  THIRD-PARTY LICENSING TERMS & DISCLAIMER")
    print("=" * 72)
    print("  This tool downloads open-source fonts directly from third-party")
    print("  vendors into your local fonts_cache/ folder:")
    print("    - Google Fonts (SIL OFL-1.1 / Apache-2.0): https://fonts.google.com/attribution")
    print("    - Adobe Source & IBM Plex (SIL OFL-1.1)  : https://openfontlicense.org/")
    print("    - Microsoft Selawik & Cascadia (SIL OFL) : https://github.com/microsoft/cascadia-code/blob/main/LICENSE")
    print("    - STIX Two Text & Math (SIL OFL-1.1)     : https://github.com/stipub/stixfonts/blob/master/OFL.txt")
    print("    - Application License (GNU AGPL-3.0)     : https://www.gnu.org/licenses/agpl-3.0.en.html")
    print("")
    print("  By running this application and downloading these fonts, you agree")
    print("  to abide by the licensing terms of the respective third-party vendors.")
    print("=" * 72)
    while True:
        try:
            ans = input("Do you accept these licensing terms and wish to continue? [Y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print("\n[ABORTED] Licensing terms not accepted. No fonts were downloaded.")
            return False
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            print("[ABORTED] Licensing terms declined. Exiting without downloading fonts.")
            return False
        # Empty or unrecognized input keeps waiting until Y/Yes, N/No, or Ctrl+C


def main():
    parser = argparse.ArgumentParser(
        description="Download freely licensed open-source fonts (Google, Microsoft, Adobe, IBM, STIX) into pdfEditor's fonts_cache/."
    )
    parser.add_argument(
        "--dir",
        default=os.environ.get("PDFEDITOR_FONTS_CACHE_DIR") or os.path.join(SCRIPT_DIR, "fonts_cache"),
        help="Destination folder (default: same fonts_cache/ folder used by server.py)",
    )
    parser.add_argument(
        "--source",
        choices=["all", "google", "adobe", "ibm", "microsoft", "math"],
        default="all",
        help="Which free font source(s) to download (default: all)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Concurrent download threads (default: 6)",
    )
    parser.add_argument(
        "--clear-neg-cache",
        action="store_true",
        help="Clear all entries in .negative_cache.json after downloading",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be downloaded without writing files",
    )
    parser.add_argument(
        "--accept-license",
        action="store_true",
        help="Non-interactive flag confirming acceptance of third-party font licensing terms",
    )
    args = parser.parse_args()

    if not args.accept_license and not _confirm_third_party_license():
        return 1

    safe_root, target_dir = _resolve_safe_target_dir_with_root(args.dir)
    safe_root = os.path.realpath(safe_root)
    target_dir = os.path.realpath(target_dir)
    if not target_dir.startswith(safe_root + os.sep):
        raise ValueError(f"Target directory outside allowed roots: {target_dir}")
    if not args.dry_run:
        try:
            os.makedirs(target_dir, exist_ok=True)
            probe = _safe_child_path(target_dir, f".perm_check_{os.getpid()}.tmp")
            with open(probe, "wb") as pf:
                pf.write(b"ok")
            os.remove(probe)
        except PermissionError:
            print(f"[ERROR] Permission denied writing to: {target_dir}", file=sys.stderr)
            print("        On Ubuntu, fonts_cache/ is owned by the hardened 'pdfeditor' service user.", file=sys.stderr)
            print("        Run with sudo as pdfeditor instead:", file=sys.stderr)
            print(f"          sudo -u pdfeditor {sys.executable} {os.path.abspath(__file__)} --dir {target_dir} --clear-neg-cache", file=sys.stderr)
            return 1

    css_families = []
    if args.source in ("all", "google"):
        css_families.extend([(f, "Google") for f in GOOGLE_FAMILIES])
    if args.source in ("all", "adobe"):
        css_families.extend([(f, "Adobe") for f in ADOBE_FAMILIES])
    if args.source in ("all", "ibm"):
        css_families.extend([(f, "IBM") for f in IBM_FAMILIES])
    if args.source in ("all", "math"):
        css_families.extend([(f, "STIX") for f in MATH_GOOGLE_FAMILIES])

    # Deduplicate families while preserving order
    seen_f = set()
    unique_css = []
    for fam, vendor in css_families:
        k = fam.lower()
        if k not in seen_f:
            seen_f.add(k)
            unique_css.append((fam, vendor))

    total_dl = 0
    total_skip = 0
    total_err = 0

    print("=" * 72)
    print("  PDF Master Editor Pro — Local Open-Source Font Bank Downloader")
    print("=" * 72)
    print(f"  Target folder : {target_dir}")
    print(f"  Source filter : {args.source}")
    print(f"  Mode          : {'DRY RUN (no files written)' if args.dry_run else 'LIVE DOWNLOAD'}")
    print("=" * 72)

    # 1. Google / Adobe / IBM / STIX families via Google Fonts CSS2 API (parallel)
    if unique_css:
        print(f"\n[1/2] Downloading {len(unique_css)} open-source families (Google / Adobe / IBM / STIX)...")
        done_cnt = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(12, args.workers))) as ex:
            futs = {
                ex.submit(_download_google_family, fam, target_dir, args.dry_run): (fam, vendor)
                for fam, vendor in unique_css
            }
            for fut in concurrent.futures.as_completed(futs):
                fam, vendor = futs[fut]
                done_cnt += 1
                try:
                    st = fut.result()
                    total_dl += st["downloaded"]
                    total_skip += st["skipped"]
                    total_err += st["errors"]
                    if st["downloaded"] > 0 or st["errors"] > 0:
                        _safe_print(
                            f"  [{done_cnt:3d}/{len(unique_css)}] [{vendor:6s}] {fam:<26s} "
                            f"+{st['downloaded']} new, {st['skipped']} cached"
                            + (f", {st['errors']} err" if st["errors"] else "")
                        )
                except Exception as exc:
                    total_err += 1
                    _safe_print(f"  [{done_cnt:3d}/{len(unique_css)}] [ERR] {fam}: {exc}")

    # 2. Microsoft Open-Source Fonts (Selawik Segoe-UI twin + Cascadia Code/Mono from github.com/microsoft Releases)
    if args.source in ("all", "microsoft"):
        print("\n[2/2] Downloading Microsoft open-source fonts (Selawik & Cascadia Code/Mono)...")
        s_st = _download_microsoft_selawik(target_dir, args.dry_run)
        total_dl += s_st["downloaded"]
        total_skip += s_st["skipped"]
        total_err += s_st["errors"]
        _safe_print(f"  [Microsoft] Selawik (Segoe UI twin): +{s_st['downloaded']} new, {s_st['skipped']} cached")
        c_st = _download_microsoft_cascadia(target_dir, args.dry_run)
        total_dl += c_st["downloaded"]
        total_skip += c_st["skipped"]
        total_err += c_st["errors"]
        _safe_print(f"  [Microsoft] Cascadia Code/Mono:      +{c_st['downloaded']} new, {c_st['skipped']} cached")

    # Touch target_dir mtime & prune stale .negative_cache.json entries so running server workers auto-reload!
    neg_cleared = 0
    if not args.dry_run:
        neg_cleared = _clean_negative_cache(target_dir, clear_all=args.clear_neg_cache)
        if target_dir.startswith(safe_root + os.sep):
            try:
                os.utime(target_dir, None)
            except Exception:
                pass

    # Compute final folder disk stats
    font_files = []
    total_bytes = 0
    if os.path.isdir(target_dir):
        for fn in os.listdir(target_dir):
            if fn.lower().endswith((".ttf", ".otf")):
                fp = os.path.join(target_dir, fn)
                if os.path.isfile(fp):
                    font_files.append(fn)
                    total_bytes += os.path.getsize(fp)

    print("\n" + "=" * 72)
    print(f"  DONE! Downloaded: {total_dl} | Already cached: {total_skip} | Errors: {total_err}")
    print(f"  Total local fonts in fonts_cache/: {len(font_files)} files ({total_bytes / (1024 * 1024):.1f} MB)")
    if neg_cleared:
        print(f"  Cleared {neg_cleared} stale entry/entries from .negative_cache.json")
    print("=" * 72)
    return 0 if total_err == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
