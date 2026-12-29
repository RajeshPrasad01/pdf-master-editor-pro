/* ============================================================================
 * PDF Master Editor Pro — Enterprise Print Document Studio
 * Features:
 *   - Installed OS printer discovery + default printer labeling + System Print Dialog
 *   - Dynamic Live Print Preview pane when More Settings is opened (updates live
 *     on Paper Size, Layout, Pages/Sheet, Margins, Scale, Background Graphics,
 *     Selection Only, and Default/Custom Headers & Footers)
 *   - Strict bottoms-up validation with inline red error feedback
 * ============================================================================ */
(function (global) {
  'use strict';

  const PAPER_SIZES_PT = {
    a4: [595.28, 841.89],
    letter: [612.0, 792.0],
    legal: [612.0, 1008.0],
    a3: [841.89, 1190.55],
    a5: [419.53, 595.28]
  };

  let printersLoaded = false;
  let cachedPrintersResp = null;
  let currentSheetIndex = 0;
  let previewRenderToken = 0;
  const offscreenPageCache = new Map();

  function apiEndpoint(path) {
    return typeof global._getApiEndpoint === 'function' ? global._getApiEndpoint(path) : path;
  }

  function toast(msg, type = 'info', dur = 3200) {
    if (typeof global.showToast === 'function') global.showToast(msg, type, dur);
  }

  function hasOpenDoc() {
    return Boolean(global.engine && Array.isArray(global.engine.pages) && global.engine.pages.length > 0);
  }

  function getDocFileName() {
    return (typeof global.getCurrentLoadedFileName === 'function' ? global.getCurrentLoadedFileName() : '') || 'document.pdf';
  }

  function getActivePageIdx() {
    if (typeof global.getActivePageIndex === 'function') {
      const idx = global.getActivePageIndex();
      if (typeof idx === 'number' && !isNaN(idx) && idx >= 0) return idx;
    }
    return 0;
  }

  function getActiveSelectionInfo() {
    if (global.SelectMoveTool && typeof global.SelectMoveTool.getSelection === 'function') {
      const sel = global.SelectMoveTool.getSelection();
      if (sel && sel.unionRect && typeof sel.pageIndex === 'number') {
        return {
          pageIndex: sel.pageIndex,
          rect: [sel.unionRect.x0, sel.unionRect.y0, sel.unionRect.x1, sel.unionRect.y1],
          summary: sel.summary || 'Selected region'
        };
      }
    }
    return null;
  }

  function resolveSelectedPageIndices() {
    if (!hasOpenDoc()) return [];
    const total = global.engine.pages.length;
    const selOnly = Boolean(document.getElementById('pr-opt-selection')?.checked);
    const selInfo = getActiveSelectionInfo();
    if (selOnly && selInfo) {
      return [Math.max(0, Math.min(total - 1, selInfo.pageIndex))];
    }
    const mode = document.getElementById('pr-pages-mode')?.value || 'all';
    if (mode === 'current') {
      return [Math.max(0, Math.min(total - 1, getActivePageIdx()))];
    }
    if (mode === 'odd') {
      const out = [];
      for (let i = 0; i < total; i += 2) out.push(i);
      return out;
    }
    if (mode === 'even') {
      const out = [];
      for (let i = 1; i < total; i += 2) out.push(i);
      return out;
    }
    if (mode === 'custom') {
      const raw = String(document.getElementById('pr-custom-pages')?.value || '').trim();
      if (!raw) return [];
      if (raw.toLowerCase() === 'all') return Array.from({ length: total }, (_, i) => i);
      if (/[^0-9,\s;-]/.test(raw)) return [];
      const seen = new Set();
      const out = [];
      for (const part of raw.split(/[,\s;]+/).filter(Boolean)) {
        if (part.includes('-')) {
          const [aRaw, bRaw] = part.split('-', 2);
          const a = parseInt(aRaw, 10);
          const b = parseInt(bRaw, 10);
          if (!isNaN(a) && !isNaN(b)) {
            const step = a <= b ? 1 : -1;
            for (let pg = a; step > 0 ? pg <= b : pg >= b; pg += step) {
              if (pg >= 1 && pg <= total && !seen.has(pg - 1)) {
                seen.add(pg - 1);
                out.push(pg - 1);
              }
            }
          }
        } else {
          const pg = parseInt(part, 10);
          if (!isNaN(pg) && pg >= 1 && pg <= total && !seen.has(pg - 1)) {
            seen.add(pg - 1);
            out.push(pg - 1);
          }
        }
      }
      return out;
    }
    return Array.from({ length: total }, (_, i) => i);
  }

  function getNupGrid(pps) {
    const map = { 1: [1, 1], 2: [2, 1], 4: [2, 2], 6: [3, 2], 9: [3, 3] };
    return map[pps] || [1, 1];
  }

  function getHfMode() {
    const checked = document.querySelector('input[name="pr-hf-mode"]:checked');
    return checked ? checked.value : 'default';
  }

  function formatHfLine(template, sheetNum, totalSheets, pps) {
    const fname = getDocFileName().slice(0, 64);
    const dateStr = new Date().toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
    return String(template || '')
      .replace(/\{filename\}/gi, fname)
      .replace(/\{date\}/gi, dateStr)
      .replace(/\{page\}/gi, String(sheetNum))
      .replace(/\{total\}/gi, String(totalSheets))
      .replace(/\{sheet\}/gi, String(sheetNum))
      .replace(/\{unit\}/gi, pps > 1 ? 'Sheet' : 'Page');
  }

  function getEffectiveHeaderFooter(sheetNum, totalSheets, pps) {
    const fname = getDocFileName().slice(0, 64);
    const dateStr = new Date().toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
    const defaultHeaderLeft = fname;
    const defaultHeaderRight = dateStr;
    const defaultFooter = pps > 1 ? `Sheet ${sheetNum} of ${totalSheets}` : `Page ${sheetNum} of ${totalSheets}`;

    if (getHfMode() === 'custom') {
      const rawH = (document.getElementById('pr-custom-header')?.value || '').trim();
      const rawF = (document.getElementById('pr-custom-footer')?.value || '').trim();
      const clean = (s) => (global.PdfInputValidator ? global.PdfInputValidator.sanitizeText(s, 120) : s.slice(0, 120));
      return {
        isCustom: true,
        headerLeft: rawH ? formatHfLine(clean(rawH), sheetNum, totalSheets, pps) : defaultHeaderLeft,
        headerRight: rawH ? '' : defaultHeaderRight,
        footerCenter: rawF ? formatHfLine(clean(rawF), sheetNum, totalSheets, pps) : defaultFooter
      };
    }
    return {
      isCustom: false,
      headerLeft: defaultHeaderLeft,
      headerRight: defaultHeaderRight,
      footerCenter: defaultFooter
    };
  }

  function updateHfPreviewBox() {
    const indices = resolveSelectedPageIndices();
    const pps = parseInt(document.getElementById('pr-pages-per-sheet')?.value || '1', 10) || 1;
    const totalSheets = Math.max(1, Math.ceil(Math.max(1, indices.length) / pps));
    const hf = getEffectiveHeaderFooter(Math.min(currentSheetIndex + 1, totalSheets), totalSheets, pps);
    const hEl = document.getElementById('pr-hf-prev-h');
    const fEl = document.getElementById('pr-hf-prev-f');
    if (hEl) {
      hEl.textContent = hf.headerRight ? `${hf.headerLeft}  |  ${hf.headerRight}` : hf.headerLeft;
    }
    if (fEl) {
      fEl.textContent = hf.footerCenter;
    }
  }

  function updatePrintSummaryBadge() {
    const badge = document.getElementById('pr-pages-badge');
    const moreSum = document.getElementById('pr-more-summary');
    const total = hasOpenDoc() ? global.engine.pages.length : 0;
    const indices = resolveSelectedPageIndices();
    const pageCount = indices.length;
    const pps = parseInt(document.getElementById('pr-pages-per-sheet')?.value || '1', 10) || 1;
    const selOnly = Boolean(document.getElementById('pr-opt-selection')?.checked);
    const copiesRaw = parseInt(document.getElementById('pr-copies')?.value || '1', 10);
    const copies = (!isNaN(copiesRaw) && copiesRaw >= 1 && copiesRaw <= 50) ? copiesRaw : 1;

    const sheetsPerCopy = pageCount > 0 ? Math.ceil(pageCount / pps) : 0;
    const totalSheets = sheetsPerCopy * copies;

    if (badge) {
      if (selOnly) {
        const sel = getActiveSelectionInfo();
        const pgTxt = sel ? `Page ${sel.pageIndex + 1}` : 'Active Selection';
        badge.textContent = `Printing Selection (${pgTxt}) — ${totalSheets} sheet${totalSheets === 1 ? '' : 's'}`;
      } else if (pageCount === 0) {
        badge.textContent = '0 pages selected';
      } else if (pps > 1 || copies > 1) {
        badge.textContent = `Printing ${pageCount} of ${total} page${total === 1 ? '' : 's'} (${totalSheets} sheet${totalSheets === 1 ? '' : 's'})`;
      } else {
        badge.textContent = `Printing ${pageCount} of ${total} page${total === 1 ? '' : 's'}`;
      }
    }

    if (moreSum) {
      const paperTxt = (document.getElementById('pr-paper-size')?.value || 'a4').toUpperCase();
      const scaleMode = document.getElementById('pr-scale-mode')?.value || 'fit';
      const scaleTxt = scaleMode === 'custom'
        ? `${document.getElementById('pr-custom-scale-pct')?.value || 100}%`
        : (scaleMode === 'actual' ? '100%' : 'Fit');
      moreSum.textContent = `${paperTxt}, ${pps} per sheet, ${scaleTxt}`;
    }

    updateHfPreviewBox();
    schedulePreviewRender();
  }

  async function getPageBitmapForPreview(pageIdx) {
    if (!hasOpenDoc()) return null;
    const pm = global.engine.pages[pageIdx];
    if (!pm) return null;

    // Fast path: reuse already rendered PDF canvas + Fabric overlay
    const pdfCanvas = pm.pageElement ? pm.pageElement.querySelector('.pdf-canvas-layer') : null;
    if (pdfCanvas && pdfCanvas.width > 10 && pdfCanvas.height > 10) {
      const composite = document.createElement('canvas');
      composite.width = pdfCanvas.width;
      composite.height = pdfCanvas.height;
      const cctx = composite.getContext('2d');
      cctx.fillStyle = '#ffffff';
      cctx.fillRect(0, 0, composite.width, composite.height);
      cctx.drawImage(pdfCanvas, 0, 0);
      if (pm.fabricCanvas && pm.fabricCanvas.lowerCanvasEl && pm.fabricCanvas.lowerCanvasEl.width > 0) {
        cctx.drawImage(pm.fabricCanvas.lowerCanvasEl, 0, 0, composite.width, composite.height);
      }
      return { canvas: composite, widthPt: pm.width || 595.28, heightPt: pm.height || 841.89 };
    }

    // Fallback: render offscreen via PDF.js for evicted/unrendered pages
    const cacheKey = `${pageIdx}_${pm.width}_${pm.height}`;
    if (offscreenPageCache.has(cacheKey)) return offscreenPageCache.get(cacheKey);
    try {
      if (typeof global.engine.getPDFJSPage === 'function') {
        const pdfPage = await global.engine.getPDFJSPage(pm);
        if (pdfPage) {
          const vp = pdfPage.getViewport({ scale: 0.75 });
          const c = document.createElement('canvas');
          c.width = Math.max(1, Math.round(vp.width));
          c.height = Math.max(1, Math.round(vp.height));
          const ctx = c.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, c.width, c.height);
          await pdfPage.render({ canvasContext: ctx, viewport: vp }).promise;
          const entry = { canvas: c, widthPt: pm.width || vp.width / 0.75, heightPt: pm.height || vp.height / 0.75 };
          if (offscreenPageCache.size > 24) offscreenPageCache.clear();
          offscreenPageCache.set(cacheKey, entry);
          return entry;
        }
      }
    } catch (_) {}

    // Styled blank fallback
    const blank = document.createElement('canvas');
    blank.width = 300;
    blank.height = 424;
    const bctx = blank.getContext('2d');
    bctx.fillStyle = '#ffffff';
    bctx.fillRect(0, 0, blank.width, blank.height);
    return { canvas: blank, widthPt: pm.width || 595.28, heightPt: pm.height || 841.89 };
  }

  let previewTimer = null;
  function schedulePreviewRender() {
    const pane = document.getElementById('pr-preview-pane');
    if (!pane || pane.style.display === 'none') return;
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = setTimeout(() => renderPrintPreviewSheet(), 45);
  }

  async function renderPrintPreviewSheet() {
    const pane = document.getElementById('pr-preview-pane');
    const canvas = document.getElementById('pr-preview-canvas');
    const counter = document.getElementById('pr-sheet-counter');
    const metaEl = document.getElementById('pr-preview-meta');
    const prevBtn = document.getElementById('pr-prev-sheet');
    const nextBtn = document.getElementById('pr-next-sheet');
    if (!pane || pane.style.display === 'none' || !canvas) return;

    const myToken = ++previewRenderToken;
    const indices = resolveSelectedPageIndices();
    const pps = parseInt(document.getElementById('pr-pages-per-sheet')?.value || '1', 10) || 1;
    const sheetChunks = [];
    for (let i = 0; i < indices.length; i += pps) {
      sheetChunks.push(indices.slice(i, i + pps));
    }

    const totalSheets = sheetChunks.length;
    if (currentSheetIndex >= totalSheets) currentSheetIndex = Math.max(0, totalSheets - 1);
    if (counter) counter.textContent = totalSheets > 0 ? `Sheet ${currentSheetIndex + 1} / ${totalSheets}` : 'No pages';
    if (prevBtn) prevBtn.disabled = currentSheetIndex <= 0;
    if (nextBtn) nextBtn.disabled = currentSheetIndex >= totalSheets - 1;

    const ctx = canvas.getContext('2d');
    if (totalSheets === 0) {
      canvas.width = 340;
      canvas.height = 420;
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = '#64748b';
      ctx.font = '600 13px Inter, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('Enter valid page numbers to preview', canvas.width / 2, canvas.height / 2);
      if (metaEl) metaEl.textContent = '0 pages selected';
      return;
    }

    const chunk = sheetChunks[currentSheetIndex];
    const bitmaps = await Promise.all(chunk.map((pIdx) => getPageBitmapForPreview(pIdx)));
    if (myToken !== previewRenderToken) return;

    const firstMeta = bitmaps[0] || { widthPt: 595.28, heightPt: 841.89 };
    const paperKey = (document.getElementById('pr-paper-size')?.value || 'a4').toLowerCase();
    const layout = (document.getElementById('pr-layout')?.value || 'auto').toLowerCase();
    let [sw, sh] = PAPER_SIZES_PT[paperKey] ? [...PAPER_SIZES_PT[paperKey]] : [firstMeta.widthPt, firstMeta.heightPt];

    if (layout === 'landscape') {
      if (sh > sw) [sw, sh] = [sh, sw];
    } else if (layout === 'portrait') {
      if (sw > sh) [sw, sh] = [sh, sw];
    } else {
      if (pps === 2 || pps === 6) {
        if (sh > sw) [sw, sh] = [sh, sw];
      } else if (firstMeta.widthPt > firstMeta.heightPt && sh > sw) {
        [sw, sh] = [sh, sw];
      }
    }

    const maxW = 360;
    const maxH = 445;
    const viewScale = Math.min(maxW / sw, maxH / sh);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const cssW = Math.max(160, Math.round(sw * viewScale));
    const cssH = Math.max(160, Math.round(sh * viewScale));
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    canvas.style.width = `${cssW}px`;
    canvas.style.height = `${cssH}px`;

    ctx.save();
    ctx.scale(dpr * viewScale, dpr * viewScale);

    // Crisp white paper sheet
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, sw, sh);

    const marginMode = (document.getElementById('pr-margins')?.value || 'default').toLowerCase();
    const customMmRaw = parseFloat(document.getElementById('pr-custom-margin-mm')?.value || '12');
    const customMm = Number.isFinite(customMmRaw) ? Math.max(0, Math.min(60, customMmRaw)) : 12;
    const showHf = Boolean(document.getElementById('pr-opt-hf')?.checked);
    let mPt = 18;
    if (marginMode === 'none') mPt = 0;
    else if (marginMode === 'minimum') mPt = 14;
    else if (marginMode === 'custom') mPt = customMm * 72 / 25.4;
    else mPt = (pps > 1 || showHf) ? 28 : 18;

    const hfBand = showHf ? 20 : 0;
    const usableX0 = mPt;
    const usableY0 = mPt + hfBand;
    const usableX1 = Math.max(usableX0 + 40, sw - mPt);
    const usableY1 = Math.max(usableY0 + 40, sh - mPt - hfBand);
    const usableW = usableX1 - usableX0;
    const usableH = usableY1 - usableY0;

    // Subtle dashed printable-margin guide
    if (mPt > 0) {
      ctx.save();
      ctx.strokeStyle = 'rgba(148, 163, 184, 0.35)';
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 0.8;
      ctx.strokeRect(usableX0, usableY0, usableW, usableH);
      ctx.restore();
    }

    const [cols, rows] = getNupGrid(pps);
    const gutter = pps > 1 ? 10 : 0;
    const cellW = Math.max(20, (usableW - gutter * (cols - 1)) / cols);
    const cellH = Math.max(20, (usableH - gutter * (rows - 1)) / rows);

    const scaleMode = (document.getElementById('pr-scale-mode')?.value || 'fit').toLowerCase();
    const customScaleRaw = parseFloat(document.getElementById('pr-custom-scale-pct')?.value || '100');
    const scalePct = (Number.isFinite(customScaleRaw) ? Math.max(25, Math.min(200, customScaleRaw)) : 100) / 100;
    const includeBg = Boolean(document.getElementById('pr-opt-bg')?.checked);
    const selOnly = Boolean(document.getElementById('pr-opt-selection')?.checked);
    const selInfo = getActiveSelectionInfo();

    for (let slot = 0; slot < chunk.length; slot++) {
      const bm = bitmaps[slot];
      if (!bm || !bm.canvas) continue;
      let sx = 0, sy = 0, swPx = bm.canvas.width, shPx = bm.canvas.height;
      let clipW = bm.widthPt, clipH = bm.heightPt;

      if (selOnly && selInfo && Array.isArray(selInfo.rect) && selInfo.rect.length === 4) {
        const [rx0, ry0, rx1, ry1] = selInfo.rect;
        const scaleX = bm.canvas.width / Math.max(1, bm.widthPt);
        const scaleY = bm.canvas.height / Math.max(1, bm.heightPt);
        sx = Math.max(0, Math.round(rx0 * scaleX));
        sy = Math.max(0, Math.round(ry0 * scaleY));
        swPx = Math.max(4, Math.min(bm.canvas.width - sx, Math.round((rx1 - rx0) * scaleX)));
        shPx = Math.max(4, Math.min(bm.canvas.height - sy, Math.round((ry1 - ry0) * scaleY)));
        clipW = Math.max(4, rx1 - rx0);
        clipH = Math.max(4, ry1 - ry0);
      }

      const rIdx = Math.floor(slot / cols);
      const cIdx = slot % cols;
      const cx0 = usableX0 + cIdx * (cellW + gutter);
      const cy0 = usableY0 + rIdx * (cellH + gutter);

      const fitScale = Math.min(cellW / Math.max(1, clipW), cellH / Math.max(1, clipH));
      let effScale = fitScale;
      if (scaleMode === 'actual') effScale = pps > 1 ? Math.min(1, fitScale) : 1;
      else if (scaleMode === 'custom') effScale = pps > 1 ? fitScale * scalePct : scalePct;

      const drawW = clipW * effScale;
      const drawH = clipH * effScale;
      const dx0 = cx0 + (cellW - drawW) * 0.5;
      const dy0 = cy0 + (cellH - drawH) * 0.5;

      ctx.save();
      ctx.beginPath();
      ctx.rect(usableX0, usableY0, usableW, usableH);
      ctx.clip();
      if (!includeBg) {
        ctx.filter = 'grayscale(100%) contrast(165%) brightness(118%)';
      }
      ctx.drawImage(bm.canvas, sx, sy, swPx, shPx, dx0, dy0, drawW, drawH);
      ctx.restore();

      if (pps > 1) {
        ctx.strokeStyle = '#cbd5e1';
        ctx.lineWidth = 0.7;
        ctx.strokeRect(dx0, dy0, drawW, drawH);
      }
    }

    // Live Headers & Footers overlay
    if (showHf) {
      const hf = getEffectiveHeaderFooter(currentSheetIndex + 1, totalSheets, pps);
      ctx.save();
      ctx.fillStyle = '#475569';
      ctx.font = '500 9px Inter, Helvetica, Arial, sans-serif';
      const topY = Math.max(12, mPt + 11);
      const botY = Math.min(sh - 8, sh - mPt - 5);
      ctx.textAlign = 'left';
      ctx.fillText(hf.headerLeft.slice(0, 72), usableX0, topY);
      if (hf.headerRight) {
        ctx.textAlign = 'right';
        ctx.fillText(hf.headerRight, usableX1, topY);
      }
      ctx.textAlign = 'center';
      ctx.fillText(hf.footerCenter.slice(0, 80), sw * 0.5, botY);
      ctx.restore();
    }

    ctx.restore();

    if (metaEl) {
      const orientLbl = sw > sh ? 'Landscape' : 'Portrait';
      const scaleLbl = scaleMode === 'custom' ? `${Math.round(scalePct * 100)}%` : (scaleMode === 'actual' ? '100%' : 'Fit');
      const bgLbl = includeBg ? 'Bg On' : 'No Bg';
      metaEl.textContent = `${paperKey.toUpperCase()} ${orientLbl} • ${pps}/sheet • ${scaleLbl} • ${marginMode} margins • ${bgLbl}`;
    }
  }

  function validatePrintInputs() {
    const V = global.PdfInputValidator;
    if (!V) return true;
    const modal = document.getElementById('modal-print-document');
    V.clearAllErrors(modal);
    const invalid = [];
    const total = hasOpenDoc() ? global.engine.pages.length : 1;

    const pagesMode = document.getElementById('pr-pages-mode')?.value || 'all';
    const selOnly = Boolean(document.getElementById('pr-opt-selection')?.checked);
    if (pagesMode === 'custom' && !selOnly) {
      const el = document.getElementById('pr-custom-pages');
      if (!V.validatePageRange(el, total, { required: true, maxLen: 120 }).ok) invalid.push(el);
    }

    const copiesEl = document.getElementById('pr-copies');
    if (copiesEl && copiesEl.offsetParent !== null) {
      if (!V.validateNumber(copiesEl, { label: 'Copies', min: 1, max: 50, integer: true }).ok) invalid.push(copiesEl);
    }

    const marginMode = document.getElementById('pr-margins')?.value || 'default';
    if (marginMode === 'custom') {
      const el = document.getElementById('pr-custom-margin-mm');
      if (!V.validateNumber(el, { label: 'Custom margin (mm)', min: 0, max: 60 }).ok) invalid.push(el);
    }

    const scaleMode = document.getElementById('pr-scale-mode')?.value || 'fit';
    if (scaleMode === 'custom') {
      const el = document.getElementById('pr-custom-scale-pct');
      if (!V.validateNumber(el, { label: 'Scale (%)', min: 25, max: 200, integer: true }).ok) invalid.push(el);
    }

    if (Boolean(document.getElementById('pr-opt-hf')?.checked) && getHfMode() === 'custom') {
      const hEl = document.getElementById('pr-custom-header');
      const fEl = document.getElementById('pr-custom-footer');
      if (!V.validateText(hEl, { label: 'Custom header', required: false, maxLen: 120 }).ok) invalid.push(hEl);
      if (!V.validateText(fEl, { label: 'Custom footer', required: false, maxLen: 120 }).ok) invalid.push(fEl);
    }

    if (invalid.length > 0) {
      try { invalid[0].focus(); } catch (_) {}
      toast('Please fix the highlighted invalid print setting(s).', 'error', 3400);
      return false;
    }
    return true;
  }

  async function loadInstalledPrinters(force = false) {
    const sel = document.getElementById('pr-printer-select');
    const hint = document.getElementById('pr-printer-hint');
    if (!sel) return;
    if (printersLoaded && !force && cachedPrintersResp) {
      populatePrinterSelect(cachedPrintersResp);
      return;
    }
    if (hint) hint.textContent = 'Discovering installed printers...';
    try {
      const hdrs = { 'Content-Type': 'application/json' };
      if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;
      const resp = await fetch(apiEndpoint('/api/print/printers'), {
        method: 'POST',
        headers: hdrs,
        body: '{}'
      });
      const data = await resp.json();
      if (resp.ok && data && data.success) {
        printersLoaded = true;
        cachedPrintersResp = data;
        populatePrinterSelect(data);
      } else {
        populatePrinterSelect({ printers: [], defaultPrinter: '' });
      }
    } catch (_) {
      populatePrinterSelect({ printers: [], defaultPrinter: '' });
    }
  }

  function populatePrinterSelect(data) {
    const sel = document.getElementById('pr-printer-select');
    const hint = document.getElementById('pr-printer-hint');
    if (!sel) return;

    const list = Array.isArray(data.printers) ? data.printers : [];
    const defName = data.defaultPrinter || '';
    sel.innerHTML = '';

    let selectedDefault = false;
    list.forEach((p) => {
      const opt = document.createElement('option');
      opt.value = p.name;
      opt.textContent = p.isDefault ? `${p.name} (Default Printer)` : p.name;
      if (p.isDefault && !selectedDefault) {
        opt.selected = true;
        selectedDefault = true;
      }
      sel.appendChild(opt);
    });

    const browserOpt = document.createElement('option');
    browserOpt.value = '__browser__';
    browserOpt.textContent = list.length > 0
      ? 'Browser / Local System Print Dialog (Choose any local printer or Save as PDF)'
      : 'Browser / Local System Print Dialog (Default)';
    if (!selectedDefault) browserOpt.selected = true;
    sel.appendChild(browserOpt);

    if (hint) {
      if (list.length > 0) {
        hint.textContent = defName
          ? `Default printer: ${defName} (${list.length} printer${list.length === 1 ? '' : 's'} detected).`
          : `${list.length} installed printer${list.length === 1 ? '' : 's'} detected.`;
      } else {
        hint.textContent = 'Uses your browser print preview to select any local printer installed on your computer.';
      }
    }
  }

  async function getPreparedPdfBase64() {
    if (!hasOpenDoc()) return null;
    if (typeof global.engine.getSynchronizedPdfBytes === 'function') {
      const buf = await global.engine.getSynchronizedPdfBytes();
      if (buf) return global.engine.arrayBufferToBase64(buf);
    }
    const bytes = await global.engine.exportPDF({ skipReEncryption: true });
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    let bin = '';
    for (let i = 0; i < u8.length; i += 0x8000) {
      bin += String.fromCharCode.apply(null, u8.subarray(i, Math.min(i + 0x8000, u8.length)));
    }
    return btoa(bin);
  }

  function printPdfBytesViaBrowser(pdfB64) {
    const bin = atob(pdfB64);
    const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    const blob = new Blob([u8], { type: 'application/pdf' });
    const url = URL.createObjectURL(blob);

    const oldFrame = document.getElementById('pdfeditor-hidden-print-frame');
    if (oldFrame) oldFrame.remove();

    const iframe = document.createElement('iframe');
    iframe.id = 'pdfeditor-hidden-print-frame';
    iframe.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0;opacity:0;pointer-events:none;';
    iframe.src = url;
    document.body.appendChild(iframe);

    let triggered = false;
    const triggerPrint = () => {
      if (triggered) return;
      triggered = true;
      try {
        iframe.contentWindow.focus();
        iframe.contentWindow.print();
      } catch (_) {
        window.open(url, '_blank', 'noopener');
      }
      setTimeout(() => {
        try { URL.revokeObjectURL(url); } catch (_) {}
      }, 60000);
    };

    iframe.onload = () => setTimeout(triggerPrint, 280);
    setTimeout(triggerPrint, 1800);
  }

  async function executePrint() {
    if (!hasOpenDoc()) {
      toast('Open a PDF document first to print.', 'warning', 2800);
      return;
    }

    if (!validatePrintInputs()) return;

    const pagesMode = document.getElementById('pr-pages-mode')?.value || 'all';
    const customPages = (document.getElementById('pr-custom-pages')?.value || '').trim();
    const selectionOnly = Boolean(document.getElementById('pr-opt-selection')?.checked);
    const selInfo = getActiveSelectionInfo();

    if (selectionOnly && !selInfo) {
      toast('No active selection found. Use Select (Copy/Move) to select a region first, or uncheck Selection only.', 'warning', 3800);
      return;
    }

    const btn = document.getElementById('btn-run-print-document');
    if (btn) { btn.disabled = true; btn.textContent = 'Preparing Print...'; }
    try {
      const pdfB64 = await getPreparedPdfBase64();
      if (!pdfB64) throw new Error('Unable to read current PDF bytes.');

      const printerName = document.getElementById('pr-printer-select')?.value || '__browser__';
      const hfEnabled = Boolean(document.getElementById('pr-opt-hf')?.checked);
      const hfMode = getHfMode();
      const customHeader = hfEnabled && hfMode === 'custom'
        ? (document.getElementById('pr-custom-header')?.value || '').trim()
        : '';
      const customFooter = hfEnabled && hfMode === 'custom'
        ? (document.getElementById('pr-custom-footer')?.value || '').trim()
        : '';

      const payload = {
        pdf_base64: pdfB64,
        filename: getDocFileName(),
        password: (global.engine.docSecurity && global.engine.docSecurity.currentPassword) || null,
        printerName,
        directPrint: printerName !== '__browser__',
        pagesMode,
        customPages,
        currentPage: getActivePageIdx(),
        layout: document.getElementById('pr-layout')?.value || 'auto',
        paperSize: document.getElementById('pr-paper-size')?.value || 'a4',
        pagesPerSheet: parseInt(document.getElementById('pr-pages-per-sheet')?.value || '1', 10) || 1,
        margins: document.getElementById('pr-margins')?.value || 'default',
        customMarginMm: parseFloat(document.getElementById('pr-custom-margin-mm')?.value || '12'),
        scaleMode: document.getElementById('pr-scale-mode')?.value || 'fit',
        scalePercent: parseFloat(document.getElementById('pr-custom-scale-pct')?.value || '100'),
        copies: Math.max(1, parseInt(document.getElementById('pr-copies')?.value || '1', 10) || 1),
        headersFooters: hfEnabled,
        hfMode,
        customHeader,
        customFooter,
        backgroundGraphics: Boolean(document.getElementById('pr-opt-bg')?.checked),
        selectionOnly,
        selectionRect: selInfo ? selInfo.rect : null,
        selectionPageIndex: selInfo ? selInfo.pageIndex : getActivePageIdx()
      };

      const hdrs = { 'Content-Type': 'application/json' };
      if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;

      const resp = await fetch(apiEndpoint('/api/print/prepare'), {
        method: 'POST',
        headers: hdrs,
        body: JSON.stringify(payload)
      });
      const data = await resp.json();
      if (!resp.ok || !data.success || !data.pdfBase64) {
        throw new Error((data && data.error) || `Print preparation failed (${resp.status})`);
      }

      const modal = document.getElementById('modal-print-document');
      if (modal) modal.classList.remove('active');

      if (data.directPrinted) {
        toast(data.directNote || `Sent ${data.sheetCount} sheet(s) to ${printerName}!`, 'success', 4200);
      } else {
        printPdfBytesViaBrowser(data.pdfBase64);
        toast(`Print preview ready (${data.selectedPageCount} page${data.selectedPageCount === 1 ? '' : 's'}, ${data.sheetCount} sheet${data.sheetCount === 1 ? '' : 's'}).`, 'success', 3400);
      }
    } catch (err) {
      toast(`Print error: ${err.message}`, 'error', 4200);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Print'; }
    }
  }

  function setMoreSettingsExpanded(expanded) {
    const moreBtn = document.getElementById('btn-pr-toggle-more');
    const morePanel = document.getElementById('pr-more-panel');
    const previewPane = document.getElementById('pr-preview-pane');
    const card = document.getElementById('pr-modal-card');
    if (morePanel) morePanel.style.display = expanded ? 'block' : 'none';
    if (previewPane) previewPane.style.display = expanded ? 'flex' : 'none';
    if (card) card.classList.toggle('pr-expanded', expanded);
    if (moreBtn) {
      moreBtn.setAttribute('aria-expanded', String(expanded));
      moreBtn.classList.toggle('is-open', expanded);
    }
    if (expanded) {
      currentSheetIndex = 0;
      schedulePreviewRender();
    }
  }

  function openPrintModal() {
    if (!hasOpenDoc()) {
      toast('Open a PDF document first to print.', 'warning', 2600);
      return;
    }
    const modal = document.getElementById('modal-print-document');
    if (!modal) return;
    if (global.PdfInputValidator) global.PdfInputValidator.clearAllErrors(modal);

    offscreenPageCache.clear();
    currentSheetIndex = 0;
    const fname = getDocFileName();
    const sub = document.getElementById('pr-doc-subtitle');
    if (sub) sub.textContent = `${fname} (${global.engine.pages.length} total pages)`;

    const selInfo = getActiveSelectionInfo();
    const selChk = document.getElementById('pr-opt-selection');
    const selHint = document.getElementById('pr-opt-sel-hint');
    if (selChk) {
      selChk.disabled = !selInfo;
      if (!selInfo) selChk.checked = false;
    }
    if (selHint) {
      selHint.textContent = selInfo
        ? `(Page ${selInfo.pageIndex + 1} — ${selInfo.summary})`
        : '(select a region first)';
    }

    updatePrintSummaryBadge();
    // Close any open top dropdown menu (e.g. File) so it never lingers behind the Print modal
    document.querySelectorAll('.pro-menu-anchor.open, .pro-dropdown-panel.open').forEach((el) => el.classList.remove('open'));
    document.querySelectorAll('.pro-menu-trigger[aria-expanded="true"]').forEach((el) => el.setAttribute('aria-expanded', 'false'));
    modal.classList.add('active');
    loadInstalledPrinters(false);
    const moreOpen = document.getElementById('pr-more-panel')?.style.display !== 'none';
    if (moreOpen) schedulePreviewRender();
  }

  function bindPrintModalEvents() {
    document.getElementById('btn-menu-print')?.addEventListener('click', () => openPrintModal());
    document.getElementById('btn-run-print-document')?.addEventListener('click', () => executePrint());

    const pagesSel = document.getElementById('pr-pages-mode');
    const customWrap = document.getElementById('pr-custom-pages-wrap');
    pagesSel?.addEventListener('change', () => {
      if (customWrap) customWrap.style.display = (pagesSel.value === 'custom') ? 'block' : 'none';
      currentSheetIndex = 0;
      updatePrintSummaryBadge();
    });

    const liveControls = [
      ['pr-custom-pages', 'input'],
      ['pr-layout', 'change'],
      ['pr-paper-size', 'change'],
      ['pr-pages-per-sheet', 'change'],
      ['pr-copies', 'input'],
      ['pr-margins', 'change'],
      ['pr-custom-margin-mm', 'input'],
      ['pr-scale-mode', 'change'],
      ['pr-custom-scale-pct', 'input'],
      ['pr-opt-bg', 'change'],
      ['pr-opt-selection', 'change'],
      ['pr-custom-header', 'input'],
      ['pr-custom-footer', 'input']
    ];
    liveControls.forEach(([id, evt]) => {
      document.getElementById(id)?.addEventListener(evt, () => updatePrintSummaryBadge());
    });

    const marginSel = document.getElementById('pr-margins');
    const marginCustom = document.getElementById('pr-custom-margin-mm');
    marginSel?.addEventListener('change', () => {
      if (marginCustom) marginCustom.style.display = (marginSel.value === 'custom') ? 'block' : 'none';
      schedulePreviewRender();
    });

    const scaleSel = document.getElementById('pr-scale-mode');
    const scaleCustom = document.getElementById('pr-custom-scale-pct');
    scaleSel?.addEventListener('change', () => {
      if (scaleCustom) scaleCustom.style.display = (scaleSel.value === 'custom') ? 'block' : 'none';
      updatePrintSummaryBadge();
    });

    const hfChk = document.getElementById('pr-opt-hf');
    const hfWrap = document.getElementById('pr-hf-config-wrap');
    const hfCustomFields = document.getElementById('pr-hf-custom-fields');
    hfChk?.addEventListener('change', () => {
      if (hfWrap) hfWrap.style.display = hfChk.checked ? 'flex' : 'none';
      updatePrintSummaryBadge();
    });
    document.querySelectorAll('input[name="pr-hf-mode"]').forEach((r) => {
      r.addEventListener('change', () => {
        if (hfCustomFields) hfCustomFields.style.display = (getHfMode() === 'custom') ? 'flex' : 'none';
        updatePrintSummaryBadge();
      });
    });

    // Sheet preview pager
    document.getElementById('pr-prev-sheet')?.addEventListener('click', () => {
      if (currentSheetIndex > 0) {
        currentSheetIndex--;
        updateHfPreviewBox();
        renderPrintPreviewSheet();
      }
    });
    document.getElementById('pr-next-sheet')?.addEventListener('click', () => {
      currentSheetIndex++;
      updateHfPreviewBox();
      renderPrintPreviewSheet();
    });

    // Collapsible More Settings toggle -> expands modal & opens left Live Print Preview
    const moreBtn = document.getElementById('btn-pr-toggle-more');
    moreBtn?.addEventListener('click', () => {
      const currentlyOpen = document.getElementById('pr-more-panel')?.style.display !== 'none';
      setMoreSettingsExpanded(!currentlyOpen);
    });

    // Global Ctrl+P shortcut -> Print Document Studio + Escape to close Print modal cleanly
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        const modal = document.getElementById('modal-print-document');
        if (modal && modal.classList.contains('active')) {
          e.preventDefault();
          e.stopPropagation();
          modal.classList.remove('active');
          return;
        }
      }
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && (e.key === 'p' || e.key === 'P')) {
        if (!hasOpenDoc()) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        openPrintModal();
      }
    }, true);
  }

  document.addEventListener('DOMContentLoaded', bindPrintModalEvents);

  global.PrintStudio = {
    open: openPrintModal,
    refreshPrinters: () => loadInstalledPrinters(true),
    refreshPreview: () => schedulePreviewRender()
  };
})(window);
