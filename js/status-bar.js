/* ============================================================================
 * PDF Master Editor Pro — Slim Word-Style Bottom Document Status Bar
 * Displays: Current Page / Total Pages, Live Page Word Count, Canvas Coords,
 * Selection (Initial -> Final) & Selected Object Properties, Single / Two-Page
 * (Reading Mode) View Toggles, and Smooth Zoom Slider (- / slider / + / %).
 * Visible strictly in the PDF workspace (never overlaps Left Rail / Drawer).
 * ============================================================================ */
(function (global) {
  'use strict';

  const wordCountCache = new Map(); // pageKey -> count
  let lastWordPageIdx = -1;
  let lastTotalPages = -1;
  let lastDocSignature = '';
  let activeDragStartPdf = null;
  let isPointerDragging = false;
  let syncRaf = null;
  let selRaf = null;

  function getEls() {
    return {
      bar: document.getElementById('word-status-bar'),
      curPage: document.getElementById('wsb-cur-page'),
      totalPages: document.getElementById('wsb-total-pages'),
      pageBtn: document.getElementById('wsb-page-indicator'),
      wordCount: document.getElementById('wsb-word-count'),
      telemetry: document.getElementById('wsb-telemetry'),
      btnSingle: document.getElementById('wsb-view-single'),
      btnTwo: document.getElementById('wsb-view-two'),
      btnZoomOut: document.getElementById('wsb-zoom-out'),
      btnZoomIn: document.getElementById('wsb-zoom-in'),
      zoomSlider: document.getElementById('wsb-zoom-slider'),
      zoomPct: document.getElementById('wsb-zoom-pct')
    };
  }

  function hasLoadedPdf() {
    return Boolean(
      !document.documentElement.classList.contains('landing-active') &&
      !document.body.classList.contains('landing-active') &&
      global.engine &&
      Array.isArray(global.engine.pages) &&
      global.engine.pages.length > 0
    );
  }

  function getActivePageIdxSafe() {
    if (typeof global.getActivePageIndex === 'function') {
      const idx = global.getActivePageIndex();
      if (typeof idx === 'number' && !isNaN(idx) && idx >= 0) return idx;
    }
    return 0;
  }

  function formatPt(v) {
    return Math.round(Number(v) || 0);
  }

  function renderTelemetrySegments(telemetryEl, segments) {
    if (!telemetryEl) return;
    telemetryEl.innerHTML = '';
    if (!segments || segments.length === 0) return;
    segments.forEach((seg, idx) => {
      if (!seg) return;
      if (idx > 0) {
        const sep = document.createElement('span');
        sep.className = 'wsb-vsep wsb-tel-sep';
        sep.setAttribute('aria-hidden', 'true');
        telemetryEl.appendChild(sep);
      }
      const sp = document.createElement('span');
      sp.className = seg.strong ? 'wsb-tel-strong' : 'wsb-tel-seg';
      sp.textContent = seg.text;
      telemetryEl.appendChild(sp);
    });
  }

  function describeFabricObjectSegments(obj) {
    if (!obj) return [];
    const w = typeof obj.getScaledWidth === 'function' ? obj.getScaledWidth() : (obj.width || 0);
    const h = typeof obj.getScaledHeight === 'function' ? obj.getScaledHeight() : (obj.height || 0);
    const x = obj.left || 0;
    const y = obj.top || 0;
    const ang = Math.round(((obj.angle || 0) % 360 + 360) % 360);

    let kind = 'Object';
    if (obj.isHighlightObject || obj.isAreaHighlight) kind = 'Highlight';
    else if (obj.isRedactionObject) kind = 'Redaction';
    else if (obj.isWatermark) kind = 'Watermark';
    else if (obj.isPromotedPdfImage || obj.type === 'image') kind = 'Image';
    else if (obj.type === 'i-text' || obj.type === 'textbox' || obj.type === 'text') kind = 'Text';
    else if (obj.type === 'path') kind = 'Drawing';
    else if (obj.type === 'rect') kind = 'Rectangle';
    else if (obj.type === 'circle' || obj.type === 'ellipse') kind = 'Ellipse';
    else if (obj.type === 'line') kind = 'Line';
    else if (obj.type === 'group') kind = 'Group';
    else if (obj.type) kind = obj.type.charAt(0).toUpperCase() + obj.type.slice(1);

    const segs = [
      { text: kind, strong: true },
      { text: `${formatPt(w)} × ${formatPt(h)} pt` },
      { text: `Pos (${formatPt(x)}, ${formatPt(y)})` }
    ];
    if (kind === 'Text' && obj.fontSize) {
      segs.push({ text: `${Math.round(obj.fontSize)} pt font` });
    }
    if (ang !== 0) {
      segs.push({ text: `Rot ${ang}°` });
    }
    return segs;
  }

  function getActiveFabricObject() {
    if (!global.engine || !Array.isArray(global.engine.pages)) return null;
    for (let i = 0; i < global.engine.pages.length; i++) {
      const p = global.engine.pages[i];
      if (p && p.fabricCanvas) {
        const obj = p.fabricCanvas.getActiveObject();
        if (obj) return obj;
      }
    }
    return null;
  }

  function getActiveNativeTextSelectionInfo() {
    if (!global.getSelection) return null;
    const sel = global.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
    const rawTxt = sel.toString();
    const trimmed = rawTxt.trim();
    if (!trimmed) return null;

    const range = sel.getRangeAt(0);
    let node = range.commonAncestorContainer;
    if (node && node.nodeType === 3) node = node.parentNode;
    if (!node || !node.closest) return null;
    // Ignore selections inside comment boxes, dialogs, or form inputs
    if (node.closest('.comments-sidebar-container, .adobe-comment-card, .adobe-comment-card-popup, .comment-card, .modal-overlay, input, textarea, [contenteditable]')) {
      return null;
    }
    const pw = node.closest('.page-wrapper');
    if (!pw) return null;
    const idx = parseInt(pw.dataset.pageIndex, 10);
    const pm = global.engine && global.engine.pages && global.engine.pages[idx];
    if (!pm) return null;

    const pwRect = pw.getBoundingClientRect();
    if (pwRect.width <= 0 || pwRect.height <= 0) return null;
    const sx = (pm.width || 595.28) / pwRect.width;
    const sy = (pm.height || 841.89) / pwRect.height;

    const clientRects = Array.from(range.getClientRects()).filter(r => r.width >= 0.5 && r.height >= 1);
    let minL = Infinity, minT = Infinity, maxR = -Infinity, maxB = -Infinity;
    if (clientRects.length > 0) {
      for (const r of clientRects) {
        minL = Math.min(minL, r.left);
        minT = Math.min(minT, r.top);
        maxR = Math.max(maxR, r.right);
        maxB = Math.max(maxB, r.bottom);
      }
    } else {
      const br = range.getBoundingClientRect();
      if (!br || (br.width < 0.5 && br.height < 0.5)) return null;
      minL = br.left; minT = br.top; maxR = br.right; maxB = br.bottom;
    }
    if (!isFinite(minL)) return null;

    const x0 = Math.max(0, (minL - pwRect.left) * sx);
    const y0 = Math.max(0, (minT - pwRect.top) * sy);
    const x1 = Math.max(x0, (maxR - pwRect.left) * sx);
    const y1 = Math.max(y0, (maxB - pwRect.top) * sy);
    const words = trimmed.split(/\s+/).filter(Boolean).length;

    return {
      pageIndex: idx,
      words,
      x0, y0, x1, y1,
      w: Math.max(0, x1 - x0),
      h: Math.max(0, y1 - y0)
    };
  }

  function countWordsInPdfRect(pageIndex, unionRect) {
    try {
      const pw = document.querySelector(`.page-wrapper[data-page-index="${pageIndex}"]`);
      const pm = global.engine && global.engine.pages && global.engine.pages[pageIndex];
      if (!pw || !pm || !unionRect) return 0;
      const pwRect = pw.getBoundingClientRect();
      if (pwRect.width <= 0 || pwRect.height <= 0) return 0;
      const sx = (pm.width || 595.28) / pwRect.width;
      const sy = (pm.height || 841.89) / pwRect.height;
      const spans = pw.querySelectorAll('.textLayer span');
      const hitTexts = [];
      spans.forEach(sp => {
        const txt = (sp.textContent || '').trim();
        if (!txt) return;
        const r = sp.getBoundingClientRect();
        if (r.width < 0.5 || r.height < 1) return;
        const rx0 = (r.left - pwRect.left) * sx;
        const ry0 = (r.top - pwRect.top) * sy;
        const rx1 = (r.right - pwRect.left) * sx;
        const ry1 = (r.bottom - pwRect.top) * sy;
        if (rx1 >= unionRect.x0 - 2 && rx0 <= unionRect.x1 + 2 && ry1 >= unionRect.y0 - 2 && ry0 <= unionRect.y1 + 2) {
          hitTexts.push(txt);
        }
      });
      if (!hitTexts.length) return 0;
      return hitTexts.join(' ').trim().split(/\s+/).filter(Boolean).length;
    } catch (_) {
      return 0;
    }
  }

  function updateTelemetryDisplay(overrideSegments) {
    const { telemetry } = getEls();
    if (!telemetry) return;

    if (Array.isArray(overrideSegments)) {
      renderTelemetrySegments(telemetry, overrideSegments);
      return;
    }
    if (typeof overrideSegments === 'string' && overrideSegments) {
      renderTelemetrySegments(telemetry, [{ text: overrideSegments }]);
      return;
    }

    // 1. Active Native PDF Text Selection (stays visible while selected, disappears immediately on deselect!)
    const nativeSel = getActiveNativeTextSelectionInfo();
    if (nativeSel) {
      renderTelemetrySegments(telemetry, [
        { text: `${nativeSel.words.toLocaleString()} ${nativeSel.words === 1 ? 'word' : 'words'} selected`, strong: true },
        { text: `Selection (${formatPt(nativeSel.x0)}, ${formatPt(nativeSel.y0)}) → (${formatPt(nativeSel.x1)}, ${formatPt(nativeSel.y1)})` },
        { text: `${formatPt(nativeSel.w)} × ${formatPt(nativeSel.h)} pt` }
      ]);
      return;
    }

    // 2. Active Select (Copy/Move) region
    if (global.SelectMoveTool && typeof global.SelectMoveTool.getSelection === 'function') {
      const sel = global.SelectMoveTool.getSelection();
      if (sel && sel.unionRect) {
        const u = sel.unionRect;
        const segs = [];
        const selWords = countWordsInPdfRect(sel.pageIndex, u);
        if (selWords > 0) {
          segs.push({ text: `${selWords.toLocaleString()} ${selWords === 1 ? 'word' : 'words'} selected`, strong: true });
        }
        segs.push({ text: `Selection (${formatPt(u.x0)}, ${formatPt(u.y0)}) → (${formatPt(u.x1)}, ${formatPt(u.y1)})` });
        segs.push({ text: `${formatPt(u.w)} × ${formatPt(u.h)} pt` });
        if (sel.summary) segs.push({ text: sel.summary });
        renderTelemetrySegments(telemetry, segs);
        return;
      }
    }

    // 3. Selected Fabric object (Text, Image, Shape, Highlight, Redaction, Stamp)
    const activeObj = getActiveFabricObject();
    if (activeObj) {
      renderTelemetrySegments(telemetry, describeFabricObjectSegments(activeObj));
      return;
    }

    // 4. When nothing is selected or dragged, stay clean and calm (never distract with passive mouse hover coords)
    renderTelemetrySegments(telemetry, []);
  }

  function scheduleTelemetrySync() {
    if (selRaf) return;
    selRaf = requestAnimationFrame(() => {
      selRaf = null;
      if (hasLoadedPdf()) updateTelemetryDisplay();
    });
  }

  async function computeWordCountForPage(pageIdx) {
    const { wordCount } = getEls();
    if (!wordCount || !global.engine || !global.engine.pages || !global.engine.pages[pageIdx]) return;
    const pm = global.engine.pages[pageIdx];
    const docSig = `${global.engine.activeDocId || ''}_${global.StreamingMemoryManager ? global.StreamingMemoryManager.activeServerRev : 0}_${global.engine.pages.length}`;
    if (docSig !== lastDocSignature) {
      wordCountCache.clear();
      lastDocSignature = docSig;
    }
    const key = `${docSig}_${pageIdx}_${pm.id || ''}`;
    if (wordCountCache.has(key)) {
      const c = wordCountCache.get(key);
      wordCount.textContent = `${c.toLocaleString()} ${c === 1 ? 'word' : 'words'} on page`;
      return;
    }

    let words = 0;
    let reliable = false;
    try {
      // Fast path 1: extract directly from PDF.js page via engine.getPDFJSPage(pm)
      const getPageFn = (typeof global.engine.getPDFJSPage === 'function')
        ? (m) => global.engine.getPDFJSPage(m)
        : ((typeof global.engine.getPdfJsPage === 'function') ? (m) => global.engine.getPdfJsPage(m) : null);
      if (getPageFn) {
        const pdfPage = await getPageFn(pm);
        if (pdfPage && typeof pdfPage.getTextContent === 'function') {
          const tc = await pdfPage.getTextContent();
          const joined = (tc.items || []).map(it => it.str || '').join(' ');
          const toks = joined.trim().split(/\s+/).filter(Boolean);
          words = toks.length;
          reliable = true;
        }
      } else if (pm.pdfjsDoc && typeof pm.pdfjsDoc.getPage === 'function') {
        const pdfPage = await pm.pdfjsDoc.getPage((pm.originalPageIndex || 0) + 1);
        const tc = await pdfPage.getTextContent();
        const joined = (tc.items || []).map(it => it.str || '').join(' ');
        words = joined.trim().split(/\s+/).filter(Boolean).length;
        reliable = true;
      } else if (pm.pageElement) {
        const tl = pm.pageElement.querySelector('.textLayer, .text-layer');
        if (tl && tl.childElementCount > 0) {
          words = (tl.textContent || '').trim().split(/\s+/).filter(Boolean).length;
          reliable = true;
        }
      }
      // Also add words from any user-added Fabric textboxes on this page
      if (pm.fabricCanvas) {
        pm.fabricCanvas.getObjects().forEach(o => {
          if (o && typeof o.text === 'string' && o.text.trim() && !o.isWatermark) {
            words += o.text.trim().split(/\s+/).filter(Boolean).length;
          }
        });
      }
    } catch (_) {
      words = 0;
    }

    if (reliable || words > 0) {
      wordCountCache.set(key, words);
    }
    if (getActivePageIdxSafe() === pageIdx) {
      wordCount.textContent = `${words.toLocaleString()} ${words === 1 ? 'word' : 'words'} on page`;
    }
  }

  function syncZoomUI() {
    const { zoomSlider, zoomPct } = getEls();
    const z = typeof global.getCurrentZoom === 'function' ? Number(global.getCurrentZoom()) : 1.0;
    const pct = Math.max(50, Math.min(300, Math.round((z || 1) * 100)));
    if (zoomSlider && document.activeElement !== zoomSlider) {
      zoomSlider.value = String(pct);
    }
    if (zoomPct) zoomPct.textContent = `${pct}%`;
  }

  function syncViewModeUI() {
    const { btnSingle, btnTwo } = getEls();
    const isTwo = document.body.classList.contains('view-two-page');
    if (btnSingle) {
      btnSingle.classList.toggle('active', !isTwo);
      btnSingle.setAttribute('aria-pressed', String(!isTwo));
    }
    if (btnTwo) {
      btnTwo.classList.toggle('active', isTwo);
      btnTwo.setAttribute('aria-pressed', String(isTwo));
    }
  }

  function syncAll(forceWords = false) {
    const els = getEls();
    if (!els.bar) return;

    const loaded = hasLoadedPdf();
    els.bar.style.display = loaded ? 'flex' : 'none';
    document.body.classList.toggle('has-word-status-bar', loaded);
    if (!loaded) return;

    const total = global.engine.pages.length;
    const curIdx = Math.max(0, Math.min(total - 1, getActivePageIdxSafe()));
    if (els.curPage) els.curPage.textContent = String(curIdx + 1);
    if (els.totalPages) els.totalPages.textContent = String(total);

    if (forceWords || curIdx !== lastWordPageIdx || total !== lastTotalPages) {
      lastWordPageIdx = curIdx;
      lastTotalPages = total;
      computeWordCountForPage(curIdx);
    }

    syncViewModeUI();
    syncZoomUI();
    updateTelemetryDisplay();
  }

  function scheduleSync(forceWords = false) {
    if (syncRaf) cancelAnimationFrame(syncRaf);
    syncRaf = requestAnimationFrame(() => {
      syncRaf = null;
      syncAll(forceWords);
    });
  }

  function pageClientToPdf(pw, clientX, clientY) {
    const idx = parseInt(pw.dataset.pageIndex, 10);
    const pm = global.engine && global.engine.pages && global.engine.pages[idx];
    if (!pm) return null;
    const rect = pw.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const x = ((clientX - rect.left) / rect.width) * (pm.width || 595.28);
    const y = ((clientY - rect.top) / rect.height) * (pm.height || 841.89);
    return {
      pageIndex: idx,
      x: Math.max(0, Math.min(pm.width || 595.28, x)),
      y: Math.max(0, Math.min(pm.height || 841.89, y))
    };
  }

  function bindEvents() {
    const els = getEls();
    if (!els.bar) return;

    // Click Page X of Y -> quick jump to page
    els.pageBtn?.addEventListener('click', () => {
      if (!hasLoadedPdf()) return;
      const total = global.engine.pages.length;
      const cur = getActivePageIdxSafe() + 1;
      const raw = window.prompt(`Jump to page (1 - ${total}):`, String(cur));
      if (!raw) return;
      const target = parseInt(raw.trim(), 10);
      if (isNaN(target) || target < 1 || target > total) return;
      const pw = document.querySelector(`.page-wrapper[data-page-index="${target - 1}"]`);
      if (pw) pw.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });

    // Single Page vs Two Pages (Reading Mode)
    els.btnSingle?.addEventListener('click', () => {
      document.body.classList.remove('view-two-page');
      const topBtn = document.getElementById('btn-view-two-page');
      if (topBtn) topBtn.classList.remove('active');
      syncViewModeUI();
      if (typeof global.showToast === 'function') global.showToast('Single Page view', 'info', 1500);
    });

    els.btnTwo?.addEventListener('click', () => {
      document.body.classList.add('view-two-page');
      const topBtn = document.getElementById('btn-view-two-page');
      if (topBtn) topBtn.classList.add('active');
      syncViewModeUI();
      if (typeof global.showToast === 'function') global.showToast('Two-Page Reading Mode enabled', 'info', 1800);
    });

    // Zoom Controls (- / slider / + / reset 100%)
    els.btnZoomOut?.addEventListener('click', () => {
      const z = typeof global.getCurrentZoom === 'function' ? global.getCurrentZoom() : 1.0;
      const next = Math.max(0.5, Math.round((z - 0.1) * 100) / 100);
      if (typeof global._setZoomLevel === 'function') global._setZoomLevel(next);
      syncZoomUI();
    });

    els.btnZoomIn?.addEventListener('click', () => {
      const z = typeof global.getCurrentZoom === 'function' ? global.getCurrentZoom() : 1.0;
      const next = Math.min(3.0, Math.round((z + 0.1) * 100) / 100);
      if (typeof global._setZoomLevel === 'function') global._setZoomLevel(next);
      syncZoomUI();
    });

    els.zoomSlider?.addEventListener('input', (e) => {
      const pct = Math.max(50, Math.min(300, parseInt(e.target.value, 10) || 100));
      if (els.zoomPct) els.zoomPct.textContent = `${pct}%`;
      if (typeof global._setZoomLevel === 'function') global._setZoomLevel(pct / 100);
    });

    els.zoomPct?.addEventListener('click', () => {
      if (typeof global._setZoomLevel === 'function') global._setZoomLevel(1.0);
      syncZoomUI();
    });

    // Live Canvas Coordinates, Selection Initial -> Final, and Fabric Object Telemetry
    const pagesContainer = document.getElementById('pages-container');
    if (pagesContainer) {
      pagesContainer.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        const pw = e.target && e.target.closest ? e.target.closest('.page-wrapper') : null;
        if (!pw) return;
        const pt = pageClientToPdf(pw, e.clientX, e.clientY);
        if (pt) {
          activeDragStartPdf = pt;
          isPointerDragging = true;
        }
      }, true);

      pagesContainer.addEventListener('mousemove', (e) => {
        if (!hasLoadedPdf()) return;
        const pw = e.target && e.target.closest ? e.target.closest('.page-wrapper') : null;
        if (!pw) return;
        const pt = pageClientToPdf(pw, e.clientX, e.clientY);
        if (!pt) return;

        // If user is dragging a Fabric object, show its live dimensions + position
        const activeObj = getActiveFabricObject();
        if (isPointerDragging && activeObj) {
          updateTelemetryDisplay(describeFabricObjectSegments(activeObj));
          return;
        }

        // If dragging native PDF text selection, show live selected word count + vertical separator + coordinates!
        const liveNative = getActiveNativeTextSelectionInfo();
        if (isPointerDragging && liveNative) {
          updateTelemetryDisplay([
            { text: `${liveNative.words.toLocaleString()} ${liveNative.words === 1 ? 'word' : 'words'} selected`, strong: true },
            { text: `Selection (${formatPt(liveNative.x0)}, ${formatPt(liveNative.y0)}) → (${formatPt(liveNative.x1)}, ${formatPt(liveNative.y1)})` },
            { text: `${formatPt(liveNative.w)} × ${formatPt(liveNative.h)} pt` }
          ]);
          return;
        }

        // If dragging a marquee / selection box (e.g. Select Copy/Move), show Initial -> Final coordinates
        if (isPointerDragging && activeDragStartPdf && activeDragStartPdf.pageIndex === pt.pageIndex) {
          const dx = Math.abs(pt.x - activeDragStartPdf.x);
          const dy = Math.abs(pt.y - activeDragStartPdf.y);
          if (dx >= 4 || dy >= 4) {
            updateTelemetryDisplay([
              { text: `Selection (${formatPt(activeDragStartPdf.x)}, ${formatPt(activeDragStartPdf.y)}) → (${formatPt(pt.x)}, ${formatPt(pt.y)})` },
              { text: `${formatPt(dx)} × ${formatPt(dy)} pt` }
            ]);
            return;
          }
        }
      }, true);

      window.addEventListener('mouseup', () => {
        isPointerDragging = false;
        activeDragStartPdf = null;
        setTimeout(() => updateTelemetryDisplay(), 30);
      });
    }

    // Keep status bar synced immediately whenever text selection changes or is deselected
    document.addEventListener('selectionchange', () => scheduleTelemetrySync());
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') setTimeout(() => updateTelemetryDisplay(), 30);
    });

    // Track scroll inside viewport to update active page & word count cleanly
    const viewport = document.getElementById('viewport');
    if (viewport) {
      viewport.addEventListener('scroll', () => scheduleSync(false), { passive: true });
    }

    // Lightweight periodic sync (catches top-bar zoom, View menu two-page toggle, doc load/close, edits)
    setInterval(() => syncAll(false), 600);
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    syncAll(false);
  });

  global.WordStatusBar = {
    refresh(forceWords = true) {
      if (forceWords) wordCountCache.clear();
      syncAll(forceWords);
    },
    refreshSelection: scheduleTelemetrySync,
    setTelemetry: updateTelemetryDisplay
  };
})(window);
