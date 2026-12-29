#!/usr/bin/env python3
"""
ISO 32000-1/2 & PAdES Cryptographic Certificate-Based PDF Signing & Verification Module.

Enforces all 6 core principles for legally binding, tamper-evident PDF digital signatures:
  1. Cryptographic Integrity: SHA-256 / SHA-384 / SHA-512 over PDF /ByteRange (SHA-1/MD5 blocked).
  2. Verifiable Signer Identity: Full X.509 certificate chain (signer + intermediates) embedded in CMS.
  3. Private Key Exclusivity: Zero disk persistence; keys & passphrases live in volatile RAM only
     and are explicitly zero-wiped in finally blocks, never logged or cached.
  4. Trusted Time Binding: RFC 3161 HTTP Time Stamp Authority (TSA) with SSRF guardrails.
  5. Long-Term Validation (LTV): PAdES (/ETSI.CAdES.detached) + PAdES-B-LT/LTA (/DSS + OCSP/CRL + DocTS).
  6. Controlled Incremental Updates: Always uses IncrementalPdfFileWriter for multi-party co-signing
     plus optional DocMDP certification permission locks (NO_CHANGES, FILL_FORMS, ANNOTATE).
"""

import base64
import datetime
import gc
import io
import ipaddress
import logging
import re
import socket
import urllib.parse
import warnings

# Suppress upstream pyHanko top-level import of Cryptography's deprecated DSA symbol
# (our signing engine strictly uses RSA/ECDSA with SHA-256/384/512 — never DSA).
warnings.filterwarnings("ignore", message=r".*DSA is deprecated.*", module=r"pyhanko\..*")

LOGGER = logging.getLogger("pdfeditor.cert_signing")
if not LOGGER.handlers:
    LOGGER.addHandler(logging.NullHandler())

ALLOWED_HASH_ALGOS = {'sha256', 'sha384', 'sha512'}
FORBIDDEN_HASH_ALGOS = {'md5', 'sha1', 'sha-1', 'md4', 'md2'}

PRESET_TSA_URLS = {
    'digicert': 'https://timestamp.digicert.com',
    'sectigo': 'https://timestamp.sectigo.com',
    'freetsa': 'https://freetsa.org/tsr',
    'none': '',
}

CERT_ROUTES = {
    '/api/cert/status',
    '/api/cert/inspect',
    '/api/cert/sign',
    '/api/cert/verify',
    '/api/cert/generate-test',
}

try:
    import certifi
    from cryptography import x509 as crypto_x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa, ec
    from cryptography.hazmat.primitives.serialization import pkcs12 as crypto_pkcs12
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID, AuthorityInformationAccessOID
    CRYPTO_AVAILABLE = True
except Exception:
    CRYPTO_AVAILABLE = False

try:
    from asn1crypto import x509 as asn1_x509, keys as asn1_keys, pem as asn1_pem
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.pdf_utils.images import PdfImage
    from pyhanko.pdf_utils.layout import SimpleBoxLayoutRule, AxisAlignment, Margins
    from pyhanko.pdf_utils.text import TextBoxStyle
    from pyhanko.sign import signers, timestamps
    from pyhanko.sign.fields import (
        MDPPerm,
        SigFieldSpec,
        SigSeedSubFilter,
        VisibleSigSettings,
        append_signature_field,
    )
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko.stamp import TextStampStyle
    from pyhanko_certvalidator import ValidationContext
    from pyhanko_certvalidator.registry import SimpleCertificateStore
    PYHANKO_AVAILABLE = True
except Exception:
    PYHANKO_AVAILABLE = False

try:
    from PIL import Image, ImageDraw, ImageOps
except Exception:
    Image = None
    ImageDraw = None
    ImageOps = None


def _build_signature_stamp_card(box_w: float, box_h: float, stamp_img_b64: str = ''):
    """
    Build a crisp HiDPI opaque light card background for the visible digital signature
    (ensuring 100% legibility on both white and dark cover pages) and, when a handwritten
    PNG/JPG signature graphic is uploaded, render it cleanly at full opacity in the left
    panel with zero overlap against the cryptographic metadata text on the right.
    Returns (pil_rgb_image_or_None, has_handwritten_graphic_bool).
    """
    if Image is None:
        return None, False
    scale = 3.0
    px_w = max(240, int(round(box_w * scale)))
    px_h = max(96, int(round(box_h * scale)))

    card_bg = (248, 250, 252)   # crisp soft-white card (#F8FAFC) — stands out on dark covers too
    accent_bar = (15, 118, 110) # executive emerald-teal accent (#0F766E)
    divider_clr = (203, 213, 225)

    card = Image.new('RGB', (px_w, px_h), card_bg)
    draw = ImageDraw.Draw(card) if ImageDraw is not None else None
    bar_w = max(6, int(round(4.0 * scale)))
    if draw is not None:
        draw.rectangle([0, 0, bar_w, px_h], fill=accent_bar)

    has_graphic = False
    if stamp_img_b64:
        try:
            raw_img_ba = _decode_b64_to_bytearray(stamp_img_b64)
            pil_sig = Image.open(io.BytesIO(bytes(raw_img_ba)))
            if ImageOps is not None:
                pil_sig = ImageOps.exif_transpose(pil_sig)

            # Composite transparent PNGs onto card_bg; keep RGB JPEGs intact
            if pil_sig.mode in ('RGBA', 'LA') or (pil_sig.mode == 'P' and 'transparency' in pil_sig.info):
                rgba = pil_sig.convert('RGBA')
                flat = Image.new('RGBA', rgba.size, card_bg + (255,))
                flat.alpha_composite(rgba)
                sig_rgb = flat.convert('RGB')
            else:
                sig_rgb = pil_sig.convert('RGB')

            # Gently auto-trim excessive pure-white outer borders around handwritten ink
            try:
                gray = sig_rgb.convert('L')
                mask = gray.point(lambda p: 255 if p < 242 else 0)
                bbox = mask.getbbox()
                if bbox and (bbox[2] - bbox[0]) >= 8 and (bbox[3] - bbox[1]) >= 8:
                    pad_c = 4
                    crop_box = (
                        max(0, bbox[0] - pad_c),
                        max(0, bbox[1] - pad_c),
                        min(sig_rgb.width, bbox[2] + pad_c),
                        min(sig_rgb.height, bbox[3] + pad_c),
                    )
                    sig_rgb = sig_rgb.crop(crop_box)
            except Exception:
                pass

            # Fit proportionally inside left 40% panel at full 100% crisp ink opacity
            slot_left = bar_w + int(round(5 * scale))
            slot_right = int(round(px_w * 0.42)) - int(round(4 * scale))
            slot_top = int(round(5 * scale))
            slot_bottom = px_h - int(round(5 * scale))
            avail_w = max(24, slot_right - slot_left)
            avail_h = max(24, slot_bottom - slot_top)

            ratio = min(avail_w / max(1, sig_rgb.width), avail_h / max(1, sig_rgb.height))
            tw = max(1, int(round(sig_rgb.width * ratio)))
            th = max(1, int(round(sig_rgb.height * ratio)))
            resamp = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC)
            resized = sig_rgb.resize((tw, th), resamp)
            paste_x = slot_left + (avail_w - tw) // 2
            paste_y = slot_top + (avail_h - th) // 2
            card.paste(resized, (paste_x, paste_y))

            if draw is not None:
                div_x = int(round(px_w * 0.43))
                draw.line([(div_x, int(round(6 * scale))), (div_x, px_h - int(round(6 * scale)))], fill=divider_clr, width=max(1, int(round(0.75 * scale))))
            has_graphic = True
        except Exception as exc_im:
            LOGGER.warning("Handwritten signature graphic could not be rendered: %s", exc_im)

    return card, has_graphic


def _zero_bytearray(buf):
    """Best-effort overwrite of volatile key/password buffers before GC."""
    if isinstance(buf, bytearray):
        for i in range(len(buf)):
            buf[i] = 0


def _decode_b64_to_bytearray(b64_str: str) -> bytearray:
    if not b64_str:
        return bytearray()
    raw = str(b64_str).strip()
    if ',' in raw and raw.startswith('data:'):
        raw = raw.split(',', 1)[1]
    return bytearray(base64.b64decode(raw))


def _validate_tsa_url_safe(url: str) -> tuple:
    """
    Validate an RFC 3161 TSA URL against SSRF (blocks private/loopback/link-local IPs
    and non-HTTP(S) schemes). Returns (clean_url_or_empty, error_or_None).
    """
    u = str(url or '').strip()
    if not u:
        return '', None
    if u.lower() in PRESET_TSA_URLS:
        return PRESET_TSA_URLS[u.lower()], None
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme not in ('http', 'https'):
        return '', 'TSA URL must use http:// or https://.'
    host = (parsed.hostname or '').strip().lower()
    if not host or host in ('localhost', 'localhost.localdomain') or host.endswith('.local'):
        return '', 'Loopback or local TSA hostnames are not permitted.'
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved:
            return '', 'Private or internal IP addresses are not permitted for TSA URLs.'
    except ValueError:
        # Hostname: resolve DNS safely and reject internal IPs
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80), proto=socket.IPPROTO_TCP)
            for info in infos:
                addr_str = info[4][0]
                ip_res = ipaddress.ip_address(addr_str)
                if ip_res.is_private or ip_res.is_loopback or ip_res.is_link_local or ip_res.is_multicast or ip_res.is_reserved:
                    return '', 'TSA hostname resolved to a private/internal network address and was blocked.'
        except Exception:
            # Allow offline/DNS-unreachable hosts to fail cleanly at timestamp time (or fallback)
            pass
    return u, None


def _load_certifi_asn1_roots() -> list:
    """Load Mozilla/certifi trusted CA root certificates as asn1crypto certificates."""
    roots = []
    if not (CRYPTO_AVAILABLE and PYHANKO_AVAILABLE):
        return roots
    try:
        ca_path = certifi.where()
        with open(ca_path, 'rb') as fp:
            pem_data = fp.read()
        for _, _, der_bytes in asn1_pem.unarmor(pem_data, multiple=True):
            try:
                roots.append(asn1_x509.Certificate.load(der_bytes))
            except Exception:
                continue
    except Exception as exc:
        LOGGER.debug("Could not load certifi CA bundle: %s", exc)
    return roots


def _extract_name_attr(name_obj, oid, default=''):
    try:
        attrs = name_obj.get_attributes_for_oid(oid)
        if attrs:
            return str(attrs[0].value or '').strip()
    except Exception:
        pass
    return default


def _summarize_x509_cert(cert, extra_chain=None) -> dict:
    """Extract clean, non-sensitive display metadata from a cryptography X.509 certificate."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    nb = getattr(cert, 'not_valid_before_utc', None) or cert.not_valid_before.replace(tzinfo=datetime.timezone.utc)
    na = getattr(cert, 'not_valid_after_utc', None) or cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)
    is_expired = now_utc > na
    is_not_yet_valid = now_utc < nb
    days_remaining = int((na - now_utc).total_seconds() // 86400)

    subj_cn = _extract_name_attr(cert.subject, NameOID.COMMON_NAME) or cert.subject.rfc4514_string()
    subj_o = _extract_name_attr(cert.subject, NameOID.ORGANIZATION_NAME)
    subj_ou = _extract_name_attr(cert.subject, NameOID.ORGANIZATIONAL_UNIT_NAME)
    subj_c = _extract_name_attr(cert.subject, NameOID.COUNTRY_NAME)
    subj_email = _extract_name_attr(cert.subject, NameOID.EMAIL_ADDRESS)
    iss_cn = _extract_name_attr(cert.issuer, NameOID.COMMON_NAME) or cert.issuer.rfc4514_string()
    iss_o = _extract_name_attr(cert.issuer, NameOID.ORGANIZATION_NAME)

    is_self_signed = (cert.subject == cert.issuer)

    pub_key = cert.public_key()
    key_type = type(pub_key).__name__
    key_bits = getattr(pub_key, 'key_size', 0) or 0
    if isinstance(pub_key, rsa.RSAPublicKey):
        key_type = 'RSA'
    elif isinstance(pub_key, ec.EllipticCurvePublicKey):
        key_type = f"ECDSA ({getattr(pub_key.curve, 'name', 'EC')})"

    sig_hash = ''
    try:
        sig_hash = cert.signature_hash_algorithm.name.upper() if cert.signature_hash_algorithm else ''
    except Exception:
        sig_hash = ''

    key_usages = []
    try:
        ku = cert.extensions.get_extension_for_class(crypto_x509.KeyUsage).value
        if ku.digital_signature:
            key_usages.append('digitalSignature')
        if ku.content_commitment:
            key_usages.append('nonRepudiation')
        if ku.key_encipherment:
            key_usages.append('keyEncipherment')
    except Exception:
        pass

    ocsp_urls = []
    ca_issuer_urls = []
    try:
        aia = cert.extensions.get_extension_for_class(crypto_x509.AuthorityInformationAccess).value
        for ad in aia:
            loc = getattr(ad.access_location, 'value', '')
            if ad.access_method == AuthorityInformationAccessOID.OCSP and loc:
                ocsp_urls.append(str(loc))
            elif ad.access_method == AuthorityInformationAccessOID.CA_ISSUERS and loc:
                ca_issuer_urls.append(str(loc))
    except Exception:
        pass

    crl_urls = []
    try:
        cdps = cert.extensions.get_extension_for_class(crypto_x509.CRLDistributionPoints).value
        for dp in cdps:
            for gn in (dp.full_name or []):
                val = getattr(gn, 'value', '')
                if val:
                    crl_urls.append(str(val))
    except Exception:
        pass

    chain_info = []
    for cc in (extra_chain or []):
        chain_info.append({
            'commonName': _extract_name_attr(cc.subject, NameOID.COMMON_NAME) or cc.subject.rfc4514_string(),
            'issuer': _extract_name_attr(cc.issuer, NameOID.COMMON_NAME) or cc.issuer.rfc4514_string(),
            'isRoot': cc.subject == cc.issuer,
        })

    warnings = []
    if is_expired:
        warnings.append('Certificate is EXPIRED. PDF readers will flag signatures from expired certificates unless backed by a prior timestamp.')
    elif is_not_yet_valid:
        warnings.append('Certificate validity period has not started yet.')
    elif days_remaining <= 30:
        warnings.append(f'Certificate expires in {days_remaining} day(s).')
    if is_self_signed:
        warnings.append('Self-signed certificate detected: cryptographically valid and tamper-evident, but recipients must manually trust it (use an AATL / EUTL / CCA-licensed DSC for automatic green checkmark trust).')
    if key_type == 'RSA' and 0 < key_bits < 2048:
        warnings.append(f'Weak RSA key size ({key_bits}-bit). Minimum 2048-bit RSA or ECDSA P-256 is strongly recommended.')
    if key_usages and ('digitalSignature' not in key_usages and 'nonRepudiation' not in key_usages):
        warnings.append('Certificate KeyUsage does not explicitly list digitalSignature or nonRepudiation.')

    return {
        'commonName': subj_cn,
        'organization': subj_o,
        'organizationalUnit': subj_ou,
        'country': subj_c,
        'email': subj_email,
        'issuerCommonName': iss_cn,
        'issuerOrganization': iss_o,
        'serialNumber': format(cert.serial_number, 'X'),
        'validFrom': nb.strftime('%Y-%m-%d %H:%M UTC'),
        'validTo': na.strftime('%Y-%m-%d %H:%M UTC'),
        'isExpired': is_expired,
        'isNotYetValid': is_not_yet_valid,
        'daysRemaining': days_remaining,
        'isSelfSigned': is_self_signed,
        'keyType': key_type,
        'keyBits': key_bits,
        'signatureHash': sig_hash,
        'keyUsages': key_usages,
        'hasRevocationUrls': bool(ocsp_urls or crl_urls),
        'ocspUrls': ocsp_urls[:4],
        'crlUrls': crl_urls[:4],
        'chainCount': len(chain_info),
        'chainCertificates': chain_info,
        'warnings': warnings,
    }


def _load_key_and_certs_volatile(
    pfx_buf: bytearray = None,
    passphrase_buf: bytearray = None,
    cert_pem_buf: bytearray = None,
    key_pem_buf: bytearray = None,
    extra_chain_pem_buf: bytearray = None,
):
    """
    Load private key + signing certificate + CA chain strictly from volatile RAM buffers.
    NEVER touches disk. Returns (crypto_priv_key, crypto_cert, list_of_extra_crypto_certs).
    """
    pwd_bytes = bytes(passphrase_buf) if (passphrase_buf and len(passphrase_buf) > 0) else None
    extra_certs = []

    if pfx_buf and len(pfx_buf) > 0:
        # Verify ASN.1 DER SEQUENCE header (0x30) so non-PKCS12 files give an accurate format error
        if pfx_buf[0] != 0x30:
            raise ValueError('The uploaded file is not a valid PKCS#12 (.pfx/.p12) binary bundle (invalid DER/ASN.1 header).')
        try:
            priv_key, cert, add_certs = crypto_pkcs12.load_key_and_certificates(bytes(pfx_buf), pwd_bytes)
        except ValueError as exc:
            # Backward-compat retry: if passphrase had accidental leading/trailing whitespace (or .p12 was created
            # with stripped passphrase), retry once with trimmed bytes before rejecting!
            retried_ok = False
            if pwd_bytes is not None and pwd_bytes != pwd_bytes.strip():
                try:
                    priv_key, cert, add_certs = crypto_pkcs12.load_key_and_certificates(bytes(pfx_buf), pwd_bytes.strip())
                    retried_ok = True
                except ValueError:
                    retried_ok = False
            if not retried_ok:
                msg = str(exc)
                if not pwd_bytes:
                    raise ValueError('This PKCS#12 (.pfx/.p12) certificate requires a passphrase. Please enter the certificate password.')
                if 'Invalid password' in msg or 'PKCS12' in msg or 'MAC' in msg:
                    raise ValueError('Incorrect passphrase for this .pfx/.p12 certificate (passwords are case-sensitive; check Caps Lock or confirm you selected the right .p12 file).')
                raise ValueError(f'Could not load PKCS#12 certificate: {msg}')
        if priv_key is None or cert is None:
            raise ValueError('The uploaded .pfx/.p12 bundle does not contain both a private key and a signing certificate.')
        if add_certs:
            extra_certs.extend(add_certs)
    elif cert_pem_buf and key_pem_buf:
        certs_in = crypto_x509.load_pem_x509_certificates(bytes(cert_pem_buf))
        if not certs_in:
            raise ValueError('No X.509 certificate found in PEM file.')
        cert = certs_in[0]
        if len(certs_in) > 1:
            extra_certs.extend(certs_in[1:])
        try:
            priv_key = serialization.load_pem_private_key(bytes(key_pem_buf), password=pwd_bytes)
        except Exception:
            raise ValueError('Could not decrypt PEM private key. Check the passphrase or key format.')
    else:
        raise ValueError('Upload a PKCS#12 (.pfx / .p12) certificate or PEM certificate + private key.')

    if extra_chain_pem_buf and len(extra_chain_pem_buf) > 0:
        try:
            chain_loaded = crypto_x509.load_pem_x509_certificates(bytes(extra_chain_pem_buf))
            if chain_loaded:
                extra_certs.extend(chain_loaded)
        except Exception as exc_ch:
            raise ValueError(f'Invalid intermediate/CA chain PEM file: {exc_ch}')

    return priv_key, cert, extra_certs


def _build_pyhanko_simple_signer(priv_key, cert, extra_certs):
    """Convert in-memory cryptography objects into pyHanko SimpleSigner with full chain embedded."""
    cert_der = cert.public_bytes(serialization.Encoding.DER)
    asn1_cert = asn1_x509.Certificate.load(cert_der)

    key_der = bytearray(priv_key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    try:
        asn1_key = asn1_keys.PrivateKeyInfo.load(bytes(key_der))
    finally:
        _zero_bytearray(key_der)

    other_asn1 = []
    for ec_cert in (extra_certs or []):
        try:
            other_asn1.append(asn1_x509.Certificate.load(ec_cert.public_bytes(serialization.Encoding.DER)))
        except Exception:
            continue

    store = SimpleCertificateStore()
    if other_asn1:
        store.register_multiple(other_asn1)

    signer = signers.SimpleSigner(
        signing_cert=asn1_cert,
        signing_key=asn1_key,
        cert_registry=store,
        embed_roots=True,
    )
    return signer, asn1_cert, other_asn1


def get_cert_signing_status() -> dict:
    return {
        'success': True,
        'available': bool(CRYPTO_AVAILABLE and PYHANKO_AVAILABLE),
        'cryptographyAvailable': CRYPTO_AVAILABLE,
        'pyhankoAvailable': PYHANKO_AVAILABLE,
        'allowedHashAlgorithms': sorted(ALLOWED_HASH_ALGOS),
        'presetTsaUrls': PRESET_TSA_URLS,
    }


def inspect_certificate_payload(payload: dict) -> dict:
    """Validate and inspect a user's certificate in volatile RAM only (zero disk writes)."""
    if not CRYPTO_AVAILABLE:
        return {'success': False, 'error': 'cryptography package is not installed on the server.'}

    pfx_buf = None
    pwd_buf = None
    cert_pem_buf = None
    key_pem_buf = None
    chain_buf = None
    try:
        pfx_buf = _decode_b64_to_bytearray(payload.get('pfxBase64') or '')
        pwd_str = str(payload.get('passphrase') or '')
        pwd_buf = bytearray(pwd_str.encode('utf-8')) if pwd_str else bytearray()
        cert_pem_buf = _decode_b64_to_bytearray(payload.get('certPemBase64') or '')
        key_pem_buf = _decode_b64_to_bytearray(payload.get('keyPemBase64') or '')
        chain_buf = _decode_b64_to_bytearray(payload.get('chainPemBase64') or '')

        priv_key, cert, extra_certs = _load_key_and_certs_volatile(
            pfx_buf=pfx_buf,
            passphrase_buf=pwd_buf,
            cert_pem_buf=cert_pem_buf,
            key_pem_buf=key_pem_buf,
            extra_chain_pem_buf=chain_buf,
        )
        info = _summarize_x509_cert(cert, extra_certs)
        del priv_key
        return {'success': True, 'certificate': info}
    except ValueError as ve:
        return {'success': False, 'error': str(ve)}
    except Exception as exc:
        return {'success': False, 'error': f'Certificate inspection failed: {exc}'}
    finally:
        for b in (pfx_buf, pwd_buf, cert_pem_buf, key_pem_buf, chain_buf):
            _zero_bytearray(b)
        gc.collect()


def generate_test_certificate_p12(payload: dict) -> dict:
    """
    Generate a standards-compliant 2048-bit RSA SHA-256 self-signed PKCS#12 (.p12) test certificate
    in RAM for users to test PAdES signing/multi-signing locally before using a licensed CA DSC.
    """
    if not CRYPTO_AVAILABLE:
        return {'success': False, 'error': 'cryptography package is not installed on the server.'}

    pwd_buf = None
    try:
        cn = str(payload.get('commonName') or 'Test Signer').strip()[:80] or 'Test Signer'
        org = str(payload.get('organization') or 'Test Organization').strip()[:80]
        country = re.sub(r'[^A-Za-z]', '', str(payload.get('country') or 'IN').upper())[:2] or 'IN'
        email = str(payload.get('email') or '').strip()[:100]
        # Preserve exact passphrase characters (NEVER silently .strip() — prevents Inspect/Sign mismatch!)
        passphrase = str(payload.get('passphrase') or '')
        if len(passphrase) < 6:
            return {'success': False, 'error': 'Passphrase must be at least 6 characters long.'}
        validity_days = max(1, min(3650, int(payload.get('validityDays') or 365)))
        pwd_buf = bytearray(passphrase.encode('utf-8'))

        priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name_attrs = [
            crypto_x509.NameAttribute(NameOID.COUNTRY_NAME, country),
            crypto_x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
        if org:
            name_attrs.append(crypto_x509.NameAttribute(NameOID.ORGANIZATION_NAME, org))
        if email:
            name_attrs.append(crypto_x509.NameAttribute(NameOID.EMAIL_ADDRESS, email))
        subject = issuer = crypto_x509.Name(name_attrs)

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        builder = (
            crypto_x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(priv_key.public_key())
            .serial_number(crypto_x509.random_serial_number())
            .not_valid_before(now_utc - datetime.timedelta(minutes=5))
            .not_valid_after(now_utc + datetime.timedelta(days=validity_days))
            .add_extension(crypto_x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                crypto_x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=True,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                crypto_x509.ExtendedKeyUsage([
                    ExtendedKeyUsageOID.EMAIL_PROTECTION,
                    crypto_x509.ObjectIdentifier('1.2.840.113583.1.1.5'),  # Adobe Authentic Documents Trust
                ]),
                critical=False,
            )
            .add_extension(crypto_x509.SubjectKeyIdentifier.from_public_key(priv_key.public_key()), critical=False)
            .add_extension(crypto_x509.AuthorityKeyIdentifier.from_issuer_public_key(priv_key.public_key()), critical=False)
        )
        cert = builder.sign(private_key=priv_key, algorithm=hashes.SHA256())

        p12_bytes = crypto_pkcs12.serialize_key_and_certificates(
            name=cn.encode('utf-8'),
            key=priv_key,
            cert=cert,
            cas=None,
            encryption_algorithm=serialization.BestAvailableEncryption(bytes(pwd_buf)),
        )
        # Mandatory in-RAM round-trip self-verification: guarantee the generated .p12 decrypts cleanly!
        chk_key, chk_cert, _ = crypto_pkcs12.load_key_and_certificates(p12_bytes, bytes(pwd_buf))
        if chk_key is None or chk_cert is None or chk_cert.serial_number != cert.serial_number:
            raise RuntimeError('Generated PKCS#12 self-verification failed.')
        del chk_key, chk_cert

        info = _summarize_x509_cert(cert, [])
        safe_slug = re.sub(r'[^a-zA-Z0-9_-]+', '_', cn).strip('_')[:32] or 'test_signer'
        del priv_key
        return {
            'success': True,
            'filename': f"{safe_slug}_test_cert.p12",
            'mimeType': 'application/x-pkcs12',
            'p12Base64': base64.b64encode(p12_bytes).decode('ascii'),
            'certificate': info,
        }
    except Exception as exc:
        return {'success': False, 'error': f'Failed to generate test certificate: {exc}'}
    finally:
        _zero_bytearray(pwd_buf)
        gc.collect()


def _next_unique_signature_field_name(reader, requested_name: str = '') -> tuple:
    """
    Inspect existing PDF signature fields so multi-party signing NEVER collides
    with Signature1, Signature2, etc. Returns (field_name, existing_sig_count, has_no_changes_mdp).
    """
    existing_names = set()
    existing_sigs = []
    has_no_changes_lock = False
    try:
        existing_sigs = list(reader.embedded_signatures or [])
        for es in existing_sigs:
            if getattr(es, 'field_name', None):
                existing_names.add(str(es.field_name))
            try:
                sig_obj = es.sig_object
                refs = sig_obj.get('/Reference') or []
                for ref in refs:
                    ref_d = ref.get_object() if hasattr(ref, 'get_object') else ref
                    if str(ref_d.get('/TransformMethod', '')) == '/DocMDP':
                        tp = ref_d.get('/TransformParams')
                        tp_d = tp.get_object() if hasattr(tp, 'get_object') else tp
                        if tp_d and int(tp_d.get('/P', 2)) == 1:
                            has_no_changes_lock = True
            except Exception:
                pass
    except Exception:
        pass

    # Also inspect raw AcroForm field names to avoid name collisions with unsigned Sig fields
    try:
        acro = reader.root.get('/AcroForm')
        if acro:
            acro_d = acro.get_object() if hasattr(acro, 'get_object') else acro
            for fref in (acro_d.get('/Fields') or []):
                fd = fref.get_object() if hasattr(fref, 'get_object') else fref
                t_name = str(fd.get('/T', '') or '')
                if t_name:
                    existing_names.add(t_name)
    except Exception:
        pass

    clean_req = re.sub(r'[^a-zA-Z0-9_\-]', '_', str(requested_name or '').strip())[:48]
    if clean_req and clean_req not in existing_names:
        return clean_req, len(existing_sigs), has_no_changes_lock

    idx = len(existing_sigs) + 1
    while f'Signature{idx}' in existing_names:
        idx += 1
    return f'Signature{idx}', len(existing_sigs), has_no_changes_lock


def _compute_pdf_signature_box(reader, page_index: int, visual_cfg: dict) -> tuple:
    """
    Convert top-left canvas/page coordinates (or preset corner placement) into exact
    ISO 32000-1 bottom-left PDF /Rect (llx, lly, urx, ury).
    Critical rule: pdf_y = page_height - canvas_y.
    """
    pg_ref, _ = reader.find_page_for_modification(page_index)
    pg_dict = pg_ref.get_object() if hasattr(pg_ref, 'get_object') else pg_ref
    mb = None
    cur_node = pg_dict
    while cur_node is not None and mb is None:
        mb = cur_node.get('/CropBox') or cur_node.get('/MediaBox')
        if mb is None:
            parent_ref = cur_node.get('/Parent')
            cur_node = parent_ref.get_object() if hasattr(parent_ref, 'get_object') else parent_ref
    if hasattr(mb, 'get_object'):
        mb = mb.get_object()
    if not mb or len(mb) != 4:
        mb = [0, 0, 595.28, 841.89]
    x_min, y_min, x_max, y_max = [float(v) for v in mb]
    pw = max(72.0, x_max - x_min)
    ph = max(72.0, y_max - y_min)

    placement = str(visual_cfg.get('placement') or 'bottom-right').strip().lower()
    box_w = max(120.0, min(pw - 36.0, float(visual_cfg.get('width') or 210.0)))
    box_h = max(48.0, min(ph - 36.0, float(visual_cfg.get('height') or 68.0)))

    # If user explicitly placed a top-left canvas box [x0, y0, x1, y1], convert top-left -> bottom-left!
    canvas_rect = visual_cfg.get('canvasRect')
    if isinstance(canvas_rect, (list, tuple)) and len(canvas_rect) == 4:
        cx0, cy0, cx1, cy1 = [float(v) for v in canvas_rect]
        rx0, rx1 = min(cx0, cx1), max(cx0, cx1)
        ry0, ry1 = min(cy0, cy1), max(cy0, cy1)
        if (rx1 - rx0) >= 60.0 and (ry1 - ry0) >= 28.0:
            llx = max(x_min + 6.0, min(x_max - 66.0, x_min + rx0))
            urx = min(x_max - 6.0, max(llx + 60.0, x_min + rx1))
            lly = max(y_min + 6.0, min(y_max - 34.0, y_max - ry1))
            ury = min(y_max - 6.0, max(lly + 28.0, y_max - ry0))
            return (round(llx, 2), round(lly, 2), round(urx, 2), round(ury, 2))

    # Auto-offset vertically when multiple signatures share a page so Signature2 never covers Signature1
    stack_slot = int(visual_cfg.get('stackSlot') or 0)
    margin = 36.0
    slot_shift_y = stack_slot * (box_h + 10.0)

    if placement == 'bottom-left':
        llx = x_min + margin
        lly = y_min + margin + slot_shift_y
    elif placement == 'bottom-center':
        llx = x_min + (pw - box_w) * 0.5
        lly = y_min + margin + slot_shift_y
    elif placement == 'top-right':
        llx = x_max - margin - box_w
        lly = y_max - margin - box_h - slot_shift_y
    elif placement == 'top-left':
        llx = x_min + margin
        lly = y_max - margin - box_h - slot_shift_y
    else:  # bottom-right (default)
        llx = x_max - margin - box_w
        lly = y_min + margin + slot_shift_y

    llx = max(x_min + 12.0, min(x_max - box_w - 12.0, llx))
    lly = max(y_min + 12.0, min(y_max - box_h - 12.0, lly))
    return (round(llx, 2), round(lly, 2), round(llx + box_w, 2), round(lly + box_h, 2))


def sign_pdf_with_certificate(pdf_bytes: bytes, payload: dict) -> dict:
    """
    Digitally sign a PDF using pyHanko IncrementalPdfFileWriter (PAdES / ISO 32000-1/2).
    Private key bytes and passphrase exist ONLY in volatile RAM and are wiped in finally.
    """
    if not (CRYPTO_AVAILABLE and PYHANKO_AVAILABLE):
        return {
            'success': False,
            'error': 'Digital certificate signing is currently unavailable on this server. Please contact your administrator.',
        }
    if not pdf_bytes:
        return {'success': False, 'error': 'No PDF document bytes provided for signing.'}

    # 1. Enforce Principle 1: Modern SHA-256 / SHA-384 / SHA-512 only (reject SHA-1 / MD5!)
    md_algo = str(payload.get('hashAlgorithm') or 'sha256').strip().lower()
    if md_algo in FORBIDDEN_HASH_ALGOS or md_algo not in ALLOWED_HASH_ALGOS:
        return {
            'success': False,
            'error': f'Unsupported or insecure hash algorithm "{md_algo}". Only SHA-256, SHA-384, and SHA-512 are permitted.',
        }

    # 2. Validate TSA URL safely (SSRF protection)
    raw_tsa = str(payload.get('tsaUrl') or '').strip()
    tsa_preset = str(payload.get('tsaPreset') or '').strip().lower()
    if not raw_tsa and tsa_preset in PRESET_TSA_URLS:
        raw_tsa = PRESET_TSA_URLS[tsa_preset]
    tsa_url, tsa_err = _validate_tsa_url_safe(raw_tsa)
    if tsa_err:
        return {'success': False, 'error': tsa_err}

    use_pades = str(payload.get('standard') or 'pades').strip().lower() != 'pkcs7'
    enable_ltv = bool(payload.get('enableLtv', True))
    allow_offline_fallback = bool(payload.get('allowOfflineFallback', True))
    reason = str(payload.get('reason') or '').strip()[:200]
    location = str(payload.get('location') or '').strip()[:120]
    contact_info = str(payload.get('contactInfo') or '').strip()[:120]
    mdp_mode = str(payload.get('mdpMode') or 'approval').strip().lower()
    visible = bool(payload.get('visible', True))
    sig_page_idx = int(payload.get('pageIndex', 0) or 0)
    visual_cfg = payload.get('visual') if isinstance(payload.get('visual'), dict) else {}
    stamp_img_b64 = str(payload.get('signatureImageBase64') or '').strip()

    pfx_buf = None
    pwd_buf = None
    cert_pem_buf = None
    key_pem_buf = None
    chain_buf = None
    notices = []

    try:
        pfx_buf = _decode_b64_to_bytearray(payload.get('pfxBase64') or '')
        pwd_str = str(payload.get('passphrase') or '')
        pwd_buf = bytearray(pwd_str.encode('utf-8')) if pwd_str else bytearray()
        cert_pem_buf = _decode_b64_to_bytearray(payload.get('certPemBase64') or '')
        key_pem_buf = _decode_b64_to_bytearray(payload.get('keyPemBase64') or '')
        chain_buf = _decode_b64_to_bytearray(payload.get('chainPemBase64') or '')

        priv_key, cert, extra_certs = _load_key_and_certs_volatile(
            pfx_buf=pfx_buf,
            passphrase_buf=pwd_buf,
            cert_pem_buf=cert_pem_buf,
            key_pem_buf=key_pem_buf,
            extra_chain_pem_buf=chain_buf,
        )
        cert_summary = _summarize_x509_cert(cert, extra_certs)
        if cert_summary['isExpired'] and not bool(payload.get('allowExpired', False)):
            return {
                'success': False,
                'error': f"Signing certificate expired on {cert_summary['validTo']}. Renew your certificate before signing.",
            }

        signer, asn1_cert, other_asn1 = _build_pyhanko_simple_signer(priv_key, cert, extra_certs)
        del priv_key

        # Inspect existing PDF structure & signatures via PdfFileReader (strict=False handles real-world PDFs)
        probe_reader = PdfFileReader(io.BytesIO(pdf_bytes), strict=False)
        total_pages = int(probe_reader.root['/Pages']['/Count'])
        sig_page_idx = max(0, min(max(0, total_pages - 1), sig_page_idx))

        field_name, existing_sig_count, has_no_changes_lock = _next_unique_signature_field_name(
            probe_reader,
            payload.get('fieldName') or '',
        )
        if has_no_changes_lock:
            return {
                'success': False,
                'error': 'This document is locked by an author certification (DocMDP: No Changes Allowed). Additional signatures are prohibited.',
            }

        # Enforce Principle 6: DocMDP certification is only valid for the FIRST signature;
        # subsequent co-signers always append Approval signatures so prior signatures stay valid!
        certify = False
        docmdp_perm = MDPPerm.FILL_FORMS
        if existing_sig_count == 0:
            if mdp_mode == 'certify_no_changes':
                certify = True
                docmdp_perm = MDPPerm.NO_CHANGES
            elif mdp_mode == 'certify_fill_forms':
                certify = True
                docmdp_perm = MDPPerm.FILL_FORMS
            elif mdp_mode == 'certify_annotate':
                certify = True
                docmdp_perm = MDPPerm.ANNOTATE
        elif mdp_mode.startswith('certify'):
            notices.append('Document already contains a prior signature — appended as an Approval co-signature so earlier signatures stay cryptographically valid.')

        # Compute visible signature box (with exact top-left -> bottom-left PDF /Rect conversion!)
        sig_box = None
        if visible:
            v_cfg = dict(visual_cfg)
            v_cfg.setdefault('stackSlot', existing_sig_count)
            sig_box = _compute_pdf_signature_box(probe_reader, sig_page_idx, v_cfg)

        # Build crisp visual stamp appearance (opaque executive card + optional full-opacity handwritten graphic)
        stamp_style = None
        css_sig_rect = None
        if visible and sig_box is not None:
            box_w_pt = max(120.0, float(sig_box[2]) - float(sig_box[0]))
            box_h_pt = max(48.0, float(sig_box[3]) - float(sig_box[1]))
            # Also compute top-left CSS rect so the frontend can immediately highlight & jump to the signature
            try:
                pg_ref_c, _ = probe_reader.find_page_for_modification(sig_page_idx)
                pg_d_c = pg_ref_c.get_object() if hasattr(pg_ref_c, 'get_object') else pg_ref_c
                mb_c = pg_d_c.get('/CropBox') or pg_d_c.get('/MediaBox') or [0, 0, 595.28, 841.89]
                if hasattr(mb_c, 'get_object'):
                    mb_c = mb_c.get_object()
                ph_c = float(mb_c[3]) - float(mb_c[1])
                css_sig_rect = [
                    round(float(sig_box[0]) - float(mb_c[0]), 2),
                    round(ph_c - (float(sig_box[3]) - float(mb_c[1])), 2),
                    round(float(sig_box[2]) - float(mb_c[0]), 2),
                    round(ph_c - (float(sig_box[1]) - float(mb_c[1])), 2),
                ]
            except Exception:
                css_sig_rect = None

            signer_display = cert_summary['commonName']
            stamp_lines = [f"Digitally signed by {signer_display}"]
            if cert_summary.get('organization'):
                stamp_lines.append(f"Org: {cert_summary['organization'][:34]}")
            if reason:
                stamp_lines.append(f"Reason: {reason[:36]}")
            if location:
                stamp_lines.append(f"Location: {location[:34]}")
            stamp_lines.append("Date: %(ts)s")
            stamp_text = "\n".join(stamp_lines)

            bg_content = None
            has_handwritten_graphic = False
            card_pil, has_handwritten_graphic = _build_signature_stamp_card(box_w_pt, box_h_pt, stamp_img_b64)
            if card_pil is not None:
                try:
                    bg_content = PdfImage(card_pil)
                except Exception as exc_im:
                    LOGGER.warning("Signature stamp card image skipped: %s", exc_im)

            left_margin_pt = max(10, int(round(box_w_pt * 0.45))) if has_handwritten_graphic else 10
            stamp_font_sz = 7 if has_handwritten_graphic else 8
            stamp_style = TextStampStyle(
                stamp_text=stamp_text,
                timestamp_format='%Y-%m-%d %H:%M UTC',
                border_width=1,
                border_color=(0.06, 0.46, 0.43),
                background=bg_content,
                background_opacity=1.0,
                text_box_style=TextBoxStyle(font_size=stamp_font_sz),
                inner_content_layout=SimpleBoxLayoutRule(
                    x_align=AxisAlignment.ALIGN_MIN,
                    y_align=AxisAlignment.ALIGN_MID,
                    margins=Margins(left=left_margin_pt, right=6, top=4, bottom=4),
                ),
            )

        subfilter_enum = SigSeedSubFilter.PADES if use_pades else SigSeedSubFilter.ADOBE_PKCS7_DETACHED

        def _execute_sign_attempt(use_tsa: bool, use_ltv: bool) -> bytes:
            in_stream = io.BytesIO(pdf_bytes)
            writer = IncrementalPdfFileWriter(in_stream, strict=False)
            if payload.get('password'):
                try:
                    writer.encrypt_handler  # check if encrypted
                except Exception:
                    pass

            field_spec = SigFieldSpec(
                sig_field_name=field_name,
                on_page=sig_page_idx,
                box=sig_box,
                visible_sig_settings=VisibleSigSettings(rotate_with_page=True, scale_with_page_zoom=True, print_signature=True),
            )
            append_signature_field(writer, field_spec)

            ts_client = timestamps.HTTPTimeStamper(tsa_url, timeout=8) if (use_tsa and tsa_url) else None

            vc = None
            if use_ltv:
                roots = _load_certifi_asn1_roots()
                # Include user-provided root certs from chain so private/national CAs can also build LTV chain
                for c_extra in other_asn1:
                    if c_extra.subject == c_extra.issuer:
                        roots.append(c_extra)
                vc = ValidationContext(
                    trust_roots=roots or None,
                    other_certs=other_asn1 or None,
                    allow_fetching=True,
                    revocation_mode='soft-fail',
                )

            sig_meta = signers.PdfSignatureMetadata(
                field_name=field_name,
                md_algorithm=md_algo,
                subfilter=subfilter_enum,
                reason=reason or None,
                location=location or None,
                contact_info=contact_info or None,
                name=cert_summary['commonName'],
                certify=certify,
                docmdp_permissions=docmdp_perm,
                embed_validation_info=bool(use_ltv and use_pades),
                use_pades_lta=bool(use_ltv and use_pades and ts_client is not None),
                validation_context=vc,
            )

            pdf_signer = signers.PdfSigner(
                signature_meta=sig_meta,
                signer=signer,
                timestamper=ts_client,
                stamp_style=stamp_style,
            )
            out_buf = io.BytesIO()
            pdf_signer.sign_pdf(writer, output=out_buf)
            return out_buf.getvalue()

        # Execute signing with transparent PAdES-B-LTA -> PAdES-B-T -> PAdES-B-B fallback if offline / self-signed
        tsa_applied = False
        ltv_embedded = False
        signed_bytes = None

        want_tsa = bool(tsa_url)
        want_ltv = bool(enable_ltv and use_pades and want_tsa and not cert_summary['isSelfSigned'])
        if enable_ltv and cert_summary['isSelfSigned']:
            notices.append('LTV revocation embedding skipped for self-signed certificate (no public OCSP/CRL authority).')

        if want_ltv:
            try:
                signed_bytes = _execute_sign_attempt(use_tsa=True, use_ltv=True)
                tsa_applied = True
                ltv_embedded = True
            except Exception as ex_lta:
                LOGGER.info("PAdES-LTA fallback to PAdES-B-T: %s", ex_lta)
                notices.append(f'LTV revocation fetch unavailable ({type(ex_lta).__name__}); signed with RFC 3161 TSA timestamp instead.')

        if signed_bytes is None and want_tsa:
            try:
                signed_bytes = _execute_sign_attempt(use_tsa=True, use_ltv=False)
                tsa_applied = True
            except Exception as ex_ts:
                if not allow_offline_fallback:
                    return {'success': False, 'error': f'RFC 3161 TSA timestamping failed ({tsa_url}): {ex_ts}'}
                LOGGER.info("TSA unreachable, falling back to offline PAdES-B-B: %s", ex_ts)
                notices.append(f'RFC 3161 TSA ({tsa_url}) was unreachable from this server; signed offline using system UTC time.')

        if signed_bytes is None:
            signed_bytes = _execute_sign_attempt(use_tsa=False, use_ltv=False)

        if use_pades:
            pades_level = 'PAdES-B-LTA' if (ltv_embedded and tsa_applied) else ('PAdES-B-T' if tsa_applied else 'PAdES-B-B')
        else:
            pades_level = 'PKCS#7 + TSA' if tsa_applied else 'PKCS#7 Detached'

        return {
            'success': True,
            'updatedPdfBase64': base64.b64encode(signed_bytes).decode('ascii'),
            'fieldName': field_name,
            'signatureIndex': existing_sig_count + 1,
            'standard': pades_level,
            'subFilter': str(subfilter_enum.value),
            'hashAlgorithm': md_algo.upper(),
            'tsaApplied': tsa_applied,
            'tsaUrl': tsa_url if tsa_applied else '',
            'ltvEmbedded': ltv_embedded,
            'certified': certify,
            'mdpMode': mdp_mode if certify else 'approval',
            'visible': visible,
            'pageIndex': sig_page_idx,
            'rect': css_sig_rect,
            'handwrittenGraphicApplied': bool(visible and sig_box is not None and bool(stamp_img_b64)),
            'signerCommonName': cert_summary['commonName'],
            'signerOrganization': cert_summary['organization'],
            'issuerCommonName': cert_summary['issuerCommonName'],
            'isSelfSigned': cert_summary['isSelfSigned'],
            'chainEmbeddedCount': cert_summary['chainCount'] + 1,
            'notices': notices,
        }
    except ValueError as ve:
        return {'success': False, 'error': str(ve)}
    except Exception as exc:
        LOGGER.error("Certificate PDF signing error: %s", exc)
        return {'success': False, 'error': f'Digital signing failed: {exc}'}
    finally:
        for b in (pfx_buf, pwd_buf, cert_pem_buf, key_pem_buf, chain_buf):
            _zero_bytearray(b)
        gc.collect()


def verify_pdf_signatures(pdf_bytes: bytes, extra_trust_pem: str = '') -> dict:
    """
    Cryptographically verify ALL digital signatures embedded in a PDF document.
    Checks /ByteRange integrity (tamper detection), PKCS#7/PAdES validity, multi-revision
    coverage, RFC 3161 timestamp, /DSS LTV store presence, and CA trust status.
    """
    if not (CRYPTO_AVAILABLE and PYHANKO_AVAILABLE):
        return {'success': False, 'error': 'Digital signature verification is currently unavailable on this server. Please contact your administrator.'}
    # Suppress verbose internal pyHanko tracebacks for expected self-signed cert path misses
    for _lnm in ('pyhanko.sign.validation', 'pyhanko.sign.diff_analysis', 'pyhanko_certvalidator'):
        logging.getLogger(_lnm).setLevel(logging.CRITICAL)
    if not pdf_bytes:
        return {'success': False, 'error': 'No PDF document bytes provided.'}

    try:
        reader = PdfFileReader(io.BytesIO(pdf_bytes), strict=False)
        has_dss = '/DSS' in reader.root
        embedded = list(reader.embedded_signatures or [])
        if not embedded:
            return {
                'success': True,
                'signed': False,
                'signatureCount': 0,
                'hasDss': has_dss,
                'allIntact': True,
                'signatures': [],
            }

        roots = _load_certifi_asn1_roots()
        if extra_trust_pem:
            try:
                for _, _, der_b in asn1_pem.unarmor(extra_trust_pem.encode('utf-8'), multiple=True):
                    roots.append(asn1_x509.Certificate.load(der_b))
            except Exception:
                pass

        vc = ValidationContext(
            trust_roots=roots or None,
            allow_fetching=False,
            revocation_mode='soft-fail',
        )

        # Map page indirect object ref -> (pageIndex, pageHeight) for jump-to-signature coordinates
        page_ref_map = {}
        try:
            def _walk_pages(node, out_list):
                d = node.get_object() if hasattr(node, 'get_object') else node
                t = str(d.get('/Type', ''))
                if t == '/Page':
                    out_list.append((node, d))
                elif '/Kids' in d:
                    for k in d['/Kids']:
                        _walk_pages(k, out_list)
            pg_nodes = []
            _walk_pages(reader.root['/Pages'], pg_nodes)
            for idx_p, (ref_p, dict_p) in enumerate(pg_nodes):
                mb = dict_p.get('/CropBox') or dict_p.get('/MediaBox') or [0, 0, 595.28, 841.89]
                ph = float(mb[3]) - float(mb[1])
                if hasattr(ref_p, 'idnum'):
                    page_ref_map[ref_p.idnum] = (idx_p, ph)
        except Exception:
            pass

        results = []
        all_intact = True

        for sig in embedded:
            sig_obj = sig.sig_object
            field_name = str(sig.field_name or 'Signature')
            subfilter = str(sig_obj.get('/SubFilter', '') or '')
            reason = str(sig_obj.get('/Reason', '') or '')
            location = str(sig_obj.get('/Location', '') or '')

            # Locate visual widget page & convert bottom-left PDF /Rect back to top-left CSS coords
            sig_page_idx = 0
            css_rect = None
            try:
                sig_field = sig.sig_field
                p_ref = sig_field.get('/P')
                if p_ref is not None and hasattr(p_ref, 'idnum') and p_ref.idnum in page_ref_map:
                    sig_page_idx, ph_pg = page_ref_map[p_ref.idnum]
                else:
                    ph_pg = 841.89
                raw_rect = sig_field.get('/Rect')
                if raw_rect and len(raw_rect) == 4:
                    llx, lly, urx, ury = [float(v) for v in raw_rect]
                    if abs(urx - llx) >= 2.0 and abs(ury - lly) >= 2.0:
                        css_rect = [round(llx, 2), round(ph_pg - ury, 2), round(urx, 2), round(ph_pg - lly, 2)]
            except Exception:
                pass

            try:
                status = validate_pdf_signature(sig, signer_validation_context=vc)
                intact = bool(status.intact)
                valid = bool(status.valid)
                trusted = bool(status.trusted)
                if not (intact and valid):
                    all_intact = False

                signer_cert = status.signing_cert
                c_cn = ''
                c_org = ''
                c_iss = ''
                c_serial = ''
                is_self_signed = False
                if signer_cert is not None:
                    try:
                        c_cn = str(signer_cert.subject.native.get('common_name') or signer_cert.subject.human_friendly)
                        c_org = str(signer_cert.subject.native.get('organization_name') or '')
                        c_iss = str(signer_cert.issuer.native.get('common_name') or signer_cert.issuer.human_friendly)
                        c_serial = format(signer_cert.serial_number, 'X')
                        is_self_signed = (signer_cert.subject == signer_cert.issuer)
                    except Exception:
                        pass

                ts_status = getattr(status, 'timestamp_validity', None)
                ts_applied = bool(ts_status is not None and getattr(ts_status, 'intact', False))
                ts_time = ''
                if ts_status is not None and getattr(ts_status, 'timestamp', None):
                    ts_time = ts_status.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')

                sign_time = ''
                if getattr(status, 'signer_reported_dt', None):
                    sign_time = status.signer_reported_dt.strftime('%Y-%m-%d %H:%M:%S UTC')
                elif ts_time:
                    sign_time = ts_time

                cov_name = str(getattr(status.coverage, 'name', '') or '')
                mod_name = str(getattr(status.modification_level, 'name', '') or '') if getattr(status, 'modification_level', None) else ''
                md_algo = str(getattr(status, 'md_algorithm', '') or '').upper()

                if not intact or not valid:
                    verdict = 'INVALID — Document has been altered after signing or signature is corrupted.'
                elif trusted:
                    verdict = 'VALID & TRUSTED — Document is intact and signer certificate chains to a trusted CA.'
                elif is_self_signed:
                    verdict = 'INTACT (Self-Signed) — Cryptographically untampered; signed with a self-signed certificate.'
                else:
                    verdict = 'INTACT (Unverified Root) — Cryptographically untampered; CA root not in default server trust list (e.g. AATL/CCA root).'

                results.append({
                    'fieldName': field_name,
                    'signerName': c_cn or str(sig_obj.get('/Name', '') or 'Unknown Signer'),
                    'signerOrganization': c_org,
                    'issuerName': c_iss,
                    'serialNumber': c_serial,
                    'isSelfSigned': is_self_signed,
                    'intact': intact,
                    'valid': valid,
                    'trusted': trusted,
                    'subFilter': subfilter,
                    'mdAlgorithm': md_algo,
                    'coverage': cov_name,
                    'modificationLevel': mod_name,
                    'signingTime': sign_time,
                    'timestamped': ts_applied,
                    'timestampTime': ts_time,
                    'hasDss': has_dss,
                    'reason': reason,
                    'location': location,
                    'pageIndex': sig_page_idx,
                    'rect': css_rect,
                    'verdict': verdict,
                })
            except Exception as ex_val:
                all_intact = False
                results.append({
                    'fieldName': field_name,
                    'signerName': str(sig_obj.get('/Name', '') or 'Unknown'),
                    'intact': False,
                    'valid': False,
                    'trusted': False,
                    'subFilter': subfilter,
                    'reason': reason,
                    'location': location,
                    'pageIndex': sig_page_idx,
                    'rect': css_rect,
                    'verdict': f'Verification error: {ex_val}',
                })

        return {
            'success': True,
            'signed': True,
            'signatureCount': len(results),
            'hasDss': has_dss,
            'allIntact': all_intact,
            'signatures': results,
        }
    except Exception as exc:
        return {'success': False, 'error': f'Signature verification failed: {exc}'}


# ==============================================================================
# HTTP ROUTE DISPATCHER (CALLED FROM server.py — STRICT ZERO CREDENTIAL LOGGING)
# ==============================================================================

def _send_json_response(handler, status_code: int, data: dict):
    import json
    body = json.dumps(data).encode('utf-8')
    handler.send_response(status_code)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def handle_post_route(handler, content_length: int, verified_sid: str = None, append_action_fn=None, pre_parsed_payload: dict = None) -> bool:
    """
    Dispatch /api/cert/* endpoints.
    Security guarantee: .pfx/.p12 bytes, private key PEM bytes, and passphrases are NEVER
    written to disk, NEVER passed to logs/audit ledger, and are scrubbed from payload dict in finally.
    """
    import json
    path = handler.path.split('?', 1)[0]
    if path not in CERT_ROUTES:
        return False

    payload = None
    try:
        if pre_parsed_payload is not None:
            payload = pre_parsed_payload
        else:
            raw_body = handler.rfile.read(content_length) if content_length > 0 else b'{}'
            payload = json.loads(raw_body.decode('utf-8')) if raw_body else {}
    except Exception as exc:
        _send_json_response(handler, 400, {'success': False, 'error': f'Invalid JSON payload: {exc}'})
        return True

    def _audit(action_code: str, details: str, page_idx: int = 0):
        try:
            if verified_sid and callable(append_action_fn):
                append_action_fn(verified_sid, action_code, details, page_index=int(page_idx or 0), source='server_cert_sign')
        except Exception:
            pass

    def _resolve_pdf_bytes_from_payload(pl: dict) -> bytes:
        b64 = pl.get('pdf_base64') or pl.get('pdfBase64') or ''
        if b64:
            raw = str(b64).strip()
            if ',' in raw and raw.startswith('data:'):
                raw = raw.split(',', 1)[1]
            return base64.b64decode(raw)
        req_doc_id = pl.get('docId')
        if req_doc_id and verified_sid:
            try:
                import streaming_store
                _, abs_p, _ = streaming_store.assemble_document_to_file(verified_sid, req_doc_id, password=pl.get('password'))
                with open(abs_p, 'rb') as fp:
                    return fp.read()
            except Exception:
                pass
        return b''

    try:
        if path == '/api/cert/status':
            res = get_cert_signing_status()
        elif path == '/api/cert/inspect':
            res = inspect_certificate_payload(payload)
        elif path == '/api/cert/generate-test':
            res = generate_test_certificate_p12(payload)
            if res.get('success'):
                _audit('CERT_TEST_GENERATED', f"Generated self-signed test PKCS#12 certificate for {res['certificate'].get('commonName', 'Test Signer')}")
        elif path == '/api/cert/verify':
            pdf_b = _resolve_pdf_bytes_from_payload(payload)
            res = verify_pdf_signatures(pdf_b, extra_trust_pem=str(payload.get('extraTrustPem') or ''))
        elif path == '/api/cert/sign':
            pdf_b = _resolve_pdf_bytes_from_payload(payload)
            res = sign_pdf_with_certificate(pdf_b, payload)
            if res.get('success'):
                meta_msg = (
                    f"Digitally signed PDF ({res.get('fieldName')}, {res.get('standard')}, "
                    f"{res.get('hashAlgorithm')}, Signer: {res.get('signerCommonName')}, "
                    f"TSA={res.get('tsaApplied')}, LTV={res.get('ltvEmbedded')})"
                )
                handler.log_event('SUCCESS', 'CERT_SIGN_PDF', meta_msg)
                _audit('CERT_SIGN_PDF', meta_msg, page_idx=int(res.get('pageIndex', 0) or 0))
            else:
                handler.log_event('WARNING', 'CERT_SIGN_FAIL', f"Certificate signing rejected: {res.get('error', 'unknown')}")
        else:
            return False

        status_code = 200 if res.get('success') else 400
        _send_json_response(handler, status_code, res)
        return True
    except Exception as exc:
        LOGGER.error("Certificate route %s error: %s", path, exc)
        _send_json_response(handler, 500, {'success': False, 'error': 'Internal certificate signing error.'})
        return True
    finally:
        # Immediately purge all sensitive credential keys from request payload dict in RAM
        if isinstance(payload, dict):
            for _sk in ('pfxBase64', 'passphrase', 'keyPemBase64', 'certPemBase64', 'password'):
                if _sk in payload:
                    payload[_sk] = ''
                    del payload[_sk]
        gc.collect()

