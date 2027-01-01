/**
 * inline-text-editor.js
 *
 * Native Inline Text-Editing Engine for PDF Editor.
 * - Supports exact user text selection (single word, partial phrase, or multi-word range)
 *   without escalating to entire lines or paragraphs.
 * - Cleanly restores original text on Escape, clicking outside the editor, or toggling
 *   "Edit Text" off (zero orphaned white masks, zero disappearing text).
 * - Commits surgically via Apply button or Enter (Ctrl+Enter) with automatic sub-span
 *   preservation vs. sibling-word reflow when length changes.
 */

(function (window) {
  'use strict';

  class InlineTextEditorManager {
    constructor() {
      this.isActive = false;
      this.pageSpansCache = {}; // pageIndex -> { spans: [], lines: [], blocks: [], fonts: [] }
      this.activeEditor = null;
      this.pendingUpdates = [];
      this.loadedFontFaces = new Set();
      this.lastActiveRange = null;
      this.lastActiveRangeTimestamp = 0;
      this._preActivationSelection = null;
      this._fontCheckCache = {};
      this._isCommitting = false;
      this._activeCommitPromise = null;
      this._isReflowing = false;
      this.hoveredLine = null;
      this.lastFocusedLine = null;
      this._pointerDownPos = null;
      this.currentZoom = 1;
      this.initialized = false;
    }

    getZoom() {
      const z = Number(window.currentZoom || this.currentZoom || 1);
      return (Number.isFinite(z) && z > 0) ? z : 1;
    }

    init() {
      if (this.initialized) return;
      this.initialized = true;

      // Track non-collapsed text selections made in either PDF.js textLayer
      document.addEventListener('selectionchange', () => {
        const sel = window.getSelection();
        if (!sel || sel.rangeCount === 0) return;
        const range = sel.getRangeAt(0);
        const common = range.commonAncestorContainer;
        const ancestorEl = common.nodeType === Node.ELEMENT_NODE ? common : common.parentElement;
        if (this.activeEditor && this.activeEditor.inputEl && ancestorEl && this.activeEditor.inputEl.contains(ancestorEl)) {
          const offs = this._measureSelectionOffsetsInEl(this.activeEditor.inputEl, range);
          if (offs) {
            this.activeEditor._savedSelectionOffsets = offs;
            this._syncToolbarToCaretRun(offs);
          }
          return;
        }
        if (sel.isCollapsed) return;
        if (ancestorEl && (ancestorEl.closest('.inline-text-overlay-layer') || ancestorEl.closest('.textLayer'))) {
          this.lastActiveRange = range.cloneRange();
          this.lastActiveRangeTimestamp = Date.now();
        }
      });

      // Clicking outside the active inline editor commits if user modified
      document.addEventListener('mousedown', (e) => {
        if (!this.activeEditor) return;
        const target = e.target;
        if (!target) return;

        // Allow clicks inside the active editor, its drag handle, its
        if (
          (this.activeEditor.inputEl && this.activeEditor.inputEl.contains(target)) ||
          (this.activeEditor.dragHandleEl && this.activeEditor.dragHandleEl.contains(target)) ||
          (this.activeEditor.actionBarEl && this.activeEditor.actionBarEl.contains(target)) ||
          target.closest('.inline-text-action-bar') ||
          target.closest('.inline-text-drag-handle') ||
          target.closest('.inline-text-input-box') ||
          target.closest('#secondary-toolbar') ||
          target.closest('.secondary-toolbar') ||
          target.closest('.winword-format-bar') ||
          target.closest('.opt2-topbar') ||
          target.closest('.opt2-color-anchor') ||
          target.closest('.opt2-color-popover') ||
          target.closest('.pro-slim-header') ||
          target.closest('.pro-dropdown-panel') ||
          target.closest('#contextual-feature-bar') ||
          target.closest('#modal-font-fallback')
        ) {
          return;
        }

        // Check whether the user actually edited the text or formatting
        const ed = this.activeEditor;
        const curTxt = this._getCleanEditorText(ed.inputEl);
        const sp = ed.span || {};
        const origBold = Boolean(sp.isBold || (sp.fontWeight && sp.fontWeight >= 600));
        const origItalic = Boolean(sp.isItalic || sp.fontStyle === 'italic');
        const origU = Boolean(sp.textDecoration && sp.textDecoration.includes('underline'));
        const origS = Boolean(sp.textDecoration && sp.textDecoration.includes('line-through'));
        const st = ed.editStyle || {};
        const hasEdits = (
          curTxt !== ed.originalSelectedText ||
          Boolean(st.isBold) !== origBold ||
          Boolean(st.isItalic) !== origItalic ||
          Boolean(st.underline) !== origU ||
          Boolean(st.strikethrough) !== origS ||
          ed.hasMoved ||
          Boolean(ed.userStyleOverrides && Object.keys(ed.userStyleOverrides).length > 0) ||
          Math.abs((st.fontSize || 12) - this.sanitizeMetric(sp.size, 12)) > 0.25 ||
          String(st.color || '').toLowerCase() !== String(sp.color || '#000000').toLowerCase() ||
          String(st.fontFamily || '').toLowerCase() !== String(sp.font || 'Helvetica').toLowerCase()
        );

        // Suppress the immediately following mouseup so closing/committing an
        this._suppressNextMouseUpUntil = Date.now() + 350;
        if (hasEdits) {
          this.commitActiveEditor();
        } else {
          // Clicking outside without edits cancels cleanly and restores
          this.cancelActiveEditor();
        }
      }, true);

      // Escape key ALWAYS cancels active editor cleanly
      window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && this.activeEditor) {
          e.preventDefault();
          e.stopPropagation();
          e.stopImmediatePropagation();
          this.cancelActiveEditor();
          return;
        }
        if (e.key === 'Enter' && e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && this.isActive && !this.activeEditor) {
          const tgt = this.hoveredLine || this.lastFocusedLine;
          if (tgt && tgt.lineBbox) {
            e.preventDefault();
            e.stopPropagation();
            this.pushDownAtActiveLine(16);
          }
        }
      }, true);

      this.setupToolbarListeners();
    }

    getActiveSelectionRange() {
      const sel = window.getSelection();
      if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
        return sel.getRangeAt(0).cloneRange();
      }
      if (this.lastActiveRange && (Date.now() - (this.lastActiveRangeTimestamp || 0) < 6000)) {
        return this.lastActiveRange;
      }
      return null;
    }

    /**
     * Capture any native text selection from PDF.js textLayer right before entering Edit Text mode
     */
    capturePreActivationSelection() {
      const sel = window.getSelection();
      let range = null;
      if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
        range = sel.getRangeAt(0);
      } else if (this.lastActiveRange && (Date.now() - this.lastActiveRangeTimestamp < 4000)) {
        range = this.lastActiveRange;
      }
      if (!range) {
        this._preActivationSelection = null;
        return;
      }
      const text = range.toString();
      if (!text || !text.trim()) {
        this._preActivationSelection = null;
        return;
      }
      const node = range.startContainer;
      const el = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
      const pageWrapper = el ? el.closest('.page-wrapper') : null;
      if (!pageWrapper) {
        this._preActivationSelection = null;
        return;
      }
      const rect = range.getBoundingClientRect();
      const wrapRect = pageWrapper.getBoundingClientRect();
      const pageIndex = this._getPageIndexForWrapper(pageWrapper);
      if (pageIndex < 0 || rect.width <= 0 || rect.height <= 0) {
        this._preActivationSelection = null;
        return;
      }
      const zoom = window.currentZoom || this.currentZoom || 1;
      const style = window.getComputedStyle(pageWrapper);
      const padLeft = parseFloat(style.paddingLeft) || 0;
      const padTop = parseFloat(style.paddingTop) || 0;
      this._preActivationSelection = {
        text,
        pageIndex,
        pdfRect: [
          (rect.left - wrapRect.left - padLeft) / zoom,
          (rect.top - wrapRect.top - padTop) / zoom,
          (rect.right - wrapRect.left - padLeft) / zoom,
          (rect.bottom - wrapRect.top - padTop) / zoom
        ]
      };
    }

    _getPageIndexForWrapper(pageWrapper) {
      if (!pageWrapper || !window.engine || !Array.isArray(window.engine.pages)) return -1;
      const idxAttr = pageWrapper.dataset ? parseInt(pageWrapper.dataset.pageIndex, 10) : NaN;
      if (!isNaN(idxAttr) && idxAttr >= 0 && idxAttr < window.engine.pages.length) return idxAttr;
      const id = pageWrapper.id || '';
      return window.engine.pages.findIndex(p => p && (`wrapper_${p.id}` === id || p.pageElement === pageWrapper));
    }

    /**
     * Liquidates all in-memory editor states, caches, ranges, and DOM overlays
     */
    liquidateState() {
      this.cancelActiveEditor();
      this.pageSpansCache = {};
      this.lastActiveRange = null;
      this.lastActiveRangeTimestamp = 0;
      this._preActivationSelection = null;
      this.pendingUpdates = [];
      this.isActive = false;
      this._isCommitting = false;
      this._activeCommitPromise = null;
      this._isReflowing = false;
      this.hoveredLine = null;
      this.lastFocusedLine = null;
      const btn = document.getElementById('tool-edit-text');
      if (btn) btn.classList.remove('active');
      document.querySelectorAll('.page-wrapper.edit-text-mode').forEach(pw => pw.classList.remove('edit-text-mode'));
      document.querySelectorAll('.inline-text-overlay-layer').forEach(layer => {
        layer.innerHTML = '';
        layer.classList.remove('active');
        layer.style.setProperty('pointer-events', 'none', 'important');
      });
      this._evictAllEditorElements();
    }

    _evictAllEditorElements() {
      document.querySelectorAll(
        '.inline-text-drag-handle, .inline-text-mask-box, .inline-text-input-box, .inline-text-action-bar'
      ).forEach(el => {
        try {
          el.style.setProperty('pointer-events', 'none', 'important');
          el.remove();
        } catch (e) {}
      });
    }

    setupToolbarListeners() {
      const toolFontFam = document.getElementById('tool-font-family');
      const toolFontSize = document.getElementById('tool-font-size');
      const btnBold = document.getElementById('btn-bold');
      const btnItalic = document.getElementById('btn-italic');
      const btnUnderline = document.getElementById('btn-underline');
      const btnStrike = document.getElementById('btn-strikethrough');

      const applyStyleToActiveInput = (cssProp, cssValue, execCmd, execVal) => {
        if (!this.activeEditor || !this.activeEditor.inputEl) return;
        const inputEl = this.activeEditor.inputEl;
        inputEl.focus();
        const sel = window.getSelection ? window.getSelection() : null;
        const hasSubSel = sel && !sel.isCollapsed &&
          inputEl.contains(sel.anchorNode) && inputEl.contains(sel.focusNode);
        const fullText = (inputEl.innerText || inputEl.textContent || '').trim();
        const selText = sel ? sel.toString().trim() : '';
        const isPartial = hasSubSel && selText.length > 0 && selText.length < fullText.length;

        if (isPartial && execCmd) {
          try {
            document.execCommand(execCmd, false, execVal);
            if (execCmd === 'fontSize') {
              inputEl.querySelectorAll('font[size]').forEach(fontEl => {
                fontEl.style.fontSize = cssValue;
                fontEl.removeAttribute('size');
              });
            }
          } catch (e) {
            inputEl.style[cssProp] = cssValue;
          }
        } else {
          inputEl.style[cssProp] = cssValue;
          inputEl.querySelectorAll('*').forEach(child => {
            child.style[cssProp] = cssValue;
            if (cssProp === 'fontSize') child.removeAttribute('size');
          });
        }
        this._syncEditorDimensions();
      };

      this._applyStyleToActiveInput = applyStyleToActiveInput;

      // Keep focus & live selection inside active inline editor when
      [btnBold, btnItalic, btnUnderline, btnStrike].forEach(b => {
        if (!b) return;
        b.addEventListener('mousedown', (e) => {
          if (this.activeEditor && this.activeEditor.inputEl) {
            e.preventDefault();
          }
        });
      });

      document.querySelectorAll('.color-swatch').forEach(sw => {
        sw.addEventListener('mousedown', (e) => {
          if (this.activeEditor && this.activeEditor.inputEl) {
            e.preventDefault();
          }
        });
      });

      if (toolFontFam) {
        toolFontFam.addEventListener('change', (e) => {
          if (!this.activeEditor || !this.activeEditor.inputEl) return;
          e.stopImmediatePropagation();
          this.applyFormattingCommand('fontFamily', e.target.value);
        });
      }

      if (toolFontSize) {
        const handleSize = (e) => {
          if (!this.activeEditor || !this.activeEditor.inputEl) return;
          e.stopImmediatePropagation();
          this.applyFormattingCommand('fontSize', e.target.value);
        };
        toolFontSize.addEventListener('change', handleSize);
        toolFontSize.addEventListener('input', handleSize);
      }

      if (btnBold) {
        btnBold.addEventListener('click', (e) => {
          if (!this.activeEditor || !this.activeEditor.inputEl) return;
          e.preventDefault();
          e.stopImmediatePropagation();
          const cur = btnBold.classList.contains('active');
          this.applyFormattingCommand('bold', !cur);
        });
      }

      if (btnItalic) {
        btnItalic.addEventListener('click', (e) => {
          if (!this.activeEditor || !this.activeEditor.inputEl) return;
          e.preventDefault();
          e.stopImmediatePropagation();
          const cur = btnItalic.classList.contains('active');
          this.applyFormattingCommand('italic', !cur);
        });
      }

      if (btnUnderline) {
        btnUnderline.addEventListener('click', (e) => {
          if (!this.activeEditor || !this.activeEditor.inputEl) return;
          e.preventDefault();
          e.stopImmediatePropagation();
          const cur = btnUnderline.classList.contains('active');
          this.applyFormattingCommand('underline', !cur);
        });
      }

      if (btnStrike) {
        btnStrike.addEventListener('click', (e) => {
          if (!this.activeEditor || !this.activeEditor.inputEl) return;
          e.preventDefault();
          e.stopImmediatePropagation();
          const cur = btnStrike.classList.contains('active');
          this.applyFormattingCommand('strikethrough', !cur);
        });
      }

      document.querySelectorAll('.color-swatch, #tool-color').forEach(el => {
        if (el.id === 'tool-color') {
          const onColorPick = (e) => {
            if (!this.activeEditor || !this.activeEditor.inputEl) return;
            const color = e.target.value;
            if (color) {
              this.applyFormattingCommand('color', color);
              if (window.telemetryLogger) {
                window.telemetryLogger.log('INLINE_COLOR_APPLY', 'inline-text-editor', `Applied inline text color ${color}`, 'INFO', {}, 'inline-text-editor');
              }
            }
          };
          el.addEventListener('input', onColorPick);
          el.addEventListener('change', onColorPick);
        } else {
          el.addEventListener('click', (e) => {
            if (!this.activeEditor || !this.activeEditor.inputEl) return;
            const color = el.dataset.color || el.value;
            if (color) {
              e.stopImmediatePropagation();
              this.applyFormattingCommand('color', color);
              if (window.telemetryLogger) {
                window.telemetryLogger.log('INLINE_COLOR_APPLY', 'inline-text-editor', `Applied swatch color ${color}`, 'INFO', {}, 'inline-text-editor');
              }
            }
          });
        }
      });
    }

    _cssColorToHex(colStr, fallback = '#000000') {
      const s = String(colStr || '').trim();
      if (!s) return fallback;
      if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toLowerCase();
      if (/^#[0-9a-fA-F]{3}$/.test(s)) {
        return ('#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3]).toLowerCase();
      }
      const m = s.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
      if (m) {
        const toH = (n) => Math.max(0, Math.min(255, parseInt(n, 10) || 0)).toString(16).padStart(2, '0');
        return `#${toH(m[1])}${toH(m[2])}${toH(m[3])}`;
      }
      return fallback;
    }

    _buildRichRunFromSpan(sp, textOverride = null) {
      const isBold = Boolean(sp && (sp.isBold || (sp.fontWeight && sp.fontWeight >= 600)));
      const isItalic = Boolean(sp && (sp.isItalic || sp.fontStyle === 'italic'));
      const dec = String((sp && sp.textDecoration) || '');
      return {
        text: textOverride !== null ? String(textOverride) : String((sp && sp.text) || ''),
        fontFamily: (sp && (sp._userFont || sp.font)) || 'Helvetica',
        fontSize: this.sanitizeMetric(sp && sp.size, 12),
        color: this._cssColorToHex(sp && sp.color, '#000000'),
        isBold,
        isItalic,
        underline: dec.includes('underline'),
        strikethrough: dec.includes('line-through')
      };
    }

    _hasMultiStyleRuns(runs) {
      if (!Array.isArray(runs) || runs.length < 2) return false;
      const nonEmpty = runs.filter((r) => r && r.text && r.text !== '\n');
      if (nonEmpty.length < 2) return false;
      const f = nonEmpty[0];
      return nonEmpty.some((r) => (
        String(r.color || '').toLowerCase() !== String(f.color || '').toLowerCase() ||
        Boolean(r.isBold) !== Boolean(f.isBold) ||
        Boolean(r.isItalic) !== Boolean(f.isItalic) ||
        Boolean(r.underline) !== Boolean(f.underline) ||
        Boolean(r.strikethrough) !== Boolean(f.strikethrough) ||
        Math.abs((r.fontSize || 12) - (f.fontSize || 12)) > 0.35 ||
        String(r.fontFamily || '').toLowerCase() !== String(f.fontFamily || '').toLowerCase()
      ));
    }

    _renderRichRunsIntoEditor(inputEl, richRuns, zoom) {
      inputEl.textContent = '';
      const z = zoom || this.currentZoom || window.currentZoom || 1;
      for (const run of richRuns) {
        if (!run || !run.text) continue;
        if (run.text === '\n') {
          inputEl.appendChild(document.createTextNode('\n'));
          continue;
        }
        const spEl = document.createElement('span');
        spEl.dataset.iteRichRun = '1';
        spEl.dataset.iteColor = this._cssColorToHex(run.color, '#000000');
        spEl.dataset.iteFontFamily = run.fontFamily || 'Helvetica';
        spEl.dataset.iteFontSizePt = String(this.sanitizeMetric(run.fontSize, 12));
        spEl.dataset.iteBold = run.isBold ? '1' : '0';
        spEl.dataset.iteItalic = run.isItalic ? '1' : '0';
        spEl.dataset.iteUnderline = run.underline ? '1' : '0';
        spEl.dataset.iteStrike = run.strikethrough ? '1' : '0';
        spEl.style.color = spEl.dataset.iteColor;
        spEl.style.fontWeight = run.isBold ? '700' : '400';
        spEl.style.fontStyle = run.isItalic ? 'italic' : 'normal';
        const pxSz = Math.max(6, Math.round(this.sanitizeMetric(run.fontSize, 12) * z * 100) / 100);
        spEl.style.fontSize = `${pxSz}px`;
        spEl.style.fontFamily = this.getFontCSS({ font: run.fontFamily, isBold: run.isBold, isItalic: run.isItalic });
        const decs = [];
        if (run.underline) decs.push('underline');
        if (run.strikethrough) decs.push('line-through');
        if (decs.length) spEl.style.textDecoration = decs.join(' ');
        spEl.textContent = run.text;
        inputEl.appendChild(spEl);
      }
    }

    _deriveElementStyle(el, inherited, sanitizeFamForStyle, z) {
      const next = { ...inherited };
      const tag = (el.tagName || '').toUpperCase();
      if (tag === 'B' || tag === 'STRONG') next.isBold = true;
      if (tag === 'I' || tag === 'EM') next.isItalic = true;
      if (tag === 'U') next.underline = true;
      if (tag === 'S' || tag === 'STRIKE' || tag === 'DEL') next.strikethrough = true;

      const ds = el.dataset || {};
      const st = el.style || {};
      if (ds.iteColor) next.color = this._cssColorToHex(ds.iteColor, next.color);
      else if (st.color) next.color = this._cssColorToHex(st.color, next.color);
      else if (tag === 'FONT' && el.getAttribute('color')) next.color = this._cssColorToHex(el.getAttribute('color'), next.color);

      if (ds.iteBold !== undefined) next.isBold = ds.iteBold === '1';
      else if (st.fontWeight) next.isBold = st.fontWeight === 'bold' || Number.parseInt(st.fontWeight, 10) >= 600;

      if (ds.iteItalic !== undefined) next.isItalic = ds.iteItalic === '1';
      else if (st.fontStyle) next.isItalic = st.fontStyle === 'italic' || st.fontStyle === 'oblique';

      if (ds.iteUnderline !== undefined) next.underline = ds.iteUnderline === '1';
      if (ds.iteStrike !== undefined) next.strikethrough = ds.iteStrike === '1';
      if (st.textDecoration) {
        if (st.textDecoration.includes('underline')) next.underline = true;
        if (st.textDecoration.includes('line-through')) next.strikethrough = true;
      }

      if (ds.iteFontSizePt) next.fontSize = this.sanitizeMetric(Number.parseFloat(ds.iteFontSizePt), next.fontSize);
      else if (st.fontSize && st.fontSize.endsWith('px')) {
        const px = Number.parseFloat(st.fontSize);
        if (px > 0 && z > 0) next.fontSize = Math.round((px / z) * 100) / 100;
      }

      if (ds.iteFontFamily) next.fontFamily = sanitizeFamForStyle(ds.iteFontFamily, next.isBold);
      else if (st.fontFamily) {
        const firstFam = String(st.fontFamily).split(',')[0].replace(/['"]/g, '').trim();
        if (firstFam) next.fontFamily = sanitizeFamForStyle(firstFam, next.isBold);
      }
      return next;
    }

    _extractRichRunsFromEditorEl(inputEl, fallbackStyle, sanitizeFamForStyle, zoom) {
      const z = zoom || this.currentZoom || window.currentZoom || 1;
      const out = [];
      const baseStyle = {
        fontFamily: sanitizeFamForStyle(fallbackStyle.fontFamily, Boolean(fallbackStyle.isBold)),
        fontSize: this.sanitizeMetric(fallbackStyle.fontSize, 12),
        color: this._cssColorToHex(fallbackStyle.color, '#000000'),
        isBold: Boolean(fallbackStyle.isBold),
        isItalic: Boolean(fallbackStyle.isItalic),
        underline: Boolean(fallbackStyle.underline),
        strikethrough: Boolean(fallbackStyle.strikethrough)
      };

      const pushText = (rawTxt, st) => {
        const clean = String(rawTxt || '').replace(/\r/g, '').replace(/\u00a0/g, ' ').replace(/\u200b/g, '');
        if (!clean) return;
        out.push({
          text: clean,
          fontFamily: sanitizeFamForStyle(st.fontFamily, st.isBold),
          fontSize: st.fontSize,
          color: st.color,
          isBold: Boolean(st.isBold),
          isItalic: Boolean(st.isItalic),
          underline: Boolean(st.underline),
          strikethrough: Boolean(st.strikethrough),
          letterSpacing: 0,
          wordSpacing: 0
        });
      };

      const walk = (node, curStyle) => {
        if (!node) return;
        if (node.nodeType === Node.TEXT_NODE) {
          pushText(node.textContent, curStyle);
          return;
        }
        if (node.nodeType !== Node.ELEMENT_NODE) return;
        const tag = (node.tagName || '').toUpperCase();
        if (tag === 'BR') {
          pushText('\n', curStyle);
          return;
        }
        const isBlockTag = (tag === 'DIV' || tag === 'P') && node !== inputEl;
        if (isBlockTag && out.length > 0 && !String(out[out.length - 1].text || '').endsWith('\n')) {
          pushText('\n', curStyle);
        }
        const nextStyle = node === inputEl ? curStyle : this._deriveElementStyle(node, curStyle, sanitizeFamForStyle, z);
        const children = Array.from(node.childNodes || []);
        for (let ci = 0; ci < children.length; ci++) {
          const child = children[ci];
          const isTrailingSentinelBr = isBlockTag && ci === children.length - 1 && child.nodeType === Node.ELEMENT_NODE && child.tagName === 'BR' && children.length > 1;
          if (!isTrailingSentinelBr) walk(child, nextStyle);
        }
      };

      walk(inputEl, baseStyle);
      return out;
    }

    _getCleanEditorText(inputEl) {
      if (!inputEl) return '';
      return (inputEl.innerText || inputEl.textContent || '')
        .replace(/\r/g, '')
        .replace(/\u00a0/g, ' ')
        .replace(/\u200b/g, '');
    }

    _measureSelectionOffsetsInEl(inputEl, range) {
      if (!inputEl || !range) return null;
      try {
        const preStart = document.createRange();
        preStart.selectNodeContents(inputEl);
        preStart.setEnd(range.startContainer, range.startOffset);
        const preEnd = document.createRange();
        preEnd.selectNodeContents(inputEl);
        preEnd.setEnd(range.endContainer, range.endOffset);
        const norm = (s) => String(s || '').replace(/\r/g, '').replace(/\u00a0/g, ' ').replace(/\u200b/g, '');
        const start = norm(preStart.toString()).length;
        const end = norm(preEnd.toString()).length;
        const total = norm(inputEl.textContent || '').length;
        return {
          start: Math.max(0, Math.min(start, total)),
          end: Math.max(0, Math.min(end, total)),
          total
        };
      } catch (_) {
        return null;
      }
    }

    _getActiveEditorSelectionOffsets(inputEl) {
      if (!inputEl) return { start: 0, end: 0, total: 0 };
      const total = String(inputEl.textContent || '').replace(/\r/g, '').replace(/\u00a0/g, ' ').replace(/\u200b/g, '').length;
      const sel = window.getSelection ? window.getSelection() : null;
      if (sel && sel.rangeCount > 0) {
        const rng = sel.getRangeAt(0);
        const anc = rng.commonAncestorContainer;
        const ancEl = anc && anc.nodeType === Node.ELEMENT_NODE ? anc : (anc && anc.parentElement);
        if (ancEl && inputEl.contains(ancEl)) {
          const live = this._measureSelectionOffsetsInEl(inputEl, rng);
          if (live) {
            if (this.activeEditor) this.activeEditor._savedSelectionOffsets = live;
            return live;
          }
        }
      }
      const saved = this.activeEditor && this.activeEditor._savedSelectionOffsets;
      if (saved) {
        return {
          start: Math.max(0, Math.min(saved.start, total)),
          end: Math.max(0, Math.min(saved.end, total)),
          total
        };
      }
      return { start: 0, end: total, total };
    }

    _mapVisibleCharIndices(raw) {
      const mapIdx = [];
      for (let i = 0; i < raw.length; i++) {
        if (raw[i] !== '\u200b') mapIdx.push(i);
      }
      return mapIdx;
    }

    _restoreEditorSelectionOffsets(inputEl, start, end) {
      if (!inputEl) return;
      try {
        const walker = document.createTreeWalker(inputEl, NodeFilter.SHOW_TEXT, null);
        let acc = 0;
        let startNode = null, startOff = 0, endNode = null, endOff = 0;
        let node = walker.nextNode();
        while (node) {
          const raw = node.nodeValue || '';
          const mapIdx = this._mapVisibleCharIndices(raw);
          const visLen = mapIdx.length;
          if (startNode === null && start <= acc + visLen) {
            const rel = start - acc;
            startNode = node;
            startOff = rel < visLen ? mapIdx[rel] : raw.length;
          }
          if (endNode === null && end <= acc + visLen) {
            const rel = end - acc;
            endNode = node;
            endOff = rel < visLen ? mapIdx[rel] : raw.length;
            break;
          }
          acc += visLen;
          node = walker.nextNode();
        }
        if (!startNode || !endNode) return;
        const rng = document.createRange();
        rng.setStart(startNode, startOff);
        rng.setEnd(endNode, endOff);
        const sel = window.getSelection();
        if (sel) {
          sel.removeAllRanges();
          sel.addRange(rng);
        }
        if (this.activeEditor) {
          this.activeEditor._savedSelectionOffsets = { start, end, total: acc };
        }
      } catch (_) {}
    }

    _syncToolbarToCaretRun(offs) {
      if (!this.activeEditor || !this.activeEditor.inputEl || !offs) return;
      const runs = this._extractRichRunsFromEditorEl(
        this.activeEditor.inputEl,
        this.activeEditor.editStyle,
        (f) => String(f || 'Helvetica').trim() || 'Helvetica',
        this.activeEditor.zoom
      );
      if (!runs.length) return;
      const probePos = offs.end > offs.start ? offs.start : Math.max(0, offs.start - 1);
      let acc = 0;
      let targetRun = runs[runs.length - 1];
      for (const r of runs) {
        const len = (r.text || '').length;
        if (probePos < acc + len) {
          targetRun = r;
          break;
        }
        acc += len;
      }
      if (targetRun) {
        this._syncToolbarToStyle(targetRun);
      }
    }

    _mutateRunStyle(run, cmd, val) {
      const next = { ...run };
      if (cmd === 'fontSize') {
        const ptSize = parseFloat(val);
        if (ptSize && !isNaN(ptSize) && ptSize >= 4) next.fontSize = ptSize;
      } else if (cmd === 'fontFamily') {
        next.fontFamily = String(val || 'Helvetica').split(',')[0].replace(/['"]/g, '').trim() || 'Helvetica';
      } else if (cmd === 'color' || cmd === 'fill') {
        next.color = this._cssColorToHex(val, next.color || '#000000');
      } else if (cmd === 'bold' || cmd === 'fontWeight') {
        next.isBold = (val === 'bold' || val === true || Number(val) >= 600);
      } else if (cmd === 'italic' || cmd === 'fontStyle') {
        next.isItalic = (val === 'italic' || val === true);
      } else if (cmd === 'underline') {
        next.underline = (val === 'underline' || val === true);
      } else if (cmd === 'strikethrough' || cmd === 'linethrough') {
        next.strikethrough = (val === 'line-through' || val === 'strikethrough' || val === true);
      }
      return next;
    }

    _mergeAdjacentRichRuns(runs) {
      const out = [];
      for (const r of runs) {
        if (!r || !r.text) continue;
        const prev = out[out.length - 1];
        const same = prev && prev.text !== '\n' && r.text !== '\n' &&
          !r.text.includes('\u200b') && !prev.text.includes('\u200b') &&
          String(prev.color || '').toLowerCase() === String(r.color || '').toLowerCase() &&
          String(prev.fontFamily || '').toLowerCase() === String(r.fontFamily || '').toLowerCase() &&
          Math.abs((prev.fontSize || 12) - (r.fontSize || 12)) < 0.05 &&
          Boolean(prev.isBold) === Boolean(r.isBold) &&
          Boolean(prev.isItalic) === Boolean(r.isItalic) &&
          Boolean(prev.underline) === Boolean(r.underline) &&
          Boolean(prev.strikethrough) === Boolean(r.strikethrough);
        if (same) {
          prev.text += r.text;
        } else {
          out.push({ ...r });
        }
      }
      return out;
    }

    _splitSingleRunForRange(run, rStart, selStart, selEnd, cmd, val, result) {
      const txt = String(run.text || '');
      const rEnd = rStart + txt.length;
      if (rEnd <= selStart || rStart >= selEnd) {
        result.push({ ...run });
        return;
      }
      const lo = Math.max(0, selStart - rStart);
      const hi = Math.min(txt.length, selEnd - rStart);
      if (lo > 0) result.push({ ...run, text: txt.slice(0, lo) });
      if (hi > lo) result.push(this._mutateRunStyle({ ...run, text: txt.slice(lo, hi) }, cmd, val));
      if (hi < txt.length) result.push({ ...run, text: txt.slice(hi) });
    }

    _splitRunsAtOffsets(runs, selStart, selEnd, cmd, val) {
      const result = [];
      let cursor = 0;
      const isCollapsed = (selStart === selEnd);
      let caretInserted = false;

      for (const run of runs) {
        const txt = String(run.text || '');
        const rStart = cursor;
        const rEnd = cursor + txt.length;
        if (isCollapsed && !caretInserted && selStart >= rStart && selStart <= rEnd) {
          const cut = selStart - rStart;
          if (cut > 0) result.push({ ...run, text: txt.slice(0, cut) });
          result.push({ ...this._mutateRunStyle(run, cmd, val), text: '\u200b', _isCaretMarker: true });
          if (cut < txt.length) result.push({ ...run, text: txt.slice(cut) });
          caretInserted = true;
        } else if (isCollapsed) {
          result.push({ ...run });
        } else {
          this._splitSingleRunForRange(run, rStart, selStart, selEnd, cmd, val, result);
        }
        cursor = rEnd;
      }

      if (isCollapsed && !caretInserted) {
        const seed = runs[runs.length - 1] || this.activeEditor.editStyle;
        result.push({ ...this._mutateRunStyle(seed, cmd, val), text: '\u200b', _isCaretMarker: true });
      }
      return this._mergeAdjacentRichRuns(result);
    }

    _updateTextDecorationOnInput() {
      if (!this.activeEditor || !this.activeEditor.inputEl) return;
      const st = this.activeEditor.editStyle;
      const tokens = [];
      if (st.underline) tokens.push('underline');
      if (st.strikethrough) tokens.push('line-through');
      const dec = tokens.length ? tokens.join(' ') : 'none';
      this.activeEditor.inputEl.style.textDecoration = dec;
      this.activeEditor.inputEl.querySelectorAll('*').forEach(ch => {
        ch.style.textDecoration = dec;
        if (ch.dataset && ch.dataset.iteRichRun) {
          ch.dataset.iteUnderline = st.underline ? '1' : '0';
          ch.dataset.iteStrike = st.strikethrough ? '1' : '0';
        }
      });
    }

    applyFormattingCommand(cmd, val) {
      if (!this.activeEditor || !this.activeEditor.inputEl) return;
      const inputEl = this.activeEditor.inputEl;
      const st = this.activeEditor.editStyle;
      const zoom = this.activeEditor.zoom || window.currentZoom || 1;
      if (this.activeEditor.userStyleOverrides) {
        this.activeEditor.userStyleOverrides[cmd] = true;
      }

      // Normalize value upfront and validate fontSize
      let normVal = val;
      if (cmd === 'fontSize') {
        const ptSize = parseFloat(val);
        if (!ptSize || isNaN(ptSize) || ptSize < 4) return;
        normVal = ptSize;
      } else if (cmd === 'color' || cmd === 'fill') {
        normVal = this._cssColorToHex(val, val);
      }

      // Extract discrete runs from DOM preserving EVERY existing run's
      const identityFam = (f) => String(f || 'Helvetica').trim() || 'Helvetica';
      let currentRuns = this._extractRichRunsFromEditorEl(inputEl, st, identityFam, zoom);
      const offs = this._getActiveEditorSelectionOffsets(inputEl);
      const hasPartialSelection = (offs.end > offs.start) && (offs.start > 0 || offs.end < offs.total);
      const hasCollapsedCaret = (offs.start === offs.end) && offs.total > 0;

      if (currentRuns.length > 0 && (hasPartialSelection || hasCollapsedCaret)) {
        // Surgical span-level isolation: NEVER overwrite container style or
        const nextRuns = this._splitRunsAtOffsets(currentRuns, offs.start, offs.end, cmd, normVal);
        this.activeEditor.hasRichMultiStyle = true;
        this._renderRichRunsIntoEditor(inputEl, nextRuns, zoom);

        if (hasCollapsedCaret) {
          // Place caret directly inside the newly spawned styled span so newly
          const markerSpan = Array.from(inputEl.querySelectorAll('[data-ite-rich-run]'))
            .find((el) => (el.textContent || '').includes('\u200b'));
          if (markerSpan && markerSpan.firstChild) {
            try {
              inputEl.focus({ preventScroll: true });
              const rng = document.createRange();
              rng.setStart(markerSpan.firstChild, markerSpan.firstChild.nodeValue.length);
              rng.collapse(true);
              const sel = window.getSelection();
              if (sel) {
                sel.removeAllRanges();
                sel.addRange(rng);
              }
              this.activeEditor._savedSelectionOffsets = { start: offs.start, end: offs.start, total: offs.total };
            } catch (_) {}
          }
        } else {
          try { inputEl.focus({ preventScroll: true }); } catch (_) {}
          this._restoreEditorSelectionOffsets(inputEl, offs.start, offs.end);
        }

        // Reflect targeted property on toolbar controls without mutating base
        this._syncToolbarForSingleCmd(cmd, normVal);
        this._syncEditorDimensions();
        return;
      }

      // Full-box selection (all characters selected): update ONLY the
      if (currentRuns.length > 0) {
        const updatedRuns = this._mergeAdjacentRichRuns(currentRuns.map((r) => this._mutateRunStyle(r, cmd, normVal)));
        this.activeEditor.hasRichMultiStyle = this.activeEditor.hasRichMultiStyle || this._hasMultiStyleRuns(updatedRuns);
        this._renderRichRunsIntoEditor(inputEl, updatedRuns, zoom);
        try { inputEl.focus({ preventScroll: true }); } catch (_) {}
        this._restoreEditorSelectionOffsets(inputEl, 0, offs.total);
      }

      // Keep top-level editStyle in sync for full-box edits and empty boxes
      if (cmd === 'fontSize') {
        st.fontSize = normVal;
        inputEl.style.fontSize = `${Math.max(4, Math.round(normVal * zoom * 100) / 100)}px`;
      } else if (cmd === 'fontFamily') {
        st.fontFamily = String(normVal || 'Helvetica').split(',')[0].replace(/['"]/g, '').trim();
        st.fontCss = normVal;
        inputEl.style.fontFamily = normVal;
      } else if (cmd === 'color' || cmd === 'fill') {
        st.color = normVal;
        inputEl.style.color = normVal;
      } else if (cmd === 'bold' || cmd === 'fontWeight') {
        st.isBold = (normVal === 'bold' || normVal === true || Number(normVal) >= 600);
        inputEl.style.fontWeight = st.isBold ? '700' : '400';
      } else if (cmd === 'italic' || cmd === 'fontStyle') {
        st.isItalic = (normVal === 'italic' || normVal === true);
        inputEl.style.fontStyle = st.isItalic ? 'italic' : 'normal';
      } else if (cmd === 'underline') {
        st.underline = (normVal === 'underline' || normVal === true);
      } else if (cmd === 'strikethrough' || cmd === 'linethrough') {
        st.strikethrough = (normVal === 'line-through' || normVal === 'strikethrough' || normVal === true);
      }
      this._syncToolbarForSingleCmd(cmd, normVal);
      this._syncEditorDimensions();
    }

    _syncToolbarForSingleCmd(cmd, normVal) {
      if (cmd === 'fontSize') {
        const el = document.getElementById('tool-font-size');
        if (el && document.activeElement !== el) el.value = String(Math.round(normVal));
      } else if (cmd === 'color' || cmd === 'fill') {
        const el = document.getElementById('tool-color');
        if (el && /^#[0-9a-fA-F]{6}$/.test(String(normVal || ''))) el.value = normVal;
      } else if (cmd === 'bold' || cmd === 'fontWeight') {
        const btn = document.getElementById('btn-bold');
        if (btn) btn.classList.toggle('active', normVal === 'bold' || normVal === true || Number(normVal) >= 600);
      } else if (cmd === 'italic' || cmd === 'fontStyle') {
        const btn = document.getElementById('btn-italic');
        if (btn) btn.classList.toggle('active', normVal === 'italic' || normVal === true);
      } else if (cmd === 'underline') {
        const btn = document.getElementById('btn-underline');
        if (btn) btn.classList.toggle('active', normVal === 'underline' || normVal === true);
      } else if (cmd === 'strikethrough' || cmd === 'linethrough') {
        const btn = document.getElementById('btn-strikethrough');
        if (btn) btn.classList.toggle('active', normVal === 'line-through' || normVal === 'strikethrough' || normVal === true);
      }
    }

    toggleActive() {
      this.setActive(!this.isActive);
    }

    setActive(active) {
      const wantActive = Boolean(active);
      ['tool-edit-text', 'btn-ww-edit-text', 'fpi-edit-text'].forEach((id) => {
        const el = document.getElementById(id);
        if (el) {
          el.classList.toggle('active', wantActive);
          el.setAttribute('aria-pressed', wantActive ? 'true' : 'false');
        }
      });

      if (wantActive && !this.isActive) {
        // Capture any pre-selected text from PDF.js textLayer before turning
        this.capturePreActivationSelection();
      }

      if (this.isActive === wantActive) {
        // Even if already inactive, ensure no orphan boxes remain
        if (!wantActive) {
          this.cancelActiveEditor();
          this._evictAllEditorElements();
        }
        return;
      }

      this.isActive = wantActive;

      // Deactivating Edit Text mode ALWAYS cancels any uncommitted editor &
      if (!this.isActive) {
        this.cancelActiveEditor();
        this._evictAllEditorElements();
        document.querySelectorAll('.page-wrapper.edit-text-mode').forEach(pw => {
          pw.classList.remove('edit-text-mode');
        });
        document.querySelectorAll('.inline-text-overlay-layer').forEach(layer => {
          layer.classList.remove('active');
          layer.style.setProperty('pointer-events', 'none', 'important');
          layer.querySelectorAll('.inline-text-block-box, .inline-text-line-box, .inline-text-span-box, .inline-text-run').forEach(box => {
            box.style.setProperty('pointer-events', 'none', 'important');
          });
        });
        this._preActivationSelection = null;
        if (typeof window.showToast === 'function') {
          window.showToast('Edit Text mode exited', 'info', 1800);
        }
        return;
      }

      // Activating Edit Text mode
      document.querySelectorAll('.page-wrapper').forEach(pw => {
        pw.classList.add('edit-text-mode');
      });
      document.querySelectorAll('.inline-text-overlay-layer').forEach(layer => {
        layer.classList.add('active');
        layer.style.setProperty('pointer-events', 'auto', 'important');
      });

      if (typeof window.showToast === 'function') {
        window.showToast('Edit Text active: Click text to edit (Enter = New line, Ctrl+Enter / ✓ Apply = Save, Shift+Enter = Push down, Esc = Cancel)', 'info', 3600);
      }

      this.refreshAllPageOverlays().then(() => {
        if (!this.isActive) return;
        // If the user already selected text before clicking "Edit Text", open
        if (this._preActivationSelection) {
          const pre = this._preActivationSelection;
          this._preActivationSelection = null;
          this._openFromPreSelection(pre);
        }
      });
    }

    _openFromPreSelection(pre) {
      if (!pre || !pre.text || !pre.text.trim()) return;
      const pageData = this.pageSpansCache[pre.pageIndex];
      const pageModel = window.engine && window.engine.pages ? window.engine.pages[pre.pageIndex] : null;
      const pageWrapper = pageModel ? (pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`)) : null;
      if (!pageData || !pageWrapper) return;

      const [rx0, ry0, rx1, ry1] = pre.pdfRect;
      const cx = (rx0 + rx1) / 2;
      const cy = (ry0 + ry1) / 2;
      const searchStr = pre.text.trim();

      // Find span whose bbox contains/overlaps the selection center and
      let bestSpan = null;
      let bestDist = Infinity;
      for (const sp of (pageData.spans || [])) {
        const [x0, y0, x1, y1] = sp.bbox || [0, 0, 0, 0];
        const overlapsY = cy >= y0 - 4 && cy <= y1 + 4;
        const overlapsX = rx1 >= x0 - 4 && rx0 <= x1 + 4;
        if (overlapsY && overlapsX && sp.text && sp.text.includes(searchStr)) {
          const dist = Math.hypot(((x0 + x1) / 2) - cx, ((y0 + y1) / 2) - cy);
          if (dist < bestDist) {
            bestDist = dist;
            bestSpan = sp;
          }
        }
      }

      if (bestSpan) {
        const idx = bestSpan.text.indexOf(searchStr);
        if (idx !== -1) {
          const zoom = window.currentZoom || this.currentZoom || 1;
          const subBbox = this._computeSubSpanBbox(bestSpan, idx, idx + searchStr.length, pre.pdfRect);
          this.openEditorForSubstring({
            span: bestSpan,
            charStart: idx,
            charEnd: idx + searchStr.length,
            selectedText: searchStr,
            subBbox,
            pageIndex: pre.pageIndex,
            pageWrapper,
            zoom
          });
        }
      }
    }

    async _parseJsonResponseSafe(res, opLabel = 'request') {
      const ct = (res && res.headers && res.headers.get('content-type')) ? res.headers.get('content-type').toLowerCase() : '';
      if (ct.includes('application/json')) {
        return await res.json();
      }
      const rawText = await res.text().catch(() => '');
      const status = res ? res.status : 0;
      const hint = status === 504 ? 'Server gateway timeout (504)'
        : status === 502 || status === 503 ? `Server temporarily busy (${status})`
        : status === 429 ? 'Rate limit reached (429) — please retry momentarily'
        : status === 413 ? 'PDF payload exceeded upload size limit (413)'
        : `Server returned non-JSON response (HTTP ${status || 'error'})`;
      throw new Error(`${hint} during ${opLabel}`);
    }

    _getVisiblePageIndices(bufferPages = 1) {
      if (!window.engine || !window.engine.pages) return [];
      const total = window.engine.pages.length;
      if (total <= 6) {
        return Array.from({ length: total }, (_, idx) => idx);
      }
      const vpEl = document.getElementById('viewport');
      const vpRect = vpEl ? vpEl.getBoundingClientRect() : { top: 0, bottom: window.innerHeight || 900 };
      const visible = new Set();
      for (let i = 0; i < total; i++) {
        const pm = window.engine.pages[i];
        const pw = pm && (pm.pageElement || document.getElementById(`wrapper_${pm.id}`));
        if (!pw) continue;
        const r = pw.getBoundingClientRect();
        if (r.bottom >= vpRect.top - 150 && r.top <= vpRect.bottom + 150) {
          for (let b = Math.max(0, i - bufferPages); b <= Math.min(total - 1, i + bufferPages); b++) {
            visible.add(b);
          }
        }
      }
      if (visible.size === 0) {
        const act = typeof window.activePageIndex === 'number' ? window.activePageIndex : 0;
        for (let b = Math.max(0, act - bufferPages); b <= Math.min(total - 1, act + bufferPages); b++) {
          visible.add(b);
        }
      }
      return Array.from(visible).sort((a, b) => a - b);
    }

    _bindLazyOverlayScroll() {
      if (this._lazyOverlayScrollBound) return;
      const vpEl = document.getElementById('viewport');
      if (!vpEl) return;
      this._lazyOverlayScrollBound = true;
      let scrollTimer = null;
      vpEl.addEventListener('scroll', () => {
        if (!this.isActive) return;
        if (scrollTimer) clearTimeout(scrollTimer);
        scrollTimer = setTimeout(() => {
          if (this.isActive) {
            this.refreshAllPageOverlays().catch(() => {});
          }
        }, 180);
      }, { passive: true });
    }

    async refreshAllPageOverlays() {
      if (!window.engine || !window.engine.pages) return;
      const zoom = window.currentZoom || 1;
      this.currentZoom = zoom;
      this._bindLazyOverlayScroll();
      // Viewport-lazy extraction: never flood the server with 171
      const targetIndices = this._getVisiblePageIndices(1);
      for (const i of targetIndices) {
        if (!this.isActive) return;
        const pageModel = window.engine.pages[i];
        if (pageModel && !pageModel.isBlank) {
          await this.renderPageOverlay(pageModel, i, zoom);
        }
      }
    }

    async fetchPageSpans(pageIndex, pageModel) {
      if (this.pageSpansCache[pageIndex]) {
        return this.pageSpansCache[pageIndex];
      }
      if (!pageModel || (!pageModel.sourcePdfBytes && !pageModel.serverDocId)) {
        return { spans: [], lines: [], blocks: [], fonts: [] };
      }
      if (!this._inFlightSpanFetches) this._inFlightSpanFetches = new Map();
      if (this._inFlightSpanFetches.has(pageIndex)) {
        return this._inFlightSpanFetches.get(pageIndex);
      }

      const fetchTask = (async () => {
        try {
          const password = (window.engine && window.engine.docSecurity && window.engine.docSecurity.currentPassword) || null;
          const apiUrl = (typeof window._getApiEndpoint === 'function')
            ? window._getApiEndpoint('/api/extract-page-text')
            : '/api/extract-page-text';

          // Zero-Base64 Delta Fast Path: send ~120-byte { docId, pageUid }
          const smm = window.StreamingMemoryManager;
          const useStreamingDocId = Boolean(smm && smm.isStreamingEnabled() && smm.activeServerDocId && pageModel.pageUid && !password);
          let reqPayload;
          if (useStreamingDocId) {
            reqPayload = {
              docId: smm.activeServerDocId,
              pageUid: pageModel.pageUid,
              pageIndex,
              password
            };
          } else {
            // Option A fallback: extract ~0.35MB 1-page slice instead of
            let uploadBuf = pageModel.sourcePdfBytes;
            let reqPageIdx = pageModel.originalPageIndex !== undefined ? pageModel.originalPageIndex : pageIndex;
            if (!password && window.engine && window.engine.pages && window.engine.pages.length > 1
                && typeof window.engine.extractSinglePageBytes === 'function') {
              const sliceBuf = await window.engine.extractSinglePageBytes(pageIndex);
              if (sliceBuf) {
                uploadBuf = sliceBuf;
                reqPageIdx = 0;
              }
            }
            reqPayload = {
              pdfBase64: this.arrayBufferToBase64(uploadBuf),
              pageIndex: reqPageIdx,
              password
            };
          }

          const fetchHeaders = { 'Content-Type': 'application/json' };
          if (window._sessionToken) fetchHeaders['X-Session-Token'] = window._sessionToken;
          let data = null;
          for (let attempt = 0; attempt < 2; attempt++) {
            const res = await fetch(apiUrl, {
              method: 'POST',
              headers: fetchHeaders,
              body: JSON.stringify(reqPayload)
            });
            if ((res.status === 429 || res.status === 503) && attempt === 0) {
              await new Promise(r => setTimeout(r, 900));
              continue;
            }
            data = await this._parseJsonResponseSafe(res, `extracting text spans on Page ${pageIndex + 1}`);
            break;
          }

          if (!data || !data.success) {
            console.warn('Failed to extract text spans for page', pageIndex, data && data.error);
            return { spans: [], lines: [], blocks: [], fonts: [] };
          }

          if (data.fonts) {
            await this.bindFonts(data.fonts);
          }

          const pageLayoutData = {
            spans: data.spans || [],
            lines: data.lines || [],
            blocks: data.blocks || data.paragraphs || [],
            fonts: data.fonts || [],
            containers: data.containers || { tables: [], boxes: [] }
          };

          if (window.useEditorStore && typeof window.useEditorStore.setBaselineLayout === 'function') {
            window.useEditorStore.setBaselineLayout(pageIndex, pageLayoutData);
          }

          this.pageSpansCache[pageIndex] = pageLayoutData;
          return pageLayoutData;
        } catch (err) {
          console.error('Error fetching page text spans:', err);
          if (typeof window.logServerAction === 'function') {
            window.logServerAction('TEXT_SPAN_EXTRACT_ERROR', `Page ${pageIndex + 1}: ${err.message}`, 'ERROR');
          }
          return { spans: [], lines: [], blocks: [], fonts: [] };
        } finally {
          this._inFlightSpanFetches.delete(pageIndex);
        }
      })();

      this._inFlightSpanFetches.set(pageIndex, fetchTask);
      return fetchTask;
    }

    sanitizeMetric(val, fallback = 0) {
      if (typeof val !== 'number' || isNaN(val) || !isFinite(val)) return fallback;
      return val;
    }

    isValidWebFont(dataUri) {
      if (!dataUri || typeof dataUri !== 'string') return false;
      const commaIdx = dataUri.indexOf(',');
      if (commaIdx === -1) return false;
      try {
        const b64Header = dataUri.slice(commaIdx + 1, commaIdx + 2500);
        const binStr = atob(b64Header);
        if (binStr.length < 12) return false;
        const sig = binStr.slice(0, 4);
        if (sig === '\x00\x01\x00\x00' || sig === 'true' || sig === 'OTTO') {
          const numTables = (binStr.charCodeAt(4) << 8) | binStr.charCodeAt(5);
          if (binStr.length < 12 + numTables * 16) return false;
          let hasOS2 = false, hasCmap = false, hasHead = false;
          for (let i = 0; i < numTables; i++) {
            const off = 12 + i * 16;
            const tag = binStr.slice(off, off + 4);
            if (tag === 'OS/2') hasOS2 = true;
            else if (tag === 'cmap') hasCmap = true;
            else if (tag === 'head') hasHead = true;
          }
          return hasOS2 && hasCmap && hasHead;
        }
        if (sig === 'wOFF') {
          const numTables = (binStr.charCodeAt(12) << 8) | binStr.charCodeAt(13);
          if (binStr.length < 44 + numTables * 20) return false;
          for (let i = 0; i < numTables; i++) {
            if (binStr.slice(44 + i * 20, 48 + i * 20) === 'OS/2') return true;
          }
          return false;
        }
        return sig === 'wOF2';
      } catch (e) {
        return false;
      }
    }

    async bindFonts(fonts) {
      if (!fonts || typeof fonts !== 'object') return;
      const list = Array.isArray(fonts) ? fonts : Object.values(fonts);
      for (const fontInfo of list) {
        if (!fontInfo || !fontInfo.dataUri || !this.isValidWebFont(fontInfo.dataUri)) continue;
        const rawFamily = fontInfo.cleanFontFamily || fontInfo.cleanName ||
          (fontInfo.fontName ? fontInfo.fontName.replace(/^.*?[+#]/, '') : 'font');
        const cleanFamily = rawFamily.replace(/[^a-zA-Z0-9_-]/g, '');
        if (!cleanFamily) continue;
        const fontFaceFamily = `pdf-font-${cleanFamily}`;
        if (this.loadedFontFaces.has(fontFaceFamily)) continue;
        try {
          if (window.FontFace) {
            const fontFace = new FontFace(fontFaceFamily, `url("${fontInfo.dataUri}")`);
            await fontFace.load();
            document.fonts.add(fontFace);
            this.loadedFontFaces.add(fontFaceFamily);
          }
        } catch (e) {
          // Safe fallback to system fonts
        }
      }
    }

    getFontCSS(span) {
      if (!span) return 'Helvetica, Arial, sans-serif';
      const rawFont = span._userFont || span.font || 'Helvetica';
      const cleanName = String(rawFont).split('+').pop().replace(/[-_](Regular|Bold|Italic|Oblique|BoldItalic|MT|PS).*$/i, '').trim();
      const safeClean = cleanName.replace(/[^a-zA-Z0-9_-]/g, '');
      const pdfFace = `pdf-font-${safeClean}`;
      const fallback = span.fallbackFamily ||
        (span.isMono ? "'Courier New', Courier, monospace" :
          span.isSerif ? "'Times New Roman', Times, Georgia, serif" :
            "'Helvetica Neue', Helvetica, Arial, sans-serif");
      if (safeClean && this.loadedFontFaces.has(pdfFace)) {
        return `"${pdfFace}", "${cleanName}", ${fallback}`;
      }
      if (cleanName && !/^[A-Za-z]{1,2}\d+$/.test(cleanName)) {
        return `"${cleanName}", ${fallback}`;
      }
      return fallback;
    }

    /**
     * Renders selectable line/run hitboxes over a page.
     * Supports:
     *  - Drag-selecting ANY exact word, substring, or multi-word span
     *  - Double-clicking ANY single word
     *  - Single-clicking a word to edit strictly that word
     */
    async renderPageOverlay(pageModel, pageIndex, zoom) {
      const pageWrapper = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);
      if (!pageWrapper) return;
      this.currentZoom = zoom;

      let overlay = pageWrapper.querySelector('.inline-text-overlay-layer');
      if (!overlay) {
        overlay = document.createElement('div');
        overlay.className = 'inline-text-overlay-layer';
        pageWrapper.appendChild(overlay);
      }

      overlay.classList.toggle('active', this.isActive);
      overlay.style.setProperty('pointer-events', this.isActive ? 'auto' : 'none', 'important');

      if (pageModel.isBlank) {
        overlay.innerHTML = '';
        return;
      }

      let pageData = null;
      if (this.pageSpansCache && this.pageSpansCache[pageIndex] && window.useEditorStore && typeof window.useEditorStore.getResolvedPageSpans === 'function') {
        const fromStore = window.useEditorStore.getResolvedPageSpans(pageIndex);
        if (fromStore && fromStore.spans && fromStore.spans.length > 0) {
          pageData = fromStore;
        }
      }
      if (!pageData) {
        if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
          window.useEditorStore.clearPageBaselineAndMutations(pageIndex);
        }
        pageData = await this.fetchPageSpans(pageIndex, pageModel);
      }

      const spans = pageData.spans || [];
      const lines = pageData.lines || [];

      overlay.innerHTML = '';
      overlay.dataset.pageIndex = String(pageIndex);

      const style = window.getComputedStyle(pageWrapper);
      const padLeft = parseFloat(style.paddingLeft) || 0;
      const padTop = parseFloat(style.paddingTop) || 0;

      // Render every span at its exact PDF bbox so multi-column layouts
      const renderSpanList = (spans && spans.length > 0) ? spans : lines.flatMap(l => l.spans || []);
      for (const span of renderSpanList) {
        if (!span || !span.text || !String(span.text).trim()) continue;
        const sBbox = span.bbox || [0, 0, 100, 16];
        const sb0 = this.sanitizeMetric(sBbox[0], 0);
        const sb1 = this.sanitizeMetric(sBbox[1], 0);
        const sb2 = this.sanitizeMetric(sBbox[2], sb0 + 40);
        const sb3 = this.sanitizeMetric(sBbox[3], sb1 + 14);
        const boxW = Math.max(6, Math.round((sb2 - sb0) * zoom));
        const boxH = Math.max(8, Math.round((sb3 - sb1) * zoom));

        const lineBox = document.createElement('div');
        lineBox.className = 'inline-text-line-box';
        lineBox._lineData = { bbox: [sb0, sb1, sb2, sb3] };
        lineBox.dataset.spanId = span.structuralPathId || span.spanId || '';
        lineBox.dataset.pageIndex = String(pageIndex);
        lineBox.style.left = `${Math.round(sb0 * zoom) + padLeft}px`;
        lineBox.style.top = `${Math.round(sb1 * zoom) + padTop}px`;
        lineBox.style.width = `${boxW}px`;
        lineBox.style.height = `${boxH}px`;
        lineBox.style.lineHeight = `${boxH}px`;
        lineBox.style.overflow = 'visible';

        const runSpan = document.createElement('span');
        runSpan.className = 'inline-text-run';
        runSpan.dataset.spanId = span.structuralPathId || span.spanId || '';
        runSpan.dataset.pageIndex = String(pageIndex);
        runSpan._spanData = span;
        runSpan.textContent = span.text || '';
        runSpan.style.fontFamily = this.getFontCSS(span);
        const spanSizePt = this.sanitizeMetric(span.size, 12);
        runSpan.style.fontSize = `${(spanSizePt * zoom).toFixed(2)}px`;
        runSpan.style.fontWeight = span.fontWeight ? String(span.fontWeight) : (span.isBold ? '700' : '400');
        runSpan.style.fontStyle = span.fontStyle || (span.isItalic ? 'italic' : 'normal');
        const spanLs = this.sanitizeMetric(span.letterSpacing, 0);
        const spanWs = this.sanitizeMetric(span.wordSpacing, 0);
        if (spanLs) runSpan.style.letterSpacing = `${(spanLs * zoom).toFixed(3)}px`;
        if (spanWs) runSpan.style.wordSpacing = `${(spanWs * zoom).toFixed(3)}px`;

        lineBox.appendChild(runSpan);
        lineBox.addEventListener('mouseenter', () => {
          if (!this.isActive) return;
          lineBox.classList.add('flow-hover-target');
          this._lastHoverSpan = span;
          this.hoveredLine = {
            pageIndex,
            span,
            lineBbox: [sb0, sb1, sb2, sb3]
          };
        });
        lineBox.addEventListener('mouseleave', () => {
          lineBox.classList.remove('flow-hover-target');
          if (this.hoveredLine && this.hoveredLine.span === span) {
            this.hoveredLine = null;
          }
        });
        overlay.appendChild(lineBox);
      }

      // Bind overlay-level selection interaction ONCE per overlay element
      if (!overlay._selectionBound) {
        overlay._selectionBound = true;
        this._bindOverlaySelectionEvents(overlay, pageWrapper);
      }
    }

    _isRectNearPointerDrag(rect, downPos, upX, upY, tolerancePx = 42) {
      if (!rect || (rect.width === 0 && rect.height === 0)) return false;
      const minX = (downPos ? Math.min(downPos.x, upX) : upX) - tolerancePx;
      const maxX = (downPos ? Math.max(downPos.x, upX) : upX) + tolerancePx;
      const minY = (downPos ? Math.min(downPos.y, upY) : upY) - tolerancePx;
      const maxY = (downPos ? Math.max(downPos.y, upY) : upY) + tolerancePx;
      return !(rect.right < minX || rect.left > maxX || rect.bottom < minY || rect.top > maxY);
    }

    _getSpanFence(span) {
      if (!span) return { id: 'body', type: 'body', rect: null };
      const cType = span.containerType || (span.isOcrHidden ? 'ocr' : 'body');
      const cId = span.containerId || cType;
      const cRect = Array.isArray(span.containerRect) && span.containerRect.length === 4 ? span.containerRect : null;
      return { id: cId, type: cType, rect: cRect };
    }

    _isStrictFenceType(type) {
      return type === 'card' || type === 'table_cell' || type === 'header' || type === 'footer';
    }

    _filterRunsToAnchorFence(runs, anchorSpan) {
      if (!runs || !runs.length || !anchorSpan) return runs || [];
      const fence = this._getSpanFence(anchorSpan);
      if (this._isStrictFenceType(fence.type)) {
        const strict = runs.filter((r) => {
          const rf = this._getSpanFence(r._spanData);
          return rf.id === fence.id;
        });
        if (strict.length > 0) return strict;
      } else if (fence.type === 'body' || fence.type === 'ocr') {
        // Prevent body drags from accidentally scooping up isolated
        const bodyOnly = runs.filter((r) => {
          const rt = this._getSpanFence(r._spanData).type;
          return rt !== 'header' && rt !== 'footer';
        });
        if (bodyOnly.length > 0) return bodyOnly;
      }
      return runs;
    }

    _expandActiveEditorScope(scopeKind) {
      const ed = this.activeEditor;
      if (!ed || !ed.span || ed.span._isFabricText) return false;
      const pageIndex = ed.pageIndex;
      const pageWrapper = ed.pageWrapper;
      const overlay = pageWrapper ? pageWrapper.querySelector('.inline-text-overlay-layer') : null;
      if (!overlay) return false;
      const anchorSpan = ed.span;
      const anchorBbox = anchorSpan.originalBbox || anchorSpan.bbox;
      if (!anchorBbox) return false;

      const allRuns = Array.from(overlay.querySelectorAll('.inline-text-run'))
        .filter((r) => r._spanData && r._spanData.bbox);
      const fencedRuns = this._filterRunsToAnchorFence(allRuns, anchorSpan);
      if (!fencedRuns.length) return false;

      // Find run closest to active editor's anchor
      const aCx = 0.5 * (anchorBbox[0] + anchorBbox[2]);
      const aCy = 0.5 * (anchorBbox[1] + anchorBbox[3]);
      let anchorRun = fencedRuns[0];
      let bestD = Infinity;
      for (const r of fencedRuns) {
        const b = r._spanData.bbox;
        const d = Math.hypot(0.5 * (b[0] + b[2]) - aCx, 0.5 * (b[1] + b[3]) - aCy);
        if (d < bestD) { bestD = d; anchorRun = r; }
      }

      this.cancelActiveEditor();
      if (scopeKind === 'line') {
        const fs = anchorSpan.size || 12;
        const tol = Math.max(7, fs * 0.65);
        const lineRuns = fencedRuns
          .filter((r) => Math.abs(0.5 * (r._spanData.bbox[1] + r._spanData.bbox[3]) - aCy) <= tol)
          .sort((a, b) => a._spanData.bbox[0] - b._spanData.bbox[0]);
        // Keep contiguous column segment around anchorRun
        const idxA = lineRuns.indexOf(anchorRun);
        if (idxA !== -1) {
          const maxGutter = Math.max(38, fs * 3.5);
          let lo = idxA, hi = idxA;
          while (lo > 0 && (lineRuns[lo]._spanData.bbox[0] - lineRuns[lo - 1]._spanData.bbox[2]) <= maxGutter) lo--;
          while (hi < lineRuns.length - 1 && (lineRuns[hi + 1]._spanData.bbox[0] - lineRuns[hi]._spanData.bbox[2]) <= maxGutter) hi++;
          return this._openMultiLineBlockFromRuns(lineRuns.slice(lo, hi + 1), pageIndex, pageWrapper);
        }
        return this._openMultiLineBlockFromRuns(lineRuns, pageIndex, pageWrapper);
      }
      if (scopeKind === 'box') {
        return this._openMultiLineBlockFromRuns(fencedRuns, pageIndex, pageWrapper);
      }
      return this._openParagraphBlockForRun(anchorRun, overlay, pageIndex, pageWrapper);
    }

    _onOverlayMouseDown(e) {
      if (!this.isActive || e.button !== 0 || document.body.classList.contains('select-move-mode-active')) return;
      const downRun = e.target?.closest?.('.inline-text-run') || null;
      this._dragAnchorSpan = downRun && downRun._spanData ? downRun._spanData : null;
      this._lastHoverSpan = this._dragAnchorSpan || this._lastHoverSpan;
      this._pointerDownPos = { x: e.clientX, y: e.clientY, time: Date.now(), altKey: !!e.altKey };
      if (!this.activeEditor) {
        const sel = window.getSelection();
        if (sel && sel.rangeCount > 0) {
          try { sel.removeAllRanges(); } catch (_) {}
        }
      }
    }

    _resolveOverlayDragSelection(overlay, pageWrapper, pageIndex, downSnapshot, upX, upY, altBypass) {
      if (!this.isActive || document.body.classList.contains('select-move-mode-active')) return;
      if (this.activeEditor || this._isCommitting) return;
      const dist = Math.hypot(upX - downSnapshot.x, upY - downSnapshot.y);
      const sel = window.getSelection();
      if (dist > 5 && sel && sel.rangeCount > 0 && !sel.isCollapsed) {
        const range = sel.getRangeAt(0);
        const common = range.commonAncestorContainer;
        const ancestorEl = common.nodeType === Node.ELEMENT_NODE ? common : common.parentElement;
        if (ancestorEl && overlay.contains(ancestorEl)) {
          const rRect = range.getBoundingClientRect();
          if (this._isRectNearPointerDrag(rRect, downSnapshot, upX, upY, 45)) {
            if (this.openEditorForSelectionRange(range, pageIndex, pageWrapper)) return;
          } else {
            try { sel.removeAllRanges(); } catch (_) {}
          }
        }
      }
      if (dist <= 8) {
        this._openWordAtClientPoint(upX, upY, pageIndex, pageWrapper, overlay, altBypass);
      }
    }

    _ensureGlobalEditSelectAll() {
      if (this._globalEditTextSelectAllBound) return;
      this._globalEditTextSelectAllBound = true;
      document.addEventListener('keydown', (ev) => {
        if (!this.isActive || this._isCommitting || this.activeEditor) return;
        if (!(ev.ctrlKey || ev.metaKey) || ev.shiftKey || ev.altKey) return;
        if (ev.key !== 'a' && ev.key !== 'A') return;
        const ae = document.activeElement;
        if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.isContentEditable)) return;
        const pgIdx = (typeof window.getActivePageIndex === 'function') ? window.getActivePageIndex() : 0;
        const pw = document.querySelector(`.page-wrapper[data-page-index="${pgIdx}"]`);
        const ov = pw ? pw.querySelector('.inline-text-overlay-layer') : null;
        if (!pw || !ov) return;
        const allRuns = Array.from(ov.querySelectorAll('.inline-text-run')).filter((r) => r._spanData && r._spanData.bbox);
        if (!allRuns.length) return;
        ev.preventDefault();
        ev.stopPropagation();
        let chosenRuns = allRuns;
        if (this._lastHoverSpan && this._lastHoverSpan.pageIndex === pgIdx) {
          const hf = this._getSpanFence(this._lastHoverSpan);
          if (this._isStrictFenceType(hf.type)) {
            const boxOnly = allRuns.filter((r) => this._getSpanFence(r._spanData).id === hf.id);
            if (boxOnly.length > 0) chosenRuns = boxOnly;
          }
        }
        this._openMultiLineBlockFromRuns(chosenRuns, pgIdx, pw);
      });
    }

    _bindOverlaySelectionEvents(overlay, pageWrapper) {
      overlay.addEventListener('mousedown', (e) => this._onOverlayMouseDown(e));

      overlay.addEventListener('mouseup', (e) => {
        if (!this.isActive || e.button !== 0 || document.body.classList.contains('select-move-mode-active')) return;
        if (this._isCommitting || (this._suppressNextMouseUpUntil && Date.now() < this._suppressNextMouseUpUntil)) return;
        if (this.activeEditor?.inputEl?.contains(e.target)) return;
        const pageIndex = Number.parseInt(overlay.dataset.pageIndex, 10);
        if (Number.isNaN(pageIndex) || pageIndex < 0) return;
        const downSnapshot = this._pointerDownPos ? { ...this._pointerDownPos } : { x: e.clientX, y: e.clientY, altKey: !!e.altKey };
        const altBypass = Boolean(e.altKey || downSnapshot.altKey);
        setTimeout(() => this._resolveOverlayDragSelection(overlay, pageWrapper, pageIndex, downSnapshot, e.clientX, e.clientY, altBypass), 10);
      });

      overlay.addEventListener('dblclick', (e) => {
        if (!this.isActive || this._isCommitting || this.activeEditor?.inputEl?.contains(e.target)) return;
        e.stopPropagation();
        const pageIndex = Number.parseInt(overlay.dataset.pageIndex, 10);
        if (Number.isNaN(pageIndex) || pageIndex < 0) return;
        if (this.activeEditor) this.cancelActiveEditor();
        this._openWordAtClientPoint(e.clientX, e.clientY, pageIndex, pageWrapper, overlay, !!e.altKey);
      });

      overlay.addEventListener('click', (e) => {
        if (!this.isActive || this._isCommitting || e.detail !== 3 || this.activeEditor?.inputEl?.contains(e.target)) return;
        const pageIndex = Number.parseInt(overlay.dataset.pageIndex, 10);
        const targetRun = e.target?.closest?.('.inline-text-run') || null;
        if (Number.isNaN(pageIndex) || pageIndex < 0 || !targetRun || !targetRun._spanData) return;
        e.preventDefault();
        e.stopPropagation();
        if (this.activeEditor) this.cancelActiveEditor();
        this._openParagraphBlockForRun(targetRun, overlay, pageIndex, pageWrapper);
      });

      this._ensureGlobalEditSelectAll();
    }

    _openParagraphBlockForRun(anchorRun, overlay, pageIndex, pageWrapper) {
      const anchorSpan = anchorRun._spanData;
      if (!anchorSpan || !anchorSpan.bbox) return false;
      const allRunsRaw = Array.from(overlay.querySelectorAll('.inline-text-run'))
        .filter((r) => r._spanData && r._spanData.bbox);
      // Hard-fence paragraph expansion strictly inside active
      const allRuns = this._filterRunsToAnchorFence(allRunsRaw, anchorSpan);
      let paraRuns = [];
      if (anchorSpan.blockId !== undefined && anchorSpan.blockId !== null && String(anchorSpan.blockId) !== '') {
        paraRuns = allRuns.filter((r) => String(r._spanData.blockId) === String(anchorSpan.blockId));
      }
      if (paraRuns.length <= 1) {
        // Fallback: group contiguous lines within 1.8x font-size vertical gap
        const fs = anchorSpan.size || 12;
        const maxGap = Math.max(12, fs * 1.8);
        const fence = this._getSpanFence(anchorSpan);
        const colLeft = fence.rect ? fence.rect[0] - 2 : anchorSpan.bbox[0] - 40;
        const colRight = fence.rect ? fence.rect[2] + 2 : anchorSpan.bbox[2] + 180;
        const sorted = allRuns
          .filter((r) => r._spanData.bbox[2] >= colLeft && r._spanData.bbox[0] <= colRight)
          .sort((a, b) => (a._spanData.bbox[1] - b._spanData.bbox[1]) || (a._spanData.bbox[0] - b._spanData.bbox[0]));
        const idx = sorted.indexOf(anchorRun);
        if (idx !== -1) {
          let lo = idx;
          let hi = idx;
          while (lo > 0 && (sorted[lo]._spanData.bbox[1] - sorted[lo - 1]._spanData.bbox[3]) <= maxGap) lo--;
          while (hi < sorted.length - 1 && (sorted[hi + 1]._spanData.bbox[1] - sorted[hi]._spanData.bbox[3]) <= maxGap) hi++;
          paraRuns = sorted.slice(lo, hi + 1);
        }
      }
      if (!paraRuns.length) paraRuns = [anchorRun];
      return this._openMultiLineBlockFromRuns(paraRuns, pageIndex, pageWrapper);
    }

    _openMultiLineBlockFromRuns(runsList, pageIndex, pageWrapper) {
      if (!runsList || !runsList.length) return false;
      const zoom = this.getZoom();
      const sorted = [...runsList].sort((a, b) => {
        const ay = a._spanData.bbox[1], by = b._spanData.bbox[1];
        const tol = Math.max(4, Math.min(a._spanData.size || 12, b._spanData.size || 12) * 0.45);
        if (Math.abs(ay - by) > tol) return ay - by;
        return a._spanData.bbox[0] - b._spanData.bbox[0];
      });
      // Group into visual lines and join with spaces within a line and '\n'
      const lines = [];
      for (const r of sorted) {
        const sp = r._spanData;
        const cy = 0.5 * (sp.bbox[1] + sp.bbox[3]);
        const tol = Math.max(5, (sp.size || 12) * 0.55);
        const curLine = lines[lines.length - 1];
        if (curLine && Math.abs(cy - curLine.cy) <= tol) {
          curLine.spans.push(sp);
        } else {
          lines.push({ cy, spans: [sp] });
        }
      }
      const richSourceRuns = [];
      const lineTexts = lines.map((ln, lineIdx) => {
        ln.spans.sort((a, b) => a.bbox[0] - b.bbox[0]);
        if (lineIdx > 0 && richSourceRuns.length > 0) {
          richSourceRuns.push({ ...richSourceRuns[richSourceRuns.length - 1], text: '\n' });
        }
        let t = '';
        for (let i = 0; i < ln.spans.length; i++) {
          const sp = ln.spans[i];
          const s = sp.text || '';
          let leadSp = '';
          if (i > 0) {
            const gap = sp.bbox[0] - ln.spans[i - 1].bbox[2];
            if (gap > Math.max(1.5, (sp.size || 12) * 0.16) && !t.endsWith(' ') && !s.startsWith(' ')) {
              leadSp = ' ';
            }
          }
          const seg = leadSp + s;
          t += seg;
          if (seg) richSourceRuns.push(this._buildRichRunFromSpan(sp, seg));
        }
        // Trim trailing whitespace on visual line without dropping per-span colors
        const trimmed = t.trimEnd();
        const trimDelta = t.length - trimmed.length;
        if (trimDelta > 0 && richSourceRuns.length > 0) {
          const lastR = richSourceRuns[richSourceRuns.length - 1];
          lastR.text = lastR.text.slice(0, Math.max(0, lastR.text.length - trimDelta));
        }
        return trimmed;
      });
      const combinedText = lineTexts.join('\n').trim();
      if (!combinedText) return false;

      const firstSpan = sorted[0]._spanData;
      const unionX0 = Math.min(...sorted.map((r) => r._spanData.bbox[0]));
      const unionY0 = Math.min(...sorted.map((r) => r._spanData.bbox[1]));
      const unionX1 = Math.max(...sorted.map((r) => r._spanData.bbox[2]));
      const unionY1 = Math.max(...sorted.map((r) => r._spanData.bbox[3]));
      const unionBbox = [unionX0, unionY0, unionX1, unionY1];

      const syntheticSpan = {
        ...firstSpan,
        text: combinedText,
        bbox: unionBbox,
        originalBbox: [...unionBbox],
        origin: [unionX0, firstSpan.origin ? firstSpan.origin[1] : unionY0 + (firstSpan.size || 12) * 0.85],
        _isMultiLineBlock: true,
        _coveredBboxes: sorted.map((r) => [...r._spanData.bbox]),
        _richSourceRuns: richSourceRuns.filter((r) => r && r.text)
      };
      return this.openEditorForSubstring({
        span: syntheticSpan,
        charStart: 0,
        charEnd: combinedText.length,
        selectedText: combinedText,
        subBbox: unionBbox,
        pageIndex,
        pageWrapper,
        zoom
      });
    }

    /**
     * Strictly hit-tests ONLY the text span directly under (clientX, clientY) within a tight tolerance.
     * NEVER snaps to a distant span at the top of the page (fixes the top-of-page jump bug).
     */
    _openWordAtClientPoint(clientX, clientY, pageIndex, pageWrapper, overlay, skipTopLayer = false) {
      // PASS 0: Check top-layer Fabric Textbox / IText objects (moved
      if (!skipTopLayer) {
        try {
          const pm = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
          const fc = pm && pm.fabricCanvas ? pm.fabricCanvas : null;
          const upperCanvas = pageWrapper ? pageWrapper.querySelector('.upper-canvas') : null;
          if (fc && upperCanvas) {
            const z = window.currentZoom || this.currentZoom || 1;
            const uRect = upperCanvas.getBoundingClientRect();
            const ptX = (clientX - uRect.left) / z;
            const ptY = (clientY - uRect.top) / z;
            const objs = fc.getObjects().slice().reverse();
            for (const obj of objs) {
              if (!obj || obj.visible === false) continue;
              const t = String(obj.type || '').toLowerCase();
              if (t !== 'textbox' && t !== 'i-text' && t !== 'text') continue;
              if (!String(obj.text || '').trim()) continue;
              const ow = (typeof obj.getScaledWidth === 'function') ? obj.getScaledWidth() : (obj.width || 60);
              const oh = (typeof obj.getScaledHeight === 'function') ? obj.getScaledHeight() : (obj.height || 20);
              let ox0 = Number(obj.left || 0);
              let oy0 = Number(obj.top || 0);
              if (obj.originX === 'center') ox0 -= ow / 2;
              else if (obj.originX === 'right') ox0 -= ow;
              if (obj.originY === 'center') oy0 -= oh / 2;
              else if (obj.originY === 'bottom') oy0 -= oh;
              if (ptX >= ox0 - 8 && ptX <= ox0 + ow + 8 && ptY >= oy0 - 8 && ptY <= oy0 + oh + 8) {
                this._lastFabricClickPoint = { clientX, clientY, pageIndex, pageWrapper, overlay };
                return this._openEditorForFabricText(obj, pageIndex, pageWrapper, z, [ox0, oy0, ox0 + ow, oy0 + oh]);
              }
            }
          }
        } catch (e) {}
      }

      // grow smoothly at 60fps and commit atomically (Controls #1-#5)!
      try {
        const pm = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
        if (pm && Array.isArray(pm.tables) && pm.tables.length > 0 && window.InteractiveTableOverlay
            && typeof window.InteractiveTableOverlay.reopenCommittedTable === 'function') {
          const z = window.currentZoom || this.currentZoom || 1;
          const wRect = pageWrapper.getBoundingClientRect();
          const st = window.getComputedStyle(pageWrapper);
          const ptX = (clientX - wRect.left - (parseFloat(st.paddingLeft) || 0)) / z;
          const ptY = (clientY - wRect.top - (parseFloat(st.paddingTop) || 0)) / z;
          for (let tIdx = pm.tables.length - 1; tIdx >= 0; tIdx--) {
            const tblRec = pm.tables[tIdx];
            const tb = tblRec && tblRec.data && tblRec.data.bounds;
            if (!tb) continue;
            if (ptX >= tb.x0 - 4 && ptX <= tb.x0 + tb.w + 4 && ptY >= tb.y0 - 4 && ptY <= tb.y0 + tb.h + 4) {
              // Identify exact clicked cell (col, row) to place cursor cleanly
              const cols = (tblRec.data && tblRec.data.columns) || [];
              let hitCol = 0;
              let accX = tb.x0;
              for (let ci = 0; ci < cols.length; ci++) {
                const cw = Number(cols[ci].width || 100);
                if (ptX <= accX + cw) { hitCol = ci; break; }
                accX += cw;
                hitCol = ci;
              }
              const hasHdr = cols.some(c => Boolean(c.header));
              const hdrH = hasHdr ? Number(tblRec.data.headerHeight || 26) : 0;
              let hitRow = -1; // -1 = header row, 0..N = body row
              if (!hasHdr || ptY >= tb.y0 + hdrH) {
                const rows = (tblRec.data && tblRec.data.rows) || [];
                const defRh = Math.max(20, (tb.h - hdrH) / Math.max(1, rows.length));
                let accY = tb.y0 + hdrH;
                hitRow = 0;
                for (let ri = 0; ri < rows.length; ri++) {
                  const rh = Number(rows[ri].height || defRh);
                  if (ptY <= accY + rh) { hitRow = ri; break; }
                  accY += rh;
                  hitRow = ri;
                }
              }
              window.InteractiveTableOverlay.reopenCommittedTable(pm, tblRec, tIdx, {
                focusCell: { row: hitRow, col: hitCol },
                openedFromEditText: true
              });
              return true;
            }
          }
        }
      } catch (eTblOpen) {
        console.warn('[EditText -> Table Option B] auto-open notice:', eTblOpen);
      }

      const HIT_PAD = 5;
      const runs = Array.from(overlay.querySelectorAll('.inline-text-run'));
      let bestRun = null;
      let bestDist = Infinity;

      // PASS 1 (exact): the run whose OWN rendered rect contains the
      {
        let exact = null;
        let exactD = Infinity;
        for (const rEl of runs) {
          if (!rEl._spanData || !(rEl._spanData.text || '').trim()) continue;
          const rr = rEl.getBoundingClientRect();
          if (rr.width < 1 || rr.height < 1) continue;
          if (clientX >= rr.left - 1 && clientX <= rr.right + 1 && clientY >= rr.top - 1 && clientY <= rr.bottom + 1) {
            const d = Math.hypot(clientX - (rr.left + rr.right) / 2, clientY - (rr.top + rr.bottom) / 2);
            if (d < exactD) { exactD = d; exact = rEl; }
          }
        }
        if (exact) { bestRun = exact; bestDist = -1; }
      }

      for (const rEl of runs) {
        if (bestDist === -1) break;
        if (!rEl._spanData || !(rEl._spanData.text || '').trim()) continue;
        // Check BOTH the positioned parent lineBox (true PDF bbox) AND the
        const parentRect = rEl.parentElement ? rEl.parentElement.getBoundingClientRect() : null;
        const runRect = rEl.getBoundingClientRect();
        const minL = Math.min(runRect.left, parentRect ? parentRect.left : runRect.left) - HIT_PAD;
        const maxR = Math.max(runRect.right, parentRect ? parentRect.right : runRect.right) + HIT_PAD;
        const minT = Math.min(runRect.top, parentRect ? parentRect.top : runRect.top) - HIT_PAD;
        const maxB = Math.max(runRect.bottom, parentRect ? parentRect.bottom : runRect.bottom) + HIT_PAD;

        if (clientX >= minL && clientX <= maxR && clientY >= minT && clientY <= maxB) {
          const cx = (minL + maxR) / 2;
          const cy = (minT + maxB) / 2;
          const d = Math.hypot(clientX - cx, clientY - cy);
          if (d < bestDist) {
            bestDist = d;
            bestRun = rEl;
          }
        }
      }

      if (!bestRun) {
        // Clear any stray browser selection and do NOT jump to another part
        const sel = window.getSelection();
        if (sel) { try { sel.removeAllRanges(); } catch (_) {} }
        if (runs.length <= 6 && !this._warnedScannedOnce) {
          this._warnedScannedOnce = true;
          if (typeof window.showToast === 'function') {
            window.showToast('No editable text at this spot — if this area is a scanned image, run Convert → OCR first.', 'info', 3800);
          }
        }
        return false;
      }

      const span = bestRun._spanData;
      const fullText = span.text || '';
      const textNode = bestRun.firstChild;
      if (!textNode || textNode.nodeType !== Node.TEXT_NODE) return false;
      const len = textNode.textContent.length;
      if (len === 0) return false;

      // Determine exact character offset inside bestRun:
      let caretOffset = -1;
      if (document.caretRangeFromPoint) {
        const r = document.caretRangeFromPoint(clientX, clientY);
        if (r && (r.startContainer === textNode || r.startContainer === bestRun)) {
          caretOffset = r.startContainer === textNode ? r.startOffset : 0;
        }
      } else if (document.caretPositionFromPoint) {
        const p = document.caretPositionFromPoint(clientX, clientY);
        if (p && (p.offsetNode === textNode || p.offsetNode === bestRun)) {
          caretOffset = p.offsetNode === textNode ? p.offset : 0;
        }
      }

      if (caretOffset < 0) {
        const boxRect = (bestRun.parentElement && bestRun.parentElement.getBoundingClientRect().width > 2)
          ? bestRun.parentElement.getBoundingClientRect()
          : bestRun.getBoundingClientRect();
        const frac = Math.max(0, Math.min(0.999, (clientX - boxRect.left) / Math.max(1, boxRect.width)));
        caretOffset = Math.floor(frac * len);
      }

      let idx = Math.max(0, Math.min(len - 1, caretOffset));

      // If clicked directly on whitespace, snap to adjacent non-space
      if (/\s/.test(fullText[idx])) {
        if (idx > 0 && !/\s/.test(fullText[idx - 1])) idx = idx - 1;
        else if (idx + 1 < len && !/\s/.test(fullText[idx + 1])) idx = idx + 1;
        else return false;
      }

      // Expand strictly to the clicked word
      const isWordChar = (ch) => /[A-Za-z0-9_\u00C0-\u024F\u0900-\u097F'-]/.test(ch);
      let start = idx;
      let end = idx + 1;
      if (isWordChar(fullText[idx])) {
        while (start > 0 && isWordChar(fullText[start - 1])) start--;
        while (end < len && isWordChar(fullText[end])) end++;
      } else {
        while (start > 0 && !/\s/.test(fullText[start - 1]) && !isWordChar(fullText[start - 1])) start--;
        while (end < len && !/\s/.test(fullText[end]) && !isWordChar(fullText[end])) end++;
      }

      const wordRange = document.createRange();
      wordRange.setStart(textNode, start);
      wordRange.setEnd(textNode, end);
      return this.openEditorForSelectionRange(wordRange, pageIndex, pageWrapper);
    }

    /**
     * Opens the inline editor strictly for the exact DOM Range selected by the user
     * (whether a single word, partial word, or multi-word selection on a line).
     */
    openEditorForSelectionRange(range, pageIndex, pageWrapper) {
      if (!range || range.collapsed) return false;
      const rawSelected = range.toString();
      if (!rawSelected || !rawSelected.trim()) return false;

      const zoom = window.currentZoom || this.currentZoom || 1;
      const startEl = (range.startContainer.nodeType === Node.ELEMENT_NODE
        ? range.startContainer : range.startContainer.parentElement)?.closest('.inline-text-run');
      const endEl = (range.endContainer.nodeType === Node.ELEMENT_NODE
        ? range.endContainer : range.endContainer.parentElement)?.closest('.inline-text-run');

      if (!startEl || !startEl._spanData) return false;

      // Single-span exact selection
      if (!endEl || startEl === endEl) {
        const span = startEl._spanData;
        const fullText = span.text || '';
        const textNode = startEl.firstChild;
        let charStart = (range.startContainer === textNode) ? range.startOffset : 0;
        let charEnd = (range.endContainer === textNode) ? range.endOffset : fullText.length;

        // Trim accidental trailing/leading whitespace Chrome adds on double-click
        while (charStart < charEnd && /\s/.test(fullText[charStart])) charStart++;
        while (charEnd > charStart && /\s/.test(fullText[charEnd - 1])) charEnd--;
        if (charStart >= charEnd) return false;

        const selectedText = fullText.slice(charStart, charEnd);

        // Compute tight sub-bbox from the trimmed Range rect + proportional
        let domPdfRect = null;
        try {
          const tightRange = document.createRange();
          if (textNode && textNode.nodeType === Node.TEXT_NODE) {
            tightRange.setStart(textNode, charStart);
            tightRange.setEnd(textNode, charEnd);
            const rRect = tightRange.getBoundingClientRect();
            const wrapRect = pageWrapper.getBoundingClientRect();
            const style = window.getComputedStyle(pageWrapper);
            const padLeft = parseFloat(style.paddingLeft) || 0;
            const padTop = parseFloat(style.paddingTop) || 0;
            if (rRect.width > 1 && rRect.height > 1) {
              domPdfRect = [
                (rRect.left - wrapRect.left - padLeft) / zoom,
                (rRect.top - wrapRect.top - padTop) / zoom,
                (rRect.right - wrapRect.left - padLeft) / zoom,
                (rRect.bottom - wrapRect.top - padTop) / zoom
              ];
            }
          }
        } catch (e) {}

        const subBbox = this._computeSubSpanBbox(span, charStart, charEnd, domPdfRect);
        return this.openEditorForSubstring({
          span,
          charStart,
          charEnd,
          selectedText,
          subBbox,
          pageIndex,
          pageWrapper,
          zoom
        });
      }

      // Multi-span selection on the SAME visual line: compare actual PDF
      const overlayEl = startEl.closest('.inline-text-overlay-layer');
      const sSpan = startEl._spanData;
      const eSpan = endEl._spanData;
      const sCy = sSpan && sSpan.bbox ? 0.5 * (sSpan.bbox[1] + sSpan.bbox[3]) : 0;
      const eCy = eSpan && eSpan.bbox ? 0.5 * (eSpan.bbox[1] + eSpan.bbox[3]) : 9999;
      const maxFs = Math.max(sSpan?.size || 12, eSpan?.size || 12);
      const sameVisualLine = Boolean(overlayEl && sSpan && eSpan && Math.abs(sCy - eCy) <= Math.max(8, maxFs * 0.75));
      if (sameVisualLine) {
        const lineTol = Math.max(8, maxFs * 0.75);
        const anchorFenceSpan = this._dragAnchorSpan || sSpan;
        const sameLineRunsRaw = Array.from(overlayEl.querySelectorAll('.inline-text-run'))
          .filter(r => r._spanData && r._spanData.bbox && Math.abs(0.5 * (r._spanData.bbox[1] + r._spanData.bbox[3]) - sCy) <= lineTol);
        // Strictly fence horizontal same-line selection inside active
        const sameLineRuns = this._filterRunsToAnchorFence(sameLineRunsRaw, anchorFenceSpan)
          .sort((a, b) => (a._spanData.bbox[0] || 0) - (b._spanData.bbox[0] || 0));
        const iStart = sameLineRuns.indexOf(startEl);
        const iEnd = sameLineRuns.indexOf(endEl);
        if (iStart !== -1 && iEnd !== -1) {
          const low = Math.min(iStart, iEnd);
          const high = Math.max(iStart, iEnd);
          const touchedRuns = sameLineRuns.slice(low, high + 1);
          const firstSpan = touchedRuns[0]._spanData;
          const lastSpan = touchedRuns[touchedRuns.length - 1]._spanData;
          const firstOffset = (iStart <= iEnd && range.startContainer === touchedRuns[0].firstChild) ? range.startOffset : 0;
          const lastOffset = (iStart <= iEnd && range.endContainer === touchedRuns[touchedRuns.length - 1].firstChild)
            ? range.endOffset : (lastSpan.text || '').length;

          const firstPrefix = (firstSpan.text || '').slice(0, firstOffset);
          const lastSuffix = (lastSpan.text || '').slice(lastOffset);

          // Build trimmed selected text + per-span rich runs across the touched runs
          let combinedRaw = '';
          const richSelectedRuns = [];
          for (let k = 0; k < touchedRuns.length; k++) {
            const sp = touchedRuns[k]._spanData;
            const txt = sp.text || '';
            let leadSp = '';
            if (k > 0) {
              const prevSp = touchedRuns[k - 1]._spanData;
              const gap = (sp.bbox[0] || 0) - (prevSp.bbox[2] || 0);
              if (gap > Math.max(1.5, (sp.size || 12) * 0.18) && !combinedRaw.endsWith(' ') && !txt.startsWith(' ')) {
                leadSp = ' ';
              }
            }
            const segRaw = (k === 0) ? txt.slice(firstOffset)
              : (k === touchedRuns.length - 1) ? txt.slice(0, lastOffset)
              : txt;
            const piece = leadSp + segRaw;
            combinedRaw += piece;
            if (piece) richSelectedRuns.push(this._buildRichRunFromSpan(sp, piece));
          }
          // Trim outer whitespace from richSelectedRuns so it aligns 1:1 with
          while (richSelectedRuns.length > 0 && /^\s/.test(richSelectedRuns[0].text)) {
            richSelectedRuns[0].text = richSelectedRuns[0].text.replace(/^\s+/, '');
            if (!richSelectedRuns[0].text) richSelectedRuns.shift();
          }
          while (richSelectedRuns.length > 0 && /\s$/.test(richSelectedRuns[richSelectedRuns.length - 1].text)) {
            richSelectedRuns[richSelectedRuns.length - 1].text = richSelectedRuns[richSelectedRuns.length - 1].text.replace(/\s+$/, '');
            if (!richSelectedRuns[richSelectedRuns.length - 1].text) richSelectedRuns.pop();
          }
          const combinedSelected = combinedRaw.trim();
          if (!combinedSelected) return false;

          const unionX0 = Math.min(...touchedRuns.map(r => r._spanData.bbox[0]));
          const unionY0 = Math.min(...touchedRuns.map(r => r._spanData.bbox[1]));
          const unionX1 = Math.max(...touchedRuns.map(r => r._spanData.bbox[2]));
          const unionY1 = Math.max(...touchedRuns.map(r => r._spanData.bbox[3]));

          const firstSub = this._computeSubSpanBbox(firstSpan, firstOffset, (firstSpan.text || '').length, null);
          const lastSub = this._computeSubSpanBbox(lastSpan, 0, lastOffset, null);
          const subBbox = [
            Math.max(unionX0, firstSub[0]),
            unionY0,
            Math.min(unionX1, lastSub[2]),
            unionY1
          ];

          const syntheticSpan = {
            ...firstSpan,
            text: firstPrefix + combinedSelected + lastSuffix,
            bbox: [unionX0, unionY0, unionX1, unionY1],
            originalBbox: [unionX0, unionY0, unionX1, unionY1],
            origin: [unionX0, firstSpan.origin ? firstSpan.origin[1] : unionY1 - (firstSpan.size || 12) * 0.2],
            _multiSpanFirst: firstSpan,
            _multiSpanLast: lastSpan,
            _richSourceRuns: richSelectedRuns
          };

          return this.openEditorForSubstring({
            span: syntheticSpan,
            charStart: firstPrefix.length,
            charEnd: firstPrefix.length + combinedSelected.length,
            selectedText: combinedSelected,
            subBbox,
            pageIndex,
            pageWrapper,
            zoom
          });
        }
      }

      // Multi-line / paragraph / full-page cross-line selection with strict
      if (overlayEl) {
        const anchorFenceSpan = this._dragAnchorSpan || sSpan;
        const allRunsRaw = Array.from(overlayEl.querySelectorAll('.inline-text-run'))
          .filter((r) => r._spanData && r._spanData.bbox);
        const fencedPool = this._filterRunsToAnchorFence(allRunsRaw, anchorFenceSpan);
        const touched = fencedPool.filter((r) => {
          try { return range.intersectsNode(r); } catch (_) { return false; }
        });
        if (touched.length >= 2) {
          return this._openMultiLineBlockFromRuns(touched, pageIndex, pageWrapper);
        }
      }

      // Single-span fallback
      const span = startEl._spanData;
      const fullText = span.text || '';
      const charStart = (range.startContainer === startEl.firstChild) ? range.startOffset : 0;
      const selectedPart = fullText.slice(charStart).trim();
      if (!selectedPart) return false;
      const realStart = fullText.indexOf(selectedPart, charStart);
      const realEnd = realStart + selectedPart.length;
      const subBbox = this._computeSubSpanBbox(span, realStart, realEnd, null);
      return this.openEditorForSubstring({
        span,
        charStart: realStart,
        charEnd: realEnd,
        selectedText: selectedPart,
        subBbox,
        pageIndex,
        pageWrapper,
        zoom
      });
    }

    /**
     * Measures exact horizontal PDF-point bounds of span.text.slice(charStart, charEnd)
     * using canvas text measurement normalized to the true PyMuPDF span width.
     */
    _computeSubSpanBbox(span, charStart, charEnd, domPdfRect = null) {
      const [x0, y0, x1, y1] = span.bbox || [0, 0, 100, 16];
      const fullText = span.text || '';
      const spanW = Math.max(2, x1 - x0);

      if (charStart <= 0 && charEnd >= fullText.length) {
        return [x0, y0, x1, y1];
      }

      const prefix = fullText.slice(0, charStart);
      const selected = fullText.slice(charStart, charEnd);
      const fontSz = this.sanitizeMetric(span.size, 12);
      const fontSpec = `${span.isItalic ? 'italic ' : ''}${span.isBold ? '700 ' : '400 '}${fontSz}px ${this.getFontCSS(span)}`;

      let subX0 = x0;
      let subX1 = x1;
      try {
        const mCanvas = document.createElement('canvas');
        const ctx = mCanvas.getContext('2d');
        if (ctx) {
          ctx.font = fontSpec;
          const totalW = ctx.measureText(fullText).width;
          const prefixW = ctx.measureText(prefix).width;
          const selW = ctx.measureText(selected).width;
          if (totalW > 0) {
            const scale = spanW / totalW;
            subX0 = x0 + (prefixW * scale);
            subX1 = subX0 + Math.max(4, selW * scale);
          }
        }
      } catch (e) {
        const totalChars = Math.max(1, fullText.length);
        subX0 = x0 + (charStart / totalChars) * spanW;
        subX1 = x0 + (charEnd / totalChars) * spanW;
      }

      // Clamp cleanly inside parent span X bounds
      subX0 = Math.max(x0, Math.min(x1 - 2, subX0));
      subX1 = Math.max(subX0 + 4, Math.min(x1, subX1));

      // If DOM rect is consistent with the span, blend lightly only if valid
      if (domPdfRect && domPdfRect.length === 4) {
        const [dx0, , dx1] = domPdfRect;
        if (dx0 >= x0 - 3 && dx1 <= x1 + 3 && (dx1 - dx0) >= 3) {
          // Prefer canvas-scaled glyph metrics because PyMuPDF span.bbox is
        }
      }

      return [
        Math.round(subX0 * 100) / 100,
        Math.round(y0 * 100) / 100,
        Math.round(subX1 * 100) / 100,
        Math.round(y1 * 100) / 100
      ];
    }

    /**
     * Legacy compatibility entry point (opens word at point or full span if called programmatically)
     */
    activateSpanAtPoint(pageIndex, xOrEvent, maybeY) {
      if (!this.isActive) return false;
      const pageModel = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
      const pageWrapper = pageModel ? (pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`)) : null;
      if (!pageWrapper) return false;
      const overlay = pageWrapper.querySelector('.inline-text-overlay-layer');
      if (!overlay) return false;
      if (xOrEvent && typeof xOrEvent === 'object' && typeof xOrEvent.clientX === 'number') {
        return this._openWordAtClientPoint(xOrEvent.clientX, xOrEvent.clientY, pageIndex, pageWrapper, overlay);
      }
      return false;
    }

    async _openEditorForFabricText(fabObj, pageIndex, pageWrapper, zoom, boundsPt) {
      if (!fabObj || !pageWrapper) return false;
      const text = String(fabObj.text || '');
      const fSize = this.sanitizeMetric(fabObj.fontSize, 14);
      const isBold = fabObj.fontWeight === 'bold' || Number(fabObj.fontWeight) >= 600;
      const isItalic = fabObj.fontStyle === 'italic';
      const dec = `${fabObj.underline ? 'underline' : ''} ${fabObj.linethrough ? 'line-through' : ''}`.trim();
      const synthSpan = {
        spanId: `fabric_text_${Date.now()}`,
        text,
        bbox: [...boundsPt],
        originalBbox: [...boundsPt],
        origin: [boundsPt[0], boundsPt[1] + fSize * 0.85],
        size: fSize,
        font: fabObj.fontFamily || 'Helvetica',
        color: typeof fabObj.fill === 'string' ? fabObj.fill : '#000000',
        isBold,
        isItalic,
        fontWeight: isBold ? 700 : 400,
        fontStyle: isItalic ? 'italic' : 'normal',
        textDecoration: dec,
        _isFabricText: true
      };
      const opened = await this.openEditorForSubstring({
        span: synthSpan,
        charStart: 0,
        charEnd: text.length,
        selectedText: text,
        subBbox: [...boundsPt],
        pageIndex,
        pageWrapper,
        zoom: zoom || window.currentZoom || 1
      });
      if (opened && this.activeEditor) {
        this.activeEditor.fabricTextObj = fabObj;
        this.activeEditor.fabricOrigState = {
          text: fabObj.text,
          fontFamily: fabObj.fontFamily,
          fontSize: fabObj.fontSize,
          fill: fabObj.fill,
          fontWeight: fabObj.fontWeight,
          fontStyle: fabObj.fontStyle,
          underline: Boolean(fabObj.underline),
          linethrough: Boolean(fabObj.linethrough),
          left: fabObj.left,
          top: fabObj.top,
          width: fabObj.width
        };
        try {
          fabObj.set('visible', false);
          const pm = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
          if (pm && pm.fabricCanvas) pm.fabricCanvas.renderAll();
        } catch (e) {}
      }
      return opened;
    }

    /**
     * Compatibility wrapper: opens editor for a specific span object
     */
    openEditorForSpan(span, pageIndex, pageWrapper, zoom) {
      if (!span || !pageWrapper) return false;
      const text = span.text || '';
      return this.openEditorForSubstring({
        span,
        charStart: 0,
        charEnd: text.length,
        selectedText: text,
        subBbox: [...(span.bbox || [0, 0, 100, 16])],
        pageIndex,
        pageWrapper,
        zoom: zoom || window.currentZoom || 1
      });
    }

    /**
     * Samples the true document background color immediately around a PDF bbox from the rendered
     * PDF.js page canvas (ignoring dark text ink pixels) so Edit Text ALWAYS blends with the document background.
     */
    _sampleDocumentBackgroundColor(pageIndex, pdfBbox) {
      try {
        const pageModel = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
        const canvas = pageModel && pageModel.canvas ? pageModel.canvas : null;
        if (!canvas || !canvas.width || !canvas.height || !pageModel.width || !pageModel.height) {
          return '#ffffff';
        }
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (!ctx) return '#ffffff';
        const sx = canvas.width / pageModel.width;
        const sy = canvas.height / pageModel.height;
        const pad = 6;
        const x0 = Math.max(0, Math.floor(pdfBbox[0] * sx) - pad);
        const y0 = Math.max(0, Math.floor(pdfBbox[1] * sy) - pad);
        const x1 = Math.min(canvas.width - 1, Math.ceil(pdfBbox[2] * sx) + pad);
        const y1 = Math.min(canvas.height - 1, Math.ceil(pdfBbox[3] * sy) + pad);
        const w = x1 - x0 + 1;
        const h = y1 - y0 + 1;
        if (w < 3 || h < 3) return '#ffffff';

        const imgData = ctx.getImageData(x0, y0, w, h).data;
        const ringD = Math.max(1, Math.min(4, Math.floor(Math.min(w, h) / 5)));
        const pixels = [];
        for (let yy = 0; yy < h; yy++) {
          for (let xx = 0; xx < w; xx++) {
            if (yy < ringD || yy >= h - ringD || xx < ringD || xx >= w - ringD) {
              const idx = (yy * w + xx) * 4;
              const r = imgData[idx], g = imgData[idx + 1], b = imgData[idx + 2];
              const luma = 0.299 * r + 0.587 * g + 0.114 * b;
              pixels.push([luma, r, g, b]);
            }
          }
        }
        if (!pixels.length) return '#ffffff';
        pixels.sort((a, b) => a[0] - b[0]);
        const clean = pixels.slice(Math.floor(pixels.length * 0.40));
        const pool = clean.length ? clean : pixels;
        const rs = pool.map(p => p[1]).sort((a, b) => a - b);
        const gs = pool.map(p => p[2]).sort((a, b) => a - b);
        const bs = pool.map(p => p[3]).sort((a, b) => a - b);
        const mid = Math.floor(pool.length / 2);
        return `rgb(${rs[mid]}, ${gs[mid]}, ${bs[mid]})`;
      } catch (_) {
        return '#ffffff';
      }
    }

    _findContainerForBbox(pageIndex, bbox) {
      if (!bbox || bbox.length < 4 || !this.pageSpansCache || !this.pageSpansCache[pageIndex]) return null;
      const cont = this.pageSpansCache[pageIndex].containers;
      if (!cont) return null;
      const cx = 0.5 * (bbox[0] + bbox[2]);
      const cy = 0.5 * (bbox[1] + bbox[3]);

      const tables = cont.tables || [];
      for (const tbl of tables) {
        const tb = tbl.bbox;
        if (!tb || cx < tb[0] - 2 || cx > tb[2] + 2 || cy < tb[1] - 2 || cy > tb[3] + 2) continue;
        const colXs = tbl.colXs || [];
        const rowSpans = tbl.rowSpans || [];
        for (let ri = 0; ri < rowSpans.length; ri++) {
          const [ry0, ry1] = rowSpans[ri];
          if (cy >= ry0 - 1.5 && cy <= ry1 + 1.5) {
            for (let ci = 0; ci < colXs.length - 1; ci++) {
              if (cx >= colXs[ci] - 1.5 && cx <= colXs[ci + 1] + 1.5) {
                return {
                  type: 'table_row',
                  tableIndex: tbl.tableIndex,
                  rowIndex: ri,
                  colIndex: ci,
                  wrapLeft: colXs[ci] + 6,
                  wrapRight: colXs[ci + 1] - 6,
                  containerRightX: colXs[ci + 1]
                };
              }
            }
          }
        }
      }

      const boxes = cont.boxes || [];
      let bestBox = null;
      let bestArea = Infinity;
      for (const bx of boxes) {
        const bb = bx.bbox;
        if (!bb) continue;
        if (cx >= bb[0] - 2 && cx <= bb[2] + 2 && cy >= bb[1] - 2 && cy <= bb[3] + 2) {
          const area = (bb[2] - bb[0]) * (bb[3] - bb[1]);
          if (area < bestArea) {
            bestArea = area;
            bestBox = bx;
          }
        }
      }
      if (bestBox) {
        return {
          type: 'box',
          boxId: bestBox.boxId,
          rowId: bestBox.rowId,
          rowSize: bestBox.rowSize || 1,
          hasGrid: Boolean(bestBox.hasGrid),
          gridRows: bestBox.gridRows || 1,
          gridCols: bestBox.gridCols || 1,
          wrapLeft: bestBox.wrapLeft,
          wrapRight: bestBox.wrapRight,
          containerRightX: bestBox.bbox[2]
        };
      }
      return null;
    }

    /**
     * Core Inline Editor Mount: opens a crisp, 100%-visible editor box strictly over the selected text/word
     * with a floating Apply (✓) / Cancel (✕) micro-bar.
     */
    async openEditorForSubstring({ span, charStart, charEnd, selectedText, subBbox, pageIndex, pageWrapper, zoom }) {
      if (!span || !pageWrapper) return false;
      if (this._isOpeningEditor) return false;
      this._isOpeningEditor = true;
      try {
        return await this._openEditorForSubstringImpl({ span, charStart, charEnd, selectedText, subBbox, pageIndex, pageWrapper, zoom });
      } finally {
        this._isOpeningEditor = false;
      }
    }

    async _openEditorForSubstringImpl({ span, charStart, charEnd, selectedText, subBbox, pageIndex, pageWrapper, zoom }) {

      // Cancel any previously open editor cleanly before opening a new one
      if (this.activeEditor) {
        this.cancelActiveEditor();
      }

      // Clear passive overlay highlight so only our crisp input box shows
      try {
        const sel = window.getSelection();
        if (sel) sel.removeAllRanges();
      } catch (e) {}

      // Check font availability (shows modal cleanly if fallback needed)
      const fontCheck = await this.verifyAndPrepareFont(span);
      if (!fontCheck || !fontCheck.proceed) {
        return false;
      }

      const z = zoom || window.currentZoom || this.currentZoom || 1;
      this.currentZoom = z;
      const style = window.getComputedStyle(pageWrapper);
      const padLeft = parseFloat(style.paddingLeft) || 0;
      const padTop = parseFloat(style.paddingTop) || 0;

      const [bx0, by0, bx1, by1] = subBbox;
      const l = Math.round(bx0 * z) + padLeft;
      const t = Math.round(by0 * z) + padTop;
      const w = Math.max(18, Math.round((bx1 - bx0) * z));
      const h = Math.max(14, Math.round((by1 - by0) * z));

      // Preserve exact document font size (never clamp/shrink)
      const fontSizePt = this.sanitizeMetric(span.size, 12);
      const fontSizePx = Math.max(6, Math.round(fontSizePt * z * 100) / 100);
      const fontCss = fontCheck.resolvedCss || this.getFontCSS(span);
      const fontColor = span.color || '#000000';
      const isBold = Boolean(span.isBold || (span.fontWeight && span.fontWeight >= 600));
      const isItalic = Boolean(span.isItalic || span.fontStyle === 'italic');
      const isUnderline = Boolean(span.textDecoration && span.textDecoration.includes('underline'));
      const isStrike = Boolean(span.textDecoration && span.textDecoration.includes('line-through'));

      // Always sample the EXACT document background color around this text
      const docBgColor = this._sampleDocumentBackgroundColor(pageIndex, subBbox);

      // Layer 1: Document-background-matched mask covering ONLY the exact
      const maskEl = document.createElement('div');
      maskEl.className = 'inline-text-mask-box';
      maskEl.style.left = `${Math.max(0, l - 1)}px`;
      maskEl.style.top = `${Math.max(0, t - 1)}px`;
      maskEl.style.width = `${w + 2}px`;
      maskEl.style.height = `${h + 2}px`;
      maskEl.style.setProperty('background-color', docBgColor, 'important');

      // Layer 2: Crisp, 100%-visible editable box strictly over the
      const inputEl = document.createElement('div');
      inputEl.className = 'inline-text-input-box';
      inputEl.contentEditable = 'true';
      inputEl.spellcheck = false;
      inputEl.setAttribute('role', 'textbox');
      inputEl.setAttribute('aria-label', 'Edit selected PDF text');
      const hasRichMultiStyle = this._hasMultiStyleRuns(span._richSourceRuns);
      const initialRichRuns = hasRichMultiStyle
        ? span._richSourceRuns
        : [{
            text: selectedText,
            fontFamily: fontCheck.resolvedFontName || span.font || 'Helvetica',
            fontSize: fontSizePt,
            color: this._cssColorToHex(fontColor, '#000000'),
            isBold,
            isItalic,
            underline: isUnderline,
            strikethrough: isStrike
          }];
      this._renderRichRunsIntoEditor(inputEl, initialRichRuns, z);

      // Keep live preview constrained to the enclosing box/table cell (or
      const pmForBounds = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
      const pagePtW = (pmForBounds && pmForBounds.width) ? pmForBounds.width : 612;
      const activeContainer = this._findContainerForBbox(pageIndex, subBbox);
      let wrapRightPt = pagePtW - 36;
      if (activeContainer && typeof activeContainer.wrapRight === 'number' && activeContainer.wrapRight > bx0 + 24) {
        wrapRightPt = activeContainer.wrapRight;
      }
      const maxInputPxW = Math.max(w + 12, Math.round(Math.max(48, wrapRightPt - bx0) * z));

      inputEl.style.left = `${l}px`;
      inputEl.style.top = `${t}px`;
      inputEl.style.minWidth = `${w}px`;
      inputEl.style.maxWidth = `${maxInputPxW}px`;
      inputEl.style.minHeight = `${h}px`;
      inputEl.style.fontFamily = fontCss;
      inputEl.style.fontSize = `${fontSizePx}px`;
      inputEl.style.fontWeight = isBold ? '700' : '400';
      inputEl.style.fontStyle = isItalic ? 'italic' : 'normal';
      inputEl.style.color = fontColor;
      inputEl.style.whiteSpace = 'pre-wrap';
      inputEl.style.setProperty('background-color', docBgColor, 'important');
      inputEl.style.lineHeight = `${Math.max(Math.round(fontSizePx * 1.24), Math.min(h, Math.round(fontSizePx * 1.38)))}px`;
      if (isUnderline || isStrike) {
        inputEl.style.textDecoration = `${isUnderline ? 'underline' : ''} ${isStrike ? 'line-through' : ''}`.trim();
      }

      // Layer 3: Compact floating action bar (Drag + Apply + Cancel)
      const actionBarEl = document.createElement('div');
      actionBarEl.className = 'inline-text-action-bar';
      const barTop = t >= 30 ? (t - 28) : (t + h + 4);
      actionBarEl.style.left = `${Math.max(4, l)}px`;
      actionBarEl.style.top = `${barTop}px`;

      const dragHandleEl = document.createElement('span');
      dragHandleEl.className = 'inline-text-drag-grip';
      dragHandleEl.title = 'Drag to reposition text';
      dragHandleEl.textContent = '⋮⋮';
      dragHandleEl.style.cssText = 'cursor:grab; padding:0 4px; color:#94a3b8; font-weight:700;';

      const isFabricText = Boolean(span && span._isFabricText);
      const applyBtn = document.createElement('button');
      applyBtn.type = 'button';
      applyBtn.className = 'inline-text-action-btn apply-btn';
      applyBtn.title = 'Apply text edit (Ctrl+Enter or click outside)';
      applyBtn.textContent = '✓ Apply';

      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'inline-text-action-btn cancel-btn';
      cancelBtn.title = 'Cancel and restore original text (Esc)';
      cancelBtn.textContent = '✕ Cancel';

      actionBarEl.appendChild(dragHandleEl);
      actionBarEl.appendChild(applyBtn);
      actionBarEl.appendChild(cancelBtn);

      // Context scope badge + 1-click Line / Paragraph / Box / Layer-Below
      const spanFence = this._getSpanFence(span);
      const mkQuickBtn = (cls, label, title, onAct) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = `inline-text-action-btn ${cls}`;
        b.title = title;
        b.textContent = label;
        b.addEventListener('mousedown', (ev) => { ev.preventDefault(); ev.stopPropagation(); });
        b.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); onAct(); });
        return b;
      };
      if (isFabricText && this._lastFabricClickPoint) {
        const lSep = document.createElement('span');
        lSep.className = 'inline-text-action-sep';
        actionBarEl.appendChild(lSep);
        actionBarEl.appendChild(mkQuickBtn(
          'flow-btn',
          '↓ Layer Below',
          'Switch to editing the underlying PDF text layer underneath (or Alt+Click)',
          () => {
            const pt = this._lastFabricClickPoint;
            this.cancelActiveEditor();
            if (pt) this._openWordAtClientPoint(pt.clientX, pt.clientY, pt.pageIndex, pt.pageWrapper, pt.overlay, true);
          }
        ));
      }

      // Word-style quick flow controls for native PDF lines
      if (!isFabricText) {
        const sepEl = document.createElement('span');
        sepEl.className = 'inline-text-action-sep';
        actionBarEl.appendChild(sepEl);

        const mkFlowBtn = mkQuickBtn;

        // Smart scope pill (OCR / Box / Table / Header / Footer) + 1-click
        const fenceLabels = { card: 'Box', table_cell: 'Cell', header: 'Header', footer: 'Footer', ocr: 'OCR' };
        if (fenceLabels[spanFence.type]) {
          const pill = document.createElement('span');
          pill.className = 'inline-text-scope-pill';
          pill.style.cssText = 'font-size:10px;font-weight:700;padding:2px 6px;border-radius:999px;background:rgba(37,99,235,0.16);color:#93c5fd;margin-right:2px;';
          pill.textContent = fenceLabels[spanFence.type];
          pill.title = `Isolated ${fenceLabels[spanFence.type]} scope — edits stay strictly inside this region`;
          actionBarEl.appendChild(pill);
        }
        if (!span._isMultiLineBlock) {
          actionBarEl.appendChild(mkFlowBtn('flow-btn', 'Line', 'Expand editor to full line inside this scope', () => this._expandActiveEditorScope('line')));
          actionBarEl.appendChild(mkFlowBtn('flow-btn', 'Para', 'Expand editor to full paragraph inside this scope (or triple-click)', () => this._expandActiveEditorScope('paragraph')));
          if (spanFence.type === 'card' || spanFence.type === 'table_cell') {
            actionBarEl.appendChild(mkFlowBtn('flow-btn', 'All Box', 'Select all text strictly inside this box only', () => this._expandActiveEditorScope('box')));
          }
        }

        actionBarEl.appendChild(mkFlowBtn('flow-btn', '↓ Push', 'Push line & content below down (Shift+Enter)', () => this.pushDownAtActiveLine(16)));
        actionBarEl.appendChild(mkFlowBtn('flow-btn', '↑ Pull', 'Close empty gap above / align with heading', () => this.closeGapAtActiveLine()));
        actionBarEl.appendChild(mkFlowBtn('flow-btn', '⇤ ⌫', 'Backspace — Pull this line onto previous line & reflow paragraph cleanly without overlap', () => this.joinWithPreviousLine()));
        actionBarEl.appendChild(mkFlowBtn('danger-btn', '⌫ Line', 'Delete this entire line & shift content up', () => this.deleteActiveLine()));
        actionBarEl.appendChild(mkFlowBtn('flow-btn', '←', 'Move / indent line left (Shift+Tab)', () => this.alignActiveText('indent_left', 18)));
        actionBarEl.appendChild(mkFlowBtn('flow-btn', '→', 'Move / indent line right (Tab)', () => this.alignActiveText('indent_right', 18)));

        // Phase B & C: Interactive Auto-Grow Checkbox & 2/3-Box Symmetric Row
        if (activeContainer && activeContainer.type === 'table_row') {
          const cSep = document.createElement('span');
          cSep.className = 'inline-text-action-sep';
          actionBarEl.appendChild(cSep);
          const lbl = document.createElement('label');
          lbl.className = 'inline-container-check inline-container-check-table';
          lbl.title = `Editing Table Row ${activeContainer.rowIndex + 1} — check to expand row height dynamically as text wraps`;
          const chk = document.createElement('input');
          chk.type = 'checkbox';
          chk.checked = (this._preferredAutoGrow !== false);
          lbl.appendChild(chk);
          lbl.appendChild(document.createTextNode(` Row ${activeContainer.rowIndex + 1} Auto-Grow`));
          lbl.addEventListener('mousedown', (ev) => { ev.stopPropagation(); });
          lbl.addEventListener('click', (ev) => { ev.stopPropagation(); });
          chk.addEventListener('change', (ev) => {
            ev.stopPropagation();
            this._preferredAutoGrow = Boolean(chk.checked);
            if (this.activeEditor) this.activeEditor.autoGrowContainer = Boolean(chk.checked);
          });
          actionBarEl.appendChild(lbl);
        } else if (activeContainer && activeContainer.type === 'box') {
          const cSep = document.createElement('span');
          cSep.className = 'inline-text-action-sep';
          actionBarEl.appendChild(cSep);

          const lbl = document.createElement('label');
          lbl.className = 'inline-container-check inline-container-check-box';
          lbl.title = 'Expand box height dynamically as text wraps (uncheck to keep original box size)';
          const chk = document.createElement('input');
          chk.type = 'checkbox';
          chk.checked = (this._preferredAutoGrow !== false);
          lbl.appendChild(chk);
          lbl.appendChild(document.createTextNode(activeContainer.rowSize >= 2 ? ' Auto-Grow' : ' Box Auto-Grow'));
          lbl.addEventListener('mousedown', (ev) => { ev.stopPropagation(); });
          lbl.addEventListener('click', (ev) => { ev.stopPropagation(); });
          actionBarEl.appendChild(lbl);

          let symSel = null;
          if (activeContainer.rowSize >= 2) {
            symSel = document.createElement('select');
            symSel.className = 'inline-container-sym-select';
            symSel.title = `Control height symmetry for ${activeContainer.rowSize} side-by-side boxes`;
            const optRow = document.createElement('option');
            optRow.value = 'row';
            optRow.textContent = `Row Sync (${activeContainer.rowSize} Boxes)`;
            symSel.appendChild(optRow);
            if (activeContainer.hasGrid) {
              const optGrid = document.createElement('option');
              optGrid.value = 'grid';
              optGrid.textContent = `Grid Sync (${activeContainer.gridRows}×${activeContainer.gridCols})`;
              symSel.appendChild(optGrid);
            }
            const optOne = document.createElement('option');
            optOne.value = 'single';
            optOne.textContent = 'This Box Only';
            symSel.appendChild(optOne);
            symSel.value = this._preferredBoxSymmetryMode || 'row';
            symSel.disabled = !chk.checked;
            symSel.addEventListener('mousedown', (ev) => { ev.stopPropagation(); });
            symSel.addEventListener('click', (ev) => { ev.stopPropagation(); });
            symSel.addEventListener('change', (ev) => {
              ev.stopPropagation();
              this._preferredBoxSymmetryMode = symSel.value;
              if (this.activeEditor) this.activeEditor.boxSymmetryMode = symSel.value;
            });
            actionBarEl.appendChild(symSel);
          }

          chk.addEventListener('change', (ev) => {
            ev.stopPropagation();
            const on = Boolean(chk.checked);
            this._preferredAutoGrow = on;
            if (this.activeEditor) this.activeEditor.autoGrowContainer = on;
            if (symSel) symSel.disabled = !on;
          });
        }
      }

      pageWrapper.appendChild(maskEl);
      pageWrapper.appendChild(inputEl);
      pageWrapper.appendChild(actionBarEl);

      // Keep the entire floating Apply/Auto-Grow action bar cleanly inside
      try {
        const pwClient = pageWrapper.clientWidth || 600;
        const barW = actionBarEl.offsetWidth || 0;
        const curL = parseFloat(actionBarEl.style.left) || 4;
        if (barW > 0 && curL + barW > pwClient - 6) {
          actionBarEl.style.left = `${Math.max(4, pwClient - barW - 6)}px`;
        }
      } catch (_) {}

      const editStyle = {
        fontFamily: fontCheck.resolvedFontName || span.font || 'Helvetica',
        fontCss,
        fontSize: fontSizePt,
        color: fontColor,
        isBold,
        isItalic,
        underline: isUnderline,
        strikethrough: isStrike
      };

      const editorState = {
        span,
        charStart,
        charEnd,
        originalSelectedText: selectedText,
        originalFullText: span.text || '',
        subBbox: [...subBbox],
        currentSubBbox: [...subBbox],
        hasMoved: false,
        pageIndex,
        pageWrapper,
        maskEl,
        inputEl,
        dragHandleEl,
        actionBarEl,
        zoom: z,
        editStyle,
        hasRichMultiStyle,
        userStyleOverrides: {},
        activeContainer,
        autoGrowContainer: (this._preferredAutoGrow !== false),
        boxSymmetryMode: (activeContainer && activeContainer.type === 'box') ? (this._preferredBoxSymmetryMode || 'row') : 'row'
      };
      this.activeEditor = editorState;
      if (!isFabricText) {
        this.lastFocusedLine = {
          pageIndex,
          span,
          lineBbox: span.bbox ? [...span.bbox] : [...subBbox]
        };
      }

      // Sync formatting toolbar controls to reflect the selected word's
      this._syncToolbarToStyle(editStyle);

      // Focus input WITHOUT scrolling/jumping viewport away from where the
      try {
        inputEl.focus({ preventScroll: true });
      } catch (_) {
        inputEl.focus();
      }
      try {
        const range = document.createRange();
        range.selectNodeContents(inputEl);
        const sel = window.getSelection();
        if (sel) {
          sel.removeAllRanges();
          sel.addRange(range);
        }
        editorState._savedSelectionOffsets = {
          start: 0,
          end: selectedText.length,
          total: selectedText.length
        };
      } catch (e) {}

      // Input resize synchronization
      inputEl.addEventListener('input', () => {
        this._syncEditorDimensions();
      });

      // - Enter (plain): Option 2 live newline split inside the active edit box; pushes content down on commit
      // - Ctrl+Enter / Cmd+Enter: Commit immediately
      // - Backspace / Delete: Normal 60fps edit; triggers pull-up reflow on commit if line emptied or shrunk
      inputEl.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          e.stopImmediatePropagation();
          this.cancelActiveEditor();
          return;
        }
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          e.stopPropagation();
          this.commitActiveEditor();
          return;
        }
        if (e.key === 'Enter' && e.shiftKey && !isFabricText) {
          e.preventDefault();
          e.stopPropagation();
          this.pushDownAtActiveLine(16);
          return;
        }
        if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
          e.preventDefault();
          e.stopPropagation();
          try {
            const sel = window.getSelection();
            if (sel && sel.rangeCount > 0) {
              const rng = sel.getRangeAt(0);
              rng.deleteContents();
              const nlNode = document.createTextNode('\n');
              rng.insertNode(nlNode);
              rng.setStartAfter(nlNode);
              rng.setEndAfter(nlNode);
              sel.removeAllRanges();
              sel.addRange(rng);
            } else {
              document.execCommand('insertText', false, '\n');
            }
          } catch (_) {
            inputEl.textContent = (inputEl.textContent || '') + '\n';
          }
          this._syncEditorDimensions();
          return;
        }
        if (e.key === 'Tab' && !isFabricText) {
          const curTxt = (inputEl.innerText || inputEl.textContent || '').replace(/\r/g, '').replace(/\u00a0/g, ' ');
          if (curTxt === editorState.originalSelectedText) {
            e.preventDefault();
            e.stopPropagation();
            this.alignActiveText(e.shiftKey ? 'indent_left' : 'indent_right', 18);
            return;
          }
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
          e.preventDefault();
          e.stopPropagation();
          this.applyFormattingCommand('bold', !editorState.editStyle.isBold);
          return;
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'i') {
          e.preventDefault();
          e.stopPropagation();
          this.applyFormattingCommand('italic', !editorState.editStyle.isItalic);
          return;
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'u') {
          e.preventDefault();
          e.stopPropagation();
          this.applyFormattingCommand('underline', !editorState.editStyle.underline);
          return;
        }
      });

      // Apply & Cancel buttons
      applyBtn.addEventListener('mousedown', (e) => { e.preventDefault(); e.stopPropagation(); });
      applyBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        this.commitActiveEditor();
      });

      cancelBtn.addEventListener('mousedown', (e) => { e.preventDefault(); e.stopPropagation(); });
      cancelBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        this.cancelActiveEditor();
      });

      // Optional drag-to-reposition via grip handle
      this._bindDragHandle(editorState);

      if (window.telemetryLogger && typeof window.telemetryLogger.log === 'function') {
        window.telemetryLogger.log('TEXT_EDIT_START', span.spanId || 'subspan',
          `Selected "${selectedText}" [${charStart}:${charEnd}] on page ${pageIndex + 1}`, 'INFO', {}, 'inline_text_editor');
      }

      return true;
    }

    _syncToolbarToStyle(st) {
      if (!st) return;
      const szEl = document.getElementById('tool-font-size');
      if (szEl) szEl.value = String(Math.round(st.fontSize || 12));
      const bBtn = document.getElementById('btn-bold');
      if (bBtn) bBtn.classList.toggle('active', Boolean(st.isBold));
      const iBtn = document.getElementById('btn-italic');
      if (iBtn) iBtn.classList.toggle('active', Boolean(st.isItalic));
      const uBtn = document.getElementById('btn-underline');
      if (uBtn) uBtn.classList.toggle('active', Boolean(st.underline));
      const sBtn = document.getElementById('btn-strikethrough');
      if (sBtn) sBtn.classList.toggle('active', Boolean(st.strikethrough));
      const colorEl = document.getElementById('tool-color');
      if (colorEl && /^#[0-9a-fA-F]{6}$/.test(st.color || '')) {
        colorEl.value = st.color;
      }
      const famEl = document.getElementById('tool-font-family');
      if (famEl && st.fontFamily) {
        const cleanLow = st.fontFamily.toLowerCase().split('+').pop();
        for (const opt of famEl.options) {
          if (opt.value.toLowerCase().includes(cleanLow) || opt.textContent.toLowerCase().includes(cleanLow)) {
            famEl.value = opt.value;
            break;
          }
        }
      }
    }

    _syncEditorDimensions() {
      if (!this.activeEditor) return;
      const { maskEl, inputEl, subBbox, zoom } = this.activeEditor;
      if (!maskEl || !inputEl) return;
      const baseW = Math.max(18, Math.round((subBbox[2] - subBbox[0]) * zoom));
      const baseH = Math.max(14, Math.round((subBbox[3] - subBbox[1]) * zoom));
      const curW = Math.max(baseW, inputEl.scrollWidth + 6);
      const curH = Math.max(baseH, inputEl.scrollHeight + 2);
      maskEl.style.width = `${curW + 2}px`;
      maskEl.style.height = `${curH + 2}px`;
    }

    _bindDragHandle(editorState) {
      const { dragHandleEl, inputEl, actionBarEl, pageWrapper } = editorState;
      if (!dragHandleEl) return;

      dragHandleEl.addEventListener('mousedown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const startX = e.clientX;
        const startY = e.clientY;
        const origInputL = parseFloat(inputEl.style.left) || 0;
        const origInputT = parseFloat(inputEl.style.top) || 0;
        const origBarL = parseFloat(actionBarEl.style.left) || 0;
        const origBarT = parseFloat(actionBarEl.style.top) || 0;
        const z = editorState.zoom || window.currentZoom || 1;
        const origSub = [...editorState.currentSubBbox];

        const onMove = (mv) => {
          const dx = mv.clientX - startX;
          const dy = mv.clientY - startY;
          if (Math.abs(dx) > 2 || Math.abs(dy) > 2) editorState.hasMoved = true;
          const maxW = pageWrapper.clientWidth - 20;
          const maxH = pageWrapper.clientHeight - 20;
          const nextL = Math.max(0, Math.min(maxW, origInputL + dx));
          const nextT = Math.max(0, Math.min(maxH, origInputT + dy));
          inputEl.style.left = `${nextL}px`;
          inputEl.style.top = `${nextT}px`;
          actionBarEl.style.left = `${Math.max(4, origBarL + (nextL - origInputL))}px`;
          actionBarEl.style.top = `${Math.max(2, origBarT + (nextT - origInputT))}px`;

          const dPtX = (nextL - origInputL) / z;
          const dPtY = (nextT - origInputT) / z;
          editorState.currentSubBbox = [
            origSub[0] + dPtX,
            origSub[1] + dPtY,
            origSub[2] + dPtX,
            origSub[3] + dPtY
          ];
        };

        const onUp = () => {
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
      });
    }

    /**
     * Synchronously cancels the active inline text edit, removes all mask/input/bar DOM nodes,
     * and restores the original untouched PDF text immediately.
     */
    cancelActiveEditor() {
      const ed = this.activeEditor;
      this.activeEditor = null;
      if (ed) {
        if (ed.fabricTextObj) {
          try {
            ed.fabricTextObj.set('visible', true);
            const pm = window.engine && window.engine.pages ? window.engine.pages[ed.pageIndex] : null;
            if (pm && pm.fabricCanvas) pm.fabricCanvas.renderAll();
          } catch (e) {}
        }
        try { if (ed.inputEl && ed.inputEl.parentNode) ed.inputEl.remove(); } catch (e) {}
        try { if (ed.maskEl && ed.maskEl.parentNode) ed.maskEl.remove(); } catch (e) {}
        try { if (ed.actionBarEl && ed.actionBarEl.parentNode) ed.actionBarEl.remove(); } catch (e) {}
        try { if (ed.dragHandleEl && ed.dragHandleEl.parentNode) ed.dragHandleEl.remove(); } catch (e) {}
        if (window.telemetryLogger && typeof window.telemetryLogger.log === 'function') {
          window.telemetryLogger.log('TEXT_EDIT_CANCEL', ed.span ? ed.span.spanId : 'subspan',
            'Cancelled edit and restored original text', 'INFO', {}, 'inline_text_editor');
        }
      }
      // Guarantee no stray mask boxes or inputs remain anywhere on the page
      if (!this._isCommitting) {
        this._evictAllEditorElements();
      }
      try {
        const sel = window.getSelection();
        if (sel) sel.removeAllRanges();
      } catch (e) {}
    }

    syncInputBufferToState() {
      // No-op compatibility stub (live text is read directly from activeEditor.inputEl on commit)
    }

    /**
     * Measures text width in PDF points using a 2D canvas context
     */
    _measurePtWidth(text, styleObj) {
      if (!text) return 0;
      const sz = this.sanitizeMetric(styleObj.fontSize, 12);
      try {
        const c = document.createElement('canvas');
        const ctx = c.getContext('2d');
        if (ctx) {
          ctx.font = `${styleObj.isItalic ? 'italic ' : ''}${styleObj.isBold ? '700 ' : '400 '}${sz}px ${styleObj.fontCss || styleObj.fontFamily || 'Helvetica, Arial, sans-serif'}`;
          return ctx.measureText(text).width;
        }
      } catch (e) {}
      return text.length * sz * 0.55;
    }

    /**
     * Commits the active inline text edit surgically to the backend PyMuPDF engine.
     * - If nothing changed (same text, same formatting, not moved), simply cancels cleanly.
     * - If editing a single word/substring whose width fits or has no trailing suffix on the span,
     *   commits with isSubSpan:true & exactBbox:true so neighboring words are 100% untouched.
     * - If editing a word followed by suffix text and width changed noticeably, reconstructs
     *   [prefix, edited, suffix] runs over the parent span so the suffix reflows cleanly with zero overlap.
     */
    async commitActiveEditor() {
      if (this._activeCommitPromise) return this._activeCommitPromise;
      const editorInstance = this.activeEditor;
      if (!editorInstance) return;

      const {
        span, charStart, charEnd, originalSelectedText, originalFullText,
        subBbox, currentSubBbox, hasMoved, pageIndex, maskEl, inputEl, actionBarEl, editStyle
      } = editorInstance;

      const newSelectedText = this._getCleanEditorText(inputEl);

      const origStyle = {
        fontFamily: span.font || 'Helvetica',
        fontCss: this.getFontCSS(span),
        fontSize: this.sanitizeMetric(span.size, 12),
        color: span.color || '#000000',
        isBold: Boolean(span.isBold || (span.fontWeight && span.fontWeight >= 600)),
        isItalic: Boolean(span.isItalic || span.fontStyle === 'italic'),
        underline: Boolean(span.textDecoration && span.textDecoration.includes('underline')),
        strikethrough: Boolean(span.textDecoration && span.textDecoration.includes('line-through'))
      };

      const styleChanged = (
        editStyle.isBold !== origStyle.isBold ||
        editStyle.isItalic !== origStyle.isItalic ||
        editStyle.underline !== origStyle.underline ||
        editStyle.strikethrough !== origStyle.strikethrough ||
        Math.abs((editStyle.fontSize || 12) - (origStyle.fontSize || 12)) > 0.25 ||
        String(editStyle.color || '').toLowerCase() !== String(origStyle.color || '').toLowerCase() ||
        String(editStyle.fontFamily || '').toLowerCase() !== String(origStyle.fontFamily || '').toLowerCase() ||
        Boolean(editorInstance.userStyleOverrides && Object.keys(editorInstance.userStyleOverrides).length > 0)
      );

      // If user made no change at all, cancel cleanly without calling backend
      if (newSelectedText === originalSelectedText && !styleChanged && !hasMoved) {
        this.cancelActiveEditor();
        return;
      }

      // Direct commit path for newly inserted Fabric TextBox objects ("Insert Text" -> "Edit Text")
      if (editorInstance.fabricTextObj) {
        const fabObj = editorInstance.fabricTextObj;
        this.activeEditor = null;
        try { if (actionBarEl && actionBarEl.parentNode) actionBarEl.remove(); } catch (e) {}
        try { if (inputEl && inputEl.parentNode) inputEl.remove(); } catch (e) {}
        try { if (maskEl && maskEl.parentNode) maskEl.remove(); } catch (e) {}
        try {
          const pm = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
          const pageW = (pm && pm.width) ? pm.width : 612;
          const nextLeft = hasMoved ? currentSubBbox[0] : Number(fabObj.left || currentSubBbox[0]);
          const nextTop = hasMoved ? currentSubBbox[1] : Number(fabObj.top || currentSubBbox[1]);
          const maxAvailW = Math.max(120, (pageW - 36) - nextLeft);
          const estW = this._measurePtWidth(newSelectedText.split('\n')[0] || newSelectedText, editStyle) + 18;
          const targetW = Math.min(maxAvailW, Math.max(Number(fabObj.width || 120), estW));
          fabObj.set({
            text: newSelectedText,
            fontFamily: editStyle.fontFamily || fabObj.fontFamily || 'Helvetica',
            fontSize: this.sanitizeMetric(editStyle.fontSize, 14),
            fill: editStyle.color || fabObj.fill || '#000000',
            fontWeight: editStyle.isBold ? 'bold' : 'normal',
            fontStyle: editStyle.isItalic ? 'italic' : 'normal',
            underline: Boolean(editStyle.underline),
            linethrough: Boolean(editStyle.strikethrough),
            left: nextLeft,
            top: nextTop,
            width: targetW,
            visible: true
          });
          if (typeof fabObj.initDimensions === 'function') fabObj.initDimensions();
          fabObj.setCoords();
          if (pm && pm.fabricCanvas) pm.fabricCanvas.renderAll();
          if (typeof window.hasUnsavedChanges !== 'undefined') window.hasUnsavedChanges = true;
          if (typeof window.showToast === 'function') {
            window.showToast('Inserted text updated successfully!', 'success', 1800);
          }
        } catch (errFab) {
          console.error('Failed to update Fabric text box:', errFab);
        } finally {
          this._evictAllEditorElements();
        }
        return;
      }

      // Lock commit & detach activeEditor pointer so no double-commit can race.
      this._isCommitting = true;
      this.activeEditor = null;
      try { if (actionBarEl && actionBarEl.parentNode) actionBarEl.remove(); } catch (e) {}
      try {
        if (inputEl) {
          inputEl.contentEditable = 'false';
          inputEl.classList.add('inline-text-committing');
          inputEl.blur();
        }
      } catch (e) {}

      // Strip accidental -Bold / ,Bold suffixes when editStyle.isBold is
      const sanitizeFamForStyle = (fam, wantBold) => {
        let s = String(fam || 'Helvetica').trim();
        if (!wantBold) {
          s = s.replace(/[-_,]?(BoldItalic|BoldOblique|SemiBold|DemiBold|ExtraBold|Bold|Heavy|Black)\b/gi, '').replace(/[-_,]+$/g, '').trim() || 'Helvetica';
        }
        return s;
      };
      const cleanEditFontFam = sanitizeFamForStyle(editStyle.fontFamily, Boolean(editStyle.isBold));
      const cleanOrigFontFam = sanitizeFamForStyle(origStyle.fontFamily, Boolean(origStyle.isBold));

      this._activeCommitPromise = (async () => {
        try {
          const pageModel = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
          if (!pageModel || (!pageModel.sourcePdfBytes && !pageModel.serverDocId)) {
            throw new Error('Page model or source PDF bytes not found');
          }

          const prefix = originalFullText.slice(0, charStart);
          const suffix = originalFullText.slice(charEnd);
          const isFullSpan = (charStart === 0 && charEnd >= originalFullText.length);

          // Collect immediately adjacent same-line right-hand sibling spans so
          const origSpanBbox = span.originalBbox || span.bbox;
          const rightSiblings = [];
          if (!hasMoved && origSpanBbox && this.pageSpansCache && this.pageSpansCache[pageIndex]) {
            const cachedSpans = this.pageSpansCache[pageIndex].spans || [];
            const baseY = (span.origin && typeof span.origin[1] === 'number') ? span.origin[1] : origSpanBbox[3];
            const tolY = Math.max(2.5, origStyle.fontSize * 0.40);
            const candidates = cachedSpans
              .filter(s => s && s !== span && s.bbox && (s.text || '').trim().length > 0 &&
                s.spanId !== span.spanId &&
                s.bbox[0] >= origSpanBbox[2] - 2.5 &&
                Math.abs(((s.origin && typeof s.origin[1] === 'number') ? s.origin[1] : s.bbox[3]) - baseY) <= tolY)
              .sort((a, b) => a.bbox[0] - b.bbox[0]);
            let prevRight = origSpanBbox[2];
            const maxWordGap = Math.max(20.0, origStyle.fontSize * 2.2);
            const activeCont = editorInstance.activeContainer || null;
            const maxRightBound = (activeCont && typeof activeCont.containerRightX === 'number')
              ? (activeCont.containerRightX - 1.5)
              : Infinity;
            for (const sib of candidates) {
              if (sib.bbox[0] >= maxRightBound) break;
              const gap = sib.bbox[0] - prevRight;
              if (gap <= maxWordGap) {
                rightSiblings.push({ span: sib, gap });
                prevRight = Math.max(prevRight, sib.bbox[2]);
              } else {
                break;
              }
            }
          }

          const origSubW = Math.max(2, subBbox[2] - subBbox[0]);
          const newSubW = this._measurePtWidth(newSelectedText, editStyle);
          const widthChanged = Math.abs(newSubW - origSubW) > 0.5 || newSelectedText.length === 0;
          const needsSiblingReflow = !hasMoved && (
            (!isFullSpan && suffix.trim().length > 0 && widthChanged) ||
            (rightSiblings.length > 0 && widthChanged)
          );

          // Helper to merge consecutive runs with identical font/size/style so
          const mergeIdenticalRuns = (rawRuns) => {
            const merged = [];
            for (const r of rawRuns) {
              if (!r || !r.text) continue;
              const prev = merged[merged.length - 1];
              const sameStyle = prev &&
                String(prev.fontFamily || '').toLowerCase() === String(r.fontFamily || '').toLowerCase() &&
                Math.abs((prev.fontSize || 12) - (r.fontSize || 12)) < 0.05 &&
                String(prev.color || '').toLowerCase() === String(r.color || '').toLowerCase() &&
                Boolean(prev.isBold) === Boolean(r.isBold) &&
                Boolean(prev.isItalic) === Boolean(r.isItalic) &&
                Boolean(prev.underline) === Boolean(r.underline) &&
                Boolean(prev.strikethrough) === Boolean(r.strikethrough);
              if (sameStyle) {
                // Prevent accidental double space at edit join boundary
                if (prev.text.endsWith(' ') && r.text.startsWith(' ')) {
                  prev.text += r.text.slice(1);
                } else {
                  prev.text += r.text;
                }
              } else {
                const clone = { ...r, letterSpacing: 0, wordSpacing: 0 };
                if (prev && prev.text.endsWith(' ') && clone.text.startsWith(' ')) {
                  clone.text = clone.text.slice(1);
                }
                if (clone.text) merged.push(clone);
              }
            }
            return merged;
          };

          // Extract per-run colors & inline formatting from rich editor
          const extractedAllRuns = mergeIdenticalRuns(
            this._extractRichRunsFromEditorEl(inputEl, editStyle, sanitizeFamForStyle, editorInstance.zoom)
          );
          const richEditedRuns = (editorInstance.hasRichMultiStyle || this._hasMultiStyleRuns(extractedAllRuns) || extractedAllRuns.length > 0)
            ? extractedAllRuns
            : null;

          let updateEntry;
          let fullUpdatedText;

          if (needsSiblingReflow) {
            // Reconstruct the parent span (+ any contiguous same-line right
            let cleanNewSel = newSelectedText;
            let cleanSuffix = suffix;
            if (cleanNewSel.length === 0 && prefix.endsWith(' ') && cleanSuffix.startsWith(' ')) {
              cleanSuffix = cleanSuffix.slice(1);
            } else if (prefix.endsWith(' ') && cleanNewSel.startsWith(' ')) {
              cleanNewSel = cleanNewSel.slice(1);
            }
            if (cleanNewSel.endsWith(' ') && cleanSuffix.startsWith(' ')) {
              cleanSuffix = cleanSuffix.slice(1);
            }

            const rawRuns = [];
            if (prefix.length > 0) {
              rawRuns.push({
                text: prefix,
                fontFamily: cleanOrigFontFam,
                fontSize: origStyle.fontSize,
                color: origStyle.color,
                isBold: Boolean(origStyle.isBold),
                isItalic: Boolean(origStyle.isItalic),
                underline: origStyle.underline,
                strikethrough: origStyle.strikethrough,
                letterSpacing: 0,
                wordSpacing: 0
              });
            }
            if (richEditedRuns && richEditedRuns.length > 0) {
              rawRuns.push(...richEditedRuns);
            } else if (cleanNewSel.length > 0) {
              rawRuns.push({
                text: cleanNewSel,
                fontFamily: cleanEditFontFam,
                fontSize: editStyle.fontSize,
                color: editStyle.color,
                isBold: Boolean(editStyle.isBold),
                isItalic: Boolean(editStyle.isItalic),
                underline: editStyle.underline,
                strikethrough: editStyle.strikethrough,
                letterSpacing: 0,
                wordSpacing: 0
              });
            }
            if (cleanSuffix.length > 0) {
              const sufStyle = span._multiSpanLast ? this._buildRichRunFromSpan(span._multiSpanLast, cleanSuffix) : null;
              rawRuns.push({
                text: cleanSuffix,
                fontFamily: sufStyle ? sanitizeFamForStyle(sufStyle.fontFamily, sufStyle.isBold) : cleanOrigFontFam,
                fontSize: sufStyle ? sufStyle.fontSize : origStyle.fontSize,
                color: sufStyle ? sufStyle.color : origStyle.color,
                isBold: sufStyle ? Boolean(sufStyle.isBold) : Boolean(origStyle.isBold),
                isItalic: sufStyle ? Boolean(sufStyle.isItalic) : Boolean(origStyle.isItalic),
                underline: sufStyle ? sufStyle.underline : origStyle.underline,
                strikethrough: sufStyle ? sufStyle.strikethrough : origStyle.strikethrough,
                letterSpacing: 0,
                wordSpacing: 0
              });
            }

            // Append contiguous same-line right-hand sibling spans cleanly with
            let unionX0 = origSpanBbox[0], unionY0 = origSpanBbox[1], unionX1 = origSpanBbox[2], unionY1 = origSpanBbox[3];
            for (const item of rightSiblings) {
              const sib = item.span;
              const sibTxt = String(sib.text || '');
              if (!sibTxt) continue;
              const lastRun = rawRuns[rawRuns.length - 1];
              const lastEndsSp = lastRun && /\s$/.test(lastRun.text);
              const sibStartsSp = /^\s/.test(sibTxt);
              const needsSp = !lastEndsSp && !sibStartsSp && item.gap > Math.max(1.2, origStyle.fontSize * 0.12);
              const sibBold = Boolean(sib.isBold || (sib.fontWeight && sib.fontWeight >= 600));
              const sibItalic = Boolean(sib.isItalic || sib.fontStyle === 'italic');
              rawRuns.push({
                text: (needsSp ? ' ' : '') + sibTxt,
                fontFamily: sanitizeFamForStyle(sib.font || cleanOrigFontFam, sibBold),
                fontSize: this.sanitizeMetric(sib.size, origStyle.fontSize),
                color: sib.color || origStyle.color,
                isBold: sibBold,
                isItalic: sibItalic,
                underline: Boolean(sib.textDecoration && sib.textDecoration.includes('underline')),
                strikethrough: Boolean(sib.textDecoration && sib.textDecoration.includes('line-through')),
                letterSpacing: 0,
                wordSpacing: 0
              });
              unionX0 = Math.min(unionX0, sib.bbox[0]);
              unionY0 = Math.min(unionY0, sib.bbox[1]);
              unionX1 = Math.max(unionX1, sib.bbox[2]);
              unionY1 = Math.max(unionY1, sib.bbox[3]);
            }

            const runs = mergeIdenticalRuns(rawRuns);
            fullUpdatedText = runs.map(r => r.text).join('');
            const origSpanOrigin = span.origin || [unionX0, unionY1 - origStyle.fontSize * 0.2];
            updateEntry = {
              pageIndex: pageModel.originalPageIndex !== undefined ? pageModel.originalPageIndex : pageIndex,
              spanId: span.spanId || span.structuralPathId || '',
              blockId: span.blockId || '',
              isBlock: false,
              isSubSpan: false,
              exactBbox: false,
              isOcrHidden: Boolean(span.isOcrHidden),
              originalText: originalFullText,
              newText: fullUpdatedText,
              runs,
              chunks: runs,
              originalBbox: [unionX0, unionY0, unionX1, unionY1],
              bbox: [unionX0, unionY0, unionX1, unionY1],
              origin: [...origSpanOrigin],
              origSize: origStyle.fontSize,
              size: editStyle.fontSize,
              fontSize: editStyle.fontSize,
              sizePt: editStyle.fontSize,
              font: cleanEditFontFam,
              color: editStyle.color,
              isBold: Boolean(editStyle.isBold),
              isItalic: Boolean(editStyle.isItalic),
              underline: editStyle.underline,
              strikethrough: editStyle.strikethrough,
              pullUpOnEmpty: true,
              autoGrowContainer: Boolean(editorInstance.autoGrowContainer !== false),
              boxSymmetryMode: editorInstance.boxSymmetryMode || this._preferredBoxSymmetryMode || 'row'
            };
          } else {
            // Surgical exact word / sub-span replacement
            fullUpdatedText = prefix + newSelectedText + suffix;
            const baselineOffset = (span.origin && span.bbox)
              ? (span.origin[1] - span.bbox[1])
              : (editStyle.fontSize * 0.82);
            const targetOrigin = [
              currentSubBbox[0],
              currentSubBbox[1] + baselineOffset
            ];
            const runs = (richEditedRuns && richEditedRuns.length > 0)
              ? richEditedRuns
              : (newSelectedText.length > 0 ? [{
                  text: newSelectedText,
                  fontFamily: cleanEditFontFam,
                  fontSize: editStyle.fontSize,
                  color: editStyle.color,
                  isBold: Boolean(editStyle.isBold),
                  isItalic: Boolean(editStyle.isItalic),
                  underline: editStyle.underline,
                  strikethrough: editStyle.strikethrough,
                  letterSpacing: 0,
                  wordSpacing: 0
                }] : []);

            const isMultiBlock = Boolean(span._isMultiLineBlock);
            updateEntry = {
              pageIndex: pageModel.originalPageIndex !== undefined ? pageModel.originalPageIndex : pageIndex,
              spanId: span.spanId || span.structuralPathId || '',
              blockId: span.blockId || '',
              isBlock: isMultiBlock,
              isSubSpan: !isMultiBlock,
              exactBbox: !isMultiBlock,
              hasMoved: Boolean(hasMoved),
              charStart,
              charEnd,
              originalFullText,
              parentSpanBbox: span.bbox ? [...span.bbox] : [...subBbox],
              redactBboxes: isMultiBlock && Array.isArray(span._coveredBboxes) ? span._coveredBboxes : undefined,
              isOcrHidden: Boolean(span.isOcrHidden),
              originalText: originalSelectedText,
              newText: newSelectedText,
              runs,
              chunks: runs,
              originalBbox: [...subBbox],
              bbox: [...currentSubBbox],
              origin: targetOrigin,
              origSize: origStyle.fontSize,
              size: editStyle.fontSize,
              fontSize: editStyle.fontSize,
              sizePt: editStyle.fontSize,
              font: cleanEditFontFam,
              color: editStyle.color,
              isBold: Boolean(editStyle.isBold),
              isItalic: Boolean(editStyle.isItalic),
              underline: editStyle.underline,
              strikethrough: editStyle.strikethrough,
              pullUpOnEmpty: true,
              autoGrowContainer: Boolean(editorInstance.autoGrowContainer !== false),
              boxSymmetryMode: editorInstance.boxSymmetryMode || this._preferredBoxSymmetryMode || 'row'
            };
          }

          // Streaming Mode: zero binary snapshot in browser heap Use
          const _smmCmt = window.StreamingMemoryManager;
          const _useStreamingUndo = Boolean(_smmCmt && _smmCmt.isStreamingEnabled() && _smmCmt.activeServerDocId && pageModel && pageModel.pageUid && !(window.engine && window.engine.docSecurity && window.engine.docSecurity.currentPassword));
          let actionMemento = null;
          if (_useStreamingUndo) {
            if (typeof window.recordAction === 'function') {
              actionMemento = {
                type: 'server_doc_rev',
                docId: _smmCmt.activeServerDocId,
                pageIndex,
                pageUid: pageModel.pageUid,
                targetPathId: span.structuralPathId || span.spanId || '',
                prevData: { text: originalSelectedText },
                newData: { text: newSelectedText },
                label: 'Edit Text'
              };
              window.recordAction(actionMemento);
            }
          } else {
            let prePdfBytes = pageModel.sourcePdfBytes ? pageModel.sourcePdfBytes.slice(0) : null;
            if (window.engine && window.engine.pages && window.engine.pages.length > 1
                && typeof window.engine.extractSinglePageBytes === 'function') {
              try {
                const preSlice = await window.engine.extractSinglePageBytes(pageIndex);
                if (preSlice) prePdfBytes = preSlice.slice(0);
              } catch (_) {}
            }
            if (!prePdfBytes && window.engine && typeof window.engine.getSynchronizedPdfBytes === 'function') {
              try {
                const syncBuf = await window.engine.getSynchronizedPdfBytes();
                if (syncBuf) prePdfBytes = syncBuf.slice(0);
              } catch (_) {}
            }
            if (typeof window.recordAction === 'function') {
              actionMemento = {
                type: 'inline_text_edit',
                pageIndex,
                targetPathId: span.structuralPathId || span.spanId || '',
                span,
                prevPdfBytes: prePdfBytes,
                prevData: { text: originalSelectedText },
                newData: { text: newSelectedText }
              };
              window.recordAction(actionMemento);
            }
          }

          await this._sendTextEditToBackend(pageIndex, pageModel, updateEntry, maskEl, actionMemento, inputEl);
        } catch (err) {
          console.error('Failed to commit text edit:', err);
          const errMsg = (err && err.message) ? err.message : String(err || 'Unknown Edit Text error');
          try {
            if (typeof window.logServerAction === 'function') {
              window.logServerAction('TEXT_EDIT_FAILED', `Failed to apply Edit Text on Page ${pageIndex + 1}: ${errMsg}`, 'ERROR', 'inline_text_editor');
            }
          } catch (_) {}
          try {
            if (typeof window.dispatchSessionAction === 'function') {
              window.dispatchSessionAction('TEXT_EDIT_FAILED', `Edit Text failed on Page ${pageIndex + 1}: ${errMsg}`, pageIndex);
            }
          } catch (_) {}
          if (inputEl && inputEl.parentNode) {
            try { inputEl.remove(); } catch (e) {}
          }
          if (maskEl && maskEl.parentNode) {
            try { maskEl.remove(); } catch (e) {}
          }
          if (typeof window.showToast === 'function') {
            window.showToast('Failed to save text edit: ' + errMsg, 'error', 4500);
          }
        } finally {
          this.activeEditor = null;
          this._isCommitting = false;
          this._activeCommitPromise = null;
          this._evictAllEditorElements();
        }
      })();

      return this._activeCommitPromise;
    }

    async _sendTextEditToBackend(pageIndex, pageModel, updateEntry, maskEl, actionMemento, inputEl = null) {
      if (typeof window.showToast === 'function') {
        window.showToast('Applying text edit...', 'info', 1400);
      }

      const password = (window.engine && window.engine.docSecurity && window.engine.docSecurity.currentPassword) || null;
      const apiUrl = (typeof window._getApiEndpoint === 'function')
        ? window._getApiEndpoint('/api/save-text-edit')
        : '/api/save-text-edit';

      // Zero-Base64 Delta Fast Path + Disk-Backed Server Undo
      const smm = window.StreamingMemoryManager;
      if (smm && smm.isStreamingEnabled() && smm.activeServerDocId && pageModel && pageModel.pageUid && !password) {
        const deltaPayload = {
          ...updateEntry,
          docId: smm.activeServerDocId,
          pageUid: pageModel.pageUid,
          pageIndex,
          password,
          updates: [{ ...updateEntry, pageIndex }]
        };
        const deltaHeaders = { 'Content-Type': 'application/json' };
        if (window._sessionToken) deltaHeaders['X-Session-Token'] = window._sessionToken;
        let data = null;
        for (let attempt = 0; attempt < 2; attempt++) {
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: deltaHeaders,
            body: JSON.stringify(deltaPayload)
          });
          if ((res.status === 429 || res.status === 503) && attempt === 0) {
            await new Promise(r => setTimeout(r, 900));
            continue;
          }
          data = await this._parseJsonResponseSafe(res, `saving streaming text edit on Page ${pageIndex + 1}`);
          if (!res.ok || !data || !data.success) {
            throw new Error((data && data.error) || `Server error (${res.status}) while saving text edit`);
          }
          break;
        }

        const affectedIndices = await smm.applyServerDeltaPages(window.engine, data);
        if (typeof window.hasUnsavedChanges !== 'undefined') window.hasUnsavedChanges = true;

        const affectedZeroIdx = new Set([pageIndex, ...affectedIndices]);
        for (const zIdx of affectedZeroIdx) {
          delete this.pageSpansCache[zIdx];
          if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
            window.useEditorStore.clearPageBaselineAndMutations(zIdx);
          }
        }
        const reflowStats = (data && data.reflowStats) || {};
        const overflowAdded = Number(reflowStats.overflowPagesAdded || 0);

        if (actionMemento) {
          actionMemento.type = 'server_doc_rev';
          actionMemento.docId = data.docId;
          actionMemento.rev = data.rev;
          actionMemento.affectedPageUids = data.affectedPageUids || [pageModel.pageUid];
          actionMemento.prevPdfBytes = null;
          actionMemento.newPdfBytes = null;
        }

        if (overflowAdded > 0 && typeof window.renderAllPages === 'function') {
          await window.renderAllPages(true);
        } else if (typeof window.renderSinglePage === 'function') {
          for (const zIdx of affectedZeroIdx) {
            await window.renderSinglePage(zIdx);
          }
        } else if (typeof window.renderAllPages === 'function') {
          await window.renderAllPages(true);
        }
        if (typeof window.renderThumbnails === 'function') window.renderThumbnails();

        if (maskEl && maskEl.parentNode) {
          try { maskEl.remove(); } catch (_) {}
        }
        if (inputEl && inputEl.parentNode) {
          try { inputEl.remove(); } catch (_) {}
        }
        if (this.isActive && window.engine && window.engine.pages) {
          const z = (typeof window.currentZoom === 'number' && window.currentZoom > 0) ? window.currentZoom : 1.0;
          for (const zIdx of affectedZeroIdx) {
            if (window.engine.pages[zIdx]) {
              await this.renderPageOverlay(window.engine.pages[zIdx], zIdx, z);
            }
          }
        }
        const rs = data && data.reflowStats ? data.reflowStats : {};
        let toastMsg = 'Text updated cleanly';
        let auditDetail = `Edited text on Page ${pageIndex + 1}`;
        if (rs.tableRowExpanded) {
          toastMsg = `Table row expanded (+${Math.round(rs.tableRowDeltaY || 0)}pt) cleanly`;
          auditDetail = `Edited table cell & expanded row (+${Math.round(rs.tableRowDeltaY || 0)}pt) on Page ${pageIndex + 1}`;
        } else if (rs.boxExpanded) {
          const nRes = Number(rs.boxesResized || 1);
          toastMsg = nRes > 1
            ? `Resized ${nRes} symmetric boxes (+${Math.round(rs.boxDeltaY || 0)}pt)`
            : `Box expanded (+${Math.round(rs.boxDeltaY || 0)}pt) cleanly`;
          auditDetail = nRes > 1
            ? `Edited text & resized ${nRes} symmetric boxes (+${Math.round(rs.boxDeltaY || 0)}pt) on Page ${pageIndex + 1}`
            : `Edited text & expanded box (+${Math.round(rs.boxDeltaY || 0)}pt) on Page ${pageIndex + 1}`;
        }
        try {
          if (typeof window.logServerAction === 'function') {
            window.logServerAction('TEXT_EDIT_APPLY', auditDetail, 'SUCCESS', 'inline_text_editor');
          }
          if (typeof window.dispatchSessionAction === 'function') {
            window.dispatchSessionAction('TEXT_EDIT_APPLY', auditDetail, pageIndex);
          }
        } catch (_) {}
        if (typeof window.showToast === 'function') {
          window.showToast(toastMsg, 'success', 2200);
        }
        return data;
      }

      const postEditRequest = async (pdfBuf, reqEntry, isSinglePage) => {
        const b64Pdf = this.arrayBufferToBase64(pdfBuf);
        const payload = {
          ...reqEntry,
          pdfBase64: b64Pdf,
          password,
          singlePageMode: Boolean(isSinglePage),
          updates: [reqEntry]
        };
        let respData = null;
        for (let attempt = 0; attempt < 2; attempt++) {
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
          });
          if ((res.status === 429 || res.status === 503) && attempt === 0) {
            await new Promise(r => setTimeout(r, 900));
            continue;
          }
          respData = await this._parseJsonResponseSafe(res, `saving text edit on Page ${pageIndex + 1}`);
          if (!res.ok) {
            throw new Error((respData && respData.error) || `Server error (${res.status}) while saving text edit`);
          }
          break;
        }
        return respData;
      };

      // Option A — Stateless Single-Page Transfer: send ONLY the single
      let usedSinglePage = false;
      let data = null;
      const canSinglePage = !password && window.engine && window.engine.pages && window.engine.pages.length > 1
        && typeof window.engine.extractSinglePageBytes === 'function';

      if (canSinglePage) {
        const singleBuf = await window.engine.extractSinglePageBytes(pageIndex);
        if (singleBuf) {
          const singleEntry = { ...updateEntry, pageIndex: 0 };
          data = await postEditRequest(singleBuf, singleEntry, true);
          if (data && data.needsMultiPageReflow) {
            data = null; // Fall through transparently to full-document multi-page cascade!
          } else {
            usedSinglePage = true;
          }
        }
      }

      if (!data) {
        let fullBuf = null;
        if (window.engine && typeof window.engine.getSynchronizedPdfBytes === 'function') {
          fullBuf = await window.engine.getSynchronizedPdfBytes();
        }
        if (!fullBuf) fullBuf = pageModel.sourcePdfBytes;
        const fullEntry = { ...updateEntry, pageIndex };
        if (actionMemento && actionMemento.type === 'inline_text_edit' && fullBuf) {
          actionMemento.prevPdfBytes = fullBuf.slice(0);
        }
        data = await postEditRequest(fullBuf, fullEntry, false);
        usedSinglePage = false;
      }

      const b64 = data && (data.updatedPdfBase64 || data.pdf_base64);
      if (!data || !data.success || !b64) {
        throw new Error((data && data.error) || 'Server error while saving text edit');
      }

      const binaryStr = atob(b64);
      const newBytes = new Uint8Array(binaryStr.length);
      for (let i = 0; i < binaryStr.length; i++) {
        newBytes[i] = binaryStr.charCodeAt(i);
      }

      if (usedSinglePage && typeof window.engine.applySinglePageMutation === 'function') {
        await window.engine.applySinglePageMutation(pageIndex, newBytes.buffer);
      } else if (typeof window.engine.applyNewPdfBytes === 'function') {
        await window.engine.applyNewPdfBytes(newBytes.buffer, pageIndex);
      } else {
        pageModel.sourcePdfBytes = newBytes.buffer;
      }

      if (actionMemento && actionMemento.type === 'inline_text_edit') {
        actionMemento.isSinglePage = usedSinglePage;
        actionMemento.newPdfBytes = newBytes.buffer.slice(0);
      }

      if (typeof window.hasUnsavedChanges !== 'undefined') {
        window.hasUnsavedChanges = true;
      }

      // Refresh extracted spans & re-render ALL affected pages
      const reflowStats = (data && data.reflowStats) || {};
      const shiftedPages1Based = (!usedSinglePage && Array.isArray(reflowStats.pagesShifted)) ? reflowStats.pagesShifted : [];
      const overflowAdded = (!usedSinglePage) ? Number(reflowStats.overflowPagesAdded || 0) : 0;
      const affectedZeroIdx = new Set([pageIndex]);
      for (const p1 of shiftedPages1Based) {
        const zIdx = Number(p1) - 1;
        if (!isNaN(zIdx) && zIdx >= 0) affectedZeroIdx.add(zIdx);
      }

      for (const idx of affectedZeroIdx) {
        delete this.pageSpansCache[idx];
        if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
          window.useEditorStore.clearPageBaselineAndMutations(idx);
        }
      }

      if (!usedSinglePage && (overflowAdded > 0 || (data.pageCount && window.engine && window.engine.pages && data.pageCount !== window.engine.pages.length))) {
        if (typeof window.engine.loadPDF === 'function') {
          await window.engine.loadPDF(newBytes.buffer);
        }
        if (typeof window.renderAllPages === 'function') {
          await window.renderAllPages(true);
        }
      } else {
        for (const idx of affectedZeroIdx) {
          const pm = window.engine && window.engine.pages ? window.engine.pages[idx] : null;
          const wrap = pm ? (pm.pageElement || document.getElementById(`wrapper_${pm.id}`)) : null;
          if (wrap) {
            wrap._renderedZoom = null;
            wrap._renderedRotation = null;
          }
          if (typeof window.renderSinglePage === 'function') {
            await window.renderSinglePage(idx);
          }
        }
        if (typeof window.renderSinglePage !== 'function' && typeof window.renderAllPages === 'function') {
          await window.renderAllPages(true);
        }
      }
      if (!usedSinglePage && typeof window.renderThumbnails === 'function') {
        window.renderThumbnails();
      }

      if (inputEl && inputEl.parentNode) {
        try { inputEl.remove(); } catch (e) {}
      }
      if (maskEl && maskEl.parentNode) {
        try { maskEl.remove(); } catch (e) {}
      }
      try {
        const fbDetail = reflowStats.tableRowExpanded
          ? `Edited table cell & expanded row (+${Math.round(reflowStats.tableRowDeltaY || 0)}pt) on Page ${pageIndex + 1}`
          : (reflowStats.boxExpanded
            ? `Edited text & resized ${Number(reflowStats.boxesResized || 1)} box(es) (+${Math.round(reflowStats.boxDeltaY || 0)}pt) on Page ${pageIndex + 1}`
            : `Edited text on Page ${pageIndex + 1}`);
        if (typeof window.logServerAction === 'function') {
          window.logServerAction('TEXT_EDIT_APPLY', fbDetail, 'SUCCESS', 'inline_text_editor');
        }
        if (typeof window.dispatchSessionAction === 'function') {
          window.dispatchSessionAction('TEXT_EDIT_APPLY', fbDetail, pageIndex);
        }
      } catch (_) {}

      // Refresh Edit Text overlay spans cleanly in background for all
      if (this.isActive) {
        for (const idx of affectedZeroIdx) {
          const pm = window.engine && window.engine.pages ? window.engine.pages[idx] : null;
          if (pm) {
            this.renderPageOverlay(pm, idx, this.currentZoom || window.currentZoom || 1).catch(() => {});
          }
        }
      }

      if (typeof window.showToast === 'function') {
        window.showToast('Text updated successfully!', 'success', 2000);
      }
    }

    /**
     * Synchronously rescales line boxes, runs, span boxes, and any active editor on zoom changes
     */
    updatePageZoom(pageModel, pageIndex, zoom) {
      this.currentZoom = zoom;
      const pageWrapper = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);
      if (!pageWrapper) return;

      const overlay = pageWrapper.querySelector('.inline-text-overlay-layer');
      if (!overlay) return;

      const style = window.getComputedStyle(pageWrapper);
      const padLeft = parseFloat(style.paddingLeft) || 0;
      const padTop = parseFloat(style.paddingTop) || 0;

      overlay.querySelectorAll('.inline-text-line-box').forEach(lineBox => {
        const firstRun = lineBox.querySelector('.inline-text-run');
        const bbox = (lineBox._lineData && lineBox._lineData.bbox) || (firstRun && firstRun._spanData && firstRun._spanData.bbox);
        if (!bbox) return;
        const [lb0, lb1, lb2, lb3] = bbox;
        lineBox.style.left = `${Math.round(lb0 * zoom) + padLeft}px`;
        lineBox.style.top = `${Math.round(lb1 * zoom) + padTop}px`;
        lineBox.style.width = `${Math.max(4, Math.round((lb2 - lb0) * zoom))}px`;
        lineBox.style.height = `${Math.max(6, Math.round((lb3 - lb1) * zoom))}px`;
        lineBox.style.lineHeight = `${Math.max(6, Math.round((lb3 - lb1) * zoom))}px`;

        lineBox.querySelectorAll('.inline-text-run').forEach(runSpan => {
          const sp = runSpan._spanData;
          if (!sp) return;
          runSpan.style.fontSize = `${(this.sanitizeMetric(sp.size, 12) * zoom).toFixed(2)}px`;
          if (sp.letterSpacing) runSpan.style.letterSpacing = `${(sp.letterSpacing * zoom).toFixed(3)}px`;
          if (sp.wordSpacing) runSpan.style.wordSpacing = `${(sp.wordSpacing * zoom).toFixed(3)}px`;
        });
      });

      overlay.querySelectorAll('.inline-text-span-box').forEach(spanBox => {
        if (spanBox._spanData) {
          this.applySpanStyles(spanBox, spanBox._spanData, zoom, pageWrapper);
          const run = spanBox.querySelector('.inline-text-run');
          if (run) {
            run.style.fontSize = `${(this.sanitizeMetric(spanBox._spanData.size, 12) * zoom).toFixed(2)}px`;
          }
        }
      });

      if (this.activeEditor && this.activeEditor.pageIndex === pageIndex) {
        const ed = this.activeEditor;
        ed.zoom = zoom;
        const [bx0, by0, bx1, by1] = ed.currentSubBbox;
        const l = Math.round(bx0 * zoom) + padLeft;
        const t = Math.round(by0 * zoom) + padTop;
        const w = Math.max(18, Math.round((bx1 - bx0) * zoom));
        const h = Math.max(14, Math.round((by1 - by0) * zoom));
        const fs = Math.max(8, Math.round((ed.editStyle.fontSize || 12) * zoom * 100) / 100);

        if (ed.maskEl) {
          ed.maskEl.style.left = `${Math.max(0, l - 1)}px`;
          ed.maskEl.style.top = `${Math.max(0, t - 1)}px`;
          ed.maskEl.style.width = `${w + 2}px`;
          ed.maskEl.style.height = `${h + 2}px`;
        }
        if (ed.inputEl) {
          ed.inputEl.style.left = `${l}px`;
          ed.inputEl.style.top = `${t}px`;
          ed.inputEl.style.minWidth = `${w}px`;
          ed.inputEl.style.minHeight = `${h}px`;
          ed.inputEl.style.fontSize = `${fs}px`;
          ed.inputEl.style.lineHeight = `${h}px`;
        }
        if (ed.actionBarEl) {
          ed.actionBarEl.style.left = `${Math.max(4, l)}px`;
          ed.actionBarEl.style.top = `${t >= 30 ? (t - 28) : (t + h + 4)}px`;
        }
      }
    }

    applySpanStyles(el, span, zoom, pageWrapper) {
      let padLeft = 0, padTop = 0;
      if (pageWrapper) {
        const style = window.getComputedStyle(pageWrapper);
        padLeft = parseFloat(style.paddingLeft) || 0;
        padTop = parseFloat(style.paddingTop) || 0;
      }
      const l = Math.round(span.bbox[0] * zoom) + padLeft;
      const t = Math.round(span.bbox[1] * zoom) + padTop;
      const w = Math.round((span.bbox[2] - span.bbox[0]) * zoom);
      const h = Math.round((span.bbox[3] - span.bbox[1]) * zoom);

      el.style.left = `${l}px`;
      el.style.top = `${t}px`;
      el.style.width = `${Math.max(4, w)}px`;
      el.style.height = `${Math.max(6, h)}px`;
      el.style.cursor = 'text';
      el.style.zIndex = '105';
    }

    promptFontFallback(message) {
      return new Promise((resolve) => {
        const modal = document.getElementById('modal-font-fallback');
        const msgEl = document.getElementById('font-fallback-message');
        const btnYes = document.getElementById('btn-font-fallback-yes');
        const btnNo = document.getElementById('btn-font-fallback-no');
        const btnClose = document.getElementById('btn-font-fallback-close');

        if (!modal || !btnYes || !btnNo) {
          resolve(window.confirm(message));
          return;
        }

        if (msgEl) msgEl.textContent = message;
        modal.style.display = 'flex';
        modal.classList.add('active');

        const cleanup = () => {
          modal.classList.remove('active');
          modal.style.display = 'none';
          btnYes.removeEventListener('click', onYes);
          btnNo.removeEventListener('click', onNo);
          if (btnClose) btnClose.removeEventListener('click', onNo);
          document.removeEventListener('keydown', onKeyDown, true);
        };

        const onYes = () => { cleanup(); resolve(true); };
        const onNo = () => { cleanup(); resolve(false); };
        const onKeyDown = (e) => {
          if (e.key === 'Escape') {
            e.preventDefault();
            e.stopPropagation();
            onNo();
          }
        };

        btnYes.addEventListener('click', onYes);
        btnNo.addEventListener('click', onNo);
        if (btnClose) btnClose.addEventListener('click', onNo);
        document.addEventListener('keydown', onKeyDown, true);
      });
    }

    async verifyAndPrepareFont(target) {
      const span = (target && target.spans && target.spans[0]) ? target.spans[0] : target;
      if (!span) return { proceed: true };

      const fontName = span._userFont || span.font || 'Helvetica';
      const fontSize = span._userSize || span.size || 12;
      const isBold = Boolean(span._userBold !== undefined ? span._userBold : span.isBold);
      const isItalic = Boolean(span._userItalic !== undefined ? span._userItalic : span.isItalic);

      const cacheKey = `${fontName}_${Math.round(fontSize)}_${isBold}_${isItalic}`.toLowerCase();
      if (this._fontCheckCache[cacheKey]) {
        return this._fontCheckCache[cacheKey];
      }

      const cleanBase = String(fontName).split('+').pop().toLowerCase();
      if (/^(helv|helvetica|arial|times|courier|cour|liberation|carlito|calibri|segoe|tahoma|verdana|georgia|cambria|noto|nirmala|mangal|lohit|devanagari|kokila|aparajita)/.test(cleanBase)) {
        const res = { proceed: true, resolvedFontName: fontName };
        this._fontCheckCache[cacheKey] = res;
        return res;
      }

      try {
        const endpoint = (typeof window._getApiEndpoint === 'function')
          ? window._getApiEndpoint('/api/check-font')
          : '/api/check-font';

        const resp = await fetch(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ font: fontName, size: fontSize, isBold, isItalic })
        });
        if (!resp.ok) return { proceed: true, resolvedFontName: fontName };
        const info = await resp.json();

        if (info.available) {
          if (info.fontUrl && window.FontFace) {
            const safeFam = `pdf-font-${cleanBase.replace(/[^a-z0-9_-]/g, '')}`;
            if (!this.loadedFontFaces.has(safeFam)) {
              try {
                const resolvedFontUrl = (typeof window._getApiEndpoint === 'function')
                  ? window._getApiEndpoint(info.fontUrl)
                  : info.fontUrl;
                const face = new FontFace(safeFam, `url("${resolvedFontUrl}")`);
                await face.load();
                document.fonts.add(face);
                this.loadedFontFaces.add(safeFam);
              } catch (e) {}
            }
          }
          const res = { proceed: true, resolvedFontName: info.font || fontName };
          this._fontCheckCache[cacheKey] = res;
          return res;
        }

        // Font not found locally or via download — prompt fallback cleanly
        const accepted = await this.promptFontFallback(
          info.message || `Font "${fontName}" is unavailable. Use "${info.nearestFont || 'Arial'}" instead?`
        );
        if (!accepted) return { proceed: false };
        const res = {
          proceed: true,
          resolvedFontName: info.nearestFont || 'Arial',
          resolvedCss: `"${info.nearestFont || 'Arial'}", Helvetica, Arial, sans-serif`
        };
        this._fontCheckCache[cacheKey] = res;
        return res;
      } catch (e) {
        return { proceed: true, resolvedFontName: fontName };
      }
    }

    async refreshFromLedger(pageIndex) {
      if (typeof pageIndex !== 'number' || pageIndex < 0) return;
      const pageModel = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
      if (!pageModel) return;
      delete this.pageSpansCache[pageIndex];
      await this.fetchPageSpans(pageIndex, pageModel);
      if (this.isActive) {
        await this.renderPageOverlay(pageModel, pageIndex, this.currentZoom || window.currentZoom || 1);
      }
    }

    clearPageCache(pageIndex) {
      if (pageIndex !== undefined && pageIndex !== null) {
        delete this.pageSpansCache[pageIndex];
        if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
          window.useEditorStore.clearPageBaselineAndMutations(pageIndex);
        }
      } else {
        this.pageSpansCache = {};
        if (window.useEditorStore && typeof window.useEditorStore.clearAllBaselinesAndMutations === 'function') {
          window.useEditorStore.clearAllBaselinesAndMutations();
        }
      }
    }

    // Word-Style Flow, Alignment & Keep-With-Next Controls (Items 5–8)

    hasActiveOrTargetedLine() {
      if (this.activeEditor && !this.activeEditor.fabricTextObj) return true;
      if (this.isActive && (this.hoveredLine || this.lastFocusedLine)) return true;
      return false;
    }

    getTargetLineContext() {
      if (this.activeEditor && !this.activeEditor.fabricTextObj) {
        const ed = this.activeEditor;
        const lb = (ed.span && ed.span.bbox) ? [...ed.span.bbox] : [...ed.currentSubBbox];
        return {
          pageIndex: ed.pageIndex,
          span: ed.span,
          lineBbox: lb,
          fromActiveEditor: true
        };
      }
      if (this.hoveredLine && this.hoveredLine.lineBbox) {
        return { ...this.hoveredLine, fromActiveEditor: false };
      }
      if (this.lastFocusedLine && this.lastFocusedLine.lineBbox) {
        return { ...this.lastFocusedLine, fromActiveEditor: false };
      }
      const fallbackIdx = (typeof window.activePageIndex === 'number' && window.activePageIndex >= 0) ? window.activePageIndex : 0;
      return { pageIndex: fallbackIdx, span: null, lineBbox: null, fromActiveEditor: false };
    }

    async executeReflowShift(action, opts = {}) {
      if (this._isReflowing || this._isCommitting) {
        if (typeof window.showToast === 'function') {
          window.showToast('Please wait for the current layout update to finish...', 'info', 1400);
        }
        return null;
      }
      const ctx = this.getTargetLineContext();
      const pageIndex = (typeof opts.pageIndex === 'number' && opts.pageIndex >= 0) ? opts.pageIndex : ctx.pageIndex;
      const lineBbox = opts.lineBbox || ctx.lineBbox || null;
      const targetSpan = opts.span || ctx.span || null;
      const pageModel = window.engine && window.engine.pages ? window.engine.pages[pageIndex] : null;
      if (!pageModel || (!pageModel.sourcePdfBytes && !pageModel.serverDocId)) {
        if (typeof window.showToast === 'function') {
          window.showToast('Open a PDF document first to adjust line layout.', 'warning', 2200);
        }
        return null;
      }

      if ((action === 'delete_line' || action === 'align_horizontal') && !lineBbox) {
        if (typeof window.showToast === 'function') {
          window.showToast('Click or hover a text line in Edit Text mode first.', 'warning', 2400);
        }
        return null;
      }

      // Preserve active editor context so the Edit Text popup stays open
      let prevEditorSnap = null;
      if (this.activeEditor && !this.activeEditor.fabricTextObj) {
        const ed = this.activeEditor;
        const curTxt = (ed.inputEl ? (ed.inputEl.innerText || ed.inputEl.textContent || '') : '').replace(/\r/g, '').replace(/\u00a0/g, ' ');
        const hasUnsavedTyping = (curTxt !== ed.originalSelectedText);
        prevEditorSnap = {
          pageIndex: ed.pageIndex,
          selectedText: hasUnsavedTyping && action !== 'delete_line' ? curTxt : (ed.originalSelectedText || ''),
          fullText: ed.originalFullText || '',
          charStart: ed.charStart || 0,
          charEnd: ed.charEnd || 0,
          subBbox: [...ed.subBbox],
          lineBbox: (ed.span && ed.span.bbox) ? [...ed.span.bbox] : [...ed.subBbox],
          zoom: ed.zoom || this.currentZoom || window.currentZoom || 1
        };
        if (hasUnsavedTyping && action !== 'delete_line') {
          await this.commitActiveEditor();
        } else {
          this._clearEditorDomOnly();
        }
      } else if (this.activeEditor) {
        this.cancelActiveEditor();
      }

      this._isReflowing = true;
      try {
        const password = (window.engine && window.engine.docSecurity && window.engine.docSecurity.currentPassword) || null;
        const apiUrl = (typeof window._getApiEndpoint === 'function')
          ? window._getApiEndpoint('/api/reflow-shift')
          : '/api/reflow-shift';

        const basePayload = {
          action,
          lineBbox,
          ...opts.extraPayload
        };

        // Zero-Base64 Delta Fast Path + Disk-Backed Undo for Reflow Actions
        const smm = window.StreamingMemoryManager;
        if (smm && smm.isStreamingEnabled() && smm.activeServerDocId && pageModel && pageModel.pageUid && !password) {
          const deltaPayload = {
            ...basePayload,
            docId: smm.activeServerDocId,
            pageUid: pageModel.pageUid,
            pageIndex,
            password
          };
          const reflowHeaders = { 'Content-Type': 'application/json' };
          if (window._sessionToken) reflowHeaders['X-Session-Token'] = window._sessionToken;
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: reflowHeaders,
            body: JSON.stringify(deltaPayload)
          });
          const data = await this._parseJsonResponseSafe(res, `executing streaming ${action} on Page ${pageIndex + 1}`);
          if (!res.ok || !data || !data.success) {
            throw new Error((data && data.error) || `Server error (${res.status}) during ${action}`);
          }
          const affectedIndices = await smm.applyServerDeltaPages(window.engine, data);
          if (typeof window.hasUnsavedChanges !== 'undefined') window.hasUnsavedChanges = true;

          const reflowStats = data.reflowStats || {};
          const overflowAdded = Number(reflowStats.overflowPagesAdded || 0);
          const affectedZeroIdx = new Set([pageIndex, ...affectedIndices]);

          if (action === 'align_horizontal' && Array.isArray(data.updatedBbox) && data.updatedBbox.length === 4) {
            this.lastFocusedLine = {
              pageIndex,
              span: targetSpan ? { ...targetSpan, bbox: [...data.updatedBbox] } : null,
              lineBbox: [...data.updatedBbox]
            };
          } else if (action === 'push_down' && lineBbox) {
            const dy = Number((opts.extraPayload && opts.extraPayload.deltaY) || 16);
            this.lastFocusedLine = {
              pageIndex,
              span: targetSpan,
              lineBbox: [lineBbox[0], lineBbox[1] + dy, lineBbox[2], lineBbox[3] + dy]
            };
          } else if (action === 'delete_line') {
            this.lastFocusedLine = null;
            this.hoveredLine = null;
          }

          if (typeof window.recordAction === 'function') {
            window.recordAction({
              type: 'server_doc_rev',
              docId: data.docId,
              rev: data.rev,
              pageIndex,
              affectedPageUids: data.affectedPageUids || [pageModel.pageUid],
              label: `Reflow (${action})`
            });
          }

          for (const zIdx of affectedZeroIdx) {
            delete this.pageSpansCache[zIdx];
          }
          if (overflowAdded > 0 && typeof window.renderAllPages === 'function') {
            await window.renderAllPages(true);
          } else if (typeof window.renderSinglePage === 'function') {
            for (const zIdx of affectedZeroIdx) {
              await window.renderSinglePage(zIdx);
            }
          } else if (typeof window.renderAllPages === 'function') {
            await window.renderAllPages(true);
          }
          if (typeof window.renderThumbnails === 'function') window.renderThumbnails();

          if (prevEditorSnap && action !== 'delete_line') {
            await this._reopenEditorAfterReflow(prevEditorSnap, action, data, reflowStats, opts, affectedZeroIdx);
          }
          if (typeof window.showToast === 'function' && typeof opts.successToast === 'function') {
            window.showToast(opts.successToast(data, reflowStats), 'success', 2200);
          }
          return true;
        }

        const postReflow = async (pdfBuf, reqPageIdx, isSinglePage) => {
          const payload = {
            ...basePayload,
            pageIndex: reqPageIdx,
            pdfBase64: this.arrayBufferToBase64(pdfBuf),
            password,
            singlePageMode: Boolean(isSinglePage)
          };
          const res = await fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
          });
          const parsed = await this._parseJsonResponseSafe(res, `executing ${action} on Page ${pageIndex + 1}`);
          if (!res.ok) {
            throw new Error((parsed && parsed.error) || `Server error (${res.status}) during ${action}`);
          }
          return parsed;
        };

        // Option A single-page fast path with transparent multi-page cascade
        let usedSinglePage = false;
        let data = null;
        let prePdfBytes = null;
        const canSinglePage = !password && window.engine && window.engine.pages && window.engine.pages.length > 1
          && typeof window.engine.extractSinglePageBytes === 'function';

        if (canSinglePage) {
          const singleBuf = await window.engine.extractSinglePageBytes(pageIndex);
          if (singleBuf) {
            prePdfBytes = singleBuf.slice(0);
            data = await postReflow(singleBuf, 0, true);
            if (data && data.needsMultiPageReflow) {
              data = null;
              prePdfBytes = null;
            } else {
              usedSinglePage = true;
            }
          }
        }

        if (!data) {
          let fullBuf = null;
          if (window.engine && typeof window.engine.getSynchronizedPdfBytes === 'function') {
            fullBuf = await window.engine.getSynchronizedPdfBytes();
          }
          if (!fullBuf) fullBuf = pageModel.sourcePdfBytes;
          prePdfBytes = fullBuf ? fullBuf.slice(0) : null;
          data = await postReflow(fullBuf, pageIndex, false);
          usedSinglePage = false;
        }

        const b64 = data && (data.updatedPdfBase64 || data.pdf_base64);
        if (!data || !data.success || !b64) {
          throw new Error((data && data.error) || `Reflow action "${action}" failed`);
        }

        const binaryStr = atob(b64);
        const newBytes = new Uint8Array(binaryStr.length);
        for (let i = 0; i < binaryStr.length; i++) {
          newBytes[i] = binaryStr.charCodeAt(i);
        }

        if (usedSinglePage && typeof window.engine.applySinglePageMutation === 'function') {
          await window.engine.applySinglePageMutation(pageIndex, newBytes.buffer);
        } else if (typeof window.engine.applyNewPdfBytes === 'function') {
          await window.engine.applyNewPdfBytes(newBytes.buffer, pageIndex);
        } else {
          pageModel.sourcePdfBytes = newBytes.buffer;
        }

        if (typeof window.hasUnsavedChanges !== 'undefined') {
          window.hasUnsavedChanges = true;
        }

        const reflowStats = data.reflowStats || {};
        const shifted1 = (!usedSinglePage && Array.isArray(reflowStats.pagesShifted)) ? reflowStats.pagesShifted : [];
        const overflowAdded = (!usedSinglePage) ? Number(reflowStats.overflowPagesAdded || 0) : 0;
        const affectedZeroIdx = new Set([pageIndex]);
        for (const p1 of shifted1) {
          const zIdx = Number(p1) - 1;
          if (!isNaN(zIdx) && zIdx >= 0) affectedZeroIdx.add(zIdx);
        }

        // Trap 4 Store Sync: update Zustand coordinate offset immediately for
        if (action === 'align_horizontal' && Array.isArray(data.updatedBbox) && data.updatedBbox.length === 4) {
          this.lastFocusedLine = {
            pageIndex,
            span: targetSpan ? { ...targetSpan, bbox: [...data.updatedBbox] } : null,
            lineBbox: [...data.updatedBbox]
          };
          if (targetSpan && window.useEditorStore && typeof window.useEditorStore.recordMutation === 'function') {
            const pathId = targetSpan.structuralPathId || targetSpan.spanId;
            if (pathId) {
              window.useEditorStore.recordMutation(pathId, { bbox: [...data.updatedBbox], dx: data.dx || 0 });
            }
          }
        } else if (action === 'push_down' && lineBbox) {
          const dy = Number((opts.extraPayload && opts.extraPayload.deltaY) || 16);
          this.lastFocusedLine = {
            pageIndex,
            span: targetSpan,
            lineBbox: [lineBbox[0], lineBbox[1] + dy, lineBbox[2], lineBbox[3] + dy]
          };
        } else if (action === 'delete_line') {
          this.lastFocusedLine = null;
          this.hoveredLine = null;
        }

        // Record full Undo/Redo memento + Audit Ledger entry
        const desc = opts.description || `Word-flow ${action} on Page ${pageIndex + 1}`;
        if (typeof window.recordAction === 'function') {
          window.recordAction({
            type: 'word_flow_reflow',
            action,
            pageIndex,
            isSinglePage: usedSinglePage,
            affectedPages: Array.from(affectedZeroIdx),
            prevPdfBytes: prePdfBytes,
            newPdfBytes: newBytes.buffer.slice(0),
            description: desc
          });
        }
        if (typeof window.dispatchSessionAction === 'function') {
          window.dispatchSessionAction(`WORD_FLOW_${action.toUpperCase()}`, desc, pageIndex);
        }

        for (const idx of affectedZeroIdx) {
          delete this.pageSpansCache[idx];
          if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
            window.useEditorStore.clearPageBaselineAndMutations(idx);
          }
        }

        if (!usedSinglePage && (overflowAdded > 0 || (data.pageCount && window.engine && window.engine.pages && data.pageCount !== window.engine.pages.length))) {
          if (typeof window.engine.loadPDF === 'function') {
            await window.engine.loadPDF(newBytes.buffer);
          }
          if (typeof window.renderAllPages === 'function') {
            await window.renderAllPages(true);
          }
        } else {
          for (const idx of affectedZeroIdx) {
            const pm = window.engine && window.engine.pages ? window.engine.pages[idx] : null;
            const wrap = pm ? (pm.pageElement || document.getElementById(`wrapper_${pm.id}`)) : null;
            if (wrap) {
              wrap._renderedZoom = null;
              wrap._renderedRotation = null;
            }
            if (typeof window.renderSinglePage === 'function') {
              await window.renderSinglePage(idx);
            }
          }
        }
        if (!usedSinglePage && typeof window.renderThumbnails === 'function') {
          window.renderThumbnails();
        }

        if (this.isActive) {
          for (const idx of affectedZeroIdx) {
            const pm = window.engine && window.engine.pages ? window.engine.pages[idx] : null;
            if (pm) {
              await this.renderPageOverlay(pm, idx, this.currentZoom || window.currentZoom || 1).catch(() => {});
            }
          }
          // Re-anchor the inline editor popup cleanly at the shifted/new
          if (prevEditorSnap) {
            this._suppressNextMouseUpUntil = Date.now() + 260;
            await this._reopenEditorAfterReflow(prevEditorSnap, action, data, reflowStats, opts, affectedZeroIdx);
          }
        }

        if (typeof window.showToast === 'function' && opts.successToast) {
          window.showToast(opts.successToast(data, reflowStats), 'success', 2200);
        }
        return data;
      } catch (err) {
        console.error(`Reflow action "${action}" failed:`, err);
        if (typeof window.showToast === 'function') {
          window.showToast(`Layout shift failed: ${err.message || err}`, 'error', 3600);
        }
        return null;
      } finally {
        this._isReflowing = false;
      }
    }

    /**
     * Quietly removes active inline editor DOM overlays during a reflow repaint without
     * logging a cancellation or exiting Edit Text mode.
     */
    _clearEditorDomOnly() {
      const ed = this.activeEditor;
      this.activeEditor = null;
      if (ed) {
        try { if (ed.inputEl && ed.inputEl.parentNode) ed.inputEl.remove(); } catch (e) {}
        try { if (ed.maskEl && ed.maskEl.parentNode) ed.maskEl.remove(); } catch (e) {}
        try { if (ed.actionBarEl && ed.actionBarEl.parentNode) ed.actionBarEl.remove(); } catch (e) {}
        try { if (ed.dragHandleEl && ed.dragHandleEl.parentNode) ed.dragHandleEl.remove(); } catch (e) {}
      }
      this._evictAllEditorElements();
    }

    /**
     * Locates the moved word/line on the repainted page(s) and re-opens the inline Edit Text popup
     * in-place so repeated arrow/push/pull/align clicks work smoothly without losing the popup!
     */
    async _reopenEditorAfterReflow(snap, action, data, reflowStats, opts, affectedZeroIdx) {
      if (!snap || !this.isActive) return false;
      try {
        const oldSub = snap.subBbox || snap.lineBbox || [36, 36, 120, 50];
        const oldLine = snap.lineBbox || oldSub;
        const oldCx = 0.5 * (oldSub[0] + oldSub[2]);
        const oldCy = 0.5 * (oldSub[1] + oldSub[3]);

        let expX = oldCx;
        let expY = oldCy;
        if (action === 'align_horizontal') {
          expX = oldCx + Number((data && data.dx) || 0);
        } else if (action === 'push_down') {
          expY = oldCy + Number((opts && opts.extraPayload && opts.extraPayload.deltaY) || 16);
        } else if (action === 'close_gap') {
          expY = Math.max(30, oldCy - Number((reflowStats && reflowStats.gapClosedPt) || 0));
        } else if (action === 'delete_line') {
          expY = oldLine[1] + 6;
        }

        const candPages = [snap.pageIndex];
        for (const idx of affectedZeroIdx) {
          if (!candPages.includes(idx)) candPages.push(idx);
        }
        if (window.engine && window.engine.pages && snap.pageIndex + 1 < window.engine.pages.length && !candPages.includes(snap.pageIndex + 1)) {
          candPages.push(snap.pageIndex + 1);
        }

        const needle = String(snap.selectedText || '').trim();
        let bestMatch = null;
        let bestScore = Infinity;

        for (const pIdx of candPages) {
          const pm = window.engine && window.engine.pages ? window.engine.pages[pIdx] : null;
          if (!pm) continue;
          let pData = this.pageSpansCache[pIdx];
          if (!pData || !pData.spans || !pData.spans.length) {
            pData = await this.fetchPageSpans(pIdx, pm).catch(() => null);
          }
          const spans = (pData && pData.spans) ? pData.spans : [];
          if (!spans.length) continue;

          const pagePenalty = (pIdx === snap.pageIndex) ? 0 : 120;
          for (const sp of spans) {
            if (!sp || !sp.bbox || !String(sp.text || '').trim()) continue;
            const spTxt = String(sp.text || '');
            const spCx = 0.5 * (sp.bbox[0] + sp.bbox[2]);
            const spCy = 0.5 * (sp.bbox[1] + sp.bbox[3]);

            if (action === 'delete_line') {
              // Anchor cleanly on the line that pulled up into the deleted line's
              if (pIdx !== snap.pageIndex) continue;
              const dy = Math.abs(spCy - expY);
              const dx = Math.abs(sp.bbox[0] - oldLine[0]);
              if (dy <= 42) {
                const sc = dy * 2.5 + dx * 0.25;
                if (sc < bestScore) {
                  bestScore = sc;
                  bestMatch = { pageIndex: pIdx, span: sp, charStart: 0, charEnd: spTxt.length, selectedText: spTxt, subBbox: [...sp.bbox] };
                }
              }
              continue;
            }

            if (needle) {
              const hitIdx = spTxt.indexOf(needle);
              if (hitIdx !== -1) {
                const totalLen = Math.max(1, spTxt.length);
                const spW = Math.max(2, sp.bbox[2] - sp.bbox[0]);
                const subX0 = sp.bbox[0] + (hitIdx / totalLen) * spW;
                const subX1 = sp.bbox[0] + ((hitIdx + needle.length) / totalLen) * spW;
                const subCx = 0.5 * (subX0 + subX1);
                const dy = Math.abs(spCy - expY);
                const dx = Math.abs(subCx - expX);
                const sc = pagePenalty + dy * 2.0 + dx * 0.6;
                if (sc < bestScore) {
                  bestScore = sc;
                  bestMatch = {
                    pageIndex: pIdx,
                    span: sp,
                    charStart: hitIdx,
                    charEnd: hitIdx + needle.length,
                    selectedText: needle,
                    subBbox: [subX0, sp.bbox[1], subX1, sp.bbox[3]]
                  };
                }
              }
            }
          }
          if (bestMatch && bestScore < 45) break;
        }

        // Geometric fallback if text split across spans slightly during reflow
        if (!bestMatch && action !== 'delete_line') {
          const pData = this.pageSpansCache[snap.pageIndex];
          const spans = (pData && pData.spans) ? pData.spans : [];
          for (const sp of spans) {
            if (!sp || !sp.bbox || !String(sp.text || '').trim()) continue;
            const spCx = 0.5 * (sp.bbox[0] + sp.bbox[2]);
            const spCy = 0.5 * (sp.bbox[1] + sp.bbox[3]);
            const dist = Math.hypot(spCx - expX, (spCy - expY) * 2.0);
            if (dist < bestScore && dist < 80) {
              bestScore = dist;
              const spTxt = String(sp.text || '');
              bestMatch = { pageIndex: snap.pageIndex, span: sp, charStart: 0, charEnd: spTxt.length, selectedText: spTxt, subBbox: [...sp.bbox] };
            }
          }
        }

        if (!bestMatch) return false;
        const pm = window.engine && window.engine.pages ? window.engine.pages[bestMatch.pageIndex] : null;
        const pageWrapper = pm ? (pm.pageElement || document.getElementById(`wrapper_${pm.id}`)) : null;
        if (!pageWrapper) return false;

        return await this.openEditorForSubstring({
          span: bestMatch.span,
          charStart: bestMatch.charStart,
          charEnd: bestMatch.charEnd,
          selectedText: bestMatch.selectedText,
          subBbox: bestMatch.subBbox,
          pageIndex: bestMatch.pageIndex,
          pageWrapper,
          zoom: this.currentZoom || window.currentZoom || snap.zoom || 1
        });
      } catch (e) {
        return false;
      }
    }

    async pushDownAtActiveLine(deltaY = 16) {
      const ctx = this.getTargetLineContext();
      if (!ctx || !ctx.lineBbox) {
        if (typeof window.showToast === 'function') {
          window.showToast('In Edit Text mode, hover or click a line to push content down (Shift+Enter).', 'info', 2500);
        }
        return null;
      }
      return this.executeReflowShift('push_down', {
        pageIndex: ctx.pageIndex,
        lineBbox: ctx.lineBbox,
        span: ctx.span,
        extraPayload: { splitY: ctx.lineBbox[1], deltaY },
        description: `Pushed line & content below down by ${deltaY}pt on Page ${ctx.pageIndex + 1}`,
        successToast: (_d, st) => {
          const kept = Number(st.headingsKeptWithNext || 0);
          return kept > 0
            ? `Inserted space (+${deltaY}pt) & kept ${kept} heading(s) attached to section`
            : `Inserted vertical space (+${deltaY}pt) & shifted content down`;
        }
      });
    }

    async joinWithPreviousLine() {
      const ctx = this.getTargetLineContext();
      if (!ctx || !ctx.lineBbox) {
        if (typeof window.showToast === 'function') {
          window.showToast('In Edit Text mode, click the line you want to pull back onto the previous line.', 'info', 2600);
        }
        return null;
      }
      return this.executeReflowShift('join_prev_line', {
        pageIndex: ctx.pageIndex,
        lineBbox: ctx.lineBbox,
        span: ctx.span,
        extraPayload: {},
        description: `Joined broken paragraph line onto previous line on Page ${ctx.pageIndex + 1}`,
        successToast: (_d, st) => {
          const saved = Number(st.linesSaved || 0);
          return saved > 0
            ? `Joined line onto previous line & reflowed paragraph (${saved} line${saved > 1 ? 's' : ''} closed)`
            : 'Re-wrapped line cleanly with previous line (zero overlap)';
        }
      });
    }

    async deleteActiveLine() {
      const ctx = this.getTargetLineContext();
      if (!ctx || !ctx.lineBbox) {
        if (typeof window.showToast === 'function') {
          window.showToast('In Edit Text mode, click or hover the line you want to delete.', 'info', 2500);
        }
        return null;
      }
      return this.executeReflowShift('delete_line', {
        pageIndex: ctx.pageIndex,
        lineBbox: ctx.lineBbox,
        span: ctx.span,
        extraPayload: { pullUp: true, crossPage: false },
        description: `Deleted line and shifted following content up on Page ${ctx.pageIndex + 1}`,
        successToast: () => 'Line deleted & content below shifted up cleanly'
      });
    }

    async closeGapAtActiveLine() {
      const ctx = this.getTargetLineContext();
      const targetY = (ctx && ctx.lineBbox) ? ctx.lineBbox[1] : 42;
      return this.executeReflowShift('close_gap', {
        pageIndex: ctx.pageIndex,
        lineBbox: ctx.lineBbox,
        span: ctx.span,
        extraPayload: { targetY, crossPage: true, allowCrossPageRetry: true },
        description: `Closed vacant vertical space on Page ${ctx.pageIndex + 1}`,
        successToast: (_d, st) => {
          const cp = Number(st.crossPagePulled || 0);
          const bm = Number(st.bandsMoved || 0);
          if (cp > 0) return `Pulled ${cp} block(s) up from next page to close vacant space`;
          if (bm > 0) return `Closed vacant space (${st.gapClosedPt || 0}pt) and aligned content up`;
          return 'No extra vacant space found above this line';
        }
      });
    }

    async fixFloatingHeadings(pageIndexOpt = null) {
      const ctx = this.getTargetLineContext();
      const pIdx = (typeof pageIndexOpt === 'number' && pageIndexOpt >= 0) ? pageIndexOpt : ctx.pageIndex;
      return this.executeReflowShift('align_heading', {
        pageIndex: pIdx,
        lineBbox: ctx.lineBbox,
        span: ctx.span,
        extraPayload: {},
        description: `Aligned floating heading(s) with section content on Page ${pIdx + 1}`,
        successToast: (_d, st) => {
          const fixed = Number(st.headingsFixed || 0);
          return fixed > 0
            ? `Aligned ${fixed} floating heading(s) cleanly with section content`
            : `Headings on Page ${pIdx + 1} are already aligned with their sections`;
        }
      });
    }

    async alignActiveText(mode = 'left', stepPt = 18) {
      const ctx = this.getTargetLineContext();
      if (!ctx || !ctx.lineBbox) {
        if (typeof window.showToast === 'function') {
          window.showToast('In Edit Text mode, click or hover a text line to align or indent.', 'info', 2500);
        }
        return null;
      }
      const modeLabels = {
        left: 'Aligned text left',
        center: 'Centered text',
        right: 'Aligned text right',
        indent_left: `Moved text left (-${stepPt}pt)`,
        indent_right: `Moved text right (+${stepPt}pt)`
      };
      return this.executeReflowShift('align_horizontal', {
        pageIndex: ctx.pageIndex,
        lineBbox: ctx.lineBbox,
        span: ctx.span,
        extraPayload: { mode, stepPt, scope: 'line' },
        description: `${modeLabels[mode] || 'Aligned text'} on Page ${ctx.pageIndex + 1}`,
        successToast: (d) => d && d.moved
          ? `${modeLabels[mode] || 'Aligned text'} (dx=${d.dx > 0 ? '+' : ''}${d.dx}pt)`
          : 'Text is already at that margin boundary'
      });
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
  }

  window.InlineTextEditor = new InlineTextEditorManager();
  window.inlineTextEditor = window.InlineTextEditor;
  window.addEventListener('DOMContentLoaded', () => {
    window.InlineTextEditor.init();
  });
})(window);
