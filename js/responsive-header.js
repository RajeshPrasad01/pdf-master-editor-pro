// responsive Header Fit - wraps top-bar and format-bar cleanly onto 2-3 rows
(function () {
  'use strict';
  var raf = null;

  function fit() {
    raf = null;
    var hdr = document.getElementById('app-header');
    var fmt = document.getElementById('winword-format-bar');
    if (!hdr) return;
    var b = document.body;

    // never hide buttons behind horizontal scrollbars - always allow clean
    b.classList.remove('hdr-lv1', 'hdr-lv2');
    b.classList.add('hdr-lv3', 'fmt-wrap');

    var hh = Math.ceil(hdr.getBoundingClientRect().height) || 40;
    var fh = fmt ? (Math.ceil(fmt.getBoundingClientRect().height) || 36) : 36;
    document.documentElement.style.setProperty('--hdr-h', hh + 'px');
    document.documentElement.style.setProperty('--fmt-h', fh + 'px');
  }

  function schedule() {
    if (raf) return;
    raf = window.requestAnimationFrame(fit);
  }

  function init() {
    fit();
    window.addEventListener('resize', schedule, { passive: true });
    window.addEventListener('orientationchange', function () { setTimeout(fit, 250); });
    try {
      var mq = window.matchMedia('(resolution: ' + window.devicePixelRatio + 'dppx)');
      if (mq && mq.addEventListener) mq.addEventListener('change', function () { setTimeout(fit, 120); });
    } catch (_e) { /* ignore */ }
    if (window.ResizeObserver) {
      var ro = new ResizeObserver(schedule);
      var h = document.getElementById('app-header');
      var f = document.getElementById('winword-format-bar');
      if (h) ro.observe(h);
      if (f) ro.observe(f);
    }
    setTimeout(fit, 350);
    setTimeout(fit, 1200);
    window.fitHeaderToWidth = fit;
    window.ResponsiveHeader = { recompute: fit };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
