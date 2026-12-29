/**
 * Option 2 Pro Layout Controller (PDF Master Editor Pro)
 * - Overlap-proof centered editorial top bar (Auto / 2 Rows / 3 Rows / 4 Rows via ResizeObserver)
 * - Hide / Restore Top Bar (Ctrl+Shift+H) & Left Vertical Rail with fixed restore tabs
 * - Round User Initials (RP) Account Dropdown (Full Name, E-mail, PDF metadata status, Light/Dark Mode, Top Rows)
 * - Persistent Square Color Button Dropdown (Swatches + Full Spectrum + Custom Picker + Esc/Outside close)
 * - Left Drawer collapse & proxy actions
 */
(function () {
  'use strict';

  const THEME_KEY = 'pdfeditor_theme';
  const THEME_PRESET_KEY = 'pdfeditor_theme_preset';
  const LAST_LIGHT_KEY = 'pdfeditor_last_light_preset';
  const LAST_DARK_KEY = 'pdfeditor_last_dark_preset';
  const DRAGON_KEY = 'pdfeditor_show_dragon';
  const ROWS_KEY = 'pdfeditor_topbar_rows';
  const LAYOUT_KEY = 'pdfeditor_workspace_layout';
  const SIDEBAR_W_KEY = 'pdfeditor_sidebar_width';
  const NAV_PAD_KEY = 'pdfeditor_nav_pad_open';

  const SIDEBAR_DEFAULT_W = 262;
  const SIDEBAR_MIN_W = 210;
  const SIDEBAR_MAX_W = SIDEBAR_DEFAULT_W * 2; // 524px — exactly double default width
  const SIDEBAR_RETRACT_THRESHOLD = 130;

  const LAYOUT_LABELS = {
    auto: 'Auto (Smart Fit)',
    classic: 'Classic Ribbon',
    studio: 'Studio Workspace',
    focus: 'Focus Mode',
    mobile: 'Touch Compact'
  };

  const THEME_PRESETS = {
    'crisp-daylight-pro': { mode: 'light', label: 'Crisp Daylight', metaColor: '#ffffff' },
    'dragon-scale-silver': { mode: 'light', label: 'Dragon Silver', metaColor: '#fafbfd' },
    'neutral-studio-light': { mode: 'light', label: 'Neutral Studio', metaColor: '#ffffff' },
    'warm-paper-terracotta': { mode: 'light', label: 'Warm Paper', metaColor: '#faf9f6' },
    'nordic-sage-jade': { mode: 'light', label: 'Nordic Sage', metaColor: '#fcfdfc' },
    'obsidian-dragon-forge': { mode: 'dark', label: 'Obsidian Dragon', metaColor: '#11151f' },
    'carbon-studio-dark': { mode: 'dark', label: 'Carbon Studio', metaColor: '#2c2c2c' },
    'ninja-cyber-deck': { mode: 'dark', label: 'Ninja Cyber', metaColor: '#131c31' },
    'slate-studio': { mode: 'dark', label: 'Slate Studio', metaColor: '#1e293b' },
    'phantom-midnight-violet': { mode: 'dark', label: 'Phantom Violet', metaColor: '#17132b' }
  };

  let raf = null;
  let userRowPref = 'auto';
  let userLayoutPref = 'auto';
  let lastNonFocusLayout = 'auto';
  let studioAutoOpenedSidebar = false;
  let studioAutoOpenedComments = false;
  let userDismissedStudioSidebar = false;
  let userDismissedStudioComments = false;
  let lastResolvedLayout = null;
  try {
    const savedRows = localStorage.getItem(ROWS_KEY);
    if (savedRows && ['auto', '2', '3', '4'].includes(savedRows)) {
      userRowPref = savedRows;
    }
    const savedLayout = localStorage.getItem(LAYOUT_KEY);
    if (savedLayout && ['auto', 'classic', 'studio', 'focus'].includes(savedLayout)) {
      userLayoutPref = savedLayout;
      if (savedLayout !== 'focus') lastNonFocusLayout = savedLayout;
    }
  } catch (_) {}

  function computeInitials(name) {
    const cleaned = String(name || '').trim();
    if (!cleaned) return 'U';
    const parts = cleaned.split(/\s+/).filter(Boolean);
    if (parts.length >= 2) {
      return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
    }
    return cleaned.slice(0, 2).toUpperCase();
  }

  function applyRowMode() {
    raf = null;
    const hdr = document.getElementById('app-header');
    const stage = document.getElementById('opt2-topbar-stage');
    const block = document.getElementById('opt2-topbar-block');
    if (!hdr) return;

    document.body.classList.remove('hdr-lv1', 'hdr-lv2', 'hdr-lv3', 'fmt-wrap');

    if (stage && block) {
      if (stage.clientWidth >= 80) {
        const avail = Math.max(0, stage.clientWidth - 28);
        let target = 2;
        if (userRowPref === 'auto') {
          if (avail >= 1175) target = 2;
          else if (avail >= 780) target = 3;
          else target = 4;
        } else {
          const wanted = parseInt(userRowPref, 10);
          // Safety guard: never allow buttons to collide if window shrinks narrower than chosen row count
          if (wanted === 2 && avail < 1155) target = (avail >= 780) ? 3 : 4;
          else if (wanted === 3 && avail < 780) target = 4;
          else target = wanted;
        }
        block.classList.remove('mode-2', 'mode-3', 'mode-4');
        block.classList.add('mode-' + target);
      }
    }

    const isFocus = document.documentElement.getAttribute('data-layout-active') === 'focus';
    const hh = isFocus ? 0 : (Math.ceil(hdr.getBoundingClientRect().height) || 84);
    document.documentElement.style.setProperty('--hdr-h', hh + 'px');
    document.documentElement.style.setProperty('--fmt-h', '0px');
  }

  function scheduleLayoutFit() {
    if (raf) return;
    raf = window.requestAnimationFrame(applyRowMode);
  }

  function resolveEffectiveLayout(pref, width) {
    const vw = typeof width === 'number' && width > 0 ? width : (window.innerWidth || 1280);
    if (pref === 'focus') return 'focus';
    if (pref === 'studio') return 'studio';
    if (pref === 'classic') return vw < 768 ? 'mobile' : 'classic';
    // Auto (Smart Fit): wide monitors (>=1800px) -> Studio 3-Pane, phones (<768px) -> Touch Compact, laptops/tablets -> Classic Ribbon
    if (vw >= 1800) return 'studio';
    if (vw < 768) return 'mobile';
    return 'classic';
  }

  function detectScreenTierLabel(width) {
    const vw = typeof width === 'number' && width > 0 ? width : (window.innerWidth || 1280);
    if (vw >= 3000) return `Ultrawide (${vw}px)`;
    if (vw >= 1800) return `Wide Display (${vw}px)`;
    if (vw >= 1100) return `Desktop (${vw}px)`;
    if (vw >= 768) return `Tablet (${vw}px)`;
    return `Mobile (${vw}px)`;
  }

  function syncAppearanceSummaries() {
    const presetId = document.documentElement.getAttribute('data-theme-preset') || 'crisp-daylight-pro';
    const meta = THEME_PRESETS[presetId] || THEME_PRESETS['crisp-daylight-pro'];
    const modeWord = meta.mode === 'dark' ? 'Dark' : 'Light';
    const vw = window.innerWidth || 1280;
    const activeLayout = document.documentElement.getAttribute('data-layout-active') || resolveEffectiveLayout(userLayoutPref, vw);
    const prefLabel = LAYOUT_LABELS[userLayoutPref] || 'Auto (Smart Fit)';
    const activeLabel = LAYOUT_LABELS[activeLayout] || 'Classic Ribbon';

    const acctSummary = document.getElementById('opt2-appearance-summary');
    if (acctSummary) {
      acctSummary.textContent = `${modeWord} · ${meta.label} · ${prefLabel}`;
    }

    const detectPill = document.getElementById('ap-live-detect-pill');
    if (detectPill) {
      detectPill.textContent = userLayoutPref === 'auto'
        ? `Auto → ${activeLabel}`
        : `Active: ${activeLabel}`;
    }

    const tierBadge = document.getElementById('ap-screen-tier-badge');
    if (tierBadge) {
      tierBadge.textContent = detectScreenTierLabel(vw);
    }

    const footerSummary = document.getElementById('ap-footer-summary');
    if (footerSummary) {
      footerSummary.textContent = userLayoutPref === 'auto'
        ? `${meta.label} · Auto (${activeLabel})`
        : `${meta.label} · ${prefLabel}`;
    }
  }

  function syncStudioAndFocusPanels(activeLayout, isExplicitPick) {
    const vw = window.innerWidth || 1280;
    const sb = document.getElementById('app-sidebar');
    const isLanding = document.documentElement.classList.contains('landing-active');
    if (isLanding) return;

    if (isExplicitPick) {
      userDismissedStudioSidebar = false;
      userDismissedStudioComments = false;
    }

    if (activeLayout === 'focus') {
      // Collapse full chrome panels so Focus Mode delivers an unobstructed edge-to-edge canvas
      if (sb && !sb.classList.contains('opt2-collapsed')) {
        sb.classList.add('opt2-collapsed');
        studioAutoOpenedSidebar = false;
      }
      if (typeof window.setRightCommentsPanelOpen === 'function') {
        const panel = document.getElementById('right-comments-panel');
        if (panel && panel.classList.contains('is-open')) {
          window.setRightCommentsPanelOpen(false);
          studioAutoOpenedComments = false;
        }
      }
      return;
    }

    if (activeLayout === 'studio') {
      // On desktop/wide displays, dock Left Pages Drawer; on wide monitors (>=1680px explicit Studio or >=1800px Auto), also dock Right Comments side-by-side
      const canDockLeft = vw >= 1100;
      const canDockRight = (userLayoutPref === 'studio') ? (vw >= 1520) : (vw >= 1800);

      if (canDockLeft && sb && sb.classList.contains('opt2-collapsed') && !userDismissedStudioSidebar) {
        sb.classList.remove('opt2-collapsed');
        studioAutoOpenedSidebar = true;
        const activeTab = document.querySelector('.opt2-rail-btn[data-sidebar-tab].active');
        if (!activeTab) {
          const pagesBtn = document.querySelector('.opt2-rail-btn[data-sidebar-tab="pages"]');
          if (pagesBtn) {
            pagesBtn.classList.add('active');
            pagesBtn.setAttribute('aria-selected', 'true');
          }
          const pagesPane = document.getElementById('sidebar-pane-pages');
          if (pagesPane) pagesPane.classList.add('active');
        }
      }

      if (canDockRight && !userDismissedStudioComments) {
        const panel = document.getElementById('right-comments-panel');
        if (panel && !panel.classList.contains('is-open')) {
          if (typeof window.setRightCommentsPanelOpen === 'function') {
            window.setRightCommentsPanelOpen(true);
          } else {
            panel.classList.add('is-open');
            document.body.classList.add('comments-drawer-open');
            const tbtn = document.getElementById('btn-toggle-comments-panel');
            if (tbtn) {
              tbtn.classList.add('is-panel-open');
              tbtn.setAttribute('aria-expanded', 'true');
            }
          }
          studioAutoOpenedComments = true;
        }
      } else if (!canDockRight && studioAutoOpenedComments) {
        if (typeof window.setRightCommentsPanelOpen === 'function') {
          window.setRightCommentsPanelOpen(false);
        } else {
          const panel = document.getElementById('right-comments-panel');
          if (panel) panel.classList.remove('is-open');
          document.body.classList.remove('comments-drawer-open');
        }
        studioAutoOpenedComments = false;
      }
      return;
    }

    // Switching back to Classic or Mobile: cleanly retract panels auto-opened by Studio (or both side drawers when explicitly choosing Classic Ribbon)
    const shouldCollapseLeft = studioAutoOpenedSidebar || (isExplicitPick && activeLayout === 'classic');
    if (shouldCollapseLeft && sb && !sb.classList.contains('opt2-collapsed')) {
      sb.classList.add('opt2-collapsed');
      document.querySelectorAll('.opt2-rail-btn[data-sidebar-tab]').forEach((b) => {
        b.classList.remove('active');
        b.setAttribute('aria-selected', 'false');
      });
    }
    studioAutoOpenedSidebar = false;

    const shouldCollapseRight = studioAutoOpenedComments || (isExplicitPick && activeLayout === 'classic');
    if (shouldCollapseRight) {
      if (typeof window.setRightCommentsPanelOpen === 'function') {
        window.setRightCommentsPanelOpen(false);
      } else {
        const panel = document.getElementById('right-comments-panel');
        if (panel) panel.classList.remove('is-open');
        document.body.classList.remove('comments-drawer-open');
      }
    }
    studioAutoOpenedComments = false;
  }

  function syncFocusPillMirror() {
    const zoomInp = document.getElementById('zoom-input');
    const zoomLbl = document.getElementById('focus-pill-zoom-label');
    if (zoomInp && zoomLbl) {
      zoomLbl.textContent = zoomInp.value || '100%';
    }
    const mirrorPairs = [
      ['fpi-select', 'btn-ww-select'],
      ['fpi-edit-text', 'btn-ww-edit-text'],
      ['fpi-highlight', 'btn-ribbon-highlight'],
      ['fpi-draw', 'tool-draw'],
      ['fpi-comments', 'btn-toggle-comments-panel']
    ];
    mirrorPairs.forEach(([pillId, srcId]) => {
      const pillBtn = document.getElementById(pillId);
      const srcBtn = document.getElementById(srcId);
      if (!pillBtn || !srcBtn) return;
      const isAct = srcBtn.classList.contains('active') || srcBtn.classList.contains('is-panel-open');
      pillBtn.classList.toggle('active', isAct);
    });
    const undoPill = document.getElementById('fpi-undo');
    const undoSrc = document.getElementById('btn-undo');
    if (undoPill && undoSrc) {
      undoPill.disabled = Boolean(undoSrc.disabled);
    }
  }

  function applyWorkspaceLayout(pref, options) {
    const opts = options || {};
    const valid = ['auto', 'classic', 'studio', 'focus'];
    const resolvedPref = valid.includes(pref) ? pref : 'auto';
    userLayoutPref = resolvedPref;
    if (resolvedPref !== 'focus') {
      lastNonFocusLayout = resolvedPref;
    }

    const vw = window.innerWidth || 1280;
    const activeLayout = resolveEffectiveLayout(resolvedPref, vw);

    document.documentElement.setAttribute('data-layout-pref', resolvedPref);
    document.documentElement.setAttribute('data-layout-active', activeLayout);

    if (activeLayout !== 'focus') {
      document.body.classList.remove('opt2-hide-top', 'opt2-hide-left');
    }

    if (opts.persist !== false) {
      try { localStorage.setItem(LAYOUT_KEY, resolvedPref); } catch (_) {}
    }

    document.querySelectorAll('[data-layout-pick]').forEach((card) => {
      const isMatch = card.dataset.layoutPick === resolvedPref;
      card.classList.toggle('active', isMatch);
      card.setAttribute('aria-checked', isMatch ? 'true' : 'false');
    });

    const isLanding = document.documentElement.classList.contains('landing-active');
    if (!isLanding && (activeLayout !== lastResolvedLayout || opts.explicit || opts.forceDockSync)) {
      syncStudioAndFocusPanels(activeLayout, Boolean(opts.explicit));
      lastResolvedLayout = activeLayout;
    }

    syncAppearanceSummaries();
    syncFocusPillMirror();
    scheduleLayoutFit();
  }

  function openAppearanceModal() {
    const acctMenu = document.getElementById('opt2-account-menu');
    const avatarBtn = document.getElementById('btn-user-profile-badge');
    if (acctMenu) acctMenu.classList.remove('open');
    if (avatarBtn) avatarBtn.setAttribute('aria-expanded', 'false');
    syncAppearanceSummaries();
    const m = document.getElementById('modal-appearance');
    if (m) m.classList.add('active');
  }

  window.applyPdfEditorWorkspaceLayout = (pref) => applyWorkspaceLayout(pref, { explicit: true, persist: true });
  window.getPdfEditorWorkspaceLayout = () => ({
    pref: userLayoutPref,
    active: document.documentElement.getAttribute('data-layout-active') || resolveEffectiveLayout(userLayoutPref, window.innerWidth)
  });
  window.openAppearanceModal = openAppearanceModal;

  function applyThemePreset(presetId) {
    const resolvedId = THEME_PRESETS[presetId] ? presetId : 'crisp-daylight-pro';
    const meta = THEME_PRESETS[resolvedId];
    const mode = meta.mode;
    document.documentElement.classList.add('theme-switching');
    document.documentElement.setAttribute('data-theme', mode);
    document.documentElement.setAttribute('data-theme-preset', resolvedId);
    // Force atomic synchronous style flush so all buttons/cards snap to the new theme simultaneously
    void document.documentElement.offsetHeight;
    window.requestAnimationFrame(() => {
      document.documentElement.classList.remove('theme-switching');
    });
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute('content', meta.metaColor);
    try {
      localStorage.setItem(THEME_KEY, mode);
      localStorage.setItem(THEME_PRESET_KEY, resolvedId);
      localStorage.setItem(mode === 'dark' ? LAST_DARK_KEY : LAST_LIGHT_KEY, resolvedId);
    } catch (_) {}
    document.querySelectorAll('[data-theme-pick]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.themePick === mode);
    });
    document.querySelectorAll('[data-theme-preset-pick]').forEach((btn) => {
      const isMatch = btn.dataset.themePresetPick === resolvedId;
      btn.classList.toggle('active', isMatch);
      btn.setAttribute('aria-checked', isMatch ? 'true' : 'false');
    });
    const activeLbl = document.getElementById('opt2-theme-active-label');
    if (activeLbl) activeLbl.textContent = meta.label;
    syncAppearanceSummaries();
  }

  function applyTheme(theme) {
    const t = theme === 'dark' ? 'dark' : 'light';
    let targetPreset = t === 'dark' ? 'obsidian-dragon-forge' : 'crisp-daylight-pro';
    try {
      const remembered = localStorage.getItem(t === 'dark' ? LAST_DARK_KEY : LAST_LIGHT_KEY);
      if (remembered && THEME_PRESETS[remembered] && THEME_PRESETS[remembered].mode === t) {
        targetPreset = remembered;
      }
    } catch (_) {}
    applyThemePreset(targetPreset);
  }

  function applyDragonVisibility(show) {
    const visible = show !== false && show !== 'hide' && show !== 'false';
    if (visible) {
      document.documentElement.removeAttribute('data-hide-dragon');
    } else {
      document.documentElement.setAttribute('data-hide-dragon', 'true');
    }
    try { localStorage.setItem(DRAGON_KEY, visible ? 'true' : 'false'); } catch (_) {}
    document.querySelectorAll('[data-dragon-pick]').forEach((btn) => {
      btn.classList.toggle('active', (btn.dataset.dragonPick === 'show') === visible);
    });
  }

  window.applyPdfEditorThemePreset = applyThemePreset;
  window.applyPdfEditorDragonVisibility = applyDragonVisibility;

  function refreshOpt2AccountMenu() {
    const fullName = (typeof window._getCurrentAppUser === 'function' ? window._getCurrentAppUser() : '') || 'User';
    const profile = (typeof window.getLandingUserProfile === 'function') ? window.getLandingUserProfile() : null;
    const displayName = (profile && profile.fullName) ? profile.fullName : fullName;
    const email = (profile && profile.email) ? String(profile.email).trim() : '';
    const excludeEmail = profile ? Boolean(profile.excludeEmailFromPdf) : true;

    const initEl = document.getElementById('user-initials-label');
    if (initEl) initEl.textContent = computeInitials(displayName);

    const nameEl = document.getElementById('user-profile-name-label');
    if (nameEl) nameEl.textContent = displayName;

    const emailEl = document.getElementById('opt2-acct-email');
    if (emailEl) emailEl.textContent = email || 'No e-mail address provided';

    const metaBox = document.getElementById('opt2-acct-meta-box');
    const metaText = document.getElementById('opt2-acct-meta-text');
    const metaBtn = document.getElementById('btn-opt2-toggle-meta');

    if (metaBox && metaText && metaBtn) {
      if (!email) {
        metaBox.classList.add('private');
        metaText.textContent = 'No e-mail provided — only your Full Name will be saved in PDF metadata.';
        metaBtn.style.display = 'none';
      } else if (excludeEmail) {
        metaBox.classList.add('private');
        metaText.textContent = 'Privacy active: Your e-mail will NOT be saved in PDF metadata.';
        metaBtn.textContent = 'Include';
        metaBtn.style.display = 'inline-block';
      } else {
        metaBox.classList.remove('private');
        metaText.textContent = 'Your e-mail will be embedded in saved PDF metadata along with your name.';
        metaBtn.textContent = 'Exclude';
        metaBtn.style.display = 'inline-block';
      }
    }

    const avatarBtn = document.getElementById('btn-user-profile-badge');
    if (avatarBtn) {
      avatarBtn.title = `${displayName}${email ? ' (' + email + ')' : ''} — Account, Theme & Top Menu Settings`;
    }
  }
  window.refreshOpt2AccountMenu = refreshOpt2AccountMenu;

  function syncOpt2ColorSquare(hex) {
    const clean = String(hex || '#000000').trim();
    const sq = document.getElementById('btn-color-square-trigger');
    const hexInp = document.getElementById('opt2-color-hex-input');
    const hexPrev = document.getElementById('opt2-color-hex-preview');
    if (sq) sq.style.backgroundColor = clean;
    if (hexInp && document.activeElement !== hexInp) hexInp.value = clean.toUpperCase();
    if (hexPrev) hexPrev.textContent = clean.toUpperCase();
    document.querySelectorAll('#opt2-ext-swatches .opt2-ext-swatch').forEach((b) => {
      b.classList.toggle('active', (b.dataset.hex || '').toLowerCase() === clean.toLowerCase());
    });
  }
  window.syncOpt2ColorSquare = syncOpt2ColorSquare;

  function hslToHex(h, s, l) {
    s /= 100;
    l /= 100;
    const k = (n) => (n + h / 30) % 12;
    const a = s * Math.min(l, 1 - l);
    const f = (n) => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
    const toHex = (x) => Math.round(x * 255).toString(16).padStart(2, '0');
    return '#' + toHex(f(0)) + toHex(f(8)) + toHex(f(4));
  }

  function triggerNativeColorChange(hex) {
    const inp = document.getElementById('tool-color');
    if (!inp) return;
    inp.value = hex;
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    inp.dispatchEvent(new Event('change', { bubbles: true }));
    syncOpt2ColorSquare(hex);
  }

  function initOption2Chrome() {
    // 1. Sync Theme Preset, Dragon Toggle & Row Preference UI
    const currentPreset = document.documentElement.getAttribute('data-theme-preset');
    const currentTheme = document.documentElement.getAttribute('data-theme') || 'light';
    if (currentPreset && THEME_PRESETS[currentPreset]) {
      applyThemePreset(currentPreset);
    } else {
      applyTheme(currentTheme);
    }
    let showDragonPref = true;
    try {
      if (localStorage.getItem(DRAGON_KEY) === 'false') showDragonPref = false;
    } catch (_) {}
    applyDragonVisibility(showDragonPref);
    document.querySelectorAll('[data-row-pick]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.rowPick === userRowPref);
    });
    applyWorkspaceLayout(userLayoutPref, { persist: false, explicit: false });

    // Re-sync layout & Studio docking once user enters editor from landing page
    const rootObserver = new MutationObserver(() => {
      if (!document.documentElement.classList.contains('landing-active')) {
        applyWorkspaceLayout(userLayoutPref, { persist: false, explicit: false, forceDockSync: true });
      }
    });
    rootObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

    // 2. Round Initials (RP) Account Dropdown
    const avatarBtn = document.getElementById('btn-user-profile-badge');
    const acctMenu = document.getElementById('opt2-account-menu');
    const colorPop = document.getElementById('opt2-color-popover');

    if (avatarBtn && acctMenu) {
      avatarBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (colorPop) colorPop.classList.remove('open');
        document.querySelectorAll('.pro-menu-anchor.open').forEach((a) => a.classList.remove('open'));
        refreshOpt2AccountMenu();
        const isOpen = acctMenu.classList.toggle('open');
        avatarBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      });
      acctMenu.addEventListener('click', (e) => e.stopPropagation());
    }

    const btnEditName = document.getElementById('btn-acct-edit-name');
    if (btnEditName) {
      btnEditName.addEventListener('click', () => {
        if (acctMenu) acctMenu.classList.remove('open');
        if (typeof window.promptSetDisplayName === 'function') {
          window.promptSetDisplayName();
        }
        refreshOpt2AccountMenu();
      });
    }

    const btnToggleMeta = document.getElementById('btn-opt2-toggle-meta');
    if (btnToggleMeta) {
      btnToggleMeta.addEventListener('click', () => {
        const p = (typeof window.getLandingUserProfile === 'function') ? window.getLandingUserProfile() : null;
        const nextExclude = p ? !p.excludeEmailFromPdf : true;
        if (typeof window.setLandingExcludeEmail === 'function') {
          window.setLandingExcludeEmail(nextExclude);
        }
        refreshOpt2AccountMenu();
      });
    }

    document.querySelectorAll('[data-theme-pick]').forEach((btn) => {
      btn.addEventListener('click', () => applyTheme(btn.dataset.themePick));
    });

    const btnOpenAppearance = document.getElementById('btn-open-appearance') || document.getElementById('btn-open-color-themes');
    if (btnOpenAppearance) {
      btnOpenAppearance.addEventListener('click', openAppearanceModal);
    }
    const appearanceModal = document.getElementById('modal-appearance');
    if (appearanceModal) {
      appearanceModal.addEventListener('click', (e) => {
        if (e.target === appearanceModal) appearanceModal.classList.remove('active');
      });
      appearanceModal.querySelectorAll('[data-close-modal="modal-appearance"]').forEach((btn) => {
        btn.addEventListener('click', () => appearanceModal.classList.remove('active'));
      });
    }

    // Hover/press "Peek" button inside Appearance modal makes the card translucent to preview the full live workspace
    const btnPeek = document.getElementById('btn-ap-peek');
    if (btnPeek && appearanceModal) {
      const setPeek = (on) => appearanceModal.classList.toggle('is-peeking', Boolean(on));
      btnPeek.addEventListener('mouseenter', () => setPeek(true));
      btnPeek.addEventListener('mouseleave', () => setPeek(false));
      btnPeek.addEventListener('pointerdown', () => setPeek(true));
      btnPeek.addEventListener('pointerup', () => setPeek(false));
      btnPeek.addEventListener('pointercancel', () => setPeek(false));
      btnPeek.addEventListener('blur', () => setPeek(false));
    }

    // Reset Defaults button inside Appearance modal
    const btnResetDefaults = document.getElementById('btn-ap-reset-defaults');
    if (btnResetDefaults) {
      btnResetDefaults.addEventListener('click', () => {
        applyThemePreset('crisp-daylight-pro');
        applyDragonVisibility(true);
        userRowPref = 'auto';
        try { localStorage.setItem(ROWS_KEY, 'auto'); } catch (_) {}
        document.querySelectorAll('[data-row-pick]').forEach((b) => {
          b.classList.toggle('active', b.dataset.rowPick === 'auto');
        });
        applyWorkspaceLayout('auto', { explicit: true, persist: true });
      });
    }

    document.querySelectorAll('[data-layout-pick]').forEach((card) => {
      card.addEventListener('click', () => {
        applyWorkspaceLayout(card.dataset.layoutPick, { explicit: true, persist: true });
      });
    });

    // Focus Mode Floating Pill Island proxy wiring & live tool/zoom mirroring
    document.querySelectorAll('[data-focus-proxy]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = document.getElementById(btn.dataset.focusProxy);
        if (target) target.click();
        setTimeout(syncFocusPillMirror, 40);
      });
    });
    const btnFocusAppearance = document.getElementById('btn-focus-appearance');
    if (btnFocusAppearance) {
      btnFocusAppearance.addEventListener('click', openAppearanceModal);
    }
    const btnFocusExit = document.getElementById('btn-focus-exit');
    if (btnFocusExit) {
      btnFocusExit.addEventListener('click', () => {
        const backTo = lastNonFocusLayout && lastNonFocusLayout !== 'focus' ? lastNonFocusLayout : 'auto';
        applyWorkspaceLayout(backTo, { explicit: true, persist: true });
      });
    }

    // Keep Focus Pill zoom & active states synchronized when tools/zoom change
    const zoomInputEl = document.getElementById('zoom-input');
    if (zoomInputEl) {
      zoomInputEl.addEventListener('change', syncFocusPillMirror);
      zoomInputEl.addEventListener('input', syncFocusPillMirror);
    }
    const mirrorTargets = ['btn-ww-select', 'btn-ww-edit-text', 'btn-ribbon-highlight', 'tool-draw', 'btn-toggle-comments-panel', 'btn-undo'];
    const mirrorObs = new MutationObserver(syncFocusPillMirror);
    mirrorTargets.forEach((id) => {
      const el = document.getElementById(id);
      if (el) mirrorObs.observe(el, { attributes: true, attributeFilter: ['class', 'disabled'] });
    });
    document.addEventListener('click', (e) => {
      if (e.target && e.target.closest && e.target.closest('#btn-zoom-in, #btn-zoom-out, #wsb-zoom-in, #wsb-zoom-out, #wsb-zoom-pct, #fpi-zoom-in, #fpi-zoom-out')) {
        setTimeout(syncFocusPillMirror, 60);
      }
    });

    // Respect manual dismissal of left/right panels in Studio Workspace
    const closeCommentsBtn = document.getElementById('btn-close-right-comments');
    if (closeCommentsBtn) {
      closeCommentsBtn.addEventListener('click', () => {
        userDismissedStudioComments = true;
        studioAutoOpenedComments = false;
      });
    }

    // -----------------------------------------------------------------------
    // ISS-054: User-Resizable Left Submenu Panel (up to 2x width + retractable)
    // -----------------------------------------------------------------------
    const sidebarEl = document.getElementById('app-sidebar');
    const resizeHandle = document.getElementById('sidebar-resize-handle');

    function computeEffectiveMaxSidebarWidth() {
      const vw = window.innerWidth || 1280;
      const rcp = document.getElementById('right-comments-panel');
      const rcpW = (rcp && rcp.classList.contains('is-open')) ? (rcp.offsetWidth || 310) : 0;
      const railW = 80;
      const minCanvasW = 340;
      const safeCap = Math.max(SIDEBAR_MIN_W, vw - railW - rcpW - minCanvasW);
      return Math.max(SIDEBAR_MIN_W, Math.min(SIDEBAR_MAX_W, Math.floor(safeCap)));
    }

    function applyUserSidebarWidth(px, persist) {
      if (px == null || isNaN(px)) {
        document.documentElement.style.removeProperty('--opt2-drawer-user-w');
        if (persist) {
          try { localStorage.removeItem(SIDEBAR_W_KEY); } catch (_) {}
        }
        return;
      }
      const maxAllowed = computeEffectiveMaxSidebarWidth();
      const clamped = Math.max(SIDEBAR_MIN_W, Math.min(maxAllowed, Math.round(px)));
      document.documentElement.style.setProperty('--opt2-drawer-user-w', clamped + 'px');
      if (persist) {
        try { localStorage.setItem(SIDEBAR_W_KEY, String(clamped)); } catch (_) {}
      }
    }

    function collapseLeftDrawer() {
      userDismissedStudioSidebar = true;
      studioAutoOpenedSidebar = false;
      if (sidebarEl) sidebarEl.classList.add('opt2-collapsed');
      document.querySelectorAll('.opt2-rail-btn[data-sidebar-tab]').forEach((b) => {
        b.classList.remove('active');
        b.setAttribute('aria-selected', 'false');
      });
      scheduleLayoutFit();
    }

    // Restore saved sidebar width if present
    try {
      const savedSbW = parseInt(localStorage.getItem(SIDEBAR_W_KEY) || '', 10);
      if (savedSbW && savedSbW >= SIDEBAR_MIN_W && savedSbW <= SIDEBAR_MAX_W) {
        applyUserSidebarWidth(savedSbW, false);
      }
    } catch (_) {}

    if (resizeHandle && sidebarEl) {
      let draggingSb = false;
      let startX = 0;
      let startW = SIDEBAR_DEFAULT_W;
      let pendingCollapse = false;

      resizeHandle.addEventListener('pointerdown', (e) => {
        if (window.innerWidth <= 1099) return;
        e.preventDefault();
        draggingSb = true;
        pendingCollapse = false;
        startX = e.clientX;
        startW = sidebarEl.getBoundingClientRect().width || SIDEBAR_DEFAULT_W;
        resizeHandle.classList.add('is-dragging');
        document.body.classList.add('sidebar-resizing');
        try { resizeHandle.setPointerCapture(e.pointerId); } catch (_) {}
      });

      resizeHandle.addEventListener('pointermove', (e) => {
        if (!draggingSb) return;
        const delta = e.clientX - startX;
        const rawW = startW + delta;
        if (rawW <= SIDEBAR_RETRACT_THRESHOLD) {
          pendingCollapse = true;
          resizeHandle.classList.add('will-retract');
        } else {
          pendingCollapse = false;
          resizeHandle.classList.remove('will-retract');
          applyUserSidebarWidth(rawW, false);
        }
      });

      const finishSidebarDrag = (e) => {
        if (!draggingSb) return;
        draggingSb = false;
        resizeHandle.classList.remove('is-dragging', 'will-retract');
        document.body.classList.remove('sidebar-resizing');
        try { resizeHandle.releasePointerCapture(e.pointerId); } catch (_) {}
        if (pendingCollapse) {
          collapseLeftDrawer();
        } else {
          const finalW = sidebarEl.getBoundingClientRect().width || SIDEBAR_DEFAULT_W;
          applyUserSidebarWidth(finalW, true);
          scheduleLayoutFit();
        }
      };

      resizeHandle.addEventListener('pointerup', finishSidebarDrag);
      resizeHandle.addEventListener('pointercancel', finishSidebarDrag);

      // Double-click splitter handle retracts the panel cleanly
      resizeHandle.addEventListener('dblclick', (e) => {
        e.preventDefault();
        collapseLeftDrawer();
      });
    }

    // Clamp saved custom width cleanly on window resize or Studio right-panel toggle so canvas never squishes
    window.addEventListener('resize', () => {
      try {
        const curCustom = parseInt(document.documentElement.style.getPropertyValue('--opt2-drawer-user-w') || '', 10);
        if (curCustom) applyUserSidebarWidth(curCustom, false);
      } catch (_) {}
    }, { passive: true });

    // -----------------------------------------------------------------------
    // ISS-058: Right-Edge Compact Navigation Pad + Top View Menu Hook
    // -----------------------------------------------------------------------
    const navPad = document.getElementById('quick-nav-pad');
    const navToggleBtn = document.getElementById('btn-toggle-nav-pad');
    const navCloseBtn = document.getElementById('btn-close-nav-pad');
    const viewNavMenuItem = document.getElementById('btn-view-nav-pad');
    const viewNavBadge = document.getElementById('view-nav-pad-badge');
    const qnpStatusEl = document.getElementById('qnp-page-status');
    const qnpGotoInput = document.getElementById('qnp-goto-input');
    const qnpGotoBtn = document.getElementById('qnp-goto-btn');

    function getDocPageMetrics() {
      const eng = window.engine;
      const total = (eng && Array.isArray(eng.pages)) ? eng.pages.length : 0;
      const curIdx = (typeof window.getActivePageIndex === 'function') ? window.getActivePageIndex() : 0;
      return { total, curIdx: Math.max(0, Math.min(Math.max(0, total - 1), curIdx)) };
    }

    function refreshQuickNavPadStatus() {
      if (!qnpStatusEl) return;
      const { total, curIdx } = getDocPageMetrics();
      qnpStatusEl.textContent = total > 0 ? `${curIdx + 1} / ${total}` : '— / —';
      if (qnpGotoInput) {
        qnpGotoInput.placeholder = total > 0 ? `1–${total}` : 'Pg #';
      }
    }

    function navigateToPageIndex(targetIdx) {
      const eng = window.engine;
      if (!eng || !Array.isArray(eng.pages) || eng.pages.length === 0) {
        if (typeof window.showToast === 'function') {
          window.showToast('Open a PDF document first to navigate pages.', 'info', 2200);
        }
        return false;
      }
      const clamped = Math.max(0, Math.min(eng.pages.length - 1, targetIdx));
      if (typeof window.scrollToPage === 'function') {
        window.scrollToPage(clamped);
      } else {
        const pm = eng.pages[clamped];
        const el = (pm && pm.pageElement) || document.querySelector(`.page-wrapper[data-page-index="${clamped}"]`);
        if (el) {
          try { el.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (_) {}
        }
      }
      setTimeout(refreshQuickNavPadStatus, 180);
      return true;
    }

    function scrollViewportStep(dy) {
      const vp = document.getElementById('viewport');
      if (!vp) return;
      try {
        vp.scrollBy({ top: dy, behavior: 'smooth' });
      } catch (_) {
        vp.scrollTop += dy;
      }
      setTimeout(refreshQuickNavPadStatus, 220);
    }

    function setQuickNavPadOpen(isOpen, persist) {
      const open = Boolean(isOpen);
      if (navPad) navPad.classList.toggle('is-open', open);
      if (navToggleBtn) {
        navToggleBtn.classList.toggle('is-panel-open', open);
        navToggleBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      }
      if (viewNavMenuItem) viewNavMenuItem.classList.toggle('active', open);
      if (viewNavBadge) viewNavBadge.textContent = open ? 'On' : 'Off';
      if (open) refreshQuickNavPadStatus();
      if (persist !== false) {
        try { localStorage.setItem(NAV_PAD_KEY, open ? 'true' : 'false'); } catch (_) {}
      }
    }

    window.setQuickNavPadOpen = setQuickNavPadOpen;
    window.refreshQuickNavPadStatus = refreshQuickNavPadStatus;

    if (navToggleBtn) {
      navToggleBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = navPad && navPad.classList.contains('is-open');
        setQuickNavPadOpen(!isOpen, true);
      });
    }
    if (navCloseBtn) {
      navCloseBtn.addEventListener('click', () => setQuickNavPadOpen(false, true));
    }
    if (viewNavMenuItem) {
      viewNavMenuItem.addEventListener('click', () => {
        const isOpen = navPad && navPad.classList.contains('is-open');
        setQuickNavPadOpen(!isOpen, true);
        const anchor = viewNavMenuItem.closest('.pro-menu-anchor');
        if (anchor) anchor.classList.remove('open');
      });
    }

    // Wire Home, End, Left (Prev Page), Right (Next Page), Up (Scroll Up), Down (Scroll Down)
    document.getElementById('qnp-btn-home')?.addEventListener('click', () => {
      const vp = document.getElementById('viewport');
      if (vp) {
        try { vp.scrollTo({ top: 0, behavior: 'smooth' }); } catch (_) { vp.scrollTop = 0; }
      }
      navigateToPageIndex(0);
    });
    document.getElementById('qnp-btn-end')?.addEventListener('click', () => {
      const { total } = getDocPageMetrics();
      if (total > 0) navigateToPageIndex(total - 1);
      const vp = document.getElementById('viewport');
      if (vp) {
        try { vp.scrollTo({ top: vp.scrollHeight, behavior: 'smooth' }); } catch (_) { vp.scrollTop = vp.scrollHeight; }
      }
    });
    document.getElementById('qnp-btn-left')?.addEventListener('click', () => {
      const { curIdx } = getDocPageMetrics();
      navigateToPageIndex(curIdx - 1);
    });
    document.getElementById('qnp-btn-right')?.addEventListener('click', () => {
      const { curIdx } = getDocPageMetrics();
      navigateToPageIndex(curIdx + 1);
    });

    // Click + hold-repeat support for Up & Down smooth scrolling
    function bindHoldScroll(btnId, stepPx) {
      const btn = document.getElementById(btnId);
      if (!btn) return;
      let holdTimer = null;
      let didHold = false;
      const stopHold = () => {
        if (holdTimer) { clearInterval(holdTimer); holdTimer = null; }
      };
      btn.addEventListener('pointerdown', (e) => {
        if (e.button !== 0) return;
        didHold = false;
        stopHold();
        holdTimer = setInterval(() => {
          didHold = true;
          const vp = document.getElementById('viewport');
          if (vp) vp.scrollTop += stepPx * 0.45;
          refreshQuickNavPadStatus();
        }, 70);
      });
      btn.addEventListener('pointerup', stopHold);
      btn.addEventListener('pointerleave', stopHold);
      btn.addEventListener('pointercancel', stopHold);
      btn.addEventListener('click', () => {
        if (!didHold) scrollViewportStep(stepPx);
      });
    }
    bindHoldScroll('qnp-btn-up', -320);
    bindHoldScroll('qnp-btn-down', 320);

    function handleQuickNavGoTo() {
      if (!qnpGotoInput) return;
      const raw = (qnpGotoInput.value || '').trim();
      const { total } = getDocPageMetrics();
      if (total <= 0) {
        if (typeof window.showToast === 'function') window.showToast('Open a PDF document first.', 'info', 2200);
        return;
      }
      if (!/^\d+$/.test(raw)) {
        qnpGotoInput.classList.add('is-invalid');
        if (typeof window.showToast === 'function') window.showToast(`Enter a valid page number between 1 and ${total}.`, 'warning', 2400);
        return;
      }
      const num = parseInt(raw, 10);
      if (num < 1 || num > total) {
        qnpGotoInput.classList.add('is-invalid');
        if (typeof window.showToast === 'function') window.showToast(`Page must be between 1 and ${total}.`, 'warning', 2400);
        return;
      }
      qnpGotoInput.classList.remove('is-invalid');
      navigateToPageIndex(num - 1);
      qnpGotoInput.blur();
    }
    if (qnpGotoBtn) qnpGotoBtn.addEventListener('click', handleQuickNavGoTo);
    if (qnpGotoInput) {
      qnpGotoInput.addEventListener('input', () => qnpGotoInput.classList.remove('is-invalid'));
      qnpGotoInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          handleQuickNavGoTo();
        }
      });
    }

    // Keep Quick Nav page indicator synced smoothly while scrolling
    const vpEl = document.getElementById('viewport');
    if (vpEl) {
      let navScrollRaf = null;
      vpEl.addEventListener('scroll', () => {
        if (!navPad || !navPad.classList.contains('is-open')) return;
        if (navScrollRaf) return;
        navScrollRaf = window.requestAnimationFrame(() => {
          navScrollRaf = null;
          refreshQuickNavPadStatus();
        });
      }, { passive: true });
    }

    // Restore saved Navigation Pad preference cleanly (default closed so workspace stays uncluttered)
    try {
      if (localStorage.getItem(NAV_PAD_KEY) === 'true') {
        setQuickNavPadOpen(true, false);
      }
    } catch (_) {}

    document.querySelectorAll('[data-theme-preset-pick]').forEach((btn) => {
      btn.addEventListener('click', () => applyThemePreset(btn.dataset.themePresetPick));
    });

    document.querySelectorAll('[data-dragon-pick]').forEach((btn) => {
      btn.addEventListener('click', () => applyDragonVisibility(btn.dataset.dragonPick === 'show'));
    });

    document.querySelectorAll('[data-row-pick]').forEach((btn) => {
      btn.addEventListener('click', () => {
        userRowPref = btn.dataset.rowPick || 'auto';
        try { localStorage.setItem(ROWS_KEY, userRowPref); } catch (_) {}
        document.querySelectorAll('[data-row-pick]').forEach((b) => {
          b.classList.toggle('active', b === btn);
        });
        applyRowMode();
      });
    });

    // 3. Hide / Restore Top Bar & Left Rail
    const hideTop = document.getElementById('btn-hide-top-bar');
    const restoreTop = document.getElementById('btn-restore-top-bar');
    const hideLeft = document.getElementById('btn-hide-left-rail');
    const restoreLeft = document.getElementById('btn-restore-left-rail');

    if (hideTop) hideTop.addEventListener('click', () => document.body.classList.add('opt2-hide-top'));
    if (restoreTop) restoreTop.addEventListener('click', () => {
      document.body.classList.remove('opt2-hide-top');
      scheduleLayoutFit();
    });
    if (hideLeft) hideLeft.addEventListener('click', () => document.body.classList.add('opt2-hide-left'));
    if (restoreLeft) restoreLeft.addEventListener('click', () => document.body.classList.remove('opt2-hide-left'));

    // Drawer collapse × buttons & proxy buttons inside Sign/Protect drawers
    document.querySelectorAll('[data-close-drawer]').forEach((btn) => {
      btn.addEventListener('click', () => {
        userDismissedStudioSidebar = true;
        studioAutoOpenedSidebar = false;
        const sb = document.getElementById('app-sidebar');
        if (sb) sb.classList.add('opt2-collapsed');
        document.querySelectorAll('.opt2-rail-btn[data-sidebar-tab]').forEach((b) => {
          b.classList.remove('active');
          b.setAttribute('aria-selected', 'false');
        });
      });
    });

    document.querySelectorAll('[data-proxy-click]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = document.getElementById(btn.dataset.proxyClick);
        if (target) target.click();
      });
    });

    // 4. Persistent Color Square Dropdown (Swatches + Extended 18 Palette + Spectrum + Custom Picker)
    const colorTrigger = document.getElementById('btn-color-square-trigger');
    const extWrap = document.getElementById('opt2-ext-swatches');
    const spectrum = document.getElementById('opt2-spectrum-bar');
    const hexInp = document.getElementById('opt2-color-hex-input');
    const btnApplyColor = document.getElementById('btn-opt2-color-apply');
    const btnResetColor = document.getElementById('btn-opt2-color-reset');
    const dynSwatches = document.getElementById('color-swatches');

    const EXT_PALETTE = [
      '#1e293b', '#475569', '#94a3b8', '#cbd5e1', '#991b1b', '#dc2626',
      '#ea580c', '#d97706', '#eab308', '#16a34a', '#0d9488', '#0284c7',
      '#1d4ed8', '#4f46e5', '#7c3aed', '#db2777', '#be123c', '#581c87'
    ];
    if (extWrap) {
      extWrap.innerHTML = EXT_PALETTE.map((hex) =>
        `<button type="button" class="opt2-ext-swatch" data-hex="${hex}" style="background-color:${hex};" title="${hex.toUpperCase()}"></button>`
      ).join('');
      extWrap.addEventListener('click', (e) => {
        const sw = e.target.closest('.opt2-ext-swatch');
        if (!sw) return;
        e.stopPropagation();
        triggerNativeColorChange(sw.dataset.hex);
        if (colorPop) colorPop.classList.remove('open');
      });
    }

    if (colorTrigger && colorPop) {
      colorTrigger.addEventListener('mousedown', (e) => e.preventDefault());
      colorTrigger.addEventListener('click', (e) => {
        e.stopPropagation();
        if (acctMenu) acctMenu.classList.remove('open');
        const opening = !colorPop.classList.contains('open');
        colorPop.classList.toggle('open', opening);
        if (opening) {
          const inp = document.getElementById('tool-color');
          if (inp) syncOpt2ColorSquare(inp.value);
          // Prevent off-screen clipping on narrow windows
          colorPop.style.right = '0px';
          colorPop.style.left = 'auto';
          const rect = colorPop.getBoundingClientRect();
          if (rect.left < 8) {
            colorPop.style.right = `${Math.round(rect.left - 8)}px`;
          }
        }
      });

      colorPop.addEventListener('click', (e) => e.stopPropagation());
      colorPop.addEventListener('mousedown', (e) => {
        const tag = e.target && e.target.tagName;
        if (tag !== 'INPUT') e.preventDefault();
      });
    }

    if (dynSwatches) {
      dynSwatches.addEventListener('click', (e) => {
        if (e.target && e.target.closest('.color-swatch')) {
          setTimeout(() => { if (colorPop) colorPop.classList.remove('open'); }, 0);
        }
      });
    }

    if (spectrum) {
      spectrum.addEventListener('click', (e) => {
        const r = spectrum.getBoundingClientRect();
        const ratio = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
        triggerNativeColorChange(hslToHex(Math.round(ratio * 360), 90, 48));
      });
    }

    if (hexInp) {
      hexInp.addEventListener('input', () => {
        const v = hexInp.value.trim();
        if (/^#[0-9a-fA-F]{6}$/.test(v)) triggerNativeColorChange(v);
      });
      hexInp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          const v = hexInp.value.trim();
          if (/^#[0-9a-fA-F]{6}$/.test(v)) triggerNativeColorChange(v);
          if (colorPop) colorPop.classList.remove('open');
        }
      });
    }

    if (btnApplyColor) {
      btnApplyColor.addEventListener('click', () => {
        if (hexInp) {
          const v = hexInp.value.trim();
          if (/^#[0-9a-fA-F]{6}$/.test(v)) triggerNativeColorChange(v);
        }
        if (colorPop) colorPop.classList.remove('open');
      });
    }

    if (btnResetColor) {
      btnResetColor.addEventListener('click', () => {
        if (hexInp) hexInp.value = '#000000';
        triggerNativeColorChange('#000000');
        if (colorPop) colorPop.classList.remove('open');
      });
    }

    // Outside click & Escape dismissal for Color Popover and Account Dropdown, plus Ctrl+Shift+H Focus Toggle
    document.addEventListener('click', (e) => {
      if (acctMenu && acctMenu.classList.contains('open') && !e.target.closest('#opt2-avatar-anchor')) {
        acctMenu.classList.remove('open');
        if (avatarBtn) avatarBtn.setAttribute('aria-expanded', 'false');
      }
      if (colorPop && colorPop.classList.contains('open') && !e.target.closest('#color-option-group')) {
        colorPop.classList.remove('open');
      }
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        if (acctMenu) acctMenu.classList.remove('open');
        if (colorPop) colorPop.classList.remove('open');
        const apModal = document.getElementById('modal-appearance');
        if (apModal && apModal.classList.contains('active')) {
          apModal.classList.remove('active');
        }
      } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'h') {
        e.preventDefault();
        document.body.classList.toggle('opt2-hide-top');
        scheduleLayoutFit();
      }
    });

    // 5. ResizeObserver for Overlap-Proof 2/3/4 Row Fitting + Responsive Layout Re-evaluation
    applyRowMode();
    refreshOpt2AccountMenu();
    const nativeColor = document.getElementById('tool-color');
    if (nativeColor) syncOpt2ColorSquare(nativeColor.value);

    const onViewportResize = () => {
      applyWorkspaceLayout(userLayoutPref, { persist: false, explicit: false });
      scheduleLayoutFit();
    };
    window.addEventListener('resize', onViewportResize, { passive: true });
    window.addEventListener('orientationchange', () => setTimeout(onViewportResize, 220));
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(scheduleLayoutFit);
      const st = document.getElementById('opt2-topbar-stage');
      const hdr = document.getElementById('app-header');
      if (st) ro.observe(st);
      if (hdr) ro.observe(hdr);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initOption2Chrome);
  } else {
    initOption2Chrome();
  }
  window.addEventListener('load', () => {
    applyWorkspaceLayout(userLayoutPref, { persist: false, explicit: false, forceDockSync: true });
    applyRowMode();
    refreshOpt2AccountMenu();
  });
})();
