/**
 * PDF Master Editor Pro — Phase 1 & Phase 2 Streaming Memory Manager
 *
 * Phase 1:
 *  - Normalized 72-DPI PDF-point OverlayStore keyed by stable pageUid
 *  - Viewport Virtualization & LRU Canvas/Fabric Eviction (8 desktop / 4 mobile)
 *  - Bounded Client Undo Binary Buffer Budget (~150 MB / 15 snapshots)
 *  - Pre-Flight File & Append Memory Guard (file.size + navigator.deviceMemory)
 *
 * Phase 2:
 *  - 5 MB Raw Binary Chunked Upload Client (zero Base64 bloat)
 *  - Server docId Session Sync (manifest, overlays, structure ops, delta pages)
 *  - Disk-Backed Server Undo/Redo (0 MB browser heap per edit)
 */

(function (global) {
  'use strict';

  const FABRIC_CUSTOM_PROPS = [
    'id', '_objUid', '_linkId', '_linkedTargetId', '_linkedHighlightId',
    'isHighlightObject', 'highlightColor', 'isHighlightText', 'isAreaHighlight',
    'isUnderlineObject', 'underlineColor', 'isImageUnderline',
    'isStrikethroughObject', 'strikethroughColor', 'isImageStrikethrough',
    'isRedactionObject', 'isCommentMarkup', 'commentId', 'isWatermark',
    'isPdfAnnotation', 'annotId', 'annotationId', 'highlightGroupId',
    'isTextAnchoredMarkup', 'isCustomShape', 'isLineLikeShape', 'isFilledRect',
    'isEraserStroke', 'isPromotedPdfImage', 'originalImageInfo', '_isUserCopy',
    'isGroupedAnnotation', 'lockRotation', 'lockMovementX', 'lockMovementY',
    'lockScalingX', 'lockScalingY', 'hasControls', 'hasBorders',
    'selectable', 'evented', 'hoverCursor', 'borderColor', 'cornerColor',
    'globalCompositeOperation', 'pathOffset', 'points', 'x1', 'y1', 'x2', 'y2'
  ];

  const DANGEROUS_EXTS = [
    '.exe', '.com', '.bat', '.cmd', '.msi', '.vbs', '.vbe', '.js', '.jse',
    '.wsf', '.wsh', '.scr', '.pif', '.application', '.gadget', '.hta', '.cpl',
    '.msc', '.jar', '.ps1', '.ps1xml', '.ps2', '.ps2xml', '.psc1', '.psc2',
    '.reg', '.dll', '.sys', '.drv', '.ocx', '.bin', '.sh', '.bash', '.app',
    '.dmg', '.iso', '.vhd', '.apk', '.dex', '.elf', '.so', '.dylib'
  ];

  function _api(path) {
    return (typeof global._getApiEndpoint === 'function')
      ? global._getApiEndpoint(path)
      : path;
  }

  function _authHeaders(extra = {}) {
    const h = { ...extra };
    if (global._sessionToken) h['X-Session-Token'] = global._sessionToken;
    if (global._currentSessionId) h['X-Session-Id'] = global._currentSessionId;
    return h;
  }

  function _isMobileViewport() {
    return Boolean(global.MobileCompat && global.MobileCompat.isMobileOrTablet) || global.innerWidth <= 900;
  }

  function _pageKey(pageModelOrUid) {
    if (!pageModelOrUid) return null;
    if (typeof pageModelOrUid === 'string') return pageModelOrUid;
    return pageModelOrUid.pageUid || pageModelOrUid.id || null;
  }

  function _isTransientFabricObj(o) {
    return !o || o.isPdfImageSelection || o.isSelectionBox || o._isTemp || o.name === 'selectionOverlay';
  }

  // 1. NORMALIZED 72-DPI PDF-POINT OVERLAY STORE
  class OverlayStore {
    constructor() {
      this._store = new Map(); // pageKey -> { version: 1, objects: [...], updatedAt }
      this._syncTimers = new Map();
      this.isHydrating = false;
      this.isEvicting = false;
      this._uidSeq = 1;
    }

    ensureObjUid(obj) {
      if (!obj) return null;
      if (!obj._objUid) {
        obj._objUid = `fo_${Date.now().toString(36)}_${this._uidSeq++}`;
      }
      return obj._objUid;
    }

    saveFromCanvas(pageModel, opts = {}) {
      const key = _pageKey(pageModel);
      if (!key || !pageModel || !pageModel.fabricCanvas) return null;
      const fc = pageModel.fabricCanvas;
      const objs = fc.getObjects().filter(o => !_isTransientFabricObj(o));

      // Stamp deterministic UIDs and link IDs so linkedHighlight <->
      objs.forEach(o => this.ensureObjUid(o));
      objs.forEach(o => {
        if (o.linkedTarget && objs.includes(o.linkedTarget)) {
          o._linkedTargetId = this.ensureObjUid(o.linkedTarget);
        } else {
          delete o._linkedTargetId;
        }
        if (o.linkedHighlight && objs.includes(o.linkedHighlight)) {
          o._linkedHighlightId = this.ensureObjUid(o.linkedHighlight);
        } else {
          delete o._linkedHighlightId;
        }
      });

      const serialized = [];
      for (const o of objs) {
        try {
          serialized.push(o.toObject(FABRIC_CUSTOM_PROPS));
        } catch (err) {
          console.warn('[OverlayStore] Skipped non-serializable Fabric object:', err);
        }
      }

      const record = {
        version: 1,
        coordSpace: 'pdf_points_72dpi',
        objects: serialized,
        updatedAt: Date.now()
      };

      const hadPrev = this._store.has(key);
      if (serialized.length === 0) {
        this._store.delete(key);
      } else {
        this._store.set(key, record);
      }

      if (!opts.skipServerSync && global.StreamingMemoryManager && (serialized.length > 0 || hadPrev)) {
        global.StreamingMemoryManager.syncOverlayDebounced(pageModel, record);
      }
      return record;
    }

    get(pageModelOrUid) {
      const key = _pageKey(pageModelOrUid);
      return key ? (this._store.get(key) || null) : null;
    }

    set(pageModelOrUid, record) {
      const key = _pageKey(pageModelOrUid);
      if (!key) return;
      if (!record || !Array.isArray(record.objects) || record.objects.length === 0) {
        this._store.delete(key);
      } else {
        this._store.set(key, {
          version: 1,
          coordSpace: 'pdf_points_72dpi',
          objects: record.objects,
          updatedAt: Date.now()
        });
      }
    }

    hasObjects(pageModelOrUid) {
      const rec = this.get(pageModelOrUid);
      return Boolean(rec && Array.isArray(rec.objects) && rec.objects.length > 0);
    }

    rekey(oldKey, newKey) {
      if (!oldKey || !newKey || oldKey === newKey) return;
      if (this._store.has(oldKey)) {
        const val = this._store.get(oldKey);
        this._store.delete(oldKey);
        this._store.set(newKey, val);
      }
    }

    hydrateToCanvas(pageModel, fc, opts = {}) {
      const rec = this.get(pageModel);
      if (!rec || !Array.isArray(rec.objects) || rec.objects.length === 0 || !fc || typeof fabric === 'undefined') {
        return Promise.resolve(0);
      }
      return new Promise((resolve) => {
        try {
          const cloned = JSON.parse(JSON.stringify(rec.objects));
          fabric.util.enlivenObjects(cloned, (enlivened) => {
            const prevHydrating = this.isHydrating;
            this.isHydrating = true;
            try {
              const byUid = new Map();
              const existingUids = new Set(fc.getObjects().map(o => o && o._objUid).filter(Boolean));
              (enlivened || []).forEach(obj => {
                if (!obj) return;
                if (obj._objUid && existingUids.has(obj._objUid)) return;
                obj._skipHistoryRecord = true;
                fc.add(obj);
                delete obj._skipHistoryRecord;
                if (obj._objUid) byUid.set(obj._objUid, obj);
                if (typeof opts.onObjectRestored === 'function') {
                  try { opts.onObjectRestored(obj, pageModel); } catch (_) {}
                }
              });
              // Re-link linkedTarget / linkedHighlight references
              byUid.forEach(obj => {
                if (obj._linkedTargetId && byUid.has(obj._linkedTargetId)) {
                  obj.linkedTarget = byUid.get(obj._linkedTargetId);
                }
                if (obj._linkedHighlightId && byUid.has(obj._linkedHighlightId)) {
                  obj.linkedHighlight = byUid.get(obj._linkedHighlightId);
                }
              });
              if (typeof opts.zoom === 'number' && opts.zoom > 0) {
                fc.setZoom(opts.zoom);
              }
              fc.forEachObject(o => o.setCoords());
              fc.requestRenderAll();
              resolve(byUid.size);
            } catch (e) {
              console.warn('[OverlayStore] Hydration error:', e);
              resolve(0);
            } finally {
              this.isHydrating = prevHydrating;
            }
          });
        } catch (err) {
          console.warn('[OverlayStore] Enliven parse error:', err);
          resolve(0);
        }
      });
    }

    /**
     * Spins up a temporary 1:1 Fabric canvas for an evicted page during exportPDF()
     * so freehand drawings, highlights, stamps & shapes on evicted pages export with 100% fidelity!
     */
    async createTemporaryExportCanvas(pageModel) {
      if (!this.hasObjects(pageModel) || typeof fabric === 'undefined') return null;
      const el = document.createElement('canvas');
      const w = Math.max(1, Math.round(pageModel.width || 595.28));
      const h = Math.max(1, Math.round(pageModel.height || 841.89));
      el.width = w;
      el.height = h;
      const tempFc = new fabric.Canvas(el, {
        width: w,
        height: h,
        selection: false,
        preserveObjectStacking: true,
        enableRetinaScaling: false
      });
      tempFc.setZoom(1.0);
      await this.hydrateToCanvas(pageModel, tempFc, { zoom: 1.0 });
      return tempFc;
    }

    /**
     * Shifts stored (and mounted) overlay coordinates when server reflow moves text bands vertically.
     */
    applyShiftedBands(pageModel, shiftedBands) {
      if (!pageModel || !Array.isArray(shiftedBands) || shiftedBands.length === 0) return;
      const key = _pageKey(pageModel);
      const shiftY = (topVal) => {
        for (const b of shiftedBands) {
          if (b.pageUid && key && b.pageUid !== key) continue;
          const y0 = Number(b.fromY0 || 0);
          const y1 = Number(b.fromY1 || 99999);
          const dy = Number(b.dy || 0);
          if (Math.abs(dy) > 0.05 && topVal >= y0 - 2 && topVal <= y1 + 2) {
            return dy;
          }
        }
        return 0;
      };

      if (pageModel.fabricCanvas) {
        let changed = false;
        pageModel.fabricCanvas.getObjects().forEach(obj => {
          if (_isTransientFabricObj(obj) || obj.isWatermark) return;
          const dy = shiftY(Number(obj.top || 0));
          if (dy !== 0) {
            obj.set('top', Number(obj.top || 0) + dy);
            obj.setCoords();
            changed = true;
          }
        });
        if (changed) {
          pageModel.fabricCanvas.requestRenderAll();
          this.saveFromCanvas(pageModel);
        }
      } else if (this.hasObjects(pageModel)) {
        const rec = this.get(pageModel);
        let changed = false;
        rec.objects.forEach(o => {
          if (o.isWatermark) return;
          const dy = shiftY(Number(o.top || 0));
          if (dy !== 0) {
            o.top = Number(o.top || 0) + dy;
            changed = true;
          }
        });
        if (changed) {
          this.set(pageModel, rec);
          if (global.StreamingMemoryManager) {
            global.StreamingMemoryManager.syncOverlayDebounced(pageModel, rec);
          }
        }
      }
    }

    clear() {
      this._store.clear();
      this._syncTimers.forEach(t => clearTimeout(t));
      this._syncTimers.clear();
    }

    get size() {
      return this._store.size;
    }
  }

  // 2. LRU CANVAS & FABRIC EVICTION MANAGER (8 Desktop / 4 Mobile)
  class CanvasLRUManager {
    constructor(overlayStore) {
      this.overlayStore = overlayStore;
      this.renderedOrder = new Map(); // pageModel.id -> timestamp (insertion order = LRU -> MRU)
      this.evictionsCount = 0;
    }

    getMaxActivePages() {
      if (typeof global.__PDF_LRU_MAX_PAGES === 'number' && global.__PDF_LRU_MAX_PAGES >= 2) {
        return global.__PDF_LRU_MAX_PAGES;
      }
      return _isMobileViewport() ? 4 : 8;
    }

    getEagerRadius() {
      return _isMobileViewport() ? 1 : 2;
    }

    shouldVirtualize(pageCount) {
      return pageCount > this.getMaxActivePages();
    }

    touch(pageModel, pages, activePageIndex) {
      if (!pageModel || !pageModel.id) return;
      this.renderedOrder.delete(pageModel.id);
      this.renderedOrder.set(pageModel.id, Date.now());
      this.evictIfNeeded(pages, activePageIndex);
    }

    untrack(pageModelOrId) {
      const id = typeof pageModelOrId === 'string' ? pageModelOrId : (pageModelOrId && pageModelOrId.id);
      if (id) this.renderedOrder.delete(id);
    }

    isPinned(pageModel, pageIndex, activePageIndex) {
      if (!pageModel) return false;
      const pw = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);
      if (pw && pw._lazyRenderInProgress) return true;
      if (typeof activePageIndex === 'number' && Math.abs(pageIndex - activePageIndex) <= 2) return true;
      if (pw && pw.isConnected) {
        const vp = document.getElementById('viewport');
        if (vp) {
          const vr = vp.getBoundingClientRect();
          const pr = pw.getBoundingClientRect();
          // Keep 960px buffer pinned (> 850px IntersectionObserver rootMargin)
          const margin = 960;
          const overlap = Math.min(pr.bottom, vr.bottom + margin) - Math.max(pr.top, vr.top - margin);
          if (overlap > 0) return true;
        } else if (pw._isInViewport) {
          return true;
        }
      }
      if (pageModel.fabricCanvas) {
        try {
          if (pageModel.fabricCanvas.getActiveObject()) return true;
          if (pageModel.fabricCanvas.isDrawingMode && pageModel.fabricCanvas._isCurrentlyDrawing) return true;
        } catch (_) {}
      }
      if (global.InlineTextEditor && global.InlineTextEditor.activeEditor && global.InlineTextEditor.activeEditor.pageIndex === pageIndex) {
        return true;
      }
      if (global.InteractiveTableOverlay && global.InteractiveTableOverlay.activeTable && global.InteractiveTableOverlay.activeTable.pageIndex === pageIndex) {
        return true;
      }
      return false;
    }

    evictPage(pageModel) {
      if (!pageModel) return false;
      const pw = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);

      // 1. Persist normalized 72-DPI overlay JSON BEFORE disposing Fabric
      if (pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        try {
          this.overlayStore.saveFromCanvas(pageModel, { skipServerSync: false });
        } catch (err) {
          console.warn('[LRU] Overlay save warning before evict:', err);
        }
        const prevEvicting = this.overlayStore.isEvicting;
        this.overlayStore.isEvicting = true;
        fc._isBeingEvicted = true;
        try {
          fc.off('object:removed');
          fc.off('object:added');
          fc.clear();
          fc.dispose();
        } catch (_) {
        } finally {
          this.overlayStore.isEvicting = prevEvicting;
        }
        pageModel.fabricCanvas = null;
      }

      // 2. Detach per-wrapper pointer listeners so scrolling never leaks
      if (pw) {
        if (global.StreamingMemoryManager && global.StreamingMemoryManager.tileRenderer) {
          global.StreamingMemoryManager.tileRenderer.clearPageTiles(pw);
        }
        if (pw._smartPointerHandler) {
          pw.removeEventListener('mousemove', pw._smartPointerHandler);
          pw._smartPointerHandler = null;
        }
        if (pw._smartMouseDownHandler) {
          pw.removeEventListener('mousedown', pw._smartMouseDownHandler);
          pw._smartMouseDownHandler = null;
        }

        // 3. Release GPU backing store and remove off-screen canvas DOM nodes
        const pdfCanvas = pw.querySelector('.pdf-canvas-layer');
        if (pdfCanvas) {
          try { pdfCanvas.width = 0; pdfCanvas.height = 0; } catch (_) {}
          pdfCanvas.remove();
        }
        pw.querySelectorAll('.canvas-container, .fabric-canvas-layer').forEach(el => {
          el.querySelectorAll('canvas').forEach(c => {
            try { c.width = 0; c.height = 0; } catch (_) {}
          });
          if (el.tagName === 'CANVAS') {
            try { el.width = 0; el.height = 0; } catch (_) {}
          }
          el.remove();
        });
        const textLayer = pw.querySelector('.textLayer');
        if (textLayer) {
          textLayer.innerHTML = '';
        }

        pw._needsLazyRender = true;
        pw._renderedZoom = null;
        pw._renderedRotation = null;
        pw._isEvicted = true;
      }

      pageModel.canvas = null;

      // 4. Release PDF.js decoded image / font caches for this page
      if (pageModel._activePdfjsPage && typeof pageModel._activePdfjsPage.cleanup === 'function') {
        try { pageModel._activePdfjsPage.cleanup(); } catch (_) {}
      }
      pageModel._activePdfjsPage = null;
      delete pageModel.pdfjsPage;

      this.renderedOrder.delete(pageModel.id);
      this.evictionsCount++;
      return true;
    }

    evictIfNeeded(pages, activePageIndex) {
      const maxActive = this.getMaxActivePages();
      if (!Array.isArray(pages) || this.renderedOrder.size <= maxActive) return 0;

      const idToIndex = new Map();
      pages.forEach((p, idx) => { if (p && p.id) idToIndex.set(p.id, idx); });

      let evicted = 0;
      const candidates = Array.from(this.renderedOrder.keys());
      for (const pageId of candidates) {
        if (this.renderedOrder.size <= maxActive) break;
        const idx = idToIndex.get(pageId);
        if (idx === undefined) {
          this.renderedOrder.delete(pageId);
          continue;
        }
        const pm = pages[idx];
        if (this.isPinned(pm, idx, activePageIndex)) continue;
        if (this.evictPage(pm)) evicted++;
      }
      return evicted;
    }

    clear() {
      this.renderedOrder.clear();
    }
  }

  // 3. BOUNDED UNDO BINARY BUFFER BUDGET (~150 MB / 15 HEAVY SNAPSHOTS)
  const MAX_UNDO_RAM_BYTES = 150 * 1024 * 1024;
  const MAX_HEAVY_SNAPSHOTS = 15;
  const BINARY_SNAPSHOT_KEYS = ['prevPdfBytes', 'newPdfBytes', 'prePdfBytes', 'postPdfBytes'];

  function _measureActionBytes(action) {
    if (!action || typeof action !== 'object') return 0;
    let total = 0;
    for (const k of BINARY_SNAPSHOT_KEYS) {
      const v = action[k];
      if (v && typeof v.byteLength === 'number') total += v.byteLength;
    }
    return total;
  }

  function enforceUndoMemoryBudget(undoStack, redoStack) {
    if (!Array.isArray(undoStack)) return 0;
    const calcTotal = () => {
      let bytes = 0;
      let heavyCount = 0;
      const scan = (arr) => {
        if (!Array.isArray(arr)) return;
        for (const a of arr) {
          const b = _measureActionBytes(a);
          if (b > 0) {
            bytes += b;
            heavyCount++;
          }
        }
      };
      scan(undoStack);
      scan(redoStack);
      return { bytes, heavyCount };
    };

    let { bytes, heavyCount } = calcTotal();
    // Trim oldest binary snapshots from redoStack first, then oldest
    const trimFrom = (arr) => {
      if (!Array.isArray(arr)) return;
      for (let i = 0; i < arr.length && (bytes > MAX_UNDO_RAM_BYTES || heavyCount > MAX_HEAVY_SNAPSHOTS); i++) {
        const a = arr[i];
        const b = _measureActionBytes(a);
        if (b > 0) {
          BINARY_SNAPSHOT_KEYS.forEach(k => { if (a[k]) a[k] = null; });
          a._binaryEvictedForMemory = true;
          bytes -= b;
          heavyCount--;
        }
      }
    };

    if (bytes > MAX_UNDO_RAM_BYTES || heavyCount > MAX_HEAVY_SNAPSHOTS) {
      trimFrom(redoStack);
      trimFrom(undoStack);
    }
    return bytes;
  }

  // 4. PRE-FLIGHT FILE & APPEND MEMORY GUARD
  function preflightFileCheck(fileOrSize, filename, opts = {}) {
    const sizeBytes = (typeof fileOrSize === 'number')
      ? fileOrSize
      : ((fileOrSize && typeof fileOrSize.size === 'number') ? fileOrSize.size : (fileOrSize && fileOrSize.byteLength ? fileOrSize.byteLength : 0));
    const lowerName = String(filename || (fileOrSize && fileOrSize.name) || '').toLowerCase();

    for (const ext of DANGEROUS_EXTS) {
      if (lowerName.endsWith(ext)) {
        return {
          ok: false,
          level: 'block',
          reason: `Executable or script extension detected ("${ext}"). Only legitimate PDF files are permitted.`
        };
      }
    }

    const streamingOn = Boolean(opts.streamingMode);
    const isMobile = _isMobileViewport();
    const devMemGb = Number(navigator.deviceMemory || (isMobile ? 4 : 8));
    const existingBytes = Number(opts.existingBytes || 0);
    const combinedBytes = sizeBytes + existingBytes;
    const sizeMb = (sizeBytes / (1024 * 1024)).toFixed(1);

    const hardLimitMb = streamingOn
      ? (isMobile ? 512 : 1024)
      : (isMobile ? 80 : (devMemGb <= 4 ? 120 : 220));
    const warnLimitMb = streamingOn
      ? (isMobile ? 150 : 350)
      : (isMobile ? 35 : 75);

    const maxBytes = hardLimitMb * 1024 * 1024;
    if (sizeBytes > maxBytes) {
      return {
        ok: false,
        level: 'block',
        sizeBytes,
        reason: `This PDF (${sizeMb} MB) exceeds the safe ${hardLimitMb} MB limit for this device (${devMemGb} GB RAM). Please compress or split the file before opening.`
      };
    }

    if (opts.isAppend && combinedBytes > maxBytes * 1.5) {
      return {
        ok: false,
        level: 'block',
        sizeBytes,
        reason: `Appending this PDF (${sizeMb} MB) would exceed the safe combined workspace limit (${Math.round(hardLimitMb * 1.5)} MB).`
      };
    }

    if (sizeBytes > warnLimitMb * 1024 * 1024) {
      return {
        ok: true,
        level: 'warn',
        sizeBytes,
        message: streamingOn
          ? `Large PDF (${sizeMb} MB) detected — uploading in 5 MB chunks with LRU canvas virtualization enabled.`
          : `Large PDF (${sizeMb} MB) detected — LRU canvas virtualization active. Consider using Compress for faster editing.`
      };
    }

    return { ok: true, level: 'ok', sizeBytes };
  }

  // 4B. PHASE 4 — HIGH-ZOOM 512x512 VIEWPORT TILE RENDERER
  class HighZoomTileRenderer {
    constructor() {
      this.tileSize = 512;
      this.maxLiveTiles = 12;
      this._tileOrder = new Map(); // tileKey -> { canvas, pageWrapper }
      this._scrollTimer = null;
      this._renderSeq = 0;
    }

    shouldTile(zoom, cssWidth, cssHeight) {
      return Number(zoom || 1) >= 2.5 || Math.max(Number(cssWidth || 0), Number(cssHeight || 0)) >= 2600;
    }

    clearPageTiles(pageWrapper) {
      if (!pageWrapper) return;
      const layer = pageWrapper.querySelector('.pdf-tile-layer');
      if (layer) {
        layer.querySelectorAll('canvas').forEach(c => {
          try { c.width = 0; c.height = 0; } catch (_) {}
          if (c.dataset && c.dataset.tileKey) this._tileOrder.delete(c.dataset.tileKey);
          c.remove();
        });
        layer.remove();
      }
      pageWrapper._tileZoom = null;
    }

    clearAll() {
      this._tileOrder.forEach(entry => {
        try {
          entry.canvas.width = 0;
          entry.canvas.height = 0;
          entry.canvas.remove();
        } catch (_) {}
      });
      this._tileOrder.clear();
      document.querySelectorAll('.pdf-tile-layer').forEach(el => el.remove());
    }

    _evictOldestTilesIfNeeded(keepKeys) {
      if (this._tileOrder.size <= this.maxLiveTiles) return;
      for (const key of Array.from(this._tileOrder.keys())) {
        if (this._tileOrder.size <= this.maxLiveTiles) break;
        if (keepKeys && keepKeys.has(key)) continue;
        const rec = this._tileOrder.get(key);
        if (rec && rec.canvas) {
          try { rec.canvas.width = 0; rec.canvas.height = 0; } catch (_) {}
          rec.canvas.remove();
        }
        this._tileOrder.delete(key);
      }
    }

    async renderVisibleTiles(pageModel, pdfjsPage, zoom, pixelRatio = 1.5) {
      if (!pageModel || !pdfjsPage) return 0;
      const pw = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);
      if (!pw || !pw.isConnected) return 0;

      const cssWidth = Math.round(pageModel.width * zoom);
      const cssHeight = Math.round(pageModel.height * zoom);
      if (!this.shouldTile(zoom, cssWidth, cssHeight)) {
        this.clearPageTiles(pw);
        return 0;
      }

      const vp = document.getElementById('viewport');
      const vr = vp ? vp.getBoundingClientRect() : { left: 0, top: 0, right: global.innerWidth, bottom: global.innerHeight };
      const pr = pw.getBoundingClientRect();

      // Skip if this page is completely outside viewport + compact prefetch
      const margin = 128;
      if (pr.bottom < vr.top - margin || pr.top > vr.bottom + margin || pr.right < vr.left - margin || pr.left > vr.right + margin) {
        this.clearPageTiles(pw);
        return 0;
      }

      let layer = pw.querySelector('.pdf-tile-layer');
      if (layer && pw._tileZoom !== zoom) {
        this.clearPageTiles(pw);
        layer = null;
      }
      if (!layer) {
        layer = document.createElement('div');
        layer.className = 'pdf-tile-layer';
        layer.style.cssText = 'position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;overflow:hidden;z-index:1;';
        const textLayer = pw.querySelector('.textLayer');
        if (textLayer) pw.insertBefore(layer, textLayer);
        else pw.appendChild(layer);
        pw._tileZoom = zoom;
      }

      const visLeft = Math.max(0, (vr.left - pr.left) - margin);
      const visTop = Math.max(0, (vr.top - pr.top) - margin);
      const visRight = Math.min(cssWidth, (vr.right - pr.left) + margin);
      const visBottom = Math.min(cssHeight, (vr.bottom - pr.top) + margin);

      const ts = this.tileSize;
      const c0 = Math.max(0, Math.floor(visLeft / ts));
      const c1 = Math.max(c0, Math.floor(Math.max(0, visRight - 1) / ts));
      const r0 = Math.max(0, Math.floor(visTop / ts));
      const r1 = Math.max(r0, Math.floor(Math.max(0, visBottom - 1) / ts));

      const wantedKeys = new Set();
      const toRender = [];
      for (let row = r0; row <= r1; row++) {
        for (let col = c0; col <= c1; col++) {
          const x = col * ts;
          const y = row * ts;
          const w = Math.min(ts, cssWidth - x);
          const h = Math.min(ts, cssHeight - y);
          if (w <= 0 || h <= 0) continue;
          const tKey = `${pageModel.id}_${zoom.toFixed(3)}_${col}_${row}`;
          wantedKeys.add(tKey);
          if (!this._tileOrder.has(tKey)) {
            toRender.push({ tKey, x, y, w, h });
          } else {
            const existing = this._tileOrder.get(tKey);
            this._tileOrder.delete(tKey);
            this._tileOrder.set(tKey, existing);
          }
        }
      }

      // Remove stale tiles on this page that scrolled outside viewport
      layer.querySelectorAll('canvas.pdf-tile-canvas').forEach(c => {
        const k = c.dataset.tileKey;
        if (k && !wantedKeys.has(k)) {
          try { c.width = 0; c.height = 0; } catch (_) {}
          this._tileOrder.delete(k);
          c.remove();
        }
      });

      // At >= 250% zoom, 1.25x-1.5x tile DPR already yields 225-378 DPI
      const effDpr = Math.min(1.35, Math.max(1.0, Number(pixelRatio || 1.25)));
      const fullViewport = pdfjsPage.getViewport({ scale: zoom * effDpr, rotation: pageModel.rotation || 0 });
      const seq = ++this._renderSeq;
      let rendered = 0;

      for (const tile of toRender) {
        if (!pw.isConnected || pw._tileZoom !== zoom) break;
        const c = document.createElement('canvas');
        c.className = 'pdf-tile-canvas';
        c.dataset.tileKey = tile.tKey;
        c.width = Math.max(1, Math.round(tile.w * effDpr));
        c.height = Math.max(1, Math.round(tile.h * effDpr));
        c.style.cssText = `position:absolute;left:${tile.x}px;top:${tile.y}px;width:${tile.w}px;height:${tile.h}px;pointer-events:none;`;

        const ctx = c.getContext('2d', { alpha: false });
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, c.width, c.height);

        try {
          const tileTx = [1, 0, 0, 1, -Math.round(tile.x * effDpr), -Math.round(tile.y * effDpr)];
          await pdfjsPage.render({
            canvasContext: ctx,
            viewport: fullViewport,
            transform: tileTx,
            annotationMode: (global.pdfjsLib && global.pdfjsLib.AnnotationMode ? global.pdfjsLib.AnnotationMode.DISABLE : 0)
          }).promise;
          if (typeof global._paintPdfSignatureWidgets === 'function') {
            await global._paintPdfSignatureWidgets(pdfjsPage, ctx, fullViewport, tileTx);
          }
          if (!pw.isConnected || pw._tileZoom !== zoom) {
            c.width = 0; c.height = 0;
            continue;
          }
          layer.appendChild(c);
          this._tileOrder.set(tile.tKey, { canvas: c, pageWrapper: pw });
          this._evictOldestTilesIfNeeded(wantedKeys);
          rendered++;
        } catch (_) {
          try { c.width = 0; c.height = 0; } catch (__) {}
        }
      }
      return rendered;
    }

    scheduleScrollRefresh(engine, zoom) {
      if (!engine || !engine.pages || Number(zoom || 1) < 2.5) return;
      if (this._scrollTimer) clearTimeout(this._scrollTimer);
      this._scrollTimer = setTimeout(async () => {
        this._scrollTimer = null;
        const vp = document.getElementById('viewport');
        if (!vp) return;
        const vr = vp.getBoundingClientRect();
        for (let i = 0; i < engine.pages.length; i++) {
          const pm = engine.pages[i];
          if (!pm || pm.isBlank) continue;
          const pw = pm.pageElement || document.getElementById(`wrapper_${pm.id}`);
          if (!pw) continue;
          const pr = pw.getBoundingClientRect();
          if (pr.bottom >= vr.top - 256 && pr.top <= vr.bottom + 256) {
            const pdfjsPage = pm._activePdfjsPage || await engine.getPDFJSPage(pm);
            if (pdfjsPage) {
              pm._activePdfjsPage = pdfjsPage;
              await this.renderVisibleTiles(pm, pdfjsPage, zoom, Math.min(2.0, global.devicePixelRatio || 1.5));
            }
          } else if (pw.querySelector('.pdf-tile-layer')) {
            this.clearPageTiles(pw);
          }
        }
      }, 60);
    }

    getStats() {
      let estBytes = 0;
      this._tileOrder.forEach(rec => {
        if (rec && rec.canvas) estBytes += (rec.canvas.width * rec.canvas.height * 4);
      });
      return {
        activeTileCount: this._tileOrder.size,
        maxLiveTiles: this.maxLiveTiles,
        tileMemoryBytesEst: estBytes
      };
    }
  }

  // 5. PHASE 2+3+4 STREAMING DOC CLIENT (CHUNKED UPLOAD, RANGE STREAM, SAVE)
  class StreamingMemoryManager {
    constructor() {
      this.overlayStore = new OverlayStore();
      this.lru = new CanvasLRUManager(this.overlayStore);
      this.tileRenderer = new HighZoomTileRenderer();
      this.config = {
        streamingMode: true,
        chunkSizeBytes: 5 * 1024 * 1024,
        maxDocBytes: 1024 * 1024 * 1024,
        qpdfAvailable: false,
        rangeStreamThresholdBytes: 1 * 1024 * 1024,
        autoSanitizeEnabled: true,
        jobSandboxEnabled: true,
        loaded: false
      };
      this.activeServerDocId = null;
      this.activeServerRev = 0;
      this.activeDocLinearized = false;
      this.rangeStreamingActive = false;
      this.lastSecurityReport = null;
      this.canServerUndo = false;
      this.canServerRedo = false;
      this.clientDesynced = false;
      this._pendingSyncs = new Set();
      this.lastUndoRamBytes = 0;
      this._initPromise = null;
    }

    async fetchConfig() {
      if (this.config.loaded) return this.config;
      if (this._initPromise) return this._initPromise;
      this._initPromise = (async () => {
        try {
          const resp = await fetch(_api('/api/streaming/config'), { method: 'GET' });
          if (resp.ok) {
            const data = await resp.json();
            if (data && data.success) {
              this.config.streamingMode = Boolean(data.streamingMode);
              if (data.chunkSizeBytes) this.config.chunkSizeBytes = Number(data.chunkSizeBytes);
              if (data.maxDocBytes) this.config.maxDocBytes = Number(data.maxDocBytes);
              this.config.qpdfAvailable = Boolean(data.qpdfAvailable);
              if (typeof data.rangeStreamThresholdBytes === 'number') {
                this.config.rangeStreamThresholdBytes = data.rangeStreamThresholdBytes;
              }
              this.config.autoSanitizeEnabled = Boolean(data.autoSanitizeEnabled);
              this.config.jobSandboxEnabled = Boolean(data.jobSandboxEnabled);
            }
          }
        } catch (err) {
          console.warn('[Streaming] Could not load streaming config (using fallback):', err);
          this.config.streamingMode = false;
        } finally {
          this.config.loaded = true;
        }
        return this.config;
      })();
      return this._initPromise;
    }

    isStreamingEnabled() {
      return Boolean(this.config.streamingMode);
    }

    preflightCheck(fileOrSize, filename, opts = {}) {
      return preflightFileCheck(fileOrSize, filename, {
        ...opts,
        streamingMode: this.isStreamingEnabled()
      });
    }

    enforceUndoBudget(undoStack, redoStack) {
      this.lastUndoRamBytes = enforceUndoMemoryBudget(undoStack, redoStack);
      return this.lastUndoRamBytes;
    }

    resetDocumentSession() {
      this.overlayStore.clear();
      this.lru.clear();
      if (this.tileRenderer) this.tileRenderer.clearAll();
      this.activeServerDocId = null;
      this.activeServerRev = 0;
      this.activeDocLinearized = false;
      this.rangeStreamingActive = false;
      this.lastSecurityReport = null;
      this.canServerUndo = false;
      this.canServerRedo = false;
      this.clientDesynced = false;
      this._pendingSyncs.clear();
      const oldBanner = document.getElementById('streaming-security-sanitize-banner');
      if (oldBanner) oldBanner.remove();
    }

    /**
     * Phase 4: Displays a clear, non-intrusive security notice whenever active PDF scripts
     * (/JavaScript, /OpenAction, /AA, /Launch, /RichMedia, exec /EmbeddedFiles) were stripped on ingest.
     */
    showSanitizationNotice(securityReport, sourceLabel = 'opened PDF') {
      if (!securityReport || !securityReport.threatsStripped || securityReport.threatsStripped <= 0) return;
      this.lastSecurityReport = securityReport;
      const cats = (securityReport.categories || []).join(', ') || 'active scripts';
      const msg = `Security Protection: Stripped ${securityReport.threatsStripped} active trigger(s) from ${sourceLabel} (${cats}) to protect your browser and downstream PDF readers.`;

      let banner = document.getElementById('streaming-security-sanitize-banner');
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'streaming-security-sanitize-banner';
        banner.setAttribute('role', 'alert');
        banner.style.cssText = 'position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:10050;max-width:760px;background:#fef2f2;color:#991b1b;border:1px solid #fca5a5;border-left:4px solid #dc2626;border-radius:8px;padding:10px 14px;font-size:13.5px;font-family:Inter,Segoe UI,sans-serif;box-shadow:0 8px 24px rgba(15,23,42,0.14);display:flex;align-items:center;gap:12px;';
        document.body.appendChild(banner);
      }
      banner.innerHTML = '';
      const txt = document.createElement('span');
      txt.textContent = msg;
      txt.style.flex = '1';
      const closeBtn = document.createElement('button');
      closeBtn.type = 'button';
      closeBtn.textContent = 'Dismiss';
      closeBtn.style.cssText = 'background:#ffffff;color:#991b1b;border:1px solid #fca5a5;border-radius:5px;padding:3px 10px;font-size:12px;font-weight:600;cursor:pointer;';
      closeBtn.onclick = () => banner.remove();
      banner.appendChild(txt);
      banner.appendChild(closeBtn);
    }

    collectAllOverlays(pages) {
      const out = {};
      if (!Array.isArray(pages)) return out;
      for (const pm of pages) {
        if (!pm) continue;
        const uid = _pageKey(pm);
        if (!uid) continue;
        if (pm.fabricCanvas) {
          const rec = this.overlayStore.saveFromCanvas(pm, { skipServerSync: true });
          if (rec && Array.isArray(rec.objects) && rec.objects.length > 0) {
            out[uid] = rec;
          }
        } else if (this.overlayStore.hasObjects(pm)) {
          out[uid] = this.overlayStore.get(pm);
        }
      }
      return out;
    }

    markClientDesynced(reason = '') {
      this.clientDesynced = true;
      if (reason) console.info('[Streaming] Marked client PDF state ahead of server:', reason);
    }

    async waitForPendingSyncs() {
      if (!this._pendingSyncs || this._pendingSyncs.size === 0) return;
      await Promise.allSettled(Array.from(this._pendingSyncs));
    }

    _arrayBufferToBase64(buf) {
      const u8 = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
      let bin = '';
      for (let i = 0; i < u8.byteLength; i += 8192) {
        bin += String.fromCharCode.apply(null, u8.subarray(i, Math.min(i + 8192, u8.byteLength)));
      }
      return btoa(bin);
    }

    /**
     * ISS-110: Syncs a client-mutated single-page PDF slice (e.g. deletePdfImage, table insert, local page edit)
     * directly to the server streaming store so /api/docs/save NEVER writes stale pre-edit pages!
     */
    syncPageOverride(pageUid, pdfArrayBuffer, opts = {}) {
      const docId = this.activeServerDocId;
      if (!docId || !pageUid || !pdfArrayBuffer || !this.isStreamingEnabled()) {
        return Promise.resolve(null);
      }
      const p = (async () => {
        try {
          const resp = await fetch(_api('/api/docs/page-override'), {
            method: 'POST',
            headers: _authHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({
              docId,
              pageUid,
              pdfBase64: this._arrayBufferToBase64(pdfArrayBuffer),
              sourcePageIndex: typeof opts.sourcePageIndex === 'number' ? opts.sourcePageIndex : 0,
              markRedacted: Boolean(opts.markRedacted),
              action: opts.action || 'CLIENT_PAGE_SYNC',
              details: opts.details || ''
            })
          });
          const json = await resp.json();
          if (!resp.ok || !json || !json.success) {
            throw new Error((json && json.error) || `HTTP ${resp.status}`);
          }
          this.activeServerRev = json.rev || this.activeServerRev;
          if (typeof json.canUndo === 'boolean') this.canServerUndo = json.canUndo;
          if (typeof json.canRedo === 'boolean') this.canServerRedo = json.canRedo;
          return json;
        } catch (err) {
          console.warn('[Streaming] Page override sync failed — marking clientDesynced for safe fallback save:', err);
          this.markClientDesynced(`syncPageOverride(${pageUid}) failed`);
          return null;
        }
      })();
      this._pendingSyncs.add(p);
      p.finally(() => this._pendingSyncs.delete(p));
      return p;
    }

    /**
     * Phase 3: Smart Server-Side Dual-Path Save (Incremental vs. Full Rebuild) + Zero-RAM Streaming Download!
     */
    async saveDocumentSmart(engine, saveFilename, opts = {}) {
      const docId = this.activeServerDocId;
      if (!docId || !this.isStreamingEnabled()) return null;

      await this.waitForPendingSyncs();
      if (this.clientDesynced && !opts.ignoreDesync) {
        return { success: false, stateMismatch: true, error: 'Editor has unsynced local PDF mutations; using browser export.' };
      }

      const overlays = this.collectAllOverlays(engine ? engine.pages : []);
      const expectedPages = (engine && Array.isArray(engine.pages))
        ? engine.pages.map(p => ({
            pageUid: (p && p.pageUid) || null,
            rotation: ((((p && p.rotation) || 0) % 360) + 360) % 360
          }))
        : [];
      const metadata = {
        tzOffsetMinutes: new Date().getTimezoneOffset(),
      };
      try {
        const lp = (typeof global.getLandingUserProfile === 'function') ? global.getLandingUserProfile() : null;
        const fallbackName = (typeof global._getCurrentAppUser === 'function') ? String(global._getCurrentAppUser() || '').trim() : '';
        const uName = (lp && lp.fullName) ? String(lp.fullName).trim() : ((fallbackName && fallbackName !== 'User') ? fallbackName : '');
        const uEmail = (lp && lp.email) ? String(lp.email).trim() : '';
        const excludeEmail = lp ? Boolean(lp.excludeEmailFromPdf) : true;
        metadata.modifierName = uName;
        metadata.modifierEmail = excludeEmail ? '' : uEmail;
        metadata.excludeEmailFromPdf = excludeEmail;
        if (uName) {
          metadata.author = (uEmail && !excludeEmail) ? `${uName} <${uEmail}>` : uName;
        }
        // Include lightweight summary of visual overlays being baked during
        const ovPageCount = Object.keys(overlays || {}).length;
        if (ovPageCount > 0) {
          metadata.sessionActions = [{
            action: 'OVERLAY_BAKE',
            details: `Baked visual annotations/overlays on ${ovPageCount} page(s)`,
            when: new Date().toISOString()
          }];
        }
      } catch (_) {}

      const resp = await fetch(_api('/api/docs/save'), {
        method: 'POST',
        headers: _authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          docId,
          overlays,
          expectedPages,
          redactions: opts.redactions || [],
          metadata,
          password: (engine && engine.docSecurity && engine.docSecurity.currentPassword) || null,
          forceFullRebuild: Boolean(opts.forceFullRebuild)
        })
      });
      const json = await resp.json();
      if (resp.status === 409 && json && json.code === 'STATE_MISMATCH') {
        console.warn('[Streaming] Save state mismatch detected — falling back to exact browser export:', json.error);
        return { success: false, stateMismatch: true, error: json.error };
      }
      if (!resp.ok || !json || !json.success) {
        throw new Error((json && json.error) || `Smart server save failed (HTTP ${resp.status})`);
      }

      // Trigger zero-RAM streaming download via Nginx X-Accel-Redirect /
      if (!opts.skipBrowserDownload && json.downloadUrl) {
        const qParts = [];
        if (global._sessionToken) qParts.push(`token=${encodeURIComponent(global._sessionToken)}`);
        const dlName = (saveFilename || json.filename || 'document.pdf').trim();
        if (dlName) qParts.push(`filename=${encodeURIComponent(dlName)}`);
        const sep = json.downloadUrl.includes('?') ? '&' : '?';
        const qStr = qParts.length ? `${sep}${qParts.join('&')}` : '';
        const dlHref = _api(json.downloadUrl + qStr);
        const a = document.createElement('a');
        a.href = dlHref;
        a.download = dlName;
        a.style.display = 'none';
        document.body.appendChild(a);
        a.click();
        setTimeout(() => a.remove(), 1500);
      }
      return json;
    }

    /**
     * Backwards-compatible alias for uploadDocumentChunked().
     */
    async uploadFileChunked(fileOrBuffer, filename, opts = {}) {
      return this.uploadDocumentChunked(fileOrBuffer, filename, opts);
    }

    /**
     * Uploads a File, Blob, Uint8Array, or ArrayBuffer in 5 MB raw binary chunks (ZERO Base64 overhead!)
     * and finalizes into server disk store -> returns { docId, rev, pages, ... }.
     */
    async uploadDocumentChunked(fileOrBuffer, filename, opts = {}) {
      await this.fetchConfig();
      if (!this.isStreamingEnabled()) return null;

      const isFile = (typeof File !== 'undefined' && fileOrBuffer instanceof File) || (typeof Blob !== 'undefined' && fileOrBuffer instanceof Blob);
      const isView = !isFile && ArrayBuffer.isView(fileOrBuffer);
      const totalBytes = isFile ? fileOrBuffer.size : (fileOrBuffer ? fileOrBuffer.byteLength : 0);
      if (!totalBytes || totalBytes <= 0) return null;

      const purpose = opts.purpose === 'merge' ? 'merge' : 'base';
      const chunkSize = Math.max(512 * 1024, Number(this.config.chunkSizeBytes || (5 * 1024 * 1024)));
      const onProgress = typeof opts.onProgress === 'function' ? opts.onProgress : null;

      // 1. Init upload session
      const initResp = await fetch(_api('/api/docs/init'), {
        method: 'POST',
        headers: _authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          filename: filename || 'document.pdf',
          fileSize: totalBytes,
          purpose,
          docId: opts.docId || null
        })
      });
      const initJson = await initResp.json();
      if (!initResp.ok || !initJson.success) {
        throw new Error((initJson && initJson.error) || `Streaming init failed (HTTP ${initResp.status})`);
      }

      const docId = initJson.docId;
      const uploadId = initJson.uploadId;
      const totalChunks = Math.max(1, Math.ceil(totalBytes / chunkSize));

      // 2. Stream raw binary chunks sequentially
      for (let idx = 0; idx < totalChunks; idx++) {
        const start = idx * chunkSize;
        const end = Math.min(totalBytes, start + chunkSize);
        let chunkBody;
        if (isFile) {
          chunkBody = fileOrBuffer.slice(start, end);
        } else if (isView) {
          chunkBody = new Uint8Array(fileOrBuffer.buffer, fileOrBuffer.byteOffset + start, end - start);
        } else {
          chunkBody = new Uint8Array(fileOrBuffer, start, end - start);
        }

        const chunkResp = await fetch(_api('/api/docs/upload-chunk'), {
          method: 'POST',
          headers: _authHeaders({
            'Content-Type': 'application/octet-stream',
            'X-Doc-Id': docId,
            'X-Upload-Id': uploadId,
            'X-Chunk-Index': String(idx),
            'X-Total-Chunks': String(totalChunks),
            'X-Chunk-Offset': String(start)
          }),
          body: chunkBody
        });
        const chunkJson = await chunkResp.json();
        if (!chunkResp.ok || !chunkJson.success) {
          throw new Error((chunkJson && chunkJson.error) || `Chunk ${idx + 1}/${totalChunks} upload failed`);
        }
        if (onProgress) {
          onProgress((end / totalBytes), idx + 1, totalChunks);
        }
      }

      // 3. Finalize on server disk
      const finUrl = purpose === 'merge' ? _api('/api/docs/merge-finalize') : _api('/api/docs/finalize');
      const finPayload = {
        docId,
        uploadId,
        password: opts.password || null
      };
      if (purpose === 'merge') {
        finPayload.insertIndex = typeof opts.insertIndex === 'number' ? opts.insertIndex : -1;
      }
      const finResp = await fetch(finUrl, {
        method: 'POST',
        headers: _authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(finPayload)
      });
      const finJson = await finResp.json();
      if (!finResp.ok || !finJson.success) {
        throw new Error((finJson && finJson.error) || `Streaming finalize failed (HTTP ${finResp.status})`);
      }

      if (purpose === 'base') {
        this.activeServerDocId = finJson.docId;
        this.activeServerRev = finJson.rev || 1;
        this.activeDocLinearized = Boolean(finJson.isLinearized);
        this.canServerUndo = Boolean(finJson.canUndo);
        this.canServerRedo = Boolean(finJson.canRedo);
        this.clientDesynced = false;
      } else {
        this.activeServerRev = finJson.rev || this.activeServerRev;
        this.canServerUndo = Boolean(finJson.canUndo);
        this.canServerRedo = Boolean(finJson.canRedo);
      }
      if (finJson.securityReport && finJson.securityReport.threatsStripped > 0) {
        this.showSanitizationNotice(finJson.securityReport, purpose === 'merge' ? 'attached PDF' : (filename || 'opened PDF'));
      }
      return finJson;
    }

    /**
     * Fetches a single modified/restored 1-page PDF as raw binary ArrayBuffer (ZERO Base64).
     */
    async fetchSinglePageBytes(docId, pageUid, rev = null) {
      const q = rev ? `?rev=${encodeURIComponent(rev)}` : '';
      const url = _api(`/api/docs/${encodeURIComponent(docId)}/page/${encodeURIComponent(pageUid)}${q}`);
      const resp = await fetch(url, {
        method: 'GET',
        headers: _authHeaders()
      });
      if (!resp.ok) {
        throw new Error(`Failed to fetch single page ${pageUid} (HTTP ${resp.status})`);
      }
      return await resp.arrayBuffer();
    }

    syncOverlayDebounced(pageModel, overlayRecord) {
      const docId = this.activeServerDocId;
      const pageUid = pageModel && pageModel.pageUid;
      if (!docId || !pageUid || !this.isStreamingEnabled()) return;

      const prev = this.overlayStore._syncTimers.get(pageUid);
      if (prev) clearTimeout(prev);

      const timer = setTimeout(() => {
        this.overlayStore._syncTimers.delete(pageUid);
        fetch(_api('/api/docs/overlay'), {
          method: 'POST',
          headers: _authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({
            docId,
            pageUid,
            overlay: overlayRecord || { version: 1, objects: [] },
            recordUndo: false
          })
        }).catch(() => {});
      }, 600);
      this.overlayStore._syncTimers.set(pageUid, timer);
    }

    syncStructureOp(op, params = {}) {
      const docId = this.activeServerDocId;
      if (!docId || !this.isStreamingEnabled()) return Promise.resolve(null);
      const p = (async () => {
        try {
          const resp = await fetch(_api('/api/docs/structure'), {
            method: 'POST',
            headers: _authHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({ docId, op, ...params })
          });
          const json = await resp.json();
          if (resp.ok && json && json.success) {
            this.activeServerRev = json.rev || this.activeServerRev;
            this.canServerUndo = Boolean(json.canUndo);
            this.canServerRedo = Boolean(json.canRedo);
            return json;
          }
          this.markClientDesynced(`syncStructureOp(${op}) rejected (${resp.status})`);
        } catch (err) {
          console.warn('[Streaming] Structure sync note:', err);
          this.markClientDesynced(`syncStructureOp(${op}) failed`);
        }
        return null;
      })();
      this._pendingSyncs.add(p);
      p.finally(() => this._pendingSyncs.delete(p));
      return p;
    }

    async stepServerHistory(direction = 'undo') {
      const docId = this.activeServerDocId;
      if (!docId || !this.isStreamingEnabled()) return null;
      const url = _api(direction === 'redo' ? '/api/docs/redo' : '/api/docs/undo');
      const resp = await fetch(url, {
        method: 'POST',
        headers: _authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ docId })
      });
      const json = await resp.json();
      if (!resp.ok || !json || !json.success) {
        throw new Error((json && json.error) || `Server ${direction} failed`);
      }
      this.activeServerRev = json.rev || this.activeServerRev;
      this.canServerUndo = Boolean(json.canUndo);
      this.canServerRedo = Boolean(json.canRedo);
      return json;
    }

    /**
     * Applies server delta response (affectedPageUids + optional addedPages) directly to engine pages
     * by fetching ONLY the 1-2 changed pages as binary ArrayBuffers!
     */
    async applyServerDeltaPages(engine, data) {
      if (!engine || !data || !data.docId) return [];
      const docId = data.docId;
      const rev = data.rev || this.activeServerRev;
      this.activeServerRev = rev;
      if (typeof data.canUndo === 'boolean') this.canServerUndo = data.canUndo;
      if (typeof data.canRedo === 'boolean') this.canServerRedo = data.canRedo;

      // Sync structural page additions/removals ONLY when server returned a
      if (Array.isArray(data.pages) && data.pages.length > 0 && data.structuralChanged) {
        const existingByUid = new Map();
        engine.pages.forEach(p => { if (p && p.pageUid) existingByUid.set(p.pageUid, p); });
        const rebuilt = [];
        for (const sp of data.pages) {
          let pm = existingByUid.get(sp.pageUid);
          if (!pm) {
            engine.pageCounter++;
            pm = {
              id: `page_${engine.pageCounter}_${Date.now()}`,
              pageUid: sp.pageUid,
              docId: engine.activeDocId,
              serverDocId: docId,
              sourcePdfBytes: null,
              originalPageIndex: 0,
              isBlank: sp.source === 'blank',
              rotation: sp.rotation || 0,
              width: sp.width || 595.28,
              height: sp.height || 841.89,
              viewBox: sp.viewBox || [0, 0, sp.width || 595.28, sp.height || 841.89],
              fabricCanvas: null,
              annotations: [],
              imageRects: []
            };
          } else {
            pm.rotation = sp.rotation || 0;
            pm.width = sp.width || pm.width;
            pm.height = sp.height || pm.height;
          }
          rebuilt.push(pm);
        }
        engine.pages = rebuilt;
      } else if (Array.isArray(data.addedPages) && data.addedPages.length > 0) {
        const existingUids = new Set(engine.pages.map(p => p.pageUid));
        for (const sp of data.addedPages) {
          if (existingUids.has(sp.pageUid)) continue;
          engine.pageCounter++;
          engine.pages.push({
            id: `page_${engine.pageCounter}_${Date.now()}`,
            pageUid: sp.pageUid,
            docId: engine.activeDocId,
            serverDocId: docId,
            sourcePdfBytes: null,
            originalPageIndex: 0,
            isBlank: false,
            rotation: sp.rotation || 0,
            width: sp.width || 595.28,
            height: sp.height || 841.89,
            viewBox: sp.viewBox || [0, 0, sp.width || 595.28, sp.height || 841.89],
            fabricCanvas: null,
            annotations: [],
            imageRects: []
          });
        }
      }

      const affectedUids = Array.isArray(data.affectedPageUids) ? data.affectedPageUids : [];
      const affectedIndices = [];

      for (const uid of affectedUids) {
        const idx = engine.pages.findIndex(p => p && p.pageUid === uid);
        if (idx < 0) continue;
        affectedIndices.push(idx);
        const pageBuf = await this.fetchSinglePageBytes(docId, uid, rev);
        await engine.applySinglePageMutation(idx, pageBuf, null, { fromServerDelta: true });
        if (Array.isArray(data.shiftedBands) && data.shiftedBands.length > 0) {
          this.overlayStore.applyShiftedBands(engine.pages[idx], data.shiftedBands);
        }
      }

      return affectedIndices;
    }

    getStats() {
      const domPdfCanvases = document.querySelectorAll('#pages-container canvas.pdf-canvas-layer').length;
      const domAllCanvases = document.querySelectorAll('#pages-container canvas').length;
      const tileStats = this.tileRenderer ? this.tileRenderer.getStats() : { activeTileCount: 0, maxLiveTiles: 16, tileMemoryBytesEst: 0 };
      return {
        streamingMode: this.isStreamingEnabled(),
        qpdfAvailable: Boolean(this.config.qpdfAvailable),
        jobSandboxEnabled: Boolean(this.config.jobSandboxEnabled),
        autoSanitizeEnabled: Boolean(this.config.autoSanitizeEnabled),
        activeServerDocId: this.activeServerDocId,
        activeServerRev: this.activeServerRev,
        isLinearized: this.activeDocLinearized,
        rangeStreamingActive: this.rangeStreamingActive,
        lastSecurityReport: this.lastSecurityReport,
        canServerUndo: this.canServerUndo,
        canServerRedo: this.canServerRedo,
        maxActivePages: this.lru.getMaxActivePages(),
        lruTrackedPages: this.lru.renderedOrder.size,
        domPdfCanvases,
        domAllCanvases,
        evictionsCount: this.lru.evictionsCount,
        overlayStoredPages: this.overlayStore.size,
        undoRamBytes: this.lastUndoRamBytes,
        activeTileCount: tileStats.activeTileCount,
        tileMemoryBytesEst: tileStats.tileMemoryBytesEst
      };
    }
  }

  global.StreamingMemoryManager = new StreamingMemoryManager();
})(window);
