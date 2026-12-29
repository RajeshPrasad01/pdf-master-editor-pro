/* ============================================================================
 * PDF Master Editor Pro — Shared Client Input Validator & XSS Sanitizer
 * Provides bottoms-up type, range, length, format, and script-injection guards
 * with immediate inline red error highlights across all modals & custom inputs.
 * ============================================================================ */
(function (global) {
  'use strict';

  const SCRIPT_INJECTION_RE = /<\s*\/?\s*(script|iframe|object|embed|svg|math|form|meta|link|base)\b|javascript\s*:|vbscript\s*:|data\s*:\s*text\/html|\bon[a-z]{2,20}\s*=/i;
  const CONTROL_CHARS_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;
  const SAFE_HTML_TAGS = new Set(['B', 'STRONG', 'I', 'EM', 'U', 'S', 'STRIKE', 'BR', 'P', 'DIV', 'SPAN', 'UL', 'OL', 'LI']);
  const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;
  const PAGE_RANGE_TOKEN_RE = /^(\d+|\d+\s*-\s*\d+)$/;
  const REDOS_NESTED_QUANTIFIER_RE = /\([^)]*[+*][^)]*\)\s*[+*{]/;

  function logSecurityOrValidation(action, details, level = 'WARN') {
    try {
      if (global.telemetryLogger && typeof global.telemetryLogger.log === 'function') {
        global.telemetryLogger.log(action, 'input-validator', details, level, {}, 'input-validator');
      }
    } catch (_) {}
  }

  function containsScriptPayload(value) {
    return SCRIPT_INJECTION_RE.test(String(value == null ? '' : value));
  }

  function sanitizeText(value, maxLen = 256) {
    let s = String(value == null ? '' : value).replace(CONTROL_CHARS_RE, '');
    s = s.replace(/<\s*script[^>]*>[\s\S]*?<\s*\/\s*script\s*>/gi, '');
    s = s.replace(/<\/?[^>]+(>|$)/g, '');
    s = s.replace(/javascript\s*:/gi, '').replace(/vbscript\s*:/gi, '');
    if (maxLen > 0 && s.length > maxLen) {
      s = s.slice(0, maxLen);
    }
    return s;
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function sanitizeRichHtml(rawHtml) {
    const src = String(rawHtml == null ? '' : rawHtml);
    if (!src) return '';
    try {
      const tpl = document.createElement('template');
      tpl.innerHTML = src;
      const walk = (node) => {
        const children = Array.from(node.childNodes);
        for (const child of children) {
          if (child.nodeType === Node.ELEMENT_NODE) {
            const tag = child.tagName.toUpperCase();
            if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'IFRAME' || tag === 'OBJECT' || tag === 'EMBED' || tag === 'SVG') {
              child.remove();
              continue;
            }
            if (!SAFE_HTML_TAGS.has(tag)) {
              const txt = document.createTextNode(child.textContent || '');
              child.replaceWith(txt);
              continue;
            }
            for (const attr of Array.from(child.attributes)) {
              const name = attr.name.toLowerCase();
              if (name === 'style') {
                const safeCss = [];
                const decls = String(attr.value || '').split(';');
                for (const d of decls) {
                  const parts = d.split(':');
                  if (parts.length !== 2) continue;
                  const prop = parts[0].trim().toLowerCase();
                  const val = parts[1].trim();
                  if (!val || /url\s*\(|expression\s*\(|javascript:/i.test(val)) continue;
                  if (['color', 'font-weight', 'font-style', 'text-decoration'].includes(prop)) {
                    safeCss.push(`${prop}:${val}`);
                  }
                }
                if (safeCss.length) child.setAttribute('style', safeCss.join(';'));
                else child.removeAttribute('style');
              } else {
                child.removeAttribute(attr.name);
              }
            }
            walk(child);
          } else if (child.nodeType === Node.COMMENT_NODE) {
            child.remove();
          }
        }
      };
      walk(tpl.content);
      return tpl.innerHTML;
    } catch (_) {
      return escapeHtml(sanitizeText(src, 4000));
    }
  }

  function isSafeUrl(url) {
    const raw = String(url == null ? '' : url).trim();
    if (!raw) return false;
    if (raw.startsWith('#')) return true;
    try {
      const parsed = new URL(raw, window.location.origin);
      return parsed.protocol === 'http:' || parsed.protocol === 'https:' || parsed.protocol === 'mailto:';
    } catch (_) {
      return false;
    }
  }

  function isSafeImageDataUrl(url) {
    const raw = String(url == null ? '' : url).trim();
    return /^data:image\/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=\s]+$/i.test(raw);
  }

  function getOrCreateErrorEl(el) {
    if (!el || !el.parentElement) return null;
    const errId = el.id ? `${el.id}__val_err` : null;
    let errEl = errId ? document.getElementById(errId) : el.parentElement.querySelector(':scope > .pdf-field-error');
    if (!errEl) {
      errEl = document.createElement('div');
      errEl.className = 'pdf-field-error';
      errEl.setAttribute('role', 'alert');
      if (errId) errEl.id = errId;
      el.insertAdjacentElement('afterend', errEl);
    }
    return errEl;
  }

  function markError(el, message) {
    if (!el) return false;
    el.classList.add('pdf-input-invalid');
    el.setAttribute('aria-invalid', 'true');
    const errEl = getOrCreateErrorEl(el);
    if (errEl) {
      errEl.textContent = message;
      errEl.style.display = 'block';
    }
    if (!el.dataset.valClearBound) {
      el.dataset.valClearBound = '1';
      el.addEventListener('input', () => clearError(el));
      el.addEventListener('change', () => clearError(el));
    }
    return false;
  }

  function clearError(el) {
    if (!el) return;
    el.classList.remove('pdf-input-invalid');
    el.removeAttribute('aria-invalid');
    const errId = el.id ? `${el.id}__val_err` : null;
    const errEl = errId ? document.getElementById(errId) : (el.parentElement && el.parentElement.querySelector(':scope > .pdf-field-error'));
    if (errEl) {
      errEl.textContent = '';
      errEl.style.display = 'none';
    }
  }

  function clearAllErrors(container) {
    const root = container || document;
    root.querySelectorAll('.pdf-input-invalid').forEach((el) => clearError(el));
  }

  function validatePageRange(el, totalPages, opts = {}) {
    if (!el) return { ok: true, pages: [] };
    clearError(el);
    const required = opts.required !== false;
    const maxLen = opts.maxLen || 120;
    const singlePageOnly = Boolean(opts.singlePageOnly || el.dataset?.singlePageOnly === 'true');
    const allowAll = !singlePageOnly && opts.allowAll !== false;
    const allowCurrent = !singlePageOnly && opts.allowCurrent !== false;
    const raw = String(el.value || '').trim();
    const maxPg = Math.max(1, parseInt(opts.maxPage || totalPages, 10) || 1);

    if (!raw) {
      if (required) {
        markError(el, singlePageOnly ? `Enter a single page number between 1 and ${maxPg}.` : 'Enter "All" or page numbers such as 1, 2, 3-5.');
        return { ok: false, error: 'Page range is required.' };
      }
      return { ok: true, pages: [] };
    }
    if (raw.length > maxLen) {
      markError(el, `Page range is too long (maximum ${maxLen} characters).`);
      return { ok: false, error: 'Page range exceeds max length.' };
    }
    if (containsScriptPayload(raw)) {
      logSecurityOrValidation('SECURITY_INPUT_BLOCKED', `Blocked script payload in page range field #${el.id || 'unknown'}`, 'SECURITY');
      markError(el, singlePageOnly ? 'Invalid characters detected. Enter a single page number only.' : 'Invalid characters detected. Use "All", numbers, commas, and hyphens only.');
      return { ok: false, error: 'Script payload blocked.' };
    }

    // ISS-038 #6e: Strict single page number only (no 'All', no ranges, no commas)
    if (singlePageOnly) {
      if (!/^\d+$/.test(raw)) {
        markError(el, `Enter a single page number only (1–${maxPg}). Ranges and "All" are not allowed here.`);
        return { ok: false, error: 'Single page number required.' };
      }
      const pg = parseInt(raw, 10);
      if (pg < 1 || pg > maxPg) {
        markError(el, `Page number must be between 1 and ${maxPg}.`);
        return { ok: false, error: `Page out of bounds (1-${maxPg}).` };
      }
      return { ok: true, pages: [pg], page: pg };
    }

    // ISS-037 #5: Allow 'All' (normalized to Title Case 'All') and 'Current' in all custom page-range inputs
    const lower = raw.toLowerCase();
    if (allowAll && lower === 'all') {
      if (raw !== 'All') el.value = 'All';
      return { ok: true, pages: Array.from({ length: maxPg }, (_, i) => i + 1), isAll: true };
    }
    if (allowCurrent && lower === 'current') {
      const activeIdx = (typeof global.getActivePageIndex === 'function' ? global.getActivePageIndex() : 0) || 0;
      const curPg = Math.max(1, Math.min(maxPg, activeIdx + 1));
      return { ok: true, pages: [curPg], isCurrent: true };
    }

    if (/[^0-9,\s;-]/.test(raw)) {
      markError(el, 'Use "All" or numbers, commas, and hyphens (e.g. All, 1, 3-5).');
      return { ok: false, error: 'Invalid characters in page range.' };
    }
    const parts = raw.split(/[,\s;]+/).filter(Boolean);
    const out = [];
    const seen = new Set();
    for (const part of parts) {
      if (!PAGE_RANGE_TOKEN_RE.test(part)) {
        markError(el, `Invalid range token "${part}". Use formats like 1, 2, 3-7.`);
        return { ok: false, error: `Invalid token: ${part}` };
      }
      if (part.includes('-')) {
        const [aStr, bStr] = part.split('-', 2);
        const a = parseInt(aStr.trim(), 10);
        const b = parseInt(bStr.trim(), 10);
        if (a < 1 || b < 1 || a > maxPg || b > maxPg) {
          markError(el, `Page numbers must be between 1 and ${maxPg} (got "${part}").`);
          return { ok: false, error: `Page out of range (1-${maxPg}).` };
        }
        if (Math.abs(b - a) > 2000) {
          markError(el, 'Page span is too large.');
          return { ok: false, error: 'Range span too large.' };
        }
        const step = a <= b ? 1 : -1;
        for (let pg = a; step > 0 ? pg <= b : pg >= b; pg += step) {
          if (!seen.has(pg)) {
            seen.add(pg);
            out.push(pg);
          }
        }
      } else {
        const pg = parseInt(part, 10);
        if (pg < 1 || pg > maxPg) {
          markError(el, `Page ${pg} is out of range (document has ${maxPg} page${maxPg === 1 ? '' : 's'}).`);
          return { ok: false, error: `Page ${pg} out of bounds.` };
        }
        if (!seen.has(pg)) {
          seen.add(pg);
          out.push(pg);
        }
      }
    }
    if (out.length === 0) {
      markError(el, `Enter valid page numbers between 1 and ${maxPg}.`);
      return { ok: false, error: 'No valid pages.' };
    }
    return { ok: true, pages: out };
  }

  function validateNumber(el, opts = {}) {
    if (!el) return { ok: true, value: opts.fallback ?? 0 };
    clearError(el);
    const label = opts.label || 'Value';
    const raw = String(el.value == null ? '' : el.value).trim();
    if (!raw) {
      if (opts.required !== false) {
        markError(el, `${label} is required.`);
        return { ok: false, error: `${label} is required.` };
      }
      return { ok: true, value: opts.fallback ?? 0 };
    }
    if (containsScriptPayload(raw)) {
      logSecurityOrValidation('SECURITY_INPUT_BLOCKED', `Blocked script payload in numeric field #${el.id || 'unknown'}`, 'SECURITY');
      markError(el, `${label} must be a valid number.`);
      return { ok: false, error: 'Script payload blocked.' };
    }
    const numRe = opts.integer ? /^-?\d+$/ : /^-?\d+(\.\d+)?$/;
    if (!numRe.test(raw)) {
      markError(el, `${label} must be ${opts.integer ? 'a whole number' : 'a valid number'} (no letters or symbols).`);
      return { ok: false, error: `${label} not numeric.` };
    }
    const num = opts.integer ? parseInt(raw, 10) : parseFloat(raw);
    if (!Number.isFinite(num)) {
      markError(el, `${label} is not a valid number.`);
      return { ok: false, error: 'Invalid number.' };
    }
    if (typeof opts.min === 'number' && num < opts.min) {
      markError(el, `${label} must be at least ${opts.min}.`);
      return { ok: false, error: `${label} below minimum.` };
    }
    if (typeof opts.max === 'number' && num > opts.max) {
      markError(el, `${label} must be at most ${opts.max}.`);
      return { ok: false, error: `${label} above maximum.` };
    }
    return { ok: true, value: num };
  }

  function validateText(el, opts = {}) {
    if (!el) return { ok: true, value: '' };
    clearError(el);
    const label = opts.label || 'Input';
    const raw = String(el.value == null ? '' : el.value);
    const trimmed = raw.trim();
    if (opts.required && !trimmed) {
      markError(el, `${label} cannot be empty.`);
      return { ok: false, error: `${label} required.` };
    }
    const maxLen = opts.maxLen || 200;
    if (trimmed.length > maxLen) {
      markError(el, `${label} is too long (maximum ${maxLen} characters).`);
      return { ok: false, error: `${label} exceeds max length.` };
    }
    if (opts.minLen && trimmed.length > 0 && trimmed.length < opts.minLen) {
      markError(el, `${label} must be at least ${opts.minLen} characters.`);
      return { ok: false, error: `${label} too short.` };
    }
    if (opts.disallowScripts !== false && containsScriptPayload(raw)) {
      logSecurityOrValidation('SECURITY_INPUT_BLOCKED', `Blocked unsafe script/HTML input in #${el.id || 'unknown'}`, 'SECURITY');
      markError(el, 'HTML tags or scripts are not permitted in this field.');
      return { ok: false, error: 'Unsafe script/HTML blocked.' };
    }
    if (opts.pattern && trimmed && !opts.pattern.test(trimmed)) {
      markError(el, opts.patternMsg || `${label} format is invalid.`);
      return { ok: false, error: `${label} pattern mismatch.` };
    }
    return { ok: true, value: trimmed };
  }

  function validateHexColor(el, label = 'Color hex') {
    if (!el) return { ok: true, value: '#000000' };
    clearError(el);
    const raw = String(el.value || '').trim();
    const withHash = raw.startsWith('#') ? raw : `#${raw}`;
    if (!HEX_COLOR_RE.test(withHash)) {
      markError(el, `${label} must be a 6-digit hex color like #2563EB.`);
      return { ok: false, error: 'Invalid hex color.' };
    }
    return { ok: true, value: withHash.toUpperCase() };
  }

  function validateRegexTerms(el, isRegexMode) {
    if (!el) return { ok: true, value: '' };
    clearError(el);
    const raw = String(el.value || '').trim();
    if (!raw) return { ok: true, value: '' };
    if (raw.length > 1000) {
      markError(el, 'Custom terms exceed maximum length (1000 characters).');
      return { ok: false, error: 'Terms too long.' };
    }
    if (containsScriptPayload(raw)) {
      logSecurityOrValidation('SECURITY_INPUT_BLOCKED', 'Blocked script payload in PII custom terms', 'SECURITY');
      markError(el, 'Script tags are not permitted.');
      return { ok: false, error: 'Script blocked.' };
    }
    const lines = raw.split(/[\r\n,]+/).map(s => s.trim()).filter(Boolean);
    if (lines.length > 25) {
      markError(el, 'Maximum 25 custom terms allowed at once.');
      return { ok: false, error: 'Too many terms.' };
    }
    if (isRegexMode) {
      for (const term of lines) {
        if (term.length > 120) {
          markError(el, 'Each regex pattern must be 120 characters or fewer.');
          return { ok: false, error: 'Regex too long.' };
        }
        if (REDOS_NESTED_QUANTIFIER_RE.test(term)) {
          markError(el, `Unsafe nested quantifier pattern blocked: "${term.slice(0, 32)}".`);
          return { ok: false, error: 'ReDoS pattern blocked.' };
        }
        try {
          new RegExp(term);
        } catch (err) {
          markError(el, `Invalid regex "${term.slice(0, 28)}": ${err.message}`);
          return { ok: false, error: 'Invalid regex.' };
        }
      }
    }
    return { ok: true, value: raw };
  }

  function getDocPageCount() {
    return (global.engine && Array.isArray(global.engine.pages) && global.engine.pages.length) || 1;
  }

  function isVisible(el) {
    if (!el) return false;
    return Boolean(el.offsetParent !== null || el.getClientRects().length > 0);
  }

  // Centralized capture-phase validator for primary modal action buttons across the app
  const ACTION_VALIDATORS = {
    'btn-apply-watermark': () => {
      const errs = [];
      const txt = document.getElementById('watermark-text-input');
      if (isVisible(txt) && !validateText(txt, { label: 'Watermark text', required: true, maxLen: 120 }).ok) errs.push(txt);
      const rng = document.getElementById('watermark-range-input');
      if (isVisible(rng) && !validatePageRange(rng, getDocPageCount(), { required: true }).ok) errs.push(rng);
      return errs;
    },
    'btn-apply-page-borders': () => {
      const errs = [];
      const w = document.getElementById('border-width-input');
      const m = document.getElementById('border-margin-input');
      const r = document.getElementById('border-page-range-input');
      if (isVisible(w) && !validateNumber(w, { label: 'Border width', min: 0.5, max: 36 }).ok) errs.push(w);
      if (isVisible(m) && !validateNumber(m, { label: 'Margin', min: 0, max: 144 }).ok) errs.push(m);
      if (isVisible(r) && !validatePageRange(r, getDocPageCount(), { required: true }).ok) errs.push(r);
      return errs;
    },
    'btn-apply-hf': () => {
      const errs = [];
      ['hf-top-left', 'hf-top-center', 'hf-top-right', 'hf-bottom-left', 'hf-bottom-center', 'hf-bottom-right', 'hf-bates-prefix'].forEach((id) => {
        const el = document.getElementById(id);
        if (isVisible(el) && !validateText(el, { label: 'Header/Footer field', required: false, maxLen: 120 }).ok) errs.push(el);
      });
      const st = document.getElementById('hf-bates-start');
      const fs = document.getElementById('hf-font-size');
      const rng = document.getElementById('hf-page-range');
      if (isVisible(st) && st.value.trim() && !validateNumber(st, { label: 'Bates start', min: 0, max: 9999999, integer: true }).ok) errs.push(st);
      if (isVisible(fs) && !validateNumber(fs, { label: 'Font size', min: 6, max: 72 }).ok) errs.push(fs);
      if (isVisible(rng) && rng.value.trim() && !validatePageRange(rng, getDocPageCount(), { required: false }).ok) errs.push(rng);
      return errs;
    },
    'btn-apply-bates': () => {
      const errs = [];
      const pref = document.getElementById('bates-prefix');
      const suff = document.getElementById('bates-suffix');
      const st = document.getElementById('bates-start-num');
      const dig = document.getElementById('bates-digits');
      const fs = document.getElementById('bates-font-size');
      const rng = document.getElementById('bates-page-range');
      if (isVisible(pref) && !validateText(pref, { label: 'Prefix', required: false, maxLen: 40 }).ok) errs.push(pref);
      if (isVisible(suff) && !validateText(suff, { label: 'Suffix', required: false, maxLen: 40 }).ok) errs.push(suff);
      if (isVisible(st) && !validateNumber(st, { label: 'Start number', min: 0, max: 9999999, integer: true }).ok) errs.push(st);
      if (isVisible(dig) && !validateNumber(dig, { label: 'Digits', min: 1, max: 12, integer: true }).ok) errs.push(dig);
      if (isVisible(fs) && !validateNumber(fs, { label: 'Font size', min: 6, max: 48 }).ok) errs.push(fs);
      if (isVisible(rng) && rng.value.trim() && !validatePageRange(rng, getDocPageCount(), { required: false }).ok) errs.push(rng);
      return errs;
    },
    'btn-apply-crop': () => {
      const errs = [];
      ['crop-m-top', 'crop-m-right', 'crop-m-bottom', 'crop-m-left'].forEach((id) => {
        const el = document.getElementById(id);
        if (isVisible(el) && !validateNumber(el, { label: 'Crop margin', min: 0, max: 300 }).ok) errs.push(el);
      });
      return errs;
    },
    'btn-run-split': () => {
      const errs = [];
      const rng = document.getElementById('split-page-range');
      const evN = document.getElementById('split-every-n');
      const maxMb = document.getElementById('split-max-mb');
      if (isVisible(rng) && !validatePageRange(rng, getDocPageCount(), { required: true }).ok) errs.push(rng);
      if (isVisible(evN) && !validateNumber(evN, { label: 'Pages per chunk', min: 1, max: Math.max(1, getDocPageCount()), integer: true }).ok) errs.push(evN);
      if (isVisible(maxMb) && !validateNumber(maxMb, { label: 'Max size (MB)', min: 0.2, max: 500 }).ok) errs.push(maxMb);
      return errs;
    },
    'btn-run-export-images': () => {
      const errs = [];
      const rng = document.getElementById('exp-img-range');
      if (isVisible(rng) && rng.value.trim() && !validatePageRange(rng, getDocPageCount(), { required: false }).ok) errs.push(rng);
      return errs;
    },
    'btn-confirm-export-range': () => {
      const errs = [];
      const rng = document.getElementById('exp-range-custom-input');
      if (isVisible(rng) && !validatePageRange(rng, getDocPageCount(), { required: true }).ok) errs.push(rng);
      return errs;
    },
    'btn-run-export-pptx': () => {
      const errs = [];
      const rng = document.getElementById('pptx-custom-range');
      if (isVisible(rng) && !validatePageRange(rng, getDocPageCount(), { required: true }).ok) errs.push(rng);
      return errs;
    },
    'btn-run-ocr': () => {
      const errs = [];
      const rng = document.getElementById('ocr-page-range');
      if (isVisible(rng) && !validatePageRange(rng, getDocPageCount(), { required: true }).ok) errs.push(rng);
      return errs;
    },
    'btn-apply-page-bg': () => {
      const errs = [];
      const hex = document.getElementById('page-bg-hex-input');
      const rng = document.getElementById('page-bg-range');
      if (isVisible(hex) && !validateHexColor(hex, 'Background color').ok) errs.push(hex);
      if (isVisible(rng) && !validatePageRange(rng, getDocPageCount(), { required: true }).ok) errs.push(rng);
      return errs;
    },
    'btn-pii-scan': () => {
      const errs = [];
      const terms = document.getElementById('pii-custom-terms');
      const isRe = Boolean(document.getElementById('pii-opt-regex')?.checked);
      const rng = document.getElementById('pii-page-range');
      if (isVisible(terms) && !validateRegexTerms(terms, isRe).ok) errs.push(terms);
      if (isVisible(rng) && rng.value.trim() && !validatePageRange(rng, getDocPageCount(), { required: false }).ok) errs.push(rng);
      return errs;
    },
    'btn-pii-apply': () => {
      const errs = [];
      const ov = document.getElementById('pii-overlay-text');
      if (isVisible(ov) && !validateText(ov, { label: 'Overlay label', required: false, maxLen: 48 }).ok) errs.push(ov);
      return errs;
    },
    'btn-adf-scan': () => {
      const errs = [];
      const rng = document.getElementById('adf-page-range');
      if (isVisible(rng) && rng.value.trim() && !validatePageRange(rng, getDocPageCount(), { required: false }).ok) errs.push(rng);
      return errs;
    },
    'btn-apply-link': () => {
      const errs = [];
      const uri = document.getElementById('link-uri-input');
      const pg = document.getElementById('link-page-input');
      if (isVisible(uri)) {
        const val = String(uri.value || '').trim();
        if (!val || !isSafeUrl(val)) {
          markError(uri, 'Enter a valid http://, https://, or mailto: URL (scripts blocked).');
          errs.push(uri);
        }
      }
      if (isVisible(pg) && !validateNumber(pg, { label: 'Target page', min: 1, max: getDocPageCount(), integer: true }).ok) errs.push(pg);
      return errs;
    },
    'btn-office-open-pdf': () => {
      const errs = [];
      const customRadio = document.querySelector('input[name="office-insert-mode"][value="custom"]');
      const customInp = document.getElementById('office-insert-custom-page');
      if (customRadio && customRadio.checked && isVisible(customInp)) {
        const maxInsertPg = getDocPageCount() + 1;
        if (!validatePageRange(customInp, maxInsertPg, { required: true, singlePageOnly: true, maxPage: maxInsertPg }).ok) {
          errs.push(customInp);
        }
      }
      return errs;
    },
    'btn-toc-confirm-insert': () => {
      const errs = [];
      const titleEl = document.getElementById('toc-insert-title');
      if (isVisible(titleEl) && !validateText(titleEl, { label: 'ToC Title', required: true, maxLen: 80 }).ok) errs.push(titleEl);
      const customRadio = document.querySelector('input[name="toc-insert-target"][value="custom"]');
      const customInp = document.getElementById('toc-insert-custom-page');
      if (customRadio && customRadio.checked && isVisible(customInp)) {
        const maxInsertPg = getDocPageCount() + 1;
        if (!validatePageRange(customInp, maxInsertPg, { required: true, singlePageOnly: true, maxPage: maxInsertPg }).ok) {
          errs.push(customInp);
        }
      }
      return errs;
    },
    'btn-cs-tg-generate': () => {
      const errs = [];
      const cn = document.getElementById('cs-tg-cn');
      const org = document.getElementById('cs-tg-org');
      const cc = document.getElementById('cs-tg-country');
      const em = document.getElementById('cs-tg-email');
      const pw = document.getElementById('cs-tg-pass');
      if (isVisible(cn) && !validateText(cn, { label: 'Common Name', required: true, maxLen: 80 }).ok) errs.push(cn);
      if (isVisible(org) && !validateText(org, { label: 'Organization', required: false, maxLen: 80 }).ok) errs.push(org);
      if (isVisible(cc) && !validateText(cc, { label: 'Country code', required: true, maxLen: 2, pattern: /^[A-Za-z]{2}$/, patternMsg: 'Use a 2-letter ISO country code (e.g. IN, US).' }).ok) errs.push(cc);
      if (isVisible(em) && em.value.trim() && !validateText(em, { label: 'Email', required: false, maxLen: 120, pattern: /^[^\s@]+@[^\s@]+\.[^\s@]+$/, patternMsg: 'Enter a valid email address.' }).ok) errs.push(em);
      if (isVisible(pw) && !validateText(pw, { label: 'Password', required: true, minLen: 4, maxLen: 64 }).ok) errs.push(pw);
      return errs;
    },
    'btn-cs-apply-sign': () => {
      const errs = [];
      const pg = document.getElementById('cs-sig-page');
      const rsn = document.getElementById('cs-reason');
      const loc = document.getElementById('cs-location');
      const cnt = document.getElementById('cs-contact');
      const tsa = document.getElementById('cs-tsa-custom-url');
      if (isVisible(pg) && !validateNumber(pg, { label: 'Signature page', min: 1, max: getDocPageCount(), integer: true }).ok) errs.push(pg);
      if (isVisible(rsn) && !validateText(rsn, { label: 'Reason', required: false, maxLen: 140 }).ok) errs.push(rsn);
      if (isVisible(loc) && !validateText(loc, { label: 'Location', required: false, maxLen: 120 }).ok) errs.push(loc);
      if (isVisible(cnt) && !validateText(cnt, { label: 'Contact', required: false, maxLen: 120 }).ok) errs.push(cnt);
      if (isVisible(tsa) && tsa.value.trim() && !isSafeUrl(tsa.value)) {
        markError(tsa, 'Enter a valid https:// TSA server URL.');
        errs.push(tsa);
      }
      return errs;
    },
    'btn-bookmark-add': () => {
      const errs = [];
      const inp = document.getElementById('bookmark-new-title-input');
      if (isVisible(inp) && !validateText(inp, { label: 'Bookmark title', required: true, maxLen: 140 }).ok) errs.push(inp);
      return errs;
    },
    'btn-opt2-color-apply': () => {
      const errs = [];
      const inp = document.getElementById('opt2-color-hex-input');
      if (isVisible(inp) && !validateHexColor(inp, 'Hex color').ok) errs.push(inp);
      return errs;
    }
  };

  function bindGlobalValidationGate() {
    document.addEventListener('click', (e) => {
      const btn = e.target && e.target.closest ? e.target.closest('button') : null;
      if (!btn || !btn.id || !ACTION_VALIDATORS[btn.id]) return;
      const invalidEls = ACTION_VALIDATORS[btn.id]() || [];
      if (invalidEls.length > 0) {
        e.preventDefault();
        e.stopImmediatePropagation();
        const first = invalidEls[0];
        try { first.focus(); } catch (_) {}
        if (typeof global.showToast === 'function') {
          global.showToast('Please fix the highlighted invalid input(s) before continuing.', 'error', 3600);
        }
        logSecurityOrValidation('INPUT_VALIDATION_FAILED', `Blocked #${btn.id} due to ${invalidEls.length} invalid field(s): ${invalidEls.map(x => x.id || x.name).join(', ')}`, 'WARN');
      }
    }, true);
  }

  document.addEventListener('DOMContentLoaded', bindGlobalValidationGate);

  global.PdfInputValidator = {
    containsScriptPayload,
    sanitizeText,
    escapeHtml,
    sanitizeRichHtml,
    isSafeUrl,
    isSafeImageDataUrl,
    markError,
    clearError,
    clearAllErrors,
    validatePageRange,
    validateNumber,
    validateText,
    validateHexColor,
    validateRegexTerms
  };
})(window);
