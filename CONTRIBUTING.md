# Contributing to PDF Master Editor Pro

Thank you for testing and contributing to **PDF Master Editor Pro (`v0.2`)**! Feedback from real-world PDFs is the fastest way to make this self-hosted studio better for everyone. Contributions are accepted under this repository's **GNU AGPL-3.0** license (see [LICENSE](LICENSE) and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)).

## How You Can Help

1. **Try It on Real Documents:** Test large-file streaming (up to 2 GB), direct Edit Text & reflow, Select & Move, PAdES Certificate Signing, Forms Studio, Office/PDF-A conversions, Offline OCR, and responsive mobile/tablet/wide-screen layouts.
2. **Share Feedback or Report Bugs:** Use our GitHub Issue templates (`Bug Report` or `Feature Request`) and include your OS, browser, Python version, and steps to reproduce. *(Please do not attach confidential PDFs — use a redacted or dummy sample instead.)*
3. **Submit Pull Requests:**
   - Fork the repo and create a descriptive branch (`git checkout -b fix/short-description`).
   - Keep code clean, readable, and free of third-party brand trademarks or hard-coded local paths.
   - Verify syntax and security before opening a PR:
     ```bash
     python -m py_compile server.py streaming_store.py streaming_routes.py pdf_sanitizer.py job_sandbox.py commercial_features.py office_suite_engine.py layout_container_engine.py compress_pdf.py cert_signing.py print_engine.py doc_properties.py download_free_fonts.py security_scanner.py
     node --check js/app.js && node --check js/commercial-features.js && node --check js/office-suite.js && node --check js/streaming-memory-manager.js && node --check js/form-builder.js && node --check js/cert-signing.js && node --check js/print-studio.js
     python security_scanner.py
     ```
   - Ensure `security_scanner.py` reports `PASS | HIGH=0 MEDIUM=0`.

## Coding Guidelines

- **Pure-CPU, Zero-Cloud Architecture:** Avoid introducing mandatory cloud APIs or GPU-only dependencies so the app runs smoothly on laptops, Docker containers, and modest Ubuntu servers.
- **Undo/Redo & Auditability:** Every document mutation should support exact Undo/Redo (`Ctrl+Z` / `Ctrl+Y`) and append a deterministic entry to the shared **Audit Ledger**.
- **Security First:** Validate all user inputs (`js/input-validator.js` + backend checks), preserve HMAC session/CSRF protections, keep signing keys strictly in RAM, and never leak raw file paths or personal data.
- **License Hygiene:** Never add third-party libraries incompatible with **GNU AGPL-3.0**, and always document new dependencies in `NOTICE` and `THIRD_PARTY_LICENSES.md`.
