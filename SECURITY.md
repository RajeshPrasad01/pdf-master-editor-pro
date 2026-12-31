# Security Policy

## Supported Versions

Security fixes and dependency patches are actively maintained on the latest minor release:

| Version | Supported |
| --- | --- |
| `v0.2.x` (Latest) | Yes |
| `v0.1.x` | Security critical fixes only (upgrade to `v0.2.x` recommended) |
| `< v0.1.0` | No |

---

## Reporting a Vulnerability (Private Disclosure)

Please **do not** open a public GitHub Issue for security vulnerabilities, authentication bypasses, PDF parsing exploits, or certificate signing flaws.

Instead, report vulnerabilities privately using **GitHub Private Vulnerability Reporting**:

1. Submit a confidential report directly at **[https://github.com/RajeshPrasad01/pdf-master-editor-pro/security/advisories/new](https://github.com/RajeshPrasad01/pdf-master-editor-pro/security/advisories/new)** (or open the **[Security](https://github.com/RajeshPrasad01/pdf-master-editor-pro/security)** tab -> **Advisories** -> **Report a vulnerability**).
2. Include a clear description, reproduction steps (or sanitized sample PDF), affected version, and potential impact.

### Response Timeline
- **Acknowledgment:** Within 48 hours of submission.
- **Initial triage & severity assessment (CVSS):** Within 5 business days.
- **Coordinated fix & GitHub Security Advisory publication:** Target 14–30 days depending on severity, crediting the reporter unless anonymity is requested.

---

## Built-In Security Architecture (`v0.2`)

PDF Master Editor Pro is designed for self-hosted, zero-cloud-leakage deployments:

- **Zero External Document Uploads:** All PDF rendering, OCR, PII detection, redaction, form creation, Office conversion, and signing execute locally on your machine or private server.
- **Active PDF Script & Payload Sanitizer (`pdf_sanitizer.py`):** Scans uploaded PDFs for embedded `/JavaScript`, `/JS`, `/OpenAction`, `/AA`, `/Launch`, and `/RichMedia` triggers before processing.
- **RAM-Only Certificate Key Handling (`cert_signing.py`):** `.p12`/`.pfx` bundles, PEM private keys, and passphrases are never written to disk or audit logs and are explicitly zero-wiped from memory after signing.
- **SSRF & Hash Hardening:** RFC 3161 TSA URLs block loopback/private/link-local IP resolution; weak signing hashes (`MD5`, `SHA-1`) are strictly rejected (`SHA-256` / `SHA-384` / `SHA-512` only).
- **Strict Input Validation (`js/input-validator.js` + Server Guards):** Custom page ranges, form fields, headers/footers, and print settings reject unsafe scripts, out-of-range numbers, and malformed expressions before execution.
- **Per-Session Isolation & Process Sandboxing (`job_sandbox.py`):** Multi-user deployments enforce HMAC session authentication, per-IP rate limiting, session storage quotas, idle TTL cleanup, and isolated subprocess memory/time caps for heavy operations.
- **Destructive Physical Redaction & Local PII Detection:** Redacted text streams are permanently purged via full-rebuild stream cleanup rather than merely covered by black rectangles; local PII scanning validates candidates offline with Luhn and Verhoeff checksums.
