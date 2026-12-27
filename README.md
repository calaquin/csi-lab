# CSI Lab

Local, consent-based experiment review for ESPectre movement scores exported from Home Assistant. Version 0.2.0 is an offline prototype. It does not poll Home Assistant, collect live CSI, perform automated location inference, predict a person's location, infer occupancy, or estimate respiration.

## Import a recording

In Home Assistant History, select between `1` and `16` `sensor.*_movement_score` entities (counted by distinct canonical `entity_id`) and a single `input_select.*csi_training_location` helper. Export a CSV containing `entity_id,state,last_changed` (up to 5 MiB and 100,000 rows). Exports with 0 sensors, more than 16 sensors, or multiple training-location helpers are rejected rather than silently truncated. Use the mobile Home Assistant helper to record your own actual location during intentional experiments; use `Not Training` to mark pauses. Only import recordings containing your own or explicitly consented participant data.

CSI Lab stores valid measurements and label transitions in SQLite without modifying the existing schema (existing 3-sensor databases remain fully compatible). Duplicate byte-identical exports are redirected to their existing experiment. It summarizes valid and invalid records, per-node coverage, and closed label intervals. The original CSV is not stored as a separate file. Counts reflect exported state changes rather than a guaranteed sampling rate. Independent session boundaries must be genuine; avoid overlapping exports. The first label can be a carried-forward historical state. The last active label is not counted without an explicit following transition. This is a data-quality and descriptive review tool, not a localization accuracy test.

## Features and statistical conventions

- **Navigation**: `Experiments` (`/`), `Compare` (`/compare`), and `About` (`/about`).
- **Experiment workspace** (`/sessions/{id}`): Six accessible tabs (`Overview`, `Timeline`, `Analysis`, `Visits`, `Diagnostics`, `Settings`) supporting `?tab=` direct links, keyboard navigation, and dynamic sensor counts (`1`–`16`).
- **Deterministic sensor color & pattern convention** (`static/palette.js`): Sensors are ordered deterministically by canonical `entity_id` (`Node 1`–`Node N` fallback). A 16-color light/dark-theme palette preserves the original three sensor colors (`#0072B2`, `#D55E00`, `#7A3E9D` light; `#56B4E9`, `#E69F00`, `#D494FF` dark) for indices 1–3 and pairs colors with four line-dash patterns (`solid` for 1–4, `dashed` for 5–8, `dotted` for 9–12, `dash-dot` for 13–16) alongside readable names and entity IDs so charts never rely on color alone.
- **Interactive signal timeline**: Native browser `<canvas>` view of all `1`–`16` movement-score streams (`0`–`1`) against UTC timestamps with individual trace toggles, `Show all` / `Hide all` controls, zoom/pan/reset, tooltips, gap breaks without interpolation, and disclosed visualization-only min/max envelope downsampling (up to `4,000` points/sensor capped at an aggregate `16,000`-point response budget).
- **Descriptive statistics & conventions**: Computed in `analysis.py` from original SQLite rows (event-weighted across recorded state-change events, not time-weighted continuous signals) using Hyndman-Fan Type 7 percentiles (`p10`, `p25`, `median`, `p75`, `p90`), sample standard deviation (`n - 1`, bounded `[0, 1/√2]` for `[0, 1]` values), and `[min, max]` box-plot whiskers with dynamic chart height. Missing statistics are shown as unavailable (`—`), never zero.
- **Exploratory correlation**: Pairwise Pearson correlation aligns asynchronous streams into non-overlapping 1-second bins (`floor(ts)`, arithmetic mean per bin) using actual paired observations only (minimum `20` paired bins, non-constant variance, binned per visit for location scopes) across an `N × N` matrix. For single-sensor recordings (`N = 1`), cross-sensor correlation is reported as unavailable rather than showing misleading self-correlation.
- **Cross-experiment comparison** (`/compare`): Compares 2–5 imported experiments offline, matching sensors strictly by canonical `entity_id` (requiring identical canonical sensor sets; partial sensor-set overlap is out of scope), keeping recording-level summaries separate without pooling raw events, and reporting repeatability diagnostics (single- vs. multi-recording locations, configuration differences, overlapping time ranges, duration/visit variation, missing sensor observations, and short/unfinished visits) without certifying independence or assigning composite scores.
- **Optional sensor aliases**: Local aliases are stored globally by canonical `entity_id` in SQLite (`sensor_aliases`) and persist independently across experiments with different sensor counts or when individual experiments are deleted; clear an alias and save to revert to `Node 1`–`Node N`.

## Docker / Portainer deployment

1. Copy the source to a directory on your Docker host, then run `docker build -t csi-lab:0.2.0 .` from that directory. Build on the actual target host to obtain the correct architecture.
2. In Portainer, select that environment, go to **Stacks → Add stack**, name the stack `csi-lab`, paste `compose.yaml` into the web editor and deploy. Alternatively run `docker compose up -d` in the source directory. Both use the locally built image.
3. The default binding is host loopback, port 8796. From your workstation run `ssh -N -L 8796:127.0.0.1:8796 USER@DOCKER_HOST` and open `http://127.0.0.1:8796`. Leave the SSH session running while using the app. If 8796 is in use, choose another host and/or local port.
4. Import your CSV from the browser. The app has no external assets, telemetry or API tokens. The SQLite file lives in the named Docker volume. The health endpoint is `/health`.

## Security and limitations

This prototype has no application authentication. **Do not publish its port to the LAN or Internet or place it behind an unauthenticated reverse proxy.** Use the loopback binding and SSH tunnel. For future mobile access, add authenticated HTTPS first. The UI includes a server-generated CSRF token for modifying requests. It runs with one worker because the token is process-local. SQLite deletion removes records from the active database but is not guaranteed secure erasure; manage backups and the volume separately.

Remaining analytical and functional limitations:
- **Event-weighted state-change statistics**: Home Assistant exports record state changes rather than fixed-rate samples; metrics summarize recorded state-change events, not time-weighted integrals of a continuous signal.
- **Experimental independence**: Non-overlapping timestamps or repeated visits within one export do not establish experimental independence; CSI Lab reports overlap warnings and coverage diagnostics without certifying independence.
- **No live Home Assistant integration**: Exports are imported manually offline via CSV; CSI Lab never polls or connects to Home Assistant.
- **No automated location inference**: Manual location labels are treated as experimental annotations; no classification, prediction, occupancy inference, or respiratory estimation is implemented.
- **No real user data**: No personal recordings or device identifiers are included with the source.

## Local development

Python 3.12+ recommended. Create a virtual environment and run:

```sh
python -m pip install -r requirements.txt
CSI_DB=./data/csi-lab.sqlite3 uvicorn app:app --host 127.0.0.1 --port 8796
```

Install `pytest` and `httpx` for development tests, then run `python -m pytest -q`.

## Roadmap

- **v0.1 (`v0.1.0`)**: CSV import, experiment library, data quality and label coverage, deletion.
- **v0.2 (`v0.2.0`)**: Interactive signal timeline, descriptive signal analysis, tabbed experiment workspace, cross-experiment comparison, and variable sensor count support (1–16 sensors).
- **v0.3 (next planned milestone)**: Authenticated local access, explicitly initiated and stopped recording sessions, participant consent controls, and offline feasibility evaluation using genuinely independent recordings. Any predictive functionality needs separate validation and privacy review; no always-on tracking or identification is planned.

MIT license. See LICENSE.
