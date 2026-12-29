/**
 * PDF Editor — Pro Landing Page Controller & PDF User Metadata Utility
 * Handles mandatory Full Name & E-mail onboarding, privacy exclusion toggle,
 * seamless transition into the main editor, and standards-compliant PDF Info metadata updates.
 */
(function () {
  'use strict';

  const EMAIL_REGEX = /^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*\.[a-zA-Z]{2,}$/;

  let activeProfile = null;

  function sanitizeText(str, maxLen) {
    return String(str || '')
      .replace(/[\x00-\x1f\x7f]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, maxLen || 120);
  }

  function getLandingUserProfile() {
    if (!activeProfile) return null;
    return {
      fullName: activeProfile.fullName,
      email: activeProfile.email,
      excludeEmailFromPdf: Boolean(activeProfile.excludeEmailFromPdf),
      submittedAt: activeProfile.submittedAt
    };
  }
  window.getLandingUserProfile = getLandingUserProfile;

  window.updateLandingProfileName = function (newName) {
    const cleaned = sanitizeText(newName, 80);
    if (!cleaned) return;
    if (!activeProfile) {
      activeProfile = {
        fullName: cleaned,
        email: '',
        excludeEmailFromPdf: true,
        submittedAt: new Date().toISOString()
      };
    } else {
      activeProfile.fullName = cleaned;
    }
  };

  window.setLandingExcludeEmail = function (excludeFlag) {
    if (!activeProfile) {
      activeProfile = {
        fullName: (typeof window._getCurrentAppUser === 'function' ? window._getCurrentAppUser() : '') || 'User',
        email: '',
        excludeEmailFromPdf: Boolean(excludeFlag),
        submittedAt: new Date().toISOString()
      };
    } else {
      activeProfile.excludeEmailFromPdf = Boolean(excludeFlag);
    }
  };

  function escapeRegex(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function stripEmailFromString(value, targetEmail) {
    if (!value || !targetEmail) return String(value || '').trim();
    const esc = escapeRegex(targetEmail);
    let out = String(value)
      .replace(new RegExp('\\s*<\\s*' + esc + '\\s*>', 'gi'), '')
      .replace(new RegExp('\\bemail\\s*:\\s*' + esc, 'gi'), '')
      .replace(new RegExp(esc, 'gi'), '');
    out = out
      .replace(/\s*;\s*;\s*/g, '; ')
      .replace(/^\s*[;,]\s*|\s*[;,]\s*$/g, '')
      .replace(/\s{2,}/g, ' ')
      .trim();
    return out;
  }

  /**
   * Append active user's Full Name (and conditionally E-mail when privacy checkbox is unchecked)
   * into a PDFLib.PDFDocument's Info metadata dictionary while preserving existing metadata.
   */
  function applyUserMetadataToPdfDoc(pdfDoc) {
    if (!pdfDoc) return;
    try {
      const profile = getLandingUserProfile();
      let fullName = profile && profile.fullName ? sanitizeText(profile.fullName, 80) : '';
      if (!fullName && typeof window._getCurrentAppUser === 'function') {
        const fallback = sanitizeText(window._getCurrentAppUser(), 80);
        if (fallback && fallback !== 'User' && fallback !== 'Reviewer') {
          fullName = fallback;
        }
      }
      const email = profile && profile.email ? sanitizeText(profile.email, 120) : '';
      const excludeEmail = profile ? Boolean(profile.excludeEmailFromPdf) : true;

      if (!fullName && !email) return;

      // 1. Update /Author (always append Full Name; include <email> only when excludeEmail is false)
      let existingAuthor = '';
      try {
        existingAuthor = String(pdfDoc.getAuthor() || '').trim();
      } catch (_) {}

      if (excludeEmail && email) {
        existingAuthor = stripEmailFromString(existingAuthor, email);
      }

      const modifierEntry = fullName ? ((!excludeEmail && email) ? `${fullName} <${email}>` : fullName) : '';
      let finalAuthorList = [];

      if (fullName) {
        const authorEntry = modifierEntry;
        const segments = existingAuthor
          ? existingAuthor.split(/\s*;\s*/).map(s => s.trim()).filter(Boolean)
          : [];
        const lowName = fullName.toLowerCase();
        const lowEmail = email.toLowerCase();

        let matchedIdx = -1;
        for (let i = 0; i < segments.length; i++) {
          const segLow = segments[i].toLowerCase();
          if (segLow === lowName || segLow.startsWith(lowName + ' <') || (lowEmail && segLow.includes(lowEmail))) {
            matchedIdx = i;
            break;
          }
        }

        if (matchedIdx >= 0) {
          segments[matchedIdx] = authorEntry;
        } else {
          segments.push(authorEntry);
        }

        finalAuthorList = segments.slice();
        const finalAuthor = segments.join('; ');
        if (typeof pdfDoc.setAuthor === 'function') {
          pdfDoc.setAuthor(finalAuthor);
        }
      }

      // Preserve original CreationDate if present; only initialize for brand-new documents
      let existingCreationDate = null;
      try {
        existingCreationDate = (typeof pdfDoc.getCreationDate === 'function') ? pdfDoc.getCreationDate() : null;
      } catch (_) {}
      const nowDate = new Date();
      if (!existingCreationDate && typeof pdfDoc.setCreationDate === 'function') {
        try { pdfDoc.setCreationDate(nowDate); } catch (_) {}
      }

      // Preserve original Producer and append PDF Master Editor Pro
      let existingProducer = '';
      try {
        existingProducer = String((typeof pdfDoc.getProducer === 'function' ? pdfDoc.getProducer() : '') || '').trim();
      } catch (_) {}
      if (excludeEmail && email) {
        existingProducer = stripEmailFromString(existingProducer, email);
      }
      const nextProducer = existingProducer
        ? (existingProducer.toLowerCase().includes('pdf master editor pro') ? existingProducer : `${existingProducer}; PDF Master Editor Pro`)
        : 'PDF Master Editor Pro';
      try {
        if (typeof pdfDoc.setProducer === 'function') pdfDoc.setProducer(nextProducer);
      } catch (_) {}

      // Record /LastModifiedBy on Info dict (strictly honoring excludeEmail)
      try {
        if (modifierEntry && typeof pdfDoc.getInfoDict === 'function' && typeof PDFLib !== 'undefined' && PDFLib.PDFName) {
          const infoDict = pdfDoc.getInfoDict();
          const valObj = (PDFLib.PDFHexString && typeof PDFLib.PDFHexString.fromText === 'function')
            ? PDFLib.PDFHexString.fromText(modifierEntry)
            : PDFLib.PDFString.of(modifierEntry);
          if (infoDict && typeof infoDict.set === 'function') {
            infoDict.set(PDFLib.PDFName.of('LastModifiedBy'), valObj);
          }
        }
      } catch (_) {}

      // 2. Update /Keywords and optional /ContactEmail Info key cleanly
      let existingKwRaw = '';
      try {
        existingKwRaw = String(pdfDoc.getKeywords() || '').trim();
      } catch (_) {}

      let kwList = existingKwRaw
        ? existingKwRaw.split(/\s*[;,]\s*/).map(s => s.trim()).filter(Boolean)
        : [];

      if (excludeEmail) {
        if (email) {
          const lowEmail = email.toLowerCase();
          kwList = kwList.filter(k => !k.toLowerCase().includes(lowEmail));
          if (typeof pdfDoc.setKeywords === 'function' && existingKwRaw) {
            pdfDoc.setKeywords(kwList);
          }
          // Ensure email does not linger in Subject / Creator / Producer either
          try {
            const subj = pdfDoc.getSubject && pdfDoc.getSubject();
            if (subj && String(subj).toLowerCase().includes(lowEmail)) {
              pdfDoc.setSubject(stripEmailFromString(subj, email));
            }
          } catch (_) {}
          try {
            const creator = pdfDoc.getCreator && pdfDoc.getCreator();
            if (creator && String(creator).toLowerCase().includes(lowEmail)) {
              pdfDoc.setCreator(stripEmailFromString(creator, email));
            }
          } catch (_) {}
          try {
            const prod = pdfDoc.getProducer && pdfDoc.getProducer();
            if (prod && String(prod).toLowerCase().includes(lowEmail)) {
              pdfDoc.setProducer(stripEmailFromString(prod, email));
            }
          } catch (_) {}
        }
        // Remove any custom email Info dictionary entries if present
        try {
          if (typeof pdfDoc.getInfoDict === 'function' && typeof PDFLib !== 'undefined' && PDFLib.PDFName) {
            const infoDict = pdfDoc.getInfoDict();
            if (infoDict && typeof infoDict.delete === 'function') {
              infoDict.delete(PDFLib.PDFName.of('ContactEmail'));
              infoDict.delete(PDFLib.PDFName.of('AuthorEmail'));
            }
          }
        } catch (_) {}
      } else if (email) {
        const lowEmail = email.toLowerCase();
        const hasEmailKw = kwList.some(k => k.toLowerCase().includes(lowEmail));
        if (!hasEmailKw) {
          kwList.push(`Email: ${email}`);
        }
        if (typeof pdfDoc.setKeywords === 'function') {
          pdfDoc.setKeywords(kwList);
        }
        try {
          if (typeof pdfDoc.getInfoDict === 'function' && typeof PDFLib !== 'undefined' && PDFLib.PDFName) {
            const infoDict = pdfDoc.getInfoDict();
            const valObj = (PDFLib.PDFHexString && typeof PDFLib.PDFHexString.fromText === 'function')
              ? PDFLib.PDFHexString.fromText(email)
              : PDFLib.PDFString.of(email);
            if (infoDict && typeof infoDict.set === 'function') {
              infoDict.set(PDFLib.PDFName.of('ContactEmail'), valObj);
            }
          }
        } catch (_) {}
      }

      try {
        if (typeof pdfDoc.setModificationDate === 'function') {
          pdfDoc.setModificationDate(nowDate);
        }
      } catch (_) {}

      // 3. Embed standards-compliant ISO 16684-1 XMP Metadata stream (/Type /Metadata /Subtype /XML)
      //    including xmpMM:DocumentID, xmpMM:InstanceID, CreateDate, ModifyDate, LastModifiedBy & xmpMM:History!
      try {
        if (typeof PDFLib !== 'undefined' && pdfDoc.context && pdfDoc.catalog && typeof pdfDoc.context.stream === 'function') {
          const escXml = (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&apos;');
          const fmtIsoLocal = (dObj) => {
            const d = (dObj instanceof Date && !isNaN(dObj.getTime())) ? dObj : nowDate;
            const pad = (n) => String(Math.floor(Math.abs(n))).padStart(2, '0');
            const off = -d.getTimezoneOffset();
            const sign = off >= 0 ? '+' : '-';
            return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}${sign}${pad(off / 60)}:${pad(off % 60)}`;
          };
          const randUuid = () => 'uuid:' + 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
            const r = (Math.random() * 16) | 0;
            return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
          });
          // Read existing XMP if present to preserve DocumentID & prior xmpMM:History entries
          let existingXmp = '';
          try {
            const metaRef = pdfDoc.catalog.get(PDFLib.PDFName.of('Metadata'));
            if (metaRef) {
              const metaObj = pdfDoc.context.lookup(metaRef);
              if (metaObj && metaObj.contents) {
                existingXmp = new TextDecoder('utf-8', { fatal: false }).decode(metaObj.contents);
              }
            }
          } catch (_) {}

          const mDocId = existingXmp.match(/DocumentID[^>]*>([^<]+)<|xmpMM:DocumentID=["']([^"']+)["']/i);
          const docId = (mDocId && (mDocId[1] || mDocId[2])) || randUuid();
          const mOrigId = existingXmp.match(/OriginalDocumentID[^>]*>([^<]+)<|xmpMM:OriginalDocumentID=["']([^"']+)["']/i);
          const origDocId = (mOrigId && (mOrigId[1] || mOrigId[2])) || docId;
          const instId = randUuid();
          const createIso = fmtIsoLocal(existingCreationDate || nowDate);
          const modIso = fmtIsoLocal(nowDate);
          const docTitle = (pdfDoc.getTitle && pdfDoc.getTitle()) || '';
          const docSubj = (pdfDoc.getSubject && pdfDoc.getSubject()) || '';
          const docCreator = (pdfDoc.getCreator && pdfDoc.getCreator()) || 'PDF Master Editor Pro';
          const docKw = kwList.join('; ');

          let priorHistoryXml = '';
          const mHistSeq = existingXmp.match(/<xmpMM:History[\s\S]*?<rdf:Seq>([\s\S]*?)<\/rdf:Seq>/i);
          if (mHistSeq && mHistSeq[1] && mHistSeq[1].trim()) {
            priorHistoryXml = mHistSeq[1].trim() + '\n';
          } else {
            const origCreatorStr = existingAuthor ? `Original document created by ${existingAuthor}` : 'Original document created';
            priorHistoryXml =
              `          <rdf:li rdf:parseType="Resource">\n` +
              `            <stEvt:action>created</stEvt:action>\n` +
              `            <stEvt:instanceID>${escXml(randUuid())}</stEvt:instanceID>\n` +
              `            <stEvt:when>${escXml(createIso)}</stEvt:when>\n` +
              `            <stEvt:softwareAgent>${escXml(existingProducer || docCreator)}</stEvt:softwareAgent>\n` +
              `            <stEvt:changed>/</stEvt:changed>\n` +
              `            <stEvt:parameters>${escXml(origCreatorStr)}</stEvt:parameters>\n` +
              `          </rdf:li>\n`;
          }

          const saveParams = modifierEntry ? `Saved PDF | Modified by: ${modifierEntry}` : 'Saved PDF';
          const newEvtXml =
            `          <rdf:li rdf:parseType="Resource">\n` +
            `            <stEvt:action>saved</stEvt:action>\n` +
            `            <stEvt:instanceID>${escXml(instId)}</stEvt:instanceID>\n` +
            `            <stEvt:when>${escXml(modIso)}</stEvt:when>\n` +
            `            <stEvt:softwareAgent>PDF Master Editor Pro</stEvt:softwareAgent>\n` +
            `            <stEvt:changed>/content; /metadata</stEvt:changed>\n` +
            `            <stEvt:parameters>${escXml(saveParams)}</stEvt:parameters>\n` +
            `          </rdf:li>`;

          const authorsXml = finalAuthorList.length
            ? `      <dc:creator><rdf:Seq>${finalAuthorList.map(a => `<rdf:li>${escXml(a)}</rdf:li>`).join('')}</rdf:Seq></dc:creator>\n`
            : '';

          const xmpStr =
            '<?xpacket begin="\uFEFF" id="W5M0MpCehiHzreSzNTczkc9d"?>\n' +
            '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="PDF Master Editor Pro ISO-16684-1">\n' +
            '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n' +
            '    <rdf:Description rdf:about=""\n' +
            '      xmlns:dc="http://purl.org/dc/elements/1.1/"\n' +
            '      xmlns:pdf="http://ns.adobe.com/pdf/1.3/"\n' +
            '      xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n' +
            '      xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"\n' +
            '      xmlns:stEvt="http://ns.adobe.com/xap/1.0/sType/ResourceEvent#"\n' +
            '      xmlns:pdfx="http://ns.adobe.com/pdfx/1.3/">\n' +
            '      <dc:format>application/pdf</dc:format>\n' +
            `      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">${escXml(docTitle)}</rdf:li></rdf:Alt></dc:title>\n` +
            authorsXml +
            (docSubj ? `      <dc:description><rdf:Alt><rdf:li xml:lang="x-default">${escXml(docSubj)}</rdf:li></rdf:Alt></dc:description>\n` : '') +
            (docKw ? `      <pdf:Keywords>${escXml(docKw)}</pdf:Keywords>\n` : '') +
            `      <pdf:Producer>${escXml(nextProducer)}</pdf:Producer>\n` +
            `      <xmp:CreatorTool>${escXml(docCreator)}</xmp:CreatorTool>\n` +
            `      <xmp:CreateDate>${escXml(createIso)}</xmp:CreateDate>\n` +
            `      <xmp:ModifyDate>${escXml(modIso)}</xmp:ModifyDate>\n` +
            `      <xmp:MetadataDate>${escXml(modIso)}</xmp:MetadataDate>\n` +
            `      <xmpMM:DocumentID>${escXml(docId)}</xmpMM:DocumentID>\n` +
            `      <xmpMM:OriginalDocumentID>${escXml(origDocId)}</xmpMM:OriginalDocumentID>\n` +
            `      <xmpMM:InstanceID>${escXml(instId)}</xmpMM:InstanceID>\n` +
            (modifierEntry ? `      <pdfx:LastModifiedBy>${escXml(modifierEntry)}</pdfx:LastModifiedBy>\n` : '') +
            '      <xmpMM:History>\n        <rdf:Seq>\n' +
            priorHistoryXml + newEvtXml + '\n        </rdf:Seq>\n      </xmpMM:History>\n' +
            '    </rdf:Description>\n' +
            '  </rdf:RDF>\n' +
            '</x:xmpmeta>\n' +
            '<?xpacket end="w"?>';

          const xmpBytes = new TextEncoder().encode(xmpStr);
          const xmpStream = pdfDoc.context.stream(xmpBytes, {
            Type: 'Metadata',
            Subtype: 'XML',
            Length: xmpBytes.length
          });
          const xmpRef = pdfDoc.context.register(xmpStream);
          pdfDoc.catalog.set(PDFLib.PDFName.of('Metadata'), xmpRef);
        }
      } catch (xmpErr) {
        console.warn('[LandingMetadata] XMP stream write notice:', xmpErr);
      }
    } catch (err) {
      console.warn('[LandingMetadata] Non-fatal metadata update notice:', err);
    }
  }
  window.applyUserMetadataToPdfDoc = applyUserMetadataToPdfDoc;

  /**
   * Apply user metadata directly onto raw PDF bytes (e.g., compressed PDF downloads).
   */
  async function applyUserMetadataToPdfBytes(pdfBytes) {
    if (!pdfBytes || typeof PDFLib === 'undefined' || !PDFLib.PDFDocument) return pdfBytes;
    const profile = getLandingUserProfile();
    if (!profile || (!profile.fullName && !profile.email)) return pdfBytes;
    try {
      const doc = await PDFLib.PDFDocument.load(pdfBytes, { ignoreEncryption: true, updateMetadata: false });
      applyUserMetadataToPdfDoc(doc);
      return await doc.save();
    } catch (err) {
      console.warn('[LandingMetadata] Non-fatal byte-level metadata pass notice:', err);
      return pdfBytes;
    }
  }
  window.applyUserMetadataToPdfBytes = applyUserMetadataToPdfBytes;

  function initLandingScreen() {
    const screen = document.getElementById('pdf-landing-screen');
    if (!screen) return;

    const form = document.getElementById('landing-entry-form');
    const nameInput = document.getElementById('landing-full-name');
    const emailInput = document.getElementById('landing-email');
    const excludeCheckbox = document.getElementById('landing-exclude-email');
    const nameError = document.getElementById('landing-name-error');
    const emailError = document.getElementById('landing-email-error');
    const privacyHint = document.getElementById('landing-privacy-hint');
    const btnContinue = document.getElementById('btn-landing-continue');
    const btnClear = document.getElementById('btn-landing-clear');

    // Keep landing-active locked on both <html> and <body> while the screen is shown
    document.documentElement.classList.add('landing-active');
    document.body.classList.add('landing-active');

    function updatePrivacyHint() {
      if (!privacyHint || !excludeCheckbox) return;
      if (excludeCheckbox.checked) {
        privacyHint.classList.add('privacy-shield-on');
        privacyHint.textContent = 'Privacy shield active: Full Name will be added to PDF metadata; your E-mail will not be included.';
      } else {
        privacyHint.classList.remove('privacy-shield-on');
        privacyHint.textContent = 'Full Name sets your editor profile and is appended to PDF metadata along with your E-mail unless excluded above.';
      }
    }

    function setFieldError(inputEl, errorEl, msg) {
      if (!inputEl || !errorEl) return;
      const wrap = inputEl.closest('.landing-field-group') || inputEl.parentElement;
      if (msg) {
        errorEl.textContent = msg;
        errorEl.classList.add('visible');
        inputEl.setAttribute('aria-invalid', 'true');
        if (wrap) wrap.classList.add('has-error');
      } else {
        errorEl.textContent = '';
        errorEl.classList.remove('visible');
        inputEl.removeAttribute('aria-invalid');
        if (wrap) wrap.classList.remove('has-error');
      }
    }

    function validateName() {
      const val = sanitizeText(nameInput ? nameInput.value : '', 80);
      if (!val) {
        setFieldError(nameInput, nameError, 'Please enter your Full Name to continue.');
        return null;
      }
      if (val.length < 2) {
        setFieldError(nameInput, nameError, 'Full Name must be at least 2 characters.');
        return null;
      }
      if (!/[a-zA-Z\u0900-\u097F\u00C0-\u024F]/.test(val)) {
        setFieldError(nameInput, nameError, 'Please enter a valid Full Name using letters.');
        return null;
      }
      setFieldError(nameInput, nameError, '');
      return val;
    }

    function validateEmail() {
      const val = sanitizeText(emailInput ? emailInput.value : '', 120);
      if (!val) {
        setFieldError(emailInput, emailError, '');
        return '';
      }
      if (!EMAIL_REGEX.test(val)) {
        setFieldError(emailInput, emailError, 'Please enter a valid E-mail Address (e.g. name@example.com) or leave blank.');
        return null;
      }
      setFieldError(emailInput, emailError, '');
      return val;
    }

    if (nameInput) {
      nameInput.addEventListener('input', () => {
        if (nameError && nameError.classList.contains('visible')) validateName();
      });
    }
    if (emailInput) {
      emailInput.addEventListener('input', () => {
        if (emailError && emailError.classList.contains('visible')) validateEmail();
      });
    }
    if (excludeCheckbox) {
      excludeCheckbox.addEventListener('change', updatePrivacyHint);
      updatePrivacyHint();
    }

    function handleClear() {
      if (nameInput) nameInput.value = '';
      if (emailInput) emailInput.value = '';
      if (excludeCheckbox) excludeCheckbox.checked = false;
      setFieldError(nameInput, nameError, '');
      setFieldError(emailInput, emailError, '');
      updatePrivacyHint();
      if (nameInput) {
        try { nameInput.focus(); } catch (_) {}
      }
    }

    function handleContinue(e) {
      if (e && typeof e.preventDefault === 'function') e.preventDefault();

      const validName = validateName();
      const validEmail = validateEmail();

      if (!validName) {
        if (nameInput) { try { nameInput.focus(); } catch (_) {} }
        return;
      }
      if (validEmail === null) {
        if (emailInput) { try { emailInput.focus(); } catch (_) {} }
        return;
      }

      activeProfile = {
        fullName: validName,
        email: validEmail,
        excludeEmailFromPdf: Boolean(excludeCheckbox && excludeCheckbox.checked),
        submittedAt: new Date().toISOString()
      };

      // Propagate profile into the main editor immediately (or queue if app.js is still initializing)
      if (typeof window.applyLandingUserProfile === 'function') {
        window.applyLandingUserProfile(getLandingUserProfile());
      } else {
        window._pendingLandingUserProfile = getLandingUserProfile();
      }

      // Smoothly transition into the PDF Editor workspace
      screen.classList.add('landing-leaving');
      setTimeout(() => {
        screen.style.display = 'none';
        screen.setAttribute('aria-hidden', 'true');
        document.documentElement.classList.remove('landing-active');
        document.body.classList.remove('landing-active');
        try { window.scrollTo(0, 0); } catch (_) {}
        try {
          if (window.ResponsiveHeader && typeof window.ResponsiveHeader.recompute === 'function') {
            window.ResponsiveHeader.recompute();
          }
          window.dispatchEvent(new Event('resize'));
        } catch (_) {}
      }, 280);
    }

    if (form) {
      form.addEventListener('submit', handleContinue);
    }
    if (btnContinue) {
      btnContinue.addEventListener('click', (e) => {
        if (form) {
          // Let form submit trigger handleContinue cleanly once
          return;
        }
        handleContinue(e);
      });
    }
    if (btnClear) {
      btnClear.addEventListener('click', handleClear);
    }

    // Gentle focus on Full Name for desktop keyboard users (avoid auto-popping mobile soft keyboard)
    if (nameInput && window.innerWidth >= 960) {
      setTimeout(() => {
        try { nameInput.focus({ preventScroll: true }); } catch (_) {}
      }, 120);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initLandingScreen);
  } else {
    initLandingScreen();
  }
})();
