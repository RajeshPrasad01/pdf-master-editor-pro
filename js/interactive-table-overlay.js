/**
 * interactive-table-overlay.js
 * 
 * Native Interactive Rich-Text Table Component Engine for PDF Editor.
 * Conforms to ISO 32000-1 specifications:
 * - Asynchronous click-to-position table insertion dispatcher preventing page drift
 * - Right margin collision deflection safety boundary (40pt clamp) & dynamic proportional column sizing
 * - Custom inner grid border styling (Solid, Dashed, Dotted, None) & independent color palettes
 * - Clipboard interception pipeline preserving multiline cell integrity (<br> flowable wraps)
 * - Strict baseline 10pt font legibility clamping with downward multiline reflow
 * - Movable transformation widget with dynamic vertical container height footprint calculation
 * - Sub-selection rich-text run-span formatting with block-level DOM node traversal (div, p, blockquote)
 * - Seamless root top-level menu formatting toolbar binding & range caching
 * - Guaranteed transaction committal with isolated try/catch/finally DOM teardown
 * - openpyxl-powered workbook sheet tab switcher and matrix hydration
 */

(function(window) {
  'use strict';

  // Table Safeguard Resource Caps & Allowlists (table_edit_safe_gaurds_v1.txt — Controls 1 & 4)
  const TABLE_MAX_ROWS = 50;
  const TABLE_MAX_COLS = 20;
  const TABLE_MAX_CELL_CHARS = 2000;
  const TABLE_MAX_TOTAL_CHARS = 100000;
  const TABLE_BOTTOM_MARGIN_PT = 40;
  const TABLE_SAFE_COLOR_RE = /^(transparent|#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\)|rgba\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*(?:0|1|0?\.\d+)\s*\))$/i;
  const TABLE_SAFE_FONT_RE = /^[A-Za-z0-9 _,\-]+$/;
  const TABLE_ALLOWED_ALIGN = new Set(['left', 'center', 'right', 'justify']);
  const TABLE_ALLOWED_BORDER = new Set(['solid', 'dashed', 'dotted', 'double', 'none']);
  const TABLE_ALLOWED_WEIGHT = new Set(['normal', 'bold', '400', '500', '600', '700', '800']);
  const TABLE_ALLOWED_STYLE = new Set(['normal', 'italic', 'oblique']);

  function sanitizeTableColor(val, fallback = '#000000') {
    if (val === null || val === undefined || val === '') return fallback;
    const s = String(val).trim();
    return TABLE_SAFE_COLOR_RE.test(s) ? s : fallback;
  }

  function sanitizeTableFont(val, fallback = undefined) {
    if (!val) return fallback;
    const cleaned = String(val).replace(/["']/g, '').trim().slice(0, 64);
    if (cleaned && TABLE_SAFE_FONT_RE.test(cleaned) && cleaned.toLowerCase() !== 'none') {
      return cleaned;
    }
    return fallback;
  }

  function sanitizeTableEnum(val, allowedSet, fallback) {
    if (!val) return fallback;
    const s = String(val).trim().toLowerCase();
    return allowedSet.has(s) ? s : fallback;
  }

  function sanitizePlainCellText(val, maxLen = TABLE_MAX_CELL_CHARS) {
    if (val === null || val === undefined) return '';
    // Strip ASCII control characters (except \n and \t) — plain text only (zero raw HTML)
    let s = String(val).replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    if (s.length > maxLen) s = s.slice(0, maxLen);
    return s;
  }

  // Defensive arithmetic boundary clamps to eliminate NaN crashes across table computations
  function clampNumber(val, fallback, min = -Infinity, max = Infinity) {
    const n = parseFloat(val);
    if (!Number.isFinite(n) || isNaN(n)) return fallback;
    return Math.min(max, Math.max(min, n));
  }

  function clampFontSize(val) {
    return clampNumber(val, 10, 6, 144);
  }

  function clampColumnWidth(val) {
    // Standard column width fallback: 80pt, minimum 40pt
    return clampNumber(val, 80, 40, 2000);
  }

  function clampZoom(val) {
    return clampNumber(val, 1.0, 0.1, 10.0);
  }

  // Helper to convert rgb(r, g, b) or rgba(...) to standard #RRGGBB (returns null for transparent)
  function rgbToHex(colorStr, allowNullTransparent = false) {
    if (!colorStr) return allowNullTransparent ? null : '#000000';
    const s = String(colorStr).trim().toLowerCase();
    if (s === 'transparent' || s === 'initial' || s === 'inherit' || s === 'none') {
      return allowNullTransparent ? null : '#000000';
    }
    if (s.startsWith('#')) {
      if (s.length === 4) {
        return `#${s[1]}${s[1]}${s[2]}${s[2]}${s[3]}${s[3]}`.toUpperCase();
      }
      return s.toUpperCase();
    }
    const match = s.match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (match) {
      if (match[4] !== undefined && parseFloat(match[4]) === 0) {
        return allowNullTransparent ? null : '#000000';
      }
      const r = parseInt(match[1], 10).toString(16).padStart(2, '0');
      const g = parseInt(match[2], 10).toString(16).padStart(2, '0');
      const b = parseInt(match[3], 10).toString(16).padStart(2, '0');
      return `#${r}${g}${b}`.toUpperCase();
    }
    return allowNullTransparent ? null : '#000000';
  }

  function toggleDecorationToken(existingDec, token, forceOn = null) {
    const tokens = new Set(
      String(existingDec || '')
        .split(/\s+/)
        .map(t => t.trim())
        .filter(t => t === 'underline' || t === 'line-through')
    );
    const shouldAdd = forceOn !== null ? Boolean(forceOn) : !tokens.has(token);
    if (shouldAdd) tokens.add(token);
    else tokens.delete(token);
    return tokens.size > 0 ? Array.from(tokens).join(' ') : 'none';
  }

  // Convert ArrayBuffer to Base64
  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    const len = bytes.byteLength;
    for (let k = 0; k < len; k += 8192) {
      binary += String.fromCharCode.apply(null, bytes.subarray(k, Math.min(k + 8192, len)));
    }
    return btoa(binary);
  }

  // Block-level HTML elements that define structural line boundaries
  const BLOCK_TAGS = new Set([
    'div', 'p', 'blockquote', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'section', 'article', 'tr', 'table', 'header', 'footer'
  ]);

  class InteractiveTableOverlayManager {
    constructor() {
      this.activeTable = null;
      this.pendingPlacement = null;
      this.initialized = false;
      this._onPlacementClick = null;
      this._onPlacementKeyDown = null;

      // Global state interceptor hooks & range caching for root toolbar binding
      this._activeFocusedCell = null;
      this._cachedSelectionRange = null;
      this._rangeTimestamp = 0;
      this._isCommitting = false;

      // Multi-cell selection tracking
      this.selectedCells = new Set();
      this._anchorCell = null;
      this._isDragSelecting = false;

      // openpyxl imported workbook cache
      this._importedMatrixData = null;
      this._importedRawFileBase64 = null;
      this._importedFilename = null;
      this._sheetLoadToken = 0;
    }

    liquidateState() {
      this.exitPlacementMode();
      if (this.activeTable) {
        // Never restore onto liquidated document
        this.activeTable.originalRecord = null;
        this.destroyActiveTable();
      }
      document.querySelectorAll('.inserted-table-boundary, .interactive-table-container').forEach(el => {
        try { el.remove(); } catch (_) {}
      });
      this.clearSelection();
      this._activeFocusedCell = null;
      this._cachedSelectionRange = null;
      this._rangeTimestamp = 0;
      this._importedMatrixData = null;
      this._importedRawFileBase64 = null;
      this._importedFilename = null;
      this._isCommitting = false;
    }

    init() {
      if (this.initialized) return;
      this.initialized = true;

      this.initModalListeners();
      this.initGlobalListeners();
      this.initSelectionTracker();
    }

    clearSelection() {
      if (this.selectedCells) {
        this.selectedCells.forEach(cell => {
          cell.classList.remove('table-cell-selected');
        });
        this.selectedCells.clear();
      }
      this._anchorCell = null;
    }

    selectCell(cell, additive = false) {
      if (!additive) {
        this.clearSelection();
      }
      if (cell) {
        this.selectedCells.add(cell);
        cell.classList.add('table-cell-selected');
        this._activeFocusedCell = cell;
        this._anchorCell = cell;
      }
    }

    toggleCellSelection(cell) {
      if (!cell) return;
      if (this.selectedCells.has(cell)) {
        this.selectedCells.delete(cell);
        cell.classList.remove('table-cell-selected');
        if (this._activeFocusedCell === cell) {
          this._activeFocusedCell = this.selectedCells.values().next().value || null;
        }
      } else {
        this.selectedCells.add(cell);
        cell.classList.add('table-cell-selected');
        this._activeFocusedCell = cell;
        this._anchorCell = cell;
      }
    }

    selectCellRange(startCell, endCell) {
      if (!startCell || !endCell || !this.activeTable || !this.activeTable.gridEl) return;
      this.clearSelection();

      const getCoord = (c) => {
        const isHeader = c.classList.contains('table-header-cell');
        const row = isHeader ? -1 : parseInt(c.dataset.row, 10);
        const col = parseInt(c.dataset.col, 10);
        return { row: isNaN(row) ? -1 : row, col: isNaN(col) ? 0 : col };
      };

      const c1 = getCoord(startCell);
      const c2 = getCoord(endCell);

      const minR = Math.min(c1.row, c2.row);
      const maxR = Math.max(c1.row, c2.row);
      const minC = Math.min(c1.col, c2.col);
      const maxC = Math.max(c1.col, c2.col);

      const allCells = this.activeTable.gridEl.querySelectorAll('.table-header-cell, .interactive-table-cell');
      allCells.forEach(cell => {
        const pos = getCoord(cell);
        if (pos.row >= minR && pos.row <= maxR && pos.col >= minC && pos.col <= maxC) {
          this.selectedCells.add(cell);
          cell.classList.add('table-cell-selected');
        }
      });
      this._anchorCell = startCell;
      this._activeFocusedCell = endCell;
    }

    selectAllCells() {
      if (!this.activeTable || !this.activeTable.gridEl) return;
      this.clearSelection();
      const allCells = this.activeTable.gridEl.querySelectorAll('.table-header-cell, .interactive-table-cell');
      allCells.forEach(cell => {
        this.selectedCells.add(cell);
        cell.classList.add('table-cell-selected');
      });
      if (allCells.length > 0) {
        this._activeFocusedCell = allCells[0];
        this._anchorCell = allCells[0];
      }
    }

    /**
     * Tracks the user's active text selection inside table cells to preserve
     * formatting selection even across subtle focus transitions.
     */
    initSelectionTracker() {
      document.addEventListener('selectionchange', () => {
        const sel = window.getSelection();
        if (sel && sel.rangeCount > 0) {
          const anchorNode = sel.anchorNode;
          const cell = anchorNode ? (anchorNode.nodeType === Node.ELEMENT_NODE ? anchorNode.closest('.interactive-table-cell, .table-header-cell') : anchorNode.parentElement?.closest('.interactive-table-cell, .table-header-cell')) : null;
          if (cell) {
            this._activeFocusedCell = cell;
            this._cachedSelectionRange = sel.getRangeAt(0).cloneRange();
            this._rangeTimestamp = Date.now();
            this.syncRootToolbarState();
          }
        }
      });
    }

    cacheSelection() {
      const sel = window.getSelection();
      if (sel && sel.rangeCount > 0) {
        this._cachedSelectionRange = sel.getRangeAt(0).cloneRange();
        this._rangeTimestamp = Date.now();
      }
    }

    hasActiveCellFocus() {
      if (!this.activeTable) return false;
      if (this.selectedCells && this.selectedCells.size > 0) {
        Array.from(this.selectedCells).forEach(c => {
          if (!c || !c.isConnected) this.selectedCells.delete(c);
        });
        if (this.selectedCells.size > 0) return true;
      }
      if (!this._activeFocusedCell) return false;
      if (!this._activeFocusedCell.isConnected) {
        this._activeFocusedCell = null;
        this._cachedSelectionRange = null;
        return false;
      }
      if (document.activeElement === this._activeFocusedCell || this._activeFocusedCell.contains(document.activeElement)) {
        return true;
      }
      const activeEl = document.activeElement;
      const isToolbarControl = activeEl && (
        activeEl.closest('.header-toolbar, .floating-toolbar, #top-toolbar, .toolbar, .font-control, .action-buttons, .interactive-table-toolbar, .pro-slim-header, .pro-dropdown-panel, .secondary-toolbar') ||
        activeEl.id === 'tool-font-family' ||
        activeEl.id === 'tool-font-size' ||
        activeEl.id === 'tool-color'
      );
      if (isToolbarControl) return true;
      return (Date.now() - this._rangeTimestamp < 60000);
    }

    getActiveCell() {
      return this._activeFocusedCell;
    }

    restoreCellSelection() {
      if (!this._activeFocusedCell || !this._activeFocusedCell.isConnected) return false;
      this._activeFocusedCell.focus();
      if (this._cachedSelectionRange) {
        const sel = window.getSelection();
        if (sel) {
          sel.removeAllRanges();
          sel.addRange(this._cachedSelectionRange);
        }
      }
      return true;
    }

    /**
     * Applies styling formatting directly to an individual cell DOM node and data model.
     */
    applyFormattingToCell(cell, cmd, val = null, targetState = null) {
      if (!cell) return;
      switch (cmd) {
        case 'bold': {
          const targetWeight = targetState || ((cell.style.fontWeight === 'bold' || Array.from(cell.querySelectorAll('*')).some(el => el.style.fontWeight === 'bold' || el.tagName === 'B' || el.tagName === 'STRONG')) ? 'normal' : 'bold');
          cell.style.fontWeight = targetWeight;
          cell.querySelectorAll('*').forEach(s => s.style.fontWeight = targetWeight);
          break;
        }
        case 'italic': {
          const targetStyle = targetState || ((cell.style.fontStyle === 'italic' || Array.from(cell.querySelectorAll('*')).some(el => el.style.fontStyle === 'italic' || el.tagName === 'I' || el.tagName === 'EM')) ? 'normal' : 'italic');
          cell.style.fontStyle = targetStyle;
          cell.querySelectorAll('*').forEach(s => s.style.fontStyle = targetStyle);
          break;
        }
        case 'underline': {
          const forceOn = targetState === 'underline' ? true : (targetState === 'none' ? false : null);
          const nextDec = toggleDecorationToken(cell.style.textDecoration, 'underline', forceOn);
          cell.style.textDecoration = nextDec;
          cell.querySelectorAll('*').forEach(s => { s.style.textDecoration = toggleDecorationToken(s.style.textDecoration, 'underline', nextDec.includes('underline')); });
          break;
        }
        case 'strikethrough': {
          const forceOn = targetState === 'line-through' ? true : (targetState === 'none' ? false : null);
          const nextDec = toggleDecorationToken(cell.style.textDecoration, 'line-through', forceOn);
          cell.style.textDecoration = nextDec;
          cell.querySelectorAll('*').forEach(s => { s.style.textDecoration = toggleDecorationToken(s.style.textDecoration, 'line-through', nextDec.includes('line-through')); });
          break;
        }
        case 'color':
        case 'foreColor': {
          const col = val || '#000000';
          cell.style.color = col;
          cell.querySelectorAll('*').forEach(s => s.style.color = col);
          break;
        }
        case 'fontFamily':
        case 'fontName': {
          if (val) {
            cell.style.fontFamily = val;
            cell.querySelectorAll('*').forEach(s => s.style.fontFamily = val);
          }
          break;
        }
        case 'fontSize': {
          const clampedSize = clampFontSize(val);
          const zoom = clampZoom(window.currentZoom || 1.0);
          cell.dataset.fontSizePt = String(clampedSize);
          cell.style.fontSize = `${(clampedSize * zoom).toFixed(2)}pt`;
          cell.querySelectorAll('*').forEach(s => {
            s.dataset.fontSizePt = String(clampedSize);
            s.style.fontSize = `${(clampedSize * zoom).toFixed(2)}pt`;
          });
          break;
        }
        case 'alignment':
        case 'alignLeft':
        case 'alignCenter':
        case 'alignRight': {
          let align = 'left';
          if (cmd === 'alignCenter' || val === 'center') align = 'center';
          else if (cmd === 'alignRight' || val === 'right') align = 'right';
          else if (cmd === 'alignLeft' || val === 'left') align = 'left';
          cell.style.textAlign = align;
          const colIdx = parseInt(cell.dataset.col, 10);
          if (!isNaN(colIdx) && this.activeTable && this.activeTable.data) {
            const rowIdx = parseInt(cell.dataset.row, 10);
            if (!isNaN(rowIdx) && this.activeTable.data.rows[rowIdx]) {
              const cellObj = this.activeTable.data.rows[rowIdx].cells.find(c => c.colIndex === colIdx);
              if (cellObj) cellObj.align = align;
            } else if (cell.classList.contains('table-header-cell')) {
              const colObj = this.activeTable.data.columns[colIdx];
              if (colObj) colObj.align = align;
            }
          }
          break;
        }
        case 'backgroundColor':
        case 'cellBackground': {
          const bgCol = val || '#ffffff';
          cell.style.backgroundColor = bgCol;
          const colIdx = parseInt(cell.dataset.col, 10);
          if (!isNaN(colIdx) && this.activeTable && this.activeTable.data) {
            const rowIdx = parseInt(cell.dataset.row, 10);
            if (!isNaN(rowIdx) && this.activeTable.data.rows[rowIdx]) {
              const cellObj = this.activeTable.data.rows[rowIdx].cells.find(c => c.colIndex === colIdx);
              if (cellObj) cellObj.backgroundColor = bgCol;
            } else if (cell.classList.contains('table-header-cell')) {
              const colObj = this.activeTable.data.columns[colIdx];
              if (colObj) colObj.backgroundColor = bgCol;
            }
          }
          break;
        }
      }
    }

    /**
     * Executes formatting command dispatched from root top-level toolbar
     * directly on the active contenteditable table cell or multi-cell selection.
     */
    executeFormattingCommand(cmd, val = null) {
      if (!this.hasActiveCellFocus()) return false;

      // Handle multi-cell batch formatting if multiple cells are selected
      if (this.selectedCells && this.selectedCells.size > 1) {
        const targetCells = Array.from(this.selectedCells);
        let targetState = null;
        if (cmd === 'bold') {
          const firstBold = targetCells[0].style.fontWeight === 'bold' || Array.from(targetCells[0].querySelectorAll('*')).some(el => el.style.fontWeight === 'bold' || el.tagName === 'B' || el.tagName === 'STRONG');
          targetState = firstBold ? 'normal' : 'bold';
        } else if (cmd === 'italic') {
          const firstItalic = targetCells[0].style.fontStyle === 'italic' || Array.from(targetCells[0].querySelectorAll('*')).some(el => el.style.fontStyle === 'italic' || el.tagName === 'I' || el.tagName === 'EM');
          targetState = firstItalic ? 'normal' : 'italic';
        } else if (cmd === 'underline') {
          const firstUnder = (targetCells[0].style.textDecoration || '').includes('underline');
          targetState = firstUnder ? 'none' : 'underline';
        }

        targetCells.forEach(cell => {
          this.applyFormattingToCell(cell, cmd, val, targetState);
        });

        this.syncDOMIntoData();
        this.updateContainerHeightFootprint();
        this.syncRootToolbarState();
        return true;
      }

      this.restoreCellSelection();

      document.execCommand('styleWithCSS', false, true);

      switch (cmd) {
        case 'bold': {
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
            document.execCommand('bold', false, null);
          } else if (this._activeFocusedCell) {
            const isCurrentlyBold = this._activeFocusedCell.style.fontWeight === 'bold' ||
              parseInt(this._activeFocusedCell.style.fontWeight, 10) >= 600 ||
              Array.from(this._activeFocusedCell.querySelectorAll('*')).some(el => el.style.fontWeight === 'bold' || parseInt(el.style.fontWeight, 10) >= 600 || el.tagName === 'B' || el.tagName === 'STRONG');
            const targetWeight = isCurrentlyBold ? 'normal' : 'bold';
            this._activeFocusedCell.style.fontWeight = targetWeight;
            this._activeFocusedCell.querySelectorAll('*').forEach(s => s.style.fontWeight = targetWeight);
          }
          break;
        }
        case 'italic': {
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
            document.execCommand('italic', false, null);
          } else if (this._activeFocusedCell) {
            const isCurrentlyItalic = this._activeFocusedCell.style.fontStyle === 'italic' ||
              Array.from(this._activeFocusedCell.querySelectorAll('*')).some(el => el.style.fontStyle === 'italic' || el.tagName === 'I' || el.tagName === 'EM');
            const targetStyle = isCurrentlyItalic ? 'normal' : 'italic';
            this._activeFocusedCell.style.fontStyle = targetStyle;
            this._activeFocusedCell.querySelectorAll('*').forEach(s => s.style.fontStyle = targetStyle);
          }
          break;
        }
        case 'underline': {
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
            document.execCommand('underline', false, null);
          } else if (this._activeFocusedCell) {
            this.applyFormattingToCell(this._activeFocusedCell, 'underline');
          }
          break;
        }
        case 'strikethrough': {
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
            document.execCommand('strikeThrough', false, null);
          } else if (this._activeFocusedCell) {
            this.applyFormattingToCell(this._activeFocusedCell, 'strikethrough');
          }
          break;
        }
        case 'color':
        case 'foreColor': {
          const col = val || '#000000';
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
            try {
              const range = sel.getRangeAt(0);
              const span = document.createElement('span');
              span.style.color = col;
              span.appendChild(range.extractContents());
              span.querySelectorAll('*').forEach(el => el.style.color = col);
              range.insertNode(span);
              range.selectNodeContents(span);
              sel.removeAllRanges();
              sel.addRange(range);
            } catch (_) {
              document.execCommand('foreColor', false, col);
            }
          } else if (this._activeFocusedCell) {
            this._activeFocusedCell.style.color = col;
            this._activeFocusedCell.querySelectorAll('*').forEach(s => s.style.color = col);
          }
          break;
        }
        case 'highlight':
        case 'hiliteColor':
          document.execCommand('hiliteColor', false, val || '#ffff00');
          break;
        case 'redact': {
          const sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
            const range = sel.getRangeAt(0);
            const span = document.createElement('span');
            span.style.backgroundColor = '#000000';
            span.style.color = '#000000';
            span.style.borderRadius = '2px';
            try {
              span.appendChild(range.extractContents());
              range.insertNode(span);
              range.selectNodeContents(span);
              sel.removeAllRanges();
              sel.addRange(range);
            } catch (_) {
              document.execCommand('hiliteColor', false, '#000000');
              document.execCommand('foreColor', false, '#000000');
            }
          } else if (this._activeFocusedCell) {
            this._activeFocusedCell.style.backgroundColor = '#000000';
            this._activeFocusedCell.style.color = '#000000';
            this._activeFocusedCell.querySelectorAll('*').forEach(s => {
              s.style.backgroundColor = '#000000';
              s.style.color = '#000000';
            });
          }
          break;
        }
        case 'fontFamily':
        case 'fontName': {
          if (val) {
            const sel = window.getSelection();
            if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
              try {
                const range = sel.getRangeAt(0);
                const span = document.createElement('span');
                span.style.fontFamily = val;
                span.appendChild(range.extractContents());
                span.querySelectorAll('*').forEach(el => el.style.fontFamily = val);
                range.insertNode(span);
                range.selectNodeContents(span);
                sel.removeAllRanges();
                sel.addRange(range);
              } catch (_) {
                document.execCommand('fontName', false, val);
              }
            } else if (this._activeFocusedCell) {
              this._activeFocusedCell.style.fontFamily = val;
              this._activeFocusedCell.querySelectorAll('*').forEach(s => s.style.fontFamily = val);
            }
          }
          break;
        }
        case 'fontSize': {
          const clampedSize = clampFontSize(val);
          const zoom = clampZoom(window.currentZoom || 1.0);
          const scaledCss = `${(clampedSize * zoom).toFixed(2)}pt`;
          const sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
            const range = sel.getRangeAt(0);
            try {
              const span = document.createElement('span');
              span.dataset.fontSizePt = String(clampedSize);
              span.style.fontSize = scaledCss;
              span.appendChild(range.extractContents());
              span.querySelectorAll('*').forEach(el => {
                el.dataset.fontSizePt = String(clampedSize);
                el.style.fontSize = scaledCss;
              });
              range.insertNode(span);
              range.selectNodeContents(span);
              sel.removeAllRanges();
              sel.addRange(range);
            } catch (_) {
              if (this._activeFocusedCell) {
                this._activeFocusedCell.dataset.fontSizePt = String(clampedSize);
                this._activeFocusedCell.style.fontSize = scaledCss;
                this._activeFocusedCell.querySelectorAll('*').forEach(s => {
                  s.dataset.fontSizePt = String(clampedSize);
                  s.style.fontSize = scaledCss;
                });
              }
            }
          } else if (this._activeFocusedCell) {
            this._activeFocusedCell.dataset.fontSizePt = String(clampedSize);
            this._activeFocusedCell.style.fontSize = scaledCss;
            this._activeFocusedCell.querySelectorAll('*').forEach(s => {
              s.dataset.fontSizePt = String(clampedSize);
              s.style.fontSize = scaledCss;
            });
          }
          break;
        }
        case 'alignment':
        case 'alignLeft':
        case 'alignCenter':
        case 'alignRight': {
          let align = 'left';
          if (cmd === 'alignCenter' || val === 'center') align = 'center';
          else if (cmd === 'alignRight' || val === 'right') align = 'right';
          else if (cmd === 'alignLeft' || val === 'left') align = 'left';

          if (this._activeFocusedCell) {
            this._activeFocusedCell.style.textAlign = align;
            const colIdx = parseInt(this._activeFocusedCell.dataset.col, 10);
            if (!isNaN(colIdx) && this.activeTable && this.activeTable.data) {
              const rowIdx = parseInt(this._activeFocusedCell.dataset.row, 10);
              if (!isNaN(rowIdx) && this.activeTable.data.rows[rowIdx]) {
                const cellObj = this.activeTable.data.rows[rowIdx].cells.find(c => c.colIndex === colIdx);
                if (cellObj) cellObj.align = align;
              } else if (this._activeFocusedCell.classList.contains('table-header-cell')) {
                const colObj = this.activeTable.data.columns[colIdx];
                if (colObj) colObj.align = align;
              }
            }
          }
          break;
        }
        default:
          try {
            document.execCommand(cmd, false, val);
          } catch (e) {
            console.warn('[InteractiveTable] execCommand failed:', cmd, e);
          }
      }

      this.cacheSelection();
      this.syncDOMIntoData();
      this.updateContainerHeightFootprint();
      this.syncRootToolbarState();
      return true;
    }

    /**
     * Synchronizes root top-level menu formatting toolbar buttons with current cell typography.
     */
    syncRootToolbarState() {
      if (!this._activeFocusedCell) return;

      const computed = window.getComputedStyle(this._activeFocusedCell);
      const isBold = computed.fontWeight === 'bold' || parseInt(computed.fontWeight, 10) >= 600 || document.queryCommandState('bold');
      const isItalic = computed.fontStyle === 'italic' || document.queryCommandState('italic');
      const isUnderline = computed.textDecorationLine?.includes('underline') || document.queryCommandState('underline');
      const isStrike = computed.textDecorationLine?.includes('line-through') || document.queryCommandState('strikeThrough');

      const btnBold = document.getElementById('btn-bold');
      const btnItalic = document.getElementById('btn-italic');
      const btnUnderline = document.getElementById('btn-underline');
      const btnStrikethrough = document.getElementById('btn-strikethrough');
      const btnAlignLeft = document.getElementById('btn-align-left');
      const btnAlignCenter = document.getElementById('btn-align-center');
      const btnAlignRight = document.getElementById('btn-align-right');
      const toolFontFamily = document.getElementById('tool-font-family');
      const toolFontSize = document.getElementById('tool-font-size');
      const toolColor = document.getElementById('tool-color');

      if (btnBold) btnBold.classList.toggle('active', !!isBold);
      if (btnItalic) btnItalic.classList.toggle('active', !!isItalic);
      if (btnUnderline) btnUnderline.classList.toggle('active', !!isUnderline);
      if (btnStrikethrough) btnStrikethrough.classList.toggle('active', !!isStrike);

      const textAlign = computed.textAlign || 'left';
      if (btnAlignLeft) btnAlignLeft.classList.toggle('active', textAlign === 'left' || textAlign === 'start');
      if (btnAlignCenter) btnAlignCenter.classList.toggle('active', textAlign === 'center');
      if (btnAlignRight) btnAlignRight.classList.toggle('active', textAlign === 'right');

      if (toolColor && computed.color) {
        toolColor.value = rgbToHex(computed.color);
      }
      if (toolFontSize && computed.fontSize) {
        const storedPt = parseFloat(this._activeFocusedCell.dataset.fontSizePt);
        const zoom = clampZoom(window.currentZoom || 1.0);
        const ptSize = Number.isFinite(storedPt) ? Math.round(storedPt) : (Math.round((parseFloat(computed.fontSize) * 0.75) / zoom) || 10);
        toolFontSize.value = String(clampFontSize(ptSize));
      }
      if (toolFontFamily && computed.fontFamily) {
        const cleanFont = computed.fontFamily.replace(/["']/g, '').split(',')[0].trim().toLowerCase();
        const option = Array.from(toolFontFamily.options).find(opt =>
          opt.value.toLowerCase().includes(cleanFont) || opt.textContent.trim().toLowerCase() === cleanFont
        );
        if (option) toolFontFamily.value = option.value;
      }
    }

    /**
     * Modal bindings with Asynchronous Click-to-Position Dispatcher,
     * Inner Grid border style/color, and openpyxl file import & sheet tabs.
     */
    initModalListeners() {
      const modal = document.getElementById('modal-table-config');
      const btnApply = document.getElementById('btn-apply-table');
      const btnClose = document.getElementById('btn-close-table-modal');
      const btnCancel = document.getElementById('btn-cancel-table');

      // openpyxl import controls
      const fileInput = document.getElementById('table-import-file');
      const btnImportFile = document.getElementById('btn-import-table-file');
      const importStatus = document.getElementById('table-import-status');
      const sheetsContainer = document.getElementById('table-import-sheets-container');
      const sheetTabsWrap = document.getElementById('table-sheet-picker-tabs');
      const dimensionsBadge = document.getElementById('table-import-dimensions-badge');
      const rowsInput = document.getElementById('table-rows-input');
      const colsInput = document.getElementById('table-cols-input');

      const resetImportState = () => {
        this._importedMatrixData = null;
        this._importedRawFileBase64 = null;
        this._importedFilename = null;
        if (fileInput) fileInput.value = '';
        if (importStatus) {
          importStatus.style.display = 'none';
          importStatus.textContent = '';
        }
        if (sheetsContainer) sheetsContainer.style.display = 'none';
        if (sheetTabsWrap) sheetTabsWrap.innerHTML = '';
        if (dimensionsBadge) dimensionsBadge.textContent = '';
        if (rowsInput) rowsInput.disabled = false;
        if (colsInput) colsInput.disabled = false;
      };

      const closeModal = () => {
        if (modal) modal.classList.remove('active');
        resetImportState();
      };

      if (btnClose) btnClose.addEventListener('click', closeModal);
      if (btnCancel) {
        btnCancel.addEventListener('click', () => {
          closeModal();
          this.exitPlacementMode();
        });
      }

      // Trigger hidden file picker
      if (btnImportFile && fileInput) {
        btnImportFile.addEventListener('click', () => {
          fileInput.click();
        });

        fileInput.addEventListener('change', async (e) => {
          const file = e.target.files && e.target.files[0];
          if (!file) return;

          const filename = file.name;
          this._importedFilename = filename;

          if (importStatus) {
            importStatus.style.display = 'block';
            importStatus.style.color = '#2563eb';
            importStatus.textContent = `Analyzing ${filename}...`;
          }

          const reader = new FileReader();
          reader.onerror = () => {
            const msg = `Could not read file "${filename}". Please retry with a valid .xlsx, .csv, or .tsv file.`;
            if (importStatus) {
              importStatus.style.color = '#dc2626';
              importStatus.textContent = msg;
            }
            if (typeof window.showToast === 'function') window.showToast(msg, 'error', 4000);
          };
          reader.onload = async (ev) => {
            const base64Data = ev.target.result;
            this._importedRawFileBase64 = base64Data;

            try {
              // 1. Inspect workbook/file structure
              const inspectUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/import-table/inspect') : '/api/import-table/inspect';
              const inspectRes = await fetch(inspectUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ file_base64: base64Data, filename })
              });
              if (!inspectRes.ok) {
                throw new Error(`Server returned HTTP ${inspectRes.status} while inspecting file`);
              }
              const inspectData = await inspectRes.json();
              if (!inspectData.success) {
                throw new Error(inspectData.error || 'Failed to inspect table workbook');
              }

              const sheets = inspectData.sheetNames || ['Sheet1'];
              if (sheetTabsWrap) {
                sheetTabsWrap.innerHTML = '';
                sheets.forEach((sheetName, sIdx) => {
                  const tabBtn = document.createElement('button');
                  tabBtn.type = 'button';
                  tabBtn.className = `table-sheet-tab-btn ${sIdx === 0 ? 'active' : ''}`;
                  tabBtn.textContent = sheetName;
                  tabBtn.dataset.sheet = sheetName;
                  tabBtn.addEventListener('click', async () => {
                    sheetTabsWrap.querySelectorAll('.table-sheet-tab-btn').forEach(b => b.classList.remove('active'));
                    tabBtn.classList.add('active');
                    await loadSheetData(sheetName, inspectData.delimiter);
                  });
                  sheetTabsWrap.appendChild(tabBtn);
                });
              }

              if (sheetsContainer) sheetsContainer.style.display = 'block';

              // 2. Extract first sheet
              await loadSheetData(sheets[0], inspectData.delimiter);

              if (importStatus) {
                importStatus.style.color = '#059669';
                importStatus.textContent = `Successfully loaded ${filename}`;
              }
            } catch (err) {
              console.error('[Table Import Error]', err);
              const friendlyMsg = sanitizeImportError(err);
              if (importStatus) {
                importStatus.style.color = '#dc2626';
                importStatus.textContent = friendlyMsg;
              }
              if (typeof window.showToast === 'function') {
                window.showToast(friendlyMsg, 'error', 5000);
              }
            }
          };
          reader.readAsDataURL(file);
        });
      }

      function sanitizeImportError(err) {
        const msg = String(err && err.message ? err.message : err);
        if (/zip file|badzip|corrupt|invalidfile|unicodedecode/i.test(msg)) {
          return "The uploaded file is not a valid or supported spreadsheet. Please choose a valid .xlsx, .csv, or .tsv file.";
        }
        return msg;
      }

      const loadSheetData = async (sheetName, delimiter = null) => {
        if (!this._importedRawFileBase64) return;
        const seqToken = ++this._sheetLoadToken;
        if (importStatus) {
          importStatus.style.display = 'block';
          importStatus.style.color = '#2563eb';
          importStatus.textContent = `Extracting ${sheetName}...`;
        }

        try {
          const extractUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/import-table/extract') : '/api/import-table/extract';
          const extractRes = await fetch(extractUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              file_base64: this._importedRawFileBase64,
              filename: this._importedFilename,
              sheetName,
              delimiter
            })
          });
          if (!extractRes.ok) {
            throw new Error(`Server returned HTTP ${extractRes.status} while extracting sheet`);
          }
          const extractData = await extractRes.json();
          if (seqToken !== this._sheetLoadToken) return;
          if (!extractData.success) {
            throw new Error(extractData.error || 'Failed to extract sheet data');
          }

          this._importedMatrixData = extractData;

          // Keep row and column inputs unlocked and editable
          if (rowsInput) {
            rowsInput.value = extractData.numRows || extractData.rows.length;
            rowsInput.disabled = false;
          }
          if (colsInput) {
            colsInput.value = extractData.numCols || extractData.columns.length;
            colsInput.disabled = false;
          }
          if (dimensionsBadge) {
            dimensionsBadge.textContent = `${extractData.numRows} Rows × ${extractData.numCols} Columns (Editable)`;
          }
          if (importStatus) {
            importStatus.style.color = '#059669';
            importStatus.textContent = `Ready: ${sheetName} (${extractData.numRows} rows, ${extractData.numCols} cols)`;
          }
        } catch (err) {
          console.error('[Sheet Extract Error]', err);
          const friendlyMsg = sanitizeImportError(err);
          if (importStatus) {
            importStatus.style.color = '#dc2626';
            importStatus.textContent = friendlyMsg;
          }
          if (typeof window.showToast === 'function') {
            window.showToast(friendlyMsg, 'error', 5000);
          }
        }
      };

      if (btnApply) {
        btnApply.addEventListener('click', () => {
          const borderWidthInput = document.getElementById('table-border-width');
          const borderStyleInput = document.getElementById('table-border-style');
          const borderColorInput = document.getElementById('table-border-color');
          const headerFillInput = document.getElementById('table-header-fill');
          const cellFillInput = document.getElementById('table-cell-fill');
          const innerStyleInput = document.getElementById('table-inner-style');
          const innerColorInput = document.getElementById('table-inner-color');

          const rows = rowsInput ? clampNumber(rowsInput.value, 2, 1, TABLE_MAX_ROWS) : 2;
          const cols = colsInput ? clampNumber(colsInput.value, 2, 1, TABLE_MAX_COLS) : 2;
          const borderWidth = borderWidthInput ? clampNumber(borderWidthInput.value, 0.5, 0.1, 20) : 0.5;
          const borderStyle = borderStyleInput ? borderStyleInput.value || 'solid' : 'solid';
          const borderColor = borderColorInput ? borderColorInput.value || '#2563eb' : '#2563eb';
          const headerFill = headerFillInput ? headerFillInput.value : '';
          const cellFill = cellFillInput ? cellFillInput.value : '';
          const innerBorderStyle = innerStyleInput ? innerStyleInput.value || 'solid' : 'solid';
          const innerBorderColor = innerColorInput ? innerColorInput.value || '#cbd5e1' : '#cbd5e1';

          const placementConfig = {
            rows,
            cols,
            borderWidth,
            borderStyle,
            borderColor,
            innerBorderStyle,
            innerBorderColor,
            headerFill: headerFill || '#f1f5f9',
            cellFill: cellFill || null,
            importedMatrix: this._importedMatrixData ? JSON.parse(JSON.stringify(this._importedMatrixData)) : null
          };

          closeModal();

          if (typeof window.showToast === 'function') {
            window.showToast("Click at your desired position on any page to insert the configured table.", "info", 4000);
          }

          // Enter asynchronous click-to-position placement mode
          this.enterPlacementMode(placementConfig);
        });
      }
    }

    /**
     * Transitions the editor into an active placement state.
     * Listens for a click on any .page-wrapper to resolve exact sub-pixel coordinates.
     */
    enterPlacementMode(config) {
      this.pendingPlacement = config;
      document.body.classList.add('table-placement-active');
      document.body.style.cursor = 'crosshair';
      document.querySelectorAll('.page-wrapper, .canvas-container, .upper-canvas, .fabric-canvas-layer, .pdf-canvas-layer').forEach(pw => {
        pw.style.cursor = 'crosshair';
      });

      // Bottom floating guidance prompt banner
      let banner = document.getElementById('table-placement-prompt-bar');
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'table-placement-prompt-bar';
        banner.className = 'table-placement-banner';
        banner.innerHTML = `
          <div class="table-placement-banner-content">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M12 2v20M2 12h20"/>
            </svg>
            <span><strong>Click anywhere on the document</strong> to place your table &nbsp;•&nbsp; Press <kbd>Esc</kbd> to cancel</span>
            <button class="table-placement-cancel-btn" title="Cancel table insertion">✕</button>
          </div>
        `;
        document.body.appendChild(banner);
        const cancelBtn = banner.querySelector('.table-placement-cancel-btn');
        if (cancelBtn) {
          cancelBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            this.exitPlacementMode();
            if (typeof window.showToast === 'function') {
              window.showToast('Table insertion cancelled.', 'info', 2000);
            }
          });
        }
      }

      if (typeof window.showToast === 'function') {
        window.showToast("Click at your desired position on any page to insert the configured table.", "info", 4000);
      }

      if (this._onPlacementClick) {
        document.removeEventListener('click', this._onPlacementClick, true);
      }
      if (this._onPlacementKeyDown) {
        document.removeEventListener('keydown', this._onPlacementKeyDown, true);
      }

      this._onPlacementClick = (event) => {
        if (!this.pendingPlacement) return;

        const tgtEl = event.target instanceof Element ? event.target : (event.target && event.target.parentElement);
        const pageWrapper = tgtEl ? tgtEl.closest('.page-wrapper') : null;
        if (!pageWrapper) return;

        // Prevent other canvas / tool clicks during placement
        event.preventDefault();
        event.stopPropagation();

        const rect = pageWrapper.getBoundingClientRect();
        const zoom = clampZoom(window.currentZoom || 1.0);
        const wStyle = window.getComputedStyle(pageWrapper);
        const padLeft = parseFloat(wStyle.paddingLeft) || 0;
        const padTop = parseFloat(wStyle.paddingTop) || 0;

        // Sub-pixel coordinate positions relative to the inner PDF canvas origin
        const placementX = Math.max(0, (event.clientX - rect.left - padLeft) / zoom);
        const placementY = Math.max(0, (event.clientY - rect.top - padTop) / zoom);

        // Capture true page index
        let pageIndex = 0;
        if (pageWrapper.dataset && pageWrapper.dataset.pageIndex !== undefined) {
          pageIndex = parseInt(pageWrapper.dataset.pageIndex, 10);
        } else if (typeof window.activePageIndex === 'number') {
          pageIndex = window.activePageIndex;
        }

        const placementOptions = {
          ...this.pendingPlacement,
          pageIndex,
          x0: placementX,
          y0: placementY
        };

        this.exitPlacementMode();
        this.createTable(placementOptions);
      };

      this._onPlacementKeyDown = (event) => {
        if (event.key === 'Escape') {
          this.exitPlacementMode();
          if (typeof window.showToast === 'function') {
            window.showToast('Table insertion cancelled.', 'info', 2000);
          }
        }
      };

      // Use capture to intercept click before child tool elements
      setTimeout(() => {
        document.addEventListener('click', this._onPlacementClick, true);
        document.addEventListener('keydown', this._onPlacementKeyDown, true);
      }, 50);
    }

    exitPlacementMode() {
      this.pendingPlacement = null;
      document.body.classList.remove('table-placement-active');
      document.body.style.cursor = '';
      document.querySelectorAll('.page-wrapper, .canvas-container, .upper-canvas, .fabric-canvas-layer, .pdf-canvas-layer').forEach(pw => {
        pw.style.cursor = '';
      });

      const banner = document.getElementById('table-placement-prompt-bar');
      if (banner) {
        banner.remove();
      }

      if (this._onPlacementClick) {
        document.removeEventListener('click', this._onPlacementClick, true);
        this._onPlacementClick = null;
      }
      if (this._onPlacementKeyDown) {
        document.removeEventListener('keydown', this._onPlacementKeyDown, true);
        this._onPlacementKeyDown = null;
      }
    }

    initGlobalListeners() {
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && this.activeTable) {
          e.preventDefault();
          e.stopPropagation();
          this.cancelActiveTable();
        }
      });
      document.addEventListener('mousedown', (e) => {
        if (!this.activeTable || !this.selectedCells || this.selectedCells.size === 0) return;
        const t = e.target;
        if (t && (t.closest('.interactive-table-container') || t.closest('#secondary-toolbar') || t.closest('.secondary-toolbar'))) {
          return;
        }
        this.clearSelection();
      });
      document.addEventListener('mouseup', () => {
        this._isDragSelecting = false;
      });
    }

    async cancelActiveTable() {
      if (!this.activeTable) return;
      const origRec = this.activeTable.originalRecord;
      const origPageModel = this.activeTable.originalPageModel;
      const origPageIdx = this.activeTable.pageIndex;
      const usedAtomicWipe = Boolean(this.activeTable._deferWipeToCommit);
      this.activeTable.originalRecord = null;
      this.destroyActiveTable();
      // If cancelling an edit on a previously committed table, restore it cleanly instead of deleting it!
      if (origRec && origPageModel) {
        if (!origPageModel.tables) origPageModel.tables = [];
        if (!origPageModel.tables.some(t => t.id === origRec.id)) {
          origPageModel.tables.push(origRec);
        }
        if (window.useEditorStore && typeof window.useEditorStore.setTableRecord === 'function') {
          window.useEditorStore.setTableRecord(origRec.id, origRec);
        }
        // When using Control #2 atomic wipe-on-commit, the underlying PDF page was never altered on reopen -> 0ms restore!
        if (!usedAtomicWipe) {
          if (origRec.postPdfBytes && window.engine && typeof window.engine.applyNewPdfBytes === 'function') {
            await window.engine.applyNewPdfBytes(origRec.postPdfBytes.slice(0), origPageIdx);
            if (typeof window.renderSinglePage === 'function') {
              await window.renderSinglePage(origPageIdx);
            }
          } else {
            await this.recompilePageTables(origPageModel);
          }
        }
        this.renderInsertedTableBoundaries();
        if (typeof window.showToast === 'function') {
          window.showToast('Table edit cancelled — original table restored.', 'info', 2500);
        }
      } else if (typeof window.showToast === 'function') {
        window.showToast('Table insertion cancelled.', 'info', 2000);
      }
    }

    promptOrOpenTableConfig(pageIndex) {
      const modal = document.getElementById('modal-table-config');
      if (modal) {
        modal.classList.add('active');
      } else {
        this.enterPlacementMode({
          pageIndex: pageIndex || 0,
          rows: 2,
          cols: 2,
          borderWidth: 0.5,
          borderColor: '#2563eb',
          innerBorderStyle: 'solid',
          innerBorderColor: '#cbd5e1'
        });
      }
    }

    /**
     * Instantiates an absolute CSS-positioned grid container layer over the target page wrapper.
     * Computes dynamic proportional column width sizing, enforces right-margin collision deflection
     * (Adjustment 1: 40pt strict clamp), and clamps font size to a strict 10pt baseline.
     */
    createTable(options = {}) {
      if (this.activeTable) {
        this.destroyActiveTable();
      }

      const pageIndex = (typeof options.pageIndex === 'number') ? options.pageIndex : ((typeof window.activePageIndex === 'number') ? window.activePageIndex : 0);
      const engine = window.engine;
      const pageModel = (engine && engine.pages) ? engine.pages[pageIndex] : null;

      const pageWrapper = (pageModel && pageModel.pageElement) ||
        (pageModel ? document.getElementById(`wrapper_${pageModel.id}`) : null) ||
        document.querySelector(`.page-wrapper[data-page-index="${pageIndex}"]`) ||
        document.querySelector('.page-wrapper');

      if (!pageWrapper) {
        if (typeof window.showToast === 'function') {
          window.showToast('Please open a PDF document page first', 'warning', 3000);
        }
        return;
      }

      const zoom = clampZoom(window.currentZoom || 1.0);
      const pagePtWidth = clampNumber((pageModel && pageModel.width) ? pageModel.width : 612, 612, 100, 5000);
      const pagePtHeight = clampNumber((pageModel && pageModel.height) ? pageModel.height : 792, 792, 100, 5000);

      const importedMatrix = options.importedMatrix || null;

      // Honor user's edited row/col count while strictly enforcing Control #4 resource caps (50 rows × 20 cols)
      const defaultImportedRows = importedMatrix ? (importedMatrix.numRows || importedMatrix.rows.length) : 2;
      const defaultImportedCols = importedMatrix ? (importedMatrix.numCols || importedMatrix.columns.length) : 2;
      const reqRows = (typeof options.rows === 'number' && options.rows > 0) ? options.rows : defaultImportedRows;
      const reqCols = (typeof options.cols === 'number' && options.cols > 0) ? options.cols : defaultImportedCols;
      const numRows = Math.max(1, Math.min(TABLE_MAX_ROWS, reqRows));
      const numCols = Math.max(1, Math.min(TABLE_MAX_COLS, reqCols));
      if (reqRows > TABLE_MAX_ROWS || reqCols > TABLE_MAX_COLS) {
        if (typeof window.showToast === 'function') {
          window.showToast(`Table capped at ${TABLE_MAX_ROWS} rows × ${TABLE_MAX_COLS} columns for document stability.`, 'warning', 3800);
        }
      }
      const headerHeightPt = 26;
      const rowHeightPt = 32;
      const tablePtHeight = headerHeightPt + (numRows * rowHeightPt);

      // Desired insertion coordinates
      let x0 = (typeof options.x0 === 'number') ? Math.round(options.x0) : Math.max(36, Math.round((pagePtWidth - 468) / 2));
      let y0 = (typeof options.y0 === 'number') ? Math.round(options.y0) : Math.max(72, Math.round(pagePtHeight * 0.3));

      // ─────────────────────────────────────────────────────────────────────────────
      // Engineering Adaptation 1: Right Margin Collision Clamp (40 pt Boundary)
      // When calculating table placement width proportions (pagePtWidth - x0 - margin),
      // if the remaining space forces any column width to contract below 40 pt,
      // override placement constraint, shift x0 leftward or scale and center the table,
      // and show a corrected toast layout alert.
      // ─────────────────────────────────────────────────────────────────────────────
      const horizontalMargin = 36; // 0.5 inch safety margin
      const maxAllowedWidth = Math.max(100, pagePtWidth - (horizontalMargin * 2));
      let minColWidth = 40;
      if (numCols * minColWidth > maxAllowedWidth) {
        minColWidth = Math.max(20, Math.floor(maxAllowedWidth / numCols));
      }

      let availW = pagePtWidth - x0 - horizontalMargin;
      let shifted = false;
      let tablePtWidth;

      if (availW < numCols * minColWidth || x0 > (pagePtWidth - (numCols * minColWidth + horizontalMargin))) {
        tablePtWidth = Math.min(maxAllowedWidth, Math.max(numCols * minColWidth, pagePtWidth - 144));
        x0 = Math.max(horizontalMargin, Math.round((pagePtWidth - tablePtWidth) / 2));
        shifted = true;
      } else {
        const defaultWidth = Math.min(maxAllowedWidth, Math.max(numCols * minColWidth, pagePtWidth - 144));
        tablePtWidth = Math.min(defaultWidth, availW);
        if (tablePtWidth < numCols * minColWidth) {
          tablePtWidth = Math.min(maxAllowedWidth, numCols * minColWidth);
          x0 = Math.max(horizontalMargin, pagePtWidth - tablePtWidth - horizontalMargin);
          shifted = true;
        }
      }

      // Hard clamp: total table width must strictly not exceed maxAllowedWidth
      if (tablePtWidth > maxAllowedWidth) {
        tablePtWidth = maxAllowedWidth;
        x0 = horizontalMargin;
        shifted = true;
      }
      if (x0 + tablePtWidth > pagePtWidth - horizontalMargin) {
        x0 = Math.max(horizontalMargin, pagePtWidth - tablePtWidth - horizontalMargin);
        shifted = true;
      }

      // Vertical page boundary safety clamp
      if (y0 + tablePtHeight > pagePtHeight - horizontalMargin) {
        y0 = Math.max(horizontalMargin, pagePtHeight - tablePtHeight - horizontalMargin);
      }

      if (shifted && typeof window.showToast === 'function') {
        window.showToast('Table insertion scaled and centered to fit comfortably on page.', 'info', 3500);
      }

      // Proportional Column Width Sizing & Data Footprint Scanning
      let columns = [];
      if (importedMatrix && importedMatrix.columns && importedMatrix.columns.length > 0) {
        // Hydrate from openpyxl imported workbook or parsed matrix, honoring user's edited numCols
        const slicedCols = [];
        for (let idx = 0; idx < numCols; idx++) {
          const srcCol = importedMatrix.columns[idx];
          slicedCols.push({
            width: srcCol ? (srcCol.width || 100) : 100,
            header: srcCol ? (srcCol.header || `Col ${idx + 1}`) : `Col ${idx + 1}`
          });
        }
        const totalImportedW = slicedCols.reduce((sum, c) => sum + c.width, 0);
        const scaleFactor = tablePtWidth / Math.max(1, totalImportedW);

        columns = slicedCols.map((c, idx) => {
          const scaledW = Math.max(minColWidth, Math.round(c.width * scaleFactor));
          return {
            index: idx,
            width: clampNumber(scaledW, minColWidth, minColWidth, 2000),
            header: c.header
          };
        });
      } else if (numCols === 2) {
        // High-precision default: "Sl No" (narrow) & "Description" (broad)
        const slWidth = Math.max(minColWidth, Math.min(80, Math.floor(tablePtWidth * 0.2)));
        columns = [
          { index: 0, width: slWidth, header: 'Sl No' },
          { index: 1, width: Math.max(minColWidth, tablePtWidth - slWidth), header: 'Description' }
        ];
      } else {
        // Dynamic scanning: first column serial/ID (narrow), subsequent broad
        const firstColNarrow = Math.max(minColWidth, Math.min(60, Math.floor(tablePtWidth * 0.16)));
        const remainingW = tablePtWidth - firstColNarrow;
        const otherColsCount = numCols - 1;
        const avgOtherW = Math.floor(remainingW / otherColsCount);

        columns.push({
          index: 0,
          width: firstColNarrow,
          header: 'Sl No'
        });

        for (let c = 1; c < numCols; c++) {
          const w = (c === numCols - 1) ? (remainingW - (avgOtherW * (otherColsCount - 1))) : avgOtherW;
          columns.push({
            index: c,
            width: Math.max(minColWidth, w),
            header: (c === 1 ? 'Description' : `Column ${c + 1}`)
          });
        }
      }

      // Re-normalize column widths to strictly match tablePtWidth
      const actualSum = columns.reduce((acc, c) => acc + c.width, 0);
      if (actualSum !== tablePtWidth && columns.length > 0) {
        const diff = tablePtWidth - actualSum;
        const lastCol = columns[columns.length - 1];
        lastCol.width = Math.max(minColWidth, lastCol.width + diff);
        tablePtWidth = columns.reduce((acc, c) => acc + c.width, 0);
      }

      // Rows initialization with rich-text character runs
      let rows = [];
      if (importedMatrix && importedMatrix.rows && importedMatrix.rows.length > 0) {
        // Hydrate rows directly from matrix, honoring user's edited numRows & numCols
        rows = [];
        for (let rIdx = 0; rIdx < numRows; rIdx++) {
          const r = importedMatrix.rows[rIdx];
          const cells = [];
          for (let cIdx = 0; cIdx < numCols; cIdx++) {
            const cellData = (r && r.cells) ? r.cells.find(c => c.colIndex === cIdx) : null;
            const val = cellData ? cellData.text : '';
            const runs = (cellData && cellData.runs && cellData.runs.length > 0) ? cellData.runs : (val ? [{ text: val, color: '#000000' }] : []);
            cells.push({
              colIndex: cIdx,
              runs: runs.length > 0 ? runs : [{ text: '', color: '#000000' }],
              fontSize: clampFontSize(cellData?.fontSize || 10),
              align: cellData?.align || 'left'
            });
          }
          rows.push({ cells });
        }
      } else {
        for (let r = 0; r < numRows; r++) {
          const cells = [];
          for (let c = 0; c < numCols; c++) {
            let runs = [];
            if (r === 0 && numCols === 2) {
              if (c === 0) {
                runs = [{ text: '1', isBold: true, color: '#000000' }];
              } else {
                runs = [
                  { text: 'Rich text item with custom ', color: '#000000' },
                  { text: 'emphasized token', color: '#2563EB', isItalic: true }
                ];
              }
            } else {
              runs = [{ text: (c === 0 ? `${r + 1}` : `Item ${r + 1}.${c + 1}`), color: '#000000' }];
            }
            cells.push({ colIndex: c, runs, fontSize: 10, align: 'left' });
          }
          rows.push({ cells });
        }
      }

      const tableData = {
        bounds: { x0, y0, w: tablePtWidth, h: tablePtHeight },
        columns,
        rows,
        borderWidth: clampNumber(options.borderWidth || 0.5, 0.5, 0.1, 20),
        borderStyle: options.borderStyle || 'solid',
        borderColor: options.borderColor || '#2563eb',
        innerBorderStyle: options.innerBorderStyle || 'solid',
        innerBorderColor: options.innerBorderColor || '#cbd5e1',
        cellFill: options.cellFill || null,
        headerFill: options.headerFill || '#f1f5f9',
        headerHeight: headerHeightPt
      };

      this.activeTable = {
        pageIndex,
        pageWrapper,
        data: tableData,
        containerEl: null,
        toolbarEl: null,
        gridEl: null
      };

      this.renderTableOverlay();

      if (typeof window.showToast === 'function') {
        window.showToast('Interactive Rich-Text Table inserted. Click cells to edit via root toolbar.', 'info', 4000);
      }
    }

    /**
     * Instantiates interactive table directly from a 2D matrix or parsed tabular array.
     */
    createTableFromMatrix(matrix, options = {}) {
      if (!matrix || !matrix.rows || matrix.rows.length === 0) return;
      const numRows = matrix.rows.length;
      const numCols = matrix.columns ? matrix.columns.length : (matrix.rows[0].cells ? matrix.rows[0].cells.length : 2);

      this.createTable({
        ...options,
        rows: numRows,
        cols: numCols,
        importedMatrix: matrix
      });
    }

    /**
     * Resolves exact pixel origin and PDF-to-CSS scale ratios for a pageWrapper's rendered PDF canvas.
     * Guarantees pixel-exact alignment between server-drawn PyMuPDF coordinates and DOM overlays.
     */
    _getPageCanvasMetrics(pageWrapper, pageModel, zoomOverride) {
      const zoom = clampZoom(zoomOverride || window.currentZoom || 1.0);
      const wrapperStyle = pageWrapper ? window.getComputedStyle(pageWrapper) : null;
      const padLeft = wrapperStyle ? (parseFloat(wrapperStyle.paddingLeft) || 0) : 0;
      const padTop = wrapperStyle ? (parseFloat(wrapperStyle.paddingTop) || 0) : 0;
      const pdfCanvas = (pageModel && pageModel.canvas && pageWrapper && pageWrapper.contains(pageModel.canvas))
        ? pageModel.canvas
        : (pageWrapper ? pageWrapper.querySelector('canvas.pdf-canvas-layer, canvas') : null);
      const originX = (pdfCanvas && typeof pdfCanvas.offsetLeft === 'number') ? pdfCanvas.offsetLeft : padLeft;
      const originY = (pdfCanvas && typeof pdfCanvas.offsetTop === 'number') ? pdfCanvas.offsetTop : padTop;
      const scaleX = (pdfCanvas && pdfCanvas.offsetWidth > 0 && pageModel && pageModel.width > 0)
        ? (pdfCanvas.offsetWidth / pageModel.width)
        : zoom;
      const scaleY = (pdfCanvas && pdfCanvas.offsetHeight > 0 && pageModel && pageModel.height > 0)
        ? (pdfCanvas.offsetHeight / pageModel.height)
        : zoom;
      return { originX, originY, scaleX, scaleY, zoom };
    }

    /**
     * Assembles and mounts the interactive table overlay DOM hierarchy.
     * Floating toolbar sits cleanly above the grid so container (left, top) aligns pixel-exact with PDF table (x0, y0).
     */
    renderTableOverlay() {
      const { pageWrapper, pageIndex, data } = this.activeTable;
      const pageModel = (window.engine && window.engine.pages) ? window.engine.pages[pageIndex] : null;
      const { originX, originY, scaleX, scaleY, zoom } = this._getPageCanvasMetrics(pageWrapper, pageModel);

      const leftPx = Math.round(data.bounds.x0 * scaleX) + originX;
      const topPx = Math.round(data.bounds.y0 * scaleY) + originY;
      const widthPx = Math.round(data.bounds.w * scaleX);

      // 1. Root Container (exact PDF table grid footprint)
      const container = document.createElement('div');
      container.className = 'interactive-table-container';
      container.id = 'interactive-table-active-overlay';
      container.style.position = 'absolute';
      container.style.left = `${leftPx}px`;
      container.style.top = `${topPx}px`;
      container.style.width = `${widthPx}px`;
      container.style.zIndex = '200';

      // 2. Structural & Typography Floating Toolbar (floats above grid — flips below if near page top)
      const toolbar = document.createElement('div');
      toolbar.className = 'interactive-table-toolbar' + (topPx < 68 ? ' toolbar-below' : '');
      const isReopenedExisting = Boolean(this.activeTable && this.activeTable.originalRecord);

      toolbar.innerHTML = `
        <div class="table-drag-handle" title="Click and drag to reposition table on page">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
            <polyline points="5 9 2 12 5 15"></polyline>
            <polyline points="9 5 12 2 15 5"></polyline>
            <polyline points="15 19 12 22 9 19"></polyline>
            <polyline points="19 9 22 12 19 15"></polyline>
            <line x1="2" y1="12" x2="22" y2="12"></line>
            <line x1="12" y1="2" x2="12" y2="22"></line>
          </svg>
          <span>Table</span>
        </div>
        <div class="table-tb-divider"></div>
        <button type="button" class="table-op-btn" data-op="add-row" title="Add row at bottom">+ Row</button>
        <button type="button" class="table-op-btn" data-op="del-row" title="Delete last row">- Row</button>
        <button type="button" class="table-op-btn" data-op="add-col" title="Add column at right">+ Col</button>
        <button type="button" class="table-op-btn" data-op="del-col" title="Delete last column">- Col</button>
        <div class="table-tb-divider"></div>
        <button type="button" class="table-format-btn" data-cmd="bold" title="Bold (Ctrl+B)"><b>B</b></button>
        <button type="button" class="table-format-btn" data-cmd="italic" title="Italic (Ctrl+I)"><i>I</i></button>
        <button type="button" class="table-format-btn" data-cmd="underline" title="Underline (Ctrl+U)"><u>U</u></button>
        <div class="table-tb-divider"></div>
        <div class="table-quick-color-group" title="Font / Text Color">
          <span style="font-size: 10px; color: #64748b;">Text</span>
          <input type="color" class="table-quick-color" title="Font Color" value="#000000" style="width: 20px; height: 20px; border: 1px solid #cbd5e1; border-radius: 3px; cursor: pointer; padding: 0; background: transparent;">
        </div>
        <div class="table-quick-color-group" title="Header Row Background Color">
          <span style="font-size: 10px; color: #64748b;">Hdr Bg</span>
          <input type="color" class="table-quick-header-bg" title="Header Row Background Color" value="${data.headerFill || '#f1f5f9'}" style="width: 20px; height: 20px; border: 1px solid #cbd5e1; border-radius: 3px; cursor: pointer; padding: 0; background: transparent;">
        </div>
        <div class="table-quick-color-group" title="Selected Cell(s) or Row Background Color">
          <span style="font-size: 10px; color: #64748b;">Cell Bg</span>
          <input type="color" class="table-quick-cell-bg" title="Selected Cell(s) or Row Background Color" value="${data.cellFill || '#ffffff'}" style="width: 20px; height: 20px; border: 1px solid #cbd5e1; border-radius: 3px; cursor: pointer; padding: 0; background: transparent;">
        </div>
        <select class="table-quick-fs" title="Font Size" style="font-size: 11px; padding: 1px 3px; border-radius: 4px; border: 1px solid #cbd5e1; background: #ffffff;">
          <option value="8">8pt</option>
          <option value="9">9pt</option>
          <option value="10" selected>10pt</option>
          <option value="11">11pt</option>
          <option value="12">12pt</option>
          <option value="14">14pt</option>
          <option value="16">16pt</option>
          <option value="18">18pt</option>
          <option value="20">20pt</option>
          <option value="24">24pt</option>
        </select>
        <button type="button" class="table-op-btn table-btn-select-all" title="Select All Table Cells (Ctrl+A)" style="padding: 2px 7px; font-size: 11px;">Select All</button>
        <div class="table-tb-divider"></div>
        <div class="table-quick-color-group" title="Outer Border Color">
          <span style="font-size: 10px; color: #64748b;">Border</span>
          <input type="color" class="table-border-color" title="Outer Border Color" value="${data.borderColor || '#2563eb'}" style="width: 20px; height: 20px; border: 1px solid #cbd5e1; border-radius: 3px; cursor: pointer; padding: 0; background: transparent;">
        </div>
        <select class="table-border-style" title="Outer Border Style" style="font-size: 11px; padding: 1px 3px; border-radius: 4px; border: 1px solid #cbd5e1; background: #ffffff;">
          <option value="solid" ${data.borderStyle === 'solid' ? 'selected' : ''}>Border: Solid</option>
          <option value="dashed" ${data.borderStyle === 'dashed' ? 'selected' : ''}>Border: Dashed</option>
          <option value="dotted" ${data.borderStyle === 'dotted' ? 'selected' : ''}>Border: Dotted</option>
          <option value="double" ${data.borderStyle === 'double' ? 'selected' : ''}>Border: Double</option>
          <option value="none" ${data.borderStyle === 'none' ? 'selected' : ''}>Border: None</option>
        </select>
        <select class="table-border-width" title="Outer Border Width" style="font-size: 11px; padding: 1px 3px; border-radius: 4px; border: 1px solid #cbd5e1; background: #ffffff;">
          <option value="0.5" ${Number(data.borderWidth) === 0.5 ? 'selected' : ''}>0.5pt</option>
          <option value="1" ${Number(data.borderWidth) === 1 ? 'selected' : ''}>1pt</option>
          <option value="1.5" ${Number(data.borderWidth) === 1.5 ? 'selected' : ''}>1.5pt</option>
          <option value="2" ${Number(data.borderWidth) === 2 ? 'selected' : ''}>2pt</option>
          <option value="3" ${Number(data.borderWidth) === 3 ? 'selected' : ''}>3pt</option>
        </select>
        <div class="table-quick-color-group" title="Inner Grid Line Color">
          <span style="font-size: 10px; color: #64748b;">Grid</span>
          <input type="color" class="table-inner-color" title="Inner Grid Line Color" value="${data.innerBorderColor || '#cbd5e1'}" style="width: 20px; height: 20px; border: 1px solid #cbd5e1; border-radius: 3px; cursor: pointer; padding: 0; background: transparent;">
        </div>
        <select class="table-inner-style" title="Inner Grid Line Style" style="font-size: 11px; padding: 1px 3px; border-radius: 4px; border: 1px solid #cbd5e1; background: #ffffff;">
          <option value="solid" ${data.innerBorderStyle === 'solid' ? 'selected' : ''}>Grid: Solid</option>
          <option value="dashed" ${data.innerBorderStyle === 'dashed' ? 'selected' : ''}>Grid: Dashed</option>
          <option value="dotted" ${data.innerBorderStyle === 'dotted' ? 'selected' : ''}>Grid: Dotted</option>
          <option value="none" ${data.innerBorderStyle === 'none' ? 'selected' : ''}>Grid: None</option>
        </select>
        <div class="table-tb-divider"></div>
        <button type="button" class="table-btn-commit" title="Save changes and embed table natively into PDF stream">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
            <polyline points="20 6 9 17 4 12"></polyline>
          </svg>
          <span>${isReopenedExisting ? 'Save Table' : 'Insert Table'}</span>
        </button>
        ${isReopenedExisting ? `<button type="button" class="table-btn-delete-committed" title="Delete this table permanently">Delete</button>` : ''}
        <button type="button" class="table-btn-cancel" title="${isReopenedExisting ? 'Cancel changes and restore original table' : 'Discard table overlay'}">&times;</button>
        <span class="table-guardrail-badge" style="display:none;margin-left:6px;padding:2px 7px;border-radius:10px;font-size:10px;font-weight:600;background:#fef3c7;color:#92400e;border:1px solid #f59e0b;white-space:nowrap;"></span>
      `;

      // 3. Grid Element (opaque white base prevents underlying pre-wipe PDF table text from bleeding through during live edit)
      const gridWrap = document.createElement('div');
      gridWrap.className = 'interactive-table-grid-wrap';

      const grid = document.createElement('div');
      grid.className = 'interactive-table-grid';
      grid.style.backgroundColor = '#ffffff';
      grid.style.borderColor = data.borderColor;
      grid.style.borderWidth = `${Math.max(1, Math.round(data.borderWidth * zoom))}px`;
      grid.style.borderStyle = data.borderStyle || 'solid';

      this.activeTable.containerEl = container;
      this.activeTable.toolbarEl = toolbar;
      this.activeTable.gridEl = grid;

      this.populateGridDOM();

      // Corner Resizer Handle (Scale table width & height)
      const cornerResizer = document.createElement('div');
      cornerResizer.className = 'table-corner-resizer';
      cornerResizer.title = 'Drag to resize table dimensions';
      container.appendChild(cornerResizer);
      this.bindCornerResizer(cornerResizer);

      gridWrap.appendChild(grid);
      container.appendChild(toolbar);
      container.appendChild(gridWrap);

      pageWrapper.appendChild(container);

      // 4. Wire Interactions
      this.bindToolbarEvents();
      this.bindDragHandleEvents();
      this.bindCellInteractions();
    }

    /**
     * Builds and updates header row and body rows inside the grid element.
     * Applies custom inner border styling, defensive NaN guards, and 10pt baseline clamping.
     */
    populateGridDOM() {
      const { gridEl, data } = this.activeTable;
      const zoom = clampZoom(window.currentZoom || 1.0);
      gridEl.innerHTML = '';

      // --- Header Row ---
      const headerRowEl = document.createElement('div');
      headerRowEl.className = 'table-row table-header-row';
      if (data.headerFill) headerRowEl.style.backgroundColor = data.headerFill;
      if (data.headerHeight) {
        headerRowEl.style.minHeight = `${Math.round(data.headerHeight * zoom)}px`;
      }

      // Inner border divider between header and body
      if (data.innerBorderStyle === 'none') {
        headerRowEl.style.borderBottom = 'none';
      } else {
        headerRowEl.style.borderBottomWidth = `${Math.max(1, Math.round(data.borderWidth * zoom))}px`;
        headerRowEl.style.borderBottomStyle = data.innerBorderStyle;
        headerRowEl.style.borderBottomColor = data.innerBorderColor;
      }

      data.columns.forEach((col, cIdx) => {
        col.width = clampColumnWidth(col.width);
        const colWidthPx = Math.round(col.width * zoom);
        const cellEl = document.createElement('div');
        cellEl.className = 'table-header-cell';
        cellEl.contentEditable = 'true';
        cellEl.dataset.col = cIdx;
        cellEl.style.width = `${colWidthPx}px`;
        cellEl.style.minWidth = `${colWidthPx}px`;
        cellEl.style.maxWidth = `${colWidthPx}px`;
        cellEl.style.pointerEvents = 'auto';
        cellEl.style.zIndex = '5';
        if (col.backgroundColor || col.headerFill) cellEl.style.backgroundColor = col.backgroundColor || col.headerFill;
        const hdrPt = clampFontSize(col.fontSize || 10);
        cellEl.dataset.fontSizePt = String(hdrPt);
        cellEl.style.fontSize = `${(hdrPt * zoom).toFixed(2)}pt`;
        if (col.fontFamily) cellEl.style.fontFamily = col.fontFamily;
        if (col.color) cellEl.style.color = col.color;
        if (col.fontWeight) cellEl.style.fontWeight = col.fontWeight;
        if (col.fontStyle) cellEl.style.fontStyle = col.fontStyle;
        if (col.align) cellEl.style.textAlign = col.align;
        cellEl.innerText = col.header || `Col ${cIdx + 1}`;
        headerRowEl.appendChild(cellEl);

        // Column resizer divider
        const resizer = document.createElement('div');
        resizer.className = 'table-col-resizer';
        resizer.dataset.col = cIdx;
        resizer.title = 'Drag to adjust column width';
        headerRowEl.appendChild(resizer);
        this.bindColumnResizer(resizer, cIdx);
      });

      // Draggable header row height resizer at bottom of header
      const headerResizer = document.createElement('div');
      headerResizer.className = 'table-row-resizer table-header-resizer';
      headerResizer.title = 'Drag to adjust header height';
      headerRowEl.appendChild(headerResizer);
      this.bindHeaderRowResizer(headerResizer);

      gridEl.appendChild(headerRowEl);

      // --- Body Rows ---
      data.rows.forEach((rowData, rIdx) => {
        const rowEl = document.createElement('div');
        rowEl.className = 'table-row';
        rowEl.dataset.row = rIdx;
        if (data.cellFill) rowEl.style.backgroundColor = data.cellFill;
        if (rowData.height) {
          rowEl.style.minHeight = `${Math.round(rowData.height * zoom)}px`;
        }

        // Draggable row height resizer at bottom of row
        const rowResizer = document.createElement('div');
        rowResizer.className = 'table-row-resizer';
        rowResizer.dataset.row = rIdx;
        rowResizer.title = 'Drag to adjust row height';
        rowEl.appendChild(rowResizer);
        this.bindRowResizer(rowResizer, rIdx);

        // Inner row bottom divider
        if (rIdx < data.rows.length - 1) {
          if (data.innerBorderStyle === 'none') {
            rowEl.style.borderBottom = 'none';
          } else {
            rowEl.style.borderBottomWidth = '1px';
            rowEl.style.borderBottomStyle = data.innerBorderStyle;
            rowEl.style.borderBottomColor = data.innerBorderColor;
          }
        } else {
          rowEl.style.borderBottom = 'none';
        }

        data.columns.forEach((col, cIdx) => {
          const colWidthPx = Math.round(col.width * zoom);
          const cellEl = document.createElement('div');
          cellEl.className = 'interactive-table-cell';
          cellEl.contentEditable = 'true';
          cellEl.dataset.row = rIdx;
          cellEl.dataset.col = cIdx;
          cellEl.style.width = `${colWidthPx}px`;
          cellEl.style.minWidth = `${colWidthPx}px`;
          cellEl.style.maxWidth = `${colWidthPx}px`;
          cellEl.style.pointerEvents = 'auto';
          cellEl.style.zIndex = '5';

          // Populate rich text runs
          const cellData = (rowData.cells || []).find(c => c.colIndex === cIdx);
          if (cellData && (cellData.backgroundColor || cellData.cellFill)) {
            cellEl.style.backgroundColor = cellData.backgroundColor || cellData.cellFill;
          }
          if (cellData && cellData.align) {
            cellEl.style.textAlign = cellData.align;
          }
          const baseCellPt = clampFontSize(cellData?.fontSize || 10);
          cellEl.dataset.fontSizePt = String(baseCellPt);
          cellEl.style.fontSize = `${(baseCellPt * zoom).toFixed(2)}pt`;
          if (cellData && cellData.fontFamily) cellEl.style.fontFamily = cellData.fontFamily;
          if (cellData && cellData.color) cellEl.style.color = cellData.color;

          if (cellData && cellData.runs && cellData.runs.length > 0) {
            cellEl.innerHTML = cellData.runs.map(r => {
              const b = (r.isBold || r.bold) ? 'font-weight: bold; ' : '';
              const it = (r.isItalic || r.italic) ? 'font-style: italic; ' : '';
              const decTokens = [];
              if (r.underline) decTokens.push('underline');
              if (r.strikethrough) decTokens.push('line-through');
              const dec = decTokens.length ? `text-decoration: ${decTokens.join(' ')}; ` : '';
              const col = r.color ? `color: ${r.color}; ` : '';
              const bg = r.backgroundColor ? `background-color: ${r.backgroundColor}; ` : '';
              const rPt = r.fontSize ? clampFontSize(r.fontSize) : null;
              const fs = rPt ? `font-size: ${(rPt * zoom).toFixed(2)}pt; ` : '';
              const ff = r.fontFamily ? `font-family: ${this.escapeHtml(r.fontFamily)}; ` : '';
              const ptAttr = rPt ? ` data-font-size-pt="${rPt}"` : '';
              const formattedTxt = this.escapeHtml(r.text).replace(/\n/g, '<br>');
              return `<span${ptAttr} style="${col}${bg}${b}${it}${dec}${fs}${ff}">${formattedTxt}</span>`;
            }).join('');
          } else {
            cellEl.innerHTML = '&nbsp;';
          }

          rowEl.appendChild(cellEl);

          // Vertical column divider matching column resizer
          if (cIdx < data.columns.length - 1) {
            const divider = document.createElement('div');
            divider.className = 'table-cell-divider';
            divider.dataset.col = cIdx;
            divider.classList.add(`inner-style-${data.innerBorderStyle}`);
            if (data.innerBorderStyle === 'none') {
              divider.style.display = 'none';
            } else if (data.innerBorderStyle === 'solid') {
              divider.style.backgroundColor = data.innerBorderColor;
            } else {
              divider.style.backgroundColor = 'transparent';
              divider.style.borderLeftColor = data.innerBorderColor;
              divider.style.borderLeftStyle = data.innerBorderStyle;
              divider.style.borderLeftWidth = '1px';
            }
            rowEl.appendChild(divider);
          }
        });

        gridEl.appendChild(rowEl);
      });

      // Update vertical container height footprint
      this.updateContainerHeightFootprint();
    }

    /**
     * Binds pointer handlers to draggable column divider borders.
     * Calculates width parameters dynamically and reflows layout height smoothly.
     */
    bindColumnResizer(resizer, colIdx) {
      resizer.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();

        try {
          resizer.setPointerCapture(e.pointerId);
        } catch (_) {}

        const startX = e.clientX;
        const zoom = clampZoom(window.currentZoom || 1.0);
        const columns = this.activeTable.data.columns;
        const startWidths = columns.map(c => clampColumnWidth(c.width));
        const minColWidth = 40; // Mandatory 40 pt clamp boundary

        resizer.classList.add('resizing');
        document.body.style.cursor = 'col-resize';

        const onPointerMove = (moveEvent) => {
          const deltaPx = moveEvent.clientX - startX;
          const deltaPt = deltaPx / zoom;
          const pageModel = window.engine?.pages?.[this.activeTable.pageIndex];
          const maxTableW = Math.max(200, ((pageModel && pageModel.width) ? pageModel.width : 612) - 48);

          if (colIdx < columns.length - 1) {
            // Clamp delta cleanly so adjacent columns trade width without runaway growth
            const minDelta = -(startWidths[colIdx] - minColWidth);
            const maxDelta = startWidths[colIdx + 1] - minColWidth;
            const clampedDelta = Math.max(minDelta, Math.min(maxDelta, deltaPt));
            columns[colIdx].width = clampColumnWidth(Math.round(startWidths[colIdx] + clampedDelta));
            columns[colIdx + 1].width = clampColumnWidth(Math.round(startWidths[colIdx + 1] - clampedDelta));
          } else {
            const otherSum = startWidths.slice(0, colIdx).reduce((a, b) => a + b, 0);
            const maxLastW = Math.max(minColWidth, maxTableW - otherSum);
            const newColW = Math.max(minColWidth, Math.min(maxLastW, Math.round(startWidths[colIdx] + deltaPt)));
            columns[colIdx].width = clampColumnWidth(newColW);
            this.activeTable.data.bounds.w = columns.reduce((acc, c) => acc + c.width, 0);
          }

          this.updateColumnLayoutReflow();
        };

        const onPointerUp = (upEvent) => {
          resizer.classList.remove('resizing');
          document.body.style.cursor = '';
          try {
            resizer.releasePointerCapture(upEvent.pointerId);
          } catch (_) {}
          window.removeEventListener('pointermove', onPointerMove);
          window.removeEventListener('pointerup', onPointerUp);
          window.removeEventListener('pointercancel', onPointerUp);
        };

        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
        window.addEventListener('pointercancel', onPointerUp);
      });
    }

    /**
     * Binds pointer handler to corner resizer to scale overall table dimensions.
     */
    bindCornerResizer(resizer) {
      resizer.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!this.activeTable) return;
        resizer.classList.add('resizing');
        try { resizer.setPointerCapture(e.pointerId); } catch (_) {}

        const zoom = clampZoom(window.currentZoom || 1.0);
        const startX = e.clientX;
        const initialW = this.activeTable.data.bounds.w;
        const initialColWidths = this.activeTable.data.columns.map(c => c.width);

        const onPointerMove = (ev) => {
          const deltaX = (ev.clientX - startX) / zoom;
          const newTotalW = Math.max(80, initialW + deltaX);
          const scaleRatio = newTotalW / Math.max(1, initialW);
          this.activeTable.data.columns.forEach((col, idx) => {
            col.width = Math.max(30, Math.round(initialColWidths[idx] * scaleRatio));
          });
          this.updateColumnLayoutReflow();
        };

        const onPointerUp = (ev) => {
          resizer.classList.remove('resizing');
          try { resizer.releasePointerCapture(ev.pointerId); } catch (_) {}
          window.removeEventListener('pointermove', onPointerMove);
          window.removeEventListener('pointerup', onPointerUp);
          window.removeEventListener('pointercancel', onPointerUp);
        };

        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
        window.addEventListener('pointercancel', onPointerUp);
      });
    }

    /**
     * Binds pointer handler to row resizer dividers for individual row height adjustments.
     */
    bindRowResizer(resizer, rowIdx) {
      resizer.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!this.activeTable) return;
        resizer.classList.add('resizing');
        try { resizer.setPointerCapture(e.pointerId); } catch (_) {}

        const zoom = clampZoom(window.currentZoom || 1.0);
        const startY = e.clientY;
        const rowEl = resizer.parentElement;
        const initialH = rowEl ? rowEl.offsetHeight : 24;

        const onPointerMove = (ev) => {
          const deltaY = (ev.clientY - startY) / zoom;
          const newH = Math.max(16, (initialH / zoom) + deltaY);
          if (rowEl) {
            rowEl.style.minHeight = `${Math.round(newH * zoom)}px`;
          }
          if (this.activeTable.data.rows[rowIdx]) {
            this.activeTable.data.rows[rowIdx].height = Math.round(newH);
          }
          this.updateContainerHeightFootprint();
        };

        const onPointerUp = (ev) => {
          resizer.classList.remove('resizing');
          try { resizer.releasePointerCapture(ev.pointerId); } catch (_) {}
          window.removeEventListener('pointermove', onPointerMove);
          window.removeEventListener('pointerup', onPointerUp);
          window.removeEventListener('pointercancel', onPointerUp);
        };

        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
        window.addEventListener('pointercancel', onPointerUp);
      });
    }

    /**
     * Binds pointer handler to header resizer divider for header height adjustments.
     */
    bindHeaderRowResizer(resizer) {
      resizer.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!this.activeTable) return;
        resizer.classList.add('resizing');
        try { resizer.setPointerCapture(e.pointerId); } catch (_) {}

        const zoom = clampZoom(window.currentZoom || 1.0);
        const startY = e.clientY;
        const headerEl = resizer.parentElement;
        const initialH = headerEl ? headerEl.offsetHeight : 26;

        const onPointerMove = (ev) => {
          const deltaY = (ev.clientY - startY) / zoom;
          const newH = Math.max(20, (initialH / zoom) + deltaY);
          if (headerEl) {
            headerEl.style.minHeight = `${Math.round(newH * zoom)}px`;
          }
          this.activeTable.data.headerHeight = Math.round(newH);
          this.updateContainerHeightFootprint();
        };

        const onPointerUp = (ev) => {
          resizer.classList.remove('resizing');
          try { resizer.releasePointerCapture(ev.pointerId); } catch (_) {}
          window.removeEventListener('pointermove', onPointerMove);
          window.removeEventListener('pointerup', onPointerUp);
          window.removeEventListener('pointercancel', onPointerUp);
        };

        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
        window.addEventListener('pointercancel', onPointerUp);
      });
    }

    /**
     * Reflows widths of all column cells dynamically and
     * measures the updated DOM height footprint so downward reflowing text
     * automatically expands the table container cleanly.
     */
    updateColumnLayoutReflow() {
      if (!this.activeTable) return;
      const { containerEl, gridEl, data } = this.activeTable;
      const zoom = clampZoom(window.currentZoom || 1.0);

      const totalPtWidth = data.columns.reduce((sum, c) => sum + clampColumnWidth(c.width), 0);
      data.bounds.w = totalPtWidth;
      const totalPxWidth = Math.round(totalPtWidth * zoom);

      containerEl.style.width = `${totalPxWidth}px`;

      data.columns.forEach((col, cIdx) => {
        const colWidthPx = Math.round(col.width * zoom);
        // Header cells
        const hdrCells = gridEl.querySelectorAll(`.table-header-cell[data-col="${cIdx}"]`);
        hdrCells.forEach(cell => {
          cell.style.width = `${colWidthPx}px`;
          cell.style.minWidth = `${colWidthPx}px`;
          cell.style.maxWidth = `${colWidthPx}px`;
        });

        // Body cells
        const bodyCells = gridEl.querySelectorAll(`.interactive-table-cell[data-col="${cIdx}"]`);
        bodyCells.forEach(cell => {
          cell.style.width = `${colWidthPx}px`;
          cell.style.minWidth = `${colWidthPx}px`;
          cell.style.maxWidth = `${colWidthPx}px`;
        });
      });

      // Update vertical container height footprint
      this.updateContainerHeightFootprint();
    }

    /**
     * Measures the real-time DOM height of the table grid and synchronizes
     * data.bounds.h relative to zoom, ensuring multiline reflowing text never
     * clips or overlaps underlying content. Also runs Control #1 guardrails!
     */
    updateContainerHeightFootprint() {
      if (!this.activeTable) return;
      const { gridEl, data } = this.activeTable;
      const zoom = clampZoom(window.currentZoom || 1.0);

      if (gridEl) {
        const measuredHeightPx = gridEl.offsetHeight || 0;
        if (measuredHeightPx > 0) {
          const measuredPtHeight = Math.ceil(measuredHeightPx / zoom);
          data.bounds.h = clampNumber(measuredPtHeight, 100, 40, 5000);
        }
      }
      this.checkBoundaryAndCollisions();
    }

    /**
     * Control #1 (Boundary & Page-Overflow Guardrails):
     * Live bottom-margin ceiling check (page_height - 40pt) and downstream text/image collision check.
     * Shows a crisp non-blocking status pill inside the table toolbar so the user knows beforehand
     * if their expanded table will split onto the next page or safely shift content below on Save.
     */
    checkBoundaryAndCollisions() {
      if (!this.activeTable || !this.activeTable.toolbarEl) return;
      const badge = this.activeTable.toolbarEl.querySelector('.table-guardrail-badge');
      if (!badge) return;

      const { pageIndex, data } = this.activeTable;
      const pm = (window.engine && window.engine.pages) ? window.engine.pages[pageIndex] : null;
      const pagePtHeight = clampNumber((pm && pm.height) ? pm.height : 792, 792, 100, 5000);
      const bottomCeiling = pagePtHeight - TABLE_BOTTOM_MARGIN_PT;
      const b = data.bounds || { x0: 0, y0: 0, w: 100, h: 60 };
      const tableBottom = b.y0 + b.h;

      if (tableBottom > bottomCeiling + 1) {
        badge.textContent = `Bottom margin reached — will split cleanly to Page ${pageIndex + 2} on Save`;
        badge.style.background = '#fef3c7';
        badge.style.color = '#92400e';
        badge.style.borderColor = '#f59e0b';
        badge.style.display = 'inline-flex';
        return;
      }

      // Downstream collision check against existing text spans / images strictly outside old wipeBounds
      const wipeBoxes = Array.isArray(this.activeTable.wipeBounds) ? this.activeTable.wipeBounds : [];
      const insideOldTable = (rx0, ry0, rx1, ry1) => wipeBoxes.some(wb => {
        if (!wb) return false;
        const cx = 0.5 * (rx0 + rx1);
        const cy = 0.5 * (ry0 + ry1);
        return cx >= (wb.x0 - 3) && cx <= (wb.x0 + wb.w + 3) && cy >= (wb.y0 - 3) && cy <= (wb.y0 + wb.h + 3);
      });

      let hasCollision = false;
      const cachedPage = window.InlineTextEditor && window.InlineTextEditor.pageSpansCache
        ? window.InlineTextEditor.pageSpansCache[pageIndex]
        : null;
      if (cachedPage && Array.isArray(cachedPage.spans)) {
        for (const sp of cachedPage.spans) {
          if (!sp || !sp.bbox || !(sp.text || '').trim()) continue;
          const [sx0, sy0, sx1, sy1] = sp.bbox;
          if (insideOldTable(sx0, sy0, sx1, sy1)) continue;
          const overlapsY = sy1 > (b.y0 + 2) && sy0 < (tableBottom - 1);
          const overlapsX = sx1 > (b.x0 + 2) && sx0 < (b.x0 + b.w - 2);
          if (overlapsY && overlapsX) {
            hasCollision = true;
            break;
          }
        }
      }
      if (!hasCollision && pm && Array.isArray(pm.imageRects)) {
        const pgArea = Math.max(1, (pm.width || 612) * pagePtHeight);
        for (const im of pm.imageRects) {
          const r = im && (im.bbox || im.rect);
          if (!r || r.length < 4) continue;
          const iw = r[2] - r[0], ih = r[3] - r[1];
          if ((iw * ih) / pgArea >= 0.5) continue; // ignore cover/background image
          if (insideOldTable(r[0], r[1], r[2], r[3])) continue;
          if (r[3] > (b.y0 + 2) && r[1] < (tableBottom - 1) && r[2] > (b.x0 + 2) && r[0] < (b.x0 + b.w - 2)) {
            hasCollision = true;
            break;
          }
        }
      }

      if (hasCollision) {
        badge.textContent = 'Overlaps content below — will shift safely down on Save';
        badge.style.background = '#e0f2fe';
        badge.style.color = '#075985';
        badge.style.borderColor = '#38bdf8';
        badge.style.display = 'inline-flex';
      } else {
        badge.style.display = 'none';
      }
    }

    /**
     * Smooth whole-table drag repositioning via .table-drag-handle.
     * Updates data.bounds.x0 and y0 relative to zoom matrix and wrapper boundaries.
     */
    bindDragHandleEvents() {
      const dragHandle = this.activeTable.containerEl.querySelector('.table-drag-handle');
      if (!dragHandle) return;

      dragHandle.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();

        try {
          dragHandle.setPointerCapture(e.pointerId);
        } catch (_) {}

        const startX = e.clientX;
        const startY = e.clientY;
        const container = this.activeTable.containerEl;
        const initialLeft = parseFloat(container.style.left) || 0;
        const initialTop = parseFloat(container.style.top) || 0;
        const pageModel = (window.engine && window.engine.pages) ? window.engine.pages[this.activeTable.pageIndex] : null;
        const { originX, originY, scaleX, scaleY } = this._getPageCanvasMetrics(this.activeTable.pageWrapper, pageModel);

        dragHandle.classList.add('dragging');
        document.body.style.cursor = 'move';

        const onPointerMove = (moveEvent) => {
          const dx = moveEvent.clientX - startX;
          const dy = moveEvent.clientY - startY;

          const newLeft = initialLeft + dx;
          const newTop = initialTop + dy;

          container.style.left = `${newLeft}px`;
          container.style.top = `${newTop}px`;
          if (this.activeTable.toolbarEl) {
            this.activeTable.toolbarEl.classList.toggle('toolbar-below', newTop < 68);
          }

          // Keep internal PDF coordinate bounds synchronized pixel-exact to PDF canvas origin
          this.activeTable.data.bounds.x0 = clampNumber((newLeft - originX) / scaleX, 0, 0, 5000);
          this.activeTable.data.bounds.y0 = clampNumber((newTop - originY) / scaleY, 0, 0, 5000);
          this.checkBoundaryAndCollisions();
        };

        const onPointerUp = (upEvent) => {
          dragHandle.classList.remove('dragging');
          document.body.style.cursor = '';
          try {
            dragHandle.releasePointerCapture(upEvent.pointerId);
          } catch (_) {}
          window.removeEventListener('pointermove', onPointerMove);
          window.removeEventListener('pointerup', onPointerUp);
          window.removeEventListener('pointercancel', onPointerUp);
        };

        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
        window.addEventListener('pointercancel', onPointerUp);
      });
    }

    /**
     * Binds structural table manipulation buttons in the floating toolbar.
     */
    bindToolbarEvents() {
      const toolbar = this.activeTable.toolbarEl;

      // Prevent mousedown default on operations buttons so cell focus is preserved
      toolbar.querySelectorAll('.table-op-btn, .table-btn-commit, .table-btn-cancel, .table-format-btn').forEach(el => {
        el.addEventListener('mousedown', (e) => {
          e.preventDefault();
        });
      });

      // Quick Typography Formatting Buttons
      toolbar.querySelectorAll('.table-format-btn').forEach(btn => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          this.executeFormattingCommand(btn.dataset.cmd);
        });
      });

      const quickColorInput = toolbar.querySelector('.table-quick-color');
      if (quickColorInput) {
        quickColorInput.addEventListener('mousedown', (e) => e.stopPropagation());
        quickColorInput.addEventListener('input', (e) => {
          this.executeFormattingCommand('color', e.target.value);
        });
      }

      const quickHdrBgInput = toolbar.querySelector('.table-quick-header-bg');
      if (quickHdrBgInput) {
        quickHdrBgInput.addEventListener('mousedown', (e) => e.stopPropagation());
        quickHdrBgInput.addEventListener('input', (e) => {
          const col = e.target.value;
          this.activeTable.data.headerFill = col;
          const hdrRow = this.activeTable.gridEl?.querySelector('.table-header-row');
          if (hdrRow) hdrRow.style.backgroundColor = col;
          this.activeTable.data.columns.forEach(c => {
            c.headerFill = col;
            delete c.backgroundColor;
          });
          this.activeTable.gridEl?.querySelectorAll('.table-header-cell').forEach(c => {
            c.style.backgroundColor = col;
          });
        });
      }

      const quickCellBgInput = toolbar.querySelector('.table-quick-cell-bg');
      if (quickCellBgInput) {
        quickCellBgInput.addEventListener('mousedown', (e) => e.stopPropagation());
        quickCellBgInput.addEventListener('input', (e) => {
          const col = e.target.value;
          if (this.selectedCells && this.selectedCells.size > 0) {
            this.selectedCells.forEach(cell => {
              this.applyFormattingToCell(cell, 'backgroundColor', col);
            });
            this.syncDOMIntoData();
          } else {
            this.activeTable.data.cellFill = col;
            this.activeTable.gridEl?.querySelectorAll('.table-row:not(.table-header-row)').forEach(r => {
              r.style.backgroundColor = col;
            });
            this.activeTable.gridEl?.querySelectorAll('.interactive-table-cell').forEach(c => {
              c.style.backgroundColor = col;
            });
            this.activeTable.data.rows.forEach(r => {
              r.cells.forEach(c => {
                c.backgroundColor = col;
              });
            });
          }
        });
      }

      const quickFsSelect = toolbar.querySelector('.table-quick-fs');
      if (quickFsSelect) {
        quickFsSelect.addEventListener('change', (e) => {
          const val = parseInt(e.target.value, 10);
          if (!isNaN(val)) this.executeFormattingCommand('fontSize', val);
        });
      }

      const borderColorInput = toolbar.querySelector('.table-border-color');
      if (borderColorInput) {
        borderColorInput.addEventListener('mousedown', (e) => e.stopPropagation());
        borderColorInput.addEventListener('input', (e) => {
          const col = e.target.value;
          this.activeTable.data.borderColor = col;
          if (this.activeTable.gridEl) {
            this.activeTable.gridEl.style.borderColor = col;
          }
        });
      }

      const borderStyleSelect = toolbar.querySelector('.table-border-style');
      if (borderStyleSelect) {
        borderStyleSelect.addEventListener('change', (e) => {
          const style = e.target.value;
          this.activeTable.data.borderStyle = style;
          if (this.activeTable.gridEl) {
            this.activeTable.gridEl.style.borderStyle = style;
          }
        });
      }

      const borderWidthSelect = toolbar.querySelector('.table-border-width');
      if (borderWidthSelect) {
        borderWidthSelect.addEventListener('change', (e) => {
          const bw = parseFloat(e.target.value) || 0.5;
          this.activeTable.data.borderWidth = bw;
          const zoom = clampZoom(window.currentZoom || 1.0);
          if (this.activeTable.gridEl) {
            this.activeTable.gridEl.style.borderWidth = `${Math.max(1, Math.round(bw * zoom))}px`;
          }
        });
      }

      const innerColorInput = toolbar.querySelector('.table-inner-color');
      if (innerColorInput) {
        innerColorInput.addEventListener('mousedown', (e) => e.stopPropagation());
        innerColorInput.addEventListener('input', (e) => {
          const col = e.target.value;
          this.activeTable.data.innerBorderColor = col;
          this.syncDOMIntoData();
          this.populateGridDOM();
          this.bindCellInteractions();
        });
      }

      const innerStyleSelect = toolbar.querySelector('.table-inner-style');
      if (innerStyleSelect) {
        innerStyleSelect.addEventListener('change', (e) => {
          const style = e.target.value;
          this.activeTable.data.innerBorderStyle = style;
          this.syncDOMIntoData();
          this.populateGridDOM();
          this.bindCellInteractions();
        });
      }

      const btnSelectAll = toolbar.querySelector('.table-btn-select-all');
      if (btnSelectAll) {
        btnSelectAll.addEventListener('click', (e) => {
          e.preventDefault();
          this.selectAllCells();
        });
      }

      // Structural Row & Column Operations
      toolbar.querySelectorAll('.table-op-btn:not(.table-btn-select-all)').forEach(btn => {
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          const op = btn.dataset.op;
          if (op === 'add-row') this.addRow();
          else if (op === 'del-row') this.deleteRow();
          else if (op === 'add-col') this.addColumn();
          else if (op === 'del-col') this.deleteColumn();
        });
      });

      // Commit / Save Table into PDF
      const btnCommit = toolbar.querySelector('.table-btn-commit');
      if (btnCommit) {
        btnCommit.addEventListener('click', async (e) => {
          e.preventDefault();
          await this.commitTableToPdf();
        });
      }

      // Cancel / Discard (restores reopened committed table instead of deleting it)
      const btnDeleteCommitted = toolbar.querySelector('.table-btn-delete-committed');
      if (btnDeleteCommitted) {
        btnDeleteCommitted.addEventListener('click', async (e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!this.activeTable || !this.activeTable.originalRecord) return;
          const origRec = this.activeTable.originalRecord;
          const origPageModel = this.activeTable.originalPageModel || (window.engine && window.engine.pages ? window.engine.pages[this.activeTable.pageIndex] : null);
          this.activeTable.originalRecord = null;
          this.destroyActiveTable();
          if (origPageModel) {
            await this.deleteCommittedTable(origPageModel, origRec, 0);
          }
        });
      }

      const btnCancel = toolbar.querySelector('.table-btn-cancel');
      if (btnCancel) {
        btnCancel.addEventListener('click', (e) => {
          e.preventDefault();
          this.cancelActiveTable();
        });
      }
    }

    /**
     * Configures cell interactions, tracks focus/ranges for root toolbar binding,
     * and hooks clipboard interception.
     */
    bindCellInteractions() {
      const { gridEl } = this.activeTable;

      gridEl.querySelectorAll('.interactive-table-cell, .table-header-cell').forEach(cell => {
        cell.addEventListener('mousedown', (e) => {
          // Format Painter support inside Table cells (Item #13)
          if (typeof window._formatPainterState === 'function') {
            const fp = window._formatPainterState();
            if (fp && fp.active && fp.style) {
              e.preventDefault();
              e.stopPropagation();
              this.selectCell(cell, false);
              const s = fp.style;
              // Apply text styles ONLY (never touch cell background color — Item #3 & #13!)
              if (s.fontFamily) this.executeFormattingCommand('fontFamily', s.fontFamily);
              if (s.fontSize) this.executeFormattingCommand('fontSize', Math.round(s.fontSize));
              if (s.fill) this.executeFormattingCommand('color', s.fill);
              cell.style.fontWeight = (s.fontWeight === 'bold') ? 'bold' : 'normal';
              cell.style.fontStyle = (s.fontStyle === 'italic') ? 'italic' : 'normal';
              const decParts = [];
              if (s.underline) decParts.push('underline');
              if (s.linethrough) decParts.push('line-through');
              cell.style.textDecoration = decParts.length ? decParts.join(' ') : 'none';
              cell.querySelectorAll('span, b, strong, i, em, u, s, strike').forEach(el => {
                if (s.fontFamily) el.style.fontFamily = s.fontFamily;
                if (s.fill) el.style.color = s.fill;
                el.style.fontWeight = (s.fontWeight === 'bold') ? 'bold' : 'normal';
                el.style.fontStyle = (s.fontStyle === 'italic') ? 'italic' : 'normal';
                el.style.textDecoration = decParts.length ? decParts.join(' ') : 'none';
              });
              if (!fp.locked && typeof window._deactivateFormatPainter === 'function') {
                window._deactivateFormatPainter(true);
              }
              if (typeof window.showToast === 'function') {
                window.showToast(`Applied format (${s.displayFontName || 'Style'} ${s.fontSize || ''}pt) to table cell!`, 'success', 2000);
              }
              return;
            }
          }
          if (e.shiftKey && this._anchorCell) {
            e.preventDefault();
            this.selectCellRange(this._anchorCell, cell);
          } else if (e.ctrlKey || e.metaKey) {
            e.preventDefault();
            this.toggleCellSelection(cell);
          } else {
            this._isDragSelecting = true;
            this.selectCell(cell, false);
          }
        });

        cell.addEventListener('mouseenter', () => {
          if (this._isDragSelecting && this._anchorCell) {
            this.selectCellRange(this._anchorCell, cell);
          }
        });

        cell.addEventListener('focus', () => {
          this._activeFocusedCell = cell;
          if (!this.selectedCells.has(cell) && this.selectedCells.size <= 1) {
            this.selectCell(cell, false);
          }
          this.cacheSelection();
          this._rangeTimestamp = Date.now();
          this.syncRootToolbarState();
        });

        cell.addEventListener('blur', (e) => {
          this.cacheSelection();
          this._rangeTimestamp = Date.now();
          // Retain _activeFocusedCell for toolbar formatting commands
        });

        cell.addEventListener('input', () => {
          // Control #4: Live 2,000-character per-cell ceiling
          const rawTxt = (cell.innerText || cell.textContent || '');
          if (rawTxt.length > TABLE_MAX_CELL_CHARS) {
            const clamped = sanitizePlainCellText(rawTxt, TABLE_MAX_CELL_CHARS);
            cell.innerText = clamped;
            try {
              const r = document.createRange();
              r.selectNodeContents(cell);
              r.collapse(false);
              const sel = window.getSelection();
              if (sel) { sel.removeAllRanges(); sel.addRange(r); }
            } catch (_) {}
            if (typeof window.showToast === 'function') {
              window.showToast(`Cell text limited to ${TABLE_MAX_CELL_CHARS} characters for PDF stability.`, 'warning', 2500);
            }
          }
          this.cacheSelection();
          this.updateContainerHeightFootprint();
        });

        cell.addEventListener('keydown', (e) => {
          if ((e.ctrlKey || e.metaKey) && (e.key === 'a' || e.key === 'A')) {
            const sel = window.getSelection();
            const textLen = (cell.innerText || '').trim().length;
            // 1st Ctrl+A selects all text inside the focused cell; 2nd Ctrl+A selects all table cells
            if (textLen === 0 || (sel && !sel.isCollapsed && sel.toString().trim().length >= textLen)) {
              e.preventDefault();
              this.selectAllCells();
            }
          }
        });

        cell.addEventListener('keyup', () => {
          this.cacheSelection();
          this.syncRootToolbarState();
          this.updateContainerHeightFootprint();
        });

        cell.addEventListener('mouseup', () => {
          this.cacheSelection();
          this.syncRootToolbarState();
        });

        cell.addEventListener('selectstart', () => {
          this._activeFocusedCell = cell;
        });

        // Clipboard Interception Pipeline
        cell.addEventListener('paste', (e) => {
          this.handleCellPaste(e, cell);
        });
      });
    }

    /**
     * Clipboard Interception Pipeline Refactoring (Multiline Cell Integrity)
     * If text containing newlines is pasted into an active cell without external spreadsheet
     * table indicators, prevent splitting into new rows. Swap structural breaks for flowable <br> tags.
     */
    handleCellPaste(e, targetCell) {
      e.preventDefault();
      const clipboardData = e.clipboardData || window.clipboardData;
      if (!clipboardData) return;

      const htmlData = clipboardData.getData('text/html');
      const plainData = clipboardData.getData('text/plain');

      const isHeaderCell = targetCell.classList.contains('table-header-cell');
      const startRow = isHeaderCell ? -1 : parseInt(targetCell.dataset.row || 0, 10);
      const startCol = parseInt(targetCell.dataset.col || 0, 10);

      // Check if external spreadsheet/matrix paste (Excel / Google Sheets / HTML table)
      const hasTableMarkup = htmlData && (htmlData.includes('<tr') || htmlData.includes('<table') || htmlData.includes('<td'));
      const hasTabs = plainData && plainData.includes('\t');

      // 1. External HTML Table Matrix
      if (hasTableMarkup) {
        try {
          const parser = new DOMParser();
          const doc = parser.parseFromString(htmlData, 'text/html');
          const trEls = Array.from(doc.querySelectorAll('tr'));
          if (trEls.length > 0) {
            const matrix = trEls.map(tr => {
              const cellEls = Array.from(tr.querySelectorAll('td, th'));
              return cellEls.map(td => ({
                html: td.innerHTML,
                text: td.textContent.trim()
              }));
            });

            if (matrix.length > 0 && matrix[0].length > 0) {
              this.pasteMatrixIntoGrid(matrix, startRow, startCol);
              return;
            }
          }
        } catch (ex) {
          console.warn('[Table Paste] HTML parse fallback:', ex);
        }
      }

      // 2. TSV Matrix (tabs present indicate multi-cell grid)
      if (hasTabs) {
        const lines = plainData.split(/\r?\n/).filter(line => line.trim().length > 0);
        if (lines.length > 0) {
          const matrix = lines.map(line => {
            return line.split('\t').map(cellTxt => ({
              text: cellTxt.trim(),
              html: this.escapeHtml(cellTxt.trim())
            }));
          });

          this.pasteMatrixIntoGrid(matrix, startRow, startCol);
          return;
        }
      }

      // 3. Single-Cell Multiline Integrity + Control #4 2,000-char ceiling & plain-text sanitization:
      // If plain text has newlines (\n or \r\n), swap them for flowable <br> tags inside this single cell
      if (plainData) {
        const existingLen = (targetCell.innerText || '').length;
        const selObj = window.getSelection();
        const selectedLen = (selObj && selObj.rangeCount > 0 && targetCell.contains(selObj.anchorNode)) ? selObj.toString().length : 0;
        const remainBudget = Math.max(0, TABLE_MAX_CELL_CHARS - Math.max(0, existingLen - selectedLen));
        const cleanPaste = sanitizePlainCellText(plainData, remainBudget);
        if (plainData.length > remainBudget && typeof window.showToast === 'function') {
          window.showToast(`Pasted text truncated to ${TABLE_MAX_CELL_CHARS} characters per cell limit.`, 'warning', 2800);
        }
        const lines = cleanPaste.split(/\r?\n/);
        const htmlFragment = lines.map(line => this.escapeHtml(line)).join('<br>');

        const sel = window.getSelection();
        if (sel && sel.rangeCount > 0) {
          const range = sel.getRangeAt(0);
          range.deleteContents();

          const tempContainer = document.createElement('div');
          tempContainer.innerHTML = htmlFragment;
          const frag = document.createDocumentFragment();
          let lastChild = null;
          while (tempContainer.firstChild) {
            lastChild = tempContainer.firstChild;
            frag.appendChild(lastChild);
          }
          range.insertNode(frag);

          if (lastChild) {
            range.setStartAfter(lastChild);
            range.collapse(true);
            sel.removeAllRanges();
            sel.addRange(range);
          }
        } else {
          targetCell.innerHTML = htmlFragment;
        }

        this.syncDOMIntoData();
        this.updateContainerHeightFootprint();
      }
    }

    /**
     * Maps incoming spreadsheet matrix cleanly into table grid JSON dataset.
     * Enforces Control #4 hard caps (max 50 rows, 20 cols, 2,000 chars per cell).
     */
    pasteMatrixIntoGrid(matrix, startRow, startCol) {
      const data = this.activeTable.data;
      const startsInHeader = startRow < 0;
      const rawBodyRowsNeeded = startsInHeader ? Math.max(0, matrix.length - 1) : (startRow + matrix.length);
      const rawNeededCols = startCol + Math.max(...matrix.map(r => r.length));
      const bodyRowsNeeded = Math.min(TABLE_MAX_ROWS, rawBodyRowsNeeded);
      const neededCols = Math.min(TABLE_MAX_COLS, rawNeededCols);
      const wasCapped = (rawBodyRowsNeeded > TABLE_MAX_ROWS) || (rawNeededCols > TABLE_MAX_COLS);

      // Auto-grow rows up to TABLE_MAX_ROWS
      while (data.rows.length < bodyRowsNeeded) {
        const newRowCells = [];
        for (let c = 0; c < data.columns.length; c++) {
          newRowCells.push({ colIndex: c, runs: [{ text: '', color: '#000000' }], fontSize: 10, align: 'left' });
        }
        data.rows.push({ cells: newRowCells });
      }

      // Auto-grow columns up to TABLE_MAX_COLS
      while (data.columns.length < neededCols) {
        const newColIdx = data.columns.length;
        const newWidth = 80;
        data.columns.push({ index: newColIdx, width: newWidth, header: `Col ${newColIdx + 1}` });
        data.bounds.w += newWidth;
        data.rows.forEach(r => {
          r.cells.push({ colIndex: newColIdx, runs: [{ text: '', color: '#000000' }], fontSize: 10, align: 'left' });
        });
      }

      this.syncDOMIntoData();

      // Inject pasted cells into header (when pasting into header row) and body rows (plain text capped at 2,000 chars)
      for (let r = 0; r < matrix.length; r++) {
        if (startsInHeader && r === 0) {
          for (let c = 0; c < matrix[0].length; c++) {
            const targetC = startCol + c;
            if (targetC < TABLE_MAX_COLS && data.columns[targetC]) {
              data.columns[targetC].header = sanitizePlainCellText(matrix[0][c].text || '', TABLE_MAX_CELL_CHARS);
            }
          }
          continue;
        }
        const targetR = startsInHeader ? (r - 1) : (startRow + r);
        if (targetR >= TABLE_MAX_ROWS) break;
        for (let c = 0; c < matrix[r].length; c++) {
          const targetC = startCol + c;
          if (targetC >= TABLE_MAX_COLS) break;
          const item = matrix[r][c];
          const cellObj = data.rows[targetR] && data.rows[targetR].cells.find(cell => cell.colIndex === targetC);
          if (cellObj) {
            cellObj.runs = [{ text: sanitizePlainCellText(item.text || '', TABLE_MAX_CELL_CHARS), color: '#000000' }];
          }
        }
      }

      this.populateGridDOM();
      this.bindCellInteractions();
      this.updateColumnLayoutReflow();

      if (typeof window.showToast === 'function') {
        if (wasCapped) {
          window.showToast(`Pasted matrix capped to max ${TABLE_MAX_ROWS} rows × ${TABLE_MAX_COLS} cols for document safety.`, 'warning', 3500);
        } else {
          window.showToast(`Pasted matrix (${matrix.length} rows × ${matrix[0].length} cols) cleanly!`, 'success', 2500);
        }
      }
    }

    addRow() {
      this.syncDOMIntoData();
      const data = this.activeTable?.data;
      if (!data) return;
      if (data.rows.length >= TABLE_MAX_ROWS) {
        if (typeof window.showToast === 'function') {
          window.showToast(`Maximum limit of ${TABLE_MAX_ROWS} rows reached.`, 'warning', 2800);
        }
        return;
      }

      let targetRow = data.rows.length;
      if (this._activeFocusedCell && this._activeFocusedCell.dataset && this._activeFocusedCell.dataset.row !== undefined) {
        const r = parseInt(this._activeFocusedCell.dataset.row, 10);
        if (!isNaN(r) && r >= 0 && r < data.rows.length) {
          targetRow = r + 1; // insert after focused row
        }
      }

      const cells = [];
      for (let c = 0; c < data.columns.length; c++) {
        cells.push({ colIndex: c, runs: [{ text: (c === 0 ? `${targetRow + 1}` : ''), color: '#000000' }], fontSize: 10, align: 'left' });
      }
      data.rows.splice(targetRow, 0, { cells });
      data.bounds.h += 32;

      this.populateGridDOM();
      this.bindCellInteractions();
      this.updateColumnLayoutReflow();
      if (typeof window.showToast === 'function') {
        window.showToast(`Added row at position ${targetRow + 1}`, 'info', 2000);
      }
    }

    deleteRow() {
      const data = this.activeTable?.data;
      if (!data || data.rows.length <= 1) {
        if (typeof window.showToast === 'function') {
          window.showToast('Table must have at least one row', 'warning', 2000);
        }
        return;
      }
      this.syncDOMIntoData();

      let targetRow = data.rows.length - 1;
      if (this._activeFocusedCell && this._activeFocusedCell.dataset && this._activeFocusedCell.dataset.row !== undefined) {
        const r = parseInt(this._activeFocusedCell.dataset.row, 10);
        if (!isNaN(r) && r >= 0 && r < data.rows.length) {
          targetRow = r;
        }
      }

      data.rows.splice(targetRow, 1);
      data.bounds.h = Math.max(40, data.bounds.h - 32);
      this._activeFocusedCell = null;

      this.populateGridDOM();
      this.bindCellInteractions();
      this.updateColumnLayoutReflow();
      if (typeof window.showToast === 'function') {
        window.showToast(`Deleted row ${targetRow + 1}`, 'info', 2000);
      }
    }

    addColumn() {
      this.syncDOMIntoData();
      const data = this.activeTable?.data;
      if (!data) return;
      if (data.columns.length >= TABLE_MAX_COLS) {
        if (typeof window.showToast === 'function') {
          window.showToast(`Maximum limit of ${TABLE_MAX_COLS} columns reached.`, 'warning', 2800);
        }
        return;
      }

      const pagePtWidth = (window.engine?.pages?.[this.activeTable.pageIndex]?.width) || 612;
      const maxAllowedWidth = Math.max(100, pagePtWidth - 72);

      let targetCol = data.columns.length;
      if (this._activeFocusedCell && this._activeFocusedCell.dataset && this._activeFocusedCell.dataset.col !== undefined) {
        const c = parseInt(this._activeFocusedCell.dataset.col, 10);
        if (!isNaN(c) && c >= 0 && c < data.columns.length) {
          targetCol = c + 1; // insert after focused col
        }
      }

      const defaultColWidth = Math.max(40, Math.min(80, Math.floor(maxAllowedWidth / (data.columns.length + 1))));

      data.columns.splice(targetCol, 0, {
        index: targetCol,
        width: defaultColWidth,
        header: `Col ${data.columns.length + 1}`
      });
      data.columns.forEach((c, idx) => { c.index = idx; });
      data.bounds.w = Math.min(maxAllowedWidth, data.bounds.w + defaultColWidth);

      data.rows.forEach(r => {
        r.cells.splice(targetCol, 0, { colIndex: targetCol, runs: [{ text: '', color: '#000000' }], fontSize: 10, align: 'left' });
        r.cells.forEach((c, idx) => { c.colIndex = idx; });
      });

      this.populateGridDOM();
      this.bindCellInteractions();
      this.updateColumnLayoutReflow();
      if (typeof window.showToast === 'function') {
        window.showToast(`Added column at position ${targetCol + 1}`, 'info', 2000);
      }
    }

    deleteColumn() {
      const data = this.activeTable?.data;
      if (!data || data.columns.length <= 1) {
        if (typeof window.showToast === 'function') {
          window.showToast('Table must have at least one column', 'warning', 2000);
        }
        return;
      }
      this.syncDOMIntoData();

      let targetCol = data.columns.length - 1;
      if (this._activeFocusedCell && this._activeFocusedCell.dataset && this._activeFocusedCell.dataset.col !== undefined) {
        const c = parseInt(this._activeFocusedCell.dataset.col, 10);
        if (!isNaN(c) && c >= 0 && c < data.columns.length) {
          targetCol = c;
        }
      }

      const removedCol = data.columns.splice(targetCol, 1)[0];
      data.columns.forEach((c, idx) => { c.index = idx; });
      data.bounds.w = Math.max(60, data.bounds.w - (removedCol ? removedCol.width : 60));

      data.rows.forEach(r => {
        r.cells.splice(targetCol, 1);
        r.cells.forEach((c, idx) => { c.colIndex = idx; });
      });
      this._activeFocusedCell = null;

      this.populateGridDOM();
      this.bindCellInteractions();
      this.updateColumnLayoutReflow();
      if (typeof window.showToast === 'function') {
        window.showToast(`Deleted column ${targetCol + 1}`, 'info', 2000);
      }
    }

    syncDOMIntoData() {
      if (!this.activeTable) return;
      const { gridEl, data } = this.activeTable;
      const zoom = clampZoom(window.currentZoom || 1.0);

      // Read header text and typography
      data.columns.forEach((col, cIdx) => {
        const hdrEl = gridEl.querySelector(`.table-header-cell[data-col="${cIdx}"]`);
        if (hdrEl) {
          col.header = hdrEl.innerText.trim();
          const storedPt = parseFloat(hdrEl.dataset.fontSizePt);
          if (Number.isFinite(storedPt) && storedPt > 0) {
            col.fontSize = clampFontSize(storedPt);
          } else if (hdrEl.style.fontSize) {
            const fs = parseFloat(hdrEl.style.fontSize);
            if (!isNaN(fs) && fs > 0) col.fontSize = clampFontSize(fs / zoom);
          }
          if (hdrEl.style.fontFamily) col.fontFamily = hdrEl.style.fontFamily;
          if (hdrEl.style.color) col.color = rgbToHex(hdrEl.style.color);
          if (hdrEl.style.fontWeight) col.fontWeight = hdrEl.style.fontWeight;
          if (hdrEl.style.fontStyle) col.fontStyle = hdrEl.style.fontStyle;
          if (hdrEl.style.textAlign) col.align = hdrEl.style.textAlign;
          const hdrBg = rgbToHex(hdrEl.style.backgroundColor, true);
          if (hdrBg) col.backgroundColor = hdrBg;
        }
      });

      // Read cell rich text runs with block-level node traversal
      data.rows.forEach((rowData, rIdx) => {
        rowData.cells.forEach(cell => {
          const cellEl = gridEl.querySelector(`.interactive-table-cell[data-row="${rIdx}"][data-col="${cell.colIndex}"]`);
          if (cellEl) {
            cell.runs = this.extractRunsFromCell(cellEl);
            if (cellEl.style.textAlign) {
              cell.align = cellEl.style.textAlign;
            }
            const storedPt = parseFloat(cellEl.dataset.fontSizePt);
            if (Number.isFinite(storedPt) && storedPt > 0) {
              cell.fontSize = clampFontSize(storedPt);
            } else if (cellEl.style.fontSize) {
              const fs = parseFloat(cellEl.style.fontSize);
              if (!isNaN(fs) && fs > 0) cell.fontSize = clampFontSize(fs / zoom);
            }
            if (cellEl.style.fontFamily) cell.fontFamily = cellEl.style.fontFamily;
            if (cellEl.style.color) cell.color = rgbToHex(cellEl.style.color);
            if (cellEl.style.fontWeight) cell.fontWeight = cellEl.style.fontWeight;
            if (cellEl.style.fontStyle) cell.fontStyle = cellEl.style.fontStyle;
            const cellBg = rgbToHex(cellEl.style.backgroundColor, true);
            if (cellBg) cell.backgroundColor = cellBg;
          }
        });
      });

      // Sync measured DOM header & row heights and width footprint so server PDF output matches overlay pixel-for-pixel
      const hdrRowEl = gridEl.querySelector('.table-header-row');
      if (hdrRowEl && hdrRowEl.offsetHeight > 0) {
        data.headerHeight = Math.max(20, Math.round(hdrRowEl.offsetHeight / zoom));
      }
      data.rows.forEach((rowData, rIdx) => {
        const bodyRowEl = gridEl.querySelector(`.table-row:not(.table-header-row)[data-row="${rIdx}"]`);
        if (bodyRowEl && bodyRowEl.offsetHeight > 0) {
          rowData.height = Math.max(18, Math.round(bodyRowEl.offsetHeight / zoom));
        }
      });
      const sumColW = data.columns.reduce((acc, c) => acc + clampColumnWidth(c.width), 0);
      if (sumColW > 0) data.bounds.w = sumColW;
      if (gridEl.offsetHeight > 0) {
        data.bounds.h = clampNumber(Math.round(gridEl.offsetHeight / zoom), 100, 24, 5000);
      }
    }

    /**
     * Block-Level Node Walking for Multi-Line Containers.
     */
    extractRunsFromCell(cellEl) {
      const runs = [];
      const zoom = clampZoom(window.currentZoom || 1.0);

      function walk(node, inheritedStyle, isRoot = false) {
        if (node.nodeType === Node.TEXT_NODE) {
          const rawText = (node.textContent || '').replace(/\u00A0/g, ' ');
          if (rawText.length > 0) {
            runs.push({
              text: rawText,
              color: inheritedStyle.color || '#000000',
              backgroundColor: inheritedStyle.backgroundColor || undefined,
              isBold: inheritedStyle.isBold || undefined,
              isItalic: inheritedStyle.isItalic || undefined,
              underline: inheritedStyle.underline || undefined,
              strikethrough: inheritedStyle.strikethrough || undefined,
              fontSize: inheritedStyle.fontSize || undefined,
              fontFamily: inheritedStyle.fontFamily || undefined
            });
          }
          return;
        }

        if (node.nodeType === Node.ELEMENT_NODE) {
          const tag = node.tagName.toLowerCase();
          const isBlock = !isRoot && BLOCK_TAGS.has(tag);

          // Entering block boundary: if preceding text exists without trailing newline, treat boundary as \n
          if (isBlock && runs.length > 0) {
            const lastRun = runs[runs.length - 1];
            if (!lastRun.text.endsWith('\n')) {
              lastRun.text += '\n';
            }
          }

          if (tag === 'br') {
            if (runs.length > 0) {
              runs[runs.length - 1].text += '\n';
            } else {
              runs.push({ text: '\n', color: inheritedStyle.color || '#000000' });
            }
            return;
          }

          const nextStyle = { ...inheritedStyle };
          const weightNum = parseInt(node.style.fontWeight, 10);
          if (tag === 'b' || tag === 'strong' || node.style.fontWeight === 'bold' || (!isNaN(weightNum) && weightNum >= 600)) {
            nextStyle.isBold = true;
          } else if (node.style.fontWeight === 'normal' || (!isNaN(weightNum) && weightNum < 600)) {
            nextStyle.isBold = false;
          }
          if (tag === 'i' || tag === 'em' || node.style.fontStyle === 'italic') {
            nextStyle.isItalic = true;
          } else if (node.style.fontStyle === 'normal') {
            nextStyle.isItalic = false;
          }
          if (tag === 'u' || (node.style.textDecoration && node.style.textDecoration.includes('underline'))) {
            nextStyle.underline = true;
          } else if (node.style.textDecoration === 'none') {
            nextStyle.underline = false;
          }
          if (tag === 's' || tag === 'strike' || tag === 'del' || (node.style.textDecoration && node.style.textDecoration.includes('line-through'))) {
            nextStyle.strikethrough = true;
          } else if (node.style.textDecoration === 'none') {
            nextStyle.strikethrough = false;
          }
          if (node.style.color) {
            nextStyle.color = rgbToHex(node.style.color);
          } else if (node.getAttribute('color')) {
            nextStyle.color = rgbToHex(node.getAttribute('color'));
          }
          const nodeBg = rgbToHex(node.style.backgroundColor, true);
          if (nodeBg) {
            nextStyle.backgroundColor = nodeBg;
          }
          const nodePt = node.dataset ? parseFloat(node.dataset.fontSizePt) : NaN;
          if (Number.isFinite(nodePt) && nodePt > 0) {
            nextStyle.fontSize = clampFontSize(nodePt);
          } else if (node.style.fontSize) {
            const fs = parseFloat(node.style.fontSize);
            if (!isNaN(fs) && fs > 0) nextStyle.fontSize = clampFontSize(fs / zoom);
          }
          if (node.style.fontFamily) {
            nextStyle.fontFamily = node.style.fontFamily;
          }

          const children = node.childNodes;
          for (let i = 0; i < children.length; i++) {
            walk(children[i], nextStyle, false);
          }

          // Exiting non-root block boundary: if subsequent siblings follow in same parent, emit \n
          if (isBlock && runs.length > 0 && node.nextSibling) {
            const lastRun = runs[runs.length - 1];
            if (!lastRun.text.endsWith('\n')) {
              lastRun.text += '\n';
            }
          }
        }
      }

      const baseColor = (cellEl.style.color) ? rgbToHex(cellEl.style.color) : '#000000';
      const storedBasePt = parseFloat(cellEl.dataset.fontSizePt);
      const baseFs = Number.isFinite(storedBasePt) && storedBasePt > 0
        ? clampFontSize(storedBasePt)
        : (cellEl.style.fontSize ? clampFontSize(parseFloat(cellEl.style.fontSize) / zoom) : 10);
      const baseFont = cellEl.style.fontFamily || undefined;
      const baseBold = cellEl.style.fontWeight === 'bold' || parseInt(cellEl.style.fontWeight, 10) >= 600;
      const baseItalic = cellEl.style.fontStyle === 'italic';
      const baseUnderline = Boolean(cellEl.style.textDecoration && cellEl.style.textDecoration.includes('underline'));
      const baseStrike = Boolean(cellEl.style.textDecoration && cellEl.style.textDecoration.includes('line-through'));
      const baseBg = rgbToHex(cellEl.style.backgroundColor, true) || undefined;

      walk(cellEl, {
        color: baseColor,
        backgroundColor: baseBg,
        fontSize: baseFs,
        fontFamily: baseFont,
        isBold: baseBold,
        isItalic: baseItalic,
        underline: baseUnderline,
        strikethrough: baseStrike
      }, true);

      // Plain text fallback if no runs extracted
      if (runs.length === 0) {
        const plain = (cellEl.innerText || cellEl.textContent || '').replace(/\u00A0/g, ' ').trim();
        if (plain) {
          runs.push({ text: plain, color: baseColor, backgroundColor: baseBg });
        }
      }

      // Coalesce consecutive runs with identical styling into single contiguous runs
      const coalescedRuns = [];
      for (const r of runs) {
        if (coalescedRuns.length > 0) {
          const prev = coalescedRuns[coalescedRuns.length - 1];
          if (prev.color === r.color &&
              prev.backgroundColor === r.backgroundColor &&
              Boolean(prev.isBold) === Boolean(r.isBold) &&
              Boolean(prev.isItalic) === Boolean(r.isItalic) &&
              Boolean(prev.underline) === Boolean(r.underline) &&
              Boolean(prev.strikethrough) === Boolean(r.strikethrough) &&
              prev.fontSize === r.fontSize &&
              prev.fontFamily === r.fontFamily) {
            prev.text += r.text;
            continue;
          }
        }
        coalescedRuns.push(r);
      }

      return coalescedRuns;
    }

    /**
     * Serializes the table state properties into a strictly whitelisted structured JSON payload
     * (Control #4: plain text + validated CSS enums/colors/fonts only, zero raw HTML, hard resource caps).
     */
    serializeTable() {
      this.syncDOMIntoData();
      const { pageIndex, data } = this.activeTable;

      if (data.columns.length > TABLE_MAX_COLS) {
        throw new Error(`Table exceeds maximum limit of ${TABLE_MAX_COLS} columns.`);
      }
      if (data.rows.length > TABLE_MAX_ROWS) {
        throw new Error(`Table exceeds maximum limit of ${TABLE_MAX_ROWS} rows.`);
      }

      let totalChars = 0;
      const serializedColumns = data.columns.map((c, idx) => {
        const hdr = sanitizePlainCellText(c.header || '', TABLE_MAX_CELL_CHARS);
        totalChars += hdr.length;
        return {
          index: typeof c.index === 'number' ? c.index : idx,
          width: clampColumnWidth(Math.round(c.width)),
          header: hdr,
          fontSize: clampFontSize(c.fontSize || 10),
          fontFamily: sanitizeTableFont(c.fontFamily, undefined),
          color: c.color ? sanitizeTableColor(c.color, '#0f172a') : undefined,
          fontWeight: sanitizeTableEnum(c.fontWeight, TABLE_ALLOWED_WEIGHT, 'bold'),
          fontStyle: sanitizeTableEnum(c.fontStyle, TABLE_ALLOWED_STYLE, 'normal'),
          align: sanitizeTableEnum(c.align, TABLE_ALLOWED_ALIGN, 'left'),
          backgroundColor: c.backgroundColor ? sanitizeTableColor(c.backgroundColor, 'transparent') : undefined
        };
      });

      const serializedRows = data.rows.map(r => ({
        height: r.height ? clampNumber(Math.round(r.height), 26, 16, 2000) : undefined,
        backgroundColor: r.backgroundColor ? sanitizeTableColor(r.backgroundColor, 'transparent') : undefined,
        cells: (r.cells || []).slice(0, TABLE_MAX_COLS).map((cell, ci) => {
          let cellChars = 0;
          const rawRuns = (cell.runs && cell.runs.length > 0) ? cell.runs : [{ text: '', color: '#000000' }];
          const cleanRuns = [];
          for (const run of rawRuns.slice(0, 200)) {
            const rem = Math.max(0, TABLE_MAX_CELL_CHARS - cellChars);
            const cleanTxt = sanitizePlainCellText(run.text || '', rem);
            cellChars += cleanTxt.length;
            cleanRuns.push({
              text: cleanTxt,
              color: sanitizeTableColor(run.color, '#000000'),
              isBold: Boolean(run.isBold || run.bold) || undefined,
              isItalic: Boolean(run.isItalic || run.italic) || undefined,
              underline: Boolean(run.underline) || undefined,
              strikethrough: Boolean(run.strikethrough || run.isStrike) || undefined,
              fontSize: run.fontSize ? clampFontSize(run.fontSize) : undefined,
              fontFamily: sanitizeTableFont(run.fontFamily, undefined),
              backgroundColor: run.backgroundColor ? sanitizeTableColor(run.backgroundColor, 'transparent') : undefined
            });
          }
          totalChars += cellChars;
          if (totalChars > TABLE_MAX_TOTAL_CHARS) {
            throw new Error(`Total table text exceeds maximum allowed limit of ${TABLE_MAX_TOTAL_CHARS} characters.`);
          }
          return {
            colIndex: typeof cell.colIndex === 'number' ? cell.colIndex : ci,
            runs: cleanRuns.length > 0 ? cleanRuns : [{ text: '', color: '#000000' }],
            fontSize: clampFontSize(cell.fontSize || 10),
            fontFamily: sanitizeTableFont(cell.fontFamily, undefined),
            color: cell.color ? sanitizeTableColor(cell.color, '#000000') : undefined,
            fontWeight: cell.fontWeight ? sanitizeTableEnum(cell.fontWeight, TABLE_ALLOWED_WEIGHT, 'normal') : undefined,
            fontStyle: cell.fontStyle ? sanitizeTableEnum(cell.fontStyle, TABLE_ALLOWED_STYLE, 'normal') : undefined,
            backgroundColor: cell.backgroundColor ? sanitizeTableColor(cell.backgroundColor, 'transparent') : undefined,
            align: sanitizeTableEnum(cell.align, TABLE_ALLOWED_ALIGN, 'left')
          };
        })
      }));

      return {
        pageIndex,
        tableBounds: {
          x0: clampNumber(Math.round(data.bounds.x0), 0, 0, 5000),
          y0: clampNumber(Math.round(data.bounds.y0), 0, 0, 5000),
          w: clampNumber(Math.round(data.bounds.w), 100, 40, 5000),
          h: clampNumber(Math.round(data.bounds.h), 40, 20, 5000)
        },
        columns: serializedColumns,
        rows: serializedRows,
        borderWidth: clampNumber(data.borderWidth || 0.5, 0.5, 0.0, 8),
        borderStyle: sanitizeTableEnum(data.borderStyle, TABLE_ALLOWED_BORDER, 'solid'),
        borderColor: sanitizeTableColor(data.borderColor, '#2563eb'),
        innerBorderStyle: sanitizeTableEnum(data.innerBorderStyle, TABLE_ALLOWED_BORDER, 'solid'),
        innerBorderColor: sanitizeTableColor(data.innerBorderColor, '#cbd5e1'),
        cellFill: data.cellFill ? sanitizeTableColor(data.cellFill, 'transparent') : null,
        headerFill: data.headerFill ? sanitizeTableColor(data.headerFill, '#f1f5f9') : '#f1f5f9',
        headerHeight: clampNumber(data.headerHeight || 26, 26, 18, 200),
        bottomMargin: TABLE_BOTTOM_MARGIN_PT
      };
    }

    /**
     * Commits table to PyMuPDF backend (/api/insert-table) and updates client PDF engine.
     * Implements Option A (Stateless Single-Page Transfer with automatic multi-page overflow retry)
     * plus all 5 Table Safeguards (Controls #1-#5: Boundary/Overflow, Atomic Wipe-Redraw,
     * Single Source of Truth JSON Store, Strict Sanitization/Caps, Snapshot Undo/Redo).
     */
    async commitActiveTable() {
      return await this.commitTableToPdf();
    }

    async _extractSinglePageBuffer(fullBuffer, pageIdx) {
      try {
        if (typeof PDFLib === 'undefined' || !PDFLib.PDFDocument || !fullBuffer) return null;
        const src = await PDFLib.PDFDocument.load(fullBuffer.slice(0), { ignoreEncryption: true });
        const count = src.getPageCount();
        if (pageIdx < 0 || pageIdx >= count) return null;
        const oneDoc = await PDFLib.PDFDocument.create();
        const [cp] = await oneDoc.copyPages(src, [pageIdx]);
        oneDoc.addPage(cp);
        const bytes = await oneDoc.save();
        return bytes.buffer;
      } catch (e) {
        return null;
      }
    }

    async commitTableToPdf() {
      if (!this.activeTable || this._isCommitting) return false;
      this._isCommitting = true;

      let commitSuccess = false;
      try {
        const commitBtn = this.activeTable.toolbarEl?.querySelector('.table-btn-commit');
        if (commitBtn) {
          commitBtn.disabled = true;
          commitBtn.classList.add('loading');
        }

        const isReopenedEdit = Boolean(this.activeTable.originalRecord);
        const prevTableRecord = isReopenedEdit ? JSON.parse(JSON.stringify(this.activeTable.originalRecord)) : null;
        const wasMultiPage = Boolean(this.activeTable.wasMultiPage);
        const wipeBoundsRaw = Array.isArray(this.activeTable.wipeBounds) ? this.activeTable.wipeBounds : null;

        if (typeof window.showToast === 'function') {
          window.showToast(isReopenedEdit ? 'Saving updated table, please wait...' : 'Table being inserted, please wait...', 'info', 4000);
        }

        const basePayload = this.serializeTable();
        const pageIndex = (this.activeTable && typeof this.activeTable.pageIndex === 'number') ? this.activeTable.pageIndex : 0;
        const engine = window.engine;
        const pageModel = (engine && engine.pages) ? engine.pages[pageIndex] : null;
        const activePwd = (engine && engine.docSecurity && engine.docSecurity.currentPassword) || null;
        const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/insert-table') : '/api/insert-table';

        // Helper to invoke /api/insert-table cleanly
        const postTablePayload = async (reqPayload) => {
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(reqPayload)
          });
          const contentType = res.headers.get('content-type') || '';
          let json;
          if (contentType.includes('application/json')) {
            json = await res.json();
          } else {
            const rawText = await res.text();
            throw new Error(`Server returned non-JSON response (${res.status}): ${rawText.slice(0, 120)}`);
          }
          if (!res.ok || !json.success) {
            throw new Error(json.error || `Server rejected table update (HTTP ${res.status})`);
          }
          return json;
        };

        // Option A — Stateless Single-Page Transfer Fast Path (sends ~0.35MB 1-page slice instead of 12MB full PDF!)
        let usedSinglePageMode = false;
        let preSnapshotBytes = null;
        let data = null;

        const canTrySinglePage = Boolean(
          !wasMultiPage &&
          !activePwd &&
          engine &&
          typeof engine.extractSinglePageBytes === 'function' &&
          typeof engine.applySinglePageMutation === 'function'
        );

        if (canTrySinglePage) {
          const singleBuf = await engine.extractSinglePageBytes(pageIndex);
          if (singleBuf) {
            preSnapshotBytes = singleBuf.slice(0);
            const spPayload = {
              ...basePayload,
              pageIndex: 0,
              singlePageMode: true,
              pdf_base64: arrayBufferToBase64(singleBuf)
            };
            if (wipeBoundsRaw && wipeBoundsRaw.length > 0) {
              spPayload.wipeBounds = wipeBoundsRaw.map(wb => ({ ...wb, pageIndex: 0 }));
            }
            const spData = await postTablePayload(spPayload);
            if (!spData.needsMultiPageReflow) {
              data = spData;
              usedSinglePageMode = true;
            }
          }
        }

        // Full multi-page fallback (when table overflows onto Page N+1, doc is encrypted, or table was already multi-page)
        if (!data) {
          let sourceBuffer = null;
          if (engine && typeof engine.getSynchronizedPdfBytes === 'function') {
            sourceBuffer = await engine.getSynchronizedPdfBytes();
          }
          if (!sourceBuffer && pageModel && pageModel.sourcePdfBytes) {
            sourceBuffer = pageModel.sourcePdfBytes;
          }
          if (!sourceBuffer && engine && engine.pages) {
            for (let i = 0; i < engine.pages.length; i++) {
              if (engine.pages[i] && engine.pages[i].sourcePdfBytes) {
                sourceBuffer = engine.pages[i].sourcePdfBytes;
                break;
              }
            }
          }
          preSnapshotBytes = sourceBuffer ? sourceBuffer.slice(0) : null;
          const fullPayload = {
            ...basePayload,
            pageIndex,
            singlePageMode: false
          };
          if (sourceBuffer) fullPayload.pdf_base64 = arrayBufferToBase64(sourceBuffer);
          if (activePwd) fullPayload.password = activePwd;
          if (wipeBoundsRaw && wipeBoundsRaw.length > 0) {
            fullPayload.wipeBounds = wipeBoundsRaw.map(wb => ({ ...wb, pageIndex: typeof wb.pageIndex === 'number' ? wb.pageIndex : pageIndex }));
          }
          data = await postTablePayload(fullPayload);
          usedSinglePageMode = false;
        }

        const b64 = data.updatedPdfBase64 || data.pdf_base64;
        if (!b64) {
          throw new Error(data.error || 'Failed to render table to PDF content stream');
        }

        const binaryStr = atob(b64);
        const newBytes = new Uint8Array(binaryStr.length);
        for (let i = 0; i < binaryStr.length; i++) {
          newBytes[i] = binaryStr.charCodeAt(i);
        }

        const prevPageCount = engine && engine.pages ? engine.pages.length : 0;
        if (usedSinglePageMode && typeof engine.applySinglePageMutation === 'function') {
          await engine.applySinglePageMutation(pageIndex, newBytes.buffer);
        } else if (typeof window.engine.applyNewPdfBytes === 'function') {
          await window.engine.applyNewPdfBytes(newBytes.buffer, pageIndex);
        } else if (engine && engine.pages && engine.pages[pageIndex]) {
          engine.pages[pageIndex].sourcePdfBytes = newBytes.buffer;
        }

        const reflow = data.reflow || (data.renderedBounds && data.renderedBounds.reflow) || {};
        const shiftedPages = Array.isArray(reflow.pagesShifted) ? reflow.pagesShifted : [];
        let chunksList = Array.isArray(data.renderedChunks) && data.renderedChunks.length > 0
          ? data.renderedChunks
          : (data.renderedBounds && Array.isArray(data.renderedBounds.chunks) ? data.renderedBounds.chunks : []);
        // Remap single-page slice chunk index (0) back to the true document pageIndex
        if (usedSinglePageMode && chunksList.length > 0) {
          chunksList = chunksList.map(c => ({ ...c, pageIndex }));
        }

        if (window.InlineTextEditor) {
          const invPage = (idx) => {
            if (typeof window.InlineTextEditor.clearPageCache === 'function') {
              window.InlineTextEditor.clearPageCache(idx);
            } else if (window.InlineTextEditor.pageSpansCache) {
              delete window.InlineTextEditor.pageSpansCache[idx];
            }
          };
          invPage(pageIndex);
          chunksList.forEach(c => {
            if (typeof c.pageIndex === 'number') invPage(c.pageIndex);
          });
          shiftedPages.forEach(pNum => {
            const idx = usedSinglePageMode ? pageIndex : (Number(pNum) - 1);
            if (idx >= 0) invPage(idx);
          });
        }

        // Synchronize table bounds to the EXACT outer rectangle PyMuPDF drew onto the PDF page
        if (data.renderedBounds && typeof data.renderedBounds.x0 === 'number') {
          this.activeTable.data.bounds = {
            x0: data.renderedBounds.x0,
            y0: data.renderedBounds.y0,
            w: data.renderedBounds.w,
            h: data.renderedBounds.h
          };
        }

        // Control #3 (Single Source of Truth): Register canonical structured JSON in pageModel.tables AND useEditorStore!
        let tableRecord = null;
        if (pageModel) {
          if (!pageModel.baseSinglePageBytes && preSnapshotBytes) {
            pageModel.baseSinglePageBytes = usedSinglePageMode
              ? preSnapshotBytes.slice(0)
              : await this._extractSinglePageBuffer(preSnapshotBytes, pageIndex);
          }
          if (!pageModel.tables) pageModel.tables = [];
          const rootId = this.activeTable.tableId || ('tbl_' + Date.now());
          const groupId = rootId;
          const chunks = chunksList;
          const spannedPages = [...new Set([pageIndex, ...chunks.map(c => c.pageIndex).filter(n => typeof n === 'number')])];
          // Remove any stale copies of this tableId before storing updated canonical record
          pageModel.tables = pageModel.tables.filter(t => t.id !== rootId && t.tableGroupId !== groupId);
          tableRecord = {
            id: rootId,
            tableGroupId: groupId,
            rootRecordId: rootId,
            rootPageIndex: pageIndex,
            isContinuation: false,
            spannedPages,
            pageIndex,
            data: JSON.parse(JSON.stringify(this.activeTable.data)),
            prePdfBytes: preSnapshotBytes ? preSnapshotBytes.slice(0) : null
          };
          pageModel.tables.push(tableRecord);

          // Persist canonical table JSON to Zustand-style store (Control #3)
          if (window.useEditorStore && typeof window.useEditorStore.setTableRecord === 'function') {
            window.useEditorStore.setTableRecord(rootId, tableRecord);
          }

          // Register linked continuation boundary records on every overflow page
          for (const ch of chunks) {
            if (typeof ch.pageIndex !== 'number' || ch.pageIndex === pageIndex) continue;
            const contPm = engine && engine.pages && engine.pages[ch.pageIndex];
            if (!contPm) continue;
            if (!contPm.tables) contPm.tables = [];
            contPm.tables = contPm.tables.filter(t => t.tableGroupId !== groupId);
            const contData = JSON.parse(JSON.stringify(this.activeTable.data));
            contData.bounds = { x0: ch.x0, y0: ch.y0, w: ch.w, h: ch.h };
            contPm.tables.push({
              id: `${rootId}_cont_p${ch.pageIndex}`,
              tableGroupId: groupId,
              rootRecordId: rootId,
              rootPageIndex: pageIndex,
              isContinuation: true,
              spannedPages,
              pageIndex: ch.pageIndex,
              data: contData,
              prePdfBytes: preSnapshotBytes ? preSnapshotBytes.slice(0) : null
            });
          }
        }

        // Re-render affected page(s)
        const addedContinuation = !usedSinglePageMode && engine && engine.pages && engine.pages.length !== prevPageCount;
        const multiPageAffected = !usedSinglePageMode && (addedContinuation || chunksList.length > 1 || shiftedPages.length > 1 || shiftedPages.some(pNum => (Number(pNum) - 1) !== pageIndex));
        if (multiPageAffected && typeof window.renderAllPages === 'function') {
          await window.renderAllPages(true);
          if (typeof window.renderThumbnails === 'function') window.renderThumbnails();
        } else if (typeof window.renderSinglePage === 'function') {
          await window.renderSinglePage(pageIndex);
        } else if (typeof window.renderAllPages === 'function') {
          await window.renderAllPages(true);
        }

        commitSuccess = true;
        if (typeof window.hasUnsavedChanges !== 'undefined') window.hasUnsavedChanges = true;
        this.renderInsertedTableBoundaries();

        if (!usedSinglePageMode && (chunksList.length > 1 || shiftedPages.length > 0)) {
          const splitNote = `Table split across ${chunksList.length} page(s)${shiftedPages.length ? ` & shifted existing content on Page(s) ${shiftedPages.join(', ')}` : ''}${reflow.overflowPagesAdded ? ` (+${reflow.overflowPagesAdded} page added)` : ''}.`;
          if (typeof window.showToast === 'function') window.showToast(splitNote, 'info', 4800);
          if (typeof window.logServerAction === 'function') window.logServerAction('TABLE_INSERT_SPLIT_REFLOW', splitNote, 'INFO');
        }

        // Control #5 (Snapshot-Based Undo/Redo Recovery): save exact pre-edit & post-edit bytes + canonical table JSON
        if (typeof window.recordAction === 'function' && tableRecord) {
          const clonedTableRec = {
            id: tableRecord.id,
            tableGroupId: tableRecord.tableGroupId,
            rootRecordId: tableRecord.rootRecordId,
            rootPageIndex: tableRecord.rootPageIndex,
            spannedPages: [...tableRecord.spannedPages],
            pageIndex: tableRecord.pageIndex,
            data: JSON.parse(JSON.stringify(tableRecord.data)),
            prePdfBytes: preSnapshotBytes ? preSnapshotBytes.slice(0) : null
          };
          window.recordAction({
            type: isReopenedEdit ? 'edit_table' : 'insert_table',
            isSinglePage: usedSinglePageMode,
            pageIndex,
            rows: basePayload.rows.length,
            cols: basePayload.columns.length,
            tableBounds: tableRecord.data.bounds,
            tableRecord: clonedTableRec,
            prevTableRecord: prevTableRecord,
            prevPdfBytes: preSnapshotBytes ? preSnapshotBytes.slice(0) : null,
            prePdfBytes: preSnapshotBytes ? preSnapshotBytes.slice(0) : null,
            newPdfBytes: newBytes.buffer.slice(0)
          });
        }

        if (typeof window.showToast === 'function') {
          window.showToast(isReopenedEdit ? 'Table updated and saved cleanly!' : 'Table inserted and saved into PDF successfully!', 'success', 3000);
        }
      } catch (err) {
        console.error('[Interactive Table Error]', err);
        if (typeof window.showToast === 'function') {
          window.showToast(`Error saving table: ${err.message}`, 'error', 5000);
        }
        if (window.telemetryLogger) {
          window.telemetryLogger.captureException(err, 'InteractiveTableOverlayManager.commitTableToPdf', 'table-commit', 'interactive_table_overlay');
        }
      } finally {
        this._isCommitting = false;
        const leftoverLoader = document.getElementById('table-inserting-loader');
        if (leftoverLoader) leftoverLoader.remove();

        const commitBtn = this.activeTable?.toolbarEl?.querySelector('.table-btn-commit');
        if (commitBtn) {
          commitBtn.disabled = false;
          commitBtn.classList.remove('loading');
        }
        if (commitSuccess) {
          try {
            if (this.activeTable) this.activeTable.originalRecord = null;
            this.destroyActiveTable();
            this.renderInsertedTableBoundaries();
          } catch (teardownErr) {
            console.warn('[Table Overlay] Teardown warning:', teardownErr);
          }
        }
      }
      return commitSuccess;
    }

    /**
     * Renders invisible pixel-exact hover hitboxes for committed tables on target page wrappers.
     * On hover, displays a stylish PDF Editor blue top-left "Move / Edit" flag touching the exact
     * top-left corner of the table, with automatic inside-corner docking when closely stacked below
     * another table or near the top edge of the page.
     */
    renderInsertedTableBoundaries() {
      document.querySelectorAll('.inserted-table-boundary').forEach(b => b.remove());
      const engine = window.engine;
      if (!engine || !engine.pages) return;

      engine.pages.forEach((pageModel, pageIdx) => {
        if (!pageModel.tables || pageModel.tables.length === 0) return;
        const pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
        if (!pageWrapper) return;

        const { originX, originY, scaleX, scaleY } = this._getPageCanvasMetrics(pageWrapper, pageModel);

        // Precompute exact screen-pixel rects for every table on this page to resolve close-stack collisions
        const visibleTables = pageModel.tables
          .map((tblRecord, tblIdx) => ({ tblRecord, tblIdx }))
          .filter(({ tblRecord }) => !(this.activeTable && this.activeTable.tableId === tblRecord.id))
          .map(({ tblRecord, tblIdx }) => {
            const b = tblRecord.data.bounds;
            const leftPx = Math.round(b.x0 * scaleX) + originX;
            const topPx = Math.round(b.y0 * scaleY) + originY;
            const widthPx = Math.max(24, Math.round(b.w * scaleX));
            const heightPx = Math.max(20, Math.round(b.h * scaleY));
            return { tblRecord, tblIdx, leftPx, topPx, widthPx, heightPx };
          });

        visibleTables.forEach((entry, idx) => {
          const { tblRecord, tblIdx, leftPx, topPx, widthPx, heightPx } = entry;
          const boundEl = document.createElement('div');
          boundEl.className = 'inserted-table-boundary';
          boundEl.dataset.tableId = tblRecord.id;
          boundEl.dataset.pageIndex = pageIdx;
          boundEl.style.left = `${leftPx}px`;
          boundEl.style.top = `${topPx}px`;
          boundEl.style.width = `${widthPx}px`;
          boundEl.style.height = `${heightPx}px`;

          // Detect if placing the flag above top-left would collide with page top or a closely stacked upper table
          const triggerFootprintW = 112;
          const triggerFootprintH = 28;
          const tooCloseToPageTop = (topPx - originY) < triggerFootprintH;
          const collidesWithUpperTable = visibleTables.some((other, oIdx) => {
            if (oIdx === idx) return false;
            const otherBottom = other.topPx + other.heightPx;
            const otherRight = other.leftPx + other.widthPx;
            const verticalConflict = otherBottom >= (topPx - triggerFootprintH - 2) && other.topPx <= (topPx + 4);
            const horizConflict = otherRight >= (leftPx - 4) && other.leftPx <= (leftPx + triggerFootprintW);
            return verticalConflict && horizConflict;
          });

          const triggerWrap = document.createElement('div');
          triggerWrap.className = 'inserted-table-trigger-wrap' + ((tooCloseToPageTop || collidesWithUpperTable) ? ' dock-inside-top-left' : '');
          triggerWrap.innerHTML = `
            <button type="button" class="inserted-table-move-edit-btn" title="Move or Edit this Table">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6"><polyline points="5 9 2 12 5 15"></polyline><polyline points="9 5 12 2 15 5"></polyline><polyline points="15 19 12 22 9 19"></polyline><polyline points="19 9 22 12 19 15"></polyline><line x1="2" y1="12" x2="22" y2="12"></line><line x1="12" y1="2" x2="12" y2="22"></line></svg>
              <span>Move / Edit</span>
            </button>
          `;
          boundEl.appendChild(triggerWrap);

          const activateTable = async (e) => {
            if (e) { e.preventDefault(); e.stopPropagation(); }
            await this.reopenCommittedTable(pageModel, tblRecord, tblIdx);
          };

          boundEl.addEventListener('dblclick', activateTable);
          const editBtn = triggerWrap.querySelector('.inserted-table-move-edit-btn');
          if (editBtn) editBtn.addEventListener('click', activateTable);

          pageWrapper.appendChild(boundEl);
        });
      });
    }

    /**
     * Option B (Auto-Open Rich Interactive Table Editor) + Controls #2 & #3:
     * Hydrates directly from canonical structured JSON in useEditorStore (never re-parsing PDF canvas!),
     * opens instantaneously at 60fps for single-page tables using atomic wipeBounds-on-commit,
     * and focuses the exact clicked cell when opened from Edit Text mode!
     */
    async reopenCommittedTable(pageModel, tblRecord, tblIdx, opts = {}) {
      if (this.activeTable) {
        if (this.activeTable.tableId === tblRecord.id || (tblRecord.tableGroupId && this.activeTable.tableId === tblRecord.tableGroupId)) {
          if (opts && opts.focusCell) this._focusCellInActiveTable(opts.focusCell);
          return;
        }
        const ok = await this.commitTableToPdf();
        if (!ok) return;
      }

      // Item #31: If user clicked Move/Edit on a continuation chunk on Page 2+, resolve to the unified root record!
      if (tblRecord.isContinuation && tblRecord.tableGroupId && window.engine && Array.isArray(window.engine.pages)) {
        for (const pm of window.engine.pages) {
          if (!pm || !Array.isArray(pm.tables)) continue;
          const root = pm.tables.find(t => !t.isContinuation && (t.tableGroupId === tblRecord.tableGroupId || t.id === tblRecord.rootRecordId));
          if (root) {
            pageModel = pm;
            tblRecord = root;
            break;
          }
        }
      }

      const dynPageIdx = (window.engine && window.engine.pages) ? window.engine.pages.indexOf(pageModel) : tblRecord.pageIndex;
      const effectivePageIndex = dynPageIdx >= 0 ? dynPageIdx : (tblRecord.pageIndex || 0);
      tblRecord.pageIndex = effectivePageIndex;
      const groupId = tblRecord.tableGroupId || tblRecord.id;
      const wasMultiPage = Array.isArray(tblRecord.spannedPages) && tblRecord.spannedPages.length > 1;

      // Control #3: Hydrate strictly from canonical structured JSON store when available (Single Source of Truth)
      const storedCanonical = (window.useEditorStore && typeof window.useEditorStore.getTableRecord === 'function')
        ? window.useEditorStore.getTableRecord(tblRecord.id)
        : null;
      const canonicalData = (storedCanonical && storedCanonical.data)
        ? JSON.parse(JSON.stringify(storedCanonical.data))
        : JSON.parse(JSON.stringify(tblRecord.data));

      // Snapshot original record BEFORE removing so Cancel / Esc or Undo restores cleanly!
      const originalSnapshot = {
        id: tblRecord.id,
        tableGroupId: groupId,
        rootRecordId: tblRecord.id,
        rootPageIndex: effectivePageIndex,
        spannedPages: tblRecord.spannedPages ? [...tblRecord.spannedPages] : [effectivePageIndex],
        pageIndex: effectivePageIndex,
        data: JSON.parse(JSON.stringify(canonicalData)),
        prePdfBytes: tblRecord.prePdfBytes ? tblRecord.prePdfBytes.slice(0) : null,
        postPdfBytes: pageModel.sourcePdfBytes ? pageModel.sourcePdfBytes.slice(0) : null
      };

      // Remove root AND all linked continuation records across all pages before editing
      if (window.engine && Array.isArray(window.engine.pages)) {
        window.engine.pages.forEach(pm => {
          if (pm && Array.isArray(pm.tables)) {
            pm.tables = pm.tables.filter(t => t.id !== tblRecord.id && (!groupId || t.tableGroupId !== groupId));
          }
        });
      }

      // Control #2: For single-page tables, open at 0ms and defer atomic wipe-and-redraw to commitTableToPdf() via wipeBounds!
      // For multi-page split tables, restore prePdfBytes cleanly first so continuation pages are reclaimed before editing.
      let wipeBounds = null;
      let deferWipeToCommit = false;
      if (wasMultiPage && tblRecord.prePdfBytes && window.engine && typeof window.engine.applyNewPdfBytes === 'function') {
        await window.engine.applyNewPdfBytes(tblRecord.prePdfBytes.slice(0));
        if (window.engine.pdfjsDoc && window.engine.pages.length > window.engine.pdfjsDoc.numPages) {
          window.engine.pages.length = window.engine.pdfjsDoc.numPages;
        }
        if (typeof window.renderAllPages === 'function') await window.renderAllPages(true);
        if (typeof window.renderThumbnails === 'function') await window.renderThumbnails();
        pageModel = window.engine.pages[effectivePageIndex] || pageModel;
      } else if (originalSnapshot.data && originalSnapshot.data.bounds) {
        wipeBounds = [{
          pageIndex: effectivePageIndex,
          x0: originalSnapshot.data.bounds.x0,
          y0: originalSnapshot.data.bounds.y0,
          w: originalSnapshot.data.bounds.w,
          h: originalSnapshot.data.bounds.h
        }];
        deferWipeToCommit = true;
      } else {
        await this.recompilePageTables(pageModel);
      }
      this.renderInsertedTableBoundaries();

      const pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
      this.activeTable = {
        tableId: tblRecord.id,
        pageIndex: effectivePageIndex,
        pageWrapper,
        data: canonicalData,
        originalRecord: originalSnapshot,
        originalPageModel: pageModel,
        wipeBounds,
        wasMultiPage,
        _deferWipeToCommit: deferWipeToCommit,
        openedFromEditText: Boolean(opts && opts.openedFromEditText),
        containerEl: null,
        toolbarEl: null,
        gridEl: null
      };

      this.renderTableOverlay();
      if (opts && opts.focusCell) {
        this._focusCellInActiveTable(opts.focusCell);
      }
      if (typeof window.showToast === 'function') {
        window.showToast(
          opts && opts.openedFromEditText
            ? 'Rich Table Editor opened — rows & borders grow smoothly as you type. Click Save Table when done.'
            : 'Table activated. Edit cells, drag handle to move, click Save Table to commit, or Esc to cancel.',
          'info',
          3800
        );
      }
    }

    /**
     * Focuses a specific (row, col) cell inside the open interactive table overlay and places the caret inside it.
     */
    _focusCellInActiveTable(focusCell) {
      if (!this.activeTable || !this.activeTable.gridEl || !focusCell) return;
      const grid = this.activeTable.gridEl;
      const col = typeof focusCell.col === 'number' ? focusCell.col : 0;
      const row = typeof focusCell.row === 'number' ? focusCell.row : 0;
      let target = null;
      if (row < 0) {
        target = grid.querySelector(`.table-header-cell[data-col="${col}"]`) || grid.querySelector('.table-header-cell');
      } else {
        target = grid.querySelector(`.interactive-table-cell[data-row="${row}"][data-col="${col}"]`)
          || grid.querySelector(`.interactive-table-cell[data-row="${row}"]`)
          || grid.querySelector('.interactive-table-cell');
      }
      if (target) {
        this.selectCell(target, false);
        try {
          target.focus();
          const range = document.createRange();
          range.selectNodeContents(target);
          range.collapse(false);
          const sel = window.getSelection();
          if (sel) {
            sel.removeAllRanges();
            sel.addRange(range);
          }
          this.cacheSelection();
          this.syncRootToolbarState();
        } catch (_) {}
      }
    }

    /**
     * Deletes a committed table and restores pre-table PDF bytes cleanly.
     */
    async deleteCommittedTable(pageModel, tblRecord, tblIdx) {
      const dynPageIdx = (window.engine && window.engine.pages) ? window.engine.pages.indexOf(pageModel) : tblRecord.pageIndex;
      const effectivePageIndex = dynPageIdx >= 0 ? dynPageIdx : (tblRecord.pageIndex || 0);

      // Remove this table record AND any linked continuation-page table parts sharing the same id/groupId (Item #31)
      const groupId = tblRecord.tableGroupId || tblRecord.id;
      if (window.useEditorStore && typeof window.useEditorStore.deleteTableRecord === 'function') {
        window.useEditorStore.deleteTableRecord(tblRecord.id);
      }
      if (window.engine && Array.isArray(window.engine.pages)) {
        window.engine.pages.forEach(pm => {
          if (pm && Array.isArray(pm.tables)) {
            pm.tables = pm.tables.filter(t => t.id !== tblRecord.id && (!groupId || t.tableGroupId !== groupId));
          }
        });
      }

      // If the table spanned multiple pages (or added continuation pages), restore prePdfBytes across ALL pages atomically!
      if (tblRecord.prePdfBytes && window.engine && typeof window.engine.applyNewPdfBytes === 'function') {
        await window.engine.applyNewPdfBytes(tblRecord.prePdfBytes.slice(0));
        // Trim any extra overflow pages that were created solely by this table
        if (window.engine.pdfjsDoc && window.engine.pages.length > window.engine.pdfjsDoc.numPages) {
          window.engine.pages.length = window.engine.pdfjsDoc.numPages;
        }
        if (typeof window.renderAllPages === 'function') await window.renderAllPages(true);
        if (typeof window.renderThumbnails === 'function') await window.renderThumbnails();
      } else {
        await this.recompilePageTables(pageModel);
      }
      this.renderInsertedTableBoundaries();

      if (typeof window.recordAction === 'function') {
        window.recordAction({
          type: 'delete_table',
          pageIndex: effectivePageIndex,
          tableRecord: {
            id: tblRecord.id,
            pageIndex: effectivePageIndex,
            data: JSON.parse(JSON.stringify(tblRecord.data)),
            prePdfBytes: tblRecord.prePdfBytes ? tblRecord.prePdfBytes.slice(0) : null
          },
          prePdfBytes: tblRecord.prePdfBytes ? tblRecord.prePdfBytes.slice(0) : null
        });
      }

      if (typeof window.showToast === 'function') {
        window.showToast('Table removed successfully.', 'info', 2500);
      }
    }

    /**
     * Sequentially reapplies remaining committed tables for ONLY the target page
     * onto a freshly spliced current document buffer (preserving all edits/tables on every other page!).
     */
    async recompilePageTables(pageModel) {
      if (!pageModel || !window.engine) return;
      const pIdx = window.engine.pages ? window.engine.pages.indexOf(pageModel) : 0;
      if (pIdx < 0) return;

      let currentBuffer = await window.engine.getSynchronizedPdfBytes();
      if (!currentBuffer) currentBuffer = pageModel.sourcePdfBytes ? pageModel.sourcePdfBytes.slice(0) : null;
      if (!currentBuffer) return;

      // Splice ONLY page pIdx back to its clean pre-table single-page snapshot so other pages remain 100% intact
      if (pageModel.baseSinglePageBytes && typeof PDFLib !== 'undefined' && PDFLib.PDFDocument) {
        try {
          const fullDoc = await PDFLib.PDFDocument.load(currentBuffer.slice(0), { ignoreEncryption: true });
          const baseOneDoc = await PDFLib.PDFDocument.load(pageModel.baseSinglePageBytes.slice(0), { ignoreEncryption: true });
          if (pIdx < fullDoc.getPageCount() && baseOneDoc.getPageCount() > 0) {
            const [cleanPage] = await fullDoc.copyPages(baseOneDoc, [0]);
            fullDoc.removePage(pIdx);
            fullDoc.insertPage(pIdx, cleanPage);
            const splicedBytes = await fullDoc.save();
            currentBuffer = splicedBytes.buffer;
          }
        } catch (spliceErr) {
          console.warn('[Table Recompile] Single-page splice fallback:', spliceErr);
        }
      }

      const activePwd = (window.engine.docSecurity && window.engine.docSecurity.currentPassword) || null;
      const tables = pageModel.tables || [];
      for (const tbl of tables) {
        tbl.pageIndex = pIdx;
        const payload = {
          pageIndex: pIdx,
          tableBounds: tbl.data.bounds,
          columns: tbl.data.columns,
          rows: tbl.data.rows,
          borderWidth: tbl.data.borderWidth,
          borderStyle: tbl.data.borderStyle,
          borderColor: tbl.data.borderColor,
          innerBorderStyle: tbl.data.innerBorderStyle,
          innerBorderColor: tbl.data.innerBorderColor,
          cellFill: tbl.data.cellFill,
          headerFill: tbl.data.headerFill,
          headerHeight: tbl.data.headerHeight,
          pdf_base64: arrayBufferToBase64(currentBuffer)
        };
        if (activePwd) payload.password = activePwd;
        try {
          const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/insert-table') : '/api/insert-table';
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
          });
          const data = await res.json();
          if (data.success && (data.updatedPdfBase64 || data.pdf_base64)) {
            if (data.renderedBounds && typeof data.renderedBounds.x0 === 'number') {
              tbl.data.bounds = {
                x0: data.renderedBounds.x0,
                y0: data.renderedBounds.y0,
                w: data.renderedBounds.w,
                h: data.renderedBounds.h
              };
            }
            const b64 = data.updatedPdfBase64 || data.pdf_base64;
            const bin = atob(b64);
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
            currentBuffer = bytes.buffer;
          }
        } catch (reErr) {
          console.error('[Table Recompile Error]', reErr);
        }
      }

      if (typeof window.engine.applyNewPdfBytes === 'function') {
        await window.engine.applyNewPdfBytes(currentBuffer, pIdx);
      } else {
        pageModel.sourcePdfBytes = currentBuffer;
      }
      if (typeof window.renderSinglePage === 'function') {
        await window.renderSinglePage(pIdx);
      }
    }

    /**
     * Updates overlay position, column widths, zoom-scaled font sizes, and this page's table boundaries when zooming.
     */
    updatePageZoom(pageModel, pageIdx, newZoom) {
      const zoom = clampZoom(newZoom || window.currentZoom || 1.0);
      if (this.activeTable && this.activeTable.pageIndex === pageIdx) {
        const { containerEl, gridEl, pageWrapper, data } = this.activeTable;
        const { originX, originY, scaleX, scaleY } = this._getPageCanvasMetrics(pageWrapper, pageModel, zoom);

        const leftPx = Math.round(data.bounds.x0 * scaleX) + originX;
        const topPx = Math.round(data.bounds.y0 * scaleY) + originY;

        containerEl.style.left = `${leftPx}px`;
        containerEl.style.top = `${topPx}px`;

        if (gridEl) {
          gridEl.querySelectorAll('[data-font-size-pt]').forEach(el => {
            const pt = parseFloat(el.dataset.fontSizePt);
            if (Number.isFinite(pt) && pt > 0) {
              el.style.fontSize = `${(pt * zoom).toFixed(2)}pt`;
            }
          });
        }

        this.updateColumnLayoutReflow();
      }

      // Rescale ONLY this page's boundaries pixel-exact to the PDF canvas
      const pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
      if (pageWrapper && pageModel.tables && pageModel.tables.length > 0) {
        const { originX, originY, scaleX, scaleY } = this._getPageCanvasMetrics(pageWrapper, pageModel, zoom);
        pageWrapper.querySelectorAll('.inserted-table-boundary').forEach(boundEl => {
          const rec = pageModel.tables.find(t => t.id === boundEl.dataset.tableId);
          if (rec && rec.data && rec.data.bounds) {
            boundEl.style.left = `${Math.round(rec.data.bounds.x0 * scaleX) + originX}px`;
            boundEl.style.top = `${Math.round(rec.data.bounds.y0 * scaleY) + originY}px`;
            boundEl.style.width = `${Math.max(24, Math.round(rec.data.bounds.w * scaleX))}px`;
            boundEl.style.height = `${Math.max(20, Math.round(rec.data.bounds.h * scaleY))}px`;
          }
        });
      }
    }

    /**
     * Aligns the active table wrapper horizontally relative to page dimensions
     * (left, center, right) in Edit Table mode without modifying internal cell text alignment.
     */
    alignActiveTable(alignment) {
      if (!this.activeTable || !this.activeTable.containerEl) return false;
      const zoom = clampZoom(window.currentZoom || 1.0);
      const wrapperStyle = window.getComputedStyle(this.activeTable.pageWrapper);
      const padLeft = parseFloat(wrapperStyle.paddingLeft) || 0;

      const pageIndex = this.activeTable.pageIndex;
      const pageModel = (window.engine && window.engine.pages) ? window.engine.pages[pageIndex] : null;
      const pageWidth = (pageModel && pageModel.width) ? pageModel.width : 612;

      const tableWidth = clampNumber(this.activeTable.data.bounds.w, 100, 40, 5000);
      const margin = 36; // 0.5 inch margin

      let newX0 = 36;
      if (alignment === 'center') {
        newX0 = Math.max(margin, Math.round((pageWidth - tableWidth) / 2));
      } else if (alignment === 'right') {
        newX0 = Math.max(margin, Math.round(pageWidth - tableWidth - margin));
      } else {
        newX0 = margin;
      }

      this.activeTable.data.bounds.x0 = newX0;
      const newLeftPx = Math.round(newX0 * zoom) + padLeft;
      this.activeTable.containerEl.style.left = `${newLeftPx}px`;
      return true;
    }

    /**
     * Destroys active table overlay DOM and resets state.
     * Sweeps any orphaned table overlays to prevent UI thread locks.
     */
    destroyActiveTable() {
      if (this.activeTable) {
        if (this.activeTable.containerEl) {
          try { this.activeTable.containerEl.remove(); } catch (_) {}
        }
        this.activeTable = null;
      }
      document.querySelectorAll('.interactive-table-container').forEach(el => {
        try { el.remove(); } catch (_) {}
      });
      this.clearSelection();
      this._activeFocusedCell = null;
      this._cachedSelectionRange = null;
      this._rangeTimestamp = 0;
      this.exitPlacementMode();
      this.renderInsertedTableBoundaries();
    }

    escapeHtml(str) {
      if (!str) return '';
      return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
    }
  }

  // Register on window
  window.InteractiveTableOverlay = new InteractiveTableOverlayManager();
  window.addEventListener('DOMContentLoaded', () => {
    window.InteractiveTableOverlay.init();
  });

})(window);
