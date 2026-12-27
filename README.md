# CSI Lab

Local, consent-based experiment review for ESPectre movement scores exported from Home Assistant. Version 0.2.0 is an offline prototype. It does not poll Home Assistant, collect live CSI, perform automated location inference, predict a person's location, infer occupancy, or estimate respiration.

## Import a recording

In Home Assistant History, select between `1` and `16` `sensor.*_movement_score` entities (counted by distinct canonical `entity_id`) and a single `input_select.*csi_training_location` helper. Export a CSV containing `entity_id,state,last_changed` (up to 5 MiB and 100,000 rows). Exports with 0 sensors, more than 16 sensors, or multiple training-location helpers are rejected rather than silently truncated. Use the mobile Home Assistant helper to record your own actual location during intentional experiments; use `Not Training` to mark pauses. Only import recordings containing your own or explicitly consented participant data.

CSI Lab stores valid measurements and label transitions in SQLite without modifying the existing schema (existing 3-sensor databases remain fully compatible). Duplicate byte-identical exports are redirected to their existing experiment. It summarizes valid and invalid records, per-node coverage, and closed label intervals. The original CSV is not stored as a separate file. Counts reflect exported state changes rather than a guaranteed sampling rate. Independent session boundaries must be genuine; avoid overlapping exports. The first label can be a carried-forward historical state. The last active label is not counted without an explicit following transition. This is a data-quality and descriptive review tool, not a localization accuracy test.

## Features and statistical conventions

- **Navigation**: `Experiments` (`/`), `Compare` (`/compare`), `Connections` (`/connections`), `Record` (`/record`), and `About` (`/about`).
- **Experiment workspace** (`/sessions/{id}`): Six accessible tabs (`Overview`, `Timeline`, `Analysis`, `Visits`, `Diagnostics`, `Settings`) supporting `?tab=` direct links, keyboard navigation, and dynamic sensor counts (`1`–`16`).
- **Deterministic sensor color & pattern convention** (`static/palette.js`): Sensors are ordered deterministically by canonical `entity_id` (`Node 1`–`Node N` fallback). A 16-color light/dark-theme palette preserves the original three sensor colors (`#0072B2`, `#D55E00`, `#7A3E9D` light; `#56B4E9`, `#E69F00`, `#D494FF` dark) for indices 1–3 and pairs colors with four line-dash patterns (`solid` for 1–4, `dashed` for 5–8, `dotted` for 9–12, `dash-dot` for 13–16) alongside readable names and entity IDs so charts never rely on color alone.
- **Interactive signal timeline**: Native browser `<canvas>` view of all `1`–`16` movement-score streams (`0`–`1`) against UTC timestamps with individual trace toggles, `Show all` / `Hide all` controls, zoom/pan/reset, tooltips, gap breaks without interpolation, and disclosed visualization-only min/max envelope downsampling (up to `4,000` points/sensor capped at an aggregate `16,000`-point response budget).
- **Descriptive statistics & conventions**: Computed in `analysis.py` from original SQLite rows (event-weighted across recorded state-change events, not time-weighted continuous signals) using Hyndman-Fan Type 7 percentiles (`p10`, `p25`, `median`, `p75`, `p90`), sample standard deviation (`n - 1`, bounded `[0, 1/√2]` for `[0, 1]` values), and `[min, max]` box-plot whiskers with dynamic chart height. Missing statistics are shown as unavailable (`—`), never zero.
- **Exploratory correlation**: Pairwise Pearson correlation aligns asynchronous streams into non-overlapping 1-second bins (`floor(ts)`, arithmetic mean per bin) using actual paired observations only (minimum `20` paired bins, non-constant variance, binned per visit for location scopes) across an `N × N` matrix. For single-sensor recordings (`N = 1`), cross-sensor correlation is reported as unavailable rather than showing misleading self-correlation.
- **Cross-experiment comparison** (`/compare`): Compares 2–5 imported experiments offline, matching sensors strictly by canonical `entity_id` (requiring identical canonical sensor sets; partial sensor-set overlap is out of scope), keeping recording-level summaries separate without pooling raw events, and reporting repeatability diagnostics (single- vs. multi-recording locations, configuration differences, overlapping time ranges, duration/visit variation, missing sensor observations, and short/unfinished visits) without certifying independence or assigning composite scores.
- **Optional sensor aliases**: Local aliases are stored globally by canonical `entity_id` in SQLite (`sensor_aliases`) and persist independently across experiments with different sensor counts or when individual experiments are deleted; clear an alias and save to revert to `Node 1`–`Node N`.

## Home Assistant integration (Phases 0.3A–0.3C)

On `feature/v0.3-home-assistant`, CSI Lab provides an operator-managed Home Assistant WebSocket connection foundation (`home_assistant.py`, `/connections`), explicit read-only sensor discovery and configuration selection, and an explicitly initiated, consent-based experimental recording workflow (`recording.py`, `/record`). **CSI Lab never performs continuous household monitoring, background polling, automated localization, occupancy inference, participant identification, predictive modeling, raw CSI acquisition, or respiratory estimation.**

### Configuration variables

| Variable | Required | Description |
|---|---|---|
| `CSI_HA_URL` | Yes (for HA) | Base Home Assistant server URL (`https://host:8123` or `wss://host:8123` preferred; `http://` or `ws://` only when explicitly authorized for private LAN or loopback dev). Must not contain embedded credentials, query parameters, fragments, or unexpected paths. |
| `CSI_HA_TOKEN_FILE` | Yes (for HA) | Path to a protected server-side file containing only the Home Assistant long-lived access token. |
| `CSI_HA_CA_FILE` | Optional | Path to a PEM CA certificate bundle for trusting a private/self-signed Home Assistant Certificate Authority (used with `https://` / `wss://`). |
| `CSI_HA_ALLOW_INSECURE_LAN` | Optional (opt-in) | Set to `1` to explicitly authorize plaintext `http://` or `ws://` connections to literal RFC 1918 private IPv4 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) or IPv6 unique-local (`fc00::/7`) addresses on a trusted local network. Public IPs, hostnames, and other reserved ranges remain rejected. |
| `CSI_HA_ALLOW_INSECURE_LOOPBACK` | Dev tests only | Set to `1` only to permit plaintext `http://` or `ws://` for isolated loopback tests (`127.0.0.1`, `::1`, `localhost`). Never use for network hosts. |

CSI Lab deterministically derives `<ws_scheme>://<host>[:<port>]/api/websocket` from `CSI_HA_URL`, disables HTTP redirects and environment-configured proxies (`HTTP_PROXY`/`HTTPS_PROXY`/`WS_PROXY`/`WSS_PROXY`/`ALL_PROXY`), and enforces bounded connection, authentication, close, and frame-size limits.

### Protected secret-file deployment

Default `compose.yaml` stays offline-only without requiring any Home Assistant configuration. To enable Home Assistant connectivity with Docker Compose, use the optional override [`compose.home-assistant.example.yaml`](compose.home-assistant.example.yaml):

1. Create a host file containing only the token (no extra text or quotes) owned by container UID/GID `10001` with `0400` permissions:
   ```sh
   mkdir -p ./secrets
   printf '%s\n' '<your-token>' > ./secrets/ha_token
   chown 10001:10001 ./secrets/ha_token && chmod 0400 ./secrets/ha_token
   ```
2. Mount it read-only via Compose secrets (`CSI_HA_TOKEN_FILE=/run/secrets/ha_token`).
3. Inside a Docker container, `127.0.0.1` / `localhost` refers to the container itself, not the Docker host—point `CSI_HA_URL` to your Home Assistant server's reachable HTTPS hostname or IP.

Tokens are never stored in SQLite, browser storage, cookies, URLs, HTML, Docker build arguments, image layers, or application logs.

### TLS, private CA, and private LAN plaintext option

- **HTTPS/WSS preferred with mandatory verification**: Encrypted connections (`https://` / `wss://`) always enforce full certificate and hostname verification (`TLS 1.2+`) and never silently downgrade to plaintext. If your Home Assistant deployment uses a private CA or self-signed certificate, mount the CA certificate read-only and set `CSI_HA_CA_FILE`.
- **Explicit private LAN plaintext opt-in (`CSI_HA_ALLOW_INSECURE_LAN=1`)**: Because Home Assistant commonly runs over HTTP on home networks, operators can explicitly authorize plaintext `http://` / `ws://` connections by setting `CSI_HA_ALLOW_INSECURE_LAN=1`. Plaintext LAN destinations are strictly restricted to literal RFC 1918 private IPv4 addresses (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) and IPv6 unique-local addresses (`fc00::/7`); public Internet destinations, hostnames, and unrelated reserved ranges (such as link-local or CGNAT) are always rejected.
- **Persistent plaintext warning**: Whenever plaintext transport is configured, `/connections` displays a persistent warning (`Unencrypted local network connection. Home Assistant credentials and transmitted data may be intercepted by other parties with access to the network.`) and distinguishes TLS verification requirements from verified TLS handshake outcomes.

### Creating, rotating, and revoking Home Assistant tokens

> **Security caveat:** A Home Assistant long-lived access token is a sensitive bearer credential that can authorize actions beyond CSI Lab's intended read-only workflow. It is **not** inherently read-only or scoped to `*_movement_score` entities. Use a dedicated non-administrator Home Assistant account when supported.

- **Create**: In Home Assistant, open the dedicated user's **Profile → Security → Long-Lived Access Tokens → Create Token**, copy the token once, and write it directly to the protected `CSI_HA_TOKEN_FILE`.
- **Rotate**: Generate a new token in Home Assistant, update `CSI_HA_TOKEN_FILE` atomically (preserving `10001:10001` and `0400`), run **Test connection** on `/connections` to confirm `auth_ok`, and then delete/revoke the old token in Home Assistant.
- **Revoke**: Delete the token under **Profile → Security → Long-Lived Access Tokens** in Home Assistant and remove or zero out the local secret file.

### Connection testing, troubleshooting, and auth boundary

- **Explicit testing only**: CSI Lab never connects on startup or when opening `/connections`. Click **Test connection** (CSRF-protected `POST /connections/test`) to run a single bounded `/api/websocket` authentication handshake and close immediately. `/connections` shows whether the most recent test succeeded and closed cleanly—never a persistent `Connected` status.
- **Distinction from CSI Lab user access**: Home Assistant authentication verifies CSI Lab's outbound WebSocket client against Home Assistant. It does **not** add user login or browser authentication to CSI Lab itself; keep CSI Lab bound to `127.0.0.1` via SSH tunneling.
- **Common diagnostics**:
  - *Integration not configured / Incomplete configuration*: Verify both `CSI_HA_URL` and `CSI_HA_TOKEN_FILE` are set.
  - *Missing or unreadable credential file*: Verify file exists, is non-empty single-line UTF-8, and is readable by UID `10001` (`0400` owned by `10001:10001`).
  - *Unsupported or insecure transport*: Ensure `CSI_HA_URL` uses `https://` (or `wss://`) without query parameters, fragments, embedded credentials, or extra paths. For plaintext HTTP on a private LAN, set `CSI_HA_ALLOW_INSECURE_LAN=1` and use a literal RFC 1918 IPv4 or IPv6 ULA (`fc00::/7`) address.
  - *TLS verification failed*: Ensure the server certificate SAN matches the configured hostname/IP and set `CSI_HA_CA_FILE` if using a private CA.
  - *Authentication rejected*: Confirm the token in `CSI_HA_TOKEN_FILE` has not been revoked or truncated.

### Explicit sensor discovery and experimental selection (Phase 0.3B)

- **On-demand `get_states` discovery**: Clicking **Discover sensors** (or **Refresh discovery**) on `/connections` sends a CSRF-protected `POST /connections/discover` request using the same single-flight concurrency guard as **Test connection**. CSI Lab opens one WebSocket connection, completes the 64 KiB-bounded `auth` handshake, sends a single `{"id": 1, "type": "get_states"}` command, filters eligible entities, and closes cleanly. Discovery never runs on startup, page rendering, or connection testing.
- **Eligible entity naming conventions** (matching CSV import rules):
  - Movement-score sensors: `sensor.*_movement_score`
  - Training-location helpers: `input_select.*csi_training_location`
- **Discovery privacy & resource safeguards**:
  - Unrelated household entities, numeric movement scores, and active helper location states are immediately discarded and never stored in SQLite, logs, HTML, or diagnostics.
  - Authentication frames remain capped at **64 KiB** (`65,536` bytes), while the post-auth `get_states` response has a dedicated **8 MiB** (`8,388,608` bytes) ceiling, **50,000** inspected-entity ceiling, and **128** sensor / **64** helper candidate limits (rejecting oversized responses without silent truncation).
  - Home Assistant `friendly_name` and helper `options` are treated as untrusted input, stripped of control characters, length-bounded (`100` chars), and HTML-escaped.
- **Sensor & helper selection rules**:
  - Select between **1 and 16** unique `sensor.*_movement_score` entities (never auto-selected or auto-saved on discovery) and **exactly 1** `input_select.*csi_training_location` helper.
  - Sensors display in canonical `entity_id` order using priority naming: (1) existing CSI Lab alias in `sensor_aliases`, (2) Home Assistant `friendly_name`, (3) canonical `entity_id`, with the canonical `entity_id` always shown.
- **Saved configuration behavior (`ha_sensor_config`)**:
  - Validated server-side against the latest successful discovery snapshot for the active configuration and saved atomically in SQLite alongside a non-secret normalized `connection_identity` (`wss://...` or `ws://...` endpoint).
  - Survives application/container restarts, is never silently reused if the configured Home Assistant endpoint changes, and preserves saved selections on failed discovery refreshes.
  - Unavailable, unknown, invalid-score, or disappeared entities in a subsequent discovery refresh trigger a **Needs attention** warning without silently deleting the saved selection.
  - **Clear saved configuration** (`POST /connections/config/clear`) removes only the saved HA sensor selection and keeps all imported experiments and global `sensor_aliases` intact.

### Explicit experimental recording (Phase 0.3C)

- **Workflow (`/record`)**:
  1. Ensure a valid saved Home Assistant configuration (`1`–`16` `sensor.*_movement_score` entities and `1` `input_select.*csi_training_location` helper matching the active endpoint) exists on `/connections`.
  2. Enter an experiment name (`1`–`100` chars), confirm explicit consent for all participants, and click **Start recording** (CSRF-protected `POST /record/start`).
  3. **Preflight & initial snapshot**: CSI Lab opens a bounded `subscribe_entities` WebSocket subscription limited strictly to the selected `entity_ids`, verifies every selected sensor is available with a valid `[0, 1]` movement score, and requires the training-location helper to be in `Not Training` (CSI Lab never modifies the helper automatically). Existing snapshot sensor values are **not** recorded as measurements; only state changes occurring after recording enters `recording` are recorded.
  4. **Browser-independent collection**: Collection runs server-side independently of browser refreshes or closed tabs; `/record/status` polls local CSI Lab state without opening extra Home Assistant connections, and an active recording banner appears across other pages. Conflicting connection tests, discovery runs, or saved-configuration edits are blocked (`409`) while recording is active.
  5. **State-change & label semantics**: Only actual state changes (`s` present with authentic Home Assistant `lc` timestamps, preserving fractional seconds) are recorded—attribute-only updates, periodic synthetic samples, forward-filling, interpolation, and zero-filling unavailable sensors are never performed. Invalid, duplicate, conflicting, and out-of-order updates are tracked explicitly. If the location helper becomes `unavailable`, `unknown`, invalid, or removed, CSI Lab interrupts the recording rather than associating measurements with an uncertain location. An active final label at stop time is not automatically closed.
  6. **Limits & failure handling**: Recordings stop automatically at **30 minutes** (monotonic clock) or **100,000 combined measurement + label rows** (`2 MiB` per subscription message frame), sending `unsubscribe_events` and closing cleanly. Connection loss, protocol failures, or shutdown mark the recording `interrupted` without auto-reconnecting or backfilling.
  7. **Durable batching & interrupted-recording recovery (Phase 0.3C / 0.3D)**: Accepted rows flush incrementally to SQLite (`ha_recordings`, `ha_recording_samples`, `ha_recording_labels`) in bounded batches of up to **25** events or **0.5 seconds**. Up to one uncommitted in-memory batch may be lost on abrupt `SIGKILL` process termination. On startup, CSI Lab reconciles any unfinished `starting`/`recording`/`stopping` draft as `interrupted` (`application_restart`) without automatically reconnecting or backfilling missing data. The `/record` workspace clearly classifies normal stops, limit stops, network interruptions, application restarts, invalid/unavailable helper interruptions, and protocol/persistence errors; surfaces `Last committed measurement/label` alongside `Restart detected at` with duration-uncertainty warnings; flags missing sensor streams; and retains unfinalizable drafts until explicitly discarded.
  8. **Atomic save without duplication, logical deletion, & discard**: Stopped or interrupted drafts await explicit review. **Save experiment** atomically validates (`>= 1` recorded measurement for every selected sensor so empty streams are neither fabricated nor silently dropped), promotes the recording into `sessions`, `samples`, `labels`, and `session_metadata` (`Direct HA recording` provenance) compatible with timeline, analysis, visits, diagnostics, aliases, and `/compare`, and atomically deletes redundant `ha_recording_samples` and `ha_recording_labels` rows while keeping only minimal lifecycle/idempotency metadata. Legacy consistent Phase 0.3C saved drafts are cleaned on startup via `reconcile_saved_drafts()`, while ambiguous/inconsistent drafts are preserved and flagged for operator review. **Discard recording** requires explicit confirmation and deletes only the temporary draft. Deleting a finalized experiment (`delete_experiment()` with verified `PRAGMA foreign_keys = ON`) atomically removes finalized measurements, labels, provenance, and associated `ha_recordings`/draft rows while preserving unrelated experiments, global `sensor_aliases`, and `ha_sensor_config`. Logical SQLite deletion does not shrink database files via automatic `VACUUM` or guarantee physical erasure from SQLite free pages, backups, or filesystem snapshots.

### Architectural decisions (Phases 0.3A–0.3C)

- **WebSocket library**: Pinned `websockets==17.4` (BSD-3-Clause, zero transitive dependencies, pure Python + optional wheels for Python 3.11/3.12) instead of implementing RFC 6455 manually.
- **Operator-managed secret files**: Configuration uses server environment variables and read-only secret files rather than browser-editable destinations or SQLite token storage to prevent SSRF and credential persistence in the experiment database.
- **Two-tier frame limits**: Enforcing `64 KiB` pre-auth and `8 MiB` post-auth (`get_states`) protects unauthenticated memory while supporting large Home Assistant households within the 256 MiB container budget.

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
- **SQLite logical deletion (v0.2.0 / Phase 0.3D)**: Deleting an imported or directly recorded experiment atomically deletes its `samples`, `labels`, `session_metadata`, `sessions`, and any associated `ha_recordings` / draft rows while preserving unrelated experiments, `sensor_aliases`, and `ha_sensor_config`. Physical bytes may persist in SQLite free pages (no automatic `VACUUM`), container volumes, backups, or filesystem snapshots.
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
- **v0.3 (in progress on `feature/v0.3-home-assistant`)**:
  - **Phase 0.3A**: Secure operator-managed Home Assistant WebSocket authentication foundation (`/connections`, `home_assistant.py`) without state retrieval or recording.
  - **Phase 0.3B (20/20 manual checks passed)**: Explicit read-only Home Assistant entity discovery (`get_states`) and persistent selection of 1–16 `sensor.*_movement_score` entities and 1 `input_select.*csi_training_location` helper (`ha_sensor_config`).
  - **Phase 0.3C (29/29 manual checks passed)**: Explicitly initiated and stopped consent-based experimental recording sessions (`/record`, `recording.py`, `subscribe_entities`) with durable draft batching and atomic promotion into the experiment library.
  - **Phase 0.3D (complete pending final manual acceptance)**: Zero-duplication finalization, legacy draft reconciliation with ambiguous-record protection, complete logical deletion for direct/imported experiments, interrupted-draft recovery diagnostics, concurrency hardening, hardened 96,000-row & abrupt-termination Docker verification, and pre-`v0.3.0` certification (alongside remaining Phase 0.3A deferred negative-diagnostic / token-rotation checks).
  - **Subsequent milestones**: Authenticated local access and offline feasibility evaluation using genuinely independent recordings. Any predictive functionality needs separate validation and privacy review; no always-on tracking or identification is planned.

MIT license. See LICENSE.
