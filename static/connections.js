(function () {
  'use strict';

  function bindSubmitLock(formId, btnId, busyText) {
    var form = document.getElementById(formId);
    var btn = document.getElementById(btnId);
    if (!form || !btn) return;
    form.addEventListener('submit', function () {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = busyText;
    });
  }

  bindSubmitLock('ha-test-form', 'ha-test-btn', 'Testing connection…');
  bindSubmitLock('ha-discover-form', 'ha-discover-btn', 'Discovering sensors…');

  var configForm = document.getElementById('ha-config-form');
  if (!configForm) return;

  var maxSensors = parseInt(configForm.dataset.maxSensors || '16', 10);
  var baselineSensors = (configForm.dataset.baselineSensors || '')
    .split(',')
    .filter(Boolean)
    .sort()
    .join(',');
  var baselineHelper = configForm.dataset.baselineHelper || '';
  var hasSaved = configForm.dataset.hasSaved === '1';

  var checkboxes = Array.prototype.slice.call(
    configForm.querySelectorAll('input.ha-sensor-cb')
  );
  var helperSelect = document.getElementById('ha-helper-select');
  var countBadge = document.getElementById('ha-selected-count');
  var dirtyBadge = document.getElementById('ha-config-dirty-badge');
  var limitMsg = document.getElementById('ha-selection-limit-msg');
  var helperOptionPanels = Array.prototype.slice.call(
    configForm.querySelectorAll('.ha-helper-opts')
  );

  function updateHelperOptionsPanel() {
    if (!helperSelect) return;
    var selected = helperSelect.value || '';
    helperOptionPanels.forEach(function (panel) {
      panel.hidden = panel.dataset.helperEntity !== selected;
    });
  }

  function updateSelectionState() {
    var selected = [];
    checkboxes.forEach(function (cb) {
      if (cb.checked) selected.push(cb.value);
    });
    var count = selected.length;

    if (countBadge) {
      countBadge.textContent = count + ' / ' + maxSensors + ' selected';
      countBadge.className = count > 0 && count <= maxSensors ? 'badge ok' : 'badge warn';
    }

    var atLimit = count >= maxSensors;
    checkboxes.forEach(function (cb) {
      if (!cb.checked) cb.disabled = atLimit;
    });

    if (limitMsg && atLimit) {
      limitMsg.textContent = 'Maximum ' + maxSensors + ' movement-score sensors selected. Uncheck one to select another.';
    } else if (limitMsg) {
      limitMsg.textContent = 'Discovery availability reflects the snapshot time only and is not continuously polled. Display order is canonical by entity ID.';
    }

    if (dirtyBadge) {
      var currentSensors = selected.slice().sort().join(',');
      var currentHelper = helperSelect ? (helperSelect.value || '') : '';
      var matchesSaved = hasSaved && currentSensors === baselineSensors && currentHelper === baselineHelper;
      if (matchesSaved) {
        dirtyBadge.textContent = 'Saved';
        dirtyBadge.className = 'badge ok';
      } else if (hasSaved) {
        dirtyBadge.textContent = 'Unsaved changes';
        dirtyBadge.className = 'badge warn';
      } else {
        dirtyBadge.textContent = 'Unsaved';
        dirtyBadge.className = 'badge';
      }
    }
  }

  checkboxes.forEach(function (cb) {
    cb.addEventListener('change', updateSelectionState);
  });

  if (helperSelect) {
    helperSelect.addEventListener('change', function () {
      updateHelperOptionsPanel();
      updateSelectionState();
    });
  }

  updateHelperOptionsPanel();
  updateSelectionState();
})();
