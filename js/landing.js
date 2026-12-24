// PDF Editor — Pro Landing Page Controller & PDF User Metadata Utility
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

  // Append active user's Full Name (and conditionally E-mail when privacy checkbox is unchecked)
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

      if (fullName) {
        const authorEntry = (!excludeEmail && email) ? `${fullName} <${email}>` : fullName;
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

        const finalAuthor = segments.join('; ');
        if (typeof pdfDoc.setAuthor === 'function') {
          pdfDoc.setAuthor(finalAuthor);
        }
      }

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
          pdfDoc.setModificationDate(new Date());
        }
      } catch (_) {}
    } catch (err) {
      console.warn('[LandingMetadata] Non-fatal metadata update notice:', err);
    }
  }
  window.applyUserMetadataToPdfDoc = applyUserMetadataToPdfDoc;

  // Apply user metadata directly onto raw PDF bytes (e.g., compressed PDF downloads).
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
