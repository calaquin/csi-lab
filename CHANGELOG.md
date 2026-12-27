# Changelog

All notable changes to CSI Lab are documented in this file.

## [Unreleased]

### Added
- **Explicit experimental recording (Phase 0.3C)**:
  - Added `recording.py` (`RecordingManager`) and `subscribe_entities` protocol helpers in `home_assistant.py` for explicitly started, consent-confirmed, browser-independent recordings bounded to 30 minutes and 100,000 combined rows across 1–16 selected `sensor.*_movement_score` sensors and 1 `input_select.*csi_training_location` helper (preflight requiring `Not Training`, excluding initial snapshot sensor values, preserving fractional `lc` timestamps, ignoring attribute-only updates, and interrupting safely if the helper becomes unavailable or connection drops).
  - Added backward-compatible SQLite tables (`ha_recordings`, `ha_recording_samples`, `ha_recording_labels`, `session_metadata`), incremental batch persistence (`25` events / `0.5s`), startup reconciliation marking orphaned active drafts `interrupted` without reconnecting, and unified `persist_experiment()` finalization path refusing to fabricate samples for empty streams.
  - Added `/record` workspace (`static/record.js`), `Record` top-level navigation entry, local-only `GET /record/status` polling, cross-page active recording banner, CSRF-protected `/record/start`, `/record/stop`, `/record/{id}/save`, and `/record/{id}/discard`, and configuration-concurrency blocking (`409`) while recording is active.
  - Updated `Dockerfile` to copy `recording.py` and added `tests/test_recording.py` covering preflight, protocol deltas, limits, interruptions, durability, atomic save/discard, CSRF, and downstream timeline/analysis/compare compatibility.
- **Home Assistant sensor discovery & selection (Phase 0.3B)**:
  - Extended `home_assistant.py` with explicit, read-only `discover_ha_entities()` (`get_states`) reusing Phase 0.3A authentication, maintaining a 64 KiB auth frame limit while bounding discovery responses to 8 MiB, 50,000 inspected entities, 128 sensor candidates, and 64 helper candidates, and immediately discarding unrelated entities, numeric scores, and active location states.
  - Added backward-compatible SQLite `ha_sensor_config` table persisting a single Home Assistant selection (1–16 `sensor.*_movement_score` entities, 1 `input_select.*csi_training_location` helper, normalized `connection_identity`, timestamps) across restarts.
  - Expanded `/connections` and `static/connections.js` with CSRF-protected `POST /connections/discover`, `POST /connections/config/save`, and `POST /connections/config/clear`, shared single-flight concurrency guard, priority sensor naming (`sensor_aliases` > HA `friendly_name` > `entity_id`), live `N / 16` selection and `Saved` / `Unsaved changes` state, and non-destructive `Needs attention` / `Different endpoint` warnings.
- **Home Assistant connection foundation (Phase 0.3A)**: Added `home_assistant.py` using pinned `websockets==17.4` (BSD-3-Clause) to perform an explicit, bounded `/api/websocket` authentication handshake (`auth_required` → `auth` → `auth_ok`/`auth_invalid` → clean close) with no event subscriptions, entity discovery, or state changes.
- **Connections workspace (`/connections`)**: Added `Connections` navigation entry between `Compare` and `About`, responsive connection diagnostics page, `static/connections.js` double-submit guard, and CSRF-protected `POST /connections/test` endpoint with single-flight concurrency limiting.
- **Operator configuration & deployment example**: Added support for `CSI_HA_URL`, `CSI_HA_TOKEN_FILE`, optional `CSI_HA_CA_FILE`, explicit private LAN plaintext opt-in `CSI_HA_ALLOW_INSECURE_LAN=1` (strictly restricted to literal RFC 1918 IPv4 and IPv6 ULA `fc00::/7` addresses with persistent `/connections` interception warning and no silent TLS downgrade), and dev-only `CSI_HA_ALLOW_INSECURE_LOOPBACK`; updated `Dockerfile` to copy `home_assistant.py`; and added `compose.home-assistant.example.yaml` while keeping default `compose.yaml` offline-only.
- **Automated tests**: Added `tests/test_home_assistant.py` using a synthetic mock WebSocket server covering URL validation, TLS/CA verification, token redaction, redirects, proxy isolation, timeouts, oversized frames, concurrency limits, CSRF enforcement, and offline compatibility.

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
