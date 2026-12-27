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

## Provisional Future Research Directions

- Authenticated local access and explicit start/stop recording workflows with participant consent controls.
- Offline feasibility evaluation using genuinely independent, multi-session recordings.
- Any future predictive or classification work remains strictly out of scope until separate validation, privacy review, and explicit phase approval; always-on tracking and personal identification are not planned.
