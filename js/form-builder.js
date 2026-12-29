/* ============================================================================
 * PDF Master Editor Pro — Interactive Form Builder Studio (Create / Modify Forms)
 * Inspired by modern form builders: Questions / Preview / Settings & Theme tabs,
 * right-side structural toolbar, 11 question types, standalone new form PDF,
 * insert into open document, or modify existing interactive PDF form fields!
 * ============================================================================ */
(function (global) {
  'use strict';

  const QUESTION_TYPES = [
    { value: 'short_answer', label: 'Short Answer' },
    { value: 'paragraph', label: 'Paragraph' },
    { value: 'multiple_choice', label: 'Multiple Choice' },
    { value: 'checkboxes', label: 'Checkboxes' },
    { value: 'dropdown', label: 'Dropdown' },
    { value: 'linear_scale', label: 'Linear Scale (1–5 / 1–10)' },
    { value: 'rating', label: 'Rating (Stars)' },
    { value: 'mc_grid', label: 'Multiple Choice Grid' },
    { value: 'checkbox_grid', label: 'Checkbox Grid' },
    { value: 'date', label: 'Date' },
    { value: 'time', label: 'Time' },
    { value: 'signature', label: 'Signature Box' }
  ];

  const THEME_SWATCHES = ['#2563eb', '#0d9488', '#059669', '#7c3aed', '#e11d48', '#d97706', '#334155'];

  let formState = {
    mode: 'new', // 'new' | 'insert_after_current' | 'insert_before_current' | 'prepend' | 'append' | 'insert_after_page' | 'modify_existing'
    insertAtPageNum: 1,
    title: 'Untitled Form',
    description: 'Please complete the fields below.',
    footerNote: '',
    themeColor: '#2563eb',
    fontFamily: 'helv',
    fontSize: 10.5,
    pageSize: 'a4',
    companyLogoDataUrl: '',
    logoPlacement: 'first_page', // 'first_page' | 'every_page'
    logoAlign: 'left',           // 'left' | 'center' | 'right'
    logoSize: 'standard',        // 'compact' | 'standard' | 'large'
    watermarkText: '',
    watermarkColor: '#dc2626',
    watermarkOpacity: 0.16,
    items: [],
    existingFields: [], // loaded from open PDF when modifying existing forms
    deletedFieldNames: [],
    detectedCandidates: [], // inline Auto-Scan candidates in Modify Existing mode (ISS-061)
    autoScanStatusText: '',
    autoScanRunning: false,
    autoScanCompleted: false
  };

  function getLivePageIdx() {
    if (typeof global.getActivePageIndex === 'function') {
      const idx = global.getActivePageIndex();
      if (typeof idx === 'number' && !isNaN(idx) && idx >= 0) return idx;
    }
    return (typeof global.activePageIndex === 'number' && global.activePageIndex >= 0) ? global.activePageIndex : 0;
  }

  let activeTab = 'questions';
  let uidSeq = 1;
  let themeFlags = {
    themeColorChanged: false,
    fontChanged: false,
    footerChanged: false,
    watermarkChanged: false
  };

  function nextId() {
    return `fi_${Date.now().toString(36)}_${uidSeq++}`;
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

  function toast(msg, type = 'info', dur = 3000) {
    if (typeof global.showToast === 'function') global.showToast(msg, type, dur);
  }

  function apiEndpoint(path) {
    return typeof global._getApiEndpoint === 'function' ? global._getApiEndpoint(path) : path;
  }

  async function getOpenPdfBase64() {
    if (!hasOpenDoc() || !global.engine || typeof global.engine.getSynchronizedPdfBytes !== 'function') return null;
    const buf = await global.engine.getSynchronizedPdfBytes();
    if (!buf) return null;
    const bytes = new Uint8Array(buf);
    let bin = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunk, bytes.length)));
    }
    return { buffer: buf, base64: btoa(bin) };
  }

  function makeDefaultQuestion(type = 'short_answer', label = 'Untitled Question') {
    const base = {
      id: nextId(),
      type,
      label,
      description: '',
      required: false,
      defaultValue: '',
      validation: '',
      options: ['Option 1', 'Option 2', 'Option 3'],
      rows: ['Row 1', 'Row 2'],
      columns: ['Poor', 'Average', 'Good'],
      scaleMin: 1,
      scaleMax: 5,
      lowLabel: 'Strongly Disagree',
      highLabel: 'Strongly Agree',
      imageDataUrl: '',
      sizeMode: 'original',
      align: 'center',
      widthPct: 70,
      heightPt: 160,
      lockAspect: false,
      naturalWidth: 0,
      naturalHeight: 0
    };
    return base;
  }

  function seedDefaultQuestions() {
    formState.items = [
      makeDefaultQuestion('short_answer', 'Full Name'),
      makeDefaultQuestion('short_answer', 'Email Address'),
      makeDefaultQuestion('multiple_choice', 'Department / Category'),
      makeDefaultQuestion('date', 'Submission Date')
    ];
    formState.items[0].required = true;
    formState.items[1].validation = 'Email';
    formState.items[2].options = ['Operations', 'Engineering', 'Finance', 'Other'];
  }

  async function inspectOpenPdfFields() {
    if (!hasOpenDoc()) {
      toast('Open a PDF document first to inspect or modify its existing form fields.', 'warning', 3200);
      return [];
    }
    try {
      const pdfPack = await getOpenPdfBase64();
      if (!pdfPack || !pdfPack.base64) return [];
      const pwd = (global.engine.docSecurity && global.engine.docSecurity.currentPassword) || null;
      const hdrs = { 'Content-Type': 'application/json' };
      if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;
      const resp = await fetch(apiEndpoint('/api/form-fields/extract'), {
        method: 'POST',
        headers: hdrs,
        body: JSON.stringify({ pdf_base64: pdfPack.base64, password: pwd })
      });
      const data = await resp.json();
      if (!resp.ok || !data.success) throw new Error(data.error || 'Could not extract form fields');
      if (data.formTheme && typeof data.formTheme === 'object') {
        if (data.formTheme.themeColor) formState.themeColor = String(data.formTheme.themeColor);
        if (data.formTheme.fontFamily) formState.fontFamily = String(data.formTheme.fontFamily);
        if (typeof data.formTheme.footerNote === 'string') formState.footerNote = data.formTheme.footerNote;
        if (data.formTheme.pageSize) formState.pageSize = String(data.formTheme.pageSize);
        if (data.formTheme.logoPlacement) formState.logoPlacement = String(data.formTheme.logoPlacement);
        if (data.formTheme.logoAlign) formState.logoAlign = String(data.formTheme.logoAlign);
        if (data.formTheme.logoSize) formState.logoSize = String(data.formTheme.logoSize);
        if (typeof data.formTheme.watermarkText === 'string') formState.watermarkText = data.formTheme.watermarkText;
        if (data.formTheme.watermarkColor) formState.watermarkColor = String(data.formTheme.watermarkColor);
        if (typeof data.formTheme.watermarkOpacity === 'number') formState.watermarkOpacity = data.formTheme.watermarkOpacity;
      }
      const fields = Array.isArray(data.fields) ? data.fields : [];
      formState.existingFields = fields.map(f => ({
        name: f.fieldName || f.name || '',
        label: f.fieldLabel || f.fieldName || f.name || '',
        type: f.fieldType || f.type || 'text',
        pageIndex: typeof f.pageIndex === 'number' ? f.pageIndex : 0,
        value: f.value != null ? f.value : '',
        options: Array.isArray(f.options) ? [...f.options] : [],
        deleted: false
      }));
      formState.deletedFieldNames = [];
      return formState.existingFields;
    } catch (err) {
      toast(`Could not inspect form fields: ${err.message}`, 'error', 3800);
      return [];
    }
  }

  function renderStudioModal() {
    const body = document.getElementById('fb-studio-main');
    if (!body) return;

    // Update theme accent bar
    const modalCard = document.querySelector('#modal-form-builder .fb-modal-card');
    if (modalCard) modalCard.style.setProperty('--fb-accent', formState.themeColor || '#2563eb');

    // Sync active tab pills
    document.querySelectorAll('#modal-form-builder .fb-tab-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.fbTab === activeTab);
    });

    // Show/hide right structural toolbar on Questions tab only
    const floatRail = document.getElementById('fb-floating-tools');
    if (floatRail) floatRail.style.display = activeTab === 'questions' ? 'flex' : 'none';

    const saveBtn = document.getElementById('btn-fb-build-pdf');
    if (saveBtn) {
      if (formState.mode === 'new') saveBtn.textContent = 'Create Form PDF';
      else if (formState.mode === 'modify_existing') saveBtn.textContent = 'Apply Form Changes';
      else saveBtn.textContent = 'Insert Form into PDF';
    }

    if (activeTab === 'questions') {
      renderQuestionsTab(body);
    } else if (activeTab === 'preview') {
      renderPreviewTab(body);
    } else {
      renderSettingsTab(body);
    }
  }

  function renderQuestionsTab(container) {
    const curPgNum = getLivePageIdx() + 1;
    const totalPgs = hasOpenDoc() ? global.engine.pages.length : 0;
    const clampedCustomPg = Math.max(1, Math.min(Math.max(1, totalPgs), formState.insertAtPageNum || curPgNum));
    formState.insertAtPageNum = clampedCustomPg;

    let html = `
      <div class="fb-header-card">
        <div class="fb-accent-bar"></div>
        <div class="fb-mode-row">
          <label class="fb-mode-label">Target:</label>
          <select id="fb-mode-select" class="cf-input fb-mode-select">
            <option value="new" ${formState.mode === 'new' ? 'selected' : ''}>New Standalone Form PDF</option>
            <option value="insert_after_current" ${formState.mode === 'insert_after_current' ? 'selected' : ''} ${hasOpenDoc() ? '' : 'disabled'}>Insert After Current Page (Page ${curPgNum})</option>
            <option value="insert_before_current" ${formState.mode === 'insert_before_current' ? 'selected' : ''} ${hasOpenDoc() ? '' : 'disabled'}>Insert Before Current Page (Page ${curPgNum})</option>
            <option value="prepend" ${formState.mode === 'prepend' ? 'selected' : ''} ${hasOpenDoc() ? '' : 'disabled'}>Insert at Beginning (Before Page 1)</option>
            <option value="append" ${formState.mode === 'append' ? 'selected' : ''} ${hasOpenDoc() ? '' : 'disabled'}>Append to End (After Page ${totalPgs || 1})</option>
            <option value="insert_after_page" ${formState.mode === 'insert_after_page' ? 'selected' : ''} ${hasOpenDoc() ? '' : 'disabled'}>Insert After Specific Page #...</option>
            <option value="modify_existing" ${formState.mode === 'modify_existing' ? 'selected' : ''} ${hasOpenDoc() ? '' : 'disabled'}>Modify Existing Form Fields (Open Document)</option>
          </select>
          ${formState.mode === 'insert_after_page' && hasOpenDoc() ? `
            <label class="fb-inline-lbl" style="white-space:nowrap;">After Page
              <input type="number" id="fb-insert-page-num" class="cf-input" style="width:70px;" min="0" max="${totalPgs}" value="${clampedCustomPg}" title="0 inserts at start; ${totalPgs} appends at end">
            </label>
          ` : ''}
        </div>
        ${hasOpenDoc() && formState.mode !== 'new' && formState.mode !== 'modify_existing' ? `<div class="fb-muted" style="font-size:11.5px;margin-bottom:6px;">Tip: You can also move inserted form pages to any position later using <strong>Pages &rarr; Arrange Page Matrix</strong>.</div>` : ''}
        <input type="text" id="fb-form-title" class="fb-title-input" value="${esc(formState.title)}" placeholder="Form Title">
        <input type="text" id="fb-form-desc" class="fb-desc-input" value="${esc(formState.description)}" placeholder="Form description or instructions (optional)">
      </div>
    `;

    // If Modify Existing mode has loaded AcroForm fields from the open PDF, render editable existing-fields section
    if (formState.mode === 'modify_existing') {
      const liveExisting = formState.existingFields.filter(f => !f.deleted);
      const scanBtnLabel = formState.autoScanRunning
        ? 'Scanning...'
        : ((liveExisting.length > 0 || formState.autoScanCompleted) ? 'Rescan Fields' : 'Auto-Scan Fields');
      const scanBtnClass = liveExisting.length === 0 ? 'btn btn-primary cf-btn-sm' : 'btn cf-btn-sm';
      html += `
        <div class="fb-existing-box">
          <div class="fb-existing-head">
            <div>
              <strong>Existing PDF Form Fields (${liveExisting.length})</strong>
              <div class="fb-muted">Edit default values, update dropdown choices, or delete fields from the current PDF. Use Auto-Scan to detect flat visual forms on any page.</div>
            </div>
            <div class="fb-existing-actions">
              <button type="button" class="${scanBtnClass}" id="btn-fb-auto-scan" ${formState.autoScanRunning ? 'disabled' : ''} title="Scan all pages of the open PDF for fillable visual form fields">${scanBtnLabel}</button>
              <button type="button" class="btn cf-btn-sm" id="btn-fb-reload-existing" title="Reload interactive AcroForm fields from the open PDF">Reload Fields</button>
            </div>
          </div>
      `;
      if (formState.autoScanStatusText) {
        html += `<div class="fb-scan-banner">${esc(formState.autoScanStatusText)}</div>`;
      }
      if (Array.isArray(formState.detectedCandidates) && formState.detectedCandidates.length > 0) {
        const checkedCount = formState.detectedCandidates.filter(c => c._selected !== false).length;
        html += `
          <div class="fb-detected-panel">
            <div class="fb-detected-head">
              <strong>Detected Fillable Fields (${formState.detectedCandidates.length})</strong>
              <div style="display:flex;gap:6px;align-items:center;">
                <button type="button" class="btn btn-primary cf-btn-sm" id="btn-fb-commit-detected" ${checkedCount === 0 ? 'disabled' : ''}>Convert &amp; Load ${checkedCount} Field(s)</button>
                <button type="button" class="btn cf-btn-sm" id="btn-fb-dismiss-detected">Dismiss</button>
              </div>
            </div>
            <div class="os-table-wrap" style="max-height:200px;overflow-y:auto;">
              <table class="os-mini-table">
                <thead>
                  <tr>
                    <th style="width:28px;"><input type="checkbox" id="fb-scan-check-all" ${checkedCount === formState.detectedCandidates.length ? 'checked' : ''}></th>
                    <th style="width:52px;">Page</th>
                    <th>Field Name (Editable)</th>
                    <th style="width:120px;">Type</th>
                  </tr>
                </thead>
                <tbody>
                  ${formState.detectedCandidates.map((c, ci) => `
                    <tr>
                      <td><input type="checkbox" class="fb-scan-cb" data-cand-idx="${ci}" ${c._selected !== false ? 'checked' : ''}></td>
                      <td>P${c.pageNumber}</td>
                      <td><input type="text" class="cf-input fb-scan-name" data-cand-idx="${ci}" value="${esc(c.name)}" style="padding:2px 6px;font-size:11.5px;"></td>
                      <td>
                        <select class="cf-input fb-scan-type" data-cand-idx="${ci}" style="padding:2px 6px;font-size:11.5px;">
                          <option value="text" ${c.fieldType === 'text' ? 'selected' : ''}>Text</option>
                          <option value="multiline" ${c.fieldType === 'multiline' ? 'selected' : ''}>Multiline</option>
                          <option value="checkbox" ${c.fieldType === 'checkbox' ? 'selected' : ''}>Checkbox</option>
                          <option value="date" ${c.fieldType === 'date' ? 'selected' : ''}>Date</option>
                          <option value="signature" ${c.fieldType === 'signature' ? 'selected' : ''}>Signature</option>
                        </select>
                      </td>
                    </tr>
                  `).join('')}
                </tbody>
              </table>
            </div>
          </div>
        `;
      }
      if (liveExisting.length === 0) {
        html += `<div class="fb-empty-note">No interactive AcroForm fields detected on the open PDF yet. Click <strong>Auto-Scan Fields</strong> above to detect flat visual forms across all pages, or add new questions below.</div>`;
      } else {
        html += `<div class="fb-existing-list">`;
        formState.existingFields.forEach((f, idx) => {
          if (f.deleted) return;
          html += `
            <div class="fb-existing-row" data-ex-idx="${idx}">
              <div class="fb-ex-meta">
                <span class="fb-ex-name">${esc(f.name)}</span>
                <span class="fb-ex-badge">Page ${f.pageIndex + 1} &bull; ${esc(f.type)}</span>
              </div>
              <div class="fb-ex-controls">
                ${f.type === 'checkbox'
                  ? `<label class="cf-check-row"><input type="checkbox" class="fb-ex-val" data-ex-idx="${idx}" ${f.value ? 'checked' : ''}><span>Checked by default</span></label>`
                  : `<input type="text" class="cf-input fb-ex-val" data-ex-idx="${idx}" value="${esc(f.value)}" placeholder="Default value">`
                }
                ${(f.type === 'dropdown' || f.type === 'listbox')
                  ? `<input type="text" class="cf-input fb-ex-opts" data-ex-idx="${idx}" value="${esc((f.options || []).join(', '))}" placeholder="Comma-separated options">`
                  : ''
                }
                <button type="button" class="btn cf-btn-sm fb-ex-del" data-ex-idx="${idx}" title="Remove field from PDF">Remove</button>
              </div>
            </div>
          `;
        });
        html += `</div>`;
      }
      html += `</div>`;
    }

    if (formState.items.length === 0) {
      html += `<div class="fb-empty-note">No new questions added yet. Click <strong>+ Question</strong> on the right toolbar to start building your form.</div>`;
    } else {
      formState.items.forEach((item, idx) => {
        html += renderQuestionCardHtml(item, idx);
      });
    }

    container.innerHTML = html;
    bindQuestionsEvents(container);
  }

  function renderQuestionCardHtml(item, idx) {
    const isStructural = item.type === 'section' || item.type === 'title_desc' || item.type === 'image';
    const badge = item.type === 'section'
      ? 'Section Break (New Page)'
      : (item.type === 'title_desc' ? 'Title & Description' : (item.type === 'image' ? 'Image Block' : `Question ${idx + 1}`));

    let bodyHtml = '';
    if (item.type === 'section' || item.type === 'title_desc') {
      bodyHtml = `
        <input type="text" class="cf-input fb-item-label" data-idx="${idx}" value="${esc(item.label)}" placeholder="${item.type === 'section' ? 'Section Title' : 'Heading / Instruction Title'}">
        <input type="text" class="cf-input fb-item-desc" data-idx="${idx}" value="${esc(item.description)}" placeholder="Optional description or instructions" style="margin-top:6px;">
      `;
    } else if (item.type === 'image') {
      const szMode = item.sizeMode || 'original';
      const imgAlign = item.align || 'center';
      const wPct = item.widthPct || 70;
      const hPt = item.heightPt || 160;
      const dimMeta = (item.naturalWidth && item.naturalHeight) ? `${item.naturalWidth} × ${item.naturalHeight} px` : '';
      bodyHtml = `
        <input type="text" class="cf-input fb-item-label" data-idx="${idx}" value="${esc(item.label)}" placeholder="Image caption (optional)">
        <div class="fb-img-upload-row">
          <input type="file" accept="image/*" class="fb-item-image-file" data-idx="${idx}">
          ${dimMeta ? `<span class="fb-muted" style="font-size:11px;">Natural: ${esc(dimMeta)}</span>` : `<span class="fb-muted">Upload PNG/JPG to embed in form</span>`}
        </div>
        ${item.imageDataUrl ? `
          <div class="fb-img-controls-row">
            <label class="fb-inline-lbl">Size
              <select class="cf-input fb-img-sizemode" data-idx="${idx}">
                <option value="original" ${szMode === 'original' ? 'selected' : ''}>Original Size (No Stretch)</option>
                <option value="small" ${szMode === 'small' ? 'selected' : ''}>Small (35% Width)</option>
                <option value="medium" ${szMode === 'medium' ? 'selected' : ''}>Medium (60% Width)</option>
                <option value="large" ${szMode === 'large' ? 'selected' : ''}>Large (85% Width)</option>
                <option value="fit" ${szMode === 'fit' ? 'selected' : ''}>Fit Full Width (100%)</option>
                <option value="stretch" ${szMode === 'stretch' ? 'selected' : ''}>Custom / Stretch</option>
              </select>
            </label>
            <label class="fb-inline-lbl">Align
              <select class="cf-input fb-img-align" data-idx="${idx}">
                <option value="left" ${imgAlign === 'left' ? 'selected' : ''}>Left</option>
                <option value="center" ${imgAlign === 'center' ? 'selected' : ''}>Center</option>
                <option value="right" ${imgAlign === 'right' ? 'selected' : ''}>Right</option>
              </select>
            </label>
            ${szMode === 'stretch' ? `
              <label class="fb-inline-lbl">W % <input type="number" class="cf-input fb-img-wpct" data-idx="${idx}" min="15" max="100" value="${wPct}" style="width:64px;"></label>
              <label class="fb-inline-lbl">H px <input type="number" class="cf-input fb-img-hpt" data-idx="${idx}" min="30" max="500" value="${hPt}" style="width:72px;"></label>
            ` : ''}
          </div>
          <div class="fb-img-thumb-stage" style="text-align:${imgAlign};">
            <img src="${item.imageDataUrl}" alt="Preview" style="${computePreviewImageStyle(item, 180)}">
          </div>
        ` : ''}
      `;
    } else {
      const typeOpts = QUESTION_TYPES.map(t => `<option value="${t.value}" ${item.type === t.value ? 'selected' : ''}>${t.label}</option>`).join('');
      bodyHtml = `
        <div class="fb-q-top-row">
          <input type="text" class="cf-input fb-item-label" data-idx="${idx}" value="${esc(item.label)}" placeholder="Question prompt">
          <select class="cf-input fb-item-type" data-idx="${idx}">${typeOpts}</select>
        </div>
        <input type="text" class="cf-input fb-item-desc" data-idx="${idx}" value="${esc(item.description)}" placeholder="Helper text / instructions (optional)" style="margin-top:6px;font-size:12px;">
      `;

      if (item.type === 'short_answer') {
        bodyHtml += `
          <div class="fb-q-sub-row">
            <input type="text" class="cf-input fb-item-default" data-idx="${idx}" value="${esc(item.defaultValue)}" placeholder="Default / placeholder text (optional)">
            <select class="cf-input fb-item-validation" data-idx="${idx}">
              <option value="" ${!item.validation ? 'selected' : ''}>Validation: Any text</option>
              <option value="Email" ${item.validation === 'Email' ? 'selected' : ''}>Email address</option>
              <option value="Number" ${item.validation === 'Number' ? 'selected' : ''}>Numeric only</option>
              <option value="Phone" ${item.validation === 'Phone' ? 'selected' : ''}>Phone number</option>
            </select>
          </div>
        `;
      } else if (item.type === 'multiple_choice' || item.type === 'checkboxes' || item.type === 'dropdown') {
        const optsList = (item.options || []).map((o, oi) => `
          <div class="fb-opt-row">
            <span class="fb-opt-bullet">${item.type === 'multiple_choice' ? '○' : (item.type === 'checkboxes' ? '☐' : `${oi + 1}.`)}</span>
            <input type="text" class="cf-input fb-opt-input" data-idx="${idx}" data-oi="${oi}" value="${esc(o)}">
            <button type="button" class="fb-icon-btn fb-opt-del" data-idx="${idx}" data-oi="${oi}" title="Remove option">&times;</button>
          </div>
        `).join('');
        bodyHtml += `<div class="fb-opts-wrap">${optsList}<button type="button" class="btn cf-btn-sm fb-opt-add" data-idx="${idx}" style="margin-top:4px;">+ Add Option</button></div>`;
      } else if (item.type === 'linear_scale' || item.type === 'rating') {
        bodyHtml += `
          <div class="fb-q-sub-row">
            <label class="fb-inline-lbl">Min <input type="number" class="cf-input fb-scale-min" data-idx="${idx}" min="0" max="1" value="${item.type === 'rating' ? 1 : (item.scaleMin ?? 1)}" ${item.type === 'rating' ? 'disabled' : ''}></label>
            <label class="fb-inline-lbl">Max <input type="number" class="cf-input fb-scale-max" data-idx="${idx}" min="3" max="10" value="${item.scaleMax || 5}"></label>
            <input type="text" class="cf-input fb-scale-low" data-idx="${idx}" value="${esc(item.lowLabel || '')}" placeholder="Low label (e.g. Poor)">
            <input type="text" class="cf-input fb-scale-high" data-idx="${idx}" value="${esc(item.highLabel || '')}" placeholder="High label (e.g. Excellent)">
          </div>
        `;
      } else if (item.type === 'mc_grid' || item.type === 'checkbox_grid') {
        bodyHtml += `
          <div class="fb-q-sub-row">
            <div style="flex:1;">
              <label class="fb-muted" style="display:block;margin-bottom:3px;">Rows (comma-separated)</label>
              <input type="text" class="cf-input fb-grid-rows" data-idx="${idx}" value="${esc((item.rows || []).join(', '))}" placeholder="Row 1, Row 2">
            </div>
            <div style="flex:1;">
              <label class="fb-muted" style="display:block;margin-bottom:3px;">Columns (comma-separated)</label>
              <input type="text" class="cf-input fb-grid-cols" data-idx="${idx}" value="${esc((item.columns || []).join(', '))}" placeholder="Poor, Average, Good">
            </div>
          </div>
        `;
      }
    }

    return `
      <div class="fb-question-card ${isStructural ? 'fb-structural-card' : ''}" data-idx="${idx}">
        <div class="fb-q-card-head">
          <span class="fb-q-badge">${badge}</span>
          <div class="fb-q-actions">
            ${!isStructural ? `<label class="fb-req-toggle"><input type="checkbox" class="fb-item-req" data-idx="${idx}" ${item.required ? 'checked' : ''}> Required</label>` : ''}
            <button type="button" class="fb-icon-btn fb-move-up" data-idx="${idx}" title="Move Up" ${idx === 0 ? 'disabled' : ''}>↑</button>
            <button type="button" class="fb-icon-btn fb-move-dn" data-idx="${idx}" title="Move Down" ${idx === formState.items.length - 1 ? 'disabled' : ''}>↓</button>
            <button type="button" class="fb-icon-btn fb-dup" data-idx="${idx}" title="Duplicate">⧉</button>
            <button type="button" class="fb-icon-btn fb-del" data-idx="${idx}" title="Delete">&times;</button>
          </div>
        </div>
        ${bodyHtml}
      </div>
    `;
  }

  function bindQuestionsEvents(container) {
    container.querySelector('#fb-mode-select')?.addEventListener('change', async (e) => {
      formState.mode = e.target.value;
      if (formState.mode === 'modify_existing' && formState.existingFields.length === 0) {
        await inspectOpenPdfFields();
      }
      renderStudioModal();
    });
    container.querySelector('#fb-insert-page-num')?.addEventListener('input', (e) => {
      const v = parseInt(e.target.value, 10);
      if (!isNaN(v) && v >= 0) formState.insertAtPageNum = v;
    });
    container.querySelector('#fb-form-title')?.addEventListener('input', (e) => { formState.title = e.target.value; });
    container.querySelector('#fb-form-desc')?.addEventListener('input', (e) => { formState.description = e.target.value; });

    container.querySelector('#btn-fb-reload-existing')?.addEventListener('click', async () => {
      const btn = container.querySelector('#btn-fb-reload-existing');
      if (btn) { btn.disabled = true; btn.textContent = 'Reloading...'; }
      const loaded = await inspectOpenPdfFields();
      if (loaded.length > 0) {
        toast(`Loaded ${loaded.length} interactive form field(s) from the open PDF.`, 'success', 2800);
      } else {
        formState.autoScanStatusText = 'No interactive AcroForm fields found yet — click "Auto-Scan Fields" to scan all pages for visual/flat form fields.';
        toast('No interactive AcroForm fields found. Click "Auto-Scan Fields" to scan for flat forms.', 'info', 3400);
      }
      renderStudioModal();
    });

    // ISS-061: Direct Auto-Scan / Rescan inside Modify Existing Form Fields
    container.querySelector('#btn-fb-auto-scan')?.addEventListener('click', async () => {
      if (!hasOpenDoc() || formState.autoScanRunning) return;
      formState.autoScanRunning = true;
      formState.autoScanStatusText = 'Scanning all pages for fillable form fields...';
      renderStudioModal();
      try {
        const pdfPack = await getOpenPdfBase64();
        if (!pdfPack || !pdfPack.base64) throw new Error('Open PDF bytes not available.');
        const pwd = (global.engine.docSecurity && global.engine.docSecurity.currentPassword) || null;
        const hdrs = { 'Content-Type': 'application/json' };
        if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;
        const resp = await fetch(apiEndpoint('/api/forms/auto-detect'), {
          method: 'POST',
          headers: hdrs,
          body: JSON.stringify({
            pdf_base64: pdfPack.base64,
            pageRange: 'all',
            currentPageIndex: getLivePageIdx(),
            password: pwd
          })
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) throw new Error(data.error || 'Auto-scan failed');

        // Refresh existing AcroForm list in sync too
        await inspectOpenPdfFields();
        const found = Array.isArray(data.fields) ? data.fields.map(f => ({ ...f, _selected: true })) : [];
        const priorCnt = Number(data.existingFieldsTotal || formState.existingFields.length || 0);
        const priorPgs = Array.isArray(data.existingFieldPages) ? data.existingFieldPages : [];
        const priorPgTxt = priorPgs.length ? ` (Page${priorPgs.length === 1 ? '' : 's'} ${priorPgs.join(', ')})` : '';
        formState.detectedCandidates = found;
        formState.autoScanCompleted = true;

        if (found.length > 0 && priorCnt > 0) {
          formState.autoScanStatusText = `Prior form fields found (${priorCnt} existing${priorPgTxt}). Also detected ${found.length} additional fillable field(s) — review below and click Convert & Load.`;
          toast(`Prior form fields found (${priorCnt}) + ${found.length} new candidate(s) detected.`, 'success', 3600);
        } else if (found.length > 0) {
          const candPgs = Array.from(new Set(found.map(f => f.pageNumber))).sort((a, b) => a - b);
          formState.autoScanStatusText = `Detected ${found.length} fillable field(s) across Page${candPgs.length === 1 ? '' : 's'} ${candPgs.join(', ')}. Review and click "Convert & Load" to edit them here.`;
          toast(`Detected ${found.length} fillable form field(s)!`, 'success', 3200);
        } else if (priorCnt > 0) {
          formState.autoScanStatusText = `Prior form fields found: ${priorCnt} interactive form field(s) already exist${priorPgTxt}. No additional flat fields detected across all ${data.pagesScanned || global.engine.pages.length} page(s).`;
          toast(`Prior form fields found (${priorCnt} field(s)) — no additional flat fields detected.`, 'info', 3600);
        } else {
          formState.autoScanStatusText = `Scanned all ${data.pagesScanned || global.engine.pages.length} page(s) — no interactive or flat fillable form fields were detected. You can add new questions below.`;
          toast('No fillable form fields detected across the document.', 'info', 3200);
        }
      } catch (err) {
        formState.autoScanStatusText = `Auto-scan error: ${err.message}`;
        toast(`Auto-scan failed: ${err.message}`, 'error', 4000);
      } finally {
        formState.autoScanRunning = false;
        renderStudioModal();
      }
    });

    container.querySelector('#fb-scan-check-all')?.addEventListener('change', (e) => {
      const checked = !!e.target.checked;
      formState.detectedCandidates.forEach(c => { c._selected = checked; });
      renderStudioModal();
    });
    container.querySelectorAll('.fb-scan-cb').forEach(cb => {
      cb.addEventListener('change', () => {
        const ci = parseInt(cb.dataset.candIdx, 10);
        if (formState.detectedCandidates[ci]) formState.detectedCandidates[ci]._selected = cb.checked;
        const selN = formState.detectedCandidates.filter(c => c._selected !== false).length;
        const commitBtn = container.querySelector('#btn-fb-commit-detected');
        if (commitBtn) {
          commitBtn.disabled = selN === 0;
          commitBtn.textContent = `Convert & Load ${selN} Field(s)`;
        }
      });
    });
    container.querySelectorAll('.fb-scan-name').forEach(inp => {
      inp.addEventListener('input', () => {
        const ci = parseInt(inp.dataset.candIdx, 10);
        if (formState.detectedCandidates[ci]) formState.detectedCandidates[ci].name = inp.value;
      });
    });
    container.querySelectorAll('.fb-scan-type').forEach(sel => {
      sel.addEventListener('change', () => {
        const ci = parseInt(sel.dataset.candIdx, 10);
        if (formState.detectedCandidates[ci]) formState.detectedCandidates[ci].fieldType = sel.value;
      });
    });
    container.querySelector('#btn-fb-dismiss-detected')?.addEventListener('click', () => {
      formState.detectedCandidates = [];
      renderStudioModal();
    });
    container.querySelector('#btn-fb-commit-detected')?.addEventListener('click', async () => {
      const chosen = formState.detectedCandidates
        .filter(c => c._selected !== false)
        .map(c => ({
          pageIndex: c.pageIndex,
          name: String(c.name || '').trim() || 'Field',
          fieldType: c.fieldType || 'text',
          rect: c.rect
        }));
      if (chosen.length === 0) return;
      const btn = container.querySelector('#btn-fb-commit-detected');
      if (btn) { btn.disabled = true; btn.textContent = 'Converting...'; }
      try {
        const pdfPack = await getOpenPdfBase64();
        if (!pdfPack || !pdfPack.base64) throw new Error('Open PDF bytes not available.');
        const pwd = (global.engine.docSecurity && global.engine.docSecurity.currentPassword) || null;
        const hdrs = { 'Content-Type': 'application/json' };
        if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;
        const resp = await fetch(apiEndpoint('/api/forms/commit-detected'), {
          method: 'POST',
          headers: hdrs,
          body: JSON.stringify({ pdf_base64: pdfPack.base64, fields: chosen, password: pwd })
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) throw new Error(data.error || 'Could not convert detected fields');
        if (data.updatedPdfBase64) {
          if (global.CommercialFeatures && typeof global.CommercialFeatures.applyMutatedPdf === 'function') {
            await global.CommercialFeatures.applyMutatedPdf(data.updatedPdfBase64, pdfPack.buffer, `Auto-Created ${data.fieldsCreated} Form Field(s)`);
          } else if (global.engine && typeof global.engine.applyNewPdfBytes === 'function') {
            const bin = atob(data.updatedPdfBase64);
            const u8 = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
            await global.engine.applyNewPdfBytes(u8.buffer);
          }
          formState.detectedCandidates = [];
          const reloaded = await inspectOpenPdfFields();
          formState.autoScanStatusText = `Converted ${data.fieldsCreated} field(s) into interactive AcroForm fields and loaded ${reloaded.length} editable field(s) below.`;
          toast(`Converted & loaded ${reloaded.length} editable form field(s)!`, 'success', 3600);
          renderStudioModal();
        }
      } catch (err) {
        toast(`Convert fields failed: ${err.message}`, 'error', 4000);
        renderStudioModal();
      }
    });

    container.querySelectorAll('.fb-ex-val').forEach(el => {
      const idx = parseInt(el.dataset.exIdx, 10);
      el.addEventListener(el.type === 'checkbox' ? 'change' : 'input', () => {
        if (formState.existingFields[idx]) {
          formState.existingFields[idx].value = el.type === 'checkbox' ? el.checked : el.value;
        }
      });
    });
    container.querySelectorAll('.fb-ex-opts').forEach(el => {
      const idx = parseInt(el.dataset.exIdx, 10);
      el.addEventListener('input', () => {
        if (formState.existingFields[idx]) {
          formState.existingFields[idx].options = el.value.split(',').map(s => s.trim()).filter(Boolean);
        }
      });
    });
    container.querySelectorAll('.fb-ex-del').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.exIdx, 10);
        const f = formState.existingFields[idx];
        if (f) {
          f.deleted = true;
          if (f.name && !formState.deletedFieldNames.includes(f.name)) {
            formState.deletedFieldNames.push(f.name);
          }
          renderStudioModal();
        }
      });
    });

    container.querySelectorAll('.fb-item-label').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].label = el.value; });
    });
    container.querySelectorAll('.fb-item-desc').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].description = el.value; });
    });
    container.querySelectorAll('.fb-item-type').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => {
        if (formState.items[idx]) {
          formState.items[idx].type = el.value;
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-item-req').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => { if (formState.items[idx]) formState.items[idx].required = el.checked; });
    });
    container.querySelectorAll('.fb-item-default').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].defaultValue = el.value; });
    });
    container.querySelectorAll('.fb-item-validation').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => { if (formState.items[idx]) formState.items[idx].validation = el.value; });
    });
    container.querySelectorAll('.fb-opt-input').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      const oi = parseInt(el.dataset.oi, 10);
      el.addEventListener('input', () => {
        if (formState.items[idx] && Array.isArray(formState.items[idx].options)) {
          formState.items[idx].options[oi] = el.value;
        }
      });
    });
    container.querySelectorAll('.fb-opt-add').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.idx, 10);
        if (formState.items[idx]) {
          formState.items[idx].options = formState.items[idx].options || [];
          formState.items[idx].options.push(`Option ${formState.items[idx].options.length + 1}`);
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-opt-del').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.idx, 10);
        const oi = parseInt(btn.dataset.oi, 10);
        if (formState.items[idx] && formState.items[idx].options.length > 1) {
          formState.items[idx].options.splice(oi, 1);
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-scale-min').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => { if (formState.items[idx]) formState.items[idx].scaleMin = parseInt(el.value, 10) || 1; });
    });
    container.querySelectorAll('.fb-scale-max').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => { if (formState.items[idx]) formState.items[idx].scaleMax = Math.max(3, Math.min(10, parseInt(el.value, 10) || 5)); });
    });
    container.querySelectorAll('.fb-scale-low').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].lowLabel = el.value; });
    });
    container.querySelectorAll('.fb-scale-high').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].highLabel = el.value; });
    });
    container.querySelectorAll('.fb-grid-rows').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].rows = el.value.split(',').map(s => s.trim()).filter(Boolean); });
    });
    container.querySelectorAll('.fb-grid-cols').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => { if (formState.items[idx]) formState.items[idx].columns = el.value.split(',').map(s => s.trim()).filter(Boolean); });
    });
    container.querySelectorAll('.fb-item-image-file').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => {
        const f = el.files && el.files[0];
        if (!f) return;
        const rdr = new FileReader();
        rdr.onload = () => {
          const dataUrl = String(rdr.result || '');
          if (!formState.items[idx]) return;
          formState.items[idx].imageDataUrl = dataUrl;
          if (!formState.items[idx].sizeMode) formState.items[idx].sizeMode = 'original';
          if (!formState.items[idx].align) formState.items[idx].align = 'center';
          const probe = new Image();
          probe.onload = () => {
            if (formState.items[idx]) {
              formState.items[idx].naturalWidth = probe.naturalWidth || 0;
              formState.items[idx].naturalHeight = probe.naturalHeight || 0;
              if (!formState.items[idx].heightPt && probe.naturalHeight) {
                formState.items[idx].heightPt = Math.max(40, Math.min(260, Math.round(probe.naturalHeight * 0.75)));
              }
            }
            renderStudioModal();
          };
          probe.onerror = () => renderStudioModal();
          probe.src = dataUrl;
        };
        rdr.readAsDataURL(f);
      });
    });
    container.querySelectorAll('.fb-img-sizemode').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => {
        if (formState.items[idx]) {
          formState.items[idx].sizeMode = el.value;
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-img-align').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('change', () => {
        if (formState.items[idx]) {
          formState.items[idx].align = el.value;
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-img-wpct').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => {
        if (formState.items[idx]) {
          formState.items[idx].widthPct = Math.max(15, Math.min(100, parseInt(el.value, 10) || 70));
          const stageImg = container.querySelector(`.fb-question-card[data-idx="${idx}"] .fb-img-thumb-stage img`);
          if (stageImg) stageImg.setAttribute('style', computePreviewImageStyle(formState.items[idx], 180));
        }
      });
    });
    container.querySelectorAll('.fb-img-hpt').forEach(el => {
      const idx = parseInt(el.dataset.idx, 10);
      el.addEventListener('input', () => {
        if (formState.items[idx]) {
          formState.items[idx].heightPt = Math.max(30, Math.min(500, parseInt(el.value, 10) || 160));
          const stageImg = container.querySelector(`.fb-question-card[data-idx="${idx}"] .fb-img-thumb-stage img`);
          if (stageImg) stageImg.setAttribute('style', computePreviewImageStyle(formState.items[idx], 180));
        }
      });
    });

    container.querySelectorAll('.fb-move-up').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.idx, 10);
        if (idx > 0) {
          const tmp = formState.items[idx - 1];
          formState.items[idx - 1] = formState.items[idx];
          formState.items[idx] = tmp;
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-move-dn').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.idx, 10);
        if (idx < formState.items.length - 1) {
          const tmp = formState.items[idx + 1];
          formState.items[idx + 1] = formState.items[idx];
          formState.items[idx] = tmp;
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-dup').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.idx, 10);
        const orig = formState.items[idx];
        if (orig) {
          const copy = JSON.parse(JSON.stringify(orig));
          copy.id = nextId();
          formState.items.splice(idx + 1, 0, copy);
          renderStudioModal();
        }
      });
    });
    container.querySelectorAll('.fb-del').forEach(btn => {
      btn.addEventListener('click', () => {
        const idx = parseInt(btn.dataset.idx, 10);
        formState.items.splice(idx, 1);
        renderStudioModal();
      });
    });
  }

  function computePreviewImageStyle(item, maxCapPx = 360) {
    const mode = item.sizeMode || 'original';
    const base = 'display:inline-block;border-radius:6px;border:1px solid var(--border);';
    if (mode === 'stretch') {
      const wp = Math.max(15, Math.min(100, Number(item.widthPct) || 70));
      const hp = Math.max(30, Math.min(maxCapPx, Number(item.heightPt) || 160));
      return `${base}width:${wp}%;height:${hp}px;object-fit:fill;`;
    }
    if (mode === 'small') return `${base}width:35%;height:auto;max-width:100%;object-fit:contain;`;
    if (mode === 'medium') return `${base}width:60%;height:auto;max-width:100%;object-fit:contain;`;
    if (mode === 'large') return `${base}width:85%;height:auto;max-width:100%;object-fit:contain;`;
    if (mode === 'fit') return `${base}width:100%;height:auto;object-fit:contain;`;
    const natW = item.naturalWidth ? `width:${item.naturalWidth}px;` : 'width:auto;';
    return `${base}${natW}max-width:100%;max-height:${maxCapPx}px;height:auto;object-fit:contain;`;
  }

  function renderPreviewTab(container) {
    let qn = 0;
    const logoHpx = { compact: 36, standard: 50, large: 64 }[formState.logoSize || 'standard'] || 50;
    const logoHtml = formState.companyLogoDataUrl ? `
      <div class="fb-preview-logo-bar" style="text-align:${esc(formState.logoAlign || 'left')};">
        <img src="${formState.companyLogoDataUrl}" alt="Company Logo" style="max-height:${logoHpx}px;max-width:220px;width:auto;height:auto;object-fit:contain;">
        <div class="fb-muted" style="font-size:10.5px;margin-top:2px;">Logo: ${formState.logoPlacement === 'every_page' ? 'Every Page' : 'First Page Only'}</div>
      </div>
    ` : '';
    const wmPreviewHtml = formState.watermarkText ? `
      <div class="fb-preview-watermark" style="color:${esc(formState.watermarkColor || '#dc2626')};opacity:${Math.max(0.08, Math.min(0.4, Number(formState.watermarkOpacity) || 0.16))};">${esc(formState.watermarkText)}</div>
    ` : '';

    let html = `
      <div class="fb-preview-sheet" style="position:relative;overflow:hidden;">
        ${wmPreviewHtml}
        ${logoHtml}
        <div class="fb-preview-header">
          <h3>${esc(formState.title || 'Untitled Form')}</h3>
          ${formState.description ? `<p>${esc(formState.description)}</p>` : ''}
        </div>
    `;
    formState.items.forEach(item => {
      if (item.type === 'section') {
        html += `<div class="fb-preview-section"><strong>${esc(item.label || 'New Section')}</strong>${item.description ? `<div>${esc(item.description)}</div>` : ''}</div>`;
        return;
      }
      if (item.type === 'title_desc') {
        html += `<div class="fb-preview-note"><strong>${esc(item.label || '')}</strong>${item.description ? `<div>${esc(item.description)}</div>` : ''}</div>`;
        return;
      }
      if (item.type === 'image') {
        const align = item.align || 'center';
        const safeImgUrl = (item.imageDataUrl && (!window.PdfInputValidator || window.PdfInputValidator.isSafeImageDataUrl(item.imageDataUrl)))
          ? item.imageDataUrl
          : '';
        html += `<div class="fb-preview-q">${item.label ? `<label class="fb-preview-lbl">${esc(item.label)}</label>` : ''}${safeImgUrl ? `<div style="text-align:${esc(align)};margin-top:6px;"><img src="${esc(safeImgUrl)}" style="${computePreviewImageStyle(item, 360)}"></div>` : '<span class="fb-muted">(Image placeholder)</span>'}</div>`;
        return;
      }
      qn++;
      let fieldHtml = '';
      if (item.type === 'short_answer') fieldHtml = `<input type="text" class="cf-input" value="${esc(item.defaultValue)}" placeholder="Short answer text">`;
      else if (item.type === 'paragraph') fieldHtml = `<textarea class="cf-textarea" rows="3" placeholder="Long answer text">${esc(item.defaultValue)}</textarea>`;
      else if (item.type === 'multiple_choice') {
        fieldHtml = (item.options || []).map(o => `<label class="cf-check-row"><input type="radio" name="pv_${item.id}"><span>${esc(o)}</span></label>`).join('');
      } else if (item.type === 'checkboxes') {
        fieldHtml = (item.options || []).map(o => `<label class="cf-check-row"><input type="checkbox"><span>${esc(o)}</span></label>`).join('');
      } else if (item.type === 'dropdown') {
        fieldHtml = `<select class="cf-input">${(item.options || []).map(o => `<option>${esc(o)}</option>`).join('')}</select>`;
      } else if (item.type === 'linear_scale' || item.type === 'rating') {
        const lo = item.type === 'rating' ? 1 : (item.scaleMin ?? 1);
        const hi = item.scaleMax || 5;
        let pts = '';
        for (let v = lo; v <= hi; v++) pts += `<label style="display:inline-flex;flex-direction:column;align-items:center;gap:4px;font-size:12px;"><span>${v}${item.type === 'rating' ? ' ★' : ''}</span><input type="radio" name="pv_${item.id}"></label>`;
        fieldHtml = `<div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;"><span class="fb-muted">${esc(item.lowLabel || '')}</span>${pts}<span class="fb-muted">${esc(item.highLabel || '')}</span></div>`;
      } else if (item.type === 'mc_grid' || item.type === 'checkbox_grid') {
        const tInp = item.type === 'mc_grid' ? 'radio' : 'checkbox';
        const ths = (item.columns || []).map(c => `<th>${esc(c)}</th>`).join('');
        const trs = (item.rows || []).map((r, ri) => `<tr><td>${esc(r)}</td>${(item.columns || []).map(() => `<td style="text-align:center;"><input type="${tInp}" name="pv_${item.id}_${ri}"></td>`).join('')}</tr>`).join('');
        fieldHtml = `<table class="fb-preview-table"><thead><tr><th></th>${ths}</tr></thead><tbody>${trs}</tbody></table>`;
      } else if (item.type === 'date') fieldHtml = `<input type="date" class="cf-input" style="max-width:200px;">`;
      else if (item.type === 'time') fieldHtml = `<input type="time" class="cf-input" style="max-width:180px;">`;
      else if (item.type === 'signature') fieldHtml = `<div class="fb-preview-sig">Signature / Approval Field</div>`;

      html += `
        <div class="fb-preview-q">
          <label class="fb-preview-lbl">${qn}. ${esc(item.label || 'Question')} ${item.required ? '<span style="color:#dc2626;">*</span>' : ''}</label>
          ${item.description ? `<div class="fb-muted" style="margin-bottom:6px;">${esc(item.description)}</div>` : ''}
          ${fieldHtml}
        </div>
      `;
    });
    html += `</div>`;
    container.innerHTML = html;
  }

  function renderSettingsTab(container) {
    const curHex = String(formState.themeColor || '#2563eb').toLowerCase();
    const isCustomHex = !THEME_SWATCHES.some(h => h.toLowerCase() === curHex);
    const swatches = THEME_SWATCHES.map(hex =>
      `<button type="button" class="fb-swatch ${curHex === hex.toLowerCase() ? 'active' : ''}" data-hex="${hex}" style="background:${hex};" title="${hex}"></button>`
    ).join('');
    container.innerHTML = `
      <div class="fb-settings-card">
        <h4>Theme &amp; Appearance</h4>
        <div class="cf-field" style="margin-top:8px;">
          <label>Form Accent Color</label>
          <div class="fb-swatch-row">
            ${swatches}
            <label class="fb-custom-color-box ${isCustomHex ? 'active' : ''}" title="Choose Custom Accent Color">
              <input type="color" id="fb-custom-theme-color" value="${esc(curHex)}" aria-label="Choose custom form color">
              <span class="fb-custom-color-preview" id="fb-custom-color-preview" style="background:${esc(curHex)};"></span>
            </label>
            <span class="fb-custom-color-hex" id="fb-custom-color-hex">${esc(curHex.toUpperCase())}</span>
          </div>
          <div class="fb-muted" style="font-size:11.5px;margin-top:5px;">Pick a preset swatch or click the square box to choose any custom color.</div>
        </div>
        <div class="cf-grid-2" style="margin-top:12px;">
          <div class="cf-field">
            <label for="fb-set-font">Font Style</label>
            <select id="fb-set-font" class="cf-input">
              <option value="helv" ${formState.fontFamily === 'helv' ? 'selected' : ''}>Helvetica / Sans-Serif (Modern)</option>
              <option value="times" ${formState.fontFamily === 'times' ? 'selected' : ''}>Times / Serif (Formal)</option>
              <option value="cour" ${formState.fontFamily === 'cour' ? 'selected' : ''}>Courier / Monospace (Technical)</option>
            </select>
          </div>
          <div class="cf-field">
            <label for="fb-set-pagesize">PDF Page Size</label>
            <select id="fb-set-pagesize" class="cf-input">
              <option value="a4" ${formState.pageSize === 'a4' ? 'selected' : ''}>A4 (210 × 297 mm)</option>
              <option value="letter" ${formState.pageSize === 'letter' ? 'selected' : ''}>US Letter (8.5 × 11 in)</option>
            </select>
          </div>
        </div>
        <div class="cf-field" style="margin-top:12px;">
          <label for="fb-set-footer">Footer / Confirmation Note</label>
          <input type="text" id="fb-set-footer" class="cf-input" value="${esc(formState.footerNote)}" placeholder="e.g. Thank you! Please save and return this PDF form.">
        </div>
      </div>

      <div class="fb-settings-card" style="margin-top:14px;">
        <h4>Company Logo (Auto-Trimmed Header Band)</h4>
        <div class="fb-muted" style="font-size:12px;margin:4px 0 10px;">Uploaded logo whitespace is auto-trimmed to a clean standard top-header size, and the Form Title shifts down automatically so they never overlap.</div>
        <div class="fb-logo-upload-bar">
          <input type="file" id="fb-set-logo-file" accept="image/*">
          ${formState.companyLogoDataUrl ? `<button type="button" class="btn cf-btn-sm" id="btn-fb-remove-logo">Remove Logo</button>` : ''}
        </div>
        ${formState.companyLogoDataUrl ? `
          <div class="fb-logo-preview-box">
            <img src="${formState.companyLogoDataUrl}" alt="Company Logo">
          </div>
        ` : ''}
        <div class="cf-grid-2" style="margin-top:10px;">
          <div class="cf-field">
            <label for="fb-set-logo-placement">Show Logo On</label>
            <select id="fb-set-logo-placement" class="cf-input">
              <option value="first_page" ${formState.logoPlacement === 'first_page' ? 'selected' : ''}>First Page Only</option>
              <option value="every_page" ${formState.logoPlacement === 'every_page' ? 'selected' : ''}>Every Page of the Form</option>
            </select>
          </div>
          <div class="cf-field">
            <label for="fb-set-logo-align">Logo Alignment &amp; Size</label>
            <div style="display:flex;gap:6px;">
              <select id="fb-set-logo-align" class="cf-input">
                <option value="left" ${formState.logoAlign === 'left' ? 'selected' : ''}>Left</option>
                <option value="center" ${formState.logoAlign === 'center' ? 'selected' : ''}>Center</option>
                <option value="right" ${formState.logoAlign === 'right' ? 'selected' : ''}>Right</option>
              </select>
              <select id="fb-set-logo-size" class="cf-input">
                <option value="compact" ${formState.logoSize === 'compact' ? 'selected' : ''}>Compact</option>
                <option value="standard" ${formState.logoSize === 'standard' ? 'selected' : ''}>Standard</option>
                <option value="large" ${formState.logoSize === 'large' ? 'selected' : ''}>Large</option>
              </select>
            </div>
          </div>
        </div>
      </div>

      <div class="fb-settings-card" style="margin-top:14px;">
        <h4>Form Watermark (Optional)</h4>
        <div class="fb-muted" style="font-size:12px;margin:4px 0 10px;">Stamp a translucent diagonal watermark across form pages (e.g. CONFIDENTIAL, DRAFT). You can also add or edit watermarks anytime using the main toolbar Watermark tool.</div>
        <div class="cf-grid-2">
          <div class="cf-field">
            <label for="fb-set-wm-text">Watermark Text</label>
            <input type="text" id="fb-set-wm-text" class="cf-input" value="${esc(formState.watermarkText)}" placeholder="Leave blank for none (e.g. CONFIDENTIAL)">
          </div>
          <div class="cf-field">
            <label>Color &amp; Opacity</label>
            <div style="display:flex;align-items:center;gap:8px;">
              <input type="color" id="fb-set-wm-color" value="${esc(formState.watermarkColor || '#dc2626')}" style="width:38px;height:32px;border:1px solid var(--border);border-radius:6px;padding:2px;cursor:pointer;">
              <input type="range" id="fb-set-wm-opacity" min="0.08" max="0.40" step="0.02" value="${formState.watermarkOpacity || 0.16}" style="flex:1;">
              <span id="fb-set-wm-op-val" class="fb-muted" style="font-size:12px;min-width:34px;">${Math.round((formState.watermarkOpacity || 0.16) * 100)}%</span>
            </div>
          </div>
        </div>
      </div>
    `;
    container.querySelectorAll('.fb-swatch').forEach(btn => {
      btn.addEventListener('click', () => {
        formState.themeColor = btn.dataset.hex;
        themeFlags.themeColorChanged = true;
        renderStudioModal();
      });
    });
    const customColInp = container.querySelector('#fb-custom-theme-color');
    if (customColInp) {
      customColInp.addEventListener('input', (e) => {
        const hex = String(e.target.value || '#2563eb').toLowerCase();
        formState.themeColor = hex;
        themeFlags.themeColorChanged = true;
        const pv = container.querySelector('#fb-custom-color-preview');
        const hx = container.querySelector('#fb-custom-color-hex');
        const box = customColInp.closest('.fb-custom-color-box');
        if (pv) pv.style.background = hex;
        if (hx) hx.textContent = hex.toUpperCase();
        if (box) box.classList.add('active');
        container.querySelectorAll('.fb-swatch.active').forEach(s => s.classList.remove('active'));
        const modal = document.getElementById('modal-form-builder');
        if (modal) modal.style.setProperty('--fb-accent', hex);
      });
      customColInp.addEventListener('change', () => renderStudioModal());
    }
    container.querySelector('#fb-set-font')?.addEventListener('change', (e) => {
      formState.fontFamily = e.target.value;
      themeFlags.fontChanged = true;
    });
    container.querySelector('#fb-set-pagesize')?.addEventListener('change', (e) => { formState.pageSize = e.target.value; });
    container.querySelector('#fb-set-footer')?.addEventListener('input', (e) => {
      formState.footerNote = e.target.value;
      themeFlags.footerChanged = true;
    });

    container.querySelector('#fb-set-logo-file')?.addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      if (!f) return;
      const rdr = new FileReader();
      rdr.onload = () => {
        formState.companyLogoDataUrl = String(rdr.result || '');
        renderStudioModal();
      };
      rdr.readAsDataURL(f);
    });
    container.querySelector('#btn-fb-remove-logo')?.addEventListener('click', () => {
      formState.companyLogoDataUrl = '';
      renderStudioModal();
    });
    container.querySelector('#fb-set-logo-placement')?.addEventListener('change', (e) => { formState.logoPlacement = e.target.value; });
    container.querySelector('#fb-set-logo-align')?.addEventListener('change', (e) => { formState.logoAlign = e.target.value; });
    container.querySelector('#fb-set-logo-size')?.addEventListener('change', (e) => { formState.logoSize = e.target.value; });

    container.querySelector('#fb-set-wm-text')?.addEventListener('input', (e) => {
      formState.watermarkText = e.target.value;
      themeFlags.watermarkChanged = true;
    });
    container.querySelector('#fb-set-wm-color')?.addEventListener('input', (e) => {
      formState.watermarkColor = e.target.value;
      themeFlags.watermarkChanged = true;
    });
    container.querySelector('#fb-set-wm-opacity')?.addEventListener('input', (e) => {
      formState.watermarkOpacity = parseFloat(e.target.value) || 0.16;
      themeFlags.watermarkChanged = true;
      const lbl = container.querySelector('#fb-set-wm-op-val');
      if (lbl) lbl.textContent = `${Math.round(formState.watermarkOpacity * 100)}%`;
    });
  }

  async function submitBuildForm() {
    const btn = document.getElementById('btn-fb-build-pdf');
    if (btn) { btn.disabled = true; btn.textContent = 'Building Interactive PDF Form...'; }
    try {
      const liveCurPageIdx = getLivePageIdx();
      const payload = {
        mode: formState.mode,
        title: formState.title,
        description: formState.description,
        footerNote: formState.footerNote,
        themeColor: formState.themeColor,
        fontFamily: formState.fontFamily,
        fontSize: formState.fontSize,
        pageSize: formState.pageSize,
        companyLogoDataUrl: formState.companyLogoDataUrl || '',
        logoPlacement: formState.logoPlacement || 'first_page',
        logoAlign: formState.logoAlign || 'left',
        logoSize: formState.logoSize || 'standard',
        watermarkText: formState.watermarkText || '',
        watermarkColor: formState.watermarkColor || '#dc2626',
        watermarkOpacity: formState.watermarkOpacity || 0.16,
        applyThemeChanges: Boolean(
          themeFlags.themeColorChanged ||
          themeFlags.fontChanged ||
          themeFlags.footerChanged ||
          themeFlags.watermarkChanged ||
          formState.companyLogoDataUrl
        ),
        themeColorChanged: themeFlags.themeColorChanged,
        fontChanged: themeFlags.fontChanged,
        footerChanged: themeFlags.footerChanged,
        watermarkChanged: themeFlags.watermarkChanged,
        items: formState.items,
        existingFieldEdits: formState.existingFields.filter(f => !f.deleted),
        deletedFieldNames: formState.deletedFieldNames,
        insertAfterPage: liveCurPageIdx,
        insertAtPageNum: formState.insertAtPageNum
      };

      let prevBuf = null;
      if (formState.mode !== 'new' && hasOpenDoc()) {
        const pack = await getOpenPdfBase64();
        if (pack) {
          payload.pdf_base64 = pack.base64;
          prevBuf = pack.buffer;
        }
        payload.password = (global.engine.docSecurity && global.engine.docSecurity.currentPassword) || null;
      }

      const hdrs = { 'Content-Type': 'application/json' };
      if (global._sessionToken) hdrs['X-Session-Token'] = global._sessionToken;

      const resp = await fetch(apiEndpoint('/api/forms/build'), {
        method: 'POST',
        headers: hdrs,
        body: JSON.stringify(payload)
      });
      const data = await resp.json();
      if (!resp.ok || !data.success || !data.updatedPdfBase64) {
        throw new Error((data && data.error) || `Server error (${resp.status})`);
      }

      const bin = atob(data.updatedPdfBase64);
      const u8 = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);

      const modal = document.getElementById('modal-form-builder');
      if (modal) modal.classList.remove('active');

      if (formState.mode === 'new' || !hasOpenDoc()) {
        // Load standalone created interactive form directly into the PDF Editor workspace!
        const fileName = data.filename || `${(formState.title || 'form').replace(/[^a-z0-9_-]+/gi, '_')}.pdf`;
        const fileObj = new File([u8], fileName, { type: 'application/pdf' });
        if (typeof global.loadPDFFile === 'function') {
          await global.loadPDFFile(fileObj);
        } else if (global.engine && typeof global.engine.loadPDF === 'function') {
          await global.engine.loadPDF(u8.buffer, fileName);
          if (typeof global.renderAllPages === 'function') await global.renderAllPages(true);
          if (typeof global.renderThumbnails === 'function') await global.renderThumbnails();
        }
        toast(`Created interactive form "${fileName}" (${data.widgetsCreated || 0} fillable fields)!`, 'success', 4200);
      } else {
        // Apply seamlessly into open document (and keep streaming server store synchronized!)
        if (global.CommercialFeatures && typeof global.CommercialFeatures.applyMutatedPdfExternal === 'function') {
          await global.CommercialFeatures.applyMutatedPdfExternal(
            data.updatedPdfBase64,
            prevBuf,
            `Form Studio (${formState.mode}: ${data.widgetsCreated || 0} added, ${data.fieldsModified || 0} modified)`
          );
        } else if (global.engine && typeof global.engine.applyNewPdfBytes === 'function') {
          await global.engine.applyNewPdfBytes(u8.buffer);
          if (typeof global.renderAllPages === 'function') await global.renderAllPages(true);
          if (typeof global.renderThumbnails === 'function') await global.renderThumbnails();
        }
        const themeTxt = data.themeAppliedPages ? `, theme updated on ${data.themeAppliedPages} page(s)` : '';
        toast(`Form applied (${data.widgetsCreated || 0} field(s) created, ${data.fieldsModified || 0} updated, ${data.fieldsDeleted || 0} removed${themeTxt})!`, 'success', 4200);
      }
      themeFlags = { themeColorChanged: false, fontChanged: false, footerChanged: false, watermarkChanged: false };
    } catch (err) {
      toast(`Form Builder error: ${err.message}`, 'error', 4500);
    } finally {
      if (btn) btn.disabled = false;
      renderStudioModal();
    }
  }

  async function openFormStudio(initialMode = 'new') {
    activeTab = 'questions';
    formState.mode = initialMode;
    formState.detectedCandidates = [];
    formState.autoScanStatusText = '';
    formState.autoScanRunning = false;
    formState.autoScanCompleted = false;
    themeFlags = { themeColorChanged: false, fontChanged: false, footerChanged: false, watermarkChanged: false };
    if (initialMode === 'modify_existing') {
      if (!hasOpenDoc()) {
        toast('Open a PDF form document first to modify its fields.', 'warning', 3200);
        return;
      }
      formState.title = (global.engine && global.engine.fileName ? global.engine.fileName.replace(/\.pdf$/i, '') : 'Modified Form');
      formState.items = [];
      await inspectOpenPdfFields();
    } else {
      if (initialMode !== 'new' && !hasOpenDoc()) {
        formState.mode = 'new';
      }
      if (formState.items.length === 0) {
        seedDefaultQuestions();
      }
    }
    const modal = document.getElementById('modal-form-builder');
    if (modal) modal.classList.add('active');
    renderStudioModal();
  }

  function wireFormBuilder() {
    document.getElementById('btn-forms-create-new')?.addEventListener('click', () => openFormStudio('new'));
    document.getElementById('btn-forms-insert-doc')?.addEventListener('click', () => {
      if (!hasOpenDoc()) {
        toast('Open a PDF document first to insert a form into it (or choose Create New Form).', 'warning', 3200);
        return;
      }
      openFormStudio('insert_after_current');
    });
    document.getElementById('btn-forms-modify-existing')?.addEventListener('click', () => openFormStudio('modify_existing'));
    document.getElementById('btn-forms-fill-existing')?.addEventListener('click', () => {
      if (global.CommercialFeatures && typeof global.CommercialFeatures.activateAcroFormMode === 'function') {
        global.CommercialFeatures.activateAcroFormMode(false);
      } else {
        document.getElementById('btn-insert-acroforms')?.click();
      }
    });

    document.querySelectorAll('#modal-form-builder .fb-tab-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        activeTab = btn.dataset.fbTab || 'questions';
        renderStudioModal();
      });
    });

    document.getElementById('btn-fb-add-question')?.addEventListener('click', () => {
      formState.items.push(makeDefaultQuestion('short_answer', `Question ${formState.items.length + 1}`));
      renderStudioModal();
    });
    document.getElementById('btn-fb-add-title')?.addEventListener('click', () => {
      formState.items.push({ id: nextId(), type: 'title_desc', label: 'Section Instructions', description: 'Enter instructions or notes here.' });
      renderStudioModal();
    });
    document.getElementById('btn-fb-add-section')?.addEventListener('click', () => {
      formState.items.push({ id: nextId(), type: 'section', label: 'Section 2', description: 'New page section' });
      renderStudioModal();
    });
    document.getElementById('btn-fb-add-image')?.addEventListener('click', () => {
      formState.items.push({
        id: nextId(),
        type: 'image',
        label: 'Reference Image',
        imageDataUrl: '',
        sizeMode: 'original',
        align: 'center',
        widthPct: 70,
        heightPt: 160,
        naturalWidth: 0,
        naturalHeight: 0
      });
      renderStudioModal();
    });
    document.getElementById('btn-fb-import-existing')?.addEventListener('click', async () => {
      const fields = await inspectOpenPdfFields();
      if (fields.length > 0) {
        formState.mode = 'modify_existing';
        toast(`Loaded ${fields.length} existing form field(s) from the open PDF.`, 'success', 3000);
        renderStudioModal();
      } else {
        toast('No existing AcroForm fields found in the open PDF.', 'info', 2800);
      }
    });

    document.getElementById('btn-fb-build-pdf')?.addEventListener('click', submitBuildForm);
    document.querySelectorAll('[data-close-modal="modal-form-builder"]').forEach(btn => {
      btn.addEventListener('click', () => {
        const m = document.getElementById('modal-form-builder');
        if (m) m.classList.remove('active');
      });
    });
  }

  document.addEventListener('DOMContentLoaded', wireFormBuilder);

  global.FormBuilderStudio = {
    open: openFormStudio,
    getState: () => formState
  };
})(window);
