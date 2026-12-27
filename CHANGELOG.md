# Changelog

All notable changes to CSI Lab are documented in this file.

## [0.2.0] - 2026-12-26

### Added
- **Interactive signal timeline (Phase 0.2A)**: Native `<canvas>` visualization (`static/timeline.js`) of movement-score streams (`[0, 1]`) against UTC timestamps with per-sensor trace toggles, `Show all` / `Hide all` controls, zoom/pan/reset, recorded-timestamp hover/touch tooltips, state-change gap breaks without interpolation, manual active/unfinished/inactive label bands, and disclosed visualization-only min/max envelope downsampling.
- **Descriptive statistical analysis (Phase 0.2B)**: Independently testable statistical engine (`analysis.py`) computing event-weighted summaries from original SQLite rows using Hyndman-Fan Type 7 linear-interpolation percentiles (`p10`, `p25`, `median`, `p75`, `p90`), Bessel-corrected sample standard deviation (`n - 1`, bounded `[0, 1/√2]`), and `[min, max]` whiskers.
- **Location signal profiles & distribution visualization**: Dynamic heatmap table of per-location descriptive statistics (`mean`, `median`, `std`, `p90`) and interactive horizontal box-plot comparison (`static/analysis.js`) with dynamic chart height and full numeric summary table.
- **Exploratory sensor correlations**: Pairwise Pearson correlation over non-overlapping 1-second bins (`floor(ts)`, arithmetic mean per bin) using actual paired observations only (minimum `20` paired bins, non-constant variance, sliced and binned per visit for location scopes). Single-sensor recordings report cross-sensor correlation as unavailable rather than rendering misleading self-correlations.
- **Visit-level analysis & data-quality diagnostics**: Grouped visit-level comparison with across-visit variability summaries and expandable per-visit statistics, plus diagnostics for extended state-change gaps (`>30s`), duplicate/conflicting timestamps, carried-forward initial labels, unfinished trailing labels, short visits (`<10s`), incomplete visits, low-repeat locations, and overlapping exports.
- **Persistent sensor aliases**: Global canonical `entity_id`-keyed alias table (`sensor_aliases`) in SQLite, retained independently when individual experiments are deleted and reverted to `Node 1`–`Node N` when cleared.
- **Tabbed experiment workspace & navigation (Phase 0.2C)**: Top-level `Experiments` (`/`), `Compare` (`/compare`), and `About` (`/about`) navigation, plus an accessible six-tab experiment workspace (`Overview`, `Timeline`, `Analysis`, `Visits`, `Diagnostics`, `Settings`) with keyboard navigation and `?tab=` / hash deep linking (`static/tabs.js`).
- **Cross-experiment comparison**: Side-by-side offline comparison (`/compare`, `/compare/data`, `static/compare.js`) for 2–5 experiments, matching sensors strictly by canonical `entity_id` without pooling raw events, showing distribution box plots, recording-level variability, and repeatability diagnostics while disabling per-sensor comparison when canonical sensor sets differ.
- **Variable sensor count support, 1–16 sensors (Phase 0.2D)**: Centralized `MIN_SENSORS = 1` and `MAX_SENSORS = 16` limits, deterministic canonical `entity_id` ordering, rejection of `0`, `>16` sensors, or multiple training-location helpers without truncation, dynamic UI/table scaling, and a shared deterministic 16-sensor light/dark color and line-pattern system (`static/palette.js`).
- **Adaptive timeline point budgets**: Bounded aggregate timeline response budget (`16,000` points total across all streams, keeping up to `4,000` points/sensor for 1–4 sensors and scaling per-sensor limits up to 16 sensors with full disclosure).

### Security & Compatibility
- Preserved existing SQLite schema compatibility with `v0.1.0` databases (additive `sensor_aliases` table only).
- Preserved loopback-only deployment, hardened Docker constraints (`read_only: true`, `mem_limit: 256m`, `pids_limit: 128`, `cap_drop: ALL`, `no-new-privileges:true`), CSRF token checks, HTML escaping, strict Content Security Policy (`default-src 'none'; script-src 'self'`), explicit consent confirmation, 5 MiB / 100,000-row import limits, and zero external runtime requests or telemetry.

### Known Limitations
- **Event-weighted state-change statistics**: Metrics describe recorded Home Assistant state-change events, not time-weighted integrals of continuous physical signals.
- **Experimental independence**: CSI Lab reports time-range overlaps and coverage caveats but does not certify independence across recordings or visits.
- **Offline CSV workflow only**: No live Home Assistant polling, raw CSI capture, automated location inference, occupancy detection, or respiratory estimation.
- **Strict sensor-set parity in `/compare`**: Partial sensor-set overlap across experiments with differing canonical sensor sets remains out of scope.

## [0.1.0] - 2026-12-23

- Initial offline prototype supporting Home Assistant CSV import for exactly 3 `sensor.*_movement_score` streams and 1 `input_select.*csi_training_location` helper, SQLite persistence, per-sensor and closed-interval label coverage, SHA-256 duplicate handling, experiment deletion, CSRF/CSP security controls, and hardened loopback Docker deployment.
