/**
 * High-ROI Local-First PDF Suite Frontend Controller
 * Orchestrates:
 *   - Multi-Format Office/HTML/MD/TXT/Images -> PDF + Mixed Merge
 *   - Export PDF -> PowerPoint (.pptx)
 *   - Dynamic OCR Language Picker
 *   - Compression Size Breakdown Bar & PDF/A-2b Archival Export
 *   - Legal Bates Numbering
 *   - Detect & Remove Blank Pages
 *   - Search & Local PII Auto-Redaction (Luhn / Verhoeff)
 *   - 1-Click Auto-Detect Form Fields
 *   - In-Place Embedded Image Replace & Interactive Visual Crop
 */
(function () {
  'use strict';

  function cfApi() {
    return window.CommercialFeatures || {};
  }

  function apiUrl(endpoint) {
    return typeof window._getApiEndpoint === 'function' ? window._getApiEndpoint(endpoint) : endpoint;
  }

  function toast(msg, type = 'info', ms = 3200) {
    if (typeof window.showToast === 'function') window.showToast(msg, type, ms);
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function getActivePageIdx() {
    if (typeof window.getActivePageIndex === 'function') return window.getActivePageIndex();
    return (typeof window.activePageIndex === 'number' && window.activePageIndex >= 0) ? window.activePageIndex : 0;
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || '');
        const b64 = res.includes(',') ? res.split(',')[1] : res;
        resolve(b64);
      };
      reader.onerror = () => reject(new Error('Failed to read ' + file.name));
      reader.readAsDataURL(file);
    });
  }

  // 1. Dynamic OCR Installed Language Discovery
  async function loadOcrLanguages() {
    const sel = document.getElementById('ocr-language');
    const hint = document.getElementById('ocr-lang-hint');
    if (!sel) return;
    try {
      const res = await fetch(apiUrl('/api/ocr/languages'));
      const data = await res.json();
      if (!data || !data.success || !Array.isArray(data.languages) || !data.languages.length) return;
      const prev = sel.value || 'eng';
      sel.innerHTML = '';
      for (const lg of data.languages) {
        const opt = document.createElement('option');
        opt.value = lg.code;
        opt.textContent = lg.label || lg.code;
        sel.appendChild(opt);
      }
      if (Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
      if (hint) {
        hint.textContent = `${data.languages.length} offline OCR language(s) ready.`;
        hint.style.display = 'block';
      }
    } catch (_) {}
  }

  // 2. Live File Size Breakdown Inside Compression Modal
  async function refreshCompressionBreakdown() {
    const card = document.getElementById('compress-breakdown-card');
    if (!card || !cfApi().getCurrentPdfBase64AndBuffer) return;
    try {
      const snap = await cfApi().getCurrentPdfBase64AndBuffer();
      if (!snap || !snap.base64) return;
      const data = await cfApi().postJson('/api/compress/analyze', {
        pdf_base64: snap.base64,
        password: cfApi().getDocPassword ? cfApi().getDocPassword() : null
      });
      if (!data || !data.success) return;
      const imgP = Number(data.imagesPct || 0);
      const fntP = Number(data.fontsPct || 0);
      const strP = Math.max(0, Number((100 - imgP - fntP).toFixed(1)));
      const setW = (id, v) => { const el = document.getElementById(id); if (el) el.style.width = `${v}%`; };
      const setT = (id, t) => { const el = document.getElementById(id); if (el) el.textContent = t; };
      setW('compress-bd-seg-img', imgP);
      setW('compress-bd-seg-fnt', fntP);
      setW('compress-bd-seg-str', strP);
      setT('compress-bd-img-pct', `${imgP}%`);
      setT('compress-bd-fnt-pct', `${fntP}%`);
      setT('compress-bd-str-pct', `${strP}%`);
      setT('compress-bd-counts', `${data.imageCount || 0} img · ${data.fontCount || 0} font`);
      setT('compress-bd-tip', data.recommendation || '');
      card.style.display = 'block';
    } catch (_) {}
  }

  // 3. Multi-Format Creation (Office / HTML / MD / TXT / Images -> PDF)
  function initOfficeToPdfModal() {
    let queuedFiles = [];
    let focusedFile = null; // When set, shows enlarged single-doc preview in stage
    let isConverting = false;
    const previewCache = new WeakMap(); // File -> Map<settingsKey, Promise<{ kind, src?, text?, pageCount? }>>

    const modalEl = document.getElementById('modal-office-to-pdf');
    const dropzone = document.getElementById('office-to-pdf-dropzone');
    const emptyWrap = document.getElementById('office-dropzone-empty');
    const previewWrap = document.getElementById('office-dropzone-preview');
    const previewExtEl = document.getElementById('office-preview-ext');
    const previewNameEl = document.getElementById('office-preview-name');
    const previewMetaEl = document.getElementById('office-preview-meta');
    const previewStage = document.getElementById('office-preview-stage');
    const previewHintEl = document.getElementById('office-preview-hint');
    const btnBackGrid = document.getElementById('btn-office-back-grid');
    const fileInput = document.getElementById('office-to-pdf-input');
    const listEl = document.getElementById('office-file-list');
    const summaryEl = document.getElementById('office-to-pdf-summary');
    const btnOpen = document.getElementById('btn-office-open-pdf');
    const btnDl = document.getElementById('btn-office-download-pdf');
    const badgeEl = document.getElementById('office-to-pdf-engine-badge');
    const insertWrap = document.getElementById('office-insert-options-wrap');
    const insertCurLabel = document.getElementById('office-insert-cur-label');
    const customPageWrap = document.getElementById('office-insert-custom-wrap');
    const customPageInput = document.getElementById('office-insert-custom-page');
    const customPageHint = document.getElementById('office-insert-custom-hint');

    const hasOpenPdf = () => Boolean(window.engine && Array.isArray(window.engine.pages) && window.engine.pages.length > 0);
    const fileExtOf = (f) => (f && f.name && f.name.includes('.') ? f.name.split('.').pop() : 'FILE').toUpperCase();

    const getSelectedInsertMode = () => {
      if (!hasOpenPdf()) return 'new';
      const checked = document.querySelector('input[name="office-insert-mode"]:checked');
      return checked ? checked.value : 'current';
    };

    const syncInsertControls = () => {
      const openDoc = hasOpenPdf();
      const totalPg = openDoc ? window.engine.pages.length : 0;
      const curPg = Math.min(totalPg, getActivePageIdx() + 1);
      if (insertWrap) insertWrap.style.display = openDoc ? 'flex' : 'none';
      if (insertCurLabel && openDoc) {
        insertCurLabel.textContent = `Current Location (after Page ${curPg})`;
      }
      if (customPageHint && openDoc) {
        customPageHint.textContent = `Single page number only (1–${totalPg + 1})`;
      }
      const mode = getSelectedInsertMode();
      if (customPageWrap) customPageWrap.style.display = (openDoc && mode === 'custom') ? 'flex' : 'none';
      if (btnOpen) {
        btnOpen.textContent = (openDoc && mode !== 'new')
          ? 'Convert & Insert into Document'
          : 'Create & Open in Editor';
      }
    };

    document.querySelectorAll('input[name="office-insert-mode"]').forEach((rad) => {
      rad.addEventListener('change', () => {
        if (window.PdfInputValidator && customPageInput) window.PdfInputValidator.clearError(customPageInput);
        syncInsertControls();
      });
    });

    const loadPreviewForFile = (file) => {
      const pageSize = document.getElementById('office-page-size')?.value || 'A4';
      const orientation = document.getElementById('office-orientation')?.value || 'auto';
      const cacheKey = `${pageSize}|${orientation}`;
      let fileMap = previewCache.get(file);
      if (!fileMap) {
        fileMap = new Map();
        previewCache.set(file, fileMap);
      }
      if (fileMap.has(cacheKey)) return fileMap.get(cacheKey);
      const lowerExt = fileExtOf(file).toLowerCase();
      const prom = (async () => {
        if (['png', 'jpg', 'jpeg', 'webp', 'bmp', 'gif'].includes(lowerExt)) {
          const dataUrl = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || ''));
            reader.onerror = () => resolve('');
            reader.readAsDataURL(file);
          });
          return dataUrl ? { kind: 'img', src: dataUrl, pageCount: 1 } : { kind: 'msg', text: file.name };
        }
        if (['txt', 'md', 'csv'].includes(lowerExt)) {
          try {
            const snippet = (await file.slice(0, 1600).text()).trim().slice(0, 520);
            return { kind: 'text', text: snippet || '(Empty text file)', pageCount: 1 };
          } catch (_) {}
        }
        try {
          const b64 = await readFileAsBase64(file);
          const data = await cfApi().postJson('/api/convert/preview', {
            name: file.name,
            base64: b64,
            pageSize,
            orientation
          });
          if (data.previewImageDataUrl && (!window.PdfInputValidator || window.PdfInputValidator.isSafeImageDataUrl(data.previewImageDataUrl))) {
            return { kind: 'img', src: data.previewImageDataUrl, pageCount: data.pageCount || 1 };
          }
          if (data.textExcerpt) return { kind: 'text', text: data.textExcerpt, pageCount: data.pageCount || 1 };
        } catch (_) {}
        return { kind: 'msg', text: `${file.name} (${(file.size / 1024).toFixed(1)} KB)` };
      })();
      fileMap.set(cacheKey, prom);
      return prom;
    };

    const populateMediaContainer = (container, file) => {
      container.textContent = '';
      const loading = document.createElement('div');
      loading.style.fontSize = '10.5px';
      loading.style.color = 'var(--opt2-muted, #64748b)';
      loading.textContent = 'Preview...';
      container.appendChild(loading);
      loadPreviewForFile(file).then((info) => {
        if (!container.isConnected) return;
        container.textContent = '';
        if (info.kind === 'img' && info.src) {
          const img = document.createElement('img');
          img.src = info.src;
          img.alt = `Preview of ${file.name}`;
          container.appendChild(img);
        } else if (info.kind === 'text') {
          const pre = document.createElement('pre');
          pre.className = 'os-preview-text-snap';
          pre.textContent = info.text || '';
          container.appendChild(pre);
        } else {
          const msg = document.createElement('div');
          msg.style.fontSize = '11px';
          msg.style.color = 'var(--opt2-muted, #64748b)';
          msg.style.textAlign = 'center';
          msg.textContent = info.text || file.name;
          container.appendChild(msg);
        }
        if (focusedFile === file && previewMetaEl && info.pageCount) {
          previewMetaEl.textContent = `${(file.size / 1024).toFixed(1)} KB • ${info.pageCount} pg`;
        }
      });
    };

    const resetPreview = () => {
      focusedFile = null;
      if (dropzone) {
        dropzone.classList.remove('has-preview');
        dropzone.classList.remove('throw-out-active');
      }
      if (emptyWrap) emptyWrap.style.display = 'flex';
      if (previewWrap) previewWrap.style.display = 'none';
      if (previewStage) previewStage.textContent = '';
    };

    // FLIP helper: animates tile positions smoothly whenever order or
    const captureTileRects = () => {
      const map = new Map();
      if (!previewStage) return map;
      previewStage.querySelectorAll('.os-preview-tile').forEach((tile) => {
        const idx = parseInt(tile.dataset.tileIdx, 10);
        const f = queuedFiles[idx];
        if (f) map.set(f, tile.getBoundingClientRect());
      });
      return map;
    };

    const animateFlipTiles = (beforeRects) => {
      if (!previewStage || !beforeRects || beforeRects.size === 0) return;
      previewStage.querySelectorAll('.os-preview-tile').forEach((tile) => {
        const idx = parseInt(tile.dataset.tileIdx, 10);
        const f = queuedFiles[idx];
        const prev = f ? beforeRects.get(f) : null;
        if (!prev) return;
        const next = tile.getBoundingClientRect();
        const dx = prev.left - next.left;
        const dy = prev.top - next.top;
        if (Math.abs(dx) < 1 && Math.abs(dy) < 1) return;
        tile.style.transition = 'none';
        tile.style.transform = `translate3d(${dx}px, ${dy}px, 0)`;
        tile.getBoundingClientRect();
        tile.style.transition = 'transform 190ms cubic-bezier(0.2, 0.8, 0.2, 1)';
        tile.style.transform = '';
      });
    };

    // Smooth 60fps edge auto-scroller for long document queues
    const createEdgeAutoScroller = (scrollEl, onScrollTick) => {
      let rafId = null;
      let lastTs = 0;
      let pointerX = 0;
      let pointerY = 0;
      let active = false;

      const computeVelocity = (el, clientY) => {
        if (!el || !el.isConnected) return 0;
        const maxScroll = el.scrollHeight - el.clientHeight;
        if (maxScroll <= 1) return 0;
        const rect = el.getBoundingClientRect();
        const edgeZone = Math.min(54, Math.max(36, rect.height * 0.28));
        // Support dragging near the inner top/bottom threshold OR slightly
        const distTop = clientY - rect.top;
        const distBottom = rect.bottom - clientY;
        if (distTop < edgeZone && distTop >= -44 && el.scrollTop > 0) {
          const prox = Math.max(0, Math.min(1, (edgeZone - Math.max(0, distTop)) / edgeZone));
          return -(2.5 + 11.5 * Math.pow(prox, 1.25));
        }
        if (distBottom < edgeZone && distBottom >= -44 && el.scrollTop < maxScroll) {
          const prox = Math.max(0, Math.min(1, (edgeZone - Math.max(0, distBottom)) / edgeZone));
          return +(2.5 + 11.5 * Math.pow(prox, 1.25));
        }
        return 0;
      };

      const step = (ts) => {
        if (!active) {
          rafId = null;
          return;
        }
        const dtScale = lastTs ? Math.min(2.2, Math.max(0.4, (ts - lastTs) / 16.667)) : 1;
        lastTs = ts;
        const vel = computeVelocity(scrollEl, pointerY);
        if (Math.abs(vel) > 0.05 && scrollEl && scrollEl.isConnected) {
          const prevTop = scrollEl.scrollTop;
          scrollEl.scrollTop = Math.max(0, Math.min(scrollEl.scrollHeight - scrollEl.clientHeight, prevTop + vel * dtScale));
          if (Math.abs(scrollEl.scrollTop - prevTop) > 0.1 && typeof onScrollTick === 'function') {
            onScrollTick(pointerX, pointerY);
          }
          rafId = requestAnimationFrame(step);
        } else {
          rafId = null;
          lastTs = 0;
        }
      };

      return {
        update(clientX, clientY) {
          pointerX = clientX;
          pointerY = clientY;
          active = true;
          const vel = computeVelocity(scrollEl, clientY);
          if (Math.abs(vel) > 0.05 && rafId === null) {
            lastTs = 0;
            rafId = requestAnimationFrame(step);
          }
        },
        stop() {
          active = false;
          if (rafId !== null) {
            cancelAnimationFrame(rafId);
            rafId = null;
          }
          lastTs = 0;
        }
      };
    };

    const findTileDropTargetIdx = (cx, cy) => {
      const gridEl = previewStage ? previewStage.querySelector('.os-preview-grid') : null;
      if (!gridEl) return -1;
      const gridRect = gridEl.getBoundingClientRect();
      const relX = cx - gridRect.left;
      const relY = cy - gridRect.top;
      for (const cand of previewStage.querySelectorAll('.os-preview-tile')) {
        if (cand.classList.contains('is-dragging-src')) continue;
        const l = cand.offsetLeft;
        const t = cand.offsetTop;
        if (relX >= l && relX <= l + cand.offsetWidth && relY >= t && relY <= t + cand.offsetHeight) {
          return Number.parseInt(cand.dataset.tileIdx, 10);
        }
      }
      const stRect = previewStage.getBoundingClientRect();
      if (cy <= stRect.top + 16 && previewStage.scrollTop <= 2) return 0;
      if (cy >= stRect.bottom - 16 && previewStage.scrollTop >= previewStage.scrollHeight - previewStage.clientHeight - 2) {
        return queuedFiles.length - 1;
      }
      return -1;
    };

    const createTileDragGhost = (tile, origRect) => {
      const ghost = tile.cloneNode(true);
      ghost.classList.remove('is-dragging-src');
      ghost.classList.add('os-drag-ghost');
      ghost.style.width = `${origRect.width}px`;
      ghost.style.height = `${origRect.height}px`;
      ghost.style.left = `${origRect.left}px`;
      ghost.style.top = `${origRect.top}px`;
      const rmTag = document.createElement('div');
      rmTag.className = 'os-drag-ghost-tag';
      rmTag.textContent = 'Release to remove';
      ghost.appendChild(rmTag);
      document.body.appendChild(ghost);
      return ghost;
    };

    const isPointerOutsideDropzone = (clientX, clientY) => {
      const dzRect = dropzone ? dropzone.getBoundingClientRect() : previewStage.getBoundingClientRect();
      const pad = 20;
      return clientX < dzRect.left - pad || clientX > dzRect.right + pad || clientY < dzRect.top - pad || clientY > dzRect.bottom + pad;
    };

    const finishTileDrag = (file, dragging, isOutside) => {
      if (!dragging) {
        focusedFile = file;
        renderPreviewStage();
        renderList();
        return;
      }
      if (isOutside) {
        const snap = captureTileRects();
        const rmIdx = queuedFiles.indexOf(file);
        if (rmIdx >= 0) queuedFiles.splice(rmIdx, 1);
        if (focusedFile === file) focusedFile = null;
        renderList();
        if (queuedFiles.length > 0) renderPreviewStage(snap);
      } else {
        renderPreviewStage();
      }
    };

    const bindTileDrag = (tile, file) => {
      tile.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0) return;
        ev.stopPropagation();
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origRect = tile.getBoundingClientRect();
        let dragging = false;
        let ghost = null;
        let isOutside = false;
        let lastSwapAt = 0;

        const evaluateTileDropAt = (cx, cy) => {
          if (isConverting || queuedFiles.length <= 1 || (performance.now() - lastSwapAt) < 42) return;
          const targetIdx = findTileDropTargetIdx(cx, cy);
          const curIdx = queuedFiles.indexOf(file);
          if (targetIdx >= 0 && curIdx >= 0 && targetIdx !== curIdx) {
            lastSwapAt = performance.now();
            const snap = captureTileRects();
            queuedFiles.splice(curIdx, 1);
            queuedFiles.splice(targetIdx, 0, file);
            renderPreviewStage(snap, file);
            renderList();
          }
        };

        const scroller = createEdgeAutoScroller(previewStage, (cx, cy) => {
          if (dragging && !isOutside) evaluateTileDropAt(cx, cy);
        });

        const onMove = (mv) => {
          if (!dragging && Math.hypot(mv.clientX - startX, mv.clientY - startY) < 6) return;
          if (!dragging) {
            dragging = true;
            tile.classList.add('is-dragging-src');
            ghost = createTileDragGhost(tile, origRect);
          }
          ghost.style.transform = `translate3d(${mv.clientX - startX}px, ${mv.clientY - startY}px, 0) scale(1.04)`;
          isOutside = isPointerOutsideDropzone(mv.clientX, mv.clientY);
          ghost.classList.toggle('throw-outside', isOutside);
          if (dropzone) dropzone.classList.toggle('throw-out-active', isOutside);
          if (isOutside) {
            scroller.stop();
          } else {
            scroller.update(mv.clientX, mv.clientY);
            evaluateTileDropAt(mv.clientX, mv.clientY);
          }
        };

        const cleanupTileDrag = (commitThrowOut) => {
          scroller.stop();
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onUp);
          window.removeEventListener('pointercancel', onCancel);
          window.removeEventListener('blur', onCancel);
          if (ghost) ghost.remove();
          if (dropzone) dropzone.classList.remove('throw-out-active');
          finishTileDrag(file, dragging, commitThrowOut && !isConverting && isOutside);
        };
        const onUp = () => cleanupTileDrag(true);
        const onCancel = () => cleanupTileDrag(false);

        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', onUp);
        window.addEventListener('pointercancel', onCancel);
        window.addEventListener('blur', onCancel);
      });
    };

    const findListRowDropTargetIdx = (cy, curIdx) => {
      for (const cand of listEl.querySelectorAll('.os-file-row')) {
        const idx = Number.parseInt(cand.dataset.prevIdx, 10);
        if (Number.isNaN(idx) || idx === curIdx) continue;
        const cr = cand.getBoundingClientRect();
        if (cy >= cr.top && cy <= cr.bottom) return idx;
      }
      const lr = listEl.getBoundingClientRect();
      if (cy < lr.top + 12) return 0;
      if (cy > lr.bottom - 12) return queuedFiles.length - 1;
      return -1;
    };

    const bindListRowDrag = (row, file) => {
      row.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0 || ev.target?.closest?.('.os-file-row-rm')) return;
        ev.stopPropagation();
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origRect = row.getBoundingClientRect();
        let dragging = false;
        let ghost = null;
        let lastSwapAt = 0;

        const evaluateRowDropAt = (cy) => {
          if (isConverting || !listEl || queuedFiles.length <= 1 || (performance.now() - lastSwapAt) < 42) return;
          const curIdx = queuedFiles.indexOf(file);
          if (curIdx < 0) return;
          const targetIdx = findListRowDropTargetIdx(cy, curIdx);
          if (targetIdx >= 0 && targetIdx !== curIdx) {
            lastSwapAt = performance.now();
            const snap = captureTileRects();
            queuedFiles.splice(curIdx, 1);
            queuedFiles.splice(targetIdx, 0, file);
            renderList(file);
            renderPreviewStage(snap);
          }
        };

        const scroller = createEdgeAutoScroller(listEl, (_cx, cy) => {
          if (dragging) evaluateRowDropAt(cy);
        });

        const onMove = (mv) => {
          if (!dragging && Math.hypot(mv.clientX - startX, mv.clientY - startY) < 6) return;
          if (!dragging) {
            dragging = true;
            row.classList.add('is-dragging-row');
            ghost = row.cloneNode(true);
            ghost.classList.remove('is-dragging-row');
            ghost.classList.add('os-row-drag-ghost');
            ghost.style.width = `${origRect.width}px`;
            ghost.style.left = `${origRect.left}px`;
            ghost.style.top = `${origRect.top}px`;
            document.body.appendChild(ghost);
          }
          ghost.style.transform = `translate3d(${mv.clientX - startX}px, ${mv.clientY - startY}px, 0)`;
          scroller.update(mv.clientX, mv.clientY);
          evaluateRowDropAt(mv.clientY);
        };

        const onUp = () => {
          scroller.stop();
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onUp);
          window.removeEventListener('pointercancel', onUp);
          window.removeEventListener('blur', onUp);
          if (ghost) ghost.remove();
          if (!dragging) {
            focusedFile = (focusedFile === file && queuedFiles.length > 1) ? null : file;
          }
          renderPreviewStage();
          renderList();
        };

        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', onUp);
        window.addEventListener('pointercancel', onUp);
        window.addEventListener('blur', onUp);
      });
    };

    const setPreviewHeaderMeta = (extTxt, nameTxt, metaTxt, showBackGrid, hintTxt) => {
      if (previewExtEl) previewExtEl.textContent = extTxt;
      if (previewNameEl) previewNameEl.textContent = nameTxt;
      if (previewMetaEl) previewMetaEl.textContent = metaTxt;
      if (btnBackGrid) btnBackGrid.style.display = showBackGrid ? 'inline-flex' : 'none';
      if (previewHintEl) previewHintEl.textContent = hintTxt;
    };

    const buildPreviewTile = (f, idx, activeDragFile) => {
      const tile = document.createElement('div');
      tile.className = 'os-preview-tile';
      if (activeDragFile && f === activeDragFile) tile.classList.add('is-dragging-src');
      tile.dataset.tileIdx = String(idx);
      tile.title = `${idx + 1}. ${f.name} — Drag to reorder, drag outside to remove, or click to enlarge`;

      const numBadge = document.createElement('span');
      numBadge.className = 'os-preview-tile-num';
      numBadge.textContent = String(idx + 1);
      tile.appendChild(numBadge);

      const extBadge = document.createElement('span');
      extBadge.className = 'os-preview-tile-ext';
      extBadge.textContent = fileExtOf(f);
      tile.appendChild(extBadge);

      const media = document.createElement('div');
      media.className = 'os-preview-tile-media';
      populateMediaContainer(media, f);
      tile.appendChild(media);

      const cap = document.createElement('div');
      cap.className = 'os-preview-tile-cap';
      cap.textContent = f.name;
      tile.appendChild(cap);

      bindTileDrag(tile, f);
      return tile;
    };

    const renderPreviewStage = (flipBeforeRects = null, activeDragFile = null) => {
      if (!dropzone || !previewWrap || !previewStage) return;
      if (!queuedFiles.length) {
        resetPreview();
        return;
      }
      if (focusedFile && !queuedFiles.includes(focusedFile)) focusedFile = null;

      const prevStageScrollTop = previewStage.scrollTop;
      dropzone.classList.add('has-preview');
      if (emptyWrap) emptyWrap.style.display = 'none';
      previewWrap.style.display = 'flex';
      previewStage.textContent = '';

      if (focusedFile) {
        setPreviewHeaderMeta(
          fileExtOf(focusedFile),
          focusedFile.name,
          `${(focusedFile.size / 1024).toFixed(1)} KB`,
          queuedFiles.length > 1,
          'Enlarged preview • Click "← Grid" or another file below to switch'
        );
        const focusWrap = document.createElement('div');
        focusWrap.className = 'os-preview-focus-wrap';
        populateMediaContainer(focusWrap, focusedFile);
        previewStage.appendChild(focusWrap);
        return;
      }

      const isSingle = queuedFiles.length === 1;
      const only = queuedFiles[0];
      const totalKb = queuedFiles.reduce((s, f) => s + f.size, 0) / 1024;
      setPreviewHeaderMeta(
        isSingle ? fileExtOf(only) : `${queuedFiles.length} DOCS`,
        isSingle ? only.name : `Interactive Preview (${queuedFiles.length} files queued)`,
        isSingle ? `${(only.size / 1024).toFixed(1)} KB` : `${totalKb.toFixed(1)} KB total`,
        false,
        'Drag tiles to reorder • Drag outside box to remove • Click any file below to enlarge'
      );

      const grid = document.createElement('div');
      const colClasses = ['', 'cols-1', 'cols-2', 'cols-3'];
      grid.className = `os-preview-grid ${colClasses[queuedFiles.length] || 'cols-many'}`;
      queuedFiles.forEach((f, idx) => grid.appendChild(buildPreviewTile(f, idx, activeDragFile)));
      previewStage.appendChild(grid);

      if (prevStageScrollTop > 0) {
        previewStage.scrollTop = Math.min(prevStageScrollTop, Math.max(0, previewStage.scrollHeight - previewStage.clientHeight));
      }
      if (flipBeforeRects) animateFlipTiles(flipBeforeRects);
    };

    const renderList = (activeDragRowFile = null) => {
      if (!listEl) return;
      if (!queuedFiles.length) {
        listEl.style.display = 'none';
        listEl.textContent = '';
        resetPreview();
        if (btnOpen) btnOpen.disabled = true;
        if (btnDl) btnDl.disabled = true;
        return;
      }
      const prevListScrollTop = listEl.scrollTop;
      listEl.style.display = 'flex';
      listEl.textContent = '';
      const frag = document.createDocumentFragment();
      queuedFiles.forEach((f, i) => {
        const row = document.createElement('div');
        row.className = 'os-file-row' + (focusedFile === f ? ' is-focused' : '') + (activeDragRowFile === f ? ' is-dragging-row' : '');
        row.dataset.prevIdx = String(i);
        row.title = 'Drag to reorder or click to enlarge preview of this document';

        const grip = document.createElement('span');
        grip.className = 'os-file-row-grip';
        grip.setAttribute('aria-hidden', 'true');
        grip.textContent = '⋮⋮';
        row.appendChild(grip);

        const nameSpan = document.createElement('span');
        nameSpan.className = 'os-file-row-name';
        nameSpan.textContent = `${i + 1}. ${f.name} `;
        const sz = document.createElement('small');
        sz.style.color = 'var(--opt2-muted, #64748b)';
        sz.style.fontWeight = '400';
        sz.textContent = `(${(f.size / 1024).toFixed(1)} KB)`;
        nameSpan.appendChild(sz);

        const rmBtn = document.createElement('button');
        rmBtn.type = 'button';
        rmBtn.className = 'os-file-row-rm';
        rmBtn.title = 'Remove';
        rmBtn.textContent = '×';
        rmBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const snap = captureTileRects();
          queuedFiles.splice(i, 1);
          if (focusedFile === f) focusedFile = null;
          renderList();
          if (queuedFiles.length > 0) renderPreviewStage(snap);
        });

        bindListRowDrag(row, f);

        row.appendChild(nameSpan);
        row.appendChild(rmBtn);
        frag.appendChild(row);
      });
      listEl.appendChild(frag);
      if (prevListScrollTop > 0) {
        listEl.scrollTop = Math.min(prevListScrollTop, Math.max(0, listEl.scrollHeight - listEl.clientHeight));
      }
      if (btnOpen) btnOpen.disabled = isConverting;
      if (btnDl) btnDl.disabled = isConverting;
    };

    const addFiles = (fileList) => {
      const incoming = Array.from(fileList || []);
      if (!incoming.length) return;
      const snap = captureTileRects();
      for (const f of incoming) queuedFiles.push(f);
      focusedFile = null; // Show split multi-doc grid cleanly when adding documents
      renderList();
      renderPreviewStage(snap);
      if (summaryEl) summaryEl.style.display = 'none';
    };

    const openOfficeModal = async () => {
      queuedFiles = [];
      focusedFile = null;
      renderList();
      if (summaryEl) summaryEl.style.display = 'none';
      const defaultRadio = document.querySelector('input[name="office-insert-mode"][value="current"]');
      if (defaultRadio) defaultRadio.checked = true;
      if (customPageInput) {
        customPageInput.value = '';
        if (window.PdfInputValidator) window.PdfInputValidator.clearError(customPageInput);
      }
      syncInsertControls();
      if (badgeEl) {
        badgeEl.textContent = '100% offline conversion — supports Word, Excel, PowerPoint, HTML, Markdown, TXT, Images & PDFs.';
      }
      if (cfApi().openModal) cfApi().openModal('modal-office-to-pdf');
    };

    document.getElementById('btn-convert-office-to-pdf')?.addEventListener('click', openOfficeModal);
    document.getElementById('btn-office-browse')?.addEventListener('click', (e) => {
      e.stopPropagation();
      fileInput?.click();
    });
    document.getElementById('btn-office-change-file')?.addEventListener('click', (e) => {
      e.stopPropagation();
      fileInput?.click();
    });
    btnBackGrid?.addEventListener('click', (e) => {
      e.stopPropagation();
      focusedFile = null;
      renderPreviewStage();
      renderList();
    });
    dropzone?.addEventListener('click', (e) => {
      if (queuedFiles.length > 0 && e.target && e.target.closest('#office-dropzone-preview')) return;
      fileInput?.click();
    });
    // Intercept ALL file drag/drop events across the ENTIRE modal overlay
    let modalDragDepth = 0;
    const isFileDrag = (e) => Boolean(e.dataTransfer && e.dataTransfer.types && Array.from(e.dataTransfer.types).includes('Files'));

    const bindModalDropIsolation = (containerEl) => {
      if (!containerEl) return;
      containerEl.addEventListener('dragenter', (e) => {
        if (!isFileDrag(e)) return;
        e.preventDefault();
        e.stopPropagation();
        modalDragDepth++;
        if (dropzone && e.target && e.target.closest && e.target.closest('.modal-card')) {
          dropzone.classList.add('drag-over');
        }
      });
      containerEl.addEventListener('dragover', (e) => {
        if (!isFileDrag(e)) return;
        e.preventDefault();
        e.stopPropagation();
        const overCard = Boolean(e.target && e.target.closest && e.target.closest('.modal-card'));
        e.dataTransfer.dropEffect = overCard ? 'copy' : 'none';
        if (dropzone) dropzone.classList.toggle('drag-over', overCard);
      });
      containerEl.addEventListener('dragleave', (e) => {
        if (!isFileDrag(e)) return;
        e.stopPropagation();
        modalDragDepth = Math.max(0, modalDragDepth - 1);
        if (modalDragDepth === 0 && dropzone) {
          dropzone.classList.remove('drag-over');
        }
      });
      containerEl.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        modalDragDepth = 0;
        if (dropzone) dropzone.classList.remove('drag-over');
        const overCard = Boolean(e.target && e.target.closest && e.target.closest('.modal-card'));
        if (overCard && e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
          addFiles(e.dataTransfer.files);
        }
      });
    };

    if (modalEl) {
      bindModalDropIsolation(modalEl);
    } else if (dropzone) {
      dropzone.addEventListener('dragover', (e) => { e.preventDefault(); e.stopPropagation(); dropzone.classList.add('drag-over'); });
      dropzone.addEventListener('dragleave', (e) => { e.stopPropagation(); dropzone.classList.remove('drag-over'); });
      dropzone.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzone.classList.remove('drag-over');
        addFiles(e.dataTransfer?.files);
      });
    }
    fileInput?.addEventListener('change', () => {
      addFiles(fileInput.files);
      fileInput.value = '';
    });

    const executeConvert = async (openInEditor) => {
      if (!queuedFiles.length) return;
      const openDoc = hasOpenPdf();
      const insertMode = openInEditor ? getSelectedInsertMode() : 'new';
      let insertPageNum = null;

      if (openInEditor && openDoc && insertMode === 'custom') {
        const maxInsertPg = window.engine.pages.length + 1;
        if (window.PdfInputValidator) {
          const chk = window.PdfInputValidator.validatePageRange(customPageInput, maxInsertPg, {
            required: true,
            singlePageOnly: true,
            maxPage: maxInsertPg
          });
          if (!chk.ok) {
            customPageInput?.focus();
            return;
          }
          insertPageNum = chk.page;
        } else {
          const rawPg = String(customPageInput?.value || '').trim();
          if (!/^\d+$/.test(rawPg)) {
            toast('Enter a single page number only.', 'error', 3200);
            return;
          }
          insertPageNum = parseInt(rawPg, 10);
        }
      }

      if (isConverting) return;
      isConverting = true;
      const filesSnapshot = queuedFiles.slice();
      if (btnOpen) btnOpen.disabled = true;
      if (btnDl) btnDl.disabled = true;
      if (summaryEl) {
        summaryEl.textContent = `Converting ${filesSnapshot.length} file(s)...`;
        summaryEl.style.display = 'block';
      }
      try {
        const filesPayload = [];
        for (const f of filesSnapshot) {
          filesPayload.push({ name: f.name, base64: await readFileAsBase64(f) });
        }
        const payload = {
          files: filesPayload,
          preferLibreOffice: true,
          pageSize: document.getElementById('office-page-size')?.value || 'A4',
          orientation: document.getElementById('office-orientation')?.value || 'auto'
        };

        let existingSnap = null;
        if (openInEditor && openDoc && insertMode !== 'new' && cfApi().getCurrentPdfBase64AndBuffer) {
          existingSnap = await cfApi().getCurrentPdfBase64AndBuffer();
          payload.existingPdfBase64 = existingSnap.base64;
          payload.insertMode = insertMode;
          payload.currentPageIndex = getActivePageIdx();
          if (insertPageNum !== null) payload.insertPageNumber = insertPageNum;
          if (cfApi().getDocPassword) payload.password = cfApi().getDocPassword();
        }

        const data = await cfApi().postJson('/api/convert/to-pdf', payload);
        const skippedFiles = Array.isArray(data.perFile) ? data.perFile.filter((pf) => pf && pf.ok === false) : [];
        const skipSuffix = skippedFiles.length > 0
          ? ` (skipped ${skippedFiles.length}: ${skippedFiles.slice(0, 3).map((s) => s.name).join(', ')})`
          : '';
        if (openInEditor) {
          if (data.mergedIntoExisting && existingSnap && cfApi().applyMutatedPdf) {
            const insIdx = Number(data.insertedAtIndex || 0);
            const addedCount = Number(data.convertedPages || 1);
            if (typeof window.shiftCommentsOnInsert === 'function') {
              window.shiftCommentsOnInsert(insIdx, addedCount);
            }
            await cfApi().applyMutatedPdf(
              data.pdfBase64,
              existingSnap.buffer,
              `Inserted ${addedCount} converted page(s) at Page ${insIdx + 1}`
            );
            if (cfApi().closeModal) cfApi().closeModal('modal-office-to-pdf');
            const pm = window.engine && window.engine.pages && window.engine.pages[insIdx];
            if (pm && pm.pageElement) pm.pageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
            toast(`Inserted ${addedCount} converted page(s) at Page ${insIdx + 1}!${skipSuffix}`, skippedFiles.length ? 'warning' : 'success', 4200);
          } else {
            const bytes = cfApi().base64ToUint8Array(data.pdfBase64);
            const fileObj = new File([bytes], data.filename || 'converted.pdf', { type: 'application/pdf' });
            const inp = document.getElementById('pdf-file-input');
            if (inp && typeof DataTransfer !== 'undefined') {
              const dt = new DataTransfer();
              dt.items.add(fileObj);
              inp.files = dt.files;
              inp.dispatchEvent(new Event('change', { bubbles: true }));
            } else if (cfApi().applyMutatedPdf) {
              await cfApi().applyMutatedPdf(data.pdfBase64, null, `Created PDF (${data.totalPages} pages)`);
            }
            if (cfApi().closeModal) cfApi().closeModal('modal-office-to-pdf');
            toast(`Created ${data.filename} (${data.totalPages} pages)!${skipSuffix}`, skippedFiles.length ? 'warning' : 'success', 4200);
          }
        } else {
          cfApi().downloadBase64File(data.pdfBase64, data.filename || 'converted.pdf', 'application/pdf');
          if (summaryEl) {
            summaryEl.textContent = `Downloaded ${data.filename} (${data.totalPages} pages).${skipSuffix}`;
          }
          toast(`Downloaded ${data.filename}!${skipSuffix}`, skippedFiles.length ? 'warning' : 'success', 3800);
        }
      } catch (err) {
        if (summaryEl) summaryEl.textContent = `Conversion error: ${err.message}`;
        toast(`Office to PDF failed: ${err.message}`, 'error', 4200);
      } finally {
        isConverting = false;
        if (btnOpen) btnOpen.disabled = !queuedFiles.length;
        if (btnDl) btnDl.disabled = !queuedFiles.length;
      }
    };

    btnOpen?.addEventListener('click', () => executeConvert(true));
    btnDl?.addEventListener('click', () => executeConvert(false));
  }

  // 4. Export PDF -> PowerPoint (.pptx) & PDF/A-2b Archival
  function initPptxAndPdfa() {
    const scopeSel = document.getElementById('pptx-page-scope');
    const customInp = document.getElementById('pptx-custom-range');
    scopeSel?.addEventListener('change', () => {
      if (customInp) customInp.style.display = scopeSel.value === 'custom' ? 'block' : 'none';
    });

    document.getElementById('btn-convert-pptx')?.addEventListener('click', () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      if (cfApi().openModal) cfApi().openModal('modal-export-pptx');
    });

    document.getElementById('btn-run-export-pptx')?.addEventListener('click', async () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      const btn = document.getElementById('btn-run-export-pptx');
      if (btn) { btn.disabled = true; btn.textContent = 'Exporting PPTX...'; }
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const mode = document.querySelector('input[name="pptx-mode"]:checked')?.value || 'editable';
        const scope = scopeSel?.value || 'all';
        const pageRange = scope === 'custom' ? ((customInp?.value || '').trim() || 'all') : scope;
        const data = await cfApi().postJson('/api/export-pptx', {
          pdf_base64: snap.base64,
          mode,
          pageRange,
          currentPageIndex: getActivePageIdx(),
          password: cfApi().getDocPassword()
        });
        const base = (cfApi().getDocFilename() || 'document').replace(/\.pdf$/i, '');
        cfApi().downloadBase64File(
          data.pptxBase64,
          `${base}.pptx`,
          'application/vnd.openxmlformats-officedocument.presentationml.presentation'
        );
        if (cfApi().closeModal) cfApi().closeModal('modal-export-pptx');
        toast(`Exported ${data.slidesCount} slide(s) to PowerPoint (.pptx) — ${data.tablesCount || 0} table(s), ${data.imagesCount || 0} image(s)!`, 'success', 3800);
      } catch (err) {
        toast(`PowerPoint export failed: ${err.message}`, 'error', 4200);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Export PowerPoint (.pptx)'; }
      }
    });

    document.getElementById('btn-convert-pdfa')?.addEventListener('click', async () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      toast('Converting document to ISO PDF/A-2b archival format...', 'info', 2600);
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/convert/pdfa', {
          pdf_base64: snap.base64,
          password: cfApi().getDocPassword()
        });
        const base = (cfApi().getDocFilename() || 'document').replace(/\.pdf$/i, '');
        cfApi().downloadBase64File(data.updatedPdfBase64, `${base}_PDFA2b.pdf`, 'application/pdf');
        toast(`Downloaded ${base}_PDFA2b.pdf (${data.pagesCount} pages, stripped ${data.strippedActions || 0} script/action(s))!`, 'success', 4200);
      } catch (err) {
        toast(`PDF/A-2b conversion failed: ${err.message}`, 'error', 4200);
      }
    });
  }

  // 5. Legal Bates Numbering
  function initBatesModal() {
    const previewEl = document.getElementById('bates-live-preview');
    const pfxEl = document.getElementById('bates-prefix');
    const sfxEl = document.getElementById('bates-suffix');
    const numEl = document.getElementById('bates-start-num');
    const digEl = document.getElementById('bates-digits');

    const updatePreview = () => {
      if (!previewEl) return;
      const pfx = pfxEl?.value || '';
      const sfx = sfxEl?.value || '';
      const start = Math.max(0, parseInt(numEl?.value || '1', 10) || 0);
      const dig = Math.max(1, Math.min(12, parseInt(digEl?.value || '6', 10) || 6));
      previewEl.textContent = `${pfx}${String(start).padStart(dig, '0')}${sfx}`;
    };
    [pfxEl, sfxEl, numEl, digEl].forEach(el => el?.addEventListener('input', updatePreview));

    document.getElementById('btn-pages-bates')?.addEventListener('click', () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      updatePreview();
      if (cfApi().openModal) cfApi().openModal('modal-bates-numbering');
      if (window.CommercialFeatures && typeof window.CommercialFeatures.populateDocumentColorsBar === 'function') {
        window.CommercialFeatures.populateDocumentColorsBar('bates-doc-colors-bar', 'bates-color');
      }
    });

    document.getElementById('btn-apply-bates')?.addEventListener('click', async () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      const btn = document.getElementById('btn-apply-bates');
      if (btn) { btn.disabled = true; btn.textContent = 'Stamping...'; }
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/bates-number', {
          pdf_base64: snap.base64,
          prefix: pfxEl?.value || '',
          suffix: sfxEl?.value || '',
          startNum: parseInt(numEl?.value || '1', 10) || 1,
          digits: parseInt(digEl?.value || '6', 10) || 6,
          position: document.getElementById('bates-position')?.value || 'bottom-right',
          fontSize: parseFloat(document.getElementById('bates-font-size')?.value || '10') || 10,
          color: document.getElementById('bates-color')?.value || '#1E293B',
          pageRange: document.getElementById('bates-page-range')?.value || 'all',
          currentPageIndex: getActivePageIdx(),
          password: cfApi().getDocPassword()
        });
        if (data.updatedPdfBase64) {
          await cfApi().applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Bates Numbering (${data.startBates}–${data.endBates})`);
          if (numEl && data.nextStartNum) numEl.value = String(data.nextStartNum);
          if (cfApi().closeModal) cfApi().closeModal('modal-bates-numbering');
          toast(`Stamped ${data.startBates} to ${data.endBates} (${data.pagesUpdated} page(s))!`, 'success', 3600);
        }
      } catch (err) {
        toast(`Bates numbering failed: ${err.message}`, 'error', 4200);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Apply Bates Numbers'; }
      }
    });
  }

  // 6. Detect & Remove Blank Pages
  function initBlankPagesModal() {
    const sensEl = document.getElementById('blank-sensitivity');
    const sensLbl = document.getElementById('blank-sens-label');
    const statusEl = document.getElementById('blank-pages-status');
    const gridEl = document.getElementById('blank-pages-grid');
    const btnScan = document.getElementById('btn-scan-blank-pages');
    const btnRemove = document.getElementById('btn-remove-selected-blanks');

    sensEl?.addEventListener('input', () => {
      if (sensLbl) sensLbl.textContent = `${(parseFloat(sensEl.value) * 100).toFixed(2)}%`;
    });

    const updateRemoveBtn = () => {
      const checked = gridEl ? gridEl.querySelectorAll('input[type="checkbox"]:checked').length : 0;
      if (btnRemove) {
        btnRemove.disabled = checked === 0;
        btnRemove.textContent = checked > 0 ? `Remove ${checked} Blank Page(s)` : 'Remove Selected Blank Pages';
      }
    };

    const runScan = async () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      if (btnScan) { btnScan.disabled = true; btnScan.textContent = 'Scanning...'; }
      if (gridEl) gridEl.innerHTML = '';
      if (statusEl) { statusEl.textContent = 'Scanning document pages...'; statusEl.style.display = 'block'; }
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/detect-blank-pages', {
          pdf_base64: snap.base64,
          sensitivity: parseFloat(sensEl?.value || '0.0025') || 0.0025,
          password: cfApi().getDocPassword()
        });
        const blanks = data.blankPages || [];
        if (statusEl) {
          statusEl.textContent = blanks.length > 0
            ? `Found ${blanks.length} blank page(s) out of ${data.totalPages} total pages. Uncheck any page you want to keep.`
            : `No blank pages detected across all ${data.totalPages} page(s).`;
        }
        if (gridEl && blanks.length) {
          gridEl.innerHTML = blanks.map(b => `
            <label class="os-blank-card">
              <img src="data:image/jpeg;base64,${b.thumbBase64}" alt="Page ${b.pageNumber}">
              <div style="display:flex;align-items:center;gap:4px;">
                <input type="checkbox" value="${b.pageIndex}" checked>
                <strong>Page ${b.pageNumber}</strong>
              </div>
              <small style="color:#64748b;">Ink: ${b.inkRatioPct}%</small>
            </label>
          `).join('');
          gridEl.querySelectorAll('input[type="checkbox"]').forEach(cb => cb.addEventListener('change', updateRemoveBtn));
        }
        updateRemoveBtn();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Scan failed: ${err.message}`;
      } finally {
        if (btnScan) { btnScan.disabled = false; btnScan.textContent = 'Scan Document'; }
      }
    };

    document.getElementById('btn-pages-blank-detect')?.addEventListener('click', () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      if (cfApi().openModal) cfApi().openModal('modal-blank-pages');
      runScan();
    });
    btnScan?.addEventListener('click', runScan);

    btnRemove?.addEventListener('click', async () => {
      if (!gridEl) return;
      const indices = Array.from(gridEl.querySelectorAll('input[type="checkbox"]:checked')).map(cb => parseInt(cb.value, 10));
      if (!indices.length) return;
      btnRemove.disabled = true;
      btnRemove.textContent = 'Removing...';
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/remove-pages', {
          pdf_base64: snap.base64,
          pageIndices: indices,
          password: cfApi().getDocPassword()
        });
        if (data.updatedPdfBase64) {
          await cfApi().applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Removed ${data.removedCount} Blank Page(s)`);
          if (cfApi().closeModal) cfApi().closeModal('modal-blank-pages');
          toast(`Removed ${data.removedCount} blank page(s). ${data.remainingPages} page(s) remaining.`, 'success', 3400);
        }
      } catch (err) {
        toast(`Remove blank pages failed: ${err.message}`, 'error', 4200);
        updateRemoveBtn();
      }
    });
  }

  // 7. Search & Local PII Auto-Redaction (Luhn / Verhoeff)
  function initPiiRedactionModal() {
    let lastMatches = [];
    const btnScan = document.getElementById('btn-pii-scan-preview');
    const btnBurn = document.getElementById('btn-pii-apply-burn');
    const summaryEl = document.getElementById('pii-scan-summary');
    const wrapEl = document.getElementById('pii-results-wrap');
    const tbody = document.getElementById('pii-results-tbody');
    const checkAll = document.getElementById('pii-check-all');

    const updateBurnCount = () => {
      const n = tbody ? tbody.querySelectorAll('.pii-row-cb:checked').length : 0;
      if (btnBurn) {
        btnBurn.disabled = n === 0;
        btnBurn.textContent = n > 0 ? `Permanently Redact ${n} Match(es)` : 'Permanently Redact Selected';
      }
    };

    checkAll?.addEventListener('change', () => {
      tbody?.querySelectorAll('.pii-row-cb').forEach(cb => { cb.checked = checkAll.checked; });
      updateBurnCount();
    });

    document.getElementById('btn-protect-pii-redact')?.addEventListener('click', () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      lastMatches = [];
      if (wrapEl) wrapEl.style.display = 'none';
      if (summaryEl) summaryEl.textContent = '';
      if (btnBurn) btnBurn.disabled = true;
      if (cfApi().openModal) cfApi().openModal('modal-pii-redact');
    });

    btnScan?.addEventListener('click', async () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      btnScan.disabled = true;
      btnScan.textContent = 'Scanning...';
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const presets = Array.from(document.querySelectorAll('#pii-preset-chips input:checked')).map(el => el.value);
        const data = await cfApi().postJson('/api/redact/search-preview', {
          pdf_base64: snap.base64,
          presets,
          customTerms: document.getElementById('pii-custom-terms')?.value || '',
          caseSensitive: !!document.getElementById('pii-opt-case')?.checked,
          wholeWord: !!document.getElementById('pii-opt-word')?.checked,
          useRegex: !!document.getElementById('pii-opt-regex')?.checked,
          pageRange: document.getElementById('pii-page-range')?.value || 'all',
          currentPageIndex: getActivePageIdx(),
          password: cfApi().getDocPassword()
        });
        lastMatches = data.matches || [];
        const cats = Object.entries(data.byCategory || {}).map(([k, v]) => `${k}: ${v}`).join(' • ');
        if (summaryEl) {
          summaryEl.textContent = lastMatches.length ? `${lastMatches.length} match(es) — ${cats}` : 'No matching PII or terms found.';
        }
        if (tbody) {
          tbody.innerHTML = lastMatches.map((m, idx) => `
            <tr>
              <td><input type="checkbox" class="pii-row-cb" data-idx="${idx}" checked></td>
              <td>Page ${m.pageNumber}</td>
              <td><strong>${escapeHtml(m.category)}</strong></td>
              <td><code>${escapeHtml(m.masked)}</code></td>
            </tr>
          `).join('');
          tbody.querySelectorAll('.pii-row-cb').forEach(cb => cb.addEventListener('change', updateBurnCount));
        }
        if (checkAll) checkAll.checked = true;
        if (wrapEl) wrapEl.style.display = lastMatches.length ? 'block' : 'none';
        updateBurnCount();
      } catch (err) {
        toast(`PII scan failed: ${err.message}`, 'error', 4200);
      } finally {
        btnScan.disabled = false;
        btnScan.textContent = 'Scan & Preview Matches';
      }
    });

    btnBurn?.addEventListener('click', async () => {
      const selected = [];
      tbody?.querySelectorAll('.pii-row-cb:checked').forEach(cb => {
        const m = lastMatches[parseInt(cb.dataset.idx, 10)];
        if (m) selected.push(m);
      });
      if (!selected.length) return;
      btnBurn.disabled = true;
      btnBurn.textContent = 'Redacting...';
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/redact/apply-matches', {
          pdf_base64: snap.base64,
          matches: selected,
          overlayText: document.getElementById('pii-overlay-text')?.value ?? '[REDACTED]',
          fillColor: document.getElementById('pii-fill-color')?.value || '#000000',
          password: cfApi().getDocPassword()
        });
        if (data.updatedPdfBase64) {
          await cfApi().applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Auto-Redacted ${data.redactedCount} PII Match(es)`);
          if (cfApi().closeModal) cfApi().closeModal('modal-pii-redact');
          toast(`Permanently redacted ${data.redactedCount} item(s) across ${data.pagesAffected} page(s)!`, 'success', 3800);
        }
      } catch (err) {
        toast(`Redaction failed: ${err.message}`, 'error', 4200);
        updateBurnCount();
      }
    });
  }

  // 8. 1-Click Auto-Detect Form Fields
  function initAutoDetectFormsModal() {
    let detectedFields = [];
    let priorExistingCount = 0;
    let priorExistingPages = [];
    let hasScannedOnce = false;
    const btnScan = document.getElementById('btn-adf-scan');
    const btnCommit = document.getElementById('btn-adf-commit');
    const statusEl = document.getElementById('adf-status');
    const wrapEl = document.getElementById('adf-table-wrap');
    const tbody = document.getElementById('adf-tbody');
    const checkAll = document.getElementById('adf-check-all');

    const formatPageList = (pages) => {
      if (!Array.isArray(pages) || pages.length === 0) return '';
      return `Page${pages.length === 1 ? '' : 's'} ${pages.join(', ')}`;
    };

    const syncScanButtonLabel = () => {
      if (!btnScan) return;
      btnScan.textContent = (priorExistingCount > 0 || hasScannedOnce) ? 'Rescan for Fields' : 'Scan for Fields';
    };

    const updateCommitBtn = () => {
      const n = tbody ? tbody.querySelectorAll('.adf-row-cb:checked').length : 0;
      if (btnCommit) {
        btnCommit.disabled = n === 0;
        btnCommit.textContent = n > 0 ? `Create ${n} AcroForm Field(s)` : 'Create AcroForm Fields';
      }
    };

    checkAll?.addEventListener('change', () => {
      tbody?.querySelectorAll('.adf-row-cb').forEach(cb => { cb.checked = checkAll.checked; });
      updateCommitBtn();
    });

    // Check for prior existing interactive form fields immediately when
    const inspectPriorFormFields = async () => {
      priorExistingCount = 0;
      priorExistingPages = [];
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        if (!snap || !snap.base64) return;
        const data = await cfApi().postJson('/api/form-fields/extract', {
          pdf_base64: snap.base64,
          password: cfApi().getDocPassword()
        });
        const existing = Array.isArray(data.fields) ? data.fields : [];
        priorExistingCount = existing.length;
        priorExistingPages = Array.from(new Set(existing.map(f => (typeof f.pageIndex === 'number' ? f.pageIndex + 1 : 1)))).sort((a, b) => a - b);
        if (priorExistingCount > 0 && statusEl) {
          const pgLabel = formatPageList(priorExistingPages);
          statusEl.textContent = `Prior form fields found: ${priorExistingCount} interactive form field(s) already exist${pgLabel ? ` (${pgLabel})` : ''}. Click "Rescan for Fields" to check for any additional unmapped fields.`;
          statusEl.style.display = 'block';
        }
      } catch (_) {
        // Non-fatal pre-check; user can still run Scan manually
      } finally {
        syncScanButtonLabel();
      }
    };

    document.getElementById('btn-forms-auto-detect')?.addEventListener('click', () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      detectedFields = [];
      priorExistingCount = 0;
      priorExistingPages = [];
      hasScannedOnce = false;
      if (wrapEl) wrapEl.style.display = 'none';
      if (statusEl) statusEl.style.display = 'none';
      if (btnCommit) {
        btnCommit.disabled = true;
        btnCommit.textContent = 'Create AcroForm Fields';
      }
      syncScanButtonLabel();
      if (cfApi().openModal) cfApi().openModal('modal-auto-detect-forms');
      inspectPriorFormFields();
    });

    btnScan?.addEventListener('click', async () => {
      if (!cfApi().requireDoc || !cfApi().requireDoc()) return;
      btnScan.disabled = true;
      btnScan.textContent = 'Scanning...';
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/forms/auto-detect', {
          pdf_base64: snap.base64,
          pageRange: document.getElementById('adf-page-range')?.value || 'current',
          currentPageIndex: getActivePageIdx(),
          password: cfApi().getDocPassword()
        });
        detectedFields = data.fields || [];
        priorExistingCount = Number(data.existingFieldsTotal || 0);
        priorExistingPages = Array.isArray(data.existingFieldPages) ? data.existingFieldPages : [];
        hasScannedOnce = true;

        const pgLabel = formatPageList(priorExistingPages);
        if (statusEl) {
          if (detectedFields.length > 0 && priorExistingCount > 0) {
            statusEl.textContent = `Prior form fields found (${priorExistingCount} existing${pgLabel ? ` on ${pgLabel}` : ''}). Also detected ${detectedFields.length} additional fillable candidate field(s) — edit names or types below before creating AcroForm fields.`;
          } else if (detectedFields.length > 0) {
            statusEl.textContent = `Detected ${detectedFields.length} fillable candidate field(s). Edit names or types below before creating AcroForm fields.`;
          } else if (priorExistingCount > 0) {
            statusEl.textContent = `Prior form fields found: ${priorExistingCount} interactive form field(s) already exist${pgLabel ? ` (${pgLabel})` : ''}. No additional unmapped flat fields were detected on the scanned page(s).`;
            toast(`Prior form fields found (${priorExistingCount} field(s)) — no additional unmapped fields detected.`, 'info', 3600);
          } else {
            statusEl.textContent = 'No empty underlines, checkboxes, or fillable boxes were detected on the selected page(s). Try entering "All" in Pages to Scan if your form is on another page.';
            toast('No fillable form fields detected on the selected page(s).', 'info', 3200);
          }
          statusEl.style.display = 'block';
        }
        if (tbody) {
          tbody.innerHTML = detectedFields.map((f, idx) => `
            <tr>
              <td><input type="checkbox" class="adf-row-cb" data-idx="${idx}" checked></td>
              <td>P${f.pageNumber}</td>
              <td><input type="text" class="cf-input adf-name-inp" data-idx="${idx}" value="${escapeHtml(f.name)}" style="padding:3px 6px;font-size:12px;"></td>
              <td>
                <select class="cf-input adf-type-sel" data-idx="${idx}" style="padding:3px 6px;font-size:12px;">
                  <option value="text" ${f.fieldType === 'text' ? 'selected' : ''}>Text</option>
                  <option value="multiline" ${f.fieldType === 'multiline' ? 'selected' : ''}>Multiline</option>
                  <option value="checkbox" ${f.fieldType === 'checkbox' ? 'selected' : ''}>Checkbox</option>
                  <option value="date" ${f.fieldType === 'date' ? 'selected' : ''}>Date</option>
                  <option value="signature" ${f.fieldType === 'signature' ? 'selected' : ''}>Signature</option>
                </select>
              </td>
            </tr>
          `).join('');
          tbody.querySelectorAll('.adf-row-cb').forEach(cb => cb.addEventListener('change', updateCommitBtn));
        }
        if (checkAll) checkAll.checked = true;
        if (wrapEl) wrapEl.style.display = detectedFields.length ? 'block' : 'none';
        updateCommitBtn();
      } catch (err) {
        toast(`Auto-detect forms failed: ${err.message}`, 'error', 4200);
      } finally {
        btnScan.disabled = false;
        syncScanButtonLabel();
      }
    });

    btnCommit?.addEventListener('click', async () => {
      const payloadFields = [];
      tbody?.querySelectorAll('.adf-row-cb:checked').forEach(cb => {
        const idx = parseInt(cb.dataset.idx, 10);
        const orig = detectedFields[idx];
        if (!orig) return;
        const nInp = tbody.querySelector(`.adf-name-inp[data-idx="${idx}"]`);
        const tSel = tbody.querySelector(`.adf-type-sel[data-idx="${idx}"]`);
        payloadFields.push({
          pageIndex: orig.pageIndex,
          name: (nInp?.value || orig.name).trim(),
          fieldType: tSel?.value || orig.fieldType,
          rect: orig.rect
        });
      });
      if (!payloadFields.length) return;
      btnCommit.disabled = true;
      btnCommit.textContent = 'Creating...';
      try {
        const snap = await cfApi().getCurrentPdfBase64AndBuffer();
        const data = await cfApi().postJson('/api/forms/commit-detected', {
          pdf_base64: snap.base64,
          fields: payloadFields,
          password: cfApi().getDocPassword()
        });
        if (data.updatedPdfBase64) {
          await cfApi().applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Auto-Created ${data.fieldsCreated} Form Field(s)`);
          if (cfApi().closeModal) cfApi().closeModal('modal-auto-detect-forms');
          toast(`Created ${data.fieldsCreated} interactive AcroForm field(s)! Open "Fill Interactive Form Fields" to test.`, 'success', 4000);
        }
      } catch (err) {
        toast(`Create form fields failed: ${err.message}`, 'error', 4200);
        updateCommitBtn();
      }
    });
  }

  // 9. In-Place Embedded Image Replace & Interactive Crop Studio
  function getPdfRectFromObject(obj, pageModel) {
    if (obj && obj.originalImageInfo) {
      if (Array.isArray(obj.originalImageInfo.bbox) && obj.originalImageInfo.bbox.length >= 4) {
        return obj.originalImageInfo.bbox;
      }
      if (Array.isArray(obj.originalImageInfo.pdfRect) && obj.originalImageInfo.pdfRect.length >= 4) {
        return obj.originalImageInfo.pdfRect;
      }
    }
    if (!obj || !pageModel) return null;
    const scale = (pageModel.viewport && pageModel.viewport.scale) ? pageModel.viewport.scale : (window.currentZoom || 1.5);
    const b = obj.getBoundingRect(true, true);
    return [b.left / scale, b.top / scale, (b.left + b.width) / scale, (b.top + b.height) / scale];
  }

  function initImageReplaceAndCrop() {
    const btnReplace = document.getElementById('btn-obj-replace-image');
    const fileReplace = document.getElementById('obj-replace-image-input');
    const btnCrop = document.getElementById('btn-obj-crop-image');

    let activeReplaceTarget = null;
    btnReplace?.addEventListener('click', () => {
      const info = typeof window.getActiveSelectedObjectInfo === 'function' ? window.getActiveSelectedObjectInfo() : null;
      if (!info || !info.obj) { toast('Select an image first.', 'warning'); return; }
      activeReplaceTarget = info;
      fileReplace?.click();
    });

    fileReplace?.addEventListener('change', async () => {
      const file = fileReplace.files && fileReplace.files[0];
      fileReplace.value = '';
      const target = (activeReplaceTarget && activeReplaceTarget.obj)
        ? activeReplaceTarget
        : (typeof window.getActiveSelectedObjectInfo === 'function' ? window.getActiveSelectedObjectInfo() : null);
      if (!file || !target || !target.obj) return;
      const { obj, pageModel, pageIndex } = target;
      activeReplaceTarget = null;
      try {
        const b64 = await readFileAsBase64(file);
        if (obj.isPromotedPdfImage && obj.originalImageInfo) {
          const pdfRect = getPdfRectFromObject(obj, pageModel);
          const snap = await cfApi().getCurrentPdfBase64AndBuffer({ bakeOverlays: false });
          const data = await cfApi().postJson('/api/image/replace', {
            pdf_base64: snap.base64,
            pageIndex: Math.max(0, pageIndex),
            rect: pdfRect,
            newImageBase64: b64,
            fitMode: 'fit',
            password: cfApi().getDocPassword()
          });
          if (data.updatedPdfBase64) {
            await cfApi().applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Replaced Image on Page ${pageIndex + 1}`, { clearBakedFabric: false });
            toast('Image replaced cleanly in PDF stream!', 'success', 3000);
          }
        } else if (obj.type === 'image' && typeof obj.setSrc === 'function') {
          const dataUrl = `data:${file.type || 'image/png'};base64,${b64}`;
          const prevW = obj.width * (obj.scaleX || 1);
          const prevH = obj.height * (obj.scaleY || 1);
          obj.setSrc(dataUrl, () => {
            const sc = Math.min(prevW / Math.max(1, obj.width), prevH / Math.max(1, obj.height));
            obj.set({ scaleX: sc, scaleY: sc });
            obj.setCoords();
            obj.canvas && obj.canvas.requestRenderAll();
            toast('Image replaced in-place!', 'success', 2600);
          });
        }
      } catch (err) {
        toast(`Replace image failed: ${err.message}`, 'error', 4000);
      }
    });

    // Interactive Crop Studio
    let cropTarget = null;
    let cropNorm = { x0: 0.05, y0: 0.05, x1: 0.95, y1: 0.95 };
    let cropAspect = null;
    const cropImg = document.getElementById('crop-source-img');
    const cropBox = document.getElementById('crop-selection-box');
    const cropStage = document.getElementById('crop-stage-wrap');
    const cropDims = document.getElementById('crop-dims-label');

    const syncCropBoxVisual = () => {
      if (!cropImg || !cropBox || !cropStage) return;
      const sRect = cropStage.getBoundingClientRect();
      const iRect = cropImg.getBoundingClientRect();
      if (iRect.width < 10 || iRect.height < 10) return;
      const ox = iRect.left - sRect.left;
      const oy = iRect.top - sRect.top;
      cropBox.style.left = `${ox + cropNorm.x0 * iRect.width}px`;
      cropBox.style.top = `${oy + cropNorm.y0 * iRect.height}px`;
      cropBox.style.width = `${(cropNorm.x1 - cropNorm.x0) * iRect.width}px`;
      cropBox.style.height = `${(cropNorm.y1 - cropNorm.y0) * iRect.height}px`;
      if (cropDims) {
        cropDims.textContent = `${Math.round((cropNorm.x1 - cropNorm.x0) * 100)}% × ${Math.round((cropNorm.y1 - cropNorm.y0) * 100)}%`;
      }
    };

    document.querySelectorAll('.os-aspect-btn').forEach(b => {
      b.addEventListener('click', () => {
        document.querySelectorAll('.os-aspect-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active');
        const val = b.dataset.aspect;
        cropAspect = val === 'free' ? null : parseFloat(val);
        if (cropAspect && cropImg) {
          const iRect = cropImg.getBoundingClientRect();
          const imgRatio = iRect.width / Math.max(1, iRect.height);
          const cx = (cropNorm.x0 + cropNorm.x1) / 2;
          const cy = (cropNorm.y0 + cropNorm.y1) / 2;
          let nw = 0.75;
          let nh = (nw * imgRatio) / cropAspect;
          if (nh > 0.85) { nh = 0.85; nw = (nh * cropAspect) / imgRatio; }
          cropNorm = {
            x0: Math.max(0, cx - nw / 2), x1: Math.min(1, cx + nw / 2),
            y0: Math.max(0, cy - nh / 2), y1: Math.min(1, cy + nh / 2)
          };
          syncCropBoxVisual();
        }
      });
    });

    let dragMode = null;
    let dragStart = null;
    cropBox?.addEventListener('mousedown', (e) => {
      e.preventDefault();
      const dir = e.target?.dataset?.dir || 'move';
      dragMode = dir;
      dragStart = { x: e.clientX, y: e.clientY, start: { ...cropNorm } };
    });
    window.addEventListener('mousemove', (e) => {
      if (!dragMode || !dragStart || !cropImg) return;
      const iRect = cropImg.getBoundingClientRect();
      const dx = (e.clientX - dragStart.x) / Math.max(1, iRect.width);
      const dy = (e.clientY - dragStart.y) / Math.max(1, iRect.height);
      const s = dragStart.start;
      if (dragMode === 'move') {
        const w = s.x1 - s.x0, h = s.y1 - s.y0;
        const nx0 = Math.max(0, Math.min(1 - w, s.x0 + dx));
        const ny0 = Math.max(0, Math.min(1 - h, s.y0 + dy));
        cropNorm = { x0: nx0, y0: ny0, x1: nx0 + w, y1: ny0 + h };
      } else {
        let { x0, y0, x1, y1 } = s;
        if (dragMode.includes('w')) x0 = Math.max(0, Math.min(x1 - 0.06, s.x0 + dx));
        if (dragMode.includes('e')) x1 = Math.min(1, Math.max(x0 + 0.06, s.x1 + dx));
        if (dragMode.includes('n')) y0 = Math.max(0, Math.min(y1 - 0.06, s.y0 + dy));
        if (dragMode.includes('s')) y1 = Math.min(1, Math.max(y0 + 0.06, s.y1 + dy));
        cropNorm = { x0, y0, x1, y1 };
      }
      syncCropBoxVisual();
    });
    window.addEventListener('mouseup', () => { dragMode = null; dragStart = null; });

    btnCrop?.addEventListener('click', () => {
      const info = typeof window.getActiveSelectedObjectInfo === 'function' ? window.getActiveSelectedObjectInfo() : null;
      if (!info || !info.obj) { toast('Select an image first.', 'warning'); return; }
      cropTarget = info;
      cropNorm = { x0: 0.08, y0: 0.08, x1: 0.92, y1: 0.92 };
      cropAspect = null;
      document.querySelectorAll('.os-aspect-btn').forEach(x => x.classList.toggle('active', x.dataset.aspect === 'free'));
      const srcEl = info.obj._element;
      let srcUrl = '';
      if (srcEl) {
        if (srcEl.src) srcUrl = srcEl.src;
        else if (typeof srcEl.toDataURL === 'function') {
          try { srcUrl = srcEl.toDataURL('image/png'); } catch (_) {}
        }
      }
      if (!srcUrl && typeof info.obj.toDataURL === 'function') {
        try { srcUrl = info.obj.toDataURL({ format: 'png' }); } catch (_) {}
      }
      if (!srcUrl || !cropImg) { toast('Unable to preview selected image for cropping.', 'warning'); return; }
      cropImg.onload = () => setTimeout(syncCropBoxVisual, 40);
      cropImg.src = srcUrl;
      if (cfApi().openModal) cfApi().openModal('modal-crop-image');
      setTimeout(syncCropBoxVisual, 80);
    });

    document.getElementById('btn-apply-image-crop')?.addEventListener('click', async () => {
      if (!cropTarget || !cropTarget.obj) return;
      const { obj, pageModel, pageIndex } = cropTarget;
      const btn = document.getElementById('btn-apply-image-crop');
      if (btn) { btn.disabled = true; btn.textContent = 'Cropping...'; }
      try {
        const cn = [cropNorm.x0, cropNorm.y0, cropNorm.x1, cropNorm.y1];
        if (obj.isPromotedPdfImage && obj.originalImageInfo) {
          const pdfRect = getPdfRectFromObject(obj, pageModel);
          const snap = await cfApi().getCurrentPdfBase64AndBuffer({ bakeOverlays: false });
          const data = await cfApi().postJson('/api/image/transform', {
            pdf_base64: snap.base64,
            pageIndex: Math.max(0, pageIndex),
            rect: pdfRect,
            action: 'crop',
            cropNorm: cn,
            password: cfApi().getDocPassword()
          });
          if (data.updatedPdfBase64) {
            await cfApi().applyMutatedPdf(data.updatedPdfBase64, snap.buffer, `Cropped Image on Page ${pageIndex + 1}`, { clearBakedFabric: false });
            if (cfApi().closeModal) cfApi().closeModal('modal-crop-image');
            toast('Image cropped cleanly in PDF!', 'success', 3000);
          }
        } else if (obj.type === 'image' && obj._element) {
          const el = obj._element;
          const nw = el.naturalWidth || obj.width;
          const nh = el.naturalHeight || obj.height;
          const sx = Math.round(cn[0] * nw), sy = Math.round(cn[1] * nh);
          const sw = Math.max(2, Math.round((cn[2] - cn[0]) * nw));
          const sh = Math.max(2, Math.round((cn[3] - cn[1]) * nh));
          const cv = document.createElement('canvas');
          cv.width = sw; cv.height = sh;
          cv.getContext('2d').drawImage(el, sx, sy, sw, sh, 0, 0, sw, sh);
          const croppedUrl = cv.toDataURL('image/png');
          const oldScX = obj.scaleX || 1, oldScY = obj.scaleY || 1;
          const newLeft = obj.left + cn[0] * obj.width * oldScX;
          const newTop = obj.top + cn[1] * obj.height * oldScY;
          obj.setSrc(croppedUrl, () => {
            obj.set({ left: newLeft, top: newTop, scaleX: oldScX, scaleY: oldScY });
            obj.setCoords();
            obj.canvas && obj.canvas.requestRenderAll();
            if (cfApi().closeModal) cfApi().closeModal('modal-crop-image');
            toast('Image cropped!', 'success', 2600);
          });
        }
      } catch (err) {
        toast(`Crop failed: ${err.message}`, 'error', 4000);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Apply Crop'; }
      }
    });
  }

  // Boot Once DOM Is Ready
  function bootOfficeSuite() {
    initOfficeToPdfModal();
    initPptxAndPdfa();
    initBatesModal();
    initBlankPagesModal();
    initPiiRedactionModal();
    initAutoDetectFormsModal();
    initImageReplaceAndCrop();

    // Load installed OCR language packs when OCR modal is opened
    document.getElementById('btn-convert-ocr')?.addEventListener('click', () => {
      loadOcrLanguages();
    });
    // Refresh live File Size Breakdown bar whenever Compress modal is opened
    document.getElementById('btn-open-compress')?.addEventListener('click', () => {
      setTimeout(refreshCompressionBreakdown, 200);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootOfficeSuite);
  } else {
    bootOfficeSuite();
  }
})();
