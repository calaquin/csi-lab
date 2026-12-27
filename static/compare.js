(function () {
  'use strict';

  var root = document.getElementById('compare-interactive');
  if (!root) return;
  var idsAttr = root.dataset.sessionIds || '';
  if (!idsAttr) return;

  var darkQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function isDark() {
    return darkQuery ? darkQuery.matches : false;
  }

  function getPalette() {
    if (window.CSISensorPalette) {
      var p = window.CSISensorPalette.getThemePalette();
      return {
        bg: p.bg,
        grid: p.grid,
        axis: p.axis,
        ink: p.ink,
        muted: p.muted,
        bars: p.bars,
        fillAlpha: p.compareFillAlpha
      };
    }
    if (isDark()) {
      return {
        bg: '#141c25',
        grid: 'rgba(161, 174, 190, 0.16)',
        axis: '#6b7d91',
        ink: '#e7edf4',
        muted: '#a1aebe',
        bars: ['#56B4E9', '#E69F00', '#D494FF', '#61D4C5', '#F87171'],
        fillAlpha: '0.26'
      };
    }
    return {
      bg: '#fbfcfd',
      grid: 'rgba(23, 32, 44, 0.10)',
      axis: '#8b99ab',
      ink: '#17202c',
      muted: '#5a6678',
      bars: ['#0072B2', '#D55E00', '#7A3E9D', '#087F83', '#B91C1C'],
      fillAlpha: '0.20'
    };
  }

  function hexToRgba(hex, alpha) {
    var r = parseInt(hex.slice(1, 3), 16);
    var g = parseInt(hex.slice(3, 5), 16);
    var b = parseInt(hex.slice(5, 7), 16);
    return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
  }

  function fmtVal(v, digits) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    return v.toFixed(digits == null ? 3 : digits);
  }

  var state = {
    data: null,
    selectedLocation: '',
    selectedEntity: '',
    matrixStat: 'mean'
  };

  function drawCompareBoxPlot(canvas, locObj, entity) {
    var palette = getPalette();
    var rect = canvas.parentElement.getBoundingClientRect();
    var width = Math.max(280, Math.floor(rect.width));
    var rows = locObj.per_recording;
    var height = Math.max(180, 64 + rows.length * 46);
    var dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';

    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = palette.bg;
    ctx.fillRect(0, 0, width, height);

    var left = width < 540 ? 120 : 185;
    var right = 20;
    var top = 18;
    var bottom = 32;
    var plotW = Math.max(80, width - left - right);
    var plotH = Math.max(80, height - top - bottom);
    var xOf = function (v) { return left + v * plotW; };

    ctx.font = '11px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    [0, 0.25, 0.5, 0.75, 1.0].forEach(function (tick) {
      var px = Math.round(xOf(tick)) + 0.5;
      ctx.strokeStyle = tick === 0 || tick === 1 ? palette.axis : palette.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(px, top);
      ctx.lineTo(px, top + plotH);
      ctx.stroke();
      ctx.fillStyle = palette.muted;
      ctx.fillText(tick.toFixed(2), px, top + plotH + 6);
    });

    ctx.strokeStyle = palette.axis;
    ctx.strokeRect(left + 0.5, top + 0.5, plotW, plotH);

    var rowH = plotH / Math.max(1, rows.length);
    rows.forEach(function (rec, idx) {
      var cy = top + rowH * (idx + 0.5);
      var color = palette.bars[idx % palette.bars.length];
      var st = rec.present ? rec.sensors[entity] : null;

      ctx.fillStyle = palette.ink;
      ctx.font = '600 12px system-ui, sans-serif';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      var countTxt = st ? (' (n=' + st.count + ')') : ' (absent)';
      ctx.fillText(rec.session_name + countTxt, left - 10, cy, left - 14);

      if (!st || st.count === 0) {
        ctx.fillStyle = palette.muted;
        ctx.font = 'italic 12px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText(rec.present ? '0 measurements for this sensor' : 'Location not labeled in this recording', left + plotW / 2, cy);
        return;
      }

      var xMin = xOf(st.min);
      var xP25 = xOf(st.p25);
      var xMed = xOf(st.median);
      var xP75 = xOf(st.p75);
      var xMax = xOf(st.max);
      var boxHalf = Math.min(14, rowH * 0.28);

      ctx.strokeStyle = color;
      ctx.lineWidth = 1.75;
      ctx.beginPath();
      ctx.moveTo(xMin, cy);
      ctx.lineTo(xMax, cy);
      ctx.moveTo(xMin, cy - boxHalf * 0.55);
      ctx.lineTo(xMin, cy + boxHalf * 0.55);
      ctx.moveTo(xMax, cy - boxHalf * 0.55);
      ctx.lineTo(xMax, cy + boxHalf * 0.55);
      ctx.stroke();

      var boxW = Math.max(2, xP75 - xP25);
      ctx.fillStyle = hexToRgba(color, palette.fillAlpha);
      ctx.fillRect(xP25, cy - boxHalf, boxW, boxHalf * 2);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.75;
      ctx.strokeRect(xP25, cy - boxHalf, boxW, boxHalf * 2);

      ctx.strokeStyle = palette.ink;
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      ctx.moveTo(xMed, cy - boxHalf);
      ctx.lineTo(xMed, cy + boxHalf);
      ctx.stroke();
    });
  }

  function render() {
    var d = state.data;
    if (!d) return;
    root.textContent = '';

    if (!d.matching_sensors) {
      var warn = document.createElement('p');
      warn.className = 'note timeline-status warn';
      warn.textContent = d.unavailable_reason || 'Canonical sensor configurations differ across the selected experiments.';
      root.appendChild(warn);
      return;
    }

    if (!d.locations.length) {
      var none = document.createElement('p');
      none.className = 'muted';
      none.textContent = 'None of the selected experiments contain closed manually labeled locations.';
      root.appendChild(none);
      return;
    }

    if (!state.selectedLocation || !d.locations.some(function (l) { return l.label === state.selectedLocation; })) {
      var multi = d.locations.find(function (l) { return !l.is_single_recording; });
      state.selectedLocation = multi ? multi.label : d.locations[0].label;
    }
    if (!state.selectedEntity || !d.canonical_sensors.some(function (s) { return s.entity === state.selectedEntity; })) {
      state.selectedEntity = d.canonical_sensors[0].entity;
    }

    // Controls: Location + Canonical Sensor + Matrix Statistic
    var toolbar = document.createElement('div');
    toolbar.className = 'an-toolbar';

    var locLbl = document.createElement('label');
    locLbl.textContent = 'Location: ';
    var locSel = document.createElement('select');
    locSel.className = 'inline-select';
    locSel.setAttribute('aria-label', 'Select location for comparison');
    d.locations.forEach(function (loc) {
      var o = document.createElement('option');
      o.value = loc.label;
      o.textContent = loc.label + ' (' + loc.recordings_present + '/' + loc.total_recordings + ' recordings)';
      if (loc.label === state.selectedLocation) o.selected = true;
      locSel.appendChild(o);
    });
    locSel.addEventListener('change', function () {
      state.selectedLocation = locSel.value;
      render();
    });
    locLbl.appendChild(locSel);
    toolbar.appendChild(locLbl);

    var senLbl = document.createElement('label');
    senLbl.textContent = 'Canonical sensor: ';
    var senSel = document.createElement('select');
    senSel.className = 'inline-select';
    senSel.setAttribute('aria-label', 'Select canonical sensor');
    d.canonical_sensors.forEach(function (cs) {
      var o = document.createElement('option');
      o.value = cs.entity;
      o.textContent = cs.display_name !== cs.entity ? (cs.display_name + ' (' + cs.entity + ')') : cs.entity;
      if (cs.entity === state.selectedEntity) o.selected = true;
      senSel.appendChild(o);
    });
    senSel.addEventListener('change', function () {
      state.selectedEntity = senSel.value;
      render();
    });
    senLbl.appendChild(senSel);
    toolbar.appendChild(senLbl);

    var statLbl = document.createElement('label');
    statLbl.textContent = 'Matrix metric: ';
    var statSel = document.createElement('select');
    statSel.className = 'inline-select';
    statSel.setAttribute('aria-label', 'Select matrix statistic');
    [
      ['mean', 'Mean'],
      ['median', 'Median'],
      ['std', 'Sample SD'],
      ['p90', '90th percentile']
    ].forEach(function (opt) {
      var o = document.createElement('option');
      o.value = opt[0];
      o.textContent = opt[1];
      if (opt[0] === state.matrixStat) o.selected = true;
      statSel.appendChild(o);
    });
    statSel.addEventListener('change', function () {
      state.matrixStat = statSel.value;
      render();
    });
    statLbl.appendChild(statSel);
    toolbar.appendChild(statLbl);
    root.appendChild(toolbar);

    var locObj = d.locations.find(function (l) { return l.label === state.selectedLocation; });

    // Comparative distribution box plot
    var plotHeading = document.createElement('h3');
    plotHeading.textContent = 'Comparative distribution: ' + locObj.label + ' — ' + state.selectedEntity;
    root.appendChild(plotHeading);

    var plotNote = document.createElement('p');
    plotNote.className = 'muted';
    plotNote.textContent = 'Each row shows one recording separately (raw measurement events are never pooled). Boxes show 25th–75th percentiles with median; whiskers extend to observed min and max.';
    root.appendChild(plotNote);

    var wrap = document.createElement('div');
    wrap.className = 'tl-wrap';
    var canvas = document.createElement('canvas');
    canvas.setAttribute('aria-label', 'Cross-experiment distribution comparison box plot');
    wrap.appendChild(canvas);
    root.appendChild(wrap);
    drawCompareBoxPlot(canvas, locObj, state.selectedEntity);

    // Per-recording numeric comparison table for selected (location, sensor)
    var detailScroll = document.createElement('div');
    detailScroll.className = 'scroll';
    var detailTable = document.createElement('table');
    var dHead = document.createElement('thead');
    var dhRow = document.createElement('tr');
    ['Experiment', 'Visits', 'Duration', 'n', 'Min', 'P25', 'Median', 'P75', 'P90', 'Max', 'Mean', 'SD', 'IQR'].forEach(function (col, idx) {
      var th = document.createElement('th');
      if (idx > 0) th.className = 'num';
      th.textContent = col;
      dhRow.appendChild(th);
    });
    dHead.appendChild(dhRow);
    detailTable.appendChild(dHead);

    var dBody = document.createElement('tbody');
    locObj.per_recording.forEach(function (rec) {
      var tr = document.createElement('tr');
      var tdName = document.createElement('td');
      tdName.textContent = rec.session_name;
      tr.appendChild(tdName);

      var st = rec.present ? rec.sensors[state.selectedEntity] : null;
      var cells = [
        rec.present ? String(rec.visit_count) : '0',
        rec.present ? rec.duration_s.toFixed(1) + 's' : '—',
        st ? st.count.toLocaleString() : '0',
        st ? fmtVal(st.min) : '—',
        st ? fmtVal(st.p25) : '—',
        st ? fmtVal(st.median) : '—',
        st ? fmtVal(st.p75) : '—',
        st ? fmtVal(st.p90) : '—',
        st ? fmtVal(st.max) : '—',
        st ? fmtVal(st.mean) : '—',
        st ? fmtVal(st.std) : '—',
        st ? fmtVal(st.iqr) : '—'
      ];
      cells.forEach(function (txt) {
        var td = document.createElement('td');
        td.className = 'num';
        td.textContent = txt;
        tr.appendChild(td);
      });
      dBody.appendChild(tr);
    });
    detailTable.appendChild(dBody);
    detailScroll.appendChild(detailTable);
    root.appendChild(detailScroll);

    // Unweighted recording-level variability summary
    var acr = locObj.across_recording[state.selectedEntity];
    var acrBox = document.createElement('p');
    acrBox.className = 'note';
    if (!acr || acr.contributing_recordings < 2) {
      acrBox.textContent = 'Across-recording variability: insufficient recordings (' + (acr ? acr.contributing_recordings : 0) + ' recording(s) with measurements for this location and sensor).';
    } else {
      acrBox.textContent = 'Unweighted recording-level variability (' + acr.contributing_recordings + ' recordings, equal weight per recording): ' +
        'mean of recording means = ' + fmtVal(acr.mean_of_means) +
        ' (range ' + fmtVal(acr.mean_min) + '–' + fmtVal(acr.mean_max) + ', SD of means = ' + fmtVal(acr.mean_sd) + '); ' +
        'median of recording medians = ' + fmtVal(acr.median_of_medians) +
        ' (range ' + fmtVal(acr.median_min) + '–' + fmtVal(acr.median_max) + ').';
    }
    root.appendChild(acrBox);

    // All-locations coverage & metric matrix across selected recordings
    var mHead = document.createElement('h3');
    mHead.textContent = 'All locations for ' + state.selectedEntity + ' (' + state.matrixStat + ')';
    root.appendChild(mHead);

    var mScroll = document.createElement('div');
    mScroll.className = 'scroll';
    var mTable = document.createElement('table');
    var mThead = document.createElement('thead');
    var mhRow = document.createElement('tr');
    var thL = document.createElement('th');
    thL.textContent = 'Location';
    mhRow.appendChild(thL);
    var thP = document.createElement('th');
    thP.className = 'num';
    thP.textContent = 'Recordings';
    mhRow.appendChild(thP);
    d.summaries.forEach(function (s) {
      var th = document.createElement('th');
      th.className = 'num';
      th.textContent = s.name;
      mhRow.appendChild(th);
    });
    var thVar = document.createElement('th');
    thVar.className = 'num';
    thVar.textContent = 'Mean range (rec)';
    mhRow.appendChild(thVar);
    mThead.appendChild(mhRow);
    mTable.appendChild(mThead);

    var mTbody = document.createElement('tbody');
    d.locations.forEach(function (loc) {
      var tr = document.createElement('tr');
      var tdLoc = document.createElement('td');
      tdLoc.textContent = loc.label;
      if (loc.is_single_recording) {
        var tag = document.createElement('span');
        tag.className = 'badge warn';
        tag.style.marginLeft = '6px';
        tag.textContent = 'Single recording';
        tdLoc.appendChild(tag);
      }
      tr.appendChild(tdLoc);

      var tdRec = document.createElement('td');
      tdRec.className = 'num';
      tdRec.textContent = loc.recordings_present + ' / ' + loc.total_recordings;
      tr.appendChild(tdRec);

      loc.per_recording.forEach(function (rec) {
        var td = document.createElement('td');
        td.className = 'num';
        if (!rec.present) {
          td.classList.add('muted');
          td.textContent = 'Absent';
        } else {
          var st = rec.sensors[state.selectedEntity];
          if (!st || st.count === 0) {
            td.classList.add('muted');
            td.textContent = 'No data (n=0)';
          } else {
            var val = st[state.matrixStat];
            td.textContent = fmtVal(val) + ' (n=' + st.count + ', v=' + rec.visit_count + ')';
          }
        }
        tr.appendChild(td);
      });

      var acrCell = document.createElement('td');
      acrCell.className = 'num';
      var aRow = loc.across_recording[state.selectedEntity];
      acrCell.textContent = (aRow && aRow.contributing_recordings >= 2)
        ? (fmtVal(aRow.mean_min) + '–' + fmtVal(aRow.mean_max))
        : '—';
      tr.appendChild(acrCell);
      mTbody.appendChild(tr);
    });
    mTable.appendChild(mTbody);
    mScroll.appendChild(mTable);
    root.appendChild(mScroll);
  }

  if (darkQuery && darkQuery.addEventListener) {
    darkQuery.addEventListener('change', render);
  }
  window.addEventListener('resize', function () {
    if (state.data) render();
  });

  fetch('/compare/data?ids=' + encodeURIComponent(idsAttr))
    .then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(function (payload) {
      state.data = payload;
      render();
    })
    .catch(function (err) {
      root.textContent = '';
      var p = document.createElement('p');
      p.className = 'muted';
      p.textContent = 'Unable to load comparison data: ' + (err && err.message ? err.message : 'unknown error');
      root.appendChild(p);
    });
})();
