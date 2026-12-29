/**
 * PDF Editor Engine - Engine for PDF manipulation, page reordering,
 * page additions, deletions, rotations, and exporting via pdf-lib.
 */

window.PDFEditorEngine = class PDFEditorEngine {
  constructor() {
    this.pdfLibDoc = null;
    this.pdfjsDoc = null;
    this.pdfjsDocCache = new Map();
    this.originalFileBytes = null;
    this.initialUnmodifiedFileBytes = null;
    this._encryptedOriginalBytes = null;
    this._loadGenerationToken = 0;
    this.pages = []; // Array of { id, originalPageIndex, sourcePdfBytes, rotation, fabricCanvas, width, height }
    this.pageCounter = 0;
    this.docSecurity = this._defaultSecurityState();
    this.onPasswordPrompt = null;
    this.activeDocSignature = null;
    this.activeDocId = null;
    this.serverDocId = null;
    this.isRangeStreamingDoc = false;
    this.commentGutter = null;
  }

  _defaultSecurityState() {
    return {
      isEncrypted: false,
      authType: 'none',
      permissions: { canPrint: true, canModify: true, canCopy: true, canAnnotate: true, canAssemble: true },
      currentPassword: null,
      ownerPassword: null,
      needsPassword: false,
      isRestricted: false
    };
  }

  _api(path) {
    return (typeof window !== 'undefined' && typeof window._getApiEndpoint === 'function')
      ? window._getApiEndpoint(path)
      : path;
  }

  _destroyPdfJsDoc(doc) {
    if (doc && typeof doc.destroy === 'function') {
      try { doc.destroy(); } catch (_) {}
    }
  }

  /**
   * Deterministic 64-bit structural sampling hash of PDF binary
   * Incorporates header magic, byte length, midpoint, and trailer /ID digest.
   */
  computeDocumentSignature(arrayBuffer) {
    if (!arrayBuffer) return `PDFSIG_EMPTY_${Date.now()}`;
    const byteLength = arrayBuffer.byteLength;
    const bytes = new Uint8Array(arrayBuffer);
    let h1 = 0xdeadbeef, h2 = 0x41c64e6d;
    const sampleIndices = [
      0, Math.min(1024, byteLength),
      Math.floor(byteLength / 2), Math.min(Math.floor(byteLength / 2) + 1024, byteLength),
      Math.max(0, byteLength - 2048), byteLength
    ];
    for (let s = 0; s < sampleIndices.length; s += 2) {
      const start = sampleIndices[s], end = sampleIndices[s + 1];
      for (let i = start; i < end; i += 4) {
        const v = (bytes[i] || 0) | ((bytes[i + 1] || 0) << 8) | ((bytes[i + 2] || 0) << 16) | ((bytes[i + 3] || 0) << 24);
        h1 = Math.imul(h1 ^ v, 2654435761);
        h2 = Math.imul(h2 ^ (v >>> 16), 1597334677);
      }
    }
    return `PDFSIG_${(h1 >>> 0).toString(16)}_${(h2 >>> 0).toString(16)}_${byteLength}`;
  }

  liquidateEngineState() {
    this._loadGenerationToken++;
    if (this.pages) {
      this.pages.forEach(p => {
        if (p.fabricCanvas) {
          try {
            p.fabricCanvas.clear();
            p.fabricCanvas.dispose();
          } catch (e) {}
          p.fabricCanvas = null;
        }
        p.loadedAnnotations = [];
        delete p.pdfjsPage;
        p.pdfjsDoc = null;
      });
    }
    this.pages = [];
    this._destroyPdfJsDoc(this.pdfjsDoc);
    this.pdfjsDoc = null;
    this.pdfLibDoc = null;
    if (this.pdfjsDocCache && typeof this.pdfjsDocCache.clear === 'function') {
      this.pdfjsDocCache.forEach(doc => this._destroyPdfJsDoc(doc));
      this.pdfjsDocCache.clear();
    }
    this.originalFileBytes = null;
    this.initialUnmodifiedFileBytes = null;
    this._encryptedOriginalBytes = null;
    this.docSecurity = this._defaultSecurityState();
    this.commentGutter = null;
    this.activeDocSignature = null;
    this.activeDocId = null;
    this.serverDocId = null;
    this.isRangeStreamingDoc = false;
    this.pageImageRectsMap = [];
  }

  arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    const len = bytes.byteLength;
    for (let k = 0; k < len; k += 8192) {
      binary += String.fromCharCode.apply(null, bytes.subarray(k, Math.min(k + 8192, len)));
    }
    return btoa(binary);
  }

  async extractImageRects(buffer, expectedToken = null) {
    try {
      const targetBuf = buffer || this.originalFileBytes;
      const apiUrl = this._api('/api/extract-image-rects');
      const useDocId = Boolean(this.serverDocId && !buffer);
      if (!useDocId && !targetBuf) return;
      const reqBody = useDocId
        ? { docId: this.serverDocId, password: this.docSecurity.currentPassword || '' }
        : { pdf_base64: this.arrayBufferToBase64(targetBuf), password: this.docSecurity.currentPassword || '' };
      const res = await fetch(apiUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(reqBody)
      });
      if (expectedToken !== null && expectedToken !== this._loadGenerationToken) return;
      if (res.ok) {
        const json = await res.json();
        if (expectedToken !== null && expectedToken !== this._loadGenerationToken) return;
        if (json.success && json.pages) {
          this.pageImageRectsMap = json.pages;
          this.commentGutter = json.commentGutter || null;
          this.pages.forEach((page, i) => {
            page.imageRects = json.pages[i] || [];
            if (json.commentGutter) {
              page.commentGutter = json.commentGutter;
              page.effectiveWidth = json.commentGutter;
            }
          });
        }
      }
    } catch (e) {
      console.warn('Backend image rect extraction note:', e);
    }
  }

  async decryptAndInitialize(password) {
    try {
      const b64 = this.arrayBufferToBase64(this._encryptedOriginalBytes || this.originalFileBytes);
      const resp = await fetch(this._api('/api/decrypt-pdf'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pdf_base64: b64,
          password: password || this.docSecurity.currentPassword || ''
        })
      });
      const data = await resp.json();
      if (data.success && data.pdf_base64) {
        const binStr = atob(data.pdf_base64);
        const decArr = new Uint8Array(binStr.length);
        for (let k = 0; k < binStr.length; k++) {
          decArr[k] = binStr.charCodeAt(k);
        }
        const decBuffer = decArr.buffer;
        this.originalFileBytes = decBuffer;
        this.pages.forEach(p => {
          if (!p.isBlank) {
            p.sourcePdfBytes = decBuffer;
          }
        });
        if (data.permissions) this.docSecurity.permissions = data.permissions;
        if (data.authType) this.docSecurity.authType = data.authType;

        // Re-extract image rects using decrypted PDF
        await this.extractImageRects(decBuffer);
      }
    } catch (e) {
      console.warn('In-memory PDF decryption error:', e);
    }
  }

  /**
   * Load PDF file bytes and initialize pages array
   */
  async loadPDF(arrayBuffer, onProgress = null, serverDocMeta = null) {
    const loadToken = ++this._loadGenerationToken;
    const reportProgress = (fraction, status) => {
      if (typeof onProgress === 'function') {
        try {
          onProgress(Math.min(1.0, Math.max(0, fraction)), status);
        } catch (_) {}
      }
    };

    // Reset per-document security & cache state before loading a new PDF
    this._destroyPdfJsDoc(this.pdfjsDoc);
    this.pdfjsDoc = null;
    if (this.pdfjsDocCache) {
      this.pdfjsDocCache.forEach(doc => this._destroyPdfJsDoc(doc));
      this.pdfjsDocCache.clear();
    }
    this.docSecurity = this._defaultSecurityState();
    this.commentGutter = null;
    this._certSignedExactBytes = null;
    this.serverDocId = (serverDocMeta && serverDocMeta.docId) ? serverDocMeta.docId : null;
    this.isRangeStreamingDoc = false;

    const useTrueRangeStreaming = Boolean(
      this.serverDocId &&
      serverDocMeta &&
      !serverDocMeta.isEncrypted &&
      (!arrayBuffer || (typeof window !== 'undefined' && window.StreamingMemoryManager && (
        window.__PDF_FORCE_RANGE_STREAM ||
        (serverDocMeta.fileSize >= (window.StreamingMemoryManager.config.rangeStreamThresholdBytes || (1 * 1024 * 1024)))
      )))
    );

    reportProgress(0.32, useTrueRangeStreaming ? 'Opening HTTP 206 byte-range stream...' : 'Checking document security & encryption...');

    const rawCopy = arrayBuffer ? arrayBuffer.slice(0) : null;
    this.initialUnmodifiedFileBytes = arrayBuffer ? arrayBuffer.slice(0) : null;
    this._encryptedOriginalBytes = arrayBuffer ? arrayBuffer.slice(0) : null;
    this.originalFileBytes = rawCopy;
    let initialDecryptedBuffer = null;

    const tLoadStart = performance.now();
    this.lastLoadTimings = { securityMs: 0, pdfjsInitMs: 0, pagesMetaMs: 0, annotationsMs: 0, totalMs: 0 };

    // Initial check for encryption: skip redundant Base64 POST when Phase 2 serverDocMeta already inspected security!
    const tSec0 = performance.now();
    if (serverDocMeta && serverDocMeta.docId && !serverDocMeta.isEncrypted) {
      this.docSecurity.isEncrypted = false;
      this.docSecurity.authType = 'none';
      if (serverDocMeta.permissions) this.docSecurity.permissions = serverDocMeta.permissions;
    } else if (rawCopy) {
      try {
        const initB64 = this.arrayBufferToBase64(rawCopy);
        const secCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const secTimer = secCtrl ? setTimeout(() => { try { secCtrl.abort(); } catch (_) {} }, 12000) : null;
        const chkResp = await fetch(this._api('/api/check-pdf-security'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pdf_base64: initB64 }),
          signal: secCtrl ? secCtrl.signal : undefined
        });
        if (secTimer) clearTimeout(secTimer);
        if (loadToken !== this._loadGenerationToken) return this.pages;
        const chkCt = (chkResp.headers.get('content-type') || '').toLowerCase();
        const chkData = chkCt.includes('application/json') ? await chkResp.json() : { success: false };
        if (chkData.success) {
          this.docSecurity.isEncrypted = chkData.isEncrypted;
          this.docSecurity.authType = chkData.authType;
          if (chkData.permissions) this.docSecurity.permissions = chkData.permissions;

          // If unlocked with empty password (e.g. permissions-only password, no user password)
          if (chkData.decrypted_pdf_base64) {
            const binStr = atob(chkData.decrypted_pdf_base64);
            const decArr = new Uint8Array(binStr.length);
            for (let k = 0; k < binStr.length; k++) {
              decArr[k] = binStr.charCodeAt(k);
            }
            initialDecryptedBuffer = decArr.buffer;
            this.originalFileBytes = initialDecryptedBuffer;
            this.docSecurity.currentPassword = '';
          }
        }
      } catch (errChk) {
        console.warn('Initial security probe error:', errChk);
      }
    }
    this.lastLoadTimings.securityMs = Math.round(performance.now() - tSec0);

    if (loadToken !== this._loadGenerationToken) return this.pages;
    reportProgress(0.45, useTrueRangeStreaming ? 'Initializing HTTP 206 streaming PDF.js engine...' : 'Initializing PDF.js engine...');
    const tPdfjs0 = performance.now();

    let loadingTask;
    if (useTrueRangeStreaming) {
      this.isRangeStreamingDoc = true;
      if (typeof window !== 'undefined' && window.StreamingMemoryManager) {
        window.StreamingMemoryManager.rangeStreamingActive = true;
      }
      const streamHeaders = {};
      if (typeof window !== 'undefined' && window._sessionToken) {
        streamHeaders['X-Session-Token'] = window._sessionToken;
      }
      if (typeof window !== 'undefined' && window._currentSessionId) {
        streamHeaders['X-Session-Id'] = window._currentSessionId;
      }
      loadingTask = pdfjsLib.getDocument({
        url: this._api(`/api/docs/${encodeURIComponent(this.serverDocId)}/stream?rev=${serverDocMeta.rev || 1}`),
        httpHeaders: streamHeaders,
        disableRange: false,
        disableStream: false,
        disableAutoFetch: true,   // Phase 3: NEVER download full 1 GB — fetch 64 KB slices on demand!
        rangeChunkSize: 65536,
        useSystemFonts: true,
        disableFontFace: false,
        cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
        cMapPacked: true,
        standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
      });
    } else {
      const pdfjsBuffer = (initialDecryptedBuffer || rawCopy).slice(0);
      // Load with PDF.js for rendering with consistent authentic embedded PDF font data (Acrobat-faithful!)
      loadingTask = pdfjsLib.getDocument({
        data: pdfjsBuffer,
        useSystemFonts: true,
        disableFontFace: false,
        cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
        cMapPacked: true,
        standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
      });
    }

    if (loadingTask) {
      loadingTask.onProgress = (progress) => {
        if (progress && progress.total > 0) {
          const ratio = Math.min(1.0, progress.loaded / progress.total);
          reportProgress(0.45 + (ratio * 0.15), 'Streaming PDF data streams...');
        }
      };
    }

    if (this.onPasswordPrompt) {
      loadingTask.onPassword = (callback, reason) => {
        this.docSecurity.isEncrypted = true;
        this.onPasswordPrompt(callback, reason);
      };
    }

    const loadedPdfjsDoc = await loadingTask.promise;
    if (loadToken !== this._loadGenerationToken) {
      this._destroyPdfJsDoc(loadedPdfjsDoc);
      return this.pages;
    }
    this.pdfjsDoc = loadedPdfjsDoc;
    this.lastLoadTimings.pdfjsInitMs = Math.round(performance.now() - tPdfjs0);

    // Preserve decrypted working buffer when available (null in pure Phase 3 zero-RAM range streaming mode!)
    const sharedWorkingBuffer = initialDecryptedBuffer || rawCopy;
    this.originalFileBytes = sharedWorkingBuffer;
    this.activeDocSignature = rawCopy ? this.computeDocumentSignature(rawCopy) : `STREAMSIG_${this.serverDocId}_${serverDocMeta ? serverDocMeta.fileSize : 0}`;
    const randHex = (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
      ? crypto.randomUUID().replace(/-/g, '').slice(0, 8)
      : (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function')
        ? Array.from(crypto.getRandomValues(new Uint8Array(4)), b => b.toString(16).padStart(2, '0')).join('')
        : String(performance.now()).replace('.', '').slice(-8);
    this.activeDocId = 'doc_' + Date.now() + '_' + randHex;

    const pageCount = this.pdfjsDoc.numPages;
    this.pages = new Array(pageCount);

    reportProgress(0.60, `Reading document structure (${pageCount} pages)...`);
    const tMeta0 = performance.now();
    const baseTs = Date.now();
    // Phase 3 Instant-Open: when serverDocMeta.pages already supplies exact page dimensions, populate ALL pages in <1 ms
    // without calling pdfjsDoc.getPage(1..1000) across the network (keeping disableAutoFetch truly lazy!).
    if (useTrueRangeStreaming && serverDocMeta && Array.isArray(serverDocMeta.pages) && serverDocMeta.pages.length === pageCount) {
      for (let i = 0; i < pageCount; i++) {
        const sp = serverDocMeta.pages[i];
        this.pageCounter++;
        const genId = `page_${this.pageCounter}_${baseTs}`;
        this.pages[i] = {
          id: genId,
          pageUid: sp.pageUid || genId,
          serverDocId: this.serverDocId,
          isRangeStreaming: true,
          sourcePdfBytes: sharedWorkingBuffer,
          originalPageIndex: i,
          docSignature: this.activeDocSignature,
          docId: this.activeDocId,
          isBlank: false,
          isPrimaryDoc: true,
          pdfjsDoc: this.pdfjsDoc,
          rotation: ((sp.rotation || 0) % 360 + 360) % 360,
          width: Number(sp.width || 595.28),
          height: Number(sp.height || 841.89),
          viewBox: Array.isArray(sp.viewBox) ? [...sp.viewBox] : [0, 0, Number(sp.width || 595.28), Number(sp.height || 841.89)],
          fabricCanvas: null,
          annotations: [],
          imageRects: []
        };
      }
      reportProgress(0.85, `Indexed ${pageCount} streamed pages instantaneously`);
    } else {
      const batchSize = pageCount > 25 ? 12 : 4;
      for (let start = 0; start < pageCount; start += batchSize) {
        if (loadToken !== this._loadGenerationToken) return this.pages;
        const end = Math.min(pageCount, start + batchSize);
        const slicePromises = [];
        for (let i = start; i < end; i++) {
          slicePromises.push(this.pdfjsDoc.getPage(i + 1).then(pdfjsPage => ({ i, pdfjsPage })));
        }
        const resolvedBatch = await Promise.all(slicePromises);
        if (loadToken !== this._loadGenerationToken) return this.pages;
        for (const { i, pdfjsPage } of resolvedBatch) {
          const viewport = pdfjsPage.getViewport({ scale: 1.0 });
          const srvPage = (serverDocMeta && Array.isArray(serverDocMeta.pages) && serverDocMeta.pages[i]) ? serverDocMeta.pages[i] : null;
          this.pageCounter++;
          const genId = `page_${this.pageCounter}_${baseTs}`;
          this.pages[i] = {
            id: genId,
            pageUid: (srvPage && srvPage.pageUid) ? srvPage.pageUid : genId,
            serverDocId: this.serverDocId,
            sourcePdfBytes: sharedWorkingBuffer,
            originalPageIndex: i,
            docSignature: this.activeDocSignature,
            docId: this.activeDocId,
            isBlank: false,
            isPrimaryDoc: true,
            pdfjsDoc: this.pdfjsDoc,
            rotation: ((pdfjsPage.rotate || 0) % 360 + 360) % 360,
            width: viewport.width,
            height: viewport.height,
            viewBox: Array.isArray(pdfjsPage.view) ? [...pdfjsPage.view] : [0, 0, viewport.width, viewport.height],
            fabricCanvas: null,
            annotations: [],
            imageRects: []
          };
          if (typeof pdfjsPage.cleanup === 'function') {
            try { pdfjsPage.cleanup(); } catch (_) {}
          }
        }
        const pageProgress = end / Math.max(1, pageCount);
        reportProgress(0.60 + (pageProgress * 0.25), `Loading pages ${end} of ${pageCount}...`);
      }
    }
    this.lastLoadTimings.pagesMetaMs = Math.round(performance.now() - tMeta0);

    const isMobileDev = Boolean(window.MobileCompat && window.MobileCompat.isMobileOrTablet) || window.innerWidth <= 900;
    this.pageImageRectsMap = [];
    if (this.docSecurity.isEncrypted && !initialDecryptedBuffer) {
      // Document required unlock password — decrypt now that promise resolved
      reportProgress(0.86, 'Decrypting secured content...');
      await this.decryptAndInitialize(this.docSecurity.currentPassword || '');
    } else if (pageCount > 20 || isMobileDev) {
      // Large PDF or mobile device: run image-rect scan asynchronously in background so opening is instant!
      this.extractImageRects(this.serverDocId ? null : sharedWorkingBuffer, loadToken).catch(() => {});
    } else {
      reportProgress(0.86, 'Scanning page vector assets...');
      await this.extractImageRects(this.serverDocId ? null : sharedWorkingBuffer, loadToken);
    }

    if (loadToken !== this._loadGenerationToken) return this.pages;

    // Extract native PDF annotations: non-blocking background fetch for large streaming docs so Page 1 opens instantaneously!
    const tAnnot0 = performance.now();
    const fetchAnnotationsAsync = async () => {
      try {
        const requestDocSignature = this.activeDocSignature;
        const annCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const annTimer = annCtrl ? setTimeout(() => { try { annCtrl.abort(); } catch (_) {} }, 12000) : null;
        const annotPayload = (this.serverDocId && !initialDecryptedBuffer)
          ? {
              docId: this.serverDocId,
              password: this.docSecurity.currentPassword || '',
              docSignature: requestDocSignature
            }
          : {
              pdf_base64: this.arrayBufferToBase64(this.originalFileBytes || sharedWorkingBuffer),
              password: this.docSecurity.currentPassword || '',
              docSignature: requestDocSignature
            };
        const annotResp = await fetch(this._api('/api/get-annotations'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(annotPayload),
          signal: annCtrl ? annCtrl.signal : undefined
        });
        if (annTimer) clearTimeout(annTimer);
        if (loadToken !== this._loadGenerationToken) return;
        const annotCt = (annotResp.headers.get('content-type') || '').toLowerCase();
        const annotData = (annotResp.ok && annotCt.includes('application/json')) ? await annotResp.json() : { success: false };
        this.lastLoadTimings.annotationsMs = Math.round(performance.now() - tAnnot0);
        this.lastLoadTimings.totalMs = Math.round(performance.now() - tLoadStart);
        if (this.activeDocSignature !== requestDocSignature || (annotData.docSignature && annotData.docSignature !== this.activeDocSignature)) {
          console.warn('[DOCUMENT_ISOLATION] Discarding outdated annotation payload for signature:', annotData.docSignature);
        } else if (annotData.success && annotData.annotationsByPage) {
          annotData.annotationsByPage.forEach(item => {
            if (this.pages[item.pageIndex]) {
              this.pages[item.pageIndex].loadedAnnotations = item.annots || [];
            }
          });
        }
      } catch (eAnnot) {
        console.warn('Could not extract PDF annotations:', eAnnot);
      }
    };

    if (useTrueRangeStreaming && pageCount > 15) {
      this.lastLoadTimings.annotationsMs = 0;
      this.lastLoadTimings.totalMs = Math.round(performance.now() - tLoadStart);
      fetchAnnotationsAsync().catch(() => {});
    } else {
      await fetchAnnotationsAsync();
    }

    return this.pages;
  }

  /**
   * Shuffle / Reorder pages in array
   */
  reorderPages(fromIndex, toIndex) {
    if (fromIndex < 0 || fromIndex >= this.pages.length) return;
    if (toIndex < 0 || toIndex >= this.pages.length) return;
    
    const [movedPage] = this.pages.splice(fromIndex, 1);
    this.pages.splice(toIndex, 0, movedPage);
  }

  /**
   * Reorders internal pages array based on a complete permutation index mapping.
   * e.g. mapping = [2, 0, 1] means new page 0 is old page 2, new page 1 is old page 0, etc.
   * Performs in-memory structural re-indexing without disposing Fabric canvas instances.
   */
  reorderPagesByMapping(mapping) {
    if (!Array.isArray(mapping) || mapping.length !== this.pages.length) return false;
    const oldPages = [...this.pages];
    const newPages = [];
    for (let i = 0; i < mapping.length; i++) {
      const srcIdx = mapping[i];
      if (srcIdx < 0 || srcIdx >= oldPages.length || !oldPages[srcIdx]) {
        console.error(`Invalid page mapping index: ${srcIdx}`);
        return false;
      }
      newPages.push(oldPages[srcIdx]);
    }
    this.pages = newPages;
    return true;
  }

  /**
   * Delete page at index
   */
  deletePage(index) {
    if (index < 0 || index >= this.pages.length) return;
    const page = this.pages[index];
    if (page.fabricCanvas) {
      page.fabricCanvas.dispose();
    }
    this.pages.splice(index, 1);
  }

  /**
   * Rotate page at index by 90 degrees
   */
  rotatePage(index, degrees = 90) {
    if (index < 0 || index >= this.pages.length) return;
    const p = this.pages[index];
    const prevRot = ((p.rotation || 0) % 360 + 360) % 360;
    const nextRot = ((prevRot + degrees) % 360 + 360) % 360;
    p.rotation = nextRot;
    p._rotationDirty = true;
    if (Math.abs(degrees) % 180 === 90) {
      const oldW = p.width;
      p.width = p.height;
      p.height = oldW;
    }
  }

  /**
   * Add a blank page at given index
   */
  async addBlankPage(atIndex = -1, width = 595.28, height = 841.89) { // A4 size
    this.pageCounter++;
    let blankPdfBuffer = null;
    try {
      if (typeof PDFLib !== 'undefined' && PDFLib.PDFDocument) {
        const blankDoc = await PDFLib.PDFDocument.create();
        blankDoc.addPage([width, height]);
        const bytes = await blankDoc.save();
        blankPdfBuffer = bytes.buffer;
      }
    } catch (e) {
      console.warn('Could not generate blank page buffer:', e);
    }

    const newPage = {
      id: `blank_page_${this.pageCounter}_${Date.now()}`,
      sourcePdfBytes: blankPdfBuffer,
      originalPageIndex: 0,
      isBlank: true,
      rotation: 0,
      width: width,
      height: height,
      fabricCanvas: null,
      annotations: [],
      imageRects: []
    };

    if (atIndex < 0 || atIndex >= this.pages.length) {
      this.pages.push(newPage);
    } else {
      this.pages.splice(atIndex, 0, newPage);
    }

    try {
      await this.getSynchronizedPdfBytes();
    } catch (errSync) {
      console.warn('addBlankPage synchronization notice:', errSync);
    }

    return newPage;
  }

  /**
   * Builds and returns a unified, multi-page PDF ArrayBuffer reflecting all current pages
   * in their current order (including newly added blank or merged pages).
   */
  async getSynchronizedPdfBytes() {
    if (!this.pages || this.pages.length === 0) {
      return this.originalFileBytes || null;
    }
    // Phase 3 on-demand fallback: if opened via zero-RAM HTTP 206 range streaming (no full ArrayBuffer in browser heap),
    // fetch the current server-assembled binary PDF only when a legacy client tool explicitly requests full bytes!
    if (!this.originalFileBytes && this.serverDocId) {
      try {
        const hdrs = {};
        if (typeof window !== 'undefined' && window._sessionToken) hdrs['X-Session-Token'] = window._sessionToken;
        const resp = await fetch(this._api(`/api/docs/${encodeURIComponent(this.serverDocId)}/stream?source=assembled`), {
          method: 'GET',
          headers: hdrs
        });
        if (resp.ok) {
          const buf = await resp.arrayBuffer();
          this.originalFileBytes = buf;
          this.pages.forEach(p => { if (p && !p.sourcePdfBytes && !p.isBlank) p.sourcePdfBytes = buf; });
          const isSeq = this.pages.every((p, idx) => p && !p.isBlank && !p._rotationDirty && (typeof p.originalPageIndex !== 'number' || p.originalPageIndex === idx));
          if (isSeq) return buf;
          // Otherwise fall through to in-place reorder/subset block below so Arrange Page Matrix order is applied!
        }
      } catch (eSync) {
        console.warn('[getSynchronizedPdfBytes] On-demand server fetch notice:', eSync);
      }
    }
    try {
      // Fast-path: when every page already references the exact same underlying PDF buffer
      // in sequential order 0..N-1 with no blank/reordered/deleted/client-rotated pages,
      // return the native bytes directly so PDF Catalog Bookmarks, AcroForms, Metadata & CropBox stay 100% intact!
      const firstBytes = this.pages[0] && this.pages[0].sourcePdfBytes;
      const totalDocPages = this.pdfjsDoc ? (this.pdfjsDoc.numPages || 0) : 0;
      if (firstBytes && totalDocPages === this.pages.length) {
        let isCleanSingleSource = true;
        for (let i = 0; i < this.pages.length; i++) {
          const pm = this.pages[i];
          if (!pm || pm.isBlank || pm.sourcePdfBytes !== firstBytes || pm.originalPageIndex !== i || pm._rotationDirty) {
            isCleanSingleSource = false;
            break;
          }
        }
        if (isCleanSingleSource) {
          return firstBytes;
        }
      }

      if (typeof PDFLib === 'undefined' || !PDFLib.PDFDocument) {
        if (this.pages[0] && this.pages[0].sourcePdfBytes) return this.pages[0].sourcePdfBytes;
        return this.originalFileBytes || null;
      }

      // In-place reorder/subset fast path when all pages come from the same base PDF buffer:
      // re-links /Pages /Kids in-place so /AcroForm fields, widgets, links & bookmarks stay 100% intact
      // after Pages -> Arrange Page Matrix reordering or page deletions!
      let outputPdfDoc = null;
      const sameSourceBytes = firstBytes || this.originalFileBytes;
      const allSameSrc = Boolean(
        sameSourceBytes &&
        this.pages.length > 0 &&
        this.pages.every((pm) => pm && !pm.isBlank && pm.sourcePdfBytes === sameSourceBytes)
      );
      if (allSameSrc) {
        try {
          const loadedDoc = await PDFLib.PDFDocument.load(sameSourceBytes.slice(0), { ignoreEncryption: true, updateMetadata: false });
          const origCount = loadedDoc ? loadedDoc.getPageCount() : 0;
          const reqOrder = this.pages.map((pm, idx) => (typeof pm.originalPageIndex === 'number' ? pm.originalPageIndex : idx));
          const uniqueValid = (
            reqOrder.every((oIdx) => oIdx >= 0 && oIdx < origCount) &&
            new Set(reqOrder).size === reqOrder.length
          );
          if (uniqueValid && loadedDoc.catalog && typeof loadedDoc.catalog.Pages === 'function') {
            const origPages = loadedDoc.getPages().slice();
            const pagesNode = loadedDoc.catalog.Pages();
            const pagesRef = loadedDoc.catalog.get(PDFLib.PDFName.of('Pages'));
            const kidsArr = PDFLib.PDFArray.withContext(loadedDoc.context);
            for (let i = 0; i < reqOrder.length; i++) {
              const pObj = origPages[reqOrder[i]];
              const pm = this.pages[i];
              if (pm && pm._rotationDirty) {
                pObj.setRotation(PDFLib.degrees(((pm.rotation || 0) % 360 + 360) % 360));
              }
              kidsArr.push(pObj.ref);
              pObj.node.set(PDFLib.PDFName.of('Parent'), pagesRef);
            }
            pagesNode.set(PDFLib.PDFName.of('Kids'), kidsArr);
            pagesNode.set(PDFLib.PDFName.of('Count'), PDFLib.PDFNumber.of(reqOrder.length));
            outputPdfDoc = loadedDoc;
          }
        } catch (exInPlaceSync) {
          console.warn('[getSynchronizedPdfBytes] In-place reorder fallback to copyPages:', exInPlaceSync);
          outputPdfDoc = null;
        }
      }

      if (!outputPdfDoc) {
        outputPdfDoc = await PDFLib.PDFDocument.create();
        const pdfDocCache = new Map();

        for (let i = 0; i < this.pages.length; i++) {
          const pageModel = this.pages[i];
          if (pageModel.isBlank || !pageModel.sourcePdfBytes) {
            const p = outputPdfDoc.addPage([pageModel.width || 595.28, pageModel.height || 841.89]);
            p.setRotation(PDFLib.degrees(((pageModel.rotation || 0) % 360 + 360) % 360));
          } else {
            let sourceDoc = pdfDocCache.get(pageModel.sourcePdfBytes);
            if (!sourceDoc) {
              sourceDoc = await PDFLib.PDFDocument.load(pageModel.sourcePdfBytes.slice(0), { ignoreEncryption: true });
              pdfDocCache.set(pageModel.sourcePdfBytes, sourceDoc);
            }
            const pageCount = sourceDoc.getPageCount();
            const pageIdx = (pageModel.originalPageIndex >= 0 && pageModel.originalPageIndex < pageCount)
              ? pageModel.originalPageIndex
              : (pageCount > 0 ? pageCount - 1 : 0);
            const [copiedPage] = await outputPdfDoc.copyPages(sourceDoc, [pageIdx]);
            copiedPage.setRotation(PDFLib.degrees(((pageModel.rotation || 0) % 360 + 360) % 360));
            outputPdfDoc.addPage(copiedPage);
          }
        }
      }

      const syncBytes = await outputPdfDoc.save();
      const syncBuffer = syncBytes.buffer;
      this.originalFileBytes = syncBuffer;

      // Refresh PDF.js document so pageModel.originalPageIndex === idx never desyncs with this.pdfjsDoc
      const oldDoc = this.pdfjsDoc;
      let syncedPdfjsDoc = null;
      try {
        syncedPdfjsDoc = await pdfjsLib.getDocument({
          data: syncBuffer.slice(0),
          useSystemFonts: true,
          disableFontFace: false,
          cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
          cMapPacked: true,
          standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
        }).promise;
      } catch (ePdfjs) {
        console.warn('getSynchronizedPdfBytes PDF.js refresh notice:', ePdfjs);
      }

      if (syncedPdfjsDoc) {
        this.pdfjsDoc = syncedPdfjsDoc;
        if (oldDoc && oldDoc !== syncedPdfjsDoc) this._destroyPdfJsDoc(oldDoc);
      }
      if (this.pdfjsDocCache) {
        this.pdfjsDocCache.forEach(doc => {
          if (doc !== this.pdfjsDoc) this._destroyPdfJsDoc(doc);
        });
        this.pdfjsDocCache.clear();
      }

      this.pages.forEach((p, idx) => {
        delete p.pdfjsPage;
        p.sourcePdfBytes = syncBuffer;
        p.originalPageIndex = idx;
        p.isBlank = false;
        p.isPrimaryDoc = true;
        p._rotationDirty = false;
        if (this.pdfjsDoc) p.pdfjsDoc = this.pdfjsDoc;
      });
      return syncBuffer;
    } catch (err) {
      console.error('getSynchronizedPdfBytes error:', err);
      if (this.pages[0] && this.pages[0].sourcePdfBytes) return this.pages[0].sourcePdfBytes;
      return this.originalFileBytes || null;
    }
  }

  /**
   * Merge external PDF pages into current document
   */
  async mergeExternalPDF(arrayBuffer, atIndex = -1) {
    const sharedExtBuffer = arrayBuffer.slice(0);
    const externalPdfjsDoc = await pdfjsLib.getDocument({
      data: sharedExtBuffer.slice(0),
      cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
      cMapPacked: true,
      standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
    }).promise;
    const count = externalPdfjsDoc.numPages;

    const insertedPages = [];
    if (!this.pdfjsDocCache) this.pdfjsDocCache = new Map();
    this.pdfjsDocCache.set(sharedExtBuffer, externalPdfjsDoc);

    for (let i = 0; i < count; i++) {
      const pdfjsPage = await externalPdfjsDoc.getPage(i + 1);
      const viewport = pdfjsPage.getViewport({ scale: 1.0 });

      this.pageCounter++;
      const newPage = {
        id: `ext_page_${this.pageCounter}_${Date.now()}`,
        sourcePdfBytes: sharedExtBuffer,
        originalPageIndex: i,
        isBlank: false,
        isExternalDoc: true,
        pdfjsDoc: externalPdfjsDoc,
        rotation: ((pdfjsPage.rotate || 0) % 360 + 360) % 360,
        width: viewport.width,
        height: viewport.height,
        viewBox: Array.isArray(pdfjsPage.view) ? [...pdfjsPage.view] : [0, 0, viewport.width, viewport.height],
        fabricCanvas: null,
        annotations: [],
        imageRects: []
      };

      insertedPages.push(newPage);
    }

    const insertPosition = (atIndex < 0 || atIndex > this.pages.length) ? this.pages.length : atIndex;
    this.pages.splice(insertPosition, 0, ...insertedPages);

    // Synchronize unified PDF stream immediately so merged pages survive subsequent edits/saves
    try {
      await this.getSynchronizedPdfBytes();
    } catch (errMergeSync) {
      console.warn('mergeExternalPDF synchronization notice:', errMergeSync);
    }

    return insertedPages;
  }

  /**
   * Retrieve PDF.js page instance safely across primary and external documents
   */
  async getPDFJSPage(pageModel) {
    if (!pageModel || pageModel.isBlank) return null;
    if (pageModel.pdfjsPage) return pageModel.pdfjsPage;
    const reqPageNum = (pageModel.originalPageIndex !== undefined ? pageModel.originalPageIndex : 0) + 1;

    if (pageModel.pdfjsDoc) {
      const numPages = pageModel.pdfjsDoc.numPages || 0;
      if (reqPageNum >= 1 && reqPageNum <= numPages) {
        try {
          return await pageModel.pdfjsDoc.getPage(reqPageNum);
        } catch (e) {
          console.warn('Direct pageModel.pdfjsDoc.getPage notice:', e);
        }
      }
    }
    if (this.pdfjsDoc && (pageModel.isPrimaryDoc || !pageModel.sourcePdfBytes)) {
      const numPages = this.pdfjsDoc.numPages || 0;
      if (reqPageNum >= 1 && reqPageNum <= numPages) {
        try {
          return await this.pdfjsDoc.getPage(reqPageNum);
        } catch (e) {
          console.warn('Primary this.pdfjsDoc.getPage notice:', e);
        }
      }
    }
    if (!this.pdfjsDocCache) this.pdfjsDocCache = new Map();
    if (pageModel.sourcePdfBytes) {
      let doc = this.pdfjsDocCache.get(pageModel.sourcePdfBytes);
      if (!doc) {
        try {
          doc = await pdfjsLib.getDocument({
            data: pageModel.sourcePdfBytes.slice(0),
            cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
            cMapPacked: true,
            standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
          }).promise;
          this.pdfjsDocCache.set(pageModel.sourcePdfBytes, doc);
        } catch (loadErr) {
          console.error('Failed to load external PDF document in getPDFJSPage:', loadErr);
          return null;
        }
      }
      const numPages = doc ? (doc.numPages || 0) : 0;
      if (reqPageNum >= 1 && reqPageNum <= numPages) {
        try {
          return await doc.getPage(reqPageNum);
        } catch (docErr) {
          console.warn('Doc cache getPage notice:', docErr);
          return null;
        }
      }
    }
    return null;
  }

  /**
   * Add text watermark to specific pages or all pages
   */
  addWatermark(text, colorHex = '#ef4444', opacity = 0.3, fontSize = 48, angle = -45, pageIndices = null) {
    const targetPages = (Array.isArray(pageIndices) && pageIndices.length > 0)
      ? pageIndices.map(idx => this.pages[idx]).filter(Boolean)
      : this.pages;

    targetPages.forEach(page => {
      if (!page || !page.fabricCanvas) return;
      const canvas = page.fabricCanvas;

      const existing = canvas.getObjects().find(o => o.isWatermark);
      if (existing) {
        canvas.remove(existing);
      }

      const watermarkText = new fabric.IText(text, {
        fontSize: fontSize,
        fill: colorHex,
        opacity: opacity,
        angle: angle,
        originX: 'center',
        originY: 'center',
        left: (page.width || canvas.width) / 2,
        top: (page.height || canvas.height) / 2,
        selectable: true,
        editable: true,
        isWatermark: true
      });

      canvas.add(watermarkText);
      canvas.renderAll();
    });
  }

  /**
   * Remove watermark from specific pages or all pages
   */
  removeWatermark(pageIndices = null) {
    const targetPages = (Array.isArray(pageIndices) && pageIndices.length > 0)
      ? pageIndices.map(idx => this.pages[idx]).filter(Boolean)
      : this.pages;

    let removedCount = 0;
    targetPages.forEach(page => {
      if (!page || !page.fabricCanvas) return;
      const canvas = page.fabricCanvas;
      const watermarks = canvas.getObjects().filter(o => o.isWatermark);
      watermarks.forEach(wm => {
        canvas.remove(wm);
        removedCount++;
      });
      canvas.renderAll();
    });
    return removedCount;
  }



  /**
   * Export final PDF containing all page reorderings, deletions, blackout redactions,
   * highlights, added text, images, and drawings.
   * @param {Object} [options] - { skipReEncryption: boolean } for internal backend conversions (Word/Excel/Trim/Split).
   */
  async exportPDF(options = {}) {
    const skipReEncryption = Boolean(options && options.skipReEncryption);

    // Byte-Exact Signed PDF Preservation: if this document was cryptographically signed via
    // CertSigningStudio and ZERO subsequent visual edits, page reorders, or rotations were applied,
    // return the exact untouched signed bytes so /ByteRange integrity stays 100% valid in Adobe Acrobat!
    if (this._certSignedExactBytes && Array.isArray(this.pages) && this.pages.length > 0) {
      const untouched = this.pages.every((p, idx) => {
        if (!p || p.isBlank || p._rotationDirty) return false;
        if (typeof p.originalPageIndex === 'number' && p.originalPageIndex !== idx) return false;
        if (p.fabricCanvas) {
          const added = p.fabricCanvas.getObjects().filter(o => o && !o.isPdfImageSelection && !o.isPdfAnnotation);
          if (added.length > 0) return false;
        }
        return true;
      });
      if (untouched) {
        return new Uint8Array(this._certSignedExactBytes.slice(0));
      }
    }

    // 0. Pre-commit any active or in-flight inline text editor mutation or interactive table
    try {
      if (typeof window !== 'undefined' && window.InlineTextEditor) {
        if (window.InlineTextEditor.activeEditor || window.InlineTextEditor._isCommitting || window.InlineTextEditor._activeCommitPromise) {
          await window.InlineTextEditor.commitActiveEditor();
        }
      }
    } catch (eInlineCommit) {
      console.warn('[exportPDF] Awaiting inline text editor commit notice:', eInlineCommit);
    }
    try {
      if (typeof window !== 'undefined' && window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
        if (typeof window.InteractiveTableOverlay.commitActiveTable === 'function') {
          await window.InteractiveTableOverlay.commitActiveTable();
        }
      }
    } catch (eTblCommit) {
      console.warn('[exportPDF] Awaiting interactive table commit notice:', eTblCommit);
    }

    // Hydrate temporary 1:1 Fabric canvases for any LRU-evicted pages that contain stored overlays
    const tempExportCanvases = [];
    if (typeof window !== 'undefined' && window.StreamingMemoryManager && window.StreamingMemoryManager.overlayStore) {
      const oStore = window.StreamingMemoryManager.overlayStore;
      for (let ei = 0; ei < this.pages.length; ei++) {
        const pm = this.pages[ei];
        if (pm && !pm.fabricCanvas && oStore.hasObjects(pm)) {
          try {
            const tempFc = await oStore.createTemporaryExportCanvas(pm);
            if (tempFc) {
              pm.fabricCanvas = tempFc;
              tempExportCanvases.push({ pm, tempFc });
            }
          } catch (eTmp) {
            console.warn('[exportPDF] Temporary overlay hydration notice for page', ei, eTmp);
          }
        }
      }
    }

    try {
    // Pre-synchronize multi-page document buffer to ensure all pages share a continuous stream
    try {
      if (typeof this.getSynchronizedPdfBytes === 'function') {
        await this.getSynchronizedPdfBytes();
      }
    } catch (errSync) {
      console.warn('[exportPDF] Pre-export buffer sync notice:', errSync);
    }

    // Preserve internal /GoTo hyperlinks, outlines, and interactive AcroForm widgets 100% intact
    // by editing the base PDFDocument in-place whenever all pages originate from originalFileBytes
    // (including pure page reorderings / deletions from Pages -> Arrange Page Matrix!).
    let outputPdfDoc = null;
    let inPlacePages = null;
    try {
      const baseBytes = this.originalFileBytes;
      const allFromSameBase = Boolean(
        baseBytes &&
        this.pages.length > 0 &&
        this.pages.every((pm) => pm && !pm.isBlank && (!pm.sourcePdfBytes || pm.sourcePdfBytes === baseBytes))
      );
      if (allFromSameBase) {
        const loadedDoc = await PDFLib.PDFDocument.load(baseBytes.slice(0), { ignoreEncryption: true, updateMetadata: false });
        const origCount = loadedDoc ? loadedDoc.getPageCount() : 0;
        const requestedOrder = this.pages.map((pm, idx) => (typeof pm.originalPageIndex === 'number' ? pm.originalPageIndex : idx));
        const isIdentity = (origCount === this.pages.length && requestedOrder.every((oIdx, idx) => oIdx === idx));
        const uniqueValid = (
          requestedOrder.every((oIdx) => oIdx >= 0 && oIdx < origCount) &&
          new Set(requestedOrder).size === requestedOrder.length
        );
        if (isIdentity) {
          outputPdfDoc = loadedDoc;
          inPlacePages = outputPdfDoc.getPages();
        } else if (uniqueValid && loadedDoc.catalog && typeof loadedDoc.catalog.Pages === 'function') {
          // Pure page reorder or page removal (e.g. moving an inserted Form page in Arrange Page Matrix):
          // re-link /Pages /Kids in-place so /AcroForm, /Fields, and every widget stay 100% intact & fillable!
          const origPages = loadedDoc.getPages().slice();
          const pagesNode = loadedDoc.catalog.Pages();
          const pagesRef = loadedDoc.catalog.get(PDFLib.PDFName.of('Pages'));
          const kidsArr = PDFLib.PDFArray.withContext(loadedDoc.context);
          const reorderedPages = [];
          for (const origIdx of requestedOrder) {
            const pObj = origPages[origIdx];
            kidsArr.push(pObj.ref);
            pObj.node.set(PDFLib.PDFName.of('Parent'), pagesRef);
            reorderedPages.push(pObj);
          }
          pagesNode.set(PDFLib.PDFName.of('Kids'), kidsArr);
          pagesNode.set(PDFLib.PDFName.of('Count'), PDFLib.PDFNumber.of(reorderedPages.length));
          outputPdfDoc = loadedDoc;
          inPlacePages = reorderedPages;
        }
      }
    } catch (exInPlace) {
      console.warn('[exportPDF] In-place load fallback to copyPages:', exInPlace);
      outputPdfDoc = null;
      inPlacePages = null;
    }
    if (!outputPdfDoc) {
      outputPdfDoc = await PDFLib.PDFDocument.create();
      if (this.originalFileBytes) {
        try {
          const metaSrc = await PDFLib.PDFDocument.load(this.originalFileBytes.slice(0), { ignoreEncryption: true, updateMetadata: false });
          if (metaSrc) {
            const t = metaSrc.getTitle && metaSrc.getTitle();
            const a = metaSrc.getAuthor && metaSrc.getAuthor();
            const s = metaSrc.getSubject && metaSrc.getSubject();
            const k = metaSrc.getKeywords && metaSrc.getKeywords();
            const c = metaSrc.getCreator && metaSrc.getCreator();
            const p = metaSrc.getProducer && metaSrc.getProducer();
            const cd = metaSrc.getCreationDate && metaSrc.getCreationDate();
            if (t) outputPdfDoc.setTitle(t);
            if (a) outputPdfDoc.setAuthor(a);
            if (s) outputPdfDoc.setSubject(s);
            if (k) {
              const kStr = String(k);
              // Preserve structured PDFEDITOR_* JSON markers intact without stripping commas! (Issue 23)
              if (kStr.includes('PDFEDITOR_HF_RECTS:') || kStr.includes('PDFEDITOR_HF_SLOTS:')) {
                outputPdfDoc.setKeywords([kStr]);
              } else {
                outputPdfDoc.setKeywords(kStr.split(/[;,]/).map(s => s.trim()).filter(Boolean));
              }
            }
            if (c) outputPdfDoc.setCreator(c);
            if (p) outputPdfDoc.setProducer(p);
            if (cd) outputPdfDoc.setCreationDate(cd);
          }
        } catch (_) {}
      }
    }
    const pdfDocCache = new Map();

    const inlineTextRedactions = [];
    for (let i = 0; i < this.pages.length; i++) {
      const pageModel = this.pages[i];
      let page = null;

      if (inPlacePages && inPlacePages[i]) {
        page = inPlacePages[i];
      } else if (pageModel.isBlank && !pageModel.sourcePdfBytes) {
        page = outputPdfDoc.addPage([pageModel.width || 595.28, pageModel.height || 841.89]);
      } else {
        let sourceBytes = pageModel.sourcePdfBytes || this.originalFileBytes;
        let sourceDoc = sourceBytes ? pdfDocCache.get(sourceBytes) : null;
        if (!sourceDoc && sourceBytes) {
          try {
            sourceDoc = await PDFLib.PDFDocument.load(sourceBytes.slice(0), { ignoreEncryption: true });
            pdfDocCache.set(sourceBytes, sourceDoc);
          } catch (exLoad) {
            console.warn(`[exportPDF] Error loading page ${i} sourceDoc:`, exLoad);
            if (this.originalFileBytes && sourceBytes !== this.originalFileBytes) {
              try {
                sourceDoc = await PDFLib.PDFDocument.load(this.originalFileBytes.slice(0), { ignoreEncryption: true });
                pdfDocCache.set(this.originalFileBytes, sourceDoc);
              } catch (_) {}
            }
          }
        }

        if (sourceDoc) {
          const sourcePageCount = sourceDoc.getPageCount ? sourceDoc.getPageCount() : (sourceDoc.getPages ? sourceDoc.getPages().length : 0);
          let reqIdx = (typeof pageModel.originalPageIndex === 'number') ? pageModel.originalPageIndex : i;
          if (reqIdx < 0 || reqIdx >= sourcePageCount) {
            reqIdx = Math.max(0, Math.min(i, sourcePageCount - 1));
          }
          try {
            const [copiedPage] = await outputPdfDoc.copyPages(sourceDoc, [reqIdx]);
            if (copiedPage) {
              page = outputPdfDoc.addPage(copiedPage);
            }
          } catch (exCopy) {
            console.error(`[exportPDF] copyPages error for page ${i}:`, exCopy);
          }
        }

        // Failsafe: if copy failed and page is not yet added, attempt originalFileBytes copy
        if (!page && this.originalFileBytes) {
          try {
            let origDoc = pdfDocCache.get(this.originalFileBytes);
            if (!origDoc) {
              origDoc = await PDFLib.PDFDocument.load(this.originalFileBytes.slice(0), { ignoreEncryption: true });
              pdfDocCache.set(this.originalFileBytes, origDoc);
            }
            const origCount = origDoc.getPageCount();
            const safeIdx = Math.max(0, Math.min(i, origCount - 1));
            const [copiedPage] = await outputPdfDoc.copyPages(origDoc, [safeIdx]);
            if (copiedPage) page = outputPdfDoc.addPage(copiedPage);
          } catch (_) {}
        }

        // Ultimate fallback only if genuinely no source bytes exist anywhere
        if (!page) {
          page = outputPdfDoc.addPage([pageModel.width || 595.28, pageModel.height || 841.89]);
        }
      }

      if (page && page.setRotation) {
        page.setRotation(PDFLib.degrees(((pageModel.rotation || 0) % 360 + 360) % 360));
      }

      // Ensure page dictionary contains standard PDF Transparency Group for seamless alpha compositing
      if (page && page.node) {
        try {
          page.node.set(
            PDFLib.PDFName.of('Group'),
            outputPdfDoc.context.obj({
              Type: 'Group',
              S: 'Transparency',
              CS: 'DeviceRGB'
            })
          );
        } catch (ex_grp) {
          console.warn('Transparency group assignment note:', ex_grp);
        }
      }

      // Helper to parse any color format (hex 3/6, rgb, rgba, named) to PDFLib RGB (0.0 - 1.0)
      const hexToPdfRgb = (colorStr, def) => {
        const fallback = def || { r: 0, g: 0, b: 0 };
        if (!colorStr || typeof colorStr !== 'string') return PDFLib.rgb(fallback.r, fallback.g, fallback.b);
        const s = colorStr.trim().toLowerCase();

        // 1. Hex 6-digit: #RRGGBB
        const hex6 = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(s);
        if (hex6) {
          return PDFLib.rgb(
            Number.parseInt(hex6[1], 16) / 255.0,
            Number.parseInt(hex6[2], 16) / 255.0,
            Number.parseInt(hex6[3], 16) / 255.0
          );
        }

        // 2. Hex 3-digit: #RGB
        const hex3 = /^#?([a-f\d])([a-f\d])([a-f\d])$/i.exec(s);
        if (hex3) {
          return PDFLib.rgb(
            Number.parseInt(hex3[1] + hex3[1], 16) / 255.0,
            Number.parseInt(hex3[2] + hex3[2], 16) / 255.0,
            Number.parseInt(hex3[3] + hex3[3], 16) / 255.0
          );
        }

        // 3. RGB / RGBA: rgb(r, g, b) or rgba(r, g, b, a)
        const rgbMatch = /^rgba?\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(s);
        if (rgbMatch) {
          return PDFLib.rgb(
            Math.min(255, Math.max(0, Number.parseInt(rgbMatch[1], 10))) / 255.0,
            Math.min(255, Math.max(0, Number.parseInt(rgbMatch[2], 10))) / 255.0,
            Math.min(255, Math.max(0, Number.parseInt(rgbMatch[3], 10))) / 255.0
          );
        }

        // 4. Common CSS named colors
        const namedColors = {
          black: [0, 0, 0],
          white: [1, 1, 1],
          red: [1, 0, 0],
          green: [0, 0.5, 0],
          blue: [0, 0, 1],
          yellow: [1, 1, 0],
          cyan: [0, 1, 1],
          magenta: [1, 0, 1],
          gray: [0.5, 0.5, 0.5],
          grey: [0.5, 0.5, 0.5],
          orange: [1, 0.647, 0],
          purple: [0.5, 0, 0.5],
          navy: [0, 0, 0.5],
          teal: [0, 0.5, 0.5],
          maroon: [0.5, 0, 0]
        };
        if (namedColors[s]) {
          const [nr, ng, nb] = namedColors[s];
          return PDFLib.rgb(nr, ng, nb);
        }

        return PDFLib.rgb(fallback.r, fallback.g, fallback.b);
      };

      // Burn Fabric.js Overlay Objects (Text, Blackout Rectangles, Highlights, Images, Drawings)
      if (pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        // Purge any transient/selection overlays before checking for user annotations
        const transientObjs = fc.getObjects().filter(o => o.isPdfImageSelection || o.isSelectionBox || o._isTemp || o.name === 'selectionOverlay');
        transientObjs.forEach(o => fc.remove(o));

        // Deduplicate ONLY exact duplicate promoted image instances (preserving intentional pasted copies)
        const seenPromoted = new Set();
        fc.getObjects().forEach(o => {
          if (o.isPromotedPdfImage && o.originalImageInfo && !o._isUserCopy) {
            const key = `${o.originalImageInfo.xref || 0}_${Math.round(o.left || 0)}_${Math.round(o.top || 0)}`;
            if (seenPromoted.has(key)) {
              fc.remove(o);
            } else {
              seenPromoted.add(key);
            }
          }
        });

        // Detect actual user-authored annotations (including zero-height horizontal or zero-width vertical lines)
        const realObjects = fc.getObjects().filter(o =>
          !o.isPdfImageSelection &&
          !o.isSelectionBox &&
          !o.isCalloutAnchor &&
          !o._isTemp &&
          o.visible !== false &&
          o.opacity > 0 &&
          ((o.width || 0) > 0 || (o.height || 0) > 0)
        );

        // ONLY embed an overlay if the page actually contains user annotations
        if (realObjects.length > 0) {
          fc.discardActiveObject();

          // Reset stale eraser bake flags from any prior export
          realObjects.forEach(o => { if (o.isEraserStroke) o._bakedIntoObject = false; });

          const prevZoom = fc.getZoom ? fc.getZoom() : 1.0;
          const prevWidth = fc.getWidth ? fc.getWidth() : fc.width;
          const prevHeight = fc.getHeight ? fc.getHeight() : fc.height;
          const prevVisibilities = realObjects.map(o => o.visible);

          const cropOffsetX = (Array.isArray(pageModel.viewBox) && Number.isFinite(pageModel.viewBox[0])) ? pageModel.viewBox[0] : 0;
          const cropOffsetY = (Array.isArray(pageModel.viewBox) && Number.isFinite(pageModel.viewBox[1])) ? pageModel.viewBox[1] : 0;

          try {
            // Temporarily normalize zoom to 1.0 for exact 1:1 PDF points export
            if (fc.setZoom) fc.setZoom(1.0);
            if (fc.setDimensions) {
              fc.setDimensions({ width: pageModel.width, height: pageModel.height });
            }
            fc.renderAll();

            for (let objIdx = 0; objIdx < realObjects.length; objIdx++) {
              const targetObj = realObjects[objIdx];
              if (targetObj.isEraserStroke && targetObj._bakedIntoObject) {
                continue;
              }
              const bbox = targetObj.getBoundingRect(true, true);
              if (!bbox || bbox.width <= 0) continue;
              const isLineObj = targetObj.type === 'line' || !!targetObj.isUnderlineObject || !!targetObj.isStrikethroughObject;
              if (!isLineObj && bbox.height <= 0) continue;

              const dynamicPageHeight = (typeof pageModel.height === 'number' && Number.isFinite(pageModel.height) && pageModel.height > 0) ? pageModel.height : (page.getHeight ? page.getHeight() : 841.89);
              const dynamicPageWidth = (typeof pageModel.width === 'number' && Number.isFinite(pageModel.width) && pageModel.width > 0) ? pageModel.width : (page.getWidth ? page.getWidth() : 595.28);

              const left = Math.max(0, bbox.left);
              const top = Math.max(0, bbox.top);
              const right = Math.min(dynamicPageWidth, bbox.left + bbox.width);
              const bottom = Math.min(dynamicPageHeight, bbox.top + Math.max(1, bbox.height));
              const width = right - left;
              const height = Math.max(isLineObj ? 1 : 0, bottom - top);
              if (width <= 0) continue;
              if (!isLineObj && height <= 0) continue;

              // PDF coordinates: origin (0, 0) is at bottom-left corner with CropBox offset respected
              const pdfX = left + cropOffsetX;
              const pdfY = (dynamicPageHeight - bottom) + cropOffsetY;

              const isNativeAnnotOnly = targetObj.isHighlightObject ||
                targetObj.isUnderlineObject ||
                targetObj.isStrikethroughObject ||
                targetObj.isCommentMarkup ||
                targetObj.isRedactionObject ||
                targetObj.isImageUnderline ||
                targetObj.isImageStrikethrough;

              if (isNativeAnnotOnly && targetObj.type !== 'image' && !targetObj.isPromotedPdfImage) {
                continue;
              }

              // Solid borderless whiteout / legacy text deletion masks: draw pure vector PDF rect with borderWidth 0
              // (never rasterize 3x RGBA PNG with 1px transparent black-RGB edge halo that shows boxes in Chrome!)
              if (targetObj.isTextDeletionMask || targetObj.isWhiteoutRect) {
                let fillRgb = PDFLib.rgb(1, 1, 1);
                if (typeof targetObj.fill === 'string' && /^#[0-9a-f]{6}$/i.test(targetObj.fill)) {
                  const hx = targetObj.fill.slice(1);
                  fillRgb = PDFLib.rgb(
                    Number.parseInt(hx.slice(0, 2), 16) / 255,
                    Number.parseInt(hx.slice(2, 4), 16) / 255,
                    Number.parseInt(hx.slice(4, 6), 16) / 255
                  );
                }
                page.drawRectangle({
                  x: pdfX,
                  y: pdfY,
                  width: width,
                  height: height,
                  color: fillRgb,
                  borderWidth: 0
                });
                continue;
              }

              // Non-Latin / Hindi / Devanagari Unicode text (outside WinAnsi 0x00-0xFF) cannot be encoded
              // by PDF-lib StandardFonts — export it as a razor-sharp 3x DPI transparent PNG using the
              // browser's native HarfBuzz OpenType Indic shaper so every matra & conjunct exports flawlessly!
              const isTextObj = targetObj.type === 'i-text' || targetObj.type === 'textbox' || targetObj.type === 'text';
              const hasNonWinAnsiText = isTextObj && /[^\x00-\xFF]/.test(String(targetObj.text || ''));
              if (isTextObj && !hasNonWinAnsiText) {
                continue;
              }

              // Render high-resolution transparent PNG overlay (keeps alpha even with overlapping erasers)
              realObjects.forEach((o, idx) => {
                if (idx === objIdx) {
                  o.visible = true;
                } else if (o.isEraserStroke) {
                  const oBox = o.getBoundingRect(true, true);
                  const overlaps = !(oBox.left > right || oBox.left + oBox.width < left || oBox.top > bottom || oBox.top + oBox.height < top);
                  o.visible = overlaps;
                  if (overlaps) { o._bakedIntoObject = true; }
                } else {
                  o.visible = false;
                }
              });

              fc.renderAll();

              const dataUrl = fc.toDataURL({
                format: 'png',
                quality: 1.0,
                multiplier: 3.0,
                left: left,
                top: top,
                width: width,
                height: height
              });

              const pngImageBytes = await fetch(dataUrl).then(res => res.arrayBuffer());
              const pngImage = await outputPdfDoc.embedPng(pngImageBytes);

              page.drawImage(pngImage, {
                x: pdfX,
                y: pdfY,
                width: width,
                height: height
              });
            }
          } finally {
            // ALWAYS restore visibilities, dimensions, and zoom even if an error occurred
            realObjects.forEach((o, idx) => {
              o.visible = prevVisibilities[idx];
            });
            if (fc.setDimensions) {
              fc.setDimensions({ width: prevWidth, height: prevHeight });
            }
            if (fc.setZoom) fc.setZoom(prevZoom);
            fc.renderAll();
          }

          // Burn Native Latin Text Objects (True ISO 32000-1 text streams with BT, Tf, Tm, Tj, ET)
          // Non-WinAnsi / Hindi / Indic text objects were already exported via 3x DPI shaped PNG above!
          const textObjects = realObjects.filter(o =>
            (o.type === 'i-text' || o.type === 'textbox' || o.type === 'text') &&
            !/[^\x00-\xFF]/.test(String(o.text || ''))
          );
          for (const textObj of textObjects) {
            const textContent = textObj.text || '';
            if (!textContent.trim()) continue;

            const isBold = textObj.fontWeight === 'bold' || textObj.fontWeight === '700' || textObj.fontWeight === '800' || textObj.fontWeight === '900' || Number.parseInt(textObj.fontWeight, 10) >= 600;
            const isItalic = textObj.fontStyle === 'italic' || textObj.fontStyle === 'oblique';
            const fam = (textObj.fontFamily || '').toLowerCase();

            // Font cache per page to avoid redundant font embedding
            const pageFontCache = {};
            const getPdfFont = async (fFam, fBold, fItalic) => {
              const f = (fFam || '').toLowerCase();
              let key = PDFLib.StandardFonts.Helvetica;
              if (f.includes('times') || (f.includes('serif') && !f.includes('sans'))) {
                if (fBold && fItalic) key = PDFLib.StandardFonts.TimesRomanBoldItalic;
                else if (fBold) key = PDFLib.StandardFonts.TimesRomanBold;
                else if (fItalic) key = PDFLib.StandardFonts.TimesRomanItalic;
                else key = PDFLib.StandardFonts.TimesRoman;
              } else if (f.includes('courier') || f.includes('mono')) {
                if (fBold && fItalic) key = PDFLib.StandardFonts.CourierBoldOblique;
                else if (fBold) key = PDFLib.StandardFonts.CourierBold;
                else if (fItalic) key = PDFLib.StandardFonts.CourierOblique;
                else key = PDFLib.StandardFonts.Courier;
              } else {
                if (fBold && fItalic) key = PDFLib.StandardFonts.HelveticaBoldOblique;
                else if (fBold) key = PDFLib.StandardFonts.HelveticaBold;
                else if (fItalic) key = PDFLib.StandardFonts.HelveticaOblique;
                else key = PDFLib.StandardFonts.Helvetica;
              }
              if (!pageFontCache[key]) {
                try {
                  pageFontCache[key] = await outputPdfDoc.embedFont(key);
                } catch (_) {
                  pageFontCache[key] = await outputPdfDoc.embedFont(PDFLib.StandardFonts.Helvetica);
                }
              }
              return pageFontCache[key];
            };

            const embeddedFont = await getPdfFont(fam, isBold, isItalic);

            const rawFontSize = textObj.fontSize || 16;
            const scaleY = textObj.scaleY || 1;
            const fontSize = Math.max(4, Math.round(rawFontSize * scaleY));
            const lineHeight = textObj.lineHeight || 1.16;

            let textColor = PDFLib.rgb(0, 0, 0);
            if (textObj.fill && typeof textObj.fill === 'string') {
              textColor = hexToPdfRgb(textObj.fill, { r: 0, g: 0, b: 0 });
            }

            const left = (typeof textObj.left === 'number') ? textObj.left : 0;
            const top = (typeof textObj.top === 'number') ? textObj.top : 0;
            const pageH = (typeof pageModel.height === 'number' && Number.isFinite(pageModel.height) && pageModel.height > 0) ? pageModel.height : (page.getHeight ? page.getHeight() : 841.89);
            const pageW = (typeof pageModel.width === 'number' && Number.isFinite(pageModel.width) && pageModel.width > 0) ? pageModel.width : (page.getWidth ? page.getWidth() : 595.28);
            const maxAllowedX = Math.max(left + 40, pageW - 18);

            // Watermark dedicated export: preserves rotation angle, true center placement, and alpha opacity
            if (textObj.isWatermark) {
              const wmAngle = (typeof textObj.angle === 'number') ? textObj.angle : -45;
              const wmOpacity = (typeof textObj.opacity === 'number') ? textObj.opacity : 0.3;
              const wmFont = embeddedFont;
              const wmText = textContent.replace(/[^\x00-\xFF]/g, '?');
              const wmColor = textColor;
              const wmFontSize = fontSize;

              let textW = 0;
              try {
                textW = wmFont.widthOfTextAtSize(wmText, wmFontSize);
              } catch (_) {
                textW = wmText.length * wmFontSize * 0.55;
              }
              const textH = wmFont.heightAtSize(wmFontSize);

              const cx = (typeof textObj.left === 'number') ? textObj.left : (pageW / 2);
              const cy = pageH - ((typeof textObj.top === 'number') ? textObj.top : (pageH / 2));

              const pdfRotDeg = -wmAngle;
              const rad = (pdfRotDeg * Math.PI) / 180;
              const halfW = textW / 2;
              const halfH = textH / 2;
              const dx = halfW * Math.cos(rad) - halfH * Math.sin(rad);
              const dy = halfW * Math.sin(rad) + halfH * Math.cos(rad);

              page.drawText(wmText, {
                x: cx - dx,
                y: cy - dy,
                size: wmFontSize,
                font: wmFont,
                color: wmColor,
                opacity: wmOpacity,
                rotate: PDFLib.degrees(pdfRotDeg)
              });
              continue;
            }

            // Extract true wrapped lines from fabric.Textbox (_textLines / textLines)
            // so text boxes wrap cleanly according to their bounded container width
            let lines = [];
            if (textObj._textLines && textObj._textLines.length > 0) {
              lines = textObj._textLines.map(l => (Array.isArray(l) ? l.join('') : (typeof l === 'string' ? l : (l.text || ''))));
            } else if (textObj.textLines && textObj.textLines.length > 0) {
              lines = textObj.textLines;
            } else {
              lines = textContent.split('\n');
            }

            const hasUnderline = !!textObj.underline;
            const hasLinethrough = !!textObj.linethrough;
            let currentY = pageH - top;
            let charCursor = 0;

            for (let lIdx = 0; lIdx < lines.length; lIdx++) {
              const rawLine = lines[lIdx];
              if (!rawLine && rawLine !== '') continue;

              // Advance charCursor past any newlines or line breaks in textContent between wrapped lines
              while (charCursor < textContent.length && (textContent[charCursor] === '\n' || textContent[charCursor] === '\r')) {
                charCursor++;
              }

              const chunks = [];
              let curChunk = null;
              let lineMaxFontSize = fontSize;

              for (let cIdx = 0; cIdx < rawLine.length; cIdx++) {
                const ch = rawLine[cIdx];

                // If textContent has a leading space that was wrapped/split, align cursor
                if (charCursor < textContent.length && textContent[charCursor] !== ch && textContent[charCursor] === ' ') {
                  charCursor++;
                }

                const absoluteCharIdx = Math.min(charCursor, Math.max(0, textContent.length - 1));

                // Resolve style from Fabric's paragraph/unwrapped coordinates
                let cStyle = null;
                if (textObj.styles) {
                  if (typeof textObj.get2DCursorLocation === 'function') {
                    const loc = textObj.get2DCursorLocation(absoluteCharIdx, true);
                    if (loc && textObj.styles[loc.lineIndex]) {
                      cStyle = textObj.styles[loc.lineIndex][loc.charIndex];
                    }
                  }
                  if (!cStyle && textObj.styles[lIdx] && textObj.styles[lIdx][cIdx]) {
                    cStyle = textObj.styles[lIdx][cIdx];
                  }
                }
                if (!cStyle && typeof textObj.getSelectionStyles === 'function') {
                  const selStArr = textObj.getSelectionStyles(absoluteCharIdx, absoluteCharIdx + 1, false);
                  if (selStArr && selStArr.length > 0 && selStArr[0]) {
                    cStyle = selStArr[0];
                  }
                }
                cStyle = cStyle || {};

                charCursor++;

                const chFontSize = Math.max(4, Math.round((cStyle.fontSize || rawFontSize) * scaleY));
                if (chFontSize > lineMaxFontSize) lineMaxFontSize = chFontSize;

                const chBold = cStyle.fontWeight !== undefined
                  ? (cStyle.fontWeight === 'bold' || cStyle.fontWeight === '700' || cStyle.fontWeight === '800' || cStyle.fontWeight === '900' || Number.parseInt(cStyle.fontWeight, 10) >= 600)
                  : isBold;
                const chItalic = cStyle.fontStyle !== undefined
                  ? (cStyle.fontStyle === 'italic' || cStyle.fontStyle === 'oblique')
                  : isItalic;
                const chFam = cStyle.fontFamily || textObj.fontFamily || 'Helvetica';
                const chColorHex = cStyle.fill || (typeof textObj.fill === 'string' ? textObj.fill : (textObj.fill ? String(textObj.fill) : '#000000'));
                const chUnderline = cStyle.underline !== undefined ? !!cStyle.underline : hasUnderline;
                const chLinethrough = cStyle.linethrough !== undefined ? !!cStyle.linethrough : hasLinethrough;
                const chBgHex = cStyle.textBackgroundColor || textObj.textBackgroundColor || null;
                const cleanBgNorm = chBgHex ? String(chBgHex).replace(/\s+/g, '').toLowerCase() : '';
                const isRedact = (cleanBgNorm === '#000000' || cleanBgNorm === '#000' || cleanBgNorm === 'black' || cleanBgNorm === 'rgb(0,0,0)') || (cStyle && cStyle.isRedactionObject);

                if (
                  curChunk &&
                  curChunk.fontSize === chFontSize &&
                  curChunk.isBold === chBold &&
                  curChunk.isItalic === chItalic &&
                  curChunk.fontFamily === chFam &&
                  curChunk.colorHex === chColorHex &&
                  curChunk.underline === chUnderline &&
                  curChunk.linethrough === chLinethrough &&
                  curChunk.bgHex === chBgHex &&
                  curChunk.isRedact === isRedact
                ) {
                  curChunk.text += ch;
                } else {
                  if (curChunk) chunks.push(curChunk);
                  curChunk = {
                    text: ch,
                    fontSize: chFontSize,
                    isBold: chBold,
                    isItalic: chItalic,
                    fontFamily: chFam,
                    colorHex: chColorHex,
                    underline: chUnderline,
                    linethrough: chLinethrough,
                    bgHex: chBgHex,
                    isRedact: isRedact
                  };
                }
              }
              if (curChunk) chunks.push(curChunk);

              // Compute baseline for this line dynamically from lineMaxFontSize
              const currentBaseline = lineMaxFontSize * 0.82;
              const lineY = currentY - currentBaseline + cropOffsetY;
              currentY -= (lineMaxFontSize * lineHeight);

              const sanitizeWinAnsi = (str) => String(str || '')
                .replace(/[\u2018\u2019]/g, "'")
                .replace(/[\u201C\u201D]/g, '"')
                .replace(/[\u2013\u2014]/g, '-')
                .replace(/\u2026/g, '...')
                .replace(/\u00A0/g, ' ')
                .replace(/[^\x20-\x7E\xA0-\xFF]/g, '?');

              if (chunks.length > 0) {
                const rawCharSpacing = (typeof textObj.charSpacing === 'number' && Number.isFinite(textObj.charSpacing)) ? textObj.charSpacing : 0;
                // Compute total line width first to honor left / center / right textAlign and calibrated charSpacing
                const measuredChunks = [];
                let totalLineW = 0;
                for (const chunk of chunks) {
                  const chunkFont = await getPdfFont(chunk.fontFamily, chunk.isBold, chunk.isItalic);
                  const safeChunkText = sanitizeWinAnsi(chunk.text);
                  const extraAdvance = (rawCharSpacing / 1000) * chunk.fontSize * (textObj.scaleX || 1);
                  let chunkW = 0;
                  try {
                    chunkW = chunkFont.widthOfTextAtSize(safeChunkText, chunk.fontSize);
                  } catch (_) {
                    chunkW = safeChunkText.length * chunk.fontSize * 0.55;
                  }
                  if (Math.abs(extraAdvance) > 0.05 && safeChunkText.length > 1) {
                    chunkW = Math.max(2, chunkW + extraAdvance * (safeChunkText.length - 1));
                  }
                  measuredChunks.push({ chunk, chunkFont, safeChunkText, chunkW, extraAdvance });
                  totalLineW += chunkW;
                }

                const boxW = (textObj.width || 0) * (textObj.scaleX || 1);
                let alignShift = 0;
                if (boxW > totalLineW) {
                  if (textObj.textAlign === 'center') alignShift = (boxW - totalLineW) / 2;
                  else if (textObj.textAlign === 'right') alignShift = boxW - totalLineW;
                }

                let curX = left + cropOffsetX + alignShift;
                const textRotDeg = (typeof textObj.angle === 'number' && textObj.angle) ? -textObj.angle : 0;
                for (const { chunk, chunkFont, safeChunkText, chunkW, extraAdvance } of measuredChunks) {
                  if (curX >= maxAllowedX + cropOffsetX) break; // Hard clamp against page overflow
                  const chunkColor = hexToPdfRgb(chunk.colorHex, { r: 0, g: 0, b: 0 });

                  // 1. Render background / blackout redaction rectangle if specified
                  if (chunk.bgHex) {
                    const bgRgb = hexToPdfRgb(chunk.bgHex, { r: 0, g: 0, b: 0 });
                    const rectH = Math.max(chunk.fontSize * 1.15, lineMaxFontSize);
                    const rectY = lineY - (chunk.fontSize * 0.2);
                    page.drawRectangle({
                      x: curX,
                      y: rectY,
                      width: chunkW,
                      height: rectH,
                      color: bgRgb
                    });
                    if (chunk.isRedact) {
                      // Also register for server-side stream sanitization so anything beneath the redacted textbox span is destroyed too
                      const topY = pageH - (rectY + rectH) + cropOffsetY;
                      inlineTextRedactions.push({
                        pageIndex: i,
                        page_index: i,
                        rect: [curX - cropOffsetX, Math.max(0, topY), curX - cropOffsetX + chunkW, Math.max(0, topY + rectH)],
                        bbox: [curX - cropOffsetX, Math.max(0, topY), curX - cropOffsetX + chunkW, Math.max(0, topY + rectH)],
                        fill: [0, 0, 0]
                      });
                    }
                  }

                  // 2. Render text (NEVER emit redacted characters into PDF content stream!)
                  if (!chunk.isRedact) {
                    if (Math.abs(extraAdvance) > 0.05 && !textRotDeg && safeChunkText.length > 1) {
                      let gx = curX;
                      for (let gi = 0; gi < safeChunkText.length; gi++) {
                        const gCh = safeChunkText[gi];
                        page.drawText(gCh, {
                          x: gx,
                          y: lineY,
                          size: chunk.fontSize,
                          font: chunkFont,
                          color: chunkColor
                        });
                        let gw = chunk.fontSize * 0.5;
                        try { gw = chunkFont.widthOfTextAtSize(gCh, chunk.fontSize); } catch (_) {}
                        gx += gw + extraAdvance;
                      }
                    } else {
                      const drawOpts = {
                        x: curX,
                        y: lineY,
                        size: chunk.fontSize,
                        font: chunkFont,
                        color: chunkColor
                      };
                      if (textRotDeg) drawOpts.rotate = PDFLib.degrees(textRotDeg);
                      page.drawText(safeChunkText, drawOpts);
                    }
                  }

                  if (chunk.underline) {
                    const underlineY = lineY - Math.max(1, chunk.fontSize * 0.12);
                    const underlineThickness = Math.max(0.75, chunk.fontSize * 0.08);
                    page.drawLine({
                      start: { x: curX, y: underlineY },
                      end: { x: Math.min(maxAllowedX + cropOffsetX, curX + chunkW), y: underlineY },
                      thickness: underlineThickness,
                      color: chunkColor
                    });
                  }

                  if (chunk.linethrough) {
                    const strikeY = lineY + (chunk.fontSize * 0.28);
                    const strikeThickness = Math.max(0.75, chunk.fontSize * 0.08);
                    page.drawLine({
                      start: { x: curX, y: strikeY },
                      end: { x: Math.min(maxAllowedX + cropOffsetX, curX + chunkW), y: strikeY },
                      thickness: strikeThickness,
                      color: chunkColor
                    });
                  }

                  curX += chunkW;
                }
              } else {
                // Empty line or monolithic fallback
                const safeLine = sanitizeWinAnsi(rawLine);
                const lineX = left + cropOffsetX;

                page.drawText(safeLine, {
                  x: lineX,
                  y: lineY,
                  size: fontSize,
                  font: embeddedFont,
                  color: textColor
                });

                if (hasUnderline && safeLine.length > 0) {
                  let lineWidth = 0;
                  try {
                    lineWidth = embeddedFont.widthOfTextAtSize(safeLine, fontSize);
                  } catch (_) {
                    lineWidth = safeLine.length * fontSize * 0.55;
                  }
                  const underlineY = lineY - Math.max(1, fontSize * 0.12);
                  const underlineThickness = Math.max(0.75, fontSize * 0.08);
                  page.drawLine({
                    start: { x: lineX, y: underlineY },
                    end: { x: Math.min(maxAllowedX, lineX + lineWidth), y: underlineY },
                    thickness: underlineThickness,
                    color: textColor
                  });
                }

                if (hasLinethrough && safeLine.length > 0) {
                  let lineWidth = 0;
                  try {
                    lineWidth = embeddedFont.widthOfTextAtSize(safeLine, fontSize);
                  } catch (_) {
                    lineWidth = safeLine.length * fontSize * 0.55;
                  }
                  const strikeY = lineY + (fontSize * 0.28);
                  const strikeThickness = Math.max(0.75, fontSize * 0.08);
                  page.drawLine({
                    start: { x: lineX, y: strikeY },
                    end: { x: Math.min(maxAllowedX, lineX + lineWidth), y: strikeY },
                    thickness: strikeThickness,
                    color: textColor
                  });
                }
              }
            }
          }
        }
      }
    }

    // ── Object-attached hyperlinks (image / text box / table / shape): rect follows the object's CURRENT
    //    position, rotation and scale, so rotating an image rotates its clickable area too. ────────────────
    try {
      const outPages = outputPdfDoc.getPages();
      for (let li = 0; li < this.pages.length; li++) {
        const pmL = this.pages[li];
        const fcL = pmL && pmL.fabricCanvas;
        const pgL = outPages[li];
        if (!fcL || !pgL || typeof fabric === 'undefined') continue;
        const objsL = fcL.getObjects().filter(o => o && o.linkInfo && o.linkInfo.target);
        for (const o of objsL) {
          const info = o.linkInfo;
          const rr = Array.isArray(info.relRect) && info.relRect.length === 4 ? info.relRect : [0, 0, 1, 1];
          const w = (o.width || 0), h = (o.height || 0);
          const mtx = o.calcTransformMatrix();
          const pts = [[rr[0], rr[1]], [rr[2], rr[1]], [rr[2], rr[3]], [rr[0], rr[3]]].map(([u, v]) =>
            fabric.util.transformPoint(new fabric.Point((u - 0.5) * w, (v - 0.5) * h), mtx));
          const x0 = Math.min(...pts.map(p => p.x)), x1 = Math.max(...pts.map(p => p.x));
          const y0 = Math.min(...pts.map(p => p.y)), y1 = Math.max(...pts.map(p => p.y));
          const H = pgL.getHeight();
          const ctxL = outputPdfDoc.context;
          let action = null;
          if (info.type === 'goto') {
            const tIdx = Math.max(0, Math.min(outPages.length - 1, (Number.parseInt(info.target, 10) || 1) - 1));
            action = ctxL.obj({ Type: 'Action', S: 'GoTo', D: [outPages[tIdx].ref, PDFLib.PDFName.of('XYZ'), 0, outPages[tIdx].getHeight(), null] });
          } else {
            action = ctxL.obj({ Type: 'Action', S: 'URI', URI: PDFLib.PDFString.of(String(info.target)) });
          }
          const annot = ctxL.obj({
            Type: 'Annot', Subtype: 'Link',
            Rect: [x0, H - y1, x1, H - y0],
            Border: [0, 0, 0], F: 4, A: action
          });
          pgL.node.addAnnot(ctxL.register(annot));
          if (info.drawUnderline) {
            pgL.drawLine({ start: { x: x0, y: H - y1 }, end: { x: x1, y: H - y1 }, thickness: 0.9, color: PDFLib.rgb(0.02, 0.4, 0.84) });
          }
        }
      }
    } catch (exLink) {
      console.warn('[exportPDF] Object hyperlink pass notice:', exLink);
    }

    // Append active user's Full Name (and conditionally E-mail when privacy checkbox is unchecked) into PDF metadata
    if (typeof window.applyUserMetadataToPdfDoc === 'function') {
      window.applyUserMetadataToPdfDoc(outputPdfDoc);
    }

    let pdfBytes = await outputPdfDoc.save();

    // Helper to compute canonical bounding box in 1.0x PostScript points using 2D affine matrix transformations
    const getObjBBox = (o) => {
      if (!o) return { left: 0, top: 0, width: 0, height: 0 };
      if (o.type === 'line' && typeof o.calcLinePoints === 'function' && typeof o.calcTransformMatrix === 'function' && typeof fabric !== 'undefined' && fabric.util && fabric.util.transformPoint) {
        const lp = o.calcLinePoints();
        const m = o.calcTransformMatrix();
        const p1 = fabric.util.transformPoint(new fabric.Point(lp.x1, lp.y1), m);
        const p2 = fabric.util.transformPoint(new fabric.Point(lp.x2, lp.y2), m);
        const minX = Math.min(p1.x, p2.x);
        const maxX = Math.max(p1.x, p2.x);
        const minY = Math.min(p1.y, p2.y);
        const maxY = Math.max(p1.y, p2.y);
        const sw = (o.strokeWidth || 2) * Math.max(Math.abs(o.scaleX || 1), Math.abs(o.scaleY || 1));
        return {
          left: minX,
          top: minY,
          width: Math.max(1, maxX - minX),
          height: Math.max(sw, maxY - minY || sw)
        };
      }
      if (typeof o.x1 === 'number' && typeof o.y1 === 'number' && typeof o.x2 === 'number' && typeof o.y2 === 'number') {
        const minX = Math.min(o.x1, o.x2);
        const maxX = Math.max(o.x1, o.x2);
        const minY = Math.min(o.y1, o.y2);
        const maxY = Math.max(o.y1, o.y2);
        const sw = o.strokeWidth || 2;
        return {
          left: minX,
          top: minY,
          width: Math.max(1, maxX - minX),
          height: Math.max(sw, maxY - minY || sw)
        };
      }

      // 2D Affine Matrix Transformation for rotated or transformed objects
      if (o.angle || o.flipX || o.flipY || (o.scaleX !== undefined && o.scaleX !== 1) || (o.scaleY !== undefined && o.scaleY !== 1)) {
        const center = o.getCenterPoint ? o.getCenterPoint() : { x: o.left || 0, y: o.top || 0 };
        const w = (o.width || 0) * Math.abs(o.scaleX || 1);
        const h = (o.height || 0) * Math.abs(o.scaleY || 1);
        const hw = w / 2;
        const hh = h / 2;
        const rad = ((o.angle || 0) * Math.PI) / 180.0;
        const cos = Math.cos(rad);
        const sin = Math.sin(rad);

        // 4 corners in local object space
        const localCorners = [
          { x: -hw, y: -hh },
          { x: hw, y: -hh },
          { x: hw, y: hh },
          { x: -hw, y: hh }
        ];

        let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
        for (let idx = 0; idx < localCorners.length; idx++) {
          const pt = localCorners[idx];
          const gx = center.x + (pt.x * cos - pt.y * sin);
          const gy = center.y + (pt.x * sin + pt.y * cos);
          if (gx < minX) minX = gx;
          if (gx > maxX) maxX = gx;
          if (gy < minY) minY = gy;
          if (gy > maxY) maxY = gy;
        }

        return {
          left: minX,
          top: minY,
          width: Math.max(1, maxX - minX),
          height: Math.max(1, maxY - minY)
        };
      }

      if (typeof o.left === 'number' && typeof o.top === 'number' && typeof o.width === 'number' && typeof o.height === 'number') {
        const sx = Math.abs(o.scaleX || 1);
        const sy = Math.abs(o.scaleY || 1);
        const sw = o.strokeWidth || 0;
        const w = (o.width * sx) + sw;
        const h = (o.height * sy) + sw;
        let left = o.left;
        let top = o.top;
        if (o.originX === 'center') left -= (w / 2);
        else if (o.originX === 'right') left -= w;
        if (o.originY === 'center') top -= (h / 2);
        else if (o.originY === 'bottom') top -= h;
        return {
          left: left,
          top: top,
          width: Math.max(1, w),
          height: Math.max(1, h)
        };
      }

      const b = (o.getBoundingRect) ? o.getBoundingRect(true, true) : { left: 0, top: 0, width: 0, height: 0 };
      return {
        left: b.left,
        top: b.top,
        width: Math.max(1, b.width),
        height: Math.max(1, b.height)
      };
    };

    // Stream-level Destructive Sanitization for all Redactions (canvas boxes + inline textbox redactions)
    const allRedactions = [...inlineTextRedactions];
    for (let i = 0; i < this.pages.length; i++) {
      const p = this.pages[i];
      if (p.fabricCanvas) {
        const redactObjs = p.fabricCanvas.getObjects().filter(o => o.isRedactionObject && o.visible !== false);
        for (const ro of redactObjs) {
          const b = getObjBBox(ro);
          let fillRgb = [0, 0, 0];
          if (ro.fill && typeof ro.fill === 'string') {
            const hex = ro.fill.replace('#', '');
            if (hex.length === 6) {
              fillRgb = [Number.parseInt(hex.substr(0, 2), 16), Number.parseInt(hex.substr(2, 2), 16), Number.parseInt(hex.substr(4, 2), 16)];
            }
          }
          allRedactions.push({
            pageIndex: i,
            page_index: i,
            rect: [b.left, b.top, b.left + b.width, b.top + b.height],
            bbox: [b.left, b.top, b.left + b.width, b.top + b.height],
            fill: fillRgb
          });
        }
      }
    }

    // Sync native PDF annotations (Highlights, Underlines, Strikethroughs, Comments)
    const activeAnnotations = [];
    for (let i = 0; i < this.pages.length; i++) {
      const p = this.pages[i];
      if (p.fabricCanvas) {
        const objs = p.fabricCanvas.getObjects();
        const pageCommentsList = (window._getPageComments ? window._getPageComments(i) : []) || [];
        const effPageW = p.effectiveWidth || p.commentGutter || p.width;
        const hasGutter = effPageW < (p.width - 50);

        // 1. Text format annotations (Highlight, Underline, Strikethrough)
        objs.forEach(o => {
          if (!o.visible || o.isCommentMarkup) return;
          const bbox = getObjBBox(o);
          if (o.isHighlightObject) {
            activeAnnotations.push({
              pageIndex: i,
              type: 'highlight',
              rect: [bbox.left, bbox.top, bbox.left + bbox.width, bbox.top + bbox.height],
              color: o.highlightColor || o.fill || '#ffff00'
            });
          } else if (o.isUnderlineObject || o.isImageUnderline) {
            const sw = (o.strokeWidth && o.strokeWidth > 1) 
              ? (o.strokeWidth * (o.scaleY || 1)) 
              : (o.height ? (o.height * (o.scaleY || 1)) : (o.strokeWidth || 2));
            activeAnnotations.push({
              pageIndex: i,
              type: 'underline',
              rect: [bbox.left, bbox.top, bbox.left + bbox.width, bbox.top + Math.max(2, bbox.height)],
              color: o.underlineColor || o.stroke || o.fill || '#000000',
              strokeWidth: Math.round(sw) || 2
            });
          } else if (o.isStrikethroughObject || o.isImageStrikethrough) {
            const sw = (o.strokeWidth && o.strokeWidth > 1) 
              ? (o.strokeWidth * (o.scaleY || 1)) 
              : (o.height ? (o.height * (o.scaleY || 1)) : (o.strokeWidth || 2));
            activeAnnotations.push({
              pageIndex: i,
              type: 'strikethrough',
              rect: [bbox.left, bbox.top, bbox.left + bbox.width, bbox.top + Math.max(2, bbox.height)],
              color: o.strikethroughColor || o.stroke || o.fill || '#ef4444',
              strokeWidth: Math.round(sw) || o.strokeWidth || 2
            });
          }
          // Note: textbox underlines are already rendered into the PDF content stream above (no duplicate annotation)
        });

        // 2. Comments: Export every comment in pageComments with its exact canonical coordinates, colors, and text
        pageCommentsList.forEach(sc => {
          if (!sc || !sc.rect) return;
          const sLeft = sc.rect.left;
          const sTop = sc.rect.top;
          const sWidth = Math.max(4, sc.rect.width);
          const sHeight = Math.max(4, sc.rect.height);
          const anchorPt = (typeof sc.anchorX === 'number' && typeof sc.anchorY === 'number')
            ? [sc.anchorX, sc.anchorY]
            : [sLeft + sWidth, sTop + (sHeight / 2)];

          // Requirement 1: While saving, the comment pin must ALWAYS be right beside the commented object/text,
          // even if the user dragged the comment card or pin to a distant corner in the interactive canvas.
          const dynPageH = (typeof p.height === 'number' && Number.isFinite(p.height) && p.height > 0) ? p.height : 841.89;
          const savePinX = (sLeft + sWidth + 8 < effPageW - 24)
            ? (sLeft + sWidth + 8)
            : Math.max(4, sLeft - 22);
          const savePinY = Math.max(4, Math.min(dynPageH - 24, sTop - 4));

          activeAnnotations.push({
            id: sc.id || sc.commentId,
            pageIndex: i,
            type: 'comment',
            targetType: sc.targetType || 'text',
            rect: [sLeft, sTop, sLeft + sWidth, sTop + sHeight],
            anchor: anchorPt,
            pinX: savePinX,
            pinY: savePinY,
            color: sc.isImportant ? '#DC2626' : (sc.color || sc.strokeColor || '#FFFF80'),
            strokeColor: sc.isImportant ? '#DC2626' : (sc.strokeColor || sc.color || '#E6DA00'),
            paletteIndex: (typeof sc._paletteIndex === 'number') ? sc._paletteIndex : (typeof sc.paletteIndex === 'number' ? sc.paletteIndex : 0),
            isImportant: !!sc.isImportant,
            text: sc.text || '',
            html: sc.html || '',
            fontFamily: sc.fontFamily || '',
            fontSize: sc.fontSize || null,
            textColor: sc.textColor || '',
            author: sc.author || 'User',
            createdAt: sc.createdAt || '',
            selectedContent: '',
            hasGutter: hasGutter,
            effectiveWidth: effPageW,
            replies: sc.replies || []
          });
        });
      }
    }


    let redactionsAppliedByServer = false;
    if (activeAnnotations.length > 0 || allRedactions.length > 0) {
      const b64Ann = this.arrayBufferToBase64(pdfBytes.buffer || pdfBytes);
      const annResp = await fetch(this._api('/api/save-annotations'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pdf_base64: b64Ann,
          annotations: activeAnnotations,
          redactions: allRedactions,
          password: (this.docSecurity && this.docSecurity.currentPassword) ? this.docSecurity.currentPassword : ''
        })
      });
      if (!annResp.ok) {
        if (allRedactions.length > 0) {
          throw new Error(`Failed to apply destructive redactions during save (HTTP ${annResp.status}). Export aborted to protect redacted data.`);
        }
        console.warn('Native PDF annotation save HTTP error:', annResp.status);
      } else {
        const annData = await annResp.json();
        if (annData.success && annData.pdf_base64) {
          const binStr = atob(annData.pdf_base64);
          const decArr = new Uint8Array(binStr.length);
          for (let k = 0; k < binStr.length; k++) {
            decArr[k] = binStr.charCodeAt(k);
          }
          pdfBytes = decArr;
          if (allRedactions.length > 0) redactionsAppliedByServer = true;
        } else if (allRedactions.length > 0) {
          throw new Error(annData.error || 'Failed to apply destructive redactions during save. Export aborted.');
        }
      }
    }

    if (allRedactions.length > 0 && !redactionsAppliedByServer) {
      // Never swallow redaction failure — abort export rather than leaking unredacted text!
      pdfBytes = await this.applyTrueRedactions(pdfBytes, allRedactions);
    }

    // Retain AES-256 password protection on save if document is protected (never silently export plaintext!)
    if (!skipReEncryption && this.docSecurity && this.docSecurity.isEncrypted) {
      const b64 = this.arrayBufferToBase64(pdfBytes.buffer || pdfBytes);
      const userPw = this.docSecurity.currentPassword || '';
      const ownerPw = this.docSecurity.ownerPassword || userPw;
      const secResp = await fetch(this._api('/api/set-pdf-security'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pdf_base64: b64,
          action: 'protect',
          user_password: userPw,
          owner_password: ownerPw,
          is_restricted: Boolean(this.docSecurity.isRestricted || this.docSecurity.ownerPassword),
          permissions: this.docSecurity.permissions
        })
      });
      if (!secResp.ok) {
        throw new Error(`Re-encryption failed (HTTP ${secResp.status}). Export aborted to prevent unencrypted output.`);
      }
      const secData = await secResp.json();
      if (!secData.success || !secData.pdf_base64) {
        throw new Error(secData.error || 'Re-encryption failed. Export aborted to prevent unencrypted output.');
      }
      const binStr = atob(secData.pdf_base64);
      const encArr = new Uint8Array(binStr.length);
      for (let k = 0; k < binStr.length; k++) {
        encArr[k] = binStr.charCodeAt(k);
      }
      pdfBytes = encArr;
    }

    return pdfBytes;
    } finally {
      for (const item of tempExportCanvases) {
        try {
          if (item.pm.fabricCanvas === item.tempFc) {
            item.pm.fabricCanvas = null;
          }
          item.tempFc.clear();
          item.tempFc.dispose();
        } catch (_) {}
      }
    }
  }

  /**
   * Non-destructive helper for Export to Word/Excel/Images, Split/Extract Pages, Crop/Auto-Trim,
   * Deskew, OCR, and Extract Text:
   * 1. Pre-commits any active uncommitted InlineTextEditor edit or InteractiveTableOverlay table.
   * 2. If any page has live Fabric overlays (Insert Text, Shapes, Images, Stamps, Signatures,
   *    Drawings, Highlights, Redactions) or comments, bakes them cleanly via exportPDF({ skipReEncryption: true })
   *    WITHOUT clearing or mutating the user's live editable canvas state.
   * 3. Otherwise fast-paths directly through getSynchronizedPdfBytes() (zero extra overhead).
   * Returns { buffer: ArrayBuffer, bakedOverlays: boolean }.
   */
  async getBakedPdfBytesForExport(options = {}) {
    const includeOverlays = options.bakeOverlays !== false;
    // Always pre-commit any open inline text edit or active table before reading bytes
    try {
      if (typeof window !== 'undefined' && window.InlineTextEditor) {
        if (window.InlineTextEditor.activeEditor || window.InlineTextEditor._isCommitting || window.InlineTextEditor._activeCommitPromise) {
          await window.InlineTextEditor.commitActiveEditor();
        }
      }
    } catch (eInl) {
      console.warn('[getBakedPdfBytesForExport] Inline edit commit notice:', eInl);
    }
    try {
      if (typeof window !== 'undefined' && window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
        if (typeof window.InteractiveTableOverlay.commitActiveTable === 'function') {
          await window.InteractiveTableOverlay.commitActiveTable();
        }
      }
    } catch (eTbl) {
      console.warn('[getBakedPdfBytesForExport] Table commit notice:', eTbl);
    }

    let hasLiveOverlays = false;
    if (includeOverlays && Array.isArray(this.pages)) {
      for (let i = 0; i < this.pages.length; i++) {
        const p = this.pages[i];
        if (!p) continue;
        if (p.fabricCanvas) {
          const objs = p.fabricCanvas.getObjects().filter(o => o && o.visible !== false && !o.isPdfImageSelection);
          if (objs.length > 0) {
            hasLiveOverlays = true;
            break;
          }
        } else if (typeof window !== 'undefined' && window.StreamingMemoryManager && window.StreamingMemoryManager.overlayStore && window.StreamingMemoryManager.overlayStore.hasObjects(p)) {
          hasLiveOverlays = true;
          break;
        }
        if (typeof window !== 'undefined' && typeof window._getPageComments === 'function') {
          const cmts = window._getPageComments(i) || [];
          if (cmts.length > 0) {
            hasLiveOverlays = true;
            break;
          }
        }
      }
    }

    if (hasLiveOverlays) {
      try {
        const bakedU8 = await this.exportPDF({ skipReEncryption: true });
        if (bakedU8 && bakedU8.byteLength > 0) {
          const buf = bakedU8 instanceof Uint8Array
            ? bakedU8.buffer.slice(bakedU8.byteOffset, bakedU8.byteOffset + bakedU8.byteLength)
            : bakedU8.slice(0);
          return { buffer: buf, bakedOverlays: true };
        }
      } catch (eBake) {
        console.warn('[getBakedPdfBytesForExport] Full overlay bake fallback to synchronized bytes:', eBake);
      }
    }

    const syncBuf = await this.getSynchronizedPdfBytes();
    if (!syncBuf) return { buffer: null, bakedOverlays: false };
    const copyBuf = syncBuf instanceof Uint8Array
      ? syncBuf.buffer.slice(syncBuf.byteOffset, syncBuf.byteOffset + syncBuf.byteLength)
      : syncBuf.slice(0);
    return { buffer: copyBuf, bakedOverlays: false };
  }

  async verifyPassword(password) {
    const srcBuf = this._encryptedOriginalBytes || this.originalFileBytes;
    if (!srcBuf) return { valid: false };
    const b64 = this.arrayBufferToBase64(srcBuf);
    const resp = await fetch(this._api('/api/verify-pdf-password'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pdf_base64: b64, password })
    });
    return await resp.json();
  }

  async setDocumentSecurity(action, userPassword, ownerPassword, permissions, isRestricted = false) {
    if (!this.originalFileBytes) return { success: false };
    const b64 = this.arrayBufferToBase64(this.originalFileBytes);
    const resp = await fetch(this._api('/api/set-pdf-security'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        pdf_base64: b64,
        action,
        user_password: userPassword,
        owner_password: ownerPassword,
        is_restricted: isRestricted,
        permissions,
        current_password: this.docSecurity.currentPassword
      })
    });
    const res = await resp.json();
    if (res.success && res.pdf_base64) {
      const binStr = atob(res.pdf_base64);
      const encArr = new Uint8Array(binStr.length);
      for (let k = 0; k < binStr.length; k++) {
        encArr[k] = binStr.charCodeAt(k);
      }
      const nextBuf = encArr.buffer;
      this._encryptedOriginalBytes = nextBuf;
      this.docSecurity.isEncrypted = res.isEncrypted;
      if (action === 'remove') {
        this.originalFileBytes = nextBuf;
        this.docSecurity = this._defaultSecurityState();
        for (let i = 0; i < this.pages.length; i++) {
          if (this.pages[i]) {
            this.pages[i].sourcePdfBytes = nextBuf;
          }
        }
      } else {
        this.docSecurity.currentPassword = userPassword || '';
        this.docSecurity.ownerPassword = (isRestricted && ownerPassword) ? ownerPassword : null;
        this.docSecurity.isRestricted = Boolean(isRestricted && ownerPassword);
        this.docSecurity.authType = (userPassword && isRestricted && ownerPassword) ? 'both' : ((isRestricted && ownerPassword) ? 'owner' : (userPassword ? 'user' : 'none'));
        if (permissions) this.docSecurity.permissions = permissions;
      }
    }
    return res;
  }

  /**
   * Extracts deep multi-category properties and forensic indicators from the loaded PDF
   */
  async getDocumentProperties(activePageIndex = 0) {
    // Primary Path: Query authoritative ISO 32000-1 / XMP backend endpoint (/api/document-properties)
    // Works accurately in BOTH Streaming Mode (reads server disk doc + history.jsonl directly!) and
    // Standard Mode (full PyMuPDF font resolution, real permissions, cryptographic /Sig verification, XMP History).
    try {
      const smm = (typeof window !== 'undefined') ? window.StreamingMemoryManager : null;
      const docId = (smm && smm.isStreamingEnabled && smm.isStreamingEnabled() && smm.activeServerDocId) ? smm.activeServerDocId : '';
      const payload = {
        pageIndex: Math.max(0, Number(activePageIndex) || 0),
        password: (this.docSecurity && this.docSecurity.currentPassword) ? this.docSecurity.currentPassword : ''
      };
      if (this._certSignedExactBytes) {
        // CRITICAL (ISS-048): Digitally signed PDFs intentionally skip streaming re-sync so qpdf/sanitizer
        // never alters /ByteRange. Always send exact signed bytes to /api/document-properties while still
        // passing docId (if present) so session_history merges into Changes & History!
        payload.pdf_base64 = this.arrayBufferToBase64(this._certSignedExactBytes);
        if (docId) payload.docId = docId;
      } else if (docId) {
        payload.docId = docId;
      } else if (this.originalFileBytes) {
        payload.pdf_base64 = this.arrayBufferToBase64(this.originalFileBytes);
      }
      if (payload.docId || payload.pdf_base64) {
        const hdrs = { 'Content-Type': 'application/json' };
        if (typeof window !== 'undefined' && window._sessionToken) {
          hdrs['X-Session-Token'] = window._sessionToken;
        }
        const resp = await fetch(this._api('/api/document-properties'), {
          method: 'POST',
          headers: hdrs,
          body: JSON.stringify(payload)
        });
        if (resp.ok) {
          const serverProps = await resp.json();
          if (serverProps && serverProps.success && serverProps.general && serverProps.history) {
            return serverProps;
          }
        }
      }
    } catch (errSrvProps) {
      console.warn('[getDocumentProperties] Backend inspector fallback to local scan:', errSrvProps);
    }

    const props = {
      general: {
        title: 'Untitled Document',
        author: 'Unknown',
        subject: 'None',
        keywords: 'None',
        creator: 'Unknown Application',
        producer: 'Unknown Engine',
        version: 'PDF 1.7',
        fileSize: '0 KB',
        pageCount: (this.pages ? this.pages.length : 0),
        linearized: false,
        tagged: false
      },
      engineering: {
        mediaBox: 'N/A',
        cropBox: 'N/A',
        bleedBox: 'N/A',
        aspectRatio: 'N/A',
        fonts: [],
        colorSpaces: ['DeviceRGB'],
        iccProfiles: 'None Detected',
        imageCount: 0,
        vectorCount: 0,
        geospatial: 'No Geospatial Grid (/GEO)'
      },
      compliance: {
        encryption: 'None (Unencrypted)',
        permPrint: 'Allowed (High Resolution)',
        permCopy: 'Allowed (Unrestricted)',
        permModify: 'Allowed (Full Editing)',
        permAnnotate: 'Allowed',
        permForms: 'Allowed',
        formFieldsCount: '0 (None)',
        formTypes: 'None',
        signaturesCount: 0,
        signerInfo: 'No Digital Signatures',
        bookmarksCount: 0,
        hyperlinksCount: 0
      },
      history: {
        createdDate: 'Unknown',
        modifiedDate: 'Unknown',
        timezoneOffset: 'Local UTC',
        eofCount: 1,
        xrefStates: 1,
        incrementalStatus: 'Clean Single Revision',
        xmpDocId: 'None',
        xmpInstId: 'None',
        xmpDate: 'None',
        pdfaStandard: 'None'
      }
    };

    // Calculate file size
    if (this.originalFileBytes) {
      const bytesLen = this.originalFileBytes.byteLength;
      if (bytesLen > 1024 * 1024) {
        props.general.fileSize = (bytesLen / (1024 * 1024)).toFixed(2) + ' MB (' + bytesLen.toLocaleString() + ' bytes)';
      } else {
        props.general.fileSize = (bytesLen / 1024).toFixed(1) + ' KB (' + bytesLen.toLocaleString() + ' bytes)';
      }
    } else {
      props.general.fileSize = 'In-Memory Blank Document';
    }

    // 1. PDF.js Metadata Query
    if (this.pdfjsDoc) {
      try {
        const meta = await this.pdfjsDoc.getMetadata();
        if (meta && meta.info) {
          const info = meta.info;
          if (info.Title) props.general.title = info.Title;
          if (info.Author) props.general.author = info.Author;
          if (info.Subject) props.general.subject = info.Subject;
          if (info.Keywords) props.general.keywords = info.Keywords;
          if (info.Creator) props.general.creator = info.Creator;
          if (info.Producer) props.general.producer = info.Producer;
          if (info.PDFFormatVersion) props.general.version = `PDF ${info.PDFFormatVersion}`;
          if (info.IsLinearized !== undefined) props.general.linearized = Boolean(info.IsLinearized);
          if (info.IsAcroFormPresent) props.compliance.formFieldsCount = 'Present in AcroForm';

          // Dates
          if (info.CreationDate) {
            props.history.createdDate = this._parsePdfDate(info.CreationDate);
          }
          if (info.ModDate) {
            props.history.modifiedDate = this._parsePdfDate(info.ModDate);
          }
        }

        // XMP parsing
        if (meta && meta.metadata) {
          try {
            const rawXml = meta.metadata.getRaw ? meta.metadata.getRaw() : '';
            if (rawXml) {
              const docIdMatch = rawXml.match(/DocumentID[>="']+([^<"'\s]+)/i);
              if (docIdMatch) props.history.xmpDocId = docIdMatch[1];
              const instIdMatch = rawXml.match(/InstanceID[>="']+([^<"'\s]+)/i);
              if (instIdMatch) props.history.xmpInstId = instIdMatch[1];
              const modDateMatch = rawXml.match(/ModifyDate[>="']+([^<"'\s]+)/i);
              if (modDateMatch) props.history.xmpDate = modDateMatch[1];
              const pdfaMatch = rawXml.match(/pdfaid:part[>="']+([^<"'\s]+)/i);
              if (pdfaMatch) props.history.pdfaStandard = `PDF/A-${pdfaMatch[1]}`;
            }
          } catch (e) {
            console.warn('XMP parse issue:', e);
          }
        }

        // Bookmarks (Outline)
        try {
          const outline = await this.pdfjsDoc.getOutline();
          props.compliance.bookmarksCount = (outline && outline.length) ? `${outline.length} Top-level Sections` : '0 (None)';
        } catch (e) {
          props.compliance.bookmarksCount = '0 (None)';
        }
      } catch (err) {
        console.warn('Metadata fetch warning:', err);
      }
    }

    // 2. Active Page Geometry (Dimensions)
    const pageIdx = (activePageIndex >= 0 && this.pages && activePageIndex < this.pages.length) ? activePageIndex : 0;
    const targetPageModel = (this.pages && this.pages.length > 0) ? this.pages[pageIdx] : null;
    if (targetPageModel) {
      const wPt = Math.round(targetPageModel.width);
      const hPt = Math.round(targetPageModel.height);
      const wIn = (wPt / 72).toFixed(2);
      const hIn = (hPt / 72).toFixed(2);
      const wMm = (wPt * 0.352778).toFixed(1);
      const hMm = (hPt * 0.352778).toFixed(1);

      props.engineering.mediaBox = `${wPt} × ${hPt} pt (${wIn} × ${hIn} in / ${wMm} × ${hMm} mm)`;
      props.engineering.cropBox = `${wPt} × ${hPt} pt (Active Viewport)`;
      props.engineering.bleedBox = `${wPt} × ${hPt} pt (Standard Sheet)`;
      const orientation = wPt > hPt ? 'Landscape' : (wPt < hPt ? 'Portrait' : 'Square');
      props.engineering.aspectRatio = `${orientation} (${(wPt / hPt).toFixed(2)} : 1)`;
    }

    // 3. Binary Forensic Scan on originalFileBytes (bounded sampling to avoid multi-MB UI freeze)
    if (this.originalFileBytes) {
      try {
        const u8 = new Uint8Array(this.originalFileBytes);
        const decoder = new TextDecoder('latin1', { fatal: false });
        const MAX_SAMPLE = 512 * 1024;
        let textSample = '';
        if (u8.length <= MAX_SAMPLE * 2) {
          textSample = decoder.decode(u8);
        } else {
          textSample = decoder.decode(u8.subarray(0, MAX_SAMPLE)) + '\n' + decoder.decode(u8.subarray(u8.length - MAX_SAMPLE));
        }

        // Detect PDF Version from header
        const verMatch = textSample.substring(0, 100).match(/%PDF-([0-9\.]+)/);
        if (verMatch) {
          props.general.version = `PDF ${verMatch[1]}`;
        }

        // Count and locate %%EOF occurrences (incremental updates)
        const revisions = [];
        let searchIdx = 0;
        let lastEnd = 0;
        while (searchIdx <= u8.length - 5) {
          if (u8[searchIdx] === 0x25 && u8[searchIdx+1] === 0x25 && u8[searchIdx+2] === 0x45 && u8[searchIdx+3] === 0x4F && u8[searchIdx+4] === 0x46) {
            let endPos = searchIdx + 5;
            while (endPos < u8.length && (u8[endPos] === 0x0D || u8[endPos] === 0x0A || u8[endPos] === 0x20)) {
              endPos++;
            }
            const revNum = revisions.length + 1;
            const revSize = endPos;
            const delta = revSize - lastEnd;
            revisions.push({
              index: revNum,
              endOffset: endPos,
              sizeBytes: revSize,
              sizeFormatted: revSize > 1024 * 1024 ? (revSize / (1024 * 1024)).toFixed(2) + ' MB' : (revSize / 1024).toFixed(1) + ' KB',
              deltaBytes: delta,
              deltaFormatted: delta > 1024 * 1024 ? (delta / (1024 * 1024)).toFixed(2) + ' MB' : (delta / 1024).toFixed(1) + ' KB',
              isOriginal: revNum === 1,
              label: revNum === 1 ? 'Original Base Document' : `Incremental Update Session #${revNum - 1}`
            });
            lastEnd = endPos;
            searchIdx = endPos;
          } else {
            searchIdx++;
          }
        }

        const eofCount = revisions.length > 0 ? revisions.length : 1;
        props.history.eofCount = eofCount;
        props.history.revisions = revisions;
        if (eofCount > 1) {
          props.history.incrementalStatus = `${eofCount} Incremental Update Sessions Detected`;
        } else {
          props.history.incrementalStatus = 'Clean Single Revision (No Appended Edits)';
        }

        // Count startxref occurrences
        const startXrefMatches = textSample.match(/startxref/g);
        props.history.xrefStates = startXrefMatches ? `${startXrefMatches.length} Revision Table(s)` : '1 (Primary)';

        // Tagged PDF detection
        if (textSample.includes('/MarkInfo') && textSample.includes('/Marked true')) {
          props.general.tagged = true;
        }

        // Fast Web View (Linearized) detection
        if (textSample.substring(0, 2048).includes('/Linearized')) {
          props.general.linearized = true;
        }

        // Encryption & actual permissions reflection
        if (this.docSecurity && this.docSecurity.isEncrypted) {
          if (textSample.includes('/AESV3') || textSample.includes('/R 6') || textSample.includes('/R 5')) {
            props.compliance.encryption = 'Standard Security (AES-256 Bit, ISO 32000-2)';
          } else if (textSample.includes('/AESV2') || textSample.includes('/R 4')) {
            props.compliance.encryption = 'Standard Security (AES-128 Bit)';
          } else {
            props.compliance.encryption = 'Standard Security (Protected)';
          }
          const perms = this.docSecurity.permissions || {};
          props.compliance.permPrint = perms.canPrint === false ? 'Restricted by Policy' : 'Allowed';
          props.compliance.permCopy = perms.canCopy === false ? 'Restricted by Policy' : 'Allowed';
          props.compliance.permModify = perms.canModify === false ? 'Restricted by Policy' : 'Allowed';
          props.compliance.permAnnotate = perms.canAnnotate === false ? 'Restricted by Policy' : 'Allowed';
        } else if (textSample.includes('/Encrypt')) {
          props.compliance.encryption = 'Encrypted Dictionary Present';
        }

        // Form Fields detection
        const widgetMatches = textSample.match(/\/Subtype\s*\/Widget/g);
        if (widgetMatches && widgetMatches.length > 0) {
          props.compliance.formFieldsCount = `${widgetMatches.length} Interactive Field(s)`;
          const types = [];
          if (textSample.includes('/FT /Tx')) types.push('Text Boxes');
          if (textSample.includes('/FT /Btn')) types.push('Checkboxes/Radios');
          if (textSample.includes('/FT /Ch')) types.push('Dropdown Lists');
          if (textSample.includes('/FT /Sig')) types.push('Digital Signatures');
          props.compliance.formTypes = types.length ? types.join(', ') : 'Standard Input Fields';
        }

        // Digital Signatures deep extraction
        const sigMatches = textSample.match(/\/Type\s*\/Sig/g);
        props.compliance.signatures = [];
        if (sigMatches && sigMatches.length > 0) {
          props.compliance.signaturesCount = sigMatches.length;
          props.compliance.signerInfo = `${sigMatches.length} Cryptographic Signature(s) Embedded`;

          const sigDictRegex = /<<[^<>]{0,4000}\/Type[ \t\r\n]{0,8}\/Sig[^<>]{0,4000}>>/gi;
          let match;
          while ((match = sigDictRegex.exec(textSample)) !== null) {
            const block = match[0];
            const nameMatch = block.match(/\/Name\s*\(([^)]+)\)/i) || block.match(/\/Name\s*<([0-9a-fA-F]+)>/i);
            const reasonMatch = block.match(/\/Reason\s*\(([^)]+)\)/i);
            const locMatch = block.match(/\/Location\s*\(([^)]+)\)/i);
            const contactMatch = block.match(/\/ContactInfo\s*\(([^)]+)\)/i);
            const dateMatch = block.match(/\/M\s*\(D:([0-9]{4}[0-9]{2}[0-9]{2}[0-9]{2}[0-9]{2}[0-9]{2}[^)]*)\)/i);
            const filterMatch = block.match(/\/Filter\s*\/([a-zA-Z0-9._]+)/i);
            const subFilterMatch = block.match(/\/SubFilter\s*\/([a-zA-Z0-9._]+)/i);

            let rawSigner = nameMatch ? nameMatch[1] : 'Certified Document Signer';
            let signerName = rawSigner;
            let company = 'Enterprise Certificate Authority';
            if (rawSigner.includes('CN=') || rawSigner.includes('O=')) {
              const oMatch = rawSigner.match(/O=([^,\/]+)/);
              if (oMatch) company = oMatch[1].trim();
              const cnMatch = rawSigner.match(/CN=([^,\/]+)/);
              if (cnMatch) signerName = cnMatch[1].trim();
            }
            if (contactMatch && contactMatch[1].includes('@')) {
              const domain = contactMatch[1].split('@')[1];
              if (domain) company = domain.split('.')[0].toUpperCase();
            }

            let validityStr = 'Timestamp Not Present (Unverified)';
            if (dateMatch) {
              const d = dateMatch[1];
              validityStr = `${d.substr(0,4)}-${d.substr(4,2)}-${d.substr(6,2)} ${d.substr(8,2)}:${d.substr(10,2)} UTC (Unverified)`;
            }

            props.compliance.signatures.push({
              signer: signerName,
              company: company,
              status: 'Signature Present (Not Cryptographically Verified)',
              validity: validityStr,
              reason: reasonMatch ? reasonMatch[1] : 'Document Signature Dictionary',
              location: locMatch ? locMatch[1] : 'Not Specified',
              handler: `${filterMatch ? filterMatch[1] : 'Adobe.PPKLite'} (${subFilterMatch ? subFilterMatch[1] : 'adbe.pkcs7.detached'})`
            });
          }

          if (props.compliance.signatures.length === 0) {
            props.compliance.signatures.push({
              signer: 'Unnamed Digital Signer',
              company: 'Not Specified',
              status: 'Signature Present (Not Cryptographically Verified)',
              validity: 'Not Cryptographically Verified',
              reason: 'Digital Signature Field',
              location: 'Not Specified',
              handler: 'Adobe.PPKLite (adbe.pkcs7.detached)'
            });
          }
        }

        // Hyperlinks count
        const linkMatches = textSample.match(/\/Subtype\s*\/Link/g);
        props.compliance.hyperlinksCount = linkMatches ? `${linkMatches.length} Embedded Link(s)` : '0 (None)';

        // Color spaces & ICC
        const colorSpaces = [];
        if (textSample.includes('/DeviceRGB')) colorSpaces.push('DeviceRGB');
        if (textSample.includes('/DeviceCMYK')) colorSpaces.push('DeviceCMYK (Print)');
        if (textSample.includes('/DeviceGray')) colorSpaces.push('DeviceGray');
        if (textSample.includes('/Separation')) colorSpaces.push('Spot Color (Separation)');
        if (colorSpaces.length) props.engineering.colorSpaces = colorSpaces;
        if (textSample.includes('/ICCBased')) {
          props.engineering.iccProfiles = 'Embedded Device-Independent ICC Profile(s)';
        }

        // Images count (accurate sum across pages rather than page count)
        const totalExtractedImages = Array.isArray(this.pageImageRectsMap)
          ? this.pageImageRectsMap.reduce((sum, arr) => sum + (Array.isArray(arr) ? arr.length : 0), 0)
          : 0;
        const imageMatches = textSample.match(/\/Subtype\s*\/Image/g);
        const imgCountVal = Math.max(totalExtractedImages, imageMatches ? imageMatches.length : 0);
        props.engineering.imageCount = imgCountVal > 0 ? `${imgCountVal} Image(s)` : '0 (None)';

        // Vector layout descriptor (avoid scanning binary image streams with false-positive operator regex)
        props.engineering.vectorCount = `${this.pages ? this.pages.length : 0} Vector Page Stream(s)`;

        // Geospatial detection
        if (textSample.includes('/Subtype /GEO') || textSample.includes('/LGIDict') || textSample.includes('/Measure')) {
          props.engineering.geospatial = 'Geodetic Coordinate Registration (/GEO Active)';
        }

        // Fonts extraction
        const fontMatches = textSample.match(/\/BaseFont\s*\/([A-Za-z0-9\+\-_]+)/g);
        if (fontMatches) {
          const uniqueFonts = [...new Set(fontMatches.map(f => f.replace('/BaseFont', '').replace('/', '').trim()))];
          props.engineering.fonts = uniqueFonts.map(fName => {
            const isSubset = fName.length > 7 && fName.charAt(6) === '+';
            const cleanName = isSubset ? fName.substring(7) : fName;
            return {
              name: cleanName,
              rawName: fName,
              status: isSubset ? 'Embedded Subset' : 'Fully Embedded / System'
            };
          });
        }
      } catch (err) {
        console.warn('Forensic byte scan warning:', err);
      }
    }

    return props;
  }

  /**
   * Returns a Uint8Array slice of the document up to a specific historical revision's %%EOF offset
   */
  getRevisionBytes(endOffset) {
    if (!this.originalFileBytes) return null;
    const maxLen = Math.min(endOffset || this.originalFileBytes.byteLength, this.originalFileBytes.byteLength);
    return new Uint8Array(this.originalFileBytes.slice(0, maxLen));
  }

  _parsePdfDate(pdfDateStr) {
    if (!pdfDateStr) return 'Unknown';
    const clean = pdfDateStr.replace(/^D:/, '');
    const match = clean.match(/^(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([+\-Z])?(\d{2})?'?(\d{2})?'?/);
    if (!match) return pdfDateStr;

    const year = match[1];
    const month = match[2] || '01';
    const day = match[3] || '01';
    const hour = match[4] || '00';
    const min = match[5] || '00';
    const sec = match[6] || '00';
    const tzSign = match[7] || '';
    const tzH = match[8] || '';
    const tzM = match[9] || '';

    let formatted = `${year}-${month}-${day} ${hour}:${min}:${sec}`;
    if (tzSign && tzSign !== 'Z') {
      formatted += ` (UTC ${tzSign}${tzH}:${tzM})`;
    } else if (tzSign === 'Z') {
      formatted += ' (UTC)';
    }
    return formatted;
  }

  /**
   * Truly deletes an embedded image from the PDF binary structure via server PyMuPDF
   */
  async deletePdfImage(pageIndex, imageInfo, fillColor = null) {
    if (pageIndex < 0 || pageIndex >= this.pages.length) {
      throw new Error('Invalid page index');
    }
    const pageModel = this.pages[pageIndex];
    if (!pageModel || (!pageModel.sourcePdfBytes && !pageModel.serverDocId)) {
      throw new Error('Page has no source PDF bytes');
    }
    let srcBytesForOp = pageModel.sourcePdfBytes;
    let opPageIndex = pageModel.originalPageIndex;
    if (!srcBytesForOp && pageModel.serverDocId && pageModel.pageUid && window.StreamingMemoryManager) {
      srcBytesForOp = await window.StreamingMemoryManager.fetchSinglePageBytes(pageModel.serverDocId, pageModel.pageUid);
      opPageIndex = 0;
    } else if (!srcBytesForOp && typeof this.getSynchronizedPdfBytes === 'function') {
      srcBytesForOp = await this.getSynchronizedPdfBytes();
    }
    if (!srcBytesForOp) {
      throw new Error('Page has no source PDF bytes');
    }

    const prevBytes = srcBytesForOp.slice(0);
    const prevRects = (pageModel.imageRects || []).slice(0);

    // Convert sourcePdfBytes to base64
    const bytes = new Uint8Array(prevBytes);
    let binary = '';
    const len = bytes.byteLength;
    for (let k = 0; k < len; k += 8192) {
      binary += String.fromCharCode.apply(null, bytes.subarray(k, Math.min(k + 8192, len)));
    }
    const base64Str = btoa(binary);

    const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/delete-pdf-image') : '/api/delete-pdf-image';
      const targetBbox = imageInfo.bbox || (
        imageInfo.pdfRect 
          ? [imageInfo.pdfRect.left, imageInfo.pdfRect.top, imageInfo.pdfRect.left + imageInfo.pdfRect.width, imageInfo.pdfRect.top + imageInfo.pdfRect.height]
          : [imageInfo.left, imageInfo.top, imageInfo.left + imageInfo.width, imageInfo.top + imageInfo.height]
      );

      const res = await fetch(apiUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pdf_base64: base64Str,
          page_index: opPageIndex,
          xref: imageInfo.xref || 0,
          bbox: targetBbox,
          fill_color: fillColor,
          password: (this.docSecurity && this.docSecurity.currentPassword) || ''
        })
      });

      if (!res.ok) {
        let errMsg = `Server HTTP ${res.status}`;
        try {
          const errJson = await res.json();
          if (errJson && errJson.error) errMsg = errJson.error;
        } catch (_) {}
        throw new Error(errMsg);
      }

    const json = await res.json();
    if (!json.success || !json.pdf_base64) {
      throw new Error(json.error || 'Failed to erase image from PDF');
    }

    // Decode returned sanitized PDF bytes
    const binaryStr = atob(json.pdf_base64);
    const newBytesU8 = new Uint8Array(binaryStr.length);
    for (let i = 0; i < binaryStr.length; i++) {
      newBytesU8[i] = binaryStr.charCodeAt(i);
    }
    const newBytes = newBytesU8.buffer;

    // Update in-memory PDF representations
    await this.applyNewPdfBytes(newBytes, pageIndex, json.remaining_rects);

    return {
      prevBytes,
      newBytes,
      prevRects,
      newRects: json.remaining_rects
    };
  }

  /**
   * Retrieves high-resolution raster data URL for an embedded PDF image
   */
  async getPdfImageData(pageIndex, imageInfo, dpi = 300) {
    if (pageIndex < 0 || pageIndex >= this.pages.length) return null;
    const pageModel = this.pages[pageIndex];
    if (!pageModel || (!pageModel.sourcePdfBytes && !pageModel.serverDocId)) return null;
    let srcBytesForImg = pageModel.sourcePdfBytes;
    let imgPageIdx = pageModel.originalPageIndex;
    if (!srcBytesForImg && pageModel.serverDocId && pageModel.pageUid && window.StreamingMemoryManager) {
      try {
        srcBytesForImg = await window.StreamingMemoryManager.fetchSinglePageBytes(pageModel.serverDocId, pageModel.pageUid);
        imgPageIdx = 0;
      } catch (_) {
        return null;
      }
    }
    if (!srcBytesForImg) return null;

    const bytes = new Uint8Array(srcBytesForImg);
    let binary = '';
    const len = bytes.byteLength;
    for (let k = 0; k < len; k += 8192) {
      binary += String.fromCharCode.apply(null, bytes.subarray(k, Math.min(k + 8192, len)));
    }
    const base64Str = btoa(binary);

    const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/get-pdf-image') : '/api/get-pdf-image';
    const targetBbox = imageInfo.bbox || (
      imageInfo.pdfRect 
        ? [imageInfo.pdfRect.left, imageInfo.pdfRect.top, imageInfo.pdfRect.left + imageInfo.pdfRect.width, imageInfo.pdfRect.top + imageInfo.pdfRect.height]
        : [imageInfo.left, imageInfo.top, imageInfo.left + imageInfo.width, imageInfo.top + imageInfo.height]
    );

    const res = await fetch(apiUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        pdf_base64: base64Str,
        page_index: imgPageIdx,
        xref: imageInfo.xref || 0,
        bbox: targetBbox,
        dpi: dpi || 300,
        password: (this.docSecurity && this.docSecurity.currentPassword) || ''
      })
    });

    if (!res.ok) return null;
    const json = await res.json();
    return (json && json.success) ? json.image_data_url : null;
  }

  /**
   * Performs server-side destructive stream redactions, permanently eradicating underlying text and images
   */
  async applyTrueRedactions(pdfArrayBuffer, redactionsList) {
    if (!redactionsList || redactionsList.length === 0) return pdfArrayBuffer;

    const bytes = new Uint8Array(pdfArrayBuffer);
    let binary = '';
    const len = bytes.byteLength;
    for (let k = 0; k < len; k += 8192) {
      binary += String.fromCharCode.apply(null, bytes.subarray(k, Math.min(k + 8192, len)));
    }
    const base64Str = btoa(binary);

    const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/apply-redactions') : '/api/apply-redactions';
    const res = await fetch(apiUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        pdf_base64: base64Str,
        redactions: redactionsList,
        password: (this.docSecurity && this.docSecurity.currentPassword) ? this.docSecurity.currentPassword : ''
      })
    });

    if (!res.ok) throw new Error(`Server HTTP ${res.status}`);
    const json = await res.json();
    if (!json || !json.success || !json.pdf_base64) {
      throw new Error(json.error || 'Server stream redaction failed');
    }

    const binaryStr = atob(json.pdf_base64);
    const newBytesU8 = new Uint8Array(binaryStr.length);
    for (let i = 0; i < binaryStr.length; i++) {
      newBytesU8[i] = binaryStr.charCodeAt(i);
    }
    return newBytesU8;
  }

  /**
   * Applies new or restored PDF bytes to the engine and page models
   */
  /**
   * Option A — Stateless Single-Page Transfer:
   * Extracts a standalone 1-page PDF ArrayBuffer for pageIndex (~0.35 MB instead of 11.9 MB on a 171-page PDF!).
   * Uses a WeakMap-cached PDFLib.PDFDocument per source buffer so repeated extractions take <15ms,
   * and returns the buffer in 0ms if the page is already a single-page slice!
   * Returns null for blank or encrypted documents (caller gracefully uses full-document buffer).
   */
  async extractSinglePageBytes(pageIndex) {
    try {
      const pm = (this.pages && pageIndex >= 0 && pageIndex < this.pages.length) ? this.pages[pageIndex] : null;
      if (!pm || pm.isBlank || !pm.sourcePdfBytes) return null;
      if (this.docSecurity && this.docSecurity.currentPassword) return null;
      if (pm._isSinglePageSlice || (pm.originalPageIndex === 0 && pm.pdfjsDoc && pm.pdfjsDoc.numPages === 1)) {
        return pm.sourcePdfBytes;
      }
      if (typeof PDFLib === 'undefined' || !PDFLib.PDFDocument) return null;
      if (!this._pdfLibParseCache) this._pdfLibParseCache = new WeakMap();
      let parsedDoc = this._pdfLibParseCache.get(pm.sourcePdfBytes);
      if (!parsedDoc) {
        parsedDoc = await PDFLib.PDFDocument.load(pm.sourcePdfBytes.slice(0), { ignoreEncryption: true });
        this._pdfLibParseCache.set(pm.sourcePdfBytes, parsedDoc);
      }
      const origIdx = (typeof pm.originalPageIndex === 'number' && pm.originalPageIndex >= 0) ? pm.originalPageIndex : pageIndex;
      if (origIdx >= parsedDoc.getPageCount()) return null;
      const oneDoc = await PDFLib.PDFDocument.create();
      const [copied] = await oneDoc.copyPages(parsedDoc, [origIdx]);
      oneDoc.addPage(copied);
      const outU8 = await oneDoc.save({ useObjectStreams: false });
      return outU8.buffer.slice(outU8.byteOffset, outU8.byteOffset + outU8.byteLength);
    } catch (e) {
      console.warn('[SinglePageTransfer] extractSinglePageBytes fallback to full doc:', e);
      return null;
    }
  }

  /**
   * Option A — Stateless Single-Page Mutation Apply:
   * Updates ONLY pages[pageIndex] with a returned 1-page PDF slice without destroying or reloading
   * this.pdfjsDoc for the remaining pages (keeps all 170 untouched pages instant and zero-overhead!).
   * Full document splicing happens lazily on Save/Export via getSynchronizedPdfBytes().
   */
  async applySinglePageMutation(pageIndex, singlePageArrayBuffer, newImageRects = null) {
    this._certSignedExactBytes = null;
    if (!this.pages || pageIndex < 0 || pageIndex >= this.pages.length) {
      return this.applyNewPdfBytes(singlePageArrayBuffer, pageIndex, newImageRects);
    }
    const targetPage = this.pages[pageIndex];
    const sharedBytes = (singlePageArrayBuffer instanceof Uint8Array)
      ? singlePageArrayBuffer.buffer.slice(singlePageArrayBuffer.byteOffset, singlePageArrayBuffer.byteOffset + singlePageArrayBuffer.byteLength)
      : singlePageArrayBuffer.slice(0);

    const loadingTask = pdfjsLib.getDocument({
      data: sharedBytes.slice(0),
      useSystemFonts: true,
      disableFontFace: false,
      cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
      cMapPacked: true,
      standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
    });
    const singleDoc = await loadingTask.promise;

    // Cleanly dispose previous single-page pdfjsDoc if this page was previously sliced
    const prevDoc = targetPage.pdfjsDoc;
    const prevBytes = targetPage.sourcePdfBytes;
    if (prevDoc && prevDoc !== this.pdfjsDoc && prevDoc !== singleDoc) {
      if (this.pdfjsDocCache) {
        if (prevBytes && this.pdfjsDocCache.get(prevBytes) === prevDoc) {
          this.pdfjsDocCache.delete(prevBytes);
        } else {
          for (const [k, v] of this.pdfjsDocCache.entries()) {
            if (v === prevDoc) { this.pdfjsDocCache.delete(k); break; }
          }
        }
      }
      this._destroyPdfJsDoc(prevDoc);
    }
    if (this.pdfjsDocCache) {
      this.pdfjsDocCache.set(sharedBytes, singleDoc);
    }

    delete targetPage.pdfjsPage;
    targetPage.pdfjsDoc = singleDoc;
    targetPage.sourcePdfBytes = sharedBytes;
    targetPage.originalPageIndex = 0;
    targetPage._isSinglePageSlice = true;
    targetPage.isPrimaryDoc = false;
    targetPage.isBlank = false;
    targetPage._rotationDirty = false;
    if (newImageRects) targetPage.imageRects = newImageRects;

    try {
      const pdfjsPage = await singleDoc.getPage(1);
      const vp = pdfjsPage.getViewport({ scale: 1.0 });
      if (vp && vp.width > 0 && vp.height > 0) {
        targetPage.width = vp.width;
        targetPage.height = vp.height;
        targetPage.viewBox = Array.isArray(pdfjsPage.view) ? [...pdfjsPage.view] : [0, 0, vp.width, vp.height];
        targetPage.rotation = ((pdfjsPage.rotate || 0) % 360 + 360) % 360;
      }
    } catch (_) {}
  }

  async applyNewPdfBytes(pdfArrayBuffer, pageIndex, newImageRects = null) {
    this._certSignedExactBytes = null;
    const sharedBytes = (pdfArrayBuffer instanceof Uint8Array)
      ? pdfArrayBuffer.buffer.slice(pdfArrayBuffer.byteOffset, pdfArrayBuffer.byteOffset + pdfArrayBuffer.byteLength)
      : pdfArrayBuffer.slice(0);

    const loadingTask = pdfjsLib.getDocument({
      data: sharedBytes.slice(0),
      useSystemFonts: true,
      disableFontFace: false,
      cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
      cMapPacked: true,
      standardFontDataUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/standard_fonts/'
    });
    const newDoc = await loadingTask.promise;
    const totalDocPages = newDoc ? (newDoc.numPages || 0) : 0;

    // Single-page mutation on a multi-page document: isolate to targetPage without destroying this.pdfjsDoc!
    if (totalDocPages === 1 && this.pages.length > 1 && pageIndex !== undefined && this.pages[pageIndex]) {
      const targetPage = this.pages[pageIndex];
      const prevDoc = targetPage.pdfjsDoc;
      const prevBytes = targetPage.sourcePdfBytes;
      if (prevDoc && prevDoc !== this.pdfjsDoc && prevDoc !== newDoc) {
        if (this.pdfjsDocCache) {
          if (prevBytes && this.pdfjsDocCache.get(prevBytes) === prevDoc) {
            this.pdfjsDocCache.delete(prevBytes);
          } else {
            for (const [k, v] of this.pdfjsDocCache.entries()) {
              if (v === prevDoc) { this.pdfjsDocCache.delete(k); break; }
            }
          }
        }
        this._destroyPdfJsDoc(prevDoc);
      }
      if (this.pdfjsDocCache) this.pdfjsDocCache.set(sharedBytes, newDoc);
      delete targetPage.pdfjsPage;
      targetPage.pdfjsDoc = newDoc;
      targetPage.sourcePdfBytes = sharedBytes;
      targetPage.originalPageIndex = 0;
      targetPage._isSinglePageSlice = true;
      targetPage.isBlank = false;
      targetPage._rotationDirty = false;
      if (newImageRects) targetPage.imageRects = newImageRects;
      return;
    }

    this.originalFileBytes = sharedBytes;
    const oldDoc = this.pdfjsDoc;
    this.pdfjsDoc = newDoc;
    if (oldDoc && oldDoc !== newDoc) this._destroyPdfJsDoc(oldDoc);

    if (this.pdfjsDocCache) {
      this.pdfjsDocCache.forEach(doc => {
        if (doc !== newDoc) this._destroyPdfJsDoc(doc);
      });
      this.pdfjsDocCache.clear();
    }

    // Update sourcePdfBytes and pdfjsDoc for all pages referencing the document
    {
      // Trim trailing pageModel entries when a backend mutation removes pages (e.g., Remove ToC Page, Remove Blank Pages)
      if (totalDocPages > 0 && this.pages.length > totalDocPages) {
        const removedPages = this.pages.splice(totalDocPages);
        removedPages.forEach((rp) => {
          try {
            if (rp && rp.fabricCanvas && typeof rp.fabricCanvas.dispose === 'function') {
              rp.fabricCanvas.dispose();
              rp.fabricCanvas = null;
            }
          } catch (_) {}
          try {
            if (rp && rp.pageElement && rp.pageElement.parentNode) {
              rp.pageElement.parentNode.removeChild(rp.pageElement);
            }
          } catch (_) {}
        });
      }

      for (let idx = 0; idx < this.pages.length; idx++) {
        const p = this.pages[idx];
        delete p.pdfjsPage;
        p.pdfjsDoc = this.pdfjsDoc;
        p.sourcePdfBytes = sharedBytes;
        p.originalPageIndex = idx;
        p._isSinglePageSlice = false;
        if (idx < totalDocPages) {
          p.isBlank = false;
          p._rotationDirty = false;
          try {
            const pdfjsPage = await this.pdfjsDoc.getPage(idx + 1);
            const vp = pdfjsPage.getViewport({ scale: 1.0 });
            if (vp && vp.width > 0 && vp.height > 0) {
              p.width = vp.width;
              p.height = vp.height;
              p.viewBox = Array.isArray(pdfjsPage.view) ? [...pdfjsPage.view] : [0, 0, vp.width, vp.height];
              p.rotation = ((pdfjsPage.rotate || 0) % 360 + 360) % 360;
            }
          } catch (_) {}
        }
      }

      // Append new pageModel entries if the backend added overflow/continuation pages (e.g., multi-page tables)
      if (totalDocPages > this.pages.length) {
        for (let idx = this.pages.length; idx < totalDocPages; idx++) {
          const pdfjsPage = await this.pdfjsDoc.getPage(idx + 1);
          const viewport = pdfjsPage.getViewport({ scale: 1.0 });
          this.pageCounter++;
          this.pages.push({
            id: `page_${this.pageCounter}_${Date.now()}`,
            sourcePdfBytes: sharedBytes,
            originalPageIndex: idx,
            docSignature: this.activeDocSignature,
            docId: this.activeDocId,
            isBlank: false,
            isPrimaryDoc: true,
            pdfjsDoc: this.pdfjsDoc,
            rotation: ((pdfjsPage.rotate || 0) % 360 + 360) % 360,
            width: viewport.width,
            height: viewport.height,
            viewBox: Array.isArray(pdfjsPage.view) ? [...pdfjsPage.view] : [0, 0, viewport.width, viewport.height],
            fabricCanvas: null,
            annotations: [],
            imageRects: []
          });
        }
      }

      if (pageIndex !== undefined && this.pages[pageIndex] && newImageRects) {
        this.pages[pageIndex].imageRects = newImageRects;
      }
    }
  }
};
