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
| **OpenCV** (`opencv-python-headless`) | Image deskew & quality enhancement | **Apache-2.0** *(wrapper: MIT)* | [OpenCV License](https://opencv.org/license/) |
| **Pillow** | Image encoding & resizing | **MIT-CMU** | [Pillow License](https://github.com/python-pillow/Pillow/blob/main/LICENSE) |
| **openpyxl** | Excel (`.xlsx`) workbook generation | **MIT** | [openpyxl License](https://foss.heptapod.net/openpyxl/openpyxl/-/blob/branch/default/LICENCE.rst) |
| **NumPy** | Array processing | **BSD-3-Clause** | [NumPy License](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| **Liberation, Caladea, Noto, Lohit, DejaVu Fonts** *(Docker)* | System fallback fonts in container | **SIL OFL-1.1 / Bitstream Vera** | [SIL OFL](https://openfontlicense.org/) · [DejaVu License](https://dejavu-fonts.github.io/License.html) |

---

## 4. License Implications Summary

- **Why GNU AGPL-3.0 (not MIT) for the distributed app & Docker image:** `PyMuPDF` is licensed under **GNU AGPL-3.0**, which includes a network interaction clause (Section 13). Any web application or Docker container that imports `PyMuPDF` and serves users over a network must be offered under GNU AGPL-3.0 (or backed by a paid Artifex commercial license).
- **Apache 2.0 compatibility:** **Apache License 2.0** (Mozilla PDF.js, Tesseract OCR, OpenCV) is compatible with **GNU AGPL-3.0**, provided copyright notices, license text for redistributed files (`js/vendor/LICENSE-PDFJS-APACHE-2.0.txt`), and attribution ([NOTICE](NOTICE)) are kept intact.
- **MIT / MIT-CMU / BSD-3-Clause & SIL OFL-1.1 compatibility:** Fully compatible with GNU AGPL-3.0; bundled fonts remain under SIL OFL-1.1 and cannot be sold standalone.
