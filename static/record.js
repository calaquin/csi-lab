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

  bindSubmitLock('rec-start-form', 'rec-start-btn', 'Starting recording…');
  bindSubmitLock('rec-stop-form', 'rec-stop-btn', 'Stopping recording…');
  bindSubmitLock('rec-save-form', 'rec-save-btn', 'Saving experiment…');
  bindSubmitLock('rec-discard-form', 'rec-discard-btn', 'Discarding draft…');

  var livePanel = document.getElementById('rec-live-panel');
  if (!livePanel || livePanel.dataset.active !== '1') return;

  var statusBadge = document.getElementById('rec-status-badge');
  var elapsedEl = document.getElementById('rec-elapsed');
  var sampleCountEl = document.getElementById('rec-sample-count');
  var labelCountEl = document.getElementById('rec-label-count');
  var currentLabelEl = document.getElementById('rec-current-label');
  var invalidEl = document.getElementById('rec-invalid-count');
  var unavailEl = document.getElementById('rec-unavail-count');
  var dupEl = document.getElementById('rec-dup-count');
  var oooEl = document.getElementById('rec-ooo-count');

  var sensorRows = {};
  var countNodes = livePanel.querySelectorAll('[data-sensor-count]');
  for (var i = 0; i < countNodes.length; i++) {
    sensorRows[countNodes[i].dataset.sensorCount] = {
      countEl: countNodes[i],
      statusEl: livePanel.querySelector('[data-sensor-status="' + CSS.escape(countNodes[i].dataset.sensorCount) + '"]')
    };
  }

  var timer = null;
  var inFlight = false;

  function fmtDuration(seconds) {
    var s = Math.max(0, Math.floor(seconds || 0));
    var mins = Math.floor(s / 60);
    var rem = s % 60;
    return mins + 'm ' + (rem < 10 ? '0' : '') + rem + 's';
  }

  function pollStatus() {
    if (inFlight) return;
    inFlight = true;
    fetch('/record/status', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (resp) {
        if (!resp.ok) throw new Error('Status poll failed');
        return resp.json();
      })
      .then(function (data) {
        if (!data || !data.status) return;
        if (data.status !== 'starting' && data.status !== 'recording' && data.status !== 'stopping') {
          if (timer) clearInterval(timer);
          window.location.reload();
          return;
        }
        if (statusBadge) statusBadge.textContent = data.status;
        if (elapsedEl) elapsedEl.textContent = fmtDuration(data.elapsed_s);
        if (sampleCountEl) sampleCountEl.textContent = String(data.sample_count || 0);
        if (labelCountEl) labelCountEl.textContent = String(data.label_count || 0);
        if (currentLabelEl) currentLabelEl.textContent = data.current_label || '—';
        if (invalidEl) invalidEl.textContent = String(data.invalid_events || 0);
        if (unavailEl) unavailEl.textContent = String(data.unavailable_events || 0);
        if (dupEl) dupEl.textContent = String(data.duplicate_events || 0);
        if (oooEl) oooEl.textContent = String(data.out_of_order_events || 0);

        var counts = data.per_sensor_counts || {};
        var statuses = data.per_sensor_status || {};
        Object.keys(sensorRows).forEach(function (eid) {
          var row = sensorRows[eid];
          if (row.countEl && Object.prototype.hasOwnProperty.call(counts, eid)) {
            row.countEl.textContent = String(counts[eid]);
          }
          if (row.statusEl && Object.prototype.hasOwnProperty.call(statuses, eid)) {
            row.statusEl.textContent = String(statuses[eid]);
          }
        });
      })
      .catch(function () {
        // Keep last visible state on transient poll error; next interval retries locally.
      })
      .finally(function () {
        inFlight = false;
      });
  }

  timer = setInterval(pollStatus, 1000);
})();
