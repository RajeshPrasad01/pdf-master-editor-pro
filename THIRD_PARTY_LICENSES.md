# Third-Party Licenses & Vendor Attribution

> **User Agreement Notice:** By downloading, self-hosting, or using **PDF Master Editor Pro**, you agree to abide by this project's **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** as well as the respective licensing terms of each third-party software and font provider listed below. Because upstream license pages may be updated by their vendors over time, please refer directly to each vendor's official license page via the links below.

*(Where required by Apache 2.0, MIT, or SIL OFL-1.1 for files directly redistributed inside this repository, the original copyright and license notices are also kept alongside those bundled files in `js/vendor/`, `fonts/`, and `css/fonts/`.)*

---

## 1. Core Application & Copyleft Engine

| Component | Usage | License | Official Vendor License Page |
|---|---|---|---|
| **PDF Master Editor Pro** | Application source & Docker image | **GNU AGPL-3.0** | [LICENSE](LICENSE) · [GNU AGPL-3.0 (FSF)](https://www.gnu.org/licenses/agpl-3.0.en.html) |
| **PyMuPDF (MuPDF)** | Core Python PDF engine (`requirements.txt` & Docker) | **GNU AGPL-3.0** *(or Artifex Commercial)* | [PyMuPDF COPYING](https://github.com/pymupdf/PyMuPDF/blob/main/COPYING) · [Artifex Licensing](https://artifex.com/licensing/) |

---

## 2. Bundled Frontend Libraries & Fonts (Redistributed in Repo)

| Component | Path in Repo | License | Alongside Notice | Official Vendor License Page |
|---|---|---|---|---|
| **Mozilla PDF.js** | `js/vendor/pdf.min.js`, `pdf.worker.min.js` | **Apache-2.0** | [LICENSE-PDFJS-APACHE-2.0.txt](js/vendor/LICENSE-PDFJS-APACHE-2.0.txt) | [Mozilla PDF.js License](https://github.com/mozilla/pdf.js/blob/master/LICENSE) |
| **Fabric.js (v5.3.0)** | `js/vendor/fabric.min.js` | **MIT** | [LICENSE-FABRIC-MIT.txt](js/vendor/LICENSE-FABRIC-MIT.txt) | [Fabric.js License](https://github.com/fabricjs/fabric.js/blob/master/LICENSE) |
| **pdf-lib** | `js/vendor/pdf-lib.min.js` | **MIT** | [LICENSE-PDFLIB-MIT.txt](js/vendor/LICENSE-PDFLIB-MIT.txt) | [pdf-lib License](https://github.com/Hopding/pdf-lib/blob/master/LICENSE.md) |
| **Carlito & Lato Fonts** | `fonts/*.ttf` | **SIL OFL-1.1** | [fonts/OFL.txt](fonts/OFL.txt) | [SIL Open Font License](https://openfontlicense.org/) |
| **Montserrat, Poppins, Source Sans 3** | `css/fonts/*.woff2` | **SIL OFL-1.1** | [css/fonts/OFL.txt](css/fonts/OFL.txt) | [SIL Open Font License](https://openfontlicense.org/) |

---

## 3. External Python & System Dependencies (Installed by User or Bundled in Docker)

| Component | Usage | License | Official Vendor License Page |
|---|---|---|---|
| **Tesseract OCR** (`tesseract-ocr`, `eng`, `hin`) | Offline English & Hindi OCR CLI | **Apache-2.0** | [Tesseract License](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE) |
| **QPDF** (`qpdf`) | Phase 3 Fast Web View linearization CLI | **Apache-2.0** | [QPDF License](https://github.com/qpdf/qpdf/blob/main/LICENSE.txt) |
| **LibreOffice** (`soffice`, *optional host CLI*) | Optional legacy `.doc`/`.xls`/`.ppt`/ODF/RTF conversion if installed on host (not bundled) | **MPL-2.0** | [LibreOffice License](https://www.libreoffice.org/about-us/licenses/) |
| **OpenCV** (`opencv-python-headless`) | Image deskew & quality enhancement | **Apache-2.0** *(wrapper: MIT)* | [OpenCV License](https://opencv.org/license/) |
| **Pillow** | Image encoding, cropping & resizing | **MIT-CMU** | [Pillow License](https://github.com/python-pillow/Pillow/blob/main/LICENSE) |
| **openpyxl** | Styled Tables-Only Excel (`.xlsx`) export | **MIT** | [openpyxl License](https://foss.heptapod.net/openpyxl/openpyxl/-/blob/branch/default/LICENCE.rst) |
| **python-docx** | Word (`.docx`) document export & import | **MIT** | [python-docx License](https://github.com/python-openxml/python-docx/blob/master/LICENSE) |
| **python-pptx** | PowerPoint (`.pptx`) slide export & import | **MIT** | [python-pptx License](https://github.com/scanny/python-pptx/blob/master/LICENSE) |
| **NumPy** | Array processing & visual table analysis | **BSD-3-Clause** | [NumPy License](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| **pyHanko & pyhanko-certvalidator** | ISO 32000-1 / PAdES digital signing & verification | **MIT** | [pyHanko License](https://github.com/MatthiasValvekens/pyHanko/blob/master/LICENSE) |
| **cryptography** | X.509 certificate parsing, PKCS#12 & SHA-256/512 | **Apache-2.0 / BSD-3-Clause** | [cryptography License](https://github.com/pyca/cryptography/blob/main/LICENSE) |
| **asn1crypto** | ASN.1 / CMS signature structure parsing | **MIT** | [asn1crypto License](https://github.com/wbond/asn1crypto/blob/master/LICENSE) |
| **certifi** | Curated root CA bundle for certificate validation | **MPL-2.0** | [certifi License](https://github.com/certifi/python-certifi/blob/master/LICENSE) |
| **Liberation, Caladea, Noto, Lohit, DejaVu Fonts** *(Docker)* | System fallback fonts in container | **SIL OFL-1.1 / Bitstream Vera** | [SIL OFL](https://openfontlicense.org/) · [DejaVu License](https://dejavu-fonts.github.io/License.html) |

---

## 4. License Implications Summary

- **Why GNU AGPL-3.0 (not MIT) for the distributed app & Docker image:** `PyMuPDF` is licensed under **GNU AGPL-3.0**, which includes a network interaction clause (Section 13). Any web application or Docker container that imports `PyMuPDF` and serves users over a network must be offered under GNU AGPL-3.0 (or backed by a paid Artifex commercial license).
- **Apache 2.0 compatibility:** **Apache License 2.0** (Mozilla PDF.js, Tesseract OCR, QPDF, OpenCV, cryptography) is compatible with **GNU AGPL-3.0**, provided copyright notices, license text for redistributed files (`js/vendor/LICENSE-PDFJS-APACHE-2.0.txt`), and attribution ([NOTICE](NOTICE)) are kept intact.
- **MIT / MIT-CMU / BSD-3-Clause, MPL-2.0 & SIL OFL-1.1 compatibility:** `Fabric.js`, `pdf-lib`, `Pillow`, `openpyxl`, `python-docx`, `python-pptx`, `NumPy`, `pyHanko`, `asn1crypto`, `certifi` (MPL-2.0 Section 3.3 allows combination in AGPL-3.0 larger works), optional host `LibreOffice` (MPL-2.0, invoked strictly as an external subprocess when present), and bundled SIL OFL-1.1 fonts are compatible with GNU AGPL-3.0; bundled fonts remain under SIL OFL-1.1 and cannot be sold standalone.
- **Hash-Locked Docker Dependencies & Optional Windows CLI Prompt:** `requirements.docker.txt` locks all direct and transitive Python wheels via `--only-binary :all: --require-hashes` (all AGPL-3.0, Apache-2.0, MIT, BSD, or MPL-2.0 compatible). On Windows, `setup_windows.ps1` does not bundle Tesseract OCR or QPDF; if missing, it displays their official Apache-2.0 license URLs and installs them via `winget` only after explicit user consent (`[y/N]` or `-InstallOptionalTools -AcceptThirdPartyLicenses`).
