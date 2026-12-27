# CSI Lab Roadmap

## v0.1 — Completed Baseline (`v0.1.0`)

- Home Assistant CSV import for exactly three `sensor.*_movement_score` streams and one `input_select.*csi_training_location` helper (5 MiB / 100,000-row limits, explicit consent confirmation, SHA-256 duplicate handling).
- Local SQLite persistence and experiment library overview.
- Per-sensor record coverage and closed-interval manual label summaries (explicitly excluding unfinished trailing active labels).
- Experiment deletion, CSRF protection, strict Content Security Policy, and loopback-only Docker deployment.

## v0.2 — Offline Signal Review & Quality Diagnostics

### Phase 0.2A — Interactive Signal Analysis
- Interactive offline signal timeline on the experiment detail page showing all three recorded movement-score streams (`[0, 1]` scale) against original UTC timestamps.
- Per-sensor trace toggles, zoom/pan/reset controls, responsive light/dark layout, and tooltips displaying actual recorded timestamps and values.
- Honest handling of Home Assistant state-change gaps, unfinished label intervals, and disclosed visualization-only min/max downsampling for large recordings.
- Project development principles (`AGENTS.md`) and roadmap (`docs/roadmap.md`).

### Phase 0.2B — Descriptive Signal Analysis
- Independently testable descriptive statistics module (`analysis.py`) computing counts, min/max, mean, median, sample standard deviation ($n-1$, bounded $[0, 1/\sqrt{2}]$ for $[0, 1]$ scores), Hyndman-Fan Type 7 percentiles (`p10`, `p25`, `p75`, `p90`), IQR, and timestamp spans from original SQLite records. All metrics describe the unweighted distribution of recorded state-change events rather than time-weighted statistics of a continuous physical signal.
- Location signal profiles heatmap, interactive sensor box-plot distribution comparison (`min`, `p25`, `median`, `p75`, `max`), and exploratory 1-second bin pairwise correlation matrix (sliced and binned per visit for location scopes so separate visits never share paired bins) with explicit missing/insufficient-pair handling.
- Grouped visit-level comparison (identifying single-visit locations and within-session visit variability) and transparent data-quality diagnostics (gaps, duplicate/conflicting timestamps, carried-forward initial labels, unfinished labels, short/incomplete visits, overlapping exports).
- Optional local sensor aliases stored globally by canonical `entity_id` in an additive backward-compatible SQLite table (`sensor_aliases`). Aliases apply across experiments sharing those entity IDs and are retained independently when individual experiments are deleted (clear an alias field and save to remove it).

### Phase 0.2C — Experiment Comparison and Interface Refinement
- Application-level navigation (`Experiments`, `Compare`, `About`), including a concise `/about` methodology, storage, consent, and MIT license overview.
- Accessible six-tab experiment workspace (`Overview`, `Timeline`, `Analysis`, `Visits`, `Diagnostics`, `Settings`) with keyboard navigation, direct `?tab=`/hash links, and resize-aware chart rendering without redundant API calls.
- Cross-experiment comparison workspace (`/compare` and `/compare/data`) supporting 2–5 selected experiments, matching sensors strictly by canonical `entity_id`, preserving separate recording-level summaries (never pooling raw events), side-by-side distribution box plots, and exploratory repeatability diagnostics without certifying independence or scoring reliability.
- **Deferred Phase 0.2C manual comparison checks** (to be verified interactively alongside Phase 0.2D acceptance): selecting 2–5 real/synthetic experiments via `/compare`, verifying matching vs. differing canonical sensor banners, checking side-by-side box-plot resizing across light/dark themes, and confirming repeatability warnings on overlapping or partial-coverage recordings.

### Phase 0.2D — Variable Sensor Count Support (1–16 Sensors)
- **Centralized sensor-count bounds**: `MIN_SENSORS = 1` and `MAX_SENSORS = 16` defined centrally in `analysis.py` and imported by `app.py`, preserving the 5 MiB CSV limit, 100,000-row import limit, single training-location label helper, explicit consent requirement, and existing SQLite schema (full backward compatibility with 3-sensor recordings).
- **CSV validation & deterministic ordering**: Imports accept 1–16 distinct canonical `sensor.*_movement_score` entities ordered lexicographically by `entity_id`; 0 sensors, >16 sensors, and 0 or >1 label helpers are rejected with actionable errors without silent truncation.
- **Dynamic UI, color & pattern system (`static/palette.js`)**: All summary metrics, coverage tables, visit tables, diagnostics, alias settings, box plots, and $N \times N$ correlation tables scale dynamically for 1–16 sensors. Deterministic 16-sensor light/dark palette preserves the original three sensor colors and pairs colors with four line-dash patterns (`solid`, `dashed`, `dotted`, `dash-dot`), readable names, and `Show all` / `Hide all` timeline controls.
- **Timeline scalability & statistical limits**: Adaptive aggregate timeline response budget (`16,000` points across all series, preserving `4,000`/sensor for 1–4 sensors and scaling down per-sensor cap up to 16 sensors with full disclosure while leaving SQLite measurements intact). Single-sensor recordings report cross-sensor correlation as unavailable rather than showing misleading 1×1 results; multi-sensor recordings compute upper-triangle correlation pairs once and mirror symmetrically. Cross-experiment comparison enforces strict canonical sensor-set parity (partial sensor-set comparison remains out of scope).
- **Resource limits & acceptance requirements**: Verified under the hardened Docker profile (`read_only: true`, `mem_limit: 256m`, `pids_limit: 128`, `cap_drop: ALL`, `no-new-privileges:true`) with stress tests covering 1, 3, 6, and 16 sensors up to near 100,000 rows and 5 large 16-sensor recordings in `/compare`. Phase 0.2D manual acceptance requires reviewing a 1-sensor, 3-sensor, and 6–16 sensor experiment across all six tabs (light and dark themes), confirming `Show all` / `Hide all` timeline behavior, checking single-sensor correlation unavailability, and completing the deferred Phase 0.2C `/compare` checks.

## Provisional Future Research Directions

- Authenticated local access and explicit start/stop recording workflows with participant consent controls.
- Offline feasibility evaluation using genuinely independent, multi-session recordings.
- Any future predictive or classification work remains strictly out of scope until separate validation, privacy review, and explicit phase approval; always-on tracking and personal identification are not planned.
