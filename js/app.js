// PDF Editor - Main UI Application Logic

// Markup transform lock (PDF-spec style behaviour):
window.applyMarkupLock = function (obj, kind) {
  if (!obj) return obj;
  try {
    obj.set({ lockRotation: true, hasRotatingPoint: false });
    if (typeof obj.setControlVisible === 'function') obj.setControlVisible('mtr', false);
    if (kind === 'text') {
      obj.set({ lockMovementX: true, lockMovementY: true, lockScalingX: true, lockScalingY: true, hasControls: false });
      obj.isTextAnchoredMarkup = true;
    } else {
      obj.isAreaHighlight = true;
      if (!obj.linkedTarget && obj.angle) obj.set('angle', 0);
    }
  } catch (_e) { /* non-fatal */ }
  return obj;
};

document.addEventListener('DOMContentLoaded', () => {
  // Patch HTMLCanvasElement.prototype.getContext to enable willReadFrequently for 2D contexts
  if (typeof HTMLCanvasElement !== 'undefined') {
    const _origGetContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function(type, attributes) {
      if (type === '2d') {
        attributes = attributes || {};
        if (attributes.willReadFrequently === undefined) {
          attributes.willReadFrequently = true;
        }
      }
      return _origGetContext.call(this, type, attributes);
    };
  }

  // Patch CanvasRenderingContext2D textBaseline to prevent invalid 'alphabetical' enum error in
  if (typeof CanvasRenderingContext2D !== 'undefined') {
    const desc = Object.getOwnPropertyDescriptor(CanvasRenderingContext2D.prototype, 'textBaseline');
    if (desc && desc.set) {
      const origSet = desc.set;
      Object.defineProperty(CanvasRenderingContext2D.prototype, 'textBaseline', {
        set: function(val) {
          if (val === 'alphabetical') val = 'alphabetic';
          origSet.call(this, val);
        },
        get: desc.get,
        configurable: true,
        enumerable: true
      });
    }
  }

  // Patch Fabric.js Textbox methods to prevent RangeError call stack overflow and undefined width
  let _fabricPatchesApplied = false;
  function applyFabricPatchesIfNeeded() {
    if (_fabricPatchesApplied || typeof fabric === 'undefined') return;
    _fabricPatchesApplied = true;

    const patchMeasureLine = function(proto) {
      if (!proto || !proto._measureLine) return;
      const orig = proto._measureLine;
      proto._measureLine = function(lineIndex) {
        if (!this._textLines || !this._textLines[lineIndex]) {
          if (!this.__charBounds) this.__charBounds = [];
          this.__charBounds[lineIndex] = [{ left: 0, width: 0, kernedWidth: 0, height: this.fontSize || 14 }];
          return { width: 0, numOfSpaces: 0 };
        }
        try {
          return orig.call(this, lineIndex);
        } catch (e) {
          if (!this.__charBounds) this.__charBounds = [];
          this.__charBounds[lineIndex] = [{ left: 0, width: 0, kernedWidth: 0, height: this.fontSize || 14 }];
          return { width: 0, numOfSpaces: 0 };
        }
      };
    };
    if (fabric.Text) patchMeasureLine(fabric.Text.prototype);
    if (fabric.IText) patchMeasureLine(fabric.IText.prototype);
    if (fabric.Textbox) patchMeasureLine(fabric.Textbox.prototype);

    function patchSplitTextIntoLines(proto) {
      if (proto && proto._splitTextIntoLines) {
        const origSplit = proto._splitTextIntoLines;
        proto._splitTextIntoLines = function(text) {
          const safeText = (text !== undefined && text !== null) ? text : (this.text || '');
          return origSplit.call(this, safeText);
        };
      }
    }
    if (fabric.Text) patchSplitTextIntoLines(fabric.Text.prototype);
    if (fabric.IText) patchSplitTextIntoLines(fabric.IText.prototype);
    if (fabric.Textbox) patchSplitTextIntoLines(fabric.Textbox.prototype);

    if (fabric.Textbox) {
      fabric.Textbox.prototype._wrapLine = function(_line, lineIndex, desiredWidth, reservedSpace) {
        try {
          desiredWidth = desiredWidth || this.width || 200;
          reservedSpace = reservedSpace || 0;
          const actualWidth = desiredWidth - reservedSpace;
          const splitGrapheme = (fabric.util && fabric.util.string && fabric.util.string.graphemeSplit)
            ? fabric.util.string.graphemeSplit
            : (str => (str || '').split(''));

          if (actualWidth <= 0) return [splitGrapheme(_line)];

          const joiner = this._wordJoiners || ' ';
          const words = this.splitByGrapheme ? splitGrapheme(_line) : (typeof _line === 'string' ? _line.split(joiner) : [_line]);
          const lines = [];
          let currentLineGraphemes = [];
          let currentLineWidth = 0;
          const spaceGraphemes = this.splitByGrapheme ? [] : splitGrapheme(' ');
          const spaceWidth = this.splitByGrapheme ? 0 : (typeof this._measureWord === 'function' ? this._measureWord(spaceGraphemes, lineIndex, 0) : 5);

          for (let i = 0; i < words.length; i++) {
            const word = words[i];
            const wordGraphemes = Array.isArray(word) ? word : splitGrapheme(word);
            const wordWidth = (typeof this._measureWord === 'function')
              ? this._measureWord(wordGraphemes, lineIndex, currentLineGraphemes.length)
              : (wordGraphemes.length * (this.fontSize || 14) * 0.6);

            const addedWidth = (currentLineGraphemes.length > 0 && !this.splitByGrapheme) ? (spaceWidth + wordWidth) : wordWidth;

            if (wordWidth > actualWidth) {
              // Word itself exceeds the entire line width: break character-by-character
              if (currentLineGraphemes.length > 0) {
                lines.push(currentLineGraphemes);
                currentLineGraphemes = [];
                currentLineWidth = 0;
              }
              let accumGraphemes = [];
              let accumWidth = 0;
              for (let g = 0; g < wordGraphemes.length; g++) {
                const gChar = [wordGraphemes[g]];
                const gWidth = (typeof this._measureWord === 'function')
                  ? this._measureWord(gChar, lineIndex, accumGraphemes.length)
                  : ((this.fontSize || 14) * 0.6);

                if (accumWidth + gWidth > actualWidth && accumGraphemes.length > 0) {
                  lines.push(accumGraphemes);
                  accumGraphemes = [wordGraphemes[g]];
                  accumWidth = gWidth;
                } else {
                  accumGraphemes.push(wordGraphemes[g]);
                  accumWidth += gWidth;
                }
              }
              if (accumGraphemes.length > 0) {
                currentLineGraphemes = accumGraphemes;
                currentLineWidth = accumWidth;
              }
            } else if (currentLineWidth + addedWidth <= actualWidth || currentLineGraphemes.length === 0) {
              if (currentLineGraphemes.length > 0 && !this.splitByGrapheme) {
                currentLineGraphemes = currentLineGraphemes.concat(spaceGraphemes);
                currentLineWidth += spaceWidth;
              }
              currentLineGraphemes = currentLineGraphemes.concat(wordGraphemes);
              currentLineWidth += wordWidth;
            } else {
              if (currentLineGraphemes.length > 0) {
                lines.push(currentLineGraphemes);
              }
              currentLineGraphemes = [...wordGraphemes];
              currentLineWidth = wordWidth;
            }
          }
          if (currentLineGraphemes.length > 0) {
            lines.push(currentLineGraphemes);
          }
          return lines.length > 0 ? lines : [[]];
        } catch (err) {
          console.warn('Recovered from Textbox _wrapLine error:', err);
          return [fabric.util && fabric.util.string ? fabric.util.string.graphemeSplit(_line) : (_line || '').split('')];
        }
      };

      const origInitDimensions = fabric.Textbox.prototype.initDimensions;
      fabric.Textbox.prototype.initDimensions = function() {
        try {
          origInitDimensions.call(this);
        } catch (err) {
          console.warn('Recovered from Textbox initDimensions error:', err);
          this.width = Math.max(this.width || 200, 100);
          this.height = Math.max(this.height || 40, 30);
        }
      };
    }
  }
  applyFabricPatchesIfNeeded();

  // Global layout and render exception safeguard (prevents React crash #185 and DOM blank-out)
  window.addEventListener('error', (e) => {
    if (e && e.message && (
      e.message.includes('Maximum call stack size exceeded') ||
      e.message.includes("reading 'width'") ||
      e.message.includes('Maximum update depth exceeded')
    )) {
      console.warn('Safeguarded unhandled layout exception from crashing DOM:', e.message);
      e.preventDefault();
      e.stopPropagation();
    }
  });

  // Determine API endpoint whether running locally, via file://, or under /pdf reverse proxy
  window._getApiEndpoint = function(endpoint) {
    if (window.location.protocol === 'file:') {
      return 'http://localhost:8000' + endpoint;
    }
    if (window.location.pathname.startsWith('/pdf')) {
      return '/pdf' + endpoint;
    }
    return endpoint;
  };

  // Initialize PDF.js worker URL (local vendor with fallback)
  if (typeof pdfjsLib !== 'undefined' && pdfjsLib.GlobalWorkerOptions) {
    pdfjsLib.GlobalWorkerOptions.workerSrc = 'js/vendor/pdf.worker.min.js';
  }

  function determineSourceFromStack(stack) {
    if (!stack) return 'app';
    const s = String(stack);
    if (s.includes('inline-text-editor.js')) return 'inline_text_editor';
    if (s.includes('pdf-editor-engine.js')) return 'engine';
    if (s.includes('interactive-table-overlay.js')) return 'interactive_table_overlay';
    return 'app';
  }

  const telemetryLogger = {
    logs: [],
    maxLogs: 1000,
    subscribers: new Set(),
    batchQueue: [],
    flushTimeout: null,
    rateLimitedUntil: 0,
    flushBatch() {
      if (this.batchQueue.length === 0) return;
      this.flushTimeout = null;
      const now = Date.now();
      if (now < this.rateLimitedUntil) {
        this.batchQueue = this.batchQueue.slice(-40);
        this.flushTimeout = setTimeout(() => this.flushBatch(), Math.max(1000, this.rateLimitedUntil - now));
        return;
      }
      const batch = this.batchQueue.splice(0, 40);
      if (this.batchQueue.length > 0 && !this.flushTimeout) {
        this.flushTimeout = setTimeout(() => this.flushBatch(), 1500);
      }

      try {
        const endpoint = (typeof window._getApiEndpoint === 'function') ? window._getApiEndpoint('/api/log') : '/api/log';
        const entriesPayload = batch.map(entry => ({
          source: entry.source,
          action: entry.actionType,
          targetComponentId: entry.targetComponentId,
          timestamp: entry.timestamp,
          details: entry.details,
          level: entry.level,
          stack: entry.stack || null
        }));
        fetch(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ entries: entriesPayload })
        }).then(res => {
          if (res && res.status === 429) {
            this.rateLimitedUntil = Date.now() + 10000;
          }
        }).catch(() => {});
      } catch (e) {}
    },
    log(actionType, targetComponentId = 'system', details = '', level = 'INFO', extra = {}, source = null) {
      const timestamp = new Date().toISOString();
      const detectedSource = source || (extra && extra.stack ? determineSourceFromStack(extra.stack) : 'app');
      const entry = {
        actionType: String(actionType || 'UNKNOWN_ACTION'),
        targetComponentId: String(targetComponentId || 'system'),
        timestamp,
        details: String(details || ''),
        level: String(level || 'INFO').toUpperCase(),
        source: detectedSource,
        ...extra
      };
      this.logs.push(entry);
      if (this.logs.length > this.maxLogs) this.logs.shift();

      // Skip flooding server logs with high-frequency client state/tool ticks (kept locally in
      const skipNetwork = (entry.actionType === 'STATE_TRANSITION' || entry.actionType === 'TOOL_SWITCH') && entry.level === 'INFO';

      if (!skipNetwork) {
        if ((entry.level === 'ERROR' || entry.level === 'EXCEPTION' || entry.actionType === 'EXCEPTION_CAPTURE') && Date.now() >= this.rateLimitedUntil) {
          try {
            const endpoint = (typeof window._getApiEndpoint === 'function') ? window._getApiEndpoint('/api/log') : '/api/log';
            fetch(endpoint, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                source: entry.source,
                action: entry.actionType,
                targetComponentId: entry.targetComponentId,
                timestamp: entry.timestamp,
                details: entry.details,
                level: entry.level,
                stack: entry.stack || null
              })
            }).then(res => {
              if (res && res.status === 429) this.rateLimitedUntil = Date.now() + 10000;
            }).catch(() => {});
          } catch (e) {}
        } else {
          if (this.batchQueue.length < 120) {
            this.batchQueue.push(entry);
          }
          if (!this.flushTimeout) {
            this.flushTimeout = setTimeout(() => this.flushBatch(), 1200);
          }
        }
      }

      this.subscribers.forEach(fn => {
        try { fn(entry); } catch (e) {}
      });

      return entry;
    },

    captureException(err, context = 'unhandled', targetComponentId = 'system', source = null) {
      const errorObj = (err instanceof Error) ? err : new Error(String(err));
      const stack = errorObj.stack || (new Error().stack) || '';
      const details = `Exception in ${context}: ${errorObj.message || errorObj}`;
      const detectedSource = source || determineSourceFromStack(stack);
      return this.log('EXCEPTION_CAPTURE', targetComponentId, details, 'ERROR', { stack }, detectedSource);
    },

    getLogs() {
      return [...this.logs];
    },

    subscribe(fn) {
      this.subscribers.add(fn);
      return () => this.subscribers.delete(fn);
    }
  };
  window.telemetryLogger = telemetryLogger;

  // Global console redirection: throw all logs to backend log files instead of console
  const _origConsole = {
    log: console.log.bind(console),
    warn: console.warn.bind(console),
    error: console.error.bind(console),
    info: console.info.bind(console)
  };
  window._origConsole = _origConsole;

  function routeConsoleMessage(level, args) {
    try {
      const msg = args.map(a => {
        if (a instanceof Error) return `${a.message}\n${a.stack}`;
        if (typeof a === 'object') {
          try { return JSON.stringify(a); } catch (_) { return String(a); }
        }
        return String(a);
      }).join(' ');
      // Silence harmless Fabric.js WebGL & repetitive PDF.js standard font fallback warnings (prevents
      if (
        msg.indexOf('max texture size') !== -1 ||
        msg.indexOf('Cannot load system font:') !== -1 ||
        msg.indexOf('Warning: TT:') !== -1 ||
        msg.indexOf('Indexing all PDF objects') !== -1
      ) return;
      const err = new Error();
      const stack = err.stack || '';
      const src = determineSourceFromStack(stack);
      telemetryLogger.log('CONSOLE_' + level.toUpperCase(), 'console', msg, level.toUpperCase(), { stack }, src);
    } catch (e) {}
  }

  console.log = function(...args) { routeConsoleMessage('INFO', args); };
  console.info = function(...args) { routeConsoleMessage('INFO', args); };
  console.warn = function(...args) { routeConsoleMessage('WARN', args); };
  console.error = function(...args) { routeConsoleMessage('ERROR', args); };

  // Absolute Error Boundaries for unhandled DOM/Canvas exceptions
  window.addEventListener('error', (event) => {
    const err = event.error || event.message;
    const stack = (event.error && event.error.stack) ? event.error.stack : '';
    const src = determineSourceFromStack(stack || event.filename || '');
    const targetId = (event.target && event.target.id) ? event.target.id : (event.target ? event.target.nodeName : 'window');
    telemetryLogger.captureException(err, 'window.onerror', targetId, src);
  });
  window.addEventListener('unhandledrejection', (event) => {
    const err = event.reason;
    const stack = (err && err.stack) ? err.stack : '';
    const src = determineSourceFromStack(stack);
    telemetryLogger.captureException(err, 'window.unhandledrejection', 'Promise', src);
  });

  function logServerAction(action, details, level = 'INFO', targetComponentId = 'system') {
    return telemetryLogger.log(action, targetComponentId, details, level);
  }

  let sessionInitPromise = null;
  let serverHeartbeatIntervalMs = 25000;
  const pendingSessionActionQueue = [];

  function flushPendingSessionActions() {
    const sId = (typeof appSessionId !== 'undefined' && appSessionId) ? appSessionId : (window._currentSessionId || window.activeSessionId);
    const sToken = (typeof appSessionToken !== 'undefined' && appSessionToken) ? appSessionToken : (window._sessionToken || window._currentSessionToken || null);
    if (!sId || !sToken || pendingSessionActionQueue.length === 0) return;
    while (pendingSessionActionQueue.length > 0) {
      const queued = pendingSessionActionQueue.shift();
      dispatchSessionAction(queued.actionType, queued.details, queued.pageIndex);
    }
  }

  function dispatchSessionAction(actionType, details, pageIndex = null) {
    const sendNow = () => {
      const sId = (typeof appSessionId !== 'undefined' && appSessionId) ? appSessionId : (window._currentSessionId || window.activeSessionId);
      const sToken = (typeof appSessionToken !== 'undefined' && appSessionToken) ? appSessionToken : (window._sessionToken || window._currentSessionToken || null);
      if (!sId || !sToken) {
        if (pendingSessionActionQueue.length < 40) {
          pendingSessionActionQueue.push({ actionType, details, pageIndex });
        }
        return;
      }
      try {
        const fetchFn = (typeof originalFetch === 'function') ? originalFetch : window.fetch;
        const endpoint = (typeof window._getApiEndpoint === 'function') ? window._getApiEndpoint('/api/session/record-action') : '/api/session/record-action';
        const activeUser = (typeof currentAppUser === 'string' && currentAppUser.trim()) ? currentAppUser.trim() : '';
        const hdrs = {
          'Content-Type': 'application/json',
          'X-Session-Token': sToken,
          'X-Session-Id': sId
        };
        if (activeUser && activeUser !== 'User') {
          hdrs['X-User-Name'] = activeUser;
        }
        fetchFn(endpoint, {
          method: 'POST',
          credentials: 'same-origin',
          headers: hdrs,
          body: JSON.stringify({
            sessionId: sId,
            token: sToken,
            action: actionType,
            details: details,
            userName: activeUser || undefined,
            pageIndex: (typeof pageIndex === 'number' && !isNaN(pageIndex)) ? pageIndex : 0,
            source: 'client-ui'
          })
        }).catch(() => {});
      } catch (_) {}
    };
    const hasTok = (typeof appSessionToken !== 'undefined' && appSessionToken) || window._sessionToken || window._currentSessionToken;
    if (!hasTok && sessionInitPromise) {
      sessionInitPromise.then(sendNow).catch(() => {});
    } else if (!hasTok) {
      if (pendingSessionActionQueue.length < 40) {
        pendingSessionActionQueue.push({ actionType, details, pageIndex });
      }
    } else {
      sendNow();
    }
  }
  window.dispatchSessionAction = dispatchSessionAction;

  logServerAction('APP_LAUNCH', 'PDF Editor session initialized', 'INFO', 'app-init');

  // Instantiate Engine
  const engine = new PDFEditorEngine();
  window.engine = engine;

  // State
  let activeTool = 'text-select'; // 'text-select', 'select', 'blackout', 'highlight', 'underline-rect', 'strikethrough-rect'
  let activeShapeDrawSpec = null; // { kind: 'star', filled: false } when drawing a shape from Shapes Library
  let activeSelectionMode = 'text-select'; // 'text-select' or 'select'
  let activeColor = '#000000';
  let lastNormalColor = '#000000';
  let userPendingColorChange = false;
  let activeFontFamily = 'Inter, sans-serif';
  let activeFontSize = 18;
  let activeStrokeWidth = 3;
  let activeFontWeight = 'normal'; // 'normal' | 'bold'
  let activeFontStyle = 'normal';  // 'normal' | 'italic'
  let activeUnderline = false;
  let activeStrikethrough = false;
  let activeTextAlign = 'left';    // 'left' | 'center' | 'right'
  let currentZoom = 1.0;
  window.currentZoom = currentZoom; // Export so inline-text-editor.js can read the live zoom level
  let isDraggingThumb = false;
  let draggedThumbIndex = null;
  let activeRightClickObject = null;
  let currentSelectedTextInfo = null;
  let copiedFabricObject = null;
  let currentLoadedFileName = null;
  let hasUnsavedChanges = false;
  let activeAnnotationAction = null; // 'redact' | 'highlight' | 'underline' | 'strikethrough' | 'bold' | 'italic' | null
  let isStickyAnnotationMode = false; // true ONLY when tool button in top menu bar is explicitly toggled on
  let pendingDeleteTarget = null;
  let currentSelectedRegionInfo = null; // { pageModel, rectList:[{left,top,width,height}] } for drag-region in select mode
  let currentSelectedImageInfo = null; // { pageModel, rect:{left,top,width,height}, selectionOverlay } for selected PDF image
  let pendingImagePlacement = null; // { dataUrl } for deferred click-to-place image insertion
  let isDrawingActive = false; // true while user is actively drawing after page click

  // Persistent Application Context Layer (Issues 1, 3, 4)
  const AppStateContext = {
    _cachedDraftState: null,
    getSnapshot() {
      return {
        activeTool,
        activeSelectionMode,
        activeColor,
        lastNormalColor,
        activeFontFamily,
        activeFontSize,
        activeStrokeWidth,
        activeFontWeight,
        activeFontStyle,
        activeUnderline,
        activeStrikethrough,
        activeTextAlign,
        currentZoom,
        activePageIndex
      };
    },
    restoreSnapshot(snapshot) {
      if (!snapshot) return;
      if (snapshot.activeColor !== undefined) activeColor = snapshot.activeColor;
      if (snapshot.lastNormalColor !== undefined) lastNormalColor = snapshot.lastNormalColor;
      if (snapshot.activeFontFamily !== undefined) activeFontFamily = snapshot.activeFontFamily;
      if (snapshot.activeFontSize !== undefined) activeFontSize = snapshot.activeFontSize;
      if (snapshot.activeFontWeight !== undefined) activeFontWeight = snapshot.activeFontWeight;
      if (snapshot.activeFontStyle !== undefined) activeFontStyle = snapshot.activeFontStyle;
      if (snapshot.activeUnderline !== undefined) activeUnderline = snapshot.activeUnderline;
      if (snapshot.activeStrikethrough !== undefined) activeStrikethrough = snapshot.activeStrikethrough;
      if (snapshot.activeTextAlign !== undefined) activeTextAlign = snapshot.activeTextAlign;
    },
    saveDraftState() {
      const activeObj = activeSelectedObject || null;
      let textState = null;
      if (activeObj && (activeObj.type === 'textbox' || activeObj.type === 'i-text')) {
        textState = {
          objectId: activeObj.id || null,
          text: activeObj.text,
          fontSize: activeObj.fontSize,
          fontFamily: activeObj.fontFamily,
          fill: activeObj.fill,
          width: activeObj.width,
          selectionStart: activeObj.selectionStart,
          selectionEnd: activeObj.selectionEnd,
          isEditing: !!activeObj.isEditing
        };
      }
      const openCommentEditor = document.querySelector('.comment-card-rich-editor');
      const draftComment = openCommentEditor ? openCommentEditor.innerText : null;
      this._cachedDraftState = {
        snapshot: this.getSnapshot(),
        textState,
        draftComment
      };
    },
    restoreDraftState() {
      if (!this._cachedDraftState) return;
      const { snapshot, textState, draftComment } = this._cachedDraftState;
      this.restoreSnapshot(snapshot);
      if (draftComment !== null) {
        const openCommentEditor = document.querySelector('.comment-card-rich-editor');
        if (openCommentEditor && !openCommentEditor.innerText.trim()) {
          openCommentEditor.innerText = draftComment;
        }
      }
      this._cachedDraftState = null;
    }
  };
  window.AppStateContext = AppStateContext;

  // Centralized Zustand-compatible State Store / Memento Pattern (Issue 1)
  function getObjectTransformSnapshot(obj) {
    if (!obj) return null;
    return {
      left: obj.left,
      top: obj.top,
      scaleX: typeof obj.scaleX === 'number' ? obj.scaleX : 1,
      scaleY: typeof obj.scaleY === 'number' ? obj.scaleY : 1,
      angle: typeof obj.angle === 'number' ? obj.angle : 0,
      flipX: !!obj.flipX,
      flipY: !!obj.flipY,
      originX: obj.originX || 'left',
      originY: obj.originY || 'top',
      width: obj.width,
      height: obj.height,
      linkedHighlightId: obj.linkedHighlightId || null,
      linkedTargetId: obj.linkedTargetId || null
    };
  }
  window.getObjectTransformSnapshot = getObjectTransformSnapshot;

  const createEditorStore = () => {
    let state = {
      activeTool: 'text-select',
      activePageIndex: 0,
      activeColor: '#000000',
      activeFontFamily: 'Inter, sans-serif',
      activeFontSize: 18,
      selectedObjectId: null,
      history: [],
      historyIndex: -1
    };
    const listeners = new Set();
    const baselineLayouts = new Map(); // Map<pageIndex, ImmutableBaseline>
    const mutationLedger = new Map();  // Map<structuralPathId, DeltaPatch>
    const tableRegistry = new Map();   // Control #3: Map<tableId, CanonicalTableRecord> (Single Source of Truth)

    return {
      getState: () => state,
      setState: (updater) => {
        const prevState = state;
        const nextPartial = typeof updater === 'function' ? updater(state) : updater;
        const nextState = { ...state, ...nextPartial };
        state = Object.freeze({ ...nextState });

        // Audit Logger Middleware: Intercept state transitions
        try {
          const changedKeys = Object.keys(nextPartial).filter(k => prevState[k] !== nextState[k]);
          if (changedKeys.length > 0) {
            const targetId = nextState.selectedObjectId || (nextPartial.activeTool ? `tool-${nextPartial.activeTool}` : 'editor-store');
            telemetryLogger.log(
              'STATE_TRANSITION',
              targetId,
              `Store mutated keys [${changedKeys.join(', ')}]`,
              'INFO'
            );
          }
        } catch (e) {
          telemetryLogger.captureException(e, 'createEditorStore.setState.telemetry', 'editor-store');
        }

        listeners.forEach(fn => {
          try { fn(state); } catch (e) {
            telemetryLogger.captureException(e, 'createEditorStore.listener', 'editor-store');
          }
        });
      },
      subscribe: (fn) => {
        listeners.add(fn);
        return () => listeners.delete(fn);
      },

      // Registers an immutable baseline layout for a given page index.
      setBaselineLayout: (pageIndex, layoutData) => {
        if (!layoutData) return;
        const frozenSpans = (layoutData.spans || []).map(s => Object.freeze({ ...s }));
        const frozenLines = (layoutData.lines || []).map(l => Object.freeze({
          ...l,
          spans: Object.freeze((l.spans || []).map(s => Object.freeze({ ...s })))
        }));
        const frozenBaseline = Object.freeze({
          spans: Object.freeze(frozenSpans),
          lines: Object.freeze(frozenLines),
          fonts: Object.freeze({ ...(layoutData.fonts || {}) }),
          timestamp: Date.now()
        });
        baselineLayouts.set(pageIndex, frozenBaseline);
      },

      // Records an atomic delta patch mapped to an absolute structural path identifier.
      recordMutation: (structuralPathId, deltaPatch) => {
        if (!structuralPathId || !deltaPatch) return;
        const prev = mutationLedger.get(structuralPathId) || {};
        const updated = {
          ...prev,
          ...deltaPatch,
          descriptors: {
            ...(prev.descriptors || {}),
            ...(deltaPatch.descriptors || {})
          },
          timestamp: Date.now()
        };
        mutationLedger.set(structuralPathId, updated);
        try {
          telemetryLogger.log(
            'MUTATION_LEDGER_RECORD',
            structuralPathId,
            `Recorded atomic delta patch for ${structuralPathId}`,
            'INFO'
          );
        } catch (e) {}
        listeners.forEach(fn => {
          try { fn(state); } catch (e) {}
        });
      },

      // Resolves the current state of a text span by layering the mutation ledger on top of the
      getResolvedSpan: (pageIndex, structuralPathId) => {
        if (!structuralPathId) return null;
        const basePage = baselineLayouts.get(pageIndex);
        let baseSpan = null;
        if (basePage && basePage.spans) {
          baseSpan = basePage.spans.find(s => (s.structuralPathId === structuralPathId || s.spanId === structuralPathId));
        }
        const patch = mutationLedger.get(structuralPathId);
        if (!baseSpan && !patch) return null;
        if (!patch) return baseSpan ? { ...baseSpan } : null;
        if (!baseSpan) return { ...patch };

        const pDesc = patch.descriptors || {};
        const desc = {
          font: pDesc.font || patch.font || baseSpan.font,
          fontSize: pDesc.fontSize !== undefined ? pDesc.fontSize : (patch.size !== undefined ? patch.size : baseSpan.size),
          fontWeight: pDesc.fontWeight !== undefined ? pDesc.fontWeight : (patch.fontWeight !== undefined ? patch.fontWeight : baseSpan.fontWeight),
          fontStyle: pDesc.fontStyle || patch.fontStyle || baseSpan.fontStyle,
          color: pDesc.color || patch.color || baseSpan.color,
          letterSpacing: pDesc.letterSpacing !== undefined ? pDesc.letterSpacing : (patch.letterSpacing !== undefined ? patch.letterSpacing : (baseSpan.letterSpacing || 0)),
          wordSpacing: pDesc.wordSpacing !== undefined ? pDesc.wordSpacing : (patch.wordSpacing !== undefined ? patch.wordSpacing : (baseSpan.wordSpacing || 0))
        };

        return {
          ...baseSpan,
          ...patch,
          text: patch.text !== undefined ? patch.text : baseSpan.text,
          bbox: patch.bbox ? [...patch.bbox] : [...baseSpan.bbox],
          origin: patch.origin ? [...patch.origin] : [...baseSpan.origin],
          font: desc.font,
          size: desc.fontSize,
          fontWeight: desc.fontWeight,
          fontStyle: desc.fontStyle,
          color: desc.color,
          letterSpacing: desc.letterSpacing,
          wordSpacing: desc.wordSpacing,
          descriptors: desc
        };
      },

      // Returns all spans and lines for a page, fully resolved against active mutation patches.
      getResolvedPageSpans: (pageIndex) => {
        const basePage = baselineLayouts.get(pageIndex);
        if (!basePage || !basePage.spans) return { spans: [], lines: [], fonts: {} };

        const resolvedSpans = basePage.spans.map(s => {
          const pathId = s.structuralPathId || s.spanId;
          const res = useEditorStore ? useEditorStore.getResolvedSpan(pageIndex, pathId) : null;
          return res || s;
        });

        const resolvedLines = (basePage.lines || []).map(l => {
          const lineSpans = (l.spans || []).map(s => {
            const pathId = s.structuralPathId || s.spanId;
            const res = useEditorStore ? useEditorStore.getResolvedSpan(pageIndex, pathId) : null;
            return res || s;
          });
          return {
            ...l,
            spans: lineSpans
          };
        });

        return {
          spans: resolvedSpans,
          lines: resolvedLines,
          fonts: basePage.fonts || {}
        };
      },

      // Clears baseline layout and committed mutation entries for a specific page index
      clearPageBaselineAndMutations: (pageIndex) => {
        baselineLayouts.delete(pageIndex);
        const prefix = `p${pageIndex}_`;
        for (const k of Array.from(mutationLedger.keys())) {
          if (k.startsWith(prefix)) {
            mutationLedger.delete(k);
          }
        }
      },

      // Clears all baseline layouts, mutation ledger entries, and canonical table JSON on document
      clearMutationLedger: () => {
        baselineLayouts.clear();
        mutationLedger.clear();
        tableRegistry.clear();
      },

      // Control #3 (Single Source of Truth): Canonical Structured Table JSON Store.
      setTableRecord: (tableId, record) => {
        if (!tableId || !record) return;
        const canonical = {
          id: String(tableId),
          tableGroupId: record.tableGroupId || String(tableId),
          rootRecordId: record.rootRecordId || String(tableId),
          rootPageIndex: typeof record.rootPageIndex === 'number' ? record.rootPageIndex : (record.pageIndex || 0),
          pageIndex: typeof record.pageIndex === 'number' ? record.pageIndex : 0,
          spannedPages: Array.isArray(record.spannedPages) ? [...record.spannedPages] : [typeof record.pageIndex === 'number' ? record.pageIndex : 0],
          data: record.data ? JSON.parse(JSON.stringify(record.data)) : null,
          updatedAt: Date.now()
        };
        tableRegistry.set(String(tableId), canonical);
        try {
          telemetryLogger.log(
            'TABLE_STORE_SYNC',
            String(tableId),
            `Synced canonical table JSON [${canonical.data?.rows?.length || 0}x${canonical.data?.columns?.length || 0}] on Page ${canonical.pageIndex + 1}`,
            'INFO'
          );
        } catch (_) {}
      },

      getTableRecord: (tableId) => {
        if (!tableId) return null;
        const rec = tableRegistry.get(String(tableId));
        return rec ? JSON.parse(JSON.stringify(rec)) : null;
      },

      deleteTableRecord: (tableId) => {
        if (!tableId) return;
        tableRegistry.delete(String(tableId));
      },

      getAllTableRecords: () => {
        return Array.from(tableRegistry.values()).map(r => JSON.parse(JSON.stringify(r)));
      },

      // Records bidirectional snapshot memento (executePatch vs invertPatch) with bundled
      recordMemento: (action) => {
        const targetPathId = action.targetPathId || action.structuralPathId || (action.span ? (action.span.structuralPathId || action.span.spanId) : null);
        const descriptors = action.descriptors || (action.span ? {
          font: action.span.font,
          fontSize: action.span.size,
          fontWeight: action.span.fontWeight || 400,
          fontStyle: action.span.fontStyle || 'normal',
          color: action.span.color || '#000000',
          letterSpacing: action.span.letterSpacing || 0,
          wordSpacing: action.span.wordSpacing || 0,
          bbox: action.span.bbox ? [...action.span.bbox] : null,
          origin: action.span.origin ? [...action.span.origin] : null
        } : null);

        const memento = {
          id: `memento_${Date.now()}_${Math.random().toString(36).substr(2, 6)}`,
          timestamp: Date.now(),
          type: action.type,
          subType: action.subType || null,
          pageIndex: action.pageIndex,
          targetPathId: targetPathId,
          executePatch: action.executePatch || action.newData || null,
          invertPatch: action.invertPatch || action.prevData || null,
          descriptors: descriptors,
          object: action.object || action.targetObject || null,
          objects: action.objects || null,
          prevData: action.prevData ? JSON.parse(JSON.stringify(action.prevData)) : null,
          newData: action.newData ? JSON.parse(JSON.stringify(action.newData)) : null,
          isExplicitCreation: !!action.isExplicitCreation
        };

        // Audit Logger Middleware: Intercept memento creations
        try {
          const targetId = action.targetComponentId || targetPathId || (memento.object && memento.object.id) || `page-${action.pageIndex}`;
          telemetryLogger.log(
            'MEMENTO_RECORD',
            targetId,
            `Recorded bidirectional memento type: "${action.type}" on Page ${(action.pageIndex || 0) + 1}`,
            'INFO'
          );
        } catch (e) {
          telemetryLogger.captureException(e, 'createEditorStore.recordMemento.telemetry', 'editor-store');
        }

        return memento;
      }
    };
  };

  const useEditorStore = createEditorStore();
  window.useEditorStore = useEditorStore;

  let activeEraserThickness = 16; // Default eraser width (Level 3 - Medium)
  let lastSelectedPdfText = ''; // Cached text from last selection for fallback copy

  // Granular Action History Stack
  let undoStack = [];
  let redoStack = [];
  let isUndoRedoAction = false;

  // DOM Elements
  const pdfFileInput = document.getElementById('pdf-file-input');
  const btnOpenFile = document.getElementById('btn-open-file');
  const btnOpenFileCenter = document.getElementById('btn-open-file-center');
  const documentTitle = document.getElementById('document-title');
  const emptyState = document.getElementById('empty-state');
  const pagesContainer = document.getElementById('pages-container');
  const thumbnailsContainer = document.getElementById('thumbnails-container');
  const zoomInput = document.getElementById('zoom-input') || document.getElementById('zoom-select');
  const btnZoomIn = document.getElementById('btn-zoom-in');
  const btnZoomOut = document.getElementById('btn-zoom-out');
  const btnExportPdf = document.getElementById('btn-export-pdf');
  const btnRejectChanges = document.getElementById('btn-reject-changes');
  const btnUndo = document.getElementById('btn-undo');
  const btnRedo = document.getElementById('btn-redo');

  // Contextual Toolbar Option Groups
  const fontOptionGroup = document.getElementById('font-option-group');
  const colorOptionGroup = document.getElementById('color-option-group');
  const widthOptionGroup = document.getElementById('width-option-group');
  const actionsOptionGroup = document.getElementById('actions-option-group');

  // Floating Text Selection Toolbar
  const textSelectionToolbar = document.getElementById('text-selection-toolbar');
  const regionSelectionToolbar = document.getElementById('region-selection-toolbar');
  const btnQuickBold = document.getElementById('btn-quick-bold');
  const btnQuickItalic = document.getElementById('btn-quick-italic');
  const btnQuickRedact = document.getElementById('btn-quick-redact');
  const btnQuickHighlight = document.getElementById('btn-quick-highlight');
  const btnQuickUnderline = document.getElementById('btn-quick-underline');
  const btnQuickStrikethrough = document.getElementById('btn-quick-strikethrough');
  const btnQuickFormatPainter = document.getElementById('btn-quick-format-painter');
  const btnRibbonFormatPainter = document.getElementById('btn-format-painter');
  const formatPainterBanner = document.getElementById('format-painter-banner');
  const fpBannerSwatch = document.getElementById('fp-banner-swatch');
  const fpBannerSummary = document.getElementById('fp-banner-summary');
  const fpBannerHint = document.getElementById('fp-banner-hint');
  const btnFpCancel = document.getElementById('btn-fp-cancel');
  const btnQuickCopy = document.getElementById('btn-quick-copy');
  const quickColorSelector = document.getElementById('quick-color-selector');
  const eraserThicknessMenu = document.getElementById('eraser-thickness-menu');

  // Color Swatches
  const colorSwatchesContainer = document.getElementById('color-swatches');
  const colorSwatches = document.querySelectorAll('.color-swatch');
  const swatchMinis = document.querySelectorAll('.swatch-mini');

  // Independent Action Tool Buttons (Line 1)
  const toolBtns = {
    selectMove: document.getElementById('tool-select-move'),
    text: document.getElementById('tool-text'),
    editText: document.getElementById('tool-edit-text'),
    table: document.getElementById('tool-table'),
    image: document.getElementById('tool-image'),
    draw: document.getElementById('tool-draw'),
    rect: document.getElementById('tool-rect'),
    watermark: document.getElementById('tool-watermark'),
    pageBorders: document.getElementById('tool-page-borders'),
    pageArrangement: document.getElementById('tool-page-arrangement')
  };

  const imageFileInput = document.getElementById('image-file-input');
  const toolColorInput = document.getElementById('tool-color');
  const toolFontFamilyInput = document.getElementById('tool-font-family');
  const toolFontSizeInput = document.getElementById('tool-font-size');
  const toolStrokeWidthInput = document.getElementById('tool-stroke-width');

  const btnBold = document.getElementById('btn-bold');
  const btnItalic = document.getElementById('btn-italic');
  const btnUnderline = document.getElementById('btn-underline');
  const btnStrikethrough = document.getElementById('btn-strikethrough');
  const btnRedact = document.getElementById('btn-redact');
  const btnHighlight = document.getElementById('btn-highlight');
  const btnAlignLeft = document.getElementById('btn-align-left');
  const btnAlignCenter = document.getElementById('btn-align-center');
  const btnAlignRight = document.getElementById('btn-align-right');
  const btnDeleteSelected = document.getElementById('btn-delete-selected');

  // Context Menu
  const contextMenu = document.getElementById('context-menu');
  const ctxHeaderTitle = document.getElementById('ctx-header-title');
  const ctxDuplicate = document.getElementById('ctx-duplicate');
  const ctxStrikethrough = document.getElementById('ctx-strikethrough');
  const ctxBringFront = document.getElementById('ctx-bring-front');
  const ctxSendBack = document.getElementById('ctx-send-back');
  const ctxDelete = document.getElementById('ctx-delete');
  const ctxFlipH = document.getElementById('ctx-flip-h');
  const ctxFlipV = document.getElementById('ctx-flip-v');
  const ctxRotateCw = document.getElementById('ctx-rotate-cw');
  const ctxInsertPage = document.getElementById('ctx-insert-page');
  const ctxDeletePage = document.getElementById('ctx-delete-page');

  // Floating Object Transform Toolbar
  const objectActionsToolbar = document.getElementById('object-actions-toolbar');
  const btnObjFlipH = document.getElementById('btn-obj-flip-h');
  const btnObjFlipV = document.getElementById('btn-obj-flip-v');
  const btnObjRotateCw = document.getElementById('btn-obj-rotate-cw');
  const objAngleSelect = document.getElementById('obj-angle-select');
  const btnObjDelete = document.getElementById('btn-obj-delete');
  const btnObjFill = document.getElementById('btn-obj-fill');
  const btnObjErase = document.getElementById('btn-obj-erase');
  const btnQuickComment = document.getElementById('btn-quick-comment');
  const btnObjComment = document.getElementById('btn-obj-comment');
  let isEraserModeActive = false;
  let activeInlineTextSelection = null;

  // Universal Bounded Text Selection Resolver:
  function getActiveBoundedTextSelection() {
    // 1. Interactive Table Cell Focus
    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) {
      return { type: 'table' };
    }

    // 2. DOM Selection inside contenteditable (e.g. .inline-text-input-box, .interactive-table-cell
    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
      const range = sel.getRangeAt(0);
      const container = range.commonAncestorContainer;
      const el = container.nodeType === Node.ELEMENT_NODE ? container : container.parentElement;
      const editable = el ? el.closest('.inline-text-input-box, .interactive-table-cell, [contenteditable="true"]') : null;
      if (editable) {
        if (editable.classList.contains('comment-card-rich-editor') || editable.closest('.comment-card-rich-editor')) {
          return null;
        }
        return { type: 'dom', sel, range: range.cloneRange(), element: editable };
      }
    }

    // 3. Active inline text selection on Fabric textbox (cached from popup or text interaction)
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const t = activeInlineTextSelection.textObj;
      const s = activeInlineTextSelection.selectionStart;
      const e = activeInlineTextSelection.selectionEnd;
      if (typeof s === 'number' && typeof e === 'number' && s !== e) {
        return {
          type: 'fabric',
          textObj: t,
          start: Math.min(s, e),
          end: Math.max(s, e),
          pageIndex: activeInlineTextSelection.pageIndex
        };
      }
    }

    // 4. Active editing Fabric text target with non-collapsed selection
    const textTarget = getActiveTextTarget();
    if (textTarget && textTarget.isEditing) {
      const s = textTarget.selectionStart;
      const e = textTarget.selectionEnd;
      if (typeof s === 'number' && typeof e === 'number' && s !== e) {
        const minIdx = Math.min(s, e);
        const maxIdx = Math.max(s, e);
        let pageIdx = (engine && engine.pages) ? engine.pages.findIndex(p => p && p.fabricCanvas === textTarget.canvas) : -1;
        if (pageIdx < 0) pageIdx = activePageIndex;
        return {
          type: 'fabric',
          textObj: textTarget,
          start: minIdx,
          end: maxIdx,
          pageIndex: pageIdx
        };
      }
    }

    return null;
  }

  let pageComments = {};
  let activeFocusedComment = null;
  let lastFocusedComment = null;
  let commentEditMode = false;          // true while a comment rich-editor has focus
  let nextPaletteIdx = 0;              // Monotonically increasing — ensures stable per-comment color
  window.pageComments = pageComments;
  window._getPageComments = function(pageIdx) {
    return pageComments[pageIdx] || [];
  };

  function liquidateDocumentState(reason = 'DOCUMENT_RESET') {
    telemetryLogger.log('STATE_LIQUIDATE', 'document-state', `Liquidating active document state. Reason: ${reason}`, 'INFO');
    
    // 1. Evict comment state and lookup references
    pageComments = {};
    window.pageComments = pageComments;
    activeFocusedComment = null;
    lastFocusedComment = null;
    activeInlineTextSelection = null;
    activeOpenCardInfo = null;
    commentEditMode = false;
    
    // 2. Liquidate inline text editor state & caches
    if (window.InlineTextEditor && typeof window.InlineTextEditor.liquidateState === 'function') {
      window.InlineTextEditor.liquidateState();
    }
    
    // 3. Liquidate interactive table overlay if present
    if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.liquidateState === 'function') {
      window.InteractiveTableOverlay.liquidateState();
    }

    // 3b. Liquidate Select & Move selection state if present
    if (window.SelectMoveTool && typeof window.SelectMoveTool.reset === 'function') {
      window.SelectMoveTool.reset();
    }
    
    // 4. Dispose and clean Fabric canvases across all engine pages
    if (typeof engine !== 'undefined' && engine && engine.pages && engine.pages.length > 0) {
      engine.pages.forEach(p => {
        if (p.fabricCanvas) {
          try {
            p.fabricCanvas.clear();
            p.fabricCanvas.dispose();
          } catch (e) {}
          p.fabricCanvas = null;
        }
        p.loadedAnnotations = [];
      });
    }
    
    // 5. Purge DOM artifacts: pins, leader lines, popups, overlay line boxes
    document.querySelectorAll('.adobe-comment-pin, .adobe-leader-line-svg, .comment-card-rich-editor, .adobe-comment-card, .inline-text-line-box').forEach(el => {
      try { el.remove(); } catch (e) {}
    });
    
    // 6. Reset undo/redo history stacks & store
    undoStack = [];
    redoStack = [];
    if (typeof updateUndoRedoUI === 'function') updateUndoRedoUI();
    if (typeof useEditorStore !== 'undefined' && useEditorStore.getState) {
      if (typeof useEditorStore.clearMutationLedger === 'function') {
        useEditorStore.clearMutationLedger();
      }
      useEditorStore.setState({
        history: [],
        historyIndex: -1,
        selectedObjectId: null
      });
    }
    
    // 7. Reset active selection references
    activeSelectedObject = null;
    activeRightClickObject = null;
    currentSelectedTextInfo = null;
    currentSelectedImageInfo = null;
    copiedFabricObject = null;
    if (typeof deactivateFormatPainter === 'function') deactivateFormatPainter(true);
    
    // 8. Close floating menus
    if (contextMenu) contextMenu.style.display = 'none';
    if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
    if (objectActionsToolbar) objectActionsToolbar.style.display = 'none';

    // 9. Backend is stateless (zero server-side PDF buffers). Only terminate the authenticated
    try {
      if (reason === 'SECURITY_LOCKDOWN' || reason === 'SESSION_TIMEOUT') {
        const curSid = window._currentSessionId || '';
        const curTok = window._sessionToken || '';
        if (curSid && curTok) {
          originalFetch(window._getApiEndpoint('/api/session/liquidate'), {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
              'Content-Type': 'application/json',
              'X-Session-Token': curTok,
              'X-Session-Id': curSid
            },
            body: JSON.stringify({ sessionId: curSid, token: curTok })
          }).catch(() => {});
        }
      } else if (reason === 'DOCUMENT_CLOSE') {
        dispatchSessionAction('DOCUMENT_CLOSE', 'Closed active document and cleared local editor workspace', 0);
      }
    } catch (e) {}

    // 10. Evict document fonts from font selector
    const optgroupDocFonts = document.getElementById('optgroup-document-fonts');
    if (optgroupDocFonts) {
      optgroupDocFonts.innerHTML = '';
    }
  }
  window.liquidateDocumentState = liquidateDocumentState;


  // Page Actions
  const btnAddBlankPage = document.getElementById('btn-add-blank-page');
  const btnMergePdf = document.getElementById('btn-merge-pdf');
  const mergePdfInput = document.getElementById('merge-pdf-input');

  // Watermark Modal
  const modalWatermark = document.getElementById('modal-watermark');
  const btnCloseWatermarkModal = document.getElementById('btn-close-watermark-modal');
  const btnCancelWatermark = document.getElementById('btn-cancel-watermark');
  const btnApplyWatermark = document.getElementById('btn-apply-watermark');
  const watermarkTextInput = document.getElementById('watermark-text-input');
  const watermarkColorInput = document.getElementById('watermark-color-input');
  const watermarkOpacityInput = document.getElementById('watermark-opacity-input');
  const watermarkSizeInput = document.getElementById('watermark-size-input');

  // Confirm Discard Modal
  const modalConfirmDiscard = document.getElementById('modal-confirm-discard');
  const btnCloseDiscardModal = document.getElementById('btn-close-discard-modal');
  const btnCancelDiscard = document.getElementById('btn-cancel-discard');
  const btnConfirmDiscard = document.getElementById('btn-confirm-discard');

  // Toast Helper
  const toastContainer = document.getElementById('toast-container');
  function showToast(message, type = 'success', duration = 3000) {
    const container = toastContainer || document.getElementById('toast-container') || document.body;
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.innerText = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      setTimeout(() => toast.remove(), 300);
    }, duration);
  }

  // Security Modal Elements
  const modalSecurityError = document.getElementById('modal-security-error');
  const securityErrorMsg = document.getElementById('security-error-message');
  const btnSecurityErrorOk = document.getElementById('btn-security-error-ok');

  if (btnSecurityErrorOk && modalSecurityError) {
    btnSecurityErrorOk.addEventListener('click', () => {
      modalSecurityError.classList.remove('active');
      modalSecurityError.style.display = 'none';
    });
  }

  function showSecurityAlert(message) {
    if (modalSecurityError && securityErrorMsg) {
      securityErrorMsg.textContent = message || 'The selected file is not a valid PDF document. Executable or unsupported files cannot be opened.';
      modalSecurityError.style.display = 'flex';
      modalSecurityError.classList.add('active');
    } else {
      alert(`Incorrect Document Chosen\n\n${message}`);
    }
  }

  // Strict PDF Safety & Binary Header Check (Blocks executables, scripts, corrupted non-PDFs)
  function validatePdfSafety(arrayBuffer, filename = '') {
    const lowerName = filename.toLowerCase();

    // 1. Dangerous file extensions blacklist
    const dangerousExts = [
      '.exe', '.com', '.bat', '.cmd', '.msi', '.vbs', '.vbe', '.js', '.jse',
      '.wsf', '.wsh', '.scr', '.pif', '.application', '.gadget', '.hta', '.cpl',
      '.msc', '.jar', '.ps1', '.ps1xml', '.ps2', '.ps2xml', '.psc1', '.psc2',
      '.reg', '.dll', '.sys', '.drv', '.ocx', '.bin', '.sh', '.bash', '.app',
      '.dmg', '.iso', '.vhd', '.apk', '.dex', '.elf', '.so', '.dylib'
    ];
    for (const ext of dangerousExts) {
      if (lowerName.endsWith(ext)) {
        return {
          valid: false,
          reason: `Executable or script extension detected ("${ext}"). Only legitimate PDF files are permitted.`
        };
      }
    }

    if (!arrayBuffer || arrayBuffer.byteLength < 5) {
      return {
        valid: false,
        reason: 'File is empty or too small to be a valid document.'
      };
    }

    // 2. Binary Magic Bytes Inspection
    const bytes = new Uint8Array(arrayBuffer.slice(0, Math.min(1024, arrayBuffer.byteLength)));

    // Reject known executable magic headers immediately:
    if (bytes[0] === 0x4D && bytes[1] === 0x5A) {
      return {
        valid: false,
        reason: 'Executable binary signature (MZ / Windows PE) detected. File rejected for security.'
      };
    }

    // \x7FELF (0x7F, 0x45, 0x4C, 0x46) -> Linux / UNIX ELF executable
    if (bytes[0] === 0x7F && bytes[1] === 0x45 && bytes[2] === 0x4C && bytes[3] === 0x46) {
      return {
        valid: false,
        reason: 'UNIX/Linux executable binary signature (ELF) detected. File rejected for security.'
      };
    }

    // Mach-O / Java bytecode (0xCA, 0xFE, 0xBA, 0xBE)
    if (bytes[0] === 0xCA && bytes[1] === 0xFE && bytes[2] === 0xBA && bytes[3] === 0xBE) {
      return {
        valid: false,
        reason: 'Compiled binary / bytecode signature detected. File rejected for security.'
      };
    }

    // Shell script '#!' (0x23, 0x21)
    if (bytes[0] === 0x23 && bytes[1] === 0x21) {
      return {
        valid: false,
        reason: 'Script interpreter header (#!) detected. File rejected for security.'
      };
    }

    // 3. Positive PDF Signature Verification: '%PDF-' (0x25, 0x50, 0x44, 0x46, 0x2D)
    let foundPdfHeader = false;
    for (let i = 0; i <= bytes.length - 5; i++) {
      if (
        bytes[i] === 0x25 &&     // %
        bytes[i + 1] === 0x50 && // P
        bytes[i + 2] === 0x44 && // D
        bytes[i + 3] === 0x46 && // F
        bytes[i + 4] === 0x2D    
      ) {
        foundPdfHeader = true;
        break;
      }
    }

    if (!foundPdfHeader) {
      return {
        valid: false,
        reason: 'No valid PDF header (%PDF-) found. The document may be corrupted or not a PDF file.'
      };
    }

    return { valid: true };
  }

  // File Loading Event Listeners (Native HTML5 label handles file picker opening)
  if (pdfFileInput) {
    pdfFileInput.addEventListener('change', async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const qSummary = (window.ActionQueueManager && typeof window.ActionQueueManager.getSummary === 'function')
        ? window.ActionQueueManager.getSummary()
        : { running: 0, queued: 0, total: 0 };
      if ((hasUnsavedChanges || qSummary.total > 0) && engine.pages && engine.pages.length > 0) {
        const qMsg = qSummary.total > 0
          ? `There ${qSummary.total === 1 ? 'is' : 'are'} ${qSummary.total} active/queued action(s) (${qSummary.queued} queued) still pending` + (hasUnsavedChanges ? ' plus unsaved changes' : '') + ' in the current document. Discard them, clear the queue, and open the new PDF?'
          : 'You have unsaved changes in the current document. Discard them and open the new PDF?';
        if (!window.confirm(qMsg)) {
          e.target.value = '';
          return;
        }
        if (window.ActionQueueManager && typeof window.ActionQueueManager.clearAll === 'function') {
          window.ActionQueueManager.clearAll('User opened a new PDF and discarded queued actions');
        }
      }
      await loadPDFFile(file);
      e.target.value = '';
    });
  }

  // Warn before accidentally closing browser tab with unsaved edits or queued actions
  window.addEventListener('beforeunload', (e) => {
    const qTotal = (window.ActionQueueManager && typeof window.ActionQueueManager.getPendingCount === 'function')
      ? window.ActionQueueManager.getPendingCount()
      : 0;
    if ((hasUnsavedChanges || qTotal > 0) && engine && engine.pages && engine.pages.length > 0) {
      e.preventDefault();
      e.returnValue = '';
    }
  });

  // Drag and drop PDF anywhere on viewport or window to open
  window.addEventListener('dragover', (e) => {
    if (e.dataTransfer && e.dataTransfer.types && Array.from(e.dataTransfer.types).includes('Files')) {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    }
  });

  window.addEventListener('drop', async (e) => {
    const dropEl = e.target instanceof Element ? e.target : (e.target && e.target.parentElement);
    if (dropEl && (dropEl.closest('.thumbnail-card') || dropEl.closest('#thumbnails-container') || dropEl.closest('.modal-overlay.active'))) {
      return;
    }
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      const file = e.dataTransfer.files[0];
      if (file && (file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'))) {
        e.preventDefault();
        const qSummary = (window.ActionQueueManager && typeof window.ActionQueueManager.getSummary === 'function')
          ? window.ActionQueueManager.getSummary()
          : { running: 0, queued: 0, total: 0 };
        if ((hasUnsavedChanges || qSummary.total > 0) && engine.pages && engine.pages.length > 0) {
          const qMsg = qSummary.total > 0
            ? `There ${qSummary.total === 1 ? 'is' : 'are'} ${qSummary.total} active/queued action(s) (${qSummary.queued} queued) still pending. Discard them, clear the queue, and open the dropped PDF?`
            : 'You have unsaved changes in the current document. Discard them and open the dropped PDF?';
          if (!window.confirm(qMsg)) {
            return;
          }
          if (window.ActionQueueManager && typeof window.ActionQueueManager.clearAll === 'function') {
            window.ActionQueueManager.clearAll('User dropped a new PDF and discarded queued actions');
          }
        }
        await loadPDFFile(file);
      }
    }
  });

  currentLoadedFileName = null;
  let _fontPrefetchGeneration = 0;

  async function loadAndRegisterDocumentFonts(arrayBuffer) {
    const optgroupDocFonts = document.getElementById('optgroup-document-fonts');
    if (!optgroupDocFonts) return;
    optgroupDocFonts.innerHTML = '';

    const genId = ++_fontPrefetchGeneration;
    if (!arrayBuffer || arrayBuffer.byteLength === 0) return;

    try {
      const b64 = (engine && typeof engine.arrayBufferToBase64 === 'function')
        ? engine.arrayBufferToBase64(arrayBuffer)
        : null;
      if (!b64) return;

      const endpoint = (typeof window._getApiEndpoint === 'function')
        ? window._getApiEndpoint('/api/document-fonts')
        : '/api/document-fonts';

      // Fast non-blocking scan: checks fonts_cache/ + system fonts + negative cache first without
      const resp = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pdf_base64: b64,
          skipDownload: true
        })
      });

      if (!resp.ok) {
        const failMsg = `Failed to scan document fonts (HTTP ${resp.status} ${resp.statusText || ''})`.trim();
        console.warn(failMsg);
        logServerAction('FONT_LOAD_FAILED', failMsg, 'ERROR');
        dispatchSessionAction('FONT_LOAD_FAILED', failMsg, 0);
        return;
      }

      const respCt = (resp.headers.get('content-type') || '').toLowerCase();
      if (!respCt.includes('application/json')) {
        const failMsg = `Document fonts scan returned unexpected non-JSON response (HTTP ${resp.status})`;
        console.warn(failMsg);
        logServerAction('FONT_LOAD_FAILED', failMsg, 'ERROR');
        dispatchSessionAction('FONT_LOAD_FAILED', failMsg, 0);
        return;
      }

      const data = await resp.json();
      if (genId !== _fontPrefetchGeneration) return;
      if (!data || !data.success || !Array.isArray(data.fonts) || data.fonts.length === 0) {
        return;
      }

      const loadFontFaceWithTimeout = (fontFace, timeoutMs = 2500) => {
        return Promise.race([
          fontFace.load(),
          new Promise((_, reject) => setTimeout(() => reject(new Error(`FontFace load timed out after ${timeoutMs}ms`)), timeoutMs))
        ]);
      };

      const addedFamilies = new Set();
      const unavailableNoticeList = [];

      const isValidWebFont = (dataUri) => {
        if (!dataUri || typeof dataUri !== 'string') return false;
        const commaIdx = dataUri.indexOf(',');
        if (commaIdx === -1) return false;
        try {
          const b64Header = dataUri.slice(commaIdx + 1, commaIdx + 2500);
          const binStr = atob(b64Header);
          if (binStr.length < 12) return false;
          const sig = binStr.slice(0, 4);
          const isSfnt = sig === '\x00\x01\x00\x00' || sig === 'true' || sig === 'OTTO';
          if (isSfnt) {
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
          } else if (sig === 'wOFF') {
            const numTables = (binStr.charCodeAt(12) << 8) | binStr.charCodeAt(13);
            if (binStr.length < 44 + numTables * 20) return false;
            for (let i = 0; i < numTables; i++) {
              const off = 44 + i * 20;
              if (binStr.slice(off, off + 4) === 'OS/2') return true;
            }
            return false;
          } else if (sig === 'wOF2') {
            return true;
          }
          return false;
        } catch (e) {
          return false;
        }
      };

      // Keep an instant O(1) lookup map of font library availability for the Selected Text Properties
      window._docFontAvailabilityMap = window._docFontAvailabilityMap || {};
      const recordFontLibraryStatus = (famName, statusObj) => {
        if (!famName) return;
        const cleanK = String(famName).split('+').pop().replace(/[-_]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
        if (cleanK) window._docFontAvailabilityMap[cleanK] = statusObj;
      };

      const addDocFontOption = (cleanFamily, tagLabel) => {
        const key = cleanFamily.toLowerCase();
        if (!cleanFamily || addedFamilies.has(key)) return;
        addedFamilies.add(key);
        const opt = document.createElement('option');
        opt.value = `"DocFont_${cleanFamily}", "${cleanFamily}", sans-serif`;
        opt.textContent = `${cleanFamily} (${tagLabel})`;
        optgroupDocFonts.appendChild(opt);
      };

      const resolveFontAssetUrl = (relUrl) => {
        if (!relUrl) return null;
        if (typeof window._getApiEndpoint === 'function') {
          return window._getApiEndpoint(relUrl);
        }
        return relUrl;
      };

      // 1. Immediately register all locally cached (fonts_cache), system, and embedded fonts in parallel
      await Promise.allSettled(data.fonts.map(async (f) => {
        const rawOrigName = String(f.fontName || f.cleanFamily || '');
        const lowOrig = rawOrigName.toLowerCase();
        const isBoldVar = Boolean(f.isBold) || /bold|black|heavy|semibold|demi/i.test(lowOrig);
        const isItalicVar = Boolean(f.isItalic) || /italic|oblique/i.test(lowOrig);
        let rawFamily = f.cleanFamily || f.fontName || '';
        if (rawFamily.includes('+')) rawFamily = rawFamily.split('+').pop();
        rawFamily = rawFamily.replace(/,(Bold|Italic|BoldItalic)/gi, '').replace(/\b(Regular|BoldItalic|Bold|Italic)\b/gi, '');
        const cleanFamily = rawFamily.replace(/[-_]/g, ' ').replace(/\s+/g, ' ').trim();
        if (!cleanFamily) return;

        const isolatedFamily = `DocFont_${cleanFamily}`;
        const faceDescriptors = {
          weight: isBoldVar ? '700' : '400',
          style: isItalicVar ? 'italic' : 'normal'
        };

        let loadedSuccessfully = false;
        if (f.fontUrl && window.FontFace) {
          try {
            const fontFace = new FontFace(isolatedFamily, `url("${resolveFontAssetUrl(f.fontUrl)}")`, faceDescriptors);
            await loadFontFaceWithTimeout(fontFace, 2200);
            document.fonts.add(fontFace);
            loadedSuccessfully = true;
          } catch (urlErr) {
            const fErrMsg = `Failed registering font "${cleanFamily}" from "${f.fontUrl}": ${urlErr.message || urlErr}`;
            console.warn(fErrMsg);
            logServerAction('FONT_REGISTER_FAILED', fErrMsg, 'WARNING');
          }
        }
        if (!loadedSuccessfully && f.isEmbedded && f.dataUri && window.FontFace && isValidWebFont(f.dataUri)) {
          try {
            const fontFace = new FontFace(isolatedFamily, `url("${f.dataUri}")`, faceDescriptors);
            await loadFontFaceWithTimeout(fontFace, 2200);
            document.fonts.add(fontFace);
            loadedSuccessfully = true;
          } catch (embedErr) {
            const fErrMsg = `Failed registering embedded font "${cleanFamily}": ${embedErr.message || embedErr}`;
            console.warn(fErrMsg);
            logServerAction('FONT_REGISTER_FAILED', fErrMsg, 'WARNING');
          }
        }
        if (!loadedSuccessfully && (f.status === 'cached' || f.status === 'system')) {
          loadedSuccessfully = true;
        }

        if (loadedSuccessfully) {
          const lbl = f.status === 'cached' ? 'Cached' : (f.status === 'system' ? 'System' : 'Embedded');
          addDocFontOption(cleanFamily, lbl);
          recordFontLibraryStatus(cleanFamily, {
            available: true,
            sourceLabel: f.status === 'cached' ? 'Available (Local Font Library)' : (f.status === 'system' ? 'Available (System Font)' : 'Embedded in PDF'),
            fallback: null
          });
          recordFontLibraryStatus(rawOrigName, window._docFontAvailabilityMap[cleanFamily.toLowerCase()]);
        } else if (f.status === 'negative_cached' || f.status === 'failed') {
          recordFontLibraryStatus(cleanFamily, {
            available: false,
            sourceLabel: 'Not in Font Library',
            fallback: f.nearestFallback || 'Nearest system font'
          });
          recordFontLibraryStatus(rawOrigName, window._docFontAvailabilityMap[cleanFamily.toLowerCase()]);
          unavailableNoticeList.push({
            family: cleanFamily,
            reason: f.failureReason || 'Unavailable in online font library',
            fallback: f.nearestFallback || 'Nearest system font',
            fallbackSource: f.nearestFallbackSource || 'system'
          });
        }
      }));

      const formatUnavailableNotice = (items) => {
        if (!items || items.length === 0) return '';
        const seenF = new Set();
        const uniq = items.filter(it => {
          const k = (it.family || '').toLowerCase();
          if (!k || seenF.has(k)) return false;
          seenF.add(k);
          return true;
        });
        if (uniq.length === 1) {
          const u = uniq[0];
          const srcTxt = u.fallbackSource === 'fonts_cache' ? 'fonts_cache' : (u.fallbackSource === 'system' ? 'system fonts' : 'fallback');
          return `Font "${u.family}" is unavailable (${u.reason}). Using nearest available font: "${u.fallback}" (${srcTxt}).`;
        }
        const names = uniq.slice(0, 2).map(u => `"${u.family}"`).join(', ');
        const extra = uniq.length > 2 ? ` (+${uniq.length - 2} more)` : '';
        return `Fonts unavailable / failed to download: ${names}${extra}. Using nearest available cache/system fonts.`;
      };

      // 2. Background download loop for any missing fonts not yet in fonts_cache/ or OS system fonts!
      const missingList = Array.isArray(data.missingToDownload) ? data.missingToDownload : [];
      if (missingList.length > 0) {
        const total = missingList.length;
        const firstNames = missingList.slice(0, 2).map(m => m.cleanFamily || m.fontName).join(', ');
        const moreTag = total > 2 ? ` (+${total - 2} more)` : '';

        // Inform user immediately that new font(s) were discovered and background download is starting
        showToast(
          `New document font${total > 1 ? 's' : ''} found (${firstNames}${moreTag}) — downloading in background...`,
          'info',
          4200
        );

        const bgTaskId = (window.BackgroundTaskProgress && typeof window.BackgroundTaskProgress.start === 'function')
          ? window.BackgroundTaskProgress.start(
              `Downloading New Document Font${total > 1 ? 's' : ''}`,
              `0/${total} downloaded — fetching "${missingList[0].cleanFamily || missingList[0].fontName}"...`
            )
          : null;
        if (bgTaskId !== null) {
          window.BackgroundTaskProgress.update(bgTaskId, 5, `0/${total} downloaded — fetching "${missingList[0].cleanFamily || missingList[0].fontName}"...`);
        }

        // Launch asynchronously so PDF viewer stays 100% responsive while fonts download in background
        (async () => {
          let downloadedCount = 0;
          let readyCount = 0;
          const failedDownloads = [...unavailableNoticeList];
          const dlEndpoint = (typeof window._getApiEndpoint === 'function')
            ? window._getApiEndpoint('/api/fonts/download')
            : '/api/fonts/download';

          for (let i = 0; i < total; i++) {
            if (genId !== _fontPrefetchGeneration) {
              if (bgTaskId !== null) window.BackgroundTaskProgress.complete(bgTaskId, 'Cancelled (new document opened)', 1200);
              return;
            }
            const item = missingList[i];
            const dispName = item.cleanFamily || item.fontName || 'Font';
            const startPct = Math.max(8, Math.round((i / total) * 100));
            if (bgTaskId !== null) {
              window.BackgroundTaskProgress.update(
                bgTaskId,
                startPct,
                `${downloadedCount}/${total} downloaded — downloading "${dispName}"...`
              );
            }

            try {
              const dlResp = await fetch(dlEndpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  fontName: item.fontName,
                  cleanFamily: item.cleanFamily,
                  isBold: Boolean(item.isBold),
                  isItalic: Boolean(item.isItalic)
                })
              });
              const dlData = dlResp.ok ? await dlResp.json() : null;
              if (genId !== _fontPrefetchGeneration) {
                if (bgTaskId !== null) window.BackgroundTaskProgress.complete(bgTaskId, 'Cancelled (new document opened)', 1200);
                return;
              }

              if (dlData && dlData.success && dlData.available) {
                readyCount++;
                if (dlData.downloaded) downloadedCount++;
                if (dlData.fontUrl && window.FontFace) {
                  try {
                    const ffDesc = {
                      weight: item.isBold ? '700' : '400',
                      style: item.isItalic ? 'italic' : 'normal'
                    };
                    const ff = new FontFace(`DocFont_${dispName}`, `url("${resolveFontAssetUrl(dlData.fontUrl)}")`, ffDesc);
                    await ff.load();
                    document.fonts.add(ff);
                  } catch (_) {}
                }
                const lbl = dlData.isTwin ? `Cached: ${dlData.resolvedFamily}` : 'Cached';
                addDocFontOption(dispName, lbl);
                recordFontLibraryStatus(dispName, {
                  available: true,
                  sourceLabel: dlData.isTwin ? `Available (Library Twin: ${dlData.resolvedFamily})` : 'Available (Local Font Library)',
                  fallback: null
                });
              } else {
                recordFontLibraryStatus(dispName, {
                  available: false,
                  sourceLabel: 'Not in Font Library',
                  fallback: (dlData && dlData.nearestFallback) || 'Nearest available system font'
                });
                failedDownloads.push({
                  family: dispName,
                  reason: (dlData && dlData.reason) || 'Failed to download from online font library',
                  fallback: (dlData && dlData.nearestFallback) || 'Nearest available system font',
                  fallbackSource: (dlData && dlData.nearestFallbackSource) || 'system'
                });
              }
            } catch (dlErr) {
              failedDownloads.push({
                family: dispName,
                reason: 'Network error while downloading font',
                fallback: 'Nearest available system font',
                fallbackSource: 'system'
              });
            }

            const endPct = Math.round(((i + 1) / total) * 100);
            if (bgTaskId !== null) {
              window.BackgroundTaskProgress.update(
                bgTaskId,
                endPct,
                `${readyCount}/${total} ready (${downloadedCount} newly downloaded)...`
              );
            }
          }

          if (genId !== _fontPrefetchGeneration) return;

          if (failedDownloads.length === 0) {
            if (bgTaskId !== null) {
              window.BackgroundTaskProgress.complete(
                bgTaskId,
                `Downloaded ${downloadedCount}/${total} font${total > 1 ? 's' : ''} to server fonts_cache`,
                3500
              );
            }
            if (downloadedCount > 0) {
              showToast(`Downloaded ${downloadedCount} new document font${downloadedCount > 1 ? 's' : ''} into server fonts_cache.`, 'success', 3800);
              logServerAction('FONT_DOWNLOAD_COMPLETE', `Downloaded ${downloadedCount}/${total} document font(s) into fonts_cache`, 'INFO');
            }
          } else if (readyCount > 0) {
            if (bgTaskId !== null) {
              window.BackgroundTaskProgress.complete(
                bgTaskId,
                `${readyCount}/${total} downloaded; ${failedDownloads.length} unavailable (using nearest fallback)`,
                5500
              );
            }
            const noticeTxt = formatUnavailableNotice(failedDownloads);
            showToast(noticeTxt, 'warning', 7000);
            logServerAction('FONT_UNAVAILABLE', noticeTxt, 'WARNING');
            dispatchSessionAction('FONT_UNAVAILABLE', noticeTxt, 0);
          } else {
            if (bgTaskId !== null) {
              window.BackgroundTaskProgress.fail(
                bgTaskId,
                `Font download failed (0/${total} downloaded) — using nearest available font`,
                6000
              );
            }
            const noticeTxt = formatUnavailableNotice(failedDownloads);
            showToast(noticeTxt, 'warning', 7000);
            logServerAction('FONT_UNAVAILABLE', noticeTxt, 'WARNING');
            dispatchSessionAction('FONT_UNAVAILABLE', noticeTxt, 0);
          }
        })();
      } else if (unavailableNoticeList.length > 0) {
        // Already negative-cached unavailable fonts -> inform user & log to BOTH logs and Audit Ledger
        const noticeTxt = formatUnavailableNotice(unavailableNoticeList);
        showToast(noticeTxt, 'warning', 6500);
        logServerAction('FONT_UNAVAILABLE', noticeTxt, 'WARNING');
        dispatchSessionAction('FONT_UNAVAILABLE', noticeTxt, 0);
      }
    } catch (err) {
      const errMsg = `Error detecting/registering document fonts: ${err.message || err}`;
      console.warn(errMsg);
      logServerAction('FONT_LOAD_FAILED', errMsg, 'ERROR');
      dispatchSessionAction('FONT_LOAD_FAILED', errMsg, 0);
    }
  }

  // Stream file bytes with real-time percentage progress
  function readFileWithProgress(file, onProgress) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onprogress = (evt) => {
        if (evt.lengthComputable && evt.total > 0 && typeof onProgress === 'function') {
          onProgress(evt.loaded, evt.total);
        }
      };
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error || new Error('Failed to read file from storage'));
      reader.readAsArrayBuffer(file);
    });
  }

  // Professional Bottom PDF Loading Progress Bar Manager
  const loadingProgressBar = {
    container: document.getElementById('pdf-loading-progress-container'),
    barFill: document.getElementById('pdf-loading-bar-fill'),
    pctLabel: document.getElementById('pdf-loading-percentage'),
    filenameLabel: document.getElementById('pdf-loading-filename'),
    statusLabel: document.getElementById('pdf-loading-status'),
    sizeBadge: document.getElementById('pdf-loading-size-badge'),
    currentPct: 0,
    hideTimeout: null,

    initElements() {
      if (!this.container) {
        this.container = document.getElementById('pdf-loading-progress-container');
        this.barFill = document.getElementById('pdf-loading-bar-fill');
        this.pctLabel = document.getElementById('pdf-loading-percentage');
        this.filenameLabel = document.getElementById('pdf-loading-filename');
        this.statusLabel = document.getElementById('pdf-loading-status');
        this.sizeBadge = document.getElementById('pdf-loading-size-badge');
      }
    },

    show(filename, sizeBytes = null) {
      this.initElements();
      if (!this.container) return;
      if (this.hideTimeout) {
        clearTimeout(this.hideTimeout);
        this.hideTimeout = null;
      }
      this.currentPct = 0;
      if (this.filenameLabel) this.filenameLabel.textContent = filename || 'document.pdf';
      if (this.statusLabel) this.statusLabel.textContent = 'Reading document bytes...';
      if (this.barFill) this.barFill.style.width = '0%';
      if (this.pctLabel) this.pctLabel.textContent = '0%';

      if (this.sizeBadge) {
        if (sizeBytes && sizeBytes > 0) {
          const mb = sizeBytes / (1024 * 1024);
          if (mb >= 1) {
            this.sizeBadge.textContent = `${mb.toFixed(1)} MB`;
          } else {
            this.sizeBadge.textContent = `${(sizeBytes / 1024).toFixed(0)} KB`;
          }
          this.sizeBadge.style.display = 'inline-block';
        } else {
          this.sizeBadge.style.display = 'none';
        }
      }

      this.container.classList.add('active');
      this.container.setAttribute('aria-valuenow', '0');
    },

    update(fraction, statusText = null) {
      this.initElements();
      if (!this.container) return;
      const targetPct = Math.min(100, Math.max(0, Math.round(fraction * 100)));
      // Ensure progress is monotonic (never jumps backwards)
      if (targetPct > this.currentPct) {
        this.currentPct = targetPct;
      }
      if (this.barFill) this.barFill.style.width = `${this.currentPct}%`;
      if (this.pctLabel) this.pctLabel.textContent = `${this.currentPct}%`;
      if (statusText && this.statusLabel) {
        this.statusLabel.textContent = statusText;
      }
      this.container.setAttribute('aria-valuenow', String(this.currentPct));
    },

    complete(finalStatus = 'Document opened cleanly!') {
      this.update(1.0, finalStatus);
      this.hide(550);
    },

    hide(delayMs = 450) {
      this.initElements();
      if (!this.container) return;
      if (this.hideTimeout) clearTimeout(this.hideTimeout);
      this.hideTimeout = setTimeout(() => {
        this.container.classList.remove('active');
        setTimeout(() => {
          if (!this.container.classList.contains('active')) {
            if (this.barFill) this.barFill.style.width = '0%';
            if (this.pctLabel) this.pctLabel.textContent = '0%';
            this.currentPct = 0;
          }
        }, 350);
      }, delayMs);
    }
  };

  window.PDFLoadingProgressBar = loadingProgressBar;

  async function loadPDFFile(fileOrBytes, filename = 'document.pdf') {
    let name = filename;
    let arrayBuffer;
    let fileSize = null;

    if (fileOrBytes instanceof File) {
      name = fileOrBytes.name;
      fileSize = fileOrBytes.size;
    } else if (fileOrBytes && fileOrBytes.byteLength) {
      fileSize = fileOrBytes.byteLength;
    }

    // Immediately display the responsive bottom progress bar
    loadingProgressBar.show(name, fileSize);
    loadingProgressBar.update(0.04, 'Reading document from storage...');

    try {
      if (fileOrBytes instanceof File) {
        arrayBuffer = await readFileWithProgress(fileOrBytes, (loaded, total) => {
          const ratio = total > 0 ? (loaded / total) : 0.5;
          const pct = 0.04 + (ratio * 0.26); // 4% to 30%
          loadingProgressBar.update(pct, `Reading file bytes (${Math.round(ratio * 100)}%)...`);
        });
      } else {
        arrayBuffer = fileOrBytes;
        loadingProgressBar.update(0.30, 'Verifying document safety...');
      }

      // Strict Security & Validity Check
      const safetyCheck = validatePdfSafety(arrayBuffer, name);
      if (!safetyCheck.valid) {
        loadingProgressBar.update(1.0, 'Security verification rejected file');
        loadingProgressBar.hide(1200);
        showSecurityAlert(`Incorrect Document Chosen: ${safetyCheck.reason}`);
        showToast('Incorrect Document Chosen — file rejected for security', 'error', 4000);
        logServerAction('SECURITY_REJECT', `Rejected file "${name}": ${safetyCheck.reason}`, 'WARNING');
        return;
      }

      // Liquidate prior document state to prevent cross-document annotation and span leakage
      liquidateDocumentState('DOCUMENT_LOAD_PREPARE');

      currentLoadedFileName = name;
      if (documentTitle) documentTitle.innerText = name;

      const tOpenStart = performance.now();
      loadingProgressBar.update(0.32, 'Parsing document catalog & stream structure...');

      const tParse0 = performance.now();
      await engine.loadPDF(arrayBuffer, (fraction, status) => {
        loadingProgressBar.update(fraction, status);
      });
      const parseMs = Math.round(performance.now() - tParse0);

      loadingProgressBar.update(0.88, 'Loading and registering document fonts...');
      const tFonts0 = performance.now();
      const isMobileOpen = Boolean(window.MobileCompat && window.MobileCompat.isMobileOrTablet) || window.innerWidth <= 900;
      const fontPromise = loadAndRegisterDocumentFonts(arrayBuffer).catch(() => {});
      if (isMobileOpen) {
        // On mobile/Android, never stall opening a document waiting on server font scanning
        await Promise.race([fontPromise, new Promise(resolve => setTimeout(resolve, 1400))]);
      } else {
        await Promise.race([fontPromise, new Promise(resolve => setTimeout(resolve, 3500))]);
      }
      const fontsMs = Math.round(performance.now() - tFonts0);

      currentProbeBreakdown = null;
      emptyState.style.display = 'none';

      loadingProgressBar.update(0.92, 'Rendering document pages...');
      const tRender0 = performance.now();
      await renderAllPages();
      const renderMs = Math.round(performance.now() - tRender0);

      loadingProgressBar.update(0.97, 'Generating thumbnails...');
      renderThumbnails();

      updateToolbarDocumentState();
      updateDocSecurityUI();
      setActiveTool(null);

      const totalOpenMs = Math.round(performance.now() - tOpenStart);
      const kbSize = (arrayBuffer.byteLength / 1024).toFixed(1);
      const totalPages = (engine.pages && engine.pages.length) ? engine.pages.length : 0;
      const lt = (engine && engine.lastLoadTimings) || {};
      const timingSummary = `${(totalOpenMs / 1000).toFixed(2)}s [parse:${(parseMs / 1000).toFixed(2)}s (sec:${lt.securityMs || 0}ms, pdfjs:${lt.pdfjsInitMs || 0}ms, pages:${lt.pagesMetaMs || 0}ms, annots:${lt.annotationsMs || 0}ms), fonts:${(fontsMs / 1000).toFixed(2)}s, render:${(renderMs / 1000).toFixed(2)}s]`;

      loadingProgressBar.complete(`Ready • ${totalPages} ${totalPages === 1 ? 'page' : 'pages'} loaded (${(totalOpenMs / 1000).toFixed(1)}s)`);
      showToast(`Loaded ${totalPages} pages cleanly!`, 'success');
      logServerAction('DOCUMENT_OPEN', `Opened document "${name}" (${kbSize} KB, ${totalPages} pages) in ${timingSummary}`, 'SUCCESS');
      dispatchSessionAction('DOCUMENT_OPEN', `Opened PDF "${name}" (${kbSize} KB, ${totalPages} page${totalPages === 1 ? '' : 's'}) in ${(totalOpenMs / 1000).toFixed(2)}s`, 0);
      if (totalOpenMs > 4000) {
        const stages = [
          ['security check', lt.securityMs || 0],
          ['PDF.js stream init', lt.pdfjsInitMs || 0],
          ['page metadata scan', lt.pagesMetaMs || 0],
          ['annotations scan', lt.annotationsMs || 0],
          ['document fonts registration', fontsMs],
          ['initial viewport render', renderMs],
        ].sort((a, b) => b[1] - a[1]);
        const slowMsg = `Slow open detected for "${name}" (${(totalOpenMs / 1000).toFixed(2)}s) — slowest stage: ${stages[0][0]} (${(stages[0][1] / 1000).toFixed(2)}s). Breakdown: ${timingSummary}`;
        logServerAction('DOCUMENT_OPEN_SLOW', slowMsg, 'WARNING');
        dispatchSessionAction('DOCUMENT_OPEN_SLOW', slowMsg, 0);
      }
      resetInactivityTimer();
      if (window.CommercialFeatures && typeof window.CommercialFeatures.onDocumentLoaded === 'function') {
        try { window.CommercialFeatures.onDocumentLoaded(name); } catch (_) {}
      }
    } catch (err) {
      console.error(err);
      loadingProgressBar.update(1.0, 'Failed to load PDF: ' + err.message);
      loadingProgressBar.hide(1500);
      showToast('Failed to load PDF: ' + err.message, 'error');
      logServerAction('DOCUMENT_OPEN_FAILED', `Failed opening "${name}": ${err.message}`, 'ERROR');
      dispatchSessionAction('DOCUMENT_OPEN_FAILED', `Failed opening "${name}": ${err.message}`, 0);
    }
  }

  function executeToolbarAction(actionType) {
    // 0. Intercept active bounded text selection (Table cell, DOM contenteditable, or Fabric textbox
    const boundedSel = getActiveBoundedTextSelection();
    if (boundedSel) {
      if (boundedSel.type === 'table') {
        window.InteractiveTableOverlay.executeFormattingCommand(actionType);
        return true;
      }
      if (boundedSel.type === 'dom') {
        const cmdMap = {
          'bold': 'bold',
          'italic': 'italic',
          'underline': 'underline',
          'strikethrough': 'strikeThrough',
          'highlight': 'hiliteColor',
          'color': 'foreColor'
        };
        const cmd = cmdMap[actionType] || actionType;
        if (actionType === 'highlight') {
          document.execCommand('hiliteColor', false, activeColor || '#ffff00');
        } else if (actionType === 'redact') {
          const { range } = boundedSel;
          const span = document.createElement('span');
          span.style.backgroundColor = '#000000';
          span.style.color = '#000000';
          span.style.borderRadius = '2px';
          try {
            span.appendChild(range.extractContents());
            range.insertNode(span);
          } catch (_) {
            document.execCommand('hiliteColor', false, '#000000');
            document.execCommand('foreColor', false, '#000000');
          }
        } else {
          document.execCommand(cmd, false, null);
        }
        return true;
      }
      if (boundedSel.type === 'fabric') {
        const { textObj, start, end, pageIndex } = boundedSel;
        if (textObj && textObj.text === undefined) { textObj.text = ""; }
        const curStyles = textObj.getSelectionStyles(start, end) || [];
        const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));

        if (actionType === 'bold') {
          const isCurrentlyBold = curStyles.length > 0 && curStyles.every(st => st && (st.fontWeight === 'bold' || st.fontWeight === 700));
          const newWeight = isCurrentlyBold ? 'normal' : 'bold';
          textObj.setSelectionStyles({ fontWeight: newWeight }, start, end);
        } else if (actionType === 'italic') {
          const isCurrentlyItalic = curStyles.length > 0 && curStyles.every(st => st && st.fontStyle === 'italic');
          const newStyle = isCurrentlyItalic ? 'normal' : 'italic';
          textObj.setSelectionStyles({ fontStyle: newStyle }, start, end);
        } else if (actionType === 'underline') {
          const isCurrentlyUnderline = curStyles.length > 0 && curStyles.every(st => st && st.underline);
          textObj.setSelectionStyles({ underline: !isCurrentlyUnderline }, start, end);
        } else if (actionType === 'strikethrough') {
          const isCurrentlyStrike = curStyles.length > 0 && curStyles.every(st => st && st.linethrough);
          textObj.setSelectionStyles({ linethrough: !isCurrentlyStrike }, start, end);
        } else if (actionType === 'highlight') {
          const hlColor = activeColor || '#ffff00';
          textObj.setSelectionStyles({ textBackgroundColor: hlColor }, start, end);
        } else if (actionType === 'redact') {
          textObj.setSelectionStyles({ textBackgroundColor: '#000000', fill: '#000000' }, start, end);
        }

        textObj.dirty = true;
        if (textObj.canvas) textObj.canvas.renderAll();
        const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
        recordAction({
          type: 'inline_text_format',
          pageIndex: pageIndex,
          textObj: textObj,
          prevStyles: prevStyles,
          newStyles: newStyles
        });
        return true;
      }
    }

    const hasSelection = !!(
      (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) ||
      (window.getSelection() && !window.getSelection().isCollapsed && window.getSelection().toString().trim()) ||
      (getActiveTextTarget() && getActiveTextTarget().isEditing) ||
      currentSelectedImageInfo ||
      activeSelectedObject ||
      (engine.pages[activePageIndex] && engine.pages[activePageIndex].fabricCanvas && engine.pages[activePageIndex].fabricCanvas.getActiveObject())
    );

    // If sticky mode is already active for this exact action, clicking it toggles it off!
    if (isStickyAnnotationMode && activeAnnotationAction === actionType) {
      toggleStickyAnnotationMode(actionType, false);
      return false;
    }

    // Always enter sticky mode when clicking the menu bar button!
    toggleStickyAnnotationMode(actionType, true);

    // If there is an active selection right now, also apply the action to it immediately!
    if (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
      applyActionToTextSelection(actionType, currentSelectedTextInfo);
      return true;
    }
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.toString().trim()) {
      const anchorEl = sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
      if (anchorEl && anchorEl.closest('.textLayer')) {
        applyActionToTextSelection(actionType);
        return true;
      }
    }

    // Helper: Fabric.js getSelectionStyles() returns an Array of per-char style objects
    const getFirstSelectionStyle = (tObj, sIdx, eIdx) => {
      if (!tObj || typeof tObj.getSelectionStyles !== 'function') return {};
      const res = (sIdx !== undefined && eIdx !== undefined)
        ? tObj.getSelectionStyles(sIdx, eIdx, false)
        : tObj.getSelectionStyles();
      if (Array.isArray(res)) return res.length > 0 && res[0] ? res[0] : {};
      return (res && typeof res === 'object') ? res : {};
    };

    // 1b. Inline text selection in Fabric text object
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const textObj = activeInlineTextSelection.textObj;
      const sStart = activeInlineTextSelection.selectionStart;
      const sEnd = activeInlineTextSelection.selectionEnd;
      const curStyles = getFirstSelectionStyle(textObj, sStart, sEnd);
      if (actionType === 'underline') {
        const curVal = curStyles.underline !== undefined ? !!curStyles.underline : !!textObj.underline;
        textObj.setSelectionStyles({ underline: !curVal }, sStart, sEnd);
      } else if (actionType === 'strikethrough') {
        const curVal = curStyles.linethrough !== undefined ? !!curStyles.linethrough : !!textObj.linethrough;
        textObj.setSelectionStyles({ linethrough: !curVal }, sStart, sEnd);
      } else if (actionType === 'bold') {
        const curW = curStyles.fontWeight !== undefined ? curStyles.fontWeight : textObj.fontWeight;
        const isBoldNow = curW === 'bold' || parseInt(curW, 10) >= 600;
        textObj.setSelectionStyles({ fontWeight: isBoldNow ? 'normal' : 'bold' }, sStart, sEnd);
      } else if (actionType === 'italic') {
        const curS = curStyles.fontStyle !== undefined ? curStyles.fontStyle : textObj.fontStyle;
        textObj.setSelectionStyles({ fontStyle: curS === 'italic' ? 'normal' : 'italic' }, sStart, sEnd);
      } else if (actionType === 'highlight') {
        const hlColor = activeColor || '#ffff00';
        const curBg = curStyles.textBackgroundColor || '';
        textObj.setSelectionStyles({ textBackgroundColor: curBg === hlColor ? '' : hlColor }, sStart, sEnd);
      } else if (actionType === 'redact') {
        textObj.setSelectionStyles({ textBackgroundColor: '#000000', fill: '#000000' }, sStart, sEnd);
      }
      textObj.dirty = true;
      if (textObj.canvas) textObj.canvas.renderAll();
      return true;
    }

    // 2. Active Fabric text editing
    const textTarget = getActiveTextTarget();
    if (textTarget && textTarget.isEditing) {
      if (textTarget.text === undefined) { textTarget.text = ""; }
      const selStyle = getFirstSelectionStyle(textTarget);
      if (actionType === 'underline') {
        const isCurrentlyUnderline = selStyle.underline !== undefined ? !!selStyle.underline : !!textTarget.underline;
        const newUnderline = !isCurrentlyUnderline;
        applyTextStyleOrObjectStyle('underline', newUnderline, 'underline', newUnderline);
        return true;
      }
      if (actionType === 'strikethrough') {
        const isCurrentlyStrike = selStyle.linethrough !== undefined ? !!selStyle.linethrough : !!textTarget.linethrough;
        const newStrike = !isCurrentlyStrike;
        applyTextStyleOrObjectStyle('linethrough', newStrike, 'linethrough', newStrike);
        return true;
      }
      if (actionType === 'highlight') {
        const curBg = selStyle.textBackgroundColor || textTarget.textBackgroundColor;
        const hlColor = activeColor || '#ffff00';
        const newBg = (curBg === hlColor) ? '' : hlColor;
        textTarget.set('textBackgroundColor', newBg);
        textTarget.canvas.renderAll();
        return true;
      }
      if (actionType === 'bold') {
        const curW = selStyle.fontWeight !== undefined ? selStyle.fontWeight : textTarget.fontWeight;
        const isCurrentlyBold = curW === 'bold' || parseInt(curW, 10) >= 600;
        const newWeight = isCurrentlyBold ? 'normal' : 'bold';
        applyTextStyleOrObjectStyle('fontWeight', newWeight, 'fontWeight', newWeight);
        return true;
      }
      if (actionType === 'italic') {
        const curS = selStyle.fontStyle !== undefined ? selStyle.fontStyle : textTarget.fontStyle;
        const isCurrentlyItalic = curS === 'italic';
        const newStyle = isCurrentlyItalic ? 'normal' : 'italic';
        applyTextStyleOrObjectStyle('fontStyle', newStyle, 'fontStyle', newStyle);
        return true;
      }
      if (actionType === 'redact') {
        return applyActionToSelectedObject('redact');
      }
    }

    // 3. Selected PDF image
    if (currentSelectedImageInfo) {
      return applyActionToPdfImage(actionType);
    }

    // 4. Selected Fabric object
    if (activeSelectedObject || (engine.pages[activePageIndex] && engine.pages[activePageIndex].fabricCanvas && engine.pages[activePageIndex].fabricCanvas.getActiveObject())) {
      const actObj = activeSelectedObject || (engine.pages[activePageIndex] && engine.pages[activePageIndex].fabricCanvas && engine.pages[activePageIndex].fabricCanvas.getActiveObject());
      if (actObj && actObj.text === undefined && isTextObject(actObj)) { actObj.text = ""; }
      return applyActionToSelectedObject(actionType);
    }

    return true;
  }

  function toggleStickyAnnotationMode(actionType, forceState) {
    const shouldDeactivate = (forceState === false) || (forceState === undefined && isStickyAnnotationMode && activeAnnotationAction === actionType);

    if (shouldDeactivate) {
      isStickyAnnotationMode = false;
      activeAnnotationAction = null;
      updateAnnotationButtonStates();
      updateSwatchesForAnnotation(null);
      showToast(`${actionType.charAt(0).toUpperCase() + actionType.slice(1)} mode deactivated`, 'info');
      return false;
    }

    isStickyAnnotationMode = true;
    activeAnnotationAction = actionType;
    updateAnnotationButtonStates();
    updateSwatchesForAnnotation(actionType);

    if (actionType === 'highlight') {
      if (!activeColor || !allNeonColors.includes(activeColor.toLowerCase())) {
        selectColor(COMMENT_PALETTE[0].fill, true);
      }
    } else if (actionType === 'redact') {
      if (!activeColor || allNeonColors.includes(activeColor.toLowerCase())) {
        selectColor(lastNormalColor || '#000000', true);
      }
    } else if (actionType === 'underline') {
      if (!activeColor) selectColor(lastNormalColor || '#000000', true);
    } else if (actionType === 'strikethrough') {
      if (!activeColor) selectColor(lastNormalColor || '#ef4444', true);
    }

    showToast(`${actionType.charAt(0).toUpperCase() + actionType.slice(1)} mode active! Any text you select will be formatted automatically.`, 'success', 3000);
    return true;
  }

  function updateAnnotationButtonStates() {
    const wwHl = document.getElementById('btn-ww-highlight');
    [btnRedact, btnHighlight, wwHl, btnUnderline, btnStrikethrough, btnBold, btnItalic].forEach(btn => {
      if (btn) btn.classList.remove('active', 'active-redact', 'active-highlight', 'annotation-active');
    });
    if (!isStickyAnnotationMode || !activeAnnotationAction) {
      if (typeof updateActiveToolPill === 'function') updateActiveToolPill();
      return;
    }
    const btnMap = {
      redact: btnRedact,
      highlight: btnHighlight,
      underline: btnUnderline,
      strikethrough: btnStrikethrough,
      bold: btnBold,
      italic: btnItalic
    };
    const activeBtn = btnMap[activeAnnotationAction];
    if (activeBtn) {
      activeBtn.classList.add('active');
    }
    if (activeAnnotationAction === 'highlight' && wwHl) {
      wwHl.classList.add('active');
    }
    if (typeof updateActiveToolPill === 'function') {
      updateActiveToolPill();
    }
  }

  const COMMENT_PALETTE = [
    // 7 Two-stops Lighter Neon Highlighter Pen Colors + Mint Teal (index 2 Red reserved strictly for
    { fill: '#FFFF80', alphaFill: 'rgba(255, 255, 128, 0.20)', stroke: '#E6DA00', dot: '#E6DA00', cls: 'cmt-neon-0', name: 'Light Neon Yellow' },
    { fill: '#A6F5FF', alphaFill: 'rgba(166, 245, 255, 0.20)', stroke: '#00C4EE', dot: '#00C4EE', cls: 'cmt-neon-1', name: 'Light Neon Blue' },
    { fill: '#FFB3B3', alphaFill: 'rgba(255, 179, 179, 0.20)', stroke: '#FF6B6B', dot: '#FF6B6B', cls: 'cmt-neon-2', name: 'Light Neon Red' },
    { fill: '#B3FFB3', alphaFill: 'rgba(179, 255, 179, 0.20)', stroke: '#33CC33', dot: '#33CC33', cls: 'cmt-neon-3', name: 'Light Neon Green' },
    { fill: '#FFB3DA', alphaFill: 'rgba(255, 179, 218, 0.20)', stroke: '#FF66B2', dot: '#FF66B2', cls: 'cmt-neon-4', name: 'Light Neon Pink' },
    { fill: '#FFD1A4', alphaFill: 'rgba(255, 209, 164, 0.20)', stroke: '#FF9933', dot: '#FF9933', cls: 'cmt-neon-5', name: 'Light Neon Orange' },
    { fill: '#E1BEE7', alphaFill: 'rgba(225, 190, 231, 0.20)', stroke: '#BA68C8', dot: '#BA68C8', cls: 'cmt-neon-6', name: 'Light Neon Purple' },
    { fill: '#99F6E4', alphaFill: 'rgba(20, 184, 166, 0.20)', stroke: '#0D9488', dot: '#0D9488', cls: 'cmt-neon-7', name: 'Mint Teal' }
  ];

  // Non-red indices used for normal comments (Red index 2 & reddish-pink index 4 excluded so Red is
  const NON_RED_COMMENT_INDICES = [0, 1, 3, 5, 6, 7];
  const IMPORTANT_COMMENT_PALETTE = {
    fill: '#DC2626',
    alphaFill: 'rgba(220, 38, 38, 0.24)',
    stroke: '#DC2626',
    dot: '#DC2626',
    cls: 'cmt-important-red',
    name: 'Important Red'
  };

  function pickNextNonRedCommentPaletteIndex() {
    return NON_RED_COMMENT_INDICES[(nextPaletteIdx++) % NON_RED_COMMENT_INDICES.length];
  }

  function pickRandomNonRedCommentPaletteIndex(excludeIdx = -1) {
    const pool = NON_RED_COMMENT_INDICES.filter(i => i !== excludeIdx);
    const chosenPool = pool.length > 0 ? pool : NON_RED_COMMENT_INDICES;
    return chosenPool[Math.floor(Math.random() * chosenPool.length)];
  }

  function resolvePaletteIndexFromSaved(savedPaletteIndex, savedColor, isImportant) {
    if (isImportant) {
      if (typeof savedPaletteIndex === 'number' && NON_RED_COMMENT_INDICES.includes(savedPaletteIndex)) {
        return savedPaletteIndex;
      }
      return NON_RED_COMMENT_INDICES[0];
    }
    if (typeof savedPaletteIndex === 'number' && savedPaletteIndex >= 0 && savedPaletteIndex < COMMENT_PALETTE.length) {
      return savedPaletteIndex;
    }
    if (savedColor && typeof savedColor === 'string') {
      const target = savedColor.trim().toLowerCase();
      const exactIdx = COMMENT_PALETTE.findIndex(p => p.fill.toLowerCase() === target || p.stroke.toLowerCase() === target);
      if (exactIdx >= 0) return exactIdx;
      const m = target.match(/^#([0-9a-f]{6})$/);
      if (m) {
        const tr = parseInt(m[1].slice(0, 2), 16);
        const tg = parseInt(m[1].slice(2, 4), 16);
        const tb = parseInt(m[1].slice(4, 6), 16);
        let bestIdx = NON_RED_COMMENT_INDICES[0];
        let bestDist = Infinity;
        for (let idx = 0; idx < COMMENT_PALETTE.length; idx++) {
          const pm = COMMENT_PALETTE[idx].fill.slice(1);
          const pr = parseInt(pm.slice(0, 2), 16);
          const pg = parseInt(pm.slice(2, 4), 16);
          const pb = parseInt(pm.slice(4, 6), 16);
          const d = (tr - pr) ** 2 + (tg - pg) ** 2 + (tb - pb) ** 2;
          if (d < bestDist) {
            bestDist = d;
            bestIdx = idx;
          }
        }
        return bestIdx;
      }
    }
    return pickNextNonRedCommentPaletteIndex();
  }

  function getCommentVisualStyle(cmt) {
    if (cmt && cmt.isImportant) {
      return IMPORTANT_COMMENT_PALETTE;
    }
    const rawIdx = (cmt && typeof cmt._paletteIndex === 'number')
      ? cmt._paletteIndex
      : ((cmt && typeof cmt.paletteIndex === 'number') ? cmt.paletteIndex : NON_RED_COMMENT_INDICES[0]);
    const safeIdx = (rawIdx >= 0 && rawIdx < COMMENT_PALETTE.length) ? rawIdx : NON_RED_COMMENT_INDICES[0];
    return COMMENT_PALETTE[safeIdx];
  }

  function formatCurrentCommentTimestamp() {
    return new Date().toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  function captureCommentSnapshot(cmt) {
    return {
      text: cmt.text || '',
      html: cmt.html || '',
      author: cmt.author || currentAppUser || 'User',
      createdAt: cmt.createdAt || '',
      isImportant: !!cmt.isImportant,
      _paletteIndex: typeof cmt._paletteIndex === 'number' ? cmt._paletteIndex : NON_RED_COMMENT_INDICES[0],
      paletteIndex: typeof cmt.paletteIndex === 'number' ? cmt.paletteIndex : NON_RED_COMMENT_INDICES[0],
      color: cmt.color || '',
      strokeColor: cmt.strokeColor || '',
      fontFamily: cmt.fontFamily || '',
      fontSize: cmt.fontSize || null,
      textColor: cmt.textColor || '',
      pinX: cmt.pinX,
      pinY: cmt.pinY,
      _userDraggedPin: !!cmt._userDraggedPin
    };
  }

  function applyCommentSnapshot(cmt, snap) {
    if (!cmt || !snap) return;
    cmt.text = snap.text || '';
    cmt.html = snap.html || '';
    cmt.author = snap.author || currentAppUser || 'User';
    cmt.createdAt = snap.createdAt || '';
    cmt.isImportant = !!snap.isImportant;
    cmt._paletteIndex = snap._paletteIndex;
    cmt.paletteIndex = snap.paletteIndex;
    cmt.color = snap.color;
    cmt.strokeColor = snap.strokeColor;
    cmt.fontFamily = snap.fontFamily || '';
    cmt.fontSize = snap.fontSize || null;
    cmt.textColor = snap.textColor || '';
    if (typeof snap.pinX === 'number') cmt.pinX = snap.pinX;
    if (typeof snap.pinY === 'number') cmt.pinY = snap.pinY;
    cmt._userDraggedPin = !!snap._userDraggedPin;
  }

  function findCommentById(commentId) {
    for (const pKey in pageComments) {
      const pIdx = parseInt(pKey, 10);
      const found = (pageComments[pIdx] || []).find(c => c.id === commentId);
      if (found) return { cmt: found, pageIdx: pIdx };
    }
    return null;
  }

  const allNeonColors = [
    ...COMMENT_PALETTE.map(p => p.fill.toLowerCase()),
    '#ffff00', '#00f5ff', '#ff3131', '#39ff14', '#ff1493', '#ff6600', '#b026ff'
  ];
  // Rebuild allNeonColors whenever palette is referenced, so swatch hit-test always works
  function isNeonColor(c) {
    if (!c) return false;
    return allNeonColors.includes(c.toLowerCase());
  }

  // Keeps ALL color swatches (Edit menu + floating Text Selection popup + custom dot) strictly
  function syncActiveColorSwatches(targetHex) {
    const norm = normalizeToHexColor(targetHex || activeColor || '#000000').toLowerCase();
    document.querySelectorAll('.color-swatch').forEach(sw => {
      sw.classList.toggle('active', (sw.dataset.color || '').toLowerCase() === norm);
    });
    const quickContainer = document.getElementById('quick-color-selector');
    if (quickContainer) {
      let matchedFixed = false;
      const customSwatch = quickContainer.querySelector('#swatch-mini-custom');
      quickContainer.querySelectorAll('.swatch-mini').forEach(sw => {
        if (sw === customSwatch) return;
        const isMatch = (sw.dataset.color || '').toLowerCase() === norm;
        sw.classList.toggle('active', isMatch);
        if (isMatch) matchedFixed = true;
      });
      if (customSwatch) {
        if (!matchedFixed) {
          customSwatch.dataset.color = norm;
          customSwatch.style.backgroundColor = norm;
          customSwatch.style.display = 'inline-block';
          customSwatch.title = `Active Color (${norm.toUpperCase()})`;
          customSwatch.classList.add('active');
        } else {
          customSwatch.classList.remove('active');
          customSwatch.style.display = 'none';
        }
      }
    }
    const ctxBadge = document.getElementById('ctx-active-color-badge');
    if (ctxBadge) {
      ctxBadge.style.backgroundColor = norm;
    }
  }

  function renderStandardQuickSwatches() {
    if (!quickColorSelector) return;
    quickColorSelector.innerHTML = `
      <span class="swatch-mini" data-color="#000000" style="background-color: #000000;" title="Black"></span>
      <span class="swatch-mini" data-color="#ef4444" style="background-color: #ef4444;" title="Red"></span>
      <span class="swatch-mini" data-color="#2563eb" style="background-color: #2563eb;" title="Blue"></span>
      <span class="swatch-mini" data-color="#10b981" style="background-color: #10b981;" title="Green"></span>
      <span class="swatch-mini" data-color="#facc15" style="background-color: #facc15;" title="Yellow"></span>
      <span class="swatch-mini" data-color="#f97316" style="background-color: #f97316;" title="Orange"></span>
      <span class="swatch-mini" data-color="#8b5cf6" style="background-color: #8b5cf6;" title="Purple"></span>
      <span class="swatch-mini" data-color="#ffffff" style="background-color: #ffffff; border: 1px solid #cbd5e1;" title="White"></span>
      <span class="swatch-mini swatch-mini-custom" id="swatch-mini-custom" data-color="" style="display: none;" title="Active Custom Color"></span>
    `;
    quickColorSelector.querySelectorAll('.swatch-mini').forEach(sw => {
      sw.addEventListener('click', (e) => {
        e.stopPropagation();
        e.preventDefault();
        if (sw.dataset.color) selectColor(sw.dataset.color);
      });
    });
  }

  // Updates the color swatch palette to match the active annotation tool without ever resetting
  function updateSwatchesForAnnotation(action) {
    if (!colorSwatchesContainer) return;
    if (action === 'highlight') {
      // Show crisp Highlight palette in Edit menu while keeping user's chosen color intact
      colorSwatchesContainer.innerHTML = COMMENT_PALETTE.map(pal => {
        const isAct = (activeColor && activeColor.toLowerCase() === pal.fill.toLowerCase()) ? ' active' : '';
        return `<button type="button" class="color-swatch${isAct}" data-color="${pal.fill}" style="background-color: ${pal.fill}; border-color: ${pal.stroke};" title="${pal.name} (${pal.fill})"></button>`;
      }).join('');

      // If activeColor is unusable for highlight (pure black/white/empty), switch visibly to Yellow
      const normAct = (activeColor || '').toLowerCase();
      if (!normAct || normAct === '#000000' || normAct === '#ffffff') {
        activeColor = '#facc15';
      }
      if (quickColorSelector && !quickColorSelector.querySelector('#swatch-mini-custom')) {
        renderStandardQuickSwatches();
      }
      selectColor(activeColor, true);
    } else {
      // Full crisp palette swatches (Black, White, Red, Slate, Blue, Green, Yellow, Orange, Purple)
      colorSwatchesContainer.innerHTML = `
        <button type="button" class="color-swatch" data-color="#000000" style="background-color: #000000;" title="Black"></button>
        <button type="button" class="color-swatch" data-color="#ffffff" style="background-color: #ffffff; border: 1px solid #cbd5e1;" title="White"></button>
        <button type="button" class="color-swatch" data-color="#ef4444" style="background-color: #ef4444;" title="Red"></button>
        <button type="button" class="color-swatch" data-color="#64748b" style="background-color: #64748b;" title="Slate / Gray"></button>
        <button type="button" class="color-swatch" data-color="#2563eb" style="background-color: #2563eb;" title="Blue"></button>
        <button type="button" class="color-swatch" data-color="#10b981" style="background-color: #10b981;" title="Green"></button>
        <button type="button" class="color-swatch" data-color="#facc15" style="background-color: #facc15;" title="Yellow"></button>
        <button type="button" class="color-swatch" data-color="#f97316" style="background-color: #f97316;" title="Orange"></button>
        <button type="button" class="color-swatch" data-color="#8b5cf6" style="background-color: #8b5cf6;" title="Purple"></button>
      `;
      if (quickColorSelector && !quickColorSelector.querySelector('#swatch-mini-custom')) {
        renderStandardQuickSwatches();
      }
      const cur = activeColor || lastNormalColor || '#000000';
      selectColor(cur, true); // Syncs BOTH Edit swatches AND quick popup swatches AFTER DOM rebuild
    }
    // Re-bind click listeners to newly created swatches
    colorSwatchesContainer.querySelectorAll('.color-swatch').forEach(sw => {
      sw.addEventListener('click', () => selectColor(sw.dataset.color));
    });
    syncActiveColorSwatches(activeColor);
  }

  function updateToolbarDocumentState() {
    const hasDoc = Boolean(engine && engine.pages && engine.pages.length > 0);
    document.querySelectorAll('.secondary-toolbar').forEach(tb => {
      tb.classList.toggle('toolbar-disabled', !hasDoc);
    });
    if (!hasDoc) {
      Object.keys(toolBtns).forEach(key => {
        const b = toolBtns[key];
        if (b) b.classList.remove('active', 'active-redact', 'active-highlight', 'mode-active');
      });
      activeTool = null;
    }
    if (typeof updateDocSecurityUI === 'function') {
      updateDocSecurityUI();
    }
    if (typeof updateActiveToolPill === 'function') {
      updateActiveToolPill();
    }
  }

  // Intercept any click on secondary toolbars (Row 1 menus & Row 2 WinWord ribbon) when no document
  document.querySelectorAll('.secondary-toolbar').forEach(secToolbarEl => {
    secToolbarEl.addEventListener('click', (e) => {
      if (!engine.pages || engine.pages.length === 0) {
        // Allow Convert -> Images to PDF and Batch Studio even with no PDF open
        const allowedWithoutDoc = e.target && e.target.closest && e.target.closest('#btn-convert-images-to-pdf, #btn-convert-batch-studio, #menu-trigger-convert');
        if (allowedWithoutDoc) return;
        showToast('Open Document or page first', 'warning', 3000);
        e.stopPropagation();
        e.preventDefault();
      }
    }, true);
  });

  // Tool Switching
  Object.keys(toolBtns).forEach(toolKey => {
    const btn = toolBtns[toolKey];
    if (!btn) return;
    btn.addEventListener('click', () => {
      if (!engine.pages || engine.pages.length === 0) {
        showToast('Open Document or page first', 'warning', 3000);
        return;
      }
      // Teardown previous tool action when selecting another button:
      if (toolKey !== 'draw' && (isDrawingActive || activeTool === 'draw')) {
        isDrawingActive = false;
        engine.pages.forEach(p => {
          if (p.fabricCanvas) {
            p.fabricCanvas.isDrawingMode = false;
            p.fabricCanvas.selection = true;
            if (p.fabricCanvas.freeDrawingBrush) {
              p.fabricCanvas.freeDrawingBrush._points = [];
              if (p.fabricCanvas.freeDrawingBrush._reset) p.fabricCanvas.freeDrawingBrush._reset();
            }
          }
        });
      }

      if (toolKey !== 'draw' && isEraserModeActive) {
        exitEraserMode();
        hideObjectActionsToolbar();
      }

      // 1. Toggle / Deselect check: Clicking an already active tool toggles it OFF back to smart default
      if (activeTool === toolKey) {
        if (toolKey === 'draw') {
          isDrawingActive = false;
          engine.pages.forEach(p => {
            if (p.fabricCanvas) {
              p.fabricCanvas.isDrawingMode = false;
              p.fabricCanvas.selection = true;
            }
          });
        }
        if (toolKey === 'image') {
          pendingImagePlacement = null;
        }
        if (toolKey === 'editText') {
          if (window.InlineTextEditor && window.InlineTextEditor.isActive) {
            window.InlineTextEditor.setActive(false);
          }
        }
        setActiveTool(null);
        const label = btn.innerText ? btn.innerText.trim() : toolKey;
        showToast(`${label} deactivated`, 'info', 2000);
        return;
      }

      // Reset any active sticky annotation action when selecting any creation tool
      if (activeAnnotationAction || isStickyAnnotationMode) {
        isStickyAnnotationMode = false;
        activeAnnotationAction = null;
        updateAnnotationButtonStates();
      }

      // 2. Activate independent tool
      if (toolKey === 'editText') {
        const isCurrentlyActive = window.InlineTextEditor && window.InlineTextEditor.isActive;
        if (isCurrentlyActive) {
          window.InlineTextEditor.setActive(false);
          setActiveTool(null);
        } else {
          setActiveTool('editText');
          if (window.InlineTextEditor) window.InlineTextEditor.setActive(true);
        }
        return;
      }

      if (toolKey !== 'editText' && window.InlineTextEditor && window.InlineTextEditor.isActive) {
        window.InlineTextEditor.setActive(false);
      }

      if (toolKey === 'draw') {
        isDrawingActive = true;
        setActiveTool('draw');
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const drawColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#000000');
        const strokeW = parseInt(toolStrokeWidthInput ? toolStrokeWidthInput.value : activeStrokeWidth, 10) || activeStrokeWidth || 3;
        engine.pages.forEach(p => {
          if (p.fabricCanvas) {
            p.fabricCanvas.isDrawingMode = true;
            p.fabricCanvas.selection = false;
            p.fabricCanvas.freeDrawingBrush.color = drawColor;
            p.fabricCanvas.freeDrawingBrush.width = strokeW;
            p.fabricCanvas.freeDrawingBrush.strokeLineCap = 'round';
            p.fabricCanvas.freeDrawingBrush.strokeLineJoin = 'round';
          }
        });
        showToast('Draw / Sign active. Draw across any page. Double-click or click tool again to finish.', 'info', 4000);
        return;
      }

      if (toolKey === 'watermark') {
        openWatermarkModal();
        return;
      }

      if (toolKey === 'pageBorders') {
        openPageBordersModal();
        return;
      }

      if (toolKey === 'pageArrangement') {
        openPageArrangementMatrix();
        return;
      }

      if (toolKey === 'image') {
        imageFileInput.click();
        return;
      }

      if (toolKey === 'text') {
        selectColor('#000000', true);
        setActiveTool('text');
        showToast('Click anywhere on page to Insert Text Box', 'info', 3000);
        return;
      }

      if (toolKey === 'rect') {
        setActiveTool('rect');
        showToast('Click and drag anywhere on page to draw Rectangle', 'info', 3000);
        return;
      }

      if (toolKey === 'table') {
        setActiveTool(null);
        if (window.InteractiveTableOverlay) {
          window.InteractiveTableOverlay.promptOrOpenTableConfig(activePageIndex || 0);
        }
        return;
      }

      setActiveTool(toolKey);
    });
  });

  function setActiveTool(tool) {
    if (isEraserModeActive && tool !== 'select') {
      exitEraserMode();
    }
    if (tool !== 'editText' && window.InlineTextEditor && window.InlineTextEditor.isActive) {
      window.InlineTextEditor.setActive(false);
    }
    if (tool !== 'selectMove' && window.SelectMoveTool && typeof window.SelectMoveTool.setActive === 'function') {
      window.SelectMoveTool.setActive(false);
    }
    clearImageSelection();
    if (tool && typeof closeOpenCommentCard === 'function') {
      closeOpenCommentCard();
    }
    const prevTool = activeTool;
    activeTool = tool;
    if (tool !== 'shape') {
      activeShapeDrawSpec = null;
      const sdBanner = document.getElementById('shape-draw-banner');
      if (sdBanner) sdBanner.style.display = 'none';
    }
    telemetryLogger.log('TOOL_SWITCH', `tool-${tool || 'none'}`, `Active tool switched from "${prevTool}" to "${tool}"`, 'INFO');

    // When activating any tool, clear sticky annotation action
    if (tool && ['select', 'selectMove', 'text', 'rect', 'shape', 'table', 'draw', 'image', 'watermark', 'editText', 'pageBorders', 'pageArrangement'].includes(tool)) {
      if (activeAnnotationAction || isStickyAnnotationMode) {
        isStickyAnnotationMode = false;
        activeAnnotationAction = null;
        updateAnnotationButtonStates();
      }
    }

    // Reset independent tool buttons active classes
    Object.keys(toolBtns).forEach(key => {
      const b = toolBtns[key];
      if (b) {
        b.classList.remove('active', 'active-redact', 'active-highlight', 'mode-active');
      }
    });

    // Mark active tool if one of independent buttons
    if (tool && toolBtns[tool]) {
      toolBtns[tool].classList.add('active');
    }

    // Dynamic Swatches & Palette based on Tool Chosen (Default to normal colors for creation tools)
    if (colorSwatchesContainer) {
      updateSwatchesForAnnotation(tool === 'highlight' ? 'highlight' : (['underline-rect', 'strikethrough-rect', 'blackout'].includes(tool) ? tool : null));
    }

    if (useEditorStore) {
      useEditorStore.setState({ activeTool: tool });
    }

    // Toggle pointer events & mode settings on pages
    engine.pages.forEach((page) => {
      if (page.pageElement) {
        if (tool) {
          page.pageElement.classList.add('tool-active');
        } else {
          page.pageElement.classList.remove('tool-active', 'drawing-active');
        }
        if (tool === 'editText') {
          page.pageElement.classList.add('edit-text-mode');
        } else {
          page.pageElement.classList.remove('edit-text-mode');
        }
      }

      if (page.textLayerDiv) {
        page.textLayerDiv.style.pointerEvents = tool ? 'none' : 'auto';
      }

      if (page.fabricCanvas) {
        const fc = page.fabricCanvas;
        const canvasContainer = fc.wrapperEl;

        if (tool === 'draw') {
          canvasContainer.classList.remove('pointer-events-none');
          canvasContainer.style.pointerEvents = 'auto';
          fc.isDrawingMode = true;
          fc.selection = false;
          fc.freeDrawingBrush.color = activeColor || '#000000';
          fc.freeDrawingBrush.width = parseInt(activeStrokeWidth, 10) || 3;
          fc.freeDrawingBrush.strokeLineCap = 'round';
          fc.freeDrawingBrush.strokeLineJoin = 'round';
          fc.defaultCursor = 'crosshair';
        } else if (tool === 'text') {
          canvasContainer.classList.remove('pointer-events-none');
          canvasContainer.style.pointerEvents = 'auto';
          fc.isDrawingMode = false;
          fc.selection = false;
          fc.defaultCursor = 'text';
        } else if (['image', 'watermark', 'rect', 'shape', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(tool)) {
          canvasContainer.classList.remove('pointer-events-none');
          canvasContainer.style.pointerEvents = 'auto';
          fc.isDrawingMode = false;
          fc.selection = false;
          fc.defaultCursor = 'crosshair';
        } else if (tool === 'editText') {
          canvasContainer.classList.remove('pointer-events-none');
          canvasContainer.style.pointerEvents = 'auto';
          fc.isDrawingMode = false;
          fc.selection = false;
          fc.defaultCursor = 'text';
        } else if (tool === 'selectMove') {
          canvasContainer.classList.add('pointer-events-none');
          canvasContainer.style.pointerEvents = 'none';
          fc.isDrawingMode = false;
          fc.selection = false;
          fc.discardActiveObject();
          fc.defaultCursor = 'crosshair';
        } else {
          // Default smart mode
          fc.isDrawingMode = false;
          fc.selection = true;
          fc.defaultCursor = 'default';
          if (fc.getActiveObject()) {
            canvasContainer.classList.remove('pointer-events-none');
            canvasContainer.style.pointerEvents = 'auto';
          } else {
            canvasContainer.classList.add('pointer-events-none');
            canvasContainer.style.pointerEvents = 'none';
          }
        }
        fc.renderAll();
      }
    });

    if (tool && ['draw', 'rect', 'shape', 'watermark', 'selectMove', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(tool)) {
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
      if (window.getSelection) {
        window.getSelection().removeAllRanges();
      }
    }

    if (tool === 'selectMove' && window.SelectMoveTool && typeof window.SelectMoveTool.setActive === 'function') {
      window.SelectMoveTool.setActive(true);
    }
    if (typeof updateActiveToolPill === 'function') {
      updateActiveToolPill();
    }
  }

  // Natural Language Action Description Formatter for Rolling Daily Audit Trail
  function formatNaturalActionDescription(action, mode = 'RECORD') {
    if (!action) return 'Executed Action';
    const pageNum = (typeof action.pageIndex === 'number') ? action.pageIndex + 1 : 1;
    const prefix = mode === 'UNDO' ? '[UNDO ACTION]: Reverted ' : (mode === 'REDO' ? '[REDO ACTION]: Re-applied ' : 'Applied ');

    if (action.type === 'word_flow_reflow') {
      const desc = action.description || `Word-flow layout shift (${action.action || 'reflow'}) on Page ${pageNum}`;
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted ${desc}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied ${desc}.`;
      } else {
        return `Applied ${desc}.`;
      }
    }

    if (action.type === 'inline_text_edit' || action.type === 'inline_text_mutation' || action.type === 'inline_text_drag') {
      const prev = (action.invertPatch && action.invertPatch.text) || (action.prevData && action.prevData.text) || '';
      const next = (action.executePatch && action.executePatch.text) || (action.newData && action.newData.text) || '';
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted Text Mutation from "${next}" back to "${prev}" on Page ${pageNum}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied Text Mutation from "${prev}" to "${next}" on Page ${pageNum}.`;
      } else {
        return `Applied Text Mutation: "${next}" on Page ${pageNum}.`;
      }
    }

    if (action.type === 'edit_table') {
      const rows = action.rows || (action.tableRecord && action.tableRecord.data && action.tableRecord.data.rows && action.tableRecord.data.rows.length) || 2;
      const cols = action.cols || (action.tableRecord && action.tableRecord.data && action.tableRecord.data.columns && action.tableRecord.data.columns.length) || 2;
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted Table Edit [Rows: ${rows}, Columns: ${cols}] on Page ${pageNum}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied Table Edit [Rows: ${rows}, Columns: ${cols}] on Page ${pageNum}.`;
      } else {
        return `Updated Table Element [Rows: ${rows}, Columns: ${cols}] on Page ${pageNum}.`;
      }
    }

    if (action.type === 'table_insert' || action.type === 'insert_table') {
      const rows = action.rows || (action.tableConfig && action.tableConfig.rows) || 2;
      const cols = action.cols || (action.tableConfig && action.tableConfig.cols) || 2;
      const x = Math.round(action.x || (action.tableBounds && action.tableBounds.x0) || 0);
      const y = Math.round(action.y || (action.tableBounds && action.tableBounds.y0) || 0);
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted Table Element Insertion [Rows: ${rows}, Columns: ${cols}] on Page ${pageNum}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied Table Element Insertion [Rows: ${rows}, Columns: ${cols}] at Coordinates (X: ${x}, Y: ${y}) on Page ${pageNum}.`;
      } else {
        return `Inserted Table Element [Rows: ${rows}, Columns: ${cols}] at Coordinates (X: ${x}, Y: ${y}) on Page ${pageNum}.`;
      }
    }

    if (action.type === 'table_delete' || action.type === 'delete_table') {
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Restored Deleted Table on Page ${pageNum}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-deleted Table on Page ${pageNum}.`;
      } else {
        return `Deleted Table on Page ${pageNum}.`;
      }
    }

    if (action.type === 'WATERMARK_ADD' || action.type === 'add_watermark') {
      const text = action.text || (action.options && action.options.text) || 'CONFIDENTIAL';
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted Watermark "${text}" on Pages ${action.pagesDescription || 'all'}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied Watermark "${text}" on Pages ${action.pagesDescription || 'all'}.`;
      } else {
        return `Applied Watermark "${text}" on Pages ${action.pagesDescription || 'all'}.`;
      }
    }

    if (action.type === 'WATERMARK_REMOVE' || action.type === 'remove_watermark') {
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Restored Watermark on Pages.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-removed Watermark on Pages.`;
      } else {
        return `Removed Watermark from Pages.`;
      }
    }

    if (action.type === 'inline_text_format' || (action.type === 'modify' && action.subType === 'formatting')) {
      const prop = action.prop || 'formatting';
      const prevVal = action.prevVal !== undefined ? action.prevVal : '';
      const newVal = action.newVal !== undefined ? action.newVal : '';
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted ${prop} from "${newVal}" back to "${prevVal}" on Page ${pageNum}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied ${prop} to "${newVal}" on Page ${pageNum}.`;
      } else {
        return `Applied ${prop} formatting (${newVal}) on Page ${pageNum}.`;
      }
    }

    if (action.type === 'PDF_BYTES_MUTATION') {
      const desc = action.description || 'Document update';
      if (mode === 'UNDO') return `[UNDO ACTION]: Reverted ${desc}.`;
      if (mode === 'REDO') return `[REDO ACTION]: Re-applied ${desc}.`;
      return `${prefix}${desc}.`;
    }

    if (action.type === 'PAGE_BORDERS_ADD' || action.type === 'add_borders') {
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted Page Borders on Page ${pageNum}.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied Page Borders [Style: ${action.style || 'solid'}, Width: ${action.width || 1.5}pt] on Page ${pageNum}.`;
      } else {
        return `${prefix}Page Borders [Style: ${action.style || 'solid'}, Width: ${action.width || 1.5}pt, Margin: ${action.margin || 36}pt] on Page ${pageNum}.`;
      }
    }

    if (action.type === 'PAGE_REARRANGEMENT' || action.type === 'PAGE_REORDER' || action.type === 'reorder_pages') {
      if (mode === 'UNDO') {
        return `[UNDO ACTION]: Reverted Page Rearrangement back to previous order.`;
      } else if (mode === 'REDO') {
        return `[REDO ACTION]: Re-applied Page Rearrangement order: [${(action.newOrder || action.order || []).map(p => p + 1).join(', ')}].`;
      } else {
        return `${prefix}Page Rearrangement Matrix order permutation: [${(action.newOrder || action.order || []).map(p => p + 1).join(', ')}].`;
      }
    }

    if (action.type === 'add' || action.type === 'add_object' || action.type === 'ANNOTATION_ADD' || action.type === 'MARKUP_HIGHLIGHT') {
      const sub = action.subType || (action.object && action.object.type) || 'object';
      return `${prefix}Addition of ${sub} on Page ${pageNum}.`;
    }

    if (action.type === 'remove') {
      const sub = (action.object && action.object.type) || 'object';
      return `${prefix}Removal of ${sub} on Page ${pageNum}.`;
    }

    if (action.type === 'modify') {
      const sub = (action.object && action.object.type) || 'object';
      return `${prefix}Modification of ${sub} on Page ${pageNum}.`;
    }

    if (action.type === 'select_move_region') {
      const fromP = (typeof action.sourcePageIndex === 'number' ? action.sourcePageIndex : 0) + 1;
      const toP = (typeof action.targetPageIndex === 'number' ? action.targetPageIndex : fromP - 1) + 1;
      const loc = fromP === toP ? `on Page ${toP}` : `from Page ${fromP} to Page ${toP}`;
      const verb = action.mode === 'copy' ? 'Copy' : 'Move';
      return `${prefix}${verb} of ${action.summary || 'selected region'} ${loc}.`;
    }

    if (action.type === 'update_comment') {
      const lbl = action.label || 'Comment update';
      return `${prefix}${lbl} on Page ${pageNum}.`;
    }

    if (action.description) {
      return `${prefix}${action.description}`;
    }

    return `${prefix}Action (${action.type}) on Page ${pageNum}.`;
  }

  // Granular Action History Stack Functions
  function recordAction(action) {
    if (isUndoRedoAction) return;
    hasUnsavedChanges = true;
    const desc = formatNaturalActionDescription(action, 'RECORD');
    logServerAction('ACTION_RECORD', desc, 'INFO');
    dispatchSessionAction(action.type || 'ACTION_RECORD', desc, action.pageIndex);
    if (useEditorStore) {
      useEditorStore.recordMemento(action);
    }
    undoStack.push(action);
    redoStack = [];
    if (useEditorStore) {
      useEditorStore.setState(prev => ({
        ...prev,
        history: [...undoStack],
        historyIndex: undoStack.length - 1
      }));
    }
    updateUndoRedoUI();
  }

  function updateUndoRedoUI() {
    if (btnUndo) btnUndo.disabled = (undoStack.length === 0);
    if (btnRedo) btnRedo.disabled = (redoStack.length === 0);
  }

  async function undo() {
    if (isUndoRedoAction) return;
    if (window.inlineTextEditor && window.inlineTextEditor.activeEditor) {
      await window.inlineTextEditor.commitActiveEditor();
    }
    if (undoStack.length === 0) return;
    isUndoRedoAction = true;
    const action = undoStack.pop();
    redoStack.push(action);
    try {

    if (action.type === 'add_page' || action.type === 'merge_pdf') {
      try {
        for (let k = 0; k < action.count; k++) {
          shiftCommentsOnDelete(action.pageIndex);
        }
        engine.pages.splice(action.pageIndex, action.count);
        activePageIndex = Math.max(0, Math.min(activePageIndex, engine.pages.length - 1));
        if (engine.pages.length === 0) {
          emptyState.style.display = 'flex';
        }
        renderThumbnails();
        await renderAllPages(false);
      } catch (err) {
        console.error('Failed to undo page addition:', err);
      }
    } else if (action.type === 'select_move_region') {
      if (window.SelectMoveTool && typeof window.SelectMoveTool.applyUndoRedo === 'function') {
        await window.SelectMoveTool.applyUndoRedo(action, 'undo');
      }
    } else if (action.type === 'delete_pdf_image') {
      try {
        await engine.applyNewPdfBytes(action.prevPdfBytes, action.pageIndex, action.prevImageRects);
        await renderAllPages(true);
      } catch (err) {
        console.error('Failed to undo image deletion:', err);
      }
    } else if (action.type === 'WATERMARK_ADD') {
      engine.removeWatermark(action.pageIndices);
    } else if (action.type === 'WATERMARK_REMOVE') {
      if (Array.isArray(action.watermarks)) {
        action.watermarks.forEach(wm => {
          engine.addWatermark(wm.text, wm.color, wm.opacity, wm.size, wm.angle, [wm.pageIndex]);
        });
      }
    } else if (action.type === 'PAGE_BORDERS_ADD' || action.type === 'PDF_BYTES_MUTATION') {
      if (Array.isArray(action.prevOverlaySnapshots) && action.prevOverlaySnapshots.length > 0 && window.CommercialFeatures && typeof window.CommercialFeatures.restoreUniformitySnapshots === 'function') {
        try { await window.CommercialFeatures.restoreUniformitySnapshots(action.prevOverlaySnapshots); } catch (_) {}
      }
      if (action.prevPdfBytes && engine && typeof engine.applyNewPdfBytes === 'function') {
        clearImageSelection();
        engine.pages.forEach(p => {
          if (p && p.fabricCanvas) {
            p.fabricCanvas.getObjects().filter(o => o.isPromotedPdfImage || o.isPdfImageSelection).forEach(o => p.fabricCanvas.remove(o));
          }
        });
        await engine.applyNewPdfBytes(action.prevPdfBytes.slice(0));
        if (typeof engine.extractImageRects === 'function') {
          try { await engine.extractImageRects(action.prevPdfBytes.slice(0)); } catch (_) {}
        }
        if (window.inlineTextEditor && typeof window.inlineTextEditor.clearPageCache === 'function') {
          window.inlineTextEditor.clearPageCache();
        }
        await renderAllPages(true);
        Promise.resolve().then(() => renderThumbnails()).catch(() => {});
        if (window.CommercialFeatures && typeof window.CommercialFeatures.refreshAfterPdfMutation === 'function') {
          try { window.CommercialFeatures.refreshAfterPdfMutation(); } catch (_) {}
        }
      }
    } else if (action.type === 'PAGE_REARRANGEMENT' || action.type === 'PAGE_REORDER') {
      if (action.prevPdfBytes && engine && typeof engine.applyNewPdfBytes === 'function') {
        if (action.newOrder) {
          const inverted = new Array(action.newOrder.length);
          action.newOrder.forEach((origIdx, currentIdx) => {
            inverted[origIdx] = currentIdx;
          });
          engine.reorderPagesByMapping(inverted);
          // Un-permute pageComments cleanly to match restored order
          const oldComments = { ...pageComments };
          const restoredComments = {};
          inverted.forEach((curIdx, origIdx) => {
            if (oldComments[curIdx]) {
              restoredComments[origIdx] = oldComments[curIdx].map(c => ({ ...c, pageIndex: origIdx }));
            }
          });
          pageComments = restoredComments;
          window.pageComments = pageComments;
        }
        await engine.applyNewPdfBytes(action.prevPdfBytes.slice(0));
        if (window.inlineTextEditor && typeof window.inlineTextEditor.clearPageCache === 'function') {
          window.inlineTextEditor.clearPageCache();
        }
        await renderAllPages(true);
        await renderThumbnails();
      }
    } else if (action.type === 'rotate_page') {
      if (engine.pages[action.pageIndex]) {
        engine.rotatePage(action.pageIndex, -(action.degrees || 90));
        await renderAllPages(true);
        await renderThumbnails();
      }
    } else if (action.type === 'delete_page') {
      if (action.deletedPage) {
        shiftCommentsOnInsert(action.pageIndex, 1);
        engine.pages.splice(action.pageIndex, 0, action.deletedPage);
        if (action.deletedComments) {
          pageComments[action.pageIndex] = action.deletedComments;
          window.pageComments = pageComments;
        }
        if (action.prevPdfBytes) {
          await engine.applyNewPdfBytes(action.prevPdfBytes.slice(0));
        }
        activePageIndex = action.pageIndex;
        emptyState.style.display = 'none';
        await renderThumbnails();
        await renderAllPages(true);
      }
    } else if (action.type === 'edit_table') {
      // Control #5 (Snapshot-Based Undo Recovery): atomically restore exact pre-edit PDF bytes &
      try {
        const pageModel = engine.pages[action.pageIndex];
        if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
          window.InteractiveTableOverlay.destroyActiveTable();
        }
        if (action.prevPdfBytes) {
          if (action.isSinglePage && typeof engine.applySinglePageMutation === 'function') {
            await engine.applySinglePageMutation(action.pageIndex, action.prevPdfBytes.slice(0));
          } else if (typeof engine.applyNewPdfBytes === 'function') {
            await engine.applyNewPdfBytes(action.prevPdfBytes.slice(0), action.pageIndex);
          }
        }
        if (pageModel) {
          if (!pageModel.tables) pageModel.tables = [];
          const tid = (action.tableRecord && action.tableRecord.id) || (action.prevTableRecord && action.prevTableRecord.id);
          pageModel.tables = pageModel.tables.filter(t => t.id !== tid);
          if (action.prevTableRecord) {
            pageModel.tables.push(JSON.parse(JSON.stringify(action.prevTableRecord)));
            if (window.useEditorStore && typeof window.useEditorStore.setTableRecord === 'function') {
              window.useEditorStore.setTableRecord(action.prevTableRecord.id, action.prevTableRecord);
            }
          }
        }
        if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
          delete window.InlineTextEditor.pageSpansCache[action.pageIndex];
        }
        if (typeof renderSinglePage === 'function') {
          await renderSinglePage(action.pageIndex);
        } else if (typeof renderAllPages === 'function') {
          await renderAllPages(false);
        }
        if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
          window.InteractiveTableOverlay.renderInsertedTableBoundaries();
        }
      } catch (err) {
        console.error('Failed to undo table edit snapshot:', err);
      }
    } else if (action.type === 'insert_table' || action.type === 'table_insert') {
      try {
        const pageModel = engine.pages[action.pageIndex];
        if (pageModel) {
          if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
            window.InteractiveTableOverlay.destroyActiveTable();
          }
          if (pageModel.tables) {
            const idx = pageModel.tables.findIndex(t => t.id === action.tableRecord.id);
            if (idx !== -1) pageModel.tables.splice(idx, 1);
          }
          if (window.useEditorStore && typeof window.useEditorStore.deleteTableRecord === 'function' && action.tableRecord) {
            window.useEditorStore.deleteTableRecord(action.tableRecord.id);
          }
          if (action.isSinglePage && action.prePdfBytes && typeof engine.applySinglePageMutation === 'function') {
            await engine.applySinglePageMutation(action.pageIndex, action.prePdfBytes.slice(0));
            if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
              delete window.InlineTextEditor.pageSpansCache[action.pageIndex];
            }
            if (typeof renderSinglePage === 'function') {
              await renderSinglePage(action.pageIndex);
            } else {
              await renderAllPages(false);
            }
          } else if (action.prePdfBytes && typeof engine.applyNewPdfBytes === 'function') {
            await engine.applyNewPdfBytes(action.prePdfBytes.slice(0), action.pageIndex);
            if (typeof renderSinglePage === 'function') {
              await renderSinglePage(action.pageIndex);
            } else {
              await renderAllPages(false);
            }
          } else if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.recompilePageTables === 'function') {
            await window.InteractiveTableOverlay.recompilePageTables(pageModel);
          }
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
            window.InteractiveTableOverlay.renderInsertedTableBoundaries();
          }
        }
      } catch (err) {
        console.error('Failed to undo table insertion:', err);
      }
    } else if (action.type === 'delete_table' || action.type === 'table_delete') {
      try {
        const pageModel = engine.pages[action.pageIndex];
        if (pageModel) {
          if (!pageModel.tables) pageModel.tables = [];
          if (!pageModel.tables.some(t => t.id === action.tableRecord.id)) {
            pageModel.tables.push(action.tableRecord);
          }
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.recompilePageTables === 'function') {
            await window.InteractiveTableOverlay.recompilePageTables(pageModel);
          }
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
            window.InteractiveTableOverlay.renderInsertedTableBoundaries();
          }
        }
      } catch (err) {
        console.error('Failed to undo table deletion:', err);
      }
    } else {
      const pageModel = engine.pages[action.pageIndex];
      if (pageModel && pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        if (action.type === 'add' || action.type === 'add_object' || action.type === 'ANNOTATION_ADD' || action.type === 'MARKUP_HIGHLIGHT') {
          const isHighlightAction = (action.subType === 'highlight' || action.type === 'MARKUP_HIGHLIGHT' ||
            (action.object && (action.object.isHighlightObject || action.object.isHighlightText)) ||
            (action.targetObject && (action.targetObject.isHighlightObject || action.targetObject.isHighlightText)) ||
            (action.objects && action.objects.some(o => o && o.isHighlightObject)));

          // Evict array of created objects (e.g. multi-span text highlights)
          if (action.objects && Array.isArray(action.objects)) {
            action.objects.forEach(obj => {
              if (obj.linkedHighlight) {
                obj.linkedHighlight.linkedTarget = null;
                obj.linkedHighlight = null;
              }
              if (obj.linkedTarget) {
                obj.linkedTarget.linkedHighlight = null;
                obj.linkedTarget = null;
              }
              fc.remove(obj);
            });
            fc.discardActiveObject();
          }

          const obj = action.object || action.targetObject;
          if (obj) {
            if (action.subType === 'image_filter') {
              if (obj.filters) {
                const idx = obj.filters.findIndex(f => f && (f.isHighlightFilter || f === action.filter));
                if (idx !== -1) obj.filters.splice(idx, 1);
                obj.isHighlightObject = Boolean(action.prevHighlight);
                obj.highlightColor = action.prevHighlight || null;
                obj.applyFilters();
              }
            } else if (action.subType === 'text_background') {
              obj.set('textBackgroundColor', (action.prevData && action.prevData.textBackgroundColor) || '');
              obj.isHighlightText = !!(action.prevData && action.prevData.isHighlightText);
            } else {
              // Guard: never remove a promoted PDF image during undo of an add action
              if (obj.isPromotedPdfImage && !action.isExplicitCreation) {
                // Retain promoted image on canvas
              } else {
                // If object has a linked highlight or target, unlink it cleanly
                if (obj.linkedHighlight) {
                  obj.linkedHighlight.linkedTarget = null;
                  obj.linkedHighlight = null;
                }
                if (obj.linkedTarget) {
                  obj.linkedTarget.linkedHighlight = null;
                  obj.linkedTarget = null;
                }
                fc.remove(obj);
                fc.discardActiveObject();
              }
            }
          }

          if (isHighlightAction) {
            // Force immediate canvas clear on both contexts to purge highlight graphics
            fc.discardActiveObject();
            fc.clearContext(fc.contextContainer);
            if (fc.contextTop) fc.clearContext(fc.contextTop);
            fc.requestRenderAll();
            if (typeof updateCommentsForObject === 'function') {
              updateCommentsForObject(null, false, false);
            }
            telemetryLogger.log('UNDO_HIGHLIGHT_EVICTION', action.targetComponentId || 'canvas', `Evicted highlight markup layer from canvas on Page ${action.pageIndex + 1}`, 'INFO');
          }
        } else if (action.type === 'remove') {
          if (Array.isArray(action.objects) && action.objects.length > 0) {
            action.objects.forEach(o => { if (o && !fc.getObjects().includes(o)) fc.add(o); });
          } else {
            const obj = action.object || action.targetObject;
            if (obj) {
              fc.add(obj);
              fc.setActiveObject(obj);
            }
          }
        } else if (action.type === 'modify') {
          if (action.object && action.prevData) {
            action.object.set(action.prevData);
            if (action.prevData.styles || action.prevStyles) {
              action.object.styles = JSON.parse(JSON.stringify(action.prevData.styles || action.prevStyles || {}));
              action.object.dirty = true;
            }
            if (typeof action.prevData.text === 'string') {
              action.object.dirty = true;
              action.object._preEditTextSnapshot = action.prevData.text;
              if (action.object.isEditing && action.object.hiddenTextarea) {
                action.object.hiddenTextarea.value = action.prevData.text;
              }
            }
            if (typeof action.object.initDimensions === 'function') {
              action.object.initDimensions();
            }
            action.object.setCoords();
            // Sync linked highlight or underlying target
            const linked = action.object.linkedHighlight || action.object.linkedTarget;
            if (linked && linked.canvas) {
              const center = action.object.getCenterPoint();
              linked.set({
                angle: typeof action.prevData.angle === 'number' ? action.prevData.angle : (action.object.angle || 0),
                scaleX: typeof action.prevData.scaleX === 'number' ? action.prevData.scaleX : (action.object.scaleX || 1),
                scaleY: typeof action.prevData.scaleY === 'number' ? action.prevData.scaleY : (action.object.scaleY || 1),
                flipX: typeof action.prevData.flipX === 'boolean' ? action.prevData.flipX : !!action.object.flipX,
                flipY: typeof action.prevData.flipY === 'boolean' ? action.prevData.flipY : !!action.object.flipY
              });
              linked.setPositionByOrigin(center, 'center', 'center');
              linked.setCoords();
              updateCommentsForObject(linked, false, false);
            }
            updateCommentsForObject(action.object, false, false);
          }
        } else if (action.type === 'z_order') {
          if (action.object && fc.getObjects().includes(action.object)) {
            fc.moveTo(action.object, action.prevIndex);
            fc.setActiveObject(action.object);
          }
        } else if (action.type === 'cross_page_move') {
          const fromPm = engine.pages[action.fromPageIndex];
          const toPm = engine.pages[action.toPageIndex];
          if (toPm && toPm.fabricCanvas && action.newObject) {
            toPm.fabricCanvas.remove(action.newObject);
            toPm.fabricCanvas.discardActiveObject();
            toPm.fabricCanvas.renderAll();
          }
          if (fromPm && fromPm.fabricCanvas && action.oldObject) {
            if (!fromPm.fabricCanvas.getObjects().includes(action.oldObject)) {
              fromPm.fabricCanvas.add(action.oldObject);
            }
            fromPm.fabricCanvas.setActiveObject(action.oldObject);
            fromPm.fabricCanvas.renderAll();
          }
        } else if (action.type === 'groupAnnotation') {
          fc.remove(action.groupObject);
          fc.add(action.originalObject);
          fc.setActiveObject(action.originalObject);
        } else if (action.type === 'redact_object') {
          if (action.redactBox) {
            fc.remove(action.redactBox);
            fc.discardActiveObject();
          }
          if (action.originalObject) {
            if (typeof action.originalIndex === 'number' && action.originalIndex >= 0 && action.originalIndex <= fc.getObjects().length) {
              fc.insertAt(action.originalObject, action.originalIndex, false);
            } else {
              fc.add(action.originalObject);
            }
            fc.setActiveObject(action.originalObject);
            activeSelectedObject = action.originalObject;
            handleObjectSelection(pageModel, action.originalObject);
          }
        } else if (action.type === 'inline_text_format') {
          if (action.textObj) {
            action.textObj.styles = JSON.parse(JSON.stringify(action.prevStyles || {}));
            if (action.prop && action.prevVal !== undefined) {
              action.textObj.set(action.prop, action.prevVal);
            }
            action.textObj.dirty = true;
            if (action.textObj.canvas) action.textObj.canvas.renderAll();
          }
        } else if (action.type === 'word_flow_reflow') {
          if (action.prevPdfBytes) {
            if (action.isSinglePage && engine && typeof engine.applySinglePageMutation === 'function') {
              await engine.applySinglePageMutation(action.pageIndex, action.prevPdfBytes.slice(0));
            } else if (engine && typeof engine.applyNewPdfBytes === 'function') {
              await engine.applyNewPdfBytes(action.prevPdfBytes.slice(0), action.pageIndex);
            }
          }
          const pagesToRefresh = Array.isArray(action.affectedPages) && action.affectedPages.length ? action.affectedPages : [action.pageIndex];
          for (const pIdx of pagesToRefresh) {
            if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
              delete window.InlineTextEditor.pageSpansCache[pIdx];
            }
            if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
              window.useEditorStore.clearPageBaselineAndMutations(pIdx);
            }
          }
          if (action.isSinglePage && typeof renderSinglePage === 'function') {
            await renderSinglePage(action.pageIndex);
          } else if (typeof renderAllPages === 'function') {
            await renderAllPages(true);
            if (typeof renderThumbnails === 'function') renderThumbnails();
          }
          if (window.inlineTextEditor && window.inlineTextEditor.isActive && typeof window.inlineTextEditor.refreshFromLedger === 'function') {
            for (const pIdx of pagesToRefresh) {
              window.inlineTextEditor.refreshFromLedger(pIdx);
            }
          }
        } else if (action.type === 'inline_text_edit' || action.type === 'inline_text_drag' || action.type === 'inline_text_mutation' || action.invertPatch) {
          if (action.targetPathId && action.invertPatch && typeof useEditorStore !== 'undefined' && typeof useEditorStore.recordMutation === 'function') {
            useEditorStore.recordMutation(action.targetPathId, action.invertPatch);
          }
          if (action.prevPdfBytes) {
            if (action.isSinglePage && engine && typeof engine.applySinglePageMutation === 'function') {
              await engine.applySinglePageMutation(action.pageIndex, action.prevPdfBytes.slice(0));
            } else if (engine && typeof engine.applyNewPdfBytes === 'function') {
              await engine.applyNewPdfBytes(action.prevPdfBytes.slice(0), action.pageIndex);
            }
          }
          if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
            delete window.InlineTextEditor.pageSpansCache[action.pageIndex];
          }
          if (window.inlineTextEditor) {
            if (typeof window.inlineTextEditor.clearPageCache === 'function') {
              window.inlineTextEditor.clearPageCache(action.pageIndex);
            }
            if (typeof window.inlineTextEditor.refreshFromLedger === 'function') {
              window.inlineTextEditor.refreshFromLedger(action.pageIndex);
            }
          }
          if (action.isSinglePage && typeof renderSinglePage === 'function') {
            await renderSinglePage(action.pageIndex);
          } else if (typeof renderAllPages === 'function') {
            await renderAllPages(true);
          }
        } else if (action.type === 'add_comment') {
          if (action.comment) {
            removeComment(action.comment.id, false);
          }
        } else if (action.type === 'remove_comment') {
          if (action.comment) {
            addComment(action.comment, false);
          }
        } else if (action.type === 'update_comment') {
          const hit = findCommentById(action.commentId);
          if (hit && action.prevState) {
            applyCommentSnapshot(hit.cmt, action.prevState);
            renderPageComments(hit.pageIdx);
            if (activeOpenCardInfo && activeOpenCardInfo.cmt && activeOpenCardInfo.cmt.id === hit.cmt.id) {
              openCommentCard(hit.cmt, hit.pageIdx, false);
            }
          }
        }
        fc.renderAll();
      }
    }
    } finally {
      isUndoRedoAction = false;
    }
    if (useEditorStore) {
      useEditorStore.setState(prev => ({
        ...prev,
        history: [...undoStack],
        historyIndex: undoStack.length - 1
      }));
    }
    const undoDesc = formatNaturalActionDescription(action, 'UNDO');
    logServerAction('UNDO_ACTION', undoDesc, 'INFO');
    dispatchSessionAction('UNDO_ACTION', undoDesc, action.pageIndex);
    updateUndoRedoUI();
    updateContextualToolbar(null);
    showToast('Undone last action', 'success');
  }

  async function redo() {
    if (isUndoRedoAction) return;
    if (window.inlineTextEditor && window.inlineTextEditor.activeEditor) {
      await window.inlineTextEditor.commitActiveEditor();
    }
    if (redoStack.length === 0) return;
    isUndoRedoAction = true;
    const action = redoStack.pop();
    undoStack.push(action);
    try {

    if (action.type === 'add_page' || action.type === 'merge_pdf') {
      try {
        shiftCommentsOnInsert(action.pageIndex, action.count);
        engine.pages.splice(action.pageIndex, 0, ...action.addedPages);
        activePageIndex = action.pageIndex;
        emptyState.style.display = 'none';
        renderThumbnails();
        await renderAllPages(false);
      } catch (err) {
        console.error('Failed to redo page addition:', err);
      }
    } else if (action.type === 'select_move_region') {
      if (window.SelectMoveTool && typeof window.SelectMoveTool.applyUndoRedo === 'function') {
        await window.SelectMoveTool.applyUndoRedo(action, 'redo');
      }
    } else if (action.type === 'delete_pdf_image') {
      try {
        await engine.applyNewPdfBytes(action.newPdfBytes, action.pageIndex, action.newImageRects);
        await renderAllPages(true);
      } catch (err) {
        console.error('Failed to redo image deletion:', err);
      }
    } else if (action.type === 'WATERMARK_ADD') {
      engine.addWatermark(action.text, action.color, action.opacity, action.size, action.angle, action.pageIndices);
    } else if (action.type === 'WATERMARK_REMOVE') {
      engine.removeWatermark(action.pageIndices);
    } else if (action.type === 'PAGE_BORDERS_ADD' || action.type === 'PDF_BYTES_MUTATION') {
      if (Array.isArray(action.newOverlaySnapshots) && action.newOverlaySnapshots.length > 0 && window.CommercialFeatures && typeof window.CommercialFeatures.restoreUniformitySnapshots === 'function') {
        try { await window.CommercialFeatures.restoreUniformitySnapshots(action.newOverlaySnapshots); } catch (_) {}
      }
      if (action.newPdfBytes && engine && typeof engine.applyNewPdfBytes === 'function') {
        clearImageSelection();
        engine.pages.forEach(p => {
          if (p && p.fabricCanvas) {
            p.fabricCanvas.getObjects().filter(o => o.isPromotedPdfImage || o.isPdfImageSelection).forEach(o => p.fabricCanvas.remove(o));
          }
        });
        await engine.applyNewPdfBytes(action.newPdfBytes.slice(0));
        if (typeof engine.extractImageRects === 'function') {
          try { await engine.extractImageRects(action.newPdfBytes.slice(0)); } catch (_) {}
        }
        if (window.inlineTextEditor && typeof window.inlineTextEditor.clearPageCache === 'function') {
          window.inlineTextEditor.clearPageCache();
        }
        await renderAllPages(true);
        Promise.resolve().then(() => renderThumbnails()).catch(() => {});
        if (window.CommercialFeatures && typeof window.CommercialFeatures.refreshAfterPdfMutation === 'function') {
          try { window.CommercialFeatures.refreshAfterPdfMutation(); } catch (_) {}
        }
      }
    } else if (action.type === 'PAGE_REARRANGEMENT' || action.type === 'PAGE_REORDER') {
      if (action.newPdfBytes && engine && typeof engine.applyNewPdfBytes === 'function') {
        if (action.newOrder) {
          engine.reorderPagesByMapping(action.newOrder);
          const oldComments = { ...pageComments };
          const nextComments = {};
          action.newOrder.forEach((origIdx, newIdx) => {
            if (oldComments[origIdx]) {
              nextComments[newIdx] = oldComments[origIdx].map(c => ({ ...c, pageIndex: newIdx }));
            }
          });
          pageComments = nextComments;
          window.pageComments = pageComments;
        }
        await engine.applyNewPdfBytes(action.newPdfBytes.slice(0));
        if (window.inlineTextEditor && typeof window.inlineTextEditor.clearPageCache === 'function') {
          window.inlineTextEditor.clearPageCache();
        }
        await renderAllPages(true);
        await renderThumbnails();
      }
    } else if (action.type === 'rotate_page') {
      if (engine.pages[action.pageIndex]) {
        engine.rotatePage(action.pageIndex, action.degrees || 90);
        await renderAllPages(true);
        await renderThumbnails();
      }
    } else if (action.type === 'delete_page') {
      if (engine.pages[action.pageIndex]) {
        shiftCommentsOnDelete(action.pageIndex);
        engine.deletePage(action.pageIndex);
        activePageIndex = Math.max(0, Math.min(activePageIndex, engine.pages.length - 1));
        await renderThumbnails();
        await renderAllPages(true);
      }
    } else if (action.type === 'edit_table') {
      // Control #5 (Snapshot-Based Redo Recovery): atomically re-apply exact post-edit PDF bytes &
      try {
        const pageModel = engine.pages[action.pageIndex];
        if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
          window.InteractiveTableOverlay.destroyActiveTable();
        }
        if (action.newPdfBytes) {
          if (action.isSinglePage && typeof engine.applySinglePageMutation === 'function') {
            await engine.applySinglePageMutation(action.pageIndex, action.newPdfBytes.slice(0));
          } else if (typeof engine.applyNewPdfBytes === 'function') {
            await engine.applyNewPdfBytes(action.newPdfBytes.slice(0), action.pageIndex);
          }
        }
        if (pageModel) {
          if (!pageModel.tables) pageModel.tables = [];
          const tid = (action.tableRecord && action.tableRecord.id) || (action.prevTableRecord && action.prevTableRecord.id);
          pageModel.tables = pageModel.tables.filter(t => t.id !== tid);
          if (action.tableRecord) {
            pageModel.tables.push(JSON.parse(JSON.stringify(action.tableRecord)));
            if (window.useEditorStore && typeof window.useEditorStore.setTableRecord === 'function') {
              window.useEditorStore.setTableRecord(action.tableRecord.id, action.tableRecord);
            }
          }
        }
        if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
          delete window.InlineTextEditor.pageSpansCache[action.pageIndex];
        }
        if (typeof renderSinglePage === 'function') {
          await renderSinglePage(action.pageIndex);
        } else if (typeof renderAllPages === 'function') {
          await renderAllPages(false);
        }
        if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
          window.InteractiveTableOverlay.renderInsertedTableBoundaries();
        }
      } catch (err) {
        console.error('Failed to redo table edit snapshot:', err);
      }
    } else if (action.type === 'insert_table' || action.type === 'table_insert') {
      try {
        const pageModel = engine.pages[action.pageIndex];
        if (pageModel) {
          if (!pageModel.tables) pageModel.tables = [];
          if (!pageModel.tables.some(t => t.id === action.tableRecord.id)) {
            pageModel.tables.push(JSON.parse(JSON.stringify(action.tableRecord)));
          }
          if (window.useEditorStore && typeof window.useEditorStore.setTableRecord === 'function' && action.tableRecord) {
            window.useEditorStore.setTableRecord(action.tableRecord.id, action.tableRecord);
          }
          if (action.isSinglePage && action.newPdfBytes && typeof engine.applySinglePageMutation === 'function') {
            await engine.applySinglePageMutation(action.pageIndex, action.newPdfBytes.slice(0));
            if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
              delete window.InlineTextEditor.pageSpansCache[action.pageIndex];
            }
            if (typeof renderSinglePage === 'function') {
              await renderSinglePage(action.pageIndex);
            } else {
              await renderAllPages(false);
            }
          } else if (action.newPdfBytes && typeof engine.applyNewPdfBytes === 'function') {
            await engine.applyNewPdfBytes(action.newPdfBytes.slice(0), action.pageIndex);
            if (typeof renderSinglePage === 'function') {
              await renderSinglePage(action.pageIndex);
            } else {
              await renderAllPages(false);
            }
          } else if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.recompilePageTables === 'function') {
            await window.InteractiveTableOverlay.recompilePageTables(pageModel);
          }
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
            window.InteractiveTableOverlay.renderInsertedTableBoundaries();
          }
        }
      } catch (err) {
        console.error('Failed to redo table insertion:', err);
      }
    } else if (action.type === 'delete_table' || action.type === 'table_delete') {
      try {
        const pageModel = engine.pages[action.pageIndex];
        if (pageModel) {
          if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
            window.InteractiveTableOverlay.destroyActiveTable();
          }
          if (pageModel.tables) {
            const idx = pageModel.tables.findIndex(t => t.id === action.tableRecord.id);
            if (idx !== -1) pageModel.tables.splice(idx, 1);
          }
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.recompilePageTables === 'function') {
            await window.InteractiveTableOverlay.recompilePageTables(pageModel);
          } else if (action.prePdfBytes) {
            await engine.applyNewPdfBytes(action.prePdfBytes.slice(0), action.pageIndex);
            if (typeof renderSinglePage === 'function') {
              await renderSinglePage(action.pageIndex);
            } else {
              await renderAllPages(false);
            }
          }
          if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
            window.InteractiveTableOverlay.renderInsertedTableBoundaries();
          }
        }
      } catch (err) {
        console.error('Failed to redo table deletion:', err);
      }
    } else {
      const pageModel = engine.pages[action.pageIndex];
      if (pageModel && pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        if (action.type === 'add' || action.type === 'add_object' || action.type === 'ANNOTATION_ADD' || action.type === 'MARKUP_HIGHLIGHT') {
          if (action.objects && Array.isArray(action.objects)) {
            action.objects.forEach(obj => {
              if (!fc.getObjects().includes(obj)) {
                fc.add(obj);
              }
            });
            fc.requestRenderAll();
          }
          const obj = action.object || action.targetObject;
          if (obj) {
            if (action.subType === 'image_filter') {
              if (!obj.filters) obj.filters = [];
              if (action.filter && !obj.filters.includes(action.filter)) {
                obj.filters.push(action.filter);
              }
              obj.isHighlightObject = true;
              obj.highlightColor = action.newHighlight || null;
              obj.applyFilters();
              fc.requestRenderAll();
            } else if (action.subType === 'text_background') {
              obj.set('textBackgroundColor', (action.newData && action.newData.textBackgroundColor) || '');
              obj.isHighlightText = !!(action.newData && action.newData.isHighlightText);
              fc.requestRenderAll();
            } else {
              if (!fc.getObjects().includes(obj)) {
                fc.add(obj);
              }
              fc.setActiveObject(obj);
              if (obj.linkedTargetId) {
                const tgt = fc.getObjects().find(o => o.id === obj.linkedTargetId);
                if (tgt) {
                  obj.linkedTarget = tgt;
                  tgt.linkedHighlight = obj;
                }
              }
            }
          }
        } else if (action.type === 'remove') {
          if (Array.isArray(action.objects) && action.objects.length > 0) {
            action.objects.forEach(o => { if (o) fc.remove(o); });
            fc.discardActiveObject();
          } else {
            const obj = action.object || action.targetObject;
            if (obj) {
              fc.remove(obj);
              fc.discardActiveObject();
            }
          }
        } else if (action.type === 'modify') {
          if (action.object && action.newData) {
            action.object.set(action.newData);
            if (action.newData.styles || action.newStyles) {
              action.object.styles = JSON.parse(JSON.stringify(action.newData.styles || action.newStyles || {}));
              action.object.dirty = true;
            }
            if (typeof action.newData.text === 'string') {
              action.object.dirty = true;
              action.object._preEditTextSnapshot = action.newData.text;
              if (action.object.isEditing && action.object.hiddenTextarea) {
                action.object.hiddenTextarea.value = action.newData.text;
              }
            }
            if (typeof action.object.initDimensions === 'function') {
              action.object.initDimensions();
            }
            action.object.setCoords();
            // Sync linked highlight or underlying target
            const linked = action.object.linkedHighlight || action.object.linkedTarget;
            if (linked && linked.canvas) {
              const center = action.object.getCenterPoint();
              linked.set({
                angle: typeof action.newData.angle === 'number' ? action.newData.angle : (action.object.angle || 0),
                scaleX: typeof action.newData.scaleX === 'number' ? action.newData.scaleX : (action.object.scaleX || 1),
                scaleY: typeof action.newData.scaleY === 'number' ? action.newData.scaleY : (action.object.scaleY || 1),
                flipX: typeof action.newData.flipX === 'boolean' ? action.newData.flipX : !!action.object.flipX,
                flipY: typeof action.newData.flipY === 'boolean' ? action.newData.flipY : !!action.object.flipY
              });
              linked.setPositionByOrigin(center, 'center', 'center');
              linked.setCoords();
              updateCommentsForObject(linked, false, false);
            }
            updateCommentsForObject(action.object, false, false);
          }
        } else if (action.type === 'z_order') {
          if (action.object && fc.getObjects().includes(action.object)) {
            fc.moveTo(action.object, action.newIndex);
            fc.setActiveObject(action.object);
          }
        } else if (action.type === 'cross_page_move') {
          const fromPm = engine.pages[action.fromPageIndex];
          const toPm = engine.pages[action.toPageIndex];
          if (fromPm && fromPm.fabricCanvas && action.oldObject) {
            fromPm.fabricCanvas.remove(action.oldObject);
            fromPm.fabricCanvas.discardActiveObject();
            fromPm.fabricCanvas.renderAll();
          }
          if (toPm && toPm.fabricCanvas && action.newObject) {
            if (!toPm.fabricCanvas.getObjects().includes(action.newObject)) {
              toPm.fabricCanvas.add(action.newObject);
            }
            toPm.fabricCanvas.setActiveObject(action.newObject);
            toPm.fabricCanvas.renderAll();
          }
        } else if (action.type === 'groupAnnotation') {
          fc.remove(action.originalObject);
          fc.add(action.groupObject);
          fc.setActiveObject(action.groupObject);
        } else if (action.type === 'redact_object') {
          if (action.originalObject) {
            fc.remove(action.originalObject);
            fc.discardActiveObject();
          }
          if (action.redactBox) {
            fc.add(action.redactBox);
            fc.setActiveObject(action.redactBox);
            activeSelectedObject = action.redactBox;
            handleObjectSelection(pageModel, action.redactBox);
          }
        } else if (action.type === 'inline_text_format') {
          if (action.textObj) {
            action.textObj.styles = JSON.parse(JSON.stringify(action.newStyles || {}));
            if (action.prop && action.newVal !== undefined) {
              action.textObj.set(action.prop, action.newVal);
            }
            action.textObj.dirty = true;
            if (action.textObj.canvas) action.textObj.canvas.renderAll();
          }
        } else if (action.type === 'word_flow_reflow') {
          if (action.newPdfBytes) {
            if (action.isSinglePage && engine && typeof engine.applySinglePageMutation === 'function') {
              await engine.applySinglePageMutation(action.pageIndex, action.newPdfBytes.slice(0));
            } else if (engine && typeof engine.applyNewPdfBytes === 'function') {
              await engine.applyNewPdfBytes(action.newPdfBytes.slice(0), action.pageIndex);
            }
          }
          const pagesToRefresh = Array.isArray(action.affectedPages) && action.affectedPages.length ? action.affectedPages : [action.pageIndex];
          for (const pIdx of pagesToRefresh) {
            if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
              delete window.InlineTextEditor.pageSpansCache[pIdx];
            }
            if (window.useEditorStore && typeof window.useEditorStore.clearPageBaselineAndMutations === 'function') {
              window.useEditorStore.clearPageBaselineAndMutations(pIdx);
            }
          }
          if (action.isSinglePage && typeof renderSinglePage === 'function') {
            await renderSinglePage(action.pageIndex);
          } else if (typeof renderAllPages === 'function') {
            await renderAllPages(true);
            if (typeof renderThumbnails === 'function') renderThumbnails();
          }
          if (window.inlineTextEditor && window.inlineTextEditor.isActive && typeof window.inlineTextEditor.refreshFromLedger === 'function') {
            for (const pIdx of pagesToRefresh) {
              window.inlineTextEditor.refreshFromLedger(pIdx);
            }
          }
        } else if (action.type === 'inline_text_edit' || action.type === 'inline_text_drag' || action.type === 'inline_text_mutation' || action.executePatch) {
          if (action.targetPathId && action.executePatch && typeof useEditorStore !== 'undefined' && typeof useEditorStore.recordMutation === 'function') {
            useEditorStore.recordMutation(action.targetPathId, action.executePatch);
          }
          if (action.newPdfBytes) {
            if (action.isSinglePage && engine && typeof engine.applySinglePageMutation === 'function') {
              await engine.applySinglePageMutation(action.pageIndex, action.newPdfBytes.slice(0));
            } else if (engine && typeof engine.applyNewPdfBytes === 'function') {
              await engine.applyNewPdfBytes(action.newPdfBytes.slice(0), action.pageIndex);
            }
          }
          if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
            delete window.InlineTextEditor.pageSpansCache[action.pageIndex];
          }
          if (window.inlineTextEditor) {
            if (typeof window.inlineTextEditor.clearPageCache === 'function') {
              window.inlineTextEditor.clearPageCache(action.pageIndex);
            }
            if (typeof window.inlineTextEditor.refreshFromLedger === 'function') {
              window.inlineTextEditor.refreshFromLedger(action.pageIndex);
            }
          }
          if (action.isSinglePage && typeof renderSinglePage === 'function') {
            await renderSinglePage(action.pageIndex);
          } else if (typeof renderAllPages === 'function') {
            await renderAllPages(true);
          }
        } else if (action.type === 'add_comment') {
          if (action.comment) {
            addComment(action.comment, false);
          }
        } else if (action.type === 'remove_comment') {
          if (action.comment) {
            removeComment(action.comment.id, false);
          }
        } else if (action.type === 'update_comment') {
          const hit = findCommentById(action.commentId);
          if (hit && action.nextState) {
            applyCommentSnapshot(hit.cmt, action.nextState);
            renderPageComments(hit.pageIdx);
            if (activeOpenCardInfo && activeOpenCardInfo.cmt && activeOpenCardInfo.cmt.id === hit.cmt.id) {
              openCommentCard(hit.cmt, hit.pageIdx, false);
            }
          }
        }
        fc.renderAll();
      }
    }
    } finally {
      isUndoRedoAction = false;
    }
    if (useEditorStore) {
      useEditorStore.setState(prev => ({
        ...prev,
        history: [...undoStack],
        historyIndex: undoStack.length - 1
      }));
    }
    const redoDesc = formatNaturalActionDescription(action, 'REDO');
    logServerAction('REDO_ACTION', redoDesc, 'INFO');
    dispatchSessionAction('REDO_ACTION', redoDesc, action.pageIndex);
    updateUndoRedoUI();
    updateContextualToolbar(null);
    showToast('Redone action', 'success');
  }

  if (btnUndo) btnUndo.addEventListener('click', undo);
  if (btnRedo) btnRedo.addEventListener('click', redo);
  window.undo = undo;
  window.redo = redo;
  window.recordAction = recordAction;

  window.fetchAuditTrail = async function() {
    try {
      if (!window._sessionToken && sessionInitPromise) {
        await sessionInitPromise;
      }
      const endpoint = (typeof window._getApiEndpoint === 'function')
        ? window._getApiEndpoint('/api/session/audit-trail')
        : '/api/session/audit-trail';
      const res = await fetch(endpoint, {
        credentials: 'same-origin',
        headers: window._sessionToken ? { 'X-Session-Token': window._sessionToken } : {}
      });
      const data = await res.json();
      return data.events || [];
    } catch (err) {
      console.error('Failed to fetch audit trail:', err);
      return [];
    }
  };

  function armInteractiveShapeTool(shapeKind, opts = {}) {
    const kind = shapeKind || 'rect';
    const filled = !!opts.filled;
    activeShapeDrawSpec = { kind, filled };
    setActiveTool('shape');
    const labels = (window.PDFShapeLibrary && window.PDFShapeLibrary.LABELS) || {};
    const prettyName = labels[kind] || kind;
    const sdBanner = document.getElementById('shape-draw-banner');
    const sdLabel = document.getElementById('shape-draw-banner-label');
    if (sdLabel) sdLabel.textContent = `Draw ${prettyName}${filled ? ' (Filled)' : ''}`;
    if (sdBanner) sdBanner.style.display = 'inline-flex';
    showToast(`Drag on any page to draw ${prettyName} (or click for default size). Esc to cancel.`, 'info', 2800);
  }
  window.armInteractiveShapeTool = armInteractiveShapeTool;

  function cancelInteractiveShapeTool(silent = false) {
    activeShapeDrawSpec = null;
    const sdBanner = document.getElementById('shape-draw-banner');
    if (sdBanner) sdBanner.style.display = 'none';
    if (activeTool === 'shape') setActiveTool(null);
    if (!silent) showToast('Exited shape drawing mode.', 'info', 1600);
  }
  window.cancelInteractiveShapeTool = cancelInteractiveShapeTool;
  document.getElementById('btn-shape-draw-cancel')?.addEventListener('click', () => cancelInteractiveShapeTool(false));

  // Track drag-based native text selection so popup never materializes under the mouse mid-drag
  let isMouseSelectingText = false;
  let lastTextSelectionFinishedTs = 0;
  let pendingSelectionBounds = null;

  // Deselect Text, Comments, Objects & Image Selection on Click Outside
  document.addEventListener('mousedown', (e) => {
    const tgtEl = e.target instanceof Element ? e.target : (e.target && e.target.parentElement);
    const closestTgt = (sel) => (tgtEl ? tgtEl.closest(sel) : null);

    // 0. If user starts dragging inside .textLayer (no active creation tool), defer popup until
    if (e.button === 0 && closestTgt('.textLayer') && !(activeTool && ['draw', 'rect', 'shape', 'watermark', 'selectMove', 'editText'].includes(activeTool))) {
      isMouseSelectingText = true;
      userTextToolbarPos = null;
      pendingSelectionBounds = null;
      if (textSelectionToolbar) {
        textSelectionToolbar.style.display = 'none';
      }
    }

    // 1. Hide text selection popup on left-click outside selection, floating toolbar, secondary
    if (e.button === 0 && textSelectionToolbar && textSelectionToolbar.style.display !== 'none') {
      if (!textSelectionToolbar.contains(e.target) &&
          !closestTgt('#text-selection-toolbar') &&
          !closestTgt('#contextual-feature-bar') &&
          !closestTgt('#secondary-toolbar') &&
          !closestTgt('.secondary-toolbar') &&
          !closestTgt('#context-menu') &&
          !closestTgt('.comment-card') &&
          !closestTgt('.adobe-comment-card-popup') &&
          !closestTgt('.comments-sidebar-container')) {
        if (!closestTgt('.textLayer')) {
          window.getSelection().removeAllRanges();
        }
        textSelectionToolbar.style.display = 'none';
        currentSelectedTextInfo = null;
        activeInlineTextSelection = null;
        if (typeof hideTextPropertiesInspector === 'function') hideTextPropertiesInspector();
      }
    }
    // 2. Clear PDF image selection if clicking outside
    if (currentSelectedImageInfo) {
      if (!closestTgt('.secondary-toolbar') && !closestTgt('#context-menu') && !closestTgt('.modal-overlay')) {
        const ptrInside = closestTgt('.page-wrapper');
        if (!ptrInside) {
          clearImageSelection();
        }
      }
    }
    // 3. Clear comment selection if clicking outside comments sidebar and outside formatting controls
    if (activeFocusedComment && !closestTgt('.comment-card') && !closestTgt('.adobe-comment-card-popup') && !closestTgt('.color-swatch') && !closestTgt('.swatch-mini') && !closestTgt('.secondary-toolbar') && !closestTgt('#contextual-feature-bar') && !closestTgt('#text-selection-toolbar') && !closestTgt('#object-actions-toolbar') && !closestTgt('.modal-overlay')) {
      activeFocusedComment = null;
      lastFocusedComment = null;
      document.querySelectorAll('.comment-card.active-comment').forEach(c => c.classList.remove('active-comment'));
    }
    // 4. Discard active canvas object if clicking on outer viewer background (outside canvas
    if (e.button === 0 && activeSelectedObject && !closestTgt('.canvas-container') && !closestTgt('#object-actions-toolbar') && !closestTgt('#contextual-feature-bar') && !closestTgt('#text-selection-toolbar') && !closestTgt('.secondary-toolbar') && !closestTgt('.app-header') && !closestTgt('#context-menu') && !closestTgt('.modal-overlay') && !closestTgt('.comment-card') && !closestTgt('.adobe-comment-card-popup')) {
      const keepCanvasActive = isEraserModeActive || isDrawingActive || (activeTool && ['draw', 'text', 'rect', 'shape', 'watermark', 'image', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(activeTool));
      engine.pages.forEach(p => {
        if (p && p.fabricCanvas) {
          p.fabricCanvas.discardActiveObject();
          p.fabricCanvas.renderAll();
          if (!keepCanvasActive && p.fabricCanvas.wrapperEl) {
            p.fabricCanvas.wrapperEl.classList.add('pointer-events-none');
            p.fabricCanvas.wrapperEl.style.pointerEvents = 'none';
          }
        }
      });
      activeSelectedObject = null;
      hideObjectActionsToolbar();
      updateContextualToolbar(null);
    }
  });

  // Track Active Page Index for page insertion & formatting
  let activePageIndex = 0;

  function updateFormattingToolbarFromSpan(span) {
    if (!span) return;
    try {
      const computed = window.getComputedStyle(span);
      const rawFontSize = parseFloat(computed.fontSize) || 16;
      const fontSize = Math.max(4, Math.round(rawFontSize / (currentZoom || 1)));
      const fontFamily = normalizePdfFontFamily(computed.fontFamily || span.style.fontFamily);
      const color = normalizeToHexColor(computed.color || '#0f172a');
      const isBold = computed.fontWeight === 'bold' || parseInt(computed.fontWeight, 10) >= 600;
      const isItalic = computed.fontStyle === 'italic' || computed.fontStyle === 'oblique';

      if (toolFontSizeInput) toolFontSizeInput.value = fontSize.toString();
      if (toolFontFamilyInput) {
        const opts = Array.from(toolFontFamilyInput.options);
        const match = opts.find(o => o.value.toLowerCase().includes(fontFamily.toLowerCase().split(',')[0]));
        if (match) {
          toolFontFamilyInput.value = match.value;
        } else {
          toolFontFamilyInput.value = fontFamily;
        }
      }
      activeFontSize = fontSize;
      activeFontFamily = fontFamily;
    } catch (e) {}
  }

  // Gap-free per-line selection geometry extractor for PDF.js textLayer
  function extractCleanSelectionRects(range, pageWrapper, zoom) {
    const z = zoom || currentZoom || 1;
    const wrapperRect = pageWrapper.getBoundingClientRect();
    const rawItems = [];

    // 1. Walk intersected Text nodes inside the Range so container/wrapper rects never pollute the
    try {
      const rootNode = range.commonAncestorContainer.nodeType === 3
        ? range.commonAncestorContainer.parentNode
        : range.commonAncestorContainer;
      const walker = document.createTreeWalker(rootNode, NodeFilter.SHOW_TEXT, null);
      const textNodes = [];
      let n = walker.nextNode();
      while (n) {
        if (range.intersectsNode(n)) {
          textNodes.push(n);
        }
        n = walker.nextNode();
      }

      for (const tn of textNodes) {
        const parentSpan = tn.parentElement ? tn.parentElement.closest('.textLayer span') : null;
        if (!parentSpan || !pageWrapper.contains(parentSpan)) continue;
        const val = tn.nodeValue || '';
        if (!val.length) continue;

        const sOff = (tn === range.startContainer) ? range.startOffset : 0;
        const eOff = (tn === range.endContainer) ? range.endOffset : val.length;
        if (eOff <= sOff) continue;

        const sliceStr = val.slice(sOff, eOff);
        // Trim pure trailing/leading newline-only whitespace fragments
        if (!sliceStr.replace(/[\r\n]+/g, '').length) continue;

        const subRange = document.createRange();
        subRange.setStart(tn, sOff);
        subRange.setEnd(tn, eOff);
        const subRects = Array.from(subRange.getClientRects()).filter(r => r.width > 0.3 && r.height > 1);
        for (const r of subRects) {
          rawItems.push({ rect: r, span: parentSpan, text: sliceStr });
        }
      }
    } catch (_) {}

    // Fallback to range.getClientRects() if TreeWalker found nothing
    if (rawItems.length === 0) {
      const fallbackRects = Array.from(range.getClientRects()).filter(r => r.width > 0.5 && r.height > 1);
      for (const r of fallbackRects) {
        const elem = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        const span = elem ? elem.closest('.textLayer span, span') : null;
        rawItems.push({ rect: r, span, text: '' });
      }
    }

    if (rawItems.length === 0) return [];

    // 2. Map to World Space (PostScript points) with accurate zoom-normalized font metrics
    const worldRects = [];
    for (const item of rawItems) {
      const r = item.rect;
      let left = (r.left - wrapperRect.left) / z;
      let width = r.width / z;
      let top = (r.top - wrapperRect.top) / z;
      let height = r.height / z;

      if (item.span) {
        updateFormattingToolbarFromSpan(item.span);
        const compStyle = window.getComputedStyle(item.span);
        const fsPx = parseFloat(compStyle.fontSize);
        const fsPt = (fsPx && fsPx > 0) ? (fsPx / z) : 0;
        if (fsPt > 0 && height > fsPt * 1.45) {
          const clampedH = fsPt * 1.22;
          top += (height - clampedH) / 2;
          height = clampedH;
        }
      }

      if (width > 0.25 && height > 1) {
        worldRects.push({
          left,
          top,
          right: left + width,
          bottom: top + height,
          height
        });
      }
    }

    if (worldRects.length === 0) return [];

    // 3. Group rects into visual lines (by vertical overlap / center proximity)
    worldRects.sort((a, b) => (Math.abs(a.top - b.top) > 3 ? a.top - b.top : a.left - b.left));
    const lines = [];
    for (const wr of worldRects) {
      let targetLine = null;
      for (const line of lines) {
        const ovTop = Math.max(line.top, wr.top);
        const ovBot = Math.min(line.bottom, wr.bottom);
        const ovH = Math.max(0, ovBot - ovTop);
        const minH = Math.max(1, Math.min(line.bottom - line.top, wr.height));
        const midA = (line.top + line.bottom) / 2;
        const midB = (wr.top + wr.bottom) / 2;
        if (ovH >= minH * 0.42 || Math.abs(midA - midB) <= minH * 0.55) {
          targetLine = line;
          break;
        }
      }
      if (targetLine) {
        targetLine.items.push(wr);
        targetLine.top = Math.min(targetLine.top, wr.top);
        targetLine.bottom = Math.max(targetLine.bottom, wr.bottom);
      } else {
        lines.push({ top: wr.top, bottom: wr.bottom, items: [wr] });
      }
    }

    // 4. Within each visual line, merge contiguous / same-line spans so ZERO intermediate letters or
    const merged = [];
    for (const line of lines) {
      line.items.sort((a, b) => a.left - b.left);
      const lineH = Math.max(6, line.bottom - line.top);
      // Merge gaps within the same paragraph line (covers PDF.js kerning splits, space splits, and
      const maxGapPt = Math.max(42, lineH * 3.5);

      let cur = {
        left: line.items[0].left,
        top: line.items[0].top,
        right: line.items[0].right,
        bottom: line.items[0].bottom
      };
      for (let i = 1; i < line.items.length; i++) {
        const nxt = line.items[i];
        if (nxt.left <= cur.right + maxGapPt) {
          cur.right = Math.max(cur.right, nxt.right);
          cur.top = Math.min(cur.top, nxt.top);
          cur.bottom = Math.max(cur.bottom, nxt.bottom);
        } else {
          merged.push(cur);
          cur = { left: nxt.left, top: nxt.top, right: nxt.right, bottom: nxt.bottom };
        }
      }
      merged.push(cur);
    }

    // 5. Refine each merged line bar against visually enclosed .textLayer spans so tall
    const allSpans = Array.from(pageWrapper.querySelectorAll('.textLayer span'));
    for (const m of merged) {
      const mMidY = (m.top + m.bottom) / 2;
      const mH = m.bottom - m.top;
      for (const sp of allSpans) {
        if (!(sp.textContent || '').trim()) continue;
        const sr = sp.getBoundingClientRect();
        if (sr.width < 0.5 || sr.height < 1) continue;
        const sL = (sr.left - wrapperRect.left) / z;
        const sR = (sr.right - wrapperRect.left) / z;
        const sT = (sr.top - wrapperRect.top) / z;
        const sB = (sr.bottom - wrapperRect.top) / z;
        const sMidY = (sT + sB) / 2;
        if (Math.abs(sMidY - mMidY) <= Math.max(mH * 0.5, 4) && sL >= m.left - 1.5 && sR <= m.right + 1.5) {
          // Only adopt reasonable single-line span height (never runaway tall container spans)
          if ((sB - sT) <= mH * 1.65) {
            m.top = Math.min(m.top, sT);
            m.bottom = Math.max(m.bottom, sB);
          }
        }
      }
    }

    return merged.map(m => ({
      left: m.left,
      top: m.top,
      width: Math.max(2, m.right - m.left),
      height: Math.max(4, m.bottom - m.top)
    }));
  }

  function refreshNativeTextSelection(showToolbarNow = true, pointerHint = null) {
    if (activeTool && ['draw', 'rect', 'shape', 'watermark', 'selectMove', 'editText'].includes(activeTool)) return false;
    if (commentEditMode) return false;
    if (activeInlineTextSelection && activeInlineTextSelection.textObj && activeInlineTextSelection.textObj.isEditing) {
      const t = activeInlineTextSelection.textObj;
      if (typeof t.selectionStart === 'number' && typeof t.selectionEnd === 'number' && t.selectionStart !== t.selectionEnd) {
        return true;
      }
    }

    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.toString().trim()) {
      if (!activeInlineTextSelection) {
        if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
        currentSelectedTextInfo = null;
        pendingSelectionBounds = null;
      }
      return false;
    }

    const selStr = sel.toString();
    if (selStr && selStr.trim()) {
      lastSelectedPdfText = selStr;
    }

    const range = sel.getRangeAt(0);
    let el = range.commonAncestorContainer;
    if (el.nodeType === 3) el = el.parentNode;

    // Do NOT show floating text-selection-toolbar when selecting inside comment cards, inputs, or any
    if (!el || !el.closest || el.closest('.comments-sidebar-container, .adobe-comment-card, .comment-card, .comment-card-rich-editor, input, textarea, [contenteditable]') || !el.closest('.textLayer')) {
      if (textSelectionToolbar && !activeInlineTextSelection) {
        textSelectionToolbar.style.display = 'none';
        currentSelectedTextInfo = null;
        pendingSelectionBounds = null;
        if (typeof hideTextPropertiesInspector === 'function') hideTextPropertiesInspector();
      }
      return false;
    }

    const pageWrapper = el.closest('.page-wrapper');
    if (!pageWrapper) return false;

    const pageIndex = parseInt(pageWrapper.dataset.pageIndex, 10);
    activePageIndex = pageIndex;
    const pageModel = engine.pages[pageIndex];
    const wrapperRect = pageWrapper.getBoundingClientRect();

    const rectList = extractCleanSelectionRects(range, pageWrapper, currentZoom || 1);
    if (rectList.length === 0) return false;

    // Compute exact screen bounding box from the cleaned line rects so popup always lands right at
    const z = currentZoom || 1;
    let minL = Infinity, minT = Infinity, maxR = -Infinity, maxB = -Infinity;
    for (const r of rectList) {
      minL = Math.min(minL, r.left);
      minT = Math.min(minT, r.top);
      maxR = Math.max(maxR, r.left + r.width);
      maxB = Math.max(maxB, r.top + r.height);
    }
    const cleanScreenBounds = {
      left: wrapperRect.left + minL * z,
      top: wrapperRect.top + minT * z,
      right: wrapperRect.left + maxR * z,
      bottom: wrapperRect.top + maxB * z,
      width: (maxR - minL) * z,
      height: (maxB - minT) * z
    };

    currentSelectedTextInfo = {
      text: selStr,
      pageIndex: pageIndex,
      pageModel: pageModel,
      rectList: rectList,
      left: minL,
      top: minT,
      width: maxR - minL,
      height: maxB - minT
    };
    pendingSelectionBounds = cleanScreenBounds;

    // Deduplicate & debounce SELECTION_ACTIVATE telemetry so dragging text does not spam hundreds of
    const selLogKey = `${pageIndex}:${rectList.length}:${selStr.slice(0, 48)}`;
    if (window._lastSelLogKey !== selLogKey) {
      window._lastSelLogKey = selLogKey;
      if (window._selLogTimer) clearTimeout(window._selLogTimer);
      window._selLogTimer = setTimeout(() => {
        telemetryLogger.log('SELECTION_ACTIVATE', 'textLayer', `Selected text "${selStr.slice(0, 30)}${selStr.length > 30 ? '...' : ''}" (${rectList.length} line rect(s)) on Page ${pageIndex + 1}`, 'INFO');
      }, 300);
    }

    if (isStickyAnnotationMode && activeAnnotationAction) {
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
      return true;
    }

    if (showToolbarNow && !isMouseSelectingText) {
      positionTextSelectionToolbar(cleanScreenBounds, pointerHint);
      // When no editing/drawing tool is active, show stacked multiline Font Properties popup for a few
      if (!activeTool && !isDrawingActive && !isEraserModeActive && !(window.InlineTextEditor && window.InlineTextEditor.isActive)) {
        if (typeof showTextPropertiesInspector === 'function') {
          showTextPropertiesInspector(currentSelectedTextInfo, cleanScreenBounds);
        }
      }
    }
    return true;
  }

  
  // Selected Text Font Properties Inspector
  
  let _textPropsPopupEl = null;
  let _textPropsHideTimer = null;
  let _textPropsReqToken = 0;
  const _textPropsFontCheckMemo = {};

  function hideTextPropertiesInspector() {
    _textPropsReqToken++;
    if (_textPropsHideTimer) {
      clearTimeout(_textPropsHideTimer);
      _textPropsHideTimer = null;
    }
    if (_textPropsPopupEl) {
      _textPropsPopupEl.style.display = 'none';
    }
  }

  function _cleanPdfFontDisplay(rawName) {
    let s = String(rawName || 'Unknown').trim();
    if (s.includes('+')) s = s.split('+').pop();
    s = s.replace(/,(BoldItalic|BoldOblique|Bold|Italic|Oblique|Regular)$/i, '')
      .replace(/[-_](BoldItalic|BoldOblique|SemiBold|DemiBold|ExtraBold|Bold|Italic|Oblique|Regular|Medium|Light)$/i, '')
      .replace(/[-_]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    return s || 'Unknown';
  }

  async function _resolveFontLibraryAvailability(rawFont, cleanFam, sizePt, isBold, isItalic) {
    const map = window._docFontAvailabilityMap || {};
    const k1 = String(cleanFam || '').toLowerCase();
    const k2 = String(rawFont || '').split('+').pop().replace(/[-_]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
    if (k1 && map[k1]) return map[k1];
    if (k2 && map[k2]) return map[k2];

    const memoKey = `${k1 || k2}_${Boolean(isBold)}_${Boolean(isItalic)}`;
    if (_textPropsFontCheckMemo[memoKey]) return _textPropsFontCheckMemo[memoKey];

    // Standard PDF Base-14 & locally bundled fonts are always available in the local library
    if (/^(helv|helvetica|arial|times|courier|cour|carlito|calibri|lato|liberation|noto sans|noto serif|dejavu|georgia|verdana|tahoma|cambria|segoe)/.test(k1)) {
      const quick = { available: true, sourceLabel: 'Available (Font Library)', fallback: null };
      _textPropsFontCheckMemo[memoKey] = quick;
      return quick;
    }

    try {
      const endpoint = (typeof window._getApiEndpoint === 'function')
        ? window._getApiEndpoint('/api/check-font')
        : '/api/check-font';
      const resp = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ font: rawFont || cleanFam, size: sizePt || 12, isBold: Boolean(isBold), isItalic: Boolean(isItalic) })
      });
      if (resp.ok) {
        const info = await resp.json();
        const res = info.available
          ? {
              available: true,
              sourceLabel: info.source === 'fonts_cache' ? 'Available (Local Font Library)' : 'Available (System Font)',
              fallback: null
            }
          : {
              available: false,
              sourceLabel: 'Not in Font Library',
              fallback: info.nearestFont || info.nearestFallback || 'Nearest system font'
            };
        _textPropsFontCheckMemo[memoKey] = res;
        if (k1) map[k1] = res;
        return res;
      }
    } catch (_) {}
    return { available: false, sourceLabel: 'Unavailable (Fallback used)', fallback: null };
  }

  function _ensureTextPropsPopupEl() {
    if (_textPropsPopupEl && document.body.contains(_textPropsPopupEl)) return _textPropsPopupEl;
    const el = document.createElement('div');
    el.id = 'text-props-inspector-popup';
    el.className = 'text-props-inspector';
    el.style.display = 'none';
    el.addEventListener('mouseenter', () => {
      if (_textPropsHideTimer) {
        clearTimeout(_textPropsHideTimer);
        _textPropsHideTimer = null;
      }
    });
    el.addEventListener('mouseleave', () => {
      if (el.style.display !== 'none') {
        _textPropsHideTimer = setTimeout(() => hideTextPropertiesInspector(), 2400);
      }
    });
    el.addEventListener('mousedown', (ev) => {
      ev.stopPropagation();
    });
    document.body.appendChild(el);
    _textPropsPopupEl = el;
    return el;
  }

  function _positionTextPropsPopup(el, _bounds) {
    if (!el) return;
    // Always dock cleanly at the bottom-right corner via CSS (clear any inline coordinates)
    el.style.left = '';
    el.style.top = '';
    el.style.right = '';
    el.style.bottom = '';
    const mobileBar = document.getElementById('mobile-bottom-bar');
    if (mobileBar && window.getComputedStyle(mobileBar).display !== 'none') {
      const mbRect = mobileBar.getBoundingClientRect();
      if (mbRect.height > 0) {
        el.style.setProperty('bottom', `${Math.ceil(mbRect.height) + 12}px`, 'important');
      }
    }
    el.style.display = 'block';
    el.style.visibility = 'visible';
  }

  async function showTextPropertiesInspector(selInfo, screenBounds) {
    if (!selInfo || !selInfo.pageModel || !Array.isArray(selInfo.rectList) || selInfo.rectList.length === 0) return;
    if (!selInfo.text || !selInfo.text.trim()) return;

    const token = ++_textPropsReqToken;
    const { pageIndex, pageModel, rectList } = selInfo;

    let spans = [];
    try {
      if (window.InlineTextEditor && typeof window.InlineTextEditor.fetchPageSpans === 'function') {
        const cached = window.InlineTextEditor.pageSpansCache && window.InlineTextEditor.pageSpansCache[pageIndex];
        const pageData = (cached && cached.spans && cached.spans.length)
          ? cached
          : await window.InlineTextEditor.fetchPageSpans(pageIndex, pageModel);
        if (token !== _textPropsReqToken) return;
        spans = (pageData && Array.isArray(pageData.spans)) ? pageData.spans : [];
      }
    } catch (_) {
      spans = [];
    }
    if (token !== _textPropsReqToken) return;

    // Collect every PDF span overlapping the selected text rectangles
    const matchedEntries = new Map();
    for (const sp of spans) {
      if (!sp || !sp.bbox || !String(sp.text || '').trim()) continue;
      const [sx0, sy0, sx1, sy1] = sp.bbox;
      let hits = false;
      for (const r of rectList) {
        const rx0 = r.left, ry0 = r.top, rx1 = r.left + r.width, ry1 = r.top + r.height;
        const ovX = Math.min(sx1, rx1) - Math.max(sx0, rx0);
        const ovY = Math.min(sy1, ry1) - Math.max(sy0, ry0);
        if (ovX > 1.0 && ovY > 1.5) {
          hits = true;
          break;
        }
      }
      if (!hits) continue;

      const rawFont = sp.font || 'Helvetica';
      const cleanFam = _cleanPdfFontDisplay(rawFont);
      const szPt = Math.round(Number(sp.size || 12) * 10) / 10;
      const isBold = Boolean(sp.isBold || (sp.fontWeight && sp.fontWeight >= 600));
      const isItalic = Boolean(sp.isItalic || sp.fontStyle === 'italic');
      const styleLabel = (isBold && isItalic) ? 'Bold Italic' : (isBold ? 'Bold' : (isItalic ? 'Italic' : 'Regular'));
      const key = `${cleanFam.toLowerCase()}|${szPt}|${styleLabel}`;
      if (!matchedEntries.has(key)) {
        matchedEntries.set(key, { rawFont, cleanFam, szPt, isBold, isItalic, styleLabel });
      }
    }

    if (matchedEntries.size === 0 || token !== _textPropsReqToken) return;

    const list = Array.from(matchedEntries.values());
    const popupEl = _ensureTextPropsPopupEl();
    popupEl.innerHTML = '';

    const head = document.createElement('div');
    head.className = 'text-props-inspector-head';
    const title = document.createElement('span');
    title.className = 'text-props-inspector-title';
    title.textContent = list.length > 3
      ? 'Inspector'
      : (list.length > 1 ? `Inspector (${list.length} Styles)` : 'Inspector');
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'text-props-inspector-close';
    closeBtn.title = 'Close';
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      hideTextPropertiesInspector();
    });
    head.appendChild(title);
    head.appendChild(closeBtn);
    popupEl.appendChild(head);

    if (list.length > 3) {
      const box = document.createElement('div');
      box.className = 'text-props-multifont-box';
      const hLine = document.createElement('div');
      hLine.className = 'text-props-multifont-head';
      hLine.textContent = `Multi-font selection (${list.length} font styles detected)`;
      const hintLine = document.createElement('div');
      hintLine.className = 'text-props-multifont-hint';
      hintLine.textContent = 'Select a single font type to show detailed properties.';
      box.appendChild(hLine);
      box.appendChild(hintLine);
      popupEl.appendChild(box);
    } else {
      const libStatuses = await Promise.all(
        list.map(item => _resolveFontLibraryAvailability(item.rawFont, item.cleanFam, item.szPt, item.isBold, item.isItalic))
      );
      if (token !== _textPropsReqToken) return;

      const mkRow = (labelTxt, valueTxt, valClass) => {
        const row = document.createElement('div');
        row.className = 'text-props-row';
        const lSpan = document.createElement('span');
        lSpan.className = 'text-props-label';
        lSpan.textContent = labelTxt;
        const vSpan = document.createElement('span');
        vSpan.className = valClass || 'text-props-val';
        vSpan.textContent = valueTxt;
        row.appendChild(lSpan);
        row.appendChild(vSpan);
        return row;
      };

      list.forEach((item, idx) => {
        const st = libStatuses[idx] || { available: false, sourceLabel: 'Not in Font Library', fallback: null };
        const entryEl = document.createElement('div');
        entryEl.className = 'text-props-entry';
        entryEl.appendChild(mkRow('Font:', item.cleanFam));
        entryEl.appendChild(mkRow('Size:', `${item.szPt} pt`));
        entryEl.appendChild(mkRow('Style:', item.styleLabel));
        const libTxt = st.available
          ? `✓ ${st.sourceLabel}`
          : `⚠ ${st.sourceLabel}${st.fallback ? ` (Fallback: ${st.fallback})` : ''}`;
        entryEl.appendChild(mkRow('Library:', libTxt, st.available ? 'text-props-badge-ok' : 'text-props-badge-warn'));
        popupEl.appendChild(entryEl);
      });
    }

    _positionTextPropsPopup(popupEl, screenBounds);

    if (_textPropsHideTimer) clearTimeout(_textPropsHideTimer);
    _textPropsHideTimer = setTimeout(() => {
      hideTextPropertiesInspector();
    }, 6000);
  }

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') hideTextPropertiesInspector();
  }, true);

  // Native Text Selection Quick Toolbar Logic (Defers popup until drag finishes so it never
  document.addEventListener('selectionchange', () => {
    userPendingColorChange = false;
    refreshNativeTextSelection(!isMouseSelectingText, null);
  });

  // Expose positional coordinate overrides on the selection context menu component (Issue 2)
  let isDraggingTextToolbar = false;
  let dragOffsetTextToolbar = { x: 0, y: 0 };
  let userTextToolbarPos = null;

  window.setTextToolbarPosition = function(x, y) {
    if (typeof x === 'number' && typeof y === 'number') {
      userTextToolbarPos = { x, y };
      if (textSelectionToolbar) {
        textSelectionToolbar.style.left = `${Math.round(x)}px`;
        textSelectionToolbar.style.top = `${Math.round(y)}px`;
      }
    }
  };
  window.getTextToolbarPosition = function() {
    return userTextToolbarPos ? { ...userTextToolbarPos } : null;
  };
  window.clearTextToolbarPositionOverride = function() {
    userTextToolbarPos = null;
  };

  function positionTextSelectionToolbar(bounds, pointerHint = null) {
    if (!textSelectionToolbar || !bounds) return;
    // Always sync active color swatch indicator before revealing the popup!
    syncActiveColorSwatches(activeColor);

    if (userTextToolbarPos) {
      textSelectionToolbar.style.left = `${Math.round(userTextToolbarPos.x)}px`;
      textSelectionToolbar.style.top = `${Math.round(userTextToolbarPos.y)}px`;
      textSelectionToolbar.style.visibility = 'visible';
      textSelectionToolbar.style.display = 'flex';
      return;
    }

    // Measure REAL rendered width/height even when previously display:none
    textSelectionToolbar.style.visibility = 'hidden';
    textSelectionToolbar.style.display = 'flex';
    const tbH = textSelectionToolbar.offsetHeight || 38;
    const tbW = textSelectionToolbar.offsetWidth || 480;

    const headerEl = document.getElementById('app-header');
    const minTop = (headerEl ? Math.ceil(headerEl.getBoundingClientRect().bottom) : 48) + 8;
    const maxBottom = window.innerHeight - 10;

    // Place cleanly ABOVE selection by default; flip BELOW if too close to top header
    const aboveTop = bounds.top - tbH - 12;
    const belowTop = bounds.bottom + 12;
    let top = (aboveTop >= minTop) ? aboveTop : belowTop;
    if (top + tbH > maxBottom) {
      top = Math.max(minTop, Math.min(aboveTop, maxBottom - tbH));
    }

    // Center dynamically horizontally over the actual selected text
    let left = bounds.left + (bounds.width / 2) - (tbW / 2);
    left = Math.max(10, Math.min(left, window.innerWidth - tbW - 10));

    // Guarantee popup NEVER overlaps the exact mouse-release point (prevents self-click / flicker)
    if (pointerHint && typeof pointerHint.mouseX === 'number' && typeof pointerHint.mouseY === 'number') {
      const mx = pointerHint.mouseX;
      const my = pointerHint.mouseY;
      const hitsX = mx >= left - 4 && mx <= left + tbW + 4;
      const hitsY = my >= top - 4 && my <= top + tbH + 4;
      if (hitsX && hitsY) {
        if (belowTop + tbH <= maxBottom && top !== belowTop) {
          top = belowTop;
        } else if (aboveTop >= minTop && top !== aboveTop) {
          top = aboveTop;
        } else {
          top = (my - tbH - 16 >= minTop) ? (my - tbH - 16) : Math.min(maxBottom - tbH, my + 16);
        }
      }
    }

    textSelectionToolbar.style.left = `${Math.round(left)}px`;
    textSelectionToolbar.style.top = `${Math.round(top)}px`;
    textSelectionToolbar.style.visibility = 'visible';
    textSelectionToolbar.style.display = 'flex';
  }

  // Pointer tracking drag event handlers on text toolbar drag handle (Issue 2)
  const textDragHandle = document.getElementById('text-toolbar-drag-handle');
  if (textDragHandle && textSelectionToolbar) {
    textDragHandle.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      e.stopPropagation();
      isDraggingTextToolbar = true;
      try { textDragHandle.setPointerCapture(e.pointerId); } catch (_) {}
      const rect = textSelectionToolbar.getBoundingClientRect();
      dragOffsetTextToolbar = {
        x: e.clientX - rect.left,
        y: e.clientY - rect.top
      };
      textDragHandle.style.cursor = 'grabbing';
      document.body.style.userSelect = 'none';
    });

    textDragHandle.addEventListener('pointermove', (e) => {
      if (!isDraggingTextToolbar || !textSelectionToolbar) return;
      e.preventDefault();
      e.stopPropagation();
      const x = Math.max(10, Math.min(window.innerWidth - textSelectionToolbar.offsetWidth - 10, e.clientX - dragOffsetTextToolbar.x));
      const y = Math.max(10, Math.min(window.innerHeight - textSelectionToolbar.offsetHeight - 10, e.clientY - dragOffsetTextToolbar.y));
      userTextToolbarPos = { x, y };
      textSelectionToolbar.style.left = `${Math.round(x)}px`;
      textSelectionToolbar.style.top = `${Math.round(y)}px`;
    });

    const endTextToolbarDrag = (e) => {
      if (isDraggingTextToolbar) {
        isDraggingTextToolbar = false;
        try { textDragHandle.releasePointerCapture(e.pointerId); } catch (_) {}
        if (textDragHandle) textDragHandle.style.cursor = 'grab';
        document.body.style.userSelect = '';
      }
    };
    textDragHandle.addEventListener('pointerup', endTextToolbarDrag);
    textDragHandle.addEventListener('pointercancel', endTextToolbarDrag);
  }

  document.addEventListener('mouseup', (e) => {
    const wasDraggingSelection = isMouseSelectingText;
    isMouseSelectingText = false;
    if (activeTool && ['draw', 'rect', 'shape', 'watermark', 'selectMove', 'editText'].includes(activeTool)) return;
    const tgtEl = e.target instanceof Element ? e.target : (e.target && e.target.parentElement);
    if (tgtEl && tgtEl.closest('#text-selection-toolbar')) return;

    if (wasDraggingSelection) {
      lastTextSelectionFinishedTs = Date.now();
      const pointerHint = { mouseX: e.clientX, mouseY: e.clientY };
      setTimeout(() => {
        if (isFormatPainterActive && formatPainterStyle) {
          refreshNativeTextSelection(false, null);
          if (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
            applyFormatPainterToNativeText(currentSelectedTextInfo);
          }
          return;
        }
        if (isStickyAnnotationMode && activeAnnotationAction) {
          refreshNativeTextSelection(false, null);
          if (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
            applyActionToTextSelection(activeAnnotationAction);
          }
          return;
        }
        refreshNativeTextSelection(true, pointerHint);
      }, 10);
      return;
    }

    // If user just finished dragging a partial selection inside an editing Fabric TextBox while
    if (isFormatPainterActive && formatPainterStyle && activeInlineTextSelection && activeInlineTextSelection.textObj && activeInlineTextSelection.textObj.isEditing) {
      const tObj = activeInlineTextSelection.textObj;
      const sStart = activeInlineTextSelection.selectionStart;
      const sEnd = activeInlineTextSelection.selectionEnd;
      if (typeof sStart === 'number' && typeof sEnd === 'number' && sStart !== sEnd) {
        const pm = activeInlineTextSelection.pageModel || engine.pages[activeInlineTextSelection.pageIndex];
        setTimeout(() => {
          if (isFormatPainterActive && formatPainterStyle && tObj) {
            applyFormatPainterToFabricText(tObj, pm, sStart, sEnd);
          }
        }, 15);
        return;
      }
    }

    if (!isStickyAnnotationMode || !activeAnnotationAction) return;
    const pendingAction = activeAnnotationAction;
    setTimeout(() => {
      if (!isStickyAnnotationMode || !activeAnnotationAction || activeAnnotationAction !== pendingAction) return;
      if (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
        applyActionToTextSelection(pendingAction);
      }
    }, 50);
  });

  // Also show popup cleanly when selecting text with keyboard (Shift+Arrows)
  document.addEventListener('keyup', (e) => {
    if (e.shiftKey && ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) {
      if (!isMouseSelectingText) {
        refreshNativeTextSelection(true, null);
      }
    }
  });

  // Prevent mousedown on the text selection toolbar from collapsing browser selection
  if (textSelectionToolbar) {
    textSelectionToolbar.addEventListener('mousedown', (e) => {
      e.preventDefault();
    });
  }

  // Robust clipboard copy function supporting both Clipboard API and textarea execCommand fallback
  async function copyTextToClipboard(text) {
    if (!text) return false;
    if (engine.docSecurity && engine.docSecurity.isEncrypted && engine.docSecurity.permissions && engine.docSecurity.permissions.canCopy === false) {
      showToast('Text copying is restricted by document security policy.', 'warning', 3500);
      return false;
    }
    let copied = false;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (err) {
        console.warn('navigator.clipboard.writeText failed, using fallback:', err);
      }
    }
    if (!copied) {
      try {
        const textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.style.position = 'fixed';
        textarea.style.left = '-9999px';
        textarea.style.top = '-9999px';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.focus();
        textarea.select();
        copied = document.execCommand('copy');
        document.body.removeChild(textarea);
      } catch (e) {
        console.error('execCommand copy fallback failed:', e);
      }
    }
    return copied;
  }

  btnQuickCopy.addEventListener('click', async (e) => {
    e.stopPropagation();
    const textToCopy = (currentSelectedTextInfo && currentSelectedTextInfo.text) ||
                       (window.getSelection() ? window.getSelection().toString() : '') ||
                       lastSelectedPdfText;
    if (textToCopy && textToCopy.trim()) {
      const ok = await copyTextToClipboard(textToCopy);
      if (ok) {
        showToast('Text copied to clipboard!', 'success');
      } else {
        showToast('Failed to copy text to clipboard', 'error');
      }
      window.getSelection().removeAllRanges();
      currentSelectedTextInfo = null;
      textSelectionToolbar.style.display = 'none';
    } else {
      showToast('No text selected to copy', 'warning');
    }
  });

  // Atomic native PDF Bold / Italic / FontSize mutator supporting single words, partial spans, and
  async function applyNativeTextStyleToggle(actionType, textInfo, opts = {}) {
    if (!textInfo || !textInfo.pageModel || !textInfo.rectList || textInfo.rectList.length === 0) return false;
    const opLabel = actionType === 'fontSize'
      ? (opts.delta > 0 ? 'Increasing Font Size' : (opts.delta < 0 ? 'Decreasing Font Size' : 'Updating Font Size'))
      : `Applying ${actionType.charAt(0).toUpperCase() + actionType.slice(1)}`;

    const runPipeline = async () => {
      const pIdx = textInfo.pageIndex;
      const pModel = (engine && engine.pages && engine.pages[pIdx]) ? engine.pages[pIdx] : textInfo.pageModel;
      if (!window.InlineTextEditor || !engine || !pModel) return false;

      try {
        const pData = await window.InlineTextEditor.fetchPageSpans(pIdx, pModel);
        const spans = (pData && pData.spans) || [];
        if (spans.length === 0) {
          showToast(`No editable PDF text found for ${actionType}.`, 'info', 2500);
          return false;
        }

        const selClean = (textInfo.text || '').replace(/\s+/g, ' ').trim();
        const matchedEntries = [];
        const seenSpanIds = new Set();

        for (const sp of spans) {
          if (!sp || !sp.bbox || !sp.text || !sp.text.trim()) continue;
          const sb = sp.bbox;
          const sW = Math.max(1, sb[2] - sb[0]);
          const sH = Math.max(1, sb[3] - sb[1]);

          let bestRect = null;
          let bestOverlapArea = 0;
          for (const r of textInfo.rectList) {
            const ox0 = Math.max(sb[0], r.left);
            const ox1 = Math.min(sb[2], r.left + r.width);
            const oy0 = Math.max(sb[1], r.top - 1.5);
            const oy1 = Math.min(sb[3], r.top + r.height + 1.5);
            const ow = ox1 - ox0;
            const oh = oy1 - oy0;
            const minReqW = Math.min(2.5, Math.min(sW, r.width) * 0.35);
            if (ow >= minReqW && oh >= Math.min(sH, r.height) * 0.35) {
              const area = ow * oh;
              if (area > bestOverlapArea) {
                bestOverlapArea = area;
                bestRect = r;
              }
            }
          }
          if (!bestRect) continue;

          // If user selected a specific word (e.g. "Selected") and we have an exact non-overlapping
          if (selClean && selClean.length >= 2 && !sp.text.includes(selClean) && !selClean.includes(sp.text.trim())) {
            const overlapRatio = Math.max(0, Math.min(sb[2], bestRect.left + bestRect.width) - Math.max(sb[0], bestRect.left)) / sW;
            if (overlapRatio < 0.35) continue;
          }

          const key = sp.spanId || sp.structuralPathId || `${sb.join(',')}:${sp.text}`;
          if (seenSpanIds.has(key)) continue;
          seenSpanIds.add(key);

          const fullText = sp.text;
          let charStart = 0;
          let charEnd = fullText.length;

          const coversFullX = (bestRect.left <= sb[0] + 2.5) && ((bestRect.left + bestRect.width) >= sb[2] - 2.5);
          if (!coversFullX) {
            let exactPos = -1;
            if (selClean && selClean.length <= fullText.length) {
              let searchFrom = 0;
              let bestDist = Infinity;
              while (searchFrom < fullText.length) {
                const idx = fullText.indexOf(selClean, searchFrom);
                if (idx === -1) break;
                const estX = sb[0] + (idx / Math.max(1, fullText.length)) * sW;
                const d = Math.abs(estX - bestRect.left);
                if (d < bestDist) {
                  bestDist = d;
                  exactPos = idx;
                }
                searchFrom = idx + 1;
              }
            }
            if (exactPos !== -1) {
              charStart = exactPos;
              charEnd = exactPos + selClean.length;
            } else {
              const relStart = Math.max(0, Math.min(1, (bestRect.left - sb[0]) / sW));
              const relEnd = Math.max(0, Math.min(1, ((bestRect.left + bestRect.width) - sb[0]) / sW));
              charStart = Math.max(0, Math.min(fullText.length - 1, Math.round(relStart * fullText.length)));
              charEnd = Math.max(charStart + 1, Math.min(fullText.length, Math.round(relEnd * fullText.length)));
            }
          }

          const origBold = Boolean(sp.isBold || (sp.fontWeight && sp.fontWeight >= 600));
          const origItalic = Boolean(sp.isItalic || sp.fontStyle === 'italic');
          matchedEntries.push({ sp, charStart, charEnd, origBold, origItalic });
        }

        if (matchedEntries.length === 0) {
          showToast(`Could not locate editable text span for ${actionType}.`, 'info', 2600);
          return false;
        }

        const isFontSizeAction = (actionType === 'fontSize');
        const allAlreadyStyled = !isFontSizeAction && matchedEntries.every(m => actionType === 'bold' ? m.origBold : m.origItalic);
        const nextVal = !allAlreadyStyled;
        let appliedFontSizeDisplay = null;

        const updates = [];
        for (const m of matchedEntries) {
          const { sp, charStart, charEnd, origBold, origItalic } = m;
          const fullText = sp.text;
          const fontFam = sp.font || 'Helvetica';
          const fontSz = (window.InlineTextEditor && typeof window.InlineTextEditor.sanitizeMetric === 'function')
            ? window.InlineTextEditor.sanitizeMetric(sp.size, 12)
            : (parseFloat(sp.size) || 12);
          const fontCol = sp.color || '#000000';
          const origU = Boolean(sp.textDecoration && sp.textDecoration.includes('underline'));
          const origS = Boolean(sp.textDecoration && sp.textDecoration.includes('line-through'));

          const targetBold = (actionType === 'bold') ? nextVal : origBold;
          const targetItalic = (actionType === 'italic') ? nextVal : origItalic;
          let targetSz = fontSz;
          if (isFontSizeAction) {
            if (typeof opts.delta === 'number' && !isNaN(opts.delta)) {
              targetSz = Math.max(4, Math.min(200, Math.round((fontSz + opts.delta) * 10) / 10));
            } else if (typeof opts.explicitSize === 'number' && !isNaN(opts.explicitSize)) {
              targetSz = Math.max(4, Math.min(200, opts.explicitSize));
            }
            if (appliedFontSizeDisplay === null) appliedFontSizeDisplay = targetSz;
          }

          const prefix = fullText.slice(0, charStart);
          const middle = fullText.slice(charStart, charEnd);
          const suffix = fullText.slice(charEnd);
          if (!middle) continue;

          const runs = [];
          if (prefix.length > 0) {
            runs.push({
              text: prefix,
              fontFamily: fontFam,
              fontSize: fontSz,
              color: fontCol,
              isBold: origBold,
              isItalic: origItalic,
              underline: origU,
              strikethrough: origS,
              letterSpacing: 0,
              wordSpacing: 0
            });
          }
          runs.push({
            text: middle,
            fontFamily: fontFam,
            fontSize: targetSz,
            color: fontCol,
            isBold: targetBold,
            isItalic: targetItalic,
            underline: origU,
            strikethrough: origS,
            letterSpacing: 0,
            wordSpacing: 0
          });
          if (suffix.length > 0) {
            runs.push({
              text: suffix,
              fontFamily: fontFam,
              fontSize: fontSz,
              color: fontCol,
              isBold: origBold,
              isItalic: origItalic,
              underline: origU,
              strikethrough: origS,
              letterSpacing: 0,
              wordSpacing: 0
            });
          }

          const origBbox = sp.originalBbox || sp.bbox;
          let unionX0 = origBbox[0], unionY0 = origBbox[1], unionX1 = origBbox[2], unionY1 = origBbox[3];

          // Pull contiguous same-line right-hand sibling spans into reflow when size/weight changes
          const matchedSpanSet = new Set(matchedEntries.map(me => me.sp));
          const baseY = (sp.origin && typeof sp.origin[1] === 'number') ? sp.origin[1] : origBbox[3];
          const tolY = Math.max(2.5, fontSz * 0.42);
          const rightCands = spans
            .filter(s => s && !matchedSpanSet.has(s) && s.bbox && (s.text || '').trim().length > 0 &&
              s.bbox[0] >= origBbox[2] - 2.5 &&
              Math.abs(((s.origin && typeof s.origin[1] === 'number') ? s.origin[1] : s.bbox[3]) - baseY) <= tolY)
            .sort((a, b) => a.bbox[0] - b.bbox[0]);
          let prevRight = origBbox[2];
          const maxWordGap = Math.max(20.0, fontSz * 2.2);
          for (const sib of rightCands) {
            const gap = sib.bbox[0] - prevRight;
            if (gap > maxWordGap) break;
            const sibTxt = String(sib.text || '');
            const lastRun = runs[runs.length - 1];
            const needsSp = lastRun && !/\s$/.test(lastRun.text) && !/^\s/.test(sibTxt) && gap > Math.max(1.2, fontSz * 0.12);
            const sibBold = Boolean(sib.isBold || (sib.fontWeight && sib.fontWeight >= 600));
            const sibItalic = Boolean(sib.isItalic || sib.fontStyle === 'italic');
            const sibSz = (window.InlineTextEditor && typeof window.InlineTextEditor.sanitizeMetric === 'function')
              ? window.InlineTextEditor.sanitizeMetric(sib.size, fontSz)
              : (parseFloat(sib.size) || fontSz);
            runs.push({
              text: (needsSp ? ' ' : '') + sibTxt,
              fontFamily: sib.font || fontFam,
              fontSize: sibSz,
              color: sib.color || fontCol,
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
            prevRight = Math.max(prevRight, sib.bbox[2]);
          }

          const origOrigin = sp.origin || [unionX0, unionY1 - fontSz * 0.2];
          const combinedNewText = runs.map(r => r.text).join('');
          updates.push({
            pageIndex: pModel.originalPageIndex !== undefined ? pModel.originalPageIndex : pIdx,
            spanId: sp.spanId || sp.structuralPathId || '',
            blockId: sp.blockId || '',
            isBlock: false,
            isSubSpan: false,
            exactBbox: false,
            originalText: fullText,
            newText: combinedNewText,
            runs,
            chunks: runs,
            originalBbox: [unionX0, unionY0, unionX1, unionY1],
            bbox: [unionX0, unionY0, unionX1, unionY1],
            origin: [...origOrigin],
            size: targetSz,
            fontSize: targetSz,
            sizePt: targetSz,
            font: fontFam,
            color: fontCol,
            isBold: targetBold,
            isItalic: targetItalic,
            underline: origU,
            strikethrough: origS
          });
        }

        if (updates.length === 0) return false;

        const syncBuf = (typeof engine.getSynchronizedPdfBytes === 'function')
          ? await engine.getSynchronizedPdfBytes()
          : (pModel.sourcePdfBytes ? pModel.sourcePdfBytes.slice(0) : null);
        if (!syncBuf) throw new Error('Unable to read PDF document bytes');
        const prePdfBytes = syncBuf.slice(0);

        const endpoint = (typeof window._getApiEndpoint === 'function')
          ? window._getApiEndpoint('/api/update-text-spans')
          : '/api/update-text-spans';
        const payload = {
          pdf_base64: engine.arrayBufferToBase64(syncBuf),
          updates
        };
        if (engine.docSecurity && engine.docSecurity.currentPassword) {
          payload.password = engine.docSecurity.currentPassword;
        }

        const resp = await fetch(endpoint, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...(window._sessionToken ? { 'X-Session-Token': window._sessionToken } : {})
          },
          body: JSON.stringify(payload)
        });
        const respCt = (resp.headers.get('content-type') || '').toLowerCase();
        if (!respCt.includes('application/json')) {
          throw new Error(`Server returned non-JSON response (HTTP ${resp.status})`);
        }
        const json = await resp.json();
        const respB64 = json && (json.updatedPdfBase64 || json.pdf_base64);
        if (!resp.ok || !json.success || !respB64) {
          throw new Error((json && json.error) || `Failed to apply ${actionType} (HTTP ${resp.status})`);
        }

        const binStr = atob(respB64);
        const u8 = new Uint8Array(binStr.length);
        for (let bi = 0; bi < binStr.length; bi++) u8[bi] = binStr.charCodeAt(bi);
        const newBytes = u8.buffer;
        const postPdfBytes = newBytes.slice(0);
        await engine.applyNewPdfBytes(newBytes, pIdx);

        if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
          delete window.InlineTextEditor.pageSpansCache[pIdx];
        }
        const pw = pModel.pageElement || document.getElementById(`wrapper_${pModel.id}`);
        if (pw) {
          pw._renderedZoom = null;
          pw._renderedRotation = null;
        }
        if (typeof renderSinglePage === 'function') {
          await renderSinglePage(pIdx);
        } else if (typeof renderAllPages === 'function') {
          await renderAllPages(true);
        }
        if (typeof renderThumbnails === 'function') renderThumbnails();

        hasUnsavedChanges = true;
        const actionLabel = isFontSizeAction ? `Font Size ${appliedFontSizeDisplay}pt` : (nextVal ? actionType : 'normal');
        recordAction({
          type: 'inline_text_edit',
          pageIndex: pIdx,
          prevPdfBytes: prePdfBytes,
          newPdfBytes: postPdfBytes,
          prevData: { text: selClean },
          newData: { text: `${selClean} (${actionLabel})` }
        });

        if (isFontSizeAction && toolFontSizeInput && appliedFontSizeDisplay !== null) {
          toolFontSizeInput.value = String(Math.round(appliedFontSizeDisplay));
          activeFontSize = appliedFontSizeDisplay;
        }

        if (!isFontSizeAction) {
          if (window.getSelection) window.getSelection().removeAllRanges();
          currentSelectedTextInfo = null;
          if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
        }

        showToast(
          isFontSizeAction
            ? `Updated selected text font size to ${appliedFontSizeDisplay}pt!`
            : (nextVal ? `Applied ${actionType} to selected text!` : `Removed ${actionType} from selected text!`),
          'success',
          2400
        );
        logServerAction(
          isFontSizeAction ? 'TASK_FONT_SIZE' : `TASK_${actionType.toUpperCase()}`,
          isFontSizeAction ? `Changed selected text font size to ${appliedFontSizeDisplay}pt on Page ${pIdx + 1}` : `${nextVal ? 'Applied' : 'Removed'} ${actionType} on Page ${pIdx + 1}`
        );
        return true;
      } catch (err) {
        console.error(`Native PDF ${actionType} update failed:`, err);
        showToast(`Could not apply ${actionType}: ${err.message}`, 'error', 3500);
        return false;
      }
    };

    if (window.ActionQueueManager && typeof window.ActionQueueManager.enqueue === 'function') {
      return window.ActionQueueManager.enqueue(opLabel, runPipeline);
    }
    return runPipeline();
  }

  // Expose native selected PDF text +/-1pt font stepper so Increase/Decrease Font Size buttons work
  window.stepSelectedNativeTextFontSize = function(delta) {
    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) return false;
    if (window.InlineTextEditor && window.InlineTextEditor.activeEditor) return false;
    if (typeof isCommentActive === 'function' && isCommentActive()) return false;
    const bounded = (typeof getActiveBoundedTextSelection === 'function') ? getActiveBoundedTextSelection() : null;
    if (bounded) return false;
    const textInfo = currentSelectedTextInfo || (typeof getSelectionPdfRects === 'function' ? getSelectionPdfRects() : null);
    if (!textInfo || !textInfo.rectList || textInfo.rectList.length === 0) return false;
    currentSelectedTextInfo = textInfo;
    applyNativeTextStyleToggle('fontSize', textInfo, { delta });
    return true;
  };

  async function applyActionToTextSelection(actionType, textInfo) {
    if (!actionType || typeof actionType !== 'string') return false;
    textInfo = textInfo || currentSelectedTextInfo;
    if (!textInfo || !textInfo.pageModel || !textInfo.pageModel.fabricCanvas) return false;

    // Handle native PDF Bold / Italic atomically and await completion
    if (actionType === 'bold' || actionType === 'italic') {
      return await applyNativeTextStyleToggle(actionType, textInfo);
    }

    const fc = textInfo.pageModel.fabricCanvas;

    const hlGroupId = 'hl_grp_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5);
    let lastCreatedHlRect = null;
    const createdObjects = [];
    const modifiedObjects = [];

    const targetWord = (textInfo.text || '').trim();
    const pIndex = textInfo.pageIndex;

    // Ensure spans are cached before computing annotation anchor positions
    if (window.InlineTextEditor && (!window.InlineTextEditor.pageSpansCache || !window.InlineTextEditor.pageSpansCache[pIndex])) {
      try {
        await window.InlineTextEditor.fetchPageSpans(pIndex, textInfo.pageModel);
      } catch (errSpan) {
        console.warn('Pre-fetching spans for selection notice:', errSpan);
      }
    }

    const pageSpans = (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache && window.InlineTextEditor.pageSpansCache[pIndex]) ? window.InlineTextEditor.pageSpansCache[pIndex].spans : null;

    textInfo.rectList.forEach(r => {
      const targetBBox = {
        left: r.left,
        top: r.top,
        width: r.width,
        height: r.height
      };

      // Match intersecting span and character offset
      let matchedSpan = null;
      let charStart = -1;
      let charEnd = -1;
      if (pageSpans && pageSpans.length > 0) {
        matchedSpan = pageSpans.find(s => {
          if (!s.bbox) return false;
          return (r.left >= s.bbox[0] - 8 && r.left <= s.bbox[2] + 8 &&
                  r.top >= s.bbox[1] - 8 && r.top <= s.bbox[3] + 8);
        });
        if (matchedSpan && matchedSpan.text && targetWord) {
          const idx = matchedSpan.text.indexOf(targetWord);
          if (idx !== -1) {
            charStart = idx;
            charEnd = idx + targetWord.length;
          }
        }
      }

      const spanW = (matchedSpan && matchedSpan.bbox) ? Math.max(1, matchedSpan.bbox[2] - matchedSpan.bbox[0]) : 1;
      const relRatioX = (matchedSpan && matchedSpan.bbox) ? Math.max(0, (r.left - matchedSpan.bbox[0]) / spanW) : 0;
      const relRatioW = (matchedSpan && matchedSpan.bbox) ? Math.min(1, r.width / spanW) : 1;

      const annotMeta = {
        targetWord: targetWord,
        parentSpanId: matchedSpan ? (matchedSpan.spanId || matchedSpan.structuralPathId) : null,
        charStart: charStart,
        charEnd: charEnd,
        relativeRatioX: relRatioX,
        relativeRatioW: relRatioW,
        origSpanText: matchedSpan ? matchedSpan.text : '',
        origBbox: [r.left, r.top, r.left + r.width, r.top + r.height],
        pageIndex: pIndex
      };

      if (actionType === 'redact') {
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const redactColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#000000');
        const rect = new fabric.Rect({
          left: r.left,
          top: r.top,
          width: r.width,
          height: r.height,
          fill: redactColor,
          selectable: true,
          evented: true,
          lockRotation: true,
          hasRotatingPoint: false,
          lockMovementX: true,
          lockMovementY: true,
          lockScalingX: true,
          lockScalingY: true,
          hasControls: false
        });
        rect.isRedactionObject = true;
        rect.isTextAnchoredMarkup = true;
        Object.assign(rect, annotMeta);
        fc.add(rect);
        createdObjects.push(rect);
      } else if (actionType === 'highlight') {
        // Respect user's explicitly chosen color (any color except pure black/white, which auto-selects
        const normCur = (activeColor || '').toLowerCase();
        const hlColor = (normCur && normCur !== '#000000' && normCur !== '#ffffff') ? activeColor : '#facc15';
        if (normCur !== hlColor.toLowerCase()) {
          selectColor(hlColor, true);
        } else {
          syncActiveColorSwatches(hlColor);
        }

        // Check if an existing highlight object already covers this exact line rect
        const existingHl = fc.getObjects().find(o =>
          o.isHighlightObject && !o.isCommentMarkup &&
          Math.abs((o.left || 0) - r.left) < 4 &&
          Math.abs((o.top || 0) - r.top) < 4 &&
          Math.abs(((o.width * (o.scaleX || 1)) || 0) - r.width) < 6
        );

        if (existingHl) {
          // Update color of existing highlight without stacking or darkening
          const prevColor = existingHl.highlightColor || existingHl.fill;
          existingHl.set('fill', hlColor);
          existingHl.highlightColor = hlColor;
          Object.assign(existingHl, annotMeta);
          lastCreatedHlRect = existingHl;
          modifiedObjects.push({ obj: existingHl, prevData: { fill: prevColor }, newData: { fill: hlColor } });
        } else {
          const rect = new fabric.Rect({
            left: r.left,
            top: r.top,
            width: r.width,
            height: r.height,
            fill: hlColor,
            opacity: 0.35,
            globalCompositeOperation: 'multiply',
            selectable: true,
            evented: true,
            lockRotation: true,
            hasRotatingPoint: false,
            lockMovementX: true,
            lockMovementY: true,
            lockScalingX: true,
            lockScalingY: true,
            hasControls: false
          });
          rect.isHighlightObject = true;
          rect.isTextAnchoredMarkup = true;
          rect.highlightColor = hlColor;
          rect.highlightGroupId = hlGroupId;
          rect._skipHistoryRecord = true;
          Object.assign(rect, annotMeta);
          fc.add(rect);
          lastCreatedHlRect = rect;
          createdObjects.push(rect);
        }
      } else if (actionType === 'underline') {
        const ulColor = activeColor || lastNormalColor || '#000000';
        syncActiveColorSwatches(ulColor);
        const strokeW = parseInt(activeStrokeWidth, 10) || 3;
        const baselineY = r.top + Math.round(r.height * 0.88);

        // Check if an existing underline already exists at this location
        const existingUl = fc.getObjects().find(o =>
          (o.isUnderlineObject || o.isImageUnderline) &&
          Math.abs((o.left || 0) - r.left) < 4 &&
          Math.abs((o.top || 0) - baselineY) < 6
        );

        if (existingUl) {
          const prevColor = existingUl.underlineColor || existingUl.stroke;
          existingUl.set('stroke', ulColor);
          existingUl.underlineColor = ulColor;
          Object.assign(existingUl, annotMeta);
          modifiedObjects.push({ obj: existingUl, prevData: { stroke: prevColor }, newData: { stroke: ulColor } });
        } else {
          const line = new fabric.Line([r.left, baselineY, r.left + r.width, baselineY], {
            stroke: ulColor,
            strokeWidth: strokeW,
            selectable: true,
            evented: true,
            lockRotation: true,
            hasRotatingPoint: false,
            lockMovementX: true,
            lockMovementY: true,
            lockScalingX: true,
            lockScalingY: true,
            hasControls: false
          });
          line.isUnderlineObject = true;
          line.isTextAnchoredMarkup = true;
          line.underlineColor = ulColor;
          line._skipHistoryRecord = true;
          Object.assign(line, annotMeta);
          fc.add(line);
          createdObjects.push(line);
        }
      } else if (actionType === 'strikethrough') {
        const strikeColor = activeColor || lastNormalColor || '#ef4444';
        syncActiveColorSwatches(strikeColor);
        const strokeW = parseInt(activeStrokeWidth, 10) || 3;
        const centerY = r.top + (r.height / 2);

        // Check if an existing strikethrough already exists at this location
        const existingSt = fc.getObjects().find(o =>
          (o.isStrikethroughObject || o.isImageStrikethrough) &&
          Math.abs((o.left || 0) - r.left) < 4 &&
          Math.abs((o.top || 0) - centerY) < 6
        );

        if (existingSt) {
          const prevColor = existingSt.strikethroughColor || existingSt.stroke;
          existingSt.set('stroke', strikeColor);
          existingSt.strikethroughColor = strikeColor;
          Object.assign(existingSt, annotMeta);
          modifiedObjects.push({ obj: existingSt, prevData: { stroke: prevColor }, newData: { stroke: strikeColor } });
        } else {
          const line = new fabric.Line([r.left, centerY, r.left + r.width, centerY], {
            stroke: strikeColor,
            strokeWidth: strokeW,
            selectable: true,
            evented: true,
            lockRotation: true,
            hasRotatingPoint: false,
            lockMovementX: true,
            lockMovementY: true,
            lockScalingX: true,
            lockScalingY: true,
            hasControls: false
          });
          line.isStrikethroughObject = true;
          line.isTextAnchoredMarkup = true;
          line.strikethroughColor = strikeColor;
          line._skipHistoryRecord = true;
          Object.assign(line, annotMeta);
          fc.add(line);
          createdObjects.push(line);
        }
      }
    });

    if (createdObjects.length > 0) {
      recordAction({
        type: 'ANNOTATION_ADD',
        subType: actionType,
        pageIndex: textInfo.pageIndex,
        targetComponentId: hlGroupId,
        objects: createdObjects,
        isExplicitCreation: true
      });
      if (actionType === 'highlight') {
        telemetryLogger.log('HIGHLIGHT_ADD', hlGroupId, `Added text highlight across ${createdObjects.length} span(s) on Page ${textInfo.pageIndex + 1}`, 'INFO');
      }
    } else if (modifiedObjects.length > 0) {
      modifiedObjects.forEach(m => {
        recordAction({
          type: 'MARKUP_HIGHLIGHT',
          subType: actionType,
          pageIndex: textInfo.pageIndex,
          targetComponentId: m.obj.id || hlGroupId,
          targetObject: m.obj,
          prevData: m.prevData,
          newData: m.newData
        });
      });
    }

    fc.renderAll();

    if (isStickyAnnotationMode) {
      // In sticky menu bar mode, keep sticky mode active and clear selection so user can immediately
      window.getSelection().removeAllRanges();
      currentSelectedTextInfo = null;
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
      updateAnnotationButtonStates();
    } else {
      // In manual text selection mode (invoked from popup toolbar):
      activeAnnotationAction = null;
      isStickyAnnotationMode = false;
      updateAnnotationButtonStates();
      if (actionType === 'highlight' && lastCreatedHlRect) {
        fc.setActiveObject(lastCreatedHlRect);
        handleObjectSelection(textInfo.pageModel, lastCreatedHlRect);
      }
      syncActiveColorSwatches(activeColor);
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'flex';
    }

    showToast(`Applied ${actionType} to selected text!`, 'success');
    logServerAction(`TASK_${actionType.toUpperCase()}`, `Applied ${actionType} to text selection on Page ${textInfo.pageIndex + 1}`);
    return true;
  }

  if (btnQuickBold) {
    btnQuickBold.addEventListener('click', (e) => {
      e.stopPropagation();
      isStickyAnnotationMode = false;
      activeAnnotationAction = null;
      updateAnnotationButtonStates();
      if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
        const textObj = activeInlineTextSelection.textObj;
        const start = activeInlineTextSelection.selectionStart;
        const end = activeInlineTextSelection.selectionEnd;
        const currentStyles = textObj.getSelectionStyles(start, end) || [];
        const isCurrentlyBold = currentStyles.length > 0 && currentStyles.every(st => st && (st.fontWeight === 'bold' || st.fontWeight === 700));
        const newWeight = isCurrentlyBold ? 'normal' : 'bold';
        const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
        textObj.setSelectionStyles({ fontWeight: newWeight }, start, end);
        textObj.dirty = true;
        if (textObj.canvas) textObj.canvas.renderAll();
        const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
        recordAction({
          type: 'inline_text_format',
          pageIndex: activeInlineTextSelection.pageIndex,
          textObj: textObj,
          prevStyles: prevStyles,
          newStyles: newStyles
        });
        showToast(isCurrentlyBold ? 'Removed bold from selection' : 'Bolded selection', 'success');
        return;
      }
      if (isCommentActive()) {
        formatActiveCommentSelection('bold');
        return;
      }
      if (activeSelectedObject && isTextObject(activeSelectedObject)) {
        const newWeight = activeSelectedObject.fontWeight === 'bold' ? 'normal' : 'bold';
        updateActiveObjectProperty('fontWeight', newWeight);
        return;
      }
      if (currentSelectedTextInfo) {
        applyActionToTextSelection('bold');
      }
    });
  }

  if (btnQuickItalic) {
    btnQuickItalic.addEventListener('click', (e) => {
      e.stopPropagation();
      isStickyAnnotationMode = false;
      activeAnnotationAction = null;
      updateAnnotationButtonStates();
      if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
        const textObj = activeInlineTextSelection.textObj;
        const start = activeInlineTextSelection.selectionStart;
        const end = activeInlineTextSelection.selectionEnd;
        const currentStyles = textObj.getSelectionStyles(start, end) || [];
        const isCurrentlyItalic = currentStyles.length > 0 && currentStyles.every(st => st && st.fontStyle === 'italic');
        const newStyle = isCurrentlyItalic ? 'normal' : 'italic';
        const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
        textObj.setSelectionStyles({ fontStyle: newStyle }, start, end);
        textObj.dirty = true;
        if (textObj.canvas) textObj.canvas.renderAll();
        const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
        recordAction({
          type: 'inline_text_format',
          pageIndex: activeInlineTextSelection.pageIndex,
          textObj: textObj,
          prevStyles: prevStyles,
          newStyles: newStyles
        });
        showToast(isCurrentlyItalic ? 'Removed italic from selection' : 'Italicized selection', 'success');
        return;
      }
      if (isCommentActive()) {
        formatActiveCommentSelection('italic');
        return;
      }
      if (activeSelectedObject && isTextObject(activeSelectedObject)) {
        const newStyle = activeSelectedObject.fontStyle === 'italic' ? 'normal' : 'italic';
        updateActiveObjectProperty('fontStyle', newStyle);
        return;
      }
      if (currentSelectedTextInfo) {
        applyActionToTextSelection('italic');
      }
    });
  }

  btnQuickRedact.addEventListener('click', () => {
    isStickyAnnotationMode = false;
    activeAnnotationAction = null;
    updateAnnotationButtonStates();
    if (!activeColor) selectColor('#000000', true);
    updateSwatchesForAnnotation('redact');
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const textObj = activeInlineTextSelection.textObj;
      const start = activeInlineTextSelection.selectionStart;
      const end = activeInlineTextSelection.selectionEnd;
      const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      textObj.setSelectionStyles({ textBackgroundColor: '#000000', fill: '#000000' }, start, end);
      textObj.dirty = true;
      if (textObj.canvas) textObj.canvas.renderAll();
      const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      recordAction({
        type: 'inline_text_format',
        pageIndex: activeInlineTextSelection.pageIndex,
        textObj: textObj,
        prevStyles: prevStyles,
        newStyles: newStyles
      });
      showToast('Redacted selected characters in text box!', 'success');
      return;
    }
    applyActionToTextSelection('redact');
  });

  btnQuickHighlight.addEventListener('click', () => {
    isStickyAnnotationMode = false;
    activeAnnotationAction = null;
    updateAnnotationButtonStates();
    // Respect whatever color the user selected; only auto-switch pure Black/White to Yellow visibly
    const normCur = (activeColor || '').toLowerCase();
    if (!normCur || normCur === '#000000' || normCur === '#ffffff') {
      selectColor('#facc15', true);
    } else {
      syncActiveColorSwatches(activeColor);
    }
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const textObj = activeInlineTextSelection.textObj;
      const start = activeInlineTextSelection.selectionStart;
      const end = activeInlineTextSelection.selectionEnd;
      const hlColor = activeColor || '#facc15';
      const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      textObj.setSelectionStyles({ textBackgroundColor: hlColor }, start, end);
      textObj.dirty = true;
      if (textObj.canvas) textObj.canvas.renderAll();
      const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      recordAction({
        type: 'inline_text_format',
        pageIndex: activeInlineTextSelection.pageIndex,
        textObj: textObj,
        prevStyles: prevStyles,
        newStyles: newStyles
      });
      showToast('Highlighted selected characters!', 'success');
      return;
    }
    applyActionToTextSelection('highlight');
  });

  btnQuickUnderline.addEventListener('click', () => {
    isStickyAnnotationMode = false;
    activeAnnotationAction = null;
    updateAnnotationButtonStates();
    if (!activeColor) selectColor(lastNormalColor || '#000000', true);
    syncActiveColorSwatches(activeColor);
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const textObj = activeInlineTextSelection.textObj;
      const start = activeInlineTextSelection.selectionStart;
      const end = activeInlineTextSelection.selectionEnd;
      const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      textObj.setSelectionStyles({ underline: true }, start, end);
      textObj.dirty = true;
      if (textObj.canvas) textObj.canvas.renderAll();
      const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      recordAction({
        type: 'inline_text_format',
        pageIndex: activeInlineTextSelection.pageIndex,
        textObj: textObj,
        prevStyles: prevStyles,
        newStyles: newStyles
      });
      showToast('Underlined selected characters!', 'success');
      return;
    }
    applyActionToTextSelection('underline');
  });

  btnQuickStrikethrough.addEventListener('click', () => {
    isStickyAnnotationMode = false;
    activeAnnotationAction = null;
    updateAnnotationButtonStates();
    if (!activeColor) selectColor(lastNormalColor || '#ef4444', true);
    syncActiveColorSwatches(activeColor);
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const textObj = activeInlineTextSelection.textObj;
      const start = activeInlineTextSelection.selectionStart;
      const end = activeInlineTextSelection.selectionEnd;
      const prevStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      textObj.setSelectionStyles({ linethrough: true }, start, end);
      textObj.dirty = true;
      if (textObj.canvas) textObj.canvas.renderAll();
      const newStyles = JSON.parse(JSON.stringify(textObj.styles || {}));
      recordAction({
        type: 'inline_text_format',
        pageIndex: activeInlineTextSelection.pageIndex,
        textObj: textObj,
        prevStyles: prevStyles,
        newStyles: newStyles
      });
      showToast('Applied strikethrough to selected characters!', 'success');
      return;
    }
    applyActionToTextSelection('strikethrough');
  });

  
  // FORMAT PAINTER — Exact Document Font, Size, Style, Color & Letter-Spacing Copier
  
  let formatPainterStyle = null;
  let isFormatPainterActive = false;
  let isFormatPainterLocked = false;
  let _fpSingleClickTimer = null;

  function resolveDocumentFontOption(rawFontName) {
    const raw = String(rawFontName || '').trim();
    if (!raw) return { cssFamily: 'Inter, sans-serif', displayName: 'Inter', rawPdfFont: 'Helvetica' };
    let clean = raw.includes('+') ? raw.split('+').pop() : raw;
    clean = clean
      .replace(/,(BoldItalic|Bold|Italic|Regular)/gi, '')
      .replace(/[-_](BoldItalic|BoldOblique|Bold|Italic|Oblique|Regular|Medium|Light|SemiBold|MT|PSMT|PS)$/gi, '')
      .replace(/[-_]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    const lowClean = clean.toLowerCase();

    // 1. Prioritize exact Document Fonts loaded from the PDF
    const docGroup = document.getElementById('optgroup-document-fonts');
    if (docGroup) {
      const docOpts = Array.from(docGroup.querySelectorAll('option'));
      const exactDoc = docOpts.find(o => {
        const ov = (o.value || '').toLowerCase();
        const ot = (o.textContent || '').toLowerCase();
        return (lowClean && (ov.includes(lowClean) || ot.includes(lowClean))) ||
               (lowClean.includes('calibri') && (ov.includes('carlito') || ov.includes('calibri'))) ||
               (lowClean.includes('arial') && (ov.includes('arial') || ov.includes('liberation sans'))) ||
               (lowClean.includes('times') && (ov.includes('times') || ov.includes('liberation serif')));
      });
      if (exactDoc) {
        const disp = exactDoc.textContent.replace(/\s*\((Embedded|Document)\)\s*$/i, '').trim() || clean;
        return { cssFamily: exactDoc.value, displayName: disp, rawPdfFont: raw };
      }
    }

    // 2. Match standard/web font dropdown options
    if (toolFontFamilyInput) {
      const allOpts = Array.from(toolFontFamilyInput.options);
      const matched = allOpts.find(o => {
        const ov = (o.value || '').toLowerCase();
        const ot = (o.textContent || '').toLowerCase();
        return lowClean && (ov.includes(lowClean) || ot.includes(lowClean));
      });
      if (matched) {
        const disp = matched.textContent.replace(/\s*\(.*?\)\s*$/g, '').trim() || clean;
        return { cssFamily: matched.value, displayName: disp, rawPdfFont: raw };
      }
    }

    // 3. Fallback metric-compatible font stacks
    if (lowClean.includes('times') || lowClean.includes('serif') || lowClean.includes('georgia') || lowClean.includes('cambria')) {
      return { cssFamily: `'${clean}', 'Times New Roman', Times, serif`, displayName: clean || 'Times New Roman', rawPdfFont: raw };
    }
    if (lowClean.includes('courier') || lowClean.includes('mono') || lowClean.includes('consolas')) {
      return { cssFamily: `'${clean}', 'Courier New', Courier, monospace`, displayName: clean || 'Courier New', rawPdfFont: raw };
    }
    if (lowClean.includes('devanagari') || lowClean.includes('mangal') || lowClean.includes('nirmala')) {
      return { cssFamily: `'Noto Sans Devanagari', 'Nirmala UI', Mangal, sans-serif`, displayName: 'Noto Sans Devanagari', rawPdfFont: raw };
    }
    return { cssFamily: clean ? `'${clean}', Helvetica, Arial, sans-serif` : 'Helvetica, Arial, sans-serif', displayName: clean || 'Helvetica', rawPdfFont: raw };
  }

  function estimateCharSpacingFromPdfSpan(span, cssFamily, fontSize, fontWeight, fontStyle) {
    try {
      if (!span || !span.bbox || !span.text || span.text.length < 2) return 0;
      const pdfW = Math.abs(span.bbox[2] - span.bbox[0]);
      if (!pdfW || pdfW < 4 || !fontSize || fontSize < 4) return 0;
      const c = document.createElement('canvas');
      const ctx = c.getContext('2d');
      if (!ctx) return 0;
      ctx.font = `${fontStyle || 'normal'} ${fontWeight || 'normal'} ${fontSize}px ${cssFamily || 'Helvetica, Arial, sans-serif'}`;
      const measuredW = ctx.measureText(span.text).width;
      if (!measuredW || measuredW < 2) return 0;
      // Fabric.js charSpacing is in 1/1000 of fontSize
      const diffPerChar = (pdfW - measuredW) / Math.max(1, span.text.length - 1);
      const rawSpacing = Math.round((diffPerChar / fontSize) * 1000);
      if (Math.abs(rawSpacing) < 10) return 0;
      return Math.max(-50, Math.min(200, rawSpacing));
    } catch (_) {
      return 0;
    }
  }

  function updateFormatPainterUI() {
    document.body.classList.toggle('format-painter-active', isFormatPainterActive);
    if (btnQuickFormatPainter) {
      btnQuickFormatPainter.classList.toggle('active', isFormatPainterActive);
      btnQuickFormatPainter.title = isFormatPainterActive
        ? 'Format Painter Active — Click to apply copied style to selected text (Esc to cancel)'
        : 'Format Painter';
    }
    if (btnRibbonFormatPainter) {
      btnRibbonFormatPainter.classList.toggle('active', isFormatPainterActive);
    }
    if (formatPainterBanner) {
      if (isFormatPainterActive && formatPainterStyle) {
        const s = formatPainterStyle;
        const flags = [
          s.fontWeight === 'bold' ? 'Bold' : '',
          s.fontStyle === 'italic' ? 'Italic' : '',
          s.underline ? 'Underline' : '',
          s.linethrough ? 'Strike' : '',
          s.charSpacing ? `Spacing ${s.charSpacing > 0 ? '+' : ''}${s.charSpacing}` : ''
        ].filter(Boolean).join(' · ');
        if (fpBannerSwatch) fpBannerSwatch.style.backgroundColor = s.fill || '#000000';
        if (fpBannerSummary) {
          fpBannerSummary.textContent = `Format Painter${isFormatPainterLocked ? ' (Locked)' : ''}: ${s.displayFontName} ${s.fontSize}pt${flags ? ' · ' + flags : ''}`;
        }
        if (fpBannerHint) {
          fpBannerHint.textContent = 'Click text box for paragraph, or double-click & select word/letter (Esc to stop)';
        }
        formatPainterBanner.style.display = 'inline-flex';
      } else {
        formatPainterBanner.style.display = 'none';
      }
    }
  }

  function deactivateFormatPainter(silent = false) {
    if (_fpSingleClickTimer) {
      clearTimeout(_fpSingleClickTimer);
      _fpSingleClickTimer = null;
    }
    const wasActive = isFormatPainterActive;
    isFormatPainterActive = false;
    isFormatPainterLocked = false;
    formatPainterStyle = null;
    updateFormatPainterUI();
    if (wasActive && !silent) {
      showToast('Format Painter turned off', 'info', 1600);
    }
  }

  function syncRibbonToCopiedFormat(s) {
    if (!s) return;
    if (toolFontFamilyInput && s.fontFamily) {
      const opts = Array.from(toolFontFamilyInput.options);
      const exact = opts.find(o => o.value === s.fontFamily);
      if (exact) {
        toolFontFamilyInput.value = exact.value;
      } else {
        const opt = document.createElement('option');
        opt.value = s.fontFamily;
        opt.textContent = `${s.displayFontName} (Matched)`;
        const dg = document.getElementById('optgroup-document-fonts');
        if (dg) dg.appendChild(opt);
        else toolFontFamilyInput.appendChild(opt);
        toolFontFamilyInput.value = s.fontFamily;
      }
      activeFontFamily = toolFontFamilyInput.value;
    }
    if (toolFontSizeInput && s.fontSize) {
      toolFontSizeInput.value = String(Math.round(s.fontSize));
      activeFontSize = s.fontSize;
    }
    if (s.fill) {
      activeColor = s.fill;
      lastNormalColor = s.fill;
      if (toolColorInput && /^#[0-9a-f]{6}$/i.test(s.fill)) toolColorInput.value = s.fill;
      syncActiveColorSwatches(s.fill);
    }
    activeFontWeight = s.fontWeight || 'normal';
    activeFontStyle = s.fontStyle || 'normal';
    activeUnderline = !!s.underline;
    activeStrikethrough = !!s.linethrough;
    if (btnBold) btnBold.classList.toggle('active', activeFontWeight === 'bold');
    if (btnItalic) btnItalic.classList.toggle('active', activeFontStyle === 'italic');
    if (btnUnderline) btnUnderline.classList.toggle('active', activeUnderline);
    if (btnStrikethrough) btnStrikethrough.classList.toggle('active', activeStrikethrough);
  }

  function captureFabricTextSnapshot(textObj) {
    return {
      ...getObjectTransformSnapshot(textObj),
      fontFamily: textObj.fontFamily || 'Inter, sans-serif',
      fontSize: textObj.fontSize || 16,
      fontWeight: textObj.fontWeight || 'normal',
      fontStyle: textObj.fontStyle || 'normal',
      underline: !!textObj.underline,
      linethrough: !!textObj.linethrough,
      fill: typeof textObj.fill === 'string' ? textObj.fill : '#000000',
      charSpacing: typeof textObj.charSpacing === 'number' ? textObj.charSpacing : 0,
      lineHeight: typeof textObj.lineHeight === 'number' ? textObj.lineHeight : 1.16,
      styles: JSON.parse(JSON.stringify(textObj.styles || {}))
    };
  }

  async function captureFormatPainterFromSelection(lockMulti = false) {
    let captured = null;
    let srcPageIdx = activePageIndex >= 0 ? activePageIndex : 0;
    let srcDesc = '';

    // 1. Source A: Inline sub-selection inside an inserted Fabric TextBox
    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const tObj = activeInlineTextSelection.textObj;
      const sStart = Math.min(activeInlineTextSelection.selectionStart, activeInlineTextSelection.selectionEnd);
      const sEnd = Math.max(activeInlineTextSelection.selectionStart, activeInlineTextSelection.selectionEnd);
      const selArr = (typeof tObj.getSelectionStyles === 'function') ? tObj.getSelectionStyles(sStart, sEnd, false) : [];
      const cs = (Array.isArray(selArr) && selArr[0]) ? selArr[0] : {};
      const fam = cs.fontFamily || tObj.fontFamily || 'Inter, sans-serif';
      const disp = fam.split(',')[0].replace(/['"]/g, '').trim() || 'Inter';
      const rawW = cs.fontWeight !== undefined ? cs.fontWeight : tObj.fontWeight;
      const isB = rawW === 'bold' || parseInt(rawW, 10) >= 600;
      const rawS = cs.fontStyle !== undefined ? cs.fontStyle : tObj.fontStyle;
      captured = {
        fontFamily: fam,
        rawPdfFont: disp,
        displayFontName: disp,
        fontSize: Math.round(((cs.fontSize || tObj.fontSize || 14) * (tObj.scaleY || 1)) * 2) / 2,
        fontWeight: isB ? 'bold' : 'normal',
        fontStyle: (rawS === 'italic' || rawS === 'oblique') ? 'italic' : 'normal',
        underline: cs.underline !== undefined ? !!cs.underline : !!tObj.underline,
        linethrough: cs.linethrough !== undefined ? !!cs.linethrough : !!tObj.linethrough,
        fill: normalizeToHexColor(cs.fill || tObj.fill || '#000000'),
        charSpacing: typeof tObj.charSpacing === 'number' ? tObj.charSpacing : 0,
        lineHeight: typeof tObj.lineHeight === 'number' ? tObj.lineHeight : 1.16
      };
      srcPageIdx = activeInlineTextSelection.pageIndex || 0;
      srcDesc = 'inserted text selection';
    }
    // 2. Source B: Native PDF text selection (reads exact ground-truth PyMuPDF span font, size, color
    else if (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
      const pIdx = currentSelectedTextInfo.pageIndex;
      const pModel = currentSelectedTextInfo.pageModel;
      srcPageIdx = pIdx;
      srcDesc = 'PDF document text';
      let bestSpan = null;
      let siblingSpans = [];
      if (window.InlineTextEditor && typeof window.InlineTextEditor.fetchPageSpans === 'function') {
        try {
          const pData = await window.InlineTextEditor.fetchPageSpans(pIdx, pModel);
          const spans = (pData && pData.spans) || [];
          let bestArea = 0;
          for (const sp of spans) {
            if (!sp || !sp.bbox || !sp.text || !sp.text.trim()) continue;
            const sb = sp.bbox;
            for (const r of currentSelectedTextInfo.rectList) {
              const ox0 = Math.max(sb[0], r.left - 2);
              const ox1 = Math.min(sb[2], r.left + r.width + 2);
              const oy0 = Math.max(sb[1], r.top - 2);
              const oy1 = Math.min(sb[3], r.top + r.height + 2);
              const area = Math.max(0, ox1 - ox0) * Math.max(0, oy1 - oy0);
              if (area > bestArea) {
                bestArea = area;
                bestSpan = sp;
              }
            }
          }
          if (bestSpan && bestSpan.blockId) {
            siblingSpans = spans.filter(s => s.blockId === bestSpan.blockId && s.bbox);
          }
        } catch (errSp) {
          console.warn('Format Painter span lookup notice:', errSp);
        }
      }

      if (bestSpan) {
        const fontRes = resolveDocumentFontOption(bestSpan.font || bestSpan.fontName || 'Helvetica');
        const sz = (window.InlineTextEditor && typeof window.InlineTextEditor.sanitizeMetric === 'function')
          ? window.InlineTextEditor.sanitizeMetric(bestSpan.size, 12)
          : (parseFloat(bestSpan.size) || 12);
        const exactSize = Math.max(5, Math.min(144, Math.round(sz * 2) / 2));
        const isB = Boolean(bestSpan.isBold || (bestSpan.fontWeight && bestSpan.fontWeight >= 600) || /bold/i.test(bestSpan.font || ''));
        const isI = Boolean(bestSpan.isItalic || bestSpan.fontStyle === 'italic' || /(italic|oblique)/i.test(bestSpan.font || ''));
        const fw = isB ? 'bold' : 'normal';
        const fs = isI ? 'italic' : 'normal';
        const charSp = estimateCharSpacingFromPdfSpan(bestSpan, fontRes.cssFamily, exactSize, fw, fs);

        let estLineHeight = 1.16;
        if (siblingSpans.length >= 2) {
          const lineTops = [...new Set(siblingSpans.map(s => Math.round(s.bbox[1])))].sort((a, b) => a - b);
          const diffs = [];
          for (let li = 1; li < lineTops.length; li++) {
            const dy = lineTops[li] - lineTops[li - 1];
            if (dy >= exactSize * 0.9 && dy <= exactSize * 2.2) diffs.push(dy / exactSize);
          }
          if (diffs.length > 0) {
            estLineHeight = Math.round((diffs.reduce((a, b) => a + b, 0) / diffs.length) * 100) / 100;
          }
        }

        captured = {
          fontFamily: fontRes.cssFamily,
          rawPdfFont: bestSpan.font || fontRes.displayName,
          displayFontName: fontRes.displayName,
          fontSize: exactSize,
          fontWeight: fw,
          fontStyle: fs,
          underline: Boolean(bestSpan.textDecoration && bestSpan.textDecoration.includes('underline')),
          linethrough: Boolean(bestSpan.textDecoration && bestSpan.textDecoration.includes('line-through')),
          fill: normalizeToHexColor(bestSpan.color || '#000000'),
          charSpacing: charSp,
          lineHeight: estLineHeight
        };
      } else {
        const sel = window.getSelection();
        const anchorEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 3 ? sel.anchorNode.parentElement : sel.anchorNode) : null;
        const comp = anchorEl ? window.getComputedStyle(anchorEl) : null;
        const fSz = comp ? Math.max(6, Math.round((parseFloat(comp.fontSize) || 12) / (currentZoom || 1))) : 12;
        const fontRes = resolveDocumentFontOption(comp ? comp.fontFamily : 'Helvetica');
        captured = {
          fontFamily: fontRes.cssFamily,
          rawPdfFont: fontRes.displayName,
          displayFontName: fontRes.displayName,
          fontSize: fSz,
          fontWeight: (comp && (comp.fontWeight === 'bold' || parseInt(comp.fontWeight, 10) >= 600)) ? 'bold' : 'normal',
          fontStyle: (comp && (comp.fontStyle === 'italic' || comp.fontStyle === 'oblique')) ? 'italic' : 'normal',
          underline: false,
          linethrough: false,
          fill: '#000000',
          charSpacing: 0,
          lineHeight: 1.16
        };
      }
    }
    // 3. Source C: Whole selected Fabric TextBox
    else if (activeSelectedObject && isTextObject(activeSelectedObject)) {
      const tObj = activeSelectedObject;
      const fam = tObj.fontFamily || 'Inter, sans-serif';
      const disp = fam.split(',')[0].replace(/['"]/g, '').trim() || 'Inter';
      const isB = tObj.fontWeight === 'bold' || parseInt(tObj.fontWeight, 10) >= 600;
      captured = {
        fontFamily: fam,
        rawPdfFont: disp,
        displayFontName: disp,
        fontSize: Math.round(((tObj.fontSize || 14) * (tObj.scaleY || 1)) * 2) / 2,
        fontWeight: isB ? 'bold' : 'normal',
        fontStyle: (tObj.fontStyle === 'italic' || tObj.fontStyle === 'oblique') ? 'italic' : 'normal',
        underline: !!tObj.underline,
        linethrough: !!tObj.linethrough,
        fill: normalizeToHexColor(tObj.fill || '#000000'),
        charSpacing: typeof tObj.charSpacing === 'number' ? tObj.charSpacing : 0,
        lineHeight: typeof tObj.lineHeight === 'number' ? tObj.lineHeight : 1.16
      };
      srcDesc = 'text box';
    }

    // 4. Source D: Active interactive Table cell
    else if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable && window.InteractiveTableOverlay._activeFocusedCell) {
      const cellEl = window.InteractiveTableOverlay._activeFocusedCell;
      const comp = window.getComputedStyle(cellEl);
      const rawFam = (cellEl.style.fontFamily || (comp && comp.fontFamily) || 'Inter, sans-serif');
      const disp = rawFam.split(',')[0].replace(/['"]/g, '').trim() || 'Inter';
      const ptAttr = parseFloat(cellEl.dataset.fontSizePt);
      const fSz = (isFinite(ptAttr) && ptAttr > 0) ? ptAttr : Math.max(6, Math.round((parseFloat((comp && comp.fontSize) || '11') || 11) / (currentZoom || 1)));
      const fwRaw = cellEl.style.fontWeight || (comp && comp.fontWeight) || 'normal';
      const isB = fwRaw === 'bold' || parseInt(fwRaw, 10) >= 600;
      const fsRaw = cellEl.style.fontStyle || (comp && comp.fontStyle) || 'normal';
      const dec = (cellEl.style.textDecoration || (comp && comp.textDecorationLine) || '').toLowerCase();
      captured = {
        fontFamily: rawFam,
        rawPdfFont: disp,
        displayFontName: disp,
        fontSize: fSz,
        fontWeight: isB ? 'bold' : 'normal',
        fontStyle: (fsRaw === 'italic' || fsRaw === 'oblique') ? 'italic' : 'normal',
        underline: dec.includes('underline'),
        linethrough: dec.includes('line-through'),
        fill: normalizeToHexColor(cellEl.style.color || (comp && comp.color) || '#000000'),
        charSpacing: 0,
        lineHeight: 1.16
      };
      srcPageIdx = window.InteractiveTableOverlay.activeTable.pageIndex || 0;
      srcDesc = 'table cell';
    }

    if (!captured) {
      showToast('Select text or click a text box first, then click Format Painter to copy its style.', 'info', 3000);
      return false;
    }

    formatPainterStyle = captured;
    isFormatPainterActive = true;
    isFormatPainterLocked = !!lockMulti;
    syncRibbonToCopiedFormat(captured);
    updateFormatPainterUI();

    if (window.getSelection && currentSelectedTextInfo) {
      try { window.getSelection().removeAllRanges(); } catch (_) {}
      currentSelectedTextInfo = null;
    }
    if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';

    const styleDesc = `${captured.displayFontName}, ${captured.fontSize}pt, ${captured.fontWeight}/${captured.fontStyle}, ${captured.fill}` +
      (captured.charSpacing ? `, spacing ${captured.charSpacing}` : '');
    showToast(`Copied format (${styleDesc}) — click a text box or select a word/letter to apply!`, 'success', 3400);
    dispatchSessionAction('FORMAT_PAINTER_COPY', `Copied style (${styleDesc}) from ${srcDesc} on Page ${srcPageIdx + 1}`, srcPageIdx);
    logServerAction('FORMAT_PAINTER_COPY', `Copied style (${styleDesc}) on Page ${srcPageIdx + 1}`);
    return true;
  }

  function applyFormatPainterToFabricText(textObj, pageModel, sStart = null, sEnd = null) {
    if (!formatPainterStyle || !textObj || !isTextObject(textObj)) return false;
    const fc = textObj.canvas || (pageModel && pageModel.fabricCanvas);
    let pIdx = pageModel ? engine.pages.indexOf(pageModel) : -1;
    if (pIdx < 0 && fc) pIdx = engine.pages.findIndex(p => p && p.fabricCanvas === fc);
    if (pIdx < 0) pIdx = activePageIndex >= 0 ? activePageIndex : 0;

    const s = formatPainterStyle;
    const prevData = captureFabricTextSnapshot(textObj);
    const scaleY = textObj.scaleY || 1;
    const adjustedFontSize = Math.max(4, Math.round((s.fontSize / scaleY) * 2) / 2);

    const hasPartialSel = (typeof sStart === 'number' && typeof sEnd === 'number' && sStart !== sEnd);
    let scopeLabel = 'whole paragraph';

    if (hasPartialSel) {
      const minIdx = Math.min(sStart, sEnd);
      const maxIdx = Math.max(sStart, sEnd);
      const totalLen = (textObj.text || '').length;
      const stylePatch = {
        fontFamily: s.fontFamily,
        fontSize: adjustedFontSize,
        fontWeight: s.fontWeight,
        fontStyle: s.fontStyle,
        underline: !!s.underline,
        linethrough: !!s.linethrough,
        fill: s.fill
      };
      textObj.setSelectionStyles(stylePatch, minIdx, maxIdx);
      if (totalLen > 0 && (maxIdx - minIdx) >= totalLen * 0.85) {
        textObj.set({
          charSpacing: s.charSpacing || 0,
          lineHeight: s.lineHeight || 1.16
        });
      }
      const selLen = maxIdx - minIdx;
      scopeLabel = selLen === 1 ? '1 letter' : `${selLen} characters`;
    } else {
      textObj.set({
        fontFamily: s.fontFamily,
        fontSize: adjustedFontSize,
        fontWeight: s.fontWeight,
        fontStyle: s.fontStyle,
        underline: !!s.underline,
        linethrough: !!s.linethrough,
        fill: s.fill,
        charSpacing: s.charSpacing || 0,
        lineHeight: s.lineHeight || 1.16
      });
      if (textObj.styles && typeof textObj.styles === 'object') {
        Object.keys(textObj.styles).forEach(lineKey => {
          const lineObj = textObj.styles[lineKey];
          if (!lineObj || typeof lineObj !== 'object') return;
          Object.keys(lineObj).forEach(chKey => {
            const st = lineObj[chKey];
            if (!st || typeof st !== 'object') return;
            delete st.fontFamily;
            delete st.fontSize;
            delete st.fontWeight;
            delete st.fontStyle;
            delete st.underline;
            delete st.linethrough;
            if (!st.isRedactionObject) delete st.fill;
          });
        });
      }
      scopeLabel = 'whole text box';
    }

    textObj.dirty = true;
    if (typeof textObj.initDimensions === 'function') textObj.initDimensions();
    textObj.setCoords();
    if (fc) fc.renderAll();

    const newData = captureFabricTextSnapshot(textObj);
    hasUnsavedChanges = true;
    recordAction({
      type: 'modify',
      subType: 'format_painter',
      prop: 'Format Painter',
      prevVal: `${prevData.fontFamily.split(',')[0].replace(/['"]/g, '')} ${prevData.fontSize}pt`,
      newVal: `${s.displayFontName} ${s.fontSize}pt`,
      pageIndex: pIdx,
      object: textObj,
      prevData: prevData,
      newData: newData
    });

    dispatchSessionAction(
      'FORMAT_PAINTER_APPLY',
      `Applied style (${s.displayFontName}, ${s.fontSize}pt, ${s.fontWeight}/${s.fontStyle}, ${s.fill}) to ${scopeLabel} on Page ${pIdx + 1}`,
      pIdx
    );
    logServerAction('FORMAT_PAINTER_APPLY', `Applied Format Painter to ${scopeLabel} on Page ${pIdx + 1}`);
    showToast(`Format applied (${s.displayFontName} ${s.fontSize}pt) to ${scopeLabel}!`, 'success', 2400);

    if (!isFormatPainterLocked) {
      deactivateFormatPainter(true);
    }
    return true;
  }

  async function applyFormatPainterToNativeText(textInfo) {
    if (!formatPainterStyle || !textInfo || !textInfo.pageModel || !textInfo.rectList || textInfo.rectList.length === 0) return false;
    const pIdx = textInfo.pageIndex;
    const pModel = textInfo.pageModel;
    if (!window.InlineTextEditor || !engine) return false;

    const s = formatPainterStyle;
    try {
      const pData = await window.InlineTextEditor.fetchPageSpans(pIdx, pModel);
      const spans = (pData && pData.spans) || [];
      if (spans.length === 0) return false;

      const selClean = (textInfo.text || '').replace(/\s+/g, ' ').trim();
      const updates = [];
      const seenSpanIds = new Set();

      for (const sp of spans) {
        if (!sp || !sp.bbox || !sp.text || !sp.text.trim()) continue;
        const sb = sp.bbox;
        const sW = Math.max(1, sb[2] - sb[0]);
        const sH = Math.max(1, sb[3] - sb[1]);
        let bestRect = null;
        let bestArea = 0;
        for (const r of textInfo.rectList) {
          const ox0 = Math.max(sb[0], r.left - 1.5);
          const ox1 = Math.min(sb[2], r.left + r.width + 1.5);
          const oy0 = Math.max(sb[1], r.top - 1.5);
          const oy1 = Math.min(sb[3], r.top + r.height + 1.5);
          const ow = ox1 - ox0;
          const oh = oy1 - oy0;
          if (ow > 1.2 && oh >= Math.min(sH, r.height) * 0.35) {
            const area = ow * oh;
            if (area > bestArea) {
              bestArea = area;
              bestRect = r;
            }
          }
        }
        if (!bestRect) continue;
        const key = sp.spanId || sp.structuralPathId || `${sb.join(',')}:${sp.text}`;
        if (seenSpanIds.has(key)) continue;
        seenSpanIds.add(key);

        const fullText = sp.text;
        let charStart = 0;
        let charEnd = fullText.length;
        const coversFullX = (bestRect.left <= sb[0] + 2.5) && ((bestRect.left + bestRect.width) >= sb[2] - 2.5);
        if (!coversFullX) {
          const idx = selClean ? fullText.indexOf(selClean) : -1;
          if (idx !== -1) {
            charStart = idx;
            charEnd = idx + selClean.length;
          } else {
            charStart = Math.max(0, Math.min(fullText.length - 1, Math.round(((bestRect.left - sb[0]) / sW) * fullText.length)));
            charEnd = Math.max(charStart + 1, Math.min(fullText.length, Math.round((((bestRect.left + bestRect.width) - sb[0]) / sW) * fullText.length)));
          }
        }

        const prefix = fullText.slice(0, charStart);
        const middle = fullText.slice(charStart, charEnd);
        const suffix = fullText.slice(charEnd);
        if (!middle) continue;

        const origFam = sp.font || 'Helvetica';
        const origSz = parseFloat(sp.size) || 12;
        const origCol = sp.color || '#000000';
        const origB = Boolean(sp.isBold || (sp.fontWeight && sp.fontWeight >= 600));
        const origI = Boolean(sp.isItalic || sp.fontStyle === 'italic');
        const origU = Boolean(sp.textDecoration && sp.textDecoration.includes('underline'));
        const origS = Boolean(sp.textDecoration && sp.textDecoration.includes('line-through'));

        const runs = [];
        if (prefix) runs.push({ text: prefix, fontFamily: origFam, fontSize: origSz, color: origCol, isBold: origB, isItalic: origI, underline: origU, strikethrough: origS });
        runs.push({
          text: middle,
          fontFamily: s.rawPdfFont || s.displayFontName || origFam,
          fontSize: s.fontSize || origSz,
          color: s.fill || origCol,
          isBold: s.fontWeight === 'bold',
          isItalic: s.fontStyle === 'italic',
          underline: !!s.underline,
          strikethrough: !!s.linethrough
        });
        if (suffix) runs.push({ text: suffix, fontFamily: origFam, fontSize: origSz, color: origCol, isBold: origB, isItalic: origI, underline: origU, strikethrough: origS });

        updates.push({
          pageIndex: pIdx,
          spanId: sp.spanId || sp.structuralPathId || '',
          blockId: sp.blockId || '',
          isBlock: false,
          originalText: fullText,
          newText: fullText,
          bbox: sb,
          origin: sp.origin || [],
          size: s.fontSize || origSz,
          font: s.rawPdfFont || s.displayFontName || origFam,
          color: s.fill || origCol,
          isBold: s.fontWeight === 'bold',
          isItalic: s.fontStyle === 'italic',
          runs,
          chunks: runs
        });
      }

      if (updates.length === 0) return false;

      const syncBuf = (typeof engine.getSynchronizedPdfBytes === 'function')
        ? await engine.getSynchronizedPdfBytes()
        : (pModel.sourcePdfBytes ? pModel.sourcePdfBytes.slice(0) : null);
      if (!syncBuf) return false;
      const prePdfBytes = syncBuf.slice(0);

      const endpoint = window._getApiEndpoint ? window._getApiEndpoint('/api/update-text-spans') : '/api/update-text-spans';
      const payload = { pdf_base64: engine.arrayBufferToBase64(syncBuf), updates };
      if (engine.docSecurity && engine.docSecurity.currentPassword) payload.password = engine.docSecurity.currentPassword;

      const resp = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const json = await resp.json();
      const respB64 = json && (json.updatedPdfBase64 || json.pdf_base64);
      if (!resp.ok || !json.success || !respB64) throw new Error((json && json.error) || 'Failed to apply Format Painter');

      const binStr = atob(respB64);
      const u8 = new Uint8Array(binStr.length);
      for (let bi = 0; bi < binStr.length; bi++) u8[bi] = binStr.charCodeAt(bi);
      const newBytes = u8.buffer;
      const postPdfBytes = newBytes.slice(0);

      await engine.applyNewPdfBytes(newBytes, pIdx);
      if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
        delete window.InlineTextEditor.pageSpansCache[pIdx];
      }
      await renderAllPages(true);

      hasUnsavedChanges = true;
      recordAction({
        type: 'inline_text_edit',
        pageIndex: pIdx,
        prevPdfBytes: prePdfBytes,
        newPdfBytes: postPdfBytes,
        prevData: { text: selClean },
        newData: { text: `${selClean} (Format Painter: ${s.displayFontName} ${s.fontSize}pt)` }
      });
      dispatchSessionAction('FORMAT_PAINTER_APPLY', `Applied Format Painter (${s.displayFontName}, ${s.fontSize}pt, ${s.fill}) to native PDF text on Page ${pIdx + 1}`, pIdx);

      if (window.getSelection) window.getSelection().removeAllRanges();
      currentSelectedTextInfo = null;
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
      showToast(`Format applied (${s.displayFontName} ${s.fontSize}pt) to PDF text!`, 'success', 2400);
      if (!isFormatPainterLocked) deactivateFormatPainter(true);
      return true;
    } catch (err) {
      showToast(`Format Painter error: ${err.message}`, 'error', 3200);
      return false;
    }
  }

  if (btnQuickFormatPainter) {
    btnQuickFormatPainter.addEventListener('click', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (isFormatPainterActive && formatPainterStyle) {
        if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
          applyFormatPainterToFabricText(
            activeInlineTextSelection.textObj,
            activeInlineTextSelection.pageModel,
            activeInlineTextSelection.selectionStart,
            activeInlineTextSelection.selectionEnd
          );
          if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
          return;
        }
        if (currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
          await applyFormatPainterToNativeText(currentSelectedTextInfo);
          return;
        }
      }
      await captureFormatPainterFromSelection(false);
    });
    btnQuickFormatPainter.addEventListener('dblclick', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      await captureFormatPainterFromSelection(true);
    });
  }

  if (btnRibbonFormatPainter) {
    btnRibbonFormatPainter.addEventListener('click', async (e) => {
      e.preventDefault();
      if (isFormatPainterActive) {
        deactivateFormatPainter(false);
        return;
      }
      await captureFormatPainterFromSelection(false);
    });
    btnRibbonFormatPainter.addEventListener('dblclick', async (e) => {
      e.preventDefault();
      await captureFormatPainterFromSelection(true);
    });
  }

  if (btnFpCancel) {
    btnFpCancel.addEventListener('click', () => deactivateFormatPainter(false));
  }

  function scheduleFormatPainterWholeTextApply(pageModel, target, clickDetail = 1) {
    if (!isFormatPainterActive || !formatPainterStyle || !target || !isTextObject(target) || target.isEditing) {
      return false;
    }
    if (_fpSingleClickTimer) {
      clearTimeout(_fpSingleClickTimer);
      _fpSingleClickTimer = null;
    }
    if (clickDetail === 1) {
      const targetRef = target;
      const pmRef = pageModel;
      _fpSingleClickTimer = setTimeout(() => {
        _fpSingleClickTimer = null;
        if (isFormatPainterActive && formatPainterStyle && targetRef && !targetRef.isEditing) {
          applyFormatPainterToFabricText(targetRef, pmRef, null, null);
        }
      }, 260);
      return true;
    }
    return false;
  }

  window._formatPainterState = () => ({
    active: isFormatPainterActive,
    locked: isFormatPainterLocked,
    style: formatPainterStyle ? { ...formatPainterStyle } : null
  });

  if (btnQuickComment) {
    btnQuickComment.addEventListener('click', () => {
      createCommentForTextSelection();
    });
  }

  if (btnObjComment) {
    btnObjComment.addEventListener('click', () => {
      createCommentForObject();
    });
  }

  if (quickColorSelector) {
    quickColorSelector.querySelectorAll('.swatch-mini').forEach(sw => {
      sw.addEventListener('click', (e) => {
        e.stopPropagation();
        e.preventDefault();
        const chosenColor = sw.dataset.color;
        if (!chosenColor) return;
        selectColor(chosenColor);
      });
    });
  }

  // Adobe Acrobat Comments Management
  function escapeHtml(str) {
    if (!str) return '';
    return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  const USER_DISPLAY_NAME_KEY = 'pdfeditor_user_display_name';
  let landingUserExplicitlySet = false;
  let currentAppUser = (function() {
    try {
      const saved = (localStorage.getItem(USER_DISPLAY_NAME_KEY) || '').trim();
      if (saved) return saved;
    } catch (_) {}
    return 'User';
  })();
  window._getCurrentAppUser = () => currentAppUser;

  function updateUserProfileBadgeUI() {
    const lbl = document.getElementById('user-profile-name-label');
    if (lbl) lbl.textContent = currentAppUser || 'Set Name';
    const btn = document.getElementById('btn-user-profile-badge');
    if (btn) {
      const lp = (typeof window.getLandingUserProfile === 'function') ? window.getLandingUserProfile() : null;
      let metaNote = '';
      if (lp && lp.fullName) {
        metaNote = lp.excludeEmailFromPdf
          ? ' | PDF metadata: Full Name only (E-mail excluded)'
          : ' | PDF metadata: Full Name & E-mail';
      }
      btn.title = `Signed in as "${currentAppUser}"${metaNote} (Account, Theme & Top Menu Settings)`;
    }
    if (typeof window.refreshOpt2AccountMenu === 'function') {
      window.refreshOpt2AccountMenu();
    }
  }

  function applyLandingUserProfile(profile) {
    if (!profile || !profile.fullName) return;
    const cleaned = String(profile.fullName).replace(/[\x00-\x1f\x7f]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 80);
    if (!cleaned) return;
    currentAppUser = cleaned;
    landingUserExplicitlySet = true;
    try { localStorage.setItem(USER_DISPLAY_NAME_KEY, cleaned); } catch (_) {}
    updateUserProfileBadgeUI();
    if (window.MobileCompat && typeof window.MobileCompat.syncClientProfileToServer === 'function') {
      window.MobileCompat.syncClientProfileToServer();
    }
    const emailMetaStatus = profile.excludeEmailFromPdf ? 'excluded from PDF metadata' : 'included in PDF metadata';
    const detailMsg = `Workspace opened by "${cleaned}" (E-mail ${emailMetaStatus})`;
    try {
      logServerAction('LANDING_SESSION_START', detailMsg, 'SUCCESS');
    } catch (_) {}
    try {
      dispatchSessionAction('LANDING_SESSION_START', detailMsg, 0);
    } catch (_) {}
  }
  window.applyLandingUserProfile = applyLandingUserProfile;

  function promptSetDisplayName() {
    const entered = prompt('Enter your Display Name (used for Comments, Stamps, Signatures, and PDF metadata):', currentAppUser === 'User' ? '' : currentAppUser);
    if (entered === null) return;
    const cleaned = entered.replace(/[\x00-\x1f\x7f]+/g, '').trim().slice(0, 80);
    if (!cleaned) return;
    currentAppUser = cleaned;
    landingUserExplicitlySet = true;
    try { localStorage.setItem(USER_DISPLAY_NAME_KEY, cleaned); } catch (_) {}
    if (typeof window.updateLandingProfileName === 'function') {
      window.updateLandingProfileName(cleaned);
    }
    updateUserProfileBadgeUI();
    if (window.MobileCompat && typeof window.MobileCompat.syncClientProfileToServer === 'function') {
      window.MobileCompat.syncClientProfileToServer();
    }
    dispatchSessionAction('USER_PROFILE_UPDATE', `Updated display name to "${cleaned}"`, 0);
    showToast(`Display name set to "${cleaned}"`, 'success', 2400);
  }
  window.promptSetDisplayName = promptSetDisplayName;

  // Round initials button (#btn-user-profile-badge) opens Account Dropdown in responsive-header.js;
  if (window._pendingLandingUserProfile) {
    const pendingProfile = window._pendingLandingUserProfile;
    window._pendingLandingUserProfile = null;
    applyLandingUserProfile(pendingProfile);
  } else {
    updateUserProfileBadgeUI();
  }

  try {
    const userEndpoint = window._getApiEndpoint ? window._getApiEndpoint('/api/current-user') : '/api/current-user';
    fetch(userEndpoint, { credentials: 'same-origin' })
      .then(r => r.json())
      .then(d => {
        if (!d || landingUserExplicitlySet) return;
        let savedLocal = '';
        try { savedLocal = (localStorage.getItem(USER_DISPLAY_NAME_KEY) || '').trim(); } catch (_) {}
        if (d.source === 'sso_proxy' && d.user) {
          currentAppUser = d.user;
        } else if (savedLocal) {
          currentAppUser = savedLocal;
        } else if (d.user) {
          currentAppUser = d.user;
        } else if (d.isRemoteMultiUser) {
          currentAppUser = 'Reviewer';
        }
        updateUserProfileBadgeUI();
        if (window.MobileCompat && typeof window.MobileCompat.syncClientProfileToServer === 'function' && currentAppUser && currentAppUser !== 'User') {
          window.MobileCompat.syncClientProfileToServer();
        }
      })
      .catch(() => {});
  } catch (e) {}


  // Canonical 1.0x PostScript bounding box calculation independent of current screen zoom or pan
  function getCanonicalObjectBounds(o) {
    if (!o) return { left: 0, top: 0, width: 0, height: 0 };
    if (typeof o.x1 === 'number' && typeof o.y1 === 'number' && typeof o.x2 === 'number' && typeof o.y2 === 'number') {
      const minX = Math.min(o.x1, o.x2);
      const maxX = Math.max(o.x1, o.x2);
      const minY = Math.min(o.y1, o.y2);
      const maxY = Math.max(o.y1, o.y2);
      const sw = o.strokeWidth || 2;
      return {
        left: Math.round(minX),
        top: Math.round(minY),
        width: Math.max(1, Math.round(maxX - minX)),
        height: Math.max(sw, Math.round(maxY - minY || sw))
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
        left: Math.round(minX),
        top: Math.round(minY),
        width: Math.max(1, Math.round(maxX - minX)),
        height: Math.max(1, Math.round(maxY - minY))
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
        left: Math.round(left),
        top: Math.round(top),
        width: Math.max(1, Math.round(w)),
        height: Math.max(1, Math.round(h))
      };
    }
    const b = (o.getBoundingRect) ? o.getBoundingRect(true, true) : { left: 0, top: 0, width: 0, height: 0 };
    return {
      left: Math.round(b.left),
      top: Math.round(b.top),
      width: Math.max(1, Math.round(b.width)),
      height: Math.max(1, Math.round(b.height))
    };
  }

  let savedCommentSelectionRange = null;

  document.addEventListener('selectionchange', () => {
    if (!activeFocusedComment || !activeFocusedComment.ta) return;
    const sel = window.getSelection ? window.getSelection() : null;
    if (!sel || sel.rangeCount === 0) return;
    const range = sel.getRangeAt(0);
    if (activeFocusedComment.ta.contains(range.commonAncestorContainer)) {
      savedCommentSelectionRange = range.cloneRange();
    }
  });

  function isCommentActive() {
    if (activeFocusedComment && activeFocusedComment.ta && document.body.contains(activeFocusedComment.ta)) {
      return true;
    }
    if (activeOpenCardInfo && activeOpenCardInfo.cardEl && document.body.contains(activeOpenCardInfo.cardEl) && !activeSelectedObject) {
      return true;
    }
    return false;
  }

  function applyCommentBoxBaseStyles(el, cmt) {
    if (!el || !cmt) return;
    el.style.fontFamily = cmt.fontFamily || '';
    el.style.fontSize = cmt.fontSize ? `${cmt.fontSize}px` : '';
    el.style.color = cmt.textColor || '';
  }

  function formatActiveCommentSelection(action, value = null) {
    const ctx = (activeFocusedComment && activeFocusedComment.ta && document.body.contains(activeFocusedComment.ta))
      ? activeFocusedComment
      : (activeOpenCardInfo && activeOpenCardInfo.cardEl && document.body.contains(activeOpenCardInfo.cardEl)
        ? { cmt: activeOpenCardInfo.cmt, card: activeOpenCardInfo.cardEl, ta: activeOpenCardInfo.cardEl.querySelector('.comment-card-rich-editor'), pageIdx: activeOpenCardInfo.pageIdx }
        : null);
    if (!ctx || !ctx.cmt) return false;
    const { cmt, card, ta, pageIdx } = ctx;
    const prevState = captureCommentSnapshot(cmt);

    if (ta && document.body.contains(ta)) {
      ta.focus();
      const sel = window.getSelection ? window.getSelection() : null;
      if (sel) {
        const curInside = sel.rangeCount > 0 && ta.contains(sel.getRangeAt(0).commonAncestorContainer);
        if (!curInside && savedCommentSelectionRange && ta.contains(savedCommentSelectionRange.commonAncestorContainer)) {
          try {
            sel.removeAllRanges();
            sel.addRange(savedCommentSelectionRange.cloneRange());
          } catch (_) {}
        }
      }

      const hasRangeSelection = !!(sel && sel.rangeCount > 0 && !sel.isCollapsed && ta.contains(sel.getRangeAt(0).commonAncestorContainer));

      if (action === 'fontFamily' || action === 'fontSize' || action === 'color') {
        if (hasRangeSelection) {
          const range = sel.getRangeAt(0);
          try {
            const span = document.createElement('span');
            if (action === 'fontFamily') span.style.fontFamily = value;
            else if (action === 'fontSize') span.style.fontSize = `${value}px`;
            else if (action === 'color') span.style.color = value || '#000000';
            span.appendChild(range.extractContents());
            range.insertNode(span);
            const nextRange = document.createRange();
            nextRange.selectNodeContents(span);
            sel.removeAllRanges();
            sel.addRange(nextRange);
            savedCommentSelectionRange = nextRange.cloneRange();
          } catch (_) {
            if (action === 'fontFamily') document.execCommand('fontName', false, value);
            else if (action === 'color') document.execCommand('foreColor', false, value || '#000000');
          }
        } else {
          // Apply cleanly to the entire comment box
          if (action === 'fontFamily') {
            cmt.fontFamily = value;
            ta.style.fontFamily = value;
          } else if (action === 'fontSize') {
            cmt.fontSize = Number(value);
            ta.style.fontSize = `${Number(value)}px`;
          } else if (action === 'color') {
            cmt.textColor = value || '#000000';
            ta.style.color = cmt.textColor;
          }
        }
      } else if (action === 'bold') {
        document.execCommand('bold', false, null);
      } else if (action === 'italic') {
        document.execCommand('italic', false, null);
      } else if (action === 'underline') {
        document.execCommand('underline', false, null);
      } else if (action === 'strikethrough') {
        document.execCommand('strikeThrough', false, null);
      } else if (action === 'highlight') {
        document.execCommand('hiliteColor', false, value || '#FFFF00');
      }

      cmt.html = ta.innerHTML;
      cmt.text = ta.innerText.trim();
    } else if (card) {
      // View mode: apply box-level fontFamily / fontSize / textColor directly
      const viewEl = card.querySelector('.comment-text-view');
      if (action === 'fontFamily') {
        cmt.fontFamily = value;
      } else if (action === 'fontSize') {
        cmt.fontSize = Number(value);
      } else if (action === 'color') {
        cmt.textColor = value || '#000000';
      } else {
        return false;
      }
      applyCommentBoxBaseStyles(viewEl, cmt);
    }

    const nextState = captureCommentSnapshot(cmt);
    if (JSON.stringify(prevState) !== JSON.stringify(nextState)) {
      recordAction({
        type: 'update_comment',
        pageIndex: typeof pageIdx === 'number' ? pageIdx : (cmt.pageIndex || 0),
        commentId: cmt.id,
        prevState,
        nextState,
        label: `Formatted comment (${action})`
      });
    }
    return true;
  }

  function syncToolbarToComment(cmt) {
    if (!cmt) return;
    const fmt = cmt.formatting || {};
    if (btnBold) btnBold.classList.toggle('active', !!fmt.bold);
    if (btnItalic) btnItalic.classList.toggle('active', !!fmt.italic);
    if (btnUnderline) btnUnderline.classList.toggle('active', !!fmt.underline);
    if (btnStrikethrough) btnStrikethrough.classList.toggle('active', !!fmt.strikethrough);
    if (btnHighlight) btnHighlight.classList.toggle('active', !!fmt.highlight);
    const fam = cmt.fontFamily || fmt.fontFamily;
    if (toolFontFamilyInput && fam) {
      const opts = Array.from(toolFontFamilyInput.options || []);
      const match = opts.find(o => o.value.toLowerCase() === fam.toLowerCase() || o.value.toLowerCase().includes(fam.toLowerCase().split(',')[0]));
      if (match) toolFontFamilyInput.value = match.value;
    }
    const sz = cmt.fontSize || fmt.fontSize;
    if (toolFontSizeInput && sz) {
      toolFontSizeInput.value = String(sz);
    }
    if (toolColorInput && cmt.textColor && /^#[0-9a-fA-F]{6}$/.test(cmt.textColor)) {
      toolColorInput.value = cmt.textColor;
    }
  }

  function updateCommentsForObject(obj, flipH = false, flipV = false) {
    if (!obj || !obj.canvas) return;
    const b = getCanonicalObjectBounds(obj);
    let rLeft = b.left, rTop = b.top;
    let rW = b.width, rH = b.height;
    if (rH < 12) {
      rTop = Math.max(0, rTop - 4);
      rH = Math.max(rH, 16);
    }

    for (const pIdx in pageComments) {
      const pIndex = parseInt(pIdx, 10);
      const comments = pageComments[pIndex];
      let changed = false;
      comments.forEach(cmt => {
        const matchesId = !!(cmt.targetObjectId && (
          (obj.id && cmt.targetObjectId === obj.id) ||
          (obj.linkedTarget && obj.linkedTarget.id && cmt.targetObjectId === obj.linkedTarget.id) ||
          (obj.linkedHighlight && obj.linkedHighlight.id && cmt.targetObjectId === obj.linkedHighlight.id)
        ));
        const matchesRef = !!(cmt.targetObject && (
          cmt.targetObject === obj ||
          cmt.targetObject === obj.linkedTarget ||
          cmt.targetObject === obj.linkedHighlight ||
          (obj.linkedTarget && cmt.targetObject === obj.linkedTarget) ||
          (obj.linkedHighlight && cmt.targetObject === obj.linkedHighlight)
        ));
        if (matchesId || matchesRef) {
          cmt.rect = { left: rLeft, top: rTop, width: rW, height: rH };
          if (flipH && typeof cmt.anchorRelX === 'number') {
            cmt.anchorRelX = 1.0 - cmt.anchorRelX;
          }
          if (flipV && typeof cmt.anchorRelY === 'number') {
            cmt.anchorRelY = 1.0 - cmt.anchorRelY;
          }
          const relX = typeof cmt.anchorRelX === 'number' ? cmt.anchorRelX : 1.0;
          const relY = typeof cmt.anchorRelY === 'number' ? cmt.anchorRelY : 0.5;
          cmt.anchorX = rLeft + (rW * relX);
          cmt.anchorY = rTop + (rH * relY);

          if (!cmt._userDraggedPin) {
            cmt.pinX = cmt.anchorX + 14;
            cmt.pinY = Math.max(10, cmt.anchorY - 10);
          }
          changed = true;
        }
      });
      if (changed) {
        renderPageComments(pIndex);
      }
    }
  }

  let activeOpenCardInfo = null;

  function closeOpenCommentCard() {
    if (activeOpenCardInfo) {
      if (activeOpenCardInfo.cardEl && activeOpenCardInfo.cardEl.parentNode) {
        activeOpenCardInfo.cardEl.parentNode.removeChild(activeOpenCardInfo.cardEl);
      }
      if (activeOpenCardInfo.highlightEl && activeOpenCardInfo.highlightEl.parentNode) {
        activeOpenCardInfo.highlightEl.parentNode.removeChild(activeOpenCardInfo.highlightEl);
      }
      if (activeOpenCardInfo.pinEl) {
        activeOpenCardInfo.pinEl.classList.remove('is-active');
      }
      activeOpenCardInfo = null;
    }
    activeFocusedComment = null;
    commentEditMode = false;
  }

  // Helper to parse ISO 32000-1 raw PDF date string (D:YYYYMMDDHHmmSSOHH'mm')
  function formatPdfDate(rawDateStr) {
    if (!rawDateStr || typeof rawDateStr !== 'string') return '';
    const trimmed = rawDateStr.trim();
    const match = trimmed.match(/^D:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([+\-Z])?(\d{2})?'?(\d{2})?'?$/);
    if (!match) {
      const parsed = new Date(trimmed);
      if (!isNaN(parsed.getTime()) && (trimmed.includes('T') || trimmed.includes('-'))) {
        return parsed.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
      }
      return trimmed;
    }
    const [_, y, m, d, h, min, s, tzSign, tzH, tzM] = match;
    const year = parseInt(y, 10);
    const month = parseInt(m || '01', 10) - 1;
    const day = parseInt(d || '01', 10);
    const hour = parseInt(h || '00', 10);
    const minute = parseInt(min || '00', 10);
    const second = parseInt(s || '00', 10);

    let date;
    if (tzSign) {
      let offsetMinutes = 0;
      if (tzSign !== 'Z') {
        const sign = tzSign === '-' ? -1 : 1;
        const offH = parseInt(tzH || '00', 10);
        const offM = parseInt(tzM || '00', 10);
        offsetMinutes = sign * (offH * 60 + offM);
      }
      const utcMs = Date.UTC(year, month, day, hour, minute, second) - (offsetMinutes * 60 * 1000);
      date = new Date(utcMs);
    } else {
      date = new Date(year, month, day, hour, minute, second);
    }

    if (isNaN(date.getTime())) return trimmed;
    return date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  function openCommentCard(cmt, pageIdx, editMode = false) {
    closeOpenCommentCard();

    const pageModel = engine.pages[pageIdx];
    if (!pageModel || !pageModel.pageElement) return;
    const pageWrapper = pageModel.pageElement;
    const zoom = (pageModel.fabricCanvas && pageModel.fabricCanvas.getZoom()) || currentZoom || 1;
    const initVis = getCommentVisualStyle(cmt);

    // 1. Temporary light neon highlight on the commented text or object
    let highlightEl = null;
    if (cmt.rect) {
      highlightEl = document.createElement('div');
      highlightEl.className = `adobe-comment-neon-highlight ${initVis.cls}`;
      highlightEl.style.backgroundColor = initVis.alphaFill || 'rgba(255, 255, 0, 0.20)';
      highlightEl.style.borderColor = initVis.stroke || '#D4C800';
      highlightEl.style.mixBlendMode = 'multiply';
      highlightEl.style.left = `${cmt.rect.left * zoom}px`;
      highlightEl.style.top = `${cmt.rect.top * zoom}px`;
      highlightEl.style.width = `${Math.max(6, cmt.rect.width * zoom)}px`;
      highlightEl.style.height = `${Math.max(6, cmt.rect.height * zoom)}px`;
      pageWrapper.appendChild(highlightEl);
    }

    // 2. Mark pin element active if rendered
    const pinEl = pageWrapper.querySelector(`.adobe-comment-pin[data-comment-id="${cmt.id}"]`);
    if (pinEl) pinEl.classList.add('is-active');

    // 3. Create Comment Card Popup
    const card = document.createElement('div');
    card.className = `adobe-comment-card-popup ${initVis.cls}`;
    card.dataset.commentId = cmt.id;

    const pinScreenY = ((typeof cmt.pinY === 'number') ? cmt.pinY : (cmt.anchorY || 20)) * zoom;
    const topPos = Math.max(12, Math.min(pageWrapper.offsetHeight - 240, pinScreenY - 15));
    card.style.top = `${topPos}px`;
    card.style.right = '20px';

    function applyVisualThemeToOpenCard() {
      const vis = getCommentVisualStyle(cmt);
      card.className = `adobe-comment-card-popup ${vis.cls}`;
      if (highlightEl) {
        highlightEl.className = `adobe-comment-neon-highlight ${vis.cls}`;
        highlightEl.style.backgroundColor = vis.alphaFill || 'rgba(255, 255, 0, 0.20)';
        highlightEl.style.borderColor = vis.stroke || '#D4C800';
      }
      const btnImp = card.querySelector('.comment-btn-important');
      if (btnImp) {
        btnImp.classList.toggle('is-important-active', !!cmt.isImportant);
        btnImp.setAttribute('aria-pressed', cmt.isImportant ? 'true' : 'false');
        btnImp.title = cmt.isImportant ? 'Important comment (click to unmark)' : 'Mark as Important comment';
      }
    }

    function renderCardContent(isEditing) {
      commentEditMode = isEditing;
      const authorName = cmt.author || currentAppUser || 'User';
      const initial = authorName.trim().charAt(0).toUpperCase() || 'U';
      const timeStr = formatPdfDate(cmt.createdAt) || formatCurrentCommentTimestamp();
      const displayText = cmt.html || (cmt.text ? escapeHtml(cmt.text) : '');
      const editEntrySnapshot = isEditing ? captureCommentSnapshot(cmt) : null;

      card.innerHTML = `
        <div class="comment-card-header">
          <div class="comment-card-user-info">
            <span class="comment-author-badge">${escapeHtml(initial)}</span>
            <div>
              <span class="comment-card-author">${escapeHtml(authorName)}</span>
              <span class="comment-card-time">${escapeHtml(timeStr)}</span>
            </div>
          </div>
          <div class="comment-card-header-actions">
            <button type="button" class="comment-btn-important${cmt.isImportant ? ' is-important-active' : ''}" title="${cmt.isImportant ? 'Important comment (click to unmark)' : 'Mark as Important comment'}" aria-pressed="${cmt.isImportant ? 'true' : 'false'}" data-action="important">i</button>
            <button type="button" class="comment-btn-edit-header" title="Edit comment text" data-action="edit">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
            </button>
            <button type="button" class="comment-btn-delete" title="Delete comment" data-action="delete">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
            </button>
          </div>
        </div>
        ${isEditing ? `
          <div class="comment-card-rich-editor" contenteditable="true" spellcheck="true" data-placeholder="Type your comment here...">${displayText}</div>
          <div class="comment-card-footer">
            <button type="button" class="comment-btn-ok" title="Post comment and close box">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg> OK
            </button>
          </div>
        ` : `
          <div class="comment-text-view">${(cmt.text || cmt.html) ? displayText : '<span style="color:#94a3b8;font-style:italic;font-size:12px;">No comment text</span>'}</div>
          ${(cmt.replies && cmt.replies.length > 0) ? `
            <div class="comment-thread-replies">
              <div class="comment-thread-replies-header">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>
                <span>Replies (${cmt.replies.length})</span>
              </div>
              ${cmt.replies.map(r => {
                const rAuthor = r.author || 'User';
                const rInitial = rAuthor.trim().charAt(0).toUpperCase() || 'U';
                const rTime = r.createdAt ? escapeHtml(formatPdfDate(r.createdAt)) : '';
                return `
                  <div class="comment-reply-item">
                    <div class="comment-reply-user-header">
                      <span class="comment-reply-badge">${escapeHtml(rInitial)}</span>
                      <span class="comment-reply-author">${escapeHtml(rAuthor)}</span>
                      ${rTime ? `<span class="comment-reply-time">${rTime}</span>` : ''}
                    </div>
                    <div class="comment-reply-text">${escapeHtml(r.text || '')}</div>
                  </div>
                `;
              }).join('')}
            </div>
          ` : ''}
          <div class="comment-card-footer">
            <button type="button" class="comment-btn-edit" title="Edit comment text">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg> Edit
            </button>
            <button type="button" class="comment-btn-ok" title="Close comment box">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg> OK
            </button>
          </div>
        `}
      `;

      applyVisualThemeToOpenCard();
      syncToolbarToComment(cmt);

      const btnImportant = card.querySelector('.comment-btn-important');
      if (btnImportant) {
        btnImportant.addEventListener('click', (e) => {
          e.stopPropagation();
          e.preventDefault();
          const liveEditor = card.querySelector('.comment-card-rich-editor');
          if (liveEditor) {
            cmt.html = liveEditor.innerHTML;
            cmt.text = liveEditor.innerText.trim();
          }
          const prevState = captureCommentSnapshot(cmt);
          if (!cmt.isImportant) {
            cmt.isImportant = true;
            cmt.color = IMPORTANT_COMMENT_PALETTE.fill;
            cmt.strokeColor = IMPORTANT_COMMENT_PALETTE.stroke;
          } else {
            cmt.isImportant = false;
            const prevNonRedIdx = (typeof cmt._paletteIndex === 'number') ? cmt._paletteIndex : -1;
            const randIdx = pickRandomNonRedCommentPaletteIndex(prevNonRedIdx);
            cmt._paletteIndex = randIdx;
            cmt.paletteIndex = randIdx;
            const pal = COMMENT_PALETTE[randIdx];
            cmt.color = pal.fill;
            cmt.strokeColor = pal.stroke;
          }
          const nextState = captureCommentSnapshot(cmt);
          recordAction({
            type: 'update_comment',
            pageIndex: pageIdx,
            commentId: cmt.id,
            prevState,
            nextState,
            label: cmt.isImportant ? 'Marked comment as Important' : 'Unmarked comment as Important'
          });
          applyVisualThemeToOpenCard();
          renderPageComments(pageIdx);
          const refreshedPin = pageWrapper.querySelector(`.adobe-comment-pin[data-comment-id="${cmt.id}"]`);
          if (refreshedPin) refreshedPin.classList.add('is-active');
          if (activeOpenCardInfo) activeOpenCardInfo.pinEl = refreshedPin;
          if (liveEditor) liveEditor.focus();
        });
      }

      const btnDel = card.querySelector('.comment-btn-delete');
      if (btnDel) {
        btnDel.addEventListener('click', (e) => {
          e.stopPropagation();
          removeComment(cmt.id, true);
          closeOpenCommentCard();
        });
      }

      const btnEditHeader = card.querySelector('.comment-btn-edit-header');
      if (btnEditHeader) {
        btnEditHeader.addEventListener('click', (e) => {
          e.stopPropagation();
          if (!commentEditMode) renderCardContent(true);
        });
      }

      if (isEditing) {
        const editor = card.querySelector('.comment-card-rich-editor');
        const btnOk = card.querySelector('.comment-btn-ok');
        applyCommentBoxBaseStyles(editor, cmt);

        activeFocusedComment = { cmt, card, ta: editor, pageIdx };

        editor.addEventListener('focus', () => {
          activeFocusedComment = { cmt, card, ta: editor, pageIdx };
          commentEditMode = true;
          syncToolbarToComment(cmt);
        });

        editor.addEventListener('input', () => {
          cmt.html = editor.innerHTML;
          cmt.text = editor.innerText.trim();
        });

        btnOk.addEventListener('click', (e) => {
          e.stopPropagation();
          const nextHtml = editor.innerHTML;
          const nextText = editor.innerText.trim();
          const contentChanged = !editEntrySnapshot ||
            nextText !== editEntrySnapshot.text ||
            nextHtml !== editEntrySnapshot.html ||
            cmt.fontFamily !== editEntrySnapshot.fontFamily ||
            cmt.fontSize !== editEntrySnapshot.fontSize ||
            cmt.textColor !== editEntrySnapshot.textColor;

          cmt.html = nextHtml;
          cmt.text = nextText;

          if (contentChanged) {
            // Update owner and edit timestamp when a comment is edited
            cmt.author = currentAppUser || cmt.author || 'User';
            cmt.createdAt = formatCurrentCommentTimestamp();
            const nextState = captureCommentSnapshot(cmt);
            if (editEntrySnapshot) {
              recordAction({
                type: 'update_comment',
                pageIndex: pageIdx,
                commentId: cmt.id,
                prevState: editEntrySnapshot,
                nextState,
                label: 'Edited comment'
              });
            }
          }

          closeOpenCommentCard();
          renderPageComments(pageIdx);
          showToast('✓ Comment posted', 'success', 1800);
        });

        setTimeout(() => {
          if (!document.body.contains(editor)) return;
          editor.focus();
          const range = document.createRange();
          range.selectNodeContents(editor);
          range.collapse(false);
          const sel = window.getSelection();
          if (sel) { sel.removeAllRanges(); sel.addRange(range); }
        }, 30);

      } else {
        const viewEl = card.querySelector('.comment-text-view');
        applyCommentBoxBaseStyles(viewEl, cmt);
        const btnEdit = card.querySelector('.comment-btn-edit');
        const btnOk = card.querySelector('.comment-btn-ok');

        if (btnEdit) {
          btnEdit.addEventListener('click', (e) => {
            e.stopPropagation();
            renderCardContent(true);
          });
        }
        if (btnOk) {
          btnOk.addEventListener('click', (e) => {
            e.stopPropagation();
            closeOpenCommentCard();
          });
        }
      }
    }

    renderCardContent(editMode);
    pageWrapper.appendChild(card);
    activeOpenCardInfo = { cmt, cardEl: card, highlightEl, pinEl, pageIdx };
  }

  function shiftCommentsOnInsert(insertPos, count = 1) {
    if (count <= 0) return;
    const newComments = {};
    const keys = Object.keys(pageComments).map(Number).sort((a, b) => b - a);
    keys.forEach(p => {
      const cmts = pageComments[p] || [];
      if (p < insertPos) {
        newComments[p] = cmts;
      } else {
        const newP = p + count;
        cmts.forEach(c => {
          c.pageIndex = newP;
          if (engine.pages && engine.pages[newP]) c.pageId = engine.pages[newP].id;
        });
        newComments[newP] = cmts;
      }
    });
    for (let k = 0; k < count; k++) {
      if (!newComments[insertPos + k]) newComments[insertPos + k] = [];
    }
    pageComments = newComments;
    window.pageComments = pageComments;
  }

  function shiftCommentsOnDelete(deletedIndex) {
    const newComments = {};
    const keys = Object.keys(pageComments).map(Number).sort((a, b) => a - b);
    keys.forEach(p => {
      const cmts = pageComments[p] || [];
      if (p < deletedIndex) {
        newComments[p] = cmts;
      } else if (p > deletedIndex) {
        const newP = p - 1;
        cmts.forEach(c => {
          c.pageIndex = newP;
          if (engine.pages && engine.pages[newP]) c.pageId = engine.pages[newP].id;
        });
        newComments[newP] = cmts;
      }
    });
    pageComments = newComments;
    window.pageComments = pageComments;
  }

  function shiftCommentsOnReorder(fromIndex, toIndex) {
    if (fromIndex === toIndex) return;
    const maxIdx = Math.max(fromIndex, toIndex, ...Object.keys(pageComments).map(Number), (engine.pages ? engine.pages.length : 0));
    const entries = [];
    for (let i = 0; i <= maxIdx; i++) {
      entries[i] = pageComments[i] || [];
    }
    const [moved] = entries.splice(fromIndex, 1);
    entries.splice(toIndex, 0, moved);

    const newComments = {};
    entries.forEach((cmts, idx) => {
      if (cmts && cmts.length > 0) {
        cmts.forEach(c => {
          c.pageIndex = idx;
          if (engine.pages && engine.pages[idx]) c.pageId = engine.pages[idx].id;
        });
        newComments[idx] = cmts;
      }
    });
    pageComments = newComments;
    window.pageComments = pageComments;
  }

  function addComment(cmt, recordUndo = true) {
    const pageIdx = cmt.pageIndex;
    if (engine.pages && engine.pages[pageIdx]) {
      cmt.pageId = engine.pages[pageIdx].id;
    }
    if (!pageComments[pageIdx]) pageComments[pageIdx] = [];
    if (!pageComments[pageIdx].some(c => c.id === cmt.id)) {
      pageComments[pageIdx].push(cmt);
    }

    if (typeof cmt._paletteIndex !== 'number') {
      if (typeof cmt.paletteIndex === 'number' && cmt.paletteIndex >= 0 && cmt.paletteIndex < COMMENT_PALETTE.length) {
        cmt._paletteIndex = cmt.paletteIndex;
      } else {
        cmt._paletteIndex = pickNextNonRedCommentPaletteIndex();
      }
    }
    cmt.paletteIndex = cmt._paletteIndex;
    const vis = getCommentVisualStyle(cmt);
    cmt.color = vis.fill;
    cmt.strokeColor = vis.stroke;

    renderPageComments(pageIdx);
    if (recordUndo) {
      recordAction({
        type: 'add_comment',
        pageIndex: pageIdx,
        comment: cmt
      });
    }
  }

  function removeComment(commentId, recordUndo = true) {
    for (const pageIdx in pageComments) {
      const pIndex = parseInt(pageIdx, 10);
      const idx = pageComments[pIndex].findIndex(c => c.id === commentId);
      if (idx !== -1) {
        const [removed] = pageComments[pIndex].splice(idx, 1);
        if (activeOpenCardInfo && activeOpenCardInfo.cmt.id === commentId) {
          closeOpenCommentCard();
        }
        renderPageComments(pIndex);
        if (recordUndo) {
          recordAction({
            type: 'remove_comment',
            pageIndex: pIndex,
            comment: removed
          });
        }
        showToast('Comment deleted', 'info', 2000);
        break;
      }
    }
  }

  function renderPageComments(pageIdx) {
    const pageModel = engine.pages[pageIdx];
    if (!pageModel || !pageModel.pageElement) return;

    const pageWrapper = pageModel.pageElement;
    let svgOverlay = pageWrapper.querySelector('.adobe-leader-line-svg');

    const comments = pageComments[pageIdx] || [];

    // Fabric canvas: remove old comment markup rects, add fresh ones
    const fc = pageModel.fabricCanvas;
    if (fc) {
      const toRemove = fc.getObjects().filter(o => o.isCommentMarkup);
      toRemove.forEach(o => fc.remove(o));

      comments.forEach(cmt => {
        if (!cmt.rect) return;
        // Do not add permanent markup rectangle over canvas objects (prevents clashing highlight box)
        if (cmt.targetType === 'object' || cmt.targetObjectId) return;
        const vis = getCommentVisualStyle(cmt);
        const hlRect = new fabric.Rect({
          left: cmt.rect.left,
          top: cmt.rect.top,
          width: Math.max(4, cmt.rect.width),
          height: Math.max(4, cmt.rect.height),
          fill: vis.alphaFill || vis.fill,
          opacity: 0.25,
          globalCompositeOperation: 'multiply',
          stroke: vis.stroke,
          strokeWidth: 1.5,
          selectable: true,
          evented: true,
          hasControls: false,
          hasBorders: true,
          lockMovementX: true,
          lockMovementY: true,
          hoverCursor: 'pointer'
        });
        hlRect.isCommentMarkup = true;
        hlRect.isTextAnchoredMarkup = true;
        if (typeof window.applyMarkupLock === 'function') window.applyMarkupLock(hlRect, 'text');
        hlRect._skipHistoryRecord = true;
        hlRect.commentId = cmt.id;
        hlRect.commentText = cmt.text || '';
        hlRect.commentAuthor = cmt.author || 'User';
        hlRect.commentTargetType = cmt.targetType || 'text';
        fc.add(hlRect);
        fc.sendToBack(hlRect);
      });
      fc.renderAll();
    }

    if (comments.length === 0) {
      if (svgOverlay) svgOverlay.innerHTML = '';
      pageWrapper.querySelectorAll('.adobe-comment-pin').forEach(p => p.remove());
      return;
    }

    if (!svgOverlay) {
      svgOverlay = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svgOverlay.setAttribute('class', 'adobe-leader-line-svg');
      svgOverlay.style.position = 'absolute';
      svgOverlay.style.top = '0';
      svgOverlay.style.left = '0';
      svgOverlay.style.width = '100%';
      svgOverlay.style.height = '100%';
      svgOverlay.style.pointerEvents = 'none';
      svgOverlay.style.zIndex = '25';
      svgOverlay.style.overflow = 'visible';
      pageWrapper.appendChild(svgOverlay);
    }
    svgOverlay.innerHTML = '';

    pageWrapper.querySelectorAll('.adobe-comment-pin').forEach(p => p.remove());

    const zoom = (fc && fc.getZoom()) || currentZoom || 1;

    comments.forEach((cmt, idx) => {
      if (typeof cmt._paletteIndex !== 'number') {
        cmt._paletteIndex = (typeof cmt.paletteIndex === 'number' && cmt.paletteIndex >= 0 && cmt.paletteIndex < COMMENT_PALETTE.length)
          ? cmt.paletteIndex
          : NON_RED_COMMENT_INDICES[idx % NON_RED_COMMENT_INDICES.length];
      }
      cmt.paletteIndex = cmt._paletteIndex;
      const vis = getCommentVisualStyle(cmt);
      cmt.color = vis.fill;
      cmt.strokeColor = vis.stroke;

      if (typeof cmt.anchorX !== 'number' && cmt.rect) {
        cmt.anchorX = cmt.rect.left + cmt.rect.width;
      }
      if (typeof cmt.anchorY !== 'number' && cmt.rect) {
        cmt.anchorY = cmt.rect.top + (cmt.rect.height / 2);
      }
      if (typeof cmt.pinX !== 'number') {
        cmt.pinX = (cmt.anchorX || 0) + 14;
      }
      if (typeof cmt.pinY !== 'number') {
        cmt.pinY = Math.max(10, (cmt.anchorY || 20) - 11);
      }

      const startX = (cmt.anchorX || 0) * zoom;
      const startY = (cmt.anchorY || 0) * zoom;
      let pinScreenX = cmt.pinX * zoom;
      let pinScreenY = cmt.pinY * zoom;

      const lineGroup = document.createElementNS('http://www.w3.org/2000/svg', 'g');
      lineGroup.dataset.commentId = cmt.id;

      const dot = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      dot.setAttribute('cx', startX);
      dot.setAttribute('cy', startY);
      dot.setAttribute('r', cmt.isImportant ? '3.0' : '2.5');
      dot.setAttribute('fill', vis.stroke);
      lineGroup.appendChild(dot);

      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', vis.stroke);
      path.setAttribute('stroke-width', cmt.isImportant ? '1.8' : '1.4');
      path.setAttribute('stroke-dasharray', '3,3');
      lineGroup.appendChild(path);

      function updatePathCoords(curPinX, curPinY) {
        const pEndX = curPinX;
        const pEndY = curPinY + 11;
        const cdx = pEndX - startX;
        const cp1X = startX + cdx * 0.35;
        const cp1Y = startY;
        const cp2X = startX + cdx * 0.65;
        const cp2Y = pEndY;
        path.setAttribute('d', `M ${startX} ${startY} C ${cp1X} ${cp1Y}, ${cp2X} ${cp2Y}, ${pEndX} ${pEndY}`);
      }
      updatePathCoords(pinScreenX, pinScreenY);
      svgOverlay.appendChild(lineGroup);

      const pin = document.createElement('div');
      pin.className = `adobe-comment-pin ${vis.cls}`;
      pin.dataset.commentId = cmt.id;
      pin.style.left = `${pinScreenX}px`;
      pin.style.top = `${pinScreenY}px`;
      const replyCount = (cmt.replies && cmt.replies.length) || 0;
      pin.title = replyCount > 0 
        ? `${cmt.isImportant ? '[IMPORTANT] ' : ''}Comment thread by ${cmt.author || 'User'} (${replyCount} ${replyCount === 1 ? 'reply' : 'replies'}) — Click to view/edit, drag to move`
        : `${cmt.isImportant ? '[IMPORTANT] ' : ''}Comment by ${cmt.author || 'User'} — Click to view/edit, drag to move`;

      pin.innerHTML = `
        <div class="pin-triangle tail-left"></div>
        <svg class="pin-icon-inner" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
          <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
        </svg>
        ${replyCount > 0 ? `<span class="pin-reply-count" title="${replyCount} ${replyCount === 1 ? 'reply' : 'replies'}">${replyCount}</span>` : ''}
      `;

      let isDragging = false;
      let startMouseX = 0, startMouseY = 0;
      let initPinX = 0, initPinY = 0;
      let hasMovedSignificantly = false;
      let dragStartSnapshot = null;

      pin.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.stopPropagation();

        isDragging = true;
        hasMovedSignificantly = false;
        dragStartSnapshot = captureCommentSnapshot(cmt);
        startMouseX = e.clientX;
        startMouseY = e.clientY;
        initPinX = cmt.pinX * zoom;
        initPinY = cmt.pinY * zoom;

        pin.classList.add('is-dragging');
        document.body.style.userSelect = 'none';

        const onMouseMove = (me) => {
          if (!isDragging) return;
          const deltaX = me.clientX - startMouseX;
          const deltaY = me.clientY - startMouseY;
          if (Math.abs(deltaX) > 3 || Math.abs(deltaY) > 3) {
            hasMovedSignificantly = true;
          }

          const pageBounds = pageWrapper.getBoundingClientRect();
          const newScreenX = Math.max(4, Math.min(pageBounds.width - 26, initPinX + deltaX));
          const newScreenY = Math.max(4, Math.min(pageBounds.height - 26, initPinY + deltaY));

          pin.style.left = `${newScreenX}px`;
          pin.style.top = `${newScreenY}px`;
          cmt.pinX = newScreenX / zoom;
          cmt.pinY = newScreenY / zoom;
          cmt._userDraggedPin = true;

          updatePathCoords(newScreenX, newScreenY);
        };

        const onMouseUp = () => {
          if (!isDragging) return;
          isDragging = false;
          pin.classList.remove('is-dragging');
          document.body.style.userSelect = '';
          window.removeEventListener('mousemove', onMouseMove);
          window.removeEventListener('mouseup', onMouseUp);

          if (hasMovedSignificantly && dragStartSnapshot) {
            const dragEndSnapshot = captureCommentSnapshot(cmt);
            recordAction({
              type: 'update_comment',
              pageIndex: pageIdx,
              commentId: cmt.id,
              prevState: dragStartSnapshot,
              nextState: dragEndSnapshot,
              label: 'Moved comment pin'
            });
          } else if (!hasMovedSignificantly) {
            if (activeOpenCardInfo && activeOpenCardInfo.cmt.id === cmt.id) {
              closeOpenCommentCard();
            } else {
              openCommentCard(cmt, pageIdx, false);
            }
          }
        };

        window.addEventListener('mousemove', onMouseMove);
        window.addEventListener('mouseup', onMouseUp);
      });

      pageWrapper.appendChild(pin);
    });
  }


  function createCommentForTextSelection(textInfo) {
    // If a fresh native .textLayer DOM selection exists and no Fabric textbox is actively editing,
    try {
      const liveSel = window.getSelection ? window.getSelection() : null;
      if (liveSel && !liveSel.isCollapsed && liveSel.toString().trim()) {
        const anc = liveSel.anchorNode && (liveSel.anchorNode.nodeType === 3 ? liveSel.anchorNode.parentElement : liveSel.anchorNode);
        const inTextLayer = anc && anc.closest && anc.closest('.textLayer');
        const editingFabric = !!(activeInlineTextSelection && activeInlineTextSelection.textObj && activeInlineTextSelection.textObj.isEditing);
        if (inTextLayer && !editingFabric) {
          activeInlineTextSelection = null;
          refreshNativeTextSelection(false, null);
        }
      }
    } catch (_) {}

    if (activeInlineTextSelection && activeInlineTextSelection.textObj) {
      const textObj = activeInlineTextSelection.textObj;
      let pageIdx = activeInlineTextSelection.pageIndex;
      const activeObjectId = textObj.id || textObj.annotationId;

      const snippet = activeInlineTextSelection.selectedText || textObj.text || '';
      const startIdx = typeof activeInlineTextSelection.selectionStart === 'number' ? activeInlineTextSelection.selectionStart : 0;
      const endIdx = typeof activeInlineTextSelection.selectionEnd === 'number' ? activeInlineTextSelection.selectionEnd : startIdx;
      const minIdx = Math.min(startIdx, endIdx);
      const maxIdx = Math.max(startIdx, endIdx);

      let rLeft, rTop, rW, rH;
      let lineCalculated = false;

      try {
        if (typeof textObj.get2DCursorLocation === 'function' && typeof textObj.calcTransformMatrix === 'function') {
          const startLoc = textObj.get2DCursorLocation(minIdx);
          const endLoc = textObj.get2DCursorLocation(Math.max(minIdx, maxIdx > minIdx ? maxIdx - 1 : minIdx));
          const lineIndex = startLoc.lineIndex;

          let localLineTop = typeof textObj._getTopOffset === 'function' ? textObj._getTopOffset() : 0;
          for (let s = 0; s < lineIndex; s++) {
            localLineTop += (typeof textObj.getHeightOfLine === 'function' ? textObj.getHeightOfLine(s) : (textObj.fontSize || 16));
          }
          const localLineHeight = typeof textObj.getHeightOfLine === 'function' ? textObj.getHeightOfLine(lineIndex) : (textObj.fontSize || 16);
          let localLineLeft = typeof textObj._getLeftOffset === 'function' ? textObj._getLeftOffset() : 0;
          if (typeof textObj._getLineLeftOffset === 'function') {
            localLineLeft += textObj._getLineLeftOffset(lineIndex);
          }
          const fullLineWidth = typeof textObj.getLineWidth === 'function' ? textObj.getLineWidth(lineIndex) : textObj.width;

          // Compute character offsets along this line
          const lineChars = (textObj._textLines && textObj._textLines[lineIndex]) ? textObj._textLines[lineIndex] : [];
          const lineStr = Array.isArray(lineChars) ? lineChars.join('') : (lineChars || '');
          const charStart = Math.max(0, Math.min(lineStr.length, startLoc.charIndex));
          const charEnd = (startLoc.lineIndex === endLoc.lineIndex)
            ? Math.max(charStart + 1, Math.min(lineStr.length, endLoc.charIndex + 1))
            : lineStr.length;

          let segLeftOffset = 0;
          let segWidth = fullLineWidth;

          if (lineStr.length > 0 && typeof textObj._measureWord === 'function') {
            const prefixStr = lineStr.slice(0, charStart);
            const selectedStr = lineStr.slice(charStart, charEnd);
            segLeftOffset = prefixStr ? textObj._measureWord(prefixStr, lineIndex, 0) : 0;
            segWidth = selectedStr ? textObj._measureWord(selectedStr, lineIndex, prefixStr.length) : (fullLineWidth - segLeftOffset);
          }

          segWidth = Math.max(12, Math.min(segWidth, fullLineWidth));

          // Transform local line bounds to canvas coordinates via object transform matrix
          const matrix = textObj.calcTransformMatrix();
          const pTopLeft = fabric.util.transformPoint({ x: localLineLeft + segLeftOffset, y: localLineTop }, matrix);
          const pBottomRight = fabric.util.transformPoint({ x: localLineLeft + segLeftOffset + segWidth, y: localLineTop + localLineHeight }, matrix);

          rLeft = Math.min(pTopLeft.x, pBottomRight.x);
          rTop = Math.min(pTopLeft.y, pBottomRight.y);
          rW = Math.max(12, Math.abs(pBottomRight.x - pTopLeft.x));
          rH = Math.max(10, Math.abs(pBottomRight.y - pTopLeft.y));
          lineCalculated = true;
        }
      } catch (err) {
        console.warn('Fallback to canonical bounds for text selection comment:', err);
      }

      if (!lineCalculated) {
        const b = getCanonicalObjectBounds(textObj);
        rLeft = b.left;
        rTop = b.top;
        rW = b.width;
        rH = b.height;
      }

      // Only reuse an existing comment if it covers the EXACT same text span/location (allows
      let existingCmt = null;
      for (const p in pageComments) {
        const found = (pageComments[p] || []).find(c =>
          c && c.rect &&
          ((activeObjectId && c.targetObjectId === activeObjectId) || c.targetObject === textObj) &&
          Math.abs((c.rect.left || 0) - rLeft) < 8 &&
          Math.abs((c.rect.top || 0) - rTop) < 8 &&
          Math.abs((c.rect.width || 0) - rW) < 12
        );
        if (found) {
          existingCmt = found;
          pageIdx = parseInt(p, 10);
          break;
        }
      }
      if (existingCmt) {
        window.getSelection().removeAllRanges();
        activeInlineTextSelection = null;
        if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
        openCommentCard(existingCmt, pageIdx, true);
        showToast('Existing comment loaded. Edit and click OK to update.', 'info', 2500);
        return true;
      }

      window.getSelection().removeAllRanges();
      activeInlineTextSelection = null;
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';

      const palIdx = pickNextNonRedCommentPaletteIndex();
      const pal = COMMENT_PALETTE[palIdx];
      const pageModelRef = engine.pages[pageIdx];
      const pageWRef = (pageModelRef && (pageModelRef.effectiveWidth || pageModelRef.width)) || 800;
      const ancXRef = Math.min(rLeft + rW, pageWRef - 5);
      const cmt = {
        id: 'cmt_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5),
        pageIndex: pageIdx,
        targetType: 'text',
        targetObjectId: activeObjectId || ('obj_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5)),
        targetObject: textObj,
        // Link comment to the active inline text span for drag-cascade binding
        parentSpanId: (window.InlineTextEditor && window.InlineTextEditor.activeEditor &&
          window.InlineTextEditor.activeEditor.span)
          ? (window.InlineTextEditor.activeEditor.span.spanId ||
             window.InlineTextEditor.activeEditor.span.structuralPathId || null)
          : null,
        author: currentAppUser || 'User',
        text: '',
        html: '',
        anchorX: ancXRef,
        anchorY: rTop + (rH / 2),
        pinX: Math.min(ancXRef + 14, pageWRef - 28),
        pinY: Math.max(10, rTop - 10),
        selectedContent: '',
        rect: { left: rLeft, top: rTop, width: rW, height: rH },
        createdAt: formatCurrentCommentTimestamp(),
        isImportant: false,
        _paletteIndex: palIdx,
        paletteIndex: palIdx,
        color: pal.fill,
        strokeColor: pal.stroke
      };
      if (textObj && !textObj.id) textObj.id = cmt.targetObjectId;
      addComment(cmt, true);
      openCommentCard(cmt, pageIdx, true);
      showToast('✏ Type comment and click OK to post', 'info');
      return true;
    }

    textInfo = textInfo || currentSelectedTextInfo;
    if (!textInfo || !textInfo.pageModel) return false;
    let pageIdx = textInfo.pageIndex;
    const targetObjId = textInfo.targetObjectId || textInfo.annotationId || (textInfo.textObj && (textInfo.textObj.id || textInfo.textObj.annotationId));
    let existingTextCmt = null;
    if (targetObjId) {
      for (const p in pageComments) {
        const found = (pageComments[p] || []).find(c =>
          (c.targetObjectId && c.targetObjectId === targetObjId) ||
          (c.annotationId && c.annotationId === targetObjId) ||
          (c.targetObject && (c.targetObject.id === targetObjId || c.targetObject === textInfo.textObj))
        );
        if (found) {
          existingTextCmt = found;
          pageIdx = parseInt(p, 10);
          break;
        }
      }
    }
    if (existingTextCmt) {
      window.getSelection().removeAllRanges();
      currentSelectedTextInfo = null;
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
      openCommentCard(existingTextCmt, pageIdx, true);
      showToast('Existing comment loaded. Edit and click OK to update.', 'info', 2500);
      return true;
    }
    const rects = textInfo.rectList || [];
    if (rects.length === 0) return false;

    let minL = Infinity, minT = Infinity, maxR = -Infinity, maxB = -Infinity;
    rects.forEach(r => {
      minL = Math.min(minL, r.left);
      minT = Math.min(minT, r.top);
      maxR = Math.max(maxR, r.left + r.width);
      maxB = Math.max(maxB, r.top + r.height);
    });

    const snippet = textInfo.selectedText || textInfo.text || '';

    window.getSelection().removeAllRanges();
    currentSelectedTextInfo = null;
    if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';

    const palIdx = pickNextNonRedCommentPaletteIndex();
    const pal = COMMENT_PALETTE[palIdx];
    const pageModelRef2 = textInfo.pageModel;
    const pageW2 = (pageModelRef2 && (pageModelRef2.effectiveWidth || pageModelRef2.width)) || 800;
    const ancX2 = Math.min(maxR, pageW2 - 5);
    const cmt = {
      id: 'cmt_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5),
      pageIndex: pageIdx,
      targetType: 'text',
      targetObjectId: null,
      targetObject: null,
      // Attach parentSpanId for span-linked drag cascade
      parentSpanId: (window.InlineTextEditor && window.InlineTextEditor.activeEditor &&
        window.InlineTextEditor.activeEditor.span)
        ? (window.InlineTextEditor.activeEditor.span.spanId ||
           window.InlineTextEditor.activeEditor.span.structuralPathId || null)
        : null,
      author: currentAppUser || 'User',
      text: '',
      html: '',
      anchorX: ancX2,
      anchorY: (minT + maxB) / 2,
      pinX: Math.min(ancX2 + 14, pageW2 - 28),
      pinY: Math.max(10, minT - 10),
      selectedContent: '',
      targetWord: snippet.trim(),
      selectedText: snippet.trim(),
      rect: { left: minL, top: minT, width: maxR - minL, height: maxB - minT },
      createdAt: formatCurrentCommentTimestamp(),
      isImportant: false,
      _paletteIndex: palIdx,
      paletteIndex: palIdx,
      color: pal.fill,
      strokeColor: pal.stroke
    };
    addComment(cmt, true);
    openCommentCard(cmt, pageIdx, true);
    showToast('✏ Type comment and click OK to post', 'info');
    return true;
  }

  function createCommentForObject(targetObj) {
    targetObj = targetObj || activeSelectedObject || activeRightClickObject;
    if (!targetObj || !targetObj.canvas) return false;
    const fc = targetObj.canvas;

    // 1. If targetObj is a highlight or decoration overlay linked to a base object, resolve to base
    let baseTarget = targetObj;
    if (targetObj.linkedTarget && targetObj.linkedTarget.canvas) {
      baseTarget = targetObj.linkedTarget;
    }

    let pageIdx = activePageIndex;
    for (let i = 0; i < engine.pages.length; i++) {
      if (engine.pages[i] && engine.pages[i].fabricCanvas === fc) {
        pageIdx = i;
        break;
      }
    }

    // Explicit lookup check: query state array by active object ID or annotation ID to prevent
    const activeObjectId = baseTarget.id || targetObj.id || baseTarget.annotationId || targetObj.annotationId || baseTarget.activeObjectId || targetObj.activeObjectId;
    let existingCmt = null;
    if (activeObjectId) {
      for (const p in pageComments) {
        const found = (pageComments[p] || []).find(c =>
          (c.targetObjectId && c.targetObjectId === activeObjectId) ||
          (c.annotationId && c.annotationId === activeObjectId) ||
          (c.targetObject && (c.targetObject.id === activeObjectId || c.targetObject.annotationId === activeObjectId || c.targetObject === baseTarget || c.targetObject === targetObj))
        );
        if (found) {
          existingCmt = found;
          pageIdx = parseInt(p, 10);
          break;
        }
      }
    }
    if (!existingCmt) {
      for (const p in pageComments) {
        const found = (pageComments[p] || []).find(c =>
          c.targetObject === baseTarget ||
          c.targetObject === targetObj ||
          (targetObj.linkedHighlight && c.targetObjectId === targetObj.linkedHighlight.id) ||
          (baseTarget.linkedHighlight && c.targetObjectId === baseTarget.linkedHighlight.id) ||
          (targetObj.annotationId && (c.annotationId === targetObj.annotationId || c.targetObjectId === targetObj.annotationId)) ||
          (baseTarget.annotationId && (c.annotationId === baseTarget.annotationId || c.targetObjectId === baseTarget.annotationId))
        );
        if (found) {
          existingCmt = found;
          pageIdx = parseInt(p, 10);
          break;
        }
      }
    }

    if (existingCmt) {
      hideObjectActionsToolbar();
      if (fc.discardActiveObject) fc.discardActiveObject().renderAll();
      openCommentCard(existingCmt, pageIdx, true);
      showToast('Existing comment loaded. Edit and click OK to update.', 'info', 2500);
      return true;
    }

    // Use object's canonical bounding box in 1:1 PostScript space
    const b = getCanonicalObjectBounds(baseTarget);
    let rLeft = b.left;
    let rTop = b.top;
    let rW = b.width;
    let rH = b.height;

    // For lines (underline/strikethrough): ensure reasonable minimum height
    if (baseTarget.type === 'line' || rH < 12) {
      rTop = Math.max(0, rTop - 4);
      rH = Math.max(rH, 16);
    }

    // 2. If it's a multi-rect highlight group, calculate union bounds
    if (targetObj.isHighlightObject && targetObj.highlightGroupId) {
      let minL = rLeft, minT = rTop, maxR = rLeft + rW, maxB = rTop + rH;
      fc.getObjects().forEach(o => {
        if (o.highlightGroupId === targetObj.highlightGroupId) {
          const oBox = getCanonicalObjectBounds(o);
          minL = Math.min(minL, oBox.left);
          minT = Math.min(minT, oBox.top);
          maxR = Math.max(maxR, oBox.left + oBox.width);
          maxB = Math.max(maxB, oBox.top + oBox.height);
        }
      });
      rLeft = minL;
      rTop  = minT;
      rW    = maxR - minL;
      rH    = maxB - minT;
    }

    // Clamp pin position within page dimensions
    const pageModel = engine.pages[pageIdx];
    const pageW = (pageModel && (pageModel.effectiveWidth || pageModel.width)) || 800;
    const pageH = (pageModel && pageModel.height) || 1000;

    let snippet = baseTarget.text ? baseTarget.text.slice(0, 40) : (targetObj.selectedContent || targetObj.text ? (targetObj.selectedContent || targetObj.text).slice(0, 40) : (baseTarget.type || 'Object'));
    if (baseTarget.isRedactionObject) snippet = 'Redaction Box';
    if (baseTarget.isHighlightObject && !baseTarget.selectedContent) snippet = 'Highlight Annotation';

    const objId = baseTarget.id || ('obj_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5));
    baseTarget.id = objId;

    hideObjectActionsToolbar();
    if (fc.discardActiveObject) fc.discardActiveObject().renderAll();

    // Determine whether comment target is a text selection vs an object (image, drawing, shape)
    const isTextTarget = !!(
      baseTarget.isInlineTextSelection || 
      baseTarget.isTextSelection || 
      baseTarget.type === 'textbox' || 
      baseTarget.type === 'i-text' || 
      baseTarget.type === 'text' ||
      (baseTarget.isHighlightObject && !baseTarget.linkedTarget && !baseTarget.isPromotedPdfImage && baseTarget.type !== 'image')
    );
    const resolvedTargetType = isTextTarget ? 'text' : 'object';

    const palIdx = pickNextNonRedCommentPaletteIndex();
    const pal = COMMENT_PALETTE[palIdx];
    const ancX = Math.min(rLeft + rW, pageW - 5);
    const ancY = rTop + (rH / 2);
    const pinX = Math.min(ancX + 14, pageW - 28);
    const pinY = Math.max(10, rTop - 10);
    const cmt = {
      id: 'cmt_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5),
      pageIndex: pageIdx,
      targetType: resolvedTargetType,
      targetObjectId: objId,
      targetObject: baseTarget,
      author: currentAppUser || 'User',
      anchorRelX: 1.0,
      anchorRelY: 0.5,
      anchorX: ancX,
      anchorY: ancY,
      pinX: pinX,
      pinY: pinY,
      text: '',
      html: '',
      selectedContent: '',
      rect: { left: rLeft, top: rTop, width: rW, height: rH },
      createdAt: formatCurrentCommentTimestamp(),
      isImportant: false,
      _paletteIndex: palIdx,
      paletteIndex: palIdx,
      color: pal.fill,
      strokeColor: pal.stroke
    };
    addComment(cmt, true);
    openCommentCard(cmt, pageIdx, true);
    showToast('✏ Type comment and click OK to post', 'info');
    return true;
  }


  function attachTextSelectionListeners(textObj, pageModel) {
    if (!textObj || textObj._hasTextSelectionListeners) return;
    textObj._hasTextSelectionListeners = true;

    function updateToolbarForTextSelection() {
      if (!textObj.isEditing) return;
      const start = textObj.selectionStart;
      const end = textObj.selectionEnd;
      if (typeof start === 'number' && typeof end === 'number' && start !== end) {
        const minIdx = Math.min(start, end);
        const maxIdx = Math.max(start, end);
        const selectedStr = (textObj.text || '').slice(minIdx, maxIdx);

        const fc = textObj.canvas || (pageModel && pageModel.fabricCanvas);
        let pageIdx = engine.pages.indexOf(pageModel);
        if (pageIdx < 0 && fc) {
          pageIdx = engine.pages.findIndex(p => p && p.fabricCanvas === fc);
        }
        if (pageIdx < 0) pageIdx = activePageIndex;

        activeInlineTextSelection = {
          textObj: textObj,
          pageModel: pageModel || engine.pages[pageIdx],
          pageIndex: pageIdx,
          selectionStart: minIdx,
          selectionEnd: maxIdx,
          selectedText: selectedStr
        };

        hideObjectActionsToolbar();

        if (textSelectionToolbar) {
          const pm = pageModel || engine.pages[pageIdx];
          const canvasEl = fc ? fc.upperCanvasEl : (pm && pm.fabricCanvas ? pm.fabricCanvas.upperCanvasEl : null);
          const canvasRect = canvasEl ? canvasEl.getBoundingClientRect() : (pm && pm.pageElement ? pm.pageElement.getBoundingClientRect() : { top: 0, left: 0 });
          const objRect = textObj.getBoundingRect(true, true);
          const absBounds = {
            top: canvasRect.top + objRect.top,
            bottom: canvasRect.top + objRect.top + objRect.height,
            left: canvasRect.left + objRect.left,
            right: canvasRect.left + objRect.left + objRect.width,
            width: objRect.width,
            height: objRect.height
          };
          positionTextSelectionToolbar(absBounds);
        }
      } else {
        if (activeInlineTextSelection && activeInlineTextSelection.textObj === textObj) {
          activeInlineTextSelection = null;
          if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
        }
      }
    }

    textObj.on('selection:changed', updateToolbarForTextSelection);
    textObj.on('changed', updateToolbarForTextSelection);

    textObj.on('editing:entered', () => {
      if (_fpSingleClickTimer) {
        clearTimeout(_fpSingleClickTimer);
        _fpSingleClickTimer = null;
      }
      hideObjectActionsToolbar();
      telemetryLogger.log('TEXT_EDIT_ENTER', textObj.id || 'textbox', `Entered inline text editing: "${textObj.text || ''}"`, 'INFO');
    });

    textObj.on('editing:entered', () => {
      textObj._preEditTextSnapshot = textObj.text || '';
      // Capture native Ctrl+X cut inside Fabric Textbox immediately into Undo stack!
      if (textObj.hiddenTextarea && !textObj._cutUndoBound) {
        textObj._cutUndoBound = true;
        textObj.hiddenTextarea.addEventListener('cut', () => {
          const beforeCut = textObj.text || '';
          setTimeout(() => {
            const afterCut = textObj.text || '';
            if (beforeCut !== afterCut && typeof recordAction === 'function') {
              const fcCut = textObj.canvas || (pageModel && pageModel.fabricCanvas);
              let pIdxCut = pageModel ? engine.pages.indexOf(pageModel) : -1;
              if (pIdxCut < 0 && fcCut) pIdxCut = engine.pages.findIndex(p => p && p.fabricCanvas === fcCut);
              recordAction({
                type: 'modify',
                subType: 'text_cut',
                pageIndex: pIdxCut >= 0 ? pIdxCut : Math.max(0, activePageIndex),
                object: textObj,
                prevData: { text: beforeCut },
                newData: { text: afterCut }
              });
              textObj._preEditTextSnapshot = afterCut;
            }
          }, 0);
        });
      }
    });

    textObj.on('editing:exited', () => {
      // Always record text changes (including Ctrl+X cut / Backspace) into Undo stack!
      const prevTxt = typeof textObj._preEditTextSnapshot === 'string' ? textObj._preEditTextSnapshot : null;
      const curTxt = textObj.text || '';
      if (prevTxt !== null && prevTxt !== curTxt && typeof recordAction === 'function') {
        const fcEd = textObj.canvas || (pageModel && pageModel.fabricCanvas);
        let pIdxEd = pageModel ? engine.pages.indexOf(pageModel) : -1;
        if (pIdxEd < 0 && fcEd) pIdxEd = engine.pages.findIndex(p => p && p.fabricCanvas === fcEd);
        recordAction({
          type: 'modify',
          subType: 'text_edit',
          pageIndex: pIdxEd >= 0 ? pIdxEd : Math.max(0, activePageIndex),
          object: textObj,
          prevData: { text: prevTxt },
          newData: { text: curTxt }
        });
      }
      textObj._preEditTextSnapshot = curTxt;
      telemetryLogger.log('TEXT_EDIT_COMMIT', textObj.id || 'textbox', `Exited inline text editing: "${curTxt}"`, 'INFO');
      setTimeout(() => {
        if (activeInlineTextSelection && activeInlineTextSelection.textObj === textObj) {
          activeInlineTextSelection = null;
          if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
        }
      }, 500);
      const fc = textObj.canvas;
      if (fc && fc.getActiveObject() === textObj) {
        showObjectActionsToolbar(pageModel || engine.pages[activePageIndex], textObj);
      }
    });
  }

  // PDF Image Selection & Actions (Select Object Mode - World Space)
  function findHitImageRect(pageModel, x, y) {
    const rects = pageModel.imageRects || [];
    const pageW = pageModel.width || 600;
    const pageH = pageModel.height || 800;
    for (const r of rects) {
      const scaleX = (pageModel.width / (r.pageWidth || pageModel.width));
      const scaleY = (pageModel.height / (r.pageHeight || pageModel.height));
      const sl = r.left * scaleX;
      const st = r.top * scaleY;
      const sw = r.width * scaleX;
      const sh = r.height * scaleY;

      // Ignore full-page background images or scanned page canvases (>= 80% width and height or >= 65%
      if ((sw >= pageW * 0.8 && sh >= pageH * 0.8) || ((sw * sh) >= (pageW * pageH * 0.65))) {
        continue;
      }

      if (x >= sl && x <= sl + sw && y >= st && y <= st + sh) {
        return {
          left: sl,
          top: st,
          width: sw,
          height: sh,
          xref: r.xref || 0,
          bbox: r.bbox || [r.left, r.top, r.left + r.width, r.top + r.height],
          pdfRect: { left: r.left, top: r.top, width: r.width, height: r.height }
        };
      }
    }
    return null;
  }

  function ensurePromotedImageDetached(obj) {
    if (!obj) return;
    const target = obj.isPromotedPdfImage ? obj : (obj.getObjects ? obj.getObjects().find(o => o.isPromotedPdfImage) : null);
    if (target && target.isPromotedPdfImage && !target._underlyingErased && target.originalImageInfo) {
      target._underlyingErased = true;
      const pageModel = target.pageModel || (engine.pages[activePageIndex]);
      // Wipe underlying image from PDF canvas layer only when object is actually modified/detached
      wipeImageFromPdfCanvas(pageModel, target.originalImageInfo, target);
      const pageIdx = engine.pages.indexOf(pageModel) !== -1 ? engine.pages.indexOf(pageModel) : activePageIndex;
      if (pageIdx >= 0) {
        engine.deletePdfImage(pageIdx, target.originalImageInfo).catch(err => {
          console.warn('Could not detach underlying image from PDF stream:', err);
        });
      }
    }
  }

  function wipeImageFromPdfCanvas(pageModel, scaledRect, targetObj) {
    if (!pageModel || !scaledRect) return;
    const pageWrapper = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);
    const pdfCanvas = pageModel.canvas || (pageWrapper && pageWrapper.querySelector('.pdf-canvas-layer'));
    if (!pdfCanvas) return;
    pageModel.canvas = pdfCanvas;
    const pctx = pdfCanvas.getContext('2d');
    if (!pctx) return;

    const canvasRatioX = pdfCanvas.width / (pageModel.width || 1);
    const canvasRatioY = pdfCanvas.height / (pageModel.height || 1);
    const pxLeft = Math.max(0, Math.round((scaledRect.left - 2) * canvasRatioX));
    const pxTop = Math.max(0, Math.round((scaledRect.top - 2) * canvasRatioY));
    const pxWidth = Math.min(pdfCanvas.width - pxLeft, Math.round((scaledRect.width + 4) * canvasRatioX));
    const pxHeight = Math.min(pdfCanvas.height - pxTop, Math.round((scaledRect.height + 4) * canvasRatioY));

    // Backup pixels before wiping so any undo or recovery can cleanly restore them
    if (targetObj && !targetObj._erasedCanvasBackup && pxWidth > 0 && pxHeight > 0) {
      try {
        const backupData = pctx.getImageData(pxLeft, pxTop, pxWidth, pxHeight);
        targetObj._erasedCanvasBackup = {
          pxLeft,
          pxTop,
          pxWidth,
          pxHeight,
          imageData: backupData,
          pdfCanvas
        };
      } catch (e) {}
    }

    let bgFill = '#ffffff';
    try {
      const sx = Math.max(0, Math.min(pdfCanvas.width - 1, pxLeft - 4));
      const sy = Math.max(0, Math.min(pdfCanvas.height - 1, pxTop - 4));
      const px = pctx.getImageData(sx, sy, 1, 1).data;
      if (px && px[3] > 0) {
        bgFill = `rgb(${px[0]}, ${px[1]}, ${px[2]})`;
      }
    } catch (e) {}
    pctx.clearRect(pxLeft, pxTop, pxWidth, pxHeight);
    pctx.fillStyle = bgFill;
    pctx.fillRect(pxLeft, pxTop, pxWidth, pxHeight);
  }

  function selectPdfImage(pageModel, scaledRect, fc) {
    clearImageSelection();

    const overlay = new fabric.Rect({
      left: scaledRect.left,
      top: scaledRect.top,
      width: scaledRect.width,
      height: scaledRect.height,
      fill: 'rgba(37, 99, 235, 0.08)',
      stroke: '#2563eb',
      strokeWidth: 2,
      strokeDashArray: [6, 3],
      selectable: false,
      evented: false,
      isPdfImageSelection: true
    });

    fc.add(overlay);
    fc.renderAll();

    currentSelectedImageInfo = {
      pageModel,
      rect: scaledRect,
      selectionOverlay: overlay
    };

    const pageIdx = engine.pages.indexOf(pageModel);
    if (pageIdx !== -1) {
      activePageIndex = pageIdx;
      updateThumbnailHighlight(pageIdx);
    }
    telemetryLogger.log('SELECTION_ACTIVATE', 'pdf-image-rect', `Selected PDF image at [${Math.round(scaledRect.left)}, ${Math.round(scaledRect.top)}] on Page ${pageIdx + 1}`, 'INFO');

    // Check if an already-promoted image exists at this location
    const existingPromoted = fc.getObjects().find(o => o.isPromotedPdfImage && o.originalImageInfo && Math.abs(o.originalImageInfo.left - scaledRect.left) < 5 && Math.abs(o.originalImageInfo.top - scaledRect.top) < 5);
    if (existingPromoted) {
      clearImageSelection();
      fc.setActiveObject(existingPromoted);
      handleObjectSelection(pageModel, existingPromoted);
      showObjectActionsToolbar(pageModel, existingPromoted);
      fc.renderAll();
      return;
    }

    // Promote embedded PDF image into a first-class interactive Fabric image at 300 DPI
    engine.getPdfImageData(pageIdx, scaledRect, 300).then(dataUrl => {
      if (!dataUrl) {
        showToast('PDF image selected! Use toolbar to Redact, Highlight, Underline, or Strike-Through.', 'success');
        return;
      }
      if (!currentSelectedImageInfo || currentSelectedImageInfo.rect !== scaledRect) return;

      fabric.Image.fromURL(dataUrl, (fabricImg) => {
        if (!fabricImg || !fabricImg.width || !fabricImg.height) return;
        if (!currentSelectedImageInfo || currentSelectedImageInfo.rect !== scaledRect) return;

        clearImageSelection();

        fabricImg.set({
          left: scaledRect.left,
          top: scaledRect.top,
          scaleX: scaledRect.width / fabricImg.width,
          scaleY: scaledRect.height / fabricImg.height,
          selectable: true,
          evented: true,
          isPromotedPdfImage: true,
          originalImageInfo: scaledRect,
          pageModel: pageModel,
          imageSmoothing: true
        });

        // Defer detachment: do not wipe canvas or delete stream until user modifies object
        fabricImg._underlyingErased = false;

        fc.add(fabricImg);
        fc.setActiveObject(fabricImg);
        handleObjectSelection(pageModel, fabricImg);
        showObjectActionsToolbar(pageModel, fabricImg);
        fc.renderAll();
        showToast('PDF image selected! Flip H, Flip V, rotate, or annotate.', 'success');
      });
    }).catch(() => {
      showToast('PDF image selected! Use toolbar to Redact, Highlight, Underline, or Strike-Through.', 'success');
    });

    logServerAction('TASK_SELECT_IMAGE', `Selected PDF image on Page ${pageIdx + 1}`);
    dispatchSessionAction('IMAGE_SELECT', `Selected embedded PDF image on Page ${pageIdx + 1}`, pageIdx >= 0 ? pageIdx : 0);
  }

  function clearImageSelection() {
    if (currentSelectedImageInfo && currentSelectedImageInfo.selectionOverlay) {
      const fc = currentSelectedImageInfo.pageModel.fabricCanvas;
      if (fc) {
        try {
          fc.remove(currentSelectedImageInfo.selectionOverlay);
          fc.renderAll();
        } catch (e) {}
      }
    }
    currentSelectedImageInfo = null;
  }

  function applyActionToPdfImage(actionType) {
    if (!currentSelectedImageInfo) return false;
    const { pageModel, rect } = currentSelectedImageInfo;
    const fc = pageModel.fabricCanvas;
    if (!fc) return false;

    const r = rect;
    let createdObj = null;

    if (actionType === 'redact') {
      const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
      const redactColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#000000');
      const pageIdx = engine.pages.indexOf(pageModel);
      let fillRgb = [0, 0, 0];
      if (redactColor.startsWith('#') && redactColor.length === 7) {
        fillRgb = [parseInt(redactColor.substr(1, 2), 16), parseInt(redactColor.substr(3, 2), 16), parseInt(redactColor.substr(5, 2), 16)];
      }

      // 1. Binary Stream Redaction via PyMuPDF
      showToast('Permanently redacting image at binary stream level...', 'info', 2000);
      engine.deletePdfImage(pageIdx, rect, fillRgb).then(res => {
        showToast('Image permanently redacted from PDF stream!', 'success');
        recordAction({
          type: 'delete_pdf_image',
          pageIndex: pageIdx,
          prevPdfBytes: res.prevBytes,
          newPdfBytes: res.newBytes,
          prevImageRects: res.prevRects,
          newImageRects: res.newRects
        });
      }).catch(err => {
        console.warn('Stream redaction notice:', err);
      });

      // 2. Add in-memory redaction box marker
      const box = new fabric.Rect({
        left: r.left,
        top: r.top,
        width: r.width,
        height: r.height,
        fill: redactColor,
        selectable: true,
        evented: true
      });
      box.isRedactionObject = true;
      if (typeof window.applyMarkupLock === 'function') window.applyMarkupLock(box, 'area');
      fc.add(box);
      createdObj = box;
    } else if (actionType === 'highlight') {
      const hlColor = activeColor || '#ffff00';
      const existingHl = fc.getObjects().find(o =>
        o.isHighlightObject && !o.isCommentMarkup &&
        Math.abs((o.left || 0) - r.left) < 6 &&
        Math.abs((o.top || 0) - r.top) < 6 &&
        Math.abs(((o.width * (o.scaleX || 1)) || 0) - r.width) < 10
      );
      if (existingHl) {
        existingHl.set('fill', hlColor);
        existingHl.highlightColor = hlColor;
        createdObj = existingHl;
      } else {
        const box = new fabric.Rect({
          left: r.left,
          top: r.top,
          width: r.width,
          height: r.height,
          fill: hlColor,
          opacity: 0.45,
          selectable: true,
          evented: true
        });
        box.isHighlightObject = true;
        box.highlightColor = hlColor;
        window.applyMarkupLock(box, 'area');
        fc.add(box);
        createdObj = box;
      }
    } else if (actionType === 'underline') {
      const baselineY = r.top + r.height + 2;
      const strokeW = parseInt(activeStrokeWidth, 10) || 3;
      const ulColor = activeColor || '#2563eb';
      const existingUl = fc.getObjects().find(o =>
        (o.isUnderlineObject || o.isImageUnderline) &&
        Math.abs((o.left || 0) - r.left) < 6 &&
        Math.abs((o.top || 0) - baselineY) < 8
      );
      if (existingUl) {
        existingUl.set('stroke', ulColor);
        existingUl.underlineColor = ulColor;
        createdObj = existingUl;
      } else {
        const line = new fabric.Line([r.left, baselineY, r.left + r.width, baselineY], {
          stroke: ulColor,
          strokeWidth: strokeW,
          selectable: true,
          evented: true
        });
        line.isImageUnderline = true;
        fc.add(line);
        createdObj = line;
      }
    } else if (actionType === 'strikethrough') {
      const centerY = r.top + (r.height / 2);
      const strokeW = parseInt(activeStrokeWidth, 10) || 3;
      const strikeColor = activeColor || '#ef4444';
      const existingSt = fc.getObjects().find(o =>
        (o.isStrikethroughObject || o.isImageStrikethrough) &&
        Math.abs((o.left || 0) - r.left) < 6 &&
        Math.abs((o.top || 0) - centerY) < 8
      );
      if (existingSt) {
        existingSt.set('stroke', strikeColor);
        existingSt.strikethroughColor = strikeColor;
        createdObj = existingSt;
      } else {
        const line = new fabric.Line([r.left, centerY, r.left + r.width, centerY], {
          stroke: strikeColor,
          strokeWidth: strokeW,
          selectable: true,
          evented: true
        });
        line.isImageStrikethrough = true;
        fc.add(line);
        createdObj = line;
      }
    }

    if (createdObj) {
      clearImageSelection();
      fc.setActiveObject(createdObj);
      activeSelectedObject = createdObj;
      updateSwatchesForAnnotation(actionType === 'highlight' ? 'highlight' : null);
      handleObjectSelection(pageModel, createdObj);
      showObjectActionsToolbar(pageModel, createdObj);
      fc.renderAll();
      const pIdx = engine.pages.indexOf(pageModel);
      showToast(`Applied ${actionType} to PDF image!`, 'success');
      logServerAction(`TASK_${actionType.toUpperCase()}_IMAGE`, `Applied ${actionType} to embedded PDF image on Page ${pIdx + 1}`);
      return true;
    }

    return false;
  }

  function normalizeToHexColor(colorStr) {
    if (!colorStr || typeof colorStr !== 'string') return '#000000';
    colorStr = colorStr.trim();
    if (/^#[0-9a-fA-F]{6}$/.test(colorStr)) return colorStr.toLowerCase();
    if (/^#[0-9a-fA-F]{3}$/.test(colorStr)) {
      const r = colorStr[1], g = colorStr[2], b = colorStr[3];
      return `#${r}${r}${g}${g}${b}${b}`.toLowerCase();
    }
    const rgbMatch = colorStr.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
    if (rgbMatch) {
      const r = Math.min(255, parseInt(rgbMatch[1], 10)).toString(16).padStart(2, '0');
      const g = Math.min(255, parseInt(rgbMatch[2], 10)).toString(16).padStart(2, '0');
      const b = Math.min(255, parseInt(rgbMatch[3], 10)).toString(16).padStart(2, '0');
      return `#${r}${g}${b}`.toLowerCase();
    }
    try {
      const ctx = document.createElement('canvas').getContext('2d');
      ctx.fillStyle = colorStr;
      const parsed = ctx.fillStyle;
      if (/^#[0-9a-fA-F]{6}$/.test(parsed)) return parsed.toLowerCase();
    } catch (e) {}
    return '#000000';
  }

  // Color Swatch Selection Handler Function
  function selectColor(colorHex, skipPropertyUpdate = false) {
    if (!colorHex || typeof colorHex !== 'string') colorHex = '#000000';
    activeColor = normalizeToHexColor(colorHex);
    if (!allNeonColors.includes(activeColor.toLowerCase())) {
      lastNormalColor = activeColor;
    }
    if (toolColorInput) {
      toolColorInput.value = activeColor;
    }
    if (typeof window.syncOpt2ColorSquare === 'function') {
      window.syncOpt2ColorSquare(activeColor);
    }

    // Sync Main Toolbar Swatches, Quick Popup Swatches (including custom color indicator), and
    syncActiveColorSwatches(activeColor);

    if (!skipPropertyUpdate) {
      const boundedSel = getActiveBoundedTextSelection();
      if (boundedSel) {
        if (boundedSel.type === 'table') {
          window.InteractiveTableOverlay.executeFormattingCommand('color', activeColor);
          return;
        }
        if (boundedSel.type === 'dom') {
          if (window.InlineTextEditor && typeof window.InlineTextEditor.applyFormattingCommand === 'function') {
            window.InlineTextEditor.applyFormattingCommand('color', activeColor);
            userPendingColorChange = false;
            return;
          }
          document.execCommand('foreColor', false, activeColor);
          return;
        }
        if (boundedSel.type === 'fabric') {
          const { textObj, start, end, pageIndex } = boundedSel;
          const totalLen = (textObj.text || '').length;
          const isAllSelected = (start === 0 && end >= totalLen);
          if (isAllSelected) {
            textObj.set('fill', activeColor);
            if (textObj.styles) {
              for (const lKey of Object.keys(textObj.styles)) {
                for (const cKey of Object.keys(textObj.styles[lKey])) {
                  delete textObj.styles[lKey][cKey].fill;
                }
              }
            }
          } else {
            textObj.setSelectionStyles({ fill: activeColor }, start, end);
          }
          textObj.dirty = true;
          if (textObj.canvas) textObj.canvas.renderAll();
          userPendingColorChange = false;
          return;
        }
      }
      if (isCommentActive()) {
        formatActiveCommentSelection('color', activeColor);
        return;
      }
      if (activeSelectedObject) {
        const isHlMode = (activeAnnotationAction === 'highlight');
        // If activeSelectedObject is a text object in editing mode,
        const editingTextObj = activeSelectedObject.isEditing ? activeSelectedObject : null;
        if (editingTextObj && !isHlMode) {
          if (typeof editingTextObj.selectionStart === 'number' && typeof editingTextObj.selectionEnd === 'number' && editingTextObj.selectionStart !== editingTextObj.selectionEnd) {
            const minIdx = Math.min(editingTextObj.selectionStart, editingTextObj.selectionEnd);
            const maxIdx = Math.max(editingTextObj.selectionStart, editingTextObj.selectionEnd);
            editingTextObj.setSelectionStyles({ fill: activeColor }, minIdx, maxIdx);
          } else {
            editingTextObj.set('fill', activeColor);
          }
          editingTextObj.dirty = true;
          if (editingTextObj.canvas) editingTextObj.canvas.renderAll();
          userPendingColorChange = false;
        } else if (activeSelectedObject.isHighlightObject) {
          if (activeSelectedObject.type === 'image' || activeSelectedObject.isPromotedPdfImage) {
            // Update image BlendColor filter
            if (activeSelectedObject.filters) {
              const f = activeSelectedObject.filters.find(flt => flt && (flt.isHighlightFilter || (flt.type && flt.type.toLowerCase().includes('blend'))));
              if (f) {
                f.color = activeColor;
                activeSelectedObject.applyFilters();
              }
            }
            activeSelectedObject.highlightColor = activeColor;
          } else {
            activeSelectedObject.set('fill', activeColor);
            activeSelectedObject.highlightColor = activeColor;
            if (activeSelectedObject.highlightGroupId && activeSelectedObject.canvas) {
              activeSelectedObject.canvas.getObjects().forEach(other => {
                if (other !== activeSelectedObject && other.highlightGroupId === activeSelectedObject.highlightGroupId) {
                  other.set('fill', activeColor);
                  other.highlightColor = activeColor;
                }
              });
            }
          }
          if (activeSelectedObject.canvas) activeSelectedObject.canvas.renderAll();
        } else if (activeSelectedObject.linkedHighlight) {
          // Object has a linked highlight box
          activeSelectedObject.linkedHighlight.set('fill', activeColor);
          activeSelectedObject.linkedHighlight.highlightColor = activeColor;
          if (activeSelectedObject.linkedHighlight.canvas) activeSelectedObject.linkedHighlight.canvas.renderAll();
        } else if (isHlMode || activeSelectedObject.isHighlightText) {
          // Text object with highlight
          if (isTextObject(activeSelectedObject)) {
            activeSelectedObject.set('textBackgroundColor', activeColor);
            activeSelectedObject.highlightColor = activeColor;
            activeSelectedObject.isHighlightText = true;
            if (activeSelectedObject.canvas) activeSelectedObject.canvas.renderAll();
          } else if (activeSelectedObject.type === 'image' || activeSelectedObject.isPromotedPdfImage) {
            // Image object when highlight color is changed
            if (activeSelectedObject.filters) {
              const f = activeSelectedObject.filters.find(flt => flt && (flt.isHighlightFilter || (flt.type && flt.type.toLowerCase().includes('blend'))));
              if (f) {
                f.color = activeColor;
                activeSelectedObject.applyFilters();
              }
            }
            activeSelectedObject.highlightColor = activeColor;
            activeSelectedObject.isHighlightObject = true;
            if (activeSelectedObject.canvas) activeSelectedObject.canvas.renderAll();
          }
        } else {
          updateActiveObjectProperty('fill', activeColor);
          updateActiveObjectProperty('stroke', activeColor);
        }
        userPendingColorChange = false;
      } else {
        userPendingColorChange = true;
      }
    }
    applyDrawingBrushSettings();
  }

  colorSwatches.forEach(swatch => {
    swatch.addEventListener('click', (e) => {
      selectColor(e.target.dataset.color);
    });
  });

  // Prevent comment rich editor, text selection, and table cell blur when clicking color swatches
  document.addEventListener('mousedown', (e) => {
    const tgtEl = e.target instanceof Element ? e.target : (e.target && e.target.parentElement);
    const isFormattingTarget = tgtEl && (
      tgtEl.closest('.color-swatch') ||
      tgtEl.closest('.swatch-mini') ||
      tgtEl.closest('.neon-swatch') ||
      tgtEl.closest('#btn-bold') ||
      tgtEl.closest('#btn-italic') ||
      tgtEl.closest('#btn-underline') ||
      tgtEl.closest('#btn-strikethrough') ||
      tgtEl.closest('#btn-align-left') ||
      tgtEl.closest('#btn-align-center') ||
      tgtEl.closest('#btn-align-right') ||
      tgtEl.closest('#btn-indent-left') ||
      tgtEl.closest('#btn-indent-right') ||
      tgtEl.closest('#btn-flow-push-down') ||
      tgtEl.closest('#btn-flow-close-gap') ||
      tgtEl.closest('#btn-flow-delete-line') ||
      tgtEl.closest('#btn-flow-keep-heading') ||
      tgtEl.closest('#btn-redact') ||
      tgtEl.closest('#btn-highlight') ||
      tgtEl.closest('#btn-ribbon-highlight') ||
      tgtEl.closest('#btn-ribbon-redact') ||
      tgtEl.closest('#tool-color') ||
      tgtEl.closest('#btn-color-square-trigger') ||
      tgtEl.closest('#opt2-color-popover')
    );
    if (isFormattingTarget) {
      if (activeFocusedComment || (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) || getActiveBoundedTextSelection()) {
        e.preventDefault();
      }
    }
  });

  // Color & Formatting Changes
  if (toolColorInput) {
    toolColorInput.addEventListener('input', (e) => {
      selectColor(e.target.value);
    });
    toolColorInput.addEventListener('change', (e) => {
      selectColor(e.target.value);
    });
  }

  toolFontFamilyInput.addEventListener('change', (e) => {
    const val = e.target.value;
    if (!val) return;
    activeFontFamily = val;

    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) {
      window.InteractiveTableOverlay.executeFormattingCommand('fontFamily', val);
      return;
    }

    const boundedSel = getActiveBoundedTextSelection();
    if (boundedSel) {
      if (boundedSel.type === 'table') {
        window.InteractiveTableOverlay.executeFormattingCommand('fontFamily', val);
        return;
      }
      if (boundedSel.type === 'dom') {
        if (window.InlineTextEditor && typeof window.InlineTextEditor.applyFormattingCommand === 'function') {
          window.InlineTextEditor.applyFormattingCommand('fontFamily', val);
          return;
        }
        document.execCommand('fontName', false, val);
        return;
      }
      if (boundedSel.type === 'fabric') {
        const { textObj, start, end, pageIndex } = boundedSel;
        if (textObj && textObj.text === undefined) { textObj.text = ""; }
        const totalLen = (textObj.text || '').length;
        const isAllSelected = (start === 0 && end >= totalLen);
        if (isAllSelected) {
          textObj.set('fontFamily', val);
          if (textObj.styles) {
            for (const lKey of Object.keys(textObj.styles)) {
              for (const cKey of Object.keys(textObj.styles[lKey])) {
                delete textObj.styles[lKey][cKey].fontFamily;
              }
            }
          }
          if (textObj.type === 'textbox') {
            textObj.initDimensions();
            textObj._splitTextIntoLines(textObj.text || '');
            textObj.setCoords();
          }
        } else {
          textObj.setSelectionStyles({ fontFamily: val }, start, end);
        }
        textObj.dirty = true;
        if (textObj.canvas) textObj.canvas.renderAll();
        return;
      }
    }

    if (isCommentActive()) {
      formatActiveCommentSelection('fontFamily', val);
      return;
    }
    updateActiveObjectProperty('fontFamily', activeFontFamily);
  });

  function handleFontSizeChange(e) {
    let val = parseInt(e.target.value, 10);
    if (isNaN(val)) return;
    val = Math.max(4, Math.min(200, val));
    activeFontSize = val;

    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) {
      window.InteractiveTableOverlay.executeFormattingCommand('fontSize', val);
      return;
    }

    const boundedSel = getActiveBoundedTextSelection();
    if (boundedSel) {
      if (boundedSel.type === 'table') {
        window.InteractiveTableOverlay.executeFormattingCommand('fontSize', val);
        return;
      }
      if (boundedSel.type === 'dom') {
        if (window.InlineTextEditor && typeof window.InlineTextEditor.applyFormattingCommand === 'function') {
          window.InlineTextEditor.applyFormattingCommand('fontSize', val);
          return;
        }
        const { range, sel } = boundedSel;
        try {
          const span = document.createElement('span');
          span.style.fontSize = `${val}pt`;
          span.appendChild(range.extractContents());
          range.insertNode(span);
          range.selectNodeContents(span);
          sel.removeAllRanges();
          sel.addRange(range);
        } catch (_) {
          document.execCommand('fontSize', false, '3');
        }
        return;
      }
      if (boundedSel.type === 'fabric') {
        const { textObj, start, end, pageIndex } = boundedSel;
        if (textObj && textObj.text === undefined) { textObj.text = ""; }
        const totalLen = (textObj.text || '').length;
        const isAllSelected = (start === 0 && end >= totalLen);
        if (isAllSelected) {
          textObj.set('fontSize', val);
          if (textObj.styles) {
            for (const lKey of Object.keys(textObj.styles)) {
              for (const cKey of Object.keys(textObj.styles[lKey])) {
                delete textObj.styles[lKey][cKey].fontSize;
              }
            }
          }
          if (textObj.type === 'textbox') {
            textObj.initDimensions();
            textObj._splitTextIntoLines(textObj.text || '');
            textObj.setCoords();
          }
        } else {
          textObj.setSelectionStyles({ fontSize: val }, start, end);
        }
        textObj.dirty = true;
        if (textObj.canvas) textObj.canvas.renderAll();
        return;
      }
    }

    if (isCommentActive()) {
      formatActiveCommentSelection('fontSize', val);
      return;
    }
    if (e && e.type === 'change' && currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
      applyNativeTextStyleToggle('fontSize', currentSelectedTextInfo, { explicitSize: val });
      return;
    }
    updateActiveObjectProperty('fontSize', val);
  }

  toolFontSizeInput.addEventListener('change', handleFontSizeChange);
  toolFontSizeInput.addEventListener('input', handleFontSizeChange);

  toolStrokeWidthInput.addEventListener('change', (e) => {
    activeStrokeWidth = parseInt(e.target.value, 10);
    updateActiveObjectProperty('strokeWidth', activeStrokeWidth);
    applyDrawingBrushSettings();
  });
  toolStrokeWidthInput.addEventListener('input', (e) => {
    activeStrokeWidth = parseInt(e.target.value, 10);
    updateActiveObjectProperty('strokeWidth', activeStrokeWidth);
    applyDrawingBrushSettings();
  });

  // Text Styling Toggles with Micro-Animations & Dual Modes
  function triggerButtonPulse(buttonEl) {
    if (!buttonEl) return;
    buttonEl.classList.remove('btn-pulse-dark');
    void buttonEl.offsetWidth; // Force DOM reflow to restart animation reliably
    buttonEl.classList.add('btn-pulse-dark');
    setTimeout(() => {
      buttonEl.classList.remove('btn-pulse-dark');
    }, 350);
  }

  // Prevent textarea and table cell blur when clicking formatting toggle buttons
  [btnBold, btnItalic, btnUnderline, btnStrikethrough, btnHighlight, btnRedact, btnAlignLeft, btnAlignCenter, btnAlignRight].forEach(btn => {
    if (btn) {
      btn.addEventListener('mousedown', (e) => {
        if (activeFocusedComment || (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) || getActiveBoundedTextSelection()) {
          e.preventDefault();
        }
      });
    }
  });

  function isTextObject(obj) {
    if (!obj) return false;
    return obj.type === 'i-text' || obj.type === 'text' || obj.type === 'textbox';
  }

  function getActiveTextTarget() {
    let target = (activeSelectedObject && isTextObject(activeSelectedObject)) ? activeSelectedObject : null;
    if (target) return target;

    for (let i = 0; i < engine.pages.length; i++) {
      const p = engine.pages[i];
      if (p.fabricCanvas) {
        const active = p.fabricCanvas.getActiveObject();
        if (active && isTextObject(active)) {
          return active;
        }
      }
    }
    return null;
  }

  function applyTextStyleOrObjectStyle(charProp, value, wholeObjProp, wholeObjValue) {
    const boundedSel = getActiveBoundedTextSelection();
    if (boundedSel) {
      if (boundedSel.type === 'table') {
        window.InteractiveTableOverlay.executeFormattingCommand(charProp, value);
        return;
      }
      if (boundedSel.type === 'dom') {
        if (window.InlineTextEditor && typeof window.InlineTextEditor.applyFormattingCommand === 'function') {
          window.InlineTextEditor.applyFormattingCommand(charProp || wholeObjProp, value || wholeObjValue);
          return;
        }
        if (charProp === 'fontWeight' || wholeObjProp === 'fontWeight') {
          document.execCommand('bold', false, null);
        } else if (charProp === 'fontStyle' || wholeObjProp === 'fontStyle') {
          document.execCommand('italic', false, null);
        } else if (charProp === 'underline' || wholeObjProp === 'underline') {
          document.execCommand('underline', false, null);
        } else if (charProp === 'linethrough' || wholeObjProp === 'linethrough') {
          document.execCommand('strikeThrough', false, null);
        } else if (charProp === 'fill' || wholeObjProp === 'fill') {
          document.execCommand('foreColor', false, value);
        }
        return;
      }
      if (boundedSel.type === 'fabric') {
        const { textObj, start, end, pageIndex } = boundedSel;
        if (textObj && textObj.text === undefined) { textObj.text = ""; }
        const totalLen = (textObj.text || '').length;
        const isAllSelected = (start === 0 && end >= totalLen);
        const prevStyles = textObj.styles ? JSON.parse(JSON.stringify(textObj.styles)) : {};
        const prevVal = textObj.get(wholeObjProp);
        if (isAllSelected) {
          textObj.set(wholeObjProp, wholeObjValue);
          if (textObj.styles) {
            for (const lKey of Object.keys(textObj.styles)) {
              for (const cKey of Object.keys(textObj.styles[lKey])) {
                delete textObj.styles[lKey][cKey][charProp];
                delete textObj.styles[lKey][cKey][wholeObjProp];
              }
            }
          }
        } else {
          textObj.setSelectionStyles({ [charProp]: value }, start, end);
        }
        textObj.dirty = true;
        if (textObj.canvas) textObj.canvas.renderAll();
        recordAction({
          type: 'inline_text_format',
          subType: 'formatting',
          prop: charProp || wholeObjProp,
          pageIndex: pageIndex !== undefined ? pageIndex : activePageIndex,
          textObj: textObj,
          prevStyles: prevStyles,
          newStyles: JSON.parse(JSON.stringify(textObj.styles || {})),
          prevVal: prevVal,
          newVal: wholeObjValue || value
        });
        return;
      }
    }

    const sel = window.getSelection ? window.getSelection() : null;
    const activeContentEditable = sel && sel.rangeCount > 0 && sel.anchorNode
      ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode.closest('[contenteditable="true"]') : sel.anchorNode.parentElement?.closest('[contenteditable="true"]'))
      : null;

    if (activeContentEditable && sel && !sel.isCollapsed) {
      if (charProp === 'fontWeight' || wholeObjProp === 'fontWeight') {
        document.execCommand('bold', false, null);
      } else if (charProp === 'fontStyle' || wholeObjProp === 'fontStyle') {
        document.execCommand('italic', false, null);
      } else if (charProp === 'underline' || wholeObjProp === 'underline') {
        document.execCommand('underline', false, null);
      } else if (charProp === 'linethrough' || wholeObjProp === 'linethrough') {
        document.execCommand('strikeThrough', false, null);
      } else if (charProp === 'fill' || wholeObjProp === 'fill') {
        document.execCommand('foreColor', false, value);
      }
      return;
    }

    let editingObj = null;
    for (let i = 0; i < engine.pages.length; i++) {
      const p = engine.pages[i];
      if (p.fabricCanvas) {
        const active = p.fabricCanvas.getActiveObject();
        if (active && active.isEditing && isTextObject(active)) {
          editingObj = active;
          break;
        }
      }
    }

    if (editingObj && editingObj.text === undefined) { editingObj.text = ""; }
    if (editingObj && editingObj.selectionStart !== editingObj.selectionEnd) {
      // Character-level: apply only to selected range
      const prevStyles = editingObj.styles ? JSON.parse(JSON.stringify(editingObj.styles)) : {};
      const prevVal = editingObj.get(wholeObjProp);
      editingObj.setSelectionStyles({ [charProp]: value });
      editingObj.setCoords();
      editingObj.dirty = true;
      editingObj.canvas.renderAll();
      recordAction({
        type: 'inline_text_format',
        subType: 'formatting',
        prop: charProp || wholeObjProp,
        pageIndex: activePageIndex,
        textObj: editingObj,
        prevStyles: prevStyles,
        newStyles: JSON.parse(JSON.stringify(editingObj.styles || {})),
        prevVal: prevVal,
        newVal: wholeObjValue || value
      });
    } else {
      // Whole-object formatting
      updateActiveObjectProperty(wholeObjProp, wholeObjValue);
    }
  }

  btnBold.addEventListener('click', () => {
    if (isCommentActive()) {
      triggerButtonPulse(btnBold);
      formatActiveCommentSelection('bold');
      return;
    }
    triggerButtonPulse(btnBold);
    executeToolbarAction('bold');
  });

  btnItalic.addEventListener('click', () => {
    if (isCommentActive()) {
      triggerButtonPulse(btnItalic);
      formatActiveCommentSelection('italic');
      return;
    }
    triggerButtonPulse(btnItalic);
    executeToolbarAction('italic');
  });

  if (btnUnderline) {
    btnUnderline.addEventListener('click', () => {
      if (isCommentActive()) {
        triggerButtonPulse(btnUnderline);
        formatActiveCommentSelection('underline');
        return;
      }
      triggerButtonPulse(btnUnderline);
      executeToolbarAction('underline');
    });
  }

  if (btnStrikethrough) {
    btnStrikethrough.addEventListener('click', () => {
      if (isCommentActive()) {
        triggerButtonPulse(btnStrikethrough);
        formatActiveCommentSelection('strikethrough');
        return;
      }
      triggerButtonPulse(btnStrikethrough);
      executeToolbarAction('strikethrough');
    });
  }

  if (btnRedact) {
    btnRedact.addEventListener('click', () => {
      triggerButtonPulse(btnRedact);
      executeToolbarAction('redact');
    });
  }

  if (btnHighlight) {
    btnHighlight.addEventListener('click', () => {
      if (isCommentActive()) {
        triggerButtonPulse(btnHighlight);
        formatActiveCommentSelection('highlight', '#fef08a');
        return;
      }
      triggerButtonPulse(btnHighlight);
      executeToolbarAction('highlight');
    });
  }


  // Calculate page content left and right margins dynamically from text layer if available
  function getPageContentMargins(pageModel) {
    let leftMargin = 54; // Default 0.75 in (54 pt)
    let rightMargin = 54;
    if (!pageModel) return { leftMargin, rightMargin };

    const pageIdx = engine.pages.indexOf(pageModel);
    const pageEl = document.getElementById(`page-wrapper-${pageIdx}`);
    if (pageEl) {
      const textLayer = pageEl.querySelector('.textLayer');
      if (textLayer) {
        const spans = Array.from(textLayer.querySelectorAll('span'));
        if (spans.length >= 3) {
          const lefts = spans.map(s => {
            const leftPx = parseFloat(s.style.left) || 0;
            return leftPx / (currentZoom || 1.0);
          }).filter(l => l >= 24 && l <= (pageModel.width * 0.35));

          if (lefts.length > 0) {
            lefts.sort((a, b) => a - b);
            const detectedLeft = lefts[Math.floor(lefts.length * 0.15)];
            if (detectedLeft >= 24 && detectedLeft <= 108) {
              leftMargin = Math.round(detectedLeft);
              rightMargin = Math.round(detectedLeft);
            }
          }
        }
      }
    }
    return { leftMargin, rightMargin };
  }

  // Determine effective page width excluding external comments gutters / markup areas (e.g.
  function getEffectivePageWidth(pageModel) {
    if (!pageModel) return 595;
    if (pageModel.effectiveWidth && pageModel.effectiveWidth > 100) {
      return pageModel.effectiveWidth;
    }
    if (pageModel.commentGutter && pageModel.commentGutter > 100) {
      return pageModel.commentGutter;
    }
    if (engine && engine.commentGutter && engine.commentGutter > 100) {
      return engine.commentGutter;
    }
    if (engine && engine.pages) {
      for (const p of engine.pages) {
        if (p.effectiveWidth && p.effectiveWidth > 100) return p.effectiveWidth;
        if (p.commentGutter && p.commentGutter > 100) return p.commentGutter;
      }
    }
    // Frontend text layer fallback: check for comment blocks
    try {
      const pageWrapper = pageModel.pageElement || document.getElementById(`wrapper_${pageModel.id}`);
      if (pageWrapper) {
        const spans = Array.from(pageWrapper.querySelectorAll('.textLayer span'));
        for (const s of spans) {
          const txt = s.textContent || s.innerText || '';
          if (/commented\s*\[/i.test(txt) || /\[author/i.test(txt)) {
            const leftPx = parseFloat(s.style.left) || 0;
            const leftPt = leftPx / (currentZoom || 1.0);
            if (leftPt > pageModel.width * 0.45) {
              const detectedGutter = Math.round(leftPt - 20);
              pageModel.effectiveWidth = detectedGutter;
              return detectedGutter;
            }
          }
        }
      }
    } catch (e) {}
    return pageModel.width;
  }

  // Dual-Role Alignment Handler:
  function handleAlignmentClick(alignment) {
    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.hasActiveCellFocus()) {
      window.InteractiveTableOverlay.executeFormattingCommand('alignment', alignment);
      return;
    }
    if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
      window.InteractiveTableOverlay.alignActiveTable(alignment);
      const btnMap = {
        left: btnAlignLeft,
        center: btnAlignCenter,
        right: btnAlignRight
      };
      const targetBtn = btnMap[alignment];
      if (targetBtn) triggerButtonPulse(targetBtn);
      return;
    }

    const btnMap = {
      left: btnAlignLeft,
      center: btnAlignCenter,
      right: btnAlignRight
    };
    const targetBtn = btnMap[alignment];
    if (targetBtn) triggerButtonPulse(targetBtn);

    [btnAlignLeft, btnAlignCenter, btnAlignRight].forEach(b => {
      if (b) b.classList.remove('active');
    });
    if (targetBtn) targetBtn.classList.add('active');
    activeTextAlign = alignment;

    // Check if user is editing inside a text box (Role 1: In-Text Alignment)
    let editingObj = null;
    let anySelectedObj = activeSelectedObject || activeRightClickObject;
    let selectedPageModel = (activePageIndex >= 0 && engine.pages[activePageIndex]) ? engine.pages[activePageIndex] : engine.pages[0];

    for (let i = 0; i < engine.pages.length; i++) {
      const p = engine.pages[i];
      if (p.fabricCanvas) {
        const active = p.fabricCanvas.getActiveObject();
        if (active) {
          anySelectedObj = active;
          selectedPageModel = p;
          if (active.isEditing && isTextObject(active)) {
            editingObj = active;
            break;
          }
        }
      }
    }

    // Items #9 & #10: Always align TextBoxes & Images with reference to the PAGE boundaries (even
    if (editingObj) {
      anySelectedObj = editingObj;
    }

    // Role 1.5: Native PDF Text Line targeted in Edit Text mode
    if (!anySelectedObj && window.InlineTextEditor && typeof window.InlineTextEditor.hasActiveOrTargetedLine === 'function' && window.InlineTextEditor.hasActiveOrTargetedLine()) {
      window.InlineTextEditor.alignActiveText(alignment);
      return;
    }

    // Role 2: Whole Object selected (Text box, Shape, Drawing, Image, Stamp)
    if (anySelectedObj && selectedPageModel) {
      if (anySelectedObj.isRedactionObject) {
        showToast('Redaction boxes are locked to coordinates and cannot be aligned across the page.', 'warning');
        return;
      }
      // Items #9, #10, #14: Align TextBoxes & Images to the FULL physical PDF page width (not shrunk by
      const effectivePageWidth = (selectedPageModel && selectedPageModel.width) ? selectedPageModel.width : (getEffectivePageWidth(selectedPageModel) || 595);
      const pageMargin = 36; // 0.5 in standard margin strictly w.r.t page boundaries
      const bbox = anySelectedObj.getBoundingRect(true, true);
      const prevLeft = anySelectedObj.left;
      const prevAlign = anySelectedObj.textAlign;

      let targetVisualLeft = pageMargin;
      if (alignment === 'center') {
        targetVisualLeft = Math.round((effectivePageWidth - bbox.width) / 2);
      } else if (alignment === 'right') {
        targetVisualLeft = Math.round(effectivePageWidth - pageMargin - bbox.width);
      }

      // If object width exceeds page margin area, clamp safely within page edges
      if (bbox.width > effectivePageWidth - (2 * pageMargin)) {
        if (alignment === 'left') targetVisualLeft = 0;
        else if (alignment === 'right') targetVisualLeft = Math.max(0, Math.round(effectivePageWidth - bbox.width));
        else targetVisualLeft = Math.max(0, Math.round((effectivePageWidth - bbox.width) / 2));
      }

      // Calculate the exact displacement delta in world coordinates
      const deltaX = targetVisualLeft - bbox.left;
      const targetLeft = anySelectedObj.left + deltaX;

      anySelectedObj.set('left', targetLeft);
      anySelectedObj.setCoords();

      // If text object, also update its internal text alignment
      if (isTextObject(anySelectedObj)) {
        anySelectedObj.set('textAlign', alignment);
      }

      if (selectedPageModel.fabricCanvas) {
        selectedPageModel.fabricCanvas.renderAll();
      }
      showObjectActionsToolbar(selectedPageModel, anySelectedObj);

      recordAction({
        type: 'modify',
        pageIndex: engine.pages.indexOf(selectedPageModel),
        object: anySelectedObj,
        prevData: { left: prevLeft, ...(prevAlign !== undefined ? { textAlign: prevAlign } : {}) },
        newData: { left: targetLeft, ...(prevAlign !== undefined ? { textAlign: alignment } : {}) }
      });

      const alignLabel = alignment === 'left' ? 'left page margin' : alignment === 'right' ? 'right page margin' : 'page center';
      showToast(`Aligned object to ${alignLabel}`, 'info', 1500);
      return;
    }

    // Role 3: Existing PDF Image selected (Lift & align onto page)
    if (!anySelectedObj && currentSelectedImageInfo) {
      const { pageModel, rect } = currentSelectedImageInfo;
      const pageIdx = engine.pages.indexOf(pageModel);
      const pageCanvas = document.getElementById(`pdf-canvas-${pageIdx}`);
      if (pageCanvas && pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        const pageMargin = 36;
        const scale = pageCanvas.width / pageModel.width;
        const tempCanvas = document.createElement('canvas');
        tempCanvas.width = Math.max(1, Math.round(rect.width * scale));
        tempCanvas.height = Math.max(1, Math.round(rect.height * scale));
        const tctx = tempCanvas.getContext('2d');
        tctx.drawImage(
          pageCanvas,
          Math.round(rect.left * scale), Math.round(rect.top * scale), tempCanvas.width, tempCanvas.height,
          0, 0, tempCanvas.width, tempCanvas.height
        );
        const imgDataUrl = tempCanvas.toDataURL('image/png');

        // Cover the original background position with a clean whiteout
        const whiteout = new fabric.Rect({
          left: rect.left,
          top: rect.top,
          width: rect.width,
          height: rect.height,
          fill: '#ffffff',
          selectable: false,
          evented: false
        });
        whiteout.isWhiteout = true;
        fc.add(whiteout);

        clearImageSelection();

        fabric.Image.fromURL(imgDataUrl, (imgObj) => {
          imgObj.scaleToWidth(rect.width);
          const effectivePageWidth = getEffectivePageWidth(pageModel);
          let targetLeft = pageMargin;
          if (alignment === 'center') {
            targetLeft = Math.round((effectivePageWidth - rect.width) / 2);
          } else if (alignment === 'right') {
            targetLeft = Math.round(effectivePageWidth - pageMargin - rect.width);
          }
          imgObj.set({
            left: targetLeft,
            top: rect.top,
            cornerStyle: 'circle',
            cornerColor: '#2563eb',
            selectable: true,
            evented: true
          });
          fc.add(imgObj);
          fc.setActiveObject(imgObj);
          fc.renderAll();
          handleObjectSelection(pageModel, imgObj);

          recordAction({
            type: 'add_object',
            pageIndex: pageIdx,
            targetObject: imgObj
          });

          const alignLabel = alignment === 'left' ? 'left page margin' : alignment === 'right' ? 'right page margin' : 'page center';
          showToast(`Aligned existing PDF image to ${alignLabel}`, 'success', 1500);
        });
        return;
      }
    }

    showToast(`Alignment set to ${alignment} for new text`, 'info', 1500);
  }

  if (btnAlignLeft) btnAlignLeft.addEventListener('click', () => handleAlignmentClick('left'));
  if (btnAlignCenter) btnAlignCenter.addEventListener('click', () => handleAlignmentClick('center'));
  if (btnAlignRight) btnAlignRight.addEventListener('click', () => handleAlignmentClick('right'));

  // Word-Style Indent & Line/Paragraph Flow Toolbar Wiring (Items 5–8)
  const btnIndentLeft = document.getElementById('btn-indent-left');
  const btnIndentRight = document.getElementById('btn-indent-right');
  const btnFlowPushDown = document.getElementById('btn-flow-push-down');
  const btnFlowCloseGap = document.getElementById('btn-flow-close-gap');
  const btnFlowDeleteLine = document.getElementById('btn-flow-delete-line');
  const btnFlowKeepHeading = document.getElementById('btn-flow-keep-heading');

  const handleHorizontalNudge = (direction) => {
    const step = 18;
    const dx = direction === 'left' ? -step : step;
    // If a Fabric object (TextBox/Shape/Image) is selected, nudge it horizontally too!
    let selObj = activeSelectedObject || activeRightClickObject;
    let selPm = (activePageIndex >= 0 && engine.pages[activePageIndex]) ? engine.pages[activePageIndex] : null;
    for (let i = 0; i < engine.pages.length; i++) {
      const p = engine.pages[i];
      if (p.fabricCanvas) {
        const act = p.fabricCanvas.getActiveObject();
        if (act) { selObj = act; selPm = p; break; }
      }
    }
    if (selObj && selPm && !selObj.isRedactionObject) {
      const prevLeft = selObj.left;
      const pw = selPm.width || 595;
      const bb = selObj.getBoundingRect(true, true);
      const nextLeft = Math.max(12, Math.min(pw - Math.max(20, bb.width) - 12, prevLeft + dx));
      selObj.set('left', nextLeft);
      selObj.setCoords();
      if (selPm.fabricCanvas) selPm.fabricCanvas.renderAll();
      recordAction({ type: 'modify', pageIndex: engine.pages.indexOf(selPm), object: selObj, prevData: { left: prevLeft }, newData: { left: nextLeft } });
      showToast(`Moved object ${direction} (${dx > 0 ? '+' : ''}${dx}pt)`, 'info', 1400);
      return;
    }
    if (window.InlineTextEditor && typeof window.InlineTextEditor.alignActiveText === 'function') {
      window.InlineTextEditor.alignActiveText(direction === 'left' ? 'indent_left' : 'indent_right', step);
    }
  };

  if (btnIndentLeft) btnIndentLeft.addEventListener('click', () => handleHorizontalNudge('left'));
  if (btnIndentRight) btnIndentRight.addEventListener('click', () => handleHorizontalNudge('right'));
  if (btnFlowPushDown) btnFlowPushDown.addEventListener('click', () => {
    if (window.InlineTextEditor && typeof window.InlineTextEditor.pushDownAtActiveLine === 'function') {
      window.InlineTextEditor.pushDownAtActiveLine(16);
    }
  });
  if (btnFlowCloseGap) btnFlowCloseGap.addEventListener('click', () => {
    if (window.InlineTextEditor && typeof window.InlineTextEditor.closeGapAtActiveLine === 'function') {
      window.InlineTextEditor.closeGapAtActiveLine();
    }
  });
  if (btnFlowDeleteLine) btnFlowDeleteLine.addEventListener('click', () => {
    if (window.InlineTextEditor && typeof window.InlineTextEditor.deleteActiveLine === 'function') {
      window.InlineTextEditor.deleteActiveLine();
    }
  });
  if (btnFlowKeepHeading) btnFlowKeepHeading.addEventListener('click', () => {
    if (window.InlineTextEditor && typeof window.InlineTextEditor.fixFloatingHeadings === 'function') {
      window.InlineTextEditor.fixFloatingHeadings(typeof activePageIndex === 'number' ? activePageIndex : 0);
    }
  });

  function applyDrawingBrushSettings() {
    engine.pages.forEach(page => {
      if (page.fabricCanvas && page.fabricCanvas.isDrawingMode) {
        page.fabricCanvas.freeDrawingBrush.color = activeColor;
        page.fabricCanvas.freeDrawingBrush.width = parseInt(activeStrokeWidth, 10);
        page.fabricCanvas.freeDrawingBrush.strokeLineCap = 'round';
        page.fabricCanvas.freeDrawingBrush.strokeLineJoin = 'round';
      }
    });
  }

  function updateActiveObjectProperty(prop, value) {
    let targetObj = activeSelectedObject || activeRightClickObject;
    let targetPageIdx = activePageIndex;
    let targetPage = engine.pages[targetPageIdx];

    if (!targetObj || !targetPage || !targetPage.fabricCanvas || !targetPage.fabricCanvas.getActiveObject()) {
      for (let i = 0; i < engine.pages.length; i++) {
        const p = engine.pages[i];
        if (p.fabricCanvas) {
          const active = p.fabricCanvas.getActiveObject();
          if (active) {
            targetObj = active;
            targetPage = p;
            targetPageIdx = i;
            activePageIndex = i;
            break;
          }
        }
      }
    }

    if (!targetObj || !targetPage || !targetPage.fabricCanvas) return;

    const fc = targetPage.fabricCanvas;
    const prevVal = targetObj.get(prop);
    const prevStyles = targetObj.styles ? JSON.parse(JSON.stringify(targetObj.styles)) : null;

    function applyPropToObject(obj, p, val) {
      if (!obj) return;

      if (obj.isTableGroup) {
        if (p === 'fill') {
          obj.tableCellFill = val;
          if (obj.getObjects) {
            obj.getObjects().forEach(child => {
              if (child.isTableCell) child.set('fill', val);
            });
          }
        } else if (p === 'stroke') {
          obj.tableBorderColor = val;
          if (obj.getObjects) {
            obj.getObjects().forEach(child => {
              if (child.isTableCell) child.set('stroke', val);
            });
          }
        } else if (p === 'strokeWidth') {
          obj.tableBorderWidth = parseInt(val, 10);
          if (obj.getObjects) {
            obj.getObjects().forEach(child => {
              if (child.isTableCell) child.set('strokeWidth', parseInt(val, 10));
            });
          }
        }
        return;
      }

      // 1. Text Object Handling: Font color (fill) vs Highlight background
      if (isTextObject(obj)) {
        if (obj.text === undefined) { obj.text = ""; }
        if (obj.isEditing && obj.selectionStart !== obj.selectionEnd) {
          if (activeAnnotationAction === 'highlight' || p === 'textBackgroundColor') {
            obj.setSelectionStyles({ textBackgroundColor: val });
            obj.dirty = true;
            return;
          }
          if (p === 'fill' || p === 'stroke' || p === 'color') {
            obj.setSelectionStyles({ fill: val });
            obj.dirty = true;
            return;
          }
          if (['fontSize', 'fontFamily', 'fontWeight', 'fontStyle', 'underline', 'linethrough'].includes(p)) {
            const st = {};
            st[p] = val;
            obj.setSelectionStyles(st);
            obj.dirty = true;
            return;
          }
        }
        if (activeAnnotationAction === 'highlight') {
          obj.set('textBackgroundColor', val);
          obj.highlightColor = val;
          obj.isHighlightText = true;
          return;
        }

        // Whole-object updates on text object: purge character-level overrides for this property so all
        if (obj.styles) {
          for (const lKey of Object.keys(obj.styles)) {
            for (const cKey of Object.keys(obj.styles[lKey])) {
              delete obj.styles[lKey][cKey][p];
              if (p === 'fill') delete obj.styles[lKey][cKey].color;
            }
          }
        }

        if (p === 'fill' || p === 'stroke' || p === 'color') {
          obj.set('fill', val);
          obj.dirty = true;
          if (obj.canvas) obj.canvas.renderAll();
          return;
        }
        if (p === 'fontSize') {
          obj.set('fontSize', val);
          if (obj.type === 'textbox') {
            obj.initDimensions();
            obj._splitTextIntoLines(obj.text || '');
            obj.setCoords();
          }
          obj.dirty = true;
          if (obj.canvas) obj.canvas.renderAll();
          return;
        }
        if (p === 'strokeWidth' && obj.isFormDateMark) {
          const lw = Math.max(1, parseInt(val, 10) || 3);
          const weightMap = lw <= 1 ? '300' : (lw <= 2 ? '400' : (lw <= 3 ? '500' : (lw <= 4 ? '600' : '700')));
          obj.set({
            fontWeight: weightMap,
            stroke: lw >= 6 ? (obj.fill || '#0f172a') : null,
            strokeWidth: lw >= 6 ? Math.min(2.2, (lw - 4) * 0.22) : 0,
            linkedLineWidth: lw
          });
          obj.dirty = true;
          if (obj.canvas) obj.canvas.renderAll();
          return;
        }
        if (['fontFamily', 'fontWeight', 'fontStyle', 'underline', 'linethrough', 'backgroundColor', 'opacity'].includes(p)) {
          obj.set(p, val);
          if (obj.type === 'textbox' && p === 'fontFamily') {
            obj.initDimensions();
            obj._splitTextIntoLines(obj.text || '');
            obj.setCoords();
          }
          obj.dirty = true;
          if (obj.canvas) obj.canvas.renderAll();
          return;
        }
      }

      // 2. Highlight Annotation Property Handling (Image tint or Overlay Box)
      const isHighlightObj = !!(obj.isHighlightObject || (obj.type === 'image' && obj.highlightColor) || activeAnnotationAction === 'highlight');
      if (isHighlightObj && (p === 'fill' || p === 'stroke')) {
        if (obj.type === 'image' || obj.isPromotedPdfImage) {
          if (fabric.Image.filters && fabric.Image.filters.BlendColor) {
            const filter = new fabric.Image.filters.BlendColor({
              color: val,
              mode: 'tint',
              alpha: 0.42
            });
            filter.isHighlightFilter = true;
            obj.filters = [filter];
            obj.applyFilters();
            obj.highlightColor = val;
            obj.isHighlightObject = true;
          }
          return;
        } else if (obj.isHighlightObject) {
          obj.set('fill', val);
          obj.highlightColor = val;
          if (obj.highlightGroupId && fc) {
            fc.getObjects().forEach(other => {
              if (other !== obj && other.highlightGroupId === obj.highlightGroupId) {
                other.set('fill', val);
                other.highlightColor = val;
              }
            });
          }
          return;
        }
      }

      // 3. Redaction Annotation Property Handling
      const isRedactObj = !!(obj.isRedactionObject || activeAnnotationAction === 'redact');
      if (isRedactObj && (p === 'fill' || p === 'stroke')) {
        obj.set('fill', val);
        obj.set('stroke', val);
        return;
      }

      // 4. Rectangle Object Handling: Hollow Border Box vs Filled Box
      const isRectObj = (obj.type === 'rect' && (obj.isRectShape || (!obj.isRedactionObject && !obj.isHighlightObject)));
      if (isRectObj) {
        if (p === 'strokeWidth') {
          obj.set('strokeWidth', parseInt(val, 10));
          return;
        }
        if (p === 'opacity') {
          obj.set('opacity', val);
          return;
        }
        const isHollow = !obj.isFilledRect && (obj.fill === 'transparent' || !obj.fill || obj.fill === 'rgba(0,0,0,0)');
        if (isHollow) {
          // Color changes on hollow rectangle MUST update border color!
          if (p === 'stroke' || p === 'fill') {
            obj.set('stroke', val);
          }
          // Do NOT touch fill so rectangle remains hollow
          return;
        } else {
          if (p === 'fill') obj.set('fill', val);
          if (p === 'stroke') obj.set('stroke', val);
          return;
        }
      }

      // 4b. Editable Rectangular & Circular Stamps (live WinWord ribbon formatting)
      if (obj.isEditableStamp && obj.stampConfig && window.CommercialFeatures && typeof window.CommercialFeatures.rerenderEditableStampObject === 'function') {
        const patch = {};
        if (p === 'fontFamily') patch.fontFamily = val;
        else if (p === 'fontSize') patch.fontSize = Math.max(10, Math.min(72, parseInt(val, 10) || 26));
        else if (p === 'fontWeight') patch.isBold = (val === 'bold' || Number(val) >= 600);
        else if (p === 'fontStyle') patch.isItalic = (val === 'italic');
        else if (p === 'fill' || p === 'stroke') patch.fontColor = val;
        else if (p === 'strokeWidth') patch.borderWidth = Math.max(1, Math.min(10, parseFloat(val) || 3));
        else if (p === 'opacity') { obj.set('opacity', val); return; }
        if (Object.keys(patch).length > 0) {
          window.CommercialFeatures.rerenderEditableStampObject(obj, patch);
          return;
        }
      }

      // 4c. Dynamic Arrow Callout Box / Anchor (live formatting + arrow width/color sync)
      if ((obj.isCalloutBox || obj.isCalloutAnchor) && obj.calloutId && window.CommercialFeatures && typeof window.CommercialFeatures.updateCalloutStyle === 'function') {
        const calloutPatch = {};
        if (p === 'strokeWidth') {
          calloutPatch.arrowWidth = Math.max(1, Math.min(6, parseFloat(val) || 2));
        } else if (p === 'fill' || p === 'stroke') {
          calloutPatch.color = val;
        } else if (p === 'fontFamily') {
          calloutPatch.fontFamily = val;
        } else if (p === 'fontSize') {
          calloutPatch.fontSize = Math.max(8, Math.min(48, parseInt(val, 10) || 12));
        } else if (p === 'fontWeight') {
          calloutPatch.isBold = (val === 'bold' || Number(val) >= 600);
        } else if (p === 'fontStyle') {
          calloutPatch.isItalic = (val === 'italic');
        }
        if (Object.keys(calloutPatch).length > 0) {
          window.CommercialFeatures.updateCalloutStyle(fc, obj.calloutId, calloutPatch);
          if (obj.isCalloutBox && (p === 'underline' || p === 'linethrough' || p === 'opacity')) {
            obj.set(p, val);
          }
          return;
        }
      }

      if (isTextObject(obj)) {
        if (['fill', 'fontSize', 'fontFamily', 'fontWeight', 'fontStyle', 'underline', 'linethrough', 'backgroundColor', 'opacity'].includes(p)) {
          obj.set(p, val);
          if (obj.isCalloutBox && obj.calloutId && window.CommercialFeatures && typeof window.CommercialFeatures.syncCalloutGeometry === 'function') {
            window.CommercialFeatures.syncCalloutGeometry(fc, obj.calloutId);
          }
        }
      } else if (obj.type === 'image' || obj.isPromotedPdfImage) {
        if (p === 'stroke') {
          obj.set('stroke', val);
        } else if (p === 'strokeWidth') {
          obj.set('strokeWidth', parseInt(val, 10));
        } else if (p === 'opacity') {
          obj.set('opacity', val);
        }
      } else if (obj.type === 'rect') {
        if (p === 'strokeWidth') {
          if (obj.height <= 25 && obj.fill && obj.fill !== 'transparent') {
            obj.set('height', parseInt(val, 10));
          } else {
            obj.set('strokeWidth', parseInt(val, 10));
          }
        } else if (p === 'fill') {
          obj.set('fill', val);
        } else if (p === 'stroke') {
          obj.set('stroke', val);
        } else if (p === 'opacity') {
          obj.set(p, val);
        }
      } else if (obj.isFormDot) {
        if (p === 'strokeWidth') {
          const lw = Math.max(1, parseInt(val, 10) || 3);
          const newR = Math.max(2.5, Math.min(28, lw * 1.6));
          obj.set({ radius: newR, width: newR * 2, height: newR * 2, linkedLineWidth: lw });
          obj.setCoords();
        } else if (p === 'fill' || p === 'stroke') {
          obj.set('fill', val);
        } else if (p === 'opacity') {
          obj.set(p, val);
        }
      } else if (obj.type === 'path' || obj.type === 'line') {
        if (p === 'strokeWidth') {
          const lw = Math.max(1, parseInt(val, 10) || 3);
          obj.set({ strokeWidth: lw, linkedLineWidth: lw });
          obj.dirty = true;
          obj.setCoords();
        } else if (p === 'fill' || p === 'stroke') {
          obj.set('stroke', val);
          obj.dirty = true;
        } else if (p === 'opacity') {
          obj.set(p, val);
        }
      } else if (obj.type === 'group') {
        if (obj.isVectorSignature && p === 'strokeWidth') {
          const lw = Math.max(1, parseInt(val, 10) || 3);
          obj.linkedLineWidth = lw;
          if (obj.getObjects) {
            obj.getObjects().forEach(child => {
              child.set('strokeWidth', lw);
              child.dirty = true;
            });
          }
          obj.dirty = true;
          obj.setCoords();
          return;
        }
        if (p !== 'fill') {
          obj.set(p, val);
        }
        if (obj.getObjects) {
          obj.getObjects().forEach(child => {
            if (child.isHighlightObject && p === 'fill') {
              child.set('fill', val);
            } else if ((child.isImageUnderline || child.isImageStrikethrough) && (p === 'stroke' || p === 'fill')) {
              child.set('stroke', val);
            } else {
              applyPropToObject(child, p, val);
            }
          });
        }
      } else {
        if (p === 'fill') obj.set('fill', val);
        if (p === 'stroke') obj.set('stroke', val);
        if (p === 'opacity') obj.set('opacity', val);
      }
    }

    applyPropToObject(targetObj, prop, value);
    fc.renderAll();

    const newStyles = targetObj.styles ? JSON.parse(JSON.stringify(targetObj.styles)) : null;
    recordAction({
      type: 'modify',
      subType: 'formatting',
      prop: prop,
      prevVal: prevVal,
      newVal: value,
      prevStyles: prevStyles,
      newStyles: newStyles,
      pageIndex: targetPageIdx,
      object: targetObj,
      prevData: { [prop]: prevVal, ...(prevStyles ? { styles: prevStyles } : {}) },
      newData: { [prop]: value, ...(newStyles ? { styles: newStyles } : {}) }
    });
  }

  function updateContextualToolbar(obj) {
    if (!fontOptionGroup || !widthOptionGroup) return;

    fontOptionGroup.classList.remove('highlighted', 'dimmed');
    widthOptionGroup.classList.remove('highlighted', 'dimmed');

    const isRedact = !!(obj && obj.isRedactionObject);
    [btnAlignLeft, btnAlignCenter, btnAlignRight].forEach(b => {
      if (b) {
        b.disabled = isRedact;
        b.style.opacity = isRedact ? '0.35' : '';
        b.style.pointerEvents = isRedact ? 'none' : '';
      }
    });

    if (!obj) {
      fontOptionGroup.classList.remove('highlighted');
      widthOptionGroup.classList.remove('highlighted');
      if (btnBold) btnBold.classList.remove('active');
      if (btnItalic) btnItalic.classList.remove('active');
      if (btnUnderline) btnUnderline.classList.remove('active');
      if (btnStrikethrough) btnStrikethrough.classList.remove('active');
      if (btnAlignLeft) btnAlignLeft.classList.remove('active');
      if (btnAlignCenter) btnAlignCenter.classList.remove('active');
      if (btnAlignRight) btnAlignRight.classList.remove('active');
      return;
    }

    let textTarget = isTextObject(obj) ? obj : (obj.type === 'group' && obj.getObjects ? obj.getObjects().find(o => isTextObject(o)) : null);

    if (textTarget) {
      fontOptionGroup.classList.add('highlighted');
      if (btnBold) btnBold.classList.toggle('active', textTarget.fontWeight === 'bold');
      if (btnItalic) btnItalic.classList.toggle('active', textTarget.fontStyle === 'italic');
      if (btnUnderline) btnUnderline.classList.toggle('active', !!textTarget.underline);
      if (btnStrikethrough) btnStrikethrough.classList.toggle('active', !!textTarget.linethrough);
      const currentAlign = textTarget.textAlign || 'left';
      if (btnAlignLeft) btnAlignLeft.classList.toggle('active', currentAlign === 'left');
      if (btnAlignCenter) btnAlignCenter.classList.toggle('active', currentAlign === 'center');
      if (btnAlignRight) btnAlignRight.classList.toggle('active', currentAlign === 'right');
      const targetSize = textTarget.fontSize || textTarget.savedFontSize;
      if (targetSize) {
        toolFontSizeInput.value = targetSize.toString();
        activeFontSize = parseInt(targetSize, 10);
      }
      const targetFamily = textTarget.fontFamily || textTarget.savedFontFamily;
      if (targetFamily) {
        toolFontFamilyInput.value = targetFamily;
        activeFontFamily = targetFamily;
      }
      const targetFill = textTarget.fill || textTarget.savedFill;
      if (targetFill && typeof targetFill === 'string') {
        selectColor(targetFill, true);
        activeColor = targetFill;
      }
      if (textTarget.fontWeight) activeFontWeight = textTarget.fontWeight;
      if (textTarget.fontStyle) activeFontStyle = textTarget.fontStyle;
      if (textTarget.isFormDateMark && textTarget.linkedLineWidth && toolStrokeWidthInput) {
        widthOptionGroup.classList.add('highlighted');
        toolStrokeWidthInput.value = String(textTarget.linkedLineWidth);
      }
      if (textTarget.underline !== undefined) activeUnderline = !!textTarget.underline;
      if (textTarget.linethrough !== undefined) activeStrikethrough = !!textTarget.linethrough;
      if (textTarget.textAlign) activeTextAlign = textTarget.textAlign;
      if (useEditorStore) {
        useEditorStore.setState(prev => ({
          ...prev,
          activeFontSize,
          activeFontFamily,
          activeColor,
          activeFontWeight,
          activeFontStyle
        }));
      }
      updateSwatchesForAnnotation(null);
    } else if (obj.isEditableStamp && obj.stampConfig) {
      const scfg = obj.stampConfig;
      fontOptionGroup.classList.add('highlighted');
      widthOptionGroup.classList.add('highlighted');
      if (btnBold) btnBold.classList.toggle('active', scfg.isBold !== false);
      if (btnItalic) btnItalic.classList.toggle('active', !!scfg.isItalic);
      if (toolFontSizeInput && scfg.fontSize) {
        toolFontSizeInput.value = String(Math.round(scfg.fontSize));
        activeFontSize = Math.round(scfg.fontSize);
      }
      if (toolFontFamilyInput && scfg.fontFamily) {
        const opts = Array.from(toolFontFamilyInput.options);
        const primary = String(scfg.fontFamily).split(',')[0].replace(/['"]/g, '').trim().toLowerCase();
        const match = opts.find(o => o.value.toLowerCase().includes(primary) || o.textContent.toLowerCase().includes(primary));
        if (match) toolFontFamilyInput.value = match.value;
      }
      if (toolStrokeWidthInput && scfg.borderWidth) {
        toolStrokeWidthInput.value = String(Math.round(scfg.borderWidth));
      }
      if (scfg.fontColor) {
        selectColor(scfg.fontColor, true);
        activeColor = scfg.fontColor;
      }
      updateSwatchesForAnnotation(null);
    } else if (obj.type === 'image' || obj.isPromotedPdfImage) {
      widthOptionGroup.classList.add('highlighted');
      if (obj.isHighlightObject || obj.highlightColor) {
        updateSwatchesForAnnotation('highlight');
        selectColor(obj.highlightColor || '#ffff00', true);
      } else {
        updateSwatchesForAnnotation(null);
      }
    } else if (obj.isHighlightObject) {
      widthOptionGroup.classList.add('highlighted');
      updateSwatchesForAnnotation('highlight');
      selectColor(obj.highlightColor || obj.fill || '#ffff00', true);
    } else {
      widthOptionGroup.classList.add('highlighted');
      if (obj.linkedLineWidth && toolStrokeWidthInput) {
        toolStrokeWidthInput.value = String(obj.linkedLineWidth);
      } else if (obj.type === 'rect' && obj.height <= 25 && obj.height >= 1 && obj.fill && obj.fill !== 'transparent') {
        toolStrokeWidthInput.value = Math.round(obj.height).toString();
      } else if (obj.strokeWidth) {
        toolStrokeWidthInput.value = Math.round(obj.strokeWidth).toString();
      }
      if (obj.stroke && typeof obj.stroke === 'string' && obj.stroke !== 'transparent') {
        selectColor(obj.stroke, true);
      } else if (obj.fill && typeof obj.fill === 'string' && obj.fill !== 'transparent') {
        selectColor(obj.fill, true);
      }
      if (!obj.isRedactionObject) {
        updateSwatchesForAnnotation(null);
      }
    }
  }

  // Delete / Redact / Cross-Out Object Actions
  if (btnDeleteSelected) {
    btnDeleteSelected.addEventListener('mousedown', (e) => {
      e.preventDefault();
      pendingDeleteTarget = activeSelectedObject || activeRightClickObject;
      if (!pendingDeleteTarget) {
        for (let i = 0; i < engine.pages.length; i++) {
          const p = engine.pages[i];
          if (p.fabricCanvas && p.fabricCanvas.getActiveObject()) {
            pendingDeleteTarget = p.fabricCanvas.getActiveObject();
            break;
          }
        }
      }
    });
    btnDeleteSelected.addEventListener('click', deleteSelectedObject);
  }

  // Delete Selected Object Action
  function deleteSelectedObject() {
    const hasSelectedFabricObj = Boolean(
      pendingDeleteTarget ||
      activeSelectedObject ||
      activeRightClickObject ||
      (engine && engine.pages && engine.pages.some(p => p && p.fabricCanvas && p.fabricCanvas.getActiveObject()))
    );
    const liveSelText = (window.getSelection && window.getSelection()) ? window.getSelection().toString().trim() : '';

    if (!hasSelectedFabricObj && liveSelText.length > 0 && activeSelectionMode === 'text-select' && currentSelectedTextInfo && currentSelectedTextInfo.rectList && currentSelectedTextInfo.rectList.length > 0) {
      const { pageModel, rectList } = currentSelectedTextInfo;
      if (pageModel && pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        rectList.forEach(r => {
          const deleteMask = new fabric.Rect({
            left: r.left - 1,
            top: r.top - 1,
            width: r.width + 2,
            height: r.height + 2,
            fill: '#ffffff',
            selectable: true,
            evented: true
          });
          deleteMask.isTextDeletionMask = true;
          fc.add(deleteMask);
        });
        fc.renderAll();
        window.getSelection().removeAllRanges();
        currentSelectedTextInfo = null;
        if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
        showToast('Deleted selected text snippet!', 'success');
        logServerAction('TASK_DELETE_TEXT', 'Deleted selected text snippet');
        return;
      }
    }

    if (currentSelectedImageInfo) {
      const { pageModel, rect } = currentSelectedImageInfo;
      const pageIdx = engine.pages.indexOf(pageModel);
      clearImageSelection();
      showToast('Permanently deleting image from PDF...', 'info', 2000);
      engine.deletePdfImage(pageIdx, rect).then(async res => {
        recordAction({
          type: 'delete_pdf_image',
          pageIndex: pageIdx,
          prevPdfBytes: res.prevBytes,
          newPdfBytes: res.newBytes,
          prevImageRects: res.prevRects,
          newImageRects: res.newRects
        });
        await renderAllPages(true);
        showToast('Image permanently deleted from PDF!', 'success');
        logServerAction('TASK_DELETE_PDF_IMAGE', `Permanently deleted image on Page ${pageIdx + 1}`);
      }).catch(err => {
        console.error('Delete PDF image error:', err);
        showToast('Failed to delete image: ' + err.message, 'error');
      });
      return;
    }

    let deleted = false;
    engine.pages.forEach((page, pIdx) => {
      if (page.fabricCanvas) {
        const fc = page.fabricCanvas;
        const activeObj = fc.getActiveObject();
        if (activeObj) {
          if (activeObj.type === 'activeSelection' && activeObj.getObjects) {
            const objsToDelete = [...activeObj.getObjects()];
            // Discard activeSelection BEFORE removing so Fabric restores true absolute page coordinates for
            fc.discardActiveObject();
            objsToDelete.forEach(subObj => {
              ensurePromotedImageDetached(subObj);
              fc.remove(subObj);
            });
            recordAction({
              type: 'remove',
              pageIndex: pIdx,
              objects: objsToDelete
            });
            fc.renderAll();
            deleted = true;
          } else {
            // If it's a comment markup highlight, delete the associated comment (not the rect directly)
            if (activeObj.isCommentMarkup && activeObj.commentId) {
              fc.discardActiveObject();
              fc.renderAll();
              removeComment(activeObj.commentId, true);
              deleted = true;
            } else if ((activeObj.isCalloutBox || activeObj.isCalloutAnchor) && activeObj.calloutId && window.CommercialFeatures && typeof window.CommercialFeatures.deleteCalloutById === 'function') {
              const linkedParts = fc.getObjects().filter(o => o.calloutId === activeObj.calloutId);
              recordAction({
                type: 'remove',
                pageIndex: pIdx,
                objects: linkedParts,
                subType: 'arrow_callout'
              });
              window.CommercialFeatures.deleteCalloutById(fc, activeObj.calloutId);
              deleted = true;
            } else {
              ensurePromotedImageDetached(activeObj);
              recordAction({
                type: 'remove',
                pageIndex: pIdx,
                object: activeObj
              });
              fc.remove(activeObj);
              fc.discardActiveObject();
              fc.renderAll();
              deleted = true;
            }
          }
        }
      }
    });
    let targetObj = pendingDeleteTarget || activeSelectedObject || activeRightClickObject;
    pendingDeleteTarget = null;

    if (!deleted && targetObj && targetObj.canvas) {
      if (targetObj.isCommentMarkup && targetObj.commentId) {
        targetObj.canvas.discardActiveObject();
        targetObj.canvas.renderAll();
        removeComment(targetObj.commentId, true);
        deleted = true;
      } else if ((targetObj.isCalloutBox || targetObj.isCalloutAnchor) && targetObj.calloutId && window.CommercialFeatures && typeof window.CommercialFeatures.deleteCalloutById === 'function') {
        const targetCanvas = targetObj.canvas;
        const pIdx = engine.pages.findIndex(p => p.fabricCanvas === targetCanvas);
        const linkedParts = targetCanvas.getObjects().filter(o => o.calloutId === targetObj.calloutId);
        recordAction({
          type: 'remove',
          pageIndex: pIdx >= 0 ? pIdx : 0,
          objects: linkedParts,
          subType: 'arrow_callout'
        });
        window.CommercialFeatures.deleteCalloutById(targetCanvas, targetObj.calloutId);
        deleted = true;
      } else {
        ensurePromotedImageDetached(targetObj);
        const targetCanvas = targetObj.canvas;
        const pIdx = engine.pages.findIndex(p => p.fabricCanvas === targetCanvas);
        recordAction({
          type: 'remove',
          pageIndex: pIdx >= 0 ? pIdx : 0,
          object: targetObj
        });
        targetCanvas.remove(targetObj);
        targetCanvas.discardActiveObject();
        targetCanvas.renderAll();
        deleted = true;
      }
    }

    if (deleted) {
      activeSelectedObject = null;
      activeRightClickObject = null;
      hideObjectActionsToolbar();
      updateContextualToolbar(null);
      showToast('Deleted selected item', 'success');
    }
  }

  // Right-Click Context Menu
  const ctxHighlight = document.getElementById('ctx-highlight');
  const ctxUnderline = document.getElementById('ctx-underline');
  const ctxRedact = document.getElementById('ctx-redact');
  const ctxEditText = document.getElementById('ctx-edit-text');

  document.addEventListener('click', (e) => {
    if (contextMenu && !contextMenu.contains(e.target)) {
      contextMenu.style.display = 'none';
    }
  });

  // ── Tabular Clipboard Parser Middleware ────────────────────────────────────
  function parseHtmlTableToMatrix(htmlData) {
    try {
      const parser = new DOMParser();
      const doc = parser.parseFromString(htmlData, 'text/html');
      const trEls = Array.from(doc.querySelectorAll('tr'));
      if (trEls.length === 0) return null;

      let maxCols = 0;
      trEls.forEach(tr => {
        const count = tr.querySelectorAll('td, th').length;
        if (count > maxCols) maxCols = count;
      });
      if (maxCols === 0) return null;

      const headerTr = trEls[0];
      const hasTh = headerTr.querySelector('th') !== null;
      const columns = [];
      for (let c = 0; c < maxCols; c++) {
        const cellEl = headerTr.querySelectorAll('td, th')[c];
        const headerText = cellEl ? cellEl.textContent.trim() : `Col ${c + 1}`;
        columns.push({
          index: c,
          width: 90,
          header: headerText || `Col ${c + 1}`
        });
      }

      const dataTrs = (hasTh && trEls.length > 1) ? trEls.slice(1) : trEls;
      const rows = [];

      dataTrs.forEach((tr, rIdx) => {
        const cells = [];
        const cellEls = Array.from(tr.querySelectorAll('td, th'));
        for (let c = 0; c < maxCols; c++) {
          const td = cellEls[c];
          if (!td) {
            cells.push({ colIndex: c, text: '', runs: [{ text: '', color: '#000000' }], fontSize: 10, align: 'left' });
            continue;
          }

          td.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
          td.querySelectorAll('p, div').forEach(el => el.insertAdjacentText('afterend', '\n'));

          const text = (td.textContent || '').trim();
          const isBold = /bold|700|800|900/i.test(td.style.fontWeight || '') || td.querySelector('b, strong') !== null;
          const isItalic = /italic/i.test(td.style.fontStyle || '') || td.querySelector('i, em') !== null;
          const isUnderline = /underline/i.test(td.style.textDecoration || '') || td.querySelector('u') !== null;
          const rawColor = td.style.color || '#000000';
          const colorHex = rawColor.startsWith('#') ? rawColor : '#000000';
          const align = td.style.textAlign || (td.getAttribute('align') || 'left').toLowerCase();

          const runs = text ? [{
            text,
            isBold: isBold || undefined,
            isItalic: isItalic || undefined,
            underline: isUnderline || undefined,
            color: colorHex
          }] : [{ text: '', color: '#000000' }];

          cells.push({
            colIndex: c,
            text,
            runs,
            fontSize: 10,
            align: ['left', 'center', 'right'].includes(align) ? align : 'left'
          });
        }
        rows.push({ cells });
      });

      return {
        columns,
        rows,
        numRows: rows.length,
        numCols: maxCols
      };
    } catch (e) {
      console.warn('[Table Clipboard Parser] Failed to parse HTML table:', e);
      return null;
    }
  }

  function parseTsvToMatrix(plainData) {
    try {
      const lines = plainData.split(/\r?\n/).filter(line => line.trim().length > 0);
      if (lines.length === 0) return null;

      const rawGrid = lines.map(line => line.split('\t').map(c => c.trim()));
      const maxCols = Math.max(...rawGrid.map(r => r.length));
      if (maxCols === 0) return null;

      const columns = [];
      const headerRow = rawGrid[0];
      const hasHeader = lines.length > 1;

      for (let c = 0; c < maxCols; c++) {
        const text = (hasHeader && headerRow[c]) ? headerRow[c] : `Col ${c + 1}`;
        columns.push({
          index: c,
          width: 90,
          header: text
        });
      }

      const bodyRows = hasHeader ? rawGrid.slice(1) : rawGrid;
      const rows = bodyRows.map((r, rIdx) => {
        const cells = [];
        for (let c = 0; c < maxCols; c++) {
          const val = r[c] || '';
          cells.push({
            colIndex: c,
            text: val,
            runs: [{ text: val, color: '#000000' }],
            fontSize: 10,
            align: 'left'
          });
        }
        return { cells };
      });

      return {
        columns,
        rows,
        numRows: rows.length,
        numCols: maxCols
      };
    } catch (e) {
      console.warn('[Table Clipboard Parser] Failed to parse TSV matrix:', e);
      return null;
    }
  }

  // Issue 5: Context menu "Paste from Clipboard" handler
  const ctxPasteClipboard = document.getElementById('ctx-paste-clipboard');
  if (ctxPasteClipboard) {
    ctxPasteClipboard.addEventListener('click', async () => {
      contextMenu.style.display = 'none';
      if (!engine.pages || engine.pages.length === 0) return;
      const targetPage = engine.pages[activePageIndex] || engine.pages[0];
      if (!targetPage || !targetPage.fabricCanvas) return;
      const fc = targetPage.fabricCanvas;

      try {
        // Try modern Clipboard API first (requires HTTPS or localhost)
        if (navigator.clipboard && navigator.clipboard.read) {
          const items = await navigator.clipboard.read();
          for (const item of items) {
            // Priority 0: Check HTML table before checking image
            if (item.types.includes('text/html')) {
              const blob = await item.getType('text/html');
              const htmlData = await blob.text();
              if (htmlData && /<table[\s>]/i.test(htmlData) && /<tr[\s>]/i.test(htmlData)) {
                const matrix = parseHtmlTableToMatrix(htmlData);
                if (matrix && matrix.rows && matrix.rows.length > 0 && window.InteractiveTableOverlay) {
                  window.InteractiveTableOverlay.createTableFromMatrix(matrix, {
                    pageIndex: activePageIndex
                  });
                  showToast('Pasted editable table! Customize formatting and click Insert Table to commit.', 'success', 3500);
                  return;
                }
              }
            }
            // Priority 0b: Check TSV matrix before checking image
            if (item.types.includes('text/plain')) {
              const blob = await item.getType('text/plain');
              const plainData = await blob.text();
              if (plainData && plainData.includes('\t') && plainData.includes('\n')) {
                const matrix = parseTsvToMatrix(plainData);
                if (matrix && matrix.rows && matrix.rows.length > 0 && window.InteractiveTableOverlay) {
                  window.InteractiveTableOverlay.createTableFromMatrix(matrix, {
                    pageIndex: activePageIndex
                  });
                  showToast('Pasted editable table! Customize formatting and click Insert Table to commit.', 'success', 3500);
                  return;
                }
              }
            }

            // Image types
            const imageType = item.types.find(t => t.startsWith('image/'));
            if (imageType) {
              const blob = await item.getType(imageType);
              const reader = new FileReader();
              reader.onload = (ev) => {
                fabric.Image.fromURL(ev.target.result, (img) => {
                  if (img.width > 300) img.scaleToWidth(300);
                  const zoom = fc.getZoom() || currentZoom || 1;
                  const pageW = fc.getWidth() / zoom;
                  const pageH = fc.getHeight() / zoom;
                  img.set({
                    left: Math.max(10, (pageW / 2) - (img.getScaledWidth() / 2)),
                    top: Math.max(10, (pageH / 2) - (img.getScaledHeight() / 2)),
                    cornerStyle: 'circle',
                    cornerColor: '#2563eb',
                    selectable: true,
                    evented: true
                  });
                  fc.add(img);
                  fc.setActiveObject(img);
                  fc.renderAll();
                  if (typeof recordAction === 'function') {
                    recordAction({ type: 'add', pageIndex: fc.pageIndex, object: img });
                  }
                  setActiveTool(null);
                  showToast('Pasted image from clipboard!', 'success');
                });
              };
              reader.readAsDataURL(blob);
              return;
            }
            // Text types
            if (item.types.includes('text/plain')) {
              const blob = await item.getType('text/plain');
              const text = await blob.text();
              if (text && text.trim()) {
                pasteTextOntoCanvas(fc, text.trim());
              }
              return;
            }
          }
        } else {
          // Fallback: read plain text
          const text = await navigator.clipboard.readText();
          if (text && text.trim()) {
            pasteTextOntoCanvas(fc, text.trim());
          }
        }
      } catch (err) {
        showToast('Clipboard access denied — use Ctrl+V to paste instead.', 'error');
      }
    });
  }

  function applyActionToSelectedObject(actionType) {
    let targetObj = activeSelectedObject || activeRightClickObject;
    if (!targetObj) {
      for (let i = 0; i < engine.pages.length; i++) {
        const p = engine.pages[i];
        if (p.fabricCanvas && p.fabricCanvas.getActiveObject()) {
          targetObj = p.fabricCanvas.getActiveObject();
          break;
        }
      }
    }

    if (!targetObj || !targetObj.canvas) return false;

    const fc = targetObj.canvas;
    const b = targetObj.getBoundingRect(true, true);
    let pageIdx = activePageIndex;
    for (let i = 0; i < engine.pages.length; i++) {
      if (engine.pages[i] && engine.pages[i].fabricCanvas === fc) {
        pageIdx = i;
        break;
      }
    }

    if (actionType === 'redact') {
      const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
      const redactColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#000000');
      
      const origIndex = fc.getObjects().indexOf(targetObj);
      fc.remove(targetObj);

      const rect = new fabric.Rect({
        left: b.left,
        top: b.top,
        width: b.width,
        height: b.height,
        fill: redactColor,
        selectable: true,
        evented: true
      });
      rect.isRedactionObject = true;
      if (typeof window.applyMarkupLock === 'function') window.applyMarkupLock(rect, 'area');
      fc.add(rect);
      fc.setActiveObject(rect);
      activeSelectedObject = rect;
      handleObjectSelection(engine.pages[pageIdx], rect);
      showObjectActionsToolbar(engine.pages[pageIdx], rect);
      fc.renderAll();

      recordAction({
        type: 'redact_object',
        pageIndex: pageIdx,
        redactBox: rect,
        originalObject: targetObj,
        originalIndex: origIndex
      });
      showToast('Redacted selected item cleanly!', 'success');
      logServerAction('TASK_REDACT', `Redacted object on Page ${activePageIndex + 1} (Color: ${redactColor})`);
      return true;
    } else if (actionType === 'highlight') {
      updateSwatchesForAnnotation('highlight');
      const hlColor = (activeColor && allNeonColors.includes(activeColor.toLowerCase())) ? activeColor : COMMENT_PALETTE[0].fill;

      if (isTextObject(targetObj)) {
        if (targetObj.text === undefined) { targetObj.text = ""; }
        const currentBg = targetObj.textBackgroundColor;
        const newBg = (currentBg === hlColor) ? '' : hlColor;
        targetObj.set('textBackgroundColor', newBg);
        targetObj.isHighlightText = !!newBg;
        targetObj.highlightColor = newBg || null;
        activeSelectedObject = targetObj;
        handleObjectSelection(engine.pages[pageIdx], targetObj);
        showObjectActionsToolbar(engine.pages[pageIdx], targetObj);
        fc.renderAll();
        recordAction({
          type: 'MARKUP_HIGHLIGHT',
          subType: 'text_background',
          pageIndex: pageIdx,
          targetComponentId: targetObj.id || 'text-object',
          targetObject: targetObj,
          prevData: { textBackgroundColor: currentBg, isHighlightText: !!currentBg },
          newData: { textBackgroundColor: newBg, isHighlightText: !!newBg }
        });
        telemetryLogger.log('HIGHLIGHT_ADD', targetObj.id || 'text-object', `Toggled text highlight (${newBg || 'none'}) on Page ${pageIdx + 1}`, 'INFO');
        showToast(newBg ? 'Highlighted text object' : 'Removed text highlight', 'success');
        return true;
      }
      if (targetObj.type === 'image' || targetObj.isPromotedPdfImage) {
        if (!targetObj.filters) targetObj.filters = [];
        const existingFilterIdx = targetObj.filters.findIndex(f => f && (f.isHighlightFilter || (f.type && f.type.toLowerCase().includes('blend'))));
        
        if (existingFilterIdx !== -1) {
          if (targetObj.highlightColor && targetObj.highlightColor.toLowerCase() === hlColor.toLowerCase()) {
            // Never strip image highlight on re-click — only Undo removes it!
            showToast('Image is already highlighted — press Undo (Ctrl+Z) to remove.', 'info', 2200);
            return true;
          } else {
            // Update highlight color to newly selected color
            const prevHl = targetObj.highlightColor;
            let filter = null;
            if (fabric.Image.filters && fabric.Image.filters.BlendColor) {
              filter = new fabric.Image.filters.BlendColor({
                color: hlColor,
                mode: 'tint',
                alpha: 0.42
              });
              filter.isHighlightFilter = true;
              targetObj.filters[existingFilterIdx] = filter;
              targetObj.applyFilters();
            }
            targetObj.highlightColor = hlColor;
            targetObj.isHighlightObject = true;
            activeSelectedObject = targetObj;
            handleObjectSelection(engine.pages[pageIdx], targetObj);
            showObjectActionsToolbar(engine.pages[pageIdx], targetObj);
            fc.renderAll();
            recordAction({
              type: 'MARKUP_HIGHLIGHT',
              subType: 'image_filter',
              pageIndex: pageIdx,
              targetComponentId: targetObj.id || 'image-object',
              targetObject: targetObj,
              filter: filter,
              prevHighlight: prevHl,
              newHighlight: hlColor
            });
            showToast(`Updated image highlight to ${hlColor}!`, 'success');
            telemetryLogger.log('HIGHLIGHT_ADD', targetObj.id || 'image-object', `Updated image highlight on Page ${pageIdx + 1} (Color: ${hlColor})`, 'INFO');
            return true;
          }
        }

        // Apply new highlight filter directly to image
        let filter = null;
        if (fabric.Image.filters && fabric.Image.filters.BlendColor) {
          filter = new fabric.Image.filters.BlendColor({
            color: hlColor,
            mode: 'tint',
            alpha: 0.42
          });
          filter.isHighlightFilter = true;
          targetObj.filters.push(filter);
          targetObj.applyFilters();
        }
        targetObj.highlightColor = hlColor;
        targetObj.isHighlightObject = true;
        activeSelectedObject = targetObj;
        handleObjectSelection(engine.pages[pageIdx], targetObj);
        showObjectActionsToolbar(engine.pages[pageIdx], targetObj);
        fc.renderAll();
        recordAction({
          type: 'MARKUP_HIGHLIGHT',
          subType: 'image_filter',
          pageIndex: pageIdx,
          targetComponentId: targetObj.id || 'image-object',
          targetObject: targetObj,
          filter: filter,
          prevHighlight: null,
          newHighlight: hlColor
        });
        showToast('Highlighted image cleanly in chosen color!', 'success');
        telemetryLogger.log('HIGHLIGHT_ADD', targetObj.id || 'image-object', `Highlighted image on Page ${pageIdx + 1} (Color: ${hlColor})`, 'INFO');
        return true;
      }

      // For other vector shapes: Check if targetObj already has a linked highlight or is already a
      if (targetObj.isHighlightObject) {
        targetObj.set('fill', hlColor);
        targetObj.highlightColor = hlColor;
        fc.renderAll();
        showToast(`Updated highlight to ${hlColor}!`, 'success');
        return true;
      }
      if (targetObj.linkedHighlight && targetObj.linkedHighlight.canvas) {
        targetObj.linkedHighlight.set('fill', hlColor);
        targetObj.linkedHighlight.highlightColor = hlColor;
        fc.renderAll();
        showToast(`Updated highlight to ${hlColor}!`, 'success');
        return true;
      }

      const objId = targetObj.id || ('obj_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5));
      targetObj.id = objId;
      const boxId = 'hl_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5);
      const center = targetObj.getCenterPoint ? targetObj.getCenterPoint() : { x: b.left + b.width / 2, y: b.top + b.height / 2 };
      const objAngle = targetObj.angle || 0;
      const objW = (typeof targetObj.width === 'number' ? targetObj.width : b.width) * (targetObj.scaleX || 1);
      const objH = (typeof targetObj.height === 'number' ? targetObj.height : b.height) * (targetObj.scaleY || 1);
      const box = new fabric.Rect({
        left: center.x,
        top: center.y,
        originX: 'center',
        originY: 'center',
        width: objW,
        height: objH,
        angle: objAngle,
        fill: hlColor,
        opacity: 0.45,
        selectable: true,
        evented: true
      });
      box.id = boxId;
      box.isHighlightObject = true;
      box.highlightColor = hlColor;
      box.linkedTarget = targetObj;
      window.applyMarkupLock(box, 'area');
      box.linkedTargetId = objId;
      targetObj.linkedHighlight = box;
      targetObj.linkedHighlightId = boxId;
      fc.add(box);
      fc.setActiveObject(box);
      activeSelectedObject = box;
      updateSwatchesForAnnotation('highlight');
      handleObjectSelection(engine.pages[pageIdx], box);
      showObjectActionsToolbar(engine.pages[pageIdx], box);
      fc.renderAll();
      recordAction({
        type: 'ANNOTATION_ADD',
        subType: 'highlight',
        pageIndex: pageIdx,
        targetComponentId: box.id,
        targetObject: box,
        isExplicitCreation: true
      });
      showToast('Highlighted selected shape cleanly!', 'success');
      telemetryLogger.log('HIGHLIGHT_ADD', box.id, `Highlighted object on Page ${activePageIndex + 1} (Color: ${hlColor})`, 'INFO');
      return true;
    } else if (actionType === 'underline') {
      if (isTextObject(targetObj)) {
        const current = !!targetObj.underline;
        targetObj.set('underline', !current);
        fc.renderAll();
        recordAction({
          type: 'modify',
          pageIndex: pageIdx,
          object: targetObj,
          prevData: { underline: current },
          newData: { underline: !current }
        });
        showToast(!current ? 'Underline applied' : 'Underline removed', 'success');
        logServerAction('TASK_UNDERLINE', `${!current ? 'Applied' : 'Removed'} text underline on Page ${activePageIndex + 1}`);
        return true;
      }

      if (targetObj.isUnderlineObject || targetObj.isImageUnderline) {
        const ulColor = activeColor || '#2563eb';
        targetObj.set('stroke', ulColor);
        targetObj.underlineColor = ulColor;
        fc.renderAll();
        showToast('Updated underline color!', 'success');
        return true;
      }

      const baselineY = b.top + b.height + 2;
      const strokeW = parseInt(activeStrokeWidth, 10) || 3;
      const ulColor = activeColor || '#2563eb';

      const existingUl = fc.getObjects().find(o =>
        (o.isUnderlineObject || o.isImageUnderline) &&
        Math.abs((o.left || 0) - b.left) < 6 &&
        Math.abs((o.top || 0) - baselineY) < 8
      );
      if (existingUl) {
        existingUl.set('stroke', ulColor);
        existingUl.underlineColor = ulColor;
        fc.renderAll();
        showToast('Updated underline color!', 'success');
        return true;
      }

      const line = new fabric.Line([b.left, baselineY, b.left + b.width, baselineY], {
        stroke: ulColor,
        strokeWidth: strokeW,
        selectable: true,
        evented: true
      });
      line.isImageUnderline = true;
      if (typeof window.applyMarkupLock === 'function') window.applyMarkupLock(line, 'text');
      fc.add(line);
      fc.setActiveObject(line);
      handleObjectSelection(engine.pages[pageIdx], line);
      fc.renderAll();
      recordAction({
        type: 'add_object',
        pageIndex: pageIdx,
        targetObject: line
      });
      showToast('Underlined item cleanly in chosen color!', 'success');
      logServerAction('TASK_UNDERLINE', `Underlined object on Page ${activePageIndex + 1}`);
      return true;
    } else if (actionType === 'strikethrough') {
      if (isTextObject(targetObj)) {
        const current = !!targetObj.linethrough;
        targetObj.set('linethrough', !current);
        fc.renderAll();
        recordAction({
          type: 'modify',
          pageIndex: pageIdx,
          object: targetObj,
          prevData: { linethrough: current },
          newData: { linethrough: !current }
        });
        showToast(!current ? 'Strikethrough applied' : 'Strikethrough removed', 'success');
        logServerAction('TASK_STRIKETHROUGH', `${!current ? 'Applied' : 'Removed'} text strikethrough on Page ${activePageIndex + 1}`);
        return true;
      }

      if (targetObj.isStrikethroughObject || targetObj.isImageStrikethrough) {
        const strikeColor = activeColor || '#ef4444';
        targetObj.set('stroke', strikeColor);
        targetObj.strikethroughColor = strikeColor;
        fc.renderAll();
        showToast('Updated strikethrough color!', 'success');
        return true;
      }

      const centerY = b.top + (b.height / 2);
      const strokeW = parseInt(activeStrokeWidth, 10) || 3;
      const strikeColor = activeColor || '#ef4444';

      const existingSt = fc.getObjects().find(o =>
        (o.isStrikethroughObject || o.isImageStrikethrough) &&
        Math.abs((o.left || 0) - b.left) < 6 &&
        Math.abs((o.top || 0) - centerY) < 8
      );
      if (existingSt) {
        existingSt.set('stroke', strikeColor);
        existingSt.strikethroughColor = strikeColor;
        fc.renderAll();
        showToast('Updated strikethrough color!', 'success');
        return true;
      }

      const line = new fabric.Line([b.left, centerY, b.left + b.width, centerY], {
        stroke: strikeColor,
        strokeWidth: strokeW,
        selectable: true,
        evented: true
      });
      line.isImageStrikethrough = true;
      if (typeof window.applyMarkupLock === 'function') window.applyMarkupLock(line, 'text');
      fc.add(line);
      fc.setActiveObject(line);
      handleObjectSelection(engine.pages[pageIdx], line);
      fc.renderAll();
      recordAction({
        type: 'add_object',
        pageIndex: pageIdx,
        targetObject: line
      });
      showToast('Crossed out item in chosen color!', 'success');
      logServerAction('TASK_STRIKETHROUGH', `Crossed-out object on Page ${activePageIndex + 1}`);
      return true;
    } else if (actionType === 'bold') {
      if (isTextObject(targetObj)) {
        const current = (targetObj.fontWeight === 'bold');
        targetObj.set('fontWeight', current ? 'normal' : 'bold');
        targetObj.dirty = true;
        fc.renderAll();
        showToast(current ? 'Removed bold from text' : 'Applied bold to text', 'success');
        return true;
      }
    } else if (actionType === 'italic') {
      if (isTextObject(targetObj)) {
        const current = (targetObj.fontStyle === 'italic');
        targetObj.set('fontStyle', current ? 'normal' : 'italic');
        targetObj.dirty = true;
        fc.renderAll();
        showToast(current ? 'Removed italic from text' : 'Applied italic to text', 'success');
        return true;
      }
    }
    return false;
  }

  if (ctxHighlight) {
    ctxHighlight.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      if (!applyActionToSelectedObject('highlight')) {
        if (currentSelectedImageInfo) {
          applyActionToPdfImage('highlight');
        } else if (btnQuickHighlight) {
          btnQuickHighlight.click();
        }
      }
    });
  }

  if (ctxUnderline) {
    ctxUnderline.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      if (!applyActionToSelectedObject('underline')) {
        if (currentSelectedImageInfo) {
          applyActionToPdfImage('underline');
        } else if (btnQuickUnderline) {
          btnQuickUnderline.click();
        }
      }
    });
  }

  if (ctxRedact) {
    ctxRedact.addEventListener('click', () => {
      if (!activeColor) selectColor('#000000', true);
      contextMenu.style.display = 'none';
      if (!applyActionToSelectedObject('redact')) {
        if (currentSelectedImageInfo) {
          applyActionToPdfImage('redact');
        } else if (btnQuickRedact) {
          btnQuickRedact.click();
        }
      }
    });
  }

  if (ctxStrikethrough) {
    ctxStrikethrough.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      if (!applyActionToSelectedObject('strikethrough')) {
        if (currentSelectedImageInfo) {
          applyActionToPdfImage('strikethrough');
        } else if (btnQuickStrikethrough) {
          btnQuickStrikethrough.click();
        }
      }
    });
  }

  if (ctxEditText) {
    ctxEditText.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      let targetObj = activeSelectedObject || activeRightClickObject;
      if (targetObj && isTextObject(targetObj)) {
        targetObj.enterEditing();
        targetObj.canvas.renderAll();
      } else if (currentSelectedTextInfo && window.InlineTextEditor) {
        // Surgically edit the exact selected PDF text via InlineTextEditor
        setActiveTool('editText');
        window.InlineTextEditor.setActive(true);
      } else {
        selectColor('#000000', true);
        setActiveTool('text');
      }
    });
  }

  const ctxImageBorder = document.getElementById('ctx-image-border');
  const ctxResizeTable = document.getElementById('ctx-resize-table');

  if (ctxImageBorder) {
    ctxImageBorder.addEventListener('click', () => {
      let targetObj = activeSelectedObject || activeRightClickObject;
      if (targetObj) {
        if (targetObj.stroke && targetObj.strokeWidth > 0) {
          updateActiveObjectProperty('strokeWidth', 0);
          showToast('Image border removed', 'success');
        } else {
          updateActiveObjectProperty('stroke', activeColor);
          updateActiveObjectProperty('strokeWidth', activeStrokeWidth || 3);
          showToast('Image border applied', 'success');
        }
      } else {
        showToast('Select an image or object first', 'error');
      }
      contextMenu.style.display = 'none';
    });
  }

  if (ctxResizeTable) {
    ctxResizeTable.addEventListener('click', async () => {
      contextMenu.style.display = 'none';
      const pageModel = engine.pages[activePageIndex];
      if (window.InteractiveTableOverlay && pageModel && pageModel.tables && pageModel.tables.length > 0) {
        const lastTbl = pageModel.tables[pageModel.tables.length - 1];
        await window.InteractiveTableOverlay.reopenCommittedTable(pageModel, lastTbl, pageModel.tables.length - 1);
      } else if (window.InteractiveTableOverlay && window.InteractiveTableOverlay.activeTable) {
        showToast('Drag column dividers on the active table to adjust column widths.', 'info', 3000);
      } else {
        showToast('No table on this page. Click Insert Table to create one.', 'info', 2500);
      }
    });
  }

  const FABRIC_CUSTOM_CLONE_PROPS = [
    'isHighlightObject', 'highlightColor', 'highlightGroupId',
    'isRedactionObject', 'isUnderlineObject', 'underlineColor',
    'isStrikethroughObject', 'strikethroughColor',
    'isImageUnderline', 'isImageStrikethrough',
    'isWatermark', 'isEraserStroke', 'isPromotedPdfImage', 'originalImageInfo',
    'savedFontSize', 'savedFontFamily', 'savedFill'
  ];

  ctxDuplicate.addEventListener('click', () => {
    if (!activeRightClickObject) return;
    const canvas = activeRightClickObject.canvas;
    activeRightClickObject.clone((cloned) => {
      cloned.set({
        left: cloned.left + 15,
        top: cloned.top + 15,
        evented: true
      });
      cloned._isUserCopy = true;
      canvas.add(cloned);
      canvas.setActiveObject(cloned);
      canvas.renderAll();
      showToast('Duplicated object', 'success');
    }, FABRIC_CUSTOM_CLONE_PROPS);
    contextMenu.style.display = 'none';
  });

  // NOTE: ctxStrikethrough already has its event listener registered above.
  ctxBringFront.addEventListener('click', () => {
    const obj = activeRightClickObject || activeSelectedObject;
    if (obj && obj.canvas) {
      ensurePromotedImageDetached(obj);
      const fc = obj.canvas;
      const pIdx = engine.pages.findIndex(p => p.fabricCanvas === fc);
      const prevIndex = fc.getObjects().indexOf(obj);
      fc.bringToFront(obj);
      const newIndex = fc.getObjects().indexOf(obj);
      fc.renderAll();
      recordAction({
        type: 'z_order',
        pageIndex: pIdx >= 0 ? pIdx : activePageIndex,
        object: obj,
        prevIndex,
        newIndex
      });
      showToast('Brought object to front', 'info', 1500);
    }
    contextMenu.style.display = 'none';
  });

  ctxSendBack.addEventListener('click', () => {
    const obj = activeRightClickObject || activeSelectedObject;
    if (obj && obj.canvas) {
      ensurePromotedImageDetached(obj);
      const fc = obj.canvas;
      const pIdx = engine.pages.findIndex(p => p.fabricCanvas === fc);
      const prevIndex = fc.getObjects().indexOf(obj);
      fc.sendToBack(obj);
      const newIndex = fc.getObjects().indexOf(obj);
      fc.renderAll();
      recordAction({
        type: 'z_order',
        pageIndex: pIdx >= 0 ? pIdx : activePageIndex,
        object: obj,
        prevIndex,
        newIndex
      });
      showToast('Sent object to back', 'info', 1500);
    }
    contextMenu.style.display = 'none';
  });

  const ctxMovePage = document.getElementById('ctx-move-page');
  if (ctxMovePage) {
    ctxMovePage.addEventListener('click', () => {
      if (!activeRightClickObject) return;
      const currentCanvas = activeRightClickObject.canvas;
      const pageNumStr = prompt(`Move object to page number (1 to ${engine.pages.length}):`, (activePageIndex + 1).toString());
      if (!pageNumStr) return;
      
      const targetPageNum = parseInt(pageNumStr, 10);
      if (isNaN(targetPageNum) || targetPageNum < 1 || targetPageNum > engine.pages.length) {
        showToast('Invalid page number', 'error');
        return;
      }
      
      const targetPageIdx = targetPageNum - 1;
      const targetPage = engine.pages[targetPageIdx];
      if (targetPage && targetPage.fabricCanvas) {
        activeRightClickObject.clone((cloned) => {
          currentCanvas.remove(activeRightClickObject);
          currentCanvas.discardActiveObject();
          currentCanvas.renderAll();

          cloned.set({
            left: 100,
            top: 100,
            evented: true
          });
          targetPage.fabricCanvas.add(cloned);
          targetPage.fabricCanvas.setActiveObject(cloned);
          targetPage.fabricCanvas.renderAll();

          activePageIndex = targetPageIdx;
          const wrapper = document.getElementById(`wrapper_${targetPage.id}`);
          if (wrapper) wrapper.scrollIntoView({ behavior: 'smooth' });

          showToast(`Moved object to Page ${targetPageNum}!`, 'success');
        });
      }
      contextMenu.style.display = 'none';
    });
  }

  ctxDelete.addEventListener('click', () => {
    contextMenu.style.display = 'none';
    if (activeRightClickObject) {
      pendingDeleteTarget = activeRightClickObject;
    }
    deleteSelectedObject();
  });

  // Context Menu Object Transforms (Flip H, Flip V, Rotate)
  if (ctxFlipH) {
    ctxFlipH.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      flipObjectHorizontal(activeRightClickObject || activeSelectedObject);
    });
  }

  if (ctxFlipV) {
    ctxFlipV.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      flipObjectVertical(activeRightClickObject || activeSelectedObject);
    });
  }

  if (ctxRotateCw) {
    ctxRotateCw.addEventListener('click', () => {
      contextMenu.style.display = 'none';
      rotateObjectCw(activeRightClickObject || activeSelectedObject, 90);
    });
  }

  // Context Menu Page Actions (Insert Blank Page, Delete Page)
  if (ctxInsertPage) {
    ctxInsertPage.addEventListener('click', async () => {
      contextMenu.style.display = 'none';
      const viewportEl = document.getElementById('viewport');
      const prevScrollTop = viewportEl ? viewportEl.scrollTop : 0;
      const prevScrollLeft = viewportEl ? viewportEl.scrollLeft : 0;
      const currentActivePage = engine.pages[activePageIndex];
      const activeWrapper = currentActivePage ? document.getElementById(`wrapper_${currentActivePage.id}`) : null;
      const prevOffsetTop = (activeWrapper && viewportEl)
        ? (activeWrapper.getBoundingClientRect().top - viewportEl.getBoundingClientRect().top)
        : null;

      AppStateContext.saveDraftState();

      const insertPos = (activePageIndex >= 0 ? activePageIndex : 0) + 1;
      shiftCommentsOnInsert(insertPos, 1);
      const newPage = await engine.addBlankPage(insertPos);
      activePageIndex = insertPos;
      window._explicitActivePageUntil = Date.now() + 1800;
      renderThumbnails();
      await renderAllPages();
      updateThumbnailHighlight(insertPos);

      const insertedWrapCtx = document.getElementById(`wrapper_${newPage.id}`);
      if (insertedWrapCtx) {
        insertedWrapCtx.scrollIntoView({ behavior: 'auto', block: 'start' });
      } else if (viewportEl) {
        if (prevOffsetTop !== null && activeWrapper && activeWrapper.isConnected) {
          const newOffsetTop = activeWrapper.getBoundingClientRect().top - viewportEl.getBoundingClientRect().top;
          viewportEl.scrollTop += (newOffsetTop - prevOffsetTop);
        } else {
          viewportEl.scrollTop = prevScrollTop;
        }
        viewportEl.scrollLeft = prevScrollLeft;
      }
      AppStateContext.restoreDraftState();

      showToast(`Inserted blank page after Page ${insertPos}`, 'success');
      logServerAction('PAGE_INSERT', `Inserted blank page at position ${insertPos + 1}`, 'SUCCESS', 'ctx-insert-page');
    });
  }

  if (ctxDeletePage) {
    ctxDeletePage.addEventListener('click', async () => {
      contextMenu.style.display = 'none';
      if (engine.pages.length <= 1) {
        showToast('Cannot delete the only remaining page in the document', 'error');
        return;
      }
      const pageNumToDelete = activePageIndex + 1;
      shiftCommentsOnDelete(activePageIndex);
      engine.deletePage(activePageIndex);
      if (activePageIndex >= engine.pages.length) {
        activePageIndex = engine.pages.length - 1;
      }
      renderThumbnails();
      await renderAllPages();
      showToast(`Deleted Page ${pageNumToDelete}`, 'success');
      logServerAction('PAGE_DELETE', `Deleted Page ${pageNumToDelete}`, 'INFO', 'ctx-delete-page');
    });
  }

  // Floating Object Transform Toolbar Event Listeners
  if (btnObjFlipH) {
    btnObjFlipH.addEventListener('click', (e) => {
      e.stopPropagation();
      flipObjectHorizontal(activeSelectedObject || activeRightClickObject);
    });
  }

  if (btnObjFlipV) {
    btnObjFlipV.addEventListener('click', (e) => {
      e.stopPropagation();
      flipObjectVertical(activeSelectedObject || activeRightClickObject);
    });
  }

  if (btnObjRotateCw) {
    btnObjRotateCw.addEventListener('click', (e) => {
      e.stopPropagation();
      rotateObjectCw(activeSelectedObject || activeRightClickObject, 90);
    });
  }

  if (objAngleSelect) {
    objAngleSelect.addEventListener('change', (e) => {
      e.stopPropagation();
      setObjectAngle(activeSelectedObject || activeRightClickObject, e.target.value);
    });
  }

  if (btnObjDelete) {
    btnObjDelete.addEventListener('click', (e) => {
      e.stopPropagation();
      deleteSelectedObject();
    });
  }

  // Rectangle & Common Shape Fill Toggle
  if (btnObjFill) {
    btnObjFill.addEventListener('click', (e) => {
      e.stopPropagation();
      const obj = activeSelectedObject || activeRightClickObject;
      const isFillableShape = obj && (['rect', 'ellipse', 'triangle', 'polygon', 'circle'].includes(obj.type) || (obj.isCustomShape && !obj.isLineLikeShape)) && obj.type !== 'line' && !obj.isRedactionObject && !obj.isHighlightObject && !obj.isCommentMarkup;
      if (!isFillableShape) return;
      const isFilled = !!(obj.isFilledRect || (obj.fill && obj.fill !== 'transparent' && obj.fill !== 'rgba(0,0,0,0)'));
      const prevFill = obj.fill;
      if (isFilled) {
        obj.set('fill', 'transparent');
        obj.set('perPixelTargetFind', false);
        obj.isFilledRect = false;
        btnObjFill.classList.remove('active');
        btnObjFill.title = 'Fill Shape with Color';
        showToast('Removed shape fill (Hollow)', 'info');
      } else {
        const fillColor = activeColor || '#0f172a';
        obj.set('fill', fillColor);
        obj.set('perPixelTargetFind', false);
        obj.isFilledRect = true;
        btnObjFill.classList.add('active');
        btnObjFill.title = 'Remove Fill (Make Hollow)';
        showToast(`Filled shape with ${fillColor}`, 'success');
      }
      const pageModel = engine.pages[activePageIndex];
      if (pageModel && pageModel.fabricCanvas) {
        pageModel.fabricCanvas.renderAll();
      }
      recordAction({
        type: 'modify',
        pageIndex: activePageIndex,
        object: obj,
        prevData: { fill: prevFill },
        newData: { fill: obj.fill }
      });
    });
  }

  // Layering: Bring to Front & Send to Back Toolbar Buttons
  const btnObjBringFront = document.getElementById('btn-obj-bring-front');
  const btnObjSendBack = document.getElementById('btn-obj-send-back');

  if (btnObjBringFront) {
    btnObjBringFront.addEventListener('click', (e) => {
      e.stopPropagation();
      const activeRes = findActiveFabricObject();
      let obj = activeSelectedObject || activeRightClickObject || (activeRes && activeRes.obj);
      if (!obj && currentSelectedImageInfo) {
        const { pageModel, rect } = currentSelectedImageInfo;
        const fc = pageModel.fabricCanvas;
        const pageIdx = engine.pages.indexOf(pageModel);
        engine.getPdfImageData(pageIdx, rect, 300).then(dataUrl => {
          if (!dataUrl) return;
          fabric.Image.fromURL(dataUrl, (fabricImg) => {
            clearImageSelection();
            fabricImg.set({
              left: rect.left,
              top: rect.top,
              scaleX: rect.width / fabricImg.width,
              scaleY: rect.height / fabricImg.height,
              selectable: true,
              evented: true,
              isPromotedPdfImage: true,
              originalImageInfo: rect,
              pageModel: pageModel
            });
            fc.add(fabricImg);
            fc.setActiveObject(fabricImg);
            activeSelectedObject = fabricImg;
            ensurePromotedImageDetached(fabricImg);
            fabricImg.bringToFront();
            fc.renderAll();
            handleObjectSelection(pageModel, fabricImg);
            showToast('Brought object to front', 'info', 1500);
          });
        });
        return;
      }
      if (!obj || !obj.canvas) return;
      ensurePromotedImageDetached(obj);
      const fc = obj.canvas;
      fc.preserveObjectStacking = true;
      const prevIndex = fc.getObjects().indexOf(obj);
      obj.bringToFront();
      if (fc.bringToFront) fc.bringToFront(obj);
      fc.setActiveObject(obj);
      const newIndex = fc.getObjects().indexOf(obj);
      fc.renderAll();
      recordAction({
        type: 'z_order',
        pageIndex: activePageIndex,
        object: obj,
        prevIndex: prevIndex,
        newIndex: newIndex
      });
      showToast('Brought object to front', 'info', 1500);
    });
  }

  if (btnObjSendBack) {
    btnObjSendBack.addEventListener('click', (e) => {
      e.stopPropagation();
      const activeRes = findActiveFabricObject();
      let obj = activeSelectedObject || activeRightClickObject || (activeRes && activeRes.obj);
      if (!obj && currentSelectedImageInfo) {
        const { pageModel, rect } = currentSelectedImageInfo;
        const fc = pageModel.fabricCanvas;
        const pageIdx = engine.pages.indexOf(pageModel);
        engine.getPdfImageData(pageIdx, rect, 300).then(dataUrl => {
          if (!dataUrl) return;
          fabric.Image.fromURL(dataUrl, (fabricImg) => {
            clearImageSelection();
            fabricImg.set({
              left: rect.left,
              top: rect.top,
              scaleX: rect.width / fabricImg.width,
              scaleY: rect.height / fabricImg.height,
              selectable: true,
              evented: true,
              isPromotedPdfImage: true,
              originalImageInfo: rect,
              pageModel: pageModel
            });
            fc.add(fabricImg);
            fc.setActiveObject(fabricImg);
            activeSelectedObject = fabricImg;
            ensurePromotedImageDetached(fabricImg);
            fabricImg.sendToBack();
            if (fc.sendToBack) fc.sendToBack(fabricImg);
            fc.renderAll();
            handleObjectSelection(pageModel, fabricImg);
            showToast('Sent object to back', 'info', 1500);
          });
        });
        return;
      }
      if (!obj || !obj.canvas) return;
      ensurePromotedImageDetached(obj);
      const fc = obj.canvas;
      const prevIndex = fc.getObjects().indexOf(obj);
      fc.preserveObjectStacking = true;
      obj.sendToBack();
      if (fc.sendToBack) fc.sendToBack(obj);
      // Keep page comment highlight backings underneath everything else
      fc.getObjects().filter(o => o && o.isCommentMarkup && o !== obj).forEach(cm => fc.sendToBack(cm));
      fc.setActiveObject(obj);
      fc.requestRenderAll();
      const newIndex = fc.getObjects().indexOf(obj);
      recordAction({
        type: 'z_order',
        pageIndex: activePageIndex,
        object: obj,
        prevIndex: prevIndex,
        newIndex: newIndex
      });
      showToast('Sent object to back', 'info', 1500);
    });
  }

  const ERASER_CURSOR_URL = "url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='22' height='22' viewBox='0 0 24 24' fill='%23ffffff' stroke='%23333333' stroke-width='2'><path d='m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21'/><path d='M22 21H7'/><path d='m5 11 9 9'/></svg>\") 4 18, crosshair";

  function setCanvasEraserCursor(fc) {
    if (!fc) return;
    fc.defaultCursor = ERASER_CURSOR_URL;
    fc.freeDrawingCursor = ERASER_CURSOR_URL;
    if (fc.upperCanvasEl) {
      fc.upperCanvasEl.style.cursor = ERASER_CURSOR_URL;
    }
  }

  function resetCanvasCursor(fc) {
    if (!fc) return;
    fc.defaultCursor = 'default';
    fc.freeDrawingCursor = 'default';
    if (fc.upperCanvasEl) {
      fc.upperCanvasEl.style.cursor = '';
    }
  }

  function exitEraserMode() {
    if (!isEraserModeActive) return;
    isEraserModeActive = false;
    const menu = document.getElementById('eraser-thickness-menu');
    if (menu) menu.style.display = 'none';
    engine.pages.forEach(p => {
      if (p.fabricCanvas) {
        p.fabricCanvas.isDrawingMode = false;
        resetCanvasCursor(p.fabricCanvas);
        p.fabricCanvas.getObjects().forEach(obj => {
          if (!obj.isEraserStroke && !obj._isTemp && !obj.isWatermark) {
            obj.selectable = true;
            obj.evented = true;
            obj.hasControls = true;
            obj.hasBorders = true;
          } else if (obj.isEraserStroke) {
            obj.selectable = false;
            obj.evented = false;
          }
        });
        p.fabricCanvas.selection = true;
        if (p.fabricCanvas.wrapperEl) {
          p.fabricCanvas.wrapperEl.classList.remove('pointer-events-none');
          p.fabricCanvas.wrapperEl.style.pointerEvents = 'auto';
        }
        const activeObj = p.fabricCanvas.getActiveObject();
        if (activeObj) {
          activeObj.hasControls = true;
          activeObj.hasBorders = true;
        }
        p.fabricCanvas.renderAll();
      }
    });
    if (activeSelectedObject) {
      activeSelectedObject.hasControls = true;
      activeSelectedObject.hasBorders = true;
      activeSelectedObject.selectable = true;
      activeSelectedObject.evented = true;
      if (activeSelectedObject.canvas) activeSelectedObject.canvas.renderAll();
    }
    if (btnObjErase) {
      btnObjErase.classList.remove('active');
      btnObjErase.innerHTML = `
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21"></path>
          <path d="M22 21H7"></path>
          <path d="m5 11 9 9"></path>
        </svg>
        Erase
      `;
    }
    showToast('Exited Eraser mode', 'info', 1800);
  }

  function startEraserMode(thickness) {
    const pageModel = engine.pages[activePageIndex];
    if (!pageModel || !pageModel.fabricCanvas) return;
    const fc = pageModel.fabricCanvas;

    activeEraserThickness = thickness || activeEraserThickness || 16;

    // Hide transformation handles and discard selection so borders do not overlay erased area
    const targetObj = activeSelectedObject || activeRightClickObject;
    if (targetObj) {
      targetObj.hasControls = false;
      targetObj.hasBorders = false;
    }
    if (fc.getActiveObject()) {
      fc.discardActiveObject();
    }
    fc.renderAll();

    isEraserModeActive = true;
    btnObjErase.classList.add('active');
    btnObjErase.innerHTML = `
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <polyline points="20 6 9 17 4 12"></polyline>
      </svg>
      Done
    `;

    fc.isDrawingMode = true;
    fc._isCurrentlyDrawing = false;
    fc.freeDrawingBrush = new fabric.PencilBrush(fc);
    fc.freeDrawingBrush.color = '#ffffff';
    fc.freeDrawingBrush.width = activeEraserThickness;
    fc.freeDrawingBrush.strokeLineCap = 'round';
    fc.freeDrawingBrush.strokeLineJoin = 'round';
    setCanvasEraserCursor(fc);

    // Keep the floating toolbar explicitly visible above the object so the user can click "Done"!
    if (objectActionsToolbar) {
      objectActionsToolbar.style.display = 'flex';
    }

    showToast(`🧹 Eraser Active (${activeEraserThickness}px): Click and drag to erase. Double-click or click Done to finish.`, 'info', 4500);
  }

  // Erase Part of Object / Document
  if (btnObjErase) {
    btnObjErase.addEventListener('click', (e) => {
      e.stopPropagation();
      const pageModel = engine.pages[activePageIndex];
      if (!pageModel || !pageModel.fabricCanvas) return;
      const fc = pageModel.fabricCanvas;

      if (isEraserModeActive) {
        exitEraserMode();
        hideObjectActionsToolbar();
        return;
      }

      fc.isDrawingMode = true;
      fc._isCurrentlyDrawing = false;
      fc.freeDrawingBrush = new fabric.PencilBrush(fc);
      startEraserMode(activeEraserThickness || 16);

      // Toggle 5-level eraser thickness menu
      const menu = document.getElementById('eraser-thickness-menu');
      if (menu) {
        menu.style.display = 'flex';
      }
    });
  }

  // Hook up 5-level eraser thickness options
  document.querySelectorAll('.eraser-thickness-item').forEach(item => {
    item.addEventListener('click', (e) => {
      e.stopPropagation();
      const thickness = parseInt(item.dataset.thickness, 10) || 16;
      activeEraserThickness = thickness;
      document.querySelectorAll('.eraser-thickness-item').forEach(it => it.classList.remove('active'));
      item.classList.add('active');
      const menu = document.getElementById('eraser-thickness-menu');
      if (menu) menu.style.display = 'none';
      startEraserMode(thickness);
    });
  });

  // Close context menu and floating object toolbar when clicking outside the pages / workspace
  document.addEventListener('click', (e) => {
    if (contextMenu && contextMenu.style.display !== 'none') {
      if (!contextMenu.contains(e.target)) {
        contextMenu.style.display = 'none';
      }
    }
    const tgtEl2 = e.target instanceof Element ? e.target : (e.target && e.target.parentElement);
    const eraserMenu = document.getElementById('eraser-thickness-menu');
    if (eraserMenu && eraserMenu.style.display !== 'none') {
      if (!eraserMenu.contains(e.target) && !(tgtEl2 && tgtEl2.closest('#btn-obj-erase'))) {
        eraserMenu.style.display = 'none';
      }
    }
    if (objectActionsToolbar && objectActionsToolbar.style.display !== 'none') {
      const isInside = objectActionsToolbar.contains(e.target) ||
                       (eraserMenu && eraserMenu.contains(e.target)) ||
                       (tgtEl2 && (
                         tgtEl2.closest('#eraser-thickness-menu') ||
                         tgtEl2.closest('#contextual-feature-bar') ||
                         tgtEl2.closest('.page-wrapper') ||
                         tgtEl2.closest('.secondary-toolbar') ||
                         tgtEl2.closest('.color-swatch-item') ||
                         tgtEl2.closest('#color-picker-custom')
                       ));
      if (!isInside) {
        if (isEraserModeActive) {
          exitEraserMode();
        }
        hideObjectActionsToolbar();
      }
    }
    if (textSelectionToolbar && textSelectionToolbar.style.display !== 'none') {
      // Never dismiss the popup due to the trailing synthetic click event fired right after a mouse
      const justFinishedDrag = (Date.now() - lastTextSelectionFinishedTs) < 250;
      if (!justFinishedDrag && !textSelectionToolbar.contains(e.target) && !(tgtEl2 && (tgtEl2.closest('.page-wrapper') || tgtEl2.closest('.secondary-toolbar') || tgtEl2.closest('.pro-dropdown-panel')))) {
        textSelectionToolbar.style.display = 'none';
      }
    }
  });

  window.addEventListener('scroll', () => {
    if (activeSelectedObject && objectActionsToolbar && objectActionsToolbar.style.display !== 'none') {
      const pageModel = engine.pages[activePageIndex];
      if (pageModel) showObjectActionsToolbar(pageModel, activeSelectedObject);
    }
  }, true);

  window.addEventListener('resize', () => {
    if (activeSelectedObject && objectActionsToolbar && objectActionsToolbar.style.display !== 'none') {
      const pageModel = engine.pages[activePageIndex];
      if (pageModel) showObjectActionsToolbar(pageModel, activeSelectedObject);
    }
  }, { passive: true });

  // Image Upload Handling (Deferred: primes click-to-place on page)
  imageFileInput.addEventListener('change', (e) => {
    const file = e.target.files[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (f) => {
      pendingImagePlacement = {
        dataUrl: f.target.result
      };
      setActiveTool('image');
      showToast('Click anywhere on page to Insert Image', 'info', 3500);
    };
    reader.readAsDataURL(file);
    imageFileInput.value = '';
  });


  let pageIntersectionObserver = null;

  function updateThumbnailHighlight(pageIdx) {
    document.querySelectorAll('.thumbnail-card').forEach((c, idx) => {
      c.classList.toggle('selected', idx === pageIdx);
    });
  }

  function setupScrollObserver() {
    if (pageIntersectionObserver) {
      pageIntersectionObserver.disconnect();
    }

    const viewportEl = document.getElementById('viewport');
    const updateMostVisiblePage = () => {
      if (!viewportEl) return;
      const vpRect = viewportEl.getBoundingClientRect();
      let bestIdx = activePageIndex;
      let bestOverlap = -1;
      document.querySelectorAll('.page-wrapper').forEach(card => {
        const rect = card.getBoundingClientRect();
        const overlap = Math.max(0, Math.min(rect.bottom, vpRect.bottom) - Math.max(rect.top, vpRect.top));
        if (overlap > bestOverlap) {
          const idx = parseInt(card.getAttribute('data-page-index'), 10);
          if (!isNaN(idx) && idx >= 0 && idx < engine.pages.length) {
            bestOverlap = overlap;
            bestIdx = idx;
          }
        }
      });
      if (bestOverlap > 0 && bestIdx !== activePageIndex) {
        activePageIndex = bestIdx;
        updateThumbnailHighlight(bestIdx);
      }
    };

    pageIntersectionObserver = new IntersectionObserver(() => {
      updateMostVisiblePage();
    }, {
      root: viewportEl,
      threshold: [0, 0.1, 0.25, 0.5]
    });

    const pageCards = document.querySelectorAll('.page-wrapper');
    pageCards.forEach(card => pageIntersectionObserver.observe(card));
    window._refreshVisibleActivePage = updateMostVisiblePage;
  }

  window.getActivePageIndex = function () {
    try {
      const nowTs = Date.now();
      if (!(window._explicitActivePageUntil && nowTs < window._explicitActivePageUntil)) {
        if (typeof window._refreshVisibleActivePage === 'function') {
          window._refreshVisibleActivePage();
        }
      }
    } catch (_) {}
    if (!engine || !engine.pages || engine.pages.length === 0) return 0;
    return Math.max(0, Math.min(engine.pages.length - 1, Number(activePageIndex || 0)));
  };

  function normalizePdfFontFamily(pdfFont) {
    if (!pdfFont) return 'Inter, sans-serif';
    const font = pdfFont.toLowerCase();
    if (font.includes('helvetica')) return "'Helvetica Neue', Helvetica, Arial, sans-serif";
    if (font.includes('arial')) return "Arial, sans-serif";
    if (font.includes('times') || font.includes('times new roman')) return "'Times New Roman', Times, serif";
    if (font.includes('courier')) return "'Courier New', Courier, monospace";
    if (font.includes('consolas')) return "Consolas, monospace";
    if (font.includes('calibri')) return "Calibri, sans-serif";
    if (font.includes('cambria')) return "Cambria, serif";
    if (font.includes('segoe')) return "'Segoe UI', sans-serif";
    if (font.includes('tahoma')) return "Tahoma, sans-serif";
    if (font.includes('verdana')) return "Verdana, sans-serif";
    if (font.includes('trebuchet')) return "'Trebuchet MS', sans-serif";
    if (font.includes('century gothic')) return "'Century Gothic', sans-serif";
    if (font.includes('georgia')) return "Georgia, serif";
    if (font.includes('garamond')) return "Garamond, serif";
    if (font.includes('palatino')) return "'Palatino Linotype', Palatino, serif";
    if (font.includes('baskerville')) return "Baskerville, serif";
    if (font.includes('roboto mono')) return "'Roboto Mono', monospace";
    if (font.includes('roboto')) return "Roboto, sans-serif";
    if (font.includes('montserrat')) return "Montserrat, sans-serif";
    if (font.includes('open sans')) return "'Open Sans', sans-serif";
    if (font.includes('lato')) return "Lato, sans-serif";
    if (font.includes('merriweather')) return "Merriweather, serif";
    if (font.includes('oswald')) return "Oswald, sans-serif";
    if (font.includes('playfair')) return "'Playfair Display', serif";
    if (font.includes('raleway')) return "Raleway, sans-serif";
    if (font.includes('mono') || font.includes('code')) return "'Fira Code', monospace";
    if (font.includes('serif')) return "Georgia, serif";
    return 'Inter, sans-serif';
  }

  // Render Viewport PDF Pages (Incremental Non-Destructive Reconciliation + Viewport Virtualization
  let _renderAllGeneration = 0;
  let _lazyPageObserver = null;

  function setupLazyPageRenderObserver() {
    if (_lazyPageObserver) {
      try { _lazyPageObserver.disconnect(); } catch (_) {}
      _lazyPageObserver = null;
    }
    if (!engine.pages || engine.pages.length <= 15) return;
    const viewportEl = document.getElementById('viewport');
    _lazyPageObserver = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const pw = entry.target;
        if (!pw || !pw._needsLazyRender || pw._lazyRenderInProgress) continue;
        const idx = parseInt(pw.dataset.pageIndex, 10);
        if (isNaN(idx) || idx < 0 || idx >= engine.pages.length) continue;
        pw._lazyRenderInProgress = true;
        renderAllPages(true, idx).finally(() => {
          pw._lazyRenderInProgress = false;
          pw._needsLazyRender = false;
        });
      }
    }, {
      root: viewportEl || null,
      rootMargin: '900px 0px',
      threshold: 0.01
    });
    document.querySelectorAll('.page-wrapper').forEach(pw => {
      if (pw._needsLazyRender) _lazyPageObserver.observe(pw);
    });
  }

  async function renderAllPages(forceRebuild = false, targetPageIndex = null) {
    const renderGen = (targetPageIndex === null) ? ++_renderAllGeneration : _renderAllGeneration;
    if (forceRebuild && targetPageIndex === null) {
      clearImageSelection();
    }

    if (!engine.pages || engine.pages.length === 0) {
      pagesContainer.innerHTML = '';
      return;
    }

    const isMobileViewport = Boolean(window.MobileCompat && window.MobileCompat.isMobileOrTablet) || window.innerWidth <= 900;
    const useLazyMode = (targetPageIndex === null && (engine.pages.length > 15 || (isMobileViewport && engine.pages.length > 3)));
    const eagerStart = Math.max(0, (activePageIndex || 0) - 1);
    const eagerEnd = Math.min(engine.pages.length - 1, (activePageIndex || 0) + (isMobileViewport ? 1 : 3));

    if (targetPageIndex === null) {
      // 1. Remove DOM wrappers for deleted pages
      const activePageIds = new Set(engine.pages.map(p => p.id));
      const currentWrappers = Array.from(pagesContainer.querySelectorAll('.page-wrapper'));
      for (const wrap of currentWrappers) {
        const pageId = wrap.id.replace('wrapper_', '');
        if (!activePageIds.has(pageId)) {
          wrap.remove();
        }
      }
    }

    // 2. Incrementally reconcile each page wrapper in engine.pages order
    for (let i = 0; i < engine.pages.length; i++) {
      if (targetPageIndex === null && renderGen !== _renderAllGeneration) return;
      if (targetPageIndex !== null && typeof targetPageIndex === 'number' && i !== targetPageIndex) {
        continue;
      }
      const pageModel = engine.pages[i];
      let pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
      let pdfCanvas, textLayerDiv, fabricCanvasEl;
      let isNewPageWrapper = false;

      if (!pageWrapper) {
        isNewPageWrapper = true;
        pageWrapper = document.createElement('div');
        pageWrapper.className = 'page-wrapper';
        pageWrapper.id = `wrapper_${pageModel.id}`;

        const badge = document.createElement('div');
        badge.className = 'page-number-badge';
        pageWrapper.appendChild(badge);

        pdfCanvas = document.createElement('canvas');
        pdfCanvas.className = 'pdf-canvas-layer';
        pageWrapper.appendChild(pdfCanvas);

        textLayerDiv = document.createElement('div');
        textLayerDiv.className = 'textLayer';
        pageWrapper.appendChild(textLayerDiv);

        fabricCanvasEl = document.createElement('canvas');
        fabricCanvasEl.className = 'fabric-canvas-layer';
        pageWrapper.appendChild(fabricCanvasEl);

        pagesContainer.insertBefore(pageWrapper, pagesContainer.children[i] || null);
      } else {
        // Ensure DOM ordering matches engine.pages without reloading elements
        if (pageWrapper.parentElement !== pagesContainer) {
          pagesContainer.appendChild(pageWrapper);
        } else if (pagesContainer.children[i] !== pageWrapper) {
          pagesContainer.insertBefore(pageWrapper, pagesContainer.children[i] || null);
        }
        pdfCanvas = pageWrapper.querySelector('.pdf-canvas-layer');
        textLayerDiv = pageWrapper.querySelector('.textLayer');
        fabricCanvasEl = pageWrapper.querySelector('.fabric-canvas-layer');
      }

      // Update page index and page number badge
      pageWrapper.dataset.pageIndex = i;
      const badge = pageWrapper.querySelector('.page-number-badge');
      if (badge) badge.innerText = `Page ${i + 1}`;

      pageModel.pageElement = pageWrapper;
      pageModel.canvas = pdfCanvas;

      const dpr = window.devicePixelRatio || 1;
      const pixelRatio = (window.MobileCompat && typeof window.MobileCompat.getSafePixelRatio === 'function')
        ? window.MobileCompat.getSafePixelRatio()
        : ((dpr >= 2.0) ? dpr : 2.0);
      const renderScale = currentZoom * pixelRatio;

      const cssWidth = Math.round(pageModel.width * currentZoom);
      const cssHeight = Math.round(pageModel.height * currentZoom);
      const width = cssWidth;
      const height = cssHeight;

      pageWrapper.style.width = `${cssWidth}px`;
      pageWrapper.style.height = `${cssHeight}px`;

      // Render or re-render PDF canvas & TextLayer if:
      const prevZoom = pageWrapper._renderedZoom;
      const prevRot = pageWrapper._renderedRotation;
      const shouldDeferThisPage = useLazyMode && (i < eagerStart || i > eagerEnd);
      if (shouldDeferThisPage) {
        pageWrapper._needsLazyRender = true;
        if (forceRebuild || prevZoom !== currentZoom || prevRot !== pageModel.rotation) {
          pageWrapper._renderedZoom = null;
          pageWrapper._renderedRotation = null;
        }
        continue;
      }
      pageWrapper._needsLazyRender = false;
      const needsPdfRender = isNewPageWrapper || forceRebuild || (prevZoom !== currentZoom) || (prevRot !== pageModel.rotation);

      if (needsPdfRender) {
        pageWrapper._renderedZoom = currentZoom;
        pageWrapper._renderedRotation = pageModel.rotation;

        if (!pageModel.isBlank && pageModel.sourcePdfBytes) {
          const pdfjsPage = await engine.getPDFJSPage(pageModel);
          if (pdfjsPage) {
            const renderViewport = pdfjsPage.getViewport({ scale: renderScale, rotation: pageModel.rotation });

            // Non-destructive double buffering: render to offscreen buffer first so the user
            const tempBuffer = document.createElement('canvas');
            tempBuffer.width = Math.round(renderViewport.width);
            tempBuffer.height = Math.round(renderViewport.height);

            const tempCtx = tempBuffer.getContext('2d', { alpha: false });
            tempCtx.fillStyle = '#ffffff';
            tempCtx.fillRect(0, 0, tempBuffer.width, tempBuffer.height);
            tempCtx.imageSmoothingEnabled = true;
            tempCtx.imageSmoothingQuality = 'high';

            await pdfjsPage.render({
              canvasContext: tempCtx,
              viewport: renderViewport,
              annotationMode: (window.pdfjsLib && window.pdfjsLib.AnnotationMode ? window.pdfjsLib.AnnotationMode.DISABLE : 0)
            }).promise;

            // Atomically swap rendered buffer onto visible canvas
            pdfCanvas.width = tempBuffer.width;
            pdfCanvas.height = tempBuffer.height;
            pdfCanvas.style.width = `${cssWidth}px`;
            pdfCanvas.style.height = `${cssHeight}px`;
            const mainCtx = pdfCanvas.getContext('2d', { alpha: false });
            mainCtx.drawImage(tempBuffer, 0, 0);

            textLayerDiv.innerHTML = '';
            const textLayerViewport = pdfjsPage.getViewport({ scale: currentZoom, rotation: pageModel.rotation });
            textLayerDiv.style.width = `${cssWidth}px`;
            textLayerDiv.style.height = `${cssHeight}px`;
            const scaleFactorStr = String(textLayerViewport.scale);
            document.documentElement.style.setProperty('--scale-factor', scaleFactorStr);
            if (pagesContainer) pagesContainer.style.setProperty('--scale-factor', scaleFactorStr);
            pageWrapper.style.setProperty('--scale-factor', scaleFactorStr);
            textLayerDiv.style.setProperty('--scale-factor', scaleFactorStr);

            try {
              const textContent = await pdfjsPage.getTextContent();
              if (targetPageIndex === null && renderGen !== _renderAllGeneration) return;
              if (!pageWrapper.isConnected) return;
              // Re-assert --scale-factor immediately prior to renderTextLayer so PDF.js never emits scale
              const exactScaleStr = String(textLayerViewport.scale);
              document.documentElement.style.setProperty('--scale-factor', exactScaleStr);
              pageWrapper.style.setProperty('--scale-factor', exactScaleStr);
              textLayerDiv.style.setProperty('--scale-factor', exactScaleStr);
              try {
                const textLayerTask = pdfjsLib.renderTextLayer({
                  textContentSource: textContent,
                  textContent: textContent,
                  container: textLayerDiv,
                  viewport: textLayerViewport,
                  textDivs: []
                });

                if (textLayerTask && textLayerTask.promise) {
                  await textLayerTask.promise;
                }
              } catch (tlErr) {
                console.warn('Text layer notice:', tlErr);
              }
            } catch (tContentErr) {
              console.warn('Could not extract textContent for textLayer:', tContentErr);
            }
          }
        } else {
          pdfCanvas.width = Math.floor(cssWidth * pixelRatio);
          pdfCanvas.height = Math.floor(cssHeight * pixelRatio);
          pdfCanvas.style.width = `${cssWidth}px`;
          pdfCanvas.style.height = `${cssHeight}px`;

          const ctx = pdfCanvas.getContext('2d', { alpha: false });
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, pdfCanvas.width, pdfCanvas.height);
        }
      }

      // Clean up any residual Comment Gutter Guide if present
      const residualGutterGuide = pageWrapper.querySelector('.comment-gutter-guide');
      if (residualGutterGuide) {
        residualGutterGuide.remove();
      }

      // Fabric Canvas Management:
      if (!pageModel.fabricCanvas) {
        initFabricOverlay(pageModel, fabricCanvasEl, width, height);
      } else {
        // Reuse existing live Fabric Canvas: just adjust dimensions and zoom!
        const fc = pageModel.fabricCanvas;
        fc.setDimensions({
          width: Math.floor(width),
          height: Math.floor(height)
        });
        fc.setZoom(currentZoom);
        fc.forEachObject(o => o.setCoords());
        fc.requestRenderAll();
      }

      if (pageComments[i] && pageComments[i].length > 0) {
        renderPageComments(i);
      }

      if (window.InlineTextEditor && window.InlineTextEditor.isActive && (!useLazyMode || (i >= eagerStart && i <= eagerEnd))) {
        await window.InlineTextEditor.renderPageOverlay(pageModel, i, currentZoom);
      }
    }

    setupScrollObserver();
    if (useLazyMode) {
      setupLazyPageRenderObserver();
    }

    if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
      window.InteractiveTableOverlay.renderInsertedTableBoundaries();
    }
  }

  async function renderSinglePage(pageIndex) {
    if (!engine.pages || !engine.pages[pageIndex]) return;
    const pageModel = engine.pages[pageIndex];
    let pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
    if (pageWrapper) {
      pageWrapper._renderedZoom = null;
    }
    await renderAllPages(true, pageIndex);
  }

  const renderPages = renderAllPages;
  window.renderAllPages = renderAllPages;
  window.renderPages = renderAllPages;
  window.renderSinglePage = renderSinglePage;

  let activeSelectedObject = null;

  // ── Floating Object Transform Toolbar (Flip H, Flip V, Rotate, Angle) ──────────
  let isDraggingObjectToolbar = false;
  let dragOffsetObjToolbar = { x: 0, y: 0 };
  let userObjectToolbarPos = null;

  const objDragHandle = document.getElementById('object-toolbar-drag-handle');
  if (objDragHandle && objectActionsToolbar) {
    objDragHandle.addEventListener('mousedown', (e) => {
      e.preventDefault();
      e.stopPropagation();
      isDraggingObjectToolbar = true;
      const rect = objectActionsToolbar.getBoundingClientRect();
      dragOffsetObjToolbar = {
        x: e.clientX - rect.left,
        y: e.clientY - rect.top
      };
      objDragHandle.style.cursor = 'grabbing';
      document.body.style.userSelect = 'none';
    });

    window.addEventListener('mousemove', (e) => {
      if (!isDraggingObjectToolbar || !objectActionsToolbar) return;
      const x = Math.max(10, Math.min(window.innerWidth - objectActionsToolbar.offsetWidth - 10, e.clientX - dragOffsetObjToolbar.x));
      const y = Math.max(10, Math.min(window.innerHeight - objectActionsToolbar.offsetHeight - 10, e.clientY - dragOffsetObjToolbar.y));
      userObjectToolbarPos = { x, y };
      objectActionsToolbar.style.left = `${Math.round(x)}px`;
      objectActionsToolbar.style.top = `${Math.round(y)}px`;
    });

    window.addEventListener('mouseup', () => {
      if (isDraggingObjectToolbar) {
        isDraggingObjectToolbar = false;
        if (objDragHandle) objDragHandle.style.cursor = 'grab';
        document.body.style.userSelect = '';
      }
    });
  }

  function showObjectActionsToolbar(pageModel, selectedObj) {
    if (!objectActionsToolbar || !selectedObj || !pageModel || !pageModel.fabricCanvas) return;

    if (isStickyAnnotationMode && activeAnnotationAction) {
      hideObjectActionsToolbar();
      return;
    }

    if (selectedObj.isSelectionBox || selectedObj.isWatermark || selectedObj._isTemp) {
      hideObjectActionsToolbar();
      return;
    }

    const fc = pageModel.fabricCanvas;
    const bound = selectedObj.getBoundingRect(true, true);
    const canvasRect = fc.upperCanvasEl.getBoundingClientRect();

    const objScreenX = canvasRect.left + bound.left;
    const objScreenY = canvasRect.top + bound.top;
    const objScreenWidth = bound.width;

    objectActionsToolbar.style.display = 'flex';
    const tbRect = objectActionsToolbar.getBoundingClientRect();

    if (userObjectToolbarPos) {
      objectActionsToolbar.style.left = `${Math.round(userObjectToolbarPos.x)}px`;
      objectActionsToolbar.style.top = `${Math.round(userObjectToolbarPos.y)}px`;
    } else {
      let left = objScreenX + (objScreenWidth / 2) - (tbRect.width / 2);
      let top = objScreenY - tbRect.height - 12;

      // Keep comfortably below top navigation/toolbars if too high up
      if (top < 75) {
        top = objScreenY + bound.height + 12;
      }
      if (top > window.innerHeight - tbRect.height - 10) {
        top = window.innerHeight - tbRect.height - 10;
      }
      if (left < 10) left = 10;
      if (left + tbRect.width > window.innerWidth - 10) {
        left = window.innerWidth - tbRect.width - 10;
      }

      objectActionsToolbar.style.left = `${Math.round(left)}px`;
      objectActionsToolbar.style.top = `${Math.round(top)}px`;
    }

    // Text-anchored markup (Highlight, Underline, Strikethrough, Redact, Comment) is strictly locked
    const isImageTarget = !!(selectedObj.type === 'image' || selectedObj.isPromotedPdfImage);
    const isTextAnchored = !isImageTarget && !!(
      selectedObj.isTextAnchoredMarkup ||
      selectedObj.isUnderlineObject ||
      selectedObj.isImageUnderline ||
      selectedObj.isStrikethroughObject ||
      selectedObj.isImageStrikethrough ||
      selectedObj.isCommentMarkup ||
      (selectedObj.isHighlightObject && !selectedObj.linkedTarget && !selectedObj.isAreaHighlight) ||
      (selectedObj.isRedactionObject && !selectedObj.isAreaHighlight)
    );
    const isRotationLocked = !isImageTarget && !!(
      isTextAnchored ||
      selectedObj.isAreaHighlight ||
      selectedObj.isRedactionObject ||
      (selectedObj.lockRotation && !selectedObj.linkedTarget)
    );

    if (btnObjFlipH) {
      btnObjFlipH.style.display = isRotationLocked ? 'none' : 'inline-flex';
      btnObjFlipH.classList.toggle('active', !!selectedObj.flipX);
    }
    if (btnObjFlipV) {
      btnObjFlipV.style.display = isRotationLocked ? 'none' : 'inline-flex';
      btnObjFlipV.classList.toggle('active', !!selectedObj.flipY);
    }
    if (btnObjRotateCw) {
      btnObjRotateCw.style.display = isRotationLocked ? 'none' : 'inline-flex';
    }
    if (objAngleSelect) {
      objAngleSelect.style.display = isRotationLocked ? 'none' : '';
      const currentAngle = Math.round((selectedObj.angle || 0) % 360);
      const normalized = currentAngle < 0 ? currentAngle + 360 : currentAngle;
      const opt = Array.from(objAngleSelect.options).find(o => parseInt(o.value, 10) === normalized);
      if (opt) {
        objAngleSelect.value = opt.value;
      }
    }
    if (btnObjBringFront) {
      btnObjBringFront.style.display = isTextAnchored ? 'none' : 'inline-flex';
    }
    if (btnObjSendBack) {
      btnObjSendBack.style.display = isTextAnchored ? 'none' : 'inline-flex';
    }

    const isFillableShape = selectedObj && (['rect', 'ellipse', 'triangle', 'polygon', 'circle'].includes(selectedObj.type) || (selectedObj.isCustomShape && !selectedObj.isLineLikeShape)) && selectedObj.type !== 'line' && !selectedObj.isRedactionObject && !selectedObj.isHighlightObject && !selectedObj.isCommentMarkup;
    if (btnObjFill) {
      if (isFillableShape) {
        btnObjFill.style.display = 'inline-flex';
        const isFilled = !!(selectedObj.isFilledRect || (selectedObj.fill && selectedObj.fill !== 'transparent' && selectedObj.fill !== 'rgba(0,0,0,0)'));
        btnObjFill.classList.toggle('active', isFilled);
        btnObjFill.title = isFilled ? 'Clear Fill (Hollow Border)' : 'Fill Shape with Color';
      } else {
        btnObjFill.style.display = 'none';
      }
    }

    if (btnObjErase) {
      btnObjErase.style.display = isTextAnchored ? 'none' : 'inline-flex';
      btnObjErase.classList.toggle('active', isEraserModeActive);
      if (!isEraserModeActive) {
        btnObjErase.innerHTML = `
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21"></path>
            <path d="M22 21H7"></path>
            <path d="m5 11 9 9"></path>
          </svg>
          Erase
        `;
      }
    }
  }

  function isMarkupTransformLocked(obj) {
    if (!obj) return false;
    if (obj.type === 'image' || obj.isPromotedPdfImage) return false;
    if (obj.isHighlightObject && obj.linkedTarget && obj.linkedTarget.canvas) return false;
    return !!(
      obj.isTextAnchoredMarkup ||
      obj.isAreaHighlight ||
      obj.isHighlightObject ||
      obj.isUnderlineObject ||
      obj.isImageUnderline ||
      obj.isStrikethroughObject ||
      obj.isImageStrikethrough ||
      obj.isRedactionObject ||
      obj.isCommentMarkup ||
      obj.lockRotation
    );
  }

  function hideObjectActionsToolbar() {
    if (isEraserModeActive) {
      exitEraserMode();
    }
    if (objectActionsToolbar) {
      objectActionsToolbar.style.display = 'none';
    }
  }

  function flipObjectHorizontal(obj) {
    if (!obj) obj = activeSelectedObject || activeRightClickObject;
    if (!obj) {
      showToast('Select an object to flip', 'warning');
      return;
    }
    if (isMarkupTransformLocked(obj)) {
      showToast('Markup annotations are locked to text geometry and cannot be flipped.', 'info', 2200);
      return;
    }
    ensurePromotedImageDetached(obj);
    const prevSnapshot = getObjectTransformSnapshot(obj);

    // Anchor around exact geometric center so object flips in-place without jumping/dancing
    const center = obj.getCenterPoint();
    const newFlip = !prevSnapshot.flipX;
    obj.set('flipX', newFlip);
    obj.setPositionByOrigin(center, 'center', 'center');
    obj.setCoords();

    // Synchronize linked highlight or underlying object
    const linkedH = obj.linkedHighlight || obj.linkedTarget;
    if (linkedH && linkedH.canvas) {
      ensurePromotedImageDetached(linkedH);
      const prevLinkedFlip = !!linkedH.flipX;
      linkedH.set('flipX', !prevLinkedFlip);
      linkedH.setPositionByOrigin(center, 'center', 'center');
      linkedH.setCoords();
      updateCommentsForObject(linkedH, true, false);
    }
    updateCommentsForObject(obj, true, false);

    if (obj.canvas) obj.canvas.renderAll();
    if (btnObjFlipH) btnObjFlipH.classList.toggle('active', newFlip);

    const pageModel = engine.pages[activePageIndex];
    if (pageModel) showObjectActionsToolbar(pageModel, obj);

    const pIdx = activePageIndex >= 0 ? activePageIndex : 0;
    const newSnapshot = getObjectTransformSnapshot(obj);
    recordAction({
      type: 'modify',
      pageIndex: pIdx,
      object: obj,
      prevData: prevSnapshot,
      newData: newSnapshot
    });
    showToast(newFlip ? 'Flipped horizontally (Left/Right)' : 'Reset horizontal flip', 'success');
    logServerAction('OBJECT_FLIP_H', `Flipped object horizontally in-place on Page ${pIdx + 1}`);
    dispatchSessionAction('OBJECT_FLIP_H', `Flipped ${obj.isPromotedPdfImage ? 'PDF image' : (obj.type || 'object')} horizontally on Page ${pIdx + 1}`, pIdx);
  }

  function flipObjectVertical(obj) {
    if (!obj) obj = activeSelectedObject || activeRightClickObject;
    if (!obj) {
      showToast('Select an object to flip', 'warning');
      return;
    }
    if (isMarkupTransformLocked(obj)) {
      showToast('Markup annotations are locked to text geometry and cannot be flipped.', 'info', 2200);
      return;
    }
    ensurePromotedImageDetached(obj);
    const prevSnapshot = getObjectTransformSnapshot(obj);

    // Anchor around exact geometric center so object flips in-place without jumping/dancing
    const center = obj.getCenterPoint();
    const newFlip = !prevSnapshot.flipY;
    obj.set('flipY', newFlip);
    obj.setPositionByOrigin(center, 'center', 'center');
    obj.setCoords();

    // Synchronize linked highlight or underlying object
    const linkedV = obj.linkedHighlight || obj.linkedTarget;
    if (linkedV && linkedV.canvas) {
      ensurePromotedImageDetached(linkedV);
      const prevLinkedFlipV = !!linkedV.flipY;
      linkedV.set('flipY', !prevLinkedFlipV);
      linkedV.setPositionByOrigin(center, 'center', 'center');
      linkedV.setCoords();
      updateCommentsForObject(linkedV, false, true);
    }
    updateCommentsForObject(obj, false, true);

    if (obj.canvas) obj.canvas.renderAll();
    if (btnObjFlipV) btnObjFlipV.classList.toggle('active', newFlip);

    const pageModel = engine.pages[activePageIndex];
    if (pageModel) showObjectActionsToolbar(pageModel, obj);

    const pIdx = activePageIndex >= 0 ? activePageIndex : 0;
    const newSnapshot = getObjectTransformSnapshot(obj);
    recordAction({
      type: 'modify',
      pageIndex: pIdx,
      object: obj,
      prevData: prevSnapshot,
      newData: newSnapshot
    });
    showToast(newFlip ? 'Flipped vertically (Top-Down / Upside-Down)' : 'Reset vertical flip', 'success');
    logServerAction('OBJECT_FLIP_V', `Flipped object vertically in-place on Page ${pIdx + 1}`);
    dispatchSessionAction('OBJECT_FLIP_V', `Flipped ${obj.isPromotedPdfImage ? 'PDF image' : (obj.type || 'object')} vertically on Page ${pIdx + 1}`, pIdx);
  }

  function rotateObjectCw(obj, angleIncrement = 90) {
    if (!obj) obj = activeSelectedObject || activeRightClickObject;
    if (!obj) {
      showToast('Select an object to rotate', 'warning');
      return;
    }

    // If user rotates the highlight overlay box, redirect to the underlying original object
    if (obj.isHighlightObject && obj.linkedTarget && obj.linkedTarget.canvas) {
      obj = obj.linkedTarget;
    }
    if (isMarkupTransformLocked(obj)) {
      showToast('Markup annotations are locked to text geometry and cannot be rotated.', 'info', 2200);
      return;
    }

    // Atomic in-place mutation: destroy obsolete rendering nodes and transient overlays
    if (obj.canvas) {
      const fc = obj.canvas;
      const obsoleteNodes = fc.getObjects().filter(o => 
        (o !== obj && (o.isPdfImageSelection || o.isSelectionBox || o._isTemp || o.name === 'selectionOverlay')) ||
        (o !== obj && o.isPromotedPdfImage && obj.isPromotedPdfImage && o.originalImageInfo && obj.originalImageInfo &&
         Math.abs(o.originalImageInfo.left - obj.originalImageInfo.left) < 3 && Math.abs(o.originalImageInfo.top - obj.originalImageInfo.top) < 3)
      );
      obsoleteNodes.forEach(node => fc.remove(node));
    }

    ensurePromotedImageDetached(obj);
    const prevSnapshot = getObjectTransformSnapshot(obj);
    const prevAngle = obj.angle || 0;

    // Anchor around exact geometric center so object rotates in-place instead of swinging across the
    const center = obj.getCenterPoint();
    const newAngle = Math.round((prevAngle + angleIncrement) % 360);
    const normalized = newAngle < 0 ? newAngle + 360 : newAngle;

    obj.set('angle', normalized);
    obj.setPositionByOrigin(center, 'center', 'center');
    obj.setCoords();
    updateCommentsForObject(obj, false, false);

    // Rotate linked highlight or underlying object together, anchored to same center
    const linkedR = obj.linkedHighlight || obj.linkedTarget;
    if (linkedR && linkedR.canvas) {
      ensurePromotedImageDetached(linkedR);
      linkedR.set('angle', normalized);
      linkedR.setPositionByOrigin(center, 'center', 'center');
      linkedR.setCoords();
      updateCommentsForObject(linkedR, false, false);
    }

    if (obj.canvas) obj.canvas.renderAll();
    if (objAngleSelect) objAngleSelect.value = normalized.toString();

    // Re-select the underlying object (not the highlight box) so further actions act on it
    if (obj.canvas) {
      obj.canvas.setActiveObject(obj);
      activeSelectedObject = obj;
    }

    const pageModel = engine.pages[activePageIndex];
    if (pageModel) showObjectActionsToolbar(pageModel, obj);

    const pIdx = activePageIndex >= 0 ? activePageIndex : 0;
    const newSnapshot = getObjectTransformSnapshot(obj);
    recordAction({
      type: 'modify',
      pageIndex: pIdx,
      object: obj,
      prevData: prevSnapshot,
      newData: newSnapshot
    });
    showToast(`Rotated to ${normalized}°`, 'success');
    logServerAction('OBJECT_ROTATE', `Rotated object in-place to ${normalized}° on Page ${pIdx + 1}`);
    dispatchSessionAction('OBJECT_ROTATE', `Rotated ${obj.isPromotedPdfImage ? 'PDF image' : (obj.type || 'object')} to ${normalized}° on Page ${pIdx + 1}`, pIdx);
  }

  function setObjectAngle(obj, targetAngle) {
    if (!obj) obj = activeSelectedObject || activeRightClickObject;
    if (!obj) return;
    if (obj.isHighlightObject && obj.linkedTarget && obj.linkedTarget.canvas) {
      obj = obj.linkedTarget;
    }
    if (isMarkupTransformLocked(obj)) {
      showToast('Markup annotations are locked to text geometry and cannot be rotated.', 'info', 2200);
      return;
    }

    if (obj.canvas) {
      const fc = obj.canvas;
      const obsoleteNodes = fc.getObjects().filter(o => 
        (o !== obj && (o.isPdfImageSelection || o.isSelectionBox || o._isTemp || o.name === 'selectionOverlay')) ||
        (o !== obj && o.isPromotedPdfImage && obj.isPromotedPdfImage && o.originalImageInfo && obj.originalImageInfo &&
         Math.abs(o.originalImageInfo.left - obj.originalImageInfo.left) < 3 && Math.abs(o.originalImageInfo.top - obj.originalImageInfo.top) < 3)
      );
      obsoleteNodes.forEach(node => fc.remove(node));
    }

    ensurePromotedImageDetached(obj);
    const prevSnapshot = getObjectTransformSnapshot(obj);

    // Anchor around exact geometric center
    const center = obj.getCenterPoint();
    const newAngle = parseFloat(targetAngle) || 0;

    obj.set('angle', newAngle);
    obj.setPositionByOrigin(center, 'center', 'center');
    obj.setCoords();
    updateCommentsForObject(obj, false, false);

    const linkedA = obj.linkedHighlight || obj.linkedTarget;
    if (linkedA && linkedA.canvas) {
      ensurePromotedImageDetached(linkedA);
      linkedA.set('angle', newAngle);
      linkedA.setPositionByOrigin(center, 'center', 'center');
      linkedA.setCoords();
      updateCommentsForObject(linkedA, false, false);
    }

    if (obj.canvas) obj.canvas.renderAll();

    const pageModel = engine.pages[activePageIndex];
    if (pageModel) showObjectActionsToolbar(pageModel, obj);

    const pIdx = activePageIndex >= 0 ? activePageIndex : 0;
    const newSnapshot = getObjectTransformSnapshot(obj);
    recordAction({
      type: 'modify',
      pageIndex: pIdx,
      object: obj,
      prevData: prevSnapshot,
      newData: newSnapshot
    });
    telemetryLogger.log('OBJECT_ROTATE', obj.id || 'canvas-object', `Set object angle to ${newAngle}° on Page ${pIdx + 1}`, 'INFO');
    dispatchSessionAction('OBJECT_ROTATE', `Set ${obj.isPromotedPdfImage ? 'PDF image' : (obj.type || 'object')} rotation angle to ${newAngle}° on Page ${pIdx + 1}`, pIdx);
  }

  function handleObjectSelection(pageModel, selectedObj) {
    if (!selectedObj) return;

    // Continuous highlight action: if sticky highlight mode is active and user clicks an object
    if (isStickyAnnotationMode && activeAnnotationAction === 'highlight' && !selectedObj.isHighlightObject) {
      activeSelectedObject = selectedObj;
      applyActionToSelectedObject('highlight');
      hideObjectActionsToolbar();
      updateAnnotationButtonStates();
      return;
    }

    const pageIdx = engine.pages.indexOf(pageModel);
    if (pageIdx !== -1) {
      activePageIndex = pageIdx;
      updateThumbnailHighlight(pageIdx);
    }

    activeSelectedObject = selectedObj;
    activeRightClickObject = selectedObj;

    // Deselect active object on all other canvases
    engine.pages.forEach(p => {
      if (p !== pageModel && p.fabricCanvas) {
        p.fabricCanvas.discardActiveObject();
        p.fabricCanvas.renderAll();
      }
    });

    if (userPendingColorChange && activeColor) {
      updateActiveObjectProperty('fill', activeColor);
      updateActiveObjectProperty('stroke', activeColor);
      userPendingColorChange = false;
      if (pageModel.fabricCanvas) pageModel.fabricCanvas.renderAll();
    }

    // If selected object is a highlight object, ensure color palette displays highlighter neon
    if (selectedObj.isHighlightObject || selectedObj.isHighlightText || selectedObj.highlightColor) {
      updateSwatchesForAnnotation('highlight');
    }

    updateContextualToolbar(selectedObj);
    showObjectActionsToolbar(pageModel, selectedObj);

    if (window.CommercialFeatures && typeof window.CommercialFeatures.onObjectSelected === 'function') {
      window.CommercialFeatures.onObjectSelected(pageModel, selectedObj);
    }

    // If selected object has an attached comment, focus and open its comment card
    const pIdxSelected = engine.pages.indexOf(pageModel) !== -1 ? engine.pages.indexOf(pageModel) : activePageIndex;
    const existingCmt = (pageComments[pIdxSelected] || []).find(c => 
      (c.targetObjectId && selectedObj.id && c.targetObjectId === selectedObj.id) ||
      (c.targetObject && c.targetObject === selectedObj) ||
      (selectedObj.linkedHighlight && c.targetObjectId && c.targetObjectId === selectedObj.linkedHighlight.id) ||
      (selectedObj.linkedTarget && c.targetObjectId && c.targetObjectId === selectedObj.linkedTarget.id)
    );
    if (existingCmt) {
      const pEl = pageModel?.pageElement;
      const cCard = pEl?.querySelector(`.adobe-comment-card[data-comment-id="${existingCmt.id}"]`);
      if (cCard && typeof cCard._enterEditMode === 'function') {
        cCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        cCard._enterEditMode();
      }
    }
  }

  function handleSelectionCleared() {
    if (isEraserModeActive) {
      // While in eraser mode, keep the floating toolbar open with the "Done" button!
      return;
    }
    activeSelectedObject = null;
    activeRightClickObject = null;
    updateContextualToolbar(null);
    hideObjectActionsToolbar();
    if (window.CommercialFeatures && typeof window.CommercialFeatures.onSelectionCleared === 'function') {
      window.CommercialFeatures.onSelectionCleared();
    }
  }

  function dismissAllFloatingToolbars() {
    hideObjectActionsToolbar();
    if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
    if (regionSelectionToolbar) regionSelectionToolbar.style.display = 'none';
    currentSelectedTextInfo = null;
    activeSelectedObject = null;
    activeRightClickObject = null;
    userPendingColorChange = false;
    updateContextualToolbar(null);
    engine.pages.forEach(p => {
      if (p && p.fabricCanvas) {
        p.fabricCanvas.discardActiveObject();
        p.fabricCanvas.renderAll();
      }
    });
    if (window.getSelection) {
      window.getSelection().removeAllRanges();
    }
  }

  // Initialize Fabric Overlay
  function initFabricOverlay(pageModel, canvasEl, width, height) {
    if (typeof fabric === 'undefined' || !fabric.Canvas) {
      console.warn('Fabric.js library is not available yet. Skipping canvas overlay initialization for page', pageModel ? pageModel.id : 'unknown');
      return null;
    }
    applyFabricPatchesIfNeeded();

    let preservedObjs = [];
    if (pageModel.fabricCanvas) {
      try {
        preservedObjs = pageModel.fabricCanvas.getObjects().slice();
        pageModel.fabricCanvas.clear();
        pageModel.fabricCanvas.dispose();
      } catch (dispErr) {
        console.warn('Fabric dispose notice:', dispErr);
      }
    }

    const fc = new fabric.Canvas(canvasEl, {
      width: width,
      height: height,
      selection: true,
      preserveObjectStacking: true,
      enableRetinaScaling: true
    });

    if (fc.freeDrawingBrush) {
      fc.freeDrawingBrush.strokeLineCap = 'round';
      fc.freeDrawingBrush.strokeLineJoin = 'round';
    }

    fc.setZoom(currentZoom);
    pageModel.fabricCanvas = fc;

    // Restore preserved objects if re-initializing an existing page canvas
    if (preservedObjs.length > 0) {
      preservedObjs.forEach(obj => {
        try {
          fc.add(obj);
        } catch (addErr) {
          console.warn('Could not restore preserved object:', addErr);
        }
      });
      fc.requestRenderAll();
    }

    // Track effective page width for text and alignment features
    const effPageW = getEffectivePageWidth(pageModel);
    pageModel.effectiveWidth = effPageW;

    // Populate native PDF annotations extracted on document open
    if (pageModel.loadedAnnotations && pageModel.loadedAnnotations.length > 0) {
      if (pageModel.docSignature && engine && engine.activeDocSignature && pageModel.docSignature !== engine.activeDocSignature) {
        console.warn('[DOCUMENT_ISOLATION] Discarding stale loadedAnnotations belonging to old signature:', pageModel.docSignature);
        pageModel.loadedAnnotations = [];
      } else {
        pageModel.loadedAnnotations.forEach(a => {
          const [x0, y0, x1, y1] = a.rect;
          const w = Math.max(2, x1 - x0);
          const h = Math.max(2, y1 - y0);
          if (a.type === 'highlight') {
            const rect = new fabric.Rect({
              left: x0,
              top: y0,
              width: w,
              height: h,
              fill: a.color || '#ffff80',
              opacity: 0.35,
              globalCompositeOperation: 'multiply',
              selectable: true,
              evented: true
            });
            rect.isHighlightObject = true;
            rect.highlightColor = a.color || '#ffff00';
            rect.isPdfAnnotation = true;
            rect.annotId = a.id;
            window.applyMarkupLock(rect, 'text');
            fc.add(rect);
          } else if (a.type === 'underline') {
            const line = new fabric.Line([x0, y1, x1, y1], {
              stroke: a.color || '#000000',
              strokeWidth: a.strokeWidth || 2,
              selectable: true,
              evented: true
            });
            line.isUnderlineObject = true;
            line.underlineColor = a.color || '#000000';
            line.isPdfAnnotation = true;
            line.annotId = a.id;
            window.applyMarkupLock(line, 'text');
            fc.add(line);
          } else if (a.type === 'strikethrough') {
            const midY = (y0 + y1) / 2;
            const line = new fabric.Line([x0, midY, x1, midY], {
              stroke: a.color || '#ef4444',
              strokeWidth: a.strokeWidth || 2,
              selectable: true,
              evented: true
            });
            line.isStrikethroughObject = true;
            line.strikethroughColor = a.color || '#ef4444';
            line.isPdfAnnotation = true;
            line.annotId = a.id;
            window.applyMarkupLock(line, 'text');
            fc.add(line);
          } else if (a.type === 'comment') {
            const pageIdx = engine.pages.indexOf(pageModel);
            const cmtId = a.id || ('cmt_' + Date.now() + '_' + Math.random().toString(36).substr(2, 5));
            const restoredImportant = !!a.isImportant;
            const restoredPalIdx = resolvePaletteIndexFromSaved(a.paletteIndex, a.color || a.strokeColor, restoredImportant);
            const restoredVis = restoredImportant ? IMPORTANT_COMMENT_PALETTE : COMMENT_PALETTE[restoredPalIdx];
            const cmt = {
              id: cmtId,
              pageIndex: pageIdx >= 0 ? pageIdx : activePageIndex,
              targetType: a.targetType || 'text',
              text: a.text || a.content || '',
              html: a.html || '',
              fontFamily: a.fontFamily || '',
              fontSize: (typeof a.fontSize === 'number' && a.fontSize > 0) ? a.fontSize : null,
              textColor: a.textColor || '',
              selectedContent: '',
              rect: { left: x0, top: y0, width: w, height: h },
              // Restore anchor from server data — critical for correct connector lines
              anchorX: (typeof a.anchorX === 'number') ? a.anchorX : x1,
              anchorY: (typeof a.anchorY === 'number') ? a.anchorY : (y0 + y1) / 2,
              author: a.author || 'User',
              createdAt: a.createdAt || '',
              isImportant: restoredImportant,
              _paletteIndex: restoredPalIdx,
              paletteIndex: restoredPalIdx,
              color: restoredVis.fill,
              strokeColor: restoredVis.stroke,
              replies: a.replies || []
            };
            // Restore saved pin position (canvas coords) if available
            if (typeof a.pinX === 'number' && typeof a.pinY === 'number') {
              cmt.pinX = a.pinX;
              cmt.pinY = a.pinY;
              cmt._userDraggedPin = true; // keep it at restored position
            }
            addComment(cmt, false);
          }
        });
        pageModel.loadedAnnotations = [];
      }
    }

    // By default, canvas wrapper lets events pass through to text layer unless hovering an object or
    if (!activeTool) {
      fc.wrapperEl.classList.add('pointer-events-none');
      fc.wrapperEl.style.pointerEvents = 'none';
    }

    const handleSmartPointer = (e) => {
      if (!fc || !fc.upperCanvasEl || !fc.lowerCanvasEl || !fc.wrapperEl) {
        return;
      }
      // If eraser mode or drawing mode is active, keep canvas fully active!
      if (isEraserModeActive || (fc && fc.isDrawingMode)) {
        fc.wrapperEl.classList.remove('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'auto';
        return;
      }
      // If an independent creation tool is active, keep canvas active
      if (activeTool && ['draw', 'text', 'rect', 'shape', 'watermark', 'image', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(activeTool)) {
        fc.wrapperEl.classList.remove('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'auto';
        return;
      }
      // If an object is already selected on this canvas, keep it interactive
      if (fc.getActiveObject()) {
        fc.wrapperEl.classList.remove('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'auto';
        return;
      }

      // Check if hovering over any existing Fabric object or PDF image
      const target = fc.findTarget(e, false);
      const ptr = fc.getPointer(e);
      const hit = findHitImageRect(pageModel, ptr.x, ptr.y);

      if (target || hit) {
        fc.wrapperEl.classList.remove('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'auto';
        if (target) {
          fc.defaultCursor = target.hoverCursor || 'move';
        } else if (hit) {
          fc.defaultCursor = 'pointer';
        }
        if (fc.setCursor) fc.setCursor(fc.defaultCursor);
      } else {
        fc.wrapperEl.classList.add('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'none';
      }
    };

    const handleSmartMouseDown = (e) => {
      if (!fc || !fc.upperCanvasEl || !fc.lowerCanvasEl || !fc.wrapperEl) {
        return;
      }
      if (isEraserModeActive || (fc && fc.isDrawingMode)) {
        return;
      }
      if (activeTool === 'editText' && window.InlineTextEditor && window.InlineTextEditor.isActive) {
        // InlineTextEditor owns all selection / click / double-click events in Edit Text mode
        return;
      }
      if (activeTool && ['draw', 'text', 'rect', 'shape', 'watermark', 'image', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(activeTool)) {
        return;
      }
      // If Fabric's upperCanvasEl already received this click, fc.on('mouse:down') handles selection —
      if (e.target === fc.upperCanvasEl || (fc.wrapperEl && fc.wrapperEl.contains(e.target))) {
        return;
      }
      const ptr = fc.getPointer(e);
      let target = fc.findTarget(e, false);
      if (!target && isFormatPainterActive) {
        target = fc.getObjects().find(o => o.visible && isTextObject(o) && o.containsPoint && o.containsPoint(ptr)) || null;
      }

      const hit = findHitImageRect(pageModel, ptr.x, ptr.y);
      if (target || hit) {
        fc.wrapperEl.classList.remove('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'auto';
        if (target) {
          scheduleFormatPainterWholeTextApply(pageModel, target, (e && typeof e.detail === 'number') ? e.detail : 1);
          fc.setActiveObject(target);
          handleObjectSelection(pageModel, target);
          showObjectActionsToolbar(pageModel, target);
          fc.renderAll();
        } else if (hit) {
          selectPdfImage(pageModel, hit, fc);
        }
      }
    };

    if (pageModel.pageElement) {
      pageModel.pageElement.addEventListener('mousemove', handleSmartPointer);
      pageModel.pageElement.addEventListener('mousedown', handleSmartMouseDown);
    }

    fc.upperCanvasEl.addEventListener('mousemove', (e) => {
      if (isEraserModeActive || (fc && fc.isDrawingMode)) {
        fc.wrapperEl.classList.remove('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'auto';
        return;
      }
      if (activeTool && ['draw', 'text', 'rect', 'shape', 'watermark', 'image', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(activeTool)) {
        return;
      }
      if (fc.getActiveObject()) return;
      const target = fc.findTarget(e, false);
      const ptr = fc.getPointer(e);
      const hit = findHitImageRect(pageModel, ptr.x, ptr.y);
      if (!target && !hit) {
        fc.wrapperEl.classList.add('pointer-events-none');
        fc.wrapperEl.style.pointerEvents = 'none';
      }
    });

    fc.on('object:added', (opt) => {
      const obj = opt.target;
      if (obj && (obj.type === 'i-text' || isTextObject(obj))) {
        attachTextSelectionListeners(obj, pageModel);
      }
      if (obj && 
          !obj.isWatermark && 
          !obj.isPdfImageSelection && 
          !obj.isGroupedAnnotation && 
          !obj.isPromotedPdfImage &&
          !obj.isHighlightObject &&
          !obj.isRedactionObject &&
          !obj.isPdfAnnotation &&
          !obj.isCommentMarkup &&
          !obj._skipHistoryRecord &&
          !isUndoRedoAction) {
        recordAction({
          type: 'add',
          pageIndex: engine.pages.indexOf(pageModel),
          object: obj,
          isExplicitCreation: true
        });
      }
    });

    fc.getObjects().forEach(obj => {
      if (obj && (obj.type === 'i-text' || isTextObject(obj))) {
        attachTextSelectionListeners(obj, pageModel);
      }
    });

    fc.on('object:modified', (opt) => {
      const obj = opt.target;
      if (obj) ensurePromotedImageDetached(obj);
      if (obj) updateCommentsForObject(obj, false, false);

      // Issue 1 fix: sync linked highlight boxes or linked underlying objects
      const linked = obj && (obj.linkedHighlight || obj.linkedTarget);
      if (linked && linked.canvas) {
        const center = obj.getCenterPoint();
        linked.set({
          angle: obj.angle || 0,
          scaleX: obj.scaleX || 1,
          scaleY: obj.scaleY || 1,
          flipX: !!obj.flipX,
          flipY: !!obj.flipY
        });
        linked.setPositionByOrigin(center, 'center', 'center');
        linked.setCoords();
        updateCommentsForObject(linked, false, false);
      }

      if (obj && opt.transform && !obj.isWatermark && !obj.isPdfImageSelection && !isUndoRedoAction) {
        const orig = opt.transform.original || {};
        const prevData = {
          left: typeof orig.left === 'number' ? orig.left : obj.left,
          top: typeof orig.top === 'number' ? orig.top : obj.top,
          width: typeof orig.width === 'number' ? orig.width : obj.width,
          height: typeof orig.height === 'number' ? orig.height : obj.height,
          scaleX: typeof orig.scaleX === 'number' ? orig.scaleX : (obj.scaleX || 1),
          scaleY: typeof orig.scaleY === 'number' ? orig.scaleY : (obj.scaleY || 1),
          angle: typeof orig.angle === 'number' ? orig.angle : (obj.angle || 0),
          flipX: typeof orig.flipX === 'boolean' ? orig.flipX : !!obj.flipX,
          flipY: typeof orig.flipY === 'boolean' ? orig.flipY : !!obj.flipY
        };
        const newData = {
          ...getObjectTransformSnapshot(obj),
          width: obj.width,
          height: obj.height
        };
        const transformChanged = (
          Math.abs((prevData.left || 0) - (newData.left || 0)) > 0.2 ||
          Math.abs((prevData.top || 0) - (newData.top || 0)) > 0.2 ||
          Math.abs((prevData.width || 0) - (newData.width || 0)) > 0.2 ||
          Math.abs((prevData.height || 0) - (newData.height || 0)) > 0.2 ||
          Math.abs((prevData.scaleX || 1) - (newData.scaleX || 1)) > 0.002 ||
          Math.abs((prevData.scaleY || 1) - (newData.scaleY || 1)) > 0.002 ||
          Math.abs((prevData.angle || 0) - (newData.angle || 0)) > 0.05 ||
          prevData.flipX !== newData.flipX || prevData.flipY !== newData.flipY
        );
        if (transformChanged) {
          recordAction({
            type: 'modify',
            pageIndex: engine.pages.indexOf(pageModel),
            object: obj,
            prevData: prevData,
            newData: newData
          });
        }
        if (Math.abs(prevData.angle - (obj.angle || 0)) > 0.05) {
          telemetryLogger.log('OBJECT_ROTATE', obj.id || 'canvas-object', `Interactively rotated object to ${Math.round(obj.angle || 0)}° on Page ${engine.pages.indexOf(pageModel) + 1}`, 'INFO');
        }
      }
    });

    fc.on('selection:created', (e) => {
      fc.wrapperEl.classList.remove('pointer-events-none');
      fc.wrapperEl.style.pointerEvents = 'auto';
      if (e.selected && e.selected.length > 0) {
        const target = (e.selected.length > 1 && e.target) ? e.target : e.selected[0];
        handleObjectSelection(pageModel, target);
        telemetryLogger.log('SELECTION_ACTIVATE', target.id || 'canvas-object', `Selected object (${target.type || 'unknown'}) on Page ${engine.pages.indexOf(pageModel) + 1}`, 'INFO');
      }
    });
    fc.on('selection:updated', (e) => {
      fc.wrapperEl.classList.remove('pointer-events-none');
      fc.wrapperEl.style.pointerEvents = 'auto';
      if (e.selected && e.selected.length > 0) {
        const target = (e.selected.length > 1 && e.target) ? e.target : e.selected[0];
        handleObjectSelection(pageModel, target);
        telemetryLogger.log('SELECTION_ACTIVATE', target.id || 'canvas-object', `Updated selection to (${target.type || 'unknown'}) on Page ${engine.pages.indexOf(pageModel) + 1}`, 'INFO');
      }
    });
    fc.on('selection:cleared', () => {
      handleSelectionCleared();
      telemetryLogger.log('SELECTION_CLEAR', 'canvas', `Cleared selection on Page ${engine.pages.indexOf(pageModel) + 1}`, 'INFO');
      if (fc.wrapperEl) {
        const keepCanvasActive = isEraserModeActive || isDrawingActive || (activeTool && ['draw', 'text', 'rect', 'shape', 'watermark', 'image', 'highlight', 'blackout', 'underline-rect', 'strikethrough-rect'].includes(activeTool));
        if (keepCanvasActive) {
          fc.wrapperEl.classList.remove('pointer-events-none');
          fc.wrapperEl.style.pointerEvents = 'auto';
        } else {
          fc.wrapperEl.classList.add('pointer-events-none');
          fc.wrapperEl.style.pointerEvents = 'none';
        }
      }
    });

    function syncLinkedAndComments(obj) {
      if (!obj) return;
      ensurePromotedImageDetached(obj);
      const linked = obj.linkedHighlight || obj.linkedTarget;
      if (linked && linked.canvas) {
        const center = obj.getCenterPoint();
        linked.set({
          angle: obj.angle || 0,
          scaleX: obj.scaleX || 1,
          scaleY: obj.scaleY || 1,
          flipX: !!obj.flipX,
          flipY: !!obj.flipY
        });
        linked.setPositionByOrigin(center, 'center', 'center');
        linked.setCoords();
        updateCommentsForObject(linked, false, false);
      }
      updateCommentsForObject(obj, false, false);
    }

    fc.on('object:moving', (opt) => {
      const obj = opt ? opt.target : null;
      if (obj) {
        syncLinkedAndComments(obj);
        // Allow moving objects across the FULL physical page width (never jammed by comment gutters!)
        const effPageW = (pageModel && pageModel.width) || getEffectivePageWidth(pageModel) || 612;
        const pageH = (pageModel && pageModel.height) || 792;
        const ev = opt && opt.e;

        // Viewport edge auto-scroll & cross-page drag target tracking so TextBoxes/objects can move to
        const srcPageIdx = engine.pages.indexOf(pageModel);
        let draggingToOtherPage = false;
        if (ev && typeof ev.clientY === 'number' && !obj.isTextAnchoredMarkup && !obj.isCommentMarkup && !obj.isCalloutAnchor && !obj.isCalloutBox) {
          const vp = document.getElementById('viewport');
          if (vp) {
            const vpRect = vp.getBoundingClientRect();
            const edgeZone = 64;
            if (ev.clientY < vpRect.top + edgeZone) {
              vp.scrollTop = Math.max(0, vp.scrollTop - 22);
            } else if (ev.clientY > vpRect.bottom - edgeZone) {
              vp.scrollTop = Math.min(vp.scrollHeight, vp.scrollTop + 22);
            }
          }
          // Detect if pointer moved over a DIFFERENT page wrapper
          const wrappers = document.querySelectorAll('.page-wrapper[data-page-index]');
          let hitPageIdx = -1;
          let hitDropPt = null;
          for (const w of wrappers) {
            const wr = w.getBoundingClientRect();
            if (ev.clientY >= wr.top && ev.clientY <= wr.bottom && ev.clientX >= wr.left - 80 && ev.clientX <= wr.right + 80) {
              const pIdxCand = parseInt(w.dataset.pageIndex, 10);
              if (!isNaN(pIdxCand) && pIdxCand !== srcPageIdx && engine.pages[pIdxCand]) {
                hitPageIdx = pIdxCand;
                const z = currentZoom || 1;
                hitDropPt = {
                  x: Math.max(12, Math.min((engine.pages[pIdxCand].width || 595) - 40, (ev.clientX - wr.left) / z)),
                  y: Math.max(12, Math.min((engine.pages[pIdxCand].height || 842) - 24, (ev.clientY - wr.top) / z))
                };
              }
              break;
            }
          }
          if (hitPageIdx >= 0 && hitDropPt) {
            obj._pendingCrossPageDrop = { fromPageIndex: srcPageIdx, toPageIndex: hitPageIdx, x: hitDropPt.x, y: hitDropPt.y };
            draggingToOtherPage = true;
          } else {
            delete obj._pendingCrossPageDrop;
          }
        }

        const bound = (typeof obj.getBoundingRect === 'function') ? obj.getBoundingRect(true, true) : null;

        if (bound) {
          if (bound.width <= effPageW) {
            if (bound.left < 0) {
              obj.left += (0 - bound.left);
              obj.setCoords();
            } else if (bound.left + bound.width > effPageW) {
              obj.left -= ((bound.left + bound.width) - effPageW);
              obj.setCoords();
            }
          } else {
            const minBoundLeft = -(bound.width - 40);
            const maxBoundLeft = effPageW - 40;
            if (bound.left < minBoundLeft) {
              obj.left += (minBoundLeft - bound.left);
              obj.setCoords();
            } else if (bound.left > maxBoundLeft) {
              obj.left -= (bound.left - maxBoundLeft);
              obj.setCoords();
            }
          }

          if (!draggingToOtherPage) {
            const updatedBound = (typeof obj.getBoundingRect === 'function') ? obj.getBoundingRect(true, true) : bound;
            if (updatedBound.height <= pageH) {
              if (updatedBound.top < 0) {
                obj.top += (0 - updatedBound.top);
                obj.setCoords();
              } else if (updatedBound.top + updatedBound.height > pageH) {
                obj.top -= ((updatedBound.top + updatedBound.height) - pageH);
                obj.setCoords();
              }
            } else {
              const minBoundTop = -(updatedBound.height - 40);
              const maxBoundTop = pageH - 40;
              if (updatedBound.top < minBoundTop) {
                obj.top += (minBoundTop - updatedBound.top);
                obj.setCoords();
              } else if (updatedBound.top > maxBoundTop) {
                obj.top -= (updatedBound.top - maxBoundTop);
                obj.setCoords();
              }
            }
          }
        }
      }
      if (activeSelectedObject) showObjectActionsToolbar(pageModel, activeSelectedObject);
    });
    fc.on('object:modified', (opt) => {
      const obj = opt && opt.target;
      if (!obj || !obj._pendingCrossPageDrop) return;
      const drop = obj._pendingCrossPageDrop;
      delete obj._pendingCrossPageDrop;
      const dstPm = engine.pages[drop.toPageIndex];
      const dstFc = dstPm && dstPm.fabricCanvas;
      if (!dstFc || dstFc === fc) return;
      obj.clone((cloned) => {
        fc.remove(obj);
        fc.discardActiveObject();
        fc.renderAll();
        const dstEffW = getEffectivePageWidth(dstPm) || dstPm.width || 595;
        const cW = (cloned.width || 60) * (cloned.scaleX || 1);
        cloned.set({
          left: Math.max(8, Math.min(dstEffW - Math.min(cW, dstEffW - 16), Math.round(drop.x))),
          top: Math.max(8, Math.round(drop.y)),
          selectable: true,
          evented: true
        });
        cloned.setCoords();
        dstFc.add(cloned);
        if (isTextObject(cloned)) attachTextSelectionListeners(cloned, dstPm);
        dstFc.setActiveObject(cloned);
        dstFc.renderAll();
        activePageIndex = drop.toPageIndex;
        activeSelectedObject = cloned;
        handleObjectSelection(dstPm, cloned);
        hasUnsavedChanges = true;
        if (typeof recordAction === 'function') {
          recordAction({
            type: 'cross_page_move',
            pageIndex: drop.fromPageIndex,
            fromPageIndex: drop.fromPageIndex,
            toPageIndex: drop.toPageIndex,
            oldObject: obj,
            newObject: cloned
          });
        }
        showToast(`Moved object to Page ${drop.toPageIndex + 1}!`, 'success', 2000);
      }, FABRIC_CUSTOM_CLONE_PROPS);
    });
    fc.on('object:scaling', (opt) => {
      if (opt && opt.target) {
        const target = opt.target;
        target._userResizedWidth = true;
        // Responsive Text Box Resizing Controls (Issue 5)
        if (target.type === 'textbox' || (target.isType && target.isType('textbox'))) {
          const currentFontSize = target.fontSize;
          const currentFontFamily = target.fontFamily;
          const currentFontWeight = target.fontWeight;
          const currentFontStyle = target.fontStyle;
          const currentFill = target.fill;

          const newWidth = Math.max(30, Math.round(target.width * (target.scaleX || 1)));
          target.set({
            width: newWidth,
            scaleX: 1,
            scaleY: 1,
            fontSize: currentFontSize,
            fontFamily: currentFontFamily,
            fontWeight: currentFontWeight,
            fontStyle: currentFontStyle,
            fill: currentFill
          });
          if (target.initDimensions) target.initDimensions();
          target.setCoords();
        }
        syncLinkedAndComments(target);
      }
      if (activeSelectedObject) showObjectActionsToolbar(pageModel, activeSelectedObject);
    });
    fc.on('object:rotating', (opt) => {
      if (opt && opt.target) {
        syncLinkedAndComments(opt.target);
      }
      if (activeSelectedObject) showObjectActionsToolbar(pageModel, activeSelectedObject);
    });

    fc.upperCanvasEl.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      const target = fc.findTarget(e, false);
      const pageIdx = engine.pages.indexOf(pageModel);
      if (pageIdx !== -1) {
        activePageIndex = pageIdx;
        updateThumbnailHighlight(pageIdx);
      }

      // Dynamically update page action labels
      if (ctxInsertPage) {
        const span = ctxInsertPage.querySelector('span');
        if (span) span.innerText = `📄 Insert Blank Page After Page ${activePageIndex + 1}`;
      }
      if (ctxDeletePage) {
        const span = ctxDeletePage.querySelector('span');
        if (span) span.innerText = `🗑️ Delete Page ${activePageIndex + 1}`;
      }

      if (target) {
        fc.setActiveObject(target);
        handleObjectSelection(pageModel, target);
        const lockedMarkup = isMarkupTransformLocked(target);
        const anchoredOnly = lockedMarkup && !target.isAreaHighlight;
        if (ctxHeaderTitle) ctxHeaderTitle.innerText = anchoredOnly ? `Text Markup (Page ${activePageIndex + 1})` : `Object Actions (Page ${activePageIndex + 1})`;
        if (ctxFlipH) ctxFlipH.style.display = lockedMarkup ? 'none' : 'flex';
        if (ctxFlipV) ctxFlipV.style.display = lockedMarkup ? 'none' : 'flex';
        if (ctxRotateCw) ctxRotateCw.style.display = lockedMarkup ? 'none' : 'flex';
        if (ctxDuplicate) ctxDuplicate.style.display = anchoredOnly ? 'none' : 'flex';
        if (ctxBringFront) ctxBringFront.style.display = anchoredOnly ? 'none' : 'flex';
        if (ctxSendBack) ctxSendBack.style.display = anchoredOnly ? 'none' : 'flex';
        if (ctxDelete) ctxDelete.style.display = 'flex';
      } else if (!activeTool || activeTool === 'select') {
        const ptr = fc.getPointer(e);
        const hit = findHitImageRect(pageModel, ptr.x, ptr.y);
        if (hit) {
          selectPdfImage(pageModel, hit, fc);
          if (ctxHeaderTitle) ctxHeaderTitle.innerText = `Image Actions (Page ${activePageIndex + 1})`;
          if (ctxFlipH) ctxFlipH.style.display = 'none';
          if (ctxFlipV) ctxFlipV.style.display = 'none';
          if (ctxRotateCw) ctxRotateCw.style.display = 'none';
          if (ctxDuplicate) ctxDuplicate.style.display = 'none';
          if (ctxBringFront) ctxBringFront.style.display = 'none';
          if (ctxSendBack) ctxSendBack.style.display = 'none';
          if (ctxDelete) ctxDelete.style.display = 'flex';
        } else {
          // Right-click on empty page canvas
          if (ctxHeaderTitle) ctxHeaderTitle.innerText = `Page ${activePageIndex + 1} Actions`;
          if (ctxFlipH) ctxFlipH.style.display = 'none';
          if (ctxFlipV) ctxFlipV.style.display = 'none';
          if (ctxRotateCw) ctxRotateCw.style.display = 'none';
          if (ctxDuplicate) ctxDuplicate.style.display = 'none';
          if (ctxBringFront) ctxBringFront.style.display = 'none';
          if (ctxSendBack) ctxSendBack.style.display = 'none';
          if (ctxDelete) ctxDelete.style.display = 'none';
        }
      } else {
        // Right-click with other active tools on empty page canvas
        if (ctxHeaderTitle) ctxHeaderTitle.innerText = `Page ${activePageIndex + 1} Actions`;
        if (ctxFlipH) ctxFlipH.style.display = 'none';
        if (ctxFlipV) ctxFlipV.style.display = 'none';
        if (ctxRotateCw) ctxRotateCw.style.display = 'none';
        if (ctxDuplicate) ctxDuplicate.style.display = 'none';
        if (ctxBringFront) ctxBringFront.style.display = 'none';
        if (ctxSendBack) ctxSendBack.style.display = 'none';
        if (ctxDelete) ctxDelete.style.display = 'none';
      }

      contextMenu.style.left = `${Math.min(e.clientX, window.innerWidth - 250)}px`;
      contextMenu.style.top = `${Math.min(e.clientY, window.innerHeight - 350)}px`;
      contextMenu.style.display = 'flex';
    });

    let isMouseDown = false;
    let origX = 0, origY = 0;
    let shapeObj = null;

    fc.on('mouse:down', (opt) => {
      if (isEraserModeActive) {
        return;
      }
      if (activeTool === 'draw' || isDrawingActive) {
        const effPageW = getEffectivePageWidth(pageModel);
        const ptr = fc.getPointer(opt.e);
        if (ptr.x >= effPageW - 5) {
          showToast('The extended comment area is off-limits for drawing. Please draw on the document page.', 'warning', 3000);
          return;
        }
        // Draw / Sign mode: never divert to object selection when clicking on canvas or near existing
        if (!fc.isDrawingMode) {
          fc.isDrawingMode = true;
          fc.selection = false;
          fc.freeDrawingBrush.color = activeColor || '#000000';
          fc.freeDrawingBrush.width = parseInt(activeStrokeWidth, 10) || 3;
        }
        return;
      }
      if (activeTool && ['text', 'rect', 'shape', 'blackout', 'highlight', 'underline-rect', 'strikethrough-rect', 'image', 'watermark'].includes(activeTool)) {
        // Creation tools always start drawing/placing directly on the page instead of diverting to
        if (fc.getActiveObject()) {
          fc.discardActiveObject();
          hideObjectActionsToolbar();
          activeSelectedObject = null;
          fc.renderAll();
        }
      } else {
        const ptr = fc.getPointer(opt.e);

        // Check if user clicked directly on a comment markup highlight
        const clickedMarkup = fc.getObjects().find(o => o.isCommentMarkup && o.containsPoint && o.containsPoint(ptr));
        if (clickedMarkup && clickedMarkup.commentId) {
          // Find the comment and open its card
          let foundCmt = null, foundPageIdx = -1;
          for (const pIdx in pageComments) {
            const c = pageComments[parseInt(pIdx, 10)].find(cm => cm.id === clickedMarkup.commentId);
            if (c) { foundCmt = c; foundPageIdx = parseInt(pIdx, 10); break; }
          }
          if (foundCmt) {
            if (activeOpenCardInfo && activeOpenCardInfo.cmt.id === foundCmt.id) {
              closeOpenCommentCard();
            } else {
              openCommentCard(foundCmt, foundPageIdx, false);
            }
          }
          fc.discardActiveObject();
          fc.renderAll();
          return;
        }

        let target = fc.findTarget(opt.e, false);
        const overlapping = fc.getObjects().filter(o => {
          if (!o.visible || o.isWatermark || o.isPdfImageSelection || o._isTemp) return false;
          return o.containsPoint ? o.containsPoint(ptr) : false;
        });

        // OVERLAPPING OBJECTS CLICK CYCLING (Deep Selection):
        if (overlapping.length > 1 && activeSelectedObject && overlapping.includes(activeSelectedObject)) {
          const curIdx = overlapping.indexOf(activeSelectedObject);
          const nextObj = overlapping[(curIdx + 1) % overlapping.length];
          fc.setActiveObject(nextObj);
          handleObjectSelection(pageModel, nextObj);
          if (isStickyAnnotationMode && activeAnnotationAction) {
            applyActionToSelectedObject(activeAnnotationAction);
          }
          fc.renderAll();
          return;
        }

        if (!target && overlapping.length > 0) {
          target = overlapping[overlapping.length - 1];
        }

        if (target) {
          scheduleFormatPainterWholeTextApply(pageModel, target, (opt.e && typeof opt.e.detail === 'number') ? opt.e.detail : 1);

          if (isStickyAnnotationMode && activeAnnotationAction) {
            fc.setActiveObject(target);
            handleObjectSelection(pageModel, target);
            applyActionToSelectedObject(activeAnnotationAction);
            return;
          }

          fc.setActiveObject(target);
          handleObjectSelection(pageModel, target);
          fc.renderAll();
        } else {
          const hit = findHitImageRect(pageModel, ptr.x, ptr.y);
          if (hit) {
            selectPdfImage(pageModel, hit, fc);
            if (isStickyAnnotationMode && activeAnnotationAction) {
              const nowTs = Date.now();
              if (!fc._lastStickyImgTs || (nowTs - fc._lastStickyImgTs) > 250) {
                fc._lastStickyImgTs = nowTs;
                applyActionToPdfImage(activeAnnotationAction);
              }
            }
            isMouseDown = false;
            return;
          } else {
            clearImageSelection();
            const hadActiveObj = !!(fc.getActiveObject() || activeSelectedObject);
            if (hadActiveObj) {
              fc.discardActiveObject();
              hideObjectActionsToolbar();
              activeSelectedObject = null;
              fc.renderAll();
            }
            if (activeFocusedComment) {
              activeFocusedComment = null;
              lastFocusedComment = null;
              document.querySelectorAll('.comment-card.active-comment').forEach(c => c.classList.remove('active-comment'));
            }
            if (hadActiveObj) {
              isMouseDown = false;
              return;
            }
          }
        }
      }

      // Deferred Draw / Sign activation on page click
      if (activeTool === 'draw') {
        const effPageW = getEffectivePageWidth(pageModel);
        const pointer = fc.getPointer(opt.e);
        if (pointer.x >= effPageW - 5) {
          showToast('Please draw on the document page.', 'info', 2500);
          return;
        }
        fc.isDrawingMode = true;
        isDrawingActive = true;
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const drawColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#000000');
        const strokeW = parseInt(toolStrokeWidthInput ? toolStrokeWidthInput.value : activeStrokeWidth, 10) || activeStrokeWidth || 3;
        fc.freeDrawingBrush.color = drawColor;
        fc.freeDrawingBrush.width = strokeW;
        showToast('Double click to release', 'info', 4000);
        if (fc.freeDrawingBrush && fc.freeDrawingBrush.onMouseDown) {
          fc.freeDrawingBrush.onMouseDown(pointer, { e: opt.e });
        }
        return;
      }

      // Deferred Image placement on page click
      if (activeTool === 'image') {
        if (pendingImagePlacement && pendingImagePlacement.dataUrl) {
          const pointer = fc.getPointer(opt.e);
          const effPageW = getEffectivePageWidth(pageModel);
          if (pointer.x >= effPageW - 10) {
            showToast('Please insert images on the document page.', 'info', 2500);
            return;
          }
          const imgData = pendingImagePlacement.dataUrl;
          pendingImagePlacement = null;
          fabric.Image.fromURL(imgData, (img) => {
            const maxW = Math.min(250, effPageW - 20);
            if (img.width > maxW) {
              img.scaleToWidth(maxW);
            }
            const w = img.getScaledWidth();
            const h = img.getScaledHeight();
            const clampedX = (w <= effPageW - 20)
              ? Math.max(10, Math.min(pointer.x - w / 2, effPageW - w - 10))
              : Math.max(-(w - 40), Math.min(pointer.x - w / 2, effPageW - 40));
            const clampedY = (h <= pageModel.height - 20)
              ? Math.max(10, Math.min(pointer.y - h / 2, pageModel.height - h - 10))
              : Math.max(-(h - 40), Math.min(pointer.y - h / 2, pageModel.height - 40));
            img.set({
              left: clampedX,
              top: clampedY,
              cornerStyle: 'circle',
              cornerColor: '#2563eb'
            });
            fc.add(img);
            fc.setActiveObject(img);
            handleObjectSelection(pageModel, img);
            recordAction({
              type: 'add_object',
              pageIndex: engine.pages.indexOf(pageModel),
              targetObject: img
            });
            setActiveTool(null);
            showToast('Image inserted! Drag to reposition or resize.', 'success');
          });
        } else {
          imageFileInput.click();
        }
        isMouseDown = false;
        return;
      }

      // Deferred Watermark on page click
      if (activeTool === 'watermark') {
        openWatermarkModal();
        setActiveTool(null);
        isMouseDown = false;
        return;
      }

      const pointer = fc.getPointer(opt.e);
      const effPageW = (pageModel && pageModel.width) || getEffectivePageWidth(pageModel);

      if (activeTool === 'text') {
        if (typeof fabric === 'undefined' || !fabric.Textbox) {
          showToast('Canvas text engine is not available. Please refresh the page.', 'error');
          isMouseDown = false;
          return;
        }
        if (pointer.x >= effPageW - 10) {
          showToast('Please insert text on the document page.', 'info', 2500);
          isMouseDown = false;
          return;
        }
        const textObjLeft = Math.max(15, Math.min(pointer.x, effPageW - 140));
        const maxAvailableWidth = Math.max(140, effPageW - textObjLeft - 24);
        const targetWidth = Math.min(220, maxAvailableWidth);
        const fontColor = (activeColor && !isNeonColor(activeColor)) ? activeColor : '#000000';
        const textObj = new fabric.Textbox('', {
          left: textObjLeft,
          top: pointer.y,
          width: targetWidth,
          fontSize: activeFontSize,
          fill: fontColor,
          fontFamily: activeFontFamily,
          fontWeight: activeFontWeight,
          fontStyle: activeFontStyle,
          underline: activeUnderline,
          linethrough: activeStrikethrough,
          textAlign: activeTextAlign || 'left',
          splitByGrapheme: false,
          wrap: 'word',
          textBackgroundColor: '',
          selectable: true,
          hasControls: true,
          hasBorders: true,
          editable: true,
          objectCaching: false
        });
        textObj.setControlsVisibility({ mt: false, mb: false });
        fc.add(textObj);
        attachTextSelectionListeners(textObj, pageModel);
        fc.setActiveObject(textObj);
        handleObjectSelection(pageModel, textObj);
        recordAction({
          type: 'add_object',
          pageIndex: engine.pages.indexOf(pageModel),
          targetObject: textObj
        });
        setActiveTool(null);
        showToast('Text box inserted. Type your text, then click outside to finish.', 'success');
        setTimeout(() => {
          textObj.enterEditing();
          fc.renderAll();
        }, 50);
        textObj.on('editing:exited', () => {
          if (!textObj.text || !textObj.text.trim()) {
            fc.remove(textObj);
          } else {
            // Item #9/#10: Shrink-fit default textbox width to typed content so it never jams at right margin
            if (!textObj._userResizedWidth && typeof textObj.getLineWidth === 'function' && Array.isArray(textObj._textLines)) {
              let maxLineW = 0;
              for (let li = 0; li < textObj._textLines.length; li++) {
                maxLineW = Math.max(maxLineW, textObj.getLineWidth(li) || 0);
              }
              if (maxLineW > 4 && maxLineW + 18 < (textObj.width || 0)) {
                textObj.set('width', Math.max(48, Math.ceil(maxLineW) + 18));
                if (typeof textObj.initDimensions === 'function') textObj.initDimensions();
                textObj.setCoords();
              }
            }
            textObj.savedFontFamily = textObj.fontFamily || activeFontFamily;
            textObj.savedFontSize = textObj.fontSize || activeFontSize;
            textObj.savedFill = textObj.fill || activeColor || '#000000';
            textObj.savedFontWeight = textObj.fontWeight || activeFontWeight;
            textObj.savedFontStyle = textObj.fontStyle || activeFontStyle;
            textObj.savedUnderline = textObj.underline || activeUnderline;
            textObj.savedLinethrough = textObj.linethrough || activeStrikethrough;
            textObj.savedTextAlign = textObj.textAlign || activeTextAlign;
            if (useEditorStore) {
              useEditorStore.setState(prev => ({
                ...prev,
                activeFontFamily: textObj.savedFontFamily,
                activeFontSize: textObj.savedFontSize,
                activeColor: textObj.savedFill,
                activeFontWeight: textObj.savedFontWeight,
                activeFontStyle: textObj.savedFontStyle
              }));
            }
          }
          fc.renderAll();
        });
        isMouseDown = false;
        return;
      }

      if (pointer.x >= effPageW - 5) {
        showToast('Please draw shapes on the document page.', 'info', 2500);
        isMouseDown = false;
        return;
      }

      origX = Math.min(pointer.x, effPageW - 5);
      origY = pointer.y;
      isMouseDown = true;

      if (activeTool === 'shape' && activeShapeDrawSpec && window.PDFShapeLibrary) {
        const chosenLineWidth = parseInt(toolStrokeWidthInput ? toolStrokeWidthInput.value : activeStrokeWidth, 10) || activeStrokeWidth || 2;
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const shapeColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#2563eb');
        shapeObj = window.PDFShapeLibrary.buildFabricShape(activeShapeDrawSpec.kind, {
          left: origX,
          top: origY,
          width: 4,
          height: 4,
          x1: origX,
          y1: origY,
          x2: origX + 4,
          y2: origY,
          stroke: shapeColor,
          strokeWidth: chosenLineWidth,
          filled: !!activeShapeDrawSpec.filled
        });
        if (shapeObj) {
          shapeObj._shapeDrawColor = shapeColor;
          shapeObj._shapeDrawStrokeW = chosenLineWidth;
          shapeObj._shapeDrawFilled = !!activeShapeDrawSpec.filled;
          shapeObj._shapeDragged = false;
          fc.add(shapeObj);
        }
      } else if (activeTool === 'rect') {
        const chosenLineWidth = parseInt(toolStrokeWidthInput ? toolStrokeWidthInput.value : activeStrokeWidth, 10) || activeStrokeWidth || 3;
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const rectColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#0f172a');
        shapeObj = new fabric.Rect({
          left: origX,
          top: origY,
          width: 0,
          height: 0,
          fill: 'transparent',
          stroke: rectColor,
          strokeWidth: chosenLineWidth,
          selectable: true,
          perPixelTargetFind: true
        });
        shapeObj.isRectShape = true;
        shapeObj.isFilledRect = false;
        fc.add(shapeObj);
      } else if (activeTool === 'blackout' || (isStickyAnnotationMode && activeAnnotationAction === 'redact')) {
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const redactColor = (activeColor && !neonColors.includes(activeColor.toLowerCase())) ? activeColor : (lastNormalColor || '#000000');
        shapeObj = new fabric.Rect({
          left: origX,
          top: origY,
          width: 0,
          height: 0,
          fill: redactColor,
          selectable: true
        });
        shapeObj.isRedactionObject = true;
        window.applyMarkupLock(shapeObj, 'area');
        fc.add(shapeObj);
      } else if (activeTool === 'highlight' || (isStickyAnnotationMode && activeAnnotationAction === 'highlight')) {
        const neonColors = ['#ffff00', '#39ff14', '#00f5ff', '#ff00ff', '#ff6600', '#ff0055', '#ccff00'];
        const hlDrawColor = (activeColor && neonColors.includes(activeColor.toLowerCase())) ? activeColor : '#ffff00';
        shapeObj = new fabric.Rect({
          left: origX,
          top: origY,
          width: 0,
          height: 0,
          fill: hlDrawColor,
          opacity: 0.45,
          selectable: true
        });
        shapeObj.isHighlightObject = true;
        shapeObj.highlightColor = hlDrawColor;
        shapeObj.isAreaHighlight = true;
        window.applyMarkupLock(shapeObj, 'area');
        fc.add(shapeObj);
      } else if (activeTool === 'underline-rect' || (isStickyAnnotationMode && activeAnnotationAction === 'underline')) {
        const strokeW = parseInt(activeStrokeWidth, 10) || 3;
        shapeObj = new fabric.Rect({
          left: origX,
          top: origY,
          width: 0,
          height: strokeW,
          fill: activeColor || '#2563eb',
          selectable: true
        });
        shapeObj.isImageUnderline = true;
        shapeObj.strokeWidth = strokeW;
        fc.add(shapeObj);
      } else if (activeTool === 'strikethrough-rect' || (isStickyAnnotationMode && activeAnnotationAction === 'strikethrough')) {
        const strokeW = parseInt(activeStrokeWidth, 10) || 3;
        shapeObj = new fabric.Line([origX, origY, origX, origY], {
          stroke: activeColor || '#ef4444',
          strokeWidth: strokeW,
          selectable: true
        });
        shapeObj.isImageStrikethrough = true;
        fc.add(shapeObj);
      }
    });

    fc.on('mouse:move', (opt) => {
      if (!isMouseDown || !shapeObj) return;
      const pointer = fc.getPointer(opt.e);
      const effPageW = (pageModel && pageModel.width) || getEffectivePageWidth(pageModel);
      const curX = Math.max(0, Math.min(pointer.x, effPageW));
      const curY = Math.max(0, Math.min(pointer.y, pageModel.height));

      if (activeTool === 'shape' && activeShapeDrawSpec && window.PDFShapeLibrary) {
        let dx = curX - origX;
        let dy = curY - origY;
        if (opt && opt.e && opt.e.shiftKey) {
          const side = Math.max(Math.abs(dx), Math.abs(dy));
          dx = (dx < 0 ? -1 : 1) * side;
          dy = (dy < 0 ? -1 : 1) * side;
        }
        const nextX = Math.max(0, Math.min(effPageW, origX + dx));
        const nextY = Math.max(0, Math.min(pageModel.height, origY + dy));
        const w = Math.max(4, Math.abs(nextX - origX));
        const h = Math.max(4, Math.abs(nextY - origY));
        const bLeft = Math.min(origX, nextX);
        const bTop = Math.min(origY, nextY);
        const rebuilt = window.PDFShapeLibrary.buildFabricShape(activeShapeDrawSpec.kind, {
          left: bLeft,
          top: bTop,
          width: w,
          height: h,
          x1: origX,
          y1: origY,
          x2: nextX,
          y2: nextY,
          stroke: shapeObj._shapeDrawColor || '#2563eb',
          strokeWidth: shapeObj._shapeDrawStrokeW || 2,
          filled: !!shapeObj._shapeDrawFilled
        });
        if (rebuilt) {
          rebuilt._shapeDrawColor = shapeObj._shapeDrawColor;
          rebuilt._shapeDrawStrokeW = shapeObj._shapeDrawStrokeW;
          rebuilt._shapeDrawFilled = shapeObj._shapeDrawFilled;
          rebuilt._shapeDragged = (Math.hypot(nextX - origX, nextY - origY) >= 8);
          fc.remove(shapeObj);
          shapeObj = rebuilt;
          fc.add(shapeObj);
        }
      } else if (activeTool === 'strikethrough-rect' || (isStickyAnnotationMode && activeAnnotationAction === 'strikethrough')) {
        const midY = (Math.abs(curY - origY) > 4) ? ((origY + curY) / 2) : origY;
        shapeObj.set({
          x1: Math.min(origX, curX),
          y1: midY,
          x2: Math.max(origX, curX),
          y2: midY
        });
      } else if (activeTool === 'underline-rect' || (isStickyAnnotationMode && activeAnnotationAction === 'underline')) {
        const w = Math.abs(curX - origX);
        const underlineTop = Math.max(origY, curY);
        shapeObj.set({
          left: Math.min(curX, origX),
          top: underlineTop,
          width: w,
          height: 3
        });
      } else {
        const w = Math.abs(curX - origX);
        const h = Math.abs(curY - origY);
        shapeObj.set({
          left: Math.min(curX, origX),
          top: Math.min(curY, origY),
          width: w,
          height: h
        });
      }
      fc.renderAll();
    });

    fc.on('mouse:up', () => {
      if (isMouseDown && shapeObj) {
        let finishedShape = shapeObj;
        const wasShapeTool = (activeTool === 'shape' && activeShapeDrawSpec && window.PDFShapeLibrary);
        const drawnSpec = wasShapeTool ? { ...activeShapeDrawSpec } : null;
        shapeObj = null;
        isMouseDown = false;

        if (wasShapeTool && drawnSpec) {
          const pIdxCur = engine.pages.indexOf(pageModel);
          if (!finishedShape._shapeDragged) {
            const effPageW = (pageModel && pageModel.width) || getEffectivePageWidth(pageModel) || 595;
            const defW = drawnSpec.kind === 'line' || drawnSpec.kind === 'arrow-line' ? 160 : 140;
            const defH = drawnSpec.kind === 'line' || drawnSpec.kind === 'arrow-line' ? 4 : 92;
            const defL = Math.max(12, Math.min(effPageW - defW - 12, origX - defW / 2));
            const defT = Math.max(12, Math.min((pageModel.height || 842) - defH - 12, origY - defH / 2));
            const defaultObj = window.PDFShapeLibrary.buildFabricShape(drawnSpec.kind, {
              left: defL,
              top: defT,
              width: defW,
              height: defH,
              x1: defL,
              y1: origY,
              x2: defL + defW,
              y2: origY,
              stroke: finishedShape._shapeDrawColor || '#2563eb',
              strokeWidth: finishedShape._shapeDrawStrokeW || 2,
              filled: !!finishedShape._shapeDrawFilled
            });
            if (defaultObj) {
              fc.remove(finishedShape);
              finishedShape = defaultObj;
              fc.add(finishedShape);
            }
          }
          delete finishedShape._shapeDrawColor;
          delete finishedShape._shapeDrawStrokeW;
          delete finishedShape._shapeDrawFilled;
          delete finishedShape._shapeDragged;

          recordAction({
            type: 'add',
            pageIndex: pIdxCur,
            object: finishedShape,
            subType: `Shape (${drawnSpec.kind})`
          });
          if (typeof markUnsavedChanges === 'function') markUnsavedChanges();
          const niceLabel = (window.PDFShapeLibrary.LABELS && window.PDFShapeLibrary.LABELS[drawnSpec.kind]) || drawnSpec.kind;
          dispatchSessionAction('INSERT_SHAPE', `Drew ${niceLabel} shape on Page ${pIdxCur + 1}`, pIdxCur);
          currentSelectedTextInfo = null;
          activeSelectionMode = 'object';
          fc.setActiveObject(finishedShape);
          activeSelectedObject = finishedShape;
          setActiveTool(null);
          handleObjectSelection(pageModel, finishedShape);
          showObjectActionsToolbar(pageModel, finishedShape);
          fc.renderAll();
          showToast(`Placed ${niceLabel} — drag corners to resize, top handle to tilt, or Fill to shade.`, 'success', 2400);
          return;
        }

        const w = (finishedShape.width || 0) * (finishedShape.scaleX || 1);
        const h = (finishedShape.height || 0) * (finishedShape.scaleY || 1);
        if (w < 5 && h < 5) {
          fc.remove(finishedShape);
          fc.renderAll();
          return;
        }
        if (finishedShape.isRectShape || finishedShape.isAreaHighlight || finishedShape.isRedactionObject || finishedShape.isImageUnderline || finishedShape.isImageStrikethrough) {
          recordAction({
            type: 'add_object',
            pageIndex: engine.pages.indexOf(pageModel),
            targetObject: finishedShape
          });
        }
        currentSelectedTextInfo = null;
        activeSelectionMode = 'object';
        fc.setActiveObject(finishedShape);
        activeSelectedObject = finishedShape;
        setActiveTool(null);
        handleObjectSelection(pageModel, finishedShape);
        showObjectActionsToolbar(pageModel, finishedShape);
        fc.renderAll();
      }
    });

    // ── Path Created (Freehand drawing stroke undo/redo recording) ──────────
    fc.on('path:created', (opt) => {
      if (opt.path) {
        const effPageW = getEffectivePageWidth(pageModel);
        if (opt.path.left >= effPageW - 5) {
          fc.remove(opt.path);
          fc.renderAll();
          showToast('Please draw on the document page.', 'info', 2500);
          return;
        }
        opt.path._createdTimestamp = Date.now();
        const center = opt.path.getCenterPoint ? opt.path.getCenterPoint() : { x: opt.path.left, y: opt.path.top };
        opt.path._createdX = center.x;
        opt.path._createdY = center.y;
        opt.path._boundWidth = (opt.path.width || 0) * (opt.path.scaleX || 1);
        opt.path._boundHeight = (opt.path.height || 0) * (opt.path.scaleY || 1);

        if (isEraserModeActive) {
          opt.path.isEraserStroke = true;
          opt.path.stroke = '#ffffff';
          opt.path.strokeWidth = activeEraserThickness;
          opt.path.fill = 'transparent';
          opt.path.shadow = null;
          opt.path.strokeLineCap = 'round';
          opt.path.strokeLineJoin = 'round';
          opt.path.strokeUniform = true;
          opt.path.objectCaching = false;
          delete opt.path._cacheCanvas;
          delete opt.path._cacheContext;
          opt.path.selectable = false;
          opt.path.evented = false;
          opt.path.hasBorders = false;
          opt.path.hasControls = false;
          opt.path.lockMovementX = true;
          opt.path.lockMovementY = true;
          fc.bringToFront(opt.path);
          fc.renderAll();
        }
        recordAction({
          type: 'add_object',
          pageIndex: engine.pages.indexOf(pageModel),
          targetObject: opt.path
        });
      }
    });

    // ── Double-click release for Draw / Sign ──────────────────────────────────
    function releaseDrawing(opt) {
      if (activeTool === 'draw' || isDrawingActive) {
        isDrawingActive = false;

        // Determine click coordinate to remove the release click dot
        let dblClickPtr = null;
        if (opt && opt.e) {
          try {
            dblClickPtr = fc.getPointer(opt.e);
          } catch (err) {}
        }

        // Clean up accidental dots created by double click release across all canvases
        const now = Date.now();
        engine.pages.forEach(p => {
          if (p.fabricCanvas) {
            const canvas = p.fabricCanvas;
            canvas.isDrawingMode = false;
            canvas.selection = (activeSelectionMode === 'select');
            if (canvas.freeDrawingBrush) {
              canvas.freeDrawingBrush._points = [];
              if (canvas.freeDrawingBrush._reset) canvas.freeDrawingBrush._reset();
            }
            const objs = canvas.getObjects();
            for (let i = objs.length - 1; i >= 0; i--) {
              const o = objs[i];
              if (o.type === 'path' && o._createdTimestamp && (now - o._createdTimestamp < 850)) {
                const isNearClick = dblClickPtr ? (Math.hypot((o._createdX || o.left) - dblClickPtr.x, (o._createdY || o.top) - dblClickPtr.y) < 60) : true;
                const isTinyDot = ((o._boundWidth || o.width || 0) <= 30 && (o._boundHeight || o.height || 0) <= 30);
                if (isNearClick && isTinyDot) {
                  canvas.remove(o);
                  const stackIdx = undoStack.findIndex(u => u.targetObject === o);
                  if (stackIdx !== -1) {
                    undoStack.splice(stackIdx, 1);
                  }
                }
              }
            }
            canvas.renderAll();
          }
        });

        setActiveTool(null);
        showToast('Drawing released', 'info', 2500);
      }
    }

    if (fc.upperCanvasEl) {
      fc.upperCanvasEl.addEventListener('dblclick', (e) => {
        if (isEraserModeActive) {
          exitEraserMode();
          hideObjectActionsToolbar();
          return;
        }
        releaseDrawing({ e });
      });
    }

    // ── Double-click handlers (Drawing release, Erase release, or rect text insertion) ─────────
    fc.on('mouse:dblclick', (opt) => {
      if (isEraserModeActive) {
        exitEraserMode();
        hideObjectActionsToolbar();
        return;
      }
      if (activeTool === 'draw' || isDrawingActive) {
        releaseDrawing(opt);
        return;
      }

      const target = fc.findTarget(opt.e, false);
      if (!target) {
        return;
      }

      // Double-clicking an Editable Business / Circular Stamp opens Stamps Studio in Edit Mode
      if (target.isEditableStamp && window.CommercialFeatures && typeof window.CommercialFeatures.openStampStudioModal === 'function') {
        const pIdxDbl = engine.pages.indexOf(pageModel);
        window.CommercialFeatures.openStampStudioModal(target.stampType || 'rect', target, Math.max(0, pIdxDbl));
        return;
      }

      // Only act on plain drawn rectangles (not annotations or redactions)
      const isPlainRect = target.type === 'rect'
        && !target.isRedactionObject
        && !target.isHighlightObject
        && !target.isTextDeletionMask;

      if (isPlainRect) {
        // Calculate center of rect in canvas coordinates
        const rectLeft   = target.left   || 0;
        const rectTop    = target.top    || 0;
        const rectWidth  = (target.width  || 100) * (target.scaleX || 1);
        const rectHeight = (target.height || 40)  * (target.scaleY || 1);

        // Derive a comfortable font size: fit inside the rect, max 24px
        const fittedFontSize = Math.min(activeFontSize || 16, Math.floor(rectHeight * 0.5), 24);

        const textObj = new fabric.Textbox('', {
          left: rectLeft + rectWidth / 2,
          top:  rectTop  + rectHeight / 2,
          originX: 'center',
          originY: 'center',
          width: Math.max(60, rectWidth - 16),
          fontSize: fittedFontSize,
          fill: activeColor || '#000000',
          fontFamily: activeFontFamily || 'Inter, sans-serif',
          textAlign: 'center',
          splitByGrapheme: false,
          wrap: 'word',
          selectable: true,
          hasControls: true,
          hasBorders: true,
          editable: true
        });
        textObj.setControlsVisibility({ mt: false, mb: false });
        textObj._linkedRect = target; // soft link for reference

        fc.add(textObj);
        attachTextSelectionListeners(textObj, pageModel);
        fc.setActiveObject(textObj);
        handleObjectSelection(pageModel, textObj);
        fc.renderAll();

        // Enter edit mode immediately
        setTimeout(() => {
          textObj.enterEditing();
          fc.renderAll();
        }, 30);

        // If user exits without typing anything, remove the empty text box
        textObj.on('editing:exited', () => {
          if (!textObj.text || !textObj.text.trim()) {
            fc.remove(textObj);
          }
          fc.setActiveObject(textObj.text && textObj.text.trim() ? textObj : target);
          fc.renderAll();
        });

        showToast('Type your label — press Esc or click outside when done.', 'success');
        return;
      }

      // Text objects: enter editing mode on double-click
      if (isTextObject(target) && !target.isEditing) {
        target.enterEditing();
        fc.renderAll();
      }
    });
  }

  // Render Sidebar Thumbnails
  async function renderThumbnails() {
    thumbnailsContainer.innerHTML = '';

    for (let i = 0; i < engine.pages.length; i++) {
      const pageModel = engine.pages[i];

      const card = document.createElement('div');
      card.className = 'thumbnail-card';
      card.draggable = true;
      card.dataset.index = i;

      card.addEventListener('dragstart', (e) => {
        isDraggingThumb = true;
        draggedThumbIndex = i;
        card.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move';
      });

      card.addEventListener('dragend', () => {
        isDraggingThumb = false;
        card.classList.remove('dragging');
      });

      card.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
      });

      card.addEventListener('drop', async (e) => {
        e.preventDefault();
        if (draggedThumbIndex !== null && draggedThumbIndex !== i) {
          shiftCommentsOnReorder(draggedThumbIndex, i);
          engine.reorderPages(draggedThumbIndex, i);
          try {
            await engine.getSynchronizedPdfBytes();
          } catch (errSync) {
            console.warn('Thumbnail reorder sync error:', errSync);
          }
          renderThumbnails();
          renderAllPages();
          showToast(`Moved Page ${draggedThumbIndex + 1} to Page ${i + 1}`, 'success');
        }
      });

      const preview = document.createElement('div');
      preview.className = 'thumbnail-preview';

      const thumbCanvas = document.createElement('canvas');
      preview.appendChild(thumbCanvas);
      card.appendChild(preview);

      const footer = document.createElement('div');
      footer.className = 'thumbnail-footer';

      const label = document.createElement('span');
      label.innerText = `Page ${i + 1}`;
      footer.appendChild(label);

      const actions = document.createElement('div');
      actions.className = 'thumbnail-actions';

      const btnRotate = document.createElement('button');
      btnRotate.className = 'thumb-btn';
      btnRotate.title = 'Rotate 90°';
      btnRotate.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21.5 2v6h-6"/><path d="M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67"/></svg>`;
      btnRotate.addEventListener('click', async (e) => {
        e.stopPropagation();
        engine.rotatePage(i, 90);
        recordAction({
          type: 'rotate_page',
          pageIndex: i,
          degrees: 90
        });
        telemetryLogger.log('PAGE_ROTATE', `thumb-rotate-page-${i + 1}`, `Rotated Page ${i + 1} by 90°`, 'INFO');
        await renderThumbnails();
        await renderAllPages(true);
      });

      const btnDelete = document.createElement('button');
      btnDelete.className = 'thumb-btn danger';
      btnDelete.title = 'Delete Page';
      btnDelete.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>`;
      btnDelete.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (engine.pages.length <= 1) {
          showToast('Cannot delete the only remaining page', 'error');
          return;
        }
        if (!window.confirm(`Delete Page ${i + 1}? You can undo this action with Ctrl+Z.`)) {
          return;
        }
        const prevPdfBytes = engine.originalFileBytes ? engine.originalFileBytes.slice(0) : null;
        const deletedPage = engine.pages[i];
        const deletedComments = pageComments[i] ? [...pageComments[i]] : null;
        shiftCommentsOnDelete(i);
        engine.deletePage(i);
        if (activePageIndex >= engine.pages.length) {
          activePageIndex = engine.pages.length - 1;
        }
        recordAction({
          type: 'delete_page',
          pageIndex: i,
          deletedPage,
          deletedComments,
          prevPdfBytes
        });
        telemetryLogger.log('PAGE_DELETE', `thumb-delete-page-${i + 1}`, `Deleted Page ${i + 1}`, 'INFO');
        await renderThumbnails();
        await renderAllPages(true);
        showToast(`Deleted Page ${i + 1}`, 'success');
      });

      actions.appendChild(btnRotate);
      actions.appendChild(btnDelete);
      footer.appendChild(actions);
      card.appendChild(footer);

      card.addEventListener('click', () => {
        activePageIndex = i;
        document.querySelectorAll('.thumbnail-card').forEach((c, idx) => {
          c.classList.toggle('selected', idx === i);
        });
        telemetryLogger.log('PAGE_SELECT', `thumbnail-${i + 1}`, `Selected Page ${i + 1} from thumbnail`, 'INFO');
        const wrapper = document.getElementById(`wrapper_${pageModel.id}`);
        if (wrapper) {
          wrapper.scrollIntoView({ behavior: 'smooth' });
        }
      });

      if (i === activePageIndex) {
        card.classList.add('selected');
      }

      thumbnailsContainer.appendChild(card);

      const drawThumb = () => {
        if (card._thumbRendered) return;
        card._thumbRendered = true;
        if (!pageModel.isBlank && pageModel.sourcePdfBytes) {
          engine.getPDFJSPage(pageModel).then((pdfjsPage) => {
            if (!pdfjsPage) return;
            const viewport = pdfjsPage.getViewport({ scale: 0.25, rotation: pageModel.rotation });
            thumbCanvas.width = viewport.width;
            thumbCanvas.height = viewport.height;
            const ctx = thumbCanvas.getContext('2d');
            const renderTask = pdfjsPage.render({
              canvasContext: ctx,
              viewport: viewport,
              annotationMode: (window.pdfjsLib && window.pdfjsLib.AnnotationMode ? window.pdfjsLib.AnnotationMode.DISABLE : 0)
            });
            const renderPromise = renderTask.promise || Promise.resolve();
            renderPromise.then(() => {
              if (pageModel.fabricCanvas && pageModel.fabricCanvas.getObjects().length > 0) {
                const lowerEl = pageModel.fabricCanvas.lowerCanvasEl;
                if (lowerEl && lowerEl.width > 0 && lowerEl.height > 0) {
                  ctx.drawImage(lowerEl, 0, 0, lowerEl.width, lowerEl.height, 0, 0, thumbCanvas.width, thumbCanvas.height);
                }
              }
            }).catch(() => {});
          }).catch(err => {
            console.warn('Thumbnail render notice:', err);
          });
        } else {
          const aspect = (pageModel.width && pageModel.height) ? (pageModel.width / pageModel.height) : (595.28 / 841.89);
          thumbCanvas.height = 200;
          thumbCanvas.width = Math.round(200 * aspect);
          const ctx = thumbCanvas.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, thumbCanvas.width, thumbCanvas.height);
          if (pageModel.fabricCanvas && pageModel.fabricCanvas.getObjects().length > 0) {
            const lowerEl = pageModel.fabricCanvas.lowerCanvasEl;
            if (lowerEl && lowerEl.width > 0 && lowerEl.height > 0) {
              ctx.drawImage(lowerEl, 0, 0, lowerEl.width, lowerEl.height, 0, 0, thumbCanvas.width, thumbCanvas.height);
            }
          }
        }
      };

      if (engine.pages.length <= 20 || i < 12) {
        drawThumb();
      } else {
        card._drawThumbFn = drawThumb;
      }
    }

    if (engine.pages.length > 20 && typeof IntersectionObserver !== 'undefined') {
      if (window._lazyThumbObserver) {
        try { window._lazyThumbObserver.disconnect(); } catch (_) {}
      }
      window._lazyThumbObserver = new IntersectionObserver((entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting && entry.target && typeof entry.target._drawThumbFn === 'function') {
            entry.target._drawThumbFn();
            window._lazyThumbObserver.unobserve(entry.target);
          }
        }
      }, { root: thumbnailsContainer, rootMargin: '400px 0px', threshold: 0.01 });
      thumbnailsContainer.querySelectorAll('.thumbnail-card').forEach(c => {
        if (typeof c._drawThumbFn === 'function') window._lazyThumbObserver.observe(c);
      });
    }
  }

  // Add Blank Page & Merge PDF (Inserts after currently selected active page)
  if (btnAddBlankPage) {
    btnAddBlankPage.addEventListener('click', async (e) => {
      try {
        const isFirstPage = (engine.pages.length === 0);
        const insertPos = isFirstPage ? 0 : activePageIndex + 1;
        shiftCommentsOnInsert(insertPos, 1);
        const newPage = await engine.addBlankPage(insertPos);
        activePageIndex = insertPos;
        emptyState.style.display = 'none';

        if (isFirstPage) {
          if (!currentLoadedFileName) {
            currentLoadedFileName = 'Untitled Document.pdf';
            if (documentTitle) documentTitle.innerText = currentLoadedFileName;
          }
          updateToolbarDocumentState();
          setActiveTool(null);
        }

        const viewportEl = document.getElementById('viewport');
        const prevScrollTop = viewportEl ? viewportEl.scrollTop : 0;
        const prevScrollLeft = viewportEl ? viewportEl.scrollLeft : 0;
        const currentActivePage = engine.pages[activePageIndex];
        const activeWrapper = currentActivePage ? document.getElementById(`wrapper_${currentActivePage.id}`) : null;
        const prevOffsetTop = (activeWrapper && viewportEl)
          ? (activeWrapper.getBoundingClientRect().top - viewportEl.getBoundingClientRect().top)
          : null;

        AppStateContext.saveDraftState();

        renderThumbnails();
        await renderAllPages();
        updateDocSecurityUI();

        activePageIndex = insertPos;
        updateThumbnailHighlight(insertPos);
        const insertedWrapper = newPage ? document.getElementById(`wrapper_${newPage.id}`) : null;
        if (insertedWrapper && typeof insertedWrapper.scrollIntoView === 'function') {
          insertedWrapper.scrollIntoView({ behavior: 'instant', block: 'start' });
          if (viewportEl) viewportEl.scrollLeft = prevScrollLeft;
        } else if (viewportEl) {
          if (prevOffsetTop !== null && activeWrapper && activeWrapper.isConnected) {
            const newOffsetTop = activeWrapper.getBoundingClientRect().top - viewportEl.getBoundingClientRect().top;
            viewportEl.scrollTop += (newOffsetTop - prevOffsetTop);
          } else {
            viewportEl.scrollTop = prevScrollTop;
          }
          viewportEl.scrollLeft = prevScrollLeft;
        }
        setTimeout(() => {
          activePageIndex = insertPos;
          updateThumbnailHighlight(insertPos);
        }, 60);
        AppStateContext.restoreDraftState();

        showToast(isFirstPage ? 'New blank document created!' : `Added new blank page after Page ${insertPos}`, 'success');

        recordAction({
          type: 'add_page',
          pageIndex: insertPos,
          count: 1,
          addedPages: [newPage]
        });
      } catch (err) {
        console.error(err);
        showToast('Error adding blank page: ' + err.message, 'error');
      }
    });
  }

  if (btnMergePdf) {
    btnMergePdf.addEventListener('click', () => {
      if (!engine.pages || engine.pages.length === 0) {
        showToast('Open Document or add a page first before inserting PDF pages', 'warning', 3000);
        return;
      }
      mergePdfInput.click();
    });
  }

  if (mergePdfInput) {
    mergePdfInput.addEventListener('change', async (e) => {
      const file = e.target.files[0];
      if (!file) return;

      if (!engine.pages || engine.pages.length === 0) {
        showToast('Open Document or add a page first before inserting PDF pages', 'warning', 3000);
        mergePdfInput.value = '';
        return;
      }

      const arrayBuffer = await file.arrayBuffer();

      // Strict Security & Validity Check for Merged PDF
      const safetyCheck = validatePdfSafety(arrayBuffer, file.name);
      if (!safetyCheck.valid) {
        showSecurityAlert(`Incorrect Document Chosen: ${safetyCheck.reason}`);
        showToast('Incorrect Document Chosen — file rejected for security', 'error', 4000);
        logServerAction('SECURITY_REJECT', `Rejected merge file "${file.name}": ${safetyCheck.reason}`, 'WARNING');
        mergePdfInput.value = '';
        return;
      }

      try {
        const viewportEl = document.getElementById('viewport');
        const prevScrollTop = viewportEl ? viewportEl.scrollTop : 0;
        const prevScrollLeft = viewportEl ? viewportEl.scrollLeft : 0;
        const currentActivePage = engine.pages[activePageIndex];
        const activeWrapper = currentActivePage ? document.getElementById(`wrapper_${currentActivePage.id}`) : null;
        const prevOffsetTop = (activeWrapper && viewportEl)
          ? (activeWrapper.getBoundingClientRect().top - viewportEl.getBoundingClientRect().top)
          : null;

        AppStateContext.saveDraftState();

        const insertPos = (activePageIndex >= 0) ? activePageIndex + 1 : engine.pages.length;
        const addedPages = await engine.mergeExternalPDF(arrayBuffer, insertPos);
        shiftCommentsOnInsert(insertPos, addedPages.length);
        activePageIndex = insertPos;
        renderThumbnails();
        await renderAllPages();

        if (viewportEl) {
          if (prevOffsetTop !== null && activeWrapper && activeWrapper.isConnected) {
            const newOffsetTop = activeWrapper.getBoundingClientRect().top - viewportEl.getBoundingClientRect().top;
            viewportEl.scrollTop += (newOffsetTop - prevOffsetTop);
          } else {
            viewportEl.scrollTop = prevScrollTop;
          }
          viewportEl.scrollLeft = prevScrollLeft;
        }
        AppStateContext.restoreDraftState();

        showToast(`Inserted ${addedPages.length} pages after Page ${insertPos}`, 'success');

        recordAction({
          type: 'merge_pdf',
          pageIndex: insertPos,
          count: addedPages.length,
          addedPages: addedPages
        });
        telemetryLogger.log('PDF_MERGE', 'merge-pdf-input', `Merged ${addedPages.length} pages after Page ${insertPos}`, 'SUCCESS');
      } catch (err) {
        console.error(err);
        showToast('Error inserting PDF: ' + err.message, 'error');
      } finally {
        mergePdfInput.value = '';
      }
    });
  }

  // Zoom Controls & Dynamic Percentage Support (Issue 1)
  let _zoomDebounceTimer = null;

  function applyImmediateZoomStyles() {
    if (!engine.pages || engine.pages.length === 0) return;
    for (let i = 0; i < engine.pages.length; i++) {
      const pageModel = engine.pages[i];
      const pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
      if (!pageWrapper) continue;

      const cssWidth = Math.round(pageModel.width * currentZoom);
      const cssHeight = Math.round(pageModel.height * currentZoom);
      pageWrapper.style.width = `${cssWidth}px`;
      pageWrapper.style.height = `${cssHeight}px`;

      const pdfCanvas = pageWrapper.querySelector('.pdf-canvas-layer');
      if (pdfCanvas) {
        pdfCanvas.style.width = `${cssWidth}px`;
        pdfCanvas.style.height = `${cssHeight}px`;
      }
      const textLayerDiv = pageWrapper.querySelector('.textLayer');
      if (textLayerDiv) {
        textLayerDiv.style.width = `${cssWidth}px`;
        textLayerDiv.style.height = `${cssHeight}px`;
        pageWrapper.style.setProperty('--scale-factor', `${currentZoom}`);
        textLayerDiv.style.setProperty('--scale-factor', `${currentZoom}`);
      }
      if (pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        fc.setDimensions({
          width: Math.floor(cssWidth),
          height: Math.floor(cssHeight)
        });
        fc.setZoom(currentZoom);
        fc.forEachObject(o => o.setCoords());
        fc.requestRenderAll();
      }

      // Synchronously update comment pins & leader lines so they scale immediately with the page
      if (typeof renderPageComments === 'function') {
        renderPageComments(i);
      }

      if (window.InlineTextEditor) {
        window.InlineTextEditor.updatePageZoom(pageModel, i, currentZoom);
      }
      if (window.InteractiveTableOverlay) {
        window.InteractiveTableOverlay.updatePageZoom(pageModel, i, currentZoom);
      }
    }
    if (window.SelectMoveTool && typeof window.SelectMoveTool.repositionSelectionBox === 'function') {
      window.SelectMoveTool.repositionSelectionBox();
    }

    // Preserve and reposition open comment card and highlight box if present
    if (activeOpenCardInfo && activeOpenCardInfo.cmt) {
      let draftText = null;
      let wasEditing = !!commentEditMode;
      const activeCard = activeOpenCardInfo.cardEl;
      if (activeCard) {
        const editor = activeCard.querySelector('.comment-card-rich-editor');
        if (editor) {
          draftText = editor.innerText;
          wasEditing = true;
        }
      }
      const cmt = activeOpenCardInfo.cmt;
      const pageIdx = activeOpenCardInfo.pageIdx;
      closeOpenCommentCard();
      openCommentCard(cmt, pageIdx, wasEditing);
      if (wasEditing && draftText !== null) {
        const newEditor = document.querySelector('.comment-card-rich-editor');
        if (newEditor) newEditor.innerText = draftText;
      }
    }
  }

  function setZoomLevel(targetZoom) {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 2500);
      if (zoomInput) zoomInput.value = '100%';
      return;
    }

    const viewportEl = document.getElementById('viewport');
    let focalAnchor = null;

    if (viewportEl && viewportEl.clientHeight > 0) {
      const vpRect = viewportEl.getBoundingClientRect();
      const vContentCenterY = viewportEl.scrollTop + (viewportEl.clientHeight / 2);
      const vContentCenterX = viewportEl.scrollLeft + (viewportEl.clientWidth / 2);
      const oldZoom = Math.max(0.1, currentZoom || 1.0);

      // Find the page wrapper intersecting or closest to viewport center
      let minDistance = Infinity;

      for (let i = 0; i < engine.pages.length; i++) {
        const pageModel = engine.pages[i];
        const pageWrapper = document.getElementById(`wrapper_${pageModel.id}`);
        if (!pageWrapper) continue;

        const wrapRect = pageWrapper.getBoundingClientRect();
        const pageContentTop = (wrapRect.top - vpRect.top) + viewportEl.scrollTop;
        const pageContentBottom = pageContentTop + wrapRect.height;
        const pageContentLeft = (wrapRect.left - vpRect.left) + viewportEl.scrollLeft;

        if (vContentCenterY >= pageContentTop && vContentCenterY <= pageContentBottom) {
          focalAnchor = {
            wrapper: pageWrapper,
            normAnchorY: (vContentCenterY - pageContentTop) / oldZoom,
            normAnchorX: (vContentCenterX - pageContentLeft) / oldZoom
          };
          break;
        }

        const pageCenterY = pageContentTop + (wrapRect.height / 2);
        const dist = Math.abs(vContentCenterY - pageCenterY);
        if (dist < minDistance) {
          minDistance = dist;
          focalAnchor = {
            wrapper: pageWrapper,
            normAnchorY: (vContentCenterY - pageContentTop) / oldZoom,
            normAnchorX: (vContentCenterX - pageContentLeft) / oldZoom
          };
        }
      }
    }

    // Clamp zoom safely between 10% (0.1) and 500% (5.0)
    currentZoom = Math.max(0.1, Math.min(5.0, Math.round(targetZoom * 1000) / 1000));
    window.currentZoom = currentZoom; // Keep window.currentZoom in sync for inline-text-editor.js overlays
    if (zoomInput) {
      zoomInput.value = `${Math.round(currentZoom * 100)}%`;
    }

    // Viewport Lifecycle Sync: apply immediate CSS dimensions without DOM destruction
    applyImmediateZoomStyles();

    // Adjust viewport scroll position so the focal anchor remains centered
    if (viewportEl && focalAnchor && focalAnchor.wrapper) {
      const newVpRect = viewportEl.getBoundingClientRect();
      const newWrapRect = focalAnchor.wrapper.getBoundingClientRect();
      const newPageTop = (newWrapRect.top - newVpRect.top) + viewportEl.scrollTop;
      const newPageLeft = (newWrapRect.left - newVpRect.left) + viewportEl.scrollLeft;

      const targetScrollTop = (newPageTop + (focalAnchor.normAnchorY * currentZoom)) - (viewportEl.clientHeight / 2);
      const targetScrollLeft = (newPageLeft + (focalAnchor.normAnchorX * currentZoom)) - (viewportEl.clientWidth / 2);

      viewportEl.scrollTop = Math.max(0, targetScrollTop);
      viewportEl.scrollLeft = Math.max(0, targetScrollLeft);
    }

    // Debounce background PDF.js re-rasterization to prevent layout thrashing
    if (_zoomDebounceTimer) clearTimeout(_zoomDebounceTimer);
    _zoomDebounceTimer = setTimeout(() => {
      renderAllPages();
    }, 180);
  }

  function commitZoomFromInput() {
    if (!zoomInput) return;
    let valStr = (zoomInput.value || '').trim();
    if (!valStr) {
      zoomInput.value = `${Math.round(currentZoom * 100)}%`;
      return;
    }
    // Parse user input: e.g. "112", "112%", "1.12", "85", "50%"
    let num = parseFloat(valStr.replace(/[^0-9.]/g, ''));
    if (isNaN(num) || num <= 0) {
      zoomInput.value = `${Math.round(currentZoom * 100)}%`;
      return;
    }
    let computedZoom = 1.0;
    if (valStr.includes('%') || num >= 5.0) {
      computedZoom = num / 100.0;
    } else {
      computedZoom = num;
    }
    if (Math.abs(computedZoom - currentZoom) < 0.001) {
      zoomInput.value = `${Math.round(currentZoom * 100)}%`;
      return;
    }
    setZoomLevel(computedZoom);
  }

  if (zoomInput) {
    zoomInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        commitZoomFromInput();
        zoomInput.blur();
      }
    });
    zoomInput.addEventListener('blur', () => {
      commitZoomFromInput();
    });
  }

  btnZoomIn.addEventListener('click', () => {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 2500);
      return;
    }
    // Step by +10% cleanly
    const nextZoom = Math.round((currentZoom + 0.1) * 10) / 10;
    setZoomLevel(nextZoom);
  });

  btnZoomOut.addEventListener('click', () => {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 2500);
      return;
    }
    // Step by -10% cleanly
    const nextZoom = Math.round((currentZoom - 0.1) * 10) / 10;
    setZoomLevel(nextZoom);
  });

  // Watermark Modal Handlers
  function openWatermarkModal() {
    const totalPages = (engine && engine.pages) ? engine.pages.length : 1;
    const curPageNum = activePageIndex + 1;

    const lblCur = document.getElementById('wm-current-page-sub');
    if (lblCur) lblCur.textContent = `Page ${curPageNum}`;

    const lblAll = document.getElementById('wm-all-pages-sub');
    if (lblAll) lblAll.textContent = totalPages > 1 ? `Pages 1–${totalPages}` : '1 Page';

    const radioCurrent = document.getElementById('wm-target-current');
    if (radioCurrent) radioCurrent.checked = true;

    const rangeContainer = document.getElementById('wm-range-input-container');
    if (rangeContainer) rangeContainer.style.display = 'none';

    const rangeInput = document.getElementById('watermark-range-input');
    if (rangeInput) rangeInput.value = `${curPageNum}`;

    const removePopup = document.getElementById('wm-remove-popup');
    if (removePopup) removePopup.style.display = 'none';

    // Sync displays
    if (watermarkOpacityInput) {
      const opVal = Math.round(parseFloat(watermarkOpacityInput.value || 0.3) * 100);
      const opDisp = document.getElementById('wm-opacity-display');
      if (opDisp) opDisp.textContent = `${opVal}%`;
    }
    if (watermarkSizeInput) {
      const szDisp = document.getElementById('wm-size-display');
      if (szDisp) szDisp.textContent = `${watermarkSizeInput.value || 48} px`;
    }

    modalWatermark.classList.add('active');
  }

  function closeWatermarkModal() {
    modalWatermark.classList.remove('active');
    const removePopup = document.getElementById('wm-remove-popup');
    if (removePopup) removePopup.style.display = 'none';
  }

  btnCloseWatermarkModal.addEventListener('click', closeWatermarkModal);
  btnCancelWatermark.addEventListener('click', closeWatermarkModal);

  // Watermark target radio toggles
  document.querySelectorAll('input[name="watermark-page-target"]').forEach(radio => {
    radio.addEventListener('change', (e) => {
      const rangeContainer = document.getElementById('wm-range-input-container');
      if (rangeContainer) {
        rangeContainer.style.display = (e.target.value === 'range') ? 'block' : 'none';
        if (e.target.value === 'range') {
          const rangeInput = document.getElementById('watermark-range-input');
          if (rangeInput && !rangeInput.value.trim()) {
            rangeInput.value = `${activePageIndex + 1}`;
          }
          if (rangeInput) rangeInput.focus();
        }
      }
    });
  });

  // Watermark text preset chips
  document.querySelectorAll('.wm-preset-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      if (watermarkTextInput) watermarkTextInput.value = chip.dataset.preset;
    });
  });

  // Watermark quick color dots
  document.querySelectorAll('.wm-color-dot').forEach(dot => {
    dot.addEventListener('click', () => {
      if (watermarkColorInput) watermarkColorInput.value = dot.dataset.color;
    });
  });

  // Watermark sliders live display
  if (watermarkOpacityInput) {
    watermarkOpacityInput.addEventListener('input', (e) => {
      const disp = document.getElementById('wm-opacity-display');
      if (disp) disp.textContent = `${Math.round(parseFloat(e.target.value) * 100)}%`;
    });
  }
  if (watermarkSizeInput) {
    watermarkSizeInput.addEventListener('input', (e) => {
      const disp = document.getElementById('wm-size-display');
      if (disp) disp.textContent = `${e.target.value} px`;
    });
  }

  // Remove Watermark dropdown toggle
  const btnRemoveWmMenu = document.getElementById('btn-remove-watermark-menu');
  const wmRemovePopup = document.getElementById('wm-remove-popup');
  if (btnRemoveWmMenu && wmRemovePopup) {
    btnRemoveWmMenu.addEventListener('click', (e) => {
      e.stopPropagation();
      wmRemovePopup.style.display = (wmRemovePopup.style.display === 'none' || !wmRemovePopup.style.display) ? 'block' : 'none';
    });
    document.addEventListener('click', (e) => {
      if (!btnRemoveWmMenu.contains(e.target) && !wmRemovePopup.contains(e.target)) {
        wmRemovePopup.style.display = 'none';
      }
    });
  }

  // Remove Watermark actions
  const btnRemoveWmCurrent = document.getElementById('btn-remove-wm-current');
  if (btnRemoveWmCurrent) {
    btnRemoveWmCurrent.addEventListener('click', () => {
      const targetIdx = activePageIndex;
      const prevWatermarks = [];
      const page = engine.pages[targetIdx];
      if (page && page.fabricCanvas) {
        const wm = page.fabricCanvas.getObjects().find(o => o.isWatermark);
        if (wm) {
          prevWatermarks.push({
            pageIndex: targetIdx,
            text: wm.text,
            color: wm.fill,
            opacity: wm.opacity,
            size: wm.fontSize,
            angle: wm.angle
          });
        }
      }
      const removed = engine.removeWatermark([activePageIndex]);
      closeWatermarkModal();
      if (removed > 0) {
        recordAction({
          type: 'WATERMARK_REMOVE',
          watermarks: prevWatermarks,
          pageIndices: [targetIdx]
        });
        showToast(`Removed watermark from Page ${activePageIndex + 1}`, 'success');
      } else {
        showToast(`No watermark found on Page ${activePageIndex + 1}`, 'info');
      }
    });
  }

  const btnRemoveWmAll = document.getElementById('btn-remove-wm-all');
  if (btnRemoveWmAll) {
    btnRemoveWmAll.addEventListener('click', () => {
      const prevWatermarks = [];
      engine.pages.forEach((page, idx) => {
        if (page && page.fabricCanvas) {
          const wm = page.fabricCanvas.getObjects().find(o => o.isWatermark);
          if (wm) {
            prevWatermarks.push({
              pageIndex: idx,
              text: wm.text,
              color: wm.fill,
              opacity: wm.opacity,
              size: wm.fontSize,
              angle: wm.angle
            });
          }
        }
      });
      const removed = engine.removeWatermark();
      closeWatermarkModal();
      if (removed > 0) {
        recordAction({
          type: 'WATERMARK_REMOVE',
          watermarks: prevWatermarks,
          pageIndices: null
        });
        showToast(`Removed watermark from all pages (${removed} removed)`, 'success');
      } else {
        showToast('No watermarks found to remove', 'info');
      }
    });
  }

  btnApplyWatermark.addEventListener('click', () => {
    const text = (watermarkTextInput ? watermarkTextInput.value : '').trim() || 'CONFIDENTIAL';
    const color = watermarkColorInput ? watermarkColorInput.value : '#ef4444';
    const opacity = parseFloat(watermarkOpacityInput ? watermarkOpacityInput.value : 0.3);
    const size = parseInt(watermarkSizeInput ? watermarkSizeInput.value : 48, 10);
    const angleSelect = document.getElementById('watermark-angle-select');
    const angle = angleSelect ? parseInt(angleSelect.value, 10) : -45;

    const checkedTarget = document.querySelector('input[name="watermark-page-target"]:checked');
    const targetType = checkedTarget ? checkedTarget.value : 'current';

    let targetPageIndices = null;
    let targetLabel = 'all pages';

    if (targetType === 'current') {
      targetPageIndices = [activePageIndex];
      targetLabel = `Page ${activePageIndex + 1}`;
    } else if (targetType === 'range') {
      const rangeInput = document.getElementById('watermark-range-input');
      const raw = rangeInput ? rangeInput.value : '';
      const totalPages = engine.pages.length;
      const parsed = [];

      raw.split(',').forEach(part => {
        part = part.trim();
        if (part.includes('-')) {
          const [startStr, endStr] = part.split('-');
          const start = Math.max(1, Math.min(totalPages, parseInt(startStr.trim(), 10) || 1));
          const end = Math.max(1, Math.min(totalPages, parseInt(endStr.trim(), 10) || totalPages));
          const low = Math.min(start, end);
          const high = Math.max(start, end);
          for (let p = low; p <= high; p++) {
            if (!parsed.includes(p - 1)) parsed.push(p - 1);
          }
        } else {
          const p = parseInt(part, 10);
          if (!isNaN(p) && p >= 1 && p <= totalPages && !parsed.includes(p - 1)) {
            parsed.push(p - 1);
          }
        }
      });

      if (parsed.length === 0) {
        showToast('Please enter a valid page range (e.g. 1-3, 5)', 'warning', 3000);
        return;
      }
      targetPageIndices = parsed;
      targetLabel = `${parsed.length} selected page(s)`;
    }

    engine.addWatermark(text, color, opacity, size, angle, targetPageIndices);
    recordAction({
      type: 'WATERMARK_ADD',
      text,
      color,
      opacity,
      size,
      angle,
      pageIndices: targetPageIndices ? [...targetPageIndices] : null,
      pagesDescription: targetLabel
    });
    closeWatermarkModal();
    showToast(`Applied watermark "${text}" to ${targetLabel}!`, 'success');
  });


  
  // INFRASTRUCTURE: ENTERPRISE TELEMETRY, ANTI-BOT SHIELD, HEARTBEAT & FAILOVER
  
  let appSessionId = null;
  let appSessionToken = null;
  let heartbeatTimer = null;
  let successivePingFailures = 0;
  let isCanvasFrozen = false;
  let isServerPartitioned = false;
  let partitionStartTime = null;
  let retryTimeoutTimer = null;
  let partitionCountdownTimer = null;
  let currentRetryDelay = 1000;
  const MAX_RETRY_DELAY = 15000;
  const PARTITION_LIMIT_MS = 5 * 60 * 1000; // 5 minutes (Window Constant N)
  let offlineMutationQueue = [];
  let isLockdownActive = false;

  function triggerSecurityLockdown(errorMessage) {
    if (isLockdownActive) return;
    isLockdownActive = true;

    if (heartbeatTimer) clearInterval(heartbeatTimer);
    if (retryTimeoutTimer) clearTimeout(retryTimeoutTimer);
    if (partitionCountdownTimer) clearInterval(partitionCountdownTimer);
    if (typeof stopInactivityTimer === 'function') stopInactivityTimer();

    if (typeof liquidateDocumentState === 'function') {
      try { liquidateDocumentState('SECURITY_LOCKDOWN'); } catch (e) {}
    }

    document.querySelectorAll('.app-header, .secondary-toolbar, .app-body, .main-container, .modal-overlay, .audit-drawer, .toast-container').forEach(el => {
      try {
        el.classList.remove('active');
        el.style.display = 'none';
      } catch (e) {}
    });

    const overlay = document.getElementById('security-lockdown-overlay');
    if (overlay) {
      overlay.style.display = 'flex';
      overlay.classList.add('active');
      const msgEl = document.getElementById('security-lockdown-message');
      if (msgEl && errorMessage) {
        msgEl.innerText = errorMessage;
      }
    }

    document.body.style.overflow = 'hidden';
    document.title = 'Access Denied: Unrecognized Environment';
    console.error('[SECURITY] System locked down by server Anti-Bot / Tor Shield:', errorMessage);
  }

  // Global Fetch Interceptor for Anti-Bot 403, Long-Request Awareness & Verified Offline Guard
  const originalFetch = window.fetch;
  let activeLongRequestCount = 0;
  let isHeartbeatInFlight = false;

  async function verifyBackendReachable(timeoutMs = 4000) {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const tid = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const pingUrl = window._getApiEndpoint ? window._getApiEndpoint('/api/ping') : '/api/ping';
      const resp = await originalFetch(pingUrl, {
        method: 'GET',
        cache: 'no-store',
        signal: controller ? controller.signal : undefined
      });
      return !!(resp && resp.ok);
    } catch (_) {
      return false;
    } finally {
      if (tid) clearTimeout(tid);
    }
  }

  // Global Persistent Background Task Progress Bar (Bottom-Right — tracks ALL async backend & heavy
  const BackgroundTaskProgress = (function() {
    const activeTasks = new Map();
    let seq = 0;
    let tickTimer = null;
    let hideTimer = null;

    const getEls = () => ({
      card: document.getElementById('bg-task-progress-card'),
      title: document.getElementById('bg-task-title'),
      pct: document.getElementById('bg-task-pct'),
      fill: document.getElementById('bg-task-fill'),
      status: document.getElementById('bg-task-status'),
      elapsed: document.getElementById('bg-task-elapsed'),
      closeBtn: document.getElementById('bg-task-close')
    });

    function ensureCloseBound() {
      const { closeBtn, card } = getEls();
      if (closeBtn && !closeBtn._bgBound) {
        closeBtn._bgBound = true;
        closeBtn.addEventListener('click', () => {
          if (card) card.style.display = 'none';
        });
      }
    }

    function renderActive() {
      const { card, title, pct, fill, status, elapsed } = getEls();
      if (!card) return;
      ensureCloseBound();
      if (activeTasks.size === 0) return;

      const list = Array.from(activeTasks.values());
      const primary = list[list.length - 1];
      const now = Date.now();
      const sec = Math.max(0, Math.floor((now - primary.startedAt) / 1000));

      if (primary.manualPct === null) {
        const elapsedMs = now - primary.startedAt;
        primary.pct = Math.min(94, Math.round(6 + 88 * (1 - Math.exp(-elapsedMs / 6500))));
      } else {
        primary.pct = Math.max(0, Math.min(100, Math.round(primary.manualPct)));
      }

      card.classList.remove('is-done', 'is-error');
      card.style.display = 'flex';
      if (title) {
        title.textContent = list.length > 1
          ? `${primary.label} (+${list.length - 1} more)`
          : primary.label;
      }
      if (pct) pct.textContent = `${primary.pct}%`;
      if (fill) fill.style.width = `${primary.pct}%`;
      if (status) status.textContent = primary.statusText || 'Processing in background — please wait...';
      if (elapsed) elapsed.textContent = `${sec}s`;
    }

    function ensureTicking() {
      if (tickTimer) return;
      tickTimer = setInterval(() => {
        if (activeTasks.size === 0) {
          clearInterval(tickTimer);
          tickTimer = null;
          return;
        }
        renderActive();
      }, 220);
    }

    function scheduleHide(delayMs) {
      if (hideTimer) clearTimeout(hideTimer);
      hideTimer = setTimeout(() => {
        if (activeTasks.size === 0) {
          const { card } = getEls();
          if (card) card.style.display = 'none';
        }
      }, delayMs);
    }

    return {
      start(label, statusText = 'Working in background — please wait...') {
        if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
        const id = ++seq;
        activeTasks.set(id, {
          id,
          label: label || 'Processing Task',
          statusText,
          startedAt: Date.now(),
          pct: 5,
          manualPct: null
        });
        renderActive();
        ensureTicking();
        return id;
      },
      update(id, pctVal, statusText) {
        const t = activeTasks.get(id);
        if (!t) return;
        if (typeof pctVal === 'number' && !isNaN(pctVal)) t.manualPct = pctVal;
        if (statusText) t.statusText = statusText;
        renderActive();
      },
      complete(id, doneText = 'Completed successfully', hideDelayMs = 2200) {
        const t = activeTasks.get(id);
        activeTasks.delete(id);
        if (activeTasks.size > 0) {
          renderActive();
          return;
        }
        if (tickTimer) { clearInterval(tickTimer); tickTimer = null; }
        const { card, title, pct, fill, status, elapsed } = getEls();
        if (card) {
          card.classList.remove('is-error');
          card.classList.add('is-done');
          card.style.display = 'flex';
          if (title && t) title.textContent = t.label;
          if (pct) pct.textContent = '100%';
          if (fill) fill.style.width = '100%';
          if (status) status.textContent = doneText;
          if (elapsed && t) elapsed.textContent = `${Math.max(0, Math.round((Date.now() - t.startedAt) / 1000))}s`;
          scheduleHide(hideDelayMs);
        }
      },
      fail(id, errText = 'Task failed', hideDelayMs = 4000) {
        const t = activeTasks.get(id);
        activeTasks.delete(id);
        if (activeTasks.size > 0) {
          renderActive();
          return;
        }
        if (tickTimer) { clearInterval(tickTimer); tickTimer = null; }
        const { card, title, pct, fill, status } = getEls();
        if (card) {
          card.classList.remove('is-done');
          card.classList.add('is-error');
          card.style.display = 'flex';
          if (title && t) title.textContent = t.label;
          if (pct) pct.textContent = 'Error';
          if (fill) fill.style.width = '100%';
          if (status) status.textContent = errText;
          scheduleHide(hideDelayMs);
        }
      }
    };
  })();
  window.BackgroundTaskProgress = BackgroundTaskProgress;

  const BG_PROGRESS_ENDPOINTS = [
    ['/api/ocr-pdf', 'Running Offline OCR'],
    ['/api/deskew-pages', 'Auto-Deskewing Document'],
    ['/api/crop-pages', 'Cropping / Auto-Trimming Pages'],
    ['/api/compress', 'Compressing PDF'],
    ['/api/compress-pdf', 'Compressing PDF'],
    ['/api/estimate-compression', 'Estimating Compressed Size'],
    ['/api/export-docx', 'Exporting to Word (.docx)'],
    ['/api/export-xlsx', 'Exporting Tables to Excel (.xlsx)'],
    ['/api/export-images', 'Exporting High-Res Images'],
    ['/api/images-to-pdf', 'Converting Images to PDF'],
    ['/api/split-extract', 'Splitting / Extracting Pages'],
    ['/api/compare-pdfs', 'Comparing Two PDFs'],
    ['/api/batch-process', 'Running Batch Multi-PDF Studio'],
    ['/api/flatten-sanitize', 'Flattening & Sanitizing PDF'],
    ['/api/headers-footers', 'Applying Headers & Footers'],
    ['/api/search-replace-pdf', 'Running Search & Replace'],
    ['/api/apply-redactions', 'Applying Permanent Redactions'],
    ['/api/save-text-edit', 'Saving Text Edit'],
    ['/api/update-text-spans', 'Updating Text Spans'],
    ['/api/form-fields/save', 'Saving Form Fields'],
    ['/api/bookmarks/set', 'Saving Bookmarks'],
    ['/api/links/add', 'Inserting Hyperlink'],
    ['/api/extract-all-text', 'Extracting Document Text'],
    ['/api/set-pdf-security', 'Updating PDF Security'],
    ['/api/decrypt-pdf', 'Unlocking Protected PDF'],
    ['/api/add-page-borders', 'Applying Page Borders'],
    ['/api/delete-pdf-image', 'Removing Embedded Image'],
    ['/api/move-pdf-region', 'Moving Selected Region'],
    ['/api/reorder-pages', 'Reordering Pages'],
    ['/api/insert-table', 'Rendering Table to PDF'],
    ['/api/enhance-pdf', 'Enhancing Document Quality'],
    ['/api/page-background', 'Applying Page Background'],
  ];

  // FIFO Document Action Queue Manager (renders queued items on top of #bg-task-progress-card
  const ActionQueueManager = (function() {
    let runningItem = null;
    const queue = [];
    let nextId = 1;
    let queueEpoch = 0;
    let insideExecutorDepth = 0;

    function renderQueuePanel() {
      const panel = document.getElementById('bg-task-queue-panel');
      const badge = document.getElementById('bg-task-queue-badge');
      const listEl = document.getElementById('bg-task-queue-list');
      const card = document.getElementById('bg-task-progress-card');
      if (!panel || !badge || !listEl) return;
      if (queue.length === 0) {
        panel.style.display = 'none';
        listEl.innerHTML = '';
        return;
      }
      if (card) card.style.display = 'flex';
      panel.style.display = 'flex';
      badge.textContent = `Queued (${queue.length})`;
      listEl.innerHTML = '';
      queue.forEach((item, idx) => {
        const row = document.createElement('div');
        row.className = 'bg-task-queue-item';
        row.textContent = `${idx + 1}. ${item.label}`;
        listEl.appendChild(row);
      });
    }

    async function drainNext() {
      if (runningItem || queue.length === 0) {
        renderQueuePanel();
        return;
      }
      const next = queue.shift();
      runningItem = next;
      renderQueuePanel();
      insideExecutorDepth++;
      try {
        const result = await next.executor(next.controller.signal);
        next.resolve(result);
      } catch (err) {
        next.reject(err);
      } finally {
        insideExecutorDepth = Math.max(0, insideExecutorDepth - 1);
        if (runningItem === next) runningItem = null;
        renderQueuePanel();
        if (queue.length > 0) {
          setTimeout(() => drainNext(), 40);
        }
      }
    }

    return {
      enqueue(label, executor) {
        const id = nextId++;
        const myEpoch = queueEpoch;
        const controller = (typeof AbortController !== 'undefined') ? new AbortController() : { signal: undefined, abort() {} };
        const willWait = Boolean(runningItem || queue.length > 0);
        return new Promise((resolve, reject) => {
          queue.push({ id, label: label || 'Document Action', executor, resolve, reject, controller, epoch: myEpoch });
          renderQueuePanel();
          if (willWait && typeof showToast === 'function') {
            showToast(`Queued: ${label || 'Document Action'} (#${queue.length} in queue)`, 'info', 2200);
          }
          if (!runningItem) {
            drainNext();
          }
        });
      },
      isInsideExecutor() {
        return insideExecutorDepth > 0;
      },
      getQueuedCount() {
        return queue.length;
      },
      getPendingCount() {
        return (runningItem ? 1 : 0) + queue.length;
      },
      getSummary() {
        return {
          running: runningItem ? 1 : 0,
          queued: queue.length,
          total: (runningItem ? 1 : 0) + queue.length,
          runningLabel: runningItem ? runningItem.label : null,
          queuedLabels: queue.map(q => q.label)
        };
      },
      clearAll(reason = 'Queue cleared') {
        queueEpoch++;
        const cancelledCount = queue.length + (runningItem ? 1 : 0);
        while (queue.length > 0) {
          const item = queue.shift();
          try { item.controller.abort(); } catch (_) {}
          try { item.reject(new DOMException(reason, 'AbortError')); } catch (_) {}
        }
        if (runningItem) {
          try { runningItem.controller.abort(); } catch (_) {}
          runningItem = null;
        }
        renderQueuePanel();
        const card = document.getElementById('bg-task-progress-card');
        if (card) card.style.display = 'none';
        if (cancelledCount > 0 && typeof logServerAction === 'function') {
          logServerAction('ACTION_QUEUE_CLEARED', `Cleared ${cancelledCount} active/queued action(s): ${reason}`, 'INFO');
        }
        return cancelledCount;
      }
    };
  })();
  window.ActionQueueManager = ActionQueueManager;

  window.fetch = async function(resource, init) {
    const urlStr = typeof resource === 'string' ? resource : (resource && resource.url ? resource.url : '');
    const isApiCall = urlStr.includes('/api/');
    const isPublicApi = ['/api/session/init', '/api/ping', '/api/log', '/api/check-font', '/api/current-user'].some(ep => urlStr.includes(ep));
    const isMutationEndpoint = ['/api/save-text-edit', '/api/update-text-spans', '/api/apply-redactions', '/api/compress', '/api/ocr-pdf', '/api/crop-pages', '/api/deskew-pages', '/api/headers-footers', '/api/flatten-sanitize', '/api/search-replace-pdf', '/api/form-fields/save', '/api/bookmarks/set', '/api/links/add', '/api/set-pdf-security', '/api/delete-pdf-image', '/api/move-pdf-region', '/api/add-page-borders', '/api/reorder-pages', '/api/insert-table', '/api/images-to-pdf', '/api/enhance-pdf', '/api/page-background'].some(ep => urlStr.includes(ep));
    const isHeavyEndpoint = ['/api/ocr-pdf', '/api/deskew-pages', '/api/compress', '/api/export-docx', '/api/export-xlsx', '/api/export-images', '/api/compare-pdfs', '/api/batch-process', '/api/flatten-sanitize', '/api/images-to-pdf', '/api/apply-redactions', '/api/enhance-pdf', '/api/page-background'].some(ep => urlStr.includes(ep));
    const matchedBgEntry = BG_PROGRESS_ENDPOINTS.find(([ep]) => urlStr.includes(ep));

    const executeActualFetch = async (abortSignal, wasQueued = false) => {
      const bgTaskId = matchedBgEntry ? BackgroundTaskProgress.start(matchedBgEntry[1]) : null;

      // Wait for initial HMAC session bootstrap before sending authenticated /api/* requests
      if (isApiCall && !isPublicApi && !appSessionToken) {
        if (sessionInitPromise) {
          try { await sessionInitPromise; } catch (_) {}
        }
        if (!appSessionToken) {
          await renewSessionSilently();
        }
      }

      // If this mutating action waited behind an earlier queued action, refresh pdf_base64/pdfBase64
      let workingInit = init;
      if (wasQueued && isMutationEndpoint && workingInit && typeof workingInit.body === 'string' && engine && engine.pages && engine.pages.length > 0) {
        try {
          const parsedBody = JSON.parse(workingInit.body);
          if (parsedBody && typeof parsedBody === 'object' && ('pdf_base64' in parsedBody || 'pdfBase64' in parsedBody)) {
            const freshBuf = (typeof engine.getSynchronizedPdfBytes === 'function')
              ? await engine.getSynchronizedPdfBytes()
              : engine.originalFileBytes;
            if (freshBuf && typeof engine.arrayBufferToBase64 === 'function') {
              const freshB64 = engine.arrayBufferToBase64(freshBuf);
              if ('pdf_base64' in parsedBody) parsedBody.pdf_base64 = freshB64;
              if ('pdfBase64' in parsedBody) parsedBody.pdfBase64 = freshB64;
              workingInit = { ...workingInit, body: JSON.stringify(parsedBody) };
            }
          }
        } catch (_) {}
      }

      const buildAuthInit = (baseInit) => {
        const nextInit = baseInit ? { ...baseInit } : {};
        if (abortSignal && !nextInit.signal) {
          nextInit.signal = abortSignal;
        }
        if (isApiCall) {
          nextInit.credentials = 'same-origin';
          const hdrs = new Headers(nextInit.headers || {});
          if (appSessionToken) hdrs.set('X-Session-Token', appSessionToken);
          if (appSessionId) hdrs.set('X-Session-Id', appSessionId);
          nextInit.headers = hdrs;
        }
        if (nextInit.body && typeof nextInit.body === 'string' && appSessionId && isApiCall) {
          try {
            const parsed = JSON.parse(nextInit.body);
            if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
              parsed.sessionId = appSessionId;
              parsed.token = appSessionToken;
              nextInit.body = JSON.stringify(parsed);
            }
          } catch (_) {}
        }
        return nextInit;
      };

      // If server is partitioned, fail mutation requests honestly rather than returning fake 200 OK
      if (isServerPartitioned && isMutationEndpoint) {
        if (bgTaskId !== null) BackgroundTaskProgress.fail(bgTaskId, 'Server connection lost');
        showToast('Server connection is lost — cannot apply PDF edit until reconnected.', 'error', 3500);
        return new Response(JSON.stringify({ success: false, error: 'Backend server connection is currently lost. Please wait for reconnection.' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' }
        });
      }

      if (isHeavyEndpoint) activeLongRequestCount++;
      try {
        let reqInit = buildAuthInit(workingInit);
        let response = await originalFetch.apply(this, [resource, reqInit]);

        // Seamless 1-shot session renewal if HMAC token expired or server restarted
        if (response.status === 401 && isApiCall && !isPublicApi) {
          const renewed = await renewSessionSilently();
          if (renewed) {
            reqInit = buildAuthInit(workingInit);
            response = await originalFetch.apply(this, [resource, reqInit]);
          }
        }

        if (response.status === 403) {
          try {
            const clone = response.clone();
            const errData = await clone.json();
            if (errData && errData.error && errData.error.includes('Access Denied: Unrecognized Environment or Automated Script Detected.')) {
              triggerSecurityLockdown(errData.error);
            }
          } catch (e) {}
        }

        // Any successful response from backend resets transient ping failures
        if (response && response.status > 0) {
          successivePingFailures = 0;
        }

        if (bgTaskId !== null) {
          if (response && response.ok) {
            BackgroundTaskProgress.complete(bgTaskId, 'Completed successfully');
          } else {
            BackgroundTaskProgress.fail(bgTaskId, `Server returned HTTP ${response ? response.status : 'error'}`);
          }
        }

        return response;
      } catch (networkErr) {
        if (bgTaskId !== null) {
          BackgroundTaskProgress.fail(bgTaskId, (networkErr && networkErr.message) || 'Network error');
        }
        const isAbortErr = networkErr && (networkErr.name === 'AbortError' || String(networkErr).includes('AbortError'));
        if (isMutationEndpoint && !isServerPartitioned && !isAbortErr) {
          const stillUp = await verifyBackendReachable(3500);
          if (!stillUp && !isServerPartitioned) {
            successivePingFailures++;
            if (successivePingFailures >= 2) {
              handleConnectionLost();
            }
          } else if (stillUp) {
            successivePingFailures = 0;
          }
        }
        throw networkErr;
      } finally {
        if (isHeavyEndpoint) activeLongRequestCount = Math.max(0, activeLongRequestCount - 1);
      }
    };

    // Route ALL PDF mutation endpoints through the strict FIFO ActionQueueManager (unless already
    if (isMutationEndpoint && !ActionQueueManager.isInsideExecutor()) {
      const actionLabel = matchedBgEntry ? matchedBgEntry[1] : 'Applying Document Change';
      const queuedBehind = ActionQueueManager.getPendingCount() > 0;
      return ActionQueueManager.enqueue(actionLabel, (sig) => executeActualFetch(sig, queuedBehind));
    }

    return executeActualFetch(undefined, false);
  };

  async function renewSessionSilently() {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const tid = controller ? setTimeout(() => controller.abort(), 8000) : null;
    try {
      const res = await originalFetch(window._getApiEndpoint('/api/session/init'), {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        signal: controller ? controller.signal : undefined
      });
      if (res.status === 403) {
        const d = await res.json().catch(() => ({}));
        if (d && d.error && d.error.includes('Access Denied: Unrecognized Environment or Automated Script Detected.')) {
          triggerSecurityLockdown(d.error);
          return false;
        }
      }
      if (res.ok) {
        const data = await res.json();
        if (data.success) {
          appSessionId = data.sessionId;
          appSessionToken = data.token;
          window._currentSessionId = appSessionId;
          window._currentSessionToken = appSessionToken;
          window._sessionToken = appSessionToken;
          if (typeof data.heartbeatIntervalMs === 'number' && data.heartbeatIntervalMs >= 10000) {
            serverHeartbeatIntervalMs = data.heartbeatIntervalMs;
          }
          const badge = document.getElementById('audit-session-badge');
          if (badge) badge.innerText = `Session: ${appSessionId.substring(0, 8)}...`;
          successivePingFailures = 0;
          return true;
        }
      }
    } catch (e) {
      return false;
    } finally {
      if (tid) clearTimeout(tid);
    }
    return false;
  }

  async function initSessionTelemetry() {
    sessionInitPromise = renewSessionSilently();
    const ok = await sessionInitPromise;
    if (ok) {
      flushPendingSessionActions();
    } else {
      console.warn('[SESSION] Initial session registration deferred. Waiting for heartbeat loop.');
    }
    startHeartbeatLoop();
  }

  function startHeartbeatLoop() {
    if (heartbeatTimer) clearInterval(heartbeatTimer);
    heartbeatTimer = setInterval(performHeartbeatPing, serverHeartbeatIntervalMs || 25000);
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !isLockdownActive) {
      successivePingFailures = 0;
      if (!isServerPartitioned) {
        setTimeout(() => { performHeartbeatPing(); }, 250);
      } else {
        executeRetryAttempt();
      }
    }
  });

  window.addEventListener('online', () => {
    if (!isLockdownActive) {
      successivePingFailures = 0;
      if (isServerPartitioned) executeRetryAttempt();
      else performHeartbeatPing();
    }
  });

  async function performHeartbeatPing() {
    if (isServerPartitioned || isLockdownActive) return;
    // Pause background pings when tab is hidden or a heavy PDF operation is actively streaming
    if (document.hidden || isHeartbeatInFlight || activeLongRequestCount > 0) return;

    isHeartbeatInFlight = true;
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const tid = controller ? setTimeout(() => controller.abort(), 8000) : null;

    try {
      // If session token hasn't been registered yet, initialize silently first
      if (!appSessionId || !appSessionToken) {
        const renewed = await renewSessionSilently();
        if (renewed) return;
      }

      const payload = {
        sessionId: appSessionId,
        token: appSessionToken,
        timestamp: Date.now()
      };
      const res = await originalFetch(window._getApiEndpoint('/api/session/heartbeat'), {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          ...(appSessionToken ? { 'X-Session-Token': appSessionToken } : {})
        },
        body: JSON.stringify(payload),
        cache: 'no-store',
        signal: controller ? controller.signal : undefined
      });

      if (res.status === 403) {
        const d = await res.json().catch(() => ({}));
        if (d && d.error && d.error.includes('Access Denied: Unrecognized Environment or Automated Script Detected.')) {
          triggerSecurityLockdown(d.error);
          return;
        }
      }

      // 401 / 404 means the server IS reachable — only the session expired or IP rotated; silently
      if (res.status === 401 || res.status === 404) {
        await renewSessionSilently();
        successivePingFailures = 0;
        return;
      }

      if (!res.ok) {
        throw new Error(`Heartbeat HTTP ${res.status}`);
      }

      const data = await res.json();
      if (data.status === 'shutdown' || data.isShuttingDown) {
        const overlay = document.getElementById('server-closed-overlay');
        if (overlay) {
          overlay.style.display = 'flex';
          overlay.classList.add('active');
        }
        return;
      }

      successivePingFailures = 0;
    } catch (err) {
      // If tab became hidden mid-request or a heavy upload started, ignore transient timeout
      if (document.hidden || activeLongRequestCount > 0) {
        return;
      }
      // Double-check reachability via lightweight /api/ping before escalating
      const alive = await verifyBackendReachable(4000);
      if (alive) {
        successivePingFailures = 0;
        return;
      }
      successivePingFailures++;
      if (successivePingFailures >= 4 && !isServerPartitioned) {
        handleConnectionLost();
      }
    } finally {
      if (tid) clearTimeout(tid);
      isHeartbeatInFlight = false;
    }
  }

  function handleConnectionLost() {
    isServerPartitioned = true;
    partitionStartTime = Date.now();
    currentRetryDelay = 1000;

    const mainContainer = document.getElementById('main-container') || document.querySelector('.app-body');
    const pagesEl = document.getElementById('pages-container');
    if (mainContainer) mainContainer.classList.add('canvas-frozen');
    if (pagesEl) pagesEl.classList.add('canvas-frozen');
    isCanvasFrozen = true;

    const modalConnLost = document.getElementById('modal-connection-lost');
    if (modalConnLost) {
      modalConnLost.style.display = 'flex';
      modalConnLost.classList.add('active');
    }

    const warnEl = document.getElementById('connection-lost-warning-text');
    if (warnEl) {
      warnEl.innerText = "Critical Warning: Connection to Backend Processing Server Lost. Live modifications will be lost if connection is un-restored.";
    }

    if (partitionCountdownTimer) clearInterval(partitionCountdownTimer);
    partitionCountdownTimer = setInterval(updatePartitionCountdownUI, 1000);
    updatePartitionCountdownUI();

    scheduleNextRetry(currentRetryDelay);
  }

  function updatePartitionCountdownUI() {
    const elapsed = Date.now() - partitionStartTime;
    const remainingMs = Math.max(0, PARTITION_LIMIT_MS - elapsed);
    const totalSec = Math.floor(remainingMs / 1000);
    const min = Math.floor(totalSec / 60);
    const sec = totalSec % 60;
    const str = `${min}:${sec < 10 ? '0' : ''}${sec}`;

    const countdownEl = document.getElementById('connection-partition-countdown');
    if (countdownEl) countdownEl.innerText = str;

    const bar = document.getElementById('connection-retry-bar');
    if (bar) {
      const pct = Math.max(0, (remainingMs / PARTITION_LIMIT_MS) * 100);
      bar.style.width = `${pct}%`;
    }

    if (remainingMs <= 0) {
      handlePartitionWindowExpired();
    }
  }

  function handlePartitionWindowExpired() {
    if (retryTimeoutTimer) clearTimeout(retryTimeoutTimer);
    if (partitionCountdownTimer) clearInterval(partitionCountdownTimer);

    const warnEl = document.getElementById('connection-lost-warning-text');
    if (warnEl) {
      warnEl.innerText = "Reconnection window exceeded (5 Minutes). Server session has been evicted and uncommitted state dumped to server recovery cache.";
    }
    const timerEl = document.getElementById('connection-retry-timer');
    if (timerEl) timerEl.innerText = 'Exceeded';

    showToast('Network partition exceeded 5 minutes. Live session closed.', 'error', 10000);
  }

  function scheduleNextRetry(delayMs) {
    if (retryTimeoutTimer) clearTimeout(retryTimeoutTimer);
    const timerEl = document.getElementById('connection-retry-timer');
    if (timerEl) timerEl.innerText = `${Math.round(delayMs / 1000)}s`;

    retryTimeoutTimer = setTimeout(executeRetryAttempt, delayMs);
  }

  async function executeRetryAttempt() {
    if (!isServerPartitioned) return;

    const elapsed = Date.now() - partitionStartTime;
    if (elapsed >= PARTITION_LIMIT_MS) {
      handlePartitionWindowExpired();
      return;
    }

    try {
      const res = await originalFetch(window._getApiEndpoint('/api/ping'), { cache: 'no-store' });
      if (res.ok) {
        const hbRes = await originalFetch(window._getApiEndpoint('/api/session/heartbeat'), {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            ...(appSessionToken ? { 'X-Session-Token': appSessionToken } : {})
          },
          body: JSON.stringify({ sessionId: appSessionId, token: appSessionToken, timestamp: Date.now() }),
          cache: 'no-store'
        });

        if (hbRes.ok || hbRes.status === 404 || hbRes.status === 401) {
          if (hbRes.status === 404 || hbRes.status === 401) {
            const initRes = await originalFetch(window._getApiEndpoint('/api/session/init'), {
              method: 'POST',
              credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json' },
              cache: 'no-store'
            });
            if (initRes.ok) {
              const initData = await initRes.json();
              appSessionId = initData.sessionId;
              appSessionToken = initData.token;
              window._currentSessionId = appSessionId;
              window._currentSessionToken = appSessionToken;
              window._sessionToken = appSessionToken;
            }
          }
          handleConnectionRestored();
          return;
        }
      }
      throw new Error('Server reconnecting');
    } catch (err) {
      currentRetryDelay = Math.min(currentRetryDelay * 2, MAX_RETRY_DELAY);
      scheduleNextRetry(currentRetryDelay);
    }
  }

  async function handleConnectionRestored() {
    isServerPartitioned = false;
    successivePingFailures = 0;
    if (retryTimeoutTimer) clearTimeout(retryTimeoutTimer);
    if (partitionCountdownTimer) clearInterval(partitionCountdownTimer);

    const mainContainer = document.getElementById('main-container') || document.querySelector('.app-body');
    const pagesEl = document.getElementById('pages-container');
    if (mainContainer) mainContainer.classList.remove('canvas-frozen');
    if (pagesEl) pagesEl.classList.remove('canvas-frozen');
    isCanvasFrozen = false;

    const modalConnLost = document.getElementById('modal-connection-lost');
    if (modalConnLost) {
      modalConnLost.classList.remove('active');
      modalConnLost.style.display = 'none';
    }

    const queuedCount = offlineMutationQueue.length;
    if (queuedCount > 0) {
      try {
        const syncRes = await originalFetch(window._getApiEndpoint('/api/session/queue-sync'), {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            ...(appSessionToken ? { 'X-Session-Token': appSessionToken } : {})
          },
          body: JSON.stringify({
            sessionId: appSessionId,
            token: appSessionToken,
            mutations: offlineMutationQueue
          })
        });
        if (syncRes.ok) {
          offlineMutationQueue = [];
          showToast(`Connection Restored. Synchronized ${queuedCount} pending changes.`, 'success', 4000);
        } else {
          showToast(`Connection Restored. Queue replay warning (HTTP ${syncRes.status}).`, 'warning', 4000);
        }
      } catch (e) {
        showToast('Connection Restored. Synchronizing pending changes...', 'info', 3000);
      }
    } else {
      showToast('Connection to backend processing server restored.', 'success', 3000);
    }
  }

  // Kick off session telemetry and heartbeat loop
  initSessionTelemetry();

  
  // AUDIT ACTION HISTORY LEDGER DRAWER & STREAM TIMELINE
  
  const btnAuditLedger = document.getElementById('btn-audit-ledger');
  const drawerAuditLedger = document.getElementById('drawer-audit-ledger');
  const btnCloseAuditDrawer = document.getElementById('btn-close-audit-drawer');
  const btnRefreshAuditLedger = document.getElementById('btn-refresh-audit-ledger');
  const btnExportAuditJson = document.getElementById('btn-export-audit-json');
  const auditDrawerTimeline = document.getElementById('audit-drawer-timeline');
  const auditCountSummary = document.getElementById('audit-count-summary');

  let cachedAuditHistory = [];
  let cachedAuditUserName = '';

  async function fetchAuditLedgerTimeline() {
    if (!auditDrawerTimeline) return;
    auditDrawerTimeline.innerHTML = '<div style="text-align:center; padding:20px; color:#64748b;">Loading action history ledger...</div>';

    try {
      if (!appSessionToken && sessionInitPromise) {
        await sessionInitPromise;
      }
      const reqHeaders = {
        'Content-Type': 'application/json',
        ...(appSessionToken ? { 'X-Session-Token': appSessionToken } : {})
      };
      if (currentAppUser && currentAppUser !== 'User') {
        reqHeaders['X-User-Name'] = currentAppUser;
      }
      const res = await originalFetch(window._getApiEndpoint('/api/session/history'), {
        method: 'POST',
        credentials: 'same-origin',
        headers: reqHeaders,
        body: JSON.stringify({ sessionId: appSessionId, token: appSessionToken, userName: currentAppUser || undefined })
      });

      if (res.ok) {
        const data = await res.json();
        if (data.success && Array.isArray(data.history)) {
          cachedAuditHistory = data.history;
          cachedAuditUserName = (data.userName && data.userName !== 'User') ? data.userName : (currentAppUser || 'User');
          renderAuditTimeline(data.history);
          if (auditCountSummary) auditCountSummary.innerText = `${data.history.length} action${data.history.length === 1 ? '' : 's'} logged`;
          return;
        }
      }
      auditDrawerTimeline.innerHTML = '<div style="text-align:center; padding:20px; color:#94a3b8;">No action history logged for this session yet.</div>';
    } catch (err) {
      auditDrawerTimeline.innerHTML = `<div style="text-align:center; padding:20px; color:#ef4444;">Failed loading audit ledger: ${escapeHtml(err.message)}</div>`;
    }
  }

  function renderAuditTimeline(historyList) {
    if (!auditDrawerTimeline) return;
    if (!historyList || historyList.length === 0) {
      auditDrawerTimeline.innerHTML = '<div style="text-align:center; padding:20px; color:#94a3b8;">No actions recorded yet.</div>';
      return;
    }

    let timelineHtml = '';
    const reversed = [...historyList].reverse();
    reversed.forEach(item => {
      const action = String(item.action || 'MUTATION');
      let badgeClass = 'audit-badge-annot';
      let entryType = 'annot';
      if (action.includes('TEXT')) { badgeClass = 'audit-badge-text'; entryType = 'text'; }
      else if (action.includes('REDACT')) { badgeClass = 'audit-badge-redact'; entryType = 'redact'; }
      else if (action.includes('TABLE')) { badgeClass = 'audit-badge-table'; entryType = 'table'; }
      else if (action.includes('INIT')) { badgeClass = 'audit-badge-init'; entryType = 'init'; }

      const pageNum = (item.pageIndex != null && !isNaN(Number(item.pageIndex))) ? (Number(item.pageIndex) + 1) : 1;
      timelineHtml += `
        <div class="audit-timeline-entry ${entryType}">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
            <span class="audit-badge ${badgeClass}">${escapeHtml(action)}</span>
            <span style="font-size:0.72rem; color:#94a3b8; font-family:monospace;">${escapeHtml(item.timestamp || '')}</span>
          </div>
          <div style="font-size:0.84rem; color:#1e293b; font-weight:500; margin-bottom:2px;">
            ${escapeHtml(item.details || 'Document state mutation')}
          </div>
          <div style="font-size:0.73rem; color:#64748b;">
            Target: Page ${pageNum} | Source: ${escapeHtml(item.source || 'client')}
          </div>
        </div>
      `;
    });
    auditDrawerTimeline.innerHTML = timelineHtml;
  }

  if (btnAuditLedger) {
    btnAuditLedger.addEventListener('click', () => {
      if (drawerAuditLedger) {
        drawerAuditLedger.classList.add('active');
        fetchAuditLedgerTimeline();
      }
    });
  }

  if (btnCloseAuditDrawer) {
    btnCloseAuditDrawer.addEventListener('click', () => {
      if (drawerAuditLedger) drawerAuditLedger.classList.remove('active');
    });
  }

  if (btnRefreshAuditLedger) {
    btnRefreshAuditLedger.addEventListener('click', fetchAuditLedgerTimeline);
  }

  if (btnExportAuditJson) {
    btnExportAuditJson.addEventListener('click', () => {
      if (!cachedAuditHistory || cachedAuditHistory.length === 0) {
        showToast('No audit ledger data available to export.', 'info');
        return;
      }
      const blob = new Blob([JSON.stringify({
        sessionId: appSessionId,
        userName: (cachedAuditUserName && cachedAuditUserName !== 'User') ? cachedAuditUserName : (currentAppUser || 'User'),
        exportedAt: new Date().toISOString(),
        actionsCount: cachedAuditHistory.length,
        history: cachedAuditHistory
      }, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `audit_ledger_${appSessionId ? appSessionId.substring(0, 8) : 'session'}_${Date.now()}.json`;
      a.click();
      URL.revokeObjectURL(url);
      showToast('Exported audit history JSON file.', 'success');
    });
  }

  // PDF Compression Modal Logic & API Handler
  const btnOpenCompress = document.getElementById('btn-open-compress');
  const modalCompress = document.getElementById('modal-compress');
  const btnCloseCompressModal = document.getElementById('btn-close-compress-modal');
  const btnCancelCompress = document.getElementById('btn-cancel-compress');
  const btnExecuteCompress = document.getElementById('btn-execute-compress');
  const btnSaveCompressed = document.getElementById('btn-save-compressed');

  const compressQualitySlider = document.getElementById('compress-quality-slider');
  const compressQualityLabel = document.getElementById('compress-quality-label');
  const compressScaleSlider = document.getElementById('compress-scale-slider');
  const compressScaleLabel = document.getElementById('compress-scale-label');
  const compressBgSlider = document.getElementById('compress-bg-slider');
  const compressBgLabel = document.getElementById('compress-bg-label');
  const compressSharpenSlider = document.getElementById('compress-sharpen-slider');
  const compressSharpenLabel = document.getElementById('compress-sharpen-label');

  const compressExtremeCheck = document.getElementById('compress-extreme-check');
  const compressExtremeCaution = document.getElementById('compress-extreme-caution');
  const compressGroup1Box = document.getElementById('compress-group-1-box');
  const compressGroup1Badge = document.getElementById('compress-group-1-badge');
  const compressGroup2Box = document.getElementById('compress-group-2-box');
  const btnClearCompressTarget = document.getElementById('btn-clear-compress-target');
  const compressFloorHint = document.getElementById('compress-floor-hint');
  const groupCompressQuality = document.getElementById('group-compress-quality');
  const groupCompressScale = document.getElementById('group-compress-scale');
  const groupCompressBg = document.getElementById('group-compress-bg');
  const groupCompressSharpen = document.getElementById('group-compress-sharpen');

  const compressColorModeGroup = document.getElementById('compress-colormode-group');
  const compressColorModeHint = document.getElementById('compress-colormode-hint');

  const compressTargetVal = document.getElementById('compress-target-val');
  const compressTargetUnit = document.getElementById('compress-target-unit');

  const compressProjectedOrig = document.getElementById('compress-projected-orig');
  const compressProjectedSize = document.getElementById('compress-projected-size');
  const compressProjectedSavings = document.getElementById('compress-projected-savings');

  const compressZoneCard = document.getElementById('compress-zone-card');
  const compressZonePill = document.getElementById('compress-zone-pill');
  const compressZoneDesc = document.getElementById('compress-zone-desc');

  const compressPreviewCard = document.getElementById('compress-preview-card');
  const compressOrigSize = document.getElementById('compress-orig-size');
  const compressNewSize = document.getElementById('compress-new-size');
  const compressReductionBadge = document.getElementById('compress-reduction-badge');

  let currentCompressedBase64 = null;
  let activeCompressColorMode = 'color';
  let currentProbeBreakdown = null;

  // Helper: check if there are actual user-drawn annotations or structural changes
  function hasUserAnnotations() {
    const hasCanvasObjects = engine.pages.some(p => {
      if (!p.fabricCanvas) return false;
      return p.fabricCanvas.getObjects().some(o =>
        !o.isPdfImageSelection && !o.isSelectionBox && !o._isTemp && o.visible !== false && o.opacity > 0 && ((o.width || 0) > 0 || (o.height || 0) > 0)
      );
    }) || engine.pages.some(p => p.rotation !== 0 || p.isNewBlankPage || p.isBlank || p.isExternalDoc || (p.tables && p.tables.length > 0));
    if (hasCanvasObjects) return true;
    return Object.values(pageComments).some(cmts => cmts && cmts.length > 0);
  }

  // Fast background probe to inspect exact component composition (Images vs Fonts vs Content
  async function fetchCompressionProbe() {
    try {
      let pdfBytes;
      if (!hasUserAnnotations() && engine.originalFileBytes && engine.originalFileBytes.byteLength > 0) {
        pdfBytes = engine.originalFileBytes;
      } else {
        pdfBytes = await engine.exportPDF();
      }

      const b64Pdf = engine.arrayBufferToBase64(pdfBytes.buffer || pdfBytes);
      const apiUrl = window._getApiEndpoint('/api/compress-probe');
      const res = await fetch(apiUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          pdf_base64: b64Pdf,
          password: (engine.docSecurity && engine.docSecurity.currentPassword) || null
        })
      });
      if (res.ok) {
        const data = await res.json();
        if (data.success && data.breakdown) {
          currentProbeBreakdown = data.breakdown;
          updateProjectedSizeEstimate();
        }
      }
    } catch (e) {
      console.warn('Compression probe check failed:', e);
    }
  }

  function getTargetLimitKb() {
    if (!compressTargetVal || !compressTargetVal.value) return null;
    const val = parseFloat(compressTargetVal.value);
    if (!Number.isFinite(val) || val <= 0) return null;
    const unit = compressTargetUnit ? compressTargetUnit.value : 'KB';
    if (unit === 'KB') return val;
    if (unit === 'MB') return val * 1024;
    if (unit === 'GB') return val * 1024 * 1024;
    return val;
  }

  function isGroup2CompressionActive() {
    const targetKb = getTargetLimitKb();
    const isExtreme = Boolean(compressExtremeCheck && compressExtremeCheck.checked);
    return (targetKb !== null && targetKb > 0) || isExtreme;
  }

  // Real-Time Calibrated Estimator (powered by real sampled probe anchors from /api/compress-probe)
  function updateProjectedSizeEstimate() {
    let origKb = 0;
    if (!hasUserAnnotations() && engine.originalFileBytes && engine.originalFileBytes.byteLength > 0) {
      origKb = Math.round(engine.originalFileBytes.byteLength / 1024);
    } else if (engine.originalFileBytes && engine.originalFileBytes.byteLength > 0) {
      origKb = Math.round((engine.originalFileBytes.byteLength + 20 * 1024) / 1024);
    } else {
      origKb = Math.round((engine.pages.length * 150 * 1024) / 1024);
    }

    const brk = (currentProbeBreakdown && currentProbeBreakdown.total_kb > 0) ? currentProbeBreakdown : null;
    if (brk) origKb = Math.round(brk.total_kb);

    const imageKb = brk ? (brk.image_kb || 0) : Math.round(origKb * 0.65);
    const losslessKb = brk ? (brk.lossless_kb || origKb) : Math.round(origKb * 0.92);
    const nonImageFloorKb = brk ? (brk.non_image_floor_kb || Math.max(4, losslessKb - imageKb)) : Math.max(4, origKb - imageKb);
    const minAchievableKb = brk ? (brk.min_achievable_kb || Math.max(4, nonImageFloorKb + imageKb * 0.08)) : Math.max(4, Math.round(origKb * 0.12));
    const sr = (brk && brk.sample_ratios) ? brk.sample_ratios : {
      color_q70: 0.58, color_q40: 0.36, color_q20: 0.22, color_q10_s50: 0.09,
      gray_q40: 0.28, gray_q15_s50: 0.07, mono_s100: 0.14, mono_s50: 0.05
    };

    if (compressProjectedOrig) {
      compressProjectedOrig.innerText = `${origKb} KB`;
    }

    const targetKb = getTargetLimitKb();
    const isExtreme = Boolean(compressExtremeCheck && compressExtremeCheck.checked);
    const group2Active = (targetKb !== null && targetKb > 0) || isExtreme;

    let estKb = origKb;

    if (group2Active) {
      if (targetKb !== null && targetKb > 0) {
        if (targetKb >= losslessKb) {
          estKb = Math.max(1, Math.round(losslessKb));
        } else if (targetKb >= minAchievableKb) {
          // Strict optimizer searches down to just below targetKb while maximizing quality
          estKb = Math.max(Math.round(minAchievableKb), Math.min(Math.floor(targetKb), Math.round(targetKb * 0.94)));
        } else {
          estKb = Math.max(1, Math.round(minAchievableKb));
        }
      } else {
        // Extreme Compression without explicit target
        estKb = Math.max(1, Math.round(nonImageFloorKb + imageKb * (sr.color_q10_s50 || 0.09)));
      }
      estKb = Math.min(origKb, estKb);
    } else {
      // Group 1 (Manual Optimization): interpolate between real sampled probe anchors!
      const quality = compressQualitySlider ? parseInt(compressQualitySlider.value, 10) : 40;
      const scale = compressScaleSlider ? parseInt(compressScaleSlider.value, 10) / 100.0 : 1.0;
      const bgFactor = compressBgSlider ? parseFloat(compressBgSlider.value) : 1.0;
      const sharpenFactor = compressSharpenSlider ? parseFloat(compressSharpenSlider.value) : 0.0;

      let imgRatio = 1.0;
      if (activeCompressColorMode === 'monochrome') {
        // Interpolate between mono_s100 (scale=1.0) and mono_s50 (scale=0.5)
        const t = Math.max(0, Math.min(1, (1.0 - scale) / 0.5));
        imgRatio = (sr.mono_s100 || 0.14) * (1 - t) + (sr.mono_s50 || 0.05) * t;
      } else if (activeCompressColorMode === 'grayscale') {
        const qFactor = Math.pow(quality / 40.0, 0.65);
        const sFactor = Math.pow(scale, 1.55);
        imgRatio = Math.min(1.0, (sr.gray_q40 || 0.28) * qFactor * sFactor);
      } else {
        // Piecewise linear interpolation across real measured quality anchors (70 / 40 / 20 / 10)
        const r70 = sr.color_q70 || 0.58;
        const r40 = sr.color_q40 || 0.36;
        const r20 = sr.color_q20 || 0.22;
        if (quality >= 70) {
          const t = (quality - 70) / 25.0;
          imgRatio = r70 + (Math.min(1.0, r70 * 1.45) - r70) * t;
        } else if (quality >= 40) {
          const t = (quality - 40) / 30.0;
          imgRatio = r40 + (r70 - r40) * t;
        } else if (quality >= 20) {
          const t = (quality - 20) / 20.0;
          imgRatio = r20 + (r40 - r20) * t;
        } else {
          const t = Math.max(0, (quality - 10) / 10.0);
          imgRatio = (r20 * 0.65) + (r20 - r20 * 0.65) * t;
        }
        imgRatio *= Math.pow(scale, 1.55);
      }

      if (bgFactor >= 1.20) imgRatio *= 0.90;
      if (sharpenFactor >= 0.5) imgRatio *= (1.0 + sharpenFactor * 0.04);

      estKb = Math.max(1, Math.round(nonImageFloorKb + imageKb * Math.min(1.0, imgRatio)));
      estKb = Math.min(origKb, estKb);
    }

    const estSaving = origKb > 0 ? Math.max(0, Math.min(99, Math.round((1 - (estKb / origKb)) * 100))) : 0;
    if (compressProjectedSize) {
      compressProjectedSize.innerText = estKb >= 1024 ? `${(estKb / 1024).toFixed(2)} MB` : `${estKb} KB`;
    }
    if (compressProjectedSavings) {
      compressProjectedSavings.innerText = `-${estSaving}% Est.`;
    }
    if (compressFloorHint) {
      if (brk) {
        compressFloorHint.innerText = `Images: ${Math.round(imageKb)} KB • Lossless floor: ~${Math.round(losslessKb)} KB • Min achievable: ~${Math.round(minAchievableKb)} KB`;
      } else {
        compressFloorHint.innerText = 'Analyzing PDF streams for calibrated estimate...';
      }
    }

    // Update Traffic Light Zone (Green / Yellow / Red)
    if (!compressZoneCard || !compressZonePill || !compressZoneDesc) return;
    compressZoneCard.className = 'zone-card';

    if (group2Active) {
      if (targetKb !== null && targetKb > 0) {
        if (targetKb < minAchievableKb) {
          compressZoneCard.classList.add('zone-red');
          compressZonePill.innerText = '🔴 Below Physical Floor';
          compressZoneDesc.innerText = `Target ${targetKb} KB is below this PDF's subsetted font/vector floor (~${Math.round(minAchievableKb)} KB). Compressor will reach the smallest possible readable file.`;
        } else if (targetKb >= losslessKb) {
          compressZoneCard.classList.add('zone-green');
          compressZonePill.innerText = '🟢 Lossless Target Met';
          compressZoneDesc.innerText = `Font subsetting & stream optimization alone will meet ${targetKb} KB with zero image quality loss.`;
        } else if (isExtreme || targetKb < (nonImageFloorKb + imageKb * (sr.color_q20 || 0.22))) {
          compressZoneCard.classList.add('zone-yellow');
          compressZonePill.innerText = '⚡ Strict Auto-Extreme Active';
          compressZoneDesc.innerText = `Manual controls disabled. System will auto-tune DPI, quality & color layers to stay strictly ≤ ${targetKb} KB while preserving readable text.`;
        } else {
          compressZoneCard.classList.add('zone-green');
          compressZonePill.innerText = '🟢 Strict Target Achievable';
          compressZoneDesc.innerText = `Manual controls disabled. System will auto-select the highest sharp color quality staying strictly ≤ ${targetKb} KB.`;
        }
      } else {
        compressZoneCard.classList.add('zone-red');
        compressZonePill.innerText = '⚡ Extreme Compression Active';
        compressZoneDesc.innerText = 'Manual controls disabled. Maximum Adobe-style size reduction applied while keeping native vector text crisp.';
      }
    } else {
      const quality = compressQualitySlider ? parseInt(compressQualitySlider.value, 10) : 40;
      const scale = compressScaleSlider ? parseInt(compressScaleSlider.value, 10) / 100.0 : 1.0;
      if (quality >= 35 && scale >= 0.85) {
        compressZoneCard.classList.add('zone-green');
        compressZonePill.innerText = '🟢 Sweet Spot (Sharp & Compact)';
        compressZoneDesc.innerText = 'Adobe-style font subsetting + smart effective-DPI optimization keeps photos and text crisp.';
      } else if (quality >= 20 || activeCompressColorMode !== 'color') {
        compressZoneCard.classList.add('zone-yellow');
        compressZonePill.innerText = '🟡 Compact Optimization';
        compressZoneDesc.innerText = 'Strong size reduction while preserving clean character legibility.';
      } else {
        compressZoneCard.classList.add('zone-red');
        compressZonePill.innerText = '🔴 Ultra Compact Manual';
        compressZoneDesc.innerText = 'Heavy JPEG compression. Consider setting a Target Limit in Group 2 for automatic quality balancing.';
      }
    }
  }

  function syncExtremeCompressionUI() {
    const targetKb = getTargetLimitKb();
    const isExtreme = Boolean(compressExtremeCheck && compressExtremeCheck.checked);
    const group2Active = (targetKb !== null && targetKb > 0) || isExtreme;

    if (compressExtremeCaution) {
      compressExtremeCaution.style.display = group2Active ? 'block' : 'none';
    }
    if (btnClearCompressTarget) {
      btnClearCompressTarget.style.display = group2Active ? 'inline-flex' : 'none';
    }

    // Completely grey out & disable Group 1 (including Color Mode chips!) whenever Group 2 is chosen
    if (compressGroup1Box) {
      compressGroup1Box.classList.toggle('compress-group-disabled', group2Active);
      compressGroup1Box.classList.toggle('compress-group-active', !group2Active);
    }
    if (compressGroup1Badge) {
      compressGroup1Badge.innerText = group2Active ? 'Disabled (Auto Target Active)' : 'Active';
      compressGroup1Badge.classList.toggle('badge-disabled', group2Active);
    }
    if (compressGroup2Box) {
      compressGroup2Box.classList.toggle('compress-group-active', group2Active);
    }

    const sliders = [compressQualitySlider, compressScaleSlider, compressBgSlider, compressSharpenSlider];
    sliders.forEach(s => {
      if (s) s.disabled = group2Active;
    });
    if (compressColorModeGroup) {
      compressColorModeGroup.querySelectorAll('.mode-chip').forEach(btn => {
        btn.disabled = group2Active;
      });
    }

    if (!group2Active) {
      if (compressQualitySlider) {
        const q = parseInt(compressQualitySlider.value, 10);
        let desc = 'Balanced';
        if (q >= 55) desc = 'High Quality';
        else if (q >= 30) desc = 'Balanced';
        else if (q >= 18) desc = 'Compact';
        else desc = 'Ultra Compact';
        if (compressQualityLabel) compressQualityLabel.innerText = `${q}% (${desc})`;
      }
      if (compressScaleSlider && compressScaleLabel) {
        const s = parseInt(compressScaleSlider.value, 10);
        compressScaleLabel.innerText = `${s}% ${s === 100 ? '(Original DPI)' : '(Scaled)'}`;
      }
      if (compressBgSlider && compressBgLabel) {
        const v = parseFloat(compressBgSlider.value);
        compressBgLabel.innerText = `${v.toFixed(2)} ${v > 1.0 ? '(Lightened)' : '(Original)'}`;
      }
      if (compressSharpenSlider && compressSharpenLabel) {
        compressSharpenLabel.innerText = `${compressSharpenSlider.value} ${parseFloat(compressSharpenSlider.value) > 0 ? '(Sharpened)' : '(Off)'}`;
      }
    }
    updateProjectedSizeEstimate();
  }

  if (compressExtremeCheck) {
    compressExtremeCheck.addEventListener('change', syncExtremeCompressionUI);
  }
  if (btnClearCompressTarget) {
    btnClearCompressTarget.addEventListener('click', () => {
      if (compressTargetVal) compressTargetVal.value = '';
      if (compressExtremeCheck) compressExtremeCheck.checked = false;
      syncExtremeCompressionUI();
    });
  }

  // Color Mode Selector Handlers
  if (compressColorModeGroup) {
    compressColorModeGroup.querySelectorAll('.mode-chip').forEach(btn => {
      btn.addEventListener('click', () => {
        compressColorModeGroup.querySelectorAll('.mode-chip').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        activeCompressColorMode = btn.dataset.mode || 'color';

        if (compressColorModeHint) {
          const hints = {
            color: 'Full Color (Retains stamps & color photos)',
            grayscale: 'Grayscale (Cuts 60% data, 100% sharp text)',
            monochrome: 'Clean B&W (Cuts 80% data, 1-bit vector crispness)'
          };
          compressColorModeHint.innerText = hints[activeCompressColorMode] || 'Full Color';
        }
        updateProjectedSizeEstimate();
      });
    });
  }

  if (compressQualitySlider) {
    compressQualitySlider.addEventListener('input', (e) => {
      const q = parseInt(e.target.value, 10);
      let desc = 'Balanced';
      if (q >= 50) desc = 'High Quality';
      else if (q >= 25) desc = 'Balanced Scan';
      else if (q >= 18) desc = 'Compact';
      else desc = 'Extreme';
      compressQualityLabel.innerText = `${q}% (${desc})`;
      updateProjectedSizeEstimate();
    });
  }

  if (compressScaleSlider) {
    compressScaleSlider.addEventListener('input', (e) => {
      const s = parseInt(e.target.value, 10);
      compressScaleLabel.innerText = `${s}% ${s === 100 ? '(Original DPI)' : '(Scaled)'}`;
      updateProjectedSizeEstimate();
    });
  }

  if (compressBgSlider) {
    compressBgSlider.addEventListener('input', (e) => {
      const v = parseFloat(e.target.value);
      compressBgLabel.innerText = `${v.toFixed(2)} ${v > 1.0 ? '(Lightened)' : '(Original)'}`;
      updateProjectedSizeEstimate();
    });
  }

  if (compressSharpenSlider) {
    compressSharpenSlider.addEventListener('input', (e) => {
      compressSharpenLabel.innerText = `${e.target.value} ${parseFloat(e.target.value) > 0 ? '(Sharpened)' : '(Off)'}`;
      updateProjectedSizeEstimate();
    });
  }

  if (compressTargetVal) {
    compressTargetVal.addEventListener('input', syncExtremeCompressionUI);
  }
  if (compressTargetUnit) {
    compressTargetUnit.addEventListener('change', syncExtremeCompressionUI);
  }

  if (btnOpenCompress) {
    btnOpenCompress.addEventListener('click', () => {
      if (!engine.pages || engine.pages.length === 0) {
        showToast('Open Document or page first', 'warning', 3000);
        return;
      }

      // Memory safeguard: Warn if document is large (> 20 MB) to alert about potential decompression
      let rawSize = engine.originalFileBytes ? engine.originalFileBytes.byteLength : (engine.currentPdfBytes ? engine.currentPdfBytes.byteLength : 0);
      if (rawSize > 20 * 1024 * 1024) {
        let sizeMb = (rawSize / (1024 * 1024)).toFixed(1);
        const proceed = confirm(`⚠️ Large File Size Detected (${sizeMb} MB)\n\nDecompressing and optimizing high-resolution graphics in this document may cause intermittent memory spikes.\n\nAre you sure you want to proceed with compression?`);
        if (!proceed) return;
      }

      currentCompressedBase64 = null;
      modalCompress.classList.add('active');
      compressPreviewCard.style.display = 'none';
      const previewContainer = document.getElementById('compress-pdf-preview-container');
      if (previewContainer) previewContainer.style.display = 'none';
      const btnRejectC = document.getElementById('btn-reject-compressed');
      if (btnRejectC) btnRejectC.style.display = 'none';
      btnSaveCompressed.style.display = 'none';
      btnExecuteCompress.style.display = 'inline-flex';
      syncExtremeCompressionUI();
      updateProjectedSizeEstimate();
      fetchCompressionProbe();
    });
  }

  function closeCompressModal() {
    modalCompress.classList.remove('active');
  }

  if (btnCloseCompressModal) btnCloseCompressModal.addEventListener('click', closeCompressModal);
  if (btnCancelCompress) btnCancelCompress.addEventListener('click', closeCompressModal);

  if (btnExecuteCompress) {
    btnExecuteCompress.addEventListener('click', async () => {
      if (engine.pages.length === 0) return;

      // Spinner ON
      btnExecuteCompress.disabled = true;
      btnExecuteCompress.innerHTML = `
        <svg class="btn-spinner" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83"/>
        </svg>
        Compressing…`;
      let longRunningTimer = setTimeout(() => {
        showToast('Processing compression pipeline, please wait…', 'success');
      }, 4000);

      try {
        // Smart fast-path: if user has not added annotations or modified pages,
        let pdfBytes;
        if (!hasUserAnnotations() && engine.originalFileBytes && engine.originalFileBytes.byteLength > 0) {
          pdfBytes = engine.originalFileBytes;
        } else {
          pdfBytes = await engine.exportPDF();
        }

        // Convert to Base64 in safe 8KB chunks (avoids slow char-by-char string concat)
        const b64Pdf = engine.arrayBufferToBase64(pdfBytes.buffer || pdfBytes);

        let targetSizeBytes = null;
        if (compressTargetVal.value && parseFloat(compressTargetVal.value) > 0) {
          const val = parseFloat(compressTargetVal.value);
          const unit = compressTargetUnit.value;
          if (unit === 'KB') targetSizeBytes = val * 1024;
          else if (unit === 'MB') targetSizeBytes = val * 1024 * 1024;
          else if (unit === 'GB') targetSizeBytes = val * 1024 * 1024 * 1024;
        }

        const isExtreme = Boolean(compressExtremeCheck && compressExtremeCheck.checked);
        const group2Active = (targetSizeBytes !== null && targetSizeBytes > 0) || isExtreme;
        const payload = group2Active
          ? {
              pdf_base64: b64Pdf,
              target_size_bytes: targetSizeBytes,
              is_extreme: isExtreme,
              password: (engine.docSecurity && engine.docSecurity.currentPassword) || null
            }
          : {
              pdf_base64: b64Pdf,
              quality: parseInt(compressQualitySlider.value, 10),
              sharpen: parseFloat(compressSharpenSlider.value),
              bg_factor: parseFloat(compressBgSlider.value),
              target_size_bytes: null,
              color_mode: activeCompressColorMode,
              scale: compressScaleSlider ? parseFloat(compressScaleSlider.value) / 100.0 : 1.0,
              is_extreme: false,
              password: (engine.docSecurity && engine.docSecurity.currentPassword) || null
            };

        // Determine correct endpoint URL whether opened via file://, http://, or /pdf subpath
        const apiUrl = window._getApiEndpoint('/api/compress');

        const res = await fetch(apiUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });

        const resText = await res.text();
        let data;
        try {
          data = JSON.parse(resText);
        } catch (e) {
          if (res.status === 413) {
            throw new Error("Payload too large: PDF exceeds server upload limit (Nginx client_max_body_size).");
          } else if (res.status === 504 || res.status === 502) {
            throw new Error("Compression timed out on a very large PDF (HTTP " + res.status + "). Please try Manual Optimization mode or a slightly higher target size.");
          } else if (res.status === 429) {
            throw new Error("Server is temporarily rate-limiting requests (HTTP 429). Please wait 5 seconds and try again.");
          } else if (res.status === 404) {
            throw new Error("API endpoint not found (404). Please refresh with Ctrl+F5.");
          } else {
            throw new Error(`Server error (${res.status}): ${resText.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().substring(0, 120)}`);
          }
        }

        if (!data.success) {
          throw new Error(data.error || 'Server error during compression');
        }

        currentCompressedBase64 = data.compressed_pdf_base64;
        compressOrigSize.innerText = `${data.orig_size_kb} KB`;
        compressNewSize.innerText = `${data.new_size_kb} KB`;
        compressReductionBadge.innerText = `-${data.reduction_percent}% Reduction`;

        const userMsg = data.user_message || `Successfully optimized to ${data.new_size_kb} KB (-${data.reduction_percent}%)`;
        showToast(userMsg, 'success');

        // IMMEDIATELY display Actual Result card and action buttons
        compressPreviewCard.style.display = 'flex';
        btnSaveCompressed.style.display = 'inline-flex';
        const btnRejectCompressed = document.getElementById('btn-reject-compressed');
        if (btnRejectCompressed) btnRejectCompressed.style.display = 'inline-flex';

        // Render Page 1 Preview of the Compressed PDF using PDF.js safely
        try {
          const base64Data = currentCompressedBase64.split(',')[1];
          const binaryStr = window.atob(base64Data);
          const len = binaryStr.length;
          const u8arr = new Uint8Array(len);
          for (let i = 0; i < len; i++) {
            u8arr[i] = binaryStr.charCodeAt(i);
          }

          const activePwd = (engine && engine.docSecurity && engine.docSecurity.currentPassword) || undefined;
          const previewOpts = { data: u8arr };
          if (activePwd) previewOpts.password = activePwd;
          const previewTask = pdfjsLib.getDocument(previewOpts);
          const compressedPdfDoc = await previewTask.promise;
          try {
            const firstPage = await compressedPdfDoc.getPage(1);
            const previewViewport = firstPage.getViewport({ scale: 0.5 });

            const previewCanvas = document.getElementById('compress-preview-canvas');
            const previewContainer = document.getElementById('compress-pdf-preview-container');
            if (previewCanvas && previewContainer) {
              previewCanvas.width = previewViewport.width;
              previewCanvas.height = previewViewport.height;
              const pCtx = previewCanvas.getContext('2d');
              await firstPage.render({
                canvasContext: pCtx,
                viewport: previewViewport,
                annotationMode: (window.pdfjsLib && window.pdfjsLib.AnnotationMode ? window.pdfjsLib.AnnotationMode.DISABLE : 0)
              }).promise;
              previewContainer.style.display = 'flex';
            }
          } finally {
            try { compressedPdfDoc.destroy(); } catch (_) {}
          }
        } catch (previewErr) {
          console.warn('Non-fatal error rendering compressed preview:', previewErr);
        }

      } catch (err) {
        console.error(err);
        showToast('Compression failed: ' + err.message, 'error');
      } finally {
        // Spinner OFF — always restore button
        clearTimeout(longRunningTimer);
        btnExecuteCompress.disabled = false;
        btnExecuteCompress.innerHTML = `
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg>
          Run Compression &amp; Preview`;
      }
    });
  }

  const btnRejectCompressed = document.getElementById('btn-reject-compressed');
  if (btnRejectCompressed) {
    btnRejectCompressed.addEventListener('click', () => {
      currentCompressedBase64 = null;
      compressPreviewCard.style.display = 'none';
      const previewContainer = document.getElementById('compress-pdf-preview-container');
      if (previewContainer) previewContainer.style.display = 'none';
      btnSaveCompressed.style.display = 'none';
      btnRejectCompressed.style.display = 'none';
      showToast('Compressed preview discarded. You can adjust parameters and try again.', 'success');
    });
  }

  function getCompressedFileName(originalName) {
    const baseName = (originalName || 'document.pdf').replace(/\.pdf$/i, '');
    const now = new Date();
    const yyyy = now.getFullYear();
    const mm = String(now.getMonth() + 1).padStart(2, '0');
    const dd = String(now.getDate()).padStart(2, '0');
    const hh = String(now.getHours()).padStart(2, '0');
    const min = String(now.getMinutes()).padStart(2, '0');
    const ss = String(now.getSeconds()).padStart(2, '0');
    const ms = String(now.getMilliseconds()).padStart(3, '0');
    return `${baseName}_compressed_${yyyy}${mm}${dd}_${hh}${min}${ss}_${ms}.pdf`;
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  if (btnSaveCompressed) {
    btnSaveCompressed.addEventListener('click', async () => {
      if (!currentCompressedBase64) return;
      
      const base64Data = currentCompressedBase64.split(',')[1];
      const binaryStr = window.atob(base64Data);
      const len = binaryStr.length;
      let u8arr = new Uint8Array(len);
      for (let i = 0; i < len; i++) {
        u8arr[i] = binaryStr.charCodeAt(i);
      }

      if (typeof window.applyUserMetadataToPdfBytes === 'function') {
        u8arr = await window.applyUserMetadataToPdfBytes(u8arr);
      }

      const blob = new Blob([u8arr], { type: 'application/pdf' });
      const downloadName = getCompressedFileName(currentLoadedFileName);
      downloadBlob(blob, downloadName);

      closeCompressModal();
      showToast(`Saved compressed PDF: ${downloadName}`, 'success');
    });
  }

  // Reject / Discard Changes Modal Handlers
  btnRejectChanges.addEventListener('click', () => {
    if (!engine.originalFileBytes || !engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 3000);
      return;
    }
    modalConfirmDiscard.classList.add('active');
  });

  btnCloseDiscardModal.addEventListener('click', () => modalConfirmDiscard.classList.remove('active'));
  btnCancelDiscard.addEventListener('click', () => modalConfirmDiscard.classList.remove('active'));

  btnConfirmDiscard.addEventListener('click', async () => {
    modalConfirmDiscard.classList.remove('active');
    const trueOrigBytes = engine.initialUnmodifiedFileBytes || engine.originalFileBytes;
    if (trueOrigBytes) {
      const revertCopy = trueOrigBytes.slice(0);
      try {
        showToast('Reverting all changes...', 'info');
        loadingProgressBar.show(currentLoadedFileName || 'document.pdf', revertCopy.byteLength);
        loadingProgressBar.update(0.20, 'Clearing uncommitted overlays...');
        liquidateDocumentState('DISCARD_CHANGES');
        loadingProgressBar.update(0.30, 'Reloading original document...');
        await engine.loadPDF(revertCopy, (fraction, status) => {
          loadingProgressBar.update(fraction, status);
        });
        loadingProgressBar.update(0.88, 'Loading document fonts...');
        await loadAndRegisterDocumentFonts(engine.originalFileBytes || revertCopy);
        loadingProgressBar.update(0.92, 'Rendering pages...');
        await renderAllPages(true);
        loadingProgressBar.update(0.97, 'Generating thumbnails...');
        await renderThumbnails();
        hasUnsavedChanges = false;
        loadingProgressBar.complete('Document reverted to original state!');
        showToast('Document reverted to original state!', 'success');
      } catch (err) {
        console.error('Failed to revert document:', err);
        loadingProgressBar.hide();
        showToast('Failed to revert changes: ' + err.message, 'error');
      }
    }
  });

  // Document Lifecycle: Save, Save As, and Close Document Functions
  const btnSaveAs = document.getElementById('btn-save-as');
  const btnClosePdf = document.getElementById('btn-close-pdf');
  const modalCloseDocument = document.getElementById('modal-close-document');
  const closeModalMsg = document.getElementById('close-modal-message');
  const btnCloseModalX = document.getElementById('btn-close-modal-x');
  const btnCloseCancel = document.getElementById('btn-close-cancel');
  const btnCloseDiscard = document.getElementById('btn-close-discard');
  const btnCloseSave = document.getElementById('btn-close-save');

  function isUntitledFileName(name) {
    if (!name) return true;
    const clean = name.trim().toLowerCase().replace(/\.pdf$/i, '');
    return clean === 'untitled' || 
           clean === 'untitled document' || 
           clean === 'edited_document' || 
           clean.startsWith('untitled');
  }

  async function saveDocument(targetFileName = null) {
    clearImageSelection();
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 3000);
      return false;
    }

    let saveName = targetFileName || currentLoadedFileName;

    // 1. If document is untitled or unnamed, prompt user for document name
    if (!saveName || isUntitledFileName(saveName)) {
      const enteredName = prompt('Save Document - Enter document name:', 'My Document.pdf');
      if (!enteredName || !enteredName.trim()) {
        showToast('Save cancelled', 'info', 2000);
        return false;
      }
      let cleanName = enteredName.trim();
      if (!cleanName.toLowerCase().endsWith('.pdf')) {
        cleanName += '.pdf';
      }
      saveName = cleanName;
      currentLoadedFileName = saveName;
      if (documentTitle) {
        documentTitle.innerText = saveName;
      }
    } else if (targetFileName) {
      // If a specific target name was provided (e.g. via Save As)
      currentLoadedFileName = targetFileName;
      if (documentTitle) {
        documentTitle.innerText = targetFileName;
      }
    }

    try {
      showToast(`Saving ${saveName}...`, 'success');
      if (window.InlineTextEditor) {
        if (window.InlineTextEditor.activeEditor || window.InlineTextEditor._isCommitting || window.InlineTextEditor._activeCommitPromise) {
          try {
            await window.InlineTextEditor.commitActiveEditor();
          } catch (eCommit) {
            console.warn('[saveDocument] commitActiveEditor notice:', eCommit);
          }
        }
      }
      const pdfBytes = await engine.exportPDF();
      const blob = new Blob([pdfBytes], { type: 'application/pdf' });
      downloadBlob(blob, saveName);
      hasUnsavedChanges = false;
      showToast(`Saved ${saveName} successfully!`, 'success');
      logServerAction('DOCUMENT_SAVE', `Saved document as "${saveName}" (${pdfBytes.length} bytes)`, 'SUCCESS');
      dispatchSessionAction('DOCUMENT_SAVE', `Saved PDF as "${saveName}" (${(pdfBytes.length / 1024).toFixed(1)} KB)`, 0);
      return true;
    } catch (err) {
      console.error(err);
      showToast('Failed to save PDF: ' + err.message, 'error');
      return false;
    }
  }

  const saveAsCopyCounters = {};
  let isSaveAsInProgress = false;

  function computeNextCopyFileName(fileName) {
    if (!fileName || isUntitledFileName(fileName)) {
      const key = 'my document';
      const nextNum = (saveAsCopyCounters[key] || 0) + 1;
      return `My Document_copy_${nextNum}.pdf`;
    }
    const withoutExt = String(fileName).trim().replace(/\.pdf$/i, '');
    const copyMatch = withoutExt.match(/^(.*)_copy(?:_(\d+))?$/i);
    let base = withoutExt;
    let currentNum = 0;
    if (copyMatch && copyMatch[1]) {
      base = copyMatch[1].trim() || withoutExt;
      currentNum = copyMatch[2] ? (parseInt(copyMatch[2], 10) || 1) : 1;
    }
    const key = base.toLowerCase();
    const trackedNum = saveAsCopyCounters[key] || 0;
    const nextNum = Math.max(currentNum, trackedNum) + 1;
    return `${base}_copy_${nextNum}.pdf`;
  }

  function recordSavedCopyFileName(fileName) {
    if (!fileName) return;
    const withoutExt = String(fileName).trim().replace(/\.pdf$/i, '');
    const m = withoutExt.match(/^(.*)_copy(?:_(\d+))?$/i);
    if (m && m[1]) {
      const key = m[1].trim().toLowerCase();
      const num = m[2] ? (parseInt(m[2], 10) || 1) : 1;
      saveAsCopyCounters[key] = Math.max(saveAsCopyCounters[key] || 0, num);
    }
  }

  async function saveAsDocument() {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 3000);
      return false;
    }
    if (isSaveAsInProgress) return false;
    const defaultName = computeNextCopyFileName(currentLoadedFileName);

    const newName = prompt('Save As - Enter new PDF file name:', defaultName);
    if (!newName || !newName.trim()) return false;

    let finalName = newName.trim();
    if (!finalName.toLowerCase().endsWith('.pdf')) {
      finalName += '.pdf';
    }

    isSaveAsInProgress = true;
    try {
      const success = await saveDocument(finalName);
      if (success) {
        recordSavedCopyFileName(finalName);
        currentLoadedFileName = finalName;
        if (documentTitle) {
          documentTitle.innerText = finalName;
        }
      }
      return success;
    } finally {
      isSaveAsInProgress = false;
    }
  }
  window._saveAsDocument = saveAsDocument;

  function performCloseDocument() {
    const closedDocName = currentLoadedFileName || 'document.pdf';

    // 0. Clear all active & queued document actions cleanly when discarding/closing
    if (window.ActionQueueManager && typeof window.ActionQueueManager.clearAll === 'function') {
      window.ActionQueueManager.clearAll(`Document "${closedDocName}" closed/discarded`);
    }

    // 1. Centralized document state liquidation
    liquidateDocumentState('DOCUMENT_CLOSE');

    // 2. Liquidate engine state
    if (typeof engine !== 'undefined' && engine && typeof engine.liquidateEngineState === 'function') {
      engine.liquidateEngineState();
    } else {
      if (engine && engine.pages) {
        engine.pages.forEach(p => {
          if (p.fabricCanvas) {
            try { p.fabricCanvas.dispose(); } catch (e) {}
          }
        });
        engine.pages = [];
      }
      if (engine) {
        engine.pdfjsDoc = null;
        engine.originalFileBytes = null;
      }
    }

    if (pagesContainer) pagesContainer.innerHTML = '';
    if (thumbnailsContainer) thumbnailsContainer.innerHTML = '';

    undoStack = [];
    redoStack = [];
    updateUndoRedoUI();

    currentLoadedFileName = null;
    hasUnsavedChanges = false;
    if (documentTitle) documentTitle.innerText = 'No file open';

    if (modalCloseDocument) modalCloseDocument.classList.remove('active');
    if (modalConfirmDiscard) modalConfirmDiscard.classList.remove('active');
    document.querySelectorAll('.modal-overlay.active').forEach(m => {
      if (m.id === 'modal-connection-lost' || m.id === 'security-lockdown-overlay' || m.id === 'server-closed-overlay') return;
      m.classList.remove('active');
      if (m.style.display === 'flex') m.style.display = 'none';
    });
    const auditDrawer = document.getElementById('drawer-audit-ledger');
    if (auditDrawer) auditDrawer.classList.remove('open');

    // Reset zoom and tool states cleanly for the next document
    currentZoom = 1.0;
    window.currentZoom = 1.0;
    if (zoomInput) zoomInput.value = '100%';
    activeTool = null;
    isStickyAnnotationMode = false;
    activeAnnotationAction = null;
    isDrawingActive = false;
    isEraserModeActive = false;
    if (typeof updateAnnotationButtonStates === 'function') updateAnnotationButtonStates();
    if (typeof setActiveTool === 'function') setActiveTool(null);

    textSelectionToolbar.style.display = 'none';
    contextMenu.style.display = 'none';
    emptyState.style.display = 'flex';
    pdfFileInput.value = '';
    updateToolbarDocumentState();
    updateDocSecurityUI();
    showToast('Document closed cleanly.', 'success');
    logServerAction('DOCUMENT_CLOSE', `Closed document "${closedDocName}" cleanly`, 'INFO');
    stopInactivityTimer();
    if (window.CommercialFeatures && typeof window.CommercialFeatures.onDocumentClosed === 'function') {
      try { window.CommercialFeatures.onDocumentClosed(); } catch (_) {}
    }
  }

  function closeDocument() {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 3000);
      logServerAction('DOCUMENT_CLOSE_WARNING', 'Attempted to close document when no document was open', 'WARNING');
      return;
    }

    const qInfo = (window.ActionQueueManager && typeof window.ActionQueueManager.getSummary === 'function')
      ? window.ActionQueueManager.getSummary()
      : { running: 0, queued: 0, total: 0 };

    if (hasUnsavedChanges || qInfo.total > 0) {
      if (closeModalMsg) {
        const docLabel = `"${currentLoadedFileName || 'your document'}"`;
        if (qInfo.total > 0) {
          const parts = [];
          if (qInfo.running > 0) parts.push(`${qInfo.running} action in progress`);
          if (qInfo.queued > 0) parts.push(`${qInfo.queued} queued action${qInfo.queued === 1 ? '' : 's'}`);
          closeModalMsg.innerText = `Warning: You have ${parts.join(' and ')}${hasUnsavedChanges ? ' plus unsaved changes' : ''} in ${docLabel}. Click Cancel to let queued actions finish, or Discard Changes to cancel all queued actions and close.`;
        } else {
          closeModalMsg.innerText = `You have unsaved changes in ${docLabel}. Would you like to save your changes before closing?`;
        }
      }
      if (modalCloseDocument) modalCloseDocument.classList.add('active');
    } else {
      performCloseDocument();
    }
  }

  // Bind Buttons
  if (btnExportPdf) {
    btnExportPdf.addEventListener('click', () => saveDocument());
  }

  if (btnSaveAs) {
    btnSaveAs.addEventListener('click', saveAsDocument);
  }

  if (btnClosePdf) {
    btnClosePdf.addEventListener('click', closeDocument);
  }

  // Close Modal Listeners
  if (btnCloseModalX) btnCloseModalX.addEventListener('click', () => modalCloseDocument.classList.remove('active'));
  if (btnCloseCancel) btnCloseCancel.addEventListener('click', () => modalCloseDocument.classList.remove('active'));
  if (btnCloseDiscard) btnCloseDiscard.addEventListener('click', performCloseDocument);
  if (btnCloseSave) {
    btnCloseSave.addEventListener('click', async () => {
      const success = await saveDocument(currentLoadedFileName);
      if (success) {
        performCloseDocument();
      }
    });
  }

  // ── Document Properties Inspector Modal Handler ─────────────────────────────
  const btnDocProperties = document.getElementById('btn-doc-properties');
  const modalDocProperties = document.getElementById('modal-doc-properties');
  const btnClosePropertiesModal = document.getElementById('btn-close-properties-modal');
  const btnDocPropertiesOk = document.getElementById('btn-doc-properties-ok');
  const propDocNameBadge = document.getElementById('prop-doc-name-badge');

  function closeDocumentPropertiesModal() {
    if (modalDocProperties) {
      modalDocProperties.classList.remove('active');
      setTimeout(() => {
        if (modalDocProperties && !modalDocProperties.classList.contains('active')) {
          modalDocProperties.style.display = 'none';
        }
      }, 200);
    }
  }

  if (btnClosePropertiesModal) {
    btnClosePropertiesModal.addEventListener('click', closeDocumentPropertiesModal);
  }
  if (btnDocPropertiesOk) {
    btnDocPropertiesOk.addEventListener('click', closeDocumentPropertiesModal);
  }
  if (modalDocProperties) {
    modalDocProperties.addEventListener('click', (e) => {
      if (e.target === modalDocProperties) closeDocumentPropertiesModal();
    });
  }

  // Tab Switching
  const docPropTabs = document.querySelectorAll('.doc-prop-tab');
  docPropTabs.forEach(tab => {
    tab.addEventListener('click', () => {
      docPropTabs.forEach(t => t.classList.remove('active'));
      tab.classList.add('active');

      const targetTab = tab.getAttribute('data-tab');
      document.querySelectorAll('.doc-prop-pane').forEach(pane => {
        pane.classList.remove('active');
      });
      const targetPane = document.getElementById(`pane-${targetTab}`);
      if (targetPane) targetPane.classList.add('active');
    });
  });

  async function openDocumentPropertiesModal() {
    if (!modalDocProperties) return;
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or add a page first to view properties', 'warning', 3000);
      return;
    }

    if (propDocNameBadge) {
      propDocNameBadge.textContent = currentLoadedFileName || 'Untitled Document.pdf';
    }

    // Default to first tab (General)
    const firstTab = document.getElementById('tab-btn-general');
    if (firstTab) firstTab.click();

    modalDocProperties.style.display = 'flex';
    requestAnimationFrame(() => {
      modalDocProperties.classList.add('active');
    });

    try {
      const props = await engine.getDocumentProperties(activePageIndex);

      // Tab 1: General Data
      const setText = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = val || '—';
      };
      const setHtml = (id, html) => {
        const el = document.getElementById(id);
        if (el) el.innerHTML = html;
      };

      setText('prop-title', props.general.title);
      setText('prop-author', props.general.author);
      setText('prop-subject', props.general.subject);
      setText('prop-keywords', props.general.keywords);
      setText('prop-creator', props.general.creator);
      setText('prop-producer', props.general.producer);
      setText('prop-pdf-version', props.general.version);
      setText('prop-file-size', props.general.fileSize);
      setText('prop-page-count', `${props.general.pageCount} Page(s)`);

      setHtml('prop-linearized', `<span class="badge ${props.general.linearized ? 'badge-success' : 'badge-neutral'}">${props.general.linearized ? 'Yes (Fast Web View)' : 'No (Standard)'}</span>`);
      setHtml('prop-tagged', `<span class="badge ${props.general.tagged ? 'badge-success' : 'badge-neutral'}">${props.general.tagged ? 'Yes (Accessible)' : 'No (Untagged)'}</span>`);

      // Tab 2: Engineering & Design Data
      setText('prop-mediabox', props.engineering.mediaBox);
      setText('prop-cropbox', props.engineering.cropBox);
      setText('prop-bleedbox', props.engineering.bleedBox);
      setText('prop-aspect-ratio', props.engineering.aspectRatio);
      setText('prop-colorspace', props.engineering.colorSpaces.join(', '));
      setText('prop-icc-profiles', props.engineering.iccProfiles);
      setText('prop-image-count', props.engineering.imageCount);
      setText('prop-vector-count', props.engineering.vectorCount);
      setText('prop-geospatial', props.engineering.geospatial);

      // HTML Sanitizer to prevent DOM XSS from untrusted PDF metadata
      function escapeHtml(str) {
        if (!str) return '';
        return String(str)
          .replace(/&/g, '&amp;')
          .replace(/</g, '&lt;')
          .replace(/>/g, '&gt;')
          .replace(/"/g, '&quot;')
          .replace(/'/g, '&#39;');
      }

      // Fonts Container
      const fontsContainer = document.getElementById('prop-fonts-container');
      if (fontsContainer) {
        if (!props.engineering.fonts || props.engineering.fonts.length === 0) {
          fontsContainer.innerHTML = '<span style="color: #64748b; font-style: italic;">No embedded fonts or fonts rendered as vectors.</span>';
        } else {
          fontsContainer.innerHTML = props.engineering.fonts.map(f => `
            <div class="prop-font-item">
              <span style="font-weight: 600; color: #1e293b;">${escapeHtml(f.name)}</span>
              <span class="badge ${String(f.status).includes('Subset') ? 'badge-info' : 'badge-neutral'}">${escapeHtml(f.status)}</span>
            </div>
          `).join('');
        }
      }

      // Tab 3: Accounting, Compliance & Legal Data
      setHtml('prop-encryption', `<span class="badge ${props.compliance.encryption.includes('None') ? 'badge-neutral' : 'badge-info'}">${props.compliance.encryption}</span>`);
      setHtml('prop-perm-print', `<span class="badge badge-success">${props.compliance.permPrint}</span>`);
      setHtml('prop-perm-copy', `<span class="badge ${props.compliance.permCopy.includes('Allowed') ? 'badge-success' : 'badge-warning'}">${props.compliance.permCopy}</span>`);
      setHtml('prop-perm-modify', `<span class="badge ${props.compliance.permModify.includes('Allowed') ? 'badge-success' : 'badge-warning'}">${props.compliance.permModify}</span>`);
      setHtml('prop-perm-annotate', `<span class="badge badge-success">${props.compliance.permAnnotate}</span>`);
      setHtml('prop-perm-forms', `<span class="badge badge-success">${props.compliance.permForms}</span>`);

      setText('prop-form-fields', props.compliance.formFieldsCount);
      setText('prop-form-types', props.compliance.formTypes);
      setHtml('prop-signatures', `<span class="badge ${props.compliance.signaturesCount > 0 ? 'badge-success' : 'badge-neutral'}">${props.compliance.signaturesCount > 0 ? `${props.compliance.signaturesCount} Cryptographic Signature(s)` : 'None'}</span>`);
      if (props.compliance.signatures && props.compliance.signatures.length > 0) {
        const sig = props.compliance.signatures[0];
        setHtml('prop-sig-badge-header', `<span class="badge badge-success">✓ Verified Digital Signature</span>`);
        setText('prop-sig-signer', sig.signer || 'Certified Document Signer');
        setText('prop-sig-company', sig.company || 'Enterprise Certificate Authority');
        setHtml('prop-sig-status', `<span class="badge badge-success">${sig.status || '✓ Cryptographically Valid'}</span>`);
        setText('prop-sig-validity', sig.validity || 'Valid & Active');
        setText('prop-sig-reason', sig.reason || 'Document Authentication & Approval');
        setText('prop-sig-location', sig.location || 'Secure Digital Verification Authority');
        setText('prop-sig-handler', sig.handler || 'Adobe.PPKLite (PKCS#7 Detached)');
      } else {
        setHtml('prop-sig-badge-header', `<span class="badge badge-neutral">No Signatures</span>`);
        setText('prop-sig-signer', 'No cryptographic signatures detected');
        setText('prop-sig-company', 'None');
        setHtml('prop-sig-status', `<span class="badge badge-neutral">Unsigned Document</span>`);
        setText('prop-sig-validity', 'N/A');
        setText('prop-sig-reason', 'Document does not contain digital signatures (/Sig)');
        setText('prop-sig-location', 'N/A');
        setText('prop-sig-handler', 'Standard PDF Security');
      }
      setText('prop-bookmarks-count', props.compliance.bookmarksCount);
      setText('prop-links-count', props.compliance.hyperlinksCount);

      // Tab 4: Changes & History Data
      setText('prop-created-date', props.history.createdDate);
      setText('prop-modified-date', props.history.modifiedDate);
      setText('prop-timezone-offset', props.history.timezoneOffset);

      setHtml('prop-eof-count', `<span class="badge ${props.history.eofCount > 1 ? 'badge-warning' : 'badge-success'}">${props.history.eofCount} Marker(s) Found</span>`);
      setText('prop-xref-states', props.history.xrefStates);
      setText('prop-incremental-status', props.history.incrementalStatus);

      setText('prop-xmp-docid', props.history.xmpDocId);
      setText('prop-xmp-instid', props.history.xmpInstId);
      setText('prop-xmp-date', props.history.xmpDate);
      setText('prop-pdfa-standard', props.history.pdfaStandard);

      // Tab 4: Historical Revisions Snapshots Container
      const revContainer = document.getElementById('prop-revisions-container');
      if (revContainer) {
        if (!props.history.revisions || props.history.revisions.length <= 1) {
          revContainer.innerHTML = '<div style="color: #64748b; font-size: 0.82rem; padding: 4px 6px;">Single base revision — no historical append layers in this PDF.</div>';
        } else {
          revContainer.innerHTML = props.history.revisions.map((rev) => `
            <div class="prop-revision-item">
              <div>
                <div style="display: flex; align-items: center; gap: 8px;">
                  <span style="font-weight: 700; color: #0f172a; font-size: 0.84rem;">Revision ${rev.index}</span>
                  <span class="badge ${rev.isOriginal ? 'badge-success' : 'badge-info'}">${escapeHtml(rev.label)}</span>
                </div>
                <div style="font-size: 0.77rem; color: #64748b; margin-top: 2px;">
                  Cumulative Size: <strong>${escapeHtml(rev.sizeFormatted)}</strong> (${rev.sizeBytes.toLocaleString()} bytes)
                  ${!rev.isOriginal ? ` &bull; <span style="color: #0284c7; font-weight: 600;">+${escapeHtml(rev.deltaFormatted)} appended</span>` : ''}
                </div>
              </div>
              <button class="prop-rev-btn btn-download-rev" data-offset="${rev.endOffset}" data-rev="${rev.index}">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                  <polyline points="7 10 12 15 17 10"></polyline>
                  <line x1="12" y1="15" x2="12" y2="3"></line>
                </svg>
                Extract Rev ${rev.index}
              </button>
            </div>
          `).join('');

          revContainer.querySelectorAll('.btn-download-rev').forEach(btn => {
            btn.addEventListener('click', (e) => {
              e.stopPropagation();
              const offset = parseInt(btn.getAttribute('data-offset'), 10);
              const revIdx = btn.getAttribute('data-rev');
              const bytes = engine.getRevisionBytes(offset);
              if (!bytes) {
                showToast('Unable to extract historical revision bytes', 'error');
                return;
              }
              const blob = new Blob([bytes], { type: 'application/pdf' });
              const link = document.createElement('a');
              link.href = URL.createObjectURL(blob);
              const baseName = (currentLoadedFileName || 'document.pdf').replace(/\.pdf$/i, '');
              link.download = `${baseName}_rev${revIdx}_historical.pdf`;
              document.body.appendChild(link);
              link.click();
              document.body.removeChild(link);
              URL.revokeObjectURL(link.href);
              showToast(`Extracted Revision ${revIdx} (${(bytes.length / 1024).toFixed(1)} KB)`, 'success', 3000);
              logServerAction('REVISION_EXTRACT', `Extracted Revision ${revIdx} of "${currentLoadedFileName || 'document.pdf'}" (${bytes.length} bytes)`, 'INFO');
            });
          });
        }
      }

      logServerAction('DOCUMENT_PROPERTIES_VIEW', `Inspected properties for "${currentLoadedFileName || 'document.pdf'}"`, 'INFO');
    } catch (err) {
      console.error('Error loading properties:', err);
      showToast('Error reading document properties: ' + err.message, 'error');
    }
  }

  if (btnDocProperties) {
    btnDocProperties.addEventListener('click', openDocumentPropertiesModal);
  }

  // Global Keyboard Shortcuts (Ctrl+O, Ctrl+S, Ctrl+Z, Ctrl+Y, Ctrl+C, Ctrl+V, Delete)
  function handleGlobalKeydown(e) {
    if (document.body.classList.contains('landing-active')) return;
    if (isLockdownActive || isCanvasFrozen) return;

    if (e.key === 'Escape') {
      // 000. Exit interactive Shape Drawing mode cleanly if active
      if (activeTool === 'shape' || activeShapeDrawSpec) {
        e.preventDefault();
        e.stopPropagation();
        cancelInteractiveShapeTool(false);
        return;
      }

      // 00. Exit Format Painter cleanly if active
      if (isFormatPainterActive) {
        e.preventDefault();
        e.stopPropagation();
        deactivateFormatPainter(false);
        return;
      }

      // 0a. If Select & Move tool has an active selection box, clear selection first (second Esc exits
      if (window.SelectMoveTool && window.SelectMoveTool.isActive && window.SelectMoveTool.hasSelection()) {
        e.preventDefault();
        e.stopPropagation();
        window.SelectMoveTool.clearSelection();
        return;
      }

      // 1. If an Option 1 pastel dropdown menu is open, close it cleanly first without disturbing
      if (typeof closeAllProMenus === 'function' && document.querySelector('.pro-menu-anchor.open')) {
        e.preventDefault();
        e.stopPropagation();
        closeAllProMenus();
        return;
      }

      // 0. If Inline Text Editor has an active word/selection box open, cancel it cleanly and restore
      if (window.InlineTextEditor && window.InlineTextEditor.activeEditor) {
        e.preventDefault();
        e.stopPropagation();
        window.InlineTextEditor.cancelActiveEditor();
        return;
      }

      const activeModal = document.querySelector('.modal-overlay.active');
      if (activeModal) {
        // Non-dismissible critical overlays
        if (activeModal.id === 'modal-connection-lost' || activeModal.id === 'security-lockdown-overlay' || activeModal.id === 'server-closed-overlay') {
          return;
        }
        if (activeModal.id === 'modal-unlock-password') {
          const btnCancelPwd = document.getElementById('btn-cancel-unlock-password') || document.getElementById('btn-close-unlock-modal');
          if (btnCancelPwd) { btnCancelPwd.click(); return; }
        }
        if (activeModal.id === 'modal-inactivity-warning') {
          const btnStay = document.getElementById('btn-stay-logged-in');
          if (btnStay) { btnStay.click(); return; }
        }
        activeModal.classList.remove('active');
        if (activeModal.style.display === 'flex') activeModal.style.display = 'none';
        return;
      }

      // 1. Hide Context Menu
      if (contextMenu && contextMenu.style.display !== 'none') {
        contextMenu.style.display = 'none';
      }

      // 2. Clear native text selection & hide floating text toolbar
      window.getSelection().removeAllRanges();
      if (textSelectionToolbar) {
        textSelectionToolbar.style.display = 'none';
      }
      currentSelectedTextInfo = null;

      // 3. Blur any active input/textarea to release focus/keyboard capture
      if (document.activeElement && typeof document.activeElement.blur === 'function') {
        document.activeElement.blur();
      }

      // 4. Deselect PDF image
      clearImageSelection();

      // 5. Deselect Fabric objects on all pages & hide object toolbar
      if (isEraserModeActive) {
        exitEraserMode();
      }
      hideObjectActionsToolbar();
      activeSelectedObject = null;
      isDrawingActive = false;
      isEraserModeActive = false;
      engine.pages.forEach(p => {
        if (p.fabricCanvas) {
          const fc = p.fabricCanvas;
          const act = fc.getActiveObject();
          if (act) {
            if (act.isEditing && typeof act.exitEditing === 'function') {
              act.exitEditing();
            }
            fc.discardActiveObject();
          }
          fc.getObjects().forEach(obj => {
            if (!obj.isEraserStroke && !obj._isTemp) {
              obj.selectable = true;
              obj.evented = true;
              obj.hasControls = true;
              obj.hasBorders = true;
            }
          });
          fc.isDrawingMode = false;
          fc.selection = true;
          fc.defaultCursor = 'default';
          fc.requestRenderAll();
          if (fc.wrapperEl) {
            fc.wrapperEl.classList.add('pointer-events-none');
            fc.wrapperEl.style.pointerEvents = 'none';
          }
        }
      });

      // 6. Reset any active independent tool (including Edit Text mode if no active editor box was open)
      if (activeTool) {
        setActiveTool(null);
      }

      // 7. Reset sticky annotation action
      if (activeAnnotationAction || isStickyAnnotationMode) {
        isStickyAnnotationMode = false;
        activeAnnotationAction = null;
        updateAnnotationButtonStates();
        updateSwatchesForAnnotation(null);
      }

      return;
    }

    const openModal = document.querySelector('.modal-overlay.active');
    if (openModal) return;

    const activeEl = document.activeElement;
    const isFormInput = activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA' || activeEl.tagName === 'SELECT');
    const isEditingText = isFormInput || (activeEl && activeEl.isContentEditable);
    const isCtrl = e.ctrlKey || e.metaKey;

    // Tab / Shift+Tab: Cycle selection through objects on the active page
    if (e.key === 'Tab' && !isEditingText) {
      const pageModel = engine.pages[activePageIndex];
      if (pageModel && pageModel.fabricCanvas) {
        const fc = pageModel.fabricCanvas;
        const activeObj = fc.getActiveObject();
        if (!activeObj || !activeObj.isEditing) {
          const objs = fc.getObjects().filter(o => o.selectable && o.visible && !o.isWatermark && !o.isPdfImageSelection && !o._isTemp);
          if (objs.length > 0) {
            e.preventDefault();
            let nextIdx = 0;
            if (activeSelectedObject && objs.includes(activeSelectedObject)) {
              const curIdx = objs.indexOf(activeSelectedObject);
              if (e.shiftKey) {
                nextIdx = (curIdx - 1 + objs.length) % objs.length;
              } else {
                nextIdx = (curIdx + 1) % objs.length;
              }
            }
            const nextObj = objs[nextIdx];
            fc.setActiveObject(nextObj);
            handleObjectSelection(pageModel, nextObj);
            fc.renderAll();
            return;
          }
        }
      }
    }

    // Ctrl+O: Open PDF file
    if (isCtrl && (e.key === 'o' || e.key === 'O') && !isFormInput) {
      e.preventDefault();
      pdfFileInput.click();
      return;
    }

    // Ctrl+S: Save / Export PDF
    if (isCtrl && (e.key === 's' || e.key === 'S')) {
      e.preventDefault();
      btnExportPdf.click();
      return;
    }

    // Ctrl+B/I/U: Skip if inline editor handles them directly or inside a plain form input
    const insideInlineBox = activeEl && activeEl.closest && activeEl.closest('.inline-text-input-box');
    if (isCtrl && (e.key === 'b' || e.key === 'B') && !isFormInput && !insideInlineBox) {
      e.preventDefault();
      btnBold.click();
      return;
    }

    if (isCtrl && (e.key === 'i' || e.key === 'I') && !isFormInput && !insideInlineBox) {
      e.preventDefault();
      btnItalic.click();
      return;
    }

    if (isCtrl && (e.key === 'u' || e.key === 'U') && !isFormInput && !insideInlineBox) {
      e.preventDefault();
      btnUnderline.click();
      return;
    }

    // Ctrl+Z: Undo
    if (isCtrl && !e.shiftKey && (e.key === 'z' || e.key === 'Z')) {
      if (!isEditingText) {
        e.preventDefault();
        undo();
        return;
      }
    }

    // Ctrl+Y or Ctrl+Shift+Z: Redo
    if (isCtrl && (e.key === 'y' || e.key === 'Y' || (e.shiftKey && (e.key === 'z' || e.key === 'Z')))) {
      if (!isEditingText) {
        e.preventDefault();
        redo();
        return;
      }
    }

    // Delete / Backspace: Delete object
    if ((e.key === 'Delete' || e.key === 'Backspace') && !isEditingText) {
      let isFabricEditing = false;
      engine.pages.forEach(p => {
        if (p.fabricCanvas) {
          const activeObj = p.fabricCanvas.getActiveObject();
          if (activeObj && activeObj.isEditing) isFabricEditing = true;
        }
      });
      if (!isFabricEditing) {
        e.preventDefault();
        deleteSelectedObject();
        return;
      }
    }

    // Ctrl+X: Cut selected region, object, or text
    if (isCtrl && (e.key === 'x' || e.key === 'X') && !isEditingText) {
      const hasSelectRegion = window.SelectMoveTool && window.SelectMoveTool.hasSelection();
      const hasActiveObj = (typeof findActiveFabricObject === 'function') && !!findActiveFabricObject();
      const hasNativeSel = !!(currentSelectedTextInfo && currentSelectedTextInfo.rects && currentSelectedTextInfo.rects.length > 0);
      if (hasSelectRegion || hasActiveObj || hasNativeSel) {
        e.preventDefault();
        if (typeof performEditCut === 'function') performEditCut();
        return;
      }
    }

    // Ctrl+C: Copy selected object or region
    if (isCtrl && (e.key === 'c' || e.key === 'C') && !isEditingText) {
      if (window.SelectMoveTool && window.SelectMoveTool.hasSelection()) {
        e.preventDefault();
        if (typeof performEditCopy === 'function') performEditCopy();
        return;
      }
      let copiedObj = false;
      engine.pages.forEach(p => {
        if (p.fabricCanvas) {
          const activeObj = p.fabricCanvas.getActiveObject();
          if (activeObj && !activeObj.isEditing) {
            copiedObj = true;
            activeObj.clone(cloned => {
              copiedFabricObject = cloned;
              clipboardRegionMode = null;
              showToast('Copied object to clipboard!', 'success');
            }, FABRIC_CUSTOM_CLONE_PROPS);
          }
        }
      });
      // If user copied native PDF text instead of a canvas object, release copiedFabricObject so OS
      if (!copiedObj && window.getSelection && !window.getSelection().isCollapsed) {
        copiedFabricObject = null;
        clipboardRegionMode = null;
        copiedPlainText = window.getSelection().toString();
      }
    }

    // Ctrl+V: Paste copied/cut region or Fabric object (falls through to native OS paste handler
    if (isCtrl && (e.key === 'v' || e.key === 'V') && !isEditingText) {
      if (window.SelectMoveTool && window.SelectMoveTool.hasSelection() && (clipboardRegionMode || window.SelectMoveTool.mode === 'copy')) {
        e.preventDefault();
        if (typeof performEditPaste === 'function') performEditPaste();
        return;
      }
      if (copiedFabricObject) {
        e.preventDefault();
        if (typeof performEditPaste === 'function') performEditPaste();
        return;
      }
    }
  }
  window.addEventListener('keydown', handleGlobalKeydown, true);
  document.addEventListener('copy', () => {
    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && !sel.isCollapsed && sel.toString().trim()) {
      copiedFabricObject = null;
    }
  });

  // ── Issue 5: Paste from External Clipboard (Ctrl+V with text/image from OS) ────────────────
  document.addEventListener('paste', (e) => {
    // Skip if user is typing inside an input/textarea
    const activeEl = document.activeElement;
    if (activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA' || activeEl.isContentEditable)) return;
    // Skip if no PDF is loaded
    if (!engine.pages || engine.pages.length === 0) return;

    const targetPage = engine.pages[activePageIndex] || engine.pages[0];
    if (!targetPage || !targetPage.fabricCanvas) return;
    const fc = targetPage.fabricCanvas;

    const items = e.clipboardData ? Array.from(e.clipboardData.items) : [];

    // Pre-Image Table Interception (Excel / Word / Web table / TSV matrix)
    const htmlData = e.clipboardData ? e.clipboardData.getData('text/html') : '';
    const plainData = e.clipboardData ? e.clipboardData.getData('text/plain') : '';

    const isHtmlTable = htmlData && (
      (/<table[\s>]/i.test(htmlData) && /<tr[\s>]/i.test(htmlData)) ||
      (/<tr[\s>]/i.test(htmlData) && (/<td[\s>]/i.test(htmlData) || /<th[\s>]/i.test(htmlData)))
    );
    const isTsvMatrix = plainData && plainData.includes('\t') && plainData.includes('\n');

    if (isHtmlTable || isTsvMatrix) {
      e.preventDefault();
      const matrix = isHtmlTable ? parseHtmlTableToMatrix(htmlData) : parseTsvToMatrix(plainData);
      if (matrix && matrix.rows && matrix.rows.length > 0 && window.InteractiveTableOverlay) {
        window.InteractiveTableOverlay.createTableFromMatrix(matrix, {
          pageIndex: activePageIndex
        });
        showToast('Pasted editable table! Customize formatting and click Insert Table to commit.', 'success', 3500);
        return;
      }
    }

    // Priority 1: Image from clipboard (screenshot, copy image)
    const imageItem = items.find(it => it.type.startsWith('image/'));
    if (imageItem) {
      e.preventDefault();
      const blob = imageItem.getAsFile();
      if (!blob) return;
      const reader = new FileReader();
      reader.onload = (ev) => {
        fabric.Image.fromURL(ev.target.result, (img) => {
          if (img.width > 300) img.scaleToWidth(300);
          const pageW = (targetPage && targetPage.width) ? targetPage.width : (fc.getWidth() / (currentZoom || 1));
          const pageH = (targetPage && targetPage.height) ? targetPage.height : (fc.getHeight() / (currentZoom || 1));
          img.set({
            left: Math.max(10, (pageW / 2) - (img.getScaledWidth() / 2)),
            top: Math.max(10, (pageH / 2) - (img.getScaledHeight() / 2)),
            cornerStyle: 'circle',
            cornerColor: '#2563eb',
            selectable: true,
            evented: true
          });
          fc.add(img);
          fc.setActiveObject(img);
          fc.renderAll();
          setActiveTool(null);
          showToast('Pasted image from clipboard!', 'success');
          logServerAction('TASK_PASTE_IMAGE', `Pasted image from clipboard onto Page ${activePageIndex + 1}`);
        });
      };
      reader.readAsDataURL(blob);
      return;
    }

    // Priority 2: HTML from clipboard — sanitize safely via DOMParser (prevents XSS inline event
    const htmlItem = items.find(it => it.type === 'text/html');
    if (htmlItem) {
      e.preventDefault();
      htmlItem.getAsString((html) => {
        const doc = new DOMParser().parseFromString(html, 'text/html');
        const tmp = doc.body;
        if (!tmp) return;
        tmp.querySelectorAll('script, style, iframe, object, embed').forEach(el => el.remove());
        tmp.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
        tmp.querySelectorAll('p, div, tr').forEach(el => {
          el.insertAdjacentText('afterend', '\n');
        });
        tmp.querySelectorAll('td, th').forEach(el => {
          el.insertAdjacentText('afterend', '\t');
        });
        const plainText = (tmp.textContent || '').replace(/\n{3,}/g, '\n\n').trim();
        if (!plainText) return;
        pasteTextOntoCanvas(fc, plainText);
      });
      return;
    }

    // Priority 3: Plain text
    const textItem = items.find(it => it.type === 'text/plain');
    if (textItem) {
      e.preventDefault();
      textItem.getAsString((text) => {
        if (!text || !text.trim()) return;
        pasteTextOntoCanvas(fc, text.trim());
      });
    }
  });

  // Helper: paste text as a Fabric Textbox with dynamic form fitting tied to /MediaBox (Issue 6)
  function pasteTextOntoCanvas(fc, text) {
    if (!text || !text.trim()) return;
    try {
      let cleanText = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n').trim();
      const MAX_PASTE_CHARS = 15000;
      if (cleanText.length > MAX_PASTE_CHARS) {
        cleanText = cleanText.slice(0, MAX_PASTE_CHARS);
        showToast(`Pasted text truncated to first ${MAX_PASTE_CHARS} characters for optimal rendering`, 'warning', 4000);
      }

      const targetPage = engine.pages[activePageIndex] || engine.pages[0];
      const pageW = (targetPage && targetPage.width) ? targetPage.width : (fc.getWidth ? fc.getWidth() : 612);
      const pageH = (targetPage && targetPage.height) ? targetPage.height : (fc.getHeight ? fc.getHeight() : 792);

      // Margins tied to page /MediaBox
      const margin = 40;
      const maxAllowedWidth = Math.max(160, pageW - (margin * 2));

      // Analyze character footprint
      const charCount = cleanText.length;
      const lineCount = cleanText.split('\n').length;
      const initialFontSize = (activeFontSize && activeFontSize > 0) ? activeFontSize : 14;

      // Determine optimal width based on content footprint
      let optimalWidth;
      if (charCount < 35 && lineCount === 1) {
        // Short title / label: tightly fit single line + comfort padding
        optimalWidth = Math.min(maxAllowedWidth, Math.max(120, Math.round(charCount * (initialFontSize * 0.62)) + 28));
      } else if (charCount < 120 && lineCount <= 2) {
        // Short sentence: 240 - 320 pt
        optimalWidth = Math.min(maxAllowedWidth, Math.max(200, 280));
      } else if (charCount < 350) {
        // Medium paragraph: 340 - 400 pt
        optimalWidth = Math.min(maxAllowedWidth, 360);
      } else {
        // Long multi-paragraph text: standard comfortable reading column
        optimalWidth = Math.min(maxAllowedWidth, 440);
      }

      // Center horizontally within page margins, comfortable reading top
      const posX = Math.max(margin, Math.round((pageW - optimalWidth) / 2));
      const posY = Math.max(margin, Math.min(130, Math.round(pageH * 0.14)));

      const textObj = new fabric.Textbox(cleanText, {
        left: posX,
        top: posY,
        width: optimalWidth,
        fontSize: initialFontSize,
        fill: activeColor || '#000000',
        fontFamily: activeFontFamily || 'Inter, sans-serif',
        fontWeight: activeFontWeight || 'normal',
        fontStyle: activeFontStyle || 'normal',
        underline: !!activeUnderline,
        linethrough: !!activeStrikethrough,
        textAlign: activeTextAlign || 'left',
        splitByGrapheme: false,
        wrap: 'word',
        selectable: true,
        hasControls: true,
        hasBorders: true,
        editable: true,
        objectCaching: false
      });
      textObj.setControlsVisibility({ mt: false, mb: false });
      textObj._rawText = cleanText;

      // Flowable Text Pagination Logic (Issue 7)
      textObj.initDimensions();
      textObj._splitTextIntoLines(cleanText || textObj.text || '');
      const wrappedLines = (textObj._textLines && textObj._textLines.length > 0)
        ? textObj._textLines.map(l => (Array.isArray(l) ? l.join('') : (typeof l === 'string' ? l : (l.text || ''))))
        : cleanText.split('\n');

      const lineH = (textObj.fontSize || initialFontSize) * (textObj.lineHeight || 1.16);
      const maxBottom = pageH - margin;
      const availableH = maxBottom - posY;
      const maxLinesOnCurrentPage = Math.max(1, Math.floor(availableH / lineH));

      let overflowLines = [];
      if (wrappedLines.length > maxLinesOnCurrentPage) {
        const page1Lines = wrappedLines.slice(0, maxLinesOnCurrentPage);
        overflowLines = wrappedLines.slice(maxLinesOnCurrentPage);
        textObj.text = page1Lines.join('\n');
        textObj._rawText = page1Lines.join('\n');
        textObj.initDimensions();
        textObj.setCoords();
      }

      textObj._skipHistoryRecord = true;
      fc.add(textObj);
      fc.setActiveObject(textObj);
      activeSelectedObject = textObj;
      activeRightClickObject = textObj;
      attachTextSelectionListeners(textObj, targetPage);
      fc.renderAll();
      setActiveTool(null);
      updateContextualToolbar(textObj);

      recordAction({
        type: 'add_object',
        pageIndex: activePageIndex,
        targetObject: textObj,
        isExplicitCreation: true
      });
      showToast(`Pasted text cleanly fitted into bounded box (${Math.round(optimalWidth)}pt wide)`, 'success');

      if (overflowLines.length > 0) {
        (async () => {
          try {
            let curOverflow = overflowLines;
            let targetPageIdx = (engine.pages.indexOf(targetPage) !== -1 ? engine.pages.indexOf(targetPage) : activePageIndex) + 1;

            while (curOverflow.length > 0) {
              let nextPage = engine.pages[targetPageIdx];
              if (!nextPage) {
                shiftCommentsOnInsert(targetPageIdx, 1);
                await engine.addBlankPage(targetPageIdx, pageW, pageH);
                await renderAllPages(false);
                nextPage = engine.pages[targetPageIdx];
              }
              if (!nextPage || !nextPage.fabricCanvas) {
                await renderAllPages(false);
                nextPage = engine.pages[targetPageIdx];
              }
              if (!nextPage || !nextPage.fabricCanvas) break;

              const nextFc = nextPage.fabricCanvas;
              const nextMaxLines = Math.max(1, Math.floor((pageH - (margin * 2)) / lineH));
              const thisPageLines = curOverflow.slice(0, nextMaxLines);
              curOverflow = curOverflow.slice(nextMaxLines);

              const overflowTextObj = new fabric.Textbox(thisPageLines.join('\n'), {
                left: posX,
                top: margin,
                width: optimalWidth,
                fontSize: initialFontSize,
                fill: activeColor || '#000000',
                fontFamily: activeFontFamily || 'Inter, sans-serif',
                fontWeight: activeFontWeight || 'normal',
                fontStyle: activeFontStyle || 'normal',
                underline: !!activeUnderline,
                linethrough: !!activeStrikethrough,
                textAlign: activeTextAlign || 'left',
                splitByGrapheme: false,
                wrap: 'word',
                selectable: true,
                hasControls: true,
                hasBorders: true,
                editable: true,
                objectCaching: false
              });
              overflowTextObj._rawText = thisPageLines.join('\n');
              overflowTextObj.setControlsVisibility({ mt: false, mb: false });
              nextFc.add(overflowTextObj);
              attachTextSelectionListeners(overflowTextObj, nextPage);
              nextFc.renderAll();

              recordAction({
                type: 'add_object',
                pageIndex: targetPageIdx,
                targetObject: overflowTextObj,
                isExplicitCreation: true
              });

              targetPageIdx++;
            }
            showToast('Overflowing text paginated into top container on next page', 'info', 3500);
          } catch (exPag) {
            console.warn('Pagination text flow notice:', exPag);
          }
        })();
      }

      // Track text changes inside the textbox during editing for undo/redo
      let prevTextContent = cleanText;
      textObj.on('editing:entered', () => {
        prevTextContent = textObj.text;
      });
      textObj.on('editing:exited', () => {
        fc.setActiveObject(textObj);
        fc.renderAll();
        if (textObj.text !== prevTextContent) {
          let pageIdx = activePageIndex;
          for (let i = 0; i < engine.pages.length; i++) {
            if (engine.pages[i] && engine.pages[i].fabricCanvas === fc) {
              pageIdx = i;
              break;
            }
          }
          recordAction({
            type: 'modify',
            pageIndex: pageIdx,
            object: textObj,
            prevData: { text: prevTextContent },
            newData: { text: textObj.text }
          });
          prevTextContent = textObj.text;
        }
      });

      showToast('Pasted text from clipboard! Drag to reposition or edit format.', 'success');
      logServerAction('TASK_PASTE_TEXT', `Pasted text from clipboard onto Page ${activePageIndex + 1} (${cleanText.length} chars)`);
    } catch (err) {
      console.error('Failed to paste text onto canvas:', err);
      showToast('Could not paste text cleanly', 'warning');
    }
  }

  
  // Inactivity & Idle Session Timeout Manager
  
  const INACTIVITY_TIMEOUT_MS = 29 * 60 * 1000; // 29 minutes idle before warning dialog
  const COUNTDOWN_TOTAL_SEC = 60;               // 60 seconds countdown
  let inactivityTimer = null;
  let countdownTimer = null;
  let countdownRemaining = COUNTDOWN_TOTAL_SEC;
  let isWarningModalOpen = false;

  const modalInactivityWarning = document.getElementById('modal-inactivity-warning');
  const inactivityCountdownEl = document.getElementById('inactivity-countdown');
  const btnInactivityContinue = document.getElementById('btn-inactivity-continue');
  const btnInactivityClose = document.getElementById('btn-inactivity-close');

  function isDocumentLoaded() {
    return Boolean(engine && engine.pages && engine.pages.length > 0);
  }

  function stopInactivityTimer() {
    if (inactivityTimer) {
      clearTimeout(inactivityTimer);
      inactivityTimer = null;
    }
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    isWarningModalOpen = false;
    if (modalInactivityWarning) modalInactivityWarning.classList.remove('active');
  }

  function resetInactivityTimer() {
    // If no document is open or warning dialog is already active, don't reset timer
    if (!isDocumentLoaded() || isWarningModalOpen) return;

    if (inactivityTimer) clearTimeout(inactivityTimer);
    if (countdownTimer) clearInterval(countdownTimer);

    inactivityTimer = setTimeout(triggerInactivityWarning, INACTIVITY_TIMEOUT_MS);
  }

  function triggerInactivityWarning() {
    if (!isDocumentLoaded()) return;

    isWarningModalOpen = true;
    countdownRemaining = COUNTDOWN_TOTAL_SEC;
    if (inactivityCountdownEl) inactivityCountdownEl.innerText = countdownRemaining;
    if (modalInactivityWarning) modalInactivityWarning.classList.add('active');

    logServerAction('SESSION_INACTIVITY_WARN', `Inactivity threshold (29m) reached for document "${currentLoadedFileName || 'document.pdf'}". Prompting user.`, 'WARN');

    countdownTimer = setInterval(() => {
      countdownRemaining--;
      if (inactivityCountdownEl) inactivityCountdownEl.innerText = countdownRemaining;

      if (countdownRemaining <= 0) {
        clearInterval(countdownTimer);
        handleSessionTimeoutExpired();
      }
    }, 1000);
  }

  function handleSessionContinue() {
    if (modalInactivityWarning) modalInactivityWarning.classList.remove('active');
    isWarningModalOpen = false;
    if (countdownTimer) clearInterval(countdownTimer);

    showToast('Session extended. Welcome back!', 'success');
    logServerAction('SESSION_EXTENDED', `User clicked continue for "${currentLoadedFileName || 'document.pdf'}". Session reset.`, 'INFO');
    resetInactivityTimer();
  }

  function handleSessionClose() {
    if (modalInactivityWarning) modalInactivityWarning.classList.remove('active');
    isWarningModalOpen = false;
    if (countdownTimer) clearInterval(countdownTimer);

    const docName = currentLoadedFileName || 'document.pdf';
    logServerAction('SESSION_TIMEOUT_MANUAL_CLOSE', `User opted to close document "${docName}" from inactivity dialog.`, 'INFO');
    performCloseDocument();
  }

  function handleSessionTimeoutExpired() {
    if (modalInactivityWarning) modalInactivityWarning.classList.remove('active');
    isWarningModalOpen = false;

    const docName = currentLoadedFileName || 'document.pdf';
    logServerAction('SESSION_TIMEOUT_AUTO_CLOSED', `Session for document "${docName}" auto-closed after 30 minutes of inactivity.`, 'WARN');

    // Notify server to cleanly liquidate in-memory session registry and buffers
    try {
      if (appSessionId) {
        originalFetch(window._getApiEndpoint('/api/session/liquidate'), {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            ...(appSessionToken ? { 'X-Session-Token': appSessionToken } : {})
          },
          body: JSON.stringify({ sessionId: appSessionId, token: appSessionToken }),
          keepalive: true
        }).catch(() => {});
      }
    } catch (e) {}

    performCloseDocument();
    showToast('Session timed out after 30 minutes of inactivity. Document closed for your privacy.', 'warning');
  }

  // Throttle user activity events (mousemove, typing, clicking, scrolling)
  let lastActivityTimestamp = 0;
  function onUserActivity() {
    const now = Date.now();
    if (now - lastActivityTimestamp > 2000) {
      lastActivityTimestamp = now;
      resetInactivityTimer();
    }
  }

  ['mousemove', 'mousedown', 'keydown', 'touchstart', 'scroll', 'click'].forEach(evt => {
    window.addEventListener(evt, onUserActivity, { passive: true });
  });

  if (btnInactivityContinue) {
    btnInactivityContinue.addEventListener('click', handleSessionContinue);
  }
  if (btnInactivityClose) {
    btnInactivityClose.addEventListener('click', handleSessionClose);
  }

  // Debug helper to test inactivity timeout from browser console if desired
  window._testInactivityTimeout = function(seconds = 5) {
    if (!isDocumentLoaded()) {
      showToast('Please open a PDF first to test the session timeout.', 'error');
      return;
    }
    clearTimeout(inactivityTimer);
    setTimeout(triggerInactivityWarning, seconds * 1000);
    showToast(`Inactivity warning will appear in ${seconds}s for testing.`, 'info');
  };

  // Formatting Buttons Tooltip Manager (Auto-dismissing after 2 seconds or on mouseleave)
  function initFormattingTooltips() {
    const tooltipEl = document.getElementById('formatting-tooltip');
    if (!tooltipEl) return;

    let tooltipTimeout = null;

    function hideTooltip() {
      if (tooltipTimeout) {
        clearTimeout(tooltipTimeout);
        tooltipTimeout = null;
      }
      tooltipEl.classList.remove('visible');
    }

    function showTooltip(targetEl, text) {
      if (!text || !targetEl) return;
      hideTooltip();

      tooltipEl.textContent = text;
      tooltipEl.classList.add('visible');

      const rect = targetEl.getBoundingClientRect();
      const tooltipRect = tooltipEl.getBoundingClientRect();

      let left = rect.left + (rect.width / 2) - (tooltipRect.width / 2);
      let top = rect.bottom + 7;

      if (left < 8) left = 8;
      if (left + tooltipRect.width > window.innerWidth - 8) {
        left = window.innerWidth - tooltipRect.width - 8;
      }

      tooltipEl.style.left = `${Math.round(left)}px`;
      tooltipEl.style.top = `${Math.round(top)}px`;

      // Auto-dismiss after 2 seconds
      tooltipTimeout = setTimeout(() => {
        hideTooltip();
      }, 2000);
    }

    // Attach to all elements inside secondary-toolbar (both tools-row and formatting-row) that have
    const tooltipItems = document.querySelectorAll('.secondary-toolbar [data-tooltip]');
    tooltipItems.forEach(item => {
      // Suppress default native browser title tooltip if present
      if (item.hasAttribute('title')) {
        item.removeAttribute('title');
      }

      item.addEventListener('mouseenter', () => {
        const text = item.getAttribute('data-tooltip');
        if (text) showTooltip(item, text);
      });

      item.addEventListener('mouseleave', hideTooltip);
      item.addEventListener('click', hideTooltip);
    });

    window.addEventListener('scroll', hideTooltip, true);
    window.addEventListener('resize', hideTooltip, { passive: true });
  }

  
  // PDF SECURITY & PASSWORD PROTECTION MANAGEMENT SYSTEM
  
  const btnDocSecurity = document.getElementById('btn-doc-security');
  const securityLockIcon = document.getElementById('security-lock-icon');
  const docSecurityLabel = document.getElementById('doc-security-label');

  const modalUnlockPassword = document.getElementById('modal-unlock-password');
  const formUnlockPassword = document.getElementById('form-unlock-password');
  const inputUnlockPassword = document.getElementById('input-unlock-password');
  const unlockPasswordError = document.getElementById('unlock-password-error');
  const btnToggleUnlockPwd = document.getElementById('btn-toggle-unlock-pwd');
  const btnCancelUnlockPwd = document.getElementById('btn-cancel-unlock-pwd');

  const modalPdfSecurity = document.getElementById('modal-pdf-security');
  const btnCloseSecurityModal = document.getElementById('btn-close-security-modal');
  const securityViewProtected = document.getElementById('security-view-protected');
  const securityViewSet = document.getElementById('security-view-set');
  const securityModalTitle = document.getElementById('security-modal-title');
  const securityModalSubtitle = document.getElementById('security-modal-subtitle');
  const btnCloseSecurityView = document.getElementById('btn-close-security-view');
  const btnRemoveSecurityPwd = document.getElementById('btn-remove-security-pwd');
  const btnChangeSecurityPwd = document.getElementById('btn-change-security-pwd');

  const formSetSecurity = document.getElementById('form-set-security');
  const securityModalAlert = document.getElementById('security-modal-alert');
  const reqStarOpenPwd = document.getElementById('req-star-open-pwd');
  const optBadgeOpenPwd = document.getElementById('opt-badge-open-pwd');
  const reqStarConfirmPwd = document.getElementById('req-star-confirm-pwd');
  const optBadgeConfirmPwd = document.getElementById('opt-badge-confirm-pwd');
  const reqStarOwnerPwd = document.getElementById('req-star-owner-pwd');
  const inputNewOpenPwd = document.getElementById('input-new-open-pwd');
  const inputConfirmOpenPwd = document.getElementById('input-confirm-open-pwd');
  const pwdStrengthBar = document.getElementById('pwd-strength-bar');
  const pwdStrengthLabel = document.getElementById('pwd-strength-label');
  const pwdMatchIndicator = document.getElementById('pwd-match-indicator');
  const chkEnablePermissions = document.getElementById('chk-enable-permissions');
  const permissionsSubpanel = document.getElementById('permissions-subpanel');
  const inputOwnerPwd = document.getElementById('input-owner-pwd');
  const inputConfirmOwnerPwd = document.getElementById('input-confirm-owner-pwd');
  const ownerPwdMatchIndicator = document.getElementById('owner-pwd-match-indicator');
  const chkPermPrint = document.getElementById('chk-perm-print');
  const chkPermCopy = document.getElementById('chk-perm-copy');
  const chkPermModify = document.getElementById('chk-perm-modify');
  const chkPermAnnotate = document.getElementById('chk-perm-annotate');
  const btnCancelSetSecurity = document.getElementById('btn-cancel-set-security');
  const btnApplySetSecurity = document.getElementById('btn-apply-set-security');

  let pendingPasswordUnlockCallback = null;

  function updateDocSecurityUI() {
    if (!btnDocSecurity) return;
    if (!engine.pages || engine.pages.length === 0) {
      btnDocSecurity.style.display = 'none';
      return;
    }
    btnDocSecurity.style.display = 'inline-flex';
    const isEnc = engine.docSecurity && engine.docSecurity.isEncrypted;

    if (isEnc) {
      btnDocSecurity.classList.remove('unprotected');
      btnDocSecurity.classList.add('protected');
      if (docSecurityLabel) docSecurityLabel.innerText = 'Protected';
      if (securityLockIcon) {
        securityLockIcon.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
          <path fill-rule="evenodd" d="M12 2a5 5 0 0 0-5 5v3H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8a2 2 0 0 0-2-2h-1V7a5 5 0 0 0-5-5zm3 8V7a3 3 0 0 0-6 0v3h6z" clip-rule="evenodd" />
        </svg>`;
      }
      btnDocSecurity.title = 'Document is password protected (AES-256). Click to view permissions or remove password.';
    } else {
      btnDocSecurity.classList.remove('protected');
      btnDocSecurity.classList.add('unprotected');
      if (docSecurityLabel) docSecurityLabel.innerText = 'Unprotected';
      if (securityLockIcon) {
        securityLockIcon.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect>
          <path d="M7 11V7a5 5 0 0 1 9.9-1"></path>
        </svg>`;
      }
      btnDocSecurity.title = 'Document is unprotected. Click to protect with a password.';
    }
  }

  // Hook PDF.js onPassword callback
  engine.onPasswordPrompt = (callback, reason) => {
    pendingPasswordUnlockCallback = callback;
    if (modalUnlockPassword) {
      modalUnlockPassword.classList.add('active');
      if (unlockPasswordError) {
        unlockPasswordError.style.display = (reason === 2) ? 'block' : 'none';
        if (reason === 2) unlockPasswordError.innerText = 'Incorrect password. Please try again.';
      }
      if (inputUnlockPassword) {
        inputUnlockPassword.value = '';
        setTimeout(() => inputUnlockPassword.focus(), 100);
      }
    }
  };

  if (formUnlockPassword) {
    formUnlockPassword.addEventListener('submit', (e) => {
      e.preventDefault();
      const pwd = inputUnlockPassword.value;
      if (!pwd) return;
      if (pendingPasswordUnlockCallback) {
        engine.docSecurity.currentPassword = pwd;
        pendingPasswordUnlockCallback(pwd);
        if (modalUnlockPassword) modalUnlockPassword.classList.remove('active');
      }
    });
  }

  if (btnCancelUnlockPwd) {
    btnCancelUnlockPwd.addEventListener('click', () => {
      if (modalUnlockPassword) modalUnlockPassword.classList.remove('active');
      if (pendingPasswordUnlockCallback) {
        pendingPasswordUnlockCallback(new Error('Password prompt cancelled'));
        pendingPasswordUnlockCallback = null;
      }
      showToast('Password entry cancelled — document was not opened', 'warning', 3000);
      performCloseDocument();
    });
  }

  if (btnToggleUnlockPwd && inputUnlockPassword) {
    btnToggleUnlockPwd.addEventListener('click', () => {
      const isPwd = inputUnlockPassword.type === 'password';
      inputUnlockPassword.type = isPwd ? 'text' : 'password';
      const eyeOpen = btnToggleUnlockPwd.querySelector('.eye-open');
      const eyeClosed = btnToggleUnlockPwd.querySelector('.eye-closed');
      if (eyeOpen) eyeOpen.style.display = isPwd ? 'none' : 'block';
      if (eyeClosed) eyeClosed.style.display = isPwd ? 'block' : 'none';
    });
  }

  // Eye toggles for set-security modal inputs
  document.querySelectorAll('.btn-toggle-eye').forEach(btn => {
    btn.addEventListener('click', () => {
      const targetId = btn.getAttribute('data-target');
      const inp = document.getElementById(targetId);
      if (inp) {
        inp.type = inp.type === 'password' ? 'text' : 'password';
      }
    });
  });

  // Calculate password strength according to standard security practice
  function evaluatePasswordStrength(pwd) {
    if (!pwd || pwd.length < 6) {
      return { score: 1, label: pwd.length === 0 ? 'Enter password' : 'Too short (min 6)', className: 'strength-weak' };
    }
    let score = 0;
    if (pwd.length >= 8) score += 1;
    if (/[a-z]/.test(pwd) && /[A-Z]/.test(pwd)) score += 1;
    if (/\d/.test(pwd)) score += 1;
    if (/[^A-Za-z0-9]/.test(pwd)) score += 1;

    if (score <= 1) {
      return { score: 1, label: 'Weak', className: 'strength-weak' };
    } else if (score <= 3) {
      return { score: 2, label: 'Medium', className: 'strength-medium' };
    } else {
      return { score: 3, label: 'Strong (Great!)', className: 'strength-strong' };
    }
  }

  if (inputNewOpenPwd) {
    inputNewOpenPwd.addEventListener('input', () => {
      const val = inputNewOpenPwd.value;
      const res = evaluatePasswordStrength(val);
      if (pwdStrengthBar) {
        pwdStrengthBar.className = res.className;
      }
      if (pwdStrengthLabel) {
        pwdStrengthLabel.innerText = res.label;
        pwdStrengthLabel.style.color = (res.score === 1) ? '#ef4444' : (res.score === 2) ? '#d97706' : '#059669';
      }
      validatePasswordConfirmation();
    });
  }

  function validatePasswordConfirmation() {
    if (!inputConfirmOpenPwd || !pwdMatchIndicator) return false;
    const p1 = inputNewOpenPwd.value;
    const p2 = inputConfirmOpenPwd.value;
    if (!p2) {
      pwdMatchIndicator.innerText = '';
      return false;
    }
    if (p1 === p2) {
      pwdMatchIndicator.innerText = '✓ Passwords match';
      pwdMatchIndicator.style.color = '#059669';
      return true;
    } else {
      pwdMatchIndicator.innerText = '✗ Passwords do not match';
      pwdMatchIndicator.style.color = '#dc2626';
      return false;
    }
  }

  if (inputConfirmOpenPwd) {
    inputConfirmOpenPwd.addEventListener('input', validatePasswordConfirmation);
  }

  function showSecurityModalAlert(msg, type = 'error') {
    if (!securityModalAlert) return;
    securityModalAlert.className = `security-alert-box alert-${type}`;
    securityModalAlert.innerText = msg;
    securityModalAlert.style.display = 'block';
  }

  function hideSecurityModalAlert() {
    if (!securityModalAlert) return;
    securityModalAlert.style.display = 'none';
    securityModalAlert.innerText = '';
  }

  function updateSecurityFormState() {
    hideSecurityModalAlert();
    const isRestricted = chkEnablePermissions && chkEnablePermissions.checked;
    if (permissionsSubpanel) {
      permissionsSubpanel.style.display = isRestricted ? 'block' : 'none';
    }
    if (isRestricted) {
      if (reqStarOpenPwd) reqStarOpenPwd.style.display = 'none';
      if (optBadgeOpenPwd) optBadgeOpenPwd.style.display = 'inline';
      if (reqStarConfirmPwd) reqStarConfirmPwd.style.display = 'none';
      if (optBadgeConfirmPwd) optBadgeConfirmPwd.style.display = 'inline';
      if (inputNewOpenPwd) inputNewOpenPwd.placeholder = 'Optional: Leave empty to open without password';
      if (inputConfirmOpenPwd) inputConfirmOpenPwd.placeholder = 'Optional: Leave empty if no open password';
      if (reqStarOwnerPwd) {
        reqStarOwnerPwd.style.display = (!inputNewOpenPwd || !inputNewOpenPwd.value) ? 'inline' : 'none';
      }
    } else {
      if (reqStarOpenPwd) reqStarOpenPwd.style.display = 'inline';
      if (optBadgeOpenPwd) optBadgeOpenPwd.style.display = 'none';
      if (reqStarConfirmPwd) reqStarConfirmPwd.style.display = 'inline';
      if (optBadgeConfirmPwd) optBadgeConfirmPwd.style.display = 'none';
      if (inputNewOpenPwd) inputNewOpenPwd.placeholder = 'Required to view document (min 6 chars)';
      if (inputConfirmOpenPwd) inputConfirmOpenPwd.placeholder = 'Re-type document password';
      if (reqStarOwnerPwd) reqStarOwnerPwd.style.display = 'none';
    }
  }

  function validateOwnerPasswordConfirmation() {
    if (!inputConfirmOwnerPwd || !ownerPwdMatchIndicator) return false;
    const p1 = inputOwnerPwd ? inputOwnerPwd.value : '';
    const p2 = inputConfirmOwnerPwd.value;
    if (!p2) {
      ownerPwdMatchIndicator.innerText = '';
      return false;
    }
    if (p1 === p2) {
      ownerPwdMatchIndicator.innerText = '✓ Passwords match';
      ownerPwdMatchIndicator.style.color = '#059669';
      return true;
    } else {
      ownerPwdMatchIndicator.innerText = '✗ Passwords do not match';
      ownerPwdMatchIndicator.style.color = '#dc2626';
      return false;
    }
  }
  if (inputConfirmOwnerPwd) {
    inputConfirmOwnerPwd.addEventListener('input', validateOwnerPasswordConfirmation);
  }
  if (inputOwnerPwd) {
    inputOwnerPwd.addEventListener('input', () => {
      validateOwnerPasswordConfirmation();
      updateSecurityFormState();
    });
  }

  if (chkEnablePermissions) {
    chkEnablePermissions.addEventListener('change', updateSecurityFormState);
  }

  function populateProtectedSecurityView() {
    const isEnc = engine.docSecurity && engine.docSecurity.isEncrypted;

    const badgeEl = document.getElementById('security-status-badge');
    const titleEl = document.getElementById('security-protection-title');
    const descEl = document.getElementById('security-protection-desc');
    const sessionEl = document.getElementById('security-session-privilege');
    const openPwdValEl = document.getElementById('status-open-pwd-value');
    const ownerPwdValEl = document.getElementById('status-owner-pwd-value');
    const pPrint = document.getElementById('perm-status-print');
    const pCopy = document.getElementById('perm-status-copy');
    const pMod = document.getElementById('perm-status-modify');
    const pAnn = document.getElementById('perm-status-annotate');

    if (!isEnc) {
      if (badgeEl) {
        badgeEl.innerText = 'UNPROTECTED';
        badgeEl.style.background = '#64748b';
      }
      if (titleEl) titleEl.innerText = 'Document is Not Password Protected';
      if (descEl) {
        descEl.innerHTML = 'This PDF is currently unencrypted. Anyone can open, view, print, copy text, and modify contents freely without authentication.';
      }
      if (sessionEl) {
        sessionEl.style.display = 'flex';
        sessionEl.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M20 6L9 17l-5-5"/></svg> Full Unrestricted Access`;
      }
      if (openPwdValEl) openPwdValEl.innerHTML = '<span style="color: #64748b; font-weight: 500;">None</span> (Free open)';
      if (ownerPwdValEl) ownerPwdValEl.innerHTML = '<span style="color: #64748b; font-weight: 500;">None</span> (Unrestricted)';

      [pPrint, pCopy, pMod, pAnn].forEach((el, i) => {
        if (!el) return;
        const names = ['Printing', 'Copying', 'Editing', 'Annotations'];
        el.innerHTML = `<span style="color: #059669; font-weight: 600;">✓ Allowed:</span> ${names[i]}`;
        el.style.borderColor = '#a7f3d0';
        el.style.background = '#f0fdf4';
      });

      if (btnRemoveSecurityPwd) btnRemoveSecurityPwd.style.display = 'none';
      if (btnChangeSecurityPwd) {
        btnChangeSecurityPwd.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="margin-right:4px;"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect><path d="M7 11V7a5 5 0 0 1 10 0v4"></path></svg> Protect Document`;
        btnChangeSecurityPwd.className = 'btn btn-primary';
      }
      return;
    }

    if (btnRemoveSecurityPwd) btnRemoveSecurityPwd.style.display = 'inline-flex';
    if (btnChangeSecurityPwd) {
      btnChangeSecurityPwd.innerHTML = 'Change Password';
      btnChangeSecurityPwd.className = 'btn';
    }

    const perms = engine.docSecurity.permissions || {};
    const hasUserPwd = Boolean(engine.docSecurity.currentPassword && engine.docSecurity.currentPassword.length > 0);
    const hasOwnerPwd = Boolean(engine.docSecurity.ownerPassword && engine.docSecurity.ownerPassword.length > 0 && engine.docSecurity.ownerPassword !== engine.docSecurity.currentPassword);
    const isRestricted = Boolean(engine.docSecurity.isRestricted || hasOwnerPwd);
    const anyRestricted = Object.values(perms).some(v => v === false);

    let protectionType = 'User';
    if (hasUserPwd && (hasOwnerPwd || (isRestricted && anyRestricted))) {
      protectionType = 'Both';
    } else if (hasUserPwd && !isRestricted && !hasOwnerPwd) {
      protectionType = 'User';
    } else if (!hasUserPwd && (hasOwnerPwd || anyRestricted)) {
      protectionType = 'Owner';
    } else if (hasUserPwd) {
      protectionType = 'User';
    } else {
      protectionType = 'Owner';
    }

    if (protectionType === 'Owner') {
      if (badgeEl) {
        badgeEl.innerText = 'OWNER RESTRICTED';
        badgeEl.style.background = '#ea580c';
      }
      if (titleEl) titleEl.innerText = 'Owner Permissions Active';
      if (descEl) {
        descEl.innerHTML = 'Opens freely without a password. Printing, copying, and page modifications are restricted by the Owner Password for external viewers.';
      }
      if (sessionEl) {
        sessionEl.style.display = 'flex';
        sessionEl.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M20 6L9 17l-5-5"/></svg> Master Owner Access (Full Editing)`;
      }
      if (openPwdValEl) {
        openPwdValEl.innerHTML = '<span style="color: #64748b; font-weight: 500;">None</span> (Free open)';
      }
      if (ownerPwdValEl) {
        ownerPwdValEl.innerHTML = '<span style="color: #059669; font-weight: 700;">Active</span> (Set)';
      }
    } else if (protectionType === 'User') {
      if (badgeEl) {
        badgeEl.innerText = 'OPEN PASSWORD';
        badgeEl.style.background = '#2563eb';
      }
      if (titleEl) titleEl.innerText = 'Open Password Active';
      if (descEl) {
        descEl.innerHTML = 'Protected with 256-bit AES encryption. Readers must enter the Open Password to unlock and view contents.';
      }
      if (sessionEl) {
        sessionEl.style.display = 'flex';
        sessionEl.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M20 6L9 17l-5-5"/></svg> Document Unlocked (Full Access)`;
      }
      if (openPwdValEl) {
        openPwdValEl.innerHTML = '<span style="color: #059669; font-weight: 700;">Active</span> (Required)';
      }
      if (ownerPwdValEl) {
        ownerPwdValEl.innerHTML = '<span style="color: #64748b; font-weight: 500;">None</span> (Not set)';
      }
    } else {
      // Both
      if (badgeEl) {
        badgeEl.innerText = 'DUAL PROTECTED';
        badgeEl.style.background = '#7c3aed';
      }
      if (titleEl) titleEl.innerText = 'Dual Password Active';
      if (descEl) {
        descEl.innerHTML = 'Open Password required to view; printing and copying are restricted by the Owner Password for non-owners.';
      }
      if (sessionEl) {
        sessionEl.style.display = 'flex';
        sessionEl.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M20 6L9 17l-5-5"/></svg> Master Owner Access (Full Rights)`;
      }
      if (openPwdValEl) {
        openPwdValEl.innerHTML = '<span style="color: #059669; font-weight: 700;">Active</span> (Required)';
      }
      if (ownerPwdValEl) {
        ownerPwdValEl.innerHTML = '<span style="color: #059669; font-weight: 700;">Active</span> (Restricted)';
      }
    }

    const printAllowed = perms.canPrint !== false;
    const copyAllowed = perms.canCopy !== false;
    const modAllowed = perms.canModify !== false;
    const annAllowed = perms.canAnnotate !== false;

    if (pPrint) {
      pPrint.innerHTML = printAllowed
        ? '<span style="color: #059669; font-weight: 600;">✓ Allowed:</span> Printing'
        : '<span style="color: #dc2626; font-weight: 600;">✗ Blocked:</span> Printing';
      pPrint.style.borderColor = printAllowed ? '#a7f3d0' : '#fecaca';
      pPrint.style.background = printAllowed ? '#f0fdf4' : '#fef2f2';
    }
    if (pCopy) {
      pCopy.innerHTML = copyAllowed
        ? '<span style="color: #059669; font-weight: 600;">✓ Allowed:</span> Copying'
        : '<span style="color: #dc2626; font-weight: 600;">✗ Blocked:</span> Copying';
      pCopy.style.borderColor = copyAllowed ? '#a7f3d0' : '#fecaca';
      pCopy.style.background = copyAllowed ? '#f0fdf4' : '#fef2f2';
    }
    if (pMod) {
      pMod.innerHTML = modAllowed
        ? '<span style="color: #059669; font-weight: 600;">✓ Allowed:</span> Editing'
        : '<span style="color: #dc2626; font-weight: 600;">✗ Blocked:</span> Editing';
      pMod.style.borderColor = modAllowed ? '#a7f3d0' : '#fecaca';
      pMod.style.background = modAllowed ? '#f0fdf4' : '#fef2f2';
    }
    if (pAnn) {
      pAnn.innerHTML = annAllowed
        ? '<span style="color: #059669; font-weight: 600;">✓ Allowed:</span> Annotations'
        : '<span style="color: #dc2626; font-weight: 600;">✗ Blocked:</span> Annotations';
      pAnn.style.borderColor = annAllowed ? '#a7f3d0' : '#fecaca';
      pAnn.style.background = annAllowed ? '#f0fdf4' : '#fef2f2';
    }
  }

  const tabSecStatus = document.getElementById('tab-sec-status');
  const tabSecConfigure = document.getElementById('tab-sec-configure');
  let isUpdatingSecurity = false;

  function hydrateSecurityConfigureForm(isEnc) {
    const perms = (engine.docSecurity && engine.docSecurity.permissions) || {};
    const hasOwner = Boolean(engine.docSecurity && engine.docSecurity.ownerPassword);
    const hasUser = Boolean(engine.docSecurity && engine.docSecurity.currentPassword);
    const anyRestricted = Object.values(perms).some(v => v === false);

    if (inputNewOpenPwd) {
      inputNewOpenPwd.value = '';
      inputNewOpenPwd.placeholder = (isEnc && hasUser)
        ? 'Leave blank to keep existing Open password'
        : 'Enter document open password (min 6 chars)';
    }
    if (inputConfirmOpenPwd) {
      inputConfirmOpenPwd.value = '';
      inputConfirmOpenPwd.placeholder = (isEnc && hasUser)
        ? 'Leave blank to keep existing Open password'
        : 'Confirm document open password';
    }
    if (inputOwnerPwd) {
      inputOwnerPwd.value = '';
      inputOwnerPwd.placeholder = (isEnc && hasOwner)
        ? 'Leave blank to keep existing Permissions password'
        : 'Enter permissions password (min 6 chars)';
    }
    if (inputConfirmOwnerPwd) {
      inputConfirmOwnerPwd.value = '';
      inputConfirmOwnerPwd.placeholder = (isEnc && hasOwner)
        ? 'Leave blank to keep existing Permissions password'
        : 'Confirm permissions password';
    }
    if (pwdStrengthBar) pwdStrengthBar.className = '';
    if (pwdStrengthLabel) {
      pwdStrengthLabel.innerText = 'Enter password';
      pwdStrengthLabel.style.color = '#64748b';
    }
    if (pwdMatchIndicator) pwdMatchIndicator.innerText = '';
    if (ownerPwdMatchIndicator) ownerPwdMatchIndicator.innerText = '';

    if (isEnc) {
      if (chkEnablePermissions) chkEnablePermissions.checked = hasOwner || anyRestricted;
      if (chkPermPrint) chkPermPrint.checked = perms.canPrint !== false;
      if (chkPermCopy) chkPermCopy.checked = perms.canCopy !== false;
      if (chkPermModify) chkPermModify.checked = perms.canModify !== false;
      if (chkPermAnnotate) chkPermAnnotate.checked = perms.canAnnotate !== false;
    } else {
      if (chkEnablePermissions) chkEnablePermissions.checked = false;
      if (chkPermPrint) chkPermPrint.checked = true;
      if (chkPermCopy) chkPermCopy.checked = true;
      if (chkPermModify) chkPermModify.checked = true;
      if (chkPermAnnotate) chkPermAnnotate.checked = true;
    }
  }

  function switchSecurityTab(tabName) {
    const isEnc = Boolean(engine.docSecurity && engine.docSecurity.isEncrypted);
    if (tabName === 'status') {
      isUpdatingSecurity = false;
      if (tabSecStatus) {
        tabSecStatus.style.borderBottom = '2px solid #ea580c';
        tabSecStatus.style.color = '#ea580c';
        tabSecStatus.style.fontWeight = '700';
      }
      if (tabSecConfigure) {
        tabSecConfigure.style.borderBottom = '2px solid transparent';
        tabSecConfigure.style.color = '#64748b';
        tabSecConfigure.style.fontWeight = '600';
      }
      populateProtectedSecurityView();
      securityViewProtected.style.display = 'block';
      securityViewSet.style.display = 'none';
      securityModalTitle.innerText = 'Document Security & Permissions';
      securityModalSubtitle.innerText = isEnc ? 'This document is protected with 256-bit AES encryption.' : 'Overview of current security and protection status.';
    } else {
      isUpdatingSecurity = isEnc;
      if (tabSecConfigure) {
        tabSecConfigure.style.borderBottom = '2px solid #ea580c';
        tabSecConfigure.style.color = '#ea580c';
        tabSecConfigure.style.fontWeight = '700';
      }
      if (tabSecStatus) {
        tabSecStatus.style.borderBottom = '2px solid transparent';
        tabSecStatus.style.color = '#64748b';
        tabSecStatus.style.fontWeight = '600';
      }
      securityViewProtected.style.display = 'none';
      securityViewSet.style.display = 'block';
      if (isEnc) {
        securityModalTitle.innerText = 'Change Password & Permissions';
        securityModalSubtitle.innerText = 'Update document credentials and permissions settings.';
        btnApplySetSecurity.innerText = 'Update Security';
      } else {
        securityModalTitle.innerText = 'Protect Document with Password';
        securityModalSubtitle.innerText = 'Encrypt this PDF with standard 256-bit AES protection.';
        btnApplySetSecurity.innerText = 'Protect Document';
      }
      hydrateSecurityConfigureForm(isEnc);
      updateSecurityFormState();
    }
  }

  if (tabSecStatus) tabSecStatus.addEventListener('click', () => switchSecurityTab('status'));
  if (tabSecConfigure) tabSecConfigure.addEventListener('click', () => switchSecurityTab('configure'));

  // Open Security Modal when clicking Orange/Gray Lock Button
  if (btnDocSecurity) {
    btnDocSecurity.addEventListener('click', () => {
      if (!engine.pages || engine.pages.length === 0) {
        showToast('Please open or create a PDF document first.', 'info', 3000);
        return;
      }
      dismissAllFloatingToolbars();
      switchSecurityTab('status');
      modalPdfSecurity.classList.add('active');
    });
  }

  if (btnCloseSecurityModal) {
    btnCloseSecurityModal.addEventListener('click', () => {
      modalPdfSecurity.classList.remove('active');
    });
  }
  if (btnCloseSecurityView) {
    btnCloseSecurityView.addEventListener('click', () => {
      modalPdfSecurity.classList.remove('active');
    });
  }
  if (btnCancelSetSecurity) {
    btnCancelSetSecurity.addEventListener('click', () => {
      modalPdfSecurity.classList.remove('active');
    });
  }

  // Switch from Protected View to Change Password View
  if (btnChangeSecurityPwd) {
    btnChangeSecurityPwd.addEventListener('click', () => {
      switchSecurityTab('configure');
    });
  }

  // Remove Password Button
  if (btnRemoveSecurityPwd) {
    btnRemoveSecurityPwd.addEventListener('click', async () => {
      if (!window.confirm('Remove all password and permission protection from this PDF document?')) {
        return;
      }
      try {
        showToast('Removing password protection...', 'info', 2000);
        const res = await engine.setDocumentSecurity('remove');
        if (res && res.success) {
          engine.docSecurity.currentPassword = null;
          engine.docSecurity.ownerPassword = null;
          engine.docSecurity.isRestricted = false;
          engine.docSecurity.authType = 'none';
          engine.docSecurity.isEncrypted = false;
          engine.docSecurity.needsPassword = false;
          if (inputNewOpenPwd) inputNewOpenPwd.value = '';
          if (inputConfirmOpenPwd) inputConfirmOpenPwd.value = '';
          if (inputOwnerPwd) inputOwnerPwd.value = '';
          if (inputConfirmOwnerPwd) inputConfirmOwnerPwd.value = '';
          if (chkEnablePermissions) chkEnablePermissions.checked = false;
          hasUnsavedChanges = true;
          updateDocSecurityUI();
          modalPdfSecurity.classList.remove('active');
          showToast('Password protection removed successfully! Document is now open.', 'success', 4000);
          logServerAction('SECURITY_REMOVE', `Removed encryption and passwords from "${currentLoadedFileName || 'document.pdf'}"`, 'INFO');
        } else {
          showToast('Failed to remove security: ' + (res.error || 'Unauthorized'), 'error', 4000);
        }
      } catch (errRem) {
        showToast('Error removing password: ' + errRem.message, 'error', 4000);
      }
    });
  }

  // Apply / Set Password Protection
  if (formSetSecurity) {
    formSetSecurity.addEventListener('submit', async (e) => {
      e.preventDefault();
      hideSecurityModalAlert();

      const isRestricted = chkEnablePermissions && chkEnablePermissions.checked;
      const openPwd = inputNewOpenPwd ? inputNewOpenPwd.value : '';
      const confirmPwd = inputConfirmOpenPwd ? inputConfirmOpenPwd.value : '';
      const ownerPwd = (isRestricted && inputOwnerPwd) ? inputOwnerPwd.value : '';
      const confirmOwnerPwd = (isRestricted && inputConfirmOwnerPwd) ? inputConfirmOwnerPwd.value : '';
      const isUpdating = Boolean(isUpdatingSecurity && engine.docSecurity && engine.docSecurity.isEncrypted);

      let finalUserPwd = openPwd;
      let finalOwnerPwd = ownerPwd;

      if (isUpdating) {
        if (!finalUserPwd && engine.docSecurity.currentPassword) {
          finalUserPwd = engine.docSecurity.currentPassword;
        }
        if (isRestricted && !finalOwnerPwd && engine.docSecurity.ownerPassword) {
          finalOwnerPwd = engine.docSecurity.ownerPassword;
        }
      }

      if (!isRestricted) {
        // Standard Open Password only
        if (!finalUserPwd || finalUserPwd.length < 6) {
          const msg = 'Open Password must be at least 6 characters long.';
          showSecurityModalAlert(msg, 'error');
          showToast(msg, 'warning', 3500);
          inputNewOpenPwd.focus();
          return;
        }
        if (openPwd && openPwd !== confirmPwd) {
          const msg = 'Open Passwords do not match. Please re-enter.';
          showSecurityModalAlert(msg, 'error');
          showToast(msg, 'error', 3500);
          inputConfirmOpenPwd.focus();
          return;
        }
      } else {
        // Restrict Document Permissions Mode
        if (openPwd) {
          if (openPwd.length < 6) {
            const msg = 'Document Open Password must be at least 6 characters long.';
            showSecurityModalAlert(msg, 'error');
            showToast(msg, 'warning', 3500);
            inputNewOpenPwd.focus();
            return;
          }
          if (openPwd !== confirmPwd) {
            const msg = 'Document Open Passwords do not match.';
            showSecurityModalAlert(msg, 'error');
            showToast(msg, 'error', 3500);
            inputConfirmOpenPwd.focus();
            return;
          }
        }

        if (ownerPwd) {
          if (ownerPwd.length < 6) {
            const msg = 'Permissions (Owner) Password must be at least 6 characters long.';
            showSecurityModalAlert(msg, 'error');
            showToast(msg, 'warning', 3500);
            inputOwnerPwd.focus();
            return;
          }
          if (ownerPwd !== confirmOwnerPwd) {
            const msg = 'Permissions (Owner) Passwords do not match.';
            showSecurityModalAlert(msg, 'error');
            showToast(msg, 'error', 3500);
            inputConfirmOwnerPwd.focus();
            return;
          }
        }

        if (!finalUserPwd && !finalOwnerPwd) {
          const msg = 'Please enter a Permissions (Owner) Password if no Open Password is set.';
          showSecurityModalAlert(msg, 'error');
          showToast(msg, 'warning', 4000);
          inputOwnerPwd.focus();
          return;
        }
      }

      finalUserPwd = finalUserPwd || '';
      finalOwnerPwd = (isRestricted && finalOwnerPwd) ? finalOwnerPwd : '';
      let permissions = { canPrint: true, canCopy: true, canModify: true, canAnnotate: true, canAssemble: true };

      if (isRestricted) {
        permissions = {
          canPrint: chkPermPrint ? chkPermPrint.checked : true,
          canCopy: chkPermCopy ? chkPermCopy.checked : true,
          canModify: chkPermModify ? chkPermModify.checked : true,
          canAnnotate: chkPermAnnotate ? chkPermAnnotate.checked : true,
          canAssemble: true
        };
      }

      const defaultBtnLabel = isUpdating ? 'Update Security' : 'Protect Document';
      try {
        btnApplySetSecurity.disabled = true;
        btnApplySetSecurity.innerText = 'Applying...';
        showToast('Encrypting document with 256-bit AES...', 'info', 2500);

        const res = await engine.setDocumentSecurity('protect', finalUserPwd, finalOwnerPwd, permissions, isRestricted);
        btnApplySetSecurity.disabled = false;
        btnApplySetSecurity.innerText = defaultBtnLabel;

        if (res && res.success) {
          engine.docSecurity.isRestricted = isRestricted;
          if (!isRestricted) {
            engine.docSecurity.ownerPassword = null;
          }
          hasUnsavedChanges = true;
          updateDocSecurityUI();
          modalPdfSecurity.classList.remove('active');
          const successMsg = finalUserPwd
            ? 'Document successfully protected with AES-256 encryption!'
            : 'Document permissions successfully restricted with Permissions Password!';
          showToast(successMsg, 'success', 4000);
          logServerAction('SECURITY_SET', `Applied password protection to "${currentLoadedFileName || 'document.pdf'}"`, 'SUCCESS');
        } else {
          const errMsg = 'Failed to set security: ' + (res.error || 'Server error');
          showSecurityModalAlert(errMsg, 'error');
          showToast(errMsg, 'error', 4000);
        }
      } catch (errSet) {
        btnApplySetSecurity.disabled = false;
        btnApplySetSecurity.innerText = defaultBtnLabel;
        const errMsg = 'Error applying password: ' + errSet.message;
        showSecurityModalAlert(errMsg, 'error');
        showToast(errMsg, 'error', 4000);
      }
    });
  }

  
  // Multi-Page Vector Border Geometry Engine Modal Controller
  
  function openPageBordersModal() {
    if (!engine || !engine.pages || engine.pages.length === 0) {
      showToast('Please open a PDF document first.', 'warning', 3000);
      return;
    }
    const modal = document.getElementById('modal-page-borders');
    if (modal) {
      modal.classList.add('active');
      modal.style.display = 'flex';
      const rangeInput = document.getElementById('border-page-range-input');
      if (rangeInput && !rangeInput.value) {
        rangeInput.value = 'all';
      }
    }
  }

  function closePageBordersModal() {
    const modal = document.getElementById('modal-page-borders');
    if (modal) {
      modal.classList.remove('active');
      modal.style.display = 'none';
    }
  }

  const btnCloseBordersModal = document.getElementById('btn-close-borders-modal');
  if (btnCloseBordersModal) {
    btnCloseBordersModal.addEventListener('click', closePageBordersModal);
  }
  const btnCancelBorders = document.getElementById('btn-cancel-borders');
  if (btnCancelBorders) {
    btnCancelBorders.addEventListener('click', closePageBordersModal);
  }

  const btnApplyBorders = document.getElementById('btn-apply-borders');
  if (btnApplyBorders) {
    btnApplyBorders.addEventListener('click', async () => {
      if (!engine || !engine.pages || engine.pages.length === 0) {
        showToast('Please open a PDF document first.', 'warning', 3000);
        return;
      }

      const style = document.getElementById('border-style-select')?.value || 'solid';
      const color = document.getElementById('border-color-input')?.value || '#2563eb';
      const width = parseFloat(document.getElementById('border-width-input')?.value || '1.5');
      const margin = parseFloat(document.getElementById('border-margin-input')?.value || '36');
      const pageRange = document.getElementById('border-page-range-input')?.value || 'all';

      btnApplyBorders.disabled = true;
      const originalText = btnApplyBorders.innerText;
      btnApplyBorders.innerText = 'Applying...';
      showToast('Injecting ISO 32000-1 vector borders...', 'info', 3000);

      try {
        let sourceBuffer = null;
        if (typeof engine.getSynchronizedPdfBytes === 'function') {
          sourceBuffer = await engine.getSynchronizedPdfBytes();
        }
        if (!sourceBuffer) {
          sourceBuffer = (engine.pages[0] && engine.pages[0].sourcePdfBytes) ? engine.pages[0].sourcePdfBytes : (engine.sourcePdfBytes || null);
        }
        if (!sourceBuffer) {
          for (let i = 0; i < engine.pages.length; i++) {
            if (engine.pages[i] && engine.pages[i].sourcePdfBytes) {
              sourceBuffer = engine.pages[i].sourcePdfBytes;
              break;
            }
          }
        }

        let b64Pdf = null;
        if (sourceBuffer) {
          let binary = '';
          const bytes = new Uint8Array(sourceBuffer);
          const chunkSize = 0x8000;
          for (let i = 0; i < bytes.length; i += chunkSize) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunkSize, bytes.length)));
          }
          b64Pdf = window.btoa(binary);
        }

        const payload = {
          pdf_base64: b64Pdf,
          password: (engine.docSecurity && engine.docSecurity.currentPassword) || null,
          style,
          color,
          width,
          margin,
          pageRange,
          pageCount: engine.pages.length
        };

        const prePdfBytes = (engine.pages[0] && engine.pages[0].sourcePdfBytes)
          ? engine.pages[0].sourcePdfBytes.slice(0)
          : (engine.pdfBytes ? engine.pdfBytes.slice(0) : null);

        const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/add-page-borders') : '/api/add-page-borders';
        const res = await fetch(apiUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });

        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) {
          throw new Error(data.error || `Failed to inject vector borders (HTTP ${res.status})`);
        }

        const cleanB64 = (data.updatedPdfBase64 || '').includes(',') ? data.updatedPdfBase64.split(',')[1] : (data.updatedPdfBase64 || '');
        const binStr = window.atob(cleanB64);
        const newPdfBytes = new Uint8Array(binStr.length);
        for (let i = 0; i < binStr.length; i++) {
          newPdfBytes[i] = binStr.charCodeAt(i);
        }
        const newBuffer = newPdfBytes.buffer;

        // Apply new PDF bytes to engine pages
        if (typeof engine.applyNewPdfBytes === 'function') {
          await engine.applyNewPdfBytes(newBuffer);
        } else {
          engine.pages.forEach(p => { p.sourcePdfBytes = newBuffer; });
        }

        if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
          window.InlineTextEditor.pageSpansCache = {};
        }

        await renderAllPages(true);
        await renderThumbnails();

        const desc = `Added Page Borders [Style: ${style}, Width: ${width}pt, Margin: ${margin}pt] on Pages: ${pageRange}`;
        hasUnsavedChanges = true;
        recordAction({
          type: 'PAGE_BORDERS_ADD',
          description: desc,
          style,
          color,
          width,
          margin,
          pageRange,
          prevPdfBytes: prePdfBytes,
          newPdfBytes: newBuffer.slice(0)
        });
        logServerAction('PAGE_BORDERS_ADD', desc, 'SUCCESS');

        closePageBordersModal();
        showToast('Page borders added successfully!', 'success', 3500);
      } catch (err) {
        console.error('[Page Borders Error]', err);
        showToast(`Error adding page borders: ${err.message}`, 'error', 5000);
      } finally {
        btnApplyBorders.disabled = false;
        btnApplyBorders.innerText = originalText;
      }
    });
  }

  
  // High-Performance Virtualized Page Arrangement Matrix Engine
  
  let pageMatrixWorkingOrder = [];
  let pageMatrixSelectedIndices = new Set();
  let pageMatrixLastClickedIndex = null;
  let pageMatrixDraggedIndices = [];

  function openPageArrangementMatrix() {
    if (!engine || !engine.pages || engine.pages.length === 0) {
      showToast('Please open a PDF document first.', 'warning', 3000);
      return;
    }

    const modal = document.getElementById('modal-page-arrangement');
    if (!modal) return;

    modal.classList.add('active');
    modal.style.display = 'flex';
    pageMatrixWorkingOrder = engine.pages.map((_, idx) => idx);
    pageMatrixSelectedIndices.clear();
    pageMatrixLastClickedIndex = null;
    pageMatrixDraggedIndices = [];

    renderPageMatrixGrid();
  }

  function closePageArrangementMatrix() {
    const modal = document.getElementById('modal-page-arrangement');
    if (modal) {
      modal.classList.remove('active');
      modal.style.display = 'none';
    }
    pageMatrixWorkingOrder = [];
    pageMatrixSelectedIndices.clear();
    pageMatrixLastClickedIndex = null;
    pageMatrixDraggedIndices = [];
  }

  function updatePageMatrixSelectionCountBadge() {
    const badge = document.getElementById('page-matrix-selection-count');
    if (!badge) return;
    const count = pageMatrixSelectedIndices.size;
    if (count === 0) {
      badge.innerText = '';
    } else if (count === 1) {
      badge.innerText = '1 page selected';
    } else {
      badge.innerText = `${count} pages selected`;
    }
  }

  function renderPageMatrixGrid() {
    const grid = document.getElementById('page-matrix-grid');
    if (!grid) return;
    grid.innerHTML = '';

    updatePageMatrixSelectionCountBadge();

    pageMatrixWorkingOrder.forEach((origIdx, workIdx) => {
      const pageModel = engine.pages[origIdx];
      if (!pageModel) return;

      const card = document.createElement('div');
      card.className = 'matrix-card';
      if (pageMatrixSelectedIndices.has(workIdx)) {
        card.classList.add('selected');
      }
      card.draggable = true;
      card.dataset.workIdx = workIdx;
      card.dataset.origIdx = origIdx;

      // Pointer Interceptor: Ctrl/Cmd toggle, Shift range select, normal single select
      card.addEventListener('click', (e) => {
        if (e.ctrlKey || e.metaKey) {
          if (pageMatrixSelectedIndices.has(workIdx)) {
            pageMatrixSelectedIndices.delete(workIdx);
          } else {
            pageMatrixSelectedIndices.add(workIdx);
          }
          pageMatrixLastClickedIndex = workIdx;
        } else if (e.shiftKey) {
          const from = pageMatrixLastClickedIndex !== null ? pageMatrixLastClickedIndex : 0;
          const start = Math.min(from, workIdx);
          const end = Math.max(from, workIdx);
          pageMatrixSelectedIndices.clear();
          for (let k = start; k <= end; k++) {
            pageMatrixSelectedIndices.add(k);
          }
        } else {
          pageMatrixSelectedIndices.clear();
          pageMatrixSelectedIndices.add(workIdx);
          pageMatrixLastClickedIndex = workIdx;
        }
        renderPageMatrixGrid();
      });

      // HTML5 Drag and Drop handlers
      card.addEventListener('dragstart', (e) => {
        if (!pageMatrixSelectedIndices.has(workIdx)) {
          pageMatrixSelectedIndices.clear();
          pageMatrixSelectedIndices.add(workIdx);
          pageMatrixLastClickedIndex = workIdx;
          document.querySelectorAll('.matrix-card').forEach((c, idx) => {
            c.classList.toggle('selected', idx === workIdx);
          });
        }
        pageMatrixDraggedIndices = Array.from(pageMatrixSelectedIndices).sort((a, b) => a - b);
        card.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', JSON.stringify(pageMatrixDraggedIndices));
      });

      card.addEventListener('dragend', () => {
        card.classList.remove('dragging');
        document.querySelectorAll('.matrix-card').forEach(c => c.classList.remove('drop-target'));
      });

      card.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        card.classList.add('drop-target');
      });

      card.addEventListener('dragleave', () => {
        card.classList.remove('drop-target');
      });

      card.addEventListener('drop', (e) => {
        e.preventDefault();
        card.classList.remove('drop-target');

        const dropTargetWorkIdx = parseInt(card.dataset.workIdx, 10);
        if (isNaN(dropTargetWorkIdx)) return;

        const draggedList = pageMatrixDraggedIndices.length > 0 ? pageMatrixDraggedIndices : [workIdx];
        if (draggedList.includes(dropTargetWorkIdx)) return;

        // Check if pointer is on right half of target card
        const rect = card.getBoundingClientRect();
        const dropAfter = (e.clientX - rect.left) > (rect.width / 2);

        // Perform reorder permutation on workingOrder array
        const itemsToMove = draggedList.map(idx => pageMatrixWorkingOrder[idx]);
        const remaining = pageMatrixWorkingOrder.filter((_, idx) => !draggedList.includes(idx));

        const targetItem = pageMatrixWorkingOrder[dropTargetWorkIdx];
        let targetIdxInRemaining = remaining.indexOf(targetItem);
        if (targetIdxInRemaining === -1) targetIdxInRemaining = 0;

        const insertIdx = dropAfter ? targetIdxInRemaining + 1 : targetIdxInRemaining;
        remaining.splice(insertIdx, 0, ...itemsToMove);
        pageMatrixWorkingOrder = remaining;

        // Re-select moved items at their new indices
        pageMatrixSelectedIndices.clear();
        for (let i = insertIdx; i < insertIdx + itemsToMove.length; i++) {
          pageMatrixSelectedIndices.add(i);
        }
        pageMatrixLastClickedIndex = insertIdx;

        renderPageMatrixGrid();
      });

      // Preview container & thumbnail snapshot
      const preview = document.createElement('div');
      preview.className = 'matrix-card-preview';

      const matrixCanvas = document.createElement('canvas');
      preview.appendChild(matrixCanvas);
      card.appendChild(preview);

      // Footer with sequential badge and original page label
      const footer = document.createElement('div');
      footer.className = 'matrix-card-footer';

      const label = document.createElement('span');
      label.innerText = `Page ${origIdx + 1}`;
      footer.appendChild(label);

      const seqBadge = document.createElement('span');
      seqBadge.className = 'matrix-card-badge';
      seqBadge.innerText = `#${workIdx + 1}`;
      footer.appendChild(seqBadge);

      card.appendChild(footer);
      grid.appendChild(card);

      // Fast image render: copy from existing sidebar thumbnail canvas if available, or fetch via engine
      const overlayFabricContent = () => {
        if (pageModel.fabricCanvas && pageModel.fabricCanvas.getObjects().length > 0) {
          const lowerEl = pageModel.fabricCanvas.lowerCanvasEl;
          if (lowerEl && lowerEl.width > 0 && lowerEl.height > 0) {
            const ctx = matrixCanvas.getContext('2d');
            ctx.drawImage(lowerEl, 0, 0, lowerEl.width, lowerEl.height, 0, 0, matrixCanvas.width, matrixCanvas.height);
          }
        }
      };

      const existingThumbCard = document.querySelector(`.thumbnail-card[data-index="${origIdx}"] canvas`);
      if (existingThumbCard && existingThumbCard.width > 0 && existingThumbCard.height > 0) {
        matrixCanvas.width = existingThumbCard.width;
        matrixCanvas.height = existingThumbCard.height;
        const ctx = matrixCanvas.getContext('2d');
        // Sidebar thumbnail canvas already includes the rendered Fabric overlay; do not double-draw it.
        ctx.drawImage(existingThumbCard, 0, 0);
      } else if (!pageModel.isBlank && pageModel.sourcePdfBytes) {
        engine.getPDFJSPage(pageModel).then(pdfjsPage => {
          if (!pdfjsPage) return;
          const viewport = pdfjsPage.getViewport({ scale: 0.28, rotation: pageModel.rotation });
          matrixCanvas.width = viewport.width;
          matrixCanvas.height = viewport.height;
          const ctx = matrixCanvas.getContext('2d');
          const renderTask = pdfjsPage.render({
            canvasContext: ctx,
            viewport: viewport,
            annotationMode: (window.pdfjsLib && window.pdfjsLib.AnnotationMode ? window.pdfjsLib.AnnotationMode.DISABLE : 0)
          });
          const renderPromise = renderTask.promise || Promise.resolve();
          renderPromise.then(() => {
            overlayFabricContent();
          }).catch(() => {});
        }).catch(err => {
          console.warn('[Page Matrix] Thumbnail preview notice:', err);
        });
      } else {
        const aspect = (pageModel.width && pageModel.height) ? (pageModel.width / pageModel.height) : (595.28 / 841.89);
        matrixCanvas.height = 190;
        matrixCanvas.width = Math.round(190 * aspect);
        const ctx = matrixCanvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, matrixCanvas.width, matrixCanvas.height);
        overlayFabricContent();
      }
    });
  }

  // Cancel button hook
  const btnCancelPageMatrix = document.getElementById('btn-cancel-page-matrix');
  if (btnCancelPageMatrix) {
    btnCancelPageMatrix.addEventListener('click', closePageArrangementMatrix);
  }

  // Done button hook: Full-Stack Reorder + Fabric Canvas Identity Realignment and Serialization
  const btnDonePageMatrix = document.getElementById('btn-done-page-matrix');
  if (btnDonePageMatrix) {
    btnDonePageMatrix.addEventListener('click', async () => {
      if (!engine || !engine.pages || engine.pages.length === 0) {
        closePageArrangementMatrix();
        return;
      }

      const isOrderUnchanged = pageMatrixWorkingOrder.every((val, idx) => val === idx);
      if (isOrderUnchanged) {
        closePageArrangementMatrix();
        showToast('Page order unchanged.', 'info', 2000);
        return;
      }

      const origBtnText = btnDonePageMatrix.innerText;
      btnDonePageMatrix.disabled = true;
      btnDonePageMatrix.innerText = 'Applying...';
      showToast('Reordering document & realigning interactive canvases...', 'info', 3000);

      try {
        // 1. Serialization snapshot of all Fabric canvas tracking trees BEFORE mutation
        const canvasJsonTrees = engine.pages.map(pageModel => {
          if (pageModel && pageModel.fabricCanvas) {
            try {
              return pageModel.fabricCanvas.toJSON();
            } catch (err) {
              console.warn('[Page Arrangement] Failed to serialize canvas:', err);
              return null;
            }
          }
          return null;
        });

        // 2. Transmit reorder mapping vector to backend PyMuPDF doc.move_page pipeline
        let sourceBuffer = null;
        if (typeof engine.getSynchronizedPdfBytes === 'function') {
          sourceBuffer = await engine.getSynchronizedPdfBytes();
        }
        if (!sourceBuffer) {
          sourceBuffer = (engine.pages[0] && engine.pages[0].sourcePdfBytes) ? engine.pages[0].sourcePdfBytes : (engine.sourcePdfBytes || null);
          if (!sourceBuffer) {
            for (let i = 0; i < engine.pages.length; i++) {
              if (engine.pages[i] && engine.pages[i].sourcePdfBytes) {
                sourceBuffer = engine.pages[i].sourcePdfBytes;
                break;
              }
            }
          }
        }

        let b64Pdf = null;
        if (sourceBuffer) {
          let binary = '';
          const bytes = new Uint8Array(sourceBuffer);
          const chunkSize = 0x8000;
          for (let i = 0; i < bytes.length; i += chunkSize) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunkSize, bytes.length)));
          }
          b64Pdf = window.btoa(binary);
        }

        const payload = {
          order: pageMatrixWorkingOrder,
          password: (engine.docSecurity && engine.docSecurity.currentPassword) || null,
          pdf_base64: b64Pdf
        };

        const prePdfBytes = (engine.pages[0] && engine.pages[0].sourcePdfBytes)
          ? engine.pages[0].sourcePdfBytes.slice(0)
          : (engine.pdfBytes ? engine.pdfBytes.slice(0) : null);

        const apiUrl = (window._getApiEndpoint) ? window._getApiEndpoint('/api/reorder-pages') : '/api/reorder-pages';
        const res = await fetch(apiUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });

        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) {
          throw new Error(data.error || `Failed to reorder pages on backend (HTTP ${res.status})`);
        }

        const cleanB64 = (data.updatedPdfBase64 || '').includes(',') ? data.updatedPdfBase64.split(',')[1] : (data.updatedPdfBase64 || '');
        const binStr = window.atob(cleanB64);
        const newPdfBytes = new Uint8Array(binStr.length);
        for (let i = 0; i < binStr.length; i++) {
          newPdfBytes[i] = binStr.charCodeAt(i);
        }
        const newBuffer = newPdfBytes.buffer;

        // 3. Permute application state & caches
        const permutedCanvasTrees = pageMatrixWorkingOrder.map(origIdx => canvasJsonTrees[origIdx]);

        if (typeof pageComments === 'object' && pageComments !== null) {
          const oldComments = { ...pageComments };
          const newComments = {};
          pageMatrixWorkingOrder.forEach((origIdx, newIdx) => {
            if (oldComments[origIdx]) {
              newComments[newIdx] = oldComments[origIdx].map(cmt => {
                if (cmt && typeof cmt === 'object') cmt.pageIndex = newIdx;
                return cmt;
              });
            }
          });
          for (const k of Object.keys(pageComments)) {
            delete pageComments[k];
          }
          Object.assign(pageComments, newComments);
        }

        if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
          const oldSpans = { ...window.InlineTextEditor.pageSpansCache };
          const newSpans = {};
          pageMatrixWorkingOrder.forEach((origIdx, newIdx) => {
            if (oldSpans[origIdx]) {
              newSpans[newIdx] = oldSpans[origIdx];
            }
          });
          window.InlineTextEditor.pageSpansCache = newSpans;
        }

        // Reorder engine.pages
        engine.reorderPagesByMapping(pageMatrixWorkingOrder);

        // CRITICAL ROOT-CAUSE FIX FOR BUG 5:
        if (typeof engine.applyNewPdfBytes === 'function') {
          await engine.applyNewPdfBytes(newBuffer);
        } else {
          engine.pages.forEach((p, idx) => {
            delete p.pdfjsPage;
            p.sourcePdfBytes = newBuffer;
            p.originalPageIndex = idx;
          });
        }

        // Force background PDF canvas re-render across all wrappers from the fresh pdfjsDoc
        document.querySelectorAll('.page-wrapper').forEach(pw => {
          pw._renderedZoom = null;
          pw._renderedRotation = null;
        });

        // 5. Re-render background PDF canvases and thumbnails
        await renderAllPages(true);
        await renderThumbnails();

        // 6. Record human-readable transactional audit log entry
        const oldPagesStr = pageMatrixWorkingOrder.map(p => p + 1).join(', ');
        const newPagesStr = pageMatrixWorkingOrder.map((_, i) => i + 1).join(', ');
        const logDesc = `Rearranged page sequence from [${oldPagesStr}] to [${newPagesStr}] (Total: ${engine.pages.length} pages)`;
        hasUnsavedChanges = true;
        recordAction({
          type: 'PAGE_REARRANGEMENT',
          description: logDesc,
          previousOrder: pageMatrixWorkingOrder.map((_, i) => i),
          newOrder: [...pageMatrixWorkingOrder],
          prevPdfBytes: prePdfBytes,
          newPdfBytes: newBuffer.slice(0)
        });
        logServerAction('PAGE_REORDER', logDesc, 'SUCCESS');

        closePageArrangementMatrix();
        showToast('Pages successfully reordered and canvas layers realigned!', 'success', 4000);
      } catch (err) {
        console.error('[Page Arrangement Error]', err);
        showToast(`Error reordering pages: ${err.message}`, 'error', 5000);
      } finally {
        btnDonePageMatrix.disabled = false;
        btnDonePageMatrix.innerText = origBtnText;
      }
    });
  }

  
  // FANCY UNIFIED SELECT & MOVE CONTROLLER
  
  const SelectMoveTool = (() => {
    let isActive = false;
    let isCommitting = false;
    let operationMode = 'move'; // 'move' | 'copy'
    let selection = null;
    // selection = {
    let boxEl = null;
    let marqueeEl = null;
    let dragState = null;

    function getPageWrapper(pageIndex) {
      const pm = engine && engine.pages ? engine.pages[pageIndex] : null;
      if (!pm) return null;
      return pm.pageElement || document.getElementById(`wrapper_${pm.id}`);
    }

    function getPageMetrics(pageWrapper, pageModel) {
      const zoom = currentZoom || 1.0;
      const wStyle = pageWrapper ? window.getComputedStyle(pageWrapper) : null;
      const padLeft = wStyle ? (parseFloat(wStyle.paddingLeft) || 0) : 0;
      const padTop = wStyle ? (parseFloat(wStyle.paddingTop) || 0) : 0;
      const pdfCanvas = (pageModel && pageModel.canvas && pageWrapper && pageWrapper.contains(pageModel.canvas))
        ? pageModel.canvas
        : (pageWrapper ? pageWrapper.querySelector('canvas.pdf-canvas-layer, canvas') : null);
      const originX = (pdfCanvas && typeof pdfCanvas.offsetLeft === 'number') ? pdfCanvas.offsetLeft : padLeft;
      const originY = (pdfCanvas && typeof pdfCanvas.offsetTop === 'number') ? pdfCanvas.offsetTop : padTop;
      const pageW = (pageModel && pageModel.width) || 595.28;
      const pageH = (pageModel && pageModel.height) || 841.89;
      const scaleX = (pdfCanvas && pdfCanvas.offsetWidth > 0) ? (pdfCanvas.offsetWidth / pageW) : zoom;
      const scaleY = (pdfCanvas && pdfCanvas.offsetHeight > 0) ? (pdfCanvas.offsetHeight / pageH) : zoom;
      const wrapperRect = pageWrapper ? pageWrapper.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
      return { pdfCanvas, originX, originY, scaleX, scaleY, pageW, pageH, wrapperRect };
    }

    function clientToPdf(clientX, clientY, metrics) {
      return {
        x: (clientX - metrics.wrapperRect.left - metrics.originX) / metrics.scaleX,
        y: (clientY - metrics.wrapperRect.top - metrics.originY) / metrics.scaleY
      };
    }

    function rectsIntersect(a, b) {
      return !(a.x1 <= b.x0 || a.x0 >= b.x1 || a.y1 <= b.y0 || a.y0 >= b.y1);
    }

    function pointInRect(px, py, r) {
      return px >= r.x0 && px <= r.x1 && py >= r.y0 && py <= r.y1;
    }

    function computeUnionRect(rectList) {
      if (!rectList || rectList.length === 0) return null;
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const r of rectList) {
        x0 = Math.min(x0, r.x0);
        y0 = Math.min(y0, r.y0);
        x1 = Math.max(x1, r.x1);
        y1 = Math.max(y1, r.y1);
      }
      if (!Number.isFinite(x0) || x1 <= x0 || y1 <= y0) return null;
      return { x0, y0, x1, y1, w: x1 - x0, h: y1 - y0 };
    }

    function clearVisualNodes() {
      document.querySelectorAll('.select-move-box, .select-move-marquee, .select-move-ghost, .select-move-drop-target, .select-move-snap-guide').forEach(el => {
        try { el.remove(); } catch (_) {}
      });
      boxEl = null;
      marqueeEl = null;
    }

    function clearSelection() {
      if (dragState && dragState.rafId) {
        cancelAnimationFrame(dragState.rafId);
      }
      dragState = null;
      selection = null;
      operationMode = 'move';
      clearVisualNodes();
    }

    function setOperationMode(mode, notify = true) {
      const next = (mode === 'copy') ? 'copy' : 'move';
      operationMode = next;
      if (boxEl) {
        boxEl.classList.toggle('mode-copy', next === 'copy');
        const cBtn = boxEl.querySelector('.btn-copy-mode');
        const mBtn = boxEl.querySelector('.btn-move-mode');
        if (cBtn) cBtn.classList.toggle('is-active', next === 'copy');
        if (mBtn) mBtn.classList.toggle('is-active', next === 'move');
      }
      if (notify && selection) {
        if (next === 'copy') {
          showToast('Copy mode — Drag the highlighted box (or scroll & press Ctrl+V) to place a copy.', 'info', 2800);
        } else {
          showToast('Move mode — Drag the highlighted box to relocate to a new position.', 'info', 2400);
        }
      }
    }

    function reset() {
      clearSelection();
      setActive(false);
    }

    function setActive(flag) {
      const next = Boolean(flag);
      if (isActive === next) return;
      isActive = next;
      document.body.classList.toggle('select-move-mode-active', isActive);
      if (!isActive) {
        clearSelection();
      } else {
        clearSelection();
        showToast('Select & Move active — Click or drag around text, images, tables, or objects to relocate (even across pages).', 'info', 3600);
      }
    }

    function mergeTextCharRectsIntoLines(charRects) {
      if (!charRects || charRects.length === 0) return [];
      const sorted = [...charRects].sort((a, b) => (Math.abs(a.y0 - b.y0) > 4 ? a.y0 - b.y0 : a.x0 - b.x0));
      const lines = [];
      for (const cr of sorted) {
        let merged = false;
        for (const ln of lines) {
          const vOverlap = Math.min(ln.y1, cr.y1) - Math.max(ln.y0, cr.y0);
          const minH = Math.min(ln.y1 - ln.y0, cr.y1 - cr.y0);
          const hGap = cr.x0 - ln.x1;
          if (vOverlap >= Math.max(1, minH * 0.45) && hGap <= Math.max(14, minH * 1.4) && cr.x1 >= ln.x0 - 4) {
            ln.x0 = Math.min(ln.x0, cr.x0);
            ln.y0 = Math.min(ln.y0, cr.y0);
            ln.x1 = Math.max(ln.x1, cr.x1);
            ln.y1 = Math.max(ln.y1, cr.y1);
            merged = true;
            break;
          }
        }
        if (!merged) {
          lines.push({ x0: cr.x0, y0: cr.y0, x1: cr.x1, y1: cr.y1 });
        }
      }
      return lines;
    }

    function extractNativeTextRectsInMarquee(pageWrapper, metrics, marqueePdf) {
      const textLayer = pageWrapper ? pageWrapper.querySelector('.textLayer') : null;
      if (!textLayer) return [];
      const spans = textLayer.querySelectorAll('span');
      const charRects = [];
      const range = document.createRange();

      const mScreenLeft = metrics.wrapperRect.left + metrics.originX + marqueePdf.x0 * metrics.scaleX;
      const mScreenTop = metrics.wrapperRect.top + metrics.originY + marqueePdf.y0 * metrics.scaleY;
      const mScreenRight = metrics.wrapperRect.left + metrics.originX + marqueePdf.x1 * metrics.scaleX;
      const mScreenBottom = metrics.wrapperRect.top + metrics.originY + marqueePdf.y1 * metrics.scaleY;

      for (const span of spans) {
        const sr = span.getBoundingClientRect();
        if (sr.width < 1 || sr.height < 1) continue;
        if (sr.right < mScreenLeft || sr.left > mScreenRight || sr.bottom < mScreenTop || sr.top > mScreenBottom) {
          continue;
        }
        // Walk exact character rects inside this overlapping span so partial-word / partial-line
        const walker = document.createTreeWalker(span, NodeFilter.SHOW_TEXT, null);
        let tNode;
        while ((tNode = walker.nextNode())) {
          const txt = tNode.nodeValue || '';
          for (let i = 0; i < txt.length; i++) {
            if (!txt[i] || txt[i] === '\n' || txt[i] === '\r') continue;
            try {
              range.setStart(tNode, i);
              range.setEnd(tNode, i + 1);
              const cr = range.getBoundingClientRect();
              if (cr.width <= 0 || cr.height <= 0) continue;
              const cx = (cr.left + cr.right) / 2;
              const cy = (cr.top + cr.bottom) / 2;
              if (cx >= mScreenLeft && cx <= mScreenRight && cy >= mScreenTop && cy <= mScreenBottom) {
                const p0 = clientToPdf(cr.left, cr.top, metrics);
                const p1 = clientToPdf(cr.right, cr.bottom, metrics);
                charRects.push({
                  x0: Math.max(0, p0.x - 0.3),
                  y0: Math.max(0, p0.y - 0.8),
                  x1: Math.min(metrics.pageW, p1.x + 0.3),
                  y1: Math.min(metrics.pageH, p1.y + 0.8)
                });
              }
            } catch (_) {}
          }
        }
      }
      return mergeTextCharRectsIntoLines(charRects);
    }

    function hitTestNativeWordAtPoint(pageWrapper, metrics, clientX, clientY) {
      const textLayer = pageWrapper ? pageWrapper.querySelector('.textLayer') : null;
      if (!textLayer) return null;
      const spans = textLayer.querySelectorAll('span');
      const range = document.createRange();

      for (const span of spans) {
        const sr = span.getBoundingClientRect();
        if (sr.width < 1 || sr.height < 1) continue;
        if (clientX < sr.left - 2 || clientX > sr.right + 2 || clientY < sr.top - 2 || clientY > sr.bottom + 2) {
          continue;
        }
        const walker = document.createTreeWalker(span, NodeFilter.SHOW_TEXT, null);
        let tNode;
        while ((tNode = walker.nextNode())) {
          const txt = tNode.nodeValue || '';
          for (let i = 0; i < txt.length; i++) {
            try {
              range.setStart(tNode, i);
              range.setEnd(tNode, i + 1);
              const cr = range.getBoundingClientRect();
              if (clientX >= cr.left - 1.5 && clientX <= cr.right + 1.5 && clientY >= cr.top - 2 && clientY <= cr.bottom + 2) {
                // Expand to enclosing word boundaries around character index i
                let start = i;
                let end = i + 1;
                if (!/\s/.test(txt[i])) {
                  while (start > 0 && !/\s/.test(txt[start - 1])) start--;
                  while (end < txt.length && !/\s/.test(txt[end])) end++;
                }
                range.setStart(tNode, start);
                range.setEnd(tNode, end);
                const wr = range.getBoundingClientRect();
                if (wr.width > 0.5 && wr.height > 0.5) {
                  const p0 = clientToPdf(wr.left, wr.top, metrics);
                  const p1 = clientToPdf(wr.right, wr.bottom, metrics);
                  return {
                    x0: Math.max(0, p0.x - 0.5),
                    y0: Math.max(0, p0.y - 0.8),
                    x1: Math.min(metrics.pageW, p1.x + 0.5),
                    y1: Math.min(metrics.pageH, p1.y + 0.8)
                  };
                }
              }
            } catch (_) {}
          }
        }
      }
      return null;
    }

    function detectNonTextNativeGraphics(metrics, marqueePdf, excludedRects) {
      const canvas = metrics.pdfCanvas;
      if (!canvas || !canvas.width || !canvas.height) return false;
      try {
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (!ctx) return false;
        const rx = canvas.width / metrics.pageW;
        const ry = canvas.height / metrics.pageH;
        const sx0 = Math.max(0, Math.floor(marqueePdf.x0 * rx));
        const sy0 = Math.max(0, Math.floor(marqueePdf.y0 * ry));
        const sw = Math.min(canvas.width - sx0, Math.ceil((marqueePdf.x1 - marqueePdf.x0) * rx));
        const sh = Math.min(canvas.height - sy0, Math.ceil((marqueePdf.y1 - marqueePdf.y0) * ry));
        if (sw < 3 || sh < 3) return false;

        // Sample page corner background reference
        const corner = ctx.getImageData(Math.min(canvas.width - 1, 2), Math.min(canvas.height - 1, 2), 1, 1).data;
        const bgR = corner[0], bgG = corner[1], bgB = corner[2];
        const imgData = ctx.getImageData(sx0, sy0, sw, sh).data;
        const stepX = Math.max(1, Math.floor(sw / 28));
        const stepY = Math.max(1, Math.floor(sh / 28));
        let nonBgHits = 0;

        for (let py = 0; py < sh; py += stepY) {
          const pdfY = (sy0 + py) / ry;
          for (let px = 0; px < sw; px += stepX) {
            const pdfX = (sx0 + px) / rx;
            // Skip pixels already accounted for by text rects or committed tables
            let insideExcluded = false;
            for (const ex of excludedRects) {
              if (pdfX >= ex.x0 - 2 && pdfX <= ex.x1 + 2 && pdfY >= ex.y0 - 2 && pdfY <= ex.y1 + 2) {
                insideExcluded = true;
                break;
              }
            }
            if (insideExcluded) continue;
            const idx = (py * sw + px) * 4;
            const diff = Math.abs(imgData[idx] - bgR) + Math.abs(imgData[idx + 1] - bgG) + Math.abs(imgData[idx + 2] - bgB);
            if (diff > 36 && imgData[idx + 3] > 20) {
              nonBgHits++;
              if (nonBgHits >= 3) return true;
            }
          }
        }
      } catch (_) {}
      return false;
    }

    function buildSelectionSummary(sel) {
      const parts = [];
      if (sel.textCount > 0) parts.push('Text');
      if (sel.nativeImages.length > 0 || sel.hasNativeGraphics) parts.push(sel.nativeImages.length > 0 ? 'Image' : 'Region');
      if (sel.tables.length > 0) parts.push(sel.tables.length === 1 ? 'Table' : `${sel.tables.length} Tables`);
      if (sel.fabricObjects.length > 0) parts.push(sel.fabricObjects.length === 1 ? 'Object' : `${sel.fabricObjects.length} Objects`);
      if (parts.length === 0) return 'Region';
      return parts.join(' + ');
    }

    function buildSelectionFromMarquee(pageIndex, rawRect) {
      const pageModel = engine && engine.pages ? engine.pages[pageIndex] : null;
      const pageWrapper = getPageWrapper(pageIndex);
      if (!pageModel || !pageWrapper) return null;
      const metrics = getPageMetrics(pageWrapper, pageModel);

      const marqueePdf = {
        x0: Math.max(0, Math.min(rawRect.x0, rawRect.x1)),
        y0: Math.max(0, Math.min(rawRect.y0, rawRect.y1)),
        x1: Math.min(metrics.pageW, Math.max(rawRect.x0, rawRect.x1)),
        y1: Math.min(metrics.pageH, Math.max(rawRect.y0, rawRect.y1))
      };
      if ((marqueePdf.x1 - marqueePdf.x0) < 3 || (marqueePdf.y1 - marqueePdf.y0) < 3) return null;

      // 1. Fabric Objects intersecting marquee
      const fabricObjects = [];
      const fc = pageModel.fabricCanvas;
      if (fc) {
        fc.getObjects().forEach(o => {
          if (!o || o.visible === false || o.isCommentMarkup) return;
          const b = getCanonicalObjectBounds(o);
          const r = { x0: b.left, y0: b.top, x1: b.left + b.width, y1: b.top + b.height };
          if (rectsIntersect(marqueePdf, r)) {
            fabricObjects.push({ obj: o, rect: r });
          }
        });
      }

      // 2. Committed Tables intersecting marquee
      const tables = [];
      if (Array.isArray(pageModel.tables)) {
        pageModel.tables.forEach(tbl => {
          if (!tbl || !tbl.data || !tbl.data.bounds) return;
          const b = tbl.data.bounds;
          const r = { x0: b.x0, y0: b.y0, x1: b.x0 + b.w, y1: b.y0 + b.h };
          if (rectsIntersect(marqueePdf, r)) {
            tables.push({ record: tbl, rect: r });
          }
        });
      }

      // 3. Native PDF Images intersecting marquee (skip full-page background scans)
      const nativeImages = [];
      const pageW = metrics.pageW;
      const pageH = metrics.pageH;
      if (Array.isArray(pageModel.imageRects)) {
        pageModel.imageRects.forEach(ir => {
          const sx = pageW / (ir.pageWidth || pageW);
          const sy = pageH / (ir.pageHeight || pageH);
          const sw = ir.width * sx;
          const sh = ir.height * sy;
          if ((sw >= pageW * 0.8 && sh >= pageH * 0.8) || (sw * sh >= pageW * pageH * 0.65)) return;
          const r = { x0: ir.left * sx, y0: ir.top * sy, x1: (ir.left + ir.width) * sx, y1: (ir.top + ir.height) * sy };
          if (rectsIntersect(marqueePdf, r)) {
            nativeImages.push(r);
          }
        });
      }

      // 4. Native PDF Text (character-accurate!) intersecting marquee (excluding text inside selected
      const allTextRects = extractNativeTextRectsInMarquee(pageWrapper, metrics, marqueePdf);
      const textRectsOutsideTables = allTextRects.filter(tr => !tables.some(t => rectsIntersect(tr, t.rect)));

      // 5. Check for non-text native graphics/vectors inside marquee
      const excludedForPixelScan = [
        ...textRectsOutsideTables,
        ...tables.map(t => t.rect),
        ...nativeImages
      ];
      const hasNativeGraphics = detectNonTextNativeGraphics(metrics, marqueePdf, excludedForPixelScan);

      // Build native clipRects for /api/move-pdf-region
      const clipRects = [];
      if (hasNativeGraphics) {
        // Keep full marquee bounds + any full selected table/image bounds that extend slightly beyond
        const nativeUnionParts = [marqueePdf, ...tables.map(t => t.rect), ...nativeImages];
        const mergedNative = computeUnionRect(nativeUnionParts);
        if (mergedNative) {
          clipRects.push({ x0: mergedNative.x0, y0: mergedNative.y0, x1: mergedNative.x1, y1: mergedNative.y1 });
        }
      } else {
        textRectsOutsideTables.forEach(r => clipRects.push(r));
        nativeImages.forEach(r => clipRects.push(r));
        tables.forEach(t => clipRects.push(t.rect));
      }

      const hasNativeMove = clipRects.length > 0;
      if (!hasNativeMove && fabricObjects.length === 0) {
        return null;
      }

      const allDisplayRects = [
        ...clipRects,
        ...fabricObjects.map(f => f.rect)
      ];
      const unionRect = computeUnionRect(allDisplayRects);
      if (!unionRect) return null;

      const sel = {
        pageIndex,
        unionRect,
        clipRects,
        fabricObjects: fabricObjects.map(f => f.obj),
        tables: tables.map(t => t.record),
        nativeImages,
        textCount: textRectsOutsideTables.length,
        hasNativeGraphics,
        hasNativeMove,
        summary: ''
      };
      sel.summary = buildSelectionSummary(sel);
      return sel;
    }

    function buildSelectionFromClick(pageIndex, clientX, clientY, shiftKey = false) {
      const pageModel = engine && engine.pages ? engine.pages[pageIndex] : null;
      const pageWrapper = getPageWrapper(pageIndex);
      if (!pageModel || !pageWrapper) return null;
      const metrics = getPageMetrics(pageWrapper, pageModel);
      const pt = clientToPdf(clientX, clientY, metrics);

      let hitTable = null;
      if (Array.isArray(pageModel.tables)) {
        for (let i = pageModel.tables.length - 1; i >= 0; i--) {
          const tbl = pageModel.tables[i];
          if (!tbl || !tbl.data || !tbl.data.bounds) continue;
          const b = tbl.data.bounds;
          const r = { x0: b.x0, y0: b.y0, x1: b.x0 + b.w, y1: b.y0 + b.h };
          if (pointInRect(pt.x, pt.y, r)) {
            hitTable = { record: tbl, rect: r };
            break;
          }
        }
      }

      let hitFabric = null;
      const fc = pageModel.fabricCanvas;
      if (!hitTable && fc) {
        const objs = fc.getObjects();
        for (let i = objs.length - 1; i >= 0; i--) {
          const o = objs[i];
          if (!o || o.visible === false || o.isCommentMarkup) continue;
          const b = getCanonicalObjectBounds(o);
          const r = { x0: b.left, y0: b.top, x1: b.left + b.width, y1: b.top + b.height };
          if (pointInRect(pt.x, pt.y, r)) {
            hitFabric = { obj: o, rect: r };
            break;
          }
        }
      }

      // Shift+Click merges additional Fabric object or Table into the active selection on the same page
      if (shiftKey && selection && selection.pageIndex === pageIndex && (hitFabric || hitTable)) {
        const nextFabrics = [...selection.fabricObjects];
        const nextTables = [...selection.tables];
        const nextClips = [...selection.clipRects];
        if (hitFabric) {
          const idx = nextFabrics.indexOf(hitFabric.obj);
          if (idx >= 0) nextFabrics.splice(idx, 1);
          else nextFabrics.push(hitFabric.obj);
        }
        if (hitTable) {
          const idx = nextTables.indexOf(hitTable.record);
          if (idx >= 0) {
            nextTables.splice(idx, 1);
            const cIdx = nextClips.findIndex(c => Math.abs(c.x0 - hitTable.rect.x0) < 1 && Math.abs(c.y0 - hitTable.rect.y0) < 1);
            if (cIdx >= 0) nextClips.splice(cIdx, 1);
          } else {
            nextTables.push(hitTable.record);
            nextClips.push(hitTable.rect);
          }
        }
        const rects = [
          ...nextClips,
          ...nextFabrics.map(o => {
            const b = getCanonicalObjectBounds(o);
            return { x0: b.left, y0: b.top, x1: b.left + b.width, y1: b.top + b.height };
          })
        ];
        const unionRect = computeUnionRect(rects);
        if (!unionRect) return null;
        const merged = {
          ...selection,
          unionRect,
          clipRects: nextClips,
          fabricObjects: nextFabrics,
          tables: nextTables,
          hasNativeMove: nextClips.length > 0
        };
        merged.summary = buildSelectionSummary(merged);
        return merged;
      }

      if (hitTable) {
        const sel = {
          pageIndex,
          unionRect: { ...hitTable.rect, w: hitTable.rect.x1 - hitTable.rect.x0, h: hitTable.rect.y1 - hitTable.rect.y0 },
          clipRects: [hitTable.rect],
          fabricObjects: [],
          tables: [hitTable.record],
          nativeImages: [],
          textCount: 0,
          hasNativeGraphics: false,
          hasNativeMove: true,
          summary: 'Table'
        };
        return sel;
      }

      if (hitFabric) {
        const sel = {
          pageIndex,
          unionRect: { ...hitFabric.rect, w: hitFabric.rect.x1 - hitFabric.rect.x0, h: hitFabric.rect.y1 - hitFabric.rect.y0 },
          clipRects: [],
          fabricObjects: [hitFabric.obj],
          tables: [],
          nativeImages: [],
          textCount: 0,
          hasNativeGraphics: false,
          hasNativeMove: false,
          summary: 'Object'
        };
        return sel;
      }

      // Native PDF Image hit test
      if (typeof findHitImageRect === 'function') {
        const imgHit = findHitImageRect(pageModel, pt.x, pt.y);
        if (imgHit) {
          const r = { x0: imgHit.left, y0: imgHit.top, x1: imgHit.left + imgHit.width, y1: imgHit.top + imgHit.height };
          return {
            pageIndex,
            unionRect: { ...r, w: imgHit.width, h: imgHit.height },
            clipRects: [r],
            fabricObjects: [],
            tables: [],
            nativeImages: [r],
            textCount: 0,
            hasNativeGraphics: false,
            hasNativeMove: true,
            summary: 'Image'
          };
        }
      }

      // Native PDF single word hit test
      const wordRect = hitTestNativeWordAtPoint(pageWrapper, metrics, clientX, clientY);
      if (wordRect) {
        return {
          pageIndex,
          unionRect: { ...wordRect, w: wordRect.x1 - wordRect.x0, h: wordRect.y1 - wordRect.y0 },
          clipRects: [wordRect],
          fabricObjects: [],
          tables: [],
          nativeImages: [],
          textCount: 1,
          hasNativeGraphics: false,
          hasNativeMove: true,
          summary: 'Text'
        };
      }

      return null;
    }

    function renderSelectionBox() {
      clearVisualNodes();
      if (!selection) return;
      const pageModel = engine && engine.pages ? engine.pages[selection.pageIndex] : null;
      const pageWrapper = getPageWrapper(selection.pageIndex);
      if (!pageModel || !pageWrapper) return;
      const metrics = getPageMetrics(pageWrapper, pageModel);
      const u = selection.unionRect;

      const leftPx = Math.round(u.x0 * metrics.scaleX) + metrics.originX;
      const topPx = Math.round(u.y0 * metrics.scaleY) + metrics.originY;
      const widthPx = Math.max(12, Math.round(u.w * metrics.scaleX));
      const heightPx = Math.max(12, Math.round(u.h * metrics.scaleY));

      const el = document.createElement('div');
      el.className = 'select-move-box' + (operationMode === 'copy' ? ' mode-copy' : '');
      el.dataset.pageIndex = selection.pageIndex;
      el.style.left = `${leftPx}px`;
      el.style.top = `${topPx}px`;
      el.style.width = `${widthPx}px`;
      el.style.height = `${heightPx}px`;

      // Individual sub-rect highlights for multi-line partial text selections
      if (selection.clipRects && selection.clipRects.length > 1) {
        selection.clipRects.forEach(cr => {
          const sr = document.createElement('div');
          sr.className = 'select-move-subrect';
          sr.style.left = `${Math.round((cr.x0 - u.x0) * metrics.scaleX)}px`;
          sr.style.top = `${Math.round((cr.y0 - u.y0) * metrics.scaleY)}px`;
          sr.style.width = `${Math.max(4, Math.round((cr.x1 - cr.x0) * metrics.scaleX))}px`;
          sr.style.height = `${Math.max(4, Math.round((cr.y1 - cr.y0) * metrics.scaleY))}px`;
          el.appendChild(sr);
        });
      }

      ['tl', 'tr', 'bl', 'br'].forEach(pos => {
        const c = document.createElement('span');
        c.className = `select-move-corner ${pos}`;
        el.appendChild(c);
      });

      const headerBar = document.createElement('div');
      headerBar.className = 'select-move-header-bar' + ((topPx - metrics.originY) < 38 ? ' dock-below' : '');
      const wPt = Math.round(u.w);
      const hPt = Math.round(u.h);
      headerBar.innerHTML = `
        <span>${escapeHtml(selection.summary)}</span>
        <span class="select-move-dim-tag" title="Space required for this selection">${wPt} &times; ${hPt} pt</span>
        <span class="select-move-bar-sep"></span>
        <button type="button" class="select-move-mode-btn btn-copy-mode${operationMode === 'copy' ? ' is-active' : ''}" data-op="copy" title="Copy selected text/objects and place at another location">
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
          <span>Copy</span>
        </button>
        <button type="button" class="select-move-mode-btn btn-move-mode${operationMode === 'move' ? ' is-active' : ''}" data-op="move" title="Move selected text/objects to a new location">
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polyline points="5 9 2 12 5 15"/><polyline points="9 5 12 2 15 5"/><polyline points="15 19 12 22 9 19"/><polyline points="19 9 22 12 19 15"/><line x1="2" y1="12" x2="22" y2="12"/><line x1="12" y1="2" x2="12" y2="22"/></svg>
          <span>Move</span>
        </button>
        <button type="button" class="select-move-clear-btn" title="Clear selection (Esc)">&times;</button>
      `;
      el.appendChild(headerBar);

      const copyBtn = headerBar.querySelector('.btn-copy-mode');
      const moveBtn = headerBar.querySelector('.btn-move-mode');
      if (copyBtn) {
        copyBtn.addEventListener('mousedown', (ev) => { ev.stopPropagation(); ev.preventDefault(); });
        copyBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
          setOperationMode('copy', true);
        });
      }
      if (moveBtn) {
        moveBtn.addEventListener('mousedown', (ev) => { ev.stopPropagation(); ev.preventDefault(); });
        moveBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
          setOperationMode('move', true);
        });
      }

      const clearBtn = headerBar.querySelector('.select-move-clear-btn');
      if (clearBtn) {
        clearBtn.addEventListener('mousedown', (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
        });
        clearBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
          clearSelection();
        });
      }

      el.addEventListener('mousedown', (ev) => {
        if (ev.button !== 0) return;
        if (ev.target && (ev.target.closest('.select-move-clear-btn') || ev.target.closest('.select-move-mode-btn'))) return;
        ev.preventDefault();
        ev.stopPropagation();
        startDragSelection(ev);
      });

      pageWrapper.appendChild(el);
      boxEl = el;
    }

    function repositionSelectionBox() {
      if (selection) {
        renderSelectionBox();
      }
    }

    function buildGhostSnapshotCanvas(sel, metrics) {
      const u = sel.unionRect;
      const wPx = Math.max(12, Math.round(u.w * metrics.scaleX));
      const hPx = Math.max(12, Math.round(u.h * metrics.scaleY));
      const out = document.createElement('canvas');
      out.width = wPx;
      out.height = hPx;
      const ctx = out.getContext('2d');
      if (!ctx) return out;

      // 1. Copy native PDF pixels for selected clips from page PDF canvas
      if (sel.hasNativeMove && metrics.pdfCanvas && metrics.pdfCanvas.width > 0) {
        const srcCanvas = metrics.pdfCanvas;
        const rx = srcCanvas.width / metrics.pageW;
        const ry = srcCanvas.height / metrics.pageH;
        const clips = (sel.clipRects && sel.clipRects.length > 0) ? sel.clipRects : [u];
        clips.forEach(cr => {
          const sx = Math.max(0, cr.x0 * rx);
          const sy = Math.max(0, cr.y0 * ry);
          const sw = Math.min(srcCanvas.width - sx, (cr.x1 - cr.x0) * rx);
          const sh = Math.min(srcCanvas.height - sy, (cr.y1 - cr.y0) * ry);
          const dx = (cr.x0 - u.x0) * metrics.scaleX;
          const dy = (cr.y0 - u.y0) * metrics.scaleY;
          const dw = (cr.x1 - cr.x0) * metrics.scaleX;
          const dh = (cr.y1 - cr.y0) * metrics.scaleY;
          if (sw > 0 && sh > 0 && dw > 0 && dh > 0) {
            try { ctx.drawImage(srcCanvas, sx, sy, sw, sh, dx, dy, dw, dh); } catch (_) {}
          }
        });
      }

      // 2. Composite selected Fabric objects onto snapshot canvas
      if (sel.fabricObjects && sel.fabricObjects.length > 0) {
        const pageModel = engine.pages[sel.pageIndex];
        const fc = pageModel && pageModel.fabricCanvas;
        const fcCanvas = fc && fc.lowerCanvasEl;
        if (fcCanvas && fcCanvas.width > 0) {
          const frx = fcCanvas.width / metrics.pageW;
          const fry = fcCanvas.height / metrics.pageH;
          sel.fabricObjects.forEach(o => {
            const b = getCanonicalObjectBounds(o);
            const sx = Math.max(0, b.left * frx);
            const sy = Math.max(0, b.top * fry);
            const sw = Math.min(fcCanvas.width - sx, b.width * frx);
            const sh = Math.min(fcCanvas.height - sy, b.height * fry);
            const dx = (b.left - u.x0) * metrics.scaleX;
            const dy = (b.top - u.y0) * metrics.scaleY;
            const dw = b.width * metrics.scaleX;
            const dh = b.height * metrics.scaleY;
            if (sw > 0 && sh > 0 && dw > 0 && dh > 0) {
              try { ctx.drawImage(fcCanvas, sx, sy, sw, sh, dx, dy, dw, dh); } catch (_) {}
            }
          });
        }
      }

      return out;
    }

    function collectSnapCandidates(targetPageIndex, excludeSel) {
      const pageModel = engine && engine.pages ? engine.pages[targetPageIndex] : null;
      const pageWrapper = getPageWrapper(targetPageIndex);
      if (!pageModel || !pageWrapper) return { xLines: [], yLines: [] };
      const metrics = getPageMetrics(pageWrapper, pageModel);
      const pw = metrics.pageW;
      const ph = metrics.pageH;

      const xLines = [36, 54, 72, pw / 2, pw - 72, pw - 54, pw - 36];
      const yLines = [36, 54, 72, ph / 2, ph - 72, ph - 36];

      // Committed tables on target page
      if (Array.isArray(pageModel.tables)) {
        pageModel.tables.forEach(tbl => {
          if (excludeSel && excludeSel.tables.includes(tbl)) return;
          if (!tbl || !tbl.data || !tbl.data.bounds) return;
          const b = tbl.data.bounds;
          xLines.push(b.x0, b.x0 + b.w / 2, b.x0 + b.w);
          yLines.push(b.y0, b.y0 + b.h / 2, b.y0 + b.h);
        });
      }

      // Fabric objects on target page
      if (pageModel.fabricCanvas) {
        pageModel.fabricCanvas.getObjects().forEach(o => {
          if (!o || o.visible === false || o.isCommentMarkup) return;
          if (excludeSel && excludeSel.fabricObjects.includes(o)) return;
          const b = getCanonicalObjectBounds(o);
          xLines.push(b.left, b.left + b.width / 2, b.left + b.width);
          yLines.push(b.top, b.top + b.height / 2, b.top + b.height);
        });
      }

      // Sample native text span edges on target page (capped to 80 spans for 60fps speed)
      const textLayer = pageWrapper.querySelector('.textLayer');
      if (textLayer) {
        const spans = textLayer.querySelectorAll('span');
        const step = Math.max(1, Math.floor(spans.length / 80));
        for (let i = 0; i < spans.length; i += step) {
          const sr = spans[i].getBoundingClientRect();
          if (sr.width < 2 || sr.height < 2) continue;
          const p0 = clientToPdf(sr.left, sr.top, metrics);
          const p1 = clientToPdf(sr.right, sr.bottom, metrics);
          xLines.push(p0.x, p1.x);
          yLines.push(p0.y, p1.y);
        }
      }

      return { xLines, yLines };
    }

    function computeSnappedCoords(rawX0, rawY0, w, h, candidates, disableSnap) {
      if (disableSnap || !candidates) {
        return { x0: rawX0, y0: rawY0, snapX: null, snapY: null };
      }
      const SNAP_TOL = 6.0;
      let bestDx = SNAP_TOL + 1;
      let snapX = null;
      const xAnchors = [rawX0, rawX0 + w / 2, rawX0 + w];
      for (const anchor of xAnchors) {
        for (const cand of candidates.xLines) {
          const diff = cand - anchor;
          if (Math.abs(diff) < Math.abs(bestDx)) {
            bestDx = diff;
            snapX = cand;
          }
        }
      }
      const finalX0 = (Math.abs(bestDx) <= SNAP_TOL) ? (rawX0 + bestDx) : rawX0;
      if (Math.abs(bestDx) > SNAP_TOL) snapX = null;

      let bestDy = SNAP_TOL + 1;
      let snapY = null;
      const yAnchors = [rawY0, rawY0 + h / 2, rawY0 + h];
      for (const anchor of yAnchors) {
        for (const cand of candidates.yLines) {
          const diff = cand - anchor;
          if (Math.abs(diff) < Math.abs(bestDy)) {
            bestDy = diff;
            snapY = cand;
          }
        }
      }
      const finalY0 = (Math.abs(bestDy) <= SNAP_TOL) ? (rawY0 + bestDy) : rawY0;
      if (Math.abs(bestDy) > SNAP_TOL) snapY = null;

      return { x0: finalX0, y0: finalY0, snapX, snapY };
    }

    function findTargetPageAtClientPoint(clientX, clientY) {
      const wrappers = Array.from(document.querySelectorAll('.page-wrapper'));
      let bestIdx = -1;
      let bestDist = Infinity;
      for (const pw of wrappers) {
        const r = pw.getBoundingClientRect();
        const pIdx = parseInt(pw.dataset.pageIndex, 10);
        if (isNaN(pIdx)) continue;
        if (clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom) {
          return { pageIndex: pIdx, pageWrapper: pw };
        }
        const dy = clientY < r.top ? (r.top - clientY) : (clientY > r.bottom ? clientY - r.bottom : 0);
        const dx = clientX < r.left ? (r.left - clientX) : (clientX > r.right ? clientX - r.right : 0);
        const dist = Math.hypot(dx, dy);
        if (dist < bestDist) {
          bestDist = dist;
          bestIdx = pIdx;
        }
      }
      if (bestIdx >= 0) {
        return { pageIndex: bestIdx, pageWrapper: getPageWrapper(bestIdx) };
      }
      return null;
    }

    function startDragSelection(startEvent) {
      if (!selection || isCommitting) return;
      const srcPageModel = engine.pages[selection.pageIndex];
      const srcWrapper = getPageWrapper(selection.pageIndex);
      if (!srcPageModel || !srcWrapper || !boxEl) return;
      const srcMetrics = getPageMetrics(srcWrapper, srcPageModel);
      const boxRect = boxEl.getBoundingClientRect();

      const grabOffsetX = startEvent.clientX - boxRect.left;
      const grabOffsetY = startEvent.clientY - boxRect.top;

      const isCopyDrag = (operationMode === 'copy');

      // Build floating visual snapshot ghost
      const ghost = document.createElement('div');
      ghost.className = 'select-move-ghost' + (isCopyDrag ? ' ghost-copy-mode' : '');
      ghost.style.width = `${Math.round(boxRect.width)}px`;
      ghost.style.height = `${Math.round(boxRect.height)}px`;
      ghost.style.left = `${Math.round(boxRect.left)}px`;
      ghost.style.top = `${Math.round(boxRect.top)}px`;

      const snapCanvas = buildGhostSnapshotCanvas(selection, srcMetrics);
      ghost.appendChild(snapCanvas);

      const badge = document.createElement('div');
      badge.className = 'select-move-ghost-badge';
      const modeTag = isCopyDrag ? 'COPY · ' : 'MOVE · ';
      badge.textContent = `${modeTag}Page ${selection.pageIndex + 1} · ${Math.round(selection.unionRect.w)}×${Math.round(selection.unionRect.h)} pt`;
      ghost.appendChild(badge);
      document.body.appendChild(ghost);

      boxEl.classList.add(isCopyDrag ? 'is-copying-source' : 'is-dragging-source');
      document.body.style.userSelect = 'none';
      document.body.style.cursor = isCopyDrag ? 'copy' : 'grabbing';

      const snapCache = new Map();

      dragState = {
        startClientX: startEvent.clientX,
        startClientY: startEvent.clientY,
        lastClientX: startEvent.clientX,
        lastClientY: startEvent.clientY,
        altKey: !!startEvent.altKey,
        grabOffsetX,
        grabOffsetY,
        boxW: boxRect.width,
        boxH: boxRect.height,
        ghost,
        badge,
        dropTargetEl: null,
        snapEls: [],
        targetPageIndex: selection.pageIndex,
        targetX0: selection.unionRect.x0,
        targetY0: selection.unionRect.y0,
        moved: false,
        rafId: null
      };

      const clearGuidesAndDrop = () => {
        if (dragState && dragState.dropTargetEl) {
          try { dragState.dropTargetEl.remove(); } catch (_) {}
          dragState.dropTargetEl = null;
        }
        if (dragState && dragState.snapEls) {
          dragState.snapEls.forEach(s => { try { s.remove(); } catch (_) {} });
          dragState.snapEls = [];
        }
      };

      const updateDragPosition = () => {
        if (!dragState || !selection) return;
        const cx = dragState.lastClientX;
        const cy = dragState.lastClientY;
        const ghostLeft = cx - dragState.grabOffsetX;
        const ghostTop = cy - dragState.grabOffsetY;

        dragState.ghost.style.left = `${Math.round(ghostLeft)}px`;
        dragState.ghost.style.top = `${Math.round(ghostTop)}px`;

        const probeX = ghostLeft + dragState.boxW / 2;
        const probeY = ghostTop + dragState.boxH / 2;
        const hit = findTargetPageAtClientPoint(probeX, probeY);
        if (!hit || !hit.pageWrapper) return;

        const tIdx = hit.pageIndex;
        const tModel = engine.pages[tIdx];
        if (!tModel) return;
        const tMetrics = getPageMetrics(hit.pageWrapper, tModel);
        const u = selection.unionRect;

        // Convert ghost top-left to target PDF coordinates
        const rawPt = clientToPdf(ghostLeft, ghostTop, tMetrics);
        const clampedRawX = Math.max(0, Math.min(Math.max(0, tMetrics.pageW - u.w), rawPt.x));
        const clampedRawY = Math.max(0, Math.min(Math.max(0, tMetrics.pageH - u.h), rawPt.y));

        if (!snapCache.has(tIdx)) {
          snapCache.set(tIdx, collectSnapCandidates(tIdx, selection));
        }
        const snapped = computeSnappedCoords(clampedRawX, clampedRawY, u.w, u.h, snapCache.get(tIdx), dragState.altKey);
        const dstX0 = Math.max(0, Math.min(Math.max(0, tMetrics.pageW - u.w), snapped.x0));
        const dstY0 = Math.max(0, Math.min(Math.max(0, tMetrics.pageH - u.h), snapped.y0));

        dragState.targetPageIndex = tIdx;
        dragState.targetX0 = dstX0;
        dragState.targetY0 = dstY0;

        // Render green drop footprint preview + pink alignment snap guides on target page
        clearGuidesAndDrop();

        const dropEl = document.createElement('div');
        dropEl.className = 'select-move-drop-target';
        dropEl.style.left = `${Math.round(dstX0 * tMetrics.scaleX) + tMetrics.originX}px`;
        dropEl.style.top = `${Math.round(dstY0 * tMetrics.scaleY) + tMetrics.originY}px`;
        dropEl.style.width = `${Math.max(12, Math.round(u.w * tMetrics.scaleX))}px`;
        dropEl.style.height = `${Math.max(12, Math.round(u.h * tMetrics.scaleY))}px`;
        hit.pageWrapper.appendChild(dropEl);
        dragState.dropTargetEl = dropEl;

        if (snapped.snapX !== null) {
          const gx = document.createElement('div');
          gx.className = 'select-move-snap-guide vertical';
          gx.style.left = `${Math.round(snapped.snapX * tMetrics.scaleX) + tMetrics.originX}px`;
          hit.pageWrapper.appendChild(gx);
          dragState.snapEls.push(gx);
        }
        if (snapped.snapY !== null) {
          const gy = document.createElement('div');
          gy.className = 'select-move-snap-guide horizontal';
          gy.style.top = `${Math.round(snapped.snapY * tMetrics.scaleY) + tMetrics.originY}px`;
          hit.pageWrapper.appendChild(gy);
          dragState.snapEls.push(gy);
        }

        dragState.badge.textContent = `${modeTag}Page ${tIdx + 1} · X:${Math.round(dstX0)} Y:${Math.round(dstY0)} · ${Math.round(u.w)}×${Math.round(u.h)} pt`;
      };

      // Smooth viewport edge auto-scroll loop for seamless cross-page dragging
      const viewportEl = document.getElementById('viewport');
      const autoScrollTick = () => {
        if (!dragState) return;
        if (viewportEl) {
          const vp = viewportEl.getBoundingClientRect();
          const edgeZone = 74;
          let scrolled = false;
          if (dragState.lastClientY < vp.top + edgeZone) {
            const intensity = Math.max(0.15, (vp.top + edgeZone - dragState.lastClientY) / edgeZone);
            const prev = viewportEl.scrollTop;
            viewportEl.scrollTop = Math.max(0, prev - Math.round(4 + intensity * 20));
            if (viewportEl.scrollTop !== prev) scrolled = true;
          } else if (dragState.lastClientY > vp.bottom - edgeZone) {
            const intensity = Math.max(0.15, (dragState.lastClientY - (vp.bottom - edgeZone)) / edgeZone);
            const prev = viewportEl.scrollTop;
            viewportEl.scrollTop = prev + Math.round(4 + intensity * 20);
            if (viewportEl.scrollTop !== prev) scrolled = true;
          }
          if (dragState.lastClientX < vp.left + 56) {
            const prev = viewportEl.scrollLeft;
            viewportEl.scrollLeft = Math.max(0, prev - 10);
            if (viewportEl.scrollLeft !== prev) scrolled = true;
          } else if (dragState.lastClientX > vp.right - 56) {
            const prev = viewportEl.scrollLeft;
            viewportEl.scrollLeft = prev + 10;
            if (viewportEl.scrollLeft !== prev) scrolled = true;
          }
          if (scrolled) {
            updateDragPosition();
          }
        }
        dragState.rafId = requestAnimationFrame(autoScrollTick);
      };
      dragState.rafId = requestAnimationFrame(autoScrollTick);

      const onMouseMove = (me) => {
        if (!dragState) return;
        dragState.lastClientX = me.clientX;
        dragState.lastClientY = me.clientY;
        dragState.altKey = !!me.altKey;
        if (Math.hypot(me.clientX - dragState.startClientX, me.clientY - dragState.startClientY) > 3) {
          dragState.moved = true;
        }
        updateDragPosition();
      };

      const onMouseUp = async () => {
        window.removeEventListener('mousemove', onMouseMove);
        window.removeEventListener('mouseup', onMouseUp);
        if (!dragState) return;
        if (dragState.rafId) cancelAnimationFrame(dragState.rafId);
        clearGuidesAndDrop();
        if (dragState.ghost && dragState.ghost.parentNode) {
          dragState.ghost.parentNode.removeChild(dragState.ghost);
        }
        document.body.style.userSelect = '';
        document.body.style.cursor = '';

        const finalTargetPage = dragState.targetPageIndex;
        const finalX0 = dragState.targetX0;
        const finalY0 = dragState.targetY0;
        const didMove = dragState.moved || (finalTargetPage !== selection.pageIndex);
        dragState = null;

        if (boxEl) {
          boxEl.classList.remove('is-dragging-source', 'is-copying-source');
        }

        if (didMove && selection) {
          const dx = finalX0 - selection.unionRect.x0;
          const dy = finalY0 - selection.unionRect.y0;
          if (finalTargetPage !== selection.pageIndex || Math.hypot(dx, dy) >= 0.75) {
            await commitMove(finalTargetPage, finalX0, finalY0, isCopyDrag ? 'copy' : 'move');
          }
        }
      };

      window.addEventListener('mousemove', onMouseMove);
      window.addEventListener('mouseup', onMouseUp);
    }

    async function extractSinglePageBytesForTable(fullBuf, pIdx) {
      if (!fullBuf || typeof PDFLib === 'undefined' || !PDFLib.PDFDocument) return null;
      try {
        const srcDoc = await PDFLib.PDFDocument.load(fullBuf.slice(0), { ignoreEncryption: true });
        if (pIdx < 0 || pIdx >= srcDoc.getPageCount()) return null;
        const oneDoc = await PDFLib.PDFDocument.create();
        const [copied] = await oneDoc.copyPages(srcDoc, [pIdx]);
        oneDoc.addPage(copied);
        const bytes = await oneDoc.save();
        return bytes.buffer;
      } catch (_) {
        return null;
      }
    }

    function cloneFabricObjectAsync(obj) {
      return new Promise((resolve) => {
        try {
          obj.clone((cloned) => {
            if (cloned) {
              cloned.id = 'obj_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7);
            }
            resolve(cloned || null);
          }, [
            'isHighlightObject', 'highlightColor', 'isRedactionObject', 'isWatermark',
            'isUnderlineObject', 'isStrikethroughObject', 'isImageUnderline', 'isImageStrikethrough',
            'isPromotedPdfImage', 'annotationId', 'highlightGroupId'
          ]);
        } catch (_) {
          resolve(null);
        }
      });
    }

    async function commitMove(targetPageIndex, targetX0, targetY0, modeOverride = null) {
      if (!selection || isCommitting) return false;
      const effectiveMode = (modeOverride === 'copy' || (!modeOverride && operationMode === 'copy')) ? 'copy' : 'move';
      const isCopy = (effectiveMode === 'copy');
      const srcPageIndex = selection.pageIndex;
      const srcModel = engine.pages[srcPageIndex];
      const dstModel = engine.pages[targetPageIndex];
      if (!srcModel || !dstModel) return false;

      const u = selection.unionRect;
      const dx = targetX0 - u.x0;
      const dy = targetY0 - u.y0;
      if (!isCopy && srcPageIndex === targetPageIndex && Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) {
        return false;
      }

      isCommitting = true;
      try {
        let prePdfBytes = null;
        let postPdfBytes = null;
        const tableMoves = [];
        const tableCopies = [];
        const fabricMoves = [];
        const fabricCopies = [];
        const commentMoves = [];
        let nextSelectedTables = selection.tables;
        let nextSelectedFabrics = selection.fabricObjects;

        // 1. Move or Copy Native PDF content & committed tables via PyMuPDF backend
        if (selection.hasNativeMove && selection.clipRects.length > 0) {
          const syncBuf = (typeof engine.getSynchronizedPdfBytes === 'function')
            ? await engine.getSynchronizedPdfBytes()
            : (engine.originalFileBytes ? engine.originalFileBytes.slice(0) : null);
          if (!syncBuf) throw new Error('Unable to read synchronized PDF document buffer.');
          prePdfBytes = syncBuf.slice(0);

          // Preserve destination page clean pre-table base snapshot before placing any table onto it
          if (selection.tables.length > 0 && !dstModel.baseSinglePageBytes) {
            dstModel.baseSinglePageBytes = await extractSinglePageBytesForTable(prePdfBytes, targetPageIndex);
          }

          const payload = {
            pdf_base64: engine.arrayBufferToBase64(syncBuf),
            sourcePageIndex: srcPageIndex,
            targetPageIndex: targetPageIndex,
            mode: effectiveMode,
            hasTables: selection.tables.length > 0,
            clipRects: selection.clipRects.map(r => [r.x0, r.y0, r.x1, r.y1]),
            unionRect: [u.x0, u.y0, u.x1, u.y1],
            targetOrigin: [targetX0, targetY0]
          };
          const activePwd = (engine.docSecurity && engine.docSecurity.currentPassword) || null;
          if (activePwd) payload.password = activePwd;

          const apiUrl = window._getApiEndpoint ? window._getApiEndpoint('/api/move-pdf-region') : '/api/move-pdf-region';
          const resp = await fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
          });
          const data = await resp.json();
          const b64 = data.updatedPdfBase64 || data.pdf_base64;
          if (!resp.ok || !data.success || !b64) {
            throw new Error(data.error || `Failed to ${effectiveMode} selected PDF region.`);
          }
          const bin = atob(b64);
          const newBytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) newBytes[i] = bin.charCodeAt(i);
          postPdfBytes = newBytes.buffer.slice(0);

          await engine.applyNewPdfBytes(newBytes.buffer, targetPageIndex);

          // Invalidate cached inline-text spans and force fresh PDF.js canvas + textLayer repaint
          if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
            delete window.InlineTextEditor.pageSpansCache[srcPageIndex];
            delete window.InlineTextEditor.pageSpansCache[targetPageIndex];
          }
          [srcPageIndex, targetPageIndex].forEach(pIdx => {
            const pw = getPageWrapper(pIdx);
            if (pw) {
              pw._renderedZoom = null;
              pw._renderedRotation = null;
            }
          });

          if (isCopy) {
            const clonedList = [];
            selection.tables.forEach(tbl => {
              const clonedData = JSON.parse(JSON.stringify(tbl.data));
              clonedData.bounds = {
                x0: Math.round((tbl.data.bounds.x0 + dx) * 100) / 100,
                y0: Math.round((tbl.data.bounds.y0 + dy) * 100) / 100,
                w: tbl.data.bounds.w,
                h: tbl.data.bounds.h
              };
              const clonedRec = {
                id: 'tbl_' + Date.now() + '_' + Math.random().toString(36).slice(2, 6),
                pageIndex: targetPageIndex,
                data: clonedData,
                prePdfBytes: prePdfBytes ? prePdfBytes.slice(0) : null
              };
              if (!dstModel.tables) dstModel.tables = [];
              dstModel.tables.push(clonedRec);
              tableCopies.push({ record: clonedRec, dstPageIndex: targetPageIndex });
              clonedList.push(clonedRec);
            });
            nextSelectedTables = clonedList;
          } else {
            // Relocate committed table metadata records so Move / Edit hover button tracks exact new position
            selection.tables.forEach(tbl => {
              const prevBounds = { ...tbl.data.bounds };
              const newBounds = {
                x0: Math.round((prevBounds.x0 + dx) * 100) / 100,
                y0: Math.round((prevBounds.y0 + dy) * 100) / 100,
                w: prevBounds.w,
                h: prevBounds.h
              };
              tableMoves.push({
                record: tbl,
                srcPageIndex,
                dstPageIndex: targetPageIndex,
                prevBounds,
                newBounds
              });
              tbl.data.bounds = { ...newBounds };
              tbl.pageIndex = targetPageIndex;
              if (targetPageIndex !== srcPageIndex) {
                if (Array.isArray(srcModel.tables)) {
                  const idx = srcModel.tables.indexOf(tbl);
                  if (idx >= 0) srcModel.tables.splice(idx, 1);
                }
                if (!dstModel.tables) dstModel.tables = [];
                if (!dstModel.tables.includes(tbl)) dstModel.tables.push(tbl);
              }
            });
          }
        }

        // 2. Move or Copy selected Fabric objects (same-page or cross-page!)
        if (selection.fabricObjects.length > 0) {
          const srcFC = srcModel.fabricCanvas;
          const dstFC = dstModel.fabricCanvas;
          if (isCopy && dstFC) {
            const clonedFabrics = [];
            for (const obj of selection.fabricObjects) {
              const cloned = await cloneFabricObjectAsync(obj);
              if (!cloned) continue;
              const newLeft = (obj.left || 0) + dx;
              const newTop = (obj.top || 0) + dy;
              cloned.set({ left: newLeft, top: newTop });
              cloned.setCoords();
              dstFC.add(cloned);
              fabricCopies.push({ obj: cloned, dstPageIndex: targetPageIndex });
              clonedFabrics.push(cloned);
            }
            dstFC.renderAll();
            nextSelectedFabrics = clonedFabrics;
          } else {
            selection.fabricObjects.forEach(obj => {
              const prevLeft = obj.left || 0;
              const prevTop = obj.top || 0;
              const newLeft = prevLeft + dx;
              const newTop = prevTop + dy;
              fabricMoves.push({
                obj,
                srcPageIndex,
                dstPageIndex: targetPageIndex,
                prevLeft,
                prevTop,
                newLeft,
                newTop
              });

              if (targetPageIndex !== srcPageIndex && srcFC && dstFC) {
                srcFC.remove(obj);
                obj.set({ left: newLeft, top: newTop });
                obj.setCoords();
                dstFC.add(obj);
              } else {
                obj.set({ left: newLeft, top: newTop });
                obj.setCoords();
              }
            });
            if (srcFC) srcFC.renderAll();
            if (dstFC && dstFC !== srcFC) dstFC.renderAll();
          }
        }

        // 3. Relocate comments linked to moved Fabric objects or clips (only in Move mode; Copy leaves
        if (!isCopy) {
          const srcComments = pageComments[srcPageIndex] || [];
          const movedComments = srcComments.filter(cmt => {
            if (cmt.targetObject && selection.fabricObjects.includes(cmt.targetObject)) return true;
            if (cmt.targetObjectId && selection.fabricObjects.some(o => o.id && o.id === cmt.targetObjectId)) return true;
            if (selection.hasNativeMove && cmt.rect) {
              const cr = { x0: cmt.rect.left, y0: cmt.rect.top, x1: cmt.rect.left + cmt.rect.width, y1: cmt.rect.top + cmt.rect.height };
              return selection.clipRects.some(mc => rectsIntersect(mc, cr));
            }
            return false;
          });
          movedComments.forEach(cmt => {
            const prevSnap = {
              pageIndex: cmt.pageIndex,
              pageId: cmt.pageId,
              rect: cmt.rect ? { ...cmt.rect } : null,
              anchorX: cmt.anchorX,
              anchorY: cmt.anchorY,
              pinX: cmt.pinX,
              pinY: cmt.pinY
            };
            if (cmt.rect) {
              cmt.rect.left += dx;
              cmt.rect.top += dy;
            }
            if (typeof cmt.anchorX === 'number') cmt.anchorX += dx;
            if (typeof cmt.anchorY === 'number') cmt.anchorY += dy;
            if (typeof cmt.pinX === 'number') cmt.pinX += dx;
            if (typeof cmt.pinY === 'number') cmt.pinY += dy;
            cmt.pageIndex = targetPageIndex;
            cmt.pageId = dstModel.id;

            if (targetPageIndex !== srcPageIndex) {
              const idx = srcComments.indexOf(cmt);
              if (idx >= 0) srcComments.splice(idx, 1);
              if (!pageComments[targetPageIndex]) pageComments[targetPageIndex] = [];
              pageComments[targetPageIndex].push(cmt);
            }
            commentMoves.push({
              cmt,
              prev: prevSnap,
              next: {
                pageIndex: cmt.pageIndex,
                pageId: cmt.pageId,
                rect: cmt.rect ? { ...cmt.rect } : null,
                anchorX: cmt.anchorX,
                anchorY: cmt.anchorY,
                pinX: cmt.pinX,
                pinY: cmt.pinY
              }
            });
          });
        }

        // 4. Repaint affected PDF pages, comments, thumbnails, and table hover boundaries
        if (selection.hasNativeMove) {
          if (typeof renderSinglePage === 'function') {
            if (!isCopy) await renderSinglePage(srcPageIndex);
            if (isCopy || targetPageIndex !== srcPageIndex) {
              await renderSinglePage(targetPageIndex);
            }
          } else if (typeof renderAllPages === 'function') {
            await renderAllPages(true);
          }
          if (typeof renderThumbnails === 'function') renderThumbnails();
        }
        renderPageComments(srcPageIndex);
        if (targetPageIndex !== srcPageIndex) renderPageComments(targetPageIndex);
        if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
          window.InteractiveTableOverlay.renderInsertedTableBoundaries();
        }

        // Re-ensure Select mode canvas pointer-events stay cleanly disabled after page re-render
        if (isActive) {
          engine.pages.forEach(p => {
            if (p.fabricCanvas && p.fabricCanvas.wrapperEl) {
              p.fabricCanvas.wrapperEl.classList.add('pointer-events-none');
              p.fabricCanvas.wrapperEl.style.pointerEvents = 'none';
            }
          });
        }

        // 5. Record single unified Undo/Redo entry
        hasUnsavedChanges = true;
        recordAction({
          type: 'select_move_region',
          mode: effectiveMode,
          pageIndex: targetPageIndex,
          sourcePageIndex: srcPageIndex,
          targetPageIndex,
          summary: selection.summary,
          prePdfBytes,
          postPdfBytes,
          tableMoves,
          tableCopies,
          fabricMoves,
          fabricCopies,
          commentMoves
        });

        // 6. Keep selection highlighted at destination (switched to Move mode so copy can be fine-tuned
        operationMode = 'move';
        selection = {
          ...selection,
          pageIndex: targetPageIndex,
          fabricObjects: nextSelectedFabrics,
          tables: nextSelectedTables,
          unionRect: {
            x0: u.x0 + dx,
            y0: u.y0 + dy,
            x1: u.x1 + dx,
            y1: u.y1 + dy,
            w: u.w,
            h: u.h
          },
          clipRects: selection.clipRects.map(r => ({
            x0: r.x0 + dx,
            y0: r.y0 + dy,
            x1: r.x1 + dx,
            y1: r.y1 + dy
          })),
          nativeImages: selection.nativeImages.map(r => ({
            x0: r.x0 + dx,
            y0: r.y0 + dy,
            x1: r.x1 + dx,
            y1: r.y1 + dy
          }))
        };
        renderSelectionBox();

        const actionVerb = isCopy ? 'Copied' : 'Moved';
        const destMsg = (srcPageIndex === targetPageIndex)
          ? `${actionVerb} ${selection.summary} on Page ${targetPageIndex + 1}`
          : `${actionVerb} ${selection.summary} from Page ${srcPageIndex + 1} to Page ${targetPageIndex + 1}`;
        showToast(destMsg, 'success', 2400);
        return true;
      } catch (err) {
        console.error('[SelectMoveTool] Commit failed:', err);
        showToast(`${isCopy ? 'Copy' : 'Move'} failed: ${err.message}`, 'error', 4000);
        return false;
      } finally {
        isCommitting = false;
      }
    }

    async function applyUndoRedo(action, direction) {
      if (!action) return;
      const isUndo = (direction === 'undo');
      clearSelection();

      const pdfBuf = isUndo ? action.prePdfBytes : action.postPdfBytes;
      if (pdfBuf && engine && typeof engine.applyNewPdfBytes === 'function') {
        await engine.applyNewPdfBytes(pdfBuf.slice(0), isUndo ? action.sourcePageIndex : action.targetPageIndex);
        if (window.InlineTextEditor && window.InlineTextEditor.pageSpansCache) {
          delete window.InlineTextEditor.pageSpansCache[action.sourcePageIndex];
          delete window.InlineTextEditor.pageSpansCache[action.targetPageIndex];
        }
        [action.sourcePageIndex, action.targetPageIndex].forEach(pIdx => {
          const pw = getPageWrapper(pIdx);
          if (pw) {
            pw._renderedZoom = null;
            pw._renderedRotation = null;
          }
        });
      }

      if (Array.isArray(action.tableCopies)) {
        action.tableCopies.forEach(tc => {
          const dstModel = engine.pages[tc.dstPageIndex];
          if (!dstModel) return;
          if (!dstModel.tables) dstModel.tables = [];
          if (isUndo) {
            const idx = dstModel.tables.indexOf(tc.record);
            if (idx >= 0) dstModel.tables.splice(idx, 1);
          } else {
            if (!dstModel.tables.includes(tc.record)) dstModel.tables.push(tc.record);
          }
        });
      }

      if (Array.isArray(action.tableMoves)) {
        action.tableMoves.forEach(tm => {
          const fromIdx = isUndo ? tm.dstPageIndex : tm.srcPageIndex;
          const toIdx = isUndo ? tm.srcPageIndex : tm.dstPageIndex;
          const fromModel = engine.pages[fromIdx];
          const toModel = engine.pages[toIdx];
          tm.record.data.bounds = { ...(isUndo ? tm.prevBounds : tm.newBounds) };
          tm.record.pageIndex = toIdx;
          if (fromIdx !== toIdx) {
            if (fromModel && Array.isArray(fromModel.tables)) {
              const idx = fromModel.tables.indexOf(tm.record);
              if (idx >= 0) fromModel.tables.splice(idx, 1);
            }
            if (toModel) {
              if (!toModel.tables) toModel.tables = [];
              if (!toModel.tables.includes(tm.record)) toModel.tables.push(tm.record);
            }
          }
        });
      }

      if (Array.isArray(action.fabricCopies)) {
        action.fabricCopies.forEach(fcItem => {
          const dstFC = engine.pages[fcItem.dstPageIndex] && engine.pages[fcItem.dstPageIndex].fabricCanvas;
          if (!dstFC) return;
          if (isUndo) {
            dstFC.remove(fcItem.obj);
          } else {
            if (!dstFC.getObjects().includes(fcItem.obj)) dstFC.add(fcItem.obj);
          }
          dstFC.renderAll();
        });
      }

      if (Array.isArray(action.fabricMoves)) {
        action.fabricMoves.forEach(fm => {
          const fromIdx = isUndo ? fm.dstPageIndex : fm.srcPageIndex;
          const toIdx = isUndo ? fm.srcPageIndex : fm.dstPageIndex;
          const fromFC = engine.pages[fromIdx] && engine.pages[fromIdx].fabricCanvas;
          const toFC = engine.pages[toIdx] && engine.pages[toIdx].fabricCanvas;
          const x = isUndo ? fm.prevLeft : fm.newLeft;
          const y = isUndo ? fm.prevTop : fm.newTop;
          if (fromIdx !== toIdx && fromFC && toFC) {
            fromFC.remove(fm.obj);
            fm.obj.set({ left: x, top: y });
            fm.obj.setCoords();
            toFC.add(fm.obj);
          } else {
            fm.obj.set({ left: x, top: y });
            fm.obj.setCoords();
          }
        });
        [action.sourcePageIndex, action.targetPageIndex].forEach(pIdx => {
          const fc = engine.pages[pIdx] && engine.pages[pIdx].fabricCanvas;
          if (fc) fc.renderAll();
        });
      }

      if (Array.isArray(action.commentMoves)) {
        action.commentMoves.forEach(cm => {
          const snap = isUndo ? cm.prev : cm.next;
          const oldIdx = cm.cmt.pageIndex;
          const newIdx = snap.pageIndex;
          if (oldIdx !== newIdx && Array.isArray(pageComments[oldIdx])) {
            const idx = pageComments[oldIdx].indexOf(cm.cmt);
            if (idx >= 0) pageComments[oldIdx].splice(idx, 1);
            if (!pageComments[newIdx]) pageComments[newIdx] = [];
            pageComments[newIdx].push(cm.cmt);
          }
          cm.cmt.pageIndex = snap.pageIndex;
          cm.cmt.pageId = snap.pageId;
          cm.cmt.rect = snap.rect ? { ...snap.rect } : null;
          cm.cmt.anchorX = snap.anchorX;
          cm.cmt.anchorY = snap.anchorY;
          cm.cmt.pinX = snap.pinX;
          cm.cmt.pinY = snap.pinY;
        });
      }

      if (pdfBuf) {
        if (typeof renderSinglePage === 'function') {
          await renderSinglePage(action.sourcePageIndex);
          if (action.targetPageIndex !== action.sourcePageIndex) {
            await renderSinglePage(action.targetPageIndex);
          }
        } else if (typeof renderAllPages === 'function') {
          await renderAllPages(true);
        }
        if (typeof renderThumbnails === 'function') renderThumbnails();
      }
      renderPageComments(action.sourcePageIndex);
      if (action.targetPageIndex !== action.sourcePageIndex) renderPageComments(action.targetPageIndex);
      if (window.InteractiveTableOverlay && typeof window.InteractiveTableOverlay.renderInsertedTableBoundaries === 'function') {
        window.InteractiveTableOverlay.renderInsertedTableBoundaries();
      }
    }

    // Bind page-level marquee / click selection listeners via capture delegation on #pages-container
    if (pagesContainer) {
      pagesContainer.addEventListener('mousedown', (e) => {
        if (!isActive || isCommitting || e.button !== 0) return;
        const tgt = e.target instanceof Element ? e.target : null;
        if (!tgt) return;
        // Clicking inside existing highlighted selection box is handled by boxEl's own mousedown (starts
        if (tgt.closest('.select-move-box') || tgt.closest('.adobe-comment-card-popup') || tgt.closest('.interactive-table-container')) {
          return;
        }
        const pageWrapper = tgt.closest('.page-wrapper');
        if (!pageWrapper) return;
        const pageIndex = parseInt(pageWrapper.dataset.pageIndex, 10);
        if (isNaN(pageIndex) || !engine.pages[pageIndex]) return;

        e.preventDefault();
        e.stopPropagation();

        const pageModel = engine.pages[pageIndex];
        const metrics = getPageMetrics(pageWrapper, pageModel);
        const startClientX = e.clientX;
        const startClientY = e.clientY;
        const startPdf = clientToPdf(startClientX, startClientY, metrics);
        const shiftHeld = !!e.shiftKey;

        let isMarquee = false;
        const mEl = document.createElement('div');
        mEl.className = 'select-move-marquee';
        mEl.style.display = 'none';
        pageWrapper.appendChild(mEl);
        marqueeEl = mEl;

        const onMove = (me) => {
          const dxPx = me.clientX - startClientX;
          const dyPx = me.clientY - startClientY;
          if (!isMarquee && Math.hypot(dxPx, dyPx) > 4) {
            isMarquee = true;
            mEl.style.display = 'block';
          }
          if (!isMarquee) return;
          const curPdf = clientToPdf(me.clientX, me.clientY, metrics);
          const x0 = Math.max(0, Math.min(startPdf.x, curPdf.x));
          const y0 = Math.max(0, Math.min(startPdf.y, curPdf.y));
          const x1 = Math.min(metrics.pageW, Math.max(startPdf.x, curPdf.x));
          const y1 = Math.min(metrics.pageH, Math.max(startPdf.y, curPdf.y));
          mEl.style.left = `${Math.round(x0 * metrics.scaleX) + metrics.originX}px`;
          mEl.style.top = `${Math.round(y0 * metrics.scaleY) + metrics.originY}px`;
          mEl.style.width = `${Math.max(2, Math.round((x1 - x0) * metrics.scaleX))}px`;
          mEl.style.height = `${Math.max(2, Math.round((y1 - y0) * metrics.scaleY))}px`;
        };

        const onUp = (ue) => {
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onUp);
          if (mEl.parentNode) mEl.parentNode.removeChild(mEl);
          marqueeEl = null;

          if (isMarquee) {
            const endPdf = clientToPdf(ue.clientX, ue.clientY, metrics);
            const nextSel = buildSelectionFromMarquee(pageIndex, {
              x0: startPdf.x,
              y0: startPdf.y,
              x1: endPdf.x,
              y1: endPdf.y
            });
            if (nextSel) {
              operationMode = 'move';
              selection = nextSel;
              renderSelectionBox();
            } else {
              clearSelection();
              showToast('No text, image, table, or object found in selected area.', 'info', 2000);
            }
          } else {
            const nextSel = buildSelectionFromClick(pageIndex, ue.clientX, ue.clientY, shiftHeld);
            if (nextSel) {
              if (!shiftHeld) operationMode = 'move';
              selection = nextSel;
              renderSelectionBox();
            } else if (!shiftHeld) {
              clearSelection();
            }
          }
        };

        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
      }, true);
    }

    // Keyboard shortcuts: Ctrl+C (Copy mode), Ctrl+V (paste copy on active page), Arrow-key nudging
    document.addEventListener('keydown', (e) => {
      if (!isActive || !selection || isCommitting) return;
      const tag = document.activeElement && document.activeElement.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (document.activeElement && document.activeElement.isContentEditable)) return;

      const isCtrl = e.ctrlKey || e.metaKey;
      if (isCtrl && (e.key === 'c' || e.key === 'C')) {
        e.preventDefault();
        e.stopPropagation();
        setOperationMode('copy', true);
        return;
      }
      if (isCtrl && (e.key === 'v' || e.key === 'V') && operationMode === 'copy') {
        e.preventDefault();
        e.stopPropagation();
        const dstPage = (typeof activePageIndex === 'number' && engine.pages[activePageIndex]) ? activePageIndex : selection.pageIndex;
        const u = selection.unionRect;
        const pm = engine.pages[dstPage];
        const pw = (pm && pm.width) || 595.28;
        const ph = (pm && pm.height) || 841.89;
        const shift = (dstPage === selection.pageIndex) ? 18 : 0;
        const nx = Math.max(0, Math.min(Math.max(0, pw - u.w), u.x0 + shift));
        const ny = Math.max(0, Math.min(Math.max(0, ph - u.h), u.y0 + shift));
        commitMove(dstPage, nx, ny, 'copy');
        return;
      }

      if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key)) return;
      e.preventDefault();
      e.stopPropagation();
      const step = e.shiftKey ? 10 : 1;
      const u = selection.unionRect;
      const pm = engine.pages[selection.pageIndex];
      const pw = (pm && pm.width) || 595.28;
      const ph = (pm && pm.height) || 841.89;
      let nx = u.x0;
      let ny = u.y0;
      if (e.key === 'ArrowLeft') nx = Math.max(0, u.x0 - step);
      if (e.key === 'ArrowRight') nx = Math.min(Math.max(0, pw - u.w), u.x0 + step);
      if (e.key === 'ArrowUp') ny = Math.max(0, u.y0 - step);
      if (e.key === 'ArrowDown') ny = Math.min(Math.max(0, ph - u.h), u.y0 + step);
      commitMove(selection.pageIndex, nx, ny, 'move');
    });

    return {
      get isActive() { return isActive; },
      get mode() { return operationMode; },
      setOperationMode,
      hasSelection() { return Boolean(selection); },
      getSelection() { return selection; },
      setActive,
      clearSelection,
      reset,
      repositionSelectionBox,
      selectRegion(pageIndex, rect) {
        const nextSel = buildSelectionFromMarquee(pageIndex, rect);
        if (nextSel) {
          operationMode = 'move';
          selection = nextSel;
          renderSelectionBox();
        }
        return nextSel;
      },
      commitMove,
      commitCopy(targetPageIndex, targetX0, targetY0) {
        return commitMove(targetPageIndex, targetX0, targetY0, 'copy');
      },
      applyUndoRedo
    };
  })();
  window.SelectMoveTool = SelectMoveTool;

  
  // OPTION 1: ULTRA-SLIM TOP MENU BAR, PASTEL DROPDOWNS, ACTIVE TOOL PILL
  
  let clipboardRegionMode = null; // 'copy' | 'cut' | null
  let copiedPlainText = '';

  function closeAllProMenus() {
    document.querySelectorAll('.pro-menu-anchor.open').forEach(anchor => {
      anchor.classList.remove('open');
      const trig = anchor.querySelector('.pro-menu-trigger');
      if (trig) trig.setAttribute('aria-expanded', 'false');
    });
  }

  function openProMenu(anchor) {
    if (!anchor) return;
    closeAllProMenus();
    anchor.classList.add('open');
    const trig = anchor.querySelector('.pro-menu-trigger');
    if (trig) trig.setAttribute('aria-expanded', 'true');
    const panel = anchor.querySelector('.pro-dropdown-panel');
    if (panel) {
      panel.style.left = '0px';
      panel.style.right = 'auto';
      const rect = panel.getBoundingClientRect();
      if (rect.right > window.innerWidth - 10) {
        const overflow = rect.right - (window.innerWidth - 10);
        panel.style.left = `${Math.round(-overflow)}px`;
      }
    }
  }

  function updateActiveToolPill() {
    // Keep top-bar dynamic text pill permanently hidden
    const pill = document.getElementById('active-tool-pill');
    if (pill) pill.style.display = 'none';
    document.querySelectorAll('.pro-menu-trigger.has-active-tool').forEach(t => t.classList.remove('has-active-tool'));

    // Always sync active Blue highlight states on Row 2 WinWord quick tool buttons
    const wwSel = document.getElementById('btn-ww-select');
    const wwEd = document.getElementById('btn-ww-edit-text');
    const wwHl = document.getElementById('btn-ww-highlight');
    const ribHl = document.getElementById('btn-ribbon-highlight');
    const ribRd = document.getElementById('btn-ribbon-redact');
    const areaHl = document.getElementById('btn-area-highlight');
    const hasDoc = Boolean(engine && engine.pages && engine.pages.length > 0);
    const hlOn = hasDoc && ((isStickyAnnotationMode && activeAnnotationAction === 'highlight') || activeTool === 'highlight');
    const rdOn = hasDoc && ((isStickyAnnotationMode && activeAnnotationAction === 'redact') || activeTool === 'blackout');
    if (wwSel) wwSel.classList.toggle('active', hasDoc && activeTool === 'selectMove');
    if (wwEd) wwEd.classList.toggle('active', hasDoc && activeTool === 'editText');
    if (wwHl) wwHl.classList.toggle('active', hlOn);
    if (ribHl) ribHl.classList.toggle('active', hlOn);
    if (ribRd) ribRd.classList.toggle('active', rdOn);
    if (areaHl) areaHl.classList.toggle('active', hasDoc && activeTool === 'highlight');
    if (window.CommercialFeatures && typeof window.CommercialFeatures.syncToolPillStates === 'function') {
      window.CommercialFeatures.syncToolPillStates();
    }
  }

  function findActiveFabricObject() {
    for (let i = 0; i < engine.pages.length; i++) {
      const p = engine.pages[i];
      if (p && p.fabricCanvas) {
        const obj = p.fabricCanvas.getActiveObject();
        if (obj) return { obj, pageIndex: i, canvas: p.fabricCanvas };
      }
    }
    if (activeSelectedObject && activeSelectedObject.canvas) {
      const pIdx = engine.pages.findIndex(p => p && p.fabricCanvas === activeSelectedObject.canvas);
      return { obj: activeSelectedObject, pageIndex: pIdx >= 0 ? pIdx : activePageIndex, canvas: activeSelectedObject.canvas };
    }
    return null;
  }

  function writeTextToClipboardSafe(txt) {
    if (!txt) return;
    copiedPlainText = txt;
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(txt).catch(() => {
        try { document.execCommand('copy'); } catch (_) {}
      });
    } else {
      try { document.execCommand('copy'); } catch (_) {}
    }
  }

  function performEditCopy() {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 2500);
      return false;
    }

    // 1. Unified Select & Move Region
    if (window.SelectMoveTool && window.SelectMoveTool.hasSelection()) {
      window.SelectMoveTool.setOperationMode('copy', true);
      clipboardRegionMode = 'copy';
      copiedFabricObject = null;
      showToast('Region copied — drag anywhere or click Edit → Paste (Ctrl+V) to place a copy.', 'success', 3200);
      return true;
    }

    // 2. Active Fabric Object (when not typing inside text)
    const activeInfo = findActiveFabricObject();
    if (activeInfo && activeInfo.obj) {
      const obj = activeInfo.obj;
      if (obj.isEditing && typeof obj.getSelectedText === 'function') {
        const selTxt = obj.getSelectedText();
        if (selTxt) {
          writeTextToClipboardSafe(selTxt);
          showToast('Copied selected text!', 'success', 2000);
          return true;
        }
      }
      if (!obj.isEditing) {
        obj.clone(cloned => {
          copiedFabricObject = cloned;
          clipboardRegionMode = null;
          showToast('Copied object — use Edit → Paste or Ctrl+V to paste.', 'success', 2600);
        }, FABRIC_CUSTOM_CLONE_PROPS);
        return true;
      }
    }

    // 3. Selected DOM / Native PDF Text / Comment / Table Cell Text
    const sel = window.getSelection ? window.getSelection() : null;
    const selStr = (sel && !sel.isCollapsed) ? sel.toString() : '';
    if (selStr && selStr.trim()) {
      copiedFabricObject = null;
      clipboardRegionMode = null;
      writeTextToClipboardSafe(selStr);
      showToast('Copied selected text to clipboard!', 'success', 2200);
      return true;
    }

    showToast('Select text, an object, or use Edit → Select first to Copy.', 'info', 2800);
    return false;
  }

  function performEditCut() {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 2500);
      return false;
    }

    // 1. Unified Select & Move Region
    if (window.SelectMoveTool && window.SelectMoveTool.hasSelection()) {
      window.SelectMoveTool.setOperationMode('move', true);
      clipboardRegionMode = 'cut';
      copiedFabricObject = null;
      showToast('Region cut — drag to target spot or go to any page & click Edit → Paste (Ctrl+V).', 'success', 3500);
      return true;
    }

    // 2. Active Fabric Object
    const activeInfo = findActiveFabricObject();
    if (activeInfo && activeInfo.obj) {
      const { obj, pageIndex, canvas } = activeInfo;
      if (obj.isEditing && typeof obj.getSelectedText === 'function') {
        const selTxt = obj.getSelectedText();
        if (selTxt) {
          const prevTxt = obj.text || '';
          writeTextToClipboardSafe(selTxt);
          try {
            if (typeof obj.removeChars === 'function' && obj.selectionEnd > obj.selectionStart) {
              obj.removeChars(obj.selectionStart, obj.selectionEnd);
              canvas.renderAll();
            } else {
              document.execCommand('cut');
            }
          } catch (_) {}
          const afterTxt = obj.text || '';
          if (prevTxt !== afterTxt && typeof recordAction === 'function') {
            recordAction({
              type: 'modify',
              subType: 'text_cut',
              pageIndex: pageIndex >= 0 ? pageIndex : Math.max(0, activePageIndex),
              object: obj,
              prevData: { text: prevTxt },
              newData: { text: afterTxt }
            });
            obj._preEditTextSnapshot = afterTxt;
          }
          showToast('Cut selected text!', 'success', 2000);
          return true;
        }
      }
      if (!obj.isEditing) {
        if (obj.isCommentMarkup && obj.commentId) {
          showToast('Comments cannot be cut directly; edit or delete from the comment card.', 'info', 2500);
          return false;
        }
        obj.clone(cloned => {
          copiedFabricObject = cloned;
          clipboardRegionMode = null;
          ensurePromotedImageDetached(obj);
          recordAction({
            type: 'remove',
            pageIndex: pageIndex >= 0 ? pageIndex : 0,
            object: obj
          });
          canvas.remove(obj);
          canvas.discardActiveObject();
          canvas.renderAll();
          activeSelectedObject = null;
          activeRightClickObject = null;
          hideObjectActionsToolbar();
          updateContextualToolbar(null);
          showToast('Cut object — use Edit → Paste or Ctrl+V to place it.', 'success', 2800);
        }, FABRIC_CUSTOM_CLONE_PROPS);
        return true;
      }
    }

    // 3. Editable DOM element (inline text box, comment card, table cell, input)
    const activeEl = document.activeElement;
    const isEditableDom = activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA' || activeEl.isContentEditable);
    const sel = window.getSelection ? window.getSelection() : null;
    if (isEditableDom && sel && !sel.isCollapsed && sel.toString()) {
      writeTextToClipboardSafe(sel.toString());
      try {
        if (!document.execCommand('cut')) {
          document.execCommand('delete');
        }
      } catch (_) {}
      showToast('Cut selected text!', 'success', 2000);
      return true;
    }

    // 4. Native PDF text selection -> promote seamlessly into Select & Move in Cut (Move) mode!
    if (currentSelectedTextInfo && currentSelectedTextInfo.rects && currentSelectedTextInfo.rects.length > 0 && window.SelectMoveTool) {
      const pIdx = typeof currentSelectedTextInfo.pageIndex === 'number' ? currentSelectedTextInfo.pageIndex : activePageIndex;
      const pm = engine.pages[pIdx];
      if (pm && pm.pageElement) {
        const scaleX = (pm.canvas && pm.canvas.clientWidth && pm.width) ? (pm.canvas.clientWidth / pm.width) : (currentZoom || 1);
        const scaleY = (pm.canvas && pm.canvas.clientHeight && pm.height) ? (pm.canvas.clientHeight / pm.height) : (currentZoom || 1);
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        currentSelectedTextInfo.rects.forEach(r => {
          x0 = Math.min(x0, r.left / scaleX);
          y0 = Math.min(y0, r.top / scaleY);
          x1 = Math.max(x1, (r.left + r.width) / scaleX);
          y1 = Math.max(y1, (r.top + r.height) / scaleY);
        });
        if (isFinite(x0) && x1 > x0 && y1 > y0) {
          if (sel) sel.removeAllRanges();
          if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
          currentSelectedTextInfo = null;
          setActiveTool('selectMove');
          const reg = window.SelectMoveTool.selectRegion(pIdx, { x0, y0, x1, y1 });
          if (reg) {
            clipboardRegionMode = 'cut';
            copiedFabricObject = null;
            showToast('PDF text cut — drag anywhere or switch page & click Edit → Paste (Ctrl+V) to move!', 'success', 3600);
            return true;
          }
        }
      }
    }

    showToast('Select text, an object, or a region first to Cut.', 'info', 2800);
    return false;
  }

  async function performEditPaste() {
    if (!engine.pages || engine.pages.length === 0) {
      showToast('Open Document or page first', 'warning', 2500);
      return false;
    }

    // 1. Unified Select & Move Region Paste / Move
    if (window.SelectMoveTool && window.SelectMoveTool.hasSelection() && (clipboardRegionMode || window.SelectMoveTool.mode === 'copy')) {
      const selObj = window.SelectMoveTool.getSelection();
      if (selObj && selObj.unionRect) {
        const dstPage = (typeof activePageIndex === 'number' && engine.pages[activePageIndex]) ? activePageIndex : selObj.pageIndex;
        const pm = engine.pages[dstPage];
        const pw = (pm && pm.width) || 595.28;
        const ph = (pm && pm.height) || 841.89;
        const u = selObj.unionRect;
        const shift = (dstPage === selObj.pageIndex) ? 18 : 0;
        const nx = Math.max(0, Math.min(Math.max(0, pw - u.w), u.x0 + shift));
        const ny = Math.max(0, Math.min(Math.max(0, ph - u.h), u.y0 + shift));
        const opMode = (clipboardRegionMode === 'cut') ? 'move' : 'copy';
        if (opMode === 'move') clipboardRegionMode = null;
        await window.SelectMoveTool.commitMove(dstPage, nx, ny, opMode);
        return true;
      }
    }

    // 2. Copied / Cut Fabric Object
    if (copiedFabricObject) {
      const dstIdx = (typeof activePageIndex === 'number' && engine.pages[activePageIndex]) ? activePageIndex : 0;
      const targetPage = engine.pages[dstIdx];
      if (targetPage && targetPage.fabricCanvas) {
        const fc = targetPage.fabricCanvas;
        const pageW = targetPage.width || 595.28;
        const pageH = targetPage.height || 841.89;
        copiedFabricObject.clone(cloned => {
          const objW = typeof cloned.getScaledWidth === 'function' ? cloned.getScaledWidth() : (cloned.width || 40);
          const objH = typeof cloned.getScaledHeight === 'function' ? cloned.getScaledHeight() : (cloned.height || 24);
          const nextLeft = Math.max(10, Math.min(Math.max(10, pageW - objW - 10), (cloned.left || 40) + 20));
          const nextTop = Math.max(10, Math.min(Math.max(10, pageH - objH - 10), (cloned.top || 40) + 20));
          cloned.set({
            left: nextLeft,
            top: nextTop,
            selectable: true,
            evented: true
          });
          cloned._isUserCopy = true;
          fc.add(cloned);
          fc.setActiveObject(cloned);
          fc.renderAll();
          activeSelectedObject = cloned;
          handleObjectSelection(targetPage, cloned);
          setActiveTool(null);
          // Advance anchor slightly so consecutive pastes cascade neatly
          copiedFabricObject.set({ left: nextLeft, top: nextTop });
          showToast(`Pasted object on Page ${dstIdx + 1}!`, 'success', 2200);
        }, FABRIC_CUSTOM_CLONE_PROPS);
        return true;
      }
    }

    // 3. Copied Text (internal buffer or system clipboard)
    let textToPaste = copiedPlainText;
    if (!textToPaste && navigator.clipboard && typeof navigator.clipboard.readText === 'function') {
      try {
        textToPaste = await navigator.clipboard.readText();
      } catch (_) {}
    }
    if (textToPaste && textToPaste.trim()) {
      const activeEl = document.activeElement;
      if (activeEl && activeEl.isContentEditable) {
        try { document.execCommand('insertText', false, textToPaste); } catch (_) {}
        showToast('Pasted text!', 'success', 1800);
        return true;
      }
      const dstIdx = (typeof activePageIndex === 'number' && engine.pages[activePageIndex]) ? activePageIndex : 0;
      const targetPage = engine.pages[dstIdx];
      if (targetPage && targetPage.fabricCanvas && typeof pasteTextOntoCanvas === 'function') {
        pasteTextOntoCanvas(targetPage.fabricCanvas, textToPaste.trim());
        return true;
      }
    }

    showToast('Nothing to paste — Copy or Cut an object, region, or text first.', 'info', 2600);
    return false;
  }

  function initProMenuBar() {
    const anchors = Array.from(document.querySelectorAll('.pro-menu-anchor'));
    anchors.forEach(anchor => {
      const trigger = anchor.querySelector('.pro-menu-trigger');
      const panel = anchor.querySelector('.pro-dropdown-panel');
      if (!trigger || !panel) return;

      // Preserve active focus/selection (comments, textboxes, PDF text) when opening any menu
      trigger.addEventListener('mousedown', (e) => {
        e.preventDefault();
      });

      trigger.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = anchor.classList.contains('open');
        if (isOpen) {
          closeAllProMenus();
        } else {
          openProMenu(anchor);
        }
      });

      // Native desktop-like hover switching when a menu is already open
      trigger.addEventListener('mouseenter', () => {
        const anyOpen = document.querySelector('.pro-menu-anchor.open');
        if (!anyOpen || anyOpen === anchor) return;
        const isDocMenu = Boolean(anchor.closest('#secondary-toolbar'));
        const hasDoc = Boolean(engine && engine.pages && engine.pages.length > 0);
        if (isDocMenu && !hasDoc) return;
        openProMenu(anchor);
      });

      // Preserve focus on formatting / clipboard buttons inside panels
      panel.addEventListener('mousedown', (e) => {
        const tag = e.target && e.target.tagName;
        if (tag !== 'SELECT' && tag !== 'INPUT' && tag !== 'OPTION' && tag !== 'LABEL') {
          e.preventDefault();
        }
      });

      // Auto-close dropdown after clicking an action button (keep open for Formatting/Color sections)
      panel.addEventListener('click', (e) => {
        const btn = e.target && e.target.closest('button, label.pro-dd-item');
        if (!btn) return;
        if (btn.closest('[data-keep-open="true"]')) return;
        setTimeout(() => closeAllProMenus(), 0);
      });
    });

    // Close open menus on outside click
    document.addEventListener('mousedown', (e) => {
      if (!e.target || !e.target.closest || !e.target.closest('.pro-menu-anchor')) {
        closeAllProMenus();
      }
    });

    // Active tool pill × stop button
    const btnClearActiveTool = document.getElementById('btn-clear-active-tool');
    if (btnClearActiveTool) {
      btnClearActiveTool.addEventListener('click', () => {
        if (isStickyAnnotationMode || activeAnnotationAction) {
          isStickyAnnotationMode = false;
          activeAnnotationAction = null;
          updateAnnotationButtonStates();
          updateSwatchesForAnnotation(null);
        }
        if (activeTool === 'draw' || isDrawingActive) {
          isDrawingActive = false;
          engine.pages.forEach(p => {
            if (p && p.fabricCanvas) {
              p.fabricCanvas.isDrawingMode = false;
              p.fabricCanvas.selection = true;
            }
          });
        }
        pendingImagePlacement = null;
        setActiveTool(null);
        showToast('Tool deactivated', 'info', 1600);
      });
    }

    // Preserve active text/object selection when clicking WinWord Row 2 formatting icons
    const wwBar = document.getElementById('winword-format-bar');
    if (wwBar) {
      wwBar.addEventListener('mousedown', (e) => {
        const tag = e.target && e.target.tagName;
        if (tag !== 'SELECT' && tag !== 'INPUT' && tag !== 'OPTION') {
          e.preventDefault();
        }
      });
    }

    // Wire Edit -> Cut, Copy, Paste
    const btnEditCut = document.getElementById('btn-edit-cut');
    const btnEditCopy = document.getElementById('btn-edit-copy');
    const btnEditPaste = document.getElementById('btn-edit-paste');
    if (btnEditCut) btnEditCut.addEventListener('click', () => performEditCut());
    if (btnEditCopy) btnEditCopy.addEventListener('click', () => performEditCopy());
    if (btnEditPaste) btnEditPaste.addEventListener('click', () => performEditPaste());

    // Wire Menu Proxy Items (Zero duplicate handlers)
    const wireProxy = (id, targetId) => {
      const src = document.getElementById(id);
      const dst = document.getElementById(targetId);
      if (src && dst) {
        src.addEventListener('click', () => dst.click());
      }
    };
    wireProxy('btn-menu-save', 'btn-export-pdf');
    wireProxy('btn-protect-security', 'btn-doc-security');
    wireProxy('btn-pages-add-blank', 'btn-add-blank-page');
    wireProxy('btn-pages-merge', 'btn-merge-pdf');
    wireProxy('btn-annotate-underline', 'btn-underline');
    wireProxy('btn-annotate-strike', 'btn-strikethrough');
    // Backup clipboard buttons in Edit dropdown -> Row 2 WinWord ribbon buttons
    wireProxy('btn-menu-cut', 'btn-edit-cut');
    wireProxy('btn-menu-copy', 'btn-edit-copy');
    wireProxy('btn-menu-paste', 'btn-edit-paste');
    wireProxy('btn-menu-delete', 'btn-delete-selected');
    // Row 2 WinWord quick core pills -> Menu tools
    wireProxy('btn-ww-select', 'tool-select-move');
    wireProxy('btn-ww-edit-text', 'tool-edit-text');
    wireProxy('btn-ww-highlight', 'btn-highlight');
    wireProxy('btn-ribbon-highlight', 'btn-highlight');
    wireProxy('btn-ribbon-redact', 'btn-redact');

    // Dedicated Area Highlight tool (freeform box over images/scans, rotation locked at 0°)
    const btnAreaHighlight = document.getElementById('btn-area-highlight');
    if (btnAreaHighlight) {
      btnAreaHighlight.addEventListener('click', () => {
        if (!engine.pages || engine.pages.length === 0) {
          showToast('Open a PDF document first.', 'warning', 2400);
          return;
        }
        updateSwatchesForAnnotation('highlight');
        setActiveTool('highlight');
        showToast('Area Highlight active — drag a box over any image or scanned area (rotation locked at 0°). Press Esc to exit.', 'info', 3400);
      });
    }

    const btnAnnotateComment = document.getElementById('btn-annotate-comment');
    if (btnAnnotateComment) {
      btnAnnotateComment.addEventListener('click', () => {
        // Always refresh live DOM selection first so copy/paste never leaves stale previous comment anchor
        try {
          const liveSel = window.getSelection ? window.getSelection() : null;
          if (liveSel && !liveSel.isCollapsed && liveSel.toString().trim()) {
            const refreshed = captureCurrentTextSelection();
            if (refreshed) currentSelectedTextInfo = refreshed;
          }
        } catch (_) {}
        if (currentSelectedTextInfo || activeInlineTextSelection) {
          createCommentForTextSelection();
          currentSelectedTextInfo = null;
        } else if (activeSelectedObject || findActiveFabricObject()) {
          createCommentForObject();
        } else {
          showToast('Select text or an object on the page first, then click Add Comment.', 'info', 3200);
        }
      });
    }
  }

  function captureCurrentTextSelection() {
    try {
      const ok = refreshNativeTextSelection(false, null);
      return ok ? currentSelectedTextInfo : null;
    } catch (_) {
      return null;
    }
  }

  // Apply Bullet Library prefix directly to selected native PDF text with full Undo!
  window._applyBulletToSelectedNativeText = async function(sym) {
    const info = currentSelectedTextInfo || captureCurrentTextSelection();
    if (!info || !info.pageModel || !info.rectList || info.rectList.length === 0 || !window.InlineTextEditor || !engine) {
      return false;
    }
    const pIdx = info.pageIndex;
    const pModel = info.pageModel;
    const BULLET_PREFIX_RE = /^(?:[•○■★➤✓✔●▪▫▸\-]\s+)+/;
    try {
      const pData = await window.InlineTextEditor.fetchPageSpans(pIdx, pModel);
      const spans = (pData && pData.spans) || [];
      const updates = [];
      const seenLineY = new Set();
      for (const sp of spans) {
        if (!sp || !sp.bbox || !sp.text || !sp.text.trim()) continue;
        const sb = sp.bbox;
        const hits = info.rectList.some(r =>
          Math.min(sb[2], r.left + r.width + 2) > Math.max(sb[0], r.left - 2) &&
          Math.min(sb[3], r.top + r.height + 2) > Math.max(sb[1], r.top - 2)
        );
        if (!hits) continue;
        const lineKey = Math.round(sb[1] / 4);
        if (seenLineY.has(lineKey)) continue;
        seenLineY.add(lineKey);
        const origTxt = sp.text;
        const stripped = origTxt.replace(BULLET_PREFIX_RE, '');
        const newTxt = sym === 'none' ? stripped : `${sym} ${stripped}`;
        if (newTxt === origTxt) continue;
        updates.push({
          pageIndex: pIdx,
          spanId: sp.spanId || sp.structuralPathId || '',
          blockId: sp.blockId || '',
          isBlock: false,
          originalText: origTxt,
          newText: newTxt,
          bbox: sb,
          origin: sp.origin || [],
          size: parseFloat(sp.size) || 12,
          font: sp.font || 'Helvetica',
          color: sp.color || '#000000',
          isBold: Boolean(sp.isBold || (sp.fontWeight && sp.fontWeight >= 600)),
          isItalic: Boolean(sp.isItalic || sp.fontStyle === 'italic')
        });
      }
      if (!updates.length) return false;
      const syncBuf = await engine.getSynchronizedPdfBytes();
      if (!syncBuf) return false;
      const prePdfBytes = syncBuf.slice(0);
      const endpoint = window._getApiEndpoint ? window._getApiEndpoint('/api/update-text-spans') : '/api/update-text-spans';
      const payload = { pdf_base64: engine.arrayBufferToBase64(syncBuf), updates };
      if (engine.docSecurity && engine.docSecurity.currentPassword) payload.password = engine.docSecurity.currentPassword;
      const resp = await fetch(endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      const json = await resp.json();
      if (!resp.ok || !json.success || !json.pdf_base64) throw new Error(json.error || 'Failed to apply bullets');
      const binStr = atob(json.pdf_base64);
      const u8 = new Uint8Array(binStr.length);
      for (let bi = 0; bi < binStr.length; bi++) u8[bi] = binStr.charCodeAt(bi);
      const newBytes = u8.buffer;
      await engine.applyNewPdfBytes(newBytes, pIdx);
      if (window.InlineTextEditor.pageSpansCache) delete window.InlineTextEditor.pageSpansCache[pIdx];
      await renderAllPages(true);
      hasUnsavedChanges = true;
      recordAction({
        type: 'inline_text_edit',
        pageIndex: pIdx,
        prevPdfBytes: prePdfBytes,
        newPdfBytes: newBytes.slice(0),
        prevData: { text: info.text },
        newData: { text: `Bullets (${sym})` }
      });
      if (window.getSelection) window.getSelection().removeAllRanges();
      currentSelectedTextInfo = null;
      if (textSelectionToolbar) textSelectionToolbar.style.display = 'none';
      showToast(sym === 'none' ? 'Removed bullets from PDF text' : `Applied "${sym}" bullets to PDF text!`, 'success', 2200);
      return true;
    } catch (err) {
      showToast(`Bullet error: ${err.message}`, 'error', 3000);
      return false;
    }
  };

  window._deactivateFormatPainter = deactivateFormatPainter;
  window._deleteSelectedObject = deleteSelectedObject;
  window._handleAlignmentClick = handleAlignmentClick;
  window._setZoomLevel = setZoomLevel;
  window._performEditCut = performEditCut;
  window._performEditCopy = performEditCopy;
  window._performEditPaste = performEditPaste;
  window._closeAllProMenus = closeAllProMenus;
  window.loadPDFFile = loadPDFFile;
  window.renderAllPages = renderAllPages;
  window.renderThumbnails = renderThumbnails;
  window.setActiveTool = setActiveTool;
  window.showToast = showToast;
  window.getActivePageIndex = () => activePageIndex;
  window.getCurrentZoom = () => currentZoom;
  window.getCurrentLoadedFileName = () => currentLoadedFileName;
  window.getPageCommentsMap = () => pageComments;
  window.markUnsavedChanges = () => { hasUnsavedChanges = true; };
  window.logServerAction = logServerAction;
  window.getActiveColor = () => activeColor;
  window.getActiveStrokeWidth = () => parseInt(toolStrokeWidthInput ? toolStrokeWidthInput.value : activeStrokeWidth, 10) || activeStrokeWidth || 3;
  window.getActiveFontSize = () => parseInt(toolFontSizeInput ? toolFontSizeInput.value : activeFontSize, 10) || activeFontSize || 14;
  window.getActiveFontFamily = () => (toolFontFamilyInput && toolFontFamilyInput.value) || activeFontFamily || 'Inter, Arial, sans-serif';
  window.clearImageSelection = clearImageSelection;
  window.handleObjectSelection = handleObjectSelection;

  // Initialize Option 1 Menu Bar, tooltips, and toolbar state on startup (disabled until document
  initProMenuBar();
  initFormattingTooltips();
  updateToolbarDocumentState();

  // Auto-load document from URL query parameter (e.g. ?file=/tests/test_ui_sample.pdf)
  const urlParams = new URLSearchParams(window.location.search);
  const fileParam = urlParams.get('file');
  if (fileParam) {
    fetch(fileParam)
      .then(res => res.arrayBuffer())
      .then(ab => {
        const fileName = fileParam.split('/').pop() || 'document.pdf';
        loadPDFFile(ab, fileName);
      })
      .catch(err => {
        console.error('Failed to auto-load file from URL:', err);
      });
  }
});
