/* ============================================================================
 * PDF Master Editor Pro — ISO 32000-1 / PAdES Digital Certificate Signing Studio
 * Enforces all 6 principles:
 *   1. SHA-256/384/512 /ByteRange integrity (SHA-1/MD5 blocked)
 *   2. Full X.509 certificate chain inspection & embedding
 *   3. Volatile RAM-only key/passphrase handling (cleared immediately after signing)
 *   4. RFC 3161 Trusted Timestamping (TSA)
 *   5. Long-Term Validation (PAdES-B-LT / PAdES-B-LTA /DSS)
 *   6. Controlled Incremental Updates (Multi-party co-signing + DocMDP lock)
 * ============================================================================ */
(function (global) {
  'use strict';

  let lastVerifyResult = null;
  let lastSignedBytes = null;
  let lastSignedFilename = '';
  let inspectedCert = null;
  let customPlacedRect = null; // { pageIndex, canvasRect: [x0, y0, x1, y1] }
  let placementCleanup = null;

  // Volatile in-memory upload buffers (strictly cleared after every sign/close!)
  let pendingPfxReadPromise = null;
  let pendingSigImgReadPromise = null;
  let volatileCreds = {
    pfxBase64: '',
    pfxName: '',
    pfxSize: 0,
    certPemBase64: '',
    keyPemBase64: '',
    chainPemBase64: '',
    sigImageBase64: '',
    sigImageName: ''
  };

  function updateSigImagePreview(dataUrl = '', fileName = '') {
    const box = document.getElementById('cs-sig-img-preview');
    if (!box) return;
    if (dataUrl && fileName) {
      box.style.display = 'flex';
      box.innerHTML = `<img src="${dataUrl}" alt="Signature Graphic" style="max-height:30px;max-width:96px;object-fit:contain;border-radius:3px;border:1px solid #cbd5e1;background:#fff;padding:1px;"><span style="font-size:10.5px;color:#0f766e;font-weight:600;">${esc(fileName)} ready</span>`;
    } else {
      box.style.display = 'none';
      box.innerHTML = '';
    }
  }

  function jumpToSignatureBox(pageIndex, rect) {
    if (!hasOpenDoc()) return;
    const pIdx = Math.max(0, Math.min(global.engine.pages.length - 1, Number(pageIndex || 0)));
    const pm = global.engine.pages[pIdx];
    const pw = (pm && pm.pageElement) || document.getElementById(`wrapper_${pm && pm.id}`) || document.querySelector(`.page-wrapper[data-page-index="${pIdx}"]`);
    if (!pw) return;
    const z = (pm && pm.fabricCanvas && pm.fabricCanvas.getZoom()) || (typeof global.getCurrentZoom === 'function' ? global.getCurrentZoom() : 1) || 1;
    const viewportEl = document.getElementById('viewport');
    if (viewportEl && Array.isArray(rect) && rect.length === 4) {
      const vpRect = viewportEl.getBoundingClientRect();
      const pwRect = pw.getBoundingClientRect();
      const sigCenterYInPage = ((rect[1] + rect[3]) * 0.5) * z;
      const targetScrollTop = viewportEl.scrollTop + (pwRect.top - vpRect.top) + sigCenterYInPage - (viewportEl.clientHeight * 0.5);
      viewportEl.scrollTo({ top: Math.max(0, Math.round(targetScrollTop)), behavior: 'smooth' });
    } else {
      pw.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    if (Array.isArray(rect) && rect.length === 4) {
      const pulse = document.createElement('div');
      pulse.className = 'rcp-jump-pulse';
      pulse.style.left = `${rect[0] * z - 3}px`;
      pulse.style.top = `${rect[1] * z - 3}px`;
      pulse.style.width = `${Math.max(20, (rect[2] - rect[0]) * z + 6)}px`;
      pulse.style.height = `${Math.max(18, (rect[3] - rect[1]) * z + 6)}px`;
      pw.appendChild(pulse);
      setTimeout(() => { try { pulse.remove(); } catch (_) {} }, 2200);
    }
  }

  function updatePfxLoadedIndicator() {
    const note = document.getElementById('cs-pfx-loaded-note');
    if (!note) return;
    if (volatileCreds.pfxBase64 && volatileCreds.pfxName) {
      const kb = (volatileCreds.pfxSize > 0 ? (volatileCreds.pfxSize / 1024).toFixed(1) : ((volatileCreds.pfxBase64.length * 0.75) / 1024).toFixed(1));
      note.style.display = 'block';
      note.textContent = `Loaded in RAM: ${volatileCreds.pfxName} (${kb} KB)`;
    } else {
      note.style.display = 'none';
      note.textContent = '';
    }
  }

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function hasOpenDoc() {
    return Boolean(global.engine && Array.isArray(global.engine.pages) && global.engine.pages.length > 0);
  }

  function toast(msg, type = 'info', dur = 3400) {
    if (typeof global.showToast === 'function') global.showToast(msg, type, dur);
  }

  function apiEndpoint(path) {
    return typeof global._getApiEndpoint === 'function' ? global._getApiEndpoint(path) : path;
  }

  function getLivePageIdx() {
    if (typeof global.getActivePageIndex === 'function') {
      const idx = global.getActivePageIndex();
      if (typeof idx === 'number' && !isNaN(idx) && idx >= 0) return idx;
    }
    return (typeof global.activePageIndex === 'number' && global.activePageIndex >= 0) ? global.activePageIndex : 0;
  }

  function arrayBufferToBase64(ab) {
    const bytes = ab instanceof Uint8Array ? ab : new Uint8Array(ab);
    let bin = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunk, bytes.length)));
    }
    return btoa(bin);
  }

  function base64ToUint8Array(b64) {
    const bin = atob(b64);
    const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    return u8;
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const rdr = new FileReader();
      rdr.onload = () => {
        const res = String(rdr.result || '');
        const idx = res.indexOf(',');
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      rdr.onerror = () => reject(new Error('Could not read file'));
      rdr.readAsDataURL(file);
    });
  }

  function downloadUint8Pdf(u8, filename) {
    const blob = new Blob([u8], { type: 'application/pdf' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename || 'signed_document.pdf';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      try { document.body.removeChild(a); } catch (_) {}
      URL.revokeObjectURL(url);
    }, 300);
  }

  function wipeVolatileCredentials() {
    pendingPfxReadPromise = null;
    pendingSigImgReadPromise = null;
    volatileCreds.pfxBase64 = '';
    volatileCreds.pfxName = '';
    volatileCreds.pfxSize = 0;
    volatileCreds.certPemBase64 = '';
    volatileCreds.keyPemBase64 = '';
    volatileCreds.chainPemBase64 = '';
    volatileCreds.sigImageBase64 = '';
    volatileCreds.sigImageName = '';
    inspectedCert = null;
    ['cs-pfx-file', 'cs-cert-pem-file', 'cs-key-pem-file', 'cs-chain-pem-file', 'cs-passphrase', 'cs-sig-img-file'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = '';
    });
    updatePfxLoadedIndicator();
    updateSigImagePreview('', '');
    const prev = document.getElementById('cs-cert-preview-card');
    if (prev) {
      prev.style.display = 'none';
      prev.innerHTML = '';
    }
  }

  function hasPendingVisualEdits() {
    if (!hasOpenDoc()) return false;
    return global.engine.pages.some(p => {
      if (!p) return false;
      if (p._rotationDirty) return true;
      if (p.fabricCanvas) {
        const objs = p.fabricCanvas.getObjects().filter(o => o && !o.isPdfImageSelection && !o.isPdfAnnotation);
        if (objs.length > 0) return true;
      }
      return false;
    });
  }

  async function resolvePdfBytesForSigning() {
    if (!hasOpenDoc()) return null;
    // CRITICAL MULTI-PARTY RULE: If the PDF already carries an intact digital signature and there
    // are no uncommitted visual edits, send the exact untouched raw signed bytes so IncrementalPdfFileWriter
    // appends Signature2/Signature3 without invalidating Signature1's /ByteRange hash!
    const alreadySigned = Boolean(lastVerifyResult && lastVerifyResult.signed && lastVerifyResult.signatureCount > 0);
    if (global.engine._certSignedExactBytes && !hasPendingVisualEdits()) {
      return new Uint8Array(global.engine._certSignedExactBytes.slice(0));
    }
    if (alreadySigned && !hasPendingVisualEdits()) {
      if (global.engine.originalFileBytes) {
        return new Uint8Array(global.engine.originalFileBytes.slice(0));
      }
      if (typeof global.engine.getSynchronizedPdfBytes === 'function') {
        const rawBuf = await global.engine.getSynchronizedPdfBytes();
        if (rawBuf) return new Uint8Array(rawBuf);
      }
    }
    // ALWAYS SIGN LAST RULE: For unsigned docs (or docs with uncommitted text/table/drawing edits),
    // commit & bake all pending edits BEFORE running cryptographic /ByteRange signing!
    if (typeof global.engine.exportPDF === 'function') {
      const baked = await global.engine.exportPDF({ skipReEncryption: true });
      if (baked) return baked instanceof Uint8Array ? baked : new Uint8Array(baked);
    }
    if (typeof global.engine.getSynchronizedPdfBytes === 'function') {
      const buf = await global.engine.getSynchronizedPdfBytes();
      if (buf) return new Uint8Array(buf);
    }
    return null;
  }

  async function resolvePdfBytesForVerify() {
    if (!hasOpenDoc()) return null;
    if (global.engine._certSignedExactBytes) {
      return new Uint8Array(global.engine._certSignedExactBytes.slice(0));
    }
    if (global.engine.originalFileBytes) {
      return new Uint8Array(global.engine.originalFileBytes.slice(0));
    }
    if (typeof global.engine.getSynchronizedPdfBytes === 'function') {
      const buf = await global.engine.getSynchronizedPdfBytes();
      if (buf) return new Uint8Array(buf);
    }
    return null;
  }

  async function postCertApi(path, payload) {
    const hdrs = { 'Content-Type': 'application/json' };
    if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;
    const resp = await fetch(apiEndpoint(path), {
      method: 'POST',
      cache: 'no-store',
      headers: hdrs,
      body: JSON.stringify(payload || {})
    });
    const data = await resp.json().catch(() => ({ success: false, error: `HTTP ${resp.status}` }));
    if (!resp.ok || !data.success) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  }

  function renderDrawerVerification(result) {
    const statusBox = document.getElementById('cs-drawer-status');
    const listBox = document.getElementById('cs-verified-list');
    const badge = document.getElementById('sidebar-cert-count');
    if (!statusBox || !listBox) return;

    if (!hasOpenDoc() || !result) {
      statusBox.className = 'cs-status-banner cs-status-neutral';
      statusBox.innerHTML = '<strong>No Document Checked</strong><div class="cs-status-sub">Open a PDF to verify existing digital signatures or sign with a certificate.</div>';
      listBox.innerHTML = '';
      if (badge) badge.style.display = 'none';
      return;
    }

    const sigs = Array.isArray(result.signatures) ? result.signatures : [];
    if (badge) {
      badge.textContent = String(sigs.length);
      badge.style.display = sigs.length > 0 ? 'inline-flex' : 'none';
    }

    if (sigs.length === 0) {
      statusBox.className = 'cs-status-banner cs-status-neutral';
      statusBox.innerHTML = '<strong>Unsigned Document</strong><div class="cs-status-sub">No cryptographic digital signatures detected yet. Ready for PAdES certificate signing.</div>';
      listBox.innerHTML = '';
      return;
    }

    if (!result.allIntact) {
      statusBox.className = 'cs-status-banner cs-status-danger';
      statusBox.innerHTML = `<strong>Tamper / Integrity Warning (${sigs.length} sig)</strong><div class="cs-status-sub">One or more digital signatures failed cryptographic /ByteRange verification.</div>`;
    } else if (sigs.every(s => s.trusted)) {
      statusBox.className = 'cs-status-banner cs-status-valid';
      statusBox.innerHTML = `<strong>Valid &amp; Trusted (${sigs.length} signature${sigs.length === 1 ? '' : 's'})</strong><div class="cs-status-sub">All signatures are cryptographically intact and trusted${result.hasDss ? ' • LTV /DSS Embedded' : ''}.</div>`;
    } else {
      statusBox.className = 'cs-status-banner cs-status-info';
      statusBox.innerHTML = `<strong>Cryptographically Intact (${sigs.length} signature${sigs.length === 1 ? '' : 's'})</strong><div class="cs-status-sub">Document has not been tampered with since signing${result.hasDss ? ' • LTV /DSS Embedded' : ''}.</div>`;
    }

    listBox.innerHTML = sigs.map((s, idx) => {
      const pillCls = (!s.intact || !s.valid) ? 'cs-pill-bad' : (s.trusted ? 'cs-pill-ok' : 'cs-pill-warn');
      const pillTxt = (!s.intact || !s.valid) ? 'INVALID / TAMPERED' : (s.trusted ? 'VALID & TRUSTED' : (s.isSelfSigned ? 'INTACT (Self-Signed)' : 'INTACT'));
      return `
        <div class="cs-sig-card" data-cs-sig-idx="${idx}" title="Click to jump to signature on Page ${(s.pageIndex || 0) + 1}">
          <div class="cs-sig-card-top">
            <span class="cs-sig-field">${esc(s.fieldName)}</span>
            <span class="cs-pill ${pillCls}">${pillTxt}</span>
          </div>
          <div class="cs-sig-signer">${esc(s.signerName)}${s.signerOrganization ? ` <span class="cs-muted">(${esc(s.signerOrganization)})</span>` : ''}</div>
          <div class="cs-sig-meta">
            <span>Issuer: ${esc(s.issuerName || 'Unknown')}</span>
            <span>${esc(s.mdAlgorithm || 'SHA256')} &bull; ${esc(s.subFilter || '/ETSI.CAdES.detached')}</span>
            ${s.timestamped ? `<span class="cs-tsa-tag">RFC 3161 TSA: ${esc(s.timestampTime)}</span>` : (s.signingTime ? `<span>Time: ${esc(s.signingTime)}</span>` : '')}
            ${s.reason ? `<span>Reason: ${esc(s.reason)}</span>` : ''}
            <span>Page ${(s.pageIndex || 0) + 1}${s.rect ? ' (Visible)' : ' (Invisible)'}</span>
          </div>
        </div>
      `;
    }).join('');

    listBox.querySelectorAll('.cs-sig-card').forEach(card => {
      card.addEventListener('click', () => {
        const idx = parseInt(card.dataset.csSigIdx, 10);
        const s = sigs[idx];
        if (!s || !hasOpenDoc()) return;
        jumpToSignatureBox(s.pageIndex || 0, s.rect);
      });
    });
  }

  async function verifyOpenDocument(silent = false) {
    if (!hasOpenDoc()) {
      lastVerifyResult = null;
      renderDrawerVerification(null);
      if (!silent) toast('Open a PDF document first to verify signatures.', 'warning', 2800);
      return null;
    }
    try {
      const u8 = await resolvePdfBytesForVerify();
      if (!u8) return null;
      const data = await postCertApi('/api/cert/verify', {
        pdf_base64: arrayBufferToBase64(u8)
      });
      lastVerifyResult = data;
      renderDrawerVerification(data);
      if (!silent) {
        if (!data.signed) toast('No digital signatures found in this PDF.', 'info', 2600);
        else if (data.allIntact) toast(`Verified ${data.signatureCount} cryptographically intact signature(s).`, 'success', 3200);
        else toast('Warning: One or more digital signatures failed integrity verification!', 'error', 4200);
      }
      return data;
    } catch (err) {
      if (!silent) toast(`Verification error: ${err.message}`, 'error', 3800);
      return null;
    }
  }

  function renderCertPreviewCard(cert) {
    const card = document.getElementById('cs-cert-preview-card');
    if (!card) return;
    if (!cert) {
      card.style.display = 'none';
      card.innerHTML = '';
      return;
    }
    const trustBadge = cert.isExpired
      ? '<span class="cs-pill cs-pill-bad">EXPIRED</span>'
      : (cert.isSelfSigned ? '<span class="cs-pill cs-pill-warn">Self-Signed</span>' : '<span class="cs-pill cs-pill-ok">CA-Issued</span>');
    const warnHtml = (cert.warnings && cert.warnings.length)
      ? `<div class="cs-cert-warnings">${cert.warnings.map(w => `<div>⚠ ${esc(w)}</div>`).join('')}</div>`
      : '';
    card.style.display = 'block';
    card.innerHTML = `
      <div class="cs-cert-card-head">
        <strong>${esc(cert.commonName)}</strong>
        ${trustBadge}
      </div>
      <div class="cs-cert-grid">
        <div><span class="cs-lbl">Organization:</span> ${esc(cert.organization || '—')}</div>
        <div><span class="cs-lbl">Issuer CA:</span> ${esc(cert.issuerCommonName || '—')}</div>
        <div><span class="cs-lbl">Key Strength:</span> ${esc(cert.keyType)} ${cert.keyBits ? `${cert.keyBits}-bit` : ''} (${esc(cert.signatureHash || 'SHA256')})</div>
        <div><span class="cs-lbl">Validity:</span> ${esc(cert.validFrom)} &rarr; ${esc(cert.validTo)} (${cert.daysRemaining}d)</div>
        <div><span class="cs-lbl">Chain Embedded:</span> Signer + ${cert.chainCount || 0} Intermediate/CA cert(s)</div>
        <div><span class="cs-lbl">Revocation (LTV):</span> ${cert.hasRevocationUrls ? 'OCSP / CRL endpoints detected' : 'No AIA/CRL URLs in cert'}</div>
      </div>
      ${warnHtml}
    `;
  }

  async function inspectUploadedCert() {
    if (pendingPfxReadPromise) {
      try { await pendingPfxReadPromise; } catch (_) {}
    }
    if (pendingSigImgReadPromise) {
      try { await pendingSigImgReadPromise; } catch (_) {}
    }
    const fmt = document.querySelector('input[name="cs-cert-format"]:checked')?.value || 'pfx';
    const passphrase = document.getElementById('cs-passphrase')?.value || '';
    if (fmt === 'pfx' && !volatileCreds.pfxBase64) {
      toast('Select a .pfx or .p12 certificate file first.', 'warning', 2800);
      return null;
    }
    if (fmt === 'pem' && (!volatileCreds.certPemBase64 || !volatileCreds.keyPemBase64)) {
      toast('Select both a PEM certificate (.crt/.pem) and private key (.key/.pem).', 'warning', 2800);
      return null;
    }
    const btn = document.getElementById('btn-cs-inspect-cert');
    if (btn) { btn.disabled = true; btn.textContent = 'Checking...'; }
    try {
      const payload = {
        passphrase,
        chainPemBase64: volatileCreds.chainPemBase64 || ''
      };
      if (fmt === 'pfx') payload.pfxBase64 = volatileCreds.pfxBase64;
      else {
        payload.certPemBase64 = volatileCreds.certPemBase64;
        payload.keyPemBase64 = volatileCreds.keyPemBase64;
      }
      const data = await postCertApi('/api/cert/inspect', payload);
      inspectedCert = data.certificate;
      renderCertPreviewCard(inspectedCert);
      toast(`Certificate verified in RAM: ${inspectedCert.commonName}`, 'success', 2600);
      return inspectedCert;
    } catch (err) {
      inspectedCert = null;
      renderCertPreviewCard(null);
      toast(err.message, 'error', 4200);
      return null;
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Inspect Certificate'; }
    }
  }

  function openCertSignStudio(placedBox = null) {
    if (!hasOpenDoc()) {
      toast('Open a PDF document first before signing with a digital certificate.', 'warning', 3200);
      return;
    }
    const totalPgs = global.engine.pages.length;
    const curPg = getLivePageIdx() + 1;
    const pgInput = document.getElementById('cs-sig-page');
    if (pgInput) {
      pgInput.max = String(totalPgs);
      pgInput.value = String(placedBox ? (placedBox.pageIndex + 1) : curPg);
    }
    if (placedBox) {
      customPlacedRect = placedBox;
      const visChk = document.getElementById('cs-visible-chk');
      if (visChk) visChk.checked = true;
      const placeSel = document.getElementById('cs-placement');
      if (placeSel) placeSel.value = 'custom';
      const customNote = document.getElementById('cs-custom-box-note');
      if (customNote) {
        const [x0, y0, x1, y1] = placedBox.canvasRect;
        customNote.style.display = 'block';
        customNote.textContent = `Custom box placed on Page ${placedBox.pageIndex + 1} (${Math.round(x1 - x0)} × ${Math.round(y1 - y0)} pt)`;
      }
    }
    // Show multi-party co-sign banner if PDF already contains signatures
    const multiNote = document.getElementById('cs-multiparty-note');
    if (multiNote) {
      if (lastVerifyResult && lastVerifyResult.signed && lastVerifyResult.signatureCount > 0) {
        multiNote.style.display = 'block';
        multiNote.textContent = `Multi-Party Mode: Document already has ${lastVerifyResult.signatureCount} signature(s). Your signature will be appended incrementally as Signature${lastVerifyResult.signatureCount + 1} so earlier signatures remain 100% valid.`;
      } else {
        multiNote.style.display = 'none';
      }
    }
    const receipt = document.getElementById('cs-signed-receipt');
    if (receipt) receipt.style.display = 'none';

    const modal = document.getElementById('modal-cert-sign');
    if (modal) modal.classList.add('active');
    syncVisualControls();
  }

  function syncVisualControls() {
    const isVis = Boolean(document.getElementById('cs-visible-chk')?.checked);
    const wrap = document.getElementById('cs-visual-options-wrap');
    if (wrap) wrap.style.display = isVis ? 'block' : 'none';
    const tsaPreset = document.getElementById('cs-tsa-preset')?.value || 'digicert';
    const customTsa = document.getElementById('cs-tsa-custom-wrap');
    if (customTsa) customTsa.style.display = (tsaPreset === 'custom') ? 'block' : 'none';
  }

  function startInteractiveSignatureBoxPlacement() {
    if (!hasOpenDoc()) {
      toast('Open a PDF document first to place a signature box.', 'warning', 3000);
      return;
    }
    stopInteractivePlacement();
    const container = document.getElementById('pages-container');
    if (!container) return;

    document.body.classList.add('cs-placing-sig-box');
    toast('Click and drag on any PDF page to place your digital signature box (Esc to cancel).', 'info', 4500);

    let dragBox = null;
    let startX = 0, startY = 0, activeWrapper = null, activePageIdx = 0;

    const onKey = (ev) => {
      if (ev.key === 'Escape') {
        stopInteractivePlacement();
        toast('Signature box placement cancelled.', 'info', 1800);
      }
    };

    const onMouseDown = (ev) => {
      if (ev.button !== 0) return;
      const pw = ev.target && ev.target.closest ? ev.target.closest('.page-wrapper') : null;
      if (!pw) return;
      ev.preventDefault();
      ev.stopPropagation();
      activeWrapper = pw;
      activePageIdx = parseInt(pw.dataset.pageIndex, 10) || 0;
      const bounds = pw.getBoundingClientRect();
      startX = ev.clientX - bounds.left;
      startY = ev.clientY - bounds.top;

      dragBox = document.createElement('div');
      dragBox.className = 'cs-drag-sig-marquee';
      dragBox.style.left = `${startX}px`;
      dragBox.style.top = `${startY}px`;
      dragBox.style.width = '4px';
      dragBox.style.height = '4px';
      dragBox.innerHTML = '<span>Digital Signature</span>';
      pw.appendChild(dragBox);

      const onMove = (me) => {
        if (!dragBox || !activeWrapper) return;
        const b = activeWrapper.getBoundingClientRect();
        const curX = Math.max(0, Math.min(b.width, me.clientX - b.left));
        const curY = Math.max(0, Math.min(b.height, me.clientY - b.top));
        const x0 = Math.min(startX, curX);
        const y0 = Math.min(startY, curY);
        dragBox.style.left = `${x0}px`;
        dragBox.style.top = `${y0}px`;
        dragBox.style.width = `${Math.max(4, Math.abs(curX - startX))}px`;
        dragBox.style.height = `${Math.max(4, Math.abs(curY - startY))}px`;
      };

      const onUp = (ue) => {
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        if (!activeWrapper) return;
        const b = activeWrapper.getBoundingClientRect();
        const endX = Math.max(0, Math.min(b.width, ue.clientX - b.left));
        const endY = Math.max(0, Math.min(b.height, ue.clientY - b.top));
        const pm = global.engine.pages[activePageIdx];
        const z = (pm && pm.fabricCanvas && pm.fabricCanvas.getZoom()) || (b.width / Math.max(1, (pm && pm.width) || 595.28));
        let x0 = Math.min(startX, endX) / z;
        let y0 = Math.min(startY, endY) / z;
        let x1 = Math.max(startX, endX) / z;
        let y1 = Math.max(startY, endY) / z;
        // If user single-clicked instead of dragging, place a clean standard 210x68 pt signature box centered at click
        if ((x1 - x0) < 40 || (y1 - y0) < 24) {
          const pwPt = (pm && pm.width) || 595.28;
          const phPt = (pm && pm.height) || 841.89;
          x0 = Math.max(12, Math.min(pwPt - 222, x0));
          y0 = Math.max(12, Math.min(phPt - 80, y0));
          x1 = x0 + 210;
          y1 = y0 + 68;
        }
        if (dragBox && dragBox.parentNode) dragBox.remove();
        stopInteractivePlacement();
        openCertSignStudio({ pageIndex: activePageIdx, canvasRect: [x0, y0, x1, y1] });
      };

      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    };

    container.addEventListener('mousedown', onMouseDown, true);
    document.addEventListener('keydown', onKey);
    placementCleanup = () => {
      document.body.classList.remove('cs-placing-sig-box');
      container.removeEventListener('mousedown', onMouseDown, true);
      document.removeEventListener('keydown', onKey);
      document.querySelectorAll('.cs-drag-sig-marquee').forEach(el => el.remove());
    };
  }

  function stopInteractivePlacement() {
    if (typeof placementCleanup === 'function') {
      try { placementCleanup(); } catch (_) {}
      placementCleanup = null;
    }
  }

  async function executeSignDocument() {
    if (!hasOpenDoc()) return;
    if (pendingPfxReadPromise) {
      try { await pendingPfxReadPromise; } catch (_) {}
    }
    if (pendingSigImgReadPromise) {
      try { await pendingSigImgReadPromise; } catch (_) {}
    }
    const fmt = document.querySelector('input[name="cs-cert-format"]:checked')?.value || 'pfx';
    const passphrase = document.getElementById('cs-passphrase')?.value || '';
    if (fmt === 'pfx' && !volatileCreds.pfxBase64) {
      toast('Upload your PKCS#12 (.pfx / .p12) certificate first.', 'warning', 3200);
      return;
    }
    if (fmt === 'pem' && (!volatileCreds.certPemBase64 || !volatileCreds.keyPemBase64)) {
      toast('Upload both your PEM certificate and private key first.', 'warning', 3200);
      return;
    }

    const btn = document.getElementById('btn-cs-execute-sign');
    if (btn) { btn.disabled = true; btn.textContent = 'Signing Cryptographically...'; }

    try {
      const pdfU8 = await resolvePdfBytesForSigning();
      if (!pdfU8) throw new Error('Could not read active PDF document bytes.');

      const totalPgs = global.engine.pages.length;
      const pgNum = Math.max(1, Math.min(totalPgs, parseInt(document.getElementById('cs-sig-page')?.value, 10) || (getLivePageIdx() + 1)));
      const placementVal = document.getElementById('cs-placement')?.value || 'bottom-right';
      const tsaPreset = document.getElementById('cs-tsa-preset')?.value || 'digicert';
      const customTsaUrl = (document.getElementById('cs-tsa-custom-url')?.value || '').trim();

      const visualObj = {
        placement: placementVal === 'custom' ? 'bottom-right' : placementVal,
        width: 215,
        height: 68
      };
      if (placementVal === 'custom' && customPlacedRect && customPlacedRect.pageIndex === (pgNum - 1)) {
        visualObj.canvasRect = customPlacedRect.canvasRect;
      }

      const payload = {
        pdf_base64: arrayBufferToBase64(pdfU8),
        passphrase,
        chainPemBase64: volatileCreds.chainPemBase64 || '',
        hashAlgorithm: document.getElementById('cs-hash-algo')?.value || 'sha256',
        standard: document.getElementById('cs-standard')?.value || 'pades',
        mdpMode: document.getElementById('cs-mdp-mode')?.value || 'approval',
        tsaPreset: tsaPreset === 'custom' ? '' : tsaPreset,
        tsaUrl: tsaPreset === 'custom' ? customTsaUrl : '',
        enableLtv: Boolean(document.getElementById('cs-enable-ltv')?.checked),
        allowOfflineFallback: true,
        reason: (document.getElementById('cs-reason')?.value || '').trim(),
        location: (document.getElementById('cs-location')?.value || '').trim(),
        contactInfo: (document.getElementById('cs-contact')?.value || '').trim(),
        visible: Boolean(document.getElementById('cs-visible-chk')?.checked),
        pageIndex: pgNum - 1,
        visual: visualObj,
        signatureImageBase64: volatileCreds.sigImageBase64 || ''
      };
      if (fmt === 'pfx') payload.pfxBase64 = volatileCreds.pfxBase64;
      else {
        payload.certPemBase64 = volatileCreds.certPemBase64;
        payload.keyPemBase64 = volatileCreds.keyPemBase64;
      }

      const data = await postCertApi('/api/cert/sign', payload);
      const signedU8 = base64ToUint8Array(data.updatedPdfBase64);
      lastSignedBytes = signedU8;
      const origName = (typeof global.getCurrentLoadedFileName === 'function' ? global.getCurrentLoadedFileName() : '') || (global.engine && global.engine.fileName) || 'document.pdf';
      const stem = origName.replace(/\.pdf$/i, '').replace(/_signed$/i, '');
      lastSignedFilename = `${stem}_signed.pdf`;

      // Immediately wipe private key bytes & passphrase from volatile browser RAM + DOM inputs!
      wipeVolatileCredentials();
      customPlacedRect = null;

      // Apply exact signed PDF bytes into workspace without modifying a single byte of the signed stream!
      if (global.CommercialFeatures && typeof global.CommercialFeatures.applyMutatedPdfExternal === 'function') {
        await global.CommercialFeatures.applyMutatedPdfExternal(
          data.updatedPdfBase64,
          pdfU8.buffer.slice(0),
          `Digital Certificate Signature (${data.fieldName} — ${data.standard})`,
          { clearBakedFabric: true, skipStreamingResync: true }
        );
      } else if (global.engine && typeof global.engine.applyNewPdfBytes === 'function') {
        await global.engine.applyNewPdfBytes(signedU8.buffer.slice(0));
        if (typeof global.renderAllPages === 'function') await global.renderAllPages(true);
        if (typeof global.renderThumbnails === 'function') await global.renderThumbnails();
      }
      // Preserve exact signed bytes so clicking Save PDF returns byte-for-byte intact signed PDF!
      if (global.engine) {
        global.engine._certSignedExactBytes = signedU8.slice(0);
      }

      // Render clear cryptographic receipt inside modal with 1-click byte-exact download & signature locator
      const placedPageIdx = Number(data.pageIndex || 0);
      const placedRect = Array.isArray(data.rect) ? data.rect : null;
      const posLabels = {
        'bottom-right': 'Bottom-Right',
        'bottom-left': 'Bottom-Left',
        'bottom-center': 'Bottom-Center',
        'top-right': 'Top-Right',
        'top-left': 'Top-Left',
        'custom': 'Custom Box'
      };
      const posText = data.visible ? (posLabels[placementVal] || 'Visible') : 'Invisible';
      const receipt = document.getElementById('cs-signed-receipt');
      if (receipt) {
        const noticeHtml = (data.notices && data.notices.length)
          ? `<div class="cs-receipt-notices">${data.notices.map(n => `<div>• ${esc(n)}</div>`).join('')}</div>`
          : '';
        receipt.style.display = 'block';
        receipt.innerHTML = `
          <div class="cs-receipt-title">✓ Document Digitally Signed Successfully!</div>
          <div class="cs-receipt-grid">
            <div><strong>Field:</strong> ${esc(data.fieldName)} (Page ${placedPageIdx + 1} • ${esc(posText)})</div>
            <div><strong>Standard:</strong> ${esc(data.standard)} (${esc(data.subFilter)})</div>
            <div><strong>Hash:</strong> ${esc(data.hashAlgorithm)}</div>
            <div><strong>Signer:</strong> ${esc(data.signerCommonName)}</div>
            <div><strong>RFC 3161 TSA:</strong> ${data.tsaApplied ? 'Embedded ✓' : 'Offline UTC'}</div>
            <div><strong>LTV (/DSS):</strong> ${data.ltvEmbedded ? 'Embedded ✓' : 'Not embedded'}</div>
            ${data.handwrittenGraphicApplied ? '<div><strong>Graphic:</strong> Handwritten image embedded ✓</div>' : ''}
          </div>
          ${noticeHtml}
          <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
            <button type="button" class="btn btn-primary cf-btn-sm" id="btn-cs-download-signed">Download Signed PDF (${esc(lastSignedFilename)})</button>
            <button type="button" class="btn cf-btn-sm" id="btn-cs-close-after-sign">Close &amp; View Signature on Page ${placedPageIdx + 1}</button>
          </div>
        `;
        receipt.querySelector('#btn-cs-download-signed')?.addEventListener('click', () => {
          if (lastSignedBytes) downloadUint8Pdf(lastSignedBytes, lastSignedFilename);
        });
        receipt.querySelector('#btn-cs-close-after-sign')?.addEventListener('click', () => {
          document.getElementById('modal-cert-sign')?.classList.remove('active');
          setTimeout(() => jumpToSignatureBox(placedPageIdx, placedRect), 140);
        });
      }

      // Immediately refresh Left Drawer cryptographic signature verification panel & locate placed box
      const vr = await verifyOpenDocument(true);
      const latestVerifiedSig = (vr && Array.isArray(vr.signatures) && vr.signatures.length)
        ? vr.signatures[vr.signatures.length - 1]
        : null;
      const finalRect = placedRect || (latestVerifiedSig && latestVerifiedSig.rect) || null;
      if (data.visible) {
        setTimeout(() => jumpToSignatureBox(placedPageIdx, finalRect), 180);
      }
      toast(`Signed with ${data.standard} (${data.fieldName} on Page ${placedPageIdx + 1}) — private key purged from memory.`, 'success', 4200);
    } catch (err) {
      toast(`Certificate Signing Failed: ${err.message}`, 'error', 4800);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Sign PDF with Certificate'; }
    }
  }

  async function executeGenerateTestCert() {
    const cn = (document.getElementById('cs-tg-cn')?.value || '').trim();
    const org = (document.getElementById('cs-tg-org')?.value || '').trim();
    const country = (document.getElementById('cs-tg-country')?.value || 'IN').trim();
    const email = (document.getElementById('cs-tg-email')?.value || '').trim();
    const passphrase = document.getElementById('cs-tg-pass')?.value || '';
    const confirmPass = document.getElementById('cs-tg-pass-confirm')?.value || '';
    const autoLoadStudio = Boolean(document.getElementById('cs-tg-autoload')?.checked);
    if (!cn) { toast('Enter Signer Full Name (CN).', 'warning', 2800); return; }
    if (passphrase.length < 6) { toast('Enter a passphrase of at least 6 characters.', 'warning', 2800); return; }
    if (confirmPass && confirmPass !== passphrase) {
      toast('Passphrases do not match. Please re-enter the same passphrase.', 'warning', 3200);
      return;
    }

    const btn = document.getElementById('btn-cs-run-testgen');
    if (btn) { btn.disabled = true; btn.textContent = 'Generating RSA-2048 .p12...'; }
    try {
      const data = await postCertApi('/api/cert/generate-test', {
        commonName: cn, organization: org, country, email, passphrase, validityDays: 365
      });
      const u8 = base64ToUint8Array(data.p12Base64);
      const blob = new Blob([u8], { type: 'application/x-pkcs12' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = data.filename || 'test_signer.p12';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { try { document.body.removeChild(a); } catch (_) {} URL.revokeObjectURL(url); }, 300);

      document.getElementById('modal-cert-testgen')?.classList.remove('active');
      const savedPassForAutoload = passphrase;
      if (document.getElementById('cs-tg-pass')) document.getElementById('cs-tg-pass').value = '';
      if (document.getElementById('cs-tg-pass-confirm')) document.getElementById('cs-tg-pass-confirm').value = '';

      if (autoLoadStudio && hasOpenDoc()) {
        volatileCreds.pfxBase64 = data.p12Base64;
        volatileCreds.pfxName = data.filename || 'test_signer.p12';
        volatileCreds.pfxSize = u8.length;
        updatePfxLoadedIndicator();
        const pwdEl = document.getElementById('cs-passphrase');
        if (pwdEl) pwdEl.value = savedPassForAutoload;
        openCertSignStudio(null);
        await inspectUploadedCert();
      } else {
        toast(`Downloaded ${data.filename}! Upload it in "Sign with Digital Certificate" to test.`, 'success', 4200);
      }
    } catch (err) {
      toast(`Test certificate error: ${err.message}`, 'error', 4000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Generate & Download .p12'; }
    }
  }

  function wireCertSigning() {
    document.getElementById('btn-cs-open-studio')?.addEventListener('click', () => openCertSignStudio(null));
    document.getElementById('btn-cs-place-box')?.addEventListener('click', startInteractiveSignatureBoxPlacement);
    document.getElementById('btn-cs-verify-now')?.addEventListener('click', () => verifyOpenDocument(false));
    document.getElementById('btn-cs-open-testgen')?.addEventListener('click', () => {
      document.getElementById('modal-cert-testgen')?.classList.add('active');
    });

    // Auto-verify whenever user switches to Cert Sign tab on desktop rail or mobile drawer
    document.getElementById('sidebar-tab-cert-sign')?.addEventListener('click', () => {
      if (hasOpenDoc()) verifyOpenDocument(true);
    });
    document.querySelector('[data-mobile-tab="cert-sign"]')?.addEventListener('click', () => {
      if (hasOpenDoc()) verifyOpenDocument(true);
    });

    // Certificate format radio toggle (PKCS#12 vs PEM)
    document.querySelectorAll('input[name="cs-cert-format"]').forEach(rad => {
      rad.addEventListener('change', () => {
        const isPem = rad.value === 'pem' && rad.checked;
        const pfxWrap = document.getElementById('cs-pfx-upload-wrap');
        const pemWrap = document.getElementById('cs-pem-upload-wrap');
        if (pfxWrap) pfxWrap.style.display = isPem ? 'none' : 'block';
        if (pemWrap) pemWrap.style.display = isPem ? 'block' : 'none';
      });
    });

    document.getElementById('cs-pfx-file')?.addEventListener('change', async (e) => {
      const f = e.target.files && e.target.files[0];
      if (!f) {
        pendingPfxReadPromise = null;
        volatileCreds.pfxBase64 = '';
        volatileCreds.pfxName = '';
        volatileCreds.pfxSize = 0;
        updatePfxLoadedIndicator();
        return;
      }
      volatileCreds.pfxName = f.name;
      volatileCreds.pfxSize = f.size || 0;
      inspectedCert = null;
      renderCertPreviewCard(null);
      pendingPfxReadPromise = readFileAsBase64(f).then((b64) => {
        volatileCreds.pfxBase64 = b64;
        updatePfxLoadedIndicator();
      }).finally(() => {
        pendingPfxReadPromise = null;
      });
      await pendingPfxReadPromise;
    });
    document.getElementById('cs-cert-pem-file')?.addEventListener('change', async (e) => {
      const f = e.target.files && e.target.files[0];
      volatileCreds.certPemBase64 = f ? await readFileAsBase64(f) : '';
    });
    document.getElementById('cs-key-pem-file')?.addEventListener('change', async (e) => {
      const f = e.target.files && e.target.files[0];
      volatileCreds.keyPemBase64 = f ? await readFileAsBase64(f) : '';
    });
    document.getElementById('cs-chain-pem-file')?.addEventListener('change', async (e) => {
      const f = e.target.files && e.target.files[0];
      volatileCreds.chainPemBase64 = f ? await readFileAsBase64(f) : '';
    });
    document.getElementById('cs-sig-img-file')?.addEventListener('change', async (e) => {
      const f = e.target.files && e.target.files[0];
      if (!f) {
        pendingSigImgReadPromise = null;
        volatileCreds.sigImageBase64 = '';
        volatileCreds.sigImageName = '';
        updateSigImagePreview('', '');
        return;
      }
      volatileCreds.sigImageName = f.name;
      pendingSigImgReadPromise = readFileAsBase64(f).then((b64) => {
        volatileCreds.sigImageBase64 = b64;
        const mime = f.type || (/\.png$/i.test(f.name) ? 'image/png' : 'image/jpeg');
        updateSigImagePreview(`data:${mime};base64,${b64}`, f.name);
      }).finally(() => {
        pendingSigImgReadPromise = null;
      });
      await pendingSigImgReadPromise;
    });

    document.getElementById('btn-cs-toggle-pwd')?.addEventListener('click', () => {
      const inp = document.getElementById('cs-passphrase');
      if (!inp) return;
      inp.type = inp.type === 'password' ? 'text' : 'password';
    });
    document.getElementById('btn-cs-tg-toggle-pwd')?.addEventListener('click', () => {
      ['cs-tg-pass', 'cs-tg-pass-confirm'].forEach((id) => {
        const inp = document.getElementById(id);
        if (inp) inp.type = inp.type === 'password' ? 'text' : 'password';
      });
    });

    document.getElementById('btn-cs-inspect-cert')?.addEventListener('click', inspectUploadedCert);
    document.getElementById('cs-visible-chk')?.addEventListener('change', syncVisualControls);
    document.getElementById('cs-tsa-preset')?.addEventListener('change', syncVisualControls);
    document.getElementById('btn-cs-execute-sign')?.addEventListener('click', executeSignDocument);
    document.getElementById('btn-cs-run-testgen')?.addEventListener('click', executeGenerateTestCert);

    document.querySelectorAll('[data-close-modal="modal-cert-sign"]').forEach(btn => {
      btn.addEventListener('click', () => {
        wipeVolatileCredentials();
        document.getElementById('modal-cert-sign')?.classList.remove('active');
      });
    });
    document.querySelectorAll('[data-close-modal="modal-cert-testgen"]').forEach(btn => {
      btn.addEventListener('click', () => {
        if (document.getElementById('cs-tg-pass')) document.getElementById('cs-tg-pass').value = '';
        if (document.getElementById('cs-tg-pass-confirm')) document.getElementById('cs-tg-pass-confirm').value = '';
        document.getElementById('modal-cert-testgen')?.classList.remove('active');
      });
    });
  }

  document.addEventListener('DOMContentLoaded', wireCertSigning);

  global.CertSigningStudio = {
    open: openCertSignStudio,
    verifyOpenDocument,
    startInteractiveSignatureBoxPlacement,
    wipeVolatileCredentials,
    getLastVerifyResult: () => lastVerifyResult
  };
})(window);
