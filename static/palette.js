(function () {
  'use strict';

  // Deterministic 16-sensor color palette.
  // First 3 colors preserve the accepted v0.2A/0.2B light and dark colors.
  var LIGHT_SENSORS = [
    '#0072B2', '#D55E00', '#7A3E9D', '#00876C',
    '#C81D4E', '#9E6B00', '#2E5AAC', '#5C7C18',
    '#A63A79', '#006B7B', '#8B4513', '#4B3F99',
    '#2D7D32', '#B84A24', '#5F6A7D', '#7C2D12'
  ];

  var DARK_SENSORS = [
    '#56B4E9', '#E69F00', '#D494FF', '#4FD1A5',
    '#FB7185', '#FACC15', '#7AA2F7', '#A3E635',
    '#F472B6', '#22D3EE', '#FDBA74', '#A78BFA',
    '#4ADE80', '#F87171', '#94A3B8', '#E879F9'
  ];

  // Line dash patterns paired deterministically with groups of 4 sensors
  // so sensors 1-4 remain solid and higher sensor counts remain distinguishable
  // without relying on color alone.
  var LINE_PATTERNS = [
    [],
    [8, 4],
    [2, 3],
    [9, 3, 2, 3]
  ];
  var PATTERN_LABELS = ['solid', 'dashed', 'dotted', 'dash-dot'];

  function isDark() {
    return window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)').matches : false;
  }

  function getThemePalette(darkOverride) {
    var dark = typeof darkOverride === 'boolean' ? darkOverride : isDark();
    if (dark) {
      return {
        dark: true,
        bg: '#141c25',
        grid: 'rgba(161, 174, 190, 0.16)',
        axis: '#6b7d91',
        ink: '#e7edf4',
        muted: '#a1aebe',
        crosshair: 'rgba(231, 237, 244, 0.45)',
        activeFill: 'rgba(97, 212, 197, 0.13)',
        activeBorder: 'rgba(97, 212, 197, 0.55)',
        activeText: '#8be6d9',
        inactiveFill: 'rgba(161, 174, 190, 0.06)',
        inactiveText: '#8d9cad',
        openFill: 'rgba(245, 158, 11, 0.12)',
        openBorder: 'rgba(245, 158, 11, 0.65)',
        openText: '#fbbf24',
        sensors: DARK_SENSORS.slice(),
        bars: ['#56B4E9', '#E69F00', '#D494FF', '#61D4C5', '#F87171'],
        boxFillAlpha: '0.28',
        compareFillAlpha: '0.26'
      };
    }
    return {
      dark: false,
      bg: '#fbfcfd',
      grid: 'rgba(23, 32, 44, 0.10)',
      axis: '#8b99ab',
      ink: '#17202c',
      muted: '#5a6678',
      crosshair: 'rgba(23, 32, 44, 0.35)',
      activeFill: 'rgba(8, 127, 131, 0.10)',
      activeBorder: 'rgba(8, 127, 131, 0.48)',
      activeText: '#065f62',
      inactiveFill: 'rgba(100, 113, 132, 0.06)',
      inactiveText: '#647184',
      openFill: 'rgba(217, 119, 6, 0.10)',
      openBorder: 'rgba(217, 119, 6, 0.60)',
      openText: '#9a4d04',
      sensors: LIGHT_SENSORS.slice(),
      bars: ['#0072B2', '#D55E00', '#7A3E9D', '#087F83', '#B91C1C'],
      boxFillAlpha: '0.22',
      compareFillAlpha: '0.20'
    };
  }

  function getSensorStyle(idx, darkOverride) {
    var palette = getThemePalette(darkOverride);
    var safeIdx = Math.max(0, idx | 0);
    var patternIdx = Math.floor(safeIdx / 4) % LINE_PATTERNS.length;
    return {
      color: palette.sensors[safeIdx % palette.sensors.length],
      dash: LINE_PATTERNS[patternIdx],
      patternName: PATTERN_LABELS[patternIdx]
    };
  }

  function applySwatchStyle(el, style) {
    if (!el || !style) return;
    if (style.patternName === 'dashed') {
      el.style.backgroundColor = 'transparent';
      el.style.backgroundImage = 'repeating-linear-gradient(90deg, ' + style.color + ' 0 6px, transparent 6px 10px)';
    } else if (style.patternName === 'dotted') {
      el.style.backgroundColor = 'transparent';
      el.style.backgroundImage = 'repeating-linear-gradient(90deg, ' + style.color + ' 0 3px, transparent 3px 6px)';
    } else if (style.patternName === 'dash-dot') {
      el.style.backgroundColor = 'transparent';
      el.style.backgroundImage = 'repeating-linear-gradient(90deg, ' + style.color + ' 0 7px, transparent 7px 10px, ' + style.color + ' 10px 13px, transparent 13px 16px)';
    } else {
      el.style.backgroundImage = '';
      el.style.backgroundColor = style.color;
    }
    el.title = 'Line pattern: ' + style.patternName;
  }

  window.CSISensorPalette = {
    isDark: isDark,
    getThemePalette: getThemePalette,
    getSensorStyle: getSensorStyle,
    applySwatchStyle: applySwatchStyle,
    LIGHT_SENSORS: LIGHT_SENSORS,
    DARK_SENSORS: DARK_SENSORS,
    LINE_PATTERNS: LINE_PATTERNS,
    PATTERN_LABELS: PATTERN_LABELS
  };
})();
