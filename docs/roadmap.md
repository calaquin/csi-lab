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

### Phase 0.2B — Comparative Analysis & Label Quality Checks
- Comparative views across sensors and manually labeled locations within an experiment (e.g., per-location score distributions and cross-sensor summaries).
- Documented label quality diagnostics, including checks for carried-forward initial states, short/ambiguous transitions, and independent-session boundary checks.

### Phase 0.2C — Experimental Repeatability Reports
- Cross-experiment repeatability summaries across genuinely independent offline recordings.
- Structured offline review summaries highlighting data completeness, label coverage, and caveats without predictive claims.

## Provisional Future Research Directions

- Authenticated local access and explicit start/stop recording workflows with participant consent controls.
- Offline feasibility evaluation using genuinely independent, multi-session recordings.
- Any future predictive or classification work remains strictly out of scope until separate validation, privacy review, and explicit phase approval; always-on tracking and personal identification are not planned.
