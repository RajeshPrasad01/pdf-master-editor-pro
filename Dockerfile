FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

LABEL org.opencontainers.image.title="pdf-master-editor-pro" \
      org.opencontainers.image.version="0.2.1" \
      org.opencontainers.image.source="https://github.com/RajeshPrasad01/pdf-master-editor-pro" \
      org.opencontainers.image.description="Self-hosted streaming browser PDF Studio (up to 2 GB) with PAdES Certificate Signing, Forms Studio, Office Suite & Offline OCR" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

# Install Tesseract OCR (English + Hindi), QPDF linearization, metric fonts, and OpenCV libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-hin \
    qpdf \
    fontconfig \
    fonts-liberation \
    fonts-crosextra-carlito \
    fonts-crosextra-caladea \
    fonts-dejavu-core \
    fonts-noto-core \
    fonts-lohit-deva \
    libgl1 \
    libglib2.0-0 \
    libjpeg62-turbo \
    zlib1g \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install hash-locked, wheel-only Python dependencies first for fast, verifiable layer caching
COPY requirements.docker.txt /app/requirements.docker.txt
RUN pip install --no-cache-dir --only-binary :all: --require-hashes -r /app/requirements.docker.txt

# Copy sanitized v0.2 application modules and required license/NOTICE files
COPY server.py streaming_store.py streaming_routes.py pdf_sanitizer.py job_sandbox.py /app/
COPY commercial_features.py office_suite_engine.py layout_container_engine.py /app/
COPY compress_pdf.py cert_signing.py print_engine.py doc_properties.py /app/
COPY download_free_fonts.py security_scanner.py /app/
COPY index.html favicon.ico LICENSE NOTICE THIRD_PARTY_LICENSES.md /app/
COPY css /app/css
COPY js /app/js
COPY fonts /app/fonts
COPY images /app/images

# Build-time import verification ensures zero missing packages or broken modules
RUN python -c "import pymupdf, PIL, openpyxl, docx, pptx, numpy, cv2, pyhanko, pyhanko_certvalidator, cryptography, asn1crypto, certifi, server, streaming_store, streaming_routes, pdf_sanitizer, job_sandbox, commercial_features, office_suite_engine, layout_container_engine, compress_pdf, cert_signing, print_engine, doc_properties; print('DOCKER_V02_MODULES_OK')"

# Create non-root runtime user and writable streaming/cache directories
RUN useradd -m -u 1000 pdfeditor \
    && mkdir -p /app/fonts_cache /app/logs /app/temp_compression /app/streaming_sessions \
    && chown -R pdfeditor:pdfeditor /app

# Optional build arg to preload open-source Google fonts (set PRELOAD_FONTS=1 only if you accept third-party font licenses)
ARG PRELOAD_FONTS=0
RUN if [ "$PRELOAD_FONTS" = "1" ]; then \
      su -s /bin/sh pdfeditor -c "python /app/download_free_fonts.py --source google --accept-license"; \
    fi

USER pdfeditor

ENV PYTHONUNBUFFERED=1 \
    PDFEDITOR_HOST=0.0.0.0 \
    PDFEDITOR_PORT=8000 \
    PDFEDITOR_STREAMING_MODE=1 \
    PDFEDITOR_MAX_DOC_BYTES=2147483648 \
    PDFEDITOR_SESSION_MAX_BYTES=4294967296 \
    PDFEDITOR_SESSIONS_DIR=/app/streaming_sessions \
    PDFEDITOR_LOGS_DIR=/app/logs \
    PDFEDITOR_TEMP_DIR=/app/temp_compression \
    PDFEDITOR_FONTS_CACHE_DIR=/app/fonts_cache

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; req=urllib.request.Request('http://127.0.0.1:8000/api/ping', headers={'User-Agent':'Mozilla/5.0'}); r=urllib.request.urlopen(req, timeout=3); assert r.status==200"

CMD ["python", "server.py", "--no-browser"]
