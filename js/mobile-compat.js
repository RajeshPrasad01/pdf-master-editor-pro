// cross-Device & Mobile Browser Compatibility Engine (PDF Master Editor Pro)
(function () {
  'use strict';

  const ua = navigator.userAgent || '';
  const lowUa = ua.toLowerCase();
  const maxTouchPoints = Number(navigator.maxTouchPoints || 0);
  const platform = navigator.platform || '';

  const isIPad = /ipad/i.test(ua) || (/macintosh/i.test(ua) && maxTouchPoints > 1) || (platform === 'MacIntel' && maxTouchPoints > 1);
  const isIPhone = /iphone|ipod/i.test(ua);
  const isIOS = isIPad || isIPhone;
  const isAndroid = /android/i.test(ua);
  const isAndroidPhone = isAndroid && /mobile/i.test(ua);
  const isAndroidTablet = isAndroid && !isAndroidPhone;
  const isCoarsePointer = Boolean(
    (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) ||
    maxTouchPoints > 0 ||
    isIOS ||
    isAndroid
  );
  const isMobileOrTablet = isIOS || isAndroid || (isCoarsePointer && window.innerWidth <= 1099);

  function detectDeviceType() {
    if (isIPad) return 'iPad';
    if (isIPhone) return 'iPhone';
    if (isAndroidPhone) return 'Android Phone';
    if (isAndroidTablet) return 'Android Tablet';
    if (/cros/i.test(ua)) return 'Chromebook';
    if (/windows/i.test(ua)) return 'Windows Desktop';
    if (/macintosh|mac os x/i.test(ua)) return 'Mac Desktop';
    if (/linux/i.test(ua)) return 'Linux Desktop';
    return window.innerWidth < 768 ? 'Mobile Device' : (window.innerWidth < 1100 ? 'Tablet Device' : 'Desktop');
  }

  function detectBrowserName() {
    const v = (re) => {
      const m = ua.match(re);
      return m && m[1] ? m[1] : '';
    };
    if (/EdgA?\/|EdgiOS\/|Edge\//i.test(ua)) return ('Edge ' + v(/Edg(?:A|iOS|e)?\/([\d\.]+)/i)).trim();
    if (/SamsungBrowser\//i.test(lowUa)) return ('Samsung Internet ' + v(/SamsungBrowser\/([\d\.]+)/i)).trim();
    if (/OPR\/|Opera\//i.test(ua)) return ('Opera ' + v(/(?:OPR|Opera)\/([\d\.]+)/i)).trim();
    if (/Firefox\/|FxiOS\//i.test(ua)) return ('Firefox ' + v(/(?:Firefox|FxiOS)\/([\d\.]+)/i)).trim();
    if (/CriOS\//i.test(ua)) return ('Chrome iOS ' + v(/CriOS\/([\d\.]+)/i)).trim();
    if (/Chrome\//i.test(ua)) return ('Chrome ' + v(/Chrome\/([\d\.]+)/i)).trim();
    if (/Safari\//i.test(ua)) return ('Safari ' + v(/Version\/([\d\.]+)/i)).trim();
    return 'Unknown Browser';
  }

  function getCapturedUserName() {
    try {
      if (typeof window.getLandingUserProfile === 'function') {
        const lp = window.getLandingUserProfile();
        if (lp && lp.fullName && String(lp.fullName).trim()) return String(lp.fullName).trim();
      }
      const saved = String(localStorage.getItem('pdfeditor_user_display_name') || '').trim();
      if (saved) return saved;
      if (typeof window._getCurrentAppUser === 'function') {
        const u = String(window._getCurrentAppUser() || '').trim();
        if (u) return u;
      }
    } catch (_) {}
    return 'User';
  }

  function getClientMeta() {
    return {
      userName: getCapturedUserName(),
      deviceType: detectDeviceType(),
      browser: detectBrowserName(),
      platform: platform,
      maxTouchPoints: maxTouchPoints,
      touch: isCoarsePointer,
      viewport: `${window.innerWidth}x${window.innerHeight}`,
      dpr: Number((window.devicePixelRatio || 1).toFixed(2))
    };
  }

  // cap canvas DPR on iOS / Android / tablets to avoid iOS Safari GPU canvas
  function getSafePixelRatio() {
    const dpr = window.devicePixelRatio || 1;
    if (isIOS || isAndroid || (isCoarsePointer && window.innerWidth <= 1099)) {
      return Math.min(Math.max(1.0, dpr), 1.5);
    }
    return dpr >= 2.0 ? dpr : 2.0;
  }

  async function syncClientProfileToServer() {
    try {
      const endpoint = (typeof window._getApiEndpoint === 'function')
        ? window._getApiEndpoint('/api/session/client-profile')
        : '/api/session/client-profile';
      await fetch(endpoint, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-User-Name': getCapturedUserName()
        },
        body: JSON.stringify(getClientMeta())
      });
    } catch (_) {}
  }

  // fit PDF page width cleanly to mobile / tablet viewport
  function autoFitToViewport() {
    if (window.innerWidth > 1099) return;
    const vp = document.getElementById('viewport');
    const pm = window.engine && window.engine.pages && window.engine.pages[0];
    if (!vp || !pm || typeof window._setZoomLevel !== 'function') return;
    const pad = window.innerWidth < 768 ? 20 : 48;
    const availW = Math.max(260, vp.clientWidth - pad);
    const pageW = pm.width || 595.28;
    const targetZ = Math.max(0.35, Math.min(1.15, Math.floor((availW / pageW) * 100) / 100));
    window._setZoomLevel(targetZ);
  }

  // cross-browser Blob download helper
  async function downloadBlobSafe(blob, filename) {
    const safeName = filename || 'document.pdf';
    try {
      if (isIOS && navigator.canShare && typeof File !== 'undefined') {
        const f = new File([blob], safeName, { type: blob.type || 'application/pdf' });
        if (navigator.canShare({ files: [f] })) {
          await navigator.share({ files: [f], title: safeName });
          return true;
        }
      }
    } catch (shareErr) {
      if (shareErr && shareErr.name === 'AbortError') return false;
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = safeName;
    a.rel = 'noopener';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      try { a.remove(); } catch (_) {}
      try { URL.revokeObjectURL(url); } catch (_) {}
    }, 3000);
    return true;
  }

  // enlarge Fabric.js touch control handles automatically on coarse-pointer
  function applyTouchFabricDefaults() {
    if (!isCoarsePointer || typeof window.fabric === 'undefined' || !window.fabric.Object) return;
    try {
      window.fabric.Object.prototype.cornerSize = 20;
      window.fabric.Object.prototype.touchCornerSize = 34;
      window.fabric.Object.prototype.transparentCorners = false;
      window.fabric.Object.prototype.borderScaleFactor = 1.5;
    } catch (_) {}
  }

  function initMobileUI() {
    const htmlEl = document.documentElement;
    htmlEl.dataset.deviceType = detectDeviceType().toLowerCase().replace(/\s+/g, '-');
    htmlEl.dataset.browser = detectBrowserName().split(' ')[0].toLowerCase();
    htmlEl.dataset.coarsePointer = isCoarsePointer ? 'true' : 'false';
    if (isIOS) htmlEl.classList.add('is-ios');
    if (isAndroid) htmlEl.classList.add('is-android');
    if (isCoarsePointer) htmlEl.classList.add('is-touch-device');

    applyTouchFabricDefaults();

    const toggleBtn = document.getElementById('btn-mobile-sidebar-toggle');
    const backdrop = document.getElementById('mobile-sidebar-backdrop');
    const setDrawerOpen = (open) => {
      document.body.classList.toggle('mobile-sidebar-open', !!open);
      if (backdrop) backdrop.classList.toggle('active', !!open);
    };
    toggleBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      setDrawerOpen(!document.body.classList.contains('mobile-sidebar-open'));
    });
    backdrop?.addEventListener('click', () => setDrawerOpen(false));
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && document.body.classList.contains('mobile-sidebar-open')) {
        setDrawerOpen(false);
      }
    });

    document.getElementById('mbb-pages')?.addEventListener('click', () => setDrawerOpen(!document.body.classList.contains('mobile-sidebar-open')));
    document.getElementById('mbb-edit')?.addEventListener('click', () => { setDrawerOpen(false); document.getElementById('menu-trigger-edit')?.click(); });
    document.getElementById('mbb-annotate')?.addEventListener('click', () => { setDrawerOpen(false); document.getElementById('menu-trigger-annotate')?.click(); });
    document.getElementById('mbb-insert')?.addEventListener('click', () => { setDrawerOpen(false); document.getElementById('menu-trigger-insert')?.click(); });
    document.getElementById('mbb-enhance')?.addEventListener('click', () => { setDrawerOpen(false); document.getElementById('btn-enhance-quality')?.click(); });
    document.getElementById('mbb-undo')?.addEventListener('click', () => document.getElementById('btn-undo')?.click());
    document.getElementById('mbb-save')?.addEventListener('click', () => document.getElementById('btn-export-pdf')?.click());

    const viewport = document.getElementById('viewport');
    if (viewport) {
      let pinchStartDist = 0;
      let pinchStartZoom = 1.0;
      let pinchDebounce = null;
      const dist = (t1, t2) => Math.hypot(t2.clientX - t1.clientX, t2.clientY - t1.clientY);

      viewport.addEventListener('touchstart', (e) => {
        if (e.touches && e.touches.length === 2) {
          pinchStartDist = dist(e.touches[0], e.touches[1]);
          pinchStartZoom = (typeof window.getCurrentZoom === 'function' ? window.getCurrentZoom() : window.currentZoom) || 1.0;
        }
      }, { passive: true });

      viewport.addEventListener('touchmove', (e) => {
        if (e.touches && e.touches.length === 2 && pinchStartDist > 10) {
          e.preventDefault();
          const curDist = dist(e.touches[0], e.touches[1]);
          const ratio = curDist / pinchStartDist;
          const nextZ = Math.max(0.35, Math.min(3.0, Math.round(pinchStartZoom * ratio * 20) / 20));
          if (pinchDebounce) clearTimeout(pinchDebounce);
          pinchDebounce = setTimeout(() => {
            if (typeof window._setZoomLevel === 'function') window._setZoomLevel(nextZ);
          }, 40);
        }
      }, { passive: false });

      viewport.addEventListener('touchend', () => {
        pinchStartDist = 0;
      }, { passive: true });
    }

    document.querySelectorAll('.modal-overlay .modal-card .cf-modal-header, .modal-overlay .modal-card .modal-header').forEach(hdr => {
      if (hdr._touchDragBound) return;
      hdr._touchDragBound = true;
      hdr.addEventListener('touchstart', (e) => {
        if (window.innerWidth < 768 || !e.touches || e.touches.length !== 1) return;
        if (e.target.closest('button, input, select, textarea, a')) return;
        const card = hdr.closest('.modal-card');
        if (!card) return;
        const t0 = e.touches[0];
        const rect = card.getBoundingClientRect();
        card.style.position = 'fixed';
        card.style.margin = '0';
        card.style.left = `${Math.round(rect.left)}px`;
        card.style.top = `${Math.round(rect.top)}px`;
        card.style.transform = 'none';
        const sx = t0.clientX, sy = t0.clientY, ol = rect.left, ot = rect.top;
        const onMove = (mv) => {
          if (!mv.touches || mv.touches.length !== 1) return;
          mv.preventDefault();
          const t = mv.touches[0];
          card.style.left = `${Math.max(8, Math.min(window.innerWidth - 120, Math.round(ol + (t.clientX - sx))))}px`;
          card.style.top = `${Math.max(8, Math.min(window.innerHeight - 60, Math.round(ot + (t.clientY - sy))))}px`;
        };
        const onEnd = () => {
          window.removeEventListener('touchmove', onMove);
          window.removeEventListener('touchend', onEnd);
        };
        window.addEventListener('touchmove', onMove, { passive: false });
        window.addEventListener('touchend', onEnd, { passive: true });
      }, { passive: true });
    });

    let resizeTimer = null;
    const handleViewportChange = () => {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (window.innerWidth <= 1099 && window.engine && window.engine.pages && window.engine.pages.length > 0) {
          autoFitToViewport();
        }
        if (window.innerWidth >= 1100) {
          setDrawerOpen(false);
        }
      }, 220);
    };
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('orientationchange', handleViewportChange);

    if (isCoarsePointer) {
      const tb = document.getElementById('text-selection-toolbar');
      if (tb && typeof MutationObserver !== 'undefined') {
        const obs = new MutationObserver(() => {
          if (tb.style.display && tb.style.display !== 'none' && !tb.dataset.touchOffsetApplied) {
            const curTop = parseFloat(tb.style.top);
            if (!isNaN(curTop) && curTop > 90) {
              tb.dataset.touchOffsetApplied = '1';
              tb.style.top = `${Math.max(54, Math.round(curTop - 52))}px`;
            }
          } else if (tb.style.display === 'none') {
            delete tb.dataset.touchOffsetApplied;
          }
        });
        obs.observe(tb, { attributes: true, attributeFilter: ['style'] });
      }
    }
  }

  document.addEventListener('DOMContentLoaded', initMobileUI);

  window.MobileCompat = {
    isIPad,
    isIPhone,
    isIOS,
    isAndroid,
    isCoarsePointer,
    isMobileOrTablet,
    detectDeviceType,
    detectBrowserName,
    getCapturedUserName,
    getClientMeta,
    getSafePixelRatio,
    syncClientProfileToServer,
    autoFitToViewport,
    downloadBlobSafe
  };
})();
