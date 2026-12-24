# Contributing to PDF Master Editor Pro

Thank you for testing and contributing to **PDF Master Editor Pro (`v0.1`)**! Feedback from real-world PDFs is the fastest way to make this tool better for everyone. Contributions are accepted under this repository's **GNU AGPL-3.0** license (see `LICENSE` and `THIRD_PARTY_LICENSES.md`).

## How You Can Help

1. **Try It on Real Documents:** Test Edit Text, OCR, Word/Excel exports, tables, and mobile/tablet layouts on your own PDFs.
2. **Share Feedback or Report Bugs:** Use our GitHub Issue templates (`Bug Report` or `Feature Request`) and include your OS, browser, and steps to reproduce. *(Please do not attach confidential PDFs — use a redacted or dummy sample instead.)*
3. **Submit Pull Requests:**
   - Fork the repo and create a descriptive branch (`git checkout -b fix/short-description`).
   - Keep code clean, readable, and comments concise (one line where helpful).
   - Verify before opening a PR:
     ```bash
     python -m py_compile server.py commercial_features.py compress_pdf.py
     node --check js/app.js && node --check js/inline-text-editor.js
     python security_scanner.py
     ```
   - Ensure `security_scanner.py` reports `PASS | HIGH=0 MEDIUM=0`.

## Coding Guidelines
- Pure-CPU, self-hosted design: avoid introducing heavy cloud APIs or mandatory GPU/ML dependencies so the app continues to run smoothly on everyday laptops and small Ubuntu servers.
- Every document mutation should support **Undo/Redo** and write a clean entry to the **Audit Ledger**.
- Keep security first: validate inputs, preserve session/CSRF protections, and never leak raw file paths or personal data.
