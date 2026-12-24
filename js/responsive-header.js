// Option 2 Pro Layout Controller (PDF Master Editor Pro)
(function () {
  'use strict';

  const THEME_KEY = 'pdfeditor_theme';
  const ROWS_KEY = 'pdfeditor_topbar_rows';

  let raf = null;
  let userRowPref = 'auto';
  try {
    const savedRows = localStorage.getItem(ROWS_KEY);
    if (savedRows && ['auto', '2', '3', '4'].includes(savedRows)) {
      userRowPref = savedRows;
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
      if (stage.clientWidth < 80) return; // Header currently hidden (e.g. landing screen active)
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

    const hh = Math.ceil(hdr.getBoundingClientRect().height) || 84;
    document.documentElement.style.setProperty('--hdr-h', hh + 'px');
    document.documentElement.style.setProperty('--fmt-h', '0px');
  }

  function scheduleLayoutFit() {
    if (raf) return;
    raf = window.requestAnimationFrame(applyRowMode);
  }

  function applyTheme(theme) {
    const t = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', t);
    try { localStorage.setItem(THEME_KEY, t); } catch (_) {}
    document.querySelectorAll('[data-theme-pick]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.themePick === t);
    });
  }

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
    // 1. Sync Theme & Row Preference UI
    const currentTheme = document.documentElement.getAttribute('data-theme') || 'light';
    applyTheme(currentTheme);
    document.querySelectorAll('[data-row-pick]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.rowPick === userRowPref);
    });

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
        triggerNativeColorChange('#000000');
        if (colorPop) colorPop.classList.remove('open');
      });
    }

    // Outside click & Escape dismissal for Color Popover and Account Dropdown, plus Ctrl+Shift+H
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
      } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'h') {
        e.preventDefault();
        document.body.classList.toggle('opt2-hide-top');
        scheduleLayoutFit();
      }
    });

    // 5. ResizeObserver for Overlap-Proof 2/3/4 Row Fitting
    applyRowMode();
    refreshOpt2AccountMenu();
    const nativeColor = document.getElementById('tool-color');
    if (nativeColor) syncOpt2ColorSquare(nativeColor.value);

    window.addEventListener('resize', scheduleLayoutFit, { passive: true });
    window.addEventListener('orientationchange', () => setTimeout(applyRowMode, 220));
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
    applyRowMode();
    refreshOpt2AccountMenu();
  });
})();
