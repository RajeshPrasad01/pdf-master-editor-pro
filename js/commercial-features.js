/**
 * Commercial PDF Feature Suite Frontend Controller for PDF Master Editor Pro
 * Orchestrates all 10 commercial features + Context-Aware Dynamic Feature Bars
 * with permanent main-menu backup triggers, Undo/Redo support, and strict XSS escaping.
 */
(function () {
  'use strict';

  const SIG_VAULT_KEY = 'pdfEditorPro_signatureVault_v1';

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function apiUrl(endpoint) {
    return typeof window._getApiEndpoint === 'function' ? window._getApiEndpoint(endpoint) : endpoint;
  }

  function toast(msg, type = 'info', duration = 3200) {
    if (typeof window.showToast === 'function') {
      window.showToast(msg, type, duration);
    }
  }

  function auditAction(actionCode, details, pageIndex = null) {
    try {
      const pIdx = typeof pageIndex === 'number'
        ? pageIndex
        : (typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0);
      if (typeof window.dispatchSessionAction === 'function') {
        window.dispatchSessionAction(actionCode, details, pIdx);
      }
    } catch (_) {}
  }

  function hasOpenDoc() {
    return Boolean(window.engine && window.engine.pages && window.engine.pages.length > 0);
  }

  function requireDoc() {
    if (!hasOpenDoc()) {
      toast('Open Document or page first', 'warning', 2800);
      return false;
    }
    return true;
  }

  function arrayBufferToBase64(buf) {
    const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunk, bytes.length)));
    }
    return window.btoa(binary);
  }

  function base64ToUint8Array(b64) {
    const clean = (b64 || '').includes(',') ? b64.split(',')[1] : (b64 || '');
    const bin = window.atob(clean);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  let _lastGetPdfBakedOverlays = false;

  async function getCurrentPdfBase64AndBuffer(opts = {}) {
    const eng = window.engine;
    if (!eng || !eng.pages || eng.pages.length === 0) return { buffer: null, base64: null, bakedOverlays: false };
    let buf = null;
    let bakedOverlays = false;
    if (typeof eng.getBakedPdfBytesForExport === 'function') {
      const res = await eng.getBakedPdfBytesForExport({ bakeOverlays: opts.bakeOverlays !== false });
      buf = res && res.buffer ? res.buffer : null;
      bakedOverlays = Boolean(res && res.bakedOverlays);
    }
    _lastGetPdfBakedOverlays = bakedOverlays;
    if (!buf && typeof eng.getSynchronizedPdfBytes === 'function') {
      buf = await eng.getSynchronizedPdfBytes();
    }
    if (!buf && eng.pages[0] && eng.pages[0].sourcePdfBytes) {
      buf = eng.pages[0].sourcePdfBytes;
    }
    if (!buf && eng.originalFileBytes) {
      buf = eng.originalFileBytes;
    }
    if (!buf) return { buffer: null, base64: null, bakedOverlays: false };
    const copyBuf = buf instanceof Uint8Array
      ? buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
      : buf.slice(0);
    return { buffer: copyBuf, base64: arrayBufferToBase64(copyBuf), bakedOverlays };
  }

  function getDocPassword() {
    return (window.engine && window.engine.docSecurity && window.engine.docSecurity.currentPassword) || null;
  }

  function getDocFilename() {
    return (typeof window.getCurrentLoadedFileName === 'function' && window.getCurrentLoadedFileName()) || 'document.pdf';
  }

  async function postJson(endpoint, payload) {
    const res = await fetch(apiUrl(endpoint), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {})
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) {
      throw new Error(data.error || `Request failed (HTTP ${res.status})`);
    }
    return data;
  }

  function downloadBase64File(b64, filename, mimeType = 'application/octet-stream') {
    const u8 = base64ToUint8Array(b64);
    const blob = new Blob([u8], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename || 'download';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(url);
      a.remove();
    }, 300);
  }

  function downloadTextFile(text, filename, mimeType = 'text/plain;charset=utf-8') {
    const blob = new Blob([text], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename || 'export.txt';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(url);
      a.remove();
    }, 300);
  }

  async function applyMutatedPdf(updatedB64, prevBuffer, description, opts = {}) {
    const u8 = base64ToUint8Array(updatedB64);
    const newBuf = u8.buffer.slice(0);
    // Clear stale promoted PDF image copies (and if Fabric overlays were baked into the PDF prior to
    // Crop / Deskew / Flatten / Enhance, clear them from the live canvas so they are never doubled!)
    if (typeof window.clearImageSelection === 'function') {
      try { window.clearImageSelection(); } catch (_) {}
    }
    const clearBaked = (opts && opts.clearBakedFabric !== undefined) ? Boolean(opts.clearBakedFabric) : _lastGetPdfBakedOverlays;
    _lastGetPdfBakedOverlays = false;
    if (window.engine && Array.isArray(window.engine.pages)) {
      window.engine.pages.forEach(p => {
        if (p && p.fabricCanvas) {
          if (clearBaked) {
            p.fabricCanvas.clear();
          } else {
            const stale = p.fabricCanvas.getObjects().filter(o => o.isPromotedPdfImage || o.isPdfImageSelection);
            stale.forEach(o => p.fabricCanvas.remove(o));
            p.fabricCanvas.discardActiveObject();
          }
        }
      });
    }
    if (window.engine && typeof window.engine.applyNewPdfBytes === 'function') {
      await window.engine.applyNewPdfBytes(newBuf);
    }
    // Keep Phase 2/3 streaming server document synchronized so Edit Text, Reflow & Delta routes
    // immediately read the newly OCR'd / Enhanced / Cropped PDF instead of stale pre-mutation bytes!
    // (Skip re-sync when opts.skipStreamingResync is set, e.g. cryptographically signed PDFs whose
    // exact /ByteRange bytes must never be altered by qpdf linearization or sanitizer rewrites.)
    if (!(opts && opts.skipStreamingResync)
        && window.StreamingMemoryManager
        && typeof window.StreamingMemoryManager.isStreamingEnabled === 'function'
        && window.StreamingMemoryManager.isStreamingEnabled()
        && window.StreamingMemoryManager.activeServerDocId) {
      try {
        const resyncMeta = await window.StreamingMemoryManager.uploadDocumentChunked(newBuf, getDocFilename(), {
          purpose: 'base',
          password: getDocPassword() || null
        });
        if (resyncMeta && resyncMeta.docId && window.engine) {
          window.engine.serverDocId = resyncMeta.docId;
          const srvPages = Array.isArray(resyncMeta.pages) ? resyncMeta.pages : [];
          if (Array.isArray(window.engine.pages)) {
            window.engine.pages.forEach((pm, idx) => {
              if (!pm) return;
              pm.serverDocId = resyncMeta.docId;
              if (srvPages[idx] && srvPages[idx].pageUid) {
                pm.pageUid = srvPages[idx].pageUid;
              }
            });
          }
        }
      } catch (syncErr) {
        console.warn('[applyMutatedPdf] Streaming server re-sync notice:', syncErr);
      }
    }
    // Refresh backend image bounding boxes to match the new cropped/deskewed page coordinates
    if (window.engine && typeof window.engine.extractImageRects === 'function') {
      try { await window.engine.extractImageRects(newBuf); } catch (_) {}
    }
    if (window.InlineTextEditor && typeof window.InlineTextEditor.clearPageCache === 'function') {
      window.InlineTextEditor.clearPageCache();
    } else if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
      window.InlineTextEditor.pageSpansCache = {};
    }
    if (typeof window.renderAllPages === 'function') {
      await window.renderAllPages(true);
    }
    if (typeof window.renderThumbnails === 'function') {
      await window.renderThumbnails();
    }
    if (typeof window.markUnsavedChanges === 'function') {
      window.markUnsavedChanges();
    }
    if (typeof window.recordAction === 'function') {
      window.recordAction({
        type: 'PDF_BYTES_MUTATION',
        description: description || 'Commercial PDF update',
        pageIndex: typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0,
        prevPdfBytes: prevBuffer ? prevBuffer.slice(0) : null,
        newPdfBytes: newBuf.slice(0)
      });
    }
    if (typeof window.logServerAction === 'function') {
      window.logServerAction('COMMERCIAL_EDIT', description || 'Commercial PDF update', 'SUCCESS');
    }
  }

  function syncCommercialToolPillStates() {
    const wwSign = document.getElementById('btn-ww-sign');
    const wwStamps = document.getElementById('btn-ww-stamps');
    const sigModalOpen = Boolean(document.getElementById('modal-signature-vault')?.classList.contains('active'));
    const stampModalOpen = Boolean(document.getElementById('modal-stamps')?.classList.contains('active'));
    if (wwSign) {
      wwSign.classList.toggle('active', activeContextMode === 'fill_sign' || activeContextMode === 'forms' || sigModalOpen);
    }
    if (wwStamps) {
      wwStamps.classList.toggle('active', activeContextMode === 'stamps' || activeContextMode === 'callout' || stampModalOpen || Boolean(calloutPlacementCleanup));
    }
  }

  function openModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.add('active');
    syncCommercialToolPillStates();
  }

  function closeModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove('active');
    syncCommercialToolPillStates();
  }

  function switchSidebarTab(tabName, allowCollapse = false) {
    const sidebar = document.getElementById('app-sidebar');
    const activeBtn = document.querySelector(`.sidebar-tab-btn[data-sidebar-tab="${tabName}"]`);
    if (allowCollapse && sidebar && activeBtn && activeBtn.classList.contains('active') && !sidebar.classList.contains('opt2-collapsed')) {
      sidebar.classList.add('opt2-collapsed');
      activeBtn.classList.remove('active');
      activeBtn.setAttribute('aria-selected', 'false');
      return;
    }
    if (sidebar) sidebar.classList.remove('opt2-collapsed');
    document.querySelectorAll('.sidebar-tab-btn').forEach(btn => {
      const isAct = btn.dataset.sidebarTab === tabName;
      btn.classList.toggle('active', isAct);
      btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
    });
    document.querySelectorAll('.sidebar-pane').forEach(pane => {
      pane.classList.toggle('active', pane.id === `sidebar-pane-${tabName}`);
    });
  }

  // ===========================================================================
  // CONTEXT-AWARE DYNAMIC FEATURE BAR CONTROLLER
  // Pops up ONLY during active/detected contextual workflows; main menu is always backup.
  // ===========================================================================
  let activeContextMode = null;

  function showContextBar(mode, badgeText, messageText, tintClass, buttons) {
    const bar = document.getElementById('contextual-feature-bar');
    const badge = document.getElementById('cfb-badge');
    const msg = document.getElementById('cfb-message');
    const actions = document.getElementById('cfb-actions');
    if (!bar || !badge || !msg || !actions) return;

    activeContextMode = mode;
    bar.classList.remove('cfb-blue', 'cfb-amber', 'cfb-lav', 'cfb-mint');
    if (tintClass) bar.classList.add(tintClass);
    badge.textContent = badgeText;
    msg.textContent = messageText;
    actions.innerHTML = '';

    (buttons || []).forEach(cfg => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'cfb-btn' + (cfg.primary ? ' cfb-btn-primary' : '');
      if (cfg.id) b.id = cfg.id;
      b.textContent = cfg.label;
      b.addEventListener('click', (e) => {
        e.stopPropagation();
        if (typeof cfg.onClick === 'function') cfg.onClick();
      });
      actions.appendChild(b);
    });

    bar.style.display = 'flex';
    syncCommercialToolPillStates();
  }

  function hideContextBar() {
    const bar = document.getElementById('contextual-feature-bar');
    if (bar) bar.style.display = 'none';
    if (activeContextMode === 'crop') teardownVisualCrop();
    if (activeContextMode === 'link') teardownLinkDrawMode();
    if (activeContextMode === 'callout') teardownArrowCalloutPlacement();
    if (activeContextMode === 'forms') clearAcroFormOverlays();
    activeContextMode = null;
    syncCommercialToolPillStates();
  }

  // ===========================================================================
  // FEATURE 1: SCANNED DETECTION, OFFLINE OCR & TEXT EXTRACTION
  // ===========================================================================
  let lastDetectInfo = null;

  async function detectDocumentIntelligence() {
    if (!hasOpenDoc()) return;
    try {
      const eng = window.engine;
      let info;
      if (eng && eng.serverDocId && !(eng.docSecurity && eng.docSecurity.isEncrypted)) {
        info = await postJson('/api/detect-scanned', {
          docId: eng.serverDocId,
          password: getDocPassword()
        });
      } else {
        const { base64 } = await getCurrentPdfBase64AndBuffer();
        if (!base64) return;
        info = await postJson('/api/detect-scanned', {
          pdf_base64: base64,
          password: getDocPassword()
        });
      }
      lastDetectInfo = info;

      const ocrLbl = document.getElementById('ocr-engine-status-label');
      if (ocrLbl) {
        ocrLbl.textContent = info.ocrAvailable
          ? 'Offline OCR is ready — embeds searchable, editable text directly into scanned pages.'
          : 'Offline OCR is currently unavailable on this server. Please contact your administrator.';
      }

      // Refresh Bookmarks sidebar automatically
      loadBookmarksFromPdf();

      // Context-aware popup priority: Interactive Forms OR Scanned PDF OCR bar
      if (info.hasForms && info.formFieldCount > 0) {
        await activateAcroFormMode(true);
      } else if (info.scannedCount > 0) {
        const pageList = info.scannedPages.map(i => i + 1).slice(0, 6).join(', ');
        showContextBar(
          'ocr',
          'OCR Detected',
          `${info.scannedCount} scanned image page(s) found (Page ${pageList}${info.scannedCount > 6 ? '...' : ''}). Make text searchable & editable?`,
          '',
          [
            { id: 'cfb-btn-run-ocr', label: 'Run Offline OCR Now', primary: true, onClick: () => runOcrAction({ pageRange: 'all', language: 'eng', autoDeskew: true }) },
            { id: 'cfb-btn-deskew', label: 'Auto-Deskew', onClick: () => runDeskewAction('all') },
            { id: 'cfb-btn-ocr-opts', label: 'OCR Options...', onClick: () => openModal('modal-ocr') }
          ]
        );
      }
    } catch (err) {
      console.warn('[CommercialFeatures] detect-scanned notice:', err.message);
    }
  }

  let pendingOcrResult = null;

  function resetOcrReviewState() {
    pendingOcrResult = null;
    const resBox = document.getElementById('ocr-result-box');
    const footDef = document.getElementById('ocr-modal-footer-default');
    const footRev = document.getElementById('ocr-modal-footer-review');
    const modalCard = document.querySelector('#modal-ocr .cf-modal-card');
    if (resBox) resBox.style.display = 'none';
    if (footDef) footDef.style.display = 'flex';
    if (footRev) footRev.style.display = 'none';
    if (modalCard) modalCard.style.maxWidth = '560px';
  }

  async function acceptPendingOcrResult() {
    if (!pendingOcrResult) return;
    const { data, buffer, ocrDetail } = pendingOcrResult;
    const accBtn = document.getElementById('btn-ocr-accept');
    if (accBtn) { accBtn.disabled = true; accBtn.textContent = 'Applying...'; }
    try {
      await applyMutatedPdf(data.updatedPdfBase64, buffer, `Offline OCR (${ocrDetail})`);
      resetOcrReviewState();
      closeModal('modal-ocr');
      if (activeContextMode === 'ocr') hideContextBar();
      toast(`OCR changes accepted & applied (${ocrDetail}) — text is now editable!`, 'success', 4500);
    } catch (err) {
      toast(`Failed to apply OCR changes: ${err.message}`, 'error', 4000);
    } finally {
      if (accBtn) { accBtn.disabled = false; accBtn.textContent = 'Accept & Apply Changes'; }
    }
  }

  function rejectPendingOcrResult() {
    resetOcrReviewState();
    toast('OCR results rejected. Adjust your options and run again, or close.', 'info', 3000);
  }

  async function runOcrAction(opts = {}) {
    if (!requireDoc()) return;
    resetOcrReviewState();
    const btn = document.getElementById('btn-run-ocr');
    if (btn) { btn.disabled = true; btn.textContent = 'Running OCR...'; }
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const pageRangeVal = opts.pageRange || (document.getElementById('ocr-page-range')?.value || 'all');
      const langVal = opts.language || (document.getElementById('ocr-language')?.value || 'eng');
      const curPageIdx = (typeof window.activePageIndex === 'number' && window.activePageIndex >= 0) ? window.activePageIndex : 0;
      const data = await postJson('/api/ocr-pdf', {
        pdf_base64: base64,
        pageRange: pageRangeVal,
        language: langVal,
        currentPage: curPageIdx,
        autoDeskew: opts.autoDeskew !== undefined ? !!opts.autoDeskew : !!document.getElementById('ocr-auto-deskew')?.checked,
        multiColumn: opts.multiColumn !== undefined ? !!opts.multiColumn : (document.getElementById('ocr-multi-column')?.checked !== false),
        password: getDocPassword()
      });

      const pagesCount = Number(data.pagesProcessed || 0);
      const wordsCount = Number(data.wordsRecognized || 0);
      const convertedCount = Number(data.convertedWords || 0);
      const deskewCount = Number(data.deskewedPages || 0);
      const tablesCount = Number(data.tablesDetected || 0);
      const pageNums = Array.isArray(data.pageNumbers) && data.pageNumbers.length
        ? (data.pageNumbers.length <= 5 ? `Page ${data.pageNumbers.join(', ')}` : `${pagesCount} pages`)
        : `${pagesCount} page(s)`;
      const ocrDetail = `${wordsCount} words on ${pageNums}`;

      // Hold result for user Accept / Reject review instead of blindly overwriting!
      pendingOcrResult = { data, buffer, ocrDetail };

      // Ensure OCR modal is open and expanded with plain-English review summary
      openModal('modal-ocr');
      const modalCard = document.querySelector('#modal-ocr .cf-modal-card');
      if (modalCard) modalCard.style.maxWidth = '640px';

      const resBox = document.getElementById('ocr-result-box');
      const resNarrative = document.getElementById('ocr-review-narrative');
      const resStats = document.getElementById('ocr-review-stats');
      const resSum = document.getElementById('ocr-result-summary');
      const resTxt = document.getElementById('ocr-extracted-preview');
      const footDef = document.getElementById('ocr-modal-footer-default');
      const footRev = document.getElementById('ocr-modal-footer-review');

      if (resNarrative) {
        if (wordsCount > 0) {
          resNarrative.textContent = `Recognition finished on ${pageNums}. Found ${wordsCount} readable word${wordsCount === 1 ? '' : 's'}${convertedCount > 0 ? ` (${convertedCount} converted directly into editable text)` : ''}. Review the preview below and click Accept to apply to your document, or Reject to cancel.`;
        } else {
          resNarrative.textContent = `Recognition checked ${pageNums}, and all visible text is already native editable text (no new scanned image text needed conversion). You can still Accept or Reject below.`;
        }
      }
      if (resStats) {
        const chips = [
          `Pages checked: ${pagesCount}`,
          `Words recognized: ${wordsCount}`
        ];
        if (convertedCount > 0) chips.push(`Editable words created: ${convertedCount}`);
        if (deskewCount > 0) chips.push(`Straightened: ${deskewCount} page(s)`);
        if (tablesCount > 0) chips.push(`Tables spotted: ${tablesCount}`);
        resStats.innerHTML = chips.map(c => `<span class="ocr-stat-chip">${c}</span>`).join('');
      }
      if (resSum) resSum.textContent = `Extracted Text Preview (${pageNums})`;
      if (resTxt) resTxt.value = (data.extractedText || '').trim() || '(No scanned text extracted — page already has editable text or is blank.)';
      if (resBox) resBox.style.display = 'flex';
      if (footDef) footDef.style.display = 'none';
      if (footRev) footRev.style.display = 'flex';
    } catch (err) {
      toast(`OCR error: ${err.message}`, 'error', 4500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Run Offline OCR'; }
    }
  }

  let pendingExportFormat = null; // 'pdf' | 'docx' | 'xlsx' | 'txt'

  function getLiveActivePageIdx() {
    if (typeof window.getActivePageIndex === 'function') {
      const v = window.getActivePageIndex();
      if (typeof v === 'number' && !isNaN(v) && v >= 0) return v;
    }
    return (typeof window.activePageIndex === 'number' && window.activePageIndex >= 0) ? window.activePageIndex : 0;
  }

  let currentExportPageHasTables = null;
  let exportTableCheckSeq = 0;

  function openExportRangeModal(formatKind) {
    if (!requireDoc()) return;
    pendingExportFormat = formatKind;
    currentExportPageHasTables = null;
    const totalPgs = (window.engine && Array.isArray(window.engine.pages)) ? window.engine.pages.length : 0;
    const curPgIdx = getLiveActivePageIdx();
    const curPg = curPgIdx + 1;
    const cfgMap = {
      pdf: {
        title: 'Export PDF (.pdf)',
        sub: 'Export all pages, the current page, or custom selected pages as a clean PDF.',
        btn: 'Export PDF'
      },
      docx: {
        title: 'Export to Word (.docx)',
        sub: 'Choose whether to convert the whole document or selected custom pages into Word.',
        btn: 'Export to Word'
      },
      xlsx: {
        title: 'Export Tables to Excel (.xlsx)',
        sub: 'Exports only detected tables (preserving original colors and fonts) to Excel.',
        btn: 'Export Tables'
      },
      txt: {
        title: 'Extract Text (.txt)',
        sub: 'Extract plain text from the whole document or specific pages.',
        btn: 'Extract Text'
      }
    };
    const cfg = cfgMap[formatKind] || cfgMap.txt;
    const titleEl = document.getElementById('exp-range-modal-title');
    const subEl = document.getElementById('exp-range-modal-sub');
    const runBtn = document.getElementById('btn-run-export-range');
    const allCnt = document.getElementById('exp-scope-all-count');
    const allHint = document.getElementById('exp-scope-all-hint');
    const curNum = document.getElementById('exp-scope-cur-num');
    const curTblStatus = document.getElementById('exp-scope-cur-table-status');
    const radAll = document.getElementById('exp-scope-all');
    const radCur = document.getElementById('exp-scope-current');
    const custInp = document.getElementById('exp-range-custom-input');
    const summaryBox = document.getElementById('exp-range-summary-box');

    if (titleEl) titleEl.textContent = cfg.title;
    if (subEl) subEl.textContent = cfg.sub;
    if (runBtn) { runBtn.textContent = cfg.btn; runBtn.disabled = false; }
    if (allCnt) allCnt.textContent = totalPgs ? `(${totalPgs} page${totalPgs === 1 ? '' : 's'})` : '';
    if (allHint) allHint.style.display = (formatKind === 'xlsx') ? 'block' : 'none';
    if (curNum) curNum.textContent = `(Page ${curPg})`;
    if (radAll) radAll.checked = true;
    if (radCur) radCur.disabled = false;
    if (custInp) custInp.value = '';
    if (summaryBox) { summaryBox.style.display = 'none'; summaryBox.innerHTML = ''; }

    if (curTblStatus) {
      if (formatKind === 'xlsx') {
        curTblStatus.style.display = 'block';
        curTblStatus.className = 'cf-scope-table-status is-checking';
        curTblStatus.textContent = `Checking Page ${curPg} for tables...`;
        const seq = ++exportTableCheckSeq;
        (async () => {
          try {
            const { base64 } = await getCurrentPdfBase64AndBuffer();
            const probe = await postJson('/api/detect-page-tables', {
              pdf_base64: base64,
              pageIndex: curPgIdx,
              password: getDocPassword()
            });
            if (seq !== exportTableCheckSeq || pendingExportFormat !== 'xlsx') return;
            if (probe && probe.hasTables) {
              currentExportPageHasTables = true;
              const cnt = probe.tableCount || 1;
              if (curNum) curNum.textContent = `(Page ${curPg})`;
              curTblStatus.className = 'cf-scope-table-status is-found';
              curTblStatus.textContent = `Page ${curPg} has ${cnt} table${cnt === 1 ? '' : 's'} ready to export.`;
            } else {
              currentExportPageHasTables = false;
              if (curNum) curNum.textContent = '';
              curTblStatus.className = 'cf-scope-table-status is-empty';
              curTblStatus.textContent = `Current page contains no tables (Page ${curPg}).`;
            }
          } catch (_) {
            if (seq !== exportTableCheckSeq) return;
            curTblStatus.style.display = 'none';
          }
        })();
      } else {
        curTblStatus.style.display = 'none';
        curTblStatus.textContent = '';
      }
    }

    openModal('modal-export-range');
  }

  async function runExtractAllText(pageRange = 'all') {
    if (!requireDoc()) return;
    toast('Extracting text...', 'info', 2200);
    try {
      const { base64 } = await getCurrentPdfBase64AndBuffer();
      const curPageIdx = (typeof window.activePageIndex === 'number' && window.activePageIndex >= 0) ? window.activePageIndex : 0;
      const data = await postJson('/api/extract-all-text', {
        pdf_base64: base64,
        pageRange: pageRange || 'all',
        currentPage: curPageIdx,
        password: getDocPassword()
      });
      const stem = getDocFilename().replace(/\.pdf$/i, '');
      downloadTextFile(data.text || '', `${stem}_text.txt`, 'text/plain;charset=utf-8');
      toast(`Extracted ${data.charCount} characters (${data.pageCount} page(s)) into ${stem}_text.txt`, 'success', 3200);
    } catch (err) {
      toast(`Extract text error: ${err.message}`, 'error', 4000);
    }
  }

  // ===========================================================================
  // FEATURE 2: FILL & SIGN, SAVED SIGNATURE VAULT & INTERACTIVE ACROFORMS
  // ===========================================================================
  let sigDrawInk = '#0f172a';
  let sigDrawDirty = false;
  let sigDrawnStrokes = []; // Vector strokes for Line-Width-linked scalable signatures
  let sigUploadedDataUrl = null;
  let activeFormFields = [];

  function getActiveLineWidth() {
    if (typeof window.getActiveStrokeWidth === 'function') {
      return Math.max(1, Math.min(20, window.getActiveStrokeWidth()));
    }
    const sel = document.getElementById('tool-stroke-width');
    return Math.max(1, Math.min(20, parseInt(sel ? sel.value : '3', 10) || 3));
  }

  function loadSignatureVault() {
    try {
      const raw = localStorage.getItem(SIG_VAULT_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function saveSignatureVault(list) {
    try {
      localStorage.setItem(SIG_VAULT_KEY, JSON.stringify(list.slice(0, 12)));
    } catch (_) {}
  }

  function placeSavedSignature(sig) {
    if (!sig) return false;
    if (Array.isArray(sig.vectorPaths) && sig.vectorPaths.length > 0 && typeof fabric !== 'undefined') {
      return placeVectorSignatureOnActivePage(sig.vectorPaths, sig.inkColor || '#0f172a');
    }
    return placeDataUrlImageOnActivePage(sig.dataUrl, 170, 'Signature');
  }

  function placeVectorSignatureOnActivePage(pathStrings, inkColor = '#0f172a') {
    if (!requireDoc()) return false;
    const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
    const pageModel = window.engine.pages[pIdx] || window.engine.pages[0];
    if (!pageModel || !pageModel.fabricCanvas || typeof fabric === 'undefined') return false;

    const lw = getActiveLineWidth();
    const paths = pathStrings.map(d => new fabric.Path(d, {
      fill: '',
      stroke: inkColor,
      strokeWidth: lw,
      strokeLineCap: 'round',
      strokeLineJoin: 'round',
      selectable: false
    }));
    const grp = new fabric.Group(paths, {
      selectable: true,
      evented: true,
      cornerColor: '#2563eb',
      borderColor: '#2563eb'
    });
    const targetW = 170;
    const sc = targetW / Math.max(40, grp.width || targetW);
    const pw = pageModel.width || 595;
    const ph = pageModel.height || 842;
    grp.set({
      scaleX: sc,
      scaleY: sc,
      left: Math.max(36, Math.round((pw - targetW) / 2)),
      top: Math.max(60, Math.round(ph * 0.35)),
      isVectorSignature: true,
      linkedLineWidth: lw
    });
    // Adjust inner strokeWidth inversely so visual thickness matches selected px cleanly
    paths.forEach(pt => pt.set('strokeWidth', lw));
    grp.dirty = true;
    pageModel.fabricCanvas.add(grp);
    pageModel.fabricCanvas.setActiveObject(grp);
    pageModel.fabricCanvas.renderAll();
    if (typeof window.recordAction === 'function') {
      window.recordAction({ type: 'add', pageIndex: pIdx, object: grp, subType: 'Signature' });
    }
    if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
    auditAction('SIGN_PLACE', `Placed vector signature on Page ${pIdx + 1} (${lw}px line width)`, pIdx);
    toast(`Signature placed (${lw}px line width) — adjust Line Width on ribbon anytime!`, 'success', 2800);
    return true;
  }

  function renderSignatureVaultSidebar() {
    const container = document.getElementById('sidebar-signature-vault-list');
    if (!container) return;
    const vault = loadSignatureVault();
    if (vault.length === 0) {
      container.innerHTML = '<div class="cf-sidebar-empty">No saved signatures yet. Click "+ New" to draw, type, or upload one.</div>';
      return;
    }
    container.innerHTML = '';
    vault.forEach((sig, idx) => {
      const card = document.createElement('div');
      card.className = 'cf-sig-card';
      const img = document.createElement('img');
      img.src = sig.dataUrl;
      img.alt = sig.label || 'Signature';
      const foot = document.createElement('div');
      foot.className = 'cf-sig-card-foot';
      const lbl = document.createElement('span');
      lbl.textContent = sig.label || `Signature ${idx + 1}`;
      const btns = document.createElement('div');
      btns.style.display = 'flex';
      btns.style.gap = '4px';

      const placeBtn = document.createElement('button');
      placeBtn.type = 'button';
      placeBtn.className = 'btn cf-btn-sm';
      placeBtn.style.height = '22px';
      placeBtn.style.padding = '0 7px';
      placeBtn.textContent = 'Place';
      placeBtn.addEventListener('click', () => placeSavedSignature(sig));

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'cf-bm-act danger';
      delBtn.title = 'Delete stored signature';
      delBtn.textContent = '×';
      delBtn.addEventListener('click', () => {
        const next = loadSignatureVault().filter(s => s.id !== sig.id);
        saveSignatureVault(next);
        renderSignatureVaultSidebar();
        auditAction('SIGN_STORED_DELETE', `Removed signature "${sig.label || 'Signature'}" from Signatures Stored`, 0);
      });

      btns.appendChild(placeBtn);
      btns.appendChild(delBtn);
      foot.appendChild(lbl);
      foot.appendChild(btns);
      card.appendChild(img);
      card.appendChild(foot);
      container.appendChild(card);
    });
  }

  function placeDataUrlImageOnActivePage(dataUrl, targetWidthPt = 170, label = 'Graphic') {
    if (!requireDoc()) return false;
    const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
    const pageModel = window.engine.pages[pIdx] || window.engine.pages[0];
    if (!pageModel || !pageModel.fabricCanvas || typeof fabric === 'undefined') {
      toast('Active page canvas not ready yet.', 'warning', 2500);
      return false;
    }
    fabric.Image.fromURL(dataUrl, (img) => {
      if (!img) return;
      const scale = targetWidthPt / Math.max(1, img.width || targetWidthPt);
      const pw = pageModel.width || 595;
      const ph = pageModel.height || 842;
      img.set({
        left: Math.max(36, Math.round((pw - targetWidthPt) / 2)),
        top: Math.max(60, Math.round(ph * 0.35)),
        scaleX: scale,
        scaleY: scale,
        selectable: true,
        evented: true,
        cornerColor: '#2563eb',
        borderColor: '#2563eb'
      });
      pageModel.fabricCanvas.add(img);
      pageModel.fabricCanvas.setActiveObject(img);
      pageModel.fabricCanvas.renderAll();
      if (typeof window.recordAction === 'function') {
        window.recordAction({ type: 'add', pageIndex: pIdx, object: img, subType: label });
      }
      if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
      auditAction(label === 'Signature' ? 'SIGN_PLACE' : 'INSERT_GRAPHIC', `Placed ${label} on Page ${pIdx + 1}`, pIdx);
      toast(`${label} placed on Page ${pIdx + 1} — drag or resize freely!`, 'success', 2800);
    });
    return true;
  }

  function placeQuickFormMark(markType) {
    if (!requireDoc()) return;
    const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
    const pageModel = window.engine.pages[pIdx] || window.engine.pages[0];
    if (!pageModel || !pageModel.fabricCanvas || typeof fabric === 'undefined') return;

    const lw = getActiveLineWidth();
    const left = Math.round((pageModel.width || 595) * 0.42);
    const top = Math.round((pageModel.height || 842) * 0.32);
    const activeCol = (typeof window.getActiveColor === 'function' && window.getActiveColor()) || '#0f172a';
    let obj = null;

    if (markType === '✓') {
      const col = activeCol === '#000000' ? '#15803d' : activeCol;
      obj = new fabric.Path('M 2 11 L 8 17 L 20 3', {
        left,
        top,
        fill: '',
        stroke: col,
        strokeWidth: lw,
        strokeLineCap: 'round',
        strokeLineJoin: 'round',
        selectable: true,
        evented: true,
        isVectorFormMark: true,
        linkedLineWidth: lw
      });
    } else if (markType === '✕') {
      const col = activeCol === '#000000' ? '#dc2626' : activeCol;
      obj = new fabric.Path('M 3 3 L 17 17 M 17 3 L 3 17', {
        left,
        top,
        fill: '',
        stroke: col,
        strokeWidth: lw,
        strokeLineCap: 'round',
        strokeLineJoin: 'round',
        selectable: true,
        evented: true,
        isVectorFormMark: true,
        linkedLineWidth: lw
      });
    } else if (markType === '●') {
      const rad = Math.max(2.5, Math.min(28, lw * 1.6));
      obj = new fabric.Circle({
        left,
        top,
        radius: rad,
        fill: activeCol || '#0f172a',
        strokeWidth: 0,
        selectable: true,
        evented: true,
        isFormDot: true,
        linkedLineWidth: lw
      });
    } else {
      const text = markType === 'DATE' ? new Date().toISOString().slice(0, 10) : markType;
      const fontSize = Math.max(9, Math.min(36, (typeof window.getActiveFontSize === 'function' ? window.getActiveFontSize() : 14) * 0.85));
      const fontFamily = (typeof window.getActiveFontFamily === 'function' && window.getActiveFontFamily()) || 'Inter, Arial, sans-serif';
      const weightMap = lw <= 1 ? '300' : (lw <= 2 ? '400' : (lw <= 3 ? '500' : (lw <= 4 ? '600' : '700')));
      obj = new fabric.IText(text, {
        left,
        top,
        fontSize: Math.round(fontSize),
        fontFamily,
        fontWeight: weightMap,
        fill: activeCol || '#0f172a',
        stroke: lw >= 6 ? (activeCol || '#0f172a') : null,
        strokeWidth: lw >= 6 ? Math.min(2.2, (lw - 4) * 0.22) : 0,
        selectable: true,
        evented: true,
        isFormDateMark: true,
        linkedLineWidth: lw
      });
    }

    pageModel.fabricCanvas.add(obj);
    pageModel.fabricCanvas.setActiveObject(obj);
    pageModel.fabricCanvas.renderAll();
    if (typeof window.recordAction === 'function') {
      window.recordAction({ type: 'add', pageIndex: pIdx, object: obj, subType: 'form_mark' });
    }
    if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
    auditAction('SIGN_QUICK_MARK', `Placed quick form mark "${markType === 'DATE' ? 'Date' : markType}" on Page ${pIdx + 1} (${lw}px)`, pIdx);
    toast(`Placed "${markType === 'DATE' ? 'Date' : markType}" (${lw}px thickness) — adjust Line Width on ribbon anytime!`, 'success', 2600);
  }

  function showFillSignContextBar() {
    switchSidebarTab('signatures');
    const vault = loadSignatureVault();
    const btns = [
      { label: '✓ Check', onClick: () => placeQuickFormMark('✓') },
      { label: '✕ Cross', onClick: () => placeQuickFormMark('✕') },
      { label: '● Dot', onClick: () => placeQuickFormMark('●') },
      { label: 'Date', onClick: () => placeQuickFormMark('DATE') },
      { label: '+ New Signature', primary: true, onClick: () => openModal('modal-signature-vault') }
    ];
    if (vault.length > 0) {
      btns.unshift({ label: 'Place Saved Signature', primary: true, onClick: () => placeSavedSignature(vault[0]) });
    }
    showContextBar('fill_sign', 'Fill & Sign', 'Thickness follows ribbon Line Width (px). Stamp marks or signatures onto any page.', 'cfb-mint', btns);
  }

  // Build smooth midpoint Quadratic Bezier SVG path string (infinitely smooth & compact ~1-3 KB!)
  function _pointsToSmoothSvgPath(pts) {
    if (!pts || pts.length === 0) return '';
    if (pts.length === 1) {
      const p = pts[0];
      return `M ${p.x.toFixed(1)} ${p.y.toFixed(1)} L ${(p.x + 0.5).toFixed(1)} ${(p.y + 0.5).toFixed(1)}`;
    }
    if (pts.length === 2) {
      return `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)} L ${pts[1].x.toFixed(1)} ${pts[1].y.toFixed(1)}`;
    }
    const parts = [`M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`];
    for (let i = 1; i < pts.length - 1; i++) {
      const midX = (pts[i].x + pts[i + 1].x) * 0.5;
      const midY = (pts[i].y + pts[i + 1].y) * 0.5;
      parts.push(`Q ${pts[i].x.toFixed(1)} ${pts[i].y.toFixed(1)} ${midX.toFixed(1)} ${midY.toFixed(1)}`);
    }
    const last = pts[pts.length - 1];
    parts.push(`L ${last.x.toFixed(1)} ${last.y.toFixed(1)}`);
    return parts.join(' ');
  }

  // Tightly auto-crop transparent PNG canvas to actual ink bounds (high sharpness + compact vault storage)
  function _cropCanvasToInkDataUrl(srcCanvas, pad = 10, maxOutW = 640) {
    try {
      const sw = srcCanvas.width;
      const sh = srcCanvas.height;
      const sctx = srcCanvas.getContext('2d', { willReadFrequently: true });
      const data = sctx.getImageData(0, 0, sw, sh).data;
      let minX = sw, minY = sh, maxX = -1, maxY = -1;
      for (let y = 0; y < sh; y++) {
        for (let x = 0; x < sw; x++) {
          if (data[(y * sw + x) * 4 + 3] > 12) {
            if (x < minX) minX = x;
            if (x > maxX) maxX = x;
            if (y < minY) minY = y;
            if (y > maxY) maxY = y;
          }
        }
      }
      if (maxX < minX || maxY < minY) return srcCanvas.toDataURL('image/png');
      const cx0 = Math.max(0, minX - pad);
      const cy0 = Math.max(0, minY - pad);
      const cw = Math.min(sw - cx0, (maxX - minX + 1) + pad * 2);
      const ch = Math.min(sh - cy0, (maxY - minY + 1) + pad * 2);
      const sc = cw > maxOutW ? (maxOutW / cw) : 1;
      const out = document.createElement('canvas');
      out.width = Math.max(16, Math.round(cw * sc));
      out.height = Math.max(16, Math.round(ch * sc));
      const octx = out.getContext('2d');
      octx.imageSmoothingEnabled = true;
      octx.imageSmoothingQuality = 'high';
      octx.drawImage(srcCanvas, cx0, cy0, cw, ch, 0, 0, out.width, out.height);
      return out.toDataURL('image/png');
    } catch (_) {
      return srcCanvas.toDataURL('image/png');
    }
  }

  function initSignatureCreatorModal() {
    const canvas = document.getElementById('sig-draw-canvas');
    if (!canvas) return;
    // Upgrade backing buffer to crisp 2x HiDPI (1040x320) while keeping clean 520x160 CSS display!
    const SIG_SCALE = 2;
    const CSS_W = 520;
    const CSS_H = 160;
    canvas.width = CSS_W * SIG_SCALE;
    canvas.height = CSS_H * SIG_SCALE;
    canvas.style.touchAction = 'none';
    const ctx = canvas.getContext('2d');
    let drawing = false;
    let currentStrokePts = [];
    let strokePointsList = []; // Array of { pts, color, width } in CSS coordinates for lossless smooth redraw

    const drawSmoothPathOnCtx = (targetCtx, pts, color, baseW) => {
      if (!pts || pts.length === 0) return;
      targetCtx.save();
      targetCtx.scale(SIG_SCALE, SIG_SCALE);
      targetCtx.strokeStyle = color;
      targetCtx.fillStyle = color;
      targetCtx.lineWidth = Math.max(1.5, baseW);
      targetCtx.lineCap = 'round';
      targetCtx.lineJoin = 'round';
      if (pts.length === 1) {
        targetCtx.beginPath();
        targetCtx.arc(pts[0].x, pts[0].y, Math.max(1, baseW * 0.5), 0, Math.PI * 2);
        targetCtx.fill();
      } else {
        targetCtx.beginPath();
        targetCtx.moveTo(pts[0].x, pts[0].y);
        if (pts.length === 2) {
          targetCtx.lineTo(pts[1].x, pts[1].y);
        } else {
          for (let i = 1; i < pts.length - 1; i++) {
            const mx = (pts[i].x + pts[i + 1].x) * 0.5;
            const my = (pts[i].y + pts[i + 1].y) * 0.5;
            targetCtx.quadraticCurveTo(pts[i].x, pts[i].y, mx, my);
          }
          const last = pts[pts.length - 1];
          targetCtx.lineTo(last.x, last.y);
        }
        targetCtx.stroke();
      }
      targetCtx.restore();
    };

    const redrawPad = () => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      for (const s of strokePointsList) {
        drawSmoothPathOnCtx(ctx, s.pts, s.color, s.width);
      }
      if (currentStrokePts.length > 0) {
        drawSmoothPathOnCtx(ctx, currentStrokePts, sigDrawInk, Math.max(1.8, getActiveLineWidth()));
      }
    };

    const resetPad = () => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      sigDrawDirty = false;
      sigDrawnStrokes = [];
      strokePointsList = [];
      currentStrokePts = [];
    };

    const getPos = (e) => {
      const r = canvas.getBoundingClientRect();
      const clientX = (e.touches && e.touches[0]) ? e.touches[0].clientX : e.clientX;
      const clientY = (e.touches && e.touches[0]) ? e.touches[0].clientY : e.clientY;
      return {
        x: Math.max(0, Math.min(CSS_W, (clientX - r.left) * (CSS_W / Math.max(1, r.width)))),
        y: Math.max(0, Math.min(CSS_H, (clientY - r.top) * (CSS_H / Math.max(1, r.height))))
      };
    };

    const pushSampledPoint = (p) => {
      if (currentStrokePts.length > 0) {
        const prev = currentStrokePts[currentStrokePts.length - 1];
        if (Math.hypot(p.x - prev.x, p.y - prev.y) < 1.6) return;
      }
      currentStrokePts.push(p);
    };

    const startDraw = (e) => {
      if (e.button !== undefined && e.button !== 0 && e.pointerType === 'mouse') return;
      e.preventDefault();
      if (e.pointerId !== undefined && canvas.setPointerCapture) {
        try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
      }
      drawing = true;
      sigDrawDirty = true;
      currentStrokePts = [getPos(e)];
      redrawPad();
    };

    const moveDraw = (e) => {
      if (!drawing) return;
      e.preventDefault();
      // Capture high-frequency coalesced events for silky-smooth uninterrupted pen/mouse curves!
      const events = (typeof e.getCoalescedEvents === 'function' && e.getCoalescedEvents().length > 0)
        ? e.getCoalescedEvents()
        : [e];
      for (const ev of events) {
        pushSampledPoint(getPos(ev));
      }
      redrawPad();
    };

    const stopDraw = (e) => {
      if (!drawing) return;
      if (e && e.pointerId !== undefined && canvas.releasePointerCapture) {
        try { canvas.releasePointerCapture(e.pointerId); } catch (_) {}
      }
      if (currentStrokePts.length >= 1) {
        const lw = Math.max(1.8, getActiveLineWidth());
        strokePointsList.push({ pts: [...currentStrokePts], color: sigDrawInk, width: lw });
        const smoothPath = _pointsToSmoothSvgPath(currentStrokePts);
        if (smoothPath) sigDrawnStrokes.push(smoothPath);
      }
      drawing = false;
      currentStrokePts = [];
      redrawPad();
    };

    if (window.PointerEvent) {
      canvas.addEventListener('pointerdown', startDraw);
      canvas.addEventListener('pointermove', moveDraw);
      canvas.addEventListener('pointerup', stopDraw);
      canvas.addEventListener('pointercancel', stopDraw);
    } else {
      canvas.addEventListener('mousedown', startDraw);
      canvas.addEventListener('mousemove', moveDraw);
      window.addEventListener('mouseup', stopDraw);
      canvas.addEventListener('touchstart', startDraw, { passive: false });
      canvas.addEventListener('touchmove', moveDraw, { passive: false });
      window.addEventListener('touchend', stopDraw);
    }

    document.getElementById('btn-sig-clear-canvas')?.addEventListener('click', resetPad);

    document.querySelectorAll('.cf-ink-dot').forEach(dot => {
      dot.addEventListener('click', () => {
        document.querySelectorAll('.cf-ink-dot').forEach(d => d.classList.remove('active'));
        dot.classList.add('active');
        sigDrawInk = dot.dataset.ink || '#0f172a';
        updateTypePreview();
      });
    });

    document.querySelectorAll('[data-sig-tab]').forEach(tab => {
      tab.addEventListener('click', () => {
        const name = tab.dataset.sigTab;
        document.querySelectorAll('[data-sig-tab]').forEach(t => t.classList.toggle('active', t === tab));
        document.querySelectorAll('.cf-sig-pane').forEach(p => p.classList.toggle('active', p.id === `sig-pane-${name}`));
      });
    });

    const typeInput = document.getElementById('sig-type-input');
    const typeStyle = document.getElementById('sig-type-style');
    const typePreview = document.getElementById('sig-type-preview');
    const updateTypePreview = () => {
      if (!typePreview) return;
      typePreview.style.font = (typeStyle && typeStyle.value) || "italic 44px Georgia, serif";
      typePreview.style.color = sigDrawInk;
      typePreview.textContent = (typeInput && typeInput.value.trim()) || 'Your Signature';
    };
    typeInput?.addEventListener('input', updateTypePreview);
    typeStyle?.addEventListener('change', updateTypePreview);
    updateTypePreview();

    const uploadInput = document.getElementById('sig-upload-input');
    const uploadPrev = document.getElementById('sig-upload-preview');
    uploadInput?.addEventListener('change', () => {
      const f = uploadInput.files && uploadInput.files[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        const img = new Image();
        img.onload = () => {
          // High-DPI (960px) with smooth soft alpha matting (no jagged halo or broken thin ink!) + tight auto-crop
          const tmp = document.createElement('canvas');
          const maxW = 960;
          const sc = Math.min(1, maxW / Math.max(1, img.width));
          tmp.width = Math.max(32, Math.round(img.width * sc));
          tmp.height = Math.max(32, Math.round(img.height * sc));
          const tctx = tmp.getContext('2d', { willReadFrequently: true });
          tctx.imageSmoothingEnabled = true;
          tctx.imageSmoothingQuality = 'high';
          tctx.drawImage(img, 0, 0, tmp.width, tmp.height);
          const idata = tctx.getImageData(0, 0, tmp.width, tmp.height);
          const d = idata.data;
          // Estimate paper background brightness from corners
          const samplePts = [0, (tmp.width - 1) * 4, (tmp.height - 1) * tmp.width * 4, (tmp.width * tmp.height - 1) * 4];
          let bgSum = 0, bgCnt = 0;
          for (const idx of samplePts) {
            if (idx >= 0 && idx + 2 < d.length) {
              bgSum += 0.299 * d[idx] + 0.587 * d[idx + 1] + 0.114 * d[idx + 2];
              bgCnt++;
            }
          }
          const paperLuma = bgCnt ? Math.max(175, Math.min(250, bgSum / bgCnt)) : 235;
          const softLo = paperLuma - 62;
          const softHi = paperLuma - 14;
          for (let i = 0; i < d.length; i += 4) {
            const luma = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
            if (luma >= softHi) {
              d[i + 3] = 0;
            } else if (luma > softLo) {
              const t = (softHi - luma) / Math.max(1, softHi - softLo);
              d[i + 3] = Math.round(d[i + 3] * Math.min(1, t * t * 1.15));
            }
          }
          tctx.putImageData(idata, 0, 0);
          sigUploadedDataUrl = _cropCanvasToInkDataUrl(tmp, 12, 720);
          if (uploadPrev) {
            uploadPrev.innerHTML = '';
            const imEl = document.createElement('img');
            imEl.src = sigUploadedDataUrl;
            imEl.style.maxHeight = '80px';
            uploadPrev.appendChild(imEl);
          }
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(f);
    });

    const captureCurrentSignature = () => {
      const activeTab = document.querySelector('[data-sig-tab].active')?.dataset.sigTab || 'draw';
      if (activeTab === 'draw') {
        if (!sigDrawDirty || sigDrawnStrokes.length === 0) {
          toast('Draw your signature on the pad first.', 'warning', 2500);
          return null;
        }
        return {
          // Tightly cropped crisp HiDPI thumbnail (~4-8 KB) + compact lossless Bezier vectorPaths (~1-3 KB)!
          dataUrl: _cropCanvasToInkDataUrl(canvas, 14, 420),
          vectorPaths: [...sigDrawnStrokes],
          inkColor: sigDrawInk
        };
      }
      if (activeTab === 'type') {
        const txt = (typeInput?.value || '').trim();
        if (!txt) {
          toast('Type your name or initials first.', 'warning', 2500);
          return null;
        }
        const lw = getActiveLineWidth();
        // 2x Retina typed signature rendered & tightly auto-cropped!
        const tc = document.createElement('canvas');
        tc.width = 1120;
        tc.height = 280;
        const tctx = tc.getContext('2d');
        tctx.scale(2, 2);
        tctx.font = (typeStyle && typeStyle.value) || "italic 44px Georgia, serif";
        tctx.fillStyle = sigDrawInk;
        tctx.textBaseline = 'middle';
        tctx.fillText(txt, 24, 74);
        if (lw >= 4) {
          tctx.strokeStyle = sigDrawInk;
          tctx.lineWidth = Math.min(3.5, (lw - 3) * 0.45);
          tctx.strokeText(txt, 24, 74);
        }
        return { dataUrl: _cropCanvasToInkDataUrl(tc, 14, 720), vectorPaths: null, inkColor: sigDrawInk };
      }
      if (!sigUploadedDataUrl) {
        toast('Upload a signature image first.', 'warning', 2500);
        return null;
      }
      return { dataUrl: sigUploadedDataUrl, vectorPaths: null, inkColor: sigDrawInk };
    };

    const handleSave = (andPlace) => {
      const captured = captureCurrentSignature();
      if (!captured) return;
      const label = (document.getElementById('sig-label-input')?.value || '').trim() ||
        ((typeof window._getCurrentAppUser === 'function' ? window._getCurrentAppUser() : 'My') + ' Signature');
      const sigObj = {
        id: `sig_${Date.now()}`,
        label,
        dataUrl: captured.dataUrl,
        vectorPaths: captured.vectorPaths || null,
        inkColor: captured.inkColor || '#0f172a',
        createdAt: Date.now()
      };
      const vault = loadSignatureVault();
      vault.unshift(sigObj);
      saveSignatureVault(vault);
      renderSignatureVaultSidebar();
      auditAction('SIGN_STORED_SAVE', `Saved signature "${label}" (${captured.vectorPaths ? 'vector' : 'image'}) to Signatures Stored`, 0);
      closeModal('modal-signature-vault');
      switchSidebarTab('signatures');
      if (andPlace && hasOpenDoc()) {
        placeSavedSignature(sigObj);
      } else {
        toast('Signature saved in Signatures Stored (this browser)!', 'success', 2600);
      }
    };

    document.getElementById('btn-sig-save-only')?.addEventListener('click', () => handleSave(false));
    document.getElementById('btn-sig-save-place')?.addEventListener('click', () => handleSave(true));
  }

  // Interactive AcroForm Overlays
  const lockedFormPagesInSession = new Set();

  function clearAcroFormOverlays() {
    document.querySelectorAll('.cf-acroform-layer').forEach(el => el.remove());
    activeFormFields = [];
  }

  function showLockedFormNotice(lockedPages) {
    const pageLabel = lockedPages && lockedPages.length
      ? ` on Page ${lockedPages.join(', ')}`
      : '';
    const msg = `The interactive form${pageLabel} has already been filled and permanently locked (flattened), so its fields can no longer be edited.\n\nTo refill this form, please delete the locked form page (via Organize / Pages) and insert the original blank form PDF again using "+ PDF".`;
    toast(`Form${pageLabel} is locked and cannot be edited. Delete this page and insert the blank form again to refill.`, 'warning', 6000);
    // Clean modal notice so user clearly sees the explanation without Sign & Stamp popping up
    let ov = document.getElementById('modal-locked-form-notice');
    if (!ov) {
      ov = document.createElement('div');
      ov.id = 'modal-locked-form-notice';
      ov.className = 'modal-overlay';
      ov.innerHTML = `
        <div class="modal-card cf-modal-card" style="max-width: 460px;">
          <div class="cf-modal-header">
            <div>
              <h3 class="cf-modal-title">Form Is Locked &amp; Cannot Be Edited</h3>
              <p class="cf-modal-sub">Interactive fields were permanently flattened into this page.</p>
            </div>
            <button type="button" class="modal-close cf-close-x" id="btn-locked-form-close-x">&times;</button>
          </div>
          <div class="cf-modal-body">
            <p id="locked-form-notice-text" style="margin:0; font-size:0.9rem; line-height:1.58; color:#334155; white-space:pre-line;"></p>
          </div>
          <div class="cf-modal-footer">
            <button type="button" class="btn btn-primary" id="btn-locked-form-ok">Got It</button>
          </div>
        </div>
      `;
      document.body.appendChild(ov);
      const dismiss = () => { ov.classList.remove('active'); };
      ov.querySelector('#btn-locked-form-close-x')?.addEventListener('click', dismiss);
      ov.querySelector('#btn-locked-form-ok')?.addEventListener('click', dismiss);
      ov.addEventListener('click', (ev) => { if (ev.target === ov) dismiss(); });
    }
    const txtEl = ov.querySelector('#locked-form-notice-text');
    if (txtEl) txtEl.textContent = msg;
    ov.classList.add('active');
  }

  async function activateAcroFormMode(isAutoDetected = false) {
    if (!requireDoc()) return;
    clearAcroFormOverlays();
    try {
      const { base64 } = await getCurrentPdfBase64AndBuffer();
      const data = await postJson('/api/form-fields/extract', { pdf_base64: base64, password: getDocPassword() });
      activeFormFields = data.fields || [];
      const totalPages = (window.engine && window.engine.pages) ? window.engine.pages.length : 0;
      const serverLocked = Array.isArray(data.lockedFormPages) ? data.lockedFormPages.filter(p => p >= 1 && p <= totalPages) : [];
      const sessionLocked = Array.from(lockedFormPagesInSession).filter(p => p >= 1 && p <= totalPages);
      const allLockedPages = Array.from(new Set([...serverLocked, ...sessionLocked])).sort((a, b) => a - b);

      if (activeFormFields.length === 0) {
        if (!isAutoDetected) {
          if (data.hasLockedForms || allLockedPages.length > 0) {
            showLockedFormNotice(allLockedPages);
          } else {
            toast('No editable interactive form fields were found in this PDF. To type on a flat form, use Insert → Text Box or Sign from the left menu.', 'info', 4200);
          }
        }
        return;
      }
      renderAcroFormOverlays();
      showContextBar(
        'forms',
        'AcroForm',
        `${activeFormFields.length} interactive form field(s) detected — type or check directly on the page.`,
        'cfb-blue',
        [
          { id: 'cfb-btn-save-forms', label: 'Save Form Values', primary: true, onClick: () => saveAcroFormValues(false) },
          { id: 'cfb-btn-flatten-forms', label: 'Save & Lock (Flatten)', onClick: () => saveAcroFormValues(true) },
                    {
            id: 'cfb-btn-sign-vault',
            label: 'Add Signature',
            onClick: () => {
              // Use an already stored signature instead of creating another one.
              const stored = loadSignatureVault();
              if (stored.length === 1) {
                placeSavedSignature(stored[0]);
              } else if (stored.length > 1) {
                switchSidebarTab('signatures');
                toast('Choose one of your saved signatures in the Signatures panel to place it.', 'info', 3200);
              } else {
                openModal('modal-signature-vault');
              }
            }
          }
        ]
      );
    } catch (err) {
      if (!isAutoDetected) toast(`Form detection error: ${err.message}`, 'error', 3800);
    }
  }

  function renderAcroFormOverlays() {
    document.querySelectorAll('.cf-acroform-layer').forEach(el => el.remove());
    if (!activeFormFields.length || !window.engine) return;

    const byPage = {};
    activeFormFields.forEach(f => {
      if (!byPage[f.pageIndex]) byPage[f.pageIndex] = [];
      byPage[f.pageIndex].push(f);
    });

    Object.keys(byPage).forEach(pKey => {
      const pIdx = parseInt(pKey, 10);
      const pm = window.engine.pages[pIdx];
      if (!pm || !pm.pageElement) return;
      const scaleX = (pm.canvas && pm.canvas.clientWidth && pm.width) ? (pm.canvas.clientWidth / pm.width) : (window.getCurrentZoom ? window.getCurrentZoom() : 1);
      const scaleY = (pm.canvas && pm.canvas.clientHeight && pm.height) ? (pm.canvas.clientHeight / pm.height) : (window.getCurrentZoom ? window.getCurrentZoom() : 1);

      const layer = document.createElement('div');
      layer.className = 'cf-acroform-layer';

      byPage[pIdx].forEach(f => {
        const [x0, y0, x1, y1] = f.rect;
        const left = x0 * scaleX;
        const top = y0 * scaleY;
        const w = Math.max(16, (x1 - x0) * scaleX);
        const h = Math.max(16, (y1 - y0) * scaleY);

        let inp;
        if (f.fieldType === 'checkbox' || f.fieldType === 'radio') {
          inp = document.createElement('input');
          inp.type = f.fieldType === 'radio' ? 'radio' : 'checkbox';
          inp.checked = !!f.isChecked;
          inp.addEventListener('change', () => { f.isChecked = inp.checked; });
        } else if ((f.fieldType === 'dropdown' || f.fieldType === 'listbox') && f.options && f.options.length) {
          inp = document.createElement('select');
          f.options.forEach(opt => {
            const o = document.createElement('option');
            o.value = opt;
            o.textContent = opt;
            if (opt === f.value) o.selected = true;
            inp.appendChild(o);
          });
          inp.addEventListener('change', () => { f.value = inp.value; });
        } else if (f.multiline) {
          inp = document.createElement('textarea');
          inp.value = f.value || '';
          inp.addEventListener('input', () => { f.value = inp.value; });
        } else {
          inp = document.createElement('input');
          inp.type = 'text';
          inp.value = f.value || '';
          inp.placeholder = f.fieldLabel || f.fieldName || '';
          inp.addEventListener('input', () => { f.value = inp.value; });
        }

        inp.className = 'cf-acroform-field';
        inp.dataset.fieldName = f.fieldName || '';
        inp.style.left = `${Math.round(left)}px`;
        inp.style.top = `${Math.round(top)}px`;
        inp.style.width = `${Math.round(w)}px`;
        inp.style.height = `${Math.round(h)}px`;
        inp.style.fontSize = `${Math.max(10, Math.min(15, Math.round(h * 0.62)))}px`;
        if (f.readOnly) inp.disabled = true;
        layer.appendChild(inp);
      });

      pm.pageElement.appendChild(layer);
    });
  }

  async function saveAcroFormValues(flatten = false) {
    if (!requireDoc() || !activeFormFields.length) return;
    toast(flatten ? 'Saving & flattening form fields...' : 'Saving filled form fields...', 'info', 2500);
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const data = await postJson('/api/form-fields/save', {
        pdf_base64: base64,
        fields: activeFormFields,
        flatten: !!flatten,
        password: getDocPassword()
      });
      await applyMutatedPdf(data.updatedPdfBase64, buffer, flatten ? 'Saved & flattened AcroForm fields' : 'Saved interactive AcroForm fields');
      if (flatten) {
        const lockedPgs = Array.isArray(data.lockedFormPages) && data.lockedFormPages.length
          ? data.lockedFormPages
          : Array.from(new Set(activeFormFields.map(f => (Number(f.pageIndex || 0) + 1))));
        lockedPgs.forEach(p => lockedFormPagesInSession.add(p));
        clearAcroFormOverlays();
        hideContextBar();
        toast(`Saved and permanently locked ${data.fieldsUpdated} form field(s)! Delete and re-insert this page if you need to refill later.`, 'success', 4500);
      } else {
        await activateAcroFormMode(true);
        toast(`Saved ${data.fieldsUpdated} form field(s) into PDF!`, 'success', 3200);
      }
    } catch (err) {
      toast(`Form save error: ${err.message}`, 'error', 4000);
    }
  }

  // ===========================================================================
  // FEATURE 3: HEADERS, FOOTERS & BATES NUMBERING (+ ISS-022 TOP-5 DOC COLORS)
  // ===========================================================================
  let lastFocusedHfSlot = null;

  async function populateDocumentColorsBar(containerId, colorInputId, onSelect) {
    const bar = document.getElementById(containerId);
    const colorInput = document.getElementById(colorInputId);
    if (!bar) return;
    const swWrap = bar.querySelector('[data-swatches]');
    if (!swWrap) return;
    swWrap.textContent = 'Scanning...';
    if (!hasOpenDoc()) {
      swWrap.textContent = 'Open a PDF to extract colors';
      return;
    }
    try {
      const eng = window.engine;
      let data;
      if (eng && eng.serverDocId && !(eng.docSecurity && eng.docSecurity.isEncrypted)) {
        data = await postJson('/api/document-colors', { docId: eng.serverDocId, maxColors: 5, password: getDocPassword() });
      } else {
        const { base64 } = await getCurrentPdfBase64AndBuffer();
        data = await postJson('/api/document-colors', { pdf_base64: base64, maxColors: 5, password: getDocPassword() });
      }
      const colors = Array.isArray(data && data.colors) && data.colors.length
        ? data.colors.slice(0, 5)
        : ['#1E293B', '#0F172A', '#334155', '#2563EB', '#475569'];
      swWrap.innerHTML = '';
      const currentHex = (colorInput && colorInput.value ? colorInput.value : '').toUpperCase();
      colors.forEach((hex) => {
        const cleanHex = /^#[0-9A-Fa-f]{6}$/.test(String(hex || '')) ? String(hex).toUpperCase() : '#334155';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cf-doc-color-swatch' + (cleanHex === currentHex ? ' is-active' : '');
        btn.style.backgroundColor = cleanHex;
        btn.title = `Document color ${cleanHex}`;
        btn.setAttribute('aria-label', `Select document color ${cleanHex}`);
        btn.addEventListener('click', () => {
          if (colorInput) {
            colorInput.value = cleanHex.toLowerCase();
            colorInput.dispatchEvent(new Event('input', { bubbles: true }));
            colorInput.dispatchEvent(new Event('change', { bubbles: true }));
          }
          swWrap.querySelectorAll('.cf-doc-color-swatch').forEach(s => s.classList.remove('is-active'));
          btn.classList.add('is-active');
          if (typeof onSelect === 'function') onSelect(cleanHex);
        });
        swWrap.appendChild(btn);
      });
    } catch (_) {
      swWrap.textContent = 'Default palette ready';
    }
  }

  function initHeadersFootersModal() {
    const slotInputs = Array.from(document.querySelectorAll('.cf-hf-slot'));
    const updatePreview = () => {
      const total = hasOpenDoc() ? window.engine.pages.length : 1;
      const prefix = document.getElementById('hf-bates-prefix')?.value || 'INV-';
      const start = parseInt(document.getElementById('hf-bates-start')?.value || '1', 10) || 1;
      const batesSample = `${prefix}${String(start).padStart(4, '0')}`;
      const today = new Date().toISOString().slice(0, 10);
      const fname = getDocFilename();
      const expand = (v) => String(v || '')
        .replace(/\{page\}/g, '1')
        .replace(/\{total\}/g, String(total))
        .replace(/\{date\}/g, today)
        .replace(/\{filename\}/g, fname)
        .replace(/\{bates\}/g, batesSample);

      const map = [
        ['hf-top-left', 'hf-prev-tl'],
        ['hf-top-center', 'hf-prev-tc'],
        ['hf-top-right', 'hf-prev-tr'],
        ['hf-bottom-left', 'hf-prev-bl'],
        ['hf-bottom-center', 'hf-prev-bc'],
        ['hf-bottom-right', 'hf-prev-br']
      ];
      map.forEach(([inId, outId]) => {
        const outEl = document.getElementById(outId);
        const inEl = document.getElementById(inId);
        if (outEl && inEl) outEl.textContent = expand(inEl.value);
      });
    };

    slotInputs.forEach(inp => {
      inp.addEventListener('focus', () => { lastFocusedHfSlot = inp; });
      inp.addEventListener('input', updatePreview);
    });
    ['hf-bates-prefix', 'hf-bates-start'].forEach(id => {
      document.getElementById(id)?.addEventListener('input', updatePreview);
    });

    document.querySelectorAll('[data-hf-token]').forEach(chip => {
      chip.addEventListener('click', () => {
        const tgt = lastFocusedHfSlot || document.getElementById('hf-bottom-center');
        if (!tgt) return;
        const tok = chip.dataset.hfToken || '';
        tgt.value = tgt.value ? `${tgt.value} ${tok}` : tok;
        tgt.focus();
        updatePreview();
      });
    });

    document.getElementById('btn-hf-apply')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      try {
        const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
        const data = await postJson('/api/headers-footers', {
          pdf_base64: base64,
          mode: 'apply',
          topLeft: document.getElementById('hf-top-left')?.value || '',
          topCenter: document.getElementById('hf-top-center')?.value || '',
          topRight: document.getElementById('hf-top-right')?.value || '',
          bottomLeft: document.getElementById('hf-bottom-left')?.value || '',
          bottomCenter: document.getElementById('hf-bottom-center')?.value || '',
          bottomRight: document.getElementById('hf-bottom-right')?.value || '',
          batesPrefix: document.getElementById('hf-bates-prefix')?.value || 'INV-',
          batesStart: parseInt(document.getElementById('hf-bates-start')?.value || '1', 10) || 1,
          batesDigits: 4,
          fontSize: parseFloat(document.getElementById('hf-font-size')?.value || '10') || 10,
          color: document.getElementById('hf-color')?.value || '#334155',
          pageRange: document.getElementById('hf-page-range')?.value || 'all',
          skipFirstPage: !!document.getElementById('hf-skip-first')?.checked,
          filename: getDocFilename(),
          password: getDocPassword()
        });
        await applyMutatedPdf(data.updatedPdfBase64, buffer, `Applied Headers/Footers on ${data.pagesModified} page(s)`);
        closeModal('modal-headers-footers');
        toast(`Headers & Footers applied across ${data.pagesModified} page(s)!`, 'success', 3200);
      } catch (err) {
        toast(`Headers/Footers error: ${err.message}`, 'error', 4200);
      }
    });

    document.getElementById('btn-hf-remove')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      try {
        const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
        const data = await postJson('/api/headers-footers', {
          pdf_base64: base64,
          mode: 'remove',
          forceMarginStrip: false,
          password: getDocPassword()
        });
        await applyMutatedPdf(data.updatedPdfBase64, buffer, 'Removed Headers & Footers');
        closeModal('modal-headers-footers');
        toast('Removed editor Headers & Footers cleanly!', 'success', 3000);
      } catch (err) {
        toast(`Remove error: ${err.message}`, 'error', 4000);
      }
    });

    updatePreview();
  }

  // ===========================================================================
  // FEATURE 4: VISUAL PAGE CROPPING, AUTO-TRIM & AUTO-DESKEW
  // ===========================================================================
  let visualCropState = null;
  let visualCropCleanup = null;
  let visualCropInFlight = false;

  function teardownVisualCrop() {
    if (typeof visualCropCleanup === 'function') {
      try { visualCropCleanup(); } catch (_) {}
      visualCropCleanup = null;
    }
    document.querySelectorAll('.cf-crop-overlay').forEach(el => el.remove());
    visualCropState = null;
  }

  function startVisualCropMode() {
    if (!requireDoc()) return;
    if (visualCropInFlight) return;
    closeModal('modal-crop-deskew');
    teardownVisualCrop();

    const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
    const pm = window.engine.pages[pIdx] || window.engine.pages[0];
    if (!pm || !pm.pageElement) {
      toast('Scroll to a rendered page first before dragging a crop frame.', 'warning', 2800);
      return;
    }

    try { pm.pageElement.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (_) {}

    const overlay = document.createElement('div');
    overlay.className = 'cf-crop-overlay';
    const box = document.createElement('div');
    box.className = 'cf-crop-box';
    box.style.display = 'none';
    const dimTag = document.createElement('span');
    dimTag.className = 'cf-crop-dim-tag';
    box.appendChild(dimTag);
    overlay.appendChild(box);
    pm.pageElement.appendChild(overlay);

    let startX = 0, startY = 0, dragging = false;
    overlay.addEventListener('mousedown', (e) => {
      if (visualCropInFlight) return;
      e.preventDefault();
      e.stopPropagation();
      const r = overlay.getBoundingClientRect();
      startX = Math.max(0, Math.min(r.width, e.clientX - r.left));
      startY = Math.max(0, Math.min(r.height, e.clientY - r.top));
      dragging = true;
      box.style.display = 'block';
      box.style.left = `${startX}px`;
      box.style.top = `${startY}px`;
      box.style.width = '2px';
      box.style.height = '2px';
      dimTag.textContent = '';
    });

    const onMove = (e) => {
      if (!dragging) return;
      const r = overlay.getBoundingClientRect();
      const cx = Math.max(0, Math.min(r.width, e.clientX - r.left));
      const cy = Math.max(0, Math.min(r.height, e.clientY - r.top));
      const x0 = Math.min(startX, cx);
      const y0 = Math.min(startY, cy);
      const w = Math.max(10, Math.abs(cx - startX));
      const h = Math.max(10, Math.abs(cy - startY));
      box.style.left = `${x0}px`;
      box.style.top = `${y0}px`;
      box.style.width = `${w}px`;
      box.style.height = `${h}px`;

      const sx = (pm.width || 595) / Math.max(1, r.width);
      const sy = (pm.height || 842) / Math.max(1, r.height);
      const ptW = Math.round(w * sx);
      const ptH = Math.round(h * sy);
      dimTag.textContent = `${ptW} × ${ptH} pt`;
      visualCropState = {
        pageIndex: pIdx,
        cropRect: [x0 * sx, y0 * sy, (x0 + w) * sx, (y0 + h) * sy]
      };
    };

    const onUp = () => { dragging = false; };
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && activeContextMode === 'crop' && !visualCropInFlight) {
        hideContextBar();
      }
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    window.addEventListener('keydown', onKeyDown);
    visualCropCleanup = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      window.removeEventListener('keydown', onKeyDown);
    };

    showContextBar(
      'crop',
      'Crop Mode',
      `Drag a crop frame on Page ${pIdx + 1}, then click Apply (or press Esc to cancel).`,
      'cfb-amber',
      [
        {
          id: 'cfb-btn-crop-cur',
          label: 'Apply Current Page',
          primary: true,
          onClick: () => {
            if (!visualCropState) { toast('Drag a crop box on the page first.', 'warning', 2500); return; }
            runCropAction({ pageRange: 'current', currentPageIndex: pIdx, cropRect: visualCropState.cropRect });
          }
        },
        {
          id: 'cfb-btn-crop-all',
          label: 'Apply All Pages',
          onClick: () => {
            if (!visualCropState) { toast('Drag a crop box on the page first.', 'warning', 2500); return; }
            runCropAction({ pageRange: 'all', currentPageIndex: pIdx, cropRect: visualCropState.cropRect });
          }
        },
        { id: 'cfb-btn-crop-trim', label: 'Auto-Trim Margins', onClick: () => runCropAction({ pageRange: 'all', autoTrim: true }) },
        { id: 'cfb-btn-crop-cancel', label: 'Cancel', onClick: () => hideContextBar() }
      ]
    );
  }

  async function runCropAction(opts) {
    if (!requireDoc() || visualCropInFlight) return;
    visualCropInFlight = true;
    const label = opts && opts.autoTrim ? 'Auto-Trimming Margins' : 'Cropping Pages';
    const btp = window.BackgroundTaskProgress;
    const taskId = btp && typeof btp.start === 'function'
      ? btp.start(label, 'Preparing PDF document...')
      : null;

    // Immediately dismiss the interactive overlay & modal so the screen never appears frozen
    const savedCropRect = opts && opts.cropRect ? opts.cropRect.slice() : null;
    const targetPageIdx = (opts && typeof opts.currentPageIndex === 'number')
      ? opts.currentPageIndex
      : (typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0);
    teardownVisualCrop();
    if (activeContextMode === 'crop') hideContextBar();
    closeModal('modal-crop-deskew');

    try {
      // Yield one animation frame so the live progress card paints before PDF byte preparation
      await new Promise(resolve => window.requestAnimationFrame(() => resolve()));
      if (btp && taskId) btp.update(taskId, 18, 'Preparing PDF bytes...');

      const { buffer, base64, bakedOverlays } = await getCurrentPdfBase64AndBuffer({ bakeOverlays: true });
      if (!base64) throw new Error('No PDF document bytes available for cropping.');

      if (btp && taskId) btp.update(taskId, 46, opts.autoTrim ? 'Detecting margins & auto-trimming pages...' : 'Applying lossless page crop on server...');
      const data = await postJson('/api/crop-pages', {
        pdf_base64: base64,
        currentPageIndex: targetPageIdx,
        pageRange: opts.pageRange || 'all',
        autoTrim: !!opts.autoTrim,
        cropRect: savedCropRect,
        margins: opts.margins || null,
        password: getDocPassword()
      });

      if (btp && taskId) btp.update(taskId, 82, 'Updating and re-rendering cropped pages...');
      await applyMutatedPdf(
        data.updatedPdfBase64,
        buffer,
        opts.autoTrim ? `Auto-Trimmed ${data.pagesCropped} page(s)` : `Cropped ${data.pagesCropped} page(s)`,
        { clearBakedFabric: bakedOverlays }
      );
      if (btp && taskId) btp.complete(taskId, `Cropped ${data.pagesCropped} page(s) cleanly`);
      toast(`Cropped ${data.pagesCropped} page(s) losslessly!`, 'success', 3200);
    } catch (err) {
      if (btp && taskId) btp.fail(taskId, `Crop failed: ${err.message}`);
      toast(`Crop error: ${err.message}`, 'error', 4200);
    } finally {
      visualCropInFlight = false;
      teardownVisualCrop();
    }
  }

  async function runDeskewAction(pageRange = 'all') {
    if (!requireDoc()) return;
    try {
      const { buffer, base64, bakedOverlays } = await getCurrentPdfBase64AndBuffer({ bakeOverlays: true });
      const data = await postJson('/api/deskew-pages', {
        pdf_base64: base64,
        pageRange,
        currentPageIndex: typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0,
        password: getDocPassword()
      });
      closeModal('modal-crop-deskew');
      if (data.deskewedCount > 0) {
        await applyMutatedPdf(
          data.updatedPdfBase64,
          buffer,
          `Auto-Deskewed ${data.deskewedCount} scan page(s)`,
          { clearBakedFabric: bakedOverlays }
        );
        toast(`Straightened ${data.deskewedCount} crooked page(s)!`, 'success', 3500);
      } else {
        toast('Pages are already straight (no tilt > 0.35° detected).', 'info', 3000);
      }
    } catch (err) {
      toast(`Auto-Deskew error: ${err.message}`, 'error', 4200);
    }
  }

  // ===========================================================================
  // FEATURE 5: DYNAMIC RECTANGULAR & CIRCULAR STAMPS, CLICK-TO-POINT ARROW CALLOUTS & COMMENTS EXPORT
  // ===========================================================================
  let activeStampTab = 'rect';
  let editingStampTarget = null; // { obj, pageIndex } when double-clicking / editing an existing stamp
  let calloutPlacementCleanup = null;

  function buildStampMetaLine(cfg) {
    const parts = [];
    const now = new Date();
    if (cfg.includeUser) {
      const user = (typeof window._getCurrentAppUser === 'function' && window._getCurrentAppUser()) || 'User';
      parts.push(`By ${user}`);
    }
    if (cfg.includeDate) {
      parts.push(now.toLocaleDateString([], { year: 'numeric', month: 'short', day: '2-digit' }));
    }
    if (cfg.includeTime) {
      parts.push(now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));
    }
    return parts.join(' • ');
  }

  function readStampModalConfig() {
    const fontColor = document.getElementById('stamp-font-color')?.value || '#1d4ed8';
    const bgColor = document.getElementById('stamp-bg-color')?.value || '#dbeafe';
    const isTransparent = document.getElementById('stamp-bg-transparent') ? !!document.getElementById('stamp-bg-transparent').checked : true;
    const showBorder = document.getElementById('stamp-show-border') ? !!document.getElementById('stamp-show-border').checked : true;
    const fontFamily = document.getElementById('stamp-font-family')?.value || 'Inter, Arial, sans-serif';
    const fontSize = Math.max(10, Math.min(72, parseInt(document.getElementById('stamp-font-size')?.value || '34', 10) || 34));
    const isBold = !!document.getElementById('stamp-style-bold')?.classList.contains('active');
    const isItalic = !!document.getElementById('stamp-style-italic')?.classList.contains('active');
    const includeUser = document.getElementById('stamp-inc-user') ? !!document.getElementById('stamp-inc-user').checked : true;
    const includeDate = document.getElementById('stamp-inc-date') ? !!document.getElementById('stamp-inc-date').checked : true;
    const includeTime = document.getElementById('stamp-inc-time') ? !!document.getElementById('stamp-inc-time').checked : true;

    return {
      stampType: activeStampTab === 'circular' ? 'circular' : 'rect',
      text: (document.getElementById('stamp-custom-text')?.value || 'APPROVED').trim() || 'APPROVED',
      topText: (document.getElementById('stamp-circ-top')?.value || '').trim(),
      centerText: (document.getElementById('stamp-circ-center')?.value || '').trim(),
      bottomText: (document.getElementById('stamp-circ-bottom')?.value || '').trim(),
      fontColor,
      bgColor,
      isTransparent,
      showBorder,
      fontFamily,
      fontSize,
      isBold,
      isItalic,
      includeUser,
      includeDate,
      includeTime,
      borderWidth: getActiveLineWidth() || 3
    };
  }

  function readCalloutModalConfig() {
    const color = document.getElementById('callout-color')?.value || '#1d4ed8';
    const bgColor = document.getElementById('callout-bg-color')?.value || '#fffbeb';
    const isTransparent = document.getElementById('callout-bg-transparent') ? !!document.getElementById('callout-bg-transparent').checked : true;
    const arrowWidth = Math.max(1, Math.min(6, parseFloat(document.getElementById('callout-arrow-width')?.value || '2') || 2));
    const fontFamily = document.getElementById('callout-font-family')?.value || 'Inter, Arial, sans-serif';
    const fontSize = Math.max(8, Math.min(48, parseInt(document.getElementById('callout-font-size')?.value || '12', 10) || 12));
    const isBold = !!document.getElementById('callout-style-bold')?.classList.contains('active');
    const isItalic = !!document.getElementById('callout-style-italic')?.classList.contains('active');
    const text = (document.getElementById('callout-initial-text')?.value || 'Callout note — double-click to edit').trim() || 'Callout note';
    return { text, color, bgColor, isTransparent, arrowWidth, fontFamily, fontSize, isBold, isItalic };
  }

  function generateBusinessStampDataUrl(labelOrCfg, color = '#1d4ed8', bg = '#dbeafe', includeMeta = true) {
    const cfg = (typeof labelOrCfg === 'object' && labelOrCfg !== null)
      ? {
          text: labelOrCfg.text || 'APPROVED',
          fontColor: labelOrCfg.fontColor || color || '#1d4ed8',
          bgColor: labelOrCfg.bgColor || bg || '#dbeafe',
          isTransparent: labelOrCfg.isTransparent !== undefined ? !!labelOrCfg.isTransparent : true,
          showBorder: labelOrCfg.showBorder !== undefined ? !!labelOrCfg.showBorder : true,
          fontFamily: labelOrCfg.fontFamily || 'Inter, Arial, sans-serif',
          fontSize: Math.max(10, Math.min(72, Number(labelOrCfg.fontSize) || 34)),
          isBold: labelOrCfg.isBold !== undefined ? !!labelOrCfg.isBold : true,
          isItalic: !!labelOrCfg.isItalic,
          includeUser: labelOrCfg.includeUser !== undefined ? !!labelOrCfg.includeUser : !!includeMeta,
          includeDate: labelOrCfg.includeDate !== undefined ? !!labelOrCfg.includeDate : !!includeMeta,
          includeTime: labelOrCfg.includeTime !== undefined ? !!labelOrCfg.includeTime : !!includeMeta,
          borderWidth: Math.max(1, Math.min(10, Number(labelOrCfg.borderWidth) || 3))
        }
      : {
          text: String(labelOrCfg || 'APPROVED'),
          fontColor: color || '#1d4ed8',
          bgColor: bg || '#dbeafe',
          isTransparent: true,
          showBorder: true,
          fontFamily: 'Inter, Arial, sans-serif',
          fontSize: 34,
          isBold: true,
          isItalic: false,
          includeUser: !!includeMeta,
          includeDate: !!includeMeta,
          includeTime: !!includeMeta,
          borderWidth: 3
        };

    const metaLine = buildStampMetaLine(cfg);
    const hasMeta = metaLine.length > 0;
    const scale = 2;
    const labelStr = String(cfg.text || 'APPROVED').slice(0, 42);
    const fStyle = `${cfg.isItalic ? 'italic ' : ''}${cfg.isBold ? '700 ' : '400 '}`;
    const mainPx = Math.round(cfg.fontSize * scale);
    const metaPx = Math.max(20, Math.round(Math.min(26, cfg.fontSize * 0.48) * scale));

    // Measure text so rectangular stamp fits wide labels cleanly without clipping
    const measC = document.createElement('canvas');
    const mCtx = measC.getContext('2d');
    mCtx.font = `${fStyle}${mainPx}px ${cfg.fontFamily}`;
    const mainW = mCtx.measureText(labelStr).width;
    mCtx.font = `${cfg.isItalic ? 'italic ' : ''}600 ${metaPx}px ${cfg.fontFamily}`;
    const metaW = hasMeta ? mCtx.measureText(metaLine).width : 0;

    const pad = 24;
    const cw = Math.max(540, Math.ceil(Math.max(mainW, metaW) + pad * 4 + 32));
    const ch = Math.max(hasMeta ? 186 : 132, Math.ceil(mainPx * 1.45 + (hasMeta ? metaPx * 1.85 : 0) + pad * 2.5));

    const c = document.createElement('canvas');
    c.width = cw;
    c.height = ch;
    const ctx = c.getContext('2d');
    ctx.clearRect(0, 0, cw, ch);

    const w = cw - pad * 2;
    const h = ch - pad * 2;
    ctx.save();

    if (!cfg.isTransparent) {
      ctx.fillStyle = cfg.bgColor;
      ctx.globalAlpha = 0.90;
      ctx.beginPath();
      ctx.roundRect(pad, pad, w, h, 24);
      ctx.fill();
      ctx.globalAlpha = 1.0;
    }

    if (cfg.showBorder) {
      const outerLw = Math.max(3, Math.min(14, cfg.borderWidth * 2.2));
      ctx.strokeStyle = cfg.fontColor;
      ctx.lineWidth = outerLw;
      ctx.beginPath();
      ctx.roundRect(pad + outerLw / 2, pad + outerLw / 2, w - outerLw, h - outerLw, 20);
      ctx.stroke();

      ctx.lineWidth = Math.max(1.5, outerLw * 0.36);
      const inset = outerLw + 8;
      ctx.beginPath();
      ctx.roundRect(pad + inset, pad + inset, w - inset * 2, h - inset * 2, 12);
      ctx.stroke();
    }

    ctx.fillStyle = cfg.fontColor;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.font = `${fStyle}${mainPx}px ${cfg.fontFamily}`;
    const mainY = hasMeta ? (ch * 0.40) : (ch * 0.51);
    ctx.fillText(labelStr, cw / 2, mainY, w - 44);

    if (hasMeta) {
      ctx.font = `${cfg.isItalic ? 'italic ' : ''}600 ${metaPx}px ${cfg.fontFamily}`;
      ctx.fillText(metaLine, cw / 2, ch * 0.74, w - 44);
    }
    ctx.restore();
    return c.toDataURL('image/png');
  }

  function _drawCurvedArcText(ctx, text, cx, cy, radius, isBottom, fontSpec, color) {
    if (!text) return;
    ctx.save();
    ctx.font = fontSpec;
    ctx.fillStyle = color;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';

    // For Devanagari / Indic scripts, segment by whole words (preserving continuous shirorekha headline bar,
    // matras, and conjunct ligatures); for Latin scripts, segment cleanly by grapheme/character!
    const hasIndic = /[\u0900-\u0D7F]/.test(text);
    let chars;
    if (hasIndic) {
      chars = text.split(/(\s+)/).filter(tok => tok.length > 0);
    } else if (typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function') {
      const seg = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
      chars = Array.from(seg.segment(text), s => s.segment);
    } else {
      chars = Array.from(text);
    }
    const widths = chars.map(ch => Math.max(4, ctx.measureText(ch).width + (hasIndic ? 1 : 2)));
    const totalArcLen = widths.reduce((a, b) => a + b, 0);
    // Cap total sweep angle to ~220 degrees so top & bottom arcs never collide
    const maxAngle = Math.PI * 1.18;
    const rawAngle = totalArcLen / Math.max(20, radius);
    const scaleA = rawAngle > maxAngle ? (maxAngle / rawAngle) : 1.0;
    const totalAngle = rawAngle * scaleA;

    if (!isBottom) {
      // Top arc: left-to-right centered at -PI/2
      let curAngle = -Math.PI / 2 - totalAngle / 2;
      for (let i = 0; i < chars.length; i++) {
        const charAngle = (widths[i] / Math.max(20, radius)) * scaleA;
        const midAngle = curAngle + charAngle / 2;
        ctx.save();
        ctx.translate(cx + Math.cos(midAngle) * radius, cy + Math.sin(midAngle) * radius);
        ctx.rotate(midAngle + Math.PI / 2);
        ctx.fillText(chars[i], 0, 0);
        ctx.restore();
        curAngle += charAngle;
      }
    } else {
      // Bottom arc: left-to-right (right-side-up!) centered at +PI/2
      let curAngle = Math.PI / 2 + totalAngle / 2;
      for (let i = 0; i < chars.length; i++) {
        const charAngle = (widths[i] / Math.max(20, radius)) * scaleA;
        const midAngle = curAngle - charAngle / 2;
        ctx.save();
        ctx.translate(cx + Math.cos(midAngle) * radius, cy + Math.sin(midAngle) * radius);
        ctx.rotate(midAngle - Math.PI / 2);
        ctx.fillText(chars[i], 0, 0);
        ctx.restore();
        curAngle -= charAngle;
      }
    }
    ctx.restore();
  }

  function generateCircularStampDataUrl(rawCfg) {
    const cfg = {
      topText: (rawCfg.topText !== undefined ? rawCfg.topText : 'OFFICIAL • APPROVED').trim(),
      centerText: (rawCfg.centerText !== undefined ? rawCfg.centerText : 'VERIFIED').trim(),
      bottomText: (rawCfg.bottomText !== undefined ? rawCfg.bottomText : '').trim(),
      fontColor: rawCfg.fontColor || '#1d4ed8',
      bgColor: rawCfg.bgColor || '#dbeafe',
      isTransparent: rawCfg.isTransparent !== undefined ? !!rawCfg.isTransparent : true,
      showBorder: rawCfg.showBorder !== undefined ? !!rawCfg.showBorder : true,
      fontFamily: rawCfg.fontFamily || 'Inter, Arial, sans-serif',
      fontSize: Math.max(10, Math.min(72, Number(rawCfg.fontSize) || 26)),
      isBold: rawCfg.isBold !== undefined ? !!rawCfg.isBold : true,
      isItalic: !!rawCfg.isItalic,
      includeUser: rawCfg.includeUser !== undefined ? !!rawCfg.includeUser : true,
      includeDate: rawCfg.includeDate !== undefined ? !!rawCfg.includeDate : true,
      includeTime: rawCfg.includeTime !== undefined ? !!rawCfg.includeTime : true,
      borderWidth: Math.max(1, Math.min(10, Number(rawCfg.borderWidth) || 3))
    };

    const metaLine = buildStampMetaLine(cfg);
    const size = 560;
    const cx = size / 2;
    const cy = size / 2;
    const outerR = 256;
    const innerR = 166;
    const ringMidR = (outerR + innerR) / 2;

    const c = document.createElement('canvas');
    c.width = size;
    c.height = size;
    const ctx = c.getContext('2d');
    ctx.clearRect(0, 0, size, size);

    ctx.save();
    if (!cfg.isTransparent) {
      ctx.fillStyle = cfg.bgColor;
      ctx.globalAlpha = 0.90;
      ctx.beginPath();
      ctx.arc(cx, cy, outerR, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1.0;
    }

    if (cfg.showBorder) {
      const lw = Math.max(3, Math.min(14, cfg.borderWidth * 2.2));
      ctx.strokeStyle = cfg.fontColor;
      ctx.lineWidth = lw;
      ctx.beginPath();
      ctx.arc(cx, cy, outerR - lw / 2, 0, Math.PI * 2);
      ctx.stroke();

      ctx.lineWidth = Math.max(1.8, lw * 0.42);
      ctx.beginPath();
      ctx.arc(cx, cy, outerR - lw - 7, 0, Math.PI * 2);
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
      ctx.stroke();

      // Subtle decorative stars on left & right equator when top/bottom arc text exists
      if (cfg.topText || cfg.bottomText || metaLine) {
        ctx.fillStyle = cfg.fontColor;
        ctx.font = `700 22px ${cfg.fontFamily}`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText('★', cx - ringMidR, cy);
        ctx.fillText('★', cx + ringMidR, cy);
      }
    }

    const fStyle = `${cfg.isItalic ? 'italic ' : ''}${cfg.isBold ? '700 ' : '400 '}`;
    const arcFontPx = Math.max(18, Math.min(44, Math.round(cfg.fontSize * 1.15)));
    const arcFontSpec = `${fStyle}${arcFontPx}px ${cfg.fontFamily}`;

    if (cfg.topText) {
      _drawCurvedArcText(ctx, cfg.topText, cx, cy, ringMidR, false, arcFontSpec, cfg.fontColor);
    }

    const bottomArcStr = cfg.bottomText || metaLine;
    const showMetaInCenter = Boolean(cfg.bottomText && metaLine);
    if (bottomArcStr) {
      const bPx = cfg.bottomText ? arcFontPx : Math.max(17, Math.min(30, Math.round(cfg.fontSize * 0.85)));
      _drawCurvedArcText(ctx, bottomArcStr, cx, cy, ringMidR, true, `${fStyle}${bPx}px ${cfg.fontFamily}`, cfg.fontColor);
    }

    // Center text inside the inner circle
    ctx.fillStyle = cfg.fontColor;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const centerPx = Math.max(22, Math.min(72, Math.round(cfg.fontSize * 1.55)));
    ctx.font = `${fStyle}${centerPx}px ${cfg.fontFamily}`;
    const maxCenterW = innerR * 1.82;
    if (cfg.centerText) {
      const centerLines = cfg.centerText.split(/\n|\\n/).map(s => s.trim()).filter(Boolean);
      if (centerLines.length <= 1) {
        ctx.fillText(cfg.centerText, cx, showMetaInCenter ? (cy - 18) : cy, maxCenterW);
      } else {
        const lh = centerPx * 1.12;
        const startY = (showMetaInCenter ? cy - 22 : cy) - ((centerLines.length - 1) * lh) / 2;
        centerLines.forEach((ln, i) => ctx.fillText(ln, cx, startY + i * lh, maxCenterW));
      }
    }
    if (showMetaInCenter) {
      const mPx = Math.max(15, Math.min(24, Math.round(cfg.fontSize * 0.68)));
      ctx.font = `${cfg.isItalic ? 'italic ' : ''}600 ${mPx}px ${cfg.fontFamily}`;
      ctx.fillText(metaLine, cx, cy + 44, maxCenterW);
    }

    ctx.restore();
    return c.toDataURL('image/png');
  }

  function renderStampDataUrlFromConfig(cfg) {
    return cfg.stampType === 'circular'
      ? generateCircularStampDataUrl(cfg)
      : generateBusinessStampDataUrl(cfg);
  }

  function updateStampLivePreview() {
    const img = document.getElementById('stamp-live-preview-img');
    if (!img || activeStampTab === 'callout') return;
    const cfg = readStampModalConfig();
    img.src = renderStampDataUrlFromConfig(cfg);
  }

  function switchStampModalTab(tabName) {
    activeStampTab = tabName || 'rect';
    document.querySelectorAll('.cf-stamp-tab').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.stampTab === activeStampTab);
    });
    const pRect = document.getElementById('stamp-pane-rect');
    const pCirc = document.getElementById('stamp-pane-circular');
    const pCall = document.getElementById('stamp-pane-callout');
    const prevWrap = document.getElementById('stamp-preview-wrap');
    const sharedWrap = document.getElementById('stamp-shared-styling');
    const primaryBtn = document.getElementById('btn-place-custom-stamp');
    const launchCalloutBtn = document.getElementById('btn-stamps-launch-callout');
    const szInput = document.getElementById('stamp-font-size');

    if (pRect) pRect.style.display = activeStampTab === 'rect' ? 'block' : 'none';
    if (pCirc) pCirc.style.display = activeStampTab === 'circular' ? 'block' : 'none';
    if (pCall) pCall.style.display = activeStampTab === 'callout' ? 'block' : 'none';
    if (prevWrap) prevWrap.style.display = activeStampTab === 'callout' ? 'none' : 'flex';
    if (sharedWrap) sharedWrap.style.display = activeStampTab === 'callout' ? 'none' : 'block';
    if (launchCalloutBtn) launchCalloutBtn.style.display = activeStampTab === 'callout' ? 'none' : 'inline-flex';

    if (szInput && !editingStampTarget) {
      if (activeStampTab === 'circular' && parseInt(szInput.value, 10) === 34) szInput.value = '26';
      if (activeStampTab === 'rect' && parseInt(szInput.value, 10) === 26) szInput.value = '34';
    }
    if (primaryBtn) {
      if (editingStampTarget) {
        primaryBtn.textContent = 'Update Selected Stamp';
      } else if (activeStampTab === 'circular') {
        primaryBtn.textContent = 'Place Circular Stamp';
      } else if (activeStampTab === 'callout') {
        primaryBtn.textContent = 'Click on Page to Place Callout';
      } else {
        primaryBtn.textContent = 'Place Stamp on Page';
      }
    }
    updateStampLivePreview();
  }

  function openStampStudioModal(initialTab = 'rect', existingStampObj = null, existingPageIdx = 0) {
    if (!requireDoc()) return;
    editingStampTarget = existingStampObj ? { obj: existingStampObj, pageIndex: existingPageIdx } : null;
    const titleEl = document.getElementById('stamp-modal-title');
    if (titleEl) {
      titleEl.textContent = existingStampObj
        ? (existingStampObj.stampType === 'circular' ? 'Edit Circular Stamp' : 'Edit Business Stamp')
        : 'Dynamic Business Stamps, Circular Seals & Callouts';
    }

    if (existingStampObj && existingStampObj.stampConfig) {
      const cfg = existingStampObj.stampConfig;
      const setVal = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined) el.value = String(v); };
      const setChk = (id, v) => { const el = document.getElementById(id); if (el) el.checked = !!v; };
      setVal('stamp-font-color', cfg.fontColor || '#1d4ed8');
      setVal('stamp-bg-color', cfg.bgColor || '#dbeafe');
      setChk('stamp-bg-transparent', cfg.isTransparent !== false);
      const bgInp = document.getElementById('stamp-bg-color');
      if (bgInp) bgInp.disabled = cfg.isTransparent !== false;
      setChk('stamp-show-border', cfg.showBorder !== false);
      setVal('stamp-font-family', cfg.fontFamily || 'Inter, Arial, sans-serif');
      setVal('stamp-font-size', cfg.fontSize || (cfg.stampType === 'circular' ? 26 : 34));
      document.getElementById('stamp-style-bold')?.classList.toggle('active', cfg.isBold !== false);
      document.getElementById('stamp-style-italic')?.classList.toggle('active', !!cfg.isItalic);
      setChk('stamp-inc-user', !!cfg.includeUser);
      setChk('stamp-inc-date', !!cfg.includeDate);
      setChk('stamp-inc-time', !!cfg.includeTime);
      setVal('stamp-custom-text', cfg.text || 'APPROVED');
      setVal('stamp-circ-top', cfg.topText || '');
      setVal('stamp-circ-center', cfg.centerText || '');
      setVal('stamp-circ-bottom', cfg.bottomText || '');
      switchStampModalTab(cfg.stampType === 'circular' ? 'circular' : 'rect');
    } else {
      switchStampModalTab(initialTab);
    }
    openModal('modal-stamps');
  }

  function rerenderEditableStampObject(stampObj, patch = {}) {
    if (!stampObj || !stampObj.isEditableStamp || !stampObj.stampConfig) return false;
    const fc = stampObj.canvas;
    const nextCfg = { ...stampObj.stampConfig, ...patch };
    stampObj.stampConfig = nextCfg;
    stampObj.stampType = nextCfg.stampType || stampObj.stampType || 'rect';
    const dataUrl = renderStampDataUrlFromConfig(nextCfg);

    // Preserve visual bounding width/height & center/top-left across re-renders
    const prevVisW = (stampObj.width || 180) * (stampObj.scaleX || 1);
    const prevVisH = (stampObj.height || 180) * (stampObj.scaleY || 1);
    const imgEl = new Image();
    imgEl.onload = () => {
      const nextScaleX = prevVisW / Math.max(1, imgEl.naturalWidth || imgEl.width);
      const nextScaleY = nextCfg.stampType === 'circular'
        ? nextScaleX
        : (prevVisH / Math.max(1, imgEl.naturalHeight || imgEl.height));
      stampObj.setElement(imgEl);
      stampObj.set({
        width: imgEl.naturalWidth || imgEl.width,
        height: imgEl.naturalHeight || imgEl.height,
        scaleX: nextScaleX,
        scaleY: nextScaleY
      });
      stampObj.dirty = true;
      stampObj.setCoords();
      if (fc) fc.renderAll();
      if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
      auditAction('STAMP_UPDATE', `Updated ${nextCfg.stampType === 'circular' ? 'circular' : 'rectangular'} stamp style/text`);
    };
    imgEl.src = dataUrl;
    return true;
  }

  function placeEditableStamp(cfg) {
    if (!requireDoc()) return;
    const dataUrl = renderStampDataUrlFromConfig(cfg);
    const targetW = cfg.stampType === 'circular' ? 160 : 195;
    const labelName = cfg.stampType === 'circular'
      ? `Circular Stamp (${cfg.centerText || cfg.topText || 'Seal'})`
      : `Stamp (${cfg.text || 'Custom'})`;

    const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
    const pageModel = window.engine.pages[pIdx] || window.engine.pages[0];
    if (!pageModel || !pageModel.fabricCanvas || typeof fabric === 'undefined') {
      toast('Active page canvas not ready yet.', 'warning', 2500);
      return;
    }

    closeModal('modal-stamps');
    fabric.Image.fromURL(dataUrl, (img) => {
      if (!img) return;
      const sc = targetW / Math.max(1, img.width || targetW);
      const pw = pageModel.width || 595;
      const ph = pageModel.height || 842;
      img.set({
        left: Math.max(36, Math.round((pw - targetW) / 2)),
        top: Math.max(60, Math.round(ph * 0.30)),
        scaleX: sc,
        scaleY: sc,
        selectable: true,
        evented: true,
        lockUniScaling: cfg.stampType === 'circular',
        cornerColor: '#1d4ed8',
        borderColor: '#1d4ed8',
        isEditableStamp: true,
        stampType: cfg.stampType || 'rect',
        stampConfig: { ...cfg }
      });
      pageModel.fabricCanvas.add(img);
      pageModel.fabricCanvas.setActiveObject(img);
      pageModel.fabricCanvas.renderAll();
      if (typeof window.recordAction === 'function') {
        window.recordAction({ type: 'add', pageIndex: pIdx, object: img, subType: labelName });
      }
      if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
      auditAction(
        cfg.stampType === 'circular' ? 'STAMP_CIRCULAR_PLACE' : 'STAMP_RECT_PLACE',
        `Placed ${labelName} on Page ${pIdx + 1} (${cfg.isTransparent ? 'transparent' : 'filled'} bg)`,
        pIdx
      );
      showStampInspectorContextBar(img, pIdx);
      toast(`${labelName} placed — drag, resize, format on ribbon, or double-click to edit!`, 'success', 3200);
    });
  }

  function placeBusinessStamp(label, color, bg) {
    const baseCfg = readStampModalConfig();
    baseCfg.stampType = 'rect';
    if (label) baseCfg.text = label;
    if (color) baseCfg.fontColor = color;
    if (bg) baseCfg.bgColor = bg;
    placeEditableStamp(baseCfg);
  }

  function showStampInspectorContextBar(stampObj, pageIndex) {
    if (!stampObj || !stampObj.isEditableStamp || !stampObj.stampConfig) return;
    const cfg = stampObj.stampConfig;
    const kind = cfg.stampType === 'circular' ? 'Circular Stamp' : 'Stamp';
    showContextBar(
      'stamps',
      kind,
      'Resize freely, format via top ribbon, or customize transparency, border & text here.',
      'cfb-lav',
      [
        {
          label: 'Edit Text & Fonts...',
          primary: true,
          onClick: () => openStampStudioModal(cfg.stampType || 'rect', stampObj, pageIndex)
        },
        {
          label: cfg.isTransparent ? 'BG: Transparent ✓' : 'BG: Solid Fill',
          onClick: () => {
            rerenderEditableStampObject(stampObj, { isTransparent: !stampObj.stampConfig.isTransparent });
            showStampInspectorContextBar(stampObj, pageIndex);
          }
        },
        {
          label: cfg.showBorder ? 'Border: On ✓' : 'Border: Off (Fonts Only)',
          onClick: () => {
            rerenderEditableStampObject(stampObj, { showBorder: !stampObj.stampConfig.showBorder });
            showStampInspectorContextBar(stampObj, pageIndex);
          }
        },
        {
          label: 'Circular Stamp',
          onClick: () => openStampStudioModal('circular')
        },
        {
          label: 'Arrow Callout',
          onClick: () => startArrowCalloutPlacementMode()
        }
      ]
    );
  }

  // --- Dynamic Click-to-Point Rubber-Band Arrow Callout Engine ---
  function teardownArrowCalloutPlacement() {
    if (typeof calloutPlacementCleanup === 'function') {
      try { calloutPlacementCleanup(); } catch (_) {}
      calloutPlacementCleanup = null;
    }
    document.querySelectorAll('.cf-callout-placement-overlay').forEach(el => el.remove());
  }

  function _getCalloutParts(fc, calloutId) {
    if (!fc || !calloutId) return {};
    const objs = fc.getObjects();
    return {
      box: objs.find(o => o.isCalloutBox && o.calloutId === calloutId) || null,
      frame: objs.find(o => o.isCalloutFrame && o.calloutId === calloutId) || null,
      shaft: objs.find(o => o.isCalloutShaft && o.calloutId === calloutId) || null,
      head: objs.find(o => o.isCalloutHead && o.calloutId === calloutId) || null,
      anchor: objs.find(o => o.isCalloutAnchor && o.calloutId === calloutId) || null
    };
  }

  function syncCalloutGeometry(fc, calloutId) {
    const { box, frame, shaft, head, anchor } = _getCalloutParts(fc, calloutId);
    if (!box || !shaft || !head || !anchor) return;
    const cfg = box.calloutConfig || { color: '#1d4ed8', arrowWidth: 2, isTransparent: true, bgColor: '#fffbeb' };

    const pad = 7;
    const bw = (box.width || 140) * (box.scaleX || 1);
    const bh = (box.height || 26) * (box.scaleY || 1);
    const fx = (box.left || 0) - pad;
    const fy = (box.top || 0) - pad;
    const fw = bw + pad * 2;
    const fh = bh + pad * 2;
    const bCx = fx + fw / 2;
    const bCy = fy + fh / 2;

    if (frame) {
      frame.set({
        left: fx,
        top: fy,
        width: fw,
        height: fh,
        scaleX: 1,
        scaleY: 1,
        fill: cfg.isTransparent ? 'rgba(0,0,0,0)' : (cfg.bgColor || '#fffbeb'),
        stroke: cfg.color || '#1d4ed8',
        strokeWidth: Math.max(1, Math.min(2.2, (cfg.arrowWidth || 2) * 0.65))
      });
      frame.setCoords();
    }

    const ax = anchor.left || 0;
    const ay = anchor.top || 0;
    const dx = ax - bCx;
    const dy = ay - bCy;
    const dist = Math.hypot(dx, dy);

    // Exact ray-rectangle intersection so arrow shaft starts cleanly at the callout frame edge
    let sx = bCx;
    let sy = bCy;
    if (dist > 1) {
      const halfW = Math.max(1, fw / 2);
      const halfH = Math.max(1, fh / 2);
      const tx = Math.abs(dx) > 0.001 ? halfW / Math.abs(dx) : Infinity;
      const ty = Math.abs(dy) > 0.001 ? halfH / Math.abs(dy) : Infinity;
      const t = Math.min(tx, ty);
      sx = bCx + dx * t;
      sy = bCy + dy * t;
    }

    // Strictly constant thin/chosen arrow strokeWidth — NEVER thickens when dragged far!
    const fixedW = Math.max(1, Math.min(6, Number(cfg.arrowWidth) || 2));
    const headW = Math.max(7, Math.min(18, 5.5 + fixedW * 2.1));
    const headH = Math.max(9, Math.min(22, 7.5 + fixedW * 2.4));

    const segDx = ax - sx;
    const segDy = ay - sy;
    const segDist = Math.hypot(segDx, segDy);
    const ux = segDist > 0.5 ? segDx / segDist : 0;
    const uy = segDist > 0.5 ? segDy / segDist : 1;

    // Pull shaft endpoint slightly back inside the triangle base so the tip is razor sharp at (ax, ay)
    const shaftEndX = segDist > headH ? (ax - ux * (headH * 0.72)) : ax;
    const shaftEndY = segDist > headH ? (ay - uy * (headH * 0.72)) : ay;
    const headCenterX = ax - ux * (headH * 0.48);
    const headCenterY = ay - uy * (headH * 0.48);
    const angleDeg = (Math.atan2(segDy, segDx) * 180) / Math.PI + 90;

    shaft.set({
      x1: sx,
      y1: sy,
      x2: shaftEndX,
      y2: shaftEndY,
      stroke: cfg.color || '#1d4ed8',
      strokeWidth: fixedW,
      scaleX: 1,
      scaleY: 1
    });
    shaft.setCoords();

    head.set({
      left: headCenterX,
      top: headCenterY,
      width: headW,
      height: headH,
      angle: angleDeg,
      fill: cfg.color || '#1d4ed8',
      scaleX: 1,
      scaleY: 1
    });
    head.setCoords();

    anchor.set({ stroke: cfg.color || '#1d4ed8' });
    fc.requestRenderAll();
  }

  function updateCalloutStyle(fc, calloutId, patch = {}) {
    const { box } = _getCalloutParts(fc, calloutId);
    if (!box) return;
    const cfg = { ...(box.calloutConfig || {}), ...patch };
    box.calloutConfig = cfg;
    if (patch.color !== undefined) box.set('fill', cfg.color);
    if (patch.fontFamily !== undefined) box.set('fontFamily', cfg.fontFamily);
    if (patch.fontSize !== undefined) box.set('fontSize', cfg.fontSize);
    if (patch.isBold !== undefined) box.set('fontWeight', cfg.isBold ? 'bold' : 'normal');
    if (patch.isItalic !== undefined) box.set('fontStyle', cfg.isItalic ? 'italic' : 'normal');
    box.dirty = true;
    syncCalloutGeometry(fc, calloutId);
    if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
    auditAction('CALLOUT_UPDATE', `Updated arrow callout styling (${Object.keys(patch).join(', ') || 'style'})`);
  }

  function deleteCalloutById(fc, calloutId) {
    if (!fc || !calloutId) return false;
    const linked = fc.getObjects().filter(o => o.calloutId === calloutId);
    if (!linked.length) return false;
    linked.forEach(o => fc.remove(o));
    fc.discardActiveObject();
    fc.renderAll();
    if (activeContextMode === 'callout') hideContextBar();
    auditAction('CALLOUT_DELETE', 'Deleted arrow callout annotation');
    return true;
  }

  function showCalloutInspectorContextBar(fc, calloutId) {
    const { box, anchor } = _getCalloutParts(fc, calloutId);
    if (!box) return;
    const cfg = box.calloutConfig || { color: '#1d4ed8', arrowWidth: 2, isTransparent: true, bgColor: '#fffbeb' };
    if (anchor) {
      anchor.set({ fill: 'rgba(29, 78, 216, 0.22)', stroke: cfg.color || '#1d4ed8', opacity: 0.95 });
      fc.requestRenderAll();
    }

    showContextBar(
      'callout',
      'Arrow Callout',
      'Drag box anywhere (arrow stays pinned & sleek) or drag the target tip ring.',
      'cfb-blue',
      [
        {
          label: cfg.isTransparent ? 'BG: Transparent ✓' : 'BG: Solid Fill',
          onClick: () => {
            updateCalloutStyle(fc, calloutId, { isTransparent: !box.calloutConfig.isTransparent });
            showCalloutInspectorContextBar(fc, calloutId);
          }
        },
        {
          label: 'New Callout',
          primary: true,
          onClick: () => startArrowCalloutPlacementMode()
        }
      ]
    );

    // Inject compact inline Arrow Width & Color controls right into the contextual bar
    const actionsEl = document.getElementById('cfb-actions');
    if (actionsEl) {
      const stopAll = (ev) => { ev.stopPropagation(); };
      const widthSel = document.createElement('select');
      widthSel.className = 'cf-cfb-select';
      widthSel.title = 'Arrow Thickness (px)';
      [1, 1.5, 2, 2.5, 3, 4, 5].forEach(w => {
        const opt = document.createElement('option');
        opt.value = String(w);
        opt.textContent = `Arrow ${w}px`;
        if (Math.abs((cfg.arrowWidth || 2) - w) < 0.05) opt.selected = true;
        widthSel.appendChild(opt);
      });
      ['mousedown', 'pointerdown', 'click'].forEach(evt => widthSel.addEventListener(evt, stopAll));
      widthSel.addEventListener('change', (ev) => {
        ev.stopPropagation();
        updateCalloutStyle(fc, calloutId, { arrowWidth: parseFloat(widthSel.value) || 2 });
        if (box && fc) { fc.setActiveObject(box); fc.requestRenderAll(); }
      });

      const colIn = document.createElement('input');
      colIn.type = 'color';
      colIn.className = 'cf-cfb-color';
      colIn.value = cfg.color || '#1d4ed8';
      colIn.title = 'Arrow & Font Color';
      ['mousedown', 'pointerdown', 'click'].forEach(evt => colIn.addEventListener(evt, stopAll));
      colIn.addEventListener('input', (ev) => {
        ev.stopPropagation();
        updateCalloutStyle(fc, calloutId, { color: colIn.value });
      });

      const bgIn = document.createElement('input');
      bgIn.type = 'color';
      bgIn.className = 'cf-cfb-color';
      bgIn.value = cfg.bgColor || '#fffbeb';
      bgIn.title = 'Callout Box Fill Color (turns off Transparent)';
      ['mousedown', 'pointerdown', 'click'].forEach(evt => bgIn.addEventListener(evt, stopAll));
      bgIn.addEventListener('input', (ev) => {
        ev.stopPropagation();
        updateCalloutStyle(fc, calloutId, { bgColor: bgIn.value, isTransparent: false });
        // Update BG toggle button text in-place without destroying dropdown/color inputs
        const bgBtn = Array.from(actionsEl.querySelectorAll('button')).find(b => /BG:/i.test(b.textContent || ''));
        if (bgBtn) bgBtn.textContent = 'BG: Solid Fill';
      });

      actionsEl.insertBefore(bgIn, actionsEl.firstChild);
      actionsEl.insertBefore(colIn, actionsEl.firstChild);
      actionsEl.insertBefore(widthSel, actionsEl.firstChild);
    }
  }

  function createDynamicArrowCalloutAtPoint(pageModel, pageIndex, anchorX, anchorY, opts = {}) {
    if (!pageModel || !pageModel.fabricCanvas || typeof fabric === 'undefined') return null;
    const fc = pageModel.fabricCanvas;
    const cfg = { ...readCalloutModalConfig(), ...opts };
    const calloutId = `callout_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;

    const pw = pageModel.width || 595;
    const ph = pageModel.height || 842;
    const boxW = 175;
    // Smartly place callout box near the clicked target point without ever clipping off page edges
    let boxLeft = anchorX + 58;
    if (boxLeft + boxW + 20 > pw) boxLeft = Math.max(16, anchorX - boxW - 58);
    let boxTop = anchorY - 56;
    if (boxTop < 16) boxTop = Math.min(ph - 60, anchorY + 42);

    const frame = new fabric.Rect({
      left: boxLeft - 7,
      top: boxTop - 7,
      width: boxW + 14,
      height: 36,
      rx: 6,
      ry: 6,
      fill: cfg.isTransparent ? 'rgba(0,0,0,0)' : (cfg.bgColor || '#fffbeb'),
      stroke: cfg.color || '#1d4ed8',
      strokeWidth: Math.max(1, Math.min(2.2, (cfg.arrowWidth || 2) * 0.65)),
      selectable: false,
      evented: false,
      isCalloutFrame: true,
      calloutId
    });

    const shaft = new fabric.Line([boxLeft, boxTop, anchorX, anchorY], {
      stroke: cfg.color || '#1d4ed8',
      strokeWidth: Math.max(1, Math.min(6, Number(cfg.arrowWidth) || 2)),
      strokeLineCap: 'round',
      selectable: false,
      evented: false,
      isCalloutShaft: true,
      calloutId
    });

    const head = new fabric.Triangle({
      left: anchorX,
      top: anchorY,
      width: 10,
      height: 12,
      fill: cfg.color || '#1d4ed8',
      originX: 'center',
      originY: 'center',
      selectable: false,
      evented: false,
      isCalloutHead: true,
      calloutId
    });

    const anchor = new fabric.Circle({
      left: anchorX,
      top: anchorY,
      radius: 5.5,
      originX: 'center',
      originY: 'center',
      fill: 'rgba(29, 78, 216, 0.20)',
      stroke: cfg.color || '#1d4ed8',
      strokeWidth: 1.2,
      opacity: 0.9,
      hasControls: false,
      hasBorders: false,
      hoverCursor: 'move',
      selectable: true,
      evented: true,
      isCalloutAnchor: true,
      calloutId
    });

    const box = new fabric.Textbox(cfg.text || 'Callout note — double-click to edit', {
      left: boxLeft,
      top: boxTop,
      width: boxW,
      fontSize: cfg.fontSize || 12,
      fontFamily: cfg.fontFamily || 'Inter, Arial, sans-serif',
      fontWeight: cfg.isBold ? 'bold' : 'normal',
      fontStyle: cfg.isItalic ? 'italic' : 'normal',
      fill: cfg.color || '#1d4ed8',
      backgroundColor: '',
      padding: 2,
      selectable: true,
      evented: true,
      cornerColor: '#1d4ed8',
      borderColor: '#1d4ed8',
      isCalloutBox: true,
      calloutId,
      calloutConfig: { ...cfg }
    });

    // Live rubber-band arrow geometry binding: box drag/resize/edit OR anchor drag keeps arrow pinned & thin!
    const onLiveSync = () => syncCalloutGeometry(fc, calloutId);
    box.on('moving', onLiveSync);
    box.on('scaling', onLiveSync);
    box.on('changed', onLiveSync);
    box.on('modified', onLiveSync);
    anchor.on('moving', onLiveSync);
    anchor.on('modified', onLiveSync);

    fc.add(shaft, head, frame, anchor, box);
    syncCalloutGeometry(fc, calloutId);
    fc.setActiveObject(box);
    fc.renderAll();

    if (typeof window.recordAction === 'function') {
      window.recordAction({
        type: 'add',
        pageIndex,
        objects: [shaft, head, frame, anchor, box],
        subType: 'arrow_callout'
      });
    }
    if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
    auditAction('CALLOUT_PLACE', `Placed Arrow Callout "${String(cfg.text || 'Note').slice(0, 40)}" on Page ${pageIndex + 1}`, pageIndex);
    showCalloutInspectorContextBar(fc, calloutId);
    toast('Arrow Callout anchored! Drag the box anywhere — arrow stretches cleanly without thickening.', 'success', 3200);
    return { calloutId, box, frame, shaft, head, anchor };
  }

  function startArrowCalloutPlacementMode(customOpts = null) {
    if (!requireDoc()) return;
    closeModal('modal-stamps');
    teardownArrowCalloutPlacement();

    const placementOpts = customOpts ? { ...readCalloutModalConfig(), ...customOpts } : readCalloutModalConfig();
    const pages = (window.engine && Array.isArray(window.engine.pages)) ? window.engine.pages : [];
    const overlays = [];

    pages.forEach((pm, pIdx) => {
      if (!pm || !pm.pageElement) return;
      const ov = document.createElement('div');
      ov.className = 'cf-callout-placement-overlay';
      ov.title = 'Click where the arrow tip should point';
      ov.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.stopPropagation();
        const r = ov.getBoundingClientRect();
        const clickX = e.clientX - r.left;
        const clickY = e.clientY - r.top;
        const sx = (pm.width || 595) / Math.max(1, r.width);
        const sy = (pm.height || 842) / Math.max(1, r.height);
        const anchorX = Math.max(6, Math.min((pm.width || 595) - 6, clickX * sx));
        const anchorY = Math.max(6, Math.min((pm.height || 842) - 6, clickY * sy));
        teardownArrowCalloutPlacement();
        createDynamicArrowCalloutAtPoint(pm, pIdx, anchorX, anchorY, placementOpts);
      });
      pm.pageElement.appendChild(ov);
      overlays.push(ov);
    });

    const onEsc = (e) => {
      if (e.key === 'Escape') {
        teardownArrowCalloutPlacement();
        if (activeContextMode === 'callout') hideContextBar();
      }
    };
    window.addEventListener('keydown', onEsc);
    calloutPlacementCleanup = () => {
      window.removeEventListener('keydown', onEsc);
      overlays.forEach(o => { try { o.remove(); } catch (_) {} });
    };

    showContextBar(
      'callout',
      'Arrow Callout',
      'Click directly on the text or spot on the page where the arrow should point (Esc to cancel).',
      'cfb-blue',
      [
        {
          label: 'Cancel',
          onClick: () => {
            teardownArrowCalloutPlacement();
            hideContextBar();
          }
        }
      ]
    );

    // Quick inline arrow width + transparent toggle right in placement bar
    const actionsEl = document.getElementById('cfb-actions');
    if (actionsEl) {
      const widthSel = document.createElement('select');
      widthSel.className = 'cf-cfb-select';
      widthSel.title = 'Arrow Thickness (px)';
      [1, 1.5, 2, 2.5, 3, 4, 5].forEach(w => {
        const opt = document.createElement('option');
        opt.value = String(w);
        opt.textContent = `Arrow ${w}px`;
        if (Math.abs((placementOpts.arrowWidth || 2) - w) < 0.05) opt.selected = true;
        widthSel.appendChild(opt);
      });
      widthSel.addEventListener('change', () => {
        placementOpts.arrowWidth = parseFloat(widthSel.value) || 2;
      });
      actionsEl.insertBefore(widthSel, actionsEl.firstChild);
    }
  }

  function insertArrowCalloutBox(opts = null) {
    startArrowCalloutPlacementMode(opts);
  }

  function initStampsStudioModal() {
    document.querySelectorAll('.cf-stamp-tab').forEach(btn => {
      btn.addEventListener('click', () => switchStampModalTab(btn.dataset.stampTab || 'rect'));
    });

    // Transparent BG toggle enables/disables BG color picker cleanly
    const stampTrans = document.getElementById('stamp-bg-transparent');
    const stampBgIn = document.getElementById('stamp-bg-color');
    stampTrans?.addEventListener('change', () => {
      if (stampBgIn) stampBgIn.disabled = !!stampTrans.checked;
      updateStampLivePreview();
    });

    const callTrans = document.getElementById('callout-bg-transparent');
    const callBgIn = document.getElementById('callout-bg-color');
    callTrans?.addEventListener('change', () => {
      if (callBgIn) callBgIn.disabled = !!callTrans.checked;
    });

    // Bold / Italic style toggles in modal
    ['stamp-style-bold', 'stamp-style-italic'].forEach(id => {
      document.getElementById(id)?.addEventListener('click', (e) => {
        e.currentTarget.classList.toggle('active');
        updateStampLivePreview();
      });
    });
    ['callout-style-bold', 'callout-style-italic'].forEach(id => {
      document.getElementById(id)?.addEventListener('click', (e) => {
        e.currentTarget.classList.toggle('active');
      });
    });

    // Live preview updates for every stamp field
    [
      'stamp-font-color', 'stamp-bg-color', 'stamp-show-border', 'stamp-font-family',
      'stamp-font-size', 'stamp-inc-user', 'stamp-inc-date', 'stamp-inc-time',
      'stamp-custom-text', 'stamp-circ-top', 'stamp-circ-center', 'stamp-circ-bottom'
    ].forEach(id => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener('input', updateStampLivePreview);
      el.addEventListener('change', updateStampLivePreview);
    });

    // Preset chips populate label & update preview (double-click places immediately!)
    document.querySelectorAll('.cf-stamp-preset').forEach(btn => {
      const presetColor = btn.dataset.stampColor || '#1d4ed8';
      btn.style.color = presetColor;
      btn.style.borderColor = presetColor;
      btn.addEventListener('click', () => {
        const txtIn = document.getElementById('stamp-custom-text');
        if (txtIn) txtIn.value = btn.dataset.stampText || 'APPROVED';
        updateStampLivePreview();
      });
      btn.addEventListener('dblclick', () => {
        const txtIn = document.getElementById('stamp-custom-text');
        if (txtIn) txtIn.value = btn.dataset.stampText || 'APPROVED';
        const cfg = readStampModalConfig();
        cfg.stampType = 'rect';
        if (editingStampTarget && editingStampTarget.obj) {
          rerenderEditableStampObject(editingStampTarget.obj, cfg);
          closeModal('modal-stamps');
          editingStampTarget = null;
        } else {
          placeEditableStamp(cfg);
        }
      });
    });

    // Primary modal action button (Place Rect / Place Circular / Click-to-Point Callout / Update Existing)
    document.getElementById('btn-place-custom-stamp')?.addEventListener('click', () => {
      if (activeStampTab === 'callout') {
        startArrowCalloutPlacementMode(readCalloutModalConfig());
        return;
      }
      const cfg = readStampModalConfig();
      if (cfg.stampType === 'rect' && !cfg.text) {
        toast('Enter stamp text first.', 'warning', 2200);
        return;
      }
      if (cfg.stampType === 'circular' && !cfg.topText && !cfg.centerText && !cfg.bottomText) {
        toast('Enter text for your circular stamp first.', 'warning', 2200);
        return;
      }
      if (editingStampTarget && editingStampTarget.obj) {
        rerenderEditableStampObject(editingStampTarget.obj, cfg);
        const { obj, pageIndex } = editingStampTarget;
        editingStampTarget = null;
        closeModal('modal-stamps');
        showStampInspectorContextBar(obj, pageIndex);
        toast('Stamp updated!', 'success', 2200);
      } else {
        placeEditableStamp(cfg);
      }
    });

    document.getElementById('btn-annotate-stamps')?.addEventListener('click', () => openStampStudioModal('rect'));
    document.getElementById('btn-ww-stamps')?.addEventListener('click', () => openStampStudioModal('rect'));
    document.getElementById('btn-annotate-circular-stamp')?.addEventListener('click', () => openStampStudioModal('circular'));
    document.getElementById('btn-annotate-callout')?.addEventListener('click', () => startArrowCalloutPlacementMode());
    document.getElementById('btn-stamps-launch-callout')?.addEventListener('click', () => startArrowCalloutPlacementMode());
    document.getElementById('btn-annotate-export-comments')?.addEventListener('click', exportCommentsSummary);

    updateStampLivePreview();
  }

  function exportCommentsSummary() {
    if (!requireDoc()) return;
    const cmap = (typeof window.getPageCommentsMap === 'function' && window.getPageCommentsMap()) || {};
    const all = [];
    Object.keys(cmap).sort((a, b) => Number(a) - Number(b)).forEach(pKey => {
      (cmap[pKey] || []).forEach(c => all.push({ page: Number(pKey) + 1, ...c }));
    });
    if (all.length === 0) {
      toast('No comments found in this document yet.', 'info', 2800);
      return;
    }
    const fname = getDocFilename();
    const generatedAt = new Date().toLocaleString();
    const pageCount = (window.engine && window.engine.pages) ? window.engine.pages.length : 0;
    const totalReplies = all.reduce((acc, c) => acc + (Array.isArray(c.replies) ? c.replies.length : 0), 0);
    const importantCount = all.filter(c => c.isImportant).length;
    const reviewers = Array.from(new Set(all.flatMap(c => [c.author || 'User', ...(Array.isArray(c.replies) ? c.replies.map(r => r.author || 'User') : [])])));

    const navLinks = all.map((c, i) => `
      <a class="nav-link" href="#cmt-${i + 1}">
        <span class="nav-id">#${i + 1} &bull; P${c.page}</span>
        <span class="nav-lbl">${escapeHtml((c.author || 'User') + ': ' + String(c.text || '').slice(0, 36))}</span>
      </a>
    `).join('');

    const cardsHtml = all.map((c, i) => {
      const reps = Array.isArray(c.replies) ? c.replies : [];
      const repHtml = reps.length > 0 ? `
        <div class="thread-box">
          <div class="thread-title">Responses (${reps.length})</div>
          ${reps.map(r => `
            <div class="reply-row" style="margin-left:${Math.min(4, Math.max(0, (r.depth || 1) - 1)) * 16}px;">
              <div class="reply-hdr"><strong>${escapeHtml(r.author || 'User')}</strong>${r.parentAuthor ? ` <span class="q-tag">&#8617; ${escapeHtml(r.parentAuthor)}</span>` : ''} <span class="muted">${escapeHtml(r.createdAt || '')}</span></div>
              <div>${escapeHtml(r.text || '')}</div>
            </div>
          `).join('')}
        </div>
      ` : '';
      return `
        <article class="item-card" id="cmt-${i + 1}">
          <div class="item-head">
            <div><span class="badge blue">Comment #${i + 1}</span> <span class="badge slate">Page ${c.page}</span> ${c.isImportant ? '<span class="badge red">Important</span>' : '<span class="badge green">Standard</span>'}</div>
            <div class="muted">${escapeHtml(c.createdAt || '—')}</div>
          </div>
          <div class="item-meta"><strong>Author:</strong> ${escapeHtml(c.author || 'User')}${c.selectedContent ? ` &bull; <strong>Anchored Text:</strong> "${escapeHtml(String(c.selectedContent).slice(0, 80))}"` : ''}</div>
          <div class="item-body">${escapeHtml(c.text || '(No text)')}</div>
          ${repHtml}
        </article>
      `;
    }).join('');

    const html = `<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>Comments Review Summary — ${escapeHtml(fname)}</title>
      <style>
        *{box-sizing:border-box;margin:0;padding:0}body{font-family:Inter,Segoe UI,Arial,sans-serif;background:#f6f8fb;color:#0f172a;font-size:14px;line-height:1.5}
        .shell{display:grid;grid-template-columns:270px 1fr;min-height:100vh}
        .nav{background:#ffffff;border-right:1px solid #e2e8f0;padding:18px 14px;position:sticky;top:0;height:100vh;overflow-y:auto}
        .nav h3{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:#64748b;margin-bottom:10px}
        .nav-link{display:block;padding:8px 10px;border-radius:8px;text-decoration:none;color:#1e293b;margin-bottom:5px;border:1px solid #f1f5f9;font-size:12.5px}
        .nav-link:hover{background:#eff6ff;border-color:#bfdbfe}
        .nav-id{display:block;font-weight:700;color:#2563eb;font-size:11.5px}.nav-lbl{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#475569}
        .main{padding:26px 32px;max-width:1060px}
        .hero{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:20px 24px;margin-bottom:18px}
        .hero h1{font-size:1.35rem;margin-bottom:4px}.muted{color:#64748b;font-size:12.5px}
        .kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}
        .kpi{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:13px 15px}.kpi b{display:block;font-size:1.35rem;margin-top:2px}
        .item-card{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:16px 18px;margin-bottom:14px}
        .item-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px;flex-wrap:wrap}
        .item-meta{font-size:12.5px;color:#475569;margin-bottom:8px}.item-body{font-size:14px;color:#0f172a;padding:10px 12px;background:#f8fafc;border-radius:8px;border:1px solid #e2e8f0}
        .thread-box{margin-top:10px;padding-top:10px;border-top:1px dashed #cbd5e1}.thread-title{font-size:11.5px;font-weight:700;color:#475569;margin-bottom:6px;text-transform:uppercase}
        .reply-row{padding:8px 10px;border-radius:8px;background:#f8fafc;border-left:3px solid #2563eb;margin-bottom:6px;font-size:13px}
        .reply-hdr{margin-bottom:3px;font-size:12px}.q-tag{color:#2563eb;font-size:11.5px}
        .badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700}
        .badge.blue{background:#eff6ff;color:#1d4ed8}.badge.slate{background:#f1f5f9;color:#334155}.badge.red{background:#fef2f2;color:#b91c1c}.badge.green{background:#ecfdf5;color:#065f46}
      </style></head><body><div class="shell">
      <aside class="nav"><h3>Comments Index (${all.length})</h3>${navLinks}</aside>
      <main class="main">
        <section class="hero">
          <h1>Comments Review Summary Report</h1>
          <p class="muted"><strong>Document:</strong> ${escapeHtml(fname)} (${pageCount} pages) &bull; <strong>Generated:</strong> ${escapeHtml(generatedAt)} &bull; <strong>Reviewers:</strong> ${escapeHtml(reviewers.join(', '))}</p>
        </section>
        <section class="kpis">
          <div class="kpi"><span class="muted">Comments</span><b>${all.length}</b></div>
          <div class="kpi"><span class="muted">Threaded Responses</span><b>${totalReplies}</b></div>
          <div class="kpi"><span class="muted">Important</span><b style="color:#dc2626">${importantCount}</b></div>
          <div class="kpi"><span class="muted">Contributors</span><b>${reviewers.length}</b></div>
        </section>
        ${cardsHtml}
      </main></div></body></html>`;
    const stem = fname.replace(/\.pdf$/i, '');
    downloadTextFile(html, `${stem}_comments_summary.html`, 'text/html;charset=utf-8');
    auditAction('ANNOTATE_EXPORT_COMMENTS', `Exported ${all.length} comment(s) and ${totalReplies} response(s) to ${stem}_comments_summary.html`, 0);
    toast(`Exported executive Comments Review Summary (${all.length} comment(s), ${totalReplies} response(s))!`, 'success', 3400);
  }

  // ===========================================================================
  // FEATURE 6: SPLIT/EXTRACT, WORD/EXCEL/IMAGES EXPORT & IMAGES-TO-PDF
  // ===========================================================================
  function initSplitAndConvertModals() {
    const modeSel = document.getElementById('split-mode-select');
    const rangeGrp = document.getElementById('split-range-group');
    const everyGrp = document.getElementById('split-every-n-group');
    const bmGrp = document.getElementById('split-bookmarks-group');
    const maxSzGrp = document.getElementById('split-max-size-group');
    modeSel?.addEventListener('change', () => {
      const m = modeSel.value;
      if (rangeGrp) rangeGrp.style.display = m === 'extract_range' ? 'flex' : 'none';
      if (everyGrp) everyGrp.style.display = m === 'split_every_n' ? 'flex' : 'none';
      if (bmGrp) bmGrp.style.display = m === 'split_bookmarks' ? 'flex' : 'none';
      if (maxSzGrp) maxSzGrp.style.display = m === 'split_max_size' ? 'flex' : 'none';
    });

    document.getElementById('btn-run-split-extract')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      const runBtn = document.getElementById('btn-run-split-extract');
      if (runBtn) { runBtn.disabled = true; runBtn.textContent = 'Processing...'; }
      try {
        const { base64 } = await getCurrentPdfBase64AndBuffer();
        const modeVal = modeSel?.value || 'extract_range';
        if (modeVal === 'split_bookmarks') {
          const data = await postJson('/api/split-bookmarks', {
            pdf_base64: base64,
            maxLevel: parseInt(document.getElementById('split-bookmark-level')?.value || '1', 10) || 1,
            password: getDocPassword()
          });
          downloadBase64File(data.zipBase64, data.filename || 'split_by_bookmarks.zip', 'application/zip');
          closeModal('modal-split-extract');
          toast(`Split by bookmarks into ${data.totalParts} chapter PDF(s)!`, 'success', 3600);
          return;
        }
        if (modeVal === 'split_max_size') {
          const maxMb = parseFloat(document.getElementById('split-max-mb')?.value || '5') || 5.0;
          const data = await postJson('/api/split-max-size', {
            pdf_base64: base64,
            maxMb,
            password: getDocPassword()
          });
          downloadBase64File(data.zipBase64, data.filename || 'split_by_size.zip', 'application/zip');
          closeModal('modal-split-extract');
          toast(`Split into ${data.totalParts} part(s) (max ${maxMb} MB each)!`, 'success', 3600);
          return;
        }
        const data = await postJson('/api/split-extract', {
          pdf_base64: base64,
          mode: modeVal,
          pageRange: document.getElementById('split-page-range')?.value || '1',
          everyN: parseInt(document.getElementById('split-every-n')?.value || '2', 10) || 2,
          filename: getDocFilename(),
          password: getDocPassword()
        });
        downloadBase64File(data.fileBase64, data.filename, data.mimeType);
        closeModal('modal-split-extract');
        toast(`Downloaded ${data.filename}!`, 'success', 3200);
      } catch (err) {
        toast(`Split/Extract error: ${err.message}`, 'error', 4200);
      } finally {
        if (runBtn) { runBtn.disabled = false; runBtn.textContent = 'Extract / Split'; }
      }
    });

    document.getElementById('btn-convert-export-pdf')?.addEventListener('click', () => openExportRangeModal('pdf'));
    document.getElementById('btn-convert-docx')?.addEventListener('click', () => openExportRangeModal('docx'));
    document.getElementById('btn-convert-xlsx')?.addEventListener('click', () => openExportRangeModal('xlsx'));

    // Auto-select "Custom pages" radio when user focuses or types into the custom range input
    const expCustomInp = document.getElementById('exp-range-custom-input');
    if (expCustomInp) {
      const checkCustomRadio = () => {
        const rCust = document.getElementById('exp-scope-custom');
        if (rCust) rCust.checked = true;
      };
      expCustomInp.addEventListener('focus', checkCustomRadio);
      expCustomInp.addEventListener('input', checkCustomRadio);
    }

    document.getElementById('btn-run-export-range')?.addEventListener('click', async () => {
      if (!requireDoc() || !pendingExportFormat) return;
      const scopeEl = document.querySelector('input[name="exp-range-scope"]:checked');
      const scope = scopeEl ? scopeEl.value : 'all';
      let pageRange = scope;
      if (scope === 'custom') {
        const raw = (document.getElementById('exp-range-custom-input')?.value || '').trim();
        if (!raw) {
          toast('Enter page numbers such as 1, 2, 3-7, 9.', 'warning', 3200);
          return;
        }
        pageRange = raw;
      }
      const curPageIdx = getLiveActivePageIdx();
      const runBtn = document.getElementById('btn-run-export-range');
      if (runBtn) runBtn.disabled = true;
      try {
        if (pendingExportFormat === 'pdf') {
          toast('Exporting selected page(s) to PDF...', 'info', 2800);
          const { base64 } = await getCurrentPdfBase64AndBuffer();
          const data = await postJson('/api/split-extract', {
            pdf_base64: base64,
            mode: 'extract_range',
            pageRange,
            currentPage: curPageIdx,
            filename: getDocFilename(),
            password: getDocPassword()
          });
          downloadBase64File(data.fileBase64, data.filename, data.mimeType || 'application/pdf');
          closeModal('modal-export-range');
          toast(`Exported ${data.pageCount || 1} page(s) to ${data.filename}!`, 'success', 3400);
        } else if (pendingExportFormat === 'txt') {
          await runExtractAllText(pageRange);
          closeModal('modal-export-range');
        } else if (pendingExportFormat === 'docx') {
          toast('Converting selected page(s) to Word (.docx)...', 'info', 3000);
          const { base64 } = await getCurrentPdfBase64AndBuffer();
          const data = await postJson('/api/export-docx', {
            pdf_base64: base64,
            filename: getDocFilename(),
            pageRange,
            currentPage: curPageIdx,
            password: getDocPassword()
          });
          downloadBase64File(data.fileBase64, data.filename, data.mimeType);
          closeModal('modal-export-range');
          toast(`Exported ${data.filename}!`, 'success', 3400);
        } else if (pendingExportFormat === 'xlsx') {
          if (scope === 'current' && currentExportPageHasTables === false) {
            toast(`Page ${curPageIdx + 1} contains no tables. Choose Whole document or Custom pages.`, 'warning', 3800);
            return;
          }
          toast('Extracting tables (with colors & fonts) to Excel (.xlsx)...', 'info', 3000);
          const { base64 } = await getCurrentPdfBase64AndBuffer();
          const data = await postJson('/api/export-xlsx', {
            pdf_base64: base64,
            filename: getDocFilename(),
            pageRange,
            currentPage: curPageIdx,
            password: getDocPassword()
          });
          downloadBase64File(data.fileBase64, data.filename, data.mimeType);
          const tblPages = Array.isArray(data.tablePages) ? data.tablePages : [];
          const pgLabel = tblPages.length === 1 ? `Page ${tblPages[0]}` : `Pages ${tblPages.join(', ')}`;
          const summaryMsg = data.summaryMessage || (tblPages.length
            ? `${pgLabel} had tables (${data.tablesFound} table${data.tablesFound === 1 ? '' : 's'} total) and were exported.`
            : `Exported ${data.tablesFound} table(s) into ${data.filename}.`);
          const summaryBox = document.getElementById('exp-range-summary-box');
          if (summaryBox) {
            summaryBox.innerHTML = `
              <div class="cf-exp-sum-title">&#10003; Excel Tables Exported</div>
              <div class="cf-exp-sum-body">${escapeHtml(summaryMsg)}</div>
              <div class="cf-exp-sum-file">Saved file: <strong>${escapeHtml(data.filename)}</strong></div>
            `;
            summaryBox.style.display = 'block';
          }
          toast(summaryMsg, 'success', 4800);
        }
      } catch (err) {
        toast(`Export error: ${err.message}`, 'error', 4500);
      } finally {
        if (runBtn) runBtn.disabled = false;
      }
    });

    document.getElementById('btn-run-export-images')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      const rawRange = (document.getElementById('exp-img-range')?.value || 'all').trim() || 'all';
      const curPageIdx = (typeof window.activePageIndex === 'number' && window.activePageIndex >= 0) ? window.activePageIndex : 0;
      toast('Rendering high-res page images...', 'info', 3000);
      try {
        const { base64 } = await getCurrentPdfBase64AndBuffer();
        const data = await postJson('/api/export-images', {
          pdf_base64: base64,
          pageRange: rawRange,
          currentPage: curPageIdx,
          dpi: parseInt(document.getElementById('exp-img-dpi')?.value || '150', 10) || 150,
          format: document.getElementById('exp-img-format')?.value || 'png',
          filename: getDocFilename(),
          password: getDocPassword()
        });
        downloadBase64File(data.fileBase64, data.filename, data.mimeType);
        closeModal('modal-export-images');
        toast(`Exported ${data.pageCount} page image(s) as ${data.filename}!`, 'success', 3400);
      } catch (err) {
        toast(`Image export error: ${err.message}`, 'error', 4200);
      }
    });

    // Images to PDF (smartly preserves open PDF by inserting/replacing selected empty page + auto-deskew + OCR!)
    const imgInput = document.getElementById('img2pdf-file-input');
    const imgListEl = document.getElementById('img2pdf-file-list');
    const destGroup = document.getElementById('img2pdf-dest-group');
    const insertModeSel = document.getElementById('img2pdf-insert-mode');
    const btnRunImg2Pdf = document.getElementById('btn-run-img2pdf');

    const syncImg2PdfDestinationUI = () => {
      const docOpen = hasOpenDoc();
      if (destGroup) destGroup.style.display = docOpen ? 'flex' : 'none';
      if (docOpen && insertModeSel) {
        const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
        const pm = window.engine && window.engine.pages ? window.engine.pages[pIdx] : null;
        // Auto-select Replace Selected Empty Page when active page is blank/empty, else Insert After Current Page
        const isBlankish = !!(pm && (pm.isBlank || (!pm.sourcePdfBytes && !pm.pdfjsDoc && !pm.serverDocId) || (pm.pageElement && !pm.pageElement.querySelector('.textLayer span') && (!pm.fabricCanvas || pm.fabricCanvas.getObjects().length === 0))));
        const repOpt = insertModeSel.querySelector('option[value="replace_current"]');
        if (repOpt) repOpt.textContent = isBlankish ? `Replace Selected Empty Page (Page ${pIdx + 1})` : `Replace Current Page (Page ${pIdx + 1})`;
        const afterOpt = insertModeSel.querySelector('option[value="insert_after"]');
        if (afterOpt) afterOpt.textContent = `Insert After Current Page (After Page ${pIdx + 1})`;
        insertModeSel.value = isBlankish ? 'replace_current' : 'insert_after';
      }
      if (btnRunImg2Pdf) {
        const modeVal = (docOpen && insertModeSel) ? insertModeSel.value : 'new';
        btnRunImg2Pdf.textContent = modeVal === 'new' ? 'Create & Open PDF' : 'Insert Into Current PDF';
      }
    };

    insertModeSel?.addEventListener('change', () => {
      if (btnRunImg2Pdf) {
        btnRunImg2Pdf.textContent = insertModeSel.value === 'new' ? 'Create & Open PDF' : 'Insert Into Current PDF';
      }
    });

    // Sync destination selector every time the Images-to-PDF modal opens
    ['btn-convert-images-to-pdf', 'btn-file-images-to-pdf'].forEach(btnId => {
      document.getElementById(btnId)?.addEventListener('click', () => {
        setTimeout(syncImg2PdfDestinationUI, 10);
      });
    });

    imgInput?.addEventListener('change', () => {
      const files = Array.from(imgInput.files || []);
      if (imgListEl) {
        imgListEl.innerHTML = files.map((f, i) => `<div>${i + 1}. ${escapeHtml(f.name)} (${(f.size / 1024).toFixed(1)} KB)</div>`).join('');
      }
    });

    const insertAsTextChk = document.getElementById('img2pdf-insert-as-text');
    const runOcrChk = document.getElementById('img2pdf-run-ocr');
    insertAsTextChk?.addEventListener('change', () => {
      if (insertAsTextChk.checked && runOcrChk) runOcrChk.checked = true;
    });

    btnRunImg2Pdf?.addEventListener('click', async () => {
      const files = Array.from(imgInput?.files || []);
      if (!files.length) {
        toast('Select one or more image files first.', 'warning', 2500);
        return;
      }
      const docOpen = hasOpenDoc();
      const insertMode = (docOpen && insertModeSel) ? insertModeSel.value : 'new';
      const autoDeskew = document.getElementById('img2pdf-auto-deskew') ? !!document.getElementById('img2pdf-auto-deskew').checked : true;
      const insertAsText = Boolean(insertAsTextChk && insertAsTextChk.checked);
      const runOcr = insertAsText || (document.getElementById('img2pdf-run-ocr') ? !!document.getElementById('img2pdf-run-ocr').checked : true);
      const ocrLang = document.getElementById('img2pdf-ocr-lang')?.value || 'eng';
      const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;

      if (btnRunImg2Pdf) {
        btnRunImg2Pdf.disabled = true;
        btnRunImg2Pdf.textContent = insertAsText
          ? 'Reconstructing Editable Text, Tables & Graphics...'
          : (runOcr ? 'Deskewing & Running Smart OCR...' : 'Processing Images...');
      }
      try {
        const images = await Promise.all(files.map(f => new Promise((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve({ filename: f.name, dataBase64: r.result });
          r.onerror = reject;
          r.readAsDataURL(f);
        })));

        const payload = {
          images,
          fitA4: !!document.getElementById('img2pdf-fit-a4')?.checked,
          insertMode,
          targetPageIndex: pIdx,
          autoDeskew,
          runOcr,
          insertAsText,
          language: ocrLang,
          password: docOpen ? getDocPassword() : null
        };

        let prevBuffer = null;
        if (docOpen && insertMode !== 'new') {
          const cur = await getCurrentPdfBase64AndBuffer();
          prevBuffer = cur.buffer;
          payload.pdf_base64 = cur.base64;
        }

        const data = await postJson('/api/images-to-pdf', payload);
        closeModal('modal-images-to-pdf');

        const summaryInfo = data.summaryText || `${data.documentsDetected || files.length} doc(s), ${data.wordsRecognized || 0} words`;
        const registerReconstructedTables = (basePageIdx) => {
          if (!Array.isArray(data.reconstructedTables) || data.reconstructedTables.length === 0) return;
          if (!window.engine || !Array.isArray(window.engine.pages)) return;
          data.reconstructedTables.forEach((entry, idx) => {
            const pTarget = basePageIdx + (Number(entry.pageOffset) || 0);
            const pm = window.engine.pages[pTarget];
            if (!pm || !entry.tableData) return;
            if (!Array.isArray(pm.tables)) pm.tables = [];
            const tId = `ocr_tbl_${Date.now()}_${idx}`;
            pm.tables.push({
              id: tId,
              tableGroupId: tId,
              rootRecordId: tId,
              rootPageIndex: pTarget,
              isContinuation: false,
              spannedPages: [pTarget],
              pageIndex: pTarget,
              data: JSON.parse(JSON.stringify(entry.tableData))
            });
          });
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
            window.InteractiveTableOverlay.renderInsertedTableBoundaries();
          }
        };

        if (data.mergedIntoExisting && prevBuffer) {
          await applyMutatedPdf(
            data.updatedPdfBase64 || data.pdfBase64,
            prevBuffer,
            `Inserted ${data.pagesInserted} scanned image page(s) (${summaryInfo})`
          );
          registerReconstructedTables(typeof data.insertedAtIndex === 'number' ? data.insertedAtIndex : 0);
          if (typeof window.scrollToPage === 'function' && typeof data.insertedAtIndex === 'number') {
            setTimeout(() => window.scrollToPage(data.insertedAtIndex), 150);
          }
          toast(`Added to current PDF (${summaryInfo}) — fully editable!`, 'success', 4800);
        } else {
          const u8 = base64ToUint8Array(data.pdfBase64);
          if (typeof window.loadPDFFile === 'function') {
            await window.loadPDFFile(u8.buffer.slice(0), data.filename || 'images_combined.pdf');
          }
          registerReconstructedTables(0);
          toast(`Created ${data.pageCount}-page PDF (${summaryInfo})!`, 'success', 4500);
        }
        if (imgInput) imgInput.value = '';
        if (imgListEl) imgListEl.innerHTML = '';
      } catch (err) {
        toast(`Images-to-PDF error: ${err.message}`, 'error', 4500);
      } finally {
        if (btnRunImg2Pdf) {
          btnRunImg2Pdf.disabled = false;
          syncImg2PdfDestinationUI();
        }
      }
    });
  }

  // ===========================================================================
  // FEATURE 7: VISUAL PDF COMPARE (SIDE-BY-SIDE DIFF)
  // ===========================================================================
  let compareResultData = null;
  let activeChangeIdx = -1;

  function initCompareModal() {
    const fileInput = document.getElementById('compare-new-file-input');
    const chooseBtn = document.getElementById('btn-compare-choose-new');
    const prevBtn = document.getElementById('btn-compare-prev');
    const nextBtn = document.getElementById('btn-compare-next');
    const reportBtn = document.getElementById('btn-compare-export-report');
    const oldPane = document.getElementById('compare-old-pages');
    const newPane = document.getElementById('compare-new-pages');

    // Synchronized scrolling between Old & New panes
    let syncingScroll = false;
    let compareJumpLockUntil = 0;
    const syncScroll = (src, dst) => {
      if (syncingScroll || Date.now() < compareJumpLockUntil || !src || !dst) return;
      syncingScroll = true;
      dst.scrollTop = src.scrollTop;
      requestAnimationFrame(() => { syncingScroll = false; });
    };
    oldPane?.addEventListener('scroll', () => syncScroll(oldPane, newPane));
    newPane?.addEventListener('scroll', () => syncScroll(newPane, oldPane));

    chooseBtn?.addEventListener('click', () => {
      if (!requireDoc()) return;
      if (fileInput) { fileInput.value = ''; fileInput.click(); }
    });

    fileInput?.addEventListener('change', async () => {
      const f = fileInput.files && fileInput.files[0];
      if (!f || !requireDoc()) return;
      toast('Comparing documents word-by-word and visually...', 'info', 4000);
      try {
        const newBuf = await f.arrayBuffer();
        const { base64: oldB64 } = await getCurrentPdfBase64AndBuffer();
        const data = await postJson('/api/compare-pdfs', {
          oldPdfBase64: oldB64,
          newPdfBase64: arrayBufferToBase64(newBuf),
          password: getDocPassword()
        });
        compareResultData = data;
        activeChangeIdx = data.changes && data.changes.length ? 0 : -1;
        renderCompareResults(data, f.name);
        toast(`Comparison complete: ${data.totalChanges} difference(s) found.`, 'success', 3400);
      } catch (err) {
        toast(`Compare error: ${err.message}`, 'error', 4400);
      }
    });

    const jumpToChange = (idx) => {
      if (!compareResultData || !compareResultData.changes || !compareResultData.changes.length) return;
      const total = compareResultData.changes.length;
      activeChangeIdx = ((idx % total) + total) % total;
      const ch = compareResultData.changes[activeChangeIdx];
      document.querySelectorAll('.cf-compare-change-item').forEach((el, i) => {
        el.classList.toggle('active', i === activeChangeIdx);
      });
      const counter = document.getElementById('compare-change-counter');
      if (counter) counter.textContent = `${activeChangeIdx + 1} / ${total} changes`;

      const pageMeta = (compareResultData.pages || []).find(p => p.pageIndex === ch.pageIndex);
      const targetOld = document.getElementById(`cmp-old-page-${ch.pageIndex}`);
      const targetNew = document.getElementById(`cmp-new-page-${ch.pageIndex}`);

      // Pause cross-pane sync briefly so BOTH panes smoothly roll to their exact change Y without fighting!
      compareJumpLockUntil = Date.now() + 650;
      document.querySelectorAll('.cf-diff-active-focus').forEach(el => el.remove());

      const scrollPaneToExactChange = (pane, pageWrap, changeRect, pdfW, pdfH) => {
        if (!pane || !pageWrap) return;
        const paneRect = pane.getBoundingClientRect();
        const wrapRect = pageWrap.getBoundingClientRect();
        const wrapOffsetInPane = (wrapRect.top - paneRect.top) + pane.scrollTop;
        let focusOffsetY = 0;

        if (Array.isArray(changeRect) && changeRect.length >= 4 && pdfH > 0) {
          const img = pageWrap.querySelector('img');
          const renH = (img && img.clientHeight > 10) ? img.clientHeight : pageWrap.clientHeight;
          const fracY = Math.max(0, Math.min(1, changeRect[1] / pdfH));
          focusOffsetY = Math.round(fracY * renH);

          // Highlight exact target change box visibly
          const marker = document.createElement('div');
          marker.className = 'cf-diff-active-focus';
          marker.style.cssText = `position:absolute;pointer-events:none;z-index:12;border:2.5px solid #2563eb;border-radius:4px;box-shadow:0 0 0 4px rgba(37,99,235,0.28);background:rgba(37,99,235,0.10);left:${(changeRect[0] / Math.max(1, pdfW)) * 100}%;top:${(changeRect[1] / Math.max(1, pdfH)) * 100}%;width:${Math.max(2, ((changeRect[2] - changeRect[0]) / Math.max(1, pdfW)) * 100)}%;height:${Math.max(1.5, ((changeRect[3] - changeRect[1]) / Math.max(1, pdfH)) * 100)}%;`;
          pageWrap.appendChild(marker);
        }

        const desiredTop = Math.max(0, Math.round(wrapOffsetInPane + focusOffsetY - Math.round(pane.clientHeight * 0.30)));
        pane.scrollTo({ top: desiredTop, behavior: 'smooth' });
      };

      const oldH = pageMeta ? pageMeta.oldHeight : 842;
      const oldW = pageMeta ? pageMeta.oldWidth : 595;
      const newH = pageMeta ? pageMeta.newHeight : 842;
      const newW = pageMeta ? pageMeta.newWidth : 595;
      scrollPaneToExactChange(oldPane, targetOld, ch.oldRect || ch.newRect, oldW, oldH);
      scrollPaneToExactChange(newPane, targetNew, ch.newRect || ch.oldRect, newW, newH);
    };

    prevBtn?.addEventListener('click', () => jumpToChange(activeChangeIdx - 1));
    nextBtn?.addEventListener('click', () => jumpToChange(activeChangeIdx + 1));

    let lastComparedRevisedName = 'Revised Document.pdf';

    reportBtn?.addEventListener('click', () => {
      if (!compareResultData) return;
      const changes = compareResultData.changes || [];
      const om = compareResultData.oldMeta || {};
      const nm = compareResultData.newMeta || {};
      const fmtPdfDt = (raw) => {
        if (!raw) return 'Not recorded';
        const m = String(raw).match(/^D:?(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?/);
        return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4] || '00'}:${m[5] || '00'}` : String(raw);
      };
      const textDiffs = changes.filter(c => ['added', 'deleted', 'replaced'].includes(c.kind)).length;
      const layoutDiffs = changes.filter(c => ['layout', 'formatting', 'object', 'visual'].includes(c.kind)).length;
      const navLinks = changes.map(c => `
        <a class="nav-link" href="#diff-${c.id}">
          <span class="nav-id">#${c.id} &bull; P${c.pageIndex + 1} &bull; ${escapeHtml(c.kind.toUpperCase())}</span>
          <span class="nav-lbl">${escapeHtml((c.newText || c.oldText || 'Modification').slice(0, 40))}</span>
        </a>
      `).join('');

      const rows = changes.map(c => `
        <tr id="diff-${c.id}">
          <td><strong>#${c.id}</strong></td>
          <td>Page ${c.pageIndex + 1}</td>
          <td><span class="badge ${escapeHtml(c.kind)}">${escapeHtml(c.kind.toUpperCase())}</span></td>
          <td class="old-cell">${escapeHtml(c.oldText || '—')}</td>
          <td class="new-cell">${escapeHtml(c.newText || '—')}</td>
        </tr>`).join('');

      const html = `<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>PDF Comparison Report — ${escapeHtml(getDocFilename())}</title>
        <style>
          *{box-sizing:border-box;margin:0;padding:0}body{font-family:Inter,Segoe UI,Arial,sans-serif;background:#f6f8fb;color:#0f172a;font-size:14px;line-height:1.5}
          .shell{display:grid;grid-template-columns:270px 1fr;min-height:100vh}
          .nav{background:#fff;border-right:1px solid #e2e8f0;padding:18px 14px;position:sticky;top:0;height:100vh;overflow-y:auto}
          .nav h3{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:#64748b;margin-bottom:10px}
          .nav-link{display:block;padding:8px 10px;border-radius:8px;text-decoration:none;color:#1e293b;margin-bottom:5px;border:1px solid #f1f5f9;font-size:12px}
          .nav-link:hover{background:#eff6ff;border-color:#bfdbfe}
          .nav-id{display:block;font-weight:700;color:#2563eb;font-size:11px}.nav-lbl{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#475569}
          .main{padding:26px 32px;max-width:1120px}
          .hero{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:20px 24px;margin-bottom:16px}
          .hero h1{font-size:1.35rem;margin-bottom:4px}.muted{color:#64748b;font-size:12.5px}
          .doc-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:16px}
          .doc-box{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;font-size:13px}
          .doc-box h4{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#64748b;margin-bottom:6px}
          .kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin-bottom:18px}
          .kpi{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:12px 14px}.kpi b{display:block;font-size:1.3rem;margin-top:2px}
          .tbl-card{background:#fff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden}
          table{width:100%;border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid #f1f5f9;padding:10px 12px;text-align:left;vertical-align:top}
          th{background:#f8fafc;font-size:11.5px;text-transform:uppercase;color:#475569}
          .old-cell{color:#b91c1c;background:#fef2f2}.new-cell{color:#15803d;background:#f0fdf4}
          .badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;background:#f1f5f9;color:#334155}
          .badge.added{background:#dcfce7;color:#166534}.badge.deleted{background:#fee2e2;color:#991b1b}.badge.replaced{background:#fef3c7;color:#92400e}
          .badge.layout,.badge.formatting,.badge.object,.badge.visual{background:#ede9fe;color:#5b21b6}
        </style></head><body><div class="shell">
        <aside class="nav"><h3>Modifications (${changes.length})</h3>${navLinks || '<p class="muted">No differences detected.</p>'}</aside>
        <main class="main">
          <section class="hero">
            <h1>Executive PDF Comparison Report</h1>
            <p class="muted"><strong>Generated:</strong> ${escapeHtml(new Date().toLocaleString())} &bull; <strong>Engine:</strong> Text + Paragraph Structure + Formatting + Box/Object + RGB Visual Diff</p>
          </section>
          <section class="doc-grid">
            <div class="doc-box">
              <h4>Original Document</h4>
              <div><strong>File:</strong> ${escapeHtml(getDocFilename())}</div>
              <div><strong>Pages / Words:</strong> ${compareResultData.oldPageCount} pages &bull; ${om.wordCount ?? '—'} words</div>
              <div><strong>Created:</strong> ${escapeHtml(fmtPdfDt(om.creationDate))}</div>
              <div><strong>Modified:</strong> ${escapeHtml(fmtPdfDt(om.modDate))}</div>
            </div>
            <div class="doc-box">
              <h4>Revised Document</h4>
              <div><strong>File:</strong> ${escapeHtml(lastComparedRevisedName)}</div>
              <div><strong>Pages / Words:</strong> ${compareResultData.newPageCount} pages &bull; ${nm.wordCount ?? '—'} words</div>
              <div><strong>Created:</strong> ${escapeHtml(fmtPdfDt(nm.creationDate))}</div>
              <div><strong>Modified:</strong> ${escapeHtml(fmtPdfDt(nm.modDate))}</div>
            </div>
          </section>
          <section class="kpis">
            <div class="kpi"><span class="muted">Total Changes</span><b>${changes.length}</b></div>
            <div class="kpi"><span class="muted">Text Edits</span><b>${textDiffs}</b></div>
            <div class="kpi"><span class="muted">Layout / Style / Box</span><b style="color:#6d28d9">${layoutDiffs}</b></div>
            <div class="kpi"><span class="muted">Words Modified</span><b>${compareResultData.wordsModified ?? 0}</b></div>
            <div class="kpi"><span class="muted">Word Delta</span><b>${((nm.wordCount || 0) - (om.wordCount || 0)) >= 0 ? '+' : ''}${(nm.wordCount || 0) - (om.wordCount || 0)}</b></div>
          </section>
          <section class="tbl-card">
            <table><thead><tr><th>#</th><th>Page</th><th>Type</th><th>Original / Removed</th><th>Revised / Updated</th></tr></thead>
            <tbody>${rows || '<tr><td colspan="5" style="text-align:center;color:#15803d;padding:24px;">Documents are 100% identical (0 text, layout, formatting, or visual differences)!</td></tr>'}</tbody></table>
          </section>
        </main></div></body></html>`;
      downloadTextFile(html, 'pdf_comparison_report.html', 'text/html;charset=utf-8');
      toast('Exported executive pdf_comparison_report.html!', 'success', 3000);
    });

    function renderCompareResults(data, newName) {
      lastComparedRevisedName = newName || 'Revised Document.pdf';
      const listEl = document.getElementById('compare-changes-list');
      const counter = document.getElementById('compare-change-counter');
      if (!oldPane || !newPane || !listEl) return;

      const hdrNew = document.querySelector('#compare-pane-new .cf-compare-pane-hdr');
      if (hdrNew) hdrNew.textContent = `Revised Document (${newName})`;

      const changes = data.changes || [];
      if (counter) counter.textContent = `${changes.length} change${changes.length === 1 ? '' : 's'}`;
      if (prevBtn) prevBtn.disabled = changes.length === 0;
      if (nextBtn) nextBtn.disabled = changes.length === 0;
      if (reportBtn) reportBtn.disabled = false;

      oldPane.innerHTML = '';
      newPane.innerHTML = '';
      (data.pages || []).forEach(pg => {
        const buildCard = (side) => {
          const wrap = document.createElement('div');
          wrap.className = 'cf-compare-page-wrap';
          wrap.id = `cmp-${side}-page-${pg.pageIndex}`;
          const imgSrc = side === 'old' ? pg.oldImage : pg.newImage;
          const pw = side === 'old' ? pg.oldWidth : pg.newWidth;
          const ph = side === 'old' ? pg.oldHeight : pg.newHeight;
          if (!imgSrc) {
            wrap.innerHTML = `<div style="padding:40px;text-align:center;color:#64748b;font-size:0.82rem;">No Page ${pg.pageIndex + 1} in ${side} document</div>`;
            return wrap;
          }
          const im = document.createElement('img');
          im.src = imgSrc;
          im.alt = `Page ${pg.pageIndex + 1}`;
          wrap.appendChild(im);

          const addBoxes = (rects, cls) => {
            (rects || []).forEach(r => {
              const d = document.createElement('div');
              d.className = `cf-diff-box ${cls}`;
              d.style.left = `${(r[0] / Math.max(1, pw)) * 100}%`;
              d.style.top = `${(r[1] / Math.max(1, ph)) * 100}%`;
              d.style.width = `${((r[2] - r[0]) / Math.max(1, pw)) * 100}%`;
              d.style.height = `${((r[3] - r[1]) / Math.max(1, ph)) * 100}%`;
              wrap.appendChild(d);
            });
          };
          if (side === 'old') addBoxes(pg.deletedRects, 'cf-diff-del');
          else addBoxes(pg.addedRects, 'cf-diff-add');
          addBoxes(pg.visualRects, 'cf-diff-vis');
          return wrap;
        };
        oldPane.appendChild(buildCard('old'));
        newPane.appendChild(buildCard('new'));
      });

      if (changes.length === 0) {
        listEl.innerHTML = '<div class="cf-sidebar-empty" style="color:#15803d;border-color:#86efac;">Documents are identical (0 differences found).</div>';
      } else {
        listEl.innerHTML = '';
        changes.forEach((ch, idx) => {
          const item = document.createElement('div');
          item.className = 'cf-compare-change-item' + (idx === 0 ? ' active' : '');
          item.innerHTML = `
            <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
              <strong>#${ch.id} &bull; ${escapeHtml(ch.kind.toUpperCase())}</strong>
              <span style="color:#64748b;">P${ch.pageIndex + 1}</span>
            </div>
            ${ch.oldText ? `<div style="color:#b91c1c;text-decoration:line-through;">${escapeHtml(ch.oldText)}</div>` : ''}
            ${ch.newText ? `<div style="color:#15803d;">${escapeHtml(ch.newText)}</div>` : ''}
          `;
          item.addEventListener('click', () => jumpToChange(idx));
          listEl.appendChild(item);
        });
      }
    }
  }

  // ===========================================================================
  // FEATURE 8: SEPARATE BOOKMARKS (USER-DRIVEN) & TABLE OF CONTENTS (TOC)
  //            ISS-044, ISS-045, ISS-046
  // ===========================================================================
  let bookmarksState = [];       // Structured Table of Contents (ToC -> PDF /Outlines + Printable ToC Page)
  let userBookmarksState = [];   // Strictly User-Driven Navigation Bookmarks (Never printed, no Auto!)
  let userBookmarksDirty = false; // Preserves unsaved local user bookmarks across background ToC/PDF refreshes
  let tocPageInfoState = { inserted: false, pageNumbers: [], startPage: null, count: 0 };
  let bookmarkMutationVersion = 0; // Prevents stale background /api/bookmarks/get from overwriting newer user edits!
  let pendingLinkRect = null;
  let bookmarkUidCounter = 1;
  const collapsedBookmarkIds = new Set();
  let bmDragState = null;
  let userBmDragIdx = null;

  function syncTotalBookmarksRailBadge() {
    const badge = document.getElementById('sidebar-bookmarks-count');
    const uPill = document.getElementById('bm-user-count');
    const tPill = document.getElementById('bm-toc-count');
    const total = bookmarksState.length + userBookmarksState.length;
    if (uPill) uPill.textContent = String(userBookmarksState.length);
    if (tPill) tPill.textContent = String(bookmarksState.length);
    if (badge) {
      badge.textContent = String(total);
      badge.style.display = total > 0 ? 'inline-block' : 'none';
    }
    const insBtn = document.getElementById('btn-toc-open-insert');
    if (insBtn) {
      insBtn.disabled = !hasOpenDoc() || bookmarksState.length === 0;
      insBtn.textContent = tocPageInfoState.inserted ? 'Update ToC Page' : 'Insert ToC Page';
    }
    const chk = document.getElementById('chk-toc-in-document');
    const stBadge = document.getElementById('toc-doc-status-badge');
    if (chk) {
      chk.checked = Boolean(tocPageInfoState.inserted);
      chk.disabled = !hasOpenDoc() || (!tocPageInfoState.inserted && bookmarksState.length === 0);
    }
    if (stBadge) {
      if (tocPageInfoState.inserted && tocPageInfoState.startPage) {
        const pgTxt = tocPageInfoState.count > 1
          ? `Pages ${tocPageInfoState.startPage}–${tocPageInfoState.startPage + tocPageInfoState.count - 1}`
          : `On Page ${tocPageInfoState.startPage}`;
        stBadge.textContent = pgTxt;
        stBadge.classList.add('is-active');
      } else {
        stBadge.textContent = 'Not in doc';
        stBadge.classList.remove('is-active');
      }
    }
  }

  function renderUserBookmarksList() {
    syncTotalBookmarksRailBadge();
    const listEl = document.getElementById('user-bookmarks-list');
    if (!listEl) return;
    if (!hasOpenDoc()) {
      listEl.innerHTML = '<div class="cf-sidebar-empty">Open a PDF to add personal navigation bookmarks.</div>';
      return;
    }
    if (userBookmarksState.length === 0) {
      listEl.innerHTML = '<div class="cf-sidebar-empty">No user bookmarks yet. Add one above to mark pages for quick navigation.</div>';
      return;
    }
    listEl.innerHTML = '';
    userBookmarksState.forEach((ubm, idx) => {
      const row = document.createElement('div');
      row.className = 'cf-bm-item cf-ubm-item';
      row.draggable = true;

      const grip = document.createElement('span');
      grip.className = 'cf-bm-drag-handle';
      grip.textContent = '⋮⋮';
      grip.title = 'Drag to reorder bookmark';

      const icon = document.createElement('span');
      icon.className = 'cf-ubm-pin';
      icon.textContent = '🔖';
      icon.setAttribute('aria-hidden', 'true');

      const title = document.createElement('span');
      title.className = 'cf-bm-title';
      title.textContent = ubm.title;
      title.title = `Jump to Page ${ubm.page} (Personal Bookmark — not printed)`;
      title.addEventListener('click', () => {
        const pm = window.engine && window.engine.pages[ubm.page - 1];
        if (pm && pm.pageElement) {
          pm.pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      });

      const pg = document.createElement('span');
      pg.className = 'cf-bm-page';
      pg.textContent = `P${ubm.page}`;

      const renBtn = document.createElement('button');
      renBtn.type = 'button';
      renBtn.className = 'cf-bm-act';
      renBtn.title = 'Rename Table of Contents Entry';
      renBtn.textContent = '✎';
      renBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'cf-input';
        inp.value = ubm.title;
        inp.style.height = '22px';
        inp.style.fontSize = '0.74rem';
        inp.style.padding = '1px 5px';
        const commit = () => {
          const v = inp.value.trim();
          if (v && v !== ubm.title) {
            ubm.title = v;
            userBookmarksDirty = true;
            bookmarkMutationVersion++;
          }
          renderUserBookmarksList();
        };
        inp.addEventListener('blur', commit);
        inp.addEventListener('keydown', (ke) => {
          if (ke.key === 'Enter') { ke.preventDefault(); commit(); }
          if (ke.key === 'Escape') { renderUserBookmarksList(); }
        });
        row.replaceChild(inp, title);
        inp.focus();
        inp.select();
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'cf-bm-act danger';
      delBtn.title = 'Delete Table of Contents Entry';
      delBtn.textContent = '×';
      delBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        userBookmarksState.splice(idx, 1);
        userBookmarksDirty = true;
        bookmarkMutationVersion++;
        renderUserBookmarksList();
      });

      row.addEventListener('dragstart', (e) => {
        userBmDragIdx = idx;
        row.classList.add('cf-bm-dragging');
        if (e.dataTransfer) { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(idx)); }
      });
      row.addEventListener('dragover', (e) => {
        if (userBmDragIdx === null) return;
        e.preventDefault();
        e.stopPropagation();
        clearBookmarkDropIndicators();
        if (userBmDragIdx === idx) return;
        const r = row.getBoundingClientRect();
        row.classList.add((e.clientY - r.top) > r.height * 0.5 ? 'cf-bm-drop-after' : 'cf-bm-drop-before');
      });
      row.addEventListener('drop', (e) => {
        if (userBmDragIdx === null) return;
        e.preventDefault();
        e.stopPropagation();
        const from = userBmDragIdx;
        userBmDragIdx = null;
        clearBookmarkDropIndicators();
        if (from === idx) return;
        const r = row.getBoundingClientRect();
        const after = (e.clientY - r.top) > r.height * 0.5;
        const [moved] = userBookmarksState.splice(from, 1);
        let ins = after ? idx + 1 : idx;
        if (from < ins) ins--;
        userBookmarksState.splice(Math.max(0, Math.min(userBookmarksState.length, ins)), 0, moved);
        userBookmarksDirty = true;
        bookmarkMutationVersion++;
        renderUserBookmarksList();
      });
      row.addEventListener('dragend', () => {
        userBmDragIdx = null;
        clearBookmarkDropIndicators();
        row.classList.remove('cf-bm-dragging');
      });

      row.appendChild(grip);
      row.appendChild(icon);
      row.appendChild(title);
      row.appendChild(pg);
      row.appendChild(renBtn);
      row.appendChild(delBtn);
      listEl.appendChild(row);
    });
  }

  async function saveUserBookmarksToPdf() {
    if (!requireDoc()) return;
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const data = await postJson('/api/user-bookmarks/set', {
        pdf_base64: base64,
        userBookmarks: userBookmarksState,
        password: getDocPassword()
      });
      await applyMutatedPdf(data.updatedPdfBase64, buffer, `Saved ${data.userBookmarkCount} user bookmark(s)`);
      userBookmarksDirty = false;
      toast(`Saved ${data.userBookmarkCount} user bookmark(s) (navigation-only, never printed)!`, 'success', 3000);
    } catch (err) {
      toast(`Save bookmarks error: ${err.message}`, 'error', 4000);
    }
  }

  function ensureBookmarkUids() {
    bookmarksState.forEach((bm) => {
      if (!bm._uid) bm._uid = `bm_${bookmarkUidCounter++}_${Date.now()}`;
    });
  }

  function getBookmarkSubtreeEnd(idx) {
    if (idx < 0 || idx >= bookmarksState.length) return idx;
    const baseLevel = bookmarksState[idx].level || 1;
    let end = idx + 1;
    while (end < bookmarksState.length && (bookmarksState[end].level || 1) > baseLevel) {
      end++;
    }
    return end;
  }

  function normalizeBookmarkLevels() {
    let prevLv = 0;
    bookmarksState.forEach((bm, i) => {
      let lv = Math.max(1, Math.min(4, parseInt(bm.level, 10) || 1));
      if (i === 0) lv = 1;
      else if (lv > prevLv + 1) lv = prevLv + 1;
      bm.level = lv;
      prevLv = lv;
    });
  }

  function getForbiddenDragBadge() {
    let badge = document.getElementById('bm-drag-forbidden-badge');
    if (!badge) {
      badge = document.createElement('div');
      badge.id = 'bm-drag-forbidden-badge';
      badge.className = 'cf-bm-forbidden-badge';
      badge.innerHTML = '<span class="cf-bm-forbidden-x" aria-hidden="true">&times;</span><span>Cannot drop here</span>';
      document.body.appendChild(badge);
    }
    return badge;
  }

  function hideForbiddenDragBadge() {
    const badge = document.getElementById('bm-drag-forbidden-badge');
    if (badge) badge.style.display = 'none';
  }

  function clearBookmarkDropIndicators() {
    document.querySelectorAll('.cf-bm-item.cf-bm-drop-before, .cf-bm-item.cf-bm-drop-after, .cf-bm-item.cf-bm-drop-forbidden').forEach((el) => {
      el.classList.remove('cf-bm-drop-before', 'cf-bm-drop-after', 'cf-bm-drop-forbidden');
    });
  }

  // Global dragover tracker while dragging a bookmark: shows red cross whenever pointer is outside permitted tree!
  document.addEventListener('dragover', (e) => {
    if (!bmDragState) return;
    const listEl = document.getElementById('bookmarks-tree-list');
    const inTree = listEl && listEl.contains(e.target);
    if (!inTree) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'none';
      clearBookmarkDropIndicators();
      const badge = getForbiddenDragBadge();
      badge.style.left = `${Math.min(window.innerWidth - 150, e.clientX + 14)}px`;
      badge.style.top = `${Math.min(window.innerHeight - 36, e.clientY + 14)}px`;
      badge.style.display = 'inline-flex';
    }
  });

  document.addEventListener('drop', () => {
    if (!bmDragState) return;
    hideForbiddenDragBadge();
    clearBookmarkDropIndicators();
    bmDragState = null;
  });

  document.addEventListener('dragend', () => {
    if (!bmDragState) return;
    hideForbiddenDragBadge();
    clearBookmarkDropIndicators();
    document.querySelectorAll('.cf-bm-item.cf-bm-dragging').forEach(el => el.classList.remove('cf-bm-dragging'));
    bmDragState = null;
  });

  function renderBookmarksList() {
    ensureBookmarkUids();
    syncTotalBookmarksRailBadge();
    const listEl = document.getElementById('bookmarks-tree-list');
    const treeCtrls = document.getElementById('bm-tree-controls');
    if (!listEl) return;
    if (!hasOpenDoc()) {
      if (treeCtrls) treeCtrls.style.display = 'none';
      listEl.innerHTML = '<div class="cf-sidebar-empty">Open a PDF to view, auto-generate, or build a Table of Contents.</div>';
      return;
    }
    if (bookmarksState.length === 0) {
      if (treeCtrls) treeCtrls.style.display = 'none';
      listEl.innerHTML = '<div class="cf-sidebar-empty">No ToC entries yet. Click "Auto" or "+ Add" above, then "Save ToC".</div>';
      return;
    }

    // Determine whether any parent nodes exist (to show Expand/Collapse All bar cleanly)
    let anyParent = false;
    for (let i = 0; i < bookmarksState.length; i++) {
      if (getBookmarkSubtreeEnd(i) > i + 1) { anyParent = true; break; }
    }
    if (treeCtrls) {
      treeCtrls.style.display = bookmarksState.length > 1 ? 'flex' : 'none';
      const expBtn = document.getElementById('btn-bm-expand-all');
      const colBtn = document.getElementById('btn-bm-collapse-all');
      if (expBtn) expBtn.style.display = anyParent ? 'inline-flex' : 'none';
      if (colBtn) colBtn.style.display = anyParent ? 'inline-flex' : 'none';
    }

    listEl.innerHTML = '';

    // Walk bookmarks respecting hierarchical parent collapse state!
    // If a parent at level L is collapsed, skip all descendants (> L) until the next node <= L.
    let collapsedBelowLevel = null;

    bookmarksState.forEach((bm, idx) => {
      const lv = bm.level || 1;
      if (collapsedBelowLevel !== null) {
        if (lv > collapsedBelowLevel) return;
        collapsedBelowLevel = null;
      }

      const subtreeEnd = getBookmarkSubtreeEnd(idx);
      const childCount = Math.max(0, subtreeEnd - idx - 1);
      const hasChildren = childCount > 0;
      const isCollapsed = hasChildren && collapsedBookmarkIds.has(bm._uid);
      if (isCollapsed) {
        collapsedBelowLevel = lv;
      }

      const row = document.createElement('div');
      row.className = 'cf-bm-item' + (hasChildren ? ' has-children' : '') + (isCollapsed ? ' is-collapsed' : '');
      row.dataset.bmIdx = String(idx);
      row.draggable = true;
      row.style.marginLeft = `${Math.max(0, (lv - 1) * 14)}px`;

      // Drag handle
      const dragGrip = document.createElement('span');
      dragGrip.className = 'cf-bm-drag-handle';
      dragGrip.title = 'Drag up or down to reorder Table of Contents entry';
      dragGrip.textContent = '⋮⋮';

      // Hierarchical Expand / Collapse chevron for parents, aligned spacer for leaves
      if (hasChildren) {
        const togBtn = document.createElement('button');
        togBtn.type = 'button';
        togBtn.className = 'cf-bm-toggle';
        togBtn.setAttribute('aria-expanded', isCollapsed ? 'false' : 'true');
        togBtn.title = isCollapsed ? `Expand (${childCount} sub-entr${childCount === 1 ? 'y' : 'ies'})` : 'Collapse sub-entries';
        togBtn.textContent = isCollapsed ? '▸' : '▾';
        togBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          if (collapsedBookmarkIds.has(bm._uid)) collapsedBookmarkIds.delete(bm._uid);
          else collapsedBookmarkIds.add(bm._uid);
          renderBookmarksList();
        });
        row.appendChild(dragGrip);
        row.appendChild(togBtn);
      } else {
        const spacer = document.createElement('span');
        spacer.className = 'cf-bm-toggle-spacer';
        row.appendChild(dragGrip);
        row.appendChild(spacer);
      }

      const title = document.createElement('span');
      title.className = 'cf-bm-title';
      title.textContent = bm.title;
      title.title = `Jump to Page ${bm.page}${typeof bm.y === 'number' ? ` (y=${Math.round(bm.y)}pt)` : ''}`;
      title.addEventListener('click', () => {
        const pm = window.engine && window.engine.pages[bm.page - 1];
        if (pm && pm.pageElement) {
          const vp = document.getElementById('viewport');
          if (vp && typeof bm.y === 'number' && bm.y > 0) {
            const scale = (window.engine && window.engine.currentScale) || 1;
            const targetTop = Math.max(0, pm.pageElement.offsetTop + Math.round(bm.y * scale) - 24);
            vp.scrollTo({ top: targetTop, behavior: 'smooth' });
          } else {
            pm.pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }
        }
      });

      row.appendChild(title);

      if (isCollapsed) {
        const cntPill = document.createElement('span');
        cntPill.className = 'cf-bm-child-count';
        cntPill.textContent = `+${childCount}`;
        cntPill.title = `${childCount} collapsed sub-entry(ies)`;
        row.appendChild(cntPill);
      }

      const pg = document.createElement('span');
      pg.className = 'cf-bm-page';
      pg.textContent = `P${bm.page}`;

      const outBtn = document.createElement('button');
      outBtn.type = 'button';
      outBtn.className = 'cf-bm-act';
      outBtn.title = 'Outdent';
      outBtn.textContent = '◀';
      outBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (bm.level > 1) { bm.level--; normalizeBookmarkLevels(); renderBookmarksList(); }
      });

      const inBtn = document.createElement('button');
      inBtn.type = 'button';
      inBtn.className = 'cf-bm-act';
      inBtn.title = 'Indent (Nest under previous)';
      inBtn.textContent = '▶';
      inBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (idx > 0 && bm.level < 4) { bm.level++; normalizeBookmarkLevels(); renderBookmarksList(); }
      });

      const renBtn = document.createElement('button');
      renBtn.type = 'button';
      renBtn.className = 'cf-bm-act';
      renBtn.title = 'Rename Table of Contents Entry';
      renBtn.textContent = '✎';
      renBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const editInp = document.createElement('input');
        editInp.type = 'text';
        editInp.className = 'cf-input';
        editInp.value = bm.title;
        editInp.style.height = '22px';
        editInp.style.fontSize = '0.75rem';
        editInp.style.padding = '1px 5px';
        const commitRename = () => {
          const val = editInp.value.trim();
          if (val) bm.title = val;
          renderBookmarksList();
        };
        editInp.addEventListener('blur', commitRename);
        editInp.addEventListener('keydown', (ke) => {
          if (ke.key === 'Enter') { ke.preventDefault(); commitRename(); }
          if (ke.key === 'Escape') { renderBookmarksList(); }
        });
        row.replaceChild(editInp, title);
        editInp.focus();
        editInp.select();
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'cf-bm-act danger';
      delBtn.title = 'Delete Table of Contents Entry';
      delBtn.textContent = '×';
      delBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        collapsedBookmarkIds.delete(bm._uid);
        bookmarksState.splice(idx, 1);
        normalizeBookmarkLevels();
        renderBookmarksList();
      });

      // Drag-and-drop handlers (ISS-043 #3b)
      row.addEventListener('dragstart', (e) => {
        if (e.target && e.target.tagName === 'INPUT') { e.preventDefault(); return; }
        const end = getBookmarkSubtreeEnd(idx);
        bmDragState = { startIdx: idx, endIdx: end };
        row.classList.add('cf-bm-dragging');
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', String(idx));
        }
      });

      row.addEventListener('dragover', (e) => {
        if (!bmDragState) return;
        e.preventDefault();
        e.stopPropagation();
        clearBookmarkDropIndicators();
        // Forbid dropping a parent onto itself or inside its own subtree
        const isForbiddenTarget = (idx >= bmDragState.startIdx && idx < bmDragState.endIdx);
        if (isForbiddenTarget) {
          if (e.dataTransfer) e.dataTransfer.dropEffect = 'none';
          row.classList.add('cf-bm-drop-forbidden');
          const fb = getForbiddenDragBadge();
          fb.style.left = `${Math.min(window.innerWidth - 150, e.clientX + 14)}px`;
          fb.style.top = `${Math.min(window.innerHeight - 36, e.clientY + 14)}px`;
          fb.style.display = 'inline-flex';
          return;
        }
        hideForbiddenDragBadge();
        if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
        const rect = row.getBoundingClientRect();
        const placeAfter = (e.clientY - rect.top) > (rect.height * 0.5);
        row.classList.add(placeAfter ? 'cf-bm-drop-after' : 'cf-bm-drop-before');
      });

      row.addEventListener('drop', (e) => {
        if (!bmDragState) return;
        e.preventDefault();
        e.stopPropagation();
        const { startIdx, endIdx } = bmDragState;
        hideForbiddenDragBadge();
        clearBookmarkDropIndicators();
        bmDragState = null;

        if (idx >= startIdx && idx < endIdx) return; // Forbidden drop ignored safely
        const rect = row.getBoundingClientRect();
        const placeAfter = (e.clientY - rect.top) > (rect.height * 0.5);
        // When dropping after a collapsed parent, insert after its whole subtree!
        let targetInsertIdx = placeAfter ? getBookmarkSubtreeEnd(idx) : idx;

        const blockLen = endIdx - startIdx;
        const movingSlice = bookmarksState.splice(startIdx, blockLen);
        if (targetInsertIdx > startIdx) {
          targetInsertIdx -= blockLen;
        }
        targetInsertIdx = Math.max(0, Math.min(bookmarksState.length, targetInsertIdx));
        bookmarksState.splice(targetInsertIdx, 0, ...movingSlice);
        normalizeBookmarkLevels();
        renderBookmarksList();
        toast('Reordered Table of Contents — click "Save ToC" to write changes into PDF.', 'info', 2600);
      });

      row.appendChild(pg);
      row.appendChild(outBtn);
      row.appendChild(inBtn);
      row.appendChild(renBtn);
      row.appendChild(delBtn);
      listEl.appendChild(row);
    });
  }

  async function loadBookmarksFromPdf() {
    const startVer = bookmarkMutationVersion;
    if (!hasOpenDoc()) {
      bookmarksState = [];
      userBookmarksState = [];
      tocPageInfoState = { inserted: false, pageNumbers: [], startPage: null, count: 0 };
      renderUserBookmarksList();
      renderBookmarksList();
      return;
    }
    try {
      const eng = window.engine;
      let data;
      if (eng && eng.serverDocId && !(eng.docSecurity && eng.docSecurity.isEncrypted)) {
        data = await postJson('/api/bookmarks/get', { docId: eng.serverDocId, password: getDocPassword() });
      } else {
        const { base64 } = await getCurrentPdfBase64AndBuffer();
        data = await postJson('/api/bookmarks/get', { pdf_base64: base64, password: getDocPassword() });
      }
      // Guard against stale async fetch clobbering newer user edits
      if (bookmarkMutationVersion !== startVer) return;
      bookmarksState = data.bookmarks || [];
      if (!userBookmarksDirty || (Array.isArray(data.userBookmarks) && data.userBookmarks.length > 0 && userBookmarksState.length === 0)) {
        userBookmarksState = data.userBookmarks || [];
      }
      tocPageInfoState = data.tocPageInfo || { inserted: false, pageNumbers: [], startPage: null, count: 0 };
      renderUserBookmarksList();
      renderBookmarksList();
    } catch (_) {
      if (bookmarkMutationVersion !== startVer) return;
      bookmarksState = [];
      if (!userBookmarksDirty) userBookmarksState = [];
      tocPageInfoState = { inserted: false, pageNumbers: [], startPage: null, count: 0 };
      renderUserBookmarksList();
      renderBookmarksList();
    }
  }

  function openInsertTocPageModal() {
    if (!requireDoc()) return;
    if (!bookmarksState.length) {
      toast('Add or Auto-Generate Table of Contents entries first before inserting a ToC page.', 'warning', 3400);
      syncTotalBookmarksRailBadge();
      return;
    }
    const total = (window.engine && window.engine.pages && window.engine.pages.length) || 1;
    const hint = document.getElementById('toc-insert-custom-hint');
    if (hint) hint.textContent = `Single page number only (1–${total + 1})`;
    const confirmBtn = document.getElementById('btn-toc-confirm-insert');
    if (confirmBtn) confirmBtn.textContent = tocPageInfoState.inserted ? 'Update ToC Page' : 'Insert ToC Page';
    openModal('modal-insert-toc-page');
  }

  async function executeInsertTocPage() {
    if (!requireDoc()) return;
    if (!bookmarksState.length) {
      toast('No active Table of Contents entries to insert.', 'warning', 3000);
      return;
    }
    const targetMode = document.querySelector('input[name="toc-insert-target"]:checked')?.value || 'page2';
    const customEl = document.getElementById('toc-insert-custom-page');
    const titleEl = document.getElementById('toc-insert-title');
    let customPage = null;
    if (targetMode === 'custom') {
      const raw = String(customEl?.value || '').trim();
      if (!/^\d+$/.test(raw)) {
        toast('Enter a single whole page number for custom placement.', 'error', 3200);
        return;
      }
      customPage = parseInt(raw, 10);
    }

    const btn = document.getElementById('btn-toc-confirm-insert');
    if (btn) { btn.disabled = true; btn.textContent = 'Inserting ToC...'; }
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const data = await postJson('/api/toc/insert-page', {
        pdf_base64: base64,
        bookmarks: bookmarksState,
        targetMode,
        customPage,
        title: titleEl?.value || 'Table of Contents',
        showLeaders: !!document.getElementById('toc-opt-leaders')?.checked,
        showPageNumbers: !!document.getElementById('toc-opt-pagenums')?.checked,
        inheritStyle: !!document.getElementById('toc-opt-style')?.checked,
        password: getDocPassword(),
      });
      bookmarkMutationVersion++;
      if (data.bookmarks) bookmarksState = data.bookmarks;
      if (Array.isArray(data.userBookmarks) && data.userBookmarks.length > 0) {
        userBookmarksState = data.userBookmarks;
      } else if (userBookmarksState.length > 0) {
        const insPg = Number(data.insertedAtPage || 1);
        const cntPg = Number(data.tocPageCount || 1);
        userBookmarksState.forEach(ub => {
          if ((ub.page || 1) >= insPg) ub.page = (ub.page || 1) + cntPg;
        });
      }
      tocPageInfoState = data.tocPageInfo || { inserted: true, pageNumbers: [data.insertedAtPage], startPage: data.insertedAtPage, count: data.tocPageCount || 1 };
      renderUserBookmarksList();
      renderBookmarksList();
      closeModal('modal-insert-toc-page');

      await applyMutatedPdf(
        data.updatedPdfBase64,
        buffer,
        `Inserted printable Table of Contents (${data.linksCreated} links) at Page ${data.insertedAtPage}`
      );
      renderUserBookmarksList();
      renderBookmarksList();
      const pm = window.engine && window.engine.pages && window.engine.pages[Math.max(0, (data.insertedAtPage || 1) - 1)];
      if (pm && pm.pageElement) pm.pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
      toast(`Inserted printable ToC at Page ${data.insertedAtPage} (${data.linksCreated} clickable links)!`, 'success', 3800);
    } catch (err) {
      toast(`Insert ToC Page failed: ${err.message}`, 'error', 4200);
      syncTotalBookmarksRailBadge();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = tocPageInfoState.inserted ? 'Update ToC Page' : 'Insert ToC Page'; }
    }
  }

  async function executeRemoveTocPage() {
    if (!requireDoc()) return;
    const prevTocPages = Array.isArray(tocPageInfoState.pageNumbers) ? [...tocPageInfoState.pageNumbers] : [];
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const data = await postJson('/api/toc/remove-page', {
        pdf_base64: base64,
        password: getDocPassword(),
      });
      bookmarkMutationVersion++;
      if (data.bookmarks) bookmarksState = data.bookmarks;
      if (Array.isArray(data.userBookmarks) && data.userBookmarks.length > 0) {
        userBookmarksState = data.userBookmarks;
      } else if (userBookmarksState.length > 0 && prevTocPages.length > 0) {
        userBookmarksState.forEach(ub => {
          const shift = prevTocPages.filter(p => p < (ub.page || 1)).length;
          if (shift > 0) ub.page = Math.max(1, (ub.page || 1) - shift);
        });
      }
      tocPageInfoState = data.tocPageInfo || { inserted: false, pageNumbers: [], startPage: null, count: 0 };
      renderUserBookmarksList();
      renderBookmarksList();
      if ((data.removedCount || 0) > 0) {
        await applyMutatedPdf(data.updatedPdfBase64, buffer, `Removed printable ToC page (${data.removedCount} page(s))`);
        toast(`Removed printable Table of Contents page from document.`, 'success', 3200);
      }
      renderUserBookmarksList();
      renderBookmarksList();
    } catch (err) {
      toast(`Remove ToC Page error: ${err.message}`, 'error', 4000);
      syncTotalBookmarksRailBadge();
    }
  }

  async function saveBookmarksToPdf() {
    if (!requireDoc()) return;
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const data = await postJson('/api/bookmarks/set', {
        pdf_base64: base64,
        bookmarks: bookmarksState,
        password: getDocPassword()
      });
      await applyMutatedPdf(data.updatedPdfBase64, buffer, `Updated PDF Table of Contents (${data.bookmarkCount} entry(ies))`);
      toast(`Saved ${data.bookmarkCount} Table of Contents entry(ies) into PDF!`, 'success', 3000);
    } catch (err) {
      toast(`Table of Contents save error: ${err.message}`, 'error', 4000);
    }
  }

  // ISS-028: Smart Auto-Bookmarks Generator & Conflict Resolution Modal
  let autoBookmarkCandidates = [];
  let autoBookmarkExistingCount = 0;

  function renderAutoBookmarkCandidates() {
    const listEl = document.getElementById('abm-candidates-list');
    const countEl = document.getElementById('abm-selected-count');
    if (!listEl) return;
    const selectedCount = autoBookmarkCandidates.filter(c => c.selected).length;
    if (countEl) {
      countEl.textContent = `${selectedCount} of ${autoBookmarkCandidates.length} heading(s) selected`;
    }
    listEl.innerHTML = '';
    if (autoBookmarkCandidates.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'cf-sidebar-empty';
      empty.textContent = 'No heading candidates matched the current filters. Try enabling "Include Box/Card Titles" or disabling "Numbered Headings Only", then click Re-Scan.';
      listEl.appendChild(empty);
      return;
    }
    autoBookmarkCandidates.forEach((cand) => {
      const row = document.createElement('div');
      row.className = 'cf-abm-row';
      row.title = cand.reason || '';

      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.checked = !!cand.selected;
      chk.addEventListener('change', () => {
        cand.selected = chk.checked;
        if (countEl) {
          const selNow = autoBookmarkCandidates.filter(c => c.selected).length;
          countEl.textContent = `${selNow} of ${autoBookmarkCandidates.length} heading(s) selected`;
        }
      });

      const lvlSel = document.createElement('select');
      [1, 2, 3, 4].forEach((lv) => {
        const opt = document.createElement('option');
        opt.value = String(lv);
        opt.textContent = `H${lv}`;
        if (cand.level === lv) opt.selected = true;
        lvlSel.appendChild(opt);
      });
      lvlSel.addEventListener('change', () => {
        cand.level = Math.max(1, Math.min(4, parseInt(lvlSel.value, 10) || 1));
      });

      const titleInp = document.createElement('input');
      titleInp.type = 'text';
      titleInp.value = cand.title || '';
      titleInp.maxLength = 140;
      titleInp.addEventListener('input', () => { cand.title = titleInp.value; });

      const pgEl = document.createElement('span');
      pgEl.className = 'cf-abm-pg';
      pgEl.textContent = `P${cand.page}`;

      const badge = document.createElement('span');
      badge.className = `cf-abm-badge ${cand.confidence === 'high' ? 'high' : 'review'}`;
      badge.textContent = cand.confidence === 'high' ? 'High' : 'Review';

      row.appendChild(chk);
      row.appendChild(lvlSel);
      row.appendChild(titleInp);
      row.appendChild(pgEl);
      row.appendChild(badge);
      listEl.appendChild(row);
    });
  }

  async function runAutoBookmarkScan() {
    if (!requireDoc()) return;
    const subEl = document.getElementById('abm-summary-sub');
    const conflictsEl = document.getElementById('abm-conflicts-box');
    const existingRow = document.getElementById('abm-existing-conflict-row');
    const listEl = document.getElementById('abm-candidates-list');
    if (listEl) listEl.innerHTML = '<div class="cf-sidebar-empty">Analyzing document structure &amp; heading hierarchy...</div>';
    if (conflictsEl) { conflictsEl.innerHTML = ''; conflictsEl.style.display = 'none'; }

    const options = {
      excludeMargins: !!document.getElementById('abm-opt-margins')?.checked,
      excludeTables: !!document.getElementById('abm-opt-tables')?.checked,
      includeBoxHeadings: !!document.getElementById('abm-opt-boxes')?.checked,
      requireNumbering: !!document.getElementById('abm-opt-numbered')?.checked,
      maxDepth: parseInt(document.getElementById('abm-opt-depth')?.value || '3', 10) || 3,
    };

    try {
      const eng = window.engine;
      let data;
      if (eng && eng.serverDocId && !(eng.docSecurity && eng.docSecurity.isEncrypted)) {
        data = await postJson('/api/bookmarks/auto-generate', { docId: eng.serverDocId, options, password: getDocPassword() });
      } else {
        const { base64 } = await getCurrentPdfBase64AndBuffer();
        data = await postJson('/api/bookmarks/auto-generate', { pdf_base64: base64, options, password: getDocPassword() });
      }
      autoBookmarkCandidates = Array.isArray(data.candidates) ? data.candidates.map(c => ({ ...c })) : [];
      autoBookmarkExistingCount = Math.max(Number(data.existingCount || 0), bookmarksState.length);
      if (subEl) subEl.textContent = data.summary || `Method: ${data.methodLabel || 'Smart Scanner'}`;

      const allConflicts = Array.isArray(data.conflicts) ? data.conflicts.slice() : [];
      if (bookmarksState.length > 0 && !allConflicts.some(c => c.type === 'existing_bookmarks')) {
        allConflicts.unshift({
          type: 'existing_bookmarks',
          severity: 'warning',
          title: `Table of Contents currently has ${bookmarksState.length} entry(ies)`,
          message: 'Choose Replace, Smart Merge, or Append below before creating Table of Contents.',
        });
      }
      if (conflictsEl && allConflicts.length > 0) {
        conflictsEl.innerHTML = '';
        allConflicts.forEach((cf) => {
          const box = document.createElement('div');
          box.className = `cf-abm-conflict-banner ${cf.severity === 'info' ? 'info' : ''}`;
          const strong = document.createElement('strong');
          strong.textContent = cf.title || 'Notice';
          const sep = document.createTextNode(' — ');
          const msg = document.createTextNode(cf.message || '');
          box.appendChild(strong);
          box.appendChild(sep);
          box.appendChild(msg);
          conflictsEl.appendChild(box);
        });
        conflictsEl.style.display = 'flex';
      }
      if (existingRow) {
        existingRow.style.display = autoBookmarkExistingCount > 0 ? 'block' : 'none';
      }
      renderAutoBookmarkCandidates();
    } catch (err) {
      if (listEl) {
        listEl.innerHTML = '';
        const errDiv = document.createElement('div');
        errDiv.className = 'cf-sidebar-empty';
        errDiv.textContent = `Table of Contents scan failed: ${err.message}`;
        listEl.appendChild(errDiv);
      }
      toast(`Table of Contents scan error: ${err.message}`, 'error', 4000);
    }
  }

  function initAutoBookmarksModal() {
    document.getElementById('btn-bookmark-auto-generate')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      openModal('modal-auto-bookmarks');
      runAutoBookmarkScan();
    });
    document.getElementById('btn-abm-rescan')?.addEventListener('click', runAutoBookmarkScan);
    document.getElementById('btn-abm-select-all')?.addEventListener('click', () => {
      autoBookmarkCandidates.forEach(c => { c.selected = true; });
      renderAutoBookmarkCandidates();
    });
    document.getElementById('btn-abm-select-high')?.addEventListener('click', () => {
      autoBookmarkCandidates.forEach(c => { c.selected = (c.confidence === 'high'); });
      renderAutoBookmarkCandidates();
    });
    document.getElementById('btn-abm-clear-all')?.addEventListener('click', () => {
      autoBookmarkCandidates.forEach(c => { c.selected = false; });
      renderAutoBookmarkCandidates();
    });
    document.getElementById('btn-abm-create')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      const picked = autoBookmarkCandidates
        .filter(c => c.selected && String(c.title || '').trim())
        .map(c => ({
          level: Math.max(1, Math.min(4, parseInt(c.level, 10) || 1)),
          title: String(c.title).trim(),
          page: Math.max(1, parseInt(c.page, 10) || 1),
          ...(typeof c.y === 'number' ? { y: c.y } : {}),
        }));
      if (picked.length === 0) {
        toast('Select at least one heading to create Table of Contents.', 'warning', 3000);
        return;
      }
      const mode = document.querySelector('input[name="abm-merge-mode"]:checked')?.value || 'replace';
      let finalList = picked;
      if (autoBookmarkExistingCount > 0 && mode === 'append') {
        finalList = [...bookmarksState, ...picked];
      } else if (autoBookmarkExistingCount > 0 && mode === 'merge') {
        const seen = new Set(bookmarksState.map(b => `${b.page}::${String(b.title || '').trim().toLowerCase()}`));
        finalList = [...bookmarksState];
        picked.forEach((item) => {
          const k = `${item.page}::${item.title.toLowerCase()}`;
          if (!seen.has(k)) {
            seen.add(k);
            finalList.push(item);
          }
        });
        finalList.sort((a, b) => (a.page - b.page) || ((a.y || 0) - (b.y || 0)));
      }
      // Normalize orphan level jumps (first entry = 1, max +1 step)
      let prevLv = 0;
      finalList = finalList.map((b, i) => {
        let lv = Math.max(1, Math.min(4, b.level || 1));
        if (i === 0) lv = 1;
        else if (lv > prevLv + 1) lv = prevLv + 1;
        prevLv = lv;
        return { ...b, level: lv };
      });
      bookmarkMutationVersion++;
      bookmarksState = finalList;
      renderBookmarksList();
      closeModal('modal-auto-bookmarks');
      await saveBookmarksToPdf();
    });
  }

  function teardownLinkDrawMode() {
    document.querySelectorAll('.cf-link-overlay').forEach(el => el.remove());
  }

  // Find the topmost linkable Fabric object under the centre of a drawn link rectangle and attach the link
  // (stored in the object's local, un-rotated frame => follows move / scale / rotation).
  function attachLinkToObjectUnderRect(pending, info) {
    try {
      const pm = window.engine && window.engine.pages && window.engine.pages[pending.pageIndex];
      const fc = pm && pm.fabricCanvas;
      if (!fc || typeof fabric === 'undefined') return null;
      const [x0, y0, x1, y1] = pending.rect;
      const centre = new fabric.Point((x0 + x1) / 2, (y0 + y1) / 2);
      const skip = (o) => o.isHighlightObject || o.isRedactionObject || o.isUnderlineObject || o.isStrikethroughObject ||
        o.isCommentMarkup || o.isCommentPin || o.isCommentLine || o.excludeFromExport || o.isTableGuide;
      const objs = fc.getObjects().slice().reverse();
      const hit = objs.find(o => o && o.visible !== false && !skip(o) && typeof o.containsPoint === 'function' && o.containsPoint(centre, null, true));
      if (!hit) return null;
      const inv = fabric.util.invertTransform(hit.calcTransformMatrix());
      const w = Math.max(1, hit.width || 1), h = Math.max(1, hit.height || 1);
      const loc = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].map(([x, y]) => fabric.util.transformPoint(new fabric.Point(x, y), inv));
      const clamp = (v) => Math.max(0, Math.min(1, v));
      const us = loc.map(p => clamp(p.x / w + 0.5)), vs = loc.map(p => clamp(p.y / h + 0.5));
      hit.linkInfo = {
        type: info.type, target: info.target, drawUnderline: !!info.drawUnderline,
        relRect: [Math.min(...us), Math.min(...vs), Math.max(...us), Math.max(...vs)]
      };
      hit.hoverCursor = 'pointer';
      // Item #17: Draw live rotated-aware hyperlink underline/outline on canvas so rotating an image rotates the link visually too!
      if (!fc._linkIndicatorRenderBound) {
        fc._linkIndicatorRenderBound = true;
        fc.on('after:render', () => {
          const ctx2 = fc.getContext();
          if (!ctx2) return;
          const vpt = fc.viewportTransform || [1, 0, 0, 1, 0, 0];
          const linked = fc.getObjects().filter(o => o && o.visible !== false && o.linkInfo && o.linkInfo.drawUnderline);
          if (!linked.length) return;
          ctx2.save();
          ctx2.transform(vpt[0], vpt[1], vpt[2], vpt[3], vpt[4], vpt[5]);
          ctx2.strokeStyle = '#0369a1';
          ctx2.lineWidth = 1.6;
          ctx2.setLineDash([4, 2]);
          linked.forEach(o => {
            const rr = Array.isArray(o.linkInfo.relRect) && o.linkInfo.relRect.length === 4 ? o.linkInfo.relRect : [0, 0, 1, 1];
            const ow = o.width || 0, oh = o.height || 0;
            const mtx = o.calcTransformMatrix();
            const corners = [[rr[0], rr[1]], [rr[2], rr[1]], [rr[2], rr[3]], [rr[0], rr[3]]].map(([u, v]) =>
              fabric.util.transformPoint(new fabric.Point((u - 0.5) * ow, (v - 0.5) * oh), mtx));
            ctx2.beginPath();
            ctx2.moveTo(corners[0].x, corners[0].y);
            ctx2.lineTo(corners[1].x, corners[1].y);
            ctx2.lineTo(corners[2].x, corners[2].y);
            ctx2.lineTo(corners[3].x, corners[3].y);
            ctx2.closePath();
            ctx2.stroke();
          });
          ctx2.restore();
        });
      }
      fc.requestRenderAll();
      if (typeof window.hasUnsavedChanges !== 'undefined') window.hasUnsavedChanges = true;
      return hit;
    } catch (e) {
      console.warn('attachLinkToObjectUnderRect', e);
      return null;
    }
  }

  // Follow a link stored on a Fabric object (Ctrl/Cmd+Click test).
  function followObjectLinkAt(e, wrap, pIdx) {
    const pm = window.engine && window.engine.pages && window.engine.pages[pIdx];
    const fc = pm && pm.fabricCanvas;
    if (!fc || typeof fabric === 'undefined') return false;
    const ptr = fc.getPointer(e);
    const pt = new fabric.Point(ptr.x, ptr.y);
    const objs = fc.getObjects().slice().reverse();
    const hit = objs.find(o => o && o.linkInfo && o.containsPoint(pt, null, true));
    if (!hit) return false;
    const li = hit.linkInfo;
    if (li.type === 'goto') {
      const idx = Math.max(0, Math.min(window.engine.pages.length - 1, (parseInt(li.target, 10) || 1) - 1));
      const tp = window.engine.pages[idx];
      if (tp && tp.pageElement) tp.pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
      toast(`Jumped to Page ${idx + 1}`, 'success', 1800);
    } else {
      if (window.PdfInputValidator && !window.PdfInputValidator.isSafeUrl(li.target)) {
        toast('Blocked unsafe hyperlink URL scheme.', 'error', 3200);
        return true;
      }
      window.open(li.target, '_blank', 'noopener,noreferrer');
      toast(`Opened link: ${li.target}`, 'info', 2000);
    }
    return true;
  }

  async function startAddLinkMode() {
    if (!requireDoc()) return;
    // Item #18: If an interactive table is currently open, commit it first so any table cell text can be hyperlinked!
    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable && typeof window.InteractiveTableOverlay.commitActiveTable === 'function') {
      try { await window.InteractiveTableOverlay.commitActiveTable(); } catch (_) {}
    }
    teardownLinkDrawMode();
    const pages = window.engine.pages || [];
    pages.forEach((pm, pIdx) => {
      if (!pm || !pm.pageElement) return;
      const ov = document.createElement('div');
      ov.className = 'cf-link-overlay';
      const box = document.createElement('div');
      box.className = 'cf-link-box';
      box.style.display = 'none';
      ov.appendChild(box);
      pm.pageElement.appendChild(ov);

      let sx = 0, sy = 0, down = false;
      ov.addEventListener('mousedown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const r = ov.getBoundingClientRect();
        sx = e.clientX - r.left;
        sy = e.clientY - r.top;
        down = true;
        box.style.display = 'block';
        box.style.left = `${sx}px`;
        box.style.top = `${sy}px`;
        box.style.width = '2px';
        box.style.height = '2px';
      });
      ov.addEventListener('mousemove', (e) => {
        if (!down) return;
        const r = ov.getBoundingClientRect();
        const cx = Math.max(0, Math.min(r.width, e.clientX - r.left));
        const cy = Math.max(0, Math.min(r.height, e.clientY - r.top));
        box.style.left = `${Math.min(sx, cx)}px`;
        box.style.top = `${Math.min(sy, cy)}px`;
        box.style.width = `${Math.max(4, Math.abs(cx - sx))}px`;
        box.style.height = `${Math.max(4, Math.abs(cy - sy))}px`;
      });
      ov.addEventListener('mouseup', (e) => {
        if (!down) return;
        down = false;
        const r = ov.getBoundingClientRect();
        const cx = Math.max(0, Math.min(r.width, e.clientX - r.left));
        const cy = Math.max(0, Math.min(r.height, e.clientY - r.top));
        const x0 = Math.min(sx, cx), y0 = Math.min(sy, cy);
        const x1 = Math.max(sx, cx), y1 = Math.max(sy, cy);
        if (x1 - x0 < 8 || y1 - y0 < 6) {
          toast('Drag a slightly larger rectangle for the clickable link area.', 'info', 2400);
          return;
        }
        const scaleX = (pm.width || 595) / Math.max(1, r.width);
        const scaleY = (pm.height || 842) / Math.max(1, r.height);
        pendingLinkRect = {
          pageIndex: pIdx,
          rect: [x0 * scaleX, y0 * scaleY, x1 * scaleX, y1 * scaleY]
        };
        teardownLinkDrawMode();
        if (activeContextMode === 'link') hideContextBar();
        const pgIn = document.getElementById('link-page-input');
        if (pgIn) pgIn.max = String(pages.length);
        openModal('modal-add-link');
      });
    });

    showContextBar(
      'link',
      'Add Link',
      'Click and drag a box over any text or image to attach a clickable URL or Page Jump.',
      'cfb-blue',
      [{ label: 'Cancel Link Tool', onClick: () => hideContextBar() }]
    );
  }

  function initLinksModal() {
    const typeSel = document.getElementById('link-type-select');
    const uriGrp = document.getElementById('link-uri-group');
    const gotoGrp = document.getElementById('link-goto-group');
    typeSel?.addEventListener('change', () => {
      const isGoto = typeSel.value === 'goto';
      if (uriGrp) uriGrp.style.display = isGoto ? 'none' : 'flex';
      if (gotoGrp) gotoGrp.style.display = isGoto ? 'flex' : 'none';
    });

    document.getElementById('btn-confirm-add-link')?.addEventListener('click', async () => {
      if (!requireDoc() || !pendingLinkRect) return;
      const linkType = typeSel?.value || 'uri';
      const target = linkType === 'goto'
        ? parseInt(document.getElementById('link-page-input')?.value || '1', 10)
        : (document.getElementById('link-uri-input')?.value || '').trim();
      if (!target) {
        toast('Please enter a link URL or target page number.', 'warning', 2500);
        return;
      }
      if (linkType !== 'goto' && window.PdfInputValidator && !window.PdfInputValidator.isSafeUrl(target)) {
        const uriEl = document.getElementById('link-uri-input');
        window.PdfInputValidator.markError(uriEl, 'Enter a valid http://, https://, or mailto: URL.');
        toast('Unsafe URL scheme blocked.', 'error', 3000);
        return;
      }
      try {
        // Attach the link to the object under the drawn box (image / text box / table / shape / emoji) so the
        // clickable area follows the object when it is moved, resized or rotated.
        const attachedObj = attachLinkToObjectUnderRect(pendingLinkRect, { type: linkType, target, drawUnderline: !!document.getElementById('link-draw-underline')?.checked });
        if (attachedObj) {
          const linkPageNo = (pendingLinkRect.pageIndex || 0) + 1;
          pendingLinkRect = null;
          closeModal('modal-add-link');
          toast('Link attached to the object - it follows the object when moved or rotated. Ctrl+Click to test.', 'success', 3600);
          try { auditAction('HYPERLINK_ADD', `Attached ${linkType === 'goto' ? 'page-jump' : 'URL'} link (${target}) to ${attachedObj.type || 'object'} on Page ${linkPageNo}`, linkPageNo - 1); } catch (_) {}
          return;
        }
        const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
        const data = await postJson('/api/links/add', {
          pdf_base64: base64,
          pageIndex: pendingLinkRect.pageIndex,
          rect: pendingLinkRect.rect,
          linkType,
          target,
          drawUnderline: !!document.getElementById('link-draw-underline')?.checked,
          password: getDocPassword()
        });
        await applyMutatedPdf(data.updatedPdfBase64, buffer, `Inserted ${linkType === 'goto' ? 'Page Jump' : 'Hyperlink'} on Page ${pendingLinkRect.pageIndex + 1}`);
        pendingLinkRect = null;
        closeModal('modal-add-link');
        toast('Clickable PDF hyperlink saved!', 'success', 3000);
      } catch (err) {
        toast(`Link error: ${err.message}`, 'error', 4000);
      }
    });
  }

  // ===========================================================================
  // FEATURE 9: ONE-CLICK FLATTEN PDF & PRIVACY METADATA SANITIZER
  // ===========================================================================
  async function openFlattenSanitizeModal() {
    if (!requireDoc()) return;
    openModal('modal-flatten-sanitize');
    const det = document.getElementById('sanitize-meta-details');
    if (det) det.textContent = 'Auditing document privacy metadata, forms, comments & hidden streams...';
    try {
      const { base64 } = await getCurrentPdfBase64AndBuffer();
      const info = await postJson('/api/inspect-metadata', { pdf_base64: base64, password: getDocPassword() });
      const setTxt = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = String(val); };
      setTxt('audit-meta-count', info.metadataFieldCount + (info.hasXmpMetadata ? '+XMP' : ''));
      setTxt('audit-annot-count', info.annotationCount);
      setTxt('audit-form-count', info.formFieldCount);
      setTxt('audit-attach-count', `${info.attachmentCount} / ${info.javascriptSignals}`);

      if (det) {
        const pairs = Object.entries(info.metadata || {});
        if (pairs.length === 0 && !info.hasXmpMetadata) {
          det.innerHTML = '<span style="color:#15803d;font-weight:600;">No exposed author/creator metadata detected.</span>';
        } else {
          det.innerHTML = pairs.map(([k, v]) => `<div><strong>${escapeHtml(k)}:</strong> ${escapeHtml(String(v).slice(0, 120))}</div>`).join('') +
            (info.hasXmpMetadata ? '<div><strong>XMP XML:</strong> Embedded XMP metadata stream present</div>' : '');
        }
      }
    } catch (err) {
      if (det) det.textContent = `Audit failed: ${err.message}`;
    }
  }

  function initFlattenSanitizeModal() {
    document.getElementById('btn-run-flatten-sanitize')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      toast('Flattening layers & sanitizing privacy metadata...', 'info', 3000);
      try {
        const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
        const opts = {
          flattenAnnotations: !!document.getElementById('san-flatten-annots')?.checked,
          flattenForms: !!document.getElementById('san-flatten-forms')?.checked,
          stripMetadata: !!document.getElementById('san-strip-meta')?.checked,
          stripAttachments: !!document.getElementById('san-strip-attach')?.checked,
          stripJavaScript: !!document.getElementById('san-strip-js')?.checked
        };
        const data = await postJson('/api/flatten-sanitize', {
          pdf_base64: base64,
          options: opts,
          password: getDocPassword()
        });
        clearAcroFormOverlays();
        if (activeContextMode === 'forms') hideContextBar();
        await applyMutatedPdf(data.updatedPdfBase64, buffer, 'Flattened PDF & Sanitized Privacy Metadata');
        closeModal('modal-flatten-sanitize');
        toast(`Sanitized cleanly! ${(data.summary || []).join(' • ')}`, 'success', 4200);
      } catch (err) {
        toast(`Sanitize error: ${err.message}`, 'error', 4200);
      }
    });
  }

  // ===========================================================================
  // FEATURE 10: FIND & REPLACE (Ctrl+F), PRO READING MODES & BATCH STUDIO
  // ===========================================================================
  let searchHits = []; // [{ pageIndex, el, spanEl, occurrenceOnPage }]
  let activeHitIdx = -1;

  let findSearchDebounce = null;
  let findSearchSeq = 0;

  function showUnOcrSearchNotice(unocrPages) {
    let banner = document.getElementById('fr-unocr-notice');
    if (!unocrPages || unocrPages.length === 0) {
      if (banner) banner.style.display = 'none';
      return;
    }
    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'fr-unocr-notice';
      banner.className = 'fr-unocr-notice';
      document.body.appendChild(banner);
    }
    const previewPages = unocrPages.slice(0, 6).join(', ') + (unocrPages.length > 6 ? '...' : '');
    banner.innerHTML = '';
    const txtSpan = document.createElement('span');
    txtSpan.textContent = `OCR has not run yet — image objects detected (Page ${previewPages}). Run Offline OCR to search text inside images too.`;
    const btnOcr = document.createElement('button');
    btnOcr.type = 'button';
    btnOcr.className = 'btn btn-primary cf-btn-sm';
    btnOcr.textContent = 'Run Offline OCR';
    btnOcr.addEventListener('click', () => {
      banner.style.display = 'none';
      const ocrRangeEl = document.getElementById('ocr-page-range');
      if (ocrRangeEl) {
        ocrRangeEl.value = (Array.isArray(unocrPages) && unocrPages.length > 0 && unocrPages.length <= 12)
          ? unocrPages.join(', ')
          : 'All';
      }
      if (typeof window.logServerAction === 'function') {
        window.logServerAction('FIND_OPEN_OCR', `Opened Offline OCR dialog from Find & Replace notice (Page ${previewPages})`, 'INFO', 'fr-unocr-notice');
      }
      openModal('modal-ocr');
    });
    const btnClose = document.createElement('button');
    btnClose.type = 'button';
    btnClose.className = 'btn cf-btn-sm';
    btnClose.textContent = 'Dismiss';
    btnClose.addEventListener('click', () => { banner.style.display = 'none'; });
    banner.appendChild(txtSpan);
    banner.appendChild(btnOcr);
    banner.appendChild(btnClose);
    banner.style.display = 'flex';
  }

  function clearSearchHighlights() {
    document.querySelectorAll('.cf-search-hit').forEach(el => el.remove());
    searchHits = [];
    activeHitIdx = -1;
    const cnt = document.getElementById('fr-counter');
    if (cnt) cnt.textContent = '0 / 0';
    const banner = document.getElementById('fr-unocr-notice');
    if (banner) banner.style.display = 'none';
  }

  function appendSearchHitOverlay(pm, pIdx, bboxPdf, pageW, pageH, occOnPage) {
    if (!pm || !pm.pageElement) return null;
    const pdfCanvas = pm.pageElement.querySelector('.pdf-canvas-layer');
    const dispW = (pdfCanvas && pdfCanvas.clientWidth > 10) ? pdfCanvas.clientWidth : (pm.pageElement.clientWidth || pageW);
    const dispH = (pdfCanvas && pdfCanvas.clientHeight > 10) ? pdfCanvas.clientHeight : (pm.pageElement.clientHeight || pageH);
    const sx = dispW / Math.max(1, pageW || pm.width || 595.28);
    const sy = dispH / Math.max(1, pageH || pm.height || 841.89);
    const hl = document.createElement('div');
    hl.className = 'cf-search-hit';
    hl.style.left = `${bboxPdf[0] * sx}px`;
    hl.style.top = `${bboxPdf[1] * sy}px`;
    hl.style.width = `${Math.max(4, (bboxPdf[2] - bboxPdf[0]) * sx)}px`;
    hl.style.height = `${Math.max(4, (bboxPdf[3] - bboxPdf[1]) * sy)}px`;
    pm.pageElement.appendChild(hl);
    const item = { pageIndex: pIdx, el: hl, bboxPdf, pageW, pageH, occurrenceOnPage: occOnPage };
    searchHits.push(item);
    return item;
  }

  function runDocumentFind() {
    if (findSearchDebounce) clearTimeout(findSearchDebounce);
    findSearchDebounce = setTimeout(() => { _runDocumentFindAsync(); }, 180);
  }

  async function _runDocumentFindAsync() {
    clearSearchHighlights();
    const q = (document.getElementById('fr-find-input')?.value || '').trim();
    if (!q || !hasOpenDoc()) return;
    const mySeq = ++findSearchSeq;
    const matchCase = !!document.getElementById('fr-match-case')?.checked;
    const needle = matchCase ? q : q.toLowerCase();

    // 1. Full-document server PyMuPDF search (finds text in dark cards/boxes, Form XObjects, tables, OCR layers & evicted pages!)
    let serverMatched = false;
    try {
      const { base64 } = await getCurrentPdfBase64AndBuffer();
      if (mySeq !== findSearchSeq) return;
      const data = await postJson('/api/search-pdf', {
        pdf_base64: base64,
        findText: q,
        matchCase,
        password: getDocPassword()
      });
      if (mySeq !== findSearchSeq) return;
      if (data && data.success) {
        serverMatched = true;
        (data.hits || []).forEach(h => {
          const pm = window.engine.pages[h.pageIndex];
          if (pm && pm.pageElement) {
            appendSearchHitOverlay(pm, h.pageIndex, h.bbox, h.pageWidth, h.pageHeight, h.occurrenceOnPage);
          }
        });
        if (Array.isArray(data.unOcrImagePages) && data.unOcrImagePages.length > 0) {
          showUnOcrSearchNotice(data.unOcrImagePages);
        }
      }
    } catch (_) {
      serverMatched = false;
    }

    // 2. Also index any live Fabric text objects added in the current session (and fallback to DOM textLayer if server unreachable)
    (window.engine.pages || []).forEach((pm, pIdx) => {
      if (!pm || !pm.pageElement) return;
      const pageRect = pm.pageElement.getBoundingClientRect();
      if (pm.fabricCanvas) {
        pm.fabricCanvas.getObjects().forEach(o => {
          if (!o || !o.visible || !o.text) return;
          const hay = matchCase ? String(o.text) : String(o.text).toLowerCase();
          if (hay.includes(needle)) {
            const b = o.getBoundingRect(true, true);
            appendSearchHitOverlay(pm, pIdx, [b.left, b.top, b.left + b.width, b.top + b.height], pm.width, pm.height, searchHits.length);
          }
        });
      }
      if (!serverMatched) {
        const textLayer = pm.pageElement.querySelector('.textLayer');
        if (!textLayer) return;
        let occOnPage = 0;
        textLayer.querySelectorAll('span').forEach(span => {
          const raw = span.textContent || '';
          const hay = matchCase ? raw : raw.toLowerCase();
          if (!hay || !hay.includes(needle)) return;
          let pos = hay.indexOf(needle);
          while (pos !== -1) {
            let rect = null;
            try {
              const node = span.firstChild;
              if (node && node.nodeType === 3) {
                const range = document.createRange();
                range.setStart(node, pos);
                range.setEnd(node, Math.min(raw.length, pos + q.length));
                rect = range.getBoundingClientRect();
              }
            } catch (_) {}
            if (!rect || rect.width < 2) rect = span.getBoundingClientRect();
            if (rect && rect.width > 1 && rect.height > 1) {
              const hl = document.createElement('div');
              hl.className = 'cf-search-hit';
              hl.style.left = `${rect.left - pageRect.left}px`;
              hl.style.top = `${rect.top - pageRect.top}px`;
              hl.style.width = `${rect.width}px`;
              hl.style.height = `${rect.height}px`;
              pm.pageElement.appendChild(hl);
              searchHits.push({ pageIndex: pIdx, el: hl, occurrenceOnPage: occOnPage });
              occOnPage++;
            }
            pos = hay.indexOf(needle, pos + needle.length);
          }
        });
      }
    });

    if (searchHits.length > 0) {
      focusSearchHit(0);
    } else {
      const cnt = document.getElementById('fr-counter');
      if (cnt) cnt.textContent = '0 / 0';
    }
  }

  function focusSearchHit(idx) {
    if (!searchHits.length) return;
    activeHitIdx = ((idx % searchHits.length) + searchHits.length) % searchHits.length;
    searchHits.forEach((h, i) => h.el.classList.toggle('active', i === activeHitIdx));
    const hit = searchHits[activeHitIdx];
    hit.el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    const cnt = document.getElementById('fr-counter');
    if (cnt) cnt.textContent = `${activeHitIdx + 1} / ${searchHits.length}`;
  }

  function openFindReplaceBar(focusReplace = false) {
    if (!requireDoc()) return;
    const bar = document.getElementById('find-replace-bar');
    const inp = document.getElementById('fr-find-input');
    const rep = document.getElementById('fr-replace-input');
    if (bar) bar.style.display = 'flex';
    if (focusReplace && rep) {
      rep.focus();
      rep.select();
    } else if (inp) {
      inp.focus();
      inp.select();
    }
    if (inp && inp.value.trim()) runDocumentFind();
  }

  function closeFindReplaceBar() {
    const bar = document.getElementById('find-replace-bar');
    if (bar) bar.style.display = 'none';
    clearSearchHighlights();
  }

  async function runNativeSearchReplace(replaceAll = false) {
    if (!requireDoc()) return;
    const findText = document.getElementById('fr-find-input')?.value || '';
    const replaceText = document.getElementById('fr-replace-input')?.value || '';
    const matchCase = !!document.getElementById('fr-match-case')?.checked;
    if (!findText) {
      toast('Enter text to find first.', 'warning', 2200);
      return;
    }
    try {
      const { buffer, base64 } = await getCurrentPdfBase64AndBuffer();
      const payload = {
        pdf_base64: base64,
        findText,
        replaceText,
        matchCase,
        password: getDocPassword()
      };
      if (!replaceAll && activeHitIdx >= 0 && searchHits[activeHitIdx]) {
        payload.targetPage = searchHits[activeHitIdx].pageIndex;
        payload.targetOccurrence = searchHits[activeHitIdx].occurrenceOnPage;
      }
      const data = await postJson('/api/search-replace-pdf', payload);
      if (data.replacementsCount > 0) {
        await applyMutatedPdf(data.updatedPdfBase64, buffer, `Replaced "${findText}" -> "${replaceText}" (${data.replacementsCount}x)`);
        toast(`Replaced ${data.replacementsCount} match(es)!`, 'success', 2800);
        setTimeout(() => runDocumentFind(), 120);
      } else {
        toast(`No native PDF matches found for "${findText}".`, 'info', 2600);
      }
    } catch (err) {
      toast(`Replace error: ${err.message}`, 'error', 4000);
    }
  }

  function initFindReplaceAndViewModes() {
    document.getElementById('btn-quick-find')?.addEventListener('click', openFindReplaceBar);
    document.getElementById('btn-menu-find-replace')?.addEventListener('click', openFindReplaceBar);
    document.getElementById('fr-close-btn')?.addEventListener('click', closeFindReplaceBar);
    document.getElementById('fr-find-input')?.addEventListener('input', runDocumentFind);
    document.getElementById('fr-match-case')?.addEventListener('change', runDocumentFind);
    document.getElementById('fr-prev-btn')?.addEventListener('click', () => focusSearchHit(activeHitIdx - 1));
    document.getElementById('fr-next-btn')?.addEventListener('click', () => focusSearchHit(activeHitIdx + 1));
    document.getElementById('fr-find-input')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        focusSearchHit(e.shiftKey ? activeHitIdx - 1 : activeHitIdx + 1);
      } else if (e.key === 'Escape') {
        closeFindReplaceBar();
      }
    });
    document.getElementById('fr-replace-one-btn')?.addEventListener('click', () => runNativeSearchReplace(false));
    document.getElementById('fr-replace-all-btn')?.addEventListener('click', () => runNativeSearchReplace(true));

    // Escape dismisses Find bar & active context bar (Ctrl+F / Ctrl+H handled in consolidated shortcut block below)
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        const bar = document.getElementById('find-replace-bar');
        if (bar && bar.style.display !== 'none') closeFindReplaceBar();
        if (activeContextMode === 'crop' || activeContextMode === 'link') hideContextBar();
      }
    });

    // Pro Reading Modes (View dropdown)
    const btnSingle = document.getElementById('btn-view-single');
    const btnTwo = document.getElementById('btn-view-two-page');
    const btnComfort = document.getElementById('btn-view-comfort');

    // Fit BOTH pages of the book spread inside the available viewport (never clipped on the left/right).
    let preSpreadZoomPct = null;
    const fitSpreadZoom = () => {
      try {
        const vp = document.getElementById('viewport');
        const pm = window.engine && window.engine.pages && window.engine.pages[0];
        if (!vp || !pm || typeof window._setZoomLevel !== 'function') return;
        const sidePad = window.innerWidth < 768 ? 16 : 56;
        const gap = 20;
        const availW = Math.max(240, vp.clientWidth - sidePad - gap);
        const pageW = pm.width || 595.28;
        const z = Math.max(0.25, Math.min(2.0, Math.floor((availW / (2 * pageW)) * 100) / 100));
        window._setZoomLevel(z);
        vp.scrollLeft = 0;
      } catch (e) { console.warn('fitSpreadZoom', e); }
    };
    window.addEventListener('resize', () => {
      if (document.body.classList.contains('view-two-page')) {
        clearTimeout(window.__spreadFitT);
        window.__spreadFitT = setTimeout(fitSpreadZoom, 180);
      }
    });

    btnSingle?.addEventListener('click', () => {
      const wasSpread = document.body.classList.contains('view-two-page');
      document.body.classList.remove('view-two-page');
      if (wasSpread && preSpreadZoomPct && typeof window._setZoomLevel === 'function') {
        window._setZoomLevel(preSpreadZoomPct / 100);
        preSpreadZoomPct = null;
      }
      btnSingle.classList.add('active');
      btnTwo?.classList.remove('active');
      auditAction('VIEW_MODE_CHANGE', 'Switched layout to Single Page Scroll', 0);
      toast('Switched to Single Page Scroll view', 'info', 1800);
    });
    btnTwo?.addEventListener('click', () => {
      if (!hasOpenDoc()) { toast('Open a PDF first', 'warning', 2000); return; }
      if (!document.body.classList.contains('view-two-page')) {
        const zi = document.getElementById('zoom-input');
        const pct = zi ? parseFloat(String(zi.value).replace('%', '')) : NaN;
        preSpreadZoomPct = isFinite(pct) && pct > 0 ? pct : 100;
      }
      document.body.classList.add('view-two-page');
      setTimeout(fitSpreadZoom, 60);
      btnTwo.classList.add('active');
      btnSingle?.classList.remove('active');
      auditAction('VIEW_MODE_CHANGE', 'Switched layout to Two-Page Book Spread', 0);
      toast('Switched to Two-Page Book Spread view', 'info', 1800);
    });
    btnComfort?.addEventListener('click', () => {
      const on = document.body.classList.toggle('view-comfort-mode');
      btnComfort.classList.toggle('active', on);
      auditAction('VIEW_MODE_CHANGE', on ? 'Enabled Eye-Comfort Dark Reading mode' : 'Restored Standard Light Reading mode', 0);
      toast(on ? 'Eye-Comfort Dark Reading mode enabled' : 'Standard Light Reading mode restored', 'info', 1800);
    });
  }

  function initBatchStudioModal() {
    const fileIn = document.getElementById('batch-files-input');
    const sumEl = document.getElementById('batch-files-summary');
    const opSel = document.getElementById('batch-operation');
    const extraWrap = document.getElementById('batch-extra-wrap');
    const extraLbl = document.getElementById('batch-extra-label');
    const extraIn = document.getElementById('batch-extra-input');

    opSel?.addEventListener('change', () => {
      const op = opSel.value;
      if (op === 'compress') {
        if (extraWrap) extraWrap.style.display = 'flex';
        if (extraLbl) extraLbl.textContent = 'Compression Quality';
        if (extraIn) extraIn.value = 'medium';
      } else if (op === 'watermark') {
        if (extraWrap) extraWrap.style.display = 'flex';
        if (extraLbl) extraLbl.textContent = 'Watermark Text';
        if (extraIn) extraIn.value = 'CONFIDENTIAL';
      } else if (op === 'headers') {
        if (extraWrap) extraWrap.style.display = 'flex';
        if (extraLbl) extraLbl.textContent = 'Footer Pattern';
        if (extraIn) extraIn.value = 'Page {page} of {total}';
      } else {
        if (extraWrap) extraWrap.style.display = 'none';
      }
    });

    fileIn?.addEventListener('change', () => {
      const files = Array.from(fileIn.files || []);
      if (sumEl) {
        sumEl.innerHTML = files.map((f, i) => `<div>${i + 1}. ${escapeHtml(f.name)} (${(f.size / 1024).toFixed(1)} KB)</div>`).join('');
      }
    });

    document.getElementById('btn-run-batch-studio')?.addEventListener('click', async () => {
      const files = Array.from(fileIn?.files || []);
      if (!files.length) {
        toast('Select one or more PDF files first.', 'warning', 2600);
        return;
      }
      const btn = document.getElementById('btn-run-batch-studio');
      if (btn) { btn.disabled = true; btn.textContent = 'Processing Batch...'; }
      toast(`Running batch operation across ${files.length} PDF(s)...`, 'info', 4000);
      try {
        const payloadFiles = await Promise.all(files.map(async f => ({
          filename: f.name,
          pdfBase64: arrayBufferToBase64(await f.arrayBuffer())
        })));
        const op = opSel?.value || 'compress';
        const val = extraIn?.value || '';
        const options = op === 'watermark'
          ? { text: val || 'CONFIDENTIAL' }
          : (op === 'headers' ? { bottomCenter: val || 'Page {page} of {total}' }
            : (op === 'compress' ? { quality: val || 'medium' } : { stripMetadata: true, flattenAnnotations: true, flattenForms: true }));

        const data = await postJson('/api/batch-process', { files: payloadFiles, operation: op, options });
        const box = document.getElementById('batch-results-box');
        if (box) {
          box.innerHTML = (data.results || []).map(r =>
            `<div><strong>${escapeHtml(r.filename)}</strong>: <span style="color:${r.success ? '#15803d' : '#dc2626'}">${escapeHtml(r.message)}</span></div>`
          ).join('');
          box.style.display = 'flex';
        }
        downloadBase64File(data.zipBase64, data.zipFilename, 'application/zip');
        toast(`Batch complete! Downloaded ${data.zipFilename}`, 'success', 4000);
      } catch (err) {
        toast(`Batch error: ${err.message}`, 'error', 4400);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Process All & Download ZIP'; }
      }
    });
  }

  // ===========================================================================
  // FEATURE 11: ENHANCE QUALITY SUITE (ERRORS, FONT SMOOTHING, IMAGES, UNIFORMITY)
  // ===========================================================================
  let enhancePassCount = 0;

  function _resolveDocFontStackForUniformity(rawFont, cleanFont) {
    const targetLow = String(cleanFont || rawFont || 'Helvetica').toLowerCase().trim();
    const docGroup = document.getElementById('optgroup-document-fonts');
    if (docGroup) {
      const opts = Array.from(docGroup.querySelectorAll('option'));
      const hit = opts.find(o => {
        const ov = (o.value || '').toLowerCase();
        const ot = (o.textContent || '').toLowerCase();
        return targetLow && (ov.includes(targetLow) || ot.includes(targetLow));
      });
      if (hit) return hit.value;
    }
    const sel = document.getElementById('tool-font-family');
    if (sel) {
      const hit = Array.from(sel.options).find(o =>
        targetLow && ((o.value || '').toLowerCase().includes(targetLow) || (o.textContent || '').toLowerCase().includes(targetLow))
      );
      if (hit) return hit.value;
    }
    if (targetLow.includes('times') || targetLow.includes('serif') || targetLow.includes('georgia') || targetLow.includes('cambria')) {
      return `'${cleanFont || 'Times New Roman'}', 'Times New Roman', Times, serif`;
    }
    if (targetLow.includes('courier') || targetLow.includes('mono') || targetLow.includes('consolas')) {
      return `'${cleanFont || 'Courier New'}', 'Courier New', Courier, monospace`;
    }
    return cleanFont ? `'${cleanFont}', Helvetica, Arial, sans-serif` : 'Helvetica, Arial, sans-serif';
  }

  function _captureUniformityObjectSnapshot(obj, pageIndex) {
    if (!obj) return null;
    if (obj.type === 'textbox' || obj.type === 'i-text' || obj.type === 'text') {
      return {
        kind: 'text',
        pageIndex,
        obj,
        fontFamily: obj.fontFamily,
        fontSize: obj.fontSize,
        fontWeight: obj.fontWeight,
        fontStyle: obj.fontStyle,
        fill: obj.fill,
        charSpacing: obj.charSpacing || 0,
        lineHeight: obj.lineHeight || 1.16,
        styles: JSON.parse(JSON.stringify(obj.styles || {}))
      };
    }
    if (obj.type === 'rect') {
      return {
        kind: 'rect',
        pageIndex,
        obj,
        stroke: obj.stroke,
        strokeWidth: obj.strokeWidth,
        rx: obj.rx || 0,
        ry: obj.ry || 0
      };
    }
    if (obj.type === 'image') {
      let src = null;
      try { src = typeof obj.getSrc === 'function' ? obj.getSrc() : (obj._element && obj._element.src); } catch (_) {}
      return { kind: 'image', pageIndex, obj, src };
    }
    return null;
  }

  async function restoreUniformitySnapshots(snaps) {
    if (!Array.isArray(snaps) || snaps.length === 0) return;
    const touchedCanvases = new Set();
    for (const sn of snaps) {
      if (!sn || !sn.obj) continue;
      const obj = sn.obj;
      const fc = obj.canvas || (window.engine && window.engine.pages && window.engine.pages[sn.pageIndex] && window.engine.pages[sn.pageIndex].fabricCanvas);
      if (sn.kind === 'text') {
        obj.set({
          fontFamily: sn.fontFamily,
          fontSize: sn.fontSize,
          fontWeight: sn.fontWeight,
          fontStyle: sn.fontStyle,
          fill: sn.fill,
          charSpacing: sn.charSpacing || 0,
          lineHeight: sn.lineHeight || 1.16
        });
        obj.styles = JSON.parse(JSON.stringify(sn.styles || {}));
        obj.dirty = true;
        if (typeof obj.initDimensions === 'function') obj.initDimensions();
        obj.setCoords();
        if (fc) touchedCanvases.add(fc);
      } else if (sn.kind === 'rect') {
        obj.set({ stroke: sn.stroke, strokeWidth: sn.strokeWidth, rx: sn.rx || 0, ry: sn.ry || 0 });
        obj.dirty = true;
        obj.setCoords();
        if (fc) touchedCanvases.add(fc);
      } else if (sn.kind === 'image' && sn.src && typeof obj.setSrc === 'function') {
        await new Promise((resolve) => {
          obj.setSrc(sn.src, () => {
            obj.dirty = true;
            obj.setCoords();
            if (fc) touchedCanvases.add(fc);
            resolve();
          });
        });
      }
    }
    touchedCanvases.forEach(fc => { try { fc.renderAll(); } catch (_) {} });
  }

  async function _harmonizeInsertedImageToPageTone(imgObj, pageBgRgb) {
    const el = imgObj && imgObj._element;
    if (!el || !el.width || !el.height || typeof imgObj.setSrc !== 'function') return false;
    try {
      const c = document.createElement('canvas');
      c.width = el.naturalWidth || el.width;
      c.height = el.naturalHeight || el.height;
      const ctx = c.getContext('2d', { willReadFrequently: true });
      if (!ctx) return false;
      ctx.drawImage(el, 0, 0, c.width, c.height);
      const idata = ctx.getImageData(0, 0, c.width, c.height);
      const d = idata.data;
      const [tr, tg, tb] = Array.isArray(pageBgRgb) && pageBgRgb.length === 3 ? pageBgRgb : [255, 255, 255];
      // Gently white-balance near-white background pixels toward page tone + subtle contrast lift
      for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] < 20) continue;
        const luma = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
        if (luma >= 218) {
          d[i] = Math.round(d[i] * 0.35 + tr * 0.65);
          d[i + 1] = Math.round(d[i + 1] * 0.35 + tg * 0.65);
          d[i + 2] = Math.round(d[i + 2] * 0.35 + tb * 0.65);
        } else {
          // Mild contrast clarity boost on midtones/darks
          d[i] = Math.max(0, Math.min(255, Math.round((d[i] - 128) * 1.07 + 128)));
          d[i + 1] = Math.max(0, Math.min(255, Math.round((d[i + 1] - 128) * 1.07 + 128)));
          d[i + 2] = Math.max(0, Math.min(255, Math.round((d[i + 2] - 128) * 1.07 + 128)));
        }
      }
      ctx.putImageData(idata, 0, 0);
      const dataUrl = c.toDataURL('image/png');
      await new Promise((resolve) => {
        imgObj.setSrc(dataUrl, () => {
          imgObj.dirty = true;
          imgObj.setCoords();
          resolve();
        });
      });
      return true;
    } catch (_) {
      return false;
    }
  }

  async function applyDocumentUniformityToOverlays(profile) {
    const pages = (window.engine && Array.isArray(window.engine.pages)) ? window.engine.pages : [];
    const domFontStack = _resolveDocFontStackForUniformity(profile.rawPdfFont, profile.cleanFont);
    const domSize = Math.max(6, Math.min(48, Number(profile.fontSize) || 11));
    const domColor = profile.color || '#111827';
    const domWeight = profile.isBold ? 'bold' : 'normal';
    const domStyle = profile.isItalic ? 'italic' : 'normal';
    const domLH = Math.max(1.05, Math.min(1.8, Number(profile.lineHeight) || 1.18));
    const domStrokeW = Math.max(0.75, Math.min(3.5, Number(profile.strokeWidth) || 1.25));
    const domStrokeCol = profile.strokeColor || '#334155';

    // 1. Sync top ribbon default controls so future inserted text/shapes immediately match the document!
    const fontSel = document.getElementById('tool-font-family');
    if (fontSel) {
      const existing = Array.from(fontSel.options).find(o => o.value === domFontStack);
      if (existing) {
        fontSel.value = existing.value;
      } else {
        const opt = document.createElement('option');
        opt.value = domFontStack;
        opt.textContent = `${profile.cleanFont || 'Document Font'} (Uniform)`;
        const dg = document.getElementById('optgroup-document-fonts');
        if (dg) dg.appendChild(opt);
        else fontSel.appendChild(opt);
        fontSel.value = domFontStack;
      }
      fontSel.dispatchEvent(new Event('change', { bubbles: true }));
    }
    const sizeIn = document.getElementById('tool-font-size');
    if (sizeIn) {
      sizeIn.value = String(Math.round(domSize));
      sizeIn.dispatchEvent(new Event('change', { bubbles: true }));
    }

    // 2. Harmonize existing user-inserted overlay TextBoxes, Rectangles & Images (recording atomic Undo snapshots!)
    const prevSnapshots = [];
    const newSnapshots = [];
    let textCount = 0;
    let rectCount = 0;
    let imgCount = 0;
    const failures = [];

    for (let pIdx = 0; pIdx < pages.length; pIdx++) {
      const pm = pages[pIdx];
      const fc = pm && pm.fabricCanvas;
      if (!fc) continue;
      let pageChanged = false;
      const objs = fc.getObjects();

      for (const obj of objs) {
        if (!obj || obj.isWatermark || obj.isPdfImageSelection || obj.isSelectionBox || obj._isTemp) continue;
        if (obj.isHighlightObject || obj.isRedactionObject || obj.isPdfAnnotation || obj.isCommentMarkup) continue;
        if (obj.isCalloutBox || obj.isCalloutFrame || obj.isCalloutShaft || obj.isCalloutHead || obj.isCalloutAnchor) continue;
        if (obj.isEditableStamp || obj.isVectorSignature || obj.isVectorFormMark || obj.isFormDot || obj.isFormDateMark) continue;

        // Harmonize inserted TextBoxes
        if (obj.type === 'textbox' || obj.type === 'i-text' || obj.type === 'text') {
          try {
            const prev = _captureUniformityObjectSnapshot(obj, pIdx);
            if (prev) prevSnapshots.push(prev);
            const curSz = (obj.fontSize || 14) * (obj.scaleY || 1);
            const targetSz = curSz > 24 ? Math.round(curSz) : Math.round((domSize / (obj.scaleY || 1)) * 2) / 2;
            obj.set({
              fontFamily: domFontStack,
              fontSize: Math.max(6, targetSz),
              fontWeight: curSz > 24 ? (obj.fontWeight || 'bold') : domWeight,
              fontStyle: domStyle,
              fill: domColor,
              lineHeight: domLH
            });
            if (obj.styles && typeof obj.styles === 'object') {
              Object.keys(obj.styles).forEach(lk => {
                const lObj = obj.styles[lk];
                if (!lObj) return;
                Object.keys(lObj).forEach(ck => {
                  const st = lObj[ck];
                  if (!st) return;
                  delete st.fontFamily;
                  delete st.fontSize;
                  if (!st.isRedactionObject) delete st.fill;
                });
              });
            }
            obj.dirty = true;
            if (typeof obj.initDimensions === 'function') obj.initDimensions();
            obj.setCoords();
            const next = _captureUniformityObjectSnapshot(obj, pIdx);
            if (next) newSnapshots.push(next);
            textCount++;
            pageChanged = true;
          } catch (exT) {
            failures.push(`Text box on Page ${pIdx + 1}: ${exT.message}`);
          }
        }
        // Harmonize inserted Rectangles / Shapes
        else if (obj.type === 'rect') {
          try {
            const prev = _captureUniformityObjectSnapshot(obj, pIdx);
            if (prev) prevSnapshots.push(prev);
            obj.set({
              stroke: domStrokeCol,
              strokeWidth: domStrokeW
            });
            obj.dirty = true;
            obj.setCoords();
            const next = _captureUniformityObjectSnapshot(obj, pIdx);
            if (next) newSnapshots.push(next);
            rectCount++;
            pageChanged = true;
          } catch (exR) {
            failures.push(`Shape on Page ${pIdx + 1}: ${exR.message}`);
          }
        }
        // Harmonize user-inserted Images (exclude promoted native PDF images)
        else if (obj.type === 'image' && !obj.isPromotedPdfImage) {
          try {
            const prev = _captureUniformityObjectSnapshot(obj, pIdx);
            const okImg = await _harmonizeInsertedImageToPageTone(obj, profile.pageBgRgb);
            if (okImg) {
              if (prev) prevSnapshots.push(prev);
              const next = _captureUniformityObjectSnapshot(obj, pIdx);
              if (next) newSnapshots.push(next);
              imgCount++;
              pageChanged = true;
            }
          } catch (exI) {
            failures.push(`Inserted image on Page ${pIdx + 1}: ${exI.message}`);
          }
        }
      }
      if (pageChanged) fc.renderAll();
    }

    const totalHarmonized = textCount + rectCount + imgCount;
    const summary = totalHarmonized > 0
      ? `Matched document style (${profile.cleanFont} ${domSize}pt ${domColor}, stroke ${domStrokeW}pt) across ${textCount} text box(es), ${rectCount} shape(s), ${imgCount} inserted image(s) & synced editor defaults.`
      : `Profiled document style (${profile.cleanFont} ${domSize}pt ${domColor}, stroke ${domStrokeW}pt) and synced editor defaults for new text/shapes.`;

    return {
      status: failures.length === 0 ? 'success' : 'partial',
      percent: failures.length === 0 ? 100 : Math.max(50, Math.round(100 * totalHarmonized / Math.max(1, totalHarmonized + failures.length))),
      textCount,
      rectCount,
      imgCount,
      failures,
      summary,
      prevSnapshots,
      newSnapshots
    };
  }

  function initEnhanceQualityModal() {
    const openBtn = document.getElementById('btn-enhance-quality');
    const runBtn = document.getElementById('btn-run-enhance-quality');
    const undoBtn = document.getElementById('btn-eq-undo-last');
    const progWrap = document.getElementById('eq-progress-wrap');
    const progLabel = document.getElementById('eq-progress-label');
    const progPct = document.getElementById('eq-progress-pct');
    const progFill = document.getElementById('eq-progress-fill');
    const reportBox = document.getElementById('eq-report-box');
    const reportTitle = document.getElementById('eq-report-title');
    const overallPill = document.getElementById('eq-overall-pill');
    const reportRows = document.getElementById('eq-report-rows');
    const passBadge = document.getElementById('eq-pass-badge');

    const setProgress = (pct, label) => {
      if (progWrap) progWrap.style.display = 'flex';
      const clamped = Math.max(0, Math.min(100, Math.round(pct)));
      if (progFill) progFill.style.width = `${clamped}%`;
      if (progPct) progPct.textContent = `${clamped}%`;
      if (progLabel && label) progLabel.textContent = label;
    };

    const appendReportRow = (title, status, pct, summary, failures = []) => {
      if (!reportRows) return;
      if (reportBox) reportBox.style.display = 'flex';
      const row = document.createElement('div');
      row.className = `eq-report-row ${status === 'failed' ? 'failed' : (status === 'partial' ? 'partial' : '')}`;
      const badgeTxt = status === 'failed' ? 'Failed' : (status === 'partial' ? 'Partial' : 'Success');
      const failHtml = (Array.isArray(failures) && failures.length > 0)
        ? `<div class="eq-row-fail">Issues: ${escapeHtml(failures.slice(0, 3).join(' • '))}</div>`
        : '';
      row.innerHTML = `
        <div class="eq-row-head">
          <span>${escapeHtml(title)}</span>
          <span class="eq-row-pct">${badgeTxt} &bull; ${Math.round(pct)}%</span>
        </div>
        <div class="eq-row-summary">${escapeHtml(summary)}</div>
        ${failHtml}
      `;
      reportRows.appendChild(row);
    };

    const eqPageScopeSel = document.getElementById('eq-page-scope');
    const eqPageRangeInp = document.getElementById('eq-page-range');
    eqPageScopeSel?.addEventListener('change', () => {
      if (eqPageRangeInp) eqPageRangeInp.style.display = eqPageScopeSel.value === 'custom' ? 'inline-block' : 'none';
    });

    openBtn?.addEventListener('click', () => {
      if (!requireDoc()) return;
      if (eqPageScopeSel && eqPageRangeInp) {
        eqPageRangeInp.style.display = eqPageScopeSel.value === 'custom' ? 'inline-block' : 'none';
      }
      openModal('modal-enhance-quality');
    });

    undoBtn?.addEventListener('click', async () => {
      if (typeof window.undo === 'function' && !undoBtn.disabled) {
        undoBtn.disabled = true;
        const origTxt = undoBtn.textContent;
        undoBtn.textContent = 'Undoing...';
        try {
          await window.undo();
          enhancePassCount = Math.max(0, enhancePassCount - 1);
          if (passBadge) {
            if (enhancePassCount > 0) {
              passBadge.textContent = `Pass #${enhancePassCount}`;
              passBadge.style.display = 'inline-flex';
            } else {
              passBadge.style.display = 'none';
            }
          }
          toast('Reverted last Enhancement pass cleanly!', 'info', 2600);
          if (enhancePassCount === 0) undoBtn.style.display = 'none';
        } finally {
          undoBtn.disabled = false;
          undoBtn.textContent = origTxt || 'Undo Last Pass';
        }
      }
    });

    runBtn?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      const doErrors = Boolean(document.getElementById('eq-chk-errors')?.checked);
      const doFonts = Boolean(document.getElementById('eq-chk-fonts')?.checked);
      const doImages = Boolean(document.getElementById('eq-chk-images')?.checked);
      const doUniformity = Boolean(document.getElementById('eq-chk-uniformity')?.checked);

      const selectedStages = [];
      if (doErrors) selectedStages.push({ id: 'review_errors', label: 'a. Review Document for Errors & Repair' });
      if (doFonts) selectedStages.push({ id: 'smoothen_fonts', label: 'b. Smoothen Fonts & Sharpen Text' });
      if (doImages) selectedStages.push({ id: 'enhance_images', label: 'c. Image Enhancements' });
      if (doUniformity) {
        selectedStages.push({ id: 'uniformity_profile', label: 'd. Document Uniformity' });
        const moveTbl = Boolean(document.getElementById('eq-sub-move-tables')?.checked);
        const moveImg = Boolean(document.getElementById('eq-sub-move-images')?.checked);
        const fixSpc = Boolean(document.getElementById('eq-sub-fix-spacing')?.checked);
        if (moveTbl || moveImg || fixSpc) {
          selectedStages.push({ id: 'uniformity_layout', label: 'd2. Uniformity Layout & Spacing' });
        }
      }

      if (selectedStages.length === 0) {
        toast('Select at least one enhancement option first.', 'warning', 2600);
        return;
      }

      const strength = document.querySelector('input[name="eq-strength"]:checked')?.value || 'balanced';
      const scopeVal = eqPageScopeSel ? eqPageScopeSel.value : 'all';
      const eqPageRange = scopeVal === 'custom' ? ((eqPageRangeInp?.value || '').trim() || 'all') : scopeVal;
      const activeCurIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
      const options = {
        strength,
        pageRange: eqPageRange,
        currentPageIndex: activeCurIdx,
        addOcrLayer: Boolean(document.getElementById('eq-sub-ocr-layer')?.checked),
        bgCleanup: Boolean(document.getElementById('eq-sub-bg-cleanup')?.checked),
        upscaleDenoise: Boolean(document.getElementById('eq-sub-upscale-denoise')?.checked),
        deskewCrop: Boolean(document.getElementById('eq-sub-deskew-crop')?.checked),
        tableAlign: document.getElementById('eq-sub-move-tables')?.checked ? (document.getElementById('eq-sub-table-align')?.value || 'center') : '',
        imageAlign: document.getElementById('eq-sub-move-images')?.checked ? (document.getElementById('eq-sub-image-align')?.value || 'center') : '',
        fixTextSpacing: Boolean(document.getElementById('eq-sub-fix-spacing')?.checked),
        language: document.getElementById('ocr-language')?.value || 'eng'
      };

      if (runBtn) { runBtn.disabled = true; runBtn.textContent = 'Enhancing...'; }
      if (undoBtn) undoBtn.style.display = 'none';
      if (reportRows) reportRows.innerHTML = '';
      if (reportBox) reportBox.style.display = 'none';

      setProgress(5, 'Reading active PDF document...');

      const stageResults = [];
      let pdfMutated = false;
      let uniformityProfile = null;
      let prevBuffer = null;
      let workingB64 = null;

      try {
        const snap = await getCurrentPdfBase64AndBuffer();
        if (!snap || !snap.base64) throw new Error('Unable to read current PDF document.');
        prevBuffer = snap.buffer;
        workingB64 = snap.base64;

        const totalSteps = selectedStages.length;
        for (let idx = 0; idx < totalSteps; idx++) {
          const st = selectedStages[idx];
          const basePct = 8 + Math.round((idx / totalSteps) * 82);
          setProgress(basePct, `Step ${idx + 1}/${totalSteps}: ${st.label}...`);
          try {
            const data = await postJson('/api/enhance-pdf', {
              pdf_base64: workingB64,
              stage: st.id,
              options,
              password: getDocPassword()
            });
            if (data.updatedPdfBase64) {
              workingB64 = data.updatedPdfBase64;
              pdfMutated = true;
            }
            if (st.id === 'uniformity_profile') {
              uniformityProfile = data.profile || null;
            } else {
              const resObj = {
                id: st.id,
                label: st.label,
                status: data.status || 'success',
                percent: typeof data.percent === 'number' ? data.percent : 100,
                summary: data.summary || 'Completed',
                failures: data.failures || []
              };
              stageResults.push(resObj);
              appendReportRow(resObj.label, resObj.status, resObj.percent, resObj.summary, resObj.failures);
            }
          } catch (stErr) {
            const failObj = {
              id: st.id,
              label: st.label,
              status: 'failed',
              percent: 0,
              summary: 'Stage failed to complete.',
              failures: [stErr.message || 'Unknown error']
            };
            stageResults.push(failObj);
            appendReportRow(failObj.label, 'failed', 0, failObj.summary, failObj.failures);
          }
          setProgress(8 + Math.round(((idx + 1) / totalSteps) * 82), `Completed ${st.label}`);
        }

        // Apply updated PDF bytes into viewer first (without recording separate Undo yet — we record 1 atomic Undo below!)
        let newBufForUndo = prevBuffer ? prevBuffer.slice(0) : null;
        if (pdfMutated && workingB64) {
          setProgress(93, 'Rendering enhanced pages...');
          const u8 = base64ToUint8Array(workingB64);
          newBufForUndo = u8.buffer.slice(0);
          if (typeof window.clearImageSelection === 'function') {
            try { window.clearImageSelection(); } catch (_) {}
          }
          if (window.engine && Array.isArray(window.engine.pages)) {
            window.engine.pages.forEach(p => {
              if (p && p.fabricCanvas) {
                p.fabricCanvas.getObjects().filter(o => o.isPromotedPdfImage || o.isPdfImageSelection).forEach(o => p.fabricCanvas.remove(o));
                p.fabricCanvas.discardActiveObject();
              }
            });
          }
          if (window.engine && typeof window.engine.applyNewPdfBytes === 'function') {
            await window.engine.applyNewPdfBytes(newBufForUndo);
          }
          if (window.engine && typeof window.engine.extractImageRects === 'function') {
            try { await window.engine.extractImageRects(newBufForUndo); } catch (_) {}
          }
          if (window.InlineTextEditor && typeof window.InlineTextEditor.clearPageCache === 'function') {
            window.InlineTextEditor.clearPageCache();
          } else if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
            window.InlineTextEditor.pageSpansCache = {};
          }
          if (typeof window.renderAllPages === 'function') {
            await window.renderAllPages(true);
          }
          if (typeof window.renderThumbnails === 'function') {
            await window.renderThumbnails();
          }
        }

        // Apply Document Uniformity harmonization to overlay TextBoxes, Rectangles & Images
        let prevOverlaySnaps = [];
        let newOverlaySnaps = [];
        if (doUniformity && uniformityProfile) {
          setProgress(97, 'Applying Document Uniformity across overlays...');
          const uniRes = await applyDocumentUniformityToOverlays(uniformityProfile);
          prevOverlaySnaps = uniRes.prevSnapshots || [];
          newOverlaySnaps = uniRes.newSnapshots || [];
          stageResults.push({
            id: 'uniformity',
            label: 'd. Document Uniformity',
            status: uniRes.status,
            percent: uniRes.percent,
            summary: uniRes.summary,
            failures: uniRes.failures || []
          });
          appendReportRow('d. Document Uniformity', uniRes.status, uniRes.percent, uniRes.summary, uniRes.failures);
        }

        enhancePassCount += 1;
        const avgPct = stageResults.length > 0
          ? Math.round(stageResults.reduce((acc, r) => acc + (Number(r.percent) || 0), 0) / stageResults.length)
          : 100;
        const anyFailed = stageResults.some(r => r.status === 'failed');
        const allFailed = stageResults.length > 0 && stageResults.every(r => r.status === 'failed');
        const overallState = allFailed ? 'failed' : (anyFailed || avgPct < 100 ? 'partial' : 'success');

        setProgress(100, `Enhancement Pass #${enhancePassCount} completed (${avgPct}% success)`);
        if (passBadge) {
          passBadge.textContent = `Pass #${enhancePassCount}`;
          passBadge.style.display = 'inline-flex';
        }
        if (reportTitle) reportTitle.textContent = `Enhancement Report — Pass #${enhancePassCount} (${strength})`;
        if (overallPill) {
          overallPill.className = `eq-overall-pill ${overallState === 'failed' ? 'failed' : (overallState === 'partial' ? 'partial' : '')}`;
          overallPill.textContent = `${avgPct}% ${overallState === 'failed' ? 'Failed' : (overallState === 'partial' ? 'Partial' : 'Success')}`;
        }

        // Record ONE atomic Undo/Redo entry covering both PDF byte upgrades and Uniformity overlay snapshots!
        if ((pdfMutated || prevOverlaySnaps.length > 0) && typeof window.recordAction === 'function') {
          window.recordAction({
            type: 'PDF_BYTES_MUTATION',
            description: `Enhance Quality Pass #${enhancePassCount} (${avgPct}% success)`,
            pageIndex: typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0,
            prevPdfBytes: pdfMutated && prevBuffer ? prevBuffer.slice(0) : null,
            newPdfBytes: pdfMutated && newBufForUndo ? newBufForUndo.slice(0) : null,
            prevOverlaySnapshots: prevOverlaySnaps,
            newOverlaySnapshots: newOverlaySnaps
          });
          if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
          if (undoBtn) undoBtn.style.display = 'inline-flex';
        }

        // Audit Ledger consolidated entry
        const summaryLine = stageResults.map(r => `${r.id}:${r.percent}%`).join(', ');
        auditAction(
          'ENHANCE_QUALITY',
          `Enhance Quality Pass #${enhancePassCount} (${strength}) -> ${avgPct}% overall [${summaryLine}]`,
          0
        );
        if (typeof window.logServerAction === 'function') {
          window.logServerAction('ENHANCE_QUALITY', `Pass #${enhancePassCount} (${avgPct}%): ${summaryLine}`, overallState === 'failed' ? 'ERROR' : 'SUCCESS');
        }
        toast(`Enhance Quality Pass #${enhancePassCount} finished (${avgPct}% success)!`, overallState === 'failed' ? 'error' : 'success', 3600);
      } catch (err) {
        setProgress(100, `Error: ${err.message}`);
        appendReportRow('Enhancement Pipeline', 'failed', 0, 'Pipeline could not finish.', [err.message]);
        toast(`Enhance Quality error: ${err.message}`, 'error', 4200);
      } finally {
        if (runBtn) {
          runBtn.disabled = false;
          runBtn.textContent = enhancePassCount > 0 ? 'Enhance Further (Run Again)' : 'Run Enhancement';
        }
      }
    });
  }

  // Universal Smooth Drag-and-Move for ALL Modal Dialogs & Floating Contextual Bar (Items #6 & #7)
  function initDraggablePopups() {
    // 1. Make every modal-card draggable by its header bar (.cf-modal-header / .modal-header)
    document.querySelectorAll('.modal-overlay .modal-card').forEach(card => {
      const header = card.querySelector('.cf-modal-header, .modal-header');
      if (!header || header._dragBound) return;
      header._dragBound = true;
      header.classList.add('cf-draggable-header');
      header.title = 'Drag to move this window anywhere over the workspace';

      header.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        if (e.target.closest('button, input, select, textarea, a, label')) return;
        e.preventDefault();
        const rect = card.getBoundingClientRect();
        // Convert to viewport-fixed coordinates on first drag so it moves freely anywhere
        card.style.position = 'fixed';
        card.style.margin = '0';
        card.style.left = `${Math.round(rect.left)}px`;
        card.style.top = `${Math.round(rect.top)}px`;
        card.style.transform = 'none';
        card.classList.add('cf-modal-dragged');

        const startX = e.clientX;
        const startY = e.clientY;
        const origLeft = rect.left;
        const origTop = rect.top;

        const onMove = (mv) => {
          const vw = window.innerWidth;
          const vh = window.innerHeight;
          const cw = card.offsetWidth || rect.width;
          const nextLeft = Math.max(8 - cw + 120, Math.min(vw - 120, origLeft + (mv.clientX - startX)));
          const nextTop = Math.max(6, Math.min(vh - 54, origTop + (mv.clientY - startY)));
          card.style.left = `${Math.round(nextLeft)}px`;
          card.style.top = `${Math.round(nextTop)}px`;
        };
        const onUp = () => {
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
      });
    });

    // 2. Make the Contextual Feature Bar (#contextual-feature-bar — Sign, Stamps, Callout, OCR, Crop)
    //    freely draggable so it NEVER blocks document text (double-click badge to re-dock!)
    const cfb = document.getElementById('contextual-feature-bar');
    if (cfb && !cfb._dragBound) {
      cfb._dragBound = true;
      cfb.title = 'Drag empty area or badge to move bar out of the way (double-click badge to re-dock)';
      // Prevent clicks/selects inside contextual bar (e.g. Arrow Callout 2px dropdown) from dismissing selection/bar
      cfb.addEventListener('click', (e) => e.stopPropagation());
      cfb.addEventListener('mousedown', (e) => {
        e.stopPropagation();
        if (e.button !== 0) return;
        if (e.target.closest('button, input, select, textarea, a')) return;
        e.preventDefault();
        const rect = cfb.getBoundingClientRect();
        cfb.style.position = 'fixed';
        cfb.style.left = `${Math.round(rect.left)}px`;
        cfb.style.top = `${Math.round(rect.top)}px`;
        cfb.style.width = `${Math.min(window.innerWidth - 24, Math.max(420, Math.round(rect.width)))}px`;
        cfb.style.right = 'auto';
        cfb.classList.add('cfb-floating-dragged');

        const startX = e.clientX;
        const startY = e.clientY;
        const origLeft = rect.left;
        const origTop = rect.top;
        const onMove = (mv) => {
          const vw = window.innerWidth;
          const vh = window.innerHeight;
          const nl = Math.max(8, Math.min(vw - 160, origLeft + (mv.clientX - startX)));
          const nt = Math.max(44, Math.min(vh - 46, origTop + (mv.clientY - startY)));
          cfb.style.left = `${Math.round(nl)}px`;
          cfb.style.top = `${Math.round(nt)}px`;
        };
        const onUp = () => {
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
      });
      const badge = document.getElementById('cfb-badge');
      if (badge) {
        badge.style.cursor = 'move';
        badge.addEventListener('dblclick', () => {
          cfb.style.position = '';
          cfb.style.left = '';
          cfb.style.top = '';
          cfb.style.width = '';
          cfb.style.right = '';
          cfb.classList.remove('cfb-floating-dragged');
        });
      }
    }
  }

  // ===========================================================================
  // FEATURE 12: VECTOR SHAPES LIBRARY + INTERACTIVE DRAW-ON-PAGE,
  //             PAGE BACKGROUND, FONT +/-, BULLETS, EMOJI, SHORTCUT KEYS, ETC.
  // ===========================================================================
  const SHAPE_LABELS = {
    rect: 'Rectangle',
    roundrect: 'Rounded Rectangle',
    circle: 'Circle / Oval',
    triangle: 'Triangle',
    diamond: 'Diamond',
    pentagon: 'Pentagon',
    hexagon: 'Hexagon',
    star: '5-Point Star',
    line: 'Straight Line',
    'arrow-line': 'Line Arrow',
    arrow: 'Right Arrow',
    'double-arrow': 'Double Arrow',
    chevron: 'Chevron',
    parallelogram: 'Data / Parallelogram',
    callout: 'Speech Callout',
    cylinder: 'Database Cylinder',
    plus: 'Cross / Plus',
    check: 'Checkmark'
  };

  function isLineLikeShape(kind) {
    return kind === 'line' || kind === 'arrow-line' || kind === 'check';
  }

  function buildFabricShape(shapeKind, spec) {
    if (typeof fabric === 'undefined') return null;
    const kind = shapeKind || 'rect';
    const left = Number(spec.left || 0);
    const top = Number(spec.top || 0);
    const w = Math.max(4, Number(spec.width || 140));
    const h = Math.max(4, Number(spec.height || 90));
    const strokeCol = spec.stroke || '#2563eb';
    const strokeW = Math.max(1, Number(spec.strokeWidth || 2));
    const isFilled = !!spec.filled && !isLineLikeShape(kind);
    const fillVal = isFilled ? strokeCol : 'transparent';

    const common = {
      left,
      top,
      stroke: strokeCol,
      strokeWidth: strokeW,
      strokeUniform: true,
      strokeLineJoin: 'round',
      strokeLineCap: 'round',
      fill: fillVal,
      selectable: true,
      evented: true,
      cornerStyle: 'circle',
      cornerColor: '#2563eb',
      transparentCorners: false,
      borderColor: '#2563eb'
    };

    const makePoly = (normPts) => {
      const pts = normPts.map(([nx, ny]) => ({ x: nx * w, y: ny * h }));
      return new fabric.Polygon(pts, { ...common, left, top });
    };

    let obj = null;
    if (kind === 'rect') {
      obj = new fabric.Rect({ ...common, width: w, height: h });
    } else if (kind === 'roundrect') {
      const r = Math.min(18, Math.max(6, Math.min(w, h) * 0.18));
      obj = new fabric.Rect({ ...common, width: w, height: h, rx: r, ry: r });
    } else if (kind === 'circle') {
      obj = new fabric.Ellipse({ ...common, rx: w / 2, ry: h / 2 });
    } else if (kind === 'triangle') {
      obj = new fabric.Triangle({ ...common, width: w, height: h });
    } else if (kind === 'diamond') {
      obj = makePoly([[0.5, 0], [1, 0.5], [0.5, 1], [0, 0.5]]);
    } else if (kind === 'pentagon') {
      obj = makePoly([[0.5, 0], [1, 0.38], [0.81, 1], [0.19, 1], [0, 0.38]]);
    } else if (kind === 'hexagon') {
      obj = makePoly([[0.25, 0], [0.75, 0], [1, 0.5], [0.75, 1], [0.25, 1], [0, 0.5]]);
    } else if (kind === 'star') {
      const pts = [];
      for (let k = 0; k < 10; k++) {
        const rad = (k % 2 === 0) ? 0.5 : 0.21;
        const ang = (Math.PI / 5) * k - Math.PI / 2;
        pts.push([0.5 + rad * Math.cos(ang), 0.5 + rad * Math.sin(ang)]);
      }
      obj = makePoly(pts);
    } else if (kind === 'arrow') {
      obj = makePoly([
        [0, 0.28], [0.62, 0.28], [0.62, 0],
        [1, 0.5], [0.62, 1], [0.62, 0.72], [0, 0.72]
      ]);
    } else if (kind === 'double-arrow') {
      obj = makePoly([
        [0, 0.5], [0.28, 0], [0.28, 0.28], [0.72, 0.28], [0.72, 0],
        [1, 0.5], [0.72, 1], [0.72, 0.72], [0.28, 0.72], [0.28, 1]
      ]);
    } else if (kind === 'chevron') {
      obj = makePoly([[0, 0], [0.74, 0], [1, 0.5], [0.74, 1], [0, 1], [0.26, 0.5]]);
    } else if (kind === 'parallelogram') {
      obj = makePoly([[0.2, 0], [1, 0], [0.8, 1], [0, 1]]);
    } else if (kind === 'plus') {
      obj = makePoly([
        [0.34, 0], [0.66, 0], [0.66, 0.34], [1, 0.34],
        [1, 0.66], [0.66, 0.66], [0.66, 1], [0.34, 1],
        [0.34, 0.66], [0, 0.66], [0, 0.34], [0.34, 0.34]
      ]);
    } else if (kind === 'callout') {
      const r = Math.min(10, Math.min(w, h) * 0.12);
      const bh = h * 0.74;
      const d = `M ${r} 0 H ${w - r} Q ${w} 0 ${w} ${r} V ${bh - r} Q ${w} ${bh} ${w - r} ${bh} H ${w * 0.38} L ${w * 0.16} ${h} V ${bh} H ${r} Q 0 ${bh} 0 ${bh - r} V ${r} Q 0 0 ${r} 0 Z`;
      obj = new fabric.Path(d, { ...common, left, top });
    } else if (kind === 'cylinder') {
      const ry = Math.max(6, Math.min(22, h * 0.16));
      const d = `M 0 ${ry} A ${w / 2} ${ry} 0 1 0 ${w} ${ry} A ${w / 2} ${ry} 0 1 0 0 ${ry} Z M 0 ${ry} V ${h - ry} A ${w / 2} ${ry} 0 0 0 ${w} ${h - ry} V ${ry}`;
      obj = new fabric.Path(d, { ...common, left, top });
    } else if (kind === 'check') {
      const d = `M ${w * 0.08} ${h * 0.54} L ${w * 0.38} ${h * 0.88} L ${w * 0.94} ${h * 0.12}`;
      obj = new fabric.Path(d, { ...common, left, top, fill: 'transparent', strokeWidth: Math.max(3, strokeW + 1) });
    } else if (kind === 'arrow-line') {
      const x1 = (typeof spec.x1 === 'number') ? spec.x1 : left;
      const y1 = (typeof spec.y1 === 'number') ? spec.y1 : top + h / 2;
      const x2 = (typeof spec.x2 === 'number') ? spec.x2 : left + w;
      const y2 = (typeof spec.y2 === 'number') ? spec.y2 : top + h / 2;
      const ang = Math.atan2(y2 - y1, x2 - x1);
      const len = Math.hypot(x2 - x1, y2 - y1);
      const headLen = Math.max(10, Math.min(24, len * 0.28 + strokeW * 2));
      const spread = Math.PI / 6.5;
      const hx1 = x2 - headLen * Math.cos(ang - spread);
      const hy1 = y2 - headLen * Math.sin(ang - spread);
      const hx2 = x2 - headLen * Math.cos(ang + spread);
      const hy2 = y2 - headLen * Math.sin(ang + spread);
      const d = `M ${x1} ${y1} L ${x2} ${y2} M ${hx1} ${hy1} L ${x2} ${y2} L ${hx2} ${hy2}`;
      obj = new fabric.Path(d, { ...common, fill: 'transparent', strokeWidth: Math.max(2, strokeW) });
    } else if (kind === 'line') {
      const x1 = (typeof spec.x1 === 'number') ? spec.x1 : left;
      const y1 = (typeof spec.y1 === 'number') ? spec.y1 : top;
      const x2 = (typeof spec.x2 === 'number') ? spec.x2 : left + w;
      const y2 = (typeof spec.y2 === 'number') ? spec.y2 : top;
      obj = new fabric.Line([x1, y1, x2, y2], {
        stroke: strokeCol,
        strokeWidth: Math.max(2, strokeW),
        strokeUniform: true,
        strokeLineCap: 'round',
        selectable: true,
        evented: true,
        cornerStyle: 'circle',
        cornerColor: '#2563eb'
      });
    } else {
      obj = new fabric.Rect({ ...common, width: w, height: h });
    }

    if (obj) {
      obj.isCustomShape = true;
      obj.shapeKind = kind;
      obj.isFilledRect = isFilled;
      obj.isLineLikeShape = isLineLikeShape(kind);
    }
    return obj;
  }

  window.PDFShapeLibrary = {
    LABELS: SHAPE_LABELS,
    isLineLike: isLineLikeShape,
    buildFabricShape
  };

  function initProEnhancementsAndShortcuts() {
    // 1. Vector Shapes Library (18 vector shapes + choose & drag-draw on page!)
    let preferredShapeFillMode = 'outline'; // 'outline' | 'filled'
    const shapesModalBody = document.getElementById('shapes-library-grid');
    const shapesSearchInput = document.getElementById('shapes-search-input');
    const btnOutline = document.getElementById('btn-shape-style-outline');
    const btnFilled = document.getElementById('btn-shape-style-filled');

    const syncFillToggleUI = (mode) => {
      preferredShapeFillMode = (mode === 'filled') ? 'filled' : 'outline';
      btnOutline?.classList.toggle('active', preferredShapeFillMode === 'outline');
      btnFilled?.classList.toggle('active', preferredShapeFillMode === 'filled');
      shapesModalBody?.classList.toggle('shapes-preview-filled', preferredShapeFillMode === 'filled');
    };
    btnOutline?.addEventListener('click', () => syncFillToggleUI('outline'));
    btnFilled?.addEventListener('click', () => syncFillToggleUI('filled'));

    const filterShapeTiles = (query) => {
      if (!shapesModalBody) return;
      const q = String(query || '').trim().toLowerCase();
      shapesModalBody.querySelectorAll('.shapes-category-group').forEach(grp => {
        let visibleCount = 0;
        grp.querySelectorAll('.shape-tile').forEach(tile => {
          const hay = `${tile.dataset.shape || ''} ${tile.dataset.keywords || ''} ${tile.textContent || ''}`.toLowerCase();
          const show = !q || hay.includes(q);
          tile.style.display = show ? '' : 'none';
          if (show) visibleCount += 1;
        });
        grp.style.display = visibleCount > 0 ? '' : 'none';
      });
    };
    shapesSearchInput?.addEventListener('input', () => filterShapeTiles(shapesSearchInput.value));

    document.getElementById('btn-insert-shapes-library')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      if (shapesSearchInput) {
        shapesSearchInput.value = '';
        filterShapeTiles('');
      }
      openModal('modal-shapes-library');
    });

    shapesModalBody?.addEventListener('click', (e) => {
      const tile = e.target.closest('.shape-tile');
      if (!tile || !requireDoc()) return;
      const shapeKind = tile.dataset.shape || 'rect';
      closeModal('modal-shapes-library');
      if (typeof window.armInteractiveShapeTool === 'function') {
        window.armInteractiveShapeTool(shapeKind, { filled: preferredShapeFillMode === 'filled' });
        return;
      }
      // Safe fallback if armInteractiveShapeTool is unavailable
      const pIdx = (typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0);
      const pm = window.engine && window.engine.pages && window.engine.pages[pIdx];
      const fc = pm && pm.fabricCanvas;
      if (!fc) return;
      const strokeCol = (typeof window.getActiveColor === 'function' ? window.getActiveColor() : '#2563eb') || '#2563eb';
      const strokeW = Math.max(1, (typeof window.getActiveStrokeWidth === 'function' ? window.getActiveStrokeWidth() : 2) || 2);
      const cx = Math.max(60, Math.round((pm.width || 595) * 0.35));
      const cy = Math.max(80, Math.round((pm.height || 842) * 0.25));
      const obj = buildFabricShape(shapeKind, {
        left: cx, top: cy, width: 150, height: 90,
        stroke: strokeCol, strokeWidth: strokeW, filled: preferredShapeFillMode === 'filled'
      });
      if (obj) {
        fc.add(obj);
        fc.setActiveObject(obj);
        fc.renderAll();
        if (typeof window.recordAction === 'function') {
          window.recordAction({ type: 'add', pageIndex: pIdx, object: obj, subType: `Shape (${shapeKind})` });
        }
        if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
        if (typeof window.handleObjectSelection === 'function') window.handleObjectSelection(pm, obj);
        auditAction('INSERT_SHAPE', `Inserted ${shapeKind} shape on Page ${pIdx + 1}`, pIdx);
      }
    });

    // 2. Page Background Color Modal (Item #28 — Smart Page Swatches + Accent Row + Custom Palette)
    const pgBgScope = document.getElementById('page-bg-scope');
    const pgBgRange = document.getElementById('page-bg-range');
    const pgBgInput = document.getElementById('page-bg-color-input');
    const pgBgHexInput = document.getElementById('page-bg-hex-input');
    const pgBgPreview = document.getElementById('page-bg-live-preview');
    const pgBgSmartRow = document.getElementById('page-bg-smart-swatches');
    const pgBgSpectrum = document.getElementById('page-bg-spectrum');

    const normalizeHexBg = (val) => {
      if (!val) return null;
      let s = String(val).trim();
      if (!s.startsWith('#')) s = '#' + s;
      if (/^#[0-9a-fA-F]{3}$/.test(s)) {
        s = '#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3];
      }
      return /^#[0-9a-fA-F]{6}$/.test(s) ? s.toUpperCase() : null;
    };

    const setPageBgSelectedColor = (hexVal) => {
      const norm = normalizeHexBg(hexVal);
      if (!norm) return;
      if (pgBgInput) pgBgInput.value = norm.toLowerCase();
      if (pgBgHexInput) pgBgHexInput.value = norm;
      if (pgBgPreview) {
        pgBgPreview.style.backgroundColor = norm;
        const r = parseInt(norm.slice(1, 3), 16);
        const g = parseInt(norm.slice(3, 5), 16);
        const b = parseInt(norm.slice(5, 7), 16);
        const luma = 0.299 * r + 0.587 * g + 0.114 * b;
        pgBgPreview.style.color = luma < 145 ? '#F8FAFC' : '#0F172A';
        const codeEl = pgBgPreview.querySelector('.pg-bg-prev-hex');
        if (codeEl) codeEl.textContent = norm;
      }
      document.querySelectorAll('#modal-page-bg .pg-bg-swatch, #modal-page-bg .pg-bg-theme-card').forEach(el => {
        const c = normalizeHexBg(el.dataset.bg);
        el.classList.toggle('active', c === norm);
      });
    };

    const sampleSmartDocumentPageColors = () => {
      const detected = [];
      const seen = new Set();
      try {
        const canvases = Array.from(document.querySelectorAll('#pages-container .page-wrapper canvas.pdf-canvas-layer, #pages-container .page-wrapper canvas.pdf-canvas, #pages-container .page-wrapper > canvas'));
        for (let idx = 0; idx < Math.min(canvases.length, 12); idx++) {
          const cv = canvases[idx];
          if (!cv || cv.width < 20 || cv.height < 20) continue;
          const ctx = cv.getContext('2d', { willReadFrequently: true });
          if (!ctx) continue;
          const pts = [[6, 6], [cv.width - 7, 6], [6, cv.height - 7], [cv.width - 7, cv.height - 7]];
          const rs = [], gs = [], bs = [];
          for (const [px, py] of pts) {
            const d = ctx.getImageData(px, py, 1, 1).data;
            if (d[3] >= 200) { rs.push(d[0]); gs.push(d[1]); bs.push(d[2]); }
          }
          if (rs.length >= 2) {
            rs.sort((a, b) => a - b); gs.sort((a, b) => a - b); bs.sort((a, b) => a - b);
            const m = Math.floor(rs.length / 2);
            const hex = '#' + [rs[m], gs[m], bs[m]].map(v => v.toString(16).padStart(2, '0')).join('').toUpperCase();
            if (!seen.has(hex)) {
              seen.add(hex);
              const pgNum = (cv.id && /^pdf-canvas-(\d+)$/.test(cv.id)) ? (parseInt(cv.id.replace('pdf-canvas-', ''), 10) + 1) : (idx + 1);
              detected.push({ hex, short: `Doc P${pgNum}`, label: `Page ${pgNum} Color`, fromDoc: true });
            }
          }
        }
      } catch (_) {}

      const curatedDefaults = [
        { hex: '#FFFFFF', short: 'Pure', label: 'Pure White' },
        { hex: '#FFFBEB', short: 'Cream', label: 'Warm Cream' },
        { hex: '#FAF5EF', short: 'Ivory', label: 'Soft Ivory' },
        { hex: '#F0F9FF', short: 'Sky', label: 'Soft Sky' },
        { hex: '#F0FDF4', short: 'Mint', label: 'Mint Paper' },
        { hex: '#FDF2F8', short: 'Rose', label: 'Soft Rose' },
        { hex: '#F5F3FF', short: 'Lavender', label: 'Lavender Mist' },
        { hex: '#F1F5F9', short: 'Slate', label: 'Cool Slate' }
      ];
      const merged = [];
      const used = new Set();
      // Keep up to 3 unique non-white colors detected from the active document first, then fill to 8 smart paper tones
      for (const d of detected) {
        if (d.hex !== '#FFFFFF' && merged.length < 3 && !used.has(d.hex)) {
          used.add(d.hex);
          merged.push(d);
        }
      }
      for (const c of curatedDefaults) {
        if (merged.length >= 8) break;
        if (!used.has(c.hex)) {
          used.add(c.hex);
          merged.push(c);
        }
      }
      return merged;
    };

    const renderSmartPageSwatches = () => {
      if (!pgBgSmartRow) return;
      const items = sampleSmartDocumentPageColors();
      pgBgSmartRow.innerHTML = '';
      for (const it of items) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'pg-bg-swatch' + (it.fromDoc ? ' pg-bg-swatch-doc' : '');
        btn.dataset.bg = it.hex;
        btn.title = `${it.label} (${it.hex})`;
        btn.innerHTML = `<span class="pg-bg-swatch-fill" style="background:${it.hex};"></span><span class="pg-bg-swatch-name">${it.short}</span>`;
        btn.addEventListener('click', () => setPageBgSelectedColor(it.hex));
        pgBgSmartRow.appendChild(btn);
      }
    };

    document.getElementById('btn-pages-bg-color')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      const curIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
      const curOpt = pgBgScope?.querySelector('option[value="current"]');
      if (curOpt) curOpt.textContent = `Current Page Only (Page ${curIdx + 1})`;
      renderSmartPageSwatches();
      setPageBgSelectedColor(pgBgInput?.value || '#FFFBEB');
      openModal('modal-page-bg');
    });
    pgBgScope?.addEventListener('change', () => {
      if (pgBgRange) pgBgRange.style.display = pgBgScope.value === 'custom' ? 'block' : 'none';
    });
    document.querySelectorAll('#modal-page-bg .pg-bg-theme-card, #modal-page-bg .pg-bg-swatch').forEach(sw => {
      sw.addEventListener('click', () => {
        if (sw.dataset.bg) setPageBgSelectedColor(sw.dataset.bg);
      });
    });
    pgBgInput?.addEventListener('input', () => setPageBgSelectedColor(pgBgInput.value));
    pgBgHexInput?.addEventListener('change', () => setPageBgSelectedColor(pgBgHexInput.value));
    pgBgHexInput?.addEventListener('input', () => {
      const n = normalizeHexBg(pgBgHexInput.value);
      if (n) setPageBgSelectedColor(n);
    });
    if (pgBgSpectrum) {
      const pickSpectrum = (ev) => {
        const rect = pgBgSpectrum.getBoundingClientRect();
        const t = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
        const h = t * 360;
        const s = 0.85, l = 0.55;
        const c = (1 - Math.abs(2 * l - 1)) * s;
        const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
        const m = l - c / 2;
        let r = 0, g = 0, b = 0;
        if (h < 60) [r, g, b] = [c, x, 0];
        else if (h < 120) [r, g, b] = [x, c, 0];
        else if (h < 180) [r, g, b] = [0, c, x];
        else if (h < 240) [r, g, b] = [0, x, c];
        else if (h < 300) [r, g, b] = [x, 0, c];
        else [r, g, b] = [c, 0, x];
        const hex = '#' + [r + m, g + m, b + m].map(v => Math.round(v * 255).toString(16).padStart(2, '0')).join('').toUpperCase();
        setPageBgSelectedColor(hex);
      };
      let draggingSpec = false;
      pgBgSpectrum.addEventListener('mousedown', (ev) => { draggingSpec = true; pickSpectrum(ev); });
      window.addEventListener('mousemove', (ev) => { if (draggingSpec) pickSpectrum(ev); });
      window.addEventListener('mouseup', () => { draggingSpec = false; });
      pgBgSpectrum.addEventListener('click', pickSpectrum);
    }
    document.getElementById('btn-apply-page-bg')?.addEventListener('click', async () => {
      if (!requireDoc()) return;
      const color = normalizeHexBg(pgBgHexInput?.value) || normalizeHexBg(pgBgInput?.value) || '#FFFBEB';
      const scope = pgBgScope?.value || 'current';
      const pageRange = scope === 'custom' ? ((pgBgRange?.value || '').trim() || 'current') : scope;
      const curIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
      const btn = document.getElementById('btn-apply-page-bg');
      if (btn) { btn.disabled = true; btn.textContent = 'Applying...'; }
      try {
        const snap = await getCurrentPdfBase64AndBuffer();
        const data = await postJson('/api/page-background', {
          pdf_base64: snap.base64,
          color,
          pageRange,
          currentPageIndex: curIdx,
          password: getDocPassword()
        });
        if (data.updatedPdfBase64) {
          await applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Page Background (${color})`);
          closeModal('modal-page-bg');
          toast(`Applied background ${color} to ${data.pagesUpdated || 1} page(s)!`, 'success', 2600);
        }
      } catch (err) {
        toast(`Page background failed: ${err.message}`, 'error', 3500);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Apply Background'; }
      }
    });

    // 3. Increase / Decrease Font Size by 1pt (works for selected native PDF text, Edit Text, TextBox, Table & Comments!)
    const stepFontSize = (delta) => {
      // If user selected native PDF text directly (without entering Edit Text mode), mutate its font size directly!
      if (typeof window.stepSelectedNativeTextFontSize === 'function' && window.stepSelectedNativeTextFontSize(delta)) {
        return;
      }
      const szIn = document.getElementById('tool-font-size');
      if (!szIn) return;
      const cur = parseInt(szIn.value, 10) || 14;
      const next = Math.max(4, Math.min(200, cur + delta));
      szIn.value = String(next);
      szIn.dispatchEvent(new Event('change', { bubbles: true }));
    };
    const btnFsUp = document.getElementById('btn-font-size-up');
    const btnFsDn = document.getElementById('btn-font-size-down');
    // Prevent mousedown focus-steal from collapsing the user's selected PDF text before click fires!
    btnFsUp?.addEventListener('mousedown', (e) => e.preventDefault());
    btnFsDn?.addEventListener('mousedown', (e) => e.preventDefault());
    btnFsUp?.addEventListener('click', () => stepFontSize(1));
    btnFsDn?.addEventListener('click', () => stepFontSize(-1));

    // 4. Bullet Library (Item #27iii — None, •, ○, ■, ★, ➤, ✓ across TextBox, Edit Text, and Table cells)
    const bulletSel = document.getElementById('bullet-library-select');
    const BULLET_STRIP_RE = /^\s*(?:[•○■★➤✓\-*]|\d+\.)\s+/;
    const applyBulletToText = (raw, sym) => {
      const lines = String(raw || '').split('\n');
      return lines.map(ln => {
        const clean = ln.replace(BULLET_STRIP_RE, '');
        if (!clean.trim() || sym === 'none') return clean;
        return `${sym} ${clean}`;
      }).join('\n');
    };
    bulletSel?.addEventListener('change', async () => {
      const sym = bulletSel.value;
      bulletSel.value = '';
      if (!sym) return;
      // Case A: Active interactive table cell
      if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable && window.InteractiveTableOverlay._activeFocusedCell) {
        const cell = window.InteractiveTableOverlay._activeFocusedCell;
        cell.innerText = applyBulletToText(cell.innerText || '', sym);
        toast(sym === 'none' ? 'Removed bullets from table cell' : `Applied "${sym}" bullets to table cell`, 'success', 1800);
        return;
      }
      // Case B: Active inline text editor
      if (window.InlineTextEditor && window.InlineTextEditor.activeEditor && window.InlineTextEditor.activeEditor.inputEl) {
        const el = window.InlineTextEditor.activeEditor.inputEl;
        el.innerText = applyBulletToText(el.innerText || '', sym);
        toast(sym === 'none' ? 'Removed bullets' : `Applied "${sym}" bullets`, 'success', 1800);
        return;
      }
      // Case C: Active Fabric TextBox (or insert a new bulleted TextBox on current page)
      let activeTb = null;
      let activePm = null;
      if (window.engine && Array.isArray(window.engine.pages)) {
        for (const pm of window.engine.pages) {
          const obj = pm && pm.fabricCanvas && pm.fabricCanvas.getActiveObject();
          if (obj && (obj.type === 'textbox' || obj.type === 'i-text' || obj.type === 'text')) {
            activeTb = obj;
            activePm = pm;
            break;
          }
        }
      }
      if (activeTb && activePm) {
        const prevTxt = activeTb.text || '';
        const nextTxt = applyBulletToText(prevTxt, sym);
        activeTb.set('text', nextTxt);
        activeTb.dirty = true;
        if (typeof activeTb.initDimensions === 'function') activeTb.initDimensions();
        activePm.fabricCanvas.renderAll();
        if (typeof window.recordAction === 'function') {
          window.recordAction({
            type: 'modify',
            pageIndex: window.engine.pages.indexOf(activePm),
            object: activeTb,
            prevData: { text: prevTxt },
            newData: { text: nextTxt }
          });
        }
        toast(sym === 'none' ? 'Removed bullets' : `Applied "${sym}" bullets`, 'success', 1800);
      } else if (typeof window._applyBulletToSelectedNativeText === 'function') {
        const appliedNative = await window._applyBulletToSelectedNativeText(sym);
        if (appliedNative) return;
        if (requireDoc() && sym !== 'none') {
          const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
          const pm = window.engine.pages[pIdx];
          if (pm && pm.fabricCanvas) {
            const tb = new fabric.Textbox(`${sym} `, {
              left: 72, top: 120, width: 280,
              fontSize: (typeof window.getActiveFontSize === 'function' ? window.getActiveFontSize() : 14) || 14,
              fontFamily: (typeof window.getActiveFontFamily === 'function' ? window.getActiveFontFamily() : 'Inter, sans-serif'),
              fill: (typeof window.getActiveColor === 'function' ? window.getActiveColor() : '#000000'),
              selectable: true, evented: true, editable: true
            });
            pm.fabricCanvas.add(tb);
            pm.fabricCanvas.setActiveObject(tb);
            tb.enterEditing();
            pm.fabricCanvas.renderAll();
          }
        }
      }
    });

    // 5. Tabbed Pro Emoji Dropdown Popover (Smileys, Gestures, Status, Office, Arrows — PDF-compatible)
    const EMOJI_CATEGORIES = [
      {
        id: 'smileys',
        icon: '😀',
        label: 'Smileys & Faces',
        emojis: [
          '😀', '😃', '😄', '😁', '😅',
          '😂', '🤣', '😊', '😇', '🙂',
          '😉', '😌', '😍', '🥰', '😘',
          '😋', '😎', '🤩', '🥳', '🤔',
          '🤨', '😐', '😮', '😢', '😭'
        ]
      },
      {
        id: 'gestures',
        icon: '👍',
        label: 'Gestures & Reactions',
        emojis: [
          '👍', '👎', '👏', '🙌', '🤝',
          '🙏', '👌', '✌️', '🤞', '🤟',
          '💪', '👋', '✍️', '👆', '👇',
          '👉', '👈', '☝️', '❤️', '🎉'
        ]
      },
      {
        id: 'status',
        icon: '✅',
        label: 'Status & Badges',
        emojis: [
          '✅', '❌', '✔️', '✖️', '⚠️',
          '❗', '❓', 'ℹ️', '⭕', '🚫',
          '🔴', '🟡', '🟢', '🔵', '⭐',
          '🌟', '🔥', '💡', '📌', '🏆'
        ]
      },
      {
        id: 'office',
        icon: '📄',
        label: 'Office & Documents',
        emojis: [
          '📄', '📃', '📑', '📊', '📈',
          '📉', '📋', '📁', '📂', '📎',
          '✏️', '🖊️', '🔒', '🔓', '🔑',
          '📞', '📧', '📅', '⏰', '🔍'
        ]
      },
      {
        id: 'arrows',
        icon: '➡️',
        label: 'Arrows & Symbols',
        emojis: [
          '➡️', '⬅️', '⬆️', '⬇️', '↗️',
          '↘️', '↙️', '↖️', '↔️', '↕️',
          '🔄', '🔁', '▶️', '◀️', '⏫',
          '⏬', '➕', '➖', '💬', '🏁'
        ]
      }
    ];
    const emojiBtn = document.getElementById('btn-insert-emoji');
    const emojiPop = document.getElementById('emoji-picker-popover');
    const closeEmojiPop = () => {
      if (!emojiPop) return;
      emojiPop.style.display = 'none';
      emojiPop.classList.remove('open');
      emojiBtn?.setAttribute('aria-expanded', 'false');
    };
    const insertChosenEmoji = (em) => {
      closeEmojiPop();
      if (!requireDoc()) return;
      const pIdx = typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0;
      const pm = window.engine.pages[pIdx];
      if (!pm || !pm.fabricCanvas) return;
      const fc = pm.fabricCanvas;
      const active = fc.getActiveObject();
      if (active && active.isEditing && typeof active.insertChars === 'function') {
        active.insertChars(em);
        fc.renderAll();
        return;
      }
      const c = document.createElement('canvas');
      c.width = 128; c.height = 128;
      const ctx = c.getContext('2d');
      ctx.font = '96px "Segoe UI Emoji", "Apple Color Emoji", "Noto Color Emoji", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(em, 64, 68);
      fabric.Image.fromURL(c.toDataURL('image/png'), (img) => {
        img.set({
          left: Math.round((pm.width || 595) * 0.42),
          top: Math.round((pm.height || 842) * 0.28),
          scaleX: 0.35, scaleY: 0.35,
          selectable: true, evented: true, cornerStyle: 'circle', cornerColor: '#2563eb'
        });
        img.isEmojiObject = true;
        img.emojiChar = em;
        fc.add(img);
        fc.setActiveObject(img);
        fc.renderAll();
        if (typeof window.recordAction === 'function') {
          window.recordAction({ type: 'add', pageIndex: pIdx, object: img, subType: `Emoji (${em})` });
        }
        if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
        if (typeof window.handleObjectSelection === 'function') window.handleObjectSelection(pm, img);
        auditAction('INSERT_EMOJI', `Inserted emoji ${em} on Page ${pIdx + 1}`, pIdx);
        toast(`Inserted ${em} — drag corners to increase or reduce size!`, 'success', 2200);
      });
    };

    if (emojiPop && !emojiPop._populated) {
      emojiPop._populated = true;
      emojiPop.innerHTML = '';

      const hdr = document.createElement('div');
      hdr.className = 'emoji-popover-header';
      hdr.innerHTML = '<span id="emoji-popover-cat-label">Smileys &amp; Faces</span><button type="button" class="emoji-popover-close" aria-label="Close Emoji Picker">&times;</button>';
      hdr.querySelector('.emoji-popover-close')?.addEventListener('click', (ev) => {
        ev.stopPropagation();
        closeEmojiPop();
      });
      emojiPop.appendChild(hdr);

      const tabsRow = document.createElement('div');
      tabsRow.className = 'emoji-popover-tabs';
      tabsRow.setAttribute('role', 'tablist');
      tabsRow.setAttribute('aria-label', 'Emoji Categories');
      emojiPop.appendChild(tabsRow);

      const grid = document.createElement('div');
      grid.className = 'emoji-popover-grid';
      emojiPop.appendChild(grid);

      const catLabelEl = hdr.querySelector('#emoji-popover-cat-label');

      const renderEmojiCategory = (catId) => {
        const cat = EMOJI_CATEGORIES.find(c => c.id === catId) || EMOJI_CATEGORIES[0];
        if (catLabelEl) catLabelEl.textContent = cat.label;
        tabsRow.querySelectorAll('.emoji-tab-btn').forEach(tb => {
          const isAct = tb.dataset.emojiTab === cat.id;
          tb.classList.toggle('active', isAct);
          tb.setAttribute('aria-selected', isAct ? 'true' : 'false');
        });
        grid.innerHTML = '';
        cat.emojis.forEach(em => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'emoji-tile-btn';
          b.textContent = em;
          b.title = `Insert ${em}`;
          b.addEventListener('click', (ev) => {
            ev.stopPropagation();
            insertChosenEmoji(em);
          });
          grid.appendChild(b);
        });
      };

      EMOJI_CATEGORIES.forEach((cat, idx) => {
        const tb = document.createElement('button');
        tb.type = 'button';
        tb.className = 'emoji-tab-btn' + (idx === 0 ? ' active' : '');
        tb.dataset.emojiTab = cat.id;
        tb.setAttribute('role', 'tab');
        tb.setAttribute('aria-selected', idx === 0 ? 'true' : 'false');
        tb.title = cat.label;
        tb.textContent = cat.icon;
        tb.addEventListener('click', (ev) => {
          ev.stopPropagation();
          renderEmojiCategory(cat.id);
        });
        tabsRow.appendChild(tb);
      });

      renderEmojiCategory('smileys');
    }
    emojiBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      if (!emojiPop) return;
      if (emojiPop.classList.contains('open')) {
        closeEmojiPop();
      } else {
        document.querySelectorAll('.pro-menu-anchor.open').forEach(a => a.classList.remove('open'));
        document.getElementById('opt2-color-popover')?.classList.remove('open');
        document.getElementById('opt2-account-menu')?.classList.remove('open');
        emojiPop.style.display = 'block';
        emojiPop.classList.add('open');
        emojiBtn.setAttribute('aria-expanded', 'true');
        const r = emojiBtn.getBoundingClientRect();
        const popW = emojiPop.offsetWidth || 268;
        const popH = emojiPop.offsetHeight || 286;
        const leftPos = Math.max(8, Math.min(window.innerWidth - popW - 8, r.left - Math.round((popW - r.width) / 2)));
        let topPos = r.bottom + 6;
        if (topPos + popH > window.innerHeight - 10) {
          topPos = Math.max(8, r.top - popH - 6);
        }
        emojiPop.style.left = `${Math.round(leftPos)}px`;
        emojiPop.style.top = `${Math.round(topPos)}px`;
      }
    });
    document.addEventListener('click', (e) => {
      if (emojiPop && emojiPop.classList.contains('open') && !emojiPop.contains(e.target) && !emojiBtn?.contains(e.target)) {
        closeEmojiPop();
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && emojiPop && emojiPop.classList.contains('open')) {
        closeEmojiPop();
      }
    });

    // 7. Clickable Hyperlink & Printable ToC Internal Link Jump directly inside the PDF viewer (ISS-046)
    document.getElementById('pages-container')?.addEventListener('click', async (e) => {
      const isCtrlClick = Boolean(e.ctrlKey || e.metaKey);
      const isInlineEditing = Boolean(window.InlineTextEditor && (window.InlineTextEditor.isActive || window.InlineTextEditor.activeEditor));
      const hasBlockingTool = Boolean(window.activeTool && window.activeTool !== 'select' && window.activeTool !== 'hand');
      // Allow plain click on internal LINK_GOTO links (e.g. Printable ToC page!) when not actively editing/drawing
      if (!isCtrlClick && (isInlineEditing || hasBlockingTool)) return;
      const wrap = e.target.closest('.page-wrapper');
      if (!wrap || !window.engine || !window.engine.pages) return;
      const pIdx = parseInt(wrap.dataset.pageIndex, 10);
      if (isCtrlClick) {
        try {
          if (followObjectLinkAt(e, wrap, pIdx)) { e.preventDefault(); e.stopPropagation(); return; }
        } catch (_) {}
      }
      const pm = window.engine.pages[pIdx];
      if (!pm || (!pm.sourcePdfBytes && !pm.pdfjsDoc && !pm.serverDocId)) return;
      try {
        const pdfjsPage = await window.engine.getPDFJSPage(pm);
        if (!pdfjsPage) return;
        const annots = await pdfjsPage.getAnnotations();
        const links = (annots || []).filter(a => a && a.subtype === 'Link' && a.rect);
        if (!links.length) return;
        const rect = wrap.getBoundingClientRect();
        const z = window.currentZoom || 1;
        const clickX = (e.clientX - rect.left) / z;
        const clickY = (e.clientY - rect.top) / z;
        const ph = pm.height || 842;
        for (const lnk of links) {
          const [x0, y0, x1, y1] = lnk.rect;
          const topY = ph - y1;
          const botY = ph - y0;
          if (clickX >= x0 - 4 && clickX <= x1 + 4 && clickY >= topY - 4 && clickY <= botY + 4) {
            if (lnk.url) {
              if (!isCtrlClick) return; // External URLs still require Ctrl+Click for safety
              e.preventDefault();
              e.stopPropagation();
              window.open(lnk.url, '_blank', 'noopener,noreferrer');
              toast(`Opened link: ${lnk.url}`, 'info', 2000);
            } else if (lnk.dest) {
              const pdoc = window.engine.pdfjsDoc || pm.pdfjsDoc;
              if (!pdoc) return;
              const destArr = Array.isArray(lnk.dest) ? lnk.dest : await pdoc.getDestination(lnk.dest);
              if (destArr && destArr[0]) {
                e.preventDefault();
                e.stopPropagation();
                const targetIdx = await pdoc.getPageIndex(destArr[0]);
                const targetPm = window.engine.pages[targetIdx];
                if (targetPm && targetPm.pageElement) {
                  const vp = document.getElementById('viewport');
                  let destTopY = null;
                  if (destArr[1] && destArr[1].name === 'XYZ' && typeof destArr[3] === 'number') {
                    destTopY = Math.max(0, (targetPm.height || 842) - destArr[3]);
                  }
                  if (vp && destTopY !== null && destTopY > 0) {
                    const scale = (window.engine && window.engine.currentScale) || z || 1;
                    vp.scrollTo({ top: Math.max(0, targetPm.pageElement.offsetTop + Math.round(destTopY * scale) - 24), behavior: 'smooth' });
                  } else {
                    targetPm.pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
                  }
                  toast(`Jumped to Page ${targetIdx + 1}`, 'success', 1800);
                }
              }
            }
            return;
          }
        }
      } catch (_) {}
    });

    // 8. Complete Global Keyboard Shortcuts from Shortcut Keys/keys_v1.txt (deduplicated & modal-guarded)
    document.addEventListener('keydown', (e) => {
      if (document.body.classList.contains('landing-active')) return;
      if (document.querySelector('.modal-overlay.active')) return;
      const mod = e.ctrlKey || e.metaKey;
      const key = (e.key || '').toLowerCase();
      const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
      const isTextInput = tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target && e.target.isContentEditable);

      // Find / Replace (Ctrl+F, Ctrl+H, Mac Cmd+Option+F)
      if (mod && key === 'f') {
        e.preventDefault();
        openFindReplaceBar(Boolean(e.altKey));
        return;
      }
      if (mod && key === 'h') {
        e.preventDefault();
        openFindReplaceBar(true);
        return;
      }
      // Ctrl+N (New blank page), Ctrl+W (Close doc), Ctrl+G / Ctrl+Shift+N / Cmd+Opt+G (Go to page)
      // Note: Ctrl+O, Ctrl+S, Ctrl+Shift+S are handled in app.js capture phase; Ctrl+P is handled in print-studio.js!
      if (mod && key === 'n' && !e.shiftKey) {
        e.preventDefault();
        document.getElementById('btn-add-blank-page')?.click();
        return;
      }
      if (mod && key === 'w') {
        if (hasOpenDoc()) {
          e.preventDefault();
          document.getElementById('btn-close-pdf')?.click();
          return;
        }
      }
      if (mod && (key === 'g' || (e.shiftKey && key === 'n'))) {
        e.preventDefault();
        if (!requireDoc()) return;
        const maxP = window.engine.pages.length;
        const ans = window.prompt(`Go to page (1 - ${maxP}):`, String((typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0) + 1));
        const num = parseInt(ans, 10);
        if (num >= 1 && num <= maxP && window.engine.pages[num - 1]?.pageElement) {
          window.engine.pages[num - 1].pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        return;
      }
      // Paste as plain text: Ctrl+Shift+V
      if (mod && e.shiftKey && key === 'v') {
        if (!isTextInput && typeof window._performEditPaste === 'function') {
          e.preventDefault();
          window._performEditPaste(true);
          return;
        }
      }
      // Zoom: Ctrl + / - / 0
      if (mod && (e.key === '+' || e.key === '=')) {
        e.preventDefault();
        document.getElementById('btn-zoom-in')?.click();
        return;
      }
      if (mod && e.key === '-') {
        e.preventDefault();
        document.getElementById('btn-zoom-out')?.click();
        return;
      }
      if (mod && key === '0') {
        e.preventDefault();
        if (typeof window._setZoomLevel === 'function') window._setZoomLevel(1.0);
        return;
      }
      // Font size step: Ctrl+] / Ctrl+[
      if (mod && e.key === ']') {
        e.preventDefault();
        stepFontSize(1);
        return;
      }
      if (mod && e.key === '[') {
        e.preventDefault();
        stepFontSize(-1);
        return;
      }
      if (isTextInput) return;

      // Formatting: Ctrl+L / E / R (Align Left / Center / Right)
      if (mod && (key === 'l' || key === 'e' || key === 'r')) {
        if (typeof window._handleAlignmentClick === 'function') {
          e.preventDefault();
          window._handleAlignmentClick(key === 'l' ? 'left' : (key === 'e' ? 'center' : 'right'));
          return;
        }
      }
      // Duplicate selected object: Ctrl+D (preserves custom props + Undo support)
      if (mod && key === 'd') {
        let activeObj = null, activePm = null;
        if (window.engine && Array.isArray(window.engine.pages)) {
          for (const pm of window.engine.pages) {
            const o = pm?.fabricCanvas?.getActiveObject();
            if (o && !o.isEditing && !o.isTextAnchoredMarkup) { activeObj = o; activePm = pm; break; }
          }
        }
        if (activeObj && activePm) {
          e.preventDefault();
          const cloneProps = window.FABRIC_CUSTOM_CLONE_PROPS || [
            'isHighlightObject', 'isAreaHighlight', 'highlightColor', 'isRedactionObject', 'isWatermark',
            'isUnderlineObject', 'isStrikethroughObject', 'isImageUnderline', 'isImageStrikethrough',
            'isPromotedPdfImage', 'isRectShape', 'annotationId', 'highlightGroupId'
          ];
          activeObj.clone((cloned) => {
            cloned.set({ left: (activeObj.left || 0) + 18, top: (activeObj.top || 0) + 18 });
            activePm.fabricCanvas.add(cloned);
            activePm.fabricCanvas.setActiveObject(cloned);
            activePm.fabricCanvas.renderAll();
            if (typeof window.recordAction === 'function') {
              window.recordAction({ type: 'add', pageIndex: window.engine.pages.indexOf(activePm), object: cloned, subType: 'Duplicate' });
            }
            if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
            toast('Duplicated selected object (Ctrl+D)', 'success', 1500);
          }, cloneProps);
          return;
        }
      }
      // PageUp / PageDown & Home / End page navigation (keys_v1.txt)
      if (e.key === 'PageDown' || e.key === 'PageUp') {
        const vp = document.getElementById('viewport');
        if (vp && hasOpenDoc()) {
          e.preventDefault();
          const delta = Math.max(300, Math.round(vp.clientHeight * 0.88));
          vp.scrollBy({ top: e.key === 'PageDown' ? delta : -delta, behavior: 'smooth' });
          return;
        }
      }
      if ((e.key === 'Home' || e.key === 'End') && hasOpenDoc()) {
        const vp = document.getElementById('viewport');
        if (vp && !document.getSelection()?.toString()) {
          e.preventDefault();
          vp.scrollTo({ top: e.key === 'Home' ? 0 : vp.scrollHeight, behavior: 'smooth' });
          return;
        }
      }
      // Arrow keys: Nudge selected object by 1px (Shift+Arrow = 10px) with Undo support
      if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key)) {
        let activeObj = null, activePm = null;
        if (window.engine && Array.isArray(window.engine.pages)) {
          for (const pm of window.engine.pages) {
            const o = pm?.fabricCanvas?.getActiveObject();
            if (o && !o.isEditing && !o.lockMovementX && !o.lockMovementY) { activeObj = o; activePm = pm; break; }
          }
        }
        if (activeObj && activePm) {
          e.preventDefault();
          const step = e.shiftKey ? 10 : 1;
          const prevL = activeObj.left || 0, prevT = activeObj.top || 0;
          let nextL = prevL, nextT = prevT;
          if (e.key === 'ArrowLeft') nextL = prevL - step;
          if (e.key === 'ArrowRight') nextL = prevL + step;
          if (e.key === 'ArrowUp') nextT = prevT - step;
          if (e.key === 'ArrowDown') nextT = prevT + step;
          activeObj.set({ left: nextL, top: nextT });
          activeObj.setCoords();
          activePm.fabricCanvas.renderAll();
          if (typeof window.recordAction === 'function') {
            window.recordAction({
              type: 'modify',
              pageIndex: window.engine.pages.indexOf(activePm),
              object: activeObj,
              prevState: { left: prevL, top: prevT },
              newState: { left: nextL, top: nextT }
            });
          }
          if (typeof window.markUnsavedChanges === 'function') window.markUnsavedChanges();
          return;
        }
      }
    });
  }

  // ===========================================================================
  // INITIALIZATION & MENU WIRING
  // ===========================================================================
  document.addEventListener('DOMContentLoaded', () => {
    initDraggablePopups();
    // Left Rail / Sidebar tab switcher (clicking active tab collapses drawer)
    document.querySelectorAll('.sidebar-tab-btn').forEach(btn => {
      btn.addEventListener('click', () => switchSidebarTab(btn.dataset.sidebarTab || 'pages', true));
    });

    // Modal close buttons & backdrop dismissal
    document.querySelectorAll('[data-close-modal]').forEach(btn => {
      btn.addEventListener('click', () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll('.modal-overlay').forEach(ov => {
      if (['modal-ocr', 'modal-signature-vault', 'modal-headers-footers', 'modal-crop-deskew', 'modal-stamps',
        'modal-split-extract', 'modal-export-images', 'modal-images-to-pdf', 'modal-compare-pdfs',
        'modal-add-link', 'modal-flatten-sanitize', 'modal-batch-studio'].includes(ov.id)) {
        ov.addEventListener('click', (e) => { if (e.target === ov) closeModal(ov.id); });
      }
    });

    document.getElementById('cfb-close')?.addEventListener('click', hideContextBar);

    // Feature 1: OCR & Extract Text
    document.getElementById('btn-convert-ocr')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      resetOcrReviewState();
      openModal('modal-ocr');
    });
    document.getElementById('btn-run-ocr')?.addEventListener('click', () => runOcrAction());
    document.getElementById('btn-ocr-accept')?.addEventListener('click', () => acceptPendingOcrResult());
    document.getElementById('btn-ocr-reject')?.addEventListener('click', () => rejectPendingOcrResult());
    document.querySelectorAll('[data-close-modal="modal-ocr"]').forEach(btn => {
      btn.addEventListener('click', () => resetOcrReviewState());
    });
    document.getElementById('btn-ocr-copy-text')?.addEventListener('click', async () => {
      const ta = document.getElementById('ocr-extracted-preview');
      const t = (ta ? ta.value : '') || '';
      if (!t.trim()) {
        toast('No extracted OCR text to copy.', 'warning', 2200);
        return;
      }
      let copied = false;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(t);
          copied = true;
        }
      } catch (_) {
        copied = false;
      }
      if (!copied) {
        try {
          const helper = document.createElement('textarea');
          helper.value = t;
          helper.setAttribute('readonly', '');
          helper.style.position = 'fixed';
          helper.style.top = '-9999px';
          helper.style.left = '-9999px';
          document.body.appendChild(helper);
          helper.focus();
          helper.select();
          helper.setSelectionRange(0, t.length);
          copied = document.execCommand('copy');
          document.body.removeChild(helper);
        } catch (_) {
          copied = false;
        }
      }
      if (copied) {
        toast('Copied OCR text to clipboard!', 'success', 2200);
      } else {
        if (ta) { ta.focus(); ta.select(); }
        toast('Press Ctrl+C (Cmd+C) to copy the selected OCR text.', 'info', 3000);
      }
    });
    document.getElementById('btn-convert-extract-text')?.addEventListener('click', () => openExportRangeModal('txt'));

    // Feature 2: Fill & Sign, Signature Vault & AcroForms
    initSignatureCreatorModal();
    renderSignatureVaultSidebar();
    document.getElementById('btn-insert-fill-sign')?.addEventListener('click', () => { if (requireDoc()) showFillSignContextBar(); });
    document.getElementById('btn-ww-sign')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      if (activeContextMode === 'fill_sign') {
        hideContextBar();
      } else {
        if (typeof window.setActiveTool === 'function') window.setActiveTool(null);
        showFillSignContextBar();
      }
    });
    document.getElementById('btn-sidebar-new-sig')?.addEventListener('click', () => openModal('modal-signature-vault'));
    document.getElementById('btn-insert-acroforms')?.addEventListener('click', () => activateAcroFormMode(false));
    document.querySelectorAll('.cf-quick-mark-btn').forEach(b => {
      b.addEventListener('click', () => placeQuickFormMark(b.dataset.quickMark || '✓'));
    });

    // Feature 3: Headers, Footers & Bates
    initHeadersFootersModal();
    document.getElementById('btn-insert-headers-footers')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      openModal('modal-headers-footers');
      populateDocumentColorsBar('hf-doc-colors-bar', 'hf-color');
    });

    // Feature 4: Crop & Auto-Deskew
    document.getElementById('btn-pages-crop')?.addEventListener('click', () => { if (requireDoc()) openModal('modal-crop-deskew'); });
    document.getElementById('btn-pages-deskew')?.addEventListener('click', () => runDeskewAction('all'));
    document.getElementById('btn-start-visual-crop')?.addEventListener('click', startVisualCropMode);
    document.getElementById('btn-crop-auto-trim')?.addEventListener('click', () => runCropAction({ pageRange: document.getElementById('crop-page-range')?.value || 'all', autoTrim: true }));
    document.getElementById('btn-run-deskew')?.addEventListener('click', () => runDeskewAction(document.getElementById('crop-page-range')?.value || 'all'));
    document.getElementById('btn-crop-apply-margins')?.addEventListener('click', () => {
      runCropAction({
        pageRange: document.getElementById('crop-page-range')?.value || 'all',
        margins: {
          top: parseFloat(document.getElementById('crop-m-top')?.value || '0') || 0,
          right: parseFloat(document.getElementById('crop-m-right')?.value || '0') || 0,
          bottom: parseFloat(document.getElementById('crop-m-bottom')?.value || '0') || 0,
          left: parseFloat(document.getElementById('crop-m-left')?.value || '0') || 0
        }
      });
    });

    // Feature 5: Stamps Studio (Rectangular + Circular), Dynamic Arrow Callout & Export Comments Summary
    initStampsStudioModal();

    // Feature 6: Split/Extract, Export DOCX/XLSX/Images, Images-to-PDF
    initSplitAndConvertModals();
    document.getElementById('btn-pages-split-extract')?.addEventListener('click', () => { if (requireDoc()) openModal('modal-split-extract'); });
    document.getElementById('btn-convert-images')?.addEventListener('click', () => { if (requireDoc()) openModal('modal-export-images'); });
    document.getElementById('btn-convert-images-to-pdf')?.addEventListener('click', () => openModal('modal-images-to-pdf'));
    document.getElementById('btn-file-images-to-pdf')?.addEventListener('click', () => openModal('modal-images-to-pdf'));

    // Feature 7: Visual PDF Compare
    initCompareModal();
    document.getElementById('btn-annotate-compare')?.addEventListener('click', () => { if (requireDoc()) openModal('modal-compare-pdfs'); });

    // Feature 8: Separate Bookmarks & Table of Contents (ToC) + Printable ToC Page (ISS-044/045/046)
    initLinksModal();
    initAutoBookmarksModal();

    // Collapsible / Expandable Accordion Headers for Bookmarks vs ToC
    const wireAccToggle = (btnId, secId) => {
      document.getElementById(btnId)?.addEventListener('click', () => {
        const sec = document.getElementById(secId);
        const btn = document.getElementById(btnId);
        if (!sec || !btn) return;
        const nowOpen = sec.classList.toggle('is-open');
        btn.setAttribute('aria-expanded', nowOpen ? 'true' : 'false');
      });
    };
    wireAccToggle('btn-toggle-sec-bookmarks', 'bm-acc-bookmarks');
    wireAccToggle('btn-toggle-sec-toc', 'bm-acc-toc');

    document.getElementById('btn-pages-bookmarks')?.addEventListener('click', () => {
      if (!requireDoc()) return;
      switchSidebarTab('bookmarks');
      loadBookmarksFromPdf();
    });

    // Strictly User-Driven Bookmarks (NO Auto, Never Printed)
    const addUserBookmarkFromInput = () => {
      if (!requireDoc()) return;
      bookmarkMutationVersion++;
      const pageNum = (typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0) + 1;
      const inp = document.getElementById('user-bookmark-title-input');
      const rawTitle = (inp ? inp.value : '').trim();
      const title = rawTitle || `Page ${pageNum} Bookmark`;
      userBookmarksState.push({ id: `ubm_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`, title, page: pageNum });
      userBookmarksDirty = true;
      if (inp) inp.value = '';
      renderUserBookmarksList();
      toast(`Added personal bookmark for Page ${pageNum} (click Save to store in PDF).`, 'info', 2600);
    };
    document.getElementById('btn-user-bookmark-add')?.addEventListener('click', addUserBookmarkFromInput);
    document.getElementById('user-bookmark-title-input')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); addUserBookmarkFromInput(); }
    });
    document.getElementById('btn-user-bookmark-save')?.addEventListener('click', saveUserBookmarksToPdf);

    // Table of Contents (ToC) Controls + Printable ToC Page Insertion
    const addBookmarkFromInput = () => {
      if (!requireDoc()) return;
      const pageNum = (typeof window.getActivePageIndex === 'function' ? window.getActivePageIndex() : 0) + 1;
      const inp = document.getElementById('bookmark-new-title-input');
      const rawTitle = (inp ? inp.value : '').trim();
      const title = rawTitle || `Section (Page ${pageNum})`;
      bookmarksState.push({ level: 1, title, page: pageNum });
      if (inp) inp.value = '';
      renderBookmarksList();
    };
    document.getElementById('btn-bookmark-add')?.addEventListener('click', addBookmarkFromInput);
    document.getElementById('bookmark-new-title-input')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); addBookmarkFromInput(); }
    });
    document.getElementById('btn-bookmark-save-pdf')?.addEventListener('click', saveBookmarksToPdf);
    document.getElementById('btn-toc-open-insert')?.addEventListener('click', openInsertTocPageModal);
    document.getElementById('chk-toc-in-document')?.addEventListener('change', (e) => {
      const checked = Boolean(e.target && e.target.checked);
      if (checked) {
        if (!tocPageInfoState.inserted) {
          // Keep unchecked until the user actually confirms insertion!
          e.target.checked = false;
          openInsertTocPageModal();
        }
      } else if (tocPageInfoState.inserted) {
        executeRemoveTocPage();
      }
    });
    document.querySelectorAll('input[name="toc-insert-target"]').forEach((rad) => {
      rad.addEventListener('change', () => {
        const cw = document.getElementById('toc-insert-custom-wrap');
        const customChecked = Boolean(document.querySelector('input[name="toc-insert-target"][value="custom"]')?.checked);
        if (cw) cw.style.display = customChecked ? 'flex' : 'none';
      });
    });
    document.getElementById('btn-toc-confirm-insert')?.addEventListener('click', executeInsertTocPage);
    document.getElementById('btn-bm-expand-all')?.addEventListener('click', () => {
      collapsedBookmarkIds.clear();
      renderBookmarksList();
    });
    document.getElementById('btn-bm-collapse-all')?.addEventListener('click', () => {
      ensureBookmarkUids();
      collapsedBookmarkIds.clear();
      for (let i = 0; i < bookmarksState.length; i++) {
        if (getBookmarkSubtreeEnd(i) > i + 1) {
          collapsedBookmarkIds.add(bookmarksState[i]._uid);
        }
      }
      renderBookmarksList();
    });
    document.getElementById('btn-insert-hyperlink')?.addEventListener('click', startAddLinkMode);

    // Feature 9: Flatten & Sanitize
    initFlattenSanitizeModal();
    document.getElementById('btn-protect-flatten-sanitize')?.addEventListener('click', openFlattenSanitizeModal);

    // Feature 10: Find & Replace, View Modes & Batch Studio
    initFindReplaceAndViewModes();
    initBatchStudioModal();
    document.getElementById('btn-file-batch-studio')?.addEventListener('click', () => openModal('modal-batch-studio'));
    document.getElementById('btn-convert-batch-studio')?.addEventListener('click', () => openModal('modal-batch-studio'));

    // Feature 11: Enhance Quality Suite
    initEnhanceQualityModal();

    // Feature 12: Shapes Library, Page Background, Font +/-, Bullets, Emoji, Shortcuts & Two-Page Auto-Fit
    initProEnhancementsAndShortcuts();
  });

  window.CommercialFeatures = {
    applyMutatedPdfExternal: applyMutatedPdf,
    populateDocumentColorsBar,
    onDocumentLoaded() {
      hideContextBar();
      clearSearchHighlights();
      clearAcroFormOverlays();
      userBookmarksState = [];
      userBookmarksDirty = false;
      tocPageInfoState = { inserted: false, pageNumbers: [], startPage: null, count: 0 };
      detectDocumentIntelligence();
      if (window.MobileCompat && typeof window.MobileCompat.autoFitToViewport === 'function') {
        setTimeout(() => window.MobileCompat.autoFitToViewport(), 120);
      }
    },
    onDocumentClosed() {
      enhancePassCount = 0;
      const pb = document.getElementById('eq-pass-badge');
      if (pb) pb.style.display = 'none';
      const rb = document.getElementById('eq-report-box');
      if (rb) rb.style.display = 'none';
      const pw = document.getElementById('eq-progress-wrap');
      if (pw) pw.style.display = 'none';
      const btnRun = document.getElementById('btn-run-enhance-quality');
      if (btnRun) btnRun.textContent = 'Run Enhancement';
      hideContextBar();
      closeFindReplaceBar();
      clearAcroFormOverlays();
      bookmarksState = [];
      userBookmarksState = [];
      userBookmarksDirty = false;
      tocPageInfoState = { inserted: false, pageNumbers: [], startPage: null, count: 0 };
      renderUserBookmarksList();
      renderBookmarksList();
      switchSidebarTab('pages');
    },
    refreshAfterPdfMutation() {
      loadBookmarksFromPdf();
      if (activeFormFields.length > 0 && activeContextMode === 'forms') {
        activateAcroFormMode(true);
      }
    },
    showContextBar,
    hideContextBar,
    syncToolPillStates: syncCommercialToolPillStates,
    openFindReplaceBar,
    activateAcroFormMode,
    runOcrAction,
    runCropAction,
    runDeskewAction,
    placeBusinessStamp,
    placeEditableStamp,
    openStampStudioModal,
    rerenderEditableStampObject,
    showStampInspectorContextBar,
    insertArrowCalloutBox,
    startArrowCalloutPlacementMode,
    createDynamicArrowCalloutAtPoint,
    syncCalloutGeometry,
    updateCalloutStyle,
    deleteCalloutById,
    showCalloutInspectorContextBar,
    onObjectSelected(pageModel, selectedObj) {
      if (!selectedObj || !pageModel || !pageModel.fabricCanvas) return;
      const pIdx = (window.engine && window.engine.pages) ? window.engine.pages.indexOf(pageModel) : 0;
      if (selectedObj.isEditableStamp && selectedObj.stampConfig) {
        showStampInspectorContextBar(selectedObj, Math.max(0, pIdx));
      } else if ((selectedObj.isCalloutBox || selectedObj.isCalloutAnchor) && selectedObj.calloutId) {
        showCalloutInspectorContextBar(pageModel.fabricCanvas, selectedObj.calloutId);
      }
    },
    onSelectionCleared() {
      // Item #21: If focus just moved to a control inside #contextual-feature-bar (e.g. Arrow 2px dropdown), keep the bar open!
      const cfbEl = document.getElementById('contextual-feature-bar');
      if (cfbEl && document.activeElement && cfbEl.contains(document.activeElement)) {
        return;
      }
      // Fade callout anchor rings cleanly when deselected so document stays clean
      if (window.engine && Array.isArray(window.engine.pages)) {
        window.engine.pages.forEach(pm => {
          if (!pm || !pm.fabricCanvas) return;
          let changed = false;
          pm.fabricCanvas.getObjects().forEach(o => {
            if (o.isCalloutAnchor && o.opacity !== 0.12) {
              o.set({ opacity: 0.12 });
              changed = true;
            }
          });
          if (changed) pm.fabricCanvas.requestRenderAll();
        });
      }
      if (activeContextMode === 'stamps' || activeContextMode === 'callout') {
        if (!calloutPlacementCleanup) hideContextBar();
      }
    },
    loadBookmarksFromPdf,
    saveBookmarksToPdf,
    restoreUniformitySnapshots,
    activateAcroFormMode,
    getCurrentPdfBase64AndBuffer,
    applyMutatedPdf,
    downloadBase64File,
    openModal,
    closeModal,
    postJson,
    getDocPassword,
    getDocFilename,
    requireDoc,
    toast,
    base64ToUint8Array,
    arrayBufferToBase64
  };
})();
