# CSI Lab Roadmap

## v0.1 — Completed Baseline (`v0.1.0`)

- Home Assistant CSV import for exactly three `sensor.*_movement_score` streams and one `input_select.*csi_training_location` helper (5 MiB / 100,000-row limits, explicit consent confirmation, SHA-256 duplicate handling).
- Local SQLite persistence and experiment library overview.
- Per-sensor record coverage and closed-interval manual label summaries (explicitly excluding unfinished trailing active labels).
- Experiment deletion, CSRF protection, strict Content Security Policy, and loopback-only Docker deployment.

## v0.2 — Completed Release (`v0.2.0`)

### Phase 0.2A — Interactive Signal Analysis (12/12 manual checks passed)
- Interactive offline signal timeline on the experiment detail page showing all three recorded movement-score streams (`[0, 1]` scale) against original UTC timestamps.
- Per-sensor trace toggles, zoom/pan/reset controls, responsive light/dark layout, and tooltips displaying actual recorded timestamps and values.
- Honest handling of Home Assistant state-change gaps, unfinished label intervals, and disclosed visualization-only min/max downsampling for large recordings.
- Project development principles (`AGENTS.md`) and roadmap (`docs/roadmap.md`).

### Phase 0.2B — Descriptive Signal Analysis (20/20 manual checks passed)
- Independently testable descriptive statistics module (`analysis.py`) computing counts, min/max, mean, median, sample standard deviation ($n-1$, bounded $[0, 1/\sqrt{2}]$ for $[0, 1]$ scores), Hyndman-Fan Type 7 percentiles (`p10`, `p25`, `p75`, `p90`), IQR, and timestamp spans from original SQLite records. All metrics describe the unweighted distribution of recorded state-change events rather than time-weighted statistics of a continuous physical signal.
- Location signal profiles heatmap, interactive sensor box-plot distribution comparison (`min`, `p25`, `median`, `p75`, `max`), and exploratory 1-second bin pairwise correlation matrix (sliced and binned per visit for location scopes so separate visits never share paired bins) with explicit missing/insufficient-pair handling.
- Grouped visit-level comparison (identifying single-visit locations and within-session visit variability) and transparent data-quality diagnostics (gaps, duplicate/conflicting timestamps, carried-forward initial labels, unfinished labels, short/incomplete visits, overlapping exports).
- Optional local sensor aliases stored globally by canonical `entity_id` in an additive backward-compatible SQLite table (`sensor_aliases`). Aliases apply across experiments sharing those entity IDs and are retained independently when individual experiments are deleted (clear an alias field and save to remove it).

### Phase 0.2C — Experiment Comparison and Interface Refinement (17/29 original checks passed; 0 failures; 12 deferred)
- Application-level navigation (`Experiments`, `Compare`, `About`), including a concise `/about` methodology, storage, consent, and MIT license overview.
- Accessible six-tab experiment workspace (`Overview`, `Timeline`, `Analysis`, `Visits`, `Diagnostics`, `Settings`) with keyboard navigation, direct `?tab=`/hash links, and resize-aware chart rendering without redundant API calls.
- Cross-experiment comparison workspace (`/compare` and `/compare/data`) supporting 2–5 selected experiments, matching sensors strictly by canonical `entity_id`, preserving separate recording-level summaries (never pooling raw events), side-by-side distribution box plots, and exploratory repeatability diagnostics without certifying independence or scoring reliability.
- **Deferred check disposition**: Of the 12 deferred Phase 0.2C manual checks, compatible and incompatible experiment comparisons in `/compare`, light-mode presentation, and browser console checks were subsequently verified during Phase 0.2D (`28/28` checks passed). Any remaining individual Phase 0.2C checks not explicitly re-executed in Phase 0.2D (such as interactive dark-mode `/compare` theme switching and interactive 3–5 experiment overlap-warning checks in the browser) remain covered by automated tests rather than marked as manually passed.

### Phase 0.2D — Variable Sensor Count Support, 1–16 Sensors (28/28 manual checks passed)
- **Centralized sensor-count bounds**: `MIN_SENSORS = 1` and `MAX_SENSORS = 16` defined centrally in `analysis.py` and imported by `app.py`, preserving the 5 MiB CSV limit, 100,000-row import limit, single training-location label helper, explicit consent requirement, and existing SQLite schema (full backward compatibility with 3-sensor recordings).
- **CSV validation & deterministic ordering**: Imports accept 1–16 distinct canonical `sensor.*_movement_score` entities ordered lexicographically by `entity_id`; 0 sensors, >16 sensors, and 0 or >1 label helpers are rejected with actionable errors without silent truncation.
- **Dynamic UI, color & pattern system (`static/palette.js`)**: All summary metrics, coverage tables, visit tables, diagnostics, alias settings, box plots, and $N \times N$ correlation tables scale dynamically for 1–16 sensors. Deterministic 16-sensor light/dark palette preserves the original three sensor colors and pairs colors with four line-dash patterns (`solid`, `dashed`, `dotted`, `dash-dot`), readable names, and `Show all` / `Hide all` timeline controls.
- **Timeline scalability & statistical limits**: Adaptive aggregate timeline response budget (`16,000` points across all series, preserving `4,000`/sensor for 1–4 sensors and scaling down per-sensor cap up to 16 sensors with full disclosure while leaving SQLite measurements intact). Single-sensor recordings report cross-sensor correlation as unavailable rather than showing misleading 1×1 results; multi-sensor recordings compute upper-triangle correlation pairs once and mirror symmetrically. Cross-experiment comparison enforces strict canonical sensor-set parity (partial sensor-set comparison remains out of scope).
- **Resource limits & acceptance**: Verified under the hardened Docker profile (`read_only: true`, `mem_limit: 256m`, `pids_limit: 128`, `cap_drop: ALL`, `no-new-privileges:true`) with stress tests covering 1, 3, 6, and 16 sensors up to near 100,000 rows and 5 max-capacity 16-sensor recordings in `/compare`. Manual acceptance completed with `28/28` checks passed (including compatible and incompatible experiment comparisons, light mode, and browser console verification).

## v0.3 — In Progress (`feature/v0.3-home-assistant`)

### Phase 0.3A — Secure Home Assistant Connection Foundation (Real HA auth manually verified)
- Independently testable Home Assistant WebSocket client (`home_assistant.py`) using pinned `websockets==17.4` (BSD-3-Clause, zero transitive dependencies) implementing only the documented `/api/websocket` authentication handshake (`auth_required` → `auth` → `auth_ok` / `auth_invalid` → clean close).
- Operator-managed deployment configuration (`CSI_HA_URL`, `CSI_HA_TOKEN_FILE`, optional `CSI_HA_CA_FILE`, explicit private LAN opt-in `CSI_HA_ALLOW_INSECURE_LAN=1` strictly limited to literal RFC 1918 IPv4 and IPv6 ULA `fc00::/7` addresses, and dev-only `CSI_HA_ALLOW_INSECURE_LOOPBACK`) retaining HTTPS/WSS as preferred with mandatory TLS (`TLS 1.2+`, hostname verification), URL sanitization (no embedded credentials, queries, fragments, or unexpected paths), disabled HTTP redirects and proxy env vars, and server-side token file protection with zero SQLite/HTML/log exposure.
- Responsive `/connections` workspace and `Connections` top-level navigation entry displaying integration configuration, sanitized server address, token-file status, transport security policy, TLS verification outcome, last explicit test timestamp/version/diagnostics, a persistent plaintext interception warning when unencrypted transport is configured, and a CSRF-protected `Test connection` button with single-flight concurrency limiting and zero automatic background or startup connections.
- Optional Compose override example (`compose.home-assistant.example.yaml`) preserving the offline-only default deployment and hardened container constraints.
- **Remaining Phase 0.3A manual regression checks**: Browser UI verification of negative diagnostic states (e.g., `auth_invalid`, TLS/CA failure, refused/timeout), token rotation/revocation against a live instance, and narrow-screen/dark-mode visual inspection alongside Phase 0.3B acceptance.

### Phase 0.3B — Home Assistant Sensor Discovery and Selection (20/20 manual checks passed)
- Explicit, read-only `get_states` discovery in `home_assistant.py` reusing the Phase 0.3A authentication path, with separate 64 KiB auth and 8 MiB discovery frame limits, 50,000-entity inspection bounds, 128-sensor / 64-helper candidate limits, shared concurrency guard, and immediate discarding of unrelated household entities, numeric movement scores, and active location states.
- Backward-compatible SQLite `ha_sensor_config` table persisting 1–16 sorted `sensor.*_movement_score` entity IDs, 1 `input_select.*csi_training_location` helper ID, non-secret normalized `connection_identity`, and timestamps across restarts without auto-selecting, auto-saving, or silently reusing selections across endpoint changes.
- Expanded `/connections` discovery & selection workspace with CSRF-protected `Discover sensors` / `Refresh discovery`, `Save sensor configuration`, and `Clear saved configuration` actions, priority naming (`sensor_aliases` > HA `friendly_name` > canonical `entity_id`), live `N / 16` and `Saved` / `Unsaved changes` state (`static/connections.js`), and explicit `Needs attention` warnings for missing/unavailable/invalid saved entities.

### Phase 0.3C — Explicit Experimental Recording
- Independently testable `RecordingManager` (`recording.py`) and `subscribe_entities` client primitives (`home_assistant.py`) implementing explicit lifecycle states (`idle`, `starting`, `recording`, `stopping`, `stopped`, `interrupted`, `saved`, `discarded`), preflight validation (requiring saved config matching active endpoint, explicit consent, available `[0, 1]` sensors, and `Not Training` helper state), and initial snapshot exclusion from recorded measurements.
- State-change recording semantics preserving fractional Home Assistant `lc` timestamps, ignoring attribute-only updates, interrupting cleanly if the helper becomes unavailable/removed, and enforcing `30`-minute duration and `100,000`-row combined limits without automatic reconnection or backfill.
- Durable incremental SQLite batching (`ha_recordings`, `ha_recording_samples`, `ha_recording_labels`, `session_metadata`), shared `persist_experiment()` atomic finalization refusing to fabricate placeholder samples for zero-measurement streams, startup reconciliation marking stale drafts `interrupted`, and responsive `/record` workspace (`static/record.js`) with local-only status polling and cross-page active recording banner.

### Phase 0.3D — Planned Recovery and Release Certification
- Interrupted-recording recovery review UX, end-to-end live-recording regression certification, and `v0.3.0` release preparation.

### Later v0.3 Milestones
- Authenticated local access and explicit start/stop recording workflows with participant consent controls.
- Offline feasibility evaluation using genuinely independent, multi-session recordings.
- Any future predictive or classification work remains strictly out of scope until separate validation, privacy review, and explicit phase approval; always-on tracking and personal identification are not planned.
