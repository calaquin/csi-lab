(function () {
  'use strict';

  var panel = document.getElementById('timeline-panel');
  if (!panel) return;

  var sessionId = panel.dataset.sessionId;
  var canvas = document.getElementById('timeline-canvas');
  var wrap = document.getElementById('timeline-wrap');
  var tooltip = document.getElementById('timeline-tooltip');
  var legendEl = document.getElementById('timeline-legend');
  var statusEl = document.getElementById('timeline-status');
  var rangeEl = document.getElementById('timeline-range');
  var zoomInBtn = document.getElementById('tl-zoom-in');
  var zoomOutBtn = document.getElementById('tl-zoom-out');
  var panLeftBtn = document.getElementById('tl-pan-left');
  var panRightBtn = document.getElementById('tl-pan-right');
  var resetBtn = document.getElementById('tl-reset');
  var showAllBtn = document.getElementById('tl-show-all');
  var hideAllBtn = document.getElementById('tl-hide-all');

  if (!canvas || !canvas.getContext) {
    if (statusEl) statusEl.textContent = 'Canvas is not supported in this browser.';
    return;
  }

  var ctx = canvas.getContext('2d');
  var darkQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

  function getPalette() {
    if (window.CSISensorPalette) {
      return window.CSISensorPalette.getThemePalette();
    }
    var dark = darkQuery ? darkQuery.matches : false;
    return {
      dark: dark,
      bg: dark ? '#141c25' : '#fbfcfd',
      grid: dark ? 'rgba(161, 174, 190, 0.16)' : 'rgba(23, 32, 44, 0.10)',
      axis: dark ? '#6b7d91' : '#8b99ab',
      ink: dark ? '#e7edf4' : '#17202c',
      muted: dark ? '#a1aebe' : '#5a6678',
      crosshair: dark ? 'rgba(231, 237, 244, 0.45)' : 'rgba(23, 32, 44, 0.35)',
      activeFill: dark ? 'rgba(97, 212, 197, 0.13)' : 'rgba(8, 127, 131, 0.10)',
      activeBorder: dark ? 'rgba(97, 212, 197, 0.55)' : 'rgba(8, 127, 131, 0.48)',
      activeText: dark ? '#8be6d9' : '#065f62',
      inactiveFill: dark ? 'rgba(161, 174, 190, 0.06)' : 'rgba(100, 113, 132, 0.06)',
      inactiveText: dark ? '#8d9cad' : '#647184',
      openFill: dark ? 'rgba(245, 158, 11, 0.12)' : 'rgba(217, 119, 6, 0.10)',
      openBorder: dark ? 'rgba(245, 158, 11, 0.65)' : 'rgba(217, 119, 6, 0.60)',
      openText: dark ? '#fbbf24' : '#9a4d04',
      sensors: dark ? ['#56B4E9', '#E69F00', '#D494FF'] : ['#0072B2', '#D55E00', '#7A3E9D']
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

  var state = {
    overview: null,
    data: null,
    domainStart: 0,
    domainEnd: 1,
    viewStart: 0,
    viewEnd: 1,
    minSpan: 0.05,
    visible: [],
    hoverX: null,
    hoverY: null,
    drag: null,
    pinch: null,
    fetchTimer: null,
    abortCtrl: null,
    lastFetchedKey: null,
    gapThresholds: []
  };

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function pad3(n) {
    if (n < 10) return '00' + n;
    if (n < 100) return '0' + n;
    return String(n);
  }

  function formatUtc(ts, includeDate, includeMillis) {
    var d = new Date(ts * 1000);
    var datePart = d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate());
    var timePart = pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes()) + ':' + pad2(d.getUTCSeconds());
    if (includeMillis) {
      timePart += '.' + pad3(d.getUTCMilliseconds());
    }
    return includeDate ? (datePart + ' ' + timePart + ' UTC') : (timePart + ' UTC');
  }

  function formatTick(ts, spanSec) {
    var d = new Date(ts * 1000);
    if (spanSec >= 86400) {
      return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate()) + ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
    }
    var base = pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes()) + ':' + pad2(d.getUTCSeconds());
    if (spanSec < 10) {
      return base + '.' + pad3(d.getUTCMilliseconds());
    }
    return base;
  }

  function computeGapThreshold(seriesItem, windowStart, windowEnd) {
    var pts = seriesItem.points;
    if (!pts || pts.length < 2) return Infinity;
    var deltas = [];
    for (var i = 1; i < pts.length; i++) {
      var dt = pts[i][0] - pts[i - 1][0];
      if (dt > 0) deltas.push(dt);
    }
    if (!deltas.length) return Infinity;
    deltas.sort(function (a, b) { return a - b; });
    var medianDt = deltas[Math.floor(deltas.length / 2)];
    var bucketPad = 0;
    if (seriesItem.downsampled && seriesItem.displayed_samples > 1) {
      bucketPad = (3 * Math.max(0, windowEnd - windowStart)) / Math.max(1, seriesItem.displayed_samples / 4);
    }
    return Math.max(10, 5 * medianDt, bucketPad);
  }

  function updateGapThresholds() {
    if (!state.data || !state.data.series) return;
    var wStart = state.data.window_start != null ? state.data.window_start : state.domainStart;
    var wEnd = state.data.window_end != null ? state.data.window_end : state.domainEnd;
    state.gapThresholds = state.data.series.map(function (s) {
      return computeGapThreshold(s, wStart, wEnd);
    });
  }

  function getPlotBox(width, height) {
    var left = width < 520 ? 44 : 56;
    var right = 16;
    var top = 26;
    var bottom = 36;
    return {
      x: left,
      y: top,
      w: Math.max(40, width - left - right),
      h: Math.max(80, height - top - bottom)
    };
  }

  function tsToX(ts, box) {
    return box.x + ((ts - state.viewStart) / (state.viewEnd - state.viewStart)) * box.w;
  }

  function xToTs(x, box) {
    return state.viewStart + ((x - box.x) / box.w) * (state.viewEnd - state.viewStart);
  }

  function scoreToY(score, box) {
    return box.y + (1 - score) * box.h;
  }

  function binarySearchNearest(pts, targetTs) {
    if (!pts || !pts.length) return -1;
    var lo = 0;
    var hi = pts.length - 1;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (pts[mid][0] < targetTs) lo = mid + 1;
      else hi = mid;
    }
    if (lo > 0 && Math.abs(pts[lo - 1][0] - targetTs) <= Math.abs(pts[lo][0] - targetTs)) {
      return lo - 1;
    }
    return lo;
  }

  function lowerBound(pts, targetTs) {
    var lo = 0;
    var hi = pts.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (pts[mid][0] < targetTs) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  function findSegmentAt(segments, ts) {
    if (!segments || !segments.length) return null;
    for (var i = 0; i < segments.length; i++) {
      var seg = segments[i];
      if (seg.closed) {
        if (ts >= seg.start && ts < seg.end) return seg;
      } else if (ts >= seg.start) {
        return seg;
      }
    }
    return null;
  }

  function updateStatusAndRange() {
    if (!state.data) return;
    var d = state.data;
    if (rangeEl) {
      var multiDay = (state.viewEnd - state.viewStart) >= 86400 ||
        (new Date(state.viewStart * 1000).getUTCDate() !== new Date(state.viewEnd * 1000).getUTCDate());
      rangeEl.textContent = formatUtc(state.viewStart, multiDay, false) + ' — ' + formatUtc(state.viewEnd, multiDay, false);
    }

    if (resetBtn) {
      var isFull = Math.abs(state.viewStart - state.domainStart) < 1e-6 &&
        Math.abs(state.viewEnd - state.domainEnd) < 1e-6;
      resetBtn.disabled = isFull;
    }

    if (statusEl) {
      if (d.downsampled) {
        var budgetNote = d.adaptive_budget_applied
          ? '; adaptive limit ' + d.max_points_per_sensor.toLocaleString() + '/sensor across ' + d.sensor_count + ' sensors'
          : '';
        statusEl.className = 'note timeline-status warn';
        statusEl.textContent = 'Visualization downsampled: showing ' +
          d.displayed_samples.toLocaleString() + ' of ' + d.total_samples.toLocaleString() +
          ' stored measurements (min/max envelope preserving original timestamps and values' + budgetNote + '; original SQLite data intact; zoom in for full resolution).';
      } else {
        var inViewCount = 0;
        for (var i = 0; i < d.series.length; i++) {
          var pts = d.series[i].points;
          for (var j = 0; j < pts.length; j++) {
            if (pts[j][0] >= state.viewStart && pts[j][0] <= state.viewEnd) inViewCount++;
          }
        }
        statusEl.className = 'note timeline-status';
        statusEl.textContent = 'Full resolution: showing ' + inViewCount.toLocaleString() +
          ' recorded state-change measurements in view (' + d.total_samples.toLocaleString() + ' total stored).';
      }
    }
  }

  function sensorLabel(s) {
    return s.display_name || ('Node ' + s.node);
  }

  function renderLegend() {
    if (!legendEl || !state.overview) return;
    legendEl.textContent = '';
    var palette = getPalette();

    state.overview.series.forEach(function (s, idx) {
      var name = sensorLabel(s);
      var style = getSensorStyle(idx, palette);
      var label = document.createElement('label');
      label.className = 'tl-toggle' + (state.visible[idx] ? ' active' : '');

      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = state.visible[idx];
      cb.setAttribute('aria-label', 'Toggle ' + name + ' (' + s.entity + ')');
      cb.addEventListener('change', function () {
        state.visible[idx] = cb.checked;
        label.className = 'tl-toggle' + (cb.checked ? ' active' : '');
        draw();
      });

      var swatch = document.createElement('span');
      swatch.className = 'tl-swatch';
      applySwatch(swatch, style);

      var textWrap = document.createElement('span');
      textWrap.className = 'tl-toggle-text';

      var title = document.createElement('strong');
      var patSuffix = style.patternName !== 'solid' ? (' · ' + style.patternName) : '';
      title.textContent = name + ' (' + s.total_samples.toLocaleString() + patSuffix + ')';

      var entityCode = document.createElement('code');
      entityCode.textContent = s.entity;

      textWrap.appendChild(title);
      textWrap.appendChild(entityCode);
      label.appendChild(cb);
      label.appendChild(swatch);
      label.appendChild(textWrap);
      legendEl.appendChild(label);
    });

    var keys = [
      { cls: 'tl-key-active', text: 'Active manual label (closed)' },
      { cls: 'tl-key-open', text: 'Unfinished label (no end time)' },
      { cls: 'tl-key-inactive', text: 'Inactive / unlabeled' }
    ];
    var keyRow = document.createElement('div');
    keyRow.className = 'tl-keys';
    keys.forEach(function (k) {
      var item = document.createElement('span');
      item.className = 'tl-key';
      var box = document.createElement('span');
      box.className = 'tl-key-box ' + k.cls;
      var txt = document.createElement('span');
      txt.textContent = k.text;
      item.appendChild(box);
      item.appendChild(txt);
      keyRow.appendChild(item);
    });
    legendEl.appendChild(keyRow);
  }

  function updateTooltip(box, palette) {
    if (!tooltip || !state.data || state.hoverX == null || state.hoverY == null) {
      if (tooltip) tooltip.hidden = true;
      return;
    }
    if (state.hoverX < box.x || state.hoverX > box.x + box.w || state.hoverY < box.y || state.hoverY > box.y + box.h) {
      tooltip.hidden = true;
      return;
    }

    var hoverTs = xToTs(state.hoverX, box);
    var tolSec = (20 / box.w) * (state.viewEnd - state.viewStart);
    var seg = findSegmentAt(state.data.segments, hoverTs);

    tooltip.textContent = '';

    var head = document.createElement('div');
    head.className = 'tl-tip-head';
    head.textContent = 'Cursor: ' + formatUtc(hoverTs, true, (state.viewEnd - state.viewStart) < 30);
    tooltip.appendChild(head);

    var lbl = document.createElement('div');
    lbl.className = 'tl-tip-label';
    if (!seg) {
      lbl.textContent = 'Label: None (before first label record)';
    } else if (seg.active && seg.closed) {
      lbl.textContent = 'Label: ' + seg.label + ' (manual · closed interval)';
    } else if (seg.active && !seg.closed) {
      lbl.textContent = 'Label: ' + seg.label + ' (manual · unfinished, no end time)';
    } else {
      lbl.textContent = 'Label: ' + seg.label + ' (inactive)';
    }
    tooltip.appendChild(lbl);

    var snapped = [];
    state.data.series.forEach(function (s, idx) {
      if (!state.visible[idx]) return;
      var style = getSensorStyle(idx, palette);
      var row = document.createElement('div');
      row.className = 'tl-tip-row';

      var dot = document.createElement('span');
      dot.className = 'tl-tip-dot';
      applySwatch(dot, style);
      row.appendChild(dot);

      var nearestIdx = binarySearchNearest(s.points, hoverTs);
      var msg = document.createElement('span');
      var name = sensorLabel(s);
      if (nearestIdx >= 0 && Math.abs(s.points[nearestIdx][0] - hoverTs) <= tolSec) {
        var pt = s.points[nearestIdx];
        msg.textContent = name + ': ' + pt[1].toFixed(3) + ' @ ' + formatUtc(pt[0], false, true);
        snapped.push({ idx: idx, pt: pt });
      } else {
        msg.textContent = name + ': No measurement near cursor';
      }
      row.appendChild(msg);
      tooltip.appendChild(row);
    });

    tooltip.hidden = false;
    var wrapRect = wrap.getBoundingClientRect();
    var tipW = tooltip.offsetWidth || 240;
    var tipH = tooltip.offsetHeight || 110;
    var left = state.hoverX + 14;
    if (left + tipW > wrapRect.width - 8) {
      left = Math.max(8, state.hoverX - tipW - 14);
    }
    var top = Math.min(Math.max(8, state.hoverY - 16), Math.max(8, wrapRect.height - tipH - 8));
    tooltip.style.left = left + 'px';
    tooltip.style.top = top + 'px';

    return snapped;
  }

  function draw() {
    if (!state.data) return;
    var rect = wrap.getBoundingClientRect();
    var width = Math.max(280, Math.floor(rect.width));
    var sensorCount = state.data.series ? state.data.series.length : 3;
    var height = width < 520 ? 300 : (sensorCount > 8 ? 420 : 370);
    var dpr = window.devicePixelRatio || 1;

    if (canvas.width !== Math.floor(width * dpr) || canvas.height !== Math.floor(height * dpr)) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = width + 'px';
      canvas.style.height = height + 'px';
    }

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    var palette = getPalette();
    var box = getPlotBox(width, height);

    ctx.fillStyle = palette.bg;
    ctx.fillRect(0, 0, width, height);

    // Label bands (clipped to plot box)
    ctx.save();
    ctx.beginPath();
    ctx.rect(box.x, box.y, box.w, box.h);
    ctx.clip();

    var segments = state.data.segments || [];
    ctx.font = '600 11px system-ui, sans-serif';
    ctx.textBaseline = 'top';

    for (var i = 0; i < segments.length; i++) {
      var seg = segments[i];
      var segStart = seg.start;
      var segEnd = seg.closed ? seg.end : state.viewEnd;
      if (segEnd <= state.viewStart || segStart >= state.viewEnd) continue;

      var x0 = Math.max(box.x, tsToX(segStart, box));
      var x1 = Math.min(box.x + box.w, tsToX(segEnd, box));
      var w = x1 - x0;
      if (w <= 0) continue;

      if (seg.active && seg.closed) {
        ctx.fillStyle = palette.activeFill;
        ctx.fillRect(x0, box.y, w, box.h);
        ctx.fillStyle = palette.activeBorder;
        ctx.fillRect(x0, box.y, w, 3);
        ctx.strokeStyle = palette.activeBorder;
        ctx.lineWidth = 1;
        ctx.beginPath();
        if (segStart >= state.viewStart) {
          ctx.moveTo(x0, box.y);
          ctx.lineTo(x0, box.y + box.h);
        }
        if (segEnd <= state.viewEnd) {
          ctx.moveTo(x1, box.y);
          ctx.lineTo(x1, box.y + box.h);
        }
        ctx.stroke();

        if (w >= 42) {
          ctx.save();
          ctx.beginPath();
          ctx.rect(x0 + 4, box.y + 5, w - 8, 16);
          ctx.clip();
          ctx.fillStyle = palette.activeText;
          ctx.fillText(seg.label, x0 + 6, box.y + 6);
          ctx.restore();
        }
      } else if (seg.active && !seg.closed) {
        ctx.fillStyle = palette.openFill;
        ctx.fillRect(x0, box.y, w, box.h);
        ctx.save();
        ctx.strokeStyle = palette.openBorder;
        ctx.setLineDash([5, 4]);
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        if (segStart >= state.viewStart) {
          ctx.moveTo(x0, box.y);
          ctx.lineTo(x0, box.y + box.h);
        }
        ctx.moveTo(x0, box.y + 1.5);
        ctx.lineTo(x1, box.y + 1.5);
        ctx.stroke();
        ctx.restore();

        if (w >= 64) {
          ctx.save();
          ctx.beginPath();
          ctx.rect(x0 + 4, box.y + 5, w - 8, 16);
          ctx.clip();
          ctx.fillStyle = palette.openText;
          ctx.fillText(seg.label + ' (unfinished — no end time)', x0 + 6, box.y + 6);
          ctx.restore();
        }
      } else {
        ctx.fillStyle = palette.inactiveFill;
        ctx.fillRect(x0, box.y, w, box.h);
        if (w >= 76) {
          ctx.save();
          ctx.beginPath();
          ctx.rect(x0 + 4, box.y + 5, w - 8, 16);
          ctx.clip();
          ctx.fillStyle = palette.inactiveText;
          ctx.fillText(seg.label || 'Inactive', x0 + 6, box.y + 6);
          ctx.restore();
        }
      }
    }
    ctx.restore();

    // Horizontal grid & Y axis labels (0 to 1)
    ctx.font = '11px system-ui, sans-serif';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    var yTicks = [0, 0.25, 0.5, 0.75, 1];
    for (var yi = 0; yi < yTicks.length; yi++) {
      var val = yTicks[yi];
      var py = Math.round(scoreToY(val, box)) + 0.5;
      ctx.strokeStyle = val === 0 || val === 1 ? palette.axis : palette.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(box.x, py);
      ctx.lineTo(box.x + box.w, py);
      ctx.stroke();

      ctx.fillStyle = palette.muted;
      ctx.fillText(val.toFixed(2), box.x - 8, py);
    }

    // Y axis title
    ctx.save();
    ctx.fillStyle = palette.muted;
    ctx.font = '600 11px system-ui, sans-serif';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText('Movement score (0–1)', box.x, box.y - 8);
    ctx.textAlign = 'right';
    ctx.fillText('UTC timestamps', box.x + box.w, box.y - 8);
    ctx.restore();

    // Vertical grid & X axis ticks
    var span = state.viewEnd - state.viewStart;
    var numXTicks = Math.max(3, Math.min(8, Math.floor(box.w / 105)));
    ctx.font = '11px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (var xi = 0; xi <= numXTicks; xi++) {
      var ts = state.viewStart + (span * xi) / numXTicks;
      var px = Math.round(tsToX(ts, box)) + 0.5;
      ctx.strokeStyle = palette.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(px, box.y);
      ctx.lineTo(px, box.y + box.h);
      ctx.stroke();

      if (xi > 0 && xi < numXTicks) {
        ctx.fillStyle = palette.muted;
        ctx.fillText(formatTick(ts, span), px, box.y + box.h + 8);
      }
    }

    // Plot border
    ctx.strokeStyle = palette.axis;
    ctx.lineWidth = 1;
    ctx.strokeRect(box.x + 0.5, box.y + 0.5, box.w, box.h);

    // Sensor traces (clipped to plot box)
    ctx.save();
    ctx.beginPath();
    ctx.rect(box.x, box.y, box.w, box.h);
    ctx.clip();

    var anyVisible = false;
    state.data.series.forEach(function (s, idx) {
      if (!state.visible[idx]) return;
      anyVisible = true;
      var pts = s.points;
      if (!pts || !pts.length) return;

      var style = getSensorStyle(idx, palette);
      var color = style.color;
      var gapThreshold = state.gapThresholds[idx] || Infinity;

      var startIdx = Math.max(0, lowerBound(pts, state.viewStart) - 1);
      var endIdx = Math.min(pts.length - 1, lowerBound(pts, state.viewEnd));
      var visibleCount = Math.max(0, endIdx - startIdx + 1);
      var drawAllDots = visibleCount <= 300;

      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.75;
      ctx.lineJoin = 'round';
      ctx.setLineDash(style.dash);
      ctx.beginPath();

      var prevPt = null;
      for (var k = startIdx; k <= endIdx; k++) {
        var pt = pts[k];
        var px = tsToX(pt[0], box);
        var py = scoreToY(pt[1], box);
        if (!prevPt || (pt[0] - prevPt[0]) > gapThreshold) {
          ctx.moveTo(px, py);
        } else {
          ctx.lineTo(px, py);
        }
        prevPt = pt;
      }
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = color;
      for (var k2 = startIdx; k2 <= endIdx; k2++) {
        var pt2 = pts[k2];
        var isolated = (k2 === 0 || (pt2[0] - pts[k2 - 1][0]) > gapThreshold) &&
          (k2 === pts.length - 1 || (pts[k2 + 1][0] - pt2[0]) > gapThreshold);
        if (drawAllDots || isolated) {
          var cx = tsToX(pt2[0], box);
          var cy = scoreToY(pt2[1], box);
          ctx.beginPath();
          ctx.arc(cx, cy, isolated ? 3.2 : 2.5, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    });

    if (!anyVisible) {
      ctx.fillStyle = palette.muted;
      ctx.font = '600 13px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('All sensor traces are hidden. Toggle a sensor above to display it.', box.x + box.w / 2, box.y + box.h / 2);
    }

    ctx.restore();

    // Hover crosshair & snapped rings
    var snapped = updateTooltip(box, palette);
    if (state.hoverX != null && state.hoverX >= box.x && state.hoverX <= box.x + box.w &&
      state.hoverY >= box.y && state.hoverY <= box.y + box.h) {
      ctx.save();
      ctx.strokeStyle = palette.crosshair;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(state.hoverX + 0.5, box.y);
      ctx.lineTo(state.hoverX + 0.5, box.y + box.h);
      ctx.stroke();
      ctx.restore();

      if (snapped && snapped.length) {
        snapped.forEach(function (item) {
          var sx = tsToX(item.pt[0], box);
          var sy = scoreToY(item.pt[1], box);
          ctx.save();
          ctx.strokeStyle = palette.bg;
          ctx.lineWidth = 3;
          ctx.beginPath();
          ctx.arc(sx, sy, 4.5, 0, Math.PI * 2);
          ctx.stroke();
          ctx.strokeStyle = getSensorStyle(item.idx, palette).color;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(sx, sy, 4.5, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        });
      }
    }

    updateStatusAndRange();
  }

  function clampView(start, end) {
    var totalSpan = state.domainEnd - state.domainStart;
    var span = Math.max(Math.min(state.minSpan, totalSpan), Math.min(totalSpan, end - start));
    var s = start;
    var e = s + span;
    if (s < state.domainStart) {
      s = state.domainStart;
      e = s + span;
    }
    if (e > state.domainEnd) {
      e = state.domainEnd;
      s = Math.max(state.domainStart, e - span);
    }
    state.viewStart = s;
    state.viewEnd = e;
  }

  function scheduleRefetchIfNeeded() {
    if (!state.overview || !state.overview.downsampled) return;
    var isFull = Math.abs(state.viewStart - state.domainStart) < 1e-6 &&
      Math.abs(state.viewEnd - state.domainEnd) < 1e-6;
    if (isFull) {
      if (state.fetchTimer) clearTimeout(state.fetchTimer);
      state.data = state.overview;
      state.lastFetchedKey = null;
      updateGapThresholds();
      draw();
      return;
    }

    var span = state.viewEnd - state.viewStart;
    var fetchStart = Math.max(state.domainStart, state.viewStart - span * 0.25);
    var fetchEnd = Math.min(state.domainEnd, state.viewEnd + span * 0.25);
    var key = fetchStart.toFixed(3) + ':' + fetchEnd.toFixed(3);
    if (key === state.lastFetchedKey) return;

    if (state.fetchTimer) clearTimeout(state.fetchTimer);
    state.fetchTimer = setTimeout(function () {
      if (state.abortCtrl) state.abortCtrl.abort();
      state.abortCtrl = window.AbortController ? new AbortController() : null;
      var url = '/sessions/' + encodeURIComponent(sessionId) + '/timeline?start=' +
        encodeURIComponent(fetchStart) + '&end=' + encodeURIComponent(fetchEnd);
      var opts = state.abortCtrl ? { signal: state.abortCtrl.signal } : {};
      fetch(url, opts)
        .then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        })
        .then(function (payload) {
          state.data = payload;
          state.lastFetchedKey = key;
          updateGapThresholds();
          draw();
        })
        .catch(function (err) {
          if (err && err.name === 'AbortError') return;
        });
    }, 180);
  }

  function zoomAround(factor, anchorTs) {
    var span = state.viewEnd - state.viewStart;
    var newSpan = span * factor;
    var ratio = (anchorTs - state.viewStart) / span;
    var newStart = anchorTs - ratio * newSpan;
    var newEnd = newStart + newSpan;
    clampView(newStart, newEnd);
    draw();
    scheduleRefetchIfNeeded();
  }

  function panByFraction(frac) {
    var span = state.viewEnd - state.viewStart;
    var delta = span * frac;
    clampView(state.viewStart + delta, state.viewEnd + delta);
    draw();
    scheduleRefetchIfNeeded();
  }

  function resetZoom() {
    state.viewStart = state.domainStart;
    state.viewEnd = state.domainEnd;
    if (state.overview) {
      state.data = state.overview;
      state.lastFetchedKey = null;
      updateGapThresholds();
    }
    draw();
  }

  // Event handlers
  canvas.addEventListener('wheel', function (e) {
    if (!state.data) return;
    e.preventDefault();
    var rect = canvas.getBoundingClientRect();
    var box = getPlotBox(rect.width, rect.height);
    var mx = e.clientX - rect.left;
    var anchorTs = mx >= box.x && mx <= box.x + box.w
      ? xToTs(mx, box)
      : (state.viewStart + state.viewEnd) / 2;
    var factor = e.deltaY < 0 ? 0.78 : 1.28;
    zoomAround(factor, anchorTs);
  }, { passive: false });

  canvas.addEventListener('mousedown', function (e) {
    if (!state.data || e.button !== 0) return;
    state.drag = {
      startX: e.clientX,
      origStart: state.viewStart,
      origEnd: state.viewEnd
    };
    canvas.classList.add('dragging');
  });

  window.addEventListener('mousemove', function (e) {
    if (state.drag) {
      var rect = canvas.getBoundingClientRect();
      var box = getPlotBox(rect.width, rect.height);
      var dx = e.clientX - state.drag.startX;
      var origSpan = state.drag.origEnd - state.drag.origStart;
      var dt = -(dx / box.w) * origSpan;
      clampView(state.drag.origStart + dt, state.drag.origEnd + dt);
      draw();
      return;
    }
    if (e.target === canvas) {
      var cRect = canvas.getBoundingClientRect();
      state.hoverX = e.clientX - cRect.left;
      state.hoverY = e.clientY - cRect.top;
      draw();
    }
  });

  window.addEventListener('mouseup', function () {
    if (state.drag) {
      state.drag = null;
      canvas.classList.remove('dragging');
      scheduleRefetchIfNeeded();
    }
  });

  canvas.addEventListener('mouseleave', function () {
    state.hoverX = null;
    state.hoverY = null;
    if (tooltip) tooltip.hidden = true;
    draw();
  });

  // Touch support: single-finger pan/inspect, two-finger pinch zoom
  canvas.addEventListener('touchstart', function (e) {
    if (!state.data) return;
    if (e.touches.length === 1) {
      var t = e.touches[0];
      var rect = canvas.getBoundingClientRect();
      state.drag = {
        startX: t.clientX,
        origStart: state.viewStart,
        origEnd: state.viewEnd
      };
      state.hoverX = t.clientX - rect.left;
      state.hoverY = t.clientY - rect.top;
      draw();
    } else if (e.touches.length === 2) {
      e.preventDefault();
      state.drag = null;
      var t0 = e.touches[0];
      var t1 = e.touches[1];
      var dist = Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
      var rect2 = canvas.getBoundingClientRect();
      var box = getPlotBox(rect2.width, rect2.height);
      var midX = ((t0.clientX + t1.clientX) / 2) - rect2.left;
      state.pinch = {
        dist: Math.max(10, dist),
        centerTs: xToTs(midX, box),
        origStart: state.viewStart,
        origEnd: state.viewEnd
      };
    }
  }, { passive: false });

  canvas.addEventListener('touchmove', function (e) {
    if (!state.data) return;
    if (e.touches.length === 1 && state.drag) {
      var t = e.touches[0];
      var rect = canvas.getBoundingClientRect();
      var box = getPlotBox(rect.width, rect.height);
      var dx = t.clientX - state.drag.startX;
      if (Math.abs(dx) > 4) e.preventDefault();
      var origSpan = state.drag.origEnd - state.drag.origStart;
      var dt = -(dx / box.w) * origSpan;
      clampView(state.drag.origStart + dt, state.drag.origEnd + dt);
      state.hoverX = t.clientX - rect.left;
      state.hoverY = t.clientY - rect.top;
      draw();
    } else if (e.touches.length === 2 && state.pinch) {
      e.preventDefault();
      var t0 = e.touches[0];
      var t1 = e.touches[1];
      var dist = Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
      var scale = state.pinch.dist / Math.max(10, dist);
      var origSpan2 = state.pinch.origEnd - state.pinch.origStart;
      var ratio = (state.pinch.centerTs - state.pinch.origStart) / origSpan2;
      var newSpan = origSpan2 * scale;
      var newStart = state.pinch.centerTs - ratio * newSpan;
      clampView(newStart, newStart + newSpan);
      draw();
    }
  }, { passive: false });

  canvas.addEventListener('touchend', function (e) {
    if (e.touches.length === 0) {
      if (state.drag || state.pinch) {
        state.drag = null;
        state.pinch = null;
        scheduleRefetchIfNeeded();
      }
    }
  });

  canvas.addEventListener('keydown', function (e) {
    if (!state.data) return;
    var mid = (state.viewStart + state.viewEnd) / 2;
    if (e.key === '+' || e.key === '=') {
      e.preventDefault();
      zoomAround(0.7, mid);
    } else if (e.key === '-' || e.key === '_') {
      e.preventDefault();
      zoomAround(1.4, mid);
    } else if (e.key === 'ArrowLeft') {
      e.preventDefault();
      panByFraction(-0.2);
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      panByFraction(0.2);
    } else if (e.key === '0') {
      e.preventDefault();
      resetZoom();
    }
  });

  if (zoomInBtn) zoomInBtn.addEventListener('click', function () {
    zoomAround(0.65, (state.viewStart + state.viewEnd) / 2);
  });
  if (zoomOutBtn) zoomOutBtn.addEventListener('click', function () {
    zoomAround(1.5, (state.viewStart + state.viewEnd) / 2);
  });
  if (panLeftBtn) panLeftBtn.addEventListener('click', function () {
    panByFraction(-0.25);
  });
  if (panRightBtn) panRightBtn.addEventListener('click', function () {
    panByFraction(0.25);
  });
  if (resetBtn) resetBtn.addEventListener('click', resetZoom);
  if (showAllBtn) showAllBtn.addEventListener('click', function () {
    if (!state.overview) return;
    state.visible = state.overview.series.map(function () { return true; });
    renderLegend();
    draw();
  });
  if (hideAllBtn) hideAllBtn.addEventListener('click', function () {
    if (!state.overview) return;
    state.visible = state.overview.series.map(function () { return false; });
    renderLegend();
    draw();
  });

  if (window.ResizeObserver) {
    var ro = new ResizeObserver(function () { draw(); });
    ro.observe(wrap);
  } else {
    window.addEventListener('resize', draw);
  }

  if (darkQuery && darkQuery.addEventListener) {
    darkQuery.addEventListener('change', function () {
      renderLegend();
      draw();
    });
  }

  document.addEventListener('csi:tabchange', function (e) {
    if (e && e.detail && e.detail.tab === 'timeline' && state.data) {
      draw();
    }
  });

  // Initial load
  fetch('/sessions/' + encodeURIComponent(sessionId) + '/timeline')
    .then(function (r) {
      if (!r.ok) throw new Error('Failed to load timeline (' + r.status + ')');
      return r.json();
    })
    .then(function (payload) {
      state.overview = payload;
      state.data = payload;
      if (payload.domain_start == null || payload.domain_end == null) {
        if (statusEl) statusEl.textContent = 'No measurements or labels stored for this experiment.';
        return;
      }
      var ds = payload.domain_start;
      var de = payload.domain_end;
      if (de <= ds) {
        ds -= 1;
        de += 1;
      }
      state.domainStart = ds;
      state.domainEnd = de;
      state.viewStart = ds;
      state.viewEnd = de;
      state.minSpan = Math.min(0.5, Math.max(0.05, (de - ds) * 0.001));
      state.visible = payload.series.map(function () { return true; });
      updateGapThresholds();
      renderLegend();
      draw();
    })
    .catch(function (err) {
      if (statusEl) {
        statusEl.className = 'note timeline-status warn';
        statusEl.textContent = 'Unable to load timeline data: ' + (err && err.message ? err.message : 'unknown error');
      }
    });
})();
