(function () {
  'use strict';

  var container = document.getElementById('session-tabs');
  if (!container) return;

  var tabs = Array.prototype.slice.call(container.querySelectorAll('[role="tab"]'));
  var panels = Array.prototype.slice.call(container.querySelectorAll('[role="tabpanel"]'));
  if (!tabs.length || !panels.length) return;

  var validNames = tabs.map(function (t) { return t.dataset.tab; });

  function activate(name, updateUrl, moveFocus) {
    if (validNames.indexOf(name) === -1) name = validNames[0];
    tabs.forEach(function (tab) {
      var active = tab.dataset.tab === name;
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
      tab.setAttribute('tabindex', active ? '0' : '-1');
      if (active && moveFocus) tab.focus();
    });
    panels.forEach(function (panel) {
      var active = panel.dataset.tabPanel === name;
      panel.hidden = !active;
    });
    if (updateUrl && window.history && window.history.replaceState) {
      var url = new URL(window.location.href);
      url.searchParams.set('tab', name);
      url.hash = '';
      window.history.replaceState(null, '', url.pathname + url.search);
    }
    document.dispatchEvent(new CustomEvent('csi:tabchange', { detail: { tab: name } }));
  }

  tabs.forEach(function (tab, idx) {
    tab.addEventListener('click', function () {
      activate(tab.dataset.tab, true, false);
    });
    tab.addEventListener('keydown', function (e) {
      var nextIdx = null;
      if (e.key === 'ArrowRight') nextIdx = (idx + 1) % tabs.length;
      else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === 'Home') nextIdx = 0;
      else if (e.key === 'End') nextIdx = tabs.length - 1;
      if (nextIdx !== null) {
        e.preventDefault();
        activate(tabs[nextIdx].dataset.tab, true, true);
      }
    });
  });

  // Also allow links/buttons inside panels with data-goto-tab to switch tabs
  container.addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('[data-goto-tab]') : null;
    if (!btn) return;
    e.preventDefault();
    activate(btn.dataset.gotoTab, true, true);
  });

  var initial = null;
  var hashName = window.location.hash ? window.location.hash.slice(1) : '';
  if (validNames.indexOf(hashName) !== -1) {
    initial = hashName;
  } else {
    var params = new URLSearchParams(window.location.search);
    var qTab = params.get('tab');
    if (qTab && validNames.indexOf(qTab) !== -1) initial = qTab;
  }
  if (initial) {
    activate(initial, false, false);
  }
})();
