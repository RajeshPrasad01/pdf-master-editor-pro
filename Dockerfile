FROM python:3.12-slim-bookworm

# Install OCR (English + Hindi), metric-compatible fonts, and OpenCV runtime libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-hin \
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

# Install Python dependencies first for better layer caching
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /app/requirements.txt

# Copy application files
COPY server.py commercial_features.py compress_pdf.py download_free_fonts.py security_scanner.py /app/
COPY index.html favicon.ico /app/
COPY css /app/css
COPY js /app/js
COPY fonts /app/fonts
COPY images /app/images

# Create non-root user and writable runtime directories
RUN useradd -m -u 1000 pdfeditor \
    && mkdir -p /app/fonts_cache /app/logs /app/temp_compression \
    && chown -R pdfeditor:pdfeditor /app

# Optional build arg to pre-bundle Google/Hindi open-source fonts inside image
ARG PRELOAD_FONTS=0
RUN if [ "$PRELOAD_FONTS" = "1" ]; then \
      su -s /bin/sh pdfeditor -c "python /app/download_free_fonts.py --source google"; \
    fi

USER pdfeditor

ENV PYTHONUNBUFFERED=1 \
    PDFEDITOR_HOST=0.0.0.0 \
    PDFEDITOR_PORT=8000 \
    PDFEDITOR_LOGS_DIR=/app/logs \
    PDFEDITOR_TEMP_DIR=/app/temp_compression \
    PDFEDITOR_FONTS_CACHE_DIR=/app/fonts_cache

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; req=urllib.request.Request('http://127.0.0.1:8000/api/ping', headers={'User-Agent':'Mozilla/5.0'}); r=urllib.request.urlopen(req, timeout=3); assert r.status==200"

CMD ["python", "server.py", "--no-browser"]
