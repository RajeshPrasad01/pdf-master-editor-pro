/**
 * Cross-Device & Mobile Browser Compatibility Engine (PDF Master Editor Pro)
 * Supports: iPad (iPadOS Safari/Chrome), iPhone (iOS Safari), Android (Chrome/Samsung/Firefox),
 * and Desktop Chrome, Firefox, Edge, and Safari — 100% browser-only.
 */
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

  // Cap canvas DPR on iOS / Android / tablets to avoid iOS Safari GPU canvas memory crashes (~256MB cap)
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

  // Fit PDF page width cleanly to mobile / tablet viewport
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

  // Cross-browser Blob download helper (works on Chrome, Edge, Firefox, Safari, iOS, Android)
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

  // Enlarge Fabric.js touch control handles automatically on coarse-pointer devices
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

    // 1. Mobile / Phone Slide-Over Sidebar Drawer (unblocks Option 2 .opt2-collapsed & z-index cleanly!)
    const toggleBtn = document.getElementById('btn-mobile-sidebar-toggle');
    const backdrop = document.getElementById('mobile-sidebar-backdrop');
    const sidebarEl = document.getElementById('app-sidebar');

    const activateDrawerTab = (tabName) => {
      if (!tabName) return;
      const paneId = `sidebar-pane-${tabName}`;
      document.querySelectorAll('#app-sidebar .sidebar-pane').forEach((p) => {
        p.classList.toggle('active', p.id === paneId);
      });
      document.querySelectorAll('.opt2-rail-btn.sidebar-tab-btn').forEach((btn) => {
        const match = btn.dataset.sidebarTab === tabName;
        btn.classList.toggle('active', match);
        btn.setAttribute('aria-selected', match ? 'true' : 'false');
      });
      document.querySelectorAll('#mobile-drawer-topbar .mobile-drawer-tab-btn[data-mobile-tab]').forEach((btn) => {
        btn.classList.toggle('active', btn.dataset.mobileTab === tabName);
      });
    };

    const setDrawerOpen = (open, tabName = null) => {
      const shouldOpen = Boolean(open);
      if (shouldOpen) {
        // Close any open top dropdowns/popovers first so they never fight the drawer
        document.querySelectorAll('.pro-menu-anchor.open').forEach((a) => a.classList.remove('open'));
        document.getElementById('opt2-account-menu')?.classList.remove('open');
        document.getElementById('opt2-color-popover')?.classList.remove('open');
        document.body.classList.remove('opt2-hide-left');
        if (sidebarEl) sidebarEl.classList.remove('opt2-collapsed');
        if (tabName) {
          activateDrawerTab(tabName);
        } else if (sidebarEl && !sidebarEl.querySelector('.sidebar-pane.active')) {
          activateDrawerTab('pages');
        }
      }
      document.body.classList.toggle('mobile-sidebar-open', shouldOpen);
      if (backdrop) backdrop.classList.toggle('active', shouldOpen);
      if (toggleBtn) toggleBtn.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
    };

    toggleBtn?.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      setDrawerOpen(!document.body.classList.contains('mobile-sidebar-open'));
    });
    backdrop?.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      setDrawerOpen(false);
    });
    document.getElementById('btn-mobile-drawer-close')?.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      setDrawerOpen(false);
    });
    // Also ensure inner pane × buttons close the mobile slide-over + backdrop cleanly on phones!
    sidebarEl?.querySelectorAll('[data-close-drawer]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (window.innerWidth <= 767) setDrawerOpen(false);
      });
    });
    // Mobile top tab switcher inside drawer (Pages, Bookmarks, Sign, Convert, Protect, Enhance)
    document.querySelectorAll('#mobile-drawer-topbar .mobile-drawer-tab-btn').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (btn.dataset.mobileAction === 'enhance') {
          setDrawerOpen(false);
          document.getElementById('btn-enhance-quality')?.click();
          return;
        }
        const tab = btn.dataset.mobileTab;
        if (tab) activateDrawerTab(tab);
      });
    });
    // Auto-close mobile drawer when user taps a tool/modal button inside Convert/Protect/Sign/Bookmarks panes
    sidebarEl?.addEventListener('click', (e) => {
      if (window.innerWidth > 767 || !document.body.classList.contains('mobile-sidebar-open')) return;
      const actionBtn = e.target.closest('.opt2-drawer-action-item, #btn-sidebar-new-sig, #btn-add-blank-page, #btn-merge-pdf');
      if (actionBtn) {
        setTimeout(() => setDrawerOpen(false), 60);
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && document.body.classList.contains('mobile-sidebar-open')) {
        setDrawerOpen(false);
      }
    });

    // 2. Mobile Docked Bottom Thumb Toolbar (<= 767px) — wired to live Option 2 triggers!
    const toggleMobileTopMenu = (menuKey) => {
      setDrawerOpen(false);
      const anchor = document.querySelector(`.pro-menu-anchor[data-menu="${menuKey}"]`);
      if (!anchor) return;
      const wasOpen = anchor.classList.contains('open');
      document.querySelectorAll('.pro-menu-anchor.open').forEach((a) => a.classList.remove('open'));
      document.getElementById('opt2-account-menu')?.classList.remove('open');
      document.getElementById('opt2-color-popover')?.classList.remove('open');
      if (!wasOpen) {
        anchor.classList.add('open');
        const trig = anchor.querySelector('.pro-menu-trigger');
        if (trig) trig.setAttribute('aria-expanded', 'true');
      }
    };
    document.getElementById('mbb-pages')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const isOpen = document.body.classList.contains('mobile-sidebar-open');
      setDrawerOpen(!isOpen, 'pages');
    });
    document.getElementById('mbb-edit')?.addEventListener('click', (e) => {
      e.stopPropagation();
      toggleMobileTopMenu('edit');
    });
    document.getElementById('mbb-annotate')?.addEventListener('click', (e) => {
      e.stopPropagation();
      setDrawerOpen(true, 'convert');
    });
    document.getElementById('mbb-insert')?.addEventListener('click', (e) => {
      e.stopPropagation();
      toggleMobileTopMenu('insert');
    });
    document.getElementById('mbb-enhance')?.addEventListener('click', (e) => {
      e.stopPropagation();
      setDrawerOpen(false);
      document.getElementById('btn-enhance-quality')?.click();
    });
    document.getElementById('mbb-undo')?.addEventListener('click', (e) => {
      e.stopPropagation();
      document.getElementById('btn-undo')?.click();
    });
    document.getElementById('mbb-save')?.addEventListener('click', (e) => {
      e.stopPropagation();
      document.getElementById('btn-export-pdf')?.click();
    });

    if (window.MobileCompat) {
      window.MobileCompat.setDrawerOpen = setDrawerOpen;
    }

    // 3. Two-Finger Pinch-to-Zoom on PDF Viewport (iPad / iPhone / Android)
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

    // 4. Touch Drag Support for Draggable Modal Headers on Tablets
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

    // 5. Auto-Fit on Resize / Orientation Change on Tablets & Phones (rAF-deferred to avoid forced reflow violations)
    let resizeTimer = null;
    let lastObservedWidth = window.innerWidth;
    const handleViewportChange = () => {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        const curW = window.innerWidth;
        const widthChanged = Math.abs(curW - lastObservedWidth) >= 8;
        lastObservedWidth = curW;
        window.requestAnimationFrame(() => {
          if (widthChanged && curW <= 1099 && window.engine && window.engine.pages && window.engine.pages.length > 0) {
            autoFitToViewport();
          }
          if (curW >= 1100) {
            setDrawerOpen(false);
          }
        });
      }, 240);
    };
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('orientationchange', handleViewportChange);

    // 6. Offset floating text-selection toolbar upward on touchscreens so iOS/Android native callout never hides it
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
