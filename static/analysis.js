(function () {
  'use strict';

  var panel = document.getElementById('timeline-panel');
  if (!panel) return;
  var sessionId = panel.dataset.sessionId;

  var profilesRoot = document.getElementById('profiles-root');
  var distRoot = document.getElementById('distribution-root');
  var corrRoot = document.getElementById('correlation-root');
  if (!profilesRoot && !distRoot && !corrRoot) return;

  var darkQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

  function isDark() {
    return darkQuery ? darkQuery.matches : false;
  }

  function getPalette() {
    if (window.CSISensorPalette) {
      return window.CSISensorPalette.getThemePalette();
    }
    var dark = isDark();
    return {
      dark: dark,
      bg: dark ? '#141c25' : '#fbfcfd',
      grid: dark ? 'rgba(161, 174, 190, 0.16)' : 'rgba(23, 32, 44, 0.10)',
      axis: dark ? '#6b7d91' : '#8b99ab',
      ink: dark ? '#e7edf4' : '#17202c',
      muted: dark ? '#a1aebe' : '#5a6678',
      sensors: dark ? ['#56B4E9', '#E69F00', '#D494FF'] : ['#0072B2', '#D55E00', '#7A3E9D'],
      boxFillAlpha: dark ? '0.28' : '0.22'
    };
  }

  function getSensorStyle(idx, palette) {
    if (window.CSISensorPalette) {
      return window.CSISensorPalette.getSensorStyle(idx, palette.dark);
    }
    return {
      color: palette.sensors[idx % palette.sensors.length],
      dash: [],
      patternName: 'solid'
    };
  }

  function applySwatch(el, style) {
    if (window.CSISensorPalette) {
      window.CSISensorPalette.applySwatchStyle(el, style);
    } else if (el && style) {
      el.style.backgroundColor = style.color;
    }
  }

  function hexToRgba(hex, alpha) {
    var r = parseInt(hex.slice(1, 3), 16);
    var g = parseInt(hex.slice(3, 5), 16);
    var b = parseInt(hex.slice(5, 7), 16);
    return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
  }

  function fmtVal(val, digits) {
    if (val === null || val === undefined || !isFinite(val)) return '—';
    return val.toFixed(digits == null ? 3 : digits);
  }

  function fmtUtc(ts) {
    if (ts === null || ts === undefined) return '—';
    var d = new Date(ts * 1000);
    var pad = function (n) { return n < 10 ? '0' + n : String(n); };
    return d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) +
      ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()) + ':' + pad(d.getUTCSeconds()) + ' UTC';
  }

  function makeSensorHeader(sensor, idx, palette) {
    var th = document.createElement('th');
    th.className = 'num';
    var wrap = document.createElement('span');
    wrap.className = 'sensor-hdr';
    var dot = document.createElement('span');
    dot.className = 'sensor-dot';
    applySwatch(dot, getSensorStyle(idx, palette));
    var txt = document.createElement('span');
    txt.textContent = sensor.display_name;
    wrap.appendChild(dot);
    wrap.appendChild(txt);
    th.appendChild(wrap);
    return th;
  }

  var STD_MAX = Math.SQRT1_2; // Sample SD (n-1) max for [0, 1]-bounded values (at [0, 1], s = 1/sqrt(2) ~= 0.707107)

  function heatColor(statKey, val) {
    var dark = isDark();
    if (statKey === 'std') {
      var t = Math.max(0, Math.min(1, val / STD_MAX));
      if (dark) {
        return {
          bg: 'rgba(245, 158, 11, ' + (0.12 + 0.58 * t).toFixed(3) + ')',
          fg: t > 0.55 ? '#10151c' : '#e7edf4'
        };
      }
      return {
        bg: 'rgba(217, 119, 6, ' + (0.08 + 0.56 * t).toFixed(3) + ')',
        fg: t > 0.7 ? '#ffffff' : '#17202c'
      };
    }
    var u = Math.max(0, Math.min(1, val));
    if (dark) {
      return {
        bg: 'rgba(97, 212, 197, ' + (0.10 + 0.62 * u).toFixed(3) + ')',
        fg: u > 0.62 ? '#10151c' : '#e7edf4'
      };
    }
    return {
      bg: 'rgba(8, 127, 131, ' + (0.08 + 0.66 * u).toFixed(3) + ')',
      fg: u > 0.65 ? '#ffffff' : '#17202c'
    };
  }

  var state = {
    analysis: null,
    profileStat: 'mean',
    distScope: '__overall__',
    corrScope: '__overall__'
  };

  function renderProfiles() {
    if (!profilesRoot || !state.analysis) return;
    var a = state.analysis;
    profilesRoot.textContent = '';

    if (!a.locations.length) {
      var empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'No closed manually labeled location intervals in this experiment.';
      profilesRoot.appendChild(empty);
      return;
    }

    var palette = getPalette();
    var toolbar = document.createElement('div');
    toolbar.className = 'an-toolbar';

    var selLabel = document.createElement('label');
    selLabel.textContent = 'Statistic: ';
    var sel = document.createElement('select');
    sel.className = 'inline-select';
    sel.setAttribute('aria-label', 'Profile statistic');
    [
      ['mean', 'Mean (0.000–1.000)'],
      ['median', 'Median (0.000–1.000)'],
      ['std', 'Sample SD (0.000–0.707)'],
      ['p90', '90th percentile (0.000–1.000)']
    ].forEach(function (opt) {
      var o = document.createElement('option');
      o.value = opt[0];
      o.textContent = opt[1];
      if (opt[0] === state.profileStat) o.selected = true;
      sel.appendChild(o);
    });
    sel.addEventListener('change', function () {
      state.profileStat = sel.value;
      renderProfiles();
    });
    selLabel.appendChild(sel);
    toolbar.appendChild(selLabel);

    var scale = document.createElement('div');
    scale.className = 'an-scale';
    var lowLbl = document.createElement('span');
    lowLbl.textContent = '0.000';
    var bar = document.createElement('span');
    bar.className = 'an-scale-bar';
    var c0 = heatColor(state.profileStat, 0).bg;
    var c1 = heatColor(state.profileStat, state.profileStat === 'std' ? STD_MAX : 1.0).bg;
    bar.style.background = 'linear-gradient(90deg, ' + c0 + ', ' + c1 + ')';
    var highLbl = document.createElement('span');
    highLbl.textContent = state.profileStat === 'std' ? '0.707 (1/√2)' : '1.000';
    scale.appendChild(lowLbl);
    scale.appendChild(bar);
    scale.appendChild(highLbl);
    toolbar.appendChild(scale);
    profilesRoot.appendChild(toolbar);

    var scroll = document.createElement('div');
    scroll.className = 'scroll';
    var table = document.createElement('table');
    var thead = document.createElement('thead');
    var hrow = document.createElement('tr');
    ['Location', 'Visits', 'Duration'].forEach(function (txt, idx) {
      var th = document.createElement('th');
      if (idx > 0) th.className = 'num';
      th.textContent = txt;
      hrow.appendChild(th);
    });
    a.sensors.forEach(function (s, idx) {
      hrow.appendChild(makeSensorHeader(s, idx, palette));
    });
    thead.appendChild(hrow);
    table.appendChild(thead);

    var tbody = document.createElement('tbody');
    a.locations.forEach(function (loc) {
      var tr = document.createElement('tr');
      var tdLoc = document.createElement('td');
      tdLoc.textContent = loc.label;
      tr.appendChild(tdLoc);

      var tdVisits = document.createElement('td');
      tdVisits.className = 'num';
      tdVisits.textContent = String(loc.visit_count);
      tr.appendChild(tdVisits);

      var tdDur = document.createElement('td');
      tdDur.className = 'num';
      tdDur.textContent = loc.total_duration_s.toFixed(1) + 's';
      tr.appendChild(tdDur);

      a.sensors.forEach(function (s) {
        var st = loc.sensors[s.entity];
        var td = document.createElement('td');
        td.className = 'hm-cell';
        var val = st[state.profileStat];
        if (st.count === 0 || val === null || val === undefined) {
          td.classList.add('hm-missing');
          var miss = document.createElement('span');
          miss.className = 'hm-val';
          miss.textContent = st.count === 0 ? 'No data' : 'n/a';
          var sub = document.createElement('span');
          sub.className = 'hm-sub';
          sub.textContent = 'n = ' + st.count;
          td.appendChild(miss);
          td.appendChild(sub);
        } else {
          var clr = heatColor(state.profileStat, val);
          td.style.backgroundColor = clr.bg;
          td.style.color = clr.fg;
          var valSpan = document.createElement('span');
          valSpan.className = 'hm-val';
          valSpan.textContent = val.toFixed(3);
          var subSpan = document.createElement('span');
          subSpan.className = 'hm-sub';
          subSpan.textContent = 'n = ' + st.count.toLocaleString();
          td.appendChild(valSpan);
          td.appendChild(subSpan);
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    profilesRoot.appendChild(scroll);
  }

  function getStatsForScope(scope) {
    var a = state.analysis;
    if (scope === '__overall__') {
      return {
        title: 'Entire experiment (all recorded measurements)',
        sensors: a.sensors.map(function (s) { return s.overall; })
      };
    }
    var loc = a.locations.find(function (l) { return l.label === scope; });
    if (!loc) return null;
    return {
      title: 'Location: ' + loc.label + ' (' + loc.visit_count + ' closed visit(s), ' + loc.total_duration_s.toFixed(1) + 's)',
      sensors: a.sensors.map(function (s) { return loc.sensors[s.entity]; })
    };
  }

  function drawBoxPlot(canvas, scopeData) {
    var palette = getPalette();
    var rect = canvas.parentElement.getBoundingClientRect();
    var width = Math.max(280, Math.floor(rect.width));
    var sensors = state.analysis.sensors;
    var height = Math.max(160, 56 + sensors.length * 40);
    var dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';

    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = palette.bg;
    ctx.fillRect(0, 0, width, height);

    var left = width < 520 ? 110 : 150;
    var right = 20;
    var top = 18;
    var bottom = 32;
    var plotW = Math.max(80, width - left - right);
    var plotH = Math.max(80, height - top - bottom);

    var xOf = function (v) { return left + v * plotW; };

    // Gridlines at 0..1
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

    var rowH = plotH / Math.max(1, sensors.length);

    sensors.forEach(function (s, idx) {
      var st = scopeData.sensors[idx];
      var cy = top + rowH * (idx + 0.5);
      var style = getSensorStyle(idx, palette);
      var color = style.color;

      ctx.fillStyle = palette.ink;
      ctx.font = '600 12px system-ui, sans-serif';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      var labelTxt = s.display_name + ' (n=' + st.count + ')';
      ctx.fillText(labelTxt, left - 10, cy, left - 14);

      if (!st || st.count === 0) {
        ctx.fillStyle = palette.muted;
        ctx.font = 'italic 12px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('No measurements in selected scope', left + plotW / 2, cy);
        return;
      }

      var xMin = xOf(st.min);
      var xP25 = xOf(st.p25);
      var xMed = xOf(st.median);
      var xP75 = xOf(st.p75);
      var xMax = xOf(st.max);
      var boxHalf = Math.min(16, rowH * 0.28);

      // Whiskers: min to max
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.75;
      ctx.setLineDash(style.dash);
      ctx.beginPath();
      ctx.moveTo(xMin, cy);
      ctx.lineTo(xMax, cy);
      ctx.moveTo(xMin, cy - boxHalf * 0.55);
      ctx.lineTo(xMin, cy + boxHalf * 0.55);
      ctx.moveTo(xMax, cy - boxHalf * 0.55);
      ctx.lineTo(xMax, cy + boxHalf * 0.55);
      ctx.stroke();

      // IQR Box
      var boxW = Math.max(2, xP75 - xP25);
      ctx.fillStyle = hexToRgba(color, palette.boxFillAlpha);
      ctx.fillRect(xP25, cy - boxHalf, boxW, boxHalf * 2);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.75;
      ctx.strokeRect(xP25, cy - boxHalf, boxW, boxHalf * 2);
      ctx.restore();

      // Median line
      ctx.strokeStyle = palette.ink;
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      ctx.moveTo(xMed, cy - boxHalf);
      ctx.lineTo(xMed, cy + boxHalf);
      ctx.stroke();
    });
  }

  function renderDistribution() {
    if (!distRoot || !state.analysis) return;
    var a = state.analysis;
    distRoot.textContent = '';

    var palette = getPalette();
    var toolbar = document.createElement('div');
    toolbar.className = 'an-toolbar';
    var selLabel = document.createElement('label');
    selLabel.textContent = 'Scope: ';
    var sel = document.createElement('select');
    sel.className = 'inline-select';
    sel.setAttribute('aria-label', 'Distribution location scope');

    var optAll = document.createElement('option');
    optAll.value = '__overall__';
    optAll.textContent = 'Entire experiment';
    if (state.distScope === '__overall__') optAll.selected = true;
    sel.appendChild(optAll);

    a.locations.forEach(function (loc) {
      var o = document.createElement('option');
      o.value = loc.label;
      o.textContent = loc.label + ' (' + loc.visit_count + ' visit' + (loc.visit_count === 1 ? '' : 's') + ')';
      if (state.distScope === loc.label) o.selected = true;
      sel.appendChild(o);
    });
    sel.addEventListener('change', function () {
      state.distScope = sel.value;
      renderDistribution();
    });
    selLabel.appendChild(sel);
    toolbar.appendChild(selLabel);

    var scopeData = getStatsForScope(state.distScope) || getStatsForScope('__overall__');
    var info = document.createElement('span');
    info.className = 'muted';
    info.textContent = scopeData.title;
    toolbar.appendChild(info);
    distRoot.appendChild(toolbar);

    var wrap = document.createElement('div');
    wrap.className = 'tl-wrap';
    var canvas = document.createElement('canvas');
    canvas.setAttribute('aria-label', 'Sensor box plot distribution comparison');
    wrap.appendChild(canvas);
    distRoot.appendChild(wrap);
    drawBoxPlot(canvas, scopeData);

    // Numeric summary table
    var scroll = document.createElement('div');
    scroll.className = 'scroll';
    var table = document.createElement('table');
    var thead = document.createElement('thead');
    var hrow = document.createElement('tr');
    ['Sensor', 'n', 'Min', 'P10', 'P25', 'Median', 'P75', 'P90', 'Max', 'Mean', 'SD', 'IQR', 'First → Last'].forEach(function (col, i) {
      var th = document.createElement('th');
      if (i > 0 && i < 12) th.className = 'num';
      th.textContent = col;
      hrow.appendChild(th);
    });
    thead.appendChild(hrow);
    table.appendChild(thead);

    var tbody = document.createElement('tbody');
    a.sensors.forEach(function (s, idx) {
      var st = scopeData.sensors[idx];
      var tr = document.createElement('tr');

      var tdName = document.createElement('td');
      var hdr = document.createElement('span');
      hdr.className = 'sensor-hdr';
      var dot = document.createElement('span');
      dot.className = 'sensor-dot';
      applySwatch(dot, getSensorStyle(idx, palette));
      var nameTxt = document.createElement('strong');
      nameTxt.textContent = s.display_name;
      hdr.appendChild(dot);
      hdr.appendChild(nameTxt);
      tdName.appendChild(hdr);
      tr.appendChild(tdName);

      var nums = [
        st.count.toLocaleString(),
        fmtVal(st.min),
        fmtVal(st.p10),
        fmtVal(st.p25),
        fmtVal(st.median),
        fmtVal(st.p75),
        fmtVal(st.p90),
        fmtVal(st.max),
        fmtVal(st.mean),
        fmtVal(st.std),
        fmtVal(st.iqr)
      ];
      nums.forEach(function (v) {
        var td = document.createElement('td');
        td.className = 'num';
        td.textContent = v;
        tr.appendChild(td);
      });

      var tdSpan = document.createElement('td');
      tdSpan.textContent = st.first_ts !== null ? (fmtUtc(st.first_ts) + ' → ' + fmtUtc(st.last_ts)) : '—';
      tr.appendChild(tdSpan);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    distRoot.appendChild(scroll);
  }

  function renderCorrelation() {
    if (!corrRoot || !state.analysis) return;
    var a = state.analysis;
    corrRoot.textContent = '';

    if (a.sensors.length < 2) {
      var unavailMsg = document.createElement('p');
      unavailMsg.className = 'note';
      unavailMsg.textContent = (a.correlations && a.correlations.overall && a.correlations.overall.unavailable_reason)
        ? a.correlations.overall.unavailable_reason
        : 'Cross-sensor correlation requires at least 2 movement-score sensors and is unavailable for single-sensor recordings.';
      corrRoot.appendChild(unavailMsg);
      return;
    }

    var palette = getPalette();
    var toolbar = document.createElement('div');
    toolbar.className = 'an-toolbar';
    var selLabel = document.createElement('label');
    selLabel.textContent = 'Scope: ';
    var sel = document.createElement('select');
    sel.className = 'inline-select';
    sel.setAttribute('aria-label', 'Correlation scope');

    var optAll = document.createElement('option');
    optAll.value = '__overall__';
    optAll.textContent = 'Entire experiment';
    if (state.corrScope === '__overall__') optAll.selected = true;
    sel.appendChild(optAll);

    a.locations.forEach(function (loc) {
      var o = document.createElement('option');
      o.value = loc.label;
      o.textContent = loc.label;
      if (state.corrScope === loc.label) o.selected = true;
      sel.appendChild(o);
    });
    sel.addEventListener('change', function () {
      state.corrScope = sel.value;
      renderCorrelation();
    });
    selLabel.appendChild(sel);
    toolbar.appendChild(selLabel);
    corrRoot.appendChild(toolbar);

    var corr = state.corrScope === '__overall__'
      ? a.correlations.overall
      : (a.correlations.by_location[state.corrScope] || a.correlations.overall);

    var scroll = document.createElement('div');
    scroll.className = 'scroll';
    var table = document.createElement('table');
    var thead = document.createElement('thead');
    var hrow = document.createElement('tr');
    var corner = document.createElement('th');
    corner.textContent = 'Sensor (1s aligned bins)';
    hrow.appendChild(corner);
    a.sensors.forEach(function (s, idx) {
      var th = makeSensorHeader(s, idx, palette);
      th.className = 'corr-cell';
      hrow.appendChild(th);
    });
    thead.appendChild(hrow);
    table.appendChild(thead);

    var tbody = document.createElement('tbody');
    a.sensors.forEach(function (si, i) {
      var tr = document.createElement('tr');
      var th = document.createElement('th');
      var hdr = document.createElement('span');
      hdr.className = 'sensor-hdr';
      var dot = document.createElement('span');
      dot.className = 'sensor-dot';
      applySwatch(dot, getSensorStyle(i, palette));
      var lbl = document.createElement('span');
      lbl.textContent = si.display_name;
      hdr.appendChild(dot);
      hdr.appendChild(lbl);
      th.appendChild(hdr);
      tr.appendChild(th);

      corr.matrix[i].forEach(function (cell) {
        var td = document.createElement('td');
        td.className = 'corr-cell';
        if (cell.status === 'ok' && cell.r !== null) {
          var v = document.createElement('strong');
          v.textContent = (cell.r >= 0 ? '+' : '') + cell.r.toFixed(3);
          var sub = document.createElement('div');
          sub.className = 'hm-sub';
          sub.textContent = cell.pairs.toLocaleString() + ' paired bins';
          td.appendChild(v);
          td.appendChild(sub);
        } else {
          td.classList.add('hm-missing');
          var unav = document.createElement('span');
          unav.className = 'corr-unavail';
          var reason = cell.reason === 'constant_values'
            ? 'Unavailable (constant)'
            : 'Unavailable (' + cell.pairs + ' < ' + corr.min_paired_bins + ' bins)';
          unav.textContent = reason;
          td.appendChild(unav);
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    corrRoot.appendChild(scroll);
  }

  function renderAll() {
    renderProfiles();
    renderDistribution();
    renderCorrelation();
  }

  if (darkQuery && darkQuery.addEventListener) {
    darkQuery.addEventListener('change', renderAll);
  }
  window.addEventListener('resize', function () {
    if (state.analysis) renderDistribution();
  });

  document.addEventListener('csi:tabchange', function (e) {
    if (e && e.detail && e.detail.tab === 'analysis' && state.analysis) {
      renderDistribution();
    }
  });

  fetch('/sessions/' + encodeURIComponent(sessionId) + '/analysis')
    .then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(function (payload) {
      state.analysis = payload;
      renderAll();
    })
    .catch(function (err) {
      var msg = 'Unable to load analysis data: ' + (err && err.message ? err.message : 'unknown error');
      [profilesRoot, distRoot, corrRoot].forEach(function (el) {
        if (el) {
          el.textContent = '';
          var p = document.createElement('p');
          p.className = 'muted';
          p.textContent = msg;
          el.appendChild(p);
        }
      });
    });
})();
